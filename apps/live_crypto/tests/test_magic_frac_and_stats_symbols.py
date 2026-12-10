# -*- coding: utf-8 -*-
r"""test_magic_frac_and_stats_symbols.py —— DEF-20261116-03 / -04 的回归。

跑法：`%PY% apps\live_crypto\tests\test_magic_frac_and_stats_symbols.py`
（rc=0 全绿 / rc=1 有 FAIL；`run_all.py` 会自动 glob 到本文件）

## 守什么（改回旧实现必须让它红）

| id | 缺陷单 | 旧行为（会红） | 新行为（本文件断言） |
|:--|:--|:--|:--|
| F1 | DEF-20261116-03 | magic 硬编码 `weight_rebalance=True` ⇒ frac-only 策略必抛 BadArgs | 探测到只有 `frac` ⇒ False；`sizing=frac_x_lev`、目标 = frac×leverage |
| F2 | DEF-20261116-03 | 同上 | 探测到 `weight` ⇒ 仍 True（旧行为逐行不变） |
| F3 | DEF-20261116-03 | 同上 | 只有 `signal`（无 weight 无 frac）⇒ 仍抛 BadArgs（反例不许被放过） |
| F4 | DEF-20261116-03 | frac 只在开仓行给 ⇒ 撞 24h 闸后只报「权重过期」，分不清口径 | reason 前缀 `frac_stale：`（闸不放宽，只让原因可见） |
| F5 | DEF-20261116-03 | 同上 | weight 口径过期**不许**被标成 `frac_stale`（防过度标注） |
| S1 | DEF-20261116-04 | `stats()` 判缓存里全部标的 ⇒ 残留旧标的永远不达标 | `symbols=` 白名单只判请求标的；缺失标的 `ok=False` + `symbols_absent` |
| S2 | DEF-20261116-04 | 同上 | 不传 `symbols` ⇒ 旧语义（全缓存）逐值不变 |
| P1 | DEF-20261116-04 | `_seed_made_progress` 把 `min_after>0` 当进展 ⇒ 空转也报 SEEDING | 只认 `min_after > min_before`（或 pages/bars>0）；补前=补后=2400 判零进展 |
"""
from __future__ import annotations

import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                  # noqa: E402

from live_crypto import bars_cache as BC             # noqa: E402
from live_crypto import magic as M                   # noqa: E402

FAIL = 0
PASS = 0


def _check(name: str, cond, detail: str = "") -> None:
    global FAIL, PASS
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"：{detail}" if detail else ""))


def _close(name: str, got, want, tol: float = 1e-9) -> None:
    ok = got is not None and abs(float(got) - float(want)) <= tol
    _check(name, ok, f"got={got!r} want≈{want!r}")


# ────────────────────────── 合成策略与 bars ──────────────────────────

_STRAT_TMPL = """CONFIG = {
    "name": "%(name)s",
    "freq": "240min",
    "universe": "crypto:BTCUSDT,ETHUSDT",
    "period": ["20250101", "20261231"],
    "bars": "crypto:4h",
    "params": {"frac": 0.10, "leverage": 1.0},
}
REQUIRES = {"fields": ["open", "close"]}


def signals(ctx):
    return ctx.sql_signal(\"\"\"%(sql)s\"\"\")
"""


def _write_strategy(dirpath: Path, name: str, sql: str) -> Path:
    p = dirpath / f"{name}.py"
    p.write_text(_STRAT_TMPL % {"name": name, "sql": sql}, encoding="utf-8")
    return p


BAR4H_MS = 14_400_000


def _bars_4h(symbols=("BTCUSDT", "ETHUSDT"), n: int = 4):
    now_ms = int(time.time() * 1000)
    last = (now_ms // BAR4H_MS) * BAR4H_MS - BAR4H_MS
    rows = []
    for sym in symbols:
        for k in range(n):
            rows.append({
                "ts_code": sym,
                "time": last - (n - 1 - k) * BAR4H_MS,
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                "vol": 1.0, "amount": 100.0,
            })
    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["time"], unit="ms")
    return df


# ────────────────────────── F1/F2/F3：口径探测 ──────────────────────────

def t_frac_only(tmp: Path) -> None:
    print("=== F1 frac-only：探测到 frac 没有 weight ⇒ False，目标 = frac×leverage ===")
    sql = ("SELECT ts_code, time, CAST(1 AS INTEGER) AS signal, "
           "CAST(0.10 AS DOUBLE) AS frac, CAST(0.0 AS DOUBLE) AS prio, "
           "CAST(2.0 AS DOUBLE) AS leverage FROM bars")
    strat = _write_strategy(tmp, "synth_frac_only", sql)
    out = M.targets_from_bars(_bars_4h(), str(strat), tmp / "work_frac")
    _check("F1 weight_rebalance=False", out.get("weight_rebalance") is False,
           repr(out.get("weight_rebalance")))
    _check("F1 sizing=frac_x_lev", out.get("sizing") == M.SIZING_FRAC_X_LEV,
           repr(out.get("sizing")))
    _check("F1 n_targets=2", len(out.get("targets") or {}) == 2, repr(out.get("targets")))
    for sym in ("BTCUSDT", "ETHUSDT"):
        _close(f"F1 {sym} target=0.10×2.0", (out.get("targets") or {}).get(sym), 0.20)
    _check("F1 expired 为空", not out.get("expired"), repr(out.get("expired")))


def t_weight_kept(tmp: Path) -> None:
    print("=== F2 weight 口径：探测到 weight ⇒ True（旧行为不变）===")
    sql = ("SELECT ts_code, time, CAST(1 AS INTEGER) AS signal, "
           "CAST(0.50 AS DOUBLE) AS weight, CAST(0.0 AS DOUBLE) AS prio, "
           "CAST(1.0 AS DOUBLE) AS leverage FROM bars")
    strat = _write_strategy(tmp, "synth_weight", sql)
    out = M.targets_from_bars(_bars_4h(), str(strat), tmp / "work_weight")
    _check("F2 weight_rebalance=True", out.get("weight_rebalance") is True,
           repr(out.get("weight_rebalance")))
    _check("F2 sizing=weight", out.get("sizing") == M.SIZING_WEIGHT, repr(out.get("sizing")))
    for sym in ("BTCUSDT", "ETHUSDT"):
        _close(f"F2 {sym} target=0.50", (out.get("targets") or {}).get(sym), 0.50)


def t_signal_only_still_red(tmp: Path) -> None:
    print("=== F3 反例：只有 signal（无 weight 无 frac）⇒ 仍抛 BadArgs ===")
    sql = "SELECT ts_code, time, CAST(1 AS INTEGER) AS signal FROM bars"
    strat = _write_strategy(tmp, "synth_signal_only", sql)
    msg = ""
    try:
        M.targets_from_bars(_bars_4h(), str(strat), tmp / "work_sig")
    except Exception as e:                                # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
    _check("F3 抛 BadArgs", "BadArgs" in msg, msg or "（没抛异常）")
    _check("F3 守卫原文仍指向 weight_rebalance=True",
           "weight_rebalance=True" in msg, msg)


# ────────────────────────── F4/F5：frac_stale 可见性 ──────────────────────────

def _decisions(path: Path, *, size_col: str, t_old: pd.Timestamp,
               t_new: pd.Timestamp) -> Path:
    """最新 bar 是持仓行（signal=-1、尺寸列 NULL），真实尺寸只在 t_old 那一行。"""
    row_old = {"ts_code": "BTCUSDT", "time": t_old, "signal": 1,
               "frac": None, "weight": None, "leverage": 2.0}
    row_new = {"ts_code": "BTCUSDT", "time": t_new, "signal": -1,
               "frac": None, "weight": None, "leverage": None}
    if size_col == "frac":
        row_old["frac"] = 0.10
    else:
        row_old["weight"] = 0.10
    pd.DataFrame([row_old, row_new]).to_parquet(path, index=False)
    return path


def t_frac_stale_visible(tmp: Path) -> None:
    print("=== F4 frac 只在开仓行给 + 超 24h ⇒ 置 0 但 reason 标 frac_stale ===")
    # 🔴 2026-12-09：**显式用 edge 语义**。新鲜度闸（每标的权重年龄）只在 `edge` 下适用；
    #    `state`（缺省，= 回测口径「每只取最近一次声明」）下这个锚点天然是开仓 bar，
    #    持有越久越"陈旧" ⇒ 会把正常持仓误平（momo 3 只里 2 只 32h/28h）。
    #    闸本身一个字没放宽：本条用例仍然钉着它。
    pq = _decisions(tmp / "dec_frac_stale.parquet", size_col="frac",
                    t_old=pd.Timestamp("2026-11-10 00:00:00"),
                    t_new=pd.Timestamp("2026-11-16 00:00:00"))
    out = M.targets_from_decisions(str(pq), semantics="edge")
    _check("F4 sizing=frac_x_lev", out.get("sizing") == M.SIZING_FRAC_X_LEV,
           repr(out.get("sizing")))
    _close("F4 过期目标置 0", (out.get("targets") or {}).get("BTCUSDT"), 0.0)
    info = (out.get("expired") or {}).get("BTCUSDT") or {}
    _check("F4 reason 带 frac_stale 前缀",
           str(info.get("reason") or "").startswith("frac_stale："), repr(info.get("reason")))
    _check("F4 reason 仍说明过期", "目标权重过期" in str(info.get("reason") or ""),
           repr(info.get("reason")))
    _check("F4 expired.info.sizing=frac_x_lev", info.get("sizing") == M.SIZING_FRAC_X_LEV,
           repr(info.get("sizing")))

    # 同一形态但 frac 是新鲜的 ⇒ 目标保留（只标真过期，不许误杀）
    pq2 = _decisions(tmp / "dec_frac_fresh.parquet", size_col="frac",
                     t_old=pd.Timestamp("2026-11-15 23:00:00"),
                     t_new=pd.Timestamp("2026-11-16 00:00:00"))
    out2 = M.targets_from_decisions(str(pq2), semantics="edge")
    _close("F4 新鲜 frac 目标=-1×0.10×2.0", (out2.get("targets") or {}).get("BTCUSDT"), -0.20)
    _check("F4 新鲜 frac 不标过期", not out2.get("expired"), repr(out2.get("expired")))


def t_weight_stale_not_frac_label(tmp: Path) -> None:
    print("=== F5 weight 口径过期不许标成 frac_stale（防过度标注）===")
    pq = _decisions(tmp / "dec_weight_stale.parquet", size_col="weight",
                    t_old=pd.Timestamp("2026-11-10 00:00:00"),
                    t_new=pd.Timestamp("2026-11-16 00:00:00"))
    out = M.targets_from_decisions(str(pq), semantics="edge")
    _check("F5 sizing=weight", out.get("sizing") == M.SIZING_WEIGHT, repr(out.get("sizing")))
    info = (out.get("expired") or {}).get("BTCUSDT") or {}
    _check("F5 reason 不含 frac_stale", "frac_stale" not in str(info.get("reason") or ""),
           repr(info.get("reason")))
    _check("F5 reason 仍是过期文案", "目标权重过期" in str(info.get("reason") or ""),
           repr(info.get("reason")))


# ────────────────────────── S1/S2：stats 白名单 ──────────────────────────

DAY_MS = 86_400_000


def _cache_parquet(path: Path, symbols, n: int = 12) -> Path:
    now_ms = int(time.time() * 1000)
    last = (now_ms // DAY_MS) * DAY_MS - DAY_MS
    rows = []
    for sym in symbols:
        for k in range(n):
            rows.append({
                "ts_code": sym,
                "time": last - (n - 1 - k) * DAY_MS,
                "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                "vol": 1.0, "amount": 1.0,
            })
    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["time"], unit="ms")
    df.to_parquet(path, index=False)
    return path


def t_stats_symbols_whitelist(tmp: Path) -> None:
    print("=== S1 stats(symbols=…) 只判请求标的；缺标的 ok=False ===")
    p = _cache_parquet(tmp / "bars_cache_1d.parquet",
                       ["BTCUSDT", "ETHUSDT", "XRPUSDT"], n=12)
    ok = BC.stats(p, interval="1d", warmup_bars=10,
                  symbols=["BTCUSDT", "ETHUSDT"])
    _check("S1 子集 ok=True", ok.get("ok") is True, repr(ok.get("detail")))
    _check("S1 symbols=2", ok.get("symbols") == 2, repr(ok.get("symbols")))
    _check("S1 symbols_requested=2", ok.get("symbols_requested") == 2,
           repr(ok.get("symbols_requested")))
    _check("S1 无缺失", ok.get("n_symbols_absent") == 0, repr(ok.get("n_symbols_absent")))

    bad = BC.stats(p, interval="1d", warmup_bars=10,
                   symbols=["BTCUSDT", "SOLUSDT"])
    _check("S1 缺标的 ok=False", bad.get("ok") is False, repr(bad.get("detail")))
    _check("S1 缺 1 只", bad.get("n_symbols_absent") == 1, repr(bad.get("n_symbols_absent")))
    _check("S1 symbols_absent 列出 SOLUSDT",
           "SOLUSDT" in (bad.get("symbols_absent") or []), repr(bad.get("symbols_absent")))
    _check("S1 detail 说明缺标的", "请求标的缺" in str(bad.get("detail") or ""),
           repr(bad.get("detail")))


def t_stats_without_symbols_old_semantics(tmp: Path) -> None:
    print("=== S2 不传 symbols ⇒ 旧语义：判缓存里全部标的 ===")
    p = _cache_parquet(tmp / "bars_cache_1d_old.parquet",
                       ["BTCUSDT", "ETHUSDT", "XRPUSDT"], n=12)
    out = BC.stats(p, interval="1d", warmup_bars=10)
    _check("S2 ok=True", out.get("ok") is True, repr(out.get("detail")))
    _check("S2 symbols=3（全缓存）", out.get("symbols") == 3, repr(out.get("symbols")))
    _check("S2 不产生白名单键", "symbols_requested" not in out, repr(sorted(out)))


# ────────────────────────── P1：seed 进展判据 ──────────────────────────

def t_seed_progress(tmp: Path) -> None:
    print("=== P1 min_after==min_before 不算进展（零进展不许报 SEEDING） ===")
    from live_crypto import monitor as MON                        # noqa: PLC0415
    base = {"pages": 0, "bars": 0, "min_before": 2400, "min_after": 2400}
    _check("P1 补前=补后=2400 ⇒ 零进展",
           MON._seed_made_progress(base) is False, repr(base))
    _check("P1 补前=补后=0 ⇒ 零进展",
           MON._seed_made_progress(dict(base, min_before=0, min_after=0)) is False)
    _check("P1 min_after>min_before ⇒ 有进展",
           MON._seed_made_progress(dict(base, min_after=2401)) is True)
    # 🔴 2026-12-07：`pages>0` / `bars>0` **不再等于"有进展"** —— 空转事故里
    #    `pages=6 / bars=6409` 但缓存一行没多（删了又原样拉回）。进展只认净增量。
    _check("P1 pages>0 但净增 0 ⇒ **无**进展（旧判据在这里会误判）",
           MON._seed_made_progress(dict(base, pages=1)) is False)
    _check("P1 bars>0 但净增 0 ⇒ **无**进展",
           MON._seed_made_progress(dict(base, bars=1)) is False)
    _check("P1 bars>0 且总行数增加 ⇒ 有进展",
           MON._seed_made_progress(dict(base, bars=1,
                                        rows_before=100, rows_after=101)) is True)


# ────────────────────────── main ──────────────────────────

def _run(name: str, fn, tmp: Path) -> None:
    try:
        fn(tmp)
    except Exception:                                     # noqa: BLE001
        global FAIL
        FAIL += 1
        print(f"  [FAIL] {name} 抛异常：")
        traceback.print_exc()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="magic_frac_test_") as td:
        tmp = Path(td)
        _run("F1", t_frac_only, tmp)
        _run("F2", t_weight_kept, tmp)
        _run("F3", t_signal_only_still_red, tmp)
        _run("F4", t_frac_stale_visible, tmp)
        _run("F5", t_weight_stale_not_frac_label, tmp)
        _run("S1", t_stats_symbols_whitelist, tmp)
        _run("S2", t_stats_without_symbols_old_semantics, tmp)
        _run("P1", t_seed_progress, tmp)
    print(f"\n=== {'PASS' if FAIL == 0 else 'FAIL'} ===  PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
