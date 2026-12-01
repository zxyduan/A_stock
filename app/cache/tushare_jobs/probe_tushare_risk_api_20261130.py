#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读探测：当前 Tushare token 对风险补数接口的可用性/字段/批量方式。不打印 token。"""
import os
import time

import tushare as ts

tok_file = os.environ.get("TUSHARE_TOKEN_FILE")
with open(tok_file, "r", encoding="utf-8") as f:
    token = f.read().strip()
pro = ts.pro_api(token)


def probe(name, **kw):
    print(f"\n=== {name} {kw} ===")
    try:
        df = getattr(pro, name)(**kw)
        print("OK rows=", 0 if df is None else len(df))
        if df is not None and len(df):
            print("cols:", list(df.columns))
            r = df.head(2).to_dict("records")
            for x in r:
                print(" sample:", {k: x[k] for k in list(x)[:14]})
    except Exception as e:
        print("ERR:", str(e)[:240])
    time.sleep(0.4)


# 财务指标：先单只验证字段，再按报告期批量（积分要求不同）
probe("fina_indicator", ts_code="600519.SH", period="20260930")
probe("fina_indicator", period="20260930", limit=3)
# 业绩预告/快报
probe("forecast", period="20260930", limit=3)
probe("express", period="20260930", limit=3)
# 审计意见
probe("fina_audit", ts_code="600519.SH", period="20251231")
# 解禁 / 增减持 / 质押 / 股东户数
probe("share_float", ts_code="600519.SH")
probe("stk_holdertrade", ts_code="600519.SH")
probe("pledge_stat", ts_code="600519.SH")
probe("stk_holdernumber", ts_code="600519.SH")
# 全市场分红（P2 已验证，这里确认按报告期/日期批量能力）
probe("dividend", ts_code="600519.SH")
# ETF 规模/份额
probe("fund_share", ts_code="510880.SH")
probe("fund_basic", market="E", limit=3)
# 名称变更（ST 历史）/ 停复牌
probe("namechange", ts_code="600519.SH")
print("\nPROBE_DONE")
