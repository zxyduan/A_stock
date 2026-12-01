#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""右侧买卖推荐：日更 / 区间回补 / 效果回填 / 日报成绩单（right-side-v0.2）。

在 InStock 容器内、作业目录 /data/InStock/instock/cache/tushare_jobs 运行：

  # 只读样例（不写库），用最近数据日或指定日
  python3 daily_momentum_pick.py --date 20261127 --dry-run

  # 写当日推荐（T+1 可成交性与 T+N 收益在后续 --update-outcomes 回填）
  python3 daily_momentum_pick.py --date 20261130

  # 区间回补（建议按年，错峰）
  python3 daily_momentum_pick.py --start 20240101 --end 20241231

  # 效果回填 + 生成近 45 日信号（幂等重算，可每日盘后跑）
  python3 daily_momentum_pick.py --update-outcomes

  # 打印日报文本（不发送）
  python3 daily_momentum_pick.py --digest --date 20261127

边界：独立表 ts_momentum_pick_daily，不修改 ts_signal_* / build_resonance /
run_signal_daily 主链；市场风险门只读取快照并标注，不拦截买入（D5）。
"""
import argparse
import datetime as dt
import json
import os
import statistics
import sys
import urllib.request
from collections import defaultdict

import db
import momentum_rules as mr

TABLE = "ts_momentum_pick_daily"
CONFIG_VERSION = mr.CONFIG_VERSION

# 与 momentum_rules.ROW_FIELDS 顺序严格一致
CODE_SQL = """
SELECT d.trade_date, d.open, d.high, d.low, d.close, d.pre_close,
       d.pct_chg, d.vol, d.amount,
       a.adj_factor, l.up_limit, l.down_limit,
       b.turnover_rate, b.volume_ratio,
       sb.name, sb.industry, d.ts_code
FROM ts_raw_daily d
LEFT JOIN ts_adj_factor a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
LEFT JOIN ts_stk_limit  l ON l.ts_code=d.ts_code AND l.trade_date=d.trade_date
LEFT JOIN ts_raw_daily_basic b ON b.ts_code=d.ts_code AND b.trade_date=d.trade_date
JOIN ts_stock_basic sb ON sb.ts_code=d.ts_code
WHERE d.ts_code=%s AND d.trade_date BETWEEN %s AND %s
ORDER BY d.trade_date
"""

PICK_COLS = [
    "trade_date", "code", "ts_code", "name", "industry", "ind_n", "rank_scope",
    "action", "path", "hit_flags",
    "rs_raw", "rs_pct_all", "rs_pct_ind", "rs_pct_ind_raw",
    "trend_template", "breakout60", "vol_ratio20", "dist_high252",
    "amount20_wan", "limit_state_t", "mkt_gate", "ref_close",
    "entry_open_t1", "entry_vwap_t1", "buyable_t1", "skip_reason",
    "status", "exit_date", "exit_reason",
    "ret_t1", "ret_t3", "ret_t5", "ret_t10", "ret_t20", "ret_vwap_t1",
    "cost_ret_t5", "cost_ret_t20", "max_up", "max_dd",
    "fwd_ret_t5_after_sell", "fwd_ret_t20_after_sell", "config_version",
]


def log(msg):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def parse_d(x):
    if x is None:
        return None
    if isinstance(x, dt.datetime):
        return x.date()
    if isinstance(x, dt.date):
        return x
    s = str(x).strip()
    if "-" in s:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    return dt.datetime.strptime(s, "%Y%m%d").date()


def ds(d):
    if d is None:
        return None
    if isinstance(d, (dt.date, dt.datetime)):
        return d.strftime("%Y-%m-%d")
    return str(d)


# --------------------------------------------------------------------------- #
# 基础数据
# --------------------------------------------------------------------------- #
def latest_date(conn):
    r = db.query(conn, "SELECT MAX(trade_date) FROM ts_raw_daily")
    return parse_d(r[0][0])


def load_calendar(conn, start=None, end=None):
    where, args = [], []
    if start:
        where.append("trade_date >= %s"); args.append(ds(start))
    if end:
        where.append("trade_date <= %s"); args.append(ds(end))
    sql = "SELECT DISTINCT trade_date FROM ts_raw_daily"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY trade_date"
    return [parse_d(r[0]) for r in db.query(conn, sql, tuple(args))]


def load_members(conn, start, end):
    rows = db.query(
        conn,
        """SELECT trade_date, code, ts_code FROM ts_core_pool_daily
           WHERE trade_date BETWEEN %s AND %s""",
        (ds(start), ds(end)))
    members = defaultdict(set)
    code2ts = {}
    for td, code, ts in rows:
        members[parse_d(td)].add(code)
        code2ts[code] = ts
    return members, code2ts


def load_gates(conn, start, end):
    """只读复算正式风险门（口径同 build_resonance.evaluate，SHA bea62eac 同期）。

    反向（顶部）8 指数分数中位数 >=50 -> conflict；否则底部 M<30 -> headwind。
    仅用于标注/分组，不拦截买入。
    """
    rows = db.query(
        conn,
        """SELECT trade_date, direction, score FROM ts_signal_market
           WHERE trade_date BETWEEN %s AND %s""",
        (ds(start), ds(end)))
    bucket = defaultdict(lambda: defaultdict(list))
    for td, direction, score in rows:
        if score is not None:
            bucket[parse_d(td)][direction].append(float(score))
    out = {}
    for td, d in bucket.items():
        top = statistics.median(d["top"]) if d.get("top") else None
        bot = statistics.median(d["bottom"]) if d.get("bottom") else None
        if top is not None and top >= 50:
            gate = "conflict"
        elif bot is not None and bot < 30:
            gate = "headwind"
        elif top is None and bot is None:
            gate = "unknown"
        else:
            gate = "open"
        out[td] = gate
    return out


def load_cooldown_baseline(conn, start):
    """start 之前每个 (code,action) 最近一次已保留推荐日（库里只存保留行）。

    作为冷却状态机的权威初始值，避免有限预热窗口在稀疏信号上不收敛、
    以及分段/单日/日更不同起点导致的结果漂移。
    """
    rows = db.query(conn, f"""
        SELECT code, action, MAX(trade_date)
        FROM {TABLE}
        WHERE trade_date < %s AND action IN ('BUY','SELL','AVOID')
        GROUP BY code, action
    """, (ds(start),))
    base = defaultdict(dict)
    for code, action, td in rows:
        base[code][action] = parse_d(td)
    return dict(base)


# --------------------------------------------------------------------------- #
# 未来价格 / 可成交性 / T+N 效果（事后统计，不是信号特征，无未来函数问题）
# --------------------------------------------------------------------------- #
def precompute_future(series, i, next_td):
    """取信号日之后的价格路径。series 为该 code 按日升序的特征列表。"""
    fut = {
        "has_next": False, "suspended": False, "next_limit": None,
        "open1": None, "vwap1": None, "factor1": None, "date1": None,
        "c": {}, "d": {}, "max_up": None, "max_dd": None, "mature20": False,
    }
    n = len(series)
    if i + 1 >= n:
        return fut
    j = i + 1
    nxt = series[j]
    fut["has_next"] = True
    fut["date1"] = parse_d(nxt["trade_date"])
    fut["next_limit"] = nxt.get("limit_state")
    fut["suspended"] = next_td is not None and fut["date1"] != next_td
    fut["open1"] = nxt.get("open_hfq")
    fut["factor1"] = nxt.get("factor")
    if nxt.get("amount_qy") and nxt.get("vol"):
        vwap_raw = nxt["amount_qy"] * 10.0 / nxt["vol"]   # 千元*10/手 -> 元
        fut["vwap1"] = vwap_raw * nxt["factor"]

    for k in (1, 3, 5, 10, 20):
        idx = j + (k - 1)
        if idx < n:
            fut["c"][k] = series[idx]["close_hfq"]
            fut["d"][k] = parse_d(series[idx]["trade_date"])

    hi, lo = [], []
    end_idx = min(j + 20, n)  # j..j+19 共 20 个行情日
    for q in range(j, end_idx):
        if series[q].get("high_hfq") is not None:
            hi.append(series[q]["high_hfq"])
        if series[q].get("low_hfq") is not None:
            lo.append(series[q]["low_hfq"])
    if fut["open1"] and hi:
        fut["max_up"] = max(hi) / fut["open1"] - 1.0
    if fut["open1"] and lo:
        fut["max_dd"] = min(lo) / fut["open1"] - 1.0
    fut["mature20"] = (j + 19) < n
    return fut


def build_outcome(action, fut, p=None):
    """按动作把未来路径映射为落库字段。"""
    oc = {
        "entry_open_t1": None, "entry_vwap_t1": None,
        "buyable_t1": None, "skip_reason": None,
        "status": "OPEN", "exit_date": None, "exit_reason": None,
        "ret_t1": None, "ret_t3": None, "ret_t5": None, "ret_t10": None,
        "ret_t20": None, "ret_vwap_t1": None,
        "cost_ret_t5": None, "cost_ret_t20": None,
        "max_up": None, "max_dd": None,
        "fwd5": None, "fwd20": None,
    }
    if action == "AVOID":
        oc["status"] = "EXPIRED"
        oc["exit_reason"] = "risk_event"
        return oc

    if not fut["has_next"]:
        return oc  # T+1 尚未发生，保持 OPEN / buyable NULL

    if action == "BUY":
        if fut["suspended"]:
            oc.update(buyable_t1=0, skip_reason="suspended", status="EXPIRED")
            return oc
        if fut["next_limit"] == "one_word_up":
            oc.update(buyable_t1=0, skip_reason="one_word_up", status="EXPIRED")
            return oc
        entry = fut["open1"]
        if not entry:
            return oc
        oc["buyable_t1"] = 1
        oc["entry_open_t1"] = entry
        oc["entry_vwap_t1"] = fut["vwap1"]
        for k, key in ((1, "ret_t1"), (3, "ret_t3"), (5, "ret_t5"),
                       (10, "ret_t10"), (20, "ret_t20")):
            c = fut["c"].get(k)
            if c:
                oc[key] = c / entry - 1.0
        c1 = fut["c"].get(1)
        if c1 and fut["vwap1"]:
            oc["ret_vwap_t1"] = c1 / fut["vwap1"] - 1.0
        c5, d5 = fut["c"].get(5), fut["d"].get(5)
        c20, d20 = fut["c"].get(20), fut["d"].get(20)
        if c5 and d5:
            oc["cost_ret_t5"] = mr.cost_return(entry, c5, d5, p)
        if c20 and d20:
            oc["cost_ret_t20"] = mr.cost_return(entry, c20, d20, p)
        oc["max_up"], oc["max_dd"] = fut["max_up"], fut["max_dd"]
        oc["status"] = "EXPIRED" if fut["mature20"] else "OPEN"
        if not fut["mature20"]:
            oc["exit_reason"] = "partial"
        return oc

    if action == "SELL":
        entry = fut["open1"]
        if entry:
            c5, c20 = fut["c"].get(5), fut["c"].get(20)
            if c5:
                oc["fwd5"] = c5 / entry - 1.0
            if c20:
                oc["fwd20"] = c20 / entry - 1.0
            oc["status"] = "EXPIRED" if fut["mature20"] else "OPEN"
            if not fut["mature20"]:
                oc["exit_reason"] = "partial"
        return oc

    return oc


# --------------------------------------------------------------------------- #
# 区间处理
# --------------------------------------------------------------------------- #
def run_range(conn, start, end, dry_run=False, p=None, cooldown_lookback=45):
    p = {**mr.DEFAULTS, **(p or {})}
    data_end = latest_date(conn)
    all_cal = load_calendar(conn, None, data_end)
    cal_pos = {d: i for i, d in enumerate(all_cal)}

    # start 若为非交易日（周末/节假日），规范化为 >=start 的首个交易日
    if cal_pos.get(start) is None:
        later = [d for d in all_cal if d >= start]
        if not later:
            log("start 晚于最新交易日，退出")
            return {"rows": 0}
        start = later[0]

    # 动作/截面只计算 [start,end]；冷却的区间前状态由库中持久化基线提供
    # （load_cooldown_baseline），不再依赖有限的内存预热窗口。
    members, code2ts = load_members(conn, start, end)
    gates = load_gates(conn, start, end)

    if not code2ts:
        log("区间内无核心池成员，退出")
        return {"rows": 0}

    log(f"输出区间 {ds(start)}~{ds(end)}：{len(code2ts)} 只曾入池代码，"
        f"日历至 {ds(data_end)}，gate 日 {len(gates)} 天")
    warmup = start - dt.timedelta(days=800)
    # 历史段只需 end 后约 20 个交易日完成 T+N；多取 75 自然日覆盖长假/短期停牌。
    # end 接近最新时自动截到 data_end，未成熟信号保持 OPEN，由后续回填更新。
    fetch_end = min(data_end, end + dt.timedelta(days=75))

    day_records = defaultdict(list)
    scanned = candidates = 0

    for ci, code in enumerate(sorted(code2ts), 1):
        ts = code2ts[code]
        rows = db.query(conn, CODE_SQL, (ts, ds(warmup), ds(fetch_end)))
        if not rows:
            continue
        scanned += len(rows)
        state = mr.MomentumState(p)
        series = []
        for raw in rows:
            feat = state.process(raw)
            if feat.get("ready"):
                feat["code"] = code
                feat["ts_code"] = ts
                series.append(feat)

        for i, feat in enumerate(series):
            td = parse_d(feat["trade_date"])
            feat["trade_date"] = td  # 规范化为 date，保证冷却 date_pos 命中
            if not (start <= td <= end):
                continue
            if code not in members.get(td, ()):
                continue
            candidates += 1
            pos = cal_pos.get(td)
            next_td = all_cal[pos + 1] if pos is not None and pos + 1 < len(all_cal) else None
            feat["_fut"] = precompute_future(series, i, next_td)
            day_records[td].append(feat)

        if ci % 200 == 0:
            log(f"  已扫描 {ci}/{len(code2ts)} 只，行情行 {scanned}，候选 {candidates}")

    # 截面分位 + 原始动作
    acted = []
    for td, recs in day_records.items():
        mr.assign_cross_section(recs, p)
        for r in recs:
            dec = mr.decide_action(r, p)
            if dec:
                action, path, flags = dec
                r["action"] = action
                r["path"] = path
                r["hit_flags"] = ",".join(flags)[:255]
                acted.append(r)
            else:
                r["action"] = None

    # 冷却去重（按交易日位置）；基线为库中 start 之前最后保留日（权威持久状态）。
    baseline = {}
    if db.table_exists(conn, TABLE):
        baseline = load_cooldown_baseline(conn, start)
    mr.apply_freshness(acted, p, date_pos=cal_pos, baseline=baseline)

    out_rows = []
    cnt = {"BUY": 0, "SELL": 0, "AVOID": 0}
    for r in acted:
        action = r.get("action")
        if not action:
            continue
        td = parse_d(r["trade_date"])
        fut = r.get("_fut") or {}
        oc = build_outcome(action, fut, p)
        gate = gates.get(td, "unknown")
        ref_close = (r["close_hfq"] / r["factor"]) if r.get("factor") else None
        row = [
            ds(td), r["code"], r["ts_code"], r.get("name"), r.get("industry"),
            r.get("ind_n"), r.get("rank_scope"),
            action, r.get("path"), r.get("hit_flags"),
            r.get("rs_raw"), r.get("rs_pct_all"), r.get("rs_pct_ind"),
            r.get("rs_pct_ind_raw"),
            r.get("trend_template"), r.get("breakout60"),
            r.get("vol_ratio20"), r.get("dist_high252"),
            r.get("amount20_wan"), r.get("limit_state"), gate, ref_close,
            oc["entry_open_t1"], oc["entry_vwap_t1"], oc["buyable_t1"],
            oc["skip_reason"], oc["status"], oc["exit_date"], oc["exit_reason"],
            oc["ret_t1"], oc["ret_t3"], oc["ret_t5"], oc["ret_t10"],
            oc["ret_t20"], oc["ret_vwap_t1"],
            oc["cost_ret_t5"], oc["cost_ret_t20"],
            oc["max_up"], oc["max_dd"], oc["fwd5"], oc["fwd20"],
            CONFIG_VERSION,
        ]
        out_rows.append(row)
        cnt[action] += 1

    log(f"候选 code-date {candidates}；最终动作 BUY={cnt['BUY']} "
        f"SELL={cnt['SELL']} AVOID={cnt['AVOID']}（冷却后）")

    if dry_run:
        log("[DRY-RUN] 不写库。样例（最多 15 行）：")
        for row in out_rows[:15]:
            log("  " + " | ".join(str(x) for x in row[:11]))
        return {"rows": len(out_rows), **cnt}

    if not db.table_exists(conn, TABLE):
        raise SystemExit(f"表 {TABLE} 不存在，请先执行 20261128_right_side_pick_v1.sql")

    # 区间替换：先删除 [start,end] 旧行，再写入本次确定性结果。
    # 仅 upsert 不会删除“本次未生成”的旧主键（冷却/规则变化时会残留互相冲突的行）。
    with conn.cursor() as cur:
        deleted = cur.execute(
            f"DELETE FROM {TABLE} WHERE trade_date BETWEEN %s AND %s",
            (ds(start), ds(end)))
    conn.commit()
    log(f"区间替换：删除旧行 {deleted}，写入 {len(out_rows)}")

    update_cols = [c for c in PICK_COLS if c not in ("trade_date", "code")]
    written = db.upsert(conn, TABLE, PICK_COLS, out_rows,
                        update_cols=update_cols, batch=2000)
    log(f"upsert 完成，提交行 {len(out_rows)}，affected={written}")
    return {"rows": len(out_rows), "deleted": deleted,
            "affected": written, **cnt}


# --------------------------------------------------------------------------- #
# 日报成绩单
# --------------------------------------------------------------------------- #
def _pct(x, d=1):
    return "-" if x is None else f"{float(x) * 100:.{d}f}%"


def _f2(x):
    return "-" if x is None else f"{float(x):.2f}"


def trading_start(conn, end_d, n):
    days = load_calendar(conn, None, end_d)
    if len(days) <= n:
        return days[0]
    return days[-n - 1]


def buy_window(conn, start, end):
    r = db.query(conn, """
        SELECT COUNT(*),
          COALESCE(SUM(buyable_t1=1),0), COALESCE(SUM(buyable_t1=0),0),
          AVG(ret_t1), AVG(ret_t5), AVG(ret_t20),
          AVG(cost_ret_t5), AVG(cost_ret_t20),
          SUM(ret_t20 IS NOT NULL), SUM(cost_ret_t20>0),
          AVG(CASE WHEN cost_ret_t20>0 THEN cost_ret_t20 END),
          AVG(CASE WHEN cost_ret_t20<0 THEN cost_ret_t20 END),
          SUM(ret_t5 IS NOT NULL)
        FROM ts_momentum_pick_daily
        WHERE action='BUY' AND trade_date BETWEEN %s AND %s""",
        (ds(start), ds(end)))[0]
    (n, buyable, blocked, r1, r5, r20, c5, c20, n20, win20,
     avg_win, avg_loss, n5) = r
    n20 = int(n20 or 0)
    win_rate = (int(win20) / n20) if n20 else None
    pl_ratio = None
    if avg_win is not None and avg_loss is not None and avg_loss != 0:
        pl_ratio = float(avg_win) / abs(float(avg_loss))
    return {
        "n": int(n), "buyable": int(buyable), "blocked": int(blocked),
        "r1": r1, "r5": r5, "r20": r20, "c5": c5, "c20": c20,
        "n20": n20, "n5": int(n5 or 0), "win20": win_rate, "pl": pl_ratio,
    }


def sell_window(conn, start, end):
    r = db.query(conn, """
        SELECT COUNT(*), AVG(fwd_ret_t5_after_sell), AVG(fwd_ret_t20_after_sell),
          SUM(fwd_ret_t20_after_sell IS NOT NULL),
          SUM(fwd_ret_t20_after_sell<0)
        FROM ts_momentum_pick_daily
        WHERE action='SELL' AND trade_date BETWEEN %s AND %s""",
        (ds(start), ds(end)))[0]
    n, f5, f20, n20, right = r
    n20 = int(n20 or 0)
    correct = (int(right) / n20) if n20 else None
    return {"n": int(n), "f5": f5, "f20": f20, "n20": n20, "correct": correct}


def group_window(conn, start, end, dim):
    assert dim in ("path", "mkt_gate")
    rows = db.query(conn, f"""
        SELECT {dim}, COUNT(*), SUM(buyable_t1=1),
               AVG(ret_t5), AVG(cost_ret_t5),
               AVG(ret_t20), AVG(cost_ret_t20),
               SUM(ret_t20 IS NOT NULL)
        FROM ts_momentum_pick_daily
        WHERE action='BUY' AND trade_date BETWEEN %s AND %s
        GROUP BY {dim} ORDER BY COUNT(*) DESC""", (ds(start), ds(end)))
    return rows


def render_digest(conn, date_d=None, top=20):
    if date_d is None:
        date_d = parse_d(db.query(conn, f"SELECT MAX(trade_date) FROM {TABLE}")[0][0])
    end = date_d

    gate_row = db.query(
        conn,
        f"SELECT mkt_gate FROM {TABLE} WHERE trade_date=%s AND mkt_gate IS NOT NULL LIMIT 1",
        (ds(date_d),))
    gate = gate_row[0][0] if gate_row else "unknown"
    gate_cn = {
        "conflict": "冲突（反向顶部中位数≥50，正式风险门封顶底部评分；右侧名单照常列示，仅作环境标记）",
        "headwind": "逆风（底部 M<30）",
        "open": "开放",
        "unknown": "缺失（正式信号链当日可能未跑）",
    }.get(gate, gate)

    lines = []
    lines.append(f"📈 右侧买卖信号 {ds(date_d)}（{CONFIG_VERSION}）")
    lines.append(f"环境：{gate_cn}")
    lines.append("")

    # ---- 今日名单 ----
    rows = db.query(conn, f"""
        SELECT action, code, name, industry, rank_scope, path,
               rs_pct_all, rs_pct_ind, vol_ratio20, amount20_wan,
               limit_state_t, hit_flags, ref_close
        FROM {TABLE} WHERE trade_date=%s
        ORDER BY FIELD(action,'SELL','AVOID','BUY'),
                 COALESCE(rs_pct_ind,rs_pct_all) DESC""", (ds(date_d),))
    by = {"BUY": [], "SELL": [], "AVOID": []}
    for r in rows:
        by[r[0]].append(r)

    def ind_tag(ind, scope):
        if not ind:
            return "-"
        return f"{ind}{'(样本少)' if scope == 'all_fallback' else ''}"

    lines.append(f"【买入】{len(by['BUY'])} 只（按 RS 分位排序，展示前 {top}）")
    if not by["BUY"]:
        lines.append("  今日无满足 v0.2 强势质量（RS+趋势）且通过追高/涨停/位置过滤的买入信号。")
    for r in by["BUY"][:top]:
        (_, code, name, ind, scope, path, ra, ri, vr, amt, ls, flags, refc) = r
        rs_v = ri if ri is not None else ra
        amt_txt = f"{float(amt) / 10000.0:.1f}亿" if amt is not None else "-"  # 万元->亿元
        lines.append(
            f"• {name or '-'}（{code}）{ind_tag(ind, scope)}｜{path}｜"
            f"RS {_pct(rs_v, 0)}（全 {_pct(ra, 0)}）｜"
            f"量比 {_f2(vr)}｜20日均额 {amt_txt}｜T收 {_f2(refc)}")
        extra = []
        if ls and ls != "normal":
            extra.append(f"T日状态:{ls}")
        if flags:
            extra.append(flags)
        if extra:
            lines.append("   " + "；".join(extra)[:160])

    lines.append("")
    lines.append(f"【卖出/离场】{len(by['SELL'])} 只（展示前 10）")
    for r in by["SELL"][:10]:
        (_, code, name, ind, scope, path, ra, ri, vr, amt, ls, flags, refc) = r
        reasons = (flags or "").replace("BREAK_MA50_VOL", "放量破MA50") \
                               .replace("BREAK_MA200", "跌破年线")
        lines.append(f"• {name or '-'}（{code}）{ind_tag(ind, scope)}：{reasons}"
                     f"（T收 {_f2(refc)}）")
    if not by["SELL"]:
        lines.append("  无。")

    lines.append("")
    lines.append(f"【回避/风险】{len(by['AVOID'])} 只（展示前 10）")
    for r in by["AVOID"][:10]:
        (_, code, name, ind, scope, path, ra, ri, vr, amt, ls, flags, refc) = r
        lines.append(f"• {name or '-'}（{code}）{ind_tag(ind, scope)}：{flags or ls or '弱势'}")
    if not by["AVOID"]:
        lines.append("  无。")
    lines.append("")

    # ---- 成绩单 ----
    lines.append("【成绩单·买入】T+1 开盘口径，一字/停牌记为买不进；T+20 到期才计入胜率")
    for label, n_td in (("近20日", 20), ("近60日", 60), ("近250日", 250)):
        st = trading_start(conn, end, n_td)
        w = buy_window(conn, st, end)
        if w["n"] == 0:
            lines.append(f"{label}：无信号")
            continue
        lines.append(
            f"{label}：{w['n']} 条，可买 {w['buyable']}、买不进 {w['blocked']}；"
            f"T+5 {_pct(w['r5'])}（{w['n5']}条）、T+20 {_pct(w['r20'])}（{w['n20']}条）；"
            f"扣成本 T+5 {_pct(w['c5'])}、T+20 {_pct(w['c20'])}；"
            f"胜率(费后T+20) {_pct(w['win20'])}、盈亏比(费后) {_f2(w['pl'])}")

    st_all = parse_d("2024-01-01")
    if st_all <= end:
        w = buy_window(conn, st_all, end)
        lines.append(
            f"2024以来：{w['n']} 条，可买 {w['buyable']}、买不进 {w['blocked']}；"
            f"T+1 {_pct(w['r1'])}、T+5 {_pct(w['r5'])}、T+20 {_pct(w['r20'])}；"
            f"扣成本 T+5 {_pct(w['c5'])}、T+20 {_pct(w['c20'])}；"
            f"胜率(费后) {_pct(w['win20'])}（{w['n20']}条到期）、盈亏比(费后) {_f2(w['pl'])}")

    sw = sell_window(conn, st_all, end)
    if sw["n"]:
        lines.append(
            f"卖出信号：{sw['n']} 条；离场后 T+5 {_pct(sw['f5'])}、T+20 {_pct(sw['f20'])}，"
            f"卖后 20 日下跌占比 {_pct(sw['correct'])}（{sw['n20']}条到期；"
            "跌停延迟成交未建模，见事件研究口径）")

    # 分组（2024 以来）
    for dim, cn in (("path", "按路径"), ("mkt_gate", "按环境门")):
        grows = group_window(conn, st_all, end, dim)
        if grows:
            bits = []
            for g, n, buyable, r5, c5, r20, c20, n20 in grows[:6]:
                bits.append(
                    f"{g}:{int(n)}条/T5 {_pct(r5)}(费{_pct(c5)})"
                    f"/T20 {_pct(r20)}(费{_pct(c20)})/到期{int(n20 or 0)}")
            lines.append(f"{cn}：" + "；".join(bits))

    open_n = db.query(conn,
                      f"SELECT COUNT(*) FROM {TABLE} WHERE status='OPEN'")[0][0]
    matured = db.query(conn,
                       f"SELECT COUNT(*) FROM {TABLE} WHERE status='EXPIRED'")[0][0]
    lines.append(f"跟踪状态：未到期 {open_n} 条、已到期/终结 {matured} 条。")

    # 入场价取 T+1 不复权开盘（真实挂单价）；收益仍按 hfq 计算。
    details = db.query(conn, f"""
        SELECT p.trade_date, p.code, p.name, p.buyable_t1, p.skip_reason,
               (SELECT d.open FROM ts_raw_daily d
                 WHERE d.ts_code = p.ts_code AND d.trade_date > p.trade_date
                 ORDER BY d.trade_date LIMIT 1) AS entry_open_raw,
               p.ret_t5, p.ret_t20, p.cost_ret_t20
        FROM {TABLE} p
        WHERE p.action='BUY' AND p.ret_t20 IS NOT NULL
        ORDER BY p.trade_date DESC, p.code LIMIT 10""")
    if details:
        lines.append("最近到期明细（信号日 / T+1真实开盘买入 / T+N 收益）：")
        for td, code, name, buyable, skip, entry, r5, r20, c20 in details:
            lines.append(
                f"  {ds(td)} {name or '-'}({code}) 买{_f2(entry)} "
                f"T5 {_pct(r5)} T20 {_pct(r20)} 费后 {_pct(c20)}")

    lines.append("")
    lines.append("买入口径 v0.2：以强势 RS+趋势模板为前提（突破仅作共振标记），"
                 "剔除加权涨幅过大、T 日涨停/炸板次日及距年线高点过深的标的；"
                 "卖出/回避规则与环境门标注不变。阈值为 2024-2026 样本内校准，需长历史复核。")
    lines.append("说明：名单“T收”为信号日不复权收盘价，实际以 T+1 开盘成交；"
                 "收益按后复权价计算（含分红送转），成本含佣金/过户费/滑点/印花税。")
    lines.append("规则化信号记录，不构成投资建议；历史统计不代表未来。")
    return "\n".join(lines)


def send_feishu(text):
    webhook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    f = os.path.expanduser("~/.config/stock-monitor/feishu_webhook")
    if not webhook and os.path.exists(f):
        webhook = open(f, encoding="utf-8").read().strip()
    if not webhook:
        raise SystemExit("未找到 FEISHU_WEBHOOK 或 ~/.config/stock-monitor/feishu_webhook；"
                         "请在宿主用 curl/发送脚本投递，或设置环境变量。")
    body = json.dumps({"msg_type": "text", "content": {"text": text}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    resp = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
    if '"code":0' not in resp:
        raise RuntimeError(f"feishu failed: {resp[:200]}")
    log("飞书发送成功")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYYMMDD 或 YYYY-MM-DD，单日")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--recent-days", type=int, help="以最新日为 end，重算近 N 个交易日")
    ap.add_argument("--update-outcomes", action="store_true",
                    help="等价 --recent-days 45（生成 + T+N 回填，幂等）")
    ap.add_argument("--cooldown-lookback", type=int, default=45,
                    help="冷却预热交易日数（默认45，大于 BUY 冷却20）")
    ap.add_argument("--digest", action="store_true", help="只渲染日报文本")
    ap.add_argument("--digest-date")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--dry-run", action="store_true", help="不写库")
    ap.add_argument("--send", action="store_true", help="发送飞书（默认只打印）")
    args = ap.parse_args()

    conn = db.get_conn()

    if args.digest:
        txt = render_digest(conn, parse_d(args.digest_date) if args.digest_date else None,
                            top=args.top)
        print(txt)
        if args.send:
            send_feishu(txt)
        conn.close()
        return

    end = latest_date(conn)
    start = None
    if args.date:
        start = end = parse_d(args.date)
    elif args.start or args.end:
        start = parse_d(args.start) if args.start else end
        end = parse_d(args.end) if args.end else latest_date(conn)
    else:
        n = 45 if args.update_outcomes else args.recent_days
        if n:
            cal = load_calendar(conn, None, end)
            start = cal[-n - 1] if len(cal) > n else cal[0]
        else:
            ap.error("需指定 --date / --start+--end / --recent-days / --update-outcomes / --digest")

    if start > end:
        ap.error("start 晚于 end")

    run_range(conn, start, end, dry_run=args.dry_run,
              cooldown_lookback=args.cooldown_lookback)
    conn.close()


if __name__ == "__main__":
    main()
