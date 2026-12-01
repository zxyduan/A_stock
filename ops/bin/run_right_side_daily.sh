#!/usr/bin/env bash
# =============================================================================
# 右侧买卖推荐（right-side-v0.2）盘后日更 wrapper —— 安全准备版（默认不发送）
#
# 设计原则：
#   * 独立于主链 run_daily_cron.sh / run_all.sh，不改主日报、不改宿主 crontab；
#   * 默认只做“到期回填(幂等写推荐表) + 渲染日报文本存档”，不发飞书；
#   * 真正发送必须显式 --send 或 RIGHT_SIDE_SEND=1，且用 marker 防止重复推送；
#   * flock 防自身重入；非交易日/行情未就绪用退出码 3 门控（不告警）；
#   * 失败走飞书（复用宿主 webhook 文件，不打印 URL），ntfy 仅备用；
#   * 总 kill-switch：RIGHT_SIDE_ENABLED=off 直接退出。
#
# 用法（在宿主 root@139.224.24.200）：
#   run_right_side_daily.sh                 # 今天：回填 + 渲染存档，不发送
#   run_right_side_daily.sh 20261130        # 指定交易日
#   run_right_side_daily.sh 20261130 --send # 回填+渲染+发送（marker 防重）
#   run_right_side_daily.sh --digest-only   # 只渲染，不做 --update-outcomes（只读）
#   run_right_side_daily.sh 20261130 --wait-data   # 等待行情就绪（供未来 cron）
#   run_right_side_daily.sh 20261130 --send --force-send
#
# 注意（与旧记录的差异，以代码为准）：
#   * daily_momentum_pick.py 的 digest 分支只认 --digest-date；--date 在该分支被忽略，
#     会渲染“库内最新日”。本 wrapper 统一传 --digest-date YYYYMMDD。
#   * 容器内没有挂载飞书 webhook 文件；发送时由本脚本从宿主读取并经
#     `docker exec -e FEISHU_WEBHOOK` 注入，不回显、不落日志。
#   * --update-outcomes 等价 --recent-days 45：重算近 45 个交易日并幂等 upsert，
#     同时回填到期 T+20 结果；不是“只回填”。
# =============================================================================
set -uo pipefail

# ---- 路径/常量（与现有主链保持一致） -----------------------------------------
JOB_DIR="/data/InStock/instock/cache/tushare_jobs"
LOG_DIR="/data/instock/app/cache/tushare_jobs"
OPS_DIR="/data/instock/ops"
DIGEST_DIR="${OPS_DIR}/monitor/logs/right-side"
SENT_DIR="${OPS_DIR}/monitor/logs/sent"
LOCK_FILE="/var/lock/right-side-daily.lock"
WEBHOOK_FILE="${HOME}/.config/stock-monitor/feishu_webhook"
NTFY_TOPIC="${RIGHT_SIDE_NTFY_TOPIC:-}"          # 可选：备用 ntfy topic
WAIT_MAX_ATTEMPTS="${RIGHT_SIDE_WAIT_ATTEMPTS:-30}"
WAIT_INTERVAL_SECONDS="${RIGHT_SIDE_WAIT_INTERVAL:-120}"

mkdir -p "${LOG_DIR}" "${DIGEST_DIR}" "${SENT_DIR}"
RUN_LOG="${LOG_DIR}/right_side_cron.log"

log() { echo "$(date '+%F %T') $*" | tee -a "${RUN_LOG}"; }

# ---- 参数解析 ---------------------------------------------------------------
DATE_ARG=""
DO_SEND=0
DIGEST_ONLY=0
WAIT_DATA=0
FORCE_SEND=0
for arg in "$@"; do
  case "${arg}" in
    --send) DO_SEND=1 ;;
    --digest-only|--no-outcomes) DIGEST_ONLY=1 ;;
    --wait-data) WAIT_DATA=1 ;;
    --force-send) FORCE_SEND=1 ;;
    -h|--help)
      grep '^#' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9])
      if [ -z "${DATE_ARG}" ]; then DATE_ARG="${arg}"; else
        echo "[fatal] multiple dates: ${DATE_ARG} ${arg}" >&2; exit 2; fi ;;
    *) echo "[fatal] unknown arg: ${arg}" >&2; exit 2 ;;
  esac
done

[ "${RIGHT_SIDE_ENABLED:-on}" = "off" ] && { log "[kill-switch] RIGHT_SIDE_ENABLED=off, exit"; exit 0; }
[ "${RIGHT_SIDE_SEND:-0}" = "1" ] && DO_SEND=1

if [ -z "${DATE_ARG}" ]; then DATE_ARG="$(date +%Y%m%d)"; fi
if [[ ! "${DATE_ARG}" =~ ^[0-9]{8}$ ]]; then
  echo "[fatal] invalid date: ${DATE_ARG}, want YYYYMMDD" >&2; exit 2
fi
D="${DATE_ARG}"
ISO="${D:0:4}-${D:4:2}-${D:6:2}"
DIGEST_FILE="${DIGEST_DIR}/digest-${D}.txt"
MARKER="${SENT_DIR}/right-side-${D}.ok"

# ---- 互斥（独立锁，不与主链互相阻塞；仅防自身重入） ---------------------------
exec 8>"${LOCK_FILE}"
if ! flock -n 8; then
  log "[skip] another right-side run is active (${LOCK_FILE})"
  exit 0
fi

# ---- 失败告警（飞书优先；ntfy 仅备用；绝不打印 webhook） -----------------------
alert() {
  local text="$1" wh payload
  wh="$(cat "${WEBHOOK_FILE}" 2>/dev/null || true)"
  if [ -n "${wh}" ]; then
    payload="$(python3 -c 'import json,sys;print(json.dumps({"msg_type":"text","content":{"text":sys.argv[1]}}))' "${text}" 2>/dev/null || true)"
    if [ -n "${payload}" ] && curl -sS --max-time 20 -X POST "${wh}" \
         -H 'Content-Type: application/json; charset=utf-8' \
         -d "${payload}" >/dev/null 2>&1; then
      log "[alert] feishu sent"
    else
      log "[alert] feishu send failed"
    fi
  else
    log "[alert] no feishu webhook at ${WEBHOOK_FILE}"
  fi
  if [ -n "${NTFY_TOPIC}" ]; then
    curl -fsS --max-time 20 -X POST "https://ntfy.sh/${NTFY_TOPIC}" \
      -d "${text}" >/dev/null 2>&1 || true
  fi
}

# ---- 行情日期门控：ts_raw_daily 是否已有该日（兼容 date/int 列类型） ----------
data_ready() {
  local cnt
  cnt="$(docker exec -i -e MYSQL_PWD=root InStockDbService \
      mariadb --default-character-set=utf8mb4 -N -uroot instockdb \
      -e "SELECT COUNT(*) FROM ts_raw_daily WHERE trade_date IN ('${D}','${ISO}');" \
      2>/dev/null | tr -d '[:space:]' || echo 0)"
  case "${cnt}" in (''|*[!0-9]*) cnt=0 ;; esac
  [ "${cnt}" -gt 0 ]
}

if ! data_ready; then
  if [ "${WAIT_DATA}" -eq 1 ]; then
    log "[wait] ${ISO} 行情未就绪，最多等待 ${WAIT_MAX_ATTEMPTS} 次 x ${WAIT_INTERVAL_SECONDS}s"
    i=0
    while [ "${i}" -lt "${WAIT_MAX_ATTEMPTS}" ]; do
      sleep "${WAIT_INTERVAL_SECONDS}"
      if data_ready; then log "[wait] data ready after ${i} waits"; break; fi
      i=$((i+1))
    done
  fi
fi
if ! data_ready; then
  log "[gate] ${ISO} 无行情（非交易日或主链尚未入库），跳过；rc=3"
  exit 3
fi

log "===== right-side start D=${D} send=${DO_SEND} digest_only=${DIGEST_ONLY} ====="

# ---- 1) 近 45 日生成 + T+N 结果回填（幂等；推荐功能自身的 upsert） --------------
if [ "${DIGEST_ONLY}" -eq 0 ]; then
  log "[step] update-outcomes (recent 45d, idempotent)"
  docker exec -w "${JOB_DIR}" InStock python3 "${JOB_DIR}/daily_momentum_pick.py" \
      --update-outcomes >> "${RUN_LOG}" 2>&1
  rc=$?
  if [ "${rc}" -ne 0 ]; then
    log "[fail] update-outcomes rc=${rc}"
    alert "[右侧推荐] ${D} 回填/生成失败 rc=${rc}，见 ${RUN_LOG##*/}；未发送日报。"
    exit "${rc}"
  fi
  log "[ok] update-outcomes"
else
  log "[skip] digest-only，不做回填/写入"
fi

# ---- 2) 渲染日报；按需发送（marker 防重） -------------------------------------
send_now=0
if [ "${DO_SEND}" -eq 1 ]; then
  if [ -f "${MARKER}" ] && [ "${FORCE_SEND}" -eq 0 ]; then
    log "[send] marker exists ${MARKER##*/}; skip duplicate send (--force-send to override)"
  else
    send_now=1
  fi
fi

if [ "${send_now}" -eq 1 ]; then
  WH="$(cat "${WEBHOOK_FILE}" 2>/dev/null || true)"
  if [ -z "${WH}" ]; then
    log "[fail] --send 但宿主 webhook 缺失：${WEBHOOK_FILE}"
    alert "[右侧推荐] ${D} 尝试发送但 webhook 缺失，日报已存档 ${DIGEST_FILE}"
    exit 4
  fi
  export FEISHU_WEBHOOK="${WH}"
  log "[step] digest + send feishu"
  docker exec -w "${JOB_DIR}" -e FEISHU_WEBHOOK InStock \
      python3 "${JOB_DIR}/daily_momentum_pick.py" \
      --digest --digest-date "${D}" --send 2>&1 | tee "${DIGEST_FILE}"
  rc=${PIPESTATUS[0]}
  if [ "${rc}" -ne 0 ]; then
    log "[fail] digest/send rc=${rc}"
    alert "[右侧推荐] ${D} 日报渲染或发送失败 rc=${rc}，见 ${RUN_LOG##*/}。"
    exit "${rc}"
  fi
  date -u +%Y-%m-%dT%H:%M:%SZ > "${MARKER}"
  log "[ok] sent; marker ${MARKER##*/}"
else
  log "[step] digest render only (no send)"
  docker exec -w "${JOB_DIR}" InStock \
      python3 "${JOB_DIR}/daily_momentum_pick.py" \
      --digest --digest-date "${D}" 2>&1 | tee "${DIGEST_FILE}"
  rc=${PIPESTATUS[0]}
  if [ "${rc}" -ne 0 ]; then
    log "[fail] digest rc=${rc}"
    alert "[右侧推荐] ${D} 日报渲染失败 rc=${rc}，见 ${RUN_LOG##*/}。"
    exit "${rc}"
  fi
  if [ "${DO_SEND}" -eq 1 ] && [ -f "${MARKER}" ]; then
    log "[done] rendered; not re-sent due to existing marker"
  else
    log "[done] rendered to ${DIGEST_FILE}; DRY/no-send（确认后用 --send 发送）"
  fi
fi

log "===== right-side done D=${D} ====="
exit 0
