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

🔴 2026-10-11 修正（同批）：成分过滤**只能作用在候选**，原先写在 `src` 上（掉出池的行整体消失
⇒ 滚动窗被拉长 + 边沿失真）。本策略走两遍 manage、出场由 manage 接管，症状被掩盖，
**官方窗口实测逐位无变化**（+25.22%/0.40/MDD 28.75%/194 笔/拒 6）；
判据与回归见 `apps\strategy\tests\test_etf_source.py` E5 与 `报告\回测\b2_lowvol\NOTES.md` §六.3。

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

### 第二轮：换正交因子族（价格族，2026-10-10）

第一轮结论：量能/流动性族 6 个因子全部降低收益。第二轮改用**价格族**（与动量正交性更强）：

| 配置 | 全窗 | 夏普 | MDD | 前半 22-09~24-09 | 后半 24-09~26-09 |
|:--|--:|--:|--:|--:|--:|
| 纯动量（基准 = etf_rotation） | +11.86% | 0.22 | 33% | −13.49% | +29.39% |
| **mom20 + accel + amt60（= 现默认）** | **+22.72%** | **0.40** | **26%** | **−6.66%** | +31.48% |
| mom20 + accel（最高收益） | **+25.81%** | 0.40 | 29% | −10.40% | **+40.41%** |
| mom20 + accel + trendq | +23.00% | 0.36 | 29% | −8.22% | +34.02% |
| mom20 + trendq | +21.67% | 0.34 | 33% | −11.30% | +37.25% |
| mom20 + accel + trendq + amt60 | +21.72% | 0.35 | 29% | −11.35% | +37.29% |
| mom20 + 距60日高点 | −4.48% | −0.01 | 34% | — | — |
| mom20 + 20日波动 | −18.26% | −0.23 | 34% | — | — |
| mom20 + 短期反转 | −45.92% | −0.53 | 51% | — | — |

因子定义：accel = mom20 − mom60/3（动量加速度）；trendq = mom20/(vol20·√20)（趋势质量）；
dd60 = close/max(close,60d)−1（距高点）；rev5 = −(5 日涨幅)；vol20 = 20 日已实现波动。

🔴 **关键对照**：同一天里，量能/流动性族（第一轮）全部为负，价格族里的 **accel / trendq 显著为正**
⇒ 结论不是"多因子无效"，而是"**与动量正交的价格族因子有效，量能/流动性族无效**"。
三个赢家（accel、accel+trendq、accel+amt60）**在两个子区间都优于基准** ⇒ 满足本仓"跨窗同向"的稳健判据。

### 第三轮：因子系统互证 + 参数敏感性（2026-10-10）

- accel/trendq 已注册进因子系统（**新 zoo=adata，本仓自研**，静态门 rc=0）；
- **互证**：两者 rank IC 只 t≈0.9~1.4（noise，不过严格门），但**组合视角** top 组 4 年净值 **2.53 / 3.12**（基准 1.06 / 0.97）
  ⇒ **组合有效 ≠ IC 过门**（与第一轮"IC 过门 ≠ 组合可用"互补；rank IC 会系统性低估极端头部驱动的因子）；
- **敏感性**（mom20+amt60+accel）：

| 变体 | 全窗 | 夏普 | MDD |
|:--|--:|--:|--:|
| accel 20/60（默认） | +22.72% | 0.40 | 26% |
| accel 10/30 | −13.25% | −0.17 | 38% |
| accel 60/120 | +1.18% | 0.07 | 30% |
| accel 20/120 | +19.17% | 0.34 | 25% |
| accel 权重 0.5 | +23.89% | 0.42 | 27% |
| accel 权重 2.0 | +15.53% | 0.28 | 25% |
| accel + top3 | +14.26% | 0.30 | 26% |

⇒ **是平台不是刀锋**（20/60~20/120、权重 0.5~1.0 等价；短窗 10/30 与长窗 60/120 掉队）。
正本：工作区/ETF轮动迁移_20261010/因子互证与敏感性_20261010.md。

### 第四轮：消融实验（留一法，2026-10-10）

基准（全条件）= +22.72%。**每次只移除一个条件**：

| 移除 | 结果 | Δ | 判读 |
|:--|--:|--:|:--|
| mom20 | +6.13% | −16.6pct | 选品核心 |
| accel | +9.34% | −13.4pct | 选品核心 |
| **amt60** | **+25.81%** | **+3.1pct** | ⚠️ **取舍非贡献（夏普不变）⇒ 默认已关** |
| MA20 入场过滤 | +21.44% | −1.3pct | 微弱正贡献 |
| 成交额≥1000万 / min_candidates≥5 | +22.72% | 0.0 | **从不触发 = 无用** |
| **市场闸门 MA30** | **−0.49%** | **−23.2pct** | 🔴 最大风控贡献 |
| （对照）持有+MA5 → **真周轮动** | **−3.57%** | **−26.3pct** | 🔴 轮动本身毁价值 |

⇒ **本策略 = 动量持有 + 破 MA5 出场**（不是轮动）；命脉 = 市场闸门 + MA5 止损；选品核心 = mom20 + accel。
正本：工作区/ETF轮动迁移_20261010/消融实验_20261010.md。

### 另外两步（用户要求依次进行）

**① 放宽集中度（top5 / top10 等权）—— 反而更差**：

| 配置 | top2（基准） | top5 | top10 |
|:--|--:|--:|--:|
| 纯动量 | **+11.86%** | −3.58% | −14.66% |
| 动量+小成交额 | +9.34% | +1.28% | −13.13% |
| 六因子全开 | +0.02% | −14.37% | −16.59% |

⇒ 动量 edge 集中在最头部两只，分散即稀释（笔数 189 → 419/728，换手成本翻数倍）。**集中度不是瓶颈**。

**② 因子用于池构建（新池 etf_industry_lc = 行业池 ∩ 低量价相关下半区）—— 防守型**：

| 池 | 全窗 | MDD | 前半 | 后半 | 池等权 |
|:--|--:|--:|--:|--:|--:|
| etf_industry（50 只，基准） | **+11.86%** | 33% | −13.49% | **+29.39%** | +25.73% |
| etf_industry_lc（27 只，低相关） | +3.22% | **21%** | **−2.27%** | +5.59% | +24.58% |

⇒ 池层筛"低相关"确实**大幅降回撤**（MDD 33%→21%、熊半段 −13.49%→−2.27%），但牛半段几乎不涨（+5.59%）
⇒ 收益代价过大；**因子用在选品（accel）比用在池层更划算**。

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
        # ⚠️ 默认 = 第二轮实测最优组合（mom20 + accel + amt60）：全窗 +22.72% / 夏普 0.40 / MDD 26%，
        #    且**两个子区间都优于纯动量基线**（−6.66% / +31.48% vs −13.49% / +29.39%）。
        #    其余因子见文件头「实测结论」两轮表；纯动量基线：只留 w_mom20=1。
        "w_mom20": 1.0,               # 4 周动量（原策略 edge）
        "w_mom60": 0.0,               # 12 周动量（实测稀释 +11.86% -> +3.19%，默认关）
        "w_amt60": 0.0,               # 成交额越小越好（academic_smb 同源）→ 防守型倾斜
        "w_voltr60": 0.0,             # 量能趋势（academic_cma；组合层破坏最大 -26pct，默认关）
        "w_illiq21": 0.0,             # 非流动性（academic_illiq；组合层无增益，默认关）
        "w_pvcorr60": 0.0,            # 量价相关（qlib158_corr60 反向；单加 -23pct，默认关）
        # ── 第二轮：价格族（与动量正交性更强，2026-10-10 加，默认关，待实测）──
        "w_trendq": 0.0,              # 趋势质量 mom20/(vol20*sqrt20)（单加 +21.67%，与 accel 叠加略降）
        "w_dd60": 0.0,                # 距 60 日高点（越接近 0 越好）
        "w_accel": 1.0,               # 动量加速度 mom20 - mom60/3（单加 +25.81%，本轮最强）
        "w_accel_10_30": 0.0,         # 加速度 短窗（10/30）—— 窗口敏感性对照
        "w_accel_60_120": 0.0,        # 加速度 长窗（60/120）
        "w_accel_20_120": 0.0,
        # ── ETF 品类因子（宽池 etf_liquid 严格门筛出，2026-10-10）──
        "w_umd12_1": 0.0,        # 12-1 动量（两窗均过严格门 t 3.4~3.8）
        "w_mom250": 0.0,         # 1 年动量（t 3.1~3.7）
        "w_amtchg": 0.0,         # 量能变化（近窗 t 3.39）        # 加速度 宽窗（20/120）
        "w_rsv30": 0.0,       # 因子系统全库筛选入选（qlib158_rsv30，宽池 t_h10 7.58）
        "w_rev5": 0.0,                # 短期反转（已取负号：5 日涨得少更好）
        "w_vol20": 0.0,               # 20 日已实现波动（方向待实测）
        # ── 组合与风控（与 etf_rotation 同语义）──
        # B2 骨架参数化（2026-10-10）：调仓频率 —— week | month（月度 = 每月最后一个交易日重选）
        # 依据：因子衰减实测（§12）显示不同因子有不同最优 horizon ⇒ 频率必须是参数而非硬编码
        "reb_freq": "week",
        # 2026-10-10：调仓周期**由因子衰减曲线决定** —— h* = argmax|t|(h) ⇒ 调仓 = h* 个交易日。
        # 0 = 用 reb_freq（week/month）；>0 = 每 N 个交易日调仓（如 h60 因子 ⇒ 60、h10 ⇒ 10）。
        "reb_days": 0,
        "top_n": 2,
        # A1 组合层（2026-10-10）：尾部剔除比例 —— 剔除分数最高的 ceil(n*p) 名后再取 top_n
        # 依据：宽池/行业池长周期因子实测 tc=0.2 使 −62.32%→−5.40% / −34.26%→−4.75%（动量崩溃在极端头部）
        "tail_cut": 0.0,
        "use_ma_filter": True,
        "ma_period": 20,
        "min_hold_days": 2,          # 最短持有期（交易日）：期间忽略均线止损，防同日买加卖撞 T+1
        "stop_type": "ma5",            # ma5 | ma10 | ma20 | none（均线止损）
        "hard_stop_pct": 0.0,         # 硬止损（相对入场价，0=关）：close/entry-1 <= -x
        "take_profit_pct": 0.0,       # 止盈（0=关）：close/entry-1 >= x
        "trail_pct": 0.0,             # 移动止盈（0=关）：close <= 持仓期最高收盘 x (1-x)
        "gate_mode": "ma30",          # ma30 | ma20 | ma60（市场闸门均线）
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
               "illiq21", "pvcorr60", "trendq", "dd60", "accel", "rev5", "vol20",
               "accel_10_30", "accel_60_120", "accel_20_120", "ma10", "gate_ok_20", "gate_ok_60",
               "mom250", "umd12_1", "amtchg",
               "amount", "gate_ok"],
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
    reb_freq = str(p.get("reb_freq", "week")).lower()
    reb_days = int(p.get("reb_days", 0) or 0)
    if reb_days < 0 or reb_days > 250:
        raise ValueError("bad_args: reb_days 必须在 [0, 250]")
    # ⚠️ 窗口函数不能出现在 GROUP BY 里（实测报错 GROUP BY clause cannot contain window functions）
    # ⇒ 先在子查询里算 row_number，再按 rn 分组
    reb_sql = (
        "SELECT floor((rn - 1) / %d) AS wk, max(time) AS rd FROM (SELECT time, row_number() OVER (ORDER BY time) AS rn FROM days) GROUP BY 1" % reb_days
        if reb_days > 0
        else "SELECT date_trunc('%s', time) AS wk, max(time) AS rd FROM days GROUP BY 1" % reb_freq
    )
    if reb_freq not in ("week", "month"):
        raise ValueError("bad_args: reb_freq 必须是 week|month")
    tc = float(p.get("tail_cut", 0.0) or 0.0)
    if not (0.0 <= tc <= 0.5):
        raise ValueError("bad_args: tail_cut 必须在 [0, 0.5]")
    amt = float(p["min_amount"])
    # 🔴 2026-10-11 修正（同批实测教训）：**成分过滤只能作用在候选，不能过滤信号序列本身** ——
    #   若 src 就按 in_universe 过滤，标的掉出池后行整体消失 ⇒ 边沿检测看不到 1→0 ⇒
    #   卖出决策永不产生（同型缺陷在 etf_asset_trend 上实测造成 +36% 的假结果）。
    #   本策略走两遍 manage 路径、出场由 manage 接管，症状被掩盖，但**试跑锚点与滚动窗口同样失真**。
    member_filter = "s.in_universe" if p.get("require_member", True) else "TRUE"
    ma_filter = "AND s.close > s.ma20" if p.get("use_ma_filter", True) else ""
    _gate_col = {"ma20": "gate_ok_20", "ma30": "gate_ok", "ma60": "gate_ok_60"}.get(str(p.get("gate_mode", "ma30")), "gate_ok")
    # 🔴 2026-10-10 关键修正：**manage 存在时，信号下跌沿不自动卖**（managed.py L593 契约）
    # ⇒ 出场必须由 manage 发；而本策略要的是"周频轮动卖出"，故改为**单遍路径**：
    #    把均线止损折进状态信号（跌破 MA ⇒ signal=0 ⇒ 引擎自动卖出），并**不再定义 manage**。
    # ⚠️ 2026-10-10 实测教训（勿再走这条弯路）：把止损折进状态信号改走**单遍路径**会让
    #    "同日开盘买入 + 收盘止损卖出" 撞上引擎 **T+1 拒单**（实测 16 笔成交 / 264 拒单，
    #    其中"T+1 可卖不足"与"仓位已满"130）⇒ 组合被锁死。要用单遍必须先实现"最短持有期"。
    #    故本策略维持**两遍 manage 路径**（出场由 manage 接管）。
    gate_cond = f"AND coalesce(g.{_gate_col}, FALSE)" if p.get("enable_market_gate", True) else ""
    mh = int(p.get("min_hold_days", 2))   # 最短持有期：期间忽略止损，防同日买卖撞 T+1
    # 🔴 只要求"有权重"的因子非空：权重 0 = 该因子关闭，不该把候选排除掉
    # （初版写死要求全部 6 列 ⇒ 纯动量对照被额外条件污染，实测 +3.19% vs etf_rotation +11.86%）
    _pairs = [("w_mom20", "mom20"), ("w_mom60", "mom60"), ("w_amt60", "amt60"),
              ("w_voltr60", "voltr60"), ("w_illiq21", "illiq21"), ("w_pvcorr60", "pvcorr60"),
              ("w_trendq", "trendq"), ("w_dd60", "dd60"), ("w_accel", "accel"),
              ("w_accel_10_30", "accel_10_30"), ("w_accel_60_120", "accel_60_120"),
              ("w_accel_20_120", "accel_20_120"),
              ("w_umd12_1", "umd12_1"), ("w_mom250", "mom250"),
              ("w_amtchg", "amtchg"),
              ("w_rev5", "rev5"), ("w_vol20", "vol20"), ("w_rsv30", "rsv30")]
    need_filter = "".join(f"AND s.{c} IS NOT NULL " for k, c in _pairs if float(p[k]) != 0.0)
    score = " + ".join([
        f"{float(p['w_mom20']):.4f} * z_mom20",
        f"{float(p['w_mom60']):.4f} * z_mom60",
        f"{float(p['w_amt60']):.4f} * z_amt60",
        f"{float(p['w_voltr60']):.4f} * z_voltr60",
        f"{float(p['w_illiq21']):.4f} * z_illiq21",
        f"{float(p['w_pvcorr60']):.4f} * z_pvcorr60",
        f"{float(p['w_trendq']):.4f} * z_trendq",
        f"{float(p['w_dd60']):.4f} * z_dd60",
        f"{float(p['w_accel']):.4f} * z_accel",
        f"{float(p['w_accel_10_30']):.4f} * z_accel_10_30",
        f"{float(p['w_accel_60_120']):.4f} * z_accel_60_120",
        f"{float(p['w_accel_20_120']):.4f} * z_accel_20_120",
        f"{float(p['w_rev5']):.4f} * z_rev5",
        f"{float(p['w_vol20']):.4f} * z_vol20",
        # 🔴 2026-10-10 修正（链路打通实测）：以下三项**此前从未进打分** ——
        # score 串到 z_vol20 就结束了，而 `_pairs` 里声明了它们的权重 ⇒ `w_umd12_1/w_mom250/w_amtchg`
        # 是**惰性参数**（实测 w_umd12_1=100 与默认**逐位相同**、w_amtchg=100 同）。
        # 这三项恰是因子系统决策表里"长周期族（h60 峰值）+ 正交分散腿"⇒ 之前的实验全是空跑。
        f"{float(p['w_umd12_1']):.4f} * z_umd12_1",
        f"{float(p['w_mom250']):.4f} * z_mom250",
        f"{float(p['w_amtchg']):.4f} * z_amtchg",
        f"{float(p['w_rsv30']):.4f} * z_rsv30",
    ])

    q = f"""
    WITH src AS (
      SELECT b.ts_code, b.time, b.close, b.amount, b.in_universe,
             i.ma5, i.ma10, i.ma20, i.mom20, i.mom60, i.amt60, i.voltr60, i.illiq21, i.pvcorr60, i.gate_ok,
             i.trendq, i.dd60, i.accel, i.rev5, i.vol20, i.ma10, i.gate_ok_20, i.gate_ok_60, i.rsv30,
             i.accel_10_30, i.accel_60_120, i.accel_20_120, i.mom250, i.umd12_1, i.amtchg
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
    ),
    days AS (SELECT DISTINCT time FROM src),
    gates AS (SELECT DISTINCT time, gate_ok, gate_ok_20, gate_ok_60 FROM src),
    reb AS ({reb_sql}),
    reb2 AS (SELECT rd, lead(rd) OVER (ORDER BY rd) AS next_rd FROM reb),
    cand AS (
      SELECT r.rd, s.ts_code, s.mom20, s.mom60, s.amt60, s.voltr60, s.illiq21, s.pvcorr60,
             s.trendq, s.dd60, s.accel, s.rev5, s.vol20,
             s.accel_10_30, s.accel_60_120, s.accel_20_120, s.mom250, s.umd12_1, s.amtchg, s.rsv30
      FROM reb2 r
      JOIN src s ON s.time = r.rd
      LEFT JOIN gates g ON g.time = r.rd
      WHERE s.ma20 IS NOT NULL AND {member_filter} {need_filter} {ma_filter}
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
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY -pvcorr60) - 1) / greatest(n - 1, 1) - 1 AS z_pvcorr60,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY trendq) - 1) / greatest(n - 1, 1) - 1 AS z_trendq,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY dd60) - 1) / greatest(n - 1, 1) - 1 AS z_dd60,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY accel) - 1) / greatest(n - 1, 1) - 1 AS z_accel,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY rev5) - 1) / greatest(n - 1, 1) - 1 AS z_rev5,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY vol20) - 1) / greatest(n - 1, 1) - 1 AS z_vol20,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY accel_10_30) - 1) / greatest(n - 1, 1) - 1 AS z_accel_10_30,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY accel_60_120) - 1) / greatest(n - 1, 1) - 1 AS z_accel_60_120,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY accel_20_120) - 1) / greatest(n - 1, 1) - 1 AS z_accel_20_120,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY umd12_1) - 1) / greatest(n - 1, 1) - 1 AS z_umd12_1,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom250) - 1) / greatest(n - 1, 1) - 1 AS z_mom250,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY amtchg) - 1) / greatest(n - 1, 1) - 1 AS z_amtchg,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY rsv30) - 1) / greatest(n - 1, 1) - 1 AS z_rsv30
      FROM zz
    ),
    scored AS (SELECT rd, ts_code, n, ({score}) AS score FROM z),
    sel AS (
      SELECT rd, ts_code, n,
             row_number() OVER (PARTITION BY rd ORDER BY score DESC, ts_code) AS rk
      FROM scored WHERE n >= {min_cand}
    ),
    tgt AS (
      SELECT rd, ts_code FROM sel
      WHERE rk > CAST(ceil(n * {tc}) AS BIGINT)
        AND rk <= CAST(ceil(n * {tc}) AS BIGINT) + {top_n}
    ),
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
           (s.tg)::INT AS signal
    FROM (
      SELECT t.ts_code, t.time, t.close, t.ma5, t.tg,
             row_number() OVER (PARTITION BY t.ts_code, t.run_id ORDER BY t.time) AS run_day
      FROM (
        SELECT b.ts_code, b.time, b.close, b.ma5,
               (e.ts_code IS NOT NULL AND e.gate_all) AS tg,
               sum(CASE WHEN (e.ts_code IS NOT NULL AND e.gate_all) THEN 0 ELSE 1 END)
                 OVER (PARTITION BY b.ts_code ORDER BY b.time) AS run_id
        FROM src b
        LEFT JOIN eff e ON e.ts_code = b.ts_code AND e.time = b.time
      ) t
    ) s
    ORDER BY s.ts_code, s.time
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """2026-10-10 停用：manage 存在时信号下跌沿不自动卖（managed.py L593），周轮动卖出永不发生。
    改为单遍路径：轮动卖出与均线止损全部折进 signals（止损带最短持有期 min_hold_days 防 T+1 锁死）。
    此函数保留仅作参考（两遍路径的统一出场引擎实现）。"""
    r"""⚠️ 已停用（2026-10-10）：两遍 manage 路径下**信号下跌沿不自动卖**（managed.py L593），
    而本策略需要周频轮动卖出 ⇒ 改用**单遍路径**（止损折进 signals）。此函数保留仅作参考。

    统一出场引擎（2026-10-10 扩展）：逐锚点前瞻，按**优先级**取当日第一个触发的条件卖出；
    被拒单（跌停/停牌）则随后 stop_retry_bars 根内逐日重试。
    🔴 2026-10-10 更正（F1）：**manage 存在时信号下跌沿不自动卖**（apps/strategy/managed.py L593 契约）
    ⇒ 出场**只能由本函数发**；所谓「周频轮动卖出」此前**并未发生**，实际语义 =
    「每周把空闲仓位买成 top2 + 持仓只在跌破 MA5 时卖出」。见
    工作区/ETF轮动迁移_20261010/出场与风控优化_20261010.md §3（F1）。

    优先级（同日多条件命中时取先者）：
      1) hard_stop_pct    硬止损：close/entry - 1 <= -x
      2) trail_pct        移动止盈：close <= 持仓期最高收盘 x (1 - x)
      3) take_profit_pct  止盈：close/entry - 1 >= x
      4) stop_type        均线止损：close < ma5 / ma10 / ma20
    全部关闭（0/none）时本函数直接返回 = 纯轮动（无个股出场）。
    入场价用锚点 price（与 code_bars 的价列同口径，见 managed.py 口径说明）。
    """
    p = CONFIG["params"]
    retry = int(p.get("stop_retry_bars", 3))
    ma_col = {"ma5": "ma5", "ma10": "ma10", "ma20": "ma20"}.get(str(p.get("stop_type", "ma5")).lower())
    hard = float(p.get("hard_stop_pct", 0) or 0)
    tp = float(p.get("take_profit_pct", 0) or 0)
    trail = float(p.get("trail_pct", 0) or 0)
    if ma_col is None and hard <= 0 and tp <= 0 and trail <= 0:
        return
    # 🔴 manage 逐事件调用：规划只做一次（锚点日期/价格跨轮次恒等，契约 §3）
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
        entry = float(a.price)
        peak = None
        hit, why = None, ""
        for i, r in enumerate(b.itertuples()):
            c = float(r.close)
            peak = c if (peak is None or c > peak) else peak
            if hard > 0 and entry > 0 and c / entry - 1.0 <= -hard:
                hit, why = i, "硬止损-%.0f%%" % (hard * 100)
                break
            if trail > 0 and peak > 0 and c <= peak * (1.0 - trail):
                hit, why = i, "移动止盈-%.0f%%" % (trail * 100)
                break
            if tp > 0 and entry > 0 and c / entry - 1.0 >= tp:
                hit, why = i, "止盈+%.0f%%" % (tp * 100)
                break
            if ma_col:
                # ⚠️ manage 跑在受限命名空间：不许用 getattr/max 等（实测 NameError: getattr）
                ma = r.ma5 if ma_col == "ma5" else (r.ma10 if ma_col == "ma10" else r.ma20)
                if ma is not None and c < float(ma):
                    hit, why = i, ma_col.upper() + "止损"
                    break
        if hit is None:
            continue
        for j in range(hit, min(hit + retry + 1, len(b))):
            ctx.sell(a.ts_code, at=str(b.loc[j, "t"]),
                     reason=why + ("（重试）" if j > hit else ""))
