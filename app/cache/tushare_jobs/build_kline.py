#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用未复权日线 + 复权因子，本地精确计算 qfq/hfq 并落 cn_stock_daily_kline。

官方精确公式（doc 146）：
  qfq = 当日价 × 当日因子 / 最新因子
  hfq = 当日价 × 当日因子
口径：volume 手（不随复权变）；amount 千元→元 ×1000；p_change/amplitude 为比率。
命令：python build_kline.py [YYYY-MM-DD]
"""
import logging
import sys

import config
import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

JOIN_SQL = """
SELECT d.ts_code, d.trade_date, d.open, d.high, d.low, d.close, d.pre_close,
       d.vol, d.amount, d.pct_chg,
       a.adj_factor  AS f_today,
       pa.adj_factor AS f_prev,
       la.adj_factor AS f_latest,
       b.turnover_rate AS turnover,
       sb.name AS name
FROM ts_raw_daily d
LEFT JOIN ts_adj_factor a
       ON d.ts_code = a.ts_code AND a.trade_date = d.trade_date
LEFT JOIN ts_adj_factor pa ON pa.ts_code = d.ts_code AND pa.trade_date = (
       SELECT MAX(trade_date) FROM ts_adj_factor x
       WHERE x.ts_code = d.ts_code AND x.trade_date < d.trade_date)
LEFT JOIN ts_adj_factor la ON la.ts_code = d.ts_code AND la.trade_date = (
       SELECT MAX(trade_date) FROM ts_adj_factor x WHERE x.ts_code = d.ts_code)
LEFT JOIN ts_raw_daily_basic b
       ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
LEFT JOIN ts_stock_basic sb ON sb.ts_code = d.ts_code
WHERE d.trade_date = %s
"""
COLS = ["code", "name", "date", "adjust", "open", "close", "high", "low",
        "volume", "amount", "amplitude", "p_change", "change_amount", "turnover"]


def _calc(r, mode):
    (ts_code, tdate, o0, h0, l0, c0, pc0, vol, amt, pct,
     f_today, f_prev, f_latest, turnover, name) = r
    if f_today is None or f_latest is None:
        return None
    if mode == "qfq":
        f = f_today / f_latest
        pf = (f_prev / f_latest) if f_prev else f
    elif mode == "hfq":
        f = f_today
        pf = f_prev if f_prev else f_today
    else:  # none
        f, pf = 1.0, 1.0
    o, h, l, c = o0 * f, h0 * f, l0 * f, c0 * f
    pre_close = pc0 * pf
    change_amount = c - pre_close
    amplitude = (h0 - l0) / pc0 * 100.0 if pc0 else None
    amount_yuan = amt * 1000.0 if amt is not None else None
    return (db.to_code(ts_code), name, tdate, mode, round(o, 4), round(c, 4),
            round(h, 4), round(l, 4), vol, amount_yuan,
            round(amplitude, 4) if amplitude is not None else None,
            pct, round(change_amount, 4), turnover)


def run(trade_date=None):
    conn = db.get_conn()
    if not trade_date:
        trade_date = db.max_value(conn, config.T_RAW_DAILY, "trade_date")
    logging.info("计算复权 K 线：%s", trade_date)
    recs = db.query(conn, JOIN_SQL, (trade_date,))
    out = []
    skipped = 0
    for r in recs:
        if not db.is_a_share(db.to_code(r[0])):
            continue
        for mode in ("qfq", "hfq"):
            row = _calc(r, mode)
            if row is None:
                skipped += 1
                continue
            out.append(row)
    n = db.upsert(conn, config.T_KLINE, COLS, out,
                  update_cols=[c for c in COLS if c not in ("code", "date", "adjust")])
    conn.close()
    logging.info("daily_kline 刷新 %d 行（因子缺失跳过 %d）", n, skipped)
    return n


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
