# -*- coding: utf-8 -*-
"""DEF-20261113-05：**豁免账本自身的有效性**必须有判据 + 写库路径不许切出非法 JSON。

## 为什么（2026-11-13 实测）
`sort_accepted_gaps` 只遍历**当前 reconcile.json 里出现的**异常。异常一旦消失
（`available_balance` 不再有挂单占用差异 ⇒ delta 落回 20 USDT 容差内），
登记它的那条记录**再也不会被任何判据看见**：C3 绿、H5 绿、selfcheck 全绿，
而账本里躺着复核日 2026-11-08 的过期登记（`RECON-EQ-003`）。
老板 2026-11-09 16:02 的签字是「先复核再续期到 2026-11-16」，过期 = **那份授权已用完**。

## 变红方式（每条都实测过）
- 删掉 selfcheck 的 C13 接线 / 让 `gaps_ledger_audit` 只扫"当前异常" ⇒ 第 10~12 条红；
- 把「复核日 < 今天 ⇒ 红」放宽成 warn / 只在有异常时才判 ⇒ 第 1 条红；
- 把复核日不可解析当"未过期"（fail-open）⇒ 第 5 条红；
- 把账本缺失当"不适用"（明明 reconcile.json 在）⇒ 第 7 条红；
- 把 `_slim_json` 的兜底改回 `head[:limit]` / 写库改回 `json.dumps(x)[:N]` ⇒ 第 13~17 条红。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))

from live_core.health import gaps_ledger_audit                      # noqa: E402
from live_crypto.ledger import Ledger                               # noqa: E402

PASS = FAIL = SKIP = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


def _st(tmp: Path, *, gap_days: str | None, status: str = "accepted",
        extra_items: list | None = None, reconcile: bool = True,
        ledger: bool = True) -> Path:
    d = tmp / f"st_{time.time_ns()}"
    d.mkdir(parents=True)
    if reconcile:
        (d / "reconcile.json").write_text(json.dumps({
            "zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0,
            "anomalies": [],
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    if ledger:
        items = [{"键": "available_balance", "状态": status, "复核日": gap_days}]
        items += extra_items or []
        (d / "accepted_gaps.json").write_text(json.dumps(
            {"schema": 1, "generated_at": "2026-11-12T11:29:06", "items": items},
            ensure_ascii=False), encoding="utf-8")
    return d


def main() -> int:
    print("== C13 豁免登记有效性 + 写库 JSON 合法性 ==")
    tmp = Path(tempfile.mkdtemp(prefix="gaps_audit_"))

    # ── 1. 核心场景：过期登记 + 对账干净（今天这条 bug 的现场）──
    a = gaps_ledger_audit(_st(tmp, gap_days="2020-01-01"))
    ok("过期登记 + zero_anomaly（无异常明细）⇒ 必须红",
       a["ok"] is False and a["level"] == "fail" and "available_balance" in a["expired"], a)
    ok("红的时候 detail 里点得出「已过复核日」与条数",
       "已过复核日" in a["detail"] and "1 条" in a["detail"], a["detail"])

    # ── 2. 全部未到期 ⇒ 绿 ──
    b = gaps_ledger_audit(_st(tmp, gap_days="2999-12-31"))
    ok("复核日远期 ⇒ 绿 ok", b["ok"] is True and b["level"] == "ok", b)

    # ── 3. 即将到期（3 天后）⇒ 黄，但不改 rc（ok 仍 True）──
    soon = time.strftime("%Y-%m-%d", time.localtime(time.time() + 3 * 86400))
    c = gaps_ledger_audit(_st(tmp, gap_days=soon))
    ok("3 天后到期 ⇒ 黄（level=warn 且 ok=True）",
       c["ok"] is True and c["level"] == "warn" and c["soon"], c)

    # ── 4. 边界：复核日 = 今天 ⇒ 今天仍有效（黄），明天才红 ──
    today = time.strftime("%Y-%m-%d")
    d = gaps_ledger_audit(_st(tmp, gap_days=today))
    ok("复核日=今天 ⇒ 不算过期（黄/ok=True）",
       d["ok"] is True and d["level"] == "warn" and not d["expired"], d)
    import datetime as _dt
    d2 = gaps_ledger_audit(_st(tmp, gap_days="2020-01-01"),
                           today=_dt.date(2019, 12, 31))
    ok("注入 today=2019-12-31 时 2020-01-01 是「即将到期」而非过期（时区/边界可控）",
       d2["ok"] is True and d2["level"] == "warn", d2)

    # ── 5. 复核日读不懂 ⇒ fail-closed 红（不许当"未过期"）──
    e = gaps_ledger_audit(_st(tmp, gap_days="长期"))
    ok("复核日不可解析 ⇒ 红（fail-closed）",
       e["ok"] is False and "available_balance" in e["bad"], e)

    # ── 6. 重复键 ⇒ 红 ──
    f = gaps_ledger_audit(_st(tmp, gap_days="2999-12-31",
                              extra_items=[{"键": "available_balance", "状态": "accepted",
                                            "复核日": "2999-12-31"}]))
    ok("同一键登记两次 ⇒ 红（账本自身坏了）",
       f["ok"] is False and "available_balance" in f["dup"], f)

    # ── 7. 账本缺但 reconcile.json 在 ⇒ 红 ──
    g = gaps_ledger_audit(_st(tmp, gap_days=None, ledger=False))
    ok("对账在跑却缺豁免账本 ⇒ 红", g["ok"] is False and g["error"], g)

    # ── 8. 两者都不在 ⇒ 不适用（ok=True, skip），不制造习惯性红 ──
    h = gaps_ledger_audit(_st(tmp, gap_days=None, ledger=False, reconcile=False))
    ok("对账未启用（两个文件都不在）⇒ skip/ok=True",
       h["ok"] is True and h["level"] == "skip", h)

    # ── 9. 状态 open ⇒ 红 ──
    i = gaps_ledger_audit(_st(tmp, gap_days="2999-12-31", status="open"))
    ok("登记状态 open ⇒ 红（待处置不算有效豁免）",
       i["ok"] is False and "available_balance" in i["open"], i)

    # ── 10~12. 接线：selfcheck 里真的有 C13，且它对过期登记判红 ──
    from live_crypto.selfcheck import check                        # noqa: PLC0415
    res = check(_st(tmp, gap_days="2020-01-01"))
    c13 = [x for x in res["checks"] if x["id"] == "C13"]
    ok("selfcheck 结果里有 C13（接线没丢）", bool(c13),
       [x["id"] for x in res["checks"]])
    ok("过期登记 ⇒ C13 ok=False（哪怕 C3 因 zero_anomaly 判绿）",
       bool(c13) and c13[0]["ok"] is False, c13)
    res2 = check(_st(tmp, gap_days="2999-12-31"))
    c13b = [x for x in res2["checks"] if x["id"] == "C13"]
    ok("远期复核日 ⇒ C13 ok=True / level=ok",
       bool(c13b) and c13b[0]["ok"] is True and c13b[0]["level"] == "ok", c13b)
    src_sc = (_REPO / "apps" / "live_crypto" / "selfcheck.py").read_text(
        encoding="utf-8", errors="replace")
    ok("selfcheck 调的是 health.gaps_ledger_audit（单一实现，不复制判据）",
       "gaps_ledger_audit(sd)" in src_sc)

    # ── 13. _slim_json 兜底不许切字符串（无列表可砍的巨串）──
    big = {"blob": "x" * 9000, "n": 1}
    txt = Ledger._slim_json(big, 300)
    try:
        json.loads(txt)
        parsed_ok = True
    except Exception as ex:                                        # noqa: BLE001
        parsed_ok = False
        print("   ", ex)
    ok("_slim_json(巨串无列表) 仍返回合法 JSON", parsed_ok, txt[:80])
    txt2 = Ledger._slim_json([{"a": "y" * 9000}], 200)
    try:
        json.loads(txt2)
        parsed_ok2 = True
    except Exception:                                              # noqa: BLE001
        parsed_ok2 = False
    ok("_slim_json(非 dict 巨列表) 仍返回合法 JSON", parsed_ok2, txt2[:80])

    # ── 14~17. 走**写库路径**再读回来（只测私有函数抓不到"退回 [:N]"的变异）──
    led = Ledger(tmp / "ledger.duckdb")
    raw_big = {"orderId": 1, "note": "z" * 5000,
               "fills": [{"price": "1.0", "qty": "0.1"} for _ in range(200)]}
    led.record_intent("cid-raw-1", "BTCUSDT", "BUY", 0.002)
    led.record_order_result("cid-raw-1", 123, "FILLED", raw_big,
                            price=73764.3, px_source="fill")
    con = led._con()
    try:
        v = con.execute("SELECT raw FROM orders WHERE client_order_id='cid-raw-1'"
                        ).fetchone()[0]
    finally:
        con.close()
    try:
        json.loads(v)
        r_ok = True
    except Exception:                                              # noqa: BLE001
        r_ok = False
    ok("orders.raw 是合法 JSON（且被压到 ≤4000）", r_ok and len(v) <= 4000, len(v))

    n = led.record_funding([{"incomeType": "FUNDING_FEE", "symbol": "BTCUSDT",
                             "tranId": 9001, "income": "-0.12",
                             "time": 1794532500000, "blob": "f" * 5000}])
    n2 = led.record_transfers([{"incomeType": "TRANSFER", "symbol": "USDT",
                                "income": "100", "time": 1794532500000,
                                "blob": "t" * 5000}])
    con = led._con()
    try:
        fr = con.execute("SELECT raw FROM funding").fetchone()[0]
        tr = con.execute("SELECT raw FROM transfers").fetchone()[0]
    finally:
        con.close()
    for label, v, expect in (("funding.raw", fr, 1), ("transfers.raw", tr, 1)):
        try:
            json.loads(v)
            vok = True
        except Exception:                                          # noqa: BLE001
            vok = False
        ok(f"{label} 是合法 JSON（≤1000）", vok and len(v) <= 1000, len(v))
    ok("funding/transfers 各写入 1 行", (n, n2) == (1, 1), (n, n2))

    led.record_risk("TARGET_ABSENT", "BTCUSDT", "SELL", 12.5,
                    {"why": "w" * 4000}, dry=True)
    dry = led.path.parent / "dry_events.jsonl"
    line = dry.read_text(encoding="utf-8").splitlines()[-1]
    try:
        obj = json.loads(line)
        line_ok = True
    except Exception:                                              # noqa: BLE001
        obj, line_ok = {}, False
    ok("dry_events.jsonl 一行是合法 JSON", line_ok)
    inner = obj.get("detail")
    try:
        json.loads(inner)
        inner_ok = True
    except Exception:                                              # noqa: BLE001
        inner_ok = False
    ok("dry 事件的 detail（内嵌 JSON 串）也能解析且被压到 ≤2000",
       inner_ok and len(inner) <= 2000, len(inner or ""))

    # ── 18. 静态守卫：写库路径不许再退回字符串硬切 ──
    src_led = (_REPO / "apps" / "live_crypto" / "ledger.py").read_text(
        encoding="utf-8", errors="replace")
    leftovers = [pat for pat in ("ensure_ascii=False)[:4000]",
                                 "ensure_ascii=False)[:2000]",
                                 "ensure_ascii=False)[:1000]") if pat in src_led]
    ok("ledger.py 里不再有 json.dumps(...)[:N] 写库/写文件", not leftovers, leftovers)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
