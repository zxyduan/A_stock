-- =====================================================================
-- P2b 红利指数成分权重（PIT 版本），2026-11-30
-- 由 pull_index_constituent.py --apply 自动 CREATE；本文件仅作 DDL 留档。
-- =====================================================================
CREATE TABLE IF NOT EXISTS `cfg_index_constituent` (
  `index_code` VARCHAR(16) NOT NULL COMMENT '指数代码',
  `trade_date` DATE NOT NULL COMMENT '权重快照/生效日',
  `con_code`   VARCHAR(16) NOT NULL COMMENT '成分股代码（带后缀）',
  `con_name`   VARCHAR(64) NULL COMMENT '成分股名称（本地 ts_stock_basic 映射）',
  `weight`     DOUBLE NULL COMMENT '权重(%)',
  `src`        VARCHAR(32) NOT NULL DEFAULT 'tushare_index_weight',
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
               ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`index_code`, `trade_date`, `con_code`),
  KEY `idx_code_date` (`index_code`, `trade_date`),
  KEY `idx_con_code` (`con_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='指数成分权重版本（PIT）';
