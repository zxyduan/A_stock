#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据库连接与幂等写库工具（pymysql）。

- 连接参数复用 database.py 的环境变量约定
- 写入统一 INSERT IGNORE / ON DUPLICATE KEY UPDATE，保证重跑幂等、断点可续
- 数值 NaN/NaT 统一转 None，避免脏值入库
"""
import math
import os
from datetime import datetime

import pymysql

CONV_DATE = ("%Y-%m-%d",)


def get_conn():
    return pymysql.connect(
        host=os.environ.get("db_host", "127.0.0.1"),
        user=os.environ.get("db_user", "root"),
        password=os.environ.get("db_password", "root"),
        database=os.environ.get("db_database", "instockdb"),
        port=int(os.environ.get("db_port", 3306)),
        charset="utf8mb4",
        autocommit=False,
    )


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    return v


def _placeholders(n):
    return ",".join(["%s"] * n)


def insert_ignore(conn, table, columns, rows, batch=2000):
    """幂等追加：主键冲突跳过。返回实际写入行数。"""
    if not rows:
        return 0
    sql = f"INSERT IGNORE INTO `{table}` ({','.join(f'`{c}`' for c in columns)}) " \
          f"VALUES ({_placeholders(len(columns))})"
    total = 0
    with conn.cursor() as cur:
        for i in range(0, len(rows), batch):
            data = [[_clean(v) for v in row] for row in rows[i:i + batch]]
            total += cur.executemany(sql, data)
    conn.commit()
    return total


def upsert(conn, table, columns, rows, update_cols, batch=2000):
    """主键冲突则刷新 update_cols；用于复权/当日截面重刷。"""
    if not rows:
        return 0
    update = ",".join(f"`{c}`=VALUES(`{c}`)" for c in update_cols)
    sql = f"INSERT INTO `{table}` ({','.join(f'`{c}`' for c in columns)}) " \
          f"VALUES ({_placeholders(len(columns))}) ON DUPLICATE KEY UPDATE {update}"
    total = 0
    with conn.cursor() as cur:
        for i in range(0, len(rows), batch):
            data = [[_clean(v) for v in row] for row in rows[i:i + batch]]
            total += cur.executemany(sql, data)
    conn.commit()
    return total


def query(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def table_exists(conn, table):
    return bool(query(
        conn,
        "SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s",
        (table,)))


def max_value(conn, table, column, where=""):
    sql = f"SELECT MAX(`{column}`) FROM `{table}` {where}"
    r = query(conn, sql)
    return r[0][0] if r else None


def to_code(ts_code):
    """000001.SZ -> 000001。"""
    return str(ts_code).split(".")[0]


def to_date(yyyymmdd):
    s = str(yyyymmdd)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def is_a_share(code):
    return str(code).startswith(tuple(("000", "001", "002", "003",
                                      "300", "301", "600", "601", "603", "605", "688")))
