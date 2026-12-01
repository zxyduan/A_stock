#!/usr/bin/env bash
# =============================================================================
# P2 自选池支撑扫描 cron 包装（2026-11-30 上线）
#
# 对齐现役 run_right_side_cron.sh 的成熟范式：
#   * 非交易日 / 当日无行情：Python 退出 3，本脚本静默退出 0（节假日不误报）；
#   * 交易日由 cron 18:10 启动，--wait-ready 轮询主链依赖
#     （个股 qfq / daily_basic / signal_stock / 上证指数日历），最长约 60 分钟；
#     ETF(510880) 为独立容错步骤，不纳入阻塞条件，缺则该标的自动跳过；
#   * 等待超时(rc=5)或运行失败(其他非0)：发飞书告警，不写成功 marker，可补跑；
#   * flock 防自身重入；成功 marker 防重复推送；幂等可对同一日重放；
#   * 总急停：WATCH_ENABLED=off；强制重跑：WATCH_FORCE=1 或 --force。
#
# 用法（宿主 root）：
#   run_watch_cron.sh [YYYYMMDD]                # 正式：等就绪 + 写库 + 迁移推送
#   run_watch_cron.sh YYYYMMDD --check-only     # 只检查一次就绪（测试，不告警/不写marker）
#   run_watch_cron.sh YYYYMMDD --force          # 忽略已存在 marker 重跑（状态机幂等，不会重复推）
#
# 日志：ops/monitor/logs/watch/watch-YYYYMMDD.log 与 watch_cron.log
# marker：ops/monitor/logs/sent/watch-YYYYMMDD.ok
# =============================================================================
set -uo pipefail

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export HOME="/root"

OPS_DIR="/data/instock/ops"
JOB_C="/data/InStock/instock/cache/tushare_jobs"
JOB_HOST="/data/instock/app/cache/tushare_jobs"
LOG_DIR="${OPS_DIR}/monitor/logs/watch"
SENT_DIR="${OPS_DIR}/monitor/logs/sent"
RUN_LOG="${JOB_HOST}/watch_cron.log"
LOCK_FILE="/var/lock/watch-daily.lock"
WEBHOOK_FILE="${HOME}/.config/stock-monitor/feishu_webhook"

D=""
CHECK_ONLY=0
FORCE=0
for arg in "$@"; do
  case "${arg}" in
    --check-only) CHECK_ONLY=1 ;;
    --force) FORCE=1 ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9])
      if [ -z "${D}" ]; then D="${arg}"; else
        echo "[fatal] multiple dates: ${D} ${arg}" >&2; exit 2; fi ;;
    *) echo "[fatal] unknown arg: ${arg}" >&2; exit 2 ;;
  esac
done
[ -z "${D}" ] && D="$(date +%Y%m%d)"
if [[ ! "${D}" =~ ^[0-9]{8}$ ]]; then
  echo "[fatal] invalid date: ${D}, want YYYYMMDD" >&2
  exit 2
fi
ISO="${D:0:4}-${D:4:2}-${D:6:2}"

mkdir -p "${LOG_DIR}" "${SENT_DIR}" "$(dirname "${RUN_LOG}")"

log() { echo "$(date '+%F %T') [watch] $*" | tee -a "${RUN_LOG}"; }

alert() {
  local text="$1" wh payload
  wh="$(cat "${WEBHOOK_FILE}" 2>/dev/null || true)"
  if [ -z "${wh}" ]; then
    log "[alert] no feishu webhook; cannot send: ${text}"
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

# ---- 只读就绪检查（手动测试用）：不看 kill switch、不发告警、不写 marker ----
if [ "${CHECK_ONLY}" -eq 1 ]; then
  docker exec -w "${JOB_C}" InStock python3 "${JOB_C}/build_watch_daily.py" \
    --date "${D}" --check-ready
  exit $?
fi

# ---- 急停开关 ----
if [ "${WATCH_ENABLED:-on}" = "off" ]; then
  log "[kill-switch] WATCH_ENABLED=off, exit"
  exit 0
fi

# ---- 互斥（独立锁，不与主链/右侧日报互相阻塞，仅防自身重入） ----
exec 8>"${LOCK_FILE}"
if ! flock -n 8; then
  log "[skip] another watch run is active (${LOCK_FILE})"
  exit 0
fi

MARKER="${SENT_DIR}/watch-${D}.ok"
if [ -f "${MARKER}" ] && [ "${FORCE}" -eq 0 ] && [ "${WATCH_FORCE:-0}" != "1" ]; then
  log "[skip] marker exists ${MARKER##*/}; WATCH_FORCE=1 或 --force 可重跑（状态机幂等不重复推）"
  exit 0
fi

# ---- 分红数据增量同步（smart：有在途方案每日刷，否则 7 天节流；失败不阻断主扫描）----
DIV_LOG="${LOG_DIR}/dividend-${D}.log"
log "[step] dividend sync --apply --smart (log: dividend-${D}.log)"
docker exec -i -w "${JOB_C}" \
  -e TUSHARE_TOKEN_FILE="${JOB_C}/tushare_token.txt" \
  InStock python3 "${JOB_C}/pull_dividend.py" --apply --smart \
  >> "${DIV_LOG}" 2>&1 \
  || log "[warn] dividend sync rc=$? non-blocking; continue with cached ts_dividend (see dividend-${D}.log)"

WH="$(cat "${WEBHOOK_FILE}" 2>/dev/null || true)"
if [ -n "${WH}" ]; then
  log "===== watch start D=${D} (wait-ready + send) ====="
  docker exec -w "${JOB_C}" -e FEISHU_WEBHOOK="${WH}" InStock \
    python3 "${JOB_C}/build_watch_daily.py" \
      --date "${D}" --wait-ready --send 2>&1 | tee "${LOG_DIR}/watch-${D}.log"
  rc=${PIPESTATUS[0]}
else
  log "[warn] webhook 缺失 ${WEBHOOK_FILE}；降级为 --no-send 仅落库"
  docker exec -w "${JOB_C}" InStock \
    python3 "${JOB_C}/build_watch_daily.py" \
      --date "${D}" --wait-ready --no-send 2>&1 | tee "${LOG_DIR}/watch-${D}.log"
  rc=${PIPESTATUS[0]}
fi

case "${rc}" in
  0)
    date -u +%Y-%m-%dT%H:%M:%SZ > "${MARKER}"
    log "[done] rc=0; marker ${MARKER##*/}"
    ;;
  3)
    log "[gate] ${ISO} 非交易日或无行情，静默退出 rc=3（不写 marker）"
    ;;
  5)
    msg="[自选池支撑] ${ISO} 主链/信号数据在等待窗口内未就绪，已跳过（不发残缺报告）。请检查 17:25 主链与信号链，恢复后执行：${0} ${D} --force"
    log "[timeout] ${msg}"
    alert "${msg}"
    ;;
  *)
    msg="[自选池支撑] ${ISO} 运行失败 rc=${rc}，见 ops/monitor/logs/watch/watch-${D}.log；未写成功 marker，修复后可 ${0} ${D} --force 补跑。"
    log "[fail] rc=${rc}"
    alert "${msg}"
    ;;
esac

exit "${rc}"
