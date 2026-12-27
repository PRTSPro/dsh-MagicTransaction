# -*- coding: utf-8 -*-
r"""test_exchange_clock_window.py —— W56（2026-12-27）：sync_fills / fetch_exchange_truth 的
userTrades `endTime` 必须用**交易所对齐时钟** `client.now_ms()`，不是本地墙钟。

实测故障（2026-12-27 16:02 UTC 首笔真减档）：testnet 服务器比本地快 ~56.7s
（`time_sync.offset_ms=56772`），刚成交的 fill 其 `time` 领先本地墙钟 ~57s；
`tick.sync_fills` 用 `end = int(time.time()*1000)` 查 `userTrades` ⇒ 当轮漏掉这笔成交 ⇒
对账立刻报 POSITION_MISMATCH 1000PEPEUSDT + total_wallet_balance 假红（下一分钟 tick 才补上）。

| id | 断言 |
|:--|:--|
| K1 | `tick.sync_fills` 传给 `user_trades` 的 `end_ms == client.now_ms()`，`start_ms == end − days×86400000` |
| K2 | `reconcile.fetch_exchange_truth` 的 `user_trades` 窗口同样用 `client.now_ms()` |
| K3 | 没有 `now_ms()` 的旧假 client 仍可用（回退本地墙钟，不 AttributeError） |
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import reconcile as RC             # noqa: E402
from live_crypto import tick as TK                  # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


E = 1_798_387_399_970          # 交易所时钟；领先本地墙钟 ~57s 的情形


class FakeClient:
    def __init__(self, now=E, with_now=True):
        self._now = now
        self.seen: list[dict] = []
        if with_now:
            self.now_ms = lambda: self._now     # type: ignore[method-assign]

    def user_trades(self, symbol, *, start_ms=None, end_ms=None, from_id=None, limit=1000):
        self.seen.append({"symbol": symbol, "start_ms": start_ms, "end_ms": end_ms})
        return []

    # fetch_exchange_truth 需要
    def open_orders(self):
        return []

    def position_risk(self):
        return []

    def account(self):
        return {"totalWalletBalance": "1", "totalCrossWalletBalance": "1",
                "availableBalance": "1", "positions": []}


class FakeLedger:
    def recent_orders(self):
        return []

    def record_fills(self, rows):
        return len(rows)


# K1 tick.sync_fills 用 client.now_ms()
c = FakeClient(E)
TK.sync_fills(c, FakeLedger(), ["BTCUSDT"], days=1)
ok("K1 sync_fills end_ms == client.now_ms()",
   c.seen and c.seen[0]["end_ms"] == E, str(c.seen))
ok("K1b sync_fills start_ms == end − 1d",
   c.seen and c.seen[0]["start_ms"] == E - 86_400_000, str(c.seen))

# K2 reconcile.fetch_exchange_truth 用 client.now_ms()
c2 = FakeClient(E)
RC.fetch_exchange_truth(c2, symbols=["BTCUSDT"], trades_days=1)
ok("K2 fetch_exchange_truth end_ms == client.now_ms()",
   c2.seen and c2.seen[0]["end_ms"] == E, str(c2.seen))
ok("K2b fetch_exchange_truth start_ms == end − 1d",
   c2.seen and c2.seen[0]["start_ms"] == E - 86_400_000, str(c2.seen))

# K3 无 now_ms 的旧 client 仍可用（回退本地墙钟）
t0 = int(time.time() * 1000)
c3 = FakeClient(with_now=False)
TK.sync_fills(c3, FakeLedger(), ["BTCUSDT"], days=1)
end3 = c3.seen[0]["end_ms"] if c3.seen else 0
ok("K3 无 now_ms() ⇒ 回退本地墙钟（不抛异常）",
   abs(end3 - t0) < 10_000, f"end={end3} t0={t0}")

print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
sys.exit(1 if FAIL else 0)
