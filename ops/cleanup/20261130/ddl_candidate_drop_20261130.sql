
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!40101 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;
DROP TABLE IF EXISTS `ts_momentum_pick_daily_v01_20261128`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `ts_momentum_pick_daily_v01_20261128` (
  `trade_date` date NOT NULL COMMENT '信号日 T（收盘后）',
  `code` varchar(6) NOT NULL,
  `ts_code` varchar(16) NOT NULL,
  `name` varchar(32) DEFAULT NULL,
  `industry` varchar(64) DEFAULT NULL,
  `ind_n` int(11) DEFAULT NULL COMMENT '当日该行业核心池有效样本数',
  `rank_scope` varchar(16) DEFAULT NULL COMMENT 'industry / all_fallback（ind_n<5 回退全市场）',
  `action` varchar(8) NOT NULL COMMENT 'BUY / SELL / AVOID',
  `path` varchar(24) DEFAULT NULL COMMENT 'STRONG/BREAKOUT/BOTH/TREND_EXIT/RISK_AVOID',
  `hit_flags` varchar(255) DEFAULT NULL COMMENT '命中条件与标记（含 ST/ALL_FALLBACK 等）',
  `rs_raw` double DEFAULT NULL COMMENT '0.4R63+0.2R126+0.2R189+0.2R252（hfq）',
  `rs_pct_all` double DEFAULT NULL COMMENT '全市场 RS 分位 CUME_DIST [0,1]',
  `rs_pct_ind` double DEFAULT NULL COMMENT '行业 RS 分位（小样本回退后采用值）',
  `rs_pct_ind_raw` double DEFAULT NULL COMMENT '回退前行业分位（审计）',
  `trend_template` tinyint(4) DEFAULT NULL COMMENT 'Minervini 趋势模板（本版4条件）',
  `breakout60` tinyint(4) DEFAULT NULL COMMENT '收盘突破前60日最高（hfq）',
  `vol_ratio20` double DEFAULT NULL COMMENT '当日量 / 前20日均量（不含当日）',
  `dist_high252` double DEFAULT NULL COMMENT '收盘/252日最高-1（hfq）',
  `amount20_wan` double DEFAULT NULL COMMENT '近20日均成交额（万元；2亿=20000）',
  `limit_state_t` varchar(24) DEFAULT NULL COMMENT 'normal/limit_up/one_word_up/limit_down/one_word_down/broken_limit',
  `mkt_gate` varchar(16) DEFAULT NULL COMMENT '当日正式风险门只读快照: open/conflict/headwind/unknown（不拦截）',
  `ref_close` double DEFAULT NULL COMMENT 'T 日收盘（不复权，记录用）',
  `entry_open_t1` double DEFAULT NULL COMMENT 'T+1 hfq 开盘价（可成交时）',
  `entry_vwap_t1` double DEFAULT NULL COMMENT 'T+1 hfq VWAP（敏感性）',
  `buyable_t1` tinyint(4) DEFAULT NULL COMMENT '1=可买入;0=一字/停牌不可买;NULL=尚未到 T+1',
  `skip_reason` varchar(32) DEFAULT NULL COMMENT 'one_word_up/suspended',
  `status` varchar(12) NOT NULL DEFAULT 'OPEN' COMMENT 'OPEN/EXPIRED/CLOSED',
  `exit_date` date DEFAULT NULL COMMENT '预留：提前退出日（组合状态机）',
  `exit_reason` varchar(32) DEFAULT NULL,
  `ret_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1开盘 -1（hfq）',
  `ret_t3` double DEFAULT NULL,
  `ret_t5` double DEFAULT NULL,
  `ret_t10` double DEFAULT NULL,
  `ret_t20` double DEFAULT NULL,
  `ret_vwap_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1 VWAP -1',
  `cost_ret_t5` double DEFAULT NULL COMMENT 'T+1开盘买、T+5收盘卖，扣佣金/印花税/过户费/滑点',
  `cost_ret_t20` double DEFAULT NULL,
  `max_up` double DEFAULT NULL COMMENT '入场至 T+20 区间最高（hfq，相对开盘）',
  `max_dd` double DEFAULT NULL COMMENT '入场至 T+20 区间最低（hfq，相对开盘）',
  `fwd_ret_t5_after_sell` double DEFAULT NULL COMMENT 'SELL：T+1开盘卖出后 T+5 相对卖出价（负=离场后下跌）',
  `fwd_ret_t20_after_sell` double DEFAULT NULL,
  `config_version` varchar(40) NOT NULL DEFAULT 'right-side-v0.1',
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  `updated_at` timestamp NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`trade_date`,`code`),
  KEY `idx_date_action` (`trade_date`,`action`),
  KEY `idx_status` (`status`),
  KEY `idx_code_date` (`code`,`trade_date`),
  KEY `idx_date_path` (`trade_date`,`path`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='右侧买卖推荐与 T+N 效果跟踪（独立于 ts_signal_* 底部评分）';
/*!40101 SET character_set_client = @saved_cs_client */;
DROP TABLE IF EXISTS `ts_momentum_pick_daily_bak_20261128`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `ts_momentum_pick_daily_bak_20261128` (
  `trade_date` date NOT NULL COMMENT '信号日 T（收盘后）',
  `code` varchar(6) NOT NULL,
  `ts_code` varchar(16) NOT NULL,
  `name` varchar(32) DEFAULT NULL,
  `industry` varchar(64) DEFAULT NULL,
  `ind_n` int(11) DEFAULT NULL COMMENT '当日该行业核心池有效样本数',
  `rank_scope` varchar(16) DEFAULT NULL COMMENT 'industry / all_fallback（ind_n<5 回退全市场）',
  `action` varchar(8) NOT NULL COMMENT 'BUY / SELL / AVOID',
  `path` varchar(24) DEFAULT NULL COMMENT 'STRONG/BREAKOUT/BOTH/TREND_EXIT/RISK_AVOID',
  `hit_flags` varchar(255) DEFAULT NULL COMMENT '命中条件与标记（含 ST/ALL_FALLBACK 等）',
  `rs_raw` double DEFAULT NULL COMMENT '0.4R63+0.2R126+0.2R189+0.2R252（hfq）',
  `rs_pct_all` double DEFAULT NULL COMMENT '全市场 RS 分位 CUME_DIST [0,1]',
  `rs_pct_ind` double DEFAULT NULL COMMENT '行业 RS 分位（小样本回退后采用值）',
  `rs_pct_ind_raw` double DEFAULT NULL COMMENT '回退前行业分位（审计）',
  `trend_template` tinyint(4) DEFAULT NULL COMMENT 'Minervini 趋势模板（本版4条件）',
  `breakout60` tinyint(4) DEFAULT NULL COMMENT '收盘突破前60日最高（hfq）',
  `vol_ratio20` double DEFAULT NULL COMMENT '当日量 / 前20日均量（不含当日）',
  `dist_high252` double DEFAULT NULL COMMENT '收盘/252日最高-1（hfq）',
  `amount20_wan` double DEFAULT NULL COMMENT '近20日均成交额（万元；2亿=20000）',
  `limit_state_t` varchar(24) DEFAULT NULL COMMENT 'normal/limit_up/one_word_up/limit_down/one_word_down/broken_limit',
  `mkt_gate` varchar(16) DEFAULT NULL COMMENT '当日正式风险门只读快照: open/conflict/headwind/unknown（不拦截）',
  `ref_close` double DEFAULT NULL COMMENT 'T 日收盘（不复权，记录用）',
  `entry_open_t1` double DEFAULT NULL COMMENT 'T+1 hfq 开盘价（可成交时）',
  `entry_vwap_t1` double DEFAULT NULL COMMENT 'T+1 hfq VWAP（敏感性）',
  `buyable_t1` tinyint(4) DEFAULT NULL COMMENT '1=可买入;0=一字/停牌不可买;NULL=尚未到 T+1',
  `skip_reason` varchar(32) DEFAULT NULL COMMENT 'one_word_up/suspended',
  `status` varchar(12) NOT NULL DEFAULT 'OPEN' COMMENT 'OPEN/EXPIRED/CLOSED',
  `exit_date` date DEFAULT NULL COMMENT '预留：提前退出日（组合状态机）',
  `exit_reason` varchar(32) DEFAULT NULL,
  `ret_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1开盘 -1（hfq）',
  `ret_t3` double DEFAULT NULL,
  `ret_t5` double DEFAULT NULL,
  `ret_t10` double DEFAULT NULL,
  `ret_t20` double DEFAULT NULL,
  `ret_vwap_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1 VWAP -1',
  `cost_ret_t5` double DEFAULT NULL COMMENT 'T+1开盘买、T+5收盘卖，扣佣金/印花税/过户费/滑点',
  `cost_ret_t20` double DEFAULT NULL,
  `max_up` double DEFAULT NULL COMMENT '入场至 T+20 区间最高（hfq，相对开盘）',
  `max_dd` double DEFAULT NULL COMMENT '入场至 T+20 区间最低（hfq，相对开盘）',
  `fwd_ret_t5_after_sell` double DEFAULT NULL COMMENT 'SELL：T+1开盘卖出后 T+5 相对卖出价（负=离场后下跌）',
  `fwd_ret_t20_after_sell` double DEFAULT NULL,
  `config_version` varchar(40) NOT NULL DEFAULT 'right-side-v0.1',
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  `updated_at` timestamp NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`trade_date`,`code`),
  KEY `idx_date_action` (`trade_date`,`action`),
  KEY `idx_status` (`status`),
  KEY `idx_code_date` (`code`,`trade_date`),
  KEY `idx_date_path` (`trade_date`,`path`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='右侧买卖推荐与 T+N 效果跟踪（独立于 ts_signal_* 底部评分）';
/*!40101 SET character_set_client = @saved_cs_client */;
DROP TABLE IF EXISTS `ts_momentum_pick_research_v07b`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `ts_momentum_pick_research_v07b` (
  `trade_date` date NOT NULL COMMENT '信号日 T（收盘后）',
  `code` varchar(6) NOT NULL,
  `ts_code` varchar(16) NOT NULL,
  `name` varchar(32) DEFAULT NULL,
  `industry` varchar(64) DEFAULT NULL,
  `ind_n` int(11) DEFAULT NULL COMMENT '当日该行业核心池有效样本数',
  `rank_scope` varchar(16) DEFAULT NULL COMMENT 'industry / all_fallback（ind_n<5 回退全市场）',
  `action` varchar(8) NOT NULL COMMENT 'BUY / SELL / AVOID',
  `path` varchar(24) DEFAULT NULL COMMENT 'STRONG/BREAKOUT/BOTH/TREND_EXIT/RISK_AVOID',
  `hit_flags` varchar(255) DEFAULT NULL COMMENT '命中条件与标记（含 ST/ALL_FALLBACK 等）',
  `rs_raw` double DEFAULT NULL COMMENT '0.4R63+0.2R126+0.2R189+0.2R252（hfq）',
  `rs_pct_all` double DEFAULT NULL COMMENT '全市场 RS 分位 CUME_DIST [0,1]',
  `rs_pct_ind` double DEFAULT NULL COMMENT '行业 RS 分位（小样本回退后采用值）',
  `rs_pct_ind_raw` double DEFAULT NULL COMMENT '回退前行业分位（审计）',
  `trend_template` tinyint(4) DEFAULT NULL COMMENT 'Minervini 趋势模板（本版4条件）',
  `breakout60` tinyint(4) DEFAULT NULL COMMENT '收盘突破前60日最高（hfq）',
  `vol_ratio20` double DEFAULT NULL COMMENT '当日量 / 前20日均量（不含当日）',
  `dist_high252` double DEFAULT NULL COMMENT '收盘/252日最高-1（hfq）',
  `amount20_wan` double DEFAULT NULL COMMENT '近20日均成交额（万元；2亿=20000）',
  `limit_state_t` varchar(24) DEFAULT NULL COMMENT 'normal/limit_up/one_word_up/limit_down/one_word_down/broken_limit',
  `mkt_gate` varchar(16) DEFAULT NULL COMMENT '当日正式风险门只读快照: open/conflict/headwind/unknown（不拦截）',
  `ref_close` double DEFAULT NULL COMMENT 'T 日收盘（不复权，记录用）',
  `entry_open_t1` double DEFAULT NULL COMMENT 'T+1 hfq 开盘价（可成交时）',
  `entry_vwap_t1` double DEFAULT NULL COMMENT 'T+1 hfq VWAP（敏感性）',
  `buyable_t1` tinyint(4) DEFAULT NULL COMMENT '1=可买入;0=一字/停牌不可买;NULL=尚未到 T+1',
  `skip_reason` varchar(32) DEFAULT NULL COMMENT 'one_word_up/suspended',
  `status` varchar(12) NOT NULL DEFAULT 'OPEN' COMMENT 'OPEN/EXPIRED/CLOSED',
  `exit_date` date DEFAULT NULL COMMENT '预留：提前退出日（组合状态机）',
  `exit_reason` varchar(32) DEFAULT NULL,
  `ret_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1开盘 -1（hfq）',
  `ret_t3` double DEFAULT NULL,
  `ret_t5` double DEFAULT NULL,
  `ret_t10` double DEFAULT NULL,
  `ret_t20` double DEFAULT NULL,
  `ret_vwap_t1` double DEFAULT NULL COMMENT 'T+1收盘 / T+1 VWAP -1',
  `cost_ret_t5` double DEFAULT NULL COMMENT 'T+1开盘买、T+5收盘卖，扣佣金/印花税/过户费/滑点',
  `cost_ret_t20` double DEFAULT NULL,
  `max_up` double DEFAULT NULL COMMENT '入场至 T+20 区间最高（hfq，相对开盘）',
  `max_dd` double DEFAULT NULL COMMENT '入场至 T+20 区间最低（hfq，相对开盘）',
  `fwd_ret_t5_after_sell` double DEFAULT NULL COMMENT 'SELL：T+1开盘卖出后 T+5 相对卖出价（负=离场后下跌）',
  `fwd_ret_t20_after_sell` double DEFAULT NULL,
  `config_version` varchar(40) NOT NULL DEFAULT 'right-side-v0.1',
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  `updated_at` timestamp NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`trade_date`,`code`),
  KEY `idx_date_action` (`trade_date`,`action`),
  KEY `idx_status` (`status`),
  KEY `idx_code_date` (`code`,`trade_date`),
  KEY `idx_date_path` (`trade_date`,`path`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='右侧买卖推荐与 T+N 效果跟踪（独立于 ts_signal_* 底部评分）';
/*!40101 SET character_set_client = @saved_cs_client */;
DROP TABLE IF EXISTS `bak_ind_20261128`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `bak_ind_20261128` (
  `trade_date` date NOT NULL,
  `industry` varchar(32) NOT NULL,
  `direction` varchar(8) NOT NULL,
  `score` double DEFAULT NULL,
  `coverage` double DEFAULT NULL,
  `label` varchar(8) DEFAULT NULL,
  `hit_flags` varchar(255) DEFAULT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
/*!40101 SET character_set_client = @saved_cs_client */;
DROP TABLE IF EXISTS `bak_stock_20261128`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `bak_stock_20261128` (
  `trade_date` date NOT NULL,
  `code` varchar(6) NOT NULL,
  `direction` varchar(8) NOT NULL,
  `score` double DEFAULT NULL,
  `coverage` double DEFAULT NULL,
  `label` varchar(8) DEFAULT NULL,
  `hit_flags` varchar(255) DEFAULT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
/*!40101 SET character_set_client = @saved_cs_client */;
DROP TABLE IF EXISTS `bak_res_20261128`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8 */;
CREATE TABLE `bak_res_20261128` (
  `trade_date` date NOT NULL,
  `code` varchar(6) NOT NULL,
  `name` varchar(32) DEFAULT NULL,
  `industry` varchar(32) DEFAULT NULL,
  `mkt_bottom` double DEFAULT NULL,
  `ind_bottom` double DEFAULT NULL,
  `stk_bottom` double DEFAULT NULL,
  `bottom_score` double DEFAULT NULL,
  `bottom_coverage` double DEFAULT NULL,
  `bottom_label` varchar(8) DEFAULT NULL,
  `mkt_top` double DEFAULT NULL,
  `ind_top` double DEFAULT NULL,
  `stk_top` double DEFAULT NULL,
  `top_score` double DEFAULT NULL,
  `top_coverage` double DEFAULT NULL,
  `top_label` varchar(8) DEFAULT NULL,
  `bottom_agree` double DEFAULT NULL,
  `top_agree` double DEFAULT NULL,
  `bottom_confidence` varchar(8) DEFAULT NULL,
  `top_confidence` varchar(8) DEFAULT NULL,
  `flags` varchar(255) DEFAULT NULL,
  `detail` text DEFAULT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

