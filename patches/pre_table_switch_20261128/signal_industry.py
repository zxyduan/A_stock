#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行业信号引擎（110 行业，I1–I5，双向），落 ts_signal_industry。

两阶段：
- 预聚合：SSCursor 单遍扫描个股，按 (行业,日) 剔除上市前 5 日次新、1%/99% 缩尾后
  等权平均得稳健日收益，并算上涨占比；内存按天，结果约 45 万组。
- 逐行业：稳健日收益链式构造等权指数，结合估值/资金/大盘基准做状态递推与评分。
命令：python signal_industry.py
"""
import logging
import os
from collections import defaultdict

import pymysql

import config
import db
import signal_config as cfg
import signal_common as sc
import signal_score as ss

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

COLS = ["trade_date", "industry", "direction", "score",
        "coverage", "label", "hit_flags"]

DDL = """CREATE TABLE IF NOT EXISTS `ts_signal_industry` (
  `trade_date` date NOT NULL, `industry` varchar(32) NOT NULL,
  `direction` varchar(8) NOT NULL, `score` double, `coverage` double,
  `label` varchar(8), `hit_flags` varchar(255),
  PRIMARY KEY (`trade_date`,`industry`,`direction`))
  ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

_PREFIX_IN = ",".join(f"'{p}'" for p in config.A_SHARE_PREFIX)


def _ss_conn():
    return pymysql.connect(
        host=os.environ.get("db_host", "127.0.0.1"),
        user=os.environ.get("db_user", "root"),
        password=os.environ.get("db_password", "root"),
        database=os.environ.get("db_database", "instockdb"),
        port=int(os.environ.get("db_port", 3306)),
        charset="utf8mb4", autocommit=True,
        cursorclass=pymysql.cursors.SSCursor)


def _preaggregate(conn):
    days = [r[0] for r in db.query(
        conn, "SELECT DISTINCT trade_date FROM ts_raw_daily ORDER BY trade_date")]
    day_idx = {d: i for i, d in enumerate(days)}

    sql = f"""SELECT d.trade_date, sb.industry, d.pct_chg, sb.list_date
    FROM ts_raw_daily d JOIN ts_stock_basic sb ON sb.ts_code=d.ts_code
    WHERE sb.industry IS NOT NULL AND sb.industry <> ''
      AND SUBSTRING(d.ts_code,1,3) IN ({_PREFIX_IN})
    ORDER BY d.trade_date, sb.industry"""

    robust = {}
    ss_conn = _ss_conn()
    with ss_conn.cursor() as cur:
        cur.execute(sql)
        cur_date = None
        bucket = defaultdict(list)

        def flush(td):
            for ind, items in bucket.items():
                kept = [p for p, new in items if not new]
                if not kept:
                    robust[(ind, td)] = (None, None)
                    continue
                w = sc.winsorize(kept, cfg.WINSOR_LOWER, cfg.WINSOR_UPPER)
                robust[(ind, td)] = (
                    sum(w) / len(w) / 100.0,                 # 稳健日收益（比率）
                    sum(1 for p in kept if p > 0) / len(kept))  # 上涨占比

        for tdate, industry, pct, list_date in cur:
            if cur_date is not None and tdate != cur_date:
                flush(cur_date)
                bucket.clear()
            cur_date = tdate
            if pct is None:
                continue
            is_new = (list_date is not None and list_date in day_idx
                      and day_idx[tdate] - day_idx[list_date] < cfg.NEW_LISTING_DAYS)
            bucket[industry].append((pct, is_new))
        if cur_date is not None:
            flush(cur_date)
    ss_conn.close()
    return robust


def _benchmark_ret5(conn):
    rows = db.query(
        conn,
        "SELECT trade_date, close FROM ts_index_daily WHERE ts_code='000300.SH' "
        "ORDER BY trade_date")
    rr = sc.RollingReturn(cfg.WINDOW["ret_short"])
    return {td: rr.update(c) for td, c in rows}


def _eval_industry(industry, dates, robust, ind_map, bench_ret5):
    eq_ew = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
    eq_pe = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
    ret5 = sc.RollingReturn(cfg.WINDOW["ret_short"])
    mf5 = sc.RollingSum(cfg.WINDOW["mf_window"])

    ew = None
    prev_cum = None
    out = []

    for td in dates:
        ret, up_ratio = robust[(industry, td)]
        pe, net_mf = ind_map.get((industry, td), (None, None))

        if ret is not None:
            if ew is None:
                ew = cfg.EW_BASE_POINT
            ew = ew * (1.0 + ret)
        q_ew = eq_ew.update(ew)
        q_pe = eq_pe.update(pe)
        r5 = ret5.update(ew)
        cum = mf5.update(net_mf)

        hit_b, valid_b = {}, {}
        hit_t, valid_t = {}, {}

        # I1：相对沪深300 的 5 日强弱
        b5 = bench_ret5.get(td)
        valid_b["I1"] = valid_t["I1"] = r5 is not None and b5 is not None
        if valid_b["I1"]:
            diff = r5 - b5
            hit_b["I1"] = sc.compare(diff, ">=", 0.0)
            hit_t["I1"] = sc.compare(diff, "<=", 0.0)

        # I2：等权指数扩展分位
        valid_b["I2"] = valid_t["I2"] = q_ew is not None
        if valid_b["I2"]:
            hit_b["I2"] = sc.compare(q_ew, "<=", cfg.Q_BOTTOM)
            hit_t["I2"] = sc.compare(q_ew, ">=", cfg.Q_TOP)

        # I3：资金
        valid_b["I3"] = cum is not None and net_mf is not None
        if valid_b["I3"]:
            turn = (prev_cum is not None and prev_cum < 0 and cum >= 0)
            above_mean = net_mf > cum / cfg.WINDOW["mf_window"]
            hit_b["I3"] = turn or above_mean
        valid_t["I3"] = cum is not None
        if valid_t["I3"]:
            hit_t["I3"] = cum < 0

        # I4：估值扩展分位
        valid_b["I4"] = valid_t["I4"] = q_pe is not None
        if valid_b["I4"]:
            hit_b["I4"] = sc.compare(q_pe, "<=", cfg.Q_BOTTOM)
            hit_t["I4"] = sc.compare(q_pe, ">=", cfg.Q_TOP)

        # I5：上涨占比
        valid_b["I5"] = valid_t["I5"] = up_ratio is not None
        if valid_b["I5"]:
            hit_b["I5"] = sc.compare(up_ratio, ">", 0.50)
            hit_t["I5"] = sc.compare(up_ratio, "<", 0.40)

        sb = ss.score_layer(hit_b, valid_b, cfg.INDUSTRY_DIMENSIONS)
        st = ss.score_layer(hit_t, valid_t, cfg.INDUSTRY_DIMENSIONS)
        out.append([td, industry, "bottom", *sb])
        out.append([td, industry, "top", *st])
        prev_cum = cum
    return out


def run():
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    logging.info("阶段 A：稳健日收益预聚合（流式扫描个股）")
    robust = _preaggregate(conn)
    bench_ret5 = _benchmark_ret5(conn)

    raw_ind = db.query(
        conn,
        "SELECT industry, trade_date, median_pe_ttm, net_mf_amount "
        "FROM ts_industry_daily")
    ind_map = {(i, td): (pe, mf) for i, td, pe, mf in raw_ind}

    industries = sorted(set(i for (i, td) in robust))
    all_rows = []
    for industry in industries:
        dates = sorted(td for (i, td) in robust if i == industry)
        all_rows.extend(_eval_industry(industry, dates, robust, ind_map, bench_ret5))

    n = db.upsert(conn, "ts_signal_industry", COLS, all_rows,
                  update_cols=["score", "coverage", "label", "hit_flags"])
    conn.close()
    logging.info("行业信号写入 %d 行（%d 行业，配置 %s）",
                 n, len(industries), cfg.VERSION)
    return n


if __name__ == "__main__":
    run()
