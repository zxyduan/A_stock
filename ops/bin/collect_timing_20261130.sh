#!/bin/bash
# 只读：采集盘后调度脚本结构与历史耗时线索；脱敏 webhook/token
mask() { sed -E 's#(hook/)[A-Za-z0-9-]+#\1***#g; s/(TOKEN=)[^ "&]+/\1***/g; s/(webhook[^ ]*=)[^ ]+/\1***/Ig'; }

echo '##### DATE'; date '+%F %T'

for f in /data/instock/ops/bin/run_daily_cron.sh \
         /data/instock/ops/bin/run_right_side_cron.sh \
         /data/instock/ops/bin/run_watch_cron.sh \
         /data/instock/ops/monitor/run_all.sh; do
  echo "##### SCRIPT $f"
  if [ -f "$f" ]; then mask < "$f"; else echo MISSING; fi
done

echo '##### LOG FILES (mtime)'
for d in /data/instock/app/cache/tushare_jobs \
         /data/instock/ops/monitor/logs \
         /data/instock/ops/monitor/logs/right-side \
         /data/instock/ops/monitor/logs/watch; do
  echo "--- $d"
  ls -lt --time-style='+%m-%d %H:%M:%S' "$d" 2>/dev/null | head -12
done

echo '##### KEY LOG TAILS'
for L in /data/instock/app/cache/tushare_jobs/cron.log \
         /data/instock/app/cache/tushare_jobs/signal_cron.log \
         /data/instock/ops/monitor/logs/cron.log \
         /data/instock/ops/monitor/logs/right-side/cron-launch.log \
         /data/instock/ops/monitor/logs/watch/cron-launch.log; do
  echo "===== $L"
  if [ -f "$L" ]; then tail -n 35 "$L" | mask; else echo MISSING; fi
done

echo '##### RIGHT-SIDE DIR LOGS'
ls -1t /data/instock/ops/monitor/logs/right-side/*.log 2>/dev/null | head -3 | while read -r x; do echo "--- $x"; tail -n 20 "$x" | mask; done
echo '##### WATCH DIR LOGS (today)'
for x in /data/instock/ops/monitor/logs/watch/watch-2026113*.log /data/instock/ops/monitor/logs/watch/dividend-2026113*.log; do [ -f "$x" ] && { echo "--- $x"; tail -n 15 "$x" | mask; }; done
echo '##### COLLECT DONE'
