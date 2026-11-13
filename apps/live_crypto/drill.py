# -*- coding: utf-8 -*-
r"""drill.py —— **实盘演练/探针脚本的护栏**（DEF-20261113-07）。

## 为什么需要这个模块（2026-11-13 实盘演练的两次真实事故）

演练 = 在 testnet 上下**真实小单**，用来验「下单 → 挂止损 → 撤止损 → 平仓 → 成交回填」这条链。
2026-11-13 第一次跑就崩了**两次**，而且两次都是**单已经打出去了才崩**：

| 轮次 | 崩在哪 | 后果 |
|:--|:--|:--|
| run1 | 开仓后读 `ExecResult.rejected_codes`（该属性在 `summary()` 里，不在结果对象上）⇒ `AttributeError` | 单已成交，靠 `finally` 才平掉 |
| run2 | 开仓后断言 `abs(amt-0.002) < 1e-9`（实际成交 0.0019，权重按 `stepSize` 取整） | 同上，又打一个来回 |

两轮合计多花 **0.41 USDT** 手续费+滑点，并在生产台账里留下 4 行真实订单。
**这不是省钱问题**：同样的脚本一旦跑在**有真信号**的上下文里，崩溃点会落在
"已经改了仓位、但还没写台账/没挂止损"的窗口 —— 那就是污染台账 + 裸仓。

## 三条硬规则（本模块把它们变成**机制**，不是纪律）

1. **干跑优先**：`drill_session(dry_run=True)` 时 `dispatch()` 抛 `DrillDryRun`，
   **绝不执行**发单动作；脚本必须默认干跑，真跑要显式开关。
2. **断言必须前置**：`check()` 在**任何** `dispatch()` 之后调用 ⇒ 直接抛
   `DrillPreconditionError`。想校验执行结果？用 `dispatch()` 的返回值，
   别再写"下单之后再断言下单结果"。
3. **异常退出先收尾**：`with drill_session(..., unwind=平仓并撤单)` 包住 body，
   任何异常（含 `KeyboardInterrupt` 之外的 `Exception`）都会**先调 `unwind()` 再抛原异常**；
   `unwind` 自己再抛也不会掩盖原异常（记进 `unwind_error`）。

## 用法

```python
with drill_session(dry_run=not args.execute, unwind=lambda: flatten_and_sweep(client)) as ses:
    ses.check("起点干净", lambda: not positions and not open_orders)
    ses.check("白名单含标的", lambda: sym in allowed)
    plan = executor.plan_orders(...)          # 纯计算，不发单
    ses.plan(plan)                           # 干跑时把计划打出来
    res = ses.dispatch(lambda: executor.execute(plan, ...))   # 干跑 ⇒ DrillDryRun，停在这里
    ses.note({"placed": res.placed})
```

⚠️ 本模块**只**管"别在没准备好时动真钱"，不判断演练该不该跑、跑多大 —— 那是任务书的事。
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class DrillPreconditionError(RuntimeError):
    """前置校验失败（**必须发生在任何 `dispatch()` 之前**）。"""


class DrillDryRun(RuntimeError):
    """干跑哨兵：由 `DrillSession` 自己吞掉，**不会**逃出 `with` 块。"""


class DrillSession:
    """演练会话。用 `drill_session()` 构造，别直接 new。"""

    def __init__(self, *, dry_run: bool = True,
                 unwind: Callable[[], Any] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.dry_run = bool(dry_run)
        self._unwind = unwind
        self._log = log or (lambda s: print(s, flush=True))
        self.n_dispatched = 0
        self.checks: list[str] = []
        self.unwind_done = False
        self.unwind_error: str | None = None
        self.notes: list[dict] = []

    # -- 日志 ------------------------------------------------------------------
    def note(self, payload: Any) -> None:
        """打一行结构化日志（演练的"足迹"全靠它回看）。"""
        try:
            s = json.dumps(payload, ensure_ascii=False, default=str)
        except Exception:                                       # noqa: BLE001
            s = repr(payload)
        self._log("NOTE " + s)

    def plan(self, payload: Any, *, what: str = "plan") -> None:
        """打印计划（**不发单**）。干跑时这是唯一产物。"""
        try:
            s = json.dumps(payload, ensure_ascii=False, default=str)
        except Exception:                                       # noqa: BLE001
            s = repr(payload)
        self._log(f"PLAN[{what}] " + s)

    # -- 校验 ------------------------------------------------------------------
    def check(self, name: str, fn: Callable[[], Any]) -> None:
        """前置校验。**放在任何 `dispatch()` 之前**，否则抛 `DrillPreconditionError`。"""
        if self.n_dispatched:
            raise DrillPreconditionError(
                f"断言「{name}」晚于下单（已 dispatch {self.n_dispatched} 次）—— "
                "2026-11-13 两次事故都是这么崩的：单打出去之后才断言。"
                "把校验移到 dispatch 之前，或用 dispatch 的返回值做判断。")
        ok = bool(fn())
        if not ok:
            raise DrillPreconditionError(f"前置校验不通过：{name}")
        self.checks.append(name)
        self._log(f"CHECK ok  {name}")

    # -- 执行 ------------------------------------------------------------------
    def dispatch(self, fn: Callable[[], Any], *, what: str = "execute") -> Any:
        """真正的发单动作。干跑 ⇒ 抛 `DrillDryRun`（`with` 块会吞掉，函数体终止）。"""
        if self.dry_run:
            self._log(f"DRY-RUN  跳过 [{what}]（未触碰任何写端点）")
            raise DrillDryRun(f"dry_run: {what}")
        self.n_dispatched += 1
        self._log(f"DISPATCH [{what}] #{self.n_dispatched}")
        return fn()

    # -- 收尾 ------------------------------------------------------------------
    def run_unwind(self, reason: str) -> None:
        """调用收尾回调（平仓/撤单）。**绝不抛**：错误记进 `unwind_error`。"""
        if self.unwind_done or self._unwind is None:
            return
        self.unwind_done = True
        try:
            self._log(f"UNWIND  {reason}")
            self._unwind()
        except Exception as e:                                  # noqa: BLE001
            self.unwind_error = f"{type(e).__name__}: {str(e)[:200]}"
            self._log("UNWIND-FAILED  " + self.unwind_error)

    # -- 上下文 ----------------------------------------------------------------
    def __enter__(self) -> "DrillSession":
        self._log(f"DRILL-START dry_run={self.dry_run}")
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is DrillDryRun:
            self._log("DRILL-DRY-RUN-END  （未发任何单）")
            return True                                        # 吞掉哨兵
        if exc_type is not None:
            self.run_unwind(f"异常退出：{exc_type.__name__}: {str(exc)[:160]}")
            self._log(f"DRILL-ABORT  {exc_type.__name__}")
            return False                                       # 原异常照旧抛出
        self._log(f"DRILL-END  dispatched={self.n_dispatched}")
        return False


def drill_session(*, dry_run: bool = True,
                  unwind: Callable[[], Any] | None = None,
                  log: Callable[[str], None] | None = None) -> DrillSession:
    """构造演练会话（默认**干跑**）。见模块文档三条硬规则。"""
    return DrillSession(dry_run=dry_run, unwind=unwind, log=log)
