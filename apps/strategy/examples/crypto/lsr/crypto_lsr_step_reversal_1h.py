# -*- coding: utf-8 -*-
"""crypto_lsr_step_reversal_1h — 全市场账户数多空比「台阶反转」多空组合（10 币 / 1h）

派生自 RD-Agent 多币赛道第一轮 6 次迭代产出（run `20261119-231716`），因子源码
`RD-Agent_workspace/690dbd4b445543e8a88899b2acfd4904/factor.py::calculate_lsr_step_reversal`。
本文件是**注册进策略库的正式版本**，与工作区里那份引擎验证脚本同源同口径。

策略逻辑（一句话）
------------------
看**币安全市场账户数多空比**（`count_long_short_ratio`，散户账户里做多/做空的人数比）
在自身过去 720 根 1 小时里的位置：

- 空仓时，该比值分位 **≥ 0.90**（散户极度看多 → 该反着做）→ **开空 −0.75**
- 空仓时，该比值分位 **≤ 0.10**（散户极度看空 → 该反着做）→ **开多 +0.75**
- 持仓满 **6 根**之后才允许平：空头等分位回落到 **≤0.55**、多头等分位回升到 **≥0.45**
- 另有 **3.5×ATR14** 逆向止损、**72 根**硬性最长持有
- 10 只主流币等权（每只 1/10 名义）

为什么不是「选币」策略
----------------------
实测把 `$lsr_pct` 减去同池均值（`$xs_lsr`）后效果**变差**（价差 0.399 → 0.227），
说明它赚的是**市场整体拥挤度**的回归，不是「这只币比队友强/弱」。所以 10 只币吃的是
同一个信号，彼此高度相关、不构成分散 —— 分散来自标的间波动，不来自信号独立性。

信号从哪来 / 口径对齐
----------------------
引擎的 `crypto_columns` 给不了 `count_long_short_ratio` 这一列，所以信号由
`工作区/研究工场_多币赛道_20261119/_export_signals.py` 预先算好、落在
`E:/A-data/_state/LSR信号/signal_lsr_step_reversal.parquet`（列 `ts_code/time/signal`）。
**该 parquet 是策略的输入依赖**：删了就回测不了，重造命令见该脚本头部注释。

- 信号在 bar t **收盘**定，引擎 `--fill-mode next_open` 在 t+1 开盘成交 ⇒ 无同根前视
- 研究层每标的敞口上限 ±0.75、组合按 1/10 归一 ⇒ 引擎侧 `weight = 0.075`、`leverage = 1.0`
  （`weight` 是**每笔持仓占净值的名义比例**；若要整体放大/缩小仓位，改这个数，别改 `leverage`）

已知读数（**都是研究层 / 引擎的历史读数，不构成未来预期**）
----------------------------------------------------------
研究层（maker 单边 2bp，2022-01~2026-11-18，10 币等权）：
    年化 41.64% / MDD −15.86% / 夏普 1.59 / 盈亏比 2.69 / 每笔期望 +0.422% / n=5,792
引擎（默认 taker 5bp + 滑点 5bp，`报告/回测/lsr_step_reversal_1h/20261120_074328_...`）：
    年化 28.34% / MDD −17.86% / 夏普 1.254 / 11,480 腿 / 胜率 32.79% / 拒单 0
    （同池等权买入持有同期年化约 3.6%）
beta 中性 alpha（对 10 币等权回归）：全样本 beta +0.003 / alpha 年化 +48.05% / t=+3.43；
    2025-26 段 alpha +34.14% 但 t 只有 1.81（未过 95%）

已知风险与边界
--------------
1. **这是「危机 alpha」，不是「牛市 alpha」**：2023 起大牛市里年化 38.82% vs 躺平 45.16%；
   2021-22 熊市 +78.65% vs 基准 −72.41%；2025-26 基准 −12.49% 时它 +34%。
2. **不能指望 maker 费率**：限价单要价格穿过去才成交，实测盈亏平衡在穿透 ≈6bp，
   真实区间 22%~38% 年化（中枢 ~30%），比 taker 那档只多 2~3 个点。
3. **2026 年单变量信号已归零**（`$lsr_pct` 24h 价差 +0.155 → −0.021），但因子 2026 仍 +21.82%，
   来源未完全解释；收益主要来自多头腿（+21.26%）。
4. 逐年收益不平均：2022 靠空头腿（+90.90%）、2023/2024 靠多头腿（+60%/ +86%）。
5. 回撤 −17.86% 是 1× 敞口；要压到 −20.41% 以下可加「池内高位波动减半仓」闸门
   （`$pool_rv>0.9` 时冲锋减半：49.93%/−19.02%/Calmar 2.63，代价年化 −4.2pp），本文件未启用。
"""
CONFIG = {
    "name": "crypto_lsr_step_reversal_1h",
    "market": "crypto",
    "desc": "全市场账户数多空比台阶反转（10 币 1h 多空）——散户极端拥挤时反向，RD-Agent 产出",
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
        "signal_path": "",   # 空 = 用默认路径；可用 --params 覆盖
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}

# 🔴 自包含契约（门禁「策略契约」④）+ D1：策略文件里**不许** import / `__file__` / 绝对路径字面量。
#    信号表路径一律由调用方注入：`CONFIG["params"]["signal_path"]`，或 CLI `--params '{"signal_path": "..."}'`。
DEFAULT_SIGNAL = ""


def signals(ctx):
    r"""JOIN 预计算敞口表 → **边沿信号**（只在仓位变化那根发一条）。

    引擎语义是「逐 bar 动作」不是「目标仓位」：同一段持仓里每根都发 ±1 会被当成反复加仓
    （实测可用现金 1.3 万时试图开 27 万名义的单、拒单率 50%）。所以这里用 `lag()` 把
    「目标仓位序列」压成边沿：建仓 ±1 / 平仓 0 / 直接翻向发反向 ±1 / 其余 NULL。
    （写法对齐先例 `examples/crypto/_retired/crypto_funding_carry_1h.py`。）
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
