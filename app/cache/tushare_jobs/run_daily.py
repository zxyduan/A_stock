#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘后每日作业主编排（幂等，可重跑）。

顺序：全市场拉取 → 复权K线 → 截面/估值 → 行业聚合 → 官方涨跌停价 → 情绪 → ETF(Tushare批量)
- 核心步骤异常会记录并继续执行后续步骤，最终汇总；任一核心失败则退出码非 0
- ETF 已切换为 Tushare 批量接口，失败不影响 A 股主链路
建议 17:25 后、关机前运行；命令：python run_daily.py [YYYYMMDD]
"""
import logging
import os
import sys
import time

import config
import pull_tushare
import build_kline
import build_spot_val
import build_industry
import pull_stk_limit
import build_sentiment
import pull_etf_tushare

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")


def main():
    given = sys.argv[1] if len(sys.argv) > 1 else None
    t0 = time.time()
    summary = []

    # 1) 全市场拉取（返回 YYYYMMDD）
    try:
        ymd = pull_tushare.run(given)
        ddate = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        summary.append(("pull_tushare", True, ymd))
    except Exception as e:
        logging.exception("全市场拉取失败，后续步骤无数据，终止")
        return 2

    # 2-4) A 股核心加工
    for name, fn in [
        ("build_kline", lambda: build_kline.run(ddate)),
        ("build_spot_val", lambda: build_spot_val.run(ddate)),
        ("build_industry", lambda: build_industry.run(ddate)),
        ("pull_stk_limit", lambda: pull_stk_limit.run(ymd)),
        ("build_sentiment", lambda: build_sentiment.run(ddate)),
    ]:
        try:
            fn()
            summary.append((name, True, ""))
        except Exception as e:
            logging.exception("%s 失败", name)
            summary.append((name, False, str(e)))

    # 5) ETF：Tushare 按交易日批量获取（独立容错，不阻塞 A 股主链）
    try:
        failed = pull_etf_tushare.run(ymd, apply=True)
        summary.append(("pull_etf", not failed, f"失败{len(failed)}只"))
    except Exception as e:
        logging.exception("ETF Tushare 作业异常")
        summary.append(("pull_etf", False, str(e)))

    os.makedirs(config.WORK_DIR, exist_ok=True)
    lines = [f"作业日期 {ddate} 耗时 {time.time()-t0:.0f}s"]
    for name, ok, msg in summary:
        lines.append(f"[{'OK' if ok else 'FAIL'}] {name} {msg}")
    report = "\n".join(lines)
    with open(os.path.join(config.WORK_DIR, f"run_{ddate}.txt"),
              "w", encoding="utf-8") as f:
        f.write(report)
    logging.info("\n%s", report)

    core_ok = all(ok for name, ok, _ in summary if name != "pull_etf")
    return 0 if core_ok else 1


if __name__ == "__main__":
    sys.exit(main())
