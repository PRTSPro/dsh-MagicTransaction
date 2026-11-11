# -*- coding: utf-8 -*-
r"""加密 B2 **5 分钟双向版**（超跌反弹 + 超涨回落，2026-10-03）。

= A 股 B2 的核心思想（低波动宇宙 + 反转确认 + ATR 追踪止损 + 到期）在 **5m 粒度**上
的**双向**重写。与日频单边版（`crypto_b2_reversal.py`）的差异见下表。

## 一、为什么是 5m + 双向（本轮要解决的问题）

上一轮结论（`工作区\加密B2_20261003\评估_B2加密化_20261003.md`）：

1. 日频单边版**跑输 BTC**、回撤 46.6%，**失血主因 = 日级止损被跳空穿透**
   （设定 8%、实测单笔 −31%）⇒ 需要**更细的止损粒度**；
2. 加密域**不支持信号驱动做空** ⇒ 上轮只能做多，而加密"超涨回落"的机会不少于"超跌反弹"。

本文件用 **5m** 解决第 1 条（止损在 5m 上判定，穿透幅度大幅缩小），
用**目标方向协议**（上一轮完成的框架扩展）解决第 2 条。

## 二、5m 口径定标（实测，不是拍脑袋）

`工作区\加密B2_20261003\_probe5m_stats.py` 实测（BTCUSDT 5m × 2024-01~2026-10，28.98 万根）：

| 量 | 中位 | p90 |
|:--|--:|--:|
| 单根 5m \|收益\| | 0.062% | 0.212% |
| 12 根（1 小时）\|涨跌幅\| | 0.208% | 0.721% |
| 60 根收益率标准差（vol60） | 0.11%（p05 0.046% / p95 0.268%） | — |

**成本约束**（开 taker 0.05% + 平 maker 0.02% = **往返 0.07%**）⇒ 信号幅度门槛必须
**≥1%**（12 根涨跌幅的 p90 才 0.72%）才谈得上覆盖成本 —— 故 `drop_min/rise_min = ±1.0%`。

## 三、信号语义：**目标方向协议**（框架扩展，只用加密域）

```text
  +1 = 目标持多      0 = 目标空仓      -1 = 目标持空
```

框架按「每条决策朝目标走**一步**」展开，反手（+1↔−1）自动发**两条同刻决策**
（`step=0` 平旧 + `reduce_only`、`step=1` 开新）；**所有平仓类都带 `reduce_only`**
（空仓/同向一律拒单）—— 这条是必须的：信号驱动的平仓与 `manage` 的止损会**重复**，
先到者成交后，后到的那条若不带该位就会在空仓上**变成开仓**（加密 `sell` 空仓 = 开空）。

## 四、保持窗（一次入场只出一个边沿）

`hold_bars` 根内维持最近一次非零目标（`last_value(... IGNORE NULLS)`）⇒
① 持有期内不会再出同向边沿（= 防加仓，替代加密不可用的 `ctx.block_entries`）；
② 保持期结束回落到 0 ⇒ 产生**平仓边沿**（带 `reduce_only`，与 `manage` 的止损互为兜底）。

## 五、⚠️ 已知边界

1. **成本主导**：5m 短线每笔期望收益必须显著大于 0.07% 的往返成本，否则高频交易只喂手续费。
   本版靠 `vol_lo`（成本覆盖门槛）+ 严格反转确认控制频率，**回测必须看 `total_fees` 与
   成交笔数**，不能只看收益。
2. **5m 数据是补拉的**（`加密日更.py --freqs "5m"`），已完成标的见 `md_tools crypto status`；
   `crypto_symbols` 里若含未落库标的 ⇒ 装配会 fail-closed 报缺标的。
3. **规模守卫**：`--emit-state` 持仓行 > 200 万即 bad_args —— 5m × 多标的 × 2 年要注意。
4. `manage` 的 DD 风控按**日**重算（5m 事件轴 21 万次调用的性能优化），日内不更新。
"""

CONFIG = {
    "name": "crypto_b2_dual_5m",
    "freq": "5min",                      # 必须与 bars="crypto:5m" 一致（pipeline 会校验）
    "bars": "crypto:5m",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,ZECUSDT,XRPUSDT,DOGEUSDT,BNBUSDT,NEARUSDT"],
    # 集中：只做近 30 天成交额 top8（用户要求"不要太分散"）
    "period": ["20240901", "20261003"],  # 预热 1 个月（vol60 只需 60 根 = 5 小时）
    "funding_rate": 0.0001,              # 固定资金费率（per-8h 小数）
    "params": {
        # ================= 交易窗口（预热分离） =================
        "trade_start": "2024-10-03",
        # ================= 宇宙（每日横截面；8 只大币都过，门槛只防极端） =================
        "vol_win": 60,                   # 5 小时
        "vol_lo": 0.0005,                # 成本覆盖门槛：1 小时波动 ≈ 0.05% 以下不值得做
        "vol_hi": 0.0030,                # 剔除极端波动时段（p95 ≈ 0.268%）
        # ================= 入场（5m：超跌反弹 / 超涨回落） =================
        "drop_win": 12,                  # 1 小时
        "drop_min": -0.010,              # 近 12 根跌 ≥1.0% ⇒ 超跌
        "rise_min": 0.010,               # 近 12 根涨 ≥1.0% ⇒ 超涨
        "chg_min": 0.002,                # 反转根涨幅（单根 5m，p90 ≈ 0.212%）
        "close_pos": 0.35,               # 收盘在区间上部（多）/ 下部（空）
        "ma_win": 48,                    # 4 小时均线（不远离均线 = 替代 BBI 偏离）
        "ma_dev_max": 0.012,
        "hold_bars": 12,                 # 目标方向保持窗（1 小时）
        # ================= 出场（manage，5m 粒度；双向） =================
        "atr_win": 14,                   # 70 分钟
        "atr_stop_mult": 2.0,
        "hard_stop_pct": 0.008,          # 硬止损 0.8%（≈ 1 小时 p90 波动）
        "trail_arm": 0.006,              # 盈利 >0.6% 启动 ATR 追踪
        "trail_atr": 1.5,
        "expire_bars": 24,               # 到期 2 小时
        "exit_retry_bars": 6,            # 出场重试窗（5m 根）—— 两遍管线时序容错
        "exit_retry_sparse": 6,          # 之后每 6 根兜底重发
        # ================= 组合风控 =================
        "dd_peak_window": 30,            # 日
        "dd_liquidate": 0.20,
        # ================= 仓位（pipeline → 引擎机制） =================
        "max_positions": 3,              # 集中：8 只里最多同时持 3 个方向
        "size_fraction": 0.30,
        "leverage": 1.0,
    },
}

REQUIRES = {
    "fields": ["high", "low", "close"],
    "warmup_bars": 0,
}


def signals(ctx):
    """目标方向信号 `{-1, 0, 1}`（全部只向后看）。

    - 超跌反弹 ⇒ `+1`：近 `drop_win` 根跌 ≥ `drop_min`，本根**反转确认**
      （阳线 + 涨幅 ≥ `chg_min` + 收盘在当日区间上部）且不远离均线；
    - 超涨回落 ⇒ `-1`：近 `drop_win` 根涨 ≥ `rise_min`，本根反转确认
      （阴线 + 跌幅 ≥ `chg_min` + 收盘在区间下部）且不远离均线；
    - 其余 ⇒ `0`；
    - **保持窗**：最近 `hold_bars` 根内出现过的非零目标会被延续
      （`last_value(... IGNORE NULLS)`）⇒ 一次入场只出一个 `0→±1` 边沿。
    """
    p = CONFIG["params"]
    vw = int(p["vol_win"])
    dw = int(p["drop_win"])
    mw = int(p["ma_win"])
    hold = max(1, int(p["hold_bars"]))
    chg_ln = float(np.log1p(p["chg_min"]))
    q = f"""
    WITH r AS (
      SELECT ts_code, time, open, high, low, close,
             ln(close / lag(close) OVER (PARTITION BY ts_code ORDER BY time)) AS lr
      FROM bars
    ), w AS (
      SELECT ts_code, time, open, high, low, close, lr,
             count(lr)        OVER wv AS n_lr,
             stddev_samp(lr)  OVER wv AS vol60,
             avg(close)       OVER wm AS ma,
             lag(close, {dw}) OVER wo AS close_x,
             count(*)         OVER wo AS n_all
      FROM r
      WINDOW wv AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {vw - 1} PRECEDING AND CURRENT ROW),
             wm AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {mw - 1} PRECEDING AND CURRENT ROW),
             wo AS (PARTITION BY ts_code ORDER BY time)
    ), raw AS (
      SELECT *,
        (n_lr >= {vw} AND vol60 BETWEEN {float(p['vol_lo'])} AND {float(p['vol_hi'])}) AS in_univ,
        (n_all > {dw} AND close_x IS NOT NULL) AS enough,
        (close / close_x - 1) AS r_dw,
        (close > open) AS c_yang,
        (close < open) AS c_yin,
        (lr IS NOT NULL AND lr >= {chg_ln}) AS c_up,
        (lr IS NOT NULL AND lr <= -{chg_ln}) AS c_dn,
        ((high - close) <= {float(p['close_pos'])} * nullif(high - low, 0)) AS c_top,
        ((close - low) <= {float(p['close_pos'])} * nullif(high - low, 0)) AS c_bot,
        (ma IS NOT NULL AND abs(close / ma - 1) <= {float(p['ma_dev_max'])}) AS c_ma,
        (time >= TIMESTAMP '{p['trade_start']}') AS c_window
      FROM w
    ), s AS (
      SELECT *,
        CASE WHEN in_univ AND enough AND c_window AND c_ma
                  AND r_dw <= {float(p['drop_min'])} AND c_yang AND c_up AND c_top THEN 1
             WHEN in_univ AND enough AND c_window AND c_ma
                  AND r_dw >= {float(p['rise_min'])} AND c_yin AND c_dn AND c_bot THEN -1
             ELSE 0 END AS raw_sig
      FROM raw
    ), st AS (
      SELECT *,
        coalesce(last_value(nullif(raw_sig, 0) IGNORE NULLS) OVER (
          PARTITION BY ts_code ORDER BY time
          ROWS BETWEEN {hold - 1} PRECEDING AND CURRENT ROW), 0) AS signal
      FROM s
    )
    SELECT ts_code, time, signal::INT AS signal
    FROM st ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)


def _bars_of(ctx, sym):
    """单标的 bars（按标的缓存 —— 5m 下全表 168 万行，每次 filter 会拖垮 manage）。"""
    cache = ctx.st.setdefault("__bars__", {})
    g = cache.get(sym)
    if g is None:
        b = ctx.code_bars(sym)
        g = b.sort_values("t").reset_index(drop=True) if b is not None and len(b) else None
        cache[sym] = g
    return g


def _atr_of(ctx, sym, day, win):
    """该标的在 `day`（含）之前最后一根的 ATR（TR 简单均值）—— 只向后看，无前视。"""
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
    """**双向**出场与风控（逐事件：持仓时刻 ∪ 每个 UTC 日）。

    - 多头：亏在价跌 ⇒ 止损在下；空头：亏在价涨 ⇒ 止损在上（**方向必须分叉**）；
    - 止损 = `min/max(entry ∓ hard_stop_pct, entry ∓ atr_stop_mult×ATR)`；
    - 盈利 > `trail_arm` 后 ATR 追踪（多头抬损、空头压损）；
    - 持仓满 `expire_bars` 根到期；
    - 触发后**密集重试 + 稀疏兜底**重发 `ctx.close()`（带 `reduce_only` ⇒ 空仓/同向拒单）；
    - 组合 DD 按**日**重算（5m 事件轴 21 万次调用，逐事件重算会拖垮）；触发即清仓。
    """
    p = CONFIG["params"]
    S = ctx.st.setdefault("b2d", {"pos": {}})
    day = str(ctx.today)[:10]
    hs = float(p["hard_stop_pct"])

    for sym in list(ctx.held):
        q = ctx.pos(sym)
        if q is None:
            continue
        d = str(q["direction"])
        entry = float(q["entry_price"])
        mark = float(q["mark_price"])
        if entry <= 0.0:
            continue
        st = S["pos"].get(sym)
        if (st is None or str(st.get("dir")) != d
                or abs(float(st.get("entry", 0.0)) - entry) > 1e-12):
            atr = _atr_of(ctx, sym, day, p["atr_win"]) or 0.0
            if d == "long":
                stop = entry * (1.0 - hs)
                if atr > 0.0:
                    stop = min(stop, entry - float(p["atr_stop_mult"]) * atr)
            else:
                stop = entry * (1.0 + hs)
                if atr > 0.0:
                    stop = max(stop, entry + float(p["atr_stop_mult"]) * atr)
            st = {"entry": entry, "dir": d, "peak": entry, "stop": stop,
                  "atr": atr, "bars": 0, "last_day": day}
            S["pos"][sym] = st
        # 🔴 **必须按事件计数,不能按日**（2026-10-03 修）：事件轴 = 持仓时刻（5m 下每根 bar
        #    一行）∪ 日结。照抄日频版的 `if last_day != day: bars += 1` 会把 `expire_bars=24`
        #    （本意 2 小时）变成 **24 天** ⇒ "到期"几乎不触发、出场重试退化成每天一次。
        t_key = str(ctx.today)
        if st.get("last_t") != t_key:
            st["bars"] = int(st["bars"]) + 1
            st["last_t"] = t_key
        st["last_day"] = day
        if d == "long":
            if mark > st["peak"]:
                st["peak"] = mark
            pnl = mark / entry - 1.0
        else:
            if mark < st["peak"]:
                st["peak"] = mark
            pnl = 1.0 - mark / entry
        if pnl > float(p["trail_arm"]) and st["atr"] > 0.0:
            if d == "long":
                st["stop"] = max(st["stop"],
                                 st["peak"] - float(p["trail_atr"]) * st["atr"],
                                 entry * (1.0 - hs))
            else:
                st["stop"] = min(st["stop"],
                                 st["peak"] + float(p["trail_atr"]) * st["atr"],
                                 entry * (1.0 + hs))
        hit = (mark <= st["stop"]) if d == "long" else (mark >= st["stop"])
        if hit:
            st["why"] = ("%s止损 %+.2f%%"
                         % ("多头" if d == "long" else "空头", pnl * 100.0))
        elif int(st["bars"]) >= int(p["expire_bars"]):
            st["why"] = "到期 %+.2f%%" % (pnl * 100.0)
        if st.get("why") is not None:
            fire = st.get("fire_bar")
            if fire is None:
                fire = int(st["bars"])
                st["fire_bar"] = fire
            ago = int(st["bars"]) - fire
            dense = int(p["exit_retry_bars"])
            sparse = int(p["exit_retry_sparse"])
            due = (ago < dense) or (sparse > 0 and ago % sparse == 0)
            if due and st.get("last_emit_t") != t_key:
                ctx.close(sym, reason=str(st["why"]))
                st["n"] = int(st.get("n", 0)) + 1
                st["last_emit_t"] = t_key

    # ---------- 组合回撤清仓（按日缓存：5m 事件轴下逐事件重算不可接受） ----------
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
