#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一次性热修：signal_market M4/M6 历史窗口含 None 时 max/min 崩溃。
原则：仅做空值过滤与有效性收紧，不改变任何有完整数据时的规则/阈值/口径。
幂等：目标片段已被替换（匹配数=0）时直接 ABORT，不覆盖备份、不写文件。
"""
import io
import shutil
import sys
import py_compile

P = "/data/InStock/instock/cache/tushare_jobs/signal_market.py"
BAK = P + ".bak.20261130_nonefix"

src = io.open(P, encoding="utf-8").read()

OLD1 = '''        no_new_low = (len(prev_closes) == 3 and close > min(prev_closes))
        valid_b["M4"] = r5 is not None and len(prev_closes) == 3
'''
NEW1 = '''        prev_closes_valid = [x for x in prev_closes if x is not None]
        no_new_low = (close is not None and len(prev_closes_valid) == 3
                      and close > min(prev_closes_valid))
        valid_b["M4"] = (r5 is not None and close is not None
                         and len(prev_closes_valid) == 3)
'''

OLD2 = '''        valid_b["M6"] = len(prev_dn) == 4 and n_dn is not None
        if valid_b["M6"]:
            peak = max(prev_dn)
'''
NEW2 = '''        prev_dn_valid = [x for x in prev_dn if x is not None]
        valid_b["M6"] = (len(prev_dn) == 4 and n_dn is not None
                         and len(prev_dn_valid) == 4)
        if valid_b["M6"]:
            peak = max(prev_dn_valid)
'''

jobs = [("M4", OLD1, NEW1), ("M6", OLD2, NEW2)]
for name, old, _new in jobs:
    c = src.count(old)
    if c != 1:
        print(f"[ABORT] {name} target match count={c} (expect 1); no change.")
        sys.exit(3)

shutil.copy2(P, BAK)
for name, old, new in jobs:
    src = src.replace(old, new, 1)

io.open(P, "w", encoding="utf-8").write(src)
py_compile.compile(P, doraise=True)
print("[OK] M4/M6 None-guard patched and py_compile passed.")
print("[OK] backup:", BAK)
