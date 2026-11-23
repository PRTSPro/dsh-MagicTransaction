"""研究工场 · 自建 feedback：读数表自绘 + 加密判据写进 system prompt。

为什么不用官方 `QlibFactorExperiment2Feedback`：它用 `pd.concat(keys=...)` 拼读数表，
对 Series 列名有隐含假设（必须是 `"0"`），在自建 Runner 的 Series 上报
`KeyError: 'Current Result'` / `'SOTA Result'`。这里改成纯 Python 拼表，读数与提示词都在我们手里。

注册：`QLIB_FACTOR_SUMMARIZER=crypto_feedback.CryptoFactorFeedback`
"""

from __future__ import annotations

import json
from typing import Dict

import pandas as pd

from rdagent.core.proposal import HypothesisFeedback
from rdagent.log import rdagent_logger as logger
from rdagent.oai.llm_utils import APIBackend
from rdagent.scenarios.qlib.developer.feedback import IMPORTANT_METRICS, QlibFactorExperiment2Feedback
from rdagent.utils import convert2bool

SYSTEM_TMPL = """You are a senior quantitative researcher on Binance USDT perpetual futures.
The research substrate is a DAILY panel (one row per symbol per day, 2020-01-01..2026-10-31) whose universe
is the top-60 symbols by 20-day quote volume on each day (point-in-time, survivorship-safe).
Columns: $open/$high/$low/$close/$volume/$amount/$factor/$trades/$taker_buy_ratio/$funding_sum/$funding_n.
Trading is cross-sectional: each day rank all symbols by the factor, long the top quintile and short the
bottom quintile with total gross exposure 1.0. Costs are taker 5bp per side, i.e. 5bp/day when the whole
book is turned over daily (about 18%/year) — turnover is the main killer of otherwise real signals.
Funding is settled from the funding column (long pays positive funding).

Evaluation readout you get for each factor (all out-of-sample numbers are labeled):
  dev  = 2021-01-01..2024-12-31 (in-sample for hypothesis generation)
  oos  = 2025-01-01..2026-10-31 (never used to fit anything)
  IC            : daily cross-sectional rank IC on 1-day forward returns (dev)
  IC(oos)       : same on the out-of-sample window
  gross/净 (h1) : long-short annualized return before/after the 5bp/day cost, daily rebalance
  net (h5)      : net annualized with 5-day holding (cost ~3.6%/year) — overlapping, noisy, use as sanity only
  IC_t / ICIR / IC_pos / quantile_mono : statistical strength, stability and monotonicity across quintiles

Judgement rules (hard, from the owner of this system):
  - A factor is worth keeping only if |IC| >= 0.02 with IC_t >= 3 and the OOS IC has the same sign.
  - If the gross return is positive but the net (h1) is negative, the idea may still be real but the turnover
    is too high: say so explicitly and propose a lower-turnover variant (smoothing / longer horizon / hold 5 days).
  - A factor whose gross and net are both ~0, or whose sign flips between dev and oos, is noise — reject it.
  - Never propose a regression on future data, never use symbols that were not tradable on that day, and never
    propose anything that needs intraday data (the panel is daily).
An "excellent" hypothesis in this system is one whose factor survives cost and OOS, not one with a big
in-sample IC.

Scenario description:
{scenario}
"""

USER_TMPL = """Hypothesis under test:
{hypothesis}

Factor implementations produced by the coder (name → code summary):
{task_details}

Readout (current experiment vs the SOTA/baseline it must beat):
{table}

Answer with STRICT JSON only:
{{
  "Observations": "what the numbers say, in 2-3 sentences, quoting the numbers",
  "Feedback for Hypothesis": "is the hypothesis supported or refuted, and why (cost, OOS, stability)",
  "New Hypothesis": "the next hypothesis to try; concrete and implementable on this daily panel",
  "Reasoning": "why the next hypothesis follows from the observations",
  "Replace Best Result": "yes" or "no"
}}
"""


def _fmt(v) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "n/a"
    if x != x:  # NaN
        return "n/a"
    return f"{x:.6f}"


def build_table(current, sota) -> str:
    """纯 Python 拼读数表，避开官方 pd.concat(keys=...) 的列名假设。"""
    keys = list(IMPORTANT_METRICS)
    for src in (current, sota):
        if isinstance(src, (pd.Series, dict)):
            for k in src.keys():
                if k not in keys:
                    keys.append(k)
    rows = ["| metric | current | sota |", "|:--|--:|--:|"]
    for k in keys:
        cur = current.get(k) if hasattr(current, "get") else None
        std = sota.get(k) if hasattr(sota, "get") else None
        if k in IMPORTANT_METRICS or (isinstance(cur, (int, float)) and isinstance(std, (int, float))):
            rows.append(f"| {k} | {_fmt(cur)} | {_fmt(std)} |")
    return "\n".join(rows)


class CryptoFactorFeedback(QlibFactorExperiment2Feedback):
    """crypto 口径的 feedback：读数表自绘 + 成本/换手判据写进 system prompt。"""

    def generate_feedback(self, exp, trace) -> HypothesisFeedback:
        hypothesis = getattr(exp, "hypothesis", None)
        hypothesis_text = getattr(hypothesis, "hypothesis", "（无假说）")
        current = exp.result if exp.result is not None else {}
        sota = {}
        try:
            sota = exp.based_experiments[-1].result if exp.based_experiments else {}
        except Exception:  # 基线缺失不该炸整轮
            sota = {}
        tasks = []
        for task in getattr(exp, "sub_tasks", []):
            try:
                tasks.append(task.get_task_information_and_implementation_result())
            except Exception:
                tasks.append(getattr(task, "factor_name", "?"))
        logger.info("Generating crypto feedback...")

        scen_desc = ""
        try:
            scen_desc = self.scen.get_scenario_all_desc()
        except Exception:
            scen_desc = ""

        sys_prompt = SYSTEM_TMPL.format(scenario=scen_desc)
        usr_prompt = USER_TMPL.format(
            hypothesis=hypothesis_text,
            task_details="\n".join(str(t)[:1500] for t in tasks) or "（无实现）",
            table=build_table(current, sota),
        )
        resp = APIBackend().build_messages_and_create_chat_completion(
            user_prompt=usr_prompt,
            system_prompt=sys_prompt,
            json_mode=True,
            json_target_type=Dict[str, str | bool | int],
        )
        rj = json.loads(resp)
        decision_raw = rj.get("Replace Best Result", rj.get("Decision", "no"))
        return HypothesisFeedback(
            observations=rj.get("Observations", "No observations provided"),
            hypothesis_evaluation=rj.get("Feedback for Hypothesis", "No feedback provided"),
            new_hypothesis=rj.get("New Hypothesis", "No new hypothesis provided"),
            reason=rj.get("Reasoning", "No reasoning provided"),
            decision=convert2bool(decision_raw),
        )
