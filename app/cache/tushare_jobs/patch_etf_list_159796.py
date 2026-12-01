#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 159796 加入 etf_list.ETF_LIST（每日自动更新），并导出其 qfq CSV 供技术分析。"""
import csv
import io
import py_compile
import sys

import db

J = "/data/InStock/instock/cache/tushare_jobs"
LP = J + "/etf_list.py"
CSVP = J + "/etf159796_qfq_20261201.csv"

src = io.open(LP, encoding="utf-8").read()
if '"159796"' in src:
    print("[ABORT] 159796 already in etf_list; no change.")
    sys.exit(3)

OLD = '    ("515030", "新能源车ETF"),'
NEW = ('    ("515030", "新能源车ETF"),\n'
       '    ("159796", "电池50ETF"),  # 2026-12-01 新增：汇添富中证电池主题ETF')
if src.count(OLD) != 1:
    print("[ABORT] anchor count != 1")
    sys.exit(3)
io.open(LP, "w", encoding="utf-8").write(src.replace(OLD, NEW, 1))
py_compile.compile(LP, doraise=True)
print("[OK] etf_list patched & compiled; 159796 added.")

conn = db.get_conn()
try:
    rows = db.query(
        conn,
        "SELECT date,open,high,low,close,volume FROM cn_etf_daily_kline "
        "WHERE code='159796' AND adjust='qfq' ORDER BY date")
finally:
    conn.close()
with open(CSVP, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["date", "open", "high", "low", "close", "volume"])
    for r in rows:
        w.writerow(r)
print("[OK] exported", len(rows), "rows ->", CSVP)
