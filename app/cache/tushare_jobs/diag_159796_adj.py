#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读诊断：159796 原始 fund_daily / fund_adj 与现役常量，定位 qfq 口径差异。"""
import pull_etf_tushare as M
from tushare_config import get_pro

pro = get_pro()
ts = M.to_ts_code("159796")

d = pro.fund_daily(ts_code=ts, start_date="20261120", end_date="20261201")
print("== DAILY RAW ==")
print(d[["trade_date", "open", "high", "low", "close", "vol", "amount"]].to_string(index=False))

a = pro.fund_adj(ts_code=ts, start_date="20261001", end_date="20261201")
print("== ADJ ==")
print(a.to_string(index=False))

print("COLUMNS =", M.COLUMNS)
print("UPDATE_COLUMNS =", M.UPDATE_COLUMNS)
print("ADJUST =", M.ADJUST)
