#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PIT 核心池日表构建（ts_core_pool_daily）。

口径严格复刻 signal_stock._build_core_members（2026-11-28 生产版）：
  SELECT b.trade_date, b.ts_code, sb.list_date
  FROM ts_raw_daily_basic b JOIN ts_stock_basic sb ON sb.ts_code=b.ts_code
  WHERE b.total_mv >= 2_000_000            -- 200 亿元（万元）
    AND sb.list_date <= DATE_SUB(b.trade_date, INTERVAL 1 YEAR)
    AND SUBSTRING(b.ts_code,1,3) IN (A_SHARE_PREFIX)

PIT 说明：total_mv 为当日估值、list_date 固定，历史成员不会被未来数据改写。
本脚本只新增缓存表，不改变 signal_stock 读取路径；支持：
  python3 build_core_pool.py --date 20261127
  python3 build_core_pool.py --start 20100101 --end 20261127 --batch-days 120
  python3 build_core_pool.py --all
  python3 build_core_pool.py --verify 20          # 随机/抽样 N 日与原 SQL 比集合
  python3 build_core_pool.py --verify-date 20261127

校验：成员数、code 集合差集为 0；表内 (trade_date,code) 不重复。
"""
import argparse
import logging
import random
import sys

import config
import db
import signal_config as cfg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

TABLE = "ts_core_pool_daily"
_PREFIX_IN = ",".join(f"'{p}'" for p in config.A_SHARE_PREFIX)

DDL = f"""CREATE TABLE IF NOT EXISTS `{TABLE}` (
  `trade_date` date NOT NULL,
  `code` varchar(6) NOT NULL COMMENT '6 位代码 db.to_code(ts_code)',
  `ts_code` varchar(12) NOT NULL,
  `total_mv` double DEFAULT NULL COMMENT '当日总市值（万元）',
  `list_date` date DEFAULT NULL,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`trade_date`,`code`),
  KEY `idx_code_date` (`code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='PIT 核心池日缓存（口径同 signal_stock._build_core_members）'"""

# 与原 SQL 同口径；code 用 SUBSTRING 直接在库内生成。
RANGE_SQL = f"""SELECT b.trade_date, SUBSTRING(b.ts_code,1,6) AS code,
       b.ts_code, b.total_mv, sb.list_date
FROM ts_raw_daily_basic b
JOIN ts_stock_basic sb ON sb.ts_code = b.ts_code
WHERE b.total_mv >= {cfg.CORE_MARKET_CAP_WAN}
  AND sb.list_date <= DATE_SUB(b.trade_date, INTERVAL {cfg.CORE_LISTING_YEARS} YEAR)
  AND SUBSTRING(b.ts_code,1,3) IN ({_PREFIX_IN})
  AND b.trade_date BETWEEN %s AND %s
ORDER BY b.trade_date, b.ts_code"""

COLUMNS = ["trade_date", "code", "ts_code", "total_mv", "list_date"]
UPDATE_COLS = ["ts_code", "total_mv", "list_date"]


def _d(s):
    return db.to_date(s) if s and "-" not in str(s) else s


def trading_days(conn, start=None, end=None):
    where, args = [], []
    if start:
        where.append("trade_date >= %s"); args.append(_d(start))
    if end:
        where.append("trade_date <= %s"); args.append(_d(end))
    sql = "SELECT DISTINCT trade_date FROM ts_raw_daily_basic"
    if where:
        sql += " WHERE " + " AND ".join(where)
    return [r[0] for r in db.query(conn, sql + " ORDER BY trade_date", args)]


def build_range(conn, start_d, end_d):
    rows = db.query(conn, RANGE_SQL, (_d(start_d), _d(end_d)))
    if not rows:
        logging.warning("区间 %s~%s 无核心池行", start_d, end_d)
        return 0
    n = db.upsert(conn, TABLE, COLUMNS, [list(r) for r in rows],
                  update_cols=UPDATE_COLS, batch=5000)
    logging.info("upsert %s~%s：%d 行（affected=%d）",
                 rows[0][0], rows[-1][0], len(rows), n)
    return len(rows)


def original_members(conn, td):
    """signal_stock._build_core_members 单日等价查询，返回 {code: (ts_code,total_mv)}。"""
    sql = f"""SELECT b.ts_code, b.total_mv
    FROM ts_raw_daily_basic b JOIN ts_stock_basic sb ON sb.ts_code=b.ts_code
    WHERE b.total_mv >= {cfg.CORE_MARKET_CAP_WAN}
      AND sb.list_date <= DATE_SUB(b.trade_date, INTERVAL {cfg.CORE_LISTING_YEARS} YEAR)
      AND SUBSTRING(b.ts_code,1,3) IN ({_PREFIX_IN})
      AND b.trade_date=%s"""
    return {db.to_code(ts): (ts, mv) for ts, mv in db.query(conn, sql, (td,))}


def table_members(conn, td):
    rows = db.query(
        conn,
        f"SELECT code, ts_code, total_mv FROM `{TABLE}` WHERE trade_date=%s",
        (td,))
    return {code: (ts, mv) for code, ts, mv in rows}


def verify_dates(conn, dates):
    bad = 0
    for td in dates:
        orig = original_members(conn, td)
        cached = table_members(conn, td)
        o, c = set(orig), set(cached)
        only_o, only_c = o - c, c - o
        mv_diff = [k for k in (o & c)
                   if abs((orig[k][1] or 0) - (cached[k][1] or 0)) > 1.0]
        if only_o or only_c or mv_diff or len(orig) != len(cached):
            bad += 1
            logging.error(
                "DIFF %s orig=%d table=%d only_orig=%d %s only_table=%d %s mv_diff=%d",
                td, len(orig), len(cached), len(only_o), sorted(only_o)[:10],
                len(only_c), sorted(only_c)[:10], len(mv_diff))
        else:
            logging.info("OK %s members=%d", td, len(o))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--batch-days", type=int, default=120)
    ap.add_argument("--verify", type=int, metavar="N", help="抽样 N 个交易日校验")
    ap.add_argument("--verify-date", action="append", help="指定校验日，可多次")
    args = ap.parse_args()

    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    if args.verify_date:
        rc = 1 if verify_dates(conn, [_d(x) for x in args.verify_date]) else 0
        conn.close(); sys.exit(rc)

    if args.verify:
        all_days = trading_days(conn)
        sample = sorted(random.sample(all_days, min(args.verify, len(all_days))))
        rc = 1 if verify_dates(conn, sample) else 0
        conn.close(); sys.exit(rc)

    if args.date:
        days = [_d(args.date)]
    elif args.all or args.start or args.end:
        days = trading_days(conn,
                            _d(args.start) if args.start else None,
                            _d(args.end) if args.end else None)
    else:
        days = trading_days(conn)[-1:]

    if not days:
        logging.error("没有交易日"); conn.close(); sys.exit(2)

    total = 0
    b = max(1, args.batch_days)
    for i in range(0, len(days), b):
        chunk = days[i:i + b]
        total += build_range(conn, chunk[0], chunk[-1])
    logging.info("完成，共 %d 行", total)
    conn.close()


if __name__ == "__main__":
    main()
