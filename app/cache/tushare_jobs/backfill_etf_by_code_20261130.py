#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 ts_code 区间快速回补红利 ETF qfq 日线（2026-11-30）。

为什么单独写：现役 pull_etf_tushare.py 按"交易日全市场"拉取，回补 3 年需
约 945×2 次调用；本脚本按代码区间拉 fund_daily/fund_adj，每只 2 次调用。
复权公式、单位、行构造、列与 upsert 完全复用 pull_etf_tushare，保证同口径：
  qfq = 原始价 × 当日 adj_factor / 最新日 adj_factor；amount 千元×1000=元。

默认 dry-run 只统计；--apply 才写 cn_etf_daily_kline（幂等 upsert）。

用法（容器 job 目录）：
  python3 backfill_etf_by_code_20261130.py
  python3 backfill_etf_by_code_20261130.py --apply
"""
import argparse
import logging

import config
import db
import pull_etf_tushare as M
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

CODES = ["512890", "515180", "563020", "515080",
         "515450", "515300", "159547"]
START = "20230101"
END = "20261127"
ROW_LIMIT = getattr(config, "API_ROW_LIMIT", 6000)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    args = ap.parse_args()

    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    conn = db.get_conn()
    total = 0
    try:
        for c6 in CODES:
            ts = M.to_ts_code(c6)
            rl.acquire()
            daily = pro.fund_daily(ts_code=ts, start_date=args.start, end_date=args.end)
            rl.acquire()
            adj = pro.fund_adj(ts_code=ts, start_date=args.start, end_date=args.end)
            if daily is None or len(daily) == 0:
                logging.warning("%s 无行情", ts)
                continue
            if adj is None or len(adj) == 0:
                logging.warning("%s 无复权因子", ts)
                continue
            if len(daily) >= ROW_LIMIT:
                logging.warning("%s 行情触及 %d 行上限，需分页", ts, ROW_LIMIT)

            adj_map = {str(r.trade_date): M.to_float(r.adj_factor)
                       for r in adj.itertuples(index=False)}
            denom_day = max(adj_map)
            denom = adj_map[denom_day]
            if not denom:
                logging.warning("%s 分母因子无效", ts)
                continue

            rows, errs = [], []
            for rec in daily.to_dict("records"):
                day = str(rec.get("trade_date"))
                factor = adj_map.get(day)
                if factor is None:
                    errs.append(f"{day} 缺因子")
                    continue
                row, err = M.build_row(rec, c6, day, factor, denom)
                if err:
                    errs.append(err)
                elif row:
                    rows.append(row)

            dates = sorted(r[2] for r in rows)
            last_close = rows[-1][5] if rows else None
            logging.info("%s %s：%d 行 %s~%s 分母日=%s 最新qfq收盘=%s 错误=%d",
                         ts, M.NAME_MAP.get(c6), len(rows),
                         dates[0] if dates else "-", dates[-1] if dates else "-",
                         denom_day, last_close, len(errs))
            if errs[:3]:
                logging.info("  错误样例: %s", errs[:3])

            if args.apply and rows:
                n = db.upsert(conn, "cn_etf_daily_kline", M.COLUMNS, rows,
                              M.UPDATE_COLUMNS)
                conn.commit()
                total += int(n or 0)
                cnt = db.query(
                    conn,
                    "SELECT COUNT(*),MIN(date),MAX(date) FROM cn_etf_daily_kline "
                    "WHERE code=%s AND adjust='qfq'", (c6,))[0]
                logging.info("  upsert 影响 %s；表内 %s 行 %s~%s",
                             n, cnt[0], cnt[1], cnt[2])
        logging.info("DONE apply=%s total_affected=%s", args.apply, total)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
