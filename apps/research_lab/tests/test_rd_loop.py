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

## 2026-11-26 第三轮（P1~P4：对齐 RD-Agent 的谱系 / 代码演进 / 预算闸 / 成本记账）

- **T22 / T22b / T24 面板指纹**：`--resume` 不许跨面板续跑。换面板（换库、换频率、补数后重算）
  续跑会让 SOTA 分数、去重、组合、OOS 全部静默换口径 —— 这种错口径比崩溃更贵。
  `state.json` 记**文件字节** sha256 + rows；sha 或 rows 任一不同 ⇒ `PanelMismatch` / rc=3。
- **T23 预算闸**：`--max-seconds`（对齐 `rdagent/utils/workflow/loop.py:173-193` 的 timer）——
  超预算要**正常收尾**（写 summary + state、`stopped_by="budget"`），不许抛异常半途而废
  （半途而废会让 state.json 与 rounds.jsonl 停在两处不一致的位置）。
- **T25 / T25b / T25c 谱系（DAG）**：`--lineage multi` 额外喂「另一条成功分支」（机制名与 SOTA
  不同、指标最高的成功实验）的**代码**，并把参考轮次下标写进 `rounds.jsonl` 的 `parents`；
  缺省 `sota` 必须**逐字**等于改前 prompt（金标 sha256 卡住 —— 这批升级不许顺手改口径）。
- **T27 / T28 / T29 软失败 ≠ 硬失败**：覆盖率低 / 每 bar 不同值太少 = "能跑但差" ⇒ 这份代码留成
  variant、再给一次改进机会；两次都差也**照样拿去评价**（ok=True + `soft_issues` 留痕）。
  只有跑不起来（异常 / 全 NaN / index 不对）才走 `CODE_TRIES` 自愈 + 失败账本。
- **T30 token/费用记账**：LLM 回的 `usage`（两种字段命名）累加进 `cost["tokens_in"/"tokens_out"]`；
  没单价表就 `usd=None`（端点只给 `[xN.NN credit]` 倍率，反推美元就是编数）。

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_rd_loop.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」F14。
"""
from __future__ import annotations

import hashlib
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

import rd_loop as RL  # noqa: E402
import eval_core as EC  # noqa: E402
import narrow_loop as NL  # noqa: E402
# 顺序有讲究（2026-11-26 第三轮实测）：`rd_loop` 导入时按默认面板调 `freq_adapt.apply_env()`
# 写 `ADATA_RESEARCH_*` 环境变量，**必须早于 `eval_core` 求值**。旧序（先 EC 再 RL）会让
# `eval_core.BARS_YEAR/BARS_H` 停在日频 365，而 fixture 面板是 4h ⇒ 整套回归在"4h 面板 + 日频窗口"
# 的假口径下跑（`freq_adapt.apply_env` docstring 明写"必须在 import eval_core 之前调用"）。

# 🔴 2026-11-28（老板点3）：缺省口径已从「旧九闸 + 单指标」换成「评分卡四闸 + 三模板」。
# 本文件全部 133 例钉的是**旧口径的逐位行为**（老口径没删，仍可用 `--legacy-gates` 跑到），
# 所以这里把构造器统一切回老口径；新口径的接线由 `tests/test_rd_scorecard_wiring.py` 钉。
_RdLoopRaw = RL.RdLoop


class _LegacyRdLoop(_RdLoopRaw):
    """老口径构造器：`legacy_gates=True`（继承而非包装，保住 `_ranks` 这类类级方法）。"""

    def __init__(self, *a, **kw):
        kw.setdefault("legacy_gates", True)
        super().__init__(*a, **kw)


RL.RdLoop = _LegacyRdLoop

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
                 plan_count: int | None = None, code_seq: list[str] | None = None,
                 usage: dict | None = None) -> None:
        self.replace_best = replace_best
        self.code = code
        #: ★P3：第 n 次「代码契约」用第 n 条（越界用最后一条）—— 验「软失败后再改一版」
        self.code_seq = list(code_seq or [])
        #: ★P4：给了就按 `narrow_loop._call` 的真实形状回 `{"text": …, "usage": …}`
        self.usage = dict(usage) if usage else None
        self.hyp_seq = list(hyp_seq or [])
        self.plan_mechs = plan_mechs
        self.plan_count = int(plan_count if plan_count is not None else RL.TASKS_PER_ROUND)
        self.n_hyp = 0
        self.n_plan = 0
        self.n_code = 0
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict], *, max_tokens: int):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        text = self._compose(prompt)
        if self.usage is not None:          # ★P4：模拟真实后端把 usage 一起回来
            return {"text": text, "usage": dict(self.usage), "model": "fake"}
        return text

    def _compose(self, prompt: str) -> str:
        if "Observations" in prompt and "Replace Best Result" in prompt:
            return json.dumps({
                "Observations": "本轮排序指标见上表。",
                "Feedback for Hypothesis": "证据不足以支持该假设。",
                "New Hypothesis": "下一轮试试更简单的因子。",
                "Reasoning": "因为换手太高、成本吃光信号。",
                "Replace Best Result": self.replace_best,
            }, ensure_ascii=False)
        if "# 代码契约" in prompt:
            if self.code_seq:
                code = self.code_seq[min(self.n_code, len(self.code_seq) - 1)]
            else:
                code = self.code
            self.n_code += 1
            return "```python\n" + code + "```"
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


# ------------------------------------------------- P1~P4 回归用的脚手架（第三轮）
#: 与 `narrow_loop.probe_exec` 逐字同款的**软失败**文本（覆盖率门那条：跑得起来、质量不够）
SOFT_ERR = ("因子非 NaN 只有 12.0%（144/1200 行）—— 太稀疏，覆盖率门 MIN_COV=0.9 必红；"
            "先用 min_periods 放宽预热，或换更稳的字段")
#: `--lineage sota`（缺省）的 propose prompt 金标：改前改后必须**逐字**一致。
#: 出处：改前版（`git show HEAD:apps/research_lab/rd_loop.py`）与现版对同一 fixture 各跑一次
#: propose，sha256 相同。**只在"明确决定改 prompt 口径"时才更新它，并写明原因。**
#:
#: 2026-11-27 更新（唯一一次主动改口径，理由是老板令）：
#:   ① 反向闸行补「头腰差>0bp」（老板 m05029「判为不合格」⇒ 头腰差闸已是第 ⑨ 条真闸）；
#:   ② 场景 dev 段从写死 `2021-01-01` 改为 `{eval_core.DEV_START}~{eval_core.DEV_END}`
#:      （老板 m05029「都统一到 2022 年起」）；
#:   ③ 赔率优先（m05328）：胜率闸关掉时文案写「只报告、不判闸」，不再是写死 60%；
#:      且「盈亏比≥… / 胜率≥…（纯价格腿逐回合）」这一行**只在开了对应闸时才出现**
#:      （mix 场景不许出现纯价格腿口径 ⇒ 由 test_price_leg 的 T5b 钉住）。
#: 这三条都是**口径变更**，不是顺手改文案 —— 因此金标重签。
GOLD_PROMPT_SHA = "0adaaca80caa914dc4c94e7a062e3990d930258877217e3d3a24fc875f9eca16"


def _good_series(panel: pd.DataFrame) -> pd.Series:
    """`GOOD_CODE` 的等价 Series（给打桩的 `probe_exec` 用，省一次 exec）。"""
    close = panel["$close"].unstack("instrument").sort_index()
    return (-close.rank(axis=1, pct=True)).stack().swaplevel().sort_index()


def _lineage_trace(n_branches: int = 2) -> RL.Trace:
    """两条成功分支的 fixture（甲 0.30 在前 = SOTA、乙 0.25 在后 = 另一条分支）。"""
    tr = RL.Trace()
    exps = []
    for mech, metric, mark in (("机制甲", 0.30, "分支-A"), ("机制乙", 0.25, "分支-B"))[:n_branches]:
        e = fake_exp(mech, metric, code=GOOD_CODE + f"\n# {mark} 标记\n")
        tr.hist.append((e.hypothesis, e, RL.Feedback()))
        exps.append(e)
    tr.sota, tr.sota_metric, tr.library = exps[0], 0.30, [exps[0]]
    tr.stall = 1
    return tr


def _propose_prompt(tr: RL.Trace, **kw) -> tuple[str, list[int]]:
    """在给定 trace 上跑一次 `propose()`，回 (prompt, parents)。"""
    loop = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM(), dry_run=True, **kw)
    loop.trace = tr
    hyp = loop.propose()
    return loop.llm.prompts[-1], list(hyp.parents)


def _stub_evaluate(metric_by_marker: dict[str, float]):
    """按因子文件里的标记给指标（不跑真引擎：这批回归验的是骨架，不是绩效）。"""

    def _ev(path, pnl=None, **kw):
        p = Path(path)
        txt = p.read_text(encoding="utf-8") if p.is_file() else ""
        m = next((v for k, v in metric_by_marker.items() if k in txt), 0.0)
        return {"ok": True, "metrics": {"超额(同池,dev)": m, "换手/天": 0.05},
                "legs": {}, "gates": {"净年化>0": True}}

    return _ev


def _rounds(out: Path) -> list[dict]:
    p = Path(out) / "rounds.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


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
       stj.get("version") == 3 and stj.get("loop_no") == 2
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

    # ==================== P1 ★面板指纹（缺 #4）+ 预算闸（缺 #5）====================
    panel_file = Path(tempfile.mkdtemp()) / "panel.parquet"
    panel.to_parquet(panel_file)
    file_sha = RL._sha256_file(panel_file)
    orig_eval22 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({})
        out22 = Path(tempfile.mkdtemp())
        loop22 = RL.RdLoop(panel, out22, sel={}, llm=FakeLLM(hyp_seq=["指纹甲"]),
                           tasks_per_round=1, panel_path=panel_file)
        loop22.run_loops(1)
        st22 = json.loads((out22 / "state.json").read_text(encoding="utf-8"))
        fp22 = st22.get("panel") or {}
        ok("T22 state.json 记面板指纹（文件字节 sha256 长 64 + rows + freq + bars_year）",
           len(str(fp22.get("sha256") or "")) == 64 and fp22.get("sha256") == file_sha
           and fp22.get("source") == "file" and int(fp22.get("rows") or 0) == len(panel)
           and fp22.get("freq") == "4h" and int(fp22.get("bars_year") or 0) == 2190,
           f"sha={str(fp22.get('sha256'))[:8]}… rows={fp22.get('rows')} "
           f"freq={fp22.get('freq')} src={fp22.get('source')}")
        ok("T22 指纹带面板绝对路径（换库/补数后能核对到底是哪份面板）",
           Path(str(fp22.get("path") or "")).is_absolute()
           and Path(str(fp22.get("path"))).is_file(), str(fp22.get("path")))

        # ① sha 改一个字符 ⇒ 拒跑（load_state 抛 + CLI rc=3）
        bad = ("0" if str(fp22["sha256"])[:1] != "0" else "1") + str(fp22["sha256"])[1:]
        (out22 / "state.json").write_text(
            json.dumps(dict(st22, panel=dict(fp22, sha256=bad)), ensure_ascii=False),
            encoding="utf-8")
        l22b = RL.RdLoop(panel, out22, sel={}, llm=FakeLLM(), tasks_per_round=1,
                         panel_path=panel_file)
        raised22, msg22 = False, ""
        try:
            l22b.load_state(out22)
        except RL.PanelMismatch as e:
            raised22, msg22 = True, e.message()
        ok("T22b 面板 sha 改一个字符 ⇒ load_state 拒绝（PanelMismatch，不许静默续跑）",
           raised22 and "✗ --resume 的面板指纹不是同一个" in msg22, msg22)
        rc22 = RL.main(["--model", "test", "--dry-run", "--resume", str(out22),
                        "--out-dir", str(out22),
                        "--panel", str(Path(tempfile.mkdtemp()) / "nope.parquet")])
        ok("T22b --resume 面板不一致 ⇒ rc=3（不是 0、也不是 2）", rc22 == 3, f"rc={rc22}")

        # ② rows 不同、sha 相同，也算不一致
        (out22 / "state.json").write_text(
            json.dumps(dict(st22, panel=dict(fp22, rows=int(fp22.get("rows") or 0) + 1)),
                       ensure_ascii=False), encoding="utf-8")
        l22c = RL.RdLoop(panel, out22, sel={}, llm=FakeLLM(), tasks_per_round=1,
                         panel_path=panel_file)
        raised_rows = False
        try:
            l22c.load_state(out22)
        except RL.PanelMismatch:
            raised_rows = True
        ok("T22b rows 不同（sha 相同）也算不一致（行数变了就是另一份面板）",
           raised_rows, f"rows={int(fp22.get('rows') or 0) + 1}")

        # ③ 真换一份面板文件
        (out22 / "state.json").write_text(json.dumps(st22, ensure_ascii=False), encoding="utf-8")
        other_file = Path(tempfile.mkdtemp()) / "panel.parquet"
        other_panel = make_panel(n_names=18, seed=99)
        other_panel.to_parquet(other_file)
        l22d = RL.RdLoop(other_panel, out22, sel={}, llm=FakeLLM(), tasks_per_round=1,
                         panel_path=other_file)
        raised_other = False
        try:
            l22d.load_state(out22)
        except RL.PanelMismatch:
            raised_other = True
        ok("T22b 换一份面板续跑 ⇒ 也拒绝（指纹按字节，不按路径）", raised_other,
           f"{file_sha[:8]}… → {RL._sha256_file(other_file)[:8]}…")

        # ④ 升级前的老 state（没有 panel 块）：允许续跑（向后兼容），但必须显式警告
        legacy = {k: v for k, v in st22.items() if k != "panel"}
        legacy["lineage"] = ""
        for row in legacy.get("hist") or []:
            row.pop("parents", None)
        (out22 / "state.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        l22e = RL.RdLoop(panel, out22, sel={}, llm=FakeLLM(hyp_seq=["老状态"]),
                         tasks_per_round=1, panel_path=panel_file)
        ok("T22c 升级前的老 state（无 panel 块 / 无 parents）仍能续跑（向后兼容）",
           l22e.load_state(out22) is True and l22e.loop_no == 1
           and l22e.trace.hist[0][0].parents == [], f"loop_no={l22e.loop_no}")
    finally:
        NL.evaluate = orig_eval22

    # ---------------- T23 预算闸：超预算正常收尾（stopped_by=budget），不抛异常
    orig_now = RL._now
    ticks = {"n": 0}

    def _tick() -> float:
        ticks["n"] += 1
        return 0.0 if ticks["n"] == 1 else 1e4

    try:
        RL._now = _tick
        out23 = Path(tempfile.mkdtemp())
        loop23 = RL.RdLoop(None, out23, sel={}, dry_run=True, tasks_per_round=1,
                           llm=FakeLLM(hyp_seq=["预算甲", "预算乙", "预算丙"]))
        sum23 = loop23.run_loops(3, max_seconds=60)
    finally:
        RL._now = orig_now
    recs23 = _rounds(out23)
    ok("T23 --max-seconds 超预算 ⇒ 只跑 1 轮、stopped_by=budget（不是异常退出）",
       len(recs23) == 1 and sum23.get("stopped_by") == "budget"
       and sum23.get("loops_done") == 1,
       f"rounds={len(recs23)} stopped_by={sum23.get('stopped_by')!r} "
       f"loops_done={sum23.get('loops_done')}")
    sumj23 = json.loads((out23 / "summary.json").read_text(encoding="utf-8"))
    ok("T23 预算停手仍正常收尾（summary.json 带 stopped_by、state.json 在盘）",
       sumj23.get("stopped_by") == "budget" and (out23 / "state.json").is_file(), "")
    out23b = Path(tempfile.mkdtemp())
    loop23b = RL.RdLoop(None, out23b, sel={}, dry_run=True, tasks_per_round=1,
                        llm=FakeLLM(hyp_seq=["预算丁"]))
    sum23b = loop23b.run_loops(1, max_seconds=600)
    ok("T23b 预算充裕 ⇒ stopped_by 空、轮次跑满（不许误停）",
       (sum23b.get("stopped_by") or "") == "" and sum23b.get("loops_done") == 1,
       f"stopped_by={sum23b.get('stopped_by')!r} loops_done={sum23b.get('loops_done')}")

    # ---------------- T24 同面板：指纹确定性 + 续跑放行（护栏不是无差别拒绝）
    out24 = Path(tempfile.mkdtemp())
    orig_eval24 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({})
        loop24 = RL.RdLoop(panel, out24, sel={}, llm=FakeLLM(hyp_seq=["同面板甲"]),
                           tasks_per_round=1, panel_path=panel_file)
        loop24.run_loops(1)
        sha_a = RL.panel_fingerprint(panel, panel_file)["sha256"]
        sha_b = RL.panel_fingerprint(panel, panel_file)["sha256"]
        ok("T24 同一面板重算 sha 一致（指纹确定性；缓存不许给出陈旧值）",
           sha_a == sha_b == file_sha, f"{sha_a[:8]}… == {sha_b[:8]}…")
        loop24b = RL.RdLoop(panel, out24, sel={}, llm=FakeLLM(hyp_seq=["续跑乙"]),
                            tasks_per_round=1, panel_path=panel_file)
        ok("T24 同面板 --resume 放行（load_state True + SOTA 恢复）",
           loop24b.load_state(out24) is True and loop24b.loop_no == 1
           and loop24b.trace.sota is not None, f"loop_no={loop24b.loop_no}")
        rc24 = RL.main(["--model", "test", "--rounds", "0", "--resume", str(out24),
                        "--out-dir", str(out24), "--panel", str(panel_file)])
        ok("T24 同面板走 CLI --resume ⇒ rc=0", rc24 == 0, f"rc={rc24}")
    finally:
        NL.evaluate = orig_eval24

    # ==================== P2 ★谱系 DAG（缺 #1）====================
    orig_eval25 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({"分支-A": 0.30, "分支-B": 0.25, "分支-C": 0.35})
        out25 = Path(tempfile.mkdtemp())
        llm25 = FakeLLM(hyp_seq=["机制甲", "机制乙", "机制丙"],
                        plan_mechs=[["因子甲"], ["因子乙"], ["因子丙"]],
                        code_seq=[GOOD_CODE + "\n# 分支-A 标记\n",
                                  GOOD_CODE + "\n# 分支-B 标记\n",
                                  GOOD_CODE + "\n# 分支-C 标记\n"])
        loop25 = RL.RdLoop(panel, out25, sel={}, llm=llm25, tasks_per_round=1,
                           lineage="multi")
        loop25._dup_check = lambda s: ("", None)          # 换皮闸另有 T5/T16
        loop25._composite_scores = lambda s: None         # 组合口径另有 T4
        sum25 = loop25.run_loops(3)
    finally:
        NL.evaluate = orig_eval25
    recs25 = _rounds(out25)
    prop25 = [p for p in llm25.prompts if "相对父本改了" in p]     # propose 的 schema 独有串
    ok("T25 multi 谱系：第 3 轮 prompt 同时含 A、B 两条分支的代码",
       len(prop25) == 3 and "# 另一条成功分支（可与 SOTA 交叉）" in prop25[2]
       and "# 分支-A 标记" in prop25[2] and "# 分支-B 标记" in prop25[2],
       f"propose 次数={len(prop25)}")
    ok("T25 multi 谱系：第 3 轮 parents 同时指向第 1、2 轮（hist 下标）",
       sorted(recs25[2].get("parents") or []) == [0, 1], str(recs25[2].get("parents")))
    ok("T25 sota 模式（缺省）两轮 prompt 都不含「另一条成功分支」段",
       all("另一条成功分支" not in p for p in prop25[:2]), "")
    ok("T25 谱系口径进 summary/state（lineage=multi）",
       sum25.get("lineage") == "multi"
       and json.loads((out25 / "state.json").read_text(encoding="utf-8")).get("lineage")
       == "multi", str(sum25.get("lineage")))
    p25b, par25b = _propose_prompt(_lineage_trace())
    h25b = hashlib.sha256(p25b.encode("utf-8")).hexdigest()
    ok("T25b --lineage sota（缺省）的 propose prompt 与改前逐字一致（金标 sha256）",
       h25b == GOLD_PROMPT_SHA and "另一条成功分支" not in p25b,
       f"sha={h25b} len={len(p25b)}")
    ok("T25b sota 模式也把 SOTA 下标记进 parents（谱系不断链）", par25b == [0], str(par25b))
    p25c, par25c = _propose_prompt(_lineage_trace(1), lineage="multi")
    ok("T25c 只有一条成功分支 ⇒ multi 也不出现「另一条成功分支」段",
       "另一条成功分支" not in p25c and par25c == [0], str(par25c))

    # ==================== P3 ★软失败 ≠ 硬失败（缺 #2）====================
    orig_probe27 = NL.probe_exec
    orig_eval27 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({})
        calls27 = {"n": 0}

        def _probe27(path, pnl):
            calls27["n"] += 1
            if calls27["n"] == 1:            # 第一次：跑得起来、但覆盖率不够
                return None, SOFT_ERR
            return _good_series(pnl), ""

        NL.probe_exec = _probe27
        out27 = Path(tempfile.mkdtemp())
        llm27 = FakeLLM(hyp_seq=["软甲"], plan_mechs=[["因子软甲"]],
                        code_seq=[GOOD_CODE + "\n# 第一版\n", GOOD_CODE + "\n# 第二版\n"])
        loop27 = RL.RdLoop(panel, out27, sel={}, llm=llm27, tasks_per_round=1)
        loop27._dup_check = lambda s: ("", None)
        loop27.run_loops(1)
        f27 = _rounds(out27)[0]["factors"][0]
        exp27 = loop27.trace.hist[0][1]
        files27 = sorted(p.name for p in out27.glob("factor_*.py"))
        ok("T27 软失败 ⇒ 两份代码都留着（保留 + 再改一版）、最终用第 2 份评价",
           len(files27) == 2 and files27[0].endswith(".py") and files27[1].endswith("_v2.py")
           and str(f27.get("path") or "").endswith("_v2.py") and calls27["n"] == 3,
           f"{files27} probe 次数={calls27['n']}（code 里 2 次 + run 里 1 次）")
        ok("T27 exp.variants 两条（第 1 条带软失败短板、第 2 条干净）且照样 ok=True",
           len(exp27.variants) == 2 and exp27.variants[0].get("issues")
           and exp27.variants[1].get("issues") == [] and exp27.ok is True,
           f"variants={[len(v.get('issues') or []) for v in exp27.variants]} ok={exp27.ok}")
        ok("T27 最终那份没有 soft_issues（短板已在第 2 版修掉）⇒ 不进失败账本",
           exp27.soft_issues == [] and "因子软甲" not in loop27.trace.fail_counts, "")
    finally:
        NL.probe_exec = orig_probe27
        NL.evaluate = orig_eval27

    orig_probe28 = NL.probe_exec
    orig_eval28 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({})
        NL.probe_exec = lambda path, pnl: (None, SOFT_ERR)     # 每次都"能跑但差"
        out28 = Path(tempfile.mkdtemp())
        loop28 = RL.RdLoop(panel, out28, sel={}, llm=FakeLLM(hyp_seq=["软乙"],
                                                             plan_mechs=[["因子软乙"]]),
                           tasks_per_round=1)
        loop28._dup_check = lambda s: ("", None)
        sum28 = loop28.run_loops(1)
        f28 = _rounds(out28)[0]["factors"][0]
        exp28 = loop28.trace.hist[0][1]
        ok("T28 两次都软失败 ⇒ 仍评价（ok=True）、soft_issues 非空、留痕进 rounds.jsonl",
           f28.get("ok") is True and bool(exp28.soft_issues)
           and len(exp28.variants) == 2 and bool(f28.get("soft_issues")),
           str((exp28.soft_issues or [""])[0])[:60])
        ok("T28 软失败不进失败账本（fail_counts 空、n_failures=0）",
           sum28.get("n_failures") == 0 and not loop28.trace.fail_counts,
           f"n_failures={sum28.get('n_failures')}")
    finally:
        NL.probe_exec = orig_probe28
        NL.evaluate = orig_eval28

    orig_probe29 = NL.probe_exec
    try:
        NL.probe_exec = lambda path, pnl: (None, "KeyError: '$close'")   # 硬失败
        out29 = Path(tempfile.mkdtemp())
        loop29 = RL.RdLoop(panel, out29, sel={}, llm=FakeLLM(hyp_seq=["硬坏"],
                                                             plan_mechs=[["因子硬坏"]]),
                           tasks_per_round=1)
        loop29._dup_check = lambda s: ("", None)
        sum29 = loop29.run_loops(1)
        f29 = _rounds(out29)[0]["factors"][0]
        files29 = sorted(p.name for p in out29.glob("factor_*.py"))
        ok("T29 硬失败 3 次 ⇒ ok=False、只留 1 个文件（覆盖重试不产 variant）、失败账本记账",
           f29.get("ok") is False and len(files29) == 1
           and sum29.get("n_failures") == 1
           and loop29.trace.fail_counts.get("因子硬坏", 0) >= 1
           and "KeyError" in str(loop29.trace.failures[0].get("sig") or ""),
           f"files={files29} n_failures={sum29.get('n_failures')} "
           f"sig={loop29.trace.failures[0].get('sig')!r}")
        ok("T29 硬失败不进 variants、soft_issues 空（与软失败严格分开）",
           len(f29.get("variants") or []) == 0 and f29.get("soft_issues") == [],
           str(f29.get("variants")))
    finally:
        NL.probe_exec = orig_probe29

    # ==================== P4 ★token / 费用记账（缺 #6）====================
    llm30 = FakeLLM(usage={"prompt_tokens": 100, "completion_tokens": 50})
    loop30 = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel={}, llm=llm30, dry_run=True)
    t1, _d1 = loop30._ask("hi", max_tokens=8)
    ok("T30 第 1 次调用记 token（usage.prompt_tokens/completion_tokens ⇒ 100/50）",
       loop30.cost.get("tokens_in") == 100 and loop30.cost.get("tokens_out") == 50
       and isinstance(t1, str),
       f"in={loop30.cost.get('tokens_in')} out={loop30.cost.get('tokens_out')}")
    loop30._ask("hi", max_tokens=8)
    ok("T30 第 2 次调用累加（100→200 / 50→100）",
       loop30.cost["tokens_in"] == 200 and loop30.cost["tokens_out"] == 100,
       f"in={loop30.cost['tokens_in']} out={loop30.cost['tokens_out']}")
    ok("T30 cost 三键齐全、没单价就写 None（不编数：端点只给 credit 倍率）",
       {"tokens_in", "tokens_out", "usd"} <= set(loop30.cost) and loop30.cost["usd"] is None
       and not RL.PRICE_USD_PER_MTOK, str(loop30.cost.get("usd")))
    out30 = Path(tempfile.mkdtemp())
    loop30b = RL.RdLoop(None, out30, sel={}, dry_run=True, tasks_per_round=1,
                        llm=FakeLLM(usage={"input_tokens": 7, "output_tokens": 3}))
    loop30b.run_loops(1)
    c30 = (json.loads((out30 / "summary.json").read_text(encoding="utf-8")) or {}).get("cost") or {}
    ok("T30 summary.json 的 cost 带三个键，且认 input_tokens/output_tokens 命名",
       {"tokens_in", "tokens_out", "usd"} <= set(c30)
       and c30["tokens_in"] == 7 * loop30b.cost["calls"]
       and c30["tokens_out"] == 3 * loop30b.cost["calls"], str(c30))
    saved_price = dict(RL.PRICE_USD_PER_MTOK)
    try:
        RL.PRICE_USD_PER_MTOK["fake"] = (1.0, 2.0)     # 假单价只为验算式，不代表任何真实价格
        loop30c = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel={"model": "fake"},
                            llm=FakeLLM(usage={"prompt_tokens": 1_000_000,
                                               "completion_tokens": 500_000}), dry_run=True)
        loop30c._ask("hi", max_tokens=8)
        ok("T30b 表里真有单价时才换算 usd（1M 入 + 0.5M 出 @1/2 USD ⇒ 2.0 美元）",
           abs(float(loop30c.cost.get("usd") or 0.0) - 2.0) < 1e-9,
           str(loop30c.cost.get("usd")))
    finally:
        RL.PRICE_USD_PER_MTOK.clear()
        RL.PRICE_USD_PER_MTOK.update(saved_price)

    # ---------------- T31 ★rank_score 真的用「探索分」排序（2026-11-27 修 bug 的判据）
    # 背景：`--rank-score` 原来把 metrics（中文键）喂给 `score_of`，它要英文键 ⇒ 分数恒 None，
    # 一开就等于"所有因子同分"，而当时没有任何用例覆盖这个开关。本用例钉两件事：
    #   ① 排序读的是 `NL.evaluate()` 预算好的「探索分(score,不看闸)」
    #   ② 被硬闸清零的「评分(score)=0.0」不会把整轮打成 0 分（那样 SOTA 就没梯度了）
    orig_eval31 = NL.evaluate
    try:
        def _eval31(path, pnl=None, **kw):
            return {"ok": True,
                    "metrics": {"超额(同池,dev)": 0.10,
                                "评分(score)": 0.0,            # 被闸清零的合格分
                                "探索分(score,不看闸)": 0.42,   # 排序该用它
                                "换手/天": 0.05},
                    "legs": {}, "gates": {"净年化>0": False}}

        NL.evaluate = _eval31
        out31 = Path(tempfile.mkdtemp())
        loop31 = RL.RdLoop(panel, out31, sel={}, llm=FakeLLM(hyp_seq=["评分排序机制"], plan_count=1),
                           tasks_per_round=1, rank_score=True)
        loop31.run_loops(1)
        rec31 = [json.loads(x) for x in (out31 / "rounds.jsonl").read_text(encoding="utf-8").splitlines()][0]
        ok("T31 rank_score 用「探索分(不看闸)」排序（不是被闸清零的 评分）",
           abs(float(rec31["metric"]) - 0.42) < 1e-12
           and abs(float(rec31["factors"][0]["metric"]) - 0.42) < 1e-12,
           f"metric={rec31['metric']} factors={[f['metric'] for f in rec31['factors']]}")
        ok("T31 rank_score 把两个分都记下来（合格分 0.0 / 探索分 0.42，可追溯）",
           rec31["factors"][0].get("score_parts", {}).get("评分(score)") == 0.0
           and abs(float(rec31["factors"][0]["score_parts"]["探索分(score,不看闸)"]) - 0.42) < 1e-12,
           str(rec31["factors"][0].get("score_parts")))
    finally:
        NL.evaluate = orig_eval31

    # ---------------- T32 ★--rank-l1：排序口径换成 L1（因子层），不再被策略层数字带走
    # 背景（老板 2026-11-27 令：因子筛选与策略回测必须分开）：老口径拿 `price_net_ann` 这类
    # **策略层**读数当排序依据 ⇒ 测的是「模板×因子」。本用例钉三件事：
    #   ① `metric` 只来自 `factor_metrics.l1_score`，与 `NL.evaluate()` 的读数无关
    #   ② L1 明细原样进账（`metrics['L1明细']` 与 `factors[].l1` 同源）
    #   ③ 策略层的合成读数（`exp.composite`）不再用 max() 顶掉排序指标
    orig_l1m, orig_l1s, orig_l2 = RL.FM.l1_metrics, RL.FM.l1_score, RL.l2_report
    orig_eval32 = NL.evaluate
    SENTINEL = {"rank_ic_mean": 0.05, "n_bars": 400, "degenerate": False}

    def _eval32(path, pnl=None, **kw):
        """策略层给一个很"漂亮"的诱饵：谁若还按策略层排序，metric 就会是 0.99 / 0.88。"""
        return {"ok": True,
                "metrics": {"超额(同池,dev)": 0.99, "探索分(score,不看闸)": 0.88,
                            "换手/天": 0.05},
                "legs": {}, "gates": {"净年化>0": True}}

    def _run32(out_root: Path) -> dict:
        loop = RL.RdLoop(panel, out_root, sel={}, llm=FakeLLM(hyp_seq=["L1排序机制"], plan_count=1),
                         tasks_per_round=1, rank_l1=True)
        # 因子库预置一条 ⇒ `_composite_scores` 真能算出合成读数（老口径会拿它 max() 顶掉排序指标）。
        # ⚠️ 它的 scores 必须与新因子**不相关**（这里用固定种子随机数）：若拿 `_good_series`，
        # 新因子会被判定换皮（ρ=1 ≥ 0.90）而踢出 cands，metric 覆盖那条路就走不到 ⇒ 用例假绿。
        seed = fake_exp("老因子", 0.50)
        seed.scores = pd.Series(np.random.default_rng(0).random(len(panel)), index=panel.index)
        loop.trace.library.append(seed)
        loop.run_loops(1)
        return _rounds(out_root)[0]

    orig_sim32 = EC.simulate_strategy
    try:
        RL.FM.l1_metrics = lambda *a, **k: SENTINEL   # 已知明细
        RL.FM.l1_score = lambda m: 0.37               # 已知分（既不同于 0.99 也不同于 0.88）
        RL.l2_report = lambda *a, **k: {}             # L2 给垃圾（这轮先不验它）
        NL.evaluate = _eval32
        # 合成读数（策略层，走 eval_core.simulate_strategy）故意给 0.95：它比 L1分 0.37 大得多，
        # 谁若还让"合成读数"参与排序，metric 立刻变 0.95 ⇒ 下面两条断言同时红。
        EC.simulate_strategy = lambda *a, **k: {
            "excess_ann": 0.95, "net_ann": 0.95, "price_net_ann": 0.95,
            "mdd": -0.10, "sharpe": 3.0, "turnover_per_day": 0.5}
        out32 = Path(tempfile.mkdtemp())
        rec32 = _run32(out32)
        f32 = rec32["factors"][0]
        ok("T32 --rank-l1 的排序指标 == L1分(0.37)，不是策略层的 0.99 / 探索分 0.88",
           f32["metric"] is not None and abs(float(f32["metric"]) - 0.37) < 1e-12
           and abs(float(rec32["metric"]) - 0.37) < 1e-12,
           f"factor.metric={f32['metric']} rec.metric={rec32['metric']}")
        ok("T32 L1 明细原样入账（metrics['L1明细'] 与 factors[].l1 同源同值）",
           rec32["metrics"].get("L1明细") == SENTINEL and f32.get("l1") == SENTINEL,
           str(f32.get("l1"))[:80])
        ok("T32 --rank-l1 下 composite（策略层合成读数 0.95）不再顶掉排序指标",
           (rec32.get("composite") or {}).get("excess_ann") == 0.95
           and abs(float(f32["metric"]) - 0.37) < 1e-12,
           f"composite={rec32.get('composite')} metric={f32['metric']}")

        # ---------------- T33 ★L2 只报告不排序：把它打成"抛异常"或"垃圾"，metric/decision 逐位不变
        RL.l2_report = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("L2 故意炸"))
        out33a = Path(tempfile.mkdtemp())
        rec33a = _run32(out33a)
        RL.l2_report = lambda *a, **k: {"fast": {"garbage": 1}, "mid": None, "slow": "x"}
        out33b = Path(tempfile.mkdtemp())
        rec33b = _run32(out33b)
        key33 = ("metric", "decision", "status")
        ok("T33 L2 抛异常 vs L2 返回垃圾 ⇒ metric/decision/status 逐位相同（L2 不参与排序）",
           all(rec33a.get(k) == rec33b.get(k) for k in key33)
           and abs(float(rec33a["metric"]) - 0.37) < 1e-12,
           f"{[rec33a.get(k) for k in key33]} vs {[rec33b.get(k) for k in key33]}")
        ok("T33 L2 抛异常只留痕（factors[].l2 记 err，整轮仍 status=ok）",
           isinstance(rec33a["factors"][0].get("l2"), dict)
           and "err" in rec33a["factors"][0]["l2"]
           and rec33a["status"] == "ok",
           f"l2={str(rec33a['factors'][0].get('l2'))[:70]} status={rec33a['status']}")
    finally:
        RL.FM.l1_metrics, RL.FM.l1_score, RL.l2_report = orig_l1m, orig_l1s, orig_l2
        EC.simulate_strategy = orig_sim32
        NL.evaluate = orig_eval32

    # ---------------- T34 ★--rank-l1 缺省关 ⇒ 与老行为逐位相同（L1/L2 一个都不算）
    hits34: list[str] = []

    def _spy34(tag):
        def _f(*a, **k):
            hits34.append(tag)
            return dict(SENTINEL)
        return _f

    orig_eval34 = NL.evaluate
    try:
        RL.FM.l1_metrics, RL.FM.l1_score = _spy34("l1_metrics"), _spy34("l1_score")
        RL.l2_report = _spy34("l2_report")
        NL.evaluate = _stub_evaluate({"calculate_factor": 0.10})
        out34 = Path(tempfile.mkdtemp())
        loop34 = RL.RdLoop(panel, out34, sel={}, llm=FakeLLM(hyp_seq=["老口径机制"], plan_count=1),
                           tasks_per_round=1)          # ← 不传 rank_l1（缺省 False）
        loop34.run_loops(1)
        rec34 = _rounds(out34)[0]
        f34 = rec34["factors"][0]
        ok("T34 缺省（不开 --rank-l1）完全不碰 L1/L2（三个函数一个都没被调）",
           hits34 == [], f"hits={hits34}")
        old_keys = ["factor", "mechanism", "ok", "err", "metric", "metrics", "gates",
                    "dup_of", "dup_corr", "soft_issues", "variants", "score_parts", "path"]
        ok("T34 缺省口径的 factors[] 仍是 13 键老结构（没有 l1/l2 块）",
           list(f34.keys()) == old_keys, f"keys={list(f34.keys())}")
        comp34 = (rec34.get("composite") or {}).get("excess_ann")
        want34 = max([0.10] + ([comp34] if comp34 is not None else []))
        ok("T34 缺省口径仍旧按 max(单因子, 合成读数) 取指标（老行为一字不改）",
           abs(float(rec34["metric"]) - float(want34)) < 1e-12,
           f"metric={rec34['metric']} want={want34} composite={comp34}")
        ok("T34 缺省口径的 summary.json 不写 rank_l1 段",
           "rank_l1" not in json.loads((out34 / "summary.json").read_text(encoding="utf-8")),
           "")
    finally:
        RL.FM.l1_metrics, RL.FM.l1_score, RL.l2_report = orig_l1m, orig_l1s, orig_l2
        NL.evaluate = orig_eval34

    # ---------------- T35 ★rounds.jsonl 里 l1/l2 块键齐（真算 L1 与 L2，不打桩）
    orig_eval35 = NL.evaluate
    try:
        NL.evaluate = _stub_evaluate({"calculate_factor": 0.10})
        out35 = Path(tempfile.mkdtemp())
        loop35 = RL.RdLoop(panel, out35, sel={}, llm=FakeLLM(hyp_seq=["真算L1L2机制"], plan_count=1),
                           tasks_per_round=1, rank_l1=True,
                           # 2026-11-28：缺省 L1 窗口已改到训练段 T（2023-01-01~2026-10-31），
                           # 而 fixture 面板只有 2022-01-01 起 60 根 4h（10 天）⇒ 这里显式给窗口，
                           # 本用例只钉「l1/l2 块结构」，不钉缺省窗口（缺省窗口由 F22/评分卡接线用例钉）。
                           l1_start="2022-01-01", l1_end="2022-01-10")
        loop35.run_loops(1)
        rec35 = _rounds(out35)[0]
        f35 = rec35["factors"][0]
        l1 = f35.get("l1") or {}
        need_l1 = ["n_bars", "coverage", "ic_mean", "ic_std", "icir", "ic_t", "rank_ic_mean",
                   "rank_ic_std", "rank_icir", "rank_ic_t", "ic_pos_share", "buckets",
                   "top_minus_next_bp", "top_minus_next_t", "top_minus_bottom_bp",
                   "top_minus_bottom_t", "ic_by_lag", "half_life_bars", "distinct_med",
                   "degenerate"]
        ok("T35 l1 块键齐（L1 明细 20 键，含 buckets/ic_by_lag/half_life_bars）",
           all(k in l1 for k in need_l1), f"缺={[k for k in need_l1 if k not in l1]}")
        ok("T35 l1 的 7 个桶键齐（b1_1/b1_3/b1_5/b6_10/b11_20/b21_40/bottom）",
           sorted((l1.get("buckets") or {}).keys())
           == ["b11_20", "b1_1", "b1_3", "b1_5", "b21_40", "b6_10", "bottom"],
           str(sorted((l1.get("buckets") or {}).keys())))
        l2 = f35.get("l2") or {}
        ok("T35 l2 块三档齐（hl/fast/slow）且每档 7 个读数键齐",
           sorted(l2.keys()) == ["fast", "hl", "slow"]
           and all(isinstance(v, dict) and all(k in v for k in RL.L2_KEYS)
                   for v in l2.values()),
           f"tpl={sorted(l2.keys())} keys={[sorted(v.keys()) for v in l2.values()][:1]}")
        ok("T35 三档各自记下自己的换仓间隔（hl=该因子半衰期、fast=6、slow=24）"
           "且一律 hold_band=False（老板 m05029 取消滞回带）",
           [v.get("rebalance_bars") for v in l2.values() if isinstance(v, dict)][1:] == [6, 24]
           and isinstance(l2.get("hl", {}).get("rebalance_bars"), int)
           and all(v.get("hold_band") is False for v in l2.values() if isinstance(v, dict)),
           str([(k, v.get("rebalance_bars"), v.get("hold_band")) for k, v in l2.items()]))
        ok("T35 metric 就是 metrics['L1分']（真算：连续因子应能给出一个可排序的数）",
           f35["metric"] is not None and f35["metric"] == rec35["metrics"].get("L1分"),
           f"metric={f35['metric']} L1分={rec35['metrics'].get('L1分')}")
        ok("T35 summary.json 写明 L1 窗口与 L2 模板清单（回看时不至于把新口径当老口径）",
           (json.loads((out35 / "summary.json").read_text(encoding="utf-8"))
            .get("rank_l1") or {}).get("window") == "2022-01-01~2022-01-10",
           str(json.loads((out35 / "summary.json").read_text(encoding="utf-8")).get("rank_l1")))
    finally:
        NL.evaluate = orig_eval35

    # ---------------- T35b ★L2 三档真的把换仓间隔传进引擎（打桩记录实参，防"只改标签不改参数"）
    # 由来：T35 只验了 `l2` 里记下的标签，把 `l2_report` 改成"三档都传同一个数"它照样绿
    # （M5 变异实测）—— 那就是假绿。这里让引擎回显实参，标签与读数必须逐档对上。
    calls35: list[dict] = []
    orig_sim35 = EC.simulate_strategy
    try:
        def _rec35(s, pnl, **kw):
            calls35.append({k: kw.get(k) for k in
                            ("rebalance_bars", "hold_band", "auto_flip", "top_n", "bottom_n",
                             "exit_rank_short", "weight_mode", "start", "end")})
            r = {"net_ann": kw["rebalance_bars"], "price_net_ann": kw["rebalance_bars"],
                 "cost_leg_ann": 0.0, "turnover_per_day": 0.0, "win_rate_price": None,
                 "payoff_price": None, "rt_n": 0, "flip_applied": kw.get("auto_flip")}
            return r

        EC.simulate_strategy = _rec35
        rep35 = RL.l2_report(_good_series(panel), panel, half_life=17)
        ok("T35b l2_report 三档真传换仓间隔（hl=半衰期 17 / fast=6 / slow=24；读数是参数回声）",
           [c["rebalance_bars"] for c in calls35] == [17, 6, 24]
           and [rep35[k]["net_ann"] for k in ("hl", "fast", "slow")] == [17, 6, 24],
           f"calls={[c['rebalance_bars'] for c in calls35]} rep={[rep35[k]['net_ann'] for k in rep35]}")
        ok("T35b 三档一律 hold_band=False + auto_flip=True（老板 m05029 取消滞回带 / 按 IC 定向）",
           len(calls35) == 3 and all(c["hold_band"] is False and c["auto_flip"] is True
                                     for c in calls35),
           str([(c["hold_band"], c["auto_flip"]) for c in calls35]))
        ok("T35b 其余模板参数一律只读 narrow_loop 常量（TOP_N/BOTTOM_N/EXIT_RANK_SHORT/WEIGHT_MODE）",
           len(calls35) == 3 and all(
               c["top_n"] == NL.TOP_N and c["bottom_n"] == NL.BOTTOM_N
               and c["exit_rank_short"] == NL.EXIT_RANK_SHORT
               and c["weight_mode"] == NL.WEIGHT_MODE for c in calls35),
           str(calls35[:1]))
        # 半衰期算不出（None）⇒ hl 档必须退回 L2_HL_FALLBACK，不许把 None 传下去（会 ValueError）
        calls35.clear()
        RL.l2_report(_good_series(panel), panel, half_life=None)
        ok("T35b 半衰期缺失 ⇒ hl 档退回 L2_HL_FALLBACK（fail-closed 边界）",
           calls35 and calls35[0]["rebalance_bars"] == RL.L2_HL_FALLBACK,
           str([c["rebalance_bars"] for c in calls35]))
        # 2026-11-27：`eval_core.DEV_START` 已被老板令改到 2022-01-01（原 2021-01-01），
        # 所以"L1_START != DEV_START"这条旧断言不再能证明"不跟随"。改成**把 DEV_START 改掉**
        # 再看 L1 窗口是否纹丝不动 —— 这才是能变红的判据（L1 是独立常量，若读 DEV_START 必红）。
        _old_dev35 = EC.DEV_START
        calls35b: list[dict] = []
        try:
            def _rec35b(_s, _pnl, **kw):
                calls35b.append({k: kw.get(k) for k in ("start", "end", "exit_rank")})
                return {"net_ann": 0.1, "price_net_ann": 0.1, "cost_leg_ann": 0.0,
                        "turnover_per_day": 0.0, "win_rate_price": None,
                        "payoff_price": None, "rt_n": 0}

            EC.DEV_START = "2019-01-01"
            EC.simulate_strategy = _rec35b
            RL.l2_report(_good_series(panel), panel)
            ok("T35b L1/L2 窗口取 rd_loop.L1_START/L1_END（只看独立常量，不跟随 eval_core.DEV_START）",
               len(calls35b) == 3 and all(
                   c["start"] == RL.L1_START == "2023-01-01"
                   and c["end"] == RL.L1_END == "2026-10-31" for c in calls35b),
               f"{[(c['start'], c['end']) for c in calls35b][:1]} vs 被改成 {EC.DEV_START}")
        finally:
            EC.DEV_START = _old_dev35
            EC.simulate_strategy = orig_sim35
    finally:
        EC.simulate_strategy = orig_sim35

    # ---------------- T36 场景文案必须跟着闸开关走（2026-11-27 m05328「赔率优先」）
    _old_pay36, _old_win36 = NL.PAYOFF_MIN, NL.WIN_RATE_MIN
    try:
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = 1.5, 0.0
        t_off = RL.scenario("long", "price")
        ok("T36 胜率闸关掉 ⇒ 场景写明「只报告、不判闸」且不出现「胜率 ≥」",
           "只报告、不判闸" in t_off and "胜率 ≥" not in t_off and "胜率≥" not in t_off,
           [ln for ln in t_off.splitlines() if "胜率" in ln][:1])
        NL.WIN_RATE_MIN = 0.6
        t_on = RL.scenario("long", "price")
        ok("T36b 胜率闸开着 ⇒ 场景出现「基础胜率 ≥60%」（防把开关写死）",
           "基础胜率 ≥60%" in t_on, "WIN_RATE_MIN=0.6")
        ok("T36c 盈亏比闸开着 ⇒ 场景出现「盈亏比 >1.5」",
           "盈亏比 >1.5" in t_on, "PAYOFF_MIN=1.5")
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = 0.0, 0.0
        t_none = RL.scenario("long", "price")
        ok("T36d 闸全关 ⇒ 场景不出现盈亏比/胜率判闸行（只剩口径说明）",
           "盈亏比 >" not in t_none and "胜率 ≥" not in t_none, "PAYOFF_MIN=0/WIN_RATE_MIN=0")
    finally:
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = _old_pay36, _old_win36
    # ---------------- T37 场景里的 dev 窗口必须跟着 eval_core.DEV_START（2026-11-27 统一 2022）
    ok("T37 场景 dev 段 = eval_core.DEV_START~DEV_END（不许写死 2021）",
       f"dev = {EC.DEV_START}~{EC.DEV_END}" in RL.scenario("long", "price")
       and "2021-01-01" not in RL.scenario("long", "price"),
       f"{EC.DEV_START}~{EC.DEV_END}")

    # ---------------- T38 `--rank-l1` 下 SOTA 只从**过闸池**里选（2026-11-27 赔率优先）
    def _mk(mech, metric, gate_ok, task_idx=1):
        e = fake_exp(mech, metric, code="x")
        e.task_idx = task_idx
        e.gates = {"净年化>0": gate_ok, "换手≤0.35/天": gate_ok, "盈亏比≥1.5": gate_ok}
        return e

    out38 = Path(tempfile.mkdtemp())
    llm38 = FakeLLM()
    loop38 = RL.RdLoop(None, out38, sel=[], llm=llm38, dry_run=True, rank_l1=True)
    hyp38 = RL.Hypothesis(hypothesis="赔率优先", mechanism="赔率优先")
    bad = [_mk("全不过闸", 0.90, False, 1), _mk("也不过闸", 0.80, False, 2)]
    fb38 = loop38.feedback(hyp38, bad)
    ok("T38 rank_l1：都不过闸 ⇒ decision=False 且打上 blocked（不许把不可交易的因子当 SOTA）",
       fb38.decision is False and loop38.feedback_blocked is True,
       f"decision={fb38.decision} blocked={loop38.feedback_blocked}")
    ok("T38b 卡闸提示进了判词 prompt（模型才知道先压换手/做赔率）",
       bool(llm38.prompts) and "本轮没有任何一条过闸" in llm38.prompts[-1],
       f"prompt 末段={llm38.prompts[-1][-160:] if llm38.prompts else '—'}")
    good = [_mk("过闸低分", 0.50, True, 1), _mk("过闸高分", 0.70, True, 2)]
    fb38c = loop38.feedback(hyp38, good)
    ok("T38c rank_l1：有过闸候选 ⇒ decision=True，赢家取**过闸池**里分数最高那条（不是全场最高）",
       fb38c.decision is True and getattr(loop38, "_last_winner", None) is good[1],
       f"decision={fb38c.decision} winner_metric={getattr(getattr(loop38, '_last_winner', None), 'metric', None)}")
    mix = [_mk("全场最高但不过闸", 0.99, False, 1), _mk("过闸低分", 0.40, True, 2)]
    fb38e = loop38.feedback(hyp38, mix)
    ok("T38e 全场最高那条不过闸 ⇒ 赢家必须让位给过闸那条（0.99 让位给 0.40）",
       getattr(loop38, "_last_winner", None) is mix[1],
       f"winner_metric={getattr(getattr(loop38, '_last_winner', None), 'metric', None)}")
    loop38b = RL.RdLoop(None, Path(tempfile.mkdtemp()), sel=[], llm=FakeLLM(), dry_run=True, rank_l1=False)
    fb38d = loop38b.feedback(hyp38, bad)
    ok("T38d 非 rank_l1（老口径）⇒ 不过闸也能刷 SOTA（历史 run 逐位可比，不许顺手改）",
       fb38d.decision is True and loop38b.feedback_blocked is False,
       f"decision={fb38d.decision} blocked={loop38b.feedback_blocked}")

    # ---------------- T39 换仓口径真的接到挖掘主链（2026-11-27 老板 m05694
    # 「为什么现在是每根都换？它半衰期 12 根…不是说按照半衰期来的吗？」）
    # 背景：`--rank-l1` 上线时只把 hl 接到 `l2_report()`（report-only），主链 `NL.evaluate()`
    # 仍走 eval_core 缺省（滞回带 + 逐 bar 重排）⇒ 换手 1.38/天、九条闸全在"没人打算用的模板"下判。
    # 本用例让 NL.evaluate 回显实参：rank_l1 开 ⇒ 必须 hl_rebalance=True + hold_band=False；
    # rank_l1 关 ⇒ 三个新参一个都不许出现（老 run 逐位可比）。
    _saw39: list[dict] = []
    _orig_eval39 = NL.evaluate
    try:
        def _ev39(path, pnl=None, **kw):
            _saw39.append(dict(kw))
            return {"ok": True, "metrics": {"L1分": 0.3, "纯价格腿年化(dev)": 0.1},
                    "legs": {}, "gates": {"净年化>0": True}}

        NL.probe_exec = lambda path, pnl: (_good_series(pnl), "")
        NL.evaluate = _ev39
        out39 = Path(tempfile.mkdtemp())
        l39 = RL.RdLoop(panel, out39, sel={}, llm=FakeLLM(hyp_seq=["换仓口径机制"], plan_count=1),
                        tasks_per_round=1, rank_l1=True)
        l39.run_loops(1)
        ok("T39 rank_l1 主链必须按半衰期换仓（hl_rebalance=True + hold_band=False）",
           bool(_saw39) and _saw39[0].get("hl_rebalance") is True
           and _saw39[0].get("hold_band") is False,
           f"实参={sorted(_saw39[0]) if _saw39 else '—'} hl={_saw39[0].get('hl_rebalance') if _saw39 else '—'}")
        _saw39.clear()
        out39b = Path(tempfile.mkdtemp())
        l39b = RL.RdLoop(panel, out39b, sel={}, llm=FakeLLM(hyp_seq=["老口径机制"], plan_count=1),
                         tasks_per_round=1)          # ← 不传 rank_l1
        l39b.run_loops(1)
        ok("T39b 非 rank_l1（老口径）⇒ 三个换仓新参一个都不传（历史 run 逐位可比）",
           bool(_saw39) and "hl_rebalance" not in _saw39[0] and "hold_band" not in _saw39[0],
           f"实参={sorted(_saw39[0]) if _saw39 else '—'}")
    finally:
        NL.evaluate = _orig_eval39

    print(f"\n=== PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1

if __name__ == "__main__":
    raise SystemExit(main())
