#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行业稳健广度影子表构建（ts_industry_breadth_daily）。

实现原则（交接文档 P1 / 剩余优化方案 四.3）：
- **不另写一套聚合算法**：直接调用生产 `signal_industry._preaggregate()`，
  其内部已包含：交易日历次新判定（NEW_LISTING_DAYS=5，且 list_date 必须在
  交易日历中）、1%/99% `signal_common.winsorize` 缩尾、等权平均、上涨占比。
- 内存返回的 robust[(industry, trade_date)] = (ret_ratio, up_ratio)：
  * ret_ratio 为小数比率（_preaggregate 内 mean/100），本表按“百分数”存储
    robust_avg_pct_chg = ret_ratio*100，与 ts_industry_daily.avg_pct_chg 单位一致；
  * up_ratio 为小数（0~1），原样存储。
- kept_count / raw_avg_pct_chg 为预留审计列：当前 `_preaggregate` 不返回
  样本数与未缩尾均值，先置 NULL；切换读取源前如需该审计口径，再以向后
  兼容方式扩展 `_preaggregate(return_detail=True)`，禁止在本文件复制扫描循环。

本脚本只新增影子表，不改变 signal_industry 读取路径。

用法：
  python3 build_industry_breadth.py                 # 全量计算+落表+校验最近250日
  python3 build_industry_breadth.py --start 20250101 --end 20261127
  python3 build_industry_breadth.py --date 20261127 # 日更：只聚合/upsert 单日（秒级）
  python3 build_industry_breadth.py --no-verify
  python3 build_industry_breadth.py --verify 250     # 用本次内存结果校验（需重算）
"""
import argparse
import logging
import math
import sys

import db
import signal_industry as si

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

TABLE = "ts_industry_breadth_daily"

DDL = f"""CREATE TABLE IF NOT EXISTS `{TABLE}` (
  `trade_date` date NOT NULL,
  `industry` varchar(32) NOT NULL,
  `robust_avg_pct_chg` double DEFAULT NULL COMMENT '缩尾等权平均收益（百分数，ret*100）',
  `up_ratio` double DEFAULT NULL COMMENT '上涨家数占比（小数 0~1）',
  `kept_count` int DEFAULT NULL COMMENT '预留：剔除次新后样本数（当前未回填）',
  `raw_avg_pct_chg` double DEFAULT NULL COMMENT '预留：未缩尾均值（当前未回填）',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`trade_date`,`industry`),
  KEY `idx_industry_date` (`industry`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='行业稳健广度预聚合（复用 signal_industry._preaggregate）'"""

COLUMNS = ["trade_date", "industry", "robust_avg_pct_chg", "up_ratio",
           "kept_count", "raw_avg_pct_chg"]
UPDATE_COLS = ["robust_avg_pct_chg", "up_ratio", "kept_count", "raw_avg_pct_chg"]


def _d(s):
    return db.to_date(s) if s and "-" not in str(s) else s


def build_one_day(conn, ymd, verify=True):
    """日更增量：只聚合并 upsert 目标交易日，算法与全量同源。"""
    td = _d(ymd)
    logging.info("单日增量聚合 %s（signal_industry._preaggregate_day）", td)
    robust = si._preaggregate_day(conn, td)

    rows = []
    none_ret = 0
    for (ind, d), (ret, up) in robust.items():
        if ret is None:
            none_ret += 1
        rows.append([d, ind,
                     None if ret is None else ret * 100.0,
                     up, None, None])
    if not rows:
        raise RuntimeError(f"{td} 未聚合出任何行业行（raw 当日数据是否就绪？）")

    n = db.upsert(conn, TABLE, COLUMNS, rows, update_cols=UPDATE_COLS, batch=5000)
    logging.info("日期 %s 写入 %d 个行业（空样本组 %d），upsert affected=%d",
                 td, len(rows), none_ret, n)

    if verify:
        mem = {(ind, d): (None if ret is None else ret * 100.0, up)
               for (ind, d), (ret, up) in robust.items()}
        tab = {}
        for ind, d, rp, up in db.query(
                conn,
                f"SELECT industry, trade_date, robust_avg_pct_chg, up_ratio "
                f"FROM `{TABLE}` WHERE trade_date=%s", (td,)):
            tab[(ind, d)] = (rp, up)
        missing = [k for k in mem if k not in tab]
        diff = []
        for k, (rp, up) in mem.items():
            tv = tab.get(k)
            if tv is None:
                continue
            tr, tu = tv
            ok_r = (rp is None and tr is None) or (
                rp is not None and tr is not None
                and math.isclose(rp, tr, rel_tol=1e-12, abs_tol=1e-10))
            ok_u = (up is None and tu is None) or (
                up is not None and tu is not None
                and math.isclose(up, tu, rel_tol=1e-12, abs_tol=1e-12))
            if not (ok_r and ok_u):
                diff.append((k, (rp, up), tv))
        if missing or diff:
            for item in (missing[:5] + diff[:5]):
                logging.error("DIFF %s", item)
            raise RuntimeError(
                f"{td} 单日落表校验失败：缺失 {len(missing)}，数值差异 {len(diff)}")
        logging.info("单日校验通过：%d 个行业落表值与内存一致", len(mem))
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="日更模式：只构建指定交易日 YYYYMMDD")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--verify", type=int, default=250,
                    help="落表后校验最近 N 个交易日（默认 250）；0 关闭")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()

    start = _d(args.start) if args.start else None
    end = _d(args.end) if args.end else None
    verify_n = 0 if args.no_verify else args.verify

    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    if args.date:
        build_one_day(conn, args.date, verify=not args.no_verify)
        conn.close()
        return

    logging.info("调用 signal_industry._preaggregate 全量预聚合（约数分钟）")
    robust = si._preaggregate(conn)

    rows = []
    none_ret = 0
    for (ind, td), (ret, up) in robust.items():
        if start and td < start:
            continue
        if end and td > end:
            continue
        if ret is None:
            none_ret += 1
        rows.append([td, ind,
                     None if ret is None else ret * 100.0,
                     up, None, None])

    logging.info("待写入 %d 组（其中稳健收益为 NULL 的空样本组 %d）",
                 len(rows), none_ret)
    n = db.upsert(conn, TABLE, COLUMNS, rows, update_cols=UPDATE_COLS, batch=5000)
    logging.info("upsert affected=%d", n)

    n_ind = len(set(r[1] for r in rows))
    dts = sorted(set(r[0] for r in rows))
    if dts:
        logging.info("覆盖 %d 个行业、%d 个交易日：%s ~ %s",
                     n_ind, len(dts), dts[0], dts[-1])

    if verify_n > 0 and dts:
        recent = [r[0] for r in db.query(
            conn,
            "SELECT DISTINCT trade_date FROM ts_raw_daily "
            "ORDER BY trade_date DESC LIMIT %s", (int(verify_n),))]
        date_set = set(recent)
        mem = {}
        for (ind, td), (ret, up) in robust.items():
            if td in date_set:
                mem[(ind, td)] = (None if ret is None else ret * 100.0, up)

        d0, d1 = min(recent), max(recent)
        tab = {}
        for ind, td, rp, up in db.query(
                conn,
                f"SELECT industry, trade_date, robust_avg_pct_chg, up_ratio "
                f"FROM `{TABLE}` WHERE trade_date BETWEEN %s AND %s", (d0, d1)):
            tab[(ind, td)] = (rp, up)

        missing = [k for k in mem if k not in tab]
        extra = [k for k in tab if k not in mem]
        diff = []
        for k, (rp, up) in mem.items():
            tv = tab.get(k)
            if tv is None:
                continue
            tr, tu = tv
            ok_r = (rp is None and tr is None) or (
                rp is not None and tr is not None
                and math.isclose(rp, tr, rel_tol=1e-12, abs_tol=1e-10))
            ok_u = (up is None and tu is None) or (
                up is not None and tu is not None
                and math.isclose(up, tu, rel_tol=1e-12, abs_tol=1e-12))
            if not (ok_r and ok_u):
                diff.append((k, (rp, up), tv))
        logging.info("影子校验最近 %d 日：内存 %d 组 / 表 %d 组；"
                     "缺失 %d，多余 %d，数值差异 %d",
                     len(recent), len(mem), len(tab),
                     len(missing), len(extra), len(diff))
        for item in (missing[:5] + diff[:5]):
            logging.error("DIFF %s", item)
        if missing or extra or diff:
            conn.close()
            sys.exit(1)
        logging.info("影子校验通过：落表值与 _preaggregate 内存结果一致")

    conn.close()


if __name__ == "__main__":
    main()
