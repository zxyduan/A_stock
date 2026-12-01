# 运行时补丁层（compose 只读挂载，不重建镜像）

原则：镜像内文件不直接改；本地差异由 `docker-compose.yml` 的 `volumes` 以 `:ro` 挂载覆盖。
回滚：删除对应挂载行后 `docker compose -f /data/instock/docker-compose.yml up -d instock`。

## 已生效补丁

| 仓内补丁文件 | 挂载到容器内路径 | 修复问题 |
|---|---|---|
| `eastmoney_fetcher.py` | `/data/InStock/instock/core/eastmoney_fetcher.py:ro` | 镜像未装 brotli，东财 br/zstd 编码返回导致长字段 `r.json()` 报错；请求头降级为 `gzip,deflate` |
| `core/stockfetch.py` | `/data/InStock/instock/core/stockfetch.py:ro` | pandas 3.1.1 CoW 下 `.values[np.isnan(...)]=0.0` 就地写只读报错，`fetch_stock_hist`/`fetch_etf_hist` 返回 None；改为 `fillna(0.0)`（2 处） |
| `core/indicator/calculate_indicator.py` | `/data/InStock/instock/core/indicator/calculate_indicator.py:ro` | 指标计算 74 处 NaN、14 处 Inf 就地写只读报错；NaN 改 `fillna(0.0)`，Inf 改 `replace([np.inf,-np.inf],0.0)`；注释行与读取型 `.values` 保留 |
| `core/strategy/backtrace_ma250.py` | `/data/InStock/instock/core/strategy/backtrace_ma250.py:ro` | `ma250` NaN 就地写 → `fillna(0.0)` |
| `core/strategy/climax_limitdown.py` | `/data/InStock/instock/core/strategy/climax_limitdown.py:ro` | `vol_ma5` NaN 就地写 → `fillna(0.0)` |
| `core/strategy/enter.py` | `/data/InStock/instock/core/strategy/enter.py:ro` | `vol_ma5` NaN 就地写 → `fillna(0.0)` |
| `core/strategy/keep_increasing.py` | `/data/InStock/instock/core/strategy/keep_increasing.py:ro` | `ma30` NaN 就地写 → `fillna(0.0)` |
| `core/strategy/breakthrough_platform.py` | `/data/InStock/instock/core/strategy/breakthrough_platform.py:ro` | `ma60` NaN 就地写 → `fillna(0.0)` |
| `job/execute_daily_job.py` | `/data/InStock/instock/job/execute_daily_job.py:ro` | 解除指标/形态/策略/回测 4 处 `main()` 注释，恢复调度总作业链路 |
| `job/indicators_data_daily_job.py` | `/data/InStock/instock/job/indicators_data_daily_job.py:ro` | `run_check` 线程数 `workers=40 → 8`（2 核主机降档，避免线程过载） |
| `job/klinepattern_data_daily_job.py` | `/data/InStock/instock/job/klinepattern_data_daily_job.py:ro` | `workers=40 → 8` |
| `job/strategy_data_daily_job.py` | `/data/InStock/instock/job/strategy_data_daily_job.py:ro` | `workers=40 → 8` |
| `job/backtest_data_daily_job.py` | `/data/InStock/instock/job/backtest_data_daily_job.py:ro` | `workers=40 → 8` |
| `job/kline_delta_increment.py` | `/data/InStock/instock/job/kline_delta_increment.py:ro` | `baea67a/5c05b68`：盘后增量 qfq 日线 loader，`INSERT IGNORE`+主键 `(code,date,adjust)` 幂等；多线程前同步预热 `code_id_map_em()`；宿主 cron `45 17 * * 1-5` 调 `ops/kline_delta.sh` |
| `job/basic_data_other_daily_job.py` | `/data/InStock/instock/job/basic_data_other_daily_job.py:ro` | `09af582`：资金流四窗口 merge 后按 `(date,code)` 去重，消除 `1062 Duplicate entry` 整批回滚；去重发生时打 warning 行数差 |
| `web/dataTableHandler.py` | `/data/InStock/instock/web/dataTableHandler.py:ro` | `bfa89c6`：`/instock/api_data` 缺省 `date` 时不再向无 `%s` 的 SQL 传参，修复 500 `not all arguments converted`；`date` 始终参数化绑定 |
| `web/web_service.py` | `/data/InStock/instock/web/web_service.py:ro` | `84dc7cf`：生产 `debug=False`（关闭 traceback 外显与 autoreload）；对外收敛由 compose `ports: "127.0.0.1:9988:9988"` 完成（容器内仍须绑 `0.0.0.0`，不得改代码监听地址） |

## CoW 替换范式（pandas >= 3.0，CoW 恒开，`.values` 数组只读）

- NaN：`data['c'].values[np.isnan(data['c'].values)] = 0.0` → `data['c'] = data['c'].fillna(0.0)`
- Inf：`data['c'].values[np.isinf(data['c'].values)] = 0.0` → `data['c'] = data['c'].replace([np.inf, -np.inf], 0.0)`
- 安全写法：`data.loc[:, 'c'] = ...`、`data = data.copy()`、读取型 `.values`（如 `.values[0]`、`.values.astype(...)`）保持原样。
- 实测：显式 `.copy()` 后 `.values` 仍只读，故指标/策略站点必须整体替换，不能依赖副本豁免。

## 验证记录

- 单票 `fetch_stock_hist('600519')` 返回 `(727,12)`，`p_change` 无 NaN、`volume` 为 float64。
- 单票 `get_indicator` 返回 76 项、零 NaN/零零值；5 票小批函数层：指标 5/5、策略 50 次调用零异常、形态/回测按业务语义返回。
- `cn_stock_indicators` 表由作业 `prepare()` 自动建出并落 5 行实测指标值；其余信号表由对应作业首次运行自动建表。
- 全部补丁文件 `py_compile` 通过，调度模块 `IMPORT_OK`，Web `9988` 返回 200。
- 2026-11-09 现场只读审计（14:xx）：compose 17 项 `:ro` 挂载生效、宿主与容器内补丁 md5 一致；MySQL 3306 与 9001 未发布宿主端口，9988 仅 `127.0.0.1`；git 仓干净、`docker-compose.yml` 已纳入跟踪、无 `.bak-*` 残留；`cn_stock_daily_kline` qfq 6,091,314 行 / 4601 只、近 14 日缺口 0；行业/概念资金流当日重复组均为 0；去重补丁部署后窗口无新增 1062、无 read-only/Traceback/参数类报错；白天一次全作业耗时 1076.3 秒（≈18 分钟）。
- v2 增量 loader 小批验证（`KLINE_LIMIT=50`、窗口 20261101..20261106 已收盘历史）：`ok=50 empty=0 error=0 rows_inserted=0`，表行数前后均 6,091,314、`DELTA_HEALTH gap14d=0`，幂等零新增成立；备用件位于 `app/cache/kline_delta_increment_v2.py` 与 `ops/kline_delta_v2.sh`，未接管现版 17:45 cron。
- 只读验收脚本 `ops/p1_night_verify.sh`：白天基线 `VERDICT=WARN`、0 FAIL；两条 WARN 为"未到 17:45 增量窗口"，属预期；1062 统计口径限定部署后（12:45:00 后）且仅认规范时间戳行，避免把部署前旧账计入。

## 尚未落地（后续项，按优先级）

- **Web 认证与会话安全**：当前无登录认证、`xsrf_cookies=False`、`cookie_secret` 硬编码于 `web_service.py`；`debug=False` 与回环绑定已完成。引入登录态/POST 写接口前必须：开启 XSRF、轮换并环境变量外置 `cookie_secret`、加 Basic Auth/登录；安全组不放行 9988。
- **增量 K 线增强件（已备妥、未接管现版 cron）**：`/data/instock/app/cache/kline_delta_increment_v2.py`（交易日闸口、empty/error 分离、非零退出、水位健康检查、错误全量落盘、去掉隐式 DDL）与 `/data/instock/ops/kline_delta_v2.sh`（flock、rc 透传、错峰可选）；现版 `ops/kline_delta.sh` 仍由宿主 17:45 cron 调用，待首轮自然运行观测后切换。
- **预防性候选件（已存 `patches/candidates/`，默认不启用，`apply_candidates.sh` 默认 dry-run）**：
  - `basic_data_other_daily_job.v2_candidate.py`：行业/概念按 `(date,name)` 去重；`--apply job` 后作业下次启动自然加载、无需重启容器；当前两表当日重复组为 0，属预防增强；写库先删后插非事务，中期评估事务化。
  - `dataTableHandler.v2_candidate.py`：`get_data(name)` 对缺失键由 KeyError 500 改为 404 JSON；`--apply web` 落盘后必须 `bash ops/ops.sh restart-app` 才生效，故安排在收盘低峰。
  - 切换命令：`bash patches/candidates/apply_candidates.sh --apply job|web|all`；回滚见脚本末尾 `.bak-时间戳` 拷回说明。
- **调度错峰**：全作业白天手工运行耗时约 18 分钟，若今晚 17:30 作业跨 17:45，将增量 cron 由 `45 17` 调整为 `30 18`（v2.sh 方案 A）；是否改点以今晚首轮自然运行的真实结束时刻为准。
- 信号表现状：`cn_stock_indicators`、`cn_stock_pattern` 及 9 张 `cn_stock_strategy_*` 已建出并有数据；`backtest_data_daily_job` 按信号表末列回填未来收益率仍待连续交易日累积验证。
- `low_atr.py` 两处为注释代码、无有效站点，未挂载；其余无 CoW 站点的策略文件未挂载。
- 日志轮转已配置 `/etc/logrotate.d/instock`（copytruncate，daily/rotate 14）；备份仅本机、14 天滚动，恢复演练与异地留存待 P2。
