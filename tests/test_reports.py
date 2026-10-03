# -*- coding: utf-8 -*-
r"""回测产物规范测试（reports.py + runs list CLI）。

跑法：%PY% F:\A-data\apps\strategy\tests\test_reports.py
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime

sys.path.insert(0, r"F:\A-data\apps")

from strategy import cli  # noqa: E402
from strategy.reports import (  # noqa: E402
    build_run_dir_name,
    list_runs,
    parse_run_dir_name,
    write_run_artifacts,
)

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def main() -> int:
    print("[1] 命名正本：build/parse 往返（含旧式兼容）")
    n = build_run_dir_name(datetime(2026, 9, 24, 22, 45, 30), "20240116", "20260828", "full")
    ok("命名 = 时刻_区间_模式", n == "20260924_224530_20240116-20260828_full", n)
    ok("解析往返", parse_run_dir_name(n) == {"when": "20260924_224530", "start": "20240116", "end": "20260828", "mode": "full"})
    legacy = parse_run_dir_name("20260830_203630_full")
    ok("旧式 <时刻>_<模式> 兼容", legacy == {"when": "20260830_203630", "start": None, "end": None, "mode": "full"}, legacy)
    ok("非法名 → None", parse_run_dir_name("random_dir") is None)
    try:
        build_run_dir_name(datetime.now(), "a", "b", "bad")
        ok("非法模式拒绝", False)
    except ValueError:
        ok("非法模式拒绝", True)

    print("[2] 一轮产物落盘（临时根目录）")
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        # 临时指数库（3 行合成数据）——测试不依赖真实 index.duckdb
        idb = os.path.join(root, "idx.duckdb")
        import duckdb as _dq
        _c = _dq.connect(idb)
        _c.execute("CREATE TABLE idx_day(ts_code VARCHAR, trade_date DATE, close DOUBLE)")
        _c.execute("INSERT INTO idx_day VALUES ('000300.SH', DATE '2024-01-16', 3000.0), "
                   "('000300.SH', DATE '2024-01-17', 3060.0), "
                   "('000300.SH', DATE '2026-08-28', 5000.0)")
        _c.close()
        # 迷你 bars 快照（benchmark 段需要读快照算等权曲线）
        bars_pq = os.path.join(root, "b.parquet")
        _c2 = _dq.connect(":memory:")
        _c2.execute("COPY (SELECT * FROM (VALUES ('600000.SH', DATE '2024-01-16', 10.0), "
                    "('600000.SH', DATE '2024-01-17', 10.5)) AS t(ts_code, time, close)) "
                    f"TO '{bars_pq}' (FORMAT PARQUET)")
        _c2.close()
        res = {
            "perf": {"total_return": 0.5, "annualized": 0.2, "max_drawdown": 0.1, "sharpe": 1.2},
            "stats": {"trades": 10, "rejects": 2, "win_rate": 0.6, "equity_final": 150000.0, "total_fees": 12.5},
            "manage": {"events": 100, "decisions": 5, "blocks": 3, "scales": 0,
                       "rounds": 2, "converged": True, "manage_rejects": 0},
            "trades_all": [{"ts_code": "600000.SH", "side": "buy", "qty": 100}],
            "equity": [["2024-01-16", 100000.0], ["2026-08-28", 150000.0]],
            "decisions": None,
        }
        rd = write_run_artifacts(res, strategy_path=sfile, strategy_name="t_strat", out_dir=root,
                                 report_root=root, start="20240116", end="20260828",
                                 mode="full", params={"k": 1}, capital=100000.0,
                                 fill_mode="next_open", sell_fill="close", converge=4,
                                 bars_path=bars_pq,
                                 index_code="000300.SH", index_db=idb)
        files = sorted(os.listdir(rd))
        ok("目录名规范", os.path.basename(rd).endswith("_20240116-20260828_full"), rd)
        for fn in ("metrics.json", "run.json", "report.md", "trades.json", "equity_curve.csv"):
            ok(f"产物 {fn}", fn in files, files)
        btxt = open(os.path.join(rd, "benchmark_curve.csv"), encoding="utf-8").read()
        ok("benchmark 三列（等权+指数）",
           "date,equal_weight,index_000300.SH" in btxt and "0.05" in btxt,
           btxt.splitlines()[:4])
        m = json.load(open(os.path.join(rd, "metrics.json"), encoding="utf-8"))
        ok("metrics.run 指纹字段齐",
           all(k in m["run"] for k in ("strategy_sha256", "bars_sha256", "engine_sha256",
                                       "fill_mode", "sell_fill", "capital", "converge", "params")), m["run"].keys())
        rep = open(os.path.join(rd, "report.md"), encoding="utf-8").read()
        ok("report.md 含绩效与指纹", "+50.00%" in rep and "策略回落" not in rep and "sha256" in rep)
        ok("equity_curve.csv 表头", open(os.path.join(rd, "equity_curve.csv"), encoding="utf-8").readline().strip() == "date,equity")
        import importlib.util
        if importlib.util.find_spec("matplotlib"):
            png = os.path.join(rd, "performance.png")
            ok("performance.png 生成（9 件套）", os.path.exists(png) and os.path.getsize(png) > 1000,
               os.path.getsize(png) if os.path.exists(png) else "缺文件")
        else:
            print("  skip performance.png（venv 无 matplotlib）")
        ok("run.json 含 defer_max（复现指纹）",
           "defer_max" in json.load(open(os.path.join(rd, "run.json"), encoding="utf-8")))
        # MINE-01（2026-10-03 review）：漏传的键必须留痕，否则"哪些键走了缺省"不可见
        _rj = json.load(open(os.path.join(rd, "run.json"), encoding="utf-8"))
        ok("run.json 含 defaults_applied（缺省清单）",
           isinstance(_rj.get("defaults_applied"), list), _rj.get("defaults_applied"))
        ok("run.json capital 记生效值而非 null（PY-02）",
           isinstance(_rj.get("capital"), (int, float)), _rj.get("capital"))
        ok("run.json 含 index_code",
           json.load(open(os.path.join(rd, "run.json"), encoding="utf-8")).get("index_code") == "000300.SH")
        # 缺指数库 → 回归两列（不阻断）
        rd2 = write_run_artifacts(res, strategy_path=sfile, strategy_name="t_strat", out_dir=root,
                                  report_root=root, start="20240116", end="20260828",
                                  mode="full", bars_path=bars_pq,
                                  index_db=os.path.join(root, "缺失.duckdb"))
        b2 = open(os.path.join(rd2, "benchmark_curve.csv"), encoding="utf-8").read()
        ok("无指数库 → 两列回归", "date,return\n" in b2, b2.splitlines()[:2])

    print("[3] 检索（list_runs + CLI runs list）")
    with tempfile.TemporaryDirectory() as root:
        for i, (when, ret) in enumerate([("20260901_100000", 0.1), ("20260924_224530", 0.5)]):
            d = os.path.join(root, "t_strat", f"{when}_20240116-20260828_full")
            os.makedirs(d, exist_ok=True)
            json.dump({"perf": {"total_return": ret, "sharpe": 1.0 + i},
                       "stats": {"trades": 3}, "manage": {"converged": True}},
                      open(os.path.join(d, "metrics.json"), "w", encoding="utf-8"))
        os.makedirs(os.path.join(root, "t_strat", "_debug", "batch1"), exist_ok=True)
        os.makedirs(os.path.join(root, "_preload_cache"), exist_ok=True)
        rows = list_runs(root)
        ok("检索条数（跳过 _ 机制目录）", len(rows) == 2, rows)
        ok("按时刻倒序", rows[0]["when"] == "20260924_224530" and rows[0]["total_return"] == 0.5, rows[0])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["runs", "list", "--root", root, "--json"])
        env = json.loads(buf.getvalue())
        ok("CLI runs list --json envelope", rc == 0 and env["ok"] and env["data"]["count"] == 2
           and env["schema"] == 1, buf.getvalue()[:120])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["runs", "list", "--root", root])
        ok("CLI 人读表格", rc == 0 and "t_strat" in buf.getvalue() and "+50.00%" in buf.getvalue(), buf.getvalue()[:160])

    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
