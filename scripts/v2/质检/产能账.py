#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""产能账 —— 九域「每天需要多少秒 / 预算多少 / 超没超 / 积压几天」的集中算账。

## 为什么需要它（DEF-20261112-12）

老板 2026-11-12 原话：「…我最大的要求就是：你其他什么门禁、什么东西的，没跑完就没跑完，
但数据更新得正常呀！」。现状是**没有任何地方回答**"这个域每天需要多少秒、预算多少、超了没有"，
超支的唯一表现是跑到一半被步超时/任务超时杀掉（rc=124 或整批被 killed），第二天继续超支。

本脚本把三样东西放在一张账上：

    需求 demand_p50/p90/max = 该域所属步骤在**近 N 次实跑台账**里的耗时（每秒/天）的
                              p50 / p90 / 最大值；**判定用 p90**（见下）
    预算 budget_s           = 该域能拿到的硬上限（步超时之和；有生产任务时再与任务超时取 min）
    比值 ratio              = demand_p90 / budget；> 1.0 ⇒ rc=1 并在 `over_budget[]` 点名
    积压 backlog_days       = max(0, ratio - 1)（"每天欠下相当于几天预算的活"）

## 为什么用 p90、不用中位数（2026-11-12 Lead 当场纠正）

中位数会把尾部吃掉：crypto-batch 六天实测 `7,677.8 / 7,055.0 / 8,096.4 / 7,441.1 /
8,176.3 / ≥9,000（被杀）`，中位数 7,677.8 ⇒ 账说 `0.853 安全`，可六天里三天贴线、
一天直接被插件 9,000s 杀掉。**"用容易测量的量代替真问题"正是 DEF-20261112-14 要治的病。**
⇒ 判定改用 p90（近邻秩：`sorted[ceil(0.9n)-1]`），并把 p50/max 一并摆出来看尾部形状。

## 数据从哪来（**不是拍脑袋估算**）

- 需求/实跑：**优先**读插件生产台账 `~/.dsh/storages/data-daily/runs.jsonl`
  （`durationMs` / `timedOut`；被 timeout 杀掉的那轮只有这里有记录，mech 台账根本来不及写）；
  文件不可读时回退 `_state\\日更\\机械_<phase>_*.json` 的 `steps[].elapsed_s`。
  `killed_runs > 0` 视为**超预算**（被杀是"需求 ≥ 预算"的实测证据，比任何分位都硬）。
- 预算：`日更机械.build_steps(phase, …)` 的**步超时**（单一来源，不抄常量）；
  生产任务超时读 `apps\\dsh_data_daily\\tasks.json`（`crypto-batch` / `rawbackfill` 等），
  取二者**较小值**作为真正会先杀人的那个约束。
- 因此 `estimated=true`：需求是"用历史实跑预测今天"，**不是今天的实测**；判据靠下面的对拍兜底。

## 对拍（本单核心）

对 `crypto-batch` 与 `rawbackfill` 两个**整轴**：

    predicted = 近 N 次里除最后一次外的 **p90**（与判定同口径）
    actual    = 最近一次实跑的总耗时
    error     = |predicted - actual| / actual

`error > 20%` ⇒ 该轴对称 FAIL（说明账的预测已经漂了，需要重估）。
⚠️ 11-12 的 crypto-batch 被插件 9,000s 硬杀、**没有 mech 台账**，所以改读插件台账
`runs.jsonl`（`timedOut=true` 那一轮在里面），并把 `killed_runs` 计入"超预算"。
缺台账的根因（9000s < Σ步超时）由 DEF-20261112-09 负责，不在本账里伪造。

## 可证伪（验收方式）

    # ① 基线
    %PY% scripts\\v2\\质检\\产能账.py
    # ② 反证：把 biz 需求设为 2× 预算 ⇒ 必须 rc=1 且点名 biz；调回 ⇒ rc=0
    %PY% scripts\\v2\\质检\\产能账.py --stub-demand biz=2.0
    %PY% scripts\\v2\\质检\\产能账.py

`--stub-demand 域=倍数` = **反证桩**：把该域/轴的**需求设为「倍数 × 预算」**
（确定性触发"超预算"路径；真实需求留在 `demand_real_s_per_day`）。倍数必须 > 0，
只影响本次进程，不改任何台账/预算。九域与两条整轴都可点名。

## 退出码

0 = 无域超预算且对拍通过 ｜ 1 = 有域超预算 / 对拍误差 >20% / 自检不过 ｜ 2 = bad_args
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_V2 = Path(__file__).resolve().parent.parent            # scripts\v2
sys.path.insert(0, str(_V2))
from 路径 import ROOT                                     # noqa: E402

COMMAND = "产能账"
STATE = ROOT / "_state" / "日更"
TASKS_JSON = ROOT / "apps" / "dsh_data_daily" / "tasks.json"
# 插件调度器的**生产台账**（谁跑了、多久、有没有被 timeout 杀）。优先用它：
# 被杀那一轮根本等不到 mech 写台账（插件先杀进程树），只有这里有记录。
DAILY_RUNS = Path(os.environ.get("ADATA_DAILY_RUNS")
                  or (Path.home() / ".dsh" / "storages" / "data-daily" / "runs.jsonl"))

# 九域 → [(phase, 步骤 id…)]；归属口径：这一步的耗时**只服务这个域**。
# ⚠️ 主链 0/2/3g/5g/7g/9/9b 是**编排/门禁/快照**步，不属于任何数据域（算进去会虚增需求）。
DOMAIN_STEPS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "biz":     [("ingest", ("1", "3")), ("derive", ("4", "5"))],
    "ann":     [("ingest", ("8c",)), ("derive", ("8d",))],
    "idx":     [("ingest", ("6",))],
    "etf":     [("ingest", ("6c",))],
    "fin":     [("ingest", ("8a",)), ("derive", ("8b", "8e"))],
    "fut":     [("futures", ("f1", "f2", "f3"))],
    "rep":     [("research", ("r1", "r2", "r3", "r4"))],
    "pools":   [("pools", ("p1", "p2", "p2c", "p3"))],
    "crypto":  [("cryptobatch", ("b0", "b1", "b2", "b3", "b4",
                                 "b5", "b6", "b7", "b8", "b9"))],
}
DOMAINS = tuple(DOMAIN_STEPS)

# 整轴 → (phase, 生产任务 id)。"整轴"= 一次任务把该 phase 全部步骤串起来跑，
# 真正会先杀人的是 **min(Σ 步超时, 任务超时)**（二者任一都是硬上限）。
AXES: dict[str, tuple[str, str]] = {
    "crypto-batch": ("cryptobatch", "crypto-batch"),
    "rawbackfill": ("rawbackfill", "rawbackfill"),
}
RECON_AXES = ("crypto-batch", "rawbackfill")   # 必须 ≤20% 的两条（DEF-20261112-12 §6-3）
RECON_MAX_PCT = 20.0
DEPLOY_TASK_TIMEOUT_KEY = "timeoutSec"


# ────────────────────────── 纯函数（自检只测这些） ──────────────────────────
def ratio_of(demand: float, budget: float) -> float:
    if budget <= 0:
        raise ValueError("budget must be > 0")
    return round(demand / budget, 3)


def backlog_days(demand: float, budget: float) -> float:
    """每天欠下"相当于几天预算"的活；不超预算 ⇒ 0。"""
    if budget <= 0:
        raise ValueError("budget must be > 0")
    return 0.0 if demand <= budget else round(demand / budget - 1.0, 2)


def verdict_of(ratio: float) -> str:
    return "FAIL" if ratio > 1.0 else "PASS"


def median(values: list[float]) -> float | None:
    vals = [float(v) for v in values]
    return round(statistics.median(vals), 1) if vals else None


def percentile(values: list[float], p: float) -> float | None:
    """近邻秩分位（nearest-rank）：`sorted[ceil(p/100*n)-1]`，不插值。

    为什么不用线性插值：n=5 时 p90 应落到**真实出现过的**那个值（第 5 个），
    插值出来的"平均最坏"反而会掩盖尾部（Lead 的原话：别用容易测量的量代替真问题）。
    """
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    if not 0 < p <= 100:
        raise ValueError("p must be in (0, 100]")
    idx = math.ceil(p / 100.0 * len(vals)) - 1
    return round(vals[min(max(idx, 0), len(vals) - 1)], 1)


def p50(values: list[float]) -> float | None:
    return percentile(values, 50.0)


def p90(values: list[float]) -> float | None:
    return percentile(values, 90.0)


def max_of(values: list[float]) -> float | None:
    vals = [float(v) for v in values]
    return round(max(vals), 1) if vals else None


def recon_error_pct(predicted: float, actual: float) -> float:
    if actual <= 0:
        raise ValueError("actual must be > 0")
    return round(abs(predicted - actual) / actual * 100.0, 1)


def budget_binding(step_sum: float, task_timeout: float | None) -> float:
    """真正会先杀人的上限：有生产任务超时 ⇒ 与步超时之和取 min。"""
    return float(step_sum if task_timeout is None else min(step_sum, task_timeout))


def apply_demand_stub(rows: list[dict], stubs: dict[str, float]) -> None:
    """反证桩：把该域/轴的**需求**设为 `倍数 × 预算`（合成值，只影响本次进程）。

    为什么不是"乘真实需求"：多数域真实需求只有预算的 0.02~0.4 倍，×2 仍然判绿
    （那是真实富余，不是判据失灵），无法证明"超预算会红"。故桩的语义定为
    **吃满 N 倍预算** —— 确定性触发判定路径；真实需求保留在 `demand_real_s_per_day`。
    """
    names = {r["name"] for r in rows}
    for name in stubs:
        if name not in names:
            raise KeyError(name)
    for r in rows:
        f = stubs.get(r["name"])
        if f is None:
            continue
        r["demand_real_s_per_day"] = r.get("demand_p90", r.get("demand_s_per_day"))
        for k in ("demand_p50", "demand_p90", "demand_max", "demand_s_per_day"):
            r[k] = round(r["budget_s"] * f, 1)
        r["ratio"] = ratio_of(r["demand_p90"], r["budget_s"])
        r["backlog_days"] = backlog_days(r["demand_p90"], r["budget_s"])
        r["verdict"] = verdict_of(r["ratio"])
        r["stub_factor"] = f


def summarize_runs(records: list[dict]) -> list[dict]:
    """把台账记录规整成 `[{started, elapsed_s, steps{id:秒}, states{id:state}, complete}]`。"""
    out = []
    for rec in records:
        raw = [s for s in (rec.get("steps") or []) if s.get("id")]
        steps = {str(s.get("id")): float(s.get("elapsed_s") or 0.0) for s in raw}
        states = {str(s.get("id")): str(s.get("state") or "") for s in raw}
        complete = all(not st.startswith("skipped") for st in states.values())
        out.append({"started": str(rec.get("started") or ""),
                    "elapsed_s": float(rec.get("elapsed_s") or 0.0),
                    "steps": steps, "states": states, "complete": complete})
    out.sort(key=lambda r: r["started"])
    return out


_RUNS_CACHE: dict[str, list[dict]] = {}


def load_runs(phase: str) -> list[dict]:
    """读 `机械_<phase>_*.json`（只读；解析失败的文件跳过并计数）。"""
    if phase in _RUNS_CACHE:
        return _RUNS_CACHE[phase]
    recs: list[dict] = []
    for p in sorted(STATE.glob(f"机械_{phase}_*.json")):
        try:
            recs.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    _RUNS_CACHE[phase] = summarize_runs(recs)
    return _RUNS_CACHE[phase]


def load_plugin_runs(task_id: str, window: int) -> list[dict]:
    """插件生产台账里该任务最近 window 轮：`{started, elapsed_s, timed_out, status}`。

    为什么优先于 mech 台账：被插件 timeout 杀掉的那一轮**没有 mech 台账**
    （2026-11-12 08:15 就是：9,000s 硬杀，`机械_cryptobatch_20261112-*` 不存在），
    只按 mech 算会把"一天被杀"从账上抹掉。文件缺失/不可读 ⇒ 返回 []（回退 mech）。
    """
    if not DAILY_RUNS.exists():
        return []
    out: list[dict] = []
    try:
        lines = DAILY_RUNS.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:  # noqa: BLE001
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if d.get("task") != task_id or d.get("spawnError"):
            continue
        dur = d.get("durationMs")
        started = d.get("startedAt")
        if dur is None or started is None:
            continue
        try:
            import datetime as _dt
            iso = _dt.datetime.fromtimestamp(int(started) / 1000.0).isoformat(timespec="seconds")
        except Exception:  # noqa: BLE001
            iso = str(started)
        out.append({"started": iso, "elapsed_s": round(float(dur) / 1000.0, 1),
                    "timed_out": bool(d.get("timedOut")),
                    "status": str(d.get("status") or "")})
    out.sort(key=lambda r: r["started"])
    return out[-window:]


def _step_budgets(phase: str) -> dict[str, float]:
    """从 `日更机械.build_steps` 取该 phase 的步超时（单一来源）。"""
    import 日更机械 as M  # noqa: PLC0415 —— 延迟导入：本脚本被 日更机械 调用时避免循环

    today = "2026-01-01"
    steps = M.build_steps(phase, "2026-01-01", today)
    return {str(s[0]): float(s[5]) for s in steps}


def _task_timeout(task_id: str) -> float | None:
    try:
        d = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
        for t in d.get("tasks") or []:
            if t.get("id") == task_id:
                v = t.get(DEPLOY_TASK_TIMEOUT_KEY)
                return float(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None
    return None


def _complete_for(rec: dict, ids: tuple[str, ...]) -> bool:
    """该轮里这一组步骤**都真的跑过**（存在且不是 skipped*）—— 否则"没跑"会被算成 0 秒。"""
    states = rec.get("states") or {}
    return all(i in states and not str(states[i]).startswith("skipped") for i in ids)


def build_domain_rows(window: int) -> list[dict]:
    rows = []
    for d in DOMAINS:
        per_phase: dict[str, list[float]] = {}
        step_sum = 0.0
        for ph, ids in DOMAIN_STEPS[d]:
            recs = load_runs(ph)
            # ⚠️ 只取"这一组步骤都真的跑过"的轮次：`skipped` 步的 elapsed 恒 0，
            #    算进来会把"没跑"当成"很快"（历史上有大量 SKIP(busy) 轮）。
            for rec in [r for r in recs if _complete_for(r, ids)][-window:]:
                per_phase.setdefault(ph, []).append(sum(rec["steps"][i] for i in ids))
            budgets = _step_budgets(ph)                     # 单一来源：日更机械.build_steps
            step_sum += sum(budgets.get(i, 0.0) for i in ids)

        def _sum_parts(fn) -> float | None:
            """各 phase 分别取分位再相加（不是把两族样本混一起取分位 —— 那会答错问题）。"""
            vals = [fn(v) for v in per_phase.values() if v]
            vals = [v for v in vals if v is not None]
            return round(sum(vals), 1) if vals else None

        d50, d90, dmax = _sum_parts(p50), _sum_parts(p90), _sum_parts(max_of)
        demand = d90                                        # 判定值 = p90（Lead 2026-11-12 定）
        samples = sum(len(v) for v in per_phase.values())
        rows.append({
            "name": d, "kind": "domain",
            "demand_s_per_day": demand,                     # 兼容字段：= demand_p90（判定值）
            "demand_p50": d50, "demand_p90": d90, "demand_max": dmax,
            "budget_s": round(step_sum, 1),
            "ratio": ratio_of(demand, step_sum) if demand is not None else None,
            "backlog_days": backlog_days(demand, step_sum) if demand is not None else None,
            "samples": samples,
            "phase_demand": {ph: p90(v) for ph, v in per_phase.items()},
            "steps": {ph: list(ids) for ph, ids in DOMAIN_STEPS[d]},
        })
    return rows


def build_axis_rows(window: int) -> list[dict]:
    rows = []
    for axis, (ph, task_id) in AXES.items():
        pruns = load_plugin_runs(task_id, window)
        killed = 0
        if pruns:
            window_runs = pruns
            elapsed = [r["elapsed_s"] for r in window_runs]
            killed = sum(1 for r in window_runs if r["timed_out"])
            source = "plugin:runs.jsonl"
        else:
            complete = [r for r in load_runs(ph) if r["complete"]]
            window_runs = complete[-window:]
            elapsed = [r["elapsed_s"] for r in window_runs]
            source = "mech:机械_*.json"
        # 需求/判定 = p90（Lead 2026-11-12：中位数会吃掉尾部）；p50/max 摆形状
        demand = p90(elapsed)
        step_sum = sum(_step_budgets(ph).values())
        budget = budget_binding(step_sum, _task_timeout(task_id))
        # 对拍用 **mech 台账的"完整轮"**：插件台账看不出"某步被 skipped"，
        # 11-12 的 rawbackfill 只有 3,669.7s（b2 失败、b3 跳过）就会被误判成"账漂了 51%"。
        mech_complete = [r for r in load_runs(ph) if r["complete"]][-window:]
        recon_elapsed = ([r["elapsed_s"] for r in mech_complete]
                         if mech_complete else elapsed)
        recon_source = ("mech:完整轮" if mech_complete else source)
        pred = p90(recon_elapsed[:-1]) if len(recon_elapsed) >= 2 else None
        act = recon_elapsed[-1] if recon_elapsed else None
        err = recon_error_pct(pred, act) if (pred is not None and act) else None
        rows.append({
            "name": axis, "kind": "axis", "phase": ph, "task": task_id,
            "demand_s_per_day": demand,                     # 兼容字段：= demand_p90
            "demand_p50": p50(elapsed), "demand_p90": demand, "demand_max": max_of(elapsed),
            "budget_s": round(budget, 1),
            "step_sum_s": round(step_sum, 1),
            "task_timeout_s": _task_timeout(task_id),
            "ratio": ratio_of(demand, budget) if demand is not None else None,
            "backlog_days": backlog_days(demand, budget) if demand is not None else None,
            "samples": len(window_runs),
            "sample_source": source,
            "killed_runs": killed,
            "recon": {"predicted_s": pred, "actual_s": act,
                      "metric": "p90", "source": recon_source,
                      "error_pct": err,
                      "pass": None if err is None else err <= RECON_MAX_PCT},
            "last_started": window_runs[-1]["started"] if window_runs else None,
        })
    return rows


def judge(rows: list[dict]) -> tuple[list[str], list[str]]:
    over = [r["name"] for r in rows if r.get("ratio") is not None and r["ratio"] > 1.0]
    # 被杀 = 需求 ≥ 预算 的**实测证据**（比任何分位都硬）：2026-11-12 那轮 9,000s 被杀，
    # 若只按 p90 算会得到 1.0 边界值、判 PASS ⇒ 账继续"看着安全"，这正是 09 号单的病灶。
    killed = [r["name"] for r in rows if r.get("killed_runs")]
    recon_bad = [r["name"] for r in rows
                 if r["kind"] == "axis" and r["name"] in RECON_AXES
                 and (r.get("recon") or {}).get("pass") is False]
    return over + [k for k in killed if k not in over], recon_bad


def summary_line(rows: list[dict] | None = None) -> str:
    rows = rows if rows is not None else build_domain_rows(5) + build_axis_rows(5)
    over, recon_bad = judge(rows)
    axes = {r["name"]: r for r in rows if r["kind"] == "axis"}
    parts = []
    for a in RECON_AXES:
        r = axes.get(a)
        if not r or r["ratio"] is None:
            parts.append(f"{a} 无台账")
            continue
        parts.append(f"{a} {r['ratio']:.2f}×（p90={r['demand_p90']:.0f}s/{r['budget_s']:.0f}s）")
    recon = "/".join(
        "n/a" if (axes.get(a) or {}).get("recon", {}).get("error_pct") is None
        else f"{axes[a]['recon']['error_pct']:.1f}%"
        for a in RECON_AXES)
    return (f"产能账：超预算 {len(over)} 域/轴"
            + (f"（{','.join(over)}）" if over else "")
            + f"｜{'｜'.join(parts)}｜对拍 {recon}（要求 ≤{RECON_MAX_PCT:.0f}%"
            + (f"；不达：{','.join(recon_bad)}" if recon_bad else "") + "）")


def report(window: int = 5) -> dict:
    """结构化摘要（日更机械写台账用）：只含判定需要的字段，不复制整张表。"""
    rows = build_domain_rows(window) + build_axis_rows(window)
    over, recon_bad = judge(rows)
    axes = {r["name"]: {"ratio": r.get("ratio"),
                        "demand_p90": r.get("demand_p90"),
                        "budget_s": r.get("budget_s")}
            for r in rows if r["kind"] == "axis"}
    return {"estimated": True, "window": window,
            "over_budget": over,
            "killed": [r["name"] for r in rows if r.get("killed_runs")],
            "recon_failed": recon_bad,
            "axes": axes}


# ────────────────────────── 自检 ──────────────────────────
def _selftest() -> int:
    fails: list[str] = []

    def chk(name: str, cond: bool) -> None:
        print(("  ✓ " if cond else "  ✗ ") + name)
        if not cond:
            fails.append(name)

    # ①② 验收 §6-2：1.2× 判超 / 0.8× 判过
    chk("① 1.2× ⇒ ratio=1.2、FAIL、积压 0.2 天",
        ratio_of(120, 100) == 1.2 and verdict_of(1.2) == "FAIL"
        and backlog_days(120, 100) == 0.2)
    chk("② 0.8× ⇒ ratio=0.8、PASS、积压 0",
        ratio_of(80, 100) == 0.8 and verdict_of(0.8) == "PASS"
        and backlog_days(80, 100) == 0.0)

    # ③ 对拍：≤20% 过 / >20% 不过
    chk("③ 对拍 12.5% 过、25% 不过（阈值 20%）",
        recon_error_pct(112.5, 100) == 12.5 and recon_error_pct(125, 100) == 25.0
        and recon_error_pct(112.5, 100) <= RECON_MAX_PCT
        and not (recon_error_pct(125, 100) <= RECON_MAX_PCT))

    # ④ 反证桩：把某域需求设为 2× 预算 ⇒ 判红并点名；预算不动
    rows = [{"name": "biz", "kind": "domain", "demand_s_per_day": 60.0,
             "budget_s": 100.0, "ratio": 0.6, "backlog_days": 0.0, "verdict": "PASS"}]
    apply_demand_stub(rows, {"biz": 2.0})
    chk("④ 反证桩 biz 需求=2×预算 ⇒ ratio 2.0 / FAIL / 点名 biz / 预算不变 / 真实需求留档",
        rows[0]["ratio"] == 2.0 and rows[0]["verdict"] == "FAIL"
        and judge(rows)[0] == ["biz"] and rows[0]["budget_s"] == 100.0
        and rows[0]["demand_real_s_per_day"] == 60.0)
    try:
        apply_demand_stub(rows, {"nope": 2.0})
        bad = False
    except KeyError:
        bad = True
    chk("⑤ 未知域 stub ⇒ KeyError（bad_args，不静默吞）", bad)

    # ⑥ 预算取 min：任务超时更紧时优先（crypto-batch 正是这种）
    chk("⑥ budget_binding：min(19220, 9000)=9000；无任务超时用步总和",
        budget_binding(19220, 9000) == 9000 and budget_binding(15420, None) == 15420)

    # ⑦ 台账规整：skipped 步 ⇒ incomplete（不把"没跑"算成"很快"）
    recs = [{"started": "2026-11-11T03:30:02", "elapsed_s": 5521.0,
             "steps": [{"id": "b1", "elapsed_s": 2027.0, "state": "fail"},
                       {"id": "b2", "elapsed_s": 536.8, "state": "ok"}]},
            {"started": "2026-11-12T03:30:03", "elapsed_s": 3666.0,
             "steps": [{"id": "b1", "elapsed_s": 2541.4, "state": "fail"},
                       {"id": "b2", "elapsed_s": 704.1, "state": "fail"},
                       {"id": "b3", "elapsed_s": 0.0, "state": "skipped(上游失败 b2)"}]}]
    rs = summarize_runs(recs)
    chk("⑦ skipped 步 ⇒ complete=False；升序排列",
        rs[0]["complete"] is True and rs[1]["complete"] is False
        and [r["started"][:10] for r in rs] == ["2026-11-11", "2026-11-12"])

    # ⑧ 分位：p50/p90 的最近秩定义（n=5 时 p90 必须落到真实出现过的最大值）
    chk("⑧ percentile([70,71,72,73,900])：p50=72、p90=900、max=900",
        p50([70, 71, 72, 73, 900]) == 72 and p90([70, 71, 72, 73, 900]) == 900
        and max_of([70, 71, 72, 73, 900]) == 900)

    # ⑨ 验收 §6-5（Lead 2026-11-12 补）：**p90 必须看尾部** —— 同一组样本，
    #    中位数 72 安全、p90 900 超预算。这条用例就是"别看中位数"的活证据。
    samples = [70.0, 71.0, 72.0, 73.0, 900.0]
    row = {"name": "crypto-batch", "kind": "axis", "budget_s": 100.0,
           "demand_p50": p50(samples), "demand_p90": p90(samples),
           "demand_max": max_of(samples)}
    row["demand_s_per_day"] = row["demand_p90"]
    row["ratio"] = ratio_of(row["demand_p90"], row["budget_s"])
    row["verdict"] = verdict_of(row["ratio"])
    chk("⑨ 5 样本 [70,71,72,73,900]：中位数 72 平静，p90=900 ⇒ ratio 9.0 / FAIL / 点名",
        median(samples) == 72 and row["ratio"] == 9.0 and row["verdict"] == "FAIL"
        and judge([row])[0] == ["crypto-batch"])

    # ⑩ 被杀 = 实测"需求 ≥ 预算"：哪怕 p90 恰好等于预算（ratio 1.0），也必须判红
    row["killed_runs"] = 1
    row["ratio"] = 1.0
    chk("⑩ killed_runs>0 ⇒ 计入超预算（2026-11-12 9,000s 被杀那轮的形态）",
        judge([row])[0] == ["crypto-batch"])

    print(f"\n自检：{'PASS' if not fails else 'FAIL'}（{11 - len(fails)}/{11}）")
    return 0 if not fails else 1


# ────────────────────────── 入口 ──────────────────────────
def _emit(rows: list[dict], as_json: bool, window: int) -> int:
    over, recon_bad = judge(rows)
    ok = not over and not recon_bad
    if as_json:
        print(json.dumps({
            "schema": 1, "ok": ok, "command": COMMAND,
            "data": {
                "estimated": True,
                "estimated_note": "需求 = 近 N 次实跑台账的 p90（判定值；p50/max 一并给出），"
                                  "不是今天实测；用 recon 对拍兜底",
                "window": window,
                "domains": [r for r in rows if r["kind"] == "domain"],
                "axes": [r for r in rows if r["kind"] == "axis"],
                "over_budget": over,
                "killed": [r["name"] for r in rows if r.get("killed_runs")],
                "recon_failed": recon_bad,
            },
        }, ensure_ascii=False))
    else:
        print(f"产能账（estimated=true；需求=近 {window} 次实跑的 p90，p50/max 见列）")
        print("%-14s %10s %10s %10s %10s %7s %8s  %s" % (
            "域/轴", "需求p50", "需求p90", "需求max", "预算s", "比值", "积压天", "判定"))
        print("-" * 92)
        for r in rows:
            def _f(v: float | None) -> str:
                return "n/a" if v is None else f"{v:.0f}"
            rt = "n/a" if r["ratio"] is None else f"{r['ratio']:.2f}"
            bl = "n/a" if r["backlog_days"] is None else f"{r['backlog_days']:.2f}"
            print("%-14s %10s %10s %10s %10.0f %7s %8s  %s" % (
                r["name"], _f(r.get("demand_p50")), _f(r.get("demand_p90")),
                _f(r.get("demand_max")), r["budget_s"], rt, bl,
                r["verdict"] if "verdict" in r else ("FAIL" if r["name"] in recon_bad else "PASS")))
        print("-" * 92)
        killed = [r["name"] for r in rows if r.get("killed_runs")]
        print(("✅ 无超预算" if not over else "❌ 超预算：" + ",".join(over))
              + (f"（含被杀轮：{','.join(killed)}）" if killed else "")
              + ("｜对拍不达：" + ",".join(recon_bad) if recon_bad else "｜对拍通过"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="每域产能账（DEF-20261112-12）")
    ap.add_argument("--json", action="store_true", help="机器视图（envelope schema=1）")
    ap.add_argument("--self-test", action="store_true", help="纯函数自检（不读台账、不连库）")
    ap.add_argument("--summary", action="store_true", help="只打一行摘要（日更前置用）")
    ap.add_argument("--demand-window", type=int, default=5, metavar="N",
                    help="需求取近 N 次实跑的中位数（缺省 5）")
    ap.add_argument("--stub-demand", action="append", default=[], metavar="域=倍数",
                    help="反证桩：把该域/轴需求设为「倍数×预算」（>1 即判红；只影响本次进程）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _selftest()
    if a.demand_window < 1:
        print("bad_args：--demand-window 必须 ≥1", file=sys.stderr)
        return 2

    stubs: dict[str, float] = {}
    for item in a.stub_demand:
        if "=" not in item:
            print(f"bad_args：--stub-demand 需要 域=倍数，收到 {item!r}", file=sys.stderr)
            return 2
        name, val = item.split("=", 1)
        try:
            f = float(val)
        except ValueError:
            print(f"bad_args：倍数不是数字：{item!r}", file=sys.stderr)
            return 2
        if f <= 0:
            print(f"bad_args：倍数必须 >0：{item!r}", file=sys.stderr)
            return 2
        stubs[name.strip()] = f

    rows = build_domain_rows(a.demand_window) + build_axis_rows(a.demand_window)
    for r in rows:
        r["verdict"] = ("PASS" if r["ratio"] is None else verdict_of(r["ratio"]))
    try:
        if stubs:
            apply_demand_stub(rows, stubs)
    except KeyError as e:
        print(f"bad_args：未知域/轴 {e.args[0]!r}（可用：{','.join(DOMAINS + tuple(AXES))}）",
              file=sys.stderr)
        return 2

    if a.summary:
        print(summary_line(rows))
        over, recon_bad = judge(rows)
        return 0 if (not over and not recon_bad) else 1
    return _emit(rows, a.json, a.demand_window)


if __name__ == "__main__":
    sys.exit(main())
