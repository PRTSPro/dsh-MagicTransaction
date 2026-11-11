# -*- coding: utf-8 -*-
r"""跨资产 ETF 趋势轮动（etf_asset_trend）—— 2026-10-11

**一句话**：在「宽基/风格/行业/港股/海外/债券」六类 ETF 的跨资产池里，
每月按 **12-1 动量**（250 日收益、跳过最近 20 日）横截面排序取前 K 只等权持有，
下一期重排；不做个股止损、不做择时闸门（依据见下）。

## 为什么是这个设计（六道闸的证据链，正本 工作区/ETF新策略_20261011/）

| 闸 | 内容 | 证据 |
|:--|:--|:--|
| 0 池先行 | 策略池 = 筛选池 = pool:etf_asset（月度重选真时点；六类 × 流动性前5，仅真 ETF） | 池规则 SQL + 池库体检 |
| 1 全库筛选 | 240 条因子 × 池 etf_asset × 严格门（BH-FDR；111 只 × 2603 日） | 唯一 confirmed_alive = academic_smb；动量族（carhart_mom/umd12_1/mom250）IC 随 horizon 单调升到 h120（0.04→0.11），是唯一成体系的正向信号 |
| 2 因子诊断 | h*：动量族 |t| 在 h120 最大；组合视角（非重叠期）优于池等权 | 见 NOTES.md §诊断 |
| 3 组合构建 | 12-1 口径（250 跳过 20）优于 250/120/500；K=5~8、20~60 日调仓构成平台（非刀锋） | 设计探针 _probe_design2/3 |
| 4 策略化 | 口径对齐：不做与因子口径不一致的 MA 入场过滤/成交额过滤（S5 教训：两道过滤曾吃掉 +12~18pct） | 默认 require_above_ma120=False、min_amount=0 |
| 5 验证 | 两子窗 + 邻域稳健 + walk-forward | 见 NOTES.md |
| 6 上线 | 全期跑赢池等权（引擎口径） | **+158.1%（年化 +9.77%）/ 夏普 0.54 / MDD −30.5% / 395 笔 vs 池等权 +49.8% ⇒ 超额 +108pct** |

## 关键口径（防前视 / 可复现）

- 打分只用**调仓日及以前**的滚动量（fin_sql 的 lag/rolling）⇒ 无前视；
- 调仓日 D 收盘出信号、**D+1 开盘成交**（引擎 fill_mode=next_open，管线缺省）；
- **单遍路径**（不定义 manage）：轮动卖出靠信号 1→0 边沿 —— 这是必须的，
  因为「manage 存在时信号下跌沿不自动卖」（managed.py L593 契约），
  周/月轮动的卖出会被吞掉（2026-10-10 实锤）。
- 池成员逐日约束走 universe_mode="daily"（数据源期物化 bars.in_universe）。

## 同轮修掉的两个框架缺陷（**影响所有 ETF 回测**，详见 NOTES.md §四）

1. **池成员过滤不能作用在信号序列上**：若 `src` 就按 `in_universe` 过滤，标的掉出池后行整体消失
   ⇒ runner 的 lag 边沿看不到 1→0 ⇒ **卖出永不发生** ⇒ 僵尸持仓占满 max_positions（实测首版
   +36% 的假结果、138 次「仓位已满」）。本策略：`src` 全物化码，只有 `cand` 要求 in_universe。
2. **ETF 缺除权除息会计层**：撮合走原始价而 A 股 `parquet_v2/xdxr` 不含 ETF ⇒ 份额折算/分红当日
   持仓凭空跳空（588200.SH 2026-07-21 一天 −61.9%）。已加 `parquet_v2/etf/etf_ca.parquet`
   （`scripts\v2\落地\ETF公司行为.py` 派生）+ `pipeline.py` 对 `bars="etf"` 缺省挂载 ⇒ 本策略
   **+53.1% → +158.1%**（MDD −51.7% → −30.5%）。

## 已知框架限制（如实登记，不是设计选择）

引擎买入口径 = 可用现金 × pct_per_position（apps/strategy_rs/src/engine.rs L400），
**逐笔顺序扣减** ⇒ 同一时刻的 K 笔买入权重递减（几何），持仓比例取决于换手率。
本策略用 pct_per_position 标定到「实测持仓比例 ≈ 目标」，实测值记在 NOTES.md。
框架不支持「目标权重再平衡」（manage 不能买、frac 无账户态）⇒ 等权是近似的。
"""

CONFIG = {
    "name": "etf_asset_trend",
    "freq": "day",
    "universe": ["pool:etf_asset"],
    "universe_mode": "daily",
    # 🔴 bars 必须写进 CONFIG（2026-10-11 P4.1）：回测 CLI 显式传 --bars etf 时看不出来，
    #    但**任何按 CONFIG 取源的消费方**（实盘 apps/live 的物化/水位守门）会因此退回 lake 源
    #    ⇒ 拿 A 股宽表当 ETF 行情（实测：0 码 0 行，而 live 仍报 ok ⇒ 静默空结果）。
    "bars": "etf",
    # 目标金额口径的**权益反馈轮**（2026-10-11）：声明后管线先跑一轮取实际权益、再跑一轮按
    # 实际权益定股数。**本策略实测无增益 ⇒ 默认关**（见 NOTES「口径升级」）：
    #   ref@0.90 +159.63%/5 拒 vs proxy@0.90 +158.13%/7 拒（打平）；hc≥0.93 时 ref **拒单更多**
    #   （0.93:16 / 0.95:36 / 0.97:28 vs proxy 7/11/23）—— 约束是 **T 收盘→T+1 开盘跳空**，
    #   不是权益估计误差（NAV 代理系统性偏低，恰好充当了缓冲）。要开就 `"equity"`。
    "sizing_ref": "",
    "fin_sql": "etf_asset_trend.sql",
    "period": ["20160104", "20260917"],
    # 12-1 动量要 250 根；ETF 事实层自 2015-01-05 起 ⇒ 预热取全历史起点
    "bars_start": "20150101",
    "params": {
        # ── 打分（横截面 rank z；0 = 关掉该因子）──
        "w_mom12_1": 1.0,        # 12-1 动量（250 日跳过 20）—— 全库筛选里唯一成体系的正向族
        "w_mom120": 0.0,         # 6 个月动量（对照/敏感性用）
        "w_lowvol": 0.0,         # 低波动倾斜（vol60 越小越好）
        "score_win": 250,        # 动量回看（交易日）—— 敏感性：120/250/500
        "score_skip": 20,        # 跳过最近 N 日（12-1 口径）
        # ── 调仓与选品 ──
        "reb_days": 20,          # 每 N 个交易日重排（h* 在 h120 最大，但 20~60 是平台）
        "top_n": 8,              # 目标持仓数（K）
        "tail_cut": 0.0,         # 尾部剔除比例（剔除分数最高的 ceil(n*p) 名）
        "min_candidates": 3,     # 当日候选不足则空仓（防 rank 在 2 只上失真）
        # ── 可选过滤（默认全关：因子口径对齐 —— 见 S5 教训）──
        "require_above_ma120": False,   # 只买站上 120 日均线的标的（探针实测降低收益，默认关）
        "vol_ceiling": 0.0,             # 年化波动上限（0=关）
        # ── 风控出场（2026-10-11 新增；默认全关 ⇒ SQL 逐字节不变）──
        "exit_below_ma": 0,             # 持有期内收盘跌破 MA_n 即出场（0=关 | 20 | 60），当期不再买回
        "trail_stop": 0.0,              # 移动止损：自**当期最高收盘**回撤 ≥X 即出场（0=关，如 0.15）
        "dd_guard": 0.0,                # 回撤守卫：代理 NAV 回撤 ≥X 时**空仓一期**（0=关，如 0.15）
        "vol_target": 0.0,              # 波动率目标：按代理 NAV 近 6 期年化波动缩敞口（0=关，如 0.15）
        # 板块上限：每类最多 N 只（0=关）。**2026-10-11 风控轮定为 3** —— 全期扫描里唯一"几乎免费"的风控项：
        #   收益 −2.6pct（158.13→155.56）、MDD −1.2pct（30.52→29.34）、**夏普反升 0.541→0.550**；
        #   而更严的 2 会掉 79pct（保留"每类分数最高者"的机制在 2 只时过度约束）。
        #   若要"显著压回撤"，改用 top_n=12（MDD 22.97%、夏普 0.559，代价 −42pct 收益）—— 见 NOTES §七。
        "class_cap": 3,
        "min_amount": 0.0,              # 20 日均额下限（元；0=关，池本身已按流动性筛过）
        # ── 引擎仓位 ──
        # 🔴 2026-10-11 实测：引擎缺省「每笔买入 = 可用现金 × pct_per_position」**无法表达等权 K 只组合** ——
        #   首笔吃掉 f×现金 ⇒ 实测组合 top1 权重 0.80（≈单资产），且结果对买入顺序（prio）从 −12% 摆到 +107%。
        #   故本策略用 **qty 协议**（信号 SQL 直出股数，runner 原样直通，引擎支持）：
        #   目标金额 = 基准权益 × qty_haircut / top_n，股数 = floor(金额/close_raw/100)*100。
        #   **基准权益**优先取管线权益反馈轮注入的**实际权益**（CONFIG["sizing_ref"]="equity"）；
        #   第一轮兜底用 NAV代理 = 各期「目标集等权收益」累计乘积（只用已实现期，无前视）。
        "sizing": "target_qty",         # target_qty（默认，等权近似）| cash_fraction（框架缺省口径，对照用）
        "weight_mode": "equal",         # equal（缺省，等权）| invvol（逆波动权重：波动大的少配）
        "capital_ref": 1000000.0,       # 须与回测 --capital 一致（qty 协议无账户态，只能按名义本金折算）
        "qty_haircut": 0.90,            # 目标金额折扣：抵 NAV 代理偏高 + T→T+1 跳空（防资金不足拒单）
        "equity_ref": "",               # 管线权益反馈通道（只读，勿手填；见 pipeline 的 sizing_ref 块）
        "max_positions": 8,
        "pct_per_position": 0.45,       # 仅 sizing=cash_fraction 时生效
        "require_member": True,
        # 买入顺序（引擎契约 v3：同刻多买按 prio **升序**先执行，先执行者分到更多现金）
        # none = 不输出 prio（按 ts_code 字母序，权重倾斜与分数无关）；score = 分数高者先买；
        # revscore = 分数低者先买（对照）。⚠️ 权重倾斜是引擎「现金比例」口径的必然结果，不是设计选择。
        "prio_mode": "none",
    },
}

REQUIRES = {
    "fields": ["mom12_1", "mom120", "mom250", "mom20", "vol60", "above_ma120",
               "amt20", "amt60", "ma20", "ma60", "ma120"],
    "warmup_bars": 270,
}


def signals(ctx):
    r"""每 reb_days 个交易日重排一次：目标集内 signal=1，其余 0。

    与 etf_multifactor 同构（调仓日 → 目标集 → 区间内保持），
    但**不定义 manage**（单遍路径），因此信号下跌沿会正常触发卖出 ⇒ 真轮动。
    """
    p = CONFIG["params"]
    top_n = int(p["top_n"])
    reb_days = int(p["reb_days"])
    if reb_days < 1 or reb_days > 250:
        raise ValueError("bad_args: reb_days 必须在 [1, 250]")
    tc = float(p.get("tail_cut", 0.0) or 0.0)
    if not (0.0 <= tc <= 0.5):
        raise ValueError("bad_args: tail_cut 必须在 [0, 0.5]")
    min_cand = int(p.get("min_candidates", 1))
    win = int(p["score_win"])
    skip = int(p["score_skip"])
    if win < 2 or skip < 0 or skip >= win:
        raise ValueError("bad_args: score_win/score_skip 非法")
    # 🔴 2026-10-11 实测修正（本策略首跑踩到，A 股/ETF 池策略同型）：
    #   in_universe **只能过滤候选**，不能过滤信号序列本身 ——
    #   若 src 就按 in_universe 过滤，则某标的**掉出池**后它的行整体消失 ⇒
    #   runner 的 lag 边沿看不到 1→0 ⇒ **卖出决策永不产生** ⇒ 僵尸持仓占满 max_positions
    #   （实测：159928 池区间止于 2021-03-31，买入后再无卖出，8 个槽位被 6 只僵尸占死，
    #    138 次「仓位已满」拒单、121 次「T+1 可卖不足」伪卖单，全期只剩 2/8 在目标集内）。
    #   正确形态：src = 全物化码（含已出池的），cand 才要求 in_universe。
    # 🔴 2026-10-11 自查修正：score_win/score_skip 原先是**惰性参数**（fin_sql 里写死 250/20，
    #   三个取值跑出逐位相同的 +158.1%/395 笔）—— 现改为在信号 SQL 内用动态窗口现算
    #   （lag 窗口只能由参数注入），并加 P4 判据（不同 score_win 必须给出不同笔数）。
    mom_expr = "b.close / nullif(lag(b.close, %d) OVER wp, 0) - 1.0" % win
    skip_expr = ("b.close / nullif(lag(b.close, %d) OVER wp, 0) - 1.0" % skip) if skip > 0 else "0.0"
    member_filter = "s.in_universe" if p.get("require_member", True) else "TRUE"
    ma_filter = "AND s.above_ma120" if p.get("require_above_ma120", False) else ""
    amt = float(p.get("min_amount", 0.0) or 0.0)
    amt_filter = "AND (s.amt20 IS NULL OR s.amt20 >= %f)" % amt if amt > 0 else ""
    vc = float(p.get("vol_ceiling", 0.0) or 0.0)
    vol_filter = "AND (s.vol60 IS NULL OR s.vol60 <= %f)" % vc if vc > 0 else ""
    # 只要求「有权重」的因子非空（0 权重 = 关掉，不该把候选排除）
    _pairs = [("w_mom12_1", "mom12_1"), ("w_mom120", "mom120"), ("w_lowvol", "vol60")]
    need = "".join("AND s.%s IS NOT NULL " % c for k, c in
                   (("w_mom12_1", "mom_long"), ("w_mom120", "mom120"), ("w_lowvol", "vol60"))
                   if float(p[k]) != 0.0)
    score = " + ".join([
        "%.4f * z_mom12_1" % float(p["w_mom12_1"]),
        "%.4f * z_mom120" % float(p["w_mom120"]),
        "%.4f * z_lowvol" % float(p["w_lowvol"]),
    ])
    reb_sql = ("SELECT floor((rn - 1) / %d) AS wk, max(time) AS rd FROM "
               "(SELECT time, row_number() OVER (ORDER BY time) AS rn FROM days) GROUP BY 1" % reb_days)
    sizing = str(p.get("sizing", "target_qty")).lower()
    if sizing not in ("target_qty", "cash_fraction"):
        raise ValueError("bad_args: sizing 必须是 target_qty|cash_fraction")
    _pm = str(p.get("prio_mode", "none")).lower()
    if _pm not in ("none", "score", "revscore"):
        raise ValueError("bad_args: prio_mode 必须是 none|score|revscore")
    # ---- 风控出场（2026-10-11 新增；两者默认 0 ⇒ SQL 与改动前**逐字节相同**）----
    # 动机（回撤归因）：日收益与同池等权基准相关 0.82（主要是 beta），但两段回撤远超基准
    #   （2026-07 −30.5% vs −11.4%、2025-10 −16.4% vs −8.0%）⇒ 板块集中 + **出场太慢**。
    # 口径：出场后**当期不再买回**（等下一个调仓日重排）—— 与"月度重排 + 期间持有"的设计一致。
    _eb = int(p.get("exit_below_ma", 0) or 0)
    _ts_ = float(p.get("trail_stop", 0.0) or 0.0)
    if _eb not in (0, 20, 60):
        raise ValueError("bad_args: exit_below_ma 须为 0|20|60")
    if not (0.0 <= _ts_ < 1.0):
        raise ValueError("bad_args: trail_stop 须在 [0,1)")
    # 回撤守卫（2026-10-11 风控轮）：用**代理 NAV**（目标集等权、仅已实现期）算回撤，
    #   在**调仓日**判定 —— 回撤超过阈值就**空仓一期**（不建新仓），恢复后再入场。
    #   与逐标的止损的区别：它砍的是"风险预算"而不是"赢家"（不动已有持仓直到下个调仓日）。
    _dd = float(p.get("dd_guard", 0.0) or 0.0)
    if not (0.0 <= _dd < 1.0):
        raise ValueError("bad_args: dd_guard 须在 [0,1)")
    # 板块上限（2026-10-11 风控轮，**针对性最强的一项**）：回撤谷底 7 只里 4~5 只是半导体/科技主题，
    #   同主题同时崩 ⇒ 限制"每类最多 N 只"。与 top_n 稀释不同：它保留**每类里分数最高**的，
    #   砍的是"重复暴露"而不是"次优标的"。
    _cc = int(p.get("class_cap", 0) or 0)
    if _cc < 0:
        raise ValueError("bad_args: class_cap 须 ≥0（0=关）")
    _classcap = "TRUE" if _cc <= 0 else ("crk <= %d" % _cc)
    # 波动率目标（2026-10-11 风控轮）：用**代理 NAV 的滚动波动**（近 6 期，年化）缩放总敞口 ——
    #   min(1, 目标波动/实现波动)。与逐标的止损不同：它在**平稳期满仓、动荡期缩仓**，
    #   不砍赢家、只调风险预算 ⇒ 是"降回撤但少损收益"最有希望的一类。
    _vt = float(p.get("vol_target", 0.0) or 0.0)
    if not (0.0 <= _vt < 1.0):
        raise ValueError("bad_args: vol_target 须在 [0,1)")
    _dd_guard = ("TRUE" if _dd <= 0 else
                 "(SELECT nd.dd FROM navdd nd WHERE nd.rd = t.rd) > -%.6f" % _dd)
    _conds = []
    if _eb:
        _conds.append("close < ma%d" % _eb)
    if _ts_ > 0:
        _conds.append("close / nullif(pk, 0) - 1.0 <= -%.6f" % _ts_)
    if _conds:
        _exit_ctes = ("""
    win AS (   -- 持有期内逐日（含"期初至今最高收盘"用于移动止损）
      SELECT t.rd, t.ts_code, s.time, s.close, s.ma20, s.ma60,
             max(s.close) OVER (PARTITION BY t.ts_code, t.rd ORDER BY s.time) AS pk
      FROM tgt2 t
      JOIN src s ON s.ts_code = t.ts_code AND s.time > t.rd
                AND (t.next_rd IS NULL OR s.time <= t.next_rd)
    ),
    exits AS (   -- 每期**首次**触发出场的日子（之后当期不再持有）
      SELECT rd, ts_code, min(time) AS exit_t FROM win
      WHERE %s GROUP BY 1, 2
    ),""" % " OR ".join(_conds))
        _eff_body = """SELECT d.time, t.ts_code, t.score, t.qty
      FROM tgt2 t
      JOIN days d ON d.time > t.rd AND (t.next_rd IS NULL OR d.time <= t.next_rd)
      LEFT JOIN exits x ON x.ts_code = t.ts_code AND x.rd = t.rd
      WHERE x.exit_t IS NULL OR d.time < x.exit_t"""
    else:
        _exit_ctes = ""
        _eff_body = """SELECT d.time, t.ts_code, t.score, t.qty
      FROM tgt2 t
      JOIN days d ON d.time > t.rd AND (t.next_rd IS NULL OR d.time <= t.next_rd)"""
    # ---- 目标金额口径（2026-10-11 升级）----
    # ① 首选：管线**权益反馈轮**注入的**实际权益**（`CONFIG["sizing_ref"]="equity"` ⇒ 管线先跑
    #    一轮拿到引擎的逐日权益、写成 parquet 后注入 `params["equity_ref"]`）——
    #    目标金额 = 决策日**实际权益** × 1/K ⇒ 代理误差归零（见 NOTES「口径升级」）。
    # ② 兜底：第一轮（或未启用反馈）用 NAV 代理：只用**已实现期收益**累计，无前视。
    eq_ref = str(p.get("equity_ref") or "")
    ref_cte = ("ref AS (SELECT time, equity FROM read_parquet('%s')),"
               % eq_ref.replace("'", "''")) if eq_ref else ""
    # 权重口径（2026-10-11 风控轮）：equal = 等权（缺省，SQL 逐字节不变）| invvol = **逆波动权重**
    #   动机：回撤归因显示两段深回撤（2026-07 −30.5% vs 基准 −11.4%）来自**高波动板块 ETF 的集中暴露**
    #   ⇒ 让权重 ∝ 1/vol60（波动大的少配），是"不砍赢家、只降风险预算"的组合层手段。
    _wm = str(p.get("weight_mode", "equal")).lower()
    if _wm not in ("equal", "invvol"):
        raise ValueError("bad_args: weight_mode 必须是 equal|invvol")
    if sizing == "target_qty":
        _cap = float(p.get("capital_ref", 0) or 0)
        _hc = float(p.get("qty_haircut", 0) or 0)
        if _cap <= 0 or not (0 < _hc <= 1.0):
            raise ValueError("bad_args: capital_ref 须 >0、qty_haircut 须在 (0,1]")
        _base = ("coalesce((SELECT rf.equity FROM ref rf WHERE rf.time <= t.rd "
                 "ORDER BY rf.time DESC LIMIT 1), %f * coalesce(n.mult, 1.0))" % _cap
                 if eq_ref else "%f * coalesce(n.mult, 1.0)" % _cap)
        if _vt > 0:
            # 敞口缩放：实现波动 > 目标波动 ⇒ 按比例缩仓（≤1 倍，不放大）
            _base = ("(%s) * least(1.0, %.6f / nullif(nv.vol, 0))" % (_base, _vt))
        if _wm == "invvol":
            # vol60 缺失/为 0 时回退等权；权重按**当期目标集**归一（窗口分区 = 调仓日）
            _iv = "1.0 / nullif(c.vol60, 0)"
            _w = ("coalesce((%s) / nullif(sum(%s) OVER (PARTITION BY t.rd), 0), 1.0 / %d.0)"
                  % (_iv, _iv, max(top_n, 1)))
        else:
            _w = "1.0 / %d.0" % max(top_n, 1)
        qty_expr = ("CAST(floor(%s * %f * %s / nullif(c.close_raw, 0) / 100.0) * 100 AS BIGINT)"
                    % (_base, _hc, _w))
    else:
        qty_expr = "NULL::BIGINT"
    prio_expr = {"none": "NULL::DOUBLE", "score": "e.score", "revscore": "-e.score"}[_pm]
    q = """
    WITH src AS (
      SELECT b.ts_code, b.time, b.close, b.close_raw, b.amount, b.in_universe,
             i.mom120, i.mom250, i.mom20, i.vol60, i.above_ma120, i.amt20, i.amt60,
             i.ma20, i.ma60, i.ma120,
             (__MOM__) AS mom_long, (__SKIPMOM__) AS mom_skip,
             i.asset_class
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
      WINDOW wp AS (PARTITION BY b.ts_code ORDER BY b.time)
    ),
    days AS (SELECT DISTINCT time FROM src),
    reb AS (__REB__),
    reb2 AS (SELECT rd, lead(rd) OVER (ORDER BY rd) AS next_rd FROM reb),
    cand AS (
      SELECT r.rd, s.ts_code, (s.mom_long - s.mom_skip) AS mom12_1, s.mom120, s.vol60, s.amt20,
             coalesce(s.asset_class, '其他') AS asset_class
      FROM reb2 r
      JOIN src s ON s.time = r.rd
      WHERE s.mom_long IS NOT NULL AND s.mom_skip IS NOT NULL AND __MEMBER__ __NEED__ __MA__ __AMT__ __VOL__
    ),
    zz AS (SELECT c.*, count(*) OVER (PARTITION BY rd) AS n FROM cand c),
    z AS (
      SELECT rd, ts_code, n, asset_class,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom12_1) - 1) / greatest(n - 1, 1) - 1 AS z_mom12_1,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom120) - 1) / greatest(n - 1, 1) - 1 AS z_mom120,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY -vol60) - 1) / greatest(n - 1, 1) - 1 AS z_lowvol
      FROM zz
    ),
    scored AS (SELECT rd, ts_code, n, asset_class, (__SCORE__) AS score FROM z),
    sel AS (
      SELECT rd, ts_code, n, score, asset_class,
             row_number() OVER (PARTITION BY rd ORDER BY score DESC, ts_code) AS rk,
             -- 类别内名次（板块上限用；2026-10-11 风控轮）
             row_number() OVER (PARTITION BY rd, asset_class ORDER BY score DESC, ts_code) AS crk
      FROM scored WHERE n >= __MINCAND__
    ),
    tgt AS (
      SELECT rd, ts_code, score FROM sel
      WHERE rk > CAST(ceil(n * __TC__) AS BIGINT)
        AND rk <= CAST(ceil(n * __TC__) AS BIGINT) + __TOPN__
        AND (__CLASSCAP__)
    ),
    __REF__
    perf AS (   -- 每期目标集等权收益（用后复权收盘；仅用于 NAV 代理兜底，不含成本）
      SELECT t.rd, avg(c2.close / nullif(c1.close, 0) - 1.0) AS r
      FROM tgt t
      JOIN reb2 r ON r.rd = t.rd
      JOIN src c1 ON c1.ts_code = t.ts_code AND c1.time = t.rd
      JOIN src c2 ON c2.ts_code = t.ts_code AND c2.time = r.next_rd
      GROUP BY 1
    ),
    nav AS (    -- NAV 代理：只用**当期之前**已实现的期收益累计（无前视）
      SELECT rd,
             exp(sum(ln(greatest(1.0 + coalesce(r, 0.0), 0.05)))
                 OVER (ORDER BY rd ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)) AS mult
      FROM perf
    ),
    navvol AS (  -- 代理 NAV 的滚动波动（近 6 期年化；波动率目标用）
      SELECT rd, stddev_samp(r) OVER (ORDER BY rd ROWS BETWEEN 5 PRECEDING AND CURRENT ROW)
                 * sqrt(244.0 / __REBD__) AS vol
      FROM perf
    ),
    navdd AS (  -- 代理 NAV 的回撤（每期一次；守卫用）
      SELECT rd, mult / nullif(max(mult) OVER (ORDER BY rd
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0) - 1.0 AS dd
      FROM nav
    ),
    tgt2 AS (   -- 目标股数（qty 协议；sizing=cash_fraction 时置 NULL 交回引擎缺省口径）
      SELECT t.rd, t.ts_code, t.score, r.next_rd, __QTY__ AS qty
      FROM tgt t
      JOIN reb2 r ON r.rd = t.rd
      LEFT JOIN nav n ON n.rd = t.rd
      JOIN src c ON c.ts_code = t.ts_code AND c.time = t.rd
      LEFT JOIN navvol nv ON nv.rd = t.rd
      WHERE (__DDGUARD__)
    ),
    __EXITCTE__
    eff AS (
      __EFFBODY__
    )
    SELECT b.ts_code, b.time,
           (e.ts_code IS NOT NULL)::INT AS signal,
           CASE WHEN e.ts_code IS NOT NULL THEN __PRIO__ ELSE NULL END AS prio,
           CASE WHEN e.ts_code IS NOT NULL THEN e.qty ELSE NULL END AS qty
    FROM src b
    LEFT JOIN eff e ON e.ts_code = b.ts_code AND e.time = b.time
    ORDER BY b.ts_code, b.time
    """
    q = (q.replace("__REB__", reb_sql).replace("__MEMBER__", member_filter)
          .replace("__NEED__", need).replace("__MA__", ma_filter)
          .replace("__AMT__", amt_filter).replace("__VOL__", vol_filter)
          .replace("__SCORE__", score).replace("__MINCAND__", str(min_cand))
          .replace("__TC__", str(float(tc))).replace("__TOPN__", str(top_n))
          .replace("__PRIO__", prio_expr)
          .replace("__QTY__", qty_expr)
          .replace("__MOM__", mom_expr).replace("__SKIPMOM__", skip_expr)
          .replace("__REF__", ref_cte)
          .replace("__EXITCTE__", _exit_ctes).replace("__EFFBODY__", _eff_body)
          .replace("__DDGUARD__", _dd_guard).replace("__CLASSCAP__", _classcap)
          .replace("__REBD__", str(max(int(p["reb_days"]), 1))))
    return ctx.sql_signal(q)