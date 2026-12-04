# -*- coding: utf-8 -*-
"""crypto_lsr_acd_4h_ex1 —— 10 币 + 每季"排除 1 个"的 4h 多空比拥挤度策略（2026-12-03 注册）

**身份**：家族 lsr 的正式注册版，父版 = `crypto_lsr_acd_4h`（同代码、同参数、同宇宙）。
**差异只有一处**：喂进来的信号表（`params.signal_path`）是「季度排除 1 币」版本 —— 每季度用过去 720 根 4h
估计每币的拥挤度 edge（低分位做多的前瞻超额 + 0.5×高分位做空的超额），把分数最差且为负的 1 个币当季停用
（只限制新开仓，不影响已有持仓按原规则出场），其余 9 个币照常。

**为什么要这条排除**（2026-12-03 迭代实测，全窗 2022-01-01~2026-11-18，w=0.095，taker）：
| 版本 | 总收益 | 夏普 | MDD | 胜率 |
|:--|--:|--:|--:|--:|
| 父版（10 币，无排除） | +1,739% | 2.017 | 17.90% | 39.26% |
| 本版（10 币 + 每季踢 1） | +1,345% | 2.099 | 16.80% | 38.85% |
| 本版 OOS（2026-01-01~11-18） | +53.3% | 2.146 | 11.81% | 40.66% |

🔴 **部署契约（这条必须随策略一起走）**：排除规则不在本文件里，而在信号生成侧（`工作区/策略_20261203/生成_ex1信号.py`）。
**每季度**（1/4/7/10 月第一个交易日之前）必须重生成一次信号表，并用 `--manifest` 落一份"本季排除了谁"的台账；
不重生成 = 继续沿用上季的排除集，**不会报错**（已知弱点，见 NOTES §5）。信号表换季时 `params.signal_rows` 保持 106,980（只置零不删行）。

代码体（`_universe_symbols` / `_check_params` / `signals` / 覆盖守卫）与父版逐字相同 —— 差异只有 CONFIG 的 name/desc 与本段说明。
"""
CONFIG = {
    "name": "crypto_lsr_acd_4h_ex1",
    "market": "crypto",
    "desc": "多空比滞回 + 空头三道闸 + ATR 量纲修正 + 按盈亏切换出场（10 币 4h 多空）—— 父版 acd_4h 的季度排除 1 币版（每季按拥挤度 edge 停用最差 1 币）",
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
