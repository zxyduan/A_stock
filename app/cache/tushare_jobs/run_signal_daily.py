#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 5：信号 + 共振每日编排（幂等，可重跑）。

设计为 run_daily 主链路（raw/复权/行业/情绪/stk_limit）成功之后调用，
不替代 raw 拉取。顺序按依赖关系：

  pull_index_daily(当日指数行情)
    -> signal_market   (大盘信号，依赖 ts_index_daily / index_dailybasic / 情绪)
    -> signal_industry (行业信号，依赖 ts_industry_daily)
    -> signal_stock    (个股信号，依赖 raw/daily_basic/moneyflow/stk_limit/行业)
    -> build_resonance (三层共振，默认只重算目标交易日)

说明（与 08_阶段5上线运维方案.md 一致）：
- signal_market/industry/stock 当前只有全量 run()（无 --date），内部 upsert
  幂等；同一配置版本重跑不产生重复行，值不变时 changed rows 可能为 0。
- build_resonance 默认只重算目标日（快）；配置版本升级、补算多个历史交易日
  后，用 --full-resonance 做一次全量重算。
- 任一关键步骤失败即停止后续依赖步骤（避免上游缺数据时用旧数据继续出信号），
  写 work/signal_run_<YYYY-MM-DD>.txt，退出码 1；全部成功为 0。
- 非交易日（当日无指数行情且未 --force）视为正常跳过，退出码 0，避免 cron 误报。

用法（容器内 jobs 目录）：
  python3 run_signal_daily.py                 # 今天（需为交易日且主链路已跑）
  python3 run_signal_daily.py 20261124       # 指定交易日 YYYYMMDD
  python3 run_signal_daily.py 20261124 --full-resonance
  python3 run_signal_daily.py 20261124 --skip-index   # 已单独拉过指数行情

注意：首次上线前需手动演练并核对（见 08 第五节），确认耗时与行数后再挂 cron。
"""
import argparse
import logging
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime

import config
import db
import pull_index_daily
import signal_market
import signal_industry
import signal_stock
import build_resonance

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

# 判定当日是否为交易日的锚定指数（上证指数自 2010 连续）
CAL_ANCHOR = "000001.SH"


def has_index_bar(ddate):
    """ts_index_daily 是否已有该日上证指数行情（pull_index_daily 成功标志）。"""
    conn = db.get_conn()
    try:
        row = db.query(
            conn,
            "SELECT 1 FROM ts_index_daily WHERE ts_code=%s AND trade_date=%s LIMIT 1",
            (CAL_ANCHOR, ddate))
        return bool(row)
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("yyyymmdd", nargs="?", default=None,
                    help="目标交易日 YYYYMMDD，默认今天")
    ap.add_argument("--full-resonance", action="store_true",
                    help="共振全历史重算（默认只重算目标日）")
    ap.add_argument("--skip-index", action="store_true",
                    help="跳过指数行情拉取（已由其他步骤完成时）")
    ap.add_argument("--force", action="store_true",
                    help="即使指数行情缺失也继续（不建议）")
    args = ap.parse_args()

    ymd = args.yyyymmdd or datetime.today().strftime("%Y%m%d")
    ddate = db.to_date(ymd)
    t0 = time.time()
    steps = []

    def run_step(name, fn):
        ts = time.time()
        try:
            detail = fn()
            steps.append((name, "OK", time.time() - ts, str(detail or "")))
            logging.info("[OK] %s %.1fs %s", name, time.time() - ts, detail or "")
            return True
        except Exception as e:
            logging.exception("[FAIL] %s", name)
            steps.append((name, "FAIL", time.time() - ts,
                          f"{e}\n{traceback.format_exc()}"))
            return False

    # 0) 指数行情（联网，需 TUSHARE_TOKEN_FILE）
    if not args.skip_index:
        if not run_step("pull_index_daily", lambda: pull_index_daily.run(ymd)):
            return finish(ddate, t0, steps, status="FAIL",
                          reason="指数行情拉取失败，终止信号链路")
    else:
        logging.info("跳过 pull_index_daily")

    # 交易日/数据就绪门控：非交易日或指数缺失则跳过，不做全量信号重算
    if not args.force and not has_index_bar(ddate):
        msg = (f"{ddate} 无 {CAL_ANCHOR} 指数行情，判定为非交易日或数据未就绪，"
               f"正常跳过（退出码 0）。确需强制重算请加 --force。")
        logging.warning(msg)
        return finish(ddate, t0, steps, status="SKIP", reason=msg)

    # 1.5) 预聚合缓存日更（best-effort）。
    #   breadth 服务日报（日报 SQL 另有 60 日覆盖回退）；core/industry 服务信号层，
    #   读取端在缺日/异常时自动回退原全量扫描。因此这里任一构建失败只记录、不阻断，
    #   绝不能因为新增缓存作业让主信号链路漏跑。
    job_dir = os.path.dirname(os.path.abspath(__file__))
    prebuilds = [
        ("prebuild_market_breadth", "build_market_breadth.py"),
        ("prebuild_core_pool", "build_core_pool.py"),
        ("prebuild_industry_breadth", "build_industry_breadth.py"),
    ]

    def _make_prebuild(script):
        def _fn():
            p = subprocess.run(
                [sys.executable, os.path.join(job_dir, script), "--date", ymd],
                cwd=job_dir, capture_output=True, text=True, timeout=1800)
            if p.returncode != 0:
                tail = (p.stderr or p.stdout or "")[-2000:]
                raise RuntimeError(f"{script} rc={p.returncode}: {tail}")
            lines = (p.stdout or "").strip().splitlines()
            return lines[-1] if lines else "ok"
        return _fn

    prebuild_failed = []
    for name, script in prebuilds:
        if not run_step(name, _make_prebuild(script)):
            prebuild_failed.append(name)

    # 1-3) 信号三层（顺序即依赖；任一失败则不进入共振）
    for name, fn in [
        ("signal_market", signal_market.run),
        ("signal_industry", signal_industry.run),
        ("signal_stock", signal_stock.run),
    ]:
        if not run_step(name, fn):
            return finish(ddate, t0, steps, status="FAIL",
                          reason=f"{name} 失败，跳过后续依赖步骤")

    # 4) 共振：默认只算目标日；--full-resonance 全量
    if args.full_resonance:
        ok = run_step("build_resonance_full", lambda: build_resonance.run(None))
    else:
        ok = run_step("build_resonance_day",
                      lambda: build_resonance.run(ddate))
    if not ok:
        return finish(ddate, t0, steps, status="FAIL", reason="共振计算失败")

    warn = ""
    if prebuild_failed:
        warn = ("预聚合日更失败（信号/日报已自动回退原口径）："
                + ",".join(prebuild_failed))
    return finish(ddate, t0, steps, status="OK", reason=warn)


def finish(ddate, t0, steps, status, reason=""):
    os.makedirs(config.WORK_DIR, exist_ok=True)
    lines = [
        f"信号共振作业日期 {ddate} 总耗时 {time.time()-t0:.0f}s 结果 {status}",
    ]
    if reason:
        lines.append(f"说明：{reason}")
    for name, state, sec, msg in steps:
        lines.append(f"[{state}] {name} {sec:.0f}s {msg}")
    report = "\n".join(lines)
    path = os.path.join(config.WORK_DIR, f"signal_run_{ddate}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(report)
    logging.info("\n%s\n报告已写入 %s", report, path)
    # 非交易日跳过按成功处理，避免 cron/告警噪音；仅真失败返回 1
    return 1 if status == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
