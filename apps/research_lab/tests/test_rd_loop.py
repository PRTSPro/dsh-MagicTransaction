# -*- coding: utf-8 -*-
"""RD-Agent 骨架（`rd_loop.py`）回归 —— 2026-11-26 老板令「做成原本 RD Agent 的骨架」。

## 为什么需要这条回归

`rd_loop.py` 是把研究工场从「每轮重新开题」改成 RD-Agent 那套「全量 trace + SOTA 演进 +
因子库组合 + 5 字段判词」的迭代器。这套骨架最容易静默走偏的地方（每一条都能变红）：

- **T1 全量 trace 的渲染是骨架的核心价值**：`render_all` 必须给「最近 N 轮全文 + 更早轮摘要」，
  且 `render_sota` 必须带 **SOTA 的代码**。若 SOTA 代码没进 prompt，模型就只能盲改 —— 这正是
  旧窄循环的病根（`best` 只有数字、没有代码）。
- **T2/T3 判据不许采信模型自报**：`Replace Best Result` 是模型说的，我们只把它当参考；
  `decision` 必须由**客观指标**（排序指标 / 组合指标 vs SOTA）算。T3 用「模型一律说 no、
  指标确实变好」证明我们的判据没被模型牵着走。
- **T4 组合口径**：超过 SOTA 的因子要进因子库，新候选与库**等权合成**后再比（RD-Agent 的
  `SOTA factor library` 口径）。`_composite_scores` 写成「先比大小再相加」就会算错。
- **T5 名字去重**：RD-Agent 按 `factor_name` 去重；我们不重复挖同一个机制。
- **T6 反馈失败不许打断循环**：模型没回、跑挂了 ⇒ 判词退回客观判读（`mode="heuristic"`）。
- **T7 代码自愈**：把报错原样喂回、最多 3 次；用尽则 `ok=False`（不许静默当成「没信号」）。
- **T15/T18 ★4+★3 失败不再是黑名单**：旧实现 `seen.add()` 写在 `if not exp.ok` 之外 ⇒ 一次
  实现 bug 就把机制永久拉黑、理由为空。现在失败只记账（`RETRY_BUDGET` 次才拉黑），并把
  「错误签名 → 修法提示」喂进下一轮的代码 prompt（`err_kb.json`）。
- **T16 ★1 在线换皮闸**：与 SOTA/因子库横截面相关 ≥ `dedup.CORR_DUP`（0.90）的因子只算「又一次
  测量」，不许刷新 SOTA —— 旧实现只在终验里查，换皮因子会一路进库。
- **T17 ★2 断点续跑**：每步落 `state.json`（原子写），`load_state` 恢复轮号/trace/seen/失败账本，
  并用 `probe_exec` 重算 SOTA 分数（否则续跑后 dedup/组合/OOS 会静默换口径）。
- **T19/T20 ★5 计量与并发**：summary 必须自述拉黑口径与失败规模；`--concurrency` 只并发写代码。
- **T21 429 退避**：可重试错误（429/timeout/5xx）退避后重试，不可重试的错误直接抛（不许吞）。

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_rd_loop.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」F14。
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import eval_core as EC  # noqa: E402
import narrow_loop as NL  # noqa: E402
import rd_loop as RL  # noqa: E402

PASS = 0
FAIL = 0

GOOD_CODE = '''"""测试用因子（rd_loop 回归）。"""
import numpy as np
import pandas as pd


def calculate_factor(panel: pd.DataFrame) -> pd.Series:
    close = panel["$close"].unstack("instrument").sort_index()
    return (-close.rank(axis=1, pct=True)).stack().swaplevel().sort_index()
'''


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


# ------------------------------------------------------------------ 假模型
class FakeLLM:
    """按 prompt 内容回不同东西；记录每次调用，便于断言"喂了什么进去"。

    2026-11-26 之后 `rd_loop` 是 RD-Agent 原版口径：**1 个假设 → N 个 factor task**，
    所以这里要能同时回答三种 prompt：①提假设 ②把假设拆成 N 个因子（`plan`）③写代码/判词。
    """

    def __init__(self, *, replace_best: str = "no", code: str = GOOD_CODE,
                 hyp_seq: list[str] | None = None, plan_mechs: list[list[str]] | None = None,
                 plan_count: int | None = None) -> None:
        self.replace_best = replace_best
        self.code = code
        self.hyp_seq = list(hyp_seq or [])
        self.plan_mechs = plan_mechs
        self.plan_count = int(plan_count if plan_count is not None else RL.TASKS_PER_ROUND)
        self.n_hyp = 0
        self.n_plan = 0
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict], *, max_tokens: int) -> str:
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if "Observations" in prompt and "Replace Best Result" in prompt:
            return json.dumps({
                "Observations": "本轮排序指标见上表。",
                "Feedback for Hypothesis": "证据不足以支持该假设。",
                "New Hypothesis": "下一轮试试更简单的因子。",
                "Reasoning": "因为换手太高、成本吃光信号。",
                "Replace Best Result": self.replace_best,
            }, ensure_ascii=False)
        if "# 代码契约" in prompt:
            return "```python\n" + self.code + "```"
        if "互相独立" in prompt and "因子名" in prompt:      # plan：一个假设 → N 个因子
            if self.plan_mechs is not None and self.n_plan < len(self.plan_mechs):
                mechs = list(self.plan_mechs[self.n_plan])
            else:
                mechs = [f"机制{self.n_plan + 1}-{i}" for i in range(1, self.plan_count + 1)]
            self.n_plan += 1
            return json.dumps({f"Factor{i}": {"mechanism": m, "description": f"{m} 描述",
                                              "formulation": "score = -rank(close)",
                                              "variables": {"close": "收盘价"}}
                               for i, m in enumerate(mechs, 1)}, ensure_ascii=False)
        mech = self.hyp_seq[self.n_hyp] if self.n_hyp < len(self.hyp_seq) else "测试机制"
        self.n_hyp += 1
        return json.dumps({
            "hypothesis": f"测试假设：{mech} 应当有效。",
            "reason": "因为上一轮读数显示该方向有空间。",
            "mechanism": mech,
            "formula": "score = -rank(close)",
            "parent": "sota",
            "mutation": "把平滑窗口从 6 改成 12",
        }, ensure_ascii=False)


def make_panel(n_names: int = 20, n_bars: int = 60, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n_bars, freq="4h")
    names = [f"S{i:02d}USDT" for i in range(n_names)]
    rets = rng.normal(0.0, 0.01, (n_bars, n_names))
    close = 100.0 * np.exp(np.cumsum(rets, axis=0))
    wide = pd.DataFrame(close, index=idx, columns=names)
    frames = []
    for col, w in (("$open", wide.shift(1).fillna(wide.iloc[0])), ("$high", wide * 1.005),
                   ("$low", wide * 0.995), ("$close", wide)):
        s = w.stack()
        s.index = s.index.set_names(["datetime", "instrument"])
        frames.append(s.swaplevel().sort_index().rename(col))
    panel = pd.concat(frames, axis=1)
    panel["$funding_sum"] = 0.0
    panel["$funding_n"] = 0.0
    panel["$amount"] = 1e6
    panel["$volume"] = 1e3
    panel["$trades"] = 1e3
    panel["$taker_buy_ratio"] = 0.5
    panel["$factor"] = 1.0
    return panel


def fake_exp(mech: str, metric: float | None, *, code: str = "x", ok: bool = True,
             composite: dict | None = None) -> RL.Experiment:
    hyp = RL.Hypothesis(hypothesis=f"{mech} 假设", mechanism=mech, formula="score = -rank(close)")
    return RL.Experiment(hypothesis=hyp, tasks=[RL.Task(name=mech)], code=code,
                         path=f"mem://{mech}", ok=ok, metrics={"超额(同池,dev)": metric},
                         metric=metric, composite=composite)


def main() -> int:
    panel = make_panel()

    # ---------------- T1 全量 trace 渲染：最近 N 轮全文 + 更早摘要 + SOTA 带代码
    tr = RL.Trace()
    for i, mech in enumerate(["机制一", "机制二", "机制三"], start=1):
        h = RL.Hypothesis(hypothesis=f"{mech} 假设", mechanism=mech)
        e = fake_exp(mech, 0.01 * i, code=f"# code-{mech}")
        f = RL.Feedback(observations=f"obs-{i}", decision=(i == 3))
        tr.hist.append((h, e, f))
        if i == 3:
            tr.sota, tr.sota_metric = e, e.metric
    txt = tr.render_all(evolving_n=1)
    ok("T1 render_all 给足 Trial 编号（最近轮全文 + 更早轮一行）",
       "# Trial 3：" in txt and "- Trial 1:" in txt and "- Trial 2:" in txt, "")
    ok("T1 render_all 更早轮只留一行摘要、最近轮给全文（不含代码，代码只在 SOTA 段）",
       "更早 2 轮" in txt and "# code-机制" not in txt
       and txt.count("## Result") == 1 and "obs-3" in txt and "obs-1" not in txt,
       f"Result 块数={txt.count('## Result')}")
    ok("T1 render_all 不泄露 SOTA 代码段", "## Code Implementation" not in txt, "")
    sota = tr.render_sota()
    ok("T1 render_sota 带 SOTA 代码（旧窄循环的病根）",
       "## Code Implementation" in sota and "# code-机制三" in sota, "")
    ok("T1 render_sota 带读数", "排序指标" in sota, "")
    ok("T1 空 trace 的措辞", "first round" in RL.Trace().render_all(), "")
    ok("T1 空 trace 的 SOTA 措辞", "还没有 SOTA" in RL.Trace().render_sota(), "")

    # ---------------- T2 判据客观：指标真变好 ⇒ decision=True（与模型说的无关）
    loop = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM())
    loop.trace.sota_metric = 0.10
    fb = loop.feedback(RL.Hypothesis(hypothesis="x", mechanism="改进"), [fake_exp("改进", 0.100001)])
    ok("T2 指标超过 SOTA ⇒ decision=True", fb.decision is True, f"mode={fb.mode}")
    fb2 = loop.feedback(RL.Hypothesis(hypothesis="y", mechanism="退步"), [fake_exp("退步", 0.099999)])
    ok("T2 指标没超过 SOTA ⇒ decision=False", fb2.decision is False, f"mode={fb2.mode}")
    fb3 = loop.feedback(RL.Hypothesis(hypothesis="z", mechanism="持平"), [fake_exp("持平", 0.10)])
    ok("T2 恰好等于 SOTA ⇒ 不算刷新（1e-12 容差）", fb3.decision is False, "")

    # ---------------- T3 模型说 no 也算数：判据不被模型牵着走
    fake_no = FakeLLM(replace_best="no")
    loop3 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=fake_no)
    loop3.trace.sota_metric = 0.05
    fb4 = loop3.feedback(RL.Hypothesis(hypothesis="w", mechanism="强改进"), [fake_exp("强改进", 0.20)])
    ok("T3 模型回 Replace=no 但指标更好 ⇒ 仍 decision=True", fb4.decision is True, "")
    ok("T3 模型的五字段仍被记录（兼容骨架）",
       fb4.observations != "" and fb4.hypothesis_evaluation != "" and fb4.mode == "model", "")

    # ---------------- T4 组合口径：与因子库等权合成
    w = panel["$close"].unstack("instrument").sort_index()
    s = (-w.rank(axis=1, pct=True)).stack()
    s.index = s.index.set_names(["datetime", "instrument"])
    s = s.swaplevel().sort_index()
    r = RL.RdLoop._ranks(s)
    per_bar_max = r.groupby(level=1).max()
    per_bar_min = r.groupby(level=1).min()
    ok("T4 _ranks 是逐 bar 百分位（0,1]", bool((per_bar_max <= 1.0 + 1e-12).all()
                                                and (per_bar_max > 0.99).all()
                                                and (per_bar_min >= 1.0 / 20 - 1e-9).all()), "")
    loop4 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM())
    ok("T4 因子库为空 ⇒ 不做合成", loop4._composite_scores(s) is None, "")
    lib = fake_exp("库因子", 0.30)
    lib.scores = s
    loop4.trace.library.append(lib)
    comp = loop4._composite_scores(s)
    ok("T4 合成 = 候选与库的秩均值", comp is not None
       and float(np.abs(comp - RL.RdLoop._ranks(s)).max()) < 1e-12, "")
    lib2 = fake_exp("库因子2", 0.40)
    lib2.scores = s * -1.0
    loop4.trace.library.append(lib2)
    comp2 = loop4._composite_scores(s)
    # 真口径 = **先各自逐 bar 取百分位、再等权平均**（不是"先加起来再排序"）
    want = (RL.RdLoop._ranks(s) + RL.RdLoop._ranks(s) + RL.RdLoop._ranks(s * -1.0)) / 3.0
    ok("T4 两个库因子 ⇒ 逐 bar 秩均值（不是先加再排）", comp2 is not None
       and float(np.abs(comp2 - want).max()) < 1e-12,
       f"max_diff={float(np.abs(comp2 - want).max()):.2e} mean={float(comp2.mean()):.4f}")

    # ---------------- T5 名字去重（RD-Agent 的 `unique_tasks`：与历史 + 同轮内都去重）
    # 2026-11-26 改：`plan()` 现在是"一个假设拆 N 个因子"的 LLM 调用，去重点从"假设名"变成"因子机制名"。
    loop5 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={},
                      llm=FakeLLM(plan_mechs=[["重复机制"]]))
    loop5.trace.seen.add("重复机制")
    try:
        loop5.plan(RL.Hypothesis(hypothesis="h2", mechanism="重复机制"))
        ok("T5 与历史重名的机制必须报错（全被去重 ⇒ fail-closed）", False, "没有报错")
    except ValueError as e:
        ok("T5 与历史重名的机制必须报错（全被去重 ⇒ fail-closed）", "去重" in str(e), str(e)[:60])
    # 同轮内两个因子撞名 ⇒ 只留一个（不报错），并记下被丢的
    loop5b = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={},
                       llm=FakeLLM(plan_mechs=[["同轮甲", "同轮甲", "同轮乙"]]))
    t5b = loop5b.plan(RL.Hypothesis(hypothesis="h3", mechanism="同轮"))
    ok("T5b 同轮内重名只留一个", len(t5b) == 2 and [t.mechanism for t in t5b] == ["同轮甲", "同轮乙"],
       f"留下={[t.mechanism for t in t5b]} dropped={getattr(loop5b, '_last_dropped', [])}")

    # ---------------- T6 反馈失败退回客观判读（不许打断循环）
    bad = FakeLLM()

    def _boom(messages, *, max_tokens):
        raise RuntimeError("模型挂了")

    loop6 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=_boom)
    fb6 = loop6.feedback(RL.Hypothesis(hypothesis="q", mechanism="q"), [fake_exp("q", 0.5)])
    ok("T6 模型挂了也要给判词", fb6.mode == "heuristic" and fb6.observations != "", "")
    fb7 = loop6.feedback(RL.Hypothesis(hypothesis="q", mechanism="q"),
                         [fake_exp("q", None, ok=False)])
    ok("T6 评价失败 ⇒ decision=False 且说清原因",
       fb7.decision is False and "没能评价" in fb7.observations, "")

    # ---------------- T7 代码自愈：第一次失败、第二次成功
    orig_probe = NL.probe_exec
    calls = {"n": 0}

    def _probe(path, pnl):
        calls["n"] += 1
        if calls["n"] == 1:
            return None, "NameError: name 'score' is not defined"
        return s, ""

    try:
        NL.probe_exec = _probe
        loop7 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={},
                          llm=FakeLLM(hyp_seq=["自愈机制"]))
        hyp7 = RL.Hypothesis(hypothesis="h", mechanism="自愈机制", parent="new")
        code7, err7, _p7 = loop7.code(hyp7, RL.Task(name="自愈机制", mechanism="自愈机制"), 1)
        ok("T7 报错喂回后第 2 次成功", bool(code7) and err7 == "" and calls["n"] == 2,
           f"calls={calls['n']}")
        calls["n"] = -99

        def _probe_always_fail(path, pnl):
            calls["n"] += 1
            return None, "SyntaxError: 一直坏"

        NL.probe_exec = _probe_always_fail
        loop7b = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM())
        code8, err8, _p8 = loop7b.code(RL.Hypothesis(hypothesis="h", mechanism="坏机制"),
                                  RL.Task(name="坏机制", mechanism="坏机制"), 1)
        ok("T7 三次都失败 ⇒ 空代码 + 带错误", code8 == "" and "一直坏" in err8,
           f"tries={calls['n']}")
    finally:
        NL.probe_exec = orig_probe

    # ---------------- T8 端到端 dry-run：写出 rounds.jsonl / summary.json 且结构对
    out8 = Path(tempfile.mkdtemp())
    loop8 = RL.RdLoop(None, out8, sel={}, llm=FakeLLM(hyp_seq=["甲机制", "乙机制"]),
                      dry_run=True)
    summary = loop8.run_loops(2)
    rounds = [json.loads(x) for x in (out8 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()]
    ok("T8 dry-run 两轮都落账", len(rounds) == 2 and all(r["status"] == "ok" for r in rounds), "")
    ok("T8 假设里带 parent/mutation（可追演化链）",
       rounds[0]["hyp"]["parent"] == "sota" and rounds[0]["hyp"]["mutation"] != "", "")
    ok("T8 summary 结构齐全（sota/library/cost/oos）",
       {"sota", "library", "cost", "oos"} <= set(summary), "")
    ok("T8 dry-run 不刷 SOTA（没有读数就没有决策）", summary["n_sota_refresh"] == 0, "")

    # ---------------- T8b summary.sota / library 必须标 qualified（= 七条反向闸全过）
    # 为什么要这条：SOTA 只是"本 run 内最好"，3 轮真跑时 SOTA 的超额是 −32.54%（七闸没一条过），
    # 报告里若只看到 sota 就会误读成"选出赢了"。qualified 必须由 gates 客观算，且能变红。
    orig_eval8 = NL.evaluate
    try:
        for gates_ok, want in ((True, True), (False, False)):
            gates8 = {"净年化>0": True, "超额>0": True, "换手≤0.5/天": gates_ok,
                      "换手≥0.05/天": True, "单年占比≤70%": True, "覆盖≥0.9": True}
            NL.evaluate = lambda *a, **k: {"ok": True, "metrics": {"超额(同池,dev)": 0.2},
                                           "legs": {}, "gates": dict(gates8)}
            loop8b = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={},
                               llm=FakeLLM(hyp_seq=["闸测机制"]))
            sum8 = loop8b.run_loops(1)
            ok(f"T8b 七闸{'全过' if gates_ok else '有未过'} ⇒ sota.qualified={want}",
               sum8["sota"]["qualified"] is want, str(sum8["sota"]["gates"]))
            ok(f"T8b 因子库条目带 qualified={want}", sum8["library"][0]["qualified"] is want, "")
    finally:
        NL.evaluate = orig_eval8

    # ---------------- T9 dry-run 冒烟：prompt 里真的喂了 SOTA 代码与五字段要求
    loop9 = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM(hyp_seq=["丙机制"]))
    hyp9 = loop9.propose()
    p9 = loop9.llm.prompts[-1]
    ok("T9 假设 prompt 含场景/字段/trace/SOTA/输出契约",
       all(k in p9 for k in ("# 场景", "# 面板字段", "# 历史实验", "# SOTA", "# 输出")), "")
    ok("T9 假设 prompt 含 RAG 档位与停滞开关",
       ("最简单" in p9) and ("允许换新方向" in p9 or "SOTA 或上一轮" in p9), "")
    fb9 = loop9.feedback(hyp9, [fake_exp("丙机制", 0.2)])
    p9b = loop9.llm.prompts[-1]
    ok("T9 判词 prompt 含五字段与「任何小改进」口径",
       all(k in p9b for k in ("Observations", "Feedback for Hypothesis", "New Hypothesis",
                              "Reasoning", "Replace Best Result")) and "小改进" in p9b, "")

    # ---------------- T10 场景段必须随口径变（提示词 bug 也是 bug）
    sc_long, sc_short = RL.scenario("long"), RL.scenario("short")
    ok("T10 做法 B 场景写明固定多头 + 增量=独立−镜像",
       "固定" in sc_short and "独立 − 镜像" in sc_short, "")

    # ---------------- T11 场景段必须与实际评价口径一致（2026-11-26 第二次踩同型）
    # 实况：`NL.evaluate()` 固定传 bottom_n=NL.BOTTOM_N（=5>0）⇒ 评的是**多空镜像**，
    # 而场景段写的是"纯做多" ⇒ 模型按纯多推理、读数却是多空（10 轮真跑就是这么跑的）。
    # 判据：写多空 ⟺ BOTTOM_N>0；多空场景里不许出现"纯做多"。
    if NL.BOTTOM_N > 0:
        ok("T11 BOTTOM_N>0 ⇒ 场景写多空镜像（不是纯做多）",
           "多空镜像" in sc_long and "纯做多" not in sc_long, f"BOTTOM_N={NL.BOTTOM_N}")
        ok("T11b 多空场景写明做空腿是「同一份分数的最低分」（防止模型以为空头另有因子）",
           "最低分" in sc_long, "")
        ok("T11c 多空场景目标 = 净年化（不是同池超额）",
           "净年化" in sc_long and "同池等权基准" not in sc_long, "")
    else:
        ok("T11 BOTTOM_N=0 ⇒ 场景写纯做多", "纯做多" in sc_long, "")

    # ---------------- T12 一轮多个因子（RD-Agent 原版口径：1 假设 → N 个 factor task）
    # 实况（2026-11-26 老板问"rdagent 是 3 个吧"）：我第一版把 `plan()` 写成"假设即因子"，
    # 一轮只出 1 个文件、只评 1 个；原版 `convert_response` 是 `for factor_name in response_dict` 建 N 个。
    out12 = Path(tempfile.mkdtemp())
    loop12 = RL.RdLoop(None, out12, sel={}, llm=FakeLLM(hyp_seq=["多因子机制"], plan_count=3),
                       dry_run=True, tasks_per_round=3)
    sum12 = loop12.run_loops(1)
    rec12 = [json.loads(x) for x in (out12 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()][0]
    files12 = sorted(p.name for p in out12.glob("factor_r1_h*.py"))
    ok("T12 一轮写 3 个因子文件（文件名 = factor_r{n}_h{i}_{机制 slug}.py，防重跑互覆盖）",
       files12 == [f"factor_r1_h{i}_factor{i}.py" for i in (1, 2, 3)],
       str(files12))
    ok("T12 一轮记录 3 个因子（tasks/factors 都齐全）",
       len(rec12.get("tasks") or []) == 3 and len(rec12.get("factors") or []) == 3, "")
    ok("T12 summary 自述每轮因子数", sum12.get("tasks_per_round") == 3, str(sum12.get("tasks_per_round")))
    ok("T12 三个因子的机制名互不相同（不是同一公式换参数）",
       len({f["mechanism"] for f in rec12["factors"]}) == 3, "")

    # ---------------- T13 一轮多因子：SOTA 只认"最好的那条"，整轮记录把三个都留下
    orig_eval13 = NL.evaluate
    try:
        def _eval13(path, pnl, **kw):
            m13 = re.search(r"_h(\d+)_", Path(str(path)).name)
            mult = {"2": 0.30}.get(m13.group(1) if m13 else "", 0.10)
            return {"ok": True, "metrics": {"超额(同池,dev)": mult}, "legs": {},
                    "gates": {"净年化>0": True, "超额>0": True}}

        NL.evaluate = _eval13
        out13 = Path(tempfile.mkdtemp())
        loop13 = RL.RdLoop(panel, out13, sel={}, llm=FakeLLM(hyp_seq=["择优机制"], plan_count=3),
                           tasks_per_round=3)
        sum13 = loop13.run_loops(1)
        rec13 = [json.loads(x) for x in (out13 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()][0]
        ok("T13 本轮指标取三条里最大的那一条（不是最后一条）",
           abs(float(rec13["metric"]) - 0.30) < 1e-12 and rec13["best"]["factor"] == "Factor2",
           f"metric={rec13['metric']} best={rec13['best']}")
        ok("T13 三个因子的读数都留在账上（可追溯，不是只留赢家）",
           [f["metric"] for f in rec13["factors"]] == [0.10, 0.30, 0.10],
           str([f["metric"] for f in rec13["factors"]]))
        ok("T13 SOTA 记的是赢家那条", "_h2_" in Path(sum13["sota"]["path"]).name,
           str(sum13["sota"]["path"]))
    finally:
        NL.evaluate = orig_eval13

    # ---------------- T14 tasks_per_round=1 仍可用（与窄循环"一轮一个"兼容）
    out14 = Path(tempfile.mkdtemp())
    loop14 = RL.RdLoop(None, out14, sel={}, llm=FakeLLM(hyp_seq=["单因子机制"], plan_count=3),
                       dry_run=True, tasks_per_round=1)
    loop14.run_loops(1)
    ok("T14 --tasks-per-round=1 ⇒ 只写 1 个文件", len(list(out14.glob("factor_r1_h*.py"))) == 1,
       str([p.name for p in out14.glob("factor_r1_h*.py")]))

    # ---------------- T15 ★4 失败账本：成功才拉黑；连续 RETRY_BUDGET 次才拉黑
    out15 = Path(tempfile.mkdtemp())
    loop15 = RL.RdLoop(None, out15, sel={}, llm=FakeLLM(), dry_run=True)
    hyp15 = RL.Hypothesis(hypothesis="h", mechanism="失败机制")
    t15 = RL.Task(name="失败机制", mechanism="失败机制")
    loop15.code = lambda h, t, i: ("", "NameError: name 'np' is not defined", out15 / "x.py")
    loop15.run = lambda h, t, code, i, path: RL.Experiment(
        hypothesis=h, tasks=[t], code=code, path=str(path), ok=False,
        err="NameError: name 'np' is not defined")
    loop15._code_and_run(hyp15, [t15])
    ok("T15 一次失败不拉黑（旧代码在 if not ok 之外 seen.add ⇒ 永久拉黑）",
       "失败机制" not in loop15.trace.seen and "失败机制" not in loop15.trace.blocked(),
       f"counts={loop15.trace.fail_counts}")
    ok("T15 失败进账本（签名 + 次数 + 时间）",
       loop15.trace.fail_counts.get("失败机制") == 1 and len(loop15.trace.failures) == 1
       and loop15.trace.failures[0]["sig"].startswith("NameError")
       and bool(loop15.trace.failures[0]["ts"]), str(loop15.trace.failures[:1])[:110])
    loop15._code_and_run(hyp15, [t15])
    ok("T15 连续 RETRY_BUDGET 次失败才拉黑", "失败机制" in loop15.trace.blocked()
       and loop15.trace.fail_counts.get("失败机制") == RL.RETRY_BUDGET,
       f"budget={RL.RETRY_BUDGET} counts={loop15.trace.fail_counts}")
    loop15.run = lambda h, t, code, i, path: RL.Experiment(
        hypothesis=h, tasks=[t], code=code, path=str(path), ok=True, metric=0.1)
    loop15._code_and_run(hyp15, [RL.Task(name="成功机制", mechanism="成功机制")])
    ok("T15 成功一次就拉黑（同一机制不再重复挖）", "成功机制" in loop15.trace.seen, "")

    # ---------------- T16 ★1 在线换皮闸：与 SOTA/库相关 ≥0.90 ⇒ 不算新发现
    out16 = Path(tempfile.mkdtemp())
    loop16 = RL.RdLoop(panel, out16, sel={}, llm=FakeLLM())
    lib16 = fake_exp("库因子", 0.30)
    lib16.scores = s
    loop16.trace.library.append(lib16)
    loop16.trace.sota, loop16.trace.sota_metric = lib16, 0.30
    name16, corr16 = loop16._dup_check(s)
    ok("T16 与因子库分数相同 ⇒ 判换皮（ρ≥CORR_DUP）",
       name16 == "库因子" and corr16 is not None and corr16 >= RL.dedup.CORR_DUP,
       f"{name16} ρ={corr16}")
    name16b, corr16b = loop16._dup_check(RL.RdLoop._ranks(s * -1.0))
    ok("T16 反向因子不算换皮", name16b == "", f"ρ={corr16b}")
    dup16 = fake_exp("换皮机制", 0.99)
    dup16.dup_of, dup16.dup_corr = name16, corr16
    fb16 = loop16.feedback(RL.Hypothesis(hypothesis="d", mechanism="换皮机制"), [dup16])
    ok("T16 换皮因子指标再高也不能刷新 SOTA", fb16.decision is False,
       f"metric=0.99 sota=0.30 decision={fb16.decision}")
    ok("T16 判词 prompt 点出换皮对象与相关系数",
       "换皮" in loop16.llm.prompts[-1] and "ρ=" in loop16.llm.prompts[-1], "")

    # ---------------- T17 ★2 断点续跑：state.json 每步落盘、load_state 恢复、SOTA 分数重算
    out17 = Path(tempfile.mkdtemp())
    loop17 = RL.RdLoop(None, out17, sel={}, llm=FakeLLM(hyp_seq=["续跑甲", "续跑乙"]), dry_run=True)
    loop17.run_loops(2)
    st17 = out17 / "state.json"
    ok("T17 每步落 state.json（断点续跑的前提）", st17.is_file(), str(st17))
    stj = json.loads(st17.read_text(encoding="utf-8"))
    ok("T17 state 含版本/轮号/去重集合/失败账本/错误知识库",
       stj.get("version") == 2 and stj.get("loop_no") == 2
       and set(stj.get("seen") or []) == loop17.trace.seen
       and "failures" in stj and (out17 / "err_kb.json").is_file(),
       f"loop_no={stj.get('loop_no')} seen={len(stj.get('seen') or [])}")
    loop17b = RL.RdLoop(None, out17, sel={}, llm=FakeLLM(hyp_seq=["续跑丙"]), dry_run=True)
    ok("T17 load_state 恢复轮号/trace/seen",
       loop17b.load_state() is True and loop17b.loop_no == 2
       and len(loop17b.trace.hist) == 2 and loop17b.trace.seen == loop17.trace.seen, "")
    loop17b.run_loops(1)
    ok("T17 续跑 1 轮 ⇒ 轮号接着走（不是从 1 重来）", loop17b.loop_no == 3
       and len((out17 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()) == 3,
       f"loop_no={loop17b.loop_no}")
    orig_eval17 = NL.evaluate
    try:
        NL.evaluate = lambda *a, **k: {"ok": True, "metrics": {"超额(同池,dev)": 0.25},
                                       "legs": {}, "gates": {"净年化>0": True}}
        out17c = Path(tempfile.mkdtemp())
        l17c = RL.RdLoop(panel, out17c, sel={}, llm=FakeLLM(hyp_seq=["有面板续跑"]),
                         tasks_per_round=1)
        l17c.run_loops(1)
        l17d = RL.RdLoop(panel, out17c, sel={}, llm=FakeLLM(hyp_seq=["下一轮"]), tasks_per_round=1)
        ok("T17b 续跑后 SOTA 还在", l17d.load_state() and l17d.trace.sota is not None, "")
        ok("T17b 续跑后 SOTA 分数用 probe_exec 重算（dedup/组合/OOS 才不换口径）",
           l17d.trace.sota is not None and l17d.trace.sota.scores is not None
           and len(l17d.trace.sota.scores) > 0, "")
        ok("T17b 续跑后 SOTA 指标不变",
           l17d.trace.sota_metric is not None and abs(float(l17d.trace.sota_metric) - 0.25) < 1e-12,
           str(l17d.trace.sota_metric))
    finally:
        NL.evaluate = orig_eval17

    # ---------------- T18 ★3 错误知识库：失败 ⇒ 下一次代码 prompt 带「以前踩过的坑」
    orig_probe18 = NL.probe_exec
    try:
        NL.probe_exec = lambda path, pnl: (None, "NameError: name 'np' is not defined")
        out18 = Path(tempfile.mkdtemp())
        loop18 = RL.RdLoop(panel, out18, sel={}, llm=FakeLLM(hyp_seq=["坏机制"]),
                           tasks_per_round=1)
        loop18.run_loops(1)
        ok("T18 失败写进错误知识库（带修法提示）",
           bool(loop18.trace.err_kb)
           and any((v or {}).get("hint") for v in loop18.trace.err_kb.values()),
           str(list(loop18.trace.err_kb.keys()))[:90])
        loop18.plan(RL.Hypothesis(hypothesis="h", mechanism="下一个"))
        p18 = loop18.llm.prompts[-1]
        ok("T18 下一次 prompt 带「以前踩过的坑」且含错误签名",
           "以前踩过的坑" in p18 and "NameError" in p18, "")
    finally:
        NL.probe_exec = orig_probe18

    # ---------------- T19 计量：summary 自述拉黑口径、每轮记录带换皮/失败数
    out19 = Path(tempfile.mkdtemp())
    loop19 = RL.RdLoop(None, out19, sel={}, llm=FakeLLM(hyp_seq=["账本机制"]), dry_run=True,
                       tasks_per_round=2)
    sum19 = loop19.run_loops(1)
    rec19 = [json.loads(x) for x in (out19 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()][0]
    ok("T19 summary 自述拉黑口径（retry_budget/n_seen/n_failures/n_err_kb/concurrency）",
       {"retry_budget", "n_seen", "n_failures", "n_err_kb", "concurrency"} <= set(sum19),
       str(sorted(set(sum19)))[:140])
    ok("T19 每轮记录带换皮列与失败数",
       {"n_dup", "n_failed"} <= set(rec19) and all("dup_of" in f for f in rec19["factors"]), "")

    # ---------------- T20 ★5 并发只并发"写代码"，产出仍是 3 个
    out20 = Path(tempfile.mkdtemp())
    loop20 = RL.RdLoop(None, out20, sel={}, llm=FakeLLM(hyp_seq=["并发机制"]),
                       dry_run=True, tasks_per_round=3, concurrency=2)
    sum20 = loop20.run_loops(1)
    ok("T20 --concurrency=2 仍写 3 个因子（评价始终串行）",
       len(list(out20.glob("factor_r1_h*.py"))) == 3 and sum20.get("concurrency") == 2,
       f"files={len(list(out20.glob('factor_r1_h*.py')))}")

    # ---------------- T21 429/超时退避；不可重试的错误必须直接抛（不许吞）
    class FlakyLLM:
        def __init__(self) -> None:
            self.n = 0

        def __call__(self, messages, *, max_tokens):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("HTTP 429 rate limit exceeded")
            return '{"ok": 1}'

    fl = FlakyLLM()
    loop21 = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel={}, llm=fl, dry_run=True)
    txt21, _dt21 = loop21._ask("hi", max_tokens=16)
    ok("T21 429 ⇒ 退避重试一次后成功", fl.n == 2 and txt21 == '{"ok": 1}'
       and loop21.cost["retries"] == 1,
       f"n={fl.n} retries={loop21.cost['retries']}")

    class BoomLLM:
        def __call__(self, messages, *, max_tokens):
            raise ValueError("bad schema")

    loop21b = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel={}, llm=BoomLLM(), dry_run=True)
    try:
        loop21b._ask("hi", max_tokens=16)
        ok("T21 不可重试错误直接抛（不吞、不计重试）", False, "没有抛")
    except ValueError as e:
        ok("T21 不可重试错误直接抛（不吞、不计重试）",
           "bad schema" in str(e) and loop21b.cost["retries"] == 0, str(e))

    print(f"\n=== PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1

if __name__ == "__main__":
    raise SystemExit(main())
