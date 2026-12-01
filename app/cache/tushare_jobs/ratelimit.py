#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""滑动窗口限流器：把调用速率控制在每分钟上限内。"""
import time
from collections import deque


class RateLimiter:
    def __init__(self, max_per_min):
        self.max = max_per_min
        self.calls = deque()

    def acquire(self):
        now = time.monotonic()
        window_start = now - 60.0
        while self.calls and self.calls[0] < window_start:
            self.calls.popleft()
        if len(self.calls) >= self.max:
            wait = 60.0 - (now - self.calls[0])
            if wait > 0:
                time.sleep(wait)
        self.calls.append(time.monotonic())
