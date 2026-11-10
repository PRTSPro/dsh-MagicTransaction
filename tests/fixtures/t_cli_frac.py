# -*- coding: utf-8 -*-
# 测试夹具（test_backtest_cli.py 的 [frac 透传] 段）：单遍路径的**逐笔仓位**最小策略。
#
# 缺陷单 DEF-20261016-05：策略在 signals() 里算出的 `frac`（= 保证金占可用现金比例，引擎口径）
# 此前在单遍路径被 runner 静默丢掉 ⇒ 退回全局 size_fraction（每笔相同）。
# 本夹具把"逐笔仓位"做成**可见、可断言、可解释**的形状：
#   frac_mode="const"  → 开仓 frac = frac_val（常数）⇒ 用来对拍「frac=c ≡ --size-fraction c」
#   frac_mode="bysym"  → 开仓 frac 随标的不同（BTC 0.04 / ETH 0.09）⇒ 证明"逐笔不同真生效"
#   frac_mode="none"   → **不输出 frac 列** ⇒ 对照：不给 frac 时行为退回 size_fraction
# ⚠️ 参数必须写在 CONFIG["params"]（`apply_params_override` 只认已存在的键；signals 读
#    模块全局 `CONFIG["params"]` —— `strat.params` 是副本，改它无效，本仓已踩过）。
CONFIG = {"name": "t_cli_frac", "freq": "60min",
          "bars": "crypto:1h",
          "universe": ["crypto:BTCUSDT,ETHUSDT"],
          "period": ["20260901", "20261010"],
          # B4a（2026-11-10）：crypto 策略必须显式声明资金费口径（否则 pipeline 直接
          # BadArgs）。本夹具只钉 frac 透传，资金费与它无关 ⇒ 显式关掉。
          "no_funding": True,
          "params": {"frac_mode": "const", "frac_val": 0.05, "max_positions": 2,
                     # 对照用：不给 frac 时引擎按它给保证金（可用 --params 覆盖）
                     "size_fraction": 0.5}}

#: "bysym" 模式：按标的给不同仓位
_BY_SYM = {"BTCUSDT": 0.04, "ETHUSDT": 0.09}


def signals(ctx):
    p = CONFIG["params"]
    mode = str(p.get("frac_mode") or "const")
    # 🔴 `p.get("frac_val") or 0.05` 会在 **frac_val=0 时静默变成 0.05**（0.0 是假值）——
    #    本仓踩过同款（`funding_rate=0.0` 被 `or` 吞掉）。必须用 `is None` 判。
    val = float(p["frac_val"]) if p.get("frac_val") is not None else 0.05
    if mode == "none":
        expr = None
    elif mode == "bysym":
        lit = ", ".join(f"('{k}', {v})" for k, v in _BY_SYM.items())
        expr = (f"COALESCE((SELECT f FROM (VALUES {lit}) AS t(sym, f) "
                f"WHERE t.sym = ts_code), {val}::DOUBLE)")
    else:                                        # const
        expr = f"{val}::DOUBLE"
    # 边沿 = 每只标的窗口内**第二根 bar** 给出 0→1（与 runner 的 lag 边沿语义对齐：
    # 只有 prev=0 的那根才成为 buy，frac 也只会挂在那根上）
    frac_sel = (f", CASE WHEN rn = 2 THEN {expr} ELSE NULL::DOUBLE END AS frac"
                if expr else "")
    return ctx.sql_signal(
        "WITH r AS (SELECT ts_code, time, row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn "
        "           FROM bars) "
        f"SELECT ts_code, time, CASE WHEN rn = 2 THEN 1 ELSE 0 END AS signal{frac_sel} "
        "FROM r")
