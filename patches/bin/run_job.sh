#!/bin/sh
# 2026-11-27 停用：旧 InStock 开机全作业 execute_daily_job.py。
# 盘后策略/信号链路已由宿主机 cron 17:25 执行：
#   run_daily.py -> run_signal_daily.py
# 回滚：使用 /data/instock/backup/old_scheduler_*/run_job.sh.host 覆盖本文件。
echo "[disabled] legacy container startup job is disabled; use host cron Tushare pipeline."
exit 0
