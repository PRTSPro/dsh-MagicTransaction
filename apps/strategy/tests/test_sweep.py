# -*- coding: utf-8 -*-
r"""参数寻优（sweep）测试：spec 校验 / 网格展开 / 平坦区符号（含全负回归）/ 类别与布尔 /
推荐值必为已测值 / 编排（**打桩管线**，不跑真回测）/ OOS 只验证 / 产物 / CLI 契约。

跑法：%PY% E:\A-data\apps\strategy\tests\test_sweep.py
真实端到端（真回测，慢）不进本套件：用 python -m strategy sweep --spec <真 spec> 手工跑一次。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/✓ 等非 GBK
# 字符，**单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy import cli, sweep as S  # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def _spec(tmp: str, name: str = "spec.json", **over) -> str:
    strat = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "examples", "ashare", "b2_foundation.py")
    body = {
        "strategy": strat,
        "period": {"start": "20240116", "end": "20260630"},
        "grid": {"x": [0.3, 0.5, 0.7]},
    }
    body.update(over)
    # ⚠️ 每个用例用**不同文件名**：否则后面的用例会把 spec.json 覆盖掉，
    # 使前面创建的路径指向新内容（本仓自测抓到过：全失败用例读到了 81 组合的 spec）
    p = os.path.join(tmp, name)
    Path(p).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return p


def main() -> int:
    print("[1] spec 校验（fail loudly，不静默）")
    with tempfile.TemporaryDirectory() as td:
        good = S.load_spec(_spec(td))
        ok("合法 spec 可读", good["metric"] == S.DEFAULT_METRIC and good["max_combos"] == 60, good["metric"])
        cases = [
            ({"grid": {}}, "空网格"),
            ({"grid": {"x": []}}, "空值列表"),
            ({"strategy": ""}, "缺策略"),
            ({"strategy": r"Z:\nope.py"}, "策略文件不存在"),
            ({"period": {"start": "20241301", "end": "20260630"}}, "非法日历日"),
            ({"period": {"start": "2024011", "end": "20260630"}}, "日期位数不足"),
            ({"metric": "no_such"}, "未知指标"),
            ({"max_combos": 0}, "max_combos < 1"),
            ({"bogus_key": 1}, "未知键"),
            ({"oos": {"start": "20260630", "end": "20240116"}}, "oos 起止颠倒"),
        ]
        for over, name in cases:
            try:
                S.load_spec(_spec(td, **over))
                ok(f"{name} ⇒ BadArgs", False, "没报错")
            except Exception as e:  # noqa: BLE001
                ok(f"{name} ⇒ BadArgs", type(e).__name__ == "BadArgs", f"{type(e).__name__}: {e}")

    print("[2] 网格展开（确定性顺序）")
    combos = S.expand_grid({"a": [1, 2], "b": ["x", "y"]})
    ok("笛卡尔积数量", len(combos) == 4, combos)
    ok("键按声明序、末键最快",
       [c["b"] for c in combos] == ["x", "y", "x", "y"] and [c["a"] for c in combos] == [1, 1, 2, 2], combos)

    print("[3] 平坦区（含负指标回归 —— 修 CHESHI 的符号 bug）")
    ms = [0.80, 1.00, 1.05, 0.95, 0.70]
    ok("正指标：多点平坦区", S.flat_region(ms, 2, 0.05) == (1, 2), S.flat_region(ms, 2, 0.05))
    ms_neg = [-1.20, -0.96, -0.95, -1.05, -1.30]
    ok("负指标：多点平坦区（原版此处恒为单点）",
       S.flat_region(ms_neg, 2, 0.05) == (1, 2), S.flat_region(ms_neg, 2, 0.05))
    ok("对照：CHESHI 原式在负指标上无邻居达标",
       all(not (ms_neg[i] >= ms_neg[2] * 0.95) for i in (1, 3)))
    # best_idx 必须是真实 argmax（means=[1,2,3] ⇒ 2）：thr=2.85 ⇒ 左邻 2.0 不达标 ⇒ 单点
    ok("平坦区严格按 5% 衰减（2.0→3.0 的落差 50% 不放过）",
       S.flat_region([1.0, 2.0, 3.0], 2, 0.05) == (2, 2), S.flat_region([1.0, 2.0, 3.0], 2, 0.05))

    print("[4] 逐参数分析")
    def row(p: dict, m) -> dict:
        return {"ok": True, "params": p, "metrics": {"window_sharpe": m}}

    an = S.analyze([row({"p": 1.0}, 1.0), row({"p": 2.0}, 2.0), row({"p": 3.0}, 3.0)], ["p"],
                   "window_sharpe")
    ok("稳定性 = 1 − CV（ddof=0）⇒ 0.592", abs(an["params"]["p"]["stability"] - 0.592) < 1e-9,
       an["params"]["p"]["stability"])
    ok("推荐值是已测值", an["params"]["p"]["recommended"] in (1.0, 2.0, 3.0), an["params"]["p"])
    ok("peak 与 recommended 都可查", an["peak"]["p"] == 3.0 and an["recommended"]["p"] is not None, an)

    an_c = S.analyze([row({"mode": "a"}, 0.2), row({"mode": "b"}, 0.9), row({"mode": "c"}, 0.5)],
                     ["mode"], "window_sharpe")
    ok("类别参数：不崩 + 取最优组 + 无平坦区",
       an_c["params"]["mode"]["recommended"] == "b" and an_c["params"]["mode"]["flat_region"] is None,
       an_c["params"]["mode"])
    an_b = S.analyze([row({"flag": True}, 0.7), row({"flag": False}, 0.3)], ["flag"], "window_sharpe")
    ok("布尔参数：推荐更好的那一组（原版并列会推 False）",
       an_b["params"]["flag"]["recommended"] is True, an_b["params"]["flag"])
    def row_d(p: dict, m: float) -> dict:
        return {"ok": True, "params": p, "metrics": {"window_max_drawdown": m}}

    an_l = S.analyze([row_d({"d": 0.1}, 0.1), row_d({"d": 0.2}, 0.2)], ["d"], "window_max_drawdown")
    ok("越小越好的指标：推荐最小回撤", an_l["params"]["d"]["recommended"] == 0.1, an_l["params"]["d"])
    an_n = S.analyze([row({"p": 1.0}, 1.0), {"ok": True, "params": {"p": 2.0},
                                             "metrics": {"window_sharpe": None}},
                      {"ok": False, "params": {"p": 3.0}, "error": "boom", "metrics": {}}],
                     ["p"], "window_sharpe")
    ok("None/失败行被剔除且计数可见",
       an_n["n_total"] == 3 and an_n["n_ok"] == 2 and an_n["n_usable"] == 1, an_n)

    print("[4b] 窗口裁剪（口径单一来源：reports.window_equity）")
    from strategy.sweep import metrics_from_result
    _res = {"perf": {"sharpe": 1.0, "obs": 10, "annual_days": 244.0}, "stats": {"trades": 1},
            "equity": [("2024-01-01", 100.0), ("2024-01-02", 101.0), ("2024-01-03", 100.5)]}
    _m_all = metrics_from_result(_res)
    _m_win = metrics_from_result(_res, "20240102", "20240103")
    ok("不传区间 = 全量曲线（days = 点数-1）", _m_all["days"] == 2, _m_all["days"])
    ok("传区间 = 按窗口裁剪（区间外被裁掉）", _m_win["days"] == 1, _m_win["days"])
    ok("裁剪后窗口收益按裁剪段算（100.5/101-1）",
       _m_win["window_total_return"] is not None
       and abs(_m_win["window_total_return"] - (100.5 / 101.0 - 1.0)) < 1e-6,
       _m_win["window_total_return"])
    ok("日期全在区间外 ⇒ 窗口口径为 None（不给垃圾数）",
       metrics_from_result(_res, "20250101", "20250131")["days"] == 0,
       metrics_from_result(_res, "20250101", "20250131"))

    print("[5] 编排（打桩管线，不跑真回测）")
    import strategy.pipeline as PIPE
    real = PIPE.run_backtest_pipeline
    state = {"oos_mult": 1.0, "calls": 0, "samples": []}

    def fake(pl):
        state["calls"] += 1
        # 段标注必须真的**进管线**（DEF-20261022-09）：train/oos 的 role 由此断言 ——
        # 只看产物文件不够（产物是管线写的，管线没收到就等于没有）。
        state["samples"].append(((pl.get("sample") or {}).get("role"), str(pl.get("start"))))
        x = float(pl["params_override"].get("x", 0.0))
        base = 1.0 - abs(x - 0.5) * 2.0                       # x=0.5 最优，0.3/0.7 对称
        is_oos = "2027" in str(pl["start"])
        v = base * (state["oos_mult"] if is_oos else 1.0)
        # 日期标签必须落在**本次区间内**：窗口口径按 [start,end] 裁剪（reports.window_equity），
        # 区间外全被裁掉 ⇒ window_* 全 None（本仓 2026-10-12 加裁剪后自测抓到的用例假设错误）。
        from datetime import date, timedelta
        _s = str(pl.get("start") or "20240101")
        d0 = date(int(_s[:4]), int(_s[4:6]), int(_s[6:8]))
        # 收益必须**有波动**：常数日收益 ⇒ std=0 ⇒ 窗口夏普恒 None（所有行都会被判不可用）
        eq = [(d0.isoformat(), 100.0)]
        for i in range(1, 30):
            step = 0.002 if i % 3 else -0.0012
            eq.append(((d0 + timedelta(days=i)).isoformat(),
                       eq[-1][1] * (1.0 + step * (1.0 if v > 0 else -1.0))))
        return {"perf": {"sharpe": v, "annualized": v, "total_return": 0.01, "max_drawdown": 0.005,
                         "annual_days": 244.0, "obs": 29},
                "stats": {"trades": 3, "rejects": 0, "win_rate": 0.5},
                "equity": eq, "out_dir": pl["out_dir"],
                "effective_params": {"fill_mode": pl.get("fill_mode")}}

    PIPE.run_backtest_pipeline = fake
    try:
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "sweepout")
            sp = _spec(td, name="main.json", oos={"start": "20270101", "end": "20270630"})
            r = S.sweep(sp, out_root=out)
            # E1.1（2026-10-12）：基线点**必真跑** ⇒ 调用数 = 网格 3 + 基线 1 + OOS 2 = 6
            # （此前是 5；这不是回归，是新契约 —— 测试跟着行为改，并顺手把它钉住）
            ok("跑满网格 + 基线点真跑",
               r["analysis"]["n_ok"] == 3 and state["calls"] == 6, (r["analysis"], state["calls"]))
            ok("E1 判据块齐全（baseline / compare / neighborhood）",
               bool(r["e1"]["baseline"].get("ok")) and "compare" in r["e1"]
               and "neighborhood" in r["e1"], list(r.get("e1") or {}))
            ok("E1 基线指标拿到了（不许是 unknown）",
               r["e1"]["compare"]["level"] != "unknown", r["e1"]["compare"])
            ok("推荐组 = 平坦区内的已测值", r["analysis"]["recommended"]["x"] in (0.3, 0.5, 0.7),
               r["analysis"]["recommended"])
            arts = r["artifacts"]
            ok("三件产物落盘", all(os.path.exists(arts[k]) for k in ("sweep", "recommended", "report")), arts)
            md = Path(arts["report"]).read_text(encoding="utf-8")
            ok("report.md 含口径纪律段与样本外段",
               "口径与纪律" in md and "样本外验证" in md and "只验证" in md, md[:200])
            ok("report.md 含 E1 判据段（人读视图与机器接口同源）",
               "E1 判据" in md and "基线" in md, md[:400])
            rec = json.loads(Path(arts["recommended"]).read_text(encoding="utf-8"))
            ok("recommended.json 可 JSON 解析且有推荐组", rec["recommended"].get("x") is not None, rec)
            ok("OOS 两端都跑（推荐组 + 峰顶组对照或同组对照）",
               r["oos"] and r["oos"].get("recommended") and r["oos"].get("verdict"), r.get("oos"))

            # ---- DEF-20261023-08 ②：sweep 产物必须能反查**源策略文件**（此前整类断链）----
            # sweep 自己写产物、不走 `_emit_report` 的溯源回填 ⇒ `strategy_file` /
            # `artifact_dir` 在这类 run 上原先**一个都没有**（"从 metrics 反查源文件"查不到）。
            ok("recommended.json 有 strategy_file（绝对路径，不是 basename）",
               os.path.isabs(str(rec.get("strategy_file") or ""))
               and rec["strategy_file"].endswith(".py"), rec.get("strategy_file"))
            ok("recommended.json 有 artifact_dir（= 本批产物目录）",
               os.path.abspath(str(rec.get("artifact_dir") or "")) == os.path.abspath(out),
               (rec.get("artifact_dir"), out))
            ok("recommended.json 有 strategy_name_mismatch（布尔，可机器判）",
               isinstance(rec.get("strategy_name_mismatch"), bool),
               rec.get("strategy_name_mismatch"))
            _sj = json.loads(Path(arts["sweep"]).read_text(encoding="utf-8"))
            ok("sweep.json 也带同一组溯源字段（trace 块）",
               (_sj.get("trace") or {}).get("strategy_file") == rec.get("strategy_file"),
               (_sj.get("trace") or {}).get("strategy_file"))
            _grp = sorted(Path(out, "runs").glob("*/metrics.json")) if Path(out, "runs").is_dir() else []
            _gj = json.loads(_grp[0].read_text(encoding="utf-8")) if _grp else {}
            ok("单组 metrics.json 也带 strategy_file + artifact_dir",
               str(_gj.get("strategy_file") or "").endswith(".py")
               and bool(_gj.get("artifact_dir")), list(_gj)[:8])

            # ---- 2026-10-22（DEF-20261022-09）：段标注必须真的进管线、也落在单组产物 ----
            _roles = {role for role, _s in state["samples"]}
            ok("段标注进了管线：两组 role 都出现（train=in_sample / oos=out_of_sample）",
               _roles == {"in_sample", "out_of_sample"}, sorted(map(str, _roles)))
            ok("段标注与区间一致：train 组全 in_sample、OOS 组全 out_of_sample",
               all((role == "out_of_sample") == ("2027" in s) for role, s in state["samples"]),
               state["samples"])
            _gm = Path(out) / "runs" / "c001_x=0.5" / "metrics.json"
            ok("单组产物 runs/<组>/metrics.json 存在且标 artifact=sweep_group",
               _gm.exists() and json.loads(_gm.read_text(encoding="utf-8")).get("artifact")
               == "sweep_group", str(_gm))
            _gmj = (json.loads(_gm.read_text(encoding="utf-8")) if _gm.exists() else {})
            ok("train 组 metrics.sample.role == 'in_sample'（验收①）",
               (_gmj.get("sample") or {}).get("role") == "in_sample"
               and (_gmj.get("sample") or {}).get("source") == "sweep_train", _gmj.get("sample"))
            _go = Path(out) / "runs" / "oos" / "recommended" / "metrics.json"
            _goj = (json.loads(_go.read_text(encoding="utf-8")) if _go.exists() else {})
            ok("OOS 组 metrics.sample.role == 'out_of_sample'（验收①）",
               (_goj.get("sample") or {}).get("role") == "out_of_sample"
               and (_goj.get("sample") or {}).get("source") == "sweep_oos", _goj.get("sample"))
            ok("OOS 单组产物带**样本外区间**（segment 取自 spec.oos，不是整批区间）",
               (_goj.get("sample") or {}).get("segment") == {"start": "2027-01-01",
                                                             "end": "2027-06-30"},
               (_goj.get("sample") or {}).get("segment"))
            ok("report.md 写了段标注（人读层与机器接口同源）",
               "sample.role=in_sample" in md and "out_of_sample" in md, md[:300])

            # ---- 2026-10-22（DEF-20261022-10）：两套口径并列且各带定义 ----
            ok("recommended.json 有 metric_used / primary（顶层）",
               rec.get("metric_used") == "window_sharpe" and rec.get("primary") == "window_sharpe",
               (rec.get("metric_used"), rec.get("primary")))
            ok("recommended.json 的 oos 段有 metric_used / primary（验收①）",
               (rec.get("oos") or {}).get("metric_used") == "window_sharpe"
               and (rec.get("oos") or {}).get("primary") == "window_sharpe",
               list(rec.get("oos") or {}))
            ok("recommended.json 的 **train 段**也有 metric_used / primary（验收①）",
               (rec.get("train") or {}).get("metric_used") == "window_sharpe"
               and (rec.get("train") or {}).get("primary") == "window_sharpe",
               list(rec.get("train") or {}))
            ok("report.md 两套口径**分块**且各带定义（验收②：window_perf 出现 ≥1 次）",
               "### 口径 A" in md and "### 口径 B" in md
               and md.count("window_perf") >= 1 and "perf.*" in md, md.count("window_perf"))
            ok("report.md 明写「不可混用」+ 96pp 反例（不是裸并列）",
               "不可混用" in md and "96pp" in md, [x for x in md.splitlines() if "96pp" in x][:1])

            # OOS 只验证：把 OOS 指标改坏，推荐组必须一字不变
            rec_before = json.dumps(r["analysis"]["recommended"], sort_keys=True)
            state["oos_mult"] = -9.0
            r2 = S.sweep(sp, out_root=out + "_2")
            ok("OOS 只验证：OOS 结果改坏后推荐组不变",
               json.dumps(r2["analysis"]["recommended"], sort_keys=True) == rec_before,
               (rec_before, r2["analysis"]["recommended"]))
            state["oos_mult"] = 1.0

            r3 = S.sweep(sp, out_root=out + "_3", limit=2)
            ok("limit 只跑前 N 组并标 limited", r3["limited"] and len(r3["rows"]) == 2, len(r3["rows"]))

            d = S.sweep(sp, dry_run=True)
            ok("dry-run 不跑回测、只出计划", d["dry_run"] and d["plan"]["combos"] == 3, d["plan"])

            # 组合数超上限 ⇒ 拒跑
            try:
                S.sweep(_spec(td, name="big.json", grid={"x": list(range(1, 10)), "y": list(range(1, 10))},
                              max_combos=5), out_root=out + "_4")
                ok("超 max_combos ⇒ BadArgs", False, "没报错")
            except Exception as e:  # noqa: BLE001
                ok("超 max_combos ⇒ BadArgs", type(e).__name__ == "BadArgs", f"{type(e).__name__}: {e}")

            # 全失败 ⇒ StrategyError（且错误可见）
            def boom(pl):
                raise ValueError("合成失败")
            PIPE.run_backtest_pipeline = boom
            try:
                S.sweep(sp, out_root=out + "_5")
                ok("全组失败 ⇒ StrategyError", False, "没报错")
            except Exception as e:  # noqa: BLE001
                from strategy.errors import StrategyError
                ok("全组失败 ⇒ StrategyError 子类 + code=rejected（rc=1，不是内部错误 rc=3）",
                   isinstance(e, StrategyError) and getattr(e, "code", "") == "rejected",
                   f"{type(e).__name__}: {e}")
            PIPE.run_backtest_pipeline = fake
    finally:
        PIPE.run_backtest_pipeline = real

    print("[6] CLI 契约")
    with tempfile.TemporaryDirectory() as td:
        sp = _spec(td)
        rc, out = _cli(["sweep", "--spec", sp, "--dry-run", "--json"])
        env = json.loads(out)
        ok("dry-run --json：rc=0 + schema=1 + 计划",
           rc == 0 and env["schema"] == 1 and env["ok"] and env["data"]["plan"]["combos"] == 3, out[:160])
        # DEF-20261022-06：plan 必须带**生效 bars 与来源**（修前只给 universe ⇒ 非 A 股域
        # "32 组全失败"要等跑完才知道，根因还看不到）
        _plan = env["data"]["plan"]
        ok("dry-run 计划含 bars 与 bars_source（验收①）",
           bool(_plan.get("bars")) and _plan.get("bars_source") in ("spec", "config", "default"),
           (_plan.get("bars"), _plan.get("bars_source")))
        ok("dry-run 计划含 primary（建议引用口径）", _plan.get("primary") == "window_sharpe",
           _plan.get("primary"))
        rc2, out2 = _cli(["sweep", "--spec", sp, "--dry-run"])
        ok("dry-run 人读含网格与组合数", rc2 == 0 and "dry-run" in out2 and "组合 3" in out2, out2[:200])
        ok("dry-run 人读显示数据源与来源（06 的可发现性）",
           "数据源" in out2 and f"来源 {_plan.get('bars_source')}" in out2, out2[:200])
        rc3, _ = _cli(["sweep"])
        ok("缺 --spec ⇒ rc=2", rc3 == 2, rc3)
        rc4, _ = _cli(["sweep", "--spec", sp, "--bogus"])
        ok("未知参数 ⇒ rc=2", rc4 == 2, rc4)
        rc5, _ = _cli(["sweep", "--spec", os.path.join(td, "nope.json"), "--dry-run", "--json"])
        ok("spec 不存在 ⇒ rc=2 + bad_args",
           rc5 == 2 and json.loads(_cli(["sweep", "--spec", os.path.join(td, "nope.json"),
                                         "--dry-run", "--json"])[1])["error"]["code"] == "bad_args", rc5)
        rc6, _ = _cli(["sweep", "--self-test"])
        ok("--self-test ⇒ rc=0", rc6 == 0, rc6)

    print("\n结果：PASS=" + str(PASS) + " FAIL=" + str(FAIL) + " SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
