# -*- coding: utf-8 -*-
"""研究工场 · **评价器协议**（两条赛道共用一套 RD-Agent 骨架）。

## 为什么要有这个文件（2026-12-04 老板令）

老板：「我希望你用的是我们原本从 IDH 那里移植来的骨架，然后做持续的专门优化」
「它用的 LLM API 不是 OpenCode，是我发的本地 API」。
IDH = RD-Agent 骨架 ⇒ 仓内正本 = `rd_loop.py`；时序栈原先跑的是另一套轻量 driver
（`ts/ts_native_driver.py` + OpenCode CLI）。本文件把**评价/判据/场景/面板切分**从骨架里
抽成协议，让 `rd_loop` 同一套 Trace/propose/plan/code/run/feedback 跑两条赛道：

| 协议方法 | 横截面（xs，缺省） | 时序（ts） |
|:--|:--|:--|
| `scenario_block(loop)` | `rd_loop.scenario()` 原文 | `TASK_TMPL_TS_NOTOOLS`（缺省，本地 API 无工具）/ `TASK_TMPL_TS`（有工具，OpenCode 回退）；都保留 MECHANISM/HYPOTHESIS/内存纪律 |
| `contract(loop)` | `NL.CONTRACT` | ts 的 `calculate_factor(panel)` 契约 |
| `prepare(loop)` | 不做事（面板由 main 传） | 切 dev 面板、写 `dev_panel.parquet` |
| `run(loop,...)->Experiment` | rd_loop 原有评价块（**未动**） | `ts_core_eval` + 四门（dev 段） |
| `feedback(loop,...)->Feedback` | rd_loop 原有判词块（**未动**） | `TASK_TMPL` 式四段反馈（含机制/源码/硬约束） |
| `oos(loop)->dict` | `eval_core` OOS 段（**未动**） | 全窗口 + `ts_gate` 四门 |
| `dup_check(loop, s)` | `dedup.cross_section_corr ≥ 0.90` | sha 相同 + 逐标的信号相关（**只报不判**） |

## 🔴 冻结口径（老板 2026-12-04「xs 读数一变就算失败」）

`XsEvaluator` 的每个方法都只是**把原来内联在 `rd_loop` 里的调用原样转发**（同一函数、同一
kwargs、同一返回对象），不做任何重写。`rd_loop` 侧对 xs 保留原代码路径（新增分支只在
`evaluator == "ts"` 时进入），因此 **xs 行为逐位不变**；判据 = `tests/test_rd_loop.py` 133 例
+ 门禁 F14/F17 + `tests/test_evaluator_xs_identity.py`（对拍：适配层结果 == 直调结果）。
"""
from __future__ import annotations

from typing import Any


class Evaluator:
    """评价器协议（鸭子类型；不强制继承，但建议继承以拿到默认实现）。"""

    kind = "base"

    # ---- 场景/契约（进 prompt 的文本） ----
    def scenario_block(self, loop) -> str:                 # noqa: D401
        raise NotImplementedError

    def contract(self, loop) -> str:
        raise NotImplementedError

    def fields_text(self, loop) -> str:
        raise NotImplementedError

    # ---- 面板 ----
    def prepare(self, loop) -> None:
        """建 loop 之前的一次性准备（ts：切 dev 面板）。缺省什么都不做。"""

    # ---- 评价 ----
    def run(self, loop, hyp, task, code: str, idx: int, path) -> Any:
        raise NotImplementedError

    def feedback(self, loop, hyp, exps) -> Any:
        raise NotImplementedError

    def oos(self, loop) -> dict:
        raise NotImplementedError

    def dup_check(self, loop, scores) -> tuple[str, float | None]:
        raise NotImplementedError


class XsEvaluator(Evaluator):
    """横截面评价器 —— **纯转发**，逐位保持 2026-12-04 之前的行为。

    每个方法都只调用 `rd_loop` 原来调用的那个函数（同参数、同返回），
    供 `--evaluator xs`（缺省）与身份对拍测试使用；真正的横截面实现仍在 `rd_loop` 原路径里。
    """

    kind = "xs"

    def scenario_block(self, loop) -> str:
        import rd_loop as R
        return R.scenario(loop.side, loop.objective)

    def contract(self, loop) -> str:
        import narrow_loop as NL
        return NL.CONTRACT_SHORT if loop.side == "short" else NL.CONTRACT

    def fields_text(self, loop) -> str:
        import narrow_loop as NL
        import rd_loop as R
        return NL.FIELDS if loop.legacy_gates else R.FIELDS_CARD

    def run(self, loop, hyp, task, code: str, idx: int, path):
        raise RuntimeError("xs 评价走 rd_loop 原路径（不经协议转发，保证逐位不变）")

    def feedback(self, loop, hyp, exps):
        raise RuntimeError("xs 判词走 rd_loop 原路径（不经协议转发，保证逐位不变）")

    def oos(self, loop) -> dict:
        raise RuntimeError("xs OOS 走 rd_loop 原路径（不经协议转发，保证逐位不变）")

    def dup_check(self, loop, scores) -> tuple[str, float | None]:
        import dedup
        return loop._dup_check_xs(scores)


_TS = None


def make_evaluator(kind: str = "xs"):
    """工厂：`xs`（缺省，逐位不变）或 `ts`（时序，走 ts_core_eval/ts_gate）。"""
    k = (kind or "xs").strip().lower()
    if k in ("xs", "cross", "cross_section"):
        return XsEvaluator()
    if k in ("ts", "time_series", "timeseries"):
        global _TS
        if _TS is None:
            import sys
            from pathlib import Path
            here = Path(__file__).resolve().parent
            sys.path.insert(0, str(here / "ts"))
            from ts_evaluator import TsEvaluator
            _TS = TsEvaluator
        return _TS()
    raise ValueError(f"evaluator 只能是 xs 或 ts，得到 {kind!r}")


def kinds() -> tuple[str, ...]:
    return ("xs", "ts")
