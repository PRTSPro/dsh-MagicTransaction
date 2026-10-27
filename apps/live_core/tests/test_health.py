# -*- coding: utf-8 -*-
r"""test_health.py —— `live_core` 的离线自测（不联网、不读生产台账）。

跑法：`%PY% apps\live_core\tests\test_health.py`（rc=0 全绿）

判据取向：**每一条 Health 判据都要有一个能变红的负例** ——
把实现改回"总是 healthy"，本文件必须红。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import health, version  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def make_ledger(p: Path, tables: bool = True) -> None:
    import duckdb

    con = duckdb.connect(str(p))
    if tables:
        con.execute("CREATE TABLE accounts (strategy VARCHAR, initial_capital DOUBLE)")
        con.execute("INSERT INTO accounts VALUES ('t', 100000.0)")
    con.close()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="live_core_"))
    try:
        print("=== live_core 自测 ===")
        st = tmp / "state"
        st.mkdir()

        # ── version ────────────────────────────────────────────────
        r1 = version.record_start("ashare", image="img:v1", git_sha="abc123", state=st)
        chk("版本文件已写", (st / "version.json").exists(), True)
        chk("role 记录", r1["role"], "ashare")
        chk("首次无 prev", version.previous(st), None)
        r2 = version.record_start("ashare", image="img:v2", git_sha="def456", state=st)
        prev = version.previous(st)
        chk("第二次启动滚动 prev", (prev or {}).get("image"), "img:v1")
        chk("当前版本是新的", r2["image"], "img:v2")

        # ── health 全绿路径 ─────────────────────────────────────────
        make_ledger(st / "live.duckdb")
        health.beat(st, "t")
        rc = health.check("ashare", st, no_business=True)
        chk("全绿 rc=0", rc, 0)

        # ── H1 role 不符（两个实盘状态卷混用）─────────────────────
        rc = health.check("crypto", st, no_heartbeat=True)
        chk("H1 role 不符 ⇒ rc=1", rc, 1)

        # ── H1 版本清单缺失 ────────────────────────────────────────
        st2 = tmp / "s2"
        st2.mkdir()
        make_ledger(st2 / "live.duckdb")
        health.beat(st2)
        chk("H1 缺版本 ⇒ rc=1", health.check("ashare", st2), 1)

        # ── H3 台账缺失 / 为空库 ───────────────────────────────────
        st3 = tmp / "s3"
        st3.mkdir()
        version.record_start("ashare", image="x", state=st3)
        health.beat(st3)
        chk("H3 缺台账 ⇒ rc=1", health.check("ashare", st3), 1)
        make_ledger(st3 / "live.duckdb", tables=False)
        chk("H3 空库 ⇒ rc=1", health.check("ashare", st3), 1)

        # ── H3 坏文件（截断）⇒ rc=1，不许判成 healthy ─────────────
        st4 = tmp / "s4"
        st4.mkdir()
        version.record_start("ashare", image="x", state=st4)
        health.beat(st4)
        (st4 / "live.duckdb").write_bytes(b"not a database at all")
        chk("H3 损坏台账 ⇒ rc=1", health.check("ashare", st4), 1)

        # ── H4 心跳过期 ────────────────────────────────────────────
        st5 = tmp / "s5"
        st5.mkdir()
        version.record_start("ashare", image="x", state=st5)
        make_ledger(st5 / "live.duckdb")
        (st5 / "heartbeat.json").write_text(
            json.dumps({"ts": time.time() - 7200}), encoding="utf-8")
        chk("H4 心跳过期 ⇒ rc=1", health.check("ashare", st5, max_beat_age_s=3600), 1)
        chk("H4 --no-heartbeat 可跳过",
            health.check("ashare", st5, no_heartbeat=True, no_business=True), 0)

        # ── H5 对账（仅 crypto）────────────────────────────────────
        st6 = tmp / "s6"
        st6.mkdir()
        version.record_start("crypto", image="x", state=st6)
        make_ledger(st6 / "ledger.duckdb")
        health.beat(st6)
        chk("H5 未跑过对账 ⇒ rc=1", health.check("crypto", st6), 1)
        (st6 / "reconcile.json").write_text(
            json.dumps({"zero_anomaly": True, "verdict": "ZERO_ANOMALY"}), encoding="utf-8")
        chk("H5 零异常 ⇒ rc=0", health.check("crypto", st6, no_business=True), 0)
        (st6 / "reconcile.json").write_text(
            json.dumps({"zero_anomaly": False, "verdict": "ANOMALIES", "n_anomalies": 3}),
            encoding="utf-8")
        chk("H5 有异常 ⇒ rc=1", health.check("crypto", st6), 1)

        # ── ashare 不判 H5（不该被 crypto 的判据拖红）──────────────
        chk("ashare 无 reconcile 也 healthy",
            health.check("ashare", st5, no_heartbeat=True, no_business=True), 0)

        print(f"=== {_pass} PASS / {_fail} FAIL ===")
        return 1 if _fail else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
