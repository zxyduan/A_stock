#!/bin/bash
# 红利扩池（2026-11-30）运维脚本：生成codes / 分红拉取 / 信号回补 / 临时启停 / 状态
# 在宿主机运行：bash run_expand_ops_20261130.sh <gen|div|enable|disable|status|sig_safe>
# 设计：
#   - 新增标的默认 enabled=0，不进 18:10 cron；
#   - sig_safe 仅在回补窗口临时 enabled=1，trap 保证退出（含报错）时置回 0；
#   - 信号区间回补由 build_watch_daily 自动判定 is_backfill -> 不维护状态机、不推送。
set -uo pipefail

JOB_H=/data/instock/app/cache/tushare_jobs
JOB_C=/data/InStock/instock/cache/tushare_jobs
CSV=watchlist_expand_dividend_20261130.csv
SRC=watchlist_expand_dividend_20261130.csv
TOK=$JOB_C/tushare_token.txt
LOGD=/data/instock/ops/monitor/logs/watch
mkdir -p "$LOGD"

gen_codes() {
  docker exec -w "$JOB_C" InStock bash -lc \
    "tail -n +2 '$CSV' | cut -d, -f1 | tr -d '\"' | paste -sd, -" \
    > "$JOB_H/expand_codes.txt"
  echo "expand_codes.txt bytes=$(wc -c < "$JOB_H/expand_codes.txt")"
  head -c 160 "$JOB_H/expand_codes.txt"; echo
}

enable_new() {
  docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import db
SRC = "watchlist_expand_dividend_20261130.csv"
c = db.get_conn(); cur = c.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=1 WHERE src_file=%s", (SRC,))
c.commit()
print("enabled new rows:", cur.rowcount)
print("enabled total:", db.query(c, "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
c.close()
PY
}

disable_new() {
  docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import db
SRC = "watchlist_expand_dividend_20261130.csv"
c = db.get_conn(); cur = c.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=0 WHERE src_file=%s", (SRC,))
c.commit()
print("disabled new rows:", cur.rowcount)
print("enabled total (should be 27):",
      db.query(c, "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
c.close()
PY
}

status() {
  docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import db
c = db.get_conn()
for r in db.query(c,
    "SELECT enabled,strategy_tag,COUNT(*) FROM cfg_watchlist "
    "GROUP BY enabled,strategy_tag ORDER BY enabled DESC,strategy_tag"):
    print("enabled=%s tag=%s n=%s" % r)
print("enabled_total:", db.query(c,
      "SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0])
c.close()
PY
}

pull_div() {
  local codes
  codes=$(cat "$JOB_H/expand_codes.txt")
  docker exec -e PYTHONIOENCODING=utf-8 \
    -e TUSHARE_TOKEN_FILE="$TOK" -w "$JOB_C" InStock \
    python3 pull_dividend.py --codes "$codes" --apply \
    2>&1 | tee "$LOGD/expand_dividend_20261130.log"
}

backfill_sig() {
  local codes
  codes=$(cat "$JOB_H/expand_codes.txt")
  docker exec -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
    python3 build_watch_daily.py --start 20251118 --end 20261127 \
      --codes "$codes" \
    2>&1 | tee "$LOGD/expand_signal_backfill_20261130.log"
}

sig_safe() {
  # 后台回补入口：开启 -> 回补 -> 无论结果关闭
  enable_new
  trap 'echo "[trap] ensure disabled"; disable_new' EXIT
  backfill_sig
  local rc=$?
  disable_new
  trap - EXIT
  echo "[sig_safe] done rc=$rc"
  exit "$rc"
}

case "${1:-}" in
  gen) gen_codes ;;
  div) pull_div ;;
  enable) enable_new ;;
  disable) disable_new ;;
  status) status ;;
  sig) backfill_sig ;;
  sig_safe) sig_safe ;;
  *) echo "usage: $0 {gen|div|enable|disable|status|sig|sig_safe}"; exit 2 ;;
esac
