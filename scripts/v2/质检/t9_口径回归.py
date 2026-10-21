r"""T9 口径回归:golden fixture 冻结值 vs 实时指标库逐位比对(2026-09-27 数据库优化 P2)
用法：%PY% scripts\v2\质检\t9_口径回归.py [--json] [--self-test]（也由 run_all.py 以模块方式调用）
fixture = scripts/v2/质检/fixtures/golden_ind_day.parquet(3 只样本 day 频全历史)。

生成/重生成命令 = `%PY% scripts\v2\质检\生成T9金标.py`（E 盘 lake 版，2026-10-13 资产化；
旧版在 工作区\数据库优化_20260927\_生成fixture.py，引用已退役的 F 盘单体库，**勿再用**）。
口径有意变更时:重跑生成脚本并提交 fixture,
本检查 FAIL 即「指标口径或历史 bar 发生漂移」——必须先解释再处置,不许静默重生成。

🔴 2026-10-13 首次重生成（深度审查，属"先解释再处置"的那一次）:
  2026-10-11 `md_tools/src/ind.rs` FP-01 把**日频**指标输入改成排除停牌占位 bar
  (`live_cond = AND vol > 0`) —— 行集合因此少了样本标的的停牌占位日
  (688121.SH 30 行:该标的近两年有 30 个 vol=0 日)。而旧 fixture 是 `biz JOIN ind` 取的行集
  (含占位日) ⇒ **T9 自 10-11 起恒报「缺行 30」**,不是库错、也不是 bar 漂移。
  本次按新口径重生成(**行集合以 ind 为准**,bar 列仅作溯源上下文;详见生成脚本头注):
  9,728 行 / 覆盖至 2026-10-13。差异剖析(工作区\数据系统深度审查_20261013\_p8_drift_attrib.txt)
  给出**逐位归因**(不是"看起来像"):
    · 未受影响的样本(600519.SH, 无停牌日): 旧=新,两种口径重算均 Δ=0.000e+00;
    · 受影响的样本(688121.SH, 2026-05-06~07-03 连续 30 个 vol=0 停牌日):
      **旧 fixture ≡ 含 vol=0 重算(Δ=0.000e+00)**、**新 fixture ≡ 剔 vol=0 重算(Δ=0.000e+00)**,
      两个口径之间 max|Δdif|=1.063e+00 —— 即漂移**全部**可归因于 FP-01 剔除 30 个停牌 bar
      退出 EMA 递推,**不存在无法解释的改写**(没有第三个来源能同时对上两侧的 Δ=0)。
  ⚠️ 本条曾被"缺行 30"掩盖:此前实现 miss!=0 时**跳过数值比对却仍打印「超差列 0」**,
  读起来像"数值没差异"(实际是根本没比)。现已改为显式输出「数值未比对」,
  并加 `--self-test` 三条断言(行不齐 ⇒ n_cmp=0;行齐+一致 ⇒ 不判坏;注入 1e-6 ⇒ 判坏)。
NaN 两侧同为 NaN 视为一致(2026-09-27 裁定:NaN 是合法边界值,见 ind.rs 头注)。
"""
_KNOWN_FLAGS = ("--json", "--self-test")   # CLI 参数白名单（2026-09-30 审计 P0-2）

from pathlib import Path

import numpy as np
import pandas as pd

from _common import LAKES, duck, lake_attach, out


def compare_fixture(fx, live, val_cols=None, tol=None):
    """fixture vs 实时 的逐位比对（**可单测的纯函数**）。

    返回 (miss, bad_cols, worst, n_compared)。
    🔴 语义（2026-10-13 深度审查修）：`miss != 0` 时**不做数值比对**，n_compared=0，
       由调用方显式输出「数值未比对」。此前实现虽然也 skip 了比对，但对外仍打印
       「超差列 0(最差 0.0e+00)」—— 那会让人读成「数值没有差异」，而事实是**根本没比**
       （2026-10-11~10-13 的 T9 就一直是这样：真正的信号「688121.SH 历史值漂移 1.06」
       被"缺行 30"这一条掩盖了）。
    """
    val_cols = VAL_COLS if val_cols is None else val_cols
    tol = TOL if tol is None else tol
    m = fx.merge(live, on=["ts_code", "trade_date"], suffixes=("_f", "_l"),
                 how="outer", indicator=True)
    miss = int((m["_merge"] != "both").sum())
    bad_cols, worst, n_cmp = [], 0.0, 0
    if miss == 0:
        mm = m[m["_merge"] == "both"]
        n_cmp = len(mm)
        for c in val_cols:
            a = mm[f"{c}_f"].to_numpy(dtype=float)
            b = mm[f"{c}_l"].to_numpy(dtype=float)
            both_nan = np.isnan(a) & np.isnan(b)
            with np.errstate(invalid="ignore"):
                diff = np.abs(np.nan_to_num(a) - np.nan_to_num(b))
                diff = np.where(both_nan, 0.0, diff)
            if diff.max() > tol:
                bad_cols.append(f"{c}(max {diff.max():.3e})")
            worst = max(worst, float(diff.max()))
    return miss, bad_cols, worst, n_cmp


def _selftest():
    """离线负例自证（不连库、不写文件）：钉住三条前提。

    ① 行集合不一致 ⇒ **不做数值比对**（n_compared=0），不许把"没比"说成"没差异"；
    ② 行齐 + 数值一致 ⇒ 不判坏；
    ③ 行齐 + 注入 1e-6 偏差 ⇒ 判坏（判据能红）。
    """
    out("【T9 自检】")
    ok = True

    def chk(name, cond, detail=""):
        nonlocal ok
        out(f"  {'✓' if cond else '✗'} {name}{('  ' + detail) if detail else ''}")
        ok = ok and bool(cond)

    base = pd.DataFrame({
        "ts_code": ["X.SH"] * 4, "trade_date": pd.to_datetime(
            ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]),
        "macd_dif": [1.0, 2.0, 3.0, 4.0],
    })
    fx_ok = base.copy()
    live_ok = base.copy()
    miss, bad, worst, ncmp = compare_fixture(fx_ok, live_ok, ["macd_dif"], 1e-9)
    chk("行齐 + 值一致 → 不判坏", miss == 0 and not bad, f"miss={miss} n_cmp={ncmp} worst={worst:.1e}")

    live_bad = base.copy()
    live_bad.loc[3, "macd_dif"] = 4.0 + 1e-6
    miss, bad, worst, ncmp = compare_fixture(fx_ok, live_bad, ["macd_dif"], 1e-9)
    chk("行齐 + 注入 1e-6 → 判坏（判据能红）", bool(bad), f"bad={bad}")

    live_miss = base.iloc[:3].copy()          # 少一行 ⇒ 行集合不一致
    miss, bad, worst, ncmp = compare_fixture(fx_ok, live_miss, ["macd_dif"], 1e-9)
    chk("行不齐 → 数值未比对（n_cmp=0，不谎报『超差 0』）",
        miss == 1 and ncmp == 0 and not bad, f"miss={miss} n_cmp={ncmp}")

    out(f"  ==> 自检 {'PASS' if ok else 'FAIL'}")
    return ok

F = r"E:\A-data"
FIX = Path(F) / "scripts" / "v2" / "质检" / "fixtures" / "golden_ind_day.parquet"
# 2026-09-29 DuckLake 化：指标库 = ducklake_ind（旧 indicators.duckdb 留作回滚）
IND = LAKES["ind"].catalog
# ind_day 仅含指标列;fixture 中的 bar 列(open~vol)作溯源上下文,不参与比对
VAL_COLS = ["macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
            "rsi_6", "rsi_12", "rsi_24", "atr_14"]
TOL = 0.0          # 逐位一致(parquet DOUBLE 往返无损);NaN==NaN 视为一致


def main():
    out("【T9 口径回归】")
    if not FIX.exists():
        out(f"  fixture 不存在({FIX}) ==> SKIP")
        return "SKIP", []
    con = duck()
    lake_attach(con, "ind", alias="ind", ro=True)
    fx = con.execute(f"SELECT * FROM read_parquet('{FIX.as_posix()}')").fetchdf()
    n_fx = len(fx)
    codes = ",".join(f"'{c}'" for c in fx["ts_code"].unique())
    d_max = fx["trade_date"].max()
    live = con.execute(f"""
        SELECT ts_code, trade_date, {", ".join(VAL_COLS)}
          FROM ind.ind_day WHERE ts_code IN ({codes})
            AND trade_date <= DATE '{d_max}'
        ORDER BY ts_code, trade_date""").fetchdf()
    miss, bad_cols, worst, n_cmp = compare_fixture(fx, live)
    con.close()
    if miss:
        out(f"  fixture {n_fx:,} 行(3 只,至 {d_max}) vs 实时: 缺行 {miss},"
            f"**数值未比对**（行集合不一致 ⇒ 先对齐行再看值；"
            f"『缺行 30』这类信号下面可能还压着历史值漂移，别只看缺行数）")
    else:
        out(f"  fixture {n_fx:,} 行(3 只,至 {d_max}) vs 实时: 缺行 0,"
            f"比对 {n_cmp:,} 行, 超差列 {len(bad_cols)}(最差 {worst:.1e})")
    fails = []
    if miss:
        fails.append(f"口径回归缺行/多行 {miss}")
    if bad_cols:
        fails.append("口径回归超差: " + ", ".join(bad_cols))
    verdict = "FAIL" if fails else "PASS"
    out(f"  ==> T9 {verdict}")
    return verdict, fails


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T9 口径回归',
                allow_positional=False)
    if "--self-test" in _sys_cli.argv:
        _sys_cli.exit(0 if _selftest() else 1)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T9 口径回归", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
