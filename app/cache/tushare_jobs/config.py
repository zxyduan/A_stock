#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全局常量、口径与白名单配置。"""
import os

# A 股普通股代码前缀白名单（剔除北交所/老三板/B股/CDR）
A_SHARE_PREFIX = ("000", "001", "002", "003", "300", "301",
                  "600", "601", "603", "605", "688")
# 失效字段黑名单（已实测全空，禁止引用）。
# 注意 hold_ratio 实测有效（股东户数/筹码字段），不在此列。
DEAD_FIELDS = ("mutual_netbuy_amt", "par_dividend")

# 限频自我节流：2000 档标称 200 次/分，留 20% 余量
MAX_CALLS_PER_MIN = 160
# 免费源请求间隔（秒）
FREE_SOURCE_INTERVAL = 1.6
# 单次接口行数上限
API_ROW_LIMIT = 6000

# 目标表名
T_SPOT = "cn_stock_spot"
T_KLINE = "cn_stock_daily_kline"
T_VALUATION = "cn_stock_valuation_daily"
T_SELECTION = "cn_stock_selection"
T_FUND_FLOW = "cn_stock_fund_flow"
T_INDEX = "cn_index_daily"
T_ETF_KLINE = "cn_etf_daily_kline"
# 本地产出的原始/中间表（带 tushare 来源标记，不覆盖原表）
T_RAW_DAILY = "ts_raw_daily"
T_RAW_BASIC = "ts_raw_daily_basic"
T_RAW_MONEYFLOW = "ts_raw_moneyflow"
T_RAW_STOCK_BASIC = "ts_stock_basic"
T_RAW_ADJ = "ts_adj_factor"
T_INDUSTRY_DAILY = "ts_industry_daily"

# 作业产物根目录（done/fail 清单）
WORK_DIR = os.environ.get("TS_JOB_WORKDIR", "/data/instock/jobs/work")
