# -*- coding: utf-8 -*-
r"""test_accepted_gaps_p4h5.py —— P4/H5 **认缺口账本**的判据（2026-11-04，老板批准）。

## 背景
原来只有 `selfcheck` C3 认 `accepted_gaps.json`，而 `preflight` P4（部署闸门）与
`health` H5（容器健康）只看 `zero_anomaly` ⇒ 已登记的既有缺口在它们眼里照样红
⇒ **部署闸门永久 BLOCKED / 容器永久 unhealthy**（而 C3 是绿的，三处分裂）。

## 这批判据要钉死什么（每条都能变红）
| # | 构造 | 期望 |
|:-:|:--|:--|
| A1 | 5 条异常全部登记、未过期 | **P4 绿 / H5 绿**（这是本次批准的语义） |
| A2 | 多出一条**未登记**的异常 key | **P4 红 / H5 红**（新异常必须红） |
| A3 | 登记的 `复核日` 已过期 | **P4 红 / H5 红**（到期自动重判，不许永久免检） |
| A4 | 登记的 `状态=open` | **P4 红 / H5 红**（open = 待处置，不豁免） |
| A5 | 账本文件**缺失** | **P4 红 / H5 红**（fail-closed，不许当"全接受"） |
| A6 | 账本**坏 JSON** / 结构不对 | **P4 红 / H5 红**（同上） |
| A7 | 新出现一笔无 `client_order_id` 的成交（新 oid ⇒ 新 key） | **P4 红 / H5 红** |
| A8 | P4 与 H5 在同一组输入上**结论一致**（不许分裂） | 一致 |
| A9 | `zero_anomaly=true` 时账本坏了也不影响（没异常就无需豁免） | 绿 |
"""
from __future__ import annotations

import datetime as _dt
import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))

from live_core import health as H                     # noqa: E402
from live_crypto import preflight as P                # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail=None) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


# ── 夹具：与容器里真实 reconcile.json 同形（2026-11-04 实测那 5 条）──
def real_anomalies() -> list[dict]:
    return [
        {"kind": "EXTRA_ORDER", "key": "trade-without-order:oid:325000506", "symbol": "CRVUSDT"},
        {"kind": "POSITION_MISMATCH", "key": "CRVUSDT/BOTH", "symbol": "CRVUSDT"},
        {"kind": "EQUITY_MISMATCH", "key": "total_wallet_balance", "symbol": None},
        {"kind": "EQUITY_MISMATCH", "key": "total_margin_balance", "symbol": None},
        {"kind": "EQUITY_MISMATCH", "key": "available_balance", "symbol": None},
    ]


#: 与 `_state\缺口账本\实盘对账.json` 一致（复核日都还没过期）
LEDGER_ITEMS = [
    {"键": "total_wallet_balance", "状态": "accepted", "复核日": "2026-11-08"},
    {"键": "total_margin_balance", "状态": "accepted", "复核日": "2026-11-08"},
    {"键": "available_balance", "状态": "accepted", "复核日": "2026-11-08"},
    {"键": "trade-without-order:oid:325000506", "状态": "accepted", "复核日": "2026-11-18"},
    {"键": "CRVUSDT/BOTH", "状态": "accepted", "复核日": "2026-11-18"},
]


def write_state(d: Path, anoms: list[dict], items: list[dict] | None = None,
                *, ledger_raw: str | None = None, fresh: bool = True) -> Path:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S") if fresh else "2026-01-01T00:00:00"
    d.mkdir(parents=True, exist_ok=True)
    (d / "reconcile.json").write_text(json.dumps({
        "zero_anomaly": not anoms, "verdict": "ANOMALIES_FOUND" if anoms else "ZERO_ANOMALY",
        "n_anomalies": len(anoms), "anomalies": anoms, "ts": ts,
        "env": "testnet", "engine": "magic"}, ensure_ascii=False), encoding="utf-8")
    if ledger_raw is not None:
        (d / "accepted_gaps.json").write_text(ledger_raw, encoding="utf-8")
    elif items is not None:
        (d / "accepted_gaps.json").write_text(
            json.dumps({"schema": 1, "domain": "实盘对账", "items": items}, ensure_ascii=False),
            encoding="utf-8")
    return d


def p4(d: Path) -> dict:
    return P.check_reconcile(d)


def p4_green(d: Path) -> bool:
    """P4 判绿 = `state == "ok"`（`_bad` 返回 `state="blocked"`，没有 `ok` 键）"""
    return P.check_reconcile(d).get("state") == "ok"


def h5(d: Path) -> str | None:
    return H._check_reconcile(d)


print("=== A1 5 条异常**全部登记且未过期** ⇒ P4 绿 / H5 绿（本次批准的语义）===")
with tempfile.TemporaryDirectory() as td:
    full = LEDGER_ITEMS + [{"键": "POSITION_MISMATCH_PLACEHOLDER"}]  # 占位，下面换成真 key
    full = [it for it in full if it["键"] != "POSITION_MISMATCH_PLACEHOLDER"]
    full += [{"键": "CRVUSDT/BOTH", "状态": "accepted", "复核日": "2026-11-18"}]
    d = write_state(Path(td), real_anomalies(), full)
    r, e = p4(d), h5(d)
    ok("A1a P4 判绿（5 条全部已登记）", p4_green(d), r)
    ok("A1b P4 文案点名豁免条数", "已登记豁免 5 条" in str(r.get("detail", "")), r.get("detail"))
    ok("A1c H5 判绿", e is None, e)

print("=== A2 多一条**未登记**的 key ⇒ 两处都红（新异常必须红）===")
with tempfile.TemporaryDirectory() as td:
    anoms = real_anomalies() + [{"kind": "QTY_MISMATCH", "key": "ETHUSDT/BOTH", "symbol": "ETHUSDT"}]
    full = [{"键": "trade-without-order:oid:325000506", "状态": "accepted", "复核日": "2026-11-18"},
            {"键": "CRVUSDT/BOTH", "状态": "accepted", "复核日": "2026-11-18"},
            {"键": "total_wallet_balance", "状态": "accepted", "复核日": "2026-11-08"},
            {"键": "total_margin_balance", "状态": "accepted", "复核日": "2026-11-08"},
            {"键": "available_balance", "状态": "accepted", "复核日": "2026-11-08"}]
    d = write_state(Path(td), anoms, full)
    r, e = p4(d), h5(d)
    ok("A2a P4 判红", not p4_green(d), r)
    ok("A2b P4 指出未登记的那条", "未登记 1 条" in str(r.get("detail", ""))
       and "ETHUSDT/BOTH" in str(r.get("detail", "")), r.get("detail"))
    ok("A2c H5 判红且指出未登记", e is not None and "未登记" in e, e)

print("=== A3 登记的**复核日已过期** ⇒ 两处都红（到期自动重判）===")
with tempfile.TemporaryDirectory() as td:
    expired = [{"键": "total_wallet_balance", "状态": "accepted", "复核日": "2026-10-01"},
               {"键": "trade-without-order:oid:325000506", "状态": "accepted", "复核日": "2026-11-18"},
               {"键": "CRVUSDT/BOTH", "状态": "accepted", "复核日": "2026-11-18"},
               {"键": "total_margin_balance", "状态": "accepted", "复核日": "2026-11-08"},
               {"键": "available_balance", "状态": "accepted", "复核日": "2026-11-08"}]
    d = write_state(Path(td), real_anomalies(), expired)
    r, e = p4(d), h5(d)
    ok("A3a P4 判红并点名过期", not p4_green(d) and "已过复核日" in str(r.get("detail")),
       r.get("detail"))
    ok("A3b H5 判红并点名过期", e is not None and "已过复核日" in e, e)

print("=== A4 状态 open ⇒ 两处都红（open = 待处置，不豁免）===")
with tempfile.TemporaryDirectory() as td:
    mixed = [{"键": k, "状态": ("open" if k == "CRVUSDT/BOTH" else "accepted"),
              "复核日": "2026-11-18"} for k in
             ("trade-without-order:oid:325000506", "CRVUSDT/BOTH", "total_wallet_balance",
              "total_margin_balance", "available_balance")]
    d = write_state(Path(td), real_anomalies(), mixed)
    r, e = p4(d), h5(d)
    ok("A4a P4 判红并点名 open", not p4_green(d) and "状态 open" in str(r.get("detail")),
       r.get("detail"))
    ok("A4b H5 判红并点名 open", e is not None and "状态 open" in e, e)

print("=== A5 账本文件**缺失** ⇒ 两处都红（fail-closed，绝不当全接受）===")
with tempfile.TemporaryDirectory() as td:
    d = write_state(Path(td), real_anomalies(), None)          # 不写账本文件
    r, e = p4(d), h5(d)
    ok("A5a P4 判红", not p4_green(d), r)
    ok("A5b P4 文案说明账本读不到 ⇒ 全部照红", "账本读不到" in str(r.get("detail")), r.get("detail"))
    ok("A5c H5 判红", e is not None and "账本读不到" in e, e)

print("=== A6 账本**坏 JSON / 结构不对** ⇒ 两处都红 ===")
with tempfile.TemporaryDirectory() as td:
    d = write_state(Path(td), real_anomalies(), None, ledger_raw="{ not json ")
    r, e = p4(d), h5(d)
    ok("A6a 坏 JSON ⇒ P4 红", not p4_green(d), r)
    ok("A6b 坏 JSON ⇒ H5 红", e is not None, e)
with tempfile.TemporaryDirectory() as td:
    d = write_state(Path(td), real_anomalies(), None,
                    ledger_raw=json.dumps({"schema": 1, "items": "oops"}))
    r, e = p4(d), h5(d)
    ok("A6c items 不是列表 ⇒ P4 红", not p4_green(d), r)
    ok("A6d items 不是列表 ⇒ H5 红", e is not None, e)

print("=== A7 新出现一笔无 cid 的成交（新 oid ⇒ 新 key）⇒ 两处都红 ===")
with tempfile.TemporaryDirectory() as td:
    anoms = real_anomalies() + [
        {"kind": "EXTRA_ORDER", "key": "trade-without-order:oid:999999999", "symbol": "BTCUSDT"}]
    items = [{"键": k, "状态": "accepted", "复核日": "2026-11-18"} for k in
             ("trade-without-order:oid:325000506", "CRVUSDT/BOTH", "total_wallet_balance",
              "total_margin_balance", "available_balance")]
    d = write_state(Path(td), anoms, items)
    r, e = p4(d), h5(d)
    ok("A7a P4 判红，且点名新的 oid", not p4_green(d)
       and "999999999" in str(r.get("detail")), r.get("detail"))
    ok("A7b H5 判红，且点名新的 oid", e is not None and "999999999" in e, e)

print("=== A8 P4 与 H5 结论一致（同一组输入不许分裂）===")
cases = []
with tempfile.TemporaryDirectory() as td:
    items5 = [{"键": k, "状态": "accepted", "复核日": "2026-11-18"} for k in
              ("trade-without-order:oid:325000506", "CRVUSDT/BOTH", "total_wallet_balance",
               "total_margin_balance", "available_balance")]
    cases.append(write_state(Path(td) / "c1", real_anomalies(), items5))
    cases.append(write_state(Path(td) / "c2", real_anomalies(), None))
    cases.append(write_state(Path(td) / "c3", real_anomalies(),
                             [dict(it, 复核日="2020-01-01") for it in items5]))
    cases.append(write_state(Path(td) / "c4", [], None))
    agree = all((p4_green(c)) == (h5(c) is None) for c in cases)
    ok("A8 四个场景下 P4 与 H5 判绿/判红完全一致", agree,
       [(p4_green(c), h5(c) is None) for c in cases])

print("=== A9 无异常时（zero_anomaly=true）账本缺失也不判红 ===")
with tempfile.TemporaryDirectory() as td:
    d = write_state(Path(td), [], None)
    ok("A9a P4 绿", p4_green(d), p4(d))
    ok("A9b H5 绿", h5(d) is None, h5(d))

print("=== A10 工具函数边界（sort_accepted_gaps 的纯函数行为）===")
with tempfile.TemporaryDirectory() as td:
    d = write_state(Path(td), real_anomalies(), LEDGER_ITEMS)
    g = H.sort_accepted_gaps(real_anomalies(), d)
    ok("A10a 5 条全部登记 ⇒ accepted 5 / 其余桶空",
       len(g["accepted"]) == 5 and not g["unregistered"] and not g["expired"]
       and not g["open"] and g["error"] is None, g)
    ok("A10b 全部登记 ⇒ gaps_all_accepted=True（才允许当零异常）",
       H.gaps_all_accepted(g) is True, g)
    g_new = H.sort_accepted_gaps([{"key": "trade-without-order:oid:123456789"}], d)
    ok("A10b2 混进一个未登记的 key ⇒ gaps_all_accepted=False",
       H.gaps_all_accepted(g_new) is False, g_new)
    g2 = H.sort_accepted_gaps([], d)
    ok("A10c 空明细 ⇒ error 且不判绿（fail-closed：说不出哪几条异常就不许当绿）",
       g2["error"] is not None and H.gaps_all_accepted(g2) is False, g2)
    #: 复核日"今天"边界：今天到期 **不算过期**（`< today` 才算）
    today = _dt.date(2026, 11, 18)
    g3 = H.sort_accepted_gaps([{"key": "CRVUSDT/BOTH"}], d, today=today)
    ok("A10d 复核日 == 今天 ⇒ 仍算有效（不算过期）", g3["expired"] == [], g3)
    g4 = H.sort_accepted_gaps([{"key": "CRVUSDT/BOTH"}], d, today=_dt.date(2026, 11, 19))
    ok("A10e 复核日 < 今天 ⇒ 过期", g4["expired"] == ["CRVUSDT/BOTH"], g4)

print("=== A11 文件不自洽（有异常条数但没明细 / 明细少于条数）⇒ 两处都红 ===")
with tempfile.TemporaryDirectory() as td:
    items5 = [{"键": k, "状态": "accepted", "复核日": "2026-11-18"} for k in
              ("trade-without-order:oid:325000506", "CRVUSDT/BOTH", "total_wallet_balance",
               "total_margin_balance", "available_balance")]
    d = Path(td) / "no-detail"
    d.mkdir(parents=True)
    (d / "reconcile.json").write_text(json.dumps({
        "zero_anomaly": False, "verdict": "ANOMALIES_FOUND", "n_anomalies": 2,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")   # 只有条数，没明细
    (d / "accepted_gaps.json").write_text(json.dumps({"items": items5}), encoding="utf-8")
    r, e = p4(d), h5(d)
    ok("A11a 缺明细 ⇒ P4 红（不许当全接受）", not p4_green(d)
       and "不自洽" in str(P.check_reconcile(d).get("detail")), P.check_reconcile(d))
    ok("A11b 缺明细 ⇒ H5 红", e is not None and "不自洽" in e, e)

    d2 = Path(td) / "truncated"
    d2.mkdir(parents=True)
    (d2 / "reconcile.json").write_text(json.dumps({
        "zero_anomaly": False, "verdict": "ANOMALIES_FOUND", "n_anomalies": 5,
        "anomalies": real_anomalies()[:3],                            # 明细被截断
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    (d2 / "accepted_gaps.json").write_text(json.dumps({"items": items5}), encoding="utf-8")
    ok("A11c 明细条数 < n_anomalies ⇒ P4 红", not p4_green(d2)
       and "截断" in str(P.check_reconcile(d2).get("detail")), P.check_reconcile(d2))
    ok("A11d 明细条数 < n_anomalies ⇒ H5 红", h5(d2) is not None and "截断" in h5(d2), h5(d2))

print(f"=== {PASS} PASS / {FAIL} FAIL ===")
sys.exit(1 if FAIL else 0)
