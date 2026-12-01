#!/usr/bin/env bash
# =====================================================================
# 盘后只读核验：清理后首个交易日（2026-11-30）主链/日报是否正常。
# 用法：bash 22_postclose_verify.sh [YYYYMMDD]
# 全绿后再执行 21_drop_candidate_tables.sh --apply。
# =====================================================================
export LC_ALL=C
D="${1:-$(date +%Y%m%d)}"
DASH="${D:0:4}-${D:4:2}-${D:6:2}"
OPS=/data/instock/ops
TJ=/data/instock/app/cache/tushare_jobs
DBQ="docker exec InStockDbService mariadb -uroot -proot -N instockdb"
pass=0; warn=0; fail=0
ok(){ echo "[PASS] $1"; pass=$((pass+1)); }
wn(){ echo "[WARN] $1"; warn=$((warn+1)); }
no(){ echo "[FAIL] $1"; fail=$((fail+1)); }

echo "===== post-close verify $DASH $(date '+%F %T') ====="

# 1) 容器
docker ps --format '{{.Names}} | {{.Status}}' | grep -q InStockDbService.*healthy \
  && ok "DB healthy" || no "DB 未 healthy"
docker ps --format '{{.Names}}' | grep -qx InStock && ok "InStock 容器在运行" || no "InStock 容器不在"

# 2) 数据日期
for t in ts_raw_daily ts_index_daily ts_signal_industry ts_signal_stock ts_resonance_daily; do
  col=$($DBQ -N -e "SELECT column_name FROM information_schema.columns WHERE table_schema='instockdb' AND table_name='$t' AND data_type IN ('date','datetime') ORDER BY ordinal_position LIMIT 1;" 2>/dev/null)
  mx=$($DBQ -N -e "SELECT MAX(\`$col\`) FROM \`$t\`;" 2>/dev/null)
  [ "$mx" = "$DASH" ] && ok "$t 最新=$mx" || wn "$t 最新=$mx（期望 $DASH；若非交易日可忽略）"
done

# 3) 作业报告
for f in "$TJ/work/run_${DASH}.txt" "$TJ/work/signal_run_${DASH}.txt"; do
  if [ -f "$f" ]; then
    grep -q 'FAIL' "$f" && { no "$(basename "$f") 含 FAIL"; tail -8 "$f"; } || ok "$(basename "$f") 无 FAIL"
  else
    wn "缺少 $f（主链可能尚未跑完）"
  fi
done

# 4) 飞书 marker
find "$OPS/monitor/logs" -name "*${D}*.ok" -type f 2>/dev/null | sed 's#^#marker: #'
find "$OPS/monitor/logs" -name "*${D}*.ok" -type f 2>/dev/null | grep -q . && ok "存在 $D 发送 marker" || wn "未发现 $D 的 .ok marker（若尚未到 17:50/18:00 可忽略）"

# 5) cron 三条仍在
n=$(crontab -l 2>/dev/null | grep -cE 'run_daily_cron|run_all.sh|run_right_side_cron')
[ "$n" = "3" ] && ok "3 条现役 cron 齐全" || no "cron 有效条目数=$n（期望3）"

# 6) 日志尾部错误扫描（最近主链/右侧）
echo "----- run_daily cron.log tail"; tail -n 6 "$TJ/cron.log" 2>/dev/null
echo "----- signal tail"; tail -n 6 "$TJ/signal_cron.log" 2>/dev/null
echo "----- right-side tail"; tail -n 8 "$TJ/right_side_cron.log" 2>/dev/null

echo "===== SUMMARY pass=$pass warn=$warn fail=$fail ====="
if [ "$fail" = 0 ]; then
  echo "若无 WARN 且 marker 齐全，可在 19:00 后执行：bash 21_drop_candidate_tables.sh --apply"
else
  echo "存在 FAIL，先排查，暂不 DROP 表；必要时用本地 instock_deleted_code_20261130.tar.gz 回滚代码。"
fi
