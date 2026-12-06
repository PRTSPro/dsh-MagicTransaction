# -*- coding: utf-8 -*-
"""crypto_lsr_acd_4h — 多空比滞回 + 空头三道闸 + ATR 量纲修正 + 按盈亏切换出场（10 币 / 4h）

**身份**：家族 lsr 的**正式注册版**（家族根；2026-12-02 由 `versions/` 迭代版升上来，
老板 2026-12-02 令「换我之前完善的最新的 lsr4h 策略」）。父版 = 正式注册版
`crypto_lsr_acd_1h`（1h 频率）。本版 = 同一套信号状态机 / 同一份 10 币池 / 同一套多空不对称结构，
**只把频率从 1h 换到 4h，并按频率重标参数**（不是机械换周期）。

| 项 | crypto_lsr_acd_1h（父版） | 本版（crypto_lsr_acd_4h） |
|:--|:--|:--|
| bars / freq | crypto:1h / 60min | **crypto:4h / 240min** |
| 分位滚动窗 | 720 根（30 天） | **300 根（50 天）** |
| min_periods | 240 | **100** |
| ATR 周期 | 14 根 | **14 根**（4h 下 ≈ 2.3 天） |
| 硬止损 | 2.5 × ATR14（≈2.4% 价格） | **2.5 × ATR14（≈5.9% 价格）** |
| 空头波动闸 | ATR14/close < 3%（1h 的 p96.6） | **ATR14/close < 5.92%（4h 的同分位）** |
| 24h 变化 lag | 24 根 | **6 根**（4h × 6 = 24h） |
| BTC 趋势闸均线 | 720 根 | **300 根**（与分位窗一致） |
| 多头进场分位 | 0.18 | **0.15** |
| weight 默认 | 0.10 | **0.095**（同配置 0.10 档 MDD 18.74% 也在线内，0.095 留 2.51pp 余量） |
| leverage | 2.0 | 2.0 |

参数重标的依据（不是挑最优）
--------------------------
1. **分位窗按 30 天折算起步**（4h 180 根），实测最佳区在 40~50 天 ⇒ 取 300 根；330 根以上 MDD 从
   18.7% 跳到 29.4%，故 300 是**边界内取值**，不是平稳平台（见交付报告的反方证据）。
2. **止损按价格距离对齐**：1h 的 2.5×ATR14 ≈ 2.4% 价格；4h ATR14/close 中位 2.34% ⇒ 2.5× ≈ 5.9%，
   止损单中位亏损 6.10%，与 1h 的持仓体验接近。
3. **空头波动闸取同分位**：1h 的 3% 落在 1h ATR% 的 p96.6；4h 的同一分位 = 5.92%。
   照抄 3% 会把空头占 bar 从 7.1% 压到 1.0%（变体 H_F 实测 +992% / MDD 18.98%，收益明显变差）。
4. **24h 语义保持**：lag 24 根 ⇒ 6 根；BTC 趋势闸的均线窗与分位窗同值（300 根）。

信号与状态机（与父版逐字相同）
----------------------------
多空比分位（lsr_pct）≤ LONG_ENTER ⇒ 开多（吃永续长期正漂移）；≥ 0.80 且 OI 分位 ≥ 0.90 且
oi_chg24 > 0 ⇒ 开空，且须三道闸全过（ATR 波动、BTC 24h 涨幅 ≤ 5%、BTC 相对均线偏离 ≤ +10%）。
出场：多头 lsr_pct 回到 ≥ 0.55；空头 OI 分位 ≤ 0.55，并按浮动盈亏把多空比分位阈值在 0.30 / 0.65
之间切换；另有 2.5×ATR14 逆向硬止损。**没有持仓根数上限**（原「最长持仓根数」只存在于文档、代码从未实现 —— 声明服从实现，见 DEF-20261203-07）。
**信号全部在生成脚本里算**，本文件只读成品表（ts_code/time/signal）并压成边沿信号。

信号来源（可复现）
------------------
生成器 = `工作区/多周期_20261129/_多周期_生成.py`（VARIANTS 里的 H_T 组：win=300 / atr_mult=2.5 /
long_enter=0.15），数据 = crypto.kline(freq=4h) + crypto.metrics_5m（桶内 arg_max 取 4h 收盘前最后一笔）。
本版交付所用信号表 = `工作区/多周期_20261129/signal_H_T_w095.parquet`（106,980 行 / 10 币 /
2022-01-01 00:00 ~ 2026-11-18 20:00 UTC）。

已知边界（交付必须一并说明）
--------------------------
1. **不可部署（当前）**：信号来自外部 parquet，容器部署只传单个 .py；实盘侧派生列缺陷单
   DEF-20261129-02 未闭环前，实盘容器拿不到 4h 的 lsr/oi 派生列。
2. **样本外证据半干净**：2026-11-29 做过 16 窗 walk-forward（训练 12 个月 / 测试 3 个月，逐季滚），
   动态选参拼接 +636.4% / 夏普 1.972 / MDD −19.05%，固定主推同段 +718.6% / 2.139 / −17.64% ⇒
   动态选参没有加分；但候选网格的窗长/ATR 档位本身来自全窗口扫描，只算半干净。
3. **窗口长度是悬崖**：240/270/300 根 MDD 19.99/19.58/18.74%，330/360 根跳到 29.42/30.49%。
4. 集中度：ZEC 贡献 46.4% 回合盈亏、前 3 币 72.5%；10 币是裸代码清单、pit=false ⇒ 有存活偏差。
5. 与 crypto_lsr_acd_1h / crypto_lsr_k1e_1h 同一 lsr_pct 家族，高度相关，不要多条一起上。

运行期守卫（fail-closed）
-------------------------
* weight ∈ (0, 1]、leverage > 0；signal_path 必填（空 ⇒ bad_args）；
* 信号表覆盖校验：币数 == CONFIG.universe、min(time) ≤ period[0]、max(time) ≥ period[1]、
  signal_rows > 0 时核对行数、|取值| ≤ 3 —— 换错表/缺币/区间不符会立刻拒跑。
"""
CONFIG = {
    "name": "crypto_lsr_acd_4h",
    "market": "crypto",
    "desc": "多空比滞回 + 空头三道闸 + ATR 量纲修正 + 按盈亏切换出场（10 币 4h 多空）—— 1h 正式版的频率改造迭代版（参数按频率重标，过 16 窗滚动样本外）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,"
        "ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT",
    ],
    "params": {
        "weight": 0.095,         # 单币目标权重（占权益）；同配置 0.10 档 MDD 18.74%，0.095 留 2.51pp 余量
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
