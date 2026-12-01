#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 自选池每日技术支撑扫描（v1, 2026-11-30）。

职责：
  读 cfg_watchlist(enabled=1) -> 取 qfq 日线 / daily_basic / ts_signal_stock
  -> 计算日均线、周线(W-FRI, 标签为该周最后实际交易日)、前低、BOLL、量能
  -> 主支撑(override/w_ma60/low_120)状态判定，其余均线/前低/BOLL 仅入候选 JSON
  -> 幂等 upsert watch_signal_daily
  -> 单日模式维护 watch_alert_state（迁移/冷却），v1 不实际推送飞书。

模式：
  单日（默认最新交易日，或 --date）：写当日信号 + 状态机；--dry-run 完全不写库。
  区间回补（--start/--end）：只写 watch_signal_daily，不写 alert_state、不推送。

口径：
  - 个股 cn_stock_daily_kline adjust='qfq'；ETF cn_etf_daily_kline adjust='qfq'。
  - support_override 为手填真实价，仅与最新基准日 qfq（=真实价）同口径，
    历史回补日不参与，避免除权造成不可比。
  - 周线在每周最后一个交易日更新；周中沿用最近完整周，严格 PIT。

用法（容器内 job 目录）：
  python3 build_watch_daily.py --date 20261127 --dry-run
  python3 build_watch_daily.py --start 20251127 --end 20261127          # 回补(写信号,不写状态)
  python3 build_watch_daily.py --date 20261127 --no-send                # 单日写信号+状态,不推送
"""
import argparse
import json
import math
import os
import time
import urllib.request
from datetime import datetime, timedelta, date

import pandas as pd

import db

# 退出码约定（与 run_watch_cron.sh 对齐）
RC_OK = 0
RC_NON_TRADING = 3      # 非交易日 / 当日无行情：静默，不告警
RC_NOT_READY = 5        # 等待后主链依赖仍未就绪：告警，不发残缺报告

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PARAMS = os.path.join(HERE, "watch_params_v1.json")

SIGNAL_COLS = [
    "trade_date", "ts_code", "close_qfq", "pct_chg", "dv_ttm", "pe_ttm",
    "ma60", "ma120", "ma250", "w_ma20", "w_ma60", "above_w_ma60",
    "support_1", "support_1_type", "support_1_dist", "support_candidates",
    "state", "state_detail", "resonance_i", "resonance_s", "resonance_label",
    "dividend_info",
]
ALERT_STATES = {"NEAR", "TOUCH_STABLE", "BREAK_DOWN", "RECLAIM", "TREND_WEAK"}


# ----------------------------- 基础工具 -----------------------------

def load_params(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def fnum(x, nd=4):
    if x is None:
        return None
    try:
        if isinstance(x, float) and math.isnan(x):
            return None
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return round(float(x), nd)


def parse_yyyymmdd(s):
    return datetime.strptime(str(s), "%Y%m%d").date()


def dstr(d):
    if d is None:
        return None
    if isinstance(d, str):
        return d
    return d.isoformat()


def is_etf_code(ts_code, tag=""):
    if "etf" in (tag or "").lower():
        return True
    c = str(ts_code).split(".")[0]
    return c.startswith(("5", "15", "16", "18"))


# ----------------------------- 飞书发送 -----------------------------

def _resolve_webhook():
    """webhook 由宿主经 FEISHU_WEBHOOK 注入，或读宿主配置文件；绝不打印。"""
    webhook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    fpath = os.path.expanduser("~/.config/stock-monitor/feishu_webhook")
    if not webhook and os.path.exists(fpath):
        with open(fpath, "r", encoding="utf-8") as fh:
            webhook = fh.read().strip()
    if not webhook:
        raise RuntimeError("未找到 FEISHU_WEBHOOK 或 ~/.config/stock-monitor/feishu_webhook")
    return webhook


def _post_to_feishu(payload):
    webhook = _resolve_webhook()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        res = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
    code = res.get("code", res.get("StatusCode", 0))
    if code not in (0, None):
        raise RuntimeError(f"飞书机器人返回错误: {str(res)[:200]}")
    return True


def send_feishu(text):
    """发送纯文本到现役监控机器人。"""
    return _post_to_feishu(
        {"msg_type": "text", "content": {"text": text}})


def send_feishu_card(card):
    """发送 interactive 卡片。"""
    return _post_to_feishu({"msg_type": "interactive", "card": card})


# ----------------------------- 就绪检查 -----------------------------

READY_SQL = (
    "SELECT "
    "(SELECT COUNT(*) FROM cn_stock_daily_kline "
    "  WHERE date=%s AND adjust='qfq'), "
    "(SELECT COUNT(*) FROM ts_raw_daily_basic WHERE trade_date=%s), "
    "(SELECT COUNT(*) FROM ts_signal_stock WHERE trade_date=%s), "
    "(SELECT COUNT(*) FROM ts_index_daily "
    "  WHERE trade_date=%s AND ts_code='000001.SH')"
)


def readiness_counts(conn, day):
    iso = day.isoformat() if hasattr(day, "isoformat") else str(day)
    row = db.query(conn, READY_SQL, (iso, iso, iso, iso))[0]
    return {
        "stock": int(row[0] or 0),
        "basic": int(row[1] or 0),
        "signal": int(row[2] or 0),
        "index": int(row[3] or 0),
    }


def is_ready(counts, p):
    th = p.get("readiness", {})
    return (
        counts["stock"] >= int(th.get("stock_qfq_min", 4000))
        and counts["basic"] >= int(th.get("daily_basic_min", 4000))
        and counts["signal"] >= int(th.get("signal_stock_min", 500))
        and counts["index"] >= int(th.get("index_min", 1))
    )


def wait_ready(conn, day, p, attempts, interval, log=print):
    """轮询主链依赖。每次查询前 ping 重连，避免长等待被服务端断连。
    返回 (ready, counts, waits, conn)。"""
    counts = {}
    for i in range(max(1, attempts)):
        try:
            conn.ping()
            counts = readiness_counts(conn, day)
        except Exception as e:  # 连接失效则换一条
            log(f"[ready] 查询异常({e})，重建连接")
            try:
                conn.close()
            except Exception:
                pass
            conn = db.get_conn()
            counts = {"stock": 0, "basic": 0, "signal": 0, "index": 0}
        if is_ready(counts, p):
            return True, counts, i, conn
        if i < attempts - 1:
            if i == 0 or (i + 1) % 5 == 0:
                log(f"[ready] 未就绪 {counts}，{interval}s 后重试 "
                    f"({i + 1}/{attempts})")
            time.sleep(interval)
    return False, counts, attempts, conn


# ----------------------------- 数据读取 -----------------------------

def load_calendar(conn):
    rows = db.query(
        conn,
        "SELECT DISTINCT trade_date FROM ts_index_daily "
        "WHERE ts_code='000001.SH' ORDER BY trade_date")
    return [r[0] for r in rows]


def load_watchlist(conn, codes=None):
    sql = ("SELECT ts_code,name,strategy_tag,support_override,enabled,"
           "alert_level FROM cfg_watchlist WHERE enabled=1")
    args = ()
    if codes:
        ph = ",".join(["%s"] * len(codes))
        sql += f" AND ts_code IN ({ph})"
        args = tuple(codes)
    sql += " ORDER BY ts_code"
    rows = db.query(conn, sql, args)
    return [{
        "ts_code": r[0], "name": r[1], "tag": r[2],
        "override": float(r[3]) if r[3] is not None else None,
        "enabled": r[4], "alert_level": r[5],
    } for r in rows]


def load_kline(conn, code6, etf, d0, d1):
    table = "cn_etf_daily_kline" if etf else "cn_stock_daily_kline"
    sql = (f"SELECT date,open,high,low,close,volume,p_change "
           f"FROM {table} WHERE code=%s AND adjust='qfq' "
           f"AND date BETWEEN %s AND %s ORDER BY date")
    rows = db.query(conn, sql, (code6, d0, d1))
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close",
                                     "volume", "p_change"])
    df["date"] = pd.to_datetime(df["date"])
    for c in ["open", "high", "low", "close", "volume", "p_change"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def load_basic(conn, ts_code, d0, d1):
    rows = db.query(
        conn,
        "SELECT trade_date,dv_ttm,pe_ttm,total_mv,turnover_rate,volume_ratio "
        "FROM ts_raw_daily_basic "
        "WHERE ts_code=%s AND trade_date BETWEEN %s AND %s",
        (ts_code, d0, d1))
    cols = ["date", "dv_ttm", "pe_ttm", "total_mv",
            "turnover_rate", "basic_volume_ratio"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows, columns=cols)
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date")


def load_signals(conn, code6, d0, d1):
    rows = db.query(
        conn,
        "SELECT trade_date,direction,score,label FROM ts_signal_stock "
        "WHERE code=%s AND trade_date BETWEEN %s AND %s",
        (code6, d0, d1))
    sig = {}
    for td, direction, score, label in rows:
        key = dstr(td)
        cur = sig.setdefault(key, {})
        cur[direction] = (fnum(score, 2), label)
    return sig


# ----------------------------- 指标计算 -----------------------------

def build_indicators(df, p):
    sup = p["support"]
    th = p["thresholds"]

    for w in sup["daily_ma_windows"]:
        df[f"ma{w}"] = df["close"].rolling(w, min_periods=w).mean()

    df["vol_ma"] = (df["volume"].shift(1)
                    .rolling(th["volume_ma_window"],
                             min_periods=th["volume_ma_window"]).mean())

    # 股性（活跃度）时序原料：日均振幅(%)、日均换手率(%)，窗口可配
    rk = p.get("ranking", {})
    act_win = int(rk.get("window_td", 250))
    act_min = int(rk.get("min_periods", 60))
    prev_close = df["close"].shift(1)
    amp_d = (df["high"] - df["low"]) / prev_close * 100.0
    df["amp_ma"] = amp_d.rolling(act_win, min_periods=act_min).mean()
    if "turnover_rate" in df.columns:
        turn_num = pd.to_numeric(df["turnover_rate"], errors="coerce")
        df["turn_ma"] = turn_num.rolling(
            act_win, min_periods=act_min).mean()
    else:
        df["turn_ma"] = pd.NA

    bw = sup["boll_window"]
    mid = df["close"].rolling(bw, min_periods=bw).mean()
    std = df["close"].rolling(bw, min_periods=bw).std()
    df["boll_lower"] = mid - sup["boll_std"] * std

    for n in sup["low_windows"]:
        # 此前 N 日最低（不含当日），避免把当日新低当成已形成前低
        df[f"low_{n}"] = (df["low"].shift(1)
                          .rolling(n, min_periods=max(20, n // 2)).min())

    # 周线：W-FRI 分组，w_end 取该周最后一个实际交易日（节假日提前也正确）
    df["_dt"] = df["date"]
    wk = (df.resample("W-FRI", on="date")
            .agg(w_close=("close", "last"), w_end=("_dt", "max"))
            .dropna(subset=["w_close"]).reset_index(drop=True))
    df = df.drop(columns=["_dt"])
    for w in sup["weekly_ma_windows"]:
        wk[f"w_ma{w}"] = wk["w_close"].rolling(w, min_periods=w).mean()
    wk["above_w_ma60"] = (wk["w_close"] >= wk["w_ma60"]).astype("Int64")
    wk.loc[wk["w_ma60"].isna(), "above_w_ma60"] = pd.NA

    wk = wk[["w_end", "w_close", "w_ma20", "w_ma60", "above_w_ma60"]] \
        .sort_values("w_end")
    df = pd.merge_asof(df.sort_values("date"), wk,
                       left_on="date", right_on="w_end",
                       direction="backward")
    return df


# ----------------------------- 单日评估 -----------------------------

def _candidate_values(row, include_override, override):
    """返回 (主支撑[(type,price)], 全部展示 dict[type]=price)。"""
    vals = {}
    if include_override and override:
        vals["override"] = override
    vals["w_ma60"] = row.get("w_ma60")
    vals["low_120"] = row.get("low_120")
    vals["w_ma20"] = row.get("w_ma20")
    vals["d_ma60"] = row.get("ma60")
    vals["d_ma120"] = row.get("ma120")
    vals["d_ma250"] = row.get("ma250")
    vals["low_20"] = row.get("low_20")
    vals["low_60"] = row.get("low_60")
    vals["boll_lower"] = row.get("boll_lower")

    primary_types = ["override", "w_ma60", "low_120"]
    primary = []
    for t in primary_types:
        v = vals.get(t)
        if v is not None and not (isinstance(v, float) and math.isnan(v)) \
                and float(v) > 0:
            primary.append((t, float(v)))
    return primary, vals


def evaluate(df, i, cfg, trade_date, latest_td, sig_map, p):
    th = p["thresholds"]
    row = df.iloc[i]
    c = float(row["close"])
    o = float(row["open"])
    h = float(row["high"])  # noqa: F841（保留以便扩展上影线过滤）
    low = float(row["low"])
    vol = row.get("volume")
    vma = row.get("vol_ma")
    pct = row.get("p_change")

    vol_ratio = None
    try:
        if vma is not None and not pd.isna(vma) and float(vma) > 0:
            vol_ratio = float(vol) / float(vma)
    except (TypeError, ValueError):
        vol_ratio = None

    include_override = (trade_date == latest_td)
    primary, vals = _candidate_values(row, include_override, cfg["override"])

    break_ratio = 1.0 + th["break_pct"] / 100.0          # 0.98
    touch_ratio = 1.0 + th["touch_band_pct"] / 100.0     # 1.01
    near_ratio = 1.0 + th["near_pct"] / 100.0            # 1.03
    reclaim_w = int(th["reclaim_window_td"])

    prev_closes = []
    if i > 0:
        lo = max(0, i - reclaim_w)
        prev_closes = [float(x) for x in df["close"].iloc[lo:i].tolist()]

    def is_break(price):
        return (c < price * break_ratio and vol_ratio is not None
                and vol_ratio >= th["break_volume_ratio"])

    def is_reclaim(price):
        return (c >= price and
                any(pc < price * break_ratio for pc in prev_closes))

    def is_touch(price):
        long_black = (c < o and pct is not None and not pd.isna(pct)
                      and float(pct) <= -2.0 and vol_ratio is not None
                      and vol_ratio >= th["break_volume_ratio"])
        return low <= price * touch_ratio and c >= price and not long_black

    def is_near(price):
        entered = (low <= price * near_ratio) or (c <= price * near_ratio)
        return entered and c >= price * break_ratio

    state = "NONE"
    focus_type = focus_price = None
    for st, fn in [("BREAK_DOWN", is_break), ("RECLAIM", is_reclaim),
                   ("TOUCH_STABLE", is_touch), ("NEAR", is_near)]:
        hits = []
        for t, price in primary:
            try:
                if fn(price):
                    hits.append((t, price))
            except (TypeError, ValueError):
                continue
        if hits:
            t, price = min(hits, key=lambda tp: abs((c - tp[1]) / c * 100.0))
            state, focus_type, focus_price = st, t, price
            break

    above = row.get("above_w_ma60")
    above_val = None if above is None or pd.isna(above) else int(above)
    if state == "NONE" and above_val == 0:
        state = "TREND_WEAK"

    # 展示候选（合理范围：不高于现价 3% 以上、不低于现价 40%）
    display = []
    for t, v in vals.items():
        if v is None or pd.isna(v) or float(v) <= 0:
            continue
        price = float(v)
        dist = (c - price) / c * 100.0
        if -th["near_pct"] <= dist <= 60.0:
            display.append({
                "type": t,
                "price": round(price, 4),
                "dist": round(dist, 3),
                "primary": t in ("override", "w_ma60", "low_120"),
            })
    display.sort(key=lambda x: abs(x["dist"]))
    candidates = display[:8]

    # support_1：触发状态的主支撑优先；否则在精简主支撑
    # (override/w_ma60/low_120) 中取距现价最近者；主支撑缺失再退回候选。
    nearest_primary = None
    if primary:
        nearest_primary = min(
            primary, key=lambda tp: abs((c - tp[1]) / c * 100.0))

    if focus_type and focus_price:
        chosen = (focus_type, focus_price)
    elif nearest_primary:
        chosen = nearest_primary
    elif candidates:
        chosen = (candidates[0]["type"], candidates[0]["price"])
    else:
        chosen = None

    if chosen:
        t, p = chosen
        support_1 = fnum(p)
        support_1_type = t
        support_1_dist = round((c - p) / c * 100.0, 3)
    else:
        support_1 = support_1_type = support_1_dist = None

    # 详情
    detail = []
    if support_1 is not None:
        detail.append(f"收{c:.3f} 距{support_1_type}({support_1}) "
                      f"{support_1_dist:+.1f}%")
    if vol_ratio is not None:
        detail.append(f"量比{vol_ratio:.2f}")
    if above_val == 1:
        detail.append("周线在MA60上方")
    elif above_val == 0:
        detail.append("周线跌破MA60")
    dv = row.get("dv_ttm")
    if dv is not None and not pd.isna(dv):
        detail.append(f"股息率{float(dv):.2f}%")
    detail_txt = "; ".join(detail)[:512]

    # 复用共振信号（缺失留空）
    sig = sig_map.get(trade_date.isoformat() if hasattr(trade_date, "isoformat")
                      else str(trade_date), {})
    b = sig.get("bottom") or (None, None)
    t = sig.get("top") or (None, None)
    labels = [x for x in [b[1], t[1]] if x]
    res_i = b[0]
    res_s = t[0]
    res_label = "/".join(labels)[:64] if labels else None

    return {
        "trade_date": dstr(trade_date),
        "ts_code": cfg["ts_code"],
        "close_qfq": fnum(c),
        "pct_chg": fnum(row.get("p_change"), 3),
        "vol_ratio": fnum(vol_ratio, 3),
        "vol_ma_window": int(th["volume_ma_window"]),
        "dv_ttm": fnum(row.get("dv_ttm"), 4),
        "pe_ttm": fnum(row.get("pe_ttm"), 3),
        "total_mv": fnum(row.get("total_mv"), 2),
        "turn_ma250": fnum(row.get("turn_ma"), 4),
        "amp_ma250": fnum(row.get("amp_ma"), 4),
        "ma60": fnum(row.get("ma60")),
        "ma120": fnum(row.get("ma120")),
        "ma250": fnum(row.get("ma250")),
        "w_ma20": fnum(row.get("w_ma20")),
        "w_ma60": fnum(row.get("w_ma60")),
        "above_w_ma60": above_val,
        "support_1": support_1,
        "support_1_type": support_1_type,
        "support_1_dist": support_1_dist,
        "support_candidates": (json.dumps(candidates, ensure_ascii=False)
                                if candidates else None),
        "state": state,
        "state_detail": detail_txt or None,
        "resonance_i": res_i,
        "resonance_s": res_s,
        "resonance_label": res_label,
    }


# ----------------------------- 单只处理 -----------------------------

def process_one(conn, cfg, target_dates, latest_td, data_start, p):
    ts_code = cfg["ts_code"]
    code6 = ts_code.split(".")[0]
    etf = is_etf_code(ts_code, cfg.get("tag", ""))

    d0 = data_start.isoformat()
    d1 = target_dates[-1].isoformat()
    kdf = load_kline(conn, code6, etf, d0, d1)
    if kdf.empty:
        print(f"  [SKIP] {ts_code} 无 K线（{ 'ETF' if etf else '股票'}）")
        return []

    bdf = load_basic(conn, ts_code, d0, d1)
    basic_cols = ["dv_ttm", "pe_ttm", "total_mv",
                  "turnover_rate", "basic_volume_ratio"]
    if not bdf.empty:
        kdf = kdf.merge(bdf, on="date", how="left")
        kdf[basic_cols] = kdf[basic_cols].ffill()
    else:
        for c in basic_cols:
            kdf[c] = None

    kdf = build_indicators(kdf, p)
    sig_map = load_signals(conn, code6, d0, d1)

    pos = {ts: i for i, ts in enumerate(kdf["date"])}
    rows = []
    missing = 0
    for d in target_dates:
        key = pd.Timestamp(d)
        i = pos.get(key)
        if i is None:
            missing += 1
            continue
        rows.append(evaluate(kdf, i, cfg, d, latest_td, sig_map, p))
    if missing:
        print(f"  [WARN] {ts_code} {missing} 个目标日无行情（停牌/缺数）")
    return rows


# ----------------------------- 低息降噪（仅通知出口） -----------------------------

def low_yield_muted(r, p):
    """低当前股息率个股的 NEAR/TOUCH_STABLE 不单独推送。

    破位/收复/周线转弱等风险或转折态、ETF（无 dv_ttm 且为波段优先工具）不静音；
    无股息率数据时不静音，避免误杀。仅影响是否进 notify / 样例 / 周报候选，
    不影响信号写库、状态机迁移与冷却。
    """
    cfg = (p or {}).get("low_yield_filter") or {}
    if not cfg.get("enabled", False):
        return False
    muted_states = cfg.get("muted_states") or ["NEAR", "TOUCH_STABLE"]
    if r.get("state") not in muted_states:
        return False
    code6 = str(r.get("ts_code") or "").split(".")[0]
    is_etf = code6[:1] == "5" or code6.startswith(("15", "16", "18"))
    if is_etf and not cfg.get("apply_to_etf", False):
        return False
    try:
        dv = float(r.get("dv_ttm"))
    except (TypeError, ValueError):
        return False
    return dv < float(cfg.get("dv_ttm_min", 2.0))


# ----------------------------- 横截面排名 / 综合分（仅内存） -----------------------------

def enrich_cross_section(rows, p):
    """按交易日分组，计算市值/股息/股性的池内分位、名次与综合分。

    仅写入返回 dict 供排序与展示，不在 SIGNAL_COLS，故不写库、不影响回测。
    股性=近250日日均振幅与日均换手的池内分位加权；ETF 无换手时只用振幅。
    缺失的市值/股息分位按中性 0.5 处理，避免 ETF 因无估值行沉底。
    """
    if not rows:
        return rows
    rk = p.get("ranking", {}) or {}
    if not rk.get("enabled", True):
        return rows

    dw = float(rk.get("div_weight", 0.5))
    mw = float(rk.get("mv_weight", 0.2))
    aw = float(rk.get("activity_weight", 0.3))
    amp_w = float(rk.get("activity_amp_weight", 0.5))

    by_date = {}
    for r in rows:
        by_date.setdefault(r["trade_date"], []).append(r)

    for grp in by_date.values():
        dv = pd.to_numeric(pd.Series([g.get("dv_ttm") for g in grp]),
                           errors="coerce")
        mv = pd.to_numeric(pd.Series([g.get("total_mv") for g in grp]),
                           errors="coerce")
        amp = pd.to_numeric(pd.Series([g.get("amp_ma250") for g in grp]),
                            errors="coerce")
        turn = pd.to_numeric(pd.Series([g.get("turn_ma250") for g in grp]),
                             errors="coerce")

        dv_p = dv.rank(pct=True, method="average")
        mv_p = mv.rank(pct=True, method="average")
        amp_p = amp.rank(pct=True, method="average")
        turn_p = turn.rank(pct=True, method="average")

        act_list = []
        for i in range(len(grp)):
            ap, tp = amp_p.iloc[i], turn_p.iloc[i]
            if pd.notna(ap) and pd.notna(tp):
                act_list.append(amp_w * float(ap) + (1.0 - amp_w) * float(tp))
            elif pd.notna(ap):
                act_list.append(float(ap))
            elif pd.notna(tp):
                act_list.append(float(tp))
            else:
                act_list.append(None)
        act_p = pd.Series(act_list, dtype="float64")
        act_score = act_p * 100.0

        dv_rank = dv.rank(ascending=False, method="min")
        mv_rank = mv.rank(ascending=False, method="min")
        act_rank = act_score.rank(ascending=False, method="min")
        dv_n, mv_n = int(dv.notna().sum()), int(mv.notna().sum())
        act_n = int(act_score.notna().sum())

        for i, g in enumerate(grp):
            g["dv_rank"] = None if pd.isna(dv_rank.iloc[i]) else int(dv_rank.iloc[i])
            g["dv_n"] = dv_n
            g["mv_rank"] = None if pd.isna(mv_rank.iloc[i]) else int(mv_rank.iloc[i])
            g["mv_n"] = mv_n
            g["activity_rank"] = (None if pd.isna(act_rank.iloc[i])
                                  else int(act_rank.iloc[i]))
            g["activity_n"] = act_n
            g["activity_score"] = (None if pd.isna(act_score.iloc[i])
                                   else round(float(act_score.iloc[i]), 1))

            dvf = 0.5 if pd.isna(dv_p.iloc[i]) else float(dv_p.iloc[i])
            mvf = 0.5 if pd.isna(mv_p.iloc[i]) else float(mv_p.iloc[i])
            actf = 0.5 if act_p.iloc[i] is None or pd.isna(act_p.iloc[i]) \
                else float(act_p.iloc[i])
            g["composite_score"] = round(
                100.0 * (dw * dvf + mw * mvf + aw * actf), 1)
    return rows


def state_order(st, p):
    pri = p.get("state_priority") or [
        "BREAK_DOWN", "RECLAIM", "TOUCH_STABLE",
        "NEAR", "TREND_WEAK", "NONE"]
    try:
        return pri.index(st)
    except ValueError:
        return len(pri)


def sort_alert_pairs(pairs, p):
    """[(r, why)]：信号状态优先，同状态按综合分降序。"""
    return sorted(
        pairs,
        key=lambda t: (state_order(t[0].get("state"), p),
                       -(t[0].get("composite_score") or 0.0)))


def sort_alert_rows(rs, p):
    return sorted(
        rs,
        key=lambda r: (state_order(r.get("state"), p),
                       -(r.get("composite_score") or 0.0)))


def activity_band(score):
    if score is None:
        return ""
    if score >= 80:
        return "活跃"
    if score >= 60:
        return "较活跃"
    if score >= 40:
        return "中等"
    return "偏冷"


# ----------------------------- 状态机（单日） -----------------------------

def update_alert_state(conn, rows, cal, p):
    """迁移/冷却维护；v1 不发送。返回应通知列表。"""
    cool_td = int(p["thresholds"]["near_cooldown_td"])
    cal_index = {d: i for i, d in enumerate(cal)}
    notify = []

    for r in rows:
        if r["state"] not in ALERT_STATES:
            continue
        ts = r["ts_code"]
        today = datetime.strptime(r["trade_date"], "%Y-%m-%d").date()
        old = db.query(
            conn,
            "SELECT last_state,last_support_type,last_support_price,"
            "first_trigger_date,last_alert_date,near_cooldown_until,"
            "alert_count_20d FROM watch_alert_state WHERE ts_code=%s",
            (ts,))
        old = old[0] if old else None
        last_state = old[0] if old else None
        last_type = old[1] if old else None
        last_price = old[2] if old else None
        first_date = old[3] if old else today
        last_alert = old[4] if old else None
        cool_until = old[5] if old else None
        count20 = int(old[6]) if old and old[6] is not None else 0

        state = r["state"]
        stype = r["support_1_type"]
        sprice = r["support_1"]
        should = False
        reason = ""

        migrated = (last_state != state or last_type != stype or
                    (sprice is not None and last_price is not None and
                     abs(float(sprice) - float(last_price)) / float(last_price) > 0.01))

        if state in ("BREAK_DOWN", "RECLAIM", "TOUCH_STABLE"):
            if migrated:
                should, reason = True, "状态/支撑迁移"
        elif state == "NEAR":
            in_cool = False
            # 冷却以交易日序号差为准（不依赖尚未入库的未来日历日）：
            # 5 个交易日内，同一支撑 NEAR，或 NEAR/TOUCH 间来回切换，不重复提醒。
            it = cal_index.get(today)
            ia = cal_index.get(last_alert) if last_alert is not None else None
            if (it is not None and ia is not None and 0 <= it - ia < cool_td
                    and last_state in ("NEAR", "TOUCH_STABLE")
                    and (last_type == stype or last_state == "TOUCH_STABLE")):
                in_cool = True
            if not in_cool and cool_until is not None:
                cu = cool_until if hasattr(cool_until, "isoformat") else None
                if cu and today <= cu:
                    in_cool = True
            if migrated and not in_cool:
                should, reason = True, "进入接近带且冷却已过"
        elif state == "TREND_WEAK":
            if migrated:
                should, reason = True, "周线转弱迁移"

        new_cool = cool_until
        new_last_alert = last_alert
        if should:
            new_last_alert = today
            if state == "NEAR":
                idx = cal_index.get(today)
                if idx is not None and idx + cool_td < len(cal):
                    new_cool = cal[idx + cool_td]
            # 20 交易日计数（简化：上次告警在 20 日内则累加，否则重置）
            if last_alert is not None:
                la = last_alert if hasattr(last_alert, "isoformat") else None
                if la and 0 <= (cal_index.get(today, 0) - cal_index.get(la, -999)) <= 20:
                    count20 += 1
                else:
                    count20 = 1
            else:
                count20 = 1

        db.upsert(
            conn, "watch_alert_state",
            ["ts_code", "last_state", "last_support_type", "last_support_price",
             "first_trigger_date", "last_alert_date", "near_cooldown_until",
             "alert_count_20d"],
            [[ts, state, stype, sprice,
              first_date or today, new_last_alert, new_cool, count20]],
            update_cols=["last_state", "last_support_type", "last_support_price",
                         "last_alert_date", "near_cooldown_until",
                         "alert_count_20d"])

        if should:
            if low_yield_muted(r, p):
                print(f"  [low-yield-mute] {ts} {r.get('name', '')} {state} "
                      f"dv_ttm={r.get('dv_ttm')} 低息接近/企稳降噪，不推送")
            else:
                notify.append((r, reason))
    conn.commit()
    return notify


# ----------------------------- 分红 PIT 信息 -----------------------------

def _as_date(x):
    if x is None:
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    s = str(x).strip()
    if not s or s.lower() in ("none", "nan", "nat"):
        return None
    return parse_yyyymmdd(s.replace("-", "")[:8])


def load_dividends(conn, codes):
    if not codes:
        return {}
    ph = ",".join(["%s"] * len(codes))
    rows = db.query(
        conn,
        "SELECT ts_code,div_kind,period_date,ann_date,div_proc,"
        "cash_per_share,record_date,ex_date,pay_date,base_year "
        f"FROM ts_dividend WHERE ts_code IN ({ph})", tuple(codes))
    out = {}
    for r in rows:
        out.setdefault(r[0], []).append({
            "kind": r[1] or "stock",
            "period": _as_date(r[2]),
            "ann": _as_date(r[3]),
            "proc": r[4],
            "cash": fnum(r[5], 5),
            "record": _as_date(r[6]),
            "ex": _as_date(r[7]),
            "pay": _as_date(r[8]),
            "base_year": r[9],
        })
    return out


def _div_period_label(rec):
    d = rec.get("period")
    if rec.get("kind") == "fund":
        by = rec.get("base_year")
        if by and len(str(by)) == 8:
            return f"{str(by)[:4]}年度收益"
        if d:
            return f"{d.year}-{d.month:02d}收益期"
        return "基金分红"
    if d:
        if d.month == 12 and d.day >= 28:
            return f"{d.year}年度"
        if d.month == 6 and d.day == 30:
            return f"{d.year}中期"
        if d.month == 9 and d.day == 30:
            return f"{d.year}前三季度"
        if d.month == 3 and d.day == 31:
            return f"{d.year}一季度"
        return d.isoformat()
    return str(rec.get("base_year") or "")


def _div_unit(kind):
    return "份" if kind == "fund" else "股"


def dividend_info_for(recs, day, cfg):
    """返回某标的在信号日 day 的 PIT 分红摘要 dict；无信息返回 None。

    严格口径：
      - 仅使用 ann_date <= day 的公告行；
      - “已排期”只采信 div_proc=实施 且 ex_date 在未来的行
        （预案行的日期可能被数据商后验回填，不能当作当时已公告）；
      - 无在途方案时，按近 N 年已实施除息月份给“月份窗口”推测，不给具体日。
    """
    if not recs:
        return None
    lookback = int(cfg.get("lookback_years", 3))
    pending_procs = set(cfg.get(
        "pending_procs", ["预案", "股东大会通过", "预披露"]))

    vis = [r for r in recs if r["ann"] is None or r["ann"] <= day]
    if not vis:
        return None

    impl = [r for r in vis if r["proc"] == "实施"]

    def ex_or_pay(r):
        return r["ex"] or r["pay"]

    past = [r for r in impl if ex_or_pay(r) and ex_or_pay(r) <= day]
    last = max(past, key=ex_or_pay) if past else None

    future = [r for r in impl if r["ex"] and r["ex"] > day]
    sched = min(future, key=lambda r: r["ex"]) if future else None

    covered_periods = set()
    for r in (last, sched):
        if r and r.get("period"):
            covered_periods.add(r["period"])

    proposed = None
    if sched is None:
        # 最近一次已落地除息日：其之前公告的预案/股东大会/预披露均属于已结束
        # 分红期。数据商可能把同一笔分红的预案与实施挂到不同 period_date（如
        # 预案挂 0630、实施挂 0930），或未把旧预案状态翻成“实施”，仅靠 period
        # 精确匹配会漏掉，导致陈旧孤儿预案被当成“下次方案”，故再加时间下界。
        last_ex = ex_or_pay(last) if last else None
        max_age_days = int(cfg.get("proposed_max_age_days", 540))
        cand = {}
        for r in vis:
            if r["proc"] not in pending_procs:
                continue
            if not r["cash"] or float(r["cash"]) <= 0:
                continue
            ann = r.get("ann")
            # 时间下界：新一期方案的公告日应晚于上一次已实施除息日。
            # 尚未实施的本期预案，其参照是“上一期”除息日，故不会被误杀。
            if last_ex and ann and ann <= last_ex:
                continue
            # 超龄兜底：预案公告后长期（默认约18个月）无实施/排期，视为陈旧残留。
            if ann and day - ann > timedelta(days=max_age_days):
                continue
            per = r.get("period")
            if per and per in covered_periods:
                continue
            # 可见范围内该期间已有实施行（已派或已排期），不再按预案提示
            if per and any(i.get("period") == per for i in impl):
                continue
            prev = cand.get(per)
            if (prev is None or (r.get("ann") and prev.get("ann")
                                 and r["ann"] >= prev["ann"])):
                cand[per] = r
        if cand:
            proposed = max(cand.values(),
                           key=lambda r: r.get("period") or date.min)

    estimated = None
    if sched is None and proposed is None and cfg.get("estimate", True):
        cutoff = day - timedelta(days=365 * lookback)
        dates = [ex_or_pay(r) for r in past if ex_or_pay(r)]
        recent = [x for x in dates if x >= cutoff] or dates
        if recent:
            from collections import Counter
            mc = Counter(x.month for x in recent)
            y, m = day.year, day.month
            for _ in range(12):
                m += 1
                if m > 12:
                    m, y = 1, y + 1
                if m in mc:
                    estimated = {"ym": f"{y:04d}-{m:02d}",
                                 "months": sorted(mc.keys())}
                    break

    parts = []
    last_d = (last["ex"] or last["pay"]) if last else None
    if last:
        today_tag = "（今日除息）" if last.get("ex") == day else ""
        if last.get("cash") is not None:
            parts.append(
                f"上次 {last_d.isoformat()} 除息{today_tag}每"
                f"{_div_unit(last['kind'])}派 {float(last['cash']):g} 元"
                f"（{_div_period_label(last)}）")
        else:
            parts.append(
                f"上次 {last_d.isoformat()} 除息{today_tag}"
                f"（{_div_period_label(last)}）")

    next_status, next_date, next_cash, next_period = "none", None, None, None
    if sched:
        next_status = "scheduled"
        next_date = sched["ex"].isoformat()
        next_cash = sched["cash"]
        next_period = _div_period_label(sched)
        rec = (f"股权登记 {sched['record'].isoformat()}，"
               if sched.get("record") else "")
        parts.append(
            f"下次已排期 {sched['ex'].isoformat()} 除息（{rec}每"
            f"{_div_unit(sched['kind'])}派 {float(sched['cash']):g} 元，"
            f"{_div_period_label(sched)}）")
    elif proposed:
        next_status = "proposed"
        next_cash = proposed["cash"]
        next_period = _div_period_label(proposed)
        if proposed.get("ex") or proposed.get("record"):
            d2 = proposed.get("ex") or proposed.get("record")
            next_date = d2.isoformat()
            parts.append(
                f"下次{_div_period_label(proposed)}方案每"
                f"{_div_unit(proposed['kind'])}派 "
                f"{float(proposed['cash']):g} 元，拟 {d2.isoformat()} 除息"
                f"（以实施公告为准）")
        else:
            parts.append(
                f"下次{_div_period_label(proposed)}方案每"
                f"{_div_unit(proposed['kind'])}派 "
                f"{float(proposed['cash']):g} 元（{proposed['proc']}，"
                f"登记/除息日待公告）")
    elif estimated:
        next_status = "estimated"
        next_date = estimated["ym"]
        mstr = "/".join(f"{x}月" for x in estimated["months"])
        parts.append(
            f"下次暂无已公告方案；近{lookback}年多在 {mstr} 派息，"
            f"下一窗口约 {estimated['ym']}（历史月份推测，以公司公告为准）")

    if not parts:
        return None

    return {
        "last_date": last_d.isoformat() if last_d else None,
        "last_cash": fnum(last["cash"], 5) if last else None,
        "last_period": _div_period_label(last) if last else None,
        "next_status": next_status,
        "next_date": next_date,
        "next_cash": fnum(next_cash, 5) if next_cash is not None else None,
        "next_period": next_period,
        "text": "；".join(parts),
    }


def enrich_dividend(rows, div_map, cfg):
    if not cfg.get("enabled", True):
        for r in rows:
            r["dividend_info"] = None
            r["dividend_text"] = None
        return
    for r in rows:
        day = _as_date(r.get("trade_date"))
        info = None
        try:
            info = dividend_info_for(
                div_map.get(r["ts_code"], []), day, cfg)
        except Exception as e:  # 分红为增强信息，不影响主信号
            print(f"  [WARN] dividend enrich {r.get('ts_code')} {day}: {e}")
        r["dividend_info"] = json.dumps(info, ensure_ascii=False) if info else None
        r["dividend_text"] = info["text"] if info else None


# ----------------------------- 消息构造 -----------------------------

STATE_CN = {
    "BREAK_DOWN": "放量破位",
    "RECLAIM": "收复支撑",
    "TOUCH_STABLE": "触支撑企稳",
    "NEAR": "接近支撑",
    "TREND_WEAK": "周线转弱",
    "NONE": "无信号",
}


def _display_name(r):
    return f"{r['ts_code']} {r.get('name') or ''}".strip()


SUPPORT_TYPE_CN = {
    "override": "预设支撑",
    "w_ma60": "60周均线",
    "w_ma20": "20周均线",
    "low_120": "120日低点",
    "low_60": "60日低点",
    "low_20": "20日低点",
    "d_ma60": "60日均线",
    "d_ma120": "120日均线",
    "d_ma250": "250日均线(年线)",
    "boll_lower": "布林下轨",
}


def _code6(ts_code):
    return str(ts_code or "").split(".")[0]


def _is_etf_code6(code6):
    return code6[:1] == "5" or code6.startswith(("15", "16", "18"))


def _fmt_px(ts_code, x):
    nd = 3 if _is_etf_code6(_code6(ts_code)) else 2
    return f"{float(x):.{nd}f}"


def _dist_phrase(dist):
    if dist is None:
        return ""
    dist = float(dist)
    if dist >= 0:
        return f"高于支撑{dist:.1f}%"
    return f"低于支撑{abs(dist):.1f}%"


def _alert_extras(r, st):
    """量比（含基准窗口）与周线位置从句。"""
    extras = []
    vr = r.get("vol_ratio")
    if vr is not None:
        vr = float(vr)
        vw = int(r.get("vol_ma_window") or 20)
        if st == "BREAK_DOWN":
            extras.append(f"量比{vr:.2f}(前{vw}日均量)")
        elif vr < 0.9:
            extras.append(f"缩量(量比{vr:.2f},前{vw}日均量)")
        elif vr > 1.5:
            extras.append(f"放量(量比{vr:.2f},前{vw}日均量)")
        else:
            extras.append(f"量比{vr:.2f}(前{vw}日均量)")

    raw_type = r.get("support_1_type")
    above = r.get("above_w_ma60")
    if st != "TREND_WEAK" and raw_type != "w_ma60":
        if above == 0:
            extras.append("周线在60周均线下方")
        elif above == 1:
            extras.append("周线在60周均线上方")
    return extras


def _rank_suffix(rank, n):
    if rank and n:
        return f"(第{rank}/{n})"
    return ""


def _alert_metrics(r):
    """返回 [(kind, 纯文本, 数值或None)]：市值/股息率/股性 + 池内名次。"""
    out = []

    mv = r.get("total_mv")
    if mv is not None:
        try:
            yi = float(mv) / 10000.0  # Tushare total_mv 单位万元 -> 亿元
            if yi >= 10000:
                mv_txt = f"{yi / 10000:.2f}万亿"
            else:
                mv_txt = f"{yi:.0f}亿"
            mv_txt += _rank_suffix(r.get("mv_rank"), r.get("mv_n"))
            out.append(("mv", f"市值{mv_txt}", None))
        except (TypeError, ValueError):
            pass

    dv = r.get("dv_ttm")
    if dv is not None:
        try:
            dvv = float(dv)
            if dvv > 0:
                txt = f"股息率{dvv:.2f}%"
                txt += _rank_suffix(r.get("dv_rank"), r.get("dv_n"))
                out.append(("dv", txt, dvv))
        except (TypeError, ValueError):
            pass

    score = r.get("activity_score")
    if score is not None:
        band = activity_band(float(score))
        txt = f"股性{band}{float(score):.0f}分"
        txt += _rank_suffix(r.get("activity_rank"), r.get("activity_n"))
        out.append(("act", txt, float(score)))
    return out


def _alert_main_text(r, st, px, sup, pos, has_sup, raw_type, dist):
    if st == "TOUCH_STABLE" and has_sup:
        return f"回踩{sup}后企稳，现价{px}元（{pos}）"
    if st == "NEAR" and has_sup:
        return f"逼近{sup}，现价{px}元（{pos}）"
    if st == "BREAK_DOWN" and has_sup:
        return f"放量跌破{sup}，现价{px}元（{pos}）"
    if st == "RECLAIM" and has_sup:
        return f"跌破后重新站上{sup}，现价{px}元（{pos}）"
    if st == "TREND_WEAK":
        main = f"周线趋势偏弱，现价{px}元"
        if has_sup and raw_type == "w_ma60":
            d = float(dist)
            rel = f"低于60周均线{abs(d):.1f}%" if d < 0 else f"高于60周均线{d:.1f}%"
            main += f"（{rel}）"
        elif has_sup:
            main += f"，距{sup}{pos}"
        return main
    main = f"{STATE_CN.get(st, '信号')}，现价{px}元"
    if has_sup:
        main += f"，距{sup}{pos}"
    return main


def _fmt_alert(r, why=None):
    code6 = _code6(r.get("ts_code"))
    name = f"{r.get('name') or ''}({code6})".strip()
    st = r.get("state")
    close = r.get("close_qfq")
    sp = r.get("support_1")
    dist = r.get("support_1_dist")
    raw_type = r.get("support_1_type")
    stype = SUPPORT_TYPE_CN.get(raw_type, raw_type or "支撑位")
    has_sup = sp is not None and dist is not None
    px = _fmt_px(r.get("ts_code"), close) if close is not None else ""
    sup = f"【{stype} {_fmt_px(r.get('ts_code'), sp)}元】" if sp is not None else ""
    pos = _dist_phrase(dist)

    main = _alert_main_text(
        r, st, px, sup, pos, has_sup, raw_type, dist)
    extras = _alert_extras(r, st)
    metrics = _alert_metrics(r)

    line = f"· {name} {main}"
    if extras:
        line += "；" + "，".join(extras)
    if metrics:
        line += "\n     📊 " + "｜".join(t for _, t, _ in metrics)
    if r.get("dividend_text"):
        line += "\n     💰 " + r["dividend_text"]
    return line


_STATE_MD = {
    "BREAK_DOWN": ("放量破位", "green"),
    "RECLAIM": ("收复支撑", "red"),
    "TOUCH_STABLE": ("回踩企稳", "red"),
    "NEAR": ("接近支撑", "orange"),
    "TREND_WEAK": ("周线转弱", "grey"),
}


def _fmt_alert_md(r, why=None):
    """飞书卡片 lark_md 单条渲染：名称/状态/价格加粗着色，指标与分红分层。"""
    code6 = _code6(r.get("ts_code"))
    name = f"{r.get('name') or ''}({code6})".strip()
    st = r.get("state")
    close = r.get("close_qfq")
    sp = r.get("support_1")
    dist = r.get("support_1_dist")
    raw_type = r.get("support_1_type")
    stype = SUPPORT_TYPE_CN.get(raw_type, raw_type or "支撑位")

    badge_txt, badge_color = _STATE_MD.get(
        st, (STATE_CN.get(st, "信号"), "blue"))
    head = (f"**{name}** "
            f"<font color='{badge_color}'>**{badge_txt}**</font>")

    price_bits = []
    if sp is not None:
        price_bits.append(
            f"支撑 **{stype} {_fmt_px(r.get('ts_code'), sp)}元**")
    if close is not None:
        price_bits.append(f"现价 **{_fmt_px(r.get('ts_code'), close)}元**")
    if dist is not None:
        dc = "red" if float(dist) >= 0 else "green"
        price_bits.append(
            f"<font color='{dc}'>{_dist_phrase(dist)}</font>")

    lines = [head]
    if price_bits:
        lines.append("｜".join(price_bits))

    extras = _alert_extras(r, st)
    if extras:
        lines.append("<font color='grey'>" + "，".join(extras) + "</font>")

    md_metrics = []
    for kind, txt, val in _alert_metrics(r):
        if kind == "dv" and val is not None:
            if val >= 4:
                md_metrics.append(
                    f"<font color='red'>**{txt}**</font>")
            elif val < 2:
                md_metrics.append(f"<font color='grey'>{txt}</font>")
            else:
                md_metrics.append(f"**{txt}**")
        elif kind == "act" and val is not None and val >= 80:
            md_metrics.append(
                f"<font color='orange'>**{txt}**</font>")
        else:
            md_metrics.append(f"**{txt}**")
    if md_metrics:
        lines.append("📊 " + "｜".join(md_metrics))

    if r.get("dividend_text"):
        lines.append("<font color='grey'>💰 "
                     + r["dividend_text"] + "</font>")
    return "\n".join(lines)


def _summary_line(rows):
    trig = [r for r in rows if r["state"] in ALERT_STATES]
    cnt = {}
    for r in trig:
        cnt[r["state"]] = cnt.get(r["state"], 0) + 1
    return (f"扫描 {len(rows)} 只；触发 {len(trig)} 只："
            f"破位{cnt.get('BREAK_DOWN', 0)} 收复{cnt.get('RECLAIM', 0)} "
            f"企稳{cnt.get('TOUCH_STABLE', 0)} 接近{cnt.get('NEAR', 0)} "
            f"周弱{cnt.get('TREND_WEAK', 0)}")


def build_message(trade_date, rows, notify=None, weekly=False, sample=False, p=None):
    """频率 A：普通日仅在有状态迁移(notify)时返回文本，否则 None（不发）；
    weekly=True（周五）即使无迁移也返回全池速览；sample 强制渲染当日触发。
    sample/周报候选同样应用低息降噪；正式 notify 已在状态机出口过滤。"""
    notify = notify or []
    head = "🧪 [发送测试样例·非实时] 自选池支撑" if sample else "🎯 自选池支撑提醒"
    lines = [f"{head} {trade_date}", _summary_line(rows)]

    if notify:
        ordered = sort_alert_pairs(
            [(r, w) for r, w in notify if not low_yield_muted(r, p)], p)
        lines.append(f"【状态迁移 {len(ordered)} 条】")
        for r, why in ordered[:15]:
            lines.append(_fmt_alert(r, why))
        if len(ordered) > 15:
            lines.append(f"…其余 {len(ordered) - 15} 条略")
    elif sample:
        trig = [r for r in rows if r["state"] in ALERT_STATES]
        shown = [r for r in trig if not low_yield_muted(r, p)]
        muted = [r for r in trig if low_yield_muted(r, p)]
        shown = sort_alert_rows(shown, p)
        lines.append(f"【当日触发样例 {min(len(shown), 15)} 条】")
        for r in shown[:15]:
            lines.append(_fmt_alert(r))
        if len(shown) > 15:
            lines.append(f"…其余 {len(shown) - 15} 只略")
        if muted:
            names = "、".join(
                str(r.get("name") or r.get("ts_code")) for r in muted[:8])
            more = "等" if len(muted) > 8 else ""
            lines.append(
                f"🔇 低息降噪 {len(muted)} 只接近/企稳未推送"
                f"（{names}{more}）；破位/收复/周弱仍提醒")

    if weekly:
        below = [r for r in rows if r.get("above_w_ma60") == 0]
        weak = [r for r in rows if r["state"] == "TREND_WEAK"]
        lines.append(
            f"【周五全池速览】周线收于MA60下方 {len(below)} 只"
            f"（其中仅趋势弱 {len(weak)} 只，其余已计入接近/企稳/破位）")
        near = [r for r in rows
                if r.get("support_1_dist") is not None
                and not low_yield_muted(r, p)]
        near.sort(key=lambda r: abs(float(r["support_1_dist"])))
        lines.append("距主支撑最近 5 只：")
        for r in near[:5]:
            lines.append(_fmt_alert(r))

    if not notify and not weekly and not sample:
        return None
    lines.append("仅到价/破位复核研究提醒，非买卖指令。")
    return "\n".join(lines)


def format_message(trade_date, rows, notify=None, dry=False, p=None):
    tag = "[DRY-RUN 未写库]" if dry else "[未推送]"
    txt = build_message(trade_date, rows, notify=notify, weekly=True, p=p) or ""
    return txt + f"\n{tag}"


CARD_FOOTER = ("仅到价/破位复核研究提醒，非买卖指令。"
               "括号为池内名次/样本数；市值、股息率仅个股，ETF 以振幅计股性。")


def _md_div(content):
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _md_hr():
    return {"tag": "hr"}


def build_card(trade_date, rows, notify=None, weekly=False,
               sample=False, p=None):
    """飞书 interactive 卡片；无内容（普通日无迁移且非周报/样例）返回 None。"""
    notify = notify or []
    is_sample = bool(sample)
    head = ("🧪 发送测试样例·非实时｜自选池支撑" if is_sample
            else "🎯 自选池支撑提醒")
    title = f"{head} {trade_date}"

    elements = [_md_div(_summary_line(rows))]
    has_body = False
    header_tpl = "blue"

    if notify:
        ordered = sort_alert_pairs(
            [(r, w) for r, w in notify if not low_yield_muted(r, p)], p)
        if ordered:
            has_body = True
            if any(r.get("state") == "BREAK_DOWN" for r, _ in ordered):
                header_tpl = "red"
            elements.append(_md_hr())
            elements.append(_md_div(
                f"**状态迁移 {len(ordered)} 条**"
                "<font color='grey'>（信号优先级 + 股息/市值/股性综合排序）</font>"))
            for r, why in ordered[:15]:
                elements.append(_md_div(_fmt_alert_md(r, why)))
            if len(ordered) > 15:
                elements.append(_md_div(
                    f"<font color='grey'>…其余 {len(ordered) - 15} 条略</font>"))

    elif is_sample:
        trig = [r for r in rows if r["state"] in ALERT_STATES]
        shown = sort_alert_rows(
            [r for r in trig if not low_yield_muted(r, p)], p)
        muted = [r for r in trig if low_yield_muted(r, p)]
        has_body = True
        header_tpl = "orange"
        elements.append(_md_hr())
        elements.append(_md_div(f"**当日触发样例 {min(len(shown), 15)} 条**"))
        for r in shown[:15]:
            elements.append(_md_div(_fmt_alert_md(r)))
        if len(shown) > 15:
            elements.append(_md_div(
                f"<font color='grey'>…其余 {len(shown) - 15} 只略</font>"))
        if muted:
            names = "、".join(
                str(r.get("name") or r.get("ts_code")) for r in muted[:8])
            more = "等" if len(muted) > 8 else ""
            elements.append(_md_div(
                f"<font color='grey'>🔇 低息降噪 {len(muted)} 只接近/企稳未推送"
                f"（{names}{more}）；破位/收复/周弱仍提醒</font>"))

    if weekly:
        below = [r for r in rows if r.get("above_w_ma60") == 0]
        weak = [r for r in rows if r["state"] == "TREND_WEAK"]
        near = [r for r in rows
                if r.get("support_1_dist") is not None
                and not low_yield_muted(r, p)]
        near.sort(key=lambda r: abs(float(r["support_1_dist"])))
        elements.append(_md_hr())
        elements.append(_md_div(
            f"**周五全池速览**：周线收于60周均线下方 **{len(below)}** 只"
            f"（其中趋势弱 {len(weak)} 只）"))
        elements.append(_md_div("距主支撑最近 5 只："))
        for r in near[:5]:
            elements.append(_md_div(_fmt_alert_md(r)))
        has_body = True

    if not has_body:
        return None

    elements.append(_md_hr())
    elements.append({
        "tag": "note",
        "elements": [{"tag": "lark_md", "content":
                      f"<font color='grey'>{CARD_FOOTER}</font>"}]
    })

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": header_tpl,
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }


# ----------------------------- 主流程 -----------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="单日 YYYYMMDD")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--days", type=int,
                    help="以 --end(默认最新日) 为终点向前 N 个交易日作为回补区间")
    ap.add_argument("--codes", help="逗号分隔，仅跑这些 ts_code")
    ap.add_argument("--params", default=DEFAULT_PARAMS)
    ap.add_argument("--dry-run", action="store_true", help="只计算打印，不写任何表")
    ap.add_argument("--send", action="store_true", help="真实发送飞书（默认只打印不发送）")
    ap.add_argument("--no-send", action="store_true", help="强制不发送（最高优先级）")
    ap.add_argument("--no-state", action="store_true", help="不维护 watch_alert_state")
    ap.add_argument("--weekly", action="store_true", help="附加全池速览（周五按参数自动开启）")
    ap.add_argument("--wait-ready", action="store_true", help="盘后轮询等待主链依赖就绪")
    ap.add_argument("--ready-attempts", type=int, default=None)
    ap.add_argument("--ready-interval", type=int, default=None)
    ap.add_argument("--check-ready", action="store_true", help="只检查一次就绪状态后退出")
    ap.add_argument("--send-test", action="store_true", help="发送一条飞书通路测试消息后退出")
    ap.add_argument("--send-sample",
                    help="计算指定日 YYYYMMDD 并发送渲染样例（不写信号/状态），配合 --send")
    args = ap.parse_args()

    if args.send_test:
        send_feishu("✅ P2 自选池支撑扫描：飞书机器人通路测试成功（2026-11-30）。本条为测试消息。")
        print("send-test OK")
        return RC_OK

    p = load_params(args.params)
    conn = db.get_conn()
    try:
        cal = load_calendar(conn)
        if not cal:
            raise SystemExit("交易日历为空（ts_index_daily 000001.SH）")
        latest = cal[-1]

        if args.send_sample:
            args.date = args.send_sample
        if args.date:
            start = end = parse_yyyymmdd(args.date)
        elif args.start:
            start = parse_yyyymmdd(args.start)
            end = parse_yyyymmdd(args.end) if args.end else latest
        elif args.days:
            end = parse_yyyymmdd(args.end) if args.end else latest
            if end not in cal:
                raise SystemExit(f"--end {end} 不在交易日历")
            ei = cal.index(end)
            start = cal[max(0, ei - args.days + 1)]
        else:
            start = end = latest

        target_dates = [d for d in cal if start <= d <= end]
        if not target_dates:
            msg = f"区间 {start}~{end} 无交易日（可能为节假日）"
            if args.wait_ready or args.check_ready:
                print(msg + "；cron 门控静默退出 rc=3")
                return RC_NON_TRADING
            raise SystemExit(msg)
        is_backfill = start != end
        data_start = start - timedelta(days=730)

        # 交易日就绪检查/等待（仅单日；cron 盘后场景）。ETF 不阻塞，缺则该标的跳过。
        if not is_backfill and (args.wait_ready or args.check_ready):
            day_d = target_dates[-1]
            if args.check_ready and not args.wait_ready:
                counts = readiness_counts(conn, day_d)
                ok = is_ready(counts, p)
                print(f"READY {day_d.isoformat()} {counts} -> {ok}")
                return RC_OK if ok else RC_NOT_READY
            attempts = (args.ready_attempts
                        or int(p.get("readiness", {}).get("attempts", 30)))
            interval = (args.ready_interval
                         or int(p.get("readiness", {}).get("interval_sec", 120)))
            ok, counts, waits, conn = wait_ready(
                conn, day_d, p, attempts, interval)
            if not ok:
                print(f"[timeout] {day_d} 主链依赖仍未就绪 {counts}，rc=5")
                return RC_NOT_READY
            print(f"[ready] {day_d} 依赖就绪（等待 {waits} 轮）{counts}")

        codes = None
        if args.codes:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        watch = load_watchlist(conn, codes)
        if not watch:
            raise SystemExit("cfg_watchlist 无启用标的（或 --codes 不匹配）")

        print(f"参数版本 {p.get('version')}；目标 {target_dates[0]}~"
              f"{target_dates[-1]} 共 {len(target_dates)} 个交易日；"
              f"标的 {len(watch)} 只；backfill={is_backfill} dry={args.dry_run}")

        all_rows = []
        for cfg in watch:
            rows = process_one(conn, cfg, target_dates, latest,
                               data_start, p)
            all_rows.extend(rows)

        name_map = {c["ts_code"]: c["name"] for c in watch}
        for r in all_rows:
            r["name"] = name_map.get(r["ts_code"], "")

        div_cfg = p.get("dividend", {})
        if div_cfg.get("enabled", True):
            div_map = load_dividends(conn, [c["ts_code"] for c in watch])
            enrich_dividend(all_rows, div_map, div_cfg)
        else:
            enrich_dividend(all_rows, {}, {"enabled": False})

        enrich_cross_section(all_rows, p)

        print(f"计算完成：{len(all_rows)} 行（标的×交易日）")
        dist = {}
        for r in all_rows:
            dist[r["state"]] = dist.get(r["state"], 0) + 1
        print("状态分布：", json.dumps(dist, ensure_ascii=False))

        if args.dry_run:
            if is_backfill:
                show_dates = {target_dates[-1].isoformat()}
            else:
                show_dates = {d.isoformat() for d in target_dates}
            for r in all_rows:
                if r["trade_date"] not in show_dates:
                    continue
                print(f"  {r['ts_code']} {r['trade_date']} "
                      f"close={r['close_qfq']} pct={r['pct_chg']} "
                      f"state={r['state']} s1={r['support_1_type']} "
                      f"{r['support_1']} dist={r['support_1_dist']}% "
                      f"dv={r['dv_ttm']} pe={r['pe_ttm']} "
                      f"res=({r['resonance_i']},{r['resonance_s']},"
                      f"{r['resonance_label']})")
                print(f"      cand={r['support_candidates']}")
                print(f"      {r['state_detail']}")
                if r.get("dividend_text"):
                    print(f"      息: {r['dividend_text']}")
            last_day = target_dates[-1].isoformat()
            last_rows = [r for r in all_rows if r["trade_date"] == last_day]
            print(format_message(last_day, last_rows, dry=True, p=p))
            if is_backfill:
                print("DRY-RUN 区间回补：未写库（上面仅打印末日明细）。")
            return RC_OK

        # 发送样例：只渲染/发送，不写信号与状态（上线验收用）
        if args.send_sample:
            sd = target_dates[-1].isoformat()
            sample_txt = build_message(sd, all_rows, sample=True, p=p)
            do_send = ((args.send or os.environ.get("WATCH_SEND") == "1")
                       and not args.no_send)
            if do_send:
                card = build_card(sd, all_rows, sample=True, p=p)
                if card is not None:
                    send_feishu_card(card)
                else:
                    send_feishu(sample_txt)
                print(f"[feishu] sample 卡片已发送 {sd}")
            else:
                print(sample_txt)
                print("[sample] 未加 --send，仅打印。")
            return RC_OK

        # 写信号
        if all_rows:
            update_cols = [c for c in SIGNAL_COLS
                           if c not in ("trade_date", "ts_code")]
            n = db.upsert(conn, "watch_signal_daily", SIGNAL_COLS,
                          [[r[c] for c in SIGNAL_COLS] for r in all_rows],
                          update_cols=update_cols)
            conn.commit()
            print(f"watch_signal_daily upsert 影响行数 {n}")

        # 状态机：仅单日、非回补、未显式关闭
        if is_backfill or args.no_state:
            print("回补/--no-state：不维护 watch_alert_state、不推送。")
            return RC_OK

        notify = update_alert_state(conn, all_rows, cal, p)
        td_iso = target_dates[-1].isoformat()
        is_friday = target_dates[-1].weekday() == 4
        weekly = bool(args.weekly) or (
            is_friday and p.get("notify", {}).get("friday_full_table", True))
        text = build_message(td_iso, all_rows, notify=notify, weekly=weekly, p=p)

        # 真实发送授权：CLI --send / WATCH_SEND=1 / params.send_enabled；--no-send 一票否决
        do_send = (args.send
                   or os.environ.get("WATCH_SEND") == "1"
                   or p.get("notify", {}).get("send_enabled") is True)
        if args.no_send:
            do_send = False

        if not text:
            print(f"{td_iso} 无状态迁移且非周五周报，不发送（notify={len(notify)}）。")
            return RC_OK

        if do_send:
            card = build_card(td_iso, all_rows, notify=notify,
                              weekly=weekly, p=p)
            if card is not None:
                send_feishu_card(card)
            else:
                send_feishu(text)
            print(f"[feishu] 已发送 {td_iso}：迁移 {len(notify)} 条，weekly={weekly}")
        else:
            print(text)
            print(f"[no-send] 未实际发送（notify={len(notify)}, weekly={weekly}）；"
                  f"cron 由 --send 或 WATCH_SEND=1 开启。")
        return RC_OK
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
