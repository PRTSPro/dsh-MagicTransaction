# -*- coding: utf-8 -*-
"""crypto_lsr_hyst_pnl_exit_1h — 多空比滞回 + 空头条件触发 + 按盈亏切换出场（10 币 / 1h）

派生自 RD-Agent 多币赛道第二轮（run `20261120-070646`），因子源码
`RD-Agent_workspace/1819626bbed243c1ab29e3497f6b3568/factor.py::calculate_lsr_hyst_shortpnl_tight_v6`。
与第一轮那条线的三点不同 —— 这三点是它值得单独注册的理由：

1. **多空不对称**：多头几乎总在场（进场门槛很低），空头是**条件触发**
   （`$lsr_pct ≥ 0.80` 且 `$oi_pct ≥ 0.90`，即散户极度看多 *且* 杠杆确实堆上去了）
2. **出场按盈亏状态切换**：空头浮盈时等更深的回撤才平（阈值 0.30），
   浮亏时更早认输（阈值 0.65）—— 相当于「让利润跑、把亏损截断」的阈值化写法
3. 止损用 **2.5×ATR14**（主推版 3.5×）

参数（源码常量）
----------------
    LONG_ENTER 0.18   LONG_EXIT 0.55
    SHORT_ENTER_LSR 0.80   SHORT_ENTER_OI 0.90   SHORT_EXIT_OI 0.55
    SHORT_EXIT_LSR_PROFIT 0.30   SHORT_EXIT_LSR_UNDERWATER 0.65
    ATR_MULT 2.5

信号来源 / 口径
----------------
信号由 `工作区/研究工场_多币赛道_20261119/_export_signals.py` 预计算，落
`E:/A-data/_state/LSR信号/signal_lsr_hyst_shortpnl_tight_v6.parquet`（列 `ts_code/time/signal`）。
该因子的敞口取值是 **{−1, 0, +1}**（不是 ±0.75），组合按 1/10 归一 ⇒ 引擎侧 `weight = 0.10`。

已知读数（历史读数，不构成未来预期）
------------------------------------
研究层（maker 单边 2bp，2022-01~2026-11-18，10 币等权）：
    1× 敞口 年化 54.33% / MDD −24.33% / Calmar 2.23 / 盈亏比 5.48 / 胜率 21.7% / 每笔期望 +0.703% / n=3,934
    压到 −20.41% 风险预算后年化 **45.6%**（主推版同一算法下是 53.6%）

⇒ **它没有超过第一轮的主推版**。注册它是因为它代表另一条设计路线（条件做空 + 按盈亏调出场），
   而第二轮 6 轮 21 个因子**全部**长在这个家族上、没有一个超过第一轮 —— 这是「继续加轮次
   不会更好」的证据之一，不是「又找到一个更好的」。

已知边界
--------
1. **胜率只有 21.7%**，靠 5.48 的盈亏比赚钱 —— 持仓体验会很差（连续小亏、偶尔大赚），
   实际执行时容易在中途放弃，这一点必须在选它之前想清楚。
2. 空头腿带 `$oi_pct ≥ 0.90` 条件，而 OI 历史在库里只有 75 天（本策略用的是研究期自建面板，
   不依赖 lake 的 OI）⇒ **实盘时要自己维护 OI 序列**，不能只靠库里的 `metrics_5m`。
3. 与主推版高度相关（同一 `$lsr_pct` 家族），不要两条一起上。
"""
CONFIG = {
    "name": "crypto_lsr_hyst_pnl_exit_1h",
    "market": "crypto",
    "desc": "多空比滞回+空头条件触发+按盈亏切换出场（10 币 1h 多空）——RD-Agent 第二轮产出",
    "bars": "crypto:1h",
    "freq": "60min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,"
        "ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT",
    ],
    "params": {
        "weight": 0.10,      # 1.0 敞口 / 10 只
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
