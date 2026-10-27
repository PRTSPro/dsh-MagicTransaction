# -*- coding: utf-8 -*-
r"""test_release.py —— `live_core.release`（发布判断）的回归。

跑法：`%PY% apps\live_crypto\tests\test_release.py`

## 判据取向

发布判断最容易犯的错是**把 advisory 当 blocking**（数据面差 ≠ 代码不能发）
和**把 unknown 当 ready**（跳过测试还说能发）。每条用例钉一个语义：

| 用例 | 造的局面 | 要求 |
|:--|:--|:--|
| A | 干净 + 测试绿 + 门禁绿 + 发布件齐 | `ready` |
| B | 工作树脏 | `blocked` 且点名 R1 |
| C | 缺发布件 | `blocked` 且点名 R5 |
| D | 数据面 advisory 警告 | **仍 `ready`**（数据差不拦发布） |
| E | 跳过测试 | `unknown`，**不是 ready** |
| F | tag 形状 | `<短sha>-<YYYYMMDD>` |
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import release as R  # noqa: E402

PASS = FAIL = 0


def chk(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def patch(**over) -> dict:
    """替换会 shell/网络出去的检查，返回原函数表。"""
    orig = {}
    for k, v in over.items():
        orig[k] = getattr(R, k)
        setattr(R, k, v)
    return orig


def restore(orig: dict) -> None:
    for k, v in orig.items():
        setattr(R, k, v)


OK_TESTS = lambda *, skip: {"id": "R2 快档测试", "state": "ok", "detail": "PASS 14/14"}  # noqa: E731
OK_GATE = lambda: {"id": "R3 加密门禁", "state": "ok", "detail": "✓ PASS"}  # noqa: E731
OK_DATA = lambda: {"id": "R4 数据面", "state": "advisory_ok", "detail": "100%"}  # noqa: E731
WARN_DATA = lambda: {"id": "R4 数据面", "state": "advisory_warn", "detail": "90%"}  # noqa: E731
CLEAN_GIT = lambda: {"sha": "abc1234", "dirty": False, "dirty_files": [],  # noqa: E731
                     "ahead_of_origin": 0, "head_subject": "x"}
DIRTY_GIT = lambda: {"sha": "abc1234", "dirty": True,  # noqa: E731
                     "dirty_files": ["apps/live_crypto/magic.py"], "ahead_of_origin": 0,
                     "head_subject": "x"}
OK_ART = lambda: {"id": "R5 发布件", "state": "ok", "detail": "2 个"}  # noqa: E731
MISS_ART = lambda: {"id": "R5 发布件", "state": "blocked", "detail": "缺 compose.yml"}  # noqa: E731


def test_ready():
    print("=== A 全绿 ⇒ ready ===")
    o = patch(git_info=CLEAN_GIT, check_tests=OK_TESTS, check_gate=OK_GATE,
              check_data=OK_DATA, check_artifacts=OK_ART)
    try:
        res = R.release()
    finally:
        restore(o)
    chk("A1 结论 ready", res["verdict"], "ready")
    chk("A2 无阻塞项", res["blockers"], [])
    chk("A3 给出三条命令", sorted(res["commands"]), ["build", "deploy", "rollback"])


def test_dirty_tree_blocks():
    print("=== B 工作树脏 ⇒ blocked（点名 R1）===")
    o = patch(git_info=DIRTY_GIT, check_tests=OK_TESTS, check_gate=OK_GATE,
              check_data=OK_DATA, check_artifacts=OK_ART)
    try:
        res = R.release()
    finally:
        restore(o)
    chk("B1 结论 blocked", res["verdict"], "blocked")
    chk("B2 点名 R1", [b["id"] for b in res["blockers"]], ["R1 工作树干净"])


def test_missing_artifact_blocks():
    print("=== C 缺发布件 ⇒ blocked（点名 R5）===")
    o = patch(git_info=CLEAN_GIT, check_tests=OK_TESTS, check_gate=OK_GATE,
              check_data=OK_DATA, check_artifacts=MISS_ART)
    try:
        res = R.release()
    finally:
        restore(o)
    chk("C1 结论 blocked", res["verdict"], "blocked")
    chk("C2 点名 R5", [b["id"] for b in res["blockers"]], ["R5 发布件"])


def test_advisory_does_not_block():
    print("=== D 数据面警告 ⇒ 仍 ready（advisory ≠ blocking）===")
    o = patch(git_info=CLEAN_GIT, check_tests=OK_TESTS, check_gate=OK_GATE,
              check_data=WARN_DATA, check_artifacts=OK_ART)
    try:
        res = R.release()
    finally:
        restore(o)
    chk("D1 结论仍 ready", res["verdict"], "ready")
    chk("D2 警告留在清单里", any(c["state"] == "advisory_warn" for c in res["checks"]), True)


def test_skip_tests_is_unknown():
    print("=== E 跳过测试 ⇒ unknown（不许说 ready）===")
    o = patch(git_info=CLEAN_GIT, check_gate=OK_GATE, check_data=OK_DATA,
              check_artifacts=OK_ART)
    try:
        res = R.release(skip_tests=True)
    finally:
        restore(o)
    chk("E1 结论 unknown", res["verdict"], "unknown")
    chk("E2 点名 R2", [u["id"] for u in res["unknown"]], ["R2 快档测试"])


def test_image_check_is_blocking():
    print("=== G 镜像检查：开了就得算数（blocking）===")
    o = patch(git_info=CLEAN_GIT, check_tests=OK_TESTS, check_gate=OK_GATE,
              check_data=OK_DATA, check_artifacts=OK_ART,
              check_image=lambda tag, **k: {"id": "R6 镜像内跑用例", "state": "blocked",
                                            "detail": "镜像里 15/1 红"})
    try:
        res = R.release(with_image=True)
        res_off = R.release(with_image=False)
    finally:
        restore(o)
    chk("G1 镜像红 ⇒ 整体 blocked", res["verdict"], "blocked")
    chk("G2 点名 R6", [b["id"] for b in res["blockers"]], ["R6 镜像内跑用例"])
    chk("G3 不开 --with-image 时不做镜像检查", res_off["verdict"], "ready")


def test_tag_shape():
    print("=== F tag 形状 ===")
    from datetime import datetime

    t = R.image_tag("abc1234", when=datetime(2026, 10, 28))
    chk("F1 `<sha>-<YYYYMMDD>`", t, "abc1234-20261028")
    chk("F2 sha 缺失也不崩", R.image_tag(None, when=datetime(2026, 1, 2)), "unknown-20260102")


def main() -> int:
    test_ready()
    test_dirty_tree_blocks()
    test_missing_artifact_blocks()
    test_advisory_does_not_block()
    test_image_check_is_blocking()
    test_skip_tests_is_unknown()
    test_tag_shape()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
