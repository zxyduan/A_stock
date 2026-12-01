#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性驱动：复用 backfill_etf_by_code_20261130 的同口径逻辑，仅补采 159796。

不重写任何取数/复权/upsert 代码，仅替换标的、起止日并以 --apply 执行，
保证与现役 48 只 ETF 完全同口径（qfq=原价×当日因子/最新因子；amount 元）。
"""
import sys

import backfill_etf_by_code_20261130 as B

B.CODES = ["159796"]
B.START = "20220303"   # 基金成立日 2022-03-03，回填完整历史
B.END = "20261201"
sys.argv = ["backfill_159796", "--apply"]
raise SystemExit(B.main())
