CREATE TABLE `cfg_watchlist` (
  `ts_code` varchar(16) NOT NULL COMMENT '带后缀代码，如 600900.SH / 510880.SH',
  `name` varchar(64) DEFAULT NULL,
  `strategy_tag` varchar(32) NOT NULL DEFAULT 'dividend' COMMENT 'dividend/dividend_etf/right/value/cash_bond',
  `support_override` decimal(12,4) DEFAULT NULL COMMENT '手填真实支撑价（不复权，仅最新口径）',
  `enabled` tinyint(1) NOT NULL DEFAULT 1,
  `alert_level` varchar(16) NOT NULL DEFAULT 'event' COMMENT 'event=仅状态变化/daily=每日汇总/off=停用提醒',
  `note` varchar(1024) DEFAULT NULL,
  `src_file` varchar(128) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_at` datetime NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`ts_code`),
  KEY `idx_enabled_tag` (`enabled`,`strategy_tag`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='P2 自选池配置';
