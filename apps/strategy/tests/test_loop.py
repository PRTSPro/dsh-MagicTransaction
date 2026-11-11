# -*- coding: utf-8 -*-
r"""研发循环状态机测试（阶段 5 验收）：审阅门 / 超时默认 / 续跑 / 台账 seq / 自动回测管线。

独立于 run_tests.py（该文件曾因三引号嵌套损坏过，拆开更稳）。
用法：E:\A-data\.venv\Scripts\python.exe tests\test_loop.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：单独跑时 Windows 管道
# 默认 GBK ⇒ 汇总行里的中文按 GBK 写出、被 UTF-8 读取方（run_all / CI 日志）看成乱码。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.cli import STRATEGY_EXE  # noqa: E402
from strategy.errors import BadArgs  # noqa: E402
from strategy.loop import Loop  # noqa: E402

PASS = 0
FAIL = 0


def ok(desc: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL {desc}   {detail}")


def expect_bad(desc: str, fn, needle: str = "") -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, needle in str(e), f"msg={e}")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"应 BadArgs，却 {type(e).__name__}: {e}")
    else:
        ok(desc, False, "未抛 BadArgs")


def write_fixture(work: Path) -> str:
    import duckdb

    bars_p = str(work / "bars_t.parquet").replace("\\", "/")
    con = duckdb.connect(":memory:")
    rows = [
        "('000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0)",
        "('000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0)",
        "('000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0)",
    ]
    con.execute(
        "COPY (SELECT * FROM (VALUES "
        + ",".join(rows)
        + ") AS v(ts_code,time,open,high,low,close,vol,amount)) "
        + f"TO '{bars_p}' (FORMAT PARQUET)"
    )
    con.close()
    return str(work / "bars_t.parquet")


def write_strategy(work: Path) -> str:
    # 字符串拼接（避免三引号嵌套）：策略用 ctx.sql_signal + 单引号三引号 SQL
    lines = [
        'CONFIG = {"name": "t_ma", "freq": "day", "universe": ["000001.SZ"],',
        '          "period": ["20240101", "20240104"], "params": {"fast": 2, "slow": 3}}',
        "def signals(ctx):",
        "    return ctx.sql_signal('''",
        "      SELECT ts_code, time, CASE WHEN mf > ms THEN 1 ELSE 0 END AS signal FROM (",
        "        SELECT ts_code, time,",
        "          avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS mf,",
        "          avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS ms",
        "        FROM bars)",
        "    ''')",
        "",
    ]
    p = work / "s_ma.py"
    p.write_text("\n".join(lines), encoding="utf-8")
    return str(p)


def main() -> int:
    print("[loop] 研发循环状态机（审阅门 / 超时默认 / 续跑 / 台账 / 自动回测管线）")
    work = Path(tempfile.mkdtemp(prefix="loop_t_"))
    try:
        loop = Loop.init(str(work), "t1", {"id": "bh", "kind": "买入持有"})
        ok("init：round=1 且基线显式",
           loop.state.round == 1 and loop.state.baseline["id"] == "bh")

        expect_bad("code 步有审阅门（未审阅先跑 → 拒）",
                   lambda: loop.step("code", {}), "审阅点 hypothesis")

        out = loop.step("hypothesis", {"idea": "MA(5,20) 交叉"}, ttl_minutes=30)
        ok("hypothesis 产出审阅A（带过期与超时默认 confirm）",
           out.get("review", {}).get("point") == "hypothesis"
           and out["review"]["default_on_timeout"] == "confirm")

        # ---- 超时：把 expires 改到过去 ----
        rv_files = sorted(work.glob("reviews/review_*.json"))
        d = json.loads(rv_files[-1].read_text(encoding="utf-8"))
        d["expires"] = (datetime.now() - timedelta(seconds=1)).isoformat(timespec="seconds")
        rv_files[-1].write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        l2 = Loop.load(str(work))
        rv = l2.pending_review()
        ok("过期 → 标记 expired 且默认 confirm（非交互降级放行）",
           rv is not None and rv.status == "expired"
           and (rv.response or {}).get("action") == "confirm")
        ok("过期放行后 code 门开启", l2.gate_ok("code")[0])

        l2.step("code", {"file": "s_ma.py", "sha256": "abc"})

        # ---- 自动回测管线（strategy.exe 缺失则跳过管线）----
        bars_p = write_fixture(work)
        strat_p = write_strategy(work)
        if Path(STRATEGY_EXE).exists():
            out_b = l2.step("backtest", {"strategy": strat_p, "bars": bars_p,
                                         "out_dir": str(work), "report_root": None})
            ok("backtest 自动管线产出窄指标（perf/stats）",
               "backtest" in out_b and "total_return" in out_b["backtest"]["perf"],
               json.dumps(out_b.get("backtest"))[:120])
        else:
            # 2026-10-02 审查 TE-06：原先 `ok(..., True)` 让"没跑"在套件汇总里显示为"通过"，
            # 读者分不出这条到底验过没有 ⇒ 改成显式 SKIP 行（不计入 PASS/FAIL）。
            # 2026-10-21（D2）：SKIP 也不够 —— rc 仍是 0，整套件照样报"通过"。
            # 缺 `strategy.exe` = **判据未执行** ⇒ 硬失败（同 test_manage.py:281 口径），
            # 后面仍继续走状态机（只让这一条记 FAIL，不制造级联）。
            ok("strategy.exe 存在（backtest 自动管线步的前提）", False,
               f"缺失 {STRATEGY_EXE} —— 先跑 "
               f"`python scripts\\md_tools\\build.py build --release`；"
               f"缺它时 backtest 步的窄指标判据整段无法执行（D2 口径：缺依赖判 FAIL）")
            l2.step("backtest", {"skipped": True})

        l2.step("feedback", {"vs_baseline": "对照买入持有"})

        # ---- iterate 路径 ----
        out_c = l2.step("conclusion", {"decision": "iterate"}, ttl_minutes=30)
        ok("conclusion 产出审阅B", out_c.get("review", {}).get("point") == "conclusion")
        expect_bad("审阅B pending 时不能 iterate", lambda: l2.iterate(), "待人回应")
        l2.respond("confirm", note="同意再迭代一轮")
        it = l2.iterate()
        ok("回应后 iterate → round+1", it["round"] == 2)

        # ---- 第二轮走到 done ----
        l2.step("hypothesis", {"idea": "v2"}, ttl_minutes=30)
        l2.respond("confirm")
        l2.step("code", {})
        l2.step("backtest", {"skipped": True})
        l2.step("feedback", {})
        l2.step("conclusion", {}, ttl_minutes=30)
        l2.respond("confirm", note="收敛")
        out_d = l2.step("done", {})
        ok("conclusion 已回应后 done 可执行（门生效）→ 闭环完成",
           out_d.get("finished") is True and Loop.load(str(work)).state.finished)

        # ---- 台账与续跑 ----
        ents = Loop.load(str(work)).journal(0)
        seqs = [e["seq"] for e in ents]
        ok("台账 seq 严格递增且覆盖全流程",
           seqs == sorted(set(seqs)) and len(seqs) >= 12, f"n={len(seqs)}")
        kinds = {e["kind"] for e in ents}
        ok("台账含关键事件（审阅/步/过期/迭代/完成）",
           {"review_submitted", "review_responded", "step_hypothesis",
            "loop_iterate", "loop_finished"} <= kinds, str(sorted(kinds)))
        info = Loop.load(str(work)).resume_info()
        ok("续跑信息：finished 且无下一步", info["finished"] and info["next_step"] is None)
        ok("since-seq 增量拉取", len(Loop.load(str(work)).journal(seqs[-1])) == 0)

        # ---- reject 路径：被拒后 done 门关闭 ----
        w2 = Path(tempfile.mkdtemp(prefix="loop_rej_"))
        try:
            l3 = Loop.init(str(w2), "t2")
            l3.step("hypothesis", {"idea": "x"}, ttl_minutes=30)
            l3.respond("reject", note="假设不成立")
            expect_bad("假设被拒 → code 门关闭", lambda: l3.step("code", {}), "被拒绝")
        finally:
            import shutil

            shutil.rmtree(w2, ignore_errors=True)

        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 0 if FAIL == 0 else 1
    finally:
        import shutil

        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
