#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场涨跌停/一字板情绪统计（基于官方 stk_limit 真实涨跌停价）。

口径（实测固定，严禁手工推断）：
- 涨跌停价取自 ts_stk_limit（Tushare stk_limit，doc183，交易所真实价格），
  不再用名称/代码推断（ST 双创 20%、个别 ST 仍 10%、创业板历史分界、舍入等
  手工规则均不可靠，已实测否决）。
- 涨停：close ≥ up_limit；跌停：close ≤ down_limit（容差 0.001）。
- 一字板：达涨跌停且 open=close、high=low。
- 仅统计 config.A_SHARE_PREFIX 白名单；收盘口径，不含盘中炸板。
命令：python build_sentiment.py [YYYY-MM-DD]
"""
import logging
import sys

import config
import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DDL = """CREATE TABLE IF NOT EXISTS `ts_market_sentiment` (
  `trade_date` date NOT NULL, `total` int, `n_flat` int, `n_up` int,
  `n_limit_up` int, `n_oneword_up` int, `n_down` int, `n_limit_down` int,
  `n_oneword_down` int, `limit_up_total` int, `limit_down_total` int,
  PRIMARY KEY (`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
COLS = ["trade_date", "total", "n_flat", "n_up", "n_limit_up", "n_oneword_up",
        "n_down", "n_limit_down", "n_oneword_down", "limit_up_total", "limit_down_total"]

PRICE_TOL = 0.001
_PREFIX_IN = ",".join(f"'{p}'" for p in config.A_SHARE_PREFIX)
JOIN_SQL = f"""
SELECT d.ts_code, d.open, d.high, d.low, d.close, d.pre_close,
       l.up_limit, l.down_limit
FROM ts_raw_daily d
LEFT JOIN ts_stk_limit l ON l.ts_code = d.ts_code AND l.trade_date = d.trade_date
WHERE d.trade_date = %s AND SUBSTRING(d.ts_code,1,3) IN ({_PREFIX_IN})
"""


def _classify(recs):
    cnt = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0}
    total = 0
    for ts_code, o, h, l, c, pre, up, dn in recs:
        code = db.to_code(ts_code)
        if not db.is_a_share(code) or c is None:
            continue
        total += 1
        # up/dn 为 None：官方无涨跌停价（重组边界/新股前5日无涨跌幅限制），
        # 不计涨跌停，按实际涨跌归类。
        is_up = up is not None and c >= up - PRICE_TOL
        is_dn = dn is not None and c <= dn + PRICE_TOL
        oneword = (o is not None and h is not None and l is not None
                   and abs(o - c) <= PRICE_TOL and abs(h - l) <= PRICE_TOL)
        if is_up:
            cnt[2] += 1
            if oneword:
                cnt[3] += 1
        elif is_dn:
            cnt[5] += 1
            if oneword:
                cnt[6] += 1
        elif c > pre:
            cnt[1] += 1
        elif c < pre:
            cnt[4] += 1
        else:
            cnt[0] += 1
    return total, cnt


def run(trade_date=None):
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()
    if not trade_date:
        trade_date = db.max_value(conn, "ts_raw_daily", "trade_date")

    recs = db.query(conn, JOIN_SQL, (trade_date,))
    total, cnt = _classify(recs)
    row = [trade_date, total, cnt[0], cnt[1], cnt[2], cnt[3], cnt[4], cnt[5], cnt[6],
           cnt[2] + cnt[3], cnt[5] + cnt[6]]
    n = db.upsert(conn, "ts_market_sentiment", COLS, [row],
                  update_cols=[c for c in COLS if c != "trade_date"])
    conn.close()
    logging.info("情绪统计 %s：涨停 %d（一字 %d），跌停 %d（一字 %d），共 %d 只",
                 trade_date, cnt[2], cnt[3], cnt[5], cnt[6], total)
    return n


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
