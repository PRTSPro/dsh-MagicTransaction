#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""内存守卫 —— 全系统顶层约束：**任何操作不得让系统内存占用超过 85%**（老板 2026-10-14 定）。

为什么有这条（事故背景）：
  2026-10-14 深度审查期间，一个审查代理起了**无界的递归全树扫描**（`Get-ChildItem -Recurse` +
  逐文件 `Get-Content -Raw` + 正则），作为后台作业跑了 40 分钟才被它自己 kill；
  同时段还有 2~3 个同类后台作业在跑 ⇒ 系统内存被撑爆。
  ⚠️ 关键教训：**PowerShell 的 `Get-ChildItem | Where-Object { Get-Content -Raw ... }` 是"把每个文件
  读成字符串再逐个正则"的写法，内存与文件总量成正比**；而它**看起来只是"查一下"**，不像重活。

用法（三处入口，都用同一个判据）：
  %PY% scripts\v2\内存守卫.py --check            # 人读；超限 rc=1
  %PY% scripts\v2\内存守卫.py --check --json     # envelope schema=1（给编排器/门禁调用）
  %PY% scripts\v2\内存守卫.py --require 10       # 额外要求"至少还能腾出 10 GB"，不够即 rc=1
  %PY% scripts\v2\内存守卫.py --wait 300         # 最多等 300 秒，等内存降回阈值内（给长任务用）
  %PY% scripts\v2\内存守卫.py --static           # **静态体检**（不看当前占用，只看代码写法）
退出码：0 在阈值内 / 1 超限或余量不足 / 2 bad_args。

### `--static`（2026-11-11 新增 · DEF-20261110-69 / DEF-20261111-01）

运行期守门管不了"脚本自己把 `memory_limit` 写到 20GB"这种**写法**问题（本机 31.4GB，
红线 85% ⇒ 一个 20GB 的连接配 1 个 10GB 的连接就已经越线）。静态体检扫 `scripts/` + `apps/`
的 `.py`，判三条：

| 编号 | 判据 | 缺省严重度 |
|:--|:--|:--|
| **H12** | `memory_limit` 字面量 > `--max-gb`（缺省 4.0）且未登记理由 | **FAIL**（rc=1） |
| **H13** | `read_parquet(...)` 附近没有任何 `WHERE`（无界读） | WARN（`--strict-reads` ⇒ FAIL） |
| **H79** | 文件用了 `memory_limit` 却没有 `temp_directory`（不溢写 ⇒ 顶到上限就 OOM） | WARN（只报） |

* **登记机制不是放宽判据**：>`--max-gb` 的站点必须能说出"为什么必须这么大"，写进
  `OVERSIZE_REGISTRY`（文件 + 字面量 → 理由）；登记项仍会**逐条打印**，且在 `--json` 里单列
  `oversize_registered`，不会消失。登记之外的任何一处 >4GB 都直接 rc=1。
* **H13 为什么缺省只报**：全仓 `SELECT COUNT(*) FROM read_parquet(...)` 这种"读全表只取一行"
  是**合法**写法（DuckDB 只扫 zonemap/元数据，不落内存），把它判红会让判据永远红 ⇒ 要么被无视、
  要么被加白名单绕过。所以缺省只统计，`--strict-reads` 时才当硬判据（夹具/新代码评审用）。
  反面：真正危险的是「无谓词 + 全列 + 再做 CAST/窗口」，这在 H12/H79 侧拦（内存上限+溢写）。


⚠️ 边界：这是**事前守门**，不是内核级限制 —— 它拦不住"已经开跑的进程突然暴涨"。
   真正的兜底是"事前用守卫 + 不写无界扫描 + 长任务盯内存"三条一起（见 AGENTS.md 硬约束 9）。
"""
from __future__ import annotations

import argparse
import ast
import ctypes
import json
import os
import re
import sys
import time
from pathlib import Path

def _emit(command: str, ok: bool, extra: "dict | None" = None) -> None:
    r"""本模块的 JSON envelope 输出（**只此一份**，供 3 个报告函数共用）。

    为什么不 import `_cli.emit_envelope`（2026-11-13，REQ-20261113-10）：
    门禁「共享层边界」把 `内存守卫` 的允许依赖集定为 `[]`（它是别人的共享底座，
    `_cli`/`_common` 都可能反过来用它）⇒ `内存守卫 → _cli` 会被判「共享层越界」。
    而门禁「跨域写登记」D3（私有副本棘轮）对本文件的基线就是 **1 份** ⇒
    正解 = 把原先散在 3 处的 envelope 字面量**合并成这一个辅助**（份数 3→1、不增边）。
    格式与 `_cli.emit_envelope` 冻结形态一致（`schema/ok/command` + `extra` 原样并入）。
    """
    doc = {"schema": 1, "ok": bool(ok), "command": command}
    if extra:
        doc.update(extra)
    print(json.dumps(doc, ensure_ascii=False))


def _repo_root() -> Path:
    """仓根：`ADATA_ROOT` 优先（与 `路径.py` 同变量），否则本文件上两级（= 仓根）。

    🔴 不许写死 `E:\\A-data`：worktree（`.agents\\worktrees\\<名>\\`）与容器（`/opt/adata`）
    下都会扫错树 —— 静态体检扫错树等于没扫。
    """
    env = os.environ.get("ADATA_ROOT", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


ROOT = _repo_root()
LIMIT_PCT = 85.0          # 老板 2026-10-14 定的红线

# ── 静态体检（2026-11-11 · DEF-20261110-69 / DEF-20261111-01）──────────────────
MAX_GB_DEFAULT = 4.0      # 新脚本一律 4GB 级起步（AGENTS.md 硬约束 8）
# 登记在案的「必须 >4GB」站点：`(仓内相对路径, 字面量)` → 理由。
# 🔴 **这不是判据豁免**：登记项照样逐条打印、单列 `oversize_registered`；
#    没登记的任何一处 >4GB 都判红。摘除条目请连带把脚本降回 4GB 并跑通。
# ⚠️ 键里的字面量要**拆成两段拼**（如 `"memory_limit=" + "10GB"`）：本文件自己的源码就在
#    扫描范围内，写成一整串会让判据扫到自己、自红一次（2026-11-11 实测：5 处里 2 处是它自己）。
# 📌 现为空：原本两条登记（`质检/性能验收.py` 10GB、`落地/派生频率落地.py` 10GB）在
#    2026-11-11 全部**实测后降回 4GB**（性能验收全流程峰值 2.647GB；派生频率落地写路径
#    3 月窗口峰值 1.299GB、10GB 档同为 1.300GB），理由不成立 ⇒ 条目摘除，判据口径不变。
OVERSIZE_REGISTRY: dict[tuple[str, str], str] = {
    # 2026-11-12（门禁 [2] 数据层质检 T1~T10 稳定红）：T6 指标库是全量扫描档，
    # `_common.duck()` 默认 4GB ⇒ `OutOfMemoryException`（两次复跑同报）；实测 6GB ⇒
    # PASS 32.9s、峰值 WorkingSet **4,535MB**（探针 `_probe_t6_6gb.py`）⇒ 4GB 档确实不够。
    # 只给这一个站点 6GB，不把公共连接工厂整体调回 6GB。
    ("scripts/v2/质检/t6_指标库.py", "memory_limit=" + "6GB"):
        "全量扫描档（各频率存在性/记账对账/滞后 + day_adj 全表窗口）：4GB OOM，实测 6GB 峰值 4,535MB",
}
SKIP_DIRS = {"__pycache__", ".git", "target", "node_modules", "fixtures", ".venv", ".mypy_cache"}
# H79 的**跨文件**补充信息（不改判据口径，只把"事实"标出来）：这些文件自己没写 temp_directory，
# 但连的是**公共连接工厂**（temp 由被调方设置）⇒ 静态看同文件必然看不见。
# 判据照旧按「同文件字面量」数（不缩窄、不加豁免），只在读数里区分两类。
FACTORY_HINTS = ("from _common import duck", "from _common import duck,", "_common.duck(",
                 "lake_ro_open(", "duck_rw(", "lakedb_open(")
_SIZE_RE = re.compile(
    r"memory_limit\s*[=:]\s*['\"]?\s*([0-9]+(?:\.[0-9]+)?)\s*(TB|GB|MB|KB|T|G|M|K)?",
    re.I,
)


def _to_gb(num: float, unit: str | None) -> float:
    u = (unit or "GB").upper()
    if u in ("TB", "T"):
        return num * 1024.0
    if u in ("GB", "G"):
        return num
    if u in ("MB", "M"):
        return num / 1024.0
    return num / 1024.0 / 1024.0


def _iter_py(root: Path):
    for d in ("scripts", "apps"):
        base = root / d
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
                continue
            yield p


def _docstring_lines(text: str) -> set[int]:
    """模块/类/函数 docstring 占用的行号（1-based）。

    2026-11-11 实测的必要性：不排除时**判据会扫到自己的说明文字** —— `内存守卫.py` 的模块
    docstring 里写着 `SELECT COUNT(*) FROM read_parquet(...)` 被 H13 记成"无界读"，
    `路径.py` 的 docstring 里也有一行示例 ⇒ 自指误报，读数不可信。
    ⚠️ **只跳 docstring**，普通字符串照旧扫（`SET memory_limit='4GB'` 正是要抓的站点）。
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    out: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None) or []
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            out.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return out


def static_scan(root: Path, max_gb: float = MAX_GB_DEFAULT) -> dict:
    """扫 `scripts/` + `apps/` 的 `.py`：H12 超限档 / H13 无界读 / H79 缺溢写目录。

    纯静态、不连库、不读事实层（毫秒级；可在门禁里跑）。
    """
    oversize: list[dict] = []
    registered: list[dict] = []
    unbounded: list[dict] = []
    no_tempdir: list[str] = []
    n_files = 0
    for p in _iter_py(root):
        n_files += 1
        rel = p.relative_to(root).as_posix()
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        low = text.lower()
        has_tempdir = "temp_directory" in low
        has_limit = "memory_limit" in low
        if has_limit and not has_tempdir:
            via = any(h in text for h in FACTORY_HINTS)
            no_tempdir.append({"file": rel, "via_factory": via})
        lines = text.splitlines()
        doc = _docstring_lines(text)
        for i, line in enumerate(lines):
            if (i + 1) in doc:
                continue  # docstring 里的说明/示例不算站点（见 _docstring_lines）
            s = line.strip()
            if s.startswith("#"):
                continue  # 注释里的示例不算
            for m in _SIZE_RE.finditer(line):
                gb = _to_gb(float(m.group(1)), m.group(2))
                if gb <= max_gb:
                    continue
                lit = f"memory_limit={m.group(1)}{m.group(2) or 'GB'}"
                row = {"file": rel, "line": i + 1, "literal": lit,
                       "gb": round(gb, 2), "text": s[:120]}
                key = (rel, lit)
                if key in OVERSIZE_REGISTRY:
                    row["why"] = OVERSIZE_REGISTRY[key]
                    registered.append(row)
                else:
                    oversize.append(row)
            if "read_parquet(" in line:
                window = " ".join(lines[i:i + 8]).lower()
                if "where" not in window:
                    unbounded.append({"file": rel, "line": i + 1, "text": s[:120]})
    return {"root": str(root), "n_files": n_files, "max_gb": max_gb,
            "oversize": oversize, "oversize_registered": registered,
            "unbounded_reads": unbounded, "no_tempdir": no_tempdir}


def static_verdict(r: dict, strict_reads: bool) -> tuple[bool, bool, bool]:
    """静态结论三件套 `(ok, h12_bad, h13_bad)`（判定正本；`static_report` 与组合模式共用）。"""
    h12_bad = bool(r["oversize"])
    h13_bad = strict_reads and bool(r["unbounded_reads"])
    return (not h12_bad and not h13_bad), h12_bad, h13_bad


def print_static(r: dict, strict_reads: bool) -> None:
    """静态体检的人读视图（只打印，不判定）。"""
    ok, h12_bad, _ = static_verdict(r, strict_reads)
    print(f"— 静态体检（memory_limit / 溢写 / 无界读）—  扫描 {r['n_files']} 个 .py"
          f"（{r['root']}），H12 上限 {r['max_gb']:.1f} GB")
    print(f"  H12 超限档：{len(r['oversize'])} 处未登记 / {len(r['oversize_registered'])} 处已登记")
    for x in r["oversize"]:
        print(f"    ✗ {x['file']}:{x['line']}  {x['literal']}（{x['gb']:.1f} GB > {r['max_gb']:.1f}）")
    for x in r["oversize_registered"]:
        print(f"    ○ {x['file']}:{x['line']}  {x['literal']}（{x['gb']:.1f} GB）"
              f" 登记理由：{x['why']}")
    print(f"  H79 用 limit 却没 temp_directory：{len(r['no_tempdir'])} 个文件"
          f"{'（只报）' if r['no_tempdir'] else ''}")
    _via = [x["file"] for x in r["no_tempdir"] if x["via_factory"]]
    if _via:
        print(f"    其中 {len(_via)} 个走公共连接工厂（temp 由被调方设置，静态同文件看不见）："
              + "、".join(_via[:3]) + ("…" if len(_via) > 3 else ""))
    for x in r["no_tempdir"][:8]:
        print(f"    · {x['file']}" + ("  [工厂]" if x["via_factory"] else ""))
    if len(r["no_tempdir"]) > 8:
        print(f"    … 其余 {len(r['no_tempdir']) - 8} 个见 --json")
    print(f"  H13 read_parquet 附近无 WHERE：{len(r['unbounded_reads'])} 处"
          f"（{'判红（--strict-reads）' if strict_reads else '只报，--strict-reads 才判红'}）")
    if not ok:
        print("  判定：✗ " + ("H12 有未登记的超限档位" if h12_bad else "H13 无界读（strict）"))
        print("  处置：① 降到 4GB 级（`SET memory_limit='4GB'`）② 同时配 `temp_directory` 溢写"
              "③ 确需 >4GB 的写进 `OVERSIZE_REGISTRY` 并注明实测依据")
    else:
        print("  判定：✓ H12 全绿" + ("／H13 全绿" if strict_reads else "（H13 只报）"))


def static_report(r: dict, as_json: bool, strict_reads: bool) -> int:
    ok, h12_bad, h13_bad = static_verdict(r, strict_reads)
    if as_json:
        _emit("内存守卫.static", ok, {
            "root": r["root"], "n_files": r["n_files"], "max_gb": r["max_gb"],
            "h12_oversize": r["oversize"],
            "h12_registered": r["oversize_registered"],
            "h13_unbounded_reads": r["unbounded_reads"],
            "h79_no_tempdir": r["no_tempdir"],
            "strict_reads": strict_reads})
        return 0 if ok else 1
    print_static(r, strict_reads)
    return 0 if ok else 1


def combined_report(m: dict, run_ok: bool, why: list[str], r: dict, as_json: bool,
                    limit: float, strict_reads: bool) -> int:
    """门禁「内存红线」域的**一次调用两条结论**：运行期占用（--check）+ 写法静态（--static）。

    同一个域、同一条命令 ⇒ 门禁域数不变、`--only 内存红线` 一次跑两条。
    rc = 两者较差（占用超线 或 H12 未登记 任一红即 rc=1）。
    """
    s_ok, h12_bad, h13_bad = static_verdict(r, strict_reads)
    ok = run_ok and s_ok
    if as_json:
        _emit("内存守卫.check+static", ok, {
            "limit_pct": limit,
            "check": {"ok": run_ok, "used_pct": round(m["used_pct"], 2),
                      "avail_gb": round(m["avail_gb"], 2),
                      "total_gb": round(m["total_gb"], 2), "why": why},
            "static": {"ok": s_ok, "root": r["root"], "n_files": r["n_files"],
                       "max_gb": r["max_gb"],
                       "h12_oversize": r["oversize"],
                       "h12_registered": r["oversize_registered"],
                       "h13_unbounded_reads": r["unbounded_reads"],
                       "h79_no_tempdir": r["no_tempdir"],
                       "strict_reads": strict_reads}})
        return 0 if ok else 1
    report_head(m, run_ok, why, limit)
    print()
    print_static(r, strict_reads)
    return 0 if ok else 1


# stdout/stderr 强制 UTF-8（全仓质检脚本同款；Windows 管道下默认 cp936 会崩在 ✓/✗）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def mem() -> dict:
    """物理内存快照。用 Win32 GlobalMemoryStatusEx（不用 wmic/PS，避免再起进程吃内存）。"""
    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        raise OSError("GlobalMemoryStatusEx 调用失败")
    total = st.ullTotalPhys
    avail = st.ullAvailPhys
    used = total - avail
    return {"total_gb": total / 2**30, "avail_gb": avail / 2**30, "used_gb": used / 2**30,
            "used_pct": 100.0 * used / total, "load_pct": float(st.dwMemoryLoad)}


def judge(m: dict, limit: float, require_gb: float) -> tuple[bool, list[str]]:
    why = []
    if m["used_pct"] > limit:
        why.append(f"内存占用 {m['used_pct']:.1f}% > 红线 {limit:.0f}%（可用仅 {m['avail_gb']:.1f} GB）")
    if require_gb and m["avail_gb"] < require_gb:
        why.append(f"可用 {m['avail_gb']:.1f} GB < 本次要求 {require_gb:.1f} GB")
    return (not why), why


def check_or_die(limit: float = LIMIT_PCT, require_gb: float = 0.0, quiet: bool = False) -> tuple[bool, str]:
    """给**编排器/长任务**用的一行式前置自检（单一正本：红线只在本文件定义一次）。

    返回 `(ok, 一行摘要)`。调用方决定"超限了要不要中止"（编排器中止并 rc=1；只读动作可只告警）。
    2026-10-14：`日更机械.py` 与 `门禁.py` 第 37 域都走这里，避免 85% 这个数在多处各写一份。
    """
    m = mem()
    ok, why = judge(m, limit, require_gb)
    msg = (f"内存自检：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
           f"（可用 {m['avail_gb']:.1f} GB）{' ✓' if ok else ' ✗'}")
    if not quiet:
        print(msg)
        for w in why:
            print("     -", w)
    return ok, msg


def report_head(m: dict, ok: bool, why: list[str], limit: float) -> None:
    """占用的人读视图（只打印，不判定）—— 组合模式复用同一份措辞。"""
    mark = "✓" if ok else "✗"
    print(f"{mark} 内存守卫：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
          f"（用 {m['used_gb']:.1f} GB / 共 {m['total_gb']:.1f} GB，可用 {m['avail_gb']:.1f} GB）")
    for w in why:
        print("   -", w)
    if not ok:
        print("   处置：① 等占用降下来（`--wait N`）② 减少并发（别同时开多个重任务/子代理）"
              "③ 把无界扫描改成有界（分页/`Select-Object -First N`/先按目录缩范围）")


def report(m: dict, ok: bool, why: list[str], as_json: bool, limit: float) -> int:
    if as_json:
        _emit("内存守卫.check", ok, {
            "limit_pct": limit, "used_pct": round(m["used_pct"], 2),
            "avail_gb": round(m["avail_gb"], 2), "total_gb": round(m["total_gb"], 2),
            "why": why})
    else:
        report_head(m, ok, why, limit)
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="内存守卫（顶层约束：任何操作不得让内存超过 85%）")
    ap.add_argument("--check", action="store_true", help="检查当前占用（超限 rc=1）")
    ap.add_argument("--static", action="store_true",
                    help="静态体检：memory_limit 上限 / 溢写目录 / 无界读（DEF-20261110-69、-01）")
    ap.add_argument("--root", default=None,
                    help="静态体检扫描根（缺省 = 仓根；沙箱/夹具用）")
    ap.add_argument("--max-gb", type=float, default=MAX_GB_DEFAULT,
                    help=f"H12 上限 GB（缺省 {MAX_GB_DEFAULT:.1f}）")
    ap.add_argument("--strict-reads", action="store_true",
                    help="H13 无界读也判红（缺省只报）")
    ap.add_argument("--limit", type=float, default=LIMIT_PCT, help=f"占用红线百分比（缺省 {LIMIT_PCT:.0f}）")
    ap.add_argument("--require", type=float, default=0.0, metavar="GB", help="额外要求的最小可用内存")
    ap.add_argument("--wait", type=int, default=0, metavar="SEC", help="最多等 N 秒，等降到阈值内")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    want_static = bool(a.static)
    want_run = bool(a.check or a.wait)
    if not want_static and not want_run:
        ap.error("至少给一个动作：--check / --static / --wait")
    root = None
    if want_static:
        root = Path(a.root) if a.root else ROOT
        if not root.is_dir():
            ap.error(f"--root 不是目录：{root}")
    if want_static and not want_run:
        return static_report(static_scan(root, a.max_gb), a.json, a.strict_reads)

    # 运行期占用（--wait 时等它降回阈值内）
    deadline = time.time() + max(0, a.wait)
    while True:
        m = mem()
        ok, why = judge(m, a.limit, a.require)
        if ok or time.time() >= deadline:
            break
        time.sleep(5)
    if not want_static:
        return report(m, ok, why, a.json, a.limit)
    # 组合模式（门禁「内存红线」域用）：一次调用同时给占用与写法两条结论，rc 取较差
    return combined_report(m, ok, why, static_scan(root, a.max_gb), a.json, a.limit, a.strict_reads)


if __name__ == "__main__":
    sys.exit(main())
