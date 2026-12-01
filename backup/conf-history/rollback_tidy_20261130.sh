#!/bin/bash
# 回滚 2026-11-30 目录归位（仅移回被 mv 的文件；新增的 README/副本保留无害）。
set -euo pipefail
D=/data/instock
H="$D/backup/conf-history"
TS=20261130
for b in docker-compose.yml.bak-20261128-083422 docker-compose.yml.bak-before-monthly-083524; do
  if [ -f "$H/$b" ]; then mv -n "$H/$b" "$D/$b"; echo "restored $b"; fi
done
if [ -f "$D/archive/core_pool.tsv.${TS}" ]; then
  mv -n "$D/archive/core_pool.tsv.${TS}" "$D/core_pool.tsv"; echo "restored core_pool.tsv"
fi
echo "rollback finished. crontab/container/db were never changed."
