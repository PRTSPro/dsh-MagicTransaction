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

## 2026-11-26 第二轮升级（老板 m03360「把基于 rdagent 的升级完成」）

对照队友的 `RD-Agent对比_20261126.md`，补了原版有、我们没有的五处（每条都有能变红的回归）：

1. **★4 失败原因账本**：`seen` 只在**成功**时拉黑；失败只计数（`Trace.fail_counts`），
   连续 `RETRY_BUDGET` 次才拉黑，且失败签名进 `Trace.failures` 并喂给 `propose()/plan()`
   （旧实现一次实现 bug 就永久拉黑、理由为空、改名可绕闸）。
2. **★1 在线换皮闸**：每轮评价后与 `SOTA` / 因子库做 `dedup.cross_section_corr`（阈值 0.90），
   ≥阈值 ⇒ `Experiment.dup_of/dup_corr` 标注、**不进 SOTA 候选**（原版 `factor_runner.py` 每轮跑）。
3. **★2 断点续跑**：每步写 `state.json`（原子替换），`--resume <run_dir>` 从断点续跑；
   `Trace`/SOTA/库/stall/seen/失败账本/错误知识库全部落盘。
4. **★3 错误知识库**：`err_kb.json` 存「错误签名 → 一句修法」，`code()` 的 prompt 里回灌最近几条
   （原版 `core/knowledge_management.py` 的 `err_sig → 根因 → 修法` 跨轮复用）。
5. **★5 并发 + 429 退避**：`--concurrency N` 并发写代码（默认 1 = 关闭），`_ask()` 对
   429/timeout/5xx 做 2 次指数退避；文件名加机制 slug（`factor_r{n}_h{i}_{slug}.py`），
   同 `--out-dir` 重跑不再互覆盖。

## 2026-11-26 第三轮升级（P1~P4，按 `RD升级_20261126.md` 的差距账单补齐）

前三项是"骨架完整性"，第四项是"记账"；每项都有能变红的回归（`tests/test_rd_loop.py` T22~T30）：

1. **P1 面板指纹 + 预算闸**：`state.json` 增 `panel` 块（文件字节 sha256 / rows / freq /
   bars_year）；`--resume` 时当前面板指纹与它对不上就 **rc=3 拒绝续跑**（不许拿另一个面板
   续跑老 trace —— 那样 SOTA/换皮/OOS 全是假的）。`--max-seconds N` 是墙钟预算：
   每轮开始前查，超了就以 `stopped_by="budget"` 正常收尾（写 summary+state，不抛异常）。
2. **P2 谱系**：`Hypothesis.parents` 记「这一轮参考了哪几轮」（`hist` 下标），
   `rounds.jsonl` 每轮带 `parents`；`--lineage multi` 额外把「另一条成功分支」的代码喂进
   `propose()`（RD-Agent `proposal.py` 的 hypothesis DAG：两条分支可以交叉，不是单链）。
   缺省 `--lineage sota` ⇒ **prompt 与升级前逐字一致**（T25b 用 sha256 钉住）。
3. **P3 软失败 vs 硬失败**：`probe_exec` 的"能跑但差"（覆盖率 <0.30 / 每 bar 不同值太少）
   不再当实现失败丢掉 —— 那份代码留成 `Experiment.variants`，再给 1 次改进机会
   （只给 `parent in {sota,last}` 的候选）；第二次仍软失败就**照样评**（`ok=True` +
   `soft_issues` 留痕）。硬失败（跑不起来）仍走 `CODE_TRIES` 自愈 + 失败账本。
4. **P4 计量**：`_ask()` 累加 `cost["tokens_in"/"tokens_out"]`；单价查不到就写
   `cost["usd"]=None`（`model_picker` 只给 credit 倍率，**反推美元就是编数**）。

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
import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parent
ROOT = APP.parents[1]
sys.path.insert(0, str(APP))

WORK = ROOT / "工作区" / "研究工场"
#: 🔴 2026-11-28（老板点2 决定）：缺省面板 = **流动性闸门**口径（`is_tradable AND qv_20d>20e6`，
#: 21 列含 5 个衍生列），不再是固定 top-92。旧面板 `_panel_4h_92` 保留作换池对照。
PANEL = WORK / "_panel_4h_liq20" / "daily_pv.parquet"
PANEL_TOP92 = WORK / "_panel_4h_92" / "daily_pv.parquet"
SEED = APP / "seeds" / "crypto_xs_4h_ls_v1.md"

# 🔴 2026-12-04（W9/D4+D7）：ts 赛道的两个新缺省值 —— 都能被 CLI / 环境变量覆盖，**xs 不受影响**。
#: · `TS_TASK_TIMEOUT`：**单因子**墙钟（秒；0=不设闸）。因子代码是模型写的，可能有病态实现：
#:   W8 实测一个 `rolling.apply(python 函数)` = 81~85 µs/行 × 418 万行 ≈ 5.5 min，被 code()/run()
#:   各跑一次 ⇒ 单轮拖到 2132 s（占整批 75%）。线程/信号杀不掉 pandas 里的 C 计算，
#:   所以真跑时把因子放进**独立进程**，到点 kill（`ts/ts_task_runner.py`）。
TS_TASK_TIMEOUT = float(os.environ.get("ADATA_TS_TASK_TIMEOUT", "600") or 600)
#: · `CODE_MAX_TOKENS_TS`：ts 的 code() 初始输出预算。W8 实测 7 次 `finish_reason=length`
#:   （16k 不够，最长一次 61k 字符，靠 `_call` 翻倍到 32k 才拿到正文）⇒ 初始提到 24k。
CODE_MAX_TOKENS_TS = int(os.environ.get("ADATA_CODE_MAX_TOKENS_TS", "24000") or 24000)
#: ts 的工作根（与 `ts/ts_native_driver.py` 同一个环境变量；缺省 `工作区/研究工场_时序栈`）
TS_WORK = Path(os.environ.get("ADATA_TS_WORK", str(WORK.parent / "研究工场_时序栈")))
#: ts 的缺省面板（与 `cli.TS_PANEL_DEFAULT` 同一份；rd_loop 直接调用时也不许回落到 4h 横截面面板）
TS_PANEL = WORK.parent / "研究工场_多币赛道_20261119" / "_panel2" / "daily_pv.parquet"
#: B（W11）：每轮把**完整 prompt** 落盘（`prompts/r{N}.txt`，失败轮也写）；`ADATA_RD_PROMPTS=0` 可关。
LOG_PROMPTS = os.environ.get("ADATA_RD_PROMPTS", "1").strip().lower() not in (
    "0", "false", "no", "off")

# 🔴 频率自适应必须在 `import eval_core` **之前**（`eval_core.BARS_YEAR/H_MAIN/H_ALT` 在模块导入时
# 求值；顺序反了会静默按日频 365 根/年算，4h 面板的年化与夏普全错 6 倍 —— 2026-11-26 冒烟第一次
# 就踩了：本模块先 import eval_core、再由 narrow_loop 触发 apply_env，于是守门拿到的 got 还是日频）。
# 同款顺序见 `narrow_loop.py:146-152`。
import freq_adapt  # noqa: E402


def _argv_panel():
    """从 sys.argv 预读 `--panel`（也认 `--panel=PATH`），默认回退到 4h 面板。

    为什么必须在 import eval_core **之前**读：`eval_core` 的三个频率常量
    （BARS_YEAR/H/H5）在**模块导入时**用 `freq_adapt.apply_env()` 写进环境变量后才求值。
    而 CLI 的 `--panel` 只有 argparse 之后才知道 ⇒ 那时 eval_core 已按 4h 值导入，
    用 1h 面板跑会命中守门（2026-11-26 实测 `面板 8760/24/120 vs eval_core 2190/6/30`）。
    提前预读，让「换面板 = 换频率」在导入期就成立。
    """
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--panel" and i + 1 < len(argv):
            return Path(argv[i + 1])
        if a.startswith("--panel="):
            return Path(a.split("=", 1)[1])
    return PANEL


freq_adapt.apply_env(_argv_panel())

import eval_core  # noqa: E402
import model_picker  # noqa: E402
import dedup  # noqa: E402
import narrow_loop as NL  # noqa: E402
import factor_metrics as FM  # noqa: E402
import scorecard as SC  # noqa: E402
# 🔴 2026-12-04：**评价器协议**（老板「同一套 IDH/RD-Agent 骨架跑两条赛道」）。
# 缺省 `xs` ⇒ 下面的全部代码路径原样不动（协议只在 `--evaluator ts` 时接进分支）。
import evaluator as EV  # noqa: E402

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

#: 同名机制连续失败几次后才真正拉黑（★4，2026-11-26 加）。
#: 旧实现把 `seen.add()` 放在 `if not exp.ok` **之外** ⇒ 一次实现 bug 就把机制永久拉黑、
#: 失败理由为空（模型看不到为什么）、改个名字就能绕闸。现在：失败只计数、不拉黑；
#: 连续 `RETRY_BUDGET` 次失败才拉黑，且每条失败都带"错误签名"进账本喂给下一轮。
RETRY_BUDGET = 2

#: 错误签名知识库最多保留多少条（★3）
ERR_KB_MAX = 12

NAME_RE = re.compile(r"[^\w\u4e00-\u9fa5]+")
_NUM_RE = re.compile(r"\d+")
_HEX_RE = re.compile(r"0x[0-9a-fA-F]+")
_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"]+|/[^\s'\"]+")
_RETRYABLE = ("429", "rate limit", "ratelimit", "too many requests", "timeout",
              "timed out", "temporarily", "overloaded", "503", "502")


def _err_sig(err: str) -> str:
    """把报错压成"签名"（去掉行号 / 路径 / 数字）—— 错误知识库的键。"""
    s = _PATH_RE.sub("<path>", str(err or ""))
    s = _HEX_RE.sub("<hex>", s)
    s = _NUM_RE.sub("N", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:160]


def _err_hint(sig: str) -> str:
    """把签名翻成一句"下次怎么避免"。认不出来就老实说认不出来。"""
    low = sig.lower()
    table = (
        # W24：禁横截面静态检查（ts）—— 这类错误会在 `err_kb.json` 里跨轮累积，提示必须给出改法
        ("cs_violation", "横截面违规：`groupby(level=1/-1/\"datetime\")` = 同一时刻跨标的 ⇒ "
                          "改成 `groupby(level=\"instrument\")` + 自身历史 rolling 分位；"
                          "宽表上的 `rank(axis=1)` / groupby 同样判废。"),
        ("nameerror", "用到了没定义的变量/函数：先赋值再引用；`np`/`pd` 已注入，别自己 import。"),
        ("importerror", "受限命名空间不许 import：直接用注入的 `np`/`pd`。"),
        ("modulenotfound", "受限命名空间不许 import：直接用注入的 `np`/`pd`。"),
        ("keyerror", "列名写错或字段不存在：只用 `# 面板字段` 里列出的字段（带 `$` 前缀）。"),
        ("syntaxerror", "语法错：检查括号 / 缩进 / 中文标点。"),
        ("indexerror", "下标越界：rolling/shift 之后要 dropna 或 fillna。"),
        ("valueerror", "取值非法：常见是 `dropna` 参数、rolling 窗口为 0、或空表。"),
        ("typeerror", "类型不匹配：Series/DataFrame 混用，先 `unstack('instrument')` 再算。"),
        ("attributeerror", "对象没这个属性：确认拿到的是 Series 还是 DataFrame。"),
        ("nan", "输出全是 NaN：检查窗口长度与 `min_periods`，以及 `$` 字段是否真的存在。"),
    )
    for k, v in table:
        if k in low:
            return v
    return "（没认出这类错误，按报错原文改）"


# --------------------------------------------------- 面板指纹 / 预算闸（P1，2026-11-26）
#: 预算闸用的单调时钟。抽成模块级可替换项 ⇒ 回归直接替换它，不必全局 monkeypatch `time`。
_now = time.monotonic

#: 面板文件 sha256 缓存（键 = (绝对路径, size, mtime_ns)）。一 run 只算一次，
#: 面板 50~130MB 时 sha256 约 0.2~0.6s —— 每轮重算不值，但"只哈希 (size,mtime)"又挡不住
#: 换内容同大小的场景 ⇒ 取「算一次真 sha + 用 size/mtime 判失效」。
_PANEL_FP_CACHE: dict = {}


def _sha256_file(p: Path) -> str:
    """文件字节 sha256（分块读：面板 50~130MB，整读会白吃一份内存 —— 内存红线 85%）。"""
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_panel(panel) -> str:
    """内存面板的确定性指纹（只在**没有面板文件**时用：回归测试 / 内联 DataFrame）。

    为什么必须有这条分支：`--resume` 的护栏不能因为"面板不是从文件加载的"就静默失效。
    逐列 `pd.util.hash_pandas_object`（带 index）+ 列名 + index 层名 ⇒ 同一份面板重算同值。
    """
    h = hashlib.sha256()
    h.update(repr(list(panel.index.names)).encode("utf-8"))
    for c in list(panel.columns):
        h.update(("\x1f" + str(c)).encode("utf-8"))
        h.update(pd.util.hash_pandas_object(panel[c], index=True).values.tobytes())
    return h.hexdigest()


def _panel_freq_label() -> str:
    """面板频率标签（由 `eval_core.BARS_YEAR` 反推；4h 面板 ⇒ "4h"）。"""
    by = float(getattr(eval_core, "BARS_YEAR", 0) or 0)
    if by <= 0:
        return ""
    return f"{365 * 24 / by:g}h"


def panel_fingerprint(panel, path=None) -> dict:
    """面板指纹（P1）：`{"path","sha256","rows","freq","bars_year","source"}`。

    - 有面板文件 ⇒ **文件字节** sha256（缓存见 `_PANEL_FP_CACHE`）；
    - 只有内存面板（回归测试）⇒ `_sha256_panel()`，`source="memory"`；
    - `panel is None`（`--dry-run`）⇒ `sha256=""` / `rows=None`
      —— **没有面板就不假装校验过**，`load_state()` 见状态里有指纹而当前没有会直接拒跑。
    """
    p = Path(path).resolve() if path else None
    fp = {"path": str(p) if p is not None else "", "sha256": "", "rows": None,
          "freq": _panel_freq_label(),
          "bars_year": int(getattr(eval_core, "BARS_YEAR", 0) or 0),
          "source": "none"}
    if panel is None:
        return fp
    fp["rows"] = int(len(panel))
    fp["source"] = "memory"
    if p is not None and p.is_file():
        st = p.stat()
        key = (str(p), int(st.st_size), int(st.st_mtime_ns))
        sha = _PANEL_FP_CACHE.get(key)
        if not sha:
            sha = _sha256_file(p)
            _PANEL_FP_CACHE[key] = sha
        fp.update({"sha256": sha, "source": "file", "bytes": int(st.st_size)})
        return fp
    fp["sha256"] = _sha256_panel(panel)
    return fp


class PanelMismatch(RuntimeError):
    """`--resume` 的面板指纹与 `state.json` 不一致（P1，fail-closed ⇒ rc=3）。"""

    def __init__(self, saved: dict, cur: dict | None) -> None:
        self.saved = dict(saved or {})
        self.cur = dict(cur or {})
        super().__init__("panel fingerprint mismatch")

    def message(self) -> str:
        s, c = self.saved, self.cur
        sha_s = (s.get("sha256") or "")[:8] or "—"
        sha_c = (c.get("sha256") or "")[:8] or "—"
        tail = "" if c.get("sha256") else "（当前没加载面板 ⇒ 无法校验）"
        return (f"✗ --resume 的面板指纹不是同一个（state={sha_s}… rows={s.get('rows')}, "
                f"当前={sha_c}… rows={c.get('rows')}）{tail}")


class EvaluatorMismatch(RuntimeError):
    """`--resume` 的 evaluator 与 `state.json` 不一致（D12，fail-closed ⇒ rc=3）。

    为什么必须拦：横截面与时间序列是两条赛道（判据、面板切分、产物都不一样）。
    拿 ts 的 run 用 xs 续跑，等于用错口径继续写账 —— 宁可拒跑。
    正常用法下不会撞到：`--evaluator` 省略时 main() 会**按 state.json 自动恢复**。
    """

    def __init__(self, saved: str, cur: str) -> None:
        self.saved = saved or ""
        self.cur = cur or ""
        super().__init__("evaluator mismatch")

    def message(self) -> str:
        return (f"✗ --resume 的赛道不一致：state.json 记的是 evaluator={self.saved!r}，"
                f"本次运行是 {self.cur!r}。\n"
                f"  续跑同一个 run 必须用同一条赛道：加 `--evaluator {self.saved}`，"
                f"或者干脆省略 `--evaluator`（缺省会按 state.json 恢复）。")


# --------------------------------------------------- 软失败 vs 硬失败（P3，2026-11-26）
#: 软失败后再给几次"改进机会"（RD-Agent `coder_max_loop=10` 是同一思路；这里只给 1 次，
#: 因为每次都要烧一遍面板评价，而上限 1 次已能吃掉"覆盖率/区分度"这两类可修短板）
CODE_EVOLVE = 1


def _soft_issues(err: str) -> list[str]:
    """把 `probe_exec` 的错误文本分成「能跑但差」（软失败）；返回空 ⇒ 硬失败。

    `narrow_loop.probe_exec` 里只有两条是"输出合法但质量不够"：`cov < 0.30`（太稀疏/覆盖率）
    与「逐 bar 不同值 <3 的 bar 占比 >50%」（不同值/区分度）。其余（SyntaxError / NameError /
    返回值类型 / index 不一致 / 全 NaN）都是**跑不起来**，必须走 `CODE_TRIES` 自愈。
    换皮（ρ≥0.90）只能在评价之后判，由 `run()` 记进 `exp.soft_issues`（见 `_dup_check`）。
    """
    e = str(err or "")
    out: list[str] = []
    first = next((ln for ln in e.splitlines() if ln.strip()), "")[:200]
    if "太稀疏" in e or "覆盖率" in e:
        out.append("覆盖率偏低（cov<0.30）：" + first)
    if "不同值" in e:
        out.append("区分度不足（每 bar 不同值太少）：" + first)
    return out


def _load_factor(path: Path, panel):
    """按 `probe_exec` 同一契约加载因子，但**不做它的质量门**。

    软失败因子的输出是合法的（类型对、index 对），只是覆盖率/区分度不够 ⇒ 评价阶段仍要拿 Series。
    """
    spec = importlib.util.spec_from_file_location(f"_soft_{Path(path).stem}", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.calculate_factor(panel)


#: 软失败评价的串行锁（`_soft_call` 会临时替换 `NL.probe_exec`，不许两个线程同时换）
_SOFT_LOCK = threading.Lock()


# --------------------------------------------------- LLM 计量（P4，2026-11-26）
#: 单价表（USD / 1M tokens，(输入, 输出)）。**空 = 查不到单价** ⇒ `cost["usd"]=None`。
#: `model_picker` 只解析端点的 `[xN.NN credit]` **倍率**，并明确注释「`usage.credit` 是本次扣费、
#: 不是单价」⇒ 拿它反推美元就是编数。哪天端点/老板给了真单价，往这里加一条即可。
PRICE_USD_PER_MTOK: dict[str, tuple[float, float]] = {}


def _usage_tokens(obj) -> tuple[int, int]:
    """从 LLM 返回里取 (输入, 输出) token：认 `usage` / `usage_metadata`，两种字段命名都见过。"""
    if not isinstance(obj, dict):
        return 0, 0
    u = obj.get("usage") or obj.get("usage_metadata") or {}
    if not isinstance(u, dict):
        return 0, 0

    def pick(*names: str) -> int:
        for n in names:
            v = u.get(n)
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                return int(v)
        return 0

    return pick("prompt_tokens", "input_tokens"), pick("completion_tokens", "output_tokens")


def _split_llm(x) -> tuple[str, int, int]:
    """LLM 返回可能是 str（测试桩）或 dict（`narrow_loop._call` 原样返回，含 usage）。"""
    if isinstance(x, dict):
        tin, tout = _usage_tokens(x)
        return str(x.get("text") or ""), tin, tout
    return str(x or ""), 0, 0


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
    #: ★P2 谱系（2026-11-26）：这一轮**参考了哪几轮**（= `Trace.hist` 下标）。
    #: 为什么不是单链：RD-Agent `proposal.py:141-318` 的假设是 DAG（两条成功分支可以交叉），
    #: 我们过去只有 `parent="sota"/"last"` 一个字符串 ⇒ 谱系只能回退出一条线。
    #: 向后兼容：老 `state.json` 没有该字段 ⇒ 读成 `[]`（不是"参考了第 0 轮"）。
    parents: list[int] = field(default_factory=list)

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
    # 2026-11-27：`--rank-score` 用的两个分（探索分 / 合格分）与分项，落 rounds.jsonl 可追溯
    score_parts: dict = field(default_factory=dict)
    composite: dict | None = None         # 与因子库合成后的读数（RD-Agent 的组合口径）
    scores: object = None                 # pd.Series 缓存，不发 JSON
    # 一轮可以出多个因子（RD-Agent：1 个假设 → 多个 factor task）。
    # `group` 只挂在"本轮最好的那一条"上，把同轮其余因子的读数带进 trace 渲染；
    # 这样 `trace.hist` 仍是 (假设, 实验, 判词) 三元组，不改既有渲染/回归契约。
    group: list["Experiment"] = field(default_factory=list)
    task_idx: int = 1
    # ★1 在线换皮闸（2026-11-26）：与 SOTA / 因子库的横截面相关 ≥ `dedup.CORR_DUP` 时标注
    dup_of: str = ""                      # 与谁换皮（机制名）；空 = 不是换皮
    dup_corr: float | None = None         # 最高的那个相关系数
    # ★P3 软失败（2026-11-26）：`probe_exec` 的"能跑但差"不再当实现失败丢掉 ——
    # 那份代码留成 variant 并再给一次改进机会；最终那份的短板记进 `soft_issues`
    # （非空 = 能跑但质量不够，**仍然照常评价**；硬失败的 err 在 `err` 里）。
    variants: list[dict] = field(default_factory=list)   # [{path, issues, metric}]
    soft_issues: list[str] = field(default_factory=list)
    #: W24（2026-12-07）：ts 赛道的「禁横截面」静态检查判废明细（[{line, kind, snippet}]）。
    #: 非空 ⇒ `ok=False`、不评价、**不进 SOTA/因子库/判档**；反馈里据此点名并给「改哪一行」。
    cs_violations: list[dict] = field(default_factory=list)
    #: W26（2026-12-08）：ts 的**逐仓强平点名**（{n, worst:[{instrument, datetime, side, loss, bar_ret}]}）。
    #: 只有 `TS_blowups>0` 才填；进 rounds.jsonl 与下一轮反馈（把「计数」变成「改哪」）。
    liq_details: dict = field(default_factory=dict)


@dataclass
class Feedback:
    observations: str = ""
    hypothesis_evaluation: str = ""
    new_hypothesis: str = ""
    reason: str = ""
    decision: bool = False
    mode: str = "model"                   # model | heuristic（模型没回就退回客观判读）
    # 🔴 2026-11-28 老板点3 四条反馈契约（`--legacy-gates` 之外的新口径才填）：
    attribution: str = ""                 # ② 归因：逻辑漏洞 / 数据问题 / 过拟合迹象（择一并写依据）
    notes: str = ""                       # ② 实验笔记（这次跑了什么、数字怎么走）
    vs_sota: str = ""                     # ③ 与 SOTA 的量化对比（逐指标差值）
    verdict: str = ""                     # ④ 假设评估：通过 / 未通过 + 下一轮方向建议
    model_decision: str = ""              # 模型自己写的 yes/no（**只留痕**，decision 由代码判）


def _num(x) -> str:
    return "n/a" if x is None else (f"{float(x):+.4f}" if isinstance(x, (int, float)) else str(x))


#: W15（F2）：同轮因子的关键读数（工单指定的 9 项）。只对 **ts 口径**渲染 ——
#: 判据是 `metrics` 里有没有 `TS_` 键，xs 的 metrics 没有，所以 xs 的 trace 逐字不变。
TS_GROUP_KEYS = ("TS_net_ann", "TS_ann", "TS_fund_ann", "TS_pass_seg", "TS_expectancy",
                 "TS_fee_drag", "TS_dd_ratio", "TS_mae_p95", "TS_blowups")


def _fmt_ts(v) -> str:
    """紧凑数值（`0.0`→`0`、`-0.545774`→`-0.545774`、`None`→`n/a`）。"""
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return f"{float(v):g}"
    return str(v)


def _hyp_text(h: Hypothesis) -> str:
    return (f"{h.hypothesis}\n（机制 {h.mechanism}；父本 {h.parent}；改动 {h.mutation or '—'}；"
            f"推理 {h.reason or '—'}）")


def _exp_text(e: Experiment, *, with_code: bool = False, code_limit: int = 2500) -> str:
    rows = [f"ok={e.ok} err={e.err[:160]}",
            "读数：" + json.dumps({k: (round(v, 6) if isinstance(v, float) else v)
                                   for k, v in (e.metrics or {}).items()}, ensure_ascii=False)]
    if e.metric is not None:
        rows.append(f"排序指标：{e.metric:+.6f}")
    if e.soft_issues:
        rows.append("软失败（能跑但差，仍然评了）：" + "；".join(e.soft_issues)[:400])
    if e.group:
        rows.append("本轮全部因子（一轮出多个，只有最好的那条决定 SOTA）：")
        for x in e.group:
            _name = x.hypothesis.mechanism or (x.tasks[0].name if x.tasks else "?")
            rows.append(f"  - {_name}：排序指标 {_num(x.metric)} / ok={x.ok}")
            # W15（F2）：ts 的「排序指标」恒 −1000，只给这一列等于没信息（下一轮看不到同轮
            # 另外两个因子的实际读数）。这里逐因子补关键读数。
            # 判据用**数据**（metrics 里有没有 `TS_` 键）而不是赛道名：xs 的 metrics 没有
            # `TS_*` ⇒ xs 的 trace 渲染**逐字不变**（冻结契约）。
            _m = x.metrics or {}
            if any(str(k).startswith("TS_") for k in _m):
                rows.append("    " + " · ".join(
                    f"{k}={_fmt_ts(_m.get(k))}" for k in TS_GROUP_KEYS if k in _m))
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
    """RD-Agent 的 `Trace`：全量历史 + SOTA + 因子库（+ 失败账本 / 错误知识库）。"""

    def __init__(self) -> None:
        self.hist: list[tuple[Hypothesis, Experiment, Feedback]] = []
        self.sota: Experiment | None = None
        self.sota_metric: float | None = None
        self.library: list[Experiment] = []
        self.stall = 0
        # 跨轮去重的键集合（机制短名；RD-Agent 也按 factor_name 去重）
        # 2026-11-26 改：**只在实验成功时**才进来（★4）
        self.seen: set[str] = set()
        # ★4：失败账本 —— 失败只计数不拉黑，`RETRY_BUDGET` 次才拉黑
        self.failures: list[dict] = []
        self.fail_counts: dict[str, int] = {}
        # ★3：错误签名知识库 {signature: {"hint": str, "count": int, "example": str}}
        self.err_kb: dict[str, dict] = {}

    # -- ★4 拉黑判定 ---------------------------------------------------
    def blocked(self) -> set[str]:
        """真正不许再出现的机制名 = 成功过的 ∪ 连续失败达标的。"""
        return set(self.seen) | {k for k, n in self.fail_counts.items() if n >= RETRY_BUDGET}

    def record_failure(self, key: str, error: str) -> str:
        """记一条失败（含错误签名 + 修法提示），返回签名。"""
        sig = _err_sig(error)
        n = self.fail_counts.get(key, 0) + 1
        self.fail_counts[key] = n
        self.failures.append({"mechanism": key, "sig": sig, "n": n,
                              "err": str(error or "")[:400], "ts": time.strftime("%F %T")})
        row = self.err_kb.setdefault(sig, {"hint": _err_hint(sig), "count": 0, "example": ""})
        row["count"] = int(row.get("count") or 0) + 1
        if not row.get("example"):
            row["example"] = str(error or "")[:400]
        while len(self.err_kb) > ERR_KB_MAX:      # 只留最近的（dict 有序）
            self.err_kb.pop(next(iter(self.err_kb)))
        return sig

    # -- ★P2 谱系（2026-11-26）------------------------------------------
    def idx_of(self, exp: Experiment | None) -> int | None:
        """实验对象在 `hist` 里的下标（谱系用；找不到返回 None）。"""
        if exp is None:
            return None
        for i, (_h, e, _f) in enumerate(self.hist):
            if e is exp:
                return i
        return None

    def parents_of(self, idx: int) -> list[int]:
        """第 `idx` 轮参考了哪些历史轮次（老 state 没有该字段 ⇒ `[]`，不是"第 0 轮"）。"""
        try:
            return [int(x) for x in list(self.hist[idx][0].parents)]
        except (IndexError, TypeError, ValueError):
            return []

    def other_branch(self) -> tuple[int, Experiment] | None:
        """「另一条成功分支」：机制名与 SOTA 不同、指标最高且 ok 的那条（P2）。

        RD-Agent `proposal.py` 允许在**两条成功分支上交叉**；我们过去只有 `parent="sota"`
        这一条线 ⇒ 一次换方向就再也回不去。没有 SOTA 或没有别的成功机制时返回 None
        （调用方整段省略，不许拿 SOTA 自己冒充"另一条分支"）。
        """
        sota_idx = self.idx_of(self.sota)
        sota_mech = (self.sota.hypothesis.mechanism if self.sota is not None else "")
        best: tuple[int, Experiment] | None = None
        for i, (h, e, _f) in enumerate(self.hist):
            if i == sota_idx or not e.ok or e.metric is None or e.dup_of:
                continue
            if (h.mechanism or "") == sota_mech:
                continue
            if best is None or float(e.metric) > float(best[1].metric):
                best = (i, e)
        return best

    def fail_text(self, n: int = 5) -> str:
        if not self.failures:
            return "（还没有失败记录）"
        rows = self.failures[-n:]
        return "\n".join(f"- {r['mechanism']}（第 {r['n']} 次失败）：{r['sig']}" for r in rows)

    def kb_text(self, n: int = 4) -> str:
        if not self.err_kb:
            return "（还没有踩过的坑）"
        rows = sorted(self.err_kb.items(), key=lambda kv: -int((kv[1] or {}).get("count") or 0))[:n]
        return "\n".join(f"- `{sig[:90]}` ⇒ {int((v or {}).get('count') or 0)} 次；{(v or {}).get('hint', '')}"
                         for sig, v in rows)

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
                    # 🔴 2026-11-28 老板 m02675：归因必须进下一轮反馈。
                    # 旧实现只渲染五字段 ⇒ `attribution`/`vs_sota` 算出来却从没进过 prompt
                    # （账本里有、模型看不到）。这里**有值才渲染**，保证老 run / legacy 的
                    # prompt 逐字不变（老路径这两个字段是空串）。
                    *([f"Attribution (逻辑漏洞 / 数据问题 / 过拟合迹象): {f.attribution}"]
                      if f.attribution else []),
                    *([f"Experiment notes: {f.notes}"] if f.notes else []),
                    *([f"Quant vs SOTA (逐指标差值): {f.vs_sota}"] if f.vs_sota else []),
                    *([f"Hypothesis verdict (验证通过 / 未通过): {f.verdict}"] if f.verdict else []),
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
                          *([f"Attribution (逻辑漏洞 / 数据问题 / 过拟合迹象): {f.attribution}"]
                            if f.attribution else []),
                          *([f"Experiment notes: {f.notes}"] if f.notes else []),
                          *([f"Quant vs SOTA (逐指标差值): {f.vs_sota}"] if f.vs_sota else []),
                          *([f"Hypothesis verdict (验证通过 / 未通过): {f.verdict}"] if f.verdict else []),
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
def scenario(side: str = "long", objective: str = "mix") -> str:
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
    # 2026-11-26 晚老板令：「这次的挖掘明确是多空组合，但是要对非资金费的、也就是纯价格腿的
    # 收益进行要求」⇒ objective="price" 时改写目标、禁用资金费列、点名盈亏比与胜率口径。
    # 用 eval_core 的常量（`narrow_loop` 不导出 BARS_YEAR；写 getattr(NL,…) 会静默回退 2190=4h）
    bar_h = 365.0 * 24.0 / float(getattr(eval_core, "BARS_YEAR", 2190) or 2190)
    if objective == "price":
        # 2026-11-27 12:34 老板 m05328「赔率优先」：**只有盈亏比是硬闸**，胜率只报告不判
        # ⇒ 文案必须跟着开关注明，否则会被读成「胜率仍要 ≥60%」（11-27 实测踩过：
        # `NL.WIN_RATE_MIN or 0.60` 在闸关掉时仍印 60%）。
        _gates_txt = []
        if NL.PAYOFF_MIN > 0:
            _gates_txt.append(f"盈亏比 >{NL.PAYOFF_MIN:g}")
        if NL.WIN_RATE_MIN > 0:
            _gates_txt.append(f"基础胜率 ≥{NL.WIN_RATE_MIN:.0%}")
        else:
            _gates_txt.append("胜率**只报告、不判闸**（赔率优先）")
        book += ("\n🔴 本轮只认**纯价格腿**：排序指标 = `price_net_ann`（价格腿年化 − 成本腿年化，"
                 "**已剔除资金费**）。资金费腿只报告、不进排序、不进合格判据。\n"
                 "🔴 **禁止**在因子里读取资金费列（`$funding_sum` / `$funding_n`）——"
                 "资金费 carry 已单独注册成正式策略，本轮找的是**价格腿**上的 alpha。\n"
                 f"🔴 老板口径：换手放宽到 ≤{NL.MAX_TURNOVER:g} 次/天；"
                 + "；".join(_gates_txt) + "（逐回合统计、纯价格腿口径）。")
    _gate_line = ""
    if NL.PAYOFF_MIN > 0 or NL.WIN_RATE_MIN > 0:
        _gate_line = (f"· 盈亏比≥{NL.PAYOFF_MIN:g}" if NL.PAYOFF_MIN > 0 else "") + \
                     (f" · 胜率≥{NL.WIN_RATE_MIN:.0%}" if NL.WIN_RATE_MIN > 0 else "") + \
                     "\n（逐回合统计、纯价格腿口径）。"
    return f"""\
# 场景（固定，不可改）
加密 USDT 永续，{bar_h:g}h 横截面面板：92 只标的、2022-01-01 起，逐日宇宙过滤（当日可交易且 qv_rank≤92）。
{book}
成本：taker 5bp/边 + 滑点 5bp/边（= 研究层口径）；资金费按持仓符号真实结算（多头付费、空头收费）。
评价段：dev = {eval_core.DEV_START}~{eval_core.DEV_END}（OOS 绝不进反馈，只在最后对 SOTA 跑一次）。
反向闸（全过才算合格）：净年化>0 · 超额>0 · 卖出≥30 次 · 单年贡献≤70% ·
{NL.MIN_TURNOVER:g}≤换手/天≤{NL.MAX_TURNOVER:g} · 覆盖≥0.9 · 头腰差>0bp
{_gate_line}
"""


SCENARIO = scenario("long")  # 兼容既有引用（默认纯多口径）

#: 评分卡口径的字段表：老 16 列 + 点2 新接的 5 列（面板 21 列）
FIELDS_CARD = NL.FIELDS + """
$oi_value 持仓量名义(USDT，另口径)   $top_lsr 大户账户多空比   $top_cnt 大户账户数
$funding_ann 当前生效资金费年化      $funding_period_h 结算周期(小时)
（$top_lsr/$top_cnt 在 2022 年缺 86% ⇒ P 段不能拿来排序；T/O 段齐）"""


def scenario_card(template: str = SC.DEFAULT_TEMPLATE,
                  window: tuple[str, str] = (SC.TRAIN_START, SC.TRAIN_END)) -> str:
    """评分卡口径的场景段（老板 m00374 / m00415 / m00232）。

    ⚠️ 与 `scenario()` 分开写、不共用一份的原因：老口径那段写死了「92 只 / dev=2022~2024 /
    九条反向闸」，而新口径是「流动性闸门池 / 训练段 2023-01~2026-10 / 三闸 / 10% 持仓」。
    把两套混进一段就又是 2026-11-26 那种"模型按 A 推理、读数按 B 评"的静默错位。
    """
    lf = SC.LEG_FRAC[template]
    bar_h = 24.0 / max(float(getattr(eval_core, "BARS_YEAR", 2190) or 2190) / 365.0, 1e-9)
    return f"""\
# 场景（固定，不可改）
加密 USDT 永续，{bar_h:g}h 横截面面板（**21 列**：老 16 列 + $oi_value/$top_lsr/$top_cnt/$funding_ann/$funding_period_h）。
标的池：**流动性闸门** —— 当日 `is_tradable` 且 20 日成交额 `qv_20d > 20M USDT`（不再固定 92 只；
池宽逐日 49~193 只，2022 段更窄 ⇒ P 段只作压测，不参与选择）。
持仓规则：{SC.legs_rule_text(template)}；本模板 = **{template}**。
方向：由**训练段 RankIC 符号**定（IC<0 就反向用；多空两腿互为反向）。
换仓：按该因子 **IC 半衰期**逐 bar 重排（无滞回带）；半衰期算不出 ⇒ 退回 {SC.HL_FALLBACK} 根（兜底，判据也按这 12 根算）。
成本：taker 5bp/边 + 滑点 5bp/边；资金费按持仓符号真实结算（多头付费、空头收费）。
评价窗口：{window[0]}~{window[1]}（训练段 T；独立验证段已取消，2025-01~2026-10 与 T 重叠、只作报告）。
三闸（**全过**才算合格，其余一律不作判据）：RankIC >{SC.GATE_RANK_IC} · ICIR(逐bar) >{SC.GATE_ICIR} ·
**年化 >{SC.GATE_ANN}**（口径 `{SC.GATE_ANN_BASIS}`：net = 全口径净年化，资金费收支都算；gate = 只当成本不记收入）。
参考线（**不判闸**，只写进报告）：模板夏普、IC 半衰期跟上报数走。
资金费口径：按 `{SC.GATE_ANN_BASIS}` 记；两种口径的读数都会列出来，别只报一条。
评分（0~3 clip 后加权）：RankIC {SC.W_SCORE['rank_ic']:.2f} + ICIR {SC.W_SCORE['icir']:.2f} +
夏普 {SC.W_SCORE['sharpe']:.2f} + 年化 {SC.W_SCORE['ann']:.2f}（年化参考线 {SC.REF['ann']:.4f}）。
回撤、胜率、盈亏比、超额**全部不作判据**（只报告）——别为了它们扭曲因子设计。
"""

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

#: 🔴 2026-11-28 老板点3 / m02675：新三闸口径下的反馈契约（六字段，替代 `FB_SCHEMA_5`）。
#: 老板原话四条 ⇒ ① 明确决策 ② 归因（逻辑漏洞/数据问题/过拟合迹象）+ 实验笔记
#: ③ 与 SOTA 的量化对比 ④ 假设评估 + **下一轮方向建议**（不是直接提新假设）。
FB_SCHEMA_CARD = """回一个 JSON（不要别的话，字段名照抄）：
{"Decision": "yes 或 no —— 本轮最好的因子是否刷新 SOTA（分数严格更高才 yes）",
 "Attribution": "归因：**只选一个主因** —— 逻辑漏洞 / 数据问题 / 过拟合迹象；后面写 1~2 句证据（引用数字或字段名）",
 "Experiment Notes": "实验笔记：这轮假设→实现→读数走了什么、哪里异常、下次要注意什么（2~4 句）",
 "Quant vs SOTA": "与 SOTA 的量化对比：逐项写差值（RankIC / ICIR / 年化 / 夏普 / 换手），SOTA 为空就说没有参照",
 "Hypothesis Verdict": "假设评估：通过 / 未通过 + 一句依据（看的是三闸与分数，不是感觉）",
 "Next Direction": "下一轮**方向建议**（不要直接给具体新假设）：先补哪条闸、往哪个机制族走",
 "Reasoning": "为什么由上面的证据推出这个方向"}"""


# ------------------------------------------------------------------ 主循环
# ---------------------------------------------------------------- L1 / L2 分工
# 🔴 2026-11-27 老板令：「因子筛选」与「策略回测」必须分开。此前用策略层数字
# （`price_net_ann` 之类，某个固定模板跑出来的扣费净年化）当**因子排序依据** ⇒ 测的是
# 「模板 × 因子」：同日实测 `DirectionalPersistence` H=1 净 −95.6% / H=48 净 +32.0%、
# `MergeCooldownBreak` IC 0.0025 却 OOS 净 +18.7%、`CloseCushionScore` IC −0.030 却组合毛 +1.6%
# —— 同一个因子换个持有期就翻面，说明排序被模板决定，不是因子本身。
# ⇒ **L1（因子层，`factor_metrics`）= 唯一排序口径**；**L2（策略层，下面的 `l2_report`）
# 只作报告**，`--rank-l1` 打开时也**绝不参与** metric / decision / SOTA。

#: L1/L2 的缺省评估窗口 = **训练段 T（老板 2026-11-28 点2 决定：取消验证段、拉长训练段）**。
#: 分段正本见 `panel_crypto.PANEL_SEGMENTS`：P=2022 全年（压测、不参与选择）/ T=2023-01-01~2026-10-31 /
#: O=2025-01-01~2026-10-31（**与 T 重叠**：老板取消了独立验证段，O 只作报告，不再当样本外）。
#: ⚠️ 2026-11-28 之前的读数都是 2022-01-01~2024-12-31（旧 dev）⇒ 与今天起的读数**不可比**。
L1_START, L1_END = "2023-01-01", "2026-10-31"

#: L2（策略层）固定模板（2026-11-27 老板 m05029：「取消滞回带，改为半衰期换仓」）。
#:
#: **一律 `hold_band=False`** —— 到点就换成当下的前 N 名，不留 keep 带（不再"排名 ≤ exit_rank 就留着"）。
#: 唯一变化的一维是**换仓间隔**（`rebalance_bars`，单位 = bar）：
#:   * `hl`   = 该因子自己的 IC 半衰期（`factor_metrics.l1_metrics()["half_life_bars"]`；
#:              算不出时退回 `L2_HL_FALLBACK`），这才是老板要的"半衰期换仓"；
#:   * `fast` = 6 根（4h ⇒ 1 天；1h ⇒ 6 小时）；
#:   * `slow` = 24 根（4h ⇒ 4 天；1h ⇒ 1 天）。
#: ⚠️ 三档**只用来回答"这个因子换三种换仓节奏分别值多少"，不用来排序**
#: （排序只看 L1）：同因子换节奏就翻面，正说明那是模板差异、不是因子信息。
L2_HL_FALLBACK = 12
L2_TEMPLATES: dict[str, dict] = {"hl": dict(rebalance_bars=None),
                                 "fast": dict(rebalance_bars=6),
                                 "slow": dict(rebalance_bars=24)}
#: L2 每个模板留的读数（键名直接用 `eval_core` 的 sim 输出，不改名 —— 免得两边对不上）
L2_KEYS = ("net_ann", "price_net_ann", "cost_leg_ann", "turnover_per_day",
           "win_rate_price", "payoff_price", "rt_n")


def _gates_all(g: dict | None) -> bool:
    """判「一批闸全过」。评分卡口径的 `gates` 里有 `all`/`n_fail` 两个非闸键，
    直接 `all(g.values())` 会被 `n_fail=0`（falsy）判成不过 ⇒ 一律走这个函数。"""
    if not g:
        return False
    if "all" in g:
        return bool(g.get("all"))
    return all(bool(v) for v in g.values())


def _card_metrics(card: dict) -> dict:
    """把 `scorecard.evaluate()` 的结果摊成**中文报表键**（供 trace / rounds / 反馈引用）。

    为什么摊开而不是直接挂 `card` 一个键：反馈 prompt 与 trace 渲染都是按中文键取数的，
    摊平后 `_exp_text`/`feedback` 不用改就能引用；原样的完整评分卡另存在 `评分卡` 键里备查。
    """
    l1 = card.get("l1") or {}
    sim = card.get("sim") or {}
    hl = card.get("half_life_bars")
    rb = card.get("rebalance_bars")
    icir = l1.get("rank_icir")
    icir_ann = (float(icir) * math.sqrt(max(float(eval_core.BARS_YEAR), 1.0))
                if isinstance(icir, (int, float)) else None)
    rule = (f"半衰期 {int(hl)} 根" if hl and not card.get("hl_fallback")
            else f"半衰期算不出 ⇒ 退回 {rb} 根（兜底，判据也按它算）")
    sh_g = sim.get("gate_sharpe")
    an_g = sim.get("gate_ann")
    return {
        "模板": card.get("template"), "持仓规则": card.get("legs_rule"),
        "换仓口径": f"{rule}（rebalance_bars={rb}）",
        "RankIC": l1.get("rank_ic_mean"), "ICIR(逐bar)": icir,
        "ICIR(年化)": icir_ann, "半衰期(根)": hl,
        # 两套数并排：`判据*` = 扣资金费（资金费只当成本），`全口径*` = 含资金费收付
        "判据夏普(扣资金费)": sh_g if sh_g is not None else sim.get("sharpe"),
        "判据年化(扣资金费)": an_g if an_g is not None else sim.get("net_ann"),
        "全口径夏普": sim.get("sharpe"), "全口径年化(净)": sim.get("net_ann"),
        # 爆仓（2026-11-28 DEF-20261128-03）：权益归零 ⇒ 年化读数是 None 而不是 NaN。
        # 单列一列，报告/反馈里一眼能分清「爆仓」与「只是没达标 / 缺样本」。
        "爆仓": bool(sim.get("blowup")),
        "被剔除的资金费收入(年化)": sim.get("gate_funding_credit_ann"),
        "判据基座": card.get("gate_basis"),
        "模板超额(同池)": sim.get("excess_ann"), "换手/天": sim.get("turnover_per_day"),
        "评分": card.get("score"), "评分分项": card.get("score_parts"),
        "L1分": card.get("score"), "L1明细": l1,
        "三闸": card.get("gates"), "评分卡": card,
    }


def l2_report(s, panel: pd.DataFrame, *, start: str = L1_START, end: str = L1_END,
              half_life: int | None = None, auto_flip: bool = True) -> dict:
    """策略层（L2）固定模板报告：**同一个因子，三种换仓节奏各跑一遍（无滞回带）**。

    模板参数（`top_n/bottom_n/exit_rank_short/weight_mode`）**只读** `narrow_loop` 的模块常量，
    不改它；唯一变化的维度是 `rebalance_bars`（见 `L2_TEMPLATES`）。
    `auto_flip=True`（缺省）⇒ 每档都按 **dev 段 IC 符号**定向后再跑（老板「反向族正面立项」），
    实际有没有翻写进每档的 `flip_applied`，**方向只由 dev 决定**。

    🔴 本函数的输出**只进报告**（`exp.metrics["L2模板"]` / `rounds.jsonl` 的 `l2` 块），
    **不许**被排序 / decision / SOTA 读到 —— 那会让"因子好坏"又变回"模板好坏"。
    单个模板跑挂（样本不足/引擎异常）只把该模板记成 None/err，不影响其它模板，也绝不抛出。
    """
    kw = dict(top_n=NL.TOP_N, bottom_n=NL.BOTTOM_N, exit_rank_short=NL.EXIT_RANK_SHORT,
              weight_mode=NL.WEIGHT_MODE, start=start, end=end,
              hold_band=False, auto_flip=bool(auto_flip))
    hl = int(half_life) if isinstance(half_life, int) and half_life > 0 else L2_HL_FALLBACK
    out: dict[str, dict] = {}
    for name, params in L2_TEMPLATES.items():
        rb = params.get("rebalance_bars")
        rb = hl if rb is None else int(rb)          # `hl` 档用该因子自己的半衰期
        try:
            sim = eval_core.simulate_strategy(s, panel, rebalance_bars=rb, **kw)
            # `rebalance_bars` 一并记下：一条读数必须能自证"是哪个模板跑出来的"
            out[name] = {"rebalance_bars": rb, "hold_band": False,
                         "flip_applied": sim.get("flip_applied"),
                         **{k: sim.get(k) for k in L2_KEYS}}
        except Exception as e:  # noqa: BLE001 - L2 是报告，挂一个模板不许打断挖掘
            out[name] = {"rebalance_bars": rb, "hold_band": False,
                         **{k: None for k in L2_KEYS},
                         "err": f"{type(e).__name__}: {e}"}
    return out


class RdLoop:
    """RD-Agent 骨架的本地实现（LLM 可注入，便于回归测试不联网）。"""

    def __init__(self, panel: pd.DataFrame | None, out: Path, *, sel: dict,
                 side: str = "long", long_s=None, seed_text: str = "",
                 direction: str = "",
                 llm=None, evolving_n: int = EVOLVING_N, dry_run: bool = False,
                 side_label: str = "", tasks_per_round: int = TASKS_PER_ROUND,
                 concurrency: int = 1, objective: str = "mix",
                 rank_score: bool = False, lineage: str = "sota",
                 rank_l1: bool = False, l1_start: str = L1_START, l1_end: str = L1_END,
                 panel_path: Path | str | None = None,
                 template: str = SC.DEFAULT_TEMPLATE, legacy_gates: bool = False,
                 evaluator: str = "xs",
                 ts_task_timeout: float = TS_TASK_TIMEOUT) -> None:
        self.panel = panel
        #: ★P1 面板文件路径（指纹用**文件字节**；不给就只能哈希内存对象 —— 回归测试那条路）
        self.panel_path = Path(panel_path) if panel_path else None
        self.out = Path(out)
        self.sel = sel
        self.side = side
        self.long_s = long_s
        self.seed_text = seed_text or ""
        #: 初始探索方向（2026-11-28 老板令）：自由文本，**只进提假设的 prompt**，不读种子文件。
        #: 与 `seed_text` 的区别 = 不排除任何机制、只给起手落点（老板要「不用种子、指定恐慌反转类起手」）。
        self.direction = (direction or "").strip()
        self.llm = llm or self._default_llm
        self.evolving_n = evolving_n
        self.dry_run = dry_run
        self.side_label = side_label
        self.tasks_per_round = max(1, int(tasks_per_round))
        self.concurrency = max(1, int(concurrency))
        #: 排序/判据口径（2026-11-26 老板令加）：
        #:   `mix`（缺省）= 老口径（多空超额 / 空头腿增量），读数与老 run 可比；
        #:   `price` = **纯价格腿**（`price_net_ann`，扣成本、剔除资金费）——
        #:   老板要的「对非资金费收益作要求」用这条，资金费只报告不作判据。
        self.objective = (objective or "mix").strip().lower()
        if self.objective not in ("mix", "price"):
            raise ValueError(f"objective 只能是 mix 或 price，得到 {objective!r}")
        #: 是否用加权评分（`eval_core.score_of`）排序；缺省 False ⇒ 与老 run 逐位可比
        self.rank_score = bool(rank_score)
        #: 🔴 2026-11-27 老板令：排序改用 **L1（因子层）** 分（`factor_metrics.l1_score`），
        #: 缺省 False ⇒ 老行为逐字不变。打开后 L2（策略层三档模板）只报告、不进排序。
        #: 优先级：`rank_l1` > `rank_score`（两者同时开时 L1 胜，见 `run()` 的分支顺序）。
        self.rank_l1 = bool(rank_l1)
        self.l1_start = str(l1_start)
        self.l1_end = str(l1_end)
        #: 🔴 2026-11-28 老板点3 / m02675：**评分卡口径**（三闸 + 三模板 + 10% 动态持仓 + 四项加权分）。
        #: 缺省生效（`template=ls`）；`--legacy-gates` 打开 ⇒ 退回旧九闸 + 单指标排序（逐位可比）。
        self.template = (template or SC.DEFAULT_TEMPLATE).strip().lower()
        if self.template not in SC.TEMPLATES:
            raise ValueError(f"template 只能是 {SC.TEMPLATES}，得到 {template!r}")
        self.legacy_gates = bool(legacy_gates)
        if not self.legacy_gates and side == "short":
            # 做法 B（固定多头 + 只挖空头腿）走的是 `NL.evaluate_ls` 的老口径；
            # 评分卡是"一个因子 × 一个模板"，两套口径混在一轮里会把 book 与 gates 搅在一起。
            raise ValueError("--long-factor（做法 B）与评分卡模板互斥：要跑做法 B 请加 --legacy-gates")
        #: 本轮/历史评分卡（每因子一份；summary 与反馈都从这里取）
        self.cards: list[dict] = []
        #: SOTA 的评分卡（不带 panel 对象的纯 dict，可入 state）
        self.sota_card: dict | None = None
        self.near_card: dict | None = None
        #: ★P2 谱系口径：`sota`（缺省）= 老行为逐字不变；`multi` = 额外喂「另一条成功分支」
        self.lineage = (lineage or "sota").strip().lower()
        if self.lineage not in ("sota", "multi"):
            raise ValueError(f"lineage 只能是 sota 或 multi，得到 {lineage!r}")
        self.trace = Trace()
        self.loop_no = 0
        # retries = 429/超时退避次数（★5）；tokens_in/out/usd = ★P4 计量
        self.cost = {"calls": 0, "elapsed": 0.0, "retries": 0,
                     "tokens_in": 0, "tokens_out": 0, "usd": None}
        # 2026-11-27：`--rank-l1` 下「本轮有没有过闸候选」与「本轮赢家」（SOTA 只从过闸池里选）
        self.feedback_blocked = False
        self._last_winner: Experiment | None = None
        # ★P3：每轮 code() 暂存的「保留实现」与「软失败短板」（键 = 因子文件路径）
        self._variants: dict[str, list[dict]] = {}
        self._soft_by_path: dict[str, list[str]] = {}
        # 并发写代码时保护 cost / 错误知识库（★5）
        self._lock = threading.Lock()
        #: B（W11）：prompt 落盘开关与序号（默认开；`ADATA_RD_PROMPTS=0` 关）
        self.log_prompts = LOG_PROMPTS
        self._prompt_n = 0
        self.out.mkdir(parents=True, exist_ok=True)
        # 🔴 2026-12-04 评价器（缺省 xs = 原路径逐位不变；ts = 时序口径走协议）
        #: D4（W9）：ts 的单因子墙钟（秒；0=不设闸）。ts_evaluator 看到这个属性才会走子进程。
        self.ts_task_timeout = float(ts_task_timeout or 0)
        self.ev = EV.make_evaluator(evaluator)
        self.evaluator = self.ev.kind
        self.ev.prepare(self)

    @property
    def fields_text(self) -> str:
        """当前口径的面板字段表：评分卡 = 21 列（含点2 新接的 5 列），老口径 = 16 列。

        判据 = `tests/test_rd_scorecard_wiring.py` W9 —— 新列必须出现在**拆因子 / 写代码**
        的 prompt 里，否则模型以为面板只有 16 列、那 5 个新维度永远没人用（点2 白接）。
        """
        return NL.FIELDS if self.legacy_gates else FIELDS_CARD

    @property
    def fields_text_for(self) -> str:
        """按评价器取字段表（ts 走协议；xs 与 `fields_text` 逐字相同）。"""
        if self.ev.kind != "xs":
            return self.ev.fields_text(self)
        return self.fields_text


    # -- LLM ---------------------------------------------------------
    def _default_llm(self, messages: list[dict], *, max_tokens: int):
        # ★P4：把 `_call` 的**整个 dict** 返回（含 `usage`）⇒ `_ask` 才能记 token；
        # 老版本只回 `text`，token 记账就永久是 0（静默丢账）。
        return NL._call(messages, sel=self.sel, max_tokens=max_tokens)

    def _usd_of(self) -> float | None:
        """按 `PRICE_USD_PER_MTOK` 换算美元；**表里没有该模型 ⇒ None**（不许编数）。"""
        price = PRICE_USD_PER_MTOK.get(str((self.sel or {}).get("model") or ""))
        if not price:
            return None
        return (float(self.cost["tokens_in"]) * float(price[0])
                + float(self.cost["tokens_out"]) * float(price[1])) / 1e6

    def _ask(self, prompt: str, *, max_tokens: int) -> tuple[str, float]:
        """一次 LLM 调用；429 / 超时 / 5xx 做两次指数退避（★5，原版 loop 自带重试）。

        B（2026-12-04 W11）：调用前先把**完整 prompt** 落盘（`prompts/r{N}.txt`）——
        失败轮也能留下证据（W10 之前 prompt 不落盘，只能靠"行为旁证"复核模板有没有生效）。
        """
        if self.log_prompts:
            self._log_prompt(prompt, max_tokens)
        t0 = time.time()
        last: Exception | None = None
        txt = None
        for attempt in range(3):
            try:
                txt = self.llm([{"role": "user", "content": prompt}], max_tokens=max_tokens)
                break
            except Exception as e:  # noqa: BLE001 - 只有"可重试"的才退避，其余原样抛
                last = e
                msg = f"{type(e).__name__}: {e}".lower()
                if attempt >= 2 or not any(k in msg for k in _RETRYABLE):
                    raise
                with self._lock:
                    self.cost["retries"] += 1
                time.sleep(2 ** attempt)
        if txt is None:                        # pragma: no cover - 上面要么 break 要么 raise
            raise last or RuntimeError("LLM 调用失败")
        text, tin, tout = _split_llm(txt)      # ★P4：str（测试桩）或 dict（含 usage）
        dt = time.time() - t0
        with self._lock:
            self.cost["calls"] += 1
            self.cost["elapsed"] += dt
            self.cost["tokens_in"] += int(tin)
            self.cost["tokens_out"] += int(tout)
            self.cost["usd"] = self._usd_of()  # 表里没单价 ⇒ None（诚实留空，不编数）
        return text, dt

    def _log_prompt(self, prompt: str, max_tokens: int) -> dict:
        """把一次 LLM 的**完整 prompt** 追加进 `prompts/r{N}.txt`（B：可复现、失败轮也写）。

        · 一轮一个文件（`r{loop_no}.txt`），同一轮里多次调用按出现顺序追加、带分隔头；
        · 只写 prompt 正文 —— 里面**没有**任何 key/token（密钥在 `model_picker` 的环境里，不进 prompt）；
        · `ADATA_RD_PROMPTS=0` 可关（默认开）。
        """
        d = Path(self.out) / "prompts"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"r{max(1, int(self.loop_no))}.txt"
        with self._lock:
            self._prompt_n += 1
            seq = self._prompt_n
        head = (f"\n\n########## prompt #{seq} · round {self.loop_no} · "
                f"{time.strftime('%F %T')} · max_tokens={int(max_tokens)} "
                f"· chars={len(prompt)} ##########\n")
        with p.open("a", encoding="utf-8") as fh:
            fh.write(head + prompt + "\n")
        return {"file": f"prompts/r{max(1, int(self.loop_no))}.txt",
                "bytes": int(p.stat().st_size)}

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
        if self.ev.kind != "xs":
            # 时序：场景段 = TASK_TMPL_TS（含 MECHANISM/HYPOTHESIS/自验闭环/内存纪律）
            parts = [self.ev.scenario_block(self)]
        else:
            parts = ([scenario_card(self.template, (self.l1_start, self.l1_end))
                      if not self.legacy_gates else scenario(self.side, self.objective)])
        if self.side == "short":
            parts.append("# 🔴 本轮是「空头腿」候选（做法 B）\n"
                         "多头腿已固定、不归你选；你的分数**越大越该做空**（下游取最高分做空）。\n"
                         "不许把多头分数取负号；资金费单独排序已证伪，只能当辅助项。\n"
                         "目标是让「多空组合的同池超额」高于「空头腿用多头分数镜像」。\n")
        parts += [f"# 面板字段\n{self.fields_text_for}\n",
                  f"# 历史实验（全量 trace）\n{self.trace.render_all(self.evolving_n)}\n",
                  f"# 上一轮（重点参考）\n{self.trace.render_last()}\n",
                  f"# SOTA（当前最优，重点参考；可以在这上面改）\n{self.trace.render_sota()}\n"]
        # ★P2 谱系（2026-11-26）：`multi` 才加「另一条成功分支」——`sota` 模式下这段**一个字都不出现**
        # ⇒ 老 run 的 prompt 逐字不变（T25b 用 sha256 钉住）。
        parents: list[int] = []
        sota_idx = self.trace.idx_of(self.trace.sota)
        if sota_idx is not None:
            parents.append(sota_idx)
        if self.lineage == "multi":
            ob = self.trace.other_branch()
            if ob is not None:
                ob_idx, ob_exp = ob
                parts.append(
                    f"# 另一条成功分支（可与 SOTA 交叉）\n"
                    f"第 {ob_idx} 轮 · 机制 {ob_exp.hypothesis.mechanism}：{_exp_text(ob_exp)}\n"
                    f"## Code Implementation\n```python\n{(ob_exp.code or '')[:2000]}\n```\n"
                    f"两条分支**机制不同但都成功** —— 本轮可以只改一条，也可以把两者的信息交叉"
                    f"（此时 `mutation` 写清交叉的是哪两处；`parent` 仍填 sota/last/new）。\n")
                if ob_idx not in parents:
                    parents.append(ob_idx)
        # D2（W9）：xs 的「因子库**等权合成**后再比」是横截面口径（ts 的 run() 从不算 composite）
        # ⇒ ts 分支只把它当「已探索机制清单」用，不许提示模型去优化一个不存在的合成口径。
        # xs 分支的两段文本**逐字不变**（冻结口径）。
        if self.ev.kind != "xs":
            parts += [f"# 已探索机制（同一机制不要重复提；本赛道**不做因子合成**，"
                      f"每个因子独立评价）\n{self.trace.library_text()}\n",
                      f"# 本轮策略\n{stall}\n{rag}\n"]
        else:
            parts += [f"# 因子库（已超过历史 SOTA 的因子；新因子会与它们**等权合成**后再比）\n"
                      f"{self.trace.library_text()}\n",
                      f"# 本轮策略\n{stall}\n{rag}\n"]
        if self.seed_text:
            parts.append(f"# 方向参考（种子，不是必须照做）\n{self.seed_text[:2500]}\n")
        if self.direction:
            parts.append("# 初始探索方向（老板指定）\n"
                         f"{self.direction[:1200]}\n"
                         "本轮的假设要**从这个方向里取一个具体机制**（可以细化、拆分、加条件），"
                         "并在 `reason` 里写清它相对这个方向里的既有做法改了什么；"
                         "不要把方向原文当结论抄回来。\n"
                         # 2026-11-28 老板拍板 A：方向是起点不是围墙 —— 停滞时该换族，
                         # 否则方向文本会压过上面那条"允许换新方向"（实测连 6 轮 parent=last 在同一族里微调）。
                         f"⚠️ 本方向是**起点，不是围墙**：连续 {STALL_ROUNDS} 轮没有突破"
                         "（SOTA 未刷新、最好一条也没变好）就**换一个机制族**，可以离开本方向；"
                         "换族时在 `reason` 里写明放弃的是哪一族、为什么放弃。\n")
        parts.append(f"# 输出\n{HYP_SCHEMA}")
        txt, _ = self._ask("\n".join(parts), max_tokens=8000)
        d = NL._json_of(txt)
        hyp = Hypothesis(hypothesis=str(d.get("hypothesis") or "").strip(),
                         reason=str(d.get("reason") or ""),
                         mechanism=str(d.get("mechanism") or "").strip(),
                         formula=str(d.get("formula") or ""),
                         parent=str(d.get("parent") or "new").strip().lower(),
                         mutation=str(d.get("mutation") or ""),
                         side=self.side, parents=list(parents))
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
        seen = set(self.trace.blocked())
        retry_left = max(RETRY_BUDGET - 1, 0)
        parts = [f"# 任务\n把下面这条**假设**拆成 {self.tasks_per_round} 个**互相独立**的因子实现"
                 f"（每个因子一个文件、各自算分；不是同一公式换参数）。\n",
                 f"# 假设\n{_hyp_text(hyp)}\n",
                 f"# 面板字段\n{self.fields_text_for}\n",
                 f"# 已经试过的机制（名字不要再撞）\n"
                 + ("、".join(sorted(seen)) if seen else "（还没有）") + "\n",
                 f"# 失败记录（跑不起来 / 被闸挡掉的；同名机制还能重试 {retry_left} 次）\n"
                 f"{self.trace.fail_text()}\n",
                 f"# 以前踩过的坑（同类错误别再犯）\n{self.trace.kb_text()}\n"]
        # W24：ts 赛道把「禁横截面」的具体禁止清单摆到**拆解规格**这一步（xs 的 plan prompt 逐字不变）。
        # 为什么：W22 的 CS 违规是 plan 阶段就把 `rank_cs` 写进规格的（代码注释写明「规格指定的」）。
        if self.ev.kind != "xs" and hasattr(self.ev, "rules_block"):
            parts.append(self.ev.rules_block(self) + "\n")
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
        contract = (self.ev.contract(self) if self.ev.kind != "xs"
                    else (NL.CONTRACT_SHORT if self.side == "short" else NL.CONTRACT))
        parent_code = ""
        if hyp.parent in ("sota", "last"):
            src = self.trace.sota if hyp.parent == "sota" else (
                self.trace.hist[-1][1] if self.trace.hist else None)
            if src is not None and src.code:
                parent_code = (f"# 父本代码（{hyp.parent}；`mutation` 只改这一处，其余不要动）\n"
                               f"```python\n{src.code[:4000]}\n```\n")
        # 文件名带机制 slug（★5）：同 `--out-dir` 重跑时不同机制不再互覆盖
        # （队友对拍挑出的缺陷：旧名只有 轮号+序号，第二次跑会把第一次的因子文件覆盖掉）
        slug = re.sub(r"[^A-Za-z0-9]+", "", task.name or "")[:24].lower() or f"f{idx}"
        base = f"factor_r{self.loop_no}_h{idx}_{slug}"
        path = self.out / f"{base}.py"
        err_hist = []
        # ★P3（2026-11-26）：软失败（覆盖率/区分度不够）**不再当实现失败丢掉** ——
        # 那份代码留成 variant，再给 `CODE_EVOLVE` 次改进机会；第二次仍软失败就照样拿去评价。
        kept: list[dict] = []          # 保留的实现 [{path, issues, metric}]
        soft_issues: list[str] = []
        evolve_left = CODE_EVOLVE if hyp.parent in ("sota", "last") else 0
        for attempt in range(1, CODE_TRIES + 1):
            parts = [f"# 任务\n把下面这个**因子实现**写成代码（本轮共 {self.tasks_per_round} 个因子，"
                     f"这是第 {idx} 个：{task.name}）。\n",
                     f"# 因子规格\n名称 {task.name}\n机制 {task.mechanism}\n"
                     f"怎么算 {task.formulation or task.description}\n变量 {task.variables}\n",
                     f"# 所属假设（方向）\n{_hyp_text(hyp)}\n",
                     f"# 面板字段\n{self.fields_text_for}\n"]
            if parent_code:
                parts.append(parent_code)
            if self.trace.err_kb:                       # ★3：跨轮错误知识库
                parts.append(f"# 以前踩过的坑（同类错误别再犯）\n{self.trace.kb_text()}\n")
            if soft_issues:                             # ★P3：软失败的改进指令（不是硬错）
                parts.append("# 上一版**能跑但不合格**（软失败：输出合法、质量不够）\n"
                             + "\n".join(soft_issues[-2:]) + "\n"
                             "只改这几处短板（放宽预热窗口 / 换更稠密的字段 / 给出连续可比的打分），"
                             "**别换机制、别重写整个式子**。\n")
            if err_hist:
                parts.append("# 上一次的错误（原样给你，改掉它）\n" + "\n".join(err_hist[-2:]) + "\n")
            parts.append(f"# 代码契约\n{contract}")
            # D7（W9）：ts 的代码输出更长（DataFrame+注释+防御式取列），16k 实测 7 次被截断；
            # 提到 24k（仍保留 `NL._call` 内层的翻倍重试到 32k）。xs 保持 16000 逐位不变。
            _mt = CODE_MAX_TOKENS_TS if self.ev.kind != "xs" else 16000
            txt, _ = self._ask("\n".join(parts), max_tokens=_mt)
            try:
                code = NL._code_of(txt)
            except ValueError as e:
                err_hist.append(f"第 {attempt} 次：{e}")
                continue
            # 硬失败重试覆盖同一个文件名（老行为，T7/T12 依赖）；软失败留下的改进版才有 `_v{n}`
            vpath = path if not kept else self.out / f"{base}_v{len(kept) + 1}.py"
            vpath.write_text(code, encoding="utf-8")
            if self.dry_run:
                kept.append({"path": str(vpath), "issues": [], "metric": None})
                self._variants[str(vpath)] = kept
                self._soft_by_path[str(vpath)] = []
                return code, "", vpath
            if self.ev.kind != "xs":
                _s, err = self.ev.probe(vpath, self.panel)
            else:
                _s, err = NL.probe_exec(vpath, self.panel)
            if _s is not None:
                kept.append({"path": str(vpath), "issues": [], "metric": None})
                self._variants[str(vpath)] = kept
                self._soft_by_path[str(vpath)] = []
                return code, "", vpath
            issues = _soft_issues(err)
            if err.startswith("timeout："):
                # D4（W9）：单因子墙钟到点（子进程被 kill）⇒ **不再重试**。
                # 老逻辑会连试 3 次 ⇒ 3×600 s 全烧在同一个病态因子上，整批还是被拖死。
                err_hist.append(f"第 {attempt} 次超时：{err}")
                break
            if not issues:                              # 硬失败 ⇒ 继续自愈（老行为）
                err_hist.append(f"第 {attempt} 次运行失败：{err[-1200:]}")
                continue
            kept.append({"path": str(vpath), "issues": issues, "metric": None})
            soft_issues = issues
            if evolve_left > 0:
                evolve_left -= 1
                err_hist.append(f"第 {attempt} 次能跑但差（软失败）：{issues[0]}")
                continue
            # 软失败且不再改进 ⇒ 把这份交给 run()：照样评价，短板记进 exp.soft_issues
            self._variants[str(vpath)] = kept
            self._soft_by_path[str(vpath)] = list(issues)
            return code, "", vpath
        self._variants[str(path)] = kept
        self._soft_by_path[str(path)] = []
        return "", "\n".join(err_hist[-3:]), (Path(kept[-1]["path"]) if kept else path)

    # -- ④ run（评价 + 组合口径）-------------------------------------
    def _dup_check(self, s: pd.Series) -> tuple[str, float | None]:
        """与 SOTA / 因子库比横截面相关（`dedup.cross_section_corr` = 逐 bar rank 相关的均值）。

        为什么要在**循环里**做：原版 `factor_runner.py:46-61` 每轮都跑去重；我们过去只在
        终验 `native_verify` 里跑 ⇒ 换皮因子照样刷新 SOTA、进因子库（`RD-Agent对比` ★1）。
        阈值 `dedup.CORR_DUP = 0.90`（马甲的正确刻度是横截面，不是时序池化）。
        """
        refs: list[tuple[str, pd.Series]] = []
        if self.trace.sota is not None and self.trace.sota.scores is not None:
            refs.append((self.trace.sota.hypothesis.mechanism or "SOTA", self.trace.sota.scores))
        for e in self.trace.library:
            if e.scores is not None:
                refs.append((e.hypothesis.mechanism or (e.tasks[0].name if e.tasks else "库因子"),
                             e.scores))
        best_r: float | None = None
        best_name = ""
        for name, ref in refs:
            try:
                r = dedup.cross_section_corr(s, ref)
            except Exception:  # noqa: BLE001 - 相关算不出来不许打断评价
                continue
            if r is None or (isinstance(r, float) and np.isnan(r)):
                continue
            if best_r is None or float(r) > best_r:
                best_r, best_name = float(r), name
        if best_r is not None and best_r >= dedup.CORR_DUP:
            return best_name, round(best_r, 4)
        return "", (round(best_r, 4) if best_r is not None else None)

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

    # -- ③P3 软失败的"放行加载"：临时让 `probe_exec` 不计质量门 -------------
    def _soft_call(self, path: Path, fn):
        """在「目标因子能被加载」的 `probe_exec` 下执行 `fn()`；其它文件仍走原实现。

        为什么不改 `narrow_loop.py`：本轮写权限边界（只动 rd_loop/测试/报告），而且那条覆盖率门
        对**正常评价**是必须的（它挡的是"看起来成功、其实算不出 IC"的假成功）。软失败是
        "自己知道不达标、但仍要看一眼读数"的窄场景，只在这里临时放宽、退出即还原。
        """
        orig = NL.probe_exec
        target = str(Path(path).resolve())

        def _probe(p, pnl):
            try:
                if str(Path(p).resolve()) == target:
                    return _load_factor(Path(p), pnl), ""
            except Exception as e:  # noqa: BLE001 - 加载失败照旧当错误报给上层
                return None, f"{type(e).__name__}: {e}"
            return orig(p, pnl)

        NL.probe_exec = _probe
        try:
            return fn()
        finally:
            NL.probe_exec = orig

    def _soft_probe(self, path: Path):
        with _SOFT_LOCK:
            return self._soft_call(path, lambda: NL.probe_exec(path, self.panel))

    def _soft_evaluate(self, path: Path, fn):
        with _SOFT_LOCK:
            return self._soft_call(path, fn)

    def _l1_fill(self, exp: Experiment, s) -> None:
        """挂上 L1（因子层，唯一排序口径）明细/分数 + L2（策略层，只报告）三档模板读数。

        L1 算不出来（因子退化 / 窗口内不够样本 / 因子与面板对不齐）⇒ `L1分=None` 并把病因写进
        `L1明细["err"]` 与 `soft_issues`：**不是崩溃，是"这个因子不可排序"**（fail-closed：
        不会被当成 0 分混进排名）。L2 挂了同理只留痕，绝不打断挖掘。
        """
        try:
            # 按 IC 定向（老板 2026-11-27 m05029）：`NL.evaluate(auto_flip=True)` 已按 **dev 段**
            # RankIC 符号决定用正向还是反向，这里必须**跟着同一个方向**算 L1，
            # 否则会出现「策略层是反向跑的、因子层按正向打分」的口径错位。
            flip = bool(exp.metrics.get("翻向(auto_flip)"))
            s_use = (-s) if flip else s
            detail = FM.l1_metrics(s_use, self.panel, start=self.l1_start, end=self.l1_end)
        except Exception as e:  # noqa: BLE001 - 评不出来是"不可排序"，不是循环崩
            reason = f"{type(e).__name__}: {e}"
            exp.metrics["L1分"] = None
            exp.metrics["L1明细"] = {"err": reason}
            exp.soft_issues = list(exp.soft_issues) + [f"L1 无法评分：{reason[:200]}"]
        else:
            exp.metrics["L1明细"] = detail
            exp.metrics["L1分"] = FM.l1_score(detail)
        try:
            hl = None
            _d = exp.metrics.get("L1明细")
            if isinstance(_d, dict):
                hl = _d.get("half_life_bars")
            exp.metrics["L2模板"] = l2_report(s, self.panel, start=self.l1_start,
                                              end=self.l1_end, half_life=hl)
        except Exception as e:  # noqa: BLE001 - 同上：L2 是报告，挂了只留痕
            exp.metrics["L2模板"] = {"err": f"{type(e).__name__}: {e}"}

    def run(self, hyp: Hypothesis, task: Task, code: str, idx: int, path: Path) -> Experiment:
        if self.ev.kind != "xs":
            return self.ev.run(self, hyp, task, code, idx, path)
        # ★P3：软失败短板由 `code()` 按「因子文件路径」暂存（不改 run() 的签名，
        # 老调用方/T15 那种打桩 run 的回归都还在用 5 参数版本）
        soft = list(self._soft_by_path.pop(str(path), []) or [])
        exp = Experiment(hypothesis=hyp, tasks=[task], code=code, path=str(path), task_idx=idx,
                         soft_issues=soft)
        if self.dry_run:
            exp.ok, exp.err = True, ""
            return exp
        if not code or not path.is_file():
            exp.ok, exp.err = False, "没有可用代码（自愈用尽）"
            return exp
        if exp.soft_issues:                    # ★P3：软失败因子照样拿值（跳过覆盖率/区分度门）
            s, err = self._soft_probe(path)
        else:
            s, err = NL.probe_exec(path, self.panel)
        if s is None:
            exp.ok, exp.err = False, err
            return exp
        exp.scores = s
        if not self.legacy_gates:
            # ── 🔴 评分卡主路（老板 2026-11-28 点3 口径）──────────────────────────
            # 一个因子 × 一个模板：L1 指标 → IC 符号定方向 → 半衰期定换仓 → 模板回测
            # → 三闸（RankIC>0.03 / 逐bar ICIR>0.2 / 年化>0，m02675）→ 四项加权分。
            # `ev` 用哨兵 dict 让下面的老口径后处理原样跑（换皮/组合/variants 仍然要做）。
            try:
                card = SC.evaluate(s, self.panel, template=self.template,
                                   start=self.l1_start, end=self.l1_end)
            except Exception as e:  # noqa: BLE001 - 评不出来是"这条不可评"，不是循环崩
                exp.ok, exp.err = False, f"评分卡失败：{type(e).__name__}: {e}"
                return exp
            self.cards.append(card)
            exp.ok = True
            exp.metrics = _card_metrics(card)
            exp.gates = dict(card.get("gates") or {})
            exp.metric = card.get("score")
            exp.score_parts = dict(card.get("score_parts") or {})
            ev = {"ok": True, "metrics": exp.metrics, "legs": {}, "gates": exp.gates,
                  "_card": card}
        elif self.side == "short":
            _hkw_sh = dict(hl_rebalance=True, hold_band=False) if self.rank_l1 else {}
            ev = (self._soft_evaluate(path, lambda: NL.evaluate_ls(
                      path, self.panel, long_s=self.long_s, **_hkw_sh))
                  if exp.soft_issues else NL.evaluate_ls(
                      path, self.panel, long_s=self.long_s, **_hkw_sh))
            metric_key = "空头腿超额(dev)"
            if self.objective == "price":
                metric_key = "纯价格腿增量(dev)"
        else:
            # 2026-11-27 老板 m05029「反向族正面立项…根据 IC 的用法决定怎么用」：
            # 新口径（`--rank-l1`）下按 **dev 段** IC 符号自动定向；老口径缺省不翻（逐位可比）。
            # 🔴 2026-11-27 老板 m05694「为什么现在是每根都换？它半衰期 12 根」：
            # 新口径同时把换仓改成**半衰期**（`hl_rebalance=True` ⇒ `hold_band=False`、
            # `rebalance_bars=该因子 IC 半衰期`），否则换手/赔率/价腿/九条闸评的都是
            # "滞回带 + 逐 bar 重排"这个没人打算用的模板。
            _hkw = dict(hl_rebalance=True, hold_band=False) if self.rank_l1 else {}
            ev = (self._soft_evaluate(path, lambda: NL.evaluate(
                      path, self.panel, auto_flip=self.rank_l1, **_hkw))
                  if exp.soft_issues else NL.evaluate(
                      path, self.panel, auto_flip=self.rank_l1, **_hkw))
            metric_key = "超额(同池,dev)"
            if self.objective == "price":
                # 2026-11-26 老板令：新挖掘要求**纯价格腿**（剔除资金费）的收益
                metric_key = "纯价格腿年化(dev)"
        if not ev.get("ok"):
            exp.ok, exp.err = False, str(ev.get("err") or "评价失败")
            return exp
        exp.ok = True
        exp.metrics = ev.get("metrics") or {}
        exp.legs = ev.get("legs") or {}
        exp.gates = ev.get("gates") or {}
        if ev.get("_card") is not None:
            # 评分卡主路：metric/metrics/gates 已在上面填好，不再按老口径重算
            m = exp.metric
        elif self.rank_l1:
            # 🔴 2026-11-27：排序口径换成 L1（因子层）。L2（策略层三档模板）同时挂上，
            # 但它**只进报告** —— 下面 metric 只读 `L1分`，绝不读 L2 的任何键。
            self._l1_fill(exp, s)
            metric_key = "L1分"
            m = exp.metrics.get(metric_key)   # ← 与上面同一常量，别再写字面量（否则改键不复位）
        elif self.rank_score:
            # 老板 m03853「需要有一个评分公式」：显式加权分。
            # 🔴 2026-11-27 修 bug：这里原来把 `exp.metrics`（中文键）直接喂给 `score_of`，
            # 它要的是 sim 的英文键（price_net_ann / IC / …）⇒ 全 None ⇒ 分数恒 None，
            # 于是 `--rank-score` 一开就等于"所有因子同分"，从未真正生效过（当时没用例覆盖）。
            # 现在直接读 `NL.evaluate()` 预先算好的两个分：
            #   探索分（不看闸）→ 排序 / SOTA 演进用（硬闸清零会让整批同分、没梯度）
            #   评分（进闸）    → 报告里判 qualified 用
            rank = exp.metrics.get("探索分(score,不看闸)")
            qual = exp.metrics.get("评分(score)")
            exp.score_parts = {"探索分(score,不看闸)": rank, "评分(score)": qual}
            metric_key = "探索分(score,不看闸)"
            m = rank
        else:
            m = exp.metrics.get(metric_key)
        exp.metric = float(m) if isinstance(m, (int, float)) else None
        # ★1 在线换皮闸：与 SOTA / 因子库横截面相关 ≥ 阈值 ⇒ 标注（不进 SOTA 候选）
        exp.dup_of, exp.dup_corr = self._dup_check(s)
        if exp.dup_of:
            # ★P3：换皮是"能跑但不算新发现"——与覆盖率/区分度同属软失败（不重挖，只留痕）
            exp.soft_issues = list(exp.soft_issues) + [
                f"与 {exp.dup_of} 换皮（ρ={exp.dup_corr} ≥ {dedup.CORR_DUP}）⇒ 不算新发现"]
        # RD-Agent 的组合口径：新因子与因子库等权合成后再比（只对纯多有意义）
        comp_s = self._composite_scores(s) if self.side == "long" else None
        if comp_s is not None:
            kw = dict(top_n=NL.TOP_N, exit_rank=NL.EXIT_RANK, bottom_n=NL.BOTTOM_N,
                      exit_rank_short=NL.EXIT_RANK_SHORT, weight_mode=NL.WEIGHT_MODE,
                      start=eval_core.DEV_START, end=eval_core.DEV_END)
            sim = eval_core.simulate_strategy(comp_s, self.panel, **kw)
            exp.composite = {k: sim.get(k) for k in
                             ("net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day")}
        # ★P3：只给最终那份填读数（前面的软失败版没被评过 ⇒ metric 保持 None，别伪造）
        for v in self._variants.get(str(path), []):
            if str(v.get("path")) == str(path):
                v["metric"] = exp.metric
        return exp

    # -- ⑤ feedback（5 字段 + 客观 decision；一轮多个因子时按"最好那条"判）----
    def feedback(self, hyp: Hypothesis, exps: list[Experiment]) -> Feedback:
        if self.ev.kind != "xs":
            return self.ev.feedback(self, hyp, exps)
        if not self.legacy_gates:
            return self._feedback_card(hyp, exps)
        sota_m = self.trace.sota_metric
        ok_exps = [e for e in exps if e.ok and e.metric is not None]
        # ★1：换皮的因子不许刷新 SOTA —— 它只是"SOTA 的又一次测量"，不是新发现
        cands = [e for e in ok_exps if not e.dup_of]
        dups = [e for e in ok_exps if e.dup_of]
        decision = False

        def _comp(e: Experiment):
            """合成读数（因子库等权合成后跑 sim 的 `excess_ann`）—— 它也是**策略层**数字。

            🔴 `--rank-l1` 下**不进**排序/decision（只留在 `exp.composite` 报告里）：
            否则"因子好坏"又被模板糊住，等于白拆。
            """
            if self.rank_l1 or not e.composite:
                return None
            return e.composite.get("excess_ann")

        if cands:
            # 🔴 2026-11-27（老板「赔率优先」+ 4h 第一轮实测）：`--rank-l1` 下 **SOTA 必须是过闸的因子**。
            # 实测教训：L1 只认 IC ⇒ 模型刷出「半衰期 2 根、换手 9.5/天、纯价腿 −95%」的因子，
            # IC t=22 很漂亮但成本吃光（12 条无一过闸），而旧逻辑照样让它当 SOTA ⇒ 搜索被带偏。
            # 所以：L1 分继续做**演化梯度**（反馈里照样看分数），但"最佳因子"只在**可交易且过闸**的集合里产生；
            # 一条都不过闸 ⇒ SOTA 不更新，并在反馈里明说「先把换手压回上限、把赔率做上去」。
            pool = cands
            if self.rank_l1:
                pool = [e for e in cands if _gates_all(e.gates)]
                if not pool:
                    self.feedback_blocked = True
            else:
                self.feedback_blocked = False
            if pool:
                best = max([e.metric for e in pool]
                           + [v for v in (_comp(e) for e in pool) if v is not None])
                decision = bool(sota_m is None or best > sota_m + 1e-12)
            for e in cands:                       # 单因子排序指标与合成读数取最大，作为该条的"指标"
                _c = _comp(e)
                e.metric = float(max([e.metric] + ([_c] if _c is not None else [])))
            if pool:
                self._last_winner = max(pool, key=lambda e: e.metric)
        fb = Feedback(decision=decision, mode="heuristic")
        if not ok_exps:
            why = "；".join(f"{e.tasks[0].name}: {e.err[:80]}" for e in exps) if exps else "没有因子"
            fb.observations = f"本轮没能评价任何因子：{why[:300]}"
            fb.hypothesis_evaluation = "假设没有被检验（代码没跑起来），不算推翻也不算支持。"
            fb.reason = "先把编译/运行跑通再谈经济逻辑。"
            return fb
        best_exp = self._last_winner or max(cands or ok_exps, key=lambda e: e.metric)
        table = ("| 因子 | 机制 | 排序指标 | 换手/天 | ok | 换皮 |\n|:--|:--|--:|--:|:--|:--|\n"
                 + "\n".join(f"| {e.tasks[0].name} | {e.tasks[0].mechanism} | {_num(e.metric)} | "
                             f"{_num((e.metrics or {}).get('换手/天'))} | {e.ok} | "
                             f"{(e.dup_of + ' ρ=' + f'{e.dup_corr:.3f}') if e.dup_of else '—'} |"
                             for e in exps)
                 + f"\n| **SOTA（历史）** | {self.trace.sota.hypothesis.mechanism if self.trace.sota else '—'} "
                   f"| {_num(sota_m)} | — | — |")
        gates = json.dumps(best_exp.gates or {}, ensure_ascii=False)
        prompt = "\n".join([
            scenario(self.side, self.objective),
            f"# 本轮假设\n{_hyp_text(hyp)}\n",
            f"# 本轮读数（{len(exps)} 个因子，当前 vs SOTA）\n{table}\n",
            f"# 最好的那条的反向闸\n{gates}\n",
            "# 判读要求\n"
            "- 先看排序指标：多空/空头腿看「空头腿增量」，纯多看「同池超额」；净年化会被 beta 骗。\n"
            "- 换手 >0.5/天 = 成本撑不住，要在判词里点名；<0.05/天 = 退化成买入持有。\n"
            "- 「Replace Best Result」：**任何小改进都算 yes**（RD-Agent 口径），但要引用数字。\n"
            "- 「换皮」列非空 = 与 SOTA/因子库横截面相关 ≥0.90 ⇒ 它**不算新发现**、不能刷新 SOTA。\n"
            + ("- 🔴 **本轮没有任何一条过闸** ⇒ SOTA 不更新（这是老板 2026-11-27「赔率优先」的口径）。"
               "判词必须点名「卡在哪条闸」（换手超上限 / 盈亏比 <1.5 / 净年化为负），"
               "下一条假设要先把那条闸做绿，再谈把分数抬高。\n" if self.feedback_blocked else ""),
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

    def _feedback_card(self, hyp: Hypothesis, exps: list[Experiment]) -> Feedback:
        """评分卡口径的反馈（老板 2026-11-28 点3 四条契约）。

        客观部分由**代码**定（decision / 闸 / 与 SOTA 差值 / 卡点 / 换手引导），模型只负责
        归因与方向建议 —— 模型不回或回坏，客观判读照样完整（`mode="heuristic"`）。
        """
        rows: list[dict] = []
        by_name: dict[str, Experiment] = {}
        for e in exps:
            c = (e.metrics or {}).get("评分卡")
            if not e.ok or not isinstance(c, dict):
                continue
            r = dict(c)
            r["factor"] = e.tasks[0].name
            r["dup_of"] = e.dup_of
            rows.append(r)
            by_name[e.tasks[0].name] = e
        sota = self.sota_card
        cand = [r for r in rows if not r.get("dup_of")]
        passed = [r for r in cand if (r.get("gates") or {}).get("all")]
        self.feedback_blocked = bool(rows) and not passed
        winner = max(passed, key=lambda r: (r.get("score") if r.get("score") is not None else -9e9),
                     default=None)
        best = winner or max(rows, key=lambda r: (r.get("score") if r.get("score") is not None else -9e9),
                             default=None)
        decision = False
        if winner is not None:
            sm = (sota or {}).get("score")
            decision = bool(sm is None or (winner.get("score") or -9e9) > float(sm) + 1e-12)
        self.near_card = SC.pick_near_miss(rows)
        if decision:
            self.sota_card = winner
            self._last_winner = by_name.get(winner.get("factor") or "")
        else:
            self._last_winner = None
        fb = Feedback(decision=decision)
        if not rows:
            why = "；".join(f"{e.tasks[0].name}: {e.err[:80]}" for e in exps) or "没有因子"
            fb.observations = f"本轮没有可评因子：{why[:280]}"
            fb.verdict = "假设未被检验（实现或评价没过），不算支持也不算推翻。"
            fb.attribution = "不可归因：没有可评因子（先查实现/数据，再谈经济逻辑）"
            fb.notes = fb.observations
            fb.vs_sota = "没有可比的读数（本轮无因子进入评分卡）"
            fb.reason = "先把实现/数据跑通，再谈经济逻辑。"
            return fb
        # ---- 客观读数表 ----------------------------------------------------
        head = ("| 因子 | 分数 | RankIC | ICIR/bar | 夏普 | 年化(净) | 半衰期 | 换手/天 | 闸(过/总) | 卡点 |\n"
                "|:--|--:|--:|--:|--:|--:|--:|--:|:--|:--|\n")
        lines = []
        for r in rows:
            l1 = r.get("l1") or {}
            sim = r.get("sim") or {}
            g = r.get("gates") or {}
            miss = "、".join(x["gate"] for x in (r.get("gaps") or []) if not x.get("ok")) or "—"
            lines.append(
                f"| {r.get('factor')} | {_num(r.get('score'))} | {_num(l1.get('rank_ic_mean'))} "
                f"| {_num(l1.get('rank_icir'))} | {_num(sim.get('sharpe'))} "
                f"| {_num(sim.get('net_ann'))} | {_num(r.get('half_life_bars'))} "
                f"| {_num(sim.get('turnover_per_day'))} | {len(g) - int(g.get('n_fail') or 0)}/4 | {miss} |")
        table = head + "\n".join(lines)
        if sota:
            table += (f"\n\nSOTA：{sota.get('factor') or '—'}（分数 {_num(sota.get('score'))}，"
                      f"RankIC {_num((sota.get('l1') or {}).get('rank_ic_mean'))}，"
                      f"夏普 {_num((sota.get('sim') or {}).get('sharpe'))}）")
        else:
            table += "\n\nSOTA：**还没有**（至今没有任何因子过三闸）⇒ 本轮以 near-miss 作参照。"
        contract = SC.feedback_contract(best or {}, sota, self.near_card)
        prompt = "\n".join([
            scenario(self.side, self.objective),
            f"# 本轮假设\n{_hyp_text(hyp)}\n",
            f"# 本轮评分卡（模板 {self.template}；{SC.legs_rule_text(self.template)}）\n{table}\n",
            f"# 反馈契约（老板四条，逐条写）\n{contract}\n",
            f"# 输出\n{FB_SCHEMA_CARD}"])
        try:
            txt, _ = self._ask(prompt, max_tokens=6000)
            d = NL._json_of(txt)
            fb.attribution = str(d.get("Attribution") or "")[:800]
            fb.notes = str(d.get("Experiment Notes") or "")[:1200]
            fb.vs_sota = str(d.get("Quant vs SOTA") or "")[:1200]
            fb.verdict = str(d.get("Hypothesis Verdict") or "")[:800]
            fb.new_hypothesis = str(d.get("Next Direction") or "")[:1200]
            fb.reason = str(d.get("Reasoning") or "")[:1200]
            fb.observations = fb.notes
            fb.hypothesis_evaluation = fb.verdict
            fb.mode = "model"
            fb.model_decision = str(d.get("Decision") or "")[:40]
        except Exception as e:  # noqa: BLE001 - 模型不回不打断循环
            fb.observations = f"（模型判词解析失败：{type(e).__name__}: {e}；用客观判读兜底）"
            fb.verdict = ("通过（有因子过三闸且分数超过 SOTA）" if decision
                          else ("未通过：本轮没有因子过三闸" if self.feedback_blocked
                                else "未通过：没有超过 SOTA 的过闸因子"))
            # 老板四条里「归因 / 笔记 / 对 SOTA 量化对比」**不许因为模型挂了就空着** ⇒ 用客观读数兜底
            miss = [x for x in ((best or {}).get("gaps") or []) if not x.get("ok")]
            fb.attribution = (
                "不可归因（模型不可用）：本轮没有可评因子，先查实现/数据"
                if not rows else
                ("客观卡点：" + "、".join(
                    f"{x['gate']} {_num(x.get('now'))}（需 >{_num(x.get('need'))}）"
                    for x in miss) if miss else "三闸全过（归因留给模型，本轮欠）"))
            fb.notes = fb.observations
            fb.vs_sota = (f"SOTA 分数 {_num(sota.get('score'))} vs 本轮最好 {_num((best or {}).get('score'))}"
                          if sota else "还没有 SOTA（至今没有因子过三闸）⇒ 以 near-miss 作参照")
        if best is not None:
            by_name.get(best.get("factor") or "", exps[0]).group = exps
        return fb

    def _factor_rec(self, e: Experiment) -> dict:
        """`rounds.jsonl` 的逐因子账。`--rank-l1` 时多两块：`l1`（因子层明细）/`l2`（策略层三档）。

        缺省（不开 `--rank-l1`）返回的键**与旧账逐字一致**（顺序也一致）⇒ 老 run 可逐位对拍。
        评分卡口径下额外挂 `card`（分数/四闸/卡点/持仓规则/换仓口径），老口径不挂。
        """
        d = {"factor": e.tasks[0].name, "mechanism": e.tasks[0].mechanism,
             "ok": e.ok, "err": e.err[:200], "metric": e.metric,
             "metrics": e.metrics, "gates": e.gates,
             "dup_of": e.dup_of, "dup_corr": e.dup_corr,
             # ★P3：软失败与保留的实现都留痕（能跑但差 ≠ 跑不起来）
             "soft_issues": list(e.soft_issues),
             "variants": [dict(v) for v in e.variants],
             # 2026-11-27：评分分项（探索分 / 合格分）也入账，可追溯"为什么排这个序"
             "score_parts": dict(e.score_parts),
             "path": e.path}
        # W24：只有真命中才加键（xs / 干净因子的账**逐字不变** ⇒ 老 run 可逐位对拍）
        if getattr(e, "cs_violations", None):
            d["cs_violation"] = [dict(v) for v in e.cs_violations]
        # W26：强平点名同理（只在真强平时加键）
        if getattr(e, "liq_details", None):
            d["liq_details"] = dict(e.liq_details)
        if self.rank_l1:
            d["l1"] = (e.metrics or {}).get("L1明细")
            d["l2"] = (e.metrics or {}).get("L2模板")
        if not self.legacy_gates:
            card = (e.metrics or {}).get("评分卡") or {}
            d["card"] = {"template": card.get("template"), "score": card.get("score"),
                         "gates": card.get("gates"), "gaps": card.get("gaps"),
                         "half_life_bars": card.get("half_life_bars"),
                         "rebalance_bars": card.get("rebalance_bars"),
                         "hl_fallback": card.get("hl_fallback"),
                         "legs_rule": card.get("legs_rule")}
        return d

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
        # ★P2 谱系：这一轮参考了哪几轮（`hist` 下标；缺省 sota 模式 = 只参考 SOTA）
        rec["parents"] = [int(i) for i in hyp.parents]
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
        exps = self._code_and_run(hyp, tasks)
        fb = self.feedback(hyp, exps)
        ok_exps = [e for e in exps if e.ok and e.metric is not None]
        # W15（F2）：ts 的 `TS_score` 在 dev 段几乎恒 −1000 ⇒ 旧的 `max(key=metric)` 等价于
        # 「取列表第一个」，同轮另外两个因子的读数等于白跑（W12 R1 的 +2.1132 就是这样被埋的）。
        # ts 走自己的 `BEST_RULE`；**xs 的表达式逐字不变**（缺省路径冻结）。
        if ok_exps and self.ev.kind != "xs" and hasattr(self.ev, "pick_best"):
            best = self.ev.pick_best(ok_exps)
        else:
            best = max(ok_exps, key=lambda e: e.metric) if ok_exps else exps[0]
        if self.ev.kind != "xs":
            # F2 的另一半：把同轮**全部**因子挂在 best 上，`_exp_text` 才会把它们的读数
            # 渲进下一轮的 trace。xs 不设 `group` ⇒ xs 的 prompt 保持逐字不变。
            best.group = list(exps)
        self.trace.hist.append((hyp, best, fb))
        # SOTA / 因子库 / 停滞计数（只看本轮最好的那条；`--rank-l1` 下 = 过闸池里的赢家）
        if fb.decision and best.ok:
            winner = self._last_winner or best
            self.trace.sota = winner
            self.trace.sota_metric = winner.metric
            self.trace.library.append(winner)
            self.trace.stall = 0
        elif (self.ev.kind != "xs" and hasattr(self.ev, "is_improvement")
              and self.ev.is_improvement(best, [e for (_h, e, _f) in self.trace.hist[:-1]])):
            # W17（stall 口径）：**还没有 SOTA 的阶段**，「本轮 best 严格优于历史最好」也算没停滞。
            # 旧口径只在刷新 SOTA 时归零 —— ts 至今 0 个因子过 dev 门 ⇒ 没有 SOTA ⇒ stall
            # 单调上升 ⇒ 第 4 轮起**永久**落「必须换新机制」，迭代最多连续 2 轮
            # （W15 实测 R1~R3 = new/last/last，R4~R8 全换族）。
            # 「更好」的判据 = `ts_evaluator.BEST_RULE` 排序键**严格变大**（见其常量说明）。
            # ⚠️ 它**只改反馈档位**（迭代优先 vs 必须换族），不放宽四门、不改 ts_gate 计数；
            # xs 不走这条分支（`kind != "xs"`）⇒ 缺省路径行为逐字不变（冻结）。
            self.trace.stall = 0
        else:
            self.trace.stall += 1
        rec.update({"status": "ok" if (ok_exps or self.dry_run) else "eval_fail",
                    "best": {"factor": best.tasks[0].name, "mechanism": best.tasks[0].mechanism,
                             "metric": best.metric, "path": best.path},
                    "factors": [self._factor_rec(e) for e in exps],
                    "n_dup": sum(1 for e in exps if e.dup_of),
                    "n_failed": sum(1 for e in exps if not e.ok),
                    "metrics": best.metrics, "metric": best.metric,
                    "composite": best.composite, "gates": best.gates,
                    "decision": fb.decision, "stall": self.trace.stall,
                    "feedback": {"observations": fb.observations,
                                 "evaluation": fb.hypothesis_evaluation,
                                 "new_hypothesis": fb.new_hypothesis,
                                 "reason": fb.reason, "mode": fb.mode,
                                 # 🔴 老板点3 四条契约：归因 / 实验笔记 / 对 SOTA 差值 / 假设评估
                                 "attribution": fb.attribution, "notes": fb.notes,
                                 "vs_sota": fb.vs_sota, "verdict": fb.verdict,
                                 "model_decision": fb.model_decision}})
        if not self.legacy_gates and self.ev.kind == "xs":
            # 口径自述 + 本轮评分卡（SOTA / near-miss 一并入账，回看时能读出"当时跟谁比"）
            rec["scorecard"] = {"template": self.template,
                                "legs_rule": SC.legs_rule_text(self.template),
                                "window": f"{self.l1_start}~{self.l1_end}",
                                # decision 只在评分卡口径入账（老 run 的 feedback 键集逐字不变）
                                "decision": fb.decision,
                                "sota": self.sota_card, "near_miss": self.near_card}
        self._append(rec)
        self.save_state()          # ★2 每步落盘（断点续跑）
        return rec

    # -- ③+④ 一轮内把 N 个因子写出来并评价（★5 并发只并发"写代码"）------
    def _code_and_run(self, hyp: Hypothesis, tasks: list[Task]) -> list[Experiment]:
        """逐因子 code+run；`concurrency>1` 时并发调模型，评价仍串行（共用同一 panel）。"""

        def one(i: int, t: Task) -> Experiment:
            code, err, path = self.code(hyp, t, i)
            exp = self.run(hyp, t, code, i, path)
            # ★P3：code() 把「保留的几份实现」按返回路径暂存；硬失败（三份都跑不起来）⇒ 空
            exp.variants = list(self._variants.pop(str(path), []) or [])
            if not exp.ok and err:
                exp.err = err
            return exp

        if self.concurrency > 1 and len(tasks) > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(self.concurrency, len(tasks))) as pool:
                exps = list(pool.map(lambda it: one(it[0], it[1]), list(enumerate(tasks, 1))))
        else:
            exps = [one(i, t) for i, t in enumerate(tasks, 1)]
        # ★4 失败原因账本：**成功才拉黑**；失败只计数 + 记签名，连续 RETRY_BUDGET 次才拉黑
        for t, e in zip(tasks, exps):
            if e.ok:
                self.trace.seen.add(t.key())
            else:
                sig = self.trace.record_failure(t.key(), e.err or "评价失败（无错误文本）")
                setattr(e, "err_sig", sig)
        return exps

    def _append(self, rec: dict) -> None:
        # B（W11）：prompt 文件账单独落 `prompts/index.jsonl`（**不碰 rounds.jsonl 的键集**，
        # xs 的记账因此逐字不变）：{round, file, bytes, status}。
        if self.log_prompts:
            rn = max(1, int(self.loop_no))
            pf = Path(self.out) / "prompts" / f"r{rn}.txt"
            idx = Path(self.out) / "prompts" / "index.jsonl"
            idx.parent.mkdir(parents=True, exist_ok=True)
            with idx.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"round": rn, "file": f"prompts/r{rn}.txt",
                                     "bytes": int(pf.stat().st_size) if pf.is_file() else 0,
                                     "status": rec.get("status")},
                                    ensure_ascii=False) + "\n")
        p = self.out / "rounds.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _panel_fp(self) -> dict:
        """面板指纹（`--resume` 的闸）。

        D12（W9）：ts 的 `self.panel` 是 **dev 段**（全窗口在 `ev.full`），直接调
        `panel_fingerprint` 会写出「rows=418 万（dev）+ sha/bytes=全窗口文件」的**混口径**指纹。
        这里给 ts 补 `dev_rows` / `rows_full`，并把 `rows` 归到**全窗口**（读 parquet 元数据，
        不读数据）；xs 分支原样返回（冻结口径）。
        """
        fp = panel_fingerprint(self.panel, self.panel_path)
        if self.ev.kind == "xs":
            return fp
        fp["dev_rows"] = int(len(self.panel)) if self.panel is not None else None
        p = Path(self.panel_path) if self.panel_path is not None else None
        if p is not None and p.is_file():
            try:
                import pyarrow.parquet as pq
                fp["rows_full"] = int(pq.ParquetFile(str(p)).metadata.num_rows)
            except Exception:                                  # noqa: BLE001 - 读不到就留空，不编数
                fp["rows_full"] = None
            if fp.get("rows_full"):
                fp["rows"] = int(fp["rows_full"])
        return fp

    # -- ★2 断点续跑：每步把 Trace/SOTA/库/stall/失败账本/错误知识库写进 state.json ----
    def save_state(self) -> Path:
        """把可续跑的状态写成 `state.json`（原子替换；不含 numpy/pandas 对象）。

        scores 不入盘（体积大且可重算）—— `load_state()` 会用 `probe_exec` 从 `path`
        重新算出来，所以续跑后的 dedup / 组合 / OOS 与不中断时**同口径**。
        """
        def hyp_dict(h: Hypothesis) -> dict:
            return {"hypothesis": h.hypothesis, "reason": h.reason, "mechanism": h.mechanism,
                    "formula": h.formula, "parent": h.parent, "mutation": h.mutation, "side": h.side}

        def exp_dict(e: Experiment) -> dict:
            return {"hyp": hyp_dict(e.hypothesis),
                    "tasks": [{"name": t.name, "description": t.description,
                               "formulation": t.formulation, "variables": t.variables,
                               "mechanism": t.mechanism} for t in e.tasks],
                    "path": e.path, "ok": e.ok, "err": e.err, "metric": e.metric,
                    "metrics": e.metrics, "legs": e.legs, "gates": e.gates,
                    "composite": e.composite, "dup_of": e.dup_of, "dup_corr": e.dup_corr,
                    # ★P3：软失败短板与保留的实现也要落盘（否则续跑后"为什么 ok 但有短板"查不到）
                    "soft_issues": list(e.soft_issues),
                    "variants": [dict(v) for v in e.variants],
                    "task_idx": e.task_idx}

        keys = {id(e): i for i, (_h, e, _f) in enumerate(self.trace.hist)}
        state = {"version": 3, "loop_no": self.loop_no, "side": self.side,
                 # D12（W9）：赛道必须入账 —— 否则 `--resume` 只能靠命令行重复指定，
                 # 一旦漏传就会拿另一条赛道的口径接着跑（频率守门会拦 xs↔1h，但报错文案误导）。
                 "evaluator": self.ev.kind,
                 # 🔴 2026-11-28 记账补齐：**这次到底怎么跑的**必须能从产物里读出来
                 # （老 state 只记 loop_no/cost，出了"用的哪个模型/哪个模板/哪个面板"查不到）
                 "argv": list(sys.argv[1:]),
                 "model": self.sel.get("model"),
                 "model_reason": self.sel.get("reason"),
                 "panel_path": str(self.panel_path) if self.panel_path else None,
                 "scorecard": {"enabled": not self.legacy_gates, "template": self.template,
                               "legs_rule": SC.legs_rule_text(self.template),
                               "window": f"{self.l1_start}~{self.l1_end}",
                               "gates": {"rank_ic": SC.GATE_RANK_IC, "icir": SC.GATE_ICIR,
                                          "sharpe": SC.GATE_SHARPE, "hl": SC.GATE_HL},
                               "weights": dict(SC.W_SCORE)},
                 "cards": len(self.cards),
                 "sota_card": self.sota_card, "near_card": self.near_card,
                 "tasks_per_round": self.tasks_per_round, "cost": self.cost,
                 # ★P1：面板指纹（`--resume` 时对不上就拒跑，rc=3 —— 见 `load_state`）
                 "panel": self._panel_fp(),
                 # ★P2：谱系口径自述（读 summary/state 就知道这次是不是多分支）
                 "lineage": self.lineage,
                 "stall": self.trace.stall, "seen": sorted(self.trace.seen),
                 "fail_counts": self.trace.fail_counts, "failures": self.trace.failures,
                 "err_kb": self.trace.err_kb,
                 "hist": [{"exp": exp_dict(e),
                           "parents": [int(i) for i in h.parents],
                           "fb": {"observations": f.observations,
                                  "hypothesis_evaluation": f.hypothesis_evaluation,
                                  "new_hypothesis": f.new_hypothesis, "reason": f.reason,
                                  "decision": f.decision, "mode": f.mode}}
                          for (h, e, f) in self.trace.hist],
                 "sota_idx": keys.get(id(self.trace.sota)),
                 "sota_metric": self.trace.sota_metric,
                 "library_idx": [keys[id(e)] for e in self.trace.library if id(e) in keys]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        target = self.out / "state.json"
        target.unlink(missing_ok=True)
        tmp.replace(target)
        (self.out / "err_kb.json").write_text(
            json.dumps(self.trace.err_kb, ensure_ascii=False, indent=1), encoding="utf-8")
        return target

    def load_state(self, path: Path | str | None = None) -> bool:
        """从 `state.json` 恢复（`self.panel` 可用时重算 SOTA/因子库分数）。返回是否恢复成功。

        🔴 ★P1（2026-11-26）：**面板指纹对不上就抛 `PanelMismatch`**（main 里 rc=3），
        绝不静默续跑 —— 拿另一个面板续跑老 trace 会让 SOTA / 换皮 ρ / OOS 全部变成假读数，
        而这正是"看得见的数字在没有对应证据的情况下被信"的老病根。
        """
        p = Path(path) if path else (self.out / "state.json")
        if p.is_dir():
            p = p / "state.json"
        if not p.is_file():
            return False
        st = json.loads(p.read_text(encoding="utf-8"))
        # D12（W9）：赛道也要对得上 —— 拿 ts 的 run 用 xs 续跑 = 用错口径接着写账。
        saved_ev = str(st.get("evaluator") or "").strip().lower()
        if saved_ev and saved_ev != self.ev.kind:
            raise EvaluatorMismatch(saved_ev, self.ev.kind)
        saved = st.get("panel") or {}
        cur = self._panel_fp()
        if saved.get("sha256"):
            same = (saved.get("sha256") == cur.get("sha256")
                    and saved.get("rows") == cur.get("rows"))
            if not same:
                raise PanelMismatch(saved, cur)
        elif cur.get("sha256"):
            # 老 state（升级前写的）没有面板块：无法校验 ⇒ 明确告警，不许假装校验过
            print("⚠ state.json 里没有面板指纹（升级前的 run）⇒ 无法校验面板一致性；"
                  "续跑后写回的 state 会补上指纹", flush=True)
        self.loop_no = int(st.get("loop_no") or 0)
        self.tasks_per_round = max(1, int(st.get("tasks_per_round") or self.tasks_per_round))
        # ★P4：老 state 的 cost 只有 calls/elapsed/retries ⇒ 补齐 token 键（别把 None 当 0 用）
        base_cost = {"calls": 0, "elapsed": 0.0, "retries": 0,
                     "tokens_in": 0, "tokens_out": 0, "usd": None}
        base_cost.update({k: v for k, v in (st.get("cost") or {}).items() if k in base_cost})
        self.cost = base_cost
        if st.get("lineage") in ("sota", "multi"):
            self.lineage = str(st["lineage"])
        tr = Trace()
        tr.stall = int(st.get("stall") or 0)
        tr.seen = set(st.get("seen") or [])
        tr.fail_counts = dict(st.get("fail_counts") or {})
        tr.failures = list(st.get("failures") or [])
        tr.err_kb = dict(st.get("err_kb") or {})
        exps: list[Experiment] = []
        for row in st.get("hist") or []:
            ed = row.get("exp") or {}
            hd = ed.get("hyp") or {}
            hyp = Hypothesis(hypothesis=str(hd.get("hypothesis") or ""),
                             reason=str(hd.get("reason") or ""),
                             mechanism=str(hd.get("mechanism") or ""),
                             formula=str(hd.get("formula") or ""),
                             parent=str(hd.get("parent") or "new"),
                             mutation=str(hd.get("mutation") or ""),
                             side=str(hd.get("side") or self.side),
                             parents=[int(x) for x in
                                      (row.get("parents") or hd.get("parents") or [])
                                      if isinstance(x, int)])
            tasks = [Task(name=str(t.get("name") or ""), description=str(t.get("description") or ""),
                          formulation=str(t.get("formulation") or ""),
                          variables=str(t.get("variables") or ""),
                          mechanism=str(t.get("mechanism") or ""))
                     for t in (ed.get("tasks") or [])]
            exp = Experiment(hypothesis=hyp, tasks=tasks, code="", path=str(ed.get("path") or ""),
                             ok=bool(ed.get("ok")), err=str(ed.get("err") or ""),
                             metrics=dict(ed.get("metrics") or {}), legs=dict(ed.get("legs") or {}),
                             gates=dict(ed.get("gates") or {}), metric=ed.get("metric"),
                             composite=ed.get("composite"), dup_of=str(ed.get("dup_of") or ""),
                             dup_corr=ed.get("dup_corr"), task_idx=int(ed.get("task_idx") or 1),
                             soft_issues=[str(x) for x in (ed.get("soft_issues") or [])],
                             variants=[dict(v) for v in (ed.get("variants") or [])])
            pp = Path(exp.path) if exp.path else None
            exp.code = pp.read_text(encoding="utf-8") if pp is not None and pp.is_file() else ""
            fd = row.get("fb") or {}
            fb = Feedback(observations=str(fd.get("observations") or ""),
                          hypothesis_evaluation=str(fd.get("hypothesis_evaluation") or ""),
                          new_hypothesis=str(fd.get("new_hypothesis") or ""),
                          reason=str(fd.get("reason") or ""), decision=bool(fd.get("decision")),
                          mode=str(fd.get("mode") or "model"),
                          attribution=str(fd.get("attribution") or ""),
                          notes=str(fd.get("notes") or ""),
                          vs_sota=str(fd.get("vs_sota") or ""),
                          verdict=str(fd.get("verdict") or ""),
                          model_decision=str(fd.get("model_decision") or ""))
            tr.hist.append((hyp, exp, fb))
            exps.append(exp)
        # 2026-11-28：评分卡口径的 SOTA / near-miss 也随 state 恢复（否则续跑后反馈退化成"没有参照"）
        self.sota_card = st.get("sota_card")
        self.near_card = st.get("near_card")
        tr.sota_metric = st.get("sota_metric")
        if self.panel is not None:                  # 分数重算：dedup / 组合 / OOS 才能接着跑
            for exp in exps:
                pp = Path(exp.path) if exp.path else None
                if pp is not None and pp.is_file():
                    # D12（W9）：ts 的因子返回 DataFrame / 口径是逐标的时序，走 `NL.probe_exec`
                    # （要求 Series + 逐 bar ≥3 个不同值）会把**所有** ts 因子判成加载失败 ⇒
                    # 续跑后 dedup/OOS 全退化。非 xs 一律走评价器自己的 probe（xs 原样不动）。
                    s, _err = (self.ev.probe(pp, self.panel) if self.ev.kind != "xs"
                               else NL.probe_exec(pp, self.panel))
                    if s is not None:
                        exp.scores = s
        idx = st.get("sota_idx")
        if isinstance(idx, int) and 0 <= idx < len(exps):
            tr.sota = exps[idx]
        tr.library = [exps[i] for i in (st.get("library_idx") or [])
                      if isinstance(i, int) and 0 <= i < len(exps)]
        self.trace = tr
        return True

    def oos(self) -> dict:
        """循环结束后只对 SOTA 跑一次 OOS（绝不进反馈）。"""
        if self.ev.kind != "xs":
            return self.ev.oos(self)
        sota = self.trace.sota
        if sota is None or sota.scores is None or self.panel is None:
            return {}
        if not self.legacy_gates:
            # 评分卡口径：同模板、同 10% 持仓、同半衰期换仓，换到 O 窗口再跑一遍。
            # 🔴 老板 2026-11-28 取消独立验证段 ⇒ O（2025-01~2026-10）与 T 重叠，
            # 这组数**不再是样本外**，只作"换个窗户读数是否一致"的报告。
            try:
                c = SC.evaluate(sota.scores, self.panel, template=self.template,
                                start=eval_core.OOS_START, end=eval_core.OOS_END)
            except Exception as e:  # noqa: BLE001 - OOS 只报告，评不出就留痕
                return {"err": f"{type(e).__name__}: {e}"}
            sim = c.get("sim") or {}
            return {"window": f"{eval_core.OOS_START}~{eval_core.OOS_END}",
                    "template": self.template, "overlap_with_T": True,
                    "note": "取消独立验证段 ⇒ O 与 T 重叠，只作报告、不当样本外",
                    "score": c.get("score"), "gates": c.get("gates"),
                    **{k: sim.get(k) for k in
                       ("net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day", "n_days")}}
        kw = dict(top_n=NL.TOP_N, exit_rank=NL.EXIT_RANK, bottom_n=NL.BOTTOM_N,
                  exit_rank_short=NL.EXIT_RANK_SHORT, weight_mode=NL.WEIGHT_MODE,
                  start=eval_core.OOS_START, end=eval_core.OOS_END)
        sim = eval_core.simulate_strategy(sota.scores, self.panel, **kw)
        return {k: sim.get(k) for k in
                ("net_ann", "excess_ann", "mdd", "sharpe", "turnover_per_day", "n_days")}

    def run_loops(self, n: int, max_seconds: float = 0.0) -> dict:
        """跑 `n` 轮；`max_seconds>0` 时是**墙钟预算闸**（★P1）。

        每轮开始前查一次 `_now()`（单调钟），超预算 ⇒ `stopped_by="budget"` 正常收尾
        （照写 summary + state，**不抛异常**：预算不是"失败"，是老板/外部编排器主动喊停）。
        第一个 `_now()` 只做基线 ⇒ 预算再小也保证**至少跑 1 轮**（否则 `--max-seconds 1`
        会变成"一轮不跑、什么都不产出"，等于把工具用坏）。
        """
        t_start = _now()
        done = 0
        stopped_by = ""
        for i in range(1, n + 1):
            if i > 1 and max_seconds and max_seconds > 0:
                used = _now() - t_start
                if used >= float(max_seconds):
                    stopped_by = "budget"
                    print(f"⏱ 预算闸：已用 {used:.0f}s ≥ --max-seconds {float(max_seconds):g}s ⇒ "
                          f"停在第 {done} 轮（还差 {n - done} 轮），normal exit", flush=True)
                    break
            t0 = time.time()
            rec = self.step()
            done = i
            g = rec.get("gates") or {}
            ok7 = _gates_all(g)
            best = rec.get("best") or {}
            nf = len(rec.get("factors") or [])
            # A（W11）：逐轮汇总行的口径标签 —— xs 保持「七闸」逐字不变；ts 说「dev判据」（G1/G3 预判）
            _gate_lab = "七闸" if self.ev.kind == "xs" else "dev判据"
            print(f"[{i}/{n}] {rec.get('status')} 假设={rec.get('hyp', {}).get('mechanism')} "
                  f"因子数={nf} 最好={best.get('mechanism') or '—'} "
                  f"指标={_num(rec.get('metric'))} {_gate_lab}={'全过' if ok7 else '未过'} "
                  f"SOTA={rec.get('decision')} "
                  f"stall={rec.get('stall')} 用时={time.time() - t0:.0f}s", flush=True)
        sota = self.trace.sota
        summary = {"mode": f"rd-{self.side}", "loops": n, "loops_done": done,
                   # ★P1：预算闸口径自述（"为什么只跑了 1 轮"必须能从产物里读出来）
                   "max_seconds": float(max_seconds or 0), "stopped_by": stopped_by,
                   "side": self.side,
                   "tasks_per_round": self.tasks_per_round,
                   "lineage": self.lineage,
                   # 口径自述（2026-11-26 踩过：旧 summary 只写 side，读不出实际是多空镜像）
                   "book": "ls-mirror" if (self.side == "long" and NL.BOTTOM_N > 0)
                           else ("ls-fixed-long" if self.side == "short" else "long-only"),
                   "bottom_n": NL.BOTTOM_N if self.side == "long" else 0,
                   # qualified = 七条反向闸全过；SOTA 只是"本 run 内最好"，不等于合格
                   "sota": ({"mechanism": sota.hypothesis.mechanism,
                             "metric": sota.metric,
                             "qualified": _gates_all(sota.gates),
                             "path": sota.path,
                             "gates": sota.gates} if sota else None),
                   "library": [{"mechanism": e.hypothesis.mechanism, "metric": e.metric,
                                "qualified": _gates_all(e.gates),
                                "path": e.path} for e in self.trace.library],
                   "n_sota_refresh": len(self.trace.library),
                   # ★4/★3/★5：拉黑口径与失败/知识库规模必须写清（否则读不出"为什么这个机制不再出现"）
                   "retry_budget": RETRY_BUDGET, "n_seen": len(self.trace.seen),
                   "n_failures": len(self.trace.failures), "n_err_kb": len(self.trace.err_kb),
                   "concurrency": self.concurrency,
                   "cost": self.cost, "oos": self.oos()}
        if self.rank_l1:
            # 口径自述（只在这一档加键）：读 summary 时必须能看出"排序用的是 L1、窗口是哪段"，
            # 否则过几天回看会把它当成老口径 run。缺省关 ⇒ summary 与老 run 逐字一致。
            summary["rank_l1"] = {"window": f"{self.l1_start}~{self.l1_end}",
                                  "l2_templates": sorted(L2_TEMPLATES)}
        if self.ev.kind != "xs":
            # A（W11）：ts 的 summary 必须自述 **ts 口径** —— 之前这里照抄横截面三闸
            #（RankIC/ICIR/窗口 2023-01-01~2026-10-31），读账的人会以为 ts 走三闸。
            import ts_core_eval as _TS
            import ts_evaluator as _TE
            summary["scorecard"] = {
                "evaluator": "ts",
                "window": f"{_TE.DEV_START}~{_TE.DEV_END}",       # dev 预判窗
                "final": "全窗口 + held-out（终验 ev.oos()）",
                "gates": {
                    "G1": "样本内统计（pass_seg=3 / 期望>0 / 无强平）",
                    "G2": "held-out 有足够样本（≥200 根）",
                    "G3": f"MAE95≤{_TS.mae_gate():.0%} · 年费用≤{_TS.FEE_CAP:.0%} · "
                          f"回撤改善≥{_TS.DD_IMPROVE_GATE:.1f}×",
                    "G4": "held-out 净年化双正（含资金费）",
                },
                "task_timeout_s": float(self.ts_task_timeout),
                "code_max_tokens": int(CODE_MAX_TOKENS_TS),
                "model": self.sel.get("model"),
                "argv": list(sys.argv[1:]),
                "panel": str(self.panel_path) if self.panel_path else None,
            }
        elif not self.legacy_gates:
            # 🔴 2026-11-28 记账补齐：模板/持仓规则/三闸阈值/评分权重/参照物全写进 summary
            # （否则过一周读这轮产物，只能看到"分数 0.4"，读不出怎么算的、跟谁比的）
            summary["scorecard"] = {
                "template": self.template,
                "legs_rule": SC.legs_rule_text(self.template),
                "window": f"{self.l1_start}~{self.l1_end}",
                "gates": {"rank_ic": SC.GATE_RANK_IC, "icir": SC.GATE_ICIR,
                          "sharpe": SC.GATE_SHARPE, "hl": SC.GATE_HL},
                "weights": dict(SC.W_SCORE),
                "ref": dict(SC.REF),
                # SOTA 卡片 + 资格位（qualified = 三闸全过；别让读 summary 的人自己再推一遍）
                "sota": ({**self.sota_card,
                          "qualified": _gates_all((self.sota_card or {}).get("gates"))}
                         if self.sota_card else None),
                "near_miss": self.near_card,
                "n_cards": len(self.cards),
                "model": self.sel.get("model"),
                "argv": list(sys.argv[1:]),
                "panel": str(self.panel_path) if self.panel_path else None,
            }
        (self.out / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        self.save_state()
        return summary


# ------------------------------------------------------------------ CLI
def _resolve_evaluator(explicit: str | None, resume: str) -> str:
    """`--evaluator` 缺省解析（D12）：**显式 > `--resume` 的 state.json > xs**。

    为什么要有：ts 的 run 续跑时若漏传 `--evaluator ts`，会拿横截面口径接着跑
    （频率守门会挡下 1h 面板，但报错文案是「频率口径不一致」，容易误判）。
    """
    k = (explicit or "").strip().lower()
    if k in ("xs", "ts"):
        return k
    rp = Path(resume) if resume else None
    if rp is not None:
        sp = rp / "state.json" if rp.is_dir() else rp
        try:
            st = json.loads(sp.read_text(encoding="utf-8"))
            k2 = str(st.get("evaluator") or "").strip().lower()
            if k2 in ("xs", "ts"):
                print(f"⊙ --evaluator 留空 ⇒ 按 {sp} 恢复为 {k2}（D12）", flush=True)
                return k2
        except Exception:                                      # noqa: BLE001 - 读不到就按缺省
            pass
    return "xs"


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        prog="rd_loop", description="RD-Agent 骨架：全量 trace + SOTA 演进 + 因子库组合 + 5 字段判词")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", default="", help="留空=自动选（免费优先）")
    ap.add_argument("--panel", default="",
                    help=f"全窗口面板 parquet；留空=按赛道取缺省"
                         f"（xs={PANEL.name} / ts={TS_PANEL.name}）")
    ap.add_argument("--seed", default=None,
                    help="种子文件（只做方向参考）；传空串 = 不用种子（2026-11-28 老板令）。"
                         "留空=按赛道取缺省：xs 用内置 4h 横截面种子；"
                         "**ts 不用种子**（内置种子是横截面口径，与 ts 的「禁横截面」硬约束冲突）")
    ap.add_argument("--direction", default="",
                    help="初始探索方向（自由文本，只进提假设的 prompt；与 --seed 独立，可单独用）")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--long-factor", default="", help="做法 B：固定多头因子（之后只挖空头腿）")
    ap.add_argument("--evolving-n", type=int, default=EVOLVING_N)
    ap.add_argument("--tasks-per-round", type=int, default=TASKS_PER_ROUND,
                    help=f"一轮出几个因子实现（RD-Agent 原版口径：1 个假设 → N 个 factor task；默认 {TASKS_PER_ROUND}）")
    ap.add_argument("--rank-score", action="store_true",
                    help="用 eval_core.score_of 的加权评分排序（缺省仍用单一排序指标）")
    ap.add_argument("--rank-l1", action="store_true",
                    help="🔴 2026-11-27 老板令：排序改用 L1（因子层 factor_metrics）分；"
                         "同时把 L2（策略层三档模板）写进报告但**不参与**排序/decision/SOTA")
    ap.add_argument("--l1-start", default=L1_START, help=f"L1/L2 评估窗口起（缺省 {L1_START}）")
    ap.add_argument("--l1-end", default=L1_END, help=f"L1/L2 评估窗口止（缺省 {L1_END}）")
    ap.add_argument("--payoff-min", type=float, default=None,
                    help="盈亏比闸（逐回合、纯价格腿口径）；缺省沿用 narrow_loop.PAYOFF_MIN")
    ap.add_argument("--win-rate-min", type=float, default=None,
                    help="胜率闸（逐回合、纯价格腿口径）；缺省沿用 narrow_loop.WIN_RATE_MIN")
    ap.add_argument("--objective", default="mix", choices=("mix", "price"),
                    help="排序/判据口径：mix=老口径（多空超额）；price=纯价格腿（扣成本、剔除资金费）")
    ap.add_argument("--concurrency", type=int, default=1,
                    help="并发写代码的线程数（★5；默认 1=串行。评价始终串行）")
    ap.add_argument("--resume", default="", help="★2 断点续跑：指向已有 run 目录（或 state.json）")
    ap.add_argument("--max-seconds", type=float, default=0.0,
                    help="★P1 墙钟预算（秒）：每轮前查，超了就以 stopped_by=budget 正常收尾；0=不限")
    ap.add_argument("--lineage", default="sota", choices=("sota", "multi"),
                    help="★P2 谱系口径：sota=老行为（只参考 SOTA）；multi=额外喂「另一条成功分支」")
    ap.add_argument("--template", default=SC.DEFAULT_TEMPLATE, choices=SC.TEMPLATES,
                    help=f"🔴 2026-11-28 老板点3：模板（缺省 {SC.DEFAULT_TEMPLATE}="
                         "多空组合；long=纯做多 / short=纯做空）。持仓 = 可交易标的×10%%/侧")
    ap.add_argument("--evaluator", default="", choices=("xs", "ts"),
                    help="评价器：xs=横截面（缺省，行为逐位不变）/ ts=时序"
                         "（ts_core_eval + 四门；面板自动切 dev 2023-01-01~2025-06-30）。"
                         "留空 + `--resume` 时按 state.json 的 evaluator 自动恢复（D12）")
    ap.add_argument("--ts-task-timeout", type=float, default=TS_TASK_TIMEOUT,
                    help=f"仅 ts：**单因子**墙钟秒 — 因子在独立进程里跑、到点 kill（0=不设闸）。"
                         f"缺省 {TS_TASK_TIMEOUT:g}s（env ADATA_TS_TASK_TIMEOUT）")
    ap.add_argument("--legacy-gates", action="store_true",
                    help="退回旧口径：九条反向闸 + 单指标排序（与 2026-11-27 及更早的 run 逐位可比）")
    ap.add_argument("--dry-run", action="store_true", help="只跑假设+代码，不评价")
    a = ap.parse_args(argv)
    # 🔴 2026-12-04 双赛道：`--evaluator ts` 用 ts 的面板加载器（列契约不同），且**不跑**横截面频率守门。
    #    D12：`--evaluator` 留空时按 `--resume` 的 state.json 恢复（否则缺省 xs）。
    ev_kind = _resolve_evaluator(a.evaluator, a.resume)
    # D12/缺省收口：面板缺省随赛道走 —— ts 绝不回落到 4h 横截面面板（列契约不同，会静默算错）
    panel_path = Path(a.panel) if a.panel else (TS_PANEL if ev_kind != "xs" else PANEL)
    if not panel_path.is_file() and not a.dry_run:
        print(f"✗ 面板不存在：{panel_path}")
        return 2
    if ev_kind in ("xs", "cross", "cross_section"):
        if panel_path.is_file():
            info = freq_adapt.infer(panel_path)
            want = {"bars_year": info["bars_year"], "h": info["h"], "h5": info["h5"]}
            got = {"bars_year": eval_core.BARS_YEAR, "h": eval_core.H_MAIN, "h5": eval_core.H_ALT}
            if want != got:
                print(f"✗ 频率口径不一致：面板 {want} vs eval_core {got} ⇒ 拒绝运行")
                return 2
        panel = None if a.dry_run else eval_core.load_panel(panel_path)
    else:
        if a.dry_run:
            panel = None
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parent / "ts"))
            import ts_core_eval as _T
            panel = _T.load_panel(str(panel_path))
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
    _stamp = time.strftime("%Y%m%d-%H%M%S")
    if a.out_dir:
        out = Path(a.out_dir)
    elif ev_kind != "xs":
        # 缺省收口：ts 的 run 落 ts 工作区（不再混进横截面 `工作区\研究工场\runs\`）
        out = TS_WORK / "runs" / f"rd-ts-{_stamp}"
    else:
        out = WORK / "runs" / f"rd-{_stamp}"
    sel = ({"model": a.model, "credit": None, "reason": "手动指定", "chain": [a.model], "quota": None}
           if a.model else model_picker.choose(need_tools=False))
    # 2026-11-28：`--seed ""` 是合法入参（老板要「不用种子、只给方向」）⇒ 空串必须跳过读文件，
    # 否则 `Path("")` 解析成当前目录、`exists()` 为真、`read_text` 抛 IsADirectoryError。
    # D12/缺省收口：`--seed` 留空时按赛道取缺省 —— xs 用内置 4h 横截面种子；**ts 不用种子**
    # （内置种子开头就要求「给全市场每个币打分」，与 ts 的「禁横截面」硬约束冲突）。
    if a.seed is None:
        a.seed = str(SEED) if ev_kind == "xs" else ""
    seed_text = (Path(a.seed).read_text(encoding="utf-8")
                 if (a.seed and Path(a.seed).exists()) else "")
    if a.long_factor and not a.legacy_gates:
        print("✗ --long-factor（做法 B）与评分卡模板互斥：要跑做法 B 请加 --legacy-gates")
        return 2
    _ev_tail = "" if ev_kind == "xs" else f" evaluator={ev_kind}"
    print(f"=== RD 骨架 rounds={a.rounds} 每轮因子={a.tasks_per_round} side={side} "
          f"模板={a.template if not a.legacy_gates else 'legacy'} "
          f"lineage={a.lineage} model={sel['model']} panel={panel_path.name} out={out}"
          f"{_ev_tail} ===",
          flush=True)
    if ev_kind != "xs":
        # D3（W9）：ts 走的是**四门 + dev 窗**，不许再打印横截面三闸（W8 日志里就印错了口径）
        sys.path.insert(0, str(Path(__file__).resolve().parent / "ts"))
        import ts_core_eval as _TS
        import ts_evaluator as _TE
        print(f"    时序四门：MAE95≤{_TS.mae_gate():.0%} · 年费用≤{_TS.FEE_CAP:.0%} · "
              f"回撤改善≥{_TS.DD_IMPROVE_GATE:.1f}× · held-out 净年化双正；"
              f"dev 窗 {_TE.DEV_START}~{_TE.DEV_END}（终验用全窗口 + held-out）· "
              f"单因子墙钟 {a.ts_task_timeout:g}s", flush=True)
    elif not a.legacy_gates:
        print(f"    持仓规则：{SC.legs_rule_text(a.template)}；窗口 {a.l1_start}~{a.l1_end}；"
              f"三闸 RankIC>{SC.GATE_RANK_IC} / ICIR(逐bar)>{SC.GATE_ICIR} / 年化>{SC.GATE_ANN}"
              f"（口径 {SC.GATE_ANN_BASIS}）· 参考线 夏普>{SC.GATE_SHARPE} / 半衰期>{SC.GATE_HL} 根", flush=True)
    if a.payoff_min is not None:
        NL.PAYOFF_MIN = float(a.payoff_min)
    if a.win_rate_min is not None:
        NL.WIN_RATE_MIN = float(a.win_rate_min)
    loop = RdLoop(panel, out, sel=sel, side=side, long_s=long_s, seed_text=seed_text,
                  direction=a.direction,
                  objective=a.objective, lineage=a.lineage, panel_path=panel_path,
                  evolving_n=a.evolving_n, dry_run=a.dry_run,
                  rank_l1=a.rank_l1, l1_start=a.l1_start, l1_end=a.l1_end,
                  tasks_per_round=a.tasks_per_round, concurrency=a.concurrency,
                  template=a.template, legacy_gates=a.legacy_gates, evaluator=ev_kind,
                  ts_task_timeout=a.ts_task_timeout)
    if a.resume:
        rp = Path(a.resume)
        if rp.is_dir():
            loop.out = rp
            loop.out.mkdir(parents=True, exist_ok=True)
        try:
            restored = loop.load_state(rp)
        except PanelMismatch as e:                 # ★P1：面板换了就拒跑（rc=3，不许静默继续）
            print(e.message())
            return 3
        except EvaluatorMismatch as e:             # D12：赛道不一致也拒跑（rc=3）
            print(e.message())
            return 3
        if not restored:
            print(f"✗ --resume 找不到 state.json：{rp}")
            return 2
        _s = loop.trace.sota.hypothesis.mechanism if loop.trace.sota else "—"
        print(f"=== 续跑：已恢复 {loop.loop_no} 轮、SOTA={_s}、"
              f"失败账本 {len(loop.trace.failures)} 条 ===", flush=True)
    summary = loop.run_loops(a.rounds, max_seconds=a.max_seconds)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
