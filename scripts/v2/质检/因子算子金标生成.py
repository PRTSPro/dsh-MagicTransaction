# -*- coding: utf-8 -*-
"""因子算子金标生成器 —— **设计 §10 第二层验收（算子边界 oracle）**。

为什么需要它：金标层（23 条 alpha）只覆盖"被用到的算子组合"，
算子里那些**边界语义**（NaN 位置、窗口边缘、并列、恒值窗口、除零、d=0、±inf）
在 462 个因子里迟早会被踩到 —— 这一层把每个算子的边界用**独立实现**（pandas/numpy）钉死。

契约（本仓口径，与参考仓 `agent/src/factors/base.py` 对齐处已在 `alpha/LICENSE-NOTICE.md` 登记）：
  · 窗口类 `min_periods = n`（窗口含任何 NaN ⇒ NaN）；前 n-1 行 NaN
  · 横截面类只对**非 NaN** 元素排序，NaN 保持 NaN
  · `ts_std` ddof=1，**恒值窗口精确 0**；`ts_corr` 恒值窗口 ⇒ NaN；`ts_cov` 恒值窗口 ⇒ **0**
  · `zscore` ddof=1，有效数 <2 或恒值 ⇒ 全 NaN；`scale` = x/Σ|x|，Σ|x| ≤ 0 ⇒ 全 NaN
  · `safe_div` = x/(y + 1e-12·sign(y))，y==0 ⇒ NaN（**与参考仓同式**）
  · `sign`/`signed_power` 用 **np.sign 语义**（`sign(0)=0`，不是 `f64::signum(0)=1`）
  · 比较门：任一操作数 NaN ⇒ **NaN**（本仓有意偏离 pandas 的 False→0.0，见 LICENSE-NOTICE）
  · `delay(x, 0)` ⇒ 全 NaN（禁前视双保险）；±inf 一律归 NaN

用法：`python scripts\\v2\\质检\\因子算子金标生成.py`（写 `alpha\\fixtures\\ops\\oracle.json`）
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(r"E:\A-data")
OUT = ROOT / "scripts" / "md_tools" / "alpha" / "fixtures" / "ops" / "oracle.json"

EPS = 1e-12


# ─────────────────────────────────────────────── 契约实现（独立于 Rust，逐条照上面的口径写）

def san(a):
    a = np.asarray(a, dtype=float).copy()
    a[~np.isfinite(a)] = np.nan
    return a


def elem(x, f):
    return san(np.vectorize(f, otypes=[float])(x))


def elem2(x, y, f):
    out = np.full(np.broadcast(x, y).shape, np.nan)
    xb, yb = np.broadcast_arrays(x, y)
    for i in np.ndindex(out.shape):
        a, b = xb[i], yb[i]
        if not (np.isnan(a) or np.isnan(b)):
            out[i] = f(a, b)
    return san(out)


def per_date(x, f):
    out = np.full(x.shape, np.nan)
    for d in range(x.shape[1]):
        out[:, d] = f(x[:, d])
    return out


def roll(x, n, f, need_window=True):
    out = np.full(x.shape, np.nan)
    if n == 0:
        return out
    for c in range(x.shape[0]):
        for d in range(n - 1, x.shape[1]):
            w = x[c, d + 1 - n : d + 1]
            if need_window and np.isnan(w).any():
                continue
            out[c, d] = f(w)
    return san(out)


def np_sign(a):
    return elem(a, lambda v: 0.0 if v == 0.0 else (1.0 if v > 0.0 else -1.0))


# ─────────────────────────────────────────────── 输入面板

P = {
    "basic": [[1.0, 2.0, 3.0, float("nan"), 5.0, 6.0],
              [float("nan"), 4.0, 4.0, 1.0, 2.0, 3.0]],
    "const": [[0.4, 0.4, 0.4, 0.4, 0.4],
              [1.0, 2.0, 3.0, 4.0, 5.0]],
    "const6": [[0.4, 0.4, 0.4, 0.4, 0.4, 0.4],
               [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]],
    "zero": [[0.0, -1.0, 2.0, -3.0],
             [1.0, 0.0, 0.0, 4.0]],
    "pair": [[1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
             [2.0, 4.0, 6.0, 8.0, 10.0, 12.0]],
    "cnt": [[0.0, 1.0, 2.0, float("nan"), 3.0, 4.0]],
}


def A(name):
    return np.array(P[name], dtype=float)


CASES: list[dict] = []


def _clean(row):
    return [None if (v != v) else float(v) for v in row]


def case(op, formula, inputs, expect, why):
    # 夹具里**不允许出现 ±inf**：JSON 会写成非标准的 `Infinity`，Rust 侧 serde_json 解析不了；
    # 而真实面板本来也不含 inf（`build-biz` 过滤不可能值 + 引擎 ±inf 归 NaN）。
    # "±inf ⇒ NaN" 由 `pow` 溢出用例单独覆盖（结果侧验证）。
    for name, val in inputs.items():
        assert all(np.isfinite(v) for v in np.asarray(val, dtype=float).ravel() if not np.isnan(v)), \
            f"{name} 含 inf"
    exp = np.atleast_2d(expect)
    CASES.append({
        "op": op,
        "formula": formula,
        "inputs": {k: [_clean(row) for row in val] for k, val in inputs.items()},
        "expect": [_clean(row) for row in exp],
        "why": why,
    })



def build() -> None:
    b, cb, c6, z, pr, cn = A("basic"), A("const"), A("const6"), A("zero"), A("pair"), A("cnt")

    # ── 横截面
    case("rank", "rank(x)", {"x": b},
         per_date(b, lambda col: pd.Series(col).rank(pct=True, method="average").to_numpy()),
         "含 NaN 的截面：只对非 NaN 排序、pct 分母=有效数")
    case("rank", "rank(x)", {"x": np.array([[1.0], [1.0], [2.0]])},
         per_date(np.array([[1.0], [1.0], [2.0]]),
                  lambda col: pd.Series(col).rank(pct=True, method="average").to_numpy()),
         "并列取平均秩")

    def zs(col):
        v = col[~np.isnan(col)]
        if len(v) < 2 or np.all(v == v[0]):
            return np.full(col.shape, np.nan)
        m, s = v.mean(), v.std(ddof=1)
        return np.where(np.isnan(col), np.nan, (col - m) / s)

    case("zscore", "zscore(x)", {"x": b}, per_date(b, zs), "NaN 保持 NaN；ddof=1")
    case("zscore", "zscore(x)", {"x": cb}, per_date(cb, zs), "恒值截面 ⇒ 全 NaN（不能留 1e-17 残差）")

    def sc(col):
        s = np.nansum(np.abs(col))
        if not np.isfinite(s) or s <= 0:
            return np.full(col.shape, np.nan)
        return np.where(np.isnan(col), np.nan, col / s)

    case("scale", "scale(x)", {"x": b}, per_date(b, sc), "L1 归一 = x/Σ|x|；NaN 保持")
    case("scale", "scale(x)", {"x": np.array([[0.0, 0.0], [0.0, 0.0]])},
         per_date(np.array([[0.0, 0.0], [0.0, 0.0]]), sc), "Σ|x| = 0 ⇒ 全 NaN")

    # ── 时序滚动
    case("ts_mean", "ts_mean(x, 3)", {"x": b}, roll(b, 3, lambda w: w.mean()),
         "窗口含 NaN ⇒ NaN；前 n-1 行 NaN")
    case("ts_sum", "ts_sum(x, 3)", {"x": b}, roll(b, 3, lambda w: w.sum()), "同 ts_mean 的窗口口径")
    case("ts_max", "ts_max(x, 3)", {"x": b}, roll(b, 3, lambda w: w.max()), "")
    case("ts_min", "ts_min(x, 3)", {"x": b}, roll(b, 3, lambda w: w.min()), "")

    def std(w):
        return 0.0 if np.all(w == w[0]) else w.std(ddof=1)

    case("ts_std", "ts_std(x, 3)", {"x": b}, roll(b, 3, std), "ddof=1")
    case("ts_std", "ts_std(x, 3)", {"x": cb}, roll(cb, 3, std),
         "**恒值窗口 ⇒ 精确 0**（不是 1e-17 的抵消残差）")
    case("ts_std", "ts_std(x, 1)", {"x": b}, roll(b, 1, lambda w: float("nan")),
         "n=1 时样本标准差无定义 ⇒ NaN")

    case("ts_rank", "ts_rank(x, 4)", {"x": b},
         roll(b, 4, lambda w: (np.sum(w < w[-1]) + 0.5 * (np.sum(w == w[-1]) + 1)) / len(w)),
         "窗口末值的百分位秩（平均秩）")
    case("ts_argmax", "ts_argmax(x, 4)", {"x": b}, roll(b, 4, lambda w: float(np.argmax(w))),
         "0 基、从窗口起点数；并列取最早（np.argmax 语义）")
    case("ts_argmin", "ts_argmin(x, 4)", {"x": b}, roll(b, 4, lambda w: float(np.argmin(w))), "")
    case("decay_linear", "decay_linear(x, 4)", {"x": b},
         roll(b, 4, lambda w: float(np.dot(w, np.arange(len(w), 0, -1)) / np.arange(1, len(w) + 1).sum())),
         "权重 n-i（i=0 最旧）归一化")

    def cov(wx, wy, corr):
        if np.all(wx == wx[0]) or np.all(wy == wy[0]):
            return float("nan") if corr else 0.0
        mx, my = wx.mean(), wy.mean()
        c = float(np.sum((wx - mx) * (wy - my)) / (len(wx) - 1))
        if not corr:
            return c
        sx, sy = wx.std(ddof=1), wy.std(ddof=1)
        return c / (sx * sy) if sx > 0 and sy > 0 else float("nan")

    def cc(x, y, n, corr):
        out = np.full(x.shape, np.nan)
        for c in range(x.shape[0]):
            for d in range(n - 1, x.shape[1]):
                wx, wy = x[c, d + 1 - n : d + 1], y[c, d + 1 - n : d + 1]
                if np.isnan(wx).any() or np.isnan(wy).any():
                    continue
                out[c, d] = cov(wx, wy, corr)
        return san(out)

    case("ts_corr", "ts_corr(x, y, 4)", {"x": pr, "y": pr}, cc(pr, pr, 4, True), "完全正相关 ⇒ 1")
    case("ts_corr", "ts_corr(x, y, 4)", {"x": c6, "y": pr}, cc(c6, pr, 4, True),
         "**x 有恒值码 ⇒ 该码相关系数无定义 ⇒ NaN**（不是 0、也不是有限数）")
    case("ts_cov", "ts_cov(x, y, 4)", {"x": pr, "y": pr}, cc(pr, pr, 4, False), "ddof=1")
    case("ts_cov", "ts_cov(x, y, 4)", {"x": c6, "y": pr}, cc(c6, pr, 4, False),
         "**恒值序列的协方差精确为 0**（与 corr 的 NaN 区别对待）")

    # ── 位移/差分/收益
    def delay(x, d):
        out = np.full(x.shape, np.nan)
        if d == 0 or d > x.shape[1]:
            return out
        out[:, d:] = x[:, : x.shape[1] - d]
        return out

    case("delay", "delay(x, 2)", {"x": b}, delay(b, 2), "前 d 行 NaN")
    case("delay", "delay(x, 0)", {"x": b}, np.full(b.shape, np.nan), "d=0 非法（禁前视双保险）⇒ 全 NaN")
    case("delta", "delta(x, 2)", {"x": b},
         elem2(b, delay(b, 2), lambda u, v: u - v), "x - delay(x,d)，NaN 传播")
    case("returns", "returns", {"close": cn},
         elem2(cn, delay(cn, 1), lambda u, v: float("nan") if v == 0 else u / v - 1.0),
         "close/close.shift(1)-1；前值为 0 ⇒ NaN；±inf ⇒ NaN")

    # ── 逐元素
    case("abs", "abs(x)", {"x": z}, elem(z, abs), "")
    case("neg", "neg(x)", {"x": z}, elem(z, lambda v: -v), "")
    case("sign", "sign(x)", {"x": z}, np_sign(z), "**np.sign：sign(0)=0**（不是 signum(0)=1）")
    case("log", "log(x)", {"x": z}, elem(z, lambda v: np.log(v) if v > 0 else np.nan), "x≤0 ⇒ NaN")
    case("log1p", "log1p(x)", {"x": z}, elem(z, lambda v: np.log1p(v) if v > -1 else np.nan), "x≤-1 ⇒ NaN")
    case("to_float", "to_float(x)", {"x": b},
         elem(b, lambda v: 0.0 if np.isnan(v) else v), "pandas astype(float)：NaN ⇒ 0.0")
    case("signed_power", "signed_power(x, 2)", {"x": z},
         elem2(z, np.full(z.shape, 2.0), lambda u, p: (0.0 if u == 0 else np.sign(u)) * abs(u) ** p), "")
    case("signed_power", "signed_power(x, 0)", {"x": z},
         elem2(z, np.full(z.shape, 0.0), lambda u, p: (0.0 if u == 0 else np.sign(u)) * abs(u) ** p),
         "**x=0 且 p=0 ⇒ 0**（np.sign(0)=0；f64::signum 会给 1）")
    case("pow", "pow(x, 2)", {"x": z}, elem2(z, np.full(z.shape, 2.0), lambda u, p: u**p), "")
    case("pow", "pow(x, 0.5)", {"x": z},
         elem2(z, np.full(z.shape, 0.5), lambda u, p: float("nan") if (u < 0 and p != int(p)) else u**p),
         "负底数 + 非整数指数 ⇒ NaN")
    case("pow", "pow(x, 400)", {"x": np.array([[10.0, -10.0]])},
         san(np.power(np.array([[10.0, -10.0]]), 400)),
         "**溢出 ⇒ ±inf ⇒ NaN**（`sanitize` 全局把 ±inf 归 NaN）")
    case("mul", "mul(x, y)", {"x": np.array([[1e300, 1e300]]), "y": np.array([[1e300, 0.0]])},
         elem2(np.array([[1e300, 1e300]]), np.array([[1e300, 0.0]]), lambda u, v: u * v),
         "乘法溢出 ⇒ inf ⇒ NaN")
    case("max2", "max2(x, y)", {"x": b, "y": c6}, elem2(b, c6, max), "NaN 传播（不是 fmax 语义）")
    case("min2", "min2(x, y)", {"x": b, "y": c6}, elem2(b, c6, min), "NaN 传播")
    case("add", "add(x, y)", {"x": b, "y": c6}, elem2(b, c6, lambda u, v: u + v), "")
    case("sub", "sub(x, y)", {"x": b, "y": c6}, elem2(b, c6, lambda u, v: u - v), "")
    case("mul", "mul(x, y)", {"x": b, "y": c6}, elem2(b, c6, lambda u, v: u * v), "")
    case("safe_div", "safe_div(x, y)", {"x": b, "y": c6},
         elem2(b, c6, lambda u, v: float("nan") if v == 0 else u / (v + EPS * (0.0 if v == 0 else np.sign(v)))),
         "y==0 ⇒ NaN；否则 x/(y+eps·sign(y))（与参考仓同式）")
    case("div", "div(x, y)", {"x": z, "y": np.array([[1.0, 0.0, -2.0, 0.0], [2.0, 1.0, 1.0, 0.0]])},
         elem2(z, np.array([[1.0, 0.0, -2.0, 0.0], [2.0, 1.0, 1.0, 0.0]]),
               lambda u, v: float("nan") if v == 0 else u / (v + EPS * (0.0 if v == 0 else np.sign(v)))),
         "div 与 safe_div 同实现（本仓冻结为同一个安全除法）")

    def cmp(u, v, op):
        return float("nan") if (np.isnan(u) or np.isnan(v)) else (1.0 if op(u, v) else 0.0)

    y2 = np.array([[1.0, 3.0, 3.0, float("nan")], [0.0, 0.0, 9.0, 4.0]])
    for name, fn in (("lt", lambda u, v: u < v), ("le", lambda u, v: u <= v), ("gt", lambda u, v: u > v),
                     ("ge", lambda u, v: u >= v), ("eq", lambda u, v: u == v)):
        case(name, f"{name}(x, y)", {"x": z, "y": y2}, elem2(z, y2, lambda u, v, f=fn: cmp(u, v, f)),
             "**任一操作数 NaN ⇒ NaN**（本仓有意偏离 pandas 的 False⇒0.0）")

    case("where", "where(c, x, y)", {"c": np.array([[1.0, 0.0, float("nan"), 1.0], [0.0, 1.0, 1.0, float("nan")]]),
                                     "x": z, "y": cb[:, :4]},
         np.where(np.array([[1.0, 0.0, float("nan"), 1.0], [0.0, 1.0, 1.0, float("nan")]]) == 1.0,
                  z, cb[:, :4]),
         "cond 严格 ==1.0 取 x，否则取 y（含 cond=NaN ⇒ 取 y，pandas where 语义）")


# ─────────────────────────────────────────────── 分层分桶（R-09 批3b）

GROUPS_CASES: list[dict] = []


def contract_groups(vals, groups):
    """本仓契约（`alpha_bench::assign_groups`）：按**平均秩**分桶，并列同组。"""
    out: list[int | None] = [None] * len(vals)
    pairs = sorted((v, i) for i, v in enumerate(vals) if not np.isnan(v))
    n = len(pairs)
    i = 0
    while i < n:
        j = i + 1
        while j < n and pairs[j][0] == pairs[i][0]:
            j += 1
        avg = (i + j - 1) / 2.0
        g = min(int(np.floor((avg + 0.5) / n * groups)), groups - 1)
        for k in range(i, j):
            out[pairs[k][1]] = g
        i = j
    return out


def build_groups() -> None:
    """分层分桶：逐日期给出因子截面 → 期望组号。

    ⚠️ 本仓**不承诺**与 pandas `qcut(duplicates="drop")` 逐格一致：实测
    「非退化截面逐格一致、重并列/恒值截面组号不同（分区一致）」。
    故每个用例都记录 `qcut` 结果与 `qcut_agrees` 标记 ——
    **非退化用例在生成期直接断言一致**（pandas 行为变了就会在这里报出来），
    退化用例则把差异显式留档（不是偷偷容忍）。
    """
    patterns = [
        ("no_ties", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], True, "无并列：非退化"),
        ("ties_mid", [1, 1, 2, 2, 3, 3, 4, 4, 5, 5], True, "少量并列：非退化"),
        ("boundary_tie", list(np.repeat(np.arange(1, 11), 2)), True, "并列恰落在桶边界：非退化"),
        ("n_lt_groups", [1, 2, 3], True, "有效数 < 组数：非退化"),
        ("with_nan", [1, 2, np.nan, 4, 5, 6, np.nan, 8, 9, 10], True, "含缺失：非退化"),
        ("two_values", [0, 0, 0, 0, 0, 1, 1, 1, 1, 1], False, "重并列：分区一致、组号不同"),
        ("all_same", [0.4] * 10, False, "恒值截面：qcut 整体 NaN，我们全部进同一组"),
    ]
    g = 5
    for name, vals, expect_agree, note in patterns:
        arr = np.array(vals, dtype=float)
        mine = contract_groups(arr, g)
        try:
            q = pd.qcut(pd.Series(arr), g, labels=False, duplicates="drop")
            qcut = [None if pd.isna(x) else int(x) for x in q]
            qcut_err = None
        except Exception as e:  # qcut 对恒值截面会抛错
            qcut, qcut_err = [None] * len(vals), str(e)[:60]
        agree = all(
            (a is None and b is None) or (a is not None and b is not None and a == b)
            for a, b in zip(mine, qcut)
        )
        if expect_agree:
            assert agree, f"{name}: 声称与 qcut 一致，实测不一致 mine={mine} qcut={qcut}"
        GROUPS_CASES.append({
            "name": name,
            "groups": g,
            "values": [None if np.isnan(v) else float(v) for v in vals],
            "expect_groups": mine,
            "qcut": qcut,
            "qcut_agrees": bool(agree),
            "qcut_error": qcut_err,
            "note": note,
        })



# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子算子金标生成")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    build()
    build_groups()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": 1,
        "contract": "见 因子算子金标生成.py 头部：min_periods=n / 恒值特判 / np.sign / 比较门 NaN 传播 / ±inf⇒NaN",
        "generated_by": "scripts/v2/质检/因子算子金标生成.py",
        "n_cases": len(CASES),
        "cases": CASES,
    }
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    ops = sorted({c["op"] for c in CASES})
    print(f"写出 {OUT}：{len(CASES)} 个用例 / {len(ops)} 个算子")

    # 分层分桶（R-09）：与算子夹具分文件，避免"算子覆盖矩阵"把分层用例误算进算子清单
    gp = OUT.parent / "groups.json"
    gdoc = {
        "schema": 1,
        "contract": "本仓 assign_groups = 平均秩分桶（并列同组）；与 pandas qcut 的关系见每条用例的 qcut/qcut_agrees",
        "generated_by": "scripts/v2/质检/因子算子金标生成.py",
        "n_cases": len(GROUPS_CASES),
        "cases": GROUPS_CASES,
    }
    gp.write_text(json.dumps(gdoc, ensure_ascii=False, indent=1), encoding="utf-8")
    n_agree = sum(1 for c in GROUPS_CASES if c["qcut_agrees"])
    print(f"写出 {gp}：{len(GROUPS_CASES)} 个分组用例（其中 {n_agree} 个与 qcut 逐格一致）")
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ()
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="因子算子金标生成", allow_positional=False)
    raise SystemExit(_LOG.run(main))
