#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 3 三层共振引擎，落 ts_resonance_daily（每个 trade_date,code 一行，承载双向）。

严格对应 06_阶段3共振方案.md v1.2：
- 大盘共识：8 宽基同方向分数中位数 M、一致性 agree、覆盖率中位数 cM。
- 三层加权 R=0.30 M+0.30 I+0.40 S；缺层仅在算 R 时按原权重归一，缺层即不出"关注"。
- 封顶（优先级高于覆盖率区间/总分，N2）：缺层、逆风/冲突（H2 互斥）、
  个股内部多空并存 internal_mixed（H3）、中覆盖。
- 覆盖率按原始权重加权，缺失层记 0；双向标签、置信度各自独立。
纯 JOIN/聚合、不重算特征，全历史与单日（--date）均可幂等重跑。
命令：python build_resonance.py [--date 2026-11-24]
"""
import argparse
import logging
import os

import pymysql

import db
import signal_config as cfg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# 层权重（工程默认，阶段 4 校准）
W_M, W_I, W_S = 0.30, 0.30, 0.40
DIRECTIONS = ("bottom", "top")

OUT_COLS = [
    "trade_date", "code", "name", "industry",
    "mkt_bottom", "ind_bottom", "stk_bottom",
    "bottom_score", "bottom_coverage", "bottom_label",
    "mkt_top", "ind_top", "stk_top",
    "top_score", "top_coverage", "top_label",
    "bottom_agree", "top_agree",
    "bottom_confidence", "top_confidence",
    "flags", "detail",
]
UPDATE_COLS = [c for c in OUT_COLS if c not in ("trade_date", "code")]

DDL = """CREATE TABLE IF NOT EXISTS `ts_resonance_daily` (
  `trade_date` date NOT NULL, `code` varchar(6) NOT NULL,
  `name` varchar(32), `industry` varchar(32),
  `mkt_bottom` double, `ind_bottom` double, `stk_bottom` double,
  `bottom_score` double, `bottom_coverage` double, `bottom_label` varchar(8),
  `mkt_top` double, `ind_top` double, `stk_top` double,
  `top_score` double, `top_coverage` double, `top_label` varchar(8),
  `bottom_agree` double, `top_agree` double,
  `bottom_confidence` varchar(8), `top_confidence` varchar(8),
  `flags` varchar(255), `detail` text,
  PRIMARY KEY (`trade_date`,`code`),
  KEY `idx_date_blabel` (`trade_date`,`bottom_label`),
  KEY `idx_date_tlabel` (`trade_date`,`top_label`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


def _ss_conn():
    return pymysql.connect(
        host=os.environ.get("db_host", "127.0.0.1"),
        user=os.environ.get("db_user", "root"),
        password=os.environ.get("db_password", "root"),
        database=os.environ.get("db_database", "instockdb"),
        port=int(os.environ.get("db_port", 3306)),
        charset="utf8mb4", autocommit=True,
        cursorclass=pymysql.cursors.SSCursor)


def median(vals):
    """偶数个取中间两位均值；忽略 None；全空返回 None。"""
    xs = sorted(v for v in vals if v is not None)
    n = len(xs)
    if n == 0:
        return None
    mid = n // 2
    if n % 2:
        return xs[mid]
    return (xs[mid - 1] + xs[mid]) / 2.0


def load_market(conn, only_date=None):
    """mkt[direction][trade_date] = (M, agree, cM)。

    only_date 非空时只读取目标交易日；单日重算不需要历史大盘共识。
    """
    sql = ("SELECT trade_date, direction, score, coverage "
           "FROM ts_signal_market")
    args = ()
    if only_date is not None:
        sql += " WHERE trade_date=%s"
        args = (only_date,)
    sql += " ORDER BY trade_date, direction"
    rows = db.query(conn, sql, args)
    bucket = {}
    for td, direction, score, cov in rows:
        bucket.setdefault(direction, {}).setdefault(td, []).append((score, cov))
    out = {}
    for direction, days in bucket.items():
        out[direction] = {}
        for td, items in days.items():
            scores = [s for s, _ in items]
            covs = [c for _, c in items]
            n = len(scores)
            agree = sum(1 for s in scores if s is not None and s >= 50) / n if n else 0.0
            out[direction][td] = (median(scores), agree, median(covs))
    return out


def load_industry(conn, only_date=None):
    """ind[(industry,trade_date)] = (b_score,b_cov,b_hit, t_score,t_cov,t_hit)。

    only_date 非空时只读取目标交易日；全量重算仍读取全部历史行业信号。
    """
    sql = ("SELECT industry, trade_date, direction, score, coverage, hit_flags "
           "FROM ts_signal_industry")
    args = ()
    if only_date is not None:
        sql += " WHERE trade_date=%s"
        args = (only_date,)
    sql += " ORDER BY industry, trade_date, direction"
    rows = db.query(conn, sql, args)
    tmp = {}
    for industry, td, direction, score, cov, hit in rows:
        rec = tmp.setdefault((industry, td), {})
        rec[direction] = (score, cov, hit)
    out = {}
    for key, rec in tmp.items():
        b = rec.get("bottom", (None, None, None))
        t = rec.get("top", (None, None, None))
        out[key] = (b[0], b[1], b[2], t[0], t[1], t[2])
    return out


def load_stock_basic(conn):
    """basic[code] = (name, industry)。"""
    rows = db.query(conn, "SELECT ts_code, name, industry FROM ts_stock_basic")
    return {db.to_code(ts_code): (name, industry) for ts_code, name, industry in rows}


def evaluate(direction, s_row, i_row, mkt_same, mkt_rev, internal_mixed):
    """单方向共振判定。

    s_row=(S,cS,hit) 或 None；i_row=(I,cI,hit) 或 None；
    mkt_same=(M,agree,cM)；mkt_rev=(M_rev,...)。
    返回 dict：R,C,label,confidence,agree,env_flag。
    """
    M, agree, cM = mkt_same if mkt_same else (None, None, None)
    I, cI = (i_row[0], i_row[1]) if i_row else (None, None)
    S, cS = (s_row[0], s_row[1]) if s_row else (None, None)

    has_m, has_i, has_s = M is not None, I is not None, S is not None
    missing = not (has_m and has_i and has_s)

    # 综合覆盖率：原始权重，缺失层记 0（H1）
    C = W_M * (cM or 0.0) + W_I * (cI or 0.0) + W_S * (cS or 0.0)

    # 加权总分：缺层按原权重在有效层归一
    w_sum = W_M * has_m + W_I * has_i + W_S * has_s
    R = ((W_M * (M or 0.0) + W_I * (I or 0.0) + W_S * (S or 0.0)) / w_sum
         if w_sum > 0 else None)

    # 环境判定（H2 互斥）：反向共识优先，否则同向逆风
    M_rev = mkt_rev[0] if mkt_rev else None
    if M_rev is not None and M_rev >= 50:
        env_flag = "conflict"
    elif M is not None and M < 30:
        env_flag = "headwind"
    else:
        env_flag = None

    # 标签（N2：封顶优先）
    if C < cfg.COVERAGE_MIN:
        label = cfg.LABEL_INSUFFICIENT
    else:
        three_pass = (has_m and has_i and has_s
                      and M >= 50 and I >= 50 and S >= 50)
        if R is not None and R >= cfg.SCORE_WATCH and three_pass:
            label = cfg.LABEL_WATCH
        elif R is not None and R >= 50:
            label = cfg.LABEL_OBSERVE
        else:
            label = cfg.LABEL_AVOID
        # 任一封顶把"关注"压回"观察"
        capped = missing or env_flag is not None or internal_mixed or \
            C < cfg.COVERAGE_FULL
        if label == cfg.LABEL_WATCH and capped:
            label = cfg.LABEL_OBSERVE

    # 置信度
    if C < cfg.COVERAGE_MIN:
        confidence = "低"
    elif missing or env_flag is not None or internal_mixed:
        confidence = "低"
    elif C >= cfg.COVERAGE_FULL and agree is not None and agree >= 0.75:
        confidence = "高"
    else:
        confidence = "中"

    return {"M": M, "I": I, "S": S, "R": R, "C": C, "label": label,
            "confidence": confidence, "agree": agree, "env_flag": env_flag}


def _fmt(v, nd=1):
    return "" if v is None else f"{v:.{nd}f}"


def build_detail(code, name, industry, res, s_row, i_row):
    """组织逐笔可追溯文本。"""
    d = res["direction"]
    s_hit = s_row[2] if s_row else None
    i_hit = i_row[2] if i_row else None
    parts = [
        f"[{d}] M={_fmt(res['M'])} I={_fmt(res['I'])} S={_fmt(res['S'])} "
        f"R={_fmt(res['R'])} C={_fmt(res['C'],2)} agree={_fmt(res['agree'],2)}",
        f"  行业命中={i_hit or '-'}；个股命中={s_hit or '-'}",
    ]
    if res["env_flag"]:
        parts.append(f"  环境标记={res['env_flag']}")
    return " ".join(parts)


def run(only_date=None):
    conn = db.get_conn()
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()

    logging.info("载入大盘共识 / 行业信号 / 个股基础信息%s",
                 f"（单日 {only_date}）" if only_date is not None else "（全量）")
    mkt = load_market(conn, only_date)
    ind = load_industry(conn, only_date)
    basic = load_stock_basic(conn)
    logging.info("行业记录 %d 条，基础信息 %d 只", len(ind), len(basic))

    where = "WHERE trade_date=%s" if only_date is not None else ""
    sql = ("SELECT code, trade_date, direction, score, coverage, hit_flags "
           "FROM ts_signal_stock " + where + " ORDER BY code, trade_date, direction")
    args = (only_date,) if only_date is not None else None

    buffer, total = [], 0
    cur_key = None
    group = {}
    ss_conn = _ss_conn()

    def flush(code, td, rows_by_dir):
        name, industry = basic.get(code, (None, None))
        s_b = rows_by_dir.get("bottom")
        s_t = rows_by_dir.get("top")
        # H3：个股内部多空并存
        internal_mixed = (s_b is not None and s_t is not None
                          and s_b[0] is not None and s_t[0] is not None
                          and s_b[0] >= 50 and s_t[0] >= 50)
        ind_rec = ind.get((industry, td))
        i_b = (ind_rec[0], ind_rec[1], ind_rec[2]) if ind_rec else None
        i_t = (ind_rec[3], ind_rec[4], ind_rec[5]) if ind_rec else None

        results = {}
        flags = []
        for d in DIRECTIONS:
            s_row = s_b if d == "bottom" else s_t
            i_row = i_b if d == "bottom" else i_t
            rev = "top" if d == "bottom" else "bottom"
            res = evaluate(d, s_row, i_row, mkt[d].get(td),
                           mkt[rev].get(td), internal_mixed)
            res["direction"] = d
            results[d] = res
            prefix = "b" if d == "bottom" else "t"
            if res["env_flag"] == "conflict":
                flags.append(f"{prefix}_conflict")
            elif res["env_flag"] == "headwind":
                flags.append(f"{prefix}_headwind")
        if internal_mixed:
            flags.append("internal_mixed")

        rb, rt = results["bottom"], results["top"]
        detail = build_detail(None, name, industry, rb, s_b, i_b) + " || " + \
            build_detail(None, name, industry, rt, s_t, i_t)

        return [
            td, code, name, industry,
            rb["M"], rb["I"], rb["S"], rb["R"], rb["C"], rb["label"],
            rt["M"], rt["I"], rt["S"], rt["R"], rt["C"], rt["label"],
            rb["agree"], rt["agree"],
            rb["confidence"], rt["confidence"],
            ",".join(flags), detail,
        ]

    with ss_conn.cursor() as cur:
        cur.execute(sql, args)
        for code, td, direction, score, cov, hit in cur:
            key = (code, td)
            if key != cur_key:
                if cur_key is not None:
                    buffer.append(flush(*cur_key, group))
                    if len(buffer) >= 20000:
                        total += db.upsert(conn, "ts_resonance_daily", OUT_COLS,
                                           buffer, update_cols=UPDATE_COLS)
                        buffer = []
                cur_key = key
                group = {}
            group[direction] = (score, cov, hit)
        if cur_key is not None:
            buffer.append(flush(*cur_key, group))
    ss_conn.close()

    if buffer:
        total += db.upsert(conn, "ts_resonance_daily", OUT_COLS, buffer,
                           update_cols=UPDATE_COLS)
    conn.close()
    logging.info("共振写入 %d 行（配置 %s%s）", total, cfg.VERSION,
                 f"，单日 {only_date}" if only_date else "，全历史")
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="只重算指定交易日（YYYY-MM-DD），用于 run_daily")
    args = ap.parse_args()
    run(args.date)


if __name__ == "__main__":
    main()
