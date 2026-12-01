#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 daily + daily_basic + stock_basic 映射到每日截面 cn_stock_spot 与估值表。

单位换算：市值/股本 万元/万股 → 元/股 ×10000；amount 千元→元 ×1000。
spot 采用「先删当日再插」，不依赖主键即可幂等重跑；财务类字段本期留空。
命令：python build_spot_val.py [YYYY-MM-DD]
"""
import logging
import sys

import config
import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

JOIN_SQL = """
SELECT d.ts_code, d.trade_date, d.open, d.high, d.low, d.close, d.pre_close,
       d.vol, d.amount, d.pct_chg, d.change,
       b.turnover_rate, b.volume_ratio, b.pe, b.pe_ttm, b.pb, b.ps_ttm,
       b.total_share, b.float_share, b.total_mv, b.circ_mv,
       sb.name, sb.industry, sb.list_date
FROM ts_raw_daily d
LEFT JOIN ts_raw_daily_basic b ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
LEFT JOIN ts_stock_basic sb ON sb.ts_code = d.ts_code
WHERE d.trade_date = %s
"""
SPOT_COLS = ["date", "code", "name", "new_price", "change_rate", "ups_downs",
             "volume", "deal_amount", "amplitude", "turnoverrate", "volume_ratio",
             "open_price", "high_price", "low_price", "pre_close_price",
             "pe9", "pe", "pbnewmrq", "total_shares", "free_shares",
             "total_market_cap", "free_cap", "industry", "listing_date"]
VAL_COLS = ["code", "date", "pe9", "pbnewmrq", "ps9", "source"]


def run(trade_date=None):
    conn = db.get_conn()
    if not trade_date:
        trade_date = db.max_value(conn, config.T_RAW_DAILY, "trade_date")
    recs = db.query(conn, JOIN_SQL, (trade_date,))

    spot_rows, val_rows = [], []
    for r in recs:
        (ts_code, tdate, o, h, l, c, pc, vol, amt, pct, chg,
         turnover, vr, pe, pe_ttm, pb, ps_ttm, tshare, fshare, tmv, cmv,
         name, industry, list_date) = r
        code = db.to_code(ts_code)
        if not db.is_a_share(code):
            continue
        amplitude = (h - l) / pc * 100.0 if pc else None
        spot_rows.append([
            tdate, code, name, c, pct, chg, vol,
            amt * 1000.0 if amt is not None else None,
            round(amplitude, 4) if amplitude is not None else None,
            turnover, vr, o, h, l, pc, pe_ttm, pe, pb,
            tshare * 10000.0 if tshare is not None else None,
            fshare * 10000.0 if fshare is not None else None,
            tmv * 10000.0 if tmv is not None else None,
            cmv * 10000.0 if cmv is not None else None,
            industry, list_date])
        val_rows.append([code, tdate, pe_ttm, pb, ps_ttm, "tushare"])

    # spot：先删当日再插（当日已清空），保证幂等
    with conn.cursor() as cur:
        cur.execute("DELETE FROM `%s` WHERE date=%%s" % config.T_SPOT, (trade_date,))
        ph = ",".join(["%s"] * len(SPOT_COLS))
        sql = f"INSERT INTO `{config.T_SPOT}` " \
              f"({','.join(f'`{c}`' for c in SPOT_COLS)}) VALUES ({ph})"
        clean = [[db._clean(v) for v in row] for row in spot_rows]
        cur.executemany(sql, clean)
    conn.commit()
    n_val = db.upsert(conn, config.T_VALUATION, VAL_COLS, val_rows,
                      update_cols=["pe9", "pbnewmrq", "ps9", "source"])
    conn.close()
    logging.info("spot 重建 %d 行；valuation 刷新 %d 行（%s）",
                 len(spot_rows), n_val, trade_date)
    return len(spot_rows)


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
