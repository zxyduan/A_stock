#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：当前启用池构成、两个红利指数覆盖与重叠。"""
import db

conn = db.get_conn()
try:
    print("== enabled=1 按 strategy_tag ==")
    for r in db.query(conn, """
        SELECT strategy_tag, COUNT(*) FROM cfg_watchlist
        WHERE enabled=1 GROUP BY strategy_tag ORDER BY 2 DESC"""):
        print(" ", r)

    print("== enabled=1 个股 / ETF（按代码前缀粗分） ==")
    for r in db.query(conn, """
        SELECT CASE
                 WHEN ts_code REGEXP '^(5|15|16|18)' THEN 'ETF/基金'
                 ELSE '个股' END k,
               COUNT(*)
        FROM cfg_watchlist WHERE enabled=1 GROUP BY k"""):
        print(" ", r)

    print("== 停用 ==")
    for r in db.query(conn, """
        SELECT strategy_tag, COUNT(*) FROM cfg_watchlist
        WHERE enabled=0 GROUP BY strategy_tag"""):
        print(" ", r)

    print("== cfg_index_constituent 最新期成分数 ==")
    for r in db.query(conn, """
        SELECT t.index_code, t.md, COUNT(DISTINCT c.con_code)
        FROM cfg_index_constituent c
        JOIN (SELECT index_code, MAX(trade_date) md
              FROM cfg_index_constituent GROUP BY index_code) t
          ON t.index_code=c.index_code AND t.md=c.trade_date
        GROUP BY t.index_code, t.md"""):
        print(" ", r)

    print("== 两指数沪深成分并集 vs 池内 ==")
    idx_codes = [x[0] for x in db.query(
        conn, "SELECT DISTINCT index_code FROM cfg_index_constituent")]
    print("  idx:", idx_codes)
    if idx_codes:
        ph = ",".join(["%s"] * len(idx_codes))
        latest_dates = db.query(conn, """
            SELECT index_code, MAX(trade_date) FROM cfg_index_constituent
            GROUP BY index_code""")
        date_map = dict(latest_dates)
        cond = " OR ".join(
            ["(index_code=%s AND trade_date=%s)"] * len(idx_codes))
        params = []
        for ic in idx_codes:
            params.extend([ic, date_map[ic]])
        uni = db.query(conn, f"""
            SELECT DISTINCT con_code FROM cfg_index_constituent
            WHERE ({cond}) AND con_code NOT LIKE '%%.BJ'""",
            tuple(params))
        uni = {r[0] for r in uni}
        print("  两指数沪深并集:", len(uni))

        enabled = {r[0] for r in db.query(
            conn, "SELECT ts_code FROM cfg_watchlist WHERE enabled=1")}
        print("  其中已在启用池:", len(uni & enabled))
        print("  指数内未在池:", len(uni - enabled))

        # 旧 dividend 标签与指数的关系
        old = {r[0] for r in db.query(
            conn,
            "SELECT ts_code FROM cfg_watchlist WHERE enabled=1 "
            "AND strategy_tag='dividend'")}
        print("  旧dividend个股:", len(old),
              " 属于两指数:", len(old & uni),
              " 不在两指数:", len(old - uni))

        didx = {r[0] for r in db.query(
            conn,
            "SELECT ts_code FROM cfg_watchlist WHERE enabled=1 "
            "AND strategy_tag='dividend_index'")}
        print("  dividend_index:", len(didx),
              " 全部落在指数并集:", len(didx - uni) == 0)
finally:
    conn.close()
print("SCOPE_DONE")
