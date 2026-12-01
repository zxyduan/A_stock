#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
em_financial_loader.py —— #1 季度财务关键科目【缓存增量版，2026-11-16；首版 2026-11-10】

源报表（均 2026-11-10 只读实测 success:true，字段名以实测 KEYS 为准，不臆造）：
  main     RPT_F10_FINANCE_MAINFINADATA 165 字段（比率/EPS/金融专用）
  income   RPT_DMSK_FN_INCOME           46 字段（利润表绝对额, 元, 累计）
  balance  RPT_DMSK_FN_BALANCE          57 字段（资产负债表绝对额, 元, 时点；无 GOODWILL）
  cashflow RPT_DMSK_FN_CASHFLOW         48 字段（现金流净额, 元, 累计）

安全红线（与其它 em_* 采集器一致）：
  1) FIN_DRY_RUN 默认 1：只拉取/合并/打印样例，不连库写；
  2) 目标表 cn_stock_financial_quarter 不存在即中止写库（本批不建表、不 APPLY）；
  3) 金额保留源原值（实测单位=元），不做 ×1e4/×100 缩放；比率口径见列 COMMENT；
  4) 写库段已用 ON DUPLICATE KEY UPDATE(upsert_many)；但表不存在即中止、FIN_DRY_RUN 默认1，
     本批不建表不写库；正式放量仍需先建表、小样本灰度、确认三表按 code+report_date 对齐。

环境变量：
  FIN_DRY_RUN=1(默认)
  FIN_LIMIT=20              最终写入/样例条数上限；跨表对齐基于已拉取集合，不在拉取阶段截断。
                            对齐率验证请设 0=不限(单报告期全量翻页)；灰度写入时再设小条数。
  FIN_A_SHARE_ONLY=1(默认) 仅保留沪深A股(0/3/6段),剔除北交所/三板
  FIN_CODE=""               单只调试(客户端过滤;报表不支持服务端SECURITY_CODE过滤)
  FIN_REPORT_DATES=""       逗号分隔季末(yyyy-mm-dd)服务端过滤,如 2025-12-31,2024-12-31;
                            显式指定后覆盖 FIN_LOOKBACK_YEARS;留空且 lookback>0 时按近 N 年自动列季末。
  FIN_LOOKBACK_YEARS=5      未显式指定报告期时,回溯近 N 年的四个季末(03-31/06-30/09-30/12-31),
                            仅保留不晚于今天的期;设 0 且 FIN_REPORT_DATES 留空=首页抽样。
  FIN_SOURCE=all            main/income/balance/cashflow/all
  FIN_FORCE_REFRESH=0       1=绕过 fin_cache 强制重拉（财报修订/口径修正场景）；默认 0 优先读缓存。
                            历史期首次拉取后落盘缓存，日常增量仅最新期走网络，其余读缓存。
"""
import os
import json
from datetime import date as _date
import em_common as ec

TAG = "em_financial"
TABLE = "cn_stock_financial_quarter"

REPORTS = {
    "main": "RPT_F10_FINANCE_MAINFINADATA",
    "income": "RPT_DMSK_FN_INCOME",
    "balance": "RPT_DMSK_FN_BALANCE",
    "cashflow": "RPT_DMSK_FN_CASHFLOW",
}

# 目标白名单列（与 ops/gap_financial_ddl_review.sql 对齐；不含库默认 updated_at）
COLS = [
    "code", "name", "report_date", "report_type", "report_ann_date",
    "industry_code", "industry_name", "is_financial",
    "rev_total", "rev_yoy", "np_parent", "np_yoy", "np_deduct", "np_deduct_yoy",
    "eps_basic",
    "roe_weight", "gross_margin", "net_margin", "debt_asset_ratio",
    "current_ratio", "cash_ratio", "inv_turnover",
    "ocf", "ocf_to_np", "sales_cash",
    "cash_monetary", "accounts_receivable", "inventory", "fixed_asset",
    "accounts_payable", "total_assets", "total_liab", "total_equity",
    "fin_loans", "fin_deposits", "fin_npl_ratio", "fin_car",
    "fin_nbv_life", "fin_nbv_rate",
    "source", "raw_json",
]

# 金融行业关键词（粗判；正式版以 INDUSTRY_CODE 白名单细化，见 F1 规格 §5）
# 2026-11-13 探针补充：租赁/多元金融/期货/金融控股/资产管理（江苏金租 600901 漏网）；
# "基金"暂不纳入，避免误伤基金销售/持股类工商企业。
_FIN_KW = ("银行", "保险", "证券", "券商", "信托", "租赁",
           "多元金融", "期货", "金融控股", "资产管理")

# 季末日期 -> 报告期类型标准化（兜底源 REPORT_TYPE/REPORT_DATE_NAME）
_QUARTER_TYPE = {"03-31": "Q1", "06-30": "H1", "09-30": "Q3", "12-31": "AR"}
_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def _lookback_dates(years):
    """回溯近 years 年的季末日期(yyyy-mm-dd)，仅保留不晚于今天；升序。"""
    today = _date.today()
    out = []
    for y in range(today.year - years, today.year + 1):
        for m, d in _QUARTER_ENDS:
            q = _date(y, m, d)
            if q <= today:
                out.append(q.isoformat())
    return out


def _report_type(report_date, raw):
    """按报告期末月日标准化 Q1/H1/Q3/AR；无法判定时回退源值。"""
    if report_date and len(report_date) >= 10:
        return _QUARTER_TYPE.get(report_date[5:10], raw)
    return raw


def _num(row, key):
    return ec.fnum(row.get(key)) if isinstance(row, dict) else None


def _pick(*vals):
    for v in vals:
        if v is not None:
            return v
    return None


def _fetch_period(report_key, report_date, force=False):
    """拉取某报表某期：优先读本地缓存，未命中或强制刷新才走网络并回写缓存。
    返回 (rows, from_cache)。缓存落挂载持久化目录，历史期不重复请求。"""
    cache_key = "%s_%s" % (report_key, report_date)
    if not force:
        hit = ec.cache_read("fin_cache", cache_key)
        if hit is not None:
            return hit, True
    rows = ec.dc_fetch(REPORTS[report_key],
                       extra_filter="(REPORT_DATE='%s')" % report_date,
                       max_rows=None)
    ec.cache_write("fin_cache", cache_key, rows)
    return rows, False


def merge_one(bucket):
    """bucket: {report_key: source_row}；按 (code,report_date) 合并为一行白名单。"""
    main = bucket.get("main") or {}
    inc = bucket.get("income") or {}
    bal = bucket.get("balance") or {}
    cf = bucket.get("cashflow") or {}

    code = _pick(main.get("SECURITY_CODE"), inc.get("SECURITY_CODE"),
                 bal.get("SECURITY_CODE"), cf.get("SECURITY_CODE"))
    out = {c: None for c in COLS}
    out["code"] = code
    out["name"] = _pick(main.get("SECURITY_NAME_ABBR"), inc.get("SECURITY_NAME_ABBR"))
    out["report_date"] = ec.to_date(_pick(main.get("REPORT_DATE"), inc.get("REPORT_DATE"),
                                          bal.get("REPORT_DATE"), cf.get("REPORT_DATE")))
    out["report_type"] = _report_type(
        out["report_date"], main.get("REPORT_TYPE") or main.get("REPORT_DATE_NAME"))
    out["report_ann_date"] = ec.to_date(_pick(main.get("NOTICE_DATE"), inc.get("NOTICE_DATE")))
    out["industry_code"] = _pick(inc.get("INDUSTRY_CODE"), bal.get("INDUSTRY_CODE"))
    out["industry_name"] = _pick(inc.get("INDUSTRY_NAME"), bal.get("INDUSTRY_NAME"))
    out["is_financial"] = int(any(k in (out["industry_name"] or "") for k in _FIN_KW))

    # 盈利：绝对额优先利润表，比率优先主指标宽表
    out["rev_total"] = _num(inc, "TOTAL_OPERATE_INCOME") or _num(main, "TOTALOPERATEREVE")
    out["rev_yoy"] = _num(main, "TOTALOPERATEREVETZ")
    out["np_parent"] = _num(inc, "PARENT_NETPROFIT") or _num(main, "PARENTNETPROFIT")
    out["np_yoy"] = _num(main, "PARENTNETPROFITTZ")
    out["np_deduct"] = _num(inc, "DEDUCT_PARENT_NETPROFIT") or _num(main, "KCFJCXSYJLR")
    out["np_deduct_yoy"] = _num(main, "KCFJCXSYJLRTZ")
    out["eps_basic"] = _num(main, "EPSJB")

    # 质量比率（百分数值/倍数口径见 DDL COMMENT；骨架不换算）
    out["roe_weight"] = _num(main, "ROEJQ")
    out["gross_margin"] = _num(main, "XSMLL")
    out["net_margin"] = _num(main, "XSJLL")
    out["debt_asset_ratio"] = _num(main, "ZCFZL") or _num(bal, "DEBT_ASSET_RATIO")
    out["current_ratio"] = _num(bal, "CURRENT_RATIO")          # 口径待核，先存原值
    out["cash_ratio"] = _num(main, "CASH_RATIO")
    out["inv_turnover"] = _num(main, "CHZZL")

    # 现金流（元,累计）
    out["ocf"] = _num(cf, "NETCASH_OPERATE")
    npv = out["np_parent"]
    if out["ocf"] is not None and npv:
        out["ocf_to_np"] = out["ocf"] / npv
    out["sales_cash"] = _num(cf, "SALES_SERVICES")

    # 资产负债（元,时点；工业口径,金融置空由 is_financial 标记）
    out["cash_monetary"] = _num(bal, "MONETARYFUNDS")
    out["accounts_receivable"] = _num(bal, "ACCOUNTS_RECE")
    out["inventory"] = _num(bal, "INVENTORY")
    out["fixed_asset"] = _num(bal, "FIXED_ASSET")
    out["accounts_payable"] = _num(bal, "ACCOUNTS_PAYABLE")
    out["total_assets"] = _num(bal, "TOTAL_ASSETS")
    out["total_liab"] = _num(bal, "TOTAL_LIABILITIES")
    out["total_equity"] = _num(bal, "TOTAL_EQUITY")

    # 金融专用（仅金融行有值；EV/PEV 无源字段，不采）
    out["fin_loans"] = _num(main, "GROSSLOANS")
    out["fin_deposits"] = _num(main, "TOTALDEPOSITS")
    out["fin_npl_ratio"] = _num(main, "NONPERLOAN")
    out["fin_car"] = _num(main, "FIRST_ADEQUACY_RATIO")
    out["fin_nbv_life"] = _num(main, "NBV_LIFE")
    out["fin_nbv_rate"] = _num(main, "NBV_RATE")

    # 金融裁剪：金融行清空工业经营/应收存货科目；非金融行清空金融专用列，防源错位污染
    if out["is_financial"]:
        for c in ("accounts_receivable", "inventory", "fixed_asset",
                  "accounts_payable", "sales_cash"):
            out[c] = None
    else:
        for c in ("fin_loans", "fin_deposits", "fin_npl_ratio", "fin_car",
                  "fin_nbv_life", "fin_nbv_rate"):
            out[c] = None

    out["source"] = "EM_DATACENTER"
    out["raw_json"] = ec.raw_json({"main": main, "income": inc,
                                   "balance": bal, "cashflow": cf})
    return out


def main():
    dry = ec.env_flag("FIN_DRY_RUN", True)
    limit = ec.env_int("FIN_LIMIT", 20)
    code = os.environ.get("FIN_CODE", "").strip()
    dates = [d.strip() for d in os.environ.get("FIN_REPORT_DATES", "")
             .replace(" ", "").split(",") if d.strip()]
    lookback = ec.env_int("FIN_LOOKBACK_YEARS", 5)
    if not dates and lookback > 0:
        dates = _lookback_dates(lookback)
    source = os.environ.get("FIN_SOURCE", "all").strip().lower()
    keys = ["main", "income", "balance", "cashflow"] if source == "all" else [source]

    # 实测(2026-11-10)：四张财务报表仅接受 REPORT_DATE 服务端过滤；SECURITY_CODE 触发
    # “参数预处理错误”，且不支持双条件拼接；FIN_CODE 改为客户端过滤，不进服务端 filter。
    # 2026-11-16：历史期走本地缓存，仅未命中/强制刷新才请求网络，日常增量只拉最新期。
    force = ec.env_flag("FIN_FORCE_REFRESH", False)
    period_dates = dates or [None]
    cache_hits = cache_miss = 0

    bucket = {}
    report_codes = {}
    for k in keys:
        n = 0
        kept_code = 0
        for d in period_dates:
            # 拉取层恒全量翻页(max_rows=None)：跨表对齐必须基于完整 code 集合；
            # FIN_LIMIT 只在写库段截断最终写入条数(见 main 尾部)，不在此处截断，
            # 否则各报表分页排序不同会导致 code 集合互不重叠(2026-11-13 探针: head500 交集仅 13/1)。
            if d:
                rows, from_cache = _fetch_period(k, d, force=force)
                if from_cache:
                    cache_hits += 1
                else:
                    cache_miss += 1
            else:
                rows = ec.dc_fetch(REPORTS[k], max_rows=None)
            n += len(rows)
            for r in rows:
                if code and r.get("SECURITY_CODE") != code:
                    continue
                kept_code += 1
                kk = (r.get("SECURITY_CODE"), ec.to_date(r.get("REPORT_DATE")))
                bucket.setdefault(kk, {})[k] = r
        report_codes[k] = {kk for kk, b in bucket.items() if k in b}
        ec.log(TAG, "report=%s rows=%d code_match=%d codes=%d dry=%s code=%s dates=%d"
               % (k, n, kept_code, len(report_codes[k]), dry, code or "-", len(dates)))

    ec.log(TAG, "cache namespace=fin_cache hits=%d miss=%d force_refresh=%s"
           % (cache_hits, cache_miss, force))

    only_a = ec.env_flag("FIN_A_SHARE_ONLY", True)
    merged = [merge_one(b) for b in bucket.values()]
    pre = len(merged)
    if only_a:
        merged = [m for m in merged if ec.is_a_share(m["code"])]
    merged.sort(key=lambda m: (m["report_date"] or "", m["code"] or ""))
    full = sum(1 for b in bucket.values()
               if all(x in b for x in ("main", "income", "balance", "cashflow")))
    # DRY 可观测性：金融/非金融行数、金融列非空行、关键科目缺失计数（不写库、不改口径）
    fin_n = sum(1 for m in merged if m["is_financial"] == 1)
    fin_col_row = sum(1 for m in merged
                      if any(m[c] is not None for c in
                             ("fin_loans", "fin_deposits", "fin_npl_ratio", "fin_car",
                              "fin_nbv_life", "fin_nbv_rate")))
    ocf_null = sum(1 for m in merged if m["ocf"] is None)
    asset_null = sum(1 for m in merged if m["total_assets"] is None)
    ec.log(TAG, "merged_groups=%d four_table_full=%d a_share_only=%s kept=%d dropped=%d dry_run=%s"
           % (pre, full, only_a, len(merged), pre - len(merged), dry))
    ec.log(TAG, "quality fin_rows=%d fin_col_nonnull_rows=%d ocf_null=%d total_assets_null=%d"
           % (fin_n, fin_col_row, ocf_null, asset_null))

    if dry:
        for m in sorted(merged, key=lambda m: m["report_date"] or "", reverse=True)[:3]:
            print(json.dumps({k: v for k, v in m.items() if v not in (None, "")},
                             ensure_ascii=False, default=str))
        ec.log(TAG, "DRY_RUN 未写库；正式流程：备份 -> gap_financial_ddl_review.sql 建表 -> "
                    "灰度 FIN_LIMIT -> 替换为 ON DUPLICATE KEY UPDATE 后放量")
        return

    # —— 写库段：表不存在即中止；灰度 FIN_LIMIT 仅截断最终写入条数，不影响上方对齐统计 ——
    if limit:
        merged = merged[:limit]
    conn = ec.conn()
    cur = conn.cursor()
    if not ec.table_exists(cur, TABLE):
        ec.log(TAG, "目标表 %s 不存在：先执行 gap_financial_ddl_review.sql 建表，已中止写库" % TABLE)
        conn.close()
        return
    upd = [c for c in COLS if c not in ("code", "report_date")]
    n = ec.upsert_many(cur, TABLE, COLS, merged, update_columns=upd)
    conn.commit()
    conn.close()
    ec.log(TAG, "upsert rows=%d (ON DUPLICATE KEY UPDATE; PK code+report_date)" % n)


if __name__ == "__main__":
    main()
