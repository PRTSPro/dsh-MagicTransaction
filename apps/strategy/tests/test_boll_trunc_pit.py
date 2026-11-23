# -*- coding: utf-8 -*-
r"""布林腿 4h 桶投影的 PIT 钉子（DEF-20261027-11）

## 病灶（正本：`工作区\缺陷单\20261027-11\缺陷单.md`）

`crypto_magic_r1*.py` 把 4h 布林信号投影到 5m 栅格时，用
`CASE WHEN s.time = g.t4_end THEN g.held_up ELSE gp.held_up END` 判断"这根 5m 是不是桶末"。
而 `t4_end = max(time)`（**该桶内当前已知的最大时间**）—— 数据截断在桶中间时它只是"当前最后一根"，
于是策略拿**不完整桶**的 OHLC 算出了信号：截断版提前出信号，而全量版没有 ⇒
实盘（每轮只看到"截至现在"）与回测信号不一致、回测不可复现。

修复（已落地）：桶必须**覆盖到桶末**才可用本桶信号 ——
`AND g.t4_end >= g.t4 + INTERVAL '{bend}'`，`bend = 4h − 一根 bar`（5m ⇒ 235 分钟），
由 `BAR_MINUTES` 算出（写死 3h55m 时换 1m 栅格判据永不成立 ⇒ 该腿永远用上一桶）。

## 判据（本套件）

**T1（主体，每策略一条）**：逐轮截断 vs 全量，**布林腿不一致数 = 0**。
  · 抽样：**桶切换靶向** —— 只有"布林腿状态发生切换"的 4h 桶里，"不完整桶"与"上一桶"
    才会给出不同答案，故把策略 SQL 的 `b5 … leg4` 段**原样**截出来跑一遍取逐桶 `held_*`，
    取切换桶内的中间时刻（桶起点 +5m/+1h/+2h/+3h50m）作抽样点；
  · 对每个时刻 T：bars 截到 `time <= T`，跑**策略自己的完整 SQL**，取 `time == T` 的
    `signal/weight/prio` 与全量基准逐 `(标的, bar)` 比对；
  · 分腿按**策略声明的权重**（`majors_weight`/`alts_weight` vs `ub_w`/`lb_w`）+ `prio` 量级兜底
    （写死 `w>=0.4` 会把 `magic_r1` 方案A 的 0.1 恐慌腿误判成布林腿）。
**T2（负例自证，判据必须能红）**：把同一份 SQL 里的 ` AND g.t4_end >= g.t4 + INTERVAL '…'`
就地抹掉（= 回退成单据点名的病根），同抽样 **必须出现 ≥1 条布林腿不一致**；一条都不出现
⇒ 判红（说明本套件已失去敏感度，不是"通过"）。
**T3（前置，不是断言）**：5m bars 在钉死窗口内**逐日 288 根 × 40 只**必须完整；不完整 ⇒
打印理由并 `SKIP`（**不许静默 pass**：加密 5m 在 2026-10-19 之后仍在补数）。

## 为什么窗口钉死在 2026-08-20 ~ 2026-10-17（不用单据的 10-01~10-26）

库里 5m 的补数现状（2026-10-27 实测）：2026-10-18 及以前逐日 11,520 根（40 只 × 288）齐全，
**10-19 之后开始缺**（10-24 只有 4 只标的、10-26 只有 3 只）⇒ 单据原窗口当前**无法完整复现**。
截断测试的语义要求"全量基准"本身是完整的，否则比的是两段都不完整的数据。补数完成后把
`HIST_FROM/WIN0/WIN1` 往后推即可（脚本不含别的窗口假设）。

## 观测到的合法残余（不判红）

恐慌腿的 `entry_px = lead(open,1)` 需要**下一根** bar ⇒ 截断版比全量版晚一根才出信号
（DEF-20261027-10 的范围）。本套件把它计入"恐慌腿不一致"并**打印**，但不据此判红。

用法：`%PY% apps\strategy\tests\test_boll_trunc_pit.py` → rc 0/1（`--full` 无额外含义）
"""
from __future__ import annotations

import concurrent.futures as _cf
import importlib.util
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（同 run_all.py）：管道/重定向下 Windows 默认 GBK，
#    本文件打印 `✓`/`✗`/`⚠` ⇒ 不加这行会 UnicodeEncodeError 变成**假红**。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]                       # apps\strategy\tests → E:\A-data
sys.path.insert(0, str(REPO / "apps"))       # `import strategy.*`（同其它套件口径）
sys.path.insert(0, str(REPO / "scripts" / "v2"))   # `lakedb`（只读挂 crypto lake）

import duckdb                                                            # noqa: E402
import numpy as np                                                       # noqa: E402
import pandas as pd                                                      # noqa: E402

#: 冻结窗口（理由见 docstring 末段）。改动这三行 = 改判据窗口，必须同时核对 bars 完整性。
HIST_FROM = "2026-08-30"          # 抽样窗口前 11 天：够 `amt60b`（60 个 4h 桶 = 10 天）预热
WIN0, WIN1 = "2026-09-10", "2026-10-17"
#: 抽样与并发（目标：整条套件 ≤120s；`--full` 无额外含义）
SAMPLES = 6
WORKERS = 4
#: 两条"锚点同源"判断用的 boll 参数键（两策略这几个参数相同 ⇒ 逐桶 held_* 相同 ⇒ 抽样可复用）
BOLL_KEYS = ("band_w", "band_k", "ub_thr", "ub_en", "lb_thr", "lb_en", "volx", "br_thr")
#: 被测策略（同一投影的两个在役文件；`_b` 是注册版、`magic_r1` 是定稿版）
STRATS = (HERE.parent / "examples" / "crypto" / "magic" / "crypto_magic_r1_b.py",
          HERE.parent / "examples" / "crypto" / "_retired" / "crypto_magic_r1.py")
#: 2026-11-22：r1 已归档（`_retired/`）—— 本条测的是「4h 布林桶末投影」写法，
#: 归档后仍要钉住这份实现（r1_b 是同一投影的另一份文件）。

PASS = FAIL = SKIP = 0
_TMPDIR = None


def ok(name: str, cond: bool, detail: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}" + (f"：{detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}" + (f"：{detail}" if detail else ""))
    return bool(cond)


def skip(name: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  ⊘ SKIP {name}：{why}")


# ---------------------------------------------------------------- 策略 SQL / 分腿
def _load_sql(path: Path) -> tuple[str, dict]:
    """取策略 `signals()` 产出的 SQL 文本（**不重写任何逻辑**）+ 其 params。"""
    spec = importlib.util.spec_from_file_location(f"_pit_{path.stem}", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _Ctx:                     # 只要 `sql_signal` 这个哨兵口
        def sql_signal(self, q):
            return q

    sql = mod.signals(_Ctx())
    if not isinstance(sql, str) or "t4_end" not in sql:
        raise AssertionError(f"{path.name}: signals() 没返回含 t4_end 的 SQL（策略形态变了？）")
    return sql, (mod.CONFIG.get("params") or {})


def _leg(weight: float, prio: float, weight2: float, wmap: dict) -> str:
    """按策略声明的权重分腿；两侧权重都是"无新边沿"的 1e-6 时用 `prio` 量级兜底
    （布林 prio = (ma4±k·sd4)/c4 是 O(1) 比值；恐慌 prio = −drop_r 是 O(0.01) 小负数）。"""
    def one(w: float) -> str:
        w = float(w) if w is not None and np.isfinite(w) else 0.0
        if abs(w - 1e-6) < 1e-9 or w == 0.0:
            return "flat"
        for leg, vals in wmap.items():
            if any(abs(w - v) < 1e-9 for v in vals):
                return leg
        return "panic" if w >= 0.4 else "boll"

    a, b = one(weight), one(weight2)
    if a != "flat":
        return a
    if b != "flat":
        return b
    pv = float(prio) if prio is not None and np.isfinite(prio) else 0.0
    if pv > 0.05 or pv < -0.5:
        return "boll"
    if -0.5 <= pv < 0:
        return "panic"
    return "unknown"


# ---------------------------------------------------------------- 数据
def _lake():
    from lakedb import lake_attach
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='3GB'")
    if _TMPDIR:
        con.execute(f"SET temp_directory='{str(_TMPDIR).replace(chr(92), '/')}'")
    lake_attach(con, "crypto", ro=True, use=False)
    return con


def _universe(strat_path: Path) -> list[str]:
    _, prm = _load_sql(strat_path)
    spec = importlib.util.spec_from_file_location(f"_u_{strat_path.stem}", str(strat_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for u in (mod.CONFIG.get("universe") or []):
        if isinstance(u, str) and u.startswith("crypto:"):
            return [s.strip().upper() for s in u[7:].split(",") if s.strip()]
    raise AssertionError(f"{strat_path.name}: 没有 crypto: 标的声明")


def _load_bars(syms: list[str]) -> pd.DataFrame:
    con = _lake()
    lit = ",".join("'%s'" % s.replace("'", "''") for s in syms)
    df = con.execute(f"""
        SELECT symbol AS ts_code, ts AS time, open, high, low, close, quote_volume AS amount
        FROM crypto.kline
        WHERE freq='5m' AND symbol IN ({lit})
          AND ts >= TIMESTAMP '{HIST_FROM} 00:00:00'
          AND ts < TIMESTAMP '{WIN1} 00:00:00' + INTERVAL '1 day'
        ORDER BY ts_code, ts""").fetchdf()
    con.close()
    df["time"] = pd.to_datetime(df["time"])
    return df


def _completeness(bars: pd.DataFrame) -> tuple[bool, str]:
    """窗口内必须逐日「288 根 × len(syms)」齐全（截断测试的"全量基准"要求完整）。"""
    if bars.empty:
        return False, "5m bars 为空"
    d = bars[bars["time"] >= pd.Timestamp(WIN0)]
    if d.empty:
        return False, f"{WIN0} 之后没有 bars"
    per_day = d.groupby([d["time"].dt.date, "ts_code"]).size()
    nsym = d["ts_code"].nunique()
    bad = per_day[per_day != 288]
    ndays = d["time"].dt.date.nunique()
    if len(bad):
        return False, (f"{len(bad)} 个 (日,标的) 不是 288 根（涉及 {bad.index.get_level_values(0).nunique()}"
                       f"/{ndays} 天，标的数 {nsym}）—— 5m 仍在补数？")
    return True, f"{ndays} 天 × {nsym} 只 × 288 根齐全"


# ---------------------------------------------------------------- 截断测试
def _run_once(payload):
    sql, bars, T = payload
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='3GB'")
    if _TMPDIR:
        con.execute(f"SET temp_directory='{str(_TMPDIR).replace(chr(92), '/')}'")
    try:
        con.register("bars", bars[bars["time"] <= T])
        out = con.execute(sql).fetchdf()
    finally:
        con.close()
    out["time"] = pd.to_datetime(out["time"])
    sel = out[out["time"] == T]
    return T, {r.ts_code: (int(r.signal), float(r.weight), float(r.prio))
               for r in sel.itertuples(index=False)}


def _samples_of(sql: str, bars: pd.DataFrame, con: duckdb.DuckDBPyConnection) -> list[pd.Timestamp]:
    """桶切换靶向抽样：把策略 SQL 的 boll CTE 段（b5…leg4）**原样**跑一遍取逐桶 held_*。"""
    i0, i1 = sql.index(", b5 AS (") + 1, sql.index(", j AS (")
    anchor_sql = "WITH" + sql[i0:i1] + " SELECT ts_code, t4, t4_end, held_up, held_dn FROM leg4"
    con.register("bars", bars)
    try:
        leg = con.execute(anchor_sql).fetchdf()
    finally:
        con.unregister("bars")
    leg["t4"] = pd.to_datetime(leg["t4"])
    leg = leg.sort_values(["ts_code", "t4"])
    chg = (leg.groupby("ts_code")["held_up"].diff().fillna(0) != 0) | \
          (leg.groupby("ts_code")["held_dn"].diff().fillna(0) != 0)
    leg = leg[chg & (leg["t4"] >= pd.Timestamp(WIN0) - pd.Timedelta(hours=4))
              & (leg["t4"] < pd.Timestamp(WIN1))]
    have = set(pd.to_datetime(bars.loc[bars["time"] >= pd.Timestamp(WIN0), "time"]).unique())
    out = []
    for t4 in sorted(set(pd.to_datetime(leg["t4"]))):
        for off in (pd.Timedelta(minutes=5), pd.Timedelta(hours=1),
                    pd.Timedelta(hours=2), pd.Timedelta(hours=3, minutes=50)):
            T = t4 + off
            if T in have and T < t4 + pd.Timedelta(hours=4):
                out.append(T)
    out = sorted(dict.fromkeys(out))
    if len(out) > SAMPLES:
        k = np.linspace(0, len(out) - 1, SAMPLES).round().astype(int)
        out = [out[i] for i in sorted(set(k))]
    print(f"    · 桶切换 {len(set(pd.to_datetime(leg['t4'])))} 个 ⇒ 抽样 {len(out)} 个中间时刻")
    return out


def _trunc_check(tag: str, sql: str, bars: pd.DataFrame, syms: list[str],
                 wmap: dict, full_ref: pd.DataFrame | None = None,
                 samples_ref: list | None = None) -> tuple[int, list[dict], pd.DataFrame, list]:
    """跑一轮全量基准 + 逐时刻截断 ⇒ 返回 (布林腿不一致数, 不一致明细, 全量基准)。

    `full_ref` / `samples_ref` 给了就复用（负例 pass 复用正例的全量基准 —— 见 T3：
    两版在**完整数据**上逐行一致，这是复用成立的前提，且 T3 就是钉这条）。
    """
    if full_ref is None:
        con = duckdb.connect()
        con.execute("SET threads=2; SET memory_limit='3GB'")
        if _TMPDIR:
            con.execute(f"SET temp_directory='{str(_TMPDIR).replace(chr(92), '/')}'")
        con.register("bars", bars)
        try:
            full = con.execute(sql).fetchdf()
        finally:
            con.unregister("bars")
        full["time"] = pd.to_datetime(full["time"])
    else:
        full = full_ref
    if samples_ref is None:
        con = duckdb.connect()
        con.execute("SET threads=2; SET memory_limit='3GB'")
        if _TMPDIR:
            con.execute(f"SET temp_directory='{str(_TMPDIR).replace(chr(92), '/')}'")
        samples = _samples_of(sql, bars, con)
        con.close()
    else:
        samples = samples_ref
    fkey = full.set_index(["ts_code", "time"])[["signal", "weight", "prio"]]

    got = {}
    with _cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for T, one in ex.map(_run_once, [(sql, bars, T) for T in samples]):
            got[T] = one
    mism = []
    n_cmp = 0
    for T in samples:
        tbl = got.get(T, {})
        for sym in syms:
            n_cmp += 1
            try:
                fs, fw, fp = fkey.loc[(sym, T)]
            except KeyError:
                continue
            ts_, tw_, tp_ = tbl.get(sym, (0, 0.0, 9.0))
            if int(fs) != ts_ or abs(float(fw) - tw_) > 1e-9:
                mism.append(dict(symbol=sym, time=str(T), full_signal=int(fs), trunc_signal=ts_,
                                 full_weight=round(float(fw), 6), trunc_weight=round(tw_, 6),
                                 full_prio=round(float(fp), 4),
                                 leg=_leg(fw, fp, tw_, wmap)))
    n_boll = sum(1 for m in mism if m["leg"] == "boll")
    n_panic = sum(1 for m in mism if m["leg"] == "panic")
    print(f"    · {tag}：{len(samples)} 时刻 × {len(syms)} 只 = {n_cmp} 比对 ⇒ "
          f"不一致 {len(mism)} 条（布林腿 {n_boll} ｜ 恐慌腿 {n_panic} ｜ "
          f"其它 {len(mism) - n_boll - n_panic}）")
    for m in mism[:5]:
        print(f"        {m['symbol']} {m['time']} {m['full_signal']}→{m['trunc_signal']} "
              f"weight {m['full_weight']}→{m['trunc_weight']} [{m['leg']}]")
    return n_boll, mism, full, samples


def main() -> int:
    global _TMPDIR
    t0 = time.time()
    _TMPDIR = Path(tempfile.mkdtemp(prefix="_adata_bolltrunc_"))
    try:
        print("== 布林腿 4h 桶投影 PIT（DEF-20261027-11）==")
        print(f"  窗口：bars {HIST_FROM} ~ {WIN1}（抽样 {WIN0}~{WIN1}）｜抽样上限 {SAMPLES}｜并发 {WORKERS}")
        syms = _universe(STRATS[0])
        bars = _load_bars(syms)
        print(f"  bars：{len(bars)} 行 / {bars['ts_code'].nunique()} 只 / "
              f"{bars['time'].min()} ~ {bars['time'].max()}")
        full_ok, why = _completeness(bars)
        print(f"  前置完整性：{'完整' if full_ok else '不完整'} —— {why}")
        if not full_ok:
            # 前置不满足 ⇒ 整套 SKIP（打印理由，不静默 pass）：判据依赖"全量基准"完整。
            for name in ("T1a " + STRATS[0].stem, "T1b " + STRATS[1].stem, "T2 负例自证"):
                skip(name, "5m bars 在钉死窗口内不完整 ⇒ 先补数再跑（理由已打印）")
            return 0

        # ---- T1：每个策略 布林腿不一致 = 0 ----
        full_of: dict[str, pd.DataFrame] = {}
        boll_prm = {}
        samples_ref = None
        for i, sp in enumerate(STRATS, start=1):
            sql, prm = _load_sql(sp)
            wmap = {"panic": {float(prm.get("majors_weight", 0.45)),
                              float(prm.get("alts_weight", 0.45))},
                    "boll": {float(prm.get("ub_w", 0.15)), float(prm.get("lb_w", 0.125))}}
            boll_prm[sp.name] = tuple(str(prm.get(k)) for k in BOLL_KEYS)
            # 锚点复用：两策略的 boll 参数一致 ⇒ 逐桶 held_* 相同 ⇒ 抽样点相同（省 ~5s/次）。
            # 参数一旦分叉就各自重算（判据不受影响，只是多花几秒）。
            reuse = samples_ref if (i > 1 and boll_prm[sp.name] == boll_prm[STRATS[0].name]) else None
            n_boll, mism, full, smp = _trunc_check(sp.name, sql, bars, syms, wmap,
                                                    samples_ref=reuse)
            full_of[sp.name] = full
            if reuse is None:
                samples_ref = smp
            ok(f"T1{'ab'[i - 1]} {sp.name}：布林腿不一致 = 0",
               n_boll == 0,
               f"布林腿 {n_boll} 条（总不一致 {len(mism)} 条；恐慌腿延迟属 DEF-20261027-10）")

        # ---- T2：负例自证（抹掉桶末判据 ⇒ 必须红）----
        sql_b, prm_b = _load_sql(STRATS[0])
        wmap_b = {"panic": {float(prm_b.get("majors_weight", 0.45)),
                            float(prm_b.get("alts_weight", 0.45))},
                  "boll": {float(prm_b.get("ub_w", 0.15)), float(prm_b.get("lb_w", 0.125))}}
        pat = re.compile(r" AND g\.t4_end >= g\.t4 \+ INTERVAL '\d+ minutes'")
        sql_mut, n_mut = pat.subn("", sql_b)
        ok("T2 负例：桶末判据真被抹掉（变异生效 4 处）", n_mut == 4,
           f"实测替换 {n_mut} 处（应为 4：held_up/held_dn/prio_up/prio_dn）")
        if n_mut == 4:
            # 复用正例的全量基准与抽样：前提是"完整数据上两版逐行一致"—— 由 T3 钉住。
            n_boll_mut, _, _, _ = _trunc_check("负例（回退成 s.time = g.t4_end）", sql_mut,
                                               bars, syms, wmap_b,
                                               full_ref=full_of[STRATS[0].name],
                                               samples_ref=samples_ref)
            ok("T2 负例自证：抹掉判据后布林腿不一致必须 > 0", n_boll_mut > 0,
               f"实测布林腿不一致 {n_boll_mut} 条 —— 0 条 = 本套件已失去敏感度（判红）")

            # ---- T3：完整数据上两版逐行一致 ⇒ 修复不改回测读数（判据②的唯一证据）----
            # ⚠️ 两版必须在**同一份 bars** 上跑再比：截短 history 会让 4h 指标（band_w/amt60b）
            #    少掉预热 ⇒ 信号本来就该不同（本人踩过一次：限定窗口段重跑 ⇒ 2401 行假差异）。
            a = full_of[STRATS[0].name].set_index(["ts_code", "time"]).sort_index()
            con = duckdb.connect()
            con.execute("SET threads=2; SET memory_limit='3GB'")
            if _TMPDIR:
                con.execute(f"SET temp_directory='{str(_TMPDIR).replace(chr(92), '/')}'")
            con.register("bars", bars)
            try:
                b = con.execute(sql_mut).fetchdf()
            finally:
                con.unregister("bars")
            con.close()
            b["time"] = pd.to_datetime(b["time"])
            b = b.set_index(["ts_code", "time"]).sort_index()
            same_idx = a.shape == b.shape and bool((a.index == b.index).all())
            n_diff = -1
            if same_idx:
                n_diff = int(sum(
                    (~((a[c].fillna(-999.0) - b[c].fillna(-999.0)).abs() <= 1e-12)).sum()
                    for c in ("signal", "weight", "prio", "leverage") if c in a.columns))
            ok("T3 完整数据上 修复版 vs 回退版 逐行一致（回测读数不变）",
               same_idx and n_diff == 0,
               f"索引一致={same_idx}｜差异行数={n_diff}")
    except AssertionError as e:
        ok("套件自身可执行（策略 SQL 形态未变）", False, str(e))
    finally:
        shutil.rmtree(_TMPDIR, ignore_errors=True)
    print(f"\n用时 {time.time() - t0:.1f}s")
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
