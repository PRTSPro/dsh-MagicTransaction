# -*- coding: utf-8 -*-
r"""制品新鲜度门禁：release 二进制必须比它依赖的源码新。

## 为什么需要（2026-10-02 全项目审查 TE-01）

门禁原先只跑 `test / clippy / fmt`，**没有交付环 `build`**。而 `cargo test` **不会重建
bin 产物**（`apps/strategy_rs` 没有 `tests/` 目录，其 bin 不进测试目标）—— 于是：

    改完 `.rs` → 跑门禁 → 全绿，但端到端测试与跨实现对拍驱动的是**磁盘上的旧 exe**。

实测（审查当日）：`strategy.exe` mtime 18:08:30 早于 `crates/sim_core/src/pf_crypto.rs`
18:10:26 ⇒ **在盘制品不含那笔资金费修复**，而 8 个门禁域全部通过。
测试侧也只有 `os.path.exists(STRATEGY_EXE)`（test_manage.py:23），没有任何一致性断言。

⇒ 源码与制品之间必须有显式判据，不能靠"我记得 build 过"。

## 判据

对每个 release 产物，取它依赖的源码目录下**最新** `.rs` 的 mtime；产物必须 **>=** 它。
不通过则 rc=1，并打印"哪个源文件比产物新"。

## 用法

    python scripts\v2\质检\制品新鲜度.py [--json] [--fix]

`--fix` = 自动跑 `build.py build --release` 后再检（给日更收尾用）。
退出码：0 全新鲜 / 1 有陈旧产物 / 2 bad_args。
"""
from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"F:\A-data")
RELEASE = ROOT / "scripts" / "md_tools" / "target" / "release"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
BUILD = str(ROOT / "scripts" / "md_tools" / "build.py")

# (产物文件名, 依赖的源码目录列表)
# 注意：`crates/sim_core` 是四个成员共用的口径层 —— 它一变，所有产物都该重建。
SIM_CORE = ROOT / "crates" / "sim_core" / "src"
TARGETS = [
    ("md_tools.exe", [ROOT / "scripts" / "md_tools" / "src", SIM_CORE]),
    ("strategy.exe", [ROOT / "apps" / "strategy_rs" / "src", SIM_CORE]),
    ("sim_train.exe", [ROOT / "apps" / "sim_train_rs" / "src", SIM_CORE]),
]


def newest_src(dirs: list) -> tuple:
    """返回 (最新 mtime, 该文件相对路径)。"""
    best, who = 0.0, ""
    for d in dirs:
        if not d.exists():
            continue
        for p in d.rglob("*.rs"):
            m = p.stat().st_mtime
            if m > best:
                best, who = m, str(p.relative_to(ROOT))
    return best, who


def check() -> list:
    rows = []
    for name, dirs in TARGETS:
        exe = RELEASE / name
        if not exe.exists():
            rows.append({"artifact": name, "status": "MISSING",
                         "artifact_mtime": None, "newest_src": None,
                         "newest_src_mtime": None})
            continue
        em = exe.stat().st_mtime
        sm, who = newest_src(dirs)
        rows.append({
            "artifact": name,
            "status": "STALE" if em < sm else "OK",
            "artifact_mtime": em, "newest_src": who, "newest_src_mtime": sm,
        })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="release 产物是否比源码新")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fix", action="store_true", help="陈旧时先跑交付环 build 再检")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    rows = check()
    stale = [r for r in rows if r["status"] != "OK"]
    if stale and a.fix:
        print("检测到陈旧/缺失产物 → 跑交付环 build --release …")
        subprocess.run([PY, BUILD, "build", "--release"], cwd=str(ROOT))
        rows = check()
        stale = [r for r in rows if r["status"] != "OK"]

    if a.json:
        print(json.dumps({"schema": 1, "ok": not stale, "data": {"artifacts": rows}},
                         ensure_ascii=False))
    else:
        print("release 产物新鲜度（产物必须 >= 它依赖的最新源码）")
        print("-" * 78)
        for r in rows:
            mark = {"OK": "✓", "STALE": "✗", "MISSING": "·"}[r["status"]]
            if r["status"] == "OK":
                print(f"  {mark} {r['artifact']:<16} 新鲜")
            elif r["status"] == "MISSING":
                print(f"  {mark} {r['artifact']:<16} 不存在（先 build.py build --release）")
            else:
                e = datetime.datetime.fromtimestamp(r["artifact_mtime"])
                s = datetime.datetime.fromtimestamp(r["newest_src_mtime"])
                print(f"  {mark} {r['artifact']:<16} **陈旧**：产物 {e:%H:%M:%S} "
                      f"< {r['newest_src']} {s:%H:%M:%S}")
        if stale:
            print("\n  产物陈旧 ⇒ 端到端测试/对拍会跑**旧二进制**，结论不可信。")
            print("  修：python scripts\\md_tools\\build.py build --release")
        else:
            print("\n  全部新鲜 ✓")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
