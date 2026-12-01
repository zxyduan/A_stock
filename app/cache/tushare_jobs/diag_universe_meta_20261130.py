#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：全市场候选筛选所需表结构/新鲜度/单位探查。"""
import db

conn = db.get_conn()
try:
    print("== 相关表 ==")
    for r in db.query(conn, "SHOW TABLES"):
        t = r[0]
        if any(k in t.lower() for k in
               ("stock", "basic", "dividend", "spot", "etf", "index")):
            print(" ", t)

    for t in ("cn_stock_daily_kline", "ts_raw_daily_basic", "ts_dividend"):
        print(f"== COLUMNS {t} ==")
        try:
            for r in db.query(conn, f"SHOW COLUMNS FROM {t}"):
                print("   ", r[0], r[1])
        except Exception as e:
            print("    ERR", e)

    print("== kline 新鲜度/adjust ==")
    for r in db.query(conn, """
        SELECT adjust, MAX(date), COUNT(DISTINCT code)
        FROM cn_stock_daily_kline GROUP BY adjust"""):
        print(" ", r)

    print("== daily_basic 新鲜度 ==")
    print(" ", db.query(conn, """
        SELECT MAX(trade_date), COUNT(*), COUNT(DISTINCT ts_code)
        FROM ts_raw_daily_basic"""))

    print("== dividend 覆盖 ==")
    print(" ", db.query(conn, """
        SELECT COUNT(*), COUNT(DISTINCT ts_code),
               MIN(ex_date), MAX(ex_date) FROM ts_dividend"""))

    print("== amount 单位校准 600519 近3日 ==")
    for r in db.query(conn, """
        SELECT date, close, volume, amount
        FROM cn_stock_daily_kline
        WHERE code='600519' AND adjust='qfq'
        ORDER BY date DESC LIMIT 3"""):
        print(" ", r)

    print("== 名称列定位 ==")
    for r in db.query(conn, """
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema=DATABASE()
          AND column_name IN ('name','stock_name','sec_name','cn_name','display_name')
        ORDER BY table_name"""):
        print(" ", r)
finally:
    conn.close()
print("META_DONE")
