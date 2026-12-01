#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""InStock 盘后数据质量巡检（只读）。

输出 TSV：severity/check/metric/value/expected/detail。
退出码：存在 FAIL 时为 1；只有 WARN/INFO 时为 0。
不写数据库、不发消息；由 monitor_alert.sh 决定是否合并进飞书告警。
"""
from __future__ import annotations

import argparse
import statistics
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

SEV_ORDER = {"OK": 0, "INFO": 1, "WARN": 2, "FAIL": 3}
Row = List[str]
Result = Tuple[str, str, str, str, str, str]

DB_PREFIX = [
    "docker", "exec", "-i", "InStockDbService", "mariadb",
    "-uroot", "-proot", "instockdb",
    "--default-character-set=utf8mb4", "-N", "-B",
]
SENT_DIR = Path("/data/instock/ops/monitor/logs/sent")

# key, table, date_column, date_mismatch_severity, min_count, low_count_severity
COUNT_SPECS = [
    ("raw_daily", "ts_raw_daily", "trade_date", "FAIL", 4500, "WARN"),
    ("daily_basic", "ts_raw_daily_basic", "trade_date", "FAIL", 4500, "WARN"),
    ("moneyflow", "ts_raw_moneyflow", "trade_date", "FAIL", 4500, "WARN"),
    ("stk_limit", "ts_stk_limit", "trade_date", "FAIL", 4500, "WARN"),
    ("adj_factor", "ts_adj_factor", "trade_date", "FAIL", 4500, "WARN"),
    ("industry_daily", "ts_industry_daily", "trade_date", "FAIL", 80, "WARN"),
    ("signal_industry", "ts_signal_industry", "trade_date", "FAIL", 180, "WARN"),
    ("signal_stock", "ts_signal_stock", "trade_date", "FAIL", 1, "FAIL"),
    ("resonance", "ts_resonance_daily", "trade_date", "FAIL", 1, "FAIL"),
    ("index_daily", "ts_index_daily", "trade_date", "FAIL", 8, "WARN"),
    ("etf_daily", "cn_etf_daily_kline", "date", "WARN", 38, "WARN"),
]


def validate_date(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if len(value) != 8 or not value.isdigit():
        raise ValueError("date must be YYYYMMDD")
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}"


def sql_date(value: str) -> str:
    """value is produced by validate_date() or DB MAX(), not free user input."""
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise ValueError(f"unsafe date value: {value!r}")
    return f"'{value}'"


def query(sql: str, timeout: int = 120) -> List[Row]:
    proc = subprocess.run(
        DB_PREFIX,
        input=sql,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    rows: List[Row] = []
    for line in proc.stdout.splitlines():
        if line:
            rows.append(line.split("\t"))
    return rows


def scalar(sql: str) -> str:
    rows = query(sql)
    if not rows or not rows[0]:
        return ""
    return rows[0][0]


def add(results: List[Result], severity: str, check: str, metric: str,
        value: object, expected: str, detail: str = "") -> None:
    results.append((
        severity, check, metric, str(value), expected,
        detail.replace("\t", " ").replace("\n", " ")[:500],
    ))


def latest_date_count(table: str, date_col: str) -> Tuple[str, int]:
    rows = query(
        f"SELECT MAX({date_col}), COUNT(*) FROM {table} "
        f"WHERE {date_col}=(SELECT MAX({date_col}) FROM {table});"
    )
    if not rows or not rows[0] or rows[0][0] in ("", "NULL"):
        return "", 0
    return rows[0][0], int(rows[0][1])


def median_recent_count(table: str, date_col: str, days: int = 20) -> float:
    rows = query(
        f"""
        SELECT COUNT(*) FROM {table}
        WHERE {date_col} >= (
          SELECT MIN({date_col}) FROM (
            SELECT DISTINCT {date_col} FROM {table}
            ORDER BY {date_col} DESC LIMIT {int(days)}
          ) recent
        )
        GROUP BY {date_col};
        """
    )
    counts = [int(r[0]) for r in rows if r and r[0] not in ("", "NULL")]
    if not counts:
        return 0.0
    return float(statistics.median(counts))


def check_dates_and_counts(results: List[Result], forced_date: Optional[str]) -> str:
    if forced_date:
        raw_date = forced_date
    else:
        raw_date, raw_count = latest_date_count("ts_raw_daily", "trade_date")
        if not raw_date:
            add(results, "FAIL", "date_alignment", "raw_daily", "EMPTY",
                "non-empty latest date", "ts_raw_daily has no trade_date")
            return ""
        add(results, "OK", "latest_date", "raw_daily", raw_date, "reference date")

    for key, table, col, mismatch_sev, min_count, low_sev in COUNT_SPECS:
        try:
            date_value, count = latest_date_count(table, col)
        except Exception as exc:  # keep all checks running; report as FAIL
            add(results, "FAIL", "query_error", key, "ERROR", table, str(exc))
            continue

        if not date_value:
            add(results, "FAIL", "empty_table", key, 0, f">={min_count}", table)
            continue

        if date_value != raw_date:
            add(
                results, mismatch_sev, "date_alignment", key, date_value,
                raw_date, f"{table}.{col} latest date differs",
            )
        else:
            add(results, "OK", "date_alignment", key, date_value, raw_date)

        if count == 0:
            add(results, "FAIL", "row_count", key, count, f">={min_count}")
        elif count < min_count:
            add(results, low_sev, "row_count", key, count, f">={min_count}")
        else:
            add(results, "OK", "row_count", key, count, f">={min_count}")

    return raw_date


def check_median_drop(results: List[Result], raw_date: str) -> None:
    if not raw_date:
        return
    for key, table, col in (
        ("signal_stock", "ts_signal_stock", "trade_date"),
        ("resonance", "ts_resonance_daily", "trade_date"),
    ):
        try:
            latest = int(scalar(
                f"SELECT COUNT(*) FROM {table} WHERE {col}={sql_date(raw_date)};"
            ) or 0)
            median = median_recent_count(table, col)
        except Exception as exc:
            add(results, "WARN", "median_query_error", key, "ERROR", "20d median", str(exc))
            continue

        threshold = median * 0.5
        if latest <= 0:
            add(results, "FAIL", "median_drop", key, latest, f">{threshold:.0f}",
                f"20d_median={median:.0f}")
        elif latest < threshold:
            add(results, "WARN", "median_drop", key, latest, f">={threshold:.0f}",
                f"20d_median={median:.0f}")
        else:
            add(results, "OK", "median_drop", key, latest, f">={threshold:.0f}",
                f"20d_median={median:.0f}")


def null_rate(count: int, nulls: int) -> float:
    return 0.0 if count <= 0 else nulls / count


def check_nulls(results: List[Result], raw_date: str) -> None:
    if not raw_date:
        return
    date_sql = sql_date(raw_date)

    try:
        row = query(
            f"""
            SELECT COUNT(*),
                   SUM(close IS NULL), SUM(pct_chg IS NULL), SUM(amount IS NULL)
            FROM ts_raw_daily WHERE trade_date={date_sql};
            """
        )[0]
        n, close_null, pct_null, amount_null = map(int, row)
        for field, null_count, warn_rate, fail_rate in (
            ("close", close_null, 0.001, 0.01),
            ("pct_chg", pct_null, 0.001, 0.01),
            ("amount", amount_null, 0.001, 0.01),
        ):
            rate = null_rate(n, null_count)
            sev = "FAIL" if rate > fail_rate else "WARN" if rate > warn_rate else "OK"
            add(results, sev, "null_rate", f"raw_daily.{field}",
                f"{rate:.4%}", f"<=0.10% WARN / >1% FAIL",
                f"nulls={null_count}/{n}")
    except Exception as exc:
        add(results, "FAIL", "null_query_error", "raw_daily", "ERROR", "", str(exc))

    try:
        n, mf_null = map(int, query(
            f"SELECT COUNT(*), SUM(net_mf_amount IS NULL) "
            f"FROM ts_raw_moneyflow WHERE trade_date={date_sql};"
        )[0])
        rate = null_rate(n, mf_null)
        sev = "FAIL" if rate > 0.01 else "WARN" if rate > 0.001 else "OK"
        add(results, sev, "null_rate", "moneyflow.net_mf_amount",
            f"{rate:.4%}", "<=0.10% WARN / >1% FAIL", f"nulls={mf_null}/{n}")
    except Exception as exc:
        add(results, "FAIL", "null_query_error", "moneyflow", "ERROR", "", str(exc))

    try:
        n, pb_null, mv_null = map(int, query(
            f"SELECT COUNT(*), SUM(pb IS NULL), SUM(total_mv IS NULL) "
            f"FROM ts_raw_daily_basic WHERE trade_date={date_sql};"
        )[0])
        pb_rate = null_rate(n, pb_null)
        mv_rate = null_rate(n, mv_null)
        add(results, "WARN" if pb_rate > 0.05 else "OK", "null_rate",
            "daily_basic.pb", f"{pb_rate:.4%}", "<=5% WARN",
            f"nulls={pb_null}/{n}; negative-book stocks may have null PB")
        add(results, "WARN" if mv_rate > 0.01 else "OK", "null_rate",
            "daily_basic.total_mv", f"{mv_rate:.4%}", "<=1% WARN",
            f"nulls={mv_null}/{n}")
        add(results, "OK", "null_rate_skipped", "daily_basic.pe_ttm", "SKIPPED",
            "expected for losses", "PE null is not a data failure")
    except Exception as exc:
        add(results, "FAIL", "null_query_error", "daily_basic", "ERROR", "", str(exc))


def check_etf_duplicates(results: List[Result], raw_date: str) -> None:
    if not raw_date:
        return
    try:
        duplicate_groups = int(scalar(
            f"""
            SELECT COUNT(*) FROM (
              SELECT code, date, adjust, COUNT(*) AS c
              FROM cn_etf_daily_kline
              WHERE date={sql_date(raw_date)}
              GROUP BY code, date, adjust
              HAVING COUNT(*) > 1
            ) dup;
            """
        ) or 0)
        sev = "FAIL" if duplicate_groups else "OK"
        add(results, sev, "duplicate_key", "etf_daily", duplicate_groups,
            "0 duplicate groups")
    except Exception as exc:
        add(results, "FAIL", "duplicate_query_error", "etf_daily", "ERROR", "", str(exc))


def check_sent_marker(results: List[Result], raw_date: str) -> None:
    if not raw_date:
        return
    marker = SENT_DIR / f"{raw_date}.ok"
    # INFO only: monitor runs before digest, so absence can be normal at 17:50.
    add(results, "INFO", "sent_marker", "resonance_digest",
        "PRESENT" if marker.exists() else "PENDING", str(marker),
        "absence is normal before digest succeeds")


def run(forced_date: Optional[str]) -> List[Result]:
    results: List[Result] = []
    raw_date = check_dates_and_counts(results, forced_date)
    check_median_drop(results, raw_date)
    check_nulls(results, raw_date)
    check_etf_duplicates(results, raw_date)
    check_sent_marker(results, raw_date)
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="InStock read-only data quality check")
    parser.add_argument("--date", help="YYYYMMDD; default latest ts_raw_daily date")
    args = parser.parse_args(argv)

    try:
        forced_date = validate_date(args.date)
        results = run(forced_date)
    except Exception as exc:
        print("FAIL\tfatal\tdq_check\tERROR\t-\t" + str(exc))
        return 1

    print("severity\tcheck\tmetric\tvalue\texpected\tdetail")
    fail_count = warn_count = info_count = 0
    for severity, check, metric, value, expected, detail in results:
        print(f"{severity}\t{check}\t{metric}\t{value}\t{expected}\t{detail}")
        if severity == "FAIL":
            fail_count += 1
        elif severity == "WARN":
            warn_count += 1
        elif severity == "INFO":
            info_count += 1

    print(f"# summary fail={fail_count} warn={warn_count} info={info_count}")
    return 1 if fail_count else 0


if __name__ == "__main__":
    sys.exit(main())
