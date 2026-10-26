# -*- coding: utf-8 -*-
r"""A 股成本压力测试 —— **真引擎重放**（移植 CHESHI bt/stress.py 的用途，但不抄它的算法）。

## 与 CHESHI 原版的区别（2026-10-11 原版验证实测）

原版是**事后摊派**：用成交笔数反推成交额、把成本均摊到每一天、**不改成交价/股数/拒单**
（脚本自承简化）。它只能回答「大致扣掉多少」，回答不了「成本假设变了，结论会不会翻」。

本模块**用真引擎重放**：同一策略 / 区间 / 参数，只改成本口径重跑 N 次。成本进撮合 ——
影响成交价（滑点）、可买手数（佣金吃掉现金）、拒单与最终权益，因此**必须重跑**。

🔴 纪律差异（与 verify 分开的原因）：verify 是 post-hoc（只读产物、不重跑回测）；
stress 必然重跑。二者混在一个子命令里会让「只读产物」这条承诺失效，故独立成命令，
命令名本身就把「会再跑回测」说出来。

## 场景（缺省，可用 --only / --scenarios 覆盖）

| 场景 | 含义 |
|:--|:--|
| base | 原口径（run 记录的实际费率；未记录 ⇒ 引擎缺省，并显式标注来源） |
| comm_x2 / comm_x3 | 佣金率 ×2 / ×3（最低佣金**不动** —— 它是券商侧固定值，不该随费率放大） |
| stamp_x2 | 印花税 ×2（基线为 0 时跳过：2023-08 前口径可显式给 base 费率） |
| slip_x2 / slip_x3 | 滑点 ×2 / ×3（分钟/小盘策略最容易被它吃掉） |
| worst | 佣金 ×3 + 印花 ×2 + 滑点 ×3（同向叠加，压力上界） |

⚠️ 基线费率取自 run 的 metrics.json 的 effective_params.fees（2026-10-12 起引擎回显）；
更早的 run 没有该字段 ⇒ 按引擎缺省，产物里 source 字段会写明，别把缺省当"实测值"。

⚠️ base 档是**本次重跑**的基线，不是历史 run 的绩效 —— 数据/池若在 run 之后更新过，
两者会有差异（重放纪律见 backtest-cli 技能 §复现五件套）。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import BadArgs, Rejected

# 引擎缺省（sim_core::portfolio::defaults，2026-10-12 与 Rust 侧逐值对齐）
DEFAULT_RATES = {"commission_rate": 0.00025, "min_commission": 5.0,
                 "stamp_tax": 0.0005, "slippage_bp": 1.0}
_RATE_KEYS = tuple(DEFAULT_RATES)


def load_run_meta(run_dir: str) -> dict[str, Any]:
    """读 9 件套里的 run.json + metrics.json 的 effective_params.fees（实际生效费率）。"""
    d = Path(run_dir)
    if not d.is_dir():
        raise BadArgs(f"run 目录不存在：{run_dir}")
    rj = d / "run.json"
    if not rj.is_file():
        raise BadArgs(f"{run_dir} 不是 run 目录（缺 run.json；9 件套见 backtest-cli 技能）")
    meta: dict[str, Any] = json.loads(rj.read_text(encoding="utf-8"))
    fees, src = dict(DEFAULT_RATES), "引擎缺省（该 run 未回显 fees —— 2026-10-12 前的 run）"
    mj = d / "metrics.json"
    if mj.is_file():
        try:
            m = json.loads(mj.read_text(encoding="utf-8"))
            f = (m.get("effective_params") or {}).get("fees") or {}
            got = {k: float(f[k]) for k in _RATE_KEYS if f.get(k) is not None}
            if got:
                fees = {**DEFAULT_RATES, **got}
                src = "run 的 effective_params.fees（该 run 的实际生效口径，引擎回显）"
        except (OSError, ValueError, TypeError):
            pass
    meta["_fees"], meta["_fees_source"] = fees, src
    return meta


def resolve_strategy(name: str, explicit: str = "") -> str:
    """run.json 只记文件名 ⇒ 在 examples/ 下唯一定位；找不到/多个候选都 fail loudly 并列出。"""
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise BadArgs(f"--strategy 指向的文件不存在：{explicit}")
        return str(p)
    if os.path.isabs(str(name)) and Path(str(name)).is_file():
        return str(name)
    pkg = Path(__file__).resolve().parent
    hits = sorted(str(p) for p in (pkg / "examples").rglob(str(name)))
    if not hits:
        raise BadArgs(f"run.json 记的策略 {name!r} 在 {pkg / 'examples'} 下找不到；"
                      f"请用 --strategy 显式指定")
    if len(hits) > 1:
        raise BadArgs(f"策略名 {name!r} 有 {len(hits)} 个同名文件，请用 --strategy 指定其一：{hits}")
    return hits[0]


def default_scenarios(base: dict[str, float]) -> dict[str, dict[str, float]]:
    """缺省场景表（**只放大基线不为 0 的项**；0 费率放大还是 0 ⇒ 跳过并保持表干净）。"""
    s: dict[str, dict[str, float]] = {"base": {}}

    def mul(key: str, mult: float, name: str) -> None:
        v = float(base.get(key) or 0.0)
        if v > 0:
            s[name] = {key: round(v * mult, 12)}

    mul("commission_rate", 2.0, "comm_x2")
    mul("commission_rate", 3.0, "comm_x3")
    mul("stamp_tax", 2.0, "stamp_x2")
    mul("slippage_bp", 2.0, "slip_x2")
    mul("slippage_bp", 3.0, "slip_x3")
    worst: dict[str, float] = {}
    if float(base.get("commission_rate") or 0.0) > 0:
        worst["commission_rate"] = round(base["commission_rate"] * 3, 12)
    if float(base.get("stamp_tax") or 0.0) > 0:
        worst["stamp_tax"] = round(base["stamp_tax"] * 2, 12)
    if float(base.get("slippage_bp") or 0.0) > 0:
        worst["slippage_bp"] = round(base["slippage_bp"] * 3, 12)
    if worst:
        s["worst"] = worst
    return s


def _pl_for(meta: dict[str, Any], strategy: str, fees: dict[str, float],
            out_dir: str, pl_extra: dict | None = None) -> dict[str, Any]:
    pl: dict[str, Any] = {
        "strategy": strategy, "bars": "lake",
        "start": str(meta.get("start") or ""), "end": str(meta.get("end") or ""),
        "fill_mode": meta.get("fill_mode") or "next_open",
        "sell_fill": meta.get("sell_fill") or "close",
        "defer_max": int(meta.get("defer_max") if meta.get("defer_max") is not None else 3),
        "capital": float(meta.get("capital") or 1_000_000.0),
        "converge": int(meta.get("converge") or 4),
        "params_override": dict(meta.get("params") or {}),   # 逐字重放 run 的生效参数
        "fees": dict(fees),
        "out_dir": out_dir, "report_root": None, "cli_defaulted": [],
    }
    if pl_extra:
        pl.update(pl_extra)
    return pl


def stress(run_dir: str, *, strategy: str = "", only: list[str] | None = None,
           customs: dict[str, dict] | None = None, keep_inputs: bool = False,
           out_root: str | None = None, progress=None) -> dict[str, Any]:
    """重放 N 次（只改成本口径）。only 过滤场景名；customs 追加/覆盖场景表。"""
    from .pipeline import run_backtest_pipeline
    from .reports import DEFAULT_ROOT
    from .sweep import _clean_inputs, metrics_from_result

    meta = load_run_meta(run_dir)
    base_fees = dict(meta["_fees"])
    scenarios = default_scenarios(base_fees)
    if customs:
        for k, v in customs.items():
            if not isinstance(v, dict):
                raise BadArgs(f"自定义场景 {k!r} 须为对象：{{费率键: 值}}")
            bad = sorted(set(map(str, v)) - set(_RATE_KEYS))
            if bad:
                raise BadArgs(f"自定义场景 {k!r} 含未知键 {bad}；可用：{sorted(_RATE_KEYS)}")
            scenarios[k] = {kk: float(vv) for kk, vv in v.items()}
    if only:
        unknown = [n for n in only if n not in scenarios]
        if unknown:
            raise BadArgs(f"--only 里有未知场景 {unknown}；可用：{sorted(scenarios)}")
        scenarios = {k: scenarios[k] for k in only}
    if "base" not in scenarios:
        scenarios = {"base": {}, **scenarios}          # 没有基线就没有 Δ，强制补上

    strat = resolve_strategy(str(meta.get("strategy") or ""), strategy)
    name = os.path.splitext(os.path.basename(strat))[0]
    #: 溯源身份（与 backtest 的 run.json 同源函数）—— 落进 stress.json（DEF-20261023-08 ②）
    from .pipeline import _trace_identity
    trace = _trace_identity(strat, name)
    batch = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_root = out_root or os.path.join(DEFAULT_ROOT, name, "_stress", batch)

    rows: list[dict[str, Any]] = []
    t0 = time.time()
    for i, (sname, delta) in enumerate(scenarios.items()):
        fees = {**base_fees, **delta}
        tag = f"{i:02d}_{sname}"
        try:
            res = run_backtest_pipeline(_pl_for(meta, strat, fees, os.path.join(out_root, "runs", tag)))
            m = metrics_from_result(res, str(meta.get("start") or ""), str(meta.get("end") or ""))
            removed = [] if keep_inputs else _clean_inputs(os.path.join(out_root, "runs", tag))
            rows.append({"name": sname, "fees": fees, "delta": delta, "ok": True, "error": None,
                         "metrics": m, "seconds": None, "removed_inputs": removed,
                         "effective_fees": (res.get("effective_params") or {}).get("fees")})
        except Exception as e:  # noqa: BLE001 —— 单场景失败不打断整批，但要在产物里看得见
            rows.append({"name": sname, "fees": fees, "delta": delta, "ok": False,
                         "error": f"{type(e).__name__}: {e}", "metrics": {}, "seconds": None,
                         "removed_inputs": [], "effective_fees": None})
        if progress:
            progress(i + 1, len(scenarios), rows[-1])
    seconds = round(time.time() - t0, 1)

    base_row = next((r for r in rows if r["name"] == "base" and r["ok"]), None)
    if base_row is None:
        raise Rejected("基线场景（base）重放失败，无法给出成本敏感性；"
                       "先修 base 的错误（见产物 rows[].error）")
    for r in rows:
        if r["ok"] and r["name"] != "base":
            r["delta_metrics"] = {k: (round(r["metrics"][k] - base_row["metrics"][k], 6)
                                      if isinstance(r["metrics"].get(k), (int, float))
                                      and isinstance(base_row["metrics"].get(k), (int, float)) else None)
                                  for k in ("total_return", "annualized", "sharpe",
                                            "max_drawdown", "window_sharpe", "fees_total")}

    worst = next((r for r in rows if r["name"] == "worst" and r["ok"]), None)
    verdict = _verdict(base_row, worst, rows)
    payload = {
        "schema": 1, "generated_at": datetime.now().isoformat(timespec="seconds"),
        "batch": batch, "run": os.path.abspath(run_dir), "strategy": strat,
        "period": {"start": meta.get("start"), "end": meta.get("end")},
        "five": {"fill_mode": meta.get("fill_mode"), "sell_fill": meta.get("sell_fill"),
                 "defer_max": meta.get("defer_max"), "capital": meta.get("capital"),
                 "converge": meta.get("converge")},
        "base_fees": base_fees, "base_fees_source": meta["_fees_source"],
        "rows": rows, "verdict": verdict, "seconds": seconds, "out_root": out_root,
        "params_source": "run.json 的 params（逐字重放）",
        # 🔴 溯源字段（DEF-20261023-08 ②）：stress 自己写产物、不走 `_emit_report`，
        # 所以 backtest 那三件（`strategy_file`/`strategy_name`/`strategy_name_mismatch`）
        # 在这一类 run 上**原先不存在**。取值与 backtest **同源**（`pipeline._trace_identity`），
        # 外加 `artifact_dir`（本批产物目录）+ `source_run`（被重放的那个 run 目录）——
        # 压力测试的"源"有两个（策略文件 + 被重放的 run），两个都得在产物里。
        "trace": {**trace, "artifact_dir": os.path.abspath(out_root),
                  "source_run": os.path.abspath(run_dir)},
    }
    payload["artifacts"] = _write(out_root, payload)
    return payload


def _verdict(base: dict[str, Any], worst: dict[str, Any] | None, rows: list[dict]) -> str:
    b = base["metrics"]
    if worst is None:
        return "无 worst 档（基线费率为 0 或未跑）⇒ 只有单变量档位可比"
    w = worst["metrics"]
    bs, ws = b.get("sharpe"), w.get("sharpe")
    bt, wt = b.get("total_return"), w.get("total_return")
    if isinstance(bs, (int, float)) and isinstance(ws, (int, float)):
        if bs <= 0 < ws:
            return (f"成本加压反而更好（基线夏普 {bs:+.4f} → worst {ws:+.4f}）—— "
                    f"先确认基线档参数/区间与历史 run 一致，再看是否成本影响了选股/拒单路径")
        if bs > 0 >= ws:
            return (f"🔴 **结论翻转**：夏普 {bs:+.4f} → {ws:+.4f}（worst 档）—— "
                    f"该策略的超额不足以覆盖 3× 佣金 / 2× 印花 / 3× 滑点这一档成本假设。"
                    f"总收益 {bt:+.4f} → {wt:+.4f}")
        if bs > 0:
            return (f"成本加压后仍为正：夏普 {bs:+.4f} → {ws:+.4f}，总收益 {bt:+.4f} → {wt:+.4f}"
                    f"（成本吃掉 {(bt - wt) * 100:.2f}pp）")
    return f"基线夏普 {bs} 不为正 ⇒ 成本档位不改变定性结论（总收益 {bt} → {wt}）"


def _fmt(v: Any, digits: int = 4) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.{digits}f}"
    return str(v)


def _report_md(payload: dict[str, Any]) -> str:
    L = [f"# 成本压力测试 · {Path(payload['strategy']).stem}", "",
         f"- run：{payload['run']}",
         f"- 区间：{payload['period']['start']} ~ {payload['period']['end']}",
         f"- 基线费率来源：{payload['base_fees_source']}",
         f"- 基线费率：{json.dumps(payload['base_fees'], ensure_ascii=False)}",
         f"- 参数：{payload['params_source']}（逐字重放，不改策略/区间，**只改成本**）",
         f"- 用时：{payload['seconds']}s　生成：{payload['generated_at']}", "",
         "## 场景对照", "",
         "| 场景 | 佣金率 | 印花税 | 滑点bp | 总收益 | 年化 | 夏普 | 最大回撤 | 费用合计 | 笔数 |",
         "|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|"]
    for r in payload["rows"]:
        m, f = r["metrics"], r["fees"]
        if not r["ok"]:
            L.append(f"| {r['name']} | — | — | — | 失败：{r['error']} | | | | | |")
            continue
        L.append(f"| {r['name']} | {f.get('commission_rate'):g} | {f.get('stamp_tax'):g} | "
                 f"{f.get('slippage_bp'):g} | {_fmt(m.get('total_return'))} | "
                 f"{_fmt(m.get('annualized'))} | {_fmt(m.get('sharpe'))} | "
                 f"{m.get('max_drawdown')} | {m.get('fees_total')} | {m.get('trades')} |")
    L += ["", "## Δ vs base（同一次重放内部比较）", "",
          "| 场景 | Δ总收益 | Δ夏普 | Δ回撤 | Δ费用 |", "|:--|:--|:--|:--|:--|"]
    for r in payload["rows"]:
        if r["name"] == "base" or not r["ok"] or not r.get("delta_metrics"):
            continue
        d = r["delta_metrics"]
        L.append(f"| {r['name']} | {_fmt(d.get('total_return'))} | {_fmt(d.get('sharpe'))} | "
                 f"{_fmt(d.get('max_drawdown'))} | {_fmt(d.get('fees_total'), 2)} |")
    L += ["", "**判读**：" + str(payload["verdict"]), "",
          "## 口径与边界", "",
          "- 成本进撮合：滑点改成交价、佣金吃现金（可能改可买手数/拒单）⇒ **必须重跑**，"
          "这与 CHESHI 原版的「事后摊派」是本质区别（原版不改价、不改量、不改拒单）；",
          "- 最低佣金在各档**不动**（券商侧固定值，不随费率放大）；",
          "- base 档是**本次重跑**的基线，不是历史 run 的数字 —— 数据/池更新过就会有差异；",
          "- 本测试只回答「成本假设变坏到什么程度结论会变」，不回答「成本应该是多少」；"
          "真实费率要按自己的券商/资金规模取（并显式写进结论）。"]
    return "\n".join(L) + "\n"


def _write(out_root: str, payload: dict[str, Any]) -> dict[str, str]:
    os.makedirs(out_root, exist_ok=True)
    j = os.path.join(out_root, "stress.json")
    Path(j).write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
                       encoding="utf-8")
    md = os.path.join(out_root, "report.md")
    Path(md).write_text(_report_md(payload), encoding="utf-8")
    return {"stress": j, "report": md}


def _self_test() -> int:
    """模块自测（纯合成，不跑回测）：场景表构造 / 费率缩放方向 / 判读三分支。"""
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("stress 自测：")
    s = default_scenarios(dict(DEFAULT_RATES))
    chk("缺省场景齐全（base/comm×2·3/stamp×2/slip×2·3/worst）",
        set(s) == {"base", "comm_x2", "comm_x3", "stamp_x2", "slip_x2", "slip_x3", "worst"}, sorted(s))
    chk("只放大给定键（worst 不动最低佣金）",
        set(s["worst"]) == {"commission_rate", "stamp_tax", "slippage_bp"}
        and "min_commission" not in s["worst"], s["worst"])
    chk("倍数正确（佣金 ×3、滑点 ×3、印花 ×2）",
        abs(s["comm_x3"]["commission_rate"] - 0.00075) < 1e-15
        and abs(s["slip_x3"]["slippage_bp"] - 3.0) < 1e-12
        and abs(s["stamp_x2"]["stamp_tax"] - 0.001) < 1e-15, s)
    s0 = default_scenarios({**DEFAULT_RATES, "stamp_tax": 0.0, "slippage_bp": 0.0})
    chk("基线为 0 的项不生成档位（放大 0 仍是 0）",
        "stamp_x2" not in s0 and "slip_x2" not in s0 and "comm_x2" in s0, sorted(s0))

    def mk(sharpe: float, tr: float = 0.1) -> dict:
        return {"name": "x", "ok": True, "metrics": {"sharpe": sharpe, "total_return": tr}}

    chk("判读：由正转负 ⇒ 结论翻转",
        "结论翻转" in _verdict(mk(0.52), mk(-0.03), []), _verdict(mk(0.52), mk(-0.03), []))
    chk("判读：加压后仍为正", "仍为正" in _verdict(mk(0.52), mk(0.21), []))
    chk("判读：基线不为正 ⇒ 不定性", "不为正" in _verdict(mk(-0.2), mk(-0.5), []))
    print("stress 自测：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1
