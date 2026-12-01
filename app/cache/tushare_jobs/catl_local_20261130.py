#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
只读：宁德时代 300750.SZ 单股深度研判 - 本地库取数（不写库、不写业务表）。
输出控制台文本 + 日线 CSV（供 technical_snapshot.py / mtf_trend.py）。
基准：以 cn_stock_daily_kline 最新交易日为准。
"""
import sys
import numpy as np
import pandas as pd

import db

TS = "300750.SZ"
CODE = "300750"

conn = db.get_conn()


def q(sql, args=None):
    return db.query(conn, sql, args or [])


def cols_of(table):
    try:
        return [r[0] for r in q(f"SHOW COLUMNS FROM `{table}`")]
    except Exception as e:
        print(f"[cols_err] {table}: {e}")
        return None


def section(t):
    print("\n" + "=" * 10 + f" {t} " + "=" * 10)


def dump_one(table, where_sql, args, order_sql="", limit=3):
    if table not in TABLES:
        print(f"[skip] {table} 不存在")
        return
    try:
        cols = cols_of(table)
        sql = f"SELECT * FROM `{table}` WHERE {where_sql} {order_sql} LIMIT {limit}"
        rows = q(sql, args)
        print(f"-- {table} 列: {cols}")
        print(f"-- {table} 返回 {len(rows)} 行")
        for r in rows:
            d = dict(zip(cols, r))
            print({k: (str(v)[:40] if v is not None else None) for k, v in d.items()})
    except Exception as e:
        print(f"[err] {table}: {e}")


try:
    d = q("SELECT MAX(date) FROM cn_stock_daily_kline WHERE adjust='qfq'")[0][0]
    section(f"基准日 {d}")

    TABLES = [r[0] for r in q("SHOW TABLES")]
    print("表数量:", len(TABLES))
    for t in ["cn_stock_selection", "cn_stock_fund_flow", "cn_stock_dividend",
              "cn_stock_event", "cn_stock_holder", "cn_index_daily",
              "cn_stock_valuation_daily", "ts_raw_moneyflow", "ts_dividend",
              "ts_signal_stock", "watch_signal_daily", "ts_index_daily",
              "ts_index_dailybasic", "ts_stk_limit", "ts_stock_basic",
              "ts_raw_daily_basic", "cn_stock_spot"]:
        print(f"HAS {t}: {t in TABLES}")

    # 1. 基本信息
    section("ts_stock_basic")
    dump_one("ts_stock_basic", "ts_code=%s", (TS,), limit=1)

    # 2. 每日指标（估值/市值/换手/股息率）
    section("ts_raw_daily_basic")
    dbc = cols_of("ts_raw_daily_basic")
    print("列:", dbc)
    mn, mx, cnt = q(
        "SELECT MIN(trade_date),MAX(trade_date),COUNT(*) FROM ts_raw_daily_basic "
        "WHERE ts_code=%s", (TS,))[0]
    print(f"该票 daily_basic 区间 {mn} ~ {mx}, {cnt} 行")
    row = q("SELECT * FROM ts_raw_daily_basic WHERE ts_code=%s AND trade_date=%s",
            (TS, d))
    if row:
        print("最新一行:")
        for k, v in zip(dbc, row[0]):
            print(f"   {k} = {v}")
    # 估值时序分位（样本可能短，注明）
    pe_col = "pe_ttm" if "pe_ttm" in (dbc or []) else ("pe" if "pe" in (dbc or []) else None)
    pb_col = "pb" if "pb" in (dbc or []) else None
    if pe_col:
        pes = pd.DataFrame(q(
            f"SELECT trade_date,{pe_col} AS pe,pb FROM ts_raw_daily_basic "
            f"WHERE ts_code=%s AND {pe_col}>0 ORDER BY trade_date", (TS,)),
            columns=["date", "pe", "pb"])
        if len(pes):
            cur_pe = pes["pe"].iloc[-1]
            print(f"PE_TTM 样本 {len(pes)} 日 ({pes['date'].iloc[0]}~{pes['date'].iloc[-1]}): "
                  f"当前 {cur_pe:.2f}, min {pes.pe.min():.2f}, "
                  f"P25 {pes.pe.quantile(.25):.2f}, 中位 {pes.pe.median():.2f}, "
                  f"P75 {pes.pe.quantile(.75):.2f}, max {pes.pe.max():.2f}")
            if pb_col:
                print(f"PB 当前 {pes.pb.iloc[-1]:.2f}, 区间 "
                      f"{pes.pb.min():.2f}~{pes.pb.max():.2f}, 中位 {pes.pb.median():.2f}")

    # 3. 当日快照（现价 + 财务列是否有值）
    section("cn_stock_spot")
    dump_one("cn_stock_spot", "code=%s", (CODE,), "ORDER BY date DESC", 1)

    # 4. 日线 + 技术指标
    section("cn_stock_daily_kline 技术快照")
    kcols_all = cols_of("cn_stock_daily_kline") or []
    kcols = [c for c in ["date", "open", "high", "low", "close", "volume",
                         "amount", "p_change", "turnover"] if c in kcols_all]
    k = pd.DataFrame(q(
        f"SELECT {','.join(kcols)} FROM cn_stock_daily_kline "
        f"WHERE code=%s AND adjust='qfq' AND date>=DATE_SUB(%s,INTERVAL 2 YEAR) "
        f"ORDER BY date", (CODE, d)), columns=kcols)
    for c in kcols:
        if c != "date":
            k[c] = pd.to_numeric(k[c], errors="coerce")
    print("K线行数:", len(k), "区间:", k.date.iloc[0], "~", k.date.iloc[-1])
    c = k["close"]
    last = k.iloc[-1]
    for w in (20, 60, 120, 250):
        if len(c) >= w:
            k[f"ma{w}"] = c.rolling(w).mean()
            print(f"MA{w} = {c.rolling(w).mean().iloc[-1]:.2f}")
    for n in (5, 20, 60, 120, 250):
        if len(c) > n:
            print(f"近{n}日涨跌: {(c.iloc[-1]/c.iloc[-1-n]-1)*100:+.1f}%")
    hi250, lo250 = k.high.tail(250).max(), k.low.tail(250).min()
    hi120 = k.high.tail(120).max()
    print(f"250日高/低: {hi250:.2f} / {lo250:.2f}; 现价处于250日区间 "
          f"{(last.close-lo250)/(hi250-lo250)*100:.0f}% 位置")
    print(f"距120日高点回撤: {(last.close/hi120-1)*100:.1f}%")
    print(f"近60日年化波动率: {k.p_change.tail(60).std(ddof=1)*np.sqrt(244):.1f}%")
    vma20 = k.volume.iloc[-21:-1].mean()
    print(f"末日量比(对前20日均量): {last.volume/vma20:.2f}")
    print(f"近20日日均成交额: {k.amount.tail(20).mean()/1e8:.1f} 亿; "
          f"近60日: {k.amount.tail(60).mean()/1e8:.1f} 亿")
    print("近10日:")
    print(k.tail(10)[["date", "close", "p_change", "amount"]].to_string(index=False))
    k_out = k.copy()
    k_out["date"] = pd.to_datetime(k_out["date"]).dt.strftime("%Y-%m-%d")
    csv_fn = f"catl_daily_{pd.to_datetime(d).strftime('%Y%m%d')}.csv"
    k_out[["date", "open", "high", "low", "close", "volume"]].to_csv(
        csv_fn, index=False, encoding="utf-8")
    print("日线CSV:", csv_fn)

    # 5. 指数相对强弱
    section("指数相对强弱")
    for ic in ("399006.SZ", "000300.SH", "399001.SZ"):
        try:
            icols = cols_of("ts_index_daily")
            dcol = "trade_date" if "trade_date" in icols else "date"
            ccol = "close" if "close" in icols else None
            rows = q(f"SELECT {dcol},{ccol} FROM ts_index_daily "
                     f"WHERE ts_code=%s AND {dcol}>=DATE_SUB(%s,INTERVAL 1 YEAR) "
                     f"ORDER BY {dcol}", (ic, d))
            s = pd.DataFrame(rows, columns=["dt", "close"])
            if len(s) > 20:
                r20 = (s.close.iloc[-1] / s.close.iloc[-21] - 1) * 100
                r60 = (s.close.iloc[-1] / s.close.iloc[-61] - 1) * 100 if len(s) > 60 else np.nan
                r120 = (s.close.iloc[-1] / s.close.iloc[-121] - 1) * 100 if len(s) > 120 else np.nan
                print(f"{ic}: {len(s)}行 近20/60/120日 {r20:+.1f}%/{r60:+.1f}%/{r120:+.1f}%")
        except Exception as e:
            print(f"[err] index {ic}: {e}")

    # 6. 资金流
    section("ts_raw_moneyflow")
    if "ts_raw_moneyflow" in TABLES:
        mc = cols_of("ts_raw_moneyflow")
        print("列:", mc)
        for r in q("SELECT * FROM ts_raw_moneyflow WHERE ts_code=%s "
                   "ORDER BY trade_date DESC LIMIT 3", (TS,)):
            print(dict(zip(mc, r)))
        dcol = "trade_date" if "trade_date" in mc else ("date" if "date" in mc else None)
        netc = "net_mf_amount" if "net_mf_amount" in mc else next(
            (x for x in mc if "net" in x.lower() and "amount" in x.lower()), None)
        if dcol and netc:
            for n in (5, 20, 60):
                r = q(f"SELECT COUNT(*),SUM(netv) FROM ("
                      f"SELECT {netc} AS netv FROM ts_raw_moneyflow "
                      f"WHERE ts_code=%s ORDER BY {dcol} DESC LIMIT {n}) t", (TS,))[0]
                print(f"近{n}日 {netc} 合计: {r[1]} (原始单位, 通常万元) / {r[0]}日")

    # 7. 分红
    section("ts_dividend")
    dump_one("ts_dividend", "ts_code=%s", (TS,),
             "ORDER BY end_date DESC, ann_date DESC", 12)

    # 8. 信号
    section("ts_signal_stock / watch_signal_daily")
    dump_one("ts_signal_stock", "ts_code=%s", (TS,),
             "ORDER BY trade_date DESC", 8)
    dump_one("watch_signal_daily", "code=%s", (CODE,),
             "ORDER BY trade_date DESC", 8)

    # 9. 旧 cn_* 表（若重构后仍以视图/表存在）
    section("旧体系表（存在才查）")
    dump_one("cn_stock_selection", "code=%s", (CODE,), "ORDER BY date DESC", 1)
    dump_one("cn_stock_fund_flow", "code=%s", (CODE,), "ORDER BY date DESC", 10)
    dump_one("cn_stock_dividend", "code=%s", (CODE,),
             "ORDER BY report_date DESC", 10)
    dump_one("cn_stock_event", "code=%s AND event_date>=CURDATE()", (CODE,),
             "ORDER BY event_date ASC", 20)
    dump_one("cn_stock_holder", "code=%s", (CODE,),
             "ORDER BY end_date DESC", 8)
    dump_one("cn_stock_valuation_daily", "code=%s", (CODE,),
             "ORDER BY date DESC", 5)

finally:
    conn.close()
print("CATL_LOCAL_DONE")
