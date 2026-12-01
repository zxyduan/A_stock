#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 2 信号引擎的集中配置（阈值 / 维度权重 / 窗口 / 样本切分）。

设计原则：
- 所有数值参数只在此处定义，引擎代码不出现魔法数字；改参数即改版本号。
- 本文件为【工程默认值】，仅允许在样本内（2010–2020）于阶段 4 校准；
  样本外（2021–2026）冻结后不得再改。
- 口径与 04_阶段2信号引擎方案.md 一一对应。
"""

# 配置版本（随任何参数调整递增，写入日志便于追溯）
VERSION = "v1.0-default"

# ----------------------------------------------------------------------------
# 一、窗口长度与最小样本（04 第 5.0 节）
# ----------------------------------------------------------------------------
WINDOW = {
    "ma_long": 250,      # 长期均线 MA250
    "ma_mid": 60,        # 中期均线 MA60
    "ma_short": 20,      # 短期均线 MA20
    "vol_ma": 20,        # 成交量均线
    "rsi": 6,            # RSI6
    "boll": 20,          # BOLL 中轨窗口
    "boll_k": 2.0,       # BOLL 标准差倍数
    "macd_fast": 12,     # MACD 快 EMA
    "macd_slow": 26,     # MACD 慢 EMA
    "macd_signal": 9,    # MACD 信号线
    "ret_short": 5,      # 5 日累计收益
    "ret_mid": 20,       # 20 日累计收益
    "mf_window": 5,      # 资金流累计窗口
    "lookback_new_low": 3,   # 近 N 日是否创新低
    "sentiment_peak": 5,     # 情绪峰值回看窗口
    "quantile_rolling": 250, # 情绪分位的近一年滚动窗口
}

# 扩展分位：最小有效样本；60–250 之间有效但置信度受限
MIN_QUANTILE_SAMPLES = 60
FULL_CONFIDENCE_SAMPLES = 250

# 通用分位阈值（bottom/top 边界）
Q_BOTTOM = 0.30
Q_TOP = 0.70

# ----------------------------------------------------------------------------
# 二、标签与覆盖率惩罚（04 第六节）
# ----------------------------------------------------------------------------
COVERAGE_MIN = 0.50     # 低于此值：证据不足
COVERAGE_FULL = 0.70    # 达到此值才允许"关注"
SCORE_WATCH = 70.0      # ≥70 关注；50–70 观察；<50 回避

LABEL_INSUFFICIENT = "证据不足"
LABEL_WATCH = "关注"
LABEL_OBSERVE = "观察"
LABEL_AVOID = "回避"

# ----------------------------------------------------------------------------
# 三、样本切分（防数据窥探，04 第十节，写死）
# ----------------------------------------------------------------------------
TRAIN_END = "2020-12-31"   # 样本内：2010-01-04 ~ 2020-12-31
OOS_START = "2021-01-01"   # 样本外：2021-01-01 ~ 至今，调参禁止进入此段

# ----------------------------------------------------------------------------
# 四、核心池与等权指数（04 第三、5.2 节）
# ----------------------------------------------------------------------------
CORE_MARKET_CAP_WAN = 2_000_000   # 200 亿元 = 2000000 万元（raw_daily_basic 单位万元）
CORE_LISTING_YEARS = 1            # 上市满 1 年
NEW_LISTING_DAYS = 5              # 新股前 5 个交易日无涨跌幅限制，等权聚合时剔除
EW_BASE_DATE = "2010-01-04"       # 等权指数起点
EW_BASE_POINT = 1000.0            # 基点
WINSOR_LOWER = 0.01               # 等权输入缩尾 1%
WINSOR_UPPER = 0.99               # 缩尾 99%

# ----------------------------------------------------------------------------
# 五、大盘层条件参数（M1–M6）；每个条件含 bottom/top 两组参数
# ----------------------------------------------------------------------------
MARKET_RULES = {
    "M1": {  # close 扩展分位
        "field": "close", "bottom": ("<=", Q_BOTTOM), "top": (">=", Q_TOP)},
    "M2": {  # pe_ttm 扩展分位
        "field": "pe_ttm", "bottom": ("<=", Q_BOTTOM), "top": (">=", Q_TOP)},
    "M3": {  # close/MA250 − 1 偏离
        "bottom": ("<=", -0.10), "top": (">=", 0.20)},
    "M4": {
        "bottom": {"ret5_max": -0.05, "no_new_low_days": WINDOW["lookback_new_low"]},
        "top": {"vol_ratio_min": 1.5, "pct_max": 0.003}},
    "M5": {
        "bottom": {"vol_ratio_max": 0.75},   # vol ≤ MA20量×0.75（缩量）
        "top": {"close_below_ma": "ma_mid"}},  # close < MA60
    "M6": {
        "bottom": {"down_peak_drop": 0.50},   # 跌停数较5日峰值回落≥50%
        "top": {"up_quantile_min": 0.80}},    # 涨停数≥近一年80%分位
}

# 大盘维度分组：维度 -> (条件列表, 维度权重)
MARKET_DIMENSIONS = {
    "趋势位置": (["M1", "M3", "M4"], 0.35),
    "估值": (["M2"], 0.25),
    "量能": (["M5"], 0.15),
    "情绪": (["M6"], 0.25),
}

# ----------------------------------------------------------------------------
# 六、行业层条件参数（I1–I5）
# ----------------------------------------------------------------------------
INDUSTRY_RULES = {
    "I1": {  # 行业 Pct_5 − 大盘 Pct_5
        "bottom": (">=", 0.0), "top": ("<=", 0.0)},
    "I2": {  # 等权指数扩展分位
        "bottom": ("<=", Q_BOTTOM), "top": (">=", Q_TOP)},
    "I3": {
        "bottom": {"turn_positive": True, "gt_5d_mean": True},
        "top": {"cum5_negative": True}},
    "I4": {  # median_pe_ttm 扩展分位
        "bottom": ("<=", Q_BOTTOM), "top": (">=", Q_TOP)},
    "I5": {  # 行业内当日上涨占比
        "bottom": (">", 0.50), "top": ("<", 0.40)},
}

INDUSTRY_DIMENSIONS = {
    "相对强弱": (["I1"], 0.20),
    "位置": (["I2"], 0.25),
    "资金": (["I3"], 0.25),
    "估值": (["I4"], 0.15),
    "宽度": (["I5"], 0.15),
}

# ----------------------------------------------------------------------------
# 七、个股层条件参数（S1–S7）
# ----------------------------------------------------------------------------
STOCK_RULES = {
    "S1": {
        "bottom": {"ret20_vs_ind_max": -0.10},
        "top": {"ret5_vs_ind_max": -0.05}},
    "S2": {  # 估值分位；亏损用 pb
        "bottom": {"quantile_max": 0.40, "vs_industry": "le"},
        "top": {"quantile_min": 0.70, "industry_mult": 2.0}},
    "S3": {
        "bottom": {"ma250_dev_max": 0.05, "cross_above_ma": "ma_short"},
        "top": {"break_below_ma": "ma_mid"}},
    "S4": {
        "bottom": {"net_positive": True, "cum5_turn": True},
        "top": {"cum5_negative": True}},
    "S5": {
        "bottom": {"vol_ratio_max": 0.70, "close_up": True},
        "top": {"high_volume_stall": True}},
    "S6": {
        "bottom": {"rsi_oversold": 30, "macd_contract": True, "above_boll_lower": True},
        "top": {"rsi_overbought": 70, "death_cross": True, "break_boll_mid": True}},
    "S7": {  # 排除/红旗项，不参与评分
        "exclude": ["st", "new_listing", "limit_down", "suspended"],
        "red_flags": ["lockup", "reduction", "goodwill_pledge"]},
}

STOCK_DIMENSIONS = {
    "相对强弱": (["S1"], 0.20),
    "估值": (["S2"], 0.20),
    "趋势": (["S3"], 0.20),
    "资金": (["S4"], 0.15),
    "量能": (["S5"], 0.10),
    "技术": (["S6"], 0.15),
    # S7 不参与维度权重
}

# 条件在维度内的默认权重（同维度多条件时等权；阶段 4 可细化）
def condition_weights(condition_ids):
    k = len(condition_ids)
    return {c: 1.0 / k for c in condition_ids}
