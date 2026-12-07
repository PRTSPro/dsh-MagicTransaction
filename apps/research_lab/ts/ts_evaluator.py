# -*- coding: utf-8 -*-
"""时序赛道评价器：把 `ts_core_eval` / `ts_gate` 接到 **rd_loop 骨架**上（2026-12-04）。

## 为什么要有这个文件

老板 2026-12-04：骨架要用「从 IDH 移植来的那套」（= `rd_loop.py`，RD-Agent 骨架），
LLM 走**本地 API**（`narrow_loop._call` → `model_picker`），不是 OpenCode。
时序栈原先的 `ts_native_driver.py` 是另一套轻骨架 ⇒ 本文件把「时序口径」做成
`evaluator.py` 协议的一个实现，让 `rd_loop --evaluator ts` 用同一套
Trace / propose / plan / code / run / feedback 跑时序。

## 与横截面（xs）的边界（🔴 不可混用）

| 维度 | xs | ts（本文件） |
|:--|:--|:--|
| 面板 | instrument×datetime，逐日宇宙 | 同一格式，但**必须切 dev**：2023-01-01~2025-06-30 |
| 因子契约 | `signals(ctx)` → 分数 | `calculate_factor(panel)` → exposure∈[-1,1] / {exposure,score} |
| 评价 | `eval_core.simulate_strategy` + scorecard 三闸 | `ts_core_eval.evaluate_factor`（价格 + 资金费净口径） |
| 判据 | 七条反向闸 | G1/G3 在 dev 段预判；**四门终判只在 `oos()`**（全窗口 + held-out） |
| 换皮 | `dedup.cross_section_corr ≥ 0.90` | sha 相同 + 逐标的信号相关 ≥ 0.90 ⇒ **只报不判**（`dup_like`） |
| 信息隔离 | DEV_START/DEV_END | agent 目录只有 `dev_panel.parquet`；全窗口只在 `oos()` 用 |

## 判据（能变红的回归见 `tests/test_ts_evaluator.py`）

- 场景段来自 `TASK_TMPL_TS`（含 MECHANISM/HYPOTHESIS/自验闭环/内存纪律）；
- dev 切分与 `ts_native_driver` 一致（行数、dev_end）；
- 同一因子的 dev 读数与 `ts_verify` 同窗口逐键一致；
- 换皮只报不判（`dup_like=True` 仍可进 SOTA）；
- 本地 API：`loop._ask` 由注入的 llm 桩验证，不烧额度。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import ts_core_eval as T  # noqa: E402
import ts_cs_guard as CS  # noqa: E402  W24：禁横截面静态检查
import ts_gate as G  # noqa: E402
try:
    from evaluator import Evaluator  # noqa: E402
except Exception:                                             # noqa: BLE001
    from ..evaluator import Evaluator                          # type: ignore

DEV_START, DEV_END = "2023-01-01", "2025-06-30"
DUP_CORR = 0.90            # 🔴 只报不判的阈值（是否升闸由老板定）
TS_DIR = HERE

#: D4（W9）：单因子墙钟（秒）。0 = 不用子进程（合成面板/单测那条路）。真跑由 rd_loop 传 `ts_task_timeout`。
TASK_TIMEOUT = float(os.environ.get("ADATA_TS_TASK_TIMEOUT", "600") or 600)
#: 在**独立进程**里跑因子代码（超时可 kill：线程/信号杀不掉 pandas 里的 C 计算）
RUNNER = HERE / "ts_task_runner.py"
#: D10：两版模板 —— 无工具版（本地 API，模型不能执行命令）／有工具版（OpenCode 回退通道）
TMPL_NOTOOLS = "TASK_TMPL_TS_NOTOOLS"
TMPL_TOOLS = "TASK_TMPL_TS"

#: D11（W9）：进 `rounds.jsonl` 的 metrics 白名单。旧集漏了 `TS_fail_segs`（「空因子」判词）
#: 与 `TS_qualified/TS_win_rate/TS_pl/TS_turnover`，事后读账查不出「为什么 0 成交」。
TS_MET_KEYS = (
    "TS_score", "TS_ann", "TS_net_ann", "TS_fund_ann", "TS_fund_note",
    "TS_pass_seg", "TS_expectancy", "TS_trades", "TS_dd_ratio",
    "TS_mae_p95", "TS_fee_drag", "TS_blowups", "TS_expo_mean",
    "TS_mdd", "TS_shp", "TS_turnover", "TS_win_rate", "TS_pl",
    "TS_qualified", "TS_fail_segs", "TS_holdout_pass", "TS_nhold_mean",
    # W21：持有期（中位，**bar 数**）此前没进白名单 ⇒ 历史 run 读不出「持了多久」，
    # 换频率时没法回答「MAX_HOLD=10 根 = 多少小时才合理」。补进白名单（只报不判）。
    "TS_hold_med",
    # W22：本次评价用的 MAE95 门（1h=0.10 / 4h=0.20）—— 落账，回看时不用猜当时用的哪档
    "TS_mae_gate",
    # W15（C）：`TS_min_perm`（三段里最差的置换分位）漏了 ⇒ W14 只能算「过段 6 条件」里的 5 条，
    # `perm_pct>=90` 一项目瞪眼。补进白名单后 `rounds.jsonl` 可完整复算过段判据。
    "TS_min_perm",
    # W19：「双正」目标的两个读数（只报不判 —— 不进四门、不改 ts_gate 计数）
    "TS_gross_up", "TS_gross_dn", "TS_gross_note",
    # W20：毛腿合计（全期零成本简单年化）—— 与 `TS_fee_drag` 同量纲，判「盖不盖得住费用」
    "TS_gross_all",
)

#: W15（F2）：**best 选取规则**（`TS_score` 不再参与排序）。
#: 为什么改：ts 的 dev 段几乎恒不过门 ⇒ `TS_score` 恒 `-1000`，旧的
#: `max(ok_exps, key=lambda e: e.metric)` 等价于「取列表第一个」，把同轮因子之间的真实差异
#: 全抹掉 —— W12 R1 的 `+2.1132`（全场唯一 `ann>0 & exp>0 & shp=1.589`）就是这样被埋掉的：
#: 它排第 2，而下一轮看到的永远是第 1 个。
#: 新规则按「**离门更近**」排（ts 的判据是四门，dev 段能判 G1/G3）：
#:   ① 有仓位（`TS_trades>0`）优先 —— **0 成交因子垫底**（否则它的 `net_ann=0.0`
#:      会赢过所有亏损因子，等于把「什么都不做」评为最优，这正是 D8 的反面坑）；
#:   ② `dev_pass` 过门优先；③ `TS_pass_seg` 多者优先；④ `TS_net_ann` 高者优先；
#:   ⑤ `TS_ann` 高者优先；⑥ `TS_mae_p95` 低者优先。
#: 全部 0 成交 / 全部同分时退回列表第一个（保持确定性，不引入随机）。
BEST_RULE = ("有仓位优先（0 成交垫底）→ dev_pass → pass_seg → net_ann → ann → mae_p95 低")


def _best_key(m: dict, ok: bool) -> tuple:
    """`BEST_RULE` 的排序键（越大越好）。`m` = `Experiment.metrics` 或 history 里存的那份。"""
    m = m or {}
    try:
        trades = float(m.get("TS_trades") or 0)
    except (TypeError, ValueError):
        trades = 0.0
    g = m.get("gates") or {}
    net, ann, mae = m.get("TS_net_ann"), m.get("TS_ann"), m.get("TS_mae_p95")
    return (1 if trades > 0 else 0,
            1 if (ok and g.get("dev_pass")) else 0,
            int(m.get("TS_pass_seg") or 0),
            float(net) if net is not None else -1e18,
            float(ann) if ann is not None else -1e18,
            -float(mae) if mae is not None else -1e18)


def pick_best_exps(exps: list) -> object:
    """按 `BEST_RULE` 选本轮最好的 `Experiment`（空列表会抛 `ValueError`，调用方先判空）。"""
    return max(exps, key=lambda e: _best_key(getattr(e, "metrics", {}) or {}, getattr(e, "ok", False)))


#: W19：段毛腿 → 类型判定的口径（写死，反馈与报告共用）。
BETA_RULE = ("双正 = 涨段>0 且 跌段>0；long-beta = 涨>0>跌（池子镜像）；"
             "short-beta = 涨<0<跌（反向暴露）；双负 = 两段都<0")


def beta_label(m: dict) -> str:
    """按 `TS_gross_up` / `TS_gross_dn` 判类型。**只报不判** —— 不进四门、不改 `ts_gate` 计数。"""
    u, d = (m or {}).get("TS_gross_up"), (m or {}).get("TS_gross_dn")
    if u is None or d is None:
        return "未知（缺段毛腿读数）"
    try:
        u, d = float(u), float(d)
    except (TypeError, ValueError):
        return "未知（段毛腿非数值）"
    if u != u or d != d:                       # NaN
        return "未知（段毛腿为 NaN）"
    if u > 0 and d > 0:
        return "双正 ✅（两段都赚）"
    if u > 0 > d:
        return "long-beta（涨赚跌亏 = 池子镜像）"
    if u < 0 < d:
        return "short-beta（跌赚涨亏 = 反向暴露）"
    return "双负（两段都亏）"


#: W20：`TS_gross_all` 与 `TS_fee_drag` 的可比口径（写死，模板/契约/反馈/报告共用）。
MARGIN_RULE = ("余量 = 毛腿合计 TS_gross_all（全期零成本毛收益简单年化，分母=全部 dev bar）"
               " − 费用 TS_fee_drag（年换手×单边成本，每净值每年）；两者同为「每净值每年」的简单比例，"
               "可直减。判据：双正 且 余量 ≥ 0 ⇒ 「双正且盖费」；双正但余量 < 0 ⇒ 「双正但被费用吃光」")


def gross_margin(m: dict) -> tuple[float | None, float | None, float | None]:
    """返回 `(毛腿合计, 费用, 余量)`；缺键/非数值/NaN 一律 `None`（不猜、不用 0 顶）。"""
    m = m or {}
    out: list[float | None] = []
    for k in ("TS_gross_all", "TS_fee_drag"):
        v = m.get(k)
        try:
            v = float(v) if v is not None else None
        except (TypeError, ValueError):
            v = None
        if v is not None and (v != v or v in (float("inf"), float("-inf"))):
            v = None
        out.append(v)
    g, fee = out
    return g, fee, (g - fee if (g is not None and fee is not None) else None)


def margin_label(m: dict) -> str:
    """W20：「双正 **且** 毛腿合计 ≥ 费用」的判定文案。**只报不判**（不是闸、不进 `ts_gate`）。

    口径见 `MARGIN_RULE`：`余量 = TS_gross_all − TS_fee_drag`（两者同量纲，可直接减）。
    四档：`双正且盖费 ✅` / `双正但被费用吃光` / `单边（…）` / `双负（…）`；缺读数给「未知」。
    """
    g, fee, margin = gross_margin(m)
    kind = beta_label(m)
    if kind.startswith("未知"):
        return f"未知（{kind}）"
    if margin is None:
        return f"{kind}｜余量未知（缺 TS_gross_all 或 TS_fee_drag）"
    if "双正" in kind:
        return ("双正且盖费 ✅（毛腿合计 ≥ 费用）" if margin >= 0
                else "双正但被费用吃光 ❌（毛腿合计 < 费用）")
    if "long-beta" in kind or "short-beta" in kind:
        return f"单边 —— {kind}（余量 {margin:+.4f}，方向一翻就整段亏）"
    return f"双负 —— {kind}（余量 {margin:+.4f}）"


def margin_text(m: dict) -> str:
    """反馈里「毛腿 vs 费用」这一行的正文（含余量与四档判定；缺读数照实写「缺」）。"""
    g, fee, margin = gross_margin(m)

    def _f(v: float | None) -> str:
        return "缺" if v is None else f"{v:+.4f}"

    return (f"毛腿合计={_f(g)} · 费用={_f(fee)} · **余量={_f(margin)}**"
            f" ⇒ **{margin_label(m)}**")


#: W24：「禁横截面」的**具体禁止清单 + 合法替代 + 为什么**（模板 `TASK_TMPL_TS*` 与 `contract()` 共用一套口径；
#: 静态检查器 `ts_cs_guard.py` 按同一口径判废 —— 改这段必须同步那边和模板，测试 W24-B1 钉住关键词）。
CS_RULES = (
    "**禁横截面（评价前做源码静态检查；命中的因子不评价、不进 SOTA/因子库/判档）**："
    "面板 index=(instrument, datetime) ⇒ `groupby(level=1)` / `level=-1` / `level=\"datetime\"` 都是"
    "「同一时刻跨标的」，其后接 rank / transform / agg **全部**判废（`groupby(<时刻层>)` 本身即违规）；"
    "`unstack(\"instrument\").rank(axis=1)` / `pivot(...).rank(axis=1)` 以及这类宽表"
    "（行=时刻、列=标的）上的 groupby 同样判废。"
    "合法替代：`groupby(level=\"instrument\")`（或 `level=0`）内做 rolling —— "
    "自身历史分位 `x.rolling(W, min_periods=W).rank(pct=True)`、自身 z-score、`shift(k)`，"
    "或直接用面板现成的 `$*_pct` 列（建表时已按滚动窗口算好）。"
    "**为什么**：跨标的分位会把仓位集中到极少数标的（W23 实测：10 个仓位实际只用中位 **2** 个标的，"
    "费用 8.77% vs 纯时序 1.42%），那是 regime 赌注，不是本赛道的 alpha。")



def _load_factor(path: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("_tsf_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "calculate_factor"):
        raise ValueError("缺 calculate_factor(panel)")
    return mod.calculate_factor


def _meta_of(path: Path, key: str) -> str:
    import re
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        return ""
    m = re.search(rf"^{key}\s*=\s*[\"'](.+?)[\"']", src, re.M)
    return m.group(1).strip()[:160] if m else ""


def _align(f, index: pd.MultiIndex) -> pd.Series:
    """把因子产出对齐成 **exposure Series**（DataFrame 有 exposure 列就取它）。"""
    if isinstance(f, pd.DataFrame):
        s = f["exposure"] if "exposure" in f.columns else f.iloc[:, 0]
    else:
        s = f
    s = s.copy()
    if s.index.names[0] == "datetime":
        s = s.reorder_levels(["instrument", "datetime"])
    s.index = s.index.set_names(["instrument", "datetime"])
    return s.reindex(index).astype("float64")


class TsEvaluator(Evaluator):
    """时序多空评价器（rd_loop 骨架的一个 evaluator 实现）。"""

    kind = "ts"

    def __init__(self, tools: bool = False) -> None:
        self.full: pd.DataFrame | None = None
        self.dev: pd.DataFrame | None = None
        self.cols: list[str] = []
        self.seen_sha: dict[str, int] = {}
        self.history: list[dict] = []
        self.last_sha: str = ""
        #: D10：本地 API 没有工具/命令 ⇒ 缺省用**无工具版**模板（有工具版留给 OpenCode 回退通道）
        self.tools = bool(tools)
        #: 建 loop 时留引用（probe 要用 out/ts_task_timeout；不反向持有资源）
        self.loop = None
        #: D6：probe 结果缓存（键 = 路径+mtime+size）—— code() 验过的，run() 不再算第二遍
        self._probe_cache: dict[tuple, tuple] = {}
        self._probe_calls = 0      # 真正执行因子的次数（D6 判据：同一文件只 1 次）
        self._probe_hits = 0       # 命中缓存的次数
        #: W21：本面板生效的「一年多少根 bar」（`prepare()` 里按面板间隔自愈，1h=8760 / 4h=2190）
        self.bars_year: int = int(T.BARS_YEAR)
        #: W24：最近一次「禁横截面」静态检查的结果（via `cs_check`；判废文本给反馈点名用）
        self.last_cs = None

    # ---------------------------------------------------------------- 准备/场景
    def prepare(self, loop) -> None:
        """切 dev 面板并落盘；**全窗口留在内存**（只在 oos() 用）。"""
        self.loop = loop
        full = loop.panel
        if full is None:
            full = T.load_panel(str(loop.panel_path))
        self.bars_year = self._apply_bars_year(full)
        self.full = full
        dev = full.loc[(slice(None), slice(DEV_START, DEV_END)), :]
        if dev.empty:
            raise RuntimeError(f"面板无 dev 段（{DEV_START}~{DEV_END}）")
        dev.to_parquet(Path(loop.out) / "dev_panel.parquet")
        loop.panel = dev
        self.dev = dev
        self.cols = [str(c) for c in full.columns]

    @staticmethod
    def _apply_bars_year(panel) -> int:
        """面板频率自愈（W21）：把 `T.BARS_YEAR` 对齐到面板真实的 bar 间隔，返回生效值。

        为什么必须有：`ts_core_eval.BARS_YEAR` 决定年化/费用/夏普的倍数。换成 4h 面板而没人
        改它 ⇒ 年化**放大 4 倍**、`TS_fee_drag` 也放大 4 倍，四门会拿错数判红判绿 —— 「看起来正常、
        其实全错」的静默腐烂（同 `eval_core` 2026-11-26 那个坑）。

        为什么是**自愈**而不是抛错：`rd_loop` 在 import 期就会按 `argv --panel`（缺省=4h 横截面面板）
        调 `freq_adapt.apply_env()`，所以「import 顺序」并不能保证 `ts_core_eval` 拿到的是**真正要跑那块**
        面板的频率（单测与库调用尤其如此）。这里以**实际加载的面板**为准重算一次，既不会错，也不依赖调用顺序。
        bar 间隔推不出（<100 个时刻 / 间隔为 0）⇒ 原样返回（合成小面板/单测不动它）。
        """
        try:
            uniq = pd.Series(panel.index.get_level_values(1).unique()).sort_values()
            if len(uniq) < 100:
                return int(T.BARS_YEAR)
            gap_h = float(uniq.diff().dt.total_seconds().dropna().median()) / 3600.0
            if not gap_h or gap_h <= 0:
                return int(T.BARS_YEAR)
            want = max(1, int(round(8760.0 / gap_h)))
        except Exception:                       # noqa: BLE001 —— 自检本身不许把正常跑批拖死
            return int(T.BARS_YEAR)
        if int(T.BARS_YEAR) != want:
            old = int(T.BARS_YEAR)
            T.BARS_YEAR = int(want)
            print(f"⊙ 频率自检：面板 bar={gap_h:g}h ⇒ BARS_YEAR {old} → {want}"
                  f"（年化/费用/夏普按新值算）；**MAE95 门 {T.mae_gate()}**"
                  f"（1h=0.10 / 4h=0.20，见 MAE_GATE_BY_FREQ）", flush=True)
        return int(T.BARS_YEAR)

    def scenario_block(self, loop) -> str:
        # D10：模型没有工具（本地 API）⇒ 用**无工具版**模板（删掉「必须运行 ts_oracle.py」的自验段）；
        # 有工具（OpenCode 回退）仍用原版。两版只差「评价方式」一节，其余硬约束逐字相同。
        name = TMPL_TOOLS if self.tools else TMPL_NOTOOLS
        tpl = (TS_DIR / name).read_text(encoding="utf-8")
        repl = {"@@R@@": str(getattr(loop, "loop_no", 1) or 1),
                "@@PY@@": sys.executable, "@@HERE@@": str(TS_DIR),
                "@@NCOLS@@": str(len(self.cols)),
                "@@COLS@@": " ".join(self.cols),
                "@@BARLABEL@@": "1h", "@@FEEDBACK@@": ""}
        for k, v in repl.items():
            tpl = tpl.replace(k, v)
        return tpl

    def contract(self, loop) -> str:
        return ("返回与 panel 同 index 的 `pd.Series`（=exposure，[-1,1]）或 DataFrame"
                "（两列 `exposure`/`score`）；文件内必须有 `calculate_factor(panel)`；"
                "顶部写 `MECHANISM = \"…\"` / `HYPOTHESIS = \"…\"`（供下一轮去重）。"
                "**面板列名一律带 `$` 前缀**（`panel[\"$close\"]`；写裸列名 `\"close\"` 会 KeyError）。"
                + CS_RULES +
                "**禁前视**：分位/标准化/秩必须 rolling 计算（第 t 根只能用 t 及之前），"
                "严禁对全样本直接 `rank(pct=True)` / `qcut` / 整体 zscore。"
                # W19/W20：优先目标（不是硬门）
                "**优先目标**：`TS_gross_up` 与 `TS_gross_dn` **双正**，**且** 毛腿合计 "
                "`TS_gross_all`（全期零成本简单年化）**≥** 费用 `TS_fee_drag`（年换手×单边成本）"
                "⇒ 余量 = `TS_gross_all − TS_fee_drag` ≥ 0；"
                "涨日赚跌日亏 = long-beta（池子的镜像，不是 alpha）。")

    def rules_block(self, loop) -> str:
        """W24：`plan()` 的赛道硬约束段（只 ts 有；xs 的 plan prompt 逐字不变）。

        为什么放这里：W22 的 CS 违规是 **plan 阶段**就把「rank_cs」写进因子规格的
        （代码里 `_cs_rank01` 还注明「规格指定的」）—— 只在 code 契约里写一句「禁横截面」不够，
        假设→规格这一步也要把禁止清单和合法替代摆出来。
        """
        return ("# 🔴 赛道硬约束（拆出的每个因子规格都必须在这条线内，违反即判废）\n"
                + CS_RULES + "\n")


    def fields_text(self, loop) -> str:
        return ("时序面板（1h，MultiIndex(instrument,datetime)）："
                + " ".join(self.cols) + "\n（完整硬约束见上面的「时序多空因子」场景段）")

    # ---------------------------------------------------------------- 加载/探针
    @staticmethod
    def _key_of(path: Path) -> tuple:
        """缓存键 = (绝对路径, mtime_ns, size)：文件被重写（mtime 变）⇒ 自然失效。"""
        p = Path(path)
        st = p.stat()
        return (str(p.resolve()), int(st.st_mtime_ns), int(st.st_size))

    def _index_names(self) -> tuple:
        """当前面板的 index 层名（静态检查按它把 `level=0/1` 翻成语义）。"""
        pnl = self.dev if self.dev is not None else None
        names = tuple(n for n in (getattr(getattr(pnl, "index", None), "names", None) or ()) if n)
        return names or CS.DEFAULT_INDEX_NAMES

    def cs_check(self, path: Path) -> str | None:
        """W24：写码后、评价前的「禁横截面」静态检查；违规 ⇒ 返回判废文本（`None` = 通过）。

        语法错不在这里拦（交给执行器报真实 traceback，避免两处各报一份把根因埋掉）。
        """
        v = CS.check_file(Path(path), self._index_names())
        if v.parse_error or v.clean:
            return None
        self.last_cs = v
        return v.message()

    def probe(self, path: Path, panel=None):
        """能否加载并对齐到 dev 面板；返回 (exposure Series | None, 错误文本)。

        D4/D6（2026-12-04）：
        · 真跑（loop 带 `ts_task_timeout`）⇒ 因子代码在**独立进程**里跑，到点 kill
          （`ts_task_runner.py`）—— 病态 `rolling.apply` 不会再把整批拖死；
        · 结果按 (路径, mtime, size) 缓存 ⇒ `code()` 验过的因子，`run()` **直接复用**，不再算第二遍。
        W24：**执行前**先做「禁横截面」静态检查（命中即判废，不跑、不评价）。
        """
        key = self._key_of(Path(path))
        if key in self._probe_cache:
            self._probe_hits += 1
            return self._probe_cache[key]
        self._probe_calls += 1
        cs_msg = self.cs_check(Path(path))
        if cs_msg is not None:
            # 每次「拦截」都打一行（probe 缓存键含 mtime ⇒ 模型重写后的新版本会再拦一次）：
            # 真跑时这是「拦了几个 / 重写几次才过」的唯一证据来源。
            _n = len(getattr(self.last_cs, "violations", []) or [])
            _l = ", ".join(str(v.lineno) for v in (getattr(self.last_cs, "violations", []) or [])[:4])
            print(f"⊙ CS 拦截（禁横截面）：{Path(path).name} 第 {_l} 行（{_n} 处）⇒ 判废、不评价",
                  flush=True)
            res = (None, cs_msg)
            self._probe_cache[key] = res
            return res
        loop = self.loop
        timeout = float(getattr(loop, "ts_task_timeout", 0) or 0) if loop is not None else 0.0
        res = None
        if timeout > 0 and loop is not None and self.dev is not None:
            res = self._exposure_via_subprocess(
                Path(path), Path(loop.out) / "dev_panel.parquet", self.dev.index, timeout)
        if res is None:                       # 合成面板/单测/未给超时 ⇒ 进程内（老行为）
            res = self._exposure_in_process(Path(path), self.dev)
        self._probe_cache[key] = res
        return res

    @staticmethod
    def _exposure_in_process(factor: Path, panel: pd.DataFrame):
        try:
            f = _load_factor(factor)(panel)
            return _align(f, panel.index), ""
        except Exception as e:                                 # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"

    def _exposure_via_subprocess(self, factor: Path, panel_file: Path,
                                 index: pd.MultiIndex, timeout: float):
        """在独立进程里跑因子；超时 ⇒ kill 并把错误文本交回（**不做评价**）。

        返回 `(Series|None, err)`；**返回 None 表示「这条路不可用」**（面板/执行器缺失），
        调用方会回落到进程内实现。
        """
        if not panel_file.is_file() or not RUNNER.is_file():
            return None
        sig = Path(factor).parent / "_sig"
        sig.mkdir(parents=True, exist_ok=True)
        out = sig / f"{Path(factor).stem}.exposure.parquet"
        cmd = [sys.executable, str(RUNNER), "--panel", str(panel_file),
               "--factor", str(factor), "--out", str(out)]
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=float(timeout))
        except subprocess.TimeoutExpired:
            out.unlink(missing_ok=True)
            return (None, f"timeout：单因子墙钟 {float(timeout):g}s 到点被 kill（{Path(factor).name}）")
        except Exception as e:                                 # noqa: BLE001
            return (None, f"{type(e).__name__}: {e}")
        tail = [ln for ln in (cp.stdout or "").splitlines() if ln.strip()][-1:]
        info: dict = {}
        if tail:
            try:
                info = json.loads(tail[-1])
            except Exception:                                  # noqa: BLE001
                info = {}
        if cp.returncode != 0 or not info.get("ok"):
            err = str(info.get("err") or "").strip()
            if not err:
                err = ((cp.stderr or "") + (cp.stdout or "")).strip()[-900:] or f"执行器 rc={cp.returncode}"
            out.unlink(missing_ok=True)
            return (None, err)
        try:
            dx = pd.read_parquet(out)
        except Exception as e:                                 # noqa: BLE001
            out.unlink(missing_ok=True)
            return (None, f"读不回 exposure：{type(e).__name__}: {e}")
        finally:
            out.unlink(missing_ok=True)
        return _align(dx, index), ""

    # ---------------------------------------------------------------- dev 判据
    @staticmethod
    def dev_gates(met: dict) -> tuple[dict, list[str]]:
        """dev 段预判：G1（样本内统计）+ G3（健康度）；G2/G4 要 held-out，只在 oos() 判。"""
        g1 = (int(met.get("TS_pass_seg", 0)) == 3
              and float(met.get("TS_expectancy", -1)) > 0
              and float(met.get("TS_blowups", 1)) == 0)
        g3 = (float(met.get("TS_mae_p95", 9)) <= T.mae_gate()
              and float(met.get("TS_fee_drag", 9)) <= T.FEE_CAP
              and float(met.get("TS_dd_ratio", 0)) >= T.DD_IMPROVE_GATE)
        g = {"G1": bool(g1), "G3": bool(g3), "dev_pass": bool(g1 and g3)}
        why = []
        if not g1:
            why.append("G1 样本内统计不合格（过段/期望/强平）")
        if not g3:
            why.append("G3 MAE95/费用/回撤改善超限")
        return g, why

    # ---------------------------------------------------------------- ④ run
    def run(self, loop, hyp, task, code: str, idx: int, path: Path):
        from rd_loop import Experiment
        exp = Experiment(hypothesis=hyp, tasks=[task], code=code, path=str(path))
        # W24：**兜底**（probe 已在 code() 阶段拦一次；这里再拦一次是因为 resume/旧 state
        # 可能直接把因子文件塞进 run()，且 `ok=True` 会一路进 SOTA/库/判档）
        v = CS.check_file(Path(path), self._index_names())
        if v.violations:
            exp.ok = False
            exp.err = v.message()
            exp.cs_violations = [x.to_dict() for x in v.violations]
            return exp
        s, err = self.probe(Path(path))
        if s is None:
            exp.err = err
            return exp
        met_s, _text = T.evaluate_factor(s, self.dev)
        met = {k: (v.item() if hasattr(v, "item") else v) for k, v in met_s.items()}
        g, why = self.dev_gates(met)
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        dup_of, corr = self.dup_check(loop, s, sha=sha)
        self.last_sha = sha
        exp.ok = True
        exp.gates = g
        # D8（W9）：**0.0 是合法读数**（空因子 TS_score=0），不能和「缺键」混为一谈。
        # 旧写法 `float(met.get("TS_score") or -1000.0)` 把 0.0 当缺失 ⇒ 空因子被记成 −1000、
        # 「本轮最好」被别的因子抢走。这里只在**真的缺键/None** 时兜底。
        _sc = met.get("TS_score")
        exp.metric = float(_sc) if _sc is not None and np.isfinite(float(_sc)) else -1000.0
        exp.scores = s
        exp.dup_of = dup_of or ""
        exp.dup_corr = corr
        exp.metrics = {
            # D11（W9）：白名单补齐 —— 旧集漏了 `TS_fail_segs`（「空因子」的唯一判词）与
            # `TS_qualified/TS_win_rate/TS_pl/TS_turnover`，导致 rounds.jsonl 里
            # 3 个 0 成交因子读不出「为什么 0 成交」。
            **{k: met.get(k) for k in TS_MET_KEYS if k in met},
            "gates": g, "gates_reason": why,
            "mechanism": _meta_of(Path(path), "MECHANISM"),
            "hypothesis_text": _meta_of(Path(path), "HYPOTHESIS"),
            "sha256": sha, "dup_like": bool(dup_of), "dev_window": f"{DEV_START}~{DEV_END}",
        }
        # W15（F1）：`history` 原先只记 path/sha/mechanism ⇒ feedback 无法回答「上一轮最好的是哪个」，
        # 只能用 `history[-2]`（逐因子 append ⇒ 那是**本轮倒数第二个**）。这里补记 metric/ok/关键读数，
        # 让 `_prev_best()` 能按「轮」+ `BEST_RULE` 选出真正的上轮 best。
        self.history.append({"round": getattr(loop, "loop_no", 0), "sha": sha,
                             "mechanism": _meta_of(Path(path), "MECHANISM"),
                             "path": str(path), "ok": bool(exp.ok),
                             "metric": exp.metric,
                             "metrics": {k: exp.metrics.get(k) for k in
                                         ("TS_net_ann", "TS_ann", "TS_fund_ann", "TS_pass_seg",
                                          "TS_expectancy", "TS_fee_drag", "TS_dd_ratio",
                                          "TS_mae_p95", "TS_blowups", "TS_trades", "gates")}})
        self.seen_sha.setdefault(sha, getattr(loop, "loop_no", 0))
        return exp

    # ---------------------------------------------------------------- 换皮（只报不判）
    def dup_check(self, loop, scores, sha: str = "") -> tuple[str | None, float | None]:
        """sha 相同或**逐标的信号相关** ≥ `DUP_CORR` ⇒ 报 `dup_like`；**不参与判档**。"""
        if sha and sha in self.seen_sha:
            return f"r{self.seen_sha[sha]}", 1.0
        refs = []
        if loop.trace.sota is not None and getattr(loop.trace.sota, "scores", None) is not None:
            refs.append(("sota", loop.trace.sota))
        refs += [(f"lib{i}", e) for i, e in enumerate(loop.trace.library)]
        best_name, best_r = None, None
        for name, ref in refs:
            r = _signal_corr(scores, ref.scores)
            if r is not None and (best_r is None or r > best_r):
                best_name, best_r = name, r
        if best_r is not None and best_r >= DUP_CORR:
            return best_name, round(float(best_r), 4)
        return None, (round(float(best_r), 4) if best_r is not None else None)

    # ---------------------------------------------------------------- best 选取（W15）
    @staticmethod
    def pick_best(exps: list):
        """本轮 best（`BEST_RULE`）。供 `rd_loop.step()` 在 ts 赛道调用 —— xs 仍走 `max(metric)`。"""
        return pick_best_exps(exps)

    @staticmethod
    def best_key(e) -> tuple:
        """`BEST_RULE` 的排序键（越大越好）。W17 用它判「本轮有没有可测改善」。"""
        return _best_key(getattr(e, "metrics", {}) or {}, getattr(e, "ok", False))

    @classmethod
    def is_improvement(cls, best, prev_exps: list) -> bool:
        """本轮 best 是否**严格优于**历史所有 ok 因子的最好键。

        W17（stall 口径）：ts 至今 0 个因子过 dev 门 ⇒ 没有 SOTA ⇒ 旧 stall 只在「刷新 SOTA」
        时归零，于是**单调上升**，第 4 轮起永久落「必须换新机制」，迭代最多连续 2 轮
        （W15 实测 R4~R8 全换族）。这里给「还没有 SOTA 的阶段」一个替代信号：
        **best 的 `BEST_RULE` 键严格变大**就算有改善。
        不可比/异常一律返回 False（宁可判停滞，不放宽）。
        """
        prev = [e for e in prev_exps if getattr(e, "ok", False)]
        if not prev or best is None or not getattr(best, "ok", False):
            return False
        try:
            return cls.best_key(best) > max(cls.best_key(e) for e in prev)
        except Exception:                                          # noqa: BLE001
            return False

    def _prev_best(self, loop) -> dict | None:
        """**上一轮真正的 best**（不是 `history[-2]`）。

        `history` 是逐因子 append 的，所以 `history[-2]` 在本轮有 ≥2 个成功因子时恒指向
        **本轮**倒数第二个。这里按 `round == loop_no - 1` 过滤后套 `BEST_RULE` 选。
        首轮（没有 round-1 的记录）返回 `None` ⇒ 反馈写「首轮，无上轮」。
        """
        cur = int(getattr(loop, "loop_no", 0) or 0)
        pool = [h for h in self.history
                if int(h.get("round") or 0) == cur - 1 and h.get("ok")]
        if not pool:
            return None
        return max(pool, key=lambda h: _best_key(h.get("metrics") or {}, True))

    # ---------------------------------------------------------------- ⑤ feedback
    def feedback(self, loop, hyp, exps):
        """反馈：**迭代优先，停滞/重复才换族**（2026-12-04 W13 老板纠正）。

        骨架（`rd_loop.propose`）本来就是「优先在 SOTA/上一轮上做一处改动；连续
        `STALL_ROUNDS` 轮没刷新 SOTA 才允许换新方向」。W5 为了修「R1=R2 字节相同」在 ts 反馈里
        写了一刀切的「必须换机制」⇒ W12 实测 6 轮 6 个族、一轮迭代都没有、stall 一直涨。
        现在：
          · **缺省 = 沿上一轮或 SOTA 改一处**（`parent=last|sota`），换族要在 `reason` 里写清为什么不沿上轮改；
          · 只有「`stall >= STALL_ROUNDS`」或「本轮与历史重复（sha 相同 / `dup_like`）」才**必须换经济机制**。
        去重（sha + 逐标的信号相关）与「同/近似代码不算新机制」两条**不变**。
        """
        from rd_loop import Feedback, STALL_ROUNDS
        ok = [e for e in exps if e.ok and e.metric is not None]
        # W15（F2）：本轮 best 走 `BEST_RULE`。旧写法 `max(ok, key=e.metric)` 在 `TS_score`
        # 恒 −1000 时等于「取列表第一个」，本轮另外两个因子的读数等于白跑。
        best = pick_best_exps(ok) if ok else None
        # W15（F1）：上轮 best —— 按 `round` 分组 + 同一规则。
        # 旧写法 `self.history[-2]` 是错的：`history` 在 `run()` 里**逐因子** append，
        # 所以 `[-2]` = **本轮倒数第二个成功因子**（实测 W13：r1→R1h2 / r2→R2h1 / r3→R3h2），
        # 评价器被要求「对比上轮」时对比的其实是本轮另一个兄弟因子。
        prev = self._prev_best(loop)
        sota = getattr(loop.trace, "sota", None)
        stall = int(getattr(loop.trace, "stall", 0) or 0)
        dups = [e for e in exps if getattr(e, "dup_of", "")]
        must_change = bool(stall >= STALL_ROUNDS or dups)
        why: list[str] = []
        if stall >= STALL_ROUNDS:
            why.append(f"已经连续 {stall} 轮没有刷新 SOTA")
        if dups:
            names = ", ".join(sorted({str(getattr(e, "dup_of", "")) for e in dups}))
            why.append(f"本轮有 {len(dups)} 个因子与历史重复（dup_of={names}；"
                       f"sha 相同或逐标的信号相关 ≥{DUP_CORR:.2f}）")

        lines = [f"# 上轮（{'**必须换机制**' if must_change else '**优先沿它做一处改进**'}）"]
        if prev:
            try:
                src = Path(prev["path"]).read_text(encoding="utf-8", errors="replace")[:4000]
            except Exception:                                  # noqa: BLE001
                src = "(读不到)"
            # W15（F1）：既然「上轮」现在是**真的上一轮 best**，就把它的读数一并给出 ——
            # 评价器的任务是「本轮相对上轮改进了多少」，没有上轮读数它只能凭感觉。
            pm = prev.get("metrics") or {}
            lines += [f"- 机制名：{prev.get('mechanism') or '(未声明)'}",
                      f"- 源码 sha256：`{prev['sha']}`",
                      f"- 上轮读数（同 dev 口径；本轮要和它逐项比）："
                      f"净年化={pm.get('TS_net_ann')} · 价格年化={pm.get('TS_ann')} · "
                      f"资金费腿={pm.get('TS_fund_ann')} · 过段={pm.get('TS_pass_seg')}/3 · "
                      f"期望={pm.get('TS_expectancy')} · 回合={pm.get('TS_trades')} · "
                      f"MAE95={pm.get('TS_mae_p95')} · 费={pm.get('TS_fee_drag')} · "
                      f"DD改善={pm.get('TS_dd_ratio')} · 强平={pm.get('TS_blowups')}",
                      f"- 已探索：{', '.join(h.get('mechanism') or '?' for h in self.history)}",
                      "```python", src, "```"]
        else:
            lines.append("- （首轮，无上轮）")
        if sota is not None:
            # 有 SOTA 时把它的机制与源码也给出来 —— 「沿 SOTA 改」才有依据（W13）
            sm = getattr(sota, "metrics", None) or {}
            mech = getattr(getattr(sota, "hypothesis", None), "mechanism", "") or "?"
            lines += ["# SOTA（当前最优，可沿它做一处改进）",
                      f"- 机制名：{mech}",
                      f"- dev 读数：TS_score={sm.get('TS_score')} · 价格年化={sm.get('TS_ann')} · "
                      f"净年化={sm.get('TS_net_ann')}",
                      "```python", (getattr(sota, "code", "") or "")[:2500], "```"]
        if best is not None:
            m = best.metrics
            lines += ["# 本轮读数（dev 段，客观读数，不许改写数字）",
                      f"- TS_score={m.get('TS_score')} · 价格年化={m.get('TS_ann')} · "
                      f"含资金费净年化={m.get('TS_net_ann')} · 资金费腿={m.get('TS_fund_ann')}",
                      f"- 过段={m.get('TS_pass_seg')}/3 · 期望={m.get('TS_expectancy')} · "
                      f"回合={m.get('TS_trades')} · MAE95={m.get('TS_mae_p95')} · "
                      f"费={m.get('TS_fee_drag')} · DD改善={m.get('TS_dd_ratio')}",
                      f"- dev 判据：{m.get('gates')}｜{m.get('gates_reason')}",
                      f"- 换皮（只报不判）：{m.get('dup_like')}（dup_of={best.dup_of or '-'}, "
                      f"ρ={best.dup_corr}）",
                      # W19：段毛腿 + 类型判定。**只报不判** —— 「双正」是优先目标，不是闸。
                      f"- **段毛腿**（零成本简单年化）：上涨段={m.get('TS_gross_up')} · "
                      f"下跌段={m.get('TS_gross_dn')} ⇒ **{beta_label(m)}**",
                      # W20：毛腿合计 vs 费用（同量纲可直减）—— 「双正」只是必要条件，
                      # 盖不住费用仍是要亏的（W19 实测 2 个双正的净年化都是负的）。
                      f"- **毛腿 vs 费用**（同量纲：毛腿合计=全期零成本简单年化 ｜ 费用=年换手×单边成本）："
                      f"{margin_text(m)}",
                      "- 「双正」= 两段都赚（真 alpha 的**必要**形态），但**必要不等于充分** —— "
                      "还要 `毛腿合计 ≥ 费用`（余量 ≥ 0）才算可交付。"
                      "**long-beta = 涨赚跌亏 = 池子镜像**，毛收益再高也不是 alpha。"
                      "下一轮优先往「对方向不敏感」的结构改（状态回归类）。"]
        # D9（W9）：ts 的反馈段必须**重贴赛道硬约束** —— 否则模型会在「下一轮方向」里提出
        # 横截面机制（W8 实测 R2 反馈原文：「转向横截面共同冲击下的分散化补偿机制…」）。
        # W24：被静态检查判废的因子先**点名 + 给改哪一行**（它们不评价、不进 SOTA/库/判档）。
        cs_hits = [e for e in exps if getattr(e, "cs_violations", None)]
        if cs_hits:
            lines += [f"# 🔴 本轮 {len(cs_hits)}/{len(exps)} 个因子因**横截面违规**被判废"
                      f"（已拦在评价前：不评价、不进 SOTA/因子库/判档）"]
            for e in cs_hits[:3]:
                nm = (e.tasks[0].name if e.tasks else Path(e.path).stem)
                for v in e.cs_violations[:2]:
                    lines.append(f"- **{nm}** 第 {v.get('line')} 行 [{v.get('kind')}]："
                                 f"`{v.get('snippet') or ''}`")
                    if v.get("hint"):
                        lines.append(f"  - 改法：{v['hint']}")
            lines += ["- 下一轮**必须**用合法替代重写（自身历史分位/自身 z-score/`$*_pct` 列），"
                      "别再换一个「按时刻分组」的写法。", ""]
        lines += ["# 🔴 赛道硬约束（违反即判废，**下面的「下一轮方向」也必须在这条线内**）",
                  "1. **禁横截面**（评价前有源码静态检查，命中即判废）：不得跨 instrument 做 "
                  "rank / zscore / mean / sort / 分组比较。我们的 index 是 `(instrument, datetime)` ⇒ "
                  "`groupby(level=1)` / `level=-1` / `level=\"datetime\"` 都是「同一时刻跨标的」；"
                  "`unstack(\"instrument\").rank(axis=1)` 与这类宽表（行=时刻、列=标的）上的 groupby 同样违规。"
                  "**合法**：`groupby(level=\"instrument\")` / `level=0` + "
                  "`rolling(W).rank(pct=True)`（自身历史分位）、`shift`、自身 z-score、`$*_pct` 列。",
                  "2. **禁前视**：第 t 根 bar 只能用 t 及之前的数据；分位/标准化/秩必须 rolling 计算。",
                  ""]
        if must_change:
            # W13：只有「停滞」或「重复」才要求换族；此时**允许换新方向**
            lines += ["# 🔴 本轮策略：**必须换新机制**",
                      f"- 原因：{'；'.join(why)}。",
                      "- **允许换新方向**：可以回到简单因子、也可以换一个机制族；"
                      "在 `reason` 里写明放弃的是哪一族、为什么放弃。"]
        else:
            # W13：缺省是**迭代**，不是换族 —— 与骨架 propose() 的语义对齐
            lines += ["# 🔴 本轮策略：**迭代优先**（能沿上轮/SOTA 改就别换族）",
                      "- 优先在**上一轮**或 **SOTA** 上做**一处**改动：改逻辑 / 加条件 / 修漏洞 / "
                      "换参数结构（如把固定窗口改成自适应、把单条件改成双条件、把阈值改成状态量）。",
                      "- 确实要新开题也可以，但必须在 `reason` 里写清**为什么不沿上轮改**。",
                      "- `parent` 字段：沿上轮改填 `last`；沿 SOTA 改填 `sota`；真正新开题填 `new`。"]
        lines += ["# 🔴 本轮硬约束",
                  "1. **相同或近似代码不算新机制**：不得提交与上面任一轮相同/近似的代码"
                  "（只改常数/窗口/阈值/变量名/等价重排不算改进，也不算换机制）。"
                  + ("本轮因停滞/重复，**必须换经济机制**。" if must_change else ""),
                  "2. 顶部写 `MECHANISM` / `HYPOTHESIS` 两行元数据"
                  "（沿上轮改就沿用同一机制名，并在 `HYPOTHESIS` 写清这处改动）。",
                  "3. 输出四段（缺一段不合格）：**Decision**（保留/放弃，只能依据上面的读数）｜"
                  "**Reason**（逻辑漏洞/数据问题/过拟合迹象 三选一并引用数字）｜"
                  "**与上轮的量化对比**｜**下一轮方向建议**（只给方向，不写具体因子）。"]
        txt, _usage = loop._ask("\n".join(lines), max_tokens=4000)
        d = _sections(txt)
        # SOTA 判定（W20 修 W19 缺陷）：ts 的 `TS_score` 在 dev 全过时**仍是 −1000**（四门是复合分，
        # 见 `dev_gates`），旧写法 `best.metric > sota_m` 因此**恒 False** ⇒ 过门也刷不了 SOTA、
        # `stall` 还继续上涨（W19 实测 R6 净 +0.307 > R4 +0.210 却没成 SOTA）。
        # 新口径：与 `best` 选取**同一把尺子** —— `BEST_RULE` 的排序键严格大于当前 SOTA 才算刷新。
        #   ① 无 SOTA ⇒ 第一个过 `dev_pass` 的因子直接设 SOTA（`sota` 为 None 分支）；
        #   ② 有 SOTA ⇒ 键严格变大才刷新（同键不刷，保证「没改善就不动 SOTA / stall」语义）；
        #   ③ **换皮因子（`dup_of` 非空）不许刷新 SOTA** —— 这是 ★1 换皮闸的既有硬规则
        #      （`rd_loop.py` 模块头 ★1：「不进 SOTA 候选」）：让 SOTA 的复制品替掉 SOTA 会让
        #      「stall 归零」变成可刷的假改善，因子库也会堆满同一条信号。W19 的 R6 正是这种
        #      （`dup_of=sota`、`dup_corr=1.0`）⇒ 它**不该**刷新，本口径下也不会。
        # ⚠️ 只改 ts 这一处；xs 的 decision 在 `rd_loop.feedback()` 里走 `metric`/合成口径，逐字未动。
        sota_prev = getattr(loop.trace, "sota", None)
        decision = bool(best is not None and best.gates.get("dev_pass")
                        and not getattr(best, "dup_of", "")
                        and (sota_prev is None
                             or _best_key(best.metrics or {}, True)
                             > _best_key(getattr(sota_prev, "metrics", None) or {}, True)))
        return Feedback(observations=d.get("decision", ""),
                        hypothesis_evaluation=d.get("reason", ""),
                        new_hypothesis=d.get("next", ""),
                        reason=d.get("compare", ""),
                        decision=decision, mode="model",
                        attribution=d.get("reason", ""), notes=str(best.metrics if best else ""),
                        vs_sota=d.get("compare", ""), verdict=d.get("next", ""),
                        model_decision=d.get("decision", ""))

    # ---------------------------------------------------------------- OOS（只跑一次）
    def _full_exposure(self, factor: Path, loop) -> tuple[pd.Series | None, str]:
        """全窗口 exposure：优先**独立进程**（D4 超时闸），回落进程内（合成面板/单测）。"""
        timeout = float(getattr(loop, "ts_task_timeout", 0) or 0)
        pp = getattr(loop, "panel_path", None)
        if timeout > 0 and pp is not None and self.full is not None:
            res = self._exposure_via_subprocess(Path(factor), Path(pp), self.full.index, timeout)
            if res is not None:
                return res
        try:
            return _align(_load_factor(factor)(self.full), self.full.index), ""
        except Exception as e:                                 # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"

    def oos(self, loop) -> dict:
        """终验：全窗口 + held-out + 四门，写 `verdicts.jsonl`。

        D5（2026-12-04 W9）：SOTA 为空（dev 全灭）时做**报表补全** —— 拿 dev 最好的 ok 因子跑一次
        全窗口，记录标 `partial=true / reason="no SOTA"`、`verdict="partial"`：
        **不进 SOTA、不进因子库、不参与候选/观察/淘汰计数**
        （`ts-gate` 按 verdict 计数，只认 候选/观察/淘汰 三个值，不认 partial）。
        """
        sota = loop.trace.sota
        partial = False
        if sota is None:
            cands = [e for (_h, e, _f) in loop.trace.hist
                     if getattr(e, "ok", False) and getattr(e, "path", "")]
            if not cands or self.full is None:
                return {}
            sota = max(cands, key=lambda e: (e.metric if e.metric is not None else -1e18))
            partial = True
        if self.full is None:
            return {}
        s, err = self._full_exposure(Path(sota.path), loop)
        if s is None:
            print(f"⚠ 终验跑不出读数：{err}", flush=True)
            return {"err": err, "partial": partial, "reason": ("no SOTA" if partial else "")}
        met_s, _ = T.evaluate_factor(s, self.full)
        met = {k: (v.item() if hasattr(v, "item") else v) for k, v in met_s.items()}
        ho = G.heldout_metrics(s, self.full)
        met.update(ho)
        j = G.judge(met)
        rec = {"factor": Path(sota.path).name,
               # 只报不判的记录用 "partial" 占位：判档函数一字未改，四门读数全在 gates 里
               "verdict": ("partial" if partial else j["verdict"]),
               "judge_verdict": j["verdict"],
               "partial": bool(partial),
               "gates": j["gates"], "reasons": j["reasons"],
               "TS_score": met.get("TS_score"),
               "TS_ann": met.get("TS_ann"), "TS_net_ann": met.get("TS_net_ann"),
               "TS_fund_ann": met.get("TS_fund_ann"), "ts": time.strftime("%F %T")}
        if partial:
            rec["reason"] = "no SOTA"
            rec["note"] = ("报表补全：dev 最好因子跑全窗口；不进 SOTA / 不进因子库 / "
                           "不计入候选-观察-淘汰计数")
        with (Path(loop.out) / "verdicts.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"window": f"{DEV_START}~{self.full.index.get_level_values(1).max()}", **rec}


def _signal_corr(a: pd.Series, b) -> float | None:
    """逐标的信号相关的中位数（不看收益，只看「是不是同一个信号」）。"""
    if b is None:
        return None
    try:
        bb = b.reindex(a.index) if isinstance(b, pd.Series) else None
        if bb is None:
            return None
        df = pd.DataFrame({"a": a, "b": bb}).dropna()
        if df.empty:
            return None
        rs = []
        for _sym, g in df.groupby(level=0):
            if len(g) < 30 or g["a"].std() == 0 or g["b"].std() == 0:
                continue
            rs.append(float(np.corrcoef(g["a"], g["b"])[0, 1]))
        return float(np.median(rs)) if rs else None
    except Exception:                                          # noqa: BLE001
        return None


def _sections(txt: str) -> dict:
    """把四段反馈粗解析成 dict（**同一行**的「Decision: …」也要吃进去；找不到就留原文片段）。"""
    out: dict = {}
    marks = {"decision": ("Decision", "决定"), "reason": ("Reason", "归因"),
             "compare": ("对比", "compare"), "next": ("下一轮", "Next", "方向")}
    buf: dict = {k: [] for k in marks}
    cur = None
    for raw in (txt or "").splitlines():
        ln = raw.strip()
        hit, tail = None, ""
        for k, keys in marks.items():
            if any(kk.lower() in ln.lower() for kk in keys):
                hit = k
                for sep in ("：", ":"):
                    if sep in ln:
                        tail = ln.split(sep, 1)[1].strip()
                        break
                break
        if hit:
            cur = hit
            if tail and tail != ln:
                buf[cur].append(tail)
            continue
        if cur and ln:
            buf[cur].append(ln)
    for k, v in buf.items():
        out[k] = "\n".join(v)[:1200]
    out["raw"] = (txt or "")[:1200]
    return out
