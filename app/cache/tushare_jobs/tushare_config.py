#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tushare token 统一读取与客户端初始化（jobs 自包含版）。

优先级：环境变量 TUSHARE_TOKEN > 配置文件 tushare_token.txt
日志脱敏：只打印前 4 位与后 4 位。
"""
import logging
import os
from pathlib import Path

TOKEN_FILE = os.environ.get("TUSHARE_TOKEN_FILE",
                            "/data/instock/config/tushare_token.txt")
PLACEHOLDER = "REPLACE_WITH_YOUR_TUSHARE_TOKEN"


def _mask(token):
    if not token or len(token) <= 8:
        return "***"
    return f"{token[:4]}...{token[-4:]}"


def get_token():
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if token:
        logging.info("Tushare token 来源：环境变量（%s）", _mask(token))
        return token
    p = Path(TOKEN_FILE)
    if p.exists():
        token = p.read_text(encoding="utf-8").strip()
        if token and token != PLACEHOLDER:
            logging.info("Tushare token 来源：配置文件 %s（%s）", TOKEN_FILE, _mask(token))
            return token
    raise RuntimeError(
        "未找到有效 Tushare token：设置环境变量 TUSHARE_TOKEN，"
        f"或替换 {TOKEN_FILE} 中的占位符。")


def get_pro():
    import tushare as ts
    ts.set_token(get_token())
    return ts.pro_api()


def pro_bar(**kwargs):
    import tushare as ts
    # tushare 1.4.29 的 pro_bar 不再接受 token，改用 api 参数传入 pro_api 实例
    kwargs.setdefault("api", get_pro())
    return ts.pro_bar(**kwargs)
