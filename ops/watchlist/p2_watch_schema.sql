-- =====================================================================
-- P2 自选池每日技术支撑扫描 · 3 张新表 DDL（v1, 2026-11-30）
-- 来源：P2_自选池支撑扫描方案_20261130.md 第 4 节
-- 纪律：只新增表，不修改任何现有表；执行前 DDL 已留档 backup/conf-history。
-- 字符集 utf8mb4 / InnoDB；MariaDB 10.6，JSON 为 LONGTEXT 别名。
-- =====================================================================

-- 4.1 池配置（服务器唯一来源；CSV 可追溯导入）
CREATE TABLE IF NOT EXISTS `cfg_watchlist` (
  `ts_code`          VARCHAR(16) NOT NULL COMMENT '带后缀代码，如 600900.SH / 510880.SH',
  `name`             VARCHAR(64) NULL,
  `strategy_tag`     VARCHAR(32) NOT NULL DEFAULT 'dividend'
                     COMMENT 'dividend/dividend_etf/right/value/cash_bond',
  `support_override` DECIMAL(12,4) NULL COMMENT '手填真实支撑价（不复权，仅最新口径）',
  `enabled`          TINYINT(1) NOT NULL DEFAULT 1,
  `alert_level`      VARCHAR(16) NOT NULL DEFAULT 'event'
                     COMMENT 'event=仅状态变化/daily=每日汇总/off=停用提醒',
  `note`             VARCHAR(1024) NULL,
  `src_file`         VARCHAR(128) NULL,
  `created_at`       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at`       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                     ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_enabled_tag` (`enabled`, `strategy_tag`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='P2 自选池配置';

-- 4.2 每日每只一行（幂等）
CREATE TABLE IF NOT EXISTS `watch_signal_daily` (
  `trade_date`         DATE NOT NULL,
  `ts_code`            VARCHAR(16) NOT NULL,
  `close_qfq`          DECIMAL(12,4) NULL,
  `pct_chg`            DECIMAL(8,3) NULL,
  `dv_ttm`             DECIMAL(10,4) NULL,
  `pe_ttm`             DECIMAL(12,3) NULL,
  `ma60`               DECIMAL(12,4) NULL,
  `ma120`              DECIMAL(12,4) NULL,
  `ma250`              DECIMAL(12,4) NULL,
  `w_ma20`             DECIMAL(12,4) NULL,
  `w_ma60`             DECIMAL(12,4) NULL,
  `above_w_ma60`       TINYINT(1) NULL,
  `support_1`          DECIMAL(12,4) NULL COMMENT '最近主支撑价',
  `support_1_type`     VARCHAR(32) NULL,
  `support_1_dist`     DECIMAL(8,3) NULL COMMENT '百分比，(close-s)/close*100',
  `support_candidates` JSON NULL COMMENT '[{type,price,dist,primary}]',
  `state`              VARCHAR(24) NULL
                       COMMENT 'NONE/NEAR/TOUCH_STABLE/BREAK_DOWN/RECLAIM/TREND_WEAK',
  `state_detail`       VARCHAR(512) NULL,
  `resonance_i`        DECIMAL(6,2) NULL COMMENT 'ts_signal_stock bottom.score（底部/机会分）',
  `resonance_s`        DECIMAL(6,2) NULL COMMENT 'ts_signal_stock top.score（顶部/风险分）',
  `resonance_label`    VARCHAR(64) NULL COMMENT 'bottom.label/top.label 组合',
  `created_at`         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`trade_date`, `ts_code`),
  KEY `idx_code_date` (`ts_code`, `trade_date`),
  KEY `idx_state_date` (`trade_date`, `state`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='P2 自选池每日信号';

-- 4.3 状态机/去重/冷却（仅单日实时运行维护；历史回补不写本表）
CREATE TABLE IF NOT EXISTS `watch_alert_state` (
  `ts_code`            VARCHAR(16) NOT NULL,
  `last_state`         VARCHAR(24) NULL,
  `last_support_type`  VARCHAR(32) NULL,
  `last_support_price` DECIMAL(12,4) NULL,
  `first_trigger_date` DATE NULL,
  `last_alert_date`    DATE NULL,
  `near_cooldown_until` DATE NULL COMMENT 'NEAR 冷却截止交易日（含）',
  `alert_count_20d`    INT NOT NULL DEFAULT 0,
  `updated_at`         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                       ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='P2 告警状态机';
