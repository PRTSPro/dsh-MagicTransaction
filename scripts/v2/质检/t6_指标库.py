"""T6 指标库:ind_log 对账 + 滞后检查 + oracle 数值抽验
用法：%PY% scripts\v2\质检\t6_指标库.py [--json] [--self-test]（也由 run_all.py 以模块方式调用）
成本受控:逐股全历史抽验 3 只(含一字板边界 688121.SH);day 全市场抽最新共同日 1 日
(预热窗口 ROW_NUMBER 取数);30min 抽 20 只样本同日比对。15/5/1min 指标表按需未建 → 仅备注。
指标口径冻结:md_tools/src/ind.rs 头注释;深度 ad-hoc 互验用 工作区\指标库_20260919\01_指标互验.py。
NaN 边界(2026-09-27 裁定):rsi NaN=合法边界(上市首日 pc=NaN / 长期一字板 au=ad=0,全库
~8,162 行),rel_worst 已按 both_nan 一致处理;下游消费须自行过滤。口径冻结值回归见 T9。

🔴 2026-10-13 深度审查修的口径缺陷(本判据曾连红 2 天并被误定性为"库真错"):
   `md_tools/src/ind.rs` 于 2026-10-11(FP-01)把**日频**指标的输入改成排除停牌占位 bar
   (`live_cond = AND vol > 0`,因为 `vol=0` 的 `o=h=l=c=前收` 占位行会把 MACD 递推填平),
   而本判据的取数与 oracle **当时不含任何 vol 过滤** ⇒ 凡近两年有停牌日的标的(实测 382 只)
   一律"数值超差",最差 11.3%,**全市场 338 只假红**;生产口径下真差异为 **0**(逐位 rel=0.000e+00,
   2026-10-13 全市场 5207 只复核)。
   现按产线同构处理:`LIVE_COND` 只对日频表(`day_adj`)加 `vol > 0`,**分钟表不过滤**
   (ind.rs 同注:分钟级 vol=0 是盘中无成交的真实价,过滤会人为开洞)。
   ⇒ **产线改口径时,本文件的 LIVE_COND 必须同步**;`--self-test` 专门断言这条过滤不是可有可无的
   (未过滤 ⇒ 结论翻转),防止再次静默脱钩。
"""
_KNOWN_FLAGS = ("--json", "--self-test")   # CLI 参数白名单（2026-09-30 审计 P0-2）

import numpy as np
import pandas as pd

from _common import LAKES, STATE, duck, lake_attach, out

# 业务层 = DuckLake(2026-09-28 切换)：DSN 由统一挂载层拼装（DEF-20261110-68），
# 本文件不再持有任何带盘符的字面量。
# 2026-09-29 DuckLake 化：指标库 = ducklake_ind（旧 indicators.duckdb 留作回滚）
IND = LAKES["ind"].catalog
# freq: (业务层输入表, 时间列, 每日根数)
FREQS = {"day": ("day_adj", "trade_date", 1), "30min": ("minute_30_adj", "trade_time", 8),
         "15min": ("minute_15_adj", "trade_time", 16), "5min": ("minute_5_adj", "trade_time", 48),
         "1min": ("minute_1_adj", "trade_time", 240)}
BUILT = ("day", "30min")                     # 当前应存在的指标表(其余按需)
INDS = ["macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
        "rsi_6", "rsi_12", "rsi_24", "atr_14"]
TOL = 1e-9
WARMUP = 900
STOCKS_FULL = ["600519.SH", "000001.SZ", "688121.SH"]   # 688121=一字板/hhv==llv 边界
N_DATES = 3                                   # 记账对账最近 N 日
SAMPLE_N = 20                                 # 30min 单日抽验样本数
# 🔴 与 md_tools/src/ind.rs::live_cond 同构（日频剔停牌占位 bar；分钟表不过滤）。
#    改这里 = 宣告与产线同步改口径，必须同时核对 ind.rs 与 T9 fixture。
LIVE_COND = {"day_adj": " AND vol > 0"}


def ewm(s, a):
    return s.ewm(alpha=a, adjust=False).mean()


def oracle_one(df):
    """单指标 oracle(单标的,与 md_tools/src/ind.rs 冻结口径一致)"""
    h, l, c = df["high"].astype(float), df["low"].astype(float), df["close"].astype(float)
    pc = c.shift(1)
    ema12, ema26 = ewm(c, 2 / 13), ewm(c, 2 / 27)
    dif = ema12 - ema26
    dea = ewm(dif, 2 / 10)
    hhv = h.rolling(9, min_periods=1).max()
    llv = l.rolling(9, min_periods=1).min()
    rsv = (c - llv) / (hhv - llv) * 100
    k = ewm(rsv, 1 / 3)
    d = ewm(k, 1 / 3)
    diff = c - pc
    up, dn = diff.clip(lower=0), (-diff).clip(lower=0)
    out_ = {"macd_dif": dif, "macd_dea": dea, "macd_hist": (dif - dea) * 2,
            "kdj_k": k, "kdj_d": d, "kdj_j": 3 * k - 2 * d}
    for n in (6, 12, 24):
        au, ad = ewm(up, 1 / n), ewm(dn, 1 / n)
        out_[f"rsi_{n}"] = 100 - 100 / (1 + au / ad)
    tr = pd.concat([(h - l).abs(), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    out_["atr_14"] = ewm(tr, 1 / 14)
    return pd.DataFrame(out_)[INDS]


def rel_worst(m, cols):
    """merge 结果逐列相对差(both_nan 视为一致),返回 (最差值, 是否超限)"""
    worst = 0.0
    bad = False
    for col in cols:
        a = m[f"{col}_o"].to_numpy(dtype=float)
        b = m[f"{col}_r"].to_numpy(dtype=float)
        both_nan = np.isnan(a) & np.isnan(b)
        with np.errstate(invalid="ignore"):
            dv = np.abs(np.nan_to_num(a) - np.nan_to_num(b))
            rel = np.where(both_nan, 0.0, dv / np.maximum(1.0, np.abs(np.nan_to_num(b))))
        if rel.max() > TOL:
            bad = True
        worst = max(worst, rel.max())
    return worst, bad


def compare_stocks(con, freq, tab, tcol, stocks):
    """逐股全历史:oracle vs ind 表"""
    fails, worst_all = [], 0.0
    for code in stocks:
        b = con.execute(
            f"SELECT CAST({tcol} AS VARCHAR) AS t, high, low, close FROM biz.{tab} "
            f"WHERE ts_code = ?{LIVE_COND.get(tab, '')} ORDER BY {tcol}", [code]).fetchdf()
        o = oracle_one(b)
        o.insert(0, "t", b["t"].values)
        r = con.execute(
            f"SELECT CAST({tcol} AS VARCHAR) AS t, {','.join(INDS)} FROM ind.ind_{freq} "
            f"WHERE ts_code = ? ORDER BY {tcol}", [code]).fetchdf()
        m = o.merge(r, on="t", suffixes=("_o", "_r"), how="outer", indicator=True)
        miss = int((m["_merge"] != "both").sum())
        if miss:
            fails.append(f"{code} 行不对齐缺 {miss}")
            continue
        worst, bad = rel_worst(m[m["_merge"] == "both"], INDS)
        worst_all = max(worst_all, worst)
        if bad:
            fails.append(f"{code} 数值超差 {worst:.1e}")
    return fails, worst_all


def compare_market_day(con, freq, tab, tcol, d):
    """全市场单日:预热窗口 ROW_NUMBER 取数 → 分组 oracle → 过滤回目标日"""
    b = con.execute(f"""
        SELECT ts_code, CAST({tcol} AS VARCHAR) AS t, high, low, close
          FROM (SELECT ts_code, {tcol}, high, low, close,
                       ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY {tcol} DESC) AS rn
                  FROM biz.{tab}
                 WHERE {tcol} < DATE '{d}' + INTERVAL 1 DAY{LIVE_COND.get(tab, '')})
         WHERE rn <= {WARMUP} + 8
         ORDER BY ts_code, {tcol}""").fetchdf()
    g = b.groupby("ts_code", sort=False, observed=True)
    close, high, low = b["close"], b["high"], b["low"]
    pc = g["close"].shift(1).reset_index(level=0, drop=True)

    def gewm(s, a):
        return s.groupby(b["ts_code"], sort=False, observed=True) \
                .ewm(alpha=a, adjust=False).mean().reset_index(level=0, drop=True)

    ema12, ema26 = gewm(close, 2 / 13), gewm(close, 2 / 27)
    dif = ema12 - ema26
    dea = gewm(dif, 2 / 10)
    hist = (dif - dea) * 2
    hhv = g["high"].rolling(9, min_periods=1).max().reset_index(level=0, drop=True)
    llv = g["low"].rolling(9, min_periods=1).min().reset_index(level=0, drop=True)
    rsv = (close - llv) / (hhv - llv) * 100
    k = gewm(rsv, 1 / 3)
    dd = gewm(k, 1 / 3)
    j = 3 * k - 2 * dd
    diff = close - pc
    up, dn = diff.clip(lower=0), (-diff).clip(lower=0)
    o = pd.DataFrame({"ts_code": b["ts_code"].values, "t": b["t"].values,
                      "macd_dif": dif.to_numpy(), "macd_dea": dea.to_numpy(),
                      "macd_hist": hist.to_numpy(), "kdj_k": k.to_numpy(),
                      "kdj_d": dd.to_numpy(), "kdj_j": j.to_numpy()})
    for n in (6, 12, 24):
        au, ad = gewm(up, 1 / n), gewm(dn, 1 / n)
        with np.errstate(invalid="ignore", divide="ignore"):
            o[f"rsi_{n}"] = (100 - 100 / (1 + au / ad)).to_numpy()
    tr = pd.concat([(high - low).abs(), (high - pc).abs(), (low - pc).abs()],
                   axis=1).max(axis=1)
    o["atr_14"] = gewm(tr, 1 / 14).to_numpy()
    o = o[o["t"].str[:10] == d]                      # 预热段只作状态输入
    r = con.execute(
        f"SELECT ts_code, CAST({tcol} AS VARCHAR) AS t, {','.join(INDS)} FROM ind.ind_{freq} "
        f"WHERE {tcol} >= DATE '{d}' AND {tcol} < DATE '{d}' + INTERVAL 1 DAY").fetchdf()
    m = o.merge(r, on=["ts_code", "t"], suffixes=("_o", "_r"), how="outer", indicator=True)
    miss = int((m["_merge"] != "both").sum())
    mm = m[m["_merge"] == "both"]
    worst, bad = rel_worst(mm, INDS)
    return len(b), len(mm), miss, worst, bad


def _selftest():
    """离线负例自证（不连库、不写任何文件）。

    为什么需要：本判据曾因"产线改口径、判据未同步"连红 2 天，并被误定性为"指标库真错、
    需全量重建"（2026-10-13 深度审查）。没有负例的判据在口径漂移时是**无声的** ——
    这里把三条前提钉成断言：① 过滤只作用于日频；② 过滤确实改变结论（不是可有可无的装饰）；
    ③ 判据对真实偏差仍然会红。
    """
    out("【T6 自检】")
    ok = True

    def chk(name, cond, detail=""):
        nonlocal ok
        out(f"  {'✓' if cond else '✗'} {name}{('  ' + detail) if detail else ''}")
        ok = ok and bool(cond)

    chk("LIVE_COND 只作用于日频表（分钟表不过滤）",
        LIVE_COND.get("day_adj") is not None and LIVE_COND.get("minute_30_adj") is None,
        str(LIVE_COND))

    rng = np.random.default_rng(20261013)
    n = 900
    close = 10.0 + np.cumsum(rng.normal(0, 0.05, n))
    df = pd.DataFrame({"high": close * 1.01, "low": close * 0.99,
                       "close": close, "vol": 1000.0})
    for i in (400, 700, 880):                    # 3 个停牌占位 bar（o=h=l=c=前收, vol=0）
        df.loc[i, ["high", "low", "close"]] = close[i - 1]
        df.loc[i, "vol"] = 0.0

    o_all = oracle_one(df)                                        # 旧路径：不过滤
    o_live = oracle_one(df[df["vol"] > 0].reset_index(drop=True))  # 产线路径：过滤
    d = float(np.nanmax(np.abs(o_all[INDS].to_numpy(dtype=float)[-1]
                               - o_live[INDS].to_numpy(dtype=float)[-1])))
    chk("vol=0 占位行确实改变末行指标（过滤不是可有可无）", d > TOL, f"末行最大差 {d:.3e}")

    m_ok = pd.DataFrame({"macd_dif_o": o_live["macd_dif"],
                         "macd_dif_r": o_live["macd_dif"]})
    w_ok, bad_ok = rel_worst(m_ok, ["macd_dif"])
    m_bad = pd.DataFrame({"macd_dif_o": o_live["macd_dif"],
                          "macd_dif_r": o_live["macd_dif"] + 1e-3})
    w_bad, bad_bad = rel_worst(m_bad, ["macd_dif"])
    chk("无偏差 → 不判坏", not bad_ok, f"worst={w_ok:.1e}")
    chk("注入 1e-3 偏差 → 判坏（判据能红）", bool(bad_bad), f"worst={w_bad:.1e}")

    out(f"  ==> 自检 {'PASS' if ok else 'FAIL'}")
    return ok


def main(allow_partial=False):
    out("【T6 指标库】")
    from pathlib import Path
    if not Path(IND).exists():
        out("  ducklake_ind 不存在 ==> SKIP")
        return "SKIP", []
    fails, warns = [], []
    con = duck()
    # T6 是**全量扫描档**：`_common.duck()` 默认 4GB（B3 统一档）不够用 —— 2026-11-12 实测
    # threads=2 + 4GB ⇒ OutOfMemoryException（门禁两次复跑同报）；6GB ⇒ PASS 32.9s、峰值 4,535MB。
    # 该站点登记在 `scripts\v2\内存守卫.py::OVERSIZE_REGISTRY`（登记 ≠ 豁免：H12 仍逐条打印它）。
    con.execute("SET memory_limit='6GB'")
    con.execute("SET temp_directory='" + (STATE / "tmp").as_posix() + "'")
    # lake 化后 day_adj 全表窗口(compare_market_day)在 threads=6 下超 6GB OOM
    # (2026-09-28 首个 lake 日更实测;探针实测 threads=2 + 关顺序保持 5.8s 通过)
    con.execute("SET threads=2")
    con.execute("SET preserve_insertion_order=false")
    lake_attach(con, "biz", ro=True)
    lake_attach(con, "ind", alias="ind", ro=True)

    # --- 1 各频率:存在性 + 记账对账 + 滞后 ---
    for freq, (tab, tcol, _) in FREQS.items():
        exists = con.execute(
            "SELECT COUNT(*) FROM duckdb_tables() WHERE database_name='ind' AND table_name=?",
            [f"ind_{freq}"]).fetchone()[0] > 0
        if not exists:
            if freq in BUILT:
                fails.append(f"ind_{freq} 未建成(应建)")
            else:
                out(f"  ind_{freq:<5}: 未建(按需) ")
            continue
        logged = {str(d): int(n) for d, n in con.execute(
            "SELECT trade_date, rows FROM ind.ind_log WHERE freq=?", [freq]).fetchall()}
        dmax_ind = max(logged) if logged else None
        dmax_biz = str(con.execute(f"SELECT MAX({tcol}) FROM biz.{tab}").fetchone()[0])[:10]
        if dmax_ind is None:
            fails.append(f"ind_{freq} 表存在但 ind_log 无记账")
            continue
        note = f"ind_{freq:<5}: 记账 {len(logged)} 日(至 {dmax_ind})"
        if dmax_ind < dmax_biz:
            msg = f"ind_{freq} 落后业务层(指标至 {dmax_ind},业务至 {dmax_biz})"
            (warns if allow_partial else fails).append(msg)
            note += " [滞后]"
        # 最近 N 日三方对账:ind_log.rows == ind 实际 == biz 实际
        bad_cnt = 0
        for d in sorted(logged)[-N_DATES:]:
            n_ind = con.execute(
                f"SELECT COUNT(*) FROM ind.ind_{freq} WHERE {tcol} >= DATE '{d}' "
                f"AND {tcol} < DATE '{d}' + INTERVAL 1 DAY").fetchone()[0]
            n_biz = con.execute(
                f"SELECT COUNT(*) FROM biz.{tab} WHERE {tcol} >= DATE '{d}' "
                f"AND {tcol} < DATE '{d}' + INTERVAL 1 DAY").fetchone()[0]
            if not (logged[d] == n_ind == n_biz):
                bad_cnt += 1
                out(f"    [!] {d}: 记账 {logged[d]:,} / ind {n_ind:,} / biz {n_biz:,}")
        if bad_cnt:
            fails.append(f"ind_{freq} 记账对账不一致 {bad_cnt} 日")
        out(note + f",最近 {N_DATES} 日三方对账 {'OK' if not bad_cnt else 'FAIL'}")

    # --- 2 数值抽验:逐股全历史(含一字板边界) ---
    for freq in [f for f in BUILT if con.execute(
            "SELECT COUNT(*) FROM duckdb_tables() WHERE database_name='ind' AND table_name=?",
            [f"ind_{f}"]).fetchone()[0] > 0]:
        tab, tcol, _ = FREQS[freq]
        fails_h, worst = compare_stocks(con, freq, tab, tcol, STOCKS_FULL)
        if fails_h:
            fails += [f"ind_{freq} 逐股抽验: {x}" for x in fails_h]
        out(f"  数值抽验 {freq} 逐股全历史({len(STOCKS_FULL)} 只): "
            f"{'FAIL ' + str(fails_h) if fails_h else f'OK(最差 {worst:.1e})'}")

    # --- 3 数值抽验:全市场单日(day 全量 / 30min 样本) ---
    d_day = str(con.execute("SELECT MAX(trade_date) FROM biz.day_adj").fetchone()[0])[:10]
    n_biz, n_align, miss, worst, bad = compare_market_day(con, "day", "day_adj", "trade_date", d_day)
    if miss or bad:
        fails.append(f"ind_day 全市场单日抽验失败({d_day})")
    out(f"  数值抽验 day 全市场 @{d_day}: biz {n_biz:,} 根, 对齐 {n_align:,}, 缺 {miss}, "
        f"最差 {worst:.1e} → {'FAIL' if (miss or bad) else 'OK'}")

    d30 = str(con.execute("SELECT MAX(trade_time) FROM biz.minute_30_adj").fetchone()[0])[:10]
    sample = [r[0] for r in con.execute(
        f"SELECT ts_code FROM ind.ind_30min WHERE CAST(trade_time AS DATE)=DATE '{d30}' "
        f"ORDER BY hash(ts_code) LIMIT {SAMPLE_N}").fetchall()]
    fl, worst = compare_stocks(con, "30min", "minute_30_adj", "trade_time", sample)
    if fl:
        fails += [f"ind_30min 单日样本抽验: {x}" for x in fl]
    out(f"  数值抽验 30min 单日样本 @{d30}({len(sample)} 只): "
        f"{'FAIL ' + str(fl) if fl else f'OK(最差 {worst:.1e})'}")
    con.close()

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> T6 {verdict}")
    return verdict, fails + warns


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T6 指标库',
                allow_positional=False)
    if "--self-test" in _sys_cli.argv:
        _sys_cli.exit(0 if _selftest() else 1)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T6 指标库", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
