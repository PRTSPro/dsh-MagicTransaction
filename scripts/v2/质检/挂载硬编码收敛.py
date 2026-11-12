# -*- coding: utf-8 -*-
r"""挂载硬编码收敛 —— 门禁域「挂载硬编码收敛」/「挂载硬编码收敛（自检）」

（2026-10-18 由架构审查草案 `工作区\架构审查_20261018\队友产出\硬编码挂载收敛判据_草案.py`
 正式化：判据逻辑与草案逐位一致，只改名 + 补 docstring / 联动段 / 退出码说明。
 ⚠️ **脚本名与门禁域名 = 「挂载硬编码收敛」**；草案正文里的「硬编码挂载收敛判据」是同一个东西。）

它回答一个问题
================
「有没有人**又**把统一挂载层绕过去了？」

现状（`scripts\v2\质检\健康检查.py:213-230`）已经有这条判据，但有两个已知漏洞：
  ① `:227 if _hard > 15` —— **基线 = 当前值** ⇒ 一处新增 + 一处消失 = 净 0，**今天不会红**；
  ② `:216-217` 只 `rglob(R"E:\A-data\scripts\v2")` 且 `:224` 只认 `ducklake/catalog.db`（biz）
     ⇒ **apps 侧 4 处完全看不见**，其余 9 个 lake（`ducklake_idx` 等）也不计。

本判据把这三件事一起修掉（**比现状严**，不是放宽）
==================================================
  · **条目级白名单**：条目 = `相对路径 + 该行规范化代码的 sha256[:12] + 命中的路径字面量`；
  · **全仓覆盖**：`scripts\` + `apps\`（跳过 `__pycache__`/`fixtures`/`target` 等非在役目录）；
  · **任意域**：正则 `[A-Za-z]:[\\/]A-data[\\/](ducklake\w*)` —— biz/fin/idx/pools/ind/crypto/
    ann/rep/fut/bt **一个不漏**，也覆盖 `ducklake_*/data`；
  · **新增即红**（含"净 0"：新增一处 + 消失一处 ⇒ 仍红 —— 漏洞①的正身）；
  · **条目消失只 WARN** 并显式提示「收紧白名单」（把修复变成一次可看见的动作，而不是静默）；
  · **解析失败 / 根目录缺失 / 白名单非法 ⇒ FAIL**（不许 WARN，"解析不了"不等于"干净"）；
  · **注释与 docstring 里的讲解串不误报**：只用 AST 常量判，注释根本不进 AST；
    docstring 节点按身份排除（`路径.py:10` 与 `lakedb.py:7-16` 的文档表格就在这个豁免面上）。

为什么这类站点值得一条判据
==========================
盘符写死的第二真相在迁移/换盘时会**静默读错库**：`健康检查.py:224` 的计数说明当时有 15 处，
而 `落地\分钟腾讯日更.py:320-322` 留着上一个人的实测记录「计数 15→16 ⇒ 门禁红，当场改回」
—— 也就是说，这条规矩**只有靠人记得**才守得住。本判据把它变成机器事实。

判据联动（门禁域「挂载硬编码收敛」/「挂载硬编码收敛（自检）」，2026-10-18 接入）
==================================================================================
- **主检查**：`门禁.py::GATES` 的「挂载硬编码收敛」行（`--check`，短输出，rc 0/1）；实测约 4s。
- **自检**：同一脚本的「挂载硬编码收敛（自检）」行（`--self-test`，**11 例**负例/反向控制，
  全部在系统临时目录造副本后真跑）；实测约 1s。
  ⚠️ 为什么门禁里**必须两行**（主检查 + 自检）：`门禁可信度.py` 的 **G2 空转档**判据 ——
     同一脚本在 GATES 里**只**以 `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是
     『数据对不对』」；反之，只跑真判据而自检从不执行，就是本仓栽过四次的
     「判据事实上从不执行」（原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。

- 与本域的**前身**关系：`scripts\v2\质检\健康检查.py:213-230` 的弱重复判据（基线=当前值、
  只扫 `scripts\v2`、只认 biz）本判据**不修改它**（退役与否见任务报告的建议，
  由老板/Lead 拍板）—— 两条并存期间，新出现的硬编码挂载**两条都会响**（方向一致，不是放宽）。
- 存量 40 条走**条目级白名单**（相对路径 + 行内容 sha256[:12] + 命中的掩码字面量）：
  存量站点**只报数不判红**；**新增即红**（含"净 0"与"同文件另一行再抄一遍"）；
  条目消失 ⇒ WARN 提示收紧白名单（跑 `--dump-whitelist` 重铸）。

用法
=====
    python 硬编码挂载收敛判据.py                 # 人读报告（rc: 0 通过/收紧提示 · 1 红 · 2 参数错）
    python 硬编码挂载收敛判据.py --check         # 只打结论（门禁用，输出短）
    python 硬编码挂载收敛判据.py --json          # envelope schema=1（ASCII 转义，照 CLI 规范 §1）
    python 硬编码挂载收敛判据.py --self-test     # 判据自证：9 例负例，全部在临时目录里真跑
    python 硬编码挂载收敛判据.py --dump-whitelist  # 机械生成 BASELINE 文本（收敛后重铸基线用）
    python 硬编码挂载收敛判据.py --root DIR      # 换扫描根（演练/自检用）
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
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

    与 `scripts\\v2\\路径.py:51-56` 同款原则（"推导而非字面量"）：本判据从 `工作区\\…\\队友产出\\`
    拷到 `scripts\\v2\\质检\\` 之后，推导值自动跟着走；真写死盘符的只有逃生门环境变量。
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

COMMAND = "挂载硬编码收敛"
SCAN_DIRS: tuple[str, ...] = ("scripts", "apps")
SKIP_DIRS = {"__pycache__", ".git", "target", "node_modules", "fixtures", ".venv", ".mypy_cache",
             # `apps/sim_train/` 是**独立本地仓**（主仓不 track、永不推送，见 AGENTS.md「Git 与远端边界」），
             # 它的 DSN 写死属该仓自身债务，不能算进主仓站点数（2026-11-12 门禁 [61]：
             # 4 处 new 全在 apps/sim_train/config.py + tests/smoke_test.py）。跳过 ≠ 放过：
             # `skipped_py()` 会把跳过的文件数照旧打出来（盲区可见）。
             "sim_train"}

#: 盘符写死的 lake 路径（catalog 与 data 都算）。**任意域**：ducklake / ducklake_idx / …
LAKE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]A-data[\\/](ducklake\w*)", re.I)

#: 判定为"挂载站点"（而不是普通路径引用）的形态特征
ATTACH_MARKERS = ("ATTACH", "ducklake:sqlite:")

# --------------------------------------------------------------------------------------------
# 白名单（BASELINE）= **当前实测存量**，条目级。
#   条目字段：
#     file  仓库相对路径（posix 风格）
#     sha   该物理行**规范化后的代码**的 sha256 前 12 位（`_norm()`：折叠空白 + 去首尾）
#           —— 用内容哈希而不是行号：**行号会随编辑漂移，内容不会**
#     lit   该行命中的路径字面量（便于人读与"同一文件同一路径"的漂移识别）
#     kind  `attach`（ATTACH/ducklake:sqlite: 形态）| `path`（其余绝对路径引用）
#     note  为什么它还在（收敛后这里应当逐条清空）
#
# ⚠️ 白名单**只许减少**：`--dump-whitelist` 机械重铸，不手改条目内容。
# --------------------------------------------------------------------------------------------
BASELINE: list[dict] = [
    {
        "file": "apps/strategy/reports.py",
        "sha": "101e6eef1bdf",
        "lit": "ducklake_idx",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_ashare_costs.py",
        "sha": "f69e28b7daa2",
        "lit": "<DRV>/A-data/ducklake/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_ashare_xcheck.py",
        "sha": "f69e28b7daa2",
        "lit": "<DRV>/A-data/ducklake/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_crypto.py",
        "sha": "daf421791385",
        "lit": "<DRV>/A-data/ducklake_crypto_v2/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_crypto_manage.py",
        "sha": "daf421791385",
        "lit": "<DRV>/A-data/ducklake_crypto_v2/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_crypto_xcheck.py",
        "sha": "68b5ea7a3979",
        "lit": "<DRV>/A-data/ducklake_crypto_v2/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_fut.py",
        "sha": "2c483868d976",
        "lit": "<DRV>/A-data/ducklake_fut/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "apps/strategy/tests/test_universe_crypto_symbols.py",
        "sha": "daf421791385",
        "lit": "<DRV>/A-data/ducklake_crypto_v2/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "scripts/v2/落地/财务时点事件落地.py",
        "sha": "00629d186d18",
        "lit": "<DRV>/A-data/ducklake/catalog.db",
        "kind": "path",
        "note": ""
    },
    {
        "file": "scripts/v2/落地/财务时点事件落地.py",
        "sha": "a6a75e88268c",
        "lit": "<DRV>/A-data/ducklake/data",
        "kind": "path",
        "note": ""
    },
    {
        "file": "scripts/v2/质检/健康检查.py",
        "sha": "4b8658042874",
        "lit": "<DRV>/A-data/ducklake/catalog.db",
        "kind": "path",
        "note": "搜索针（顺着它数全仓硬编码），非挂载；字面量故意拆开避免自计数"
    },
    {
        "file": "scripts/v2/质检/lake元数据体检.py",
        "sha": "b5ef0b14d39b",
        "lit": "<DRV>/A-data/ducklake_idx/data",
        "kind": "path",
        "note": "自检夹具（`_OLD_DRV=\"F:/\"` 假旧盘，验第 ③ 例），不是真实挂载"
    },
    {
        "file": "scripts/v2/质检/性能验收.py",
        "sha": "b24752849946",
        "lit": "ducklake",
        "kind": "path",
        "note": ""
    },
    {
        "file": "scripts/v2/质检/新池脚手架.py",
        "sha": "3b241af8e6d2",
        "lit": "ducklake_pools",
        "kind": "path",
        "note": ""
    }
]



# ---------------------------------------------------------------- 扫描
def sha12(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def norm(line: str) -> str:
    """规范化一行代码：折叠所有空白 + 去首尾 ⇒ 对重排版健壮，对语义改动敏感。"""
    return re.sub(r"\s+", " ", line.strip())


def mask(p: str) -> str:
    r"""盘符 → `<DRV>`（**判据文件自己不带完整硬编码字面量**，见"自计数陷阱"）。

    `健康检查.py:223` 有一段先例注释：「模式串故意拆开拼：否则本文件自己会被计成一处硬编码」。
    本判据把这条经验制度化：站点与白名单**都存掩码后的形态**（`<DRV>/A-data/ducklake_ann/catalog.db`），
    于是判据源码里不存在任何能匹配 `[A-Za-z]:[\\/]A-data[\\/]ducklake\w*` 的字面量
    ⇒ 判据扫自己时命中 0（自检第 ⑪ 例断言这一点）。
    副作用是"换盘"不再需要重铸白名单 —— 对一个"防盘符写死"的判据来说这是对的方向。
    """
    return re.sub(r"^[A-Za-z]:", "<DRV>", p)


def docstring_nodes(tree: ast.AST) -> set[int]:
    """所有 docstring 常量的 id 集合（按节点身份排除，而不是按行号猜）。"""
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if not body:
                continue
            first = body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                out.add(id(first.value))
    return out


def _const_str(node, env: dict | None = None) -> str | None:
    """把**纯常量**表达式折叠成一个字面量（含同作用域的字面量变量）。

    🔴 2026-11-12（`DEF-20261112-14` P2）：`LAKE_PATH_RE` 只认"盘符+路径**连写**"，
    于是 `D, B = "E:", "/A-data/"; P = D + B + "ducklake_biz"` 这种**运行期拼接**
    完整逃逸 —— 本判据的自检夹具自己就是那么写的（`:454`），所以它既抓不到真硬编码，
    也永远发现不了自己漏了。

    支持：str 常量 / `+` 拼接 / 无占位符或占位符都能解析的 f-string / **已绑定的名字**。
    不支持（**不许猜**）：函数调用、属性、下标、跨作用域闭包、运行期读配置 ⇒ `None`。
    """
    env = env or {}
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _const_str(node.left, env)
        right = _const_str(node.right, env)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.FormattedValue):
                if v.format_spec is not None or v.conversion != -1:
                    return None
                inner = _const_str(v.value, env)
                if inner is None:
                    return None
                parts.append(inner)
                continue
            got = _const_str(v, env)
            if got is None:
                return None
            parts.append(got)
        return "".join(parts)
    return None


#: 字面量绑定收敛的轮数（`P = D + B + X` 这类链只隔一两层；不做无界迭代）。
_FOLD_ROUNDS = 4


def _bind(target, value, env: dict) -> bool:
    """把字面量绑定写进 `env`；返回是否有变化（供多轮收敛）。"""
    changed = False
    if isinstance(target, ast.Name):
        s = _const_str(value, env)
        if s is not None and env.get(target.id) != s:
            env[target.id] = s
            changed = True
    elif (isinstance(target, (ast.Tuple, ast.List))
          and isinstance(value, (ast.Tuple, ast.List))
          and len(target.elts) == len(value.elts)):
        for t, v in zip(target.elts, value.elts):
            changed |= _bind(t, v, env)
    return changed


def _bind_scope(body, env: dict) -> None:
    """收集**本作用域**的字面量绑定（只认 `Name = 纯常量` / 同长元组解包，多轮收敛）。

    ⚠️ 只看作用域顶层的语句（不进 `if`/`try`/`for` 里的赋值）——保守：
    宁可漏，也不许把"条件分支里才成立的值"当成常量。
    """
    for _ in range(_FOLD_ROUNDS):
        changed = False
        for st in body:
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    changed |= _bind(t, st.value, env)
            elif isinstance(st, ast.AnnAssign) and st.value is not None:
                changed |= _bind(st.target, st.value, env)
        if not changed:
            return


def _sites_in_expr(node, env: dict, out: list) -> None:
    """表达式内找"折叠后含完整 lake 路径"的**最大**子表达式（命中即不再下钻）。

    "命中即停"是为了避免同一处报两条（`"E:/A-data/ducklake_biz" + "/catalog.db"`
    在旧实现里只报前缀那条；现在报完整的那条，更接近"人眼看到的硬编码"）。
    """
    if isinstance(node, (ast.Constant, ast.BinOp, ast.JoinedStr)):
        folded = _const_str(node, env)
        if folded is not None and LAKE_PATH_RE.search(folded):
            out.append((node, folded))
            return
    for child in ast.iter_child_nodes(node):
        _sites_in_expr(child, env, out)


def _scan_scope(body, env: dict, out: list) -> None:
    _bind_scope(body, env)
    for st in body:
        _scan_node(st, env, out)


def _scan_node(node, env: dict, out: list) -> None:
    """按**作用域**遍历：嵌套函数/类用**全新的 env**（它们的闭包/外层名字不传播）。

    为什么不做跨作用域传播：自检第 ⑪ 例要求"判据源码扫自己必须 0 命中"，而它的夹具
    正是用嵌套函数 `L()` 读外层 `D`/`B` 拼出来的；一旦传播，判据就会把自己判成站点，
    于是"自计数守卫"退化成"把真站点也放过"。跨作用域的碎片在 `fragments` 里**显式可见**。
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _scan_scope(node.body, {}, out)
        for sub in list(node.decorator_list) + [node.args]:
            _scan_node(sub, env, out)
        if node.returns is not None:
            _scan_node(node.returns, env, out)
        return
    if isinstance(node, ast.ClassDef):
        _scan_scope(node.body, {}, out)
        for sub in list(node.decorator_list) + list(node.bases) + [k.value for k in node.keywords]:
            _scan_node(sub, env, out)
        return
    if isinstance(node, ast.Lambda):
        _scan_node(node.args, env, out)
        _scan_node(node.body, env, out)
        return
    if isinstance(node, ast.expr):
        _sites_in_expr(node, env, out)
        return
    for child in ast.iter_child_nodes(node):
        _scan_node(child, env, out)


#: "路径碎片"：单独的**盘符+分隔符**（`E:/`）或单独的 **A-data 根**（`/A-data/`）——
#: 单独看**不构成**完整 lake 路径，但一旦与 `ducklake_*` 在别处（跨作用域/运行期）拼起来
#: 就是硬编码。判据不做跨作用域传播 ⇒ 这些位置必须**可见**（登记，不判红）。
#: ⚠️ 只收"带分隔符"的形态：`"E:"` 当容器 tag 前缀（`x:`）、`"a-data"` 当字符串特征，
#:    实测都是噪音（21 处里 15 处是这种），收进来只会把真站点淹掉。
_FRAG_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]$")
_FRAG_ROOT_RE = re.compile(r"^/?A-data/$", re.I)


def path_fragments(root: Path = ROOT) -> list[dict]:
    """盘符/根被拆成独立常量出现的位置（**静态判不出的显式登记**）。"""
    out: list[dict] = []
    for p in iter_py_files(root):
        rel = p.relative_to(root).as_posix()
        try:
            src = p.read_text(encoding="utf-8-sig")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(src)
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue        # 解析失败由 scan() 判红，这里不重复报
        docs = docstring_nodes(tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs
                    and (_FRAG_DRIVE_RE.match(node.value.strip())
                         or _FRAG_ROOT_RE.match(node.value.strip()))):
                out.append({"file": rel, "line": getattr(node, "lineno", 0),
                            "text": node.value.strip()[:20]})
    out.sort(key=lambda s: (s["file"], s["line"]))
    return out


def iter_py_files(root: Path, dirs: tuple[str, ...] = SCAN_DIRS):
    for d in dirs:
        base = root / d
        if not base.is_dir():
            continue
        for dp, dn, fn in os.walk(base):
            dn[:] = [x for x in dn if x not in SKIP_DIRS]
            for f in fn:
                if f.endswith(".py"):
                    yield Path(dp) / f


def skipped_py(root: Path) -> dict[str, int]:
    """被 `SKIP_DIRS` 跳过的 .py 计数（**盲区必须可见**，不能静默少扫）。

    本仓实测被跳过的只有 `apps\\strategy\\tests\\fixtures\\*.py`（6 个策略**夹具**，
    实测不含任何 lake 路径）+ `scripts\\v2\\质检\\fixtures\\`（无 .py）。
    """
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


def scan(root: Path = ROOT) -> dict:
    """→ {sites, parse_fail, missing_roots, files}。

    `sites` 逐条 = 一个"绝对 lake 路径写死在代码里"的位置（同一行命中两个路径算两条）。
    """
    missing = [d for d in SCAN_DIRS if not (root / d).is_dir()]
    sites: list[dict] = []
    parse_fail: list[dict] = []
    files = 0
    for p in iter_py_files(root):
        files += 1
        rel = p.relative_to(root).as_posix()
        try:
            src = p.read_text(encoding="utf-8-sig")
            with warnings.catch_warnings():
                # 被扫文件里的无效转义（如 `\``、`\A`）会以 SyntaxWarning 喷到 stderr，
                # 把判据输出搅乱；那是**被扫文件**的噪音，不是判据的结论 ⇒ 解析期静音。
                warnings.simplefilter("ignore")
                tree = ast.parse(src)
        except (SyntaxError, UnicodeDecodeError, OSError) as e:  # 解析不了 ⇒ 不是"干净"
            parse_fail.append({"file": rel, "error": f"{type(e).__name__}: {e}"})
            continue
        lines = src.splitlines()
        docs = docstring_nodes(tree)
        # 🔴 2026-11-12（`DEF-20261112-14` P2）按**作用域**折叠：常量 / `+` 拼接 /
        #   可解析的 f-string / 同作用域字面量变量。旧实现直接 `ast.walk` 看 Constant
        #   ⇒ `D, B = "E:", "/A-data/"; P = D + B + "ducklake_biz"` 这种**拼接写法**
        #   完全逃逸（自检第 ⑫ 例就是它；修前实测 0 命中）。
        cand: list = []
        _scan_scope(tree.body, {}, cand)
        for node, folded in cand:
            if id(node) in docs:            # docstring 里的讲解/表格不算站点
                continue
            found = LAKE_PATH_RE.findall(folded)
            if not found:
                continue
            ln = getattr(node, "lineno", 0)
            endln = getattr(node, "end_lineno", ln) or ln
            # ⚠️ 哈希必须覆盖**整个字符串常量的行跨度**，不能只取 `lineno` 那一行：
            #    `con.execute("ATTACH '…catalog.db' "` + 续行的 `"AS bizck (DATA_PATH '…')"`
            #    是**隐式拼接的一个常量**，续行上的别名/DATA_PATH 改动若不在哈希里就永远判绿
            #    （自检第 ⑩ 例抓出来的第二个假绿洞）。行号位移不影响哈希（内容哈希），
            #    但"同一常量内任何一行被改写"会 ⇒ 必须重新签字。
            span = lines[ln - 1:endln] if 0 < ln <= len(lines) else []
            nline = norm(" ".join(span))
            is_attach = any(m in folded.upper() for m in
                            (m.upper() for m in ATTACH_MARKERS))
            for lit in sorted(set(found)):
                # 命中字面量的完整路径（用于人读与漂移识别）；**存掩码形态** `<DRV>/A-data/...`
                m = re.search(r"[A-Za-z]:[\\/]A-data[\\/]" + re.escape(lit) + r"[\\/][^\s'\"]*",
                              folded, re.I)
                sites.append({
                    "file": rel, "line": ln, "end_line": endln, "sha": sha12(nline),
                    "lit": mask((m.group(0) if m else lit).replace("\\", "/")),
                    "kind": "attach" if is_attach else "path",
                    "text": nline[:150],
                })
    sites.sort(key=lambda s: (s["file"], s["line"], s["lit"]))
    return {"sites": sites, "parse_fail": parse_fail, "missing_roots": missing, "files": files,
            "skipped": skipped_py(root),
            # 静态判不出的显式登记（盘符/根被拆成独立常量，跨作用域或运行期才拼起来）
            "fragments": path_fragments(root)}


# ---------------------------------------------------------------- 判定
def judge(res: dict, baseline) -> dict:
    """→ {bad_baseline, new, known, gone}。

    **判定口径（关键：任何内容变化都算 new ⇒ 红，宁可吵不许漏）**
      · known = `(file, sha, lit)` 三元组逐字命中白名单条目；
      · new   = 其余**全部**站点 ⇒ FAIL。**包括**"同一文件、同一路径字面量、但行内容变了"
        （重排版 / 改别名 / 改 DATA_PATH）—— 这是自检第 ② 例抓出来的**假绿洞**：
        原先把这种情形降级成 WARN，于是"在同一文件的另一行再抄一遍同样的 ATTACH"会被判绿。
      · gone  = 没被任何站点命中的白名单条目 ⇒ WARN + 提示收紧（**不判红**）。
      · `new` 里若某站点与某条 gone 条目同 `(file, lit)` ⇒ 附 `diag="疑似同一处被改写"`，
        **只影响措辞，不影响判决**（仍是 FAIL）：让人一眼看出"是改写还是新增"，但签字权仍在人手里。
    """
    if not isinstance(baseline, list) or not all(isinstance(e, dict) for e in baseline):
        return {"bad_baseline": True, "new": [], "known": [], "gone": []}

    by_key = {(e.get("file"), e.get("sha"), e.get("lit")): e for e in baseline}

    new, known = [], []
    seen_keys: set = set()
    for s in res["sites"]:
        k = (s["file"], s["sha"], s["lit"])
        if k in by_key:
            seen_keys.add(k)
            known.append(s)
        else:
            new.append(dict(s))
    gone = [e for e in baseline
            if (e.get("file"), e.get("sha"), e.get("lit")) not in seen_keys]
    gone_lit = {(e.get("file"), e.get("lit")) for e in gone}
    for s in new:
        if (s["file"], s["lit"]) in gone_lit:
            s["diag"] = "疑似同一处被改写（行内容变了）—— 复核后用 --dump-whitelist 重铸该条"
    return {"bad_baseline": False, "new": new, "known": known, "gone": gone}


def verdict_of(res: dict, j: dict) -> tuple[str, list[str], list[str]]:
    """→ (verdict, fails, warns)。FAIL 优先；WARN 不判红（与 run_all 口径一致）。"""
    fails, warns = [], []
    if res["missing_roots"]:
        fails.append(f"扫描根缺失（判据无法成立）：{res['missing_roots']}")
    if res["parse_fail"]:
        fails.append(f"解析失败 {len(res['parse_fail'])} 个文件 —— 解析不了 ≠ 干净（不许 WARN）")
    if j["bad_baseline"]:
        fails.append("白名单不合法（不是 list[dict]）—— 判据自身配置失败，不许降级为 WARN")
    for s in j["new"]:
        extra = f"  << {s['diag']}" if s.get("diag") else ""
        fails.append(f"新增硬编码挂载 {s['file']}:{s['line']} [{s['kind']}] {s['lit']}{extra}")
    if j["gone"]:
        warns.append(f"白名单条目消失 {len(j['gone'])} 条 ⇒ **请收紧白名单**"
                     f"（跑 --dump-whitelist 重铸；条目只许减少，不许留着挡新站点）")
        for e in j["gone"][:10]:
            warns.append(f"    · {e.get('file')} sha={e.get('sha')} {e.get('lit')}")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return verdict, fails, warns


# ---------------------------------------------------------------- 人读输出
def render(res: dict, j: dict, verdict: str, fails, warns) -> str:
    L = [f"[{COMMAND}] 全仓硬编码 lake 路径（scripts\\ + apps\\）",
         f"  扫描：{res['files']} 个 .py · 站点 {len(res['sites'])} 处"
         f"（attach {sum(1 for s in res['sites'] if s['kind'] == 'attach')} / "
         f"path {sum(1 for s in res['sites'] if s['kind'] == 'path')}）"
         f" · 白名单 {len(BASELINE)} 条 · 解析失败 {len(res['parse_fail'])}",
         f"  跳过（非在役：判据/测试夹具、构建产物）：{res.get('skipped') or '无'}",
         f"  判定：已登记 {len(j['known'])} · 新增 {len(j['new'])} · 条目消失 {len(j['gone'])}"]
    _frg = res.get("fragments") or []
    if _frg:
        L.append(f"  · 静态判不出 {len(_frg)} 处（盘符/根被拆成独立常量 —— 只做登记，不做跨作用域传播）：")
        for f in _frg[:15]:
            L.append(f"      {f['file']}:{f['line']}  {f['text']!r}")
        if len(_frg) > 15:
            L.append(f"      … 其余 {len(_frg) - 15} 处见 --json 的 data.fragments")
    if j["new"]:
        L.append("  ✗ 新增（= 绕过统一挂载层；新代码请用 `from lakedb import lake_attach`）：")
        for s in j["new"]:
            L.append(f"      {s['file']}:{s['line']} [{s['kind']}] {s['lit']}")
            if s.get("diag"):
                L.append(f"          ↳ {s['diag']}")
            L.append(f"          {s['text']}")
    if j["gone"]:
        L.append("  ! 白名单条目消失（WARN ⇒ 请收紧白名单）：")
        for e in j["gone"][:10]:
            L.append(f"      {e.get('file')} sha={e.get('sha')} {e.get('lit')}")
    if res["parse_fail"]:
        L.append("  ✗ 解析失败（判 FAIL，不许 WARN）：")
        for p in res["parse_fail"][:10]:
            L.append(f"      {p['file']}: {p['error']}")
    for f in fails:
        if "新增硬编码" not in f:
            L.append("  ✗ " + f)
    for w in warns:
        if not w.startswith("    ·"):
            L.append("  ! " + w)
    L.append(f"  结论：{verdict}")
    return "\n".join(L)


# ---------------------------------------------------------------- 自检（负例必红）
def _self_test() -> int:
    """夹具里的路径**按片段拼**（`D + B + "ducklake..."`），不写完整字面量 ——
    否则判据源码自己就带着 40 个"硬编码站点"，第 ⑪ 例会红（自计数陷阱，见 `mask()`）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    D, B = "E:", "/A-data/"          # ← 盘符与根分开：任何单条字面量都匹配不上判据自己的正则

    def L(lake: str = "") -> str:
        """`""` → E:/A-data/ducklake · `"ann"` → E:/A-data/ducklake_ann（运行时拼，不落字面量）。"""
        return D + B + ("ducklake" + ("_" + lake if lake else ""))

    def attach_block(lake: str = "", alias: str = "x") -> str:
        return ("def _bypass():\n"
                "    con.execute(\"ATTACH 'ducklake:sqlite:" + L(lake) + "/catalog.db' \"\n"
                "                \"AS " + alias + " (DATA_PATH '" + L(lake) + "/data', READ_ONLY)\")\n")

    A_NEW = attach_block("ann", "ann")
    SAME_LIT = "BY = \"ATTACH 'ducklake:sqlite:" + L() + "/catalog.db'\"\n"
    FA_SRC = ("import duckdb\n"
              "def u():\n"
              "    con = duckdb.connect()\n"
              "    con.execute(\"ATTACH 'ducklake:sqlite:" + L() + "/catalog.db' \"\n"
              "                \"AS bizck (DATA_PATH '" + L() + "/data', READ_ONLY)\")\n"
              "    return con\n")
    FB_SRC = "CA = '" + L("fin") + "/catalog.db'\n"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "scripts" / "v2" / "落地").mkdir(parents=True)
        (root / "apps" / "strategy").mkdir(parents=True)
        fa = root / "scripts" / "v2" / "落地" / "域A.py"
        fb = root / "apps" / "strategy" / "域B.py"
        fa.write_text(FA_SRC, encoding="utf-8")
        fb.write_text(FB_SRC, encoding="utf-8")

        base_scan = scan(root)
        base = [{"file": s["file"], "sha": s["sha"], "lit": s["lit"], "kind": s["kind"],
                 "note": "自检夹具"} for s in base_scan["sites"]]

        def run() -> tuple[dict, dict, str, list, list]:
            r = scan(root)
            jj = judge(r, base)
            v, f, w = verdict_of(r, jj)
            return r, jj, v, f, w

        # ① 干净基线 ⇒ 必绿（站点集合与白名单逐条对上）
        r, jj, v, f, w = run()
        chk("① 干净基线必绿（站点=白名单）", v == "PASS" and len(jj["known"]) == len(base),
            f"判读={v} known={len(jj['known'])}/{len(base)} sites={len(r['sites'])}"
            f" new={len(jj['new'])} gone={len(jj['gone'])}")

        # ② 新增一处 biz 硬编码（**同一文件另一行**再抄一遍同样的字面量）⇒ 必红
        #    ⚠️ 这一例是**判据自己的假绿洞**：首版把"同 file 同 lit 但行内容变了"降级成 WARN
        #       ⇒ 这种"复制粘贴"会被判绿。现在任何 sha 不匹配都算 new ⇒ 红。
        fa.write_text(FA_SRC + SAME_LIT, encoding="utf-8")
        r, jj, v, f, w = run()
        chk("② 同文件另一行再抄一遍同样的硬编码 ⇒ 必红（首版此处假绿）",
            v == "FAIL" and len(jj["new"]) == 1,
            f"判读={v} new={len(jj['new'])} gone={len(jj['gone'])}"
            f" diag={jj['new'][0].get('diag') if jj['new'] else ''}")
        fa.write_text(FA_SRC, encoding="utf-8")

        # ③ 新增一处**非 biz、在 apps 侧** ⇒ 必红（漏洞②的正身：现状判据两样都看不见）
        fb.write_text(FB_SRC + A_NEW, encoding="utf-8")
        r, jj, v, f, w = run()
        chk("③ 新增 apps 侧 + 非 biz 域（ducklake_ann）⇒ 必红",
            v == "FAIL" and len(jj["new"]) == 1 and jj["new"][0]["file"].startswith("apps/"),
            f"判读={v} new={[(s['file'], s['line'], s['lit']) for s in jj['new']]}")
        fb.write_text(FB_SRC, encoding="utf-8")

        # ④ 净 0（新增一处 + 删掉一处）⇒ **仍必红**（现状 `_hard > 15` 在这里会绿）
        fb.write_text(A_NEW, encoding="utf-8")      # 原来的 fin 那处被删掉
        r, jj, v, f, w = run()
        chk("④ 净 0（+1 新增 / −1 消失）⇒ 仍必红",
            v == "FAIL" and len(jj["new"]) == 1 and len(jj["gone"]) == 1,
            f"判读={v} new={len(jj['new'])} gone={len(jj['gone'])}")
        fb.write_text(FB_SRC, encoding="utf-8")

        # ⑤ 条目消失（只减不加）⇒ WARN + 提示收紧，**不判红**
        fb.write_text("CA = 'x'\n", encoding="utf-8")
        r, jj, v, f, w = run()
        chk("⑤ 条目消失 ⇒ WARN 且提示『收紧白名单』（不判红）",
            v == "WARN" and not f and any("收紧白名单" in x for x in w) and len(jj["gone"]) == 1,
            f"判读={v} warns={[x[:60] for x in w]}")
        fb.write_text(FB_SRC, encoding="utf-8")

        # ⑥ 注释 / docstring 里的讲解串 ⇒ **不得误报**（讲解串也按片段拼，避免自计数）
        fc = root / "scripts" / "v2" / "讲清楚.py"
        _sample = "con.execute(\"ATTACH 'ducklake:sqlite:" + L("idx") + "/catalog.db'\")"
        fc.write_text('r"""说明：\n    ' + L("idx") + '/catalog.db 这类写法\n    '
                      + _sample + '\n"""\n'
                      "# 反例：" + _sample + "\n"
                      "OK = 1\n", encoding="utf-8")
        r, jj, v, f, w = run()
        chk("⑥ 注释/docstring 讲解串不误报", v == "PASS" and len(r["sites"]) == len(base),
            f"判读={v} sites={len(r['sites'])} 期望={len(base)}")
        fc.unlink()

        # ⑦ 解析失败 ⇒ FAIL（不许 WARN）
        fd = root / "scripts" / "v2" / "坏文件.py"
        fd.write_text("def (\n", encoding="utf-8")
        r, jj, v, f, w = run()
        chk("⑦ 扫描文件语法坏 ⇒ FAIL（不许 WARN）", v == "FAIL" and bool(r["parse_fail"]),
            f"判读={v} parse_fail={len(r['parse_fail'])}")
        fd.unlink()

        # ⑧ 白名单非法（判据自身配置坏）⇒ FAIL
        r = scan(root)
        jj = judge(r, "不是 list")
        v, f, w = verdict_of(r, jj)
        chk("⑧ 白名单不合法 ⇒ FAIL（判据自身失败不降级）", v == "FAIL" and jj["bad_baseline"],
            f"判读={v} fails={f[:1]}")

        # ⑨ 扫描根缺失 ⇒ FAIL
        empty = Path(tempfile.mkdtemp(prefix="j1_empty_"))
        r = scan(empty)
        jj = judge(r, [])
        v, f, w = verdict_of(r, jj)
        chk("⑨ 扫描根缺失 ⇒ FAIL", v == "FAIL" and bool(r["missing_roots"]),
            f"判读={v} missing={r['missing_roots']}")

        # ⑩ 同一处被改写（同 file 同 lit、行内容变了）⇒ 仍 FAIL，但给出诊断（签字权在人）
        fa.write_text(FA_SRC.replace("AS bizck", "AS biz"), encoding="utf-8")
        r, jj, v, f, w = run()
        chk("⑩ 已登记站点被改写 ⇒ 仍 FAIL + 诊断『疑似同一处被改写』",
            v == "FAIL" and len(jj["new"]) == 1 and bool(jj["new"][0].get("diag"))
            and len(jj["gone"]) == 1,
            f"判读={v} new={len(jj['new'])} gone={len(jj['gone'])}"
            f" diag={jj['new'][0].get('diag') if jj['new'] else ''}")
        fa.write_text(FA_SRC, encoding="utf-8")

        # ⑪ **自计数守卫**：把判据自己的源码拷进被扫树 ⇒ 命中必须是 0
        #    （判据带着 40 条白名单字面量，若不做掩码/拼接，它一上就被自己判红 —— 见 mask()）
        me = Path(__file__).resolve()
        dst = root / "scripts" / "v2" / "质检" / me.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(me.read_text(encoding="utf-8"), encoding="utf-8")
        r = scan(root)
        self_sites = [s for s in r["sites"] if s["file"].endswith(me.name)]
        chk("⑪ 判据源码不自我误报（自计数守卫：命中 0）", not self_sites,
            f"自命中 {len(self_sites)} 处：{[ (s['line'], s['lit']) for s in self_sites][:5]}")
        dst.unlink()

        # ⑫ **拼接写法**（本单 P2 的病灶）：盘符与根拆成两个常量、同作用域 `+` 拼起来。
        #    `LAKE_PATH_RE` 只认"盘符+路径**连写**"⇒ 修前实测 0 命中（假绿）。
        with tempfile.TemporaryDirectory() as t2:
            r2 = Path(t2)
            (r2 / "scripts" / "v2" / "落地").mkdir(parents=True)
            (r2 / "apps" / "strategy").mkdir(parents=True)
            (r2 / "scripts" / "v2" / "落地" / "拼接.py").write_text(
                'D, B = "E:", "/A-data/"\n'
                'P = D + B + "ducklake_biz"\n'
                'P2 = P + "/catalog.db"\n'
                'con.execute(P2)\n',
                encoding="utf-8")
            r2s = scan(r2)
            hits = [(s["line"], s["lit"]) for s in r2s["sites"]]
            chk("⑫ 拼接写法（盘符/根拆成常量 + `+`）必须命中", bool(hits),
                f"命中 {hits}")

        # ⑬ **跨作用域闭包**：`L()` 在嵌套函数里读外层 `D`/`B` ⇒ 判据**不假装扫到**
        #    （否则自检 ⑪ 的"自计数守卫"会失效），但必须把碎片**显式登记**为静态判不出。
        with tempfile.TemporaryDirectory() as t3:
            r3 = Path(t3)
            (r3 / "scripts" / "v2" / "落地").mkdir(parents=True)
            (r3 / "apps" / "strategy").mkdir(parents=True)
            (r3 / "scripts" / "v2" / "落地" / "闭包.py").write_text(
                'D, B = "E:", "/A-data/"\n'
                'def L(lake=""):\n'
                '    return D + B + ("ducklake" + lake)\n'
                'con.execute("ATTACH " + L("biz"))\n',
                encoding="utf-8")
            r3s = scan(r3)
            frags = [(f["line"], f["text"]) for f in r3s["fragments"]]
            chk("⑬ 跨作用域闭包 ⇒ 不假装扫到、但碎片必须登记为静态判不出",
                (not r3s["sites"]) and len(r3s["fragments"]) >= 1,
                f"sites={len(r3s['sites'])} fragments={frags}")

    ok = 0
    print(f"【{COMMAND} 自检】临时目录里造副本真跑，{len(checks)} 例")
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
    ap.add_argument("--self-test", action="store_true", help="判据自证（13 例负例）")
    ap.add_argument("--dump-whitelist", action="store_true", help="打印 BASELINE 文本（机械重铸）")
    ap.add_argument("--root", default=str(ROOT), help="扫描根（演练/自检用）")
    a = ap.parse_args(argv)

    if a.self_test:
        return _self_test()

    root = Path(a.root)
    res = scan(root)

    if a.dump_whitelist:
        entries = [{"file": s["file"], "sha": s["sha"], "lit": s["lit"],
                    "kind": s["kind"], "note": ""} for s in res["sites"]]
        print("# 由 `--dump-whitelist` 机械生成（勿手改条目内容）"
              f"  # {len(entries)} 条  root={root}")
        print("BASELINE: list[dict] = " + json.dumps(entries, ensure_ascii=False, indent=4))
        return 0

    global BASELINE
    j = judge(res, BASELINE)
    verdict, fails, warns = verdict_of(res, j)
    ok = verdict in ("PASS", "WARN")

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": COMMAND, "data": {
            "verdict": verdict, "root": str(root), "files": res["files"],
            "sites": len(res["sites"]), "baseline": len(BASELINE),
            "skipped": res.get("skipped") or {},
            "known": len(j["known"]), "new": j["new"],
            "rewritten": [s for s in j["new"] if s.get("diag")],
            "gone": j["gone"], "parse_fail": res["parse_fail"],
            "missing_roots": res["missing_roots"], "fails": fails, "warns": warns,
            "fragments": res.get("fragments") or [],
            # `DEF-20261112-14` ⑤：本判据是**静态**判据 —— 它证明的是"源码里没有可见的
            # 字面量硬编码路径"，不是"运行时一定不拼出硬编码路径"（跨作用域/运行期构造
            # 判不出，只登记在 fragments）。保留 ⇒ 必须机器可查地打标。
            "proxy": True,
            "proxy_reason": "静态扫描：跨作用域闭包/运行期构造的路径判不出（见 fragments）；"
                            "只保证「可见字面量（含同作用域常量拼接）里没有硬编码」",
        }}))
        return 0 if ok else 1

    if a.check:
        print(f"{verdict} {COMMAND}: 站点 {len(res['sites'])} / 白名单 {len(BASELINE)}"
              f" · 新增 {len(j['new'])} · 消失 {len(j['gone'])}"
              f" · 解析失败 {len(res['parse_fail'])}"
              f" · 静态判不出 {len(res.get('fragments') or [])}"
              f" · 代理判据（静态扫描：跨作用域拼接判不出）")
        for x in fails:
            print("  ✗ " + x)
        return 0 if ok else 1

    print(render(res, j, verdict, fails, warns))
    return 0 if ok else 1


# ============================================================================================
# 接入门禁（2026-10-18 **已落地**；此段原文是草案期的 diff 提案，保留以留出处）：
#   GATES 里下**两行** —— 主检查（真跑）+ 自检（`--self-test`）。
#   为什么必须两行：`门禁可信度.py` 的 G2 只看同一 entry 是否**只**以 --self-test 出现；
#   而只留真跑那一行，自检就永远不执行（本仓栽过四次的老坑：原始层质检自检 / 因子域 --full
#   / 日志自检 / 日更机械自检）。当前 GATES 行见 `门禁.py`（搜域名即可）。
# ============================================================================================
if __name__ == "__main__":
    raise SystemExit(main())
