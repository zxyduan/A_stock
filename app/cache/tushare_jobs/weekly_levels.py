#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：周线重采样，输出周线MA/摆动高低点/斐波那契位。仅 SELECT。"""
import datetime as dt

import db

CONN = db.get_conn()


def q(sql, args=None):
    return db.query(CONN, sql, args)


def to_date(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v if isinstance(v, dt.date) and not isinstance(v, dt.datetime) else v.date()
    s = str(v)
    return dt.date(int(s[0:4]), int(s[4:6]), int(s[6:8]))


def fetch(code, etf=False):
    if etf:
        rows = q(
            "SELECT date,open,high,low,close FROM cn_etf_daily_kline "
            "WHERE code=%s AND adjust='qfq' ORDER BY date", (code,))
        return [(to_date(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows]
    # 股票：前复权，OHLC*factor/最新因子（最新价=现价）
    rows = q(
        "SELECT d.trade_date,d.open,d.high,d.low,d.close,a.adj_factor "
        "FROM ts_raw_daily d LEFT JOIN ts_adj_factor a "
        "ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date "
        "WHERE d.ts_code=%s ORDER BY d.trade_date", (code,))
    denom = float(rows[-1][5] or 1.0)
    out = []
    for r in rows:
        f = float(r[5] or 1.0) / denom
        out.append((to_date(r[0]), float(r[1]) * f, float(r[2]) * f,
                    float(r[3]) * f, float(r[4]) * f))
    return out


def weekly(daily):
    buckets = {}
    order = []
    for d, o, h, l, c in daily:
        key = d.isocalendar()[0:2]
        if key not in buckets:
            buckets[key] = {"d": d, "o": o, "h": h, "l": l, "c": c}
            order.append(key)
            continue
        b = buckets[key]
        b["h"] = max(b["h"], h)
        b["l"] = min(b["l"], l)
        if d > b["d"]:
            b["d"], b["c"] = d, c
    return [buckets[k] for k in order]


def ma(vals, n):
    if len(vals) < n:
        return None
    return round(sum(vals[-n:]) / n, 4)


def swings(wk, w=5):
    hs, ls = [], []
    for i in range(w, len(wk) - w):
        seg_h = max(x["h"] for x in wk[i - w:i + w + 1])
        seg_l = min(x["l"] for x in wk[i - w:i + w + 1])
        if wk[i]["h"] == seg_h:
            hs.append((wk[i]["d"], round(wk[i]["h"], 4)))
        if wk[i]["l"] == seg_l:
            ls.append((wk[i]["d"], round(wk[i]["l"], 4)))
    return hs, ls


def analyze(name, code, etf=False, rnd=2):
    daily = fetch(code, etf)
    wk = weekly(daily)
    closes = [x["c"] for x in wk]
    cur = wk[-1]
    print("\n" + "=" * 64)
    print(f"{name} {code}  周线 {len(wk)} 周  最新周 {cur['d']} 周收 {round(cur['c'], rnd)}")
    print("周线 MA5/10/20/30/60/120 =",
          [ma(closes, n) for n in (5, 10, 20, 30, 60, 120)])
    print("近12周 OHLC:")
    for x in wk[-12:]:
        print("  ", x["d"], "O", round(x["o"], rnd), "H", round(x["h"], rnd),
              "L", round(x["l"], rnd), "C", round(x["c"], rnd))
    hs, ls = swings(wk, 5)
    print("近3年摆动高点:", [(str(d), v) for d, v in hs if d >= wk[-1]["d"] - dt.timedelta(days=1095)])
    print("近3年摆动低点:", [(str(d), v) for d, v in ls if d >= wk[-1]["d"] - dt.timedelta(days=1095)])
    win = wk[-156:]
    H = max(x["h"] for x in win)
    Hd = [x["d"] for x in win if x["h"] == H][0]
    after = [x for x in win if x["d"] >= Hd]
    L = min(x["l"] for x in after)
    print("近3年顶 H", round(H, rnd), str(Hd), " 其后最低 L", round(L, rnd))
    for r in (0.236, 0.382, 0.5, 0.618):
        print(f"  反弹 {int(r*100)}% = {round(L + (H - L) * r, rnd)}")
    print("上市以来最高/最低:", round(max(x['h'] for x in wk), rnd), round(min(x['l'] for x in wk), rnd))


analyze("宁德时代", "300750.SZ", etf=False, rnd=2)
analyze("电池50ETF", "159796", etf=True, rnd=3)
analyze("新能源车ETF", "515030", etf=True, rnd=3)
