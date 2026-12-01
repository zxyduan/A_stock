#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排名/综合分/排序离线单测（不连库）。"""
import sys
import json
from importlib.machinery import SourceFileLoader

params_path = sys.argv[1] if len(sys.argv) > 1 else "watch_params_v1.json"
module_path = sys.argv[2] if len(sys.argv) > 2 else "build_watch_daily.py"
m = SourceFileLoader("bwd_rank", module_path).load_module()
p = m.load_params(params_path)

D = "2026-11-27"


def row(code, state, dv, mv_wan, amp, turn):
    return {"trade_date": D, "ts_code": code, "state": state,
            "dv_ttm": dv, "total_mv": mv_wan,
            "amp_ma250": amp, "turn_ma250": turn}


rows = [
    row("000001.SZ", "NEAR", 6.0, 8_000_000, 3.0, 2.0),   # 高息大票
    row("000002.SZ", "NEAR", 1.0, 500_000, 1.5, 0.5),    # 低息小票
    row("510880.SH", "TOUCH_STABLE", None, None, 2.0, None),  # ETF
    row("000003.SZ", "BREAK_DOWN", 1.0, 400_000, 4.0, 3.0),   # 破位低息
]
m.enrich_cross_section(rows, p)
by = {r["ts_code"]: r for r in rows}

fails = 0


def check(name, cond, extra=""):
    global fails
    print(("PASS" if cond else "FAIL"), name, extra)
    fails += (not cond)


a, b, etf, brk = (by["000001.SZ"], by["000002.SZ"],
                  by["510880.SH"], by["000003.SZ"])

check("高息 dv_rank=1", a["dv_rank"] == 1, a.get("dv_rank"))
check("dv_n=3(ETF无估值)", a["dv_n"] == 3, a.get("dv_n"))
check("ETF 无 dv_rank", etf["dv_rank"] is None)
check("市值 rank 大票第1", a["mv_rank"] == 1 and a["mv_n"] == 3)
check("股性样本=4(ETF按振幅)", a["activity_n"] == 4, a.get("activity_n"))
check("活跃高的股性分更高",
      brk["activity_score"] > b["activity_score"],
      (brk["activity_score"], b["activity_score"]))
check("综合分高息大票>低息小票",
      a["composite_score"] > b["composite_score"],
      (a["composite_score"], b["composite_score"]))
check("ETF 综合分为数值(缺失中性填充)",
      isinstance(etf["composite_score"], float))

# 状态优先：破位排在 NEAR 前，即使后者综合分高
ordered = m.sort_alert_rows(rows, p)
check("状态优先于综合分(破位第一)",
      ordered[0]["ts_code"] == "000003.SZ",
      [r["ts_code"] for r in ordered])

# 同状态按综合分：NEAR 中 a 在 b 前
near = [r for r in ordered if r["state"] == "NEAR"]
check("同状态高综合分在前",
      [r["ts_code"] for r in near] == ["000001.SZ", "000002.SZ"])

# 结果可 JSON 序列化（写库/日志安全）
json.dumps(rows, ensure_ascii=False)
check("结果可JSON序列化", True)

# 权重关闭时不报错且不补字段
p2 = json.loads(json.dumps(p))
p2["ranking"]["enabled"] = False
r2 = m.enrich_cross_section([row("600000.SH", "NEAR", 3, 1, 2, 1)], p2)
check("关闭开关不写composite", "composite_score" not in r2[0])

print("FAILS =", fails)
sys.exit(1 if fails else 0)
