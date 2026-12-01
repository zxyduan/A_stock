#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读诊断：最新日 2026-11-27 全池 next_status=proposed 的标的里，
哪些是“陈旧/孤儿预案”（选中预案公告日 <= 最近一次已实施除息日，或长期未落地）。
不写任何表。"""
import datetime as dt

import db
import build_watch_daily as B

DAY = dt.date(2026, 11, 27)
PENDING = ("预案", "股东大会通过", "预披露")

conn = db.get_conn()
try:
    rows = db.query(conn,
        "SELECT ts_code,name FROM cfg_watchlist WHERE enabled=1 ORDER BY ts_code")
    name = dict(rows)
    codes = [r[0] for r in rows]
    p = B.load_params(B.DEFAULT_PARAMS)
    div_cfg = p.get("dividend", {})
    dmap = B.load_dividends(conn, codes)

    status_count = {}
    proposed = []
    for code in codes:
        recs = dmap.get(code, [])
        info = B.dividend_info_for(recs, DAY, div_cfg)
        if not info:
            status_count["none_info"] = status_count.get("none_info", 0) + 1
            continue
        st = info["next_status"]
        status_count[st] = status_count.get(st, 0) + 1
        if st != "proposed":
            continue

        impl = [r for r in recs if r["proc"] == "实施"
                and (r["ex"] or r["pay"]) and (r["ex"] or r["pay"]) <= DAY]
        last_ex = max((r["ex"] or r["pay"]) for r in impl) if impl else None
        impl_periods = {r.get("period") for r in impl if r.get("period")}
        last_period = None
        if impl:
            last_row = max(impl, key=lambda r: r["ex"] or r["pay"])
            last_period = last_row.get("period")
        covered = set(impl_periods)
        if last_period:
            covered.add(last_period)

        orphans = []
        for r in recs:
            if r["proc"] not in PENDING:
                continue
            if not r["cash"] or float(r["cash"]) <= 0:
                continue
            ann = r.get("ann")
            if ann and ann > DAY:
                continue
            per = r.get("period")
            if per and per in covered:
                continue
            if per and any(i.get("period") == per for i in impl):
                continue
            orphans.append(r)
        chosen = max(orphans, key=lambda r: r.get("period") or dt.date.min) if orphans else None
        ann = chosen.get("ann") if chosen else None
        age_days = (DAY - ann).days if ann else None
        stale_time = bool(last_ex and ann and ann <= last_ex)
        stale_age = bool(age_days and age_days > 540)
        verdict = "STALE" if (stale_time or stale_age) else "active"
        proposed.append((verdict, code, name.get(code, ""),
                         info.get("next_period"), info.get("next_cash"),
                         ann.isoformat() if ann else None,
                         chosen.get("proc") if chosen else None,
                         chosen.get("period") if chosen else None,
                         last_ex.isoformat() if last_ex else None,
                         age_days))

    print("== 最新日 next_status 分布 ==", status_count)
    print(f"== proposed 共 {len(proposed)}；陈旧判定 ==")
    stale_n = 0
    for v, code, nm, per, cash, ann, proc, rawper, lastex, age in sorted(
            proposed, key=lambda x: (x[0] != "STALE", x[1])):
        if v == "STALE":
            stale_n += 1
        print(f"[{v:6s}] {code} {nm[:8]:<8} 选中={per}/{cash} "
              f"ann={ann} proc={proc} period={rawper} last_ex={lastex} age={age}d")
    print(f"陈旧疑似 {stale_n}/{len(proposed)}")

    # 历史区间 proposed 行数（预计算 JSON）
    hist = db.query(conn, """
        SELECT COUNT(*), COUNT(DISTINCT ts_code) FROM watch_signal_daily
        WHERE trade_date BETWEEN '2025-11-18' AND '2026-11-27'
          AND JSON_UNQUOTE(JSON_EXTRACT(dividend_info,'$.next_status'))='proposed'""")
    print("== 250日区间 dividend_info=proposed 行/标的 ==", hist[0])
finally:
    conn.close()
print("DIAG_DONE")
