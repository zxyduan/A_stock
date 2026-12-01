#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：风险标记体系可用数据盘点（全表 + 关键表列 + 日期新鲜度）。"""
import db

conn = db.get_conn()
try:
    tables = [r[0] for r in db.query(conn, "SHOW TABLES")]
    print("== ALL TABLES (%d) ==" % len(tables))
    for t in tables:
        print(" ", t)

    print("\n== information_schema 行数/更新时间 ==")
    for r in db.query(conn, """
        SELECT table_name, table_rows, update_time
        FROM information_schema.tables
        WHERE table_schema=DATABASE() ORDER BY table_name"""):
        print(" ", r)

    candidates = [
        "cn_stock_selection", "cn_stock_fund_flow",
        "cn_stock_fund_flow_industry", "cn_stock_event", "cn_stock_holder",
        "cn_stock_dividend", "cn_stock_bonus", "cn_stock_lhb",
        "cn_stock_blocktrade", "cn_stock_spot", "cn_etf_spot",
        "ts_stock_basic", "cn_stock_valuation_daily",
        "bak_stock_20261128", "cfg_watchlist", "watch_alert_state",
        "watch_signal_daily", "ts_dividend",
    ]
    date_pref = ["trade_date", "date", "event_date", "end_date",
                 "report_date", "ex_dividend_date", "ann_date",
                 "list_date", "updated_at"]
    for t in candidates:
        if t not in tables:
            print(f"\n== {t}: 不存在 ==")
            continue
        print(f"\n== COLS {t} ==")
        cols = []
        for c in db.query(conn, f"SHOW COLUMNS FROM `{t}`"):
            cols.append(c[0])
            print("   ", c[0], c[1])
        dc = next((x for x in date_pref if x in cols), None)
        if dc:
            try:
                mx = db.query(
                    conn, f"SELECT MAX(`{dc}`) FROM `{t}`")[0][0]
                print(f"    MAX({dc}) = {mx}")
            except Exception as e:
                print("    MAX ERR:", e)

    # ts_stock_basic 样例（上市状态/名称/行业）
    if "ts_stock_basic" in tables:
        print("\n== ts_stock_basic 样例 3 行 ==")
        try:
            for r in db.query(conn, "SELECT * FROM ts_stock_basic LIMIT 3"):
                print(" ", r)
        except Exception as e:
            print("  sample err", e)
finally:
    conn.close()
print("RISK_AUDIT_DONE")
