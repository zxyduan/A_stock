#!/bin/bash
# 启用扩池95只 + 对2026-11-27写状态基线（--no-send 不推送）。
# 基线失败自动把本批次停用回退。成功则保持 enabled=1，交当晚 cron。
set -uo pipefail
JOB_H=/data/instock/app/cache/tushare_jobs
JOB_C=/data/InStock/instock/cache/tushare_jobs
TOKEN_C=$JOB_C/tushare_token.txt
SRC=watchlist_expand_dividend_20261130.csv
DAY=20261127
TAG=20261130_preenable
CODES="$(cat "$JOB_H/expand_codes.txt")"
LOG=/data/instock/ops/monitor/logs/watch/enable_baseline_20261130.log
mkdir -p "$(dirname "$LOG")"

echo "== [1/4] 备份 cfg_watchlist / watch_alert_state =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e JOB_C="$JOB_C" -e TAG="$TAG" -w "$JOB_C" InStock python3 - <<'PY'
import csv, os
import db
jobc, tag = os.environ["JOB_C"], os.environ["TAG"]
conn = db.get_conn()
try:
    cur = conn.cursor()
    for tbl in ("cfg_watchlist", "watch_alert_state"):
        cur.execute(f"SELECT * FROM {tbl}")
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        path = f"{jobc}/{tbl}_{tag}.csv"
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)
        print(f"backup {tbl}: {len(rows)} rows -> {path}")
finally:
    conn.close()
PY

echo "== [2/4] 启用本批次 =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os
import db
src = os.environ["SRC"]
conn = db.get_conn()
try:
    cur = conn.cursor()
    cur.execute("UPDATE cfg_watchlist SET enabled=1 WHERE src_file=%s", (src,))
    conn.commit()
    print("enabled batch rows:", cur.rowcount)
    print("enabled by tag:", db.query(
        conn,
        "SELECT strategy_tag,COUNT(*) FROM cfg_watchlist WHERE enabled=1 GROUP BY strategy_tag ORDER BY 1"))
    print("enabled total:", db.query(
        conn, "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
finally:
    conn.close()
PY

disable_batch() {
  docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os, db
conn = db.get_conn()
try:
    cur = conn.cursor()
    cur.execute("UPDATE cfg_watchlist SET enabled=0 WHERE src_file=%s", (os.environ["SRC"],))
    conn.commit()
    print("ROLLBACK disabled batch rows:", cur.rowcount)
    print("enabled total:", db.query(conn,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
finally:
    conn.close()
PY
}

echo "== [3/4] 写基线 $DAY（--no-send，不推送） =="
docker exec -i \
  -e TUSHARE_TOKEN_FILE="$TOKEN_C" \
  -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
  python3 build_watch_daily.py --date "$DAY" --no-send --codes "$CODES" \
  > "$LOG" 2>&1
rc=$?
grep -E "标的 |计算完成|状态分布|upsert 影响|no-send|Traceback|Error|Exception" "$LOG" | tail -25
if [ $rc -ne 0 ]; then
  echo "!! 基线失败 rc=$rc，完整日志 $LOG；执行自动停用回退"
  disable_batch
  exit 1
fi
if ! grep -q -- "--no-send" "$LOG"; then
  echo "!! 未确认 no-send 标记，为安全自动停用回退；日志 $LOG"
  disable_batch
  exit 2
fi

echo "== [4/4] 核验基线 =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os
import db
src = os.environ["SRC"]
conn = db.get_conn()
try:
    new = [r[0] for r in db.query(
        conn, "SELECT ts_code FROM cfg_watchlist WHERE src_file=%s", (src,))]
    ph = ",".join(["%s"]*len(new))
    print("batch size:", len(new))
    print("enabled total:", db.query(
        conn, "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
    print("state rows for batch:", db.query(
        conn,
        f"SELECT COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph})", tuple(new))[0][0])
    print("state by last_state:", db.query(
        conn,
        f"SELECT last_state,COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph}) "
        f"GROUP BY last_state ORDER BY 2 DESC", tuple(new)))
    print("last_alert_date dist:", db.query(
        conn,
        f"SELECT last_alert_date,COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph}) "
        f"GROUP BY last_alert_date", tuple(new)))
    print("cooldown sample:", db.query(
        conn,
        f"SELECT ts_code,last_state,last_alert_date,near_cooldown_until,alert_count_20d "
        f"FROM watch_alert_state WHERE ts_code IN ({ph}) "
        f"ORDER BY near_cooldown_until DESC LIMIT 5", tuple(new)))
finally:
    conn.close()
PY
echo "ENABLE_BASELINE_DONE rc=0；保持启用，等待今晚 cron。完整日志：$LOG"
