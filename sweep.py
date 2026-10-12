# -*- coding: utf-8 -*-
r"""参数寻优（sweep）—— 网格扫描 → 平坦区稳健推荐 → 样本外只验证。

移植自 CHESHI（D:\CHESHI）optimize/ 与 engine/parameter_analyzer.py，**按本仓口径重写**。
为什么不照抄（2026-10-11 原版验证实测，逐例证据见 工作区\CHESHI移植调研_20261011\原版验证_参数寻优.md）：

  🔴 1. 平坦区的**符号 bug**：原版 threshold = best×0.95，best<0（夏普为负的现实情形）时
        threshold 比 best **更靠零** ⇒ 邻居永不达标 ⇒ 平坦区恒为单点、推荐退回峰顶
        （实测 3000 组全负网格 3000/3000 单点）。本模块改为**向零方向放宽 5%**：
        threshold = best − |best|×rel（正 best 得 0.95×best、负 best 得 1.05×best），
        并用「全负网格」钉回归（tests\test_sweep.py）。
  🔴 2. 类别/字符串参数原版**直接崩**（float(values[left])），SKILL 声称的「退化为最优组」到不了；
        布尔参数在并列时被「最近值折算」推荐成更差的一组。本模块：非数值参数不做平坦区，
        直接取「最优组」，并列按网格声明序取先出现者（确定性、可复现）。
  ⚠️ 3. 原版「平坦区中点」= 端点算术平均，**通常不是测过的点**（[1,2,3,10] 全平 ⇒ 推荐 5.5，
        而已测值均值 4.0）⇒ 推荐值可能从未跑过。本模块推荐**已测值中距中点最近者**
        （类型安全，且「推荐的这一组真的跑过」）。
  ⚠️ 4. 原版空网格静默跳过并复用旧结果文件。本模块空网格/空值列表一律 fail loudly。

保留原版**正确**的部分：stability = 1 − CV（**总体** std ddof=0，实测手算一致）；
train 调参 / OOS **只验证不改参**；OOS 同时跑「推荐组」与「train 峰顶组」做对照。

本仓口径（与 backtest CLI 同源）：
  · 五件套 fill_mode=next_open / sell_fill=close / defer_max=3 / capital / converge 显式注入并留痕；
  · 排序指标缺省 **window_sharpe**（窗口口径）—— 引擎 perf.sharpe 按**整段 bars** 算，
    短窗口被区间前平坦段稀释（backtest-cli 铁律：短窗口以 window_perf 为准）；
  · 每组跑完**不落产物区**（report_root=None，避免 N 份 bars 快照撑爆磁盘），
    但整批在 报告\回测\<策略>\_sweep\<批次>\ 下落 sweep.json / recommended.json / report.md。
"""
from __future__ import annotations

import itertools
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import BadArgs, Rejected, StrategyError   # Rejected：业务拒绝（rc=1，如全体组合失败）

DEFAULT_METRIC = "window_sharpe"
# 可选排序指标（metric → 取值路径说明，全部来自单组回测的返回值）
METRICS = {
    "window_sharpe": "窗口口径夏普（reports._window_perf；短窗口用这个）",
    "window_annualized": "窗口口径年化（几何）",
    "window_total_return": "窗口口径总收益",
    "window_max_drawdown": "窗口口径最大回撤（正分数；越小越好 ⇒ 排序时取负号）",
    "sharpe": "引擎口径夏普（整段 bars，含区间前平坦段稀释）",
    "annualized": "引擎口径年化（算术 mean×N）",
    "total_return": "引擎口径总收益",
    "max_drawdown": "引擎口径最大回撤（正分数；越小越好）",
    "calmar": "窗口口径 年化/回撤",
    "sortino": "窗口口径 Sortino（标准目标下行偏差）",
    "trades": "成交笔数（样本量，不用于选优时可作诊断）",
}
# 越小越好的指标（选优时取负号参与比较，报告里仍按原值展示）
LOWER_IS_BETTER = {"window_max_drawdown", "max_drawdown"}
_MAX_COMBOS_DEFAULT = 60


# ══════════════════════════════════════════════════════════════════
# spec 读取与校验
# ══════════════════════════════════════════════════════════════════

_SPEC_KEYS = {"strategy", "universe", "pool", "bars", "bars_intraday", "fill_mode", "sell_fill",
              "defer_max", "capital", "converge", "period", "oos", "grid", "base_params",
              "metric", "max_combos", "out_root", "note"}
_DATE_KEYS = ("period", "oos")


def _check_date(v: Any, where: str) -> str:
    s = str(v or "")
    if not (len(s) == 8 and s.isdigit()):
        raise BadArgs(f"spec.{where} 须为 8 位日期 YYYYMMDD，得到 {v!r}")
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError:
        raise BadArgs(f"spec.{where} 不是合法日期：{s!r}") from None
    return s


def load_spec(path: str) -> dict[str, Any]:
    """读并校验 spec；未知键 fail loudly（防拼错静默失效，与 params_override 同纪律）。"""
    p = Path(path)
    if not p.is_file():
        raise BadArgs(f"spec 文件不存在：{path}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise BadArgs(f"spec 不是合法 JSON：{e}") from None
    if not isinstance(raw, dict):
        raise BadArgs("spec 顶层须是对象（{...}）")

    # 下划线开头的键是**注释**（JSON 没有注释语法，模板里用 "_comment" 写用法）——忽略
    unknown = sorted(k for k in set(raw) - _SPEC_KEYS if not str(k).startswith("_"))
    if unknown:
        raise BadArgs(f"spec 含未知键 {unknown}；可用键：{sorted(_SPEC_KEYS)}"
                      f"（下划线开头的键视作注释，会被忽略）")

    strat = str(raw.get("strategy") or "")
    if not strat:
        raise BadArgs("spec.strategy 缺失（策略文件路径）")
    if not os.path.isabs(strat):
        # 相对路径解析顺序（依次尝试，全不中才报错并列出试过的路径）：
        #   ① 相对当前工作目录（在 apps/ 下跑时写 strategy\examples\...）
        #   ② 相对 **spec 文件所在目录**（spec 与策略放一起时最直观）
        #   ③ 相对策略包目录 apps\strategy（写 examples\ashare\xxx.py）
        pkg = os.path.dirname(os.path.abspath(__file__))
        tried = [os.path.abspath(strat), os.path.join(os.path.dirname(os.path.abspath(path)), strat),
                 os.path.join(pkg, strat)]
        for cand in tried:
            if os.path.isfile(cand):
                strat = cand
                break
        else:
            raise BadArgs(f"spec.strategy 指向的文件不存在：{raw.get('strategy')!r}；"
                          f"已尝试 {[os.path.normpath(t) for t in tried]}")
    if not os.path.isfile(strat):
        # 绝对路径同样要核存在性（2026-10-12 自测抓到：改相对路径解析时漏掉这一句 ⇒
        # 不存在的绝对路径会一路跑到管线里才炸，错误分级从 bad_args(2) 退化成内部错误(3)）
        raise BadArgs(f"spec.strategy 指向的文件不存在：{raw.get('strategy')!r}")

    grid = raw.get("grid")
    if not isinstance(grid, dict) or not grid:
        raise BadArgs("spec.grid 必须是非空对象：{参数名: [候选值, ...]}")
    for k, vals in grid.items():
        if not isinstance(vals, list) or not vals:
            raise BadArgs(f"spec.grid[{k!r}] 必须是非空数组（每个候选值都要能被回测）")
    period = raw.get("period")
    if not isinstance(period, dict) or not period.get("start") or not period.get("end"):
        raise BadArgs("spec.period 缺失或不全：须 {start: YYYYMMDD, end: YYYYMMDD}")
    spec: dict[str, Any] = dict(raw)
    spec["strategy"] = strat
    spec["grid"] = grid
    spec["period"] = {"start": _check_date(period["start"], "period.start"),
                      "end": _check_date(period["end"], "period.end")}
    if spec["period"]["start"] > spec["period"]["end"]:
        raise BadArgs(f"spec.period 起止颠倒：{spec['period']}")
    oos = raw.get("oos")
    if oos:
        if not isinstance(oos, dict) or not oos.get("start") or not oos.get("end"):
            raise BadArgs("spec.oos 若给须 {start, end}")
        spec["oos"] = {"start": _check_date(oos["start"], "oos.start"),
                       "end": _check_date(oos["end"], "oos.end")}
        if spec["oos"]["start"] > spec["oos"]["end"]:
            raise BadArgs(f"spec.oos 起止颠倒：{spec['oos']}")
    metric = str(raw.get("metric") or DEFAULT_METRIC)
    if metric not in METRICS:
        raise BadArgs(f"spec.metric 未知：{metric!r}；可用：{sorted(METRICS)}")
    spec["metric"] = metric
    _mc = raw.get("max_combos")
    try:
        # ⚠️ 不能用 or 兜底：0 是 falsy，会被静默换成缺省 60（本仓自测抓到过）
        spec["max_combos"] = _MAX_COMBOS_DEFAULT if _mc is None else int(_mc)
    except (TypeError, ValueError):
        raise BadArgs(f"spec.max_combos 须为整数，得到 {raw.get('max_combos')!r}") from None
    if spec["max_combos"] < 1:
        raise BadArgs("spec.max_combos 须 ≥1")
    if raw.get("base_params") is not None and not isinstance(raw["base_params"], dict):
        raise BadArgs("spec.base_params 须为对象")
    for k in ("fill_mode", "sell_fill"):
        if raw.get(k) is not None and not isinstance(raw[k], str):
            raise BadArgs(f"spec.{k} 须为字符串")
    for k in ("defer_max", "converge"):
        if raw.get(k) is not None:
            try:
                int(raw[k])
            except (TypeError, ValueError):
                raise BadArgs(f"spec.{k} 须为整数") from None
    if raw.get("capital") is not None:
        try:
            if float(raw["capital"]) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise BadArgs(f"spec.capital 须为正数，得到 {raw['capital']!r}") from None
    return spec


def spec_summary(spec: dict[str, Any]) -> dict[str, Any]:
    """给 --dry-run / 产物头用的计划摘要。"""
    combos = expand_grid(spec["grid"])
    return {
        "strategy": spec["strategy"],
        "strategy_name": os.path.splitext(os.path.basename(spec["strategy"]))[0],
        "period": spec["period"], "oos": spec.get("oos"),
        "metric": spec["metric"], "params": list(spec["grid"]),
        "grid_sizes": {k: len(v) for k, v in spec["grid"].items()},
        "combos": len(combos), "max_combos": spec["max_combos"],
        "overflow": max(0, len(combos) - spec["max_combos"]),
        "universe": spec.get("universe") or ([spec["pool"]] if spec.get("pool") else None),
        "note": spec.get("note"),
    }


# ══════════════════════════════════════════════════════════════════
# 网格展开
# ══════════════════════════════════════════════════════════════════

def expand_grid(grid: dict[str, list]) -> list[dict[str, Any]]:
    """笛卡尔积：**键按 spec 声明序、末键变化最快**（确定性，便于复现与断点续跑）。"""
    rows: list[dict[str, Any]] = [{}]
    for key, vals in grid.items():
        rows = [{**r, key: v} for r in rows for v in vals]
    return rows


# ══════════════════════════════════════════════════════════════════
# 分析：边际效应 / 平坦区 / 稳定性 / 推荐
# ══════════════════════════════════════════════════════════════════

def _num(v: Any) -> float | None:
    """数值判定：bool 不算数值（True/False 是**类别**，不是 1/0），None/NaN/inf 不算。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    return None


def _score(row: dict[str, Any], metric: str) -> float | None:
    """参与选优的分数：越小越好的指标取负号（报告里仍按原值展示）。"""
    v = _num((row.get("metrics") or {}).get(metric))
    if v is None:
        return None
    return -v if metric in LOWER_IS_BETTER else v


def flat_region(means: list[float], best_idx: int, rel: float = 0.05) -> tuple[int, int]:
    """平坦区（索引区间）—— **修复 CHESHI 的符号 bug**：以最优点为基准、向零方向放宽 rel。

    正 best：threshold = best×(1−rel)；负 best：threshold = best×(1+rel) = best − |best|×rel。
    （原版恒用 best×0.95：best<0 时 threshold 更靠零 ⇒ 邻居永不达标 ⇒ 平坦区恒为单点。）
    """
    best = means[best_idx]
    thr = best - abs(best) * rel
    lo = hi = best_idx
    while lo > 0 and means[lo - 1] >= thr:
        lo -= 1
    while hi < len(means) - 1 and means[hi + 1] >= thr:
        hi += 1
    return lo, hi


def _nearest(values: list[Any], target: float) -> Any:
    """已测值中距 target 最近者；并列取较小值（确定性，且推荐值必定是**跑过的那一组**）。"""
    return min(values, key=lambda v: (abs(float(v) - float(target)), float(v)))


def analyze(rows: list[dict[str, Any]], params: list[str], metric: str,
            rel: float = 0.05) -> dict[str, Any]:
    """逐参数：边际效应曲线 → 最优点 → 平坦区 → 推荐值 → 稳定性。

    · 数值参数：平坦区中点 → **折算回最近已测值**（原版给的是端点算术平均，可能从未跑过）；
    · 类别/布尔参数：不做平坦区，直接取最优组（原版在此处崩 / 并列时推荐更差的一组）；
    · 稳定性 = 1 − 总体变异系数（ddof=0，clip[0,1]；样本 <3 或均值 0 ⇒ 0.5）。
    """
    out: dict[str, Any] = {"metric": metric, "rel": rel, "params": {}}
    usable = [r for r in rows if r.get("ok") and _score(r, metric) is not None]
    out["n_total"] = len(rows)
    out["n_ok"] = sum(1 for r in rows if r.get("ok"))
    out["n_usable"] = len(usable)
    out["skipped_rows"] = out["n_ok"] - len(usable)

    order: list[tuple[str, float]] = []
    for p in params:
        groups: dict[Any, list[float]] = {}
        for r in usable:
            groups.setdefault(r["params"].get(p), []).append(_score(r, metric))
        if not groups:
            out["params"][p] = {"kind": "unknown", "n_values": 0, "recommended": None,
                                "stability": None, "marginal": [],
                                "note": "该参数在可用行里没有取值"}
            order.append((p, -1.0))
            continue
        values = list(groups.keys())
        means = [sum(v) / len(v) for v in groups.values()]
        counts = [len(v) for v in groups.values()]
        numeric = all(_num(v) is not None for v in values)
        info: dict[str, Any] = {"kind": "numeric" if numeric else "categorical", "counts": counts}
        if numeric:
            idx_sorted = sorted(range(len(values)), key=lambda i: float(values[i]))
            vs = [float(values[i]) for i in idx_sorted]
            ms = [means[i] for i in idx_sorted]
            cs = [counts[i] for i in idx_sorted]
            best_idx = max(range(len(ms)), key=lambda i: (ms[i], -vs[i]))   # 并列取较小参数值
            lo, hi = flat_region(ms, best_idx, rel)
            mid = (vs[lo] + vs[hi]) / 2.0
            rec = _nearest(vs, mid)
            mean_all = sum(ms) / len(ms)
            stability = 0.5
            if len(ms) >= 3 and abs(mean_all) > 1e-12:
                var = sum((m - mean_all) ** 2 for m in ms) / len(ms)      # 总体 std（ddof=0）
                cv = (var ** 0.5) / abs(mean_all)
                stability = round(max(0.0, min(1.0, 1.0 - cv)), 3)
            info.update({
                "values": vs, "means": [round(m, 6) for m in ms], "counts": cs,
                "marginal": [[vs[i], round(ms[i], 6)] for i in range(len(ms))],
                "best": vs[best_idx], "best_metric": round(ms[best_idx], 6),
                "flat_region": [vs[lo], vs[hi]], "flat_n_values": hi - lo + 1,
                "recommended": rec, "stability": stability,
                "stability_note": "稳定性 = 1 − 变异系数（总体 std ddof=0，clip[0,1]）；"
                                  "<3 个取值或均值≈0 ⇒ 0.5（沿用 CHESHI 口径，已实测相符）",
            })
            order.append((p, stability))
        else:
            best_idx = max(range(len(means)), key=lambda i: (means[i], -i))   # 并列取 spec 声明序靠前者
            info.update({
                "values": values, "means": [round(m, 6) for m in means],
                "marginal": [[values[i], round(means[i], 6)] for i in range(len(values))],
                "best": values[best_idx], "best_metric": round(means[best_idx], 6),
                "flat_region": None, "recommended": values[best_idx], "stability": None,
                "kind_note": "类别/布尔参数：不做平坦区与最近值折算，直接取最优组"
                             "（原版在字符串参数上崩、布尔并列时推荐更差的一组）",
            })
            order.append((p, -1.0))
        out["params"][p] = info

    out["order"] = [p for p, _ in sorted(order, key=lambda x: (-x[1], x[0]))]
    out["recommended"] = {p: out["params"][p].get("recommended") for p in params
                          if out["params"].get(p, {}).get("recommended") is not None}
    out["peak"] = {p: out["params"][p].get("best") for p in params
                   if out["params"].get(p, {}).get("best") is not None}
    out["same_as_peak"] = out["recommended"] == out["peak"]
    return out


# ══════════════════════════════════════════════════════════════════
# 跑网格
# ══════════════════════════════════════════════════════════════════

def _base_pl(spec: dict[str, Any]) -> dict[str, Any]:
    """一组回测的 pl 基线（五件套显式注入，与 backtest CLI 同源；report_root=None 不落产物区）。"""
    pl: dict[str, Any] = {
        "strategy": spec["strategy"],
        "bars": spec.get("bars") or "lake",
        "fill_mode": spec.get("fill_mode") or "next_open",
        "defer_max": int(spec.get("defer_max", 3)),
        "capital": float(spec.get("capital", 100000.0)),
        "converge": int(spec.get("converge", 4)),
        "mode": "full",
        "sizing_ref_rounds": 2,
        "report_root": None,
        "cli_defaulted": [],
    }
    # 加密域不吃 sell_fill（引擎 fail-closed，见 cli.py 同名处理）
    if not str(pl["bars"]).strip().lower().startswith("crypto"):
        pl["sell_fill"] = spec.get("sell_fill") or "close"
    uni = spec.get("universe") or ([spec["pool"]] if spec.get("pool") else None)
    if uni:
        pl["universe"] = list(uni) if isinstance(uni, (list, tuple)) else [str(uni)]
    if spec.get("bars_intraday"):
        pl["bars_intraday"] = spec["bars_intraday"]
    return pl


_BIG_PREFIXES = ("bars", "ind", "entries")   # 可重建的大中间件（前缀匹配 basename）


def _clean_inputs(out_dir: str) -> list[str]:
    """删掉单组**可重建的大中间件**（bars/ind/entries 的 parquet，实测 125MB/组），
    **保留 decisions 与 manage 状态**（重放对拍的必需品，backtest-cli 铁律 5）。

    🔴 必须**递归**：bars/ind 快照落在 out_dir/inputs/ 子目录里（2026-10-12 实测：
    只扫顶层 ⇒ 47MB bars + 78MB ind 全留下，一次 60 组扫描就是 7.5GB 垃圾）。
    .json（如 bars.day.source.json，0.5KB 溯源信息）保留 —— 小而有用。
    """
    removed: list[str] = []
    if not os.path.isdir(out_dir):
        return removed
    for root, _dirs, files in os.walk(out_dir):
        for name in files:
            low = name.lower()
            if low.startswith(_BIG_PREFIXES) and low.endswith(".parquet"):
                p = os.path.join(root, name)
                try:
                    os.remove(p)
                    removed.append(os.path.relpath(p, out_dir))
                except OSError:
                    pass
    return removed


def metrics_from_result(res: dict[str, Any], start: str = "", end: str = "") -> dict[str, Any]:
    """从一次回测的返回值提指标（**单一来源**：sweep / stress 共用，禁止各写一套算式）。

    含引擎口径（perf）与窗口口径（reports._window_perf）+ calmar/sortino（verify.sortino_of_returns）。
    窗口口径是短窗口唯一诚实的口径（引擎 perf.sharpe 按整段 bars 算、被区间前平坦段稀释）。

    🔴 start/end **必须传**（2026-10-12 实测踩到）：引擎权益含 bars 预热段（策略 bars_start
    比下单窗口早，实测 1172 vs 窗口 1149 天），不裁剪就得到**稀释过的**「窗口」夏普
    （同一 run：裁剪 0.67563 vs 不裁剪 0.66896）—— 那正是本函数要避免的坑。
    裁剪规则与产物层共用 reports.window_equity（单一来源）。
    """
    from .reports import _window_perf, window_equity
    from .verify import sortino_of_returns

    perf = res.get("perf") or {}
    stats = res.get("stats") or {}
    eq = window_equity(res.get("equity") or [], start, end)
    nd = float(perf.get("annual_days") or 244.0)
    # ⚠️ 即使裁剪后为空也要调用（返回 days=0 + 各项 None 的**稳定形状**）：
    # 返回 {} 会让调用侧看到 None 而分不清"没算"与"窗口内无数据"（2026-10-12 自测抓到）。
    wp = _window_perf(eq, nd, perf.get("obs"))
    vals = [v for _, v in eq]
    rets = [vals[i] / vals[i - 1] - 1.0 for i in range(1, len(vals)) if vals[i - 1] > 0]
    w_ann = _num(wp.get("annualized_geom"))
    w_mdd = _num(wp.get("max_drawdown"))
    return {
        "window_sharpe": wp.get("sharpe"),
        "window_annualized": wp.get("annualized_geom"),
        "window_total_return": wp.get("total_return"),
        "window_max_drawdown": wp.get("max_drawdown"),
        "sharpe": perf.get("sharpe"),
        "annualized": perf.get("annualized"),
        "total_return": perf.get("total_return"),
        "max_drawdown": perf.get("max_drawdown"),
        "calmar": round(w_ann / w_mdd, 6) if (w_ann is not None and w_mdd) else None,
        "sortino": sortino_of_returns(rets, nd),
        "fees_total": stats.get("total_fees"),
        "trades": stats.get("trades"),
        "rejects": stats.get("rejects"),
        "win_rate": stats.get("win_rate"),
        "days": wp.get("days"),
        "obs": perf.get("obs"),
    }


def _one(spec: dict[str, Any], params: dict[str, Any], tag: str, out_root: str,
         period: dict[str, str], keep_inputs: bool = False) -> dict[str, Any]:
    """跑一组：返回 metrics / seconds / out_dir / removed_inputs。"""
    from .pipeline import run_backtest_pipeline

    pl = _base_pl(spec)
    pl["params_override"] = {**(spec.get("base_params") or {}), **params}
    pl["start"], pl["end"] = period["start"], period["end"]
    out_dir = os.path.join(out_root, "runs", tag)
    pl["out_dir"] = out_dir
    t0 = time.time()
    res = run_backtest_pipeline(pl)
    seconds = round(time.time() - t0, 2)

    metrics = metrics_from_result(res, period.get("start", ""), period.get("end", ""))
    removed = [] if keep_inputs else _clean_inputs(out_dir)
    return {"metrics": metrics, "seconds": seconds, "out_dir": out_dir,
            "removed_inputs": removed, "effective_params": res.get("effective_params")}


def run_oos(spec: dict[str, Any], params: dict[str, Any], tag: str, out_root: str,
            keep_inputs: bool = False) -> dict[str, Any]:
    """样本外**只验证**：用同一组参数在 OOS 区间跑一次（绝不据 OOS 结果改参）。"""
    r = _one(spec, params, os.path.join("oos", tag), out_root, spec["oos"], keep_inputs)
    return {"params": params, "period": spec["oos"], **r}


def _batch_name(spec: dict[str, Any]) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{ts}_{spec['period']['start']}-{spec['period']['end']}"


def _tag(i: int, params: dict[str, Any]) -> str:
    parts = []
    for k, v in params.items():
        s = str(v).replace(os.sep, "_").replace("/", "_").replace(" ", "")
        parts.append(f"{k}={s}")
    return f"c{i:03d}_" + "_".join(parts)


def _fmt(v: Any, digits: int = 4) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, float):
        return f"{v:.{digits}f}".rstrip("0").rstrip(".")
    return str(v)


def _report_md(payload: dict[str, Any]) -> str:
    plan, an = payload["plan"], payload["analysis"]
    L = [f"# 参数寻优报告 · {plan['strategy_name']}", "",
         f"- 批次：{payload['batch']}",
         f"- 策略：{plan['strategy']}",
         "- 区间：" + plan["period"]["start"] + " ~ " + plan["period"]["end"]
         + ("（**样本外** " + plan["oos"]["start"] + " ~ " + plan["oos"]["end"] + "）"
            if plan.get("oos") else ""),
         f"- 排序指标：{an['metric']} —— " + METRICS[an["metric"]],
         f"- 组合：{plan['combos']}（成功 {an['n_ok']} / 可用 {an['n_usable']}）　网格："
         + "，".join(f"{k}×{v}" for k, v in plan["grid_sizes"].items()),
         f"- 生成：{payload['generated_at']}", "",
         "## 逐参数推荐", "",
         "| 参数 | 类型 | 最佳值 | 平坦区 | 推荐值 | 稳定性 | 边际（值:指标） |",
         "|:--|:--|:--|:--|:--|:--|:--|"]
    for p in list(an["params"]):
        i = an["params"][p]
        marg = "，".join(_fmt(v) + ":" + _fmt(m, 3) for v, m in (i.get("marginal") or []))
        fr = "—" if not i.get("flat_region") else _fmt(i["flat_region"][0]) + " ~ " + _fmt(i["flat_region"][1])
        L.append(f"| {p} | {i.get('kind')} | {_fmt(i.get('best'))} | {fr} | "
                 f"**{_fmt(i.get('recommended'))}** | {_fmt(i.get('stability'), 3)} | {marg} |")
    L += ["", "## 样本外验证（只验证、不改参）", ""]
    oos = payload.get("oos")
    if not oos:
        L.append("（未配置 spec.oos 或本次跳过 ⇒ **无样本外证据**，不得据此宣称稳健）")
    else:
        cols = ("window_sharpe", "window_total_return", "window_max_drawdown", "trades")
        L += ["| 组 | 参数 | " + " | ".join("OOS " + c for c in cols) + " |",
              "|:--|:--|" + "---|" * len(cols)]
        for label, key in (("推荐组", "recommended"), ("train 峰顶组", "peak")):
            blk = oos.get(key)
            if not blk:
                continue
            m = blk["metrics"]
            L.append(f"| {label} | {json.dumps(blk['params'], ensure_ascii=False)} | "
                     + " | ".join(_fmt(m.get(c), 4) for c in cols) + " |")
        if oos.get("verdict"):
            L += ["", "**判读**：" + str(oos["verdict"])]
    L += ["", "## 口径与纪律", "",
          "- 五件套：fill_mode=" + str(payload["five"]["fill_mode"])
          + " / sell_fill=" + str(payload["five"].get("sell_fill"))
          + " / defer_max=" + str(payload["five"]["defer_max"])
          + " / capital=" + str(payload["five"]["capital"])
          + " / converge=" + str(payload["five"]["converge"]),
          "- 排序指标缺省 **window_sharpe**（窗口口径）—— 引擎 perf.sharpe 按整段 bars 算，短窗口被稀释；",
          "- 平坦区 = 向零方向放宽 5%（**修掉 CHESHI 在负指标上恒为单点的符号 bug**），"
          "推荐值折算回**已测值中距中点最近者**（保证推荐的这组真跑过）；",
          "- **train 调参 / OOS 只验证**：推荐完全来自 train，OOS 只做对照，绝不据 OOS 改参；",
          "- 单组大中间件（bars/ind 快照）跑完即删，decisions 与 manage 状态保留 ⇒ 任何一组可重放对拍；",
          "- ⚠️ 参数稳健 ≠ 策略有效：本报告只回答「这组参数是不是落在平坦区」，"
          "上线判据仍走 strategy gates 六道闸。"]
    return "\n".join(L) + "\n"


def _write_artifacts(out_root: str, payload: dict[str, Any]) -> dict[str, str]:
    os.makedirs(out_root, exist_ok=True)
    written: dict[str, str] = {}
    sweep_p = os.path.join(out_root, "sweep.json")
    Path(sweep_p).write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
                             encoding="utf-8")
    written["sweep"] = sweep_p
    rec_p = os.path.join(out_root, "recommended.json")
    Path(rec_p).write_text(json.dumps({
        "schema": 1, "generated_at": payload["generated_at"],
        "strategy": payload["plan"]["strategy"], "batch": payload["batch"],
        "metric": payload["analysis"]["metric"],
        "recommended": payload["analysis"]["recommended"],
        "peak": payload["analysis"]["peak"],
        "same_as_peak": payload["analysis"]["same_as_peak"],
        "stability": {p: payload["analysis"]["params"][p].get("stability")
                      for p in payload["analysis"]["params"]},
        "oos": payload.get("oos"),
    }, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
    written["recommended"] = rec_p
    written["report"] = os.path.join(out_root, "report.md")
    Path(written["report"]).write_text(_report_md(payload), encoding="utf-8")
    return written


def sweep(spec_path: str, *, limit: int | None = None, dry_run: bool = False,
          with_oos: bool = True, keep_inputs: bool = False,
          out_root: str | None = None, progress=None) -> dict[str, Any]:
    """编排：读 spec → 展开网格 → 逐组回测 → 分析 →（可选）OOS 对照 → 落产物。

    「limit」只跑前 N 组（冒烟用）—— 推荐/峰顶只在跑过的组里产生，产物里会标 limited=true。
    """
    spec = load_spec(spec_path)
    plan = spec_summary(spec)
    combos = expand_grid(spec["grid"])
    if dry_run:
        return {"dry_run": True, "plan": plan}
    if len(combos) > spec["max_combos"] and not limit:
        raise BadArgs(f"组合数 {len(combos)} 超 spec.max_combos={spec['max_combos']}"
                      f"（一次扫描会跑很久且烧磁盘）；缩小网格或显式调大 max_combos")
    limited = False
    if limit and len(combos) > int(limit):
        combos = combos[:int(limit)]
        limited = True

    from .reports import DEFAULT_ROOT
    name = plan["strategy_name"]
    batch = _batch_name(spec)
    out_root = out_root or os.path.join(DEFAULT_ROOT, name, "_sweep", batch)
    rows: list[dict[str, Any]] = []
    t_all = time.time()
    for i, combo in enumerate(combos):
        tag = _tag(i, combo)
        try:
            r = _one(spec, combo, tag, out_root, spec["period"], keep_inputs)
            row = {"i": i, "params": combo, "ok": True, "error": None, **r}
        except (BadArgs, StrategyError) as e:
            row = {"i": i, "params": combo, "ok": False, "error": f"{type(e).__name__}: {e}",
                   "metrics": {}, "seconds": 0.0, "out_dir": None}
        except Exception as e:  # noqa: BLE001 —— 单组失败不打断整批，但要在产物里看得见
            row = {"i": i, "params": combo, "ok": False,
                   "error": f"{type(e).__name__}: {e}", "metrics": {}, "seconds": 0.0, "out_dir": None}
        rows.append(row)
        if progress:
            progress(i + 1, len(combos), row)

    n_ok = sum(1 for r in rows if r["ok"])
    if n_ok == 0:
        raise Rejected(f"全部 {len(rows)} 组都失败；第一组错误：{rows[0]['error']}")

    analysis = analyze(rows, list(spec["grid"]), spec["metric"])
    oos = None
    if with_oos and spec.get("oos") and analysis["recommended"]:
        oos = {"period": spec["oos"]}
        oos["recommended"] = run_oos(spec, analysis["recommended"], "recommended", out_root, keep_inputs)
        if analysis["peak"] and analysis["peak"] != analysis["recommended"]:
            oos["peak"] = run_oos(spec, analysis["peak"], "peak", out_root, keep_inputs)
            d_rec = _num(oos["recommended"]["metrics"].get(spec["metric"]))
            d_peak = _num(oos["peak"]["metrics"].get(spec["metric"]))
            if d_rec is not None and d_peak is not None:
                better = "推荐组 ≥ 峰顶组" if d_rec >= d_peak else "峰顶组更好"
                oos["verdict"] = (f"OOS {spec['metric']}：推荐 {_fmt(d_rec, 4)} vs 峰顶 {_fmt(d_peak, 4)}"
                                  f" ⇒ {better}；"
                                  + ("两者接近 ⇒ 平坦区推荐得到 OOS 支持"
                                     if abs(d_rec - d_peak) <= max(1e-9, abs(d_peak) * 0.2)
                                     else "差距明显 ⇒ 峰顶可能是过拟合（也看样本量）"))
        else:
            oos["verdict"] = "推荐组 == 峰顶组（train 上没有分叉），OOS 只作单点对照"

    payload = {
        "schema": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "batch": batch,
        "limited": limited,
        "spec": spec,
        "plan": plan,
        "five": {"fill_mode": spec.get("fill_mode") or "next_open",
                 "sell_fill": (spec.get("sell_fill") or "close")
                              if not str(spec.get("bars") or "lake").lower().startswith("crypto") else None,
                 "defer_max": int(spec.get("defer_max", 3)),
                 "capital": float(spec.get("capital", 100000.0)),
                 "converge": int(spec.get("converge", 4))},
        "rows": rows,
        "analysis": analysis,
        "oos": oos,
        "seconds": round(time.time() - t_all, 2),
        "out_root": out_root,
    }
    payload["artifacts"] = _write_artifacts(out_root, payload)
    return payload


def _self_test() -> int:
    """模块自测（合成网格，确定性）：网格展开 / **平坦区符号**（含全负回归）/ 类别与布尔 /
    推荐值必为已测值 / 稳定性口径。跑法：python -m strategy sweep --self-test"""
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("sweep 自测：")
    g = {"a": [1, 2], "b": ["x", "y"]}
    combos = expand_grid(g)
    chk("笛卡尔积数量与顺序（末键最快）",
        len(combos) == 4 and combos[0] == {"a": 1, "b": "x"}
        and combos[1] == {"a": 1, "b": "y"} and combos[3] == {"a": 2, "b": "y"}, combos)

    ms = [0.80, 1.00, 1.05, 0.95, 0.70]
    lo, hi = flat_region(ms, 2, 0.05)          # thr = 0.9975 ⇒ 左侧 1.00 达标、0.95 不达标
    chk("正指标：平坦区 = 最优点两侧达标者", (lo, hi) == (1, 2), (lo, hi))
    # 负指标 A/B 对照（同一组数据，只换公式）：
    #   best = −0.95（idx 2）；本模块 thr = best − |best|×0.05 = −0.9975 ⇒ 左邻 −0.96 达标（多点）；
    #   CHESHI 原式 thr = best×0.95 = −0.9025 ⇒ 邻居必须 ≥ −0.9025，全不达标（单点）。
    ms_neg = [-1.20, -0.96, -0.95, -1.05, -1.30]
    lo2, hi2 = flat_region(ms_neg, 2, 0.05)
    chk("负指标：平坦区不再塌成单点（**修掉 CHESHI 的符号 bug**）", (lo2, hi2) == (1, 2), (lo2, hi2))
    _cheshi_thr = ms_neg[2] * 0.95
    chk("对照复现：CHESHI 原式（best×0.95）在负指标上无邻居达标 ⇒ 恒为单点",
        all(not (ms_neg[i] >= _cheshi_thr) for i in (1, 3)), _cheshi_thr)

    def row(p: dict, m: float) -> dict:
        return {"ok": True, "params": p, "metrics": {"window_sharpe": m}}

    rows = [row({"p": 1.0}, 1.0), row({"p": 2.0}, 2.0), row({"p": 3.0}, 3.0)]
    an = analyze(rows, ["p"], "window_sharpe")
    p_info = an["params"]["p"]
    chk("稳定性 = 1 − CV（总体 ddof=0）⇒ [1,2,3] = 0.592", abs(p_info["stability"] - 0.592) < 1e-9,
        p_info["stability"])
    chk("推荐值必定是**已测值**", p_info["recommended"] in (1.0, 2.0, 3.0), p_info["recommended"])

    rows_cat = [row({"mode": "a"}, 0.2), row({"mode": "b"}, 0.9), row({"mode": "c"}, 0.5)]
    an_cat = analyze(rows_cat, ["mode"], "window_sharpe")
    chk("类别参数：不崩、取最优组、无平坦区",
        an_cat["params"]["mode"]["recommended"] == "b"
        and an_cat["params"]["mode"]["flat_region"] is None, an_cat["params"]["mode"])

    rows_bool = [row({"flag": True}, 0.7), row({"flag": False}, 0.3)]
    an_bool = analyze(rows_bool, ["flag"], "window_sharpe")
    chk("布尔参数：推荐真正更好的那一组（原版并列时会推荐 False）",
        an_bool["params"]["flag"]["recommended"] is True, an_bool["params"]["flag"])

    rows_neg = [row({"p": 1.0}, -1.2), row({"p": 2.0}, -0.8),
                row({"p": 3.0}, -0.5), row({"p": 4.0}, -0.52)]
    an_neg = analyze(rows_neg, ["p"], "window_sharpe")
    chk("全负网格：平坦区含多点、推荐 ≠ 必然退回峰顶",
        len(an_neg["params"]["p"]["flat_region"]) == 2
        and an_neg["params"]["p"]["flat_region"][0] < an_neg["params"]["p"]["flat_region"][1],
        an_neg["params"]["p"])
    chk("越小越好的指标取负号参与选优（max_drawdown）",
        _score({"metrics": {"max_drawdown": 0.2}}, "max_drawdown") == -0.2)
    chk("bool 不被当成数值（类别语义）", _num(True) is None and _num(False) is None)

    print("sweep 自测：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


