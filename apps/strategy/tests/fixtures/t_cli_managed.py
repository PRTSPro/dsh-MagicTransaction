# -*- coding: utf-8 -*-
# 测试夹具（test_backtest_cli.py）：manage 两遍路径的最小 A 股策略。
# manage 里**故意读 ma5 / atr_14** —— 这两列只在 ind 快照里；管线若不自建 ind 快照，
# 本策略会以 BadArgs 显性失败（判据可证伪，不是假绿）。
CONFIG = {"name": "t_cli_managed", "freq": "day",
          "universe": ["600000.SH", "000001.SZ"],
          "fin_sql": "b2_ind.sql",
          "period": ["20260701", "20260930"],
          "params": {"max_positions": 2, "pct_per_position": 0.3}}
REQUIRES = {"fields": ["close", "ma5", "atr_14"], "warmup_bars": 30}


def signals(ctx):
    return ctx.sql_signal(
        "WITH r AS (SELECT ts_code, time, "
        "  min(time) FILTER (WHERE time >= DATE '2026-09-08') OVER (PARTITION BY ts_code) AS t0 "
        "  FROM bars) "
        "SELECT ts_code, time, CASE WHEN time = t0 THEN 1 ELSE 0 END AS signal FROM r")


def manage(ctx):
    """只做一次探针：读锚点当日的 ma5 / atr_14（必须来自 ind 快照），不发任何决策 ——
    这样收敛快，且两次跑（自建 ind vs 显式 --ind）应当**逐位一致**。
    """
    if ctx.st.get("__probe__"):
        return
    ctx.st["__probe__"] = True
    for a in ctx.anchors().itertuples(index=False):
        ma = ctx.field(a.ts_code, "ma5", at=a.date)
        atr = ctx.field(a.ts_code, "atr_14", at=a.date)
        assert ma is not None and atr is not None, (a.ts_code, ma, atr)
