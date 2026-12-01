#!/bin/bash
# 部署“陈旧预案过滤”热修：备份现役 -> 替换 -> 编译 -> 留版本快照。
set -euo pipefail
JOB_H=/data/instock/app/cache/tushare_jobs
JOB_C=/data/InStock/instock/cache/tushare_jobs
SRC=$JOB_H/build_watch_daily.py.new_20261130
DST=$JOB_H/build_watch_daily.py
BAK=$JOB_H/build_watch_daily.py.bak.20261130_stale
SNAP=/data/instock/ops/watchlist/code_20261130_v3_stale_proposed

[ -f "$SRC" ] || { echo "缺少 $SRC"; exit 1; }
if [ -e "$BAK" ]; then BAK="${BAK}.$(date +%H%M%S)"; fi
cp -p "$DST" "$BAK"
echo "backup -> $BAK"
cp "$SRC" "$DST"

docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
  python3 -m py_compile build_watch_daily.py && echo COMPILE_OK

grep -q "proposed_max_age_days" "$DST" && echo "marker present"
mkdir -p "$SNAP"
cp "$DST" "$SNAP/build_watch_daily.py"
cat > "$SNAP/README.txt" <<'EOF'
v3 2026-11-30 热修：dividend_info_for 选在途预案增加
1) 公告日必须晚于最近一次已实施除息日(last_ex)；
2) 预案公告超 proposed_max_age_days(默认540天) 未落地则视为陈旧残留。
修复 002601.SZ 因 period_date 错配(预案20230630/实施20230930)导致的2023孤儿预案误报。
回滚：cp build_watch_daily.py.bak.20261130_stale* 覆盖 JOB_C/build_watch_daily.py。
EOF
echo "snapshot -> $SNAP"
echo DEPLOY_OK
