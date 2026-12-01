#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tushare 批量拉取代表性 ETF 日线并幂等写入 cn_etf_daily_kline。

设计要点：
- 按交易日调用 fund_daily/fund_adj，全市场返回后用 etf_list.ETF_LIST 过滤；
- 成交额 fund_daily.amount 单位为千元，落库为元（×1000）；volume 单位为手；
- qfq 价格 = 原始价格 × 当日 adj_factor / 最新交易日 adj_factor；
- 默认 dry-run，只有显式 --apply 才写库；
- 写入前把目标区间旧行导出为 CSV，写入后回查校验；
- turnover 暂不从 Tushare 覆盖，更新时保留库内已有换手率；
- 不删除任何行，不做 DDL 变更（表不存在时仅执行原有 CREATE TABLE IF NOT EXISTS）。

手动示例：
  python pull_etf_tushare.py --date 20261126 --codes 510300,159915,511990
  python pull_etf_tushare.py --days 10 --apply
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import config
import db
from etf_list import ETF_LIST
from ratelimit import RateLimiter
from tushare_config import get_pro

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

ADJUST = "qfq"
SOURCE = "tushare"
API_RETRY = 3
API_RETRY_BASE_WAIT = 2.0
# 与现有表字段顺序保持一致；turnover 不参与 ON DUPLICATE KEY UPDATE。
COLUMNS = [
    "code", "name", "date", "adjust", "open", "close", "high", "low",
    "volume", "amount", "amplitude", "p_change", "change_amount", "turnover",
    "source",
]
UPDATE_COLUMNS = [
    "name", "open", "close", "high", "low", "volume", "amount",
    "amplitude", "p_change", "change_amount", "source",
]
# 字段: (列索引, 绝对误差, 相对误差)。金额允许千元源精度带来的 1000 元级误差。
COMPARE_RULES: Dict[str, Tuple[int, float, float]] = {
    "open": (4, 0.0011, 1e-7),
    "close": (5, 0.0011, 1e-7),
    "high": (6, 0.0011, 1e-7),
    "low": (7, 0.0011, 1e-7),
    "volume": (8, 1.0, 1e-6),
    "amount": (9, 1000.0, 1e-6),
    "amplitude": (10, 0.02, 1e-6),
    "p_change": (11, 0.015, 1e-6),
    "change_amount": (12, 0.002, 1e-6),
}

NAME_MAP: Dict[str, str] = dict(ETF_LIST)
WORK_DIR = Path(__file__).resolve().parent / "work"


def to_ts_code(code: str) -> str:
    """5 开头为上交所基金，其余按深交所基金处理。"""
    return f"{code}.SH" if code.startswith("5") else f"{code}.SZ"


def to_iso_date(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def to_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def close_number(a: Any, b: Any, abs_tol: float, rel_tol: float) -> bool:
    left = to_float(a)
    right = to_float(b)
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    return math.isclose(left, right, abs_tol=abs_tol, rel_tol=rel_tol)


def call_api(rate_limiter: RateLimiter, func: Any, **kwargs: Any) -> Any:
    """带限流和有限重试的 Tushare 调用。"""
    last_error: Optional[Exception] = None
    for attempt in range(1, API_RETRY + 1):
        rate_limiter.acquire()
        try:
            result = func(**kwargs)
            if result is None:
                raise RuntimeError("接口返回 None")
            return result
        except Exception as exc:  # 重试需要覆盖网络/限流/临时服务错误
            last_error = exc
            if attempt >= API_RETRY:
                break
            wait_seconds = API_RETRY_BASE_WAIT ** attempt
            logging.warning(
                "Tushare 调用失败(%s 第%d/%d次)：%s；%.1fs 后重试",
                getattr(func, "__name__", str(func)), attempt, API_RETRY,
                exc, wait_seconds,
            )
            time.sleep(wait_seconds)
    raise RuntimeError(f"Tushare 调用失败：{last_error}") from last_error


def trade_days_between(pro: Any, start_yyyymmdd: str, end_yyyymmdd: str) -> List[str]:
    cal = call_api(
        RateLimiter(config.MAX_CALLS_PER_MIN),
        pro.trade_cal,
        exchange="SSE",
        start_date=start_yyyymmdd,
        end_date=end_yyyymmdd,
    )
    days = [
        str(row.cal_date)
        for row in cal.itertuples(index=False)
        if str(row.is_open) in ("1", "1.0")
    ]
    return sorted(days)


def latest_completed_trade_day(pro: Any, now: Optional[datetime] = None) -> str:
    """17:00 前默认取上一交易日，避免盘中把未完成日 K 当日线写入。"""
    current = now or datetime.now()
    end_date = current.date()
    if current.hour < 17:
        end_date -= timedelta(days=1)
    start_date = end_date - timedelta(days=25)
    days = trade_days_between(
        pro, start_date.strftime("%Y%m%d"), end_date.strftime("%Y%m%d")
    )
    if not days:
        raise RuntimeError("无法定位最近已完成交易日")
    return days[-1]


def resolve_target_days(
    pro: Any,
    trade_day: Optional[str],
    days: Optional[int],
    start_date: Optional[str],
    end_date: Optional[str],
) -> List[str]:
    if trade_day:
        day = str(trade_day)
        calendar_days = trade_days_between(pro, day, day)
        if day not in calendar_days:
            raise ValueError(f"{day} 不是交易日")
        return [day]

    if bool(start_date) != bool(end_date):
        raise ValueError("--start-date 与 --end-date 必须同时提供")
    if start_date and end_date:
        if start_date > end_date:
            raise ValueError("start-date 不能晚于 end-date")
        return trade_days_between(pro, start_date, end_date)

    count = days or 1
    if count <= 0:
        raise ValueError("--days 必须为正整数")
    latest = latest_completed_trade_day(pro)
    latest_date = datetime.strptime(latest, "%Y%m%d").date()
    range_start = (latest_date - timedelta(days=count * 2 + 20)).strftime("%Y%m%d")
    all_days = trade_days_between(pro, range_start, latest)
    if len(all_days) < count:
        raise RuntimeError(f"交易日历不足 {count} 天")
    return all_days[-count:]


def resolve_codes(codes: Optional[str]) -> List[str]:
    if not codes:
        return list(NAME_MAP)
    selected = [part.strip() for part in codes.split(",") if part.strip()]
    unknown = sorted(code for code in selected if code not in NAME_MAP)
    if unknown:
        raise ValueError(f"不在 ETF_LIST 中的代码：{unknown}")
    return selected


def build_row(
    record: Dict[str, Any],
    code: str,
    trade_day: str,
    factor: float,
    denominator: float,
) -> Tuple[Optional[List[Any]], Optional[str]]:
    """把 Tushare 原始行情和因子转换为库内行；返回 (row, error)。"""
    ratio = factor / denominator
    open_raw = to_float(record.get("open"))
    high_raw = to_float(record.get("high"))
    low_raw = to_float(record.get("low"))
    close_raw = to_float(record.get("close"))
    pre_close = to_float(record.get("pre_close"))
    volume = to_float(record.get("vol"))
    amount_thousand = to_float(record.get("amount"))
    pct_chg = to_float(record.get("pct_chg"))
    change_raw = to_float(record.get("change"))

    required = {
        "open": open_raw, "high": high_raw, "low": low_raw, "close": close_raw,
        "vol": volume, "amount": amount_thousand,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        return None, f"{trade_day} {code} 字段缺失: {','.join(missing)}"
    assert open_raw is not None and high_raw is not None
    assert low_raw is not None and close_raw is not None
    assert volume is not None and amount_thousand is not None

    if min(open_raw, high_raw, low_raw, close_raw) <= 0:
        return None, f"{trade_day} {code} 价格非正数"
    if high_raw < max(open_raw, close_raw) or low_raw > min(open_raw, close_raw):
        return None, f"{trade_day} {code} OHLC 关系异常"
    if volume < 0 or amount_thousand < 0:
        return None, f"{trade_day} {code} 量额为负"

    amplitude = None
    if pre_close and pre_close > 0:
        amplitude = (high_raw - low_raw) / pre_close * 100.0
    change_amount = change_raw * ratio if change_raw is not None else None

    row = [
        code,
        NAME_MAP.get(code),
        to_iso_date(trade_day),
        ADJUST,
        open_raw * ratio,
        close_raw * ratio,
        high_raw * ratio,
        low_raw * ratio,
        volume,
        amount_thousand * 1000.0,
        amplitude,
        pct_chg,
        change_amount,
        None,  # turnover：Tushare fund_daily 不提供，更新时保留旧值
        SOURCE,
    ]
    return row, None


def fetch_day_rows(
    pro: Any,
    rate_limiter: RateLimiter,
    trade_day: str,
    codes: Sequence[str],
    denominator_map: Dict[str, float],
    denominator_day: str,
) -> Tuple[List[List[Any]], List[str], Dict[str, float]]:
    daily_df = call_api(rate_limiter, pro.fund_daily, trade_date=trade_day)
    adj_df = call_api(rate_limiter, pro.fund_adj, trade_date=trade_day)

    ts_codes = {to_ts_code(code) for code in codes}
    daily_df = daily_df[daily_df["ts_code"].isin(ts_codes)]
    adj_map = {
        str(row.ts_code).split(".")[0]: to_float(row.adj_factor)
        for row in adj_df.itertuples(index=False)
    }

    rows: List[List[Any]] = []
    failures: List[str] = []
    factors_used: Dict[str, float] = {}
    returned_codes = set()

    for record in daily_df.to_dict("records"):
        code = str(record.get("ts_code", "")).split(".")[0]
        if code not in NAME_MAP or code not in set(codes):
            continue
        returned_codes.add(code)

        factor = adj_map.get(code)
        denominator = denominator_map.get(code)
        # 最新日因子表偶发未覆盖时，当日因子可作为自身分母（ratio=1）。
        if denominator is None and trade_day == denominator_day and factor is not None:
            denominator = factor
        if factor is None or denominator is None or denominator == 0:
            failures.append(f"{trade_day} {code} 缺少复权因子")
            continue

        factors_used[code] = factor
        row, error = build_row(record, code, trade_day, factor, denominator)
        if error:
            failures.append(error)
            continue
        if row is not None:
            rows.append(row)

    missing_codes = sorted(set(codes) - returned_codes)
    for code in missing_codes:
        failures.append(f"{trade_day} {code} fund_daily 无数据")

    return rows, failures, factors_used


def row_to_dict(row: Sequence[Any]) -> Dict[str, Any]:
    return dict(zip(COLUMNS, row))


def fetch_existing(
    conn: Any,
    codes: Sequence[str],
    start_day: str,
    end_day: str,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    start_iso = to_iso_date(start_day)
    end_iso = to_iso_date(end_day)
    placeholders = ",".join(["%s"] * len(codes))
    sql = f"""
        SELECT code, date, name, open, close, high, low, volume, amount,
               amplitude, p_change, change_amount, turnover, source
        FROM cn_etf_daily_kline
        WHERE adjust=%s AND date BETWEEN %s AND %s
          AND code IN ({placeholders})
    """
    params = [ADJUST, start_iso, end_iso, *codes]
    with conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [item[0] for item in cur.description]
        result: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for values in cur.fetchall():
            item = dict(zip(columns, values))
            key = (item["code"], to_iso_date(item["date"]))
            item["date"] = to_iso_date(item["date"])
            result[key] = item
    return result


def classify_row(
    row: Sequence[Any],
    existing: Optional[Dict[str, Any]],
) -> Tuple[str, Dict[str, Any]]:
    candidate = row_to_dict(row)
    if existing is None:
        return "insert", {}

    diffs: Dict[str, Any] = {}
    for field, (index, abs_tol, rel_tol) in COMPARE_RULES.items():
        new_value = row[index]
        old_value = existing.get(field)
        if not close_number(new_value, old_value, abs_tol, rel_tol):
            diffs[field] = {"old": old_value, "new": new_value}

    if diffs:
        return "update", diffs
    return "same", {}


def backup_existing_rows(
    conn: Any,
    codes: Sequence[str],
    start_day: str,
    end_day: str,
    backup_dir: Path,
) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / "before_rows.csv"
    placeholders = ",".join(["%s"] * len(codes))
    sql = f"""
        SELECT * FROM cn_etf_daily_kline
        WHERE adjust=%s AND date BETWEEN %s AND %s
          AND code IN ({placeholders})
        ORDER BY date, code
    """
    params = [ADJUST, to_iso_date(start_day), to_iso_date(end_day), *codes]
    with conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [item[0] for item in cur.description]
        rows = cur.fetchall()

    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([to_iso_date(value) if isinstance(value, (date, datetime)) else value
                             for value in row])
    logging.info("旧行备份：%s（%d 行）", path, len(rows))
    return path


def ensure_table(conn: Any) -> None:
    ddl = """CREATE TABLE IF NOT EXISTS `cn_etf_daily_kline` (
      `code` varchar(10) NOT NULL, `name` varchar(32), `date` date NOT NULL,
      `adjust` varchar(4) NOT NULL DEFAULT 'qfq',
      `open` double, `close` double, `high` double, `low` double,
      `volume` double COMMENT '手', `amount` double COMMENT '元',
      `amplitude` double, `p_change` double, `change_amount` double, `turnover` double,
      `source` varchar(16),
      PRIMARY KEY (`code`,`date`,`adjust`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
    with conn.cursor() as cur:
        cur.execute(ddl)
    conn.commit()


def verify_written(
    conn: Any,
    rows: Sequence[Sequence[Any]],
) -> List[str]:
    if not rows:
        return []
    dates = sorted({row[2] for row in rows})
    codes = sorted({row[0] for row in rows})
    existing = fetch_existing(conn, codes, dates[0], dates[-1])
    mismatches: List[str] = []
    for row in rows:
        key = (row[0], row[2])
        old = existing.get(key)
        if old is None:
            mismatches.append(f"{key[1]} {key[0]} 写入后查询不到")
            continue
        _, diffs = classify_row(row, old)
        if diffs:
            mismatches.append(f"{key[1]} {key[0]} 回查不一致: {sorted(diffs)}")
    return mismatches


def write_audit(audit: Dict[str, Any], audit_dir: Path) -> Path:
    audit_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = audit_dir / f"etf_tushare_audit_{stamp}.json"
    path.write_text(json.dumps(audit, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
    return path


def run(
    trade_day: Optional[str] = None,
    *,
    days: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    codes: Optional[str] = None,
    apply: bool = False,
    denom_date: Optional[str] = None,
) -> List[str]:
    """拉取并可选写入 ETF 日线；返回失败项列表。"""
    selected_codes = resolve_codes(codes)
    pro = get_pro()
    rate_limiter = RateLimiter(config.MAX_CALLS_PER_MIN)
    target_days = resolve_target_days(
        pro, trade_day, days, start_date, end_date
    )
    denominator_day = denom_date or latest_completed_trade_day(pro)

    denom_df = call_api(rate_limiter, pro.fund_adj, trade_date=denominator_day)
    denominator_map = {
        str(row.ts_code).split(".")[0]: to_float(row.adj_factor)
        for row in denom_df.itertuples(index=False)
    }
    missing_denom = sorted(code for code in selected_codes
                           if denominator_map.get(code) is None)
    if missing_denom:
        raise RuntimeError(f"最新因子日 {denominator_day} 缺少: {missing_denom}")

    logging.info(
        "ETF Tushare 任务开始：dates=%s..%s（%d日），codes=%d，apply=%s，denom=%s",
        target_days[0], target_days[-1], len(target_days),
        len(selected_codes), apply, denominator_day,
    )

    all_rows: List[List[Any]] = []
    failures: List[str] = []
    factors_by_code: Dict[str, set] = {code: set() for code in selected_codes}
    day_summaries: List[Dict[str, Any]] = []

    for day in target_days:
        try:
            rows, day_failures, factors = fetch_day_rows(
                pro, rate_limiter, day, selected_codes,
                denominator_map, denominator_day,
            )
        except Exception as exc:
            logging.exception("交易日 %s 拉取失败：%s", day, exc)
            failures.append(f"{day} API失败: {exc}")
            day_summaries.append({"date": day, "fetched": 0, "failures": [str(exc)]})
            continue

        all_rows.extend(rows)
        failures.extend(day_failures)
        for code, factor in factors.items():
            factors_by_code.setdefault(code, set()).add(factor)
        day_summaries.append({
            "date": day,
            "fetched": len(rows),
            "failures": day_failures,
        })
        logging.info("交易日 %s：构造 %d 行，失败 %d", day, len(rows), len(day_failures))

    if not all_rows:
        logging.error("没有可写入行；失败项：%s", failures[:20])
        return failures or ["无数据"]

    conn = db.get_conn()
    try:
        ensure_table(conn)
        start_day = target_days[0]
        end_day = target_days[-1]
        existing = fetch_existing(conn, selected_codes, start_day, end_day)

        inserts: List[List[Any]] = []
        updates: List[List[Any]] = []
        same_count = 0
        changes: List[Dict[str, Any]] = []

        for row in all_rows:
            key = (row[0], row[2])
            action, diffs = classify_row(row, existing.get(key))
            if action == "insert":
                inserts.append(row)
                changes.append({"key": key, "action": action})
            elif action == "update":
                updates.append(row)
                changes.append({"key": key, "action": action, "diffs": diffs})
            else:
                same_count += 1

        factor_changed_codes = sorted(
            code for code, values in factors_by_code.items() if len(values) > 1
        )
        audit: Dict[str, Any] = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "apply": apply,
            "dates": target_days,
            "codes": selected_codes,
            "denominator_date": denominator_day,
            "factor_changed_codes": factor_changed_codes,
            "counts": {
                "fetched": len(all_rows),
                "insert": len(inserts),
                "update": len(updates),
                "same": same_count,
                "failures": len(failures),
            },
            "day_summaries": day_summaries,
            "changes": changes,
            "failures": failures,
        }

        logging.info(
            "dry-run 比对：新增 %d，更新 %d，一致 %d，失败 %d；因子变化代码 %s",
            len(inserts), len(updates), same_count, len(failures),
            factor_changed_codes or "无",
        )
        for change in changes[:10]:
            logging.info("差异样例 %s", change)

        if not apply:
            audit_path = write_audit(audit, WORK_DIR / "dry_run")
            logging.info("dry-run 明细：%s", audit_path)
            return failures

        backup_path = backup_existing_rows(
            conn, selected_codes, start_day, end_day,
            WORK_DIR / "etf_tushare_backups" / datetime.now().strftime("%Y%m%d-%H%M%S"),
        )
        to_write = inserts + updates
        written = db.upsert(
            conn, "cn_etf_daily_kline", COLUMNS, to_write, UPDATE_COLUMNS
        )
        logging.info("upsert 提交完成，驱动返回影响行数 %d，候选写入 %d", written, len(to_write))

        mismatches = verify_written(conn, to_write)
        if mismatches:
            failures.extend(mismatches)
            logging.error("回查发现 %d 个不一致，样例：%s",
                          len(mismatches), mismatches[:10])

        audit["counts"]["db_affected_rows"] = written
        audit["backup_csv"] = str(backup_path)
        audit["verify_mismatches"] = mismatches
        audit_path = write_audit(audit, WORK_DIR / "apply")
        logging.info("写入审计：%s", audit_path)
    finally:
        conn.close()

    logging.info(
        "ETF 抓取完成(Tushare)：候选 %d，新增 %d，更新 %d，一致 %d，失败 %d",
        len(all_rows), len(inserts), len(updates), same_count, len(failures),
    )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Tushare ETF 日线批量补数/日更")
    parser.add_argument("date_pos", nargs="?", help="单个交易日 YYYYMMDD")
    parser.add_argument("--date", dest="date_opt", help="单个交易日 YYYYMMDD")
    parser.add_argument("--days", type=int, help="最近 N 个已完成交易日")
    parser.add_argument("--start-date", help="起始交易日 YYYYMMDD")
    parser.add_argument("--end-date", help="结束交易日 YYYYMMDD")
    parser.add_argument("--codes", help="逗号分隔的 6 位 ETF 代码，默认 40 只")
    parser.add_argument("--apply", action="store_true", help="实际写库；默认只 dry-run")
    parser.add_argument("--denom-date", help="前复权分母交易日，默认最近已完成交易日")
    args = parser.parse_args()

    trade_day = args.date_opt or args.date_pos
    failures = run(
        trade_day,
        days=args.days,
        start_date=args.start_date,
        end_date=args.end_date,
        codes=args.codes,
        apply=args.apply,
        denom_date=args.denom_date,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
