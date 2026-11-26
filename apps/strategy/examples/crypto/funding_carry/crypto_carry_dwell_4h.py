"""资金费租 + 驻留闸 多空策略（4h，92 只）—— 研究工场 RD 骨架 R10 SOTA 的正式注册版。

## 来源与身份

- 研究来源：`工作区\\研究工场\\runs\\rd-20261126-164224` 的 **R10 SOTA**
  （机制「短窗驻留」，因子文件 `factor_r10_h1.py`，10 轮 × 3 因子里的最优）。
- 研究层读数（92 只 4h 面板，dev 2022-2024 / OOS 2025-2026）：
  dev 净 **+61.92%**/年、MDD −19.72%、夏普 1.49；OOS 净 **+62.19%**/年、MDD −19.72%、夏普 1.51。
- 🔴 **收益归因（别误读）**：三腿分解显示 OOS 的价格腿扣成本后 ≈ **+0.9%/年**，
  资金费腿 **+58.83%/年** —— 这条策略赚的是**资金费 carry**，不是价格预测 alpha；
  与已退役的 `_retired\\crypto_funding_carry_1h.py` 同族（横截面 ρ **0.8885**，贴 0.90 换皮线）。
  ⇒ 注册用于**留档与对照**，不作为"价格腿 alpha"证据（老板 2026-11-26 令：注册后放到一边）。

## 实现口径（与研究层的**一处已知偏离**，必须写明）

研究层因子用面板的 `$funding_sum` / `$funding_n`（**每根 bar 自己的结算之和 / 笔数**）算
`rent = (sum/n)·min(n,2)/2`，再取 `ewm(span=12)`。引擎侧派生列只有窗口和：
`funding_4d` = `[cut−4d, cut)` 的结算之和、`funding_n` = 同窗口的结算笔数。

本版用 **`rent4 = funding_4d / max(funding_n,1)`**（4 天窗口的**每笔平均费率**）代替逐 bar 的
`rent`，再 `ewm(span=12)`。经济含义一致（"这只标的最近 4 天的资金费贵不贵"），但不是逐位复刻：
逐 bar 的 `activity=min(n,2)/2` 权重在 4 天窗口里被平均掉了。**上线前若要做严格对拍，
需要给 `sources.py` 加一个"当根 bar 结算之和"的派生列**（未做，登记在 spec 的 `notes`）。

## 选股与出场（与研究层 `_simulate_multi` 同口径）

- 打分：`score = pct_rank(N+1−rank_asc(rent4_ewm)) + 0.08·gate4`，
  `gate4 = (eL4−eS4) + 0.5·(hL4−hS4)`，其中 `eL4/eS4` 是「进前 5」指示的 `ewm(alpha=2/5)`、
  `hL4/hS4` 是「进前 10」指示的同式 —— 即**驻留闸**：刚进过榜的标的额外加分。
- 多头 = 分数最高 5 只（资金费最便宜）；空头 = 分数最低 5 只（资金费最贵）。
- 滞回带：进前 5、掉出前 10 才卖；每侧 tiered（前 3 名各 30%、其余 70% 均分）。
- 目标组合逐 bar 贴权重（`target_portfolio`），显式平仓行（`weight=0`）保证退出可执行。
"""

CONFIG = {
    "name": "crypto_carry_dwell_4h",
    "market": "crypto",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20220101", "20261031"],
    # 资金费是这条策略的主要收益来源 ⇒ 必须用真实结算表（引擎缺省是恒定 1bp/8h 的假设费率）
    "funding": "live",
    "crypto_columns": ["funding_4d", "funding_n", "funding_last"],
    "bars_warmup_bars": 200,
    "universe": ["crypto:1000SHIBUSDT,1000XECUSDT,1INCHUSDT,AAVEUSDT,ADAUSDT,ALGOUSDT,ALICEUSDT,ANKRUSDT,ARPAUSDT,ARUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BANDUSDT,BATUSDT,BCHUSDT,BELUSDT,BNBUSDT,BTCDOMUSDT,BTCUSDT,C98USDT,CELOUSDT,CELRUSDT,CHRUSDT,CHZUSDT,COMPUSDT,COTIUSDT,CRVUSDT,CTKUSDT,CTSIUSDT,CVCUSDT,DASHUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ENJUSDT,ENSUSDT,ETCUSDT,ETHUSDT,FILUSDT,GALAUSDT,GRTUSDT,GTCUSDT,HBARUSDT,HOTUSDT,ICPUSDT,IOSTUSDT,IOTAUSDT,IOTXUSDT,KAVAUSDT,KNCUSDT,KSMUSDT,LINKUSDT,LPTUSDT,LTCUSDT,MANAUSDT,MASKUSDT,MTLUSDT,NEARUSDT,NEOUSDT,OGNUSDT,ONEUSDT,ONTUSDT,PEOPLEUSDT,QTUMUSDT,RLCUSDT,ROSEUSDT,RSRUSDT,RUNEUSDT,RVNUSDT,SANDUSDT,SFPUSDT,SKLUSDT,SNXUSDT,SOLUSDT,SUSHIUSDT,THETAUSDT,TLMUSDT,TRBUSDT,TRXUSDT,UNIUSDT,VETUSDT,XLMUSDT,XMRUSDT,XRPUSDT,XTZUSDT,YFIUSDT,ZECUSDT,ZENUSDT,ZILUSDT,ZRXUSDT"],
    "params": {
        # —— 选股口径（与研究层 `narrow_loop.py:80-89` 同一组值）——
        "top_n": 5,
        "bottom_n": 5,
        "exit_rank": 10,
        "exit_rank_short": 10,
        "weight_mode": "tiered",
        "min_names": 20,
        # —— 打分口径（R10 因子）——
        "main_span": 12,
        "main_min_periods": 12,
        "dwell_span": 4,
        "dwell_min_periods": 4,
        "dwell_weight": 0.08,
        "min_valid_coins": 3,
        "rent_mode": "last",
        # —— 引擎定仓口径 ——
        "sizing_mode": "weight",
        "target_portfolio": True,
        "weight_rebalance": True,
        "rebalance_tol": 0.001,
        # `leverage` 只决定保证金占用（margin = 名义 / lev），不放大敞口；
        # 1.0 = 最小整数（逐仓强平线 −100%），配 gross_target=0.95 留 5% 现金付手续费。
        "leverage": 1.0,
        "gross_target": 0.95,
    },
}

REQUIRES = {
    "fields": ["close", "funding_4d", "funding_n", "funding_last"],
    "warmup_bars": 200,
}

_SQL = """
SELECT ts_code, time, close, funding_4d, funding_n, funding_last
FROM bars
ORDER BY ts_code, time
"""

_EPS = 1e-12


def _score(df, p):
    """R10 因子在引擎列上的实现：rent4 → ewm → 反向分位 + 驻留闸。

    返回宽表（index=time、columns=标的字母序），与研究层 `_band` 吃同一形状。
    """
    def piv(c):
        return df.pivot(index="time", columns="ts_code", values=c).sort_index()

    P = piv("close")
    mode = str(p.get("rent_mode", "last"))
    if mode == "last":
        # 最近一笔已结算费率（阶跃函数，结算时更新）—— 最接近研究层逐 bar 的 rent
        rent4 = piv("funding_last").where(P.notna())
    elif mode == "avg4":
        # 4 天窗口的每笔平均费率（窗口和 / 窗口笔数）
        F = piv("funding_4d").fillna(0.0)
        N = piv("funding_n").fillna(0.0)
        rent4 = (F / N.clip(lower=1.0)).where(P.notna())
    else:
        raise ValueError(f"rent_mode 只能是 'last'（最近结算费率）或 'avg4'（4 天平均），得到 {mode!r}")

    span_main = float(p.get("main_span", 12))
    span_dwell = float(p.get("dwell_span", 4))
    a_main = 2.0 / (span_main + 1.0)
    a_dwell = 2.0 / (span_dwell + 1.0)

    p12 = rent4.ewm(alpha=a_main, adjust=False, min_periods=int(p.get("main_min_periods", 12)),
                    ignore_na=True).mean()
    p12 = p12.loc[p12.notna().sum(axis=1) >= int(p.get("min_valid_coins", 3))]

    n_valid = p12.notna().sum(axis=1).astype(float)
    rank_asc = p12.rank(axis=1, ascending=True, method="average", na_option="keep")
    s_main = rank_asc.rsub(n_valid + 1.0, axis=0)        # 资金费越便宜分越高
    q = s_main.rank(axis=1, ascending=True, method="average", pct=True, na_option="keep")

    r = q.rank(axis=1, ascending=False, method="average", na_option="keep")
    n = q.notna().sum(axis=1).astype(float)

    def _ewm(ind):
        return ind.ewm(alpha=a_dwell, adjust=False,
                       min_periods=int(p.get("dwell_min_periods", 4)), ignore_na=True).mean()

    i_l5 = (r <= 5.0).astype(float).where(r.notna())
    i_l10 = (r <= 10.0).astype(float).where(r.notna())
    i_s5 = r.ge(n - 4.0, axis=0).astype(float).where(r.notna())
    i_s10 = r.ge(n - 9.0, axis=0).astype(float).where(r.notna())
    gate4 = (_ewm(i_l5) - _ewm(i_s5)) + 0.5 * (_ewm(i_l10) - _ewm(i_s10))
    gate4 = gate4.where(gate4.notna(), 0.0)

    score = q + float(p.get("dwell_weight", 0.08)) * gate4
    return score.where(q.notna()).reindex(index=P.index, columns=P.columns)


def _side_weights(n_side, side, weight_mode):
    """单侧权重（复刻 `eval_core._simulate_multi._weights`）。"""
    if n_side <= 0:
        return []
    if weight_mode != "tiered" or n_side <= 3:
        return [side / n_side] * n_side
    w_hi = side * 0.30 / 3.0
    w_lo = side * 0.70 / (n_side - 3)
    return [w_hi] * 3 + [w_lo] * (n_side - 3)


def _band(piv, p):
    """逐 bar 滞回带状态机（与 `eval_core._simulate_multi` 同口径，含显式平仓行）。"""
    k = max(1, int(p.get("top_n", 5)))
    m = max(0, int(p.get("bottom_n", 5)))
    xr = max(int(p.get("exit_rank", k) or k), k)
    xrs = max(int(p.get("exit_rank_short", m) or m), m)
    wmode = str(p.get("weight_mode", "tiered"))
    min_names = max(1, int(p.get("min_names", 20)))
    side = 0.5 if m > 0 else 1.0
    side = side * float(p.get("gross_target", 1.0))

    held_l, held_s = [], []
    out_ts, out_tm, out_sig, out_w = [], [], [], []
    for t, row in piv.iterrows():
        s_ok = row.dropna()
        if len(s_ok) < min_names:
            continue
        n_av = len(s_ok)
        r = s_ok.rank(ascending=False, method="average")

        keep_l = [c for c in held_l if c in r.index and r[c] <= xr]
        cand_l = [c for c in r[r <= k].index if c not in keep_l]
        new_l = keep_l + cand_l[:max(k - len(keep_l), 0)]

        keep_s = [c for c in held_s if c in r.index and r[c] > n_av - xrs]
        cand_s = [c for c in r[r > n_av - m].index if c not in keep_s]
        new_s = keep_s + cand_s[:max(m - len(keep_s), 0)]
        new_s = [c for c in new_s if c not in set(new_l)]      # 不相交保护：多头优先

        for c, w in zip(new_l, _side_weights(len(new_l), side, wmode)):
            out_ts.append(c); out_tm.append(t); out_sig.append(1); out_w.append(w)
        for c, w in zip(new_s, _side_weights(len(new_s), side, wmode)):
            out_ts.append(c); out_tm.append(t); out_sig.append(-1); out_w.append(w)
        keep_set_l, keep_set_s = set(new_l), set(new_s)
        for c in held_l:
            if c not in keep_set_l:
                out_ts.append(c); out_tm.append(t); out_sig.append(0); out_w.append(0.0)
        for c in held_s:
            if c not in keep_set_s:
                out_ts.append(c); out_tm.append(t); out_sig.append(0); out_w.append(0.0)

        held_l, held_s = new_l, new_s

    return pd.DataFrame({
        "ts_code": out_ts,
        "time": pd.to_datetime(out_tm),
        "signal": pd.array(out_sig, dtype="int64"),
        "weight": pd.array(out_w, dtype="float64"),
    })


def signals(ctx):
    p = (CONFIG.get("params") or {})
    mode = str(p.get("sizing_mode", "weight"))
    if mode != "weight":
        raise ValueError(f"本策略只支持 sizing_mode='weight'（得到 {mode!r}）")
    sc = _score(ctx.sql(_SQL), p)
    dec = _band(sc, p)
    dec["prio"] = 100.0
    ctx.stage("band", dec)
    return ctx.sql_signal(
        "SELECT ts_code, time, signal, weight, prio FROM band ORDER BY time, ts_code")


def manage(ctx):
    return None
