#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import logging
import datetime
import concurrent.futures
import pandas as pd
import instock.core.stockfetch as stf
import instock.core.tablestructure as tbs
import instock.lib.database as mdb
import instock.lib.trade_time as trd
from instock.lib.singleton_type import singleton_type

__author__ = 'myh '
__date__ = '2023/10 '


# 读取当天股票数据
class stock_data(metaclass=singleton_type):
    def __init__(self, date):
        try:
            self.data = stf.fetch_stocks(date)
        except Exception as e:
            logging.error(f"singleton.stock_data处理异常：{e}")

    def get_data(self):
        return self.data


# 读取股票历史数据（核心池改造版：只处理 v_core_pool，小票不拉；workers 默认降到 2）
class stock_hist_data(metaclass=singleton_type):
    def __init__(self, date=None, stocks=None, workers=2):
        if stocks is None:
            # 核心池来自数据库视图 v_core_pool：总市值≥200亿、剔ST、上市满1年
            try:
                _cp = pd.read_sql(
                    "SELECT code, name FROM v_core_pool ORDER BY code",
                    con=mdb.engine())
            except Exception as e:
                logging.error(f"singleton.stock_hist_data读取核心池v_core_pool异常：{e}")
                self.data = None
                return
            if _cp is None or len(_cp.index) == 0:
                self.data = None
                return
            _date_str = date.strftime("%Y-%m-%d") if isinstance(date, datetime.date) else str(date)
            stocks = [(_date_str, r["code"], r["name"])
                      for r in _cp.to_dict("records")]
        if not stocks:
            self.data = None
            return
        date_start, is_cache = trd.get_trade_hist_interval(stocks[0][0])
        _data = {}
        try:
            # 低频并发（默认2），避免对东财 push2his 形成高并发洪峰触发限流
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                future_to_stock = {executor.submit(stf.fetch_stock_hist, stock, date_start, is_cache): stock
                                   for stock in stocks}
                for future in concurrent.futures.as_completed(future_to_stock):
                    stock = future_to_stock[future]
                    try:
                        __data = future.result()
                        if __data is not None:
                            _data[stock] = __data
                    except Exception as e:
                        logging.error(f"singleton.stock_hist_data处理异常：{stock[1]}代码{e}")
        except Exception as e:
            logging.error(f"singleton.stock_hist_data处理异常：{e}")
        if not _data:
            self.data = None
        else:
            self.data = _data

    def get_data(self):
        return self.data
