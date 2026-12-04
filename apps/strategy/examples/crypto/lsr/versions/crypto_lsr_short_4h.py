# -*- coding: utf-8 -*-
"""crypto_lsr_short_4h —— 纯做空腿：账户数多空比(lsl)极度偏多时做空，回落到中线退出。

设计意图（2026-12-04 老板令「开新腿、与现有多头腿低相关、偏向做空侧」）：
  只做空、不使用任何多头逻辑；信号变量与主腿同为 LSR 拥挤度，但表达方式不同
  （无季度排除、无 MA 分档、无浮盈减档、更短的持仓），实测日收益与主腿相关性约 0
  （IS 相关 -0.01 ~ -0.10），因此是组合层的分散腿而不是主腿的复制。

数据：bars（4h 收盘/高低）+ 引擎可选列 lsr_last（metrics_5m 账户数多空比的最近值）、oi_last。
全部在策略内重算，不读任何外部 parquet。

尺寸口径（2026-12-04 定，重要）：
  weight 0.15 是「可执行尺寸」—— 1000 USDT 本金下每笔名义 150 USDT。
  实测 weight 0.045（=0.30 倍）在 1000 U 下会产生 122 笔拒单（每笔 45 USDT 触到
  BTC/ETH 的最小下单量下限），读数被削掉约 4% 夏普，所以注册版固定 0.15。
  组合倍数 lam 因此由**资金分配**决定，而不是由 weight 决定：
  主腿账户 C_main + 本腿账户 C_short，lam = C_short / C_main。
  实测（IS）：lam=0.30 时 主腿 2.387 -> 2.604、oi85vt 2.541 -> 2.764；
  lam=1.00 时 oi85vt -> 约 2.79~2.81，但组合 MDD 升到约 27%。见 NOTES 的前沿表。
"""
CONFIG = {
    "name": "crypto_lsr_short_4h",
    "market": "crypto",
    "desc": "LSR 拥挤度做空腿（纯空头，与主腿低相关）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT"],
    "crypto_columns": ["lsr_last", "oi_last"],
    "bars_warmup_bars": 420,
    "params": {
        "weight": 0.15,
        "leverage": 2.0,
        "enter_lsr": 0.90,
        "exit_lsr": 0.60,
        "atr_mult": 2.0,
        "atr_n": 14,
        "win": 300,
        "minp": 100,
        "require_oi_chg": 0.0,
        "enter_oi": 0.0,
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}

SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
        "DOGEUSDT", "ADAUSDT", "LINKUSDT", "NEARUSDT", "ZECUSDT"]


def _machine(d, P):
    L = d["lsr_pct"].to_numpy(float)
    O = d["oi_pct"].to_numpy(float)
    dO = d["oi_chg24"].to_numpy(float)
    C = d["close"].to_numpy(float)
    A = d["atr_frac"].to_numpy(float)
    n = len(d)
    x = np.zeros(n, np.int8)
    sh = 0
    sh_p = np.nan
    sh_a = np.nan
    for t in range(n):
        a = A[t]
        if sh == 1:
            hit_stop = (sh_p == sh_p and sh_a == sh_a and np.isfinite(a)
                        and (C[t] - sh_p) / sh_p >= P["atr_mult"] * sh_a)
            if hit_stop or (L[t] == L[t] and L[t] <= P["exit_lsr"]):
                sh = 0
        else:
            ok_l = (L[t] == L[t] and L[t] >= P["enter_lsr"])
            ok_o = True
            if P["enter_oi"] > 0:
                ok_o = (O[t] == O[t] and O[t] >= P["enter_oi"])
            if P["require_oi_chg"] > 0:
                ok_o = ok_o and (dO[t] == dO[t] and dO[t] > 0)
            if ok_l and ok_o:
                sh = 1
                sh_p = C[t]
                sh_a = a
        x[t] = -sh
    return x


def signals(ctx):
    w = float(CONFIG["params"]["weight"])
    lev = float(CONFIG["params"]["leverage"])
    win = int(CONFIG["params"]["win"])
    minp = int(CONFIG["params"]["minp"])
    nA = int(CONFIG["params"]["atr_n"])
    P = {k: float(CONFIG["params"][k]) for k in
         ("enter_lsr", "exit_lsr", "atr_mult", "require_oi_chg", "enter_oi")}

    b = ctx.sql("SELECT ts_code, time, high, low, close, lsr_last, oi_last"
                " FROM bars ORDER BY ts_code, time")
    b["time"] = pd.to_datetime(b["time"])

    p0 = str(CONFIG["period"][0])
    t0 = pd.to_datetime("%s-%s-%s" % (p0[0:4], p0[4:6], p0[6:8]))
    frames = []
    for s in SYMS:
        g = b[b["ts_code"] == s].sort_values("time").set_index("time")
        if len(g) == 0:
            continue
        o = pd.DataFrame(index=g.index)
        o["close"] = g["close"].astype(float)
        tr = pd.concat([g["high"] - g["low"],
                        (g["high"] - g["close"].shift()).abs(),
                        (g["low"] - g["close"].shift()).abs()], axis=1).max(axis=1)
        o["atr_frac"] = tr.rolling(nA).mean() / o["close"]
        o["lsr_pct"] = g["lsr_last"].astype(float).rolling(win, min_periods=minp).rank(pct=True)
        o["oi_pct"] = g["oi_last"].astype(float).rolling(win, min_periods=minp).rank(pct=True)
        o["oi_chg24"] = g["oi_last"].astype(float) / g["oi_last"].astype(float).shift(6) - 1.0
        x = _machine(o, P)
        fr = pd.DataFrame({"ts_code": s, "time": o.index, "signal": x})
        frames.append(fr[fr["time"] >= t0])
    g = pd.concat(frames, ignore_index=True)
    tbl = ctx.stage("sig_short", g)
    fp = tbl.replace("'", "''")
    return ctx.sql_signal("""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig
      FROM '%s' WHERE ts_code IS NOT NULL AND time IS NOT NULL
    ), seq AS (
      SELECT ts_code, time, sig, lag(sig) OVER (PARTITION BY ts_code ORDER BY time) AS prev FROM s
    ), edges AS (
      SELECT ts_code, time,
             CASE WHEN sig <> 0 AND (prev IS NULL OR prev = 0 OR sign(sig) <> sign(prev)) THEN sig
                  WHEN sig = 0 AND prev IS NOT NULL AND prev <> 0 THEN 0
                  ELSE NULL END AS signal
      FROM seq
    )
    SELECT ts_code, time, signal, %s AS weight, %s AS leverage, 100 AS prio
    FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, %s, %s, 100 FROM bars GROUP BY ts_code
    """ % (fp, str(float(w)), str(float(lev)), str(float(w)), str(float(lev))))


def manage(ctx):
    return None