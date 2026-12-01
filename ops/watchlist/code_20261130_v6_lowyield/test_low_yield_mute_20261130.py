#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""low_yield_muted 谓词边界单测（只读，不连库不写库）。"""
import sys
from importlib.machinery import SourceFileLoader

params_path = sys.argv[1] if len(sys.argv) > 1 else "watch_params_v1.json"
module_path = sys.argv[2] if len(sys.argv) > 2 else "build_watch_daily.py"
m = SourceFileLoader("bwd_under_test", module_path).load_module()

p = m.load_params(params_path)
print("cfg =", p.get("low_yield_filter"))


def r(state, dv, code="000090.SZ"):
    return {"state": state, "dv_ttm": dv, "ts_code": code}


cases = [
    ("天健企稳1.42静音", r("TOUCH_STABLE", 1.42), True),
    ("天健接近1.42静音", r("NEAR", 1.42), True),
    ("龙佰接近1.99静音", r("NEAR", 1.99), True),
    ("边界2.0不静音", r("NEAR", 2.0), False),
    ("双汇3.19不静音", r("NEAR", 3.19), False),
    ("天健破位保留", r("BREAK_DOWN", 1.42), False),
    ("天健收复保留", r("RECLAIM", 1.42), False),
    ("天健周弱保留", r("TREND_WEAK", 1.42), False),
    ("ETF无dv豁免", r("TOUCH_STABLE", None, "515080.SH"), False),
    ("ETF低dv也豁免", r("NEAR", 1.0, "510880.SH"), False),
    ("个股无dv不静音", r("NEAR", None, "000001.SZ"), False),
]
fails = 0
for name, row, exp in cases:
    got = m.low_yield_muted(row, p)
    print(("PASS" if got == exp else "FAIL"), name, "got=", got, "exp=", exp)
    fails += (got != exp)

p_off = dict(p)
p_off["low_yield_filter"] = dict(p.get("low_yield_filter") or {}, enabled=False)
got = m.low_yield_muted(r("NEAR", 1.0), p_off)
print(("PASS" if got is False else "FAIL"), "开关关闭不静音 got=", got)
fails += (got is not False)

print("FAILS =", fails)
sys.exit(1 if fails else 0)
