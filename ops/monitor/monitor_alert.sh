#!/usr/bin/env bash
# InStock 生产调度巡检 + 飞书告警（只读）。建议由云主机 cron 工作日 18:20 调用。
# 判定：SSH/容器/行情-信号日期对齐/共振行数/当日完成标志为核心；
#       ETF 失败为已知独立容错项（WARN，不阻断 A 股主链路）。
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FEISHU_FILE="${HOME}/.config/stock-monitor/feishu_webhook"
NTFY_TOPIC_FILE="${HOME}/.config/stock-monitor/ntfy_topic"
STATUS_LOG="${DIR}/logs/status.tsv"
mkdir -p "${DIR}/logs"

# 17:50 提前触发时，信号作业可能仍在运行；短轮询等待完成标志，避免误报。
WAIT_FOR_SIGNAL="${INSTOCK_WAIT_FOR_SIGNAL:-1}"
WAIT_MAX_ATTEMPTS="${INSTOCK_WAIT_MAX_ATTEMPTS:-25}"
WAIT_INTERVAL_SECONDS="${INSTOCK_WAIT_INTERVAL_SECONDS:-60}"

attempt=1
while true; do
  OUT="$(bash "${DIR}/check_schedule.sh" 2>&1)"
  echo "${OUT}"

  SSH_RC="$(printf '%s\n' "${OUT}" | sed -n 's/^ssh_rc=\([0-9]*\).*/\1/p' | tail -1)"
  RAW_D="$(printf '%s\n' "${OUT}" | awk -F'\t' '$1=="raw_daily"{print $2}' | tail -1)"
  SIG_OK_D="$(printf '%s\n' "${OUT}" | grep -E '信号共振作业日期 .*结果 OK' | tail -1 \
    | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | head -1)"

  if [ "${WAIT_FOR_SIGNAL}" != "1" ] \
     || [ "${attempt}" -ge "${WAIT_MAX_ATTEMPTS}" ]; then
    break
  fi
  if [ "${SSH_RC:-1}" = "0" ] && [ -n "${RAW_D:-}" ] \
     && [ "${SIG_OK_D:-}" = "${RAW_D}" ]; then
    break
  fi

  echo "[wait] signal not ready: attempt=${attempt}/${WAIT_MAX_ATTEMPTS}, raw=${RAW_D:-?}, sigok=${SIG_OK_D:-?}; sleep ${WAIT_INTERVAL_SECONDS}s"
  attempt=$((attempt + 1))
  sleep "${WAIT_INTERVAL_SECONDS}"
done

# ---------------- 解析采集结果 ----------------
SSH_RC="$(printf '%s\n' "${OUT}" | sed -n 's/^ssh_rc=\([0-9]*\).*/\1/p' | tail -1)"
CONT_N="$(printf '%s\n' "${OUT}" | grep -cE '^InStock')"
RAW_D="$(printf '%s\n' "${OUT}" | awk -F'\t' '$1=="raw_daily"{print $2}' | tail -1)"
RES_D="$(printf '%s\n' "${OUT}" | awk -F'\t' '$1=="resonance"{print $2}' | tail -1)"
RES_N="$(printf '%s\n' "${OUT}" | awk -F'\t' '$1=="resonance"{print $3}' | tail -1)"
SIG_N="$(printf '%s\n' "${OUT}" | awk -F'\t' '$1=="signal_stock"{print $3}' | tail -1)"
ETF_N="$(printf '%s\n' "${OUT}" | grep -oE 'pull_etf 失败[0-9]+只' | tail -1 | grep -oE '[0-9]+' | tail -1)"
SIG_OK_D="$(printf '%s\n' "${OUT}" | grep -E '信号共振作业日期 .*结果 OK' | tail -1 \
  | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | head -1)"
ERR_TAIL="$(printf '%s\n' "${OUT}" \
  | grep -E 'Traceback|ERROR|结果 FAIL|Remote end closed|list indices' \
  | tail -3 | tr '\n' ' ' | cut -c1-500)"
LOG_TAIL="$(printf '%s\n' "${OUT}" | sed -n '/\[signal_log_tail\]/,$p' \
  | tail -5 | tr '\n' ' ' | cut -c1-500)"

NOW="$(date '+%F %T')"
LEVEL="OK"; TITLE="✅ InStock 调度正常"
MSG="行情日 ${RAW_D:-?}：共振 ${RES_N:-?} 行、个股信号 ${SIG_N:-?}；容器 ${CONT_N}/2。"

if [ "${SSH_RC:-1}" != "0" ] || printf '%s' "${OUT}" | grep -q '\[FATAL\]'; then
  LEVEL="FAIL"; TITLE="🚨 InStock 巡检采集失败"
  MSG="采集失败(rc=${SSH_RC:-?})。$(printf '%s' "${OUT}" \
    | grep -E '\[FATAL\]|Connection|timed out|Permission denied|No such' | tail -3 | tr '\n' ' ')"
elif [ "${CONT_N}" -lt 2 ]; then
  LEVEL="FAIL"; TITLE="🚨 InStock 容器异常"
  MSG="在线容器 ${CONT_N}/2。$(printf '%s' "${OUT}" \
    | sed -n '/\[containers\]/,/\[/p' | tail -4 | tr '\n' ' ')"
elif [ -z "${RAW_D}" ]; then
  LEVEL="FAIL"; TITLE="🚨 未取到行情日期（数据库/查询异常）"
  MSG="${ERR_TAIL}"
elif [ "${SIG_OK_D:-}" != "${RAW_D}" ]; then
  LEVEL="WARN"; TITLE="⏳ 当日信号作业未见完成标志（可能仍在运行或失败）"
  MSG="行情日期已到 ${RAW_D}，共振 ${RES_N:-0} 行、个股信号 ${SIG_N:-?}。日志尾部：${LOG_TAIL}"
elif [ -z "${RES_D}" ] || [ "${RES_D}" != "${RAW_D}" ] \
  || [ -z "${RES_N}" ] || [ "${RES_N}" = "0" ]; then
  LEVEL="FAIL"; TITLE="🚨 共振数据未跟上行情（${RES_D:-空} vs ${RAW_D}）"
  MSG="共振 ${RES_N:-0} 行、个股信号 ${SIG_N:-?}。${ERR_TAIL}"
elif [ -n "${ETF_N}" ] && [ "${ETF_N}" != "0" ]; then
  LEVEL="WARN"; TITLE="⚠️ InStock 主链路正常，ETF 失败 ${ETF_N} 只"
  MSG="${MSG} ETF Tushare 作业存在失败标的；ETF 为独立容错链路，不影响 A 股主链路。"
fi

# ---------------- 数据质量巡检 ----------------
# 仅在采集和容器基本可用时运行，避免 Docker/SSH 故障时每条 SQL 等待超时。
DQ_OUT=""
DQ_FAIL_N=0
DQ_WARN_N=0
if [ "${SSH_RC:-1}" = "0" ] && [ "${CONT_N:-0}" -ge 2 ]; then
  DQ_OUT="$(python3 "${DIR}/dq_check.py" 2>/dev/null || true)"
  printf '%s\n' "${DQ_OUT}"
  DQ_FAIL_N="$(printf '%s\n' "${DQ_OUT}" | grep -c '^FAIL' || true)"
  DQ_WARN_N="$(printf '%s\n' "${DQ_OUT}" | grep -c '^WARN' || true)"

  if [ "${DQ_FAIL_N}" -gt 0 ]; then
    DQ_MSG="$(printf '%s\n' "${DQ_OUT}" \
      | awk -F'\t' '$1=="FAIL"{print $2"/"$3"="$4" expected="$5" "$6}' \
      | head -3 | tr '\n' ';' | cut -c1-500)"
    if [ "${LEVEL}" != "FAIL" ]; then
      LEVEL="FAIL"; TITLE="🚨 InStock 数据质量异常"
    fi
    MSG="${MSG} DQ失败${DQ_FAIL_N}项：${DQ_MSG}"
  elif [ "${DQ_WARN_N}" -gt 0 ] && [ "${LEVEL}" = "OK" ]; then
    DQ_MSG="$(printf '%s\n' "${DQ_OUT}" \
      | awk -F'\t' '$1=="WARN"{print $2"/"$3"="$4" expected="$5" "$6}' \
      | head -3 | tr '\n' ';' | cut -c1-500)"
    LEVEL="WARN"; TITLE="⚠️ InStock 数据质量告警"
    MSG="${MSG} DQ警告${DQ_WARN_N}项：${DQ_MSG}"
  fi
fi

# ---------------- 发送 ----------------
send_feishu() {
  local text="$1" webhook payload resp
  webhook="$(cat "${FEISHU_FILE}" 2>/dev/null || true)"
  if [ -z "${webhook}" ]; then
    echo "[feishu] no webhook, skip"; return 1
  fi
  if command -v python3 >/dev/null 2>&1; then
    payload="$(python3 -c 'import json,sys; print(json.dumps({"msg_type":"text","content":{"text":sys.argv[1]}}, ensure_ascii=False))' "${text}")"
  else
    payload="{\"msg_type\":\"text\",\"content\":{\"text\":\"$(printf '%s' "${text}" | sed 's/\\/\\\\/g;s/"/\\"/g')\"}}"
  fi
  resp="$(curl -sS --max-time 20 -X POST "${webhook}" \
    -H 'Content-Type: application/json; charset=utf-8' -d "${payload}" 2>&1)" \
    && printf '%s' "${resp}" | grep -q '"code":0' \
    && { echo "[feishu] sent: ${TITLE}"; return 0; }
  echo "[feishu] failed: ${resp}"; return 1
}

send_ntfy() { # 备用通道（官方服务，国内网络可能收不到）
  local text="$1" topic
  topic="$(cat "${NTFY_TOPIC_FILE}" 2>/dev/null || true)"
  [ -z "${topic}" ] && return 1
  curl -fsS --max-time 20 -X POST "https://ntfy.sh/${topic}" \
    -H "Title: ${TITLE}" -d "${text}" >/dev/null 2>&1 \
    && echo "[ntfy] fallback sent" || echo "[ntfy] fallback failed"
}

TEXT="【${TITLE}】${NOW}
${MSG}"

printf '%s\t%s\traw=%s\tres=%s/%s\tsig=%s\tsigok=%s\tetf_fail=%s\n' \
  "${NOW}" "${LEVEL}" "${RAW_D}" "${RES_D}" "${RES_N}" "${SIG_N}" \
  "${SIG_OK_D:-}" "${ETF_N:-0}" >> "${STATUS_LOG}"

if ! send_feishu "${TEXT}"; then
  send_ntfy "${TEXT}" || true
fi
echo "[verdict] ${LEVEL} :: ${TITLE} :: ${MSG}"
