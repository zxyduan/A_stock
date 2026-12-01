# InStock 生产服务器运维地图

> 最近整理：2026-11-30。本文件只描述路径与运维约定，**不记录任何密码 / Token / Webhook 内容**。

## 1. 服务与入口

- 编排文件：`/data/instock/docker-compose.yml`（修改前先复制到 `backup/conf-history/`）。
- 容器：
  - `InStockDbService`：MariaDB，库名 `instockdb`，数据目录 `mariadb/data`，3306 不发布到宿主。
  - `InStock`：应用容器，Web 仅绑定 `127.0.0.1:9988`。
- 数据库查询示例（密码从 compose 环境变量或密码管理器取，勿写入本文件）：
  `docker exec -i InStockDbService mariadb --default-character-set=utf8mb4 -uroot -p instockdb -e "SELECT 1;"`

## 2. 定时任务（root crontab，工作日）

| 时间 | 入口 | 作用 | 日志 / 锁 |
|---|---|---|---|
| 17:25 | `ops/bin/run_daily_cron.sh` | 数据拉取 + K线/估值/行业/情绪 + 信号链 | flock `/var/lock/instock-daily.lock`；`app/cache/tushare_jobs/` 下日志与 `work/` |
| 17:50 | `ops/monitor/run_all.sh`（`INSTOCK_LOCAL=1`） | 监控告警 + 共振日报，飞书推送 | `ops/monitor/logs/`，sent 标记在 `logs/sent/` |
| 18:00 | `ops/bin/run_right_side_cron.sh` | 右侧策略日报 | `ops/monitor/logs/right-side/`，锁 `/var/lock/right-side-daily.lock` |

注意：

- OOS 开关机需保证工作日至少开机到 **19:30** 以后（备份窗口拟设 19:10，待电源方案确认后挂 cron）。
- 周末全库备份需要单独的开机窗口；若不能保证，`--full` 改为手动执行。
- 非交易日信号链会自动 SKIP。

## 3. 目录约定

| 路径 | 用途 / 处置规则 |
|---|---|
| `app/cache/tushare_jobs/` | 现役采集与信号作业代码、`tushare_token.txt`(600)、运行日志、`work/`。与容器 cache 挂载同源，**未做迁移，禁止整体移动/改名**。 |
| `ops/bin/` | cron 调用的现役入口脚本。 |
| `ops/monitor/` | 监控、数据质量、共振/右侧日报与日志。 |
| `ops/cleanup/` | 历次清理/核验脚本的持久留档（如 `20261130/`）。 |
| `ops/docs/` | 运维文档留档。 |
| `patches/` | compose 以 `:ro` 只读挂载进容器的补丁与旧 cron/supervisor 配置，**勿移动/改名**。 |
| `mariadb/data` | 数据库物理文件，禁止直接改动；调优文件 `mariadb/z-instock-tune.cnf`。 |
| `backup/` | 逻辑备份、crontab 历史；`backup/conf-history/` 存配置变更历史、MANIFEST 与回滚脚本。 |
| `archive/` | 已确认无引用的历史导出/文件归档（不直接删除）。 |
| `init/` | 首次初始化脚本与 schema。 |
| `proxy.txt`、`eastmoney_cookie.txt` | **0 字节占位文件，但被 compose 显式挂载，禁止删除或改名**；需要时只改内容。 |

## 4. 数据库表与删除纪律

- 现役核心：`ts_raw_daily/daily_basic/moneyflow/adj_factor/stk_limit`（原始层）、`cn_stock_daily_kline`、`cn_etf_daily_kline`、`ts_signal_market/industry/stock`、`ts_resonance_daily`、`ts_core_pool_daily`、`ts_industry_breadth_daily`、`ts_market_breadth_daily`、`ts_market_sentiment`、`ts_index_daily`、`cn_stock_valuation_daily` 等。
- 2026-11-30 时点的 6 张待删历史/研究表：
  `bak_ind_20261128`、`bak_stock_20261128`、`bak_res_20261128`、
  `ts_momentum_pick_daily_v01_20261128`、`ts_momentum_pick_daily_bak_20261128`、
  `ts_momentum_pick_research_v07b`。
- 已做一次性异地逻辑备份：`backup/candidate_drop_6tables_20261130.sql.gz`（服务器与本地各一份，SHA256 前缀 `43ba1b93`）。
- **删除门控**：最早 2026-12-05（信号大版本切换后满 5 个交易日）**且**例行备份与恢复验证落地后，才允许由带双门控的脚本执行；在此之前保留原表。
- 周末低峰对核心表执行 `ANALYZE TABLE`，修正 `information_schema` 统计估算失真（只更新统计信息，不改数据）。

## 5. 告警与密钥路径（只存路径，不存内容）

- 飞书机器人 webhook：`/root/.config/stock-monitor/feishu_webhook`（600）；ntfy topic 为备用（国内到达率差）。
- Tushare token：`app/cache/tushare_jobs/tushare_token.txt`（600）。
- 告警优先级：飞书为主，ntfy 仅备用。

## 6. 本次（2026-11-30）归位与回滚

- 清单：`backup/conf-history/MANIFEST_20261130.tsv`。
- 回滚：`bash backup/conf-history/rollback_tidy_20261130.sh`。
- 本次仅 `mv` 归档与新增文件，**未删除任何文件、未改 crontab、未重启容器、未改数据库**。
- `/root/cleanup_20261130/` 为 11-30 盘后核验原路径副本，当晚核验后可归入 `ops/cleanup/20261130/`（已复制一份）。

## 7. 待决策 / 未自动执行

1. 备份增强 `ops/bin/backup_db_enhanced.sh --critical|--full` 的电源窗口、OSS 异地、`ts_resonance_daily` 是否入日包。
2. OOS 开关机时段与周末全库窗口；是否开通 OSS（建议实例 RAM 角色 + 私有 bucket）。
3. `/data/instock` git 工作区存在未提交的删除/修改；是否做**仅本地 commit 检查点（不 push）**。
4. 三大功能顺序：大盘情绪/历史分位日报 → 自选池支撑提醒 → 持仓与补卖日报（需成交流水/持仓）→ 红利策略与分红财务数据。
