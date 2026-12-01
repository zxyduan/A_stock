#!/usr/bin/env bash
# 盘后监控统一入口：先健康告警，再发三层共振日报。供托管定时任务/人工调用。
# 全程只读生产库与日志；不写业务库、不改生产 cron、不补跑、不做 git 操作。
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "${DIR}/logs"

# 17:50 触发时主链/信号可能仍在运行；monitor_alert 内部轮询等待。
export INSTOCK_WAIT_FOR_SIGNAL="${INSTOCK_WAIT_FOR_SIGNAL:-1}"
export INSTOCK_WAIT_MAX_ATTEMPTS="${INSTOCK_WAIT_MAX_ATTEMPTS:-25}"
export INSTOCK_WAIT_INTERVAL_SECONDS="${INSTOCK_WAIT_INTERVAL_SECONDS:-60}"

STAMP="$(date '+%F %T')"
echo "================ run_all ${STAMP} ================"

monitor_rc=0
digest_rc=0

echo "########## 1) 调度健康巡检 ##########"
bash "${DIR}/monitor_alert.sh" || monitor_rc=$?

echo "########## 2) 三层共振日报 ##########"
bash "${DIR}/resonance_digest.sh" || digest_rc=$?

# 3=日报日期门控发现信号未就绪；monitor_alert 已负责飞书告警，不作为 cron 失败。
if [ "${digest_rc}" -eq 3 ]; then
  echo "[gate] digest skipped because signal/resonance is not ready; health alert owns notification"
  digest_rc=0
fi

echo "================ done $(date '+%F %T') monitor_rc=${monitor_rc} digest_rc=${digest_rc} ================"
if [ "${monitor_rc}" -ne 0 ]; then
  exit "${monitor_rc}"
fi
exit "${digest_rc}"
