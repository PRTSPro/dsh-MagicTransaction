# -*- coding: utf-8 -*-
"""因子扩库：**半自动转录器** —— 把参考仓 zoo 的 `compute()` 实现翻成本仓 DSL 候选定义。

为什么不用 `formula_latex` 直接翻：参考实现里**代码 ≠ 论文公式**（例如 `alpha101_001` 用
`ts_std*cond + close*(1-cond)` 的算术组合而不是 `where`，NaN 毒化行为完全不同）。
所以转录的真相源是**参考代码**，而最终裁判是**金标对拍**（`因子扩库金标.py` 用参考仓自己的
venv 跑出参考值，再与本仓 Rust 实现逐格比）。本脚本只负责"尽量自动化地把可翻的挑出来"。

用法：
    python scripts\\v2\\质检\\因子扩库转录.py --zoo qlib158
    python scripts\\v2\\质检\\因子扩库转录.py --zoo gtja191 --only alpha_001,alpha_002
输出：
    工作区\\因子系统_20261008\\_过程\\扩库候选_<zoo>.jsonl   候选定义（**尚未入库**）
    stdout                                                  可翻/跳过统计与跳过原因
"""
from __future__ import annotations

import argparse
import ast
import json
from collections import Counter
from pathlib import Path

REF_ZOO = Path(r"D:\Vibe trading\Vibe-Trading\agent\src\factors\zoo")
OUT_DIR = Path(r"E:\A-data\工作区\因子系统_20261008\_过程")

# 参考实现里的列别名 → 本仓面板列名
COLS = {
    "o": "open", "h": "high", "lo": "low", "low": "low", "l": "low",
    "c": "close", "close": "close", "open": "open", "high": "high",
    "v": "volume", "volume": "volume", "vol": "volume",
    "a": "amount", "amount": "amount", "vwap": "vwap",
}
# 参考 base.py / numpy 函数 → 本仓算子（同名可直用的在下面原样保留）
FN_MAP = {
    "safe_div": "safe_div", "div": "div", "rank": "rank", "scale": "scale",
    "zscore": "zscore", "decay_linear": "decay_linear", "delta": "delta",
    "signed_power": "signed_power", "ts_argmax": "ts_argmax", "ts_argmin": "ts_argmin",
    "ts_corr": "ts_corr", "ts_cov": "ts_cov", "ts_max": "ts_max", "ts_mean": "ts_mean",
    "ts_min": "ts_min", "ts_rank": "ts_rank", "ts_std": "ts_std", "ts_sum": "ts_sum",
    "log": "log", "log1p": "log1p", "sign": "sign", "abs": "abs", "pow": "pow",
    "sqrt": None, "exp": None, "rank_pct": None,
}
# numpy/pandas 命名空间下的函数 → 本仓算子
NP_MAP = {
    "abs": "abs", "log": "log", "log1p": "log1p", "sign": "sign",
    "power": "pow", "sqrt": None, "exp": None,
    "where": "where", "maximum": "max2", "minimum": "min2",
    "nan_to_num": None, "isnan": None,
}
# 参考实现里的**私有助手** → 本仓算子（读其定义后确认语义一致的才映射）
HELPER_MAP = {
    "_where_ternary": "where",
    "where_ternary": "where",
    "_cross_sectional_zscore": "zscore",  # 横截面 z 分 = 本仓 zscore（同 ddof/NaN 语义由金标裁决）
    "rolling_sum": "ts_sum",
    "_rolling_sum": "ts_sum",
    "rolling_mean": "ts_mean",
}
# **透传型**（值不变，只是容器/类型转换）：`float(x)`、`x.to_numpy()`、`pd.DataFrame(x)`
IDENTITY_FNS = {"float", "to_numpy", "DataFrame", "asarray", "array"}
# 递归/平滑类助手：本仓 DSL 表达不了（SMMA/Wilder 等）⇒ 明确跳过并登记原因
RECURSIVE_HELPERS = {"_sma", "_wma", "_ema", "_smma", "sma", "wma", "ema"}
# pandas 链式方法的可映射子集（`.shift(k)` → delay 等）
PANDAS_METHODS = {"shift", "diff", "abs", "astype", "rolling", "where", "notna", "isna", "fillna",
                  "sum", "mean", "std", "max", "min",
                  # 🔴 2026-10-08 review L5-A1：`to_numpy` 此前只在 IDENTITY_FNS（函数调用路径）里，
                  # 而 `x.to_numpy()` 是**方法**调用 ⇒ `_METHOD_MAP` 里查不到 ⇒ 掉进函数的
                  # "无参数" 分支被拒（实测 qlib158 30 条卡在这一条）。值是同一个视图，纯透传。
                  "to_numpy"}
ROLL_AGG = {"sum": "ts_sum", "mean": "ts_mean", "std": "ts_std", "max": "ts_max", "min": "ts_min"}
UNSUPPORTED_ATTRS = {"ewm", "apply", "pct_change", "clip"}


class Skip(Exception):
    """不可自动转录（带原因）。"""


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    raise Skip(f"无法识别的调用目标 {type(node).__name__}")


def _fmt(x) -> str:
    if isinstance(x, bool):
        return "1" if x else "0"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        s = repr(round(x, 12))
        return s
    raise Skip(f"非常量字面量 {type(x).__name__}")


class Translator:
    def __init__(self, locals_env: dict[str, ast.AST]):
        self.env = locals_env
        self.depth = 0

    def expr(self, node: ast.AST, arith: bool = False) -> str:
        if self.depth > 40:
            raise Skip("表达式展开过深（疑似自引用）")
        self.depth += 1
        try:
            return self._expr(node, arith)
        finally:
            self.depth -= 1

    def _expr(self, node: ast.AST, arith: bool) -> str:
        if isinstance(node, ast.Constant):
            return _fmt(node.value)
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.expr(self.env[node.id], arith)
            if node.id in COLS:
                return COLS[node.id]
            if node.id in ("np", "pd", "math"):
                raise Skip("命名空间被单独引用")
            raise Skip(f"未知名字 `{node.id}`")
        if isinstance(node, ast.BinOp):
            op = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}.get(type(node.op))
            if op is None:
                if isinstance(node.op, ast.Pow):
                    return f"pow({self.expr(node.left, True)}, {self.expr(node.right, True)})"
                raise Skip(f"不支持的二元运算 {type(node.op).__name__}")
            return f"({self.expr(node.left, True)} {op} {self.expr(node.right, True)})"
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                return f"neg({self.expr(node.operand, True)})"
            if isinstance(node.op, ast.UAdd):
                return self.expr(node.operand, arith)
            raise Skip(f"不支持的一元运算 {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            ops = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
                   ast.Eq: "==", ast.NotEq: "!="}
            if len(node.ops) != 1 or type(node.ops[0]) not in ops:
                raise Skip("链式/不支持比较")
            if type(node.ops[0]) is ast.NotEq:
                raise Skip("`!=` 本仓无对应算子")
            body = f"{self.expr(node.left, True)} {ops[type(node.ops[0])]} {self.expr(node.comparators[0], True)}"
            # 比较在**算术上下文**里用时，参考实现是 bool→float（False⇒0）；
            # 本仓比较产生 NaN ⇒ 必须 `to_float` 归 0，否则 NaN 会毒化整式。
            return f"to_float({body})" if arith else body
        if isinstance(node, ast.IfExp):
            # 三元：先按 `where` 试；若与金标不符，再按参考代码的实际写法（算术组合）逐一处理
            cond = self.expr(node.test, False)
            a = self.expr(node.body, False)
            b = self.expr(node.orelse, False)
            return f"where({cond}, {a}, {b})"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in UNSUPPORTED_ATTRS:
                raise Skip(f"依赖 pandas 链式方法 `.{node.func.attr}`（本仓无对应语义）")
            # ① pandas 链式：`X.rolling(n).mean()` / `X.shift(k)` / `X.abs()` / `X.astype(...)`
            if isinstance(node.func, ast.Attribute) and node.func.attr in PANDAS_METHODS:
                m = node.func.attr
                base = self.expr(node.func.value, True if m != "rolling" else False)
                if m == "shift":
                    k = self.expr(node.args[0], False) if node.args else "1"
                    return f"delay({base}, {k})"
                if m == "diff":
                    return f"delta({base}, 1)"
                if m == "abs":
                    return f"abs({base})"
                if m == "astype":
                    return base  # 类型转换对本仓无意义
                if m == "notna":
                    return f"to_float(le({base}, 1e300))"  # 仅近似；真值由金标裁决
                if m == "isna" or m == "fillna":
                    raise Skip(f"`.{m}` 本仓无对应（NaN 语义不同）")
                if m == "where":
                    return f"where({self.expr(node.args[0], False)}, {base}, {self.expr(node.args[1], False)})"
                if m == "rolling":
                    # ⚠️ `min_periods` 必须核对：本仓引擎一律 `min_periods = n`（设计口径），
                    # 部分窗口（如 `rolling(60, min_periods=30)`）**无法表达** ⇒ 不许静默翻成全窗
                    # （实测踩到：gtja191_025/033 的 `rolling(60, min_periods=30).sum()` 被翻成
                    #  `ts_sum(...,60)` ⇒ 暖机多 30 天、金标两侧 NaN 模式不一致）。
                    # 🔴 2026-10-08 review L5-A1：**关键字写法 `rolling(window=N)` 此前被拒**
                    # （`node.args` 为空 ⇒ 报"无窗口参数"），而参考仓里也有这种写法 ⇒
                    # 可转却被静默丢掉。窗口来源 = 第一个位置参数 或 `window=` 关键字。
                    win_raw = None
                    for kw in node.keywords:
                        if kw.arg == "window":
                            win_raw = kw.value
                    if win_raw is None:
                        if not node.args:
                            raise Skip("`rolling()` 无窗口参数（位置参数与 window= 都没给）")
                        win_raw = node.args[0]
                    if not (isinstance(win_raw, ast.Constant) and isinstance(win_raw.value, int)):
                        raise Skip("`rolling(非字面量窗口)`")
                    for kw in node.keywords:
                        if kw.arg == "min_periods":
                            mp = kw.value
                            if not (isinstance(mp, ast.Constant) and isinstance(mp.value, int)):
                                raise Skip("`min_periods` 非字面量")
                            if mp.value < win_raw.value:
                                raise Skip(
                                    f"部分窗口 min_periods={mp.value} < n={win_raw.value}"
                                    "（本仓引擎 min_periods=n，无法表达）"
                                )
                            if mp.value > win_raw.value:
                                raise Skip(f"min_periods={mp.value} > n（异常写法）")
                    inner = self.expr(node.func.value, False)
                    win = self.expr(win_raw, False)
                    return f"__ROLL__({inner}, {win})"
                if m in ROLL_AGG:
                    base2 = self.expr(node.func.value, False)
                    if not (base2.startswith("__ROLL__(") and base2.endswith(")")):
                        raise Skip(f"`.{m}()` 不接在 rolling 后（语义不明）")
                    inner = base2[len("__ROLL__(") : -1]
                    return f"{ROLL_AGG[m]}({inner})"
                if m == "to_numpy":
                    # 值不变（pandas → numpy 视图），纯透传
                    return self.expr(node.func.value, True)
                if m == "pct_change":
                    # `x.pct_change(fill_method=None)` = x/x.shift(1) − 1（本仓 / 即 safe_div）
                    base = self.expr(node.func.value, True)
                    return f"(safe_div({base}, delay({base}, 1)) - 1)"
            name = _call_name(node.func)
            if name in RECURSIVE_HELPERS:
                raise Skip(f"递归平滑助手 `{name}`（DSL 无对应）")
            args = [self.expr(a, False) for a in node.args]
            if name in IDENTITY_FNS and name not in ("float",):
                # `pd.DataFrame(x)` / `x.to_numpy()` —— 取首个参数透传
                if not args:
                    # `x.to_numpy()` 的"参数"其实是**接收者**（ast.Attribute 的 value）——
                    # 方法调用路径没接住时（映射表漏项）在此兜底，避免把它当成"无参数"拒掉。
                    if isinstance(node.func, ast.Attribute):
                        return self.expr(node.func.value, True)
                    raise Skip(f"`{name}()` 无参数")
                return args[0]
            if name == "float":
                # Python 内建 float(x)：数值转换，对 float 面板值是恒等
                if len(args) != 1:
                    raise Skip("`float()` 参数数不符")
                return args[0]
            if name in HELPER_MAP:
                mapped = HELPER_MAP[name]
            elif name in FN_MAP:
                mapped = FN_MAP[name]
            elif name in NP_MAP:
                mapped = NP_MAP[name]
            else:
                raise Skip(f"未知函数 `{name}`")
            if mapped is None:
                raise Skip(f"函数 `{name}` 本仓无对应算子")
            return f"{mapped}({', '.join(args)})"
        if isinstance(node, ast.Subscript):
            # `panel["close"]` / `dict["key"]`：只有"面板取列"能映射
            src = node.value
            key = node.slice
            if isinstance(src, ast.Name) and isinstance(key, ast.Constant) and isinstance(key.value, str):
                col = key.value
                if col in COLS:
                    return COLS[col]
                if col in ("returns",):
                    return "returns"
                raise Skip(f"面板列 `{col}` 本仓没有")
            raise Skip("下标/切片（非面板取列）")
        if isinstance(node, ast.Attribute):
            raise Skip(f"属性访问 `.{(node).attr}`")
        raise Skip(f"不支持的语法节点 {type(node).__name__}")


def parse_module(path: Path) -> tuple[dict, ast.FunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    meta: dict = {}
    fn: ast.FunctionDef | None = None
    for n in tree.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == "__alpha_meta__":
                    try:
                        meta = ast.literal_eval(n.value)
                    except Exception:
                        meta = {}
        if isinstance(n, ast.FunctionDef) and n.name == "compute":
            fn = n
    if fn is None:
        raise Skip("没有 compute()")
    return meta, fn


def translate_module(path: Path, zoo: str) -> dict:
    meta, fn = parse_module(path)
    env: dict[str, ast.AST] = {}
    ret: ast.AST | None = None
    for st in fn.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            env[st.targets[0].id] = st.value
        elif isinstance(st, ast.Return) and st.value is not None:
            ret = st.value
    if ret is None:
        raise Skip("compute() 没有 return 表达式")
    t = Translator(env)
    formula = t.expr(ret, False)
    aid = meta.get("id") or f"{zoo}_{path.stem}"
    # ⚠️ `columns_required` 必须**从转录后的公式反推**，不能照抄参考 meta：
    # 参考声明的列可能被我们的等价改写消掉了（例如把 panel['open'] 换成别名），
    # 而本仓静态门会判"声明了但公式没引用" = 冗余（FAIL）。
    import re as _re

    used = set(_re.findall(r"\b(open|high|low|close|volume|amount|vwap)\b", formula))
    cols = sorted(used)  # 只要公式真引用的（冗余声明会被静态门判 FAIL）
    return {
        "id": aid,
        "zoo": zoo,
        "theme": meta.get("theme") or [],
        "formula_text": formula,
        "formula_latex": meta.get("formula_latex") or "",
        "columns_required": cols,
        "universe": ["ashare"],
        "frequency": ["day"],
        "decay_horizon": int(meta.get("decay_horizon") or 1),
        "min_warmup_bars": int(meta.get("min_warmup_bars") or 0),
        "source": f"参考实现 {path.relative_to(REF_ZOO.parent.parent.parent)}",
        "notes": "由 因子扩库转录.py 从参考 compute() 自动转录；**须过金标对拍才算数**",
    }


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子扩库转录")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="参考 zoo → 本仓 DSL 半自动转录")
    ap.add_argument("--zoo", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    only = set(x for x in a.only.split(",") if x)

    d = REF_ZOO / a.zoo
    files = sorted(d.glob("*.py"))
    ok: list[dict] = []
    skip: list[tuple[str, str]] = []
    for f in files:
        if only and f.stem not in only and f"{a.zoo}_{f.stem}" not in only:
            continue
        try:
            rec = translate_module(f, a.zoo)
            ok.append(rec)
        except Skip as e:
            skip.append((f.stem, str(e)))
        except Exception as e:  # noqa: BLE001
            skip.append((f.stem, f"{type(e).__name__}: {e}"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outp = OUT_DIR / f"扩库候选_{a.zoo}.jsonl"
    outp.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ok), encoding="utf-8"
    )
    print(f"{a.zoo}: 可转录 {len(ok)} / 参照 {len(files)}（跳过 {len(skip)}）→ {outp}")
    # 🔴 2026-10-08 review L5-A1：**跳过清单落盘**（此前只 print 前 8 类，其余静默）。
    # 且原因统计原先 `r.split("`")[0]` ⇒ 以反引号开头的理由（如 "`rolling()` 无窗口参数"）
    # 被截成**空串**，打印出来是一行没有信息量的 `跳过原因 ×30: `。
    skipf = OUT_DIR / f"扩库跳过_{a.zoo}.jsonl"
    skipf.write_text(
        "".join(json.dumps({"id": n, "reason": r}, ensure_ascii=False) + "\n" for n, r in skip),
        encoding="utf-8",
    )
    print(f"  跳过清单（{len(skip)} 条，含完整原因）→ {skipf}")
    reasons = Counter(r for _, r in skip)
    for r, c in reasons.most_common(8):
        print(f"  跳过原因 ×{c}: {r[:110]}")
    if skip[:3]:
        print("  例:", "; ".join(f"{n}→{r[:60]}" for n, r in skip[:3]))
    return 0


if __name__ == "__main__":
    raise SystemExit(_LOG.run(main))
