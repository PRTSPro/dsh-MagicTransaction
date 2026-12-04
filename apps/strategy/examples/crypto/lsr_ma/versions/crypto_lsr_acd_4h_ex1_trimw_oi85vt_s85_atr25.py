# -*- coding: utf-8 -*-
"""crypto_lsr_acd_4h_ex1_trimw —— 自包含版（信号在策略内重算，不读任何外部 parquet）。

数据来源：bars（4h 的 close/high/low）+ 引擎可选列 lsr_last / oi_last（最近一笔 metrics_5m 值）。
指标口径与 工作区/策略_20261203/生成_ex1信号.py 逐字对齐：
  lsr_pct = lsr_last 的 rolling(300, min_periods=100).rank(pct=True)
  oi_pct  同上；oi_chg24 = oi_last / oi_last.shift(6) - 1（4h 网格 6 根 = 24h）
  atr_frac = ATR14/close；btc_ret24 = btc/btc.shift(6)-1；btc_ma = btc/btc.rolling(300).mean()-1
季度排除在策略内重算（回看 720 根 + 前瞻 6 根），与 排除台账.json 实测 8/8 一致。

相对正式件 crypto_lsr_acd_4h_ex1_trimw 只有两处改动：
  1) short_enter_oi 0.90 -> 0.85（与迭代件 ..._oi85 同值）。模块常量 SHORT_ENTER_OI 仍为 0.90，
     它只被 _edge_score 的季度排除评分使用，跟着改会连带改变品种池与多头信号。
  2) short_mode：空头腿三选一 —— 0 = 原空腿（oi85 的口径）、1 = 换成新空腿（**本件注册口径**）、
     2 = 两条空腿取并集（父版 ..._fuse 的口径）。新空腿 = lsr_pct>=0.85 开空、
     lsr_pct<=0.60 平、2.0xATR14 止损（原始单腿件是 0.90，见 lsr/versions/crypto_lsr_short_4h）。
     本件把旧空腿整套（oi>=0.85 + oi_chg>0 + 三道 BTC/ATR 闸 + oi<=0.55 出场 + 2.5ATR）
     停用、换新空腿并把阈值降到 0.85 补回敞口 —— 实测 IS/全窗三项指标齐升、MDD 降 1.67pp。
  3) 新增市场波动率目标化 _vol_scale：k(t) = clip(ref / vol60, vt_lo, vt_hi)，
     其中 vol60 = 等权 10 币 4h 篮子按 UTC 日聚合后的 60 日已实现波动，
     ref = 该 vol 序列的扩张中位数（min_periods=120），全部只向后看（序列再 shift(1) 且索引后移一天，
     实际滞后 2 个完整日）；weight = 原始 weight x k(t)。它只改**每个信号行给的 weight**，
     不改任何入场/出场判定，所以信号边沿与正式件逐位相同。
"""
CONFIG = {
    "name": "crypto_lsr_acd_4h_ex1_trimw_oi85vt_s85_atr25",
    "market": "crypto",
    "desc": "LSR 反转 + MA 分档 + OI 闸 0.85 + 波动率目标化 + 单空腿（2.5ATR 止损）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,ADAUSDT,LINKUSDT,NEARUSDT,ZECUSDT"],
    "crypto_columns": ["lsr_last", "oi_last"],
    "bars_warmup_bars": 800,
    "params": {
        "weight": 0.15,
        "weight_bear": 0.18,
        "leverage": 2.0,
        "trim_at": 0.0217,
        "trim_frac": 0.3333333333,
        "lookback": 720,
        "exclude_n": 1,
        "short_enter_lsr": 0.80,
        "short_enter_oi": 0.85,
        "short_require_oi_chg": True,
        "short_atr_max": 0.0592,
        "short_btc_ret24_max": 0.05,
        "short_btc_ma_max": 0.10,
        "vt_on": 1.0,
        "vt_win": 60.0,
        "vt_lo": 0.5,
        "vt_hi": 1.35,
        "short_mode": 1.0,
        "new_enter_lsr": 0.85,
        "new_exit_lsr": 0.60,
        "new_atr_mult": 2.5,
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}

SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
        "DOGEUSDT", "ADAUSDT", "LINKUSDT", "NEARUSDT", "ZECUSDT"]

WIN, MINP, LAG, ATR_N, H, ATR_MULT = 300, 100, 6, 14, 6, 2.50
LONG_ENTER, LONG_EXIT = 0.15, 0.55
SHORT_ENTER_LSR, SHORT_ENTER_OI, SHORT_EXIT_OI = 0.80, 0.90, 0.55
SHORT_EXIT_PROFIT, SHORT_EXIT_UNDER = 0.30, 0.65
SHORT_ATR_MAX, SHORT_BTC_RET24_MAX, SHORT_BTC_MA_MAX = 0.0592, 0.05, 0.10

_QDATES = ["2022-01-01", "2022-04-01", "2022-07-01", "2022-10-01",
           "2023-01-01", "2023-04-01", "2023-07-01", "2023-10-01",
           "2024-01-01", "2024-04-01", "2024-07-01", "2024-10-01",
           "2025-01-01", "2025-04-01", "2025-07-01", "2025-10-01",
           "2026-01-01", "2026-04-01", "2026-07-01", "2026-10-01"]


def _panels(b):
    btc = b[b["ts_code"] == "BTCUSDT"].sort_values("time").set_index("time")
    bc = btc["close"].astype(float)
    btb = pd.DataFrame({"btc_ma": bc / bc.rolling(WIN, min_periods=MINP).mean() - 1.0,
                        "btc_ret24": bc / bc.shift(LAG) - 1.0})
    out = {}
    for s in SYMS:
        g = b[b["ts_code"] == s].sort_values("time").set_index("time")
        if len(g) == 0:
            continue
        o = pd.DataFrame(index=g.index)
        o["close"] = g["close"].astype(float)
        tr = pd.concat([g["high"] - g["low"],
                        (g["high"] - g["close"].shift()).abs(),
                        (g["low"] - g["close"].shift()).abs()], axis=1).max(axis=1)
        o["atr_frac"] = tr.rolling(ATR_N).mean() / o["close"]
        o["lsr_pct"] = g["lsr_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["oi_pct"] = g["oi_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["oi_chg24"] = g["oi_last"].astype(float) / g["oi_last"].astype(float).shift(LAG) - 1.0
        o["btc_ret24"] = btb["btc_ret24"].reindex(o.index)
        o["btc_ma"] = btb["btc_ma"].reindex(o.index)
        out[s] = o
    return out


def _edge_score(d, t0, lookback):
    pos = d.index.searchsorted(t0)
    a = max(0, pos - lookback); bb = pos - H
    if bb - a < 200:
        return np.nan
    w = d.iloc[a:bb]
    fwd = w["close"].shift(-H) / w["close"] - 1.0
    ok = fwd.notna()
    if ok.sum() < 100:
        return np.nan
    base = float(fwd[ok].mean())
    lc = ok & (w["lsr_pct"] <= LONG_ENTER)
    sc = ok & (w["lsr_pct"] >= SHORT_ENTER_LSR) & (w["oi_pct"] >= SHORT_ENTER_OI) & (w["oi_chg24"] > 0)
    lg = float(fwd[lc].mean()) if lc.sum() >= 25 else np.nan
    sh = float(fwd[sc].mean()) if sc.sum() >= 5 else np.nan
    le = (lg - base) if lg == lg else np.nan
    se = (base - sh) if sh == sh else np.nan
    return le + 0.5 * se if le == le else np.nan


def _selections(P, lookback, n_excl):
    out = {}
    for q in _QDATES:
        t0 = pd.to_datetime(q)
        sc = {}
        for s in SYMS:
            if s not in P:
                continue
            v = _edge_score(P[s], t0, lookback)
            if v == v:
                sc[s] = v
        if len(sc) < 8:
            continue
        ser = pd.Series(sc).sort_values()
        bad = [k for k, v in ser.items() if v < 0][:n_excl]
        out[t0] = set(SYMS) - set(bad)
    return out


def _mask_for(idx, s, sel):
    """默认全开，只在「该季被排除」的区间内关闭 —— 与 修正_4h与1h.py::mask_for 同语义。"""
    m = np.ones(len(idx), dtype=bool)
    t0s = sorted(sel.keys())
    for i, t0 in enumerate(t0s):
        if s in sel[t0]:
            continue
        if i + 1 < len(t0s):
            m[(idx >= t0) & (idx < t0s[i + 1])] = False
        else:
            m[idx >= t0] = False
    return m


def _machine(d, ok, P):
    L_ = d["lsr_pct"].to_numpy(float); O_ = d["oi_pct"].to_numpy(float); dO = d["oi_chg24"].to_numpy(float)
    C_ = d["close"].to_numpy(float); A_ = d["atr_frac"].to_numpy(float)
    b25 = d["btc_ret24"].to_numpy(float); bm = d["btc_ma"].to_numpy(float)
    n = len(d); x = np.zeros(n, np.int8)
    lo = sh = sn = 0
    lo_p = lo_a = sh_p = sh_a = sn_p = sn_a = np.nan
    mode = int(round(float(P["short_mode"])))
    for tpi in range(n):
        a = A_[tpi]
        if lo == 1:
            if lo_p == lo_p and lo_a == lo_a and (lo_p - C_[tpi]) / lo_p >= ATR_MULT * lo_a:
                lo = 0
            elif L_[tpi] == L_[tpi] and L_[tpi] >= LONG_EXIT:
                lo = 0
        else:
            if ok[tpi] and L_[tpi] == L_[tpi] and L_[tpi] <= LONG_ENTER:
                lo = 1; lo_p = C_[tpi]; lo_a = a
        if sh == 1:
            if sh_p == sh_p and sh_a == sh_a and (C_[tpi] - sh_p) / sh_p >= ATR_MULT * sh_a:
                sh = 0
            else:
                theta = SHORT_EXIT_PROFIT if (sh_p == sh_p and C_[tpi] < sh_p) else SHORT_EXIT_UNDER
                if (L_[tpi] == L_[tpi] and L_[tpi] <= theta) or (O_[tpi] == O_[tpi] and O_[tpi] <= SHORT_EXIT_OI):
                    sh = 0
        else:
            oi_ok = (O_[tpi] == O_[tpi] and O_[tpi] >= P["short_enter_oi"]
                     and (not P["short_require_oi_chg"] or (dO[tpi] == dO[tpi] and dO[tpi] > 0)))
            if ok[tpi] and (L_[tpi] == L_[tpi] and L_[tpi] >= P["short_enter_lsr"]) and oi_ok:
                gated = ((a == a and a >= P["short_atr_max"])
                         or (b25[tpi] == b25[tpi] and b25[tpi] > P["short_btc_ret24_max"])
                         or (bm[tpi] == bm[tpi] and bm[tpi] > P["short_btc_ma_max"]))
                if not gated:
                    sh = 1; sh_p = C_[tpi]; sh_a = a
        if sn == 1:
            if sn_p == sn_p and sn_a == sn_a and (C_[tpi] - sn_p) / sn_p >= P["new_atr_mult"] * sn_a:
                sn = 0
            elif L_[tpi] == L_[tpi] and L_[tpi] <= P["new_exit_lsr"]:
                sn = 0
        else:
            if ok[tpi] and L_[tpi] == L_[tpi] and L_[tpi] >= P["new_enter_lsr"]:
                sn = 1; sn_p = C_[tpi]; sn_a = a
        s = sh
        if mode == 1:
            s = sn
        elif mode == 2:
            s = 1 if (sh == 1 or sn == 1) else 0
        x[tpi] = lo - s
    return x


def _st_series(d):
    c = d["close"]
    ma7 = c.rolling(7).mean(); ma21 = c.rolling(21).mean(); ma60 = c.rolling(60).mean()
    st = pd.Series(2, index=c.index, dtype=int)
    st[(ma7 > ma21) & (ma21 > ma60)] = 0
    st[(ma7 < ma21) & (ma21 < ma60)] = 1
    st[c.isna() | ma60.isna()] = 2
    return st


def _vol_scale(b, vol_win, lo, hi):
    """Causal scale k(t) = clip(ref / vol60, lo, hi), ref = expanding median of vol60.

    Daily UTC aggregation of the equal-weight 4h basket; both vol and ref use only
    complete days strictly before the bar's day (shift 1).
    """
    cl = b.pivot_table(index="time", columns="ts_code", values="close", aggfunc="last").sort_index()
    r4 = cl.pct_change()
    basket = r4.mean(axis=1)
    day = basket.index.floor("D")
    d = basket.groupby(day).apply(lambda x: float(np.prod(1.0 + x.dropna()) - 1.0))
    d.index = pd.to_datetime(d.index)
    vol = d.rolling(int(vol_win), min_periods=20).std()
    ref = vol.expanding(min_periods=120).median()
    k = (ref / vol).clip(lo, hi)
    k = k.shift(1)
    k.index = k.index + pd.Timedelta(days=1)
    return k


def signals(ctx):
    w0 = float(CONFIG["params"]["weight"])
    wb = float(CONFIG["params"].get("weight_bear") or w0)
    lev = float(CONFIG["params"]["leverage"])
    lb = int(CONFIG["params"].get("lookback") or 720)
    ne = int(CONFIG["params"].get("exclude_n") or 1)

    b = ctx.sql("SELECT ts_code, time, high, low, close, lsr_last, oi_last"
                " FROM bars ORDER BY ts_code, time")
    b["time"] = pd.to_datetime(b["time"])
    P = _panels(b)
    sel = _selections(P, lb, ne)

    vt_on = float(CONFIG["params"].get("vt_on") or 0.0)
    if vt_on > 0:
        K = _vol_scale(b, float(CONFIG["params"].get("vt_win") or 60.0),
                       float(CONFIG["params"].get("vt_lo") or 0.5),
                       float(CONFIG["params"].get("vt_hi") or 2.0))
    else:
        K = None

    p0 = str(CONFIG["period"][0])
    t0 = pd.to_datetime("%s-%s-%s" % (p0[0:4], p0[4:6], p0[6:8]))
    SP = {k: CONFIG["params"][k] for k in
          ("short_enter_lsr", "short_enter_oi", "short_require_oi_chg",
           "short_atr_max", "short_btc_ret24_max", "short_btc_ma_max",
           "short_mode", "new_enter_lsr", "new_exit_lsr", "new_atr_mult")}
    frames = []
    for s in SYMS:
        if s not in P:
            continue
        d = P[s]
        x = _machine(d, _mask_for(d.index, s, sel), SP)
        st = _st_series(d)
        fr = pd.DataFrame({"ts_code": s, "time": d.index, "signal": x, "st": st.values})
        if K is not None:
            kk = K.reindex(pd.to_datetime(d.index).floor("D")).to_numpy(float)
            kk = np.where(np.isfinite(kk), kk, 1.0)
            w = np.where(st.values == 1, wb, w0) * kk
            fr["wt"] = w
        else:
            fr["wt"] = np.where(st.values == 1, wb, w0)
        frames.append(fr[fr["time"] >= t0])
    g = pd.concat(frames, ignore_index=True)
    tbl = ctx.stage("sig_raw", g)
    fp = tbl.replace("'", "''")
    return ctx.sql_signal("""
    WITH s AS (
      SELECT ts_code, time, CAST(signal AS INTEGER) AS sig, CAST(st AS INTEGER) AS stt,
             CAST(wt AS DOUBLE) AS wt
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
    SELECT ts_code, time, signal, wt AS weight,
           %s AS leverage, 100 AS prio
    FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0, %s, %s, 100 FROM bars GROUP BY ts_code
    """ % (fp, str(float(lev)), str(float(w0)), str(float(lev))))


def manage(ctx):
    ta = float(CONFIG["params"].get("trim_at") or 0.0)
    if ta <= 0:
        return None
    F = float(CONFIG["params"].get("trim_frac") or (1.0 / 3.0))
    st = ctx.st if isinstance(ctx.st, dict) else None
    done = st.setdefault("trimmed", set()) if st is not None else set()
    for s in ctx.held:
        p = ctx.pos(s)
        if p is None:
            continue
        key = (str(s), str(p.get("entry_time")))
        if key in done:
            continue
        ep = float(p["entry_price"]); mp = float(p["mark_price"])
        if ep <= 0 or mp <= 0:
            continue
        ret = (mp / ep - 1.0) if p["direction"] == "long" else (ep / mp - 1.0)
        if ret < ta:
            continue
        ctx.reduce(s, F, reason="减档 %.4f" % F)
        done.add(key)
    return None