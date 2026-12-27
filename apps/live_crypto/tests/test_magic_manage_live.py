# -*- coding: utf-8 -*-
r"""test_magic_manage_live.py —— W55（2026-12-27）live magic 路径 manage(ctx) + trimmed 持久化回归。

跑法：`%PY% apps\live_crypto\tests\test_magic_manage_live.py`（rc=0 全绿 / rc=1 有 FAIL）

| id | 断言 | 能变红的变异 |
|:--|:--|:--|
| M1 | `entry_times_from_fills`：开→加→减（不归零）不改起点；归零后再开 = 新起点；翻向 = 新起点 | 把段起点实现改成"每次成交都重置"或"永不归零" |
| M2 | v1 的 `manage(ctx)` 由本模块调用：short 浮盈 ≥ 2.17% 触发 `ctx.reduce`（close_frac=1/3, reduce_only=True） | 删掉 `strategy.manage(ctx)` 调用 / 改错 ctx 契约 |
| M3 | `trimmed` 持久化到 `manage_state.json`；**重启**（重新 load_state）后同一 `(symbol, entry_time)` 不再触发 | 不写盘 / 写盘后不读回 ⇒ 第二次会再触发 |
| M4 | 新仓位段（entry_time 变了）可以再次触发；`commit=False`（dry）不落盘、不记 trimmed | 把 dry 也提交 / trimmed 用 symbol 作 key（不分仓位段） |
| M5 | `merge_trim_plans`：减档单 reduce_only=True、名义=|持仓|×价×frac、方向随多空；已有同向更大的计划则沿用；反向（加仓）计划被替换 | 不产出 reduce_only / 不替换加仓计划 / 少乘 frac |
| M6 | 状态文件损坏 ⇒ 抛 `ManageStateError`（fail-closed，不当空状态重减） | 读坏了静默返回空 |
"""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import manage_live as ML                       # noqa: E402
from strategy.loader import load                                # noqa: E402

FAIL = 0
PASS = 0


def _check(name: str, cond, detail: str = "") -> None:
    global FAIL, PASS
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"：{detail}" if detail else ""))


V1 = REPO / "apps" / "strategy" / "examples" / "crypto" / "magic_isoI_momo" / "crypto_magic_isoI_momo_v1.py"


def _pos(sym="TESTUSDT", amt=-10.0, ep=100.0, lev=2.0, margin=450.0):
    return {"symbol": sym, "positionAmt": str(amt), "entryPrice": str(ep),
            "markPrice": "0", "leverage": str(lev), "positionInitialMargin": str(margin)}


def main() -> int:
    print("=== M1 entry_times_from_fills ===")
    fills = [
        {"trade_id": 1, "symbol": "AAAUSDT", "side": "SELL", "qty": 10, "ts": "2026-12-01T00:00:00"},
        {"trade_id": 2, "symbol": "AAAUSDT", "side": "SELL", "qty": 5, "ts": "2026-12-02T00:00:00"},
        {"trade_id": 3, "symbol": "AAAUSDT", "side": "BUY", "qty": 3, "ts": "2026-12-03T00:00:00"},
        {"trade_id": 4, "symbol": "BBBUSDT", "side": "BUY", "qty": 2, "ts": "2026-12-01T04:00:00"},
        {"trade_id": 5, "symbol": "BBBUSDT", "side": "SELL", "qty": 2, "ts": "2026-12-02T04:00:00"},
        {"trade_id": 6, "symbol": "BBBUSDT", "side": "SELL", "qty": 1, "ts": "2026-12-05T04:00:00"},
    ]
    et = ML.entry_times_from_fills(fills)
    _check("M1a 同向加仓/减仓不重置起点", et.get("AAAUSDT") == "2026-12-01T00:00:00", str(et))
    _check("M1b 归零后再开 = 新起点", et.get("BBBUSDT") == "2026-12-05T04:00:00", str(et))

    print("=== M2/M3/M4 v1 manage + 持久化/重启 ===")
    st = load(str(V1))
    _check("M2a 注册件 v1 有 manage", callable(getattr(st, "manage", None)))
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "manage_state.json"
        args = dict(strategy=st, positions=[_pos()], marks={"TESTUSDT": 90.0},
                    entry_times={"TESTUSDT": "2026-12-26T00:00:00"},
                    state_path=sp, today="2026-12-27T12:00:00", commit=True,
                    strategy_name="crypto_magic_isoI_momo_v1")
        r1 = ML.run_live_manage(**args)
        _check("M2b 空状态下一次触发（short 100→90 = +11% > 2.17%）",
               len(r1["new_trims"]) == 1, str(r1.get("new_trims")))
        d = (r1.get("decisions") or [{}])[0]
        _check("M2c 减档决策 close_frac=1/3, reduce_only=True, action=buy(short 减仓)",
               abs(float(d.get("close_frac") or 0) - 1 / 3) < 1e-6
               and d.get("reduce_only") is True and d.get("action") == "buy", str(d))
        _check("M3a 状态文件已写盘", sp.exists())
        doc = json.loads(sp.read_text(encoding="utf-8"))
        _check("M3b 文件里有 trimmed 记录（symbol/entry_time/scale≈2/3）",
               len(doc.get("trimmed") or []) == 1
               and abs(float(doc["trimmed"][0]["scale"]) - (1 - 1 / 3)) < 1e-6, str(doc)[:300])
        # 模拟「容器重启」：重新走 load_state → 同一 (symbol, entry_time) 不许再触发
        r2 = ML.run_live_manage(**{**args, "today": "2026-12-27T16:00:00"})
        _check("M3c 重启后同一仓位段不再触发（不重复减档）",
               len(r2["new_trims"]) == 0 and len(r2["decisions"]) == 0,
               str(r2.get("new_trims")))
        # 新仓位段（entry_time 变了）→ 可以再次触发
        r3 = ML.run_live_manage(**{**args, "entry_times": {"TESTUSDT": "2026-12-27T16:00:00"},
                                   "today": "2026-12-28T00:00:00"})
        _check("M4a 新 entry_time（新仓位段）可再次触发",
               len(r3["new_trims"]) == 1, str(r3.get("new_trims")))
        # dry：不落盘、不记 trimmed
        with tempfile.TemporaryDirectory() as td2:
            sp2 = Path(td2) / "manage_state.json"
            r4 = ML.run_live_manage(**{**args, "state_path": sp2, "commit": False})
            _check("M4b dry(commit=False) 仍报告 new_trims", len(r4["new_trims"]) == 1)
            _check("M4c dry 不写盘", not sp2.exists())

    print("=== M5 merge_trim_plans ===")
    positions = [_pos(amt=-10.0, ep=100.0)]  # short notional=1000 @ px=100
    plans, info = ML.merge_trim_plans([], [{"symbol": "TESTUSDT", "close_frac": 1 / 3}],
                                      positions, {"TESTUSDT": 100.0})
    p0 = plans[0] if plans else {}
    _check("M5a 产出 reduce_only BUY 单，名义 = |10|×100×(1/3)",
           p0.get("side") == "BUY" and p0.get("reduce_only") is True
           and abs(float(p0.get("notional") or 0) - 1000 / 3) < 1e-6, str(p0))
    # 长仓：SELL
    plans2, _ = ML.merge_trim_plans([], [{"symbol": "TESTUSDT", "close_frac": 0.5}],
                                    [_pos(amt=10.0, ep=100.0)], {"TESTUSDT": 100.0})
    _check("M5b 长仓减档 = SELL reduce_only", plans2 and plans2[0].get("side") == "SELL")
    # 已有同向更大的计划 → 沿用（不重复）
    base = [{"symbol": "TESTUSDT", "action": "order", "side": "BUY",
             "notional": 500.0, "reduce_only": True}]
    plans3, info3 = ML.merge_trim_plans(base, [{"symbol": "TESTUSDT", "close_frac": 1 / 3}],
                                        positions, {"TESTUSDT": 100.0})
    _check("M5c 已有同向且更大计划 ⇒ 沿用、不重复加单",
           len(plans3) == 1 and info3 and info3[0]["status"] == "covered_by_plan", str(info3))
    # 已有的反向（加仓）计划 → 被替换（不能与减档同轮反向加仓）
    inc = [{"symbol": "TESTUSDT", "action": "order", "side": "SELL",
            "notional": 50.0, "reduce_only": False}]
    plans4, _ = ML.merge_trim_plans(inc, [{"symbol": "TESTUSDT", "close_frac": 1 / 3}],
                                    positions, {"TESTUSDT": 100.0})
    _check("M5d 反向加仓计划被减档单替换",
           len(plans4) == 1 and plans4[0].get("reduce_only") is True
           and plans4[0].get("side") == "BUY", str(plans4))
    # 无持仓 → skip 留痕
    plans5, info5 = ML.merge_trim_plans([], [{"symbol": "TESTUSDT", "close_frac": 1 / 3}],
                                        [], {"TESTUSDT": 100.0})
    _check("M5e 无持仓 ⇒ skip 并留痕", not plans5 and info5 and info5[0]["status"] == "skipped")

    print("=== M6 损坏状态 fail-closed ===")
    with tempfile.TemporaryDirectory() as td3:
        bad = Path(td3) / "manage_state.json"
        bad.write_text("{not json", encoding="utf-8")
        try:
            ML.load_state(bad)
            _check("M6 损坏状态必须抛 ManageStateError", False, "没有抛")
        except ML.ManageStateError:
            _check("M6 损坏状态抛 ManageStateError", True)

    print("=== M7 scaled_targets ===")
    stt = {"trimmed": {("TESTUSDT", "E1"): {"scale": 2 / 3}}}
    tgt_eff, applied = ML.scaled_targets({"TESTUSDT": 0.18},
                                         held_entries={"TESTUSDT": "E1"}, state=stt)
    _check("M7 已减档的目标权重乘 2/3",
           abs(tgt_eff.get("TESTUSDT", 0) - 0.12) < 1e-9
           and abs(applied.get("TESTUSDT", 0) - 2 / 3) < 1e-9, str(tgt_eff))

    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
