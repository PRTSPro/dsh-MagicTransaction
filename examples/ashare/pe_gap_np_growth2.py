# -*- coding: utf-8 -*-
r"""市盈错位回归 × 连续盈利池（PE gap reversion, np_growth2）—— 直连版首个策略

由 pe_gap_reversion（csi800 静态池快照版）迁移，2026-09-28 直连改造：
  - bars="lake"：业务层现场前复权化装配（数据版本锚 = bars 最大交易日，替代快照定格）；
  - CONFIG["fin_sql"]="pe_gap_ind.sql"：PE 衍生列由财务时点事件表现算
    （口径正本 fin_point_views.sql，事件溯源 PIT——更正公告/年报晚公告/窗口起点塌缩
    三类旧口径前视已消除，对拍 工作区\策略直连改造_20260928\_01_口径对拍.py）；
  - 池：pool:np_growth2_mainboard（连续两期单季归母净利 同比>0 且 环比>0，主板，
    pit=true 真实时点区间——比旧 csi800 静态成分的时点语义更严谨）。
信号算式与旧版逐字一致（滞回状态机，见 pe_gap_reversion.py 顶部口径说明）。

已知取舍（如实声明）：
  - universe 解析为"池区间重叠并集"代码集（池区间逐日下推引擎未落地，v2 存档 §二）：
    股票跌出池后不强平，与旧版"持有中增长失效不强平"同哲学；
  - 池（双增）与买入过滤（TTM 同比>0）语义有重叠 → 信号密度低于 csi800 版，
    max_positions=10 可能不满仓（属预期，池更精）。
"""
CONFIG = {
    "name": "pe_gap_np_growth2",
    "freq": "day",
    "universe": ["pool:np_growth2_mainboard"],
    "period": ["20240116", "20260828"],
    "bars_start": "20220101",   # 装配起点：250 日分位预热（旧快照 2022-01 起导出的语义）
    "fin_sql": "pe_gap_ind.sql",
    "params": {
        "lookback": 250,     # 滚动分位窗口（交易日）
        "low_q": 0.15,       # 底部分位：diff ≤ 分位 → 买入（round1 采纳：夏普 0.665→0.849）
        "high_q": 0.90,      # 顶部分位：diff ≥ 分位 → 卖出（回归完成端）
        "max_positions": 10,
        "pct_per_position": 0.10,
        "prio_mode": "none",  # 同日多候选排序键（round3 定型 none=代码序）：pct=PE 变动率 / growth=TTM 同比 / diff=裸错位差
    },
}

REQUIRES = {
    "fields": ["pe_now", "pe_lag", "diff", "ttm_yoy"],
    "warmup_bars": 0,
}


def signals(ctx):
    """滞回状态机信号（全量化 SQL）——与 pe_gap_reversion.signals 逐字一致：
    ev=1 买入（diff 底部分位 + TTM 同比>0 + PE 有效），ev=0 卖出（diff 顶部分位），
    状态 = last_value IGNORE NULLS，0→1 边沿 buy、1→0 边沿 sell（runner）。"""
    p = CONFIG["params"]
    lb = int(p["lookback"])
    lo_q, hi_q = float(p["low_q"]), float(p["high_q"])
    # 同日多候选深度选股键（契约 v3 prio；升序=优先）——无量纲键防横截面量纲偏置
    prio_expr = {
        "none": "NULL::DOUBLE",   # 代码序（round3 定型：三种排序键均跑输代码序，默认不用 prio）
        "pct": "(pe_now - pe_lag) / NULLIF(ABS(pe_lag), 0)",
        "growth": "-ttm_yoy",
        "diff": "diff",
    }[str(p.get("prio_mode", "none"))]
    t_start = str(CONFIG["period"][0])          # 下单窗口起点（窗外信号 0，仅作分位预热）
    q = f"""
    WITH j AS (
      SELECT b.ts_code, b.time, i.pe_now, i.pe_lag, i.diff, i.ttm_yoy
      FROM bars b LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
    ), w AS (
      SELECT ts_code, time, diff, pe_now, pe_lag, ttm_yoy,
             quantile_cont(diff, {lo_q}) OVER w AS q_lo,
             quantile_cont(diff, {hi_q}) OVER w AS q_hi
      FROM j
      WINDOW w AS (PARTITION BY ts_code ORDER BY time
                   ROWS BETWEEN {lb} PRECEDING AND 1 PRECEDING)
    ), st AS (
      SELECT ts_code, time, diff, pe_now, pe_lag, ttm_yoy,
        CASE
          WHEN strftime(time, '%Y%m%d') >= '{t_start}'
           AND diff IS NOT NULL AND pe_now > 0 AND pe_lag > 0
           AND ttm_yoy IS NOT NULL AND ttm_yoy > 0
           AND q_lo IS NOT NULL AND diff <= q_lo THEN 1
          WHEN strftime(time, '%Y%m%d') >= '{t_start}'
           AND diff IS NOT NULL AND q_hi IS NOT NULL AND diff >= q_hi THEN 0
          ELSE NULL
        END AS ev
      FROM w
    )
    SELECT ts_code, time,
           coalesce(last_value(ev IGNORE NULLS) OVER (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0)::INT AS signal,
           {prio_expr} AS prio
    FROM st ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)
