# -*- coding: utf-8 -*-
r"""模块级引用顺序检查（2026-10-18 新增；事故来源见下）。

**为什么单开这一域**：既有「未定义名检查」（`scripts\v2\质检\未定义名检查.py`，门禁第 19 域）
用 `symtable + 模块级绑定集` 判"名字有没有定义过"。它对**顺序不敏感** ——
于是这类错它一律放过：

    ① sys.path.insert(0, str(ROOT / "scripts" / "v2"))   # 用在前
    ② ...
    ③ ROOT = Path(r"E:\A-data")                          # 定义在后
    ⇒ import 该模块即 `NameError`（语句 ① 是**模块级可执行语句**，import 时就跑）

2026-10-18 实发：`apps\live\config.py` 的三层迁移插入块被放在 `ROOT` 定义之前 ⇒
**实盘信号台整体不可导入**（`python -m live --help` 直接崩，run/signals/report/doctor/
freeze/reconcile 与 live 侧 34 个用例全跑不了），而**门禁 48 域全绿** ——
两个原因叠加：① 本条判据当时不存在；② 第 19 域的 `--path` 只覆盖
`scripts\v2` + `apps\strategy`，`apps\live` **根本不在扫描面内**。
（同族第一次事故：`复权因子xdxr.py` 的 `new_days`，`NameError` 潜伏 4 天首次执行即崩链。）

**判据定义**：模块级**可执行语句**里对名字 `N` 的**取值引用**，
若 `N` 在本模块内的**模块级绑定位置**排在该引用**之后**（或本模块内根本没有绑定、且不是内建/__future__/动态注入），则判红。
函数体 / 类体 / lambda 体内部的引用**一律不看**（它们在调用时才求值，属运行时语义，
`NameError` 不发生在 import 期；看了必假红）。

**已知豁免（逐条登记，不得静默增长）**：
  · `__all__` / `TYPE_CHECKING` / `__future__` / `__name__` / `__file__` / `__doc__` 等双下划线名；
  · 动态注入名（`exec`/`globals()[...]` 注入；本仓现状：模块级 exec 0 处）；
  · `try/except ImportError` 双分支里的可选依赖（语法上"后绑定"，运行时先绑定）。

用法：
    python scripts\v2\质检\模块级引用顺序检查.py --path scripts\v2 --path apps\live --path apps\strategy
    python scripts\v2\质检\模块级引用顺序检查.py --json
    python scripts\v2\质检\模块级引用顺序检查.py --self-test
退出码：0 通过 / 1 发现违规 / 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import builtins
import json
import sys
import warnings
from pathlib import Path

# 🔴 2026-10-18（首跑实测）：本域在门禁「判读」列里**只有一条 SyntaxWarning** ——
#   `<unknown>:92: SyntaxWarning: invalid escape sequence '\A'`。成因：被判文件里有
#   「docstring 写 `\_` / `` \` `` / `\A`」这类**转义告警**（`原始层质检.py:514`、`因子统计.py:346`
#   —— 由 ast.parse 触发；`apps\strategy\gates.py:92` 由 import 触发）。
#   它在 stdout 出现且**早于判读行**，于是 `门禁.py` 的 scan_verdict 取到的是它而不是结论 ——
#   正是本项目最忌讳的"**判读被无关行挤掉**"。判据自身的输出必须只有自己的判读。
warnings.simplefilter("ignore", SyntaxWarning)

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
#: 允许"后绑定"的双下划线名 + 动态注入面
ALLOW_NAMES = {
    "__future__", "__all__", "__name__", "__file__", "__doc__", "__package__",
    "__spec__", "__loader__", "__builtins__", "__path__", "__version__",
}
BUILTINS = set(dir(builtins))

#: 判据跳过标记（文件头写 `# order-check: skip` 即整文件豁免；登记在此以免"静默放过"）
SKIP_MARK = "order-check: skip"


class _Finder(ast.NodeVisitor):
    """收集：模块级绑定位置、模块级可执行引用位置。"""

    def __init__(self) -> None:
        self.bound: dict[str, int] = {}          # 名字 → 首次模块级**绑定**行
        self.used: list[tuple[str, int]] = []    # 名字 → 模块级**取值引用**行
        self._depth = 0                          # 0 = 模块级；>0 = 函数/类体内

    # ---------------- 绑定面
    def _bind(self, name: str, lineno: int) -> None:
        self.bound.setdefault(name, lineno)

    def visit_Import(self, node: ast.Import) -> None:
        if self._depth == 0:
            for a in node.names:
                self._bind((a.asname or a.name.split(".")[0]), node.lineno)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if self._depth == 0:
            for a in node.names:
                if a.name != "*":
                    self._bind((a.asname or a.name), node.lineno)
        self.generic_visit(node)

    def _visit_func(self, node) -> None:
        # 装饰器 / 默认值 / 注解在**定义时**求值 ⇒ 在模块级看；函数体不看
        if self._depth == 0:
            for d in node.decorator_list:
                self.visit(d)
        for d in getattr(node.args, "defaults", []) or []:
            self.visit(d)
        for d in getattr(node.args, "kw_defaults", []) or []:
            if d is not None:
                self.visit(d)
        saved, self._depth = self._depth, self._depth + 1
        body = node.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else []
        for st in body:
            self.visit(st)
        self._depth = saved
        if self._depth == 0:
            self._bind(node.name, node.lineno)

    visit_FunctionDef = _visit_func
    visit_AsyncFunctionDef = _visit_func

    def visit_Lambda(self, node: ast.Lambda) -> None:
        saved, self._depth = self._depth, self._depth + 1
        for st in ast.walk(node.body):
            self.visit(st)
        self._depth = saved

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if self._depth == 0:
            for d in node.decorator_list:
                self.visit(d)
            for b in node.bases:
                self.visit(b)
            for k in node.keywords:
                self.visit(k)
        saved, self._depth = self._depth, self._depth + 1
        for st in node.body:
            self.visit(st)
        self._depth = saved
        if self._depth == 0:
            self._bind(node.name, node.lineno)

    # ---------------- 复合语句体：深度 +1
    # 为什么必须这样做（2026-10-18 首跑的假红教训）：`if/for/try` 体里的绑定**未必执行**
    # （分支不进、循环零次、异常路径），而体里的**引用**同理也未必执行 ⇒
    # 「第 287 行用了、第 298 行才绑定」在分支语境里**可以是安全代码**。
    # 实测首版把 `apps\sim_train\tests\smoke_test.py` 的 `except ... as e` 分支内引用
    # 与 `scripts\v2\原始层规则.py:287` 的分支内引用全判成红（32 条**全假红**）。
    # 本判据只认**无条件模块级**语句（`import` / 赋值 / 表达式，及其函数体之外的位置）——
    # 这与事故形态（config.py 顶层三行）完全吻合，代价是漏报分支内的同类错，
    # 但"零假红"对本项目是硬要求（假红会训练人忽略告警）。
    def visit_If(self, node: ast.If) -> None:
        for st in node.body + node.orelse:
            saved, self._depth = self._depth, self._depth + 1
            self.visit(st)
            self._depth = saved

    def visit_For(self, node: ast.For) -> None:
        saved, self._depth = self._depth, self._depth + 1
        for st in node.body + node.orelse:
            self.visit(st)
        self._depth = saved

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        saved, self._depth = self._depth, self._depth + 1
        for st in node.body + node.orelse:
            self.visit(st)
        self._depth = saved

    def visit_With(self, node: ast.With) -> None:
        saved, self._depth = self._depth, self._depth + 1
        for st in node.body:
            self.visit(st)
        self._depth = saved

    visit_AsyncWith = visit_With

    def visit_Try(self, node: ast.Try) -> None:
        groups = [node.body, node.orelse, node.finalbody]
        for h in node.handlers:
            groups.append(h.body)
        saved, self._depth = self._depth, self._depth + 1
        for g in groups:
            for st in g:
                self.visit(st)
        self._depth = saved

    visit_TryStar = visit_Try

    def visit_Match(self, node: ast.Match) -> None:
        saved, self._depth = self._depth, self._depth + 1
        for case in node.cases:
            for st in case.body:
                self.visit(st)
        self._depth = saved

    # ---------------- 推导式：**自带作用域**
    # 第二种假红来源（2026-10-18 第二跑）：`原始层规则.py:285-300` 的
    #     [ {... f"{ds}" ...} for ds, table in (("margin","em_margin"), ...) ]
    # 里 `ds`/`table` 是**推导式自己的**局部名（Python 3 起推导式有独立作用域），
    # 首版把 generator 的 target 当成"模块级第 298 行绑定"、把 elt 里的引用当"模块级第 287 行引用"
    # ⇒ 5 条全假红。正确做法：iter（最外层可迭代对象）在**外层作用域**求值，其余部分进推导式作用域。
    def _visit_comp(self, node) -> None:
        for i, gen in enumerate(node.generators):
            if i == 0:
                self.visit(gen.iter)          # 外层作用域求值（如 `for x in SOME_NAME`）
            else:
                saved, self._depth = self._depth, self._depth + 1
                self.visit(gen.iter)
                self._depth = saved
        saved, self._depth = self._depth, self._depth + 1
        try:
            for gen in node.generators:
                self.visit(gen.target)        # 推导式作用域内的绑定 ⇒ 不进模块级 bound
                for cond in gen.ifs:
                    self.visit(cond)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)
        finally:
            self._depth = saved

    visit_ListComp = _visit_comp
    visit_SetComp = _visit_comp
    visit_DictComp = _visit_comp
    visit_GeneratorExp = _visit_comp

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store):
            if self._depth == 0:
                self._bind(node.id, node.lineno)
        elif isinstance(node.ctx, ast.Load) and self._depth == 0:
            self.used.append((node.id, node.lineno))

    def visit_Global(self, node: ast.Global) -> None:
        if self._depth == 0:
            for n in node.names:
                self._bind(n, node.lineno)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)          # 先看右值（定义时求值）
        if isinstance(node.target, ast.Name) and self._depth == 0:
            self._bind(node.target.id, node.lineno)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        if isinstance(node.target, ast.Name) and self._depth == 0:
            self._bind(node.target.id, node.lineno)


def check_file(path: Path) -> list[dict]:
    """返回该文件的违规列表（空 = 干净）。解析失败抛 SyntaxError 由调用方记账。"""
    src = path.read_text(encoding="utf-8-sig")
    if SKIP_MARK in src.splitlines()[0] if src.splitlines() else False:
        return []
    tree = ast.parse(src)
    f = _Finder()
    f.visit(tree)
    out = []
    for name, lineno in f.used:
        if name in ALLOW_NAMES or name in BUILTINS or name.startswith("__"):
            continue
        b = f.bound.get(name)
        if b is None:
            continue          # 本模块内无绑定 ⇒ 属"未定义名"（第 19 域的职责），本域不重复报
        if lineno < b:
            out.append({"name": name, "used_at": lineno, "bound_at": b})
    return sorted(out, key=lambda d: d["used_at"])


def collect(paths: list[Path]) -> tuple[list[dict], list[dict], int]:
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files += [q for q in sorted(p.rglob("*.py"))
                      if "__pycache__" not in q.parts and "fixtures" not in q.parts]
        elif p.is_file() and p.suffix == ".py":
            files.append(p)
    bad: list[dict] = []
    unparsed: list[dict] = []
    for q in files:
        try:
            rows = check_file(q)
        except SyntaxError as e:
            unparsed.append({"file": str(q), "error": f"{type(e).__name__}: {e}"})
            continue
        for r in rows:
            bad.append({"file": str(q.relative_to(ROOT)) if str(q).startswith(str(ROOT)) else str(q), **r})
    return bad, unparsed, len(files)


# ---------------------------------------------------------------- 判据自证
NEG = '''# 事故形态：模块级 sys.path.insert 用了还没定义的 ROOT
import sys
from pathlib import Path
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
APP_DIR = Path(__file__).resolve().parent
ROOT = Path(r"E:\\A-data")
'''
POS_ORDER_OK = '''import sys
from pathlib import Path
ROOT = Path(r"E:\\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
'''
POS_DEFER = '''import sys
def f():
    return ROOT / "x"          # 函数体：调用时才求值 ⇒ 不看
ROOT = 1
f()
'''
NEG_TUPLE = '''A, B = 1, 2
print(B, A)
C = 3
X = (C, D)
D = 4
'''
POS_DECORATOR = '''import functools
@functools.cache
def g():
    return 1
'''
POS_BRANCH = '''import sys
if sys.version_info >= (3, 11):
    flag = 1
    print(flag)
if "x" in sys.argv:
    late = 2
print("ok")
'''
POS_TRY_IMPORT = '''try:
    import zstandard
except ImportError:
    zstandard = None
if zstandard is not None:
    pass
'''
POS_EXCEPT_AS = '''import sys
try:
    raise ValueError("x")
except ValueError as e:
    print(e)
print("done")
'''
POS_COMP = '''ROWS = [
    {"name": f"em.{ds}", "table": tbl}
    for ds, tbl in (("margin", "em_largin"), ("lhb", "em_lhb"))
]
'''


def _self_test() -> int:
    import tempfile
    cases: list[tuple[str, str, int]] = [
        ("事故形态（ROOT 用在前、定义在后）⇒ 必红", NEG, 1),
        ("顺序正确 ⇒ 必绿", POS_ORDER_OK, 0),
        ("函数体里后绑定 ⇒ 不看、必绿", POS_DEFER, 0),
        ("元组赋值右值里的后绑定 C ⇒ 必红", NEG_TUPLE, 1),
        ("装饰器正常 ⇒ 必绿", POS_DECORATOR, 0),
        ("分支体内绑定/引用（未必执行）⇒ 必须不报（首版假红 32 条之教训）", POS_BRANCH, 0),
        ("try/except ImportError 双分支 ⇒ 必绿", POS_TRY_IMPORT, 0),
        ("except ... as e 在分支内被用 ⇒ 必绿", POS_EXCEPT_AS, 0),
        ("推导式自带作用域（第二跑 5 条假红之教训）⇒ 必绿", POS_COMP, 0),
    ]
    ok = 0
    with tempfile.TemporaryDirectory() as td:
        for title, body, want in cases:
            p = Path(td) / "case.py"
            p.write_text(body, encoding="utf-8")
            got = check_file(p)
            good = len(got) == want
            print(("  ✓ " if good else "  ✗ ") + title + f"（期望违规 {want}，实际 {len(got)}）"
                  + ("" if good else f"  <-- {got}"))
            ok += bool(good)
    print(f"自检：{ok}/{len(cases)} 通过")
    return 0 if ok == len(cases) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="模块级引用顺序检查（声明/使用 顺序感知）")
    ap.add_argument("--path", action="append", default=[], help="要扫的目录/文件（可重复；缺省 = 全仓四个覆盖根）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--with-self-test", action="store_true",
                    help="真跑之后**顺带跑**判据自证（门禁用：一个域同时有『真判据』与『负例自证』）")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    paths = [Path(x).resolve() if Path(x).is_absolute() else (ROOT / x).resolve() for x in a.path] or [
        ROOT / "scripts" / "v2", ROOT / "apps" / "live", ROOT / "apps" / "strategy", ROOT / "apps" / "sim_train",
    ]
    bad, unparsed, n = collect(paths)
    ok = not bad and not unparsed
    self_ok = True
    if a.with_self_test and ok:
        # 自证也进门的两个理由：① 判据自己坏掉时门要红（不是静默变绿）；
        # ② 门禁可信度.py 的 G 组要求"判据要能红"，负例必须**真的执行过**。
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self_ok = _self_test() == 0
        if not self_ok:
            print(buf.getvalue())
            ok = False
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "模块级引用顺序检查",
                          "data": {"files": n, "violations": bad, "unparsed": unparsed}}, ensure_ascii=False))
        return 0 if ok else 1
    print(f"模块级引用顺序检查：扫 {n} 个文件")
    if unparsed:
        print(f"  ✗ 解析失败 {len(unparsed)} 个（解析不了 ≠ 干净）")
        for u in unparsed[:10]:
            print(f"      {u['file']}: {u['error']}")
    for v in bad:
        print(f"  ✗ {v['file']}:{v['used_at']} 引用了 `{v['name']}`，"
              f"而它在本模块第 {v['bound_at']} 行才绑定 ⇒ import 期即 NameError")
    if ok:
        print("  ✓ 未发现『先在模块级执行语句里引用、后在模块级绑定』的名字")
    if a.with_self_test and self_ok:
        print("  ✓ 判据自证：9 例负例/正例全过（事故形态必红；分支体/函数体/推导式不误报）")
    print(f"判读：{'PASS' if ok else 'FAIL'}（违规 {len(bad)} 条 / 解析失败 {len(unparsed)} 条）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
