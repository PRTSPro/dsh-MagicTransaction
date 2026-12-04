# -*- coding: utf-8 -*-
"""W9：ts 迁移 12 条缺陷（D1~D12）的回归 —— **每条至少 1 例，且都能变红**（2026-12-04）。

## 怎么证明「能变红」

每条断言都指向一个**具体行为**；把对应修法退回去（例如把 `fields_text_for` 改回
`fields_text`、把 `partial` 分支删掉、把缓存去掉），该条立刻 FAIL —— 开发时逐条做过。

## 覆盖

| 例 | 缺陷 | 断言要点 |
|:--|:--|:--|
| D1 | plan/code prompt 用 xs 字段卡 | prompt 含 `$fund_pct`、不含 1h 面板没有的 `$amount` |
| D2 | propose 附「等权合成」 | ts 没有这句；xs 仍有（冻结口径） |
| D3 | 启动行打印 xs 三闸 | ts 打印「时序四门」，不打印「三闸 RankIC」 |
| D4 | 无单因子墙钟 | 病态因子被 kill；`code()` **不重试**；整批继续 |
| D5 | 全灭时无 verdicts | 落 `verdicts.jsonl`，`partial=true`，**不进 候选/观察/淘汰 计数** |
| D6 | code()/run() 各 probe 一次 | 同一文件只执行 1 次（第二次命中缓存） |
| D7 | code 输出预算 16k 被截断 | ts=24000、xs 仍 16000 |
| D8 | `TS_score or -1000` | 空因子（score=0）metric 就是 0.0 |
| D9 | feedback 不重申赛道约束 | 反馈 prompt 含「禁横截面」「禁前视」 |
| D10 | 模板要求模型自验（无工具做不到） | 无工具版无 `ts_oracle.py`；有工具版有 |
| D11 | metrics 白名单漏键 | `TS_fail_segs/TS_turnover/TS_win_rate/TS_qualified` 进账 |
| D12 | state 不记 evaluator / 指纹混口径 | state 有 evaluator；rows=全窗口、dev_rows=dev；赛道不一致拒跑 |
| 默认 | ts 缺省收口 | seed 为空、out 落 `rd-ts-*`、面板=1h、墙钟=600 |

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_migration_fixes.py`
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import time
import types
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
APP = HERE.parent
TS = APP / "ts"
for p in (str(TS), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cli  # noqa: E402
import rd_loop as R  # noqa: E402
import ts_core_eval as T  # noqa: E402
import ts_evaluator as TE  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 合成面板/桩
def synth_panel(n_sym: int = 3, n_bar: int = 6000, seed: int = 7) -> pd.DataFrame:
    """合成 1h 面板：2025-01-01 起 6000 根（**跨过 dev 上界 2025-06-30**，`dev_rows < rows` 才验得出）。

    列集刻意**只给 1h 面板真有的列**（含 `$fund_pct`），**不给** `$amount/$trades/
    $taker_buy_ratio/$funding_sum` 这些横截面 4h 卡的列 —— D1 就靠这个判红。
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=n_bar, freq="1h")
    frames = []
    for i in range(n_sym):
        code = f"S{i}USDT"
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n_bar)))
        frames.append(pd.DataFrame({
            "instrument": code, "datetime": idx,
            "$open": close, "$high": close * 1.01, "$low": close * 0.99,
            "$close": close, "$volume": 1.0, "$qv": close * 1000.0,
            "$fund": 0.0001, "$fund_pct": rng.uniform(0, 1, n_bar),
            "$lsr_pct": rng.uniform(0, 1, n_bar),
        }))
    return pd.concat(frames, ignore_index=True).set_index(
        ["instrument", "datetime"]).sort_index()


def write_factor(path: Path, body: str, mech: str = "m1") -> str:
    src = (f'# -*- coding: utf-8 -*-\nMECHANISM = "{mech}"\nHYPOTHESIS = "{mech} 假设"\n'
           "import numpy as np\nimport pandas as pd\n\n"
           "def calculate_factor(panel):\n" + body)
    path.write_text(src, encoding="utf-8")
    return src


GOOD_BODY = "    return panel[\"$close\"].pct_change(3).fillna(0.0)\n"
ZERO_BODY = "    return panel[\"$close\"] * 0.0\n"
SLOW_BODY = "    import time\n    time.sleep(60)\n    return panel[\"$close\"] * 0.0\n"


class FakeLLM:
    """按 prompt 内容回答三类请求（提假设 / 拆因子 / 写代码），并记录 max_tokens。"""

    def __init__(self, code_body: str = GOOD_BODY, n_tasks: int = 1,
                 parent: str = "new") -> None:
        self.code_body = code_body
        self.n_tasks = n_tasks
        self.parent = parent
        self.prompts: list[str] = []
        self.max_tokens: list[int] = []
        self.n_code = 0

    def __call__(self, messages, *, max_tokens: int):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        self.max_tokens.append(int(max_tokens))
        if "# 输出" in prompt and "hypothesis" in prompt:
            return json.dumps({"hypothesis": "假设甲", "reason": "理由", "mechanism": "机制甲",
                               "formula": "f = $close", "parent": self.parent,
                               "mutation": ""},
                              ensure_ascii=False)
        if "拆成" in prompt and "factors" not in prompt and "formulation" in prompt:
            pass
        if "拆成" in prompt:
            return json.dumps({f"F{i}": {"mechanism": f"机制{i}", "description": "d",
                                         "formulation": "f", "variables": {}}
                               for i in range(1, self.n_tasks + 1)}, ensure_ascii=False)
        self.n_code += 1
        return "```python\n" + (
            f'# -*- coding: utf-8 -*-\nMECHANISM = "m{self.n_code}"\nHYPOTHESIS = "h{self.n_code}"\n'
            "import numpy as np\nimport pandas as pd\n\n"
            "def calculate_factor(panel):\n" + self.code_body) + "```\n说明：测试桩因子。"


def mk_ts_loop(out: Path, panel: pd.DataFrame, pf: Path, llm, timeout: float = 0.0):
    """ts 的 RdLoop。`timeout>0` 才会走子进程（真跑那条路）；单测默认 0=进程内。"""
    return R.RdLoop(panel, out, sel={}, llm=llm, evaluator="ts",
                    panel_path=pf, ts_task_timeout=timeout)


# ---------------------------------------------------------------- 各条
def d1_d2_d7_d9_d10_d11(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(out / "d1", panel, pf, fake)

    hyp = loop.propose()
    tasks = loop.plan(hyp)
    code, err, path = loop.code(hyp, tasks[0], 1)
    p_prop, p_plan, p_code = fake.prompts[0], fake.prompts[1], fake.prompts[2]

    # D1：plan/code/propose 都用 ts 字段卡
    chk("D1 propose 用 ts 字段卡（含 $fund_pct、不含 xs 的 $amount）",
        "$fund_pct" in p_prop and "$amount" not in p_prop)
    chk("D1 plan 用 ts 字段卡", "$fund_pct" in p_plan and "$amount" not in p_plan)
    chk("D1 code 用 ts 字段卡", "$fund_pct" in p_code and "$amount" not in p_code)

    # D2：ts 不许出现 xs 的「等权合成」；xs 原样保留
    chk("D2 ts 的 propose 不再提「等权合成」", "等权合成" not in p_prop)
    fake_xs = FakeLLM()
    xs_loop = R.RdLoop(None, out / "d2xs", sel={}, llm=fake_xs, dry_run=True)
    try:
        xs_loop.propose()
    except Exception:                                            # noqa: BLE001 - 只看 prompt
        pass
    chk("D2 xs 的 propose 仍保留「等权合成」（冻结口径）",
        bool(fake_xs.prompts) and "等权合成" in fake_xs.prompts[0])

    # D7：code() 的输出预算按赛道分档
    chk("D7 ts 的 code() 初始 max_tokens=24000",
        fake.max_tokens[2] == R.CODE_MAX_TOKENS_TS == 24000, f"实得 {fake.max_tokens[2]}")
    fake_xs2 = FakeLLM()
    xs_loop2 = R.RdLoop(None, out / "d7xs", sel={}, llm=fake_xs2, dry_run=True)
    xs_loop2.code(hyp, tasks[0], 1)
    chk("D7 xs 的 code() 仍是 16000（冻结）", fake_xs2.max_tokens[-1] == 16000,
        f"实得 {fake_xs2.max_tokens[-1]}")

    # D9：反馈必须重贴赛道硬约束
    fake2 = FakeLLM()
    loop2 = mk_ts_loop(out / "d9", panel, pf, fake2)
    exp = loop2.ev.run(loop2, hyp, tasks[0], code, 1, Path(path))
    loop2.ev.feedback(loop2, hyp, [exp])
    fb_prompt = fake2.prompts[-1]
    chk("D9 反馈重贴「禁横截面」", "禁横截面" in fb_prompt)
    chk("D9 反馈重贴「禁前视」", "禁前视" in fb_prompt)

    # D10：两版模板
    sc_notools = loop.ev.scenario_block(loop)
    sc_tools = TE.TsEvaluator(tools=True).scenario_block(loop)
    chk("D10 无工具版没有 ts_oracle.py 自验段", "ts_oracle.py" not in sc_notools)
    chk("D10 无工具版明说「评价器会跑」", "评价器会跑" in sc_notools)
    chk("D10 有工具版仍带 ts_oracle.py", "ts_oracle.py" in sc_tools)

    # D11：白名单补键（正常因子）
    need = {"TS_fail_segs", "TS_turnover", "TS_win_rate", "TS_qualified", "TS_pl"}
    chk("D11 metrics 白名单补齐", need <= set(exp.metrics.keys()),
        f"缺 {sorted(need - set(exp.metrics.keys()))}")


def d8_d11_empty(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    f = out / "zero_factor.py"
    write_factor(f, ZERO_BODY, mech="空因子甲")
    fake = FakeLLM()
    loop = mk_ts_loop(out / "d8", panel, pf, fake)
    hyp = R.Hypothesis(hypothesis="空", mechanism="空")
    task = R.Task(name="ZeroF", mechanism="空")
    exp = loop.ev.run(loop, hyp, task, f.read_text(encoding="utf-8"), 1, f)
    chk("D8 空因子 TS_score=0 ⇒ metric 就是 0.0（不再是 −1000）",
        exp.metric == 0.0, f"实得 {exp.metric}")
    chk("D8/D11 空因子判词可读（TS_fail_segs=空因子）",
        exp.metrics.get("TS_fail_segs") == "空因子", f"实得 {exp.metrics.get('TS_fail_segs')!r}")
    chk("D8 空因子 gates 仍是 G1✗G3✗（判据没被改）",
        exp.gates.get("G1") is False and exp.gates.get("G3") is False)


def d3_and_defaults(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """D3 + 缺省收口：用桩替换 RdLoop，只看 main() 打印/入参（不跑真实轮次）。"""
    seen: dict = {}

    class _StubLoop:
        def __init__(self, *args, **kw):
            seen.update(kw)
            seen["_pos"] = args
            self.out = Path(kw["out"] if "out" in kw else args[1])
            self.trace = R.Trace()
            self.ev = types.SimpleNamespace(kind=kw.get("evaluator", "xs"))

        def run_loops(self, n, max_seconds=0.0):
            return {"loops": n, "loops_done": n}

    orig_loop, orig_choose = R.RdLoop, R.model_picker.choose
    R.RdLoop = _StubLoop
    R.model_picker.choose = lambda **kw: {"model": "fake", "reason": "test",
                                          "chain": [], "quota": None, "credit": None}

    class _Cap(io.StringIO):
        def reconfigure(self, **kw):        # main() 第一行会调它
            return None

    try:
        buf = _Cap()
        with contextlib.redirect_stdout(buf):
            rc = R.main(["--evaluator", "ts", "--rounds", "1", "--panel", str(pf)])
        txt = buf.getvalue()
    finally:
        R.RdLoop, R.model_picker.choose = orig_loop, orig_choose

    chk("D3 main 返回 0", rc == 0, f"rc={rc}")
    chk("D3 ts 打印「时序四门」", "时序四门" in txt)
    chk("D3 ts **不**打印横截面「三闸 RankIC」", "三闸 RankIC" not in txt)

    chk("默认 ts 的 seed_text 为空（不用横截面 4h 种子）", seen.get("seed_text") == "",
        f"实得 {seen.get('seed_text')!r}")
    o = Path(seen.get("_pos", [None, Path()])[1]) if "_pos" in seen else Path(".")
    chk("默认 ts 的 out 落在 研究工场_时序栈/runs/rd-ts-*（不混进横截面 runs）",
        o.name.startswith("rd-ts-") and o.parent.name == "runs"
        and o.parent.parent.name == "研究工场_时序栈", str(o))
    chk("默认 ts 的 panel_path = 传进来的 1h 面板",
        Path(seen.get("panel_path")) == pf, str(seen.get("panel_path")))
    chk("默认 ts 的单因子墙钟 = rd_loop.TS_TASK_TIMEOUT",
        seen.get("ts_task_timeout") == R.TS_TASK_TIMEOUT, f"实得 {seen.get('ts_task_timeout')}")


def d4_timeout(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    slow = out / "slow_factor.py"
    write_factor(slow, SLOW_BODY, mech="病态因子")
    fake = FakeLLM(code_body=SLOW_BODY)
    loop = mk_ts_loop(out / "d4", panel, pf, fake, timeout=2.0)
    t0 = time.time()
    s, err = loop.ev.probe(slow)
    dt = time.time() - t0
    chk("D4 病态因子被 kill（timeout 且 <25s 返回）",
        s is None and err.startswith("timeout：") and dt < 25.0,
        f"{dt:.1f}s err={err[:40]!r}")

    hyp = R.Hypothesis(hypothesis="慢", mechanism="慢")
    task = R.Task(name="SlowF", mechanism="慢")
    t1 = time.time()
    code, err2, path = loop.code(hyp, task, 1)
    dt1 = time.time() - t1
    chk("D4 code() 超时后**不再重试**（LLM 只调 1 次代码）",
        fake.n_code == 1 and "timeout：" in err2, f"n_code={fake.n_code} err={err2[:40]!r}")
    chk("D4 code() 里只烧一个墙钟（没有再连跑 3 次）", dt1 < 25.0, f"{dt1:.1f}s")
    t2 = time.time()
    s3, e3 = loop.ev.probe(Path(path))
    dt2 = time.time() - t2
    chk("D4/D6 同一文件的 probe 走缓存（第二次立刻返回）",
        s3 is None and e3.startswith("timeout：") and dt2 < 1.0, f"{dt2:.2f}s")


def d5_partial(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    run = out / "d5"
    run.mkdir(parents=True, exist_ok=True)
    f = run / "factor_r1_h1_x.py"
    write_factor(f, GOOD_BODY)
    fake = FakeLLM()
    loop = mk_ts_loop(run, panel, pf, fake)
    hyp = R.Hypothesis(hypothesis="甲", mechanism="甲")
    exp = R.Experiment(hypothesis=hyp, path=str(f), ok=True, metric=0.5)
    loop.trace.hist.append((hyp, exp, None))
    chk("D5 前置：SOTA 为空", loop.trace.sota is None)

    res = loop.oos()
    vf = run / "verdicts.jsonl"
    rec = json.loads(vf.read_text(encoding="utf-8").splitlines()[0]) if vf.is_file() else {}
    chk("D5 无 SOTA 也落 verdicts.jsonl", vf.is_file())
    chk("D5 记录标 partial=true / reason=no SOTA",
        rec.get("partial") is True and rec.get("reason") == "no SOTA", str(rec.get("reason")))
    chk("D5 verdict 用 'partial' 占位（不冒充 候选/观察/淘汰）",
        rec.get("verdict") == "partial" and rec.get("judge_verdict") in ("候选", "观察", "淘汰"),
        f"verdict={rec.get('verdict')} judge={rec.get('judge_verdict')}")
    chk("D5 四门读数仍在 gates 里",
        isinstance(rec.get("gates"), dict) and set(rec["gates"]) == {"G1", "G2", "G3", "G4"})
    chk("D5 partial **不进** 候选/观察/淘汰 计数（ts-gate 按 verdict 计数）",
        rec.get("verdict") not in ("候选", "观察", "淘汰"))
    chk("D5 不进 SOTA / 不进因子库",
        loop.trace.sota is None and len(loop.trace.library) == 0)
    chk("D5 返回体也标 partial", res.get("partial") is True)


def d6_cache(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    f = out / "cache_factor.py"
    write_factor(f, GOOD_BODY)
    loop = mk_ts_loop(out / "d6", panel, pf, FakeLLM())
    s1, e1 = loop.ev.probe(f)
    s2, e2 = loop.ev.probe(f)
    ok = s1 is not None and s2 is not None and e1 == e2 == ""
    chk("D6 同一因子只执行 1 次（第二次命中缓存）",
        ok and loop.ev._probe_calls == 1 and loop.ev._probe_hits == 1,
        f"calls={loop.ev._probe_calls} hits={loop.ev._probe_hits}")


def d12_state(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    run = out / "d12"
    run.mkdir(parents=True, exist_ok=True)
    loop = mk_ts_loop(run, panel, pf, FakeLLM())
    loop.loop_no = 1
    p = loop.save_state()
    st = json.loads(p.read_text(encoding="utf-8"))
    chk("D12 state.json 记录 evaluator=ts", st.get("evaluator") == "ts", str(st.get("evaluator")))
    fp = st.get("panel") or {}
    chk("D12 指纹 rows=全窗口行数", fp.get("rows") == len(panel),
        f"rows={fp.get('rows')} full={len(panel)}")
    chk("D12 指纹 dev_rows=dev 行数且**严格小于**全窗口（不是混口径）",
        fp.get("dev_rows") == len(loop.panel) and fp.get("dev_rows") < fp.get("rows"),
        f"dev_rows={fp.get('dev_rows')} dev={len(loop.panel)} rows={fp.get('rows')}")

    # 赛道不一致 ⇒ 必须拒跑（不是静默按错口径续跑）
    xs = R.RdLoop(None, out / "d12xs", sel={}, llm=FakeLLM(), dry_run=True)
    hit = False
    try:
        xs.load_state(run)
    except R.EvaluatorMismatch:
        hit = True
    chk("D12 拿 xs 续跑 ts 的 run ⇒ EvaluatorMismatch", hit)

    # --evaluator 留空时按 state.json 恢复
    chk("D12 rd_loop._resolve_evaluator 留空 + resume ⇒ ts",
        R._resolve_evaluator("", str(run)) == "ts")
    chk("D12 rd_loop._resolve_evaluator 留空且无 resume ⇒ xs",
        R._resolve_evaluator("", "") == "xs")
    chk("D12 rd_loop._resolve_evaluator 显式 xs 优先 ⇒ xs",
        R._resolve_evaluator("xs", str(run)) == "xs")
    ns = types.SimpleNamespace(evaluator="", resume=str(run))
    chk("D12 cli._evaluator_of 留空 + resume ⇒ ts", cli._evaluator_of(ns) == "ts")
    ns2 = types.SimpleNamespace(evaluator="", resume="")
    chk("D12 cli._evaluator_of 留空且无 resume ⇒ xs", cli._evaluator_of(ns2) == "xs")


def e_meta_and_prompts(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """A/B（W11）：ts 的逐轮汇总行 + summary 走 ts 口径；prompt 每轮落盘（失败轮也写）。"""
    # ---- B：真跑一轮（1 个因子）→ prompt 落盘
    run_ts = out / "meta_ts"
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(run_ts, panel, pf, fake)
    loop.step()                                  # 真跑：提假设 → 拆解 → 写码 → 评价 → 反馈
    p1 = run_ts / "prompts" / "r1.txt"
    idx = run_ts / "prompts" / "index.jsonl"
    txt = p1.read_text(encoding="utf-8") if p1.is_file() else ""
    sz1 = p1.stat().st_size if p1.is_file() else 0
    chk("B ts 的 prompts/r1.txt 落盘且够大", p1.is_file() and sz1 > 1000, f"{sz1} B")
    chk("B prompt 含场景段（时序多空）与必填元数据", "时序多空" in txt and "MECHANISM" in txt)
    chk("B prompt 含本轮硬约束/反馈（多次调用按序追加）",
        "########## prompt #" in txt and "硬约束" in txt, f"{txt.count('########## prompt #')} 次")
    chk("B prompt 不含密钥特征（sk-/Bearer/Authorization）",
        not any(k in txt for k in ("sk-", "Bearer ", "Authorization")))
    rows = ([json.loads(x) for x in idx.read_text(encoding="utf-8").splitlines() if x.strip()]
            if idx.is_file() else [])
    sz = p1.stat().st_size if p1.is_file() else -1
    chk("B prompts/index.jsonl 记了 bytes（与文件一致）",
        bool(rows) and rows[0].get("bytes") == sz, str(rows[:1]))

    # ---- B：失败轮也写 prompt（propose 拿不到 JSON ⇒ propose_fail）
    run_bad = out / "meta_bad"
    loop_bad = mk_ts_loop(run_bad, panel, pf,
                          lambda messages, *, max_tokens: "这不是 JSON")
    rec_bad = loop_bad.step()
    p1b = run_bad / "prompts" / "r1.txt"
    idx_b = ([json.loads(x) for x in (run_bad / "prompts" / "index.jsonl")
              .read_text(encoding="utf-8").splitlines() if x.strip()]
             if (run_bad / "prompts" / "index.jsonl").is_file() else [])
    chk("B 失败轮（propose_fail）也写了 prompt", rec_bad.get("status") == "propose_fail"
        and p1b.is_file() and "时序多空" in p1b.read_text(encoding="utf-8"))
    chk("B 失败轮在 index 里带 status", bool(idx_b) and idx_b[0].get("status") == "propose_fail",
        str(idx_b[:1]))

    # ---- A：逐轮汇总行 + summary.scorecard（同一条 canned 记录，两个赛道各跑一次）
    canned = {"round": 1, "status": "ok", "hyp": {"mechanism": "M1"}, "factors": [],
              "best": {"mechanism": "M1"}, "metric": 0.1,
              "gates": {"G1": False, "G3": False}, "decision": False, "stall": 1}
    loop.step = lambda: dict(canned)             # 只验记账口径，不再跑真轮
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        sm_ts = loop.run_loops(1)
    line_ts = buf.getvalue()
    chk("A ts 逐轮行用「dev判据」，不出现「七闸」",
        "dev判据=" in line_ts and "七闸" not in line_ts, line_ts.strip()[:90])
    sc = sm_ts.get("scorecard") or {}
    sc_txt = json.dumps(sc, ensure_ascii=False)
    chk("A ts 的 summary.scorecard 是 ts 口径（evaluator=ts / dev 窗）",
        sc.get("evaluator") == "ts" and sc.get("window") == "2023-01-01~2025-06-30",
        f"{sc.get('evaluator')} {sc.get('window')}")
    chk("A ts 的 scorecard 不含 xs 三闸（rank_ic/icir/2026-10-31）",
        "rank_ic" not in sc_txt and "icir" not in sc_txt and "2026-10-31" not in sc_txt)
    chk("A ts 的 scorecard 自述四门 + 墙钟/预算",
        set((sc.get("gates") or {})) == {"G1", "G2", "G3", "G4"}
        and sc.get("task_timeout_s") == loop.ts_task_timeout
        and sc.get("code_max_tokens") == R.CODE_MAX_TOKENS_TS)

    xs = R.RdLoop(None, out / "meta_xs", sel={}, llm=FakeLLM(), dry_run=True)
    xs.step = lambda: dict(canned)
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        sm_xs = xs.run_loops(1)
    line_xs = buf2.getvalue()
    chk("A xs 逐轮行仍是「七闸」（逐字冻结）",
        "七闸=" in line_xs and "dev判据" not in line_xs, line_xs.strip()[:90])
    scx = sm_xs.get("scorecard") or {}
    chk("A xs 的 scorecard 仍带三闸与 L1 窗（冻结）",
        "rank_ic" in (scx.get("gates") or {}) and scx.get("window") == f"{xs.l1_start}~{xs.l1_end}"
        and "evaluator" not in scx, str(scx.get("window")))


def f_gate_mixed(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """B（W12）：`ts-gate` 的混合账 —— 正常「淘汰」+ 一条 partial ⇒ partial **不计入**。"""
    run = out / "gate_mixed"
    run.mkdir(parents=True, exist_ok=True)
    gates = {"G1": False, "G2": True, "G3": False, "G4": False}
    recs = [
        {"factor": "factor_r1_h1_x.py", "verdict": "淘汰", "gates": gates,
         "TS_score": -1000.0, "TS_ann": -0.5},
        {"factor": "factor_r2_h1_y.py", "verdict": "partial", "partial": True,
         "reason": "no SOTA", "judge_verdict": "淘汰", "gates": gates,
         "TS_score": -1000.0, "TS_ann": -0.3},
    ]
    (run / "verdicts.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.cmd_ts_gate(types.SimpleNamespace(run=str(run)))
    txt = buf.getvalue()
    chk("B 混合账：ts-gate rc=0", rc == 0, f"rc={rc}")
    chk("B 混合账：因子数=2（两条账都读到了）", "TS 因子数=2" in txt, txt.splitlines()[0] if txt else "")
    chk("B 混合账：淘汰=1（只数正常 verdict）", "淘汰: 1" in txt)
    chk("B 混合账：候选=0 / 观察=0", "候选: 0" in txt and "观察: 0" in txt)
    chk("B 混合账：partial 不进计数，但行里看得到它",
        "partial" in txt and "淘汰: 2" not in txt)

    # 负例：**计数只认 verdict 字段**，不看 partial 标记 —— 若有人把 cmd_ts_gate 改成
    # 「跳过 partial 标记的记录」，这条就会红（partial=true 但 verdict=淘汰 必须计入）。
    recs2 = [dict(recs[0]), dict(recs[1], verdict="淘汰")]
    (run / "verdicts.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs2) + "\n", encoding="utf-8")
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        rc2 = cli.cmd_ts_gate(types.SimpleNamespace(run=str(run)))
    txt2 = buf2.getvalue()
    chk("B 负例：partial=true 但 verdict=淘汰 ⇒ 计入（计数只认 verdict）",
        rc2 == 0 and "淘汰: 2" in txt2, txt2.replace("\n", " ")[:120])


def g_feedback_iteration(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """C（W13）：反馈默认**迭代优先**，只有停滞/重复才要求换机制；parent 可解析、父本进 prompt。"""
    run = out / "fb"
    run.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(run, panel, pf, fake)
    f1 = run / "factor_r1_h1_a.py"
    write_factor(f1, GOOD_BODY, mech="机制甲")
    loop.ev.history = [
        {"round": 1, "sha": "a" * 64, "mechanism": "机制甲", "path": str(f1)},
        {"round": 2, "sha": "b" * 64, "mechanism": "机制乙", "path": str(f1)},
    ]
    hyp = R.Hypothesis(hypothesis="h", mechanism="机制乙")
    exp = R.Experiment(hypothesis=hyp, path=str(f1), ok=True, metric=0.1,
                       gates={"G1": False, "G3": False},
                       metrics={"TS_score": 0.1, "TS_ann": 0.02, "TS_net_ann": 0.01,
                                "TS_fund_ann": 0.0, "TS_pass_seg": 0, "TS_expectancy": 0.001,
                                "TS_trades": 10, "TS_mae_p95": 0.05, "TS_fee_drag": 0.1,
                                "TS_dd_ratio": 1.0, "gates": {"G1": False, "G3": False}})

    def fb_prompt(stall: int, dup_of: str = "") -> str:
        loop.trace.stall = stall
        exp.dup_of = dup_of
        loop.ev.feedback(loop, hyp, [exp])
        return fake.prompts[-1]

    # ① 第 2 轮（有上轮、stall<3、无重复）⇒ 迭代优先，**不**要求换机制
    p = fb_prompt(1)
    chk("C 第2轮默认：反馈写「迭代优先 / 沿上一轮或 SOTA 改」",
        "迭代优先" in p and "上一轮" in p and "SOTA" in p)
    chk("C 第2轮默认：反馈**不含**无条件「必须换机制」",
        "必须换机制" not in p and "必须换经济机制" not in p, p.splitlines()[0])
    chk("C 第2轮默认：明确了 parent 取值 last/sota/new",
        "`parent`" in p and "`last`" in p and "`sota`" in p and "`new`" in p)

    # ② 停滞 ≥3 轮 ⇒ 允许换新方向 + 必须换机制
    p2 = fb_prompt(3)
    chk("C stall>=3：反馈写「允许换新方向」", "允许换新方向" in p2)
    chk("C stall>=3：反馈写「必须换新机制」", "必须换新机制" in p2 and "连续 3 轮" in p2)

    # ③ 本轮与历史重复（dup_of）⇒ 必须换机制
    p3 = fb_prompt(1, dup_of="r1")
    chk("C 重复：反馈写「必须换新机制」+ 点名重复对象",
        "必须换新机制" in p3 and "重复" in p3 and "r1" in p3)

    # ④ 有 SOTA ⇒ 反馈带上 SOTA 的机制与源码（「沿 SOTA 改」才有依据）
    sota = R.Experiment(hypothesis=R.Hypothesis(hypothesis="s", mechanism="机制S"),
                        path=str(f1), ok=True, metric=0.2, code="MECHANISM='S'\n",
                        metrics={"TS_score": 0.2, "TS_ann": 0.05})
    loop.trace.sota = sota
    p4 = fb_prompt(1)
    chk("C 有 SOTA：反馈带 SOTA 段（机制名 + 源码）",
        "# SOTA（当前最优" in p4 and "机制S" in p4 and "MECHANISM='S'" in p4)
    loop.trace.sota = None

    # ⑤ parent=last 的解析与「父本代码进 prompt」
    fake2 = FakeLLM(parent="last")
    loop2 = mk_ts_loop(out / "fb2", panel, pf, fake2)
    hyp2 = loop2.propose()
    chk("C parent=last 被解析成 last", hyp2.parent == "last", hyp2.parent)
    loop2.trace.hist.append((hyp2, R.Experiment(
        hypothesis=hyp2, path=str(f1), code="MECHANISM='X'\n", ok=True), None))
    loop2.code(hyp2, R.Task(name="T1", mechanism="机制乙"), 1)
    chk("C parent=last ⇒ 写代码的 prompt 带「父本代码（last」",
        "父本代码（last" in fake2.prompts[-1])

    # ⑥ 模板与契约：迭代优先段 + 面板列 `$` 前缀（W12 踩坑）
    sc = TE.TsEvaluator().scenario_block(loop)
    chk("C 模板含「迭代优先」段", "迭代优先" in sc)
    chk("C 模板禁止裸列名（`$` 前缀）", "`$` 前缀" in sc and "KeyError" in sc)
    chk("C 契约禁止裸列名", "`$` 前缀" in TE.TsEvaluator().contract(loop))


def g_best_and_history(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W15：F1「上轮」基准 / F2 best 规则与同轮读数进 trace / C `TS_min_perm` 白名单。

    每条断言都对着一个**具体行为**，把修复退回去立刻 FAIL（见 W15 报告 §D 的变异表）。
    """
    run = out / "w15"
    run.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(run, panel, pf, fake)

    def mk_exp(tag: str, mech: str, net, ann, seg: int = 0, trades=10, mae=0.05) -> R.Experiment:
        src = f"MECHANISM = {mech!r}\nHYPOTHESIS = {mech!r}\n"
        p = run / f"factor_{tag}.py"
        p.write_text(src, encoding="utf-8")
        return R.Experiment(
            hypothesis=R.Hypothesis(hypothesis="h", mechanism=mech),
            tasks=[R.Task(name=tag, mechanism=mech)], path=str(p), ok=True,
            metric=-1000.0, code=src, gates={"G1": False, "G3": False},
            metrics={"TS_score": -1000.0, "TS_net_ann": net, "TS_ann": ann,
                     "TS_fund_ann": 0.0, "TS_pass_seg": seg, "TS_expectancy": -0.001,
                     "TS_trades": trades, "TS_mae_p95": mae, "TS_fee_drag": 0.5,
                     "TS_dd_ratio": 0.96, "TS_blowups": 0.0,
                     "gates": {"G1": False, "G3": False}})

    # ---- B2：metric 全 −1000 时 best 不能恒取第一个 ----
    a1 = mk_exp("a1", "甲", -0.90, -0.95)
    a2 = mk_exp("a2", "乙", +2.11, +1.97)     # 只有它读数是正的（W12 R1 那个因子的缩影）
    a3 = mk_exp("a3", "丙", -0.37, -0.75)
    chosen = TE.pick_best_exps([a1, a2, a3])
    chk("W15-B2 metric 全 −1000 ⇒ 不再恒取第一个（选 net_ann 最高的）",
        chosen is a2, getattr(chosen.hypothesis, "mechanism", "?"))
    chk("W15-B2 负例：同一组用旧规则会选第一个（证明断言有区分力）",
        max([a1, a2, a3], key=lambda e: e.metric) is a1)

    empty = mk_exp("e0", "空", 0.0, 0.0, trades=0)   # 0 成交：net=0.0 会「赢过」所有亏损因子
    chk("W15-B2 空因子（0 成交、net=0）垫底 ⇒ 不把「什么都不做」评为最优",
        TE.pick_best_exps([empty, a1]) is a1)

    # ---- A1：feedback 的「上轮」= 上一轮 best（不是 history[-2] 的本轮兄弟） ----
    # 🔴 夹具必须是**真实形态**：2 轮 × 每轮 3 个因子 = 6 条。
    # W15 第一版只放 3 条（1/1/1），那时 `history[-2]` 恰好落在上一轮 best 上 ⇒ 旧实现
    # 也能通过，变异**假绿**。现在 R2 也有 3 条：`history[-2]` = 戊(5×64)（本轮 h2），
    # 而正确答案是 R1 里 net_ann 最高的 乙(2×64) —— 两者不同，退回旧实现必红。
    def _h(rd: int, n: int, mech: str, net: float, path: str) -> dict:
        return {"round": rd, "sha": str(n) * 64, "mechanism": mech, "path": path,
                "ok": True, "metric": -1000.0,
                "metrics": {"TS_net_ann": net, "TS_trades": 10,
                            "gates": {"G1": False, "G3": False}}}

    loop.ev.history = [
        _h(1, 1, "甲", -0.90, a1.path),
        _h(1, 2, "乙", 2.11, a2.path),      # ← 上一轮 best（唯一正的）
        _h(1, 3, "丙", -0.37, a3.path),
        _h(2, 4, "丁", -0.95, a1.path),
        _h(2, 5, "戊", -0.75, a3.path),     # ← `history[-2]` 会落到这里（本轮 h2）
        _h(2, 6, "己", -0.60, a3.path),
    ]
    loop.loop_no = 2                                  # feedback 时 loop_no = 当前轮
    hyp = R.Hypothesis(hypothesis="h", mechanism="己")
    loop.ev.feedback(loop, hyp, [a3])
    p = fake.prompts[-1]
    chk("W15-A1 「上轮」贴的是**上一轮 best**（乙，2×64）",
        ("2" * 16) in p and "乙" in p, p.splitlines()[0] if p else "")
    chk("W15-A1 「上轮」**不是** history[-2] 的本轮兄弟（戊，5×64）",
        ("5" * 16) not in p)
    chk("W15-A1 「上轮」也不是上一轮的非 best（甲 1×64 / 丙 3×64）",
        ("1" * 16) not in p and ("3" * 16) not in p)
    chk("W15-A1 上轮读数一并给出（评价器能算「本轮改进了多少」）",
        "上轮读数" in p and "2.11" in p)

    # ---- A2：首轮显式为空、不报错 ----
    loop.loop_no = 1
    loop.ev.history = [{"round": 1, "sha": "9" * 64, "mechanism": "甲", "path": a1.path,
                        "ok": True, "metric": -1000.0, "metrics": {"TS_net_ann": -0.9}}]
    loop.ev.feedback(loop, hyp, [a3])
    chk("W15-A2 首轮无上轮：显式写「首轮，无上轮」且不抛异常",
        "首轮，无上轮" in fake.prompts[-1])

    # ---- B1：同轮全部因子的读数进 trace 渲染 ----
    a2.group = [a1, a2, a3]
    txt = R._exp_text(a2)
    chk("W15-B1 trace 里同轮 3 个因子都列出", txt.count("排序指标") >= 3,
        f"count={txt.count('排序指标')}")
    chk("W15-B1 三个因子的 net_ann 数值串全部命中",
        "-0.9" in txt and "2.11" in txt and "-0.37" in txt)
    chk("W15-B1 关键读数齐（fund/pass/fee/dd/mae/blowups）",
        all(k in txt for k in ("TS_fund_ann", "TS_pass_seg", "TS_fee_drag",
                               "TS_dd_ratio", "TS_mae_p95", "TS_blowups")))

    # xs 侧负例：同一段渲染不能给 xs 加 TS 行（否则 xs prompt 就变了，冻结契约破）
    xexp = R.Experiment(hypothesis=R.Hypothesis(hypothesis="x", mechanism="x"),
                        tasks=[R.Task(name="x1", mechanism="x")], path=a1.path,
                        ok=True, metric=0.1, metrics={"rank_ic": 0.02, "icir": 0.5})
    xexp.group = [xexp]
    xtxt = R._exp_text(xexp)
    chk("W15-B1 负例：xs 口径的 group 渲染**不出现** TS_ 读数（xs prompt 逐字不变）",
        "TS_net_ann" not in xtxt and "rank_ic" in xtxt)

    # ---- F2 接线：step() 在 ts 赛道真的把 group 挂上、并按新规则选 best ----
    loop2 = mk_ts_loop(out / "w15step", panel, pf, FakeLLM(n_tasks=1))
    h2 = R.Hypothesis(hypothesis="h", mechanism="甲")
    e_low = mk_exp("s1", "甲", -0.90, -0.95)
    e_high = mk_exp("s2", "乙", +1.23, +1.10)
    loop2.propose = lambda: h2
    loop2.plan = lambda _h: [R.Task(name="s1", mechanism="甲")]
    loop2._code_and_run = lambda _h, _t: [e_low, e_high]
    loop2.feedback = lambda _h, _e: R.Feedback()
    loop2.step()
    _hh, _best, _fb = loop2.trace.hist[-1]
    chk("W15-F2 step() 把同轮全部因子挂到 best.group（下一轮才看得到）",
        len(_best.group) == 2, str(len(_best.group)))
    chk("W15-F2 step() 的 best 按新规则（net 高的那个），不是列表第一个",
        _best is e_high)

    # ---- C：白名单 ----
    chk("W15-C metrics 白名单含 TS_min_perm（过段 6 条件才可复算）",
        "TS_min_perm" in TE.TS_MET_KEYS)
    chk("W15-C BEST_RULE 有明确文案（报告里要对齐）",
        "0 成交垫底" in TE.BEST_RULE and "pass_seg" in TE.BEST_RULE)


def h_stall(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W17：stall 口径 —— 无 SOTA 阶段「本轮更好」也算没停滞；xs 不变、四门不动。"""
    from evaluator import XsEvaluator

    def mk(tag: str, net: float, ann: float) -> R.Experiment:
        p = out / "w17" / f"factor_{tag}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"MECHANISM = {tag!r}\n", encoding="utf-8")
        return R.Experiment(hypothesis=R.Hypothesis(hypothesis="h", mechanism=tag),
                            tasks=[R.Task(name=tag, mechanism=tag)], path=str(p),
                            ok=True, metric=-1000.0, code="",
                            gates={"G1": False, "G3": False},
                            metrics={"TS_score": -1000.0, "TS_net_ann": net, "TS_ann": ann,
                                     "TS_trades": 10, "TS_pass_seg": 0, "TS_mae_p95": 0.05,
                                     "TS_fee_drag": 0.5, "TS_dd_ratio": 0.96,
                                     "TS_blowups": 0.0,
                                     "gates": {"G1": False, "G3": False}})

    loop = mk_ts_loop(out / "w17", panel, pf, FakeLLM())
    hyp = R.Hypothesis(hypothesis="h", mechanism="甲")
    cur: dict = {"exps": []}
    loop.propose = lambda: hyp
    loop.plan = lambda _h: [R.Task(name="t", mechanism="甲")]
    loop._code_and_run = lambda _h, _t: cur["exps"]
    loop.feedback = lambda _h, _e: R.Feedback()          # decision=False（无 SOTA）

    cur["exps"] = [mk("s1", -0.90, -0.95)]
    loop.step()
    chk("W17-B3 首轮无历史 ⇒ 不算改善，stall=1", loop.trace.stall == 1, str(loop.trace.stall))

    cur["exps"] = [mk("s2", -0.95, -0.96)]
    loop.step()
    chk("W17-B3 本轮更差 ⇒ stall 递增到 2", loop.trace.stall == 2, str(loop.trace.stall))

    cur["exps"] = [mk("s3", -0.50, -0.60)]
    loop.step()
    chk("W17-B3 无 SOTA 但本轮更好 ⇒ stall 归零（新口径）",
        loop.trace.stall == 0, str(loop.trace.stall))

    cur["exps"] = [mk("s4", -0.99, -0.99)]
    loop.feedback = lambda _h, _e: R.Feedback(decision=True)
    loop.step()
    chk("W17-B3 刷新 SOTA（decision=True）仍归零（原行为不变）",
        loop.trace.stall == 0, str(loop.trace.stall))

    chk("W17-B3 xs evaluator 没有 is_improvement/best_key ⇒ xs 的 stall 只认 decision",
        not hasattr(XsEvaluator, "is_improvement") and not hasattr(XsEvaluator, "best_key"))
    chk("W17-B3 ts 有 is_improvement 且是 classmethod",
        hasattr(TE.TsEvaluator, "is_improvement") and callable(TE.TsEvaluator.is_improvement))
    # 四门常量一字不动（本单不许碰）
    chk("W17-B3 四门常量未变（MAE/FEE/DD/PERM/LEV/MAX_HOLD）",
        (T.MAE_GATE, T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE, T.LEV, T.MAX_HOLD)
        == (0.10, 0.30, 1.6, 90.0, 2.0, 10))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    T.PERM_N = 3                     # 测试降置换次数（两侧同口径，只影响耗时）
    panel = synth_panel()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        pf = root / "panel.parquet"
        panel.to_parquet(pf)
        for fn in (lambda o: d1_d2_d7_d9_d10_d11(o, panel, pf),
                   lambda o: d8_d11_empty(o, panel, pf),
                   lambda o: d3_and_defaults(o, panel, pf),
                   lambda o: d4_timeout(o, panel, pf),
                   lambda o: d5_partial(o, panel, pf),
                   lambda o: d6_cache(o, panel, pf),
                   lambda o: d12_state(o, panel, pf),
                   lambda o: e_meta_and_prompts(o, panel, pf),
                   lambda o: f_gate_mixed(o, panel, pf),
                   lambda o: g_feedback_iteration(o, panel, pf),
                   lambda o: g_best_and_history(o, panel, pf),
                   lambda o: h_stall(o, panel, pf)):
            fn(root)
    print()
    if FAILS:
        print(f"RESULT: FAILED  ({len(FAILS)} 条)  {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
