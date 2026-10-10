# -*- coding: utf-8 -*-
"""ETF 长周期动量策略（2026-10-10 新建）——**为长周期因子专门设计的骨架**。

为什么不能照搬 etf_rotation / etf_multifactor 的骨架：
  原骨架（周频调仓 + top2 集中 + MA5 止损 + 沪深300 MA30 闸门）是为**短周期轮动**设计的：
    · 周频换手 ⇒ 对 12 个月动量是纯成本（信号本身月级才变化）
    · MA5 止损 ⇒ 用短期噪声打断长周期持仓，与"让趋势跑"直接冲突
    · top2 集中 ⇒ 短周期抓最头部的做法；长周期动量 IC 宽度大、需要分散才吃得到
    · 两遍 manage 路径 ⇒ 信号下跌沿不自动卖（managed.py L593）⇒ "掉出 topN 就卖"根本不会发生
  本骨架按长周期因子的性质重设计：
    · **月度调仓**（reb_freq=month），低频换手
    · **单遍路径**（不定义 manage）⇒ 信号 1→0 才真正卖出 = 掉出 topN / 闸门关 即卖（真再平衡）
    · **自身趋势闸门（TSMOM）**：只买自身 12 个月动量为正的 ETF（Moskowitz-Ooi-Pedersen 式时序动量）
    · **指数闸门可选**（沪深300 MA30/MA60），比原骨架更慢
    · **分散持仓**（top_n=5 默认，等权）
    · **无短周期止损**（stop_type=none 默认）；若要止损用 MA20 且带最短持有期（min_hold_days）防 T+1

因子（宽池 etf_liquid 严格门筛出，2026-10-10）：
  umd12_1（12-1 动量）t=3.78/3.42 两窗 confirmed_alive ｜ mom250（1 年）t=3.69/3.11 ｜ trendq（趋势质量）t=5.14/2.52
  ⇒ 默认打分 = z(umd12_1) + 0.5*z(mom250)（长周期骨架）

数据：bars="etf"（后复权信号/原始价撮合）+ 真时点池（universe_mode="daily"）。
"""

CONFIG = {
    "name": "etf_momentum",
    "freq": "day",
    "universe": ["pool:etf_liquid"],
    "universe_mode": "daily",
    "fin_sql": "etf_mf.sql",
    "period": ["20200101", "20261009"],
    "bars_start": "20180101",
    "params": {
        # ── 打分权重（横截面 rank z，等权复合）──
        "w_umd12_1": 1.0,             # 12-1 动量（两窗 confirmed_alive）
        "w_mom250": 0.5,              # 1 年动量
        "w_trendq": 0.0,              # 趋势质量（可开）
        "w_mom20": 0.0,
        "w_accel": 0.0,
        # ── 骨架 ──
        "reb_freq": "month",          # month | week（长周期因子用 month）
        "top_n": 5,
        # A1 组合层（2026-10-10 从因子系统搬来）：尾部剔除比例 —— 剔除分数最高的 ceil(n*p) 名
        # 依据：宽池 bench 实测 tail_cut 0.2 使年化 5.66%->6.98%、MDD 36.3%->31.7%（动量崩溃在极端头部）
        "tail_cut": 0.0,                   # 分散持仓（长周期动量需要宽度）
        "pct_per_position": 0.2,
        "max_positions": 5,
        "tsmom_gate": True,           # 自身 12 个月动量 > 0 才买（时序动量闸门）
        "enable_market_gate": False,  # 指数闸门默认关（先看纯 TSMOM）
        "gate_mode": "ma60",
        "stop_type": "none",          # none | ma20（长周期不用短周期止损）
        "min_hold_days": 5,           # 止损最短持有期（防同日买卖撞 T+1）
        "min_amount": 1e7,
        "min_candidates": 10,
        "require_member": True,
    },
}

REQUIRES = {
    "bars": "etf",
    "fields": ["close", "ma5", "ma20", "mom20", "mom60", "mom250", "umd12_1", "amtchg",
               "trendq", "amt60", "amount", "gate_ok", "gate_ok_20", "gate_ok_60"],
    "warmup_bars": 260,
}


def signals(ctx):
    p = CONFIG["params"]
    top_n = int(p["top_n"])
    min_cand = int(p.get("min_candidates", 1))
    amt = float(p.get("min_amount", 0) or 0)
    member_filter = "b.in_universe" if p.get("require_member", True) else "TRUE"
    need = []
    if float(p.get("w_umd12_1", 0)):
        need.append("s.umd12_1 IS NOT NULL")
    if float(p.get("w_mom250", 0)):
        need.append("s.mom250 IS NOT NULL")
    if float(p.get("w_trendq", 0)):
        need.append("s.trendq IS NOT NULL")
    if float(p.get("w_mom20", 0)):
        need.append("s.mom20 IS NOT NULL")
    if float(p.get("w_accel", 0)):
        need.append("s.accel IS NOT NULL")
    need_filter = ("AND " + " AND ".join(need)) if need else ""
    # 自身趋势闸门（TSMOM）：12 个月动量为正
    tsmom = "AND s.mom250 > 0" if p.get("tsmom_gate", True) else ""
    _g = {"ma20": "gate_ok_20", "ma30": "gate_ok", "ma60": "gate_ok_60"}.get(str(p.get("gate_mode", "ma60")), "gate_ok")
    gate_cond = ("AND coalesce(g." + _g + ", FALSE)") if p.get("enable_market_gate", False) else ""
    _freq = "week" if str(p.get("reb_freq", "month")).lower() == "week" else "month"
    mh = int(p.get("min_hold_days", 5))
    tc = float(p.get("tail_cut", 0.0) or 0.0)
    if not (0.0 <= tc <= 0.5):
        raise ValueError("bad_args: tail_cut 必须在 [0, 0.5]")
    _stop_col = {"ma20": "ma20", "ma5": "ma5"}.get(str(p.get("stop_type", "none")).lower())
    stop_expr = ("(s.run_day <= " + str(mh) + " OR s." + _stop_col + " IS NULL OR s.close >= s." + _stop_col + ")") if _stop_col else "TRUE"

    score = " + ".join([
        f"{float(p.get('w_umd12_1', 0)):.4f} * z_umd12_1",
        f"{float(p.get('w_mom250', 0)):.4f} * z_mom250",
        f"{float(p.get('w_trendq', 0)):.4f} * z_trendq",
        f"{float(p.get('w_mom20', 0)):.4f} * z_mom20",
        f"{float(p.get('w_accel', 0)):.4f} * z_accel",
    ])

    q = f"""
    WITH src AS (
      SELECT b.ts_code, b.time, b.close, b.amount, b.in_universe,
             i.ma5, i.ma20, i.mom20, i.mom60, i.mom250, i.umd12_1, i.amtchg, i.trendq, i.amt60,
             i.accel, i.gate_ok, i.gate_ok_20, i.gate_ok_60
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
      WHERE {member_filter}
    ),
    days AS (SELECT DISTINCT time FROM src),
    gates AS (SELECT DISTINCT time, gate_ok, gate_ok_20, gate_ok_60 FROM src),
    reb AS (SELECT date_trunc('{_freq}', time) AS wk, max(time) AS rd FROM days GROUP BY 1),
    reb2 AS (SELECT rd, lead(rd) OVER (ORDER BY rd) AS next_rd FROM reb),
    cand AS (
      SELECT r.rd, s.ts_code, s.mom20, s.mom60, s.mom250, s.umd12_1, s.trendq, s.accel, s.amt60
      FROM reb2 r
      JOIN src s ON s.time = r.rd
      LEFT JOIN gates g ON g.time = r.rd
      WHERE s.ma20 IS NOT NULL {need_filter} {tsmom} {gate_cond}
        AND (s.amount IS NULL OR s.amount >= {amt})
    ),
    zz AS (SELECT c.*, count(*) OVER (PARTITION BY rd) AS n FROM cand c),
    z AS (
      SELECT rd, ts_code, n,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY umd12_1) - 1) / greatest(n - 1, 1) - 1 AS z_umd12_1,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom250) - 1) / greatest(n - 1, 1) - 1 AS z_mom250,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY trendq) - 1) / greatest(n - 1, 1) - 1 AS z_trendq,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY mom20) - 1) / greatest(n - 1, 1) - 1 AS z_mom20,
             2.0 * (rank() OVER (PARTITION BY rd ORDER BY accel) - 1) / greatest(n - 1, 1) - 1 AS z_accel
      FROM zz
    ),
    sc AS (SELECT rd, ts_code, ({score}) AS score, n FROM z),
    pick AS (
      SELECT rd, ts_code, score FROM (
        SELECT rd, ts_code, score, row_number() OVER (PARTITION BY rd ORDER BY score DESC, ts_code) AS rk, n
        FROM sc WHERE n >= {min_cand}
      ) WHERE rk > CAST(ceil(n * {tc}) AS BIGINT) AND rk <= CAST(ceil(n * {tc}) AS BIGINT) + {top_n}
    ),
    eff AS (
      SELECT t.ts_code, t.rd,
             coalesce((SELECT min(r2.rd) FROM reb2 r2 WHERE r2.rd > t.rd), DATE '2099-12-31') AS rd_next
      FROM pick t
    ),
    tg AS (
      SELECT s.ts_code, s.time, (e.ts_code IS NOT NULL) AS tg
      FROM src s
      LEFT JOIN eff e ON e.ts_code = s.ts_code AND s.time >= e.rd AND s.time < e.rd_next
    ),
    t2 AS (
      SELECT ts_code, time, tg,
             sum(CASE WHEN tg THEN 0 ELSE 1 END) OVER (PARTITION BY ts_code ORDER BY time) AS run_id
      FROM tg
    ),
    t3 AS (
      SELECT t2.ts_code, t2.time, t2.tg,
             row_number() OVER (PARTITION BY t2.ts_code, t2.run_id ORDER BY t2.time) AS run_day
      FROM t2
    )
    SELECT s.ts_code, s.time,
           (s.tg AND {stop_expr})::INT AS signal
    FROM t3 s
    ORDER BY s.ts_code, s.time
    """
    return ctx.sql_signal(q)
