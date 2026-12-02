# -*- coding: utf-8 -*-
r"""影响面：改动路径 → 该跑哪些门禁域（`门禁.py --affect` 的推导器，B1 2026-10-30）。

## 为什么要有它

老板 2026-10-30 报的现场：3 个并行开发会话，每个开发完都跑 `门禁.py --fast`（91/92 域），
7 天实测 **61 次真跑 × 约 28 分钟 = 约 29 小时**，而且跑掉的绝大多数域与本次改动**无因果关系**。
但"少跑"必须 fail-closed —— **推不出来的路径不许静默退化**：

  · 退化成全量 ⇒ 又回到 30 分钟（浪费）
  · 退化成 `--sec` ⇒ 该跑的数据域被跳过（**漏检**，本仓最忌讳的假绿）

所以推不出来就**点名报错**（rc=4），由人/Agent 决定显式补 `--only` 或登记输入面。

## 推导规则（顺序即优先级；一条路径可命中多个域）

    R1 共享层（`SHARED_FILES`）任一文件  → **全部域**
       （共享层变了，所有判据的口径都可能变；这条宁可多跑，不许少跑）
    R2 路径 == 某域**载体脚本**（或其子路径）→ 该域
    R3 路径落在该域声明的 `inputs` 前缀下   → 该域
    R4 都不中                             → **unmatched**（调用方必须拒绝跑并点名）

## 输入面从哪来（不手抄第二份真相）

- **载体**：直接读 `门禁.py::GATES` 的 argv[0]（唯一真相）。
- **`inputs`**：只给"载体推不出来"的域声明（数据类域的库目录 / 落地脚本、Rust 的源码树）。
  由调用方传入（`门禁.py::DOMAIN_INPUTS`），本模块不存副本。
- **共享层**：由调用方传入（`门禁.py::SHARED_FILES`），本模块不存副本。

## 用法

    %PY% scripts\v2\质检\影响面.py --path scripts/v2/路径.py [--json]
    %PY% scripts\v2\质检\影响面.py --git [--json]          # 取 git status 的改动路径
    %PY% scripts\v2\质检\影响面.py --self-test

退出码：0 全部命中 / 4 有未登记路径（fail-closed）/ 2 bad_args
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

COMMAND = "影响面"
#: 三层路径单一来源（`scripts/v2/路径.py`）—— 不许在这里写盘符字面量。
#: 判据 = 门禁「跨盘一致性」D1 棘轮（2026-10-30 第一版写了 `Path(r"E:\A-data")` 当场判红）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 路径 import ROOT, CODE_ROOT, FACT_ROOT, RAW_ROOT  # noqa: E402
RC_UNMATCHED = 4          # 与门禁 `--affect` 的"未登记输入面"同码（CLI接口规范 §2 的 4）


def norm_path(p: str) -> str:
    r"""路径归一：相对仓根、`/` 分隔。**仓外路径原样保留**（用它的绝对形式），
    这样 `D:/A-data/fact/crypto` 这类事实层路径仍能与 `inputs` 做前缀比较。

    🔴 2026-12-02（worktree 双根缺口）：**同时认 `CODE_ROOT` 与 `ROOT`** ——
    只认 CODE_ROOT ⇒ 主仓老文件（车道没检出/在后面）被判仓外、原样返回 ⇒ 命中不了输入面；
    只认 ROOT ⇒ 车道里新加的文件同样命中不了。两个根都试，命中哪个就剥哪个前缀。
    """
    raw = str(p or "").replace("\\", "/").strip().strip('"').strip("'")
    if not raw:
        return ""
    ap = Path(raw)
    roots = [CODE_ROOT] if CODE_ROOT == ROOT else [CODE_ROOT, ROOT]
    if not ap.is_absolute():
        for r in roots:
            if (r / raw).exists():
                ap = r / raw
                break
        else:
            ap = CODE_ROOT / raw
    for r in roots:
        try:
            return str(ap.resolve().relative_to(r)).replace("\\", "/")
        except (ValueError, OSError):
            continue
    return raw.replace("\\", "/")


def _carrier(gate) -> str:
    """域载体（`GATES` 元组的 argv[0]）→ 相对仓根路径（`/` 分隔）。"""
    try:
        argv = gate[1]
        return norm_path(str(argv[0]))
    except Exception:  # noqa: BLE001
        return ""


def input_matches(p: str, pre: str) -> bool:
    r"""`p` 是否落在输入面 `pre` 下。**三条语义**（非通配的两条 2026-10-30 起就在用，**一个字没变**）：

      · 精确：`p == pre`；
      · 前缀（**目录边界**）：`p.startswith(pre + "/")`；
      · **通配**（`pre` 含 `*`/`?`；2026-11-05 加）：目录部分**逐字相等**、文件名部分按
        `fnmatch` 比 ⇒ `*` **不许跨目录**（`落地/研报*.py` 不命中 `落地/sub/研报x.py`）。

    🔴 为什么必须有通配（DEF-20261103-08 那条的**结构性根因**）：
      `DOMAIN_INPUTS` 里 8 条数据域输入面写的是 `scripts/v2/落地/研报` 这类**"文件名前缀"**，
      而前缀语义要求**目录边界** ⇒ 它们**恒不命中**（`落地/` 下没有子目录）。
      实测后果：改 `研报日更.py`（落地脚本本体）只命中 4 个域，**不含「研报域质检」**
      —— 判据看着登记了、其实对最常见的改动场景**零保护**（静默失效）。
      ⇒ 用 `落地/研报*.py` 表达"这个目录下所有 研报* 脚本"，新加文件自动覆盖，不必手抄清单。
    ⚠️ 目录部分带通配（如 `落地/*/x.py`）退化成**整串** `fnmatch`（`*` 会跨目录）——
      当前 `DOMAIN_INPUTS` 里没有这种写法；要用必须自己承担"跨目录误命中"的代价。
    """
    if not pre:
        return False
    if "*" in pre or "?" in pre:
        head, _, tail = pre.rpartition("/")
        if not head or "*" in head or "?" in head:
            return fnmatch.fnmatchcase(p, pre)
        if p.rsplit("/", 1)[0] != head:
            return False
        return fnmatch.fnmatchcase(p.rsplit("/", 1)[-1], tail)
    return p == pre or p.startswith(pre + "/")


def domains_for(paths, gates, inputs, shared, normalizer=norm_path):
    """→ `(命中的域名集合, 未登记的路径列表)`。纯函数（自检直接喂合成事实）。"""
    all_names = [g[0] for g in gates]
    shared_n = {normalizer(s) for s in (shared or ())}
    inputs_n = {k: [normalizer(x) for x in v] for k, v in (inputs or {}).items()}
    carriers = {g[0]: _carrier(g) for g in gates}

    hit: set = set()
    unmatched: list = []
    for raw in paths:
        p = normalizer(raw)
        if not p:
            continue
        # R1 共享层：宁可全跑，不许少跑
        if p in shared_n or any(s and (p == s or p.startswith(s + "/")) for s in shared_n):
            hit.update(all_names)
            continue
        got = False
        for name in all_names:
            c = carriers.get(name) or ""
            if c and (p == c or p.startswith(c + "/")):
                hit.add(name)
                got = True
            for pre in inputs_n.get(name, ()):
                if input_matches(p, pre):
                    hit.add(name)
                    got = True
        if not got:
            unmatched.append(p)
    return hit, unmatched


def git_paths() -> list:
    """`git status`（porcelain 格式）的改动路径（含未跟踪；不改仓库，只读）。

    ⚠️ 帮助/文档里**不要写那个带双横线的开关名**：`CLI体检` 的 W10 会把帮助文本里
    出现的 `--xxx` 当成"声明接受但实际不接受"的旗标（2026-10-30 实测因此报 WARN）。
    """
    try:
        r = subprocess.run(["git", "-c", "core.quotePath=false", "status", "--porcelain"],
                           cwd=str(CODE_ROOT), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    out = []
    for ln in r.stdout.decode("utf-8", "replace").splitlines():
        if len(ln) < 4:
            continue
        body = ln[3:].strip()
        if " -> " in body:                       # 重命名：取新名
            body = body.split(" -> ", 1)[1]
        out.append(body.strip('"'))
    return out


def _resolve_node(node, root: str = str(ROOT), code_root: str = str(CODE_ROOT)) -> str:
    """把 `GATES` 里的**表达式**还原成字符串（`Constant` / `Name ROOT|CODE_ROOT` / `str(...)` / `a / b` 拼接）。

    与 `门禁域清单生成.py::_resolve` 同款 —— 那边是这条规则的既有实现，这里只复制最小集，
    **不新增第二套口径**（两处都改时记得同改）。
    """
    import ast

    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.Name):
        if node.id == "CODE_ROOT":      # 2026-12-02：GATES 的 argv/cwd 改由代码根派生
            return code_root
        return root if node.id == "ROOT" else f"<{node.id}>"
    if isinstance(node, ast.Call):
        return _resolve_node(node.args[0], root, code_root) if node.args else ""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve_node(node.left, root, code_root)
        right = _resolve_node(node.right, root, code_root)
        if left and right:
            return str(Path(left) / right)
        return right
    return ""


def _load_gate_facts():
    """从 `门禁.py` 取 `GATES` / `DOMAIN_INPUTS` / `SHARED_FILES`（**不 import**，避免副作用）。

    ⚠️ GATES 里的路径是**表达式**（`str(ROOT / "scripts" / ...)`），`ast.literal_eval` 解不了 ——
    首版用 literal_eval，独立运行时 GATES 解析成 None（2026-10-30 实测），必须走 `_resolve_node`。
    🔴 2026-11-16（DEF-20261116-A3 根因）：`DOMAIN_INPUTS` 用的是**同一类表达式**
    （`_F`/`_D`/`_E` 前缀、`f"{_E}/ducklake"`、`str(ROOT.parent / "投资知识库")`）⇒ 旧实现对整张
    dict 调 `literal_eval` 抛 ValueError ⇒ 静默退回 `{}` ⇒ **R3 输入面恒空、`--affect` 自登记起
    就没生效过**（探针实测 `inputs=0`；任何改动路径都 rc=4）。⇒ 数据侧也走**递归求值**
    （`_resolve_value`），解析失败**抛错**（`main` 判 rc=3，fail-loud），不再静默退化成空字典。
    防复发 = `--self-test` ⑨（真实仓：`inputs>0` 且 `CLI注册表.py` 命中「CLI 契约」+「CLI 注册表」）。
    """
    import ast

    src = (CODE_ROOT / "scripts" / "v2" / "质检" / "门禁.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    def _value_of(name):
        for node in tree.body:
            tgt = []
            if isinstance(node, ast.Assign):
                tgt = node.targets
            elif isinstance(node, ast.AnnAssign):
                tgt = [node.target]
            if any(getattr(t, "id", None) == name for t in tgt):
                return node.value
        return None

    #: 模块级名字 → 表达式（懒求值；`_F` / `_D` / `_E` 本身就是表达式）
    defs = {}
    for node in tree.body:
        _tgt = (node.targets if isinstance(node, ast.Assign)
                else [node.target] if isinstance(node, ast.AnnAssign) else [])
        for t in _tgt:
            if isinstance(t, ast.Name):
                defs[t.id] = node.value

    #: 入口环境：`ROOT` 用本文件已导入的同一来源（`scripts/v2/路径.py`）；`_FACT_ROOT`/`_RAW_ROOT`
    #: 是 `from 路径 import ... as ...` 的别名（没有赋值节点，只能按 import 表补）。
    env = {"ROOT": str(ROOT), "CODE_ROOT": str(CODE_ROOT),
           "FACT_ROOT": FACT_ROOT.as_posix(), "RAW_ROOT": RAW_ROOT.as_posix()}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("路径"):
            for al in node.names:
                if al.name in env:
                    env[al.asname or al.name] = env[al.name]

    def _resolve_value(node, depth=0):
        """`门禁.py` 里的**数据表达式** → Python 值。只覆盖该文件实际用到的写法，未知形态抛错。"""
        if depth > 20:
            raise ValueError("表达式嵌套过深（%s）" % ast.dump(node)[:60])
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            if node.id in defs:
                return _resolve_value(defs[node.id], depth + 1)
            raise ValueError("未知名字 `%s`" % node.id)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [_resolve_value(x, depth + 1) for x in node.elts]
        if isinstance(node, ast.Dict):
            return {_resolve_value(k, depth + 1): _resolve_value(v, depth + 1)
                    for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.JoinedStr):                      # f"{_E}/ducklake"
            out = []
            for v in node.values:
                out.append(str(v.value) if isinstance(v, ast.Constant)
                           else str(_resolve_value(v.value, depth + 1)))
            return "".join(out)
        if isinstance(node, ast.BinOp):
            left = _resolve_value(node.left, depth + 1)
            right = _resolve_value(node.right, depth + 1)
            if isinstance(node.op, ast.Div):
                return str(Path(str(left)) / str(right)).replace("\\", "/")
            if isinstance(node.op, ast.Add):
                return str(left) + str(right)
            raise ValueError("不支持的运算符 `%s`" % type(node.op).__name__)
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in ("str", "Path"):
                val = _resolve_value(node.args[0], depth + 1) if node.args else ""
                return str(val) if f.id == "str" else Path(str(val))
            if isinstance(f, ast.Attribute) and f.attr == "as_posix" and not node.args:
                return Path(str(_resolve_value(f.value, depth + 1))).as_posix()   # `_FACT_ROOT.as_posix()`
            raise ValueError("不支持的调用 `%s`" % ast.dump(node)[:80])
        if isinstance(node, ast.Attribute) and node.attr == "as_posix":
            return Path(str(_resolve_value(node.value, depth + 1))).as_posix()
        if isinstance(node, ast.Attribute) and node.attr in ("parent", "name"):
            base = Path(str(_resolve_value(node.value, depth + 1)))  # `ROOT.parent / "投资知识库"`
            return base.parent if node.attr == "parent" else base.name
        raise ValueError("不支持的表达式 `%s`" % ast.dump(node)[:80])

    def _plain(name):
        v = _value_of(name)
        if v is None:
            raise ValueError("门禁.py 里找不到 `%s`" % name)
        return _resolve_value(v)

    gates = []
    gnode = _value_of("GATES")
    if isinstance(gnode, ast.List):
        for el in gnode.elts:
            if not (isinstance(el, ast.Tuple) and len(el.elts) >= 2):
                continue
            name = _resolve_node(el.elts[0])
            argv = ([_resolve_node(c) for c in el.elts[1].elts]
                    if isinstance(el.elts[1], ast.List) else [])
            gates.append((name, argv))

    return gates, _plain("DOMAIN_INPUTS"), _plain("SHARED_FILES")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：改动路径 → 该跑哪些门禁域")
    ap.add_argument("--path", nargs="+", default=[], metavar="PATH", help="改动路径（可多个）")
    ap.add_argument("--git", action="store_true", help="改用 git status 的改动路径（含未跟踪）")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（9 例：8 合成 + 1 真实仓）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    paths = list(a.path)
    if a.git:
        paths += git_paths()
    if not paths:
        print("bad_args: 至少给 --path <改动路径...> 或 --git")
        return 2

    try:
        gates, inputs, shared = _load_gate_facts()
    except Exception as exc:  # noqa: BLE001 — 解析失败必须可见：旧版静默退化成空输入面 = R3 失效
        print("error: 解析不到 门禁.py 的事实（GATES/DOMAIN_INPUTS/SHARED_FILES）：%s" % exc)
        return 3
    if not gates:
        print("error: 解析不到 门禁.py::GATES（结构变了？）")
        return 3
    if not inputs:
        print("error: 门禁.py::DOMAIN_INPUTS 解析成空 ⇒ R3 输入面失效（拒绝静默跑）")
        return 3
    hit, unmatched = domains_for(paths, gates, inputs, shared)
    order = [g[0] for g in gates]
    hit_l = [n for n in order if n in hit]

    if a.json:
        print(json.dumps({"schema": 1, "ok": not unmatched, "command": COMMAND,
                          "data": {"paths": paths, "domains": hit_l, "n": len(hit_l),
                                   "unmatched": unmatched,
                                   "verdict": ("PASS" if not unmatched else "UNMATCHED")}},
                         ensure_ascii=False))
    else:
        print(f"{COMMAND}：{len(paths)} 条改动路径 → 命中 {len(hit_l)} 个域")
        for n in hit_l:
            print(f"  ✓ {n}")
        if unmatched:
            print(f"\n✗ {len(unmatched)} 条路径**没有任何域登记输入面**（fail-closed，不猜）：")
            for p in unmatched:
                print(f"    {p}")
            print("  处置：① 在 门禁.py::DOMAIN_INPUTS 给相关域登记该输入面；"
                  "② 或显式 `--only <域名>` 指定要跑的域。")
    return 0 if not unmatched else RC_UNMATCHED


def _self_test() -> int:
    """9 例：合成事实 ①~⑧（共享层/载体/inputs/未登记/通配三例/目录边界）+ ⑨ 真实仓输入面。"""
    gates = [("A域", ["scripts/v2/质检/a.py"], ".", "x", True),
             ("B域", ["scripts/v2/质检/b.py"], ".", "y", True),
             ("C域", ["scripts/md_tools/../md_tools/build.py"], ".", "z", True)]
    # ⚠️ 夹具里**不许写真实盘符**：门禁「跨盘一致性」D1 对**新增文件**是"任何三层根字面量即红"
    #    （2026-10-30 实测：首版这里写了真实 fact 路径 ⇒ 当场判红）。自检不依赖真实路径。
    inputs = {"B域": ["apps/strategy", "FACT/crypto"]}
    shared = ["scripts/v2/路径.py"]
    checks = []

    def chk(name, cond, detail=""):
        checks.append((name, bool(cond), detail))

    h, u = domains_for(["scripts/v2/路径.py"], gates, inputs, shared)
    chk("① 共享层 ⇒ 全部域（宁可多跑）", h == {"A域", "B域", "C域"} and not u, (sorted(h), u))
    h, u = domains_for(["scripts/v2/质检/a.py"], gates, inputs, shared)
    chk("② 载体自身 ⇒ 只该域", h == {"A域"} and not u, (sorted(h), u))
    h, u = domains_for(["apps/strategy/loader.py"], gates, inputs, shared)
    chk("③ inputs 前缀 ⇒ 声明该输入面的域", h == {"B域"} and not u, (sorted(h), u))
    h, u = domains_for(["scripts/v2/某个没人登记的东西.py"], gates, inputs, shared)
    chk("④ 未登记 ⇒ 不猜、进 unmatched（fail-closed）", h == set() and len(u) == 1, (sorted(h), u))

    # ══════════════════════════════════════════════════════════════════════════
    # ⑤⑥⑦ **通配输入面**（2026-11-05 加；根因 = `DOMAIN_INPUTS` 的 8 条死前缀）
    #   负例：把 `input_matches` 的通配分支删掉（退回"只认目录边界"）⇒ ⑤ 立刻红。
    # ══════════════════════════════════════════════════════════════════════════
    gates2 = gates + [("D域", ["scripts/v2/质检/d.py"], ".", "w", True)]
    inputs2 = {**inputs, "D域": ["scripts/v2/落地/研报*.py"]}
    h, u = domains_for(["scripts/v2/落地/研报日更.py"], gates2, inputs2, shared)
    chk("⑤ 通配输入面 `落地/研报*.py` ⇒ 命中（死前缀 `落地/研报` 命中不了，这正是本单的病）",
        h == {"D域"} and not u, (sorted(h), u))
    h, u = domains_for(["scripts/v2/落地/研报/sub/研报x.py"], gates2, inputs2, shared)
    chk("⑥ 通配的 `*` **不跨目录**：子目录里的同名文件不许被命中（否则影响面被放大）",
        h == set() and len(u) == 1, (sorted(h), u))
    h, u = domains_for(["scripts/v2/落地/公告日更.py"], gates2, inputs2, shared)
    chk("⑦ 通配只认自己那段：`落地/公告日更.py` 不命中 `落地/研报*.py`（不误伤兄弟域）",
        h == set() and len(u) == 1, (sorted(h), u))
    # ⑧ 非通配条目的语义**一个字没变**（负例：`apps/strategy` 不许命中 `apps/strategyX/...`）
    h, u = domains_for(["apps/strategyX/loader.py"], gates, inputs, shared)
    chk("⑧ 非通配条目仍按**目录边界**匹配（`apps/strategy` 不命中 `apps/strategyX/...`）",
        h == set() and len(u) == 1, (sorted(h), u))

    # ══════════════════════════════════════════════════════════════════════════
    # ⑨ **真实仓** DOMAIN_INPUTS（2026-11-16 加；本单根因 = literal_eval 对整张 dict 抛错
    #    ⇒ `_plain` 退回 `{}` ⇒ R3 输入面**恒空**，而 ①~⑧ 全是合成事实 ⇒ 自检全绿、生产残废）。
    #    负例：把 `_plain` 换回 `ast.literal_eval` ⇒ inputs=0 ⇒ 本条件立刻红。
    # ══════════════════════════════════════════════════════════════════════════
    try:
        _g_real, _in_real, _sh_real = _load_gate_facts()
        _h_real, _u_real = domains_for(["scripts/v2/CLI注册表.py"], _g_real, _in_real, _sh_real)
        _real_ok = (bool(_in_real) and not _u_real
                    and {"CLI 契约", "CLI 注册表"} <= set(_h_real))
        _real_detail = (len(_g_real), len(_in_real), len(_sh_real), sorted(_h_real), _u_real)
    except Exception as exc:  # noqa: BLE001
        _real_ok, _real_detail = False, repr(exc)
    chk("⑨ **真实仓** `门禁.py::DOMAIN_INPUTS` 必须解析出 >0 条，且 `scripts/v2/CLI注册表.py` 命中"
        "「CLI 契约」+「CLI 注册表」（旧版 literal_eval 整张退化成 inputs=0 ⇒ 本条件必红）",
        _real_ok, _real_detail)

    # ══════════════════════════════════════════════════════════════════════════
    # ⑩ **worktree 双根**（2026-12-02，Magic 实测报单）：`norm_path` 必须同时剥 CODE_ROOT 与 ROOT。
    #    病灶：绝对路径落在 ROOT（主仓）时，只认 CODE_ROOT ⇒ 原样返回绝对串 ⇒ 命中不了任何输入面
    #    ⇒ 报「N 条路径没有任何域登记输入面」。负例 = 把 roots 收回单根 ⇒ ⑩ 必红。
    # ══════════════════════════════════════════════════════════════════════════
    _orig_cr = globals()["CODE_ROOT"]
    try:
        globals()["CODE_ROOT"] = ROOT / "_state" / "__droot_probe__"   # 一个存在但不同的"代码根"
        _n_abs = norm_path(str(ROOT / "scripts" / "v2" / "质检" / "门禁.py"))
        _n_rel = norm_path("scripts/v2/质检/门禁.py")
    finally:
        globals()["CODE_ROOT"] = _orig_cr
    chk("⑩ 双根：绝对路径在 ROOT 下、相对路径按 ROOT 兜底 ⇒ 都归一成 `scripts/v2/质检/门禁.py`"
        "（只认 CODE_ROOT ⇒ 绝对路径原样返回、相对路径按不存在的车道根解 ⇒ 本条件必红）",
        _n_abs == "scripts/v2/质检/门禁.py" and _n_rel == "scripts/v2/质检/门禁.py",
        (_n_abs, _n_rel))

    ok = sum(1 for _, c, _ in checks if c)
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for n, c, d in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"   [实际] {d}" if d and not c else ""))
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
