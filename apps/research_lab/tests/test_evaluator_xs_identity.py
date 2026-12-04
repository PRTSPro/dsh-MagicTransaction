# -*- coding: utf-8 -*-
"""xs 评价器「身份对拍」：协议层必须与 2026-12-04 之前的原函数**逐字一致**。

## 为什么需要

老板 2026-12-04：「`rd_loop.py` 是横截面 P0 入口：缺省 xs 读数一变就算失败」。
`evaluator.py` 只是把横截面的**场景/契约/字段表**包了一层（真正评价仍走 `rd_loop` 原路径），
所以身份判据就是：**协议层返回的字符串与直接调原函数一字不差**。

（行为级判据在 `tests/test_rd_loop.py` **133 例** + `test_rd_default_entry.py` 11 例 + 门禁 F14/F17；
真跑一遍同 run 对比需要真实 LLM，本单不跑批 ⇒ 列在交付的「未验证」里。）

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_evaluator_xs_identity.py`
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import evaluator as EV  # noqa: E402
import narrow_loop as NL  # noqa: E402
import rd_loop as R  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


class FakeLoop:
    side = "long"
    objective = "mix"
    legacy_gates = False
    template = "ls"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ev = EV.make_evaluator("xs")
    lp = FakeLoop()

    chk("工厂缺省 = xs", ev.kind == "xs" and EV.make_evaluator().kind == "xs")
    chk("场景块与 scenario() 逐字一致",
        ev.scenario_block(lp) == R.scenario(lp.side, lp.objective))
    chk("契约与 NL.CONTRACT 逐字一致", ev.contract(lp) == NL.CONTRACT)
    chk("字段表（评分卡口径）与 FIELDS_CARD 逐字一致", ev.fields_text(lp) == R.FIELDS_CARD)
    lp.legacy_gates = True
    chk("字段表（legacy 口径）与 NL.FIELDS 逐字一致", ev.fields_text(lp) == NL.FIELDS)
    lp.side = "short"
    lp.legacy_gates = False
    chk("空头契约与 NL.CONTRACT_SHORT 逐字一致", ev.contract(lp) == NL.CONTRACT_SHORT)

    try:
        EV.make_evaluator("nope")
        chk("非法 evaluator 必须报错", False)
    except ValueError:
        chk("非法 evaluator 必须报错", True)

    evt = EV.make_evaluator("ts")
    chk("ts 评价器可实例化且 kind=ts", evt.kind == "ts")

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED  ' + str(FAILS)}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
