# -*- coding: utf-8 -*-
"""DEF-20261115-03 回归：市价单必须受 `MARKET_LOT_SIZE` 约束（1000BONKUSDT -4005）。

acceptance ⑤ 的原话：给定 exchange_info（`LOT_SIZE.maxQty=10000000`、
`MARKET_LOT_SIZE.maxQty=100000`）与目标数量 293,493，下单前量化/校验必须判为**不可发**
（拒绝或钳到 ≤100000）；把保护去掉 ⇒ 用例必须复红。
"""
import sys
from decimal import Decimal
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import live_crypto.binance_um as um  # noqa: E402
import live_crypto.executor as ex  # noqa: E402

PASS = FAIL = 0


def _check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


# 与 1000BONKUSDT 实测同形：LOT_SIZE 很宽，MARKET_LOT_SIZE 卡 100,000
INFO = {
    "symbol": "1000BONKUSDT",
    "filters": [
        {"filterType": "LOT_SIZE", "minQty": "1", "maxQty": "10000000", "stepSize": "1"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "1", "maxQty": "100000", "stepSize": "1"},
    ],
}


def main() -> int:
    print("=== ⑱ 市价单受 MARKET_LOT_SIZE 约束（DEF-20261115-03）===")
    q = ex.quantize_qty(Decimal("293493"), INFO)
    _check("⑱a 293,493 张（出单现场数）⇒ **不可发**（None，而不是发出去被 -4005 拒）", q is None, repr(q))
    q2 = ex.quantize_qty(Decimal("100000"), INFO)
    _check("⑱b 恰等于 MARKET maxQty ⇒ 可发且值不变", q2 == Decimal("100000"), repr(q2))
    q3 = ex.quantize_qty(Decimal("100001"), INFO)
    _check("⑱c 超一个 step ⇒ 不可发", q3 is None, repr(q3))
    q4 = ex.quantize_qty(Decimal("293493"), INFO, is_market=False)
    _check("⑱d 对照（限价语义 is_market=False）⇒ 只看 LOT_SIZE，293,493 合法 —— "
           "证明区别就在市价这条过滤器上", q4 == Decimal("293493"), repr(q4))
    q5 = ex.quantize_qty(Decimal("0.5"), INFO)
    _check("⑱e 低于 minQty ⇒ 不可发（不许因新逻辑把 min 校验弄丢）", q5 is None, repr(q5))

    print("=== ⑱ 前置校验同样要看得见（check_order_filters is_market）===")
    probs = um.check_order_filters(INFO, qty=Decimal("293493"), is_market=True)
    _check("⑱f 校验结果非空且点名 MARKET_LOT_SIZE",
           bool(probs) and any("MARKET_LOT_SIZE" in p for p in probs), repr(probs))
    probs_ok = um.check_order_filters(INFO, qty=Decimal("100000"), is_market=True)
    _check("⑱g 合法数量 ⇒ 无问题", probs_ok == [], repr(probs_ok))

    print("=== ⑱ 符号级：MEMEUSDT 同形（acceptance ③ 的另一只）===")
    info2 = {"symbol": "MEMEUSDT", "filters": [
        {"filterType": "LOT_SIZE", "minQty": "1", "maxQty": "10000000", "stepSize": "1"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "1", "maxQty": "100000", "stepSize": "1"}]}
    _check("⑱h MEMEUSDT 293,493 ⇒ 不可发", ex.quantize_qty(Decimal("293493"), info2) is None)

    print("=== ⑱ 静态：守卫必须在 quantize_qty 里（谁删掉 ⇒ 这条红）===")
    src = Path(ex.__file__).read_text(encoding="utf-8")
    _check("⑱i quantize_qty 里出现 MARKET_LOT_SIZE 与 maxQty 越界返回 None",
           "MARKET_LOT_SIZE" in src and "out > mx" in src, "守卫不见了")

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
