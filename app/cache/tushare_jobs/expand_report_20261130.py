#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""红利扩池验收报告（2026-11-30，只读）。

输出：
  1) 新增 95 只信号行数/交易日覆盖、dividend_info 填充与下次状态分布；
  2) 模拟推送事件量（状态迁移 + NEAR 5 日冷却，口径同 analyze_alerts.py），
     分 新增95 / 旧27 / 全池；
  3) 最新交易日状态分布与最靠近支撑的新增标的；
  4) 新增个股事件行业分布。
同时把事件明细写 expand_events_20261130.csv。
"""
import csv
import io
from collections import defaultdict

import db

START, END = "2025-11-18", "2026-11-27"
SRC = "watchlist_expand_dividend_20261130.csv"
NEAR_CD = 5
ALERT = ["NEAR", "TOUCH_STABLE", "BREAK_DOWN", "RECLAIM", "TREND_WEAK"]

out = io.StringIO()


def p(*a):
    line = " ".join(str(x) for x in a)
    print(line)
    out.write(line + "\n")


conn = db.get_conn()
try:
    new_rows = db.query(
        conn, "SELECT ts_code,strategy_tag FROM cfg_watchlist WHERE src_file=%s", (SRC,))
    new_codes = {r[0]: r[1] for r in new_rows}
    old_codes = {r[0] for r in db.query(
        conn, "SELECT ts_code FROM cfg_watchlist WHERE enabled=1")}
    p("新增配置", len(new_codes), "；旧启用", len(old_codes))

    # ---------- 1. 覆盖率 ----------
    ph = ",".join(["%s"] * len(new_codes))
    cov = db.query(conn, f"""
        SELECT ts_code, COUNT(*) n, COUNT(DISTINCT trade_date) nd,
               SUM(dividend_info IS NOT NULL AND dividend_info<>'') ndiv
        FROM watch_signal_daily
        WHERE trade_date BETWEEN %s AND %s AND ts_code IN ({ph})
        GROUP BY ts_code""", (START, END, *new_codes))
    got = {r[0]: r for r in cov}
    missing = sorted(set(new_codes) - set(got))
    low = [(r[0], r[1], r[2], r[3]) for r in cov if r[2] < 240]
    total_rows = sum(r[1] for r in cov)
    total_div = sum(int(r[3] or 0) for r in cov)
    p("\n== 覆盖 ==")
    p(f"有信号行 {len(got)}/{len(new_codes)}；总行数 {total_rows}；"
      f"dividend_info 非空 {total_div} ({total_div/max(total_rows,1)*100:.1f}%)")
    p("完全缺行:", missing or "无")
    p("交易日<240（上市晚/停牌）:", low or "无")

    # 分红下次状态
    ds = db.query(conn, f"""
        SELECT JSON_UNQUOTE(JSON_EXTRACT(dividend_info,'$.next_status')) st,
               COUNT(*) FROM watch_signal_daily
        WHERE trade_date=%s AND ts_code IN ({ph})
          AND dividend_info IS NOT NULL AND dividend_info<>''
        GROUP BY st""", (END, *new_codes))
    p("最新日 dividend next_status:", ds)

    # ---------- 2. 事件模拟 ----------
    data = db.query(conn, """
        SELECT trade_date,ts_code,state,support_1_type,support_1_dist
        FROM watch_signal_daily
        WHERE trade_date BETWEEN %s AND %s AND state IS NOT NULL
        ORDER BY ts_code,trade_date""", (START, END))
    dates = sorted({r[0] for r in data})
    pos = {d: i for i, d in enumerate(dates)}
    n_days = len(dates)

    def simulate(codes_set):
        by = defaultdict(list)
        for d, code, st, typ, dist in data:
            if code in codes_set:
                by[code].append((d, st, typ, dist))
        events = []
        for code, g in by.items():
            prev_state = prev_type = None
            last_near_i = -10**9
            last_near_type = None
            for d, st, typ, dist in g:
                i = pos[d]
                fire = False
                if st == "NEAR":
                    changed = (prev_state != "NEAR") or (typ != prev_type)
                    new_type_ok = typ != last_near_type
                    cool_ok = (i - last_near_i) >= NEAR_CD
                    repeat_due = (prev_state == "NEAR" and typ == prev_type
                                  and (i - last_near_i) >= NEAR_CD)
                    if (changed and (new_type_ok or cool_ok)) or repeat_due:
                        fire = True
                        last_near_i, last_near_type = i, typ
                elif st in ("BREAK_DOWN", "RECLAIM", "TOUCH_STABLE"):
                    if st != prev_state or (typ != prev_type and st in
                                            ("BREAK_DOWN", "RECLAIM", "TOUCH_STABLE")):
                        fire = True
                elif st == "TREND_WEAK":
                    if st != prev_state:
                        fire = True
                if fire:
                    events.append((d, code, st, typ, dist))
                prev_state, prev_type = st, typ
        return events

    def summary(name, codes_set):
        ev = simulate(codes_set)
        per_day = defaultdict(int)
        vc = defaultdict(int)
        for d, code, st, typ, dist in ev:
            per_day[d] += 1
            vc[st] += 1
        counts = sorted(per_day.values())
        mean = len(ev) / n_days
        p(f"\n== 模拟推送事件：{name} ==")
        p(f"标的 {len(codes_set)}；交易日 {n_days}；事件 {len(ev)}；"
          f"日均 {mean:.2f}")
        p("  分类:", {t: vc.get(t, 0) for t in ALERT})
        if counts:
            import statistics
            p(f"  每日: median={statistics.median(counts):.0f} "
              f"p90={counts[int(len(counts)*0.9)-1]} "
              f"p95={counts[int(len(counts)*0.95)-1]} max={max(counts)} "
              f"无事件日占比 {sum(1 for d in dates if per_day[d]==0)/n_days*100:.0f}%")
        peak = sorted(per_day.items(), key=lambda x: -x[1])[:5]
        p("  峰值日:", [(str(d), n) for d, n in peak])
        return ev

    ev_new = summary("新增95", set(new_codes))
    ev_old = summary("旧27", old_codes)
    summary("全池", set(new_codes) | old_codes)

    # ---------- 3. 最新日状态 ----------
    latest = db.query(conn, f"""
        SELECT ts_code,state,support_1_type,support_1_dist,close_qfq
        FROM watch_signal_daily
        WHERE trade_date=%s AND ts_code IN ({ph})""", (END, *new_codes))
    sc = defaultdict(int)
    for r in latest:
        sc[r[1]] += 1
    p(f"\n== 最新日 {END} 新增标的状态 ==", dict(sc))
    near = [r for r in latest if r[1] in ("NEAR", "TOUCH_STABLE")]
    near.sort(key=lambda r: abs(float(r[3] or 999)))
    p("最贴近支撑 Top15:")
    name_map = dict(db.query(conn, "SELECT ts_code,name FROM cfg_watchlist"))
    for code, st, typ, dist, close in near[:15]:
        p(f"  {code} {name_map.get(code,'')[:10]:<10} {st:12s} "
          f"{typ or '-':10s} dist={float(dist):.2f}% close={close}")

    # ---------- 4. 行业事件分布（新增个股） ----------
    ind_name = dict(db.query(conn, "SELECT ts_code,industry FROM ts_stock_basic"))
    ind_ev = defaultdict(int)
    for d, code, st, typ, dist in ev_new:
        if new_codes.get(code) == "dividend_index":
            ind_ev[ind_name.get(code) or "未知"] += 1
    p("\n== 新增个股事件行业 Top12 ==")
    for k, v in sorted(ind_ev.items(), key=lambda x: -x[1])[:12]:
        p(f"  {k}: {v}")

    # 事件明细 CSV
    with open("expand_events_20261130.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trade_date", "ts_code", "state", "support_type", "dist_pct"])
        w.writerows(ev_new)
    p("\n事件明细 -> expand_events_20261130.csv", len(ev_new), "行")

    with open("expand_report_20261130.txt", "w", encoding="utf-8") as f:
        f.write(out.getvalue())
finally:
    conn.close()
print("REPORT_DONE")
