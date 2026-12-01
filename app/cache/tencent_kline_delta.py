#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
腾讯行情源 K 线补数（东财 push2his 被封时的替代路径）。

- 数据源：https://web.ifzq.gtimg.cn/appstock/app/fqkline/get （前复权日K，qfq）
- 股票池：cn_stock_spot 去重（仅沪深主板/创业板，6 位数字代码）
- 落库：INSERT IGNORE，主键(code,date,adjust)，重跑幂等
- 腾讯 fqkline 仅返回 [日期,开,收,高,低,成交量]；
  成交额/振幅/换手率该接口不提供，先填 NULL；涨跌幅/涨跌额按序列内相邻收盘计算。

环境变量：
  T_KLINE_START=yyyyMMdd  窗口起（缺省=今天）
  T_KLINE_END=yyyyMMdd    窗口止（缺省=今天）
  T_WORKERS=4             并发线程
  T_LIMIT=0               >0 只取前 N 只（小批实测）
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
WORKERS = int(os.environ.get("T_WORKERS", "4"))
LIMIT = int(os.environ.get("T_LIMIT", "0"))
TABLE = "cn_stock_daily_kline"
LOCK = threading.Lock()
STAT = {"ok": 0, "fail": 0, "rows": 0, "fail_codes": []}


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
    """6 位数字代码 -> 腾讯带前缀代码。"""
    if code.startswith("6"):
        return "sh" + code
    return "sz" + code  # 0/3 开头均为深市


def fetch_tencent(code):
    tcode = tencent_code(code)
    s = "%s-%s-%s" % (START[:4], START[4:6], START[6:])
    e = "%s-%s-%s" % (END[:4], END[4:6], END[6:])
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": "%s,day,%s,%s,640,qfq" % (tcode, s, e)}
    r = requests.get(url, params=params, timeout=(5, 15))
    j = r.json()
    node = j.get("data", {}).get(tcode, {})
    arr = node.get("qfqday") or node.get("day") or []
    return arr


def stock_pool():
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute("SELECT code, MAX(name) FROM cn_stock_spot GROUP BY code ORDER BY code")
    rows = cur.fetchall()
    conn.close()
    return [(r[0], r[1] or "") for r in rows]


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
        arr = fetch_tencent(code)
        if not arr:
            with LOCK:
                STAT["fail"] += 1
                STAT["fail_codes"].append(code + ":empty")
            return
        # 按日期排序，计算序列内相邻日的涨跌幅/涨跌额
        arr = sorted(arr, key=lambda x: x[0])
        rows = []
        prev_close = None
        for a in arr:
            date, op, cl, hi, lo, vol = a[0], a[1], a[2], a[3], a[4], a[5]
            close = _f(cl)
            change_amount = None
            p_change = None
            if close is not None and prev_close is not None and prev_close != 0:
                change_amount = close - prev_close
                p_change = (close - prev_close) / prev_close * 100.0
            rows.append((
                code, name, date, ADJUST,
                _f(op), close, _f(hi), _f(lo), _f(vol),
                None, None, p_change, change_amount, None,
            ))
            prev_close = close
        n = upsert_rows(rows)
        with LOCK:
            STAT["ok"] += 1
            STAT["rows"] += n
        time.sleep(random.uniform(0.05, 0.16))
    except Exception as e:
        with LOCK:
            STAT["fail"] += 1
            STAT["fail_codes"].append("%s:%s" % (code, repr(e)[:150]))


def count_rows():
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM `%s` WHERE adjust=%%s" % TABLE, (ADJUST,))
    n = cur.fetchone()[0]
    conn.close()
    return n


def main():
    before = count_rows()
    pool = stock_pool()
    if LIMIT and LIMIT > 0:
        pool = pool[:LIMIT]
    log("TENCENT_DELTA_START window=%s..%s workers=%d pool=%d before=%d"
        % (START, END, WORKERS, len(pool), before))
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(work, it) for it in pool]
        done = 0
        for fu in as_completed(futs):
            try:
                fu.result()
            except Exception:
                pass
            done += 1
            if done % 500 == 0:
                log("progress processed=%d ok=%d fail=%d rows=%d"
                    % (done, STAT["ok"], STAT["fail"], STAT["rows"]))
    after = count_rows()
    log("TENCENT_DELTA_DONE ok=%d fail=%d rows_inserted=%d before=%d after=%d delta=%d"
        % (STAT["ok"], STAT["fail"], STAT["rows"], before, after, after - before))
    if STAT["fail_codes"]:
        log("fail_codes_sample=" + " | ".join(STAT["fail_codes"][:15]))


if __name__ == "__main__":
    main()
