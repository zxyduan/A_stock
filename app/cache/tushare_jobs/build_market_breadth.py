#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""市场广度日预聚合（影子表 ts_market_breadth_daily）。

口径严格 1:1 复刻 resonance_digest.py 日报现有查询（2026-11-28 生产版）：
- 数据源仅 ts_raw_daily，**不加 A 股前缀过滤**（日报原 SQL 即全表 COUNT）；
- 涨停/跌停为 pct_chg>=9.5 / <=-9.5 的“近似口径”，不是真实涨跌停板数；
  真实涨跌停可后续用 ts_market_sentiment 单独校验/新增字段，不得在性能
  预聚合中静默替换，以免日报数字发生口径变化；
- amount 直接 SUM(amount)（Tushare 单位：千元），日报展示时再 ROUND。

本脚本只新增/刷新预聚合表，不修改日报读取路径；支持：
  python3 build_market_breadth.py                 # 最新交易日（幂等 upsert）
  python3 build_market_breadth.py --date 20261127
  python3 build_market_breadth.py --start 20250101 --end 20261127
  python3 build_market_breadth.py --all --batch-days 250
  python3 build_market_breadth.py --verify 250    # 与原实时 SQL 零误差校验

验收：最近 250 个交易日 total/up/down/flat/分档/近似涨跌停整数一致，
amount ROUND(,0)、avg ROUND(,2) 一致。
"""
import argparse
import logging
import sys

import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

TABLE = "ts_market_breadth_daily"

DDL = f"""CREATE TABLE IF NOT EXISTS `{TABLE}` (
  `trade_date` date NOT NULL,
  `total_count` int DEFAULT NULL COMMENT 'COUNT(*)',
  `up_count` int DEFAULT NULL COMMENT 'pct_chg>0',
  `down_count` int DEFAULT NULL COMMENT 'pct_chg<0',
  `flat_count` int DEFAULT NULL COMMENT 'pct_chg=0（NULL 不计入）',
  `avg_pct_chg` double DEFAULT NULL COMMENT 'AVG(pct_chg)，展示 ROUND 2',
  `big_up_count` int DEFAULT NULL COMMENT 'pct_chg>5',
  `small_up_count` int DEFAULT NULL COMMENT '0<pct_chg<=5',
  `small_down_count` int DEFAULT NULL COMMENT '-5<=pct_chg<0',
  `big_down_count` int DEFAULT NULL COMMENT 'pct_chg<-5',
  `limit_up_approx_count` int DEFAULT NULL COMMENT 'pct_chg>=9.5 近似，非真实涨停',
  `limit_down_approx_count` int DEFAULT NULL COMMENT 'pct_chg<=-9.5 近似，非真实跌停',
  `total_amount` double DEFAULT NULL COMMENT 'SUM(amount)，单位千元',
  `median_pct_chg` double DEFAULT NULL COMMENT '预留：日报暂未使用，默认 NULL',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='日报市场广度预聚合（口径同 resonance_digest 实时 SQL）'"""

COLUMNS = [
    "trade_date", "total_count", "up_count", "down_count", "flat_count",
    "avg_pct_chg", "big_up_count", "small_up_count", "small_down_count",
    "big_down_count", "limit_up_approx_count", "limit_down_approx_count",
    "total_amount",
]

# 与 COLUMNS 顺序一致的聚合表达式（WHERE 区间由调用方参数化）。
AGG_SQL = """SELECT trade_date,
  COUNT(*),
  IFNULL(SUM(pct_chg>0),0),
  IFNULL(SUM(pct_chg<0),0),
  IFNULL(SUM(pct_chg=0),0),
  AVG(pct_chg),
  IFNULL(SUM(pct_chg>5),0),
  IFNULL(SUM(pct_chg>0 AND pct_chg<=5),0),
  IFNULL(SUM(pct_chg<0 AND pct_chg>=-5),0),
  IFNULL(SUM(pct_chg<-5),0),
  IFNULL(SUM(pct_chg>=9.5),0),
  IFNULL(SUM(pct_chg<=-9.5),0),
  SUM(amount)
FROM ts_raw_daily
WHERE trade_date BETWEEN %s AND %s
GROUP BY trade_date
ORDER BY trade_date"""

UPDATE_COLS = [c for c in COLUMNS if c != "trade_date"]


def _to_date(s):
    return db.to_date(s) if s and "-" not in str(s) else s


def trading_days(conn, start=None, end=None):
    sql = "SELECT DISTINCT trade_date FROM ts_raw_daily"
    where, args = [], []
    if start:
        where.append("trade_date >= %s")
        args.append(_to_date(start))
    if end:
        where.append("trade_date <= %s")
        args.append(_to_date(end))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY trade_date"
    return [r[0] for r in db.query(conn, sql, args)]


def build_range(conn, start_d, end_d):
    rows = db.query(conn, AGG_SQL, (_to_date(start_d), _to_date(end_d)))
    if not rows:
        logging.warning("区间 %s~%s 无数据", start_d, end_d)
        return 0
    # 末尾补 median 占位（None），COLUMNS 不含 median，故直接写 13 列。
    n = db.upsert(conn, TABLE, COLUMNS, [list(r) for r in rows],
                  update_cols=UPDATE_COLS)
    logging.info("upsert %d 个交易日（%s ~ %s），affected=%d",
                 len(rows), rows[0][0], rows[-1][0], n)
    return len(rows)


def verify(conn, days=250):
    """用日报原始表达式逐日实时聚合，与预聚合表对比。"""
    dates = [r[0] for r in db.query(
        conn,
        "SELECT DISTINCT trade_date FROM ts_raw_daily "
        "ORDER BY trade_date DESC LIMIT %s", (int(days),))]
    dates = sorted(dates)
    bad = []
    checked = 0
    for td in dates:
        raw = db.query(conn, """SELECT
            COUNT(*),
            IFNULL(SUM(pct_chg>0),0),
            IFNULL(SUM(pct_chg<0),0),
            IFNULL(SUM(pct_chg=0),0),
            ROUND(AVG(pct_chg),2),
            IFNULL(SUM(pct_chg>5),0),
            IFNULL(SUM(pct_chg>0 AND pct_chg<=5),0),
            IFNULL(SUM(pct_chg<0 AND pct_chg>=-5),0),
            IFNULL(SUM(pct_chg<-5),0),
            IFNULL(SUM(pct_chg>=9.5),0),
            IFNULL(SUM(pct_chg<=-9.5),0),
            ROUND(SUM(amount),0)
          FROM ts_raw_daily WHERE trade_date=%s""", (td,))[0]
        tab = db.query(conn, f"""SELECT
            total_count, up_count, down_count, flat_count,
            ROUND(avg_pct_chg,2),
            big_up_count, small_up_count, small_down_count, big_down_count,
            limit_up_approx_count, limit_down_approx_count,
            ROUND(total_amount,0)
          FROM `{TABLE}` WHERE trade_date=%s""", (td,))
        if not tab:
            bad.append((str(td), "missing_in_table", raw, None))
            continue
        tab = tab[0]
        checked += 1
        # 整数列 + ROUND 后的 avg/amount 必须完全一致。
        if tuple(raw) != tuple(tab):
            bad.append((str(td), "mismatch", raw, tab))
    logging.info("校验 %d 日，不一致 %d 日", checked, len(bad))
    for item in bad[:10]:
        logging.error("DIFF %s %s\n  raw=%s\n  tab=%s", *item)
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="单日 YYYYMMDD")
    ap.add_argument("--start", help="起始日 YYYYMMDD")
    ap.add_argument("--end", help="结束日 YYYYMMDD")
    ap.add_argument("--all", action="store_true", help="全历史回补")
    ap.add_argument("--batch-days", type=int, default=250)
    ap.add_argument("--verify", type=int, metavar="N",
                    help="只校验最近 N 个交易日，不写入")
    args = ap.parse_args()

    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    if args.verify:
        rc = verify(conn, args.verify)
        conn.close()
        sys.exit(rc)

    if args.date:
        days = [_to_date(args.date)]
    elif args.all or args.start or args.end:
        days = trading_days(conn,
                            _to_date(args.start) if args.start else None,
                            _to_date(args.end) if args.end else None)
    else:
        days = trading_days(conn)
        days = days[-1:]

    if not days:
        logging.error("没有可处理的交易日")
        conn.close()
        sys.exit(2)

    b = max(1, args.batch_days)
    total_days = 0
    for i in range(0, len(days), b):
        chunk = days[i:i + b]
        total_days += build_range(conn, chunk[0], chunk[-1])
    logging.info("完成，共 %d 个交易日", total_days)
    conn.close()


if __name__ == "__main__":
    main()
