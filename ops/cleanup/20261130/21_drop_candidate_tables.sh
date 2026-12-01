#!/usr/bin/env bash
# =====================================================================
# 6 张一次性备份/研究表 DROP 脚本（默认 DRY-RUN，加 --apply 才真正删除）
# 建议时机：2026-11-30 盘后主链(17:25)+右侧日报(18:00)验证成功、19:00 后；
#           或今晚跑批 marker 齐全后由 22_postclose_verify.sh 提示执行。
# 数据不备份（用户已确认）；仅保留表结构 DDL（/tmp 与本地 evidence 各一份）。
# 明确保护：ts_momentum_pick_daily（右侧日报现役）、ts_industry_breadth_daily（行业预聚合同现役）。
# =====================================================================
export LC_ALL=C
set -uo pipefail
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

DBQ="docker exec InStockDbService mariadb -uroot -proot -N instockdb"
DDL_OUT="/tmp/ddl_candidate_drop_20261130.sql"

# 待删：无现役代码引用的版本/备份/研究表（2026-11-30 实测行数）
TABLES=(
  "ts_momentum_pick_daily_v01_20261128"   # 18583
  "ts_momentum_pick_daily_bak_20261128"   # 18482
  "ts_momentum_pick_research_v07b"        # 43404
  "bak_ind_20261128"                      # 899640
  "bak_stock_20261128"                    # 227822
  "bak_res_20261128"                      # 790
)
# 硬保护：命中即中止（防止误改清单）
PROTECT_RE='^(ts_momentum_pick_daily|ts_industry_breadth_daily|ts_signal_market|ts_signal_industry|ts_signal_stock|ts_resonance_daily|ts_raw_daily|cn_stock_daily_kline)$'

echo "===== DROP candidate check $(date '+%F %T') apply=$APPLY ====="

# 0) 重新导出结构（幂等，仅 DDL）
docker exec InStockDbService mariadb-dump -uroot -proot --no-data --skip-comments instockdb "${TABLES[@]}" \
  > "$DDL_OUT" 2>/dev/null
echo "ddl_refreshed=$DDL_OUT bytes=$(stat -c %s "$DDL_OUT" 2>/dev/null)"

for t in "${TABLES[@]}"; do
  if [[ "$t" =~ $PROTECT_RE ]]; then echo "ABORT protected name in list: $t"; exit 9; fi

  exists=$($DBQ -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='instockdb' AND table_name='$t';" 2>/dev/null)
  [ "$exists" = "1" ] || { echo "SKIP absent: $t"; continue; }

  rows=$($DBQ -e "SELECT COUNT(*) FROM \`$t\`;" 2>/dev/null)
  # 视图依赖
  vrefs=$($DBQ -e "SELECT table_name FROM information_schema.views WHERE table_schema='instockdb' AND view_definition LIKE '%$t%';" 2>/dev/null)
  # 外键被引用
  frefs=$($DBQ -e "SELECT table_name, constraint_name FROM information_schema.key_column_usage WHERE table_schema='instockdb' AND referenced_table_name='$t';" 2>/dev/null)

  echo "----------------------------------------------------------------"
  echo "TABLE $t rows=${rows:-?} view_refs=[${vrefs:-none}] fk_refs=[${frefs:-none}]"
  if [ -n "$vrefs" ] || [ -n "$frefs" ]; then
    echo "  -> 存在依赖，跳过（需人工确认）"; continue
  fi

  if [ "$APPLY" = "1" ]; then
    $DBQ -e "DROP TABLE IF EXISTS \`$t\`;" && echo "  DROPPED $t (was ${rows} rows)"
  else
    echo "  DRY-RUN: 将 DROP TABLE $t（${rows} 行）；确认后加 --apply"
  fi
done

echo "===== done apply=$APPLY ====="
[ "$APPLY" = "0" ] && echo "这是预演，未删除任何表。真正执行：bash 21_drop_candidate_tables.sh --apply"
