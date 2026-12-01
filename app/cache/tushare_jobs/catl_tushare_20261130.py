#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读：宁德时代 300750.SZ Tushare 财务/事件补数。不打印 token，不写库。"""
import os
import time
import datetime as dt

import tushare as ts

with open(os.environ["TUSHARE_TOKEN_FILE"], "r", encoding="utf-8") as f:
    pro = ts.pro_api(f.read().strip())

TS = "300750.SZ"
TODAY = dt.date(2026, 11, 30)


def show(title, df, cols=None, n=8, sort_col=None, asc=False):
    print("\n" + "=" * 8 + f" {title} " + "=" * 8)
    if df is None:
        print("None")
        return
    print("rows=", len(df), " all_cols=", list(df.columns)[:50])
    if not len(df):
        return
    if sort_col and sort_col in df.columns:
        df = df.sort_values(sort_col, ascending=asc)
    use = [c for c in (cols or []) if c in df.columns]
    if not use:
        use = list(df.columns)[:18]
    with __import__("pandas").option_context("display.width", 240,
                                             "display.max_columns", 60,
                                             "display.width", 240):
        print(df[use].head(n).to_string(index=False))
    time.sleep(0.35)


def safe(name, **kw):
    try:
        return getattr(pro, name)(**kw)
    except Exception as e:
        print(f"\n[{name} ERR] {str(e)[:260]}")
        time.sleep(0.35)
        return None


# 1. 财务指标（最近 8 期）
fi = safe("fina_indicator", ts_code=TS)
show("fina_indicator 财务指标", fi, n=8, sort_col="end_date", asc=False,
     cols=["end_date", "ann_date", "roe", "roe_waa", "roa", "debt_to_assets",
           "netprofit_yoy", "dt_netprofit_yoy", "or_yoy", "q_sales_yoy",
           "q_profit_yoy", "grossprofit_margin", "netprofit_margin", "ocf",
           "ocf_yoy", "eps", "dt_eps", "bps", "cfps", "current_ratio"])

# 2. 三表关键科目（最近 4 期；权限不足会打印 ERR）
inc = safe("income", ts_code=TS)
show("income 利润表", inc, n=4, sort_col="end_date", asc=False,
     cols=["end_date", "ann_date", "revenue", "total_revenue", "operate_profit",
           "n_income", "n_income_attr_p", "rd_exp", "sell_exp", "fin_exp"])
cf = safe("cashflow", ts_code=TS)
show("cashflow 现金流量表", cf, n=4, sort_col="end_date", asc=False,
     cols=["end_date", "ann_date", "n_cashflow_act", "n_cash_flows_fnc_act",
           "c_pay_acq_const_fiolta", "free_cashflow"])
bs = safe("balancesheet", ts_code=TS)
show("balancesheet 资产负债表", bs, n=4, sort_col="end_date", asc=False,
     cols=["end_date", "ann_date", "money_cap", "accounts_rece", "inventory",
           "total_cur_assets", "total_assets", "st_borr", "lt_borr",
           "bonds_payable", "total_liab", "total_hldr_eqy_exc_min_int",
           "goodwill"])

# 3. 业绩预告 / 快报 / 审计
show("forecast 业绩预告", safe("forecast", ts_code=TS), n=6,
     sort_col="ann_date", asc=False,
     cols=["ann_date", "end_date", "type", "p_change_min", "p_change_max",
           "net_profit_min", "net_profit_max", "summary"])
show("express 业绩快报", safe("express", ts_code=TS), n=6,
     sort_col="ann_date", asc=False,
     cols=["ann_date", "end_date", "revenue", "n_income", "yoy_net_profit",
           "yoy_sales", "diluted_roe", "bps"])
show("fina_audit 审计意见", safe("fina_audit", ts_code=TS), n=5,
     sort_col="ann_date", asc=False,
     cols=["ann_date", "end_date", "audit_result", "audit_fees", "audit_agency"])

# 4. 解禁（未来 + 最近）
sf = safe("share_float", ts_code=TS)
if sf is not None and len(sf):
    sf["float_date"] = sf["float_date"].astype(str)
    fut = sf[sf["float_date"] >= TODAY.strftime("%Y%m%d")].sort_values("float_date")
    print("\n== 未来解禁 ==", len(fut))
    cols = [c for c in ["float_date", "float_share", "float_ratio",
                        "float_amount", "share_type", "holder_name"] if c in sf.columns]
    print(fut[cols].head(15).to_string(index=False) if len(fut) else "  无未来解禁")
    print("== 最近已解禁 ==")
    print(sf.sort_values("float_date", ascending=False)[cols].head(5).to_string(index=False))

# 5. 重要股东增减持（近一年）
ht = safe("stk_holdertrade", ts_code=TS)
if ht is not None and len(ht):
    ht["ann_date"] = ht["ann_date"].astype(str)
    since = (TODAY - dt.timedelta(days=365)).strftime("%Y%m%d")
    h1 = ht[ht["ann_date"] >= since].sort_values("ann_date", ascending=False)
    print("\n== 近一年增减持 ==", len(h1))
    cols = [c for c in ["ann_date", "holder_name", "holder_type", "in_de",
                        "change_vol", "change_ratio", "after_share",
                        "after_ratio", "avg_price"] if c in ht.columns]
    print(h1[cols].head(20).to_string(index=False) if len(h1) else "  无")

# 6. 质押
ps = safe("pledge_stat", ts_code=TS)
show("pledge_stat 质押", ps, n=5, sort_col="end_date", asc=False,
     cols=["end_date", "pledge_count", "unrest_pledge", "rest_pledge",
           "total_share", "pledge_ratio"])

# 7. 股东户数
hn = safe("stk_holdernumber", ts_code=TS)
show("stk_holdernumber 股东户数", hn, n=8, sort_col="end_date", asc=False,
     cols=["ann_date", "end_date", "holder_num"])

# 8. 分红送转
dv = safe("dividend", ts_code=TS)
show("dividend 分红", dv, n=15, sort_col="end_date", asc=False,
     cols=["end_date", "ann_date", "div_proc", "cash_div", "cash_div_tax",
           "stk_div", "record_date", "ex_date", "pay_date"])

# 9. 回购（若有权限）
rp = safe("repurchase", ts_code=TS)
show("repurchase 回购", rp, n=6, sort_col="ann_date", asc=False,
     cols=["ann_date", "end_date", "proc", "amount", "high_limit",
           "low_limit", "vol"])

print("\nCATL_TUSHARE_DONE")
