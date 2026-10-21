# -*- coding: utf-8 -*-
r"""加密 **5m 反转双向 + 杠杆**（研究驱动，2026-10-03）。

**这份策略不是 B2 的移植** —— 它是在 `_research_5m.py` / `_research_sl.py` 的事件研究
结论上重写的。B2 那套"超跌 + 阳线 + ATR 追踪 + 15 根到期"在 5m 上被证明净收益为负
（见 `评估_5m双向_20261003.md`），故**逻辑整体换掉**。

## 一、研究结论（决定这份策略长什么样）

样本：6 只 5m（BTC/ETH/SOL/ZEC/XRP/DOGE）× 2024-01~2026-10，1,738,100 行；
判据：往返成本 **7bp**（taker 5 + maker 2），另给**按日聚合**的 t 值（抗重叠样本虚高）。

| 信号族 | 结论 | 数据 |
|:--|:--|:--|
| **做多反转**（近 w 根跌 ≥ thr 且当根阳线） | ✅ **唯一正 edge** | `rev12_up_20` 持有 96 根：毛 **+66bp**、净 **+59bp**、按日 **t=7.6**、n=10,946、胜率 55% |
| 同信号 **加 2% 固定止损** | ⚠️ 净收益掉到 **+8bp**（**58% 被扫**） | ⇒ **不能用紧固定止损**，要用**宽 ATR 追踪** |
| **做空反转**（近 w 根涨 ≥ thr 且当根阴线） | ❌ **全档为负** | 最好 −7.8bp；中位数为正、均值为负 ⇒ **右尾（暴涨）拖垮**，止损越紧亏越少但仍负 |
| 通道突破 / 放量 / taker 主动买卖 | ❌ 扣 7bp 后**一律为负** | ⇒ 5m 上**只有均值回复，没有动量** |

⇒ 策略形态：**做多 = 反转 + 宽 ATR 追踪 + 长持有（8 小时）**；
**做空 = 保留但用独立参数（更紧止损 / 更短持有），默认开启以便用回测证伪其贡献**。

## 二、杠杆

`leverage` 走引擎口径：`仓位 = 保证金 × 杠杆 / 价格`。杠杆**不改变成本率**（按名义额收），
所以它放大的是"**净收益 / 保证金**"——**只有净收益为正时才有意义**（本策略做多侧为正）。

强平边界（引擎维持保证金档位 0.4%~10%）：

```text
  爆仓距离 ≈ 1/L − mmr      L=3 ⇒ ≈33%   L=5 ⇒ ≈19%   L=10 ⇒ ≈9.6%
```

本策略止损 3×ATR（5m 上约 0.3~0.8%）远小于上述距离 ⇒ **止损先于强平触发**。
⚠️ 但杠杆放大回撤：`size_fraction=0.20` × `leverage=5` ⇒ 名义敞口 100%，单笔 −0.8% 止损
≈ 权益 −4%。**仓位与杠杆必须联动调**（见 §四）。

## 三、⚠️ 已知边界

1. **做空侧数据不支持**（研究全档为负）：保留 `enable_short` 开关是为了让回测**证伪/证实**
   它的边际贡献，而不是因为看好它。若对照显示拖累，应当关掉。
2. **成本仍是硬约束**：本策略靠"高门槛（2%）+ 长持有（8h）+ 低频"压低成本占比；
   若把 `rev_thr` 降到 0.5%，研究显示净收益立即转负。
3. **样本外未验证**：研究用的是 2024-01~2026-10 全样本（含参数选择），存在**选择偏差**；
   真实上线前应做时段切分（如 2024~2025 训练 / 2026 验证）。
4. 5m 数据只落了 6 只（`加密日更.py` 单标的 900s 取数预算，BNB/NEAR 需按年分批补）。
"""

CONFIG = {
    "name": "crypto_rev_dual_5m",
    "freq": "5min",
    "bars": "crypto:5m",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,ZECUSDT,XRPUSDT,DOGEUSDT"],
    "period": ["20240901", "20261003"],
    "funding_rate": 0.0001,
    "params": {
        # ================= 交易窗口 =================
        "trade_start": "2024-10-03",
        # ================= 做多：反转（研究最优区） =================
        "long_win": 12,               # 回看根数（1 小时）
        "long_thr": 0.020,            # 跌幅门槛（研究：0.5% 净收益转负，2% 最好）
        "long_close_pos": 0.50,       # 反转根收盘在当日区间上半部（确认）
        "vol_win": 60,
        "vol_hi": 0.0040,             # 波动率上限：过热时段不追（5m vol60 p95≈0.27%）
        "hold_bars": 6,               # 目标方向保持窗（防同向重复入场）
        # ================= 做空：独立参数（数据不支持，留开关做证伪） =================
        "enable_short": True,
        "short_win": 12,
        "short_thr": 0.020,
        "short_close_pos": 0.50,
        # ================= 出场：宽止损 + ATR 追踪（研究：紧止损吃掉大部分收益） =================
        # ⚠️ 5m 的 ATR(14) 只有 ~0.15% ⇒ `3×ATR` ≈ 0.45% 会在 1 小时内扫掉几乎所有仓位
        #    （实测 verify：11 笔平仓**全是止损**、无一到期，单笔最差 −5.46% —— 那是止损
        #    被跳空穿透后的成交价）。研究口径是 **2% 固定止损**（58% 被扫、留下 42% 持有到期），
        #    故这里取**两者更宽者**作为初始止损。
        "atr_win": 14,
        "hard_stop_pct": 0.020,       # 初始止损下限（与研究的 2% 对齐）
        "atr_stop_mult": 10.0,        # 或 10×ATR —— 取更宽者
        "trail_arm": 0.005,           # 盈利 >0.5% 启动追踪
        "trail_atr": 2.0,
        "expire_bars": 96,            # 做多到期：8 小时（研究最优持有）
        "short_hard_stop_pct": 0.020,
        "short_atr_stop_mult": 6.0,   # 做空：略紧（数据弱，控尾部）
        "short_expire_bars": 48,      # 做空：更短（4 小时）
        "exit_retry_bars": 6,
        "exit_retry_sparse": 12,
        # ================= 组合风控 =================
        "dd_peak_window": 30,
        "dd_liquidate": 0.25,
        # ================= 仓位与杠杆（联动调！） =================
        "max_positions": 2,           # 集中：最多同时 2 个方向
        "size_fraction": 0.20,        # 每仓保证金 = 可用现金 × 20%
        "leverage": 1.0,              # 杠杆：1 / 3 / 5 做对照
    },
}

REQUIRES = {"fields": ["high", "low", "close"], "warmup_bars": 0}


def signals(ctx):
    """目标方向 `{-1, 0, 1}`：均值回复（研究支持做多，做空留开关证伪）。

    - `+1`：近 `long_win` 根跌 ≥ `long_thr`，当根阳线且收盘在区间上半部，波动率未过热；
    - `-1`：近 `short_win` 根涨 ≥ `short_thr`，当根阴线且收盘在区间下半部（`enable_short=false` 时不出）；
    - `0`：其余；
    - **保持窗** `hold_bars`：最近一次非零目标在窗内延续 ⇒ 一次入场只出一个边沿。
    """
    p = CONFIG["params"]
    vw = int(p["vol_win"])
    lw, sw = int(p["long_win"]), int(p["short_win"])
    hold = max(1, int(p["hold_bars"]))
    lcp, scp = float(p["long_close_pos"]), float(p["short_close_pos"])
    short_on = "TRUE" if p.get("enable_short", True) else "FALSE"
    q = f"""
    WITH r AS (
      SELECT ts_code, time, open, high, low, close,
             ln(close / lag(close) OVER (PARTITION BY ts_code ORDER BY time)) AS lr
      FROM bars
    ), w AS (
      SELECT ts_code, time, open, high, low, close, lr,
             count(lr) OVER wv AS n_lr,
             stddev_samp(lr) OVER wv AS vol60,
             lag(close, {lw}) OVER wo AS px_long,
             lag(close, {sw}) OVER wo AS px_short,
             count(*) OVER wo AS n_all
      FROM r
      WINDOW wv AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {vw - 1} PRECEDING AND CURRENT ROW),
             wo AS (PARTITION BY ts_code ORDER BY time)
    ), s AS (
      SELECT *,
        (n_lr >= {vw} AND vol60 IS NOT NULL AND vol60 <= {float(p['vol_hi'])}) AS ok_vol,
        (n_all > {lw} AND px_long IS NOT NULL) AS ok_long,
        (n_all > {sw} AND px_short IS NOT NULL) AS ok_short,
        (close > open) AS c_yang,
        (close < open) AS c_yin,
        ((high - close) <= {lcp} * nullif(high - low, 0)) AS c_top,
        ((close - low) <= {scp} * nullif(high - low, 0)) AS c_bot,
        (time >= TIMESTAMP '{p['trade_start']}') AS c_win
      FROM w
    ), raw AS (
      SELECT *,
        CASE WHEN ok_long AND ok_vol AND c_win AND c_yang AND c_top
                  AND (px_long / close - 1) >= {float(p['long_thr'])} THEN 1
             WHEN {short_on} AND ok_short AND ok_vol AND c_win AND c_yin AND c_bot
                  AND (close / px_short - 1) >= {float(p['short_thr'])} THEN -1
             ELSE 0 END AS raw_sig
      FROM s
    ), st AS (
      SELECT *,
        coalesce(last_value(nullif(raw_sig, 0) IGNORE NULLS) OVER (
          PARTITION BY ts_code ORDER BY time
          ROWS BETWEEN {hold - 1} PRECEDING AND CURRENT ROW), 0) AS signal
      FROM raw
    )
    SELECT ts_code, time, signal::INT AS signal FROM st ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)


def _bars_of(ctx, sym):
    cache = ctx.st.setdefault("__bars__", {})
    g = cache.get(sym)
    if g is None:
        b = ctx.code_bars(sym)
        g = b.sort_values("t").reset_index(drop=True) if b is not None and len(b) else None
        cache[sym] = g
    return g


def _atr_of(ctx, sym, day, win):
    b = _bars_of(ctx, sym)
    if b is None or len(b) == 0:
        return None
    c = b["close"].astype(float)
    h = b["high"].astype(float)
    lo = b["low"].astype(float)
    pc = c.shift(1)
    tr = pd.concat([(h - lo), (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr = tr.rolling(int(win), min_periods=int(win)).mean()
    m = b["t"].astype(str).str.slice(0, 10) <= str(day)[:10]
    if not bool(m.any()):
        return None
    v = atr[m].iloc[-1]
    return None if pd.isna(v) else float(v)


def manage(ctx):
    """双向出场：**宽 ATR 追踪**（多头 3×ATR / 空头 1.5×ATR）+ 分方向到期。

    ⚠️ 刻意**不用紧固定止损**：研究显示 2% 固定止损会扫掉 58% 的仓位、把净收益从
    +59bp 压到 +8bp。改用"宽初始止损 + 盈利后追踪"来同时控尾部与保留趋势段。
    触发后密集重试 + 稀疏兜底重发（`ctx.close()` 带 `reduce_only`，空仓/同向拒单）。
    """
    p = CONFIG["params"]
    S = ctx.st.setdefault("rev", {"pos": {}})
    day = str(ctx.today)[:10]

    for sym in list(ctx.held):
        q = ctx.pos(sym)
        if q is None:
            continue
        d = str(q["direction"])
        is_long = d == "long"
        entry = float(q["entry_price"])
        mark = float(q["mark_price"])
        if entry <= 0.0:
            continue
        mult = float(p["atr_stop_mult"] if is_long else p["short_atr_stop_mult"])
        hard = float(p["hard_stop_pct"] if is_long else p["short_hard_stop_pct"])
        expire = int(p["expire_bars"] if is_long else p["short_expire_bars"])
        st = S["pos"].get(sym)
        if (st is None or str(st.get("dir")) != d
                or abs(float(st.get("entry", 0.0)) - entry) > 1e-12):
            atr = _atr_of(ctx, sym, day, p["atr_win"]) or 0.0
            # 初始止损 = **固定百分比与 ATR 距离取更宽者**（研究口径是 2% 固定止损）
            if is_long:
                stop = entry * (1.0 - hard)
                if atr > 0.0:
                    stop = min(stop, entry - mult * atr)
            else:
                stop = entry * (1.0 + hard)
                if atr > 0.0:
                    stop = max(stop, entry + mult * atr)
            st = {"entry": entry, "dir": d, "peak": entry, "stop": stop, "atr": atr,
                  "bars": 0, "last_day": day}
            S["pos"][sym] = st
        # 🔴 **必须按事件计数,不能按日**:事件轴 = 持仓时刻（5m 下每根 bar 一行）∪ 日结（纯日期）。
        #    日频版写 `if last_day != day: bars += 1` 是对的（一天一根），照抄到 5m 会把
        #    `expire_bars=96`（本意 8 小时）变成 **96 天** —— 实测该 bug 让"到期"几乎不触发、
        #    出场重试退化成每天一次。用事件键（含时刻）去重才是"根数"。
        t_key = str(ctx.today)
        if st.get("last_t") != t_key:
            st["bars"] = int(st["bars"]) + 1
            st["last_t"] = t_key
        st["last_day"] = day
        if is_long:
            if mark > st["peak"]:
                st["peak"] = mark
            pnl = mark / entry - 1.0
        else:
            if mark < st["peak"]:
                st["peak"] = mark
            pnl = 1.0 - mark / entry
        if pnl > float(p["trail_arm"]) and st["atr"] > 0.0:
            if is_long:
                st["stop"] = max(st["stop"], st["peak"] - float(p["trail_atr"]) * st["atr"])
            else:
                st["stop"] = min(st["stop"], st["peak"] + float(p["trail_atr"]) * st["atr"])
        hit = (mark <= st["stop"]) if is_long else (mark >= st["stop"])
        if hit:
            st["why"] = ("%s止损 %+.2f%%" % ("多头" if is_long else "空头", pnl * 100.0))
        elif int(st["bars"]) >= expire:
            st["why"] = "到期 %+.2f%%" % (pnl * 100.0)
        if st.get("why") is not None:
            fire = st.get("fire_bar")
            if fire is None:
                fire = int(st["bars"])
                st["fire_bar"] = fire
            ago = int(st["bars"]) - fire
            dense, sparse = int(p["exit_retry_bars"]), int(p["exit_retry_sparse"])
            if ((ago < dense) or (sparse > 0 and ago % sparse == 0)) \
                    and st.get("last_emit_t") != t_key:
                ctx.close(sym, reason=str(st["why"]))
                st["n"] = int(st.get("n", 0)) + 1
                st["last_emit_t"] = t_key

    if float(p["dd_liquidate"]) > 0.0:
        if S.get("dd_day") != day:
            rows = S.get("eqrows")
            if rows is None:
                eq = ctx.equity()
                rows = ([] if eq is None or len(eq) == 0 else
                        list(zip(eq["date"].astype(str).tolist(),
                                 eq["equity"].to_numpy(dtype=float).tolist())))
                S["eqrows"] = rows
            hist = [r for r in rows if r[0] <= day][-int(p["dd_peak_window"]):]
            dd = 0.0
            if hist:
                mx = max(r[1] for r in hist)
                cur = hist[-1][1]
                if mx > 0.0:
                    dd = (mx - cur) / mx
            S["dd_day"] = day
            S["dd_val"] = dd
        if float(S.get("dd_val") or 0.0) > float(p["dd_liquidate"]):
            ctx.close_all(reason="风控清仓(DD %.0f%%)" % (float(S["dd_val"]) * 100.0))
