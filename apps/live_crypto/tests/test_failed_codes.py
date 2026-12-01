# -*- coding: utf-8 -*-
"""DEF-20261115-03 回归：下单**失败**必须带原因码，且与风控拒单分格。

## 病灶（出单实据）

2026-11-14 两轮 1000BONKUSDT 市价单被交易所 `[-4005 QTY_GREATER_THAN_MAX_QTY]` 拒，
但 `magic_rounds.jsonl` 里只有 `failed: 1` / `failed: 2`，`rejected_codes` 恒 `{}`
⇒ 标的静默永不成交、容器 health 也不红（"失败了但不知道为什么"）。
根因：`executor.execute` 的异常分支只记 `error` 文本，不记 code；轮明细也只有 `failed` 计数。

## 锁死什么（每条都能变红）

* `UmError.code` 结构化字段优先 ⇒ `-4005`；
* 只有消息字符串时，从 `[-4005 QTY_GREATER_THAN_MAX_QTY]` 里抠码；
* 无码异常 ⇒ 码为空（不编一个假的）；
* `ExecResult.summary()` 多出 `failed_codes`，且**不污染** `rejected_codes`；
* 端到端：桩 `place_order` 抛 -4005 ⇒ `execute()` 的 `failed[0]["code"] == "-4005"`；
* 轮明细落 `failed_codes {"-4005":1}` + `failed_sample`（含 symbol）。

## 负例（去掉码提取必须红）

把 `executor._exchange_code` 恒返回 `""`（或异常分支不写 `code`）⇒ 用例 F3 立刻红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_failed_codes.py`
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from live_crypto import binance_um as B  # noqa: E402
from live_crypto import executor as EX  # noqa: E402
from live_crypto import magic as M  # noqa: E402
from live_crypto import risk as R  # noqa: E402

PASS = FAIL = 0


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


class _StubClient:
    """只实现 `execute()` 真正会调到的那几个端点。"""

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
        return {"symbol": sym, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001",
             "maxQty": "10000000"},
            {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001",
             "maxQty": "100000"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ]}

    def place_order(self, **kw):
        raise B.UmError("[-4005 QTY_GREATER_THAN_MAX_QTY] 数量超过市价单上限", code=-4005)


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


def main() -> int:
    print("[1] _exchange_code：结构化码 / 消息抠码 / 无码")
    chk(EX._exchange_code(B.UmError("x", code=-4005)) == "-4005", "F1 UmError.code ⇒ '-4005'")
    chk(EX._exchange_code(B.UmError("[-4005 QTY_GREATER_THAN_MAX_QTY] x")) == "-4005",
        "F2 只有消息 ⇒ 从方括号抠出 '-4005'")
    chk(EX._exchange_code(RuntimeError("boom")) == "", "F3 无码 ⇒ ''（不编）")

    print("[2] ExecResult.summary：failed_codes 与 rejected_codes 分格")
    r = EX.ExecResult()
    r.rejected.append({"symbol": "X", "code": "DAILY_LOSS_HALT"})
    r.failed.append({"symbol": "1000BONKUSDT", "code": "-4005", "error": "x"})
    r.failed.append({"symbol": "MEMEUSDT", "code": "-4005", "error": "x"})
    s = r.summary()
    chk(s.get("failed_codes") == {"-4005": 2}, "F4 failed_codes == {'-4005': 2}", s.get("failed_codes"))
    chk(s.get("rejected_codes") == {"DAILY_LOSS_HALT": 1},
        "F5 rejected_codes 不受污染", s.get("rejected_codes"))

    print("[3] 端到端：桩 place_order 抛 -4005 ⇒ execute() 的 failed 带 code")
    tmp = Path(tempfile.mkdtemp(prefix="_failed_codes_"))
    os.environ["ADATA_STATE_DIR"] = str(tmp)
    plan = [{"action": "order", "symbol": "1000BONKUSDT", "side": "BUY",
             "notional": 100.0, "price": 0.01, "reduce_only": False}]
    res = EX.execute(plan, client=_StubClient(), ledger=_StubLedger(),
                     limits=R.RiskLimits(), utc_date="20261113", dry_run=False,
                     allowed_symbols=frozenset({"1000BONKUSDT"}), round_tag="040523")
    chk(len(res.failed) == 1, "F6 恰好 1 笔失败", len(res.failed))
    chk((res.failed[0] if res.failed else {}).get("code") == "-4005",
        "F7 failed[0]['code'] == '-4005'", res.failed[:1])
    chk(res.summary().get("failed_codes") == {"-4005": 1},
        "F8 summary.failed_codes == {'-4005': 1}", res.summary().get("failed_codes"))

    print("[4] 轮明细落盘：failed_codes + failed_sample，rejected_codes 保持空")
    out = {"strategy": "t", "exec": {"summary": res.summary(),
                                     "failed": res.failed, "rejected": []}}
    M._append_round_log(tmp, out, cur_bar_ms=0, exec_on=True, dry_run=False)
    lines = (tmp / "magic_rounds.jsonl").read_text(encoding="utf-8").strip().splitlines()
    rec = json.loads(lines[-1])
    chk(rec.get("failed_codes") == {"-4005": 1}, "F9 轮明细 failed_codes", rec.get("failed_codes"))
    chk(rec.get("rejected_codes") == {}, "F10 轮明细 rejected_codes 仍为空", rec.get("rejected_codes"))
    sample = rec.get("failed_sample") or []
    chk(bool(sample) and sample[0].get("symbol") == "1000BONKUSDT",
        "F11 failed_sample 带 symbol", sample[:1])

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
