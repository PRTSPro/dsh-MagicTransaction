# -*- coding: utf-8 -*-
r"""data_plane.py —— 实盘**数据面**的三条判据（2026-12-07，Stage 4）。

## 为什么需要这一层

2026-12-07 核查 `crypto_magic_isoI_momo_v1` 上实盘时发现两个**不会报错的失效**：

1. **派生列缺来源**：策略声明了 5 个派生列，实盘只实现 2 个 ⇒ `derived_cols_of` 会抛
   （这个是**会**报错的，挡住了一半）。但反过来"声明了、装配了、却整列 NaN"没人管 ——
   策略照常跑，腿静默不触发，rc=0。
2. **窗口不足**：策略要 2400 根 4h（400 天），缓存只留 21 天（126 根）。此时
   `_machine()` 里 `n_obs < min_obs(600)` ⇒ **每根 bar 都出 0 目标**，
   策略"正常运行、正常出目标、一笔不开"，C1~C7 全绿也抓不到。

⇒ 本模块把那两条做成**可判红**的判据（rc=1 且理由点名），而不是靠人看日志。

## 三条判据（每条都能单独变红）

| 代号 | 判什么 | 红的样子 |
|:--|:--|:--|
| `DERIVED_DECLARED` | `derived_cols_of(spec)` 对策略声明的列**全部**有实现 | `UnimplementedDerivedColumn` |
| `WINDOW_DEPTH` | 每只标的的 bar 根数 ≥ `max(need.min_bars, min_obs)` | `窗口不足：126 < 2400`（**点名根数**） |
| `COLUMN_SOURCE` | 每个声明列在**窗口尾部**都真有非空值（不是全 NULL / 不是常量占位） | `列无来源：qv20 尾部非空 0/24` |

`min_obs` 从策略 `CONFIG.params.min_obs` 读（策略自己的开仓门槛）；没声明则只按
`need.min_bars` 判。**两者取大**：窗口既够缓存判据、也够策略自己的观测数门槛。

## 用法

```bat
:: 判定模式（读缓存，缺省 <state>/magic_work/bars_cache_<iv>.parquet）
%PY% -m live_crypto.data_plane --strategy <策略文件> --state <隔离 state> --json

:: 离线模式（直接喂一份 bars parquet —— 负例用这个，不用起缓存）
%PY% -m live_crypto.data_plane --strategy <策略文件> --bars-parquet <p> --json
```

退出码：`0` 全绿 / `1` 有红（理由见 `reds[].code`）/ `2` 参数错。

## 边界（刻意不做的）

* **不拒跑**：本模块只出判据，`magic.run_round` 把结果写进轮记录（`out["data_plane"]`）。
  在轮内硬拒会停掉引擎 ⇒ 裸仓无人管 —— 那是比"零交易"更坏的结果。
* **不猜**：窗口根数、列名、min_obs 全部来自策略与实测 bars，不写默认值兜底。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 尾部取样比例：只看窗口最后这一段（策略只对**最新**那根 bar 出目标，
#: 头部 NULL 不致命；尾部 NULL 才致命）。取 max(尾部比例, 24 根)。
TAIL_FRAC = 0.05
TAIL_MIN_BARS = 24
#: 尾部非空覆盖率下限。**不取 100%** 的理由（2026-12-07 实测，不是为了让判据变绿）：
#: `lsr_last` / `oi_last` 是**桶内 arg_max** 语义 ⇒ 最新 1~2 个 4h 桶的 5m 采样尚未封口，
#: 尾部 240 行里必然有 2~4 行为 NULL（实测 236/240 = 98.3%）。
#: 本判据要抓的是**"整列没有来源"**（seed 没铺 / REST 全失败 / klines 缺列 ⇒ 0%~50%），
#: 不是"桶边界未封口"。0.95 落在两者之间：既能放过边界效应，又能抓住大面积缺。
TAIL_MIN_COVERAGE = 0.95


class DataPlaneRed(RuntimeError):
    """判据红（带代号，便于证据里 grep）。"""


def _reds_append(reds: list[dict], code: str, detail: str) -> None:
    reds.append({"code": code, "detail": detail})


def declared_columns(spec: dict) -> list[str]:
    """策略声明的派生列（`crypto_columns`，字符串或列表都收）。"""
    cols = spec.get("crypto_columns") or []
    if isinstance(cols, str):
        cols = [cols]
    return [str(c).strip() for c in cols if str(c).strip()]


def check_declared(spec: dict) -> dict:
    """`DERIVED_DECLARED`：声明的每一列都有实现（调 `derived_cols_of`，它会抛）。"""
    from . import magic                                        # noqa: PLC0415

    want = declared_columns(spec)
    funding, metrics = magic.derived_cols_of(spec)              # 抛 = 红
    metric_cols, bar_cols = magic.split_derived(metrics)
    got = sorted(funding) + metric_cols + bar_cols
    return {"ok": True, "declared": want, "funding": sorted(funding),
            "metric_columns": metric_cols, "bar_columns": bar_cols, "implemented": got}


def required_bars(spec: dict, need: dict | None = None) -> dict:
    """窗口要求 = `max(need.min_bars, 策略 min_obs)`（两者取大，各自都记下来）。"""
    params = spec.get("params") or {}
    try:
        min_obs = int(float(params.get("min_obs") or 0))
    except (TypeError, ValueError):
        min_obs = 0
    need_bars = int((need or {}).get("min_bars") or 0)
    req = max(need_bars, min_obs)
    why = ("need.min_bars" if req == need_bars and need_bars >= min_obs
           else "策略 min_obs" if req == min_obs else "两者相等")
    return {"required": int(req), "need_min_bars": need_bars, "strategy_min_obs": min_obs,
            "binding": why, "criterion": str((need or {}).get("criterion") or "")}


def check_window(bars, spec: dict, *, need: dict | None = None,
                 exhausted=None) -> dict:
    """`WINDOW_DEPTH`：逐标的 bar 根数 ≥ `required_bars()`。红时**点名根数**。

    `exhausted`（2026-12-27 与 `bars_cache._exhausted_ok` 同一口径）：源侧穷尽的上架晚标的
    （如 RAVEUSDT 2268 根 < 2400）按「自其首根到窗口末端连续」验收，不再把整轮数据面判红；
    未标 exhausted 的短标的照旧判红（不放宽）。
    """
    req = required_bars(spec, need)
    reds: list[dict] = []
    if bars is None or not len(bars):
        _reds_append(reds, "WINDOW_DEPTH", "窗口为空（0 根）⇒ 窗口不足")
        return {"ok": False, "reds": reds, **req, "per_symbol_min": 0, "n_symbols": 0}
    counts = bars.groupby("ts_code").size()
    got_min = int(counts.min())
    n_sym = int(len(counts))
    _ex_ok: set = set()
    if exhausted and need and not need.get("bucket_4h"):
        from . import bars_cache                              # noqa: PLC0415
        _ex_ok = bars_cache._exhausted_ok(bars, need=need, need_n=int(req["required"]),
                                          exhausted=exhausted)
    short = sorted([(int(v), str(k)) for k, v in counts.items()
                    if int(v) < req["required"] and str(k) not in _ex_ok])
    if short:
        _reds_append(
            reds, "WINDOW_DEPTH",
            f"窗口不足：每只标的 {got_min} 根 < 需 {req['required']} 根"
            f"（need.min_bars={req['need_min_bars']} / 策略 min_obs={req['strategy_min_obs']}）"
            f"⇒ 策略的 n_obs 门槛不成立，会**照常出目标但全是 0**（静默零交易）"
            f"｜不达标 {len(short)}/{n_sym} 只：{[s for _v, s in short[:5]]}")
    return {"ok": not reds, "reds": reds, **req, "per_symbol_min": got_min,
            "per_symbol_max": int(counts.max()), "n_symbols": n_sym,
            "per_symbol_median": int(counts.median()),
            "exhausted_short_ok": sorted(_ex_ok)}


def check_columns(bars, spec: dict, *, tail_frac: float = TAIL_FRAC,
                  tail_min_bars: int = TAIL_MIN_BARS,
                  min_coverage: float = TAIL_MIN_COVERAGE) -> dict:
    """`COLUMN_SOURCE`：每个声明列在**窗口尾部**都真有非空值。

    「真有非空值」= 该列存在 且 尾部非空覆盖率 ≥ `min_coverage`。
    尾部 = 每只标的窗口的最后 `max(尾部比例, tail_min_bars)` 根（**按标的各算**）。
    """
    reds: list[dict] = []
    cols = declared_columns(spec)
    if bars is None or not len(bars):
        _reds_append(reds, "COLUMN_SOURCE", "窗口为空，无法判列来源")
        return {"ok": False, "reds": reds, "columns": {}}
    info: dict = {}
    for c in cols:
        if c not in bars.columns:
            _reds_append(reds, "COLUMN_SOURCE", f"列无来源：bars 里没有 {c} 这一列")
            info[c] = {"present": False}
            continue
        judged = 0
        ok_rows = 0
        for _sym, g in bars.groupby("ts_code", sort=False):
            n_tail = max(int(tail_min_bars), int(round(len(g) * float(tail_frac))))
            tail = g.tail(max(1, n_tail))[c]
            judged += int(len(tail))
            ok_rows += int(tail.notna().sum())
        cov = (ok_rows / judged) if judged else 0.0
        uniq = bars[c].dropna().nunique()
        info[c] = {"present": True, "tail_rows": judged, "tail_nonnull": ok_rows,
                   "tail_coverage": round(float(cov), 6), "n_distinct": int(uniq),
                   "null_rows": int(bars[c].isna().sum())}
        if cov < min_coverage:
            _reds_append(
                reds, "COLUMN_SOURCE",
                f"列无来源：{c} 尾部非空 {ok_rows}/{judged} = {cov:.1%} < {min_coverage:.0%}"
                f"（整列 NaN 或大面积缺 → 该腿会带着假输入跑）")
    return {"ok": not reds, "reds": reds, "columns": info}


def check(spec: dict, bars, *, need: dict | None = None, now_ms: int | None = None,
          max_age_s: int | None = None, exhausted=None) -> dict:
    """跑三条判据，返回 `{ok, reds, ...}`（不抛；抛的只有 `derived_cols_of` 那一条）。"""
    reds: list[dict] = []
    out: dict = {"schema": 1, "ok": True, "reds": reds}
    try:
        out["declared"] = check_declared(spec)
    except Exception as e:                                    # noqa: BLE001
        _reds_append(reds, "DERIVED_DECLARED", f"{type(e).__name__}: {e}")
        out["declared"] = {"ok": False}
    out["window"] = check_window(bars, spec, need=need, exhausted=exhausted)
    out["column_source"] = check_columns(bars, spec)
    for part in ("window", "column_source"):
        if not out[part]["ok"]:
            reds.extend(out[part]["reds"])
    # asof 列的**新鲜度**（asof 会沿用旧值 ⇒ 覆盖率看不出"数据停在几天前"）
    if max_age_s and bars is not None and "top_lsr_last" in getattr(bars, "columns", []):
        import pandas as pd                                   # noqa: PLC0415
        _t = pd.to_datetime(bars["time"]).max()
        if now_ms is not None and _t is not None and _t == _t:
            age_s = int(max(0.0, (int(now_ms) / 1000.0) - float(pd.Timestamp(_t).timestamp())))
            out["bar_age_s"] = age_s
    out["ok"] = not reds
    return out


def _load_bars_from_cache(state_dir: Path, spec: dict):
    from . import bars_cache                                  # noqa: PLC0415

    iv = str(spec.get("interval") or "5m")
    p = bars_cache.cache_path(state_dir, iv)
    if not p.exists():
        raise FileNotFoundError(f"缓存不存在：{p}")
    return bars_cache.load(p, bar_ms=int(spec.get("bar_ms") or bars_cache.BAR_MS))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.data_plane",
                                 description="实盘数据面判据（派生列来源 / 窗口深度）")
    ap.add_argument("--strategy", required=True, help="策略文件路径")
    ap.add_argument("--bars-parquet", default="", help="直接喂一份 bars（离线模式）")
    ap.add_argument("--state", default="", help="读 <state>/magic_work/bars_cache_<iv>.parquet")
    ap.add_argument("--now-ms", type=int, default=0)
    ap.add_argument("--max-age-s", type=int, default=0, help=">0 ⇒ 同时判 bar 新鲜度")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from . import intraday, magic                              # noqa: PLC0415

    spec = intraday.load_spec(a.strategy)
    need = magic.live_need(spec)
    if a.bars_parquet:
        from . import bars_cache                             # noqa: PLC0415
        # 经 bars_cache.load 读（受控入口：列/类型白名单 `_norm(where=…)`，DEF-20261208-04），
        # 不在本文件另起一份无界 read_parquet。
        bars = bars_cache.load(a.bars_parquet,
                               bar_ms=int(spec.get("bar_ms") or bars_cache.BAR_MS))
    elif a.state:
        bars = _load_bars_from_cache(Path(a.state), spec)
    else:
        print("[bad_args] 必须给 --bars-parquet 或 --state", file=sys.stderr)
        return 2
    _exh = None
    if a.state:
        from . import bars_cache                              # noqa: PLC0415
        _exh = set(bars_cache.load_exhausted(Path(a.state)))
    res = check(spec, bars, need=need, now_ms=(a.now_ms or None),
                max_age_s=(a.max_age_s or None), exhausted=_exh)
    res.update({"strategy": str(spec.get("path") or a.strategy),
                "need": need, "bars_rows": int(len(bars)) if bars is not None else 0,
                "bars_symbols": int(bars["ts_code"].nunique()) if len(bars) else 0})
    if a.json:
        print(json.dumps({"schema": 1, "ok": bool(res["ok"]), "command": "data_plane.check",
                          "data": res}, ensure_ascii=False, default=str))
    else:
        print(("✓ " if res["ok"] else "✗ ") + f"数据面判据：{len(res['reds'])} 条红")
        w = res["window"]
        print(f"  窗口：每只 {w.get('per_symbol_min')}~{w.get('per_symbol_max')} 根"
              f"（需 ≥ {w.get('required')} = max(need {w.get('need_min_bars')}, "
              f"min_obs {w.get('strategy_min_obs')})）｜{w.get('n_symbols')} 只")
        for c, v in (res.get("column_source") or {}).get("columns", {}).items():
            print(f"  列 {c:16s} 尾部非空 {v.get('tail_coverage')} "
                  f"/ 非空行 {v.get('tail_nonnull')}/{v.get('tail_rows')} "
                  f"/ 不同值 {v.get('n_distinct')}")
        for r in res["reds"]:
            print(f"  ✗ [{r['code']}] {r['detail']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
