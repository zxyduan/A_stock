#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：天健集团来源/指数成分/股息率口径，及全池 dv_ttm 分布。"""
import db

conn = db.get_conn()


def q(sql, args=None):
    return db.query(conn, sql, args)


try:
    print("== cfg_watchlist columns ==")
    print(" ", [r[0] for r in q("SHOW COLUMNS FROM cfg_watchlist")])

    print("== 000090 cfg_watchlist ==")
    for r in q("SELECT * FROM cfg_watchlist WHERE ts_code LIKE '000090%'"):
        print(" ", r)

    print("== cfg_index_constituent columns ==")
    try:
        cols = [r[0] for r in q("SHOW COLUMNS FROM cfg_index_constituent")]
        print(" ", cols)
        print("== 000090 in cfg_index_constituent ==")
        rows = q("SELECT * FROM cfg_index_constituent WHERE ts_code LIKE '000090%'")
        for r in rows:
            print(" ", r)
        if not rows:
            print("  NOT IN红利指数成分表")
        print("== index table 分布 ==")
        for r in q("SELECT index_code, COUNT(*) FROM cfg_index_constituent GROUP BY index_code"):
            print(" ", r)
    except Exception as e:
        print("  cfg_index_constituent ERR:", e)

    print("== 000090 latest signal ==")
    for r in q("""SELECT trade_date,state,close_qfq,dv_ttm,pe_ttm,
                         support_1_type,support_1,dividend_info
                  FROM watch_signal_daily WHERE ts_code='000090.SZ'
                  ORDER BY trade_date DESC LIMIT 1"""):
        print(" ", r)

    print("== enabled 池按 tag 的 dv_ttm 分布(2026-11-27) ==")
    for r in q("""
        SELECT w.strategy_tag, COUNT(*) n,
               SUM(s.dv_ttm IS NULL) null_n,
               SUM(s.dv_ttm < 2) lt2,
               SUM(s.dv_ttm >= 2 AND s.dv_ttm < 3) b2_3,
               SUM(s.dv_ttm >= 3 AND s.dv_ttm < 4) b3_4,
               SUM(s.dv_ttm >= 4) ge4,
               ROUND(MIN(s.dv_ttm),2) mn,
               ROUND(MAX(s.dv_ttm),2) mx
        FROM cfg_watchlist w
        LEFT JOIN watch_signal_daily s
          ON s.ts_code=w.ts_code AND s.trade_date='2026-11-27'
        WHERE w.enabled=1
        GROUP BY w.strategy_tag ORDER BY n DESC"""):
        print(" ", r)

    print("== dividend_index 标签 dv_ttm 最低 15 ==")
    for r in q("""
        SELECT w.ts_code,w.name,ROUND(s.dv_ttm,2) dv,s.state
        FROM cfg_watchlist w
        JOIN watch_signal_daily s
          ON s.ts_code=w.ts_code AND s.trade_date='2026-11-27'
        WHERE w.enabled=1 AND w.strategy_tag='dividend_index'
          AND s.dv_ttm IS NOT NULL
        ORDER BY s.dv_ttm ASC LIMIT 15"""):
        print(" ", r)

    print("== 旧 dividend 标签 dv_ttm 最低 15 ==")
    for r in q("""
        SELECT w.ts_code,w.name,ROUND(s.dv_ttm,2) dv,s.state
        FROM cfg_watchlist w
        JOIN watch_signal_daily s
          ON s.ts_code=w.ts_code AND s.trade_date='2026-11-27'
        WHERE w.enabled=1 AND w.strategy_tag='dividend'
          AND s.dv_ttm IS NOT NULL
        ORDER BY s.dv_ttm ASC LIMIT 15"""):
        print(" ", r)
finally:
    conn.close()
print("DIAG_DONE")
