v3 2026-11-30 热修：dividend_info_for 选在途预案增加
1) 公告日必须晚于最近一次已实施除息日(last_ex)；
2) 预案公告超 proposed_max_age_days(默认540天) 未落地则视为陈旧残留。
修复 002601.SZ 因 period_date 错配(预案20230630/实施20230930)导致的2023孤儿预案误报。
回滚：cp build_watch_daily.py.bak.20261130_stale* 覆盖 JOB_C/build_watch_daily.py。
