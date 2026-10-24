# -*- coding: utf-8 -*-
r"""test_order_qty.py —— 下单数量的**类型契约**回归（2026-10-24 实测事故的护栏）。

跑法：`%PY% apps\live_crypto\tests\test_order_qty.py`

## 事故（这条测试就是为了让它再也不能发生）

2026-10-24 14:15 UTC 引擎买入 `NEARUSDT` 521 张（入场侧 `qty` 是 `Decimal`，下单成功）。
之后每根 5m bar 都判定 `expiry` 到期该平 —— 但**平仓单连续被拒 8 小时**：

    UmConfigError: 参数 521.0 是 float：价格/数量请用 Decimal 或 str（避免二进制浮点误差）

根因：**出场侧的 `qty` 是从台账读回来的**（DuckDB `REAL` ⇒ Python `float`），
而 `UmClient.place_order` 的参数校验**拒绝 float**。入场正常、出场全废 —— 仓位平不掉。

## 判据取向

`_order_placed` 是**唯一的下单出口**，它必须自己把数量规整成 `Decimal`；
改回"原样透传" ⇒ 本文件必红（三个用例分别覆盖 float / str / Decimal 三种入参）。
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.intraday import _order_placed  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _Resp:
    def to_dict(self):
        return {"order": {"orderId": 1, "status": "FILLED"}}


class _FakeClient:
    """记录 place_order 收到的 quantity **原始对象**（不转字符串，才能验类型）。"""

    def __init__(self):
        self.seen = []

    def place_order(self, *, symbol, side, order_type, new_client_order_id,
                    quantity, reduce_only=None):
        # 模拟真实 UmClient 的 fail-closed 校验
        if not isinstance(quantity, (Decimal, str)):
            raise TypeError(f"UmConfigError: 参数 {quantity} 是 float：价格/数量请用 Decimal 或 str")
        self.seen.append(quantity)
        return _Resp()


def main() -> int:
    print("=== 下单数量类型契约（float 必须被规整成 Decimal）===")

    # ① **事故现场**：台账读回的 float（521.0）—— 这条以前会抛 UmConfigError
    c = _FakeClient()
    try:
        _order_placed(c, symbol="NEARUSDT", side="SELL", qty=521.0, cid="x1",
                      reduce_only=True)
        got = c.seen[-1]
        check("float 入参不再被拒", True)
        check("float 被转成 Decimal", isinstance(got, Decimal), f"实际 {type(got)}")
        check("float 转 Decimal 不丢精度", got == Decimal("521"), f"实际 {got}")
    except Exception as e:                                        # noqa: BLE001
        check("float 入参不再被拒", False, f"{type(e).__name__}: {e}")

    # ② 带小数的 float（价格类量级）
    c = _FakeClient()
    try:
        _order_placed(c, symbol="BTCUSDT", side="SELL", qty=0.0007, cid="x2", reduce_only=True)
        got = c.seen[-1]
        check("小数 float 转 Decimal（str 中转不引入二进制误差）",
              isinstance(got, Decimal) and got == Decimal("0.0007"), f"实际 {got}")
    except Exception as e:                                        # noqa: BLE001
        check("小数 float 转 Decimal", False, f"{type(e).__name__}: {e}")

    # ③ Decimal 原样透传（入场侧的正常路径，不能被改坏）
    c = _FakeClient()
    _order_placed(c, symbol="NEARUSDT", side="BUY", qty=Decimal("521"), cid="i1")
    check("Decimal 原样透传", c.seen[-1] == Decimal("521") and isinstance(c.seen[-1], Decimal))

    # ④ str 也不该被二次包装（UmClient 接受 str）
    c = _FakeClient()
    _order_placed(c, symbol="NEARUSDT", side="BUY", qty="521", cid="i2")
    check("str 入参保持可用", isinstance(c.seen[-1], (Decimal, str)))

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
