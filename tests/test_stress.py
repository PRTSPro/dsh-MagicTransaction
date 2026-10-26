# -*- coding: utf-8 -*-
r"""成本压力测试（strategy stress）测试：run 元数据读取 / 策略定位 / 场景表 /
编排（**打桩管线**，不跑真回测）/ 判读分支 / 产物 / CLI 契约。

真跑（会真的重放回测，慢）不进本套件：用
  python -m strategy stress --run <run目录>
手工跑一次。跑法：%PY% E:\A-data\apps\strategy\tests\test_stress.py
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

from strategy import cli, stress as S  # noqa: E402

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


def _run_dir(tmp: str, *, fees: dict | None = None, params: dict | None = None,
             name: str = "run") -> str:
    d = Path(tmp) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps({
        "strategy": "payoff_short_ashare.py", "start": "20240101", "end": "20240628",
        "mode": "full", "bars": "bars.day.parquet", "fill_mode": "next_open",
        "sell_fill": "close", "defer_max": 3, "capital": 1_000_000.0, "converge": 4,
        "params": params or {"hold_days": 5},
    }, ensure_ascii=False), encoding="utf-8")
    eff = {"fill_mode": "next_open"}
    if fees is not None:
        eff["fees"] = fees
    (d / "metrics.json").write_text(json.dumps({"effective_params": eff}, ensure_ascii=False),
                                    encoding="utf-8")
    return str(d)


def main() -> int:
    print("[1] run 元数据与策略定位")
    with tempfile.TemporaryDirectory() as td:
        d = _run_dir(td)
        meta = S.load_run_meta(d)
        ok("读得到 run.json", meta["start"] == "20240101" and meta["params"] == {"hold_days": 5}, meta)
        ok("无 fees 字段 ⇒ 回落引擎缺省并标注来源",
           meta["_fees"] == S.DEFAULT_RATES and "缺省" in meta["_fees_source"], meta["_fees_source"])
        d2 = _run_dir(td, name="run2", fees={"commission_rate": 0.0003, "min_commission": 5.0,
                                             "stamp_tax": 0.0005, "slippage_bp": 2.0})
        m2 = S.load_run_meta(d2)
        ok("有 fees 字段 ⇒ 用 run 的实际口径",
           m2["_fees"]["commission_rate"] == 0.0003 and m2["_fees"]["slippage_bp"] == 2.0
           and "effective_params" in m2["_fees_source"], m2["_fees"])
        try:
            S.load_run_meta(os.path.join(td, "nope"))
            ok("run 目录不存在 ⇒ BadArgs", False, "没报错")
        except Exception as e:  # noqa: BLE001
            ok("run 目录不存在 ⇒ BadArgs", type(e).__name__ == "BadArgs", type(e).__name__)
        try:
            S.resolve_strategy("no_such_strategy_xyz.py")
            ok("策略定位不到 ⇒ BadArgs（并提示 --strategy）", False, "没报错")
        except Exception as e:  # noqa: BLE001
            ok("策略定位不到 ⇒ BadArgs（并提示 --strategy）",
               type(e).__name__ == "BadArgs" and "--strategy" in str(e), str(e)[:90])
        ok("策略唯一定位（examples 下真实存在）",
           S.resolve_strategy("payoff_short_ashare.py").endswith("payoff_short_ashare.py"))

    print("[2] 场景表")
    s = S.default_scenarios(dict(S.DEFAULT_RATES))
    ok("七个档位齐全", set(s) == {"base", "comm_x2", "comm_x3", "stamp_x2", "slip_x2",
                                  "slip_x3", "worst"}, sorted(s))
    ok("worst = 佣金×3 + 印花×2 + 滑点×3（最低佣金不动）",
       abs(s["worst"]["commission_rate"] - 0.00075) < 1e-15
       and abs(s["worst"]["stamp_tax"] - 0.001) < 1e-15
       and abs(s["worst"]["slippage_bp"] - 3.0) < 1e-12 and "min_commission" not in s["worst"], s["worst"])

    print("[3] 编排（打桩管线）")
    import strategy.pipeline as PIPE
    real = PIPE.run_backtest_pipeline
    calls = {"n": 0, "fees": []}

    def fake(pl):
        calls["n"] += 1
        calls["fees"].append(dict(pl.get("fees") or {}))
        f = pl.get("fees") or {}
        # 成本越高总收益越低（可判读）
        drag = (f.get("commission_rate", 0) * 100 + f.get("slippage_bp", 0) * 0.002
                + f.get("stamp_tax", 0) * 40)
        tr = 0.30 - drag
        sh = 1.2 - drag * 4
        eq = [("2024-01-01", 100.0)]
        for i in range(1, 30):
            step = 0.002 if i % 3 else -0.0012
            eq.append((f"2024-01-{i+1:02d}", eq[-1][1] * (1.0 + step)))
        return {"perf": {"sharpe": sh, "annualized": tr, "total_return": tr, "max_drawdown": 0.1,
                         "annual_days": 244.0, "obs": 29},
                "stats": {"trades": 10, "total_fees": 100.0 * (1 + drag), "rejects": 0},
                "equity": eq, "effective_params": {"fees": f}}

    PIPE.run_backtest_pipeline = fake
    try:
        with tempfile.TemporaryDirectory() as td:
            d = _run_dir(td)
            out = os.path.join(td, "out")
            r = S.stress(d, out_root=out)
            ok("七档全跑", calls["n"] == 7 and len(r["rows"]) == 7, calls["n"])
            ok("base 档也用 run 的实际费率（不是空费）",
               r["rows"][0]["fees"] == S.DEFAULT_RATES, r["rows"][0]["fees"])
            ok("每档费率单调加码（worst 三键同放大）",
               r["rows"][-1]["fees"]["commission_rate"] > S.DEFAULT_RATES["commission_rate"]
               and r["rows"][-1]["fees"]["slippage_bp"] > S.DEFAULT_RATES["slippage_bp"],
               r["rows"][-1]["fees"])
            ok("Δ vs base 有值（总收益/夏普/费用）",
               r["rows"][-1]["delta_metrics"]["total_return"] < 0
               and r["rows"][-1]["delta_metrics"]["fees_total"] > 0, r["rows"][-1]["delta_metrics"])
            ok("判读 = 成本吃掉超额（可读）", "仍为正" in r["verdict"] or "翻转" in r["verdict"],
               r["verdict"])
            arts = r["artifacts"]
            ok("两件产物落盘", all(os.path.exists(arts[k]) for k in ("stress", "report")), arts)
            md = Path(arts["report"]).read_text(encoding="utf-8")
            ok("report.md 含场景表与口径边界", "场景对照" in md and "口径与边界" in md, md[:120])
            js = json.loads(Path(arts["stress"]).read_text(encoding="utf-8"))
            ok("stress.json 可解析且含 base_fees_source",
               js["base_fees_source"] and len(js["rows"]) == 7, list(js)[:6])

            # ---- DEF-20261023-08 ②：stress 产物必须能反查源（策略文件 + 被重放的 run）----
            # stress 自己写产物、不走 `_emit_report`，所以 backtest 那三件溯源字段
            # 在这一类 run 上原先**一个都没有**。压力测试的"源"有两个，两个都必须在产物里。
            _tr = js.get("trace") or {}
            ok("stress.json 有 strategy_file（绝对路径）",
               os.path.isabs(str(_tr.get("strategy_file") or ""))
               and _tr["strategy_file"].endswith(".py"), _tr.get("strategy_file"))
            ok("stress.json 有 artifact_dir（= 本批产物目录）",
               os.path.abspath(str(_tr.get("artifact_dir") or "")) == os.path.abspath(out),
               (_tr.get("artifact_dir"), out))
            ok("stress.json 有 source_run（被重放的那个 run 目录）",
               os.path.abspath(str(_tr.get("source_run") or "")) == os.path.abspath(d),
               (_tr.get("source_run"), d))
            ok("stress.json 有 strategy_name_mismatch（布尔）",
               isinstance(_tr.get("strategy_name_mismatch"), bool),
               _tr.get("strategy_name_mismatch"))

            # only / customs
            calls["n"] = 0
            r2 = S.stress(d, only=["base", "worst"], out_root=out + "_2")
            ok("--only 两档 + 自动补 base", calls["n"] == 2 and len(r2["rows"]) == 2,
               [x["name"] for x in r2["rows"]])
            calls["n"] = 0
            r3 = S.stress(d, customs={"double_slip": {"slippage_bp": 4.0}}, only=["base", "double_slip"],
                          out_root=out + "_3")
            ok("--scenarios 自定义档生效",
               r3["rows"][1]["fees"]["slippage_bp"] == 4.0 and calls["n"] == 2,
               r3["rows"][1]["fees"])
            try:
                S.stress(d, customs={"bad": {"commission_rat": 0.001}}, out_root=out + "_4")
                ok("自定义档未知键 ⇒ BadArgs", False, "没报错")
            except Exception as e:  # noqa: BLE001
                ok("自定义档未知键 ⇒ BadArgs", type(e).__name__ == "BadArgs", str(e)[:90])
            try:
                S.stress(d, only=["nope"], out_root=out + "_5")
                ok("--only 未知档 ⇒ BadArgs（列出可用档）", False, "没报错")
            except Exception as e:  # noqa: BLE001
                ok("--only 未知档 ⇒ BadArgs（列出可用档）",
                   type(e).__name__ == "BadArgs" and "可用" in str(e), str(e)[:90])

            # base 失败 ⇒ Rejected（不能给"没有基线的敏感性"）
            def boom(pl):
                raise ValueError("合成失败")
            PIPE.run_backtest_pipeline = boom
            try:
                S.stress(d, only=["base"], out_root=out + "_6")
                ok("base 档失败 ⇒ Rejected（拒绝给无基线的结论）", False, "没报错")
            except Exception as e:  # noqa: BLE001
                ok("base 档失败 ⇒ Rejected（拒绝给无基线的结论）",
                   type(e).__name__ == "Rejected", f"{type(e).__name__}: {e}")
            PIPE.run_backtest_pipeline = fake
    finally:
        PIPE.run_backtest_pipeline = real

    print("[4] CLI 契约")
    with tempfile.TemporaryDirectory() as td:
        d = _run_dir(td)
        rc, out = _cli(["stress", "--run", os.path.join(td, "nope"), "--json"])
        ok("run 不存在 ⇒ rc=2 + bad_args",
           rc == 2 and json.loads(out)["error"]["code"] == "bad_args", out[:150])
        rc2, _ = _cli(["stress"])
        ok("缺 --run ⇒ rc=2", rc2 == 2, rc2)
        rc3, _ = _cli(["stress", "--run", d, "--bogus"])
        ok("未知参数 ⇒ rc=2", rc3 == 2, rc3)
        rc4, _ = _cli(["stress", "--run", d, "--only", "nope", "--json"])
        ok("未知档位 ⇒ rc=2 + bad_args",
           rc4 == 2 and json.loads(_cli(["stress", "--run", d, "--only", "nope", "--json"])[1])
           ["error"]["code"] == "bad_args", rc4)
        rc5, _ = _cli(["stress", "--self-test"])
        ok("--self-test ⇒ rc=0", rc5 == 0, rc5)

    print("\n结果：PASS=" + str(PASS) + " FAIL=" + str(FAIL) + " SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
