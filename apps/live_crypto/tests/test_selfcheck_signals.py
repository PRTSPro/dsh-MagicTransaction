# -*- coding: utf-8 -*-
r"""test_selfcheck_signals.py —— selfcheck 的**业务判据**回归（DEF-20261028-08 / -09 / -16⑦）。

跑法：`%PY% apps\live_crypto\tests\test_selfcheck_signals.py`

## 钉的四件事

| # | 判据 | 变红方式（把哪行改回去） |
|:--|:--|:--|
| ① | C7「有信号未落单」按 **`gross>0`** 判（不是 `targets` 计数） | `_nonzero_targets()` 改回 `int(r['targets'])>0` ⇒ T2/T3 红 |
| ② | C7 真有非零目标 + `placed=0` ⇒ **仍红** | 删掉 `bad.append(r)` 分支 ⇒ T2 红 |
| ③ | C10「对账非空转」：`checked.orders/trades` 全 0 ⇒ **红** | `_check_reconcile_not_vacuous` 返回 True ⇒ V1/V2 红 |
| ④ | C11「业务非空转」：24h 每轮 `planned=0` 且目标不变 ⇒ **红** | `_check_not_idle` 直接 return True ⇒ I2 红 |
| ⑤ | C1 心跳的 `last_age` 用**本地**时间（UTC 基准会让它恒负 ⇒ 永久绿） | 把 `datetime.now()` 改回 `datetime.now(timezone.utc)` ⇒ H2 红 |

## 为什么必须"空仓期绿、真故障红"两条同时钉

C7 曾经**常亮红**（`targets` 恒 40 = 40 只标的都写显式 0.0）⇒ 真出事时红绿分不开，
判据等价于被关掉。只钉"该红时红"会漏掉这一类；只钉"该绿时绿"会放过静默失败。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import selfcheck as S        # noqa: E402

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


def _rounds(recs: list[dict]) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "magic_last_bar").write_text("1792921500000", encoding="utf-8")
    (d / "magic_rounds.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
    return d


def _r(*, ts: str = "2026-11-01T00:00:00", targets: int = 40, gross: float | None = 0.0,
       planned: int = 0, placed: int = 0, exec_on: bool = True,
       dry: bool = False, **kw) -> dict:
    rec = {"ts": ts, "targets": targets, "planned": planned, "placed": placed,
           "rejected": 0, "failed": 0, "exec_on": exec_on, "dry": dry}
    if gross is not None:
        rec["gross"] = gross
    rec.update(kw)
    return rec


# ---------------------------------------------------------------- ① C7 口径

def t_c7() -> None:
    print("\n== C7 信号未落单：按 gross>0 判（DEF-20261028-08）==")

    # T1 空仓期（40 只全 0.0 目标 ⇒ gross=0）⇒ **绿**（这是原 bug 的核心场景）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=0.0, planned=0, placed=0)]))
    ok("T1 全 0 目标（空仓期）⇒ 绿", good, det)
    ok("T1 叙述标出『明确空仓』", "明确空仓" in det, det)

    # T2 真有非零目标 + placed=0 ⇒ **必须红**（判据只能变准、不能变松）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=1.25, planned=4, placed=0,
           rejected=4, rejected_codes={"DAILY_LOSS_HALT": 4})]))
    ok("T2 非零目标 + planned>0 + placed=0 ⇒ 红", not good, det)
    ok("T2 叙述区分『被拒』与『没信号』（带 code）", "DAILY_LOSS_HALT×4" in det, det)

    # T3 非零目标 + placed>0 ⇒ 绿
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=1.25, planned=4, placed=4)]))
    ok("T3 非零目标 + 已落单 ⇒ 绿", good, det)

    # T4 非零目标但本轮无事可做（planned=0，持仓在死区内）⇒ 绿（不许把稳态判红）
    good, det = S._check_signal_no_fill(_rounds([
        _r(gross=1.25, planned=0, placed=0)]))
    ok("T4 非零目标 + planned=0（死区内）⇒ 绿", good, det)

    # T5 中间的老轮（无 gross）⇒ 跳过，不判红（避免旧明细把窗口空红；最新轮有 gross）
    old = _r(ts="2026-10-28T09:00:00", gross=None, targets=40, placed=0)
    good, det = S._check_signal_no_fill(_rounds([old, _r(gross=0.0)]))
    ok("T5 中间老格式（无 gross，targets 恒 40）⇒ 不判红", good, det)
    ok("T5 叙述写明『旧格式跳过』", "旧格式跳过" in det, det)

    # T6 最新活跃轮缺 gross ⇒ 判红（防写出方回退 —— 否则判据会静默退化）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-11-01T00:00:00", gross=None, targets=40, planned=0, placed=0)]))
    ok("T6 最新活跃轮缺 gross ⇒ 红（防写出方回退）", not good, det)
    ok("T6 理由点名缺 gross", "缺 gross 字段" in det, det)

    # T7 `targets_nz` 兜底可用（gross 缺、非零目标只数在）
    good, det = S._check_signal_no_fill(_rounds([
        _r(gross=None, targets=40, planned=3, placed=0, targets_nz=5)]))
    ok("T7 仅有 targets_nz 时也能判出『有信号没落单』⇒ 红", not good, det)

    # T8 引擎没跑（无 magic_last_bar / rounds）⇒ 不适用 ⇒ 绿
    d = Path(tempfile.mkdtemp())
    good, det = S._check_signal_no_fill(d)
    ok("T8 未启用 magic 引擎 ⇒ 绿（判据不适用）", good, det)


# ---------------------------------------------------------------- ③ C10 对账空转

def _ledger_with_reconcile(rows: list[tuple[str, dict]]) -> Path:
    import duckdb                                        # noqa: PLC0415
    from live_crypto import ledger as L                  # noqa: PLC0415

    d = Path(tempfile.mkdtemp())
    led = L.Ledger(d / "ledger.duckdb")
    led.stats()                                          # 建表
    con = duckdb.connect(str(d / "ledger.duckdb"))
    try:
        for ts, detail in rows:
            con.execute("INSERT INTO reconcile VALUES (?,?,?,?,?)",
                        [ts, True, "ZERO_ANOMALY", 0, json.dumps(detail, ensure_ascii=False)])
    finally:
        con.close()
    return d / "ledger.duckdb"


def t_c10() -> None:
    print("\n== C10 对账非空转（DEF-20261031-06 ④）==")
    import duckdb                                        # noqa: PLC0415

    # V1 最近 N 条 checked.orders/trades 全 0 ⇒ 红（旧实现的真实形态）
    db = _ledger_with_reconcile([
        (f"2026-11-01T0{i}:00:00", {"checked": {"orders": 0, "trades": 0, "positions": 2},
                                    "vacuous": True}) for i in range(5)])
    con = duckdb.connect(str(db), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V1 全空转 ⇒ 红", not good, det)
    ok("V1 叙述点名 DEF 与 checked 字段", "空转" in det and "DEF-20261031-06" in det, det)

    # V2 只要有一条真的比过 ⇒ 绿（判据不许"永远红"）
    db2 = _ledger_with_reconcile([
        ("2026-11-01T01:00:00", {"checked": {"orders": 0, "trades": 0}}),
        ("2026-11-01T02:00:00", {"checked": {"orders": 6, "trades": 4}}),
    ])
    con = duckdb.connect(str(db2), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V2 混有真核对 ⇒ 绿", good, det)

    # V3 一条裁决都没有 ⇒ 红（无法判定 ≠ 通过）
    db3 = _ledger_with_reconcile([])
    con = duckdb.connect(str(db3), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V3 无裁决 ⇒ 红（不许静默放过）", not good, det)

    # V4 detail 读不懂 ⇒ 红（旧格式/坏数据不许当"比过了"）
    db4 = _ledger_with_reconcile([("2026-11-01T01:00:00", {})])
    con = duckdb.connect(str(db4), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V4 detail 无 checked 字段 ⇒ 红", not good, det)


# ---------------------------------------------------------------- ④ C11 业务空转

def _iso(ms: int) -> str:
    from datetime import timezone as _tz                     # noqa: PLC0415
    return datetime.fromtimestamp(ms / 1000, tz=_tz.utc).strftime("%Y-%m-%dT%H:%M:%S")


def t_c11() -> None:
    print("\n== C11 业务非空转（DEF-20261031-09 ②）==")
    now = int(time.time() * 1000)

    def rounds_over(hours: float, *, gross: float, planned: int = 0, step_min: int = 5):
        n = int(hours * 60 / step_min)
        return [_r(ts=_iso(now - i * step_min * 60_000), gross=gross, planned=planned,
                   placed=0) for i in range(n)]

    # I1 24h 无变化（planned 全 0、gross 恒 0）⇒ 红
    good, det = S._check_not_idle(_rounds(rounds_over(24, gross=0.0)), now_ms=now)
    ok("I1 24h 每轮 planned=0 且目标不变 ⇒ 红", not good, det)
    ok("I1 叙述指出要查 EXEC / 目标解析 / 调度器", "ADATA_CRYPTO_EXEC" in det, det)

    # I2 中间出现过下单 ⇒ 绿
    recs = rounds_over(24, gross=0.0)
    recs[10] = _r(ts=recs[10]["ts"], gross=1.5, planned=3, placed=3)
    good, det = S._check_not_idle(_rounds(recs), now_ms=now)
    ok("I2 窗口内有业务动作 ⇒ 绿", good, det)

    # I3 目标变过（gross 变化）但没下单 ⇒ 绿（不是"死住"）
    recs = rounds_over(24, gross=0.0)
    recs[5] = _r(ts=recs[5]["ts"], gross=2.5, planned=0, placed=0)
    good, det = S._check_not_idle(_rounds(recs), now_ms=now)
    ok("I3 目标变化过 ⇒ 绿（引擎在算）", good, det)

    # I4 观察窗不够（只跑了 10 分钟）⇒ 不判红（也不冒充通过）
    good, det = S._check_not_idle(_rounds(rounds_over(0.5, gross=0.0)), now_ms=now)
    ok("I4 观察窗不足 ⇒ 不判红", good, det)
    ok("I4 叙述写明『观察窗不足』", "观察窗" in det and "不足" in det, det)

    # I5 dry / exec_on=False 的轮次不算业务动作（也不该被当"死住"）
    recs = [_r(ts=_iso(now - i * 300_000), gross=0.0, exec_on=False, dry=True)
            for i in range(30)]
    good, det = S._check_not_idle(_rounds(recs), now_ms=now)
    ok("I5 EXEC=off 的轮次不进空转窗口", good, det)


# ---------------------------------------------------------------- ⑤ C1 时区

def t_c1_clock() -> None:
    print("\n== C1 心跳时区（DEF-20261031-16 ⑦ / C-07）==")
    import os                                          # noqa: PLC0415

    old = os.environ.get("ADATA_CRYPTO_EXEC")
    os.environ["ADATA_CRYPTO_EXEC"] = "on"
    try:
        import duckdb                                    # noqa: PLC0415
        from live_crypto import ledger as L              # noqa: PLC0415

        def _mk(ts_list: list[str]) -> Path:
            d = Path(tempfile.mkdtemp())
            led = L.Ledger(d / "ledger.duckdb")
            led.stats()
            con = duckdb.connect(str(d / "ledger.duckdb"))
            try:
                for ts in ts_list:
                    con.execute("INSERT INTO equity VALUES (?,?,?,?,?,?)",
                                [ts, 1000.0, 1000.0, 900.0, 0.0, 0.0])
            finally:
                con.close()
            (d / "magic_last_bar").write_text(str(int(time.time() * 1000)), encoding="utf-8")
            (d / "reconcile.json").write_text(json.dumps(
                {"zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0,
                 "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
            return d

        # H1 心跳新鲜（本地时间写、本地时间读）⇒ C1 绿
        now_local = datetime.now()
        sd = _mk([(now_local - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S"),
                  (now_local - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%S")])
        c1 = {c["id"]: c for c in S.check(sd)["checks"]}["C1"]
        ok("H1 心跳新鲜 ⇒ C1 绿", c1["ok"], c1["detail"])
        ok("H1 叙述里 last_age 是正数（本地口径）",
           "距今 -" not in c1["detail"] and "距今 -0" not in c1["detail"], c1["detail"])

        # H2 心跳停了 2 小时 ⇒ C1 **红**（旧实现：UTC 基准让它恒负 ⇒ 永久绿）
        sd2 = _mk([(now_local - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S"),
                   (now_local - timedelta(hours=2, seconds=-60)).strftime("%Y-%m-%dT%H:%M:%S")])
        c1b = {c["id"]: c for c in S.check(sd2)["checks"]}["C1"]
        ok("H2 心跳停 2 小时 ⇒ C1 红（修前的假绿面）", not c1b["ok"], c1b["detail"])

        # H3 时间戳在未来（时区/时钟不一致）⇒ 判红，不许因"负老化"算通过
        fut = (now_local + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S")
        sd3 = _mk([fut, fut])
        c1c = {c["id"]: c for c in S.check(sd3)["checks"]}["C1"]
        ok("H3 时间戳在未来 ⇒ C1 红（时钟/时区不一致）", not c1c["ok"], c1c["detail"])
        ok("H3 叙述写明『时间戳在未来』", "时间戳在未来" in c1c["detail"], c1c["detail"])
    finally:
        if old is None:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        else:
            os.environ["ADATA_CRYPTO_EXEC"] = old


def main() -> int:
    print("== selfcheck 业务判据（C7 / C10 / C11 / C1 时区）==")
    t_c7()
    t_c10()
    t_c11()
    t_c1_clock()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
