#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股深度报告 CLI（第一阶段：仅使用 InStock 现有库内数据，只读）。

用法：
  python stock_deep_dive.py 601919
  python stock_deep_dive.py 601919.SH --date 20261126
  python stock_deep_dive.py 000977 --format json

输出固定覆盖：估值、财务质量、资金筹码、量价技术、信号风控。
财务三表/分红/解禁/股东户数等已删表或未建表维度明确标记证据不足，不做外部猜测。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymysql
from pymysql.cursors import DictCursor

from signal_common import MACD, RSI, Bollinger, RollingMean

YI_FROM_QIAN_YUAN = 100000.0   # Tushare daily.amount：千元 -> 亿元
YI_FROM_WAN_YUAN = 10000.0     # total_mv / net_mf_amount：万元 -> 亿元


def connect():
    conn = pymysql.connect(
        host=os.environ.get("db_host", "127.0.0.1"),
        user=os.environ.get("db_user", "root"),
        password=os.environ.get("db_password", "root"),
        database=os.environ.get("db_database", "instockdb"),
        port=int(os.environ.get("db_port", "3306")),
        charset="utf8mb4",
        autocommit=True,
        cursorclass=DictCursor,
    )
    # 深度报告只允许 SELECT；会话级只读，防止误写。
    with conn.cursor() as cur:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
    return conn


def normalize_code(value: str) -> Tuple[str, str]:
    text = value.strip().upper()
    if "." in text:
        code, suffix = text.split(".", 1)
        if suffix not in ("SH", "SZ"):
            raise ValueError(f"unsupported exchange suffix: {suffix}")
        return code, f"{code}.{suffix}"
    code = text
    if code.startswith(("6", "9")):
        return code, f"{code}.SH"
    if code.startswith(("0", "2", "3")):
        return code, f"{code}.SZ"
    raise ValueError(f"unsupported A-share code: {value}")


def to_date(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value).replace("-", "")
    if len(text) != 8 or not text.isdigit():
        raise ValueError("date must be YYYYMMDD or YYYY-MM-DD")
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}"


def q_one(conn, sql: str, args: Sequence[Any]) -> Optional[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone()


def q_all(conn, sql: str, args: Sequence[Any]) -> List[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return list(cur.fetchall())


def fnum(value: Any, ndigits: int = 2) -> Optional[float]:
    if value is None:
        return None
    try:
        return round(float(value), ndigits)
    except (TypeError, ValueError):
        return None


def fmt(value: Any, ndigits: int = 2, suffix: str = "") -> str:
    number = fnum(value, ndigits)
    return "n/a" if number is None else f"{number:.{ndigits}f}{suffix}"


def fmt_yi_from_wan(value: Any) -> str:
    number = fnum(value, 4)
    if number is None:
        return "n/a"
    return f"{number / YI_FROM_WAN_YUAN:.2f}亿"


def fmt_yi_from_qian(value: Any) -> str:
    number = fnum(value, 4)
    if number is None:
        return "n/a"
    return f"{number / YI_FROM_QIAN_YUAN:.2f}亿"


def pct(value: Any, ndigits: int = 2) -> str:
    number = fnum(value, ndigits)
    return "n/a" if number is None else f"{number:.{ndigits}f}%"


def percentile_rank(history: Sequence[Optional[float]], current: Optional[float],
                    positive_only: bool = False, min_samples: int = 250) -> Optional[float]:
    if current is None:
        return None
    values = [
        float(x) for x in history
        if x is not None and (not positive_only or float(x) > 0)
    ]
    current_value = float(current)
    if positive_only and current_value <= 0:
        return None
    if len(values) < min_samples:
        return None
    below = sum(1 for x in values if x < current_value)
    return below / max(len(values) - 1, 1)


def load_asof_date(conn, date_arg: Optional[str]) -> str:
    if date_arg:
        return date_arg
    row = q_one(conn, "SELECT MAX(trade_date) AS d FROM ts_raw_daily", ())
    if not row or not row["d"]:
        raise RuntimeError("ts_raw_daily has no trade_date")
    return str(row["d"])


def load_basic(conn, ts_code: str, code: str) -> Dict[str, Any]:
    row = q_one(
        conn,
        """
        SELECT ts_code, symbol, name, industry, area, market, list_date, is_hs
        FROM ts_stock_basic
        WHERE ts_code=%s OR symbol=%s
        LIMIT 1
        """,
        (ts_code, code),
    )
    if not row:
        raise RuntimeError(f"stock not found in ts_stock_basic: {ts_code}")
    return row


def load_quote_valuation(conn, ts_code: str, asof: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    quote = q_one(
        conn,
        """
        SELECT trade_date, open, high, low, close, pre_close, pct_chg, amount
        FROM ts_raw_daily
        WHERE ts_code=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 1
        """,
        (ts_code, asof),
    )
    valuation = q_one(
        conn,
        """
        SELECT trade_date, close, turnover_rate, turnover_rate_f, volume_ratio,
               pe_ttm, pb, ps_ttm, dv_ttm, total_mv, circ_mv
        FROM ts_raw_daily_basic
        WHERE ts_code=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 1
        """,
        (ts_code, asof),
    )
    if not quote:
        raise RuntimeError(f"no quote <= {asof} for {ts_code}")
    return quote, valuation or {}


def load_valuation_percentile(conn, ts_code: str, asof: str) -> Dict[str, Any]:
    start = (dt.date.fromisoformat(asof) - dt.timedelta(days=365 * 5 + 10)).isoformat()
    rows = q_all(
        conn,
        """
        SELECT trade_date, pe_ttm, pb
        FROM ts_raw_daily_basic
        WHERE ts_code=%s AND trade_date BETWEEN %s AND %s
        ORDER BY trade_date
        """,
        (ts_code, start, asof),
    )
    pe_values = [r["pe_ttm"] for r in rows]
    pb_values = [r["pb"] for r in rows]
    current_pe = rows[-1]["pe_ttm"] if rows else None
    current_pb = rows[-1]["pb"] if rows else None
    return {
        "start": str(rows[0]["trade_date"]) if rows else None,
        "end": str(rows[-1]["trade_date"]) if rows else None,
        "n": len(rows),
        "pe_pct": percentile_rank(pe_values, current_pe, positive_only=True),
        "pb_pct": percentile_rank(pb_values, current_pb, positive_only=True),
    }


def load_moneyflow(conn, ts_code: str, asof: str) -> Dict[str, Any]:
    rows = q_all(
        conn,
        """
        SELECT trade_date, net_mf_amount
        FROM ts_raw_moneyflow
        WHERE ts_code=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 20
        """,
        (ts_code, asof),
    )
    values = [float(r["net_mf_amount"]) for r in rows if r["net_mf_amount"] is not None]
    positive_days = sum(1 for x in values if x > 0)
    return {
        "dates": [str(r["trade_date"]) for r in rows],
        "net_1_wan": values[0] if values else None,
        "net_5_wan": sum(values[:5]) if values else None,
        "net_20_wan": sum(values[:20]) if values else None,
        "positive_ratio_20": positive_days / len(values) if values else None,
    }


def load_industry(conn, industry: Optional[str], asof: str) -> Dict[str, Any]:
    if not industry:
        return {}
    current = q_one(
        conn,
        """
        SELECT trade_date, n, avg_pct_chg, median_pe_ttm, median_pb, net_mf_amount
        FROM ts_industry_daily
        WHERE industry=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 1
        """,
        (industry, asof),
    )
    history = q_all(
        conn,
        """
        SELECT avg_pct_chg
        FROM ts_industry_daily
        WHERE industry=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 20
        """,
        (industry, asof),
    )
    avg_values = [float(r["avg_pct_chg"]) for r in history if r["avg_pct_chg"] is not None]
    return {
        "current": current or {},
        "ret_20_pct": sum(avg_values) if avg_values else None,
        "days": len(avg_values),
    }


def load_technical(conn, code: str, asof: str, limit: int = 300) -> Dict[str, Any]:
    rows = q_all(
        conn,
        """
        SELECT `date`, open, high, low, close, volume
        FROM cn_stock_daily_kline
        WHERE code=%s AND adjust='qfq' AND `date`<=%s
        ORDER BY `date` DESC LIMIT %s
        """,
        (code, asof, limit),
    )
    rows = list(reversed(rows))
    if len(rows) < 30:
        return {"n": len(rows), "available": False}

    ma20, ma60, ma250 = RollingMean(20), RollingMean(60), RollingMean(250)
    rsi14 = RSI(14)
    macd = MACD()
    boll = Bollinger(20)
    last_ma: Dict[str, Optional[float]] = {}
    last_rsi = last_macd = last_boll = None

    for row in rows:
        close = float(row["close"]) if row["close"] is not None else None
        last_ma["ma20"] = ma20.update(close)
        last_ma["ma60"] = ma60.update(close)
        last_ma["ma250"] = ma250.update(close)
        last_rsi = rsi14.update(close)
        macd_value = macd.update(close)
        if macd_value is not None:
            last_macd = macd_value
        boll_value = boll.update(close)
        if boll_value is not None:
            last_boll = boll_value

    closes = [float(r["close"]) for r in rows if r["close"] is not None]
    highs = [float(r["high"]) for r in rows if r["high"] is not None]
    lows = [float(r["low"]) for r in rows if r["low"] is not None]
    volumes = [float(r["volume"]) for r in rows if r["volume"] is not None]
    close = closes[-1]

    def ret(n: int) -> Optional[float]:
        if len(closes) <= n:
            return None
        return (close / closes[-n - 1] - 1.0) * 100.0

    high60 = max(highs[-60:]) if len(highs) >= 20 else max(highs)
    low60 = min(lows[-60:]) if len(lows) >= 20 else min(lows)
    high250 = max(highs[-250:]) if highs else None
    low20 = min(lows[-20:]) if len(lows) >= 20 else min(lows)
    high20 = max(highs[-20:]) if len(highs) >= 20 else max(highs)
    prior_vol = volumes[-6:-1] if len(volumes) >= 6 else volumes[:-1]
    vol_ma5 = sum(prior_vol) / len(prior_vol) if prior_vol else None

    if last_ma.get("ma20") and last_ma.get("ma60"):
        if close > last_ma["ma20"] > last_ma["ma60"]:
            trend = "收盘在 MA20/MA60 上方且短中期均线多头排列"
        elif close < last_ma["ma20"] < last_ma["ma60"]:
            trend = "收盘在 MA20/MA60 下方且短中期均线空头排列"
        else:
            trend = "MA20/MA60 方向交织，趋势尚未一致"
    else:
        trend = "均线样本不足"

    return {
        "available": True,
        "n": len(rows),
        "start": str(rows[0]["date"]),
        "end": str(rows[-1]["date"]),
        "close": close,
        "ret_20_pct": ret(20),
        "ret_60_pct": ret(60),
        "ma20": last_ma.get("ma20"),
        "ma60": last_ma.get("ma60"),
        "ma250": last_ma.get("ma250"),
        "rsi14": last_rsi,
        "macd": None if last_macd is None else {
            "dif": last_macd[0], "dea": last_macd[1], "hist": last_macd[2]
        },
        "boll": None if last_boll is None else {
            "mid": last_boll[0], "upper": last_boll[1], "lower": last_boll[2]
        },
        "high20": high20,
        "low20": low20,
        "high60": high60,
        "low60": low60,
        "position_60": (close - low60) / (high60 - low60) if high60 > low60 else None,
        "drawdown_250_pct": (close / high250 - 1.0) * 100.0 if high250 else None,
        "volume_ratio_vs_prev5": volumes[-1] / vol_ma5 if vol_ma5 else None,
        "trend": trend,
    }


def load_signals(conn, code: str, industry: Optional[str], asof: str) -> Dict[str, Any]:
    resonance = q_one(
        conn,
        """
        SELECT trade_date, mkt_bottom, ind_bottom, stk_bottom,
               bottom_score, bottom_coverage, bottom_label, bottom_confidence,
               mkt_top, ind_top, stk_top, top_score, top_coverage, top_label,
               top_confidence, flags, detail
        FROM ts_resonance_daily
        WHERE code=%s AND trade_date<=%s
        ORDER BY trade_date DESC LIMIT 1
        """,
        (code, asof),
    )
    signal_date = str(resonance["trade_date"]) if resonance else None

    stock_rows = q_all(
        conn,
        """
        SELECT trade_date, direction, score, coverage, label, hit_flags
        FROM ts_signal_stock
        WHERE code=%s AND trade_date=(
            SELECT MAX(trade_date) FROM ts_signal_stock WHERE code=%s AND trade_date<=%s
        )
        ORDER BY direction
        """,
        (code, code, asof),
    )
    industry_rows: List[Dict[str, Any]] = []
    if industry:
        industry_rows = q_all(
            conn,
            """
            SELECT trade_date, direction, score, coverage, label, hit_flags
            FROM ts_signal_industry
            WHERE industry=%s AND trade_date=(
                SELECT MAX(trade_date) FROM ts_signal_industry
                WHERE industry=%s AND trade_date<=%s
            )
            ORDER BY direction
            """,
            (industry, industry, asof),
        )
    return {
        "resonance": resonance,
        "stock": {r["direction"]: r for r in stock_rows},
        "industry": {r["direction"]: r for r in industry_rows},
        "signal_date": signal_date,
    }


def build_data(code: str, ts_code: str, asof_arg: Optional[str]) -> Dict[str, Any]:
    with connect() as conn:
        asof = load_asof_date(conn, asof_arg)
        basic = load_basic(conn, ts_code, code)
        quote, valuation = load_quote_valuation(conn, ts_code, asof)
        percentile = load_valuation_percentile(conn, ts_code, asof)
        money = load_moneyflow(conn, ts_code, asof)
        industry_name = basic.get("industry")
        industry = load_industry(conn, industry_name, asof)
        technical = load_technical(conn, code, asof)
        signals = load_signals(conn, code, industry_name, asof)

    return {
        "code": code,
        "ts_code": ts_code,
        "asof": asof,
        "basic": basic,
        "quote": quote,
        "valuation": valuation,
        "valuation_percentile": percentile,
        "moneyflow": money,
        "industry": industry,
        "technical": technical,
        "signals": signals,
    }


def stance(data: Dict[str, Any]) -> Tuple[str, str]:
    sig = data["signals"]
    res = sig.get("resonance") or {}
    bottom_label = res.get("bottom_label") or (sig["stock"].get("bottom") or {}).get("label")
    top_label = res.get("top_label") or (sig["stock"].get("top") or {}).get("label")
    confidence = res.get("bottom_confidence") or "低"

    if bottom_label == "关注":
        label = "底部规则进入“关注”"
    elif top_label == "关注":
        label = "顶部风险进入“关注”（风险提示，不是买入结论）"
    elif bottom_label == "观察" or top_label == "观察":
        label = "多空证据交织，规则标签为“观察”"
    elif bottom_label == "回避":
        label = "底部证据不足/偏弱，规则标签为“回避”"
    else:
        label = "证据不足或无明确共振标签"
    return label, str(confidence)


def risk_flags(data: Dict[str, Any]) -> List[str]:
    risks: List[str] = []
    val = data.get("valuation") or {}
    tech = data.get("technical") or {}
    money = data.get("moneyflow") or {}
    sig = data.get("signals") or {}
    res = sig.get("resonance") or {}

    if res.get("top_label") in ("关注", "观察") and fnum(res.get("top_score")) is not None \
            and float(res["top_score"]) >= 55:
        risks.append(
            f"顶部风险分 {fmt(res.get('top_score'), 1)}、标签“{res.get('top_label')}”；"
            f"顶部命中：{res.get('flags') or '见 detail'}"
        )
    if tech.get("available") and tech.get("ma60") and tech.get("close") is not None:
        if tech["close"] < tech["ma60"]:
            risks.append("收盘价低于 MA60，中期趋势仍偏弱。")
    if fnum(money.get("net_20_wan")) is not None and money["net_20_wan"] < 0:
        risks.append(
            f"近20日资金净流出约 {money['net_20_wan'] / YI_FROM_WAN_YUAN:.2f} 亿元，"
            "资金流口径为成交单大小推算，存在噪声。"
        )
    pe = val.get("pe_ttm")
    if pe is None or float(pe) <= 0:
        risks.append("PE(TTM) 缺失或为负，盈利为负/估值口径失效，应优先看 PB 与基本面。")
    if tech.get("drawdown_250_pct") is not None and tech["drawdown_250_pct"] <= -30:
        risks.append(f"较近250日高点回撤 {tech['drawdown_250_pct']:.1f}%，套牢盘和波动风险较高。")
    risks.append("季度财务三表、ROE、成长、现金流、负债、分红、解禁和股东户数不在当前库内，财务与筹码稳定性证据不足。")
    return risks[:6]


def render_markdown(data: Dict[str, Any]) -> str:
    basic = data["basic"]
    quote = data["quote"]
    val = data.get("valuation") or {}
    pctile = data.get("valuation_percentile") or {}
    money = data.get("moneyflow") or {}
    industry = data.get("industry") or {}
    ind_cur = industry.get("current") or {}
    tech = data.get("technical") or {}
    sig = data["signals"]
    res = sig.get("resonance") or {}
    stock_sig = sig.get("stock") or {}
    ind_sig = sig.get("industry") or {}
    label, confidence = stance(data)
    risks = risk_flags(data)

    lines: List[str] = []
    lines.append(f"# {data['code']} {basic.get('name')} 个股深度报告（数据截止 {data['asof']}）")
    lines.append("")
    lines.append("## 一、结论速览")
    lines.append(f"- 规则倾向：**{label}**")
    lines.append(f"- 信号置信度：{confidence}；信号日期：{sig.get('signal_date') or 'n/a'}")
    lines.append(
        f"- 收盘 {fmt(quote.get('close'))}（{pct(quote.get('pct_chg'))}），"
        f"成交 {fmt_yi_from_qian(quote.get('amount'))}；"
        f"总市值 {fmt_yi_from_wan(val.get('total_mv'))}。"
    )
    lines.append("- 说明：以下为库内历史/截面数据的规则化整理，不构成买卖指令。")
    lines.append("")

    lines.append("## 二、五维证据表")
    lines.append("| 维度 | 证据状态 | 关键数据 | 红旗/疑点 |")
    lines.append("|---|---|---|---|")
    pe_pct = "n/a" if pctile.get("pe_pct") is None else f"{pctile['pe_pct'] * 100:.1f}%"
    pb_pct = "n/a" if pctile.get("pb_pct") is None else f"{pctile['pb_pct'] * 100:.1f}%"
    lines.append(
        "| 估值与流动性 | 有数据，历史分位可算；无未来盈利预测 | "
        f"PE(TTM) {fmt(val.get('pe_ttm'))}（5年正PE分位 {pe_pct}），"
        f"PB {fmt(val.get('pb'))}（5年分位 {pb_pct}），"
        f"PS(TTM) {fmt(val.get('ps_ttm'))}，股息率 {pct(val.get('dv_ttm'))}，"
        f"换手 {pct(val.get('turnover_rate'))}，量比 {fmt(val.get('volume_ratio'))} | "
        "亏损/周期股 PE 分位可能失效；行业中位仅为当日截面。 |"
    )
    lines.append(
        "| 财务质量 | 证据不足，不计权 | "
        "当前库内无季度财务指标、三表、ROE、成长、现金流和负债率序列。 | "
        "不能用行情/资金数据替代盈利质量与偿债能力判断。 |"
    )
    net5 = "n/a" if money.get("net_5_wan") is None else f"{money['net_5_wan'] / YI_FROM_WAN_YUAN:.2f}亿"
    net20 = "n/a" if money.get("net_20_wan") is None else f"{money['net_20_wan'] / YI_FROM_WAN_YUAN:.2f}亿"
    pos_ratio = "n/a" if money.get("positive_ratio_20") is None else f"{money['positive_ratio_20'] * 100:.0f}%"
    lines.append(
        "| 资金与筹码 | 有日频资金流；缺股东/解禁 | "
        f"当日净额 {fmt_yi_from_wan(money.get('net_1_wan'))}，5日 {net5}，20日 {net20}；"
        f"近20日净流入天数占比 {pos_ratio}。"
        f"行业当日净额 {fmt_yi_from_wan(ind_cur.get('net_mf_amount'))}。 | "
        "资金流按成交单大小推算，主力/散户口径存在噪声；无股东户数、解禁和分红数据。 |"
    )
    if tech.get("available"):
        lines.append(
            "| 量价/位置/技术 | 有 qfq 日线和标准指标 | "
            f"{tech['trend']}；20日 {pct(tech.get('ret_20_pct'))}，60日 {pct(tech.get('ret_60_pct'))}；"
            f"60日区间位置 {fmt(tech.get('position_60') * 100 if tech.get('position_60') is not None else None, 1, '%')}，"
            f"距250日高点 {pct(tech.get('drawdown_250_pct'))}；"
            f"RSI14 {fmt(tech.get('rsi14'), 1)}，量比(对前5日均量) {fmt(tech.get('volume_ratio_vs_prev5'))}。 | "
            "趋势指标在震荡市可能反复失效；qfq 历史价格会随复权因子变化。 |"
        )
    else:
        lines.append("| 量价/位置/技术 | 样本不足 | qfq 日线少于30行。 | 无法计算稳定均线和区间位置。 |")
    lines.append(
        "| 信号与风控 | 三层共振库内完整 | "
        f"底部 R={fmt(res.get('bottom_score'), 1)} / {res.get('bottom_label') or 'n/a'} / "
        f"{res.get('bottom_confidence') or 'n/a'}；"
        f"顶部 R={fmt(res.get('top_score'), 1)} / {res.get('top_label') or 'n/a'}；"
        f"M/I/S 底部="
        f"{fmt(res.get('mkt_bottom'), 0)}/{fmt(res.get('ind_bottom'), 0)}/{fmt(res.get('stk_bottom'), 0)}。 | "
        "信号是规则化历史状态，不是收益承诺；顶部标签是风险提示而非卖出指令。 |"
    )
    lines.append("")

    lines.append("## 三、估值与行业对照")
    lines.append(
        f"- 市值：总市值 {fmt_yi_from_wan(val.get('total_mv'))}，"
        f"流通市值 {fmt_yi_from_wan(val.get('circ_mv'))}；"
        f"上市日期 {basic.get('list_date')}，市场 {basic.get('market')}。"
    )
    lines.append(
        f"- 5年估值样本：{pctile.get('start')} ~ {pctile.get('end')}，"
        f"{pctile.get('n')} 个交易日；PE 仅统计正 PE，PB 分位优先用于亏损或周期异常场景。"
    )
    if ind_cur:
        lines.append(
            f"- 所属行业“{basic.get('industry')}”当日："
            f"平均涨跌幅 {pct(ind_cur.get('avg_pct_chg'))}，"
            f"中位 PE {fmt(ind_cur.get('median_pe_ttm'), 1)}，"
            f"中位 PB {fmt(ind_cur.get('median_pb'), 2)}，"
            f"行业净额 {fmt_yi_from_wan(ind_cur.get('net_mf_amount'))}。"
        )
        if industry.get("ret_20_pct") is not None and tech.get("ret_20_pct") is not None:
            relative = tech["ret_20_pct"] - industry["ret_20_pct"]
            lines.append(
                f"- 近20日个股收益 {tech['ret_20_pct']:.2f}%，"
                f"行业等权平均合计约 {industry['ret_20_pct']:.2f}%，"
                f"相对强弱约 {relative:+.2f} 个百分点（行业均值为日 avg_pct_chg 求和的近似口径）。"
            )
    lines.append("")

    lines.append("## 四、资金与技术细节")
    if tech.get("available"):
        macd = tech.get("macd") or {}
        boll = tech.get("boll") or {}
        lines.append(
            f"- 均线：MA20 {fmt(tech.get('ma20'))}，MA60 {fmt(tech.get('ma60'))}，"
            f"MA250 {fmt(tech.get('ma250'))}。"
        )
        lines.append(
            f"- 区间：近20日 {fmt(tech.get('low20'))} ~ {fmt(tech.get('high20'))}，"
            f"近60日 {fmt(tech.get('low60'))} ~ {fmt(tech.get('high60'))}；"
            f"BOLL 下/中/上：{fmt(boll.get('lower'))}/{fmt(boll.get('mid'))}/{fmt(boll.get('upper'))}。"
        )
        lines.append(
            f"- MACD：DIF {fmt(macd.get('dif'), 3)}，DEA {fmt(macd.get('dea'), 3)}，"
            f"柱 {fmt(macd.get('hist'), 3)}；RSI14 {fmt(tech.get('rsi14'), 1)}。"
        )
    lines.append(
        f"- 资金：近1/5/20日净额分别为 {fmt_yi_from_wan(money.get('net_1_wan'))} / "
        f"{net5} / {net20}，近20日净流入天数占比 {pos_ratio}。"
    )
    lines.append("")

    lines.append("## 五、信号明细")
    if res:
        lines.append(f"- 共振 detail：{res.get('detail') or 'n/a'}")
        lines.append(f"- 共振 flags：{res.get('flags') or '无'}")
    for direction, title in (("bottom", "底部"), ("top", "顶部")):
        row = stock_sig.get(direction)
        if row:
            lines.append(
                f"- 个股{title}：{fmt(row.get('score'), 1)} 分，{row.get('label')}，"
                f"覆盖度 {fmt(row.get('coverage'), 2)}，命中 {row.get('hit_flags') or '无'}。"
            )
        irow = ind_sig.get(direction)
        if irow:
            lines.append(
                f"- 行业{title}：{fmt(irow.get('score'), 1)} 分，{irow.get('label')}，"
                f"命中 {irow.get('hit_flags') or '无'}。"
            )
    lines.append("")

    lines.append("## 六、风险红旗")
    for item in risks:
        lines.append(f"1. {item}")
    lines.append("")

    lines.append("## 七、跟踪条件与失效信号（客观条件，非交易指令）")
    if tech.get("available"):
        lines.append(
            f"- 偏正面延续需观察：收盘能否站稳 MA20（{fmt(tech.get('ma20'))}）/"
            f"MA60（{fmt(tech.get('ma60'))}），资金净流出是否收窄或转正。"
        )
        lines.append(
            f"- 转弱观察条件：跌破近20日低点 {fmt(tech.get('low20'))} 或 MA60，"
            "同时伴随资金持续净流出/放量下跌。"
        )
    else:
        lines.append("- 技术样本不足，无法给出可靠跟踪位。")
    lines.append("")

    lines.append("## 八、库内缺口与优化建议")
    lines.append("| 缺失维度 | 现状不足 | 建议补充 | 类型 | 优先级 |")
    lines.append("|---|---|---|---|---|")
    lines.append(
        "| 财务质量 | 无 ROE、营收/净利同比、毛利率、经营现金流、资产负债率 | "
        "按需接入 Tushare `fina_indicator`/`income`/`balancesheet`/`cashflow`，"
        "按 ts_code+end_date 缓存，不全量回补 | 数据集 | 高 |"
    )
    lines.append(
        "| 分红/解禁/股东 | 旧事件、分红、股东表已清理；当前无对应缓存 | "
        "按需接入 `dividend`、`share_float`、`top10_holders`/股东户数，查询后缓存 | 数据集 | 中 |"
    )
    lines.append(
        "| 行业景气 | 仅有行业行情、估值中位和资金流，缺产品价格/库存/盈利预期 | "
        "暂以公开资料外部核验，不建议先建大表 | 外部数据 | 低 |"
    )
    lines.append("")
    lines.append("> 风险提示：以上为基于公开/历史数据的教育性分析，不构成投资建议，市场有风险，决策需自行谨慎。")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="InStock 个股深度报告（只读）")
    parser.add_argument("code", help="6位代码或带 .SH/.SZ 后缀")
    parser.add_argument("--date", help="截止交易日 YYYYMMDD，默认库内最新日")
    parser.add_argument("--format", choices=("md", "json"), default="md")
    args = parser.parse_args(argv)

    code, ts_code = normalize_code(args.code)
    asof = to_date(args.date)
    data = build_data(code, ts_code, asof)

    if args.format == "json":
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_markdown(data))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[stock-deep-dive-error] {exc}", file=sys.stderr)
        sys.exit(1)
