#!/usr/bin/env bash
# InStock 盘后主链 cron 入口：flock 防重入，串行执行 run_daily + run_signal_daily。
# 用法：
#   run_daily_cron.sh              # 跑当天
#   run_daily_cron.sh 20261126     # 重放指定交易日
set -uo pipefail

LOCK_FILE="/var/lock/instock-daily.lock"
LOG_DIR="/data/instock/app/cache/tushare_jobs"
JOB_DIR="/data/InStock/instock/cache/tushare_jobs"
TOKEN_FILE="${JOB_DIR}/tushare_token.txt"
WORK_DIR="${JOB_DIR}/work"

DATE_ARG="${1:-}"
DATE_ARGS=()
if [ -n "${DATE_ARG}" ]; then
  if [[ ! "${DATE_ARG}" =~ ^[0-9]{8}$ ]]; then
    echo "[fatal] invalid date: ${DATE_ARG}, expected YYYYMMDD" >&2
    exit 2
  fi
  DATE_ARGS=("${DATE_ARG}")
fi

# 非阻塞互斥；拿不到锁说明上一轮仍在运行，本次跳过。
exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "$(date '+%F %T') [skip] another instock daily run is active"
  exit 0
fi

echo "$(date '+%F %T') [start] run_daily ${DATE_ARG:-today}"
docker exec \
  -w "${JOB_DIR}" \
  -e TUSHARE_TOKEN_FILE="${TOKEN_FILE}" \
  -e TS_JOB_WORKDIR="${WORK_DIR}" \
  InStock python3 "${JOB_DIR}/run_daily.py" "${DATE_ARGS[@]}" \
  >> "${LOG_DIR}/cron.log" 2>&1
daily_rc=$?
if [ "${daily_rc}" -ne 0 ]; then
  echo "$(date '+%F %T') [fail] run_daily rc=${daily_rc}; skip signal chain" \
    >> "${LOG_DIR}/cron.log"
  exit "${daily_rc}"
fi

echo "$(date '+%F %T') [ok] run_daily; start run_signal_daily" \
  >> "${LOG_DIR}/cron.log"
docker exec \
  -w "${JOB_DIR}" \
  -e TUSHARE_TOKEN_FILE="${TOKEN_FILE}" \
  -e TS_JOB_WORKDIR="${WORK_DIR}" \
  InStock python3 "${JOB_DIR}/run_signal_daily.py" "${DATE_ARGS[@]}" \
  >> "${LOG_DIR}/signal_cron.log" 2>&1
signal_rc=$?
if [ "${signal_rc}" -ne 0 ]; then
  echo "$(date '+%F %T') [fail] run_signal_daily rc=${signal_rc}" \
    >> "${LOG_DIR}/signal_cron.log"
  exit "${signal_rc}"
fi

echo "$(date '+%F %T') [done] daily + signal success" >> "${LOG_DIR}/cron.log"
exit 0
