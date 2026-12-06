# -*- coding: utf-8 -*-
"""DEF-20261115-03 回归：市价单必须受 `MARKET_LOT_SIZE` 约束（1000BONKUSDT -4005）。

acceptance ⑤ 的原话：给定 exchange_info（`LOT_SIZE.maxQty=10000000`、
`MARKET_LOT_SIZE.maxQty=100000`）与目标数量 293,493，下单前量化/校验必须判为**不可发**
（拒绝或钳到 ≤100000）；把保护去掉 ⇒ 用例必须复红。

2026-12-06 补 ⑱j~⑱o：acceptance ① 还有半句「**且不发出**、轮记录 `rejected_codes=
{"QTY_UNQUANTIZABLE":N}`」—— ⑱a~⑱i 只判了 `quantize_qty` 的返回值，判不到"有没有真发出去"。
现在把 `execute()` 端到端与轮明细也锁上，并用**变异体**（换回只看 LOT_SIZE 的旧实现）
证明它们能变红，而不是恒真。
"""
import json
import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import live_crypto.binance_um as um  # noqa: E402
import live_crypto.executor as ex  # noqa: E402
import live_crypto.magic as magic  # noqa: E402
import live_crypto.risk as risk  # noqa: E402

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


class _StubClient:
    """记录 `place_order` 调用次数 —— acceptance ① 的「**不发出**」就是靠这个数变红。"""

    def __init__(self) -> None:
        self.place_calls: list[dict] = []

    def account(self) -> dict:
        return {"totalMarginBalance": "10000", "totalWalletBalance": "10000",
                "availableBalance": "10000", "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "0"}

    def position_risk(self) -> list:
        return []

    def set_leverage(self, sym: str, lev: int) -> None:
        return None

    def set_margin_type(self, sym: str, mode: str) -> None:
        return None

    def symbol_info(self, sym: str) -> dict:
        return {**INFO, "symbol": sym}

    def place_order(self, **kw):
        self.place_calls.append(dict(kw))
        return {"orderId": 111, "status": "FILLED", "executedQty": kw.get("quantity"),
                "avgPrice": "0.01", "cumQuote": "0"}


class _StubLedger:
    def day_start_equity(self, d):
        return 10000.0

    def orders_today(self, d):
        return 0

    def record_risk(self, *a, **k):
        return None

    def record_intent(self, *a, **k):
        return True

    def record_order_result(self, *a, **k):
        return None


#: price=0.01 / notional=2000 ⇒ qty=200,000 > MARKET_LOT_SIZE.maxQty=100,000
PLAN = [{"action": "order", "symbol": "1000BONKUSDT", "side": "BUY",
         "notional": 2000.0, "price": 0.01, "reduce_only": False}]


def _run_exec(mod=None):
    """跑一遍 `execute()`；`mod` 不为 None 时替换 `quantize_qty`（变异实验用）。"""
    cli = _StubClient()
    old = ex.quantize_qty
    if mod is not None:
        ex.quantize_qty = mod
    try:
        res = ex.execute(PLAN, client=cli, ledger=_StubLedger(), limits=risk.RiskLimits(),
                         utc_date="20261206", dry_run=False,
                         allowed_symbols=frozenset({"1000BONKUSDT"}), round_tag="140000")
    finally:
        ex.quantize_qty = old
    return res, cli


def _old_quantize(qty: Decimal, symbol_info: dict, *, is_market: bool = True):
    """**变异体**：只看 `LOT_SIZE`（= 出缺陷时的旧语义）⇒ 200,000 会被判"合法"并发出去。

    用它证明 ⑱j~⑱n 不是恒真：换回旧实现时「不发出 / rejected_codes」必须复红。
    """
    lot = ex._filters(symbol_info).get("LOT_SIZE") or {}
    step = ex._dec(lot.get("stepSize") or "1")
    out = (qty / step).to_integral_value(rounding="ROUND_DOWN") * step
    return out if out > 0 else None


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

    print("=== ⑱ 端到端：`execute()` 里真的**没发出去**，且拒单进 rejected_codes ===")
    # ⚠️ summary() 对 rejected_codes / failed_codes 是「非空才写键」（executor.py:82/91）
    #    ⇒ 判"空"按缺键判，别写成 == {}（那是测试自己错）。
    tmp = Path(tempfile.mkdtemp(prefix="_market_lot_"))
    _old_state = os.environ.get("ADATA_STATE_DIR")
    os.environ["ADATA_STATE_DIR"] = str(tmp)      # 别把 margin_mode.json 写进真 state
    try:
        res, cli = _run_exec()
        _check("⑱j place_order 调用 **0 次**（acceptance ① 的「不发出」）",
               cli.place_calls == [], cli.place_calls)
        _check("⑱k 拒单码 = QTY_UNQUANTIZABLE",
               len(res.rejected) == 1 and res.rejected[0].get("code") == "QTY_UNQUANTIZABLE",
               res.rejected[:1])
        _check("⑱l summary.rejected_codes == {'QTY_UNQUANTIZABLE': 1}",
               res.summary().get("rejected_codes") == {"QTY_UNQUANTIZABLE": 1},
               res.summary().get("rejected_codes"))
        _check("⑱m failed_codes 无内容（交易所侧拒绝才进这格）",
               not res.summary().get("failed_codes"), res.summary().get("failed_codes"))

        print("=== ⑱ 轮明细（magic_rounds.jsonl 那一行）===")
        out = {"strategy": "t", "exec": {"summary": res.summary(),
                                         "failed": res.failed, "rejected": res.rejected}}
        magic._append_round_log(tmp, out, cur_bar_ms=0, exec_on=True, dry_run=False)
        rec = json.loads((tmp / "magic_rounds.jsonl").read_text(
            encoding="utf-8").strip().splitlines()[-1])
        _check("⑱n 轮明细 rejected_codes == {'QTY_UNQUANTIZABLE': 1}",
               rec.get("rejected_codes") == {"QTY_UNQUANTIZABLE": 1},
               rec.get("rejected_codes"))
        _check("⑱o 轮明细 failed_codes == {}（两格不混）",
               rec.get("failed_codes") == {}, rec.get("failed_codes"))

        print("=== ⑱ 变异：换回旧实现（只看 LOT_SIZE）⇒ 上面几条必须复红 ===")
        res2, cli2 = _run_exec(mod=_old_quantize)
        _check("⑱p 变异体下 place_order 被调用 1 次 ⇒ ⑱j 能变红（不是恒真）",
               len(cli2.place_calls) == 1, len(cli2.place_calls))
        _check("⑱q 变异体下 rejected_codes 无内容 ⇒ ⑱l/⑱n 能变红",
               not res2.summary().get("rejected_codes"),
               res2.summary().get("rejected_codes"))
    finally:
        if _old_state is None:
            os.environ.pop("ADATA_STATE_DIR", None)
        else:
            os.environ["ADATA_STATE_DIR"] = _old_state

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
