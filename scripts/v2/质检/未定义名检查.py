# -*- coding: utf-8 -*-
r"""未定义名静态检查 —— 抓"改口径留旧名"这类**只有运行时才炸**的 NameError。

为什么需要（2026-10-09 实锤）：`落地\复权因子xdxr.py` 在 ASHARE-PIPE-02 改口径时把 `new_days`
改名成 `work_days`，却漏删一行旧 log ⇒ `NameError`；该路径要等"有新的待处理交易日"才走到，
而日更自 09-30 后没跑 ⇒ **潜伏 4 天**，首次执行直接把 ③ 崩掉、连带 ④ `build-biz` 被拒（丢行 100%）、
T5 红 —— 也就是**今晚的自动日更会卡死**。这类问题 `compile()` 查不出（语法合法），
只有真跑到那一行才炸，所以要有静态拦网。

原理（`symtable` 实测过）：
  函数里引用一个**未定义**的名字，与引用合法模块级全局，都被标成 `ref,global` —— 单看函数作用域
  分辨不出。判据必须**与模块级绑定集对照**：
    可疑 = 在任一作用域里 `is_referenced()` 且 `is_global()`，且既不是本作用域赋值/参数/导入，
           也不在**模块级绑定名集合**里，也不是内建/解释器提供的 dunder。
  纯 `import *` 的文件与用 `exec`/`globals()` 注入名字的文件**跳过**（无法静态判定，避免假报）。

用法：
    %PY% scripts\v2\质检\未定义名检查.py [--path DIR|FILE ...] [--json] [--self-test]
    （缺省扫 scripts\v2 全树；`--path` 可重复，给文件或目录）

退出码：0 干净 / 1 有可疑引用 / 2 bad_args / 3 内部错。
"""
from __future__ import annotations

import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import ast
import builtins
import json
import symtable
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
DUNDERS = {"__file__", "__name__", "__doc__", "__spec__", "__package__", "__builtins__",
           "__loader__", "__debug__", "__path__", "__dict__", "__class__", "__annotations__"}
BUILTINS = set(dir(builtins))
#: **宿主注入**的名字：策略文件在受限命名空间里跑，`apps\strategy\loader.py:158-162`
#: 显式注入 `{"pd": pd, "np": np}`（+ 白名单 builtins）⇒ 策略文件里不 import 而直接用 `np/pd`
#: 是**正常写法**，静态检查必须按宿主契约放行，否则 5 个策略示例全假报（2026-10-09 实测）。
HOST_INJECTED = {r"apps\strategy": {"np", "pd"}}


def _module_bound_names(top: symtable.SymbolTable) -> set:
    """模块级**被绑定**的名字（赋值/导入/def/class/参数）。"""
    out = set()
    for s in top.get_symbols():
        if s.is_assigned() or s.is_imported() or s.is_namespace() or s.is_parameter():
            out.add(s.get_name())
    return out


def check_source(src: str, name: str = "<src>", allow: set | None = None):
    """返回可疑引用列表 [(scope_path, name)]；无法静态判定时返回 (None, 原因)。"""
    allow = allow or set()
    tree = ast.parse(src)
    # 跳过无法静态判定的文件（避免假报）
    #
    # 🔴 2026-10-18 收窄（**变严**，实测漏报事故驱动）：
    #   原实现对**整棵树** `ast.walk` 找 `("exec","eval","globals","locals","vars")` 的调用，
    #   只要命中一处就**整个文件免检**。而 `落地\加密日更.py` 在**自检段**里写了一句
    #   `globals().get("_self_lock_backfill")`（第 1505 行）⇒ 这个 1900 行的产线文件
    #   **长期完全不在判据覆盖内**。后果实锤：我删掉了 `land_funding` 的函数定义（只留调用点），
    #   判据跑出 **PASS**，而这个文件 17:00 的产线轮直接
    #   `NameError: name 'land_funding' is not defined` —— **判据对最该抓的形态失明**。
    #   收窄口径：只有**真的可能引入名字**的形态才算动态注入 ——
    #     · `exec` / `eval`：任意位置（会执行任意代码，含 `exec("x=1")`）；
    #     · `globals` / `locals` / `vars`：**仅当**① 作为下标赋值的目标（`globals()['x']=…`）
    #       或 ② 出现在**模块顶层**（导入期执行、可能给模块命名空间添名字）。
    #       普通**读**（`globals().get(...)` / `vars(x)`）不注入名字，不该让全文件免检。
    def _in_function(nodes):
        """哪些节点位于函数/类/lambda 内部（用于判"是否模块顶层"）。"""
        inner = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                for sub in ast.walk(node):
                    inner.add(id(sub))
        return inner

    _inner = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            return None, "跳过：含 import *"
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        fn = node.func.id
        if fn in ("exec", "eval"):
            return None, f"跳过：含 {fn}(...)（可执行任意代码）"
        if fn in ("globals", "locals", "vars"):
            if _inner is None:
                _inner = _in_function(tree)
            # ① 作为下标赋值目标：globals()['x'] = …
            _is_store = any(
                isinstance(par, ast.Subscript) and par.value is node and isinstance(par.ctx, ast.Store)
                for par in ast.walk(tree))
            # ② 模块顶层（不在任何函数/类里）
            if _is_store or id(node) not in _inner:
                return None, f"跳过：模块层/赋值位出现 {fn}()（可能注入名字）"
    st = symtable.symtable(src, name, "exec")
    bound = _module_bound_names(st)
    hits = []

    def walk(table, path):
        for s in table.get_symbols():
            n = s.get_name()
            if not (s.is_referenced() and s.is_global()):
                continue
            if s.is_assigned() or s.is_parameter() or s.is_imported() or s.is_declared_global():
                continue
            if n in bound or n in BUILTINS or n in DUNDERS or n in allow:
                continue
            hits.append((path or "(module)", n))
        for c in table.get_children():
            walk(c, (path + "." if path else "") + c.get_name())

    walk(st, "")
    return hits, ""


def scan_paths(paths):
    files = []
    for p in paths:
        p = Path(p) if Path(p).is_absolute() else ROOT / p
        if p.is_dir():
            files += sorted(p.rglob("*.py"))
        elif p.exists():
            files.append(p)
        else:
            raise FileNotFoundError(str(p))
    results, skipped, bom = [], [], []
    for f in files:
        raw = f.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            # ⚠️ BOM 不阻断运行（Python 会剥），但属编码卫生问题 ⇒ 单列 note，不当失败
            bom.append(str(f.relative_to(ROOT)))
        try:
            src = raw.decode("utf-8-sig")          # 剥 BOM，与 Python 解释器行为一致
        except UnicodeDecodeError:
            src = raw.decode("utf-8", errors="replace")
        rel = str(f.relative_to(ROOT))
        allow = set()
        for prefix, names in HOST_INJECTED.items():
            if rel.replace("/", "\\").startswith(prefix):
                allow |= names
        try:
            hits, why = check_source(src, str(f), allow)
        except SyntaxError as e:
            results.append({"file": rel, "error": f"语法错: {e}"})
            continue
        if hits is None:
            skipped.append({"file": rel, "why": why})
            continue
        if hits:
            results.append({"file": rel, "hits": hits, "allow": sorted(allow)})
    return files, results, skipped, bom


def self_test() -> int:
    """边界自检。验牙口径：把 `check_source` 的 `n in bound` 排除去掉 ⇒ 合法全局全被误报 ⇒ FAIL。"""
    bad = []
    dirty = "import os\n\ndef f(a):\n    return os.name + a + UNDEF\n"
    clean = "import os\nX = 1\n\ndef f(a):\n    b = a + X\n    return os.name, b, len([1])\n"
    star = "from os import *\n\ndef f():\n    return getcwd()\n"
    dyn = "def f():\n    g = {}\n    exec('x=1', g)\n    return g\n"

    hits, _ = check_source(dirty)
    if not hits or hits[0][1] != "UNDEF":
        bad.append(f"应报出 UNDEF，实得 {hits}")
    hits, _ = check_source(clean)
    if hits:
        bad.append(f"干净源码误报：{hits}")
    hits, why = check_source(star)
    if hits is not None:
        bad.append("含 import * 应跳过，实得 %s" % hits)
    hits, why = check_source(dyn)
    if hits is not None:
        bad.append("含 exec 应跳过，实得 %s" % hits)
    # 闭包/类作用域不该误报
    closure = ("def outer():\n    v = 1\n    def inner():\n        return v\n    return inner\n")
    hits, _ = check_source(closure)
    if hits:
        bad.append(f"闭包误报：{hits}")
    print("未定义名检查自检：5 例")
    if bad:
        for b in bad:
            print("  ✗ " + b)
        print("判读：FAIL")
        return 1
    print("判读：PASS（未定义名报出 / 干净不报 / import */exec 略过 / 闭包不误报）")
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("未定义名检查")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="未定义名静态检查（symtable + 模块级绑定集对照）")
    ap.add_argument("--path", action="append", default=[], help="要扫的文件/目录（可重复）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    try:
        args = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if args.self_test:
        return self_test()
    paths = args.path or [r"scripts\v2"]
    try:
        files, results, skipped, bom = scan_paths(paths)
    except Exception as e:                                          # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "未定义名检查",
                          "error": {"code": "error", "message": f"{type(e).__name__}: {e}"}},
                         ensure_ascii=False))
        return 3
    n_hits = sum(len(r.get("hits", [])) for r in results)
    print(f"未定义名检查：扫 {len(files)} 个文件（含动态注入而略过 {len(skipped)} 个）")
    for r in results:
        if "error" in r:
            print(f"  ✗ {r['file']}: {r['error']}")
            continue
        for scope, n in r["hits"]:
            print(f"  ✗ {r['file']}  [{scope}] 引用了未定义名 `{n}`")
    if not results:
        print("  ✓ 未发现未定义名引用")
    for b in bom:
        print(f"  · 注意：{b} 带 UTF-8 BOM（能跑，但属编码卫生问题）")
    print("判读：" + ("PASS" if not results else f"FAIL（{n_hits} 处，逐条人工确认）"))
    if args.json:
        print(json.dumps({"schema": 1, "ok": not results, "command": "未定义名检查",
                          "data": {"n_files": len(files), "n_hits": n_hits,
                                   "results": results, "skipped": skipped, "bom": bom}},
                         ensure_ascii=False))
    return 0 if not results else 1


if __name__ == "__main__":
    sys.exit(main())
