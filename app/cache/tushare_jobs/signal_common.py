#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 2 信号引擎的无未来函数流式特征库（纯标准库）。

统一约定：
- 每个状态类提供 update(value)，按时间顺序逐日调用；只使用截至当日的数据。
- update(None) 表示当日该字段缺失：不改变内部状态、返回 None，不消耗窗口。
- 窗口未填满 / 样本不足时返回 None，由引擎记为"无效条件"，不做乐观替代。
- 扩展分位口径：分位 = 严格小于当前值的历史样本数 / 历史样本总数（含当前前），
  取值 [0,1]；创新高=1、创新低=0。
"""
from bisect import bisect_left, insort
from collections import deque


# ----------------------------------------------------------------------------
# 扩展分位（expanding quantile）
# ----------------------------------------------------------------------------
class ExpandingQuantile:
    def __init__(self, min_samples=60):
        self.min_samples = min_samples
        self._sorted = []
        self._n = 0

    def update(self, value):
        if value is None:
            return None
        left = bisect_left(self._sorted, value)   # 历史中严格小于 value 的个数
        m = self._n                               # 历史样本数（不含当前）
        insort(self._sorted, value)
        self._n += 1
        if self._n < self.min_samples:
            return None
        return left / m if m > 0 else 0.0

    @property
    def count(self):
        return self._n


class RollingQuantile:
    """定长滚动窗口分位（窗口填满才有效）。

    口径与 ExpandingQuantile 对齐：分位 = 窗口内之前样本中严格小于当前值的个数
    / 之前样本数；deque 按原始顺序维护以做窗口淘汰，每次排序计算（窗口小、调用少）。
    """
    def __init__(self, window):
        self.window = window
        self._q = deque()

    def update(self, value):
        if value is None:
            return None
        prev = sorted(self._q)
        left = bisect_left(prev, value)
        m = len(self._q)
        self._q.append(value)
        if len(self._q) > self.window:
            self._q.popleft()
        if m + 1 < self.window:
            return None
        return left / m if m > 0 else 0.0


# ----------------------------------------------------------------------------
# 滚动均值 / 滚动求和 / 滚动标准差
# ----------------------------------------------------------------------------
class RollingMean:
    def __init__(self, window):
        self.window = window
        self._q = deque()
        self._sum = 0.0

    def update(self, value):
        if value is None:
            return None
        self._q.append(value)
        self._sum += value
        if len(self._q) > self.window:
            self._sum -= self._q.popleft()
        if len(self._q) < self.window:
            return None
        return self._sum / self.window


class RollingSum:
    def __init__(self, window):
        self.window = window
        self._q = deque()
        self._sum = 0.0

    def update(self, value):
        if value is None:
            return None
        self._q.append(value)
        self._sum += value
        if len(self._q) > self.window:
            self._sum -= self._q.popleft()
        return self._sum


class RollingStd:
    """总体标准差（ddof=0），窗口填满才有效。"""
    def __init__(self, window):
        self.window = window
        self._q = deque()

    def update(self, value):
        if value is None:
            return None
        self._q.append(value)
        if len(self._q) > self.window:
            self._q.popleft()
        if len(self._q) < self.window:
            return None
        mean = sum(self._q) / self.window
        var = sum((x - mean) ** 2 for x in self._q) / self.window
        return var ** 0.5


# ----------------------------------------------------------------------------
# 滚动累计收益（Pct_n = close_t / close_{t-n} − 1）
# ----------------------------------------------------------------------------
class RollingReturn:
    def __init__(self, period):
        self.period = period
        self._q = deque()

    def update(self, close):
        if close is None:
            return None
        self._q.append(close)
        if len(self._q) > self.period + 1:
            self._q.popleft()
        if len(self._q) < self.period + 1:
            return None
        base = self._q[0]
        return close / base - 1.0 if base else None


# ----------------------------------------------------------------------------
# 指数移动平均 EMA
# ----------------------------------------------------------------------------
class EMA:
    def __init__(self, period):
        self.period = period
        self.k = 2.0 / (period + 1.0)
        self._ema = None

    def update(self, value):
        if value is None:
            return None
        if self._ema is None:
            self._ema = value
        else:
            self._ema = value * self.k + self._ema * (1.0 - self.k)
        return self._ema


# ----------------------------------------------------------------------------
# Wilder RSI
# ----------------------------------------------------------------------------
class RSI:
    def __init__(self, period=6):
        self.period = period
        self._prev_close = None
        self._avg_gain = None
        self._avg_loss = None
        self._seed = []

    def update(self, close):
        if close is None:
            return None
        if self._prev_close is None:
            self._prev_close = close
            return None
        delta = close - self._prev_close
        self._prev_close = close
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)

        if self._avg_gain is None:
            self._seed.append((gain, loss))
            if len(self._seed) < self.period:
                return None
            self._avg_gain = sum(g for g, _ in self._seed) / self.period
            self._avg_loss = sum(l for _, l in self._seed) / self.period
        else:
            self._avg_gain = (self._avg_gain * (self.period - 1) + gain) / self.period
            self._avg_loss = (self._avg_loss * (self.period - 1) + loss) / self.period

        if self._avg_loss == 0:
            return 100.0
        rs = self._avg_gain / self._avg_loss
        return 100.0 - 100.0 / (1.0 + rs)


# ----------------------------------------------------------------------------
# MACD（DIF / DEA / 柱；柱采用国内口径 ×2）
# ----------------------------------------------------------------------------
class MACD:
    def __init__(self, fast=12, slow=26, signal=9):
        self._ema_fast = EMA(fast)
        self._ema_slow = EMA(slow)
        self._dea = EMA(signal)
        self._slow_period = slow
        self._n = 0

    def update(self, close):
        if close is None:
            return None
        self._n += 1
        ef = self._ema_fast.update(close)
        es = self._ema_slow.update(close)
        dif = ef - es
        dea = self._dea.update(dif)
        if self._n < self._slow_period:
            return None
        hist = (dif - dea) * 2.0
        return dif, dea, hist


# ----------------------------------------------------------------------------
# BOLL（中轨 / 上轨 / 下轨）
# ----------------------------------------------------------------------------
class Bollinger:
    def __init__(self, window=20, k=2.0):
        self.window = window
        self.k = k
        self._q = deque()

    def update(self, close):
        if close is None:
            return None
        self._q.append(close)
        if len(self._q) > self.window:
            self._q.popleft()
        if len(self._q) < self.window:
            return None
        mid = sum(self._q) / self.window
        var = sum((x - mid) ** 2 for x in self._q) / self.window
        std = var ** 0.5
        return mid, mid + self.k * std, mid - self.k * std


# ----------------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------------
def compare(value, op, threshold):
    """按 (op, threshold) 元组判定，value 缺失一律不命中。"""
    if value is None:
        return False
    if op == "<=":
        return value <= threshold
    if op == ">=":
        return value >= threshold
    if op == "<":
        return value < threshold
    if op == ">":
        return value > threshold
    if op == "==":
        return value == threshold
    raise ValueError(f"未知比较符: {op}")


def quantile_sorted(sorted_vals, q):
    """排序数组上的线性插值分位数。"""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def winsorize(values, lower=0.01, upper=0.99):
    """对含 None 的序列按分位缩尾，返回等长列表（None 保留）。"""
    valid = sorted(v for v in values if v is not None)
    if not valid:
        return list(values)
    lo = quantile_sorted(valid, lower)
    hi = quantile_sorted(valid, upper)
    return [None if v is None else min(max(v, lo), hi) for v in values]
