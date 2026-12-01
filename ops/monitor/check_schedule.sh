#!/usr/bin/env bash
# InStock 生产调度只读巡检（由 Doubao 定时任务/人工调用）。
# 仅 docker ps / 日志 tail,grep / SELECT；不写库、不改 cron、不重启、不补跑。
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -z "${INSTOCK_LOCAL:-}" ] && [ -d /data/instock/app/cache/tushare_jobs ]; then
  INSTOCK_LOCAL=1
fi
LOCAL="${INSTOCK_LOCAL:-0}"
KEY="${INSTOCK_SSH_KEY:-${HOME}/.ssh/aliyun_miyao.pem}"
HOST="${INSTOCK_SSH_HOST:-root@139.224.24.200}"
OUT_DIR="${DIR}/logs"
mkdir -p "$OUT_DIR"
LOG="$OUT_DIR/$(date +%F).log"

if [ "${LOCAL}" = "1" ]; then
  CMD=(bash -s)
  MAX_ATTEMPTS=1
else
  CMD=(
    ssh -i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=15
    -o StrictHostKeyChecking=accept-new
    -o ControlMaster=auto
    -o ControlPath="$HOME/.ssh/cm-instock-%r@%h:%p"
    -o ControlPersist=10m
    "$HOST" bash -s
  )
  MAX_ATTEMPTS=4
fi

{
  echo "===== check_time=$(date '+%F %T %Z') local=${LOCAL} ====="
  if [ "${LOCAL}" != "1" ] && [ ! -f "$KEY" ]; then
    echo "[FATAL] SSH key missing: $KEY"
    exit 3
  fi
  ssh_rc=1
  for attempt in $(seq 1 "${MAX_ATTEMPTS}"); do
    if [ "${LOCAL}" != "1" ]; then
      echo "[ssh-attempt] ${attempt}/${MAX_ATTEMPTS}"
    fi
    "${CMD[@]}" <<'REMOTE'
set +e
J=/data/instock/app/cache/tushare_jobs
echo "host_time=$(date '+%F %T')"

echo "[containers]"
docker ps --format '{{.Names}} | {{.Status}}' | grep -E 'InStock' || echo "[FATAL] InStock containers not found"

echo "[signal_final_markers]"
grep -E "信号共振作业日期|结果 (OK|FAIL|ERROR)" "$J/signal_cron.log" 2>/dev/null | tail -4 \
  || echo "signal_cron.log 不存在"

echo "[rundaily_step_markers]"
grep -E "^\[(OK|FAIL)\]|作业日期 .* 耗时|Traceback" "$J/cron.log" 2>/dev/null | tail -14

echo "[latest_table_dates_counts]"
# 注意：不要给 docker exec 加 -i，否则它会吃掉本 heredoc 后续脚本行
docker exec InStockDbService mariadb --default-character-set=utf8mb4 -uroot -proot instockdb -N -e "
SELECT 'raw_daily', MAX(trade_date) FROM ts_raw_daily;
SELECT 'resonance', MAX(trade_date), COUNT(*) FROM ts_resonance_daily
  WHERE trade_date=(SELECT MAX(trade_date) FROM ts_resonance_daily);
SELECT 'signal_stock', MAX(trade_date), COUNT(*) FROM ts_signal_stock
  WHERE trade_date=(SELECT MAX(trade_date) FROM ts_signal_stock);
SELECT 'etf_kline_latest', date, COUNT(*) FROM cn_etf_daily_kline
  WHERE date=(SELECT MAX(date) FROM cn_etf_daily_kline) GROUP BY date;
" 2>/dev/null

echo "[etf_latest_summary]"
grep -E "ETF 抓取完成|pull_etf" "$J/cron.log" 2>/dev/null | tail -3

echo "[signal_log_tail]"
tail -n 6 "$J/signal_cron.log" 2>/dev/null
REMOTE
    ssh_rc=$?
    if [ "$ssh_rc" -eq 0 ]; then
      break
    fi
    if [ "${LOCAL}" != "1" ]; then
      echo "[ssh-retry] attempt=${attempt} rc=${ssh_rc}"
    fi
    if [ "$attempt" -lt "${MAX_ATTEMPTS}" ]; then
      sleep 3
    fi
  done
  echo "ssh_rc=${ssh_rc}"
} 2>&1 | tee "$LOG"
