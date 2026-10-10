# -*- coding: utf-8 -*-
r"""ETF 多因子选品（etf_multifactor）—— 2026-10-10

与 etf_rotation（CHESHI 移植版）的**唯一区别 = 选品打分**：
  · 原来是单因子（4 周动量 top2）；
  · 本版用**横截面 rank 复合分**：价格动量(mom20/mom60) + 成交额(amt60, 越小越好)
    + 量能趋势(voltr60, 向下越好) + Amihud 非流动性(illiq21, 越不流动越好)
    + 量价相关(pvcorr60, 越低越好)。

因子来自本仓因子系统的 ETF 实测（2022-01~2026-09 与 2024-01~2026-09 两窗，223 条全测）：
  · 长窗 confirmed_alive = academic_smb / academic_illiq（= amt60 / illiq21 同源）；
  · 两窗皆 reversed_strict = qlib158_corr10/20/30/60（→ pvcorr60 取负号）；
  · 近窗 confirmed_alive = academic_cma（= voltr60 同源，量能趋势）；
  · 🔴 两窗 confirmed_alive 交集为空 ⇒ 无一因子跨窗稳定，故本策略做**多因子分散**而非押单因子；
    权重全部走 params，可用 --params/--params-file 现场调（组合回测 9 秒/次）。

其余口径与 etf_rotation **完全一致**（同一骨架，便于单因子 vs 多因子直接对比）：
  · 周频调仓（当周最后交易日，次日开盘成交），top_n 集中持仓，MA20 过滤，成交额下限；
  · 沪深300 MA30 市场闸门（关 => 清仓且不开新仓；闸门实测贡献 +26.6pct）；
  · manage = MA5 日止损（被拒单后 3 根内重试）；
  · 池 = pool:etf_industry（真时点月度重选，不硬编码）+ universe_mode="daily"。

实测结论（2022-09-16~2026-09-17，引擎口径，逐因子加入法；正本见
工作区/ETF轮动迁移_20261010/多因子ETF策略_20261010.md）：

| 配置 | 全窗 | 夏普 | MDD | 前半 22-09~24-09 | 后半 24-09~26-09 |
|:--|--:|--:|--:|--:|--:|
| C 纯动量（= etf_rotation，对照） | +11.86% | 0.22 | 33% | −13.49% | +29.39% |
| **A1 动量 + 小成交额（= 默认 defensive）** | **+9.34%** | 0.22 | **28%** | **−6.27%** | +16.61% |
| A2 = A1 + 量能趋势 | −14.92% | −0.29 | 32% | — | — |
| A3 = A2 + 非流动性 | −0.76% | 0.03 | 32% | — | — |
| A4 = A3 + 量价相关（六因子全开） | +0.02% | 0.05 | 33% | — | — |
| M3 动量 + 量价相关 | −23.11% | −0.34 | 37% | — | — |
| M5 动量 + 12 周动量 | +3.19% | 0.11 | 33% | — | — |
| M6 动量 + 成交额 + 非流动性 + 量价相关 | +4.65% | 0.13 | **28%** | — | — |

🔴 核心结论：这 6 个横截面 rank IC 为正（0.03~0.05）的因子，加进 top2 集中轮动后**全部降低收益**；
其中量能趋势（近窗 confirmed_alive）破坏最大（−26pct）。⇒ **因子过门 ≠ 策略可用**：
IC 是"全截面平均"，而 top2 只取极端两只 ⇒ 弱 IC 被集中度与换手成本吃掉；且这些因子都是流动性/规模类，
而池本身已按流动性筛过（≥5000 万），"选最冷门"反而放大噪声与摩擦。
唯一可兑现的是**风险侧**：小成交额倾斜把 MDD 从 33% 降到 28%、熊半段从 −13.49% 改善到 −6.27%，
代价是牛半段少赚（+29.39% → +16.61%）—— 防守型取舍，不是免费午餐。
"""

CONFIG = {
    "name": "etf_multifactor",
    "freq": "day",
    "universe": ["pool:etf_industry"],
    "universe_mode": "daily",
    "fin_sql": "etf_mf.sql",
    "period": ["20220101", "20261009"],
    "bars_start": "20210101",          # 比下单窗口早 1 年：120 根预热（voltr60 要 120）+ MA30
    "params": {
        # ── 复合分权重（横截面 rank z，值域 [-1,1]；0 = 关掉该因子）──
        # ⚠️ 默认 = defensive 预设（全窗实测最优的风险收益权衡）；其余 4 个因子在组合层被证伪，
        #    见文件头「实测结论」。纯动量基线：只留 w_mom20=1；全套六因子：六个都置 1。
        "w_mom20": 1.0,               # 4 周动量（原策略 edge）
        "w_mom60": 0.0,               # 12 周动量（实测稀释 +11.86% -> +3.19%，默认关）
        "w_amt60": 1.0,               # 成交额越小越好（academic_smb 同源）→ 防守型倾斜
        "w_voltr60": 0.0,             # 量能趋势（academic_cma；组合层破坏最大 -26pct，默认关）
        "w_illiq21": 0.0,             # 非流动性（academic_illiq；组合层无增益，默认关）
        "w_pvcorr60": 0.0,            # 量价相关（qlib158_corr60 反向；单加 -23pct，默认关）
        # ── 组合与风控（与 etf_rotation 同语义）──
        "top_n": 2,
        "use_ma_filter": True,
        "ma_period": 20,
        "stop_type": "ma5",
        "min_amount": 1.0e7,
        "min_candidates": 5,          # 当日候选不足则空仓（防止 rank 分在 2~3 只上失真）
        "enable_market_gate": True,
        "gate_ma_period": 30,
        "index_code": "000300.SH",
        "max_positions": 2,
        "pct_per_position": 0.5,
        "stop_retry_bars": 3,
        "require_member": True,
    },
}

REQUIRES = {
    "fields": ["close", "ma5", "ma20", "mom20", "mom60", "amt60", "voltr60",
               "illiq21", "pvcorr60", "amount", "gate_ok"],
    "warmup_bars": 130,
}


def signals(ctx):
    r"""周频状态信号：1 = 本周目标集 且 闸门自调仓日起一路为真。

    打分只用**调仓日及以前**的滚动窗口量（lag/rolling 全在 fin_sql 里算）⇒ 无前视；
    横截面 rank 也只用当日候选集 ⇒ 无跨期信息。
    """
    p = CONFIG["params"]
    top_n = int(p["top_n"])
    min_cand = int(p.get("min_candidates", 1))
    amt = float(p["min_amount"])
    member_filter = "b.in_universe" if p.get("require_member", True) else "TRUE"
    ma_filter = "AND s.close > s.ma20" if p.get("use_ma_filter", True) else ""
    gate_cond = "AND coalesce(g.gate_ok, FALSE)" if p.get("enable_market_gate", True) else ""
    # 🔴 只要求"有权重"的因子非空：权重 0 = 该因子关闭，不该把候选排除掉
    # （初版写死要求全部 6 列 ⇒ 纯动量对照被额外条件污染，实测 +3.19% vs etf_rotation +11.86%）
    _pairs = [("w_mom20", "mom20"), ("w_mom60", "mom60"), ("w_amt60", "amt60"),
              ("w_voltr60", "voltr60"), ("w_illiq21", "illiq21"), ("w_pvcorr60", "pvcorr60")]
    need_filter = "".join(f"AND s.{c} IS NOT NULL " for k, c in _pairs if float(p[k]) != 0.0)
    score = " + ".join([
        f"{float(p['w_mom20']):.4f} * z_mom20",
        f"{float(p['w_mom60']):.4f} * z_mom60",
        f"{float(p['w_amt60']):.4f} * z_amt60",
        f"{float(p['w_voltr60']):.4f} * z_voltr60",
        f"{float(p['w_illiq21']):.4f} * z_illiq21",
        f"{float(p['w_pvcorr60']):.4f} * z_pvcorr60",
    ])

    q = f"""
    WITH src AS (
      SELECT b.ts_code, b.time, b.close, b.amount, b.in_universe,
             i.ma20, i.mom20, i.mom60, i.amt60, i.voltr60, i.illiq21, i.pvcorr60, i.gate_ok
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
      WHERE {member_filter}
    ),
    days AS (SELECT DISTINCT time FROM src),
    gates AS (SELECT DISTINCT time, gate_ok FROM src),
    reb AS (SELECT date_trunc('week', time) AS wk, max(time) AS rd FROM days GROUP BY 1),
    reb2 AS (SELECT rd, lead(rd) OVER (ORDER BY rd) AS next_rd FROM reb),
    cand AS (
      SELECT r.rd, s.ts_code, s.mom20, s.mom60, s.amt60, s.voltr60, s.illiq21, s.pvcorr60
      FROM reb2 r
      JOIN src s ON s.time = r.rd
      LEFT JOIN gates g ON g.time = r.rd
      WHERE s.ma20 IS NOT NULL {need_filter} {ma_filter}
        AND (s.amount IS NULL OR s.amount >= {amt})
        {gate_cond}
    ),
    zz AS (SELECT c.*, count(*) OVER (PARTITION BY rd) AS n FROM cand c),
    z AS (
      SELECT rd, ts_code, n,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom20) - 1) / greatest(n - 1, 1) - 1 AS z_mom20,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom60) - 1) / greatest(n - 1, 1) - 1 AS z_mom60,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY -amt60) - 1) / greatest(n - 1, 1) - 1 AS z_amt60,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY voltr60) - 1) / greatest(n - 1, 1) - 1 AS z_voltr60,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY illiq21) - 1) / greatest(n - 1, 1) - 1 AS z_illiq21,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY -pvcorr60) - 1) / greatest(n - 1, 1) - 1 AS z_pvcorr60
      FROM zz
    ),
    scored AS (SELECT rd, ts_code, n, ({score}) AS score FROM z),
    sel AS (
      SELECT rd, ts_code, n,
             row_number() OVER (PARTITION BY rd ORDER BY score DESC, ts_code) AS rk
      FROM scored WHERE n >= {min_cand}
    ),
    tgt AS (SELECT rd, ts_code FROM sel WHERE rk <= {top_n}),
    eff AS (
      SELECT d.time, t.ts_code,
             bool_and(coalesce(g.gate_ok, FALSE))
               OVER (PARTITION BY t.ts_code, t.rd ORDER BY d.time) AS gate_all
      FROM tgt t
      JOIN reb2 r ON r.rd = t.rd
      JOIN days d ON d.time > t.rd AND (r.next_rd IS NULL OR d.time <= r.next_rd)
      LEFT JOIN src g ON g.ts_code = t.ts_code AND g.time = d.time
    )
    SELECT s.ts_code, s.time,
           (e.ts_code IS NOT NULL AND e.gate_all)::INT AS signal
    FROM src s
    LEFT JOIN eff e ON e.ts_code = s.ts_code AND e.time = s.time
    ORDER BY s.ts_code, s.time
    """
    return ctx.sql_signal(q)


def manage(ctx):
    r"""MA5 日止损（与 etf_rotation 同实现）：逐锚点前瞻，首次收盘 < MA5 即卖；
    被拒单则 3 根内重试。轮动卖出由状态信号 1->0 承担。
    """
    p = CONFIG["params"]
    retry = int(p.get("stop_retry_bars", 3))
    if ctx.st.get("__etf_mf_planned__"):
        return
    ctx.st["__etf_mf_planned__"] = True
    for a in ctx.anchors().itertuples(index=False):
        bars = ctx.code_bars(a.ts_code)
        if bars is None or len(bars) == 0:
            continue
        b = bars.sort_values("t").reset_index(drop=True)
        i0 = b.index[b["t"] >= a.date]
        if len(i0) == 0:
            continue
        b = b.loc[i0[0]:].reset_index(drop=True)
        hit = None
        for i, r in enumerate(b.itertuples()):
            ma5 = ctx.field(a.ts_code, "ma5", at=str(r.t))
            if ma5 is None:
                continue
            if float(r.close) < float(ma5):
                hit = i
                break
        if hit is None:
            continue
        for j in range(hit, min(hit + retry + 1, len(b))):
            ctx.sell(a.ts_code, at=str(b.loc[j, "t"]),
                     reason="MA5止损" + ("（重试）" if j > hit else ""))
