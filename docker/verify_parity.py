# -*- coding: utf-8 -*-
r"""verify_parity.py —— **Linux 制品 vs Windows 制品 的引擎级对拍**（判据 J1 的可执行形式）。

为什么必须有它（2026-10-23 立）：老板选的是「**一步到位：先把 Linux 版 Rust 引擎编译打通再容器化**」。
"能编出来"不等于"口径一样" —— 同一个 `strategy` 引擎在两种平台上吃同一份输入，
必须产出**逐位相同**的绩效、成交笔数与公司行为会计块，否则实盘/回测算的是两套账。

判据（任一不满足即 rc=1）：

| # | 判据 |
|:--|:--|
| P1 | 两侧 rc=0 |
| P2 | `data.perf` 全字段（含嵌套）逐位相同（≤1e-12） |
| P3 | 成交笔数相同 |
| P4 | `data.corporate_actions` 除 `path` 外全字段相同（`path` 是挂载点，属**环境事实**不属口径） |

用法（在仓根）：

    %PY% docker\verify_parity.py                      # 无除权事件表（纯撮合口径）
    %PY% docker\verify_parity.py --with-xdxr           # 挂 D 盘事实层，验证 ADATA_FACT_ROOT 覆盖生效
    %PY% docker\verify_parity.py --bars F --decisions F --capital 100000

前置：`docker build -f docker/Dockerfile.rust -t adata-rust:linux .`（或 `docker/build.sh`）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IMG = "adata-rust:linux"
WIN_EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
DEF_BARS = "apps/live/data/work/b2_lowvol/20261009/bars.day.rt.parquet"
DEF_DEC = "apps/live/data/work/b2_lowvol/20261009/decisions.parquet"
TOL = 1e-12


def _last_json(out: str) -> dict:
    for line in reversed(out.strip().splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            return json.loads(s)
    raise RuntimeError(f"没找到 JSON envelope（末 300 字符）：\n{out[-300:]}")


def _args(a: argparse.Namespace) -> list[str]:
    return ["backtest", "--bars", a.bars, "--decisions", a.decisions,
            "--capital", str(a.capital), *([] if a.with_xdxr else ["--no-xdxr"]), "--json"]


def _run_windows(a: argparse.Namespace) -> dict:
    if not WIN_EXE.exists():
        raise RuntimeError(f"Windows 制品不存在：{WIN_EXE}（先跑 build.py build --release）")
    p = subprocess.run([str(WIN_EXE), *_args(a)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=str(ROOT))
    if p.returncode != 0:
        raise RuntimeError(f"Windows 侧 rc={p.returncode}：{p.stderr[-600:]}")
    return _last_json(p.stdout)


def _run_linux(a: argparse.Namespace) -> dict:
    cmd = ["docker", "run", "--rm", "-v", f"{ROOT.as_posix()}:/w", "-w", "/w",
           "-e", "ADATA_ROOT=/w"]
    if a.with_xdxr:
        # 事实层在 D 盘：挂进去 + ADATA_FACT_ROOT 指过去（这一步同时验证运行时路径覆盖）
        cmd += ["-v", "D:/A-data:/data-d", "-e", "ADATA_FACT_ROOT=/data-d/fact"]
    cmd += [a.image, "/out/strategy", *_args(a)]
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError(f"Linux 侧 rc={p.returncode}：{p.stderr[-800:]}")
    return _last_json(p.stdout)


def _flatten(d, prefix=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(d, list):
        yield f"{prefix}.__len__", len(d)
    else:
        yield prefix, d


def _diff(win: dict, lin: dict) -> list[tuple[str, object, object]]:
    fw = dict(_flatten(win.get("perf") or {}))
    fl = dict(_flatten(lin.get("perf") or {}))
    bad: list[tuple[str, object, object]] = []
    for k in sorted(set(fw) | set(fl)):
        x, y = fw.get(k), fl.get(k)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            if abs(float(x) - float(y)) > TOL:
                bad.append((k, x, y))
        elif x != y:
            bad.append((k, x, y))
    tw, tl = len(win.get("trades") or []), len(lin.get("trades") or [])
    if tw != tl:
        bad.append(("trades.__len__", tw, tl))
    cw = {k: v for k, v in (win.get("corporate_actions") or {}).items() if k != "path"}
    cl = {k: v for k, v in (lin.get("corporate_actions") or {}).items() if k != "path"}
    if cw != cl:
        bad.append(("corporate_actions(除 path)", cw, cl))
    return bad


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Linux vs Windows 引擎对拍（判据 J1）")
    ap.add_argument("--bars", default=DEF_BARS)
    ap.add_argument("--decisions", default=DEF_DEC)
    ap.add_argument("--capital", default=100000.0, type=float)
    ap.add_argument("--with-xdxr", action="store_true", help="挂事实层验证除权会计 + 路径覆盖")
    ap.add_argument("--image", default=IMG)
    a = ap.parse_args(argv)

    print(f"=== J1 引擎对拍：Linux vs Windows（{'带' if a.with_xdxr else '不带'}除权事件表）===")
    print(f"  bars      = {a.bars}")
    print(f"  decisions = {a.decisions}")
    win = _run_windows(a)
    lin = _run_linux(a)
    print("  [P1] 两侧 rc=0 ✓")

    bad = _diff(win["data"], lin["data"])
    n_perf = len(set(dict(_flatten(win["data"].get("perf") or {}))))
    n_tr = len(win["data"].get("trades") or [])
    cw = win["data"].get("corporate_actions") or {}
    cl = lin["data"].get("corporate_actions") or {}
    print(f"  [P2] perf 字段 {n_perf} 个；[P3] trades {n_tr} 笔")
    if cw.get("events_loaded") or cl.get("events_loaded"):
        print(f"  [P4] events_loaded {cw.get('events_loaded')}/{cl.get('events_loaded')} · "
              f"applied {cw.get('corporate_actions_applied')}/{cl.get('corporate_actions_applied')} · "
              f"分红 {cw.get('dividends')}/{cl.get('dividends')}")
        print(f"       事件表路径（环境差异，不计判据）：{cw.get('path')!r} / {cl.get('path')!r}")

    if bad:
        print(f"✗ 差异 {len(bad)} 处：")
        for k, x, y in bad[:20]:
            print(f"   {k}: windows={x!r}  linux={y!r}")
        return 1
    print("✓ 逐位一致 —— Linux 制品与 Windows 制品**同一口径**（判据 J1 通过）")
    for k in ("total_return", "sharpe", "max_drawdown", "n_trades", "win_rate"):
        v = (win["data"].get("perf") or {}).get(k)
        if v is not None:
            print(f"   {k:16s} = {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
