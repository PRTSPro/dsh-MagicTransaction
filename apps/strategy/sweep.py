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


def _trace(strategy_path: str, strategy_name: str) -> dict[str, Any]:
    """溯源身份（**与 backtest 的 run.json 同源**：`pipeline._trace_identity`）。

    DEF-20261023-08 ②：sweep / stress 自己写产物、不走 `_emit_report` 的溯源回填
    ⇒ 那三个字段（`strategy_file` / `strategy_name` / `strategy_name_mismatch`）
    在这一类 run 上**根本不存在**，事后无法从产物反查源策略文件。
    延迟 import：`pipeline` 会回来 import `sweep`（模块级 import 会成环）。
    """
    from .pipeline import _trace_identity
    return _trace_identity(strategy_path, strategy_name)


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

#: `metrics_from_result` **实际产出**的字段（单一来源：`primary` 的取值域与报告口径都读它）。
#: 判据 = `_self_test` 的「primary 必须落在已有字段上」+「字段集与 METRIC_FIELDS 逐值相同」
#: —— 后者能抓"加了指标忘了登记"（登记表漂移会让 primary 指到不存在的字段 ⇒ 报告里一列 —）。
METRIC_FIELDS: tuple[str, ...] = (
    "window_sharpe", "window_annualized", "window_total_return", "window_max_drawdown",
    "sharpe", "annualized", "total_return", "max_drawdown",
    "calmar", "sortino", "fees_total", "trades", "rejects", "win_rate", "days", "obs",
)

#: 引擎口径 → **窗口口径的对应字段**（DEF-20261022-10）。
#: 为什么需要：同一 run 的两套年化实测为 window_annualized **235.9%** vs annualized **140.1%**
#: （差 96pp），而产物里两套字段平铺、无优先级无说明 ⇒ 跨 run 比较时一侧引 window_*、
#: 另一侧引 perf.*，会得出假结论。现在产物给出 `primary`（建议引用口径）+ `metric_used`（选优口径）。
_PRIMARY_OF: dict[str, str] = {
    "sharpe": "window_sharpe",
    "annualized": "window_annualized",
    "total_return": "window_total_return",
    "max_drawdown": "window_max_drawdown",
}


def primary_metric(metric: str) -> str:
    """选优指标 → **建议引用口径**（缺省一律往窗口口径折算；返回值必 ∈ `METRIC_FIELDS`）。

    · `window_*` / `calmar` / `sortino` / `trades` 本身已是窗口口径或样本量 ⇒ 原样返回；
    · 引擎口径（`sharpe`/`annualized`/`total_return`/`max_drawdown`）⇒ 折算到同名 `window_*`；
    · 未知值 ⇒ 回落到 `window_sharpe`（缺省口径），但**调用方应先用 METRICS 校验**（load_spec 已做）。
    """
    m = str(metric or "")
    if m in METRIC_FIELDS:
        return _PRIMARY_OF.get(m, m)
    return DEFAULT_METRIC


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
    # ---- 生效数据源（DEF-20261022-06）：spec 不写则继承策略 CONFIG["bars"] ----
    # 放在最后：需要策略文件已解析、其余键已校验（继承失败不该掩盖更基础的 spec 错误）。
    spec["bars_eff"], spec["bars_source"] = _resolve_bars(spec)
    return spec


def spec_summary(spec: dict[str, Any]) -> dict[str, Any]:
    """给 --dry-run / 产物头用的计划摘要（**含生效 bars**，DEF-20261022-06）。"""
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
        # 生效 data source + 来源：dry-run 一眼看出"实际会用哪个 bars"（修前只给 universe ⇒
        # 8 分钟全网格有白跑风险：32 组全失败，而计划里看不出根因）。
        "bars": spec.get("bars_eff"), "bars_source": spec.get("bars_source"),
        "primary": primary_metric(spec["metric"]),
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
    # 口径留痕（DEF-20261022-10）：选优用的是哪套（metric_used）+ 建议引用哪套（primary）
    out["metric_used"] = metric
    out["primary"] = primary_metric(metric)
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

def _resolve_bars(spec: dict[str, Any]) -> tuple[str, str]:
    r"""生效数据源 + 来源（`spec` / `config` / `default`）—— 与 `backtest` CLI **同一口径**。

    修的是什么（缺陷单 DEF-20261022-06）：`_base_pl` 原先写死 `spec.get("bars") or "lake"`
    ⇒ 任何**非 A 股域**（crypto/fut）第一次用 sweep，只要 spec 不写 bars 就**全部组合 rc=1**，
    而报错是 "bars=\"lake\"/\"lake2\" 要求策略 CONFIG 声明 fin_sql"（**指向 fin_sql，真实根因是
    bars 没继承**）：生产模式为此浪费一轮工具调用，还一度怀疑策略文件本身有问题。

    继承顺序与 `cli.py::_eff_bars_for_domain` / `pipeline` 一致：spec 显式 > `CONFIG["bars"]`
    > 表缺省（`sources.DEFAULT_DOMAIN.spec_default`，A 股 = "lake"）。**不写字面量**。
    """
    b = str(spec.get("bars") or "").strip()
    if b:
        return b, "spec"
    try:
        from .loader import load
        cb = str(((load(spec["strategy"]).config or {}).get("bars")) or "").strip()
        if cb:
            return cb, "config"
    except Exception:      # noqa: BLE001 —— 载入失败不在这里吞成"用 lake"：管线会带着原异常报出来
        pass
    from .sources import DEFAULT_DOMAIN
    return str(DEFAULT_DOMAIN.spec_default), "default"


def _base_pl(spec: dict[str, Any]) -> dict[str, Any]:
    """一组回测的 pl 基线（五件套显式注入，与 backtest CLI 同源；report_root=None 不落产物区）。"""
    _bars = str(spec.get("bars_eff") or spec.get("bars") or "lake")
    pl: dict[str, Any] = {
        "strategy": spec["strategy"],
        "bars": _bars,
        "fill_mode": spec.get("fill_mode") or "next_open",
        "defer_max": int(spec.get("defer_max", 3)),
        "capital": float(spec.get("capital", 100000.0)),
        "converge": int(spec.get("converge", 4)),
        "mode": "full",
        "sizing_ref_rounds": 2,
        "report_root": None,
        "cli_defaulted": [],
    }
    # 加密/期货域不吃 sell_fill（引擎 fail-closed，见 cli.py 同名处理）—— 判**生效 bars**
    if not _bars.strip().lower().startswith(("crypto", "fut")):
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

def _write_group_metrics(out_dir: str, *, sample: dict, period: dict, res: dict,
                         metrics: dict, params: dict, strategy: str) -> str:
    r"""单组跑完后落一份 `metrics.json`（**2026-10-22，缺陷单 DEF-20261022-09**）。

    为什么单组也要有产物文件：段标注（in_sample / out_of_sample）此前只活在
    `recommended.json` 的文字里 ⇒ 单组读数**离开批次上下文就看不出它是训练段还是验证段**
    （生产模式正是把"训练段读数"当验证结果发布的）。现在每组一份自带 `sample` 的
    `metrics.json`，"这段数据是拿来调参的还是拿来验证的"跟着读数走。

    🔴 它**不是**九件套里那份 `metrics.json`：sweep 单组不进产物区（见模块头，避免 N 份 bars
    快照撑爆磁盘）⇒ 显式标 `artifact="sweep_group"`，别被当成完整 run 产物引用。
    """
    from .reports import build_sample_block
    blk = build_sample_block(sample, period.get("start"), period.get("end"))
    bs = res.get("bars_source") or {}
    fs = res.get("funding_src") or {}
    payload = {
        "schema": 1,
        "artifact": "sweep_group",
        "sample": blk,
        "strategy": os.path.basename(strategy),
        "params": params,
        "period": {"start": period.get("start"), "end": period.get("end")},
        # 输入指纹（与 run.json 同口径：sha256 + 行数）—— 跨组对比前先看这两个是不是同一份输入
        "inputs": {
            "bars_sha256": bs.get("sha256"), "bars_rows": bs.get("rows"),
            "funding_sha256": fs.get("sha256"), "funding_rows": fs.get("rows"),
        },
        "perf": res.get("perf"),
        "metrics": metrics,
        "effective_params": res.get("effective_params"),
        # 🔴 溯源（DEF-20261023-08 ②）：单组产物同样要能反查到源策略文件与所在目录
        # （整批目录 + 单组目录都记：前者是交付物落点，后者是这份 metrics 自己的落点）。
        **{k: v for k, v in _trace(str(strategy), os.path.splitext(os.path.basename(strategy))[0])
           .items() if k != "strategy_name"},
        "artifact_dir": os.path.abspath(str(out_dir)),
    }
    p = Path(out_dir) / "metrics.json"
    # 自己建目录：产物是**本模块**的东西，不该依赖管线是否已建 out_dir
    # （打桩测试里管线不建目录 ⇒ 首版这里的写失败被 except 吞成 group_metrics_error，
    #   单组产物静默缺失；判据 `test_sweep.py` 的「单组产物存在」能红）。
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
                 encoding="utf-8")
    return str(p)


def _one(spec: dict[str, Any], params: dict[str, Any], tag: str, out_root: str,
         period: dict[str, str], keep_inputs: bool = False,
         sample: dict[str, Any] | None = None) -> dict[str, Any]:
    """跑一组：返回 metrics / seconds / out_dir / removed_inputs。

    `sample` = 段标注（train ⇒ in_sample / OOS ⇒ out_of_sample，见 `_write_group_metrics`）。
    """
    from .pipeline import run_backtest_pipeline

    pl = _base_pl(spec)
    pl["params_override"] = {**(spec.get("base_params") or {}), **params}
    pl["start"], pl["end"] = period["start"], period["end"]
    if sample is not None:
        pl["sample"] = dict(sample)
    out_dir = os.path.join(out_root, "runs", tag)
    pl["out_dir"] = out_dir
    t0 = time.time()
    res = run_backtest_pipeline(pl)
    seconds = round(time.time() - t0, 2)

    metrics = metrics_from_result(res, period.get("start", ""), period.get("end", ""))
    # 段标注跟着单组读数走（DEF-20261022-09）：写失败**不阻断**整批（与产物层同纪律），
    # 但要把原因带回去，别让"没有 sample 段"变成无声事件。
    group_metrics_err = None
    if sample is not None:
        try:
            _write_group_metrics(out_dir, sample=sample, period=period, res=res,
                                 metrics=metrics, params=params, strategy=spec["strategy"])
        except Exception as e:                        # noqa: BLE001
            group_metrics_err = f"{type(e).__name__}: {e}"
    removed = [] if keep_inputs else _clean_inputs(out_dir)
    return {"metrics": metrics, "seconds": seconds, "out_dir": out_dir,
            "removed_inputs": removed, "effective_params": res.get("effective_params"),
            "group_metrics_error": group_metrics_err}


def run_oos(spec: dict[str, Any], params: dict[str, Any], tag: str, out_root: str,
            keep_inputs: bool = False) -> dict[str, Any]:
    """样本外**只验证**：用同一组参数在 OOS 区间跑一次（绝不据 OOS 结果改参）。"""
    r = _one(spec, params, os.path.join("oos", tag), out_root, spec["oos"], keep_inputs,
             sample={"role": "out_of_sample", "source": "sweep_oos"})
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
         # 生效数据源（DEF-20261022-06）：不说清 bars 就复现不了这批读数
         f"- 数据源：`{payload.get('bars') or plan.get('bars')}`"
         f"（来源 {payload.get('bars_source') or plan.get('bars_source')}"
         "　spec=显式 / config=继承策略 CONFIG['bars'] / default=表缺省）",
         "- 区间：" + plan["period"]["start"] + " ~ " + plan["period"]["end"]
         + ("（**样本外** " + plan["oos"]["start"] + " ~ " + plan["oos"]["end"] + "）"
            if plan.get("oos") else ""),
         f"- 排序指标：{an['metric']} —— " + METRICS[an["metric"]],
         f"- 组合：{plan['combos']}（成功 {an['n_ok']} / 可用 {an['n_usable']}）　网格："
         + "，".join(f"{k}×{v}" for k, v in plan["grid_sizes"].items())
         # 2026-10-12 review L2-02：--limit 截断原先只写进 sweep.json ⇒ report.md 读起来
         # 像「6 组里 4 组失败」，recommended.json 更没有任何痕迹、会被当成完整网格结论。
         + (f"　⚠️ **本批为截断扫描**：只跑了前 {payload.get('scanned', plan['combos'])} 组"
            f"（全网格 {payload.get('combos_total', plan['combos'])} 组）⇒ 推荐/峰顶只在跑过的组里产生，"
            f"未扫到的参数值没有任何证据" if payload.get("limited") else ""),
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
        # 🔴 两套口径**并列但分块、各带定义**（DEF-20261022-10）：同一 run 实测
        # window_annualized 235.9% vs annualized 140.1%（差 96pp），此前两套字段平铺无说明
        # ⇒ 跨 run 比较时一侧引 window_*、另一侧引 perf.*，能得出假结论。
        _mu, _pr = oos.get("metric_used"), oos.get("primary")
        L += [f"本批**选优口径** = `{_mu}`（train 上比较用的那套）；**建议引用口径** = `{_pr}`。"
              "下面两套**不可混用**（同一 run 的两个年化实测差 96pp：235.9% vs 140.1%）。", "",
              f"### 口径 A · 窗口口径（`window_*`，**建议引用 {_pr}**）", "",
              "定义：把权益曲线**裁剪到本段区间**后现算（= `metrics.json` 的 `window_perf` 块；"
              "`window_sharpe` / `window_annualized`(几何) / `window_total_return` / "
              "`window_max_drawdown`）。**短窗口一律以本口径为准** —— 引擎口径会被区间前的"
              "空仓平坦段稀释（实测同一 run：裁剪 0.67563 vs 不裁剪 0.66896）。", ""]
        _cw = ("window_sharpe", "window_annualized", "window_total_return",
               "window_max_drawdown", "trades")
        L += ["| 组 | 参数 | " + " | ".join("OOS " + c for c in _cw) + " |",
              "|:--|:--|" + "---|" * len(_cw)]
        for label, key in (("推荐组", "recommended"), ("train 峰顶组", "peak")):
            blk = oos.get(key)
            if not blk:
                continue
            m = blk["metrics"]
            L.append(f"| {label} | {json.dumps(blk['params'], ensure_ascii=False)} | "
                     + " | ".join(_fmt(m.get(c), 4) for c in _cw) + " |")
        L += ["", "### 口径 B · 引擎口径（`perf.*`，**仅作对照**）", "",
              "定义：引擎在**整段 bars 文件**的净值序列上算的 `perf.sharpe` / `perf.annualized`"
              "（算术 mean×N）/ `perf.total_return` / `perf.max_drawdown`（`obs` = 整段天数，"
              "含区间之前的空仓平坦段）。区间越短稀释越重 ⇒ **不得与本段读数混用**，"
              "也不得与另一 run 的 `window_*` 并列比较。", ""]
        _cp = ("sharpe", "annualized", "total_return", "max_drawdown", "obs")
        L += ["| 组 | 参数 | " + " | ".join("OOS " + c for c in _cp) + " |",
              "|:--|:--|" + "---|" * len(_cp)]
        for label, key in (("推荐组", "recommended"), ("train 峰顶组", "peak")):
            blk = oos.get(key)
            if not blk:
                continue
            m = blk["metrics"]
            L.append(f"| {label} | {json.dumps(blk['params'], ensure_ascii=False)} | "
                     + " | ".join(_fmt(m.get(c), 4) for c in _cp) + " |")
        if oos.get("verdict"):
            L += ["", "**判读**：" + str(oos["verdict"])]
    e1 = payload.get("e1") or {}
    L += ["", "## E1 判据（基线协议 / 过拟合闸门 / 邻域稳健性）", ""]
    b = e1.get("baseline") or {}
    if b:
        L.append("- **基线点**（不改参数）：" + json.dumps(b.get("params") or {}, ensure_ascii=False)
                 + " → " + _fmt((b.get("metrics") or {}).get(an["metric"]), 4)
                 + ("" if b.get("ok") else f" ⚠ 基线跑失败：{b.get('error')}"))
    cmp_ = e1.get("compare")
    if cmp_:
        L.append(f"- **相对基线**：{cmp_['verdict']}"
                 + (f"（delta {_fmt(cmp_.get('delta'), 4)}，口径 {an['metric']}）"
                    if cmp_.get("delta") is not None else ""))
    of = e1.get("overfit")
    if of:
        L.append(f"- **过拟合闸门（E1.9）**：{of['verdict']}｜口径 {of.get('basis')}")
    nb = e1.get("neighborhood")
    if nb:
        L.append(f"- **邻域稳健性（E1.10）**：{nb['verdict']}")
    L += ["", "## 口径与纪律", "",
          "- 五件套：bars=" + str(payload["five"].get("bars"))
          + "（来源 " + str(payload["five"].get("bars_source")) + "）"
          + " / fill_mode=" + str(payload["five"]["fill_mode"])
          + " / sell_fill=" + str(payload["five"].get("sell_fill"))
          + " / defer_max=" + str(payload["five"]["defer_max"])
          + " / capital=" + str(payload["five"]["capital"])
          + " / converge=" + str(payload["five"]["converge"]),
          # 段标注（DEF-20261022-09）：单组读数的 `sample` 段跟着每组产物走
          "- **段标注**：train 组 = `sample.role=in_sample`（`source=sweep_train`）、"
          "OOS 组 = `out_of_sample`（`source=sweep_oos`）—— 见 `runs/<组>/metrics.json` 与 "
          "`runs/oos/<组>/metrics.json` 的 `sample` 段；引用读数**必须**带上它。",
          # 口径（DEF-20261022-10）
          "- **口径**：本批选优用 `" + str(payload["analysis"].get("metric_used"))
          + "`；**建议引用** `" + str(payload["analysis"].get("primary"))
          + "`（窗口口径）。引擎口径（`perf.*`）只作对照 —— 禁止裸写\"年化\"，"
          "必须写明 `window_*` 还是 `perf.*`。",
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
        # L2-02：把「是否截断 / 实扫多少组 / 全网格多少组」一并落进 recommended.json，
        # 免得下游拿一份冒烟批次的推荐当完整网格结论喂 --params
        "limited": bool(payload.get("limited")),
        "scanned": payload.get("scanned"),
        "combos_total": payload.get("combos_total"),
        "grid_scanned": payload.get("grid_scanned"),
        "strategy": payload["plan"]["strategy"], "batch": payload["batch"],
        # 🔴 溯源字段（DEF-20261023-08 ②）：sweep **不走** `_emit_report` 的溯源回填，所以
        # backtest 那三件（`strategy_file` / `strategy_name_mismatch` / `artifact_dir`）
        # 原先在这一类 run 上**断链**（"从 metrics 反查源文件"查不到）。
        # 这里显式带上同名字段，取值走**同一个函数** `pipeline._trace_identity`
        # （避免两套口径）：
        #   · `strategy_file` = 源策略文件**绝对路径**（不是 basename ⇒ 变体可区分）；
        #   · `artifact_dir`  = 本批产物目录（这份 recommended.json 自己就在里面）；
        #   · `strategy_name_mismatch` = CONFIG.name 与文件名 stem 是否漂移。
        **payload["trace"],
        # 生效数据源（DEF-20261022-06）：按这份 recommended.json 复现时必须知道该用哪个 bars，
        # 以及它是**显式给的**还是从策略 CONFIG 继承来的（`bars_source`）。
        "bars": payload.get("bars"), "bars_source": payload.get("bars_source"),
        "metric": payload["analysis"]["metric"],
        # 口径留痕（DEF-20261022-10）：metric_used = 选优口径；primary = **建议引用口径**
        # （必落在 sweep 产出的字段上 —— 判据见 `_self_test`）。禁止裸写"年化"。
        "metric_used": payload["analysis"]["metric"],
        "primary": payload["analysis"]["primary"],
        # `train` 显式成段：验收要求「train/oos **段**都能读到 metric_used 与 primary」——
        # 顶层两个键是 train 侧的（选优完全来自 train），这里再给一份同形子块，
        # 让"读 train 段"与"读 oos 段"是同一段写法（下游不必记住哪个是顶层特例）。
        "train": {"period": payload["plan"]["period"],
                  "metric_used": payload["analysis"]["metric"],
                  "primary": payload["analysis"]["primary"]},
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
    # 段标注（DEF-20261022-09）：网格行 = **训练段**（推荐/峰顶完全来自它）；
    # OOS 行在 `run_oos` 里标 out_of_sample。两者都落进单组 metrics.json。
    _train_sample = {"role": "in_sample", "source": "sweep_train"}
    for i, combo in enumerate(combos):
        tag = _tag(i, combo)
        try:
            r = _one(spec, combo, tag, out_root, spec["period"], keep_inputs, _train_sample)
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
        # 报错必须**点名 bars 与它的来源**（DEF-20261022-06）：修前只转述第一组的错，
        # 而真实根因（bars 没继承 ⇒ 拿 A 股 lake 跑加密策略）被 fin_sql 的文案盖住。
        raise Rejected(
            f"全部 {len(rows)} 组都失败（生效 bars={spec.get('bars_eff')!r}，来源="
            f"{spec.get('bars_source')}）；第一组错误：{rows[0]['error']}"
            + ("　⚠️ bars 来源 = 表缺省（spec 与策略 CONFIG 都没声明）—— 若是非 A 股域，"
               "请在 spec 写 \"bars\": \"crypto:1d\" 或在策略 CONFIG 里声明 bars"
               if spec.get("bars_source") == "default" else ""))

    analysis = analyze(rows, list(spec["grid"]), spec["metric"])

    # ── E1.1 寻优前基线协议：基线点**真跑**（不是拿某个网格点冒充"不改参数"）
    base_p = baseline_params(spec)
    try:
        base_row = {"ok": True, "params": base_p,
                    **_one(spec, base_p, "baseline", out_root, spec["period"], keep_inputs,
                           _train_sample)}
    except Exception as e:  # noqa: BLE001 —— 基线跑失败必须显式可见，不能默认它"没变化"
        base_row = {"ok": False, "params": base_p, "metrics": {},
                    "error": f"{type(e).__name__}: {e}"}
    e1: dict[str, Any] = {
        "baseline": {k: base_row[k] for k in ("ok", "params", "metrics", "error") if k in base_row},
        "compare": compare_baseline(analysis, rows, base_row, spec["metric"])}

    oos = None
    if with_oos and spec.get("oos") and analysis["recommended"]:
        oos = {"period": spec["oos"],
               # 口径留痕（DEF-20261022-10）：OOS 段**也必须**能读出"选优用哪套、建议引用哪套"
               "metric_used": spec["metric"], "primary": primary_metric(spec["metric"])}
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

    # ── E1.9 过拟合闸门 + E1.10 邻域稳健性（都算在**推荐组合**上，口径写进产物）
    if oos and oos.get("recommended"):
        rec = analysis.get("recommended") or {}
        rec_train = next((r for r in rows if r.get("ok") and r.get("params") == rec), None)
        if rec_train is None and rec:      # 逐参数推荐的**组合**常不在网格里 ⇒ 补跑一次 train
            try:
                rec_train = {"ok": True, "params": rec,
                             **_one(spec, rec, "recommended_train", out_root, spec["period"],
                                    keep_inputs, _train_sample)}
            except Exception as e:         # noqa: BLE001
                rec_train = {"ok": False, "params": rec, "metrics": {},
                             "error": f"{type(e).__name__}: {e}"}
        e1["recommended_train"] = {k: rec_train.get(k) for k in ("ok", "params", "metrics", "error")}
        e1["overfit"] = overfit_guard(_metric_of(rec_train, spec["metric"]),
                                      _metric_of(oos["recommended"], spec["metric"]), spec["metric"])
    e1["neighborhood"] = neighborhood_guard(rows, analysis, spec["metric"])

    payload = {
        "schema": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "batch": batch,
        "limited": limited,
        # L2-02：截断时必须能追溯「实扫了什么」—— 只写 limited=true 读不出被砍掉了哪些取值
        "scanned": len(rows),
        "combos_total": len(expand_grid(spec["grid"])),
        "grid_scanned": {k: sorted({r["params"].get(k) for r in rows}, key=lambda x: (x is None, x))
                         for k in spec["grid"]},
        "spec": spec,
        "plan": plan,
        # 生效数据源 + 来源（DEF-20261022-06）：`spec`=显式 / `config`=继承策略 CONFIG / `default`
        "bars": spec.get("bars_eff"), "bars_source": spec.get("bars_source"),
        "five": {"bars": spec.get("bars_eff"), "bars_source": spec.get("bars_source"),
                 "fill_mode": spec.get("fill_mode") or "next_open",
                 "sell_fill": (spec.get("sell_fill") or "close")
                              if not str(spec.get("bars_eff") or "").lower().startswith(("crypto", "fut"))
                              else None,
                 "defer_max": int(spec.get("defer_max", 3)),
                 "capital": float(spec.get("capital", 100000.0)),
                 "converge": int(spec.get("converge", 4))},
        "rows": rows,
        "analysis": analysis,
        "oos": oos,
        "e1": e1,
        "seconds": round(time.time() - t_all, 2),
        "out_root": out_root,
        # 🔴 溯源字段（DEF-20261023-08 ②）：与 `recommended.json` / backtest 的 run.json
        # **同名同源**（`pipeline._trace_identity`），外加 `artifact_dir`。
        # 为什么 sweep 也要有：sweep 自己调 `write_run_artifacts` 的老口径早废了（现在每组
        # `report_root=None`、整批一批目录），于是"从产物反查源策略文件"在这类 run 上断链。
        "trace": {**_trace(str(spec["strategy"]), plan["strategy_name"]),
                  "artifact_dir": os.path.abspath(out_root)},
    }
    payload["artifacts"] = _write_artifacts(out_root, payload)
    return payload


# ══════════════════════════════════════════════════════════════════
# E1 判据（2026-10-12）：把 CHESHI 散落的方法论教训变成**可执行判据**
# 来源与出处见 .agents\skills\strategy-dev\references\移植方法论判据.md
# ══════════════════════════════════════════════════════════════════

def baseline_params(spec: dict[str, Any]) -> dict[str, Any]:
    """基线参数 = spec["base_params"]（**spec 里已有的键**，不是新造的）；不给则 {} = 不改任何参数。

    ⚠️ 2026-10-12 实测：spec 有**严格键白名单**，我首版用 `baseline` 键直接被拒
    （bad_args: spec 含未知键 ['baseline']）—— 这正是"fail loudly"该有的样子；
    改用既有的 `base_params`，不扩键。

    E1.1「寻优前基线协议」：任何寻优结论都要能回答"相对**不改**提升了多少"，
    因此基线点**必须**被实际跑到（不是事后拿某个网格点冒充）。
    """
    b = spec.get("base_params")
    if b is None:
        return {}
    if not isinstance(b, dict):
        raise BadArgs(f"spec.base_params 必须是对象（参数名→值），得到 {type(b).__name__}")
    return dict(b)


def _higher_is_better(metric: str) -> bool:
    """指标方向：回撤类越小越好，其余（sharpe/收益/IR…）越大越好。"""
    m = (metric or "").lower()
    return not any(k in m for k in ("drawdown", "mdd", "回撤", "volatility", "波动"))


def _metric_of(row: dict[str, Any], metric: str) -> float | None:
    """取一行的指标值。**只有显式 ok=False 才算失败** —— 缺 ok 键不等于失败。

    🔴 2026-10-12 真跑抓到：`oos["recommended"]` 的键是
    `{params, period, metrics, seconds, out_dir, ...}`，**没有 ok** ⇒ 原写法（`if not row.get("ok")`）
    把有指标的行判成 None，过拟合闸门恒输出"缺 IS 或 OOS 指标 ⇒ 无法判定"，
    而**单测全绿**（夹具都带 ok）—— 只有端到端真跑才暴露。
    """
    if not row or row.get("ok") is False:
        return None
    return _num((row.get("metrics") or {}).get(metric))


def compare_baseline(analysis: dict[str, Any], rows: list[dict[str, Any]], base: dict[str, Any],
                     metric: str, *, min_gain: float = 0.10) -> dict[str, Any]:
    """E1.1/E1.10：**推荐/峰顶 vs 基线**（同一 spec、同一区间、同代码）。

    · 基线拿不到指标 ⇒ `level="unknown"`（**不许**静默当成 0 或跳过）；
    · 提升 < min_gain（缺省 10%，E1.10「复杂化收益提升 <10% 不值得」）⇒ 明确写"不值得改"。
    """
    hi = _higher_is_better(metric)
    peak = analysis.get("peak")
    peak_row = next((r for r in rows if r.get("ok") and r.get("params") == peak), None)
    if peak_row is None:
        usable = [r for r in rows if r.get("ok") and _metric_of(r, metric) is not None]
        peak_row = max(usable, key=lambda r: _metric_of(r, metric), default=None) if hi else \
            min(usable, key=lambda r: _metric_of(r, metric), default=None)
    m_peak = _metric_of(peak_row, metric) if peak_row else None
    m_base = _metric_of(base, metric)
    out: dict[str, Any] = {"metric": metric, "higher_is_better": hi, "min_gain": min_gain,
                           "baseline_params": base,
                           "baseline_metric": m_base,
                           "peak_params": (peak_row or {}).get("params"),
                           "peak_metric": m_peak}
    if m_base is None or m_peak is None:
        out.update({"level": "unknown", "delta": None, "gain_ratio": None,
                    "verdict": "基线或峰顶缺指标 ⇒ 无法判定（不许当成 0）"})
        return out
    delta = (m_peak - m_base) if hi else (m_base - m_peak)
    ratio = delta / abs(m_base) if abs(m_base) > 1e-12 else None
    out.update({"delta": round(delta, 6), "gain_ratio": (round(ratio, 4) if ratio is not None else None)})
    if delta <= 0:
        out.update({"level": "warn", "verdict": f"峰顶({_fmt(m_peak)}) 不优于基线({_fmt(m_base)}) "
                                                f"⇒ **维持现状**（改参数只会更差或持平）"})
    elif ratio is not None and ratio < min_gain:
        out.update({"level": "warn", "verdict": f"提升 {ratio:.1%} < {min_gain:.0%} "
                                                f"⇒ E1.10：不值得为这点提升复杂化"})
    else:
        out.update({"level": "ok", "verdict": f"相对基线提升 {delta:+.4f}"
                                              + (f"（{ratio:+.1%}）" if ratio is not None else "")})
    return out


def overfit_guard(train_metric: float | None, oos_metric: float | None, metric: str, *,
                  sharpe_gap: float = 0.5, rel_gap: float = 0.5) -> dict[str, Any]:
    """E1.9：`IS − OOS` 差 > 0.5（Sharpe 类）⇒ **严重过拟合**。

    非 Sharpe 类指标没有公认的绝对阈值 ⇒ 退回**相对**口径（退化 > 50% 记 warn），
    并在产物里标出口径（不许拿一个 Sharpe 阈值套所有指标）。
    """
    if train_metric is None or oos_metric is None:
        return {"level": "unknown", "gap": None, "verdict": "缺 IS 或 OOS 指标 ⇒ 无法判定"}
    hi = _higher_is_better(metric)
    gap = (train_metric - oos_metric) if hi else (oos_metric - train_metric)
    absolute = ("sharpe" in (metric or "").lower())
    # 🔴 2026-10-12 review L2-03：非 Sharpe 类的相对阈值原先只用 |IS| 定标 ⇒
    #    IS≈0（盈亏平衡/总收益类）时 thr→0，闸门对**任何**微小退化都报警（实测
    #    overfit_guard(0.002,-0.5)=warn，thr=0.001 形同虚设）⇒ 长期假告警会训练人忽略它。
    #    改为 max(|IS|,|OOS|,eps) 定标；两者都≈0 时退回绝对口径并显式标 basis。
    eps = 1e-9
    scale = max(abs(train_metric), abs(oos_metric))
    if absolute:
        thr, basis = sharpe_gap, "absolute(Sharpe 0.5)"
    elif scale < eps:
        thr, basis = sharpe_gap, "absolute(fallback: IS≈OOS≈0，相对阈值无意义)"
    else:
        thr, basis = scale * rel_gap, f"relative({rel_gap:.0%} of max(|IS|,|OOS|))"
    if gap > thr:
        lvl, why = ("fail" if absolute else "warn"), f"超过阈值 {_fmt(thr)}"
    else:
        lvl, why = "ok", f"未超阈值 {_fmt(thr)}"
    return {"level": lvl, "gap": round(gap, 6), "threshold": round(thr, 6),
            "basis": basis,
            "verdict": f"IS {_fmt(train_metric)} → OOS {_fmt(oos_metric)}，退化 {_fmt(gap)}：{why}"
                       + ("（E1.9：疑似严重过拟合）" if lvl != "ok" else "")}


def neighborhood_guard(rows: list[dict[str, Any]], analysis: dict[str, Any], metric: str, *,
                       rel: float = 0.5, floor: float = 0.7) -> dict[str, Any]:
    """E1.10：**参数 ±rel 邻域**内最差表现（Sharpe 类低于 floor 即 warn）。

    口径：对每个**数值**参数 p，取"其余参数 = 推荐值、p ∈ 推荐值×(1±rel)"的已测行；
    该子集为空时退回"只按 p 在 ±rel 内、其余不限"（并在产物里标 `fallback`）——
    宁可放宽口径也要给出可判读的数字，但**不许**假装它是严格邻域。
    """
    rec = analysis.get("recommended") or {}
    peak = analysis.get("peak") or {}
    hi = _higher_is_better(metric)
    rows_ok = [r for r in rows if r.get("ok") and _metric_of(r, metric) is not None]
    detail, used_fallback, uncovered = {}, False, []
    # ① 先为每个数值维定窗（含 0 值绝对窗）——「单维」与「盒式」两种口径共用
    windows: dict[str, tuple[float, float]] = {}
    for p, v in rec.items():
        vv = _num(v)
        vals_p = sorted({_num(r["params"].get(p)) for r in rows_ok
                         if _num(r["params"].get(p)) is not None})
        if vv is None:
            detail[p] = {"recommended": v, "skipped": "非数值参数"}
            continue
        if len(vals_p) < 2:
            detail[p] = {"recommended": v, "skipped": "该维在网格上只有 1 个取值 ⇒ 无邻域可比"}
            uncovered.append(p)
            continue
        if abs(vv) >= 1e-12:
            lo, hi_v = vv * (1 - rel), vv * (1 + rel)
            win = f"±{rel:.0%}"
        else:
            span = rel * max(abs(x) for x in vals_p)      # 0 值：按网格量级取绝对窗
            lo, hi_v = -span, span
            win = f"±{span:g}（0 值绝对窗）"
        windows[p] = (lo, hi_v)
        detail[p] = {"recommended": v, "window": win}
    def _inside(p: str, r: dict) -> bool:
        x = _num(r["params"].get(p))
        return x is not None and windows[p][0] <= x <= windows[p][1]
    # ② 单维口径：其余维钉在峰顶值（峰顶本身就是一组已测组合）
    worst_single = None
    for p in list(windows):
        strict = [r for r in rows_ok
                  if all(k == p or r["params"].get(k) == peak.get(k, rec.get(k)) for k in rec)
                  and _inside(p, r)]
        use = strict
        if not use:
            use = [r for r in rows_ok if _inside(p, r)]
            used_fallback = used_fallback or bool(use)
        if not use:
            detail[p].update({"n_rows": 0, "skipped": "窗口内无已测行"})
            if p not in uncovered:
                uncovered.append(p)
            continue
        vals = [_metric_of(r, metric) for r in use]
        worst = min(vals) if hi else max(vals)
        detail[p].update({"n_rows": len(use), "worst": round(worst, 6),
                          "strict": bool(strict), "pinned_others": "peak" if strict else "none"})
        if len(use) < 2 and p not in uncovered:
            uncovered.append(p)
        worst_single = worst if worst_single is None else (min(worst_single, worst) if hi else max(worst_single, worst))
    # ③ 盒式口径（E1.10 的本义）：所有数值维**同时**落在各自窗口内 ⇒ 覆盖角落单元。
    #    单维口径看不到 (a3,b2)=0.10 这类「两维同时偏离」的劣化（2026-10-12 review L2-01）。
    box = [r for r in rows_ok
           if all(_inside(p, r) for p in windows)
           and all(r["params"].get(k) == peak.get(k, rec.get(k))
                   for k in rec if k not in windows)]
    box_worst = None
    if windows and box:
        bvals = [_metric_of(r, metric) for r in box]
        box_worst = min(bvals) if hi else max(bvals)
    if worst_single is None and box_worst is None:
        return {"level": "unknown", "verdict": "无可用邻域行（网格太稀疏或全为类别参数）",
                "detail": detail, "uncovered": uncovered}
    # 判读用盒式最差（覆盖角落）；单维最差留作明细对照
    worst_all = box_worst if box_worst is not None else worst_single
    is_sharpe = "sharpe" in (metric or "").lower()
    lvl = "ok"
    if is_sharpe and worst_all < floor:
        lvl = "warn"
    if uncovered and lvl == "ok":
        lvl = "unknown"                     # 有维未覆盖 ⇒ 不许给「稳」的结论
    return {"level": lvl, "rel": rel, "floor": (floor if is_sharpe else None),
            "worst": round(worst_all, 6),
            "worst_box": (round(box_worst, 6) if box_worst is not None else None),
            "worst_single_dim": (round(worst_single, 6) if worst_single is not None else None),
            "box_rows": len(box),
            "detail": detail, "fallback": used_fallback, "uncovered": uncovered,
            "verdict": (f"推荐值 ±{rel:.0%} 邻域内最差 {_fmt(worst_all)}"
                        + (f"（盒式 {len(box)} 行；阈值 {floor}）" if is_sharpe
                           else f"（盒式 {len(box)} 行；非 Sharpe 类不设绝对阈值）")
                        + ("⚠ 含放宽口径的行" if used_fallback else "")
                        + (f"⚠ 未覆盖维 {uncovered}（单点/窗口空）⇒ 该维无邻域证据" if uncovered else "")
                        + ("⇒ E1.10：邻域不稳，别只看峰值" if lvl == "warn" else ""))}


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

    # ── E1 判据（2026-10-12）：基线协议 / 过拟合闸门 / 邻域稳健性
    # ⚠️ 本块在 `def row` 之前 —— 自建最小行构造器，别用后面的局部函数（首版用了 ⇒ NameError rc=3）
    def _mkrow(p, m):
        return {"ok": True, "params": p, "metrics": {"window_sharpe": m}}

    an_fake = {"metric": "window_sharpe", "peak": {"p": 2.0}, "recommended": {"p": 2.0}}
    # 邻域要看 p=1.0（±50% 边界上）的表现 ⇒ 夹具里把它做差，否则"最差 0.80 ≥ 0.7"判不出 warn
    # （自检首版夹具最差就是 0.80，与断言"0.65 < 0.7"自相矛盾 —— 判据错，已修）
    rows_e1 = [_mkrow({"p": 1.0}, 0.60), _mkrow({"p": 2.0}, 1.00), _mkrow({"p": 3.0}, 0.95)]
    r_base_bad = compare_baseline(an_fake, rows_e1, {"ok": True, "metrics": {"window_sharpe": 1.00}},
                                  "window_sharpe")
    chk("E1.1 基线：峰顶不优于基线 ⇒ 判 warn（维持现状）",
        r_base_bad["level"] == "warn" and "维持现状" in r_base_bad["verdict"], r_base_bad["verdict"])
    r_base_good = compare_baseline(an_fake, rows_e1, {"ok": True, "metrics": {"window_sharpe": 0.50}},
                                   "window_sharpe")
    chk("E1.1 基线：提升 ≥10% ⇒ 判 ok",
        r_base_good["level"] == "ok" and r_base_good["gain_ratio"] == 1.0, r_base_good)
    r_base_small = compare_baseline(an_fake, rows_e1, {"ok": True, "metrics": {"window_sharpe": 0.98}},
                                    "window_sharpe")
    chk("E1.10 基线：提升 <10% ⇒ 判 warn（不值得复杂化）",
        r_base_small["level"] == "warn" and "不值得" in r_base_small["verdict"], r_base_small["verdict"])
    chk("E1.1 基线：基线缺指标 ⇒ unknown（**不许当 0**）",
        compare_baseline(an_fake, rows_e1, {"ok": False, "metrics": {}}, "window_sharpe")["level"]
        == "unknown", "ok")
    chk("E1.9 过拟合：Sharpe IS 0.9 → OOS 0.2（差 0.7 > 0.5）⇒ fail",
        overfit_guard(0.9, 0.2, "window_sharpe")["level"] == "fail", "ok")
    # 🔴 回归：**缺 ok 键**的行（OOS 块就是这个形状）必须照样能取到指标
    # （真跑实测：原写法把有指标的行判成 None，闸门恒"无法判定"，而单测全绿）
    chk("E1 取指标：缺 ok 键的行不算失败（OOS 块形状）",
        _metric_of({"params": {}, "metrics": {"window_sharpe": 1.5}}, "window_sharpe") == 1.5, "ok")
    chk("E1 取指标：显式 ok=False 才算失败",
        _metric_of({"ok": False, "metrics": {"window_sharpe": 1.5}}, "window_sharpe") is None, "ok")
    chk("E1.9 过拟合：差 0.3 ⇒ ok；非 Sharpe 指标退回相对口径",
        overfit_guard(0.9, 0.6, "window_sharpe")["level"] == "ok"
        and overfit_guard(1.0, 0.4, "window_total_return")["basis"]
        == "relative(50% of max(|IS|,|OOS|))", overfit_guard(1.0, 0.4, "window_total_return")["basis"])
    # 2026-10-12 review L2-03：非 Sharpe 类阈值原先只用 |IS| 定标 ⇒ IS≈0 时塌成 0.001
    _of = overfit_guard(0.002, -0.5, "window_total_return")
    chk("E1.9 非 Sharpe 阈值以 max(|IS|,|OOS|) 定标（不再塌成 0.001）",
        _of["threshold"] > 0.2, _of)
    chk("E1.9 IS≈OOS≈0 ⇒ 退回绝对口径并标 basis",
        overfit_guard(0.0, 0.0, "window_total_return")["basis"].startswith("absolute(fallback"),
        overfit_guard(0.0, 0.0, "window_total_return")["basis"])
    chk("E1.10 邻域：±50% 内最差 0.65 < 0.7 ⇒ warn",
        neighborhood_guard(rows_e1, an_fake, "window_sharpe")["level"] == "warn",
        neighborhood_guard(rows_e1, an_fake, "window_sharpe"))
    rows_e1b = [_mkrow({"p": 1.0}, 0.80), _mkrow({"p": 2.0}, 1.00), _mkrow({"p": 3.0}, 0.90)]
    # 2026-10-12 review L2-01：**盒式**邻域须覆盖「两维同时偏离」的角落单元。
    # 判别性：单维口径最差 0.72 ≥ floor 0.7（旧逻辑⇒ok），盒式最差 0.10 < 0.7 ⇒ 必须 warn。
    _grid2 = [
        {"ok": True, "params": {"a": 1, "b": 4}, "metrics": {"window_sharpe": 0.75}},
        {"ok": True, "params": {"a": 2, "b": 4}, "metrics": {"window_sharpe": 0.80}},
        {"ok": True, "params": {"a": 3, "b": 4}, "metrics": {"window_sharpe": 0.72}},
        {"ok": True, "params": {"a": 1, "b": 2}, "metrics": {"window_sharpe": 0.75}},
        {"ok": True, "params": {"a": 2, "b": 2}, "metrics": {"window_sharpe": 0.78}},
        {"ok": True, "params": {"a": 3, "b": 2}, "metrics": {"window_sharpe": 0.10}},
    ]
    _ng = neighborhood_guard(_grid2, {"metric": "window_sharpe", "recommended": {"a": 2, "b": 4},
                                      "peak": {"a": 2, "b": 4}}, "window_sharpe")
    chk("E1.10 盒式邻域覆盖角落（(a3,b2)=0.10 ⇒ warn；单维口径只看得到 0.72 ⇒ ok）",
        _ng["level"] == "warn" and abs(_ng["worst"] - 0.10) < 1e-9
        and abs(_ng["worst_single_dim"] - 0.72) < 1e-9, _ng.get("worst_single_dim"))
    # 2026-10-12 review L2-04：推荐值恰为 0 的参数不得被静默跳过
    _grid0 = [
        {"ok": True, "params": {"premium": 0.0, "w": 1.0}, "metrics": {"window_sharpe": 1.00}},
        {"ok": True, "params": {"premium": 0.05, "w": 1.0}, "metrics": {"window_sharpe": -2.00}},
        {"ok": True, "params": {"premium": 0.1, "w": 1.0}, "metrics": {"window_sharpe": -3.00}},
        {"ok": True, "params": {"premium": 0.0, "w": 2.0}, "metrics": {"window_sharpe": 1.00}},
    ]
    _n0 = neighborhood_guard(_grid0, {"metric": "window_sharpe", "recommended": {"premium": 0.0, "w": 1.0},
                                      "peak": {"premium": 0.0, "w": 1.0}}, "window_sharpe")
    chk("E1.10 推荐值 0 的参数不再静默丢维（detail 有该维且带窗口）",
        "premium" in _n0["detail"] and _n0["detail"]["premium"].get("skipped") is None,
        _n0["detail"].get("premium"))
    chk("E1.10 单点维必须计入 uncovered 且结论不得为 ok",
        bool(_n0["uncovered"]) and _n0["level"] != "ok", (_n0["uncovered"], _n0["level"]))
    chk("E1.10 邻域：最差 0.80 ≥ 0.7 ⇒ ok",
        neighborhood_guard(rows_e1b, an_fake, "window_sharpe")["level"] == "ok", "ok")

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

    # ── 2026-10-22 新增：口径（DEF-20261022-10）与 bars 继承（DEF-20261022-06） ──
    chk("primary 必须落在**已有字段**上（metrics_from_result 的全部键）",
        all(primary_metric(m) in METRIC_FIELDS for m in METRICS),
        [m for m in METRICS if primary_metric(m) not in METRIC_FIELDS])
    _fake = {"perf": {"sharpe": 1.0, "annualized": 0.5, "total_return": 0.1,
                      "max_drawdown": 0.2, "annual_days": 244.0, "obs": 9},
             "stats": {"trades": 2}, "equity": [("2024-01-02", 100.0), ("2024-01-03", 101.0)]}
    chk("metrics_from_result 的字段集与 METRIC_FIELDS **逐值相同**（登记表不漂移）",
        set(metrics_from_result(_fake)) == set(METRIC_FIELDS),
        (sorted(set(metrics_from_result(_fake)) ^ set(METRIC_FIELDS))))
    chk("引擎口径自动折算到窗口口径（sharpe → window_sharpe）",
        primary_metric("sharpe") == "window_sharpe"
        and primary_metric("annualized") == "window_annualized"
        and primary_metric("window_sharpe") == "window_sharpe", primary_metric("annualized"))

    # bars 继承：spec 不写 bars ⇒ 读策略 CONFIG["bars"]（**真文件 + 真 loader**，不连库）
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _sp = os.path.join(_td, "t_bars.py")
        Path(_sp).write_text(
            'CONFIG = {"name": "t_bars", "freq": "day", "universe": ["600000.SH"],\n'
            '          "period": ["20240101", "20241231"], "bars": "crypto:1d", "params": {}}\n'
            'REQUIRES = {"fields": ["close"], "warmup_bars": 0}\n'
            'def signals(ctx):\n'
            '    return ctx.sql_signal("""SELECT ts_code, time, 0 AS signal FROM bars""")\n',
            encoding="utf-8")
        for _name, _extra, _want, _want_src in (
                ("inh.json", {}, "crypto:1d", "config"),
                ("expl.json", {"bars": "crypto:4h"}, "crypto:4h", "spec")):
            _p = os.path.join(_td, _name)
            Path(_p).write_text(json.dumps({
                "strategy": _sp, "period": {"start": "20240101", "end": "20241231"},
                "grid": {"x": [1]}, **_extra}), encoding="utf-8")
            _spec2 = load_spec(_p)
            chk(f"spec={_name} ⇒ 生效 bars={_want}（来源 {_want_src}）",
                _spec2["bars_eff"] == _want and _spec2["bars_source"] == _want_src,
                (_spec2["bars_eff"], _spec2["bars_source"]))
            chk(f"spec={_name} ⇒ dry-run 计划里出现 bars（DEF-20261022-06 验收①）",
                spec_summary(_spec2)["bars"] == _want, spec_summary(_spec2).get("bars"))

    print("sweep 自测：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


