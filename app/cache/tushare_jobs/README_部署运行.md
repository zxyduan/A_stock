# jobs 脚本职责说明

> 完整部署、上线步骤、回滚与调度以主目录 **`00_开机工作流.md`** 为准；本文件只说明各脚本职责。

## 脚本清单

| 脚本 | 类型 | 职责 |
|---|---|---|
| config.py | 基础 | 常量、白名单、表名、限频参数 |
| ratelimit.py | 基础 | 滑动窗口限流器（≤160 次/分） |
| tushare_config.py | 基础 | token 读取（环境变量 > 文件），日志脱敏 |
| db.py | 基础 | pymysql 连接 + INSERT IGNORE/upsert 幂等写库 |
| raw_schema.py | 基础 | raw/中间层建表 DDL（ts_ 前缀，不覆盖原表） |
| etf_list.py | 基础 | 40 只代表性 ETF 清单 |
| pull_tushare.py | 拉取 | 按 trade_date 全市场拉取，index_dailybasic 权限兜底 |
| build_kline.py | 加工 | 精确复权公式算 qfq/hfq → cn_stock_daily_kline |
| build_spot_val.py | 加工 | 每日截面 cn_stock_spot + 估值 cn_stock_valuation_daily |
| build_industry.py | 加工 | 行业聚合 → ts_industry_daily |
| build_sentiment.py | 加工 | 涨跌停/一字板情绪 → ts_market_sentiment |
| pull_etf.py | 拉取 | ETF 免费源（东财主、腾讯备）→ cn_etf_daily_kline |
| backfill_kline.py | 回补 | 历史回补；`--rebuild` 即 C 模式全历史统一重算、东财备份 qfq_em |
| validate_seam.py | 校验 | 复权连续性/口径统一（隐含收益率 vs p_change） |
| run_daily.py | 编排 | 串联每日步骤，产出运行摘要 |

## 关键口径速查

- 复权：qfq = 当日价 × 当日因子 / 最新因子；hfq = 当日价 × 当日因子。
- 单位：daily.amount 千元 ×1000；daily_basic 市值/股本 万 ×10000；
  index_dailybasic 本身即元/股，**勿再换算**；moneyflow 万元。
- 所有写入幂等、断点续跑；spot 先删当日再插。
- 依赖见 requirements.txt；运行摘要写入 `$TS_JOB_WORKDIR`。
