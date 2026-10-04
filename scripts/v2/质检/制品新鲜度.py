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

对每个 release 产物，取它**依赖闭包**内所有源码目录下最新 `.rs` 的 mtime；产物必须 **>=** 它。
不通过则 rc=1，并打印"哪个源文件比产物新"。

依赖闭包**从各成员 `Cargo.toml` 推导**（含传递 `path = ` 依赖），不手写表 ——
手写的必然随清单漂移，而**假阳性会和假阴性一样**训练人忽略门禁。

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

ROOT = Path(r"E:\A-data")
RELEASE = ROOT / "scripts" / "md_tools" / "target" / "release"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
BUILD = str(ROOT / "scripts" / "md_tools" / "build.py")

# ---------------------------------------------------------------- 依赖图（**从 Cargo.toml 推导**）
#
# 🔴 **不要退回硬编码表**（2026-10-02 实测教训）：首版把 `crates/sim_core/src` 硬列成
# **三个**产物的依赖，但 `scripts/md_tools/Cargo.toml` **根本没有 `sim_core` 依赖**
# （只有 duckdb + serde_json）⇒ 改了 `pf_crypto.rs` 后 `md_tools.exe` 被判"陈旧"，
# 而 `cargo build --release` 0.63s no-op 证明它确实不用重建 —— **假阳性**。
# 假阳性和假阴性一样有害：它训练人忽略门禁。手写依赖表必然随 Cargo.toml 漂移 ⇒ 改成推导。

import re as _re


def _parse_cargo(toml_path: Path) -> dict:
    """极简 Cargo.toml 读取：成员名 / [[bin]] 名 / path 依赖。不引 toml 库。"""
    txt = toml_path.read_text(encoding="utf-8", errors="replace")
    pkg = ""
    m = _re.search(r'^\[package\][^\[]*?^name\s*=\s*"([^"]+)"', txt, _re.M | _re.S)
    if m:
        pkg = m.group(1)
    bins = _re.findall(r'^\[\[bin\]\][^\[]*?^name\s*=\s*"([^"]+)"', txt, _re.M | _re.S)
    deps = _re.findall(r'^[A-Za-z0-9_-]+\s*=\s*\{[^}]*?path\s*=\s*"([^"]+)"', txt, _re.M)
    return {"package": pkg, "bins": bins, "path_deps": deps}


def _build_targets() -> list:
    """→ [(产物文件名, [依赖的 src 目录…])]，依赖含**传递闭包**。"""
    members = []
    for cj in sorted(ROOT.glob("*/Cargo.toml")) + sorted(ROOT.glob("*/*/Cargo.toml")):
        if cj.parent == ROOT:
            continue  # 库根是 workspace 清单，不是成员
        info = _parse_cargo(cj)
        if info["package"]:
            info["dir"] = cj.parent
            members.append(info)
    by_pkg = {m["package"]: m for m in members}
    out = []
    for m in members:
        if not m["bins"]:
            continue
        dirs = [m["dir"] / "src"]
        # 传递闭包：path 依赖的 crate 源码一变，本产物也该重建
        seen, stack = set(), list(m["path_deps"])
        while stack:
            rel = stack.pop()
            dep_dir = (m["dir"] / rel).resolve()
            if dep_dir in seen:
                continue
            seen.add(dep_dir)
            dirs.append(dep_dir / "src")
            dep_cj = dep_dir / "Cargo.toml"
            if dep_cj.exists():
                stack.extend(_parse_cargo(dep_cj)["path_deps"])
        for bin_name in m["bins"]:
            out.append((bin_name + (".exe" if sys.platform == "win32" else ""), dirs))
    return out


TARGETS = _build_targets()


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
