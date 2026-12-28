# -*- coding: utf-8 -*-
r"""subaccount.py —— **虚拟子账户**口径（W71 C9 / Q1-B，2026-12-28 老板拍板）。

## 老板原话（2026-12-28，逐字）

> 「Q1（本金 300 口径）选 B：采用虚拟子账户口径 `300 + (real - baseline_equity)`
> （baseline_equity 锚定切入时刻实际账户权益，默认 5000），确保单槽 sizing、日亏 5%
> 熔断闸与保证金分母全部严格对齐 300 USDT 实盘轴线并支持等比复利。」

## 口径

* `capital_cap_usdt` = 配置的本金（G1 = **300**；env `ADATA_CAPITAL_CAP_USDT`，或策略
  `CONFIG.live.capital_cap_usdt`；env 优先）。
* `baseline_equity` = **锚定值**：首次启用时取当时**实际账户权益**（Demo ≈ 5000；真 300
  账户 ≈ 300），写进 `<state>/capital_baseline.json` **持久化**；重启后读回同一个值。
  也可用 env `ADATA_CAPITAL_BASELINE_EQUITY` 显式指定初始值（仅首次初始化用；与已落盘值
  冲突 ⇒ **fail-closed 抛错**，不静默换基线）。
* **虚拟权益** `V = capital_cap_usdt + (real_equity − baseline_equity)`：
  - 首日 `V = 300`（Demo 5000 → 300）；账户盈亏 `Δ` ⇒ `V = 300 + Δ`（**等比复利**）；
  - `sizing_equity`（单槽名义）/ 日亏 5% 急停 / 保证金占用闸分母 **全部用 V**；
  - 真实账户权益（`/fapi/v2/account` 的 `totalMarginBalance`）照旧写台账快照与
    `out["account"]`，**不混用**（`AccountState.subaccount` 留痕：cap / baseline / V / real）。
* 与旧 `RiskLimits.equity_cap` 的关系：虚拟模式下 `equity_cap` **不截断 V**
  （否则权益涨过 300 就不再复利）；`max_notional` 等其它限额照旧。旧口径（不设
  `capital_cap_usdt`）逐字不变：`sizing_equity = min(real_equity, equity_cap)`。

## 落盘

`<state>/capital_baseline.json`（原子写）：`{"schema":1,"capital_cap_usdt":300.0,
"baseline_equity":5000.0,"anchored_real_equity":5000.0,"anchored_at":"...",
"source":"anchored_real_equity"|"env"}`。

回滚：不设 `ADATA_CAPITAL_CAP_USDT`（并移除/保留该文件均可）⇒ 回到旧口径。
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

CAP_ENV = "ADATA_CAPITAL_CAP_USDT"
BASELINE_ENV = "ADATA_CAPITAL_BASELINE_EQUITY"
BASELINE_FILE = "capital_baseline.json"
SCHEMA = 1
DEFAULT_BASELINE = 5000.0


class SubaccountError(RuntimeError):
    """虚拟子账户配置/状态不可解释 —— fail-closed（**不许静默回旧口径或换基线**）。"""


def _finite_pos(x) -> bool:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return False
    return math.isfinite(v) and v > 0


def _env_num(env, key: str) -> float | None:
    raw = (env.get(key) if env is not None else os.environ.get(key))
    if raw is None or str(raw).strip() == "":
        return None
    try:
        v = float(str(raw).strip())
    except (TypeError, ValueError) as e:
        raise SubaccountError(f"{key}={raw!r} 不是合法数字（fail-closed）") from e
    if not (math.isfinite(v) and v > 0):
        raise SubaccountError(f"{key}={raw!r} 必须是有限正数（fail-closed）")
    return v


def parse_cap(env=None, spec: dict | None = None) -> float | None:
    """解析本金封顶 `capital_cap_usdt`：env `ADATA_CAPITAL_CAP_USDT` > spec > None。"""
    v = _env_num(env, CAP_ENV)
    if v is not None:
        return v
    if spec:
        sv = spec.get("capital_cap_usdt")
        if sv is not None and str(sv).strip() != "":
            if not _finite_pos(sv):
                raise SubaccountError(f"spec.capital_cap_usdt={sv!r} 必须是有限正数（fail-closed）")
            return float(sv)
    return None


def parse_env_baseline(env=None, spec: dict | None = None) -> float | None:
    """显式初始基线（仅初始化时用）：env > spec > None。"""
    v = _env_num(env, BASELINE_ENV)
    if v is not None:
        return v
    if spec:
        sv = spec.get("baseline_equity")
        if sv is not None and str(sv).strip() != "":
            if not _finite_pos(sv):
                raise SubaccountError(f"spec.baseline_equity={sv!r} 必须是有限正数（fail-closed）")
            return float(sv)
    return None


def baseline_path(state_dir: str | os.PathLike) -> Path:
    return Path(state_dir) / BASELINE_FILE


def load_baseline(state_dir: str | os.PathLike) -> dict | None:
    """读 `capital_baseline.json`；不存在 ⇒ None；读不懂/字段非法 ⇒ **抛**（fail-closed）。"""
    p = baseline_path(state_dir)
    if not p.exists():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise SubaccountError(f"{p} 读不懂：{type(e).__name__}: {e}") from e
    if not isinstance(doc, dict) or int(doc.get("schema") or 0) != SCHEMA:
        raise SubaccountError(f"{p} schema 不对（要 {SCHEMA}，得到 {doc.get('schema')!r}）")
    if not _finite_pos(doc.get("baseline_equity")):
        raise SubaccountError(f"{p} baseline_equity 非法：{doc.get('baseline_equity')!r}")
    if not _finite_pos(doc.get("capital_cap_usdt")):
        raise SubaccountError(f"{p} capital_cap_usdt 非法：{doc.get('capital_cap_usdt')!r}")
    return doc


def _write_baseline(state_dir: str | os.PathLike, doc: dict) -> None:
    p = baseline_path(state_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        raise SubaccountError(f"写 {p} 失败：{type(e).__name__}: {e}") from e


def ensure_baseline(state_dir: str | os.PathLike, *, real_equity: float | None,
                    cap: float, env_baseline: float | None = None,
                    dry: bool = False, now_s: int | None = None) -> dict:
    """读回/初始化基线（首次锚定实际权益或 env 显式值）；`dry=True` 时不落盘。"""
    if not _finite_pos(cap):
        raise SubaccountError(f"capital_cap_usdt={cap!r} 必须是有限正数")
    rec = load_baseline(state_dir)
    if rec is not None:
        if abs(float(rec["capital_cap_usdt"]) - float(cap)) > 1e-9:
            raise SubaccountError(
                f"capital_cap_usdt 从落盘的 {rec['capital_cap_usdt']} 变成 {cap} ⇒ 拒绝运行"
                f"（改本金口径须人工处理 {baseline_path(state_dir)}，不许静默换口径）")
        if env_baseline is not None and abs(float(rec["baseline_equity"]) - float(env_baseline)) > 1e-9:
            raise SubaccountError(
                f"落盘 baseline_equity={rec['baseline_equity']} 与 {BASELINE_ENV}={env_baseline} 冲突"
                f" ⇒ 拒绝运行（基线锚定后不许静默改；要重锚请人工删/改 {baseline_path(state_dir)}）")
        return rec
    if env_baseline is not None:
        baseline, source = float(env_baseline), "env"
    elif _finite_pos(real_equity):
        baseline, source = float(real_equity), "anchored_real_equity"
    else:
        baseline, source = DEFAULT_BASELINE, "default_5000"
    try:
        real_anchor = float(real_equity) if real_equity is not None else None
    except (TypeError, ValueError):
        real_anchor = None
    doc = {
        "schema": SCHEMA,
        "capital_cap_usdt": float(cap),
        "baseline_equity": float(baseline),
        "anchored_real_equity": real_anchor,
        "anchored_at": time.strftime("%Y-%m-%dT%H:%M:%S",
                                     time.gmtime(now_s if now_s is not None else time.time())),
        "source": source,
    }
    if not dry:
        _write_baseline(state_dir, doc)
    return doc


def virtual_equity(real_equity: float, cap: float, baseline_equity: float) -> float:
    """`V = capital_cap + (real_equity − baseline_equity)`（纯函数）。"""
    return float(cap) + float(real_equity) - float(baseline_equity)


def virtual_day_start(day_start_real: float | None, cap: float, baseline_equity: float) -> float | None:
    """日初权益的虚拟口径：`cap + (day_start_real − baseline)`；`None` ⇒ None（不补 0）。"""
    if day_start_real is None:
        return None
    try:
        v = float(day_start_real)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return virtual_equity(v, cap, baseline_equity)


def resolve(state_dir: str | os.PathLike, *, real_equity: float | None,
            env=None, spec: dict | None = None, dry: bool = False,
            now_s: int | None = None) -> dict | None:
    """一轮的虚拟子账户解析（未配置 `capital_cap_usdt` ⇒ None = 旧口径）。

    返回 `{"enabled": True, "capital_cap_usdt", "baseline_equity", "virtual_equity",
    "real_equity", "baseline_file", "baseline_source", "title"}`；`real_equity` 不可用
    时 `virtual_equity=None`（调用方 fail-closed 停手，不猜）。
    """
    cap = parse_cap(env, spec)
    if cap is None:
        return None
    env_b = parse_env_baseline(env, spec)
    rec = ensure_baseline(state_dir, real_equity=real_equity, cap=cap,
                          env_baseline=env_b, dry=bool(dry), now_s=now_s)
    ve = None
    if real_equity is not None and _finite_pos(real_equity):
        ve = virtual_equity(float(real_equity), cap, float(rec["baseline_equity"]))
    return {
        "enabled": True,
        "capital_cap_usdt": float(cap),
        "baseline_equity": float(rec["baseline_equity"]),
        "virtual_equity": (round(ve, 8) if ve is not None else None),
        "real_equity": (round(float(real_equity), 8)
                        if (real_equity is not None and _finite_pos(real_equity)) else None),
        "baseline_file": str(baseline_path(state_dir)),
        "baseline_source": rec.get("source"),
        "title": "虚拟子账户 V = capital_cap + (real_equity − baseline_equity)",
    }


def main(argv: list[str] | None = None) -> int:
    """只读查看/重置基线（运维用）：`python -m live_crypto.subaccount --state <dir> --json`。"""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="live_crypto.subaccount",
                                 description="虚拟子账户基线（capital_baseline.json）只读查看")
    ap.add_argument("--state", required=True, help="state 目录（含 capital_baseline.json）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        rec = load_baseline(a.state)
    except SubaccountError as e:
        print(f"[subaccount] {e}", file=sys.stderr)
        return 1
    out = {"schema": 1, "ok": True, "state": str(a.state), "baseline": rec}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
    else:
        if rec is None:
            print(f"{baseline_path(a.state)} 不存在（虚拟子账户未初始化）")
        else:
            print(f"capital_cap={rec.get('capital_cap_usdt')} baseline_equity={rec.get('baseline_equity')} "
                  f"anchored_at={rec.get('anchored_at')} source={rec.get('source')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
