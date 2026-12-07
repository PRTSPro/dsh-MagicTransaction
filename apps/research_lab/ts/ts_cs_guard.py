# -*- coding: utf-8 -*-
"""W24（2026-12-07）：ts 赛道「禁横截面」静态检查 —— 写码后、评价前拦掉 CS 因子。

## 为什么要有这个文件

W23 归因实测（`工作区\\研究工场_4h面板_20261207\\单因子归因_Pos6RangeCenterReversal_20261207.md`）：
W22 的 24 个因子里 **5 个**用跨标的分位（`factor_r1_h1_fundcrowdequalrev.py` /
`r1_h3_fundcrowdquantileshiftre.py` / `r7_h1_pos6rangecenterreversal.py` /
`r7_h2_pos6tailoccupancyfade.py` / `r7_h3_pos6extrememeanreturn.py`），
而流水线**没有任何检查** ⇒ 它们一直当合法因子在算读数、参与判档。
副作用（同因子 W23 实算）：每根只有**中位 2 个标的**持仓（10 个仓位只用 2 个）、
费用 8.77%、净 −14.97%；去掉 CS rank 后费用 1.42%、净 −1.65%。

## 口径（与面板布局绑定，写成常量）

`ts_core_eval.load_panel` 硬性要求 index = **MultiIndex(instrument, datetime)**
⇒ `level 0 / -2 / "instrument"` = 逐标的（合法）；`level 1 / -1 / "datetime"` = 同一时刻。

**判废的三类模式**（全部只看 AST 的**调用**，注释/字符串里的 "rank" 不算 ⇒ 不误伤）：

1. `groupby(<时刻层>)…` —— **任何**按时刻分组都算：分组本身就是跨标的
   （rank / transform("count") / agg … 都一样；W23 的 5 个文件用的是
   `level=1` / `level=-1` / 变量 `dt_level` / 变量 `datetime_level` 四种写法）。
2. 对 `unstack/pivot` 出来的「时刻×标的」宽表做 `rank(axis=1)`（按行 = 按时刻跨标的排序）。
3. 对上述宽表再 `groupby`（此时索引只剩时刻一个层 ⇒ 仍是跨标的）。

**不误伤**（回归里钉住）：`groupby(level=0/"instrument")` 下的 `rolling/shift/transform`、
`groupby(level=0).transform(lambda s: s.rolling(N).rank(pct=True))`（自身历史分位）、
`pd.Series(window).rank()`（rolling.apply 里对**单标的窗口**排序）、面板现成的 `$*_pct` 列。

## 诚实边界（抓不到的绕路写法）

`scipy.stats.rankdata`；把值 reshape 成宽表后用 numpy `argsort`/`argsort().argsort()`
自己造秩；`getattr(x, "rank")()`；把整个面板 cast 成别的容器再排序。
这些是**蓄意规避**，静态检查不适合做（会大量误伤），交给人工审查 —— W24 报告「未验证」节登记。
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Iterable, Sequence

#: 面板 index 的缺省布局（`ts_core_eval.load_panel` 的硬性要求）
DEFAULT_INDEX_NAMES = ("instrument", "datetime")

#: 层名 → 语义。只要解析出的层是「时刻」⇒ 跨标的；是「标的」⇒ 逐标的（合法）。
TIME_NAMES = frozenset({"datetime", "date", "time", "ts", "timestamp", "dt", "bar_time", "period"})
INST_NAMES = frozenset({"instrument", "symbol", "sym", "code", "ticker", "asset", "contract"})

#: 宽表算子：结果行 = 时刻、列 = 标的（`unstack(<时刻层>)` / 缺省 unstack 都落这里）
WIDE_CALLS = frozenset({"unstack", "pivot", "pivot_table"})

TIME = "time"
INST = "inst"
TIME_ROWS = "time_rows"     # 行=时刻、列=标的
INST_ROWS = "inst_rows"     # 行=标的、列=时刻


# ------------------------------------------------------------------ 结果对象
@dataclass
class CsViolation:
    """一处违规：行号 + 判词 + **改哪一行**的建议。"""

    lineno: int
    kind: str                 # groupby_time | wide_groupby | rank_axis
    snippet: str
    hint: str

    def to_dict(self) -> dict:
        return {"line": int(self.lineno), "kind": self.kind,
                "snippet": self.snippet[:160], "hint": self.hint[:240]}


@dataclass
class CsVerdict:
    violations: list[CsViolation] = field(default_factory=list)
    n_groupby: int = 0
    n_rank: int = 0
    parse_error: str = ""

    @property
    def clean(self) -> bool:
        return not self.violations

    def message(self, limit: int = 3) -> str:
        """给 `code()` 自愈循环的错误文本（<1200 字，因为它会被 `err[-1200:]` 截尾）。"""
        if self.parse_error:
            return f"源码解析失败（{self.parse_error}）"
        if not self.violations:
            return ""
        vs = self.violations
        head = (f"[CS_VIOLATION] 横截面违规 {len(vs)} 处 —— 本赛道只做**单标的时序**："
                "跨 instrument 排序/分组即判废（不评价、不进 SOTA/因子库/判档）。")
        rows = []
        for v in vs[:limit]:
            rows.append(f"- 第 {v.lineno} 行 [{v.kind}]：`{v.snippet}`\n  改法：{v.hint}")
        if len(vs) > limit:
            rows.append(f"- （还有 {len(vs) - limit} 处同类，按同样方式改）")
        return "\n".join([head] + rows)


# ------------------------------------------------------------------ 小工具
def _name_kind(name: str) -> set[str]:
    n = str(name or "").strip().lower()
    if n in TIME_NAMES:
        return {TIME}
    if n in INST_NAMES:
        return {INST}
    return set()


def _pos_kind(pos: int, names: Sequence[str]) -> set[str]:
    names = list(names or DEFAULT_INDEX_NAMES)
    if not names:
        return set()
    p = int(pos)
    if p < 0:
        p += len(names)
    if 0 <= p < len(names):
        return _name_kind(str(names[p]))
    return set()


def _expr_kinds(node, env: dict, names: Sequence[str], depth: int = 0) -> set[str]:
    """把「层参数表达式」解析成语义集合（{time} / {inst} / 空=解析不出）。

    认：整数常量（按 index_names 位置换算）/ 字符串层名 / 局部变量（赋值回看）/
    三元表达式（两支取并）/ **函数调用的字符串实参**（`_get_index_level(index, "datetime", 1)`
    这种「按名字取层」的写法，取里面的 `"datetime"`）。
    """
    if node is None or depth > 6:
        return set()
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return set()
        if isinstance(node.value, int):
            return _pos_kind(int(node.value), names)
        if isinstance(node.value, str):
            return _name_kind(node.value)
        return set()
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = node.operand
        if isinstance(v, ast.Constant) and isinstance(v.value, int) and not isinstance(v.value, bool):
            return _pos_kind(-int(v.value), names)
        return set()
    if isinstance(node, ast.Name):
        return set(env.get(node.id) or set())
    if isinstance(node, ast.IfExp):
        return (_expr_kinds(node.body, env, names, depth + 1)
                | _expr_kinds(node.orelse, env, names, depth + 1))
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        # `groupby(level=[1])` / `level=("datetime",)` 这类层列表同样要认出来
        out_l: set[str] = set()
        for e in node.elts:
            out_l |= _expr_kinds(e, env, names, depth + 1)
        return out_l
    if isinstance(node, ast.BinOp):
        return (_expr_kinds(node.left, env, names, depth + 1)
                | _expr_kinds(node.right, env, names, depth + 1))
    if isinstance(node, ast.Call):
        # 只认字符串实参：数字实参在 helper 里常是 fallback/窗口，拿去猜层会误伤。
        out: set[str] = set()
        for a in list(node.args) + [kw.value for kw in node.keywords]:
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                out |= _name_kind(a.value)
        return out
    return set()


def _flip(o: str | None) -> str | None:
    if o == TIME_ROWS:
        return INST_ROWS
    if o == INST_ROWS:
        return TIME_ROWS
    return None


def _orientation(node, orient: dict, names: Sequence[str], depth: int = 0) -> str | None:
    """宽表朝向：行=时刻（TIME_ROWS）/ 行=标的（INST_ROWS）/ None=未知。

    `s.unstack()`（缺省拆最后一层=datetime）⇒ 行=instrument ⇒ INST_ROWS；
    `s.unstack("instrument")` ⇒ 行=datetime ⇒ TIME_ROWS。
    """
    if node is None or depth > 8:
        return None
    if isinstance(node, ast.Name):
        return orient.get(node.id)
    if isinstance(node, ast.Attribute):
        if node.attr in ("T", "transpose"):
            return _flip(_orientation(node.value, orient, names, depth + 1))
        return _orientation(node.value, orient, names, depth + 1)
    if isinstance(node, ast.Subscript):
        return _orientation(node.value, orient, names, depth + 1)
    if isinstance(node, ast.Call):
        f = node.func
        if not isinstance(f, ast.Attribute):
            return None
        if f.attr in ("transpose",):
            return _flip(_orientation(f.value, orient, names, depth + 1))
        if f.attr in WIDE_CALLS:
            # 拆哪一层 ⇒ 剩下的那个是行。缺省 unstack() 拆最后一层。
            lev = None
            for kw in node.keywords:
                if kw.arg == "level":
                    lev = kw.value
            if lev is None and f.attr == "unstack" and node.args:
                lev = node.args[0]
            if lev is None:
                kinds = {TIME} if str(names[-1]).lower() in TIME_NAMES else set()
            else:
                kinds = _expr_kinds(lev, {}, names)
            if f.attr in ("pivot", "pivot_table"):
                # pivot(index=…, columns=…)：只有 columns=标的 才是「行=时刻」
                cols = None
                for kw in node.keywords:
                    if kw.arg == "columns":
                        cols = kw.value
                if cols is None:
                    return None
                return TIME_ROWS if INST in _expr_kinds(cols, {}, names) else None
            if TIME in kinds:
                return INST_ROWS
            if INST in kinds:
                return TIME_ROWS
            return None
        return _orientation(f.value, orient, names, depth + 1)
    return None


def _groupby_level_kinds(call: ast.Call, env: dict, names: Sequence[str]) -> set[str]:
    """`df.groupby(...)` 的分组层语义（level= / 位置参数 / by= / pd.Grouper(level=)）。"""
    kinds: set[str] = set()
    for kw in call.keywords:
        if kw.arg in ("level", "by"):
            kinds |= _expr_kinds(kw.value, env, names)
    if call.args:
        kinds |= _expr_kinds(call.args[0], env, names)
    for sub in ast.walk(call):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) \
                and sub.func.attr == "Grouper":
            for kw in sub.keywords:
                if kw.arg == "level":
                    kinds |= _expr_kinds(kw.value, env, names)
    return kinds


def _axis_of(call: ast.Call) -> object:
    for kw in call.keywords:
        if kw.arg == "axis":
            if isinstance(kw.value, ast.Constant):
                return kw.value.value
    return 0


def _snippet(src: str, node: ast.AST) -> str:
    try:
        seg = ast.get_source_segment(src, node) or ""
    except Exception:                                              # noqa: BLE001
        seg = ""
    seg = " ".join(str(seg).split())
    return seg[:160]


# ------------------------------------------------------------------ 作用域收集
@dataclass
class _Scope:
    name: str
    params: list[str]
    env: dict
    orient: dict
    groupby: list
    rank: list
    calls: list          # [(func_name, ast.Call)]


class _Collector(ast.NodeVisitor):
    """收集**本作用域**的绑定 / groupby / rank / 本地函数调用；不进入嵌套函数。"""

    def __init__(self, env: dict, orient: dict, names: Sequence[str]):
        self.env = env
        self.orient = orient
        self.names = names
        self.groupby: list[ast.Call] = []
        self.rank: list[ast.Call] = []
        self.calls: list[tuple[str, ast.Call]] = []
        self.nested: list[ast.FunctionDef] = []

    def visit_FunctionDef(self, node):                              # noqa: N802
        self.nested.append(node)                                    # 子作用域稍后单独分析

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):                                   # noqa: N802
        return                                                      # 不分析 lambda（见模块头边界）

    def _bind(self, target, value) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = _expr_kinds(value, self.env, self.names)
            o = _orientation(value, self.orient, self.names)
            if o:
                self.orient[target.id] = o

    def visit_Assign(self, node):                                   # noqa: N802
        for t in node.targets:
            self._bind(t, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):                                # noqa: N802
        if node.value is not None:
            self._bind(node.target, node.value)
        self.generic_visit(node)

    def visit_Call(self, node):                                     # noqa: N802
        f = node.func
        if isinstance(f, ast.Attribute):
            if f.attr == "groupby":
                self.groupby.append(node)
            elif f.attr == "rank":
                self.rank.append(node)
        elif isinstance(f, ast.Name):
            self.calls.append((f.id, node))
        self.generic_visit(node)


def _collect_scopes(fn_name: str, body: list, parent_env: dict, parent_orient: dict,
                    names: Sequence[str], out: list[_Scope]) -> None:
    env = dict(parent_env)
    orient = dict(parent_orient)
    c = _Collector(env, orient, names)
    for stmt in body:
        c.visit(stmt)
    out.append(_Scope(fn_name, [], env, orient, c.groupby, c.rank, c.calls))
    for nd in c.nested:
        _collect_scopes(nd.name, nd.body, env, orient, names, out)


# ------------------------------------------------------------------ 主入口
def check_source(src: str, index_names: Iterable[str] | None = None) -> CsVerdict:
    """静态检查因子源码；返回 `CsVerdict`（`.clean` / `.message()` / `.violations`）。"""
    names = tuple(index_names or DEFAULT_INDEX_NAMES)
    try:
        tree = ast.parse(src or "")
    except SyntaxError as e:
        return CsVerdict(parse_error=f"{type(e).__name__}: {e}")

    scopes: list[_Scope] = []
    _collect_scopes("<module>", list(tree.body), {}, {}, names, scopes)

    # 各函数形参（按作用域名索引；同名取第一个）
    params: dict[str, list[str]] = {}
    for sc in scopes:
        fndef = next((n for n in ast.walk(tree)
                      if isinstance(n, ast.FunctionDef) and n.name == sc.name), None)
        if fndef is not None:
            sc.params = [a.arg for a in (fndef.args.args or [])]
            params.setdefault(sc.name, sc.params)

    # ── 跨函数：把调用点上的「层语义」灌进形参（`_rank_cs(s, dt_level)` 这类）
    param_kinds: dict[tuple[str, str], set[str]] = {}
    for sc in scopes:
        for fname, call in sc.calls:
            if fname not in params or fname == sc.name:
                continue
            want = params[fname]
            for i, a in enumerate(call.args):
                if i < len(want):
                    param_kinds.setdefault((fname, want[i]), set()).update(
                        _expr_kinds(a, sc.env, names))
            for kw in call.keywords:
                if kw.arg in want:
                    param_kinds.setdefault((fname, kw.arg), set()).update(
                        _expr_kinds(kw.value, sc.env, names))

    verdict = CsVerdict()
    for sc in scopes:
        env = dict(sc.env)
        for p in sc.params:
            k = param_kinds.get((sc.name, p))
            if k:
                env[p] = set(k)
        for gb in sc.groupby:
            verdict.n_groupby += 1
            kinds = _groupby_level_kinds(gb, env, names)
            orient = _orientation(gb.func.value, sc.orient, names)
            hit = TIME in kinds
            kind = "groupby_time"
            if not hit and orient == TIME_ROWS:
                # 宽表（行=时刻）再分组 ⇒ 只剩时刻一个层
                hit, kind = True, "wide_groupby"
            if hit:
                verdict.violations.append(CsViolation(
                    lineno=int(getattr(gb, "lineno", 0)), kind=kind,
                    snippet=_snippet(src, gb),
                    hint=("把分组键换成 **instrument**（`groupby(level=\"instrument\")`），"
                          "并在组内用**自身历史窗口**：`s.rolling(W, min_periods=W)"
                          ".rank(pct=True)`（W 自选，如 168）；"
                          "或直接用面板现成的 `$*_pct` 列（建表时已按滚动窗口算好）。"
                          if kind == "groupby_time" else
                          "宽表（行=时刻/列=标的）上的 groupby 就是跨标的；"
                          "改回长表 + `groupby(level=\"instrument\")` + rolling。")))
        for rk in sc.rank:
            verdict.n_rank += 1
            orient = _orientation(rk.func.value, sc.orient, names)
            if orient is None:
                continue
            axis = _axis_of(rk)
            bad = ((orient == TIME_ROWS and axis in (1, "columns"))
                   or (orient == INST_ROWS and axis in (0, "index")))
            if bad:
                verdict.violations.append(CsViolation(
                    lineno=int(getattr(rk, "lineno", 0)), kind="rank_axis",
                    snippet=_snippet(src, rk),
                    hint=("这条 rank 的轴是**跨标的**的：改成按标的自身历史的 "
                          "`groupby(level=\"instrument\").transform("
                          "lambda s: s.rolling(W, min_periods=W).rank(pct=True))`。")))
    # 去重（同一行同一类只报一次）并按行号排序
    seen: set[tuple[int, str]] = set()
    uniq: list[CsViolation] = []
    for v in sorted(verdict.violations, key=lambda x: (x.lineno, x.kind)):
        key = (v.lineno, v.kind)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(v)
    verdict.violations = uniq
    return verdict


def check_file(path, index_names: Iterable[str] | None = None) -> CsVerdict:
    """读文件再查（`path.read_bytes()` 解码容错：源文件编码不对也是「跑不起来」）。"""
    from pathlib import Path
    try:
        src = Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception as e:                                          # noqa: BLE001
        return CsVerdict(parse_error=f"读不到源码：{type(e).__name__}: {e}")
    return check_source(src, index_names)
