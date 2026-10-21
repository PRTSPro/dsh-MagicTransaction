# -*- coding: utf-8 -*-
r"""ETF 数据源（bars="etf"）测试套件（2026-10-10 新增）

覆盖（7 例）：
  E1 源判定：is_etf_spec 真值表（与 lake/crypto 不重叠）
  E2 双视图装配：列契约与 lake2 逐列一致 + in_universe（universe_mode="daily"）
  E3 口径自洽：bars 的 raw_* x adj_factor == 后复权列（事实层映射没串）
  E4 ind 快照：etf_ind.sql 产出的列齐（REQUIRES 声明的 ma5/ma20/mom20/gate_ok）+ gate_ok 非空
  E5 逐日成分的信号完整性（2026-10-11 新增）：信号行数 == bars 行数、非成分日仍在序列里、
     掉出池留下 1→0 卖出边沿 —— 反判据 = 「成分过滤写在 src 上」的僵尸持仓缺陷

依赖：ETF 事实层 parquet_v2/etf + 池 ducklake_pools（缺则 FAIL，不静默 SKIP —— 同 *_xcheck 口径）。
"""
from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：本文件用 ✓/✗ 打印判据，
# **单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass
sys.path.insert(0, "E:/A-data/apps")

import duckdb                                                              # noqa: E402

from strategy import sources as S                                          # noqa: E402
from strategy.loader import load                                  # noqa: E402

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

PASS = FAIL = 0
STRAT = os.path.join(os.path.dirname(HERE), "examples", "ashare", "etf_rotation.py")
ETF_GLOB = FACT_ROOT.as_posix() + "/etf/etf_day/*.parquet"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def main() -> int:
    print("== E1 源判定 ==")
    check("etf / ETF / etf:day 为真", all(S.is_etf_spec(x) for x in ("etf", "ETF", " etf:day ")))
    check("lake / crypto:1d / 路径 为假",
          not any(S.is_etf_spec(x) for x in ("lake", "crypto:1d", "x.parquet")))

    strat = load(STRAT)
    # D8（2026-10-21）：原为**固定名** `tests\_tmp_etf_src`（`os.makedirs(..., exist_ok=True)`）：
    # ① 不在 `run_all.py` 的清理前缀里 ⇒ 永不清理（实测该目录建于 10-10、留了 11 天）；
    # ② 固定名 ⇒ 门禁跑 run_all 与手工单跑会写同一目录、互相覆盖（无锁无隔离）。
    # 现改用 `_adata_` 前缀的唯一名：跑完由 `run_all.py` 按前缀增量清理（单跑也只是留一个临时目录，
    # 下次 run_all 一并收掉）。
    out_dir = tempfile.mkdtemp(prefix="_adata_etf_src_", dir=HERE)

    print("== E2 双视图装配 ==")
    bars, meta = S.materialize_bars_etf(strat, out_dir, period=("20260801", "20260917"),
                                        universe_mode="daily")
    con = duckdb.connect()
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{bars}')").fetchall()]
    need = ["ts_code", "time", "d8", "open", "high", "low", "close",
            "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
            "adj_factor", "vol", "amount", "in_universe"]
    check("列契约齐全", all(c in cols for c in need), f"缺 {[c for c in need if c not in cols]}")
    n, nc = con.execute(f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet('{bars}')").fetchone()
    check("行数/标的数 > 0", n > 0 and nc > 0, f"rows={n:,} codes={nc}")
    check("in_universe 有真值", con.execute(
        f"SELECT count(*) FROM read_parquet('{bars}') WHERE in_universe").fetchone()[0] > 0)
    check("meta.source=etf", meta.get("source") == "etf")

    print("== E3 口径自洽（raw x adj_factor == 后复权） ==")
    bad = con.execute(f"""
        SELECT count(*) FROM read_parquet('{bars}')
        WHERE close IS NOT NULL AND adj_factor > 0
          AND abs(close - raw_close * adj_factor) > 1e-6 * greatest(abs(close), 1e-9)""").fetchone()[0]
    check("四价列全部自洽", bad == 0, f"越界行 {bad}")
    row = con.execute(f"""SELECT ts_code, time, close, raw_close, adj_factor
                          FROM read_parquet('{bars}') ORDER BY ts_code, time LIMIT 1""").fetchone()
    src = con.execute(f"""SELECT close_adj, close_raw, adj_factor FROM read_parquet('{ETF_GLOB}')
                          WHERE ts_code = ? AND trade_date = ?""", [row[0], str(row[1])[:10]]).fetchone()
    check("与事实层逐值一致", src is not None and abs(float(row[2]) - float(src[0])) < 1e-9
          and abs(float(row[3]) - float(src[1])) < 1e-9, f"{row[0]} {str(row[1])[:10]}")

    print("== E4 ind 快照 ==")
    ind = S.materialize_ind_lake(strat, bars, out_dir)
    icols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{ind}')").fetchall()]
    req = list(strat.requires.get("fields") or [])
    check("REQUIRES.fields 全在 ind 里", all(c in icols for c in req),
          f"缺 {[c for c in req if c not in icols]}")
    nn = con.execute(f"SELECT count(*) FROM read_parquet('{ind}') WHERE gate_ok IS NOT NULL").fetchone()[0]
    check("gate_ok 非空（沪深300 MA30 接通）", nn > 0, f"非空 {nn:,} 行")
    print("== E5 逐日成分的信号完整性（2026-10-11 新增） ==")
    # 缺陷类（本轮实测踩到，四个策略同型）：成分过滤写在**信号序列**（src）上 ⇒ 掉出池的行整体消失 ⇒
    #   ① 滚动窗（ROWS BETWEEN n PRECEDING）跨过被删的日子 ⇒ 指标窗口被拉长；
    #   ② 卖出边沿 1→0 永不产生 ⇒ 僵尸持仓占满 max_positions。
    # 判据：universe_mode="daily" 的策略，信号输出必须**覆盖 bars 的每一行**
    #   （不在池的行输出 signal=0，而不是消失）。
    from strategy.ctx import StrategyContext                                    # noqa: E402
    ctx = StrategyContext(bars, ind, freq=str(strat.config["freq"]),
                          requires=strat.requires)
    sig = strat.signals(ctx)
    d = ctx._duck()                                                             # noqa: SLF001
    n_bars = con.execute(f"SELECT count(*) FROM read_parquet('{bars}')").fetchone()[0]
    n_sig = d.execute(f"SELECT count(*) FROM ({sig.sql})").fetchone()[0]
    check("信号行数 == bars 行数（成分只过滤候选，不过滤序列）", n_sig == n_bars,
          f"sig={n_sig:,} bars={n_bars:,}")
    n_out = d.execute(
        f"SELECT count(*) FROM ({sig.sql}) s JOIN read_parquet('{bars}') b "
        f"ON b.ts_code = s.ts_code AND b.time = s.time WHERE NOT b.in_universe").fetchone()[0]
    check("非成分日仍在信号序列中（判据不空转）", n_out > 0, f"非成分行 {n_out:,}")
    # 反向：掉出池的标的必须留下 1→0 边沿（卖出决策的来源）
    edges = d.execute(f"""
        WITH x AS (SELECT ts_code, time, signal,
                          lag(signal) OVER (PARTITION BY ts_code ORDER BY time) AS p
                   FROM ({sig.sql}))
        SELECT count(*) FROM x WHERE p = 1 AND signal = 0""").fetchone()[0]
    check("存在 1→0 卖出边沿（僵尸持仓的反判据）", edges > 0, f"卖出边沿 {edges:,} 条")

    # 汇总行格式统一为 `结果：PASS=… FAIL=… SKIP=…`（2026-10-21 D3）：原为裸 `PASS=… FAIL=…`
    # ⇒ `run_all.py` 的汇总列只认含「结果/合计」的行，本套件永远显示「（无汇总行）」，
    # 全绿的套件在总表里看起来像"没跑"。
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    con.close()
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
