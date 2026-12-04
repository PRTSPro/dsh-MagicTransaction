# -*- coding: utf-8 -*-
"""终验「不评超时半成品」回归（2026-12-04）。

## 为什么需要这条回归

第二批（`ts-20261204-081141`）R1 超时（2400s），但 agent 已经把 `factor_r1.py` 写到盘上；
旧 `ts_verify.eval_all` 直接 `glob("factor_r*.py")` ⇒ 半成品被评进 `verdicts.jsonl`，
「淘汰 6」里混了 1 个从未跑完的轮次。老板 2026-12-04：「终验不许评超时半成品」。

修法（`ts_verify.select_factors`）：读 `round_status.jsonl`，**只评 `completed` 轮**；
其余（timeout/failed/duplicate/duplicate_stop/账里没有该轮）落 `partials.jsonl`，不计判档。
旧 run 没有 `round_status.jsonl`（如 11-23）⇒ 评测全部 factor（向后兼容，历史读数不变）。

## 判据（纯函数级，不读面板、不烧 LLM）

- P1 有账本：只评 completed 轮；超时轮进 partial
- P2 账里没有该轮的 factor 也进 partial（`no_status`）
- P3 duplicate / duplicate_stop 一律 partial
- P4 旧 run（无 round_status.jsonl）⇒ 评测全部、无 partial
- P5 坏行不炸（跳过该行，其余照读）

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_verify_partial.py`
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TS = HERE.parent / "ts"
sys.path.insert(0, str(TS))
sys.path.insert(0, str(HERE.parent))

import ts_verify as V  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


def mk_run(td: str, status: list[dict] | None, factors: list[int]) -> Path:
    run = Path(td) / "run"
    run.mkdir()
    for n in factors:
        (run / f"factor_r{n}.py").write_text(
            f"MECHANISM = 'm{n}'\ndef calculate_factor(panel):\n    return panel['$close']\n",
            encoding="utf-8")
    if status is not None:
        (run / "round_status.jsonl").write_text(
            "\n".join(json.dumps(s, ensure_ascii=False) for s in status) + "\n", encoding="utf-8")
    return run


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with tempfile.TemporaryDirectory() as td:
        # P1/P2：r1 超时、r2/r3 completed、r4 账里没有
        run = mk_run(td, [
            {"round": 1, "status": "timeout", "ok": False, "elapsed_s": 2401.6},
            {"round": 2, "status": "completed", "ok": True, "elapsed_s": 10},
            {"round": 3, "status": "completed", "ok": True, "elapsed_s": 10},
        ], factors=[1, 2, 3, 4])
        to_eval, partials, note = V.select_factors(run)
        names = [p.name for p in to_eval]
        pnames = {p["factor"]: p["status"] for p in partials}
        chk("P1 只评 completed 轮", names == ["factor_r2.py", "factor_r3.py"], str(names))
        chk("P1 超时轮进 partial", pnames.get("factor_r1.py") == "timeout", str(pnames))
        chk("P2 账里没有该轮 ⇒ no_status", pnames.get("factor_r4.py") == "no_status", str(pnames))
        chk("P4 partial 带原因", all(p.get("reasons") for p in partials))
        chk("P1 口径说明带过滤信息", "round_status" in note and "partial" in note, note)

    with tempfile.TemporaryDirectory() as td:
        # P3：duplicate / duplicate_stop
        run = mk_run(td, [
            {"round": 1, "status": "duplicate", "ok": False},
            {"round": 2, "status": "duplicate_stop", "ok": False},
            {"round": 3, "status": "completed", "ok": True},
        ], factors=[1, 2, 3])
        to_eval, partials, _ = V.select_factors(run)
        chk("P3 duplicate 一律 partial",
            [p.name for p in to_eval] == ["factor_r3.py"] and len(partials) == 2,
            f"eval={[p.name for p in to_eval]} partial={len(partials)}")

    with tempfile.TemporaryDirectory() as td:
        # P4：旧 run（无账本）⇒ 全评、无 partial（历史读数不变）
        run = mk_run(td, None, factors=[1, 2])
        to_eval, partials, note = V.select_factors(run)
        chk("P4 旧 run 全评 + 无 partial",
            len(to_eval) == 2 and partials == [] and "向后兼容" in note, note)

    with tempfile.TemporaryDirectory() as td:
        # P5：坏行不炸
        run = Path(td) / "run"
        run.mkdir()
        (run / "factor_r1.py").write_text("x=1\n", encoding="utf-8")
        (run / "round_status.jsonl").write_text(
            '{"round": 1, "status": "completed"}\nnot-a-json\n{"round": 2}\n', encoding="utf-8")
        to_eval, partials, _ = V.select_factors(run)
        chk("P5 坏行不炸", [p.name for p in to_eval] == ["factor_r1.py"], str([p.name for p in to_eval]))

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED  ' + str(FAILS)}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
