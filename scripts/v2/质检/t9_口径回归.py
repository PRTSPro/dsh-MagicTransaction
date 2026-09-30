r"""T9 口径回归:golden fixture 冻结值 vs 实时指标库逐位比对(2026-09-27 数据库优化 P2)
fixture = scripts/v2/质检/fixtures/golden_ind_day.parquet(3 只样本 day 频全历史,生成命令见
工作区\数据库优化_20260927\_生成fixture.py)。口径有意变更时:重跑生成脚本并提交 fixture,
本检查 FAIL 即「指标口径或历史 bar 发生漂移」——必须先解释再处置,不许静默重生成。
NaN 两侧同为 NaN 视为一致(2026-09-27 裁定:NaN 是合法边界值,见 ind.rs 头注)。
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

from pathlib import Path

import numpy as np

from _common import LAKES, duck, lake_attach, out

F = r"F:\A-data"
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
    m = fx.merge(live, on=["ts_code", "trade_date"], suffixes=("_f", "_l"),
                 how="outer", indicator=True)
    miss = int((m["_merge"] != "both").sum())
    bad_cols = []
    worst = 0.0
    if miss == 0:
        mm = m[m["_merge"] == "both"]
        for c in VAL_COLS:
            a = mm[f"{c}_f"].to_numpy(dtype=float)
            b = mm[f"{c}_l"].to_numpy(dtype=float)
            both_nan = np.isnan(a) & np.isnan(b)
            with np.errstate(invalid="ignore"):
                diff = np.abs(np.nan_to_num(a) - np.nan_to_num(b))
                diff = np.where(both_nan, 0.0, diff)
            if diff.max() > TOL:
                bad_cols.append(f"{c}(max {diff.max():.3e})")
            worst = max(worst, float(diff.max()))
    con.close()
    out(f"  fixture {n_fx:,} 行(3 只,至 {d_max}) vs 实时: 缺行 {miss},"
        f"超差列 {len(bad_cols)}(最差 {worst:.1e})")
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
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T9 口径回归", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
