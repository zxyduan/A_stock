#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同步自选池分红/基金分红方案到 ts_dividend（Tushare dividend / fund_div）。

新增于 2026-11-30（P2 分红日历增强）。独立脚本，不改现役拉数脚本。

特性：
  * 默认 dry-run：只拉取/映射/打印，不写库、不写同步标记；
  * --apply 才幂等 upsert（dedup_hash 去重，兼容接口整行重复）；
  * --smart 节流（配合 cron 每日调用）：
      - 存在“在途方案”（已公告待实施/预案或股东大会通过且未排期）→ 每次都刷新，
        以便及时拿到股权登记/除息/派息日期；
      - 无在途方案时，距上次成功同步 < --stale-days(默认7) 天则跳过，省额度；
  * 单只失败不影响其余标的，最后有失败返回 1（调用方可只告警不阻塞主扫描）。

用法（容器内 job 目录，需 TUSHARE_TOKEN_FILE）：
  python3 pull_dividend.py                       # dry-run 全池
  python3 pull_dividend.py --apply               # 实际写入
  python3 pull_dividend.py --apply --smart       # cron：在途每日/淡季7天
  python3 pull_dividend.py --codes 000895.SZ,510880.SH --apply
"""
import argparse
import hashlib
import json
import logging
import os
from datetime import datetime, date

import pandas as pd

import config
import db
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

HERE = os.path.dirname(os.path.abspath(__file__))
MARKER_FILE = os.path.join(HERE, ".dividend_last_sync")

COLS = ["ts_code", "div_kind", "period_date", "ann_date", "div_proc",
        "cash_per_share", "record_date", "ex_date", "pay_date",
        "base_year", "dedup_hash", "raw_json"]
UPDATE_COLS = ["period_date", "ann_date", "div_proc", "cash_per_share",
               "record_date", "ex_date", "pay_date", "base_year", "raw_json"]

PENDING_SQL = """
SELECT COUNT(*) FROM ts_dividend a
WHERE (
        a.ex_date IS NOT NULL AND a.ex_date >= CURDATE()
      )
   OR (
        a.div_proc IN ('预案','股东大会通过')
        AND a.cash_per_share > 0
        AND NOT EXISTS (
          SELECT 1 FROM ts_dividend b
          WHERE b.ts_code = a.ts_code
            AND b.period_date <=> a.period_date
            AND b.div_proc = '实施'
            AND b.ex_date IS NOT NULL
        )
      )
"""


def is_fund(ts_code):
    c = str(ts_code).split(".")[0]
    return c.startswith(("5", "15", "16", "18"))


def norm_date(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    s = str(v).strip()
    if not s or s.lower() in ("nan", "nat", "none", "null"):
        return None
    return db.to_date(s[:8])


def norm_num(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def clean_raw(row):
    out = {}
    for k, v in row.items():
        try:
            if pd.isna(v):
                v = None
        except (TypeError, ValueError):
            pass
        if isinstance(v, (pd.Timestamp, datetime, date)):
            v = str(v)
        out[k] = v
    return out


def make_hash(parts):
    return hashlib.md5("|".join("" if x is None else str(x)
                                for x in parts).encode("utf-8")).hexdigest()


def map_stock(ts_code, row):
    period = norm_date(row.get("end_date"))
    ann = norm_date(row.get("ann_date"))
    proc = (str(row.get("div_proc")).strip()
            if row.get("div_proc") is not None else None)
    cash = norm_num(row.get("cash_div_tax"))
    if cash is None:
        cash = norm_num(row.get("cash_div"))
    record = norm_date(row.get("record_date"))
    ex = norm_date(row.get("ex_date"))
    pay = norm_date(row.get("pay_date"))
    base_year = str(row.get("end_date")) if row.get("end_date") is not None else None
    h = make_hash(["stock", ts_code, period, ann, proc, cash,
                   record, ex, pay])
    raw = json.dumps(clean_raw(row.to_dict()), ensure_ascii=False,
                     default=str)
    return [ts_code, "stock", period, ann, proc, cash, record, ex, pay,
            base_year, h, raw]


def map_fund(ts_code, row):
    period = norm_date(row.get("base_date"))
    ann = norm_date(row.get("ann_date"))
    proc = (str(row.get("div_proc")).strip()
            if row.get("div_proc") is not None else None)
    cash = norm_num(row.get("div_cash"))
    record = norm_date(row.get("record_date"))
    ex = norm_date(row.get("ex_date"))
    pay = norm_date(row.get("pay_date"))
    base_year = (str(row.get("base_year"))
                 if row.get("base_year") is not None else None)
    h = make_hash(["fund", ts_code, period, ann, proc, cash,
                   record, ex, pay, base_year])
    raw = json.dumps(clean_raw(row.to_dict()), ensure_ascii=False,
                     default=str)
    return [ts_code, "fund", period, ann, proc, cash, record, ex, pay,
            base_year, h, raw]


def load_codes(conn, codes_arg):
    if codes_arg:
        return [c.strip() for c in codes_arg.split(",") if c.strip()]
    rows = db.query(
        conn,
        "SELECT ts_code FROM cfg_watchlist WHERE enabled=1 ORDER BY ts_code")
    return [r[0] for r in rows]


def marker_age_days():
    if not os.path.exists(MARKER_FILE):
        return None
    try:
        with open(MARKER_FILE, "r", encoding="utf-8") as f:
            last = datetime.strptime(f.read().strip()[:10], "%Y-%m-%d").date()
        return (date.today() - last).days
    except Exception:
        return None


def write_marker():
    with open(MARKER_FILE, "w", encoding="utf-8") as f:
        f.write(date.today().isoformat())


def has_pending(conn):
    try:
        row = db.query(conn, PENDING_SQL)
        return int(row[0][0] or 0) > 0
    except Exception as e:
        logging.warning("在途方案判断失败，按需要同步处理: %s", e)
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写库；默认 dry-run")
    ap.add_argument("--codes", help="逗号分隔，仅同步指定代码")
    ap.add_argument("--smart", action="store_true",
                    help="在途方案每日刷新，否则按 --stale-days 节流")
    ap.add_argument("--force", action="store_true", help="忽略 smart 节流强制同步")
    ap.add_argument("--stale-days", type=int, default=7)
    args = ap.parse_args()

    pro = get_pro()
    rl = RateLimiter(config.MAX_CALLS_PER_MIN)
    conn = db.get_conn()

    try:
        codes = load_codes(conn, args.codes)
        logging.info("待同步 %d 只；apply=%s smart=%s",
                     len(codes), args.apply, args.smart)

        if args.apply and args.smart and not args.force:
            pending = has_pending(conn)
            age = marker_age_days()
            if not pending and age is not None and age < args.stale_days:
                logging.info("无在途方案且 %d 天前刚成功同步（%s），跳过；"
                             "--force 可强制", age, MARKER_FILE)
                return 0
            logging.info("smart 刷新：pending=%s marker_age=%s", pending, age)

        total = 0
        failed = []
        for code in codes:
            try:
                rl.acquire()
                if is_fund(code):
                    df = pro.fund_div(ts_code=code)
                    mapper = map_fund
                    kind = "fund_div"
                else:
                    df = pro.dividend(ts_code=code)
                    mapper = map_stock
                    kind = "dividend"
                if df is None or len(df) == 0:
                    logging.info("%s %s 无记录", code, kind)
                    continue
                rows = [mapper(code, r) for _, r in df.iterrows()]
                # 接口可能整行重复，先按 hash 去重
                uniq = {}
                for r in rows:
                    uniq[r[10]] = r
                rows = list(uniq.values())
                if args.apply:
                    n = db.upsert(conn, "ts_dividend", COLS, rows,
                                  update_cols=UPDATE_COLS)
                    total += int(n or 0)
                    logging.info("%s %s 拉取/去重 %d 行，upsert 影响 %s",
                                 code, kind, len(rows), n)
                else:
                    latest = sorted(
                        [r for r in rows if r[7] is not None],
                        key=lambda r: r[7], reverse=True)
                    last = latest[0] if latest else None
                    logging.info(
                        "[dry-run] %s %s %d 行；最近除息=%s 每股=%s 进度=%s",
                        code, kind, len(rows),
                        last[7] if last else None,
                        last[5] if last else None,
                        last[4] if last else None)
            except Exception as e:
                failed.append(code)
                logging.exception("%s 同步失败: %s", code, e)

        if args.apply and not failed:
            write_marker()
        logging.info("DONE apply=%s total_upsert=%d failed=%s",
                     args.apply, total, failed or "无")
        return 1 if failed else 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
