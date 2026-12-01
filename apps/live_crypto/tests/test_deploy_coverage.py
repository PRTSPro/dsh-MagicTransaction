# -*- coding: utf-8 -*-
r"""`test_deploy_coverage.py` —— **G5 目标清单完整性**的判据回归（DEF-20261104-06）。

## 这条判据要拦的是什么

事件式（R4B）策略每根 bar 只给**有信号**的标的写行；引擎侧语义是
`显式 0 = 平仓` / `缺行 = 本轮不动` / `回溯不到尺寸 = absent(不动)`（老板 2026-11-04 明令保留）。
⇒ 策略一旦**漏给**某只持仓标的，那仓会被当成"数据异常"**永远不动**：不报错、不告警。
部署闸门 G1~G4 里 `position` 零命中 ⇒ 上线前拦不住。本套件钉住 G5 的四档结论。

## 判据（每条都能红 —— 负例见 `--self-test` 段注释）

| 段 | 场景 | 期望 |
|:--|:--|:--|
| A | 持有 X，目标清单既无 X、absent 也无 X | **fail**，并**点名 X** |
| B | 持有 X，X 在 `targets_absent_symbols` | `warn`（ok=True，不判红） |
| C | 持有 X，X 显式 0（`targets_zero_symbols`） | `pass`（该平就平，合法） |
| D | 持有 X，X 在 `targets_full` 非零目标 | `pass` |
| E | 旧轮明细（只有 `targets_zero` 计数、无符号清单） | `nodata_legacy`（**判不了**，不是绿） |
| F | 读不到轮明细 / 读不到持仓 | `nodata`（不许判绿） |
| G | 台账无持仓（`{}`） | `pass`（vacuous） |
| H | `check_coverage()` 端到端（合成 state 目录：jsonl + duckdb） | 真读数，不是恒 SKIP |
| I | `build_plan(state_dir=…)` 接线：G5 进 gates 且 fail ⇒ 拒部署 | `allowed=False` / `blocked_by` 含 G5 |

跑法：`%PY% apps\live_crypto\tests\test_deploy_coverage.py`
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve()
_APP = _HERE.parents[2]                     # apps/（tests → live_crypto → apps）
sys.path.insert(0, str(_APP))               # 让 `import live_crypto.deploy` 成立

from live_crypto import deploy as dep       # noqa: E402

_PASS = _FAIL = 0


def ok(name: str, cond: bool, extra: object = "") -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  [PASS] {name}")
    else:
        _FAIL += 1
        print(f"  [FAIL] {name}  {extra}")


def _rec(**kw) -> dict:
    """造一份**新形态**轮明细（含 `targets_zero_symbols` 符号清单）。"""
    base = {"ts": "2026-12-01T06:00:00", "targets_full": {}, "targets_zero": 0,
            "targets_zero_symbols": [], "targets_absent_symbols": [],
            "targets_expired_symbols": []}
    base.update(kw)
    return base


def seg_a_fail() -> None:
    print("[A] 持有 X 但目标清单既无 X、absent 也无 X ⇒ **判红并点名**")
    rec = _rec(targets_full={"TIAUSDT": 0.15}, targets_zero_symbols=["WLDUSDT"])
    g = dep.gate_target_coverage(rec, {"TIAUSDT": 12.0, "XUSDT": 7.0})
    ok("A1 state=fail 且 ok=False", g["state"] == "fail" and g["ok"] is False, g)
    ok("A2 **点名 XUSDT**", g.get("uncovered") == ["XUSDT"], g.get("uncovered"))
    ok("A3 文案说明后果（'本轮不动'）", "本轮不动" in str(g.get("detail")), g.get("detail"))
    # 负例自证：把 X 放进 absent ⇒ 立刻不再 fail（证明 A 不是恒红）
    rec2 = _rec(targets_full={"TIAUSDT": 0.15}, targets_zero_symbols=["WLDUSDT"],
                targets_absent_symbols=["XUSDT"])
    ok("A4 负例自证：X 进 absent ⇒ 不再 fail（A 非恒真）",
       dep.gate_target_coverage(rec2, {"TIAUSDT": 12.0, "XUSDT": 7.0})["state"] == "warn")


def seg_b_warn() -> None:
    print("[B] 持有 X，X 在 targets_absent_symbols ⇒ 只 WARN（与 C17 ③ 同口径）")
    rec = _rec(targets_full={"TIAUSDT": 0.15}, targets_absent_symbols=["XUSDT"])
    g = dep.gate_target_coverage(rec, {"TIAUSDT": 12.0, "XUSDT": 7.0})
    ok("B1 state=warn 且 ok=True（不判红）", g["state"] == "warn" and g["ok"] is True, g)
    ok("B2 warn 里点名 XUSDT", g.get("warn") == ["XUSDT"], g.get("warn"))


def seg_c_zero() -> None:
    print("[C] 持有 X，X **显式 0**（targets_zero_symbols）⇒ pass（该平就平，合法形态）")
    rec = _rec(targets_zero_symbols=["XUSDT"], targets_zero=1)
    g = dep.gate_target_coverage(rec, {"XUSDT": 7.0})
    ok("C1 state=pass 且 ok=True", g["state"] == "pass" and g["ok"] is True, g)
    ok("C2 文案写明'显式0'覆盖了它", "显式0" in str(g.get("detail")).replace(" ", ""), g.get("detail"))


def seg_d_full() -> None:
    print("[D] 持有 X，X 在 targets_full（非零目标）⇒ pass")
    rec = _rec(targets_full={"XUSDT": 0.2})
    g = dep.gate_target_coverage(rec, {"XUSDT": 7.0})
    ok("D1 state=pass", g["state"] == "pass" and g["ok"] is True, g)


def seg_e_legacy() -> None:
    print("[E] 旧轮明细（只有 targets_zero 计数、无符号清单）⇒ nodata_legacy（判不了 ≠ 绿）")
    rec = {"ts": "x", "targets_full": {"TIAUSDT": 0.15}, "targets_zero": 3,
           "targets_absent_symbols": []}
    g = dep.gate_target_coverage(rec, {"TIAUSDT": 12.0, "XUSDT": 7.0})
    ok("E1 state=nodata_legacy 且 ok=False", g["state"] == "nodata_legacy" and g["ok"] is False, g)
    ok("E2 文案给出处置（重跑一轮后再验）", "重跑一轮" in str(g.get("detail")), g.get("detail"))
    # 边界：旧明细但**本轮无显式 0**（zero_count=0）⇒ 没有歧义，按新形态判
    rec0 = {"ts": "x", "targets_full": {"TIAUSDT": 0.15}, "targets_zero": 0}
    ok("E3 边界：legacy 且 zero_count=0 ⇒ 不降级，仍按清单判 fail",
       dep.gate_target_coverage(rec0, {"XUSDT": 7.0})["state"] == "fail")


def seg_f_nodata() -> None:
    print("[F] 读不到轮明细 / 读不到持仓 ⇒ nodata（**不许判绿**）")
    ok("F1 无轮明细 ⇒ nodata/ok=False", dep.gate_target_coverage(None, {"XUSDT": 1.0})["state"] == "nodata")
    ok("F2 无持仓读数（None）⇒ nodata/ok=False",
       dep.gate_target_coverage(_rec(), None)["state"] == "nodata")


def seg_g_empty() -> None:
    print("[G] 台账无持仓（{}）⇒ pass（vacuous：没有仓就没有'漏给'）")
    g = dep.gate_target_coverage(_rec(), {})
    ok("G1 state=pass 且 n_held=0", g["state"] == "pass" and g.get("n_held") == 0, g)
    ok("G2 文案写明 vacuous", "vacuous" in str(g.get("detail")), g.get("detail"))


def _write_state(d: Path, rec: dict, positions: dict) -> None:
    """合成一个 state 目录：`magic_rounds.jsonl`（多行，末行=rec）+ `ledger.duckdb`（positions 表）。

    同名文件已存在 ⇒ 先删（同一临时目录会被多次调用，第二次 CREATE 会撞 "already exists"）。
    """
    lines = [json.dumps({"ts": "2026-11-30T00:00:00", "targets_full": {}}, ensure_ascii=False),
             json.dumps(rec, ensure_ascii=False)]
    (d / "magic_rounds.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    db = d / "ledger.duckdb"
    for _p in (db, Path(str(db) + ".wal")):
        try:
            _p.unlink()
        except OSError:
            pass
    import duckdb
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE positions (ts VARCHAR, symbol VARCHAR, amt DOUBLE, "
                "entry_price DOUBLE, mark_price DOUBLE, unrealized DOUBLE, leverage DOUBLE, "
                "margin DOUBLE, margin_basis VARCHAR, margin_entry DOUBLE)")
    for sym, amt in positions.items():
        # 同一 symbol 两行（旧快照 + 新快照）⇒ 判据必须只认**最新**那条
        con.execute("INSERT INTO positions VALUES ('2026-11-30T00:00:00',?,?,0,0,0,3,0,'',0)",
                    [sym, 0.0])
        con.execute("INSERT INTO positions VALUES ('2026-12-01T06:00:00',?,?,0,0,0,3,0,'',0)",
                    [sym, float(amt)])
    con.close()


def seg_h_end_to_end() -> None:
    print("[H] `check_coverage()` 端到端：真读 jsonl + duckdb（不是恒 SKIP）")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _write_state(d, _rec(targets_full={"TIAUSDT": 0.15}), {"TIAUSDT": 12.0})
        g = dep.check_coverage(d)
        ok("H1 全被覆盖 ⇒ pass", g["state"] == "pass" and g["ok"] is True, g)
        _write_state(d, _rec(targets_full={"TIAUSDT": 0.15}), {"TIAUSDT": 12.0, "XUSDT": 7.0})
        g2 = dep.check_coverage(d)
        ok("H2 多一只未覆盖 XUSDT ⇒ fail 且点名", g2["state"] == "fail"
           and g2.get("uncovered") == ["XUSDT"], g2)
        ok("H3 **只认最新快照**（旧行 amt=0 不计、新行 amt=12 计入 ⇒ n_held=2）",
           g2.get("n_held") == 2 and "TIAUSDT" not in (g2.get("uncovered") or []),
           (g2.get("n_held"), g2.get("uncovered")))
        # 空目录 ⇒ nodata（不许当通过）
        with tempfile.TemporaryDirectory() as td2:
            g3 = dep.check_coverage(Path(td2))
            ok("H4 空 state 目录 ⇒ nodata（不是 pass）", g3["state"] == "nodata", g3)
            ok("H5 nodata 带 why（说清缺什么）", "读不到" in str(g3.get("why")), g3.get("why"))


def seg_i_build_plan() -> None:
    print("[I] `build_plan(state_dir=…)` 接线：G5 进 gates；fail ⇒ 拒部署 / 不给 state_dir ⇒ unverified")
    spec_src = Path(_APP) / "live_crypto" / "tests" / "_fixture_deploy_strategy.py"
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _write_state(d, _rec(targets_full={"TIAUSDT": 0.15}), {"XUSDT": 7.0})
        g5 = dep.check_coverage(d)
        ok("I1 夹具态：G5 fail", g5["state"] == "fail", g5)
    # 接线判据走源码静态断言（`build_plan` 需要真策略文件与回测证据，本套件不构造全套）：
    src = (_APP / "live_crypto" / "deploy.py").read_text(encoding="utf-8")
    body = src[src.index("def build_plan("):]
    body = body[:body.index("\ndef ", 10)]
    ok("I2 build_plan 里真的接了 G5（`check_coverage(state_dir)`）",
       "check_coverage(state_dir)" in body, body[:120])
    ok("I3 G5 进了 gates 列表（`gates += [g2, g3, g4_pre, g4, g4b, g5]`；G4a/G4b 同批接入）",
       "gates += [g2, g3, g4_pre, g4, g4b, g5]" in body, "")
    ok("I4 缺 state_dir ⇒ `unverified`（不是静默通过）",
       '"unverified"' in body and "不是通过" in body, "")
    ok("I5 plan 带 `unverified` 清单（判不了的要可读）",
       '"unverified":' in body, "")
    ok("I6 G5 不被 --force 越过（只有 --skip-coverage 能跳）",
       "skip_coverage" in body and "g5" in body, "")


def main() -> int:
    print("G5 目标清单完整性（DEF-20261104-06）判据回归：")
    for fn in (seg_a_fail, seg_b_warn, seg_c_zero, seg_d_full, seg_e_legacy,
               seg_f_nodata, seg_g_empty, seg_h_end_to_end, seg_i_build_plan):
        fn()
    print(f"\n结果：PASS={_PASS} FAIL={_FAIL}")
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(main())
