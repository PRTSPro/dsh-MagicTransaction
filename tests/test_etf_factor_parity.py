# -*- coding: utf-8 -*-
r"""策略层 ↔ 因子系统 口径对拍（B1，2026-10-10 新增）

为什么需要它：因子系统（zoo DSL）与策略层（fin_sql）各写一套公式，**同一名字的因子可能是两个口径**
（本仓已真实发生过 rank-z vs zscore 分叉）⇒ 用因子系统的 IC 去解释策略层的收益就会串口径。

判据（4 例）：
  P1 mom20    ：策略层 fin_sql 与 zoo adata_etf_mom20   排序一致（逐日 Spearman 中位数 >= 0.999）
  P2 accel    ：同上 adata_etf_accel（策略层 = mom20 - mom60/3，zoo = zscore(同一式子)）
  P3 umd12_1  ：同上 adata_etf_umd12_1（策略层 = mom250 - mom20）
  P4 口径声明 ：三者 Pearson 中位数 < 1（数值不同）⇒ 断言"**排序等价、数值不等价**"这一事实被显式记录

依赖：md_tools 制品 + ETF 事实层 + ducklake_pools（缺则 FAIL，不静默 SKIP —— 同 *_xcheck 口径）。
"""
from __future__ import annotations

import csv
import os
import statistics as st
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/✓/⚠ 等非 GBK
# 字符，**单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass
sys.path.insert(0, "E:/A-data/apps")

import duckdb  # noqa: E402

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

PASS = FAIL = 0
EXE = os.environ.get("MD_TOOLS_EXE", r"E:\A-data\scripts\md_tools\target\release\md_tools.exe")
ETF_GLOB = FACT_ROOT.as_posix() + "/etf/etf_day/*.parquet"
POOL = "etf_industry"
START, END = "2023-01-03", "2024-12-31"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def ranks(vals: list[float]) -> list[float]:
    """平均秩（并列取平均）—— 不引第三方库。"""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    r = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def pearson(a: list[float], b: list[float]) -> float:
    n = len(a)
    if n < 3:
        return float("nan")
    ma, mb = sum(a) / n, sum(b) / n
    sxy = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    sxx = sum((a[i] - ma) ** 2 for i in range(n))
    syy = sum((b[i] - mb) ** 2 for i in range(n))
    if sxx <= 0 or syy <= 0:
        return float("nan")
    return sxy / (sxx ** 0.5 * syy ** 0.5)


def strategy_side(con: duckdb.DuckDBPyConnection) -> dict[tuple[str, str], dict[str, float]]:
    """策略层口径（逐字照 apps/strategy/fin_sql/etf_mf.sql）：
       mom20 = close/lag(close,20)-1（L26）；accel = mom20 - mom60/3（L73）；umd12_1 = mom250 - mom20（L69）。"""
    q = f"""
    WITH l AS (
      SELECT ts_code, trade_date, close_adj AS close,
             lag(close_adj, 20) OVER w AS c20,
             lag(close_adj, 60) OVER w AS c60,
             lag(close_adj, 250) OVER w AS c250
      FROM read_parquet('{ETF_GLOB}')
      WHERE trade_date BETWEEN DATE '{START}' AND DATE '{END}'
      WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date)
    )
    SELECT ts_code, trade_date,
           close / nullif(c20, 0) - 1.0 AS mom20,
           (close / nullif(c20, 0) - 1.0) - (close / nullif(c60, 0) - 1.0) / 3.0 AS accel,
           (close / nullif(c250, 0) - 1.0) - (close / nullif(c20, 0) - 1.0) AS umd12_1
    FROM l
    """
    out: dict[tuple[str, str], dict[str, float]] = {}
    for ts, d, m20, ac, um in con.execute(q).fetchall():
        out[(ts, str(d))] = {"mom20": m20, "accel": ac, "umd12_1": um}
    return out


def factor_side(alpha_id: str, tmp: str) -> tuple[dict[tuple[str, str], float], set[tuple[str, str]]]:
    """因子系统口径：alpha compute（zoo DSL）—— 同一池/窗口/复权列。

    返回 (有值字典, **面板全部键**)。后者是必须的：zscore 在面板截面上算、之后才套 universe 遮罩，
    所以复算 z 分数要用面板键集（含当日被遮罩掉的代码），不能用有值集合。
    """
    f = os.path.join(tmp, alpha_id + ".csv")
    p = subprocess.run(
        [EXE, "alpha", "compute", "--alpha", alpha_id, "--source", "etf", "--pool", POOL,
         "--universe-mode", "daily", "--start", START, "--end", END, "--out", f],
        capture_output=True, text=True, encoding="utf-8",
    )
    if p.returncode != 0 or not os.path.exists(f):
        raise RuntimeError(f"alpha compute 失败 rc={p.returncode}: {(p.stdout + p.stderr)[-300:]}")
    out: dict[tuple[str, str], float] = {}
    keys: set[tuple[str, str]] = set()
    with open(f, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            k = (row["ts_code"], row["date"])
            keys.add(k)
            v = row["value"].strip()
            if v:
                out[k] = float(v)
    return out, keys


def zscore_gap(s_side: dict, f_panel: dict, f_val: dict, col: str) -> tuple[float, float, float]:
    """验 zoo 的 zscore 等式，**关键**：zscore 在「面板截面（池并集）」上算，之后才套 universe 遮罩
    （`alpha.rs::cmd_compute` L1345 eval → L1351 遮罩）⇒ 复算时必须用**面板当日全部代码**，
    而不是当日成分（否则截面不同，z 值差 ~0.1）。

    返回 (ddof=0 最大差, ddof=1 最大差, 参与代码数中位)。"""
    g0 = g1 = 0.0
    sizes: list[int] = []
    # ⚠️ 必须取"日期"集合再求交（f_val.keys() 是 (code,date) 元组，直接与日期字符串求交会得到空集 ⇒ 空跑假通过）
    for d in sorted({k[1] for k in f_val} & {k[1] for k in f_panel}):
        codes = [c for (c, dd) in f_panel if dd == d]
        xs = [s_side[(c, d)][col] for c in codes if (c, d) in s_side and s_side[(c, d)][col] is not None]
        ys = [(c, f_val[(c, d)]) for c in codes if (c, d) in f_val]
        if len(xs) < 8 or not ys:
            continue
        n = len(xs)
        m = sum(xs) / n
        sizes.append(n)
        for ddof in (0, 1):
            var = sum((x - m) ** 2 for x in xs) / (n - ddof)
            if var <= 0:
                continue
            sd = var ** 0.5
            mx = max(abs((s_side[(c, d)][col] - m) / sd - y) for c, y in ys)
            if ddof == 0:
                g0 = max(g0, mx)
            else:
                g1 = max(g1, mx)
    med = sorted(sizes)[len(sizes) // 2] if sizes else 0
    return g0, g1, float(med)


def compare(con_s: dict, con_f: dict, col: str) -> tuple[float, float, int, int]:
    """逐日截面：Spearman（排序等价判据）与 Pearson（数值差异留痕）。"""
    by_date: dict[str, list[tuple[float, float]]] = {}
    for k, v in con_s.items():
        if k in con_f:
            a, b = v[col], con_f[k]
            if a is not None and b == b:
                by_date.setdefault(k[1], []).append((a, b))
    sp, pe, nd = [], [], 0
    for _d, pairs in sorted(by_date.items()):
        if len(pairs) < 8:
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        nd += 1
        r = pearson(ranks(xs), ranks(ys))
        if r == r:
            sp.append(r)
        p2 = pearson(xs, ys)
        if p2 == p2:
            pe.append(p2)
    return (st.median(sp) if sp else float("nan"), st.median(pe) if pe else float("nan"), len(sp), nd)


def score_weight_coverage() -> tuple[list[str], list[str]]:
    """P5（2026-10-10 新增）：声明的权重参数必须真的进打分。

    背景（实测踩到的真缺陷）：etf_multifactor.py 的 score 串到 z_vol20 就结束了，
    而 _pairs 里声明了 w_umd12_1/w_mom250/w_amtchg ⇒ 这三个是**惰性参数**：
    实测 w_umd12_1=100 与默认**逐位相同**（+25.81%/194 笔）、w_amtchg=100 同。
    这类缺陷编译期不报、回测「能跑」，只会让**所有用到它的实验静默变成空跑**。

    返回 (声明但未进打分的权重名, 进了打分但未声明的项)。"""
    import re
    p = os.path.join(os.path.dirname(HERE), 'examples', 'ashare', 'etf_multifactor.py')
    src = open(p, encoding='utf-8').read()
    declared = set(re.findall('(w_[a-z0-9_]+)' + chr(39) + ':', src))
    i = src.find('score = ')
    if i < 0:
        return (sorted(declared), [])
    j = src.find('])', i)
    block = src[i:j if j > 0 else len(src)]
    used = set(re.findall(r'p\[' + chr(39) + '(w_[a-z0-9_]+)' + chr(39) + ']', block))
    return (sorted(declared - used), sorted(used - declared))

def main() -> int:
    if not os.path.exists(EXE):
        check("md_tools 制品存在", False, EXE)
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    try:
        con = duckdb.connect()
        con.execute("SET memory_limit='4GB'; SET threads=4")
        s_side = strategy_side(con)
    except Exception as e:  # noqa: BLE001
        check("策略层口径可算（ETF 事实层可读）", False, str(e)[:160])
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    check("策略层口径可算（ETF 事实层可读）", len(s_side) > 1000, f"{len(s_side)} 行")
    with tempfile.TemporaryDirectory() as tmp:
        for i, (col, alpha_id) in enumerate(
            [("mom20", "adata_etf_mom20"), ("accel", "adata_etf_accel"), ("umd12_1", "adata_etf_umd12_1")],
            start=1,
        ):
            try:
                f_side, f_panel = factor_side(alpha_id, tmp)
            except Exception as e:  # noqa: BLE001
                check(f"P{i} {col}: alpha compute 可跑", False, str(e)[:160])
                continue
            sp, pe, n_sp, n_d = compare(s_side, f_side, col)
            detail = f"Spearman 中位 {sp:.6f}｜Pearson 中位 {pe:.4f}｜{n_sp}/{n_d} 日"
            if col == "mom20":
                # P4：zoo 的 mom20 = zscore(策略层 mom20) —— **直接验等式**
                # （Pearson 对仿射变换不变 ⇒ 验不出 zscore；必须比数值）
                d0, d1, med = zscore_gap(s_side, f_panel, f_side, col)
                which = "ddof=0" if d0 <= d1 else "ddof=1"
                check(
                    "P4 口径等式：zoo = zscore(策略层)，同面板截面（max|Δ| < 1e-3）",
                    min(d0, d1) < 1e-3,
                    f"max|Δ| ddof0={d0:.2e} ddof1={d1:.2e}（匹配 {which}）｜截面中位 {med:.0f} 只"
                    f"｜当日成分仅 {sum(1 for k in f_side if k[1] == sorted(f_side)[-1][1])} 只"
                    "｜Spearman " + f"{sp:.6f}",
                )
            else:
                check(f"P{i} {col}: 排序等价（Spearman 中位 >= 0.999）", sp >= 0.999, detail)
    # P5：权重参数覆盖率（防「惰性参数」—— 声明了却没进打分）
    miss_w, extra_w = score_weight_coverage()
    check("P5 声明的 w_* 全部进打分（防惰性参数）", not miss_w,
          ("未进打分: " + ",".join(miss_w)) if miss_w else "全覆盖")
    if extra_w:
        check("P5b 打分项都有声明", False, "未声明: " + ",".join(extra_w))
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
