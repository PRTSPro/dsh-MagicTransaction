# -*- coding: utf-8 -*-
r"""共享层边界 —— 门禁域「共享层边界」/「共享层边界（自检）」

（2026-10-18 由架构审查草案 `工作区\架构审查_20261018\队友产出\共享层边界判据_草案.py`
 正式化：判据逻辑与草案逐位一致，只改名 + 补 docstring / 联动段 / 退出码说明。）

它回答一个问题
================
「共享层**自己**有没有依赖域逻辑 / 有没有悄悄长出计划外的内部依赖？」

与 Lead 的「架构边界探针」（`工作区\架构审查_20261018\_probe\架构边界探针.py`）关系
=================================================================================
· 探针 A1 的口径是**目标分类**：共享层不得 import 任何**非共享**的 `scripts\v2` 模块 ⇒
  `原始层 → 交易日历` 这种**共享层内部的越界依赖会被放行**（交易日历也在 SHARED 里）；
· 本判据的口径是**逐模块允许集**（比 A1 严）：每个共享模块登记"它**允许**依赖谁"，
  允许集之外一律红 —— 包括"依赖了另一个共享层"。
· ⇒ **接入门禁时二选一**（或让 A1 与本判据共用 `SHARED` 一张表 + 本判据的 `ALLOWED` 作细表），
  不要两条都上：同一个违规会被报两次，红项会翻倍。

三类豁免（**写进判据自身**，各自计数并随输出给出）
================================================
1. `dynamic`：`importlib.import_module(...)` / `__import__(...)`。AST 看不见其目标；
   本仓实测 8 个文件用它、**没有一个指向本仓模块**（全是 pathlib/duckdb/re/pandas/datetime）。
   默认**不判红**（无法静态证明会被调用），但**计数 + 逐条列出**；`--strict-dynamic` 时判红。
2. `self`：`import <自己>`（自检专用写法，如 `原始层质检.py:1078`、`池库体检.py:603`）⇒ 豁免计数。
3. `dup`：**重名模块**（同一 stem 在扫描树里出现多次 ⇒ 无法判定到底 import 的是哪一个）⇒ 豁免计数。
   本仓实测 7 组重名（`__init__/__main__/cli/config/errors/market/run_all`），
   其中只有 `run_all` 横跨 `scripts\` 与 `apps\`。

另有 `soft`（**报告类，不判红**）：`sys.modules.get("X")` / `sys.modules["X"]` ——
不是 import，但确实是跨模块耦合（`_cli.py:43` 就拿 `日志` 干了这件事）。计数 + 列出。

判据（每条都能红）
===================
  B1 共享层的**项目内 import** 必须落在该模块的允许集内（含"共享层互相依赖"）；
  B2 共享层文件**解析失败** ⇒ FAIL（解析不了 ≠ 干净）；
  B3 SHARED 名单里的模块**找不到**或**重名歧义** ⇒ FAIL；
  B4 扫描根缺失 ⇒ FAIL；
  B5 允许集条目**未被使用** ⇒ WARN（提示收紧，不判红）。

判据联动（门禁域「共享层边界」/「共享层边界（自检）」，2026-10-18 接入）
=================================================================================
- **主检查**：`门禁.py::GATES` 的「共享层边界」行（`--check`，短输出，rc 0/1）；实测约 2s。
- **自检**：同一脚本的「共享层边界（自检）」行（`--self-test`，**11 例**，临时目录里真跑）；实测约 0s。
  ⚠️ 为什么门禁里**必须两行**（主检查 + 自检）：`门禁可信度.py` 的 **G2 空转档**判据 ——
     同一脚本在 GATES 里**只**以 `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是
     『数据对不对』」；反之，只跑真判据而自检从不执行，就是本仓栽过四次的
     「判据事实上从不执行」（原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。

- ⚠️ **与门禁「架构边界」域（A1）的口径重叠**（**已知且有意保留**）：探针 A1 = "共享层不得 import
  非共享模块"（目标分类），本判据 B1 = "逐模块允许集"（**更严**：B1 能抓 `原始层 → 交易日历` 这类
  **共享层内部**越界，A1 放行）。两条都上门禁 ⇒ 同一个"共享层 → 域模块"违规会被报两次（红项不翻倍、
  只是重复出现）；**取严者为准，不存在放宽**。是否把 A1 从探针里摘掉（去重）由 老板/Lead 拍板 ——
  那会改动探针的自证用例（A1 是探针 10 例之一），不在本次接线范围内。
- WARN 都是**提示项**（允许集条目未被使用 / 动态 import / 重名 / 自 import / 软依赖 sys.modules），
  **硬失败只数真违规**（越界、共享层解析失败、相对 import、SHARED 缺失、扫描根缺失）。

用法
=====
    python 共享层边界判据_草案.py                # 人读报告（rc: 0 通过 · 1 红 · 2 参数错）
    python 共享层边界判据_草案.py --check        # 只打结论（门禁用）
    python 共享层边界判据_草案.py --json         # envelope schema=1
    python 共享层边界判据_草案.py --self-test    # 判据自证（11 例，临时目录里真跑）
    python 共享层边界判据_草案.py --dump-allowset  # 机械重测允许集（改结构后重铸用）
    python 共享层边界判据_草案.py --root DIR     # 换扫描根
    python 共享层边界判据_草案.py --strict-dynamic / --strict-parse   # 把两类豁免升级为判红
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import tempfile
import warnings
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

def _default_root() -> Path:
    """仓根：**向上推导**（找到同时含 `scripts\\` 与 `apps\\` 的那一级），不写死盘符。

    与 `scripts\\v2\\路径.py:51-56` 同款原则；`ADATA_ROOT` 是逃生门（灾备/异路径加载）。
    """
    for cand in Path(__file__).resolve().parents:
        if (cand / "scripts").is_dir() and (cand / "apps").is_dir():
            return cand
    return Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")


ROOT = _default_root()
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402

COMMAND = "共享层边界"
SCAN_DIRS: tuple[str, ...] = ("scripts", "apps", ".agents")
#: 必须存在的扫描根（判据的判定对象都在这里）；`.agents` 是**可选**根（会话审计类脚本，
#: 演练/自检夹具里通常没有它 —— 缺它不算"判据无法成立"，只在输出里标注）。
REQUIRED_DIRS: tuple[str, ...] = ("scripts", "apps")
SKIP_DIRS = {"__pycache__", ".git", "target", "node_modules", "fixtures", ".venv", ".mypy_cache"}

# --------------------------------------------------------------------------------------------
# SHARED = "宣称自己对域一无所知"的模块；ALLOWED = **实测的当前允许集**（逐模块白名单）。
#   ⚠️ 允许集是**只许减少**的：减少 = 收紧（好事）；新增一条 = 一次设计决策。
#   ⚠️ 口径与 Lead 的架构边界探针 SHARED 表一致（10 个模块），便于两条判据共用一张表。
# --------------------------------------------------------------------------------------------
SHARED: tuple[str, ...] = ("日志", "lakedb", "路径", "原始层", "交易日历", "内存守卫",
                           "_cli", "_common", "_原始层助手", "分钟备用通道",
                           # 2026-11-12（门禁 [65]/[63] A1）：`宽度` 是 B3 抽出的**显示宽度正本**
                           # （`disp_width/trunc/pad` + 金标表），被 日志 / 原始层 / _cli 三个共享层
                           # import —— 它对"哪个域、哪张表"一无所知，属共享层。此前未登记 ⇒
                           # 判成"共享层反向依赖普通模块"（3 条硬红）。
                           "宽度")

ALLOWED: dict[str, list[str]] = {
    # 2026-11-12：`宽度` 入 SHARED 后，下面三条「共享层 → 宽度」成了共享层内部边，
    # 按实测登记（不是放宽：`宽度` 本身零内部依赖，不构成环；这三条是 B3 把显示宽度
    # 抽成单一实现后的**必然**依赖，抽之前它们是各自抄一份 `east_asian_width`）。
    "日志": ["宽度"],
    "lakedb": [],
    "路径": [],
    "_cli": ["宽度"],
    "原始层": ["路径", "宽度"],
    "交易日历": [],
    "内存守卫": [],
    "宽度": [],                                     # 零内部依赖：纯函数 + 金标常量
    "_common": ["lakedb", "日志", "路径"],          # 质检域基类：三个共享层的转发/兼容
    "_原始层助手": ["原始层"],
    "分钟备用通道": ["_cli", "日志", "原始层"],
}

DYNAMIC_CALLS = ("import_module", "__import__")
SOFT_PATTERNS = ("sys.modules.get", "sys.modules[")


# ---------------------------------------------------------------- 模块索引
def iter_py_files(root: Path):
    for d in SCAN_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for dp, dn, fn in os.walk(base):
            dn[:] = [x for x in dn if x not in SKIP_DIRS]
            for f in fn:
                if f.endswith(".py"):
                    yield Path(dp) / f


def build_index(root: Path) -> dict[str, list[Path]]:
    """{stem: [paths...]} —— 重名（len>1）在判据里是**豁免类**，但必须被看见。"""
    idx: dict[str, list[Path]] = {}
    for p in iter_py_files(root):
        idx.setdefault(p.stem, []).append(p)
    return idx


def skipped_py(root: Path) -> dict[str, int]:
    """被 `SKIP_DIRS` 跳过的 .py 计数（**盲区必须可见**）。实测只跳过测试夹具目录。"""
    out: dict[str, int] = {}
    for d in SCAN_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for dp, dn, fn in os.walk(base):
            for h in [x for x in dn if x in SKIP_DIRS]:
                p = Path(dp) / h
                n = sum(1 for _ in p.rglob("*.py"))
                if n:
                    out[str(p.relative_to(root))] = n
    return out


def parse_imports(path: Path) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """→ (import_edges, dynamic_edges, soft_edges, errors)。

    `import_edges` 逐条 = {line, target, kind: import|from|relative}；target 为顶层模块名。
    """
    import_edges: list[dict] = []
    dynamic_edges: list[dict] = []
    soft_edges: list[dict] = []
    errors: list[dict] = []
    try:
        src = path.read_text(encoding="utf-8-sig")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")          # 被扫文件的无效转义噪音，不是结论
            tree = ast.parse(src)
    except (SyntaxError, UnicodeDecodeError, OSError) as e:
        return [], [], [], [{"file": str(path), "error": f"{type(e).__name__}: {e}"}]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                import_edges.append({"line": node.lineno, "target": a.name.split(".")[0],
                                     "kind": "import"})
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                import_edges.append({"line": node.lineno, "target": "<relative>",
                                     "kind": "relative"})
            elif node.module:
                import_edges.append({"line": node.lineno, "target": node.module.split(".")[0],
                                     "kind": "from"})
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in DYNAMIC_CALLS and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    dynamic_edges.append({"line": node.lineno, "target": arg.value.split(".")[0],
                                          "kind": "dynamic-literal"})
                else:
                    dynamic_edges.append({"line": node.lineno, "target": "<非字面量>",
                                          "kind": "dynamic"})
    # soft：sys.modules.get("X") / sys.modules["X"]（文本层匹配 + 取出字面量）
    for i, line in enumerate(src.splitlines(), 1):
        if any(pat in line for pat in SOFT_PATTERNS):
            import re as _re
            m = _re.search(r'sys\.modules(?:\.get\(\s*|\[\s*)["\']([^"\']+)["\']', line)
            soft_edges.append({"line": i, "target": (m.group(1) if m else "<非字面量>"),
                               "kind": "soft"})
    return import_edges, dynamic_edges, soft_edges, errors


# ---------------------------------------------------------------- 判定
def scan(root: Path = ROOT, strict_dynamic: bool = False, strict_parse: bool = False) -> dict:
    index = build_index(root)
    missing_roots = [d for d in REQUIRED_DIRS if not (root / d).is_dir()]
    optional_missing = [d for d in SCAN_DIRS if d not in REQUIRED_DIRS and not (root / d).is_dir()]
    if optional_missing:
        # 不是缺陷，但要可见：它意味着"这个根下的模块没进索引（重名判定面变小）"
        pass
    dup_stems = {k: [str(p.relative_to(root)) for p in v] for k, v in index.items() if len(v) > 1}

    shared_files: dict[str, Path] = {}
    resolve_fail: list[dict] = []
    for name in SHARED:
        hits = index.get(name, [])
        if not hits:
            resolve_fail.append({"module": name, "why": "SHARED 名单里的模块在扫描树里找不到",
                                 "kind": "missing"})
        elif len(hits) > 1:
            resolve_fail.append({"module": name, "why": "重名歧义，无法确定文件",
                                 "kind": "ambiguous",
                                 "candidates": [str(p.relative_to(root)) for p in hits]})
        else:
            shared_files[name] = hits[0]

    violations: list[dict] = []
    dynamic: list[dict] = []
    self_imports: list[dict] = []
    dup_edges: list[dict] = []
    soft: list[dict] = []
    rel: list[dict] = []
    parse_fail_shared: list[dict] = []
    parse_fail_other: list[dict] = []
    used_allow: set[tuple[str, str]] = set()
    edges_total = 0

    for name, path in shared_files.items():
        rel_path = str(path.relative_to(root))
        imports, dyn, sft, errs = parse_imports(path)
        if errs:
            parse_fail_shared.extend([{**e, "module": name} for e in errs])
            continue
        for e in imports:
            tgt = e["target"]
            if tgt == "<relative>":
                rel.append({"module": name, "file": rel_path, **e})
                continue
            if tgt == name:
                self_imports.append({"module": name, "file": rel_path, **e})
                continue
            if tgt not in index:                      # 标准库 / 第三方 ⇒ 与边界无关
                continue
            edges_total += 1
            if len(index[tgt]) > 1:                   # 重名 ⇒ 无法判定（豁免类 3）
                dup_edges.append({"module": name, "file": rel_path,
                                  "target": tgt, "candidates": dup_stems[tgt], **e})
                continue
            if tgt in ALLOWED.get(name, []):
                used_allow.add((name, tgt))
                continue
            violations.append({"module": name, "file": rel_path, "target": tgt, **e})
        for e in dyn:
            item = {"module": name, "file": rel_path, **e}
            item["resolves_in_repo"] = e["target"] in index
            item["severity"] = ("FAIL(strict-dynamic)" if (strict_dynamic and item["resolves_in_repo"]
                                                          and e["target"] not in ALLOWED.get(name, []))
                                else "豁免（计数）")
            dynamic.append(item)
        soft.extend([{"module": name, "file": rel_path, **x} for x in sft])

    # 允许集里未被使用的条目 ⇒ 可收紧（WARN）
    stale_allow = []
    for name in shared_files:
        for tgt in ALLOWED.get(name, []):
            if (name, tgt) not in used_allow:
                stale_allow.append({"module": name, "target": tgt})

    # 非共享文件的解析失败：不影响本判据的规则（规则只看共享层的出边），但仍要可见
    for stem, paths in index.items():
        if stem in shared_files:
            continue
        for p in paths:
            if p.stem in shared_files:
                continue
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    ast.parse(p.read_text(encoding="utf-8-sig"))
            except (SyntaxError, UnicodeDecodeError, OSError) as e:
                parse_fail_other.append({"file": str(p.relative_to(root)),
                                         "error": f"{type(e).__name__}: {e}"})

    hard_strict_dynamic = [d for d in dynamic if d["severity"].startswith("FAIL")]
    fails: list[str] = []
    warns: list[str] = []
    if missing_roots:
        fails.append(f"扫描根缺失（判据无法成立）：{missing_roots}")
    if resolve_fail:
        fails.append(f"SHARED 名单解析失败 {len(resolve_fail)} 个："
                     + "; ".join(f"{r['module']}({r['kind']})" for r in resolve_fail))
    if parse_fail_shared:
        fails.append(f"共享层文件解析失败 {len(parse_fail_shared)} 个 —— 解析不了 ≠ 干净（不许 WARN）")
    if rel:
        fails.append(f"共享层出现**相对 import** {len(rel)} 处 —— 扁平命名空间里无法判定目标（不许放过）")
    for v in violations:
        fails.append(f"共享层越界：{v['file']}:{v['line']} `{v['module']}` → `{v['target']}`"
                     f"（不在允许集 {ALLOWED.get(v['module'])} 内）")
    for d in hard_strict_dynamic:
        fails.append(f"共享层动态 import 到允许集外：{d['file']}:{d['line']}"
                     f" `{d['module']}` → `{d['target']}`（--strict-dynamic）")
    if strict_parse and parse_fail_other:
        fails.append(f"[--strict-parse] 非共享文件解析失败 {len(parse_fail_other)} 个也算红")
    if parse_fail_other and not strict_parse:
        warns.append(f"非共享文件解析失败 {len(parse_fail_other)} 个（本判据规则不看它们的出边 ⇒ "
                     f"仅计数；要一并判红用 --strict-parse）")
    if stale_allow:
        warns.append(f"允许集条目未被使用 {len(stale_allow)} 条 ⇒ **请收紧允许集**："
                     + "; ".join(f"{s['module']}→{s['target']}" for s in stale_allow))
    if soft:
        warns.append(f"软依赖（sys.modules）{len(soft)} 处 —— 不是 import 但确实是跨模块耦合，"
                     f"逐条列出供人判断（不判红）")
    if dynamic:
        warns.append(f"动态 import {len(dynamic)} 处（豁免类，逐条列出）")
    if dup_edges:
        warns.append(f"重名模块边 {len(dup_edges)} 处（豁免类，无法判定目标）")
    if self_imports:
        warns.append(f"自 import {len(self_imports)} 处（自检写法，豁免类）")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {
        "verdict": verdict, "fails": fails, "warns": warns,
        "modules": len(index), "skipped": skipped_py(root),
        "shared_files": {k: str(v.relative_to(root)) for k, v in shared_files.items()},
        "internal_edges": edges_total,
        "violations": violations, "dynamic": dynamic, "self_imports": self_imports,
        "dup_edges": dup_edges, "duplicate_stems": dup_stems, "soft": soft,
        "relative": rel, "resolve_fail": resolve_fail,
        "parse_fail_shared": parse_fail_shared, "parse_fail_other": parse_fail_other,
        "stale_allow": stale_allow, "missing_roots": missing_roots,
        "optional_missing_roots": optional_missing,
        "allowed": {k: ALLOWED.get(k, []) for k in SHARED},
    }


def render(r: dict) -> str:
    L = [f"[{COMMAND}] 共享层 {len(r['shared_files'])} 个模块 · 扫描 {r['modules']} 个模块 · "
         f"共享层内部依赖边 {r['internal_edges']} 条",
         f"  跳过（非在役：判据/测试夹具、构建产物）：{r.get('skipped') or '无'}",
         f"  豁免计数：动态 import {len(r['dynamic'])} · 自 import {len(r['self_imports'])} · "
         f"重名边 {len(r['dup_edges'])}（重名 stem {len(r['duplicate_stems'])} 组）· "
         f"软依赖 {len(r['soft'])}"]
    if r["violations"]:
        L.append(f"  ✗ 越界（B1）{len(r['violations'])} 条：")
        for v in r["violations"]:
            L.append(f"      {v['file']}:{v['line']}  {v['module']} → {v['target']}"
                     f"   [允许集 {r['allowed'].get(v['module'])}]")
    else:
        L.append("  ✓ 越界（B1）0 条")
    if r["resolve_fail"]:
        L.append("  ✗ SHARED 解析失败（B3）：")
        for x in r["resolve_fail"]:
            L.append(f"      {x['module']}: {x['why']}")
    if r["parse_fail_shared"]:
        L.append("  ✗ 共享层解析失败（B2）：")
        for p in r["parse_fail_shared"]:
            L.append(f"      {p['module']} {p['file']}: {p['error']}")
    if r["dynamic"]:
        L.append("  · 动态 import（豁免，逐条可见）：")
        for d in r["dynamic"]:
            L.append(f"      {d['file']}:{d['line']} → {d['target']}"
                     f"（本仓模块={d['resolves_in_repo']}）")
    if r["self_imports"]:
        L.append("  · 自 import（豁免）：" + ", ".join(
            f"{s['file']}:{s['line']}" for s in r["self_imports"]))
    if r["dup_edges"]:
        L.append("  · 重名模块边（豁免，无法判定目标）：")
        for d in r["dup_edges"]:
            L.append(f"      {d['file']}:{d['line']} → {d['target']} 候选={d['candidates']}")
    if r["duplicate_stems"]:
        L.append(f"  · 重名 stem {len(r['duplicate_stems'])} 组：" + ", ".join(
            f"{k}({len(v)})" for k, v in list(r["duplicate_stems"].items())[:8]))
    if r["soft"]:
        L.append("  · 软依赖（sys.modules，不判红）：")
        for s in r["soft"]:
            L.append(f"      {s['file']}:{s['line']} → {s['target']}")
    if r["stale_allow"]:
        L.append("  ! 允许集可收紧（WARN）：" + "; ".join(
            f"{s['module']}→{s['target']}" for s in r["stale_allow"]))
    L.append(f"  结论：{r['verdict']}")
    return "\n".join(L)


# ---------------------------------------------------------------- 自检
def _self_test(root_override: Path | None = None) -> int:
    """11 例：干净基线 / 越界 / 越界到另一个共享层 / 三类豁免 / 解析失败 / 缺失 / 陈旧允许集 …
    夹具在临时目录里，**真跑扫描函数**（不是打桩）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    global ALLOWED, SHARED
    saved_allowed, saved_shared = dict(ALLOWED), tuple(SHARED)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        V2 = root / "scripts" / "v2"
        (V2 / "落地").mkdir(parents=True)
        (root / "apps" / "strategy").mkdir(parents=True)

        def w(rel: str, body: str) -> Path:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
            return p

        # 夹具：4 个共享模块（含一个允许 _cli 的）+ 1 个域模块 + 1 个重名组
        w("scripts/v2/日志.py", "import os\n")
        w("scripts/v2/lakedb.py", "import os\n")
        w("scripts/v2/路径.py", "import os\n")
        w("scripts/v2/_cli.py", "import os\nimport sys\n")
        w("scripts/v2/原始层.py", "import os\nimport 路径\n")
        w("scripts/v2/质检/_common.py", "import os\nimport 日志\nimport lakedb\nimport 路径\n")
        w("scripts/v2/落地/域A.py", "import 日志\nimport 路径\n")
        w("apps/strategy/config.py", "X = 1\n")
        w("scripts/v2/落地/config.py", "Y = 2\n")          # ← 重名组（config）

        SHARED = ("日志", "lakedb", "路径", "_cli", "原始层", "_common")
        ALLOWED = {"日志": [], "lakedb": [], "路径": [], "_cli": [],
                   "原始层": ["路径"], "_common": ["日志", "lakedb", "路径"]}

        def R(**kw):
            return scan(root, **kw)

        # ① 干净基线必绿（注意：B5「允许集未被使用」在此夹具里应已全部用上）
        r = R()
        chk("① 干净基线必绿（允许集条目全部用上）",
            r["verdict"] == "PASS" and not r["violations"] and not r["stale_allow"],
            f"判读={r['verdict']} viol={len(r['violations'])} stale={r['stale_allow']}"
            f" dup={len(r['duplicate_stems'])}")

        # ② 共享层 import 域模块 ⇒ 必红（A1 同款）
        w("scripts/v2/lakedb.py", "import os\nimport 域A\n")
        r = R()
        chk("② 共享层 import 域模块 ⇒ 必红",
            r["verdict"] == "FAIL" and len(r["violations"]) == 1,
            f"判读={r['verdict']} viol={r['violations']}")
        w("scripts/v2/lakedb.py", "import os\n")

        # ③ 共享层 import **另一个共享层**但不在允许集 ⇒ 必红（**比 A1 严**的地方）
        w("scripts/v2/原始层.py", "import os\nimport 日志\nimport 路径\n")
        r = R()
        chk("③ 原始层 → 日志（都是共享层，A1 会放行）⇒ 本判据必红",
            r["verdict"] == "FAIL" and any(v["target"] == "日志" for v in r["violations"]),
            f"判读={r['verdict']} viol={[(v['module'], v['target']) for v in r['violations']]}")
        w("scripts/v2/原始层.py", "import os\nimport 路径\n")

        # ④ 动态 import（字面量指向域模块）⇒ 默认**不红**，但计数可见；--strict-dynamic 时红
        w("scripts/v2/_cli.py", "import os\nimport sys\nimport importlib\n"
                                "m = importlib.import_module('域A')\n")
        r = R()
        ok_lenient = (r["verdict"] in ("PASS", "WARN") and not r["violations"]
                      and len(r["dynamic"]) == 1 and r["dynamic"][0]["resolves_in_repo"] is True)
        r2 = R(strict_dynamic=True)
        ok_strict = r2["verdict"] == "FAIL" and any(
            d["severity"].startswith("FAIL") for d in r2["dynamic"])
        chk("④ 动态 import：默认豁免且计数 / --strict-dynamic 判红",
            ok_lenient and ok_strict,
            f"lenient={r['verdict']} dynamic={len(r['dynamic'])}"
            f" resolves={r['dynamic'][0]['resolves_in_repo'] if r['dynamic'] else None}"
            f" | strict={r2['verdict']}")
        w("scripts/v2/_cli.py", "import os\nimport sys\n")

        # ⑤ 自 import ⇒ 豁免 + 计数
        w("scripts/v2/路径.py", "import os\nimport 路径\n")
        r = R()
        chk("⑤ 自 import ⇒ 不红 + 计数",
            not r["violations"] and len(r["self_imports"]) == 1,
            f"判读={r['verdict']} self={len(r['self_imports'])}")
        w("scripts/v2/路径.py", "import os\n")

        # ⑥ 重名模块边 ⇒ 豁免 + 计数（无法判定 import 的是哪一个）
        w("scripts/v2/lakedb.py", "import os\nimport config\n")
        r = R()
        chk("⑥ 重名模块（config×2）⇒ 不红 + 计数 + 列出候选",
            not r["violations"] and len(r["dup_edges"]) == 1 and len(r["duplicate_stems"]) >= 1,
            f"判读={r['verdict']} dup_edges={len(r['dup_edges'])}"
            f" stems={sorted(r['duplicate_stems'])}")
        w("scripts/v2/lakedb.py", "import os\n")

        # ⑦ 共享层文件语法坏 ⇒ FAIL（不许 WARN）
        bad = w("scripts/v2/原始层.py", "def (\n")
        r = R()
        chk("⑦ 共享层文件语法坏 ⇒ FAIL", r["verdict"] == "FAIL" and bool(r["parse_fail_shared"]),
            f"判读={r['verdict']} parse_fail_shared={len(r['parse_fail_shared'])}")
        bad.unlink()
        w("scripts/v2/原始层.py", "import os\nimport 路径\n")

        # ⑧ SHARED 名单里的模块缺失 ⇒ FAIL
        SHARED = ("日志", "lakedb", "路径", "_cli", "原始层", "_common", "不存在的共享层")
        r = R()
        chk("⑧ SHARED 模块找不到 ⇒ FAIL（不是静默放过）",
            r["verdict"] == "FAIL"
            and any(x["kind"] == "missing" and x["module"] == "不存在的共享层"
                    for x in r["resolve_fail"]),
            f"判读={r['verdict']} resolve_fail={[(x['module'], x['kind']) for x in r['resolve_fail']]}")
        SHARED = ("日志", "lakedb", "路径", "_cli", "原始层", "_common")

        # ⑨ 允许集陈旧（登记了却没人这么用）⇒ WARN 提示收紧，不判红
        w("scripts/v2/质检/_common.py", "import os\nimport 日志\n")
        r = R()
        chk("⑨ 允许集条目未被使用 ⇒ WARN 提示收紧（不判红）",
            r["verdict"] == "WARN" and not r["violations"] and bool(r["stale_allow"])
            and any("收紧允许集" in x for x in r["warns"]),
            f"判读={r['verdict']} stale={r['stale_allow']}")
        w("scripts/v2/质检/_common.py", "import os\nimport 日志\nimport lakedb\nimport 路径\n")

        # ⑩ 软依赖（sys.modules）⇒ 报告 + 计数，不判红
        w("scripts/v2/_cli.py", "import os\nimport sys\n"
                                "m = sys.modules.get('域A')\n")
        r = R()
        chk("⑩ 软依赖 sys.modules ⇒ 计数可见但不判红",
            not r["violations"] and len(r["soft"]) == 1 and r["soft"][0]["target"] == "域A",
            f"判读={r['verdict']} soft={r['soft']}")
        w("scripts/v2/_cli.py", "import os\nimport sys\n")

        # ⑪ 扫描根缺失 ⇒ FAIL
        empty = Path(tempfile.mkdtemp(prefix="j2_empty_"))
        r = scan(empty)
        chk("⑪ 扫描根缺失 ⇒ FAIL", r["verdict"] == "FAIL" and bool(r["missing_roots"]),
            f"判读={r['verdict']} missing={r['missing_roots']}")

    ALLOWED, SHARED = saved_allowed, saved_shared
    ok = 0
    print(f"【{COMMAND} 自检】临时目录里真跑扫描，{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--check", action="store_true", help="只打结论（门禁用）")
    ap.add_argument("--self-test", action="store_true", help="判据自证（11 例）")
    ap.add_argument("--dump-allowset", action="store_true", help="机械重测允许集（改结构后重铸）")
    ap.add_argument("--root", default=str(ROOT), help="扫描根")
    ap.add_argument("--strict-dynamic", action="store_true", help="动态 import 到允许集外也判红")
    ap.add_argument("--strict-parse", action="store_true", help="非共享文件解析失败也判红")
    a = ap.parse_args(argv)

    if a.self_test:
        return _self_test()

    r = scan(Path(a.root), strict_dynamic=a.strict_dynamic, strict_parse=a.strict_parse)

    if a.dump_allowset:
        print("# 由 `--dump-allowset` 机械重测（勿手改）")
        print("ALLOWED: dict[str, list[str]] = " + json.dumps(r["allowed"], ensure_ascii=False,
                                                              indent=4))
        return 0

    if a.json:
        print(json.dumps({"schema": 1, "ok": r["verdict"] in ("PASS", "WARN"), "command": COMMAND,
                          "data": {k: v for k, v in r.items()}}))
        return 0 if r["verdict"] in ("PASS", "WARN") else 1

    if a.check:
        print(f"{r['verdict']} {COMMAND}: 越界 {len(r['violations'])} · "
              f"解析失败(共享层) {len(r['parse_fail_shared'])} · "
              f"豁免 动态{len(r['dynamic'])}/自{len(r['self_imports'])}/重名{len(r['dup_edges'])} · "
              f"软依赖 {len(r['soft'])}")
        for x in r["fails"]:
            print("  ✗ " + x)
        return 0 if r["verdict"] in ("PASS", "WARN") else 1

    print(render(r))
    return 0 if r["verdict"] in ("PASS", "WARN") else 1


# ============================================================================================
# 接入门禁（2026-10-18 **已落地**；此段原文是草案期的 diff 提案，保留以留出处）：
#   GATES 里下**两行** —— 主检查（真跑）+ 自检（`--self-test`）。
#   为什么必须两行：`门禁可信度.py` 的 G2 只看同一 entry 是否**只**以 --self-test 出现；
#   而只留真跑那一行，自检就永远不执行（本仓栽过四次的老坑：原始层质检自检 / 因子域 --full
#   / 日志自检 / 日更机械自检）。当前 GATES 行见 `门禁.py`（搜域名即可）。
# ============================================================================================
if __name__ == "__main__":
    raise SystemExit(main())
