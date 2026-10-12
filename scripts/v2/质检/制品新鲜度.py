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

🔴 **2026-10-08 修复（新模块深度审查 L8-02 / ALPHA-OPS-03 / MINE-01）：依赖集改用 cargo 的
`target/release/<bin>.d`**。旧实现对依赖目录 `rglob("*.rs")` 取最新，于是把**只在 test 目标编译**
的模块（`main.rs` 的 `#[cfg(test)] mod alpha_golden;` / `alpha_ops_oracle`）也算成产物依赖：

    实测（修复前）：md_tools.exe 12:10:55 < alpha_golden.rs 15:51:41 ⇒ 判 STALE、门禁 rc=1；
    而 `target/release/md_tools.d`（cargo 自己写的依赖清单）里**没有**这两个文件。

更糟的是「陈旧」文案指向的 `build.py build --release` **刷不绿**（实测：cargo no-op，
exe mtime 一字未变、该域依旧 rc=1）⇒ 一个**永远修不好的假红**，按本脚本自己的话
（见下）就是"训练人忽略门禁"。现口径：

  ① 优先读 `target/release/<bin>.d`（cargo 的真相，天然排除 cfg(test) 模块）；
  ② `.d` 缺失时回退 rglob，但**排除 `#[cfg(test)] mod X;` 声明的模块**；
  ③ 另把依赖闭包内各 `Cargo.toml` 计入（改依赖/feature 也要重建）；
  ④ **内建判据自检**（每次运行都跑，3 个场景）——判据本身也要被验牙。

## 用法

    python scripts\v2\质检\制品新鲜度.py [--json] [--fix]

`--fix` = 自动跑 `build.py build --release` 后再检（给日更收尾用）。
退出码：0 全新鲜（含自检通过）/ 1 有陈旧产物或自检不过 / 2 bad_args。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re as _re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# ⚠️ 独立运行时控制台可能是 GBK：旧版在打印 "✓" 时 UnicodeEncodeError 崩溃
# 而 rc=1（在本脚本语义里 = "有陈旧产物"）⇒ 二次假信号（2026-10-08 review ALPHA-OPS-03）。
# 与 因子对拍.py:34-38 同处置。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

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
    """→ [(产物文件名, [依赖的 src 目录…], [依赖清单 Cargo.toml…])]，依赖含**传递闭包**。"""
    members = []
    for cj in sorted(ROOT.glob("*/Cargo.toml")) + sorted(ROOT.glob("*/*/Cargo.toml")):
        if cj.parent == ROOT:
            continue  # 库根是 workspace 清单，不是成员
        info = _parse_cargo(cj)
        if info["package"]:
            info["dir"] = cj.parent
            info["toml"] = cj
            members.append(info)
    by_pkg = {m["package"]: m for m in members}
    out = []
    for m in members:
        if not m["bins"]:
            continue
        dirs = [m["dir"] / "src"]
        tomls = [m["toml"]]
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
                tomls.append(dep_cj)
                stack.extend(_parse_cargo(dep_cj)["path_deps"])
        for bin_name in m["bins"]:
            out.append((bin_name + (".exe" if sys.platform == "win32" else ""), dirs, tomls))
    return out


TARGETS = _build_targets()


# ---------------------------------------------------------------- 依赖集（cargo .d > rglob-cfg(test)）
_CFG_TEST_MOD = _re.compile(
    r"#\[cfg\(test\)\]\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;")

_NORM = lambda p: str(p).replace("\\", "/").lower()          # noqa: E731


def _under(p: str, d: Path) -> bool:
    a, b = _NORM(p), _NORM(d).rstrip("/")
    return a == b or a.startswith(b + "/")


def cfg_test_mods(dirs: list) -> set:
    """`#[cfg(test)] mod X;` 声明的模块名（这些 .rs 不进 bin 产物）。

    仅扫各 src 根下的文件（mod 声明只在入口/父模块里写）。
    """
    out = set()
    for d in dirs:
        if not d.exists():
            continue
        for f in d.glob("*.rs"):
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out |= set(_CFG_TEST_MOD.findall(txt))
    return out


def depfile_sources(bin_file: str, dirs: list):
    """cargo 的依赖清单 `target/release/<stem>.d` → 真正进产物的 .rs 列表。

    缺失/为空/解析不出任何本闭包内的文件 ⇒ None（调用方回退 rglob）。
    """
    dep = RELEASE / (Path(bin_file).stem + ".d")
    if not dep.exists():
        return None
    try:
        txt = dep.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    txt = txt.replace("\\\r\n", " ").replace("\\\n", " ")
    out = []
    for tok in txt.split():
        tok = tok.rstrip(":").replace("\\", "/")
        if not tok.lower().endswith(".rs"):
            continue
        if not any(_under(tok, d) for d in dirs):
            continue
        if Path(tok).exists():
            out.append(Path(tok))
    return out or None


def _rel(p: Path) -> str:
    """能相对仓库就相对（给报告用）；自检的临时目录不在仓库内 ⇒ 退回绝对路径。"""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def newest_src(dirs: list, bin_file: str = "") -> tuple:
    """返回 (最新 mtime, 该文件相对路径)。依赖集优先取 cargo 的 .d（排除 cfg(test) 模块）。"""
    files = depfile_sources(bin_file, dirs) if bin_file else None
    src = "depfile"
    if files is None:
        src = "rglob"
        skip = cfg_test_mods(dirs)
        files = []
        for d in dirs:
            if not d.exists():
                continue
            for p in d.rglob("*.rs"):
                if p.stem in skip and p.parent == d:
                    continue      # 只在 src 根下的同名模块才是那个 mod（子目录同名不算）
                files.append(p)
    best, who = 0.0, ""
    for p in files:
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m > best:
            best, who = m, _rel(p)
    return best, who, src


def status_of(exe: Path, dirs: list, tomls: list, bin_file: str = "") -> dict:
    """单片判据（自检直接调用它 ⇒ 自检测的就是生产逻辑）。"""
    if not exe.exists():
        return {"artifact": exe.name, "status": "MISSING", "artifact_mtime": None,
                "newest_src": None, "newest_src_mtime": None, "src_list": None}
    em = exe.stat().st_mtime
    sm, who, src = newest_src(dirs, bin_file or exe.name)
    for t in tomls:
        if t.exists() and t.stat().st_mtime > sm:
            sm, who, src = t.stat().st_mtime, _rel(t), src
    return {"artifact": exe.name,
            "status": "STALE" if em < sm else "OK",
            "artifact_mtime": em, "newest_src": who, "newest_src_mtime": sm, "src_list": src}


def check() -> list:
    rows = []
    for name, dirs, tomls in TARGETS:
        rows.append(status_of(RELEASE / name, dirs, tomls, name))
    return rows


# ---------------------------------------------------------------- 判据自检（**给判据验牙**）
def self_test(verbose: bool = False) -> list:
    """造 3 个场景，断言判据**真的会绿、也真的会红**。

    ⚠️ 2026-10-08 教训（本仓 deep-review「假绿比没有测试更糟」）：
    新加的判据必须自证——否则"排除 cfg(test)"这类修法可能顺手把真陈旧也放过。
    """
    cases = []
    with tempfile.TemporaryDirectory(prefix="freshness_selftest_") as td:
        root = Path(td)
        src = root / "src"
        src.mkdir()
        rel = root / "target"
        rel.mkdir()
        (src / "main.rs").write_text("#[cfg(test)]\nmod only_tests;\nmod real;\n", encoding="utf-8")
        (src / "only_tests.rs").write_text("// test-only\n", encoding="utf-8")
        (src / "real.rs").write_text("// production\n", encoding="utf-8")
        exe = rel / "demo.exe"
        exe.write_text("bin", encoding="utf-8")
        base = time.time()
        os.utime(exe, (base, base))
        os.utime(src / "real.rs", (base - 1000, base - 1000))
        os.utime(src / "main.rs", (base - 1000, base - 1000))
        os.utime(src / "only_tests.rs", (base + 1000, base + 1000))

        # 场景1：**只有** test-only .rs 比产物新 ⇒ 必须 OK（本条就是 2026-10-08 修的假红）
        st = status_of(exe, [src], [], "demo.exe")
        cases.append(("test-only .rs 更新 ⇒ 应判 OK",
                      st["status"] == "OK", f"实得 {st['status']}（newest={st['newest_src']}）"))
        # 场景2：非测试 .rs 更新 ⇒ 必须 STALE（守门不能被修法一起放过）
        os.utime(src / "real.rs", (base + 2000, base + 2000))
        st = status_of(exe, [src], [], "demo.exe")
        cases.append(("非测试 .rs 更新 ⇒ 应判 STALE",
                      st["status"] == "STALE",
                      f"实得 {st['status']}（newest={st['newest_src']}）"))
        # 场景3：Cargo.toml 更新 ⇒ 必须 STALE（改依赖/feature 也要重建）
        toml = root / "Cargo.toml"
        toml.write_text("[package]\nname='demo'\n", encoding="utf-8")
        os.utime(toml, (base + 3000, base + 3000))
        st = status_of(exe, [src], [toml], "demo.exe")
        cases.append(("Cargo.toml 更新 ⇒ 应判 STALE",
                      st["status"] == "STALE",
                      f"实得 {st['status']}（newest={st['newest_src']}）"))

    if verbose:
        for name, ok, note in cases:
            print("    %s %s%s" % ("✓" if ok else "✗", name, "" if ok else "  " + note))
    return [(n, ok) for n, ok, _ in cases]


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("制品新鲜度")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="release 产物是否比源码新")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fix", action="store_true", help="陈旧时先跑交付环 build 再检")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    st = self_test(verbose=not a.json)
    st_bad = [n for n, ok in st if not ok]

    rows = check()
    stale = [r for r in rows if r["status"] != "OK"]
    if stale and a.fix:
        print("检测到陈旧/缺失产物 → 跑交付环 build --release …")
        subprocess.run([PY, BUILD, "build", "--release"], cwd=str(ROOT))
        rows = check()
        stale = [r for r in rows if r["status"] != "OK"]

    if a.json:
        print(json.dumps({"schema": 1, "ok": not stale and not st_bad,
                          "data": {"artifacts": rows,
                                   "self_test": {"total": len(st), "failed": st_bad}}},
                         ensure_ascii=False))
    else:
        print("release 产物新鲜度（产物必须 >= 它依赖的最新源码；依赖集取 cargo 的 .d）")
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
        print("  判据自检 %d/%d 通过" % (len(st) - len(st_bad), len(st)))
        if st_bad:
            print("  自检不过 ⇒ 判据本身失效（改判据后必须重跑本自检）：%s" % "；".join(st_bad))
        if stale:
            print("\n  产物陈旧 ⇒ 端到端测试/对拍会跑**旧二进制**，结论不可信。")
            print("  修：python scripts\\md_tools\\build.py build --release")
        elif not st_bad:
            print("\n  全部新鲜 ✓")
    return 1 if (stale or st_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
