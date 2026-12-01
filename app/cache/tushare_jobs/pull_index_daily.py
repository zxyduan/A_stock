#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取宽基指数日线行情（Tushare index_daily，官方 doc95），落 ts_index_daily。

口径（实测固定）：
- 权限 2000 分；vol 手、amount 千元（与个股 daily 一致）；指数点位不复权。
- 按 ts_code 逐指数拉取；单次 6000 行，2010 起约 4101 行一次拉完，带分页兜底。
- 写入 ON DUPLICATE KEY UPDATE，幂等可重跑。
命令：
  python pull_index_daily.py            # 全历史初始化（8 指数，2010 起）
  python pull_index_daily.py YYYYMMDD   # 仅刷新指定日（run_daily 增量模式）
"""
import logging
import sys
from datetime import datetime, timedelta

import config
import db
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

# 宽基指数（含中证1000、科创50）
INDEXES = [
    ("000001.SH", "上证指数"),
    ("000016.SH", "上证50"),
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("000852.SH", "中证1000"),
    ("000688.SH", "科创50"),
    ("399001.SZ", "深证成指"),
    ("399006.SZ", "创业板指"),
]
START = "20100101"
COLS = ["ts_code", "trade_date", "open", "high", "low", "close",
        "pre_close", "change", "pct_chg", "vol", "amount"]

DDL = """CREATE TABLE IF NOT EXISTS `ts_index_daily` (
  `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
  `open` double, `high` double, `low` double, `close` double, `pre_close` double,
  `change` double, `pct_chg` double, `vol` double COMMENT '手',
  `amount` double COMMENT '千元',
  PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


def _prev_day(yyyymmdd):
    return (datetime.strptime(str(yyyymmdd), "%Y%m%d")
            - timedelta(days=1)).strftime("%Y%m%d")


def _rows(df):
    df = df.copy()
    df["trade_date"] = df["trade_date"].apply(db.to_date)
    return [[db._clean(r[c]) if c in df.columns else None for c in COLS]
            for _, r in df.iterrows()]


def pull_range(pro, rl, ts_code, start_date, end_date):
    """按 ts_code 拉区间，接口倒序返回；触及 6000 上限时按最早日期向前分页。"""
    out, cur_end = [], end_date
    while True:
        rl.acquire()
        df = pro.index_daily(ts_code=ts_code, start_date=start_date, end_date=cur_end)
        if df is None or len(df) == 0:
            break
        out.extend(_rows(df))
        if len(df) < config.API_ROW_LIMIT:
            break
        earliest = min(df["trade_date"])
        cur_end = _prev_day(earliest)
        if cur_end < start_date:
            break
    return out


def run(given=None):
    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    end = given or datetime.today().strftime("%Y%m%d")
    total = 0
    for ts_code, name in INDEXES:
        if given:
            rl.acquire()
            df = pro.index_daily(ts_code=ts_code, start_date=given, end_date=given)
            rows = _rows(df) if df is not None and len(df) else []
        else:
            rows = pull_range(pro, rl, ts_code, START, end)
        n = db.upsert(conn, "ts_index_daily", COLS, rows,
                      update_cols=[c for c in COLS
                                   if c not in ("ts_code", "trade_date")])
        total += n
        logging.info("index_daily %s(%s) 写入 %d 行", name, ts_code, n)
    conn.close()
    logging.info("指数行情完成，共写入 %d 行", total)
    return total


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
