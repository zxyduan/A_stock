#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
腾讯行情源 K 线缺口补数（WAF 限流稳健版）。

相比 tencent_kline_delta：
- 只筛选窗口内仍缺交易日的股票（已补齐的不再请求），避免重复触发风控；
- 请求内置 WAF 退避重试：遇到 501/非 JSON 时按 8/20/40 秒退避，最多 4 次；
- 默认 2 并发、请求间隔加大，降低再次触发 WAF 概率。

环境变量：
  T_KLINE_START=yyyyMMdd  窗口起
  T_KLINE_END=yyyyMMdd    窗口止
  T_WORKERS=2
  T_LIMIT=0
"""
import os
import time
import random
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import pymysql

DB = dict(
    host=os.environ.get("db_host", "InStockDbService"),
    user=os.environ.get("db_user", "root"),
    password=os.environ.get("db_password", "root"),
    database=os.environ.get("db_database", "instockdb"),
    charset="utf8mb4",
    autocommit=False,
)
ADJUST = "qfq"
END = os.environ.get("T_KLINE_END", datetime.date.today().strftime("%Y%m%d"))
START = os.environ.get("T_KLINE_START", END)
WORKERS = int(os.environ.get("T_WORKERS", "2"))
LIMIT = int(os.environ.get("T_LIMIT", "0"))
TABLE = "cn_stock_daily_kline"
LOCK = threading.Lock()
STAT = {"ok": 0, "fail": 0, "rows": 0, "retried": 0, "fail_codes": []}


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def _f(v):
    try:
        if v is None:
            return None
        x = float(v)
        if x != x:
            return None
        return x
    except Exception:
        return None


def tencent_code(code):
    return ("sh" if code.startswith("6") else "sz") + code


def target_dates(conn):
    """窗口内全表已出现的交易日（去重），作为应补齐的目标日期集合。"""
    cur = conn.cursor()
    cur.execute(
        "SELECT DISTINCT date FROM `%s` WHERE date BETWEEN %%s AND %%s ORDER BY date"
        % TABLE,
        (_date(START), _date(END)),
    )
    dates = [str(r[0]) for r in cur.fetchall()]
    return set(dates)


def _date(yyyymmdd):
    return "%s-%s-%s" % (yyyymmdd[:4], yyyymmdd[4:6], yyyymmdd[6:])


def gap_pool(target):
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute(
        "SELECT code, MAX(name) FROM cn_stock_spot GROUP BY code ORDER BY code")
    spot = {r[0]: (r[1] or "") for r in cur.fetchall()}
    cur.execute(
        "SELECT code, COUNT(DISTINCT date) FROM `%s` WHERE date BETWEEN %%s AND %%s GROUP BY code"
        % TABLE,
        (_date(START), _date(END)),
    )
    have = {r[0]: r[1] for r in cur.fetchall()}
    conn.close()
    need = len(target)
    pool = [(c, spot[c]) for c in spot if have.get(c, 0) < need]
    return pool


def fetch_with_retry(code):
    tcode = tencent_code(code)
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": "%s,day,%s,%s,640,qfq" % (tcode, _date(START), _date(END))}
    backoff = [8, 20, 40, 60]
    last_err = None
    for attempt in range(5):
        try:
            r = requests.get(url, params=params, timeout=(5, 15))
            if r.status_code != 200:
                raise ValueError("HTTP_%s" % r.status_code)
            j = r.json()
            node = j.get("data", {}).get(tcode, {})
            arr = node.get("qfqday") or node.get("day") or []
            if attempt > 0:
                with LOCK:
                    STAT["retried"] += 1
            return arr
        except Exception as e:
            last_err = e
            if attempt < 4:
                wait = backoff[attempt] + random.uniform(0, 3)
                time.sleep(wait)
    raise last_err


def upsert_rows(rows):
    if not rows:
        return 0
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    sql = (
        "INSERT IGNORE INTO `%s` "
        "(code,name,date,adjust,open,close,high,low,volume,amount,amplitude,p_change,change_amount,turnover) "
        "VALUES (%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % TABLE
    )
    cur.executemany(sql, rows)
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def work(item):
    code, name = item
    try:
        arr = fetch_with_retry(code)
        if not arr:
            with LOCK:
                STAT["fail"] += 1
                STAT["fail_codes"].append(code + ":empty")
            return
        arr = sorted(arr, key=lambda x: x[0])
        rows = []
        prev_close = None
        for a in arr:
            close = _f(a[2])
            change_amount = p_change = None
            if close is not None and prev_close not in (None, 0):
                change_amount = close - prev_close
                p_change = (close - prev_close) / prev_close * 100.0
            rows.append((
                code, name, a[0], ADJUST,
                _f(a[1]), close, _f(a[3]), _f(a[4]), _f(a[5]),
                None, None, p_change, change_amount, None,
            ))
            prev_close = close
        n = upsert_rows(rows)
        with LOCK:
            STAT["ok"] += 1
            STAT["rows"] += n
        time.sleep(random.uniform(0.25, 0.6))
    except Exception as e:
        with LOCK:
            STAT["fail"] += 1
            STAT["fail_codes"].append("%s:%s" % (code, repr(e)[:120]))


def main():
    conn = pymysql.connect(**DB)
    target = target_dates(conn)
    conn.close()
    pool = gap_pool(target)
    if LIMIT and LIMIT > 0:
        pool = pool[:LIMIT]
    log("FILL_START window=%s..%s target_dates=%d workers=%d gap_pool=%d"
        % (START, END, len(target), WORKERS, len(pool)))
    if not pool:
        log("NO_GAP")
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(work, it) for it in pool]
        done = 0
        for fu in as_completed(futs):
            try:
                fu.result()
            except Exception:
                pass
            done += 1
            if done % 200 == 0:
                log("progress processed=%d ok=%d fail=%d rows=%d retried=%d"
                    % (done, STAT["ok"], STAT["fail"], STAT["rows"], STAT["retried"]))
    log("FILL_DONE ok=%d fail=%d rows=%d retried=%d"
        % (STAT["ok"], STAT["fail"], STAT["rows"], STAT["retried"]))
    if STAT["fail_codes"]:
        log("fail_sample=" + " | ".join(STAT["fail_codes"][:10]))


if __name__ == "__main__":
    main()
