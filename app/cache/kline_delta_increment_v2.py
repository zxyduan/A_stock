#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
盘后增量补抓 A 股前复权日线 loader —— P1 增强参考版 v2（相对现版 kline_delta_increment.py）。

v2 增强点（对应评审方案 P1-1）：
1. empty（停牌/无 bar）与 error（异常）分离计数；仅 error>0 时进程退出码=1；
2. 新增交易日闸口 KLINE_GATE_SKIP_NONTRADE=1（默认 0 保守不拦截），非交易日打印 DELTA_SKIP；
3. 跑完输出 DELTA_HEALTH：max_date / rows / codes / 近14日缺口代码数，便于水位监控；
4. error 明细全量落 instock/log/kline_delta_errors_YYYYMMDD.log（现版只 sample 15 条）；
5. 取消隐式 CREATE TABLE IF NOT EXISTS DDL，改为只读 schema 校验，结构不符退出 2；
6. 保留原幂等核心：INSERT IGNORE + 主键(code,date,adjust)、同步预热 code_id_map_em、限频抖动。

环境变量（与现版兼容，新增标注 [新]）：
  KLINE_START=yyyyMMdd  窗口起（缺省=KLINE_END）
  KLINE_END=yyyyMMdd    窗口止（缺省=今天）
  KLINE_ADJUST=qfq      复权口径
  KLINE_WORKERS=4       并发线程
  KLINE_LIMIT=0         >0 只跑前 N 只（小批实测）
  KLINE_GATE_SKIP_NONTRADE=0 [新] 1=非交易日直接 SKIP 退出（确认 trd 语义后再开）
退出码：0=成功(允许 empty)；1=存在 error 类失败；2=schema/前置校验失败。
"""
import os
import sys
import time
import random
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import pymysql

DB = dict(
    host=os.environ.get("db_host", "InStockDbService"),
    user=os.environ.get("db_user", "root"),
    password=os.environ.get("db_password", "root"),
    database=os.environ.get("db_database", "instockdb"),
    charset="utf8mb4",
    autocommit=False,
)
ADJUST = os.environ.get("KLINE_ADJUST", "qfq")
END = os.environ.get("KLINE_END", datetime.date.today().strftime("%Y%m%d"))
START = os.environ.get("KLINE_START", END)
WORKERS = int(os.environ.get("KLINE_WORKERS", "4"))
LIMIT = int(os.environ.get("KLINE_LIMIT", "0"))
GATE = os.environ.get("KLINE_GATE_SKIP_NONTRADE", "0") == "1"

TABLE = "cn_stock_daily_kline"
CN2EN = {
    "日期": "date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low",
    "成交量": "volume", "成交额": "amount", "振幅": "amplitude", "涨跌幅": "p_change",
    "涨跌额": "change_amount", "换手率": "turnover",
}
REQUIRED_COLS = {"code", "name", "date", "adjust", "open", "close", "high", "low",
                 "volume", "amount", "amplitude", "p_change", "change_amount", "turnover"}
LOCK = threading.Lock()
STAT = {"ok": 0, "empty": 0, "error": 0, "rows": 0,
        "error_codes": [], "empty_sample": []}


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def _f(v):
    try:
        if v is None:
            return None
        x = float(v)
        if x != x:  # NaN
            return None
        return x
    except Exception:
        return None


def verify_schema():
    """只读校验表与必备列；不建表、不改表。表结构不符返回 False（main 退出 2）。"""
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute("SHOW TABLES LIKE %s", (TABLE,))
    if cur.fetchone() is None:
        log("SCHEMA_MISSING_TABLE %s（不自动建表，由全量 loader/迁移负责）" % TABLE)
        conn.close()
        return False
    cur.execute("SHOW COLUMNS FROM `%s`" % TABLE)
    have = {r[0] for r in cur.fetchall()}
    conn.close()
    missing = REQUIRED_COLS - have
    if missing:
        log("SCHEMA_MISSING_COLS %s" % ",".join(sorted(missing)))
        return False
    return True


def count_rows():
    conn = pymysql.connect(**DB); cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM `%s` WHERE adjust=%%s" % TABLE, (ADJUST,))
    n = cur.fetchone()[0]; conn.close(); return n


def latest_trade_date():
    """复用容器内交易日历；不可用时返回 None（降级，不阻断抓取）。"""
    try:
        import instock.lib.trade_time as trd
        run_date, _ = trd.get_trade_date_last()
        return str(run_date)[:10]
    except Exception as e:
        log("trade_calendar unavailable, gate degraded: %s" % repr(e)[:120])
        return None


def stock_pool():
    conn = pymysql.connect(**DB); cur = conn.cursor()
    cur.execute(
        "SELECT code, MAX(name) AS name FROM cn_stock_spot GROUP BY code ORDER BY code")
    rows = cur.fetchall(); conn.close()
    return [(r[0], r[1] or "") for r in rows]


def upsert_rows(code, name, rows):
    if not rows:
        return 0
    conn = pymysql.connect(**DB); cur = conn.cursor()
    sql = (
        "INSERT IGNORE INTO `%s` "
        "(code,name,date,adjust,open,close,high,low,volume,amount,amplitude,p_change,change_amount,turnover) "
        "VALUES (%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s,%%s)" % TABLE
    )
    cur.executemany(sql, rows)
    n = cur.rowcount
    conn.commit(); conn.close()
    return n


def work(item):
    code, name = item
    try:
        import instock.core.crawling.stock_hist_em as she
        df = she.stock_zh_a_hist(symbol=code, period="daily",
                                 start_date=START, end_date=END, adjust=ADJUST)
        if df is None or len(df) == 0:
            with LOCK:
                STAT["empty"] += 1
                if len(STAT["empty_sample"]) < 20:
                    STAT["empty_sample"].append(code + ":empty")
            return
        df = df.rename(columns=CN2EN)
        rows = []
        for r in df.itertuples(index=False):
            rd = dict(zip(df.columns, r))
            rows.append((
                code, name, str(rd["date"])[:10], ADJUST,
                _f(rd.get("open")), _f(rd.get("close")), _f(rd.get("high")), _f(rd.get("low")),
                _f(rd.get("volume")), _f(rd.get("amount")), _f(rd.get("amplitude")),
                _f(rd.get("p_change")), _f(rd.get("change_amount")), _f(rd.get("turnover")),
            ))
        n = upsert_rows(code, name, rows)
        with LOCK:
            STAT["ok"] += 1; STAT["rows"] += n
        time.sleep(random.uniform(0.05, 0.18))
    except Exception as e:
        with LOCK:
            STAT["error"] += 1
            STAT["error_codes"].append("%s:%s" % (code, repr(e)[:200]))


def health_check(ltd):
    """水位与缺口校验，输出 DELTA_HEALTH；返回近14日缺口代码数。"""
    conn = pymysql.connect(**DB); cur = conn.cursor()
    cur.execute("SELECT MAX(date), COUNT(*), COUNT(DISTINCT code) FROM `%s` WHERE adjust=%%s" % TABLE, (ADJUST,))
    max_date, cnt, codes = cur.fetchone()
    cur.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT code FROM cn_stock_spot "
        "WHERE date=(SELECT MAX(date) FROM cn_stock_spot)) s "
        "LEFT JOIN (SELECT DISTINCT code FROM `%s` WHERE adjust=%%s "
        "AND date >= CURDATE() - INTERVAL 14 DAY) k USING(code) WHERE k.code IS NULL" % TABLE,
        (ADJUST,))
    gap14 = cur.fetchone()[0]
    conn.close()
    log("DELTA_HEALTH max_date=%s rows=%d codes=%d gap14d=%d latest_trade_date=%s"
        % (max_date, cnt, codes, gap14, ltd))
    if ltd and str(max_date) < ltd:
        log("HEALTH_WARN kline max_date=%s behind latest_trade_date=%s, 需人工补窗" % (max_date, ltd))
    return gap14


def dump_error_detail():
    if not STAT["error_codes"]:
        return
    try:
        log_dir = "/data/InStock/instock/log"
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, "kline_delta_errors_%s.log"
                            % datetime.date.today().strftime("%Y%m%d"))
        with open(path, "a", encoding="utf-8") as f:
            f.write("===== %s window=%s..%s =====\n"
                    % (time.strftime("%F %T"), START, END))
            f.write("\n".join(STAT["error_codes"]) + "\n")
        log("error_detail_written %s (%d codes)" % (path, len(STAT["error_codes"])))
    except Exception as e:
        log("dump_error_detail failed: %r" % e)


def main():
    if not verify_schema():
        sys.exit(2)

    today = datetime.date.today().strftime("%Y-%m-%d")
    ltd = latest_trade_date()
    log("GATE today=%s latest_trade_date=%s gate_skip_nontrade=%d" % (today, ltd, int(GATE)))
    if GATE and ltd and ltd != today:
        log("DELTA_SKIP non-trading day: today=%s latest_trade_date=%s" % (today, ltd))
        return

    before = count_rows()
    t0 = time.time()
    try:
        import instock.core.crawling.stock_hist_em as she
        she.code_id_map_em()
        log("warmup code_id_map_em done %.1fs" % (time.time() - t0))
    except Exception as e:
        log("warmup code_id_map_em failed, continue: %s" % repr(e)[:160])

    pool = stock_pool()
    if LIMIT and LIMIT > 0:
        pool = pool[:LIMIT]
    log("DELTA_START window=%s..%s adjust=%s workers=%d pool=%d table_before=%d"
        % (START, END, ADJUST, WORKERS, len(pool), before))
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(work, it) for it in pool]
        done = 0
        for fu in as_completed(futs):
            try:
                fu.result()
            except Exception:
                pass
            done += 1
            if done % 100 == 0:
                log("progress processed=%d ok=%d empty=%d error=%d rows=%d"
                    % (done, STAT["ok"], STAT["empty"], STAT["error"], STAT["rows"]))
    after = count_rows()
    log("DELTA_DONE ok=%d empty=%d error=%d rows_inserted=%d table_before=%d table_after=%d delta=%d"
        % (STAT["ok"], STAT["empty"], STAT["error"], STAT["rows"], before, after, after - before))
    if STAT["empty_sample"]:
        log("empty_sample=" + " | ".join(STAT["empty_sample"][:15]))
    dump_error_detail()
    health_check(ltd)

    if STAT["error"] > 0:
        log("DELTA_FAIL error=%d (empty=%d 为无数据/停牌，不计失败)" % (STAT["error"], STAT["empty"]))
        sys.exit(1)


if __name__ == "__main__":
    main()
