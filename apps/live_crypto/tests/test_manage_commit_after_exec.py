# -*- coding: utf-8 -*-
r"""test_manage_commit_after_exec.py —— W57（2026-12-28）manage_state 的 commit 顺序回归。

跑法：`%PY% apps\live_crypto\tests\test_manage_commit_after_exec.py`（rc=0 全绿 / rc=1 有 FAIL）

## 病灶（W56 留的已知风险）

`magic.run_round` 旧顺序：`run_live_manage(commit=True)` **先**写 `manage_state.json`，
**再** `ex.execute()` 下单 ⇒ 下单被拒 / 失败时 state 仍记 trimmed ⇒ 下一轮同一仓位段
不再触发 ⇒ **永久漏掉这次减档**。

修法（先 execute、后 commit）：`run_live_manage(..., defer_commit=True)` 只算不写；
`ex.execute()` 之后 `trims_after_exec` 只挑 `placed` 里 `status == FILLED` 的；
`commit_manage_trims` 只把成交的写盘（幂等、只加不删）。被拒 / 失败不写 ⇒ 下轮重试。

| id | 断言 | 能变红的变异 |
|:--|:--|:--|
| C1 | defer_commit=True 只算不写（state 文件不存在、state_pending=1） | 删 defer 分支改回下单前落盘 |
| C2 | 被拒 / 失败 / 非 FILLED / dry 占位 / plan_skipped / 错 side ⇒ 不提交、不写盘；下轮仍触发 | 只要 new_trims 就提交 |
| C3 | FILLED ⇒ 提交写盘；重新加载后同一仓位段不再触发 | 不写盘 / 提交条件写反 |
| C4 | 多减档部分成交：只提交 FILLED 的，被拒的下轮仍可提交 | 整轮一刀切（全提交或全不提交） |
| C5 | 只加不删、幂等：已有 trimmed 保留；重复提交不重复计数；空提交不碰文件 | 直接覆盖整份 / 重复 append |
| C6 | 变异对照：旧写法（未 defer）在被拒场景**会**写死 trimmed（永久漏减） | — |
| C7 | 静态锚：run_round 里 `run_live_manage(... defer_commit=True)`；`ex.execute(` < `trims_after_exec(` < `commit_manage_trims(` | 删 defer_commit / 把提交挪回 execute 前 |
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import magic as M                                # noqa: E402
from live_crypto import manage_live as ML                         # noqa: E402
from strategy.loader import load                                  # noqa: E402

FAIL = 0
PASS = 0


def _check(name: str, cond, detail: str = "") -> None:
    global FAIL, PASS
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"：{detail}" if detail else ""))


V1 = (REPO / "apps" / "strategy" / "examples" / "crypto" / "magic_isoI_momo"
      / "crypto_magic_isoI_momo_v1.py")


def _pos(sym="TESTUSDT", amt=-10.0, ep=100.0, lev=2.0, margin=450.0):
    return {"symbol": sym, "positionAmt": str(amt), "entryPrice": str(ep),
            "markPrice": "0", "leverage": str(lev), "positionInitialMargin": str(margin)}


def _doc(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    st = load(str(V1))
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        mk_args = lambda sp: dict(                                  # noqa: E731
            strategy=st, positions=[_pos()], marks={"TESTUSDT": 90.0},
            entry_times={"TESTUSDT": "2026-12-26T00:00:00"},
            state_path=sp, today="2026-12-27T12:00:00", commit=True,
            strategy_name="crypto_magic_isoI_momo_v1")

        # ── C1 defer_commit：只算不写 ──
        print("=== C1 defer_commit=True 只算不写 ===")
        sp = td / "manage_state.json"
        args = mk_args(sp)
        r = ML.run_live_manage(**args, defer_commit=True)
        _check("C1a 触发 1 条减档（v1 short 浮盈 11% > 2.17%）",
               len(r["new_trims"]) == 1, str(r.get("new_trims")))
        _check("C1b defer_commit 不写盘（state 文件不存在）", not sp.exists())
        _check("C1c state_saved=False / state_pending=1 / trimmed_n=0",
               r.get("state_saved") is False and r.get("state_pending") == 1
               and r.get("trimmed_n") == 0,
               f"saved={r.get('state_saved')} pending={r.get('state_pending')} "
               f"trimmed_n={r.get('trimmed_n')}")
        tr = r["new_trims"][0]
        info_placed = [{"symbol": "TESTUSDT", "status": "placed", "side": "BUY",
                        "notional": 33.3, "close_frac": tr.get("close_frac")}]

        # ── C2 被拒/失败/非 FILLED/... ⇒ 不提交、不写盘；下轮仍触发 ──
        print("=== C2 未成交形态 ⇒ 不提交、不写盘 ===")
        neg_cases = [
            ("rejected(placed 空)", info_placed, [], "not_placed"),
            ("failed(placed 空)", info_placed, [], "not_placed"),
            ("status_NEW", info_placed,
             [{"symbol": "TESTUSDT", "side": "BUY", "qty": "5", "cid": "c1",
               "status": "NEW"}], "status_NEW"),
            ("status_UNKNOWN", info_placed,
             [{"symbol": "TESTUSDT", "side": "BUY", "qty": "5", "cid": "c2"}], "status_UNKNOWN"),
            ("dry_run 占位", info_placed,
             [{"symbol": "TESTUSDT", "side": "BUY", "status": "FILLED", "dry_run": True}],
             "dry_run_placeholder"),
            ("plan_skipped", [{"symbol": "TESTUSDT", "status": "skipped", "why": "无持仓"}],
             [{"symbol": "TESTUSDT", "side": "BUY", "status": "FILLED"}], "plan_skipped"),
            ("错 side（SELL≠BUY）", info_placed,
             [{"symbol": "TESTUSDT", "side": "SELL", "status": "FILLED"}], "not_placed"),
            ("缺 plan info", [], [{"symbol": "TESTUSDT", "side": "BUY", "status": "FILLED"}],
             "no_plan_info"),
        ]
        for nm, info, placed, want_why in neg_cases:
            committed, uncommitted = ML.trims_after_exec([tr], info, placed)
            _check(f"C2a {nm} ⇒ committed=[]", committed == [], str(committed))
            _check(f"C2b {nm} ⇒ uncommitted.why={want_why}",
                   len(uncommitted) == 1 and uncommitted[0].get("why") == want_why,
                   str(uncommitted))
            c = ML.commit_manage_trims(sp, committed)
            _check(f"C2c {nm} ⇒ commit_manage_trims 不写盘",
                   c.get("saved") is False and c.get("added") == 0 and not sp.exists(), str(c))
        # 被拒之后下一轮：同一仓位段仍触发（会重试）
        r_retry = ML.run_live_manage(**args, defer_commit=True)
        _check("C2d 被拒后下一轮仍触发（重试，不是永久漏掉）",
               len(r_retry["new_trims"]) == 1, str(r_retry.get("new_trims")))

        # ── C3 FILLED ⇒ 提交写盘；重新加载后不重复 ──
        print("=== C3 FILLED ⇒ 提交写盘 + 重新加载不重复 ===")
        placed_ok = [{"symbol": "TESTUSDT", "side": "BUY", "qty": "5", "cid": "cid-ok-1",
                      "exch_order_id": 901, "status": "FILLED", "price": 90.0}]
        committed, uncommitted = ML.trims_after_exec([tr], info_placed, placed_ok)
        _check("C3a FILLED ⇒ committed=1 / uncommitted=0",
               len(committed) == 1 and not uncommitted, f"{committed} / {uncommitted}")
        c = ML.commit_manage_trims(sp, committed, strategy_name="crypto_magic_isoI_momo_v1")
        _check("C3b 写盘成功 saved=True added=1 trimmed_n=1",
               c.get("saved") is True and c.get("added") == 1 and c.get("trimmed_n") == 1,
               str(c))
        doc = _doc(sp)
        t0 = (doc.get("trimmed") or [{}])[0]
        _check("C3c 文件里有该 trimmed（symbol/entry_time/scale≈2/3）",
               len(doc.get("trimmed") or []) == 1 and t0.get("symbol") == "TESTUSDT"
               and t0.get("entry_time") == "2026-12-26T00:00:00"
               and abs(float(t0.get("scale") or 0) - (1 - 1 / 3)) < 1e-6, str(doc)[:400])
        r_after = ML.run_live_manage(**args, defer_commit=True)
        _check("C3d 重新加载后同一仓位段不再触发（new_trims=0）",
               len(r_after["new_trims"]) == 0 and len(r_after["decisions"]) == 0,
               str(r_after.get("new_trims")))

        # ── C4 多减档部分成交：只提交 FILLED 的 ──
        print("=== C4 多减档部分成交：逐条判定 ===")
        tr_a = {"symbol": "AAAUSDT", "entry_time": "2026-12-01T00:00:00",
                "close_frac": 1 / 3, "scale": 2 / 3, "note": "减档", "at": "2026-12-28T00:00:00"}
        tr_b = {"symbol": "BBBUSDT", "entry_time": "2026-12-02T00:00:00",
                "close_frac": 0.5, "scale": 0.5, "note": "减档", "at": "2026-12-28T00:00:00"}
        info2 = [{"symbol": "AAAUSDT", "status": "placed", "side": "BUY"},
                 {"symbol": "BBBUSDT", "status": "placed", "side": "SELL"}]
        placed2 = [{"symbol": "AAAUSDT", "side": "BUY", "status": "FILLED", "cid": "a1"},
                   {"symbol": "BBBUSDT", "side": "SELL", "status": "FILLED", "cid": "b1",
                    "dry_run": True}]
        com, unc = ML.trims_after_exec([tr_a, tr_b], info2, placed2)
        _check("C4a 只提交 AAA（FILLED），BBB（dry 占位）进 uncommitted",
               [x["symbol"] for x in com] == ["AAAUSDT"]
               and [x["symbol"] for x in unc] == ["BBBUSDT"]
               and unc[0].get("why") == "dry_run_placeholder", f"{com} / {unc}")
        sp4 = td / "multi_state.json"
        c4 = ML.commit_manage_trims(sp4, com)
        names = [x["symbol"] for x in (_doc(sp4).get("trimmed") or [])]
        _check("C4b 盘上只有 AAA；BBB 未写（下轮重试）",
               c4.get("added") == 1 and names == ["AAAUSDT"], str(names))

        # ── C5 只加不删 + 幂等 + 空提交不碰文件 ──
        print("=== C5 只加不删 / 幂等 / 空提交不碰文件 ===")
        sp5 = td / "existing_state.json"
        old_doc = {
            "schema": 1, "strategy": "crypto_magic_isoI_momo_v1",
            "updated_at": "2026-12-27T16:02:17",
            "trimmed": [{
                "symbol": "1000PEPEUSDT", "entry_time": "2026-12-19T12:02:02",
                "scale": 0.6666666667000001, "close_frac": 0.3333333333,
                "note": "减档 0.3333", "at": "2026-12-27T16:00:00"}],
        }
        sp5.write_text(json.dumps(old_doc, ensure_ascii=False, indent=1), encoding="utf-8")
        old_entry = dict(old_doc["trimmed"][0])
        h_before = _sha(sp5)
        c0 = ML.commit_manage_trims(sp5, [])
        _check("C5a 空提交 ⇒ saved=False 且文件字节不变（sha 相同）",
               c0.get("saved") is False and _sha(sp5) == h_before, str(c0))
        new_tr = {"symbol": "AAAUSDT", "entry_time": "2026-12-28T00:00:00",
                  "scale": 0.5, "close_frac": 0.5, "note": "x", "at": "2026-12-28T00:00:00"}
        c1 = ML.commit_manage_trims(sp5, [new_tr])
        doc5 = _doc(sp5)
        by_sym = {x["symbol"]: x for x in (doc5.get("trimmed") or [])}
        _check("C5b 新提交追加（trimmed_n=2），已有 1000PEPE 记录逐字段不变",
               c1.get("added") == 1 and c1.get("trimmed_n") == 2
               and by_sym.get("1000PEPEUSDT") == old_entry, str(doc5)[:500])
        c2 = ML.commit_manage_trims(sp5, [new_tr])
        _check("C5c 同键重复提交幂等（added=0 saved=False，条数仍 2）",
               c2.get("added") == 0 and c2.get("saved") is False
               and c2.get("trimmed_n") == 2, str(c2))
        try:
            ML.commit_manage_trims(sp5, [{"symbol": "XUSDT"}])
            _check("C5d 缺 entry_time ⇒ 抛 ManageStateError（fail-closed）", False, "没有抛")
        except ML.ManageStateError:
            _check("C5d 缺 entry_time ⇒ 抛 ManageStateError（fail-closed）", True)

        # ── C6 变异对照：旧写法（未 defer）在被拒场景会写死 trimmed ──
        print("=== C6 变异对照：旧行为（未 defer）在被拒时会永久漏减 ===")
        sp6 = td / "old_behavior.json"
        a6 = mk_args(sp6)
        r6 = ML.run_live_manage(**a6)                 # 旧写法：commit=True 立即写盘
        _check("C6a 旧写法：还没 execute 就已落盘 trimmed（C1b 在其上必红）",
               sp6.exists() and len(_doc(sp6).get("trimmed") or []) == 1,
               "state 文件没出现")
        # 模拟 execute 被拒（placed=[]）；旧写法 state 已记 trimmed ⇒ 下一轮不再触发
        r6b = ML.run_live_manage(**a6)
        _check("C6b 旧写法：被拒后下一轮 new_trims=0（永久漏掉这次减档）",
               len(r6b["new_trims"]) == 0, str(r6b.get("new_trims")))

        # ── C7 静态锚：magic.run_round 的接线顺序 ──
        print("=== C7 静态锚：run_round 接线顺序 ===")
        src = inspect.getsource(M.run_round)
        _check("C7a run_live_manage 调用带 defer_commit=True",
               "defer_commit=True" in src, "缺 defer_commit=True")
        _check("C7b commit 参数走 _mg_commit（不是写死 commit=True）",
               "commit=_mg_commit" in src, "缺 commit=_mg_commit")
        # ⚠️ 注释里也写了 `ex.execute()` / `run_live_manage(` ⇒ 锚定**真实调用**（带赋值前缀），
        #    避免命中注释（首跑实测踩到：find("ex.execute(") 命中的是 W57 说明注释）。
        i_mg = src.find("_manage_live.run_live_manage(")
        i_ex = src.find("r = ex.execute(")
        i_te = src.find("_manage_live.trims_after_exec(")
        i_cm = src.find("_manage_live.commit_manage_trims(")
        _check("C7c 顺序：run_live_manage < ex.execute < trims_after_exec < commit_manage_trims",
               -1 < i_mg < i_ex < i_te < i_cm, f"{i_mg} / {i_ex} / {i_te} / {i_cm}")

    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
