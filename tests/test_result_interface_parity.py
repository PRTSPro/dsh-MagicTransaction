# -*- coding: utf-8 -*-
r"""两种返回路径的 **interface 对等**（缺陷单 DEF-20261026-10 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_result_interface_parity.py

## 缺陷原形（一句话）

`run_backtest_pipeline` 的两个返回点**各手写一份 `res` 字典**：单遍 18 键 / 两遍 19 键，
共同键靠人肉同步 ⇒ `corporate_actions`（引擎 `--json` 的除权除息会计账）**只在单遍侧**，
于是**所有 manage 型 run** 在产物里都缺这一段，且没有任何判据会红。
同一形态本仓已踩三次（`crypto` 块 / `fut` 块 / 拒单明细，见两遍路径处的注释）。

## 本文件钉住的判据

  ① **结构**：`pipeline._build_result` 存在（= 共同键只有一个来源）；
     两种形态（`extra=None` / `extra={"entries","manage"}`）产出的键集必须
     **两遍 ⊇ 单遍**，且两边都有 `corporate_actions`；
  ② **端到端（同域同窗口的真实 run）**：单遍 run（无 manage）与两遍 run（有 manage）
     的键集必须满足 ⊇，且两边都有 `corporate_actions` 键（值可为 None —— 期货引擎不返回它，
     "显式带 None"才能区分"没有事件"与"没传上来"）；
  ③ **负例（自证能变红）**：在测试内 monkeypatch `_build_result`，让**两遍路径**丢掉
     `corporate_actions`（= 修复前的形态）⇒ ② 的断言**必须变红**。判据若抓不到这个变异，
     它就不是判据。

⚠️ 端到端用**期货 1d 小窗口**（秒级）；缺 `ducklake_fut` / `strategy.exe` 时该段 SKIP
（`SKIP` 会进 `run_all` 的「判读」列，不等于通过）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

PASS = FAIL = SKIP = 0
# ⚠️ 路径从本文件位置推，不写盘符字面量（门禁「挂载硬编码收敛」）
_ROOT = Path(__file__).resolve().parents[3]
# 统一挂载层是 lake 路径的**唯一来源**（别自己拼 —— 门禁「注册表同构」会把新副本判红）
sys.path.insert(0, str(_ROOT / "scripts" / "v2"))
from lakedb import LAKES  # noqa: E402

FUT_CATALOG = Path(LAKES["fut"].catalog)
EXE = _ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
TMP = Path(tempfile.mkdtemp(prefix="_adata_parity_"))    # `_adata_` 前缀 ⇒ run_all 会清


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def skip(desc: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {desc}")


# ---------------------------------------------------------------- 端到端夹具（期货 1d，秒级）
_SIG = '''
def signals(ctx):
    q = """
    WITH j AS (
      SELECT b.ts_code, b.time, b.close,
             avg(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time
                                ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b)
    SELECT ts_code, time, CASE WHEN rn >= 20 AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)
'''

_HEAD = '''CONFIG = {
    "name": "%s",
    "universe": ["fut:C0.DCE,FG0.CZCE"],
    "bars": "fut:1d",
    "freq": "day",
    "period": ["20250101", "20250430"],
    "capital": 10000,
    "params": {"ma": 20},
}
REQUIRES = {"fields": ["close"], "warmup_bars": 25}
'''

#: 只用 `ctx.close` 的 manage（不触发 D1/D2 任何一条 —— 本套件测的是**返回 interface**）
_MANAGE = '''
def manage(ctx):
    for s in ctx.held:
        p = ctx.pos(s)
        if p is None:
            continue
        if float(p["unrealized"]) < -0.01 * float(ctx.equity["equity"].iloc[-1]):
            ctx.close(s, reason="止损")
'''


def _write(name: str, with_manage: bool) -> Path:
    p = TMP / f"{name}.py"
    p.write_text(_HEAD % name + _SIG + (_MANAGE if with_manage else ""), encoding="utf-8")
    return p


def _run(strategy: Path, tag: str) -> dict:
    from strategy.pipeline import run_backtest_pipeline
    return run_backtest_pipeline({
        "strategy": str(strategy), "bars": "fut:1d", "freq": "day",
        "fill_mode": "next_open", "sell_fill": "", "defer_max": 3,
        "capital": 10000.0, "converge": 4, "mode": "full",
        "start": "20250101", "end": "20250430",
        # 🔴 落夹具临时目录（DEF-20261023-08：测试不许写 `报告\回测`）
        "report_root": None, "out_dir": str(TMP / f"out_{tag}"),
    })


def main() -> int:
    print(f"（夹具目录 {TMP}）")
    from strategy import pipeline

    print("== ① 结构：共同键只有一个来源 `_build_result` ==")
    ok("① `pipeline._build_result` 存在（两份手写字典已合并）",
       callable(getattr(pipeline, "_build_result", None)))

    keep = {"domain": "fut", "bars": "fut:1d", "out_dir": str(TMP / "x")}
    d = {"perf": {"total_return": 0.0}, "stats": {}, "trades": [], "equity": []}
    kw = dict(keep=keep, bars_intraday=None, decisions="d.parquet", decision_rows=0,
              signals={"rows": 0}, signal_seconds=0.0, bars_source=None, d=d,
              fill_mode="next_open", defer_max=None, sell_fill=None, defaults_applied=[])
    one = pipeline._build_result(**kw)
    two = pipeline._build_result(**kw, rounds=2,
                                 extra={"entries": "e.parquet", "manage": {"events": 0}})
    ok("① 两遍键集 ⊇ 单遍键集（结构层）", set(one) <= set(two),
       sorted(set(one) - set(two)))
    ok("① 两边都有 corporate_actions 键（值可为 None）",
       "corporate_actions" in one and "corporate_actions" in two)
    ok("① `extra` 只放路径专属块（单遍没有 entries/manage）",
       "entries" not in one and "manage" not in one
       and {"entries", "manage"} <= set(two))

    if not (FUT_CATALOG.exists() and EXE.exists()):
        miss = FUT_CATALOG if not FUT_CATALOG.exists() else EXE
        for dsc in ("② 端到端：两遍 run 键集 ⊇ 单遍 run 键集",
                    "② 两遍 run 的产物里有 corporate_actions",
                    "③ 负例：两遍路径漏 corporate_actions ⇒ 判据必须变红"):
            skip(f"{dsc}（缺 {miss.name}）")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
        return 0 if FAIL == 0 else 1

    pure = _write("t_parity_pure", False)
    mgd = _write("t_parity_manage", True)

    print("\n== ② 端到端：单遍 run vs 两遍 run（同域同窗口）==")
    r1 = _run(pure, "single")
    r2 = _run(mgd, "two")
    ok("② 两遍 run 键集 ⊇ 单遍 run 键集", set(r1) <= set(r2), sorted(set(r1) - set(r2)))
    ok("② 单遍 run 的键全部在两遍 run 里（逐键点名）",
       not (set(r1) - set(r2)), sorted(set(r1) - set(r2)))
    ok("② 两遍 run 的产物里有 corporate_actions（修复前：整键不存在）",
       "corporate_actions" in r2, sorted(r2)[:8])
    ok("② 单遍 run 也有 corporate_actions（口径一致，不许只在一侧）",
       "corporate_actions" in r1)

    print("\n== ③ 负例：让两遍路径丢掉 corporate_actions（= 修复前的形态）==")
    _orig = pipeline._build_result

    def _drop_for_two_pass(**kwargs):
        r = _orig(**kwargs)
        # 只改"两遍路径"的形态（它带 extra）—— 模拟修复前那份漏传的手写字典
        if kwargs.get("extra"):
            r.pop("corporate_actions", None)
        return r

    pipeline._build_result = _drop_for_two_pass
    try:
        r2b = _run(mgd, "two_mut")
    finally:
        pipeline._build_result = _orig
    ok("③ 变异后 ⊇ 断言**变红**（判据能抓到这个缺陷，不是恒绿）",
       not (set(r1) <= set(r2b)), "变异后仍然是超集 ⇒ 判据无效")
    ok("③ 变异后 corporate_actions 确实消失（变异本身生效）",
       "corporate_actions" not in r2b)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
