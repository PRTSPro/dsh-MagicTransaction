# -*- coding: utf-8 -*-
"""DEF-20261209-05 回归：ts 终验（`TsEvaluator.oos()`）的窗口口径 / partial 选因子 / held-out 落盘。

验收对应：
  A 窗口：verdicts.jsonl 每行带 dev_window=2023-01-01~2025-06-30 与 oos_window（含 2026）；
    返回 dict 同窗；旧歧义 `window` 已删（变异回旧标签 ⇒ 本组必红）。
  B partial：SOTA 为空时按 BEST_RULE/_best_key 选因子（旧 `max(e.metric)` 在 TS_score 全 −1000
    时取"第一个" ⇒ 本组 B1 会红）。
  C held-out：holdout 两窗 net_ann / mae_p95 落盘；缺任一键 ⇒ verdict_row_issues 判红。

跑法：E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_verdicts_schema.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
APP = HERE.parent
TS = APP / "ts"
for _p in (str(TS), str(APP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import rd_loop as R          # noqa: E402
import ts_evaluator as TE    # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


def synth_panel(start: str = "2023-01-01", end: str = "2026-11-19",
                freq: str = "4h", n_sym: int = 3, seed: int = 7) -> pd.DataFrame:
    """合成面板（4h 频率，跨 dev/held-out/y2026 全窗；列集与 ts 1h 面板同款）。"""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, end, freq=freq)
    frames = []
    for i in range(n_sym):
        code = f"S{i}USDT"
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx))))
        frames.append(pd.DataFrame({
            "instrument": code, "datetime": idx,
            "$open": close, "$high": close * 1.01, "$low": close * 0.99,
            "$close": close, "$volume": 1.0, "$qv": close * 1000.0,
            "$fund": 0.0001, "$fund_pct": rng.uniform(0, 1, len(idx)),
            "$lsr_pct": rng.uniform(0, 1, len(idx)),
        }))
    return pd.concat(frames, ignore_index=True).set_index(
        ["instrument", "datetime"]).sort_index()


class _LLM:
    """oos() 不调 LLM；给个会炸的桩，证明终验不碰模型。"""

    def __call__(self, messages, *, max_tokens):
        raise AssertionError("oos() 不该调 LLM")


def write_factor(path: Path, body: str, mech: str = "m1") -> str:
    src = ('# -*- coding: utf-8 -*-\nMECHANISM = "%s"\nHYPOTHESIS = "%s 假设"\n'
           "import numpy as np\nimport pandas as pd\n\n"
           "def calculate_factor(panel):\n" % (mech, mech)) + body
    path.write_text(src, encoding="utf-8")
    return src


BODY_A = '    return panel["$close"].pct_change(3).fillna(0.0)\n'
BODY_B = '    return panel["$close"].pct_change(12).fillna(0.0)\n'


def mk_loop(out: Path, panel: pd.DataFrame, pf: Path):
    return R.RdLoop(panel, out, sel={}, llm=_LLM(), evaluator="ts",
                    panel_path=pf, ts_task_timeout=0.0)


def mk_exp(path: Path, metric: float, net_ann: float) -> R.Experiment:
    ok = {"dev_pass": True}
    return R.Experiment(
        hypothesis=R.Hypothesis(hypothesis="h", mechanism="m"),
        path=str(path), ok=True, metric=float(metric),
        metrics={"TS_trades": 10, "TS_pass_seg": 3, "TS_net_ann": float(net_ann),
                 "TS_ann": float(net_ann) + 0.01, "TS_mae_p95": 0.1, "gates": ok})


def read_rows(vf: Path) -> list:
    if not vf.is_file():
        return []
    return [json.loads(x) for x in vf.read_text(encoding="utf-8").splitlines() if x.strip()]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    panel = synth_panel()
    full_max = str(panel.index.get_level_values(1).max())[:10]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        pf = root / "panel.parquet"
        panel.reset_index().to_parquet(pf, index=False)

        # ---------------- A / C：单候选（partial 路径）→ 看窗口字段与 holdout
        run_a = root / "a"
        run_a.mkdir(parents=True)
        fa = run_a / "factor_a.py"
        write_factor(fa, BODY_A)
        loop_a = mk_loop(run_a, panel, pf)
        loop_a.trace.hist.append((R.Hypothesis(hypothesis="h", mechanism="m"),
                                  mk_exp(fa, -1000.0, 0.10), None))
        res_a = loop_a.oos()
        rows = read_rows(run_a / "verdicts.jsonl")
        rec = rows[-1] if rows else {}

        chk("A1 verdicts 行带 dev_window == 2023-01-01~2025-06-30",
            rec.get("dev_window") == "2023-01-01~2025-06-30", str(rec.get("dev_window")))
        chk("A2 oos_window 覆盖 held-out（含 2026）",
            isinstance(rec.get("oos_window"), str) and "2026" in rec["oos_window"]
            and rec["oos_window"].startswith("2025-07-01~"), str(rec.get("oos_window")))
        chk("A3 返回 dict 与行内窗口一致",
            res_a.get("dev_window") == rec.get("dev_window")
            and res_a.get("oos_window") == rec.get("oos_window"),
            f"{res_a.get('dev_window')} / {res_a.get('oos_window')}")
        chk("A4 旧歧义 window 已删（不再把 dev 读数标成全窗末）", "window" not in rec)
        # 变异守卫：如果 dev_window 被改回「DEV_START~full.max()」⇒ A1 必红（2023-01-01~2026-11-19 ≠ 2023-01-01~2025-06-30）
        chk("A5 变异守卫：dev_window != DEV_START~full.max()",
            rec.get("dev_window") != f"{TE.DEV_START}~{full_max}",
            f"{rec.get('dev_window')} vs {TE.DEV_START}~{full_max}")

        ho = rec.get("holdout") if isinstance(rec.get("holdout"), dict) else {}
        chk("C1 holdout 含 oos_h2 / y2026，且各带 net_ann 与 mae_p95",
            all(isinstance(ho.get(s), dict) and "net_ann" in ho[s] and "mae_p95" in ho[s]
                for s in ("oos_h2", "y2026")), str(sorted(ho.keys())))
        chk("C2 verdict_row_issues(rec)==[]", TE.verdict_row_issues(rec) == [],
            str(TE.verdict_row_issues(rec)))
        bad = dict(rec)
        bad.pop("holdout", None)
        chk("C3 删掉 holdout ⇒ 校验判红", TE.verdict_row_issues(bad) != [])
        bad2 = json.loads(json.dumps(rec))
        bad2["holdout"]["oos_h2"].pop("net_ann", None)
        chk("C4 缺 holdout.oos_h2.net_ann ⇒ 判红",
            TE.verdict_row_issues(bad2) != [], str(TE.verdict_row_issues(bad2)))
        bad3 = json.loads(json.dumps(rec))
        bad3.pop("dev_window", None)
        chk("C5 缺 dev_window ⇒ 判红", TE.verdict_row_issues(bad3) != [])

        # ---------------- B：两个候选（TS_score 都 −1000、net_ann 一好一坏）→ 必须选好的
        run_b = root / "b"
        run_b.mkdir(parents=True)
        fbad = run_b / "factor_bad.py"
        fgood = run_b / "factor_good.py"
        write_factor(fbad, BODY_A, "bad")
        write_factor(fgood, BODY_B, "good")
        loop_b = mk_loop(run_b, panel, pf)
        exp_bad = mk_exp(fbad, -1000.0, -0.50)
        exp_good = mk_exp(fgood, -1000.0, 0.30)
        loop_b.trace.hist.extend([(R.Hypothesis(hypothesis="h", mechanism="m"), exp_bad, None),
                                  (R.Hypothesis(hypothesis="h", mechanism="m"), exp_good, None)])
        loop_b.oos()
        rows_b = read_rows(run_b / "verdicts.jsonl")
        rec_b = rows_b[-1] if rows_b else {}
        chk("B1 partial 选到 net_ann 好的那个（不是第一个）",
            rec_b.get("factor") == "factor_good.py" and rec_b.get("partial") is True,
            f"factor={rec_b.get('factor')} partial={rec_b.get('partial')}")
        # 变异对照：旧写法 max(e.metric) 在两个 TS_score 都是 −1000 时会取第一个（bad）
        old_pick = max([exp_bad, exp_good], key=lambda e: (e.metric if e.metric is not None else -1e18))
        chk("B2 变异对照：旧 max(e.metric) 会选第一个 bad（⇒ 本用例能分辨）",
            Path(old_pick.path).name == "factor_bad.py", Path(old_pick.path).name)

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED  ' + str(FAILS)}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
