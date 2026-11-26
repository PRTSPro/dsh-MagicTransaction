# -*- coding: utf-8 -*-
r"""RD-Agent 骨架复刻（2026-11-26 老板令）—— 研究工场**迭代器**。

## 为什么要有这个文件

老板原话（2026-11-26）："你现在就把这个 Agent 的循环的机制，把它做成原本 RD Agent
的骨架，同时保留与我们这份项目的兼容"。

对照 `narrow_loop.py`（我 11-25 写的那版）实测差在哪：

| 维度 | RD-Agent（原版骨架） | narrow_loop（旧） |
|:--|:--|:--|
| 历史 | **全量 trace** + 上一轮 + **SOTA** 三份都进 prompt | `explored` 只有"名字+读数"，`last` 只有上一条，`best` 只有数字（**没有代码**） |
| 迭代方向 | 在 **SOTA 或上一轮上改**，也可以开新题 | **每轮强制换方向**（A/B 轮转、C1~C5 轮转）⇒ 变成枚举，永远在开局 |
| 判据 | `Replace Best Result`：**任何小改进**都替换 SOTA | 只知道"有没有创新高"，模型看不到差多少 |
| 因子库 | 超 SOTA 的进库，新因子**与库组合**后与 SOTA 比 | 无库，30 个因子各评各的 |
| 换方向 | **连续多轮没超 SOTA 才换** | 每轮都换 |
| 反馈 | 5 字段（Observations / Feedback / New Hypothesis / Reasoning / Replace Best） | `next` 一句建议，`verdict` 实测全空 |

## 骨架（与 `rdagent.scenarios.qlib` 一一对应）

1. `Trace`：`hist=[(hypothesis, experiment, feedback)]` + `sota` + `library`；
2. `propose()`：场景 + 全量 trace（最近 `EVOLVING_N` 轮全文、更早一行摘要）+ 上一轮 + SOTA（含**代码**）
   + RAG 档位（<15 轮先试简单因子 / ≥15 轮追高 IC）+ 停滞开关（连续 3 轮没超 SOTA 才允许换方向）；
3. `plan()`：**一个假设拆成 N 个因子实现**（`TASKS_PER_ROUND=3`，RD-Agent 的
   `QlibFactorHypothesis2Experiment.convert_response` 就是 `for factor_name in response_dict:` 逐个建
   `FactorTask`），按 `name/mechanism` 与历史及本轮内去重（原版 `unique_tasks`）；
4. `code()`：**每个因子各出一份代码**（`factor_r{n}_h{i}.py`）+ CoSTEER 式自愈（报错原样喂回，最多 `CODE_TRIES` 次）；
5. `run()`：`eval_core` 评价 + 七条反向闸 + **与因子库合成**后再比（RD-Agent 的组合口径）；
6. `feedback()`：5 字段结构化判词；`decision` 由**我们的客观指标**判，不信模型自报
   （一轮多个因子 = 取本轮**最好那条**与 SOTA 比，原版也是"实验超过 SOTA 就替换"）。

⚠️ 一轮 vs 三个因子（2026-11-26 老板指出后改的）：原版是「1 个假设（研究方向）→ N 个 factor task」，
不是一个假设就一个因子；旧的 `narrow_loop` 反而是「每轮 3 个假设各一个因子」—— 两个都不该混。
现在 `rd_loop` 走原版口径：1 假设 + `TASKS_PER_ROUND` 个因子。

## 与本项目的兼容层（一个都没动）

- 面板：`_panel_4h_92\daily_pv.parquet`（92 只、逐日宇宙过滤，见 docs §25/§26）；
- 评价：`eval_core.simulate_strategy`（滞回带 进 5 出 10、tiered 权重、10bp/边）；
- 判据：`narrow_loop._gates_from_sim` 七条反向闸（净>0 / 超额>0 / 卖出≥30 / 单年≤70% / 0.05≤换手≤0.5 / 覆盖≥0.9）；
- 做法 B：`--long-factor` 固定多头 + 空头腿独立分数（`evaluate_ls` 三组对照）；
- 产物：`工作区\研究工场\runs\rd-<ts>\{factor_r*_h*.py, rounds.jsonl, summary.json}`，与窄循环同构；
- 模型：`model_picker`（免费优先），`--model` 可手动钉；
- 进程闸：内存守卫 / 长任务后台跑，与既有纪律一致。

跑法（>5min，必须后台）：
    E:\A-data\.venv\Scripts\python.exe apps\research_lab\rd_loop.py --rounds 3 --panel <parquet>
或经 CLI：`cli.py native-run --engine rd --rounds 3`
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parent
ROOT = APP.parents[1]
sys.path.insert(0, str(APP))

WORK = ROOT / "工作区" / "研究工场"
PANEL = WORK / "_panel_4h_92" / "daily_pv.parquet"
SEED = APP / "seeds" / "crypto_xs_4h_ls_v1.md"

# 🔴 频率自适应必须在 `import eval_core` **之前**（`eval_core.BARS_YEAR/H_MAIN/H_ALT` 在模块导入时
# 求值；顺序反了会静默按日频 365 根/年算，4h 面板的年化与夏普全错 6 倍 —— 2026-11-26 冒烟第一次
# 就踩了：本模块先 import eval_core、再由 narrow_loop 触发 apply_env，于是守门拿到的 got 还是日频）。
# 同款顺序见 `narrow_loop.py:146-152`。
import freq_adapt  # noqa: E402

freq_adapt.apply_env(PANEL)

import eval_core  # noqa: E402
import model_picker  # noqa: E402
import narrow_loop as NL  # noqa: E402

#: 与旧栈 `QLIB_FACTOR_EVOLVING_N=2` 对齐：最近 N 轮在 trace 里给全文，更早只给一行摘要。
EVOLVING_N = 2
#: RD-Agent `prompts.yaml`：<15 轮先试"最简单最快"的因子，≥15 轮才追高 IC / 复杂结构。
RAG_SWITCH = 15
#: 连续多少轮没刷新 SOTA 才允许"换新方向"（RD-Agent：连续失败才换；旧版是每轮都换）。
STALL_ROUNDS = 3
#: 代码自愈次数（CoSTEER 的 debug 循环；窄循环是 2 次，这里给 3 次）。
CODE_TRIES = 3
#: 一轮出几个因子实现（RD-Agent 原版口径：**1 个假设 → 多个 factor task**）。
#: 证据（2026-11-26 核实源码 + 我们自己的历史 run）：
#: · `rdagent/scenarios/qlib/proposal/factor_proposal.py` 的
#:   `QlibFactorHypothesis2Experiment.convert_response` 是 `for factor_name in response_dict:` 建 task
#:   ⇒ 一个假设可以落成**多个** FactorTask；
#: · `rdagent/scenarios/qlib/prompts.yaml` 的 `factor_experiment_output_format` 示例就给到
#:   "factor name 1" / "factor name 2"（并写明不要省略号）⇒ 原版期望一轮 **≥2 个**；
#: · 我们自己的旧栈：2026-11-18 单轮产出 5 个因子、2026-11-19 五轮 19 个（≈3.8/轮）。
#: 所以 3 是这个项目的惯用值，也是老板 2026-11-25「每次三种假设」的落地口径。
TASKS_PER_ROUND = 3

NAME_RE = re.compile(r"[^\w\u4e00-\u9fa5]+")


# ------------------------------------------------------------------ 数据结构
@dataclass
class Hypothesis:
    hypothesis: str
    reason: str = ""
    mechanism: str = ""
    formula: str = ""
    parent: str = "new"          # sota | last | new（兼容层：让我们知道它是"改进"还是"新开题"）
    mutation: str = ""           # 改了哪一处、预期改善什么
    side: str = "long"

    def key(self) -> str:
        return NAME_RE.sub("", self.mechanism or self.hypothesis)[:24]


@dataclass
class Task:
    name: str                       # 因子名（英文标识符，对应 RD-Agent 的 factor_name）
    description: str = ""
    formulation: str = ""
    variables: str = ""
    mechanism: str = ""             # 机制短名（中文，去重与展示用）

    def key(self) -> str:
        return NAME_RE.sub("", self.mechanism or self.name)[:24]


@dataclass
class Experiment:
    hypothesis: Hypothesis
    tasks: list[Task] = field(default_factory=list)
    code: str = ""
    path: str = ""
    ok: bool = False
    err: str = ""
    metrics: dict = field(default_factory=dict)
    legs: dict = field(default_factory=dict)
    gates: dict = field(default_factory=dict)
    metric: float | None = None           # 排序指标：long=超额(同池,dev)（多空镜像时 = 净年化），short=空头腿增量
    composite: dict | None = None         # 与因子库合成后的读数（RD-Agent 的组合口径）
    scores: object = None                 # pd.Series 缓存，不发 JSON
    # 一轮可以出多个因子（RD-Agent：1 个假设 → 多个 factor task）。
    # `group` 只挂在"本轮最好的那一条"上，把同轮其余因子的读数带进 trace 渲染；
    # 这样 `trace.hist` 仍是 (假设, 实验, 判词) 三元组，不改既有渲染/回归契约。
    group: list["Experiment"] = field(default_factory=list)
    task_idx: int = 1


@dataclass
class Feedback:
    observations: str = ""
    hypothesis_evaluation: str = ""
    new_hypothesis: str = ""
    reason: str = ""
    decision: bool = False
    mode: str = "model"                   # model | heuristic（模型没回就退回客观判读）


def _num(x) -> str:
    return "n/a" if x is None else (f"{float(x):+.4f}" if isinstance(x, (int, float)) else str(x))


def _hyp_text(h: Hypothesis) -> str:
    return (f"{h.hypothesis}\n（机制 {h.mechanism}；父本 {h.parent}；改动 {h.mutation or '—'}；"
            f"推理 {h.reason or '—'}）")


def _exp_text(e: Experiment, *, with_code: bool = False, code_limit: int = 2500) -> str:
    rows = [f"ok={e.ok} err={e.err[:160]}",
            "读数：" + json.dumps({k: (round(v, 6) if isinstance(v, float) else v)
                                   for k, v in (e.metrics or {}).items()}, ensure_ascii=False)]
    if e.metric is not None:
        rows.append(f"排序指标：{e.metric:+.6f}")
    if e.group:
        rows.append("本轮全部因子（一轮出多个，只有最好的那条决定 SOTA）：")
        rows += [f"  - {x.hypothesis.mechanism or x.tasks[0].name if x.tasks else '?'}"
                 f"：排序指标 {_num(x.metric)} / ok={x.ok}" for x in e.group]
    if e.composite:
        rows.append("与因子库合成：" + json.dumps(
            {k: (round(v, 6) if isinstance(v, float) else v) for k, v in e.composite.items()},
            ensure_ascii=False))
    if e.gates:
        rows.append("反向闸：" + json.dumps(e.gates, ensure_ascii=False))
    if with_code:
        rows.append("代码：\n```python\n" + (e.code or "")[:code_limit] + "\n```")
    return "\n".join(rows)


class Trace:
    """RD-Agent 的 `Trace`：全量历史 + SOTA + 因子库。"""

    def __init__(self) -> None:
        self.hist: list[tuple[Hypothesis, Experiment, Feedback]] = []
        self.sota: Experiment | None = None
        self.sota_metric: float | None = None
        self.library: list[Experiment] = []
        self.stall = 0
        # 跨轮去重的键集合（机制短名；RD-Agent 也按 factor_name 去重）
        self.seen: set[str] = set()

    # -- 渲染（对应 prompts.yaml 的 hypothesis_and_feedback / last_ / sota_）
    def render_all(self, evolving_n: int = EVOLVING_N) -> str:
        if not self.hist:
            return "No previous hypothesis and feedback available since it's the first round."
        out: list[str] = []
        early = self.hist[:-evolving_n] if evolving_n > 0 else self.hist
        if early:
            out.append(f"（更早 {len(early)} 轮只给一行摘要；完整内容见 rounds.jsonl）")
            for i, (h, e, f) in enumerate(early, 1):
                out.append(f"- Trial {i}: {h.mechanism} ⇒ 指标 {_num(e.metric)}"
                           f" / ok={e.ok} / SOTA={f.decision} / {h.parent}")
        shown = self.hist[-evolving_n:] if evolving_n > 0 else self.hist
        for idx, (h, e, f) in enumerate(shown, start=len(early) + 1):
            out += [f"=========================================================",
                    f"# Trial {idx}：",
                    "## Hypothesis", _hyp_text(h),
                    "## Specific task",
                    "\n".join(f"- {t.name}: {t.formulation or t.description}" for t in e.tasks) or "（无）",
                    "## Result", _exp_text(e),
                    "## Feedback", f"Observation: {f.observations}",
                    f"Evaluation: {f.hypothesis_evaluation}",
                    f"Decision (Whether this experiment is SOTA): {f.decision}",
                    f"New Hypothesis (Given in feedback stage, just for reference, and can be accepted "
                    f"or rejected in the next round): {f.new_hypothesis}",
                    f"Reasoning (Justification for the new hypothesis): {f.reason}"]
        return "\n".join(out)

    def render_last(self) -> str:
        if not self.hist:
            return "No previous hypothesis and feedback available since it's the first round."
        h, e, f = self.hist[-1]
        return "\n".join(["## Hypothesis", _hyp_text(h), "## Specific task",
                          "\n".join(f"- {t.name}: {t.formulation or t.description}" for t in e.tasks) or "（无）",
                          "## Result", _exp_text(e), "## Feedback",
                          f"Evaluation: {f.hypothesis_evaluation}",
                          f"Decision (Whether this experiment is SOTA): {f.decision}",
                          f"New Hypothesis: {f.new_hypothesis}", f"Reasoning: {f.reason}"])

    def render_sota(self) -> str:
        if self.sota is None:
            return "（还没有 SOTA —— 第一轮先交一条最简单、最快能算的因子。）"
        h, e = self.sota.hypothesis, self.sota
        return "\n".join(["## Hypothesis", _hyp_text(h), "## Specific task",
                          "\n".join(f"- {t.name}: {t.formulation or t.description}" for t in e.tasks) or "（无）",
                          "## Code Implementation", "```python\n" + (e.code or "")[:2500] + "\n```",
                          "## Result", _exp_text(e)])

    def library_text(self) -> str:
        if not self.library:
            return "（因子库为空）"
        return "\n".join(f"- {e.hypothesis.mechanism}：单因子 {_num(e.metric)}"
                         + (f" / 合成 {_num((e.composite or {}).get('excess_ann'))}" if e.composite else "")
                         for e in self.library)


# ------------------------------------------------------------------ 提示词
def scenario(side: str = "long") -> str:
    """场景段按 side 参数化 —— 与**实际评价口径**保持一致（这是本文件最容易出的静默 bug）。

    ⚠️ 2026-11-26 踩过两次：
    1. 整段写死"多空模式"，纯多 run 里模型也按多空推理，判词开始讨论"空头腿增量 n/a"；
    2. `side="long"` 写成"**纯做多**"，但真正评它的 `NL.evaluate()` 固定传
       `bottom_n=NL.BOTTOM_N`，而 `BOTTOM_N=5>0` ⇒ 实际评的是**多空镜像**
       （做多前 5 + 做空后 5，各 0.5 敞口）。10 轮真跑（`rd-20261126-160332`）就是这么跑的：
       模型按纯多推理、读数却是多空。
    现在场景段由 `NL.BOTTOM_N` 决定，`tests/test_rd_loop.py` **T11** 钉住
    「写多空 ⟺ BOTTOM_N>0」，改任何一边都会红。
    """
    if side == "short":
        book = ("持仓：多头腿**固定为已验证的压缩首破因子**（不归你选，每期最高分 5 只）；"
                "空头腿用**你的分数**（分数越大越该做空，取最高分 5 只，滞回带 进 5 出 10）；"
                "总持仓锁 10 只。\n"
                "tiered 权重：每侧前 3 名合计 30%、其余 70% 均分。\n"
                "目标 = 多空组合的同池超额**高于「空头腿用多头分数镜像」**（增量 = 独立 − 镜像）。")
    elif NL.BOTTOM_N > 0:
        book = (f"持仓：**多空镜像** —— 做多分数最高 {NL.TOP_N} 只、做空分数最低 {NL.BOTTOM_N} 只"
                "（空头腿就是同一份分数的最低分，不是你另给的因子）；\n"
                f"每侧滞回带 进 {NL.TOP_N} 出 {NL.EXIT_RANK}（空头出 {NL.EXIT_RANK_SHORT}），"
                "总持仓锁 10 只、多空各 0.5 敞口。\n"
                "权重：tiered —— 每侧前 3 名合计拿该侧 30%、其余 70% 均分。\n"
                "目标 = **净年化**（多空 beta≈0，超额即净年化，不再减同池等权）。")
    else:
        book = ("持仓：**纯做多**，每期按分数取最高分 5 只，滞回带 进 5 出 10。\n"
                "权重：tiered —— 前 3 名合计 30%、其余 70% 均分。\n"
                "目标 = 扣成本后的**同池超额**（= 净年化 − 同池等权基准年化），不是绝对收益。")
    return f"""\
# 场景（固定，不可改）
加密 USDT 永续，4h 横截面面板：92 只标的、2022-01-01 起，逐日宇宙过滤（当日可交易且 qv_rank≤92）。
{book}
成本：taker 5bp/边 + 滑点 5bp/边（= 研究层口径）；资金费按持仓符号真实结算（多头付费、空头收费）。
评价段：dev = 2021-01-01~2024-12-31（OOS 绝不进反馈，只在最后对 SOTA 跑一次）。
七条反向闸（全过才算合格）：净年化>0 · 超额>0 · 卖出≥30 次 · 单年贡献≤70% · 0.05≤换手/天≤0.5 · 覆盖≥0.9。
"""


SCENARIO = scenario("long")  # 兼容既有引用（默认纯多口径）

HYP_SCHEMA = """回一个 JSON（不要别的话）：
{"hypothesis": "精确可检验的假设（2~3 句，说清具体做法与预期改善）",
 "reason": "为什么提它（≤2 句，必须引用上面的 trace/SOTA 读数）",
 "mechanism": "机制短名（中文，10 字内）",
 "formula": "打分公式伪码（score = rank(A) - rank(B)，写清每项怎么算）",
 "parent": "sota | last | new —— 这条是在谁的上面改的",
 "mutation": "相对父本改了**哪一处**、预期改善什么（一行）"}"""

PLAN_SCHEMA = """回一个 JSON（不要别的话）：键是**因子名**（英文标识符，可读），值是该因子的实现规格：
{"FactorName1": {"mechanism": "机制短名（中文，10 字内，**各不相同**）",
                 "description": "这个因子怎么算（一句话）",
                 "formulation": "打分公式伪码（score = rank(A) - rank(B)，写清每项怎么算）",
                 "variables": {"x": "变量含义"}},
 "FactorName2": {…}, "FactorName3": {…}}
要求：给出 **{n} 个**互相独立的因子（不是同一个公式换参数），按你的信心从高到低排。"""

FB_SCHEMA_5 = """回一个 JSON（不要别的话，字段名照抄）：
{"Observations": "2~3 句，**引用具体数字**（本轮最好的排序指标 vs SOTA 的）",
 "Feedback for Hypothesis": "这条假设被支持还是被推翻？为什么（成本/换手/稳定性）",
 "New Hypothesis": "下一轮该试什么（可以参考，下轮可采纳也可拒绝）",
 "Reasoning": "为什么由上面的观察推出这个新假设",
 "Replace Best Result": "yes 或 no"}"""


# ------------------------------------------------------------------ 主循环
class RdLoop:
    """RD-Agent 骨架的本地实现（LLM 可注入，便于回归测试不联网）。"""

    def __init__(self, panel: pd.DataFrame | None, out: Path, *, sel: dict,
                 side: str = "long", long_s=None, seed_text: str = "",
                 llm=None, evolving_n: int = EVOLVING_N, dry_run: bool = False,
                 side_label: str = "", tasks_per_round: int = TASKS_PER_ROUND) -> None:
        self.panel = panel
        self.out = Path(out)
        self.sel = sel
        self.side = side
        self.long_s = long_s
        self.seed_text = seed_text or ""
        self.llm = llm or self._default_llm
        self.evolving_n = evolving_n
        self.dry_run = dry_run
        self.side_label = side_label
        self.tasks_per_round = max(1, int(tasks_per_round))
        self.trace = Trace()
        self.loop_no = 0
        self.cost = {"calls": 0, "elapsed": 0.0}
        self.out.mkdir(parents=True, exist_ok=True)

    # -- LLM ---------------------------------------------------------
    def _default_llm(self, messages: list[dict], *, max_tokens: int) -> str:
        r = NL._call(messages, sel=self.sel, max_tokens=max_tokens)
        return r.get("text") or ""

    def _ask(self, prompt: str, *, max_tokens: int) -> tuple[str, float]:
        t0 = time.time()
        txt = self.llm([{"role": "user", "content": prompt}], max_tokens=max_tokens)
        dt = time.time() - t0
        self.cost["calls"] += 1
        self.cost["elapsed"] += dt
        return txt, dt

    # -- ① propose ---------------------------------------------------
    def propose(self) -> Hypothesis:
        rag = ("先试**最简单、最快能算**的因子（一两个 rolling/rank 就够），先把链路跑通。"
               if len(self.trace.hist) < RAG_SWITCH else
               "已经试过很多轮，现在要追**高 IC / 更复杂的结构**（多尺度、条件分层、跨维度组合），"
               "简单因子的空间基本挖完了。")
        stall = (f"🔴 已经连续 {self.trace.stall} 轮没有刷新 SOTA ⇒ **这一轮允许换新方向**"
                 f"（可以回到简单因子，别再在同一个机制上微调）。"
                 if self.trace.stall >= STALL_ROUNDS else
                 "优先在 **SOTA 或上一轮** 上做**一处改动**（新开题也可以，但要说明为什么不沿着 SOTA 改）。")
        parts = [scenario(self.side)]
        if self.side == "short":
            parts.append("# 🔴 本轮是「空头腿」候选（做法 B）\n"
                         "多头腿已固定、不归你选；你的分数**越大越该做空**（下游取最高分做空）。\n"
                         "不许把多头分数取负号；资金费单独排序已证伪，只能当辅助项。\n"
                         "目标是让「多空组合的同池超额」高于「空头腿用多头分数镜像」。\n")
        parts += [f"# 面板字段\n{NL.FIELDS}\n",
                  f"# 历史实验（全量 trace）\n{self.trace.render_all(self.evolving_n)}\n",
                  f"# 上一轮（重点参考）\n{self.trace.render_last()}\n",
                  f"# SOTA（当前最优，重点参考；可以在这上面改）\n{self.trace.render_sota()}\n",
                  f"# 因子库（已超过历史 SOTA 的因子；新因子会与它们**等权合成**后再比）\n"
                  f"{self.trace.library_text()}\n",
                  f"# 本轮策略\n{stall}\n{rag}\n"]
        if self.seed_text:
            parts.append(f"# 方向参考（种子，不是必须照做）\n{self.seed_text[:2500]}\n")
        parts.append(f"# 输出\n{HYP_SCHEMA}")
        txt, _ = self._ask("\n".join(parts), max_tokens=8000)
        d = NL._json_of(txt)
        hyp = Hypothesis(hypothesis=str(d.get("hypothesis") or "").strip(),
                         reason=str(d.get("reason") or ""),
                         mechanism=str(d.get("mechanism") or "").strip(),
                         formula=str(d.get("formula") or ""),
                         parent=str(d.get("parent") or "new").strip().lower(),
                         mutation=str(d.get("mutation") or ""),
                         side=self.side)
        if not hyp.hypothesis or not hyp.mechanism:
            raise ValueError(f"假设缺字段（hypothesis/mechanism）：{txt[:300]}")
        return hyp

    # -- ② plan（RD-Agent 的 Hypothesis2Experiment：一个假设 → N 个 factor task）---
    def plan(self, hyp: Hypothesis) -> list[Task]:
        """把**一个假设**拆成 `tasks_per_round` 个互相独立的因子实现（RD-Agent 原版口径）。

        为什么单独一次 LLM 调用：
        · 原版 `QlibFactorHypothesis2Experiment.prepare_context/convert_response` 就是独立一步
          （假设是"研究方向"，task 才是"可实现的公式"），并且它把 `for factor_name in response_dict`
          里每个键都建一个 `FactorTask`；
        · 我们的旧窄循环是"每轮 3 个**假设**"（3 个机制各写一份代码），跟原版不是一个层次
          —— 老板 2026-11-26 问的就是这件事（"rdagent 是 3 个吧"）。
        去重：与 `trace` 里出现过的机制名（`Task.key()`）比，同轮内也去重；全被去重掉就 fail-closed。
        """
        seen = set(self.trace.seen)
        parts = [f"# 任务\n把下面这条**假设**拆成 {self.tasks_per_round} 个**互相独立**的因子实现"
                 f"（每个因子一个文件、各自算分；不是同一公式换参数）。\n",
                 f"# 假设\n{_hyp_text(hyp)}\n",
                 f"# 面板字段\n{NL.FIELDS}\n",
                 f"# 已经试过的机制（名字不要再撞）\n"
                 + ("、".join(sorted(seen)) if seen else "（还没有）") + "\n"]
        if self.seed_text:
            parts.append(f"# 方向参考（种子，不是必须照做）\n{self.seed_text[:1500]}\n")
        parts.append(f"# 输出\n{PLAN_SCHEMA.replace('{n}', str(self.tasks_per_round))}")
        txt, _ = self._ask("\n".join(parts), max_tokens=8000)
        d = NL._json_of(txt)
        if not isinstance(d, dict) or not d:
            raise ValueError(f"拆解结果不是 JSON 对象：{txt[:300]}")
        tasks: list[Task] = []
        dropped: list[str] = []
        for name, spec in d.items():
            if not isinstance(spec, dict):
                continue
            mech = str(spec.get("mechanism") or name).strip()
            t = Task(name=str(name).strip(), description=str(spec.get("description") or ""),
                     formulation=str(spec.get("formulation") or ""),
                     variables=json.dumps(spec.get("variables") or {}, ensure_ascii=False),
                     mechanism=mech)
            k = t.key()
            if not k or k in seen or any(k == x.key() for x in tasks):
                dropped.append(t.name)
                continue
            seen.add(k)
            tasks.append(t)
            if len(tasks) >= self.tasks_per_round:
                break
        if not tasks:
            raise ValueError(f"拆出的因子全被去重掉了（dropped={dropped}）—— 换一条假设")
        self._last_dropped = dropped
        return tasks

    # -- ③ code（CoSTEER 式自愈；**每个 task 各出一份代码**）-------------
    def code(self, hyp: Hypothesis, task: Task, idx: int) -> tuple[str, str, Path]:
        contract = NL.CONTRACT_SHORT if self.side == "short" else NL.CONTRACT
        parent_code = ""
        if hyp.parent in ("sota", "last"):
            src = self.trace.sota if hyp.parent == "sota" else (
                self.trace.hist[-1][1] if self.trace.hist else None)
            if src is not None and src.code:
                parent_code = (f"# 父本代码（{hyp.parent}；`mutation` 只改这一处，其余不要动）\n"
                               f"```python\n{src.code[:4000]}\n```\n")
        name = f"factor_r{self.loop_no}_h{idx}.py"
        path = self.out / name
        err_hist = []
        for attempt in range(1, CODE_TRIES + 1):
            parts = [f"# 任务\n把下面这个**因子实现**写成代码（本轮共 {self.tasks_per_round} 个因子，"
                     f"这是第 {idx} 个：{task.name}）。\n",
                     f"# 因子规格\n名称 {task.name}\n机制 {task.mechanism}\n"
                     f"怎么算 {task.formulation or task.description}\n变量 {task.variables}\n",
                     f"# 所属假设（方向）\n{_hyp_text(hyp)}\n",
                     f"# 面板字段\n{NL.FIELDS}\n"]
            if parent_code:
                parts.append(parent_code)
            if err_hist:
                parts.append("# 上一次的错误（原样给你，改掉它）\n" + "\n".join(err_hist[-2:]) + "\n")
            parts.append(f"# 代码契约\n{contract}")
            txt, _ = self._ask("\n".join(parts), max_tokens=16000)
            try:
                code = NL._code_of(txt)
            except ValueError as e:
                err_hist.append(f"第 {attempt} 次：{e}")
                continue
            path.write_text(code, encoding="utf-8")
            if self.dry_run:
                return code, "", path
            _s, err = NL.probe_exec(path, self.panel)
            if _s is not None:
                return code, "", path
            err_hist.append(f"第 {attempt} 次运行失败：{err[-1200:]}")
        return "", "\n".join(err_hist[-3:]), path

    # -- ④ run（评价 + 组合口径）-------------------------------------
    def _composite_scores(self, s: pd.Series) -> pd.Series | None:
        libs = [e.scores for e in self.trace.library if e.scores is not None]
        if not libs:
            return None
        frames = [self._ranks(x) for x in [s] + libs]
        acc = frames[0]
        for f in frames[1:]:
            acc = acc.add(f, fill_value=np.nan)
        comp = acc / float(len(frames))
        return comp

    @staticmethod
    def _ranks(s: pd.Series) -> pd.Series:
        w = s.unstack("instrument")
        r = w.rank(axis=1, pct=True)
        out = r.stack()
        out.index = out.index.set_names(["datetime", "instrument"])
        return out.swaplevel("instrument", "datetime").sort_index()

    def run(self, hyp: Hypothesis, task: Task, code: str, idx: int, path: Path) -> Experiment:
        exp = Experiment(hypothesis=hyp, tasks=[task], code=code, path=str(path), task_idx=idx)
        if self.dry_run:
            exp.ok, exp.err = True, ""
            return exp
        if not code or not path.is_file():
            exp.ok, exp.err = False, "没有可用代码（自愈用尽）"
            return exp
        s, err = NL.probe_exec(path, self.panel)
        if s is None:
            exp.ok, exp.err = False, err
            return exp
        exp.scores = s
        if self.side == "short":
            ev = NL.evaluate_ls(path, self.panel, long_s=self.long_s)
            metric_key = "空头腿超额(dev)"
        else:
            ev = NL.evaluate(path, self.panel)
            metric_key = "超额(同池,dev)"
        if not ev.get("ok"):
            exp.ok, exp.err = False, str(ev.get("err") or "评价失败")
            return exp
        exp.ok = True
        exp.metrics = ev.get("metrics") or {}
        exp.legs = ev.get("legs") or {}
        exp.gates = ev.get("gates") or {}
        m = exp.metrics.get(metric_key)
        exp.metric = float(m) if isinstance(m, (int, float)) else None
        # RD-Agent 的组合口径：新因子与因子库等权合成后再比（只对纯多有意义）
        comp_s = self._composite_scores(s) if self.side == "long" else None
        if comp_s is not None:
            kw = dict(top_n=NL.TOP_N, exit_rank=NL.EXIT_RANK, bottom_n=NL.BOTTOM_N,
                      exit_rank_short=NL.EXIT_RANK_SHORT, weight_mode=NL.WEIGHT_MODE,
                      start=eval_core.DEV_START, end=eval_core.DEV_END)
            sim = eval_core.simulate_strategy(comp_s, self.panel, **kw)
            exp.composite = {k: sim.get(k) for k in
                             ("net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day")}
        return exp

    # -- ⑤ feedback（5 字段 + 客观 decision；一轮多个因子时按"最好那条"判）----
    def feedback(self, hyp: Hypothesis, exps: list[Experiment]) -> Feedback:
        sota_m = self.trace.sota_metric
        ok_exps = [e for e in exps if e.ok and e.metric is not None]
        decision = False
        if ok_exps:
            best = max([e.metric for e in ok_exps]
                       + [e.composite["excess_ann"] for e in ok_exps
                          if e.composite and e.composite.get("excess_ann") is not None])
            decision = bool(sota_m is None or best > sota_m + 1e-12)
            for e in ok_exps:                     # 单因子排序指标与合成读数取最大，作为该条的"指标"
                e.metric = float(max([e.metric] + ([e.composite["excess_ann"]]
                                                   if e.composite and e.composite.get("excess_ann") is not None
                                                   else [])))
        fb = Feedback(decision=decision, mode="heuristic")
        if not ok_exps:
            why = "；".join(f"{e.tasks[0].name}: {e.err[:80]}" for e in exps) if exps else "没有因子"
            fb.observations = f"本轮没能评价任何因子：{why[:300]}"
            fb.hypothesis_evaluation = "假设没有被检验（代码没跑起来），不算推翻也不算支持。"
            fb.reason = "先把编译/运行跑通再谈经济逻辑。"
            return fb
        best_exp = max(ok_exps, key=lambda e: e.metric)
        table = ("| 因子 | 机制 | 排序指标 | 换手/天 | ok |\n|:--|:--|--:|--:|:--|\n"
                 + "\n".join(f"| {e.tasks[0].name} | {e.tasks[0].mechanism} | {_num(e.metric)} | "
                             f"{_num((e.metrics or {}).get('换手/天'))} | {e.ok} |" for e in exps)
                 + f"\n| **SOTA（历史）** | {self.trace.sota.hypothesis.mechanism if self.trace.sota else '—'} "
                   f"| {_num(sota_m)} | — | — |")
        gates = json.dumps(best_exp.gates or {}, ensure_ascii=False)
        prompt = "\n".join([
            scenario(self.side),
            f"# 本轮假设\n{_hyp_text(hyp)}\n",
            f"# 本轮读数（{len(exps)} 个因子，当前 vs SOTA）\n{table}\n",
            f"# 最好的那条的反向闸\n{gates}\n",
            "# 判读要求\n"
            "- 先看排序指标：多空/空头腿看「空头腿增量」，纯多看「同池超额」；净年化会被 beta 骗。\n"
            "- 换手 >0.5/天 = 成本撑不住，要在判词里点名；<0.05/天 = 退化成买入持有。\n"
            "- 「Replace Best Result」：**任何小改进都算 yes**（RD-Agent 口径），但要引用数字。\n",
            f"# 输出\n{FB_SCHEMA_5}"])
        try:
            txt, _ = self._ask(prompt, max_tokens=6000)
            d = NL._json_of(txt)
            fb.observations = str(d.get("Observations") or "")[:1200]
            fb.hypothesis_evaluation = str(d.get("Feedback for Hypothesis") or "")[:1200]
            fb.new_hypothesis = str(d.get("New Hypothesis") or "")[:1200]
            fb.reason = str(d.get("Reasoning") or "")[:1200]
            fb.mode = "model"
        except Exception as e:  # noqa: BLE001 - 模型没回不允许打断循环
            fb.observations = f"（模型判词解析失败：{type(e).__name__}: {e}；用客观判读兜底）"
            fb.hypothesis_evaluation = ("刷新了 SOTA" if decision else "没超过 SOTA")
        best_exp.group = exps
        return fb

    # -- step / loop -------------------------------------------------
    def step(self) -> dict:
        self.loop_no += 1
        rec: dict = {"round": self.loop_no, "side": self.side, "ts": time.strftime("%F %T")}
        try:
            hyp = self.propose()
        except Exception as e:  # noqa: BLE001
            rec.update({"status": "propose_fail", "err": f"{type(e).__name__}: {e}"})
            self._append(rec)
            return rec
        rec["hyp"] = {"mechanism": hyp.mechanism, "formula": hyp.formula,
                      "parent": hyp.parent, "mutation": hyp.mutation}
        try:
            tasks = self.plan(hyp)
        except Exception as e:  # noqa: BLE001
            rec.update({"status": "dup_or_plan_fail", "err": str(e)})
            self._append(rec)
            return rec
        rec["tasks"] = [{"name": t.name, "mechanism": t.mechanism, "formulation": t.formulation}
                        for t in tasks]
        dropped = getattr(self, "_last_dropped", [])
        if dropped:
            rec["tasks_dropped"] = dropped
        exps: list[Experiment] = []
        for i, t in enumerate(tasks, 1):
            code, err, path = self.code(hyp, t, i)
            exp = self.run(hyp, t, code, i, path)
            if not exp.ok and err:
                exp.err = err
            exps.append(exp)
            self.trace.seen.add(t.key())
        fb = self.feedback(hyp, exps)
        ok_exps = [e for e in exps if e.ok and e.metric is not None]
        best = max(ok_exps, key=lambda e: e.metric) if ok_exps else exps[0]
        self.trace.hist.append((hyp, best, fb))
        # SOTA / 因子库 / 停滞计数（只看本轮最好的那条）
        if fb.decision and best.ok:
            self.trace.sota = best
            self.trace.sota_metric = best.metric
            self.trace.library.append(best)
            self.trace.stall = 0
        else:
            self.trace.stall += 1
        rec.update({"status": "ok" if (ok_exps or self.dry_run) else "eval_fail",
                    "best": {"factor": best.tasks[0].name, "mechanism": best.tasks[0].mechanism,
                             "metric": best.metric, "path": best.path},
                    "factors": [{"factor": e.tasks[0].name, "mechanism": e.tasks[0].mechanism,
                                 "ok": e.ok, "err": e.err[:200], "metric": e.metric,
                                 "metrics": e.metrics, "gates": e.gates,
                                 "composite": e.composite, "path": e.path} for e in exps],
                    "metrics": best.metrics, "metric": best.metric,
                    "composite": best.composite, "gates": best.gates,
                    "decision": fb.decision, "stall": self.trace.stall,
                    "feedback": {"observations": fb.observations,
                                 "evaluation": fb.hypothesis_evaluation,
                                 "new_hypothesis": fb.new_hypothesis,
                                 "reason": fb.reason, "mode": fb.mode}})
        self._append(rec)
        return rec

    def _append(self, rec: dict) -> None:
        p = self.out / "rounds.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def oos(self) -> dict:
        """循环结束后只对 SOTA 跑一次 OOS（绝不进反馈）。"""
        sota = self.trace.sota
        if sota is None or sota.scores is None or self.panel is None:
            return {}
        kw = dict(top_n=NL.TOP_N, exit_rank=NL.EXIT_RANK, bottom_n=NL.BOTTOM_N,
                  exit_rank_short=NL.EXIT_RANK_SHORT, weight_mode=NL.WEIGHT_MODE,
                  start=eval_core.OOS_START, end=eval_core.OOS_END)
        sim = eval_core.simulate_strategy(sota.scores, self.panel, **kw)
        return {k: sim.get(k) for k in
                ("net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day", "n_days")}

    def run_loops(self, n: int) -> dict:
        for i in range(1, n + 1):
            t0 = time.time()
            rec = self.step()
            g = rec.get("gates") or {}
            ok7 = bool(g) and all(g.values())
            best = rec.get("best") or {}
            nf = len(rec.get("factors") or [])
            print(f"[{i}/{n}] {rec.get('status')} 假设={rec.get('hyp', {}).get('mechanism')} "
                  f"因子数={nf} 最好={best.get('mechanism') or '—'} "
                  f"指标={_num(rec.get('metric'))} 七闸={'全过' if ok7 else '未过'} "
                  f"SOTA={rec.get('decision')} "
                  f"stall={rec.get('stall')} 用时={time.time() - t0:.0f}s", flush=True)
        sota = self.trace.sota
        summary = {"mode": f"rd-{self.side}", "loops": n, "side": self.side,
                   "tasks_per_round": self.tasks_per_round,
                   # 口径自述（2026-11-26 踩过：旧 summary 只写 side，读不出实际是多空镜像）
                   "book": "ls-mirror" if (self.side == "long" and NL.BOTTOM_N > 0)
                           else ("ls-fixed-long" if self.side == "short" else "long-only"),
                   "bottom_n": NL.BOTTOM_N if self.side == "long" else 0,
                   # qualified = 七条反向闸全过；SOTA 只是"本 run 内最好"，不等于合格
                   "sota": ({"mechanism": sota.hypothesis.mechanism,
                             "metric": sota.metric,
                             "qualified": bool(sota.gates) and all(sota.gates.values()),
                             "path": sota.path,
                             "gates": sota.gates} if sota else None),
                   "library": [{"mechanism": e.hypothesis.mechanism, "metric": e.metric,
                                "qualified": bool(e.gates) and all(e.gates.values()),
                                "path": e.path} for e in self.trace.library],
                   "n_sota_refresh": len(self.trace.library),
                   "cost": self.cost, "oos": self.oos()}
        (self.out / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        prog="rd_loop", description="RD-Agent 骨架：全量 trace + SOTA 演进 + 因子库组合 + 5 字段判词")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", default="", help="留空=自动选（免费优先）")
    ap.add_argument("--panel", default=str(PANEL))
    ap.add_argument("--seed", default=str(SEED), help="种子文件（只做方向参考）")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--long-factor", default="", help="做法 B：固定多头因子（之后只挖空头腿）")
    ap.add_argument("--evolving-n", type=int, default=EVOLVING_N)
    ap.add_argument("--tasks-per-round", type=int, default=TASKS_PER_ROUND,
                    help=f"一轮出几个因子实现（RD-Agent 原版口径：1 个假设 → N 个 factor task；默认 {TASKS_PER_ROUND}）")
    ap.add_argument("--dry-run", action="store_true", help="只跑假设+代码，不评价")
    a = ap.parse_args(argv)

    panel_path = Path(a.panel)
    if not panel_path.is_file() and not a.dry_run:
        print(f"✗ 面板不存在：{panel_path}")
        return 2
    if panel_path.is_file():
        info = freq_adapt.infer(panel_path)
        want = {"bars_year": info["bars_year"], "h": info["h"], "h5": info["h5"]}
        got = {"bars_year": eval_core.BARS_YEAR, "h": eval_core.H_MAIN, "h5": eval_core.H_ALT}
        if want != got:
            print(f"✗ 频率口径不一致：面板 {want} vs eval_core {got} ⇒ 拒绝运行")
            return 2
    panel = None if a.dry_run else eval_core.load_panel(panel_path)
    long_s = None
    side = "long"
    if a.long_factor:
        p = Path(a.long_factor)
        if not p.is_file():
            print(f"✗ --long-factor 不存在：{p}")
            return 2
        if panel is not None:
            long_s, lerr = NL.probe_exec(p, panel)
            if long_s is None:
                print(f"✗ 固定多头因子跑不起来：\n{lerr}")
                return 2
        side = "short"
    out = Path(a.out_dir) if a.out_dir else WORK / "runs" / f"rd-{time.strftime('%Y%m%d-%H%M%S')}"
    sel = ({"model": a.model, "credit": None, "reason": "手动指定", "chain": [a.model], "quota": None}
           if a.model else model_picker.choose(need_tools=False))
    seed_text = Path(a.seed).read_text(encoding="utf-8") if Path(a.seed).exists() else ""
    print(f"=== RD 骨架 rounds={a.rounds} 每轮因子={a.tasks_per_round} side={side} "
          f"model={sel['model']} out={out} ===", flush=True)
    loop = RdLoop(panel, out, sel=sel, side=side, long_s=long_s, seed_text=seed_text,
                  evolving_n=a.evolving_n, dry_run=a.dry_run,
                  tasks_per_round=a.tasks_per_round)
    summary = loop.run_loops(a.rounds)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
