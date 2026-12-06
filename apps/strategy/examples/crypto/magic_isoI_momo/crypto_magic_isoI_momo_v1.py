# -*- coding: utf-8 -*-
"""
Magic ISOI + Momo v1 —— 4h 拥挤度反向（两腿）+ 4h 绝对动量（第三腿），单账户合并。

基线 = 已注册的 Magic ISOI v1（IS 2.361743 / OOS 2.448455 / 全窗 2.339471，MDD 16.29%）。
本件在它之上并入一条动量腿（老板 2026-12-05 令：回到合并单一策略）：

  1) 备选池按季度滚动刷新（每季首日按过去 6 个月均成交额取前 30，PIT）；
  2) 交易池 = 固定 5 + 浮动 5（qv20 名次规则，事件驱动）；
  3) 浮动槽单笔权重 weight_float 0.18；
  4) 新空腿出场线 0.65；
  5) 多头 BTC 趋势闸（只在 BTC 站上 300 根均线时做多）；
  6) 空头持久确认按市场状态切换（上行市要求连续 3 根、下行市第一根即可）；
  7) **动量腿（第三腿）**：每根 4h bar 算过去 momo_lb(30) 根涨幅，> momo_enter(0.50) 且未持仓
     ⇒ 做多；最多 momo_pos(5) 槽，每槽 momo_weight(0.0225)，持有 momo_hold(18) 根后无条件平仓。
     平仓后该标的必须先让涨幅跌破门槛、再从上方突破，才允许重开（armed 语义）——
     这一条是防止「平仓当根立刻重开」把固定持有期变成无限持有（原版踩过，见 .NOTES.md §四）。

动量腿与 iso 腿**互斥**：iso 有信号的标的不参与动量腿（避免同一 (ts_code, time) 重复写行）。

口径：本金 1000 USDT、fill-mode next_open、converge 4、exit-fill taker、crypto-anchor prev、
资金费 live、逐仓、杠杆 2x（只作保证金效率，名义由 weight 决定）。

实测（注册位）：IS 2024-2025 +1060.69% / 3.134411 / 15.63%；
OOS 2026 +168.75% / 2.699608 / 13.82%；全窗 2024-01~2026-12 +2909.14% / 2.930989 / 15.63%（verdict 合格）。
"""

CONFIG = {
    "name": "crypto_magic_isoI_momo_v1",
    "market": "crypto",
    "desc": "Magic ISOI + Momo v1：两腿拥挤度反向 + 第三腿 4h 绝对动量（单账户合并）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261118"],
    "funding": "live",
    "universe": ["crypto:1000BONKUSDT,1000FLOKIUSDT,1000PEPEUSDT,1000SATSUSDT,1000SHIBUSDT,1MBABYDOGEUSDT,AAVEUSDT,ACTUSDT,ADAUSDT,AIAUSDT,AKEUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ARPAUSDT,ASTERUSDT,AVAXUSDT,AVNTUSDT,BANKUSDT,BCHUSDT,BEATUSDT,BNBUSDT,BOMEUSDT,BTCUSDT,CFXUSDT,COAIUSDT,COMPUSDT,CRVUSDT,CYBERUSDT,DASHUSDT,DOGEUSDT,DOGSUSDT,DOTUSDT,DYDXUSDT,ENAUSDT,ETCUSDT,ETHFIUSDT,ETHUSDT,FARTCOINUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GIGGLEUSDT,HBARUSDT,HYPEUSDT,IDUSDT,INJUSDT,IOUSDT,KAITOUSDT,LABUSDT,LAYERUSDT,LINKUSDT,LTCUSDT,MASKUSDT,MOODENGUSDT,MOVEUSDT,MTLUSDT,MUSDT,MYXUSDT,NEARUSDT,NEIROUSDT,NOTUSDT,ONDOUSDT,OPUSDT,ORDIUSDT,PAXGUSDT,PENGUUSDT,PEOPLEUSDT,PIPPINUSDT,PNUTUSDT,POPCATUSDT,PUMPUSDT,RAVEUSDT,RIVERUSDT,RUNEUSDT,SEIUSDT,SIRENUSDT,SOLUSDT,SPKUSDT,SUIUSDT,TAOUSDT,TIAUSDT,TRBUSDT,TRUMPUSDT,UNIUSDT,USUALUSDT,VIRTUALUSDT,WIFUSDT,WLDUSDT,WLFIUSDT,XLMUSDT,XPLUSDT,XRPUSDT,ZECUSDT,ZROUSDT"],
    "crypto_columns": ["lsr_last", "oi_last", "qv20", "taker_buy_ratio", "top_lsr_last"],
    "bars_warmup_bars": 800,
    "params": {
        "weight": 0.15,
        "weight_bear": 0.18,
        "leverage": 2.0,
        "trim_at": 0.0217,
        "trim_frac": 0.3333333333,
        # --- third leg: 4h absolute momentum (long only) ---
        "momo_on": 1.0,           # 1 = 开启动量腿（本件默认开）
        "momo_enter": 0.50,       # 30-bar return threshold
        "momo_hold": 18,          # bars held
        "momo_pos": 5,            # max concurrent momentum slots
        "momo_weight": 0.0225,    # weight per momentum slot
        "momo_lb": 30,            # lookback bars for the return
        "iso_scale": 1.0,         # scale existing legs' weight (1 = unchanged)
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
        "new_exit_lsr": 0.65,
        "new_atr_mult": 2.5,
        "er_win": 120.0,
        "er_enter": 0.20,
        "er_exit": 0.12,
        "qv_min": 10000000.0,
        "n_active": 10.0,
        # 0 = 关；0.5 = 报分布 + 三条硬闸（不超上限 / 无空池 / 必须能凑满过）；1 = 严格"恒 10"
        # 实测：er_enter=0.20 在 30 币池上是第 90 百分位（全样本 ER 中位 0.091、p90 0.201），
        # 只有 15.1% 的 bar 能凑满 5 个浮动 => "恒 10" 达不到，缺省只能取 0.5。
        "pool_check": 0.5,
        # 1 = 浮池永远补满 5 个（不足时按 ER 从高到低补，可低于 er_enter）；0 = 宁缺毋滥
        "pool_fill": 0.0,
        # pool_mode: 0 = ER 趋势状态（v2 口径）；1 = 成交额名次 + 替换保证金（v3 口径）
        "pool_mode": 1.0,
        "qv_enter_rank": 5.0,
        "qv_exit_rank": 10.0,
        "qv_margin": 2.0,
        # vt_core=1 时波动率目标化改用"核心 10 币"篮子（与静态基准同口径），0=用全部 30 币
        "vt_core": 0.0,
        # pool_exit=1（当前）：掉出池立刻平；0：只闸新开仓，持仓按自己的出场信号走
        "pool_exit": 1.0,
        # 浮动槽位单笔权重；0 = 用 weight（当前口径）
        "weight_float": 0.18,
        # 层1：备选池按季度滚动刷新
        "cand_roll": 1.0,
        "cand_n": 30.0,
        "cand_win_bars": 1080.0,   # 6 个月 = 180 天 x 6 根/天
        "cand_min_bars": 500.0,
        "cand_every_m": 3.0,   # 备选池刷新间隔（月）：3=季度 / 1=月度 / 6=半年
        "edge_min": 0.0,
        "long_enter": 0.15,
        "long_exit": 0.55,
        "long_atr_mult": 2.5,
        "new_require_oi": 0.0,    # 1 = 新空腿额外要求 OI 分位 >= new_oi_min（拥挤度条件）
        "new_oi_min": 0.90,
        "new_require_oi_chg": 0.0,
        "long_btc_gate": 1.0,   # 1 = 多头只在 BTC 上 300 根均线时开
        "long_trail": 0.0,      # 1 = 多头用跟踪止损（峰值回撤 k*ATR）
        "long_trail_k": 2.5,
        "long_tbr_max": 1.01,    # 多头要求 tbr 分位 <= 该值（1.01 = 关）
        "short_tbr_min": -0.01,  # 新空腿要求 tbr 分位 >= 该值（-0.01 = 关）
        "long_btc_min": 0.0,     # 多头闸的 btc_ma 门槛（0 = 站上 300 根均线）
        "short_btc_gate": 0.0,   # 1 = 新空腿只在 BTC 跌破 300 根均线时开
        "btc_ma_win": 300.0,     # BTC 趋势闸用的均线根数
        "long_btc_soft": 0.0,    # >0 = 多头按 btc_ma 线性分档（该值 = 给满权重所需的 btc_ma）
        "min_obs": 600.0,          # lsr 观测少于该根数就不开仓（0 = 关）
        "short_bounce_k": 0.0,   # >0：lsr 衰减后还要价格反弹 k*ATR 才平空（让右尾跑）
        "short_ma_gate": 0.0,    # M1 价格确认：收盘 < MA21 才做空
        "short_top_max": 1.01,   # M2 大户确认：大户多空比分位 <= 该值才做空
        "short_dwell": 3.0,      # M3 持久确认：lsr 连续 >= 入场线 的根数
        "short_dwell_regime": 1.0,  # 1 = 持久确认只在 BTC 上行时要求（跌市立即做空）       # pool_mode=3 时，浮槽只收 edge 评分高于该值的币
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}

SYMS = ["1000BONKUSDT","1000FLOKIUSDT","1000PEPEUSDT","1000SATSUSDT","1000SHIBUSDT","1MBABYDOGEUSDT","AAVEUSDT","ACTUSDT","ADAUSDT","AIAUSDT","AKEUSDT","APEUSDT","APTUSDT","ARBUSDT","ARKUSDT","ARPAUSDT","ASTERUSDT","AVAXUSDT","AVNTUSDT","BANKUSDT","BCHUSDT","BEATUSDT","BNBUSDT","BOMEUSDT","BTCUSDT","CFXUSDT","COAIUSDT","COMPUSDT","CRVUSDT","CYBERUSDT","DASHUSDT","DOGEUSDT","DOGSUSDT","DOTUSDT","DYDXUSDT","ENAUSDT","ETCUSDT","ETHFIUSDT","ETHUSDT","FARTCOINUSDT","FETUSDT","FILUSDT","GALAUSDT","GASUSDT","GIGGLEUSDT","HBARUSDT","HYPEUSDT","IDUSDT","INJUSDT","IOUSDT","KAITOUSDT","LABUSDT","LAYERUSDT","LINKUSDT","LTCUSDT","MASKUSDT","MOODENGUSDT","MOVEUSDT","MTLUSDT","MUSDT","MYXUSDT","NEARUSDT","NEIROUSDT","NOTUSDT","ONDOUSDT","OPUSDT","ORDIUSDT","PAXGUSDT","PENGUUSDT","PEOPLEUSDT","PIPPINUSDT","PNUTUSDT","POPCATUSDT","PUMPUSDT","RAVEUSDT","RIVERUSDT","RUNEUSDT","SEIUSDT","SIRENUSDT","SOLUSDT","SPKUSDT","SUIUSDT","TAOUSDT","TIAUSDT","TRBUSDT","TRUMPUSDT","UNIUSDT","USUALUSDT","VIRTUALUSDT","WIFUSDT","WLDUSDT","WLFIUSDT","XLMUSDT","XPLUSDT","XRPUSDT","ZECUSDT","ZROUSDT"]

FIXED5 = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
CAND = [s for s in SYMS if s not in FIXED5]
FLOAT_N = 5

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
    _bw = int(float(CONFIG["params"].get("btc_ma_win") or WIN))
    btb = pd.DataFrame({"btc_ma": bc / bc.rolling(_bw, min_periods=MINP).mean() - 1.0,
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
        o["tbr_pct"] = g["taker_buy_ratio"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["n_obs"] = g["lsr_last"].notna().cumsum().astype(float)
        o["ma21"] = o["close"].rolling(21).mean()
        o["top_pct"] = g["top_lsr_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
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


def _machine(d, ok, P, blk=None):
    L_ = d["lsr_pct"].to_numpy(float); O_ = d["oi_pct"].to_numpy(float); dO = d["oi_chg24"].to_numpy(float)
    C_ = d["close"].to_numpy(float); A_ = d["atr_frac"].to_numpy(float)
    b25 = d["btc_ret24"].to_numpy(float); bm = d["btc_ma"].to_numpy(float)
    TB_ = d["tbr_pct"].to_numpy(float)
    NO_ = d["n_obs"].to_numpy(float)
    MA21_ = d["ma21"].to_numpy(float)
    TP_ = d["top_pct"].to_numpy(float)
    _dwell = int(float(P["short_dwell"]))
    _cnt = 0
    n = len(d); x = np.zeros(n, np.int8)
    lo = sh = sn = 0
    lo_p = lo_a = sh_p = sh_a = sn_p = sn_a = np.nan
    lo_pk = np.nan
    sn_lo = np.nan
    mode = int(round(float(P["short_mode"])))
    blk_ = ok if blk is None else blk
    for tpi in range(n):
        a = A_[tpi]
        if not ok[tpi] or NO_[tpi] < float(P["min_obs"]):
            lo = 0; sh = 0; sn = 0
            x[tpi] = 0
            continue
        if lo == 1:
            if int(P["long_trail"]) > 0:
                if C_[tpi] > lo_pk:
                    lo_pk = C_[tpi]
                if (lo_pk - C_[tpi]) / lo_pk >= float(P["long_trail_k"]) * lo_a:
                    lo = 0
            elif lo_p == lo_p and lo_a == lo_a and (lo_p - C_[tpi]) / lo_p >= float(P["long_atr_mult"]) * lo_a:
                lo = 0
            if lo == 1 and L_[tpi] == L_[tpi] and L_[tpi] >= float(P["long_exit"]):
                lo = 0
        else:
            _btc_ok = True
            if int(P["long_btc_gate"]) > 0:
                _btc_ok = (bm[tpi] == bm[tpi] and bm[tpi] > float(P["long_btc_min"]))
            _tb_ok = (TB_[tpi] == TB_[tpi] and TB_[tpi] <= float(P["long_tbr_max"]))
            if blk_[tpi] and _btc_ok and _tb_ok and L_[tpi] == L_[tpi] and L_[tpi] <= float(P["long_enter"]):
                lo = 1; lo_p = C_[tpi]; lo_a = a; lo_pk = C_[tpi]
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
            if blk_[tpi] and (L_[tpi] == L_[tpi] and L_[tpi] >= P["short_enter_lsr"]) and oi_ok:
                gated = ((a == a and a >= P["short_atr_max"])
                         or (b25[tpi] == b25[tpi] and b25[tpi] > P["short_btc_ret24_max"])
                         or (bm[tpi] == bm[tpi] and bm[tpi] > P["short_btc_ma_max"]))
                if not gated:
                    sh = 1; sh_p = C_[tpi]; sh_a = a
        if sn == 1:
            if C_[tpi] < sn_lo:
                sn_lo = C_[tpi]
            if sn_p == sn_p and sn_a == sn_a and (C_[tpi] - sn_p) / sn_p >= P["new_atr_mult"] * sn_a:
                sn = 0
            elif L_[tpi] == L_[tpi] and L_[tpi] <= P["new_exit_lsr"]:
                _bk = float(P["short_bounce_k"])
                if _bk <= 0.0:
                    sn = 0
                elif sn_lo == sn_lo and sn_a == sn_a and (C_[tpi] - sn_lo) / sn_lo >= _bk * sn_a:
                    sn = 0
        else:
            _cnt = _cnt + 1 if (L_[tpi] == L_[tpi] and L_[tpi] >= P["new_enter_lsr"]) else 0
            _oi_ok = True
            if float(P["new_require_oi"]) > 0.5:
                _oi_ok = (O_[tpi] == O_[tpi] and O_[tpi] >= float(P["new_oi_min"]))
            if float(P["new_require_oi_chg"]) > 0.5:
                _oi_ok = _oi_ok and (dO[tpi] == dO[tpi] and dO[tpi] > 0)
            _tb2_ok = (TB_[tpi] == TB_[tpi] and TB_[tpi] >= float(P["short_tbr_min"]))
            if int(P["short_ma_gate"]) > 0:
                _tb2_ok = _tb2_ok and (MA21_[tpi] == MA21_[tpi] and C_[tpi] < MA21_[tpi])
            _tp_ok = (TP_[tpi] == TP_[tpi] and TP_[tpi] <= float(P["short_top_max"]))
            _dw_ok = (_cnt >= _dwell) if _dwell > 0 else True
            if int(P["short_dwell_regime"]) > 0 and _dwell > 0:
                # 跌市（btc_ma <= 0）不要求等待
                if bm[tpi] == bm[tpi] and bm[tpi] <= 0.0:
                    _dw_ok = True
            if int(P["short_btc_gate"]) > 0:
                _tb2_ok = _tb2_ok and (bm[tpi] == bm[tpi] and bm[tpi] < 0.0)
            if (blk_[tpi] and _oi_ok and _tb2_ok and _tp_ok and _dw_ok
                    and L_[tpi] == L_[tpi] and L_[tpi] >= P["new_enter_lsr"]):
                sn = 1; sn_p = C_[tpi]; sn_a = a; sn_lo = C_[tpi]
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


def _pool_selfcheck(ACT, n_act, strict):
    """活跃数自检（v1 的静默失效就是"算了掩码却没用"，必须变成红）。

    恒做两件事（不论 strict）：
      - 打印活跃数分布（各档根数 / 不足 n_act 的占比 / 首个成熟 bar），不许静默；
      - 三条 fail-closed 硬判据：① 活跃数不得超过 n_act（浮池上限失效 = v1 那个毛病）；
        ② 成熟后不得出现空池；③ 首根成熟 bar 之后不存在"超过上限"。
    strict>0 时再加一条**设计判据**：成熟后每一根都必须恰好 n_act 个（= 设计上"恒 10 币"）。
    """
    cnt = ACT.sum(axis=1)
    v = cnt.to_numpy(int)
    if len(v) == 0:
        raise RuntimeError("活跃池自检失败：池为空")
    if int(v.max()) > n_act:
        raise RuntimeError("活跃池自检失败：活跃标的数最大 %d > 上限 %d（浮池上限失效）"
                           % (int(v.max()), n_act))
    hit = np.flatnonzero(v == n_act)
    if len(hit) == 0:
        print("[pool][warn] 全期没有一根 bar 凑满 %d 个活跃标的（最大 %d）—— 浮池闸过严，"
              "按'不超上限'继续（不是缺陷，但要看见）" % (n_act, int(v.max())))
        return cnt
    i0 = int(hit[0])
    tail = v[i0:]
    if int(tail.min()) == 0:
        raise RuntimeError("活跃池自检失败：%s 之后出现空池" % str(cnt.index[i0])[:19])
    dist = {}
    for x in tail:
        dist[int(x)] = dist.get(int(x), 0) + 1
    short = sum(c for k, c in dist.items() if k < n_act)
    print("[pool] %s 起 %d 根 bar 的活跃数分布：%s；不足 %d 的 %d 根（%.1f%%）；"
          "此前 %d 根为 ER 未成熟期（活跃 %s）"
          % (str(cnt.index[i0])[:19], len(tail),
             " ".join("%d个=%d" % (k, dist[k]) for k in sorted(dist)),
             n_act, short, 100.0 * short / max(1, len(tail)), i0,
             sorted({int(x) for x in v[:i0]}) or "-"))
    bad = np.flatnonzero(tail != n_act)
    if strict and len(bad) > 0:
        j = i0 + int(bad[0])
        raise RuntimeError("活跃池自检失败（strict）：%s 起第 %d 根 bar 活跃标的数 = %d"
                           "（应恒为 %d）；首个异常时刻 %s"
                           % (cnt.index[i0], j - i0 + 1, int(v[j]), n_act, cnt.index[j]))
    return cnt

VT_CORE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
           "DOGEUSDT", "ADAUSDT", "LINKUSDT", "NEARUSDT", "ZECUSDT"]


def _edge_scores(P, lookback, every_m=3.0):
    """每个刷新点、每个标的的 edge 评分（与 _selections 同口径，但把分数留下来）。"""
    every = max(1, int(round(float(every_m))))
    rdates = []
    for y in range(2021, 2028):
        for mo in range(1, 13):
            if (y * 12 + mo) % every == (2022 * 12 + 1) % every:
                rdates.append("%04d-%02d-01" % (y, mo))
    out = {}
    for q in rdates:
        t0 = pd.to_datetime(q)
        sc = {}
        for s in SYMS:
            if s not in P:
                continue
            v = _edge_score(P[s], t0, lookback)
            if v == v:
                sc[s] = v
        if sc:
            out[t0] = sc
    return out


def _pool_rot_edge(b, idx, scores, n_float, edge_min, cand_mask=None):
    """按 edge 评分选浮动 5 槽（季度刷新）。固定 5 恒在。"""
    cols = [s for s in SYMS if s in set(b["ts_code"].unique())]
    t0s = sorted(scores.keys())
    arr = np.zeros((len(idx), len(cols)), dtype=bool)
    pos = {s: i for i, s in enumerate(cols)}
    for k, t0 in enumerate(t0s):
        lo = t0
        hi = t0s[k + 1] if k + 1 < len(t0s) else None
        m = (idx >= lo) if hi is None else ((idx >= lo) & (idx < hi))
        if not m.any():
            continue
        sc = scores[t0]
        cands = [(v, s) for s, v in sc.items() if s not in FIXED5 and v > edge_min]
        cands.sort(reverse=True)
        pick = [s for v, s in cands[:int(n_float)]]
        row = np.zeros(len(cols), dtype=bool)
        for s in FIXED5:
            if s in pos:
                row[pos[s]] = True
        for s in pick:
            if s in pos:
                row[pos[s]] = True
        arr[m] = row
    first = t0s[0]
    pre = idx < first
    if pre.any():
        arr[pre] = arr[np.argmax(idx >= first)]
    df = pd.DataFrame(arr, index=idx, columns=cols)
    print("[edge] 浮动槽按 edge 选：%d 个刷新点" % len(t0s))
    return df.reindex(columns=SYMS).fillna(False).astype(bool)


def _cand_roll(b, idx, n_cand, win_bars, min_bars, every_m=3.0):
    """层 1：按**季度**滚动刷新备选池（PIT，只用刷新日之前的数据）。

    返回 (time x symbol) 布尔帧：该 bar 所属季度里，这个标的是否在备选池内。
    刷新点 = _QDATES（2022-01 起的季初）；首个刷新点之前用**第一个可算出的**季度集合
    （预热段如此，真实回测起点 2024-01 已远超第一个刷新点）。
    """
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last").sort_index()
    qv = qv.reindex(idx).sort_index()
    cols = [s for s in SYMS if s in qv.columns]
    sets = {}
    every = max(1, int(round(float(every_m))))
    rdates = []
    for y in range(2021, 2028):
        for mo in range(1, 13):
            if (y * 12 + mo) % every == (2022 * 12 + 1) % every:
                rdates.append("%04d-%02d-01" % (y, mo))
    for q in rdates:
        t0 = pd.to_datetime(q)
        w = qv[(qv.index < t0) & (qv.index >= t0 - pd.Timedelta(days=1) * 0)]
        w = qv[qv.index < t0].tail(int(win_bars))
        if len(w) == 0:
            continue
        adv = w.mean()
        have = w.notna().sum()
        ok = adv.notna() & (have >= min_bars)
        if int(ok.sum()) < n_cand:
            continue
        top = adv[ok].sort_values(ascending=False).head(int(n_cand))
        sets[t0] = set(top.index)
    if not sets:
        raise RuntimeError("备选池滚动刷新失败：没有任何一个季度凑得出 %d 只" % n_cand)
    t0s = sorted(sets.keys())
    out = np.zeros((len(idx), len(cols)), dtype=bool)
    for k, t0 in enumerate(t0s):
        lo = t0
        hi = t0s[k + 1] if k + 1 < len(t0s) else None
        m = (idx >= lo) if hi is None else ((idx >= lo) & (idx < hi))
        if not m.any():
            continue
        mem = sets[t0]
        row = np.array([c in mem for c in cols], dtype=bool)
        out[m] = row
    # 首个刷新点之前：用第一个季度的集合（预热段，不产生交易）
    first = t0s[0]
    pre = idx < first
    if pre.any():
        row = np.array([c in sets[first] for c in cols], dtype=bool)
        out[pre] = row
    df = pd.DataFrame(out, index=idx, columns=cols)
    print("[cand] 备选池季度刷新：%d 个刷新点，各季有效标的数 %s"
          % (len(t0s), [len(sets[t]) for t in t0s]))
    return df.reindex(columns=SYMS).fillna(False).astype(bool)


def _pool_rot_qv(b, idx, enter_rank, exit_rank, margin, qv_min, cand_mask=None):
    """成交额名次型浮动池（PIT，只用当根及之前的 qv20）。

    规则（事件驱动、不看日历）：
      - 在位者只要 qv20 名次不跌出 exit_rank 就留着（滞回）；
      - 有空位 ⇒ 由名次 <= enter_rank 的候选按名次补上；
      - 满员时**可被替换**：某候选 qv20 >= margin x 最差在位者的 qv20（且名次 <= enter_rank）就顶掉它。
    qv20 是引擎给的 20 根均成交额（4h 网格 = 3.3 天），反应快但吵 ⇒ 用 margin 压换手。
    """
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last")
    QV = qv.reindex(idx).sort_index()
    allc = [s for s in SYMS if s in QV.columns]
    # 名次只在**候选**里排（固定 5 名不参与排序，否则 rank<=5 全被它们占满 —— 实测踩过）
    cols = [s for s in allc if s not in FIXED5]
    Q = QV[cols].to_numpy(float)
    n_c = Q.shape[1]
    ordr = np.argsort(-np.nan_to_num(Q, nan=-1.0), axis=1)
    rk = np.empty_like(ordr)
    np.put_along_axis(rk, ordr, np.arange(n_c)[None, :].repeat(Q.shape[0], 0), axis=1)
    rk = rk + 1.0
    rk[~np.isfinite(Q)] = 1e9
    pos = {s: i for i, s in enumerate(cols)}
    cand_idx = [pos[s] for s in CAND if s in pos]
    n = Q.shape[0]
    act = np.zeros((n, len(cols)), dtype=bool)
    cur = []
    CM = None
    if cand_mask is not None:
        CM = cand_mask.reindex(index=idx, columns=cols).fillna(False).to_numpy(bool)
    for ti in range(n):
        fin = np.isfinite(Q[ti]) & (Q[ti] >= qv_min)
        if CM is not None:
            base = CM[ti]
            pool_j = np.flatnonzero(base & fin)
            ordr2 = pool_j[np.argsort(-Q[ti, pool_j])]
            rk_row = np.full(Q.shape[1], 1e9)
            rk_row[ordr2] = np.arange(1, len(ordr2) + 1, dtype=float)
            ok = base & fin
        else:
            rk_row = rk[ti]
            ok = fin
        cur = [j for j in cur if ok[j] and rk_row[j] <= exit_rank]
        if len(cur) < FLOAT_N:
            cand = sorted([j for j in cand_idx if ok[j] and j not in cur and rk_row[j] <= enter_rank],
                          key=lambda j: rk_row[j])
            cur = cur + cand[:FLOAT_N - len(cur)]
        elif cur:
            worst = min(cur, key=lambda j: Q[ti, j])
            cand = sorted([j for j in cand_idx if ok[j] and j not in cur and rk_row[j] <= enter_rank],
                          key=lambda j: -Q[ti, j])
            if cand and Q[ti, cand[0]] >= margin * Q[ti, worst]:
                cur = [j for j in cur if j != worst] + [cand[0]]
        row = np.zeros(len(cols), dtype=bool)
        for j in cur:
            row[j] = True
        act[ti] = row
    base = pd.DataFrame(act, index=idx, columns=cols)
    for s5 in FIXED5:
        if s5 in allc:
            base[s5] = True
    return base[[c for c in allc]]


def _pool_rot(b, idx, er_win, er_enter, er_exit, qv_min, fill=0.0):
    """Event-driven floating-pool rotation. Returns wide bool frame over idx."""
    cl = b.pivot_table(index="time", columns="ts_code", values="close", aggfunc="last")
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last")
    cl = cl.reindex(idx).sort_index()
    qv = qv.reindex(idx).sort_index().ffill()
    w = int(er_win)
    net = (cl - cl.shift(w)).abs()
    path = cl.diff().abs().rolling(w).sum()
    ER = (net / path).reindex(idx)
    QV = qv.reindex(idx)
    cols = [s for s in SYMS if s in ER.columns]
    ERv = ER[cols].to_numpy(float)
    QVv = QV[cols].to_numpy(float)
    pos = {s: i for i, s in enumerate(cols)}
    cand_idx = [pos[s] for s in CAND if s in pos]
    # 🔴 DEF-20261206-02（2026-12-06）：`_pool_rot` 里这两个名字原先**没定义**
    #    （`fixed_idx` 全文件从未定义；`allc` 只是 `_pool_rot_qv` 的局部变量，这里不可见）
    #    ⇒ 一进入 `FLOAT_N` 分支就 NameError。只补作用域内的定义，**不改池语义**。
    fixed_idx = [pos[s] for s in FIXED5 if s in pos]
    allc = [s for s in SYMS if s in cl.columns]
    n = ERv.shape[0]
    act = np.zeros((n, len(cols)), dtype=bool)
    cur = []
    for ti in range(n):
        if cur:
            cur = [j for j in cur if ERv[ti, j] == ERv[ti, j] and ERv[ti, j] >= er_exit]
        if len(cur) < FLOAT_N:
            have = set(cur) | set(fixed_idx)
            cand = [j for j in cand_idx if j not in have
                    and QVv[ti, j] == QVv[ti, j] and QVv[ti, j] >= qv_min
                    and ERv[ti, j] == ERv[ti, j] and ERv[ti, j] >= er_enter]
            cand.sort(key=lambda j: -ERv[ti, j])
            cur = cur + cand[:FLOAT_N - len(cur)]
        if fill > 0 and len(cur) < FLOAT_N:
            # pool_fill：浮池补满 —— 不足时按 ER 从高到低补，可以低于 er_enter
            # （只保留流动性闸；用来回答"到底该不交易，还是该退化到相对最强"）
            have = set(cur) | set(fixed_idx)
            cand2 = [j for j in cand_idx if j not in have
                     and QVv[ti, j] == QVv[ti, j] and QVv[ti, j] >= qv_min
                     and ERv[ti, j] == ERv[ti, j]]
            cand2.sort(key=lambda j: -ERv[ti, j])
            cur = cur + cand2[:FLOAT_N - len(cur)]
        row = np.zeros(len(cols), dtype=bool)
        for j in cur:
            row[j] = True
        act[ti] = row
    base = pd.DataFrame(act, index=idx, columns=cols)
    for s5 in FIXED5:
        if s5 in allc:
            base[s5] = True
    return base[[c for c in allc]]


def signals(ctx):
    w0 = float(CONFIG["params"]["weight"])
    wb = float(CONFIG["params"].get("weight_bear") or w0)
    lev = float(CONFIG["params"]["leverage"])
    lb = int(CONFIG["params"].get("lookback") or 720)
    ne = int(CONFIG["params"].get("exclude_n") or 1)

    b = ctx.sql("SELECT ts_code, time, high, low, close, lsr_last, oi_last, qv20, taker_buy_ratio, top_lsr_last"
                " FROM bars ORDER BY ts_code, time")
    b["time"] = pd.to_datetime(b["time"])
    P = _panels(b)
    sel = _selections(P, lb, ne)
    allt = pd.DatetimeIndex(sorted(set(b["time"])))
    _bvt = b if float(CONFIG["params"].get("vt_core") or 0.0) <= 0.5 else b[b["ts_code"].isin(VT_CORE)]
    _pm = float(CONFIG["params"].get("pool_mode") or 0.0)
    if _pm > 2.5:
        # pool_mode=3：浮动槽按**策略自己的 edge 评分**选（季度刷新）
        _SC = _edge_scores(P, lb, float(CONFIG["params"].get("cand_every_m") or 3.0))
        ACT = _pool_rot_edge(b, allt, _SC, FLOAT_N,
                             float(CONFIG["params"].get("edge_min") or 0.0))
        CANDM = None
    elif float(CONFIG["params"].get("cand_roll") or 0.0) > 0.5:
        CANDM = _cand_roll(b, allt, float(CONFIG["params"].get("cand_n") or 30.0),
                           float(CONFIG["params"].get("cand_win_bars") or 1080.0),
                           float(CONFIG["params"].get("cand_min_bars") or 500.0),
                           float(CONFIG["params"].get("cand_every_m") or 3.0))
    else:
        CANDM = None
    if _pm > 2.5:
        pass
    elif _pm > 0.5:
        ACT = _pool_rot_qv(b, allt,
                           float(CONFIG["params"].get("qv_enter_rank") or 5.0),
                           float(CONFIG["params"].get("qv_exit_rank") or 10.0),
                           float(CONFIG["params"].get("qv_margin") or 2.0),
                           float(CONFIG["params"].get("qv_min") or 1e7),
                           CANDM)
    else:
        ACT = _pool_rot(b, allt, float(CONFIG["params"]["er_win"]),
                        float(CONFIG["params"]["er_enter"]),
                        float(CONFIG["params"]["er_exit"]),
                        float(CONFIG["params"]["qv_min"]),
                        float(CONFIG["params"].get("pool_fill") or 0.0))
    n_act = int(round(float(CONFIG["params"].get("n_active") or 10.0)))
    if float(CONFIG["params"].get("pool_check") or 0.0) > 0:
        _pool_selfcheck(ACT, n_act, float(CONFIG["params"].get("pool_check") or 0.0) > 0.5)
    # 逐标的、按它**自己的时间轴**取活跃位（v1 算了不用，信号就变成 30 个标的全在交易）
    ACTM = {}
    for s in P:
        if s in ACT.columns:
            ACTM[s] = ACT[s].reindex(P[s].index).fillna(False).to_numpy(bool)
        else:
            ACTM[s] = np.zeros(len(P[s]), dtype=bool)

    vt_on = float(CONFIG["params"].get("vt_on") or 0.0)
    if vt_on > 0:
        K = _vol_scale(_bvt, float(CONFIG["params"].get("vt_win") or 60.0),
                       float(CONFIG["params"].get("vt_lo") or 0.5),
                       float(CONFIG["params"].get("vt_hi") or 2.0))
    else:
        K = None

    p0 = str(CONFIG["period"][0])
    t0 = pd.to_datetime("%s-%s-%s" % (p0[0:4], p0[4:6], p0[6:8]))
    SP = {k: CONFIG["params"][k] for k in
          ("short_enter_lsr", "short_enter_oi", "short_require_oi_chg",
           "short_atr_max", "short_btc_ret24_max", "short_btc_ma_max",
           "short_mode", "new_enter_lsr", "new_exit_lsr", "new_atr_mult",
           "long_enter", "long_exit", "long_atr_mult",
           "new_require_oi", "new_oi_min", "new_require_oi_chg",
           "long_btc_gate", "long_trail", "long_trail_k",
           "long_tbr_max", "short_tbr_min", "long_btc_min", "short_btc_gate",
           "min_obs", "short_bounce_k", "short_ma_gate", "short_top_max", "short_dwell", "short_dwell_regime")}
    _isc = float(CONFIG["params"].get("iso_scale") or 1.0)
    _mon = float(CONFIG["params"].get("momo_on") or 0.0)
    _X = {}
    _iso_used = set()
    frames = []
    for s in SYMS:
        if s not in P:
            continue
        d = P[s]
        # ok = 季度排除 ∩ 活跃池。不在池里的 bar 强制扁平（状态机同时复位）：
        # 掉出池 ⇒ 出信号边沿平仓；重新入池后必须重新满足入场条件才再开仓。
        base = _mask_for(d.index, s, sel)
        if float(CONFIG["params"].get("pool_exit") or 1.0) > 0.5:
            ok = base & ACTM[s]; blk = None
        else:
            ok = base; blk = base & ACTM[s]
        x = _machine(d, ok, SP, blk)
        _X[s] = pd.Series(x, index=d.index)
        st = _st_series(d)
        fr = pd.DataFrame({"ts_code": s, "time": d.index, "signal": x, "st": st.values})
        wf = float(CONFIG["params"].get("weight_float") or 0.0)
        w_base = np.where(st.values == 1, wb, w0) * _isc
        if wf > 0.0 and s not in FIXED5:
            w_base = np.full(len(d), wf, dtype=float) * _isc
        _soft = float(CONFIG["params"].get("long_btc_soft") or 0.0)
        if _soft > 0.0:
            # 多头按 btc_ma 线性分档：0 以上按比例给，达到 long_btc_soft 给满；空头权重不动
            _bmv = d["btc_ma"].to_numpy(float)
            _mult = np.clip(np.nan_to_num(_bmv, nan=0.0) / _soft, 0.0, 1.0)
            w_base = np.where(np.sign(x) >= 0, w_base * _mult, w_base)
        if K is not None:
            kk = K.reindex(pd.to_datetime(d.index).floor("D")).to_numpy(float)
            kk = np.where(np.isfinite(kk), kk, 1.0)
            fr["wt"] = w_base * kk
        else:
            fr["wt"] = w_base
        if _mon <= 0.5 or np.abs(x).sum() > 0:
            frames.append(fr[fr["time"] >= t0])
            _iso_used.add(s)
    if _mon > 0.5:
        _me = float(CONFIG["params"].get("momo_enter") or 0.50)
        _mh = int(float(CONFIG["params"].get("momo_hold") or 18))
        _mp = int(float(CONFIG["params"].get("momo_pos") or 5))
        _mw = float(CONFIG["params"].get("momo_weight") or 0.0225)
        _ml = int(float(CONFIG["params"].get("momo_lb") or 30))
        _cols = [s for s in P if s not in _iso_used]
        C = pd.DataFrame({s: P[s]["close"] for s in _cols}).sort_index()
        R30 = C / C.shift(_ml) - 1.0
        r30v = R30.to_numpy(float)
        Cidx = list(C.index)
        colpos = {s: i for i, s in enumerate(_cols)}
        state = pd.DataFrame(0, index=C.index, columns=_cols, dtype=np.int8)
        held = {}
        armed = {s2: True for s2 in _cols}
        for ti in range(len(Cidx)):
            tt = Cidx[ti]
            for s2 in list(held):
                held[s2] += 1
                if held[s2] >= _mh:
                    del held[s2]
                    armed[s2] = False
                else:
                    state.iat[ti, colpos[s2]] = 1
            for s2 in _cols:
                if s2 in held:
                    continue
                _v0 = r30v[ti, colpos[s2]]
                if _v0 == _v0 and _v0 <= _me:
                    armed[s2] = True
            if len(held) < _mp:
                cand = []
                for s2 in _cols:
                    if s2 in held or not armed[s2]:
                        continue
                    v = r30v[ti, colpos[s2]]
                    if v == v and v > _me:
                        cand.append((v, s2))
                cand.sort(reverse=True)
                for v, s2 in cand[: _mp - len(held)]:
                    held[s2] = 0
                    state.iat[ti, colpos[s2]] = 1
        for s2 in _cols:
            col = state[s2]
            chg = col.diff().fillna(col)
            fr2 = pd.DataFrame({"ts_code": s2, "time": col.index,
                                "signal": col.to_numpy(np.int8),
                                "st": np.ones(len(col), dtype=np.int8),
                                "wt": np.full(len(col), _mw)})
            frames.append(fr2[fr2["time"] >= t0])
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