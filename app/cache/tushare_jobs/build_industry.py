#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 stock_basic.industry 聚合行业层（补强项 G4）。

口径（显式固定，避免歧义）：
- 涨跌幅：行业内个股等权平均（衡量板块广度，非市值加权）
- 估值：PE_TTM / PB 取中位数；PE 剔除亏损(<=0)与空值
- 资金：主力净流入 net_mf_amount 分组求和（万元）
- 市值：行业总市值求和（万元）
命令：python build_industry.py [YYYY-MM-DD]
"""
import logging
import statistics
import sys
from collections import defaultdict

import config
import db
from raw_schema import ensure_raw_tables

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

_PREFIX_IN = ",".join(f"'{p}'" for p in config.A_SHARE_PREFIX)
SQL = f"""
SELECT sb.industry, d.pct_chg, b.pe_ttm, b.pb,
       mf.net_mf_amount, b.total_mv
FROM ts_raw_daily d
JOIN ts_stock_basic sb ON sb.ts_code = d.ts_code
LEFT JOIN ts_raw_daily_basic b ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
LEFT JOIN ts_raw_moneyflow mf ON mf.ts_code = d.ts_code AND mf.trade_date = d.trade_date
WHERE d.trade_date = %s AND SUBSTRING(d.ts_code,1,3) IN ({_PREFIX_IN})
  AND sb.industry IS NOT NULL AND sb.industry <> ''
"""
COLS = ["industry", "trade_date", "n", "avg_pct_chg", "median_pe_ttm",
        "median_pb", "net_mf_amount", "total_mv"]


def _median(values):
    vals = [v for v in values if v is not None]
    return round(statistics.median(vals), 4) if vals else None


def run(trade_date=None):
    conn = db.get_conn()
    ensure_raw_tables(conn)
    if not trade_date:
        trade_date = db.max_value(conn, config.T_RAW_DAILY, "trade_date")
    recs = db.query(conn, SQL, (trade_date,))

    groups = defaultdict(lambda: {"pct": [], "pe": [], "pb": [], "mf": 0.0, "mv": 0.0})
    for industry, pct, pe, pb, mf, mv in recs:
        g = groups[industry]
        if pct is not None:
            g["pct"].append(pct)
        if pe is not None and pe > 0:
            g["pe"].append(pe)
        if pb is not None and pb > 0:
            g["pb"].append(pb)
        if mf is not None:
            g["mf"] += mf
        if mv is not None:
            g["mv"] += mv

    rows = []
    for industry, g in groups.items():
        rows.append([
            industry, trade_date, len(g["pct"]),
            round(statistics.mean(g["pct"]), 4) if g["pct"] else None,
            _median(g["pe"]), _median(g["pb"]),
            round(g["mf"], 2), round(g["mv"], 2)])
    n = db.upsert(conn, config.T_INDUSTRY_DAILY, COLS, rows,
                  update_cols=[c for c in COLS if c not in ("industry", "trade_date")])
    conn.close()
    logging.info("行业聚合 %d 个行业（%s）", n, trade_date)
    return n


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
