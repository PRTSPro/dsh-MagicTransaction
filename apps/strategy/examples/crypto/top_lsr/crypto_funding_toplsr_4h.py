"""费率大户共振（4h，多空）—— 研究工场 R7 因子 `FundingTopLSREndConcordance` 的**正式引擎版**。

## 来源与身份

- 研究来源：`工作区\\挖掘系统优化_20261128\\runs_funding_ls_rot` 的 **R7 h2** 因子
  `factor_r7_h2_fundingtoplsrendconcorda.py`（机制「双端合取」）；
  研究层评分卡：评分 0.945 / 全口径年化 +89.1% / 夏普 1.29 / 三闸过 1（只过年化）/
  RankIC −0.0081 / ICIR −0.064。
- 🔴 **本策略与研究层的一处实质差异（必须写明）**：研究层卡片的 `ic_sign = −1`，
  即**实际持仓方向与研究里写的「多双低、空双高」相反**（做多高费率+大户高多空比的拥挤端）。
  引擎版把方向做成显式参数 `dir_flip`：
  `-1` = 复刻研究层实际跑的方向（缺省，用来对拍读数）；`+1` = 因子原始意图方向。
- 🔴 **收益性质（别误读）**：研究层拆腿显示 2026 单年贡献 +187%、MDD −44.5%、
  每腿中位 3~4 只 ⇒ 更像「低换手押中少数拥挤标的的 beta」，不是稳定横截面 alpha。

## 因子逻辑（与研究层同口径）

1. 池：`close` 有值且 `qv20 > min_qv`（20 根均成交额，USD）；另要求当根有效标的数 ≥ `min_names`。
2. `r_f = pct_rank(funding_last)`、`r_t = pct_rank(top_lsr_last)`，各自在**当根横截面**内排名，
   归一化到 `[0,1]`（用 `(rank−1)/(n−1)`，与研究层 `_pct_rank` 逐字同式）。
3. 双端合取：`L_F = clip((lo_q − r_f)/lo_q)`、`L_T = clip((lo_q − r_t)/lo_q)`，
   `S_F = clip((r_f − hi_q)/(1−hi_q))`、`S_T` 同；
   `raw = L_F·L_T − S_F·S_T` ⇒ 只有「双低」得 +1、「双高」得 −1，**其余为 0**。
4. `score = dir_flip × raw`。
5. 每 `rebalance_bars` 根才重选一次；每腿持仓数 `k = max(min_leg, round(hold_frac × n_av))`
   （研究口径 = 可交易标的的 5%/侧），等权、每腿 50% 净值、`gross_target` 留 5% 现金付手续费。

## 与引擎数据的已知偏离（登记，不隐瞒）

- 研究层的 `$funding_ann` 是**年化**费率；引擎只有 `funding_last`（最近一笔**单期**费率）。
  排名是**单调变换不敏感**的，但年化还要除以 `period_h`（多数 8h、少数 1h/4h）⇒ 对 1h 结算的
  标的排序可能与研究层不同（未做 `period_h` 派生列，登记为未验证项）。
- 研究层池是**逐日流动性闸门**（`daily_universe` + `qv_20d>20M`），引擎只有**固定标的表**；
  表内仍按 `qv20` 绝对闸过滤，但表外新上市的标的不会被纳入（幸存者偏差，读偏乐观）。
- 研究层 `$top_lsr` 是 4h 桶内 `arg_max(ts)`；引擎 `top_lsr_last` 是 **asof 最近一笔**
  （无采样时沿用上一笔，不填 NULL）⇒ 个别空桶的取值口径不同。

## 判据（能变红）

- 源列：`apps\\strategy\\tests\\test_crypto_tlsr.py` 8 例（asof 上界 / 无前视 / NULL 形状 / qv20 绝对值）；
- 策略：`apps\\strategy\\tests\\test_crypto_topl_sr.py`（方向双态、每腿只数、只动最后一根未来 bar
  时历史决策逐位不变）。
"""

CONFIG = {
    "name": "crypto_funding_toplsr_4h",
    "market": "crypto",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20230101", "20261031"],
    # 资金费是本策略的一条显式腿（做多/做空的现金支出不同）⇒ 必须用真实结算表
    "funding": "live",
    "crypto_columns": ["funding_last", "qv20", "top_lsr_last"],
    "bars_warmup_bars": 200,
    "universe": ["crypto:1000SHIBUSDT,1000XECUSDT,1INCHUSDT,AAVEUSDT,ADAUSDT,ALGOUSDT,ALICEUSDT,ANKRUSDT,ARPAUSDT,ARUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BANDUSDT,BATUSDT,BCHUSDT,BELUSDT,BNBUSDT,BTCDOMUSDT,BTCUSDT,C98USDT,CELOUSDT,CELRUSDT,CHRUSDT,CHZUSDT,COMPUSDT,COTIUSDT,CRVUSDT,CTKUSDT,CTSIUSDT,CVCUSDT,DASHUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ENJUSDT,ENSUSDT,ETCUSDT,ETHUSDT,FILUSDT,GALAUSDT,GRTUSDT,GTCUSDT,HBARUSDT,HOTUSDT,ICPUSDT,IOSTUSDT,IOTAUSDT,IOTXUSDT,KAVAUSDT,KNCUSDT,KSMUSDT,LINKUSDT,LPTUSDT,LTCUSDT,MANAUSDT,MASKUSDT,MTLUSDT,NEARUSDT,NEOUSDT,OGNUSDT,ONEUSDT,ONTUSDT,PEOPLEUSDT,QTUMUSDT,RLCUSDT,ROSEUSDT,RSRUSDT,RUNEUSDT,RVNUSDT,SANDUSDT,SFPUSDT,SKLUSDT,SNXUSDT,SOLUSDT,SUSHIUSDT,THETAUSDT,TLMUSDT,TRBUSDT,TRXUSDT,UNIUSDT,VETUSDT,XLMUSDT,XMRUSDT,XRPUSDT,XTZUSDT,YFIUSDT,ZECUSDT,ZENUSDT,ZILUSDT,ZRXUSDT"],
    "params": {
        # —— 因子口径（与研究层 R7 h2 同值）——
        "lo_q": 0.25,            # 低端分位：费率/多空比双双低于该分位 ⇒ 多头 +1
        "hi_q": 0.75,            # 高端分位：双双高于该分位 ⇒ 空头 −1
        "min_qv": 20000000.0,    # 20 根均成交额闸门（USD，研究层 qv_20d>20M）
        "min_names": 20,
        # —— 持仓口径（研究层 `leg_frac=0.05` 与 `leg_min=3`）——
        "hold_frac": 0.05,
        "min_leg": 3,
        "rebalance_bars": 48,    # 研究层该因子半衰期 48 根 ⇒ 换仓周期 48 根
        # —— 方向（研究层卡片 ic_sign = −1；+1 = 因子原始意图）——
        "dir_flip": -1.0,
        # —— 引擎定仓口径 ——
        "sizing_mode": "weight",
        "target_portfolio": True,
        "weight_rebalance": True,
        "rebalance_tol": 0.005,
        "leverage": 1.0,
        # 0.95 在 1× 杠杆下只剩 5% 现金，实测 3 次强平吃掉 3 万（−30.6k/10 万本金）
        # ⇒ 留 20% 现金，换取「不会因为一根插针被动清仓」的可比读数。
        "gross_target": 0.80,
    },
}

REQUIRES = {
    "fields": ["close", "funding_last", "qv20", "top_lsr_last"],
    "warmup_bars": 200,
}

_SQL = """
SELECT ts_code, time, close, funding_last, qv20, top_lsr_last
FROM bars
ORDER BY ts_code, time
"""


def _pct_rank(df):
    """横截面百分位：`(rank−1)/(n−1)` —— 与研究层 `_pct_rank` 逐字同式（不用 pandas 的 rk/n）。"""
    cnt = df.notna().sum(axis=1)
    rk = df.rank(axis=1, method="average", ascending=True)
    den = (cnt - 1.0).where(cnt > 1.0)
    return rk.sub(1.0, axis=0).div(den, axis=0)


def _score(df, p):
    """R7 h2 的引擎实现：双端合取 + 方向翻转。返回宽表（index=time、columns=标的字母序）。"""
    def piv(c):
        return df.pivot(index="time", columns="ts_code", values=c).sort_index()

    P = piv("close")
    F = piv("funding_last").where(P.notna())
    T = piv("top_lsr_last").where(P.notna())
    Q = piv("qv20").where(P.notna())

    tradable = P.notna() & Q.notna() & (Q > float(p.get("min_qv", 20e6)))
    r_f = _pct_rank(F.where(tradable))
    r_t = _pct_rank(T.where(tradable))

    lo = float(p.get("lo_q", 0.25))
    hi = float(p.get("hi_q", 0.75))
    l_f = (lo - r_f).div(lo).clip(lower=0.0, upper=1.0)
    l_t = (lo - r_t).div(lo).clip(lower=0.0, upper=1.0)
    s_f = (r_f - hi).div(1.0 - hi).clip(lower=0.0, upper=1.0)
    s_t = (r_t - hi).div(1.0 - hi).clip(lower=0.0, upper=1.0)

    raw = l_f.mul(l_t) - s_f.mul(s_t)
    score = raw * float(p.get("dir_flip", 1.0))
    return score.where(r_f.notna() & r_t.notna()).reindex(index=P.index, columns=P.columns)


def _weights(n_side, side):
    if n_side <= 0:
        return []
    return [side / n_side] * n_side


def _band(piv_score, p):
    """按 `rebalance_bars` 重选、其余 bar 不动的状态机（显式平仓行保证退出可执行）。

    🔴 **不能每根 bar 都贴目标**（2026-11-28 实测）：`rebalance_tol=0.001` 下引擎会把
    「目标 9.5%、当前 9.4%」这种微差当成一次反手 ⇒ 成交 19,783 / 拒单 17,548，
    读数直接被 churn 毁掉。重选节奏归 `rebalance_bars`；「目标下移要减仓」由
    `target_portfolio`（账本口径：同一成交时刻先净减、后净增）在重选那根完成。
    """
    step = max(1, int(p.get("rebalance_bars", 48)))
    min_names = max(1, int(p.get("min_names", 20)))
    min_leg = max(1, int(p.get("min_leg", 3)))
    frac = float(p.get("hold_frac", 0.05))
    gross = float(p.get("gross_target", 1.0))
    side = 0.5 * gross

    held_l, held_s = [], []
    out_ts, out_tm, out_sig, out_w = [], [], [], []
    for i, (t, row) in enumerate(piv_score.iterrows()):
        if i % step != 0:
            continue
        s_ok = row.dropna()
        if len(s_ok) < min_names:
            continue
        n_av = len(s_ok)
        k = min(max(min_leg, int(round(frac * n_av))), n_av)
        # 排序确定性：分数降序、同分按标的字母序（研究层的同分顺序由 pandas 决定，这里固定住）
        ordered = sorted(s_ok.items(), key=lambda kv: (-float(kv[1]), str(kv[0])))
        new_l = [c for c, _ in ordered[:k]]
        new_s = [c for c in (c for c, _ in ordered[::-1][:k]) if c not in set(new_l)]
        # 掉出目标集的标的：当根显式平仓（引擎不会自己平"整行消失"的标的）
        for c in held_l:
            if c not in set(new_l):
                out_ts.append(c); out_tm.append(t); out_sig.append(0); out_w.append(0.0)
        for c in held_s:
            if c not in set(new_s):
                out_ts.append(c); out_tm.append(t); out_sig.append(0); out_w.append(0.0)
        held_l, held_s = new_l, new_s
        for c, w in zip(held_l, _weights(len(held_l), side)):
            out_ts.append(c); out_tm.append(t); out_sig.append(1); out_w.append(w)
        for c, w in zip(held_s, _weights(len(held_s), side)):
            out_ts.append(c); out_tm.append(t); out_sig.append(-1); out_w.append(w)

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
    if dec.empty:
        raise ValueError("没有产生任何决策：检查 min_names / min_qv / 数据窗口")
    dec["prio"] = 100.0
    ctx.stage("band", dec)
    return ctx.sql_signal(
        "SELECT ts_code, time, signal, weight, prio FROM band ORDER BY time, ts_code")


def manage(ctx):
    return None
