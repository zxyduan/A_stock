#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运维只读小工具：从 stdin 读 SQL（可多条，以 ; 结尾），用 db.py 连接并 TSV 打印。
用法： Get-Content q.sql -Raw | ssh ... "docker exec -i -w <job> InStock python3 q.py"
仅用于 SELECT/SHOW；非查询语句会执行并提交（谨慎）。
"""
import sys
import db


def main():
    raw_lines = [ln for ln in sys.stdin.read().splitlines()
                 if ln.strip() and not ln.strip().startswith("--")]
    statements = "\n".join(raw_lines).split(";")
    conn = db.get_conn()
    try:
        for stmt in statements:
            stmt = stmt.strip()
            if not stmt:
                continue
            print("### " + " ".join(stmt.split())[:160])
            try:
                rows = db.query(conn, stmt)
                for r in rows:
                    print("\t".join("NULL" if v is None else str(v) for v in r))
                print(f"({len(rows)} rows)")
                conn.commit()
            except Exception as e:
                print("ERROR:", e)
                conn.rollback()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
