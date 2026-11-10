# -*- coding: utf-8 -*-
# 测试夹具（test_backtest_cli.py 的 [frac-merge] 段）：**两遍路径（有 manage）**的逐笔仓位最小策略。
#
# 缺陷单 DEF-20261016-07（2026-10-16）：
#   `runner.run_to_parquet` 已把信号 SQL 的 `frac` 写进 **entries**（DEF-20261016-05 修的那层），
#   但 `managed.merge()`（entries + manage 决策 → decisions_final）**无条件 `df["frac"] = pd.NA`**
#   ⇒ 只要策略带 `manage` 就走两遍路径、逐笔仓位在合并时被**静默抹平**，引擎退回全局
#   `size_fraction`（每笔相同）。实测同策略同区间：**+30.0% → +74.7%**（决策集逐位相同）。
#
# 本夹具与 `t_cli_frac.py` **同构**，唯一差别 = 带 `manage()` ⇒ 走两遍路径（merge 是丢失点）：
#   frac_mode="const" → 开仓 frac = frac_val（常数）⇒ 对拍「frac=c ≡ --size-fraction c」
#   frac_mode="bysym" → 开仓 frac 随标的不同（BTC 0.04 / ETH 0.09）⇒ 逐笔不同真生效
#   frac_mode="none"  → **不输出 frac 列** ⇒ 对照：退回 size_fraction（两遍路径该列恒在但全空）
# ⚠️ 参数必须写在 CONFIG["params"]（`apply_params_override` 只认已存在的键；signals 读模块全局
#    `CONFIG["params"]` —— `strat.params` 是副本，改它无效，本仓已踩过）。
CONFIG = {"name": "t_cli_frac_managed", "freq": "60min",
          "bars": "crypto:1h",
          "universe": ["crypto:BTCUSDT,ETHUSDT"],
          "period": ["20260901", "20261010"],
          # B4a（2026-11-10）：crypto 策略必须显式声明资金费口径（否则 pipeline 直接
          # BadArgs）。本夹具只钉 frac 在 merge 里没被抹平，与资金费无关 ⇒ 显式关掉。
          "no_funding": True,
          "params": {"frac_mode": "const", "frac_val": 0.05, "max_positions": 2,
                     # 对照用：不给 frac 时引擎按它给保证金（可用 --params 覆盖）
                     "size_fraction": 0.5}}

#: "bysym" 模式：按标的给不同仓位
_BY_SYM = {"BTCUSDT": 0.04, "ETHUSDT": 0.09}


def signals(ctx):
    """目标方向 + 逐笔仓位（返回列与单遍夹具相同：ts_code/time/signal[/frac]）。"""
    p = CONFIG["params"]
    mode = str(p.get("frac_mode") or "const")
    # `p.get("frac_val") or 0.05` 会在 **frac_val=0 时静默变成 0.05**（0.0 是假值）—— 必须用 is None 判。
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
    # 只有 prev=0 的那根才成为 buy，frac 也只挂在那根上）
    frac_sel = (f", CASE WHEN rn = 2 THEN {expr} ELSE NULL::DOUBLE END AS frac"
                if expr else "")
    return ctx.sql_signal(
        "WITH r AS (SELECT ts_code, time, row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn "
        "           FROM bars) "
        f"SELECT ts_code, time, CASE WHEN rn = 2 THEN 1 ELSE 0 END AS signal{frac_sel} "
        "FROM r")


def manage(ctx):
    """**缺陷现场形态**：`manage` 存在但**一条决策都不发**（`crypto_trend_daily` 同款）。

    单遍/两遍的分岔只由「有没有 `manage`」决定，与 manage 发不发决策**无关** ——
    因此这条 `return None` 足以把策略推进两遍路径（= merge 生效 = 修前丢 frac 的那条路）。
    """
    return None
