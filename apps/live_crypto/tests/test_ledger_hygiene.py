# -*- coding: utf-8 -*-
r"""test_ledger_hygiene.py —— 台账**只记事实**（DEF-20261031-10 / -15 / -16 的台账侧回归）。

跑法：`%PY% apps\live_crypto\tests\test_ledger_hygiene.py`

## 钉的五件事

| # | 判据 | 变红方式（把哪行改回去） |
|:--|:--|:--|
| ① | EXEC=off / dry_run 一轮后 `intraday_positions` **行数不变** | 删掉 `open_event` 开头的 `if not self.event_is_real(rec)` 分支 ⇒ L1/L2 红 |
| ② | dry_run 一轮后**台账任何表**行数不变（无真实单号 ⇒ 零写入） | 同上 + 删掉 `record_run` 的 `_summary_is_dry` 判断 ⇒ L3 红 |
| ③ | EXEC=on 正常写入不变（不许把好路径一起关掉） | `event_is_real` 恒 False ⇒ L4 红 |
| ④ | `positions.margin` 非 0（缺省按 `|amt|×entry/lev` 推导） | 改回 `float(p.get("margin") or 0)` ⇒ L5 红 |
| ⑤ | `orders.signal_px` 记下**计划价**、不被成交均价覆盖 | 删掉 `COALESCE(..., signal_px, price)` ⇒ L6 红 |
| ⑥ | 累计资金费可统计（`funding` 表 + `wallet_flows`） | 删掉 `record_funding` 的入库 ⇒ L7/L8 红 |
| ⑦ | 历史脏行**只识别不删改**（台账是事实） | 让 `identify_synthetic_events` 执行 DELETE ⇒ L9 红 |

## 为什么「安全态零写入」必须钉在台账侧

原实现在 `intraday.py` 的 `if exec_on and not dry_run` **之外**调 `open_event`
⇒ 安全态每轮各多 1 行 `open`（入场价用 bar 收盘价）⇒ ① 假 PnL 污染统计；
② 占位压制真实开仓；③ EXEC 打开后对假仓产生**假出场**并永久 `-2022` 重试。
把判据放在台账这一侧，**将来任何新调用方**都污染不了事实仓。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb                                          # noqa: E402

from live_crypto import account as A                   # noqa: E402
from live_crypto import ledger as L                    # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def eq(name: str, got: object, want: object) -> None:
    ok(name, got == want, f"got={got!r} want={want!r}")


def _led() -> tuple[L.Ledger, Path]:
    d = Path(tempfile.mkdtemp())
    led = L.Ledger(d / "ledger.duckdb")
    led.stats()                    # 先把 DDL 建出来（空库读不出来）
    return led, d


def _counts(db: Path) -> dict:
    con = duckdb.connect(str(db), read_only=True)
    try:
        out = {}
        for t in ("orders", "fills", "positions", "equity", "risk_events", "reconcile",
                  "runs", "intraday_positions", "funding"):
            try:
                out[t] = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
            except Exception:                              # noqa: BLE001
                out[t] = -1
        return out
    finally:
        con.close()


def _ev(**kw) -> dict:
    """一条事件仓记录（与 `intraday.py` 构造的键全同）。"""
    rec = {"event_id": kw.pop("event_id", "2026-11-01T00:00:00|BTCUSDT|majors"),
           "symbol": "BTCUSDT", "layer": "majors", "entry_px": 110000.0, "qty": 0.05,
           "notional": 5500.0, "leverage": 5.0, "stop_px": 109000.0, "arm_px": 111000.0,
           "trail_px": 0.01, "entry_bar_ms": 1_792_732_500_000,
           "planned_exit_ms": 1_792_732_800_000, "hold_bars": 6,
           "meta": {"px_source": "bar.close(dry)"}}
    rec.update(kw)
    return rec


def t_safety_zero_write() -> None:
    print("\n== ① 安全态零写入：EXEC=off / dry_run 不许往事实仓写行 ==")
    old = os.environ.get("ADATA_CRYPTO_EXEC")

    # L1 EXEC=off：演练记录（无真实单号）⇒ intraday_positions 不变
    os.environ["ADATA_CRYPTO_EXEC"] = "off"
    try:
        led, d = _led()
        before = _counts(d / "ledger.duckdb")
        wrote = led.open_event(_ev())
        after = _counts(d / "ledger.duckdb")
        eq("L1 EXEC=off ⇒ open_event 不落事实仓（返回 False）", wrote, False)
        eq("L1 intraday_positions 行数不变", after["intraday_positions"],
           before["intraday_positions"])
        ok("L1 演练留痕落在 dry_events.jsonl（不是台账表）",
           (d / "dry_events.jsonl").exists(), list(d.iterdir()))

        # L3 dry_run 一轮：台账**任何表**行数都不变（含 runs / equity / positions）
        led.record_run(date="2026-11-01", strategy="s", verdict="OK",
                       summary={"dry_run": True, "exec_on": False}, seconds=1.0)
        led.snapshot_account(equity=1000, wallet=1000, available=900, unrealized=0,
                             margin_used=0, positions=[], dry=True)
        led.open_event(_ev(event_id="e2"))
        after2 = _counts(d / "ledger.duckdb")
        eq("L3 dry_run 一轮 ⇒ 台账所有表行数不变", after2, before)
    finally:
        if old is None:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        else:
            os.environ["ADATA_CRYPTO_EXEC"] = old

    # L2 EXEC=on 但记录里没有真实单号（dry 分支）⇒ 仍不许写事实仓
    os.environ["ADATA_CRYPTO_EXEC"] = "on"
    try:
        led, d = _led()
        before = _counts(d / "ledger.duckdb")
        eq("L2 EXEC=on 但无 entry_order_id ⇒ 不落事实仓", led.open_event(_ev()), False)
        eq("L2 intraday_positions 行数不变",
           _counts(d / "ledger.duckdb")["intraday_positions"], before["intraday_positions"])

        # L4 回归：EXEC=on + 有真实单号 ⇒ 正常写入（不许把好路径一起关掉）
        led.record_intent("cid-x", "BTCUSDT", "BUY", 0.05, signal_px=110000.0)
        led.record_order_result("cid-x", 999001, "FILLED", {}, price=110050.0,
                                px_source="fill")
        wrote = led.open_event(_ev(event_id="real", entry_order_id=999001,
                                   meta={"px_source": "fill"}))
        eq("L4 EXEC=on + 真实单号 ⇒ 真的写入", wrote, True)
        eq("L4 intraday_positions 多 1 行", _counts(d / "ledger.duckdb")["intraday_positions"],
           before["intraday_positions"] + 1)
        eq("L4 重复 event_id 幂等 ⇒ 不重复插", led.open_event(
            _ev(event_id="real", entry_order_id=999001)), False)

        # ④ 历史脏行识别：只识别、不删改
        dirty = led.identify_synthetic_events()
        ok("L9 能识别出疑似演练行（真行不算脏）", dirty["synthetic_events"] == 0,
           dirty["events"])
        led.open_event(_ev(event_id="dirty-legacy"))     # 无单号 ⇒ 被拒，仓里不会多
        eq("L9 台账行数没被 identify_synthetic_events 改过",
           _counts(d / "ledger.duckdb")["intraday_positions"], before["intraday_positions"] + 1)
    finally:
        if old is None:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        else:
            os.environ["ADATA_CRYPTO_EXEC"] = old


def t_columns() -> None:
    print("\n== ② 台账留痕：margin 非 0 / signal_px 不被覆盖 ==")
    old = os.environ.get("ADATA_CRYPTO_EXEC")
    os.environ["ADATA_CRYPTO_EXEC"] = "on"
    try:
        led, d = _led()

        # L5 positions.margin：调用方不传 margin（magic 的真实形态）⇒ 按**交易所同口径**推导。
        #
        # 🔴 **2026-11-05 口径改了**（DEF-20261103-23）：旧实现（本条原来钉的）
        #    = `|amt|×entry/lev` = **开仓锁定量**，而交易所账户级的
        #    `totalPositionInitialMargin` = `Σ|notional|/lev`（**按标记价**，实测
        #    2307×0.3443008/3 = 264.77 vs 交易所 276.30）⇒ 两者结构上恒不等，
        #    `Σ positions.margin` 永远对不上 `equity.margin_used`。
        #    ⇒ 现在 `margin` 走标记价档（本夹具无 `notional` ⇒ `|amt|×mark/lev`），
        #      旧口径**没丢**，落在 `margin_entry` 列（复盘/回测对照要用）。
        #    变红方式：把 `ledger.margin_of_position()` 的 notional/mark 两档删掉、
        #    退回 entry 档 ⇒ 本条 L5 立刻报 1100 ≠ 1101。
        led.snapshot_account(
            equity=10000, wallet=9950, available=8000, unrealized=50, margin_used=1101,
            positions=[{"symbol": "BTCUSDT", "amt": 0.05, "entry_price": 110000,
                        "mark_price": 110100, "leverage": 5}])
        con = duckdb.connect(str(d / "ledger.duckdb"), read_only=True)
        try:
            m, basis, m_entry = con.execute(
                "SELECT margin, margin_basis, margin_entry FROM positions").fetchone()
        finally:
            con.close()
        ok("L5 positions.margin = |amt|×mark/lev（交易所同口径 1101）",
           abs(float(m) - 1101.0) < 1e-6, m)
        ok("L5 口径标记落在 margin_basis（mark_over_lev，不许静默）",
           str(basis) == "mark_over_lev", basis)
        ok("L5 旧口径（开仓锁定量 1100）保留在 margin_entry",
           abs(float(m_entry) - 1100.0) < 1e-6, m_entry)
        ok("L5 账户级占用 == Σ 持仓行 ⇒ 聚合判据绿（1101 vs 1101）",
           L.margin_aggregate_judge(1101.0, [{"amt": 0.05, "entry_price": 110000,
                                              "mark_price": 110100, "leverage": 5}])["ok"],
           L.margin_aggregate_judge(1101.0, [{"amt": 0.05, "entry_price": 110000,
                                              "mark_price": 110100, "leverage": 5}]))

        # L6 signal_px：计划价先落，成交均价后到 ⇒ 计划价必须留在 signal_px
        led.record_intent("cid-p", "BTCUSDT", "BUY", 0.05, price=110000.0)
        led.record_order_result("cid-p", 111, "FILLED", {}, price=110080.0, px_source="fill")
        rows = {r["client_order_id"]: r for r in led.recent_orders()}
        ok("L6 signal_px 记下计划价 110000", abs(float(rows["cid-p"]["signal_px"]) - 110000.0)
           < 1e-9, rows["cid-p"])
        ok("L6 price 是成交均价 110080（两者不混）",
           abs(float(rows["cid-p"]["price"]) - 110080.0) < 1e-9, rows["cid-p"])
        # 逐笔反推滑点：+7.27bp
        slip_bp = (float(rows["cid-p"]["price"]) / float(rows["cid-p"]["signal_px"]) - 1) * 1e4
        ok("L6 可由 signal_px 逐笔反推滑点（+7.27bp）", abs(slip_bp - 7.2727) < 0.01, slip_bp)

        # 显式 signal_px 优先（调用方自己知道计划价时不必依赖 price 兜底）
        led.record_intent("cid-q", "ETHUSDT", "SELL", 1.0)
        led.record_order_result("cid-q", 222, "FILLED", {}, price=4001.0, signal_px=4000.0)
        rows = {r["client_order_id"]: r for r in led.recent_orders()}
        eq("L6 显式 signal_px 生效", float(rows["cid-q"]["signal_px"]), 4000.0)

        # ⑥ 资金费
        n = led.record_funding([
            {"symbol": "BTCUSDT", "income": "-1.25", "incomeType": "FUNDING_FEE",
             "asset": "USDT", "tranId": 7001, "time_iso": "2026-11-01T00:00:00"},
            {"symbol": "BTCUSDT", "income": "-1.25", "incomeType": "FUNDING_FEE",
             "asset": "USDT", "tranId": 7001, "time_iso": "2026-11-01T00:00:00"},   # 重复
            {"symbol": "BTCUSDT", "income": "-0.40", "incomeType": "FUNDING_FEE",
             "asset": "USDT", "tranId": 7002, "time_iso": "2026-11-01T08:00:00"},
            {"symbol": "BTCUSDT", "income": "-5.50", "incomeType": "COMMISSION",
             "asset": "USDT", "tranId": 7003, "time_iso": "2026-11-01T08:00:01"},   # 非资金费
        ])
        eq("L7 资金费按 tranId 去重后新增 2 条", n, 2)
        ok("L7 累计资金费 = −1.65（COMMISSION 不混进来）",
           abs(led.funding_total() - (-1.65)) < 1e-9, led.funding_total())
        ok("L7 逐标的资金费可查", abs(led.funding_total(symbol="BTCUSDT") - (-1.65)) < 1e-9,
           led.funding_total(symbol="BTCUSDT"))

        # ⑧ wallet_flows → 本地推导权益（对账"本地一侧"）
        led.record_fills([{"trade_id": 5001, "order_id": 111, "symbol": "BTCUSDT",
                           "side": "SELL", "price": 110080.0, "qty": 0.05,
                           "quote_qty": 5504.0, "fee": 5.5, "realized_pnl": 30.0,
                           "is_maker": False, "ts": "2026-11-01T00:10:00"}])
        flows = led.wallet_flows()
        ok("L8 wallet_flows 汇总本地流水（已实现 30 / 手续费 5.5 / 资金费 −1.65）",
           abs(flows["realized_pnl"] - 30.0) < 1e-9 and abs(flows["commission"] - 5.5) < 1e-9
           and abs(flows["funding"] - (-1.65)) < 1e-9, flows)
        wallet = A.wallet_from_flows(baseline=10000.0, realized_pnl=flows["realized_pnl"],
                                     commission=flows["commission"], funding=flows["funding"])
        # 🔴 2026-11-04 修正（DEF-20261104-05 ①）：**旧的断言方向是经济反的**。
        #    旧断言 = `10000+30−5.5+1.65 = 10026.15`，即"资金费 −1.65（付出）⇒ 钱包 +1.65"。
        #    而 `funding.amount` 的口径是**交易所原值**（`record_funding` 存 `income` 字段，
        #    `+`=收 / `−`=付；`funding_total` docstring 同此）⇒ **付出应当让钱包变小**。
        #    交易所闭式核对（2026-11-04，真实数据）：
        #      5000 + 21.82645549(转账) + 151.74715305(已实现) − 15.08860965(手续费)
        #           + 1.80286348(资金费) = 5160.28786237 = 交易所 totalWalletBalance（差 3e-7）
        #    ⇒ 公式是 `+ funding`。旧断言把 `− funding` 这个 bug 钉死了，故一并改：
        #      正确值 = 10000 + 30 − 5.5 + (−1.65) = **10022.85**
        ok("L8 本地推导钱包 = 10000+30−5.5+(−1.65)=10022.85（资金费付出 ⇒ 钱包变小）",
           abs(wallet - 10022.85) < 1e-9, wallet)
        snap = A.local_equity_snapshot(wallet=wallet, unrealized=0.0)
        eq("L8 本地权益带 equity_basis=ledger 标记", snap["equity_basis"], "ledger")
        ok("L8 本地权益不含交易所 camelCase 字段（独立来源）",
           not any(k in snap for k in ("totalWalletBalance", "totalMarginBalance")), snap.keys())
        ok("L8 unrealized_from_positions 用标记价算浮盈",
           abs(A.unrealized_from_positions(
               [{"qty": 0.05, "mark_price": 110100, "entry_price": 110000}]) - 5.0) < 1e-9)

        # ⑥b 🔴 时间戳必须来自交易所的 `time`（毫秒）（2026-11-04 修，DEF-20261104-05 ②）
        #     Binance `/fapi/v1/income` 只给 `time`（毫秒），旧实现只认 `time_iso`/`ts`
        #     ⇒ 真实流水全落到 `_now()` ⇒ **31 行同一个"此刻"**，而 funding 表只增不改（不可逆）。
        #     ⚠️ 放在 L8 之后：它会给 funding 表再加一行（+0.25），会污染上面的 Σ 断言。
        n2 = led.record_funding([
            {"symbol": "ETHUSDT", "income": "0.25", "incomeType": "FUNDING_FEE",
             "asset": "USDT", "tranId": 7004, "time": 1_793_433_600_000},   # 2026-10-31T08:00:00Z
        ])
        eq("L9 只带 time(ms) 的行也能入库", n2, 1)
        con = led._con()
        try:
            got_ts = con.execute("select ts from funding where tran_id = 7004").fetchone()[0]
        finally:
            con.close()
        eq("L9 时间戳来自交易所 time(ms)（UTC，不是「现在」）",
           str(got_ts), "2026-10-31T08:00:00")
        ok("L9 且不等于入库时刻（旧实现会写成当前时刻）",
           str(got_ts) != time.strftime("%Y-%m-%dT%H:%M:%S"), f"ts={got_ts}")

        # ⑥c 🔴 转账表（2026-11-04，DEF-20261104-05 ③）
        #     **踩点**：交易所 TRANSFER 行的 `tranId` **恒为 0**（实测 3 笔全 0）
        #     ⇒ 若拿 tranId 当唯一键，3 笔会互相覆盖成 1 笔。这里用 3 条 `tranId=0` 的行钉死。
        rows_t = [
            {"symbol": "", "income": "5000.0", "incomeType": "TRANSFER", "asset": "USDT",
             "tranId": 0, "time": 1_792_756_664_000},          # 2026-10-23T07:57:44Z
            {"symbol": "", "income": "0.95036267", "incomeType": "TRANSFER", "asset": "USDT",
             "tranId": 0, "time": 1_792_838_134_000},          # 2026-10-24T06:35:34Z
            {"symbol": "", "income": "20.87609282", "incomeType": "TRANSFER", "asset": "USDT",
             "tranId": 0, "time": 1_793_069_219_000},          # 2026-10-27T08:06:59Z
            {"symbol": "", "income": "9.99", "incomeType": "COMMISSION", "asset": "USDT",
             "tranId": 0, "time": 1_793_069_219_001},          # 非转账 ⇒ 必须跳过
        ]
        nT = led.record_transfers(rows_t)
        eq("L10 三笔 tranId=0 的转账**都要入库**（不能用 tranId 当唯一键）", nT, 3)
        ok("L10 转账合计 = 5021.82645549",
           abs(led.transfers_total() - 5021.82645549) < 1e-6, led.transfers_total())
        eq("L10 幂等：再跑一次新增 0", led.record_transfers(rows_t), 0)
        ok("L10 非 TRANSFER 被跳过（COMMISSION 不混进来）",
           led.last_transfers_skipped == 1, led.last_transfers_skipped)
        ok("L10 wallet_flows 带 transfers 项（且等于合计）",
           abs(led.wallet_flows()["transfers"] - 5021.82645549) < 1e-6, led.wallet_flows())
        ok("L10 基线窗口：since 之后的转账只剩 20.87609282",
           abs(led.transfers_total(since_ts="2026-10-25T00:00:00") - 20.87609282) < 1e-6,
           led.transfers_total(since_ts="2026-10-25T00:00:00"))
    finally:
        if old is None:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        else:
            os.environ["ADATA_CRYPTO_EXEC"] = old


def t_dirty_rows_via_cli() -> None:
    print("\n== ④ 历史脏行：CLI 只读识别（不删改） ==")
    d = Path(tempfile.mkdtemp())
    led = L.Ledger(d / "ledger.duckdb")
    led.stats()
    # 直接往库里塞一条"旧版本留下的"演练行（模拟线上历史污染）
    con = duckdb.connect(str(d / "ledger.duckdb"))
    try:
        con.execute(
            f"INSERT INTO intraday_positions ({led._EV_COLS}) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ["legacy-1", "BTCUSDT", "majors", "2026-10-29T20:10:00", 110000.0, 0.05, 5500.0,
             5.0, 109000.0, 111000.0, 0.01, None, 1, 2, 6, None, None, None, None, None,
             None, None, "open", None, None, json.dumps({"px_source": "bar.close(dry)"})])
    finally:
        con.close()
    res = led.identify_synthetic_events()
    eq("L9 识别出 1 条疑似演练行", res["synthetic_events"], 1)
    ok("L9 理由写明无真实单号 + 入场价来自 bar 收盘",
       any("no_entry_order_id" in r for r in res["events"][0]["reasons"]), res["events"])
    eq("L9 台账行数没变（只识别、不删改）", _counts(d / "ledger.duckdb")["intraday_positions"],
       1)
    ok("L9 给出清理命令（交老板执行，不自动跑）", bool(res["cleanup_cmds"]), res["cleanup_cmds"])
    rc = L.main(["--state-dir", str(d), "--audit-dirty"])
    eq("L9 CLI --audit-dirty rc=0（只读）", rc, 0)


def main() -> int:
    print("== 台账只记事实（DEF-20261031-10 / -15 / -16）==")
    t_safety_zero_write()
    t_columns()
    t_dirty_rows_via_cli()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
