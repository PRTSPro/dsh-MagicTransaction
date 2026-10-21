# -*- coding: utf-8 -*-
"""crypto_funding_short.py — 加密永续「高资金费做空」策略（日频 · 全池 · 无池约束）

研发日期 2026-10-15 · 作者：生产模式 Lead
**2026-10-16 开发模式接线**（缺陷单 CRYPTO-SRC-FUNDING-01）：本文件此前只有 docstring 与
一个 `return None` 的占位 `signals()`（真实信号由工作区脚本手搓 decisions 喂 raw engine），
现改为**走标准管线**：数据源 `bars="crypto:1d"` 直接给出 `funding_3d/funding_n/age_bars/qv_pct`
（装配口径见 `apps\\strategy\\sources.py`「加密源派生列」段），信号 SQL 全量化。

⚠️ 手搓 decisions 那条路**为什么废弃**：引擎的 `--size-fraction` 按**剩余现金逐笔递减**
（实测同日第 1 笔保证金 19,000 / 第 2 笔 15,388 / 第 3 笔 12,462）⇒ 手工 decisions 与引擎
状态必然分叉 ⇒ 实测 **1,134~1,944 条拒单（90%+）**，读数不可用。标准管线由引擎自己管
状态机，不存在这个分叉。
===============================================================
信号（每个 UTC 日 D 收盘后生成，D+1 开盘执行）：
  1. 候选 = 全池里满足：
     · 上市 >= MIN_AGE_DAYS 天（`age_bars`，库内 bar 计数 —— 见 NOTES 的库内口径说明）
     · 20 日均成交额 >= 当日横截面的 LIQ_PCT 分位（`qv_pct`）
     · 过去 3 日涨幅 < SKIP_PAST3（默认 0.30，避开"已经暴涨过"的）
     · **资金费窗口被数据覆盖**（`funding_3d IS NOT NULL`，装配器的覆盖率守门）
       且窗口内至少有 MIN_FUNDING_N 笔结算（挡住"数据有洞"的窗口）
  2. 候选按 F3 = `funding_3d`（过去 3 个 UTC 日资金费之和）降序取前 TOP_N（默认 5）
  3. 目标 = 做空这些标的（等名义额），其余 0（空仓）；持仓一直保留到掉出前 TOP_N
     （**不设时间止损** —— 实测时间止损会让换手翻倍、收益腰斩）
风险口径：
  · 1x 杠杆（仓位名义 = size_fraction × 权益，5 槽位 ⇒ 满仓约 95% 名义）
  · 1x 下强平需要价格相对入场上涨约 99% ⇒ 本策略里强平是尾部事件，已单独抽检
  · 无止损（止损在回测里砍掉一半收益，见 NOTES）
已知缺陷（必须读 NOTES.md 第五节）：
  · 收益高度集中：最好 5% 的日子贡献 >100% 的毛利
  · 单笔尾部可达 -90%（被扎空），杠杆 >1 会放大成爆仓
  · funding 表在 2026-09 之前的符号覆盖只有 ~180 只（全池历史广度不足）
    —— 缺的窗口现在会被装配器判成 NULL（**不再静默用部分窗口充数**），
       故 2026-09 之前的横截面**只在那 180 只里成立**（缺陷单
       CRYPTO-FUNDING-BACKFILL-01 修完才会真变宽）
  · `skip_past3` 方向**已按生产模式 2026-10-16 裁定** = `past3 = close/lag(close,3)-1 < 0.30`
    （避开"已经暴涨过、容易被轧空"的 —— 实测最差单日全是轧空）。研究脚本
    `_prep_engine_run2.py` 写的 `lag(close,3)/close-1`（= −涨幅，等价"剔除刚暴跌的"）
    **是写反了**，已在 signals() 按设计意图实现并在那里注明。
    （`Lead_实测发现.md` §"只在 past3>0" 是**另一个实验**的对照描述，与这条筛选无关。）
"""

CONFIG = {
    "name": "crypto_funding_short",
    "market": "crypto",
    "freq": "day",                       # 日线（与 bars="crypto:1d" 必须一致，pipeline 会校验）
    # 数据源（2026-10-16 修 P1-3）：CLI 原先只认 `--bars`、缺省一律 A 股 `lake`
    # ⇒ 本文件在 CONFIG 里声明数据源（cli.py 现在会读它），**不带 --bars 也能独立跑**。
    "bars": "crypto:1d",
    # 池：`crypto:ALL` = 全池（库内该周期有数据的全部标的，装配时现场解析）；
    # 「按 LIQ_PCT 分位 + MIN_AGE_DAYS 过滤」在 signals 里做，**不硬编码符号串**。
    "universe": ["crypto:ALL"],
    "period": ["20250101", "20261015"],
    # 数据源派生列（装配器按此加列；缺省关，见 sources.py「加密源派生列」）：
    #   funding_3d = 过去 3 个 UTC 日资金费之和（严格 ≤ 当前 bar 收盘时刻）
    #   funding_n  = 该窗口内的结算笔数（覆盖率可见）
    #   age_bars   = 上市以来库内 bar 数    qv_pct = 20 日均成交额的当日横截面分位
    "crypto_columns": ["funding_3d", "funding_n", "age_bars", "qv_pct"],
    "params": {
        "top_n": 5,             # 做空名次
        "max_positions": 5,     # 最大同时持仓（引擎 --max-positions；= 槽位数）
        "size_fraction": 0.19,  # 单仓名义 / 权益（5 x 0.19 = 95%）
        "min_age_days": 90,
        "liq_pct": 0.50,
        "skip_past3": 0.30,
        "min_funding_n": 6,     # 窗口内至少 6 笔结算（8h 周期 ⇒ 至少 2 天）
        "funding_days": 3,      # F3 回看天数（须与 crypto_columns 里的 funding_<N>d 一致）
    },
    # 真实资金费表：`"live"` = 用**库内** ducklake_crypto.funding（管线按引擎契约导出到
    # 本轮 inputs，见 sources.materialize_funding_crypto）—— 不再依赖手工导出的工作区文件。
    "funding": "live",
}

REQUIRES = {
    # 🔴 声明派生列 ⇒ 数据源没开 `crypto_columns` 时**加载即报错**（fail-closed），
    #    而不是等 signals 里 KeyError（那时人已经跑到一半了）
    "fields": ["funding_3d", "funding_n", "age_bars", "qv_pct"],
    "warmup_bars": 3,           # past3 要 lag(close,3)
}


def signals(ctx):
    """信号 = 目标方向：-1 目标持空 / 0 空仓（本策略只做空，不做多）。

    口径要点（与回测一致）：
      · 一律使用**当日及以前**的数据：`funding_3d` 由装配器按「结算时刻 < bar 收盘」对齐
        （禁止正向 shift），`past3`/`qv_pct`/`age_bars` 都是向后窗口；
      · 不做横截面 z 标准化 —— 实测 z 分数版更差（-23bp vs +19bp/笔），
        有效部分恰是"绝对费率极端"这个特征本身；
      · 排名用 `funding_3d DESC`（= 平均费率 DESC，同日同池里两者等价），
        平局用 ts_code 兜底 ⇒ 行序/选品**可复现**。
    """
    p = CONFIG["params"]
    fcol = f"funding_{int(p['funding_days'])}d"
    if fcol not in REQUIRES["fields"]:
        raise ValueError(f"funding_days={p['funding_days']} 与 REQUIRES.fields 不一致："
                         f"需要 {fcol}（改参数时两处一起改）")
    q = f"""
    WITH s AS (
      SELECT ts_code, time,
             {fcol} AS f3, funding_n, age_bars, qv_pct,
             -- 过去 3 日**涨幅**（收盘对收盘；前 3 根为 NULL ⇒ 不进候选）
             -- 🔴 方向（2026-10-16 生产模式裁定）：「剔除**已经暴涨过**的」——
             --    暴涨币做空容易被轧空（实测最差单日全是轧空）。研究脚本
             --    `_prep_engine_run2.py` 里写成 `lag(close,3)/close-1`（= −涨幅）
             --    是**写反了**，已按设计意图纠正。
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
             row_number() OVER (PARTITION BY time ORDER BY f3 DESC, ts_code) AS rk
      FROM cand WHERE ok = 1
    )
    -- 每根 bar 每标的**恰好一行**（跑丢前面的 Left Join ⇒ 那些 bar 没有信号边沿，
    -- 会造成"该平不平"的僵尸持仓）
    SELECT s.ts_code, s.time,
           CASE WHEN r.rk <= {int(p['top_n'])} THEN -1 ELSE 0 END AS signal
    FROM s LEFT JOIN rk r ON r.ts_code = s.ts_code AND r.time = s.time
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """无止损、无时间止损；出场仅由"掉出前 TOP_N"驱动（掉出 ⇒ 目标变 0 ⇒ 平仓）。

    实测依据（工作区\\加密知识补齐_20261015\\_sim_variants.py）：
      · 加 3 日时间止损：收益 132.5% → 26.5%（费用从 4.2 万涨到 6.0 万）
      · 加 15% 硬止损：净收益 103.8bp → 31.6bp/期
      · 加 25% 硬止损：净收益 103.8bp → 66.5bp/期
    """
    return None
