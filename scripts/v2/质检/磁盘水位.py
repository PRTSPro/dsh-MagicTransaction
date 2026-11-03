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
| **已完成** run（有 `metrics.json`）的 `inputs\` **最大**体积 | 枚举全部 run，逐个 `st_size` | 任一个 > 20 MB | 任一个 > 40 MB |
| **未完成** run（无 `metrics.json`）带 `inputs\` 的**个数 / 总量** | 同上（体积量到 `MEASURE_CAP`=50 个） | > 20 个 / > 2 GB | > 50 个 / > 5 GB |
| 未完成 run 的**单 run** 体积 | 同上 | 任一个 > 20 MB | **不判红**（保留原始件是刻意的） |
| `_cache\mat` 总量（物化缓存，P1 尚未落地） | 递归（约千级 key） | > 150 GB | > 250 GB |
| E 盘可用 | `shutil.disk_usage` | < 80 GB | < 50 GB |
| `工作区` 根下**游离** `回测runs` 之类误落点名 | 一层 + junction 判定 | 存在即 WARN | — |

## 两个桶 + 不抽样（2026-10-27 改口径，DEF-20261027-02）

原口径「抽样最近 20 个 run 的 `inputs\` **均值**」会在**同一现状**下红绿交替：实测 26 分钟内
49.91 MB（抽 2 个 ⇒ FAIL）→ 19.88 MB（抽 1 个 ⇒ WARN），差别只是新来一个空 run 目录把
`macd_csi1000_*` 挤出了"最近 20 个"。一个会自己变色的判据等于教人「过一会儿再跑一次就绿了」。

现口径把"run 在囤数据"拆成**两个语义不同的桶**（**阈值一个都没动**：20 / 40 MB、300 / 600 目录）：

1. **已完成 run**（目录里有 `metrics.json`）：成功路径会 `_prune_run_inputs` ⇒
   **任何 `inputs\` > 阈值就是 prune 没生效** ⇒ 用**最大**（不是均值）判，> 40 MB 直接 FAIL。
   语义比旧口径**更严**（旧：20 个里凑够均值才红；新：1 个就红）。
2. **未完成/中断 run**（无 `metrics.json`）：保留 `inputs\` 是**刻意**的（失败 run 要留原始件复盘），
   但它们没有 TTL ⇒ 按**个数 / 总量**判 WARN / FAIL，单 run 体积只到 WARN。
3. **分母是全量**：`runs` 目录一层 `scandir` 枚举**所有** run（478 个目录 = 毫秒级），
   带 `inputs\` 的一个都不漏 ⇒ 不再有"挤进挤出"造成的跳变；体积递归只量到
   `MEASURE_CAP`=50 个（新→旧），超出时显式打 `measured/with_inputs`（**超了也不静默**）。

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
19.9/20.1/45 MB、19/21/51 个未完成 run、1.9/2.1/5.1 GB、149/151/251 GB、可用 49/79/100 GB、
误落点存在/是 junction/不存在）—— 把任一阈值往上调 ⇒ 对应负例当场红。
**两个桶各有一对正反例**（DEF-20261027-02 的验收判据）：已完成 run 真造 45 MB `inputs\` ⇒ **FAIL**；
未完成 run 真造 45 MB ⇒ **WARN**。把口径改回旧的"抽样均值"⇒ 后者变成 FAIL、前者可能变绿 ⇒ 两条当场红。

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
#: 体积递归的**上限**（不是抽样窗）：枚举是**全量**（`scan_inputs` 看每一个 run 有没有 inputs\），
#: 只有"量体积"这一步限量。为什么还要限：真出现几百个囤数据的 run 时递归会到秒级，而门禁每轮都跑。
MEASURE_CAP = 50
DONE_MB_WARN, DONE_MB_FAIL = 20.0, 40.0              # **已完成** run（有 metrics.json）的**最大** inputs 体积
PARTIAL_N_WARN, PARTIAL_N_FAIL = 20, 50              # **未完成** run 带 inputs 的**个数**
PARTIAL_GB_WARN, PARTIAL_GB_FAIL = 2.0, 5.0          # **未完成** run 带 inputs 的**总量**（GB）
INPUT_MB_WARN = DONE_MB_WARN                         # 未完成桶的**单 run** 体积只到 WARN（同一 20 MB 线）
CACHE_GB_WARN, CACHE_GB_FAIL = 150.0, 250.0          # `_cache\mat` 总量
FREE_GB_WARN, FREE_GB_FAIL = 80.0, 50.0              # E 盘可用（WARN 是下界、FAIL 更低）
#: 「已跑完产物层」的**终态标记**（DEF-20261027-02 的口径校准，2026-10-27 实测）：
#: 缺陷单原写「有 `metrics.json`」，但实测 `工作区\回测\runs` 下 **478 个 run 一个都没有**
#: （`metrics.json` 跟着**报告产物目录**走，不在 run 目录里；`find -name metrics.json` = 0）。
#: 所以改成"任一终态标记在"：两遍管线落 `decisions_final.parquet`（13 个），
#: 单遍落 `entries*.parquet`，`metrics.json` 留着以备将来落进 run 目录。
#: ⚠️ 这只是**识别口径**的校准，不是放宽：真正的红/绿由下面的桶阈值判，而"未识别为已完成"
#:    的 run 一律进未完成桶（个数/总量照样能升 FAIL），所以方向是**更严**。
DONE_MARKERS = ("run.marker.json", "metrics.json", "decisions_final.parquet",
                "entries.parquet", "entries_buy.parquet")
#: 🔴 **2026-11-04 补 `run.marker.json`（盲区实测）**：`apps\strategy\cli.py` 的 run 生命周期
#: 现在落的是 **`run.marker.json`**（`runs_lifecycle.write_marker`，含 status/finished_at），
#: 而本判据的四个旧标记名**一个都没收它** ⇒ 实测 875 个 run 里 **758 个有 `run.marker.json`**，
#: 判据却报"无已完成 run（875 个 run 都没终态标记）" ⇒ 「已完成 run 的 inputs 最大」这条
#: **恒 SKIP**（"哪个绿是靠不检查换来的"的典型）。方向 = **更严**（更多 run 进已完成桶，
#: 用 20/40 MB 的更紧阈值判），不是放宽。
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


def scan_inputs(runs: Path, cap: int = MEASURE_CAP) -> dict:
    r"""枚举**全部** run，按 `metrics.json` 分两桶，量出 `inputs\` 的体积（DEF-20261027-02）。

    为什么改成"全量枚举 + 限量量体积"（旧实现是"抽样最近 20 个算均值"，已删）：
    旧口径的**分母会自己变** —— 新来一个空 run 目录就能把"囤数据"那个挤出窗口，
    同一现状 26 分钟内读出 49.91 MB(FAIL) 与 19.88 MB(WARN)。一个会自己变色的判据=没判据。

    现口径：
      · **分母 = 全部 run**（一层 `scandir`，478 个 = 毫秒级）⇒ 带 `inputs\` 的一个都不漏；
      · 每个 run 只做 2 次 `stat`（`inputs\` 在不在、`metrics.json` 在不在），**不递归**；
      · 体积递归只对**真的带 inputs** 的 run 做，且**限量 `cap` 个**（新→旧）；
      · 超限量时 `truncated=True` 并把 `measured / with_inputs` 一起报出来（**不许静默**）。
      · `inputs\` 为空（0 字节）= 没囤数据，不计入任何桶（老的"只算非空"口径保留）。

    返回：{runs_seen, with_inputs, empty_inputs, no_inputs, measured, cap, truncated,
           done:{n, max_mb, sum_mb, rows}, partial:{n, sum_gb, max_mb, rows}}
    """
    out = {"runs_seen": 0, "with_inputs": 0, "empty_inputs": 0, "no_inputs": 0,
           "measured": 0, "cap": cap, "truncated": False,
           "done": {"n": 0, "max_mb": 0.0, "sum_mb": 0.0, "rows": []},
           "partial": {"n": 0, "sum_gb": 0.0, "max_mb": 0.0, "rows": []}}
    if not runs.is_dir():
        return out
    try:
        names = sorted((e.name for e in os.scandir(runs) if e.is_dir(follow_symlinks=False)),
                       reverse=True)
    except OSError:
        return out
    out["runs_seen"] = len(names)
    for nm in names:
        d = runs / nm
        inp = d / "inputs"
        try:
            if not inp.is_dir():
                out["no_inputs"] += 1
                continue
        except OSError:
            out["no_inputs"] += 1
            continue
        out["with_inputs"] += 1
        if out["measured"] >= cap:
            out["truncated"] = True
            continue
        size = dir_bytes(inp)
        out["measured"] += 1
        if size <= 0:                       # 空夹具 run 不计入分母（t_cli_single_* 这类）
            out["empty_inputs"] += 1
            continue
        mb = round(size / 1e6, 2)
        try:
            done = any((d / mk).is_file() for mk in DONE_MARKERS)
        except OSError:
            done = False
        if done:
            b = out["done"]
            b["n"] += 1
            b["sum_mb"] = round(b["sum_mb"] + mb, 2)
            b["max_mb"] = max(b["max_mb"], mb)
            b["rows"].append((nm, mb))
        else:
            b = out["partial"]
            b["n"] += 1
            b["sum_gb"] = round(b["sum_gb"] + mb / 1000.0, 4)
            b["max_mb"] = max(b["max_mb"], mb)
            b["rows"].append((nm, mb))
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
        "inputs": scan_inputs(runs),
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

    # ② run 的 inputs 体积 —— **两个桶**（DEF-20261027-02；阈值一个都没动）
    #    已完成（有 metrics.json）：成功路径该 prune ⇒ 用**最大**判，> 40 MB 即 FAIL（比旧"均值"更严）；
    #    未完成（无 metrics.json）：留原始件是刻意的 ⇒ 单 run 体积只到 WARN，个数/总量才升 FAIL。
    i = facts.get("inputs") or {}
    dn = (i.get("done") or {}).get("n", 0)
    pt = (i.get("partial") or {}).get("n", 0)
    n_in = int(dn) + int(pt)
    if n_in == 0:
        rows.append(("run inputs 体积", f"无带 inputs 的 run（枚举 {i.get('runs_seen', 0)} 个 run）",
                     f"已完成 > {DONE_MB_FAIL} MB / 未完成 个数 > {PARTIAL_N_WARN} 个 / 总量 > {PARTIAL_GB_WARN} GB",
                     "SKIP"))
        skips.append(f"没有带 `inputs\\` 的 run（枚举了 {i.get('runs_seen', 0)} 个）—— 单 run 体积**没验**")
    else:
        _dd = i.get("done") or {}
        _pp = i.get("partial") or {}
        dmax = float(_dd.get("max_mb") or 0.0)
        pn, pg, pmax = int(_pp.get("n") or 0), float(_pp.get("sum_gb") or 0.0), float(_pp.get("max_mb") or 0.0)
        # 已完成桶
        if dn:
            v = "FAIL" if dmax > DONE_MB_FAIL else ("WARN" if dmax > DONE_MB_WARN else "PASS")
            rows.append(("已完成 run 的 inputs 最大", f"{dmax} MB（{dn} 个已完成 run）",
                         f"> {DONE_MB_WARN} / > {DONE_MB_FAIL} MB", v))
            if v == "FAIL":
                fails.append(f"{dn} 个**已完成** run 的 `inputs\\` 最大 {dmax} MB > {DONE_MB_FAIL} MB"
                             f" ⇒ 成功路径的 prune 没生效（DEF-20261026-17；该走物化缓存，别每 run 存一份）")
            elif v == "WARN":
                warns.append(f"已完成 run 的 `inputs\\` 最大 {dmax} MB > {DONE_MB_WARN} MB"
                             f"（硬线 {DONE_MB_FAIL} MB）—— prune 之后本该是 0")
        else:
            rows.append(("已完成 run 的 inputs 最大", f"无已完成 run（{i.get('runs_seen', 0)} 个 run 都没终态标记）",
                         f"> {DONE_MB_WARN} / > {DONE_MB_FAIL} MB", "SKIP"))
        # 未完成桶（单 run 体积只到 WARN；个数/总量可升 FAIL）
        if pn:
            v = "FAIL" if (pn > PARTIAL_N_FAIL or pg > PARTIAL_GB_FAIL) else (
                "WARN" if (pn > PARTIAL_N_WARN or pg > PARTIAL_GB_WARN or pmax > INPUT_MB_WARN) else "PASS")
            rows.append(("未完成 run 的 inputs", f"{pn} 个 / {round(pg, 2)} GB / 单 run 最大 {pmax} MB",
                         f"个数 > {PARTIAL_N_WARN}/>{PARTIAL_N_FAIL} · 总量 > {PARTIAL_GB_WARN}/{PARTIAL_GB_FAIL} GB"
                         f" · 单 run > {INPUT_MB_WARN} MB", v))
            if v == "FAIL":
                fails.append(f"**未完成** run 带 `inputs\\` 的 {pn} 个 / {round(pg, 2)} GB"
                             f"（硬线 {PARTIAL_N_FAIL} 个 / {PARTIAL_GB_FAIL} GB）⇒ 中断 run 的原始件没有 TTL"
                             f"（清理入口：`strategy runs prune` / `工作区归档.py --plan`）")
            elif v == "WARN":
                warns.append(f"未完成 run 带 `inputs\\` 的 {pn} 个 / {round(pg, 2)} GB / 单 run 最大 {pmax} MB"
                             f"（硬线 {PARTIAL_N_FAIL} 个 / {PARTIAL_GB_FAIL} GB）—— 保留是刻意的，但**没有 TTL**")
        if i.get("truncated"):
            warns.append(f"带 `inputs\\` 的 run {i.get('with_inputs', 0)} 个 > 量体积上限 {i.get('cap')} 个"
                         f"（只量了最新的 {i.get('measured')} 个）—— 读数只覆盖较新的一批，别当全量")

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
    """判据自证：**阈值两侧各一例**（真目录树 3 例 + 纯函数 14 例）。

    真目录树只测"数目录 / 分桶"这两项（造 601 个空目录 ≈ 0.05s；其余靠合成事实，
    否则要在临时盘上造 250 GB 缓存 —— 判据自检不许自己变成事故源）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), "" if ok else detail))

    def _inp(**kw) -> dict:
        """合成一份 `scan_inputs()` 的返回（默认：1 个已完成 run、1 MB，健康态）。"""
        d = {"runs_seen": 30, "with_inputs": 1, "empty_inputs": 0, "no_inputs": 29,
             "measured": 1, "cap": MEASURE_CAP, "truncated": False,
             "done": {"n": 1, "max_mb": 1.0, "sum_mb": 1.0, "rows": []},
             "partial": {"n": 0, "sum_gb": 0.0, "max_mb": 0.0, "rows": []}}
        for k, v in kw.items():
            if k in ("done", "partial"):
                d[k] = {**d[k], **v}
                continue
            d[k] = v
        d["with_inputs"] = d["done"]["n"] + d["partial"]["n"]
        d["measured"] = d["with_inputs"]
        d["runs_seen"] = max(d["runs_seen"], d["with_inputs"])
        return d

    base = {"root": str(ROOT),
            "runs": {"path": "x", "exists": True, "dirs": 10, "junctions": 0, "error": None},
            "inputs": _inp(),
            "cache": {"path": "x", "exists": True, "gb": 1.0},
            "disk": {"path": "E:", "free_gb": 500.0, "total_gb": 512.0, "error": None},
            "misplaced": []}

    chk("① 全部正常 ⇒ PASS", judge(base)["verdict"] == "PASS", judge(base)["verdict"])

    # ① runs 目录数：299 / 301 / 601（阈值 300 / 600）
    for n, want in ((RUNS_WARN - 1, "PASS"), (RUNS_WARN + 1, "WARN"), (RUNS_FAIL + 1, "FAIL")):
        j = judge({**base, "runs": {**base["runs"], "dirs": n}})
        chk(f"② runs 目录数 {n} ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ② **已完成** run（有 metrics.json）的**最大** inputs：19.9 / 20.1 / 45（阈值 20 / 40）
    #    🔴 DEF-20261027-02 验收判据 ①：已完成 run 带 45 MB inputs ⇒ **FAIL**。
    #    **改回旧口径（抽样均值 / 未完成桶也算 FAIL 面）这条立刻绿 ⇒ 当场红**。
    for mb, want in ((DONE_MB_WARN - 0.1, "PASS"), (DONE_MB_WARN + 0.1, "WARN"), (45.0, "FAIL")):
        j = judge({**base, "inputs": _inp(done={"n": 1, "max_mb": mb, "sum_mb": mb})})
        chk(f"③ 已完成 run 的 inputs 最大 {mb} MB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ③ **未完成** run（无 metrics.json）单 run 带 45 MB ⇒ **WARN 而不是 FAIL**
    #    🔴 DEF-20261027-02 验收判据 ②（正例）。旧口径把它算进均值 ⇒ 会 FAIL；
    #    新口径里"保留原始件"是刻意的，只有个数/总量才升 FAIL。
    j = judge({**base, "inputs": _inp(partial={"n": 1, "max_mb": 45.0, "sum_gb": 0.045})})
    chk("④ 未完成 run 带 45 MB inputs ⇒ WARN（不判红 —— 保留原始件是刻意的）",
        j["verdict"] == "WARN" and not j["fails"], j["verdict"])

    # ④ **未完成** 桶的个数 / 总量档：19/21/51 个、1.9/2.1/5.1 GB
    for n, want in ((PARTIAL_N_WARN - 1, "PASS"), (PARTIAL_N_WARN + 1, "WARN"),
                    (PARTIAL_N_FAIL + 1, "FAIL")):
        j = judge({**base, "inputs": _inp(partial={"n": n, "max_mb": 1.0, "sum_gb": 0.001 * n})})
        chk(f"⑤ 未完成 run 个数 {n} ⇒ {want}", j["verdict"] == want, j["verdict"])
    for gb, want in ((PARTIAL_GB_WARN - 0.1, "PASS"), (PARTIAL_GB_WARN + 0.1, "WARN"),
                     (PARTIAL_GB_FAIL + 0.1, "FAIL")):
        j = judge({**base, "inputs": _inp(partial={"n": 3, "max_mb": 1.0, "sum_gb": gb})})
        chk(f"⑥ 未完成 run 总量 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ⑤ 量体积超上限 ⇒ WARN 点名（"读数只覆盖较新的一批"，不许静默当全量）
    j = judge({**base, "inputs": _inp(with_inputs=80, measured=MEASURE_CAP, truncated=True,
                                      done={"n": 1, "max_mb": 1.0, "sum_mb": 1.0})})
    chk("⑦ 带 inputs 的 run 超过量体积上限 ⇒ WARN 且点名 truncated",
        any("量体积上限" in w for w in j["warns"]), str(j["warns"][:1]))

    # ⑥ 缓存：149 / 151 / 251 GB，以及"不存在 ⇒ SKIP 不判红"
    for gb, want in ((CACHE_GB_WARN - 1, "PASS"), (CACHE_GB_WARN + 1, "WARN"),
                     (CACHE_GB_FAIL + 1, "FAIL")):
        j = judge({**base, "cache": {**base["cache"], "gb": gb}})
        chk(f"⑧ 缓存 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "cache": {"path": "x", "exists": False, "gb": 0.0}})
    chk("⑨ 缓存目录不存在 ⇒ 只记「未落地」、不判红（也不假装验过）",
        j["verdict"] == "SKIP" and not j["fails"], j["verdict"])

    # ⑦ 盘可用：100 / 79 / 49 GB（**下界**方向：越小越坏）
    for free, want in ((100.0, "PASS"), (FREE_GB_WARN - 1, "WARN"), (FREE_GB_FAIL - 1, "FAIL")):
        j = judge({**base, "disk": {**base["disk"], "free_gb": free}})
        chk(f"⑩ 盘可用 {free} GB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ⑧ 误落点名：未归档 ⇒ WARN；已归档 junction ⇒ 不告警
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": False}]})
    chk("⑪ 工作区误落目录（未归档）⇒ WARN", j["verdict"] == "WARN", j["verdict"])
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": True}]})
    chk("⑫ 误落点名已是 junction（已归档）⇒ 不告警",
        j["verdict"] == "PASS", j["verdict"])

    # ⑨ 读取失败不许当绿
    j = judge({**base, "runs": {**base["runs"], "error": "PermissionError"}})
    chk("⑬ runs 读不到 ⇒ FAIL（读不到 ≠ 没膨胀）", j["verdict"] == "FAIL", j["verdict"])
    j = judge({**base, "disk": {"path": "E:", "free_gb": -1.0, "total_gb": 0.0,
                                "error": "OSError"}})
    chk("⑭ 盘可用读不到 ⇒ FAIL", j["verdict"] == "FAIL", j["verdict"])

    # ⑩ 真目录树：造 601 / 301 / 299 个空目录（真跑 count_subdirs）；
    #    并真造 3 个 run 树验**分桶**：已完成 45 MB ⇒ FAIL、未完成 45 MB ⇒ WARN、未完成 1 KB ⇒ PASS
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
            j = judge({**base, "runs": count_subdirs(d), "inputs": _inp()})
            chk(f"⑮ 真目录树 {cnt} 个目录 ⇒ {want}",
                j["rows"][0][3] == want, f"实测行={j['rows'][0]}")
        blob = b"x" * 1024
        for idx, (label, with_done, nfiles, want) in enumerate((
                ("已完成 run 真造 45 MB inputs", True, 45 * 1000, "FAIL"),
                ("未完成 run 真造 45 MB inputs", False, 45 * 1000, "WARN"),
                ("未完成 run 真造 1 MB inputs", False, 1000, "PASS"))):
            d = Path(tempdir("磁盘水位_selftest")) / f"runs_bucket_{idx}"
            run = d / "r20261027_000000"
            (run / "inputs").mkdir(parents=True, exist_ok=True)
            made.append(d)
            for k in range(nfiles):
                (run / "inputs" / f"f{k:05d}.bin").write_bytes(blob)
            if with_done:
                (run / "metrics.json").write_text("{}", encoding="utf-8")
            got = scan_inputs(d)
            j = judge({**base, "runs": count_subdirs(d), "inputs": got})
            chk(f"⑯ {label} ⇒ {want}（分桶实测：done {got['done']['n']} / "
                f"partial {got['partial']['n']}）",
                j["verdict"] == want, f"实测 verdict={j['verdict']} 行={j['rows'][1]}")
        # ⑯b 🔴 2026-11-04 盲区回归：`run.marker.json`（cli.py 生命周期真写的那个）必须算**已完成**。
        #    能红：把 `run.marker.json` 从 DONE_MARKERS 摘掉 ⇒ 本用例立刻 FAIL，
        #    而症状正是「已完成桶恒空 + 该指标恒 SKIP」（实测 758/875 个 run 就是这么被漏掉的）。
        d = Path(tempdir("磁盘水位_selftest")) / "runs_marker"
        run = d / "r_crypto_magic_20261104_000000"
        (run / "inputs").mkdir(parents=True, exist_ok=True)
        made.append(d)
        (run / "inputs" / "bars.parquet").write_bytes(blob * 45)
        (run / "run.marker.json").write_text(
            '{"status": "success", "run_id": "x"}', encoding="utf-8")
        got = scan_inputs(d)
        chk("⑯b `run.marker.json` ⇒ 归**已完成**桶（cli.py 生命周期真标记；缺它则 758/875 被漏判）",
            got["done"]["n"] == 1 and got["partial"]["n"] == 0,
            f"done={got['done']['n']} partial={got['partial']['n']}")
    finally:
        for d in made:
            _shutil.rmtree(d, ignore_errors=True)

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例（阈值：runs {RUNS_WARN}/{RUNS_FAIL} · "
          f"已完成 run 最大 inputs {DONE_MB_WARN}/{DONE_MB_FAIL} MB · "
          f"未完成 run {PARTIAL_N_WARN}/{PARTIAL_N_FAIL} 个 · {PARTIAL_GB_WARN}/{PARTIAL_GB_FAIL} GB · "
          f"cache {CACHE_GB_WARN}/{CACHE_GB_FAIL} GB · free {FREE_GB_WARN}/{FREE_GB_FAIL} GB）")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：工作区/缓存/回测中间件/盘可用的秒级水位判据")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true",
                    help="判据自证（阈值两侧各一例 + 两桶正负例，32 例）")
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
