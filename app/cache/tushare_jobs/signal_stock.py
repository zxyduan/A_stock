#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股信号引擎（核心池，S1–S7，双向），落 ts_signal_stock。

关键设计：
- 历史核心池按每个交易日的 total_mv≥200 亿、上市满 1 年重建，防幸存者偏差。
- 技术价格用 hfq（raw 价 × 当日复权因子），天然无未来函数；状态对全历史连续递推，
  仅在"在池日"输出，避免进出池时指标被重置。
- S7 为排除/红旗，不参与评分；跌停日不出 bottom。
命令：python signal_stock.py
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

COLS = ["trade_date", "code", "direction", "score",
        "coverage", "label", "hit_flags"]

DDL = """CREATE TABLE IF NOT EXISTS `ts_signal_stock` (
  `trade_date` date NOT NULL, `code` varchar(6) NOT NULL,
  `direction` varchar(8) NOT NULL, `score` double, `coverage` double,
  `label` varchar(8), `hit_flags` varchar(255),
  PRIMARY KEY (`trade_date`,`code`,`direction`))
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


def _core_members_from_table(conn):
    """从 PIT 缓存表 ts_core_pool_daily 流式加载 (date->set(code))。

    若缓存未覆盖 ts_raw_daily 的任一交易日（日更缺失/回补不全），抛错由调用方
    回退原全历史 SQL，避免某日核心池被静默判空。
    """
    raw_days = {r[0] for r in db.query(
        conn, "SELECT DISTINCT trade_date FROM ts_raw_daily")}
    members = defaultdict(set)
    all_codes = set()
    ss_conn = _ss_conn()
    try:
        with ss_conn.cursor() as cur:
            cur.execute("SELECT trade_date, code FROM ts_core_pool_daily")
            for td, code in cur:
                members[td].add(code)
                all_codes.add(code)
    finally:
        ss_conn.close()
    missing = raw_days - set(members)
    if missing:
        sample = sorted(str(x) for x in list(missing)[:5])
        raise RuntimeError(
            f"ts_core_pool_daily 缺 {len(missing)} 个交易日，例 {sample}")
    return members, all_codes


def _build_core_members(conn):
    """核心池成分 (date->set(code), 全部在池 code 集合)。

    默认优先读 PIT 缓存表（CORE_POOL_SOURCE=table）；读表异常、覆盖不全或
    CORE_POOL_SOURCE=scan 时回退原全历史 JOIN 扫描，口径完全一致。
    """
    source = os.environ.get("CORE_POOL_SOURCE", "table").strip().lower()
    if source not in ("scan", "sql", "off"):
        try:
            members, all_codes = _core_members_from_table(conn)
            logging.info("核心池读表 ts_core_pool_daily：%d 日 / %d 只",
                         len(members), len(all_codes))
            return members, all_codes
        except Exception as e:
            logging.warning("核心池读表失败，回退原 SQL：%s", e)

    sql = f"""SELECT b.trade_date, b.ts_code, sb.list_date
    FROM ts_raw_daily_basic b JOIN ts_stock_basic sb ON sb.ts_code=b.ts_code
    WHERE b.total_mv >= {cfg.CORE_MARKET_CAP_WAN}
      AND sb.list_date <= DATE_SUB(b.trade_date, INTERVAL {cfg.CORE_LISTING_YEARS} YEAR)
      AND SUBSTRING(b.ts_code,1,3) IN ({_PREFIX_IN})
    ORDER BY b.trade_date, b.ts_code"""
    members = defaultdict(set)
    all_codes = set()
    ss_conn = _ss_conn()
    with ss_conn.cursor() as cur:
        cur.execute(sql)
        for td, ts_code, _list in cur:
            code = db.to_code(ts_code)
            members[td].add(code)
            all_codes.add(code)
    ss_conn.close()
    return members, all_codes


def _industry_benchmark(conn):
    """行业等权指数的 5/20 日滚动收益与中位 PE，按 (industry,date) 字典。"""
    rows = db.query(
        conn,
        "SELECT industry, trade_date, avg_pct_chg, median_pe_ttm "
        "FROM ts_industry_daily ORDER BY industry, trade_date")
    by_ind = defaultdict(list)
    for ind, td, avg, mpe in rows:
        by_ind[ind].append((td, avg, mpe))
    ret5, ret20, mpe_map = {}, {}, {}
    for ind, seq in by_ind.items():
        ew = None
        r5 = sc.RollingReturn(cfg.WINDOW["ret_short"])
        r20 = sc.RollingReturn(cfg.WINDOW["ret_mid"])
        for td, avg, mpe in seq:
            if avg is not None:
                ew = cfg.EW_BASE_POINT if ew is None else ew * (1 + avg / 100.0)
            ret5[(ind, td)] = r5.update(ew)
            ret20[(ind, td)] = r20.update(ew)
            mpe_map[(ind, td)] = mpe
    return ret5, ret20, mpe_map


class StockState:
    def __init__(self):
        self.eq_pe = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
        self.eq_pb = sc.ExpandingQuantile(cfg.MIN_QUANTILE_SAMPLES)
        self.ma250 = sc.RollingMean(cfg.WINDOW["ma_long"])
        self.ma60 = sc.RollingMean(cfg.WINDOW["ma_mid"])
        self.ma20 = sc.RollingMean(cfg.WINDOW["ma_short"])
        self.vol_ma = sc.RollingMean(cfg.WINDOW["vol_ma"])
        self.ret5 = sc.RollingReturn(cfg.WINDOW["ret_short"])
        self.ret20 = sc.RollingReturn(cfg.WINDOW["ret_mid"])
        self.rsi = sc.RSI(cfg.WINDOW["rsi"])
        self.macd = sc.MACD(cfg.WINDOW["macd_fast"], cfg.WINDOW["macd_slow"],
                            cfg.WINDOW["macd_signal"])
        self.boll = sc.Bollinger(cfg.WINDOW["boll"], cfg.WINDOW["boll_k"])
        self.mf5 = sc.RollingSum(cfg.WINDOW["mf_window"])
        self.prev = {}

    def process(self, r, bench):
        (ts_code, td, raw_open, raw_close, pct_chg, vol, factor,
         pe_ttm, pb, net_mf, down_limit, name, industry, list_date) = r
        p = self.prev
        if factor:
            hfq_close = raw_close * factor
            hfq_open = raw_open * factor
        else:
            hfq_close = hfq_open = None
        pct = pct_chg / 100.0 if pct_chg is not None else None

        q_pe = self.eq_pe.update(pe_ttm)
        q_pb = self.eq_pb.update(pb)
        m250 = self.ma250.update(hfq_close)
        m60 = self.ma60.update(hfq_close)
        m20 = self.ma20.update(hfq_close)
        vma = self.vol_ma.update(vol)
        r5 = self.ret5.update(hfq_close)
        r20 = self.ret20.update(hfq_close)
        rsi_v = self.rsi.update(hfq_close)
        macd_v = self.macd.update(hfq_close)
        boll_v = self.boll.update(hfq_close)
        cum = self.mf5.update(net_mf)

        ind_r5, ind_r20, ind_mpe = bench
        i5 = ind_r5.get((industry, td))
        i20 = ind_r20.get((industry, td))
        i_mpe = ind_mpe.get((industry, td))

        hit_b, valid_b = {}, {}
        hit_t, valid_t = {}, {}

        # S1：相对行业强弱
        valid_b["S1"] = r20 is not None and i20 is not None
        if valid_b["S1"]:
            hit_b["S1"] = sc.compare(r20 - i20, "<=",
                                     cfg.STOCK_RULES["S1"]["bottom"]["ret20_vs_ind_max"])
        valid_t["S1"] = r5 is not None and i5 is not None
        if valid_t["S1"]:
            hit_t["S1"] = sc.compare(r5 - i5, "<=",
                                     cfg.STOCK_RULES["S1"]["top"]["ret5_vs_ind_max"])

        # S2：估值（亏损用 pb）
        valid_b["S2"] = valid_t["S2"] = (q_pe is not None and pe_ttm and pe_ttm > 0) \
            or (q_pb is not None and (pe_ttm is None or pe_ttm <= 0))
        if valid_b["S2"]:
            if pe_ttm and pe_ttm > 0:
                hit_b["S2"] = sc.compare(q_pe, "<=",
                                         cfg.STOCK_RULES["S2"]["bottom"]["quantile_max"]) \
                    or (i_mpe is not None and pe_ttm <= i_mpe)
            else:
                hit_b["S2"] = sc.compare(q_pb, "<=",
                                         cfg.STOCK_RULES["S2"]["bottom"]["quantile_max"])
        if valid_t["S2"] and pe_ttm and pe_ttm > 0:
            hit_t["S2"] = sc.compare(q_pe, ">=",
                                     cfg.STOCK_RULES["S2"]["top"]["quantile_min"]) \
                or (i_mpe and pe_ttm >= i_mpe * cfg.STOCK_RULES["S2"]["top"]["industry_mult"])

        # S3：趋势
        valid_b["S3"] = m250 is not None or m20 is not None
        if valid_b["S3"]:
            near = m250 is not None and sc.compare(hfq_close / m250 - 1, "<=",
                                                   cfg.STOCK_RULES["S3"]["bottom"]["ma250_dev_max"])
            cross = (p.get("close") is not None and p.get("m20") is not None
                     and p["close"] <= p["m20"] and hfq_close > m20)
            hit_b["S3"] = near or cross
        valid_t["S3"] = m60 is not None
        if valid_t["S3"]:
            hit_t["S3"] = (p.get("close") is not None and p.get("m60") is not None
                           and p["close"] >= p["m60"] and hfq_close < m60)

        # S4：资金
        valid_b["S4"] = net_mf is not None and cum is not None
        if valid_b["S4"]:
            turn = p.get("cum") is not None and cum > p["cum"]
            hit_b["S4"] = net_mf > 0 and turn
        valid_t["S4"] = cum is not None
        if valid_t["S4"]:
            hit_t["S4"] = cum < 0

        # S5：量能
        valid_b["S5"] = vma is not None and hfq_open is not None
        if valid_b["S5"]:
            shrink = sc.compare(vol / vma, "<=",
                                cfg.STOCK_RULES["S5"]["bottom"]["vol_ratio_max"])
            hit_b["S5"] = shrink and hfq_close > hfq_open
        valid_t["S5"] = vma is not None and pct is not None
        if valid_t["S5"]:
            hit_t["S5"] = sc.compare(vol / vma, ">=", 1.5) and sc.compare(pct, "<=", 0.003)

        # S6：技术
        valid_b["S6"] = rsi_v is not None or macd_v is not None or boll_v is not None
        if valid_b["S6"]:
            rsi_recover = p.get("rsi") is not None and p["rsi"] <= 30 and rsi_v > p["rsi"]
            macd_contract = (p.get("hist") is not None and macd_v is not None
                             and p["hist"] < 0 and macd_v[2] > p["hist"])
            above_lower = (p.get("close") is not None and p.get("lower") is not None
                           and p["close"] <= p["lower"] and boll_v is not None
                           and hfq_close > boll_v[2])
            hit_b["S6"] = rsi_recover or macd_contract or above_lower
        valid_t["S6"] = valid_b["S6"]
        if valid_t["S6"]:
            rsi_fall = p.get("rsi") is not None and p["rsi"] >= 70 and rsi_v < p["rsi"]
            death = (p.get("dif") is not None and p.get("dea") is not None
                     and macd_v is not None and p["dif"] >= p["dea"]
                     and macd_v[0] < macd_v[1])
            break_mid = (p.get("close") is not None and p.get("mid") is not None
                        and p["close"] >= p["mid"] and boll_v is not None
                        and hfq_close < boll_v[0])
            hit_t["S6"] = rsi_fall or death or break_mid

        out = []
        is_limit_down = down_limit is not None and hfq_close is not None \
            and raw_close <= down_limit + 0.001
        sb = ss.score_layer(hit_b, valid_b, cfg.STOCK_DIMENSIONS)
        st = ss.score_layer(hit_t, valid_t, cfg.STOCK_DIMENSIONS)
        if not is_limit_down:
            out.append([td, db.to_code(ts_code), "bottom", *sb])
        out.append([td, db.to_code(ts_code), "top", *st])

        self.prev = {"close": hfq_close, "m20": m20, "m60": m60, "rsi": rsi_v,
                     "hist": macd_v[2] if macd_v else None,
                     "dif": macd_v[0] if macd_v else None,
                     "dea": macd_v[1] if macd_v else None,
                     "mid": boll_v[0] if boll_v else None,
                     "lower": boll_v[2] if boll_v else None, "cum": cum}
        return out


def run():
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    logging.info("构建历史核心池成分")
    members, all_codes = _build_core_members(conn)
    logging.info("曾进入核心池股票 %d 只", len(all_codes))
    ind_r5, ind_r20, ind_mpe = _industry_benchmark(conn)
    bench = (ind_r5, ind_r20, ind_mpe)

    big_sql = f"""SELECT d.ts_code, d.trade_date, d.open, d.close, d.pct_chg, d.vol,
       a.adj_factor, b.pe_ttm, b.pb, mf.net_mf_amount, l.down_limit,
       sb.name, sb.industry, sb.list_date
    FROM ts_raw_daily d
    LEFT JOIN ts_adj_factor a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
    LEFT JOIN ts_raw_daily_basic b ON b.ts_code=d.ts_code AND b.trade_date=d.trade_date
    LEFT JOIN ts_raw_moneyflow mf ON mf.ts_code=d.ts_code AND mf.trade_date=d.trade_date
    LEFT JOIN ts_stk_limit l ON l.ts_code=d.ts_code AND l.trade_date=d.trade_date
    JOIN ts_stock_basic sb ON sb.ts_code=d.ts_code
    WHERE SUBSTRING(d.ts_code,1,3) IN ({_PREFIX_IN})
    ORDER BY d.ts_code, d.trade_date"""

    states = {}
    cur_code = None
    buffer = []
    total = 0
    ss_conn = _ss_conn()
    with ss_conn.cursor() as cur:
        cur.execute(big_sql)
        for row in cur:
            code = db.to_code(row[0])
            if code != cur_code:
                cur_code = code
                if code in all_codes:
                    states = {code: StockState()}
                else:
                    states = {}
            state = states.get(code)
            if state is None:
                continue
            rows = state.process(row, bench)
            if row[1] in members and code in members[row[1]]:
                buffer.extend(rows)
            if len(buffer) >= 20000:
                total += db.upsert(conn, "ts_signal_stock", COLS, buffer,
                                  update_cols=["score", "coverage", "label", "hit_flags"])
                buffer = []
    if buffer:
        total += db.upsert(conn, "ts_signal_stock", COLS, buffer,
                          update_cols=["score", "coverage", "label", "hit_flags"])
    ss_conn.close()
    conn.close()
    logging.info("个股信号写入 %d 行（配置 %s）", total, cfg.VERSION)
    return total


if __name__ == "__main__":
    run()
