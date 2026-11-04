# -*- coding: utf-8 -*-
r"""test_local_equity_baseline.py —— 本地权益推导的**基线口径**回归（DEF-20261103-22 ①）。

跑法：`%PY% apps\live_crypto\tests\test_local_equity_baseline.py`

## 这张单钉的两件事

| # | 判据 | 变红方式 |
|:--|:--|:--|
| ① | `local_equity()` 的基线是**最早**那条快照的 wallet（不是最近） | 把 `led.first_equity()` 改回 `led.last_equity()` ⇒ L1/L3 红 |
| ② | `available` 必须减掉**保证金占用** | 把 `margin_used=` 参数删掉 ⇒ L2/L4 红 |

## 事故形态（2026-11-04 实测，容器内只读）

`最近钱包 5160.2879 + 净流水 136.8210 = 5297.1089` —— 与对账报的 `local` **一位不差**，
而正确值（最早 5000.0 + 136.8210）= 5136.8210。⇒ 三条权益异常被 inflate 6.8 倍、符号都翻
（账本登记的缺口是"本地**少** 19.17"）。注释当时写的是"最早"，代码却调 `last_equity()`
（`ORDER BY ts DESC`）——典型的"注释说 A、代码做 B"。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import intraday as I          # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class FakeLedger:
    """最小台账替身：只暴露 `local_equity()` 真正用到的三个方法。

    故意让**最早**与**最近**的钱包差得很远（5000 vs 6000）+ 流水已知：
    这样基线取错会立刻在数值上暴露，而不是被"两边差不多"掩盖。

    ⚠️ 还会记下 `wallet_flows()` 收到的 `since_ts`：`local_equity()` 必须**只累计基线之后**
    的流水（基线钱包已含基线之前的一切），这条用 `last_since_ts` 钉住。
    """

    def __init__(self, *, first: dict | None, last: dict | None,
                 flows: dict | None = None) -> None:
        self._first = first
        self._last = last
        self.last_since_ts: str | None = "__never_called__"
        #: ⚠️ `funding` / `transfers` 都是**交易所原值**（`+`=收/入账，`−`=付/出账），
        #:    见 `wallet_from_flows` docstring。这里 +2.0 / +30.0 ⇒ 钱包应当**变大**。
        self._flows = flows or {"realized_pnl": 100.0, "commission": 10.0, "funding": 2.0,
                                "transfers": 30.0, "n_fills": 3}

    def wallet_flows(self, **kw) -> dict:
        self.last_since_ts = kw.get("since_ts")
        return dict(self._flows)

    def first_equity(self) -> dict | None:
        return self._first

    def last_equity(self) -> dict | None:
        return self._last


FIRST = {"ts": "2026-10-24T07:05:28", "wallet": 5000.0, "equity": 5000.0, "margin_used": 0.0}
LAST = {"ts": "2026-11-04T06:50:47", "wallet": 6000.0, "equity": 6030.0, "margin_used": 300.0}
#: 持仓：1 张，标记价 110 / 开仓价 100 ⇒ 未实现 +10
POS = [{"symbol": "BTCUSDT", "positionAmt": 1.0, "entryPrice": 100.0, "markPrice": 110.0}]

print("=== ① 基线必须是**最早**快照（不是最近）===")
_led = FakeLedger(first=FIRST, last=LAST)
eq = I.local_equity(_led, [])
# 正确：5000 + (100 − 10 + 2 资金费 + 30 转账) = 5122；错误（取最近）：6000 + 122 = 6122
ok("L1 基线取最早 ⇒ wallet 5122（取最近会得 6122）",
   abs(float(eq["total_wallet_balance"]) - 5122.0) < 1e-9,
   f"got={eq['total_wallet_balance']}（6122 意味着又用了 last_equity）")
ok("L1b 明确不是 6122（反向钉子：基线取错）",
   abs(float(eq["total_wallet_balance"]) - 6122.0) > 1.0,
   f"got={eq['total_wallet_balance']}")
ok("L1c 明确不是 5092（反向钉子：漏掉转账 +30）",
   abs(float(eq["total_wallet_balance"]) - 5092.0) > 1e-6,
   f"got={eq['total_wallet_balance']}")
ok("L1d 明确不是 5118（反向钉子：资金费写成「减」）",
   abs(float(eq["total_wallet_balance"]) - 5118.0) > 1e-6,
   f"got={eq['total_wallet_balance']}")
ok("L1e 流水必须套基线窗口（since_ts == 最早快照的 ts）",
   _led.last_since_ts == FIRST["ts"], f"since_ts={_led.last_since_ts!r}")

print("=== ② available 必须减掉保证金占用 ===")
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST), POS)
# equity = 5122 + unrealized(1×10) = 5132；available = 5132 − margin_used(300) = 4832
ok("L2 total_margin_balance = 5122 + 10 = 5132",
   abs(float(eq["total_margin_balance"]) - 5132.0) < 1e-9, f"got={eq['total_margin_balance']}")
ok("L2a available = 5132 − 300（保证金占用）= 4832",
   abs(float(eq["available_balance"]) - 4832.0) < 1e-9,
   f"got={eq['available_balance']}（=5132 说明又没传 margin_used）")
ok("L2b 本地一侧带 equity_basis=ledger 标记（不与交易所读数自比自）",
   eq.get("equity_basis") == "ledger", f"got={eq.get('equity_basis')}")

print("=== ③ 边界：无快照 / 读失败 ===")
eq = I.local_equity(FakeLedger(first=None, last=None), [])
ok("L3 完全没有快照 ⇒ 基线 0（只算流水：100−10+2+30 = 122）",
   abs(float(eq["total_wallet_balance"]) - 122.0) < 1e-9, f"got={eq['total_wallet_balance']}")
ok("L3a 无快照 ⇒ margin_used 按 0（available == equity）",
   abs(float(eq["available_balance"]) - float(eq["total_margin_balance"])) < 1e-9,
   f"got={eq['available_balance']} / {eq['total_margin_balance']}")


class BoomLedger(FakeLedger):
    def first_equity(self):
        raise RuntimeError("db down")

    def last_equity(self):
        raise RuntimeError("db down")


eq = I.local_equity(BoomLedger(first=None, last=None), [])
ok("L4 台账读失败 ⇒ 不抛，基线 0（诚实读数，由对账判红）",
   abs(float(eq["total_wallet_balance"]) - 122.0) < 1e-9, f"got={eq['total_wallet_balance']}")

print("=== ④ 亏损方向也要对（不是「少加就完事」）===")
neg = {"realized_pnl": -200.0, "commission": 10.0, "funding": 0.0, "n_fills": 2}
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST, flows=neg), [])
ok("L5 亏 200 手续费 10 ⇒ 5000 − 210 = 4790",
   abs(float(eq["total_wallet_balance"]) - 4790.0) < 1e-9, f"got={eq['total_wallet_balance']}")

print("=== ⑤ 资金费符号（DEF-20261104-05 ①，交易所原值口径）===")
#: 真实数：2026-10-24~11-04 的 FUNDING_FEE 合计 = **+1.80286348**（收）
recv = {"realized_pnl": 100.0, "commission": 10.0, "funding": 1.80286348, "n_fills": 3}
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST, flows=recv), [])
want = 5000.0 + 100.0 - 10.0 + 1.80286348
ok("L6 收到资金费 ⇒ 钱包**变大**（5000+100−10+1.80286348）",
   abs(float(eq["total_wallet_balance"]) - want) < 1e-9,
   f"got={eq['total_wallet_balance']} want={want}")
ok("L6a 反向钉子：不得等于「减资金费」的旧式值",
   abs(float(eq["total_wallet_balance"]) - (5000.0 + 100.0 - 10.0 - 1.80286348)) > 1e-6,
   f"got={eq['total_wallet_balance']}")
paid = {"realized_pnl": 0.0, "commission": 0.0, "funding": -0.5, "n_fills": 1}
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST, flows=paid), [])
ok("L6b 付出资金费 ⇒ 钱包**变小**（5000 − 0.5）",
   abs(float(eq["total_wallet_balance"]) - 4999.5) < 1e-9, f"got={eq['total_wallet_balance']}")

print("=== ⑥ 转账符号（DEF-20261104-05 ③：testnet 资金重置 / 主网充值提现）===")
#: 真实数：基线之后的 TRANSFER = **+20.87609282**（币安模拟盘"资金重置拉回 5000"那笔）
inflow = {"realized_pnl": 0.0, "commission": 0.0, "funding": 0.0,
          "transfers": 20.87609282, "n_fills": 0}
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST, flows=inflow), [])
ok("L7 入账（充值/重置拉回）⇒ 钱包**变大**（5000 + 20.87609282）",
   abs(float(eq["total_wallet_balance"]) - 5020.87609282) < 1e-9,
   f"got={eq['total_wallet_balance']}")
ok("L7a 反向钉子：有转账没记账 ⇒ 对不上（≠ 5000）",
   abs(float(I.local_equity(FakeLedger(first=FIRST, last=LAST,
                                      flows={**inflow, "transfers": 0.0}), [])
           ["total_wallet_balance"]) - 5020.87609282) > 1e-6,
   "漏记转账时应当差 20.87609282")
outflow = {"realized_pnl": 0.0, "commission": 0.0, "funding": 0.0,
           "transfers": -100.0, "n_fills": 0}
eq = I.local_equity(FakeLedger(first=FIRST, last=LAST, flows=outflow), [])
ok("L8 出账（提现）⇒ 钱包**变小**（5000 − 100）",
   abs(float(eq["total_wallet_balance"]) - 4900.0) < 1e-9, f"got={eq['total_wallet_balance']}")

print(f"=== {PASS} PASS / {FAIL} FAIL ===")
sys.exit(1 if FAIL else 0)
