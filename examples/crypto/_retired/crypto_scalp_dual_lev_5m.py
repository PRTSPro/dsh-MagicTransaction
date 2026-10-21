# -*- coding: utf-8 -*-
r"""加密 5m **双向 + 杠杆 + 逐 bar 硬止损**剥头皮（crypto_scalp_dual_lev_5m，2026-10-07）。

用户硬需求：**10x 杠杆 / 1m~5m 频率 / 做多做空都要**。本文件是 5m 版（1m 版见
`crypto_scalp_dual_lev_1m.py`，同一套逻辑，只换 freq/period/universe）。

## 与单边版（`crypto_scalp_dip_bounce.py`）的三处关键差别
1. **双向**：多 = 单根 5m 急跌 ≥`drop_thr`；空 = 单根 5m 急涨 ≥`pump_thr`（信号值域 `{-1,0,1}`）。
2. **逐 bar 硬止损**（`stop_loss`）——**10x 下这不是可选项**：
   实测 948 笔多单里 **5.59%** 在 1 小时持有窗内会摸到 **9.6% 的 10x 强平线**（约 53 次/千笔），
   无止损 ⇒ 必然被强平吃掉保证金。止损在**单遍路径**内实现（信号 SQL 里找"窗口内首次击穿"），
   **不用 manage**（两遍管线在高换手策略上有已知的参考态失效）。
3. **仓位按保证金比例给**：`size_fraction` 是**保证金**占可用现金比例（引擎口径），
   10x 下 1.5% 保证金 = 15% 名义敞口。⚠️ **杠杆不改变每笔的 edge/cost 比**，它只放大方差 +
   引入强平；本文件默认 `size_fraction` 已按 10x 折算，**别照抄单边版的 0.10**（那会变成 100% 名义）。

## 实测（跑法见文末；成本 17bp 往返 + 真实资金费；完整矩阵 `_matrix_dual10x.csv`）
| 配置 | 总收益 | 夏普 | 回撤 | 强平 | 多腿 PnL | 空腿 PnL |
|:--|--:|--:|--:|--:|--:|--:|
| 1x / 无止损 / 仅多（单边版基线） | **+38.29%** | 1.42 | 7.00% | 0 | +76,010 | — |
| **10x / 止损4% / 双向（默认）** | **−34.27%** | −0.66 | 44.8% | **37** | +53,628 | **−17,263** |
| 10x / 止损2% / 双向 | −41.10% | −0.85 | 42.3% | 31 | +34,511 | −11,562 |
| 10x / 止损4% / **仅多** | **+5.02%** | 0.20 | 22.9% | 32 | +76,010 | 0 |
| 10x / 止损4% / 双向 / 持6根 | −38.98% | −0.87 | 39.8% | 35 | +49,131 | −16,277 |
| 1x / 止损4% / 双向（同名义 15%） | −7.11% | −0.14 | 28.8% | 0 | +30,950 | −25,393 |

⚠️ **必须知道的结论（先写在这里，免得只看收益）**
- **10x 不会让你更赚**：同等**名义敞口**下，1x 与 10x 的盈亏完全相同，10x 只是**少占保证金**
  （资本效率）+ **多一条强平死法**。想要更高收益要抬**名义敞口**（`size_fraction × leverage`），
  那是加风险，任何杠杆倍数下都一样。
- **止损拦不住强平**：实测把成交延迟归零（`fill_mode=close` 诊断）后强平仍有 20~23 次 ⇒
  强平来自**单根 bar 直接跨越 9.6% 不利幅度**（引擎按 bar 内 low/high 判、次序在撮合之前）。
- **缩小名义也救不了符号**：`sf` 1.5%→0.5%→0.2% 时**强平恒为 32 次**，收益 +5.02%→+2.56%→+1.12%
  （等比缩放）⇒ 结论方向不变。
- **空头腿在每一组都是负的**：独立空头研究（1101 组 / 767.8 万笔）**0 组**通过"两段同号为正"，
  受控镜像 `做多 +50.0bp ↔ 做空 −74.0bp` 且 `short = −long − 2×成本` 逐行精确成立。
  ⇒ **默认建议把 `enable_short` 关掉**（本文件默认 True 只是为了满足"双向"这条需求）。
"""

CONFIG = {
    "name": "crypto_scalp_dual_lev_5m",
    "freq": "5min",                      # 必须与 bars 粒度一致（crypto:5m → 5min）
    "bars": "crypto:5m",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT,ZECUSDT,SUIUSDT,"
        "1000PEPEUSDT,LTCUSDT,AVAXUSDT,ADAUSDT,LINKUSDT,BNBUSDT",
    ],
    "period": ["20240101", "20261004"],
    "funding": r"E:\A-data\工作区\加密剥头皮_20261007\funding_13.parquet",
    "params": {
        # ---- 信号（多空共用 w/hold，阈值分开）----
        "w_bars": 1,            # 回看根数（5m ⇒ 1=5 分钟）
        "drop_thr": 0.02,       # 做多门槛：近 w 根跌 ≥2%
        "pump_thr": 0.02,       # 做空门槛：近 w 根涨 ≥2%
        "confirm": "none",      # none | bar（多收阳/空收阴）| bar_ext（且收在同侧半区）
        "enable_short": True,   # 关掉 = 只做多（空头侧实测为负时用这个开关）
        "hold_bars": 12,        # 持有根数（5m ⇒ 12=1 小时）
        "stop_loss": 0.04,      # 逆势硬止损（0.04 = 入场价逆向 4%；0 = 关闭）
        "trade_start": "2024-01-01",
        # ---- 仓位与杠杆（引擎口径）----
        "size_fraction": 0.015,  # 单仓**保证金** = 可用现金 × 1.5%；10x ⇒ 名义 15%
        "max_positions": 6,
        "leverage": 10.0,        # 用户要求 10x；引擎 fail-closed 值域 [1,125]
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
