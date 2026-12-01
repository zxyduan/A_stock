#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取红利指数日线（Tushare index_daily），幂等写 ts_index_daily。

新增于 2026-11-30（P2b 数据底座）。独立脚本，不修改现役 pull_index_daily.py。
代码后缀：中证指数用 .CSI（000922.CSI），上证用 .SH（000015.SH）。
默认 dry-run：只拉取并打印区间/样例，不写库；显式 --apply 才 upsert。

用法（容器内，工作目录为 tushare_jobs）：
  python3 pull_dividend_index.py                 # dry-run，2005 至今
  python3 pull_dividend_index.py --apply         # 实际幂等写入
  python3 pull_dividend_index.py --start 20230101 --apply
"""
import argparse
import logging
from datetime import datetime, timedelta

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
START = "20050101"
COLS = ["ts_code", "trade_date", "open", "high", "low", "close",
        "pre_close", "change", "pct_chg", "vol", "amount"]


def _prev_day(yyyymmdd):
    return (datetime.strptime(str(yyyymmdd), "%Y%m%d")
            - timedelta(days=1)).strftime("%Y%m%d")


def _rows(df):
    df = df.copy()
    df["trade_date"] = df["trade_date"].apply(db.to_date)
    return [[db._clean(r[c]) if c in df.columns else None for c in COLS]
            for _, r in df.iterrows()]


def pull_range(pro, rl, ts_code, start_date, end_date):
    """按区间拉取；接口倒序返回，触及 6000 行上限时向前分页。"""
    out, cur_end = [], end_date
    while True:
        rl.acquire()
        df = pro.index_daily(ts_code=ts_code,
                             start_date=start_date, end_date=cur_end)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写库；默认只 dry-run")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=datetime.today().strftime("%Y%m%d"))
    args = ap.parse_args()

    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    conn = db.get_conn() if args.apply else None
    total = 0
    try:
        for ts_code, name in INDEXES:
            rows = pull_range(pro, rl, ts_code, args.start, args.end)
            if not rows:
                logging.warning("%s(%s) 区间内无数据", name, ts_code)
                continue
            dates = sorted({r[1] for r in rows})
            latest = max(rows, key=lambda r: r[1])
            logging.info("%s(%s) 拉取 %d 行，%s~%s，最新收盘=%s",
                         name, ts_code, len(rows), dates[0], dates[-1],
                         latest[5])
            if args.apply:
                n = db.upsert(
                    conn, "ts_index_daily", COLS, rows,
                    update_cols=[c for c in COLS
                                 if c not in ("ts_code", "trade_date")])
                total += n
                logging.info("%s upsert %d 行", ts_code, n)
    finally:
        if conn is not None:
            conn.close()
    logging.info("DONE apply=%s total_upsert=%d", args.apply, total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
