#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""右侧买卖信号规则纯函数库（right-side-v0.2）。

设计边界（2026-11-28 r3）：
- 只产出 BUY/SELL/AVOID 动作与命中位，不依赖用户真实持仓成本；
- 不修改原底部共振 M/I/S/R 与风险门；市场环境由调用方只读快照后传入，
  本模块默认只把环境写入标记，不据此拦截买入（D5：是否用环境过滤交给效果分组）；
- 指标全部使用 hfq 价（raw × adj_factor），涨跌停判定使用不复权价；
- 阈值为先验 v0.1，上线后由 T+N 成本后效果分组校准，不按单日行情频繁改动。

v0.2（2026-11-28，基于 2024-01~2026-11 费后 T+20 归因，属样本内校准）：
- 买入必须满足强势 RS+趋势质量；无质量的纯 BREAKOUT 不独立触发
  （RS 全市场分位<0.7 的突破 2263 笔费后 T20 -1.25%，>=0.7 为 +0.96%）；
- rs_raw>=1.0（加权涨幅约≥100%）、T 日涨停(非一字)/炸板次日、距 252 日高点
  深于 -15% 的候选予以否决（对应子集费后 T20 分别约 -2.26%/-1.83%/-1.15%）；
- 环境门仍只标注不拦截（分年不稳定：2025 conflict 组反而 +6.3%）；SELL/AVOID 不变。
- 风险：阈值在同段历史选出，存在数据窥探/过拟合风险，需 2014 起长历史与 OOS 复核；
  2026 熊市精选组合费后仍约 -2%，选股门槛不能替代仓位/止损/退出状态机。

口径来源（生产基线 SHA 前缀，2026-11-28）：
- hfq/单位/行业：signal_stock.py=4e33fc77；
- 环境 conflict/headwind：build_resonance.py evaluate()（反向顶部 M>=50 conflict，
  否则底部 M<30 headwind）；
- 单位：vol=手，amount=千元，total_mv/net_mf=万元；VWAP=amount*10/vol。
"""
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date

import signal_common as sc

CONFIG_VERSION = "right-side-v0.2"

# ---- 默认参数（可被 CLI/构造参数覆盖；执行中调整需升 config 版本） ----
DEFAULTS = {
    "ind_min_n": 5,          # 行业核心池样本 <5 回退全市场分位
    "amount20_min_wan": 20000.0,   # 20 日均成交额 >=2 亿元（万元）
    "rs_ind_buy": 0.80,      # 强势路径：行业/回退 RS 分位
    "rs_all_buy": 0.90,      # 强势路径备用：全市场 RS 分位
    "breakout_vol_ratio": 1.5,     # 突破/破位放量阈值
    "dist_high_max_dd": -0.25,     # 趋势模板内：距 252 日高点不超过 25%
    # ---- v0.2 买入准入（2024-2026 费后归因；详见模块 docstring）----
    "buy_require_quality": True,   # 买入必须强势(RS+趋势)；纯 BREAKOUT 不独立触发
    "buy_max_rs_raw": 1.0,         # rs_raw>=1.0（加权涨幅约≥100%）不追
    "buy_max_dist_high": -0.15,    # 买入位置：距 252 日高点不深于 -15%
    "buy_skip_hot_limit": True,    # T 日涨停(非一字)/炸板，次日不追
    "buy_cooldown_td": 20,   # 同一标的 BUY 冷却交易日
    "sell_cooldown_td": 10,  # SELL 冷却（防反复穿越）
    "avoid_cooldown_td": 5,  # AVOID 冷却（防连续跌停重复提示）
    # 成本（主档）
    "commission": 0.00025,   # 佣金万 2.5 双边（最低 5 元对核心池影响小，忽略）
    "transfer_fee": 0.00001, # 过户费约 0.001% 双边（执行前复核）
    "slippage": 0.002,       # 滑点 0.2% 双边
    "stamp_before": 0.001,   # 印花税卖出 0.1%（2023-08-28 前）
    "stamp_after": 0.0005,   # 之后 0.05%
    "stamp_cut_date": date(2023, 8, 28),
}

# SELECT 列顺序（与 daily_momentum_pick.CODE_SQL 严格一致）
ROW_FIELDS = [
    "trade_date", "open", "high", "low", "close", "pre_close", "pct_chg",
    "vol", "amount", "adj_factor", "up_limit", "down_limit",
    "turnover_rate", "volume_ratio", "name", "industry", "ts_code",
]


def limit_state(o, h, l, c, up, down, eps=0.001):
    """用不复权 OHLC + 涨跌停价判定当日状态。"""
    if up is not None and c is not None and c >= up - eps:
        if (o is not None and h is not None and l is not None
                and o >= up - eps and h <= up + eps and l >= up - eps):
            return "one_word_up"
        return "limit_up"
    if down is not None and c is not None and c <= down + eps:
        if (o is not None and h is not None and l is not None
                and o <= down + eps and h <= down + eps and l <= down + eps):
            return "one_word_down"
        return "limit_down"
    if (up is not None and h is not None and h >= up - eps
            and c is not None and c < up - eps):
        return "broken_limit"  # 盘中触板但未封住（炸板）
    return "normal"


class MomentumState:
    """单只股票按交易日递推的右侧特征（无未来函数）。"""

    def __init__(self, p=None):
        p = {**DEFAULTS, **(p or {})}
        self.p = p
        self.r63 = sc.RollingReturn(63)
        self.r126 = sc.RollingReturn(126)
        self.r189 = sc.RollingReturn(189)
        self.r252 = sc.RollingReturn(252)
        self.ma50 = sc.RollingMean(50)
        self.ma150 = sc.RollingMean(150)
        self.ma200 = sc.RollingMean(200)
        self.amt20 = sc.RollingMean(20)
        self.prev_high60 = deque(maxlen=60)   # 追加当日前=前60日 high
        self.high252 = deque(maxlen=252)
        self.prev_vol20 = deque(maxlen=20)    # 追加当日前=前20日 vol
        self.ma200_hist = deque(maxlen=21)
        self.prev_close = None
        self.prev_ma50 = None
        self.prev_ma200 = None

    def process(self, row):
        """row 为 ROW_FIELDS 顺序的 tuple；返回特征 dict（长窗口未就绪字段为 None）。"""
        d = dict(zip(ROW_FIELDS, row))
        factor = d["adj_factor"] if d["adj_factor"] else None
        if factor is None or d["close"] is None:
            return {"trade_date": d["trade_date"], "ready": False}

        c = d["close"] * factor
        o = d["open"] * factor if d["open"] is not None else None
        h = d["high"] * factor if d["high"] is not None else None
        l = d["low"] * factor if d["low"] is not None else None

        r63 = self.r63.update(c)
        r126 = self.r126.update(c)
        r189 = self.r189.update(c)
        r252 = self.r252.update(c)
        ma50 = self.ma50.update(c)
        ma150 = self.ma150.update(c)
        ma200 = self.ma200.update(c)
        amt20_qy = self.amt20.update(d["amount"])  # 千元

        # 突破：当日收盘 > 前 60 日最高（hfq）
        breakout60 = None
        if h is not None and len(self.prev_high60) == 60:
            breakout60 = 1 if c > max(self.prev_high60) else 0
        if h is not None:
            self.prev_high60.append(h)
            self.high252.append(h)

        # 量比：当日量 / 前 20 日均量（不含当日）
        vol_ratio = None
        if d["vol"] and len(self.prev_vol20) == 20:
            base_vol = sum(self.prev_vol20) / 20.0
            if base_vol > 0:
                vol_ratio = d["vol"] / base_vol
        if d["vol"] is not None:
            self.prev_vol20.append(d["vol"])

        dist_high = None
        if self.high252:
            hi252 = max(self.high252)
            if hi252 > 0:
                dist_high = c / hi252 - 1.0

        ma200_up = None
        if ma200 is not None:
            if len(self.ma200_hist) == 21:
                ma200_up = 1 if ma200 > self.ma200_hist[0] else 0
            self.ma200_hist.append(ma200)

        rs_raw = None
        if None not in (r63, r126, r189, r252):
            rs_raw = 0.4 * r63 + 0.2 * r126 + 0.2 * r189 + 0.2 * r252

        trend_template = None
        if None not in (ma50, ma150, ma200, ma200_up, dist_high):
            trend_template = int(
                ma50 > ma150 > ma200
                and c > ma50
                and ma200_up == 1
                and dist_high >= self.p["dist_high_max_dd"]
            )

        ls = limit_state(d["open"], d["high"], d["low"], d["close"],
                         d["up_limit"], d["down_limit"])

        # 跌破边沿（新鲜事件）：用前一日状态，避免持续位于均线下方每天重复 SELL
        break_ma50_vol = (
            ma50 is not None and self.prev_ma50 is not None
            and self.prev_close is not None
            and self.prev_close >= self.prev_ma50 and c < ma50
            and vol_ratio is not None
            and vol_ratio >= self.p["breakout_vol_ratio"]
        )
        break_ma200 = (
            ma200 is not None and self.prev_ma200 is not None
            and self.prev_close is not None
            and self.prev_close >= self.prev_ma200 and c < ma200
        )

        feat = {
            "trade_date": d["trade_date"], "ready": True,
            "ts_code": d["ts_code"], "name": d["name"], "industry": d["industry"],
            "close_hfq": c, "open_hfq": o, "high_hfq": h, "low_hfq": l,
            "factor": factor, "pct_chg": d["pct_chg"], "vol": d["vol"],
            "amount_qy": d["amount"], "trade_date_raw": d["trade_date"],
            "rs_raw": rs_raw, "ma50": ma50, "ma150": ma150, "ma200": ma200,
            "trend_template": trend_template, "breakout60": breakout60,
            "vol_ratio20": vol_ratio, "dist_high252": dist_high,
            "amount20_wan": (amt20_qy / 10.0) if amt20_qy is not None else None,
            "limit_state": ls,
            "break_ma50_vol": bool(break_ma50_vol),
            "break_ma200": bool(break_ma200),
        }

        self.prev_close = c
        self.prev_ma50 = ma50
        self.prev_ma200 = ma200
        return feat


def cume_dist(sorted_vals, v):
    """CUME_DIST：<= v 的样本占比（含自身）。"""
    if v is None or not sorted_vals:
        return None
    return bisect_right(sorted_vals, v) / len(sorted_vals)


def assign_cross_section(records, p=None):
    """对同一交易日的记录原地计算全市场/行业 RS 分位、ind_n、回退标记。"""
    p = {**DEFAULTS, **(p or {})}
    valid = [r for r in records if r.get("rs_raw") is not None]
    all_sorted = sorted(r["rs_raw"] for r in valid)

    by_ind = defaultdict(list)
    for r in valid:
        by_ind[r.get("industry")].append(r["rs_raw"])
    ind_sorted = {ind: sorted(xs) for ind, xs in by_ind.items()}

    for r in records:
        if r.get("rs_raw") is None:
            r["rs_pct_all"] = None
            r["rs_pct_ind_raw"] = None
            r["rs_pct_ind"] = None
            r["ind_n"] = 0
            r["rank_scope"] = None
            continue
        r["rs_pct_all"] = cume_dist(all_sorted, r["rs_raw"])
        ind = r.get("industry")
        xs = ind_sorted.get(ind, [])
        r["ind_n"] = len(xs)
        raw_ind = cume_dist(xs, r["rs_raw"])
        r["rs_pct_ind_raw"] = raw_ind
        if len(xs) < p["ind_min_n"]:
            r["rs_pct_ind"] = r["rs_pct_all"]
            r["rank_scope"] = "all_fallback"
        else:
            r["rs_pct_ind"] = raw_ind
            r["rank_scope"] = "industry"


def decide_action(r, p=None):
    """计算单条记录的原始动作（未做冷却去重）。返回 (action,path,flags) 或 None。

    优先级：SELL(exit) > AVOID > BUY > neutral。
    """
    p = {**DEFAULTS, **(p or {})}
    flags = []
    name = r.get("name") or ""
    if "ST" in name.upper() or "退" in name:
        flags.append("ST")
    if r.get("rank_scope") == "all_fallback":
        flags.append("ALL_FALLBACK")

    # ---- SELL：跌破边沿（风险优先） ----
    sell = []
    if r.get("break_ma50_vol"):
        sell.append("BREAK_MA50_VOL")
    if r.get("break_ma200"):
        sell.append("BREAK_MA200")
    if sell:
        return "SELL", "TREND_EXIT", flags + sell

    # ---- AVOID：跌停/炸板等明确弱势状态 ----
    ls = r.get("limit_state")
    if ls in ("limit_down", "one_word_down"):
        return "AVOID", "RISK_AVOID", flags + ["LIMIT_DOWN"]
    if ls == "broken_limit" and (r.get("pct_chg") or 0) < 0:
        return "AVOID", "RISK_AVOID", flags + ["BROKEN_LIMIT"]

    # ---- BUY（v0.2）：强势质量为前提，突破仅作共振；再排除追高/追板/深回撤 ----
    if ls == "one_word_up":
        return None
    amt = r.get("amount20_wan")
    if amt is None or amt < p["amount20_min_wan"]:
        return None

    strong = (
        r.get("rs_pct_ind") is not None
        and r["rs_pct_ind"] >= p["rs_ind_buy"]
        and r.get("trend_template") == 1
    )
    # 全市场分位极高也可作为强势的备用确认（行业回退时 rs_pct_ind 已是全市场）
    if not strong and r.get("rs_pct_all") is not None \
            and r["rs_pct_all"] >= p["rs_all_buy"] \
            and r.get("trend_template") == 1:
        strong = True

    breakout = (
        r.get("breakout60") == 1
        and r.get("vol_ratio20") is not None
        and r["vol_ratio20"] >= p["breakout_vol_ratio"]
    )

    # v0.2：默认必须是强势质量股；关闭开关时才允许纯突破独立触发（v0.1 行为）
    if p.get("buy_require_quality", True):
        if not strong:
            return None
    elif not (strong or breakout):
        return None

    # 追高/情绪过热/位置否决（归因见模块 docstring）
    rs_raw = r.get("rs_raw")
    if rs_raw is not None and rs_raw >= p["buy_max_rs_raw"]:
        return None
    dist_h = r.get("dist_high252")
    if dist_h is not None and dist_h < p["buy_max_dist_high"]:
        return None
    if p.get("buy_skip_hot_limit", True) and ls in ("limit_up", "broken_limit"):
        return None

    if strong and breakout:
        path = "BOTH"
    elif strong:
        path = "STRONG"
    else:
        path = "BREAKOUT"  # 仅 buy_require_quality=False（v0.1 兼容）时可能出现
    if strong:
        flags.append(f"RS_IND>={p['rs_ind_buy']}")
        flags.append("TREND_TPL")
    if breakout:
        flags.append("BREAKOUT60")
        flags.append(f"VOL_RATIO={r['vol_ratio20']:.2f}")
    if dist_h is not None:
        flags.append(f"DIST_H252={dist_h * 100:.1f}%")
    return "BUY", path, flags


def apply_freshness(records, p=None, date_pos=None, baseline=None):
    """按 code 时间序列做冷却去重，原地把冷却期内的 action 置 None。

    records 需含 code/trade_date/action；同一 code 按日期升序处理。
    冷却只抑制同向重复推荐；SELL/AVOID/BUY 各自计时。
    date_pos: 可选 {date: 交易日序号}，用交易日间隔；缺失时按自然日/1.45 估算。
    baseline: 可选 {code: {action: date}}，区间开始前已提交的“上一次保留日”，
              使单日/分段/日更重跑与全量连续回补结果一致（权威持久化基线）。
    冷却从“上一次实际保留的推荐日”起算，被抑制的重复信号不刷新该日期。
    """
    p = {**DEFAULTS, **(p or {})}
    baseline = baseline or {}
    cd_td = {"BUY": p["buy_cooldown_td"], "SELL": p["sell_cooldown_td"],
             "AVOID": p["avoid_cooldown_td"]}
    by_code = defaultdict(list)
    for r in records:
        if r.get("action"):
            by_code[r["code"]].append(r)

    for code, rows in by_code.items():
        rows.sort(key=lambda x: x["trade_date"])
        last_date = dict(baseline.get(code, {}))
        for r in rows:
            act = r["action"]
            prev_d = last_date.get(act)
            if prev_d is not None:
                if date_pos is not None:
                    gap = date_pos.get(r["trade_date"], 0) - date_pos.get(prev_d, 0)
                else:
                    gap = (r["trade_date"] - prev_d).days / 1.45
                if gap < cd_td[act]:
                    r["action"] = None
                    r["path"] = None
                    r["hit_flags"] = None
                    r["suppressed"] = True
                    continue
            last_date[act] = r["trade_date"]


def stamp_rate(on_date, p=None):
    p = {**DEFAULTS, **(p or {})}
    return p["stamp_before"] if on_date < p["stamp_cut_date"] else p["stamp_after"]


def buy_cost_rate(p=None):
    p = {**DEFAULTS, **(p or {})}
    return p["commission"] + p["transfer_fee"] + p["slippage"]


def sell_cost_rate(on_date, p=None):
    p = {**DEFAULTS, **(p or {})}
    return (p["commission"] + p["transfer_fee"] + p["slippage"]
            + stamp_rate(on_date, p))


def cost_return(entry_price, exit_price, exit_date, p=None):
    """T+1 开盘买入、退出日收盘卖出的扣成本净收益。"""
    if not entry_price or not exit_price:
        return None
    gross = exit_price / entry_price - 1.0
    # 等价于 (exit*(1-sell_rate))/(entry*(1+buy_rate))-1
    return ((exit_price * (1 - sell_cost_rate(exit_date, p)))
            / (entry_price * (1 + buy_cost_rate(p))) - 1.0)
