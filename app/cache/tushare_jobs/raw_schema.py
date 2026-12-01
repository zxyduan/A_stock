#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tushare 原始/中间层建表 DDL（字段对齐官方，保留来源，不覆盖原系统表）。"""

RAW_DDL = [
    # 股票基础信息（含行业）
    """CREATE TABLE IF NOT EXISTS `ts_stock_basic` (
      `ts_code` varchar(16) NOT NULL, `symbol` varchar(10), `name` varchar(32),
      `area` varchar(16), `industry` varchar(32), `fullname` varchar(64),
      `market` varchar(16), `exchange` varchar(16), `list_status` varchar(4),
      `list_date` date, `delist_date` date, `is_hs` varchar(4),
      `act_name` varchar(64), `act_ent_type` varchar(32),
      PRIMARY KEY (`ts_code`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 未复权日线
    """CREATE TABLE IF NOT EXISTS `ts_raw_daily` (
      `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
      `open` double, `high` double, `low` double, `close` double, `pre_close` double,
      `change` double, `pct_chg` double, `vol` double COMMENT '手',
      `amount` double COMMENT '千元', `ah_vol` double, `ah_amount` double,
      PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 复权因子
    """CREATE TABLE IF NOT EXISTS `ts_adj_factor` (
      `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
      `adj_factor` double, PRIMARY KEY (`ts_code`,`trade_date`)
      ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 每日指标
    """CREATE TABLE IF NOT EXISTS `ts_raw_daily_basic` (
      `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL, `close` double,
      `turnover_rate` double, `turnover_rate_f` double, `volume_ratio` double,
      `pe` double, `pe_ttm` double, `pb` double, `ps` double, `ps_ttm` double,
      `dv_ratio` double, `dv_ttm` double, `total_share` double COMMENT '万股',
      `float_share` double, `free_share` double, `total_mv` double COMMENT '万元',
      `circ_mv` double, `limit_status` int,
      PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 资金流（金额万元）
    """CREATE TABLE IF NOT EXISTS `ts_raw_moneyflow` (
      `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
      `buy_sm_vol` double, `buy_sm_amount` double, `sell_sm_vol` double, `sell_sm_amount` double,
      `buy_md_vol` double, `buy_md_amount` double, `sell_md_vol` double, `sell_md_amount` double,
      `buy_lg_vol` double, `buy_lg_amount` double, `sell_lg_vol` double, `sell_lg_amount` double,
      `buy_elg_vol` double, `buy_elg_amount` double, `sell_elg_vol` double, `sell_elg_amount` double,
      `net_mf_vol` double, `net_mf_amount` double,
      PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 大盘指数每日指标（doc128：2000 分；接口单位 total_mv 元、total_share 股，
    # 与 daily_basic 的万元/万股不同，无需换算）
    """CREATE TABLE IF NOT EXISTS `ts_index_dailybasic` (
      `ts_code` varchar(16) NOT NULL, `trade_date` date NOT NULL,
      `total_mv` double COMMENT '元', `float_mv` double COMMENT '元',
      `total_share` double COMMENT '股', `float_share` double COMMENT '股',
      `free_share` double COMMENT '股',
      `turnover_rate` double, `turnover_rate_f` double,
      `pe` double, `pe_ttm` double, `pb` double,
      PRIMARY KEY (`ts_code`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",

    # 行业聚合结果
    """CREATE TABLE IF NOT EXISTS `ts_industry_daily` (
      `industry` varchar(32) NOT NULL, `trade_date` date NOT NULL,
      `n` int, `avg_pct_chg` double, `median_pe_ttm` double, `median_pb` double,
      `net_mf_amount` double COMMENT '万元', `total_mv` double COMMENT '万元',
      PRIMARY KEY (`industry`,`trade_date`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]


def ensure_raw_tables(conn):
    with conn.cursor() as cur:
        for ddl in RAW_DDL:
            cur.execute(ddl)
    conn.commit()
