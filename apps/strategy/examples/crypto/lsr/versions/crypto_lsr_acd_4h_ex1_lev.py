# -*- coding: utf-8 -*-
"""crypto_lsr_acd_4h_ex1_lev —— 10 币 + 每季排除 1 币 + 按波动率给整数杠杆（候选版，2026-12-03）

**身份**：家族 lsr 的**迭代/候选版**（versions/，spec status=candidate）。父版 = 正式注册版
`crypto_lsr_acd_4h_ex1`（10 币 + 每季排除 1 币，weight 口径）。

**与父版的唯一差异 = sizing 口径**：
- 父版：`weight=0.095`（目标名义占权益 9.5%）+ `leverage=2`（只压保证金）；
- 本版：`frac=0.0475`（保证金 = 权益 x frac，固定）+ **每币按波动率给整数杠杆**，
  名义 = 保证金 x 杠杆。frac 0.0475 x 2 倍 = 9.5%，即"中位波动币"与父版同规模。

杠杆公式（整数，交易所语义）：
    lev_i(t) = clip( round( lev_base * atr_ref / ATR14_i(t)/close_i(t) ), 2, lev_cap )
    lev_base = 2.0 / atr_ref = 0.0234（4h ATR% 参考中位）/ lev_cap = 10

**为什么**（2026-12-03 实测，同一张信号表）：全窗 +2,872% / 夏普 2.265 / MDD -20.15%（父版 +1,345% /
2.099 / -16.80%）；OOS 2026 +77.4% / 2.264 / -11.99%（父版 +53.3% / 2.146 / -11.81%）。
老板 2026-12-03 明示"只多出一点点回撤，可以接受"，故以候选身份入册。

**已知代价**：MDD 20.15% 距老板 20.41% 合格线只剩 0.26pp；组合名义/权益峰值 1.47x（父版 0.82x）；
胜率不变（38.85%）——杠杆只放大盈亏，不改变命中率。若后续要把回撤压回 18%，把 frac 降到 0.042 即可
（同口径实测 +2,003% / 2.261 / 18.05%）。

**信号契约**：与父版相同 —— 只读外部 parquet（ts_code/time/signal），path 由调用方注入，空则 bad_args。
"""
CONFIG = {
    "name": "crypto_lsr_acd_4h_ex1_lev",
    "market": "crypto",
    "desc": "多空比滞回 + 空头三道闸 + 每季排除 1 币 + 按波动率整数杠杆（frac 0.0475 / 杠杆 2~10）—— 父版 ex1 的 sizing 改造候选版",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "bars_warmup_bars": 14,   # SQL 里 ATR14 需要 14 根前伸
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,"
        "ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT",
    ],
    "params": {
        "frac": 0.0475,        # 保证金 = 权益 x frac（0.0475 x 2 倍 = 父版 9.5% 名义）
        "lev_base": 2.0,       # ATR 等于 atr_ref 时的杠杆（中位波动币 = 2 倍）
        "lev_cap": 10,         # 整数杠杆上限（老板给定 10）
        "atr_ref": 0.0234,     # 4h ATR14/close 参考中位；低于它加杠杆、高于它减杠杆
        "signal_path": "",
        "signal_rows": 0,
        "strict_coverage": True,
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
    """校验 sizing 参数；返回 frac（保证金占权益比例）。"""
    fr = float(CONFIG["params"]["frac"])
    if not (0.0 < fr < 1.0):
        raise ValueError(f"bad_args: params.frac 须在 (0, 1)，得到 {fr}")
    if float(CONFIG["params"]["lev_base"]) <= 0:
        raise ValueError("bad_args: params.lev_base 须 > 0")
    if float(CONFIG["params"]["atr_ref"]) <= 0:
        raise ValueError("bad_args: params.atr_ref 须 > 0")
    cap = int(CONFIG["params"]["lev_cap"])
    if not (1 <= cap <= 125):
        raise ValueError(f"bad_args: params.lev_cap 须在 [1, 125]，得到 {cap}")
    return fr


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
    fr = _check_params()
    lev_base = float(CONFIG['params']['lev_base'])
    lev_cap = int(CONFIG['params']['lev_cap'])
    atr_ref = float(CONFIG['params']['atr_ref'])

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
    ), b AS (
      SELECT ts_code, time, close,
             GREATEST(high - low,
                      ABS(high - LAG(close) OVER (PARTITION BY ts_code ORDER BY time)),
                      ABS(low  - LAG(close) OVER (PARTITION BY ts_code ORDER BY time))) AS tr
      FROM bars
    ), a AS (
      SELECT ts_code, time,
             AVG(tr) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 13 PRECEDING AND CURRENT ROW)
             / NULLIF(close, 0) AS atr_frac
      FROM b
    )
    SELECT e.ts_code, e.time, e.signal, {fr} AS frac,
           CAST(GREATEST(2, LEAST({lev_cap}, ROUND({lev_base} * {atr_ref} / NULLIF(COALESCE(a.atr_frac, {atr_ref}), 0)))) AS INTEGER) AS leverage, 100 AS prio
    FROM edges e LEFT JOIN a ON a.ts_code = e.ts_code AND a.time = e.time
    WHERE e.signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, {fr}, CAST({lev_base} AS INTEGER), 100 FROM bars GROUP BY ts_code
    """)
