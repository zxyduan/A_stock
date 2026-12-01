#!/bin/bash
# 全池122只 250日信号重刷（backfill：不推送、不维护 watch_alert_state）。
set -uo pipefail
JOB_C=/data/InStock/instock/cache/tushare_jobs
TOKEN_C=$JOB_C/tushare_token.txt
LOG=/data/instock/ops/monitor/logs/watch/backfill_stale_fix_20261130.log
DONE=/data/instock/ops/monitor/logs/watch/backfill_stale_fix_20261130.done
mkdir -p "$(dirname "$LOG")"
rm -f "$DONE"
{
  echo "START $(date '+%F %T')"
  docker exec -i \
    -e TUSHARE_TOKEN_FILE="$TOKEN_C" \
    -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
    python3 build_watch_daily.py --start 20251118 --end 20261127
  echo "RC=$? END $(date '+%F %T')"
  touch "$DONE"
} > "$LOG" 2>&1
