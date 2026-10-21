# -*- coding: utf-8 -*-
"""crypto_funding_neutral.py — 加密永续「资金费市场中性」策略（日频 · 长短两端）

研发 2026-10-16 · 生产模式 Lead · 老板 2026-10-16 选定方向 B（集中做资金费 alpha）
================================================================
**为什么做市场中性版**：前身 crypto_funding_short（只做空）的实测分解是
    年化 +26.6% = **beta 项 +14.0pct（做空吃熊市）** + **alpha 项 +12.6pct（资金费）**
⇒ 一半收益来自方向暴露，牛市会翻负。本版把做空腿配一个**同因子的做多腿**，把 beta 压掉，
留下的才是可评估、可上实盘的 alpha。

信号（每个 UTC 日 D 收盘后生成，D+1 开盘执行）：
  1. 候选 = 全池里满足（与 short 版同口径，保证可比）：
     · `age_bars >= MIN_AGE_DAYS`（上市 >= 90 天）
     · `qv_pct >= LIQ_PCT`（20 日均成交额的当日横截面分位）
     · `funding_3d IS NOT NULL` 且 `funding_n >= MIN_FUNDING_N`（资金费窗口真被覆盖）
     · `past3 < SKIP_PAST3`（过去 3 日涨幅 < 30%，**避开已暴涨、易被轧空的**）
  2. 按 `funding_3d` 排序：
     · **最高 TOP_N 只 ⇒ 目标持空（signal = -1）** —— 多头拥挤，收资金费
     · **最低 BOTTOM_N 只 ⇒ 目标持多（signal = +1）** —— 空头拥挤，收资金费（费率为负时多头收钱）
  3. **两端绝不重叠**（否则同一标的既做多又做空）：
     · 做多腿要求 `rk_hi > TOP_N`（不在做空腿里）
     · 且要求当日合格候选数 `n_ok >= TOP_N + BOTTOM_N`，否则**该 bar 整体空仓**（不硬凑）

风险口径：
  · 1x 杠杆；槽位 = TOP_N + BOTTOM_N（引擎 --max-positions）
  · **无止损、无时间止损**（前身实测：止损把 +25.6% 打到 +6.2%、时间止损把 +132% 打到 +26%）
  · 出场仅由「掉出 TOP_N / BOTTOM_N」驱动

⚠️ 已知未建模（必须与收益一起读）：
  · `liq_fee_source` 可能是 `default_zero`（强平费按 0 计）· `maint_tiers.symbols_used` 覆盖极少
  · 多空两腿都交易 ⇒ **成本约翻倍**（前身单腿 10bp 往返）
  · funding 历史广度仍在回补（DEF-20261016-04）⇒ **水平数字在补完前不可引用**
"""

CONFIG = {
    "name": "crypto_funding_neutral",
    "market": "crypto",
    "bars": "crypto:1d",
    "freq": "day",
    "universe": ["crypto:ALL"],
    "period": ["20250101", "20261015"],
    "crypto_columns": ["funding_3d", "funding_n", "age_bars", "qv_pct"],
    "params": {
        "top_n": 5,             # 做空腿：资金费最高的 N 只
        "bottom_n": 5,          # 做多腿：资金费最低的 N 只
        "max_positions": 10,    # 槽位 = top_n + bottom_n
        "size_fraction": 0.095, # ⚠️ 引擎语义 = **保证金/现金**（不是名义！）。
        # 杠杆 1x ⇒ 名义 ≈ 保证金 ⇒ 10 仓满仓 ≈ 95% 权益。
        # 若引擎杠杆改 5x，名义会变成 0.095×5×权益/仓 ⇒ 本注释是唯一提醒。
        "min_age_days": 90,
        "liq_pct": 0.50,
        "skip_past3": 0.30,
        "min_funding_n": 6,
        "funding_days": 3,
    },
    "funding": "live",
}

REQUIRES = {"fields": ["funding_3d", "funding_n", "age_bars", "qv_pct"], "warmup_bars": 3}


def signals(ctx):
    """目标方向 ∈ {-1 持空, 0 空仓, +1 持多}。

    ⚠️ 两端不重叠的写法是**本策略的核心正确性点**：
      做空腿 = rk_hi <= top_n；做多腿 = (rk_lo <= bottom_n) AND (rk_hi > top_n)。
      少了 `rk_hi > top_n` 这一条，候选数不足时同一标的会同时被要求做多做空。
    """
    p = CONFIG["params"]
    tn, bn = int(p["top_n"]), int(p["bottom_n"])
    fcol = f"funding_{int(p['funding_days'])}d"
    if fcol not in REQUIRES["fields"]:
        raise ValueError(f"funding_days={p['funding_days']} 与 REQUIRES.fields 不一致：需要 {fcol}")
    q = f"""
    WITH s AS (
      SELECT ts_code, time,
             {fcol} AS f3, funding_n, age_bars, qv_pct,
             close / lag(close, 3) OVER (PARTITION BY ts_code ORDER BY time) - 1.0 AS past3
      FROM bars
    ), cand AS (
      SELECT *, CASE WHEN age_bars >= {int(p['min_age_days'])}
                       AND qv_pct  >= {float(p['liq_pct'])}
                       AND f3 IS NOT NULL
                       AND funding_n >= {int(p['min_funding_n'])}
                       AND past3 IS NOT NULL AND past3 < {float(p['skip_past3'])}
                     THEN 1 ELSE 0 END AS ok
      FROM s
    ), rk AS (
      SELECT ts_code, time,
             row_number() OVER (PARTITION BY time ORDER BY f3 DESC, ts_code) AS rk_hi,
             row_number() OVER (PARTITION BY time ORDER BY f3 ASC,  ts_code) AS rk_lo,
             count(*)     OVER (PARTITION BY time)                          AS n_ok
      FROM cand WHERE ok = 1
    )
    -- 每根 bar 每标的**恰好一行**（Leap Join 丢行会造成"该平不平"的僵尸持仓）
    SELECT s.ts_code, s.time,
           CASE WHEN r.n_ok >= {tn + bn} AND r.rk_hi <= {tn} THEN -1
                WHEN r.n_ok >= {tn + bn} AND r.rk_lo <= {bn} AND r.rk_hi > {tn} THEN 1
                ELSE 0 END AS signal
    FROM s LEFT JOIN rk r ON r.ts_code = s.ts_code AND r.time = s.time
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """无止损、无时间止损；出场仅由「掉出 TOP_N / BOTTOM_N」驱动（目标变 0 ⇒ 平仓）。"""
    return None
