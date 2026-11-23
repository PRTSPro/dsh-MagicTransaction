# -*- coding: utf-8 -*-
r"""BTC 单标的 5m 短线（crypto_btc_intraday_5m，2026-10-07）—— 用户规格实现。

> 🔴 **未通过长周期验证（2026-10-07 结论，勿上实盘）**：2.75 年（2024-01~2026-10）实测 **+15.70%**，
> 但补上 BTC 2019-09 起的 7 年历史后 **−41.92%**（年化 −5.13% / 回撤 **63.84%** / 4 次强平），
> 而同期 BTC 买入持有 **+747.11%**。**敞口降到 20% 名义仍为 −5.17%** ⇒ 不是杠杆问题，
> 是**这套逻辑在长周期不成立**。补救全部无效：布林过滤（−6pp）、趋势过滤（−25pp）、
> 网格调参（邻域均值 +10.56% < 基线 +15.70%，属噪声）。
> **保留本文件作反面证据 + "参数曲面是噪声"的样本；不要部署。**

## 用户规格（2026-10-07）
只做 BTC / 1m~5m / 10x / 双向 / **单日赚 10% 就收手** / **止损按该频率的波动率来定**。

## 调研结论（本机实测，5m BTC 290,026 根 = 2024-01-01~2026-10-04）
| 事实 | 数值 | 对设计的含义 |
|:--|:--|:--|
| 滚动 60 根 σ（5m） | 中位 **11.0bp**（年化 35.7%） | 止损基准 |
| 自相关 lag1/lag2 | **−0.016 / −0.017**（1m 更强 −0.026） | 短线是**反转**不是动量 ⇒ 核心逻辑 = 均值回复 |
| **跌≥1.0% 后买** | 12 根净 **+38.6bp**（t=**+2.71**，n=174） | **核心信号** |
| 跌≥1.5% / ≥2.0% 后买 | +80.0bp（n=45）/ +109.1bp（n=23） | 越深越好但越稀有 |
| 跌≥0.8% / 0.5% / 0.3% 后买 | +11.0 / −3.4 / −8.5bp | **阈值不能低于 1%**（毛 edge 归零） |
| **涨≥1.0% 后卖（空）** | 12 根净 **−27.5bp**（≥1.5% 时 −58.1bp） | **空侧无 edge ⇒ 默认关** |
| 分年（≥1.0% 跌后买） | 2024 **+35.5** / 2025 **+41.8** / 2026 **+41.8bp** | 平年跌年同样赚 ⇒ **非牛市漂移** |
| 分年（≥1.0% 涨后卖） | −29.9 / −18.4 / −33.9bp | 三年全亏（含跌年）⇒ 空侧第 6 次证伪 |
| 日线波幅 (H−L)/O | 中位 **3.25%**（p25 2.12%） | 10x 满仓日赚 10% 需净赚 1.00% ⇒ 算术够得着 |
| **波动率止损被扫概率** | 1σ **87.4%** / 2σ 77.4% / 3σ 67.1%（40 根内） | ⚠️ **1σ 止损 = 自杀**，必须放大倍数 |

## 实现
1. **触发**：单根 5m **跌 ≥ `drop_thr`（默认 1.0%）** → 次根开盘做多；
   空侧 = 单根涨 ≥ `pump_thr` → 做空（`enable_short=False` 默认关，实测负）。
2. **止损（按波动率）**：`止损 = 入场价 × (1 − sl_sigma × σ_{vol_w})`，σ 取**触发那根为止**的滚动值（无前视），
   另有 `sl_min_bp` 下限防安静时段过窄。默认 `sl_sigma=6`（≈66bp）—— 1σ 实测被扫 87%。
3. **止盈默认关**（`tp=0`）：13 只标的实测"止盈卡在最常见涨幅上"毁收益；本策略 edge 是 1 小时内回复，
   用 `hold_bars` 时间出场。
4. **日 +10% 收手**：SQL 内顺序走账 —— 每天累计"已实现收益率 × 名义倍数（size_fraction × leverage）"，
   **≥ `daily_target` 后当天不再开新仓**（递归 CTE，无前视）。
5. **暴力 bar 过滤**：触发那根振幅 > `max_bar_range` 不做（10x 强平高发场景）。
6. **10x**：`size_fraction` = 保证金占权益比；名义额 = size_fraction × leverage × 权益。
"""
CONFIG = {
    "name": "crypto_btc_intraday_5m",
    "desc": "BTC 单标的 5m：跌≥1% 反转做多（空侧可选）/ 波动率止损 / 日+10% 收手 / 10x",
    "market": "crypto",
    "freq": "5min",
    "bars": "crypto:5m",
    "universe": ["crypto:BTCUSDT"],
    "period": ["20240101", "20261004"],
    # 资金费口径（B4a，2026-11-10）：**必须显式声明**，否则 pipeline 直接 BadArgs。
    # 这里显式写 `0.0001` = **把此前隐含的引擎缺省摆到明面上**（读数与旧 run 逐位可比）；
    # 换成 `"funding": "live"`（库内真实费率表）是**改口径**，属另一次交付，别顺手改。
    "funding_rate": 0.0001,
    "params": {
        "drop_thr": 0.010,      # 做多触发：单根 5m 跌 ≥1.0%（实测 1.0% 起才有 edge）
        "pump_thr": 0.010,      # 做空触发：单根 5m 涨 ≥1.0%（实测负 ⇒ enable_short 默认关）
        "enable_short": False,
        "vol_w": 60,            # 波动率窗口（根）；60 根 = 5 小时
        "sl_sigma": 6.0,        # 止损 = sl_sigma × σ（1σ 实测被扫 87%、3σ 仍 67%）
        "sl_min_bp": 40.0,      # 止损下限（bp）
        "tp": 0.0,              # 0 = 不设止盈
        "hold_bars": 40,        # 多头最长持有 40 根（200 分钟）
        "hold_bars_short": 2,   # 🔴 **空头单独持有期**（用户："做空需要极快反应"）：
                                # 实测涨后做空 持1根 −9.6bp / 持3根 −13.8 / 持12根 −27.5（≥1.0%）
                                # ⇒ 越短越好；但即使 1 根仍为负 ⇒ 空侧默认仍关
        "max_bar_range": 0.03,  # 触发那根振幅 >3% 不做
        "bb_w": 120,            # 布林窗口（根）；bb_k=0 关闭
        "bb_k": 0.0,            # 布林倍数：>0 ⇒ 要求"收盘 ≤ MA−kσ"（多标的版实测有效，**BTC 上有害**）
        "trend_w": 0,           # 🔴 **趋势/regime 过滤**：>1 ⇒ 只在 `收盘 > MA(trend_w)` 时抄底。
                                # 动机：7 年回测显示熊市里持续买入瀑布 ⇒ 全亏（2019-2023）。
                                # 2016 根 ≈ 7 天、5760 根 ≈ 20 天。
        "daily_target": 0.10,   # **日 +10% 收手**（占当日起始权益）
        "size_fraction": 0.10,  # 每仓保证金占权益（10x ⇒ 名义 100%）
        "max_positions": 1,
        "leverage": 10.0,
        "trade_start": "2024-01-01",
    },
}


def signals(ctx):
    p = CONFIG["params"]
    drop = float(p["drop_thr"]); pump = float(p["pump_thr"])
    vol_w = int(p["vol_w"]); sl_sig = float(p["sl_sigma"]); sl_min = float(p["sl_min_bp"]) / 1e4
    tp = float(p["tp"]); hold = int(p["hold_bars"]); hold_s = int(p.get("hold_bars_short", hold))
    mbr = float(p["max_bar_range"]); start = str(p["trade_start"])
    daily = float(p["daily_target"])
    mult = float(p["size_fraction"]) * float(p["leverage"])   # 名义/权益：收益率 -> 权益占比
    short_on = "TRUE" if p.get("enable_short", False) else "FALSE"
    tp_on = "TRUE" if tp > 0 else "FALSE"
    # 布林过滤（可选）：收盘 ≤ MA_bb − k·σ_bb —— 在多标的版上实测把单笔净收益从 +19.3 提到 +39.9bp
    bb_w = int(p.get("bb_w", 120)); bb_k = float(p.get("bb_k", 0.0))
    if bb_k > 0 and bb_w > 1:
        bb_cols = (f""",
             avg(close) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {bb_w - 1} PRECEDING AND CURRENT ROW) AS ma_bb,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {bb_w - 1} PRECEDING AND CURRENT ROW) AS sd_bb""")
        bb_cond = f"(sd_bb > 0 AND close <= ma_bb - {bb_k} * sd_bb)"
    else:
        bb_cols = ""; bb_cond = "TRUE"
    # 趋势/regime 过滤：只在长期均线上方抄底（避免熊市里持续买入瀑布）
    trend_w = int(p.get("trend_w", 0))
    if trend_w > 1:
        trend_cols = (f""",
             avg(close) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {trend_w - 1} PRECEDING AND CURRENT ROW) AS ma_trend""")
        trend_cond = "close > ma_trend"
    else:
        trend_cols = ""; trend_cond = "TRUE"
    if not (0 < drop < 0.5) or not (0 < pump < 0.5):
        raise ValueError(f"drop_thr/pump_thr 须在 (0,0.5)，得到 {drop}/{pump}")
    if vol_w < 5 or sl_sig <= 0:
        raise ValueError(f"vol_w 须 >=5 且 sl_sigma >0，得到 {vol_w}/{sl_sig}")
    if not (0 <= daily <= 1):
        raise ValueError(f"daily_target 须在 [0,1]，得到 {daily}")

    sel = f"""
    WITH RECURSIVE base0 AS (
      SELECT ts_code, time, open, high, low, close,
             close / lag(close, 1) OVER win - 1.0 AS r,
             lead(open, 1) OVER win AS entry_px,
             lead(open, 2) OVER win AS next_open,
             -- 空头单独持有期（用户要求"做空要快"）：多头 {hold} 根 / 空头 {hold_s} 根
             CASE WHEN close / lag(close, 1) OVER win - 1.0 <= -{drop}
                  THEN lead(time, {hold}) OVER win
                  ELSE lead(time, {hold_s}) OVER win END AS exit_time
      FROM bars
      WINDOW win AS (PARTITION BY ts_code ORDER BY time)
    ), base AS (
      -- 滚动波动率：窗口函数不能嵌套 ⇒ 先算 r 再算 σ（两步 CTE）
      SELECT *, stddev_samp(r) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {vol_w - 1} PRECEDING AND CURRENT ROW) AS sigma{bb_cols}{trend_cols}
      FROM base0
    ), cand AS (
      SELECT ts_code, time AS trig_time, entry_px, exit_time, sigma,
             CASE WHEN r <= -{drop} THEN 'long' ELSE 'short' END AS side
      FROM base
      WHERE (r <= -{drop} OR ({short_on} AND r >= {pump}))
        AND entry_px IS NOT NULL AND exit_time IS NOT NULL
        AND sigma IS NOT NULL AND sigma > 0
        AND time >= TIMESTAMP '{start}'
        AND ({bb_cond})
        AND ({trend_cond})
        AND ({'TRUE' if mbr <= 0 else f"(high - low) / nullif(open, 0) <= {mbr}"})
    ), scan AS (
      SELECT ck.ts_code, ck.trig_time, ck.exit_time, ck.entry_px, ck.side,
             greatest({sl_sig} * ck.sigma, {sl_min}) AS sl_frac,
             bb.time AS bar_time,
             -- 🔴 镜像必须两侧对称（2026-10-07 修，两次才对）：
             --   hit_tp_up = 多头止盈 / **空头止损**（止损分支始终有效）
             --   hit_tp_dn = 多头止损 / **空头止盈**（止盈分支受 tp_on 门控）
             --   第一次修反了：把 `NOT(tp_on)` 套在整列上 ⇒ 多头止损也被关（+15.70%→+6.71%）
             CASE WHEN ck.side = 'long' THEN ({tp_on} AND bb.high >= ck.entry_px * (1 + {tp}))
                  ELSE bb.high >= ck.entry_px * (1 + greatest({sl_sig} * ck.sigma, {sl_min})) END AS hit_tp_up,
             CASE WHEN ck.side = 'long' THEN bb.low <= ck.entry_px * (1 - greatest({sl_sig} * ck.sigma, {sl_min}))
                  ELSE ({tp_on} AND bb.low <= ck.entry_px * (1 - {tp})) END AS hit_tp_dn
      FROM cand ck
      JOIN bars bb ON bb.ts_code = ck.ts_code AND bb.time > ck.trig_time AND bb.time <= ck.exit_time
    ), agg AS (
      SELECT ts_code, trig_time, side, entry_px, exit_time, sl_frac,
             min(CASE WHEN hit_tp_up THEN bar_time END) AS t_up,
             min(CASE WHEN hit_tp_dn THEN bar_time END) AS t_dn
      FROM scan GROUP BY ts_code, trig_time, side, entry_px, exit_time, sl_frac
    ), solved AS (
      -- 🔴 同根双触一律**取亏损**（保守）：多头亏在 t_dn(止损)、空头亏在 t_up(止损)
      SELECT ts_code, trig_time, side, entry_px, exit_time,
             CASE WHEN side = 'long' THEN
                    CASE WHEN t_dn IS NOT NULL AND (t_up IS NULL OR t_dn <= t_up) THEN t_dn
                         WHEN t_up IS NOT NULL THEN t_up ELSE exit_time END
                  ELSE
                    CASE WHEN t_up IS NOT NULL AND (t_dn IS NULL OR t_up <= t_dn) THEN t_up
                         WHEN t_dn IS NOT NULL THEN t_dn ELSE exit_time END
             END AS ex_time
      FROM agg
    ), priced AS (
      SELECT s.ts_code, s.trig_time, s.side, s.ex_time,
             CASE WHEN s.side = 'long' THEN (b.next_open / s.entry_px - 1.0)
                  ELSE (1.0 - b.next_open / s.entry_px) END AS ret
      FROM solved s JOIN base b ON b.ts_code = s.ts_code AND b.time = s.ex_time
      WHERE b.next_open IS NOT NULL
    ), numbered AS (
      SELECT *, date_trunc('day', trig_time) AS d,
             row_number() OVER (PARTITION BY date_trunc('day', trig_time) ORDER BY trig_time) AS rn
      FROM priced
    ), walk AS (
      -- 顺序走账：① 不重叠 ② **日 +daily 收手**（当天累计 >= 目标后不再开新仓）
      SELECT ts_code, d, rn, trig_time, side, ex_time, ret,
             ex_time AS last_exit, ret * {mult} AS cum, TRUE AS keep
      FROM numbered WHERE rn = 1
      UNION ALL
      SELECT t.ts_code, t.d, t.rn, t.trig_time, t.side, t.ex_time, t.ret,
             CASE WHEN t.trig_time > w.last_exit AND w.cum < {daily} THEN t.ex_time ELSE w.last_exit END,
             w.cum + CASE WHEN t.trig_time > w.last_exit AND w.cum < {daily} THEN t.ret * {mult} ELSE 0 END,
             (t.trig_time > w.last_exit AND w.cum < {daily})
      FROM walk w JOIN numbered t ON t.d = w.d AND t.rn = w.rn + 1
    ), kept AS (
      SELECT ts_code, trig_time, side, ex_time FROM walk WHERE keep
    )"""
    q = sel + """
    SELECT ts_code, trig_time AS time, CASE WHEN side = 'long' THEN 1 ELSE -1 END AS signal FROM kept
    UNION ALL
    SELECT ts_code, ex_time AS time, 0 AS signal FROM kept
    UNION ALL
    SELECT ts_code, min(time) AS time, 0 AS signal FROM bars GROUP BY ts_code
    """
    return ctx.sql_signal(q)
