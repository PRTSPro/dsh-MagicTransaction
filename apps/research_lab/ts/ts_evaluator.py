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
    # W28：基准 MDD（同 2× 敞口等权买入持有）落账 —— 反馈要报「因子 MDD vs 基准 MDD」，
    # 报告也要能复算 dd_ratio 与「因子 MDD 要 ≤ 多少才够 1.6×」。只报不判。
    "TS_dd_base",
    # W22：本次评价用的 MAE95 门（1h=0.10 / 4h=0.20）—— 落账，回看时不用猜当时用的哪档
    "TS_mae_gate",
    # W15（C）：`TS_min_perm`（三段里最差的置换分位）漏了 ⇒ W14 只能算「过段 6 条件」里的 5 条，
    # `perm_pct>=90` 一项目瞪眼。补进白名单后 `rounds.jsonl` 可完整复算过段判据。
    "TS_min_perm",
    # W19：「双正」目标的两个读数（只报不判 —— 不进四门、不改 ts_gate 计数）
    "TS_gross_up", "TS_gross_dn", "TS_gross_note",
    # W20：毛腿合计（全期零成本简单年化）—— 与 `TS_fee_drag` 同量纲，判「盖不盖得住费用」
    "TS_gross_all",
    # W29：空仓/降敞口的实际使用量（控回撤的唯一抓手）—— 只报不判
    "TS_flat_bar", "TS_flat_frac",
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


def verdict_row_issues(rec: dict) -> list:
    """`verdicts.jsonl` 一行的**窗口 / held-out 可回溯性**校验 → 问题列表（空 = 合格）。

    DEF-20261209-05 A/C：一行必须能自证「这些读数属于哪个窗」并把 G4 用的 held-out
    两窗 net_ann / mae_p95 落盘。缺 `dev_window` / `oos_window` / `holdout.<seg>.net_ann` /
    `holdout.<seg>.mae_p95` 任一 ⇒ 该行判红（非空 issues）。纯函数，不读盘。
    """
    issues: list = []
    if not isinstance(rec, dict) or not rec:
        return ["空记录"]
    for k in ("dev_window", "oos_window"):
        if not rec.get(k):
            issues.append(f"缺 {k}")
    ho = rec.get("holdout")
    if not isinstance(ho, dict) or not ho:
        issues.append("缺 holdout")
    else:
        for seg, _a, _b in T.HOLDOUT_SEGMENTS:
            d = ho.get(seg)
            if not isinstance(d, dict):
                issues.append(f"缺 holdout.{seg}")
                continue
            for k in ("net_ann", "mae_p95"):
                if d.get(k) is None:
                    issues.append(f"缺 holdout.{seg}.{k}")
    return issues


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

#: W28：「年换手 ≤ 700」+「持有中位 9~12 根」优先目标 —— **只报不判**（不是闸；要变成闸得老板拍板）。
#: 依据（W27 受控扫描，2026-12-08）：`fee = 3.504 / H`（全换手，H=1..20 实测最大误差 0.2%）⇒
#: 费用只由**换手**决定；「持有几根」只是换手的**代理**，同一个 H 在**不同等效翻转份额**下费用差 2.4 倍
#: （W21 0.42 / W24 0.58 / W26 0.69）—— 所以把目标钉在**与份额无关的可判数字**上：年换手 ≤700
#: （`fee_drag = 年换手 × 单边成本 4bp` ⇒ 0.28，对 0.30 的费用门留 0.02 余量）。
#: ⚠️ 「持有 ≤8 根」（W26）**已废**：W27 实测它偏左 2~4 根（W26 那批份额 0.69，H=8 时 fee≈0.302 正好擦线）。
TURNOVER_TARGET = 700.0        # 年换手（净值倍数/年）；700 × 0.0004 = 0.28 = fee_drag
HOLD_LO, HOLD_HI = 9.0, 12.0   # 根（4h ⇒ 36~48 小时）；换手目标的**代理**，冲突时以换手为准
TURNOVER_GOAL = (
    "**成本侧目标（优先级见上：③ 换手 → ④ 持有）**："
    "③ **年换手 ≤ 700**（`TS_turnover`；⇒ `fee_drag ≈ 0.28`，对 0.30 的费用门留 0.02 余量）；"
    "④ **持有中位 9~12 根**（4h = 36~48 小时；`TS_hold_med`）—— ③ 的**代理**，不是独立目标。"
    "**为什么以 ③ 为主目标**：费用只由换手决定（`fee_drag = 年换手 × 单边成本 4bp`），"
    "而「持有几根」只是它的代理 —— 2026-12-08 受控扫描实测 `fee = 3.504 / H`（全换手 20 档、误差 ≤0.2%），"
    "但同一 H 在不同「等效翻转份额」下差 **2.4 倍**（W21 0.42 / W24 0.58 / W26 0.69）"
    "⇒ 上一批的「6~8 根」**偏左 2~4 根**（那批份额 0.69，H=8 时 fee≈0.302 正好擦线）。"
    "**④ 的由来**：份额 0.69 时 700 换手 ≈ 8.6 根、留 20% 余量 ⇒ **9 根起**；"
    "MAE 侧要到 12.5~16.2 根才顶 0.20 的门（随信号浮动）⇒ 取交集 **9~12 根**。"
    "若你的份额天然更低（换手小），5~6 根也能过 ③ —— **以 ③ 的实际读数为准，别为凑 ④ 把回合拖长**。"
    "**冲突时怎么办**（写死，与上面的四条并用）：③ 与 ④ 冲突 **以 ③ 为准**（例：持有 5 根但换手 650 合格 ⇒ 合格，"
    "不许为了落进 9~12 把持有拖到 MAE 顶门）；但 **② 不能为 ① 牺牲**：不许砍到 0 成交或一直空仓来凑低费用。"
    "⚠️ 换手不是越低越好：0 成交的 `fee=0` 但会被判垫底 —— 必须有回合。")


#: W29：「控回撤（因子 MDD ≤60%）」优先目标 + **明确允许空仓/降敞口** —— 只报不判（不是闸）。
#: 依据（W28 实测，2026-12-08）：`fee` 15/24、`MAE` 13/24 **已经可解**，只有 **`dd_ratio≥1.6` 是 0/24**
#: （中位 0.99、最大 1.088）；而三批 69 因子秩相关显示 **持有↔dd 只有 +0.16**（几乎正交）
#: ⇒ 降换手/缩持有**不会**改善回撤，必须单独打（状态不利时清仓/降敞口）。
#: 换算：`dd_ratio = |基准 MDD| / |因子 MDD|`，基准 ≈ −95.5% ⇒ 1.6 ⇔ |因子 MDD| ≤ 59.7%（取整 **60%**）。
MDD_TARGET = 0.60             # |因子 MDD| ≤ 60%（≈ dd_ratio ≥ 1.6；基准每轮反馈给实际值）
MDD_GOAL = (
    "**优先目标（四条，按优先级；都不是硬门）**："
    "① **控回撤：因子 MDD ≤ 60%**（等价 `dd_ratio ≥ 1.6`）。"
    "换算写死：`dd_ratio = |基准 MDD| / |因子 MDD|`，基准（同 2× 敞口等权买入持有）≈ **−95.5%** "
    "⇒ 要 1.6 就得 |因子 MDD| ≤ 95.5/1.6 = **59.7%**，取整 **60%**；每轮反馈会给**当轮实际基准 MDD**与"
    "「因子 MDD 要 ≤ 多少才够」，按实际值算。"
    "**为什么它排第一**：G3 三门里 `fee≤0.30`（62%）与 `mae≤0.20`（54%）**已经可解**，"
    "**只有 `dd≥1.6` 是 0/24**（2026-12-08 实测）；而且它**与持有期几乎正交**"
    "（三批 69 因子秩相关 ρ=**+0.16**）—— 降换手/缩持有 **不会改善** 它，必须单独打。"
    "② **双正且盖费**：涨段/跌段都赚，且毛腿合计 ≥ 费用（余量 ≥ 0）；"
    "③ **年换手 ≤ 700**（`TS_turnover`；⇒ `fee_drag ≈ 0.28`，对 0.30 留 0.02 余量）；"
    "④ **持有中位 9~12 根**（`TS_hold_med`）—— ③ 的**代理**。"
    "**🔴 允许空仓 / 降敞口（本批关键）**：为了控回撤，**允许 `exposure = 0`（空仓）或整体降敞口** —— "
    "例如「波动分位 > 0.9 时清仓」「趋势破位才做、趋势内空仓」「`exposure = exposure * 0.5`」。"
    "代价要认：**空仓期间不赚钱**，所以只在**不利状态**用，别长期躺平。"
    "评分口径会给 `平均名义敞口`（满仓 = 2.0×，低于 **1.2×** 会被标「资金利用率不足」——"
    "那是**评分**不是判据）⇒ 空仓 bar 大致别超 **40%**。"
    "⚠️ **空仓 ≠ 不交易**：仍必须有回合（0 成交的因子垫底）。"
    "**冲突时怎么办**（写死）：① 与 ② **并列第一、缺一不可**（只控回撤会变成躺平；只双正过不了 dd）；"
    "③ 与 ④ 冲突 **以 ③ 为准**；**② 不能为 ① 牺牲**（不许用「一直空仓」换低 MDD，那 gross=0、回合=0）；"
    "两步都不成立就**换机制**。")


def hold_text(m: dict) -> str:
    """反馈里「持有 vs 目标区间 9~12 根」这一行（含差距；缺读数照实写「缺」）。"""
    h = (m or {}).get("TS_hold_med")
    tgt = f"{HOLD_LO:g}~{HOLD_HI:g} 根"
    miss = f"持有中位=缺（目标 {tgt}；③ 是换手代理）"
    if h is None or (isinstance(h, float) and h != h):
        return miss
    try:
        hv = float(h)
    except (TypeError, ValueError):
        return miss
    if HOLD_LO <= hv <= HOLD_HI:
        return f"持有中位={hv:g} 根 ✅（目标 {tgt}）"
    if hv < HOLD_LO:
        return (f"持有中位={hv:g} 根 ⚠️偏短（目标 {tgt}，少 {HOLD_LO - hv:g} 根；"
                f"③ 只是换手代理 —— 只要 ② 换手达标就不必为凑 ③ 拖长持有）")
    return (f"持有中位={hv:g} 根 ❌偏长（目标 {tgt}，**多 {hv - HOLD_HI:g} 根**；"
            f"持有越长 MAE 越高 ⇒ 会顶 0.20 的门）")


def turnover_text(m: dict) -> str:
    """反馈里「年换手 vs 目标 700」这一行（`fee_drag = 换手 × 4bp` 同源，与份额无关）。"""
    v = (m or {}).get("TS_turnover")
    tgt = TURNOVER_TARGET
    if v is None or (isinstance(v, float) and v != v):
        return f"年换手=缺（目标 ≤{tgt:,.0f}，≈fee {tgt * T.COST_MAKER:.2f}）"
    try:
        vv = float(v)
    except (TypeError, ValueError):
        return f"年换手=缺（目标 ≤{tgt:,.0f}，≈fee {tgt * T.COST_MAKER:.2f}）"
    if vv <= tgt:
        return f"年换手={vv:,.0f} ✅（目标 ≤{tgt:,.0f}，余量 {tgt - vv:,.0f}）"
    return (f"年换手={vv:,.0f} ❌（目标 ≤{tgt:,.0f}，**超 {vv - tgt:,.0f}**；"
            f"≈fee {vv * T.COST_MAKER:.2f} vs 门 {T.FEE_CAP:.2f}）")


def fee_text(m: dict) -> str:
    """反馈里「费用 vs 门 0.30」这一行（门值用运行时 `T.FEE_CAP`，不写死）。"""
    gate = T.FEE_CAP
    v = (m or {}).get("TS_fee_drag")
    if v is None or (isinstance(v, float) and v != v):
        return f"费用=缺（门 {gate:.2f}）"
    try:
        vv = float(v)
    except (TypeError, ValueError):
        return f"费用=缺（门 {gate:.2f}）"
    if vv <= gate:
        return f"费用={vv:.4f} ✅（门 {gate:.2f}，余量 {gate - vv:.4f}）"
    return f"费用={vv:.4f} ❌（门 {gate:.2f}，**超 {vv - gate:.4f}**）"


def dd_text(m: dict) -> str:
    """W28/W29：反馈里「dd_ratio vs 门 1.6」**每一轮都给**因子 MDD / 基准 MDD / 差距 / 需要压到多少。

    为什么必须给具体 MDD：G3 的第三门是「相对同 2× 敞口等权买入持有的回撤改善」——
    模型只看到「1.19 < 1.6」时无从下手（W27 实测：合成换手机器 80 个点全档 0.96~1.19，
    换手率再怎么调也凑不出来；W28 实测 24 个因子 dd 全在 0.96~1.09）。
    给出「因子 MDD 要 ≤ X%」它才知道该压回撤（W29 的第一步）。
    """
    gate = T.DD_IMPROVE_GATE
    dd = (m or {}).get("TS_dd_ratio")
    base, mdd = (m or {}).get("TS_dd_base"), (m or {}).get("TS_mdd")
    tail = ""
    try:
        if base is not None and mdd is not None and float(base) < 0:
            tail = (f" —— 因子 MDD {float(mdd):.2%} vs 同 2× 敞口等权买入持有 {float(base):.2%}"
                    f"（因子 MDD 要 ≤ {float(base) / gate:.2%} 才够 {gate:.1f}×）")
    except (TypeError, ValueError):
        tail = ""
    if dd is None or (isinstance(dd, float) and dd != dd):
        return f"DD改善=缺（门 {gate:.1f}×）" + tail
    try:
        dv = float(dd)
    except (TypeError, ValueError):
        return f"DD改善=缺（门 {gate:.1f}×）" + tail
    if dv >= gate:
        return f"DD改善={dv:.2f}× ✅（门 {gate:.1f}×，余量 {dv - gate:.2f}×）" + tail
    return f"DD改善={dv:.2f}× ❌（门 {gate:.1f}×，**差 {gate - dv:.2f}×**）" + tail


def expo_text(m: dict) -> str:
    """W29：反馈里「敞口 / 空仓」这一行 —— 空仓与降敞口到底被用了多少（只报不判）。

    `TS_expo_mean` = 平均名义敞口（满仓 = `MAX_HOLD × 0.1 × LEV` = 2.0×）；评分口径（**不是判据**）
    在 < `MIN_AVG_NOTIONAL`(1.2×) 时标「资金利用率不足」。`TS_flat_bar` = 完全空仓的 bar 占比，
    `TS_flat_frac` = 空仓的 (标的,bar) 格占比。
    """
    floor = float(T.MIN_AVG_NOTIONAL)
    e = (m or {}).get("TS_expo_mean")
    fb, ff = (m or {}).get("TS_flat_bar"), (m or {}).get("TS_flat_frac")
    if e is None or (isinstance(e, float) and e != e):
        return f"敞口=缺（满仓 2.0×；评分下限 {floor:.1f}×）"
    try:
        ev = float(e)
    except (TypeError, ValueError):
        return f"敞口=缺（满仓 2.0×；评分下限 {floor:.1f}×）"
    s = (f"平均名义敞口={ev:.2f}×（满仓 2.0×；评分下限 {floor:.1f}×，"
         + (f"余量 {ev - floor:.2f}×）" if ev >= floor else f"**低 {floor - ev:.2f}×**——评分口径不是闸）"))
    try:
        if fb is not None:
            s += f" · 空仓 bar {float(fb):.0%}"
        if ff is not None:
            s += f" · 空仓格 {float(ff):.0%}"
    except (TypeError, ValueError):
        pass
    return s


def mae_text(m: dict) -> str:
    """反馈里「MAE vs 门」这一行（距门差距 + 是否过关）。门值用运行时 `T.mae_gate()`，不写死。"""
    gate = T.mae_gate()
    v = (m or {}).get("TS_mae_p95")
    if v is None or (isinstance(v, float) and v != v):
        return f"MAE95=缺（门 {gate:.2f}）"
    try:
        vv = float(v)
    except (TypeError, ValueError):
        return f"MAE95=缺（门 {gate:.2f}）"
    if vv <= gate:
        return f"MAE95={vv:.4f} ✅（门 {gate:.2f}，余量 {gate - vv:.4f}）"
    return f"MAE95={vv:.4f} ❌（门 {gate:.2f}，**超 {vv - gate:.4f}**）"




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
                # W19/W20：优先目标（不是硬门）；W26 追加「持有 ≤8 根」与冲突规则
                "**优先目标**：`TS_gross_up` 与 `TS_gross_dn` **双正**，**且** 毛腿合计 "
                "`TS_gross_all`（全期零成本简单年化）**≥** 费用 `TS_fee_drag`（年换手×单边成本）"
                "⇒ 余量 = `TS_gross_all − TS_fee_drag` ≥ 0；"
                "涨日赚跌日亏 = long-beta（池子的镜像，不是 alpha）。"
                # W28：持有 ≤8 根 → 年换手 ≤700 + 持有 9~12 根；W29：再叠「控回撤 MDD ≤60% + 允许空仓」
                + MDD_GOAL + TURNOVER_GOAL)

    def rules_block(self, loop) -> str:
        """W24：`plan()` 的赛道硬约束段（只 ts 有；xs 的 plan prompt 逐字不变）。

        为什么放这里：W22 的 CS 违规是 **plan 阶段**就把「rank_cs」写进因子规格的
        （代码里 `_cs_rank01` 还注明「规格指定的」）—— 只在 code 契约里写一句「禁横截面」不够，
        假设→规格这一步也要把禁止清单和合法替代摆出来。
        """
        return ("# 🔴 赛道硬约束（拆出的每个因子规格都必须在这条线内，违反即判废）\n"
                + CS_RULES + "\n"
                # W26/W28/W29：目标也要在「拆规格」这一步摆出来 —— 否则规格里根本没有「回撤/换手/持有几根」的约束
                + "# 🎯 优先目标（规格里要能看出这四条怎么落地：**回撤怎么控**、换手怎么压、持有几根）\n"
                + MDD_GOAL + "\n" + TURNOVER_GOAL + "\n")


    def fields_text(self, loop) -> str:
        return ("时序面板（4h，MultiIndex(instrument,datetime)）："
                + " ".join(self.cols) + "\n"
                # W31：新列给一句用途（字段卡里就能看到，免得模型不知道它们是什么）
                "🆕 W31 新维度（与价格派生列**不是同一批信息**）："
                "`$trades`=4h 成交笔数 · `$sz`=均笔规模（USD/笔；与成交额 ρ=0.947/0.799，**直接用会退化成成交量**）· "
                "`$mk_prem`=标记价溢价（标记价/最新价−1，**滞后 ≤8h**、缺口留空）· "
                "`$taker_ls`=**量加权**主动买占比（0~1，0.5=平衡；W31 起换了口径）。"
                # W32：残差化列（数据层已算好，模型不该自己再残差化一遍）
                "🆕 W32 残差化（**优先用这两列**）：`$trades_resid` / `$sz_resid` = 笔数 / 均笔规模对 `$qv` 的"
                "**逐标的滚动回归残差** z（60 天窗口、只用 t 之前的历史；正 = 比同成交额下的历史水平更多/更大）。"
                "与 `$qv` 的 |ρ| < 0.04 ⇒ 真独立；⚠️ 两列**近乎互为镜像**（log(额/笔数)=log(额)−log(笔数)，|ρ|≈1）⇒ **当一维用**。"
                "\n（完整硬约束见上面的「时序多空因子」场景段）")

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

    def liq_details(self, s, top: int = 3) -> dict:
        """W26：逐仓强平**点名** —— 哪只标的、哪根 bar、哪个方向、单根亏多少（占净值）。

        为什么要有：`TS_blowups` 只是个计数，模型看到「1」不知道是自己的方向错了、仓位结构错了，
        还是某只币的单根极端行情。点名后它才改得动（是「个别币」还是「系统性」一眼可判）。

        口径与 `bt_lev` 逐字一致：`slot = (W × LEV) × forward_ret`，`margin = 1/MAX_HOLD`，
        `liq = slot <= -margin`（亏光一仓保证金）。亏多少 = 该格 slot 值（未截断的真实亏损）。
        """
        if s is None or self.dev is None:
            return {}
        try:
            ev, sv = T.split_factor(s, self.dev.index)
            E = pd.Series(ev, index=self.dev.index).unstack("instrument").sort_index()
            S = pd.Series(sv, index=self.dev.index).unstack("instrument").sort_index()
            S = S.reindex(index=E.index, columns=E.columns)
            EC = T.cap_slots(E.to_numpy(dtype="float64"), S.to_numpy(dtype="float64"))
            W = pd.DataFrame(EC / T.MAX_HOLD, index=E.index, columns=E.columns)
            r = T.forward_ret(self.dev).reindex_like(W).fillna(0.0)
            slot = (W * T.LEV) * r
            margin = 1.0 / T.MAX_HOLD
            hit = slot.to_numpy() <= -margin
            if not bool(hit.any()):
                return {}
            rows = []
            for t, j in zip(*np.where(hit)):
                rows.append({"instrument": str(W.columns[j]), "datetime": str(W.index[t]),
                             "side": int(np.sign(W.iat[t, j])) or 0,
                             "loss": float(slot.iat[t, j]), "bar_ret": float(r.iat[t, j])})
            rows.sort(key=lambda d: d["loss"])
            return {"n": int(hit.sum()), "worst": rows[:max(1, int(top))]}
        except Exception as e:                                     # noqa: BLE001 - 点名失败不许打断评价
            return {"err": f"{type(e).__name__}: {e}"}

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
        # W29：空仓/降敞口用量（只报不判）—— 「允许空仓」是不是真被用上，看这两个数
        try:
            _ev, _sv = T.split_factor(s, self.dev.index)
            _A = np.abs(np.asarray(_ev, dtype="float64"))
            met["TS_flat_frac"] = float((_A <= 1e-12).mean())
            _bar = pd.Series(_A, index=self.dev.index).groupby(level=1).sum()
            met["TS_flat_bar"] = float((_bar.to_numpy() <= 1e-12).mean())
        except Exception:                                      # noqa: BLE001 - 统计失败不许打断评价
            pass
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
        # W26：强平点名（只对 TS_blowups>0 的因子算一次；既进 rounds.jsonl 也进下一轮反馈）
        try:
            if float(met.get("TS_blowups", 0) or 0) > 0:
                _ld = self.liq_details(s)
                if _ld:
                    exp.liq_details = _ld
        except Exception:                                      # noqa: BLE001 - 点名失败不许打断评价
            pass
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
                                          "TS_turnover", "TS_hold_med", "TS_dd_base",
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
                      f"换手={pm.get('TS_turnover')} · 持有={pm.get('TS_hold_med')} 根 · "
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
                      # W28：**五数 + 每个的距门/距目标差距**（换手/费用/dd/MAE/持有）。
                      # 为什么全给：G3 三门里 fee 只由换手决定、dd 是换手凑不出来的第三道墙
                      # （W27：合成机器 80 点全档 0.96~1.19 < 1.6）—— 模型看不到 dd 就永远不知道怎么改。
                      "- **五数 vs 门/目标（每条带差距）**：",
                      f"  - {turnover_text(m)}",
                      f"  - {fee_text(m)}",
                      f"  - {dd_text(m)}",
                      f"  - {mae_text(m)}",
                      f"  - {hold_text(m)}",
                      # W29：空仓/降敞口用没用上（只报不判）—— 控回撤的唯一抓手，模型必须看到自己用了几分
                      f"  - {expo_text(m)}",
                      "- 「双正」= 两段都赚（真 alpha 的**必要**形态），但**必要不等于充分** —— "
                      "还要 `毛腿合计 ≥ 费用`（余量 ≥ 0）才算可交付。"
                      "**long-beta = 涨赚跌亏 = 池子镜像**，毛收益再高也不是 alpha。"
                      "下一轮优先往「对方向不敏感」的结构改（状态回归类）。"]
        # W26：强平点名 —— 把「TS_blowups=1」变成「哪只币 / 哪根 / 哪个方向 / 亏多少」
        liq_hits = [e for e in exps if getattr(e, "liq_details", None)]
        if liq_hits:
            lines += [f"# 🔴 本轮 {len(liq_hits)}/{len(exps)} 个因子出现**逐仓强平**"
                      f"（G1 的 `TS_blowups==0` 直接挂）"]
            for e in liq_hits[:3]:
                nm = (e.tasks[0].name if e.tasks else Path(e.path).stem)
                d = e.liq_details or {}
                lines.append(f"- **{nm}**：{int(d.get('n') or 0)} 次强平；最差 "
                             f"{len(d.get('worst') or [])} 个 ——")
                for w in (d.get("worst") or [])[:3]:
                    side = int(w.get("side") or 0)
                    sd = "多" if side > 0 else "空"
                    lines.append(f"  - `{w.get('instrument')}` {w.get('datetime')} {sd}头"
                                 f"（side={side:+d}）单根亏 **{float(w.get('loss') or 0):+.3f}**（占净值；"
                                 f"该 bar 收益 {float(w.get('bar_ret') or 0):+.2%}）")
            lines += ["- 判断：是**个别币的单根极端行情**，还是**你的方向/仓位结构**有问题；"
                      "下一轮针对性修（别只改阈值）。", ""]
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
            # 🔴 2026-12-20（DEF-20261209-05 B）：partial 选因子改用**与 SOTA 同一把尺子**
            #    （`BEST_RULE` / `_best_key`）。旧写法 `max(cands, key=e.metric)` 取的是
            #    `TS_score`，而 dev 全灭时它恒为 −1000 ⇒ `max` 全并列 ⇒ 实际取到"第一个 ok
            #    的候选"（读数不可复现地依赖轮次顺序）。
            sota = max(cands, key=lambda e: _best_key(getattr(e, "metrics", None) or {},
                                                       getattr(e, "ok", False)))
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
        # 🔴 2026-12-20（DEF-20261209-05 A/C）：旧 `window` 标签写到 full 的末值（如 2026-11），
        #    而 `TS_*` 全部出自 `evaluate_factor` 的 `SCORE_SEGMENTS`（只到 2025-06-30）⇒
        #    **标签与数值不同窗**。拆成 dev_window / oos_window 并写进 `verdicts.jsonl`
        #    （一行自证它属于哪个窗）；held-out 两窗的 net_ann / mae_p95（G4 依据）也一并落盘。
        _oos_max = str(self.full.index.get_level_values(1).max())[:10]
        dev_window = f"{DEV_START}~{DEV_END}"
        oos_window = f"{T.HOLDOUT_SEGMENTS[0][1]}~{_oos_max}"
        holdout = {}
        for _seg, _a, _b in T.HOLDOUT_SEGMENTS:
            holdout[_seg] = {"window": f"{_a}~{_b or _oos_max}",
                             "bars": int(met.get(f"{_seg}_bars") or 0),
                             "net_ann": met.get(f"{_seg}_net_ann"),
                             "mae_p95": met.get(f"{_seg}_mae_p95")}
        rec = {"factor": Path(sota.path).name,
               # 只报不判的记录用 "partial" 占位：判档函数一字未改，四门读数全在 gates 里
               "verdict": ("partial" if partial else j["verdict"]),
               "judge_verdict": j["verdict"],
               "partial": bool(partial),
               "gates": j["gates"], "reasons": j["reasons"],
               "TS_score": met.get("TS_score"),
               "TS_ann": met.get("TS_ann"), "TS_net_ann": met.get("TS_net_ann"),
               "TS_fund_ann": met.get("TS_fund_ann"),
               "dev_window": dev_window, "oos_window": oos_window, "holdout": holdout,
               "ts": time.strftime("%F %T")}
        if partial:
            rec["reason"] = "no SOTA"
            rec["note"] = ("报表补全：dev 最好因子跑全窗口；不进 SOTA / 不进因子库 / "
                           "不计入候选-观察-淘汰计数")
        with (Path(loop.out) / "verdicts.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"dev_window": dev_window, "oos_window": oos_window, **rec}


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
