# -*- coding: utf-8 -*-
# 测试夹具（test_manage.py / test_backtest_cli.py）：**目标权重再平衡**的最小可判据策略。
#
# 用途：钉死 manage 的**买入原语**（契约 v5，2026-10-11）——
#   ctx.target_weight(code, w) ⇒ 目标金额 = equity × w ⇒ 差额买入/卖出（ctx.target_qty）。
# 此前 manage 只有 sell ⇒ 目标权重在框架里表达不了（只能退到单遍 qty + NAV 代理估计）。
#
# 判据：K 只等权 ⇒ 期末各持仓市值应彼此接近（±15%），且**必须有买入成交**（不是只卖不买）。
CONFIG = {"name": "t_manage_target", "freq": "day",
          "universe": ["600000.SH", "000001.SZ", "600519.SH"],
          "fin_sql": "b2_ind.sql",
          "period": ["20260701", "20260930"],
          "params": {"target_w": 0.3}}


def signals(ctx):
    """入场边沿：窗口内首个交易日给全部 K 只 0→1（manage 随后按目标权重调仓）。

    ⚠️ 用**窗口内第 2 根**给信号（`row_number() = 2`），不用"首根"也不用固定日期：
    ① 边沿检测靠 `lag(signal)`，**首根没有前置行 ⇒ 边沿检不出**（实测踩到：bars 窗口=下单窗口时
       夹具的"首根给 1"直接导致 "信号未产生任何买入边沿"）；
    ② 固定日期依赖 bars 预热段（管线按 start/end 物化，预热段不一定覆盖该日期）。
    """
    return ctx.sql_signal(
        "WITH r AS (SELECT ts_code, time, "
        "  row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn FROM bars) "
        "SELECT ts_code, time, CASE WHEN rn = 2 THEN 1 ELSE 0 END AS signal FROM r")


def manage(ctx):
    """首事件按目标权重建仓（K 只等权）；之后不再干预（交给引擎自然持有）。"""
    if ctx.st.get("rebalanced"):
        return
    ctx.st["rebalanced"] = True
    w = float(CONFIG["params"]["target_w"])
    for code in CONFIG["universe"]:
        ctx.target_weight(code, w, reason="equal-weight")
