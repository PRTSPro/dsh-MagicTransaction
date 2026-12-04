# -*- coding: utf-8 -*-
"""crypto_lsr_k1e_1h — ACD 骨架 + 24h 多空比变化分位同向确认（K1e，迭代版）

**身份**：家族 lsr 的**迭代版**（存放在 `versions/` 子目录，registration.status = candidate，
≠ 正式注册版）。2026-11-29 老板令「注册吧」—— 注册对象 = 两线对比实验里唯一三条合格线全过的版本。

与正式版 crypto_lsr_acd_1h 的差异
---------------------------------
**只有输入信号表不同**：本版消费 `signal_K1e.parquet`。状态机骨架、覆盖守卫、边沿压缩、
参数默认值全部逐字相同；K1e 的差别在**入场多一道「24h 多空比变化分位」同向确认**：

    多头入场：lsr_pct ≤ 0.18（LONG_ENTER）**且** dl24_pct ≤ 0.35（FLOW_LONG）
    空头入场：lsr_pct ≥ 0.80 且 oi_pct ≥ 0.90 且 oi_chg24 > 0 **且** dl24_pct ≥ 0.75（FLOW_SHORT）
              + ACD 的三道闸（ATR14/close < 3%、BTC 24h ≤ +5%、BTC 距 MA720 ≤ +10%）
    出场：与 ACD 完全一致（不额外加过滤）

其中 dl24 = (lsr − lsr.shift(24)) 再做 rolling(720, min_periods=240).rank(pct=True)，
即「过去 24 小时多空比的变化幅度在近 720 小时里的分位」。多头要求变化也处在低位（拥挤在退潮），
空头要求变化处在高位（拥挤在加速）。

读数（20220101~20261118，w0.10 / leverage 2.0 / next_open / 含资金费 / 本金 10 万）
-----------------------------------------------------------------------------
    +935,443.66 元（+935.44%）· 夏普 1.5898 · MDD −17.91% · 成交 4,961 · 胜率 33.09%
    α 对同池等权 +45.41%(t=3.80) / 对 BTC +46.84%(t=3.60) · beta 0.311 / 0.347
    ⇒ 三条线（夏普 ≥1.00、MDD 不差于 −20.41%、alpha ≥ +12.57%）**全过**；
    相对正式版 ACD：收益 −85.3pp、MDD 改善 3.81pp、收益÷MDD 从 47.0 升到 52.2（八版最高）。

⚠️ 反方证据（交付时一并说明）
---------------------------
1. 闸门**不是坏交易过滤器**：把正式版每笔开仓按入场时刻的 dl24 分位分「K1e 放行 / 拦下」两组比实际盈亏，
   拦下的 607 笔**均值 +992 元/笔、胜率 34.27%、合计 +602,149 元**（比放行组均值 +268 元还高）⇒
   改善来自**降低出手频次（开仓 2,685 → 2,483）**，不是"把亏钱的挑出去"；
2. MDD 改善主要来自回撤窗（2025-11-10~2026-04-29）少做 ZEC/LINK（ZEC −74,752、LINK −32,238、其余 +22,001），
   **样本量 = 1**，不能当稳健证据；
3. 与本族其它版本高度相关，不要两条一起上。

已知边界（同正式版）
-------------------
**当前不可部署**：信号来自外部 parquet，而容器部署只传单个 .py ⇒ 部署前须先补引擎加密可选列
lsr_last / oi_last（缺陷单待出），或在容器侧同步信号表。10 币是裸代码清单、pit=false（存活偏差）；
单窗口 1783 天，无样本外（滚动窗口复核见 `工作区\\LSR_hyst改造_20261128\\滚动回测_报告.md`）。

运行期守卫（fail-closed，与正式版逐字相同）
-----------------------------------------
* weight ∈ (0, 1]、leverage > 0；signal_path 必填（空 ⇒ bad_args）；
* 信号表覆盖校验：币数 == CONFIG.universe、min(time) ≤ period[0]、max(time) ≥ period[1]，
  signal_rows > 0 时核对行数，|取值| ≤ 3 —— 换错表/缺币/区间不符会立刻拒跑。
"""
CONFIG = {
    "name": "crypto_lsr_k1e_1h",
    "market": "crypto",
    "desc": "多空比滞回 + 空头三道闸 + ATR 量纲修正 + 按盈亏切换出场 + 24h 变化分位同向确认（K1e，10 币 1h 多空）—— 家族 lsr 迭代版（candidate）",
    "bars": "crypto:1h",
    "freq": "60min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,"
        "ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT",
    ],
    "params": {
        "weight": 0.10,          # 单币目标权重（10 只满仓 = 1.0 敞口）
        "leverage": 2.0,
        "signal_path": "",
        "signal_rows": 0,        # >0 时核对信号表行数（换表必填，防「同名不同内容」）
        "strict_coverage": True, # 信号表覆盖校验开关（关掉只是把错误变静默，不建议）
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}

# 🔴 自包含契约（门禁「策略契约」④）+ D1：策略文件里**不许** import / __file__ / 绝对路径字面量。
#    信号表路径一律由调用方注入：CONFIG["params"]["signal_path"]，或 CLI --params。
DEFAULT_SIGNAL = ""


def _universe_symbols():
    """CONFIG.universe 的 "crypto:A,B,C" 形式 → 币列表。"""
    out = []
    for item in CONFIG.get("universe") or []:
        s = str(item)
        if ":" in s:
            s = s.split(":", 1)[1]
        out.extend([x.strip() for x in s.split(",") if x.strip()])
    return out


def _check_params():
    w = float(CONFIG["params"]["weight"])
    lev = float(CONFIG["params"]["leverage"])
    if not (0.0 < w <= 1.0):
        raise ValueError(f"bad_args: params.weight 须在 (0, 1]，得到 {w}")
    if lev <= 0:
        raise ValueError(f"bad_args: params.leverage 须 > 0，得到 {lev}")
    return w, lev


def signals(ctx):
    r"""JOIN 预计算敞口表 → **边沿信号**（只在仓位变化那根发一条）。

    引擎语义是「逐 bar 动作」不是「目标仓位」：同一段持仓里每根都发 ±1 会被当成反复加仓
    （实测可用现金 1.3 万时试图开 27 万名义的单、拒单率 50%）。这里用 lag() 把
    「目标仓位序列」压成边沿：建仓 ±1 / 平仓 0 / 直接翻向发反向 ±1 / 其余 NULL。
    """
    fp = str(CONFIG["params"].get("signal_path") or "").replace("\\", "/") or DEFAULT_SIGNAL
    if not fp:
        raise ValueError(
            "bad_args: params.signal_path 未提供 —— LSR 信号表路径必须由调用方注入"
            "（回测/实盘用 --params '{\"signal_path\": \"<...>.parquet\"}'）；"
            "策略文件写死绝对路径会同时违反 D1 与「策略自包含」契约"
        )
    w0, lev = _check_params()

    # ---- 覆盖守卫（fail-closed）：换错表/缺币/区间不符 ⇒ 拒跑，不静默按 0 成交出假读数 ----
    if bool(CONFIG["params"].get("strict_coverage", True)):
        chk = ctx.sql(
            "SELECT count(*) AS n_rows, count(DISTINCT ts_code) AS n_sym,"
            " min(time) AS t0, max(time) AS t1,"
            " count(DISTINCT signal) AS n_val FROM read_parquet('%s')" % (fp.replace("'", "''"),)
        )
        r = chk.iloc[0]
        want = _universe_symbols()
        p0, p1 = str(CONFIG["period"][0]), str(CONFIG["period"][1])

        def _d8(d):
            return "-".join([d[0:4], d[4:6], d[6:8]])

        t0, t1 = str(r["t0"])[:10], str(r["t1"])[:10]
        if int(r["n_sym"]) != len(want):
            raise ValueError(
                "bad_args: 信号表币数 %d != CONFIG.universe %d（缺币会静默少腿）: %s"
                % (int(r["n_sym"]), len(want), fp)
            )
        if t0 > _d8(p0) or t1 < _d8(p1):
            raise ValueError(
                "bad_args: 信号表区间 [%s, %s] 未覆盖 period [%s, %s]: %s"
                % (t0, t1, _d8(p0), _d8(p1), fp)
            )
        want_rows = int(CONFIG["params"].get("signal_rows") or 0)
        if want_rows > 0 and int(r["n_rows"]) != want_rows:
            raise ValueError(
                "bad_args: 信号表行数 %d != params.signal_rows %d（同名不同内容？）: %s"
                % (int(r["n_rows"]), want_rows, fp)
            )
        if int(r["n_val"]) > 3:
            raise ValueError("bad_args: 信号表取值超出 {-1,0,+1}: %s" % (fp,))

    fp = fp.replace("'", "''")
    return ctx.sql_signal(f"""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig
      FROM read_parquet('{fp}')
      -- 🔴 键完整性守卫（2026-11-24）：ts_code / time 正是下一段 PARTITION BY / ORDER BY
      --    的键，出现 NULL 会把行划进 NULL 组 ⇒ 边沿信号静默错位。实测该表 0 个 NULL 键。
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
