#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取官方每日涨跌停价（Tushare stk_limit，doc183，2000 分），落 ts_stk_limit。

口径（实测固定）：
- 官方真实 up_limit/down_limit，权威源；名称/代码推断不可靠（ST 双创 20%、
  个别 ST 仍 10%、创业板历史分界、舍入等），一律以本接口为准。
- 数据始于 2007；单日全市场约 5657 行，单次限量 5800，故按 trade_date 一天一请求。
- 全历史 2010 起约 4100 请求、约 26 分钟（160 次/分）；初始化跳过已存在日期，
  支持中断续跑；之后每日增量仅 1 请求。ON DUPLICATE KEY UPDATE，幂等。
命令：
  python pull_stk_limit.py            # 全历史初始化（断点续跑）
  python pull_stk_limit.py YYYYMMDD   # 仅刷新指定日（run_daily 增量）
"""
import logging
import sys
from datetime import datetime

import config
import db
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

COLS = ["trade_date", "ts_code", "up_limit", "down_limit"]
DDL = """CREATE TABLE IF NOT EXISTS `ts_stk_limit` (
  `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
  `up_limit` double, `down_limit` double,
  PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


def _rows(df):
    df = df.copy()
    df["trade_date"] = df["trade_date"].apply(db.to_date)
    return [[db._clean(r[c]) if c in df.columns else None for c in COLS]
            for _, r in df.iterrows()]


def run(given=None):
    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    if given:
        dates = [datetime.strptime(str(given), "%Y%m%d").date()]
    else:
        dates = [r[0] for r in db.query(
            conn, "SELECT DISTINCT trade_date FROM ts_raw_daily ORDER BY trade_date")]
        done = {r[0] for r in db.query(
            conn, "SELECT DISTINCT trade_date FROM ts_stk_limit")}
        dates = [d for d in dates if d not in done]

    total = 0
    for i, tdate in enumerate(dates, 1):
        ymd = tdate.strftime("%Y%m%d")
        rl.acquire()
        df = pro.stk_limit(trade_date=ymd)
        if df is not None and len(df):
            n = db.upsert(conn, "ts_stk_limit", COLS, _rows(df),
                          update_cols=["up_limit", "down_limit"])
            total += n
        if i % 100 == 0 or i == len(dates):
            logging.info("stk_limit 进度 %d/%d（%s），累计 %d 行",
                         i, len(dates), ymd, total)
    conn.close()
    logging.info("stk_limit 拉取完成，本次 %d 天、写入 %d 行", len(dates), total)
    return total


if __name__ == "__main__":
    given = sys.argv[1] if len(sys.argv) > 1 else None
    run(given)
