-- =============================================================================
-- P2 分红数据底座 + 信号分红字段（2026-11-30）
-- 独立新增，不修改任何现有表列（watch_signal_daily 仅 ADD COLUMN，可 DROP 回滚）。
-- 回滚：
--   ALTER TABLE watch_signal_daily DROP COLUMN dividend_info;
--   DROP TABLE ts_dividend;
-- 执行前已备份全库结构：schema_before_dividend_20261130.sql.gz
-- =============================================================================

CREATE TABLE IF NOT EXISTS `ts_dividend` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `ts_code` VARCHAR(16) NOT NULL COMMENT '带后缀代码',
  `div_kind` VARCHAR(8) NOT NULL DEFAULT 'stock' COMMENT 'stock=个股分红, fund=基金分红',
  `period_date` DATE DEFAULT NULL COMMENT '分红年度 end_date 或基金收益基准 base_date',
  `ann_date` DATE DEFAULT NULL COMMENT '公告日（PIT 可见性依据）',
  `div_proc` VARCHAR(16) DEFAULT NULL COMMENT '预案/股东大会通过/实施',
  `cash_per_share` DECIMAL(12,5) DEFAULT NULL COMMENT '每股/每份税前现金分红(元)',
  `record_date` DATE DEFAULT NULL COMMENT '股权登记日',
  `ex_date` DATE DEFAULT NULL COMMENT '除权除息日',
  `pay_date` DATE DEFAULT NULL COMMENT '派息日',
  `base_year` VARCHAR(16) DEFAULT NULL COMMENT '分红年度/基金基准(原始值)',
  `dedup_hash` CHAR(32) NOT NULL COMMENT '业务字段哈希，幂等去重（接口存在整行重复）',
  `raw_json` LONGTEXT DEFAULT NULL COMMENT '接口原始行 JSON',
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_dedup` (`dedup_hash`),
  KEY `idx_code_ex` (`ts_code`, `ex_date`),
  KEY `idx_code_period` (`ts_code`, `period_date`),
  KEY `idx_code_ann` (`ts_code`, `ann_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='分红/基金分红方案(Tushare dividend/fund_div)';

ALTER TABLE `watch_signal_daily`
  ADD COLUMN `dividend_info` LONGTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL
  COMMENT 'PIT 分红信息 JSON：上次已派/在途预案/下次(已公告日期或历史月份推测窗口)'
  AFTER `resonance_label`;
