# -*- coding: utf-8 -*-
"""
Crypto Momo 4h v1 —— 4h 绝对动量做多（第三收益腿，独立件）。

与 Magic ISOI v1（拥挤度反向）是**互补的两条腿**：本件追的是「过去 30 根 4h 涨幅仍在上冲的标的」，
v1 赚的是「人群拥挤后的回摆」。两者日收益相关性实测 0.040（2024-01~2026-12），
所以按资金分账（建议 85/15）组合，而不是合并进同一账户 —— 合并会因单账户复利把单笔放大到账户层。

规则：
  1) 每根 4h bar，计算每个标的过去 momo_lb(30) 根的收盘涨幅；
  2) 涨幅 > momo_enter(0.50) 且当前未持仓 ⇒ 开多；
  3) 同时最多 momo_pos(5) 个槽位，候选按涨幅从大到小填；
  4) 持有 momo_hold(18) 根后无条件平仓（到期即走，不等信号反转）；
  5) 可选 btc_gate=1 时只在 BTC 站上 300 根均线时开仓；可选 qv_min 做流动性下限。

实测（1000 USDT、next_open、converge 4、taker 出场、crypto-anchor prev、资金费 live）：
  IS 2024-2025 +108,006% / 夏普 3.023 / MDD 37.50%
  OOS 2026    +1,163.82% / 夏普 2.282 / MDD 42.71%
⚠️ 单件 MDD 37~43%，**不可单独上线**；价值在「与 v1 不相关」。容量约 400 万 USDT
   （hold=12 变体曾因单笔名义 99.6 万超交易所末档 80 万被引擎拒跑）。
"""

CONFIG = {
    "name": "crypto_momo_4h_v1",
    "market": "crypto",
    "desc": "4h 绝对动量做多：30 根涨幅 > 50% 开多、持 18 根、5 槽位（Magic ISOI v1 的互补腿）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": ["crypto:1000BONKUSDT,1000FLOKIUSDT,1000PEPEUSDT,1000SATSUSDT,1000SHIBUSDT,1MBABYDOGEUSDT,AAVEUSDT,ACTUSDT,ADAUSDT,AIAUSDT,AKEUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ARPAUSDT,ASTERUSDT,AVAXUSDT,AVNTUSDT,BANKUSDT,BCHUSDT,BEATUSDT,BNBUSDT,BOMEUSDT,BTCUSDT,CFXUSDT,COAIUSDT,COMPUSDT,CRVUSDT,CYBERUSDT,DASHUSDT,DOGEUSDT,DOGSUSDT,DOTUSDT,DYDXUSDT,ENAUSDT,ETCUSDT,ETHFIUSDT,ETHUSDT,FARTCOINUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GIGGLEUSDT,HBARUSDT,HYPEUSDT,IDUSDT,INJUSDT,IOUSDT,KAITOUSDT,LABUSDT,LAYERUSDT,LINKUSDT,LTCUSDT,MASKUSDT,MOODENGUSDT,MOVEUSDT,MTLUSDT,MUSDT,MYXUSDT,NEARUSDT,NEIROUSDT,NOTUSDT,ONDOUSDT,OPUSDT,ORDIUSDT,PAXGUSDT,PENGUUSDT,PEOPLEUSDT,PIPPINUSDT,PNUTUSDT,POPCATUSDT,PUMPUSDT,RAVEUSDT,RIVERUSDT,RUNEUSDT,SEIUSDT,SIRENUSDT,SOLUSDT,SPKUSDT,SUIUSDT,TAOUSDT,TIAUSDT,TRBUSDT,TRUMPUSDT,UNIUSDT,USUALUSDT,VIRTUALUSDT,WIFUSDT,WLDUSDT,WLFIUSDT,XLMUSDT,XPLUSDT,XRPUSDT,ZECUSDT,ZROUSDT"],
    "crypto_columns": ["qv20"],
    "bars_warmup_bars": 800,
    "params": {
        "weight": 0.15,
        "leverage": 2.0,
        "momo_enter": 0.50,
        "momo_hold": 18,
        "momo_pos": 5,
        "momo_lb": 30,
        "qv_min": 0.0,
        "btc_gate": 0.0,
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    w = float(CONFIG["params"]["weight"])
    lev = float(CONFIG["params"]["leverage"])
    ent = float(CONFIG["params"]["momo_enter"])
    hold = int(CONFIG["params"]["momo_hold"])
    maxp = int(CONFIG["params"]["momo_pos"])
    lb = int(CONFIG["params"]["momo_lb"])
    qvmin = float(CONFIG["params"]["qv_min"])
    gate = float(CONFIG["params"]["btc_gate"])

    b = ctx.sql("SELECT ts_code, time, close, qv20 FROM bars ORDER BY ts_code, time")
    b["time"] = pd.to_datetime(b["time"])
    C = b.pivot_table(index="time", columns="ts_code", values="close", aggfunc="last").sort_index()
    Q = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last").reindex(C.index)
    R = C / C.shift(lb) - 1.0
    if gate > 0 and "BTCUSDT" in C.columns:
        btc = C["BTCUSDT"]
        bma = btc / btc.rolling(300, min_periods=100).mean() - 1.0
        allow = (bma > 0).to_numpy()
    else:
        allow = np.ones(len(C), dtype=bool)

    idx = list(C.index)
    syms = list(C.columns)
    pos = {s: i for i, s in enumerate(syms)}
    rv = R.to_numpy(dtype=float)
    qv = Q.to_numpy(dtype=float)
    st = np.zeros_like(rv, dtype=np.int8)
    held = {}
    for t in range(len(idx)):
        if not allow[t]:
            held = {}
            continue
        for s in list(held):
            held[s] += 1
            if held[s] >= hold:
                del held[s]
            else:
                st[t, pos[s]] = 1
        if len(held) < maxp:
            cand = []
            for s in syms:
                if s in held:
                    continue
                v = rv[t, pos[s]]
                if v != v or v <= ent:
                    continue
                if qvmin > 0:
                    q = qv[t, pos[s]]
                    if q != q or q < qvmin:
                        continue
                cand.append((v, s))
            cand.sort(reverse=True)
            for v, s in cand[: maxp - len(held)]:
                held[s] = 0
                st[t, pos[s]] = 1

    frames = []
    for s in syms:
        frames.append(pd.DataFrame({"ts_code": s, "time": idx, "signal": st[:, pos[s]],
                                    "st": np.ones(len(idx), dtype=np.int8)}))
    g = pd.concat(frames, ignore_index=True)
    tbl = ctx.stage("sig_raw", g)
    fp = tbl.replace("'", "''")
    return ctx.sql_signal("""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig, 1 AS stt, %s AS wt
      FROM '%s' WHERE ts_code IS NOT NULL AND time IS NOT NULL
    ), seq AS (
      SELECT ts_code, time, sig, stt, wt,
             lag(sig) OVER (PARTITION BY ts_code ORDER BY time) AS prev FROM s
    ), edges AS (
      SELECT ts_code, time, stt, wt,
             CASE WHEN sig <> 0 AND (prev IS NULL OR prev = 0 OR sign(sig) <> sign(prev)) THEN sig
                  WHEN sig =  0 AND prev IS NOT NULL AND prev <> 0 THEN 0
                  ELSE NULL END AS signal
      FROM seq
    )
    SELECT ts_code, time, signal, %s AS weight,
           %s AS leverage, 100 AS prio
    FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, %s, %s, 100 FROM bars GROUP BY ts_code
    """ % (str(float(w)), fp, str(float(w)), str(float(lev)), str(float(w)), str(float(lev))))
