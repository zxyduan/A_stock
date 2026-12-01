#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读取数：宁德时代300750 + 新能源车ETF515030，导出CSV并打印关键摘要。仅 SELECT。"""
import csv
import statistics

import db

CONN = db.get_conn()
OUT = "/data/InStock/instock/cache/tushare_jobs"
CATL = "300750.SZ"
ETF = "515030"


def q(sql, args=None):
    return db.query(CONN, sql, args)


def pct_rank(arr, v):
    if not arr or v is None:
        return None
    return round(sum(1 for x in arr if x <= v) / len(arr) * 100, 1)


# ---------------- 宁德时代：日线（后复权口径 raw*factor） ----------------
rows = q(
    """SELECT d.trade_date,d.open,d.high,d.low,d.close,d.vol,d.amount,d.pct_chg,a.adj_factor
       FROM ts_raw_daily d
       LEFT JOIN ts_adj_factor a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
       WHERE d.ts_code=%s ORDER BY d.trade_date DESC LIMIT 300""",
    (CATL,))
rows = list(reversed(rows))
with open(OUT + "/catl_hfq_20261201.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["date", "open", "high", "low", "close", "volume"])
    for r in rows:
        fac = r[8] or 1.0
        w.writerow([r[0], r[1] * fac, r[2] * fac, r[3] * fac, r[4] * fac, r[5]])
print("== CATL kline rows", len(rows), "latest", rows[-1][0])
for r in rows[-6:]:
    print("CATL", r[0], "close", r[4], "pct", r[7],
          "amount_yi", round((r[6] or 0) / 1e5, 2))

# ---------------- 宁德：估值 ----------------
b = q(
    """SELECT trade_date,pe_ttm,pb,dv_ttm,total_mv,turnover_rate,volume_ratio
       FROM ts_raw_daily_basic WHERE ts_code=%s ORDER BY trade_date DESC LIMIT 5""",
    (CATL,))
print("== CATL basic recent")
for x in b:
    print("BASIC", x)
hist = q(
    """SELECT trade_date,pe_ttm,pb FROM ts_raw_daily_basic
       WHERE ts_code=%s AND trade_date>=%s ORDER BY trade_date""",
    (CATL, "2021-12-01"))
pes = sorted([x[1] for x in hist if x[1]])
pbs = sorted([x[2] for x in hist if x[2]])
cur_pe, cur_pb = b[0][1], b[0][2]
print("PE 5yr pct", pct_rank(pes, cur_pe),
      "min/med/max", round(min(pes), 2), round(statistics.median(pes), 2), round(max(pes), 2))
print("PB 5yr pct", pct_rank(pbs, cur_pb),
      "min/med/max", round(min(pbs), 2), round(statistics.median(pbs), 2), round(max(pbs), 2))
print("total_mv yi", round((b[0][4] or 0) / 1e4, 1))

# ---------------- 宁德：资金流（万元 -> 亿） ----------------
mf = q(
    """SELECT trade_date,net_mf_amount FROM ts_raw_moneyflow
       WHERE ts_code=%s ORDER BY trade_date DESC LIMIT 60""",
    (CATL,))
mf = list(reversed(mf))
print("== CATL moneyflow net (yi)")
for n in (5, 20, 60):
    seg = mf[-n:]
    print(f"MF {n}d", round(sum(x[1] for x in seg if x[1]) / 1e4, 2))

# ---------------- ETF 515030（表内 qfq） ----------------
e = q(
    """SELECT date,open,high,low,close,volume,amount,p_change,turnover
       FROM cn_etf_daily_kline WHERE code=%s AND adjust='qfq'
       ORDER BY date DESC LIMIT 300""",
    (ETF,))
e = list(reversed(e))
with open(OUT + "/etf515030_qfq_20261201.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["date", "open", "high", "low", "close", "volume"])
    for r in e:
        w.writerow([r[0], r[1], r[2], r[3], r[4], r[5]])
print("== ETF rows", len(e), "latest", e[-1][0])
for r in e[-6:]:
    print("ETF", r[0], "close", r[4], "pct", r[7],
          "amount_yi", round((r[6] or 0) / 1e8, 3), "turnover", r[8])
hi = max(r[2] for r in e)
lo = min(r[3] for r in e)
cur = e[-1][4]
print("ETF 300d hi/lo/cur/pos_pct", round(hi, 3), round(lo, 3),
      round(cur, 3), round((cur - lo) / (hi - lo) * 100, 1))
