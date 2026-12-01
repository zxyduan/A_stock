#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
新浪行情源 K 线缺口补数（东财封、腾讯 WAF 时的备选）。

口径保证：
- 新浪 getKLineData 返回不复权数据；本脚本先拉 qfq.js 复权因子，
  仅当窗口起始日之后不存在任何除权日（窗口内因子恒为 1.0，前复权=原始价）时才入库；
  窗口内有除权的股票跳过（skip_recent_adjust），留待腾讯/东财补，保证 qfq 口径正确。
- volume 新浪单位为“股”，落库统一为“手”（÷100）。
- 涨跌幅/涨跌额按序列内相邻收盘计算；成交额/振幅/换手率接口不提供，填 NULL。

环境变量：
  S_KLINE_START=yyyyMMdd  窗口起
  S_KLINE_END=yyyyMMdd    窗口止
  S_WORKERS=2
  S_LIMIT=0
"""
import os
import re
import json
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
END = os.environ.get("S_KLINE_END", datetime.date.today().strftime("%Y%m%d"))
START = os.environ.get("S_KLINE_START", END)
WORKERS = int(os.environ.get("S_WORKERS", "2"))
LIMIT = int(os.environ.get("S_LIMIT", "0"))
TABLE = "cn_stock_daily_kline"
HDR = {"Referer": "https://finance.sina.com.cn",
       "User-Agent": "Mozilla/5.0"}
LOCK = threading.Lock()
STAT = {"ok": 0, "fail": 0, "rows": 0, "skip_adj": 0, "fail_codes": []}


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def _f(v):
    try:
        if v is None:
            return None
        x = float(v)
        return None if x != x else x
    except Exception:
        return None


def sina_code(code):
    return ("sh" if code.startswith("6") else "sz") + code


def _date(yyyymmdd):
    return "%s-%s-%s" % (yyyymmdd[:4], yyyymmdd[4:6], yyyymmdd[6:])


def has_recent_adjust(scode):
    """窗口起始日之后是否存在除权日；存在则返回 True。"""
    url = "https://finance.sina.com.cn/realstock/company/%s/qfq.js" % scode
    r = requests.get(url, headers=HDR, timeout=(5, 15))
    m = re.search(r"\{.*\}", r.text, re.S)
    if not m:
        return True  # 因子拿不到，保守跳过
    data = json.loads(m.group(0)).get("data", [])
    start_d = _date(START)
    return any(item.get("d", "") >= start_d for item in data)


def fetch_kline(scode):
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_k=/CN_MarketDataService.getKLineData"
    params = {"symbol": scode, "scale": "240", "ma": "no", "datalen": "15"}
    r = requests.get(url, params=params, headers=HDR, timeout=(5, 15))
    m = re.search(r"\[.*\]", r.text, re.S)
    if not m:
        return []
    return json.loads(m.group(0))


def get_retry(fn, *a):
    backoff = [8, 20, 40]
    last = None
    for k in range(4):
        try:
            return fn(*a)
        except Exception as e:
            last = e
            if k < 3:
                time.sleep(backoff[k] + random.uniform(0, 2))
    raise last


def gap_pool():
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT date FROM `%s` WHERE date BETWEEN %%s AND %%s"
                % TABLE, (_date(START), _date(END)))
    target = {str(r[0]) for r in cur.fetchall()}
    cur.execute("SELECT code, MAX(name) FROM cn_stock_spot GROUP BY code ORDER BY code")
    spot = {r[0]: r[1] or "" for r in cur.fetchall()}
    cur.execute("SELECT code, COUNT(DISTINCT date) FROM `%s` WHERE date BETWEEN %%s AND %%s GROUP BY code"
                % TABLE, (_date(START), _date(END)))
    have = {r[0]: r[1] for r in cur.fetchall()}
    conn.close()
    need = len(target)
    return [(c, spot[c]) for c in spot if have.get(c, 0) < need]


def upsert_rows(rows):
    if not rows:
        return 0
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    sql = ("INSERT IGNORE INTO `%s` "
           "(code,name,date,adjust,open,close,high,low,volume,amount,amplitude,p_change,change_amount,turnover) "
           "VALUES (%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % TABLE)
    cur.executemany(sql, rows)
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def work(item):
    code, name = item
    scode = sina_code(code)
    try:
        if get_retry(has_recent_adjust, scode):
            with LOCK:
                STAT["skip_adj"] += 1
            return
        arr = get_retry(fetch_kline, scode)
        if not arr:
            with LOCK:
                STAT["fail"] += 1
                STAT["fail_codes"].append(code + ":empty")
            return
        sd, ed = _date(START), _date(END)
        arr = sorted([a for a in arr if sd <= a["day"] <= ed], key=lambda x: x["day"])
        rows, prev_close = [], None
        for a in arr:
            close = _f(a["close"])
            change_amount = p_change = None
            if close is not None and prev_close not in (None, 0):
                change_amount = close - prev_close
                p_change = (close - prev_close) / prev_close * 100.0
            vol = _f(a["volume"])
            rows.append((
                code, name, a["day"], ADJUST,
                _f(a["open"]), close, _f(a["high"]), _f(a["low"]),
                (vol / 100.0 if vol is not None else None),
                None, None, p_change, change_amount, None,
            ))
            prev_close = close
        n = upsert_rows(rows)
        with LOCK:
            STAT["ok"] += 1
            STAT["rows"] += n
        time.sleep(random.uniform(0.2, 0.5))
    except Exception as e:
        with LOCK:
            STAT["fail"] += 1
            STAT["fail_codes"].append("%s:%s" % (code, repr(e)[:120]))


def main():
    pool = gap_pool()
    if LIMIT:
        pool = pool[:LIMIT]
    log("SINA_FILL_START window=%s..%s workers=%d gap=%d" % (START, END, WORKERS, len(pool)))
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
            if done % 300 == 0:
                log("progress processed=%d ok=%d fail=%d skip=%d rows=%d"
                    % (done, STAT["ok"], STAT["fail"], STAT["skip_adj"], STAT["rows"]))
    log("SINA_FILL_DONE ok=%d fail=%d skip_adj=%d rows=%d"
        % (STAT["ok"], STAT["fail"], STAT["skip_adj"], STAT["rows"]))
    if STAT["fail_codes"]:
        log("fail_sample=" + " | ".join(STAT["fail_codes"][:10]))


if __name__ == "__main__":
    main()
