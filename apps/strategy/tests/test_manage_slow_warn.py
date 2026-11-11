# -*- coding: utf-8 -*-
r"""manage 段的**慢/大告警**（缺陷单 DEF-20261026-13 的 A 项：可观测，不改行为）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_manage_slow_warn.py

## 缺陷原形（一句话）

2026-10-25 实测：历史 2,380 个带 manage 的 run 里 `manage.seconds` 中位 0.2s / p90 2.1s /
**max 284.1s**，>60s 的有 6 个，而框架**没有任何超时或事件数告警** —— 分钟级 + 重 manage 的
策略**静默**跑几分钟，人以为卡死，事后只能从 `metrics.json` 里反查。

## 本文件钉住的判据

  ① **触发**：`events > 20000` ⇒ `_manage_slow_warn` 返回非 None，且 **stderr 出现 WARN**；
  ② **触发（另一条腿）**：`seconds > 60` ⇒ 同上；
  ③ **负对照**：正常量级（events=790 / seconds=0.2）⇒ 返回 None、stderr **一句都不许有**
     （否则每条 run 都刷告警，等于没有告警）；
  ④ **阈值不许被悄悄调大**：模块常量必须是 20000 / 60.0 —— 提阈值 = **放宽**告警口径，
     属"自我松绑"红线，只能由老板拍板。
  ⑤ **端到端（不改变任何读数）**：真实期货 manage run 的产物里 `manage.slow_warn` **键必须存在**
     （正常量级下为 None）；且该 run 的决策数与绩效不受本告警影响（同一夹具两次跑 readings 相同）。
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")
_TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(_TESTS))

PASS = FAIL = SKIP = 0
_ROOT = Path(__file__).resolve().parents[3]
# 统一挂载层是 lake 路径的**唯一来源**（别自己拼 —— 门禁「注册表同构」会把新副本判红）
sys.path.insert(0, str(_ROOT / "scripts" / "v2"))
from lakedb import LAKES  # noqa: E402

FUT_CATALOG = Path(LAKES["fut"].catalog)
EXE = _ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
TMP = Path(tempfile.mkdtemp(prefix="_adata_slowwarn_"))   # `_adata_` 前缀 ⇒ run_all 会清


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _call(events: float, seconds: float):
    """跑一次判据函数，同时抓 stderr。"""
    from strategy.pipeline import _manage_slow_warn
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        r = _manage_slow_warn(events, seconds)
    return r, buf.getvalue()


def main() -> int:
    print(f"（夹具目录 {TMP}）")
    from strategy import pipeline

    print("== ① events 超限 ⇒ 出声 ==")
    r, err = _call(30000, 1.0)
    ok("① events=30000 ⇒ 返回非 None", r is not None, r)
    ok("① 返回值点名 events 超阈值", bool(r) and any("events" in w for w in r["why"]), r)
    ok("① stderr 出现 WARN（不静默）", "[warn]" in err and "manage" in err, err[:120])
    ok("① WARN 里带上了 thresholds（判读时不用猜阈值）",
       bool(r) and r.get("thresholds") == {"events": pipeline._MANAGE_SLOW_EVENTS,
                                           "seconds": pipeline._MANAGE_SLOW_SECS}, r)

    print("\n== ② seconds 超限 ⇒ 出声（另一条腿）==")
    r2, err2 = _call(100, 120.0)
    ok("② seconds=120 ⇒ 返回非 None", r2 is not None, r2)
    ok("② 返回值点名 seconds 超阈值", bool(r2) and any("seconds" in w for w in r2["why"]), r2)
    ok("② stderr 出现 WARN", "[warn]" in err2, err2[:120])

    print("\n== ③ 负对照：正常量级 ⇒ 一句都不许有 ==")
    r3, err3 = _call(790, 0.2)
    ok("③ events=790 / seconds=0.2 ⇒ 返回 None", r3 is None, r3)
    ok("③ stderr 为空（不刷噪音）", err3.strip() == "", err3[:120])

    print("\n== ④ 阈值不许被悄悄调大（提阈值 = 放宽口径）==")
    ok("④ `_MANAGE_SLOW_EVENTS` == 20000", pipeline._MANAGE_SLOW_EVENTS == 20000,
       pipeline._MANAGE_SLOW_EVENTS)
    ok("④ `_MANAGE_SLOW_SECS` == 60.0", pipeline._MANAGE_SLOW_SECS == 60.0,
       pipeline._MANAGE_SLOW_SECS)

    print("\n== ⑤ 端到端：产物带 slow_warn 键，且不改变任何读数 ==")
    if not (FUT_CATALOG.exists() and EXE.exists()):
        miss = FUT_CATALOG if not FUT_CATALOG.exists() else EXE
        global SKIP
        for d in ("⑤ 产物 manage.slow_warn 键存在（正常量级为 None）",
                  "⑤ 同一夹具两次跑的决策数与绩效逐位相同（告警不改读数）"):
            SKIP += 1
            print(f"  [SKIP] {d}（缺 {miss.name}）")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
        return 0 if FAIL == 0 else 1

    # 复用 `test_fut_manage_primitives` 的期货夹具（同目录；避免第四份重复夹具）
    import test_fut_manage_primitives as F
    F.TMP = TMP

    def _one(tag: str) -> dict:
        from strategy.pipeline import run_backtest_pipeline
        src = TMP / "t_slow_pos.py"
        if not src.exists():
            src.write_text(F._E2E_CLOSE_SRC, encoding="utf-8")
        return run_backtest_pipeline({
            "strategy": str(src), "bars": "fut:1d", "freq": "day",
            "fill_mode": "next_open", "sell_fill": "", "defer_max": 3,
            "capital": 10000.0, "converge": 4, "mode": "full",
            "start": "20250101", "end": "20250430",
            "report_root": None, "out_dir": str(TMP / f"out_{tag}"),
            "fut_anchor": "prev",
        })

    a = _one("a")
    mg = a.get("manage") or {}
    ok("⑤ 产物 `manage.slow_warn` 键存在（缺键 = 读的人分不清'没慢'与'没记'）",
       "slow_warn" in mg, sorted(mg))
    ok("⑤ 正常量级下 slow_warn 为 None", mg.get("slow_warn") is None, mg.get("slow_warn"))
    b = _one("b")
    ok("⑤ 两次跑的决策数一致（告警不改行为）",
       (a["manage"]["decisions"] == b["manage"]["decisions"]), )
    ok("⑤ 两次跑的绩效逐位相同",
       a["perf"] == b["perf"], f"{a['perf']} vs {b['perf']}")
    ok("⑤ 两次跑的成交数一致",
       len(a.get("trades_all") or []) == len(b.get("trades_all") or []))

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
