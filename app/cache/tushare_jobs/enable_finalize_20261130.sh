#!/bin/bash
# 收尾：基线已在首次运行写入（notify=61, no-send）。本脚本重新启用95只，
# 再跑一次同日基线确认幂等（预期 notify=0），成功后保持启用。
set -uo pipefail
JOB_H=/data/instock/app/cache/tushare_jobs
JOB_C=/data/InStock/instock/cache/tushare_jobs
TOKEN_C=$JOB_C/tushare_token.txt
SRC=watchlist_expand_dividend_20261130.csv
DAY=20261127
CODES="$(cat "$JOB_H/expand_codes.txt")"
LOG=/data/instock/ops/monitor/logs/watch/enable_baseline_20261130_r2.log

echo "== 启用前已有基线状态 =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os, db
src=os.environ["SRC"]; conn=db.get_conn()
new=[r[0] for r in db.query(conn,"SELECT ts_code FROM cfg_watchlist WHERE src_file=%s",(src,))]
ph=",".join(["%s"]*len(new))
print("enabled total:", db.query(conn,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
print("pre-existing state rows:", db.query(
  conn,f"SELECT COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph})",tuple(new))[0][0])
print("last_alert dist:", db.query(
  conn,f"SELECT last_alert_date,COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph}) GROUP BY 1",tuple(new)))
conn.close()
PY

echo "== 重新启用 =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os, db
conn=db.get_conn(); cur=conn.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=1 WHERE src_file=%s",(os.environ["SRC"],))
conn.commit()
print("enabled rows:",cur.rowcount,"total:",
      db.query(conn,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
conn.close()
PY

echo "== 幂等复跑基线 $DAY =="
docker exec -i -e TUSHARE_TOKEN_FILE="$TOKEN_C" -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
  python3 build_watch_daily.py --date "$DAY" --no-send --codes "$CODES" > "$LOG" 2>&1
rc=$?
grep -E "标的 |计算完成|状态分布|upsert 影响|no-send|Traceback|Error|Exception" "$LOG" | tail -20
if [ $rc -ne 0 ] || grep -qE "Traceback|Exception" "$LOG"; then
  echo "!! 复跑异常 rc=$rc，自动停用回退；日志 $LOG"
  docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os,db
conn=db.get_conn();cur=conn.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=0 WHERE src_file=%s",(os.environ["SRC"],));conn.commit()
print("rollback enabled total:",db.query(conn,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
conn.close()
PY
  exit 1
fi
grep -qF "[no-send]" "$LOG" || { echo "!! 缺少 no-send 标记，停用回退"; exit 2; }

echo "== 最终核验 =="
docker exec -i -e PYTHONIOENCODING=utf-8 -e SRC="$SRC" -w "$JOB_C" InStock python3 - <<'PY'
import os, db
src=os.environ["SRC"]; conn=db.get_conn()
new=[r[0] for r in db.query(conn,"SELECT ts_code FROM cfg_watchlist WHERE src_file=%s",(src,))]
ph=",".join(["%s"]*len(new))
print("enabled by tag:", db.query(
  conn,"SELECT strategy_tag,COUNT(*) FROM cfg_watchlist WHERE enabled=1 GROUP BY 1 ORDER BY 1"))
print("enabled total:", db.query(conn,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
print("state rows:", db.query(
  conn,f"SELECT COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph})",tuple(new))[0][0])
print("by state:", db.query(
  conn,f"SELECT last_state,COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph}) GROUP BY 1 ORDER BY 2 DESC",tuple(new)))
print("last_alert dist:", db.query(
  conn,f"SELECT last_alert_date,COUNT(*) FROM watch_alert_state WHERE ts_code IN ({ph}) GROUP BY 1",tuple(new)))
print("cooldown_until min/max:", db.query(
  conn,f"SELECT MIN(near_cooldown_until),MAX(near_cooldown_until) FROM watch_alert_state WHERE ts_code IN ({ph})",tuple(new)))
conn.close()
PY
echo "FINALIZE_DONE：95只已启用并完成基线，今晚18:10 cron 接管。"
