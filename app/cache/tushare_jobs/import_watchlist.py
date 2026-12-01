#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入 P2 自选池 CSV 到 cfg_watchlist（幂等）。

纪律（P2 方案 4.1）：
- 默认 dry-run，只统计不写库；显式 --apply 才写入。
- 已存在行默认只刷新 name/strategy_tag/note/src_file；
  不覆盖之后在库里手改的 enabled / support_override / alert_level。
- --replace-config 才用 CSV 覆盖 enabled / support_override；
  alert_level 始终不被 CSV 覆盖（CSV 无此列），需在库内单独 UPDATE。

用法（容器内 job 目录）：
  python3 import_watchlist.py --csv watchlist_import_xxx.csv
  python3 import_watchlist.py --csv watchlist_import_xxx.csv --apply
"""
import argparse
import csv
import os

import db

INSERT_COLS = ["ts_code", "name", "strategy_tag", "support_override",
               "enabled", "note", "src_file"]
REFRESH_COLS = ["name", "strategy_tag", "note", "src_file"]
REPLACE_EXTRA_COLS = ["enabled", "support_override"]


def parse_enabled(v):
    s = (v or "").strip().upper()
    if s in ("Y", "1", "TRUE", "T", "YES"):
        return 1
    if s in ("N", "0", "FALSE", "F", "NO"):
        return 0
    raise ValueError(f"无法识别 enabled: {v!r}")


def parse_decimal(v):
    s = (v or "").strip()
    if not s:
        return None
    return float(s)


def load_csv(path):
    rows = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"ts_code", "name", "strategy_tag",
                    "support_override", "enabled", "note"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV 缺列: {sorted(missing)}")
        for i, r in enumerate(reader, start=2):
            ts_code = (r["ts_code"] or "").strip()
            if not ts_code:
                continue
            rows.append([
                ts_code,
                (r["name"] or "").strip() or None,
                (r["strategy_tag"] or "dividend").strip(),
                parse_decimal(r["support_override"]),
                parse_enabled(r["enabled"]),
                (r["note"] or "").strip() or None,
                os.path.basename(path),
            ])
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--replace-config", action="store_true",
                    help="已存在行也用 CSV 覆盖 enabled/support_override")
    args = ap.parse_args()

    rows = load_csv(args.csv)
    n_on = sum(r[4] for r in rows)
    n_off = len(rows) - n_on
    tags = {}
    for r in rows:
        tags[r[2]] = tags.get(r[2], 0) + 1
    print(f"CSV 解析 {len(rows)} 行：启用 {n_on} / 停用 {n_off}；标签 {tags}")

    conn = db.get_conn()
    try:
        if not db.table_exists(conn, "cfg_watchlist"):
            raise SystemExit("cfg_watchlist 不存在，请先执行 sql/p2_watch_schema.sql")

        existing = {r[0] for r in db.query(conn, "SELECT ts_code FROM cfg_watchlist")}
        will_insert = [r for r in rows if r[0] not in existing]
        will_update = [r for r in rows if r[0] in existing]
        print(f"库内现有 {len(existing)} 只；本次新增 {len(will_insert)}，"
              f"已存在刷新 {len(will_update)}"
              f"（{'覆盖 enabled/override' if args.replace_config else '保留库内 enabled/override/alert_level'}）")

        overrides = [r[0] for r in rows if r[3] is not None]
        if overrides:
            print("含手填支撑：", overrides)

        if not args.apply:
            print("DRY-RUN：未写库。确认后加 --apply。")
            for r in rows[:5]:
                print("  sample:", r[0], r[1], r[2], "en=", r[4], "sup=", r[3])
            return 0

        update_cols = list(REFRESH_COLS)
        if args.replace_config:
            update_cols += REPLACE_EXTRA_COLS
        n = db.upsert(conn, "cfg_watchlist", INSERT_COLS, rows,
                      update_cols=update_cols)
        conn.commit()
        total = db.query(conn, "SELECT COUNT(*), SUM(enabled) FROM cfg_watchlist")[0]
        print(f"upsert 影响行数 {n}；cfg_watchlist 现 {total[0]} 行，启用 {total[1]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
