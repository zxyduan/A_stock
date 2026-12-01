#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取指数成分权重（Tushare index_weight），幂等写 cfg_index_constituent。

新增于 2026-11-30（P2b 红利基准）。默认 dry-run：只拉取/统计，不建表不写库；
显式 --apply 才 CREATE TABLE IF NOT EXISTS、补名称并 upsert。

指数后缀：000922.CSI（中证红利，沪深 100 只）、000015.SH（上证红利，50 只）。
index_weight 的 trade_date 为权重快照日（通常月末/调样日），可作 PIT 版本。

用法：
  python3 pull_index_constituent.py                  # dry-run，近3年
  python3 pull_index_constituent.py --apply          # 建表+写入
  python3 pull_index_constituent.py --start 20100101 --apply
"""
import argparse
import logging
from datetime import datetime

import config
import db
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

INDEXES = [
    ("000922.CSI", "中证红利"),
    ("000015.SH", "上证红利"),
]
START = "20230101"
SRC = "tushare_index_weight"
COLS = ["index_code", "trade_date", "con_code", "con_name", "weight", "src"]

DDL = """
CREATE TABLE IF NOT EXISTS `cfg_index_constituent` (
  `index_code` VARCHAR(16) NOT NULL COMMENT '指数代码',
  `trade_date` DATE NOT NULL COMMENT '权重快照/生效日',
  `con_code` VARCHAR(16) NOT NULL COMMENT '成分股代码',
  `con_name` VARCHAR(64) NULL COMMENT '成分股名称（本地 stock_basic 映射）',
  `weight` DOUBLE NULL COMMENT '权重(%)',
  `src` VARCHAR(32) NOT NULL DEFAULT 'tushare_index_weight',
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
              ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`index_code`, `trade_date`, `con_code`),
  KEY `idx_code_date` (`index_code`, `trade_date`),
  KEY `idx_con_code` (`con_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='指数成分权重版本（PIT）'
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=datetime.today().strftime("%Y%m%d"))
    args = ap.parse_args()

    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)

    conn = None
    name_map = {}
    if args.apply:
        conn = db.get_conn()
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute("SELECT `ts_code`, `name` FROM `ts_stock_basic`")
            name_map = {r[0]: r[1] for r in cur.fetchall()}
        conn.commit()

    total = 0
    try:
        for index_code, cn_name in INDEXES:
            rl.acquire()
            df = pro.index_weight(index_code=index_code,
                                  start_date=args.start, end_date=args.end)
            if df is None or len(df) == 0:
                logging.warning("%s(%s) 无成分数据", cn_name, index_code)
                continue
            if len(df) >= config.API_ROW_LIMIT:
                logging.warning("%s 返回触及 %d 行上限，需按日期分页",
                                index_code, config.API_ROW_LIMIT)

            rows = []
            for r in df.itertuples(index=False):
                con_code = str(r.con_code)
                con_name = name_map.get(con_code) if args.apply else None
                rows.append([
                    index_code,
                    db.to_date(r.trade_date),
                    con_code,
                    con_name,
                    db._clean(getattr(r, "weight", None)),
                    SRC,
                ])

            dates = sorted({x[1] for x in rows})
            n_con = len({x[2] for x in rows})
            logging.info("%s(%s) %d 行 / %d 只成分，%s~%s",
                         cn_name, index_code, len(rows), n_con,
                         dates[0], dates[-1])

            if args.apply:
                n = db.upsert(
                    conn, "cfg_index_constituent", COLS, rows,
                    update_cols=["con_name", "weight", "src"])
                total += n
                logging.info("%s upsert %d 行", index_code, n)
    finally:
        if conn is not None:
            conn.close()

    logging.info("DONE apply=%s total_upsert=%d", args.apply, total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
