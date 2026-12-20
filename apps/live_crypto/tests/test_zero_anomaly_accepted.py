# -*- coding: utf-8 -*-
r"""test_zero_anomaly_accepted.py —— `zero_anomaly` **改吃缺口账本**的判据（2026-12-02）。

跑法：`%PY% apps\live_crypto\tests\test_zero_anomaly_accepted.py`

## 这张单要的是「有放有收」，所以每条都要成对验

`DEF-20261103-22`（Leader 走 D6 签字，老板 2026-12-02 定口径）：`zero_anomaly` 改吃
`accepted_gaps`。**放** = 异常"全部已登记且未过复核日"时算零异常；**收** = 三处入口
（P4 部署闸 / C3 体检 / H5 容器健康）判"有没有异常"改看**明细条数**，不看那个聚合字段。

| 用例 | 造的状态 | 要求 |
|:--|:--|:--|
| A0 | 有异常但**没**调 `apply_accepted_gaps` | `zero_anomaly=False`（判据没被用上 ⇒ 不许变绿，fail-closed） |
| A | 异常全部已登记 + 未过复核日 | `zero_anomaly=True`；`anomaly_count` 仍是 N；CLI rc **0** |
| A' | 同一组异常、**不给 `--state`** | CLI rc **1**（旧行为逐位保留） |
| B | 登记了但**已过复核日** | 4 处全红（含 P4/C3/H5 + CLI rc=1）—— 到期自动重判 |
| C | **未登记**的 key | 4 处全红（新异常一定是新 key ⇒ 必红） |
| D | 账本**缺失** | 全部照红（fail-closed，绝不当"全接受"） |
| E | 账本**坏 JSON** | 同上 |
| F | `zero_anomaly=true` 但 `n_anomalies=3` 且**明细被截断** | P4/C3/H5 全红（入口看条数 ⇒ 不许在入口跳过） |
| G | 干净文件（`n=0` + 新鲜 ts） | P4/C3/H5 全绿（改严不许误伤常态） |
| H | **负例**：把入口判据换回旧实现（只看 `zero_anomaly`） | B/C/F 的保护**当场失效**（P4 变绿）⇒ 证明上面几条真能变红 |
| I | 账本里 `状态="open"`（未闭环的登记） | 照红：gaps["open"] 3 条、报告级 `zero_anomaly=False`、P4/C3/H5 全红（acceptance ①「状态 open ⇒ 照旧红」） |

## 为什么 H 必须存在

"改完能变绿"很容易做到（把判据删掉就行）。本单的风险恰好在这里：放宽 `zero_anomaly`
最省事的写法是让入口整段跳过比对 —— 那样 A 会绿，但 B/C/F 也会绿，等于「登记一次永久免检」。
H 就是把入口换回那种写法，证明本套用例能把它抓红。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import preflight as P                     # noqa: E402
from apps.live_crypto import reconcile as RC                    # noqa: E402
from apps.live_crypto import selfcheck as S                     # noqa: E402
from live_core import health as H                               # noqa: E402

PASS = FAIL = 0


def chk(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _ts(age_s: float = 0.0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - age_s))


def _write_reconcile(d: Path, *, zero: bool, n: int, anoms: list[dict],
                     age_s: float = 0.0, accepted: int | None = None) -> Path:
    rec = {"zero_anomaly": zero, "verdict": "ZERO_ANOMALY" if zero else "ANOMALIES_FOUND",
           "n_anomalies": n, "anomalies": anoms, "ts": _ts(age_s),
           "env": "testnet", "engine": "test"}
    if accepted is not None:
        rec["accepted_count"] = accepted
    (d / "reconcile.json").write_text(json.dumps(rec), encoding="utf-8")
    return d


def _write_ledger(d: Path, items: list[dict] | str) -> Path:
    raw = items if isinstance(items, str) else json.dumps({"items": items})
    (d / "accepted_gaps.json").write_text(raw, encoding="utf-8")
    return d


def _item(key: str, *, days: int = 30, status: str = "accepted") -> dict:
    return {"键": key, "状态": status,
            "复核日": (date.today() + timedelta(days=days)).isoformat()}


#: 三条权益异常（`reconcile()` 在 local/exchange 只给一个权益字段时必然产生这几条）
EQ_KEYS = ("total_wallet_balance", "total_margin_balance", "available_balance")


def _fixture_files(d: Path) -> tuple[Path, Path]:
    """造一对**确实有差异**的 local/exchange 夹具（用 `reconcile()` 自己算 key，不手写）。"""
    local = {"orders": [], "trades": [], "positions": [],
             "equity": {"total_wallet_balance": "100.00",
                        "total_margin_balance": "100.00",
                        "available_balance": "100.00",
                        "basis": RC.EQUITY_BASIS_LEDGER}}
    exchange = {"orders": [], "trades": [], "positions": [],
                "account": {"totalWalletBalance": "90.00",
                            "totalMarginBalance": "90.00",
                            "availableBalance": "90.00"}}
    lp, ep = d / "local.json", d / "exchange.json"
    lp.write_text(json.dumps(local), encoding="utf-8")
    ep.write_text(json.dumps(exchange), encoding="utf-8")
    return lp, ep


def _gates(d: Path) -> dict:
    """四处判据一次取：P4 / C3 / H5 / 报告级 zero_anomaly。"""
    now = int(time.time() * 1000)
    c3 = {c["id"]: c for c in S.check(d, now_ms=now)["checks"]}["C3"]
    return {"p4": P.check_reconcile(d).get("state"),
            "c3": bool(c3["ok"]), "c3_detail": c3["detail"],
            "h5": H._check_reconcile(d)}


def main() -> int:                                              # noqa: PLR0915
    print("=== A0 有异常但没调 apply_accepted_gaps ⇒ 不许变绿（fail-closed）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        rep = RC.ReconcileReport(anomalies=[
            RC.Anomaly(kind=RC.KIND_EQUITY_MISMATCH, key=k) for k in EQ_KEYS])
        _write_ledger(d, [_item(k) for k in EQ_KEYS])
        chk("A0 未分拣 ⇒ zero_anomaly=False", rep.zero_anomaly is False, rep.to_dict()["summary"])
        chk("A0 to_dict 的 gaps=None", rep.to_dict()["gaps"] is None)

    print("=== A 全部已登记 + 未过复核日 ⇒ 吃豁免（真绿）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        rep = RC.ReconcileReport(anomalies=[
            RC.Anomaly(kind=RC.KIND_EQUITY_MISMATCH, key=k) for k in EQ_KEYS])
        _write_ledger(d, [_item(k) for k in EQ_KEYS])
        g = rep.apply_accepted_gaps(d)
        chk("A 分拣结果 accepted=3", len(g["accepted"]) == 3, str(g))
        chk("A zero_anomaly=True", rep.zero_anomaly is True)
        td = rep.to_dict()
        chk("A anomaly_count 仍是 3（明细不许被吞）", td["anomaly_count"] == 3, str(td["anomaly_count"]))
        chk("A accepted_count=3", td["accepted_count"] == 3)
        chk("A summary 说明是豁免而非真无异常", "已登记缺口" in td["summary"], td["summary"])

        lp, ep = _fixture_files(d)
        # CLI 那侧要用**它自己算出来的** key 集合登记（`reconcile()` 还会产出
        # `POSITION_MISMATCH key=*` 这类结构性异常 —— 手写 key 清单会漏，漏一条就该红）
        rep0 = RC.reconcile(json.loads(lp.read_text(encoding="utf-8")),
                            json.loads(ep.read_text(encoding="utf-8")))
        real_keys = sorted({a.key for a in rep0.anomalies})
        chk("A 夹具确实产生异常", bool(real_keys), str(real_keys))
        _write_ledger(d, [_item(k) for k in real_keys])
        rc_ok = RC.main(["--local", str(lp), "--exchange", str(ep), "--state", str(d)])
        _write_ledger(d, [_item(k) for k in EQ_KEYS])            # 还原成"只登记权益三条"
        rc_old = RC.main(["--local", str(lp), "--exchange", str(ep)])
        chk("A CLI --state ⇒ rc=0", rc_ok == 0, f"rc={rc_ok}")
        chk("A' CLI 不给 --state ⇒ rc=1（旧行为逐位保留）", rc_old == 1, f"rc={rc_old}")

    print("=== B 已过复核日 ⇒ 到期自动重判（4 处全红）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        for k in EQ_KEYS:
            pass
        _write_ledger(d, [_item(k, days=-1) for k in EQ_KEYS])
        _write_reconcile(d, zero=True, n=3,
                         anoms=[{"kind": "EQUITY_MISMATCH", "key": k} for k in EQ_KEYS],
                         accepted=3)
        gt = _gates(d)
        chk("B P4 判红", gt["p4"] != "ok", str(gt["p4"]))
        chk("B C3 判红", gt["c3"] is False, gt["c3_detail"])
        chk("B H5 判红", gt["h5"] is not None, str(gt["h5"]))
        rep = RC.ReconcileReport(anomalies=[
            RC.Anomaly(kind=RC.KIND_EQUITY_MISMATCH, key=k) for k in EQ_KEYS])
        rep.apply_accepted_gaps(d)
        chk("B 报告级 zero_anomaly=False", rep.zero_anomaly is False)

    print("=== C 未登记 key ⇒ 照红（新异常一定是新 key）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_ledger(d, [_item("total_wallet_balance")])       # 只登记一条
        _write_reconcile(d, zero=True, n=3,
                         anoms=[{"kind": "EQUITY_MISMATCH", "key": k} for k in EQ_KEYS],
                         accepted=3)
        gt = _gates(d)
        chk("C P4 判红", gt["p4"] != "ok", str(gt["p4"]))
        chk("C C3 判红", gt["c3"] is False, gt["c3_detail"])
        chk("C H5 判红", gt["h5"] is not None, str(gt["h5"]))

    print("=== D 账本缺失 / E 坏 JSON ⇒ fail-closed 全红 ===")
    for label, writer in (("D", None), ("E", "{not-json")):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            if writer is not None:
                _write_ledger(d, writer)
            _write_reconcile(d, zero=True, n=3,
                             anoms=[{"kind": "EQUITY_MISMATCH", "key": k} for k in EQ_KEYS],
                             accepted=3)
            gt = _gates(d)
            chk(f"{label} P4 判红", gt["p4"] != "ok", str(gt["p4"]))
            chk(f"{label} C3 判红", gt["c3"] is False, gt["c3_detail"])
            chk(f"{label} H5 判红", gt["h5"] is not None, str(gt["h5"]))

    print("=== F 明细被截断但 zero_anomaly=true ⇒ 入口看条数必须抓红 ===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_ledger(d, [_item(k) for k in EQ_KEYS])
        _write_reconcile(d, zero=True, n=3, anoms=[], accepted=3)   # 文件被截断
        gt = _gates(d)
        chk("F P4 判红（明细不自洽）", gt["p4"] != "ok", str(gt["p4"]))
        chk("F C3 判红", gt["c3"] is False, gt["c3_detail"])
        chk("F H5 判红", gt["h5"] is not None, str(gt["h5"]))

    print("=== G 干净文件 ⇒ 三处全绿（改严不许误伤常态）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_reconcile(d, zero=True, n=0, anoms=[])
        gt = _gates(d)
        chk("G P4 绿", gt["p4"] == "ok", str(gt["p4"]))
        chk("G C3 绿", gt["c3"] is True, gt["c3_detail"])
        chk("G H5 绿", gt["h5"] is None, str(gt["h5"]))

    print("=== H 负例：入口换回旧判据（只看 zero_anomaly）⇒ B/C/F 的保护当场失效 ===")
    _old = lambda rec: not (rec.get("zero_anomaly") is True or rec.get("verdict") == "ZERO_ANOMALY")  # noqa: E731
    _orig_h, _orig_j = H.has_anomalies, S._recon_judges
    try:
        H.has_anomalies = _old                                   # P4 / H5 走函数级 import ⇒ 生效
        S._recon_judges = dict(_orig_j or {}, has_anomalies=_old)  # C3 走模块级句柄 ⇒ 单独换
        for label in ("B", "C", "F"):
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                if label == "B":
                    _write_ledger(d, [_item(k, days=-1) for k in EQ_KEYS])
                elif label == "C":
                    _write_ledger(d, [_item("total_wallet_balance")])
                else:
                    _write_ledger(d, [_item(k) for k in EQ_KEYS])
                _write_reconcile(d, zero=True, n=3,
                                 anoms=([] if label == "F" else
                                        [{"kind": "EQUITY_MISMATCH", "key": k} for k in EQ_KEYS]),
                                 accepted=3)
                gt = _gates(d)
                chk(f"H 旧判据下 {label} 的保护失效（P4 变绿）= 用例能变红", gt["p4"] == "ok",
                    f"p4={gt['p4']}")
    finally:
        H.has_anomalies, S._recon_judges = _orig_h, _orig_j

    print("=== I 状态 open ⇒ 照旧红（未闭环的登记不许当有效豁免）===")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_ledger(d, [_item(k, status="open") for k in EQ_KEYS])
        _write_reconcile(d, zero=True, n=3,
                         anoms=[{"kind": "EQUITY_MISMATCH", "key": k} for k in EQ_KEYS],
                         accepted=3)
        gt = _gates(d)
        chk("I P4 判红", gt["p4"] != "ok", str(gt["p4"]))
        chk("I C3 判红", gt["c3"] is False, gt["c3_detail"])
        chk("I H5 判红", gt["h5"] is not None, str(gt["h5"]))
        rep = RC.ReconcileReport(anomalies=[
            RC.Anomaly(kind=RC.KIND_EQUITY_MISMATCH, key=k) for k in EQ_KEYS])
        g = rep.apply_accepted_gaps(d)
        chk("I 状态 open 进 gaps['open'] 3 条", len(g.get("open") or []) == 3, str(g))
        chk("I 报告级 zero_anomaly=False", rep.zero_anomaly is False)

    print(f"\n合计：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
