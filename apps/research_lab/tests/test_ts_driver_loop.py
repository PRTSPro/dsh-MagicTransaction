# -*- coding: utf-8 -*-
"""时序栈 driver **主循环** dry 回归（不调 OpenCode、不读真面板、不起终验）。

## 为什么需要
2026-12-04 修「反馈环 R1=R2」时改写了 `ts_native_driver.main()` 的主循环
（重复检测 / 带「必须换机制」的重试 / 提前停止 / sha 与机制入账）。
这些逻辑只有真跑才碰得到 —— 一次真跑 ~2 小时，不能拿它当单元测试。

## 做法
把四个外部依赖全部换成假件（`unittest.mock`）：
  · `T.load_panel`   → 20 行合成面板（MultiIndex）
  · `model_select.resolve` → 固定 "fake-model"
  · `_memory_gate` / `_warn_prod_window` → 直通
  · `_one_round_call` → 按队列写 factor 文件并返回 (info, ok, reason)
  · `subprocess.run`（终验）→ 写一份 verdicts.jsonl 后 rc=0

## 判据（每条都能变红）
- L1 三轮不同 sha ⇒ 3 轮 completed、`rounds.jsonl` 带 sha/mechanism、无 duplicate
- L2 第 2 轮先交与 r1 相同的 sha ⇒ 判 `duplicate` 并**重试一次**；重试交新代码 ⇒ 该轮 completed
- L3 重试后仍与 r1 相同 ⇒ `duplicate_stop` 并**停止后续轮次**（不跑 r3）、rc=3
- L4 第 2 轮 prompt 里含上轮源码 + 「必须换经济机制」（从真 `_fill_tmpl` 走，未被 patch）

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_driver_loop.py`
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest.mock as mock
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
TS = HERE.parent / "ts"
sys.path.insert(0, str(TS))
sys.path.insert(0, str(HERE.parent))

import ts_native_driver as D  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


def tiny_panel() -> pd.DataFrame:
    idx = pd.MultiIndex.from_product(
        [["AUSDT", "BUSDT"], pd.date_range("2023-01-01", periods=10, freq="1h")],
        names=["instrument", "datetime"])
    return pd.DataFrame({"$close": 1.0, "$high": 1.0, "$low": 1.0, "$fund": 0.0}, index=idx)


def src(tag: str) -> str:
    return (f'# -*- coding: utf-8 -*-\nMECHANISM = "{tag}"\nHYPOTHESIS = "{tag} 假设"\n'
            f'def calculate_factor(panel):\n    return panel["$close"] * {len(tag)}\n')


def fake_info():
    return {"status": "completed", "exit_code": 0, "elapsed": 1.0,
            "out": None, "err": None, "error": None, "pid": 1}


def run_case(name: str, queue: list[str], rounds: int) -> dict:
    """跑一次 main()，返回读到的账本。queue 里每项 = 一次 agent 调用产出的源码。"""
    td = tempfile.mkdtemp(prefix="ts_dry_")
    work = Path(td) / "work"
    panel = Path(td) / "panel.parquet"
    tiny_panel().to_parquet(panel)
    calls: list[str] = []
    q = list(queue)

    def fake_one_round_call(r, run, prompt, model, timeout, ledger, log, factor_file, label=""):
        calls.append(prompt)
        if not q:
            return fake_info(), False, "队列空"
        factor_file.write_text(q.pop(0), encoding="utf-8")
        return fake_info(), True, ""

    def fake_verify_cmd(cmd) -> "object":
        # cmd = [PY, ts_verify.py, <run_dir>, "--panel", ...] ⇒ 往真实 run 目录写 verdicts
        class R:
            returncode = 0
            stdout = "fake verify ok"
            stderr = ""
        run_dir = Path(cmd[2])
        (run_dir / "verdicts.jsonl").write_text(
            json.dumps({"factor": "factor_r1.py", "verdict": "淘汰"}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        return R()

    import subprocess as _sp
    real_run = _sp.run

    def fake_subprocess_run(cmd, *a, **kw):
        if isinstance(cmd, (list, tuple)) and any("ts_verify.py" in str(c) for c in cmd):
            return fake_verify_cmd(cmd)
        return real_run(cmd, *a, **kw)

    with mock.patch.object(D, "WORK", work), mock.patch.object(D, "RUNS", work / "runs"), \
         mock.patch.object(D.T, "load_panel", lambda *a, **k: tiny_panel()), \
         mock.patch.object(D.model_select, "resolve", lambda *a, **k: "fake-model"), \
         mock.patch.object(D, "_memory_gate", lambda *a, **k: 0), \
         mock.patch.object(D, "_warn_prod_window", lambda *a, **k: None), \
         mock.patch.object(D, "_one_round_call", fake_one_round_call), \
         mock.patch.object(D, "_oracle_verify", lambda *a, **k: {"TS_ann": 0.1, "TS_pass_seg": 3}), \
         mock.patch.object(D.subprocess, "run", fake_subprocess_run), \
         mock.patch.object(D, "DRIVER", "legacy"):
        rc = D.main(["--rounds", str(rounds), "--panel", str(panel), "--ignore-memory"])
    runs = sorted((work / "runs").glob("ts-*"))
    run = runs[-1]
    out = {
        "rc": rc,
        "calls": calls,
        "status": [json.loads(x) for x in (run / "round_status.jsonl").read_text(encoding="utf-8").splitlines() if x],
        "rounds": [json.loads(x) for x in (run / "rounds.jsonl").read_text(encoding="utf-8").splitlines() if x],
        "run": run,
    }
    shutil.rmtree(td, ignore_errors=True)
    print(f"  [{name}] rc={rc} 调用 {len(calls)} 次 status={[s['status'] for s in out['status']]}")
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # L1 三轮不同 sha
    o = run_case("L1", [src("mech_a"), src("mech_bb"), src("mech_ccc")], 3)
    chk("L1 rc=0", o["rc"] == 0, str(o["rc"]))
    chk("L1 3 轮 completed", [s["status"] for s in o["status"]] == ["completed"] * 3,
        str([s["status"] for s in o["status"]]))
    chk("L1 账本带 sha+mechanism",
        all(len(r.get("sha256", "")) == 64 and r.get("mechanism") for r in o["rounds"]),
        str([(r.get("mechanism"), r.get("sha256", "")[:8]) for r in o["rounds"]]))
    chk("L1 无 duplicate", not any(s["status"] == "duplicate" for s in o["status"]))

    # L2 第 2 轮先重复、重试给新代码
    o = run_case("L2", [src("mech_a"), src("mech_a"), src("mech_bb"), src("mech_ccc")], 3)
    chk("L2 出现 duplicate 后重试成功",
        [s["status"] for s in o["status"]] == ["completed", "duplicate", "completed", "completed"],
        str([s["status"] for s in o["status"]]))
    chk("L2 第 2 轮没被计入 rounds（只 3 条完成）", len(o["rounds"]) == 3, str(len(o["rounds"])))
    chk("L2 重试 prompt 点名重复", "duplicate" in o["calls"][1] or "字节相同" in o["calls"][1])

    # L3 重试仍重复 ⇒ 停（r3 不跑）+ rc=3
    o = run_case("L3", [src("mech_a"), src("mech_a"), src("mech_a")], 3)
    st = [s["status"] for s in o["status"]]
    chk("L3 rc=3", o["rc"] == 3, str(o["rc"]))
    chk("L3 第二轮 duplicate_stop", st == ["completed", "duplicate", "duplicate_stop"], str(st))
    chk("L3 只调用了 3 次（r3 未起）", len(o["calls"]) == 3, str(len(o["calls"])))

    # L4 第 2 轮 prompt 含上轮源码 + 硬约束
    o = run_case("L4", [src("mech_a"), src("mech_bb")], 2)
    p2 = o["calls"][1]
    chk("L4 第 2 轮 prompt 含上轮源码", "def calculate_factor" in p2)
    chk("L4 第 2 轮 prompt 含必须换机制", "必须换经济机制" in p2)
    chk("L4 第 2 轮 prompt 含上轮机制名", "mech_a" in p2)

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED  ' + str(FAILS)}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
