# -*- coding: utf-8 -*-
r"""P7「权重自洽」对 **`target_weight` 策略**的判定（2026-11-04，magicr5 上实盘前置）。

跑法：`%PY% apps\live_crypto\tests\test_preflight_p7_target_weight.py`（离线，秒级）

## 病灶

`mode=target_weight` 的策略 `load_spec()` 里 `layers={}`（只有 `layer_event` 分支产 layers），
旧实现 `if not legs: return _unknown("策略没有 layers 声明，判不了")` ⇒ `deploy-strategy`
只认 `TRADABLE` ⇒ **这类策略永远部署不上去**，而"每单都被 Rejected"的检测对它等于不存在。
修法：无 layers 时**用最近一轮实际目标**（`magic_rounds.jsonl` 的 `targets_full` 最大 |w|）
走同一个判定；拿不到目标 ⇒ 仍 `unknown`（不假装判过）。

## 判据（四例，全部能变红）

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 | target_weight + 实际目标 0.1855 ≤ 可表达 1.0 ⇒ **ok** | 把"用实际目标"那段删掉 ⇒ 退回 unknown ⇒ T1 红 |
| T2 | target_weight + 实际目标 1.5 > 可表达 1.0 ⇒ **blocked**（不是 ok、也不是 unknown） | 把比较写成 `>=`/删掉 ⇒ T2 红 |
| T3 | target_weight + **拿不到** magic_rounds ⇒ 仍 **unknown**（不许假装判过） | 把 `return None` 改成返回 0.0 ⇒ T3 红 |
| T4 | **layer_event**（有 layers）⇒ 仍按 layers 判（老路径没被改坏） | 让新分支抢走 layers 路径 ⇒ T4 红 |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                           # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))

from live_crypto import preflight as PF                         # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def run_case(spec: dict, targets: dict | None) -> dict:
    """把 `load_spec` 换成给定 spec、把状态目录指到临时目录，跑真函数。"""
    import live_crypto.intraday as IN

    tmp = Path(tempfile.mkdtemp(prefix="_p7_"))
    if targets is not None:
        (tmp / "magic_rounds.jsonl").write_text(
            json.dumps({"ts": "2026-11-04T11:00:00", "targets_full": targets},
                       ensure_ascii=False) + "\n", encoding="utf-8")
    old_env = {k: os.environ.get(k) for k in
               ("ADATA_STATE_DIR", "ADATA_RISK_PROFILE", "BINANCE_ENV", "ADATA_RISK_EQUITY_CAP",
                "ADATA_RISK_MAX_NOTIONAL", "ADATA_RISK_MAX_LEVERAGE", "ADATA_RISK_MAX_GROSS")}
    old_load = IN.load_spec
    try:
        os.environ.update({"ADATA_STATE_DIR": str(tmp), "ADATA_RISK_PROFILE": "intraday",
                           "BINANCE_ENV": "testnet", "ADATA_RISK_EQUITY_CAP": "4444",
                           "ADATA_RISK_MAX_NOTIONAL": "4444", "ADATA_RISK_MAX_LEVERAGE": "3",
                           "ADATA_RISK_MAX_GROSS": "3.0"})
        IN.load_spec = lambda *a, **k: spec                       # noqa: ARG005
        return PF.check_strategy_vs_limits()
    finally:
        IN.load_spec = old_load
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    print("=" * 78)
    print("P7 权重自洽 · target_weight 策略回归")
    print("=" * 78)
    tw_spec = {"name": "t_r5_like", "mode": "target_weight", "layers": {}, "params": {}}
    le_spec = {"name": "t_r1b_like", "mode": "layer_event",
               "layers": {"majors": {"weight": 0.3, "lev": 2.0}},
               "params": {"majors_cap": 1}}

    print("\n== T1 target_weight + 实际目标 0.1855 ⇒ ok ==")
    r1 = run_case(tw_spec, {"STXUSDT": -0.1855455, "BTCUSDT": 0.0})
    ok("T1 state=ok", r1.get("state") == "ok", r1)
    ok("T1 明细写明来源（实际目标）", "实际目标" in str(r1.get("detail")), str(r1.get("detail"))[:160])

    print("\n== T2 target_weight + 实际目标 1.5 > 可表达 1.0 ⇒ blocked ==")
    r2 = run_case(tw_spec, {"BIGUSDT": 1.5})
    ok("T2 state=blocked", r2.get("state") == "blocked", r2)
    ok("T2 点名 R_NOTIONAL 会被拒", "R_NOTIONAL" in str(r2.get("detail")), str(r2.get("detail"))[:200])

    print("\n== T3 target_weight + 拿不到 magic_rounds ⇒ unknown（不假装判过）==")
    r3 = run_case(tw_spec, None)
    ok("T3 state=unknown", r3.get("state") == "unknown", r3)

    print("\n== T4 layer_event（有 layers）⇒ 老路径不变 ==")
    r4 = run_case(le_spec, {"BTCUSDT": 0.0})
    ok("T4 state=ok（0.3 ≤ 可表达 1.0）", r4.get("state") == "ok", r4)
    ok("T4 明细写 layers 声明", "layers 声明" in str(r4.get("detail")), str(r4.get("detail"))[:160])

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
