#!/usr/bin/env bash
# =============================================================================
# 右侧日报 cron 包装（2026-11-28 授权启用）
#
# 职责（刻意保持很薄，不改动已验证的 run_right_side_daily.sh）：
#   1) 非交易日 / ts_raw_daily 无当日行情：静默退出 0（不告警，避免节假日误报）；
#   2) 交易日 18:00 由 cron 准时启动，等待主链依赖表就绪
#      （signal_market/signal_stock/resonance/core_pool）；正常主链约 17:40 完成，
#      首次检查通常立即通过；仅当主链偶发延迟时才轮询等待（最多约 60 分钟）；
#   3) 超过等待上限仍未就绪：只发飞书告警并退出 5，【不调用 wrapper】，
#      避免在信号/共振缺失时重算并推送残缺日报；
#   4) 就绪后 exec run_right_side_daily.sh --wait-data --send：
#      由 wrapper 负责近 45 日幂等回填、渲染、marker 防重、flock 与发送失败告警。
#
# 用法：
#   run_right_side_cron.sh [YYYYMMDD]              # 正式：等待就绪后回填+发送
#   run_right_side_cron.sh YYYYMMDD --check-only   # 只检查/等待就绪，不调用 wrapper（测试）
#
# 可调环境变量：
#   RIGHT_SIDE_READY_ATTEMPTS（默认 30）、RIGHT_SIDE_READY_INTERVAL（默认 120s）
# 紧急停用：RIGHT_SIDE_ENABLED=off（wrapper 总开关），或删除 crontab 中本块。
# =============================================================================
set -uo pipefail

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export HOME="/root"

OPS_DIR="/data/instock/ops"
WRAPPER="${OPS_DIR}/bin/run_right_side_daily.sh"
DIGEST_DIR="${OPS_DIR}/monitor/logs/right-side"
RUN_LOG="/data/instock/app/cache/tushare_jobs/right_side_cron.log"
WEBHOOK_FILE="${HOME}/.config/stock-monitor/feishu_webhook"

D="${1:-$(date +%Y%m%d)}"
CHECK_ONLY=0
[ "${2:-}" = "--check-only" ] && CHECK_ONLY=1

if [[ ! "${D}" =~ ^[0-9]{8}$ ]]; then
  echo "[fatal] invalid date: ${D}, want YYYYMMDD" >&2
  exit 2
fi
ISO="${D:0:4}-${D:4:2}-${D:6:2}"

MAX_ATTEMPTS="${RIGHT_SIDE_READY_ATTEMPTS:-30}"
INTERVAL_SECONDS="${RIGHT_SIDE_READY_INTERVAL:-120}"

mkdir -p "${DIGEST_DIR}" "$(dirname "${RUN_LOG}")"

log() { echo "$(date '+%F %T') [cron-wrap] $*" | tee -a "${RUN_LOG}"; }

to_int() { case "$1" in ''|*[!0-9]*) echo 0 ;; *) echo "$1" ;; esac; }

# 只读 COUNT；$1=表名（脚本内常量）
count_table() {
  docker exec -i -e MYSQL_PWD=root InStockDbService \
    mariadb --default-character-set=utf8mb4 -N -uroot instockdb \
    -e "SELECT COUNT(*) FROM $1 WHERE trade_date IN ('${D}','${ISO}');" \
    2>/dev/null | tr -d '[:space:]'
}

alert() {
  local text="$1" wh payload
  wh="$(cat "${WEBHOOK_FILE}" 2>/dev/null || true)"
  if [ -z "${wh}" ]; then
    log "[alert] no feishu webhook; cannot send timeout alert"
    return 0
  fi
  payload="$(python3 -c 'import json,sys;print(json.dumps({"msg_type":"text","content":{"text":sys.argv[1]}}))' "${text}" 2>/dev/null || true)"
  if [ -n "${payload}" ] && curl -sS --max-time 20 -X POST "${wh}" \
       -H 'Content-Type: application/json; charset=utf-8' \
       -d "${payload}" >/dev/null 2>&1; then
    log "[alert] feishu sent"
  else
    log "[alert] feishu send failed"
  fi
}

# ---- 0) 非交易日：无行情直接静默退出（周末/节假日） ----
raw="$(to_int "$(count_table ts_raw_daily)")"
if [ "${raw}" -eq 0 ]; then
  log "no ts_raw_daily rows for ${ISO} (non-trading day or not loaded); silent skip"
  exit 0
fi

# ---- 1) 等待主链信号/共振/核心池就绪 ----
# 正常量级（2026-11 实测）：signal_market=16、signal_stock≈1500、
# resonance_daily≈790、core_pool_daily≈790。阈值只用于识别“链未跑完/残缺”，
# 取明显低于正常产量的宽松下限。
is_ready() {
  local sm ss rs cp
  sm="$(to_int "$(count_table ts_signal_market)")"
  ss="$(to_int "$(count_table ts_signal_stock)")"
  rs="$(to_int "$(count_table ts_resonance_daily)")"
  cp="$(to_int "$(count_table ts_core_pool_daily)")"
  [ "${sm}" -ge 8 ] && [ "${ss}" -ge 500 ] && [ "${rs}" -gt 0 ] && [ "${cp}" -gt 0 ]
}

log "wait main-chain readiness for ${ISO} (raw=${raw}); max ${MAX_ATTEMPTS}x${INTERVAL_SECONDS}s"
i=0
ready=0
while [ "${i}" -lt "${MAX_ATTEMPTS}" ]; do
  if is_ready; then ready=1; break; fi
  i=$((i+1))
  [ "${i}" -lt "${MAX_ATTEMPTS}" ] && sleep "${INTERVAL_SECONDS}"
done

if [ "${ready}" -ne 1 ]; then
  msg="[右侧推荐] ${ISO} 主链信号/共振在 ${MAX_ATTEMPTS}x${INTERVAL_SECONDS}s 内未就绪，已跳过自动发送（避免残报）；请检查 run_daily_cron/signal_cron 后手动补跑。"
  log "[timeout] ${msg}"
  if [ "${CHECK_ONLY}" -eq 0 ]; then alert "${msg}"; fi
  exit 5
fi

log "main-chain ready for ${ISO} after ${i} wait(s); check_only=${CHECK_ONLY}"
if [ "${CHECK_ONLY}" -eq 1 ]; then
  echo "READY ${ISO}"
  exit 0
fi

# ---- 2) 交给已验证 wrapper：回填 + 渲染 + 发送（marker/flock/告警在其中） ----
if [ ! -x "${WRAPPER}" ]; then
  log "[fatal] wrapper missing or not executable: ${WRAPPER}"
  alert "[右侧推荐] ${ISO} wrapper 缺失：${WRAPPER}，自动发送未执行。"
  exit 6
fi

exec "${WRAPPER}" "${D}" --wait-data --send
