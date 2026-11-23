# -*- coding: utf-8 -*-
r"""分层体检 —— 「结构类」判据的棘轮集合（一次扫描，七项检查）。

为什么有这一个文件
------------------
五张缺陷单判的是**同一种病**：同一个知识在两处各写一遍 / 写法在退化的路上没人拦。
它们各自没有判据（或判据是空的），所以修完一次还会再长回来。这里把它们做成**棘轮**：
存量逐条登记进 `分层体检基线.json`（带理由），**新增/增长即红**，减少只 WARN（提示收紧）。

七项检查（每项都能单独变红，见 `--self-test`）
---------------------------------------------
A. **`scripts\v2` 新增 py 必须落在允许角色**（DEF-20261111-02）
   允许目录 = `落地\`（拉取）· `质检\`（测试与质检）· `元数据\` · `策略契约\`；
   根目录不再接受新 py（共享层/编排/运维/应用都在根上，再加就没人能一眼说出它是什么层）。
   负例：往 `落地\` 塞一个含 `pandas.groupby` 的计算脚本 ⇒ 未登记 ⇒ **红**。

B. **财务九表清单只有一处正本**（DEF-20261110-40）
   同一文件里出现 ≥6 张表名（带引号字面量）即视为"清单的又一份抄写" ⇒ 必须登记。
   正本 = `scripts\v2\财务规则.py::TABLES`；另两处登记的理由：`财务数据落地.py`（逐表字段串
   FIELDS，由 fail-closed 断言与 TABLES 互锁）、`财务可重建性.py`（`tsh_*`↔事实层目录的映射 +
   键列，由断言与 TABLES 互锁）。

C. **envelope 只有一个正本**（DEF-20261110-37）
   正本 = `scripts\v2\_cli.py::emit_envelope`。每出现一个新的私有 `def emit*(…)` ⇒ **红**。
   存量登记（含"🔴 禁碰，待释放后收口"的文件）。
   C2（同一条的 apps 面）`apps\` 侧每出现一个新的**私有 envelope** ⇒ 红。只认函数体里同时有
   `json.dumps` 与 `schema` 的定义 —— 这样排除同名不同义的两类（实测量过）：
   `apps\strategy\managed_{crypto,fut}.py::_emit` 是**策略决策**（往 decisions 追加
   `ts_code/action/frac`，喂引擎的契约）、`apps\sim_train\watch.py::emit(line)` 是逐行打印闭包。

D. **显示宽度不许用字符数**（DEF-20261110-78）
   D1（硬）格式规格套在**中文/全角字面量**上（`f"{'域':<14}"` 这类），或 `.ljust/.rjust/.center`
      用在含中文的行上 —— 这类必然错位（字符数≠显示宽度）。正解 = `scripts\v2\宽度.py` 的
      `ljust/rjust/center/pad`。逐文件登记存量，增长即红。
   D2（软，只报）"某行既有中文又有数字格式规格"的宽口径计数 —— 它包含大量**数字列**的正当用法，
      判红会产生假红，所以只与基线比并将增长列进 WARN，供人工收敛。

E. **人读分支不许另算一遍数据**（DEF-20261110-77 / 硬性约定一）
   机器接口（`--json` 分支）与人读视图必须消费**同一份 data**；人读分支里出现机器分支没有的
   取证调用（`execute` / `read_parquet` / `lake_attach` / `connect` / `fetch*` …）⇒ **红**。
   口径 = AST 而非字符窗口：只比 `if <含 json 的判断>` 的 `body` 与 `orelse` 两侧的调用名集合，
   所以"先算一次结果、再按 `--json` 选打印形式"（正解）不会误伤 —— 旧 `01_cli_dual.py`
   取 `else:` 之后 3000 字符的窗口口径会把分支之前的公共计算算进来，实测 5 处全是假阳性。

F. **质检目录索引与目录一致**（DEF-20261110-54）
   `scripts\v2\质检\README.md` 是**机械生成**的分簇索引（`--write-index`），列出目录里的
   每一个 py + 一句职责（模块 docstring 首行）。本项判"索引 ↔ 目录"逐一对齐：
   漏列（目录变了没重跑）、列了已删的、索引文件缺失 ⇒ 都红。核对的是**实物**，不是合成数据。

约定
----
* 基线 = 本文件旁的 `分层体检基线.json`（机械重铸：`--dump-baseline > 文件`）。
* `--self-test` 用合成事实证明每一项都能红（不许"恒真"）。
* 只读：不写库、不写事实层、不修改被扫文件（`--write-index` 只重写那份索引）。

用法
----
    %PY% scripts\v2\质检\分层体检.py [--json] [--self-test] [--dump-baseline]
退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")               # 已知陷阱 14
    except Exception:                                                    # noqa: BLE001
        pass

COMMAND = "分层体检"
_HERE = Path(__file__).resolve()
_V2 = _HERE.parent.parent                                                # scripts\v2
sys.path.insert(0, str(_V2))
from 路径 import ROOT                                                    # noqa: E402  单一来源
from 宽度 import ljust as _wljust, rjust as _wrjust                       # noqa: E402  （顺手自用）
from _cli import emit_envelope                                            # noqa: E402  envelope 正本

BASELINE_FILE = _HERE.with_name("分层体检基线.json")
SELF_REL = "scripts/v2/质检/分层体检.py"
BASELINE_REL = "scripts/v2/质检/分层体检基线.json"
INDEX_FILE = _HERE.parent / "README.md"          # scripts\v2\质检\README.md（分簇索引）
INDEX_REL = "scripts/v2/质检/README.md"

SCAN_ROOT = "scripts/v2"
SKIP_DIRS = {"__pycache__", "target", "node_modules", ".git", "_retired"}

#: A：允许放新 py 的子目录（相对 scripts\v2）
ALLOWED_SUBDIRS = {"落地": "拉取", "质检": "测试与质检", "元数据": "元数据",
                   "策略契约": "契约校验"}

#: B：九张财务事实表（**只用于"是否又抄了一份清单"的检测**；清单正本不在这里，
#: 而在 `scripts\v2\财务规则.py` —— 本判据刻意不 import 它，免得"判据跟着正本一起错"）
FIN_NAMES = ("income", "balancesheet", "cashflow", "fina_indicator", "express",
             "forecast", "fina_audit", "fina_mainbz", "disclosure_date")
FIN_MIN_HITS = 6

#: C：私有 envelope 定义
RE_EMIT_DEF = re.compile(r"^\s*def\s+(_?emit(?:_envelope|_json|_verdict)?)\s*\(", re.M)
RE_EMIT_DEF_NAME = re.compile(r"_?emit(?:_envelope|_json|_verdict)?")
EMIT_CANON = "scripts/v2/_cli.py::emit_envelope"

_CJK = r"\u4e00-\u9fff"
#: D1：格式宽度套在中文/全角字面量上（**正则仅用于自检与文档**；实判走 AST，见
#: `_width_misalign_hits` —— 纯正则会把 dict 字面量 `{"买入": 1}` 误判成错位）
RE_WIDTH_LITERAL = re.compile(
    r"\{(\'[^\']*[" + _CJK + r"][^\']*\'|\"[^\"]*[" + _CJK + r"][^\"]*\")\s*:\s*[<^>]?\d+")
RE_PAD_CALL = re.compile(r"\.(?:ljust|rjust|center)\s*\(")
RE_CJK_CHAR = re.compile("[" + _CJK + "]")
_RE_SPEC = re.compile(r"[<>^=]?[+\- ]?#?0?\d+(?:\.\d+)?[bcdeEfFgGnosxX%]?$")
#: D2：宽口径（只报）—— 含中文的行 + 数字格式规格
RE_WIDTH_SPEC = re.compile(r"\{[^{}\n]*:[<^>]?\d+[^{}]*\}")

#: A2：「长期重复运行的计算逻辑」特征。命中不必然违规（拉取脚本也做轻量清洗），
#: 所以 A2 只对**基线之外的新增 py** 判红 —— 存量一律豁免（棘轮）。
RE_COMPUTE = re.compile(
    r"\.(?:groupby|resample|rolling|agg|apply|pivot_table|merge)\s*\(|\bnp\.(?:mean|std|corr|polyfit|percentile)\b|\bnp\.linalg\b")

#: E：人读分支另算一遍数据（DEF-20261110-77 的精确判据，2026-11-18 加）。
#: 旧判据（`01_cli_dual.py`）只在 `if --json:` 的 `else:` 之后取 3000 字符 ⇒ 把
#: **分支前的公共计算**误判成"人读分支内建连"（5 处假阳性全是这样来的）。这里按 **AST 分支体**判：
#: `orelse` 里出现 `body` 里没有的取证调用（`execute/read_parquet/connect/lake_attach/fetch*`）
#: ⇒ 人读路径自己跑 SQL/读盘 = 另算一遍（**硬约束一：人读视图与机器接口共用同一数据源**）。
_JSON_IN_TEST = re.compile(r"json", re.IGNORECASE)
_EVID_CALL = re.compile(r"execute|read_parquet|read_csv|lake_attach|connect|fetchone|fetchall|fetchdf")


def _call_name(node: ast.AST) -> str:
    f = getattr(node, "func", None)
    if isinstance(f, ast.Attribute):
        return f.attr
    return getattr(f, "id", "") if f is not None else ""


def _spec_text(node: ast.AST) -> str | None:
    """把 f-string 的 format_spec（JoinedStr）压成字符串；含动态片段 ⇒ None。"""
    parts: list[str] = []
    for v in getattr(node, "values", []):
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            parts.append(v.value)
        else:
            return None
    return "".join(parts)


def _width_misalign_hits(txt: str) -> list[tuple[int, str]]:
    """D1 精确口径（AST）：宽度规格套在**含中文的字面量**上，或 `.ljust/.rjust/.center`
    用在**含中文的字面量**上 ⇒ 必然错位（字符数 ≠ 显示宽度 ⇒ 用 `宽度.py` 的 `ljust/rjust`）。

    ⚠️ 2026-11-18 收紧（DEF-20261110-78）：旧正则 `\\{[^}]*:[<^>]?\\d+` 会把 **dict 字面量**
    （`{"买入": 1}`、`{"raw_scope 骨架": 1}`）与 **ASCII 列的 `.ljust`**
    （`flag.ljust(14)` / `"--json".ljust(14)`）算成错位 —— 实测 37 处里约一半是假阳性。
    真错位必须满足「宽度作用在**可能含中文的值**上」；接收者是变量时无法静态判定 ⇒ 只进 D2 告警。
    """
    try:
        tree = ast.parse(txt)
    except SyntaxError:
        return []
    out: list[tuple[int, str]] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if not isinstance(v, ast.FormattedValue) or v.format_spec is None:
                    continue
                spec = _spec_text(v.format_spec)
                if not spec or not _RE_SPEC.match(spec):
                    continue
                e = v.value
                if (isinstance(e, ast.Constant) and isinstance(e.value, str)
                        and RE_CJK_CHAR.search(e.value)):
                    out.append((getattr(v, "lineno", 0),
                                f"f-string 宽度 {spec!r} 套在含中文的字面量 {e.value!r} 上"))
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr in {"ljust", "rjust", "center"}):
            recv = n.func.value
            if (isinstance(recv, ast.Constant) and isinstance(recv.value, str)
                    and RE_CJK_CHAR.search(recv.value)):
                out.append((n.lineno, f".{n.func.attr}() 用在含中文的字面量 {recv.value!r} 上"))
    return out


def _evid_calls(node: ast.AST) -> list[ast.AST]:
    return [n for n in ast.walk(node)
            if isinstance(n, ast.Call) and _EVID_CALL.fullmatch(_call_name(n) or "")]


def _human_branch_recompute(txt: str) -> list[tuple[int, int, str]]:
    """→ [(行号, 多出的取证调用数, 判断式)]；只认真正落在 `else` 分支体里的调用。"""
    try:
        tree = ast.parse(txt)
    except SyntaxError:
        return []
    out: list[tuple[int, int, str]] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.If) or not _JSON_IN_TEST.search(ast.unparse(n.test)):
            continue
        body_names = {_call_name(c) for b in n.body for c in _evid_calls(b)}
        extra = [c for b in n.orelse for c in _evid_calls(b) if _call_name(c) not in body_names]
        if extra:
            out.append((n.lineno, len(extra), ast.unparse(n.test)[:60]))
    return out


# ── F：`scripts\v2\质检\README.md` 分簇索引（DEF-20261110-54，2026-11-18 加）─────────
#: 115 个 py 平铺在一个目录里 = 找不到东西（"梯子在哪"只能靠 grep）。本项把目录机械
#: 生成成一份**分簇索引**，并把"索引 ↔ 目录"的一致性做成判据：目录变了索引没跟着变 ⇒ 判红。
#: 索引由本脚本 `--write-index` 生成（**不是手写**），所以"更新索引"永远是一条命令。
RE_INDEX_NAME = re.compile(r"`([^`\s]+\.py)`")

_T_GROUP = re.compile(r"^t\d+_")


def _cluster_of(name: str) -> str:
    """→ 簇名（只按文件名前缀判，稳定可预期）。"""
    if _T_GROUP.match(name):
        return "T 系列（门禁可信度自检）"
    if name.startswith("_"):
        return "夹具/共享辅助（`_` 前缀）"
    if name in {"run_all.py", "判据自检.py", "CLI体检.py", "分层体检.py", "门禁可信度.py",
                "自检覆盖.py", "会话异常体检.py"}:
        return "编排与门禁本身"
    return "域质检"


def _one_liner(path: Path) -> str:
    """取模块 docstring 首行当职责；取不到就空（不猜）。"""
    try:
        doc = ast.get_docstring(ast.parse(path.read_bytes().decode("utf-8", "replace")))
    except (SyntaxError, OSError, ValueError):
        return ""
    if not doc:
        return ""
    for ln in doc.strip().splitlines():
        s = ln.strip()
        if s:
            return s[:80]
    return ""


def index_facts() -> dict:
    """→ {"missing": [目录有、索引没列], "extra": [索引列了、目录没有], "n_dir", "n_listed"}。"""
    d = INDEX_FILE.parent
    on_disk = sorted(p.name for p in d.iterdir()
                     if p.is_file() and p.suffix == ".py")
    try:
        txt = INDEX_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"missing": on_disk, "extra": [], "n_dir": len(on_disk), "n_listed": 0,
                "absent": True}
    listed = {m.group(1) for m in RE_INDEX_NAME.finditer(txt) if m.group(1).endswith(".py")}
    listed = {n for n in listed if (d / n).exists() or n in on_disk}
    return {"missing": sorted(set(on_disk) - listed),
            "extra": sorted(listed - set(on_disk)),
            "n_dir": len(on_disk), "n_listed": len(listed), "absent": False}


def apps_emit_facts() -> dict:
    """→ {`apps/…::emit` : ""}：apps 侧的**私有 envelope**定义（DEF-20261110-37 的 apps 面）。

    正本只有 `scripts/v2/_cli.py::emit_envelope` 一个；apps 是独立进程、不该 import
    `scripts/v2` 的私有层，所以 apps 侧允许自己写薄包装 —— 但必须逐个登记理由（棘轮）。

    ⚠️ 只认**真 envelope**：函数体里既要 `json.dumps` 又要出现 `schema` 字样。这样排除两类
    同名不同义的假阳性（2026-11-18 实测踩过）：
      · `apps/strategy/managed_{crypto,fut}.py::_emit` = **策略决策**（往 decisions 列表追加
        `ts_code/action/frac`，喂引擎的契约），不是 CLI envelope；
      · `apps/sim_train/watch.py::emit(line)` = 逐行打印的局部闭包。
    """
    out: dict[str, str] = {}
    base = ROOT / "apps"
    if not base.is_dir():
        return out
    for r, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS | {"tests", ".venv", "node_modules"})
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            p = Path(r) / f
            rel = p.relative_to(ROOT).as_posix()
            try:
                txt = p.read_bytes().decode("utf-8", "replace")
            except OSError:
                continue
            try:
                tree = ast.parse(txt)
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not RE_EMIT_DEF_NAME.fullmatch(n.name):
                    continue
                seg = ast.get_source_segment(txt, n) or ""
                if "json.dumps" in seg and "schema" in seg.lower():
                    out[f"{rel}::{n.name}"] = ""
    return out


def build_index() -> str:
    """机械生成索引正文（**只在 `--write-index` 里写盘**，`scan()` 只读）。"""
    d = INDEX_FILE.parent
    files = sorted(p for p in d.iterdir() if p.is_file() and p.suffix == ".py")
    groups: dict[str, list[Path]] = {}
    for p in files:
        groups.setdefault(_cluster_of(p.name), []).append(p)
    order = ["编排与门禁本身", "T 系列（门禁可信度自检）", "域质检",
             "夹具/共享辅助（`_` 前缀）"]
    names = [g for g in order if g in groups] + [g for g in sorted(groups) if g not in order]
    out = [
        "# `scripts/v2/质检` 目录索引（机械生成，**别手改**）",
        "",
        f"> 生成：`%PY% scripts\\v2\\质检\\分层体检.py --write-index`　判据："
        f"`%PY% scripts\\v2\\质检\\分层体检.py`（F 项）—— 本页列出的文件集合必须与目录**逐一对齐**，"
        f"目录变了没重跑生成 ⇒ 判红。",
        f"> 规模：{len(files)} 个 py · {len(names)} 个簇。",
        "> 分类只按文件名判（T 系列 / `_` 前缀 / 编排与门禁 / 其余域质检），**不看内容** —— 所以它不会猜错。",
        "",
    ]
    for g in names:
        out.append(f"## {g}（{len(groups[g])}）")
        out.append("")
        out.append("| 文件 | 职责（模块 docstring 首行） |")
        out.append("|:--|:--|")
        for p in groups[g]:
            out.append(f"| `{p.name}` | {_one_liner(p)} |")
        out.append("")
    return "\n".join(out)


# ── 扫描 ──────────────────────────────────────────────────────────────────────
def _iter_py():
    """→ [(rel, bytes-text)]，跳过判据自身与基线、跳过二进制与超大文件。"""
    base = ROOT / SCAN_ROOT
    for r, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            p = Path(r) / f
            rel = p.relative_to(ROOT).as_posix()
            if rel in {SELF_REL, BASELINE_REL}:
                continue
            try:
                txt = p.read_bytes().decode("utf-8", "replace")
            except OSError:
                continue
            yield rel, txt


def role_of(rel: str) -> str:
    """按目录判角色：`落地/…` → 拉取，根 → 根（共享层/编排/运维）。"""
    parts = rel.split("/")
    if len(parts) >= 4:                       # scripts/v2/<子目录>/<文件> 或更深
        sub = parts[2]
        return ALLOWED_SUBDIRS.get(sub, "其它子目录")
    return "根"


def scan() -> dict:
    """采集五项事实（**纯只读**）。"""
    a_files: dict[str, str] = {}
    a_compute: dict[str, int] = {}
    b_fin: dict[str, int] = {}
    c_emit: dict[str, str] = {}
    d1: dict[str, int] = {}
    d2: dict[str, int] = {}
    e_human: dict[str, list] = {}
    for rel, txt in _iter_py():
        a_files[rel] = role_of(rel)
        nc = len(RE_COMPUTE.findall(txt))
        if nc:
            a_compute[rel] = nc

        nb = sum(1 for n in FIN_NAMES
                 if ('"%s"' % n) in txt or ("'%s'" % n) in txt)
        if nb >= FIN_MIN_HITS:
            b_fin[rel] = nb

        for m in RE_EMIT_DEF.finditer(txt):
            c_emit[f"{rel}::{m.group(1)}"] = ""

        n2 = 0
        for ln in txt.split("\n"):
            if RE_WIDTH_SPEC.search(ln) and RE_CJK_CHAR.search(ln):
                n2 += 1
        n1 = len(_width_misalign_hits(txt))
        if n1:
            d1[rel] = n1
        if n2:
            d2[rel] = n2
        e_hits = _human_branch_recompute(txt)
        if e_hits:
            e_human[rel] = e_hits
    return {"A": a_files, "B": b_fin, "C": c_emit, "D1": d1, "D2": d2,
            "A_compute": a_compute, "E": e_human, "F": index_facts(),
            "C_apps": apps_emit_facts()}


# ── 判定（纯函数，自检直接喂合成事实）────────────────────────────────────────
def judge(facts: dict, base: dict) -> dict:
    fails: list[str] = []
    warns: list[str] = []

    # ── A：新增 py 必须登记（棘轮：不允许静默长）────────────────────────────────
    b_a = base.get("A_files") or {}
    new_py = sorted(set(facts["A"]) - set(b_a))
    if new_py:
        new_root = [r for r in new_py if facts["A"][r] == "根"]
        new_sub = [r for r in new_py if r not in new_root]
        if new_root:
            fails.append(
                f"A 根目录新增 py {len(new_root)} 个 —— `scripts/v2` 根只放共享层/编排/运维，"
                f"新 py 必须落 落地|质检|元数据|策略契约 之一："
                + "、".join(new_root[:8]))
        if new_sub:
            fails.append(
                f"A 新增 py 未登记 {len(new_sub)} 个（棘轮：新增必须在 {BASELINE_REL} 登记并写理由，"
                f"存量豁免、新增即红；长期重复运行的计算逻辑请进 Rust md_tools）："
                + "、".join(new_sub[:8]))
    # A2：新增 py 里带「计算逻辑」特征 ⇒ 单独判红（长期重复运行的计算该进 Rust）
    a_cmp = facts.get("A_compute") or {}
    calc = [(r, a_cmp[r]) for r in new_py if a_cmp.get(r, 0) >= 2]
    if calc:
        calc.sort(key=lambda t: -t[1])
        fails.append(
            f"A2 新增 py 里出现计算逻辑特征（groupby/resample/rolling/np.* 等）{len(calc)} 个"
            f" —— 长期重复运行的计算应进 Rust md_tools（确属一次性拉取请拆薄并登记理由）："
            + "、".join(f"{r}({n} 处)" for r, n in calc[:6]))
    gone_a = sorted(set(b_a) - set(facts["A"]))
    if gone_a:
        warns.append(f"A 基线里 {len(gone_a)} 个 py 已不存在（可收紧基线）："
                     + "、".join(gone_a[:5]))

    # ── B：财务九表清单只有一处正本 ────────────────────────────────────────────
    b_b = base.get("B_fin_names") or {}
    for rel in sorted(set(facts["B"]) - set(b_b)):
        fails.append(f"B {rel} 里出现 {facts['B'][rel]}/{len(FIN_NAMES)} 张财务表名字面量"
                     f" —— 又抄了一份九表清单（正本 = scripts/v2/财务规则.py::TABLES）")
    for rel in sorted(set(facts["B"]) & set(b_b)):
        cur, cap = facts["B"][rel], int(b_b[rel])
        if cur > cap:
            fails.append(f"B {rel} 财务表名 {cur} 处 > 登记 {cap} 处")
        elif cur < cap:
            warns.append(f"B {rel} 财务表名 {cur} 处 < 登记 {cap} 处（可收紧）")
    for rel in sorted(set(b_b) - set(facts["B"])):
        warns.append(f"B 基线登记 {rel} 已扫不到（可收紧）")

    # ── C：envelope 只有一个正本 ───────────────────────────────────────────────
    b_c = base.get("C_emit") or {}
    if EMIT_CANON not in facts["C"]:
        fails.append(f"C 正本 {EMIT_CANON} 不见了 —— 正本必须存在（否则各脚本会各自造一份）")
    for key in sorted(set(facts["C"]) - set(b_c)):
        if key == EMIT_CANON:
            continue
        fails.append(f"C 新增私有 envelope `{key}` —— 新代码必须走 _cli.emit_envelope"
                     f"（apps 侧只能写薄包装并在此登记理由）")
    for key in sorted(set(b_c) - set(facts["C"])):
        warns.append(f"C 基线登记 `{key}` 已扫不到（可收紧）")

    # ── C2：apps 侧私有 envelope 只能登记过（薄包装 + 理由）──────────────────────
    b_ca = base.get("C_emit_apps") or {}
    for key in sorted(set(facts.get("C_apps") or {}) - set(b_ca)):
        fails.append(f"C2 apps 新增私有 envelope `{key}` —— apps 侧不许各自造 schema；"
                     f"要么复用本 app 已有的薄包装，要么在基线 `C_emit_apps` 登记理由")
    for key in sorted(set(b_ca) - set(facts.get("C_apps") or {})):
        warns.append(f"C2 apps 基线登记 `{key}` 已扫不到（可收紧）")

    # ── D1：中文宽度写法（硬）──────────────────────────────────────────────────
    b_d1 = base.get("D_width") or {}
    for rel in sorted(set(facts["D1"]) - set(b_d1)):
        fails.append(f"D1 {rel} 有 {facts['D1'][rel]} 处中文宽度写法（未被登记）"
                     f" —— 改用 scripts/v2/宽度.py 的 ljust/rjust/center/pad")
    for rel in sorted(set(facts["D1"]) & set(b_d1)):
        cur, cap = facts["D1"][rel], int(b_d1[rel])
        if cur > cap:
            fails.append(f"D1 {rel} 中文宽度写法 {cur} 处 > 登记 {cap} 处"
                         f"（新增即红；正解 = 宽度.py）")
        elif cur < cap:
            warns.append(f"D1 {rel} 中文宽度写法 {cur} 处 < 登记 {cap} 处（可收紧）")
    for rel in sorted(set(b_d1) - set(facts["D1"])):
        warns.append(f"D1 基线登记 {rel} 已扫不到（可收紧）")

    # ── D2：宽口径（只报）──────────────────────────────────────────────────────
    b_d2 = base.get("D2_width_loose") or {}
    grew = [(rel, facts["D2"][rel], int(b_d2.get(rel, 0)))
            for rel in facts["D2"] if facts["D2"][rel] > int(b_d2.get(rel, 0))]
    if grew:
        grew.sort(key=lambda t: -(t[1] - t[2]))
        warns.append(
            f"D2 （只报，不判红）{len(grew)} 个文件的中文+数字格式宽口径计数增长，"
            f"Top：{[(r, n, c) for r, n, c in grew[:5]]}")

    # ── E：人读分支另算一遍数据（硬约束一；AST 口径，基线默认空）────────────────
    b_e = base.get("E_human_recompute") or {}
    for rel in sorted(facts.get("E") or {}):
        hits = facts["E"][rel]
        if rel not in b_e:
            fails.append(
                f"E {rel} 的人读分支（`else`）里跑了机器分支没有的取证调用 {sum(h[1] for h in hits)} 个"
                f"（行 {[h[0] for h in hits][:5]}）—— 人读必须消费机器接口同一份 data，不许自己查一遍"
                f"（硬约束一）；存量确需保留的在基线 `E_human_recompute` 登记理由")
    for rel in sorted(set(b_e) - set(facts.get("E") or {})):
        warns.append(f"E 基线登记 {rel} 已扫不到（可收紧）")

    # ── F：质检目录索引与目录一致（DEF-20261110-54）────────────────────────────
    f_idx = facts.get("F") or {}
    if f_idx.get("absent"):
        fails.append(f"F 缺 {INDEX_REL}（115 个 py 平铺在一个目录里 = 找不到东西）"
                     f" —— 生成：%PY% scripts\\v2\\质检\\分层体检.py --write-index")
    else:
        if f_idx.get("missing"):
            fails.append(
                f"F {INDEX_REL} 漏列目录里的 {len(f_idx['missing'])} 个 py（目录变了索引没重跑）："
                + "、".join(f_idx["missing"][:8])
                + " —— 重跑 `--write-index`")
        if f_idx.get("extra"):
            fails.append(
                f"F {INDEX_REL} 列了 {len(f_idx['extra'])} 个已不存在的 py（陈旧索引）："
                + "、".join(f_idx["extra"][:8]) + " —— 重跑 `--write-index`")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "counts": {k: len(v) for k, v in facts.items()},
            "deltas": {"new_py": len(new_py), "new_emit": len(set(facts['C']) - set(b_c)),
                       "d1_growth": sum(1 for r in set(facts["D1"]) & set(b_d1)
                                        if facts["D1"][r] > int(b_d1[r]))}}


# ── 自检：四项都必须能红 ──────────────────────────────────────────────────────
def _self_test() -> int:
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    base = {
        "A_files": {"scripts/v2/lakedb.py": "根"},
        "B_fin_names": {"scripts/v2/财务规则.py": 9},
        "C_emit": {EMIT_CANON: "正本"},
        "C_emit_apps": {"apps/live/cli.py::_emit": "薄包装"},
        "D_width": {"scripts/v2/质检/跨域写登记.py": 6},
        "D2_width_loose": {},
        "E_human_recompute": {"scripts/v2/落地/历史遗留.py": [[12, 1, "args.json"]]},
    }
    clean = {"A": {"scripts/v2/lakedb.py": "根"}, "B": {"scripts/v2/财务规则.py": 9},
             "C": {EMIT_CANON: ""}, "D1": {"scripts/v2/质检/跨域写登记.py": 6}, "D2": {},
             "C_apps": {"apps/live/cli.py::_emit": "薄包装"},
             "E": {"scripts/v2/落地/历史遗留.py": [(12, 1, "args.json")]}}

    j = judge(clean, base)
    chk("① 干净基线（含 E 已登记）⇒ PASS", j["verdict"] == "PASS", j["verdict"])

    j = judge({**clean, "A": {**clean["A"], "scripts/v2/质检/新判据.py": "测试与质检"}}, base)
    chk("②a 新增 py 已落允许子目录但未登记 ⇒ FAIL（棘轮要求登记，不允许静默长）",
        j["verdict"] == "FAIL" and any("新增 py 未登记" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "A": {**clean["A"], "scripts/v2/新模块.py": "根"}}, base)
    chk("②b 根目录新增 py ⇒ FAIL（根不收新 py）",
        j["verdict"] == "FAIL" and any("根目录新增 py" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean,
               "A": {**clean["A"], "scripts/v2/落地/筹码分布.py": "拉取"},
               "A_compute": {"scripts/v2/落地/筹码分布.py": 5}}, base)
    chk("②d 新增 py 里带计算逻辑 ⇒ A2 单独判红（该进 Rust）",
        j["verdict"] == "FAIL" and any("A2" in f and "计算逻辑" in f for f in j["fails"]),
        j["fails"][:2])

    j = judge({**clean,
               "A": {**clean["A"], "scripts/v2/落地/拉取.py": "拉取"},
               "A_compute": {"scripts/v2/落地/拉取.py": 0}}, base)
    chk("②e 新增 py 但无计算特征 ⇒ 只按「未登记」判红，不报 A2",
        j["verdict"] == "FAIL" and not any("A2" in f for f in j["fails"]), j["fails"][:2])

    j = judge({**clean, "A": {}}, base)
    chk("②c py 消失 ⇒ WARN（棘轮可收紧，不判红）",
        j["verdict"] == "WARN" and any("已不存在" in w for w in j["warns"]), j["warns"][:1])

    j = judge({**clean, "B": {**clean["B"], "scripts/v2/落地/新落地.py": 7}}, base)
    chk("③a 又抄一份九表清单（未登记）⇒ FAIL",
        j["verdict"] == "FAIL" and any("又抄了一份九表清单" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "B": {"scripts/v2/财务规则.py": 9}}, base)
    chk("③b 正本自己命中不算违规（它在基线里）", j["verdict"] == "PASS", j["verdict"])

    j = judge({**clean, "B": {"scripts/v2/财务规则.py": 6}}, base)
    chk("③c 命中数变少 ⇒ WARN（可收紧）",
        j["verdict"] == "WARN" and any("可收紧" in w for w in j["warns"]), j["warns"][:1])

    j = judge({**clean, "C": {**clean["C"], "scripts/v2/落地/新落地.py::emit_json": ""}}, base)
    chk("④a 新增私有 envelope ⇒ FAIL",
        j["verdict"] == "FAIL" and any("新增私有 envelope" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "C": {}}, base)
    chk("④b 正本消失 ⇒ FAIL（比「多了一份」更严重）",
        j["verdict"] == "FAIL" and any("正本" in f and "不见" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "D1": {"scripts/v2/质检/跨域写登记.py": 7}}, base)
    chk("⑤a 中文宽度写法增长 ⇒ FAIL",
        j["verdict"] == "FAIL" and any("> 登记" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "D1": {**clean["D1"], "scripts/v2/落地/新落地.py": 1}}, base)
    chk("⑤b 未登记文件出现中文宽度写法 ⇒ FAIL",
        j["verdict"] == "FAIL" and any("未被登记" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "D2": {"scripts/v2/质检/x.py": 9}}, base)
    chk("⑤c D2 宽口径增长只 WARN（不产生假红）",
        j["verdict"] == "WARN" and any("D2" in w for w in j["warns"]), j["warns"][:1])

    j = judge({**clean, "E": {**clean["E"], "scripts/v2/落地/新落地.py": [(7, 2, "args.json")]}}, base)
    chk("⑥a 基线外的人读分支另算数据 ⇒ FAIL",
        j["verdict"] == "FAIL" and any("人读分支" in f and "取证调用" in f for f in j["fails"]),
        j["fails"][:1])

    j = judge({**clean, "E": {}}, base)
    chk("⑥b E 基线登记已扫不到 ⇒ WARN（可收紧，不判红）",
        j["verdict"] == "WARN" and any("E 基线登记" in w for w in j["warns"]), j["warns"][:1])

    # 规则自身的真假两向（防止 AST/正则口径写反）
    chk("⑦a `f\"{'域':<14}\"` 命中 D1",
        len(_width_misalign_hits("print(f\"{'域':<14}\")\n")) == 1,
        _width_misalign_hits("print(f\"{'域':<14}\")\n"))
    chk("⑦b 数字列 `f\"{n:>6}\"` **不**命中 D1（避免误伤）",
        _width_misalign_hits('print(f"{n:>6}")\n') == [])
    chk("⑦c dict 字面量 `{\"买入\": 1}` **不**命中 D1（旧正则正是栽在这里）",
        _width_misalign_hits('D = {"买入": 1, "减持": 0}\n') == []
        and bool(RE_WIDTH_LITERAL.search('D = {"买入": 1}')))
    chk("⑦d ASCII 列的 `.ljust` 不算、中文字面量的 `.ljust` 才算",
        _width_misalign_hits('print("--json".ljust(14))\n') == []
        and len(_width_misalign_hits('print("中文".ljust(10))\n')) == 1)
    chk("⑦g 私有 emit 的正则认 `_emit`/`emit_json`/`emit_verdict`",
        all(RE_EMIT_DEF.search(f"def {n}(ok, data):")
            for n in ("_emit", "emit_json", "emit_verdict", "emit")))

    _ok_src = ("def main():\n"
               "    args = parse()\n"
               "    res = run_batch()\n"
               "    if args.json:\n"
               "        print(json.dumps({'data': res}))\n"
               "    else:\n"
               "        print_table(res)\n")
    _bad_src = ("def main():\n"
                "    if '--json' in sys.argv:\n"
                "        print(json.dumps({'data': 1}))\n"
                "    else:\n"
                "        con = duckdb.connect()\n"
                "        rows = con.execute('select 1').fetchall()\n"
                "        print_table(rows)\n")
    chk("⑦e 正解「先算一次再按 --json 选打印」⇒ E 不误伤（旧 3000 字符窗口会误报）",
        _human_branch_recompute(_ok_src) == [], _human_branch_recompute(_ok_src))
    _hits = _human_branch_recompute(_bad_src)
    chk("⑦f 人读分支自己 connect/execute/fetchall ⇒ E 命中",
        bool(_hits) and _hits[0][1] >= 3, _hits)

    # F：索引 ↔ 目录一致性（真读本目录，不喂合成数据 —— 这项判的就是"实物对不对"）
    _idx = index_facts()
    chk("⑧a 真实索引与本目录 py 集合一致（不一致就重跑 --write-index）",
        not _idx["missing"] and not _idx["extra"],
        f"missing={_idx['missing'][:3]} extra={_idx['extra'][:3]}")
    j = judge({**clean, "F": {"missing": ["新判据.py"], "extra": [], "n_dir": 2,
                              "n_listed": 1, "absent": False}}, base)
    chk("⑧b 索引漏列目录里的 py ⇒ FAIL", j["verdict"] == "FAIL"
        and any("漏列" in f for f in j["fails"]), j["fails"][:1])
    j = judge({**clean, "F": {"missing": [], "extra": ["已删的.py"], "n_dir": 1,
                              "n_listed": 2, "absent": False}}, base)
    chk("⑧c 索引列了已不存在的 py ⇒ FAIL（陈旧索引）", j["verdict"] == "FAIL"
        and any("已不存在" in f for f in j["fails"]), j["fails"][:1])
    j = judge({**clean, "F": {"missing": [], "extra": [], "absent": True}}, base)
    chk("⑧d 索引文件缺失 ⇒ FAIL（并给出生成命令）", j["verdict"] == "FAIL"
        and any("--write-index" in f for f in j["fails"]), j["fails"][:1])

    j = judge({**clean, "C_apps": {**clean["C_apps"], "apps/live_crypto/monitor.py::_emit": ""}},
              base)
    chk("⑨a apps 新增私有 envelope ⇒ FAIL", j["verdict"] == "FAIL"
        and any("C2" in f for f in j["fails"]), j["fails"][:1])
    j = judge({**clean, "C_apps": {"apps/live/cli.py::_emit": "薄包装"}}, base)
    chk("⑨b apps 已登记（薄包装+理由）⇒ 不判红", j["verdict"] == "PASS", j["fails"][:1])

    ok = all(c[1] for c in checks)
    for name, o, d in checks:
        print(f"  {'✓' if o else '✗'} {name}" + ("" if o else f"  ← {d}"))
    print(f"[{COMMAND}] 自检 {sum(1 for c in checks if c[1])}/{len(checks)} "
          + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


# ── 主程序 ────────────────────────────────────────────────────────────────────
def _load_base(strict: bool = True) -> dict:
    """读基线。`strict=False`（重铸路径）时容忍空文件/坏 JSON —— 否则一旦出现过空文件
    就再也 dump 不出来（2026-11-18 实测：空文件让 `--dump-baseline` 自己也 fail-closed）。"""
    try:
        raw = BASELINE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    if not raw.strip():
        if strict:
            raise SystemExit(f"基线 {BASELINE_FILE.name} 是空文件（fail-closed）："
                             f"重铸用 --dump-baseline > 该文件")
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:                                     # noqa: BLE001
        if not strict:
            return {}
        raise SystemExit(f"基线 {BASELINE_FILE.name} 解析失败（fail-closed）：{e}")


def _dump(facts: dict) -> str:
    """机械重铸基线（人读 diff 后再落盘；**不改**任何被扫文件）。

    ⚠️ 重铸会**机械接纳**当前所有 py（含别人刚加、还没写理由的）—— 所以对新出现的文件
    往 stderr 打一行公告：重铸 ≠ 批准，理由要人补进 JSON（默认写的是角色名）。
    """
    old = _load_base(strict=False)
    old_c = old.get("C_emit") or {}
    old_ca = old.get("C_emit_apps") or {}
    new_a = sorted(set(facts["A"]) - set(old.get("A_files") or {}))
    new_c = sorted(set(facts["C"]) - set(old_c))
    new_ca = sorted(set(facts.get("C_apps") or {}) - set(old_ca))
    new_b = sorted(set(facts["B"]) - set(old.get("B_fin_names") or {}))
    for tag, items in (("A 新增 py", new_a), ("C 新增私有 envelope", new_c),
                       ("C2 新增 apps 私有 envelope", new_ca),
                       ("B 新增九表清单副本", new_b)):
        if items:
            print(f"⚠ 重铸将登记 {tag} {len(items)} 个（重铸≠批准，请在 JSON 里补理由）：",
                  file=sys.stderr)
            for it in items[:20]:
                print(f"    - {it}", file=sys.stderr)
    out = {
        "version": 1,
        "updated": "见 git log",
        "说明": ("本文件是「分层体检」的棘轮基线：逐条登记存量，只许减、新增即红。"
                 "重铸：%PY% scripts\\v2\\质检\\分层体检.py --dump-baseline > 本文件（**先 diff 再加**）。"),
        "A_files": {rel: (str((old.get("A_files") or {}).get(rel) or role))
                    for rel, role in sorted(facts["A"].items())},
        "B_fin_names": dict(sorted(facts["B"].items())),
        "C_emit": {k: (old_c.get(k) or "存量（理由待补）")
                   for k in sorted(facts["C"])},
        "C_emit_apps": {k: (str(old_ca.get(k) or "存量（理由待补）"))
                        for k in sorted(facts.get("C_apps") or {})},
        "D_width": dict(sorted(facts["D1"].items())),
        "D2_width_loose": dict(sorted(facts["D2"].items())),
        "E_human_recompute": {k: [list(map(str, h)) for h in v]
                              for k, v in sorted((facts.get("E") or {}).items())},
    }
    return json.dumps(out, ensure_ascii=False, indent=1) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：结构类判据的棘轮集合")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（五项都能红）")
    ap.add_argument("--dump-baseline", action="store_true", help="打印重铸后的基线 JSON")
    ap.add_argument("--write-index", action="store_true",
                    help=f"重写 {INDEX_REL}（质检目录分簇索引；机械生成，别手改）")
    a = ap.parse_args(argv)

    if a.self_test:
        return _self_test()

    if a.write_index:
        INDEX_FILE.write_text(build_index(), encoding="utf-8", newline="\n")
        print(f"写出 {INDEX_FILE}（{len(INDEX_FILE.read_text(encoding='utf-8').splitlines())} 行）")
        return 0

    facts = scan()
    if a.dump_baseline:
        sys.stdout.write(_dump(facts))
        return 0

    base = _load_base()
    if not base:
        raise SystemExit(f"缺基线 {BASELINE_FILE} —— 先跑 --dump-baseline > 该文件（fail-closed）")
    res = judge(facts, base)

    if a.json:
        # envelope 走**正本** `_cli.emit_envelope`（2026-11-19：本脚本原先手拼，被门禁
        # 「跨域写登记」D3 判"基线外新增私有副本"——判据自己不能破自己守的规矩）
        emit_envelope(COMMAND, res["verdict"] != "FAIL",
                      data={"verdict": res["verdict"], "fails": res["fails"],
                            "warns": res["warns"], "counts": res["counts"],
                            "deltas": res["deltas"]},
                      code="fail" if res["verdict"] == "FAIL" else "ok",
                      msg=f"{res['verdict']}：{len(res['fails'])} 红 / {len(res['warns'])} 告警")
    else:
        print(f"[{COMMAND}] 扫 {SCAN_ROOT}："
              f"py={facts['A'] and len(facts['A'])}"
              f" · 九表清单={len(facts['B'])}"
              f" · 私有 envelope={len(facts['C'])}"
              f" · 中文宽度(D1)={sum(facts['D1'].values())} 处/{len(facts['D1'])} 文件"
              f" · 宽口径(D2)={sum(facts['D2'].values())} 处"
              f" · 人读另算数据(E)={len(facts.get('E') or {})} 文件"
              f" · apps envelope(C2)={len(facts.get('C_apps') or {})}"
              f" · 质检索引(F)={'缺' if (facts.get('F') or {}).get('absent') else '在'}")
        for f in res["fails"][:12]:
            print(f"  ✗ {f}")
        if len(res["fails"]) > 12:
            print(f"  ✗ … 另有 {len(res['fails']) - 12} 条（--json 看全）")
        for w in res["warns"][:8]:
            print(f"  ⚠ {w}")
        print(f"  判定：{res['verdict']}")
    return 1 if res["verdict"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
