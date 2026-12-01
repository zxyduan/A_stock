#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成红利扩池候选 CSV + 备份 cfg_watchlist（2026-11-30）。

只读数据库（SELECT / SHOW CREATE），只在 job 目录写文件，不写任何业务表：
  1) 全量备份 cfg_watchlist 到 CSV、SHOW CREATE TABLE 到 .sql；
  2) 取 cfg_index_constituent 最新期 000922.CSI + 000015.SH 成分并集，
     剔除北交所(.BJ) 与已在 cfg_watchlist 的代码；
  3) join 名称/行业/dv_ttm/市值，生成 import_watchlist.py 兼容 CSV，
     新增个股 strategy_tag=dividend_index、ETF=dividend_etf，enabled=N(0)。

容器 job 目录运行：
  python3 gen_expand_candidates_20261130.py
"""
import csv
import os
from datetime import datetime

import db

HERE = os.path.dirname(os.path.abspath(__file__))
STAMP = "20261130"
INDEXES = [("000922.CSI", "中证红利"), ("000015.SH", "上证红利")]

# 近 20 日日均成交额居前的 A 股主流红利 ETF（2026-11-30 侦察）
ETFS = [
    ("512890.SH", "华泰柏瑞红利低波动ETF", 9.53),
    ("515180.SH", "易方达中证红利ETF", 5.38),
    ("563020.SH", "易方达中证红利低波动ETF", 4.61),
    ("515080.SH", "招商中证红利ETF", 3.35),
    ("515450.SH", "南方标普中国A股大盘红利低波50ETF", 2.80),
    ("515300.SH", "嘉实沪深300红利低波动ETF", 2.10),
    ("159547.SZ", "华夏中证红利低波动ETF", 1.38),
]

IMPORT_COLS = ["ts_code", "name", "strategy_tag", "support_override",
               "enabled", "note"]


def chunked(seq, n=500):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def main():
    conn = db.get_conn()
    try:
        # ---------- 1. 备份 cfg_watchlist ----------
        cols = [r[0] for r in db.query(conn, "SHOW COLUMNS FROM cfg_watchlist")]
        rows = db.query(conn, f"SELECT {','.join(cols)} FROM cfg_watchlist ORDER BY ts_code")
        bak_csv = os.path.join(HERE, f"cfg_watchlist_before_expand_{STAMP}.csv")
        with open(bak_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)
        create_sql = db.query(conn, "SHOW CREATE TABLE cfg_watchlist")[0][1]
        bak_sql = os.path.join(HERE, f"cfg_watchlist_schema_{STAMP}.sql")
        with open(bak_sql, "w", encoding="utf-8") as f:
            f.write(create_sql + ";\n")
        print(f"[备份] cfg_watchlist {len(rows)} 行 -> {bak_csv}")
        print(f"[备份] 表结构 -> {bak_sql}")

        existing = {r[0] for r in db.query(conn, "SELECT ts_code FROM cfg_watchlist")}
        print(f"[现池] {len(existing)} 只")

        # ---------- 2. 最新指数成分并集 ----------
        cons = {}  # code -> {idx: (name, weight)}
        for idx_code, idx_name in INDEXES:
            md = db.query(
                conn,
                "SELECT MAX(trade_date) FROM cfg_index_constituent WHERE index_code=%s",
                (idx_code,))[0][0]
            if md is None:
                raise SystemExit(f"{idx_code} 无成分数据，请先 pull_index_constituent.py --apply")
            irows = db.query(
                conn,
                """SELECT con_code, con_name, weight FROM cfg_index_constituent
                   WHERE index_code=%s AND trade_date=%s""",
                (idx_code, md))
            print(f"[指数] {idx_name}({idx_code}) 快照 {md}：{len(irows)} 只")
            for code, cname, weight in irows:
                cons.setdefault(code, {})[idx_code] = (cname, weight)

        all_union = set(cons)
        bj = sorted(c for c in all_union if c.endswith(".BJ"))
        not_bj = {c for c in all_union if not c.endswith(".BJ")}
        already = sorted(c for c in not_bj if c in existing)
        new_codes = sorted(c for c in not_bj if c not in existing)
        print(f"[并集] {len(all_union)} 只；剔除北交所 {len(bj)} {bj}；"
              f"已在池 {len(already)}；全新个股 {len(new_codes)}")

        # ---------- 3. join 名称/行业/dv/市值 ----------
        latest = db.query(conn, "SELECT MAX(trade_date) FROM ts_raw_daily_basic")[0][0]
        info = {}
        for grp in chunked(new_codes):
            ph = ",".join(["%s"] * len(grp))
            for r in db.query(
                    conn,
                    f"""SELECT b.ts_code, s.name, s.industry, b.dv_ttm,
                               b.pe_ttm, b.total_mv
                        FROM ts_raw_daily_basic b
                        LEFT JOIN ts_stock_basic s ON s.ts_code=b.ts_code
                        WHERE b.trade_date=%s AND b.ts_code IN ({ph})""",
                    (latest, *grp)):
                info[r[0]] = r
        print(f"[估值] daily_basic 最新日 {latest}，命中 {len(info)}/{len(new_codes)}")

        out_rows = []
        ind_count = {}
        for code in new_codes:
            srcs = cons[code]
            cname = None
            weights = []
            src_names = []
            for idx_code, idx_name in INDEXES:
                if idx_code in srcs:
                    cn, w = srcs[idx_code]
                    cname = cname or cn
                    src_names.append(idx_name)
                    if w is not None:
                        weights.append(f"{idx_name} {float(w):.2f}%")
            meta = info.get(code)
            name = (meta[1] if meta and meta[1] else cname) or ""
            industry = (meta[2] if meta else None) or "未知"
            dv = meta[3] if meta else None
            mv = (meta[5] or 0) / 10000.0 if meta and meta[5] else None
            ind_count[industry] = ind_count.get(industry, 0) + 1
            parts = [
                "类型=个股",
                "红利指数成分[" + "/".join(src_names) + "]",
                ("权重 " + ",".join(weights)) if weights else "权重 NA",
                f"行业={industry}",
                f"dv_ttm={dv:.2f}%" if dv is not None else "dv_ttm=NA",
                f"总市值={mv:.0f}亿" if mv else "总市值=NA",
                f"扩池批次{STAMP}；默认停用静默回补，待确认后启用",
            ]
            out_rows.append([code, name, "dividend_index", "", "N", "; ".join(parts)])

        # ---------- 4. ETF ----------
        etf_added = 0
        for code, name, amt in ETFS:
            if code in existing:
                print(f"[ETF] {code} 已在池，跳过")
                continue
            note = (f"类型=ETF/红利; 主流A股红利ETF(近20日日均成交约{amt:.1f}亿); "
                    f"扩池批次{STAMP}；默认停用静默回补，待确认后启用；分红按每份口径")
            out_rows.append([code, name, "dividend_etf", "", "N", note])
            etf_added += 1
        print(f"[ETF] 新增 {etf_added} 只")

        # ---------- 写 CSV ----------
        out_csv = os.path.join(HERE, f"watchlist_expand_dividend_{STAMP}.csv")
        with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(IMPORT_COLS)
            w.writerows(out_rows)
        print(f"[输出] 候选 {len(out_rows)} 行（个股 {len(new_codes)} + ETF {etf_added}）-> {out_csv}")
        print("[行业分布]", sorted(ind_count.items(), key=lambda x: -x[1]))
        print("[CODES]", ",".join(r[0] for r in out_rows))
        print("---- 预览前 8 行 ----")
        for r in out_rows[:8]:
            print(r[0], r[1], "|", r[5][:120])
    finally:
        conn.close()


if __name__ == "__main__":
    main()
