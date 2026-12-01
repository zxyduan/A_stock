#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
只读评估：全市场红利候选 × 流动性分层（不写数据库，仅落一份 CSV 名单）。

口径（默认，阈值均可在结果出来后调整）：
- 基准日：cn_stock_daily_kline 最新交易日（2026-11-27）。
- 范围：沪深 A 股（60/00/30/68 开头），剔除北交所、ETF、ST、上市未满约 1 年（近250日行数<240）。
- 红利：dv_ttm>=3% 为“高息”；或属于中证红利/上证红利最新成分（指数背书，周期回落也保留标记）。
- 流动性：近20/60 个交易日日均成交额（元，amount 原始值，qfq 不影响成交额）、近60日日均换手。
- 连续分红年数：ts_dividend 目前仅覆盖池内 121 只，无法做全市场口径，故本版不做硬门槛，
  以 dv_ttm（近12月股息率）+ 红利指数成分替代；全市场连续分红需另拉 Tushare dividend。
输出：控制台分布 + dividend_liquidity_candidates_YYYYMMDD.csv
"""
import csv
import datetime as dt

import pandas as pd

import db

D250 = "2025-11-01"          # 覆盖到基准日约 260+ 交易日
DV_HI = 3.0                  # 高息阈值 %
DV_MID = 2.0
AMT_KEY = 2.0                # 重点层近60日日均成交额（亿元）默认线
AMT_OBS = 0.8                # 观察层线

conn = db.get_conn()
try:
    d = db.query(conn, "SELECT MAX(date) FROM cn_stock_daily_kline "
                       "WHERE adjust='qfq'")[0][0]
    dstr = d.strftime("%Y%m%d")
    print("基准日:", d)

    # 精确取近20/60交易日的起始日
    dates = [r[0] for r in db.query(conn, """
        SELECT DISTINCT date FROM cn_stock_daily_kline
        WHERE adjust='qfq' AND date<=%s ORDER BY date DESC LIMIT 60""", (d,))]
    d20 = dates[19]
    d60 = dates[59] if len(dates) >= 60 else dates[-1]
    print("近20日起:", d20, " 近60日起:", d60)

    print("聚合日线（近250日）...")
    krows = db.query(conn, """
        SELECT code, MAX(name) AS name, COUNT(*) AS n250,
               AVG(CASE WHEN date>=%s THEN amount END) AS amt20,
               AVG(CASE WHEN date>=%s THEN amount END) AS amt60,
               AVG(CASE WHEN date>=%s THEN turnover END) AS turn60
        FROM cn_stock_daily_kline
        WHERE adjust='qfq' AND date>=%s AND date<=%s
        GROUP BY code""", (d20, d60, d60, D250, d))
    kdf = pd.DataFrame(krows, columns=[
        "code", "name", "n250", "amt20", "amt60", "turn60"])
    print("日线股票数:", len(kdf))

    brows = db.query(conn, """
        SELECT ts_code, dv_ttm, total_mv, turnover_rate
        FROM ts_raw_daily_basic WHERE trade_date=%s""", (d,))
    bdf = pd.DataFrame(brows, columns=[
        "ts_code", "dv_ttm", "total_mv", "turnover_rate"])
    bdf["code"] = bdf["ts_code"].str[:6]

    # 最新一期两指数成分
    idx_rows = db.query(conn, """
        SELECT DISTINCT c.con_code FROM cfg_index_constituent c
        JOIN (SELECT index_code, MAX(trade_date) md
              FROM cfg_index_constituent GROUP BY index_code) t
          ON t.index_code=c.index_code AND t.md=c.trade_date
        WHERE c.con_code NOT LIKE '%%.BJ'""")
    idx_set = {r[0][:6] for r in idx_rows}

    pool_rows = db.query(conn, """
        SELECT ts_code, strategy_tag FROM cfg_watchlist
        WHERE enabled=1""")
    pool_map = {r[0][:6]: r[1] for r in pool_rows}

    df = kdf.merge(bdf[["code", "dv_ttm", "total_mv", "turnover_rate"]],
                   on="code", how="left")
    for c in ("amt20", "amt60", "turn60", "dv_ttm", "total_mv"):
        df[c] = pd.to_numeric(df[c], errors="coerce")

    # 板块/范围过滤
    def board(c):
        if c[:2] in ("60", "68"):
            return "SH"
        if c[:2] in ("00", "30"):
            return "SZ"
        return "OTHER"
    df["mkt"] = df["code"].map(board)
    df = df[df["mkt"].isin(["SH", "SZ"])]
    df = df[~df["name"].fillna("").str.contains("ST")]
    df = df[df["n250"] >= 240].copy()

    df["amt20_yi"] = df["amt20"] / 1e8
    df["amt60_yi"] = df["amt60"] / 1e8
    df["mv_yi"] = df["total_mv"] / 1e4
    df["in_idx"] = df["code"].isin(idx_set)
    df["in_pool"] = df["code"].isin(pool_map)
    df["pool_tag"] = df["code"].map(pool_map)

    def is_div(r):
        return (pd.notna(r["dv_ttm"]) and r["dv_ttm"] >= DV_HI) or r["in_idx"]
    df["div_core"] = df.apply(is_div, axis=1)

    print("\n========== 全市场（剔北交所/ST/新股） ==========")
    print("可评估股票:", len(df))

    print("\n== dv_ttm 分布（全市场，有效息率） ==")
    dv = df["dv_ttm"]
    for th in (0, 2, 3, 4, 5):
        print(f"  dv>={th}%: {(dv >= th).sum()}")
    print("  dv 缺失:", dv.isna().sum())

    core = df[df["div_core"]].copy()
    print(f"\n== 红利核心（dv>={DV_HI}% 或 中证/上证红利成分）: {len(core)} ==")
    print("  其中指数成分:", int(core["in_idx"].sum()),
          " 非指数仅靠高息:", int((~core["in_idx"]).sum()))

    print("\n== 红利核心内 近60日日均成交额(亿) 分位 ==")
    a = core["amt60_yi"].dropna().sort_values()
    for q in (0.1, 0.25, 0.5, 0.7, 0.8, 0.9):
        print(f"  P{int(q*100):>2}: {a.quantile(q):.2f}")

    print("\n== 红利核心 × 流动性 交叉（近60日日均成交额） ==")
    for lo, hi, lab in [(0, AMT_OBS, f"<{AMT_OBS}亿"),
                        (AMT_OBS, AMT_KEY, f"{AMT_OBS}-{AMT_KEY}亿"),
                        (AMT_KEY, 1e9, f">={AMT_KEY}亿")]:
        sub = core[(core["amt60_yi"] >= lo) & (core["amt60_yi"] < hi)]
        print(f"  {lab:>10}: {len(sub):4d}  "
              f"(其中已在池 {int(sub['in_pool'].sum())}, "
              f"指数 {int(sub['in_idx'].sum())})")

    key = core[core["amt60_yi"] >= AMT_KEY].copy()
    print(f"\n== 建议重点层（红利核心 + 60日均额>={AMT_KEY}亿）: {len(key)} ==")
    print("  已在启用池:", int(key["in_pool"].sum()),
          " 新增候选:", int((~key["in_pool"]).sum()))

    obs = core[(core["amt60_yi"] >= AMT_OBS) &
               (core["amt60_yi"] < AMT_KEY)]
    print(f"== 观察层（{AMT_OBS}-{AMT_KEY}亿）: {len(obs)}，"
          f"其中新增 {int((~obs['in_pool']).sum())} ==")
    low = core[core["amt60_yi"] < AMT_OBS]
    print(f"== 低流动（<{AMT_OBS}亿）: {len(low)} ==")

    print("\n== 现有池 114 只个股的流动性分布 ==")
    poold = df[df["in_pool"]]
    for lo, hi, lab in [(0, AMT_OBS, f"<{AMT_OBS}"),
                        (AMT_OBS, AMT_KEY, f"{AMT_OBS}-{AMT_KEY}"),
                        (AMT_KEY, 5, f"{AMT_KEY}-5"),
                        (5, 1e9, ">=5")]:
        n = ((poold["amt60_yi"] >= lo) & (poold["amt60_yi"] < hi)).sum()
        print(f"  {lab:>8}亿: {n}")

    print(f"\n== 新增重点候选 Top40（按60日均额，不在现池） ==")
    top = (key[~key["in_pool"]]
           .sort_values("amt60_yi", ascending=False).head(40))
    for _, r in top.iterrows():
        print(f"  {r['code']} {str(r['name'])[:8]:<8} "
              f"dv={r['dv_ttm'] if pd.notna(r['dv_ttm']) else float('nan'):5.2f}% "
              f"市值={r['mv_yi']:7.0f}亿 "
              f"额20={r['amt20_yi']:6.2f} 额60={r['amt60_yi']:6.2f}亿 "
              f"换手60={r['turn60'] if pd.notna(r['turn60']) else float('nan'):5.2f}% "
              f"指数={'Y' if r['in_idx'] else '-'}")

    # 全量红利核心落 CSV
    out = core.copy()
    out["ts_code"] = out.apply(
        lambda r: r["code"] + (".SH" if r["mkt"] == "SH" else ".SZ"), axis=1)
    out = out.sort_values(["div_core", "amt60_yi"], ascending=[False, False])
    cols = ["ts_code", "code", "name", "dv_ttm", "mv_yi",
            "amt20_yi", "amt60_yi", "turn60", "n250",
            "in_idx", "in_pool", "pool_tag"]
    fn = f"dividend_liquidity_candidates_{dstr}.csv"
    out[cols].to_csv(fn, index=False, encoding="utf-8-sig",
                     quoting=csv.QUOTE_MINIMAL)
    print("\nCSV 已写:", fn, "行数:", len(out))
finally:
    conn.close()
print("SCREEN_DONE")
