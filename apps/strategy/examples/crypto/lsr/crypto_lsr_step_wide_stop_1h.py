# -*- coding: utf-8 -*-
"""crypto_lsr_step_wide_stop_1h — 全市场账户数多空比台阶反转（宽止损 + 停手期版）

派生自 RD-Agent 多币赛道第一轮（run `20261119-231716`），因子源码
`RD-Agent_workspace/bb06dd48f4054b67a378fbb8cbafffb5/factor.py::calculate_lsr_step_wide_stop_lockout`。
与 `crypto_lsr_step_reversal_1h` 同一套进场逻辑，差别只有**风控**：

- 逆向止损放宽到 **6.0×ATR14**（主推版是 3.5×ATR14），几乎不靠止损离场
- 止损后进入一段**停手期（lockout）**，不在同一段拥挤里反复开仓
- 进场仍是 `$lsr_pct`（全市场账户数多空比 720 根滚动分位）≥0.90 开空 −0.75 / ≤0.10 开多 +0.75

信号来源 / 口径
----------------
信号由 `工作区/研究工场_多币赛道_20261119/_export_signals.py` 预计算，落
`E:/A-data/_state/LSR信号/signal_lsr_step_wide_stop_lockout.parquet`（列 `ts_code/time/signal`）。
bar t 收盘定信号 → 引擎 `next_open` 在 t+1 开盘成交（无同根前视）。
研究层敞口上限 ±0.75、组合 1/10 归一 ⇒ 引擎侧 `weight = 0.075`。

已知读数（历史读数，不构成未来预期）
------------------------------------
研究层（maker 单边 2bp，2022-01~2026-11-18，10 币等权）：
    年化 36.36% / MDD −15.86% / 夏普 1.51 / 盈亏比 2.58 / 每笔期望 +0.424% / n=5,084
    （主推版 `lsr_step_reversal` 是 41.64% / 同一 MDD / 夏普 1.59）
⇒ **宽止损 + 停手期没有换来更好的风险调整收益**：年化低 5.3pp，MDD 与夏普基本同档。
   它在这一批因子里分数更高（4473.6 vs 4465.8），是因为评分里 `pass_seg` 与 `min_perm`
   权重把「略高的置换分位」也算了进去 —— 这不是经济意义更好的证据。

为什么要单独注册
----------------
不是因为它更优，而是因为它代表**另一种风控参数**（宽止损 + 停手）：若实盘发现 3.5×ATR
止损被打得太频繁（成交密集、滑点放大），这条线是现成的替代件，可直接对比而不必重搜。

已知边界
--------
1. 与主推版**高度重叠**（同一进场、同一维度），不构成独立 alpha，别两条一起上。
2. 同样只测过 10 只主流币、2022-2026；没有跨资产、跨周期的样本外。
3. 未计资金费（回测引擎里 `funding="live"` 会算，这里说的是研究层读数未计）。
"""
CONFIG = {
    "name": "crypto_lsr_step_wide_stop_1h",
    "market": "crypto",
    "desc": "全市场账户数多空比台阶反转·宽止损停手版（10 币 1h 多空）——RD-Agent 产出",
    "bars": "crypto:1h",
    "freq": "60min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,"
        "ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT",
    ],
    "params": {
        "weight": 0.075,     # 0.75 敞口 / 10 只
        "leverage": 1.0,
        "signal_path": "",
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}

# 🔴 自包含契约（门禁「策略契约」④）+ D1：策略文件里**不许** import / `__file__` / 绝对路径字面量。
#    信号表路径一律由调用方注入：`CONFIG["params"]["signal_path"]`，或 CLI `--params '{"signal_path": "..."}'`。
DEFAULT_SIGNAL = ""


def signals(ctx):
    r"""JOIN 预计算敞口表 → **边沿信号**（只在仓位变化那根发一条）。

    引擎语义是「逐 bar 动作」不是「目标仓位」：同一段持仓里每根都发 ±1 会被当成反复加仓
    （实测可用现金 1.3 万时试图开 27 万名义的单、拒单率 50%）。这里用 `lag()` 把
    「目标仓位序列」压成边沿：建仓 ±1 / 平仓 0 / 直接翻向发反向 ±1 / 其余 NULL。
    """
    fp = str(CONFIG["params"].get("signal_path") or "").replace("\\", "/") or DEFAULT_SIGNAL
    if not fp:
        raise ValueError(
            "bad_args: params.signal_path 未提供 —— LSR 信号表路径必须由调用方注入"
            "（回测/实盘用 --params '{\"signal_path\": \"<...>.parquet\"}'）；"
            "策略文件写死绝对路径会同时违反 D1 与「策略自包含」契约"
        )
    fp = fp.replace("'", "''")
    w0 = float(CONFIG["params"]["weight"])
    lev = float(CONFIG["params"]["leverage"])
    return ctx.sql_signal(f"""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig
      FROM read_parquet('{fp}')
      -- 🔴 键完整性守卫（2026-11-24）：ts_code / time 正是下一段 PARTITION BY / ORDER BY
      --    的键，出现 NULL 会把行划进 NULL 组 ⇒ 边沿信号静默错位。信号表 427,920 行 ×
      --    3 列（1.2MB）本身无内存风险，这条只拦脏数据；实测该表 0 行被过滤，
      --    edges 输出与不加谓词逐行相同（工作区/_devmem_20261124/_parity_lsr_sql.py）。
      WHERE ts_code IS NOT NULL AND time IS NOT NULL
    ), seq AS (
      SELECT ts_code, time, sig,
             lag(sig) OVER (PARTITION BY ts_code ORDER BY time) AS prev
      FROM s
    ), edges AS (
      SELECT ts_code, time,
             CASE
               WHEN sig <> 0 AND (prev IS NULL OR prev = 0 OR sign(sig) <> sign(prev)) THEN sig
               WHEN sig =  0 AND prev IS NOT NULL AND prev <> 0                        THEN 0
               ELSE NULL
             END AS signal
      FROM seq
    )
    SELECT ts_code, time, signal, {w0} AS weight, {lev} AS leverage, 100 AS prio
    FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, {w0}, {lev}, 100 FROM bars GROUP BY ts_code
    """)
