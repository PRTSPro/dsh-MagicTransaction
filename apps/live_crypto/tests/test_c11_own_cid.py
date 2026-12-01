# -*- coding: utf-8 -*-
"""DEF-20261113-12 回归：C11 台账兜底**只认本系统 cid**（外部单不许清零空窗）。

## 病灶（出单实据）

`selfcheck._idle_ext_last_ms` 取 `SELECT max(intent_ts) FROM orders`（全表）当"最后一次业务动作"。
2026-11-13 外部手工/测试单 `2026-11-13-BTCUSDT-040523A-1`（6 笔 BTC 微单）也进了 `orders`
⇒ C11 报「连续空决策点 0」，而按本系统前缀过滤后真实空窗起点是 `2026-11-06T00:31:24Z`
⇒ 约 44 个 4h 决策点，**本该报黄**。

## 锁死什么（每条都能变红）

* 本系统 cid 两种历史写法（带 `HHMMSS` tag / 不带）都算"自己"；
* 外部前缀（`2026-11-13-...`，第一段 4 位数字）不算；
* 两类并存时，兜底值 = **本系统**那条（不是更晚的外部那条）；
* 只有外部单 ⇒ **没有业务动作**（返回 None，不许拿外部单充数）；
* 老台账没有 `client_order_id` 列 ⇒ 显式降级并在 note 里留痕（不静默当"已过滤"）。

## 负例（去掉过滤必须红）

把 `_idle_ext_last_ms` 里的 `WHERE regexp_matches(...)` 去掉（回到 `SELECT max(intent_ts)`）
⇒ 用例 A2 立刻红：返回的会是外部单 `2026-11-13T04:20:13`，而不是本系统 `2026-11-06T00:31:24`。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_c11_own_cid.py`
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import duckdb  # noqa: E402

from live_crypto import executor as EX  # noqa: E402
from live_crypto import selfcheck as SC  # noqa: E402

PASS = FAIL = 0


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


OWN = "20261106-STXUSDT-001500-1"      # 本系统（带 tag）
OWN_OLD = "20261106-STXUSDT-1"         # 本系统（旧写法，无 tag）
EXT = "2026-11-13-BTCUSDT-040523A-1"   # 外部/手工/测试单


def _state(rows: list[tuple[str | None, str]], *, with_col: bool = True) -> Path:
    d = Path(tempfile.mkdtemp(prefix="_c11_cid_")) / "state"
    d.mkdir(parents=True)
    con = duckdb.connect(str(d / "ledger.duckdb"))
    if with_col:
        con.execute("CREATE TABLE orders (client_order_id VARCHAR, intent_ts TIMESTAMP)")
        for cid, ts in rows:
            con.execute("INSERT INTO orders VALUES (?, ?)", [cid, ts])
    else:                                   # 老台账：没有 client_order_id 列
        con.execute("CREATE TABLE orders (intent_ts TIMESTAMP)")
        for _cid, ts in rows:
            con.execute("INSERT INTO orders VALUES (?)", [ts])
    con.close()
    return d


def main() -> int:
    print("[1] cid 形状判定（唯一来源 = executor.SYSTEM_CID_PATTERN）")
    for cid, want in [(OWN, True), (OWN_OLD, True), (EXT, False),
                      (None, False), ("", False), ("20261106-STXUSDT", False)]:
        got = EX.is_system_cid(cid)
        chk(got is want, f"is_system_cid({cid!r}) == {want}", got)

    print("[2] 两类并存 ⇒ 兜底取本系统那条（A2 就是负例锚点）")
    st = _state([(OWN, "2026-11-06 00:31:24"), (EXT, "2026-11-13 04:20:13")])
    got = SC._idle_ext_last_ms(st)
    chk(got["ts_ms"] == SC._ms_of("2026-11-06 00:31:24"),
        "A2 返回本系统 2026-11-06T00:31:24（不是外部 11-13）", got)
    chk("本系统单" in str(got["src"]), "A2 来源叙述标明「本系统单」", got.get("src"))

    print("[3] 只有外部单 ⇒ 没有业务动作（不许拿外部单充数）")
    st = _state([(EXT, "2026-11-13 04:20:13")])
    got = SC._idle_ext_last_ms(st)
    chk(got["ts_ms"] is None, "A3 ts_ms 为 None", got)
    chk("台账无本系统下单记录" in str(got["note"]), "A3 note 说明「无本系统下单记录」", got.get("note"))

    print("[4] 旧写法（无 tag）照样认")
    st = _state([(OWN_OLD, "2026-11-06 00:31:24")])
    got = SC._idle_ext_last_ms(st)
    chk(got["ts_ms"] == SC._ms_of("2026-11-06 00:31:24"), "A4 旧写法 cid 被认可", got)

    print("[5] 老台账没有 client_order_id 列 ⇒ 显式降级 + 留痕")
    st = _state([(None, "2026-11-13 04:20:13")], with_col=False)
    got = SC._idle_ext_last_ms(st)
    chk(got["ts_ms"] == SC._ms_of("2026-11-13 04:20:13"), "A5 降级后仍给出下界", got)
    chk("无法排除外部单" in str(got["note"]), "A5 note 明写无法排除外部单（不静默）", got.get("note"))

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
