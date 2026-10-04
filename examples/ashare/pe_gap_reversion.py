# -*- coding: utf-8 -*-
r"""市盈错位回归策略（PE gap reversion）—— TTM 市盈率错位差的区间回归

用户口径（2026-09-25 口述 + 默认决策，见 工作区/市盈回归策略_20260925/_01_口径打样.py）：
  PE_now = 当前市值 / TTM归母净利（最近四个季度，含最新报告期）
  PE_lag = 当前市值 / TTM错位（"最近季度之外的最近四个季度"= 上一报告期 TTM）
  diff   = PE_now − PE_lag = M_t × (1/TTM新 − 1/TTM错位)（两 PE 共用当前市值）
  买入   = diff 落入【个股滚动 250 交易日 10% 分位】以下（盈利跳升 → TTM PE 相对错位期大幅下移）
  卖出   = diff 回到【90% 分位】以上（回归完成：盈利增速回落/错位收敛/估值修复）
  过滤   = 最近一个财报 TTM 同比 > 0（只选利润增长标的；只约束买入，持有到回归顶部不因增长失效强平）
  池     = 中证 800 ∩ 沪深主板（pool:csi800_mainboard，静态成分无时点，前视偏差已知）

口径细节：
  - TTM 三段式 = 累计归母 + 上年年报 − 去年同期累计（三段齐全）；事件生效 = 公告日次一交易日
    （财报多为盘后/非交易日披露，防当日前视）；全部在快照导出时 PIT 对齐（_02_导出快照.py）
  - diff 的分位用【1 PRECEDING】窗口（不含当日自身），秩统计对微利股的极端 PE 天然稳健
  - 滞回状态机（last_value IGNORE NULLS）：底部进、顶部出，中间持有，卖出后可重入
  - 预热：快照自 2022-01-01 起，前 250 日分位不可用 + CONFIG.period 窗外信号强制 0
  - 无 manage（出场完全由 diff 顶部回归驱动，不加止损/止盈——保持用户框架纯粹）

已知取舍（如实声明）：
  - csi800 静态成分（2026-07 快照）回溯历史 = 幸存者偏差，收益预期偏乐观
  - 股本用最近报告期总股本（公告日生效），增发/回购的中间公告不在此列（财报频率近似）
  - TTM ≤ 0（亏损/微利）时 pe_now ≤ 0 → 不买；持有中转负也不强平（等待回归或人工介入）
"""
CONFIG = {
    "name": "pe_gap_reversion",
    "freq": "day",
    "universe": ["pool:csi800_mainboard"],
    "period": ["20240116", "20260828"],
    "params": {
        "lookback": 250,     # 滚动分位窗口（交易日）
        "low_q": 0.10,       # 底部分位：diff ≤ 分位 → 买入（盈利跳升端）
        "high_q": 0.90,      # 顶部分位：diff ≥ 分位 → 卖出（回归完成端）
        "max_positions": 10,
        "pct_per_position": 0.10,
    },
}

REQUIRES = {
    "fields": ["pe_now", "pe_lag", "diff", "ttm_yoy"],
    "warmup_bars": 0,
}


def signals(ctx):
    """滞回状态机信号（全量化 SQL）：
    ev=1 买入事件（diff 底部分位 + TTM 同比>0 + PE 有效）
    ev=0 卖出事件（diff 顶部分位，与增长过滤无关——回归完成即卖）
    状态 = 最近一次事件（last_value IGNORE NULLS），0→1 边沿 buy、1→0 边沿 sell（runner）。

    数据形态（2026-09-25 拆层）：bars = 基础层（行情定格），ind = 衍生层（pe/diff/ttm_yoy，
    strategy snapshot --fin-sql fin_sql/pe_gap.sql 生成）—— LEFT JOIN 保 bars 全行，
    衍生层缺行（次新股无 TTM 事件等）= NULL = 信号安全置 0。"""
    p = CONFIG["params"]
    lb = int(p["lookback"])
    lo_q, hi_q = float(p["low_q"]), float(p["high_q"])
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
      SELECT ts_code, time,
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
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0)::INT AS signal
    FROM st ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)
