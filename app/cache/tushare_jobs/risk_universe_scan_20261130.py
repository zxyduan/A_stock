#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
只读：全市场风险规则影子扫描 P2e 第1期（v2 修复）。
不建表、不写库，仅落 CSV。阈值初版、无公告日 PIT，结果为“待核候选”，
不构成造假定性；周期行业业绩波动需二次核验。
"""
import numpy as np
import pandas as pd

import db

conn = db.get_conn()
try:
    d = db.query(conn, "SELECT MAX(date) FROM cn_stock_daily_kline "
                       "WHERE adjust='qfq'")[0][0]
    dates = [r[0] for r in db.query(conn, """
        SELECT DISTINCT date FROM cn_stock_daily_kline
        WHERE adjust='qfq' AND date<=%s ORDER BY date DESC LIMIT 120""", (d,))]
    d120, d60 = dates[-1], dates[59]
    print("基准日", d, " 120日起", d120)

    basic = pd.DataFrame(db.query(conn, """
        SELECT ts_code,symbol,name,industry,market,list_status,
               list_date,delist_date FROM ts_stock_basic"""),
        columns=["ts_code", "symbol", "bname", "industry", "market",
                 "list_status", "list_date", "delist_date"])
    basic["symbol"] = basic["symbol"].astype(str).str.zfill(6)

    spot = pd.DataFrame(db.query(conn, """
        SELECT code,name,date,bvps,roe_weight,sale_gpr,debt_asset_ratio,
               total_operate_income,toi_yoy_ratio,parent_netprofit,
               netprofit_yoy_ratio,report_date
        FROM cn_stock_spot WHERE date=(SELECT MAX(date) FROM cn_stock_spot)"""),
        columns=["symbol", "sname", "spot_date", "bvps", "roe", "gross_margin",
                 "debt", "revenue", "rev_yoy", "netprofit", "np_yoy",
                 "report_date"])
    spot["symbol"] = spot["symbol"].astype(str).str.zfill(6)

    # 财务列可用性诊断
    print("\n== spot 财务列非空诊断（最新日 %s，%d 行） =="
          % (spot["spot_date"].iloc[0] if len(spot) else None, len(spot)))
    for c in ("bvps", "roe", "debt", "rev_yoy", "netprofit", "np_yoy", "report_date"):
        print(f"  {c:<12} 非空 {spot[c].notna().sum():>5}")
    fin_ok = spot["np_yoy"].notna().sum() > 100

    dv = pd.DataFrame(db.query(conn, """
        SELECT ts_code,dv_ttm FROM ts_raw_daily_basic WHERE trade_date=%s""", (d,)),
        columns=["ts_code", "dv_ttm"])
    idx = {r[0][:6] for r in db.query(conn, """
        SELECT DISTINCT c.con_code FROM cfg_index_constituent c
        JOIN (SELECT index_code,MAX(trade_date) md FROM cfg_index_constituent
              GROUP BY index_code) t ON t.index_code=c.index_code
              AND t.md=c.trade_date WHERE c.con_code NOT LIKE '%%.BJ'""")}
    pool = dict(db.query(conn,
        "SELECT ts_code,strategy_tag FROM cfg_watchlist WHERE enabled=1"))

    print("聚合近120日行情 ...")
    k = pd.DataFrame(db.query(conn, """
        SELECT code,date,high,close,p_change,amount FROM cn_stock_daily_kline
        WHERE adjust='qfq' AND date>=%s AND date<=%s""", (d120, d)),
        columns=["symbol", "date", "high", "close", "pct", "amount"])
    k["symbol"] = k["symbol"].astype(str).str.zfill(6)
    for c in ("high", "close", "pct", "amount"):
        k[c] = pd.to_numeric(k[c], errors="coerce")
    k = k.sort_values(["symbol", "date"])

    def agg(g):
        code = g.name
        c = g["close"].to_numpy(float)
        h = g["high"].to_numpy(float)
        p = g["pct"].to_numpy(float)
        a = g["amount"].to_numpy(float)
        mdd = c[-1] / np.nanmax(h) - 1.0 if len(c) else np.nan
        ret20 = c[-1] / c[-21] - 1.0 if len(c) >= 21 else np.nan
        p60 = p[-60:]
        vol = np.nanstd(p60, ddof=1) / 100 * np.sqrt(244) if len(p60) >= 20 else np.nan
        if code[:2] in ("30", "68"):
            lim = -19.5
        elif code[0] in ("8", "4") or code.startswith("920"):
            lim = -29.5
        else:
            lim = -9.7
        return pd.Series({"n": len(c), "mdd120": mdd * 100, "ret20": ret20 * 100,
                          "vol60": vol * 100, "limit_downs": int(np.nansum(p <= lim)),
                          "amt60_yi": np.nanmean(a[-60:]) / 1e8})

    q = k.groupby("symbol", sort=False).apply(agg).reset_index()

    df = (basic.merge(spot, on="symbol", how="left")
               .merge(q, on="symbol", how="left")
               .merge(dv, on="ts_code", how="left"))
    df["name"] = df["sname"].fillna(df["bname"])

    if fin_ok:
        for col in ("np_yoy", "rev_yoy"):
            x = df[col].dropna().abs()
            if len(x) and x.quantile(0.90) < 5:
                df[col] = df[col] * 100
        x = df["debt"].dropna()
        if len(x) and x.quantile(0.90) < 1.5:
            df["debt"] = df["debt"] * 100

    fin_ind = df["industry"].fillna("").str.contains("银行|保险|证券|金融|信托|期货")
    list_d = pd.to_datetime(df["list_date"])

    df["f_st"] = df["name"].fillna("").str.contains("ST|退")
    df["f_delist"] = (df["list_status"] != "L") | df["delist_date"].notna()
    df["f_neg_eq"] = fin_ok & (pd.to_numeric(df["bvps"], errors="coerce") < 0)
    df["f_loss"] = fin_ok & (pd.to_numeric(df["netprofit"], errors="coerce") < 0)
    df["f_np_drop"] = fin_ok & (df["np_yoy"] <= -50)
    df["f_rev_drop"] = fin_ok & (df["rev_yoy"] <= -30)
    df["f_high_debt"] = fin_ok & (~fin_ind) & (df["debt"] >= 70)
    df["f_crash120"] = df["mdd120"] <= -40
    df["f_crash20"] = df["ret20"] <= -25
    df["f_ld"] = df["limit_downs"] >= 2
    vol_cut = df["vol60"].quantile(0.95)
    df["f_highvol"] = df["vol60"] >= vol_cut
    df["f_lowliq"] = df["amt60_yi"] < 0.8
    df["f_subnew"] = list_d >= (pd.Timestamp(d) - pd.Timedelta(days=365))

    def level(r):
        if r["f_st"] or r["f_delist"] or r["f_neg_eq"]:
            return "P0"
        fin_shock = r["f_loss"] or r["f_np_drop"] or r["f_rev_drop"]
        crash = r["f_crash120"] or r["f_crash20"]
        if fin_shock or (crash and (r["f_loss"] or r["f_np_drop"])):
            return "P1_CAND"
        if (crash or r["f_ld"] or r["f_highvol"] or r["f_high_debt"]
                or r["f_lowliq"] or r["f_subnew"]):
            return "P2"
        return ""
    df["level"] = df.apply(level, axis=1)

    label_map = [
        ("f_st", "ST/退市警示"), ("f_delist", "已退市/暂停"),
        ("f_neg_eq", "每股净资产为负"), ("f_loss", "亏损"),
        ("f_np_drop", "净利同比≤-50%"), ("f_rev_drop", "营收同比≤-30%"),
        ("f_high_debt", "非金融高负债≥70%"), ("f_crash120", "120日高点回撤≥40%"),
        ("f_crash20", "20日跌≥25%"), ("f_ld", "近120日≥2次跌停"),
        ("f_highvol", "高波动前5%"), ("f_lowliq", "60日均额<0.8亿"),
        ("f_subnew", "上市未满1年")]

    def flags(r):
        return ";".join(lab for col, lab in label_map if bool(r[col]))
    df["flags"] = df.apply(flags, axis=1)

    df["in_pool"] = df["ts_code"].isin(pool)
    df["pool_tag"] = df["ts_code"].map(pool)
    df["in_idx"] = df["symbol"].isin(idx)
    df["div_core"] = (pd.to_numeric(df["dv_ttm"], errors="coerce") >= 3) | df["in_idx"]

    print("\n== 全市场 ==", len(df),
          " L:", int((df["list_status"] == "L").sum()),
          " 波动率P95=%.1f%%" % vol_cut)
    print("== 规则命中 ==")
    for col, lab in label_map:
        print(f"  {lab:<20}: {int(df[col].sum())}")
    print("\n== 分级去重 ==")
    print(df["level"].replace("", "(无)").value_counts().to_string())
    print("至少1条:", int((df["flags"] != "").sum()))
    print("红利核心命中:", int((df["div_core"] & (df["flags"] != "")).sum()),
          "/", int(df["div_core"].sum()))

    pdf = df[df["in_pool"]]
    print("\n== 当前启用池 122：P0/P1 命中 ==")
    hi = pdf[pdf["level"].isin(["P0", "P1_CAND"])].sort_values("amt60_yi", ascending=False)
    print("数量:", len(hi))
    for _, r in hi.iterrows():
        print(f"  [{r['level']}] {r['ts_code']} {str(r['name'])[:8]:<8} "
              f"dv={r['dv_ttm'] if pd.notna(r['dv_ttm']) else float('nan'):5.2f} "
              f"np={r['np_yoy'] if pd.notna(r['np_yoy']) else float('nan'):7.1f} "
              f"mdd={r['mdd120']:6.1f} | {r['flags']}")
    p2 = pdf[(pdf["level"] == "P2")]
    print("池内 P2 标签数量:", len(p2), "（前15，按成交额）")
    for _, r in p2.sort_values("amt60_yi", ascending=False).head(15).iterrows():
        print(f"    {r['ts_code']} {str(r['name'])[:8]:<8} "
              f"额60={r['amt60_yi']:6.2f} mdd={r['mdd120']:6.1f} | {r['flags']}")

    cols = ["ts_code", "symbol", "name", "industry", "list_status", "list_date",
            "level", "flags", "in_pool", "pool_tag", "in_idx", "div_core", "dv_ttm",
            "mdd120", "ret20", "vol60", "limit_downs", "amt60_yi",
            "np_yoy", "rev_yoy", "netprofit", "debt", "roe", "bvps", "report_date"]
    fn = f"risk_universe_shadow_{d.strftime('%Y%m%d')}.csv"
    out = df[df["flags"] != ""].sort_values(
        ["level", "in_pool", "amt60_yi"], ascending=[True, False, False])
    out[cols].to_csv(fn, index=False, encoding="utf-8-sig")
    print("\nCSV:", fn, "行数:", len(out))
    if not fin_ok:
        print("注意：cn_stock_spot 财务同比/负债列基本为空，业绩/负债类规则本版未生效，"
              "需 Tushare fina_indicator/forecast 补数。")
finally:
    conn.close()
print("RISK_SCAN_DONE")
