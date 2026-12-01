#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
核心池 K 线统一抓取（东财 / 腾讯 / 新浪 三源，纯免费）。

设计要点：
1. 只抓数据库视图 v_core_pool（总市值≥200亿、剔ST、上市满1年），小票不逐只拉；
2. 三个数据源各自“串行不并发”，独立限流器（最小间隔 + 随机抖动），合计三源并行；
3. 每源独立熔断器：连续失败即熔断，按 5/10/20 分钟退避，熔断期间任务自动转其他源；
4. 只对窗口内仍有缺口的股票发请求，已齐全的跳过，最大限度减少请求；
5. 全部 INSERT IGNORE 幂等写入，可安全中断、次日续跑。

环境变量：
  KLINE_START=yyyyMMdd  窗口起（默认今天）
  KLINE_END=yyyyMMdd    窗口止（默认今天）
  WORKERS=3             通用工作线程数（同源自锁串行，不会并发打同一源）
  LIMIT=0               仅处理前 N 只（小批量验证，0=全部）
  DRY_RUN=0             1=只打印计划不发请求
  EM_INTERVAL=1.7  TENCENT_INTERVAL=1.2  SINA_INTERVAL=0.9
"""
import os
import re
import json
import time
import random
import datetime
import threading
import queue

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
TODAY = datetime.date.today().strftime("%Y%m%d")
END = os.environ.get("KLINE_END", TODAY)
START = os.environ.get("KLINE_START", END)
WORKERS = int(os.environ.get("WORKERS", "3"))
LIMIT = int(os.environ.get("LIMIT", "0"))
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
TABLE = "cn_stock_daily_kline"
ADJUST = "qfq"
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
}
STAT_LOCK = threading.Lock()
STAT = {"ok": 0, "fail": 0, "rows": 0, "empty": 0, "fail_codes": [], "source_hits": {}}


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def to_dash(yyyymmdd):
    return "%s-%s-%s" % (yyyymmdd[:4], yyyymmdd[4:6], yyyymmdd[6:])


def fnum(v):
    try:
        if v is None or v == "":
            return None
        x = float(v)
        return None if x != x else x
    except Exception:
        return None


# ----------------------------- 限流器 + 熔断器 -----------------------------
class Source:
    def __init__(self, name, interval):
        self.name = name
        self.interval = float(interval)
        self._lock = threading.Lock()
        self._next = 0.0
        self._fails = 0
        self._level = 0
        self._open_until = 0.0
        self._backoffs = [300, 600, 1200]

    def allow(self):
        with self._lock:
            return time.monotonic() >= self._open_until

    def _throttle(self):
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            jitter = random.uniform(0, self.interval * 0.25)
            self._next = now + self.interval + jitter

    def on_success(self):
        with self._lock:
            self._fails = 0
            self._level = 0
            self._open_until = 0.0

    def on_failure(self):
        with self._lock:
            self._fails += 1
            tripped = False
            if self._fails >= 2:
                wait = self._backoffs[min(self._level, len(self._backoffs) - 1)]
                self._open_until = time.monotonic() + wait
                self._level += 1
                self._fails = 0
                tripped = True
            return tripped

    def status(self):
        with self._lock:
            if self._open_until and time.monotonic() < self._open_until:
                return "OPEN(%.0fs)" % (self._open_until - time.monotonic())
            return "OK"

    def get(self, url, params=None, headers=None):
        """带节流的 GET，失败抛异常由上层处理。"""
        self._throttle()
        r = requests.get(url, params=params, headers=headers or HDR, timeout=(5, 15))
        if r.status_code != 200:
            raise RuntimeError("HTTP_%s" % r.status_code)
        return r


# ----------------------------- 三个数据源解析 -----------------------------
def market_prefix(code):
    return "1" if code.startswith("6") else "0"


def fetch_eastmoney(src, code, window_start, window_end):
    """东财 push2his，字段齐全（含成交额/振幅/换手）。"""
    # 前置 12 天，用于计算窗口首日的涨跌幅
    fs = (datetime.datetime.strptime(window_start, "%Y%m%d")
          - datetime.timedelta(days=12)).strftime("%Y%m%d")
    url = "http://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": "%s.%s" % (market_prefix(code), code),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "klt": "101", "fqt": "1", "beg": fs, "end": window_end,
    }
    r = src.get(url, params=params)
    j = r.json()
    klines = (j.get("data") or {}).get("klines") or []
    out = []
    for line in klines:
        p = line.split(",")
        out.append({
            "date": p[0], "open": fnum(p[1]), "close": fnum(p[2]),
            "high": fnum(p[3]), "low": fnum(p[4]), "volume": fnum(p[5]),
            "amount": fnum(p[6]), "amplitude": fnum(p[7]),
            "p_change": fnum(p[8]), "change_amount": fnum(p[9]),
            "turnover": fnum(p[10]),
        })
    return [r for r in out if r["date"] >= to_dash(window_start)]


def fetch_tencent(src, code, window_start, window_end):
    """腾讯 fqkline（qfq），仅 OHLC+量，涨跌幅自算，其余留空。"""
    fs = (datetime.datetime.strptime(window_start, "%Y%m%d")
          - datetime.timedelta(days=12)).strftime("%Y%m%d")
    tcode = ("sh" if code.startswith("6") else "sz") + code
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": "%s,day,%s,%s,640,qfq" % (tcode, to_dash(fs), to_dash(window_end))}
    r = src.get(url, params=params)
    j = r.json()
    node = (j.get("data") or {}).get(tcode, {})
    arr = node.get("qfqday") or node.get("day") or []
    rows = []
    for a in arr:
        rows.append({
            "date": a[0], "open": fnum(a[1]), "close": fnum(a[2]),
            "high": fnum(a[3]), "low": fnum(a[4]), "volume": fnum(a[5]),
            "amount": None, "amplitude": None, "p_change": None,
            "change_amount": None, "turnover": None,
        })
    rows.sort(key=lambda x: x["date"])
    _fill_pchange(rows)
    return [r for r in rows if r["date"] >= to_dash(window_start)]


def fetch_sina(src, code, window_start, window_end):
    """新浪 getKLineData（不复权），先校验窗口内无除权，volume 股→手。"""
    scode = ("sh" if code.startswith("6") else "sz") + code
    sina_hdr = dict(HDR, Referer="https://finance.sina.com.cn")
    # 1) 复权因子，窗口起始后若有除权日则保守跳过（交其他源）
    qurl = "https://finance.sina.com.cn/realstock/company/%s/qfq.js" % scode
    qr = src.get(qurl, headers=sina_hdr)
    m = re.search(r"\{.*\}", qr.text, re.S)
    if not m:
        raise RuntimeError("qfq_factor_unparsable")
    factor = json.loads(m.group(0)).get("data", [])
    if any(item.get("d", "") >= to_dash(window_start) for item in factor):
        return None  # 标记：窗口内有除权，需转源
    # 2) 日线，datalen 覆盖窗口
    span = (datetime.datetime.strptime(window_end, "%Y%m%d")
            - datetime.datetime.strptime(window_start, "%Y%m%d")).days + 15
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_k=/CN_MarketDataService.getKLineData"
    params = {"symbol": scode, "scale": "240", "ma": "no",
              "datalen": str(max(30, span + 10))}
    r = src.get(url, params=params, headers=sina_hdr)
    m = re.search(r"\[.*\]", r.text, re.S)
    if not m:
        return []
    rows = []
    for a in json.loads(m.group(0)):
        vol = fnum(a["volume"])
        rows.append({
            "date": a["day"], "open": fnum(a["open"]), "close": fnum(a["close"]),
            "high": fnum(a["high"]), "low": fnum(a["low"]),
            "volume": (vol / 100.0 if vol is not None else None),
            "amount": None, "amplitude": None, "p_change": None,
            "change_amount": None, "turnover": None,
        })
    rows.sort(key=lambda x: x["date"])
    _fill_pchange(rows)
    return [r for r in rows if r["date"] >= to_dash(window_start)]


def _fill_pchange(rows):
    prev = None
    for r in rows:
        c = r["close"]
        if c is not None and prev not in (None, 0):
            r["change_amount"] = c - prev
            r["p_change"] = (c - prev) / prev * 100.0
        prev = c


# ----------------------------- 数据库 -----------------------------
def db_connect():
    return pymysql.connect(**DB)


def load_plan():
    """返回 (任务列表, 窗口内目标交易日数)。只保留有缺口的股票。"""
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT code, name FROM v_core_pool ORDER BY code")
    pool = [(r[0], r[1] or "") for r in cur.fetchall()]
    cur.execute("SELECT DISTINCT date FROM `%s` WHERE date BETWEEN %%s AND %%s"
                % TABLE, (to_dash(START), to_dash(END)))
    target_dates = {str(r[0]) for r in cur.fetchall()}
    cur.execute("SELECT code, COUNT(DISTINCT date) FROM `%s` WHERE date BETWEEN %%s AND %%s GROUP BY code"
                % TABLE, (to_dash(START), to_dash(END)))
    have = {r[0]: r[1] for r in cur.fetchall()}
    conn.close()
    need = len(target_dates)
    if need > 0:
        pool = [(c, n) for (c, n) in pool if have.get(c, 0) < need]
    return pool, need


def insert_rows(code, name, rows):
    if not rows:
        return 0
    payload = [(code, name, r["date"], ADJUST, r["open"], r["close"], r["high"],
                r["low"], r["volume"], r["amount"], r["amplitude"],
                r["p_change"], r["change_amount"], r["turnover"]) for r in rows]
    conn = db_connect()
    cur = conn.cursor()
    sql = ("INSERT IGNORE INTO `%s` "
           "(code,name,date,adjust,open,close,high,low,volume,amount,amplitude,"
           "p_change,change_amount,turnover) VALUES "
           "(%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % TABLE)
    cur.executemany(sql, payload)
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


# ----------------------------- 调度主循环 -----------------------------
def main():
    sources = {
        "em": Source("em", os.environ.get("EM_INTERVAL", "1.7")),
        "tencent": Source("tencent", os.environ.get("TENCENT_INTERVAL", "1.2")),
        "sina": Source("sina", os.environ.get("SINA_INTERVAL", "0.9")),
    }
    fetcher = {"em": fetch_eastmoney, "tencent": fetch_tencent, "sina": fetch_sina}
    pool, need = load_plan()
    if LIMIT:
        pool = pool[:LIMIT]
    log("PLAN window=%s..%s target_dates=%d gap_pool=%d workers=%d dry=%d"
        % (START, END, need, len(pool), WORKERS, DRY_RUN))
    if not pool:
        log("NO_GAP 核心池窗口内已齐全，无需请求")
        return
    if DRY_RUN:
        log("DRY_RUN exit. sample=%s" % ",".join(c for c, _ in pool[:10]))
        return

    tasks = queue.Queue()
    for code, name in pool:
        # 按代码哈希决定首选源顺序，均匀分布
        order = sorted(sources.keys(), key=lambda s: (hash(code + s) % 1000))
        tasks.put({"code": code, "name": name, "order": order, "tried": set()})

    def worker():
        while True:
            try:
                task = tasks.get_nowait()
            except queue.Empty:
                return
            code, name = task["code"], task["name"]
            chosen = None
            for sname in task["order"]:
                if sname in task["tried"]:
                    continue
                if sources[sname].allow():
                    chosen = sname
                    break
            if chosen is None:
                # 所有源都熔断或试过，稍后再排队
                if len(task["tried"]) < len(sources):
                    time.sleep(2)
                    tasks.put(task)
                else:
                    with STAT_LOCK:
                        STAT["fail"] += 1
                        STAT["fail_codes"].append("%s:all_sources" % code)
                tasks.task_done()
                continue
            src = sources[chosen]
            try:
                rows = fetcher[chosen](src, code, START, END)
                if rows is None:
                    # 新浪提示窗口内有除权，换源
                    src.on_success()
                    task["tried"].add(chosen)
                    tasks.put(task)
                    tasks.task_done()
                    continue
                src.on_success()
                if not rows:
                    with STAT_LOCK:
                        STAT["empty"] += 1
                else:
                    n = insert_rows(code, name, rows)
                    with STAT_LOCK:
                        STAT["ok"] += 1
                        STAT["rows"] += n
                        STAT["source_hits"][chosen] = STAT["source_hits"].get(chosen, 0) + 1
            except Exception as e:
                tripped = src.on_failure()
                task["tried"].add(chosen)
                if tripped:
                    log("CIRCUIT_OPEN source=%s for %s" % (chosen, src.status()))
                tasks.put(task)  # 换源重试
            tasks.task_done()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(WORKERS)]
    for t in threads:
        t.start()
    # 进度观察
    total = len(pool)
    while any(t.is_alive() for t in threads):
        time.sleep(20)
        done = STAT["ok"] + STAT["fail"] + STAT["empty"]
        log("progress %d/%d ok=%d empty=%d fail=%d rows=%d | %s"
            % (done, total, STAT["ok"], STAT["empty"], STAT["fail"], STAT["rows"],
               " ".join("%s=%s" % (k, v.status()) for k, v in sources.items())))
    for t in threads:
        t.join()
    log("DONE ok=%d empty=%d fail=%d rows=%d source_hits=%s"
        % (STAT["ok"], STAT["empty"], STAT["fail"], STAT["rows"], STAT["source_hits"]))
    if STAT["fail_codes"]:
        log("fail_sample=" + " | ".join(STAT["fail_codes"][:10]))


if __name__ == "__main__":
    main()
