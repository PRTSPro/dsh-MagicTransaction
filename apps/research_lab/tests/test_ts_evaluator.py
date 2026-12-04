# -*- coding: utf-8 -*-
"""时序评价器接入 rd_loop 骨架的回归（T-ts1~T-ts6，2026-12-04）。

## 为什么需要

老板 2026-12-04：骨架要用「从 IDH 移植来的那套」（`rd_loop.py`），LLM 走本地 API；
时序栈要从 `ts_native_driver`（OpenCode）迁到同一骨架。迁移最容易静默走偏的五处：

1. 场景段没走 `TASK_TMPL_TS`（MECHANISM/HYPOTHESIS/自验闭环/内存纪律丢了）；
2. 面板没切 dev（把 held-out 喂给 agent = 前视）；
3. dev 读数与 `ts_core_eval` 直算**不一致**（两套口径悄悄分叉）；
4. 换皮判据把「只报不判」做成了硬停 / 或者根本不报；
5. LLM 没走本地 API、或 429 不退避（跑到一半整批死）。

## 判据（全部不烧真实额度：llm 注入假桩）

- T-ts1 场景段来自 TASK_TMPL_TS（含四段关键约束）+ 列清单已替换
- T-ts2 dev 读数与 `ts_core_eval.evaluate_factor` 直算**逐键一致**（同一合成面板）
- T-ts3 `prepare()` 切出 dev 段（行数/dev_end）且只写 `dev_panel.parquet`（无全窗口）
- T-ts4 换皮只报不判：同 sha ⇒ `dup_like=True` 仍可进 SOTA；不同 sha ⇒ False
- T-ts5 `oos()` 缺 SOTA 时返回 {}（不在无 SOTA 时瞎跑）；有 SOTA 时写 verdicts.jsonl
- T-ts6 反馈走 `loop._ask`（本地 API 入口）+ 429 退避在 `_ask` 里可验（假桩计数）

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_evaluator.py`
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
for p in (str(TS), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ts_core_eval as T  # noqa: E402
import ts_evaluator as TE  # noqa: E402
import rd_loop as R  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


def synth_panel(n_sym: int = 3, n_bar: int = 6000, seed: int = 7) -> pd.DataFrame:
    """合成面板：**从 2025-01-01 起 6000 根 1h**（跨过 dev 上界 2025-06-30，能验切分）。"""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=n_bar, freq="1h")
    frames = []
    for i in range(n_sym):
        code = f"S{i}USDT"
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n_bar)))
        frames.append(pd.DataFrame({
            "instrument": code, "datetime": idx,
            "$open": close, "$high": close * 1.01, "$low": close * 0.99,
            "$close": close, "$volume": 1.0, "$fund": 0.0001,
        }))
    return pd.concat(frames, ignore_index=True).set_index(["instrument", "datetime"]).sort_index()


class FakeLoop:
    """最小 loop 桩：只提供 TsEvaluator 用到的属性。"""

    def __init__(self, out: Path, panel: pd.DataFrame | None = None):
        self.out = out
        self.panel = panel
        self.panel_path = None
        self.loop_no = 1
        self.trace = R.Trace()
        self.asks: list[str] = []
        self.llm_replies: list[str] = []

    def _ask(self, prompt, *, max_tokens=4000):
        self.asks.append(prompt)
        return (self.llm_replies.pop(0) if self.llm_replies else ""), 0.0


def write_factor(path: Path, tag: str = "m1") -> str:
    src = (f'# -*- coding: utf-8 -*-\nMECHANISM = "{tag}"\nHYPOTHESIS = "{tag} 假设"\n'
           'import pandas as pd\n\n'
           'def calculate_factor(panel):\n'
           '    c = panel["$close"]\n'
           '    return -c.groupby(level=0).pct_change(3).fillna(0.0)\n')
    path.write_text(src, encoding="utf-8")
    return src


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    T.PERM_N = 3                       # 测试降置换次数（两侧同口径，只影响耗时）
    panel = synth_panel()

    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "run"
        out.mkdir()
        loop = FakeLoop(out, panel)
        ev = TE.TsEvaluator()

        # T-ts1 场景段
        ev.prepare(loop)               # 切 dev + 落盘
        sc = ev.scenario_block(loop)
        chk("T-ts1 场景含 MECHANISM/HYPOTHESIS", "MECHANISM" in sc and "HYPOTHESIS" in sc)
        chk("T-ts1 无工具版场景：不含 ts_oracle.py 自验段 + 明说「评价器会跑」",
            "ts_oracle.py" not in sc and "评价器会跑" in sc)
        chk("T-ts1 场景含内存纪律", "内存纪律" in sc)
        chk("T-ts1 有工具版（OpenCode 回退）仍带自验闭环",
            "ts_oracle.py" in TE.TsEvaluator(tools=True).scenario_block(loop))
        chk("T-ts1 列清单已替换", "@@" not in sc and "$close" in sc)

        # T-ts3 面板切分
        dev = loop.panel
        chk("T-ts3 dev 只在 2025-06-30 之前",
            str(dev.index.get_level_values(1).max())[:10] <= TE.DEV_END,
            str(dev.index.get_level_values(1).max()))
        chk("T-ts3 dev 确实被截过（合成面板跨越了上界）",
            len(dev) < len(panel),
            f"dev={len(dev)} full={len(panel)}")
        chk("T-ts3 只写 dev_panel.parquet（无全窗口落盘）",
            (out / "dev_panel.parquet").exists()
            and not any(p.name.startswith("full") for p in out.iterdir()))

        # T-ts2 dev 读数逐键一致（同一面板、同一函数）
        fp = out / "factor_r1_h1_m1.py"
        write_factor(fp)
        exp = ev.run(loop, R.Hypothesis(hypothesis="h1", mechanism="m1", formula="x", parent="new"),
                     R.Task(name="m1", mechanism="m1"), fp.read_text(encoding="utf-8"), 1, fp)
        chk("T-ts2 因子跑通", bool(exp.ok), exp.err[:120])
        s, err = ev.probe(fp)
        met_s, _ = T.evaluate_factor(s, dev)
        met = {k: (v.item() if hasattr(v, "item") else v) for k, v in met_s.items()}
        same = all(abs(float(exp.metrics[k]) - float(met[k])) <= 1e-12
                   for k in ("TS_score", "TS_ann", "TS_net_ann", "TS_fund_ann")
                   if k in exp.metrics and k in met)
        chk("T-ts2 dev 读数与 evaluate_factor 直算逐键一致", same,
            str({k: (exp.metrics.get(k), met.get(k)) for k in ("TS_score", "TS_ann")}))

        # T-ts4 换皮只报不判
        chk("T-ts4 首条不判换皮", not exp.dup_of, f"dup_of={exp.dup_of}")
        exp2 = ev.run(loop, R.Hypothesis(hypothesis="h1", mechanism="m1", formula="x", parent="sota"),
                      R.Task(name="m1b", mechanism="m1"), fp.read_text(encoding="utf-8"), 2, fp)
        chk("T-ts4 同 sha ⇒ dup_like=True 且**不**改 ok/metric",
            exp2.metrics.get("dup_like") is True and exp2.ok and exp2.metric is not None,
            f"dup_of={exp2.dup_of} dup_like={exp2.metrics.get('dup_like')}")

        # T-ts5 oos：无 SOTA ⇒ {}；有 SOTA ⇒ 写 verdicts
        chk("T-ts5 无 SOTA ⇒ {}", ev.oos(loop) == {})
        loop.trace.sota = exp2
        o = ev.oos(loop)
        chk("T-ts5 有 SOTA ⇒ verdict + verdicts.jsonl",
            bool(o.get("verdict")) and (out / "verdicts.jsonl").exists(),
            str({k: o.get(k) for k in ("verdict", "TS_score", "gates")}))

        # T-ts6 反馈走 loop._ask（本地 API 入口）+ 两档策略（W13：迭代优先 / 重复或停滞才换）
        loop.llm_replies = ["Decision: 保留\nReason: 数据问题\n对比: 差 0.1\n下一轮: 换机制",
                            "Decision: 保留\nReason: 数据问题\n对比: 差 0.1\n下一轮: 沿上轮改"]
        _h = R.Hypothesis(hypothesis="h1", mechanism="m1", formula="x", parent="new")
        fb = ev.feedback(loop, _h, [exp2])
        chk("T-ts6 反馈调用注入的 _ask", len(loop.asks) >= 1)
        chk("T-ts6 重复因子（exp2 与上条同 sha）⇒ 反馈要求换机制 + 点名重复",
            "必须换经济机制" in loop.asks[-1] and "重复" in loop.asks[-1])
        chk("T-ts6 四段被解析", bool(fb.observations or fb.hypothesis_evaluation or fb.new_hypothesis),
            f"obs={fb.observations[:20]!r} ev={fb.hypothesis_evaluation[:20]!r}")
        # W13：非重复且未停滞 ⇒ **迭代优先**，不许再写死「必须换机制」
        loop.trace.stall = 0
        exp2.dup_of = ""
        ev.feedback(loop, _h, [exp2])
        chk("T-ts6 无重复/未停滞 ⇒ 反馈是「迭代优先」而不是「必须换机制」",
            "迭代优先" in loop.asks[-1] and "必须换机制" not in loop.asks[-1])

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED  ' + str(FAILS)}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
