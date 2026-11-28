r"""评分卡 ↔ 主循环「接线」回归 —— 2026-11-28（老板点3）。

`test_scorecard.py` 钉的是**评分卡本身**（三闸/模板/评分是真算的）；
本文件钉的是**主循环有没有真的用它**，以及老口径还能不能退回去：

  W1 缺省模板 = ls；`--template` 的 argparse 缺省也走同一常量；非法模板/做法 B 互斥 fail-closed
  W2 缺省走评分卡主路：`SC.evaluate` 被调用（模板/窗口/L1 窗口原样传），
     `gates` 换成评分卡的三闸（不再是九闸），因子账里挂 `card`
  W3 10% 持仓规则写进账：`legs_rule` 逐字来自 `scorecard`，ls 每腿 5%
  W4 SOTA 只收三闸全过：全不过 ⇒ sota=None + near-miss 有账；有一轮过了 ⇒ sota 落盘、qualified=True
  W5 反馈四段（归因/笔记/对 SOTA 量化对比/假设评价 + 方向）+ 换手引导；decision 由**代码**判，
     模型回 Decision=yes 也不许改判
  W6 记账补齐：state.json version=3 且含 argv/model/panel_path/scorecard；summary 含 scorecard；
     rounds 的 feedback 落 attribution/notes/vs_sota/verdict/model_decision
  W7 `--legacy-gates` 可回退：不挂 card、不写 scorecard 块、feedback 回到旧五字段
  W8 OOS 走同模板同规则，并**明写** overlap_with_T（取消独立验证段后它不再是样本外）

跑法：`E:\A-data\.venv\Scripts\python.exe apps\research_lab\tests\test_rd_scorecard_wiring.py`
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import rd_loop as RL  # noqa: E402
import scorecard as SC  # noqa: E402
import eval_core as EC  # noqa: E402
import narrow_loop as NL  # noqa: E402

PASS = FAIL = 0

CODE = '''"""接线回归用因子（固定口径）。"""
import pandas as pd


def calculate_factor(panel: pd.DataFrame) -> pd.Series:
    close = panel["$close"].unstack("instrument").sort_index()
    return (-close.rank(axis=1, pct=True)).stack().swaplevel().sort_index()
'''

CODE2 = '''"""接线回归用因子 #2（另一个家族，避免与第一轮换皮）。"""
import pandas as pd


def calculate_factor(panel: pd.DataFrame) -> pd.Series:
    close = panel["$close"].unstack("instrument").sort_index()
    ret = close.pct_change()
    return (-ret.rank(axis=1, pct=True)).stack().swaplevel().sort_index()
'''


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


def mk_panel(n_names: int = 20, n_bars: int = 60, seed: int = 11) -> pd.DataFrame:
    """4h 合成面板（与 `test_rd_loop.make_panel` 同形，但本文件自足、不 import 那个文件）。"""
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


class FakeLLM:
    """三种 prompt：提假设 / 拆因子 / 写代码 + **评分卡反馈**（新口径）。"""

    def __init__(self, *, hyp_seq: list[str] | None = None, decision: str = "no",
                 code_seq: list[str] | None = None, boom_card: bool = False) -> None:
        self.hyp_seq = list(hyp_seq or [])
        self.decision = decision
        self.code_seq = list(code_seq or [CODE])
        self.boom_card = boom_card
        self.n_hyp = self.n_plan = self.n_code = 0
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict], *, max_tokens: int = 8000):
        p = messages[-1]["content"]
        self.prompts.append(p)
        if "Attribution" in p and "Next Direction" in p:      # 评分卡四段反馈
            if self.boom_card:
                raise RuntimeError("模型挂了（接线回归负控）")
            return json.dumps({
                "Decision": self.decision,
                "Attribution": "过拟合迹象：训练段读数好、换手高、成本吃掉大半信号。",
                "Experiment Notes": "本轮 1 个因子，三闸全不过，卡在年化。",
                "Quant vs SOTA": "还没有 SOTA；相对 near-miss 差 0.12 分。",
                "Hypothesis Verdict": "未通过：假设方向对但换手不可承受。",
                "Next Direction": "往降换手方向：加大平滑窗口、改成状态型而非逐 bar 翻转。",
                "Reasoning": "成本腿占年化比例过高。",
            }, ensure_ascii=False)
        if "# 代码契约" in p:
            code = self.code_seq[min(self.n_code, len(self.code_seq) - 1)]
            self.n_code += 1
            return "```python\n" + code + "```"
        if "互相独立" in p and "因子名" in p:
            self.n_plan += 1
            mech = f"接线机制{self.n_plan}"
            return json.dumps({"Factor1": {"mechanism": mech, "description": "d",
                                           "formulation": "score = -rank(close)",
                                           "variables": {"close": "收盘价"}}},
                              ensure_ascii=False)
        mech = self.hyp_seq[self.n_hyp] if self.n_hyp < len(self.hyp_seq) else "接线假设"
        self.n_hyp += 1
        return json.dumps({"hypothesis": f"假设：{mech}", "reason": "因为前人读数有空间。",
                           "mechanism": mech, "formula": "score = -rank(close)",
                           "parent": "sota", "mutation": "无"}, ensure_ascii=False)


def fake_card(*, all_pass: bool, score: float, template: str = "ls",
              turnover: float = 0.8, cost_share: float = 0.9) -> dict:
    """与 `SC.evaluate()` 同形的假评分卡（只喂接线，不评真假）。"""
    gates = {"rank_ic": all_pass, "icir": all_pass, "ann": all_pass, "ann_basis": "net",
             "hl_fallback": False, "degenerate": False,
             "n_fail": 0 if all_pass else 3, "all": all_pass}
    return {
        "template": template, "window": "2023-01-01~2026-10-31", "horizon": 1,
        "leg_frac": SC.LEG_FRAC.get(template), "legs_rule": SC.legs_rule_text(template),
        "l1": {"rank_ic_mean": 0.041, "rank_icir": 0.23, "half_life_bars": 9,
               "degenerate": False, "n_bars": 200, "coverage": 0.98},
        "ic_sign": 1, "sign_undefined": False, "half_life_bars": 9,
        "rebalance_bars": 9, "hl_fallback": False,
        "sim": {"sharpe": 1.4 if all_pass else 0.2, "net_ann": 0.21 if all_pass else -0.05,
                "excess_ann": 0.08, "mdd": -0.18, "turnover_per_day": turnover,
                "cost_leg_ann": cost_share * 0.2, "n_days": 900},
        "gates": gates,
        "score": score,
        "score_parts": {"rank_ic": 1.37, "icir": 1.15, "sharpe": 1.4, "ann": 1.67},
        "verdict": "过闸" if all_pass else "未过闸",
        "gaps": [{"gate": "rank_ic", "now": 0.041, "need": 0.03, "ok": True, "ratio": 0.73},
                 {"gate": "icir", "now": 0.23, "need": 0.20, "ok": True, "ratio": 0.87},
                 {"gate": "ann", "now": 0.21 if all_pass else -0.05, "need": 0.0,
                  "ok": all_pass, "span": 0.1257}],
    }


def run_once(tmp: Path, *, panel, replay: list[dict], llm: FakeLLM | None = None,
             template: str = "ls", legacy: bool = False, rounds: int = 1,
             l1: tuple[str, str] = ("2022-01-01", "2022-01-10"),
             direction: str = "") -> tuple[RL.RdLoop, dict]:
    """跑 `rounds` 轮，`SC.evaluate` 按 `replay` 顺序回放假卡；返回 (loop, summary)。"""
    orig = SC.evaluate
    calls: list[dict] = []
    seq = list(replay)

    def _fake(factor, pnl, **kw):
        calls.append(dict(kw, _n=len(calls)))
        return seq[min(len(calls) - 1, len(seq) - 1)]

    SC.evaluate = _fake
    try:
        loop = RL.RdLoop(panel, tmp, sel={}, llm=llm or FakeLLM(hyp_seq=["甲机制"]),
                         tasks_per_round=1, template=template, legacy_gates=legacy,
                         l1_start=l1[0], l1_end=l1[1], direction=direction)
        summ = loop.run_loops(rounds)
    finally:
        SC.evaluate = orig
    loop._wiring_calls = calls  # type: ignore[attr-defined]
    return loop, summ


def rounds_of(tmp: Path) -> list[dict]:
    p = tmp / "rounds.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def main() -> int:
    panel = mk_panel()

    # ---------------- W1 缺省模板 / 校验
    tmp1 = Path(tempfile.mkdtemp())
    loop1 = RL.RdLoop(panel, tmp1, sel={}, llm=FakeLLM())
    ck("W1 缺省模板 = ls（多空组合）且与 scorecard.DEFAULT_TEMPLATE 同源",
       loop1.template == "ls" == SC.DEFAULT_TEMPLATE, f"template={loop1.template}")
    src = (Path(RL.__file__)).read_text(encoding="utf-8")
    ck("W1 CLI --template 缺省走同一常量（写死 'ls' 或换常量都会红）",
       'ap.add_argument("--template", default=SC.DEFAULT_TEMPLATE' in src, "")
    try:
        RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM(), template="both")
        bad1 = False
    except ValueError:
        bad1 = True
    ck("W1 非法模板 ⇒ ValueError（fail-closed，不静默退缺省）", bad1, "")
    try:
        RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM(), side="short")
        bad2 = False
    except ValueError as e:
        bad2 = "legacy" in str(e)
    ck("W1 做法 B（side=short）与评分卡互斥 ⇒ ValueError 并指路 --legacy-gates", bad2, "")
    loop1b = RL.RdLoop(panel, Path(tempfile.mkdtemp()), sel={}, llm=FakeLLM(),
                       side="short", legacy_gates=True)
    ck("W1 同一组合 + --legacy-gates ⇒ 允许（老口径照旧）", loop1b.legacy_gates is True, "")

    # ---------------- W2 缺省走评分卡主路
    tmp2 = Path(tempfile.mkdtemp())
    card_ok = fake_card(all_pass=True, score=0.82)
    loop2, summ2 = run_once(tmp2, panel=panel, replay=[card_ok])
    rec2 = rounds_of(tmp2)[0]["factors"][0]
    calls2 = getattr(loop2, "_wiring_calls")
    ck("W2 缺省调 SC.evaluate，模板/窗口/L1 窗口原样传入",
       bool(calls2) and calls2[0].get("template") == "ls"
       and calls2[0].get("start") == "2022-01-01" and calls2[0].get("end") == "2022-01-10",
       str(calls2[:1]))
    ck("W2 因子账挂 card（分数/三闸/卡点/持仓规则/换仓口径）",
       isinstance(rec2.get("card"), dict)
       and rec2["card"].get("score") == 0.82
       and {"rank_ic", "icir", "ann"} <= set((rec2["card"].get("gates") or {})),
       str((rec2.get("card") or {}).get("gates")))
    ck("W2 gates 换成评分卡口径（不再出现九闸的『净年化(dev)』这类键）",
       "净年化(dev)" not in (rec2.get("gates") or {})
       and "all" in (rec2.get("gates") or {}), str(list((rec2.get("gates") or {}).keys())))
    ck("W2 metric 就是评分卡的 score", rec2.get("metric") == 0.82, f"metric={rec2.get('metric')}")

    # ---------------- W3 10% 持仓规则写进账
    ck("W3 legs_rule 逐字来自 scorecard（ls ⇒ 每腿 5%）",
       rec2["card"].get("legs_rule") == SC.legs_rule_text("ls")
       and "5%" in str(rec2["card"].get("legs_rule")),
       str(rec2["card"].get("legs_rule")))
    ck("W3 三模板的 leg_frac 常量：long/short 10% · ls 5%",
       SC.LEG_FRAC == {"long": 0.10, "short": 0.10, "ls": 0.05}, str(SC.LEG_FRAC))

    # ---------------- W4 SOTA 只收三闸全过 + near-miss
    tmp4 = Path(tempfile.mkdtemp())
    llm4 = FakeLLM(hyp_seq=["乙机制", "丙机制"], code_seq=[CODE, CODE2])
    loop4, summ4 = run_once(tmp4, panel=panel, rounds=2,
                            replay=[fake_card(all_pass=False, score=0.31),
                                    fake_card(all_pass=True, score=0.9)], llm=llm4)
    r4 = rounds_of(tmp4)
    ck("W4 第一轮全不过 ⇒ SOTA 仍为空、且记 near-miss",
       (r4[0].get("scorecard") or {}).get("sota") is None
       and (r4[0].get("scorecard") or {}).get("near_miss") is not None,
       str((r4[0].get("scorecard") or {}).get("near_miss")))
    ck("W4 第一轮判词 decision=False 且给出非空假设评价",
       (r4[0].get("scorecard") or {}).get("decision") is False
       and bool(str(r4[0]["feedback"].get("verdict") or "").strip()),
       str(r4[0]["feedback"].get("verdict")))
    ck("W4 第二轮过了 ⇒ SOTA 落盘（score=0.9）、summary 的 sota.qualified=True",
       (r4[1].get("scorecard") or {}).get("sota", {}).get("score") == 0.9
       and (summ4.get("scorecard") or {}).get("sota", {}).get("qualified") is True,
       str((summ4.get("scorecard") or {}).get("sota")))
    ck("W4 因子库只收 qualified（library 里的都是过闸的）",
       all(x.get("qualified") for x in (summ4.get("library") or [])),
       str([(x.get("factor"), x.get("qualified")) for x in (summ4.get("library") or [])][:3]))

    # ---------------- W5 反馈四段 + 换手引导 + decision 由代码判
    tmp5 = Path(tempfile.mkdtemp())
    llm5 = FakeLLM(hyp_seq=["丁机制"], decision="yes")   # 模型说 yes，但三闸全不过
    loop5, _ = run_once(tmp5, panel=panel, replay=[fake_card(all_pass=False, score=0.2)],
                        llm=llm5)
    fb5 = rounds_of(tmp5)[0].get("scorecard") or {}
    ck("W5 decision 由代码判（模型回 Decision=yes 也改不了：三闸不过 ⇒ False）",
       fb5.get("decision") is False
       and (rounds_of(tmp5)[0]["feedback"].get("model_decision") == "yes"),
       f"decision={fb5.get('decision')} model={rounds_of(tmp5)[0]['feedback'].get('model_decision')}")
    # 模型挂掉 ⇒ 判词必须给客观兜底（不许空着，也不许因此崩循环）
    tmp5b = Path(tempfile.mkdtemp())
    loop5b, _ = run_once(tmp5b, panel=panel, replay=[fake_card(all_pass=False, score=0.2)],
                        llm=FakeLLM(hyp_seq=["己机制"], boom_card=True))
    fb5b = rounds_of(tmp5b)[0]["feedback"]
    ck("W5 模型挂了 ⇒ 判词用客观兜底（『没有因子过三闸』）且四段留痕非空",
       "没有因子过三闸" in str(fb5b.get("verdict")) and bool(fb5b.get("attribution")),
       str(fb5b.get("verdict"))[:40])
    fb5f = rounds_of(tmp5)[0]["feedback"]
    ck("W5 四段落账：归因/实验笔记/对 SOTA 量化对比/假设评价 都非空",
       all(str(fb5f.get(k) or "").strip() for k in ("attribution", "notes", "vs_sota", "verdict")),
       str({k: (fb5f.get(k) or "")[:12] for k in ("attribution", "notes", "vs_sota", "verdict")}))
    p5 = "\n".join(llm5.prompts)
    ck("W5 反馈 prompt 带客观读数表 + 与 SOTA/near-miss 的量化对比要求 + 换手引导",
       "Attribution" in p5 and "Quant vs SOTA" in p5 and "换手" in p5
       and ("0.35" in p5 or "降换手" in p5 or "降低换手" in p5), "")

    # ---------------- W6 记账补齐
    st6 = json.loads((tmp4 / "state.json").read_text(encoding="utf-8"))
    ck("W6 state.json version=3 且记 argv/model/panel_path/scorecard",
       st6.get("version") == 3 and "argv" in st6 and "model" in st6
       and "scorecard" in st6 and (st6.get("scorecard") or {}).get("template") == "ls",
       str(sorted((st6.get("scorecard") or {}).keys())))
    ck("W6 state.json 记 SOTA 评分卡（跨轮演进有参照）",
       (st6.get("sota_card") or {}).get("score") == 0.9, str(st6.get("sota_card") and
                                                            st6["sota_card"].get("score")))
    ck("W6 summary.json 有 scorecard 块（模板/规则/窗口/三闸/权重/参照/n_cards）",
       all(k in (summ4.get("scorecard") or {}) for k in
           ("template", "legs_rule", "window", "gates", "weights", "ref", "n_cards")),
       str(sorted((summ4.get("scorecard") or {}).keys())))

    # ---------------- W7 --legacy-gates 回退
    tmp7 = Path(tempfile.mkdtemp())
    loop7 = RL.RdLoop(panel, tmp7, sel={}, llm=FakeLLM(hyp_seq=["戊机制"]),
                      tasks_per_round=1, legacy_gates=True,
                      l1_start="2022-01-01", l1_end="2022-01-10")
    loop7.run_loops(1)
    rec7 = rounds_of(tmp7)[0]
    ck("W7 legacy ⇒ 因子账不挂 card、轮账不写 scorecard 块",
       "card" not in rec7["factors"][0] and "scorecard" not in rec7, "")
    ck("W7 legacy ⇒ feedback 回到旧五字段（新四段为空）",
       not rec7["feedback"].get("attribution") and "observations" in rec7["feedback"]
       and not rec7["feedback"].get("notes"),
       str(sorted(rec7["feedback"].keys())))
    st7 = json.loads((tmp7 / "state.json").read_text(encoding="utf-8"))
    ck("W7 legacy 也记 scorecard.enabled=False（回看时不会把老 run 当新口径）",
       (st7.get("scorecard") or {}).get("enabled") is False, str(st7.get("scorecard")))

    # ---------------- W8 OOS 走同模板同规则 + 明写重叠
    tmp8 = Path(tempfile.mkdtemp())
    loop8, _ = run_once(tmp8, panel=panel, replay=[fake_card(all_pass=True, score=0.75)])
    _o8 = SC.evaluate
    _o8_calls: list[dict] = []
    try:
        SC.evaluate = lambda factor, pnl, **kw: (_o8_calls.append(kw),
                                                 fake_card(all_pass=True, score=0.7))[1]
        oos8 = loop8.oos()
    finally:
        SC.evaluate = _o8
    ck("W8 OOS 用同模板评一遍，且明写 overlap_with_T=True（取消独立验证段）",
       oos8.get("template") == "ls" and oos8.get("overlap_with_T") is True
       and oos8.get("window") == f"{EC.OOS_START}~{EC.OOS_END}"
       and "O 与 T 重叠" in str(oos8.get("note"))
       and _o8_calls and _o8_calls[0].get("start") == EC.OOS_START,
       str(oos8)[:160])
    ck("W8 OOS 读数取自 sim 六键（不是另起一套口径）",
       {"net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day", "n_days"} <= set(oos8),
       str(sorted(oos8.keys())))

    # ---------------- W9 字段表随口径切换（新列必须进 prompt，否则点2 白接）
    _llm9 = FakeLLM(hyp_seq=["甲机制"])
    loop9, _ = run_once(Path(tempfile.mkdtemp()), panel=panel, llm=_llm9,
                        replay=[fake_card(all_pass=True, score=0.5)])
    _plans = [p for p in _llm9.prompts if "# 任务" in p and "拆成" in p]
    _codes = [p for p in _llm9.prompts if "# 代码契约" in p]
    ck("W9 评分卡口径的字段表含点2 新增 5 列",
       all(c in RL.FIELDS_CARD for c in
           ("$oi_value", "$top_lsr", "$top_cnt", "$funding_ann", "$funding_period_h")),
       RL.FIELDS_CARD[-80:])
    ck("W9 新列真的进到「拆因子」与「写代码」的 prompt 里",
       _plans and _codes and "$top_lsr" in _plans[0] and "$funding_ann" in _codes[0],
       f"plans={len(_plans)} codes={len(_codes)}")
    ck("W9 老口径字段表仍是 16 列版（老 run 的 prompt 逐字不变）",
       "$top_lsr" not in NL.FIELDS and "$funding_ann" not in NL.FIELDS,
       NL.FIELDS[-60:])
    ck("W9 新口径 fields_text = 21 列版；legacy ⇒ 16 列版",
       loop9.fields_text == RL.FIELDS_CARD and loop7.fields_text == NL.FIELDS, "")
    ck("W9 场景段按模板与窗口参数化（三闸/10% 持仓写进去）",
       "三闸" in RL.scenario_card("ls") and "5%" in RL.scenario_card("ls")
       and "10%" in RL.scenario_card("long") and "2023-01-01" in RL.scenario_card("ls"),
       RL.scenario_card("ls")[:120])

    # ---------------- W10 不用种子 + 指定初始方向（2026-11-28 老板令）
    _llm10 = FakeLLM(hyp_seq=["乙机制"])
    run_once(Path(tempfile.mkdtemp()), panel=panel, llm=_llm10,
             replay=[fake_card(all_pass=False, score=0.4)],
             direction="恐慌反转类：先找急跌之后的短窗反转")
    _p10 = [p for p in _llm10.prompts if "# 输出" in p and "hypothesis" in p]
    ck("W10 --direction 进「提假设」prompt，且要求从方向里取一个具体机制",
       bool(_p10) and "初始探索方向" in _p10[0] and "恐慌反转类" in _p10[0]
       and "具体机制" in _p10[0], str(_p10[:1])[:200])
    ck("W10 不传 direction ⇒ prompt 里没有这一段（老 run 的 prompt 逐字不变）",
       not any("初始探索方向" in p for p in _llm9.prompts), "")
    ck("W10 rd_loop 有 --direction（缺省空串）+ 空 seed 跳过读文件（否则 Path('') 会当目录）",
       'ap.add_argument("--direction", default=""' in src
       and "a.seed and Path(a.seed).exists()" in src, "")
    cli_src = (Path(RL.__file__).parent / "cli.py").read_text(encoding="utf-8")
    ck("W10 cli 侧 --direction/--no-seed 都在，且 --no-seed 与 --seed-file 互斥、"
       "--no-seed 真的把空串传给 rd_loop",
       'p.add_argument("--direction", default=None' in cli_src
       and 'p.add_argument("--no-seed", action="store_true"' in cli_src
       and "no_seed" in cli_src and 'cmd.extend(["--seed", ""])' in cli_src
       and "互斥" in cli_src, "")
    # 2026-11-28 老板拍板 A：方向是「起点不是围墙」—— 停滞 3 轮要换族，否则方向文本压过
    # 「允许换新方向」（实测 6 轮 parent 全 last，一直在资金费率族里微调）。
    ck("W10b 方向段写明「起点、不是围墙」+ 连续 3 轮没突破就换机制族",
       bool(_p10) and "起点，不是围墙" in _p10[0] and "换一个机制族" in _p10[0]
       and "可以离开本方向" in _p10[0], str(_p10[:1])[:160])

    # ---------------- W11 归因必须进下一轮反馈（2026-11-28 老板 m02675）--
    # 旧实现只渲染五字段 ⇒ attribution/vs_sota 算出来却从没进过 prompt。
    _llm11 = FakeLLM(hyp_seq=["丙机制一", "丙机制二"], code_seq=[CODE, CODE2])
    loop11, _ = run_once(Path(tempfile.mkdtemp()), panel=panel, llm=_llm11,
                         replay=[fake_card(all_pass=False, score=0.5),
                                 fake_card(all_pass=False, score=0.6)], rounds=2)
    _p11 = [p for p in _llm11.prompts if "## Feedback" in p]
    _joined = "\n".join(_p11)
    ck("W11 第二轮 prompt 里能看到上一轮的归因（Attribution 三段式）",
       "Attribution (逻辑漏洞 / 数据问题 / 过拟合迹象)" in _joined
       and "过拟合迹象" in _joined, f"feedback_prompts={len(_p11)}")
    ck("W11 也能看到「与 SOTA 的量化对比」与「假设评估」",
       "Quant vs SOTA (逐指标差值)" in _joined and "Hypothesis verdict" in _joined, "")
    # 两个渲染函数都要带：只改一处 = 半条链（prompt 里拼的是 render_all + render_last）
    _r_all, _r_last = loop11.trace.render_all(), loop11.trace.render_last()
    ck("W11 render_all 与 render_last **各自**都带归因/对比/评估",
       all(k in _r_all and k in _r_last for k in
           ("Attribution (逻辑漏洞", "Quant vs SOTA (逐指标差值)", "Hypothesis verdict")),
       f"all={len(_r_all)}B last={len(_r_last)}B")
    _llm11b = FakeLLM(hyp_seq=["丁机制一", "丁机制二"], code_seq=[CODE, CODE2])
    run_once(Path(tempfile.mkdtemp()), panel=panel, llm=_llm11b, legacy=True, rounds=2,
             replay=[])
    ck("W11 老口径（legacy）没有这些行 ⇒ 老 run 的 prompt 逐字不变",
       not any("Attribution (逻辑漏洞" in p for p in _llm11b.prompts), "")

    print(f"\n=== PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
