# -*- coding: utf-8 -*-
r"""test_state_hygiene.py —— `/state` 卷产物白名单判据（`DEF-20261111-21` acceptance ⑥）。

跑法：`%PY% apps\live_crypto\tests\test_state_hygiene.py`（离线，秒级）

## 钉的是什么

2026-11-11 事故里生产 `/state` 多出一个手建 `probe/` 目录（探针脚本），同目录还躺着 15 个
2026-10-28 的 `_` 前缀遗留文件 —— **当时没有任何判据能发现它们**。本判据：出现白名单外条目
⇒ **P12 blocked 并点名**。

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| H1 | 干净卷 ⇒ ok | 把白名单判据删掉 ⇒ H2 红 |
| H2 | 放一个 `probe_x.py` ⇒ **blocked 且点名** | 改成 warn/pass ⇒ H2 红 |
| H3 | 删掉它 ⇒ 回到 ok（红→绿） | 判据缓存结果 ⇒ H3 红 |
| H4 | 缺 `ledger.duckdb` ⇒ **warn 且点名**（不是绿） | 把缺失当通过 ⇒ H4 红 |
| H5 | 0 字节文件 ⇒ warn 点名 | 同上 |
| H6 | 目录不存在 ⇒ unknown（判不了 ≠ 通过） | 返回 ok ⇒ H6 红 |
| H7 | 事故形态：`probe/` **目录** ⇒ blocked；`magic_work/`/`_archive/`/`strategies/` 放行 | 把目录一律放行 ⇒ H7 红 |
| H8 | 形态白名单：`active_strategy.json.bak-20261109`、`ledger.duckdb-wal`、`x.tmp` 放行；`active_strategy.json.bak-evil` ⇒ blocked | 放宽成前缀匹配 ⇒ H8 红 |
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import preflight as PF                          # noqa: E402

PASS = FAIL = 0


def _ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def _clean_state(root: Path) -> Path:
    """造一个"白名单内"的卷（只造名字，内容不关心 —— 语义归各自检查）。"""
    st = root / "state_crypto"
    st.mkdir(parents=True, exist_ok=True)
    for n in ("ledger.duckdb", "active_strategy.json", "version.json", "version.prev.json",
              "reconcile.json", "accepted_gaps.json", "selfcheck_alert.json",
              "heartbeat.json", "margin_mode.json", "liquidity.json",
              "liquidity_volumes.json", "magic_rounds.jsonl", "magic_last_bar",
              "magic_last_action.json", "magic.lock", "intraday_last_bar",
              "scheduler.lock", "scheduler.log", "funding_cache.parquet",
              "funding_meta.json", "funding_cursor", "funding_last_date",
              "funding_sync_ok_at", "metrics_seed.parquet", "metrics_cache.parquet",
              "metrics_meta.json", "probe_guard.jsonl", "exec_engine_creds.jsonl"):
        (st / n).write_text("x", encoding="utf-8")
    for d in ("magic_work", "strategies", "_archive"):
        (st / d).mkdir(exist_ok=True)
    return st


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_state_hyg_"))
    st = _clean_state(tmp)

    print("\n== H1 干净卷 ⇒ ok ==")
    c1 = PF.check_state_hygiene(st)
    _ok("H1 白名单内 ⇒ ok", c1["state"] == "ok", c1)

    print("\n== H2/H3 外来的文件 ⇒ blocked 且点名；删掉 ⇒ 绿 ==")
    (st / "probe_x.py").write_text("print(1)", encoding="utf-8")
    c2 = PF.check_state_hygiene(st)
    _ok("H2 出现白名单外文件 ⇒ blocked", c2["state"] == "blocked", c2["state"])
    _ok("H2b 点名了那个文件", "probe_x.py" in str(c2.get("detail")), c2.get("detail"))
    (st / "probe_x.py").unlink()
    c3 = PF.check_state_hygiene(st)
    _ok("H3 删掉 ⇒ 回到 ok（红→绿）", c3["state"] == "ok", c3)

    print("\n== H4/H5 白名单内缺失 / 0 字节 ⇒ warn 点名（不判绿）==")
    (st / "ledger.duckdb").unlink()
    c4 = PF.check_state_hygiene(st)
    _ok("H4 缺 ledger.duckdb ⇒ warn（不是 ok）", c4["state"] == "warn", c4["state"])
    _ok("H4b 点名缺失项", "ledger.duckdb" in str(c4.get("detail")), c4.get("detail"))
    (st / "ledger.duckdb").write_text("x", encoding="utf-8")
    (st / "heartbeat.json").write_text("", encoding="utf-8")
    c5 = PF.check_state_hygiene(st)
    _ok("H5 0 字节文件 ⇒ warn 点名", c5["state"] == "warn"
        and "heartbeat.json" in str(c5.get("detail")), c5)
    (st / "heartbeat.json").write_text("x", encoding="utf-8")

    print("\n== H6 目录不存在 ⇒ unknown（判不了 ≠ 通过）==")
    c6 = PF.check_state_hygiene(tmp / "nope")
    _ok("H6 缺卷 ⇒ unknown", c6["state"] == "unknown", c6["state"])

    print("\n== H7 事故形态：probe/ 目录 ⇒ blocked；约定目录放行 ==")
    (st / "probe").mkdir()
    c7 = PF.check_state_hygiene(st)
    _ok("H7 手建 probe/ 目录 ⇒ blocked 并点名", c7["state"] == "blocked"
        and "probe" in str(c7.get("detail")), c7.get("detail"))
    (st / "probe").rmdir()
    c7b = PF.check_state_hygiene(st)
    _ok("H7b 删掉 ⇒ ok（约定目录 magic_work/_archive/strategies 都放行）",
        c7b["state"] == "ok", c7b)

    print("\n== H8 形态白名单：备份/ wal / tmp 放行，但**日期**必须真像日期 ==")
    for n in ("active_strategy.json.bak-20261109", "ledger.duckdb-wal", "atomic.tmp"):
        (st / n).write_text("x", encoding="utf-8")
    c8 = PF.check_state_hygiene(st)
    _ok("H8 三个形态都放行", c8["state"] == "ok", c8)
    (st / "active_strategy.json.bak-evil").write_text("x", encoding="utf-8")
    c8b = PF.check_state_hygiene(st)
    _ok("H8b `bak-evil` 不在形态白名单 ⇒ blocked",
        c8b["state"] == "blocked", c8b.get("detail"))

    print("\n== H9 接线：preflight() 的 checks 里真的有 P12 ==")
    ids = [c["id"] for c in PF.preflight(state=st)["checks"]]
    _ok("H9 preflight 输出含 P12", any(str(i).startswith("P12") for i in ids), ids)

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
