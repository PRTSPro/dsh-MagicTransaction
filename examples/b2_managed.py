# -*- coding: utf-8 -*-
r"""基础B2战法 v2 —— manage 契约全还原（出场/风控/仓位不再有迁移缺口）

原版：D:\CHESHI\strategies\基础B2战法.py（V9 on_bar 格式，日线，中证800池）
v1 迁移（b2_foundation.py）只搬了入场 + 15 根到期（无状态部分）；v2 用 manage(ctx)
把**全部状态型口径**搬进来（2026-09-24，manage 契约 §5 映射表逐条落地）：

  出场（原版 on_bar 持仓段 → manage 逐事件同构）：
    - 首次管理：基准 = 实际成交价；止损 = min(entry×0.95, entry − 2×ATR14)
    - 12% 部分止盈（卖半）→ 止损抬到成本（保本）
    - 盈利 >3% 后 ATR 追踪：stop = max(stop, peak − 1.5×ATR, entry×0.95)
    - close < stop → 全卖（跌停卖不出由引擎拒单，次日事件重试 —— 等价原版"不卖，明天再试"）
    - 持仓 ≥15 根 → 到期全卖
  风控（原版 on_risk → manage 组合段）：
    - 滚动 250 日回撤 DD>25% → 清仓 + 暂停开仓；DD<15% 自动复产
    - DD 15~25% → 缩仓（卖半首个持仓）+ 10 交易日冷却
  仓位（policy 在 CONFIG，引擎只提供机制）：
    - max_positions=3 → 引擎 --max-positions（pipeline 自动读 params）
    - pct_per_position=0.30 → 引擎 --size-fraction（CHESHI 口径：cash×ratio×0.95，我们取 cash×0.30）

口径差异（已知、如实记录）：
  - **快照价格口径（2026-09-25 重大修正，用户质疑驱动）**：撮合快照必须**前复权化**
    （每码价格 ÷ 该码导出末日累计因子 = 常数缩放：自身收益比例/KDJ/pct_chg 不变、
    ATR/均线同缩放）。此前用后复权快照——老股累计因子把价格放大到数千元/股，
    "一手 100 股"的资金预算失真 → 61 笔买入被"资金不足"系统性拒掉 → 错过
    002837/000811 等大赢单，同区间 +52.0% vs 原版(前复权) +121.8%；前复权化后
    重跑 **+126.1% / 回撤 -12.9% / 夏普 1.74**，最大赢单与原版逐一对上。
  - 部分卖出取整：原版 int(shares×0.5)；本版按 lot(100) floor、不足一手**拒单**
    （A 股卖出余股规则未建模）——高价股卖半可能被拒，出场由后续出场计划接管
    （2026-09-24 review 注记：这是自洽的模拟口径，并非"更贴近 A 股规则"）
  - 加仓抑制：原版持仓期 `if code in positions: continue`；本版 manage 每事件对持仓标的
    发当日 block（成交首日除外），语义等价
  - regime_filter_strong：原版 A/B 关闭态（False），未实现（缺 regime 数据）
"""

CONFIG = {
    "name": "b2_managed",
    "freq": "day",
    "universe": ["pool:csi800_real"],   # §5.7 一行真实引用（pools.duckdb）
    "period": ["20090105", "20260924"],
    "params": {
        # ---- 入场旋钮（继承 v1 / 原版 config，含寻优结果）----
        "j_oversold": 5,
        "j_overheat": 55,
        "j_rise_min": 5,
        "chg_min": 4.0,            # 原版百分数（SQL 内 /100）
        "upper_wick_max": 0.03,
        "bbi_dev_max": 0.05,
        "b1_lookback": 10,
        "amount_min": 5.0e7,       # A-data 单位=元（原版 5e4 千元）
        # ---- 出场（原版 on_bar）----
        "partial_take": 0.12,      # 12% 部分止盈（卖半）
        "trail_atr": 1.5,          # ATR 追踪倍数
        "trail_arm": 0.03,         # 盈利 >3% 才启动追踪
        "hard_stop": 0.95,         # entry×0.95（与 ATR 止损取 min —— 原版语义：取更低者）
        "atr_stop_mult": 2.0,      # entry − 2×ATR
        "stop_loss": -0.10,        # **原版引擎级硬止损**（CHESHI config，引擎在收盘独立执行，
                                   #   比 min(e×0.95, e−2ATR) 更紧 → 原版实际亏损分界在 -10%~-11%；
                                   #   2026-09-24 逐笔归因证实）
        "expire_bars": 15,         # 15 根到期
        # ---- 风控（原版 on_risk）----
        "dd_peak_window": 250,
        "dd_reduce": 0.15,
        "dd_liquidate": 0.25,
        "risk_reduce_cooldown": 10,
        # ---- 仓位（pipeline → 引擎机制）----
        "max_positions": 3,
        "pct_per_position": 0.30,
    },
}

REQUIRES = {
    "fields": ["close", "open", "high", "vol", "amount", "kdj_j", "ma5", "ma10", "ma20",
               "ma30", "pct_chg", "atr_14"],
    "warmup_bars": 30,
}


def signals(ctx):
    """入场条件（同 v1 的 5 条件 + 板块/流动性），直接输出 is_entry 0/1（边沿即买入决策）。

    v2 去掉 v1 的 15 根持有窗 —— 出场由 manage 接管（持窗只是 v1 无 manage 时的近似）。
    """
    p = CONFIG["params"]
    lb = int(p["b1_lookback"])
    rise_win = 20
    chg = p["chg_min"] / 100.0
    jo, jover, jrise = p["j_oversold"], p["j_overheat"], p["j_rise_min"]
    wick, bdev, amt = p["upper_wick_max"], p["bbi_dev_max"], p["amount_min"]

    q = f"""
    WITH base AS (
      SELECT ts_code, time, open, high, close, amount, kdj_j, pct_chg, ma5, ma10, ma20, ma30,
             min(kdj_j) OVER w1   AS j_min_lb,
             arg_min(time, kdj_j) OVER w1 AS j_low_time,
             count(kdj_j)  OVER w1 AS j_cnt,
             min(kdj_j)    OVER w2 AS j_min20
      FROM bars
      WINDOW w1 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {lb} PRECEDING AND CURRENT ROW),
             w2 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {rise_win} PRECEDING AND CURRENT ROW)
    ), at_low AS (
      SELECT b.*, l.close AS lo_close, l.ma5 AS lo_ma5, l.ma10 AS lo_ma10,
             l.ma20 AS lo_ma20, l.ma30 AS lo_ma30
      FROM base b
      LEFT JOIN base l ON l.ts_code = b.ts_code AND l.time = b.j_low_time
    ), cond AS (
      SELECT ts_code, time,
        (j_min_lb IS NOT NULL AND j_min_lb < {jo}
         AND lo_close IS NOT NULL AND lo_ma30 IS NOT NULL AND (lo_ma5+lo_ma10+lo_ma20+lo_ma30) > 0
         AND abs(lo_close / ((lo_ma5+lo_ma10+lo_ma20+lo_ma30)/4.0) - 1.0) <= {bdev}
         AND j_cnt >= 3) AS c_b1,
        (close > open) AS c_yang,
        (pct_chg IS NOT NULL AND pct_chg >= {chg}) AS c_chg,
        ((high - close) / NULLIF(close - open, 0) <= {wick}) AS c_wick,
        (kdj_j IS NOT NULL AND kdj_j < {jover}) AS c_j,
        (kdj_j IS NOT NULL AND j_min20 IS NOT NULL AND (kdj_j - j_min20) >= {jrise}) AS c_rise,
        (amount IS NOT NULL AND amount >= {amt}) AS c_liquid,
        (substr(ts_code, 1, 3) NOT IN ('300', '301', '688')
         AND substr(ts_code, 1, 1) NOT IN ('4', '8')) AS c_board
      FROM at_low
    )
    SELECT ts_code, time,
           (c_b1 AND c_yang AND c_chg AND c_wick AND c_j AND c_rise AND c_liquid AND c_board)::INT AS signal
    FROM cond ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)


def _plan_anchor(ctx, code, entry_date, entry_price, p):
    """锚点前瞻（契约 §3 修订）：一次试跑买入 = 一个独立持有期。

    从入场日起推演原版逐 bar 状态机（12% 部分止盈→保本、ATR 追踪、硬止损、15 根到期），
    返回 {partial_date, exit_dates(含 3 日重试窗), reason}；exit_dates 空 = 未触发（持有至今）。
    重试窗理由：跌停/停牌被引擎拒单后，同一出场计划在随后数日重试（对齐原版"不卖，明天再试"）。
    """
    bars = ctx.bars()
    b = bars.loc[bars["ts_code"] == code].sort_values("t").reset_index(drop=True)
    idx = b.index[b["t"] >= entry_date]
    if len(idx) == 0:
        return None
    b = b.loc[idx[0]:].reset_index(drop=True)
    entry = float(entry_price)
    atr = ctx.field(code, "atr_14", at=entry_date) or 0.0
    pct_stop = entry * p["hard_stop"]
    stop = min(pct_stop, entry - p["atr_stop_mult"] * atr) if atr > 0 else pct_stop
    engine_stop = entry * (1.0 + p["stop_loss"])   # 原版引擎级 -10% 硬止损（更紧者生效）
    peak, partial, partial_date = entry, False, None
    exit_i, reason = None, "持有中"
    for i, r in enumerate(b.itertuples()):
        close = float(r.close)
        peak = max(peak, close)
        pnl = (close - entry) / entry
        if not partial and pnl > p["partial_take"]:
            partial, partial_date, stop = True, str(r.t), entry     # 保本抬损
        if pnl > p["trail_arm"] and atr > 0:
            stop = max(stop, max(peak - p["trail_atr"] * atr, pct_stop))
        if close < stop or close < engine_stop:
            exit_i, reason = i, f"止损 {pnl*100:+.1f}%"
            break
        if i >= int(p["expire_bars"]):
            exit_i, reason = i, f"到期 {pnl*100:+.1f}%"
            break
    exit_dates = []
    if exit_i is not None:
        # 触发日 + 后续 15 根重试窗：跌停/停牌连环封板时逐日重试（对齐原版"不卖，明天再试"；
        # 3 日窗实测在连续跌停下会滞留仓位、放大亏损 —— 2026-09-24 定因）
        exit_dates = [str(b.loc[j, "t"]) for j in range(exit_i, min(exit_i + 16, len(b)))]
    # 持有期不加仓的 block 左端 = **入场日之后的下一根**（含入场日会连锚点自身买入一起滤掉）
    block_from = str(b.loc[1, "t"]) if len(b) > 1 and exit_dates else None
    return {"partial_date": partial_date, "exit_dates": exit_dates, "reason": reason,
            "block_from": block_from}


def manage(ctx):
    """① 锚点出场规划（一次性，每笔试跑买入一个独立持有期）
    ② 组合风控（逐事件，用当前轮真实状态；首轮为幻想状态 → 权益平坦、风控自然惰性）。"""
    p = CONFIG["params"]
    risk = ctx.st.setdefault("__risk__", {"paused": False, "reduce_until": None})

    # ---------- ① 锚点出场规划（只需一次；anchors 在整轮内不变）----------
    if not ctx.st.get("__planned__"):
        ctx.st["__planned__"] = True
        for a in ctx.anchors().itertuples(index=False):
            plan = _plan_anchor(ctx, a.ts_code, a.date, a.price, p)
            if plan is None or not plan["exit_dates"]:
                continue
            if plan["partial_date"]:
                ctx.sell(a.ts_code, frac=0.5, at=plan["partial_date"],
                         reason=f"部分止盈（{plan['partial_date']}）")
            for j, d in enumerate(plan["exit_dates"]):
                ctx.sell(a.ts_code, at=d, reason=plan["reason"] + ("（重试）" if j else ""))
            # 持有期不加仓（原版 `if code in positions: continue`）——窗口 = 入场日之后~出场（含重试窗）
            if plan["block_from"]:
                ctx.block_entries(plan["block_from"], plan["exit_dates"][-1], codes=[a.ts_code])

    # ---------- ② 组合风控（原版 on_risk；空仓日事件也推进 —— 清仓后暂停需持续生效）----------
    E = ctx.st.get("__eq__")
    if E is None:                       # 权益数组缓存（逐事件切片不再重复转字符串）
        eq = ctx.equity()
        E = (eq["_d"].to_numpy(), eq["equity"].to_numpy(dtype=float))
        ctx.st["__eq__"] = E
    dates, vals = E
    hist = vals[dates <= ctx.today]
    hist = hist[-int(p["dd_peak_window"]):]
    dd = 0.0
    if len(hist) and float(hist.max()) > 0:
        dd = (float(hist.max()) - float(hist[-1])) / float(hist.max())
    sold_today = set()
    if dd > p["dd_liquidate"]:
        for c in ctx.held:
            ctx.sell(c, reason=f"风控清仓(DD{dd*100:.0f}%)")
            sold_today.add(c)
        risk["paused"] = True
    elif dd > p["dd_reduce"] and (risk["reduce_until"] is None or ctx.today >= risk["reduce_until"]):
        if ctx.held:
            c = ctx.held[0]                          # 原版：codes[:1]（首个持仓）
            ctx.sell(c, frac=0.5, reason=f"风控缩仓(DD{dd*100:.0f}%)")   # frac 相对真实持仓
            sold_today.add(c)
            i = int((dates <= ctx.today).sum()) - 1
            j = min(i + int(p["risk_reduce_cooldown"]), len(dates) - 1)
            risk["reduce_until"] = str(dates[j])
    if risk["paused"] and dd < p["dd_reduce"]:
        risk["paused"] = False

# ---------- 风控暂停：全标的当日买单滤除（持续发，直到滚动 DD 收窄复产）----------
    if risk["paused"]:
        ctx.block_entries(ctx.today, ctx.today)
