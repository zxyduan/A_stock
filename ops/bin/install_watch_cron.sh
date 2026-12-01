#!/usr/bin/env bash
# =============================================================================
# P2 自选池支撑 cron 幂等安装器（2026-11-30）
#   * 安装前备份当前 crontab 到 /data/instock/backup/crontab.bak-pre-watch-<ts>
#   * bash -n 校验包装脚本、建日志目录、加可执行权限
#   * 已存在 instock-watch-daily 块则不重复追加（幂等）
# 回滚：crontab <备份文件>；或删除 # >>>/<<< instock-watch-daily 块。
# 急停：WATCH_ENABLED=off（可在 cron 行前加环境变量，或临时注释该块）。
# =============================================================================
set -euo pipefail

OPS_DIR="/data/instock/ops"
BIN="${OPS_DIR}/bin/run_watch_cron.sh"
LOG_DIR="${OPS_DIR}/monitor/logs/watch"
BACKUP_DIR="/data/instock/backup"
TAG_BEGIN="# >>> instock-watch-daily >>>"
TAG_END="# <<< instock-watch-daily <<<"
TS="$(date +%Y%m%d_%H%M%S)"
BAK="${BACKUP_DIR}/crontab.bak-pre-watch-${TS}"

mkdir -p "${BACKUP_DIR}" "${LOG_DIR}"

if [ ! -f "${BIN}" ]; then
  echo "[fatal] 缺少 ${BIN}，请先 scp run_watch_cron.sh 到该路径" >&2
  exit 2
fi

# 兼容 Windows 编辑可能带入的 CRLF
sed -i 's/\r$//' "${BIN}"
chmod +x "${BIN}"
bash -n "${BIN}" && echo "[ok] bash -n ${BIN}"

crontab -l > "${BAK}" 2>/dev/null || true
echo "[ok] crontab 已备份: ${BAK}"

if crontab -l 2>/dev/null | grep -qF "${TAG_BEGIN}"; then
  echo "[skip] 已存在 instock-watch-daily 块，未重复安装。当前块："
  crontab -l 2>/dev/null | sed -n "/${TAG_BEGIN//\//\\/}/,/${TAG_END//\//\\/}/p"
  exit 0
fi

TMP="$(mktemp)"
crontab -l 2>/dev/null > "${TMP}" || true
cat >> "${TMP}" <<'EOF'

# >>> instock-watch-daily >>>
# P2 自选池支撑：工作日18:10启动，等主链就绪后状态迁移推送（周五全池速览）。
# 急停 WATCH_ENABLED=off；日志 ops/monitor/logs/watch/，marker logs/sent/watch-*.ok。
# 回滚：删除本块或 crontab 恢复 /data/instock/backup/crontab.bak-pre-watch-*。
10 18 * * 1-5 HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /data/instock/ops/bin/run_watch_cron.sh >> /data/instock/ops/monitor/logs/watch/cron-launch.log 2>&1
# <<< instock-watch-daily <<<
EOF
crontab "${TMP}"
rm -f "${TMP}"

echo "[ok] 已安装。当前 watch 块："
crontab -l 2>/dev/null | sed -n "/${TAG_BEGIN//\//\\/}/,/${TAG_END//\//\\/}/p"
echo "[ok] 现有 cron 块标记："
crontab -l 2>/dev/null | grep -E '^# >>>|^[0-9].*run_' | sed 's/^/  /'
