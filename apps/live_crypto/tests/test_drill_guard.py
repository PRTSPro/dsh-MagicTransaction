# -*- coding: utf-8 -*-
r"""test_drill_guard.py —— 演练脚本的三条护栏必须**由机制保证**（DEF-20261113-07）。

跑法：`%PY% apps\live_crypto\tests\test_drill_guard.py`

## 病例（2026-11-13 实盘演练，两次真事故）

| 轮次 | 崩在哪 | 后果 |
|:--|:--|:--|
| run1 | 开仓**之后**读 `ExecResult.rejected_codes`（属性在 `summary()` 里）⇒ `AttributeError` | 单已成交，靠 `finally` 才平掉 |
| run2 | 开仓**之后**断言 `abs(amt-0.002) < 1e-9`（实际 0.0019，权重按 stepSize 取整） | 又打一个来回 |

两轮合计多花 0.41 USDT，并在生产台账留下 4 行真实订单。⇒ 本文件把三条规则变成可测机制：

1. 干跑优先：`dry_run=True` 时 `dispatch()` 抛 `DrillDryRun`，**绝不执行**发单动作；
2. 断言必须前置：任何 `dispatch()` 之后调 `check()` ⇒ `DrillPreconditionError`；
3. 异常退出先收尾：异常时**先**调 `unwind()` **再**抛原异常；`unwind` 自己抛也不掩盖原异常。

## 判据取向（改宽/改松会红）

| 用例 | 把哪条改松会红 |
|:--|:--|
| `2 干跑绝不执行 fn` | 让 `dispatch()` 在 dry_run 下照常调 fn ⇒ 红 |
| `3 干跑哨兵不逃出 with` | `__exit__` 不吞 `DrillDryRun` ⇒ 红 |
| `5 下单后断言必抛` | 去掉 `n_dispatched` 检查 ⇒ 红（这正是 run1/run2 的形态） |
| `6 异常先收尾再抛` | `__exit__` 不调 unwind ⇒ 红 |
| `7 unwind 自己炸也不掩盖原异常` | `unwind` 的异常盖住原异常 ⇒ 红 |
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))

from live_crypto.drill import (                            # noqa: E402
    DrillDryRun, DrillPreconditionError, drill_session)

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


LOGS: list[str] = []          # 收集日志，顺带验证"足迹可回看"


def main() -> int:
    print("== 演练护栏：干跑 / 断言前置 / 异常先收尾 ==")
    global LOGS
    LOGS = []
    log = LOGS.append

    # ---- 1 前置校验通过 + 记录
    with drill_session(dry_run=False, unwind=None, log=log) as ses:
        ses.check("起点干净", lambda: True)
        ses.note({"sym": "BTCUSDT"})
    ok("1 前置校验通过后记进 ses.checks", ses.checks == ["起点干净"], ses.checks)
    ok("1 note 落进日志", any(x.startswith("NOTE ") for x in LOGS), LOGS[-3:])

    # ---- 2 干跑：dispatch 绝不执行 fn
    called: list[int] = []
    with drill_session(dry_run=True, log=log) as ses:
        ses.check("ok", lambda: True)
        ses.dispatch(lambda: called.append(1), what="execute")
    ok("2 干跑：fn 一次都没调", called == [], called)
    ok("2 干跑：n_dispatched == 0", ses.n_dispatched == 0, ses.n_dispatched)
    ok("2 干跑：日志里有 DRY-RUN 标记", any("DRY-RUN" in x for x in LOGS), LOGS[-4:])

    # ---- 3 干跑哨兵不逃出 with（上面的 with 没抛异常就是证据），且可捕获
    try:
        with drill_session(dry_run=True, log=log) as ses:
            ses.dispatch(lambda: called.append(2))
        escaped = False
    except DrillDryRun:
        escaped = True
    ok("3 DrillDryRun 被 with 吞掉（不逃出）", escaped is False, escaped)

    # ---- 4 真跑：dispatch 执行并返回结果
    with drill_session(dry_run=False, log=log) as ses:
        r = ses.dispatch(lambda: {"placed": 1}, what="execute")
    ok("4 真跑：返回值透传", r == {"placed": 1}, r)
    ok("4 真跑：n_dispatched == 1", ses.n_dispatched == 1, ses.n_dispatched)

    # ---- 5 下单之后断言 ⇒ 必须抛（run1/run2 的形态）
    err = None
    try:
        with drill_session(dry_run=False, log=log) as ses:
            ses.dispatch(lambda: None, what="execute")
            ses.check("成交后断言数量", lambda: False)      # ← 这一步必须炸
    except DrillPreconditionError as e:
        err = e
    ok("5 下单后断言 ⇒ DrillPreconditionError", err is not None, err)
    ok("5 报错信息点名了原因", err is not None and "晚于下单" in str(err), str(err))

    # ---- 6 异常退出：先 unwind 再抛原异常
    seq: list[str] = []

    def _unwind() -> None:
        seq.append("unwind")

    try:
        with drill_session(dry_run=False, unwind=_unwind, log=log) as ses:
            seq.append("dispatch")
            ses.dispatch(lambda: None, what="execute")
            seq.append("boom")
            raise RuntimeError("中途炸了")
    except RuntimeError as e:
        ok("6 原异常照旧抛出", "中途炸了" in str(e), e)
    ok("6 unwind 只调一次且发生在异常之后", seq == ["dispatch", "boom", "unwind"], seq)
    ok("6 ses.unwind_done == True", ses.unwind_done is True, ses.unwind_done)

    # ---- 7 unwind 自己抛也不掩盖原异常
    def _bad_unwind() -> None:
        raise ValueError("平仓也失败了")

    try:
        with drill_session(dry_run=False, unwind=_bad_unwind, log=log) as ses:
            raise RuntimeError("主异常")
    except RuntimeError as e:
        ok("7 原异常仍是主异常（没被 ValueError 盖住）", str(e) == "主异常", e)
    ok("7 unwind 的错误被记下来", ses.unwind_error is not None
       and "平仓也失败了" in ses.unwind_error, ses.unwind_error)

    # ---- 8 前置校验失败 ⇒ 抛且不发单
    called3: list[int] = []
    err2 = None
    try:
        with drill_session(dry_run=False, log=log) as ses:
            ses.check("白名单含标的", lambda: False)
            ses.dispatch(lambda: called3.append(1))
    except DrillPreconditionError as e:
        err2 = e
    ok("8 校验不过 ⇒ DrillPreconditionError", err2 is not None, err2)
    ok("8 校验不过 ⇒ 一个单都没发", called3 == [], called3)

    # ---- 9 正常退出不调 unwind（演练自己会平干净）
    seq2: list[str] = []
    with drill_session(dry_run=False, unwind=lambda: seq2.append("u"), log=log) as ses:
        ses.dispatch(lambda: None, what="execute")
    ok("9 正常退出不调 unwind", seq2 == [], seq2)

    print(f"\n== 结果：{PASS} PASS / {FAIL} FAIL ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
