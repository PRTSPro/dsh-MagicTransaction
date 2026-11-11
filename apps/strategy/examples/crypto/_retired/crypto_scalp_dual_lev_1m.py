# -*- coding: utf-8 -*-
r"""加密 **1m** 双向 + 杠杆 + 逐 bar 硬止损剥头皮（crypto_scalp_dual_lev_1m，2026-10-07）。

⚠️ **本文件由 `工作区\加密剥头皮_20261007\_gen_1m.py` 从 `crypto_scalp_dual_lev_5m.py` 生成**，
逻辑完全一致（同一段信号/止损 SQL）—— 要改逻辑请改 5m 版再重新生成，**别只改这一份**。

与 5m 版的差别只有 CONFIG：粒度 `1min`、标的 21 只（库里 1m 只有这 21 只）、
区间 `20260704~20261007`（1m 数据只有 3 个月，⚠️ **样本短，结论强度远低于 5m 版**）、
默认参数按 1m 粒度折算（3 分钟急跌 → 持有 15 分钟）。

## 为什么 1m 对 10x 特别重要
10x 的强平距离只有 ~9.6%，而**强平是 bar 内判定**（用 low/high 判，不等下一根开盘）——
5m 版实测：即使挂 4% 止损，2.75 年仍有 **37 次强平**（一根 5m 直接跳穿止损到强平线）。
1m 粒度把"跳穿"窗口从 5 分钟压到 1 分钟，**强平次数应显著下降** —— 这是本版存在的核心理由。
"""

CONFIG = {
    "name": "crypto_scalp_dual_lev_1m",
    "freq": "1min",                      # 必须与 bars 粒度一致（crypto:1m → 1min）
    "bars": "crypto:1m",
    "universe": [
        "crypto:1000PEPEUSDT,AAVEUSDT,ADAUSDT,AVAXUSDT,BNBUSDT,BTCUSDT,DOGEUSDT,ENAUSDT,"
        "ETHUSDT,LINKUSDT,LTCUSDT,MOVRUSDT,NEARUSDT,QNTUSDT,SOLUSDT,SUIUSDT,TAOUSDT,"
        "UNIUSDT,WLDUSDT,XRPUSDT,ZECUSDT",
    ],
    "period": ["20260704", "20261007"],
    "funding": r"E:\A-data\工作区\加密剥头皮_20261007\funding_1m.parquet",
    "params": {
        # ---- 信号（多空共用 w/hold，阈值分开；按 1m 粒度折算）----
        "w_bars": 3,            # 1m ⇒ 3 分钟回看
        "drop_thr": 0.02,       # 做多门槛：近 w 根跌 ≥2%
        "pump_thr": 0.02,       # 做空门槛：近 w 根涨 ≥2%
        "confirm": "none",      # none | bar | bar_ext
        "enable_short": True,
        "hold_bars": 15,        # 1m ⇒ 15 分钟持有
        "stop_loss": 0.03,      # 逆势硬止损 3%（10x 强平线 ~9.6% 之下留缓冲）
        "trade_start": "2026-07-04",
        # ---- 仓位与杠杆（引擎口径）----
        "size_fraction": 0.015,  # 单仓保证金 = 可用现金 × 1.5%；10x ⇒ 名义 15%
        "max_positions": 6,
        "leverage": 10.0,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    r"""双向信号 + 逐 bar 硬止损 → **稀疏边沿行**（每笔两条：触发 bar=±1、出场 bar=0），**全 SQL**。

    🔴 为什么全 SQL：策略函数在受限命名空间执行（白名单 builtins，无 `__import__`），
    碰 pandas 对象（如 `pd.Timestamp(...).strftime()`）会触发懒加载 ⇒ `KeyError: '__import__'`。

    止损口径（**保守**）：入场 = 触发 bar 的**次根开盘**；止损 = 持有窗内**首次**出现
    `low ≤ 入场×(1−stop)`（多）/ `high ≥ 入场×(1+stop)`（空）的那根 bar，**出场成交价取其
    再下一根的开盘**（不假设能在止损价成交 —— 跳空时会滑出去，这是实盘的样子）。
    止损与到期取**较早者**；止损触发那根若正是到期根，则等价于到期出场。

    防前视：`r` 只用 `lag(close, w)`；`lead(open,1)` 取的是**入场价**（引擎按 next_open 成交，
    与本函数无关）；`lead(time, hold)` 只取未来**时刻**；止损扫描用 `b.time > s.time` 的
    **窗口内 bar 的 low/high** —— 这些是"决策当时还看不到"的价格，但本函数只用它们**决定
    在哪一根发出平仓决策**，成交价一律由引擎按那根的下一根开盘撮合 ⇒ 无前视。
    """
    p = CONFIG["params"]
    w = int(p["w_bars"])
    hold = int(p["hold_bars"])
    drop_thr = float(p["drop_thr"])
    pump_thr = float(p["pump_thr"])
    stop = float(p["stop_loss"])
    conf = str(p["confirm"]).lower()
    start = str(p["trade_start"])
    short_on = "TRUE" if p.get("enable_short", True) else "FALSE"
    if w < 1 or hold < 1:
        raise ValueError(f"w_bars/hold_bars 须 ≥1，得到 {w}/{hold}")
    if drop_thr <= 0 or pump_thr <= 0:
        raise ValueError("drop_thr/pump_thr 须 >0")
    if stop < 0:
        raise ValueError(f"stop_loss 须 ≥0（0=关闭），得到 {stop}")
    if stop >= 0.09:
        raise ValueError(f"stop_loss={stop} 太接近 10x 强平线（~9.6%），请 ≤0.08")
    conf_long, conf_short = {
        "none": ("TRUE", "TRUE"),
        "bar": ("(close > open)", "(close < open)"),
        "bar_ext": ("(close > open AND (close - low) >= 0.5 * nullif(high - low, 0))",
                    "(close < open AND (close - low) <= 0.5 * nullif(high - low, 0))"),
    }.get(conf, (None, None))
    if conf_long is None:
        raise ValueError(f"confirm 只认 none/bar/bar_ext，得到 {conf!r}")

    # 触发 + 打包（多空**共用**"每标的至多一个持仓"的打包窗：前 hold 根内任何触发都跳过）
    # ⚠️ 别名一律用独特名字：框架会把本 SQL 包成 `FROM ({sql}) s`，内层再用 `s`/`w` 会撞名
    #    （2026-10-07 实测：`Binder Error: Values list "s" does not have a column named "time"`）。
    sel = f"""
    WITH base AS (
      SELECT ts_code, time, open, high, low, close,
             close / lag(close, {w}) OVER win - 1.0 AS r,
             lead(open, 1) OVER win AS entry_px,
             lead(time, {hold}) OVER win AS exit_time
      FROM bars
      WINDOW win AS (PARTITION BY ts_code ORDER BY time)
    ), trig AS (
      SELECT *,
             (r <= -{drop_thr} AND {conf_long}) AS raw_long,
             ({short_on} AND r >= {pump_thr} AND {conf_short}) AS raw_short
      FROM base
    ), packed AS (
      SELECT *, (raw_long OR raw_short) AS raw,
             coalesce(sum((raw_long OR raw_short)::INT) OVER (
                 PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {hold} PRECEDING AND 1 PRECEDING), 0) AS prev_raw
      FROM trig
    ), picked AS (
      SELECT ts_code, time AS trig_time, entry_px, exit_time,
             CASE WHEN raw_long THEN 'long' ELSE 'short' END AS side
      FROM packed
      WHERE raw AND prev_raw = 0 AND exit_time IS NOT NULL
        AND entry_px IS NOT NULL AND time >= TIMESTAMP '{start}'
    )"""

    if stop > 0:
        # 止损扫描：触发 × 持有窗内 bar（每触发 ≤ hold 根），取**首次**击穿时刻
        sel += f"""
    , scan AS (
      SELECT tk.ts_code, tk.trig_time, tk.exit_time, tk.entry_px, tk.side, bb.time AS bar_time,
             CASE WHEN tk.side = 'long' THEN bb.low <= tk.entry_px * (1 - {stop})
                  ELSE bb.high >= tk.entry_px * (1 + {stop}) END AS brk
      FROM picked tk
      JOIN bars bb ON bb.ts_code = tk.ts_code AND bb.time > tk.trig_time
                  AND bb.time <= tk.exit_time
    ), final_rows AS (
      SELECT ts_code, trig_time, side, exit_time,
             coalesce(min(CASE WHEN brk THEN bar_time END), exit_time) AS ex_time
      FROM scan GROUP BY ts_code, trig_time, side, exit_time
    )"""
    else:
        sel += """
    , final_rows AS (SELECT ts_code, trig_time, side, exit_time AS ex_time FROM picked)"""

    q = sel + """
    -- 稀疏边沿：开仓行（±1）与平仓行（0）各一条；每标的补一条起始 0 行防首行 prev=NULL
    SELECT ts_code, trig_time AS time,
           CASE WHEN side = 'long' THEN 1 ELSE -1 END AS signal FROM final_rows
    UNION ALL
    SELECT ts_code, ex_time AS time, 0 AS signal FROM final_rows
    UNION ALL
    SELECT ts_code, min(time) AS time, 0 AS signal FROM bars GROUP BY ts_code
    """
    return ctx.sql_signal(q)
