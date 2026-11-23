# -*- coding: utf-8 -*-
r"""crypto_bear_rally_fade_d1.py — 加密永续「熊市反弹衰竭」事件驱动做空（日线 · 稀疏 · 胜率优先）

研发 2026-10-31 · 生产模式。事件逻辑筛选正本：工作区\加密做空事件_20261031\01_事件逻辑筛选.md

## 一句话
🔴 `hold_bars` 是**单段持有上限，不是持仓上限**（连续触发按 span 并集叠加 ⇒ 实际持仓可远超它，
见下《§ 声明与行为的差距（已知缺陷 DEF-20261103-19）》）。
**5 个 UTC 日急涨 >=15%（事件）但仍收在 MA50 之下（下跌趋势）=> 次根开盘做空；
止盈 5% / 止损 15% / 单段最长 20 个交易日（全部按日线收盘触发、次根开盘执行）=> 平仓。**

## 🔴 声明与行为的差距（已知缺陷 DEF-20261103-19，**代码行为未改**）

上面「止盈 5% / 止损 15% / 单段最长 20 个交易日」是 **单段（span）内**的规则。
**同一标的连续触发时，这三条同时不生效**，机制如下（都在信号 SQL 的 `_COVER_CTE_SQL` 里）：

  · 每个触发都新开一段 span + 一个新 `entry_px`（次根开盘）⇒ 止损线 = `entry_px × (1+sl)`
    被**一路抬高**，价格越冲越高、止损线跟着上移 ⇒ **永不触发**；
  · `cover` 对每段 span 取并集（`max(ev_ret5)`）⇒ 相邻 span **无缝衔接** ⇒ `signal` 恒 −1
    ⇒ 持仓**不产生任何出场边沿**；
  · `end_rn = ev_rn + hold_bars` 每次触发都**重置** ⇒ 时间兜底同样失效。

⇒ **这条腿的单笔最坏亏损不可由止损解释（不可上界）**：止损可整段失效、时间兜底可被无界重置。
拿"15% 止损"当风险预算是**错的**（唯一可算的机械边界只有"保证金归零/强平"，那不是策略口径的风险预算）。
判据见 `apps/strategy/tests/test_bear_rally_fade_consecutive.py`（12 例，登记判据
`DECLARED_SEMANTICS_HOLDS=False`）；同骨架 2x 变体的全窗回合分布实测一半以上持仓超过单段上限
（382 回合：≤40 根 45.5%、41 根 6.5%、42–60 根 35.3%、61–120 根 10.7%、>120 根 1.8%，最长 1701 根）。
正本：`工作区\缺陷单\20261103-19\缺陷单.md`。为什么没修（一仓一 span 反而变差）见 `crypto_bear_rally_fade_4h.py` 同位段落。
机器可读声明：`CONFIG["params"]["exit_semantics"] = "span_union"`（监控据此不再把 hold_bars 当硬上限）。

## 为什么是这一条（筛选结论，见正本）
8 族候选里只有「卖反弹」族在 IS/OOS 与逐年上同时站得住：
  · 5 日 +15% 且 <MA50：39 只池 n=862、20 日胜率 67.7%、单笔净 +411bp、扣基线 +773bp；
  · 扩到 335 只流动性池后 n=2942、h=10 胜率 62.7%、+113bp；IS 62.7%/+127bp vs OOS 62.6%/+98bp；
  · 已证伪：追空（1h 大跌+放量）、30 日破位追空、长上影拒绝、资金费拥挤做空（年化>=50% 做空 = -922bp）、
    BTC 领跌->山寨补跌（山寨不跟跌）、横截面涨幅榜做空（强动量币 -748bp）、BTC 均线闸门（分层后无改善）。

## 口径（与筛选阶段一致，否则数字不可比）
  · 频率 = 日线（crypto:1d）。1m~5m 做空已被本库 5 次独立证伪（examples\crypto\README），本策略不碰分钟级。
  · 事件只用当日及以前：ret5 = close/lag(close,5)-1；MA50 = 49 PREV + CURRENT；流动性 = 20 日均成交额。
  · 🔴 出场**全部在信号 SQL 里**（不用 manage）：TP/SL/超时都是收盘触发、次根开盘执行；
    这样决策不依赖账户状态 => 没有 manage 两遍不收敛/陈旧平仓单打掉新仓的问题（首版踩过）。
  · 池 = crypto:ALL + 逐日流动性闸（20 日均成交额 >= min_qv）=> 不用手写清单、不靠"今天谁还活着"。
    ⚠️ 天生偏差：kline 只含**当前仍上市**的合约 => 有生存偏差（已死标的的历史事件看不到）。
  · 尺寸：frac = 可用现金比例（作保证金），lev=1 => 名义额约等于 frac；单标的不超过 1 倍杠杆。

## 风险与已知偏差
  · 生存偏差（见上）+ 2021-2022 的流动性分层用到了后来的成交额（qv20 是滚动窗口，本身无前视）。
  · 事件研究 t 约 1.3（按日聚类），显著性偏弱 => 靠 IS/OOS + 逐年一致，不靠 t。
  · 资金费：做空在正费率期收费（本库 85% 观测为正）=> 实盘略好于回测；4h 结算合约未单独建模。
  · 满槽（max-positions）会拒单：同一轮广谱反弹里多标的会同时触发，prio 按反弹强度排序（反弹越猛越优先）。
"""

CONFIG = {
    "name": "crypto_bear_rally_fade_d1",
    "market": "crypto",
    "desc": "日线熊市反弹衰竭做空：5日急涨>=15% 且收盘<MA50 => 次根开盘做空，止盈5%/止损15%/单段上限20日（非持仓上限）",
    "freq": "day",
    "bars": "crypto:1d",
    "bars_start": "20200101",     # 起算点：让 rn>=min_bars 的口径反映**真实上市年龄**（2022 年才有时点池）
    "bars_warmup_bars": 60,       # SQL 窗口 ≥ 60 根（MA50+ret5），否则前段是短窗估计
    "period": ["20220101", "20261030"],
    "funding": "live",            # 引擎按库内真实资金费逐笔结算（做空在正费率期收钱）
    "universe": ["crypto:ALL"],
    # 资金费源侧覆盖不足 ⇒ 守卫 fail-closed（物理不可补）：JUP 首笔晚 28h、LIT 表里 2025-12 才有
    "exclude_symbols": ["JUPUSDT", "LITUSDT"],
    "params": {
        "rally_win": 5, "rally_ret": 0.15,   # 5 日涨幅 >= 15%
        "trend_ma": 50,                      # 收盘必须在 MA50 之下（下跌趋势）
        "hold_bars": 20,                     # 时间窗出场（信号保持 hold_bars 根；**单段上限，不是持仓上限**）
        "tp": 0.05, "sl": 0.15,              # 收盘触发、次根开盘执行；置 0 = 关闭该腿
        "min_qv": 100000000.0,               # 流动性闸：20 日均成交额 >= 1 亿 U（防小币 3x 跳空打穿止损）
        "min_bars": 400,                     # 上市成熟度：库内 >= 400 根日线（≈13 个月）才允许做空
        # 🔴 2026-10-31 老板令（两次定档）：**12% 敞口 × 10 只**（frac 分母是可用现金、逐笔递减 ⇒ 满仓总投入 72.1%）
        "frac": 0.12, "lev": 1.0, "max_positions": 10,  # 1x；cap 由 params 声明，CLI --max-positions 可覆盖
        # ── 风控开关（默认全关 ⇒ 读数与定稿逐位一致；开启后必须登记新读数）──
        "sl_atr": 0.0,          # >0：止损改用「入场价 + sl_atr × ATR20%」（波动自适应止损），0 = 用固定 sl
        "lev_hi": 0.0,          # >1：qv20 >= lev_hi_qv 的标的改用该杠杆（主流高杠杆 / 小币低杠杆）
        "lev_hi_qv": 500000000.0,
        "vol_scale": 0,         # 1：按「ATR20% / 120 日中位」缩放 frac（高波动小仓）
        "vol_clip": 0.6,        # 缩放系数下限（上限 = 1/clip）
        "max_per_day": 0,       # >0：同日最多开仓数（按事件强度 ret5 取前 N）
        # ── 频率换算用窗口（日线默认 20/120 根；4h 版传 120/720）──
        "qv_win": 20, "atr_base_win": 120,
        "bars_per_day": 1.0,     # 每根 bar 覆盖的"日"数（日线=1、4h=0.25、1h=1/24）；qv 阈值统一按"日均额"口径
        "trade_start": "2022-02-01",         # 预热期内不交易
        # ── 机器可读的出场语义声明（2026-11-20 老板令「声明/展示/行为三处对齐」）──────────────
        # 放 params 是因为实盘 `load_spec` 只把 CONFIG["params"] 原样透出给监控；这三个键不是
        # 决策列、引擎不读、不影响回测。语义正本 = 缺陷单 DEF-20261103-19。
        "exit_semantics": "span_union",
        "exit_semantics_ref": "DEF-20261103-19",
        "exit_semantics_text": (
            "hold_bars 是单段持有上限，不是持仓上限；连续触发时各段 span 取并集（signal 恒 -1）"
            "⇒ 实际持仓可能远更久、单笔最坏亏损不可上界"
        ),
    },
}

REQUIRES = {"fields": [], "warmup_bars": 60}


def _signal_sql(p):
    """返回信号 SQL：ts_code, time, signal(-1 做空/0 空仓), frac, prio, leverage。

    1) 事件（只用向后窗口）：ret5 = close/lag(close,5)-1；ma_t = MA(trend_ma)；liq = 20 日均成交额。
       trig = (ret5 >= rally_ret) AND (close < ma_t) AND (liq >= min_qv)
    2) 以行号（rn）做窗口：事件在 ev_rn，次根 ev_rn+1 开盘进场（引擎 next_open 成交价同源）。
    3) 出场（收盘触发、次根开盘执行，全部在 SQL 里，不依赖账户状态）：
         exit_rn = 路径内首个 close <= entry*(1-tp) 或 close >= entry*(1+sl) 的 rn；
         无触发则 end_rn = ev_rn + hold_bars。
       signal = -1 覆盖 [ev_rn, end_rn-1]；信号回 0 => runner 发 reduce_only buy（只平空、不反手开多）。
    4) prio = -event_ret5（反弹越猛越先占槽；引擎 prio 升序）。
    """
    c = _sql_consts(p)
    return _COVER_CTE_SQL.format(**c) + _SIGNAL_TAIL_SQL.format(**c)


def _sql_consts(p):
    """`CONFIG.params` → SQL 模板参数（**唯一定义点**：信号 SQL 与出场状态 SQL 共用）。

    🔴 2026-11-20（老板令「监控要给出真实出场点」）：`_signal_sql` 里算 span/cover 的那段 CTE
    抽成 `_COVER_CTE_SQL`，`exit_state_sql()` 在**同一份 CTE** 上再 select 一层 —— 口径只有一份，
    Python 侧不重写任何 span/cover 逻辑。拼出来的信号 SQL 与原版**逐字节一致**
    （对拍脚本见 `工作区/对齐声明与展示_20261120/_refactor_fade.py` 的断言与回传证据）。
    """

    rw = int(p["rally_win"]); thr = float(p["rally_ret"])
    ma = int(p["trend_ma"]); hold = int(p["hold_bars"])
    tp = float(p["tp"]); sl = float(p["sl"]); min_qv = float(p["min_qv"])
    min_bars = int(p["min_bars"])
    frac = float(p["frac"]); lev = float(p["lev"]); start = str(p["trade_start"])
    # ── 风控开关（默认全关 ⇒ 与定稿读数逐位一致）──
    sl_atr = float(p.get("sl_atr", 0.0))            # >0：止损 = entry*(1+sl_atr*ATR20%)（波动自适应）
    lev_hi = float(p.get("lev_hi", 0.0))            # >1：qv20 >= lev_hi_qv 用该杠杆
    lev_hi_qv = float(p.get("lev_hi_qv", 5.0e8))
    vol_scale = int(p.get("vol_scale", 0))          # 1：frac 按 ATR20%/120 日中位 缩放
    vol_clip = float(p.get("vol_clip", 0.6))
    vol_cap = (1.0 / vol_clip) if vol_clip > 0 else 1.0
    max_per_day = int(p.get("max_per_day", 0)) or 999999
    qv_m1 = int(p.get("qv_win", 20)) - 1
    bpd = float(p.get("bars_per_day", 1.0)) or 1.0
    atr_m1 = int(p.get("atr_base_win", 120)) - 1
    return dict(ma_m1=ma - 1, rw=rw, thr=thr, hold=hold, tp=tp, sl=sl,
               sl_atr=sl_atr, min_qv=min_qv, min_bars=min_bars, max_per_day=max_per_day,
               vol_scale=vol_scale, vol_clip=vol_clip, vol_cap=vol_cap,
               qv_m1=qv_m1, atr_m1=atr_m1, bpd=bpd,
               lev_hi=lev_hi, lev_hi_qv=lev_hi_qv,
               start=start, frac=frac, lev=lev)


#: 覆盖 CTE（`b → f1 → f2 → g → … → path → ex → span → cover`）。
#: 🔴 这是**事件/进场价/出场价/span 并集**的唯一实现 —— 信号 SQL 与出场状态 SQL 都从这里拼，
#:    不许在 Python 里另写一套（两套语义必然漂移）。
_COVER_CTE_SQL = """
    WITH b AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM bars
    ), f1 AS (
      SELECT ts_code, time, open, close, rn, amount,
             (high - low) / NULLIF(close, 0.0) AS tr1,
             avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN {ma_m1} PRECEDING AND CURRENT ROW) AS ma_t,
             close / lag(close, {rw}) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
             count(*) OVER (PARTITION BY ts_code) AS n_bars,
             avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                    ROWS BETWEEN {qv_m1} PRECEDING AND CURRENT ROW) * {bpd} AS qv20
      FROM b
    ), f2 AS (
      SELECT ts_code, time, open, close, rn, amount, ma_t, ret5, n_bars, qv20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS atr20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN {atr_m1} PRECEDING AND CURRENT ROW) AS atr_base
      FROM f1
    ), g AS (
      SELECT ts_code, time, open, close, rn, amount, qv20, atr20, atr_base, ma_t, ret5, n_bars,
             CASE WHEN ret5 >= {thr} AND close < ma_t AND qv20 >= {min_qv} AND rn >= {min_bars} THEN 1 ELSE 0 END AS trig
      FROM f2
      WHERE ma_t IS NOT NULL AND ret5 IS NOT NULL AND qv20 IS NOT NULL
    ), ent AS (
      SELECT g.ts_code, g.rn AS ev_rn, g.ret5 AS ev_ret5,
             n.open AS entry_px, n.atr20 AS entry_atr,
             row_number() OVER (PARTITION BY CAST(g.time AS DATE) ORDER BY g.ret5 DESC, g.ts_code) AS day_rank
      FROM g JOIN g AS n ON n.ts_code = g.ts_code AND n.rn = g.rn + 1
      WHERE g.trig = 1
    ), ent2 AS (
      SELECT ts_code, ev_rn, ev_ret5, entry_px, entry_atr
      FROM ent WHERE day_rank <= {max_per_day}
    ), path AS (
      SELECT e.ts_code, e.ev_rn, e.entry_px, e.entry_atr, p.rn, p.close
      FROM ent2 e JOIN g p ON p.ts_code = e.ts_code AND p.rn BETWEEN e.ev_rn + 1 AND e.ev_rn + {hold}
    ), ex AS (
      SELECT ts_code, ev_rn, min(rn) AS exit_rn
      FROM path
      WHERE ({tp} > 0 AND close <= entry_px * (1.0 - {tp}))
         OR ({sl_atr} <= 0 AND {sl} > 0 AND close >= entry_px * (1.0 + {sl}))
         OR ({sl_atr} > 0 AND close >= entry_px * (1.0 + {sl_atr} * coalesce(entry_atr, 0.0)))
      GROUP BY ts_code, ev_rn
    ), span AS (
      SELECT e.ts_code, e.ev_rn, e.ev_ret5,
             least(coalesce(x.exit_rn, e.ev_rn + {hold}), e.ev_rn + {hold}) AS end_rn
      FROM ent2 e LEFT JOIN ex x ON x.ts_code = e.ts_code AND x.ev_rn = e.ev_rn
    ), cover AS (
      SELECT s.ts_code, p.rn, max(s.ev_ret5) AS ev_ret5
      FROM span s JOIN g p ON p.ts_code = s.ts_code AND p.rn >= s.ev_rn AND p.rn < s.end_rn
      GROUP BY s.ts_code, p.rn
    )
    """

#: 信号尾段（`cover` 之后的部分）。与 `_COVER_CTE_SQL` 直接拼接，
#: 拼出来的字符串与原版 `_signal_sql()` **逐字节一致**（改动前已存基线）。
_SIGNAL_TAIL_SQL = """SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '{start}' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           CASE WHEN {vol_scale} > 0 AND c.rn IS NOT NULL
                THEN {frac} * least(greatest(g.atr_base / NULLIF(g.atr20, 0.0), {vol_clip}), {vol_cap})
                ELSE {frac} END AS frac,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           CASE WHEN {lev_hi} > 1.0 AND g.qv20 >= {lev_hi_qv} THEN {lev_hi} ELSE {lev} END AS leverage
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    ORDER BY g.time, g.ts_code
    """


#: 出场状态尾段（接在 `_COVER_CTE_SQL` 之后）—— **真实出场点**，与信号 SQL 同一份 span 定义。
#:
#: 输出一行/标的（只给「最新 bar 上仍有存活 span」的标的，即当前持仓中）：
#:   * `alive_spans`   —— 覆盖最新 bar 的存活 span 个数（= 连续触发了几次、并集叠了几层）
#:   * `tp_px_min/max` —— 存活 span 的止盈价位（做空 tp_px = entry*(1−tp)，做多 = entry*(1+tp)）。
#:       🔴 取哪个由**方向**决定：要「跌破该价 ⇒ **整仓**平掉」的那个保证价，做空取 **min**
#:       （价格跌破所有存活段的止盈线才会全部离场 ⇒ signal 翻 0 ⇒ 次根开盘平仓），做多取 **max**；
#:       另一头（做空 max）只是「最先被跌破、只平掉部分存活段」的价位，只能当提示。
#:       `tp` 未开（≤0）⇒ NULL。
#:   * `sl_px_min/max` —— 存活 span 的止损价位（做空 = entry*(1+sl)）：最近的那条 = 做空取 min / 做多取 max
#:   * `cover_end_rn`  —— 覆盖终点（= max(end_rn)，不走止盈时的最后期限；span 并集的性质）
#:   * `bars_to_cover_end` —— 从最新 bar 到覆盖终点还有几根（**精确**，rn 差）
#: 时间列交给调用方换算（`last_bar` 之后、尚未产生的 bar 在 `g` 里不存在，SQL 不编时间）。
_EXIT_STATE_TAIL_SQL = """, spanx AS (
      SELECT s.ts_code, s.ev_rn, s.end_rn, e.entry_px,
             e.entry_px * (1.0 - {tp}) AS tp_px,
             CASE WHEN {sl_atr} > 0
                  THEN e.entry_px * (1.0 + {sl_atr} * coalesce(e.entry_atr, 0.0))
                  ELSE e.entry_px * (1.0 + {sl}) END AS sl_px
      FROM span s JOIN ent2 e ON e.ts_code = s.ts_code AND e.ev_rn = s.ev_rn
    ), last_bar AS (
      SELECT ts_code, max(rn) AS last_rn FROM g GROUP BY ts_code
    ), alive AS (
      SELECT x.ts_code, x.ev_rn, x.end_rn, x.entry_px, x.tp_px, x.sl_px
      FROM spanx x JOIN last_bar l ON l.ts_code = x.ts_code
      WHERE x.ev_rn <= l.last_rn AND x.end_rn > l.last_rn
    ), agg AS (
      SELECT a.ts_code,
             count(*) AS alive_spans,
             max(a.end_rn) AS cover_end_rn,
             min(a.ev_rn) AS first_ev_rn,
             count(DISTINCT a.entry_px) AS distinct_entries,
             CASE WHEN {tp} > 0 THEN max(a.tp_px) END AS tp_px_max,
             CASE WHEN {tp} > 0 THEN min(a.tp_px) END AS tp_px_min,
             min(a.sl_px) AS sl_px_min,
             max(a.sl_px) AS sl_px_max
      FROM alive a
      GROUP BY a.ts_code
    )
    SELECT a.ts_code, l.last_rn, gb.time AS last_bar, a.alive_spans,
           a.cover_end_rn, a.first_ev_rn, a.distinct_entries,
           CAST(a.cover_end_rn - l.last_rn AS INTEGER) AS bars_to_cover_end,
           a.tp_px_min, a.tp_px_max, a.sl_px_min, a.sl_px_max
    FROM agg a
    JOIN last_bar l ON l.ts_code = a.ts_code
    JOIN g gb ON gb.ts_code = a.ts_code AND gb.rn = l.last_rn
    ORDER BY a.ts_code
    """


def exit_state_sql(p):
    """出场状态 SQL：在**信号 SQL 的同一份 CTE** 上多 select 一层（真实出场点）。

    调用方（监控）把引擎本轮用的 bars 注册成表 `bars` 后执行即可 ——
    `bars` 的列与引擎 `bars_magic.parquet` 一致（`ts_code,time,open,high,low,close,vol,amount`）。
    """
    c = _sql_consts(p)
    return (_COVER_CTE_SQL.format(**c).rstrip("\n ")
            + "\n" + _EXIT_STATE_TAIL_SQL.format(**c))


def exit_state(bars, params, runner=None):
    """**可选钩子**：给定 bars（引擎本轮同一份）→ 真实出场点（一行/标的）。

    监控（`apps\\live_crypto\\monitor.py::_exit_state_block`）在用；**引擎不调用**，
    所以它不是决策列、不影响回测。返回列见 `_EXIT_STATE_TAIL_SQL` 的注释。

    🔴 为什么用 SQL 而不是 pandas：span/cover 只有一份实现（`_COVER_CTE_SQL`），
    在 pandas 里再写一遍必然与信号 SQL 漂移。
    🔴 为什么签名里要 `runner`：策略文件**运行期必须零 import**（门禁「策略契约」④ 策略自包含，
    老板 2026-11-02 硬约束：部署时不带第三方包）。所以 SQL 的执行交给调用方注入的
    `runner(sql, bars) -> DataFrame`；不给 runner ⇒ 直接抛（fail-closed，绝不返回编造值）。
    """
    if runner is None:
        raise RuntimeError(
            "exit_state() 需要调用方注入 runner(sql, bars) -> DataFrame"
            "（策略文件禁止 import 第三方库，见门禁「策略契约」④ 策略自包含）"
        )
    return runner(exit_state_sql(params), bars)



def signals(ctx):
    return ctx.sql_signal(_signal_sql(CONFIG["params"]))
