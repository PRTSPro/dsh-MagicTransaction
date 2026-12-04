# -*- coding: utf-8 -*-
r"""T9 金标（golden fixture）重生成器 —— E 盘 lake 版（2026-10-13 深度审查资产化）。

用途：**口径有意变更时**重跑本脚本并提交 `fixtures/golden_ind_day.parquet`。
纪律（照 T9 文档原话）：**不许静默重生成** —— 必须先在报告/文档里解释"口径为何变、
变在哪、影响哪些值"，再重跑；T9 的 FAIL 本身就是「口径或历史 bar 漂移」的信号。

与旧版（工作区\数据库优化_20260927\_生成fixture.py，引用已退役的 F 盘单体库）的差别：
  · 数据源改为 ducklake(biz) + ducklake_ind(ind)（2026-09-29 lake 化后的在役形态）；
  · **行集合以 ind 为准**（LEFT JOIN biz 取 bar 上下文）—— 旧版是 `biz JOIN ind`，
    在 2026-10-11 FP-01 把日频指标口径改成「排除 vol=0 停牌占位 bar」之后，
    两种取法行集合不再相等（差额 = 样本标的的停牌占位日，实测 688121.SH 差 30 行），
    会让 T9 永远停在"缺行"上（这就是 2026-10-11 ~ 10-13 T9 红的原因）。
  · bar 列（open/high/low/close/vol）只作**溯源上下文**，T9 不参与比对；
    若某 bar 在 biz 侧缺失，落 NULL 而不是丢行（丢行会制造假缺口）。

用法：%PY% scripts\v2\质检\生成T9金标.py [--out <path>] [--dry-run]
"""
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402

from lakedb import lake_attach  # noqa: E402

FIX = ROOT / "scripts" / "v2" / "质检" / "fixtures" / "golden_ind_day.parquet"
CODES = ["600519.SH", "000001.SZ", "688121.SH"]   # 688121 = 一字板/hhv==llv 边界样本


def main():
    out = FIX
    dry = False
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--out" and i + 1 < len(args):
            out = Path(args[i + 1])
        elif a == "--dry-run":
            dry = True
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
    ph = ",".join(f"'{c}'" for c in CODES)
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con, "biz", ro=True, use=False)
    lake_attach(con, "ind", ro=True, use=False)
    sql = f"""
        SELECT i.ts_code, i.trade_date,
               b.open, b.high, b.low, b.close, b.vol,
               i.macd_dif, i.macd_dea, i.macd_hist, i.kdj_k, i.kdj_d, i.kdj_j,
               i.rsi_6, i.rsi_12, i.rsi_24, i.atr_14
          FROM ind.ind_day i
          LEFT JOIN biz.day_adj b ON b.ts_code = i.ts_code AND b.trade_date = i.trade_date
         WHERE i.ts_code IN ({ph})
         ORDER BY i.ts_code, i.trade_date
    """
    n, dmax = con.execute(
        f"SELECT count(*), max(trade_date) FROM ({sql})").fetchone()
    miss_bar = con.execute(
        f"SELECT count(*) FROM ({sql}) WHERE close IS NULL").fetchone()[0]
    print(f"待写 fixture：{out}")
    print(f"  行数 {n:,} | 覆盖至 {dmax} | bar 上下文缺失 {miss_bar}")
    if dry:
        print("  --dry-run：未写盘")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"COPY ({sql}) TO '{out.as_posix()}' (FORMAT PARQUET, COMPRESSION SNAPPY)")
    n2 = con.execute(
        f"SELECT count(*) FROM read_parquet('{out.as_posix()}')").fetchone()[0]
    if int(n2) != int(n):
        print(f"  ✗ 写后核对失败：落盘 {n2} != 期望 {n}")
        return 1
    print(f"  ✓ 已写并在读回核对通过：{n2:,} 行")
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--dry-run', '--out')
    _VALUE_FLAGS = ('--out',)
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="生成T9金标", allow_positional=False)
    sys.exit(main())
