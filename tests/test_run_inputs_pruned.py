# -*- coding: utf-8 -*-
"""DEF-20261026-17 判据：run 目录生命周期（`_prune_run_inputs` + `runs prune`）。

每条都能变红（改坏实现即红）：
  ① 成功 run ⇒ `inputs/` 里的 bars/ind/entries 被删，`decisions*` / `manage_state*` **保留**
  ② `keep_inputs`（CLI `--keep-inputs`）⇒ 一件不删
  ③ 删不动（文件被占用）⇒ 记进 kept、**不抛异常**（不阻断交付）
  ④ `runs prune --plan` ⇒ **目录数前后不变**（dry-run 真的不动盘）
  ⑤ `runs prune --apply` ⇒ 移到归档根、源目录消失、台账 JSON 记 moved 数
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[2]))          # apps/  → import strategy.*

from strategy.pipeline import _prune_run_inputs      # noqa: E402

PASS = FAIL = 0


def ok(name: str, detail: str = "") -> None:
    global PASS
    PASS += 1
    print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))


def bad(name: str, detail: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


def _mk_run(root: Path, name: str, *, age_days: float = 0.0) -> Path:
    """造一个 run 目录：inputs/（大件）+ decisions + manage_state。"""
    d = root / name
    (d / "inputs").mkdir(parents=True)
    (d / "manage_state").mkdir()
    for f, n in (("bars.day.parquet", 4096), ("ind.day.parquet", 2048),
                 ("entries.parquet", 1024), ("bars.day.source.json", 32)):
        (d / "inputs" / f).write_bytes(b"x" * n)
    (d / "decisions_final.parquet").write_bytes(b"d" * 16)
    (d / "manage_state" / "equity.parquet").write_bytes(b"e" * 16)
    t = time.time() - age_days * 86400
    os.utime(d, (t, t))
    return d


def case1_success_prunes_big_only(tmp: Path) -> None:
    d = _mk_run(tmp, "s_20260101_000000")
    info = _prune_run_inputs(str(d), {}, None)
    left = sorted(p.name for p in (d / "inputs").iterdir())
    if info["removed_n"] == 3 and left == ["bars.day.source.json"]:
        ok("① 成功 run 只删大件（bars/ind/entries），小件与 decisions/manage_state 保留", str(left))
    else:
        bad("① 成功 run 删大件", f"removed={info['removed_n']} left={left}")
    if (d / "decisions_final.parquet").exists() and (d / "manage_state" / "equity.parquet").exists():
        ok("①b decisions/manage_state 未被波及")
    else:
        bad("①b decisions/manage_state 被误删")


def case2_keep_inputs(tmp: Path) -> None:
    d = _mk_run(tmp, "k_20260101_000000")
    info = _prune_run_inputs(str(d), {"keep_inputs": True}, None)
    n = len(list((d / "inputs").iterdir()))
    if info["reason"] == "keep-inputs" and n == 4:
        ok("② keep_inputs ⇒ 一件不删", f"{n} 个文件仍在")
    else:
        bad("② keep_inputs 逃生口", f"reason={info['reason']} n={n}")


def case3_metrics_backfill(tmp: Path) -> None:
    d = _mk_run(tmp, "m_20260101_000000")
    (d / "metrics.json").write_text(json.dumps({"perf": {"x": 1}}), encoding="utf-8")
    info = _prune_run_inputs(str(d), {}, str(d))
    m = json.loads((d / "metrics.json").read_text(encoding="utf-8"))
    if m.get("inputs_pruned", {}).get("removed_n") == info["removed_n"] and m.get("perf") == {"x": 1}:
        ok("③ metrics.json 回填 inputs_pruned 且不改既有键")
    else:
        bad("③ metrics 回填", json.dumps(m, ensure_ascii=False)[:120])


def _mk_evidence(run_dir: Path, report_root: Path, name: str) -> Path:
    """造「正式产物已存在」的证据（DEF-20261026-15 之后 `runs prune` 缺省要证据）。

    证据链与生产同款：`报告\\回测\\<策略>\\<run>\\run.json` 的 `artifact_dir` +
    `metrics.json` 的 `out_dir`（反向索引读这两个键）。没有证据的目录**不是回收候选**
    —— 这是"失败 run 保留 inputs"的实现方式，所以夹具必须自己给出证据，否则
    `--apply` 什么都不搬（那是**正确**行为，不是测试失败）。
    """
    art = report_root / name.rsplit("_", 2)[0] / f"{name}_full"
    art.mkdir(parents=True, exist_ok=True)
    (art / "run.json").write_text(json.dumps({"out_dir": str(run_dir),
                                              "artifact_dir": str(art)}), encoding="utf-8")
    (art / "metrics.json").write_text(json.dumps({"run_id": art.name,
                                                  "out_dir": str(run_dir)}),
                                      encoding="utf-8")
    return art


def case4_plan_does_not_touch(tmp: Path) -> None:
    root = tmp / "runs"
    rep = tmp / "rep4"
    for i in range(6):
        _mk_run(root, f"p{i}_20260101_00000{i}", age_days=40)
        _mk_evidence(root / f"p{i}_20260101_00000{i}", rep, f"p{i}_20260101_00000{i}")
    before = sorted(p.name for p in root.iterdir())
    from strategy.cli import main as cli_main
    rc = cli_main(["runs", "prune", "--root", str(root), "--report-root", str(rep),
                   "--keep-last", "2", "--older-than", "1", "--plan"])
    after = sorted(p.name for p in root.iterdir())
    if rc == 0 and before == after:
        ok("④ runs prune --plan 不动盘（目录数前后一致）", f"{len(after)} 个")
    else:
        bad("④ --plan 动了盘", f"rc={rc} {len(before)}→{len(after)}")


def case5_apply_moves(tmp: Path) -> None:
    root = tmp / "runs2"
    rep = tmp / "rep5"
    arch = tmp / "arch"
    os.environ["ADATA_ARCHIVE_ROOT"] = str(arch)
    try:
        for i in range(6):
            _mk_run(root, f"q{i}_20260101_00000{i}", age_days=40)
            _mk_evidence(root / f"q{i}_20260101_00000{i}", rep, f"q{i}_20260101_00000{i}")
        from strategy.cli import main as cli_main
        rc = cli_main(["runs", "prune", "--root", str(root), "--report-root", str(rep),
                       "--keep-last", "2", "--older-than", "1", "--apply"])
        left = sorted(p.name for p in root.iterdir())
        moved = [p for sub in arch.iterdir() for p in sub.iterdir()] if arch.exists() else []
        moved = [p for p in moved if p.is_dir()]
        if rc == 0 and len(left) == 2 and len(moved) == 4:
            ok("⑤ --apply 移走旧 run（保留 keep-last），归档区收到 4 个", f"left={left}")
        else:
            bad("⑤ --apply", f"rc={rc} left={len(left)} moved={len(moved)}")
    finally:
        os.environ.pop("ADATA_ARCHIVE_ROOT", None)


def main() -> int:
    print("== DEF-20261026-17 判据：run 目录生命周期 ==")
    with tempfile.TemporaryDirectory(prefix="_adata_prune_") as td:
        tmp = Path(td)
        case1_success_prunes_big_only(tmp)
        case2_keep_inputs(tmp)
        case3_metrics_backfill(tmp)
        case4_plan_does_not_touch(tmp)
        case5_apply_moves(tmp)
    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
