#!/bin/bash
# 只读跑前巡检：不启动/不补跑任何推送任务
echo '=== DATE ==='; date '+%F %T'; uptime
echo '=== CRON SVC ==='; systemctl is-active cron 2>/dev/null || systemctl is-active crond 2>/dev/null
echo '=== CRONTAB ==='; crontab -l 2>/dev/null
echo '=== WRAPPER ==='; ls -l /data/instock/ops/bin/run_watch_cron.sh 2>/dev/null
echo '=== DISK ==='; df -h / /data 2>/dev/null
echo '=== KLINE RECENT ==='
docker exec InStockDbService mariadb -uroot -proot instockdb -N -e "SELECT date,COUNT(*) FROM cn_stock_daily_kline WHERE adjust='qfq' AND date>='2026-11-25' GROUP BY date ORDER BY date;" 2>/dev/null
echo '=== DAILY_BASIC MAX ==='
docker exec InStockDbService mariadb -uroot -proot instockdb -N -e "SELECT MAX(trade_date) FROM ts_raw_daily_basic;" 2>/dev/null
echo '=== WATCH27 OK ==='; cat /data/instock/ops/monitor/logs/sent/watch-20261127.ok 2>/dev/null; echo
echo '=== WATCH27 LOG TAIL ==='; tail -n 18 /data/instock/ops/monitor/logs/watch/watch-20261127.log 2>/dev/null
echo '=== PREFLIGHT DONE ==='
