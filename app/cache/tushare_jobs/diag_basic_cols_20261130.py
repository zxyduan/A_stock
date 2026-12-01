#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：确认市值/换手/量比字段与单位、日线可用列。"""
import db

conn = db.get_conn()
try:
    print("== ts_raw_daily_basic columns ==")
    cols = [r[0] for r in db.query(conn, "SHOW COLUMNS FROM ts_raw_daily_basic")]
    print(" ", cols)

    print("== 最新日样例 000672/000895/510880 ==")
    latest = db.query(conn, "SELECT MAX(trade_date) FROM ts_raw_daily_basic")[0][0]
    print("  latest:", latest)
    want = [c for c in ("ts_code", "trade_date", "total_mv", "circ_mv",
                        "dv_ttm", "turnover_rate", "turnover_rate_f",
                        "volume_ratio", "pe_ttm") if c in cols]
    ph = ",".join(["%s"] * 3)
    for r in db.query(
            conn,
            f"SELECT {','.join(want)} FROM ts_raw_daily_basic "
            f"WHERE trade_date=%s AND ts_code IN ({ph})",
            (latest, "000672.SZ", "000895.SZ", "510880.SH")):
        print(" ", r)

    print("== cn_stock_daily_kline columns ==")
    kcols = [r[0] for r in db.query(conn, "SHOW COLUMNS FROM cn_stock_daily_kline")]
    print(" ", kcols)

    print("== 000672 近250日量价可用行数 ==")
    for r in db.query(conn, """
        SELECT COUNT(*), MIN(date), MAX(date) FROM cn_stock_daily_kline
        WHERE code='000672' AND adjust='qfq' AND date>='2025-11-18'"""):
        print(" ", r)
finally:
    conn.close()
print("DIAG_COLS_DONE")
