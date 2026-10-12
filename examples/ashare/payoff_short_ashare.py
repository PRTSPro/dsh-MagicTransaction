# -*- coding: utf-8 -*-
r"""A股 · 极致盈亏比短持有策略（payoff_short_ashare，2026-10-11）

目标（用户口径）：**盈亏比最大化** —— 回撤/收益不作约束，用途 = 信号补充；池可换；
持仓 <= 1 周（沿用首轮约束）。首轮名 csi800_payoff_short.py，第二轮按新目标改名换池。

真引擎实测（2022-01-04~2026-09-30，capital=1e6 五件套变体）：
  逐笔盈亏比 3.515（净 3.141）/ 胜率 25.0% / 平均盈利 +4.43% / 平均亏损 -1.26% /
  利润因子 1.170 / 逐笔毛期望 +16.1bp（净 +4.1bp）/ 全期 +5.16% / 回撤 -7.87% / n=941。
  两子窗盈亏比 3.491（2022-24）/ 3.555（2025-26）⇒ 盈亏比是结构性属性。
⚠️ 期望不显著（SE ±11.6bp，t≈1.4；子窗 B 净口径 -6.4bp）⇒ 高盈亏比是「把止损收到成本价」
   机械换来的，不是 alpha。正本：报告\回测\payoff_short_ashare\NOTES.md。

=== 因子（选股）===
复合因子 = z(alpha101_040) 与 z(gtja191_005) 的截面均值（两个都是本仓 zoo 因子，已过金标对拍）：
  apv  = (-1) * rank(ts_std(high,10)) * ts_corr(high, vol, 10)          # Alpha101 #40
  g005 = (-1) * ts_max(ts_corr(ts_rank(vol,5), ts_rank(high,5), 5), 3)  # 国泰君安 191 #5
落地实现对拍（工作区\_17_sql_parity.py）：ind 视图 vs alpha 引擎 —— apv Spearman 0.9999987、
g005 0.9999333、复合 0.9999978，top12 名单 Jaccard 0.9985（逐日，1142~1143 日）。

=== 出场（manage）===
🔴 **保本止损**（stop_loss = 0.0）：入场后任一交易日**收盘 <= 入场价** ⇒ 当日收盘卖出；
到期：持有满 hold_days 个交易日收盘卖出。**不设止盈、不设移动止损**（均实测压低盈亏比）。
卖出决策落在触发日收盘（sell_fill=close），T+1 由引擎保证（入场当日不卖）。

=== 盈亏比前沿（全部真引擎，勿凭直觉）===
止损档：None→1.31 / -3%→1.44 / -2%→1.60 / -1%→2.05 / -0.5%→2.43 / **0%→3.09（见顶）** / +0.1%→2.91
池：csi_a500 3.44 > **csi300 3.32** > csi800 3.09 > csi500 3.05 > csi1000 2.84 > all_listed/mainboard ~2.95
波动率上界：2.0~3.0% 是平台（3.32~3.52）；持有期：1日 1.33 → 5日 3.52（**5 日已顶到 1 周上限**）
🔴 盘中 5min touch 止损**反而更差**（3.09→2.28）：破位 57.8% 来自隔夜跳空、不可挽回，
   分钟级只救盘中那部分却把赢单提前砍掉 ⇒ use_intraday 缺省 False。

=== 复现五件套（官方口径变体）===
fill_mode=next_open / sell_fill=close / defer_max=3 / **capital=1e6** / converge=4。
capital 放大到 1e6 是**组合型策略的官方口径变体**（>=5 只持仓；1e5 下单笔会因「一手」门槛对高价股拒单）。
"""
CONFIG = {
    "name": "payoff_short_ashare",
    "freq": "day",
    # 池实测（盈亏比，2026-10-11 真引擎同参扫描）：csi_a500 3.44（窗口仅 2024-12 起）>
    # **csi300 3.32** > csi800 3.09 > csi500 3.05 > csi1000 2.84 > all_listed/mainboard ~2.95
    # （且后两者期望为负）⇒ 取 **csi300_pit**（大盘股"首次破位收盘"更浅 ⇒ 亏损更小）。
    "universe": ["pool:csi800_pit"],      # 中证800 真时点成分（原始要求；实测盈亏比对池不敏感，见 NOTES §二）
    "universe_mode": "daily",             # 逐日成分：数据源期物化 bars.in_universe
    "fin_sql": "csi800_payoff_ind.sql",   # lake 直连必需：复合因子 + 价量列
    "period": ["20220104", "20260930"],
    "bars_start": "20211201",             # 预热：复合因子最长窗 13 根 + 前收（涨跌停基准）
    "params": {
        # ---- 选股 ----
        "top_k": 5,                # 每日按复合分取前 K 名（黏性状态；只有上升沿产生买入）
        "amt_min": 3.0e7,          # 成交额下限（元）
        "exclude_star": True,      # 排除科创板 688/689（20% 涨跌幅 + 一手门槛高）
        "rank_key": "zs60",         # 🔴 缺省 = qlib158_std60（60 日波动）—— 全库 240 因子里
                                   # 唯一"因子本身"就给出高盈亏比的：无闸门无止损 1.626、
                                   # 加闸门 1.682（对照：复合因子无闸门 1.147 / 加闸门 1.310）
                                   # 备选 alpha_score（复合因子，笔数 4x、逐笔期望低 3.5x）
        "vol_max": None,           # 20 日已实现波动上限（None=不过滤）。⚠️ 第三轮实测：
                                   # 波动过滤只在"机械止损"口径下抬盈亏比，代价是期望被吃掉
                                   # （csi300+vol2% 毛期望 -4.2bp）⇒ 真 alpha 口径下缺省关
        "vol_min": None,           # 20 日已实现波动下限
        # ---- 制度闸门（池成分等权指数 vs 均线；只用 <= 当日的数据）----
        "gate": "ma20_60",         # none / ma20 / ma60 / ma20_60
        "gate_fast": 20,
        "gate_slow": 60,
        # ---- 出场 ----
        "hold_days": 5,            # 最长持有交易日（<= 1 周）
        "stop_loss": None,         # ⚠️ 缺省**不设机械止损**：第三轮归因实测证明盈亏比与 alpha 正交
                                   # （机械止损能把盈亏比 1.33→3.52，但那不是 alpha；见 NOTES §一）
                                   # 保留旋钮供"盈亏比优先"档使用：None→1.31 / -3%→1.44 /
                                   # -1%→2.05 / -0.5%→2.43 / 0%→3.09
        "take_profit": None,       # 止盈（会压低盈亏比，缺省关）
        "trail_arm": None,         # 移动止损启动门槛（盈利达到该值后才启用）
        "trail_pct": None,         # 移动止损：自峰值回撤该比例即出
        "breakeven_arm": None,     # 保本抬损门槛（盈利达到该值后止损抬到成本价）
        "exit_alpha_floor": None,  # alpha 驱动出场：alpha_score 跌破该值即出（None = 关）
        "use_intraday": False,     # True=盘中 5min touch 止损（需 bars_intraday）；False=日线收盘确认
                                   # ⚠️ 实测：盘中 touch 盈亏比 2.28 **低于**日线保本止损 3.09
                                   # （赢单被盘中回撤打断：avg_win 5.93%→3.12%），故缺省关
        "retry_days": 9,           # 跌停卖不出时的重试决策数（引擎顺延窗之外再兜一层）
        # ---- 仓位 ----
        "max_positions": 15,
        "pct_per_position": 0.10,   # 资金效率旋钮（真引擎扫描：0.0667→收益+16.1%/夏普0.518、
                                    # 0.10→+21.2%/0.523、0.15→+23.9%/0.488、0.20→+24.6%/0.459、
                                    # 0.30→+13.5%/0.276）⇒ 取夏普最优档；逐笔盈亏比不受影响（均 1.437）
    },
}

REQUIRES = {
    # 直连模式下校的是 **ind 视图列**（fin_sql/csi800_payoff_ind.sql）；
    # manage 的 ctx.code_bars() 只 SELECT 本清单 ⇒ 用到的价列必须声明。
    "fields": ["open", "high", "low", "close", "alpha_score", "zs60"],
    "warmup_bars": 14,
}


def signals(ctx):
    """选股信号：逐日在中证800 成员内按复合因子 alpha_score 降序取前 top_k。

    - 输出的是**状态**（rk <= top_k），runner 只取 0->1 上升沿 => 每只票在一个"上榜期"内只买一次；
      出场完全交给 manage（有 manage 时信号下跌沿不自动卖，见 managed.merge）。
    - prio = -alpha_score：同刻多买单按因子分优先占用槽位（引擎 prio 升序先执行）。
    - ⚠ 成分过滤只作用于**入场条件**（铁律 10）：src 保留全物化码、不按 in_universe 删行，
      否则标的掉出池后信号序列出现空洞、卖出边沿 1->0 不再产生。
    - rank 在 ind 视图里对**全物化码**逐日计算（与 alpha 引擎同口径），
      这里再用 CASE WHEN in_universe 把非成员排到末尾 => "成员内前 top_k"。
    """
    p = CONFIG["params"]
    k = int(p["top_k"])
    amt = float(p["amt_min"])
    board = (" AND substr(ts_code,1,3) NOT IN ('688','689')"
             if p.get("exclude_star", True) else "")
    # 波动率过滤（盈亏比用）：低波动票的"首次破位收盘"更浅 ⇒ 亏损更小 ⇒ 盈亏比更高。
    # 排序键：alpha_score（复合因子，缺省）/ zs60（qlib158_std60 = 60 日波动，盈亏比最高）
    rank_key = "zs60" if p.get("rank_key") == "zs60" else "alpha_score"
    volfilt = ""
    if p.get("vol_max") is not None:
        volfilt += f" AND vol20 <= {float(p['vol_max'])}"
    if p.get("vol_min") is not None:
        volfilt += f" AND vol20 >= {float(p['vol_min'])}"
    gate = str(p.get("gate", "none"))
    gf, gs = int(p.get("gate_fast", 20)), int(p.get("gate_slow", 60))
    if gate == "none":
        gate_sql = "TRUE"
    elif gate == "ma20":
        gate_sql = f"(g.n{gs} >= {gf} AND g.lvl > g.ma{gf})"
    elif gate == "ma60":
        gate_sql = f"(g.n{gs} >= {gs} AND g.lvl > g.ma{gs})"
    elif gate == "ma20_60":
        gate_sql = f"(g.n{gs} >= {gs} AND g.lvl > g.ma{gf} AND g.lvl > g.ma{gs})"
    else:
        raise ValueError(f"未知 gate={gate!r}（none/ma20/ma60/ma20_60）")
    q = f"""
    WITH bb AS (
      SELECT b.ts_code, b.time, b.in_universe, b.amount, b.close, i.alpha_score, i.zs60,
             lag(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time) AS pc
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
    ), bb1 AS (
      -- 窗口函数不能嵌套 ⇒ 逐层算：先日收益，再 20 日已实现波动（盈亏比过滤用）
      SELECT *, CASE WHEN in_universe AND pc > 0 THEN close / pc - 1.0 END AS r1 FROM bb
    ), bb2 AS (
      SELECT *, stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time
                                      ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vol20
      FROM bb1
    ), dr AS (
      -- 逐日「当日成分等权收益」（只用当日及之前的数据，无前视）
      SELECT time, avg(r1) AS r FROM bb2 GROUP BY time
    ), nav AS (
      SELECT time, exp(sum(ln(greatest(1.0 + coalesce(r, 0.0), 0.05))) OVER (ORDER BY time)) AS lvl
      FROM dr
    ), g AS (
      SELECT time, lvl,
             avg(lvl) OVER (ORDER BY time ROWS BETWEEN {gf - 1} PRECEDING AND CURRENT ROW) AS ma{gf},
             avg(lvl) OVER (ORDER BY time ROWS BETWEEN {gs - 1} PRECEDING AND CURRENT ROW) AS ma{gs},
             count(*) OVER (ORDER BY time ROWS BETWEEN {gs - 1} PRECEDING AND CURRENT ROW) AS n{gs}
      FROM nav
    ), s AS (
      SELECT bb2.ts_code, bb2.time, bb2.in_universe, bb2.amount, bb2.alpha_score, bb2.vol20,
             bb2.zs60, {gate_sql} AS gate_on
      FROM bb2 JOIN g ON g.time = bb2.time
    ), r AS (
      -- 排序键：只有**通过全部入场条件**的行参与名次；其余给 NULL 排到最后。
      SELECT *, CASE WHEN in_universe AND isfinite({rank_key}) AND amount >= {amt}
                       AND gate_on{volfilt}{board} THEN {rank_key} END AS sc
      FROM s
    ), k AS (
      -- 🔴 必须用 isfinite（不是 IS NOT NULL）：DuckDB 里 NaN 既不是 NULL、又比任何数都大，
      --    DESC 排序会把 NaN 排在**最前**（NULLS LAST 只兜 NULL）⇒ 首版实测每天买入的
      --    都是"因子未定义"的 12 只票（000001/000301/… 按代码序），全期 -57%、最大回撤 59.5%。
      SELECT *, row_number() OVER (PARTITION BY time ORDER BY sc DESC NULLS LAST, ts_code) AS rk
      FROM r
    )
    SELECT ts_code, time, (rk <= {k})::INT AS signal,
           (-{rank_key})::DOUBLE AS prio
    FROM k
    ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)


def _plan_anchor(ctx, code, entry_date, entry_price, p):
    """锚点前瞻：从入场日起推演「止损 / 到期」出场日（含跌停重试窗）。

    与 b2_lowvol._plan_anchor 同构、规则更简（止损 + 到期，无止盈/追踪/部分止盈）。
    价格口径：anchors().price 与 code_bars().close **同为后复权**（契约 §5 的两套口径），
    比值运算不受影响；绝对量运算才需换算。
    返回 exit_dates（触发日 + 重试窗）与 block 窗；None = 窗口内不触发（持有至今 / 数据不足）。
    """
    bars = ctx.code_bars(code)               # 零拷贝单标的切片
    if len(bars) == 0:
        return None
    b = bars.sort_values("t").reset_index(drop=True)
    idx = b.index[b["t"] >= entry_date]
    if len(idx) == 0:
        return None
    b = b.loc[idx[0]:].reset_index(drop=True)
    if len(b) < 2:
        return None
    entry = float(entry_price)
    if entry <= 0:
        return None
    sl = p.get("stop_loss")                  # 固定止损（相对入场价，负数）
    tp = p.get("take_profit")                # 止盈（相对入场价，正数）
    hd = int(p["hold_days"])
    arm = p.get("trail_arm")                 # 盈利达到该值后才启动移动止损
    tpc = p.get("trail_pct")                 # 移动止损：从**峰值**回撤该比例即出
    be = p.get("breakeven_arm")              # 盈利达到该值后把止损抬到成本价
    # **alpha 驱动出场**（2026-10-11 第三轮）：复合因子是截面 z 均值 ⇒ alpha_score 是可直接
    # 比较的强度刻度；跌破 floor 视为"该 alpha 已不支持继续持有"⇒ 次日收盘卖出。
    # 这不是机械止损（不看价格盈亏），而是**信号衰减退出**，故盈亏比可归因给 alpha。
    af = p.get("exit_alpha_floor")
    has_a = af is not None and "alpha_score" in b.columns
    stop = entry * (1.0 + float(sl)) if sl is not None else None
    peak = entry
    exit_i, reason = None, "持有中"
    for i in range(1, len(b)):               # i=0 是入场日：T+1，当日不可卖
        close = float(b.loc[i, "close"])
        pnl = close / entry - 1.0
        # ---- 逐 bar 次序（无前视）：先判止盈 → 再判止损（用**上一根**更新出的 stop）→
        #      再用本根收盘更新峰值/抬损（供下一根用）→ 最后判到期 ----
        if tp is not None and pnl >= float(tp):
            exit_i, reason = i, f"止盈 {pnl * 100:+.1f}%"
            break
        if stop is not None and close <= stop:
            exit_i, reason = i, f"止损 {pnl * 100:+.1f}%"
            break
        if close > peak:
            peak = close
        if be is not None and pnl >= float(be):
            stop = max(stop, entry) if stop is not None else entry
        if tpc is not None and arm is not None and pnl >= float(arm):
            lvl = peak * (1.0 - float(tpc))
            stop = max(stop, lvl) if stop is not None else lvl
        if has_a:
            a = float(b.loc[i, "alpha_score"])
            if not (a == a) or a < float(af):     # NaN 或跌破阈值 ⇒ alpha 已不支持
                exit_i, reason = i, f"alpha衰减 {a:+.2f}"
                break
        if i >= hd:
            exit_i, reason = i, f"到期 {pnl * 100:+.1f}%"
            break
    if exit_i is None:
        return None
    n_retry = max(int(p.get("retry_days", 0)), 0)
    exit_dates = [str(b.loc[j, "t"]) for j in range(exit_i, min(exit_i + 1 + n_retry, len(b)))]
    return {"exit_dates": exit_dates, "reason": reason,
            "block_from": str(b.loc[1, "t"]), "block_to": exit_dates[-1]}


def _plan_anchor_min(ctx, code, entry_date, entry_price, p, m):
    """分钟版锚点前瞻：**盘中 touch 止损** + 日线收盘到期（双快照模式）。

    动机（2026-10-11 实测，工作区 _43_gap.py）：保本止损的亏损里，日线口径均值 -1.75%，
    其中 57.8% 是**隔夜跳空直接在开盘破位**（不可挽回）、其余 42.2% 是盘中滑落 ——
    后者用 5min touch 可以按接近入场价成交。故把出场判定下沉到分钟桶。

    逐桶次序（无前视）：先判止盈 → 再判止损（用**上一交易日收盘**更新出的 stop）→
    收盘段再用当日收盘更新峰值/抬损（供下一日）→ 最后判到期。
    T+1：i=0 是入场日，循环从 i=1（入场次日）开始 —— 入场当日不可卖。
    成交价口径：sell_fill=close ⇒ 决策落在触发桶 ⇒ 按该 5min 桶收盘成交；
    到期决策落在 "D 15:00:00"（当日最后一桶）⇒ 按当日收盘成交。
    """
    bars = ctx.code_bars(code)
    if len(bars) == 0 or m is None or not len(m):
        return None
    b = bars.sort_values("t").reset_index(drop=True)
    idx = b.index[b["t"] >= entry_date]
    if len(idx) == 0:
        return None
    b = b.loc[idx[0]:].reset_index(drop=True)
    if len(b) < 2:
        return None
    entry = float(entry_price)
    if entry <= 0:
        return None
    sl = p.get("stop_loss")
    tp = p.get("take_profit")
    hd = int(p["hold_days"])
    arm = p.get("trail_arm")
    tpc = p.get("trail_pct")
    be = p.get("breakeven_arm")
    stop = entry * (1.0 + float(sl)) if sl is not None else None
    tp_lvl = entry * (1.0 + float(tp)) if tp is not None else None
    peak = entry
    at, reason = None, None
    for i in range(1, len(b)):               # 入场次日（T+1 解锁）起
        d = str(b.loc[i, "t"])
        seg = m.loc[m["d"] == d]
        if len(seg):
            for row in seg.itertuples(index=False):
                if tp_lvl is not None and float(row.high) >= tp_lvl:
                    at, reason = str(row.t), "止盈(盘中)"
                    break
                if stop is not None and float(row.low) <= stop:
                    at, reason = str(row.t), "止损(盘中)"
                    break
        if at is not None:
            break
        close = float(b.loc[i, "close"])
        pnl = close / entry - 1.0
        if close > peak:
            peak = close
        if be is not None and pnl >= float(be):
            stop = max(stop, entry) if stop is not None else entry
        if tpc is not None and arm is not None and pnl >= float(arm):
            lvl = peak * (1.0 - float(tpc))
            stop = max(stop, lvl) if stop is not None else lvl
        if i >= hd:
            at, reason = d + " 15:00:00", f"到期 {pnl * 100:+.1f}%"
            break
    if at is None:
        return None
    # 重试窗：跌停/停牌时按后续交易日 15:00 再挂（引擎自身 defer 窗之外的兜底）
    n_retry = max(int(p.get("retry_days", 0)), 0)
    retries = [str(b.loc[j, "t"]) + " 15:00:00"
               for j in range(i + 1, min(i + 1 + n_retry, len(b)))]
    return {"exit_ats": [at] + retries, "reason": reason,
            "block_from": str(b.loc[1, "t"]), "block_to": retries[-1] if retries else at}


def manage(ctx):
    """① 锚点出场规划（一次性；anchors 整轮不变）；② 持有期禁止加仓。

    use_intraday=True 且分钟快照可用 → 走 _plan_anchor_min（盘中 touch）；
    否则退回日线版 _plan_anchor（收盘确认）。
    """
    p = CONFIG["params"]
    if ctx.st.get("__planned__"):
        return
    ctx.st["__planned__"] = True
    m5 = ctx.intraday() if p.get("use_intraday") else None
    m5_by = {c: g for c, g in m5.groupby("ts_code")} if m5 is not None and len(m5) else None
    for a in ctx.anchors().itertuples(index=False):
        plan = None
        if m5_by is not None:
            plan = _plan_anchor_min(ctx, a.ts_code, a.date, a.price, p, m5_by.get(a.ts_code))
        if plan is None:
            plan = _plan_anchor(ctx, a.ts_code, a.date, a.price, p)
        if plan is None:
            continue
        ats = plan.get("exit_ats") or plan.get("exit_dates") or []
        for j, t in enumerate(ats):
            ctx.sell(a.ts_code, at=t, reason=plan["reason"] + ("（重试）" if j else ""))
        bf, bt = plan.get("block_from"), plan.get("block_to")
        if bf and bt and bt >= bf:
            ctx.block_entries(bf, bt, codes=[a.ts_code])

