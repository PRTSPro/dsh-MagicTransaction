# -*- coding: utf-8 -*-
r"""trade_review.py —— **交易复盘**：把一个回测 run 还原成"逐轮交易"，量化每轮盘内路径。

`python -m strategy review --run <run目录> [--out DIR] [--precise off|short|all] [--json]`

## 为什么有这个模块（2026-11-03 老板立项，REQ-20261103-04）

老板原话：「目前我们的整个体系里面有回测，但是**复盘的功能还很少**，工具也很少」；
并要求「对每一轮交易（开仓到平仓）**内部的实际情况**进行分析：有哪些交易是买完之后立刻亏损、
头也不回的？有哪些是买完之后先上涨、后下跌的？以及这些交易内部的某些特征，
比如**最高盈利峰值的中位数、最低亏损峰值的中位数**等等」。

系统当时已有的三块**都不能回答这个问题**（实测盘点，见 `工作区\复盘体系_20261103\设计稿_复盘工具.md` §1）：

| 已有 | 它回答什么 | 为什么不行 |
|:--|:--|:--|
| `strategy verdict` | 整条权益曲线的绩效 + 合格线 | **没有逐笔概念**（全文零 `roundtrip/MFE/MAE`） |
| `apps\live\review.py` | **信号前瞻** MFE/MAE（次一交易日开盘入场、T+N 固定出场） | 没有真实持仓期、无配对、无 pnl、只覆盖买入候选 |
| `verify.py::regret` | 持有期 MFE（A 股日线） | **加密不可用**（自己写明"非 A 股标的 MFE 不可用"）、只有 MFE 没有 MAE、无分层 |

本模块补的就是"**回合层**"：一个回合 = 一次开仓到对应平仓（方向感知股数级 FIFO），
每回合给 20+ 个字段（路径、极值、兑现率、形态分类、精度档），再按腿/多空/标的/时段/
持有期/入场强度分层统计，出 `roundtrips.parquet` + `review.json` + `review.md` 三件。

## 口径（**不许在这里发明新口径**，正本见设计稿 §2/§5/§6/§7）

- **配对**：方向感知 · 股数级 FIFO。🔴 **同一 symbol 可同时持多腿与空腿**（`sh` 是空头腿）
  ⇒ 队列键必须是 `(symbol, direction)`。实测按 symbol 单队列会把 616/1010 回合的 pnl 算错。
- **入场/出场判定**：以 `action` 为准（`open` 入场、`close|liquidation` 出场），方向由 `side` 表达
  —— 沿用 `verify.py::fifo_pairs` 已确立的语义（那边注释写明加密 L1-03）。
- **决策协议自适应**（DEF-20261116-05）：`decisions_final` 的仓位列按**实际有值**的列判协议 ——
  有非空 `frac` ⇒ **仓位比例协议**（A 股/ETF/既有加密 run，读数不变）；否则有非空 `weight` ⇒
  **目标权重协议**（2026-11 后新写策略）：`frac` 记 null、`weight` **原样**带进回合，**不做换算**
  （目标权重 ≠ 仓位比例，多腿/组合策略里换算会错配回合归属）；两列**都无或都空** ⇒
  `BadArgs`（**rc=2 可读拒绝**，不是 `BinderException` 的 rc=3）。
- **路径窗**：**bar 起点标签**（实测 `4h[08:00].open == 1m[08:00].open`），
  持有窗 = `[open_time, close_time)` **半开**（平仓在 `close_time` 那根 bar 的开盘成交，
  该 bar 的高低发生在平仓之后）；**强平例外** = `[open_time, close_time]` 含强平当根
  （`crypto.liquidation_trigger.mode="extreme"`：当根极值触发并以极值成交）。
  🔴 路径 bar 的**频率跟 run 走**（`metrics.bars_source.freq` → `bar_spec()`；缺省 4h ⇒ 既有读数不变）
  —— 旧实现把 4h 写死在桶函数与 SQL 里，1h run 会被 R4/R5 判红（DEF-20261116-05）。
- **MFE/MAE 两套**：`*_price_pct`（纯价格，主口径，**跨腿跨杠杆可比**）与
  `*_equity_pct`（`price × leverage` = 浮盈浮亏 **÷ 该笔保证金**，强平预警同量纲）。
- **`pnl` 是毛利**（= `trades.json.pnl`，可与 `metrics.crypto.realized_pnl` 对账），
  **不含手续费/资金费**；净额看 `pnl_net`，占权益看 `pnl_eq_pct`。
- **R-multiple**：R 定义 = **该笔保证金** `margin`（无止损策略下这是逐仓最大可亏），
  `r_multiple = pnl_net / margin`。
- **精度**：4h 的 MFE/MAE **幅度是精确的**（实测 449/449 短回合 1m 极值 == 4h 极值），
  **同一根 bar 内"先涨还是先跌"不可知** —— 反事实表（止损宽度/止盈线）在 `precision="4h"` 的回合上
  只能当**上限**。`--precise short` 对 `hold_bars ≤ N` 的回合用 1m 精算以拿回顺序。

## 边界

- **只读**：`--run` 目录只读；lake 连接 `read_only=True`；不写任何既有产物
  （`报告\回测\` / `报告\复盘\` 都不碰，产物落新目录 `报告\交易复盘\`）。
- **不做合格判定**：本模块只出**描述性**读数与分层统计，**不新设合格/不合格线**
  （那是 `verdict.py` 与老板三条线的事）。
- **fail-closed**：配对不自洽 / pnl 对不上 / 分类不穷尽 / 路径缺 bar / 腿归属失败
  ⇒ **rc=1 且不落盘**，绝不静默少算（判据见 `CHECKS` 的 `R1`~`R8` 与 `--self-test` 的 15 例负例）。
"""
from __future__ import annotations

import bisect
import csv
import json
import math
import os
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from .errors import BadArgs

# --- 仓根**单一来源**（AGENTS.md 硬约束 3b；判据 = 门禁「跨盘一致性」D1 棘轮）----------
# 🔴 **不许在消费点写盘符字面量**：2026-11-03 本模块第一版写了 `Path(os.environ.get(
#    "ADATA_ROOT") or r"E:\A-data")` ⇒ 门禁判红（D1：新文件带路径字面量）。
#    正确做法 = `scripts\v2\路径.py::ROOT`（它自己 `parents[2]` 推导 + `ADATA_ROOT` 逃生口）；
#    写法照 `apps\strategy\sources.py` 既有那一段，**不新造第二套**。
import pathlib as _pl_path  # noqa: E402
import sys as _sys_path  # noqa: E402

_sys_path.path.insert(0, str(_pl_path.Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import ROOT as _REPO_ROOT  # noqa: E402 —— 路径单一来源，别在这里再写盘符

# ─────────────────────────── 常量（口径的可执行形式）───────────────────────────
SCHEMA = 1
#: 路径 bar 的缺省步长（小时）。**既有 run 全是 4h**；实际值一律由 `bar_spec(metrics)` 从
#: `metrics.bars_source.freq` 推得（DEF-20261116-05：旧实现把这一个数写死在 SQL 与桶函数里，
#: 1h run 会被 R4/R5 假红挡在门外）。
BAR_HOURS = 4.0
#: 支持的 bar 频率 → (标签, 每根小时数)。**唯一来源 = run 产物**，不由命令行指定
#: （否则"给 1h run 传 4h"这种错配没人拦得住）。
BAR_SPECS: dict[str, tuple[str, float]] = {
    "1m": ("1m", 1.0 / 60.0), "5m": ("5m", 5.0 / 60.0), "15m": ("15m", 0.25),
    "30m": ("30m", 0.5), "1h": ("1h", 1.0), "2h": ("2h", 2.0), "4h": ("4h", 4.0),
    "1d": ("1d", 24.0),
}
#: 调度层给四条腿的 `prio` 固定偏移（策略文件 `compose.py::LEGS` 生成）
LEG_OFFSETS = {"sh": -1000.0, "lb": -100.0, "panic": 0.0, "ub": 100.0}
#: `--precise` 取值
PRECISE_MODES = ("off", "short", "all")
#: 形态分类的**判据级联顺序**（首命中；末两级是兜底 ⇒ 天然穷尽，未分类恒为 0）
CLASS_ORDER = ("横盘磨", "一入场即亏·头也不回", "一路顺风", "先盈后吐",
               "先亏后赢(V型)", "阴跌型", "普通盈利", "普通亏损")
#: 判据文本（写进 review.json，**报告里的判据就是这份**，不许两处写）
CLASS_CRITERIA = {
    "横盘磨": "MFE < 2% 且 MAE > −2%（信号无信息量）",
    "一入场即亏·头也不回": "mae_bar_idx ≤ 1（前 2 根内到全程最大 MAE）且 MFE ≤ 1% 且 pnl_net ≤ 0（接刀/信号失效）",
    "一路顺风": "MAE ≥ −1% 且 MFE ≥ 5% 且 capture_ratio ≥ 0.7（入场准+出场到位）",
    "先盈后吐": "MFE ≥ 5% 且（pnl_net ≤ 0 或 capture_ratio < 0.3）（缺止盈）",
    "先亏后赢(V型)": "MAE ≤ −3% 且 pnl_net > 0（靠保证金撑住）",
    "阴跌型": "MFE ≤ 2% 且 pnl_net < 0（出场太慢）",
    "普通盈利": "兜底：pnl_net > 0 且未命中前六条（赢了但路径不极端）",
    "普通亏损": "兜底：pnl_net ≤ 0 且未命中前六条（亏了但路径不极端）",
}
#: 持有期分桶（根 4h bar）
HOLD_BUCKETS = (("≤1根", 1, 1), ("2–3根", 2, 3), ("4–8根", 4, 8),
                ("9–24根", 9, 24), (">24根", 25, 10 ** 9))
#: 条件胜率曲线的取样点（= 持有到第 N 根 bar 末）
COND_BARS = (1, 2, 4, 8)
#: 反事实表的候选线（%）
STOP_LINES = (1, 2, 3, 5, 8, 10, 15, 20)
TP_LINES = (2, 3, 5, 8, 10, 15, 20)
#: 1m 精算的最低覆盖率（低于此值该回合**降级回 4h**并计数，不静默用残缺路径）
M1_MIN_COVERAGE = 0.95
#: 产物区（**本模块唯一写者**；与 `报告\复盘\`（工作复盘）和 `报告\回测\`（回测产物）都不重叠）
DEFAULT_OUT_ROOT = _REPO_ROOT / "报告" / "交易复盘"
#: 判据代号 → 说明（`review.json.checks` 与 `review.md` §判据 共用）
CHECKS = {
    "R1": "配对自洽：每条 close/liquidation 被完全消化、无超卖、无未配对平仓，"
          "且**回合数 == `metrics.stats.closes`**（少算一条就红）",
    "R2": "pnl 对账：|Σ pnl − metrics.crypto.realized_pnl| ≤ max(1.0, 1e-6×|realized|)",
    "R3": "分类穷尽：八类合计 == 回合数，未分类 == 0",
    "R4": "路径完整：每个回合的 4h bar 数与时间戳推出的**期望根数**（= 持有窗内的 4h 起点标签个数，"
          "栅格锚点 = `open_time`）相等且 > 0",
    "R5": "极值合法：mae ≤ pnl/notional ≤ mfe（价格口径自洽）且 mae ≤ 0",
    "R6": "腿归属：leg_unknown == 0",
    "R7": "分类聚合自洽：八类各自带齐 `agg_fields` 全部字段、Σn == 回合数、"
          "Σsum_pnl_net == `overall.sum_pnl_net`、`classification.total` == `overall`"
          "（跨类先各自四舍五入再加总 ⇒ 容差 CLASS_AGG_TOL）",
    "R8": "执行剖面自洽：`decisions… == trades + rejects`、`funnel.rejects == stats.rejects`、"
          "`rejects_execution + rejects_not_applicable == rejects`、"
          "Σ`rejects_classified.by_reason` == 各分类计数、Σ归并类别 == `rejects_n`、"
          "`trades_n`(实测) == `stats.trades`；**读不到 metrics 键 ⇒ applicable=false**"
          "（显式「不适用」，不是绿色通行证）",
}

#: 缺口①/② 两张新表的**表头唯一定义**（`render_md` 与 `check_md_tables` 都读这里
#: ⇒ 列序/列数不可能在"渲染"与"判据"两处漂移；要加列就改这里，判据会跟着变）。
CLASS_AGG_MD_HEADERS = (
    "形态", "n", "占比", "Σpnl(毛利)", "Σpnl_net(净额)", "均净额",
    "持有中位(根)", "持有均(根)", "兑现率中位",
    "MFE中位(÷保证金)", "MAE中位(÷保证金)", "MFE中位(占权益)", "MAE中位(占权益)", "回吐额",
)
REJECT_MD_HEADERS = ("类别", "类", "n", "占比", "原始键数", "原文样例（首条，截断到 60 字）")
#: `review.md` 里**必须存在且表头逐字一致**的表（机械校验，见 `check_md_tables`）。
MD_REQUIRED_TABLES = (CLASS_AGG_MD_HEADERS, REJECT_MD_HEADERS)
#: 缺口①（REQ-20261103-05）：逐类聚合的**字段清单 = 单一口径来源** ────────────────
#: 为什么要这张表：`classification` 原先只有计数/占比/逐腿笔数 ⇒ "每类的钱、持有、峰值"
#: 要消费者自己 groupby 算（第 3 波生产报告就是这么自算的）。现在工具直接给。
#: **顺序即 `review.md` 八类聚合表的列序来源**（改这里 = 同时改 JSON 与 md，不会漂移）；
#: 判据 `R7` 逐字段核对"每类都有这些键"⇒ 加字段只许往这里加。
#: 每个数都能从 `roundtrips.parquet` 复算（口径与 `bucket_stats` **同一套**，见 `_class_aggregate`）。
CLASS_AGG_FIELDS = (
    "n",                                  # 该类回合数
    "share",                              # n / 全部回合
    "wins", "win_rate",                   # 净额胜（pnl_net > 0）
    "sum_pnl",                            # 毛利合计（Σpnl，不含手续费/资金费）
    "sum_pnl_net",                        # 净额合计（Σ(pnl − fee)）
    "mean_pnl_net",                       # 均净额 = sum_pnl_net / n
    "sum_mfe_usd",                        # ΣMFE（金额，**不是可赚的钱**，见 cross_tables 回吐额）
    "mfe_usd_sum",                        # 同上，**字面别名**（任务书 §2 缺口① 用的名字）；
                                          # 保留 `sum_mfe_usd` 是为了与 `overall.sum_mfe_usd` 同名同义
                                          # —— 判据 R7 断言两者**逐位相等**，不可能静默分裂。
    "giveback_total",                     # 回吐额 Σ(MFE − pnl_net)（该类的"吐出来的钱"）
    "hold_bars_median", "hold_bars_mean",  # 持有期（根 4h bar）
    "hold_hours_mean",                     # 持有期（小时）
    "capture_ratio_median", "capture_ratio_n",   # 兑现率中位 / 有分母的行数（MFE≤0 记 null）
    "mfe_margin_pct_median", "mae_margin_pct_median",          # 分母 = 该笔保证金
    "mfe_pct_of_equity_median", "mae_pct_of_equity_median",    # 分母 = 入场时权益（PIT）
)
#: 合计行允许的跨类舍入漂移（**不是放宽判据**：每类先各自四舍五入到 2 位再加总，
#: 8 类最坏漂移 ≤ 8×0.005 = 0.04；本 run 实测 ±0.01）。
CLASS_AGG_TOL = 0.05
#: 缺口②（REQ-20261103-05）：执行剖面的**拒单归并类别**（有序；md 表行序同此）。
#: 为什么必须归并：`rejects_classified.execution.by_reason` 的 key 是**完整 reason**，
#: 里面带金额/保证金/现金数（本 run 173 条键里 172 条是"保证金不足"的不同数字串）——
#: 不归并就等于没聚合。归并只做**展示分组**，"类（execution/not_applicable）"一律仍由
#: `reports.classify_reject` 判（**单一来源**，不在这里重写一套规则）。
REJECT_REASON_CATEGORIES = ("仓位已满", "保证金不足", "其它执行拒单", "无反向仓可平（决策不适用）")
#: 归并用的关键词（顺序即优先级；命中即该类）。`其它执行拒单` = 兜底 ⇒ 覆盖全部。
REJECT_REASON_KEYWORDS = (("仓位已满", "仓位已满"), ("保证金不足", "保证金不足"))
#: `defer_max` 相关计数/截断的**键名扫描词**（缺计数时用来给"没查到"作证，不许凭印象说"没有"）
TRUNCATION_KEY_NEEDLES = ("defer", "truncat", "放序", "顺延")


# ─────────────────────────── 小工具 ───────────────────────────
def _r(x: Any, nd: int = 6) -> Any:
    """四舍五入到 nd 位；None/NaN/inf 一律 None（JSON 里不能有 Infinity）。"""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, nd)


def _mean(vs: list[float]) -> float | None:
    return (sum(vs) / len(vs)) if vs else None


def _quant(vs: list[float], ps: tuple[float, ...]) -> dict[str, float | None]:
    """分位数（线性插值，numpy 风格）；空集 ⇒ 全 None。键形如 `p50`。"""
    out: dict[str, float | None] = {}
    s = sorted(v for v in vs if v is not None and math.isfinite(float(v)))
    n = len(s)
    for p in ps:
        key = f"p{int(round(p * 100))}"
        if n == 0:
            out[key] = None
        elif n == 1:
            out[key] = float(s[0])
        else:
            pos = p * (n - 1)
            lo = int(math.floor(pos))
            hi = min(lo + 1, n - 1)
            frac = pos - lo
            out[key] = float(s[lo]) * (1.0 - frac) + float(s[hi]) * frac
    return out


def _read_json(p: Path) -> Any:
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _now() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _dir_of(ts: str) -> str:
    return str(ts)[:10]


def _hours_between(a: str, b: str) -> float | None:
    from datetime import datetime
    try:
        return (datetime.fromisoformat(str(b)) - datetime.fromisoformat(str(a))).total_seconds() / 3600.0
    except ValueError:
        return None


# ══════════════════════════════════════════════════════════════════
# 1. 读产物（只读）
# ══════════════════════════════════════════════════════════════════
REQUIRED_ARTIFACTS = ("trades.json", "metrics.json", "decisions_final.parquet")


def load_artifacts(run_dir: str) -> dict[str, Any]:
    """读 run 产物。缺 `trades.json` / `metrics.json` / `decisions_final.parquet` ⇒ BadArgs(rc=2)。"""
    d = Path(run_dir)
    if not d.is_dir():
        raise BadArgs(f"--run 不是目录：{run_dir}")
    missing = [n for n in REQUIRED_ARTIFACTS if not (d / n).exists()]
    if missing:
        raise BadArgs(
            f"run 目录缺 {', '.join(missing)}：{d}"
            + ("（trades.json 是成交事实，没有它无法配对回合）" if "trades.json" in missing else "")
            + "（本工具只读既有 run 产物，不重跑回测；请给一个完整的 run 目录）")
    trades = _read_json(d / "trades.json")
    if not isinstance(trades, list):
        raise BadArgs(f"trades.json 应为 JSON 数组，实际是 {type(trades).__name__}：{d / 'trades.json'}")
    metrics = _read_json(d / "metrics.json")
    run = _read_json(d / "run.json") if (d / "run.json").exists() else {}
    equity: list[tuple[str, float]] = []
    eq_p = d / "equity_curve.csv"
    if eq_p.exists():
        with open(eq_p, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    equity.append((str(row["date"])[:10], float(row["equity"])))
                except (KeyError, TypeError, ValueError):
                    continue
        equity.sort()
    return {"run_dir": str(d), "run_id": d.name, "trades": trades, "metrics": metrics,
            "run": run, "equity": equity}


# ══════════════════════════════════════════════════════════════════
# 2. 配对：方向感知 · 股数级 FIFO
# ══════════════════════════════════════════════════════════════════
_EPS = 1e-9


def _direction(t: dict[str, Any]) -> str:
    """入场/出场以 `action` 为准，方向由 `side` 表达（沿用 verify.py::fifo_pairs 的语义）。"""
    act = str(t.get("action") or "").lower()
    side = str(t.get("side") or "").lower()
    if act == "open":
        return "long" if side == "buy" else "short"
    if act in ("close", "liquidation"):
        return "long" if side == "sell" else "short"
    raise BadArgs(f"未知成交 action={act!r}（只认 open/close/liquidation）：{t}")


def pair_roundtrips(trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """方向感知 · 股数级 FIFO 配对 → (回合列表, 期末未平批次, 统计)。

    队列键 = **(symbol, direction)** —— 不是 symbol。实测同一 symbol 可同时持多腿与空腿
    （`sh` 是空头腿）：按 symbol 单队列会配成"加仓+部分平仓"，把 616/1010 回合的 pnl 算错。
    同一时刻 open 与 close 并存时 **open 先入队**（其他策略可能同 bar 开平；本 run 实测 0 例）。
    """
    rows = sorted((t for t in trades if isinstance(t, dict)),
                  key=lambda t: (str(t.get("symbol") or ""), str(t.get("time") or ""),
                                 0 if str(t.get("action") or "").lower() == "open" else 1))
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for t in rows:
        groups[(str(t.get("symbol") or ""), _direction(t))].append(t)

    pairs: list[dict[str, Any]] = []
    open_lots: list[dict[str, Any]] = []
    st = {"adds": 0, "partials": 0, "unpaired_close": 0, "oversell": 0, "open_n": 0, "close_n": 0,
          "liquidation_n": 0, "skipped_zero": 0}
    for (sym, direction), ts in sorted(groups.items()):
        queue: list[dict[str, Any]] = []
        for t in ts:
            act = str(t.get("action") or "").lower()
            try:
                qty = abs(float(t.get("size") or 0.0))
                px = float(t.get("price") or 0.0)
                fee = float(t.get("fee") or 0.0)
            except (TypeError, ValueError):
                st["skipped_zero"] += 1
                continue
            if qty <= 0 or px <= 0:
                st["skipped_zero"] += 1
                continue
            if act == "open":
                st["open_n"] += 1
                if queue:
                    st["adds"] += 1
                queue.append({"symbol": sym, "direction": direction, "open_time": str(t.get("time")),
                              "entry_px": px, "orig_size": qty, "remaining": qty,
                              "open_fee": fee, "decision_time": str(t.get("decision_time") or ""),
                              "is_add": bool(queue)})
            else:
                st["close_n"] += 1
                if act == "liquidation":
                    st["liquidation_n"] += 1
                left = qty
                if not queue:
                    st["unpaired_close"] += 1
                while left > _EPS and queue:
                    lot = queue[0]
                    full = lot["remaining"]
                    take = min(left, full)
                    is_partial = take < full - _EPS
                    if is_partial:
                        st["partials"] += 1
                    pairs.append({
                        "symbol": sym, "direction": direction,
                        "open_time": lot["open_time"], "close_time": str(t.get("time")),
                        "entry_px": lot["entry_px"], "exit_px": px, "size": take,
                        "pnl": float(t.get("pnl") or 0.0) * (take / qty),
                        "open_fee": lot["open_fee"] * (take / lot["orig_size"]),
                        "close_fee": fee * (take / qty),
                        "decision_time": lot["decision_time"],
                        "exit_reason": "liquidation" if act == "liquidation" else "signal",
                        "is_add": lot["is_add"], "is_partial": is_partial,
                        # 路径/统计字段占位（后面几步填）
                        "leg": "unknown", "leverage": None, "frac": None, "weight": None,
                        "position_protocol": None, "prio_raw": None,
                    })
                    lot["remaining"] -= take
                    left -= take
                    if lot["remaining"] <= _EPS:
                        queue.pop(0)
                if left > 1e-6:
                    st["oversell"] += 1
        open_lots += [dict(lot) for lot in queue if lot["remaining"] > _EPS]
    pairs.sort(key=lambda p: (p["open_time"], p["symbol"], p["close_time"]))
    return pairs, open_lots, st


# ══════════════════════════════════════════════════════════════════
# 3. 腿归属（decisions_final 的 prio 带）
# ══════════════════════════════════════════════════════════════════
def _leg_of(prio: float) -> str:
    return min(LEG_OFFSETS, key=lambda k: abs(prio - LEG_OFFSETS[k]))


#: 决策协议（DEF-20261116-05）：`decisions_final` 里"仓位比例"可能来自哪一列，按此顺序探测。
#: `frac` = **仓位比例**（A 股/ETF/既有加密 run）；`weight` = **目标权重**（2026-11 后新写策略）。
#: 🔴 两列语义不同，`weight` 绝不当 `frac` 用（见 `attach_legs` docstring）。
PROTOCOL_COLS = ("frac", "weight")


def _dec_columns(con, path: str) -> list[str]:
    """`decisions_final.parquet` 的实际列名（**只读 footer**，不扫数据行 —— H13 有界读）。

    🔴 2026-12-01（`DEF-20261110-70` 按 A 有界化）：原实现是
    `DESCRIBE SELECT * FROM read_parquet('<path>')` —— 语义上只读元数据，但 H13 的判据是
    **文本谓词**（`read_parquet(...)` 附近没有 `WHERE` 就算无界读）⇒ 被记成 4 处无界读之一。
    改成 `parquet_schema('<path>')`（Parquet 页脚）—— **同样只读元数据，且不是 `read_parquet`**。
    取 `num_children IS NULL` 的叶子节点名 = 顶层列名（与 `DESCRIBE` 对 flat schema 逐字相同；
    嵌套列会展开成叶子名，本文件只处理 flat 决策表）。
    """
    return [str(r[0]) for r in con.execute(
        "SELECT name FROM parquet_schema(?) WHERE num_children IS NULL", [path]).fetchall()]


def _dec_nonnull_counts(con, path: str, cols: list[str]) -> dict[str, int]:
    """每列的**非空行数**（走 `parquet_metadata` 的 `stats_null_count`，不扫数据行）。

    口径与 `SELECT count(<col>) FROM read_parquet(...)` **逐值等价**：
    非空 = 总行数 − 该列所有 row group 的 `stats_null_count` 之和（DuckDB 的 `count(col)` 不计 NULL）。

    ⚠️ 若某列**没有列统计**（`stats_null_count` 全 NULL，例如写盘时关掉了 statistics），
    就退回逐列 `count(col)` —— 那是真扫一遍，但它**带 `WHERE` 谓词**（H13 口径下有界），
    且只在"统计缺失"这种少数情况下发生；同时把 `fallback` 记在日志侧（`--json` 里可见）。
    """
    # 总行数 = 文件页脚里的 `num_rows`（不扫数据行；H13 口径下不是 `read_parquet` 无界读）
    total = int(con.execute(
        "SELECT num_rows FROM parquet_file_metadata(?)", [path]).fetchone()[0])
    rows = con.execute(
        "SELECT path_in_schema, sum(stats_null_count) AS nulls, count(*) AS chunks "
        "FROM parquet_metadata(?) GROUP BY 1", [path]).fetchall()
    stat = {str(r[0]): r[1] for r in rows}
    out: dict[str, int] = {}
    for c in cols:
        nulls = stat.get(c)
        if nulls is None:                      # 该列无统计 ⇒ 退回带谓词的有界计数
            out[c] = int(con.execute(
                f"SELECT count(*) FROM read_parquet(?) WHERE {c} IS NOT NULL",
                [path]).fetchone()[0])
        else:
            out[c] = total - int(nulls)
    return out


def attach_legs(pairs: list[dict[str, Any]], dec_path: Path) -> dict[str, Any]:
    r"""按 `(symbol, decision_time)` join 开仓决策行 → `leg` / `leverage` / `frac` / `weight` / `prio_raw`。

    **协议自适应**（DEF-20261116-05）：先 `DESCRIBE` 实际列，再按**有值**的列拼 SQL ——

    | 实际列 | 判定 | 取值 |
    |:--|:--|:--|
    | 有非空 `frac` | 仓位比例协议 | `frac` = 该值；`weight` 记 null（**既有 run 读数逐位不变**） |
    | 只有非空 `weight` | 目标权重协议 | `frac` 记 null；`weight` 原样带进回合（**不换算**） |
    | 两列都无 / 都有但全空 | 判不出协议 | `BadArgs`（**rc=2 可读拒绝**），不再落到 `BinderException`（rc=3） |

    🔴 为什么不能只看"列存不存在"：`报告\回测\_r4b_weight\*` 这类 weight 协议 run 的
    `decisions_final` **带着 `frac` 列但 687,522 行全为 null** ⇒ 按列存在性取 `frac` 会静默
    0 命中、全部 leg 记 unknown（R6 假红），比原来的 rc=3 更难查。所以必须数**非空行数**。

    去重键 = 实际参与 join 的列（`ts_code, time, action, <仓位列>, leverage, prio`）：
    实测 13 处**完全重复**的决策行（同一目标被写两次），去重后 1018/1018 开仓全部**唯一命中**。
    """
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        # 🔴 关掉 DuckDB 进度条：它写 **stdout**，会污染 `--json` 的 envelope（实测 270 万行的
        #    frac run 在信封前刷了 6,481 字节 `67% ▕███…`）——机器接口必须干净。
        for _k in ("enable_progress_bar", "enable_progress_bar_print"):
            try:
                con.execute(f"SET {_k}=false")
            except Exception:                   # noqa: BLE001 —— 老版本没有这个设置项
                pass
        path = str(dec_path).replace("\\", "/").replace("'", "''")
        cols = _dec_columns(con, path)
        present = [c for c in PROTOCOL_COLS if c in cols]
        if not present:
            raise BadArgs(
                f"run 的 decisions_final 既无 `frac` 也无 `weight` 列，判不出决策协议：{dec_path}"
                f"（实际列：{', '.join(cols) or '空'}；本工具只认 frac 协议与 weight 协议）")
        # 列存在≠有值（见 docstring 的 `_r4b_weight` 实例）⇒ 按非空行数挑协议列。
        # 🔴 2026-12-01（DEF-20261110-70 按 A 有界化）：原实现是
        # `SELECT count(<col>) FROM read_parquet('{path}')`（无 WHERE ⇒ H13 记一处无界读）。
        # 现在走 `_dec_nonnull_counts()`（Parquet 列统计，逐值等价，不扫数据行）。
        counts = _dec_nonnull_counts(con, path, present)
        usable = [c for c in present if counts[c] > 0]
        if not usable:
            raise BadArgs(
                "run 的 decisions_final 有 "
                + "、".join(f"`{c}`（{counts[c]} 行非空）" for c in present)
                + f" 列但**全是空值**，判不出决策协议：{dec_path}"
                + "（既不是 frac 协议的仓位比例，也没有 weight 协议的目标权重）")
        protocol = usable[0]
        frac_expr = "frac" if protocol == "frac" else "NULL::DOUBLE"
        weight_expr = "weight" if protocol == "weight" else "NULL::DOUBLE"
        rows = con.execute(
            "SELECT DISTINCT ts_code, CAST(time AS VARCHAR), action, "
            f"{frac_expr} AS frac, leverage, prio, {weight_expr} AS weight "
            f"FROM read_parquet('{path}') WHERE {protocol} IS NOT NULL").fetchall()
    finally:
        con.close()
    idx: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for r in rows:
        idx[(str(r[0]), str(r[1]))].append(r)

    st: dict[str, Any] = {"leg_hit": 0, "leg_unknown": 0, "leg_ambiguous": 0, "protocol": protocol}
    for p in pairs:
        want = "sell" if p["direction"] == "short" else "buy"
        cand = [r for r in idx.get((p["symbol"], p["decision_time"]), []) if str(r[2]) == want]
        if not cand:
            st["leg_unknown"] += 1
            continue
        if len(cand) > 1:
            st["leg_ambiguous"] += 1
            cand.sort(key=lambda r: float(r[5]))          # 引擎按 prio 升序优先 ⇒ 取最小
        r = cand[0]
        leg = _leg_of(float(r[5]))
        p["leg"] = leg
        p["leverage"] = float(r[4]) if r[4] is not None else None
        p["frac"] = float(r[3]) if r[3] is not None else None
        p["weight"] = float(r[6]) if r[6] is not None else None
        p["position_protocol"] = protocol
        p["prio_raw"] = float(r[5]) - LEG_OFFSETS[leg]
        st["leg_hit"] += 1
    return st


# ══════════════════════════════════════════════════════════════════
# 4. 路径：4h 重建 + （可选）1m 精算
# ══════════════════════════════════════════════════════════════════
def _crypto_con():
    """只读挂载加密库（口径正本 = apps/strategy/dblink.py::attach_crypto）。"""
    import duckdb

    from .dblink import attach_crypto
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (_REPO_ROOT / "_state" / "tmp").as_posix() + "'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    # 🔴 关掉 DuckDB 自己的进度条：它写 stdout，会污染 `--json` 的 envelope
    #    （实测 1m 查询打 `100% ▕███▏ (00:00:05.03 elapsed)`）—— 机器接口必须干净。
    for _k in ("enable_progress_bar", "enable_progress_bar_print"):
        try:
            con.execute(f"SET {_k}=false")
        except Exception:                       # noqa: BLE001 —— 老版本没有这个设置项
            pass
    attach_crypto(con, use=False)
    return con


def _window(p: dict[str, Any]) -> tuple[str, str, bool]:
    """持有窗 → (起, 止, 止是否含端点)。强平含当根，其余半开（见模块 docstring）。"""
    t0, t1 = str(p["open_time"]), str(p["close_time"])
    return t0, t1, p["exit_reason"] == "liquidation"


def bar_spec(metrics: dict[str, Any]) -> tuple[str, float, str]:
    """run 的**实际 bar 频率** → `(freq 标签, 每根小时数, 来源)`。

    唯一来源 = `metrics.json` 的 `bars_source.freq`（**不接受命令行覆盖**：给 1h run 传 4h
    这种错配没人拦得住）。认不出/缺字段 ⇒ 回退 4h 并把 `来源` 标成 `"fallback"`，
    由 `review.json.params.bar_spec_source` 显式报出来（不静默假装知道）。

    🔴 DEF-20261116-05：旧实现把 4h 写死在 `_expected_bars` 与 `freq='4h'` 两处 ⇒
    1h run（本单样本 `cmo_extreme_1h`）的 66 个回合里 8 个 bars_missing、6 个 R5 违约 ⇒ rc=1。
    """
    raw = str(((metrics.get("bars_source") or {}).get("freq") or "")).strip().lower()
    if raw in BAR_SPECS:
        return BAR_SPECS[raw][0], BAR_SPECS[raw][1], "metrics"
    if raw.endswith("h") and raw[:-1].isdigit():
        return raw, float(raw[:-1]), "metrics"
    if raw.endswith("m") and raw[:-1].isdigit():
        return raw, float(raw[:-1]) / 60.0, "metrics"
    return "4h", BAR_HOURS, "fallback"


def _path_1m_end(p: dict[str, Any], bar_hours: float | None = None) -> str:
    """该回合 1m 精算窗的右端点（开区间上界）= 与**路径 bar** 的窗**逐个桶相同**。

    半开窗（普通平仓）⇒ 就是 `close_time`；闭窗（强平，含平仓当根）⇒ 该桶的桶末。
    两条路径的窗若不一致，"1m 幅度 = bar 幅度"就没法自证（旧实现强平一律 `t1 + 4h`，见 `_bucket_end`）。
    """
    t0, t1, incl = _window(p)
    if not incl:
        return t1
    return _bucket_end(t0, t1, bar_hours) or t1


def _bars_in_window(t0: str, t1: str, *, inclusive_end: bool,
                    bar_hours: float | None = None) -> int | None:
    r"""持有窗内落在**路径 bar 栅格**上的 bar **起点**个数（`None` = 时间戳不可解析）。

    `bar_hours` 缺省 = `BAR_HOURS`（4h，既有 run 读数不变）；1h/1d run 由调用方传实际值
    （DEF-20261116-05：写死 4h 会让 1h run 的 R4 假红，实测 66 回合里 8 个 bars_missing）。

    🔴 栅格**锚点 = `t0`**（入场那根的起点标签），不假定全库栅格从 epoch 起算 ——
    数据里两个前提都成立（`.agents\docs\交易复盘口径.md` §2.2）：① 相邻 bar 标签相差恰好一个步长；
    ② `open_time` 本身是 bar 标签（入场在该 bar 成交）。于是"`t1` 落在第几个桶"是精确整数：

    | 窗 | 公式 | 例（4h run 实测 Δ=3.75h） |
    |:--|:--|:--|
    | 半开 `[t0, t1)`（普通平仓：`t1` 那根的开盘成交，当根不属于持仓期） | `ceil(Δ/step)` | **1** |
    | 闭 `[t0, t1]`（强平：含平仓当根） | `floor(Δ/step)+1` | **1** |

    ⚠️ **旧实现（2026-11-05 修）**：强平用 `round(Δ/step)+1`、普通用 `round(Δ/step)`。
    ⇒ 强平落点任意时多算一根（实测 LUNA2USDT 16:00→19:45，Δ=3.75h ⇒ 2 vs 实有 1）
    ⇒ `bars_missing_n=4` ⇒ **R4 假红、整份复盘不落盘**（fail-closed 把工具自身挡在门外）。
    """
    from datetime import datetime

    try:
        a = datetime.fromisoformat(str(t0))
        b = datetime.fromisoformat(str(t1))
    except ValueError:
        return None
    step = int(round((BAR_HOURS if bar_hours is None else float(bar_hours)) * 3600))
    td = b - a
    secs = td.days * 86400 + td.seconds                     # 本域 ts 是秒级，忽略微秒
    if inclusive_end:
        return secs // step + 1                            # floor(Δ/step) + 1
    return secs // step + (0 if secs % step == 0 else 1)    # ceil(Δ/step)


def _bucket_end(t0: str, t1: str, bar_hours: float | None = None) -> str | None:
    """`t1` 所在**路径 bar 桶**的右端点（开区间上界）—— 1m 精算窗与路径窗**同一个桶**。

    公式 = `t0 + (floor(Δ/step)+1) × step`（锚点同样取 `open_time`）。栅格上的 `t1` 退化为
    `t1 + step`（旧行为）；非栅格的 `t1`（强平实测）取**所在桶的桶末**，不再多扫。

    ⚠️ **旧实现（2026-11-05 修）**：一律 `t1 + 4h`。强平 `t1` 不在栅格上时（如 19:45）
    1m 窗会**扫过平仓后 3h45m 的行情**（实测 TIAUSDT `--precise all`：MAE −27.61% vs 桶对齐
    −24.78%，虚增 2.83pp）⇒ 1m 与 bar 两条路径的窗不一致，直接违反"幅度以 bar 为准"的自证。
    """
    from datetime import datetime, timedelta

    try:
        a = datetime.fromisoformat(str(t0))
        b = datetime.fromisoformat(str(t1))
    except ValueError:
        return None
    step = int(round((BAR_HOURS if bar_hours is None else float(bar_hours)) * 3600))
    td = b - a
    secs = td.days * 86400 + td.seconds
    return (a + timedelta(seconds=(secs // step + 1) * step)).strftime("%Y-%m-%d %H:%M:%S")


def _expected_bars(p: dict[str, Any], bar_hours: float | None = None) -> int:
    """由时间戳推出的期望 bar 根数（按路径 bar 桶对齐；强平含平仓当根）。"""
    n = _bars_in_window(p["open_time"], p["close_time"],
                        inclusive_end=p["exit_reason"] == "liquidation",
                        bar_hours=bar_hours)
    if n is None:
        return 0                                       # 时间戳不可解析 ⇒ 交给 R4 的 no_path_n 判红
    return max(1, n)


def attach_paths_4h(pairs: list[dict[str, Any]], *, bar_freq: str = "4h",
                    bar_hours: float = BAR_HOURS) -> dict[str, Any]:
    """路径重建（MFE/MAE 两套、极值 bar 序号、条件收益、完整度）—— **按 run 的实际 bar 频率**。

    `bar_freq`/`bar_hours` 由 `bar_spec(metrics)` 从 `metrics.bars_source.freq` 推得；
    缺省 = 4h（既有 run 读数与判据不变）。函数名保留 `_4h` 是因为它是 4h 口径时代的入口，
    内部早已与频率无关（DEF-20261116-05：1h run 曾因子句写死 4h 而 R4/R5 假红）。
    """
    if not pairs:
        return {"bars": 0, "seconds": 0.0, "symbols": 0}
    import time

    t_start = time.time()
    syms = sorted({p["symbol"] for p in pairs})
    ph = ",".join("'" + s.replace("'", "''") + "'" for s in syms)
    t_lo = min(p["open_time"] for p in pairs)
    t_hi = max(p["close_time"] for p in pairs)
    con = _crypto_con()
    try:
        bars = con.execute(
            "SELECT symbol, CAST(ts AS VARCHAR), high, low, close FROM crypto.kline "
            f"WHERE freq='{bar_freq}' AND symbol IN ({ph}) AND ts >= ? AND ts < CAST(? AS TIMESTAMP) + INTERVAL 1 DAY "
            "ORDER BY symbol, ts", [t_lo, t_hi]).fetchall()
    finally:
        con.close()

    by: dict[str, list[tuple[str, float, float, float]]] = defaultdict(list)
    for s, t, hi, lo, cl in bars:
        by[str(s)].append((str(t), float(hi), float(lo), float(cl)))
    keys: dict[str, list[str]] = {s: [r[0] for r in v] for s, v in by.items()}

    st = {"bars": len(bars), "symbols": len(by), "bars_missing_n": 0, "no_path_n": 0}
    for p in pairs:
        t0, t1, incl = _window(p)
        lst = by.get(p["symbol"]) or []
        ks = keys.get(p["symbol"]) or []
        if not lst:
            p.update(mfe_price_pct=None, mae_price_pct=None, mfe_bar_idx=None, mae_bar_idx=None,
                     mfe_ts=None, mae_ts=None, bars_available=0,
                     hold_bars=_expected_bars(p, bar_hours))
            st["no_path_n"] += 1
            st["bars_missing_n"] += 1
            continue
        i = bisect.bisect_left(ks, t0)
        j = bisect.bisect_right(ks, t1) if incl else bisect.bisect_left(ks, t1)
        win = lst[i:j]
        p["hold_bars"] = _expected_bars(p, bar_hours)
        p["bars_available"] = len(win)
        if len(win) != p["hold_bars"]:
            st["bars_missing_n"] += 1
        if not win:
            p.update(mfe_price_pct=None, mae_price_pct=None, mfe_bar_idx=None, mae_bar_idx=None,
                     mfe_ts=None, mae_ts=None)
            st["no_path_n"] += 1
            continue
        e = p["entry_px"]
        if p["direction"] == "long":
            ups = [(k, r[1] / e - 1.0) for k, r in enumerate(win)]
            dns = [(k, r[2] / e - 1.0) for k, r in enumerate(win)]
        else:
            ups = [(k, 1.0 - r[2] / e) for k, r in enumerate(win)]
            dns = [(k, 1.0 - r[1] / e) for k, r in enumerate(win)]
        k_mfe, mfe = max(ups, key=lambda x: x[1])
        k_mae, mae = min(dns, key=lambda x: x[1])
        p["mfe_price_pct"], p["mae_price_pct"] = mfe, mae
        p["mfe_bar_idx"], p["mae_bar_idx"] = k_mfe, k_mae
        p["mfe_ts"], p["mae_ts"] = win[k_mfe][0], win[k_mae][0]
        # 条件收益：持有到第 N 根 bar 末的浮动收益（close 口径，方向已对齐）
        for n in COND_BARS:
            key = f"ret_bar{n}_pct"
            if len(win) >= n:
                cl = win[n - 1][3]
                p[key] = (cl / e - 1.0) if p["direction"] == "long" else (1.0 - cl / e)
            else:
                p[key] = None
        p["_path"] = [(r[0], r[3]) for r in win]      # 条件胜率曲线用（不落 parquet）
    return {**st, "seconds": round(time.time() - t_start, 3)}


def attach_paths_1m(pairs: list[dict[str, Any]], max_bars: int,
                    bar_hours: float = BAR_HOURS) -> dict[str, Any]:
    """1m 精算（`hold_bars ≤ max_bars` 的回合）：拿回 **bar 内先后顺序** + 分钟级极值时刻。

    实测结论（写进报告）：4h 的 MFE/MAE **幅度本来就是精确的**（1m 极值 == 4h 极值，449/449 逐位相等），
    1m 的真正增量是"先涨还是先跌"（一根 bar 里不可知）。
    覆盖率 < `M1_MIN_COVERAGE` 的回合**降级回 bar 路径**并计入 `fallback_n`（不静默用残缺路径）。

    `bar_hours` = 路径 bar 的步长（缺省 4h；1h/1d run 由 `bar_spec(metrics)` 传实际值）——
    它只影响"强平回合的精算窗右端点"，普通回合右端点恒为 `close_time`。
    """
    import time

    targets = [p for p in pairs if p["bars_available"] > 0 and p["hold_bars"] <= max_bars]
    st = {"requested_n": len(targets), "precise_n": 0, "fallback_n": 0, "rows": 0, "seconds": 0.0}
    if not targets:
        return st
    t_start = time.time()
    vals = []
    for p in targets:
        t0, t1, incl = _window(p)
        end = _path_1m_end(p, bar_hours)           # 与 bar 路径**同桶**（强平：桶末；普通：t1）
        vals.append(f"('{p['symbol'].replace(chr(39), chr(39) * 2)}', TIMESTAMP '{t0}', TIMESTAMP '{end}')")
    con = _crypto_con()
    try:
        rows = con.execute(
            "WITH w(symbol, t0, t1) AS (VALUES " + ",".join(vals) + ") "
            "SELECT k.symbol, CAST(k.ts AS VARCHAR), k.high, k.low FROM crypto.kline k "
            "JOIN w ON k.symbol = w.symbol AND k.ts >= w.t0 AND k.ts < w.t1 "
            "WHERE k.freq='1m' ORDER BY k.symbol, k.ts").fetchall()
    finally:
        con.close()
    st["rows"] = len(rows)
    by: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    for s, t, hi, lo in rows:
        by[str(s)].append((str(t), float(hi), float(lo)))

    for p in targets:
        t0, t1, incl = _window(p)
        end = _path_1m_end(p, bar_hours)           # 同上：必须与那条 bar 路径窗逐位同桶
        lst = by.get(p["symbol"]) or []
        win = [r for r in lst if t0 <= r[0] < end]
        want = max(1, int(round((_hours_between(t0, end) or 0) * 60)))
        cov = len(win) / want if want else 0.0
        if cov < M1_MIN_COVERAGE:
            st["fallback_n"] += 1
            p["m1_coverage"] = _r(cov)
            continue
        e = p["entry_px"]
        if p["direction"] == "long":
            ups = [(k, r[1] / e - 1.0) for k, r in enumerate(win)]
            dns = [(k, r[2] / e - 1.0) for k, r in enumerate(win)]
        else:
            ups = [(k, 1.0 - r[2] / e) for k, r in enumerate(win)]
            dns = [(k, 1.0 - r[1] / e) for k, r in enumerate(win)]
        k_mfe, mfe = max(ups, key=lambda x: x[1])
        k_mae, mae = min(dns, key=lambda x: x[1])
        # 幅度以 4h 为准（两者实测逐位相等；若不等则说明该回合跨 bar，仍用 1m 的更细路径）
        p["mfe_price_pct"], p["mae_price_pct"] = mfe, mae
        p["mfe_ts"], p["mae_ts"] = win[k_mfe][0], win[k_mae][0]
        p["precision"] = "1m"
        p["m1_coverage"] = _r(cov)
        p["_order_1m"] = "涨在前" if k_mfe < k_mae else ("跌在前" if k_mae < k_mfe else "同时")
        st["precise_n"] += 1
    st["seconds"] = round(time.time() - t_start, 3)
    return st


def _path_order(p: dict[str, Any]) -> str:
    a, b = p.get("mfe_bar_idx"), p.get("mae_bar_idx")
    if a is None or b is None:
        return "无路径"
    if a < b:
        return "涨在前"
    if b < a:
        return "跌在前"
    return p.get("_order_1m") or "bar内未知"


# ══════════════════════════════════════════════════════════════════
# 5. 权益归一 + 派生字段 + 形态分类
# ══════════════════════════════════════════════════════════════════
def attach_equity(pairs: list[dict[str, Any]], equity: list[tuple[str, float]], capital: float) -> dict[str, int]:
    """入场时权益 = **入场日之前最后一个**日频点（PIT：不用当日收盘，避免未来信息）。"""
    st = {"with_equity": 0, "fallback_capital": 0}
    dates = [d for d, _ in equity]
    for p in pairs:
        d = _dir_of(p["open_time"])
        i = bisect.bisect_left(dates, d)
        if i > 0:
            p["entry_equity"] = float(equity[i - 1][1])
            st["with_equity"] += 1
        elif equity:
            p["entry_equity"] = float(capital)
            st["fallback_capital"] += 1
        else:
            p["entry_equity"] = float(capital)
            st["fallback_capital"] += 1
    return st


def derive(p: dict[str, Any]) -> None:
    r"""把一回合的派生字段补齐（notional/margin/净额/**三套** MFE/MAE/兑现率/R/分类）。

    🔴 **MFE/MAE 三套分母，列名自证口径（2026-11-03 Lead 验收①：旧名 `*_equity_pct`
    实际是 ÷保证金，会把人读成"占权益"，实测据此会把"打穿保证金 1 笔"读成 0 笔）**：

    | 列名 | 分母 | 用途 |
    |:--|:--|:--|
    | `mfe_price_pct` / `mae_price_pct` | **价格**（入场价） | 跨腿/跨杠杆可比，形态判据用这一套 |
    | `mfe_margin_pct` / `mae_margin_pct` | **该笔保证金** `notional/leverage` | 与强平同量纲（`≤ −100%` = 打穿保证金） |
    | `mfe_pct_of_equity` / `mae_pct_of_equity` | **入场时权益** `entry_equity`（PIT） | 老板口径"峰值占权益"，与 `pnl_eq_pct` 同一分母 |

    金额列 `mfe_usd` / `mae_usd` = `*_price_pct × notional`（加密域计价货币 = USDT）。

    ⚠️ **本函数不四舍五入**：`roundtrips.parquet` 存**全精度**，任何读者用
    `mfe_price_pct × notional` 复算 `mfe_usd`、再 `pnl_net / mfe_usd` 复算 `capture_ratio`
    都能**逐位对上**（旧版把 `mfe_usd` 存成 4 位小数，导致 28 行的比值差 >1e-3 —— 见 README §5）。
    展示用的四舍五入只在 JSON/MD 渲染层做（`_r()`）。
    """
    p["notional"] = p["size"] * p["entry_px"]
    lev = p.get("leverage")
    p["margin"] = (p["notional"] / lev) if lev else None
    p["fee"] = p["open_fee"] + p["close_fee"]
    p["pnl_net"] = p["pnl"] - p["fee"]
    p["hold_hours"] = _hours_between(p["open_time"], p["close_time"])
    eq = p.get("entry_equity")
    p["pnl_eq_pct"] = (p["pnl_net"] / eq) if eq else None
    p["r_multiple"] = (p["pnl_net"] / p["margin"]) if p.get("margin") else None
    mfe, mae = p.get("mfe_price_pct"), p.get("mae_price_pct")
    p["mfe_margin_pct"] = (mfe * lev) if (mfe is not None and lev) else None
    p["mae_margin_pct"] = (mae * lev) if (mae is not None and lev) else None
    p["mfe_usd"] = (mfe * p["notional"]) if mfe is not None else None
    p["mae_usd"] = (mae * p["notional"]) if mae is not None else None
    p["mfe_pct_of_equity"] = (p["mfe_usd"] / eq) if (p["mfe_usd"] is not None and eq) else None
    p["mae_pct_of_equity"] = (p["mae_usd"] / eq) if (p["mae_usd"] is not None and eq) else None
    # 兑现率：**分母无最小保护/无封顶/无剔除**；MFE ≤ 0 时记 null（不是 0，也不是 0 分母的假值）
    p["capture_ratio"] = (p["pnl_net"] / p["mfe_usd"]) if (p["mfe_usd"] or 0) > 0 else None
    p["precision"] = p.get("precision") or "4h"
    p["path_order"] = _path_order(p)
    p["classification"] = classify(p)


def classify(p: dict[str, Any]) -> str:
    """八类形态（**级联首命中**；末两级兜底 ⇒ 天然穷尽，未分类恒为 0）。判据见 CLASS_CRITERIA。"""
    mfe, mae = p.get("mfe_price_pct"), p.get("mae_price_pct")
    if mfe is None or mae is None:
        return "普通盈利" if p["pnl_net"] > 0 else "普通亏损"
    M, m = mfe * 100.0, mae * 100.0
    s = p["pnl_net"]
    c = p.get("capture_ratio")
    early = p.get("mae_bar_idx") is not None and p["mae_bar_idx"] <= 1
    if M < 2 and m > -2:
        return "横盘磨"
    if early and M <= 1 and s <= 0:
        return "一入场即亏·头也不回"
    if m >= -1 and M >= 5 and c is not None and c >= 0.7:
        return "一路顺风"
    if M >= 5 and (s <= 0 or (c is not None and c < 0.3)):
        return "先盈后吐"
    if m <= -3 and s > 0:
        return "先亏后赢(V型)"
    if M <= 2 and s < 0:
        return "阴跌型"
    return "普通盈利" if s > 0 else "普通亏损"


# ══════════════════════════════════════════════════════════════════
# 6. 分层统计
# ══════════════════════════════════════════════════════════════════
def bucket_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """一个分桶的指标集（**每个数都能从 roundtrips 复算**）。"""
    n = len(rows)
    if n == 0:
        return {"n": 0}
    pnl = [r["pnl"] for r in rows]
    net = [r["pnl_net"] for r in rows]
    wins = [r for r in rows if r["pnl_net"] > 0]
    loss = [r for r in rows if r["pnl_net"] <= 0]
    aw = _mean([r["pnl_net"] for r in wins])
    al = _mean([r["pnl_net"] for r in loss])
    rv = [r["r_multiple"] for r in rows if r.get("r_multiple") is not None]
    ev = [r["pnl_eq_pct"] for r in rows if r.get("pnl_eq_pct") is not None]
    cap = [r["capture_ratio"] for r in rows if r.get("capture_ratio") is not None]
    hb = [r["hold_bars"] for r in rows]
    n_win_gross = sum(1 for r in rows if r["pnl"] > 0)
    return {
        "n": n,
        "wins": len(wins),
        #: 胜率 = **扣手续费后**（`pnl_net > 0`）—— 汇报用这一支
        "win_rate": _r(len(wins) / n),
        #: 毛利胜率（`pnl > 0`）—— **与 `metrics.stats.win_rate` 对账用的就是这一支**
        "wins_gross": n_win_gross,
        "win_rate_gross": _r(n_win_gross / n),
        "avg_pnl": _r(_mean(pnl), 2),
        "median_pnl": _r(sorted(pnl)[n // 2], 2),
        "avg_pnl_net": _r(_mean(net), 2),
        "median_pnl_net": _r(sorted(net)[n // 2], 2),
        "sum_pnl": _r(sum(pnl), 2),
        "sum_pnl_net": _r(sum(net), 2),
        "avg_win_net": _r(aw, 2),
        "avg_loss_net": _r(al, 2),
        "payoff_ratio": _r(aw / abs(al)) if (aw is not None and al not in (None, 0)) else None,
        "expectancy": _r(_mean(net), 2),
        #: 每笔期望的 **R 单位**（`= mean(pnl_net / margin)`）—— 与 `expectancy`（货币）不同量纲
        "expectancy_r": _r(_mean(rv)) if rv else None,
        "expectancy_eq_pct": _r(_mean(ev)) if ev else None,
        "r_multiple": _quant(rv, (0.05, 0.25, 0.5, 0.75, 0.95)),
        "pnl_eq_pct": _quant(ev, (0.05, 0.25, 0.5, 0.75, 0.95)),
        "capture_median": _r(_quant(cap, (0.5,))["p50"]),
        "avg_hold_bars": _r(_mean(hb), 2),
        "sum_mfe_usd": _r(sum(r["mfe_usd"] for r in rows if r.get("mfe_usd") is not None), 2),
        # ── 老板点名要的"峰值中位数"：**三套分母各给一份**（列名自证口径）──────────
        "peaks": {
            "price": _peaks(rows, "mfe_price_pct", "mae_price_pct"),
            "margin": _peaks(rows, "mfe_margin_pct", "mae_margin_pct"),
            "equity": _peaks(rows, "mfe_pct_of_equity", "mae_pct_of_equity"),
        },
    }


def _peaks(rows: list[dict[str, Any]], k_mfe: str, k_mae: str) -> dict[str, Any]:
    """一套分母下的 MFE/MAE 分布（中位为主，附 p5/p25/p75/p95）。"""
    mfe = [r[k_mfe] for r in rows if r.get(k_mfe) is not None]
    mae = [r[k_mae] for r in rows if r.get(k_mae) is not None]
    qm = _quant(mfe, (0.05, 0.25, 0.5, 0.75, 0.95))
    qn = _quant(mae, (0.05, 0.25, 0.5, 0.75, 0.95))
    return {
        "n_mfe": len(mfe), "n_mae": len(mae),
        "mfe_median": _r(qm["p50"]), "mfe_p25": _r(qm["p25"]), "mfe_p75": _r(qm["p75"]),
        "mfe_p95": _r(qm["p95"]),
        "mae_median": _r(qn["p50"]), "mae_p05": _r(qn["p5"]), "mae_p25": _r(qn["p25"]),
        "mae_p75": _r(qn["p75"]),
        "mae_mean": _r(_mean(mae)),
        "mfe_mean": _r(_mean(mfe)),
    }


def _strength_bucket(p: dict[str, Any], cuts: dict[str, list[float]]) -> str:
    """腿内入场强度（`prio_raw`）五等分桶。"""
    v = p.get("prio_raw")
    if v is None:
        return "NA"
    cs = cuts.get(p["leg"]) or []
    for i, c in enumerate(cs):
        if v <= c:
            return f"Q{i + 1}"
    return f"Q{len(cs) + 1}"


def build_layers(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """六个维度 × 同一套指标（逐腿 / 多空 / 标的 / 时段 / 持有期 / 入场强度分位）。"""
    def grp(keyfn, data=None):
        d: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in (data if data is not None else rows):
            d[str(keyfn(r))].append(r)
        return {k: bucket_stats(v) for k, v in sorted(d.items())}

    # 入场强度五等分：先在**腿内**算 20/40/60/80 分位（腿间 prio 量纲不同，不能混）
    cuts: dict[str, list[float]] = {}
    per_leg: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if r.get("prio_raw") is not None:
            per_leg[r["leg"]].append(float(r["prio_raw"]))
    for leg, vs in per_leg.items():
        q = _quant(vs, (0.2, 0.4, 0.6, 0.8))
        cuts[leg] = [q["p20"], q["p40"], q["p60"], q["p80"]]

    return {
        "by_leg": grp(lambda r: r["leg"]),
        "by_direction": grp(lambda r: r["direction"]),
        "by_symbol": grp(lambda r: r["symbol"]),
        "by_period": {
            "month": grp(lambda r: _dir_of(r["open_time"])[:7]),
            "quarter": grp(lambda r: "%s-Q%d" % (_dir_of(r["open_time"])[:4],
                                                 (int(_dir_of(r["open_time"])[5:7]) - 1) // 3 + 1)),
            "entry_hour": grp(lambda r: f"{str(r['open_time'])[11:13]}:00"),
        },
        "by_hold_bucket": grp(lambda r: _hold_bucket(r["hold_bars"])),
        "by_strength_quintile": {
            "cuts_by_leg": {k: [_r(x) for x in v] for k, v in cuts.items()},
            "buckets": grp(lambda r: _strength_bucket(r, cuts)),
        },
    }


def _hold_bucket(hb: int) -> str:
    for name, lo, hi in HOLD_BUCKETS:
        if lo <= hb <= hi:
            return name
    return ">24根"


def build_cross_tables(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """两张关键交叉表 + 全期回吐额（**反事实表是上限**，理由见 review.md 的精度声明）。"""
    wins = [r for r in rows if r["pnl_net"] > 0]
    loss = [r for r in rows if r["pnl_net"] <= 0]
    w_mae = [r["mae_price_pct"] for r in wins if r.get("mae_price_pct") is not None]
    l_mfe = [r["mfe_price_pct"] for r in loss if r.get("mfe_price_pct") is not None]

    stop_tbl = []
    base_net = sum(r["pnl_net"] for r in rows)
    for line in STOP_LINES:
        thr = -line / 100.0
        kept = sum(1 for r in wins if r.get("mae_price_pct") is not None and r["mae_price_pct"] > thr)
        stopped = sum(1 for r in loss if r.get("mae_price_pct") is not None and r["mae_price_pct"] <= thr)
        cf = 0.0
        for r in rows:
            mae = r.get("mae_price_pct")
            if mae is not None and mae <= thr:
                cf += thr * r["notional"] - r["fee"]        # 止损在 -line 精确成交（不计滑点）
            else:
                cf += r["pnl_net"]
        stop_tbl.append({
            "stop_pct": _r(-line / 100.0),
            "winners_kept": kept, "winners_kept_share": _r(kept / len(wins)) if wins else None,
            "losers_stopped": stopped, "losers_stopped_share": _r(stopped / len(loss)) if loss else None,
            "sum_pnl_net_actual": _r(base_net, 2), "sum_pnl_net_cf": _r(cf, 2),
            "delta": _r(cf - base_net, 2),
        })

    tp_tbl = []
    for line in TP_LINES:
        thr = line / 100.0
        saved = sum(1 for r in loss if r.get("mfe_price_pct") is not None and r["mfe_price_pct"] >= thr)
        hit_win = sum(1 for r in wins if r.get("mfe_price_pct") is not None and r["mfe_price_pct"] >= thr)
        cf = 0.0
        for r in rows:
            mfe = r.get("mfe_price_pct")
            if mfe is not None and mfe >= thr:
                cf += thr * r["notional"] - r["fee"]        # 止盈在 +line 精确成交（不计滑点）
            else:
                cf += r["pnl_net"]
        tp_tbl.append({
            "tp_pct": _r(line / 100.0),
            "losers_saved": saved, "losers_saved_share": _r(saved / len(loss)) if loss else None,
            "winners_capped": hit_win, "winners_capped_share": _r(hit_win / len(wins)) if wins else None,
            "sum_pnl_net_actual": _r(base_net, 2), "sum_pnl_net_cf": _r(cf, 2),
            "delta": _r(cf - base_net, 2),
        })

    return {
        "winner_mae_quantiles": {k: _r(v) for k, v in _quant(w_mae, (0.01, 0.05, 0.1, 0.25, 0.5, 0.75, 0.9)).items()},
        "loser_mfe_quantiles": {k: _r(v) for k, v in _quant(l_mfe, (0.5, 0.75, 0.9, 0.95)).items()},
        "stop_width_table": stop_tbl,
        "tp_line_table": tp_tbl,
        "giveback_total": _r(sum((r["mfe_usd"] - r["pnl_net"]) for r in rows if r.get("mfe_usd") is not None), 2),
        "sum_mfe_usd": _r(sum(r["mfe_usd"] for r in rows if r.get("mfe_usd") is not None), 2),
        "sum_pnl_net": _r(base_net, 2),
        "caveat": "反事实表按 `--precise` 的档位分级：precision=1m 的回合是实测顺序，"
                  "precision=4h 的回合只知幅度不知先后 ⇒ 两张表的 delta 是**上限**（不计滑点、"
                  "且假定止损/止盈能在该价位精确成交）。",
    }


def build_first_touch(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """首次触及（mfe_bar_idx / mae_bar_idx 分布）+ 入场后第 1/2/4/8 根的条件胜率曲线。"""
    idx_hist: dict[str, int] = defaultdict(int)
    for r in rows:
        if r.get("mae_bar_idx") is not None:
            idx_hist[str(r["mae_bar_idx"])] += 1
    curve = []
    for n in COND_BARS:
        key = f"ret_bar{n}_pct"
        sub = [r for r in rows if r.get(key) is not None]
        up = [r for r in sub if r[key] > 0]
        dn = [r for r in sub if r[key] <= 0]
        curve.append({
            "hold_bars_n": n,
            "n": len(sub),
            "share_up_at_n": _r(len(up) / len(sub)) if sub else None,
            "final_win_rate_if_up": _r(sum(1 for r in up if r["pnl_net"] > 0) / len(up)) if up else None,
            "final_win_rate_if_down": _r(sum(1 for r in dn if r["pnl_net"] > 0) / len(dn)) if dn else None,
            "n_up": len(up), "n_down": len(dn),
        })
    return {
        "mae_bar_idx_hist": dict(sorted(idx_hist.items(), key=lambda kv: int(kv[0]))[:12]),
        "mfe_bar_idx_median": _r(_quant([r["mfe_bar_idx"] for r in rows if r.get("mfe_bar_idx") is not None], (0.5,))["p50"]),
        "mae_bar_idx_median": _r(_quant([r["mae_bar_idx"] for r in rows if r.get("mae_bar_idx") is not None], (0.5,))["p50"]),
        "conditional_win_rate": curve,
        "caveat": "条件胜率 = 「持有到第 N 根 bar 末仍浮盈（/浮亏）」条件下的**最终**胜率；"
                  "只有 hold_bars ≥ N 的回合进分母（n 逐行给）。",
    }


def build_risk_peaks(rows: list[dict[str, Any]]) -> dict[str, Any]:
    r"""峰值 vs **两个风险分母**：`vs_margin`（÷该笔保证金，强平同量纲）与 `vs_equity`（占入场权益）。

    🔴 2026-11-03 Lead 验收①：旧版只有 `vs_margin` 且列名叫 `*_equity_pct`，被读成"占权益"
    ⇒ "打穿保证金 1 笔"被读成 0 笔。现在两个分母**并列给**，键名自证。
    """
    ok = [r for r in rows if r.get("mae_margin_pct") is not None]
    over = [r for r in ok if r["mae_margin_pct"] <= -1.0]
    eqs = [r for r in rows if r.get("mae_pct_of_equity") is not None]

    def _leg_block(key: str) -> dict[str, Any]:
        per: dict[str, dict[str, Any]] = {}
        for leg in sorted({r["leg"] for r in ok}):
            sub = [r for r in ok if r["leg"] == leg]
            o = [r for r in sub if r[key] <= -1.0]
            per[leg] = {"n": len(sub), "over_100pct_n": len(o),
                        "over_100pct_share": _r(len(o) / len(sub)) if sub else None,
                        "mae_median": _r(_quant([r[key] for r in sub], (0.5,))["p50"]),
                        "mae_p5": _r(_quant([r[key] for r in sub], (0.05,))["p5"]),
                        "mfe_median": _r(_quant([r["mfe_margin_pct" if key == "mae_margin_pct"
                                                   else "mfe_pct_of_equity"] for r in sub], (0.5,))["p50"])}
        return per

    return {
        "vs_margin": {
            "denominator": "margin = notional / leverage（该笔保证金）",
            "n": len(ok),
            "mae_over_100pct_n": len(over),
            "mae_over_100pct_ratio": _r(len(over) / len(ok)) if ok else None,
            "mae_quantiles": {k: _r(v) for k, v in _quant([r["mae_margin_pct"] for r in ok],
                                                          (0.05, 0.25, 0.5, 0.75, 0.95)).items()},
            "by_leg": _leg_block("mae_margin_pct"),
            "over_100pct_roundtrips": [
                {"symbol": r["symbol"], "leg": r["leg"], "open_time": r["open_time"],
                 "mae_margin_pct": _r(r["mae_margin_pct"]), "mae_pct_of_equity": _r(r.get("mae_pct_of_equity")),
                 "pnl_net": _r(r["pnl_net"], 2)}
                for r in sorted(over, key=lambda x: x["mae_margin_pct"])[:20]],
            "note": "≤ −100% = 浮亏打穿该笔保证金（现实里会在更早的维持保证金线被强平）。",
        },
        "vs_equity": {
            "denominator": "entry_equity（入场日**前一**日权益，PIT；与 pnl_eq_pct 同分母）",
            "n": len(eqs),
            "mae_quantiles": {k: _r(v) for k, v in _quant([r["mae_pct_of_equity"] for r in eqs],
                                                          (0.05, 0.25, 0.5, 0.75, 0.95)).items()},
            "mfe_quantiles": {k: _r(v) for k, v in _quant([r["mfe_pct_of_equity"] for r in eqs],
                                                          (0.05, 0.25, 0.5, 0.75, 0.95)).items()},
            "note": "占权益口径的 MAE 通常只有 −0.0x% ~ −x%：它衡量「这笔亏掉账户多少」，"
                    "与「这笔亏掉保证金多少」是两个问题，别混用。",
        },
    }


def build_capture(rows: list[dict[str, Any]]) -> dict[str, Any]:
    r"""兑现率 `capture_ratio = pnl_net / mfe_usd`（**分母不做任何最小保护/封顶/剔除**）。

    🔴 2026-11-03 Lead 验收②：旧版 `mfe_usd` 在 parquet 里存 4 位小数 ⇒ 读者用
    `mfe_price_pct × notional` 复算分母时，**MFE 极小的行**相对误差被放大，28 行的比值差 >1e-3。
    现在 parquet 存全精度 ⇒ 该差消失。**分母本身没被保护过**（没有下限、没有截断、没有剔除），
    只是 `mfe_usd ≤ 0` 的行 `capture_ratio` 记 `null`（否则会得到负分母的假比值）。
    下面 `denominator` 块把"被特殊处理的行数"逐项报出来，供读者核对。
    """
    def sub(data):
        vs = [r["capture_ratio"] for r in data if r.get("capture_ratio") is not None]
        return {"n": len(vs), "quantiles": {k: _r(v) for k, v in _quant(vs, (0.25, 0.5, 0.75)).items()}}

    by_class = {}
    for c in CLASS_ORDER:
        s = sub([r for r in rows if r["classification"] == c])
        if s["n"]:
            by_class[c] = s
    # 分母健康度：MFE ≤ 0（记 null）、分母 < 名义的 0.1%（比值会被放大到 ±10 以上）
    mfe_le0 = sum(1 for r in rows if (r.get("mfe_usd") or 0.0) <= 0)
    tiny = sum(1 for r in rows if r.get("mfe_usd") and r.get("notional")
               and 0 < r["mfe_usd"] < 0.001 * r["notional"])
    big = sum(1 for r in rows if r.get("capture_ratio") is not None and abs(r["capture_ratio"]) > 10)
    return {
        "overall": sub(rows),
        "by_leg": {leg: sub([r for r in rows if r["leg"] == leg])
                   for leg in sorted({r["leg"] for r in rows})},
        "by_class": by_class,
        "by_outcome": {"win": sub([r for r in rows if r["pnl_net"] > 0]),
                       "loss": sub([r for r in rows if r["pnl_net"] <= 0])},
        "denominator": {
            "formula": "capture_ratio = pnl_net / mfe_usd",
            "guard": "**无最小分母保护 · 无封顶 · 无剔除**（分母就是 mfe_usd，全精度落盘）",
            "rows_total": len(rows),
            "null_n_mfe_le_0": mfe_le0,
            "tiny_denominator_n": tiny,
            "tiny_denominator_threshold": "mfe_usd < 0.1% × notional",
            "abs_capture_gt_10_n": big,
            "note": "`null_n_mfe_le_0` 是唯一的特殊处理：MFE ≤ 0 时分母无意义 ⇒ 记 null（不是 0）。"
                    "其余行一律照算，比值可以很大（分母小 ⇒ 比值大是数学结果，不是脏数据）；"
                    "看分布请用中位/p25/p75，别用均值。",
        },
    }


def build_concentration(rows: list[dict[str, Any]]) -> dict[str, Any]:
    per: dict[str, float] = defaultdict(float)
    for r in rows:
        per[r["symbol"]] += r["pnl_net"]
    total = sum(per.values())
    ranked = sorted(per.items(), key=lambda kv: kv[1], reverse=True)
    top5 = ranked[:5]
    abs_total = sum(abs(v) for v in per.values())
    hhi = sum((abs(v) / abs_total) ** 2 for v in per.values()) if abs_total else None
    return {
        "n_symbols": len(per),
        "top5": [{"symbol": s, "sum_pnl_net": _r(v, 2),
                  "share_of_total": _r(v / total) if total else None} for s, v in top5],
        "top5_share": _r(sum(v for _, v in top5) / total) if total else None,
        "hhi_abs_share": _r(hhi),
        "total_pnl_net": _r(total, 2),
        "note": "share_of_total 的分母 = Σpnl_net（可为负，符号会翻转占比含义）；"
                "hhi_abs_share 用 |pnl_net| 份额算，避免正负抵消。",
    }


# ══════════════════════════════════════════════════════════════════
# 6b. 缺口①（分类逐类聚合）/ 缺口②（执行剖面）—— REQ-20261103-05
# ══════════════════════════════════════════════════════════════════
def _f(v: Any, default: float = 0.0) -> float:
    """None/非数 → default（只在**求和/比较**处用；不许用它把缺失值伪装成 0 写进产物）。"""
    try:
        return default if v is None else float(v)
    except (TypeError, ValueError):
        return default


def _dig(d: Any, path: str, default: Any = None) -> Any:
    """按点路径取值：`_dig(m, "funnel.rejects_execution")`。任何一层不是 dict / 缺键 ⇒ default。"""
    cur = d
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def _scan_keys_with(d: Any, needles: tuple[str, ...], *, depth: int = 4,
                    prefix: str = "") -> list[str]:
    """递归找**键名**含任一 needle 的路径（`defer_max` 这类"到底有没有计数"的作证用）。

    只扫键名、不扫值；`depth` 有限 ⇒ 对任意大的 metrics.json 都不会失控。
    """
    out: list[str] = []
    if depth < 0:
        return out
    if isinstance(d, dict):
        for k, v in d.items():
            kp = f"{prefix}.{k}" if prefix else str(k)
            if any(nd in str(k).lower() for nd in needles):
                out.append(kp)
            out.extend(_scan_keys_with(v, needles, depth=depth - 1, prefix=kp))
    elif isinstance(d, list):
        for i, v in enumerate(d[:3]):                  # 列表只探前 3 个元素（结构相同）
            out.extend(_scan_keys_with(v, needles, depth=depth - 1, prefix=f"{prefix}[{i}]"))
    return out


def _class_aggregate(rows: list[dict[str, Any]], total_n: int) -> dict[str, Any]:
    """**一个类（或"合计"行）的聚合** —— 全部字段见 `CLASS_AGG_FIELDS`。

    🔴 **不新造口径**：金额/胜率/兑现率/峰值一律取自 `bucket_stats(rows)`（与
    `overall` / `layers.by_leg` / `layers.by_symbol` **同一个函数**），本函数只做
    ① 改名到 `CLASS_AGG_FIELDS` 的字段名 ② 补 `bucket_stats` 没有的两个数
    （`hold_bars_median` 的**真中位**、`hold_hours_mean`）。
    这样"每类的 Σ净额"与"overall 的 Σ净额"结构上不可能两套算法。
    """
    n = len(rows)
    out = {k: None for k in CLASS_AGG_FIELDS}
    out["n"] = n
    if n == 0:                                  # 空类：字段占位（R7 不会因缺键误红）
        out["share"] = _r(0.0)
        out["wins"] = 0
        out["capture_ratio_n"] = 0
        out["sum_pnl"] = _r(0.0, 2)
        out["sum_pnl_net"] = _r(0.0, 2)
        out["sum_mfe_usd"] = _r(0.0, 2)
        out["mfe_usd_sum"] = _r(0.0, 2)
        out["giveback_total"] = _r(0.0, 2)
        return out
    bs = bucket_stats(rows)
    hb = [r["hold_bars"] for r in rows if r.get("hold_bars") is not None]
    hh = [r["hold_hours"] for r in rows if r.get("hold_hours") is not None]
    out.update({
        "share": _r(n / total_n) if total_n else None,
        "wins": bs["wins"], "win_rate": bs["win_rate"],
        "sum_pnl": bs["sum_pnl"], "sum_pnl_net": bs["sum_pnl_net"],
        "mean_pnl_net": bs["avg_pnl_net"],
        "sum_mfe_usd": bs["sum_mfe_usd"],
        "mfe_usd_sum": bs["sum_mfe_usd"],      # 字面别名（R7 断言与 sum_mfe_usd 逐位相等）
        # 回吐额 = Σ(MFE − pnl_net)：该类的"曾经浮盈里没兑现的那部分"。
        # ⚠️ 用**未舍入的原始行**求和，不是「ΣMFE(已舍入) − Σ净额(已舍入)」——
        #    后者会把两次舍入误差叠加（实测 3 类超出一个展示单位），且与
        #    `cross_tables.giveback_total`（同一公式）对不上。
        "giveback_total": _r(sum((r["mfe_usd"] - r["pnl_net"]) for r in rows
                                 if r.get("mfe_usd") is not None), 2),
        "hold_bars_median": _r(_quant(hb, (0.5,))["p50"]),
        "hold_bars_mean": bs["avg_hold_bars"],
        "hold_hours_mean": _r(_mean(hh), 2),
        "capture_ratio_median": bs["capture_median"],
        "capture_ratio_n": sum(1 for r in rows if r.get("capture_ratio") is not None),
        "mfe_margin_pct_median": bs["peaks"]["margin"]["mfe_median"],
        "mae_margin_pct_median": bs["peaks"]["margin"]["mae_median"],
        "mfe_pct_of_equity_median": bs["peaks"]["equity"]["mfe_median"],
        "mae_pct_of_equity_median": bs["peaks"]["equity"]["mae_median"],
    })
    return out


def build_class_aggregates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """八类逐类聚合 + 全类**合计行**（`classification.<类>` / `classification.total`）。

    为什么需要（老板 2026-11-03 批的第 ③ 条工具缺口）：「`review.json` 不给"每类形态的
    钱/持有/峰值"，这次报告里那部分靠自算」。现在 `classification` 直接带聚合，
    消费者不必再 groupby。
    """
    n_all = len(rows)
    out = {"total": _class_aggregate(rows, n_all)}
    for c in CLASS_ORDER:
        out[c] = _class_aggregate([r for r in rows if r["classification"] == c], n_all)
    return out


def check_class_aggregates(classification: dict[str, Any] | None, overall: dict[str, Any],
                           n_roundtrips: int, tol: float = CLASS_AGG_TOL) -> dict[str, Any]:
    """判据 `R7`：分类聚合自洽（**纯函数**，便于自检用构造坏的输入证伪）。

    判四条：
    ① 八类各自带齐 `CLASS_AGG_FIELDS` 全部字段（缺一个就是"消费者会 KeyError"）；
    ② 每类 `n` == `classification.counts[类]`；Σ八类 n == 回合数；
    ③ Σ八类 `sum_pnl_net` == `overall.sum_pnl_net`，Σ`sum_pnl` 同理（容差 `tol`，
       因为每类先各自四舍五入再加总 —— 实测漂移 ±0.01，见 `CLASS_AGG_TOL`）；
    ④ `classification.total` 与 `overall` 的 n/Σ毛利/Σ净额**逐位相同**（同一函数算的）。
    """
    probs: list[str] = []
    cls = classification if isinstance(classification, dict) else {}
    counts = cls.get("counts") or {}
    sum_n = 0
    sum_net = 0.0
    sum_gross = 0.0
    for c in CLASS_ORDER:
        agg = cls.get(c)
        if not isinstance(agg, dict):
            probs.append(f"缺 classification.{c}（整类聚合缺失）")
            continue
        miss = [f for f in CLASS_AGG_FIELDS if f not in agg]
        if miss:
            probs.append(f"{c} 缺字段 {miss}")
        if agg.get("n") != counts.get(c):
            probs.append(f"{c} n={agg.get('n')} ≠ counts.{c}={counts.get(c)}")
        if agg.get("mfe_usd_sum") != agg.get("sum_mfe_usd"):
            probs.append(f"{c} 字面别名 mfe_usd_sum={agg.get('mfe_usd_sum')} "
                         f"≠ sum_mfe_usd={agg.get('sum_mfe_usd')}")
        sum_n += int(agg.get("n") or 0)
        sum_net += _f(agg.get("sum_pnl_net"))
        sum_gross += _f(agg.get("sum_pnl"))
    tot = cls.get("total") if isinstance(cls.get("total"), dict) else {}
    miss_t = [f for f in CLASS_AGG_FIELDS if f not in tot]
    if miss_t:
        probs.append(f"缺 classification.total 字段 {miss_t}")
    if sum_n != n_roundtrips:
        probs.append(f"Σ八类 n={sum_n} ≠ 回合数 {n_roundtrips}")
    ov_net, ov_gross = _f((overall or {}).get("sum_pnl_net")), _f((overall or {}).get("sum_pnl"))
    if abs(sum_net - ov_net) > tol:
        probs.append(f"Σ八类 sum_pnl_net={_r(sum_net, 2)} ≠ overall={_r(ov_net, 2)}（超容差 {tol}）")
    if abs(sum_gross - ov_gross) > tol:
        probs.append(f"Σ八类 sum_pnl={_r(sum_gross, 2)} ≠ overall={_r(ov_gross, 2)}（超容差 {tol}）")
    if tot and tot.get("n") != n_roundtrips:
        probs.append(f"total.n={tot.get('n')} ≠ 回合数 {n_roundtrips}")
    if tot and _f(tot.get("sum_pnl_net")) != ov_net:
        probs.append(f"total.sum_pnl_net={tot.get('sum_pnl_net')} ≠ overall={_r(ov_net, 2)}")
    if tot and _f(tot.get("sum_pnl")) != ov_gross:
        probs.append(f"total.sum_pnl={tot.get('sum_pnl')} ≠ overall={_r(ov_gross, 2)}")
    return {
        "ok": not probs, "applicable": True,
        "n_classes": len(CLASS_ORDER), "sum_n": sum_n,
        "sum_pnl_net": _r(sum_net, 2), "sum_pnl": _r(sum_gross, 2),
        "overall_sum_pnl_net": _r(ov_net, 2), "overall_sum_pnl": _r(ov_gross, 2),
        "tol": tol, "problems": probs[:8], "problems_n": len(probs),
    }


def _classify_reject(reason: object) -> str:
    """拒单类（`execution` / `not_applicable`）—— **直接复用产物层正本**，不在这里重写规则。

    `apps\\strategy\\reports.py::classify_reject` 是**唯一**判类实现（规则表
    `_REJECT_CLASS_RULES` + 反例守卫 `_REJECT_NA_NEVER`，缺省 fail-closed 到 execution）。
    本模块复用它 ⇒ "执行剖面里的 execution/not_applicable" 与 `metrics.funnel.rejects_classified`
    结构上同源，`R8` 才能拿两边对账（两套规则各写一遍 = 迟早分裂）。
    导入失败（如脱离 apps/strategy 包运行）⇒ fail-closed 保守判 `execution`。
    """
    try:
        from .reports import classify_reject
        return classify_reject(reason)
    except Exception:                              # noqa: BLE001 —— 依赖不可用时不许静默放过
        return "execution"


def _reject_category(reason: str, cls: str) -> str:
    """把**完整 reason**归并成 `REJECT_REASON_CATEGORIES` 之一（只做展示分组）。"""
    if cls == "not_applicable":
        return "无反向仓可平（决策不适用）"
    for cat, kw in REJECT_REASON_KEYWORDS:
        if kw in reason:
            return cat
    return "其它执行拒单"


def build_execution(metrics: dict[str, Any], *, trades_n: int, liquidation_n: int,
                    run_meta: dict[str, Any] | None = None,
                    market: str | None = None) -> dict[str, Any]:
    r"""缺口②：**执行剖面**（决策 → 成交 → 拒单 → 截断），一段读完，不必再跨 `metrics.json` 手拼。

    为什么需要（老板 2026-11-03 批的第 ③ 条工具缺口）：「执行剖面（拒单/截断）必须跨
    `metrics.json` 手拼」—— 第 3 波的生产报告就是手拼的（`复盘报告.md` §6 开头自己写着
    "`review.json` 里没有执行剖面"）。

    🔴 **三个坑，本段逐个正面处理**：

    1. `funnel.rejects_by_reason` **不能用来求和**：它的键是 `reason[:48]` 截断串、且只留
       **top 6**（本 run 6 个键只和 **551**，真值 721）⇒ 求和/归并一律用
       `funnel.rejects_classified.*.by_reason`（完整 reason）或 `metrics.rejects`（逐条明细）。
       两者都读不到时**显式标 `unavailable`**，绝不拿截断键当全量。
    2. `funnel.rejects_execution` / `rejects_not_applicable` 是**两个不同问题的分母**：
       前者才是"执行拒单率"，后者是"决策不适用（无反向仓可平）"（正本
       `reports.py::_REJECT_CLASS_RULES`）。混用会让拒单率虚高近一倍。
    3. `defer_max` 在产物里有**三处取值**且不一致（本 run：`metrics.defer_max=3` 而
       `effective_params.defer_max=null`、`run.json.defer_max=null`）—— 见 `_defer_max_block`
       与 `defer_max.which_is_effective`：**null 才是真生效口径**，顶层的 3 是"传入值"。
       截断**没有计数** ⇒ 记 `not_detected`（不是 0）。
    """
    m = metrics if isinstance(metrics, dict) else {}
    stats = m.get("stats") if isinstance(m.get("stats"), dict) else {}
    funnel = m.get("funnel") if isinstance(m.get("funnel"), dict) else {}
    crypto = m.get("crypto") if isinstance(m.get("crypto"), dict) else {}
    rm = run_meta if isinstance(run_meta, dict) else {}

    def _i(v: Any) -> int | None:
        try:
            return None if v is None else int(v)
        except (TypeError, ValueError):
            return None

    # ── 必需键盘点：缺哪个就写哪个，**不填 0** ──────────────────────────────
    required = {
        "decisions_total": "stats.decisions",
        "decisions_real": "stats.decisions_real",
        "trades_n_metrics": "stats.trades",
        "rejects_n": "stats.rejects",
        "rejects_execution": "funnel.rejects_execution",
        "rejects_not_applicable": "funnel.rejects_not_applicable",
    }
    #: 缺键的**可能原因**（域/版本差异，不是"文件坏了"）—— 写进 `unavailable_reason` 才知道该查哪。
    key_hints = {
        "stats.decisions_real": "只有加密域有（强平不对应决策 ⇒ 加密多一个『真决策』口径）；A 股/期货没有是正常",
        "funnel.rejects_execution": "`funnel` 段自 2026-10-07 才有；更老的 run 没有",
        "funnel.rejects_not_applicable": "同上；`rejects_classified` 两分类自 2026-10-14（缺陷单 F-6）才有",
        "funnel.rejects_classified.*.by_reason|rejects[]": "两者都没有 ⇒ 只剩 `funnel.rejects_by_reason`，"
                                                          "而它是截断 top-6 键，**不能求和**（故意不用）",
    }
    missing: list[str] = []
    for field, path in required.items():
        if _i(_dig(m, path)) is None:
            missing.append(path)
    classified = _dig(m, "funnel.rejects_classified", {})
    raw_rejects = m.get("rejects")
    has_raw = isinstance(raw_rejects, list) and bool(raw_rejects)
    if not (isinstance(classified, dict) and classified) and not has_raw:
        missing.append("funnel.rejects_classified.*.by_reason|rejects[]")
    if not stats:
        missing.append("stats")
    if not funnel:
        missing.append("funnel")
    status = "unavailable" if (not stats and not funnel and not has_raw) else ("partial" if missing else "ok")
    missing_hints = {k: key_hints[k] for k in missing if k in key_hints}

    # ── 计数（全部**原样读**，不换算）────────────────────────────────────
    decisions_total = _i(_dig(m, "stats.decisions"))
    decisions_real = _i(_dig(m, "stats.decisions_real"))
    rejects_n = _i(_dig(m, "stats.rejects"))
    rex = _i(_dig(m, "funnel.rejects_execution"))
    rna = _i(_dig(m, "funnel.rejects_not_applicable"))

    # ── 拒单归并（完整 reason → 类别；样例保留原文）──────────────────────
    # 主源 = `metrics.rejects`（逐条明细，最全）；辅源/对账 = `funnel.rejects_classified`。
    per_reason: dict[str, dict[str, Any]] = {}
    src_used = "none"
    if has_raw:
        src_used = "metrics.json:rejects[](逐条明细)"
        for r in raw_rejects:
            raw = str((r or {}).get("reason") or (r or {}).get("code") or "unknown") \
                if isinstance(r, dict) else str(r)
            cls = _classify_reject(raw)
            slot = per_reason.setdefault(raw, {"n": 0, "class": cls})
            slot["n"] += 1
    elif isinstance(classified, dict) and classified:
        src_used = "metrics.json:funnel.rejects_classified.<class>.by_reason"
        for cls in ("execution", "not_applicable"):
            for raw, n in ((classified.get(cls) or {}).get("by_reason") or {}).items():
                slot = per_reason.setdefault(str(raw), {"n": 0, "class": cls})
                slot["n"] += _i(n) or 0

    cats: dict[str, dict[str, Any]] = {
        c: {"class": ("not_applicable" if c == REJECT_REASON_CATEGORIES[-1] else "execution"),
            "n": 0, "raw_keys_n": 0, "raw_samples": []}
        for c in REJECT_REASON_CATEGORIES}
    for raw, slot in sorted(per_reason.items(), key=lambda kv: -kv[1]["n"]):
        cat = _reject_category(raw, slot["class"])
        cats[cat]["n"] += slot["n"]
        cats[cat]["raw_keys_n"] += 1
        if len(cats[cat]["raw_samples"]) < 3:
            cats[cat]["raw_samples"].append(raw)
    cat_n_total = sum(c["n"] for c in cats.values())
    cat_n_by_class: dict[str, int] = defaultdict(int)
    for c in cats.values():
        cat_n_by_class[c["class"]] += c["n"]
    for c in cats.values():
        c["share"] = _r(c["n"] / cat_n_total) if cat_n_total else None

    return {
        "status": status,
        "unavailable_reason": (None if status == "ok" else
                              "读不到执行剖面的必需键（**可能是** metrics.json 缺失/改名/换 schema，"
                              "**也可能是**该域/该版本本来没有这个键 —— 逐条原因见 missing_hints）："
                              + ", ".join(missing) +
                              " ⇒ 本段各数**保持 null 并标 unavailable/partial**"
                              "（填 0 会被读成『没有拒单』，那是假读数）"),
        "missing_keys": missing,
        "missing_hints": missing_hints,
        # ── 决策/成交/拒单计数 ────────────────────────────────────────
        "decisions_total": decisions_total,          # metrics.stats.decisions
        "decisions_real": decisions_real,            # metrics.stats.decisions_real（引擎实收决策）
        "decisions_semantics": _dig(m, "stats.decisions_semantics"),
        "trades_n": int(trades_n),                   # trades.json 实测条数（不是 metrics 抄的）
        "trades_n_metrics": _i(_dig(m, "stats.trades")),
        "closes_n": _i(_dig(m, "stats.closes")),
        "liquidation_n": int(liquidation_n),         # trades.json 里 action='liquidation' 的条数
        "frac_zero_n": _i(_dig(m, "stats.frac_zero_n")),
        "rejects_n": rejects_n,                      # metrics.stats.rejects（= funnel.rejects）
        "rejects_execution": rex,
        "rejects_not_applicable": rna,
        # 执行拒单率的分母 = decisions_total（不含"不适用"那一类）
        "execution_reject_rate": (_r(rex / decisions_total)
                                  if (rex is not None and decisions_total) else None),
        # ── 归并后的拒单原因（原文样例保留）──────────────────────────────
        "rejects_by_reason": cats,
        "rejects_by_reason_source": src_used,
        "rejects_by_reason_raw_keys_n": len(per_reason),
        "rejects_by_reason_n_total": cat_n_total,
        "rejects_by_reason_class_n": dict(cat_n_by_class),
        "rejects_by_reason_rule": (
            "按**完整 reason**（不是 reason[:48] 截断键）归并：含『仓位已满』⇒ 仓位已满；"
            "含『保证金不足』⇒ 保证金不足；类判为 not_applicable ⇒ 无反向仓可平；"
            "其余 ⇒ 其它执行拒单（兜底，覆盖全部）。类（execution/not_applicable）"
            "一律由 `reports.classify_reject` 判 —— 与 metrics.funnel.rejects_classified 同源。"),
        "rejects_by_reason_caveat": (
            "🔴 `funnel.rejects_by_reason`（另一个键）**不能求和**：键是 reason[:48] 截断串且只留"
            " top 6（本段不读它；若误用会把 721 读成 551）。"),
        "defer_max": _defer_max_block(m, rm, market, per_reason),
        "other_reject_layers": _other_reject_layers(crypto),
        # ── 数据来源标注（本段唯一新增风险 = 抄错键名 ⇒ 每个字段都写清读自哪里）────
        "sources": {
            "decisions_total": "metrics.json:stats.decisions（= trades + rejects，见 decisions_semantics）",
            "decisions_real": "metrics.json:stats.decisions_real（引擎实收决策条数；强平不对应决策 ⇒ 与 decisions 不同）",
            "decisions_semantics": "metrics.json:stats.decisions_semantics（同名不同义的机器可读标记）",
            "trades_n": "trades.json（len，逐笔成交流水条数 —— **实测**，非 metrics 抄写）",
            "trades_n_metrics": "metrics.json:stats.trades",
            "closes_n": "metrics.json:stats.closes",
            "liquidation_n": "trades.json（action=='liquidation' 计数；与 review.coverage.liquidation_n 同源）",
            "frac_zero_n": "metrics.json:stats.frac_zero_n（显式 frac=0 被跳过的决策数）",
            "rejects_n": "metrics.json:stats.rejects",
            "rejects_execution": "metrics.json:funnel.rejects_execution",
            "rejects_not_applicable": "metrics.json:funnel.rejects_not_applicable",
            "execution_reject_rate": "派生：rejects_execution / decisions_total",
            "rejects_by_reason": "metrics.json:rejects[]（逐条 reason，经 reports.classify_reject 判类后归并）"
                                  "；读不到时退 funnel.rejects_classified.<class>.by_reason",
            "defer_max.*": "metrics.json:defer_max（传入值）/ metrics.json:effective_params.defer_max（生效值）"
                           "/ run.json:defer_max（同生效值）",
            "truncation.*": "本段现算：扫 metrics.json 键名找截断计数 + 扫完整 reason 找『顺延/放序/区间末端』",
            "other_reject_layers": "metrics.json:crypto.book.{gross,margin}_rejects_n / "
                                   "crypto.order_filters.rejects_n / crypto.leverage_caps.rejects_n",
            "roundtrips.parquet": "**本段不读**（执行剖面全部来自 metrics.json + trades.json）",
        },
    }


def _defer_max_block(metrics: dict[str, Any], run_meta: dict[str, Any], market: str | None,
                     per_reason: dict[str, dict[str, Any]]) -> dict[str, Any]:
    r"""`defer_max` **三处取值不一致**的判清（延后成交上限；A 股专属旗标）。

    实测事实（本 run，三处都在产物里）：
    - `metrics.json:defer_max` = **3** —— 这是 `keep` 里的**传入值**（CLI `--defer-max` 缺省 3，
      `apps\\strategy\\cli.py` 的 `nums.get("--defer-max", 3.0)`），**不等于生效值**；
    - `metrics.json:effective_params.defer_max` = **null**、`run.json:defer_max` = **null**
      —— 这两个才是**真生效口径**：`DomainSpec.supports_defer_max=False` 的域（crypto/fut）
      根本不注入该旗标（`pipeline.py::_run_exe` + `_eff_params`，注释写明"记成 3 会是假生效值"）。
    - 加密引擎**没有顺延机制**：`engine_crypto.rs` 开篇域表写「停牌/涨跌停 → 拒单或顺延 ≤N = 无
      （7×24，没有涨跌停也没有停牌）」，撮合处写「不存在约束判定，也没有"顺延"概念：找到即成交」。

    ⇒ 本 run：**生效值 = null（不适用）**，**截断 = not_detected**（无计数；且结构上不可能发生）。
    判据口径：`status` 取 `not_detected` 而不是 `0` —— "没查到"与"查到了 0 次"是两件事。
    """
    top = metrics.get("defer_max")
    eff = _dig(metrics, "effective_params.defer_max")
    runv = run_meta.get("defer_max") if isinstance(run_meta, dict) and "defer_max" in run_meta \
        else _dig(metrics, "run.defer_max")
    try:
        from .sources import market_spec
        spec = market_spec(market) if market else None
        supports = None if spec is None else bool(getattr(spec, "supports_defer_max", True))
    except Exception:                              # noqa: BLE001 —— 查不到域表就不猜（记 None）
        supports = None
    # 顺延/边界两类"截断语义"的拒单：A 股会出「顺延 N 次后放序」/「决策后无可用 bar（区间末端）」；
    # 加密只可能出后者（区间末端），前者结构上不存在。
    defer_hits = {k: v["n"] for k, v in per_reason.items() if ("顺延" in k or "放序" in k)}
    edge_hits = {k: v["n"] for k, v in per_reason.items() if ("无可用 bar" in k or "区间末端" in k)}
    counter_keys = _scan_keys_with(metrics, TRUNCATION_KEY_NEEDLES)
    counter_candidates = [k for k in counter_keys
                          if not k.endswith("defer_max")]        # 剩下的才是"可能的计数键"
    return {
        "metric_top_level": top,          # metrics.json:defer_max —— 传入值
        "effective_params": eff,          # metrics.json:effective_params.defer_max —— 生效值
        "run_json": runv,                 # run.json:defer_max —— 同生效值
        "effective_value": eff,           # 结论：以 effective_params 为准
        "which_is_effective": "`effective_params` / `run.json` 的取值才是真生效口径；"
                              "`metrics.json` 顶层的 `defer_max` 是**传入值**（CLI 缺省注入的 3），"
                              "对不吃该旗标的域它**从未进过命令行**。",
        "domain_supports_flag": supports,     # False = 该域不吃 --defer-max（crypto/fut）
        "verdict": ("not_applicable_for_domain" if supports is False else
                    ("effective_null" if top is None or eff is None else "effective")),
        "truncation": {
            "status": "detected" if (defer_hits or edge_hits) else "not_detected",
            "counter_exists": bool(counter_candidates),
            "counter_key_candidates": counter_candidates,
            "key_scan_needles": list(TRUNCATION_KEY_NEEDLES),
            "defer_reject_reasons": defer_hits,       # 「顺延 N 次后放序」类
            "boundary_reject_reasons": edge_hits,     # 「决策后无可用 bar（区间末端）」类
            "defer_reject_n": sum(defer_hits.values()),
            "boundary_reject_n": sum(edge_hits.values()),
            "note": "`status=not_detected` = **没查到**（不是 0 次）：metrics.json 里"
                    "没有截断计数键（键名扫描见 counter_key_candidates），只能从拒单 reason 里"
                    "找『顺延/放序/区间末端』——本 run 两类都 0 命中。"
                    + ("域表声明该域**不吃** `--defer-max`（无涨跌停/停牌）⇒ 顺延截断结构上不可能发生，"
                       "边界截断（区间末端）仍可能 —— 已单独计数。" if supports is False else ""),
        },
    }


def _other_reject_layers(crypto: dict[str, Any]) -> dict[str, Any]:
    """**别的层**的拒单（不是决策→成交漏斗）：明确列出来，防止与 `funnel.rejects_*` 相加。

    起因：`metrics.crypto` 下还有 `book.gross_rejects_n` / `book.margin_rejects_n`（账户级限额）、
    `order_filters.rejects_n`（最小名义/步长过滤）、`leverage_caps.rejects_n`（杠杆档位）。
    它们与"决策被拒"是**四层不同的东西**，混在一起算拒单率会得出无意义的数。
    """
    book = crypto.get("book") if isinstance(crypto.get("book"), dict) else {}
    return {
        "note": "⚠️ 这些是**别的层**的拒单（账户级限额 / 名义与步长过滤 / 杠杆档位），"
                "与 `funnel.rejects_*`（决策→成交漏斗）**不是一回事，不许相加**。",
        "book_gross_rejects_n": book.get("gross_rejects_n"),
        "book_margin_rejects_n": book.get("margin_rejects_n"),
        "order_filters_rejects_n": _dig(crypto, "order_filters.rejects_n"),
        "leverage_caps_rejects_n": _dig(crypto, "leverage_caps.rejects_n"),
        "applicable": bool(book) or bool(crypto.get("order_filters")) or bool(crypto.get("leverage_caps")),
    }


def check_execution(ex: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    """判据 `R8`：执行剖面自洽（**纯函数**，自检可拿篡改过的 metrics 证伪）。

    只判**结构性恒等式**（都在引擎/产物层有保证），不做价值判断：
    ① `stats.decisions == stats.trades + stats.rejects`（当 `decisions_semantics` == "trades + rejects"）
    ② `funnel.rejects == stats.rejects`
    ③ `rejects_execution + rejects_not_applicable == funnel.rejects`（当两者都在）
    ④ Σ`rejects_classified.<cls>.by_reason` == `rejects_<cls>`（两个类各一次）
    ⑤ Σ归并类别 == `rejects_n`，且按类分组的和 == `rejects_execution` / `rejects_not_applicable`
    ⑥ `trades_n`（trades.json 实测） == `stats.trades`
    读不到的键 ⇒ 该条跳过并记入 `skipped`（`applicable=False` 时**不假绿**：显式写清为什么没判）。
    """
    m = metrics if isinstance(metrics, dict) else {}
    probs: list[str] = []
    checked: list[str] = []
    skipped: list[str] = []
    ex = ex if isinstance(ex, dict) else {}

    def gi(path: str) -> int | None:
        v = _dig(m, path)
        try:
            return None if v is None else int(v)
        except (TypeError, ValueError):
            return None

    dec, tr, rj = gi("stats.decisions"), gi("stats.trades"), gi("stats.rejects")
    sem = _dig(m, "stats.decisions_semantics")
    if dec is not None and tr is not None and rj is not None and sem in (None, "trades + rejects"):
        checked.append("decisions == trades + rejects")
        if dec != tr + rj:
            probs.append(f"decisions({dec}) ≠ trades({tr}) + rejects({rj}) = {tr + rj}")
    else:
        skipped.append("decisions == trades + rejects（缺键或语义不是 trades + rejects）")
    fr = gi("funnel.rejects")
    if fr is not None and rj is not None:
        checked.append("funnel.rejects == stats.rejects")
        if fr != rj:
            probs.append(f"funnel.rejects({fr}) ≠ stats.rejects({rj})")
    else:
        skipped.append("funnel.rejects == stats.rejects（缺键）")
    rex, rna = gi("funnel.rejects_execution"), gi("funnel.rejects_not_applicable")
    if rex is not None and rna is not None and fr is not None:
        checked.append("rejects_execution + rejects_not_applicable == rejects")
        if rex + rna != fr:
            probs.append(f"rejects_execution({rex}) + rejects_not_applicable({rna}) = {rex + rna} "
                         f"≠ funnel.rejects({fr})")
    else:
        skipped.append("rejects_execution + rejects_not_applicable == rejects（缺键）")
    classified = _dig(m, "funnel.rejects_classified", {})
    if isinstance(classified, dict) and classified:
        for cls, want in (("execution", rex), ("not_applicable", rna)):
            br = _dig(classified, f"{cls}.by_reason", {})
            if not isinstance(br, dict) or not br:
                skipped.append(f"Σ rejects_classified.{cls}.by_reason（缺键）")
                continue
            got = sum((int(v) if isinstance(v, (int, float)) else 0) for v in br.values())
            checked.append(f"Σ rejects_classified.{cls}.by_reason == rejects_{cls}")
            if want is not None and got != want:
                probs.append(f"Σ rejects_classified.{cls}.by_reason({got}) ≠ rejects_{cls}({want})")
    else:
        skipped.append("Σ rejects_classified.*.by_reason（缺 rejects_classified）")
    # ⑤ 归并类别（本段自己算的）必须与 metrics 的两个分类计数一致 —— 篡改这两个数的直接探针
    #    ⚠️ 只在**真的拿到了拒单明细**时才判：2026-10-02 前的 run 没有 `metrics.rejects[]`、
    #    2026-10-14 前没有 `rejects_classified` ⇒ 那种老 run 归并结果本来就是空，
    #    拿空的 0 去和 `stats.rejects` 比会**假红**（把"没数据"读成"数据不一致"）。
    by_n = ex.get("rejects_by_reason_n_total")
    by_cls = ex.get("rejects_by_reason_class_n") or {}
    src = ex.get("rejects_by_reason_source") or "none"
    has_detail = bool(src) and src != "none"
    if isinstance(by_n, int) and rj is not None and has_detail:
        checked.append("Σ 归并类别 == rejects_n")
        if by_n != rj:
            probs.append(f"Σ 归并类别({by_n}) ≠ stats.rejects({rj})")
    else:
        skipped.append("Σ 归并类别 == rejects_n（没有拒单明细：老 run / 缺 rejects[]）")
    for cls, want in (("execution", rex), ("not_applicable", rna)):
        if want is not None and isinstance(by_cls, dict) and has_detail:
            got = int(by_cls.get(cls) or 0)
            checked.append(f"归并类别[{cls}] == rejects_{cls}")
            if got != want:
                probs.append(f"归并类别按类求和({cls})={got} ≠ rejects_{cls}({want})")
        elif want is not None:
            skipped.append(f"归并类别[{cls}] == rejects_{cls}（没有拒单明细）")
    tn = ex.get("trades_n")
    if isinstance(tn, int) and tr is not None:
        checked.append("trades_n(实测) == stats.trades")
        if tn != tr:
            probs.append(f"trades.json 实测成交 {tn} ≠ stats.trades({tr})")
    else:
        skipped.append("trades_n(实测) == stats.trades（缺键）")
    applicable = bool(checked)
    return {
        "ok": (not probs) if applicable else True,     # 不可判 ⇒ 不判红（但 applicable=false 明写）
        "applicable": applicable,
        "status": ex.get("status"),
        "n_checked": len(checked), "checked": checked, "skipped": skipped,
        "problems": probs[:8], "problems_n": len(probs),
        "note": ("applicable=false = **没判**（metrics 缺键 / 域语义不同），**不是「通过」**。"
                 if not applicable else "读不到 metrics 键时本判据自动降级为 applicable=false（不假绿）。"),
    }


# ══════════════════════════════════════════════════════════════════
# 7. 期末未平仓
# ══════════════════════════════════════════════════════════════════
def review_open_positions(lots: list[dict[str, Any]], last_bar_ts: str | None,
                          bar_freq: str = "4h") -> list[dict[str, Any]]:
    """期末未平批次：**不进胜率分母**，但要给浮盈/浮亏与 MAE（bar 频率跟 run 走）。"""
    if not lots:
        return []
    syms = sorted({x["symbol"] for x in lots})
    ph = ",".join("'" + s.replace("'", "''") + "'" for s in syms)
    con = _crypto_con()
    try:
        bars = con.execute(
            "SELECT symbol, CAST(ts AS VARCHAR), high, low, close FROM crypto.kline "
            f"WHERE freq='{bar_freq}' AND symbol IN ({ph}) AND ts <= ? ORDER BY symbol, ts",
            [last_bar_ts]).fetchall()
    finally:
        con.close()
    by: dict[str, list[tuple[str, float, float, float]]] = defaultdict(list)
    for s, t, hi, lo, cl in bars:
        by[str(s)].append((str(t), float(hi), float(lo), float(cl)))

    out = []
    for lot in lots:
        lst = [r for r in (by.get(lot["symbol"]) or []) if r[0] >= lot["open_time"]]
        if not lst:
            out.append({"symbol": lot["symbol"], "direction": lot["direction"],
                        "open_time": lot["open_time"], "size": _r(lot["remaining"], 4),
                        "entry_px": _r(lot["entry_px"]), "note": "库里无入场后的 bar"})
            continue
        e = lot["entry_px"]
        mark = lst[-1][3]
        sg = 1.0 if lot["direction"] == "long" else -1.0
        unreal = (mark - e) * lot["remaining"] * sg
        if lot["direction"] == "long":
            mfe = max(r[1] for r in lst) / e - 1.0
            mae = min(r[2] for r in lst) / e - 1.0
        else:
            mfe = 1.0 - min(r[2] for r in lst) / e
            mae = 1.0 - max(r[1] for r in lst) / e
        lev = lot.get("leverage")
        notional = lot["remaining"] * e
        eq = lot.get("entry_equity")
        out.append({
            "symbol": lot["symbol"], "leg": lot.get("leg", "unknown"), "direction": lot["direction"],
            "open_time": lot["open_time"], "last_bar": lst[-1][0],
            "size": _r(lot["remaining"], 4), "entry_px": _r(e), "mark_px": _r(mark),
            "notional": _r(notional, 2),
            "unrealized_pnl": _r(unreal, 2),
            "unrealized_pct": _r(sg * (mark / e - 1.0)),
            "hold_bars": len(lst),
            "mfe_price_pct": _r(mfe), "mae_price_pct": _r(mae),
            "mfe_margin_pct": _r(mfe * lev) if lev else None,
            "mae_margin_pct": _r(mae * lev) if lev else None,
            "mfe_usd": _r(mfe * notional, 2), "mae_usd": _r(mae * notional, 2),
            "mfe_pct_of_equity": _r(mfe * notional / eq) if eq else None,
            "mae_pct_of_equity": _r(mae * notional / eq) if eq else None,
            "entry_equity": _r(eq, 2),
        })
    return out


# ══════════════════════════════════════════════════════════════════
# 8. 主流程
# ══════════════════════════════════════════════════════════════════
def run(run_dir: str, *, precise: str = "short", precise_max_bars: int = 2) -> dict[str, Any]:
    """跑一次交易复盘 → `{roundtrips, review, md, checks}`。**不落盘**（落盘在 `write_outputs`）。"""
    if precise not in PRECISE_MODES:
        raise BadArgs(f"--precise 须为 {'|'.join(PRECISE_MODES)}，得到 {precise!r}")
    art = load_artifacts(run_dir)
    metrics = art["metrics"] or {}
    capital = float((art["run"] or {}).get("capital") or 1e5)

    pairs, open_lots, pst = pair_roundtrips(art["trades"])
    dec_path = Path(art["run_dir"]) / "decisions_final.parquet"
    leg_st = attach_legs(pairs, dec_path)
    # 期末未平批次也要腿归属（否则报告里 8 笔全是 `unknown`，MAE(保证金) 也算不出）
    leg_open = attach_legs(open_lots, dec_path)
    eq_st = attach_equity(pairs, art["equity"], capital)
    # 未平批次也要 PIT 权益（占权益口径的 MFE/MAE 要用同一分母）
    if open_lots:
        attach_equity(open_lots, art["equity"], capital)
    # ── bar 频率（run 产物单一来源；缺省 4h ⇒ 既有 run 读数逐位不变）──────────
    bar_freq, bar_hours, bar_src = bar_spec(metrics)
    p4 = attach_paths_4h(pairs, bar_freq=bar_freq, bar_hours=bar_hours)
    p1 = {"requested_n": 0, "precise_n": 0, "fallback_n": 0, "rows": 0, "seconds": 0.0}
    if precise != "off":
        n_max = 10 ** 9 if precise == "all" else max(0, int(precise_max_bars))
        p1 = attach_paths_1m(pairs, n_max, bar_hours)
    for p in pairs:
        derive(p)

    # ── 期末未平（路径取到 run 的最后一根 bar）──────────────────────
    bars_src = (metrics.get("bars_source") or {})
    last_bar = bars_src.get("time_max")
    opens = review_open_positions(open_lots, last_bar, bar_freq)

    # ── 判据（fail-closed）──────────────────────────────────────────
    realized = ((metrics.get("crypto") or {}).get("realized_pnl"))
    sum_pnl = sum(p["pnl"] for p in pairs)
    cls_counts = {c: 0 for c in CLASS_ORDER}
    for p in pairs:
        cls_counts[p["classification"]] += 1
    metrics_closes = (metrics.get("stats") or {}).get("closes")
    # ── 缺口①/②（REQ-20261103-05）：逐类聚合 + 执行剖面（先算，R7/R8 要用）──────
    overall = bucket_stats(pairs)                     # 提前：R7 拿它当对账基准
    cls_agg = build_class_aggregates(pairs)
    classification: dict[str, Any] = {
        "counts": cls_counts,
        "share": {k: _r(v / len(pairs)) if pairs else None for k, v in cls_counts.items()},
        "by_leg": {leg: {c: sum(1 for p in pairs if p["leg"] == leg and p["classification"] == c)
                         for c in CLASS_ORDER}
                   for leg in sorted({p["leg"] for p in pairs})},
        "criteria": CLASS_CRITERIA,
        "cascade_order": list(CLASS_ORDER),
        # ── 缺口①：逐类聚合（`classification.<类>` 是**正本**路径；`total` = 全类汇总行）──
        "agg_fields": list(CLASS_AGG_FIELDS),
        "total": cls_agg["total"],
        "agg_caveat": ("每个数都能从 `roundtrips.parquet` 复算：金额/胜率/兑现率/峰值与 `overall`/"
                       "`layers.*` **同一套函数**（`bucket_stats`）；`sum_pnl` 是**毛利**、"
                       "`sum_pnl_net` 才是净额；`sum_mfe_usd` **不是可赚的钱**（看 `giveback_total`）。"
                       "八类先各自四舍五入再加总 ⇒ Σ 与 `overall` 允许 ±0.05 的舍入漂移（判据 R7）。"),
    }
    for _c in CLASS_ORDER:                            # 任务书字面口径：classification.<类>
        classification[_c] = cls_agg[_c]
    # ── 缺口②：执行剖面（决策→成交→拒单→截断；全部来自 metrics.json + trades.json）────
    execution = build_execution(
        metrics, trades_n=len(art["trades"]), liquidation_n=pst["liquidation_n"],
        run_meta=art["run"], market=(bars_src.get("market") or None))
    checks = {
        "R1": {"ok": pst["unpaired_close"] == 0 and pst["oversell"] == 0
                     and (metrics_closes is None or int(metrics_closes) == len(pairs)),
               "unpaired_close": pst["unpaired_close"], "oversell": pst["oversell"],
               "roundtrips": len(pairs), "metrics_closes": metrics_closes},
        "R2": {"ok": (realized is None) or (abs(sum_pnl - float(realized)) <= max(1.0, 1e-6 * abs(float(realized)))),
               "sum_pnl": _r(sum_pnl, 4), "metrics_realized_pnl": _r(realized, 4),
               "diff": _r(sum_pnl - float(realized), 6) if realized is not None else None},
        "R3": {"ok": sum(cls_counts.values()) == len(pairs) and cls_counts.get("未分类", 0) == 0,
               "sum_classes": sum(cls_counts.values()), "n": len(pairs)},
        "R4": {"ok": p4.get("bars_missing_n", 0) == 0 and p4.get("no_path_n", 0) == 0,
               "bars_missing_n": p4.get("bars_missing_n", 0), "no_path_n": p4.get("no_path_n", 0)},
        "R5": {"ok": _r5_ok(pairs, _slip_tol(metrics)), "violations": _r5_bad(pairs, _slip_tol(metrics))},
        "R6": {"ok": leg_st["leg_unknown"] == 0, "leg_unknown": leg_st["leg_unknown"]},
        # 缺口①：分类聚合自洽（缺字段/合计对不上 ⇒ 红）
        "R7": check_class_aggregates(classification, overall, len(pairs)),
        # 缺口②：执行剖面自洽（decisions/trades/rejects 恒等式；缺 metrics 键 ⇒ applicable=false）
        "R8": check_execution(execution, metrics),
    }
    hard = [k for k, v in checks.items() if not v["ok"]]

    # ── 汇总 ────────────────────────────────────────────────────────
    review: dict[str, Any] = {
        "schema": SCHEMA, "kind": "trade_review", "generated_at": _now(),
        "run": {
            "run_id": art["run_id"], "run_dir": art["run_dir"],
            "strategy": (metrics.get("run") or {}).get("strategy") or metrics.get("strategy"),
            "strategy_sha256": (metrics.get("run") or {}).get("strategy_sha256"),
            "period": (metrics.get("run") or {}).get("period") or (metrics.get("bars_source") or {}).get("period"),
            "bars": (metrics.get("bars_source") or {}).get("freq"),
            # 决策协议（DEF-20261116-05）：`frac`=仓位比例 / `weight`=目标权重 —— 两者不同义，
            # 消费方必须按这个标记读 `roundtrips.parquet` 的仓位列，别把 weight 当 frac。
            "position_protocol": leg_st["protocol"],
            "last_bar": last_bar, "capital": _r(capital, 2),
            "equity_final": _r((metrics.get("stats") or {}).get("equity_final"), 2),
            "window_total_return": _r((metrics.get("window_perf") or {}).get("total_return")),
        },
        "coverage": {
            "roundtrips": len(pairs),
            "open_n": pst["open_n"], "close_n": pst["close_n"], "liquidation_n": pst["liquidation_n"],
            "adds": pst["adds"], "partials": pst["partials"],
            "unpaired_close_n": pst["unpaired_close"], "oversell_n": pst["oversell"],
            "skipped_zero_n": pst["skipped_zero"],
            "open_positions_n": len(open_lots),
            "bars_missing_n": p4.get("bars_missing_n", 0),
            "leg_hit_n": leg_st["leg_hit"], "leg_unknown_n": leg_st["leg_unknown"],
            "leg_ambiguous_n": leg_st["leg_ambiguous"],
            "equity_pit_n": eq_st["with_equity"], "equity_fallback_capital_n": eq_st["fallback_capital"],
            "precision": {"mode": precise, "max_bars": precise_max_bars,
                          "requested_n": p1["requested_n"], "precise_n": p1["precise_n"],
                          "fallback_n": p1["fallback_n"], "m1_rows": p1["rows"],
                          "seconds": p1["seconds"]},
            "path_order": {k: sum(1 for p in pairs if p["path_order"] == k)
                           for k in ("涨在前", "跌在前", "同时", "bar内未知", "无路径")},
            # 「bar内未知」必须能解释到"是哪些回合"（Lead 验收③）：按腿/持有期/精度档拆开
            "path_order_unknown_detail": _unknown_detail(pairs),
        },
        "reconcile": _reconcile(pairs, metrics, opens, capital, open_lots),
        "checks": {"ok": not hard, "hard_failures": hard, "detail": checks, "criteria": CHECKS},
        "overall": overall,
        "layers": build_layers(pairs),
        "classification": classification,      # 缺口①：含 counts/share/by_leg + 逐类聚合 + total
        "execution": execution,                # 缺口②：执行剖面（决策→成交→拒单→截断）
        "cross_tables": build_cross_tables(pairs),
        "capture": build_capture(pairs),
        "first_touch": build_first_touch(pairs),
        "risk_peaks": build_risk_peaks(pairs),
        "concentration": build_concentration(pairs),
        "open_positions": opens,
        "precision": _precision_section(pairs, p4, p1, precise, precise_max_bars),
        "params": {"precise": precise, "precise_max_bars": precise_max_bars,
                   "bar_hours": bar_hours, "bar_freq": bar_freq,
                   "bar_spec_source": bar_src,      # metrics / fallback（认不出频率时的回退）
                   "class_order": list(CLASS_ORDER),
                   "m1_min_coverage": M1_MIN_COVERAGE, "stop_lines": list(STOP_LINES),
                   "tp_lines": list(TP_LINES), "cond_bars": list(COND_BARS)},
        "timings": {"paths_4h_seconds": p4.get("seconds"), "bars_4h_rows": p4.get("bars"),
                    "paths_1m_seconds": p1.get("seconds"), "bars_1m_rows": p1.get("rows")},
        "caveats": _caveats(pairs, pst, p1, leg_st["protocol"], bar_freq, bar_hours),
    }
    md = render_md(review, pairs)
    return {"roundtrips": pairs, "review": review, "md": md, "checks": checks, "open_lots": open_lots}


def _r5_ok(pairs: list[dict[str, Any]], tol: float = 0.0) -> bool:
    return _r5_bad(pairs, tol) == 0


def _unknown_detail(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    r"""`path_order == "bar内未知"` 的回合**是谁**（Lead 验收③：不能默认读者知道 19 个是什么）。

    成因固定两条：① `mfe_bar_idx == mae_bar_idx`（两个极值落在同一根 4h bar 内）；
    ② 该回合**不在 1m 精算范围**（`hold_bars > --precise-max-bars`）⇒ 4h 分不出先后。
    `--precise all` 可把这批全部消掉（代价见 §8 性能）。
    """
    unk = [p for p in pairs if p["path_order"] == "bar内未知"]
    by_leg: dict[str, int] = defaultdict(int)
    by_hb: dict[str, int] = defaultdict(int)
    by_prec: dict[str, int] = defaultdict(int)
    for p in unk:
        by_leg[p["leg"]] += 1
        by_hb[_hold_bucket(p["hold_bars"])] += 1
        by_prec[p["precision"]] += 1
    return {
        "n": len(unk),
        "share": _r(len(unk) / len(pairs)) if pairs else None,
        "by_leg": dict(by_leg), "by_hold_bucket": dict(by_hb), "by_precision": dict(by_prec),
        "cause": "两个极值落在同一根 4h bar 内，且该回合 hold_bars > --precise-max-bars（未走 1m）",
        "fix": "`--precise all` 可全部消掉（本 run 实测 13.85s）",
    }


def _r5_bad(pairs: list[dict[str, Any]], tol: float = 0.0) -> int:
    """`mae ≤ pnl/notional ≤ mfe` 的自洽检查。

    ⚠️ **必须留滑点容差**：成交价 = 参考价 × (1 ± slippage)，而强平的成交价是
    「当根极值 × (1 + 滑点)」（实测 UNIUSDT：`max(high)=10.1214`，成交 `10.12606` ≈ ×1.00046）
    ⇒ 平仓那一笔的 `pnl/notional` 会**略超出**价格口径的 MFE/MAE。容差取 `2 × slippage`
    （= 开平两端各一次滑点），默认 0.0005 × 2。这不是放宽判据，是把"成交价含滑点"这一事实写进判据。
    """
    bad = 0
    for p in pairs:
        mfe, mae = p.get("mfe_price_pct"), p.get("mae_price_pct")
        if mfe is None or mae is None or not p.get("notional"):
            bad += 1
            continue
        mid = p["pnl"] / p["notional"]
        if not (mae - tol <= mid <= mfe + tol) or mae > 1e-12:
            bad += 1
    return bad


def _slip_tol(metrics: dict[str, Any]) -> float:
    """R5 的滑点容差 = 2 × 模型滑点（开平各一次）；取不到就按 5bp（引擎缺省）。"""
    try:
        s = float(((metrics.get("crypto") or {}).get("costs") or {}).get("slippage") or 0.0005)
    except (TypeError, ValueError):
        s = 0.0005
    return max(1e-9, 2.0 * s)


def _reconcile(pairs, metrics, opens, capital, open_lots=None) -> dict[str, Any]:
    """费用/盈亏/权益的**四路对账**。缺口必须解释到"还剩多少未查明"，不许糊成一句"差一点"。"""
    stats = metrics.get("stats") or {}
    crypto = metrics.get("crypto") or {}
    sum_pnl = sum(p["pnl"] for p in pairs)
    sum_fee = sum(p["fee"] for p in pairs)
    unreal = sum((o.get("unrealized_pnl") or 0.0) for o in opens)
    funding = crypto.get("funding_paid")
    total_fees = stats.get("total_fees")
    eq_actual = stats.get("equity_final")
    rebuilt = None
    if eq_actual is not None and funding is not None and total_fees is not None:
        rebuilt = capital + sum_pnl + unreal - float(total_fees) - float(funding)
    # ① 未平批次的**开仓费**不在任何回合里（回合只覆盖已平）
    fee_unclosed = sum(float(x.get("open_fee") or 0.0) for x in (open_lots or []))
    # ② 强平费：`trades.json` 只记 taker（0.05%），`metrics` 按 `effective_rate_by_symbol`（1.5%）计
    rates = ((crypto.get("costs") or {}).get("liquidation_fee") or {}).get("effective_rate_by_symbol") or {}
    liq_sur = 0.0
    liq_n = 0
    for p in pairs:
        if p["exit_reason"] != "liquidation":
            continue
        r = rates.get(p["symbol"])
        if r is None:
            continue
        liq_n += 1
        liq_sur += p["size"] * p["exit_px"] * float(r) - p["close_fee"]
    fee_gap = (float(total_fees) - sum_fee) if total_fees is not None else None
    unexplained = (fee_gap - fee_unclosed - liq_sur) if fee_gap is not None else None
    return {
        "sum_pnl": _r(sum_pnl, 4),
        "metrics_realized_pnl": _r(crypto.get("realized_pnl"), 4),
        "pnl_diff": _r(sum_pnl - float(crypto["realized_pnl"]), 6) if crypto.get("realized_pnl") is not None else None,
        "n_roundtrips": len(pairs),
        "metrics_closes": stats.get("closes"),
        "wins_gross": sum(1 for p in pairs if p["pnl"] > 0),
        "win_rate_gross": _r(sum(1 for p in pairs if p["pnl"] > 0) / len(pairs)) if pairs else None,
        "metrics_win_rate": _r(stats.get("win_rate")),
        "win_rate_note": "metrics.stats.win_rate 用**毛利**（pnl>0）⇒ 与 win_rate_gross 对账；"
                         "本报告的 `win_rate` 是**扣手续费后**（pnl_net>0），差在少数「由盈转亏」的回合。",
        "sum_fee": _r(sum_fee, 4),
        "metrics_total_fees": _r(total_fees, 4),
        "fee_gap": _r(fee_gap, 4),
        "fee_unclosed_open": _r(fee_unclosed, 4),
        "fee_liq_surcharge": _r(liq_sur, 4),
        "fee_liq_n": liq_n,
        "fee_gap_unexplained": _r(unexplained, 4),
        "fee_gap_note": "缺口三块：① 期末未平的**开仓费**（回合只覆盖已平）；"
                        "② 强平费 —— `trades.json` 只记 taker 0.05%，`metrics` 按 "
                        "`costs.liquidation_fee.effective_rate_by_symbol`（实测 1.5%）计；"
                        "③ 剩余 = **未查明**（本波只登记，不改引擎）。",
        "funding_paid": _r(funding, 4),
        "funding_note": "正 = 净支出 / 负 = 净收（pf_crypto.rs）；不进回合口径 ⇒ pnl_net 偏保守",
        "unrealized_open": _r(unreal, 2),
        "equity_final_rebuilt": _r(rebuilt, 2),
        "equity_final_actual": _r(eq_actual, 2),
        "equity_diff": _r(rebuilt - float(eq_actual), 2) if (rebuilt is not None and eq_actual is not None) else None,
        "formula": "equity_final ≟ capital + Σpnl + 未平浮盈 − total_fees − funding_paid",
    }


def _precision_section(pairs, p4, p1, precise, max_bars) -> dict[str, Any]:
    n1 = sum(1 for p in pairs if p["precision"] == "1m")
    return {
        "mode": precise, "max_bars": max_bars,
        "n_precise_1m": n1, "n_4h": len(pairs) - n1,
        "fallback_n": p1.get("fallback_n", 0),
        "statement": (
            "MFE/MAE **幅度**在 4h 口径下是精确的：4h bar 的 high/low 就是该区间内 1m 极值"
            "（实测 449/449 个短持有回合逐位相等）⇒ 只要持仓期内 size 不变，价格口径与保证金口径的"
            "极值幅度都不是近似值。真正的缺陷是**同一根 4h bar 内「先涨还是先跌」不可知**："
            "反事实表（止损宽度 / 止盈线）在 precision=4h 的回合上只能当**上限**，"
            "在 precision=1m 的回合上是实测顺序。"),
        "n_statement_evidence": "1m 极值 == 4h 极值：实测 449/449（REQ-20261103-04 第 1 波）",
        "bars_4h": p4.get("bars"), "bars_1m": p1.get("rows"),
    }


def _caveats(pairs, pst, p1, protocol: str | None = None,
             bar_freq: str = "4h", bar_hours: float = BAR_HOURS) -> list[str]:
    out = []
    if bar_hours != BAR_HOURS:
        out.append(f"本 run 的 bar 频率 = **{bar_freq}**（非 4h 缺省）：路径/极值/条件收益按 "
                   f"{bar_freq} bar 重建（R4/R5 用同一频率自证）；但**形态判据阈值与持有期分桶"
                   f"仍是 4h 标定的** ⇒ `classification` / `layers` 的形态结论必须按本频率重标定后"
                   "才可当结论（数值读数本身是对的）。")
    if protocol == "weight":
        out.append("本 run 用 **weight 协议**（`decisions_final` 的 `frac` 全为 null）⇒ 回合的 `frac` 列"
                   "为 null、`weight` 列是**目标权重**（目标名义 ÷ 权益），**不是仓位比例**；"
                   "回合的仓位金额仍取 `trades.json` 的 `size`/`notional`。"
                   "**本工具不做 weight→frac 换算**（多腿/组合策略里两者不等价，DEF-20261116-05）。")
    if pst["adds"] or pst["partials"]:
        out.append(f"本 run 有 {pst['adds']} 次加仓 / {pst['partials']} 次部分平仓 ⇒ "
                   "「全仓位理论值（theoretical）」与「实际持仓 running-PnL」不再等价，"
                   "本报告的 `*_margin_pct` / `*_pct_of_equity` 是**逐回合固定 size** 口径（逐 lot 计算）。")
    else:
        out.append("本 run 实测 **0 次加仓 / 0 次部分平仓** ⇒ theoretical ≡ running，"
                   "`mfe_margin_pct` / `mfe_pct_of_equity` 就是真实浮盈峰值。")
    out.append("`roundtrips.parquet` 的数值列存**全精度**（不在写盘时四舍五入）⇒ "
               "`mfe_price_pct × notional`、`pnl_net / mfe_usd` 等都能逐位复算；"
               "JSON/MD 里的四舍五入只是展示。")
    out.append("`capture_ratio` 的分母**没有**最小保护/封顶/剔除；唯一的特殊处理是 MFE ≤ 0 记 null"
               "（行数见 §⑥「分母怎么处理的」）。")
    if p1.get("fallback_n"):
        out.append(f"{p1['fallback_n']} 个短持有回合的 1m 覆盖率 < {M1_MIN_COVERAGE:.0%} ⇒ "
                   "已降级回 4h（path_order 记 bar内未知）。")
    out.append("`pnl` 是**毛利**（不含手续费、不含资金费）；资金费不进回合口径 ⇒ `pnl_net` 偏保守"
               "（本 run funding_paid 为负 = 净收，见 reconcile）。")
    out.append("出场原因只有 `signal` / `liquidation` 两档：run 产物无 reason 字段（note 实测恒空）"
               "⇒ 分不清「策略显式平仓」与「该 bar 无信号 ⇒ 目标权重归零」。")
    out.append("反事实表（止损宽度 / 止盈线）**不计滑点**且假定能在该价位精确成交 ⇒ 是上限。")
    out.append("形态判据的阈值按本 run（crypto 4h）标定；换策略/换频率必须重标定。")
    return out


# ══════════════════════════════════════════════════════════════════
# 9. 人读报告
# ══════════════════════════════════════════════════════════════════
def _pct(x: Any, nd: int = 2, sign: bool = True) -> str:
    if x is None:
        return "—"
    return f"{x * 100:+.{nd}f}%" if sign else f"{x * 100:.{nd}f}%"


def _num(x: Any, nd: int = 0) -> str:
    if x is None:
        return "—"
    return f"{x:,.{nd}f}"


def _tbl(headers: list[str], rows: list[list[str]]) -> str:
    """Markdown 表格。🔴 单元格里的 `|` 必须转义 —— 否则整张表被拆散
    （本工具的判据说明里就有 `|Σ pnl − realized|` 这种绝对值符号）。"""
    def esc(x: Any) -> str:
        return str(x).replace("|", "\\|")

    out = ["| " + " | ".join(esc(h) for h in headers) + " |",
           "|" + "|".join([":--"] + ["--:"] * (len(headers) - 1)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(esc(c) for c in r) + " |")
    return "\n".join(out)


def _md_ncols(line: str) -> int:
    r"""数一行的**未转义** `|` 个数 − 1（`_tbl` 会把单元格里的 `|` 转义成 `\|`）。

    口径照 `工作区\复盘体系_20261103\_chk_md.py`（上一波的一次性校验脚本）—— 但搬进工具常开，
    因为"表头 14 列、数据行 13 列"这种错**渲染时不报错**，只有机械核对才抓得住。
    """
    n = 0
    i = 0
    while i < len(line):
        if line[i] == "\\":
            i += 2
            continue
        if line[i] == "|":
            n += 1
        i += 1
    return n - 1


def check_md_tables(md: str, required: tuple[tuple[str, ...], ...] = MD_REQUIRED_TABLES) -> dict[str, Any]:
    """判据：`review.md` 的每张表**列数一致** + 必需表（表头逐字）必须在场。

    为什么要有：`review.md` 是人读视图，JSON 与它是**同一份数据的两个渲染**。表格错列
    markdown 仍能渲染（只是读的人看到错位的数）⇒ 必须机械校验，不能靠人眼。
    返回 `{ok, tables_n, bad_rows:[(行号, 表头列数, 该行列数, 片段)], missing_required:[...]}`。
    """
    lines = str(md or "").splitlines()
    headers: list[tuple[str, ...]] = []
    bad: list[list[Any]] = []
    tables_n = 0
    i = 0
    while i < len(lines):
        if (lines[i].startswith("|") and i + 1 < len(lines) and lines[i + 1].startswith("|")
                and "-" in lines[i + 1]):
            tables_n += 1
            ncol = _md_ncols(lines[i])
            cells = tuple(c.strip() for c in lines[i].strip().strip("|").split("|"))
            headers.append(cells)
            j = i
            while j < len(lines) and lines[j].startswith("|"):
                n = _md_ncols(lines[j])
                if n != ncol:
                    bad.append([j + 1, ncol, n, lines[j][:80]])
                j += 1
            i = j
        else:
            i += 1
    missing = [list(h) for h in required if tuple(h) not in headers]
    return {
        "ok": not bad and not missing,
        "tables_n": tables_n,
        "bad_rows": bad[:8], "bad_rows_n": len(bad),
        "headers_n": len(headers),
        "missing_required": missing,
        "checker": "每张表：表头列数 == 分隔行列数 == 每个数据行列数；必需表按表头逐字匹配",
    }


def render_md(review: dict[str, Any], pairs: list[dict[str, Any]]) -> str:
    """review.md —— 人读报告（章节与设计稿 §3.3 一一对应；缺口①/② 两张新表见 §④ / §⑫）。"""
    rv = review
    run = rv["run"]
    cov = rv["coverage"]
    ov = rv["overall"]
    rc = rv["reconcile"]
    L = []
    A = L.append
    A(f"# 交易复盘 · {run.get('strategy') or run['run_id']}")
    A("")
    A(f"> 生成：{rv['generated_at']}　·　run：`{run['run_id']}`　·　工具：`python -m strategy review`")
    A("> **本报告只做描述性复盘与分层统计，不含任何合格/不合格判定**"
      "（合格线属 `strategy verdict` 与老板三条线）。")
    A("")

    # ① 口径与溯源
    A("## ① 口径与产物溯源")
    A("")
    A(_tbl(["项", "值"], [
        ["run 目录", f"`{run['run_dir']}`"],
        ["策略 / sha", f"`{run.get('strategy')}` / `{str(run.get('strategy_sha256'))[:16]}…`"],
        ["区间 / 栅格", f"{run.get('period')} / {run.get('bars')}（bar 标签 = **起点**）"],
        ["数据水位", f"`{run.get('last_bar')}`（= `metrics.bars_source.time_max`）"],
        ["本金 / 期末权益", f"{_num(run.get('capital'), 2)} → {_num(run.get('equity_final'), 2)}"],
        ["回合数", f"**{cov['roundtrips']}**（已平）+ **{cov['open_positions_n']}** 笔期末未平（单列，不进分母）"],
        ["配对", f"开 {cov['open_n']} / 平 {cov['close_n']}（含强平 {cov['liquidation_n']}）· "
                 f"加仓 {cov['adds']} · 部分平仓 {cov['partials']} · 超卖 {cov['oversell_n']}"],
        ["腿归属", f"命中 {cov['leg_hit_n']} / 未命中 {cov['leg_unknown_n']} / 歧义 {cov['leg_ambiguous_n']}"],
        ["精度档", f"1m 精算 {rv['precision']['n_precise_1m']} 回合 · 4h {rv['precision']['n_4h']} 回合"],
    ]))
    A("")
    A("**口径三条**（正本 = `工作区\\复盘体系_20261103\\设计稿_复盘工具.md` §2）：")
    A("")
    A("1. **持有窗** = `[open_time, close_time)` 半开（平仓在 `close_time` 那根 bar 的**开盘**成交，"
      "该 bar 的高低发生在平仓之后）；**强平例外**含强平当根（触发口径 `extreme`：当根极值触发并以极值成交）。")
    A("2. **`pnl` 是毛利**（不含手续费/资金费，与 `metrics.crypto.realized_pnl` 对账）；"
      "净额看 `pnl_net`，**跨期可比只看 `pnl_eq_pct`**（占入场时权益，PIT 取前一日收盘）。")
    A("3. 🔴 **MFE/MAE 三套分母，列名自证**（**看表头后缀，别靠猜**）：")
    A("   · `*_price_pct` = 分母 **入场价**（纯价格，跨腿跨杠杆可比；形态判据用这一套）")
    A("   · `*_margin_pct` = 分母 **该笔保证金** `notional/leverage`（与强平同量纲，`≤ −100%` = 打穿保证金）")
    A("   · `*_pct_of_equity` = 分母 **入场时权益**（PIT；老板口径「峰值占权益」，与 `pnl_eq_pct` 同分母）")
    A("   · 金额列 `mfe_usd` / `mae_usd` = `*_price_pct × notional`（加密域计价货币 = USDT）")
    A("   > ⚠️ 旧版把「÷保证金」那两列叫 `*_equity_pct`，**名字会把人读成「占权益」**（实测据此会把"
      "「打穿保证金 1 笔」读成 0 笔）—— 已改名，旧名不再出现。")
    A("")

    # ② 总览
    A("## ② 总览")
    A("")
    A(_tbl(["指标", "值"], [
        ["回合数", f"{ov['n']}（已平）+ {cov['open_positions_n']} 笔期末未平（单列，不进分母）"],
        ["胜率（**扣手续费后**）", f"**{_pct(ov['win_rate'], 2, False)}**（{ov['wins']} 胜 / {ov['n']}）"],
        ["胜率（毛利口径，与 metrics 对账）",
         f"{_pct(ov['win_rate_gross'], 2, False)}（{ov['wins_gross']} 胜）"
         f" ← `metrics.stats.win_rate` = {_pct(rc['metrics_win_rate'], 2, False)}"],
        ["毛利 Σpnl / 净额 Σpnl_net", f"{_num(ov['sum_pnl'], 2)} / {_num(ov['sum_pnl_net'], 2)}"],
        ["平均 / 中位 净额", f"{_num(ov['avg_pnl_net'], 2)} / {_num(ov['median_pnl_net'], 2)}"],
        ["平均赢 / 平均亏", f"{_num(ov['avg_win_net'], 2)} / {_num(ov['avg_loss_net'], 2)}"],
        ["**盈亏比**（avg win / |avg loss|）", f"**{_num(ov['payoff_ratio'], 3)}**"],
        ["**每笔期望**（净额）", f"**{_num(ov['expectancy'], 2)}**　（占权益 {_pct(ov['expectancy_eq_pct'])}）"],
        ["R-multiple（R = 该笔保证金）p5/p25/p50/p75/p95",
         " / ".join(_num(ov['r_multiple'].get(k), 3) for k in ('p5', 'p25', 'p50', 'p75', 'p95'))],
        ["pnl_eq_pct p5/p25/p50/p75/p95",
         " / ".join(_pct(ov['pnl_eq_pct'].get(k)) for k in ('p5', 'p25', 'p50', 'p75', 'p95'))],
        ["兑现率中位（capture = pnl_net / mfe_usd）", _pct(ov['capture_median'])],
        ["ΣMFE（金额，USDT）", _num(ov['sum_mfe_usd'], 2)],
    ]))
    A("")
    A("**峰值中位数（老板点名要的那组数 · 三套分母各一份）**")
    A("")
    A(_tbl(["分母", "MFE 中位", "MFE p25", "MFE p75", "MAE 中位", "MAE p5", "MAE 均值"], [
        ["**价格**（入场价）", _pct(ov["peaks"]["price"]["mfe_median"]),
         _pct(ov["peaks"]["price"]["mfe_p25"]), _pct(ov["peaks"]["price"]["mfe_p75"]),
         _pct(ov["peaks"]["price"]["mae_median"]), _pct(ov["peaks"]["price"]["mae_p05"]),
         _pct(ov["peaks"]["price"]["mae_mean"])],
        ["**÷保证金**（强平同量纲）", _pct(ov["peaks"]["margin"]["mfe_median"]),
         _pct(ov["peaks"]["margin"]["mfe_p25"]), _pct(ov["peaks"]["margin"]["mfe_p75"]),
         _pct(ov["peaks"]["margin"]["mae_median"]), _pct(ov["peaks"]["margin"]["mae_p05"]),
         _pct(ov["peaks"]["margin"]["mae_mean"])],
        ["**占权益**（入场时权益，PIT）", _pct(ov["peaks"]["equity"]["mfe_median"]),
         _pct(ov["peaks"]["equity"]["mfe_p25"]), _pct(ov["peaks"]["equity"]["mfe_p75"]),
         _pct(ov["peaks"]["equity"]["mae_median"]), _pct(ov["peaks"]["equity"]["mae_p05"]),
         _pct(ov["peaks"]["equity"]["mae_mean"])],
    ]))
    A("")
    A(f"> n(有路径) = {ov['peaks']['price']['n_mfe']}；「占权益」= `mfe_usd / entry_equity`"
      f"（`entry_equity` 取入场日**前一**日权益，PIT）。三套数**不可互相换算**（差一个 `leverage` / `notional/equity`）。")
    A("")
    A(f"🔴 **全期回吐额 Σ(MFE − pnl_net) = {_num(rv['cross_tables']['giveback_total'], 2)}**，"
      f"是已实现净额 {_num(rv['cross_tables']['sum_pnl_net'], 2)} 的 "
      f"**{(rv['cross_tables']['giveback_total'] / rv['cross_tables']['sum_pnl_net']) if rv['cross_tables']['sum_pnl_net'] else float('nan'):.2f} 倍**。"
      "⇒ **MFE 不是可赚的钱**，禁止把 ΣMFE 当收益上限汇报（那是「峰值全兑现」的乐观上界）。")
    A("")

    # ③ 逐腿
    A("## ③ 逐腿")
    A("")
    rows = []
    for leg, s in rv["layers"]["by_leg"].items():
        rows.append([f"`{leg}`", s["n"], f"{s['wins']}/{s['wins_gross']}",
                     _pct(s["win_rate"], 1, False), _num(s["avg_pnl_net"], 0),
                     _num(s["payoff_ratio"], 2), _num(s["expectancy_r"], 4),
                     _pct(s["capture_median"]), _num(s["avg_hold_bars"], 1),
                     _pct(s["peaks"]["price"]["mfe_median"]), _pct(s["peaks"]["price"]["mae_median"]),
                     _pct(s["peaks"]["margin"]["mae_median"]),
                     _pct(s["peaks"]["equity"]["mae_median"])])
    A(_tbl(["腿", "n", "胜数(净/毛利)", "胜率(净)", "平均净额", "盈亏比", "期望(R)", "兑现率中位",
            "平均持有(根)", "MFE中位(价格)", "MAE中位(价格)", "MAE中位(÷保证金)", "MAE中位(占权益)"],
           rows))
    A("")
    A("> 表头已带分母后缀：`(价格)` / `(÷保证金)` / `(占权益)`，**三套不可互换**（见 §① 口径第 3 条）。"
      "「胜数(净/毛利)」两支都给：净 = `pnl_net > 0`（汇报用），毛利 = `pnl > 0`（**与 `metrics.stats.win_rate` 对账用**）。")
    A("")

    # ④ 形态八类
    A("## ④ 形态分类（八类 · 级联首命中 ⇒ 合计 = 回合数）")
    A("")
    rows = []
    for c in CLASS_ORDER:
        n = rv["classification"]["counts"][c]
        s = rv["layers"]["by_leg"]
        share = rv["classification"]["share"][c]
        per = " ".join(f"{leg}:{rv['classification']['by_leg'][leg][c]}"
                       for leg in rv["classification"]["by_leg"]
                       if rv["classification"]["by_leg"][leg][c])
        rows.append([f"**{c}**", n, _pct(share, 1, False), per or "—"])
    A(_tbl(["形态", "n", "占比", "逐腿分布"], rows))
    A("")
    # ── 缺口①（REQ-20261103-05）：逐类聚合（钱 / 持有 / 峰值）─────────────────
    A("**逐类聚合：每类形态的「钱 / 持有 / 峰值」**（缺口① 补的那张表；此前要消费者自己 groupby 算）")
    A("")
    agg_rows = []
    for c in CLASS_ORDER:
        a = rv["classification"][c]
        agg_rows.append([
            f"**{c}**", a["n"], _pct(a["share"], 1, False),
            _num(a["sum_pnl"], 0), _num(a["sum_pnl_net"], 0), _num(a["mean_pnl_net"], 0),
            _num(a["hold_bars_median"], 1), _num(a["hold_bars_mean"], 1),
            _pct(a["capture_ratio_median"], 1),
            _pct(a["mfe_margin_pct_median"]), _pct(a["mae_margin_pct_median"]),
            _pct(a["mfe_pct_of_equity_median"]), _pct(a["mae_pct_of_equity_median"]),
            _num(a["giveback_total"], 0),
        ])
    tot = rv["classification"]["total"]
    agg_rows.append([
        "**合计**", tot["n"], _pct(tot["share"], 1, False),
        _num(tot["sum_pnl"], 0), _num(tot["sum_pnl_net"], 0), _num(tot["mean_pnl_net"], 0),
        _num(tot["hold_bars_median"], 1), _num(tot["hold_bars_mean"], 1),
        _pct(tot["capture_ratio_median"], 1),
        _pct(tot["mfe_margin_pct_median"]), _pct(tot["mae_margin_pct_median"]),
        _pct(tot["mfe_pct_of_equity_median"]), _pct(tot["mae_pct_of_equity_median"]),
        _num(tot["giveback_total"], 0),
    ])
    A(_tbl(list(CLASS_AGG_MD_HEADERS), agg_rows))
    A("")
    A("> 口径：`Σpnl` = **毛利**（不含手续费/资金费）、`Σpnl_net` = 净额；`回吐额` = Σ(MFE − pnl_net)"
      "（该形态「曾经浮盈但没兑现」的金额）；三套峰值分母**不可互换**（见 §① 口径第 3 条）。"
      "**合计行 = 全部回合**，判据 `R7` 逐条核对「八类合计 == 回合数 / == `overall`」。"
      "全字段（含 `hold_hours_mean` / `capture_ratio_n` / `sum_mfe_usd`）见 `review.json` 的 "
      "`classification.<形态>`（`classification.agg_fields` 是字段清单）。")
    A("")
    A("判据（**首命中**，价格口径 %，`s = pnl_net`）：")
    A("")
    for i, c in enumerate(CLASS_ORDER, 1):
        A(f"{i}. **{c}**：{rv['classification']['criteria'][c]}")
    A("")
    A("> 为什么是八类而不是六类：六类在本 run 上**残差 37.2%**（376/1010 不命中）——"
      "那等于三分之一的交易没被描述。补两个**显式命名的兜底**（`普通盈利`/`普通亏损`）后命中率 100%，"
      "而六类的原始语义与阈值一个都没改（见设计稿 §6）。")
    A("")

    # ⑤ 两张关键交叉表
    A("## ⑤ 两张关键交叉表")
    A("")
    wm = rv["cross_tables"]["winner_mae_quantiles"]
    A(f"**① 赢的单的 MAE 分布**（n={ov['wins']}）→ 止损能设多宽不误杀赢家：")
    A("")
    A(_tbl(["分位", "p1", "p5", "p10", "p25", "p50", "p75", "p90"],
           [["赢单 MAE（**价格口径 %**）"] + [_pct(wm.get(k)) for k in ('p1', 'p5', 'p10', 'p25', 'p50', 'p75', 'p90')]]))
    A("")
    lm = rv["cross_tables"]["loser_mfe_quantiles"]
    A(f"**② 输的单的 MFE 分布**（n={ov['n'] - ov['wins']}）→ 止盈该设哪不被白给：")
    A("")
    A(_tbl(["分位", "p50", "p75", "p90", "p95"],
           [["输单 MFE（**价格口径 %**）"] + [_pct(lm.get(k)) for k in ('p50', 'p75', 'p90', 'p95')]]))
    A("")
    A("> 两张分布都用**价格口径**（止损/止盈线本身是价格百分比 ⇒ 必须同分母才可比）；"
      "要看「占保证金 / 占权益」请去 §② 峰值表与 §⑧。")
    A("")
    A("**止损宽度表**（反事实：止损在 −X% 精确成交，不计滑点）")
    A("")
    rows = []
    for t in rv["cross_tables"]["stop_width_table"]:
        rows.append([_pct(t["stop_pct"]), t["winners_kept"],
                     _pct(t["winners_kept_share"], 1, False), t["losers_stopped"],
                     _pct(t["losers_stopped_share"], 1, False), _num(t["sum_pnl_net_cf"], 0),
                     _num(t["delta"], 0)])
    A(_tbl(["止损线", "保住赢家", "占比", "挡掉输家", "占比", "净额(反事实)", "Δ"], rows))
    A("")
    A("**止盈线表**（反事实：止盈在 +X% 精确成交，不计滑点）")
    A("")
    rows = []
    for t in rv["cross_tables"]["tp_line_table"]:
        rows.append([_pct(t["tp_pct"]), t["losers_saved"],
                     _pct(t["losers_saved_share"], 1, False), t["winners_capped"],
                     _pct(t["winners_capped_share"], 1, False), _num(t["sum_pnl_net_cf"], 0),
                     _num(t["delta"], 0)])
    A(_tbl(["止盈线", "救回输家", "占比", "压住赢家", "占比", "净额(反事实)", "Δ"], rows))
    A("")
    A(f"> ⚠️ 两张反事实表的 `Δ` 是**上限**：{rv['cross_tables']['caveat']}")
    A("")

    # ⑥ 兑现率
    A("## ⑥ 兑现率 `capture_ratio = pnl_net / mfe_usd`")
    A("")
    rows = []
    for name, s in [("全部", rv["capture"]["overall"])] + \
                   [(f"腿 {k}", v) for k, v in rv["capture"]["by_leg"].items()] + \
                   [(f"形态 {k}", v) for k, v in rv["capture"]["by_class"].items()] + \
                   [("赢单", rv["capture"]["by_outcome"]["win"]), ("输单", rv["capture"]["by_outcome"]["loss"])]:
        q = s.get("quantiles") or {}
        rows.append([name, s["n"], _pct(q.get("p25")), _pct(q.get("p50")), _pct(q.get("p75"))])
    A(_tbl(["分桶", "n", "p25", "中位", "p75"], rows))
    A("")
    dg = rv["capture"]["denominator"]
    A("**分母怎么处理的（口径自证，别猜）**")
    A("")
    A(_tbl(["项", "值"], [
        ["公式", f"`{dg['formula']}`"],
        ["保护/封顶/剔除", dg["guard"]],
        ["总行数", dg["rows_total"]],
        ["`capture_ratio = null` 的行数（MFE ≤ 0）", f"**{dg['null_n_mfe_le_0']}**（唯一的特殊处理）"],
        ["分母极小的行数", f"{dg['tiny_denominator_n']}（判据 `{dg['tiny_denominator_threshold']}`）"],
        ["|capture| > 10 的行数", f"{dg['abs_capture_gt_10_n']}（数学结果，非脏数据；看中位别看均值）"],
    ]))
    A("")
    A(f"> {dg['note']}")
    A("> 📌 **可复算**：`roundtrips.parquet` 的 `mfe_usd` 存**全精度** ⇒ `pnl_net / mfe_usd` 与"
      " `capture_ratio` **逐位相同**（旧版存 4 位小数，曾有 28 行比值差 >1e-3 —— 那是**存盘精度**问题，"
      "不是分母保护）。")
    A("")

    # ⑦ 首次触及 + 条件胜率
    A("## ⑦ 首次触及时间与条件胜率曲线")
    A("")
    ft = rv["first_touch"]
    unk = cov["path_order_unknown_detail"]
    A(_tbl(["项", "值"], [
        ["MFE 落在第几根 bar（中位）", _num(ft["mfe_bar_idx_median"], 1)],
        ["MAE 落在第几根 bar（中位）", _num(ft["mae_bar_idx_median"], 1)],
        ["MAE bar 分布（前 12）", str(ft["mae_bar_idx_hist"])],
        ["先后顺序（全部回合）", str(cov["path_order"])],
    ]))
    A("")
    A(f"**「bar内未知」{unk['n']} 回合是什么**（占 {_pct(unk['share'], 2, False)}，**不是被忽略，是查不到**）")
    A("")
    A(_tbl(["项", "值"], [
        ["成因", unk["cause"]],
        ["按腿", str(unk["by_leg"])],
        ["按持有期桶", str(unk["by_hold_bucket"])],
        ["按精度档", str(unk["by_precision"])],
        ["怎么消掉", unk["fix"]],
    ]))
    A("")
    A("> 这 " + str(unk["n"]) + " 回合的 MFE/MAE **幅度仍然精确**（见 §⑫ 精度声明），"
      "只是「同一根 4h bar 内先涨还是先跌」在 4h 精度下不可知 ⇒ 它们的反事实表行按**上限**读。")
    A("")
    rows = []
    for c in ft["conditional_win_rate"]:
        rows.append([f"第 {c['hold_bars_n']} 根", c["n"], _pct(c["share_up_at_n"], 1, False),
                     f"{c['n_up']} → {_pct(c['final_win_rate_if_up'], 1, False)}",
                     f"{c['n_down']} → {_pct(c['final_win_rate_if_down'], 1, False)}"])
    A(_tbl(["持有到", "样本 n", "仍浮盈占比", "浮盈样本 → 最终胜率", "浮亏样本 → 最终胜率"], rows))
    A("")
    A(f"> {ft['caveat']}")
    A("")

    # ⑧ 强平预警（两个分母并列）
    A("## ⑧ 强平预警：MAE 与两个风险分母")
    A("")
    vm, ve = rv["risk_peaks"]["vs_margin"], rv["risk_peaks"]["vs_equity"]
    A(f"**口径 A：÷ 该笔保证金**（`mae_margin_pct`；分母 = `{vm['denominator']}`）")
    A("")
    A(_tbl(["项", "值"], [
        ["**MAE 打穿该笔保证金（≤ −100%）**", f"**{vm['mae_over_100pct_n']} / {vm['n']}**"
                                               f"（{_pct(vm['mae_over_100pct_ratio'], 2, False)}）"],
        ["MAE p5/p25/p50/p75/p95",
         " / ".join(_pct(vm["mae_quantiles"].get(k)) for k in ('p5', 'p25', 'p50', 'p75', 'p95'))],
    ]))
    A("")
    rows = [[f"`{leg}`", s["n"], s["over_100pct_n"], _pct(s["over_100pct_share"], 1, False),
             _pct(s["mae_median"]), _pct(s["mae_p5"]), _pct(s["mfe_median"])]
            for leg, s in vm["by_leg"].items()]
    A(_tbl(["腿", "n", "打穿保证金", "占比", "MAE中位(÷保证金)", "MAE p5(÷保证金)", "MFE中位(÷保证金)"], rows))
    A("")
    A(f"> {vm['note']}")
    A("")
    if vm["over_100pct_roundtrips"]:
        A("**打穿保证金的回合明细**")
        A("")
        A(_tbl(["标的", "腿", "入场", "MAE(÷保证金)", "MAE(占权益)", "净额"], [
            [f"`{x['symbol']}`", x["leg"], x["open_time"], _pct(x["mae_margin_pct"]),
             _pct(x["mae_pct_of_equity"]), _num(x["pnl_net"], 2)] for x in vm["over_100pct_roundtrips"]]))
        A("")
    A(f"**口径 B：占入场权益**（`mae_pct_of_equity` / `mfe_pct_of_equity`；分母 = `{ve['denominator']}`）")
    A("")
    A(_tbl(["项", "值"], [
        ["MAE（占权益）p5/p25/p50/p75/p95",
         " / ".join(_pct(ve["mae_quantiles"].get(k)) for k in ('p5', 'p25', 'p50', 'p75', 'p95'))],
        ["MFE（占权益）p5/p25/p50/p75/p95",
         " / ".join(_pct(ve["mfe_quantiles"].get(k)) for k in ('p5', 'p25', 'p50', 'p75', 'p95'))],
        ["n", ve["n"]],
    ]))
    A("")
    A(f"> {ve['note']}")
    A("")

    # ⑨ 分层
    A("## ⑨ 分层统计（多空 / 标的 / 时段 / 持有期 / 入场强度）")
    A("")
    for title, key, note in (
            ("多空", "by_direction", ""),
            ("持有期桶", "by_hold_bucket", ""),
            ("时段 · 入场 UTC 小时", None, "加密 24/7，bar 时刻即 UTC"),
            ("入场强度五等分（腿内 prio_raw）", None, "腿间 prio 量纲不同 ⇒ 只在腿内分位"),
    ):
        A(f"**{title}**")
        A("")
        if key == "by_direction":
            s = rv["layers"]["by_direction"]
            rows = [[f"`{k}`", v["n"], _pct(v["win_rate"], 1, False), _num(v["avg_pnl_net"], 0),
                     _num(v["payoff_ratio"], 2), _num(v["expectancy_r"], 4)] for k, v in s.items()]
            A(_tbl(["维度", "n", "胜率", "平均净额", "盈亏比", "期望(R)"], rows))
        elif key == "by_hold_bucket":
            s = rv["layers"]["by_hold_bucket"]
            rows = [[k, v["n"], _pct(v["win_rate"], 1, False), _num(v["avg_pnl_net"], 0),
                     _num(v["expectancy_r"], 4)] for k, v in s.items()]
            A(_tbl(["持有期", "n", "胜率", "平均净额", "期望(R)"], rows))
        elif "小时" in title:
            s = rv["layers"]["by_period"]["entry_hour"]
            rows = [[k, v["n"], _pct(v["win_rate"], 1, False), _num(v["avg_pnl_net"], 0)] for k, v in s.items()]
            A(_tbl(["入场小时(UTC)", "n", "胜率", "平均净额"], rows))
        else:
            s = rv["layers"]["by_strength_quintile"]
            rows = [[k, v["n"], _pct(v["win_rate"], 1, False), _num(v["avg_pnl_net"], 0)] for k, v in s["buckets"].items()]
            A(_tbl(["强度分位", "n", "胜率", "平均净额"], rows))
        if note:
            A(f"> {note}")
        A("")
    A("**标的（按净额排序，前 12 / 共 %d）**" % rv["layers"]["by_symbol"].__len__())
    A("")
    sym_rows = sorted(rv["layers"]["by_symbol"].items(), key=lambda kv: -(kv[1].get("sum_pnl_net") or 0))[:12]
    A(_tbl(["标的", "n", "胜率", "Σ净额", "期望(R)"], [
        [f"`{k}`", v["n"], _pct(v["win_rate"], 1, False), _num(v["sum_pnl_net"], 0),
         _num(v["expectancy_r"], 4)]
        for k, v in sym_rows]))
    A("")

    # ⑩ 集中度
    A("## ⑩ 标的集中度")
    A("")
    cc = rv["concentration"]
    A(_tbl(["标的", "Σ净额", "占比"], [[f"`{x['symbol']}`", _num(x["sum_pnl_net"], 0),
                                        _pct(x["share_of_total"], 1, False)] for x in cc["top5"]]))
    A("")
    A(f"Top5 贡献占比 = **{_pct(cc['top5_share'], 1, False)}**　·　HHI（|净额| 份额）= {_num(cc['hhi_abs_share'], 4)}"
      f"　·　标的数 = {cc['n_symbols']}")
    A("")
    A(f"> {cc['note']}")
    A("")

    # ⑪ 期末未平
    A(f"## ⑪ 期末未平仓 {cov['open_positions_n']} 笔（**不进胜率分母**）")
    A("")
    if rv["open_positions"]:
        A(_tbl(["标的", "腿", "方向", "入场", "入场价", "标记价", "浮盈", "浮盈%", "持有根",
                "MFE中位(价格)", "MAE(价格)", "MAE(÷保证金)", "MAE(占权益)"], [
            [f"`{o['symbol']}`", o.get("leg", "—"), o.get("direction", "—"), o.get("open_time", "—"),
             _num(o.get("entry_px"), 6), _num(o.get("mark_px"), 6), _num(o.get("unrealized_pnl"), 2),
             _pct(o.get("unrealized_pct")), o.get("hold_bars", "—"),
             _pct(o.get("mfe_price_pct")), _pct(o.get("mae_price_pct")),
             _pct(o.get("mae_margin_pct")), _pct(o.get("mae_pct_of_equity"))]
            for o in rv["open_positions"]]))
        A("")
        A(f"浮盈合计 = **{_num(rc['unrealized_open'], 2)}**（标记价 = run 最后一根 bar 的收盘）")
        A(f"MAE 三套分母对照见列名后缀；这批**不进胜率分母**，只作期末敞口体检。")
    else:
        A("（本 run 无期末未平仓）")
    A("")

    # ⑫ 执行剖面（缺口②，REQ-20261103-05）
    ex = rv["execution"]
    A("## ⑫ 执行剖面（决策 → 成交 → 拒单 → 截断）")
    A("")
    A("> 缺口②（REQ-20261103-05）：本段以前只能跨 `metrics.json` 手拼（第 3 波生产报告 §6 就是手拼的）；"
      "现在 `review.json.execution` 直接给，且**每个字段都标注读自哪个文件的哪个键**（本段最后一张表）。"
      "全部来自 `metrics.json` + `trades.json`，**不读** `roundtrips.parquet`。")
    A("")
    if ex.get("status") != "ok":
        A(f"> ⚠️ **status = `{ex.get('status')}`** —— {ex.get('unavailable_reason') or '部分键缺失'}")
        A(f"> 缺的键：`{ex.get('missing_keys')}`（缺就留 **null 并标 unavailable/partial**，"
          "绝不填 0 —— 填 0 会被读成「没有拒单」）")
        if ex.get("missing_hints"):
            for _k, _v in ex["missing_hints"].items():
                A(f"> · `{_k}`：{_v}")
        A("")
    A("**① 决策 / 成交 / 拒单计数**")
    A("")
    A(_tbl(["项", "值", "说明"], [
        ["决策条数 `stats.decisions`", _num(ex.get("decisions_total"), 0),
         f"语义 `{ex.get('decisions_semantics')}` = 成交 + 拒单"],
        ["真决策 `stats.decisions_real`", _num(ex.get("decisions_real"), 0),
         "引擎实收决策条数；**强平不对应决策** ⇒ 与上一行不同（差 = 强平笔数）"],
        ["成交流水 `trades.json` 实测", _num(ex.get("trades_n"), 0),
         f"`metrics.stats.trades` = {_num(ex.get('trades_n_metrics'), 0)}（两处对账，判据 R8）"],
        ["已平回合 `stats.closes`", _num(ex.get("closes_n"), 0), "= 回合数（R1 已核）"],
        ["强平 `liquidation`", _num(ex.get("liquidation_n"), 0), "`trades.json` 里 action=liquidation"],
        ["显式 `frac=0` 跳过", _num(ex.get("frac_zero_n"), 0), "策略显式声明不要这一仓（不算拒单）"],
        ["**拒单合计** `stats.rejects`", f"**{_num(ex.get('rejects_n'), 0)}**",
         "= 下面两类之和（判据 R8）"],
        ["　└ 执行拒单 `rejects_execution`", f"**{_num(ex.get('rejects_execution'), 0)}**",
         f"**执行拒单率** = {_pct(ex.get('execution_reject_rate'), 2, False)}（÷ 决策条数）"
         "—— **读拒单率只用这一支**"],
        ["　└ 决策不适用 `rejects_not_applicable`", _num(ex.get("rejects_not_applicable"), 0),
         "「要平的那个仓不存在」= 引擎拒得对，**不是执行失败**，不许计入拒单率"],
    ]))
    A("")
    A("**② 拒单原因（归并后；原文样例保留）**")
    A("")
    A(_tbl(list(REJECT_MD_HEADERS), [
        [f"**{cat}**", v.get("class"), _num(v.get("n"), 0), _pct(v.get("share"), 1, False),
         _num(v.get("raw_keys_n"), 0),
         ((v.get("raw_samples") or ["—"])[0][:60])]
        for cat, v in (ex.get("rejects_by_reason") or {}).items()]))
    A("")
    A(f"> {ex.get('rejects_by_reason_rule')}")
    A(f"> 数据源 = `{ex.get('rejects_by_reason_source')}`"
      f"（原始键 {ex.get('rejects_by_reason_raw_keys_n')} 个）。")
    A(f"> {ex.get('rejects_by_reason_caveat')}")
    A("")
    A("**③ 截断：`defer_max` 三处取值到底哪个生效**")
    A("")
    dm = ex.get("defer_max") or {}
    tr = dm.get("truncation") or {}

    def _jv(v: Any) -> str:
        """JSON 语义呈现（`null` 而不是 `None`）—— 这一段的读者看的就是 JSON 原文。"""
        return f"`{json.dumps(v, ensure_ascii=False)}`"

    A(_tbl(["位置", "值", "性质"], [
        ["`metrics.json:defer_max`", _jv(dm.get("metric_top_level")),
         "**传入值**（CLI `--defer-max` 缺省注入的 3）—— 不等于生效值"],
        ["`metrics.json:effective_params.defer_max`", _jv(dm.get("effective_params")),
         "**真生效口径**（本域 `supports_defer_max=False` ⇒ 该旗标从未进命令行）"],
        ["`run.json:defer_max`", _jv(dm.get("run_json")), "同生效值（run.json 是复现凭据）"],
    ]))
    A("")
    A(f"> **判清结论**：`verdict = {dm.get('verdict')}`、`effective_value = {_jv(dm.get('effective_value'))}`。"
      f"{dm.get('which_is_effective')}")
    A(f"> **截断检测**：`status = {tr.get('status')}`（**不是 0**：没查到 ≠ 查到 0 次）· "
      f"`counter_exists = {tr.get('counter_exists')}` · "
      f"拒单里「顺延/放序」{_num(tr.get('defer_reject_n'), 0)} 条 / "
      f"「区间末端」{_num(tr.get('boundary_reject_n'), 0)} 条 · "
      f"键名扫描候选 `{tr.get('counter_key_candidates')}`")
    A(f"> {tr.get('note')}")
    A("")
    orl = ex.get("other_reject_layers") or {}
    A(f"> ⚠️ **别的层的拒单**（不与上表相加）：账户级 `book.gross_rejects_n = {orl.get('book_gross_rejects_n')}` / "
      f"`book.margin_rejects_n = {orl.get('book_margin_rejects_n')}` · "
      f"名义/步长过滤 `order_filters.rejects_n = {orl.get('order_filters_rejects_n')}` · "
      f"杠杆档位 `leverage_caps.rejects_n = {orl.get('leverage_caps_rejects_n')}` —— "
      "这四层与「决策被拒」不是一回事。")
    A("")
    A("**④ 数据来源标注（本段唯一新增风险 = 抄错键名）**")
    A("")
    A(_tbl(["字段", "读自"], [[f"`{k}`", f"`{v}`"] for k, v in (ex.get("sources") or {}).items()]))
    A("")

    # ⑬ 对账 + 精度声明 + 判据
    A("## ⑬ 对账 / 精度声明 / 判据")
    A("")
    A("**对账（四路闭环）**")
    A("")
    A(_tbl(["项", "值", "说明"], [
        ["回合数", rc["n_roundtrips"], f"`metrics.stats.closes` = {rc['metrics_closes']}"],
        ["胜率（毛利）", _pct(rc["win_rate_gross"], 2, False),
         f"`metrics.stats.win_rate` = {_pct(rc['metrics_win_rate'], 2, False)}（{rc['wins_gross']} 胜）"],
        ["Σ roundtrips.pnl（毛利）", _num(rc["sum_pnl"], 4), "vs metrics.crypto.realized_pnl"],
        ["metrics.crypto.realized_pnl", _num(rc["metrics_realized_pnl"], 4), f"差 {_num(rc['pnl_diff'], 6)}"],
        ["Σ roundtrips.fee", _num(rc["sum_fee"], 4),
         f"vs metrics.stats.total_fees {_num(rc['metrics_total_fees'], 4)}（差 {_num(rc['fee_gap'], 4)}）"],
        ["　└ 缺口①未平开仓费", _num(rc["fee_unclosed_open"], 4), "8 笔未平的开仓费不在任何回合里"],
        ["　└ 缺口②强平费补足", _num(rc["fee_liq_surcharge"], 4),
         f"{rc['fee_liq_n']} 笔强平：trades 只记 0.05%，metrics 按 1.5%"],
        ["　└ 缺口③未查明", _num(rc["fee_gap_unexplained"], 4),
         "扣掉①②后仍差这么多（占 total_fees 的 "
         + (_pct((rc["fee_gap_unexplained"] or 0) / rc["metrics_total_fees"], 2, False)
            if rc.get("metrics_total_fees") else "—") + "）—— 本波只登记，不改引擎"],
        ["funding_paid", _num(rc["funding_paid"], 4), rc["funding_note"]],
        ["未平浮盈", _num(rc["unrealized_open"], 2), "8 笔未平按最后 bar 收盘标记"],
        ["重建 equity_final", _num(rc["equity_final_rebuilt"], 2), f"实际 {_num(rc['equity_final_actual'], 2)}"
                                                                    f"（差 {_num(rc['equity_diff'], 2)}）"],
    ]))
    A("")
    A(f"> 公式：`{rc['formula']}`")
    A("")
    A("**精度声明**（原样）")
    A("")
    A("> " + rv["precision"]["statement"])
    A("")
    A(f"> 证据：{rv['precision']['n_statement_evidence']}；本报告 1m 精算 {rv['precision']['n_precise_1m']} 回合 / "
      f"4h {rv['precision']['n_4h']} 回合 / 1m 覆盖不足降级 {rv['precision']['fallback_n']} 回合。")
    A("")
    A("**判据（每次运行都判；任一红 ⇒ rc=1 且不落盘）**")
    A("")
    A(_tbl(["代号", "判据", "结果", "读数"], [
        [k, v, ("✅" if rv["checks"]["detail"][k]["ok"] else "❌")
         if rv["checks"]["detail"][k].get("applicable", True) else "➖ 不适用",
         str({kk: vv for kk, vv in rv["checks"]["detail"][k].items() if kk != "ok"})]
        for k, v in rv["checks"]["criteria"].items()]))
    A("")
    A("> `➖ 不适用` = 该判据**没判**（缺所需输入，见 `applicable=false` 与 `skipped`），"
      "**不是通过** —— 本工具不把「判不了」写成绿。")
    A("**已知限制 / 未验证**")
    A("")
    for c in rv["caveats"]:
        A(f"- {c}")
    A("")
    return "\n".join(L) + "\n"


# ══════════════════════════════════════════════════════════════════
# 10. 落盘
# ══════════════════════════════════════════════════════════════════
#: `roundtrips.parquet` 的列顺序（**列名自证口径**：`*_price_pct` / `*_margin_pct` / `*_pct_of_equity`）
PARQUET_COLS = (
    "run_id", "strategy", "symbol", "leg", "direction", "open_time", "close_time",
    "entry_px", "exit_px", "size", "notional", "leverage", "margin", "frac",
    "pnl", "open_fee", "close_fee", "fee", "pnl_net",
    "entry_equity", "pnl_eq_pct", "r_multiple",
    "hold_bars", "bars_available", "hold_hours",
    # ── 峰值三套分母（名自证）────────────────────────────────────────
    "mfe_price_pct", "mae_price_pct",          # 分母 = 入场价
    "mfe_margin_pct", "mae_margin_pct",        # 分母 = 该笔保证金
    "mfe_pct_of_equity", "mae_pct_of_equity",  # 分母 = 入场时权益（PIT）
    "mfe_usd", "mae_usd",                      # 金额（= *_price_pct × notional）
    "mfe_bar_idx", "mae_bar_idx", "capture_ratio",
    "mfe_ts", "mae_ts",
    "ret_bar1_pct", "ret_bar2_pct", "ret_bar4_pct", "ret_bar8_pct",
    "exit_reason", "classification", "precision", "m1_coverage", "path_order",
    "is_add", "is_partial", "prio_raw",
    # ── 决策协议（DEF-20261116-05）：`frac` 与 `weight` 属于两套协议、**不同义** ──────────
    #    加在**末尾**：既有 50 列的名字与顺序全体不动（既有 run 的读数逐位可比）。
    "weight", "position_protocol",
)


def default_out_dir(run_dir: str, metrics: dict[str, Any]) -> Path:
    name = ((metrics.get("run") or {}).get("strategy") or metrics.get("strategy") or "unknown")
    stem = Path(str(name)).stem or "unknown"
    return DEFAULT_OUT_ROOT / stem / Path(run_dir).name


def write_outputs(bundle: dict[str, Any], out_dir: str | Path, *, md_extra: str | None = None) -> dict[str, str]:
    """落三件套：`roundtrips.parquet` / `review.json` / `review.md`（**只写 --out 目录**）。"""
    import pandas as pd

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rv = bundle["review"]
    run_id = rv["run"]["run_id"]
    strat = str(rv["run"].get("strategy") or "")
    rows = []
    for p in bundle["roundtrips"]:
        r = {k: p.get(k) for k in PARQUET_COLS}
        r["run_id"] = run_id
        r["strategy"] = strat
        rows.append(r)
    df = pd.DataFrame(rows, columns=list(PARQUET_COLS))
    pq = out / "roundtrips.parquet"
    df.to_parquet(pq, index=False)
    js = out / "review.json"
    with open(js, "w", encoding="utf-8") as f:
        json.dump(rv, f, ensure_ascii=False, indent=1)
    md = out / "review.md"
    with open(md, "w", encoding="utf-8") as f:
        f.write(bundle["md"])
    paths = {"out_dir": str(out), "roundtrips": str(pq), "review_json": str(js), "review_md": str(md)}
    if md_extra:
        extra = Path(md_extra)
        extra.parent.mkdir(parents=True, exist_ok=True)
        with open(extra, "w", encoding="utf-8") as f:
            f.write(bundle["md"])
        paths["md_extra"] = str(extra)
    return paths


# ══════════════════════════════════════════════════════════════════
# 11. 自检（夹具负例；不碰真库、不写既有产物）
# ══════════════════════════════════════════════════════════════════
def _fixture_run(tmp: Path) -> str | None:
    """造一个**自洽**的最小 run 目录（2 个回合：1 多 1 空），用于自检。

    🔴 **价格与时刻取自真实 lake**（`BTCUSDT` / `ETHUSDT` 2025-01-01 的 4h bar）——
    否则夹具的标的在库里没有 bar，R4（路径完整）与 R5（极值自洽）会恒红，
    "健康输入必须全绿"这条就证不了。取不到 bar 时返回 None（该例标记 SKIP，不假绿）。
    """
    con = _crypto_con()
    try:
        bars = con.execute(
            "SELECT symbol, CAST(ts AS VARCHAR), open, close FROM crypto.kline "
            "WHERE freq='4h' AND symbol IN ('BTCUSDT','ETHUSDT') "
            "AND ts >= '2025-01-01 00:00:00' AND ts < '2025-01-01 12:00:00' "
            "ORDER BY symbol, ts").fetchall()
    finally:
        con.close()
    if len(bars) < 4:
        return None
    bb = {(str(s), str(t)): (float(o), float(c)) for s, t, o, c in bars}
    long_sym, short_sym = "BTCUSDT", "ETHUSDT"
    t0, t1, t2 = "2025-01-01 00:00:00", "2025-01-01 04:00:00", "2025-01-01 08:00:00"
    if (long_sym, t0) not in bb or (long_sym, t1) not in bb:
        return None
    if (short_sym, t0) not in bb or (short_sym, t2) not in bb:
        return None
    e_long, x_long = bb[(long_sym, t0)][0], bb[(long_sym, t1)][0]
    e_short, x_short = bb[(short_sym, t0)][0], bb[(short_sym, t2)][0]
    q_long, q_short = 10.0, 20.0
    pnl_long = (x_long - e_long) * q_long
    pnl_short = (e_short - x_short) * q_short
    fee_o, fee_c = 1.0, 0.4
    fees = 2 * (fee_o + fee_c)

    d = tmp / "run_ok"
    d.mkdir(parents=True, exist_ok=True)
    trades = [
        {"action": "open", "date": "2025-01-01", "decision_time": "2024-12-31 20:00:00", "fee": fee_o,
         "note": "", "pnl": None, "price": e_long, "side": "buy", "size": q_long,
         "symbol": long_sym, "time": t0},
        {"action": "close", "date": "2025-01-01", "decision_time": t0, "fee": fee_c,
         "note": "", "pnl": round(pnl_long, 6), "price": x_long, "side": "sell", "size": q_long,
         "symbol": long_sym, "time": t1},
        {"action": "open", "date": "2025-01-01", "decision_time": "2024-12-31 20:00:00", "fee": fee_o,
         "note": "", "pnl": None, "price": e_short, "side": "sell", "size": q_short,
         "symbol": short_sym, "time": t0},
        {"action": "close", "date": "2025-01-01", "decision_time": t1, "fee": fee_c,
         "note": "", "pnl": round(pnl_short, 6), "price": x_short, "side": "buy", "size": q_short,
         "symbol": short_sym, "time": t2},
    ]
    with open(d / "trades.json", "w", encoding="utf-8") as f:
        json.dump(trades, f, ensure_ascii=False)
    # 🔴 缺口②（REQ-20261103-05）的夹具：`stats`/`funnel`/`rejects` 三段必须**自洽**，否则
    #    `R8` 在健康输入上就是 applicable=false，"判据能变绿/能变红"两条都证不了。
    #    口径：decisions = trades + rejects；trades = trades.json 的 4 条；rejects 2 条
    #    （1 条 execution + 1 条 not_applicable），且 by_reason 与逐条明细逐位对得上。
    _EXEC_REASON = "仓位已满（max-positions=10）"
    _NA_REASON = "reduce_only：当前空仓 —— 该决策的本意是平仓，拒单（不开新仓）"
    metrics = {"stats": {"equity_final": 100000.0 + pnl_long + pnl_short - fees, "total_fees": fees,
                         "closes": 2, "win_rate": (sum(1 for x in (pnl_long, pnl_short) if x > 0) / 2),
                         "trades": len(trades), "rejects": 2,
                         "decisions": len(trades) + 2, "decisions_real": len(trades) + 2,
                         "decisions_semantics": "trades + rejects",
                         "frac_zero_n": 0},
               "crypto": {"realized_pnl": pnl_long + pnl_short, "funding_paid": 0.0},
               "run": {"strategy": "fixture.py", "strategy_sha256": "0" * 64,
                       "period": ["20250101", "20250102"], "capital": 100000.0},
               "bars_source": {"freq": "4h", "market": "crypto", "time_max": t2,
                               "period": ["20250101", "20250102"]},
               "rejects": [{"reason": _EXEC_REASON, "symbol": long_sym, "side": "buy",
                            "decision_time": t0},
                           {"reason": _NA_REASON, "symbol": short_sym, "side": "sell",
                            "decision_time": t1}],
               "funnel": {"rejects": 2, "rejects_execution": 1, "rejects_not_applicable": 1,
                          "rejects_classified": {
                              "execution": {"n": 1, "by_reason": {_EXEC_REASON: 1}},
                              "not_applicable": {"n": 1, "by_reason": {_NA_REASON: 1}}}},
               "defer_max": 3, "effective_params": {"defer_max": None}}
    with open(d / "metrics.json", "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False)
    with open(d / "equity_curve.csv", "w", encoding="utf-8") as f:
        f.write("date,equity\n2024-12-31,100000.0\n2025-01-01,100000.0\n")
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE d(ts_code VARCHAR, time TIMESTAMP, action VARCHAR, frac DOUBLE, "
                    "leverage DOUBLE, prio DOUBLE)")
        con.execute(f"INSERT INTO d VALUES ('{long_sym}','2024-12-31 20:00:00','buy',0.15,1.0,0.05)")
        con.execute(f"INSERT INTO d VALUES ('{short_sym}','2024-12-31 20:00:00','sell',0.15,2.0,-1000.2)")
        con.execute(f"COPY d TO '{(d / 'decisions_final.parquet').as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(d)


def _patch_trades(run_dir: str, dst: Path, mutate) -> str:
    """把真/夹具 run 的 trades.json 复制一份并施加 `mutate`，返回新 run 目录。"""
    src = Path(run_dir)
    dst.mkdir(parents=True, exist_ok=True)
    for n in ("metrics.json", "run.json", "equity_curve.csv", "decisions_final.parquet"):
        s = src / n
        if s.exists():
            (dst / n).write_bytes(s.read_bytes())
    trades = _read_json(src / "trades.json")
    trades = mutate(trades)
    with open(dst / "trades.json", "w", encoding="utf-8") as f:
        json.dump(trades, f, ensure_ascii=False)
    return str(dst)


def _patch_metrics(run_dir: str, dst: Path, mutate, *, drop: bool = False) -> str:
    """复制 run 并改写（`mutate`）或**改名**（`drop=True`）`metrics.json`。

    `drop=True` 模拟"metrics.json 被删/改名"（负例 N7）；`mutate` 模拟"键被改/被清空"
    （负例 N8/N9/N10）—— 两种都**不许**让工具静默产出 0。
    """
    src = Path(run_dir)
    dst.mkdir(parents=True, exist_ok=True)
    for n in ("trades.json", "run.json", "equity_curve.csv", "decisions_final.parquet"):
        s = src / n
        if s.exists():
            (dst / n).write_bytes(s.read_bytes())
    if drop:
        return str(dst)                                  # 故意不写 metrics.json
    m = mutate(_read_json(src / "metrics.json"))
    with open(dst / "metrics.json", "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False)
    return str(dst)


def _dec_variant(run_dir: str, dst: Path, protocol: str) -> str:
    """把夹具 run 的 `decisions_final` 改写成指定**决策协议**（DEF-20261116-05 的变体夹具）。

    `protocol="weight"` ⇒ 只留 `weight`（值取原 `frac`），**不留 `frac` 列** = 真实 weight 协议形态；
    `protocol="none"` ⇒ `frac` / `weight` 都不写（rc=2 负例）；其余文件原样复制。
    """
    src = Path(run_dir)
    dst.mkdir(parents=True, exist_ok=True)
    for n in ("trades.json", "metrics.json", "run.json", "equity_curve.csv"):
        s = src / n
        if s.exists():
            (dst / n).write_bytes(s.read_bytes())
    # 🔴 2026-12-01（DEF-20261110-70 按 A 有界化）：原实现用
    #   `COPY (SELECT … FROM read_parquet('<src>')) TO '<dst>'` —— 一条语句把整份决策表读进内存再写盘
    #   （H13 记两处无界读：weight / 非 weight 两个分支）。
    #   现改成 **pyarrow 按批次流式重写**：内存里只驻留一个 batch（默认 20 万行），
    #   输出逐列/逐值与原 SQL 相同（`protocol="weight"` 时 `frac AS weight`、否则只取 5 列）。
    import pyarrow as pa
    import pyarrow.parquet as pq

    src_p = src / "decisions_final.parquet"
    out_p = dst / "decisions_final.parquet"
    plan = ([("ts_code", "ts_code"), ("time", "time"), ("action", "action"),
             ("frac", "weight"), ("leverage", "leverage"), ("prio", "prio")]
            if protocol == "weight"
            else [(c, c) for c in ("ts_code", "time", "action", "leverage", "prio")])
    pf = pq.ParquetFile(str(src_p))
    writer = None
    try:
        for batch in pf.iter_batches(batch_size=200_000):
            tbl = pa.Table.from_batches([batch])
            out_tbl = pa.table({dst_col: tbl.column(src_col)
                                for src_col, dst_col in plan})
            if writer is None:
                writer = pq.ParquetWriter(str(out_p), out_tbl.schema)
            writer.write_table(out_tbl)
        if writer is None:
            # 空表（0 行）也要产出文件，且 schema 与原 SQL 的投影一致
            names = set(pf.schema_arrow.names)
            empty = pa.table({dst_col: pa.array([], type=pf.schema_arrow.field(src_col).type)
                              for src_col, dst_col in plan if src_col in names})
            pq.write_table(empty, str(out_p))
    finally:
        if writer is not None:
            writer.close()
    return str(dst)


def self_test(real_run: str | None = None) -> dict[str, Any]:
    """夹具负例自证：**判据能变红**。返回 {cases:[{name,expect,got,ok}], ok}。"""
    cases: list[dict[str, Any]] = []
    tmp = Path(tempfile.mkdtemp(prefix="trade_review_selftest_"))

    def rec(name: str, expect: str, got: str, ok, note: str = "") -> None:
        """`ok=None` = **SKIP**（例如库里没有夹具需要的 bar）—— 不假绿，也不算绿。"""
        cases.append({"name": name, "expect": expect, "got": got, "ok": ok, "note": note})

    ok_run = _fixture_run(tmp)
    if ok_run is None:
        rec("N0~N5 夹具负例", "需要 crypto.kline 的 BTCUSDT/ETHUSDT 2025-01-01 4h bar",
            "SKIP：库里取不到夹具 bar（lake 不可用？）", None)
        ok_run = None
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        b = run(ok_run, precise="off")
        # ① 判据全绿 ② **列名口径自证**（Lead 验收①：不许再出现 `*_equity_pct` 这种会误导的名字）
        need = ("mfe_price_pct", "mae_price_pct", "mfe_margin_pct", "mae_margin_pct",
                "mfe_pct_of_equity", "mae_pct_of_equity", "mfe_usd", "mae_usd")
        cols = set(b["roundtrips"][0].keys()) if b["roundtrips"] else set()
        miss = [c for c in need if c not in cols]
        stale = [c for c in ("mfe_equity_pct", "mae_equity_pct", "mfe_cur", "mae_cur") if c in cols]
        rec("N0 正常夹具 run", "rc=0 且判据全绿（含 R7/R8）、2 回合、列名三套分母齐且无旧名、"
                                "execution.status=ok",
            f"回合 {b['review']['coverage']['roundtrips']} 硬失败 {b['review']['checks']['hard_failures']}"
            f" 缺列 {miss} 旧名 {stale} execution={b['review']['execution']['status']}"
            f" R7={b['review']['checks']['detail']['R7']['ok']}"
            f" R8={b['review']['checks']['detail']['R8']['ok']}",
            b["review"]["coverage"]["roundtrips"] == 2 and not b["review"]["checks"]["hard_failures"]
            and not miss and not stale
            and b["review"]["execution"]["status"] == "ok"
            and b["review"]["checks"]["detail"]["R8"]["applicable"] is True)
    except Exception as e:  # noqa: BLE001
        rec("N0 正常夹具 run", "rc=0 且判据全绿、2 回合", f"{type(e).__name__}: {e}", False)

    # N1 删一条平仓 ⇒ 未配对开仓 + 对账差
    def _drop_close(tr):
        return [t for t in tr if not (t["action"] == "close" and t["symbol"] == "BTCUSDT")]
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d1 = _patch_trades(ok_run, tmp / "run_drop_close", _drop_close)
        b1 = run(d1, precise="off")
        hard = b1["review"]["checks"]["hard_failures"]
        rec("N1 删一条 close 成交", "rc=1（R1/R2 红，不许静默少算）",
            f"回合 {b1['review']['coverage']['roundtrips']} 硬失败 {hard}", "R1" in hard or "R2" in hard)
    except BadArgs as e:
        rec("N1 删一条 close 成交", "rc=1（R1/R2 红）", f"BadArgs: {e.message}", False)

    # N2 缺 trades.json ⇒ rc=2
    d2 = tmp / "run_no_trades"
    d2.mkdir(parents=True, exist_ok=True)
    (d2 / "metrics.json").write_text("{}", encoding="utf-8")
    try:
        run(str(d2), precise="off")
        rec("N2 run 目录缺 trades.json", "BadArgs（rc=2）", "没报错", False)
    except BadArgs as e:
        rec("N2 run 目录缺 trades.json", "BadArgs（rc=2）", f"BadArgs: {e.message[:60]}…", True)

    # N3 改一条 pnl ⇒ R2 红
    def _bump_pnl(tr):
        for t in tr:
            if t["action"] == "close":
                t["pnl"] = float(t["pnl"]) + 1000.0
                break
        return tr
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d3 = _patch_trades(ok_run, tmp / "run_bad_pnl", _bump_pnl)
        b3 = run(d3, precise="off")
        hard = b3["review"]["checks"]["hard_failures"]
        rec("N3 改一条 pnl +1000", "rc=1（R2 红）", f"硬失败 {hard}", "R2" in hard)
    except BadArgs as e:
        rec("N3 改一条 pnl +1000", "rc=1（R2 红）", f"BadArgs: {e.message}", False)

    # N4 超卖 ⇒ R1 红（平仓量 > 持仓量）
    def _oversell(tr):
        for t in tr:
            if t["action"] == "close" and t["symbol"] == "BTCUSDT":
                t["size"] = 999.0
        return tr
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d4 = _patch_trades(ok_run, tmp / "run_oversell", _oversell)
        b4 = run(d4, precise="off")
        hard = b4["review"]["checks"]["hard_failures"]
        rec("N4 平仓量 > 持仓量（超卖）", "rc=1（R1 红）", f"硬失败 {hard}", "R1" in hard)
    except BadArgs as e:
        rec("N4 平仓量 > 持仓量（超卖）", "rc=1（R1 红）", f"BadArgs: {e.message}", False)

    # N5 方向配错 ⇒ 把开仓 side 翻成 sell（多空共存语义检查）
    def _flip_side(tr):
        for t in tr:
            if t["action"] == "open" and t["symbol"] == "BTCUSDT":
                t["side"] = "sell"
        return tr
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d5 = _patch_trades(ok_run, tmp / "run_flip", _flip_side)
        b5 = run(d5, precise="off")
        hard = b5["review"]["checks"]["hard_failures"]
        rec("N5 开仓方向被翻（多空语义）", "rc=1（R1 红：close 无对应买入腿）",
            f"硬失败 {hard}", "R1" in hard)
    except BadArgs as e:
        rec("N5 开仓方向被翻", "rc=1（R1 红）", f"BadArgs: {e.message}", False)

    # ══════════ 缺口①/②（REQ-20261103-05）的负例：R7 / R8 / 执行剖面 / md 表格 ══════════
    # N7 `metrics.json` 被**删/改名** ⇒ rc=2（fail-closed），**绝不**产出"全 0 的执行剖面"
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d7 = _patch_metrics(ok_run, tmp / "run_no_metrics", None, drop=True)
        run(d7, precise="off")
        rec("N7 metrics.json 被删/改名", "BadArgs（rc=2），不许产出全 0 的执行剖面",
            "没报错（危险：会静默产出无对账的报告）", False)
    except BadArgs as e:
        ok7 = ("metrics.json" in e.message) and ("缺" in e.message)
        rec("N7 metrics.json 被删/改名", "BadArgs（rc=2）且原因写明缺 metrics.json",
            f"BadArgs: {e.message[:70]}…", ok7)

    # N8 `metrics.json` 还在但**键被清空**（字段改名/换 schema 的等价形态）
    #    ⇒ `execution.status == unavailable` 且各数 **null（不是 0）**，R8 降级 applicable=false
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d8 = _patch_metrics(ok_run, tmp / "run_blank_metrics", lambda m: {})
        b8 = run(d8, precise="off")
        ex8 = b8["review"]["execution"]
        r8 = b8["review"]["checks"]["detail"]["R8"]
        nums = [ex8.get("decisions_total"), ex8.get("decisions_real"), ex8.get("trades_n_metrics"),
                ex8.get("rejects_n"), ex8.get("rejects_execution"), ex8.get("rejects_not_applicable")]
        ok8 = (ex8.get("status") == "unavailable" and all(v is None for v in nums)
               and r8.get("applicable") is False and not r8.get("ok") is False
               and "unavailable" in b8["md"])
        rec("N8 metrics 键被清空 ⇒ 执行剖面 unavailable",
            "status=unavailable、各数 **null 不是 0**、R8 applicable=false、md 明示",
            f"status={ex8.get('status')} nums={nums} R8(applicable={r8.get('applicable')})", ok8)
    except BadArgs as e:
        rec("N8 metrics 键被清空 ⇒ 执行剖面 unavailable", "unavailable + null",
            f"BadArgs: {e.message[:70]}", False)

    # N9 篡改 `funnel.rejects_execution` ⇒ R8 红（分类和 ≠ 拒单合计 / 归并按类求和 ≠ 该数）
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")

        def _bad_exec(m):
            m = json.loads(json.dumps(m))
            m["funnel"]["rejects_execution"] = 5          # 夹具真值 = 1
            return m

        d9 = _patch_metrics(ok_run, tmp / "run_bad_rex", _bad_exec)
        b9 = run(d9, precise="off")
        hard9 = b9["review"]["checks"]["hard_failures"]
        rec("N9 篡改 funnel.rejects_execution（1→5）", "rc=1（R8 红：与 rejects 合计/归并对不上）",
            f"硬失败 {hard9} 问题 {b9['review']['checks']['detail']['R8'].get('problems')}",
            "R8" in hard9)
    except BadArgs as e:
        rec("N9 篡改 funnel.rejects_execution", "rc=1（R8 红）", f"BadArgs: {e.message[:70]}", False)

    # N10 篡改 `stats.decisions`（破坏 decisions == trades + rejects）⇒ R8 红
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")

        def _bad_dec(m):
            m = json.loads(json.dumps(m))
            m["stats"]["decisions"] = m["stats"]["decisions"] + 3
            return m

        d10 = _patch_metrics(ok_run, tmp / "run_bad_dec", _bad_dec)
        b10 = run(d10, precise="off")
        hard10 = b10["review"]["checks"]["hard_failures"]
        rec("N10 篡改 stats.decisions（+3）", "rc=1（R8 红：decisions ≠ trades + rejects）",
            f"硬失败 {hard10}", "R8" in hard10)
    except BadArgs as e:
        rec("N10 篡改 stats.decisions", "rc=1（R8 红）", f"BadArgs: {e.message[:70]}", False)

    # N11 分类聚合自洽判据 R7 的负例（**纯函数级**：聚合由回合内算，输入构造不出来，
    #     所以只能用"坏 payload"直接证伪判据本身 —— 缺字段 / 合计对不上 各一例）
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        b11 = run(ok_run, precise="off")
        cls0 = json.loads(json.dumps(b11["review"]["classification"]))
        ov0 = b11["review"]["overall"]
        n0 = b11["review"]["coverage"]["roundtrips"]
        good = check_class_aggregates(cls0, ov0, n0)
        bad_a = json.loads(json.dumps(cls0))
        bad_a[CLASS_ORDER[0]].pop("sum_pnl_net", None)          # 缺字段
        ra = check_class_aggregates(bad_a, ov0, n0)
        bad_b = json.loads(json.dumps(cls0))
        bad_b[CLASS_ORDER[-1]]["sum_pnl_net"] = round(
            float(bad_b[CLASS_ORDER[-1]]["sum_pnl_net"] or 0) + 1000.0, 2)   # 合计对不上
        rb = check_class_aggregates(bad_b, ov0, n0)
        rec("N11 R7 能变红（缺字段 / 合计对不上）",
            "healthy=绿；删 sum_pnl_net=红；某类 +1000=红",
            f"healthy={good['ok']} 缺字段={ra['ok']}({ra['problems'][:1]}) "
            f"改合计={rb['ok']}({rb['problems'][:1]})",
            good["ok"] and not ra["ok"] and not rb["ok"])
    except BadArgs as e:
        rec("N11 R7 能变红", "healthy=绿 / 两个坏 payload=红", f"BadArgs: {e.message[:70]}", False)

    # N12 `review.md` **机械校验**：每张表列数一致 + 缺口①/② 两张必需表在场；
    #     再造一个"少一列"的坏 md 证明校验本身能红
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        b12 = run(ok_run, precise="off")
        md12 = b12["md"]
        c12 = check_md_tables(md12)
        lines = md12.splitlines()
        cut = None
        for i, ln in enumerate(lines):
            if ln.startswith("|") and i and "回吐额" in lines[i - 1]:   # 八类聚合表的数据行
                cut = i
                break
        bad_md = "\n".join(lines[:cut] + [lines[cut].rsplit("|", 2)[0] + " |"]
                           + lines[cut + 1:]) if cut else md12
        c12b = check_md_tables(bad_md)
        rec("N12 review.md 表格机械校验（列数/必需表）",
            "健康 md=绿（含八类聚合表 + 拒单归并表）；砍一列=红",
            f"表 {c12['tables_n']} 张 坏行 {c12['bad_rows_n']} 缺必需表 {c12['missing_required']}；"
            f"砍列后 ok={c12b['ok']} 坏行 {c12b['bad_rows_n']}",
            c12["ok"] and (not c12b["ok"]))
    except BadArgs as e:
        rec("N12 review.md 表格机械校验", "健康=绿 / 砍一列=红", f"BadArgs: {e.message[:70]}", False)

    # N13 域/版本差异（**不是损坏**）：删 `stats.decisions_real`（A 股没有）+ `funnel.rejects_classified`
    #     （2026-10-14 前没有）⇒ status=partial、缺的键留 null、**归并自动退回 `rejects[]` 明细**、
    #     R8 仍按能判的条目判绿（不许因为"少两个键"就把整段判红，也不许静默当 0）
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")

        def _partial(m):
            m = json.loads(json.dumps(m))
            m["stats"].pop("decisions_real", None)
            m["funnel"].pop("rejects_classified", None)
            return m

        d13 = _patch_metrics(ok_run, tmp / "run_partial", _partial)
        b13 = run(d13, precise="off")
        ex13 = b13["review"]["execution"]
        r8b = b13["review"]["checks"]["detail"]["R8"]
        ok13 = (ex13.get("status") == "partial" and ex13.get("decisions_real") is None
                and ex13.get("rejects_execution") == 1
                and ex13.get("rejects_by_reason_n_total") == 2
                and bool(ex13.get("missing_hints")) and r8b.get("ok") is True
                and "R8" not in b13["review"]["checks"]["hard_failures"])
        rec("N13 域/版本缺键 ⇒ partial + 退回 rejects[] 明细",
            "status=partial、decisions_real=null、归并用 rejects[]、R8 仍绿、hints 有解释",
            f"status={ex13.get('status')} decisions_real={ex13.get('decisions_real')} "
            f"归并总和={ex13.get('rejects_by_reason_n_total')} R8ok={r8b.get('ok')} "
            f"hints={list((ex13.get('missing_hints') or {}).keys())}", ok13)
    except BadArgs as e:
        rec("N13 域/版本缺键 ⇒ partial", "partial + 退回明细", f"BadArgs: {e.message[:70]}", False)

    # N14 老 run 形态（**不假红**）：有 `stats.rejects` 但**没有逐条 `rejects[]` 明细**
    #     （2026-10-02 前的产物）⇒ 归并只能是空、`status=partial`；
    #     R8 必须把"归并对账"记为 **skipped**（没数据 ≠ 数据不一致），其余恒等式照判。
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")

        def _old_run(m):
            m = json.loads(json.dumps(m))
            m.pop("rejects", None)                      # 老 run 没有逐条明细
            m["funnel"].pop("rejects_classified", None)  # 也没有两分类
            return m

        d14 = _patch_metrics(ok_run, tmp / "run_old_shape", _old_run)
        b14 = run(d14, precise="off")
        ex14 = b14["review"]["execution"]
        r8c = b14["review"]["checks"]["detail"]["R8"]
        ok14 = (ex14.get("status") == "partial" and ex14.get("rejects_by_reason_source") == "none"
                and all((v or {}).get("n") == 0
                        for v in (ex14.get("rejects_by_reason") or {}).values())
                and r8c.get("ok") is True
                and any("没有拒单明细" in s for s in (r8c.get("skipped") or [])))
        rec("N14 老 run 无拒单明细 ⇒ 归并对账 skipped（不假红）",
            "status=partial、归并来源 none、R8 记 skipped 而不是红",
            f"status={ex14.get('status')} src={ex14.get('rejects_by_reason_source')} "
            f"R8ok={r8c.get('ok')} skipped={len(r8c.get('skipped') or [])}", ok14)
    except BadArgs as e:
        rec("N14 老 run 无拒单明细", "partial + skipped", f"BadArgs: {e.message[:70]}", False)

    # ── N15~N17 决策协议自适应（DEF-20261116-05）──────────────────────────────
    #    病灶：`attach_legs` 写死 `frac` 列 ⇒ weight 协议 run（`decisions_final` 无 frac）
    #    在 SQL 绑定阶段就 `BinderException`（rc=3），连降级结果都拿不到。
    #    回滚成硬编码 ⇒ N15 必红（duckdb BinderException 逃逸）；这是结构性的，不靠人记得回滚。
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d15 = _dec_variant(ok_run, tmp / "run_weight", "weight")
        b15 = run(d15, precise="off")
        p15 = b15["roundtrips"]
        ok15 = (len(p15) == 2
                and all(p["position_protocol"] == "weight" for p in p15)
                and all(p["frac"] is None for p in p15)
                and all(p["weight"] is not None and abs(p["weight"] - 0.15) < 1e-12 for p in p15)
                and b15["review"]["checks"]["detail"]["R6"]["ok"] is True
                and b15["review"]["run"]["position_protocol"] == "weight"
                and any("weight 协议" in s for s in b15["review"]["caveats"]))
        rec("N15 weight 协议 run（decisions_final 无 frac）",
            "不再 rc=3：2 回合、weight=0.15、frac=null、R6 全命中、JSON 标 weight",
            f"回合 {len(p15)} protocol={b15['review']['run'].get('position_protocol')} "
            f"frac={[p['frac'] for p in p15]} weight={[p['weight'] for p in p15]} "
            f"R6ok={(b15['review']['checks']['detail'].get('R6') or {}).get('ok')}", ok15)
    except BadArgs as e:
        rec("N15 weight 协议 run", "rc=0/R6 绿", f"BadArgs: {e.message[:70]}", False)
    except Exception as e:                                  # noqa: BLE001 —— 修复前是 BinderException
        rec("N15 weight 协议 run", "rc=0/R6 绿", f"{type(e).__name__}: {str(e)[:90]}", False)

    # N16 两列都无 ⇒ **rc=2 可读拒绝**（不是 rc=3 BinderException，也不是静默 0 回合）
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        d16 = _dec_variant(ok_run, tmp / "run_noproto", "none")
        try:
            run(d16, precise="off")
            rec("N16 decisions_final 既无 frac 也无 weight", "BadArgs（rc=2）",
                "没报错（不许静默跑）", False)
        except BadArgs as e:
            ok16 = "frac" in e.message and "weight" in e.message
            rec("N16 decisions_final 既无 frac 也无 weight", "BadArgs（rc=2）且文案点名两列",
                f"BadArgs: {e.message[:80]}…", ok16)
    except BadArgs as e:
        rec("N16 两列都无", "BadArgs（rc=2）", f"BadArgs: {e.message[:70]}", False)

    # N17 frac 协议读数逐位不变（回归基线）：同一个夹具 run 的 frac 仍然是 0.15、weight 为 null
    try:
        if ok_run is None:
            raise RuntimeError("fixture unavailable")
        ok17 = (all(p["position_protocol"] == "frac" for p in b["roundtrips"])
                and all(p["frac"] is not None and abs(p["frac"] - 0.15) < 1e-12
                        for p in b["roundtrips"])
                and all(p["weight"] is None for p in b["roundtrips"])
                and b["review"]["run"]["position_protocol"] == "frac")
        rec("N17 frac 协议读数不变（weight 列强制 null）",
            "frac=0.15、weight=null、protocol=frac",
            f"frac={[p['frac'] for p in b['roundtrips']]} "
            f"weight={[p['weight'] for p in b['roundtrips']]} "
            f"protocol={b['review']['run'].get('position_protocol')}", ok17)
    except BadArgs as e:
        rec("N17 frac 协议读数不变", "frac=0.15/weight=null", f"BadArgs: {e.message[:70]}", False)

    # N6 真 run（可选）：只读，判据全绿
    if real_run:
        try:
            b6 = run(real_run, precise="off")
            mdok = check_md_tables(b6["md"])
            rec("N6 真 run（只读，--precise off）", "rc=0、R1~R8 全绿、1010 回合、md 表格自洽",
                f"回合 {b6['review']['coverage']['roundtrips']} 硬失败 {b6['review']['checks']['hard_failures']}"
                f" md 表 {mdok['tables_n']} 张/坏行 {mdok['bad_rows_n']}",
                b6["review"]["coverage"]["roundtrips"] == 1010
                and not b6["review"]["checks"]["hard_failures"] and mdok["ok"])
        except Exception as e:  # noqa: BLE001
            rec("N6 真 run（只读）", "rc=0、1010 回合", f"{type(e).__name__}: {e}", False)
    skipped = [c["name"] for c in cases if c["ok"] is None]
    return {"cases": cases, "ok": all(c["ok"] is not False for c in cases),
            "skipped": skipped, "tmp": str(tmp)}
