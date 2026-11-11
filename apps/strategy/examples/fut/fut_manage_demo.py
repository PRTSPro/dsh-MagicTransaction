# -*- coding: utf-8 -*-
r"""期货 manage 演示（futures manage demo）—— 展示 `managed_fut` 的 ctx（2026-10-13）。

**这是 `manage(ctx)` 的活文档**：同一个策略文件既有 `signals()`（单遍入场）又有
`manage()`（两遍出场），走的是管线的**两遍路径**（首轮幻想试跑 → manage → 终跑）。

## 三条期货特有的纪律（都在 `manage` 里体现）

1. **决策时刻用 `ctx.at`**（= 该交易日的**末根 bar 时刻**，由 `state_fut` 三件套如实给出）。
   🔴 期货收市时刻随品种与日/夜盘变化（15:00 / 23:00 / 次日 02:30…）⇒ **没有任何固定
   offset** 能把"交易日"变成可执行时刻；写死 `f"{today} 15:00:00"` 会在夜盘品种上
   把决策挪到错误的时刻。`ctx` 的方法一律用 `ctx.at`，策略**不需要**（也**不应该**）自己拼。
2. **平仓一律走 `ctx.close()`/`ctx.target()`**（内部带 `reduce_only=True`）：
   `pos()` 读的是**冻结参考态**，与终跑实时态可能分叉 ⇒ 手写一条裸 `sell` 在终跑里
   可能变成**开空**（加密域 2026-10-03 实测过这个真 bug）。
3. **手数看保证金**：1 万元档下单手保证金 2200~3600 元 ⇒ 本演示按
   `lots = int(可用权益 × 0.3 / 单手保证金)` 自己算（`ctx.pos()["margin"]` 给的是**持仓**的
   保证金，新开仓要用 `ctx.equity` 与 `ctx.field(sym,'close')` 估）。`frac`（保证金占权益比）
   是引擎口径的另一条路，价格越低的品种拿到的名义敞口越大（见 fut_trend_ma 的注释）。

⚠️ **策略文件顶层禁止 `import`**（loader 在受限命名空间里执行：`__import__ not found`）。
"""
CONFIG = {
    "name": "fut_manage_demo",
    # 1 万元档可跑的 4 个品种（C/FG/SA/RM；CS 缺费率 ⇒ 引擎 fail-closed）
    "universe": ["fut:C0.DCE,FG0.CZCE,SA0.CZCE,RM0.CZCE"],
    "bars": "fut:1d",
    "freq": "day",
    "period": ["20250101", "20261013"],
    "capital": 10000,
    "params": {
        "ma": 20,             # 趋势线
        "min_rows": 25,       # 预热
        "lot_cash": 0.30,     # 单仓保证金占权益目标（0.30 ⇒ 约 3.3 倍名义，1 万元下现实）
        "stop_pct": 0.05,     # 权益止损：浮亏 ≥ 5% 权益 ⇒ 平仓
        "max_positions": 2,
    },
}

REQUIRES = {"fields": ["close"], "warmup_bars": 25}


def signals(ctx):
    """入场：收盘站上 MA20 ⇒ 目标做多（只做多；期货支持做空但本域**空头侧未验证**）。"""
    p = CONFIG["params"]
    ma, mn = int(p["ma"]), int(p["min_rows"])
    q = f"""
    WITH j AS (
      SELECT b.ts_code, b.time, b.close, b.trading_day,
             avg(b.close) OVER (PARTITION BY b.ts_code
                                ORDER BY b.time
                                ROWS BETWEEN {ma - 1} PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b
    )
    SELECT ts_code, time,
           CASE WHEN rn >= {mn} AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """出场：① 跌破 MA20 平仓；② 浮亏 ≥ 权益 5% 平仓；③ 保证金占用过高时不再开仓。"""
    p = CONFIG["params"]
    ma, stop = int(p["ma"]), float(p["stop_pct"])
    eq = ctx.equity
    eq_now = float(eq.loc[eq["trading_day"].astype(str) == ctx.today, "equity"].iloc[-1]) \
        if len(eq.loc[eq["trading_day"].astype(str) == ctx.today]) else float(eq["equity"].iloc[-1])

    for sym in list(ctx.held):
        pos = ctx.pos(sym)
        if pos is None:
            continue
        # ② 止损：浮亏（负的 unrealized）达到权益的 stop_pct ⇒ 平掉
        if pos["unrealized"] <= -stop * eq_now:
            ctx.close(sym, reason=f"止损：浮亏 {pos['unrealized']:.0f} ≥ {stop:.0%}×权益")
            continue
        # ① 破线离场：只需 MA20 与当日收盘（`history` 只回看 <= today，防前视）
        hist = ctx.history(sym, ma)
        close = ctx.field(sym, "close")
        if len(hist) >= ma and close is not None and float(close) < sum(hist) / len(hist):
            ctx.close(sym, reason=f"破 MA{ma}：收盘 {float(close):.1f} < 均线")

    # ③ 组合层：保证金占用超过权益 60% ⇒ 不再新开（这一条改动**决策集**，是 manage 的
    #    价值所在：空仓期也要持续推进风控，所以事件轴包含**空仓日**）
    used = float(ctx.positions["margin"].sum()) if len(ctx.positions) else 0.0
    if used > 0.60 * eq_now:
        return

    # 加仓到上限（缺口由信号入场承担；这里演示**按手数**开仓 + ctx.at 时刻）
    room = int(p["max_positions"]) - len(ctx.held)
    if room <= 0:
        return
    for sym in ctx.ids():
        if room <= 0 or sym in ctx.held:
            continue
        close = ctx.field(sym, "close")
        if close is None:
            continue
        hist = ctx.history(sym, ma)
        if len(hist) < ma or float(close) < sum(hist) / len(hist):
            continue
        pos = ctx.pos(sym)
        # 单手保证金 ≈ 名义 × 保证金率；这里用"持仓/名义"反推保证金率不现实，
        # 故走引擎的 frac 口径（保证金占权益比）—— 两条路都在 ctx 上，按需选。
        if pos is None:
            ctx.open(sym, "long", frac=float(p["lot_cash"]) * room,
                     reason="加仓：站上均线且保证金占用未超限")
            room -= 1
