#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 trade_date 全市场拉取 Tushare 原始数据并落 raw 层。

- 每个接口按交易日一次拉全市场（官方推荐模式），请求量个位数
- index_dailybasic 权限不足时自动跳过并标记，不阻断主链路
- 重复执行幂等（INSERT IGNORE / 主键）；backfill 复用 pull_stock_basic/pull_one_day
命令：python pull_tushare.py [YYYYMMDD]
"""
import logging
import sys
from datetime import date, timedelta

import config
import db
from ratelimit import RateLimiter
from raw_schema import ensure_raw_tables
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# 全市场按交易日拉取的接口规格：(目标表, 接口名, 列)
API_SPECS = [
    (config.T_RAW_DAILY, "daily",
     ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
      "change", "pct_chg", "vol", "amount", "ah_vol", "ah_amount"]),
    (config.T_RAW_ADJ, "adj_factor",
     ["ts_code", "trade_date", "adj_factor"]),
    (config.T_RAW_BASIC, "daily_basic",
     ["ts_code", "trade_date", "close", "turnover_rate", "turnover_rate_f",
      "volume_ratio", "pe", "pe_ttm", "pb", "ps", "ps_ttm", "dv_ratio", "dv_ttm",
      "total_share", "float_share", "free_share", "total_mv", "circ_mv", "limit_status"]),
    (config.T_RAW_MONEYFLOW, "moneyflow",
     ["ts_code", "trade_date", "buy_sm_vol", "buy_sm_amount", "sell_sm_vol",
      "sell_sm_amount", "buy_md_vol", "buy_md_amount", "sell_md_vol", "sell_md_amount",
      "buy_lg_vol", "buy_lg_amount", "sell_lg_vol", "sell_lg_amount", "buy_elg_vol",
      "buy_elg_amount", "sell_elg_vol", "sell_elg_amount", "net_mf_vol", "net_mf_amount"]),
]
BASIC_COLS = ["ts_code", "symbol", "name", "area", "industry", "fullname", "market",
              "exchange", "list_status", "list_date", "delist_date", "is_hs",
              "act_name", "act_ent_type"]
IDB_COLS = ["ts_code", "trade_date", "total_mv", "float_mv", "total_share",
            "float_share", "free_share", "turnover_rate", "turnover_rate_f",
            "pe", "pe_ttm", "pb"]


def _df_rows(df, columns):
    return [[db._clean(r[c]) if c in df.columns else None for c in columns]
            for _, r in df.iterrows()]


def _save(conn, table, columns, df):
    if df is None or len(df) == 0:
        logging.warning("%s 无数据，跳过", table)
        return 0
    n = db.insert_ignore(conn, table, columns, _df_rows(df, columns))
    logging.info("%s 写入 %d 行（源 %d 行）", table, n, len(df))
    return n


def _resolve_trade_day(pro, given):
    d = given or date.today().strftime("%Y%m%d")
    for _ in range(10):
        cal = pro.trade_cal(exchange="SSE", start_date=d, end_date=d)
        # is_open 实测为 np.int64(1)，用 int 兼容数值与字符串
        if cal is not None and len(cal) and int(cal.iloc[0]["is_open"]) == 1:
            return d
        d = (date(int(d[:4]), int(d[4:6]), int(d[6:8]))
             - timedelta(days=1)).strftime("%Y%m%d")
    raise RuntimeError("无法定位最近交易日")


def pull_stock_basic(pro, rl, conn):
    rl.acquire()
    basic = pro.stock_basic(exchange="", list_status="L",
                            fields="ts_code,symbol,name,area,industry,fullname,market,"
                                   "exchange,list_status,list_date,delist_date,is_hs,"
                                   "act_name,act_ent_type").copy()
    basic["list_date"] = basic["list_date"].apply(
        lambda x: db.to_date(x) if x and len(str(x)) == 8 else None)
    return _save(conn, config.T_RAW_STOCK_BASIC, BASIC_COLS, basic)


def pull_one_day(pro, rl, conn, trade_day, with_index_basic=True):
    for table, api, cols in API_SPECS:
        rl.acquire()
        df = getattr(pro, api)(trade_date=trade_day)
        if df is not None and len(df) == config.API_ROW_LIMIT:
            logging.warning("%s 返回行数触及上限，需确认是否分页", api)
        if df is not None and len(df):
            df = df.copy()
            df["trade_date"] = df["trade_date"].apply(db.to_date)
        _save(conn, table, cols, df)

    if with_index_basic:
        rl.acquire()
        try:
            idb = pro.index_dailybasic(trade_date=trade_day)
            if idb is not None and len(idb):
                idb = idb.copy()
                idb["trade_date"] = idb["trade_date"].apply(db.to_date)
                _save(conn, "ts_index_dailybasic", IDB_COLS, idb)
            else:
                logging.warning("index_dailybasic 无数据")
        except Exception as e:
            logging.warning("index_dailybasic 不可用，大盘估值改用成分股聚合：%s", e)


def run(trade_day=None):
    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    trade_day = _resolve_trade_day(pro, trade_day)
    logging.info("目标交易日 %s", trade_day)

    conn = db.get_conn()
    ensure_raw_tables(conn)
    pull_stock_basic(pro, rl, conn)
    pull_one_day(pro, rl, conn, trade_day)
    conn.close()
    logging.info("全市场拉取完成：%s", trade_day)
    return trade_day


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
