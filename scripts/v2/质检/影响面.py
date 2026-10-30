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
from 路径 import ROOT  # noqa: E402
RC_UNMATCHED = 4          # 与门禁 `--affect` 的"未登记输入面"同码（CLI接口规范 §2 的 4）


def norm_path(p: str) -> str:
    r"""路径归一：相对仓根、`/` 分隔。**仓外路径原样保留**（用它的绝对形式），
    这样 `D:/A-data/fact/crypto` 这类事实层路径仍能与 `inputs` 做前缀比较。"""
    raw = str(p or "").replace("\\", "/").strip().strip('"').strip("'")
    if not raw:
        return ""
    ap = Path(raw)
    if not ap.is_absolute():
        ap = ROOT / raw
    try:
        return str(ap.resolve().relative_to(ROOT)).replace("\\", "/")
    except (ValueError, OSError):
        return raw.replace("\\", "/")


def _carrier(gate) -> str:
    """域载体（`GATES` 元组的 argv[0]）→ 相对仓根路径（`/` 分隔）。"""
    try:
        argv = gate[1]
        return norm_path(str(argv[0]))
    except Exception:  # noqa: BLE001
        return ""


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
                if pre and (p == pre or p.startswith(pre + "/")):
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
                           cwd=str(ROOT), capture_output=True, timeout=60)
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


def _resolve_node(node, root: str = str(ROOT)) -> str:
    """把 `GATES` 里的**表达式**还原成字符串（`Constant` / `Name ROOT` / `str(...)` / `a / b` 拼接）。

    与 `门禁域清单生成.py::_resolve` 同款 —— 那边是这条规则的既有实现，这里只复制最小集，
    **不新增第二套口径**（两处都改时记得同改）。
    """
    import ast

    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.Name):
        return root if node.id == "ROOT" else f"<{node.id}>"
    if isinstance(node, ast.Call):
        return _resolve_node(node.args[0], root) if node.args else ""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = _resolve_node(node.left, root), _resolve_node(node.right, root)
        if left and right:
            return str(Path(left) / right)
        return right
    return ""


def _load_gate_facts():
    """从 `门禁.py` 取 `GATES` / `DOMAIN_INPUTS` / `SHARED_FILES`（**不 import**，避免副作用）。

    ⚠️ GATES 里的路径是**表达式**（`str(ROOT / "scripts" / ...)`），`ast.literal_eval` 解不了 ——
    首版用 literal_eval，独立运行时 GATES 解析成 None（2026-10-30 实测），必须走 `_resolve_node`。
    """
    import ast

    src = (ROOT / "scripts" / "v2" / "质检" / "门禁.py").read_text(encoding="utf-8")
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

    def _plain(name, default):
        v = _value_of(name)
        if v is None:
            return default
        try:
            return ast.literal_eval(v)
        except (ValueError, SyntaxError):
            return default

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

    return gates, _plain("DOMAIN_INPUTS", {}), _plain("SHARED_FILES", ())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：改动路径 → 该跑哪些门禁域")
    ap.add_argument("--path", nargs="+", default=[], metavar="PATH", help="改动路径（可多个）")
    ap.add_argument("--git", action="store_true", help="改用 git status 的改动路径（含未跟踪）")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（4 例纯函数）")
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

    gates, inputs, shared = _load_gate_facts()
    if not gates:
        print("error: 解析不到 门禁.py::GATES（结构变了？）")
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
    """4 例（纯函数，合成事实）：共享层→全量 / 载体→自身 / inputs 前缀 / 未登记→unmatched。"""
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

    ok = sum(1 for _, c, _ in checks if c)
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for n, c, d in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"   [实际] {d}" if d and not c else ""))
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
