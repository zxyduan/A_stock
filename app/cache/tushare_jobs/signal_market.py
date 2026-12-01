#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大盘信号引擎（8 宽基，M1–M6，双向），落 ts_signal_market。

口径要点：
- 无未来函数：所有特征状态按日期递推，窗口右端点恒为 t；情绪为全市场按日期关联。
- 收益率统一用比率：pct_chg（百分数）/100；与 signal_config 的比率阈值对齐。
- 条件无效（特征 None / 窗口未满）不计入有效权重，由通用评分函数处理。
命令：python signal_market.py
"""
import logging
from collections import deque

import db
import signal_config as cfg
import signal_common as sc
import signal_score as ss

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

COLS = ["trade_date", "index_code", "direction", "score",
        "coverage", "label", "hit_flags"]

DDL = """CREATE TABLE IF NOT EXISTS `ts_signal_market` (
  `trade_date` date NOT NULL, `index_code` varchar(12) NOT NULL,
  `direction` varchar(8) NOT NULL, `score` double, `coverage` double,
  `label` varchar(8), `hit_flags` varchar(255),
  PRIMARY KEY (`trade_date`,`index_code`,`direction`))
  ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


def _load(conn):
    daily = db.query(
        conn,
        "SELECT ts_code, trade_date, close, pct_chg, vol "
        "FROM ts_index_daily ORDER BY ts_code, trade_date")
    basic = db.query(
        conn,
        "SELECT ts_code, trade_date, pe_ttm FROM ts_index_dailybasic")
    sent = db.query(
        conn,
        "SELECT trade_date, n_limit_up, n_limit_down FROM ts_market_sentiment")
    basic_map = {(tc, td): pe for tc, td, pe in basic}
    sent_map = {td: (up, dn) for td, up, dn in sent}
    groups = {}
    for row in daily:
        groups.setdefault(row[0], []).append(row)
    return groups, basic_map, sent_map


def _eval_index(ts_code, rows, basic_map, sent_map):
    eq_close = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
    eq_pe = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
    ma250 = sc.RollingMean(cfg.WINDOW["ma_long"])
    ma60 = sc.RollingMean(cfg.WINDOW["ma_mid"])
    ma_vol20 = sc.RollingMean(cfg.WINDOW["vol_ma"])
    ret5 = sc.RollingReturn(cfg.WINDOW["ret_short"])
    rq_up = sc.RollingQuantile(cfg.WINDOW["quantile_rolling"])
    prev_closes = deque(maxlen=3)    # 当日之前的近 3 日收盘
    prev_dn = deque(maxlen=4)        # 当日之前的近 4 日跌停数

    out = []
    for _tc, tdate, close, pct_chg, vol in rows:
        pe_ttm = basic_map.get((ts_code, tdate))
        n_up, n_dn = sent_map.get(tdate, (None, None))
        pct = pct_chg / 100.0 if pct_chg is not None else None

        q_close = eq_close.update(close)
        q_pe = eq_pe.update(pe_ttm)
        m250 = ma250.update(close)
        m60 = ma60.update(close)
        mvol = ma_vol20.update(vol)
        r5 = ret5.update(close)
        q_up = rq_up.update(n_up)

        hit_b, valid_b = {}, {}
        hit_t, valid_t = {}, {}

        # M1：close 扩展分位
        valid_b["M1"] = valid_t["M1"] = q_close is not None
        if valid_b["M1"]:
            hit_b["M1"] = sc.compare(q_close, "<=", cfg.Q_BOTTOM)
            hit_t["M1"] = sc.compare(q_close, ">=", cfg.Q_TOP)

        # M2：pe_ttm 扩展分位
        valid_b["M2"] = valid_t["M2"] = q_pe is not None
        if valid_b["M2"]:
            hit_b["M2"] = sc.compare(q_pe, "<=", cfg.Q_BOTTOM)
            hit_t["M2"] = sc.compare(q_pe, ">=", cfg.Q_TOP)

        # M3：close/MA250 −1
        dev = close / m250 - 1.0 if m250 else None
        valid_b["M3"] = valid_t["M3"] = dev is not None
        if valid_b["M3"]:
            hit_b["M3"] = sc.compare(dev, "<=", cfg.MARKET_RULES["M3"]["bottom"][1])
            hit_t["M3"] = sc.compare(dev, ">=", cfg.MARKET_RULES["M3"]["top"][1])

        # M4-bottom：ret5≤−0.05 且近 3 日未创新低
        prev_closes_valid = [x for x in prev_closes if x is not None]
        no_new_low = (close is not None and len(prev_closes_valid) == 3
                      and close > min(prev_closes_valid))
        valid_b["M4"] = (r5 is not None and close is not None
                         and len(prev_closes_valid) == 3)
        if valid_b["M4"]:
            hit_b["M4"] = sc.compare(r5, "<=", cfg.MARKET_RULES["M4"]["bottom"]["ret5_max"]) \
                and no_new_low

        # M4-top：放量（vol≥MA20量×1.5）且涨幅≤0.3%（滞涨）
        valid_t["M4"] = mvol is not None and pct is not None and vol is not None
        if valid_t["M4"]:
            vol_ratio = vol / mvol
            hit_t["M4"] = sc.compare(vol_ratio, ">=",
                                     cfg.MARKET_RULES["M4"]["top"]["vol_ratio_min"]) \
                and sc.compare(pct, "<=", cfg.MARKET_RULES["M4"]["top"]["pct_max"])

        # M5-bottom：缩量 vol≤MA20量×0.75
        valid_b["M5"] = mvol is not None and vol is not None
        if valid_b["M5"]:
            hit_b["M5"] = sc.compare(vol / mvol, "<=",
                                     cfg.MARKET_RULES["M5"]["bottom"]["vol_ratio_max"])
        # M5-top：close<MA60
        valid_t["M5"] = m60 is not None
        if valid_t["M5"]:
            hit_t["M5"] = close < m60

        # M6-bottom：跌停数较近 4 日峰值回落≥50%（peak 须 >0）
        prev_dn_valid = [x for x in prev_dn if x is not None]
        valid_b["M6"] = (len(prev_dn) == 4 and n_dn is not None
                         and len(prev_dn_valid) == 4)
        if valid_b["M6"]:
            peak = max(prev_dn_valid)
            hit_b["M6"] = peak > 0 and sc.compare(
                n_dn, "<=", peak * (1 - cfg.MARKET_RULES["M6"]["bottom"]["down_peak_drop"]))

        # M6-top：涨停数近一年滚动分位≥0.80
        valid_t["M6"] = q_up is not None
        if valid_t["M6"]:
            hit_t["M6"] = sc.compare(q_up, ">=",
                                     cfg.MARKET_RULES["M6"]["top"]["up_quantile_min"])

        sb = ss.score_layer(hit_b, valid_b, cfg.MARKET_DIMENSIONS)
        st = ss.score_layer(hit_t, valid_t, cfg.MARKET_DIMENSIONS)
        out.append([tdate, ts_code, "bottom", *sb])
        out.append([tdate, ts_code, "top", *st])

        prev_closes.append(close)
        prev_dn.append(n_dn)
    return out


def run():
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()
    groups, basic_map, sent_map = _load(conn)
    all_rows = []
    for ts_code, rows in groups.items():
        all_rows.extend(_eval_index(ts_code, rows, basic_map, sent_map))
    n = db.upsert(conn, "ts_signal_market", COLS, all_rows,
                  update_cols=["score", "coverage", "label", "hit_flags"])
    conn.close()
    logging.info("大盘信号写入 %d 行（%d 指数，配置 %s）",
                 n, len(groups), cfg.VERSION)
    return n


if __name__ == "__main__":
    run()
