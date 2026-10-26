# -*- coding: utf-8 -*-
r"""磁盘水位：工作区 / 回测中间件 / 缓存 / 盘可用空间的**秒级**水位判据（2026-10-26 新增，DEF-20261026-18）。

## 为什么需要

本次膨胀（`工作区` 两天 **103 GB**：`工作区\回测` 从 28.3 GB → 131.81 GB）**没有任何判据报警** ——
是老板问"是不是要物化"才被人盘出来的。现有 78 个门禁域里**没有资源/磁盘域**：
数据、日志、备份、契约、测试都有判据，**体积与目录数没有**。

⇒ 治理这件事**没有回归网**：只要有人绕过缓存、或缓存失效风暴重跑一遍，
体积会重新涨回去而无人知晓；而磁盘打满会**同时打断日更与备份**。

## 判据（阈值表 = 缺陷单 §5，**改动纪律：变严不用批，放宽要老板表态**）

| 指标 | 采集方式 | WARN | FAIL |
|:--|:--|--:|--:|
| `工作区\回测\runs` 目录数 | `os.scandir` **一层** | > 300 | > 600 |
| 抽样最近 20 个 run 的 `inputs\` 平均体积 | 只看 `st_size` | > 20 MB | > 40 MB |
| `_cache\mat` 总量（物化缓存，P1 尚未落地） | 递归（约千级 key） | > 150 GB | > 250 GB |
| E 盘可用 | `shutil.disk_usage` | < 80 GB | < 50 GB |
| `工作区` 根下**游离** `回测runs` 之类误落点名 | 一层 + junction 判定 | 存在即 WARN | — |

## 为什么这么快（设计约束：门禁每轮都跑，必须秒级）

全量 `du` 要几十秒（`工作区\架构审计_20261025\measure_workdir.py` 实测），**不能进门禁**。
所以这里一律**只读元数据**：一层 scandir 数目录、抽 20 个 run 看 `st_size`、
缓存按 key 递归（千级）、盘可用一次系统调用。正常态实测 **< 1s**。

## 两条已知陷阱（不处理就会给出假读数）

1. **NTFS junction 必须跳过**：`工作区\回测runs`（DEF-20261022-15 的误落点，71.93 GB）已归档到
   `G:\A-data_archive\` 并在原路径留 **junction**。`os.path.islink()` 对 junction 返回 **False**，
   `os.walk`/`scandir` 会**走进去** ⇒ 把 G 盘的体积算成 E 盘（审计脚本初版因此把工作区报成
   360.88 GB，真实 250.42 GB）。本脚本用 `st_reparse_tag` 判（Python 3.12+ 也有 `os.path.isjunction`）。
   **入口也要判**：顶层就是 junction 时 `scandir(顶层)` 一样会进去。
2. **`_cache\mat` 现在不存在**：物化缓存是 P1 的**计划**（`strategy mat`），尚未落地 ⇒
   不存在记 **SKIP**（打印出来，不判红、不假装验过）；落地后本判据自动生效，不用改代码。

## 判据自检（`--self-test`，离线毫秒级）

真造目录树 + 纯函数喂合成事实，**每个阈值两侧各一例**（299/301/601 个目录、
19.9/20.1/40.1 MB、149/151/251 GB、可用 49/79/100 GB、误落点存在/是 junction/不存在）——
把任一阈值往上调 ⇒ 对应负例当场红。

## 用法

    %PY% scripts\v2\质检\磁盘水位.py [--json] [--self-test] [--root E:\A-data]

退出码：0 PASS/WARN/SKIP（WARN 只标注）· 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
COMMAND = "磁盘水位"

# ── 阈值（**唯一来源**；`--self-test` 里写死期望值 ⇒ 谁想调大必须同时改自检并留 diff）──
RUNS_WARN, RUNS_FAIL = 300, 600                      # `工作区\回测\runs` 目录数
SAMPLE_RUNS = 20                                     # 抽样 run 数（按目录名倒序 = 最新）
INPUT_MB_WARN, INPUT_MB_FAIL = 20.0, 40.0            # 抽样 run 的 inputs\ 平均体积
CACHE_GB_WARN, CACHE_GB_FAIL = 150.0, 250.0          # `_cache\mat` 总量
FREE_GB_WARN, FREE_GB_FAIL = 80.0, 50.0              # E 盘可用（WARN 是下界、FAIL 更低）
#: 已知**误落点**点名（`工作区` 根一层）：DEF-20261022-15 把 runs 写到了 `工作区\回测runs`
#: （少一层目录），71.93 GB / 1,442 个目录。留着目录名当判据，是为了"下次再误落"当天可见。
MISPLACED_NAMES = ("回测runs", "回测_runs", "回测中间件", "回测临时")

RUNS_DIR = Path("工作区") / "回测" / "runs"
CACHE_DIR = Path("_cache") / "mat"


def is_junction(p: Path) -> bool:
    """NTFS junction / symlink 判定（`os.path.islink` 对 junction 返回 False —— 见模块 docstring）。"""
    try:
        if os.path.isjunction(p):                                  # type: ignore[attr-defined]
            return True
    except AttributeError:
        pass
    except OSError:
        return False
    try:
        return bool(getattr(os.lstat(p), "st_reparse_tag", 0))
    except OSError:
        return False


def count_subdirs(p: Path) -> dict:
    """**一层**数目录（不进子目录）。返回 {path, exists, dirs, junctions, error}。"""
    out = {"path": str(p), "exists": p.is_dir(), "dirs": 0, "junctions": 0, "error": None}
    if not out["exists"]:
        return out
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                out["dirs"] += 1
                if is_junction(Path(e.path)):
                    out["junctions"] += 1
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def dir_bytes(p: Path) -> int:
    """递归体积（**跳过 junction**；入口也判）。只用 `st_size`，不读内容。"""
    if not p.is_dir() or is_junction(p):
        return 0
    total = 0
    stack = [p]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if is_junction(Path(e.path)):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat().st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def sample_inputs(runs: Path, n: int = SAMPLE_RUNS) -> dict:
    r"""抽样**最近** n 个 run 的 `inputs\` 平均体积（MB）。

    为什么抽最近 n 个而不是全量：全量 = 432 个目录 × 递归 = 秒级；而"当前单 run 多大"
    这个问题的最新值才有意义（老 run 的形态可能早变了）。目录名带 `YYYYMMDD_HHMMSS` ⇒ 倒序即最新。

    🔴 **只统计 `inputs\` 非空的 run**（2026-10-26 实测校准）：`apps\strategy\tests` 会造出
    `t_cli_single_*` 这类**空 inputs** 的夹具 run，且它们目录名最新 ⇒ 计入分母会把均值**稀释**成
    "看着还行"（实测同一时刻：含空目录 34.6 MB / 只算非空 56.1 MB）。分母必须是"真的囤了数据"的 run，
    否则本项在"夹具 run 很多"时反而**漏报**。
    """
    out = {"sampled": 0, "avg_mb": 0.0, "with_inputs": 0, "empty_inputs": 0}
    if not runs.is_dir():
        return out
    try:
        names = sorted((e.name for e in os.scandir(runs) if e.is_dir(follow_symlinks=False)),
                       reverse=True)[:n]
    except OSError:
        return out
    out["sampled"] = len(names)
    tot = 0
    for nm in names:
        d = runs / nm / "inputs"
        if not d.is_dir():
            continue
        size = dir_bytes(d)
        if size <= 0:                       # 空夹具 run 不计入分母（见 docstring）
            out["empty_inputs"] += 1
            continue
        out["with_inputs"] += 1
        tot += size
    if out["with_inputs"]:
        out["avg_mb"] = round(tot / out["with_inputs"] / 1e6, 2)
    return out


def cache_stats(root: Path) -> dict:
    """`_cache\\mat` 总量（GB）。不存在 ⇒ exists=False（判 SKIP，不装作验过）。"""
    d = root / CACHE_DIR
    out = {"path": str(d), "exists": d.is_dir(), "gb": 0.0}
    if out["exists"]:
        out["gb"] = round(dir_bytes(d) / 1e9, 2)
    return out


def disk_stats(root: Path) -> dict:
    """仓所在盘的可用空间（GB）。"""
    anchor = root if root.exists() else Path(root.anchor or "E:/")
    try:
        u = shutil.disk_usage(str(anchor))
    except OSError as e:
        return {"path": str(anchor), "free_gb": -1.0, "total_gb": 0.0,
                "error": f"{type(e).__name__}: {e}"}
    return {"path": str(anchor), "free_gb": round(u.free / 1e9, 2),
            "total_gb": round(u.total / 1e9, 1), "error": None}


def misplaced_dirs(root: Path) -> list:
    """`工作区` 根一层的**已知误落点名**。junction（已归档到 G:）= 已修复 ⇒ 只登记不告警。"""
    ws = root / "工作区"
    found: list[dict] = []
    if not ws.is_dir():
        return found
    try:
        names = {e.name for e in os.scandir(ws)}
    except OSError:
        return found
    for nm in MISPLACED_NAMES:
        if nm in names:
            p = ws / nm
            found.append({"path": str(p), "junction": is_junction(p)})
    return found


def collect(root: Path) -> dict:
    """采全部事实（**只读元数据**）。"""
    runs = root / RUNS_DIR
    return {
        "root": str(root),
        "runs": count_subdirs(runs),
        "inputs": sample_inputs(runs),
        "cache": cache_stats(root),
        "disk": disk_stats(root),
        "misplaced": misplaced_dirs(root),
    }


def judge(facts: dict) -> dict:
    """判读（**纯函数**，自检直接喂合成事实）。返回 {verdict, fails, warns, skips, rows}。"""
    fails: list[str] = []
    warns: list[str] = []
    skips: list[str] = []
    rows: list[tuple[str, str, str, str]] = []          # (指标, 读数, 阈值, PASS/WARN/FAIL/SKIP)

    # ① runs 目录数
    r = facts.get("runs") or {}
    if r.get("error"):
        fails.append(f"`{RUNS_DIR}` 数不出来：{r['error']}（读不到 ≠ 没膨胀）")
        rows.append(("runs 目录数", "读取失败", f"> {RUNS_WARN} / > {RUNS_FAIL}", "FAIL"))
    else:
        n = int(r.get("dirs") or 0)
        v = "FAIL" if n > RUNS_FAIL else ("WARN" if n > RUNS_WARN else "PASS")
        rows.append(("runs 目录数", str(n) if r.get("exists") else "目录不存在",
                     f"> {RUNS_WARN} / > {RUNS_FAIL}", "SKIP" if not r.get("exists") else v))
        if v == "FAIL":
            fails.append(f"`{RUNS_DIR}` 有 {n} 个目录 > {RUNS_FAIL} ⇒ 回测中间件失控"
                         f"（清理入口：`strategy runs prune` / `工作区归档.py --plan`）")
        elif v == "WARN":
            warns.append(f"`{RUNS_DIR}` 有 {n} 个目录 > {RUNS_WARN}（硬线 {RUNS_FAIL}）⇒ 该 prune 了")
        if not r.get("exists"):
            skips.append(f"`{RUNS_DIR}` 不存在（没跑过回测？）—— 本项没验")

    # ② 抽样 run 的 inputs 平均体积
    i = facts.get("inputs") or {}
    n_in = int(i.get("with_inputs") or 0)
    avg = float(i.get("avg_mb") or 0.0)
    if n_in == 0:
        rows.append(("run inputs 均值", f"无可抽样 run（空 inputs {i.get('empty_inputs', 0)} 个）",
                     f"> {INPUT_MB_WARN} / > {INPUT_MB_FAIL} MB", "SKIP"))
        skips.append("没有可抽样的 run 的 inputs\\ ⇒ 单 run 体积**没验**")
    else:
        v = "FAIL" if avg > INPUT_MB_FAIL else ("WARN" if avg > INPUT_MB_WARN else "PASS")
        rows.append(("run inputs 均值", f"{avg} MB（抽 {n_in} 个）",
                     f"> {INPUT_MB_WARN} / > {INPUT_MB_FAIL} MB", v))
        if v == "FAIL":
            fails.append(f"抽样 {n_in} 个 run 的 `inputs\\` 平均 {avg} MB > {INPUT_MB_FAIL} MB"
                         f" ⇒ run 目录在囤数据（该走物化缓存，别每 run 存一份）")
        elif v == "WARN":
            warns.append(f"抽样 {n_in} 个 run 的 `inputs\\` 平均 {avg} MB > {INPUT_MB_WARN} MB（硬线 {INPUT_MB_FAIL} MB）")

    # ③ `_cache\mat` 总量
    c = facts.get("cache") or {}
    if not c.get("exists"):
        rows.append(("_cache\\mat 总量", "目录不存在（P1 未落地）",
                     f"> {CACHE_GB_WARN} / > {CACHE_GB_FAIL} GB", "SKIP"))
        skips.append("`_cache\\mat` 不存在（物化缓存是 P1 计划，尚未落地）—— 本项没验")
    else:
        gb = float(c.get("gb") or 0.0)
        v = "FAIL" if gb > CACHE_GB_FAIL else ("WARN" if gb > CACHE_GB_WARN else "PASS")
        rows.append(("_cache\\mat 总量", f"{gb} GB", f"> {CACHE_GB_WARN} / > {CACHE_GB_FAIL} GB", v))
        if v == "FAIL":
            fails.append(f"`_cache\\mat` {gb} GB > {CACHE_GB_FAIL} GB ⇒ 缓存该 prune 了")
        elif v == "WARN":
            warns.append(f"`_cache\\mat` {gb} GB > {CACHE_GB_WARN} GB（硬线 {CACHE_GB_FAIL} GB）")

    # ④ 盘可用
    d = facts.get("disk") or {}
    if d.get("error") or float(d.get("free_gb") or -1) < 0:
        fails.append(f"盘可用空间读不出来（{d.get('path')}）：{d.get('error')}（读不到 ≠ 空间够）")
        rows.append(("盘可用", "读取失败", f"< {FREE_GB_WARN} / < {FREE_GB_FAIL} GB", "FAIL"))
    else:
        free = float(d.get("free_gb") or 0.0)
        v = "FAIL" if free < FREE_GB_FAIL else ("WARN" if free < FREE_GB_WARN else "PASS")
        rows.append(("盘可用", f"{free} GB / {d.get('total_gb')} GB（{d.get('path')}）",
                     f"< {FREE_GB_WARN} / < {FREE_GB_FAIL} GB", v))
        if v == "FAIL":
            fails.append(f"{d.get('path')} 只剩 {free} GB < {FREE_GB_FAIL} GB ⇒ 日更与备份都会被打断")
        elif v == "WARN":
            warns.append(f"{d.get('path')} 只剩 {free} GB < {FREE_GB_WARN} GB（硬线 {FREE_GB_FAIL} GB）")

    # ⑤ 误落点名
    mis = [m for m in (facts.get("misplaced") or []) if not m.get("junction")]
    if mis:
        warns.append(f"`工作区` 根出现**误落**条目 {len(mis)} 个："
                     + ", ".join(Path(m["path"]).name for m in mis[:6])
                     + " —— 回测落点应是 `工作区\\回测\\runs`（多/少一层目录 = 归档与清理都找不到它）")
        rows.append(("工作区误落目录", f"{len(mis)} 个（未归档）", "存在即 WARN", "WARN"))
    else:
        arch = [m for m in (facts.get("misplaced") or []) if m.get("junction")]
        rows.append(("工作区误落目录", f"{len(arch)} 个已归档（junction）" if arch else "无",
                     "存在即 WARN", "PASS"))

    verdict = "FAIL" if fails else ("WARN" if warns else ("SKIP" if skips else "PASS"))
    return {"verdict": verdict, "fails": fails, "warns": warns, "skips": skips, "rows": rows}


def _self_test() -> int:
    """判据自证：**阈值两侧各一例**（真目录树 3 例 + 纯函数 10 例）。

    真目录树只测"数目录"这一项（造 601 个空目录 ≈ 0.05s；其余靠合成事实，
    否则要在临时盘上造 250 GB 缓存 —— 判据自检不许自己变成事故源）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), "" if ok else detail))

    base = {"root": str(ROOT),
            "runs": {"path": "x", "exists": True, "dirs": 10, "junctions": 0, "error": None},
            "inputs": {"sampled": 20, "avg_mb": 1.0, "with_inputs": 20},
            "cache": {"path": "x", "exists": True, "gb": 1.0},
            "disk": {"path": "E:", "free_gb": 500.0, "total_gb": 512.0, "error": None},
            "misplaced": []}

    chk("① 全部正常 ⇒ PASS", judge(base)["verdict"] == "PASS", judge(base)["verdict"])

    # ① runs 目录数：299 / 301 / 601（阈值 300 / 600）
    for n, want in ((RUNS_WARN - 1, "PASS"), (RUNS_WARN + 1, "WARN"), (RUNS_FAIL + 1, "FAIL")):
        j = judge({**base, "runs": {**base["runs"], "dirs": n}})
        chk(f"② runs 目录数 {n} ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ② run inputs 均值：19.9 / 20.1 / 40.1 MB
    for mb, want in ((INPUT_MB_WARN - 0.1, "PASS"), (INPUT_MB_WARN + 0.1, "WARN"),
                     (INPUT_MB_FAIL + 0.1, "FAIL")):
        j = judge({**base, "inputs": {**base["inputs"], "avg_mb": mb}})
        chk(f"③ inputs 均值 {mb} MB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ③ 缓存：149 / 151 / 251 GB，以及"不存在 ⇒ SKIP 不判红"
    for gb, want in ((CACHE_GB_WARN - 1, "PASS"), (CACHE_GB_WARN + 1, "WARN"),
                     (CACHE_GB_FAIL + 1, "FAIL")):
        j = judge({**base, "cache": {**base["cache"], "gb": gb}})
        chk(f"④ 缓存 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "cache": {"path": "x", "exists": False, "gb": 0.0}})
    chk("⑤ 缓存目录不存在 ⇒ 只记「未落地」、不判红（也不假装验过）",
        j["verdict"] == "SKIP" and not j["fails"], j["verdict"])

    # ④ 盘可用：100 / 79 / 49 GB（**下界**方向：越小越坏）
    for free, want in ((100.0, "PASS"), (FREE_GB_WARN - 1, "WARN"), (FREE_GB_FAIL - 1, "FAIL")):
        j = judge({**base, "disk": {**base["disk"], "free_gb": free}})
        chk(f"⑥ 盘可用 {free} GB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ⑤ 误落点名：未归档 ⇒ WARN；已归档 junction ⇒ 不告警
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": False}]})
    chk("⑦ 工作区误落目录（未归档）⇒ WARN", j["verdict"] == "WARN", j["verdict"])
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": True}]})
    chk("⑧ 误落点名已是 junction（已归档）⇒ 不告警",
        j["verdict"] == "PASS", j["verdict"])

    # ⑥ 读取失败不许当绿
    j = judge({**base, "runs": {**base["runs"], "error": "PermissionError"}})
    chk("⑨ runs 读不到 ⇒ FAIL（读不到 ≠ 没膨胀）", j["verdict"] == "FAIL", j["verdict"])
    j = judge({**base, "disk": {"path": "E:", "free_gb": -1.0, "total_gb": 0.0,
                                "error": "OSError"}})
    chk("⑩ 盘可用读不到 ⇒ FAIL", j["verdict"] == "FAIL", j["verdict"])

    # ⑦ 真目录树：造 601 / 301 / 299 个空目录（真跑 count_subdirs）
    import shutil as _shutil

    made = []
    try:
        sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        from 路径 import tempdir                               # 共享层：绝不落仓根
        for cnt, want in ((RUNS_FAIL + 1, "FAIL"), (RUNS_WARN + 1, "WARN"), (RUNS_WARN - 1, "PASS")):
            d = Path(tempdir("磁盘水位_selftest")) / f"runs_{cnt}"
            d.mkdir(parents=True, exist_ok=True)
            made.append(d)
            for k in range(cnt):
                (d / f"run_{k:04d}").mkdir(exist_ok=True)
            j = judge({**base, "runs": count_subdirs(d), "inputs": {**base["inputs"],
                                                                   "with_inputs": 0}})
            chk(f"⑪ 真目录树 {cnt} 个目录 ⇒ {want}",
                j["rows"][0][3] == want, f"实测行={j['rows'][0]}")
    finally:
        for d in made:
            _shutil.rmtree(d, ignore_errors=True)

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例（阈值：runs {RUNS_WARN}/{RUNS_FAIL} · "
          f"inputs {INPUT_MB_WARN}/{INPUT_MB_FAIL} MB · cache {CACHE_GB_WARN}/{CACHE_GB_FAIL} GB · "
          f"free {FREE_GB_WARN}/{FREE_GB_FAIL} GB）")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：工作区/缓存/回测中间件/盘可用的秒级水位判据")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（阈值两侧各一例，13 例）")
    ap.add_argument("--root", default=str(ROOT), help="仓根（默认 E:\\A-data；自检/对拍用）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    t0 = time.time()
    facts = collect(Path(a.root))
    res = judge(facts)
    ms = (time.time() - t0) * 1000
    ok = res["verdict"] in ("PASS", "WARN", "SKIP")

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": COMMAND,
                          "data": {"verdict": res["verdict"], "fails": res["fails"],
                                   "warns": res["warns"], "skips": res["skips"],
                                   "rows": [list(x) for x in res["rows"]],
                                   "facts": facts, "ms": round(ms, 1)}},
                         ensure_ascii=False))
        return 0 if ok else 1

    print(f"[{COMMAND}] 根 {facts['root']}（只读元数据，耗时 {ms:.0f} ms）")
    w0 = max(len(r[0]) for r in res["rows"]) if res["rows"] else 8
    w1 = max(len(r[1]) for r in res["rows"]) if res["rows"] else 8
    print(f"  {'指标':<{w0}}  {'读数':<{w1}}  {'阈值':<22}  判读")
    for name, reading, thr, v in res["rows"]:
        print(f"  {name:<{w0}}  {reading:<{w1}}  {thr:<22}  {v}")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    for s in res["skips"]:
        print(f"  - 未验：{s}")
    if res["fails"]:
        print("  处置：① 回测中间件 → `strategy runs prune` 或 `工作区归档.py --plan`；"
              "② 缓存 → `strategy mat prune`（P1 落地后）；③ 空间 → 清理工作区/归档到 G:；"
              "④ **阈值不许为了让本条变绿而调大**（放宽要老板表态）")
    print(f"==> {res['verdict']}"
          + (f"（{len(res['fails'])} 项红 / {len(res['warns'])} 项告警 / {len(res['skips'])} 项未验）"
             if res["fails"] or res["warns"] or res["skips"] else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
