#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热修后只读核验：最新日分布、龙佰文本、历史超龄预案、启用与状态机未受影响。"""
import db

conn = db.get_conn()
try:
    print("== 最新日 next_status 分布 ==")
    for r in db.query(conn, """
        SELECT JSON_UNQUOTE(JSON_EXTRACT(dividend_info,'$.next_status')) st, COUNT(*)
        FROM watch_signal_daily WHERE trade_date='2026-11-27'
        GROUP BY st ORDER BY 2 DESC"""):
        print(" ", r)

    print("== 002601 最新日 dividend_info ==")
    print(" ", db.query(conn, """
        SELECT dividend_info FROM watch_signal_daily
        WHERE trade_date='2026-11-27' AND ts_code='002601.SZ'""")[0][0])

    print("== 全区间仍含“2023中期方案”文本的行数（期望0） ==")
    print(" ", db.query(conn, """
        SELECT COUNT(*) FROM watch_signal_daily
        WHERE trade_date BETWEEN '2025-11-18' AND '2026-11-27'
          AND dividend_info LIKE '%2023中期方案%'""")[0][0])

    print("== 全区间 proposed 且方案年份早于信号年-1 的超龄行（期望0） ==")
    print(" ", db.query(conn, """
        SELECT COUNT(*) FROM watch_signal_daily
        WHERE trade_date BETWEEN '2025-11-18' AND '2026-11-27'
          AND JSON_UNQUOTE(JSON_EXTRACT(dividend_info,'$.next_status'))='proposed'
          AND CAST(LEFT(JSON_UNQUOTE(JSON_EXTRACT(dividend_info,'$.next_period')),4) AS UNSIGNED)
              < YEAR(trade_date)-1""")[0][0])

    print("== 启用数 / 状态机行数（backfill 不应改状态） ==")
    print("  enabled:", db.query(conn,
        "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
    print("  state rows:", db.query(conn,
        "SELECT COUNT(*) FROM watch_alert_state")[0][0])
    print("  state last_alert dist:", db.query(conn,
        "SELECT last_alert_date,COUNT(*) FROM watch_alert_state GROUP BY 1 ORDER BY 1"))
finally:
    conn.close()
print("VERIFY_DONE")
