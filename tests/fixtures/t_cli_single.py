# -*- coding: utf-8 -*-
# 测试夹具（test_backtest_cli.py）：单遍路径的最小 A 股策略。
# 信号 = 窗口内第一个交易日给出 0→1 边沿（用 FILTER 取「≥2026-09-08 的首根」，避免写死行号随日历漂移）。
CONFIG = {"name": "t_cli_single", "freq": "day",
          "universe": ["600000.SH", "000001.SZ"],
          "fin_sql": "b2_ind.sql",          # bars="lake" 的契约要求（与是否用指标无关）
          "period": ["20260701", "20260930"]}


def signals(ctx):
    return ctx.sql_signal(
        "WITH r AS (SELECT ts_code, time, "
        "  min(time) FILTER (WHERE time >= DATE '2026-09-08') OVER (PARTITION BY ts_code) AS t0 "
        "  FROM bars) "
        "SELECT ts_code, time, CASE WHEN time = t0 THEN 1 ELSE 0 END AS signal FROM r")
