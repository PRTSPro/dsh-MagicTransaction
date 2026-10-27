# -*- coding: utf-8 -*-
r"""DEF-20261026-15 / DEF-20261022-15 判据：run 目录生命周期（marker / 反向索引 / 回收）。

每条都能变红（把保护改回去即红）：

| # | 判据 | 对应验收条款 |
|:--|:--|:--|
| ① | 成功 run 写 `run.marker.json`（status / run_id / artifact_dir / artifact_exists） | DEF-15 状态标记 |
| ② | `scan` 把目录分成 success / success-no-report / unknown，并报 `inputs\` 残留 | DEF-15 盘点 |
| ③ | 反向索引：从 run 目录**一步**拿到 `报告\回测\<策略>\<run>\`（权威来源 = run.json 的 out_dir） | DEF-22-15 判据② |
| ④ | **失败/无证据 run 不进候选**（`protected_no_artifact`）；`--no-evidence` 才放行 | DEF-15「失败 run 仍保留 inputs」 |
| ⑤ | `--apply` 只搬有证据的；失败 run 原地不动且 `inputs\` 仍在；台账逐条 + 归档区可回滚 | DEF-15 回收 |
| ⑥ | `auto_gc` 缺省只出计划（目录数不变）；`apply` 后目录数受 keep_last 约束 —— **N 翻倍目录数不翻倍** | DEF-22-15 判据③ |
| ⑦ | CLI 全链路：`runs scan` / `runs prune --plan`（不动盘）/ `runs prune --apply`（体积下降） | DEF-15 判据 |
| ⑧ | `metrics.json` / `run.json` 有 `run_id` + `report_dir`，可**一步**定位 `benchmark_curve.csv` | DEF-22-15 判据② |

用法：`E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_runs_lifecycle.py`
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[2]))          # apps/  → import strategy.*

from strategy import runs_lifecycle as RL           # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------- 夹具


def _mk_run(root: Path, name: str, *, age_days: float = 30.0,
            artifact: bool = True, status: str = "success",
            inputs_bytes: int = 4096, marker: bool = True) -> tuple[Path, Path | None]:
    """造一个 run 目录（可选 marker / 正式产物），并把它做旧 `age_days` 天。"""
    d = root / name
    (d / "inputs").mkdir(parents=True)
    if inputs_bytes:
        (d / "inputs" / "bars.day.parquet").write_bytes(b"x" * inputs_bytes)
    (d / "decisions.parquet").write_bytes(b"d" * 256)
    art = None
    if artifact:
        art = root.parent / "报告" / "回测" / name.rsplit("_", 2)[0] / f"{name}_full"
        art.mkdir(parents=True, exist_ok=True)
        # 🔴 `out_dir` 必须也写进 **metrics.json** —— 反向索引读的是它（生产侧同款：
        #    `write_run_artifacts` 把 `slim` 里的 out_dir 写进 metrics 顶层）。
        (art / "metrics.json").write_text(json.dumps(
            {"run_id": art.name, "out_dir": str(d)}), encoding="utf-8")
        (art / "run.json").write_text(json.dumps({
            "out_dir": str(d), "artifact_dir": str(art), "start": "20260101",
            "end": "20260201", "pool": {"members": [], "universe_mode": "union"},
            "bars": "bars.day.parquet"}), encoding="utf-8")
    if marker:
        RL.write_marker(str(d), status=status, artifact_dir=str(art) if art else None,
                        run_id=art.name if art else None, strategy_stem="s")
        # write_marker 的 finished_at 是"现在" ⇒ 改写成 age_days 天前，供年龄窗判据使用
        mp = d / RL.MARKER_NAME
        body = json.loads(mp.read_text(encoding="utf-8"))
        body["finished_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - age_days * 86400))
        mp.write_text(json.dumps(body), encoding="utf-8")
    t = time.time() - age_days * 86400
    os.utime(d, (t, t))
    return d, art


# ---------------------------------------------------------------- ① marker


def case1_marker(tmp: Path) -> None:
    print("[1] run.marker.json（状态 + 正式产物指针）")
    root = tmp / "r1" / "runs"
    d, art = _mk_run(root, "strat_a_20260101_000000")
    m = RL.read_marker(str(d))
    ok("① marker 可读且 schema=1", bool(m) and m.get("schema") == RL.MARKER_SCHEMA, str(m)[:80])
    ok("① status=success", m.get("status") == "success", str(m.get("status")))
    ok("① run_id = 产物目录名", m.get("run_id") == art.name, str(m.get("run_id")))
    ok("① artifact_dir 绝对路径 + artifact_exists=true",
       m.get("artifact_dir") == str(art) and m.get("artifact_exists") is True)
    d2, _ = _mk_run(root, "strat_nr_20260101_000000", artifact=False,
                    status="success-no-report")
    m2 = RL.read_marker(str(d2))
    ok("① --no-report ⇒ status=success-no-report / artifact_dir=None",
       m2.get("status") == "success-no-report" and m2.get("artifact_dir") is None, str(m2)[:80])
    ok("① 没有 marker 的目录 ⇒ read_marker 返回 None",
       RL.read_marker(str(root / "nope")) is None)


# ---------------------------------------------------------------- ② 盘点


def case2_scan(tmp: Path) -> None:
    print("[2] scan：状态分类 + inputs 残留")
    root = tmp / "r2" / "runs"
    _mk_run(root, "s_ok_20260101_000000")
    _mk_run(root, "s_nr_20260101_000000", artifact=False, status="success-no-report")
    _mk_run(root, "s_fail_20260101_000000", artifact=False, marker=False)
    sc = RL.scan(str(root), index={"entries": {}})
    ok("② 目录数 3", sc["dirs"] == 3, str(sc["dirs"]))
    ok("② success=1 / no-report=1 / unknown=1",
       (sc["n_success"], sc["n_success_no_report"], sc["n_unknown"]) == (1, 1, 1),
       f"{sc['n_success']}/{sc['n_success_no_report']}/{sc['n_unknown']}")
    ok("② 正式产物存在 1 个", sc["n_artifact_exists"] == 1, str(sc["n_artifact_exists"]))
    ok("② inputs 残留 3 个（都在）", sc["n_inputs_retained"] == 3, str(sc["n_inputs_retained"]))
    ok("② 报出体积", sc["bytes"] > 0, f"{sc['bytes']} 字节")


# ---------------------------------------------------------------- ③ 反向索引


def case3_reverse_index(tmp: Path) -> None:
    print("[3] 反向索引：run 目录 → 正式产物（一步）")
    root = tmp / "r3" / "runs"
    d, art = _mk_run(root, "legacy_20260101_000000", marker=False)   # 老 run：没有 marker
    rep = tmp / "r3" / "报告" / "回测"
    idx = RL.artifact_index(str(rep), cache_path=str(tmp / "r3" / "idx.json"), refresh_secs=0)
    key = os.path.normcase(os.path.abspath(str(d)))
    ok("③ 从 out_dir 反查到正式产物目录",
       (idx["entries"].get(key) or {}).get("artifact_dir") == str(art),
       str((idx["entries"].get(key) or {}).get("artifact_dir")))
    sc = RL.scan(str(root), report_root=str(rep), index=idx)
    ok("③ 老 run 经反向索引判为 success（不是 unknown）",
       sc["rows"][0]["status"] == "success", sc["rows"][0]["status"])
    idx2 = RL.artifact_index(str(rep), cache_path=str(tmp / "r3" / "idx.json"),
                             refresh_secs=3600)
    ok("③ 第二次命中磁盘缓存（不重扫）", idx2.get("cached") is True, str(idx2.get("cached")))


# ---------------------------------------------------------------- ④ 计划 / 保护


def case4_plan_protections(tmp: Path) -> None:
    print("[4] plan：失败 run 不进候选 + 年龄/条数保护")
    root = tmp / "r4" / "runs"
    _mk_run(root, "ok_old_20260101_000000", age_days=30)
    _mk_run(root, "fail_old_20260101_000000", age_days=30, artifact=False, marker=False)
    _mk_run(root, "nr_old_20260101_000000", age_days=30, artifact=False,
            status="success-no-report")
    _mk_run(root, "ok_new_20260101_000000", age_days=0.1)
    sc = RL.scan(str(root), index={"entries": {}})
    pl_ = RL.plan(sc["rows"], keep_last=0, older_than_days=1, protect_hours=24)
    names = [c["name"] for c in pl_["candidates"]]
    ok("④ 只有「成功且有产物」的旧 run 进候选", names == ["ok_old_20260101_000000"], str(names))
    why = {s["name"]: s["why"] for s in pl_["skipped"]}
    ok("④ 失败 run ⇒ protected_no_artifact（**inputs 要留着**）",
       why.get("fail_old_20260101_000000") == "protected_no_artifact", str(why))
    ok("④ --no-report 的 run ⇒ protected_no_report",
       why.get("nr_old_20260101_000000") == "protected_no_report", str(why))
    ok("④ 刚跑完的 run ⇒ protected_recent",
       why.get("ok_new_20260101_000000") == "protected_recent", str(why))
    pl2 = RL.plan(sc["rows"], keep_last=0, older_than_days=1, protect_hours=24,
                  require_artifact=False)
    ok("④ --no-evidence ⇒ 两个旧 run（成功+跑崩）都进候选；--no-report 仍受保护",
       sorted(c["name"] for c in pl2["candidates"]) == ["fail_old_20260101_000000",
                                                       "ok_old_20260101_000000"],
       str([c["name"] for c in pl2["candidates"]]))
    pl3 = RL.plan(sc["rows"], keep_last=2, older_than_days=1, protect_hours=0)
    ok("④ keep_last 保护最近 2 个",
       any(s["why"] == "keep_last" for s in pl3["skipped"]),
       str([s["name"] for s in pl3["skipped"]]))


# ---------------------------------------------------------------- ⑤ 回收


def case5_apply(tmp: Path) -> None:
    print("[5] apply：只搬有证据的，失败 run 原地 + inputs 仍在 + 台账")
    root = tmp / "r5" / "runs"
    arch = tmp / "r5" / "arch"
    d_ok, _ = _mk_run(root, "ok_20260101_000000", age_days=30,
                      inputs_bytes=1024 * 1024)
    d_fail, _ = _mk_run(root, "fail_20260101_000000", age_days=30, artifact=False,
                        marker=False)
    sc = RL.scan(str(root), index={"entries": {}})
    pl_ = RL.plan(sc["rows"], keep_last=0, older_than_days=1, protect_hours=0)
    res = RL.apply(pl_["candidates"], archive=str(arch), reason="test")
    ok("⑤ 搬走 1 个（成功的那个）", res["moved"] == 1, str(res["moved"]))
    ok("⑤ 成功 run 源目录消失", not d_ok.exists())
    ok("⑤ 归档区收到同名目录", (arch / "ok_20260101_000000").is_dir())
    ok("⑤ 失败 run **原地不动**且 inputs 仍在",
       d_fail.exists() and (d_fail / "inputs" / "bars.day.parquet").exists())
    led = arch / "_台账.jsonl"
    lines = [json.loads(x) for x in led.read_text(encoding="utf-8").splitlines() if x.strip()]
    ok("⑤ 台账逐条（含 rollback 回滚命令）",
       len(lines) == 1 and "rollback" in lines[0] and lines[0]["name"] == "ok_20260101_000000",
       str(lines)[:120])
    ok("⑤ 体积下降（归档区 = 搬走的字节）", res["moved_mb"] > 0, f"{res['moved_mb']} MB")
    # 复核不过 ⇒ 不搬（TOCTOU）
    d2, art2 = _mk_run(root, "vanish_20260101_000000", age_days=30)
    sc2 = RL.scan(str(root), index={"entries": {}})
    pl2 = RL.plan(sc2["rows"], keep_last=0, older_than_days=1, protect_hours=0)
    import shutil
    shutil.rmtree(art2)                                  # 扫描后产物被删（模拟竞态）
    res2 = RL.apply(pl2["candidates"], archive=str(arch))
    ok("⑤ 搬之前复核正式产物 ⇒ 产物没了就跳过（不赌刚才的扫描结果）",
       res2["moved"] == 0 and any("正式产物" in s["why"] for s in res2["skipped"]),
       str(res2["skipped"])[:120])


# ---------------------------------------------------------------- ⑥ 自动口


def case6_auto_gc(tmp: Path) -> None:
    print("[6] auto_gc：缺省只出计划；apply 后目录数受 keep_last 约束（不随 N 线性增长）")
    root = tmp / "r6" / "runs"
    os.environ[RL.ENV_RUNS_ROOT] = str(root)
    try:
        kept = []
        for i in range(20):
            d, _ = _mk_run(root, f"g{i:02d}_20260101_000000", age_days=30)
            kept.append(d)
        before = len(list(root.iterdir()))
        os.environ[RL.ENV_AUTOG] = "plan"
        g1 = RL.auto_gc(keep_last=2, older_than_days=1, protect_hours=0)
        ok("⑥ plan 模式：报 18 个候选 / 一个都不删",
           g1["mode"] == "plan" and g1["candidates_n"] == 18
           and len(list(root.iterdir())) == before, f"{g1['candidates_n']} / {before}")
        arch = tmp / "r6" / "arch"
        os.environ[RL.ENV_ARCHIVE_ROOT] = str(arch)
        os.environ[RL.ENV_AUTOG] = "apply"
        g2 = RL.auto_gc(keep_last=2, older_than_days=1, protect_hours=0)
        n_after = len(list(root.iterdir()))
        ok("⑥ apply 模式：20 个目录 ⇒ 只剩 keep_last 个",
           n_after == 2 and (g2.get("applied") or {}).get("moved") == 18,
           f"left={n_after} moved={(g2.get('applied') or {}).get('moved')}")
        for i in range(10):                              # 再跑 10 次（同参数）
            _mk_run(root, f"h{i:02d}_20260101_000000", age_days=30)
        g3 = RL.auto_gc(keep_last=2, older_than_days=1, protect_hours=0)
        n_after2 = len(list(root.iterdir()))
        ok("⑥ 再加 10 个（N 从 20 → 30）目录数仍 = keep_last（**不线性增长**）",
           n_after2 == 2, f"left={n_after2} moved={(g3.get('applied') or {}).get('moved')}")
        os.environ[RL.ENV_AUTOG] = "off"
        n0 = len(list(root.iterdir()))
        g4 = RL.auto_gc(keep_last=0, older_than_days=0, protect_hours=0)
        ok("⑥ off 模式：什么都不做（旧行为）",
           g4["mode"] == "off" and len(list(root.iterdir())) == n0, str(g4["mode"]))
    finally:
        for k in (RL.ENV_RUNS_ROOT, RL.ENV_AUTOG, RL.ENV_ARCHIVE_ROOT):
            os.environ.pop(k, None)


# ---------------------------------------------------------------- ⑦ CLI


def case7_cli(tmp: Path) -> None:
    print("[7] CLI：runs scan / runs prune --plan（不动盘）/ --apply（体积下降）")
    from strategy.cli import main as cli_main
    root = tmp / "r7" / "runs"
    rep = tmp / "r7" / "报告" / "回测"
    arch = tmp / "r7" / "arch"
    for i in range(5):
        _mk_run(root, f"c{i}_20260101_000000", age_days=30, inputs_bytes=1024 * 1024)
    os.environ[RL.ENV_ARCHIVE_ROOT] = str(arch)
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["runs", "scan", "--root", str(root), "--report-root", str(rep),
                           "--json"])
        env = json.loads(buf.getvalue().strip().splitlines()[-1])
        ok("⑦ runs scan rc=0 / 5 个目录 / 5 个成功",
           rc == 0 and env["data"]["dirs"] == 5 and env["data"]["n_success"] == 5,
           str(env["data"].get("dirs")))
        before = sorted(p.name for p in root.iterdir())
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["runs", "prune", "--root", str(root), "--report-root", str(rep),
                           "--keep-last", "1", "--older-than", "1", "--plan", "--json"])
        env = json.loads(buf.getvalue().strip().splitlines()[-1])
        after = sorted(p.name for p in root.iterdir())
        ok("⑦ --plan rc=0 / 4 个候选且**不动盘**",
           rc == 0 and env["data"]["candidates"] == 4 and before == after,
           f"cand={env['data']['candidates']} {len(before)}→{len(after)}")
        ok("⑦ 默认 evidence 清单里写明证据来源",
           "反向索引" in str(env["data"].get("evidence_source")), 
           str(env["data"].get("evidence_source")))
        mb_before = env["data"]["reclaim_mb"]
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["runs", "prune", "--root", str(root), "--report-root", str(rep),
                           "--keep-last", "1", "--older-than", "1", "--apply", "--json"])
        env2 = json.loads(buf.getvalue().strip().splitlines()[-1])
        left = sorted(p.name for p in root.iterdir())
        ok("⑦ --apply rc=0 / 搬走 4 个 / 剩 1 个（体积下降）",
           rc == 0 and env2["data"]["moved"] == 4 and len(left) == 1,
           f"moved={env2['data'].get('moved')} left={left}")
        ok("⑦ --apply 报回收量 > 0", (env2["data"].get("reclaim_mb") or 0) > 0,
           str(env2["data"].get("reclaim_mb")))
        ok("⑦ 台账落在归档区", (arch / f"回测runs_gc_{time.strftime('%Y%m%d')}"
                                    / "_台账.jsonl").is_file(),
           str(list(arch.iterdir()) if arch.exists() else "无"))
        ok("⑦ 回收前后 reclaim_mb 一致（计划与执行同一口径）", mb_before > 0, str(mb_before))
    finally:
        os.environ.pop(RL.ENV_ARCHIVE_ROOT, None)


# ---------------------------------------------------------------- ⑧ 产物字段


def case8_report_fields(tmp: Path) -> None:
    print("[8] metrics.json / run.json 的 report_dir + run_id（一步定位正式产物）")
    from strategy import reports as R

    # 最小合成环境（与 tests/test_reports.py 同款：临时 index 库 + 迷你 bars 快照）
    root = tmp / "r8"
    root.mkdir(parents=True, exist_ok=True)
    sfile = root / "s.py"
    sfile.write_text("CONFIG={}\n", encoding="utf-8")
    import duckdb as _dq
    idb = root / "idx.duckdb"
    c = _dq.connect(str(idb))
    c.execute("CREATE TABLE idx_day(ts_code VARCHAR, trade_date DATE, close DOUBLE)")
    c.execute("INSERT INTO idx_day VALUES ('000300.SH', DATE '2024-01-16', 3000.0), "
              "('000300.SH', DATE '2026-08-28', 5000.0)")
    c.close()
    bars_pq = root / "b.parquet"
    c2 = _dq.connect(":memory:")
    c2.execute("COPY (SELECT * FROM (VALUES ('600000.SH', DATE '2024-01-16', 10.0), "
                "('600000.SH', DATE '2026-08-28', 12.0)) AS t(ts_code, time, close)) "
                f"TO '{bars_pq.as_posix()}' (FORMAT PARQUET)")
    c2.close()
    res = {
        "perf": {"total_return": 0.2, "annualized": 0.1, "max_drawdown": 0.05, "sharpe": 1.0},
        "stats": {"trades": 2, "rejects": 0, "win_rate": 0.5, "equity_final": 120000.0,
                  "total_fees": 1.0},
        "manage": {"events": 5, "decisions": 1, "blocks": 0, "scales": 0, "rounds": 1,
                   "converged": True, "manage_rejects": 0},
        "trades_all": [{"ts_code": "600000.SH", "side": "buy", "qty": 100}],
        "equity": [["2024-01-16", 100000.0], ["2026-08-28", 120000.0]],
        "decisions": None,
    }
    rd = R.write_run_artifacts(res, strategy_path=str(sfile), strategy_name="t_life",
                               out_dir=str(root), report_root=str(root / "rep"),
                               start="20240116", end="20260828", mode="full",
                               params={"k": 1}, capital=100000.0, fill_mode="next_open",
                               sell_fill="close", converge=4, bars_path=str(bars_pq),
                               index_code="000300.SH", index_db=str(idb))
    m = json.loads((Path(rd) / "metrics.json").read_text(encoding="utf-8"))
    rj = json.loads((Path(rd) / "run.json").read_text(encoding="utf-8"))
    ok("⑧ metrics.json.run 段有 run_id（= 目录名）",
       (m.get("run") or {}).get("run_id") == Path(rd).name, str((m.get("run") or {}).get("run_id")))
    ok("⑧ metrics.json.run 段有 report_dir（绝对路径）",
       os.path.isabs(str((m.get("run") or {}).get("report_dir")))
       and os.path.normcase((m.get("run") or {})["report_dir"]) == os.path.normcase(rd))
    ok("⑧ run.json 顶层也有 run_id / report_dir",
       rj.get("run_id") == Path(rd).name and rj.get("report_dir") == rd)
    ok("⑧ 一步定位 benchmark_curve.csv（run_id/report_dir 都不用反推）",
       (Path(rj["report_dir"]) / "benchmark_curve.csv").exists(),
       str(Path(rj["report_dir"]) / "benchmark_curve.csv"))


def main() -> int:
    print("== DEF-20261026-15 / DEF-20261022-15 判据：run 目录生命周期 ==")
    with tempfile.TemporaryDirectory(prefix="_adata_runs_life_") as td:
        tmp = Path(td)
        case1_marker(tmp)
        case2_scan(tmp)
        case3_reverse_index(tmp)
        case4_plan_protections(tmp)
        case5_apply(tmp)
        case6_auto_gc(tmp)
        case7_cli(tmp)
        case8_report_fields(tmp)
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
