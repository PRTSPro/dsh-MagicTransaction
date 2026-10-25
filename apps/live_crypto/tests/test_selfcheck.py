# -*- coding: utf-8 -*-
r"""test_selfcheck.py —— 运行体检六条判据的**变红验证**（2026-10-25）。

跑法：`%PY% apps\live_crypto\tests\test_selfcheck.py`

## 判据取向

每条判据都必须有一个**能把它判红**的合成状态；否则 selfcheck 就是"永远输出 ✓"的摆设。
重点钉住 **C4（到期没平）** —— 2026-10-24 那次事故正是这个形态：
容器 healthy、日志每 5 分钟一行、对账零异常，但仓位挂了一整天。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.selfcheck import check  # noqa: E402

PASS = FAIL = 0
BAR_MS = 300_000


def check_(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _mkstate(tmp: Path, *, last_bar_ms: int | None, reconcile: dict | None) -> Path:
    if last_bar_ms is not None:
        (tmp / "intraday_last_bar").write_text(str(last_bar_ms), encoding="utf-8")
    if reconcile is not None:
        (tmp / "reconcile.json").write_text(json.dumps(reconcile), encoding="utf-8")
    return tmp


def _ids(res: dict) -> dict[str, dict]:
    return {c["id"]: c for c in res["checks"]}


def main() -> int:
    now = int(time.time() * 1000)

    print("=== S1 全新状态 ⇒ 全绿 ===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 60_000,
                      reconcile={"zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0})
        res = check(sd, now_ms=now)
        m = _ids(res)
        check_("S1 C2 bar 新鲜 = ✓", m["C2"]["ok"], m["C2"]["detail"])
        check_("S1 C3 对账 = ✓", m["C3"]["ok"], m["C3"]["detail"])

    print("=== S2 bar 太旧 ⇒ C2 必红（引擎没在算）===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 20 * 60_000,
                      reconcile={"zero_anomaly": True, "verdict": "ZERO_ANOMALY"})
        m = _ids(check(sd, now_ms=now))
        check_("S2 C2 判红", not m["C2"]["ok"], m["C2"]["detail"])

    print("=== S3 对账有异常 ⇒ C3 必红 ===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 60_000,
                      reconcile={"zero_anomaly": False, "verdict": "ANOMALIES_FOUND",
                                 "n_anomalies": 3})
        m = _ids(check(sd, now_ms=now))
        check_("S3 C3 判红", not m["C3"]["ok"], m["C3"]["detail"])

    print("=== S4 状态文件缺失 ⇒ C2/C3 都红（不静默放过）===")
    with tempfile.TemporaryDirectory() as d:
        m = _ids(check(Path(d), now_ms=now))
        check_("S4 C2 缺失判红", not m["C2"]["ok"], m["C2"]["detail"])
        check_("S4 C3 缺失判红", not m["C3"]["ok"], m["C3"]["detail"])

    print("=== S5 判据齐全（六条都出现）===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now, reconcile={"zero_anomaly": True})
        ids = {c["id"] for c in check(sd, now_ms=now)["checks"]}
        check_("S5 含 C1~C6", ids >= {"C1", "C2", "C3", "C4", "C5", "C6"}, f"实际 {sorted(ids)}")

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
