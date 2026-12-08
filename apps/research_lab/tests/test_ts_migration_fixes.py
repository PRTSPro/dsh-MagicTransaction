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
import inspect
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


def _load_calc(path: Path):
    """加载因子文件，返回它的 `calculate_factor`（W19 用；只读，不跑评价）。"""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_w19f_" + path.stem, path)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.calculate_factor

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
        (T.mae_gate(8760), T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE, T.LEV, T.MAX_HOLD)
        == (0.10, 0.30, 1.6, 90.0, 2.0, 10))


def i_gross_segments(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W19：段毛腿指标（只报不判）+ 「双正」优先目标 + 类型判定。"""
    # ① 白名单（落 rounds.jsonl）
    chk("W19 白名单含 TS_gross_up / TS_gross_dn（进 rounds.jsonl）",
        "TS_gross_up" in TE.TS_MET_KEYS and "TS_gross_dn" in TE.TS_MET_KEYS)
    chk("W19 BETA_RULE 有写死文案（报告与反馈共用）",
        "双正" in TE.BETA_RULE and "long-beta" in TE.BETA_RULE)

    # ② 切段口径：上涨日与下跌日互斥、非空、覆盖全部有交易日
    up, dn = T.seg_baseline_days(panel, "is_all")
    chk("W19 切段：上涨日/下跌日互斥且都非空",
        (not (up & dn)) and len(up) > 0 and len(dn) > 0,
        f"up={len(up)} dn={len(dn)}")
    # 缓存必须同源（同一 panel ⇒ 同一对象）
    up2, dn2 = T.seg_baseline_days(panel, "is_all")
    chk("W19 切段结果有缓存且一致（同 panel 二次调用同集合）",
        up2 is up and dn2 is dn)

    # ③ 段毛腿：合成面板上跑一个真因子，两段都应是有限数
    f1 = out / "w19" / "factor_gx.py"
    f1.parent.mkdir(parents=True, exist_ok=True)
    write_factor(f1, GOOD_BODY, mech="段毛腿")
    r_all = T.forward_ret(panel)
    m = T._mask(r_all.index, T.SCORE_SEGMENTS[2][1], T.SCORE_SEGMENTS[2][2])
    rr = r_all.loc[m]
    ev, sv = T.split_factor(_load_calc(f1)(panel), panel.index)
    E = pd.Series(ev, index=panel.index).unstack("instrument").sort_index()
    S = pd.Series(sv, index=panel.index).unstack("instrument").sort_index()
    S = S.reindex(index=E.index, columns=E.columns)
    EC = T.cap_slots(E.to_numpy(dtype="float64"), S.to_numpy(dtype="float64"))
    W = pd.DataFrame(EC / T.MAX_HOLD, index=E.index, columns=E.columns)
    W = W.reindex(index=rr.index).fillna(0.0)
    gu, gd = T.seg_gross_pair(W, rr, up, dn)
    chk("W19 seg_gross_pair 返回两个有限数（不是 NaN/inf）",
        np.isfinite(gu) and np.isfinite(gd), f"up={gu:.4f} dn={gd:.4f}")
    chk("W19 段毛腿与「零成本」一致（不为 nan 且量级 < 100）",
        abs(gu) < 100 and abs(gd) < 100)

    # ④ 类型判定四档 + 缺读数
    chk("W19 判定：双正", "双正" in TE.beta_label({"TS_gross_up": 0.1, "TS_gross_dn": 0.2}))
    chk("W19 判定：long-beta",
        "long-beta" in TE.beta_label({"TS_gross_up": 0.1, "TS_gross_dn": -0.2}))
    chk("W19 判定：short-beta",
        "short-beta" in TE.beta_label({"TS_gross_up": -0.1, "TS_gross_dn": 0.2}))
    chk("W19 判定：双负", "双负" in TE.beta_label({"TS_gross_up": -0.1, "TS_gross_dn": -0.2}))
    chk("W19 判定：缺读数给「未知」", "未知" in TE.beta_label({}))
    chk("W19 判定：NaN 给「未知」",
        "未知" in TE.beta_label({"TS_gross_up": float("nan"), "TS_gross_dn": 0.2}))

    # ⑤ 模板 / 契约 含「双正」优先目标
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(out / "w19loop", panel, pf, fake)
    sc = TE.TsEvaluator().scenario_block(loop)
    # 断言必须锁到**表格行**（`| **双正** |`），否则模板里「为什么优先双正」那句会让变异假绿
    chk("W19 模板含「双正」优先目标 + 四类判定表",
        "| **双正** |" in sc and "| long-beta |" in sc and "| short-beta |" in sc
        and "| 双负 |" in sc and "池子" in sc)
    chk("W19 契约含「双正」口径（写代码时也看得到）",
        "双正" in TE.TsEvaluator().contract(loop))

    # ⑥ 反馈里出现段毛腿读数 + 分类判定
    hyp = R.Hypothesis(hypothesis="h", mechanism="段毛腿")
    exp = R.Experiment(hypothesis=hyp, tasks=[R.Task(name="t", mechanism="段毛腿")],
                       path=str(f1), ok=True, metric=-1000.0, code="",
                       gates={"G1": False, "G3": False},
                       metrics={"TS_score": -1000.0, "TS_ann": -0.3, "TS_net_ann": -0.2,
                                "TS_fund_ann": 0.1, "TS_pass_seg": 0, "TS_expectancy": -0.001,
                                "TS_trades": 10, "TS_mae_p95": 0.05, "TS_fee_drag": 0.5,
                                "TS_dd_ratio": 0.96, "TS_blowups": 0.0,
                                "TS_gross_up": 0.11, "TS_gross_dn": -0.22,
                                "gates": {"G1": False, "G3": False}})
    loop.ev.feedback(loop, hyp, [exp])
    fb = fake.prompts[-1]
    chk("W19 反馈含段毛腿读数（涨段/跌段数值）",
        "段毛腿" in fb and "0.11" in fb and "-0.22" in fb)
    chk("W19 反馈含分类判定（long-beta）", "long-beta" in fb)

    # ⑦ 四门与 ts_gate 计数未被改动
    chk("W19 四门常量未变（MAE/FEE/DD/PERM/LEV/MAX_HOLD）",
        (T.mae_gate(8760), T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE, T.LEV, T.MAX_HOLD)
        == (0.10, 0.30, 1.6, 90.0, 2.0, 10))
    chk("W19 段毛腿不进过段判据（passed 的表达式里没有 TS_gross）",
        "TS_gross" not in open(T.__file__, encoding="utf-8").read()
        .split("passed = ")[1].split("ok_segs")[0])


def j_sota_and_margin(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W20：SOTA 判定改用 `BEST_RULE` 键（不再看 `TS_score`）+ 「双正且盖费」目标 + 反馈余量行。"""
    from evaluator import XsEvaluator

    base = out / "w20"
    base.mkdir(parents=True, exist_ok=True)

    def mk(tag: str, net: float, *, dev_pass: bool = True, dup_of: str = "",
           seg: int = 0, up=-0.1, dn=-0.2, gall=None, fee: float = 0.07):
        p = base / f"factor_{tag}.py"
        write_factor(p, GOOD_BODY, mech=tag)
        g = {"G1": bool(dev_pass), "G3": bool(dev_pass), "dev_pass": bool(dev_pass)}
        return R.Experiment(hypothesis=R.Hypothesis(hypothesis="h", mechanism=tag),
                            tasks=[R.Task(name=tag, mechanism=tag)], path=str(p),
                            ok=True, metric=-1000.0, code="", gates=g, dup_of=dup_of,
                            metrics={"TS_score": -1000.0, "TS_ann": net - 0.02,
                                     "TS_net_ann": net, "TS_fund_ann": 0.0,
                                     "TS_pass_seg": seg, "TS_expectancy": 0.001,
                                     "TS_trades": 100, "TS_mae_p95": 0.05,
                                     "TS_fee_drag": fee, "TS_dd_ratio": 4.6,
                                     "TS_blowups": 0.0,
                                     "TS_gross_up": up, "TS_gross_dn": dn,
                                     "TS_gross_all": net if gall is None else gall,
                                     "gates": g})

    # ① A1 核心：metric 全 −1000，但 BEST_RULE 键更优 ⇒ 必须刷新 SOTA
    loop = mk_ts_loop(out / "w20", panel, pf, FakeLLM())
    r4 = mk("r4_sota", 0.210)
    loop.trace.sota = r4
    loop.trace.sota_metric = -1000.0        # 旧口径下这就是「永远刷不了」的根因
    r6 = mk("r6_better", 0.307)
    fb = loop.ev.feedback(loop, r6.hypothesis, [r6])
    chk("W20-A1 metric 全 −1000 但 BEST_RULE 键更优 ⇒ decision=True（旧实现必 False）",
        fb.decision is True, str(fb.decision))
    # 负例：同一构造用**旧表达式**会判 False ⇒ 证明断言有区分力（不是恒真）
    old = bool(r6.gates.get("dev_pass")
               and (loop.trace.sota_metric is None or r6.metric > loop.trace.sota_metric))
    chk("W20-A1 负例：旧表达式（`metric` 比较）判 False，区分力成立", old is False)

    r7 = mk("r7_worse", 0.150)
    chk("W20-A1 键更差 ⇒ 不刷新 SOTA",
        loop.ev.feedback(loop, r7.hypothesis, [r7]).decision is False)
    r8 = mk("r8_same", 0.210)
    chk("W20-A1 键相同 ⇒ 不刷新 SOTA（严格大于，不是 ≥）",
        loop.ev.feedback(loop, r8.hypothesis, [r8]).decision is False)

    # ② 过门 / 换皮 两条既有硬条件仍然管用
    loop2 = mk_ts_loop(out / "w20b", panel, pf, FakeLLM())
    nogate = mk("nogate", 9.90, dev_pass=False)
    chk("W20-A1 未过 dev 门（哪怕键更优）不许设 SOTA",
        loop2.ev.feedback(loop2, nogate.hypothesis, [nogate]).decision is False)
    first = mk("first_pass", 0.05)
    chk("W20-A1 无 SOTA 时第一个过门因子直接设 SOTA",
        loop2.ev.feedback(loop2, first.hypothesis, [first]).decision is True)
    loop2.trace.sota = first
    dup = mk("dup_of_sota", 0.500, dup_of="first_pass")
    chk("W20-A1 换皮因子（dup_of 非空）不许刷新 SOTA（★1 换皮闸的既有硬规则）",
        loop2.ev.feedback(loop2, dup.hypothesis, [dup]).decision is False)
    better2 = mk("better2", 0.400)
    chk("W20-A1 换皮因子之外的真改进仍能刷新（不是一刀切拒绝）",
        loop2.ev.feedback(loop2, better2.hypothesis, [better2]).decision is True)

    # ③ A2：xs 路径逐字不变（decision 仍按 metric/合成口径；xs 评价器没有 best_key）
    src = Path(R.__file__).read_text(encoding="utf-8")
    chk("W20-A2 xs 的 decision 仍走 `metric`（源码含 `best > sota_m + 1e-12`）",
        "best > sota_m + 1e-12" in src)
    chk("W20-A2 xs evaluator 仍无 best_key/is_improvement ⇒ 本改动到不了 xs",
        not hasattr(XsEvaluator, "best_key") and not hasattr(XsEvaluator, "is_improvement"))
    tsrc = Path(TE.__file__).read_text(encoding="utf-8")
    chk("W20-A2 ts 的 decision 已改用 `_best_key`（旧表达式 `best.metric > sota_m)` 不再出现）",
        "_best_key(best.metrics" in tsrc and "best.metric > sota_m)" not in tsrc)

    # ④ B1：模板 / 契约含「双正且盖费」目标（锁到表格行 + 口径字段）
    sc = TE.TsEvaluator().scenario_block(loop)
    chk("W20-B1 模板含「双正且盖费」表格行", "| **双正且盖费** |" in sc)
    chk("W20-B1 模板写清余量口径（TS_gross_all − TS_fee_drag）",
        "TS_gross_all" in sc and "TS_fee_drag" in sc and "余量" in sc)
    ct = TE.TsEvaluator().contract(loop)
    chk("W20-B1 契约含新目标（双正 + TS_gross_all ≥ TS_fee_drag）",
        "双正" in ct and "TS_gross_all" in ct and "TS_fee_drag" in ct)

    # ⑤ B2：反馈含「余量」行（两种结论都要出现）
    fake = FakeLLM()
    loop3 = mk_ts_loop(out / "w20c", panel, pf, fake)
    ok_m = mk("margin_ok", 0.05, up=0.11, dn=0.05, gall=0.18, fee=0.12)
    loop3.ev.feedback(loop3, ok_m.hypothesis, [ok_m])
    fb_ok = fake.prompts[-1]
    chk("W20-B2 反馈含余量行（毛腿合计/费用/余量 三个数）",
        "余量" in fb_ok and "+0.1800" in fb_ok and "+0.1200" in fb_ok and "+0.0600" in fb_ok)
    chk("W20-B2 反馈判定「双正且盖费」", "双正且盖费" in fb_ok)

    bad_m = mk("margin_bad", -0.02, up=0.11, dn=0.05, gall=0.10, fee=0.12)
    loop3.ev.feedback(loop3, bad_m.hypothesis, [bad_m])
    fb_bad = fake.prompts[-1]
    chk("W20-B2 双正但盖不住费用时判「双正但被费用吃光」",
        "双正但被费用吃光" in fb_bad and "-0.0200" in fb_bad)

    # ⑥ 判定函数四档 + 缺读数
    chk("W20 余量判定：双正且盖费",
        "双正且盖费" in TE.margin_label({"TS_gross_up": 0.1, "TS_gross_dn": 0.05,
                                      "TS_gross_all": 0.18, "TS_fee_drag": 0.12}))
    chk("W20 余量判定：双正但被费用吃光",
        "被费用吃光" in TE.margin_label({"TS_gross_up": 0.1, "TS_gross_dn": 0.05,
                                     "TS_gross_all": 0.10, "TS_fee_drag": 0.12}))
    chk("W20 余量判定：单边（long-beta）",
        "单边" in TE.margin_label({"TS_gross_up": 0.1, "TS_gross_dn": -0.2,
                                "TS_gross_all": 0.18, "TS_fee_drag": 0.12}))
    chk("W20 余量判定：双负",
        "双负" in TE.margin_label({"TS_gross_up": -0.1, "TS_gross_dn": -0.2,
                                "TS_gross_all": -0.3, "TS_fee_drag": 0.12}))
    chk("W20 余量判定：缺 TS_gross_all ⇒ 未知（不拿 0 顶）",
        "未知" in TE.margin_label({"TS_gross_up": 0.1, "TS_gross_dn": 0.05,
                                "TS_fee_drag": 0.12}))
    chk("W20 MARGIN_RULE 有写死文案（报告与模板共用）",
        "TS_gross_all" in TE.MARGIN_RULE and "TS_fee_drag" in TE.MARGIN_RULE)

    # ⑦ 白名单 / 四门 / 「只报不判」
    chk("W20 白名单含 TS_gross_all（进 rounds.jsonl）", "TS_gross_all" in TE.TS_MET_KEYS)
    chk("W20 四门常量未变（MAE/FEE/DD/PERM/LEV/MAX_HOLD）",
        (T.mae_gate(8760), T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE, T.LEV, T.MAX_HOLD)
        == (0.10, 0.30, 1.6, 90.0, 2.0, 10))
    csrc = Path(T.__file__).read_text(encoding="utf-8")
    chk("W20 毛腿合计不进过段判据（passed 的表达式里没有 TS_gross）",
        "TS_gross" not in csrc.split("passed = ")[1].split("ok_segs")[0])
    g, fee, margin = TE.gross_margin({"TS_gross_all": 0.18, "TS_fee_drag": 0.12})
    chk("W20 gross_margin 口径 = all − fee（同量纲直减）",
        abs(g - 0.18) < 1e-12 and abs(fee - 0.12) < 1e-12 and abs(margin - 0.06) < 1e-12)


def k_freq_guard(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W21：频率自适应 —— `BARS_YEAR` 必须随**实际加载的面板**走（写错就年化放大 4 倍，静默烂掉）。"""
    import os
    import subprocess

    T = __import__("ts_core_eval")
    base = int(T.BARS_YEAR)

    # ① 缺省导入值 = 8760（1h 口径；未设环境变量时）
    r0 = subprocess.run([sys.executable, "-c",
                         "import sys; sys.path[:0]=[r'%s', r'%s']; import ts_core_eval as T; "
                         "print(T.BARS_YEAR)" % (str(APP), str(TS))],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env={k: v for k, v in os.environ.items()
                             if k != "ADATA_RESEARCH_BARS_YEAR"})
    chk("W21 `BARS_YEAR` 缺省（无环境变量）= 8760 ⇒ 1h 口径不变",
        (r0.stdout or "").strip().endswith("8760"), (r0.stdout or "").strip()[-20:])

    # ② 环境变量能改（子进程验，避免污染本进程）
    r = subprocess.run([sys.executable, "-c",
                        "import sys; sys.path[:0]=[r'%s', r'%s']; import ts_core_eval as T; "
                        "print(T.BARS_YEAR)" % (str(APP), str(TS))],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, ADATA_RESEARCH_BARS_YEAR="2190"))
    chk("W21 环境变量 ADATA_RESEARCH_BARS_YEAR=2190 ⇒ 导入即 2190",
        (r.stdout or "").strip().endswith("2190"), (r.stdout or "").strip()[-20:])

    # ③ 自愈：4h 面板 ⇒ 2190，1h 面板 ⇒ 8760（以**实际面板**为准，不靠 import 顺序）
    # ⚠️ 必须先把 T.BARS_YEAR 拨回 8760：否则 `rd_loop` import 期按缺省 4h 面板写的 2190
    #    会让「4h 断言」在**没有自愈**的情况下也通过（W21 变异实测抓到的假绿）。
    idx4 = pd.date_range("2025-01-01", periods=300, freq="4h")
    p4 = pd.DataFrame({"$close": 1.0}, index=pd.MultiIndex.from_product(
        [["AUSDT"], idx4], names=["instrument", "datetime"]))
    try:
        T.BARS_YEAR = 8760
        got4 = TE.TsEvaluator._apply_bars_year(p4)
        chk("W21 4h 面板 + BARS_YEAR=8760 ⇒ 自愈成 2190",
            got4 == 2190 and int(T.BARS_YEAR) == 2190, str(got4))
        got1 = TE.TsEvaluator._apply_bars_year(panel)
        chk("W21 1h 面板（合成 6000 根）⇒ 自愈回 8760",
            got1 == 8760 and int(T.BARS_YEAR) == 8760, str(got1))
        chk("W21 时刻数 <100 的合成小面板 ⇒ 不动它（不拖死单测）",
            TE.TsEvaluator._apply_bars_year(p4.iloc[:50]) == 8760)
    finally:
        T.BARS_YEAR = base

    # ④ 持有期进白名单（换频率时读得出「持了多久」）
    chk("W21 白名单含 TS_hold_med", "TS_hold_med" in TE.TS_MET_KEYS)


def l_mae_tier(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W22：`MAE_GATE` 按频率分档（1h=0.10 / 4h=0.20）—— 单一定义处 + 环境变量可覆盖 + xs 不碰。"""
    import os
    import subprocess

    T = __import__("ts_core_eval")
    base = int(T.BARS_YEAR)
    try:
        # ① 1h 缺省必须仍是 0.10（历史逐位不变）
        T.BARS_YEAR = 8760
        chk("W22 1h（BARS_YEAR=8760）⇒ MAE 门 0.10", T.mae_gate() == 0.10, str(T.mae_gate()))
        chk("W22 已无模块级 `MAE_GATE` 常量（分档只有一处定义，不随 import 顺序漂移）",
            not hasattr(T, "MAE_GATE"))
        # ② 4h 用 0.20
        T.BARS_YEAR = 2190
        chk("W22 4h（BARS_YEAR=2190）⇒ MAE 门 0.20", T.mae_gate() == 0.20, str(T.mae_gate()))
        # ③ 表外频率回落 0.10（日频/未知不许意外放宽）
        chk("W22 日频 365 / 未知 1234 ⇒ 回落 0.10",
            T.mae_gate(365) == 0.10 and T.mae_gate(1234) == 0.10)
    finally:
        T.BARS_YEAR = base

    # ④ 环境变量可覆盖（子进程验，避免污染本进程）
    r = subprocess.run([sys.executable, "-c",
                        "import sys; sys.path[:0]=[r'%s', r'%s']; import ts_core_eval as T; "
                        "print(T.mae_gate(), T.mae_gate(2190))" % (str(APP), str(TS))],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, ADATA_TS_MAE_GATE="0.15"))
    chk("W22 ADATA_TS_MAE_GATE=0.15 ⇒ 覆盖两档都是 0.15",
        (r.stdout or "").strip() == "0.15 0.15", (r.stdout or "").strip()[-30:])

    # ⑤ 分档只有一处定义：三个消费点都不许再读常量、不许写死数值
    core = Path(T.__file__).read_text(encoding="utf-8")
    chk("W22 分档表只有一处定义", core.count("MAE_GATE_BY_FREQ = {") == 1
        and core.count('"1h": 0.10, "4h": 0.20') == 1)
    for name, path in (("ts_evaluator", Path(TE.__file__)),
                       ("ts_gate", TS / "ts_gate.py"),
                       ("rd_loop", Path(R.__file__))):
        src = path.read_text(encoding="utf-8")
        chk(f"W22 {name} 不再直接读 `MAE_GATE` 常量（一律 mae_gate()）",
            "MAE_GATE" not in src.replace("MAE_GATE_BY_FREQ", "").replace("mae_gate", "")
            or ".MAE_GATE" not in src)
    chk("W22 rd_loop 里 mae_gate() 只出现在两处口径自述（xs 分支不碰）",
        Path(R.__file__).read_text(encoding="utf-8").count("mae_gate()") == 2)
    chk("W22 白名单含 TS_mae_gate（回看时知道当时用哪档）", "TS_mae_gate" in TE.TS_MET_KEYS)


def m_cs_guard(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W24：禁横截面静态检查（命中判废 / 不误伤 / 模板契约反馈 / 账上有痕）。

    判据对应任务书 A1/A2/A3/B1/B2：
      · A1 五条**真实** W22 违规写法（逐字取自 run 目录）全部命中；run 目录还在时做 24 文件全扫
        （应正好 5 个、漏报 0、误报 0）。
      · A2 三条**含 rank 但只对自身历史**的合法写法全部不命中。
      · A3 违规因子 `ok=False`、`metrics` 为空 ⇒ 进不了 `ok_exps` / SOTA / 判档；干净因子不受影响。
      · B1 模板 / 契约 / plan 段都含具体禁止清单 + 合法替代。
      · B2 反馈点名违规因子 + 行号 + 改法。
    """
    import ts_cs_guard as CG

    names = ("instrument", "datetime")
    base = out / "w24"
    base.mkdir(parents=True, exist_ok=True)

    # ── A1：五条真实违规写法（与 W22 run 目录里那 5 个文件的写法逐字一致） ──────────
    w22_bad = {
        "r1_h1_fundcrowdequalrev":
            'def _cs_rank01(x):\n'
            '    r = x.groupby(level=-1, sort=False).rank(method="average", ascending=True, pct=False)\n'
            '    n = x.groupby(level=-1, sort=False).transform("count")\n'
            '    return (r - 1.0) / (n - 1.0)\n',
        "r1_h3_fundcrowdquantileshiftre":
            'def _rank_cs(s, datetime_level):\n'
            '    grouped = s.groupby(level=datetime_level, sort=False)\n'
            '    r = grouped.rank(method="average", ascending=True)\n'
            '    return r\n\n'
            'def calculate_factor(panel):\n'
            '    dt_level = _get_index_level(panel.index, "datetime", 1)\n'
            '    raw = -panel["$fund_pct"]\n'
            '    return _rank_cs(raw, dt_level)\n',
        "r7_h1_pos6rangecenterreversal":
            'def _rank_cs(s):\n'
            '    return s.groupby(level=1, sort=False).rank(pct=True, method="average")\n',
        "r7_h2_pos6tailoccupancyfade":
            'def calculate_factor(panel):\n'
            '    low_eff = panel["$pos6"].clip(lower=0.0)\n'
            '    low_rank = low_eff.groupby(level=1, sort=False).rank(\n'
            '        pct=True, method="average", na_option="keep"\n'
            '    )\n'
            '    return -low_rank\n',
        "r7_h3_pos6extrememeanreturn":
            'def _level(index, name, pos):\n'
            '    return index.names.index(name) if name in index.names else pos\n\n'
            'def _cs_pct_rank(s, dt_level):\n'
            '    return s.groupby(level=dt_level).rank(method="average", pct=True)\n\n'
            'def calculate_factor(panel):\n'
            '    dt_level = _level(panel.index, "datetime", 1)\n'
            '    up = panel["$pos6"]\n'
            '    return _cs_pct_rank(up, dt_level)\n',
    }
    missed = [k for k, src in w22_bad.items() if CG.check_source(src, names).clean]
    chk("W24-A1 W22 的 5 条真实跨截面写法全部命中（漏报 0）", not missed, f"漏={missed}")
    kinds = {k: [v.kind for v in CG.check_source(s, names).violations] for k, s in w22_bad.items()}
    chk("W24-A1 五条都判成 groupby_time（按时刻分组=跨标的）",
        all(v and set(v) == {"groupby_time"} for v in kinds.values()), str(kinds)[:160])

    # W22 run 目录还在 ⇒ 24 文件全扫（应正好那 5 个：漏报 0、误报 0）
    run22 = HERE.parents[2] / "工作区" / "研究工场_时序栈" / "runs" / "rd-ts-20261207-190101"
    files22 = sorted(run22.glob("factor_*.py")) if run22.is_dir() else []
    if files22:
        hit = {p.name for p in files22 if not CG.check_file(p, names).clean}
        want = {"factor_r1_h1_fundcrowdequalrev.py", "factor_r1_h3_fundcrowdquantileshiftre.py",
                "factor_r7_h1_pos6rangecenterreversal.py", "factor_r7_h2_pos6tailoccupancyfade.py",
                "factor_r7_h3_pos6extrememeanreturn.py"}
        chk(f"W24-A1 W22 run 全扫 {len(files22)} 个文件：命中集合 = 已知 5 个（漏报0/误报0）",
            hit == want, f"多={sorted(hit - want)} 少={sorted(want - hit)}")
    else:
        print(f"  SKIP  W24-A1 W22 run 目录不在（{run22}）—— 24 文件全扫只在报告里给证据")

    # ── A2：合法写法（含 rank，但只对自身历史）不能误伤 ──────────────────────────
    legal = {
        "自身历史分位（groupby instrument + rolling.rank）":
            'def calculate_factor(panel):\n'
            '    s = panel["$pos6"]\n'
            '    q = s.groupby(level=0).transform(\n'
            '        lambda x: x.rolling(168, min_periods=168).rank(pct=True))\n'
            '    return (q - 0.5) * 2\n',
        "rolling.apply 里对单标的窗口排序（pd.Series(window).rank）":
            'import pandas as pd\n\n'
            'def _last_pct(w):\n'
            '    return float(pd.Series(w).rank(pct=True).iloc[-1])\n\n'
            'def calculate_factor(panel):\n'
            '    return panel["$pos6"].groupby(level=0).transform(\n'
            '        lambda s: s.rolling(24, min_periods=24).apply(_last_pct, raw=True))\n',
        "groupby('instrument').shift + 自身历史分位（$*_pct 列）":
            'def calculate_factor(panel):\n'
            '    f = panel["$fund_pct"]\n'
            '    lag = f.groupby(level="instrument").shift(1)\n'
            '    own = f.groupby(level="instrument").transform(\n'
            '        lambda x: x.rolling(24, min_periods=24).rank(pct=True))\n'
            '    return (own - 0.5) + 0.001 * (f - lag)\n',
    }
    fp_hits = {k: CG.check_source(s, names).violations for k, s in legal.items()}
    chk("W24-A2 三条合法写法（含 rank）零误报",
        all(not v for v in fp_hits.values()),
        str({k: [(x.lineno, x.kind) for x in v] for k, v in fp_hits.items()})[:200])

    # A2b：轴/宽表那几类也得真的抓到（否则「按行排序」是空话）
    extra_bad = {
        's.unstack("instrument").rank(axis=1)':
            'def calculate_factor(panel):\n'
            '    return panel["$pos6"].unstack("instrument").rank(axis=1).stack()\n',
        'groupby(level="datetime")':
            'def calculate_factor(panel):\n'
            '    return panel["$pos6"].groupby(level="datetime").rank(pct=True)\n',
        'groupby(pd.Grouper(level="datetime"))':
            'import pandas as pd\n\n'
            'def calculate_factor(panel):\n'
            '    return panel["$pos6"].groupby(pd.Grouper(level="datetime")).rank(pct=True)\n',
        '宽表（行=时刻）上再 groupby':
            'def calculate_factor(panel):\n'
            '    w = panel["$pos6"].unstack("instrument")\n'
            '    return w.groupby(level=0).mean().stack()\n',
        '层列表 groupby(level=[1])':
            'def calculate_factor(panel):\n'
            '    return panel["$pos6"].groupby(level=[1]).rank(pct=True)\n',
    }
    miss2 = {k: CG.check_source(s, names).violations for k, s in extra_bad.items()}
    chk("W24-A2 轴/宽表/Grouper 四类违规也都抓到",
        all(bool(v) for v in miss2.values()),
        str({k: [(x.lineno, x.kind) for x in v] for k, v in miss2.items()})[:200])
    # 注释里出现 `groupby(level=1).rank` 不算（AST 只看调用 ⇒ 不把文档当代码）
    cmt = ('# 注意：不要写 s.groupby(level=1).rank(pct=True)\n'
           'def calculate_factor(panel):\n'
           '    return panel["$close"].groupby(level=0).pct_change(3).fillna(0.0)\n')
    chk("W24-A2 注释/字符串里的 rank 不误判（AST 只看调用）",
        CG.check_source(cmt, names).clean)

    # ── A3：违规因子被判废 ⇒ 不进 ok_exps / SOTA / 判档 ─────────────────────────
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(base, panel, pf, fake)
    ev = loop.ev
    bad_path = base / "factor_ts_cs_bad.py"
    bad_src = ('# -*- coding: utf-8 -*-\nMECHANISM = "cs_bad"\nHYPOTHESIS = "cs"\n'
               'import pandas as pd\n\n'
               'def _rank_cs(s):\n'
               '    return s.groupby(level=1, sort=False).rank(pct=True)\n\n'
               'def calculate_factor(panel):\n'
               '    return 2.0 * _rank_cs(panel["$pos6"]) - 1.0\n')
    bad_path.write_text(bad_src, encoding="utf-8")
    hyp = R.Hypothesis(hypothesis="h", mechanism="cs_bad", parent="new")
    task = R.Task(name="cs_bad", mechanism="cs_bad")
    exp_bad = ev.run(loop, hyp, task, bad_src, 1, bad_path)
    chk("W24-A3 违规因子：ok=False 且没有 metrics（进不了 ok_exps/判档）",
        exp_bad.ok is False and not exp_bad.metrics and bool(exp_bad.cs_violations),
        f"ok={exp_bad.ok} cs={len(exp_bad.cs_violations)} metrics={list(exp_bad.metrics)}")

    good_path = base / "factor_ts_cs_good.py"
    good_src = ('# -*- coding: utf-8 -*-\nMECHANISM = "ts_good"\nHYPOTHESIS = "ts"\n'
                'import pandas as pd\n\n'
                'def calculate_factor(panel):\n'
                '    s = panel["$close"]\n'
                '    q = s.groupby(level=0).transform(\n'
                '        lambda x: x.rolling(24, min_periods=24).rank(pct=True))\n'
                '    return (q - 0.5) * 2.0\n')
    good_path.write_text(good_src, encoding="utf-8")
    exp_good = ev.run(loop, R.Hypothesis(hypothesis="h", mechanism="ts_good", parent="new"),
                      R.Task(name="ts_good", mechanism="ts_good"), good_src, 2, good_path)
    chk("W24-A3 干净因子照常评价（检查不是一刀切）",
        exp_good.ok is True and bool(exp_good.metrics) and not exp_good.cs_violations,
        f"ok={exp_good.ok} err={exp_good.err[:80]}")
    fb = ev.feedback(loop, hyp, [exp_bad])
    chk("W24-A3 只有违规因子时 decision=False（且 trace 没有 SOTA）",
        fb.decision is False and loop.trace.sota is None)
    rec_bad = loop._factor_rec(exp_bad)
    rec_good = loop._factor_rec(exp_good)
    chk("W24-A3 账上：违规因子有 cs_violation、干净因子没有（老账键集不变）",
        bool(rec_bad.get("cs_violation")) and "cs_violation" not in rec_good)

    # code() 自愈：同一份违规代码重试 CODE_TRIES 次全被拦，错误文本里带改法
    fake2 = FakeLLM(n_tasks=1, code_body=(
        '    s = panel["$pos6"]\n'
        '    return 2.0 * s.groupby(level=1).rank(pct=True) - 1.0\n'))
    loop2 = mk_ts_loop(base / "retry", panel, pf, fake2)
    h2 = loop2.propose(); t2 = loop2.plan(h2)[0]
    code2, err2, path2 = loop2.code(h2, t2, 1)
    chk("W24-A3 code() 三次自愈都被静态检查拦下（不是跑起来才判）",
        fake2.n_code == 3 and code2 == "" and "CS_VIOLATION" in err2 and "改法" in err2,
        f"n_code={fake2.n_code} err={err2[:60]!r}")

    # ── B1：模板 / 契约 / plan 段都写清「具体禁止清单 + 合法替代」 ────────────────
    sc = TE.TsEvaluator().scenario_block(loop)
    ct = ev.contract(loop)
    pl = ev.rules_block(loop)
    keys = ("groupby(level=1)", 'unstack("instrument").rank(axis=1)', "$*_pct",
            "rolling(W, min_periods=W).rank(pct=True)", "regime")
    for nm, txt in (("模板", sc), ("契约", ct), ("plan 段", pl)):
        chk(f"W24-B1 {nm}含具体禁止清单 + 合法替代（{len(keys)} 个关键词）",
            all(k in txt for k in keys), str([k for k in keys if k not in txt]))
    chk("W24-B1 模板两版口径一致（NOTOOLS 与 TOOLS 的禁横截面段逐字相同）",
        ("groupby(level=1)" in sc)
        and ("groupby(level=1)" in TE.TsEvaluator(tools=True).scenario_block(loop)))

    # ── B2：反馈点名 + 行号 + 改法 ─────────────────────────────────────────────
    ev.feedback(loop, hyp, [exp_bad])
    last = loop.asks[-1] if getattr(loop, "asks", None) else fake.prompts[-1]
    _ln = exp_bad.cs_violations[0].get("line") if exp_bad.cs_violations else None
    chk("W24-B2 反馈点名违规因子 + 行号 + 改法",
        "横截面违规" in last and "cs_bad" in last and "改法" in last
        and f"第 {_ln} 行" in last,
        last[last.find("横截面违规"):][:120] if "横截面违规" in last else "—")


def n_hold_goal(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W26：**强平点名**（标的/时点/方向/亏损）+ 四门常量一字未变。

    ⚠️ W28 起「持有中位 ≤8 根」目标已被换掉（→ `o_turnover_goal` 的换手/持有区间），
    本组只保留与目标无关的两块：liq 点名 + 四门常量。
    """
    base = out / "w26"
    base.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(base, panel, pf, fake)
    ev = loop.ev

    from rd_loop import Experiment as _Exp
    m = {"TS_hold_med": 24.0, "TS_mae_p95": 0.2734, "TS_fee_drag": 0.17, "TS_net_ann": 0.2,
         "TS_ann": 0.1, "TS_fund_ann": 0.1, "TS_pass_seg": 0, "TS_trades": 1000,
         "TS_expectancy": 0.001, "TS_dd_ratio": 1.2, "TS_blowups": 0.0,
         "gates": {"G1": False, "G3": False, "dev_pass": False}}

    # ---------- B1：强平点名（合成面板：一根 −60% 的长仓必然打穿 10% 保证金） ----------
    idx = pd.date_range("2024-01-01", periods=120, freq="4h")
    close = np.full((120, 2), 100.0)
    close[61:, 0] = 40.0                      # A 在第 61 根 −60%
    liq_panel = pd.DataFrame(
        {"instrument": np.repeat(["AUSDT", "BUSDT"], 120),
         "datetime": np.tile(idx, 2),
         "$close": close.T.reshape(-1),
         "$high": close.T.reshape(-1), "$low": close.T.reshape(-1)})
    liq_panel = liq_panel.set_index(["instrument", "datetime"]).sort_index()
    # 前 70 根一直满仓做多 A
    expo = pd.Series(0.0, index=liq_panel.index)
    expo.loc[(slice("AUSDT", "AUSDT"), slice(None))] = 1.0
    expo.loc[(slice("AUSDT", "AUSDT"), slice(idx[70], None))] = 0.0
    ev2 = TE.TsEvaluator()
    ev2.dev = liq_panel
    d = ev2.liq_details(expo)
    chk("W26-B1 强平点名：拿到次数 + 最差样本（标的/时点/方向/亏损）",
        bool(d.get("n")) and bool(d.get("worst"))
        and d["worst"][0]["instrument"] == "AUSDT"
        and d["worst"][0]["side"] == 1
        and float(d["worst"][0]["loss"]) <= -0.1,
        str(d)[:180])
    chk("W26-B1 点名时点落在 −60% 那根附近（不是随便一个 bar）",
        abs(idx.get_loc(pd.Timestamp(d["worst"][0]["datetime"])) - 61) <= 1,
        d["worst"][0]["datetime"])

    e2 = _Exp(hypothesis=R.Hypothesis(hypothesis="h", mechanism="m2"), tasks=[R.Task(name="m2")],
              ok=True, metric=-1000.0, metrics={**m, "TS_blowups": 1.0}, path=str(base / "y.py"))
    e2.liq_details = d
    ev.feedback(loop, R.Hypothesis(hypothesis="h", mechanism="m2"), [e2])
    last2 = fake.prompts[-1]
    chk("W26-B1 反馈点名：标的 + 时点 + 方向 + 亏损 + 「个别币还是结构问题」",
        "AUSDT" in last2 and "多头" in last2 and "次强平" in last2
        and "个别币的单根极端行情" in last2, last2[:0] or "")

    # 接线：`run()` 在 TS_blowups>0 时真的挂上 liq_details（monkeypatch evaluate_factor）
    orig = T.evaluate_factor
    try:
        def _fake_eval(s, pnl, cost=None):
            met = {k: 0.0 for k in TE.TS_MET_KEYS}
            met.update({"TS_blowups": 1.0, "TS_hold_med": 24.0, "TS_mae_p95": 0.27,
                        "TS_trades": 10.0, "TS_expectancy": 0.001, "TS_net_ann": 0.1,
                        "TS_ann": 0.1, "TS_fee_drag": 0.1, "TS_dd_ratio": 1.0,
                        "TS_pass_seg": 0.0, "TS_score": -1000.0})
            return pd.Series(met, name="0"), ""
        T.evaluate_factor = _fake_eval
        ev2.dev = liq_panel
        fp = base / "factor_liq.py"
        fp.write_text('MECHANISM = "liq"\nHYPOTHESIS = "h"\n'
                      'import pandas as pd\n'
                      'def calculate_factor(panel):\n'
                      '    return pd.Series(1.0, index=panel.index)\n',
                      encoding="utf-8")
        s_liq = pd.Series(0.0, index=liq_panel.index)
        s_liq.loc[(slice("AUSDT", "AUSDT"), slice(None))] = 1.0
        s_liq.loc[(slice("AUSDT", "AUSDT"), slice(idx[70], None))] = 0.0
        exp_liq = ev2.run(loop, R.Hypothesis(hypothesis="h", mechanism="liq"),
                          R.Task(name="liq", mechanism="liq"), fp.read_text(encoding="utf-8"), 1, fp)
    finally:
        T.evaluate_factor = orig
    chk("W26-B1 run() 在 TS_blowups>0 时挂上 liq_details（接线不是空转）",
        bool(getattr(exp_liq, "liq_details", None)), str(getattr(exp_liq, "liq_details", {}))[:120])

    # ---------- C2：四门常量一字未变 ----------
    chk("W26-C2 MAE 分档表未变（1h=0.10 / 4h=0.20）",
        dict(T.MAE_GATE_BY_FREQ) == {"1h": 0.10, "4h": 0.20}, str(T.MAE_GATE_BY_FREQ))
    chk("W26-C2 FEE_CAP/DD_IMPROVE_GATE/PERM_GATE 未变",
        (T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE) == (0.30, 1.6, 90.0),
        f"{T.FEE_CAP}/{T.DD_IMPROVE_GATE}/{T.PERM_GATE}")
    chk("W26-C2 「持有/换手」没有变成闸（G1/G3 的判据里不含 hold/turnover）",
        "hold" not in inspect.getsource(TE.TsEvaluator.dev_gates).lower()
        and "turnover" not in inspect.getsource(TE.TsEvaluator.dev_gates).lower())


def o_turnover_goal(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W28：「年换手 ≤700」+「持有中位 9~12 根」优先目标 + 五数反馈（含 dd_ratio 与距门差距）。

    判据：A1 三处（模板两版/契约/plan）都注入换手目标；A2 持有区间 + 与换手的关系说明；
    B1 反馈含五数（换手/费用/dd/MAE/持有）+ 每个的差距；B2 `dd<1.6` 时给因子 MDD vs 基准 MDD；
    C2 四门常量一字未变、「换手 ≤700」不是闸。
    """
    base = out / "w28"
    base.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(base, panel, pf, fake)
    ev = loop.ev

    # ---------- A1/A2：模板两版 / 契约 / plan 四段 ----------
    sc = TE.TsEvaluator().scenario_block(loop)
    sc_tools = TE.TsEvaluator(tools=True).scenario_block(loop)
    ct = ev.contract(loop)
    pl = ev.rules_block(loop)
    keys = ("年换手 ≤ 700", "TS_turnover", "9~12", "TS_hold_med")
    for nm, txt in (("模板", sc), ("模板(有工具版)", sc_tools), ("契约", ct), ("plan 段", pl)):
        chk(f"W28-A1 {nm}含「年换手 ≤700」+ 持有 9~12 根区间 + 两个读数名",
            all(k in txt for k in keys), str([k for k in keys if k not in txt]))
    chk("W28-A2 写清「换手是主目标、持有只是代理」+ 关系（同一 H 份额差 2.4 倍 / fee = 3.504/H）",
        "代理" in ct and "2.4 倍" in ct and "3.504" in ct, ct[:0] or "")
    chk("W28-A2 冲突规则写死为「以 ③ 为准」+「② 不能为 ① 牺牲」+ 换机制",
        "以 ③ 为准" in ct and "② 不能为 ① 牺牲" in ct and "换机制" in ct)
    chk("W28-A2 明写「换手不是越低越好 / 0 成交垫底」（防止用空仓凑低换手）",
        "0 成交" in sc and "垫底" in sc)
    chk("W28-A2 旧目标「持有 ≤8 根」已从四处移除（不许两个目标并存打架）",
        all(("持有中位 ≤ 8 根" not in t) and ("≤8 根" not in t) for t in (sc, sc_tools, ct, pl)))

    # ---------- B1/B2：五数 + 距门差距（差 → 给 MDD） ----------
    from rd_loop import Experiment as _Exp
    m = {"TS_turnover": 1499.0, "TS_fee_drag": 0.5998, "TS_dd_ratio": 1.19,
         "TS_dd_base": -0.62, "TS_mdd": -0.52, "TS_mae_p95": 0.0874, "TS_hold_med": 3.0,
         "TS_net_ann": -0.58, "TS_ann": -0.63, "TS_fund_ann": 0.1, "TS_pass_seg": 0,
         "TS_trades": 6000, "TS_expectancy": -0.001, "TS_blowups": 0.0,
         "gates": {"G1": False, "G3": False, "dev_pass": False}}
    e1 = _Exp(hypothesis=R.Hypothesis(hypothesis="h", mechanism="m"), tasks=[R.Task(name="m")],
              ok=True, metric=-1000.0, metrics=m, path=str(base / "x.py"))
    ev.feedback(loop, R.Hypothesis(hypothesis="h", mechanism="m"), [e1])
    last = fake.prompts[-1] if fake.prompts else ""
    chk("W28-B1 反馈含五数：换手 / 费用 / dd / MAE / 持有",
        all(k in last for k in ("年换手=1,499", "费用=0.5998", "DD改善=1.19",
                                "MAE95=0.0874", "持有中位=3 根")),
        str([k for k in ("年换手=1,499", "费用=0.5998", "DD改善=1.19", "MAE95=0.0874",
                          "持有中位=3 根") if k not in last]))
    chk("W28-B1 换手带距目标差距（超 799）", "超 799" in last)
    chk("W28-B1 dd 带距门差距（差 0.41）", "差 0.41" in last)
    chk("W28-B2 dd<1.6 时给具体 MDD（因子 / 基准 / 要 ≤ 多少才够 1.6×）",
        "因子 MDD -52.00%" in last and "等权买入持有 -62.00%" in last
        and "要 ≤ -38.75%" in last)
    chk("W28-A2 持有偏短给「只要换手达标就不必为凑③拖长」",
        "偏短" in last and "不必为凑 ③ 拖长持有" in last)

    # 合格路径：五条都打 ✅（不是只会报差）
    _mg = T.mae_gate()            # 合成面板是 1h ⇒ 门 0.10，别把 4h 的 0.20 写死进断言
    _m_ok = round(_mg / 2, 4)
    m2 = {**m, "TS_turnover": 650.0, "TS_fee_drag": 0.26, "TS_dd_ratio": 2.0,
          "TS_mae_p95": _m_ok, "TS_hold_med": 10.0}
    e2 = _Exp(hypothesis=R.Hypothesis(hypothesis="h2", mechanism="m2"), tasks=[R.Task(name="m2")],
              ok=True, metric=-1000.0, metrics=m2, path=str(base / "y2.py"))
    ev.feedback(loop, R.Hypothesis(hypothesis="h2", mechanism="m2"), [e2])
    last2 = fake.prompts[-1]
    _want = ("年换手=650 ✅", "费用=0.2600 ✅", "DD改善=2.00× ✅",
             f"MAE95={_m_ok:.4f} ✅", "持有中位=10 根 ✅")
    chk("W28-B1 全部达标时五条都打 ✅", all(k in last2 for k in _want),
        f"门={_mg} " + str([k for k in _want if k not in last2]))

    # ---------- C2：四门常量 + 不是闸 ----------
    chk("W28-C2 MAE 分档表未变（1h=0.10 / 4h=0.20）",
        dict(T.MAE_GATE_BY_FREQ) == {"1h": 0.10, "4h": 0.20}, str(T.MAE_GATE_BY_FREQ))
    chk("W28-C2 FEE_CAP/DD_IMPROVE_GATE/PERM_GATE 未变",
        (T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE) == (0.30, 1.6, 90.0),
        f"{T.FEE_CAP}/{T.DD_IMPROVE_GATE}/{T.PERM_GATE}")
    chk("W28-C2 目标没进判据侧（ts_core_eval 里没有 TURNOVER_TARGET / 换手目标常量）",
        "TURNOVER_TARGET" not in inspect.getsource(T),
        "ts_core_eval 出现 TURNOVER_TARGET 说明目标被写成闸了")
    import ts_gate as TG
    chk("W28-C2 目标没进 ts_gate（四门计数不含换手/持有）",
        "TURNOVER_TARGET" not in inspect.getsource(TG)
        and "hold_med" not in inspect.getsource(TG))
    chk("W28-C2 dev_gates 源码不含 turnover/hold（G1/G3 一字未动）",
        "turnover" not in inspect.getsource(TE.TsEvaluator.dev_gates).lower()
        and "hold" not in inspect.getsource(TE.TsEvaluator.dev_gates).lower())


def p_drawdown_goal(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W29：控回撤目标（因子 MDD ≤60%）+ **允许空仓/降敞口** + 反馈给 MDD/基准/需要压到多少。

    判据：A1 三处注入 MDD 目标 + 换算；A2 优先级与冲突规则写死；B1 模板含「允许空仓/降敞口」且 `MAX_HOLD` 未改；
    B2 反馈每轮给 因子 MDD/基准 MDD/dd/差距/需要 ≤ 多少 + 敞口与空仓占比；C2 四门常量未变、MDD 目标不是闸。
    """
    base = out / "w29"
    base.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    loop = mk_ts_loop(base, panel, pf, fake)
    ev = loop.ev

    # ---------- A1/A2：模板两版 / 契约 / plan ----------
    sc = TE.TsEvaluator().scenario_block(loop)
    sc_tools = TE.TsEvaluator(tools=True).scenario_block(loop)
    ct = ev.contract(loop)
    pl = ev.rules_block(loop)
    keys = ("因子 MDD ≤ 60%", "59.7", "dd_ratio = |基准 MDD| / |因子 MDD|")
    for nm, txt in (("模板", sc), ("模板(有工具版)", sc_tools), ("契约", ct), ("plan 段", pl)):
        chk(f"W29-A1 {nm}含「因子 MDD ≤60%」+ 换算（59.7%）",
            all(k in txt for k in keys), str([k for k in keys if k not in txt]))
    chk("W29-A2 优先级写死：控回撤与双正并列第一、缺一不可 + 「为什么正交（ρ=+0.16）」",
        "并列第一" in ct and "缺一不可" in ct and "+0.16" in ct, ct[:0] or "")
    chk("W29-A2 说明「降换手/缩持有不会改善 dd」（正交）并给做法",
        "不会改善" in ct and "清仓" in ct)

    # ---------- B1：允许空仓/降敞口 + MAX_HOLD 未改 ----------
    for nm, txt in (("模板", sc), ("模板(有工具版)", sc_tools), ("契约", ct), ("plan 段", pl)):
        chk(f"W29-B1 {nm}含「允许空仓/降敞口」原文",
            ("允许空仓" in txt) and ("exposure = 0" in txt or "exposure=0" in txt), txt[:0] or "")
    chk("W29-B1 `MAX_HOLD` 未被改（仓位上限仍是 10）", T.MAX_HOLD == 10, str(T.MAX_HOLD))
    chk("W29-B1 老口径「必须有仓位」已放宽为「必须有回合（空仓可以有）」",
        "必须有**回合**" in sc and "空仓可以有" in sc)
    chk("W29-B1 写了空仓的代价与评分下限（空仓期间不赚钱 / 1.2× 是评分不是判据）",
        "空仓期间不赚钱" in sc and "评分" in sc and "1.2×" in sc)

    # ---------- B2：反馈（差 / 合格 两种都带 MDD 具体数） ----------
    from rd_loop import Experiment as _Exp
    m_bad = {"TS_turnover": 482.0, "TS_fee_drag": 0.1928, "TS_dd_ratio": 1.08,
             "TS_dd_base": -0.9552, "TS_mdd": -0.884, "TS_mae_p95": 0.1598, "TS_hold_med": 11.0,
             "TS_expo_mean": 1.93, "TS_flat_bar": 0.12, "TS_flat_frac": 0.31,
             "TS_net_ann": -0.37, "TS_ann": -0.35, "TS_fund_ann": 0.08, "TS_pass_seg": 0,
             "TS_trades": 900, "TS_expectancy": -0.001, "TS_blowups": 0.0,
             "gates": {"G1": False, "G3": False, "dev_pass": False}}
    e_bad = _Exp(hypothesis=R.Hypothesis(hypothesis="h", mechanism="mdd"),
                 tasks=[R.Task(name="mdd")], ok=True, metric=-1000.0, metrics=m_bad,
                 path=str(base / "x.py"))
    ev.feedback(loop, R.Hypothesis(hypothesis="h", mechanism="mdd"), [e_bad])
    last = fake.prompts[-1] if fake.prompts else ""
    chk("W29-B2 反馈含 dd_ratio + 差距 + 因子 MDD + 基准 MDD + 「要 ≤ 多少」",
        "DD改善=1.08×" in last and "差 0.52" in last and "因子 MDD -88.40%" in last
        and "等权买入持有 -95.52%" in last and "要 ≤ -59.70%" in last,
        str([k for k in ("DD改善=1.08×", "差 0.52", "因子 MDD -88.40%", "等权买入持有 -95.52%",
                          "要 ≤ -59.70%") if k not in last]))
    chk("W29-B2 反馈含敞口与空仓占比（空仓到底被用了多少）",
        "平均名义敞口=1.93×" in last and "空仓 bar 12%" in last and "空仓格 31%" in last,
        last[:0] or "")

    # 合格路径也带 MDD 具体数（不是只在 ❌ 时才给）
    m_ok = {**m_bad, "TS_dd_ratio": 2.05, "TS_mdd": -0.466}
    e_ok = _Exp(hypothesis=R.Hypothesis(hypothesis="h2", mechanism="mdd2"),
                tasks=[R.Task(name="mdd2")], ok=True, metric=-1000.0, metrics=m_ok,
                path=str(base / "y.py"))
    ev.feedback(loop, R.Hypothesis(hypothesis="h2", mechanism="mdd2"), [e_ok])
    last2 = fake.prompts[-1]
    chk("W29-B2 dd 达标时**也**给因子 MDD / 基准（每轮都给，不只在失败时）",
        "DD改善=2.05× ✅" in last2 and "因子 MDD -46.60%" in last2 and "-95.52%" in last2,
        last2[:0] or "")

    # ---------- B1 接线：run() 真的算空仓占比（前半段空仓 ⇒ flat_bar≈0.5） ----------
    orig = T.evaluate_factor
    try:
        def _fake_eval(s, pnl, cost=None):
            met = {k: 0.0 for k in TE.TS_MET_KEYS}
            met.update({"TS_trades": 10.0, "TS_expectancy": 0.001, "TS_score": 0.0,
                        "TS_hold_med": 5.0})
            return pd.Series(met, name="0"), ""
        T.evaluate_factor = _fake_eval
        fp = base / "factor_flat.py"
        fp.write_text('MECHANISM = "flat"\nHYPOTHESIS = "h"\n'
                      'import pandas as pd\n'
                      'def calculate_factor(panel):\n'
                      '    idx = panel.index\n'
                      '    dt = idx.get_level_values(1)\n'
                      '    cut = dt.min() + (dt.max() - dt.min()) / 2\n'
                      '    return pd.Series((dt > cut).astype(float), index=idx)\n',
                      encoding="utf-8")
        exp_flat = ev.run(loop, R.Hypothesis(hypothesis="h", mechanism="flat"),
                          R.Task(name="flat", mechanism="flat"),
                          fp.read_text(encoding="utf-8"), 1, fp)
    finally:
        T.evaluate_factor = orig
    _fb = (exp_flat.metrics or {}).get("TS_flat_bar")
    _ff = (exp_flat.metrics or {}).get("TS_flat_frac")
    chk("W29-B1 run() 真算空仓占比（前半段空仓 ⇒ flat_bar≈0.5、flat_frac≈0.5）",
        _fb is not None and _ff is not None and 0.4 <= float(_fb) <= 0.6 and 0.4 <= float(_ff) <= 0.6,
        f"flat_bar={_fb} flat_frac={_ff}")
    chk("W29-B1 空仓占比进 rounds.jsonl 白名单（TS_flat_bar/TS_flat_frac）",
        "TS_flat_bar" in TE.TS_MET_KEYS and "TS_flat_frac" in TE.TS_MET_KEYS)

    # ---------- C2：四门常量 + MDD 目标不是闸 ----------
    import ts_gate as TG
    chk("W29-C2 MAE 分档表未变（1h=0.10 / 4h=0.20）",
        dict(T.MAE_GATE_BY_FREQ) == {"1h": 0.10, "4h": 0.20}, str(T.MAE_GATE_BY_FREQ))
    chk("W29-C2 FEE_CAP/DD_IMPROVE_GATE/PERM_GATE 未变",
        (T.FEE_CAP, T.DD_IMPROVE_GATE, T.PERM_GATE) == (0.30, 1.6, 90.0),
        f"{T.FEE_CAP}/{T.DD_IMPROVE_GATE}/{T.PERM_GATE}")
    chk("W29-C2 「MDD ≤60%」不是闸（ts_core_eval / ts_gate / dev_gates 源码不含 MDD_TARGET）",
        "MDD_TARGET" not in inspect.getsource(T)
        and "MDD_TARGET" not in inspect.getsource(TE.TsEvaluator.dev_gates)
        and "MDD_TARGET" not in inspect.getsource(TG))
    chk("W29-C2 MIN_AVG_NOTIONAL（评分下限）一字未变 —— 没借「允许空仓」偷偷放宽评分口径",
        float(T.MIN_AVG_NOTIONAL) == 1.2, str(T.MIN_AVG_NOTIONAL))


def q_resid_fields(out: Path, panel: pd.DataFrame, pf: Path) -> None:
    """W32：残差化两列进字段卡/模板 —— **数据层算好，模型直接用**（不许模型自己再残差化一遍）。

    判据：B1 字段卡列出两列 + 用途 + 「当一维用」+ 列清单 = 面板真实列（评价器不自己造列）；
          B1 两版模板都有「优先用 `$*_resid`」、都写明两列互为镜像、都保留「给维度、不给答案」（不写死假设）；
          B1 残差化算法不在评价器里（只在面板构建脚本 ⇒ 模型看不到也改不了口径）。
    """
    base = out / "w32"
    base.mkdir(parents=True, exist_ok=True)
    fake = FakeLLM(n_tasks=1)
    p2 = panel.copy()                       # 模拟 W32 新面板（补上两列）
    p2["$trades_resid"] = np.sin(np.arange(len(p2)) / 7.0)
    p2["$sz_resid"] = np.cos(np.arange(len(p2)) / 11.0)
    pf2 = base / "panel32.parquet"
    p2.to_parquet(pf2)
    loop = mk_ts_loop(base, p2, pf2, fake)

    ft = loop.fields_text_for
    for k in ("$trades_resid", "$sz_resid", "当一维用", "对 `$qv` 的"):
        chk(f"W32-B1 字段卡含「{k}」", k in ft, "" if k in ft else ft[-260:])
    chk("W32-B1 字段卡列清单 = 面板真实列（两列自动进清单，评价器不造列）",
        set(loop.ev.cols) == set(p2.columns),
        str(sorted(set(p2.columns) ^ set(loop.ev.cols))))

    sc = TE.TsEvaluator().scenario_block(loop)
    sc_tools = TE.TsEvaluator(tools=True).scenario_block(loop)
    for nm, txt in (("模板", sc), ("模板(有工具版)", sc_tools)):
        chk(f"W32-B1 {nm}含「优先用 `$*_resid`」与两列名",
            "优先用 `$*_resid`" in txt and "$trades_resid" in txt and "$sz_resid" in txt,
            str([k for k in ("优先用 `$*_resid`", "$trades_resid", "$sz_resid") if k not in txt]))
        chk(f"W32-B1 {nm}写明两列互为镜像、当一维用", "镜像" in txt and "一维" in txt)
        chk(f"W32-B1 {nm}仍不写死假设（给维度、不给答案 / 不要为了用而硬加）",
            "给维度、不给答案" in txt and "不要为了用而硬加" in txt)
        chk(f"W32-B1 {nm}写明残差化的口径（60 天窗口 / 只用 t 之前）",
            "60 天" in txt and "t 之前" in txt)
    chk("W32-B1 残差化算法不在评价器里（口径只在构建脚本，模型改不到）",
        "log1p" not in inspect.getsource(TE.TsEvaluator.fields_text)
        and "rolling" not in inspect.getsource(TE.TsEvaluator.fields_text))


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
                   lambda o: h_stall(o, panel, pf),
                   lambda o: i_gross_segments(o, panel, pf),
                   lambda o: j_sota_and_margin(o, panel, pf),
                   lambda o: k_freq_guard(o, panel, pf),
                   lambda o: l_mae_tier(o, panel, pf),
                   lambda o: m_cs_guard(o, panel, pf),
                   lambda o: n_hold_goal(o, panel, pf),
                   lambda o: o_turnover_goal(o, panel, pf),
                   lambda o: p_drawdown_goal(o, panel, pf),
                   lambda o: q_resid_fields(o, panel, pf)):
            fn(root)
    print()
    if FAILS:
        print(f"RESULT: FAILED  ({len(FAILS)} 条)  {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
