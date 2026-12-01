#!/usr/bin/env bash
# =============================================================================
# 幂等安装“右侧日报自动发送”cron 块（root，工作日 18:00 准时启动）。
# 2026-11-28 用户明确授权安装 cron + 真实自动 --send。
#
# 2026-11-28 事故修复（v2）：
#   旧版用 sed 以 '#' 作为地址分隔符去匹配本身含 '#' 的标记
#   （sed "\#${TAG_BEGIN}#,\#${TAG_END}#d"），标记里的第一个 '#' 被当成结束
#   分隔符，表达式报 `unknown command: >`；在 pipefail 下“删除旧块”的管道
#   输出为空，TMP_NEW 被清空后只追加了新块，`crontab TMP_NEW` 遂把整份
#   crontab 覆盖成只剩 right-side 块（主链 17:25 / 监控 17:50 行一度丢失，
#   已由安装前备份恢复）。
#   本版改用 awk 按“整行字面相等”删除旧块（不把标记放进正则分隔符），并在
#   安装后校验：除 right-side 块外的内容必须与安装前逐字节一致、CRON_LINE
#   恰好 1 条；任一不满足立即用备份自动回滚。
#
# 回滚：
#   crontab -e 删除 instock-right-side-daily 块；或 RIGHT_SIDE_ENABLED=off。
#   整体还原：crontab /data/instock/backup/crontab.bak-pre-rightside-<TS>
# =============================================================================
set -euo pipefail

TAG_BEGIN="# >>> instock-right-side-daily >>>"
TAG_END="# <<< instock-right-side-daily <<<"
CRON_LINE='0 18 * * 1-5 HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /data/instock/ops/bin/run_right_side_cron.sh >> /data/instock/ops/monitor/logs/right-side/cron-launch.log 2>&1'

BACKUP_DIR="/data/instock/backup"
mkdir -p "${BACKUP_DIR}"
TS="$(date +%Y%m%d_%H%M%S)"
BK="${BACKUP_DIR}/crontab.bak-pre-rightside-${TS}"

# 安装前完整备份（即使当前没有 crontab 也保留空文件作为回滚点）。
crontab -l 2>/dev/null > "${BK}" || true
echo "[backup] ${BK} ($(wc -l < "${BK}") lines)"

TMP_NEW="$(mktemp /tmp/crontab.rightside.XXXXXX)"
EXPECTED_BASE="$(mktemp /tmp/crontab.expected.XXXXXX)"
ACTUAL_BASE="$(mktemp /tmp/crontab.actual.XXXXXX)"
trap 'rm -f "${TMP_NEW}" "${EXPECTED_BASE}" "${ACTUAL_BASE}"' EXIT

# 1) 用 awk 按整行字面匹配删除已有 right-side 块（含 BEGIN/END），得到“基线”。
awk -v b="${TAG_BEGIN}" -v e="${TAG_END}" '
  $0==b { inblock=1; next }
  $0==e { inblock=0; next }
  inblock!=1 { print }
' "${BK}" > "${EXPECTED_BASE}"

# 2) 基线 + 全新 right-side 块 = 待安装内容。
cp "${EXPECTED_BASE}" "${TMP_NEW}"
{
  echo "${TAG_BEGIN}"
  echo "# 右侧买卖日报：工作日18:00 准时启动，等主链就绪后回填+飞书自动发送（2026-11-28 授权）。"
  echo "# 回滚：删除本块；紧急停用 RIGHT_SIDE_ENABLED=off。日志 monitor/logs/right-side/ 与 right_side_cron.log。"
  echo "${CRON_LINE}"
  echo "${TAG_END}"
} >> "${TMP_NEW}"

# 3) 安装。
crontab "${TMP_NEW}"

# 4) 安装后校验：从线上 crontab 删除 right-side 块，剩余部分必须与基线一致；
#    CRON_LINE 必须恰好 1 条。失败自动回滚到安装前备份。
crontab -l 2>/dev/null | awk -v b="${TAG_BEGIN}" -v e="${TAG_END}" '
  $0==b { inblock=1; next }
  $0==e { inblock=0; next }
  inblock!=1 { print }
' > "${ACTUAL_BASE}"

rollback() {
  echo "[fatal] $1" >&2
  echo "[rollback] restoring ${BK}" >&2
  crontab "${BK}" || true
  exit "${2:-10}"
}

if ! diff -u "${EXPECTED_BASE}" "${ACTUAL_BASE}" >/dev/null; then
  diff -u "${EXPECTED_BASE}" "${ACTUAL_BASE}" >&2 || true
  rollback "non-right-side crontab content changed; refusing to keep install" 10
fi

LINE_N="$(crontab -l 2>/dev/null | grep -F -c "${CRON_LINE}" || true)"
if [ "${LINE_N}" != "1" ]; then
  rollback "expected exactly 1 right-side cron line, found ${LINE_N}" 11
fi

echo "[ok] right-side block installed; existing entries preserved."
echo "[installed] current right-side block:"
crontab -l 2>/dev/null | awk -v b="${TAG_BEGIN}" -v e="${TAG_END}" '
  $0==b { show=1 }
  show==1 { print }
  $0==e { show=0 }
'

echo "[cron service]:"
(systemctl is-active cron 2>/dev/null \
  || systemctl is-active crond 2>/dev/null \
  || service cron status 2>/dev/null | head -1 \
  || echo "unknown")

echo "[done] backup=${BK}"
