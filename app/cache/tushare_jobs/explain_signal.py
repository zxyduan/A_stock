#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""explain_signal.py — 生产信号只读解释 / 对账器（v1.1 §7，阶段 1）。

边界（严格遵守 §7）：
  * 连接后立即 SET SESSION TRANSACTION READ ONLY；全程只有 SELECT，不建表/不写库/不写文件；
    --json 仅输出到 stdout；不打印密码、token、webhook。
  * 不复制 S1–S6 判定与评分逻辑：import 生产 signal_stock / signal_score / signal_config，
    通过包装 signal_score.score_layer 截获生产真实入参 hit/valid 与返回
    (score, coverage, label, hit_flags)。本脚本读取状态对象派生的数值仅用于“展示”，
    绝不参与命中或分数计算，因此不存在第二判定引擎漂移。
  * 对账闸门：对“当日 PIT 在核心池、且引擎应产出”的方向，重算值与 ts_signal_stock
    库内值比较：score/coverage 容差 1e-6，label/hit_flags 精确一致；不一致记 DRIFT，
    本脚本只报告，不覆盖任何库内结论。

用法（生产容器 /data/InStock/instock/cache/tushare_jobs）：
  python3 explain_signal.py --date 20261127 --codes 300750,300308,300502,688256
  python3 explain_signal.py --date 20261127 --codes 300750 --json
  python3 explain_signal.py --audit-days 20 --per-day 20      # 20 日 x 每日约20只
  python3 explain_signal.py --audit-days 20 --per-day 20 --json

说明：
  * 状态须从该股票上市起连续喂入；本脚本按 ts_code 取 <= 目标日全部行情逐日 process。
  * 跌停日引擎不产出 bottom（top 仍产出）；非 PIT 核心池日生产不写任何行。
  * 新股（上市未满 1 年）/停牌（当日无行情）通常无库内行，归类 NOT_IN_POOL / NO_BAR，
    属于“按口径缺失”，不是 DRIFT。
"""
import argparse
import datetime as dt
import json
from bisect import bisect_left
from collections import defaultdict

import db
import build_resonance as br
import signal_config as cfg
import signal_score as score_mod
import signal_stock as ss

EPS = 1e-6
DIRECTIONS = ("bottom", "top")

# 共振层单日上下文缓存：date -> (mkt, ind)，避免批量审计重复全量载入
_DAY_CTX = {}


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def to_date(x):
    if isinstance(x, dt.datetime):
        return x.date()
    if isinstance(x, dt.date):
        return x
    return dt.datetime.strptime(str(x)[:10], "%Y-%m-%d").date()


def iso(x):
    return to_date(x).strftime("%Y-%m-%d")


def parse_d(s):
    if not s:
        return None
    s = str(s).strip()
    if len(s) == 8 and s.isdigit():
        return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()


def fnum(x, nd=4):
    if x is None:
        return None
    try:
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def safe(fn):
    try:
        return fn()
    except Exception:
        return None


def rolling_return_last(rr):
    q = getattr(rr, "_q", None)
    if not q or len(q) < rr.period + 1 or not q[0]:
        return None
    return q[-1] / q[0] - 1.0


def rolling_mean_last(rm):
    q = getattr(rm, "_q", None)
    if not q or len(q) < rm.window:
        return None
    return rm._sum / rm.window


def expanding_q(eq, value):
    """与 ExpandingQuantile.update 同口径的“当前值分位”，仅用于展示。"""
    if value is None or getattr(eq, "_n", 0) < eq.min_samples or eq._n <= 1:
        return None
    left = bisect_left(eq._sorted, value)  # 已含当前值；对重复值等于插入前 left
    m = eq._n - 1
    return left / m if m > 0 else 0.0


# ---------------------------------------------------------------------------
# 只读连接与基础数据
# ---------------------------------------------------------------------------
def open_ro_conn():
    conn = db.get_conn()
    try:
        conn.rollback()
    except Exception:
        pass
    cur = conn.cursor()
    cur.execute("SET SESSION TRANSACTION READ ONLY")
    cur.close()
    return conn


def resolve_code(conn, code):
    rows = db.query(
        conn,
        """SELECT ts_code, name, industry, list_date FROM ts_stock_basic
           WHERE ts_code LIKE %s ORDER BY ts_code LIMIT 1""",
        (code + ".%",))
    if not rows:
        return None
    ts_code, name, industry, list_date = rows[0]
    return {"ts_code": ts_code, "code": code, "name": name,
            "industry": industry, "list_date": list_date}


BAR_SQL = """SELECT d.ts_code, d.trade_date, d.open, d.close, d.pct_chg, d.vol,
   a.adj_factor, b.pe_ttm, b.pb, mf.net_mf_amount, l.down_limit,
   sb.name, sb.industry, sb.list_date
FROM ts_raw_daily d
LEFT JOIN ts_adj_factor a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
LEFT JOIN ts_raw_daily_basic b ON b.ts_code=d.ts_code AND b.trade_date=d.trade_date
LEFT JOIN ts_raw_moneyflow mf ON mf.ts_code=d.ts_code AND mf.trade_date=d.trade_date
LEFT JOIN ts_stk_limit l ON l.ts_code=d.ts_code AND l.trade_date=d.trade_date
JOIN ts_stock_basic sb ON sb.ts_code=d.ts_code
WHERE d.ts_code=%s AND d.trade_date<=%s
ORDER BY d.trade_date"""


def fetch_bars(conn, ts_code, end_d):
    return db.query(conn, BAR_SQL, (ts_code, iso(end_d)))


def in_core_pool(conn, code, day_d):
    rows = db.query(
        conn,
        "SELECT 1 FROM ts_core_pool_daily WHERE trade_date=%s AND code=%s LIMIT 1",
        (iso(day_d), code))
    return bool(rows)


def db_signal_rows(conn, code, day_d):
    rows = db.query(
        conn,
        """SELECT direction, score, coverage, label, hit_flags
           FROM ts_signal_stock WHERE trade_date=%s AND code=%s""",
        (iso(day_d), code))
    out = {}
    for direction, score, cov, label, flags in rows:
        out[str(direction)] = {
            "score": fnum(score, 6), "coverage": fnum(cov, 6),
            "label": label, "hit_flags": flags or ""}
    return out


# ---------------------------------------------------------------------------
# 回放 + 截获生产判定
# ---------------------------------------------------------------------------
def replay_until(bars, bench, target_d, capture_dates=None):
    """逐日喂 StockState；返回 {date: 捕获结果}。

    每个捕获日：row / out(生产 process 返回行) / calls(bottom,top 的 hit,valid,res) /
    metrics(展示派生) / limit_down。
    capture_dates 为 None 时只捕获 target_d。
    """
    want = None
    if capture_dates is not None:
        want = set(to_date(x) for x in capture_dates)
    target_d = to_date(target_d)

    calls = []
    orig_score_layer = score_mod.score_layer

    def capturing(hit, valid, dimensions_cfg):
        res = orig_score_layer(hit, valid, dimensions_cfg)
        calls.append({"hit": dict(hit), "valid": dict(valid), "res": res})
        return res

    score_mod.score_layer = capturing
    captured = {}
    state = ss.StockState()
    try:
        for row in bars:
            day = to_date(row[1])
            calls.clear()
            out = state.process(row, bench)
            is_target = (day == target_d) if want is None else (day in want)
            if is_target:
                factor = row[6]
                raw_close, down_limit = row[3], row[10]
                hfq_close = raw_close * factor if factor else None
                limit_down = bool(
                    down_limit is not None and hfq_close is not None
                    and raw_close is not None and raw_close <= down_limit + 0.001)
                # process 固定先 bottom 后 top（跌停时 bottom 仅不 append，评分仍计算）
                cap_b = calls[0] if len(calls) >= 1 else None
                cap_t = calls[1] if len(calls) >= 2 else None
                captured[day] = {
                    "row": row, "out": out, "limit_down": limit_down,
                    "bottom_call": cap_b, "top_call": cap_t,
                    "metrics": derive_metrics(state, row, bench),
                }
            if want is None and day == target_d:
                break
    finally:
        score_mod.score_layer = orig_score_layer
    return captured


def derive_metrics(state, row, bench):
    (_ts, td, raw_open, raw_close, pct_chg, vol, factor,
     pe, pb, net_mf, down_limit, name, industry, list_date) = row
    ind_r5, ind_r20, ind_mpe = bench
    hfq_close = raw_close * factor if factor else None
    hfq_open = raw_open * factor if factor else None
    prev = getattr(state, "prev", {}) or {}
    q_pe = expanding_q(state.eq_pe, pe if (pe and pe > 0) else None)
    q_pb = expanding_q(state.eq_pb, pb if (not (pe and pe > 0)) else None)
    return {
        "close_raw": fnum(raw_close, 4), "open_raw": fnum(raw_open, 4),
        "hfq_close": fnum(hfq_close, 4), "hfq_open": fnum(hfq_open, 4),
        "pct_chg": fnum(pct_chg, 3), "vol": fnum(vol, 1),
        "pe_ttm": fnum(pe, 3), "pb": fnum(pb, 3),
        "q_pe": fnum(q_pe, 4), "q_pb": fnum(q_pb, 4),
        "net_mf": fnum(net_mf, 2), "down_limit": fnum(down_limit, 3),
        "ind": industry,
        "ind_r5": fnum(ind_r5.get((industry, td)), 5),
        "ind_r20": fnum(ind_r20.get((industry, td)), 5),
        "ind_mpe": fnum(ind_mpe.get((industry, td)), 3),
        "r5": fnum(rolling_return_last(state.ret5), 5),
        "r20": fnum(rolling_return_last(state.ret20), 5),
        "ma20": fnum(prev.get("m20"), 4), "ma60": fnum(prev.get("m60"), 4),
        "ma250": fnum(safe(lambda: rolling_mean_last(state.ma250)), 4),
        "vol_ma20": fnum(safe(lambda: rolling_mean_last(state.vol_ma)), 1),
        "rsi6": fnum(prev.get("rsi"), 2),
        "dif": fnum(prev.get("dif"), 4), "dea": fnum(prev.get("dea"), 4),
        "macd_hist": fnum(prev.get("hist"), 4),
        "boll_mid": fnum(prev.get("mid"), 4), "boll_lower": fnum(prev.get("lower"), 4),
        "mf5_cum": fnum(prev.get("cum"), 2),
    }


# ---------------------------------------------------------------------------
# 对账
# ---------------------------------------------------------------------------
def res_to_dict(call):
    if not call:
        return None
    score, cov, label, flags = call["res"]
    return {"score": fnum(score, 6), "coverage": fnum(cov, 6),
            "label": label, "hit_flags": flags or "",
            "hit": call["hit"], "valid": call["valid"]}


def compare_num(a, b):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= EPS


def reconcile(day_d, code, in_pool, limit_down, out_rows, calls, db_rows):
    """返回每个 direction 的检查结果列表。"""
    out_map = {}
    for r in out_rows:
        # [td, code, direction, score, coverage, label, hit_flags]
        out_map[str(r[2])] = {
            "score": fnum(r[3], 6), "coverage": fnum(r[4], 6),
            "label": r[5], "hit_flags": r[6] or ""}
    call_map = {"bottom": calls.get("bottom_call"), "top": calls.get("top_call")}

    checks = []
    for direction in DIRECTIONS:
        produced = direction in out_map
        replay = out_map.get(direction)
        if replay is None and call_map[direction] is not None:
            replay = res_to_dict(call_map[direction])
        dbv = db_rows.get(direction)

        if not in_pool:
            status = "OK_NOT_IN_POOL" if dbv is None else "DRIFT_DB_ROW_WHILE_NOT_POOL"
            expected_in_db = False
        elif direction == "bottom" and limit_down:
            # 跌停日引擎不 append bottom
            if dbv is None:
                status = "OK_LIMIT_DOWN_SUPPRESSED"
            else:
                status = "DRIFT_BOTTOM_PRESENT_ON_LIMIT_DOWN"
            expected_in_db = False
        else:
            expected_in_db = True
            if not produced:
                status = "DRIFT_NOT_PRODUCED"
            elif dbv is None:
                status = "DRIFT_MISSING_DB_ROW"
            else:
                diffs = []
                if not compare_num(replay["score"], dbv["score"]):
                    diffs.append("score %s!=%s" % (replay["score"], dbv["score"]))
                if not compare_num(replay["coverage"], dbv["coverage"]):
                    diffs.append("coverage %s!=%s" % (replay["coverage"], dbv["coverage"]))
                if replay["label"] != dbv["label"]:
                    diffs.append("label %r!=%r" % (replay["label"], dbv["label"]))
                if replay["hit_flags"] != dbv["hit_flags"]:
                    diffs.append("flags %r!=%r" % (replay["hit_flags"], dbv["hit_flags"]))
                status = "MATCH" if not diffs else "DRIFT_VALUE"
                if diffs:
                    replay = dict(replay)
                    replay["_diffs"] = diffs

        checks.append({
            "direction": direction, "status": status,
            "expected_in_db": expected_in_db,
            "replay": replay, "db": dbv,
        })
    return checks


# ---------------------------------------------------------------------------
# 结果层（三层共振 M/I/S/R/C/agree/封顶链），复用 build_resonance.evaluate
# ---------------------------------------------------------------------------
def day_context(conn, day_d):
    key = iso(day_d)
    if key not in _DAY_CTX:
        mkt = br.load_market(conn, key)
        ind = br.load_industry(conn, key)
        _DAY_CTX[key] = (mkt, ind)
    return _DAY_CTX[key]


def db_resonance_row(conn, code, day_d):
    cols = ["mkt_bottom", "ind_bottom", "stk_bottom", "bottom_score",
            "bottom_coverage", "bottom_label", "bottom_agree",
            "bottom_confidence", "flags",
            "mkt_top", "ind_top", "stk_top", "top_score", "top_coverage",
            "top_label", "top_agree", "top_confidence"]
    rows = db.query(
        conn,
        """SELECT mkt_bottom,ind_bottom,stk_bottom,bottom_score,bottom_coverage,
                  bottom_label,bottom_agree,bottom_confidence,flags,
                  mkt_top,ind_top,stk_top,top_score,top_coverage,top_label,
                  top_agree,top_confidence
           FROM ts_resonance_daily WHERE trade_date=%s AND code=%s""",
        (iso(day_d), code))
    if not rows:
        return None
    return dict(zip(cols, rows[0]))


def reverse_market_indices(conn, day_d, rev_direction):
    """conflict 时列出反向方向 score>=50 的宽基指数（中位数之上的反向共识来源）。"""
    rows = db.query(
        conn,
        """SELECT index_code, score, coverage, hit_flags FROM ts_signal_market
           WHERE trade_date=%s AND direction=%s AND score>=50
           ORDER BY score DESC, index_code""",
        (iso(day_d), rev_direction))
    return [{"index": c, "score": fnum(s, 2), "coverage": fnum(cov, 3),
             "hit_flags": hf or ""} for c, s, cov, hf in rows]


def _cap_chain_and_gaps(ev):
    """按 build_resonance.evaluate 的同序规则，解释封顶原因与升档缺口（仅文案）。"""
    chain, gaps = [], []
    M, I, S, R, C = ev["M"], ev["I"], ev["S"], ev["R"], ev["C"]
    if M is None:
        chain.append("缺大盘层 M")
    if I is None:
        chain.append("缺行业层 I")
    if S is None:
        chain.append("缺个股层 S")
    if C is not None and C < cfg.COVERAGE_MIN:
        chain.append("覆盖率 C=%.2f<%.2f，证据不足" % (C, cfg.COVERAGE_MIN))
    if ev.get("env_flag") == "conflict":
        chain.append("反向共识冲突 conflict（反向层中位数≥50，H2 优先封顶）")
    elif ev.get("env_flag") == "headwind":
        chain.append("同向逆风 headwind（同向 M<30）")
    if ev.get("internal_mixed"):
        chain.append("个股内部多空并存 internal_mixed（bottom/top 均≥50，H3）")
    if C is not None and cfg.COVERAGE_MIN <= C < cfg.COVERAGE_FULL:
        chain.append("中覆盖 C=%.2f<%.2f，关注封顶为观察" % (C, cfg.COVERAGE_FULL))

    three_pass = (M is not None and I is not None and S is not None
                  and M >= 50 and I >= 50 and S >= 50)
    if not three_pass:
        weak = [n for n, v in (("M", M), ("I", I), ("S", S))
                if v is None or v < 50]
        gaps.append("三层未全部≥50，短板：%s" % ",".join(weak))
    if R is None or R < cfg.SCORE_WATCH:
        gaps.append("加权 R=%s 未达关注线 %.0f"
                    % ("None" if R is None else "%.1f" % R, cfg.SCORE_WATCH))
    capped = (M is None or I is None or S is None or ev.get("env_flag") is not None
              or ev.get("internal_mixed") or (C is not None and C < cfg.COVERAGE_FULL))
    if capped:
        gaps.append("存在封顶项（缺层/环境/多空/中覆盖），即使 R≥70 也只能到观察")
    if C is not None and C >= cfg.COVERAGE_FULL and ev.get("agree") is not None \
            and ev["agree"] < 0.75:
        gaps.append("agree=%.2f<0.75，置信度不为高（不影响标签）" % ev["agree"])
    return chain, gaps


def explain_resonance(conn, day_d, industry, s_db):
    """s_db: db_signal_rows 的结果（生产共振以已落库个股信号为输入）。"""
    mkt, ind = day_context(conn, day_d)
    ind_rec = ind.get((industry, day_d))
    sb, st = s_db.get("bottom"), s_db.get("top")
    mixed = bool(sb and st and sb.get("score") is not None and st.get("score") is not None
                 and sb["score"] >= 50 and st["score"] >= 50)

    evals = {}
    for d in DIRECTIONS:
        rev = "top" if d == "bottom" else "bottom"
        sv = s_db.get(d)
        s_row = (sv["score"], sv["coverage"], sv["hit_flags"]) if sv else None
        if ind_rec:
            i_row = (ind_rec[0], ind_rec[1], ind_rec[2]) if d == "bottom" \
                else (ind_rec[3], ind_rec[4], ind_rec[5])
        else:
            i_row = None
        ev = br.evaluate(d, s_row, i_row,
                         mkt.get(d, {}).get(day_d),
                         mkt.get(rev, {}).get(day_d), mixed)
        ev["internal_mixed"] = mixed
        chain, gaps = _cap_chain_and_gaps(ev)
        ev["chain"] = chain
        ev["gaps"] = gaps
        if ev.get("env_flag") == "conflict":
            ev["reverse_indices"] = reverse_market_indices(conn, day_d, rev)
        evals[d] = ev

    return {"eval": evals, "internal_mixed": mixed, "ind_rec": ind_rec}


def compare_resonance(conn, code, day_d, industry, s_db):
    """复算共振并与 ts_resonance_daily 对账，返回 (payload, checks)。"""
    payload = explain_resonance(conn, day_d, industry, s_db)
    evals = payload["eval"]
    dbrow = db_resonance_row(conn, code, day_d)
    payload["db"] = dbrow
    checks = []

    col_map = {
        "bottom": [("M", "mkt_bottom"), ("I", "ind_bottom"), ("S", "stk_bottom"),
                   ("R", "bottom_score"), ("C", "bottom_coverage"),
                   ("label", "bottom_label"), ("agree", "bottom_agree"),
                   ("confidence", "bottom_confidence")],
        "top": [("M", "mkt_top"), ("I", "ind_top"), ("S", "stk_top"),
                ("R", "top_score"), ("C", "top_coverage"),
                ("label", "top_label"), ("agree", "top_agree"),
                ("confidence", "top_confidence")],
    }

    if dbrow is None:
        # 有个股落库行（非跌停至少 top）就应有共振行
        checks.append({"direction": "resonance",
                       "status": "DRIFT_MISSING_RESONANCE_ROW",
                       "replay": {d: evals[d] for d in DIRECTIONS}, "db": None})
        return payload, checks

    for d in DIRECTIONS:
        ev = evals[d]
        diffs = []
        for ek, col in col_map[d]:
            rv, dv = ev.get(ek), dbrow.get(col)
            if ek in ("label", "confidence"):
                if rv != dv:
                    diffs.append("%s %r!=%r" % (ek, rv, dv))
            elif not compare_num(rv, dv):
                diffs.append("%s %s!=%s" % (ek, fnum(rv, 6), fnum(dv, 6)))
        flags = dbrow.get("flags") or ""
        prefix = "b" if d == "bottom" else "t"
        if ev.get("env_flag"):
            token = "%s_%s" % (prefix, ev["env_flag"])
            if token not in flags.split(","):
                diffs.append("flags 缺少 %s（db=%r）" % (token, flags))
        if d == "bottom" and payload["internal_mixed"] \
                and "internal_mixed" not in flags.split(","):
            diffs.append("flags 缺少 internal_mixed（db=%r）" % flags)
        checks.append({
            "direction": "res:" + d,
            "status": "MATCH" if not diffs else "DRIFT_VALUE",
            "diffs": diffs,
            "replay": {k: fnum(ev.get(k), 6) if isinstance(ev.get(k), float)
                       else ev.get(k) for k in
                       ("M", "I", "S", "R", "C", "label", "agree",
                        "confidence", "env_flag")},
            "db": {ek: dbrow.get(c) for ek, c in col_map[d]},
        })
    return payload, checks


def explain_one(conn, bench, code, day_d):
    info = resolve_code(conn, code)
    if info is None:
        return {"code": code, "date": iso(day_d), "error": "CODE_NOT_FOUND"}
    bars = fetch_bars(conn, info["ts_code"], day_d)
    if not bars or to_date(bars[-1][1]) != to_date(day_d):
        # 停牌 / 无行情：生产当日无 process、无输出、无库行
        pool = in_core_pool(conn, code, day_d)
        dbv = db_signal_rows(conn, code, day_d)
        return {
            "code": code, "name": info["name"], "date": iso(day_d),
            "industry": info["industry"], "in_pool": pool, "bar": False,
            "db": dbv,
            "checks": [{
                "direction": d,
                "status": "OK_NO_BAR_SUSPENDED" if not dbv.get(d)
                          else "DRIFT_DB_ROW_WHILE_NO_BAR",
                "replay": None, "db": dbv.get(d)} for d in DIRECTIONS],
        }

    pool = in_core_pool(conn, code, day_d)
    dbv = db_signal_rows(conn, code, day_d)
    cap = replay_until(bars, bench, day_d)
    if not cap:
        return {"code": code, "date": iso(day_d), "error": "REPLAY_NO_TARGET"}
    got = cap[to_date(day_d)]
    checks = reconcile(day_d, code, pool, got["limit_down"],
                       got["out"], got, dbv)
    resonance = None
    if dbv:
        try:
            resonance, rchecks = compare_resonance(
                conn, code, day_d, info["industry"], dbv)
            checks.extend(rchecks)
        except Exception as e:
            resonance = {"error": "EXC:%r" % e}
    return {
        "code": code, "name": info["name"], "date": iso(day_d),
        "industry": info["industry"], "list_date": str(info["list_date"]),
        "in_pool": pool, "bar": True, "limit_down": got["limit_down"],
        "metrics": got["metrics"],
        "rules": cfg.STOCK_RULES,
        "checks": checks,
        "resonance": resonance,
        "conditions": {
            d: (res_to_dict(got[d + "_call"]) if got.get(d + "_call") else None)
            for d in DIRECTIONS},
    }


# ---------------------------------------------------------------------------
# 批量审计
# ---------------------------------------------------------------------------
def recent_signal_days(conn, end_d, n):
    rows = db.query(
        conn,
        """SELECT DISTINCT trade_date FROM ts_signal_stock
           WHERE trade_date<=%s ORDER BY trade_date DESC LIMIT %s""",
        (iso(end_d), int(n)))
    return [to_date(r[0]) for r in rows]


def sample_day_codes(conn, day_d, per_day):
    half = max(1, per_day // 2)
    rand_rows = db.query(
        conn,
        "SELECT code FROM ts_signal_stock WHERE trade_date=%s ORDER BY RAND() LIMIT %s",
        (iso(day_d), int(half)))
    low_rows = db.query(
        conn,
        """SELECT code FROM ts_signal_stock WHERE trade_date=%s
           GROUP BY code ORDER BY MIN(coverage) ASC, code LIMIT %s""",
        (iso(day_d), int(per_day - half)))
    codes = []
    seen = set()
    for r in list(rand_rows) + list(low_rows):
        c = r[0]
        if c not in seen:
            seen.add(c)
            codes.append(c)
    return codes


def find_special_codes(conn, d0, d1, limit=3):
    """跨类别找代表：跌停在池 / 亏损在池 / 上市未满1年 / 停牌缺 bar。返回 code->date。"""
    out = {}
    d0s, d1s = iso(d0), iso(d1)
    # 跌停且当日在核心池（bottom 应被抑制）
    try:
        rows = db.query(conn, """
            SELECT d.trade_date, d.ts_code FROM ts_raw_daily d
            JOIN ts_stk_limit l ON l.ts_code=d.ts_code AND l.trade_date=d.trade_date
            JOIN ts_core_pool_daily cp ON cp.trade_date=d.trade_date
                AND cp.code=SUBSTRING(d.ts_code,1,6)
            WHERE d.trade_date BETWEEN %s AND %s AND d.close<=l.down_limit+0.001
            LIMIT %s""", (d0s, d1s, int(limit)))
        for td, tsc in rows:
            out.setdefault(db.to_code(tsc), to_date(td))
    except Exception:
        pass
    # 亏损（pe<=0）在池
    try:
        rows = db.query(conn, """
            SELECT b.trade_date, b.ts_code FROM ts_raw_daily_basic b
            JOIN ts_core_pool_daily cp ON cp.trade_date=b.trade_date
                AND cp.code=SUBSTRING(b.ts_code,1,6)
            WHERE b.trade_date BETWEEN %s AND %s AND b.pe_ttm IS NOT NULL AND b.pe_ttm<=0
            LIMIT %s""", (d0s, d1s, int(limit)))
        for td, tsc in rows:
            out.setdefault(db.to_code(tsc), to_date(td))
    except Exception:
        pass
    # 上市未满 1 年（通常不在池、无信号）
    try:
        rows = db.query(conn, """
            SELECT %s AS td, ts_code FROM ts_stock_basic
            WHERE list_date >= DATE_SUB(%s, INTERVAL 1 YEAR)
            ORDER BY list_date DESC LIMIT %s""", (d1s, d1s, int(limit)))
        for td, tsc in rows:
            out.setdefault(db.to_code(tsc), to_date(td))
    except Exception:
        pass
    return out


def audit(conn, bench, days, per_day, include_special=True):
    tasks = defaultdict(set)  # code -> set(date)
    day_codes = {}
    for day in days:
        codes = sample_day_codes(conn, day, per_day)
        day_codes[day] = codes
        for c in codes:
            tasks[c].add(day)

    special = {}
    if include_special and days:
        special = find_special_codes(conn, min(days), max(days))
        for c, d in special.items():
            tasks[c].add(d)

    results = []
    # 每个 code 只回放一次到其最大目标日
    for idx, (code, dset) in enumerate(sorted(tasks.items()), 1):
        try:
            info = resolve_code(conn, code)
            if info is None:
                for d in dset:
                    results.append({"code": code, "date": iso(d), "error": "CODE_NOT_FOUND"})
                continue
            max_d = max(dset)
            bars = fetch_bars(conn, info["ts_code"], max_d)
            if not bars:
                for d in dset:
                    pool = in_core_pool(conn, code, d)
                    dbv = db_signal_rows(conn, code, d)
                    results.append({
                        "code": code, "name": info["name"], "date": iso(d),
                        "in_pool": pool, "bar": False,
                        "checks": [{"direction": x,
                                    "status": "OK_NO_BAR_SUSPENDED" if not dbv.get(x)
                                    else "DRIFT_DB_ROW_WHILE_NO_BAR",
                                    "db": dbv.get(x)} for x in DIRECTIONS]})
                continue
            cap = replay_until(bars, bench, max_d, capture_dates=dset)
            for d in sorted(dset):
                dd = to_date(d)
                pool = in_core_pool(conn, code, dd)
                dbv = db_signal_rows(conn, code, dd)
                got = cap.get(dd)
                if got is None:
                    results.append({"code": code, "name": info["name"], "date": iso(dd),
                                    "in_pool": pool, "bar": False,
                                    "checks": [{"direction": x,
                                                "status": "OK_NO_BAR_SUSPENDED"
                                                if not dbv.get(x)
                                                else "DRIFT_DB_ROW_WHILE_NO_BAR",
                                                "db": dbv.get(x)} for x in DIRECTIONS]})
                    continue
                checks = reconcile(dd, code, pool, got["limit_down"],
                                   got["out"], got, dbv)
                if dbv:
                    try:
                        _rp, rchecks = compare_resonance(
                            conn, code, dd, info["industry"], dbv)
                        checks.extend(rchecks)
                    except Exception as e:
                        checks.append({"direction": "resonance",
                                       "status": "ERROR_EXC", "error": repr(e)})
                results.append({"code": code, "name": info["name"], "date": iso(dd),
                                "in_pool": pool, "bar": True,
                                "limit_down": got["limit_down"], "checks": checks})
        except Exception as e:
            for d in dset:
                results.append({"code": code, "date": iso(d), "error": "EXC:%r" % e})

    # 汇总
    status_count = defaultdict(int)
    drifts = []
    for r in results:
        if r.get("error"):
            status_count["ERROR"] += 1
            drifts.append(r)
            continue
        for chk in r.get("checks", []):
            status_count[chk["status"]] += 1
            if chk["status"].startswith("DRIFT"):
                drifts.append({"code": r["code"], "date": r["date"],
                               "direction": chk["direction"], "status": chk["status"],
                               "replay": chk.get("replay"), "db": chk.get("db")})
    summary = {
        "days": [iso(d) for d in days], "per_day": per_day,
        "distinct_codes": len(tasks), "code_date_results": len(results),
        "special": {c: iso(d) for c, d in special.items()},
        "status_count": dict(status_count),
        "drift_count": len(drifts),
    }
    return summary, drifts, results


# ---------------------------------------------------------------------------
# 文本渲染
# ---------------------------------------------------------------------------
def fmt_pct(x):
    return "None" if x is None else ("%.3f" % x)


def print_explain(r):
    if r.get("error"):
        print("[%s %s] ERROR %s" % (r.get("code"), r.get("date"), r["error"]))
        return
    print("=" * 104)
    print("%s %s  %s  industry=%s list=%s  in_pool=%s bar=%s limit_down=%s"
          % (r["code"], r.get("name", ""), r["date"], r.get("industry"),
             r.get("list_date"), r.get("in_pool"), r.get("bar", True),
             r.get("limit_down")))
    if not r.get("bar", True):
        for chk in r["checks"]:
            print("  [%-6s] %s db=%s" % (chk["direction"], chk["status"], chk.get("db")))
        return
    for chk in r["checks"]:
        if str(chk.get("direction", "")).startswith("res"):
            continue
        rep, dbv = chk.get("replay"), chk.get("db")
        line = "  [%-6s] %-34s" % (chk["direction"], chk["status"])
        if rep:
            line += " replay(score=%s cov=%s label=%s flags=%s)" % (
                rep.get("score"), rep.get("coverage"), rep.get("label"),
                rep.get("hit_flags"))
        if dbv:
            line += " | db(score=%s cov=%s label=%s flags=%s)" % (
                dbv.get("score"), dbv.get("coverage"), dbv.get("label"),
                dbv.get("hit_flags"))
        if rep and rep.get("_diffs"):
            line += " DIFF=" + ";".join(rep["_diffs"])
        print(line)

    m = r.get("metrics") or {}
    print("  实际值(展示用, 判定以生产截获为准):")
    print("    行情 close=%s hfq=%s pct=%s%% vol=%s vol_ma20=%s 量比=%s"
          % (m.get("close_raw"), m.get("hfq_close"), m.get("pct_chg"),
             m.get("vol"), m.get("vol_ma20"),
             fnum((m["vol"] / m["vol_ma20"]) if m.get("vol") and m.get("vol_ma20") else None, 3)))
    print("    S1 个股 r5=%s r20=%s | 行业 i5=%s i20=%s | gap20=%s gap5=%s (规则 bottom<=-0.10 top<=-0.05)"
          % (m.get("r5"), m.get("r20"), m.get("ind_r5"), m.get("ind_r20"),
             fnum((m["r20"] - m["ind_r20"]) if m.get("r20") is not None and m.get("ind_r20") is not None else None, 4),
             fnum((m["r5"] - m["ind_r5"]) if m.get("r5") is not None and m.get("ind_r5") is not None else None, 4)))
    print("    S2 pe=%s pb=%s q_pe=%s q_pb=%s 行业中位PE=%s (bottom q<=0.40 或 pe<=行业; top q>=0.70 或 pe>=2x行业)"
          % (m.get("pe_ttm"), m.get("pb"), m.get("q_pe"), m.get("q_pb"), m.get("ind_mpe")))
    print("    S3 MA20=%s MA60=%s MA250=%s close/MA250-1=%s (bottom 偏离<=0.05 或上穿MA20; top 跌破MA60)"
          % (m.get("ma20"), m.get("ma60"), m.get("ma250"),
             fnum((m["hfq_close"] / m["ma250"] - 1) if m.get("hfq_close") and m.get("ma250") else None, 4)))
    print("    S4 net_mf=%s 5日累计=%s (bottom 当日>0且累计拐头; top 累计<0)"
          % (m.get("net_mf"), m.get("mf5_cum")))
    print("    S6 RSI6=%s DIF=%s DEA=%s HIST=%s BOLL mid=%s lower=%s"
          % (m.get("rsi6"), m.get("dif"), m.get("dea"), m.get("macd_hist"),
             m.get("boll_mid"), m.get("boll_lower")))
    conds = r.get("conditions") or {}
    for direction in DIRECTIONS:
        c = conds.get(direction)
        if not c:
            continue
        hits = [k for k, v in c["hit"].items() if v]
        invalids = [k for k, v in c["valid"].items() if not v]
        print("    %-6s hit=%s invalid=%s -> score=%s cov=%s label=%s flags=%s"
              % (direction, hits or "[]", invalids or "[]",
                 c["score"], c["coverage"], c["label"], c["hit_flags"]))

    rp = r.get("resonance")
    if rp:
        if rp.get("error"):
            print("  [resonance] ERROR %s" % rp["error"])
        else:
            res_checks = {str(c.get("direction")): c for c in r["checks"]
                          if str(c.get("direction", "")).startswith("res")}
            for d in DIRECTIONS:
                ev = rp["eval"][d]
                chk = res_checks.get("res:" + d, {})
                print("  [res:%-6s] %-16s M=%s I=%s S=%s R=%s C=%s label=%s "
                      "conf=%s agree=%s env=%s"
                      % (d, chk.get("status", ""), fnum(ev.get("M"), 2),
                         fnum(ev.get("I"), 2), fnum(ev.get("S"), 2),
                         fnum(ev.get("R"), 2), fnum(ev.get("C"), 3),
                         ev.get("label"), ev.get("confidence"),
                         fnum(ev.get("agree"), 2), ev.get("env_flag") or "-"))
                if chk.get("diffs"):
                    print("      DIFF: " + "; ".join(chk["diffs"]))
                if ev.get("chain"):
                    print("      状态/封顶: " + "；".join(ev["chain"]))
                if ev.get("gaps"):
                    print("      升档缺口: " + "；".join(ev["gaps"]))
                if ev.get("reverse_indices"):
                    txt = ", ".join("%s=%s" % (x["index"], x["score"])
                                    for x in ev["reverse_indices"])
                    print("      conflict 反向指数(score>=50): " + txt)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYYMMDD，默认库内最新信号日")
    ap.add_argument("--codes", help="逗号分隔 6 位代码")
    ap.add_argument("--audit-days", type=int, default=0)
    ap.add_argument("--per-day", type=int, default=20)
    ap.add_argument("--end", help="审计截止日 YYYYMMDD")
    ap.add_argument("--no-special", action="store_true", help="审计不额外抽跌停/亏损/新股")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    conn = open_ro_conn()
    try:
        end_d = parse_d(args.end) or parse_d(args.date)
        if end_d is None:
            end_d = recent_signal_days(conn, dt.date.today(), 1)[0]
        bench = ss._industry_benchmark(conn)

        if args.audit_days and args.audit_days > 0:
            days = recent_signal_days(conn, end_d, args.audit_days)
            summary, drifts, results = audit(
                conn, bench, days, args.per_day,
                include_special=not args.no_special)
            if args.json:
                print(json.dumps({"summary": summary, "drifts": drifts,
                                  "results": results}, ensure_ascii=False, default=str))
            else:
                print("=" * 104)
                print("审计汇总：%s ~ %s，%d 个信号日，每日约 %d 只；distinct code=%d，code-date=%d"
                      % (summary["days"][0], summary["days"][-1], len(days),
                         args.per_day, summary["distinct_codes"],
                         summary["code_date_results"]))
                print("特殊抽样：%s" % summary["special"])
                print("状态计数：")
                for k in sorted(summary["status_count"]):
                    print("  %-38s %d" % (k, summary["status_count"][k]))
                print("DRIFT 数：%d" % summary["drift_count"])
                for d in drifts[:50]:
                    print("  DRIFT %s %s %s %s %s"
                          % (d.get("date"), d.get("code"), d.get("direction"),
                             d.get("status"),
                             (d.get("replay") or {}).get("_diffs")
                             if isinstance(d.get("replay"), dict) else d.get("error")))
                if summary["drift_count"] == 0:
                    print("结论：所有应产出方向重算与库内一致（容差 1e-6），无 DRIFT。")
            return

        codes = []
        if args.codes:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        if not codes:
            ap.error("需提供 --codes 或 --audit-days")
        results = [explain_one(conn, bench, c, end_d) for c in codes]
        if args.json:
            print(json.dumps({"date": iso(end_d), "results": results},
                             ensure_ascii=False, default=str))
        else:
            for r in results:
                print_explain(r)
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    main()
