# -*- coding: utf-8 -*-
r"""test_funding_rescan.py —— 资金费同步「游标越过晚到行 ⇒ 永久漏账」的回归（2026-12-12，H5 根因）。

跑法：`%PY% apps\live_crypto\tests\test_funding_rescan.py`（rc=0 全绿）

## 这条回归钉的是什么（实测现场）

容器 `adata-momo` 的对账 `total_wallet_balance` delta = **+1.0664**（容差 0.20）⇒ H5 恒红、容器
unhealthy 28 小时。逐条对差（台账 vs 交易所 `/fapi/v1/income`）：**18 个结算时刻里 9 个全缺/部分捕获**，
合计漏 **18 条 / 1.03887809 USDT**。其中 `2026-12-12T00:00` 交易所 4 条、台账只 2 条 ——
**同一结算时刻部分捕获**，说明「结算瞬间就查过一次、部分行还没可见，游标已推进」⇒ 晚到的行
（`time` = 结算时刻，早于游标）永远取不回来。

## 三个用例

| # | 造什么现场 | 期望 |
|:--|:--|:--|
| R1 | 游标已越过结算时刻，而某行 `time` = 结算时刻（晚到） | `sync_funding` 请求窗口**必须覆盖**该行 ⇒ 入账 1 条 |
| R2 | 同一行被重扫（第二次调用） | 幂等：`record_funding` 去重 ⇒ 不重复入账 |
| R3 | 旧口径复算（`start = cursor`） | 断言这条**会漏** ⇒ 证明 R1 不是恒真（能变红） |

⚠️ 不联网、不碰生产台账：client/ledger 都是假的。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import tick  # noqa: E402

PASS = 0
FAIL = 0


def chk(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


SETTLE_MS = 1_800_000_000_000          # 结算时刻（假）
NOW1_MS = SETTLE_MS + 5 * 60_000       # 第一次同步：结算后 5 分钟（行还不可见）
NOW2_MS = SETTLE_MS + 30 * 60_000      # 第二次同步：行已可见


class _LateClient:
    """结算行在第一次同步时**还不可见**，第二次起才可见（模拟交易所可见性延迟）。"""

    def __init__(self):
        self.calls: list[dict] = []

    def income(self, *, symbol=None, income_type=None, start_ms=None, end_ms=None, **kw):
        self.calls.append({"start_ms": start_ms, "end_ms": end_ms, "type": income_type})
        visible = (end_ms or 0) >= NOW2_MS
        if not visible:
            return []
        if (start_ms or 0) > SETTLE_MS:
            return []                  # 窗口起点晚于结算时刻 ⇒ 交易所不会返回这条（真实行为）
        return [{"symbol": "ACTUSDT", "incomeType": "FUNDING_FEE", "income": "-0.01204662",
                 "tranId": 1824716066747434630, "time": SETTLE_MS, "asset": "USDT"}]


class _FakeLedger:
    """按 (symbol, tran_id) 去重，模拟 `ledger.record_funding` 的幂等口径。"""

    def __init__(self):
        self.seen: set = set()
        self.rows: list[dict] = []

    def record_funding(self, rows):
        added = 0
        for r in rows:
            k = (r.get("symbol"), str(r.get("tranId")))
            if k in self.seen:
                continue
            self.seen.add(k)
            self.rows.append(r)
            added += 1
        return added

    def funding_total(self):
        return sum(float(r.get("income") or 0) for r in self.rows)


def main() -> int:
    print("=== 资金费重扫回归（H5 根因，2026-12-12）===")
    with tempfile.TemporaryDirectory(prefix="funding_rescan_") as td:
        st = Path(td)
        cli = _LateClient()
        led = _FakeLedger()

        # 第一次同步：行不可见 ⇒ 0 条，但游标会推进到 NOW1（旧逻辑的病灶就在这一步之后）
        out1 = tick.sync_funding(cli, led, st, now_ms=NOW1_MS, force=True)
        chk("R0 首次同步（行不可见）⇒ ok 且 0 条", out1.get("ok") is True and out1.get("added") == 0,
            repr(out1))
        cur = (st / tick.FUNDING_CURSOR_FILE).read_text(encoding="utf-8").strip()
        chk("R0b 游标已推进到 NOW1（复现病灶前提）", cur == str(NOW1_MS), cur)

        # 第二次同步：行可见，但它的 time(=SETTLE) **早于游标**
        out2 = tick.sync_funding(cli, led, st, now_ms=NOW2_MS, force=True)
        call2 = cli.calls[-1]
        chk("R1 请求窗口覆盖结算时刻（晚到行能取回）",
            int(call2["start_ms"]) <= SETTLE_MS,
            f"start_ms={call2['start_ms']} settle={SETTLE_MS}")
        chk("R1b 晚到行已入账 1 条", out2.get("added") == 1 and len(led.rows) == 1, repr(out2))

        # 第三次同步：重扫同一行 ⇒ 幂等
        out3 = tick.sync_funding(cli, led, st, now_ms=NOW2_MS + 60_000, force=True)
        chk("R2 重扫幂等（不重复入账）", out3.get("added") == 0 and len(led.rows) == 1, repr(out3))

        # R3 旧口径复算：start = 游标 ⇒ 这条必然漏（证明 R1 能变红）
        old_start = int(cur)
        old_rows = [] if old_start > SETTLE_MS else ["x"]
        chk("R3 旧口径（start=游标）会漏这条 ⇒ 本回归不是恒真",
            old_rows == [], f"old_start={old_start} settle={SETTLE_MS}")

    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
