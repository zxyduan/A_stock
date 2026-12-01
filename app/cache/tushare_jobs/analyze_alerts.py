#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 影子告警量回测（只读 watch_signal_daily，不写任何表）。

按 P2 方案第 3/4.3 节模拟“状态迁移才推送 + NEAR 冷却 5 交易日”：
- BREAK_DOWN/RECLAIM/TOUCH_STABLE：state 或支撑类型变化（进入新事件）计一次；
- NEAR：进入/换支撑计，但同支撑 5 交易日冷却；持续贴线每 5 日最多再计一次；
- TREND_WEAK：由非 WEAK 进入时计一次，连续不重复。

输出总事件、日均、分类型、每日分布与峰值日；--csv 导出明细。
"""
import argparse

import pandas as pd

import db

ALERT_TYPES = ["NEAR", "TOUCH_STABLE", "BREAK_DOWN", "RECLAIM", "TREND_WEAK"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--near-cooldown", type=int, default=5)
    ap.add_argument("--csv", help="事件明细导出 CSV（容器内路径）")
    args = ap.parse_args()

    conn = db.get_conn()
    try:
        sql = ("SELECT trade_date,ts_code,state,support_1_type,support_1_dist "
               "FROM watch_signal_daily WHERE state IS NOT NULL")
        params = []
        if args.start:
            sql += " AND trade_date>=%s"
            params.append(args.start)
        if args.end:
            sql += " AND trade_date<=%s"
            params.append(args.end)
        sql += " ORDER BY ts_code,trade_date"
        df = pd.DataFrame(db.query(conn, sql, tuple(params)),
                         columns=["date", "code", "state", "stype", "dist"])
    finally:
        conn.close()

    if df.empty:
        print("无数据")
        return 0

    dates = sorted(df["date"].unique())
    pos = {d: i for i, d in enumerate(dates)}
    n_days = len(dates)

    events = []
    for code, g in df.groupby("code"):
        g = g.sort_values("date")
        prev_state = prev_type = None
        last_near_i = -10**9
        last_near_type = None
        cd = args.near_cooldown

        for r in g.itertuples(index=False):
            i = pos[r.date]
            st, typ = r.state, r.stype
            fire = False

            if st == "NEAR":
                changed = (prev_state != "NEAR") or (typ != prev_type)
                new_type_ok = typ != last_near_type
                cool_ok = (i - last_near_i) >= cd
                repeat_due = (prev_state == "NEAR" and typ == prev_type
                              and (i - last_near_i) >= cd)
                if (changed and (new_type_ok or cool_ok)) or repeat_due:
                    fire = True
                    last_near_i = i
                    last_near_type = typ
            elif st in ("BREAK_DOWN", "RECLAIM", "TOUCH_STABLE"):
                if (st != prev_state or
                        (typ != prev_type and st in
                         ("BREAK_DOWN", "RECLAIM", "TOUCH_STABLE"))):
                    fire = True
            elif st == "TREND_WEAK":
                if st != prev_state:
                    fire = True

            if fire:
                events.append((r.date, code, st, typ, r.dist, i))

            prev_state, prev_type = st, typ

    edf = pd.DataFrame(events,
                       columns=["date", "code", "state", "stype", "dist", "di"])

    print(f"回测区间 {dates[0]}~{dates[-1]}，{n_days} 个交易日，"
          f"{df['code'].nunique()} 只标的")
    print(f"模拟推送事件总数 {len(edf)}，日均 {len(edf)/n_days:.2f} 条")
    print("\n分类型事件数：")
    vc = edf["state"].value_counts()
    for t in ALERT_TYPES:
        print(f"  {t:14s} {int(vc.get(t, 0)):5d}  "
              f"日均 {vc.get(t,0)/n_days:.2f}")

    per_day = edf.groupby("date").size().reindex(dates, fill_value=0)
    print("\n每日事件数分布：")
    print(f"  mean={per_day.mean():.2f} median={per_day.median():.1f} "
          f"p90={per_day.quantile(0.9):.1f} p95={per_day.quantile(0.95):.1f} "
          f"max={per_day.max()}")
    print("  无事件日占比 "
          f"{(per_day == 0).mean()*100:.1f}%")

    print("\n峰值日 Top10：")
    for d, n in per_day.sort_values(ascending=False).head(10).items():
        print(f"  {d}  {int(n)}")

    if args.csv:
        edf.to_csv(args.csv, index=False, encoding="utf-8-sig")
        print(f"\n事件明细已导出 {args.csv}（{len(edf)} 行）")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
