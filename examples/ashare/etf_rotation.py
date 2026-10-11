# -*- coding: utf-8 -*-
r"""ETF 行业轮动（etf_rotation）—— CHESHI etf_rotation_final.py 的本仓移植版（2026-10-10）

来源：D:\CHESHI\strategies\etf_rotation_final.py（V9 on_bar 格式，21 只硬编码行业 ETF）。
本版本相对原版的**唯一结构性改动 = 池不硬编码**：universe 用本仓真时点规则池
  pool:etf_industry = 股票型 + 近 120 日滚动中位额 >=1000 万 + 上市 >=2 年
                     -> 名称关键词归类 -> 同指数去重 -> 每类流动性前 2（月末快照、次月生效、28 类 / 60 只）
  配 universe_mode="daily"：逐日成分（池是区间制，默认解析是"区间并集"= 前视）。

原版口径（逐条对应，见下方 signals/manage 注释）：
  · 4 周动量 = 20 个交易日涨幅（引擎口径 lookback_weeks x 5）
  · MA20 过滤：只买 close > ma20 的
  · 每周五收盘调仓（当周最后一个交易日，ISO 周去重），次日开盘成交
  · top_n=2 集中持仓。
🔴 2026-10-10 更正（F1）：本文件定义了 manage ⇒ 按 apps/strategy/managed.py L593 契约，
   **信号下跌沿不自动卖**（出场由 manage 接管）⇒ 「不在目标里的持仓卖出」**并未发生**；
   实际语义 = 每周把空闲仓位买成 top2 + 持仓只在跌破 MA5 时卖出。
   真周轮动对照实测 −3.57%（vs 本语义 +11.86%）⇒ 轮动本身毁价值。
   本文件保留为 **CHESHI 移植保真基准/对照组**；生产用 etf_multifactor.py。
   证据：工作区/ETF轮动迁移_20261010/消融实验_20261010.md
  · MA5 止损：持仓期每日监控，收盘跌破 MA5 卖出
  · 市场闸门：沪深300 收盘跌破 MA30 -> 强制清仓且当日不开新仓（**每日检查**）

⚠️ 原版收益数字（技能头版 +158.19% / Sharpe 0.64）**已被原策略文件自己勘误作废**
   （未复权价 + 当日收盘成交 + 零费用）；现行引擎口径（次日开盘 + 滑点千 1 + 佣金万 2.5、
   adj_nav 复权、2022-09-16~2026-09-17）= **带 MA30 闸门 +9.41%（年化 +2.36% / MDD -23.4% /
   Sharpe 0.23）**，无闸门 -36.63%。本文件的对拍基准即前者。

🔴 2026-10-11 修正（同批）：成分过滤**只能作用在候选**，原先写在 `src` 上（掉出池的行整体消失
  ⇒ 滚动窗被拉长 + 卖出边沿 1→0 不再产生）。本策略有 manage 兜出场、症状被掩盖，
  **官方窗口（2022-09-16~2026-09-17）实测逐位无变化**（+11.35%/0.23/MDD 33.09%/189 笔/拒 5）；
  判据与回归见 `apps\strategy\tests\test_etf_source.py` E5 与 `报告\回测\b2_lowvol\NOTES.md` §六.3。

口径差异（已知、如实记录）：
  · **池**：原版 21 只硬编码（含 513090 香港证券 / 159792 港股通互联网 —— 港股类）；
    本版用 etf_industry（按设计排除海外，故不含这两只）+ 每月动态重选成分。
  · **成交量/成交额**：ETF 事实层 amount = close x vol（腾讯日线无成交额，与已迁数据
    同口径估算，中位偏差 0.3%）；流动性闸只作粗过滤。
  · **仓位**：原版"首只 1/top_n÷0.95、末只 1÷0.95 买满"是它自己引擎的预算语义；
    本仓引擎由 --size-fraction 控制，故用 pct_per_position=0.5 + max_positions=2（同样满仓意图，
    能否买满取决于引擎预算语义 —— 回测产物 funnel 里有拒单/成交明细）。
  · **闸门关时的再入场**：原版"闸门关当日清仓、此后每周五才可能再买"；本版用
    「当周自调仓日起闸门**一路为真**」的状态信号表达（bool_and），语义一致。
"""

CONFIG = {
    "name": "etf_rotation",
    "freq": "day",
    "universe": ["pool:etf_industry"],
    "universe_mode": "daily",
    "fin_sql": "etf_ind.sql",
    "period": ["20220101", "20261009"],
    "bars_start": "20210901",          # 比下单窗口早约 1 年：≥30 根预热 + 20 日动量 + MA30
    "params": {
        "lookback_weeks": 4,           # 动量回看（x5 = 交易日）
        "top_n": 2,
        "use_ma_filter": True,
        "ma_period": 20,
        "stop_type": "ma5",
        "min_amount": 1.0e7,           # 原版 50000（其为千元口径）；本仓 amount=元，取 1000 万
        "enable_market_gate": True,
        "gate_ma_period": 30,
        "index_code": "000300.SH",
        "max_positions": 2,            # -> 引擎 --max-positions
        "pct_per_position": 0.5,       # -> 引擎 --size-fraction
        "stop_retry_bars": 3,          # MA5 止损被拒单后的重试窗（对齐"不卖明天再试"）
        "require_member": True,        # True = 只买当日成分（PIT）
    },
}

REQUIRES = {
    "fields": ["close", "ma5", "ma20", "mom20", "amount", "gate_ok"],
    "warmup_bars": 30,
}


def signals(ctx):
    r"""周频轮动 = **状态信号**：signal=1 表示"当前处于本周目标集且闸门自调仓日起一路为真"。

    为什么用状态而非边沿：本仓 A 股单遍路径把 0->1 当买入、1->0 当卖出 ——
    周频轮动天然就是"目标集随时间变化"，状态化后卖出无需 manage 参与（manage 只管 MA5 止损）。
    所有判定只用**当日及以前**的数据（动量/MA/闸门都是滚动窗口），无前视。
    """
    p = CONFIG["params"]
    lb = int(p["lookback_weeks"]) * 5
    top_n = int(p["top_n"])
    amt = float(p["min_amount"])
    gate_ma = int(p["gate_ma_period"])
    idx_code = p["index_code"]
    # 🔴 2026-10-11 修正（与 etf_asset_trend 同批的实测教训）：**成分过滤只能作用在候选，
    #   不能过滤信号序列本身** —— 若 src 就按 in_universe 过滤，标的掉出池后行整体消失 ⇒
    #   runner 的 lag 边沿看不到 1→0 ⇒ 卖出决策永不产生（僵尸持仓占满 max_positions；
    #   实测同型缺陷在 etf_asset_trend 上造成 +36% 的假结果）。本策略有 manage 兜出场、
    #   症状被掩盖，但**滚动窗口与试跑锚点同样失真** ⇒ 统一改为候选级过滤。
    member_filter = "s.in_universe" if p.get("require_member", True) else "TRUE"
    ma_filter = f"AND s.close > s.ma20 AND s.ma20 IS NOT NULL" if p.get("use_ma_filter", True) else ""
    gate_cond = ("AND coalesce(g.gate_ok, FALSE)" if p.get("enable_market_gate", True) else "")

    q = f"""
    WITH src AS (
      SELECT b.ts_code, b.time, b.close, b.amount, b.in_universe,
             i.ma20, i.mom20, i.gate_ok
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
    ),
    gates AS (SELECT DISTINCT time, gate_ok FROM src),
    days AS (SELECT DISTINCT time FROM src),
    reb AS (
      SELECT date_trunc('week', time) AS wk, max(time) AS rd
      FROM days GROUP BY 1
    ),
    reb2 AS (SELECT rd, lead(rd) OVER (ORDER BY rd) AS next_rd FROM reb),
    sel AS (
      SELECT r.rd, s.ts_code,
             row_number() OVER (PARTITION BY r.rd ORDER BY s.mom20 DESC, s.ts_code) AS rk,
             count(*)     OVER (PARTITION BY r.rd) AS n_cand
      FROM reb2 r
      JOIN src s ON s.time = r.rd
      LEFT JOIN gates g ON g.time = r.rd
      WHERE s.mom20 IS NOT NULL AND s.mom20 > -1.0
        AND {member_filter}
        {ma_filter}
        AND (s.amount IS NULL OR s.amount >= {amt})
        {gate_cond}
    ),
    tgt AS (
      SELECT rd, ts_code FROM sel WHERE rk <= {top_n} AND n_cand >= {top_n}
    ),
    eff AS (
      SELECT d.time, t.ts_code,
             bool_and(coalesce(g.gate_ok, FALSE))
               OVER (PARTITION BY t.ts_code, t.rd ORDER BY d.time) AS gate_all
      FROM tgt t
      JOIN reb2 r ON r.rd = t.rd
      JOIN days d ON d.time > t.rd AND (r.next_rd IS NULL OR d.time <= r.next_rd)
      LEFT JOIN gates g ON g.time = d.time
    )
    SELECT s.ts_code, s.time,
           (e.ts_code IS NOT NULL AND e.gate_all)::INT AS signal
    FROM src s
    LEFT JOIN eff e ON e.ts_code = s.ts_code AND e.time = s.time
    ORDER BY s.ts_code, s.time
    """
    return ctx.sql_signal(q)


def manage(ctx):
    r"""MA5 日止损（原版每日持仓段）：每个锚点（一次买入 = 一个独立持有期）前瞻推演，
    首次出现"收盘 < MA5"即在该日发卖单；被拒单（跌停/停牌）则随后 stop_retry_bars 根内逐日重试
    （对齐原版"不卖，明天再试"）。

    轮动卖出由状态信号（1->0）承担，不在这里做 —— 原版每周五的"卖出不在目标中的持仓"
    与"信号由 1 变 0"在时间与价格口径上完全一致。
    """
    p = CONFIG["params"]
    retry = int(p.get("stop_retry_bars", 3))
    # 🔴 manage 是**逐事件**调用的：规划必须只做一次（锚点日期/价格跨轮次恒等，契约 §3）。
    # 初版漏了这个缓存 ⇒ 每个事件重算全部锚点（1 年窗口 1277 事件 x ~25 锚点 x ~250 bar
    # 的 ctx.field 调用 = 千万次），4 年窗口实测烧 34 分钟 CPU 未收敛。
    if ctx.st.get("__etf_rot_planned__"):
        return
    ctx.st["__etf_rot_planned__"] = True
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
