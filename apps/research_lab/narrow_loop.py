"""窄循环（**非默认入口**·次级资产；P0 默认入口已改为 `rd_loop.py`）—— 把 RD-Agent 的「每步一个窄任务」搬到自家栈。

> ⚠️ **2026-11-27 老板令**：默认入口 = `rd_loop.py`（RD-Agent 骨架）。
> 本文件**不再作入口**，只作**库**被 `rd_loop` 调用（`NL._call` / `NL.evaluate` / 闸函数）。
> 直接 `cli.py native-run --engine narrow` 仍可用，但需显式指定，优先级低于 rd。
>
> 2026-11-25 老板令：窄循环转正、**设为默认模式**；原生 serve 降为可选。（本句已被上条取代）
> 原型验证于 2026-11-24（工作区 `研究工场_后端评估_20261124/_narrow_loop.py`），本文件为转正版。

## 为什么

2026-11-24 实测原生栈每轮 33 min、每步 43~50s、每步上下文 73,000 tokens；
RD-Agent 每轮 382s、每次调用 13.44s、每次上下文 3,428 tokens ⇒ **每因子差 24 倍**。
差别不在模型（同一个免费池），在**结构**：opencode 是一个 session 跑 39 步工具循环、每步重灌全部历史；
RD-Agent 是自写五步流水线，每次 LLM 调用都是独立窄任务、历史不累积。

本文件把「五步窄循环」搬到自家栈，**判据、评价、守门全部复用现有资产**（eval_core / oos_gate / freq_adapt），
一个字都不改口径 —— 只换「谁来提假设、怎么把分数喂回去」。

实测（e2e7）：**343.6s/轮**（假设 31s / 代码 68s / 评价 232s / 反馈 21s），原生栈 1858s/轮 ⇒ 快 5.4 倍；
反馈**真驱动方向改变**（R1「卖压衰竭反转」亏 → 反馈指出方向写反 → R2 自己换成「低费强动量」）。

## 五步（每步一次独立 LLM 调用，互不带历史）

1. `gen_hypothesis` 给字段表 + **主题扎堆统计** + 上轮分数与三腿 ⇒ 要一条 JSON 假设
2. `gen_code`       给假设 JSON + 代码契约 + 内存纪律 ⇒ 要一段 `calculate_factor(panel)` 代码
3. 本地评价          **只评 dev 段**（`_stats(dev, H_ALT, decompose=True)`）→ metrics + 三腿（**不进 LLM 的只有 OOS**）
4. `gen_feedback`   给假设 + metrics + 三腿 ⇒ 要「支持还是推翻 + 下一条往哪走」JSON
5. 记录              `rounds.jsonl`

## 🔴 口径纪律（2026-11-25 加）

- **OOS 绝不进反馈循环**：拿 OOS 调因子 = 用未来信息，探索阶段只给 dev 分数。
- **主题扎堆要做成判据**（`theme_census`）：同一主题已 ≥2 个就在 prompt 里点名「不许再碰」，
  否则 agent 会交 5 个「冷门度」的不同度量方式（2026-11-24 实测 5 个里 4 个）。
- **假成功要判红**：全 NaN / 0-1 二值 信号会被 `_stats` 的 `nunique<3` 整根剔除 ⇒ 必须报失败，
  不能因为 SQL 跑通了就当成功（2026-11-24 e2e2 踩过）。
- 判合格是终验（`native_verify`）的事，这里**只给分数与方向**，不调 `oos_gate.judge`。

## 模型

`model_picker.choose()`：端点有免费模型就用免费的（配额将满自动降级），没有就取消耗最低档。
**不写死模型名、不靠名字猜价格。**

## 用法

    python apps/research_lab/narrow_loop.py --rounds 3          # 自动选免费模型
    python apps/research_lab/narrow_loop.py --rounds 3 --model hy4flash
    python apps/research_lab/narrow_loop.py --rounds 1 --dry-run  # 只生成假设与代码，不评价
    python apps/research_lab/cli.py native-run --rounds 3       # ← 默认入口（与本文件等价）
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402  ← 三层架构路径单一来源（scripts/v2/路径.py）

APP = ROOT / "apps" / "research_lab"
WORK = ROOT / "工作区" / "研究工场"
#: 默认面板 = **92 只可交易池**（`universe.py` 的唯一真相）。
#: 为什么要裁面板而不是只在评价时传 `tradable=`：因子用 `rank()/count()` 算横截面分位，
#: 分母是面板里的标的数；面板若还是 512 只，rank 就在全池上算 —— 那正是
#: 「研究层 +34% / 引擎 −77%」那个 77pp 偏差的第一来源（docs §20.1）。
#: 2026-11-25 老板令：探索评分改用可交易口径（`simulate_strategy`）。
#: 换回全池做对照：`ADATA_NARROW_PANEL=工作区/研究工场/_panel_1h/daily_pv.parquet`
PANEL = Path(os.environ.get(
    "ADATA_NARROW_PANEL", str(WORK / "_panel_4h_92" / "daily_pv.parquet")))
SEED = Path(os.environ.get(
    "ADATA_NARROW_SEED", str(APP / "seeds" / "crypto_xs_4h_ls_v1.md")))

#: 探索阶段的可交易口径参数（与策略侧 `size_fraction=1/top_n` 同构）
#: 2026-11-25 老板令：「持仓降到 10，滞回退出为 20」。
#: 🔴 2026-11-25 晚老板令「持仓数不能再增加了，十个已经是极限，我甚至想继续缩减」
#: ⇒ **多空模式下总持仓仍锁 10 只**：5 多 + 5 空（每侧滞回带 进 5 / 出 10）。
TOP_N = int(os.environ.get("ADATA_NARROW_TOP_N", "5"))
EXIT_RANK = int(os.environ.get("ADATA_NARROW_EXIT_RANK", "10"))
#: 空头持仓数。0 ⇒ 纯多（历史口径，逐位不变）；>0 ⇒ 多空组合。
#: 老板 2026-11-25 拍板：「下一步是做成多空组合」，并要求持仓总数不增 ⇒ 5 对 5。
BOTTOM_N = int(os.environ.get("ADATA_NARROW_BOTTOM_N", "5"))
EXIT_RANK_SHORT = int(os.environ.get("ADATA_NARROW_EXIT_RANK_SHORT",
                                     str(int(os.environ.get("ADATA_NARROW_EXIT_RANK", "10")))))
#: 权重模式：equal = 每只等权；tiered = 每侧前 3 名合计 30%、其余 70% 均分。
#: 老板 2026-11-25 拍板：「持仓保持 10 只，改分层加权（前 3 名给更大权重）」。
WEIGHT_MODE = os.environ.get("ADATA_NARROW_WEIGHT_MODE", "tiered").strip().lower()
#: 反向闸①：交易太少 ⇒ 分数不可信（一年只卖 5 次的因子，ANY 指标都能好看）
MIN_SELL = int(os.environ.get("ADATA_NARROW_MIN_SELL", "30"))
#: 反向闸②：正的年份里最大一年占比 > 此值 ⇒ 判「单期依赖」降档
MAX_YEAR_SHARE = float(os.environ.get("ADATA_NARROW_MAX_YEAR_SHARE", "0.70"))
#: 反向闸③：换手 > 此值 ⇒ 判「成本不可持续」降档。
#: 2026-11-25 实测依据：R2 换手 11.70/天 ⇒ 净 −97.68%；R5 换手 0.61/天 ⇒ 净 +3.96%。
#: 5bp+5bp 成本下换手 1 次/天 = 7.3%/年。**2026-11-26 老板令：换手放宽到「一次/天」**
#: （原 0.5/天 = 每 12 根 4h bar 全换一次；1h 频率下 1.0/天 才允许日内轮动）。
MAX_TURNOVER = float(os.environ.get("ADATA_NARROW_MAX_TURNOVER", "1.0"))
#: 反向闸⑦⑧（2026-11-26 老板口径）：「盈亏比最好 > 1.5」「基础胜率 ≥ 60%」。
#: **缺省 0 = 不判**（老 run 的 qualified 与读数逐位不变）；跑新口径时用环境变量打开：
#: `ADATA_NARROW_PAYOFF_MIN=1.5 ADATA_NARROW_WIN_RATE_MIN=0.6`。
#: 口径 = `eval_core._rt_stats` 的**纯价格腿**（不含资金费）那组。
PAYOFF_MIN = float(os.environ.get("ADATA_NARROW_PAYOFF_MIN", "0"))
WIN_RATE_MIN = float(os.environ.get("ADATA_NARROW_WIN_RATE_MIN", "0"))
#: 反向闸⑨「头腰差 > 0」（老板 2026-11-27 m05029：「判为不合格」）。
#:
#: 头腰差 = `top5 等权 − 紧接其后 5 名等权`（每根 bar 的前瞻收益，bp），口径来自因子层
#: `apps/research_lab/factor_metrics.py::l1_metrics` 的 `top_minus_next_bp`。
#: 为什么要有它：2026-11-27 实测 `factor_r9_h1` 的 RankIC 有信息（+0.0280，t=14.18），
#: 但「第 1 名 +0.0bp、6~10 名 +1.4bp、11~20 名 +1.4bp」—— **钱全在腰部**，
#: 取前 5 只是把最贵的那几只买进来；这种因子排序方向对、但"选前几名"这件事本身无效，
#: 必须判不合格，否则它会靠腰部收益混进 SOTA。
#:
#: 缺省**开**（老板口径就是判据，不是可选项）；复算老 run 时用 `ADATA_NARROW_TOPNEXT_GATE=0` 关掉，
#: 阈值用 `ADATA_NARROW_TOPNEXT_MIN`（单位 bp，缺省 0 ⇒ 只要求 > 0）。
TOPNEXT_GATE = os.environ.get("ADATA_NARROW_TOPNEXT_GATE", "1").strip().lower() not in (
    "0", "false", "no", "off")
TOPNEXT_MIN = float(os.environ.get("ADATA_NARROW_TOPNEXT_MIN", "0"))
#: 反向闸④（2026-11-25 老板令「不准出现退化成买入持有的策略」）：
#: 换手 < 此值 ⇒ 判「退化成被动持有」降档。
#: 依据：20 轮里 dev 最好的 R18 换手 **0.002/天**（一年换 0.7 次）、卖出仅 15 次，
#: dev 净 +37.2% ≈ 92 只买入持有 +38.56% ⇒ 它不是 alpha，是「选 10 只 ≈ 买 92 只」。
#: 0.05/天 = 平均持仓约 20 天，一年仍有 18 次换手 —— 低于此视为没有主动管理。
MIN_TURNOVER = float(os.environ.get("ADATA_NARROW_MIN_TURNOVER", "0.05"))
#: 半衰期算不出时的兜底换仓间隔（根）。12 根 = 4h 下 2 天 / 1h 下半天，
#: 与 `rd_loop.L2_HL_FALLBACK` 同值（两处都是"拿不到半衰期就用这个"）。
#: 2026-11-27 老板 m05694 要求主口径按半衰期换仓，这条兜底保证"算不出也不会退回逐 bar"。
HL_FALLBACK = int(os.environ.get("ADATA_NARROW_HL_FALLBACK", "12"))
#: 轮次方向编排（老板 2026-11-25 令「超跌反弹 + 突破形成趋势两个方向」）。
#: 🔴 实测教训：种子 v2 里写了方向 B，但 5 轮里 agent 全选了方向 A（超跌反弹），
#: 方向清单形同摆设。改成按轮次**强制交替**，并在 prompt 里点名「本轮只许走 X」。
DIRECTIONS: tuple[tuple[str, str], ...] = (
    ("A", "超跌反弹：短期被过度抛售、卖压耗尽的标的，随后回补。"
          "可用的抛售/耗竭度量：跌幅分位、下影线聚集、连续阴线、成交量放大后的缩量、"
          "主动买占比触底回升、资金费转负 —— 但不要只做「成交额/笔数低」这类冷门代理。"),
    ("B", "突破形成趋势：横盘压缩后向上突破、并跟随趋势延续的标的。"
          "可用的突破/延续度量：突破 N 小时新高、布林上轨穿越、区间宽度收缩后扩张、"
          "放量突破（成交额/笔数放大）、突破新鲜度（刚突破 vs 突破已久）、"
          "用 high/low 判真假突破（收盘站稳 vs 长上影回落）。"),
)
#: 做法 B（2026-11-26 老板令）：**固定多头 + 只挖空头** —— 空头腿的独立机制清单。
#:
#: 为什么要它：`DIRECTIONS` 只有 A/B 两条做多方向，而 `_simulate_multi` 老口径的空头腿
#: = 多头分数的镜像（分最低的 N 只）。唯一那次多空挖掘（`runs/narrow-20261125-210602`，15 轮）
#: 15/15 轮 direction 全是 A 或 B ⇒ 种子 `seeds/crypto_xs_4h_ls_v1.md:69-74` 的 C 方向
#: **一轮都没被分配过**，做空侧机制从来没被检验。
#:
#: 口径约束（写进 prompt，不许漂）：
#: - 分数**越大越该做空**；下游按排名取前 `BOTTOM_N` 只做空。
#: - **资金费单独排序已证伪**（种子 §1.1 = carry 马甲）：只能当辅助项，不能当排序主腿。
#: - 空头腿与多头腿**各自独立排名**；同一根 bar 上多头优先，重复名归多头（见 eval_core §short_factor）。
SHORT_DIRECTIONS: tuple[tuple[str, str], ...] = (
    ("C1", "涨幅透支（相对强度见顶）：短期涨幅分位高、连续阳线后动能衰减、"
           "距自身区间高点很近但继续上攻的幅度/速度在下降。度量方向：收益分位 − 新高推进速度、"
           "涨幅/ATR 的 z 分数、连阳后的实体缩小。"),
    ("C2", "上影密集（每次冲高都被打回）：长上影线反复出现、收盘总远离当日高点、"
           "冲高后的次日多数走弱。度量方向：上影占振幅比例的滚动均值、收盘在高点下方的距离、"
           "冲高回落后的跟随跌幅。"),
    ("C3", "高位滞涨（价格在高位但原地踏步）：区间分位高（接近自身半年高点）而近 N 根收益≈0、"
           "量能没有放大。度量方向：区间分位高 × 收益低 × 量能不足的合成。"),
    ("C4", "放量滞涨（量增价不增 = 派发）：成交额/笔数显著放大而价格几乎不动、"
           "主动买占比高但价格不涨（买盘被吃掉）。度量方向：量能 z 分数 − |收益|、"
           "高主动买占比 × 低收益。"),
    ("C5", "破位反抽无力：跌破近期关键支撑后的反抽幅度小、反抽遇均线压制。"
           "度量方向：跌破 N 根低点后的最大反抽幅度、反抽到均线附近即滞涨、"
           "破位当根的收盘位置（收在下沿）。"),
)

sys.path.insert(0, str(APP))

import freq_adapt  # noqa: E402

if "eval_core" not in sys.modules:
    # 只有在**没别人先导入 eval_core** 时才按本模块默认面板设频率。
    # 2026-11-26 实测：被 `rd_loop` 以 1h 面板导入时，本行会把环境变量从 8760 改回 2190，
    # 而 eval_core 已按 8760 求值 ⇒ 场景段写「4h」、实际按 1h 跑（静默口径错位）。
    freq_adapt.apply_env(PANEL)

import pandas as pd  # noqa: E402

import eval_core  # noqa: E402
import model_picker  # noqa: E402
import native_verify as nv  # noqa: E402

FIELDS = """\
$open/$high/$low/$close 开高低收        $volume 成交量(币)      $amount 成交额(USDT)
$trades 成交笔数        $taker_buy_ratio 主动买占比 0~1        $factor 复权因子
$funding_sum 该小时已结算资金费率之和   $funding_n 该小时结算次数
$oi 持仓量(USDT) ←2021-12前缺   $lsr 账户数多空比 ←2021-12前缺   $taker_ls 主动买卖量比 ←2021-12前缺
（三列缺失留 NaN，**不许 fillna(0)**：0 会被读成"真的没有持仓"）"""

CONTRACT = """\
写一个 Python 文件，只含这一个函数（模块级只能有 import 与常量）：

    def calculate_factor(panel):
        # panel: DataFrame，MultiIndex=(instrument, datetime)，列见字段表
        # 返回: pd.Series，index 必须与 panel.index 完全一致
        ...

硬要求：
- 只用 numpy / pandas；不许读文件、不许联网、不许读未来（禁 shift(-n)、禁 center rolling、禁全样本统计）
- 覆盖率 ≥ 90%（NaN 过多的因子会直接判不合格）
- 一次只算一个候选（**不许网格搜索多组参数**、不许把多个候选全部驻留内存）
- 大数据用宽表 rolling：`panel["$close"].unstack("instrument").rolling(w).mean().stack()`，
  **禁止** `groupby(level="instrument")[c].transform(lambda x: x.rolling(w).mean())`
- 算完中间变量 `del` 掉
- 🔴 **必须返回连续打分**（越大越该买），**不要**直接输出 0/1 持仓、不要只输出少数几档、
  不要自己算"取前 N 只/前 25%" —— 选哪几只由下游按排名做，不归你。
  判据：每根 bar 至少要有 **3 个不同值**，否则那根 bar 会被整根剔除、读数全是 None
  （2026-11-24 实测：agent 返回 `score.ge(q75)` 二值信号 ⇒ 全部 bar 被剔 ⇒ days(dev)=0）
- 🔴 **本机 pandas 版本禁用的写法**（2026-11-24 实测 agent 连踩两次）：
  * 不要 `dropna(how="all")` / `dropna(subset=...)` —— 会 `ValueError: dropna must be unspecified`；
    需要对齐就直接 `reindex(panel.index)`
  * 不要 `Series.append` / `DataFrame.append`（已移除）
  * 不要 `fillna(method=...)`，改用 `ffill()` / `bfill()`
- 直接输出代码，不要解释、不要 markdown 围栏"""

#: 空头侧代码契约（做法 B 用）：与 `CONTRACT` 只差「方向」那两处，其余硬要求逐字相同。
#: 不用 f-string 重写整段 —— 复制一份文本迟早会漂，替换+断言更稳（命中失败当场炸，不静默）。
CONTRACT_SHORT = CONTRACT.replace(
    "🔴 **必须返回连续打分**（越大越该买），",
    "🔴 **必须返回连续打分**（**越大越该做空** —— 下游取分数最高的 N 只去做空），",
).replace(
    "不要自己算\"取前 N 只/前 25%\" —— 选哪几只由下游按排名做，不归你。",
    "不要自己算\"取前 N 只/前 25%\" —— 选哪几只由下游按排名做，不归你；"
    "**方向也由下游决定（多/空），你只负责给「该做空的程度」排出连续可比的名次**。",
)
if "越大越该做空" not in CONTRACT_SHORT or CONTRACT_SHORT == CONTRACT:
    raise RuntimeError(
        "CONTRACT_SHORT 构造失败：`CONTRACT` 原文被改过、替换没命中 —— "
        "要么同步修这里的锚点，要么改回 f-string，**不许**让空头侧拿到「越大越该买」的契约")


HYP_SCHEMA = """回一个 JSON（不要别的话）：
{"mechanism": "机制短名（中文，10字内）",
 "logic": "经济逻辑：谁在犯错、为什么能持续、什么时候失效（≤120字）",
 "formula": "打分公式的伪码，如 score = rank(A) - rank(B)，写清每项怎么算",
 "expect": "预期在什么市况下有效、什么市况下失效"}"""

FB_SCHEMA = """回一个 JSON（不要别的话）：
{"supports": "支持还是推翻这条假设？引用上面的数字说明（**先看超额，再看净年化**）",
 "why": "为什么这个方向赚/亏（≤100字，先看价格腿再看 funding 腿；超额为负必须说清是不是在跟涨）",
 "next": "下一条假设该往哪走：换机制 / 换尺度 / 加条件 / 换维度（≤100字）",
 "avoid": "这个发现说明哪些方向别再试了"}"""

#: 做法 B 专用：这里唯一的目标是「空头腿增量」，不是绝对收益。
#: 2026-11-26 实测踩过：用通用版 schema 时，模型把「组合超额为负」读成「该换成做多」，
#: 于是下一轮交回一条多头因子 —— 空头腿挖掘当场失效。
FB_SCHEMA_SHORT = """回一个 JSON（不要别的话）：
{"supports": "支持还是推翻这条**做空**假设？引用上面的数字说明（**先看空头腿增量，再看组合超额**）",
 "why": "为什么这条做空腿赚/亏（≤100字：赚的是谁的钱、谁在高位接货；净为负要分清是空头腿还是成本/换手）",
 "next": "下一轮该换哪条**做空**机制：换机制 / 换尺度 / 加条件 / 换维度（≤100字；**不要建议转做多**）",
 "avoid": "这个发现说明哪些**做空**方向别再试了"}"""


# ------------------------------------------------------------------ 窄调用
def _call(messages: list[dict], *, sel: dict, max_tokens: int = 8000,
          tries: int = 3) -> dict:
    """一次窄调用（带推理预算重试）。

    🔴 hy4flash 系列是 reasoning 模型：思考放 `message.reasoning_content`、答案放 `content`，
    `completion_tokens` 里含 `reasoning_tokens`。给太小（1200）时思考吃光额度 ⇒
    `finish_reason='length'` 且 `content` 里是**思考过程**、一个字答案都没有
    （2026-11-24 实测两次：9.1s / 31.9s 都败在这）。判据 = `finish_reason`，
    不够就**预算翻倍重试**，绝不把思考当答案。
    """
    mt = max_tokens
    last: dict | None = None
    for _ in range(tries):
        r = model_picker.call_with_fallback(messages, sel=sel, max_tokens=mt, timeout=600)
        if not r.get("ok"):
            raise RuntimeError(f"LLM 调用失败：{r.get('err')} / tried={r.get('tried')}")
        if r.get("finish_reason") != "length" and (r.get("text") or "").strip():
            r["max_tokens_used"] = mt
            return r
        last = r
        mt = min(mt * 2, 32000)
        print(f"  ⚠ finish_reason={last.get('finish_reason')} content_len="
              f"{len(last.get('text') or '')} ⇒ 预算加倍重试（max_tokens={mt}）")
    raise RuntimeError(
        f"重试 {tries} 次仍拿不到正文（最后 finish_reason="
        f"{last.get('finish_reason') if last else '?'}，"
        f"reasoning={len((last or {}).get('reasoning') or '')} 字符）")


def _json_of(text: str) -> dict:
    """从模型输出里抠 JSON（容忍 ```json 围栏与前后废话）。"""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except json.JSONDecodeError:
            pass
    raise ValueError(f"不是合法 JSON：{text[:200]}")


def _code_of(text: str) -> str:
    t = text.strip()
    m = re.search(r"```(?:python)?\s*(.*?)```", t, flags=re.S)
    if m:
        t = m.group(1).strip()
    if "def calculate_factor" not in t:
        raise ValueError("生成内容里没有 calculate_factor")
    return t + ("\n" if not t.endswith("\n") else "")


THEME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "冷门/低关注度": ("冷门", "关注度", "neglect", "成交笔数", "笔数少", "小单", "散户级", "安静",
                 "流动性折价", "低流动性", "弱流动性", "成交额低"),
    "超跌反弹": ("超跌", "反弹", "急跌", "卖压", "恐慌", "反抽", "下跌过度"),
    "动量/趋势/突破": ("动量", "趋势", "突破", "强势", "延续", "创新高", "动量延续"),
    "资金费/carry": ("资金费", "carry", "基差", "费率", "funding"),
    "持仓/多空结构": ("持仓量", "多空比", "oi", "拥挤", "多空账户"),
    "波动率/彩票": ("波动", "波幅", "振幅", "彩票", "max", "尾部"),
}


def theme_of(text: str) -> list[str]:
    """给一条假设打主题标签（关键词粗分类，用于统计「是不是在换皮」）。"""
    low = (text or "").lower()
    return [t for t, kws in THEME_KEYWORDS.items() if any(k.lower() in low for k in kws)]


def theme_census(explored: list[str]) -> str:
    """把已探索机制的**主题分布**算出来，喂回 prompt。

    2026-11-24 的教训：5 轮挖出 5 个因子，其中 4 个都是「低关注度/冷门」这一个主题
    换了度量方式（笔数 / 单笔额 / CLV / 流动性 / funding）。agent 每轮只看到机制名字
    列表，看不出「我已经在同一个主题上做了 4 个变体」。这里直接把计数摆出来。
    """
    cnt: dict[str, int] = {}
    for x in explored:
        for t in theme_of(x):
            cnt[t] = cnt.get(t, 0) + 1
    if not cnt:
        return "（还没有已探索主题）"
    lines = [f"- {t}：{n} 个" + ("　⚠️ 已扎堆，换主题" if n >= 2 else "")
             for t, n in sorted(cnt.items(), key=lambda kv: -kv[1])]
    return "\n".join(lines)


def gen_hypothesis(*, seed_text: str, explored: list[str], best: dict | None,
                   last: dict | None, sel: dict,
                   direction: tuple[str, str] | None = None,
                   side: str = "long") -> dict:
    """生成一条假设。

    `side="long"`（缺省）= 老口径，逐字不变；`side="short"` = 做法 B 的空头腿候选
    （分数越大越该做空，多头腿由 `--long-factor` 固定，不由模型决定）。
    """
    if side == "short":
        task = (f"# 任务\n在加密 4h 横截面面板上，提**一条做空腿**的选币因子假设。\n"
                f"口径：多空组合的**空头腿**——每期按该因子横截面排序，分数**最高**的 N 只做空；"
                f"多头腿已由固定的多头因子决定，**不归你选**。\n"
                f"目标 = 让多空组合整体的**同池超额**比「空头腿用多头分数镜像」更高（不是要绝对赚钱，"
                f"是要这条空头腿真的带来增量）。\n")
    else:
        task = (f"# 任务\n在加密 4h 横截面面板上，提**一条能做多的选币因子假设**。\n口径：纯做多、"
                f"每期按因子横截面排序选前 N 只做多，目标 = 扣完成本与资金费后**跑赢同池等权**"
                f"（不是要赚钱，是要有超额）。\n")
    parts = [task]
    if direction:
        # 🔴 2026-11-25 老板令：方向按轮次强制交替。实测教训 —— 种子 v2 里写了方向 B，
        # 但 5 轮里 agent 全选了方向 A，方向清单形同摆设。
        parts.append(f"# 🔴 本轮必须走的方向（老板指定，不许换）\n"
                     f"方向 {direction[0]}：{direction[1]}\n"
                     f"**这一轮只许用这个方向**，别拿另一个方向的思路交差。\n")
    if side == "short":
        parts.append("# 🔴 空头腿的三条硬口径\n"
                     "1. 分数**越大越该做空**（不是越小）—— 下游取最高分的 N 只做空。\n"
                     "2. **资金费单独排序已证伪**（种子 §1.1，carry 马甲）：只能当辅助项，"
                     "不许当排序主腿。\n"
                     "3. **不许把多头分数取负号**（种子 :73-74）：空头腿要有独立的经济含义。\n")
    parts.append(f"# 面板字段\n{FIELDS}\n")
    parts.append(f"# 已探索/已证伪的机制（别重做、别换皮）\n"
                 + ("\n".join(f"- {x}" for x in explored) if explored else "（无）") + "\n")
    if explored:
        parts.append(f"# ⚠️ 主题分布（换度量不算换机制）\n{theme_census(explored)}\n"
                     f"同一个主题上已有 2 个以上的，**这次不许再碰**，必须换一条完全不同的经济机制。\n")
    if best:
        parts.append(f"# 目前最好的因子（要超过它）\n{json.dumps(best, ensure_ascii=False)}\n")
    if last:
        parts.append(f"# 上一轮结果（从中吸取教训）\n{json.dumps(last, ensure_ascii=False)}\n")
    if seed_text:
        parts.append(f"# 方向参考（不是必须照做）\n{seed_text[:2500]}\n")
    parts.append(f"# 输出\n{HYP_SCHEMA}")
    r = _call([{"role": "user", "content": "\n".join(parts)}], sel=sel, max_tokens=8000)
    return {"hyp": _json_of(r["text"]), "elapsed": r["elapsed"], "model": r["model"]}


def gen_code(*, hyp: dict, explored_ops: list[str], sel: dict, side: str = "long") -> dict:
    parts = [f"# 任务\n把这条假设实现成因子代码。\n",
             f"# 假设\n{json.dumps(hyp, ensure_ascii=False)}\n",
             f"# 面板字段\n{FIELDS}\n"]
    if explored_ops:
        parts.append(f"# 已被用过的算子（可复用，别只换系数）\n{', '.join(explored_ops[:40])}\n")
    parts.append(f"# 代码契约\n{CONTRACT_SHORT if side == 'short' else CONTRACT}")
    r = _call([{"role": "user", "content": "\n".join(parts)}], sel=sel, max_tokens=16000)
    return {"code": _code_of(r["text"]), "elapsed": r["elapsed"], "model": r["model"]}


#: 反馈里给 agent 看的读数键（**按 side 分开**，键名必须与对应评价函数的 `metrics` 同名）。
#:
#: 🔴 2026-11-26 实测踩过：做法 B 沿用纯多的键（`超额(同池,dev)` / `净年化(可交易,dev)`），
#: 而 `evaluate_ls` 的键是 `空头腿超额(dev)` / `组合超额(dev)` / `组合净年化(dev)`
#: ⇒ `met.get()` 全 None ⇒ 反馈里只剩 IC ⇒ agent 第二轮就把建议写成「换机制到…做多」。
#: 判据 = `tests/test_narrow_ls_fixed_long.py` 的 T6（键集必须能看见增量与组合超额）。
FB_KEYS: dict[str, tuple[str, ...]] = {
    "long": ("超额(同池,dev)", "净年化(可交易,dev)", "MDD(可交易,dev)", "夏普(可交易,dev)",
             "换手/天", "卖出次数", "单年最大占比", "IC", "ICIR", "IC_t", "coverage",
             "qualified"),
    "short": ("空头腿超额(dev)", "组合超额(dev)", "镜像超额(dev)", "无空头超额(dev)",
              "组合净年化(dev)", "MDD(可交易,dev)", "夏普(可交易,dev)", "换手/天",
              "卖出次数", "单年最大占比", "IC(空头,已取负)", "ICIR", "IC_t", "coverage",
              "qualified"),
}


def _feedback_keys(met: dict, side: str = "long") -> dict:
    """取反馈要展示的读数（None 的键丢掉，免得 agent 对着空值猜）。"""
    keys = FB_KEYS.get(side) or FB_KEYS["long"]
    return {k: met.get(k) for k in keys if met.get(k) is not None}


def gen_feedback(*, hyp: dict, met: dict, legs: dict | None, sel: dict,
                 side: str = "long") -> dict:
    # 🔴 2026-11-25 修一个让反馈循环残废的 bug：
    # 这里原来取的是**旧口径键**（`LONG_net_ann(dev,h1)` / `LONG_net_mdd(dev,h1)` /
    # `LONG_net_sharpe(dev,h1)` / `LONG_net_ann(dev,h5)`）—— `evaluate` 换成
    # `simulate_strategy` 之后 `met` 里已经没有这些键，`if met.get(k) is not None`
    # 把取不到的全过滤掉 ⇒ 反馈里只剩 IC/ICIR/IC_t/coverage，agent **看不到净年化与超额**。
    # 改取新键，并把「超额」放第一位（老板口径：超额才是目标，净年化会被 beta 骗）。
    #
    # 🔴 2026-11-26 **同一个坑第二次**（做法 B）：`evaluate_ls` 的键名是
    # `空头腿超额(dev)` / `组合超额(dev)` / `组合净年化(dev)`，与纯多的
    # `超额(同池,dev)` / `净年化(可交易,dev)` **不同名**。原样沿用 ⇒ `keep` 里又只剩 IC，
    # agent 看不到「空头腿增量」，实测第二轮就把反馈写成「换机制到…做多」（日志 08:56 实证）。
    # 现在按 side 分键，并在空头模式下 fail-closed：拿不到增量键就当场报错，不许静默降级。
    keep = _feedback_keys(met, side)
    if side == "short" and "空头腿超额(dev)" not in keep:
        raise RuntimeError(
            "做法B 的反馈里没有「空头腿超额(dev)」键 —— metrics 口径与 FB_KEYS 脱节，"
            "agent 会看不到增量并自动转回做多（2026-11-26 实测）。"
            f"实际键：{sorted(met)}")
    # 判读提示：同一个坑每轮都提醒，不指望 agent 自己想起来。
    verdict = ""
    if side == "short":
        _d, _ci = met.get("空头腿超额(dev)"), met.get("组合超额(dev)")
        if isinstance(_d, float):
            if _d <= 0:
                verdict = ("\n🔴 判读：空头腿增量 ≤ 0 ⇒ 这条做空机制**没有跑赢「用多头分数镜像做空」**，"
                           "不构成增量。下一轮换一条做空机制（C 方向的经济含义），"
                           "**不要转回做多** —— 多头腿已固定、不由你选；也不许把多头分数取负号。\n")
            else:
                verdict = ("\n✓ 判读：空头腿增量 > 0 ⇒ 这条做空机制确实带来了增量。"
                           "说清它赚的是谁的钱（谁在高位接了你的货）、为什么能持续、什么市况会失效。\n")
        if isinstance(_ci, float) and _ci <= 0 and not verdict:
            verdict = "\n（组合超额 ≤ 0：多头腿本身也在这段不赚钱，别把账算到空头腿上。）\n"
    else:
        _exc, _net2 = met.get("超额(同池,dev)"), met.get("净年化(可交易,dev)")
        if isinstance(_exc, float):
            if _exc <= 0 and isinstance(_net2, float) and _net2 > 0:
                verdict = ("\n🔴 判读：净年化为正但**超额为负** ⇒ 你选出的组合比「闭眼等权买同池全部标的」"
                           "还差。这**不是 alpha、只是 beta**（跟着大盘涨）。下一轮必须换机制，不是调系数。\n")
            elif _exc > 0:
                verdict = ("\n✓ 判读：超额为正 ⇒ 真的选出了比同池平均更好的标的。"
                           "下一步说清「为什么这个超额能持续」，并检查是不是只靠某一年。\n")
    body = [f"# 你的假设\n{json.dumps(hyp, ensure_ascii=False)}\n",
            (f"# 实测读数（dev 段 = 2021-01-01~2024-12-31，做法B：固定多头 + 你这只空头腿）\n"
             if side == "short" else
             f"# 实测读数（dev 段 = 2021-01-01~2024-12-31，可交易口径）\n")
            + f"{json.dumps(keep, ensure_ascii=False)}\n{verdict}"]
    if legs:
        body.append(f"# 三腿拆解（净 = 价格腿 + funding 腿 + 成本腿）\n{json.dumps(legs, ensure_ascii=False)}\n")
    body.append(f"# 输出\n{FB_SCHEMA_SHORT if side == 'short' else FB_SCHEMA}")
    r = _call([{"role": "user", "content": "\n".join(body)}], sel=sel, max_tokens=6000)
    try:
        fb = _json_of(r["text"])
    except ValueError:
        fb = {"raw": r["text"][:600]}
    return {"feedback": fb, "elapsed": r["elapsed"], "model": r["model"]}


# ------------------------------------------------------------------ 评价
def probe_exec(path: Path, panel: pd.DataFrame) -> tuple[object, str]:
    """先自己跑一遍因子，拿到精确报错（`eval_factor_file` 只 print、不把异常交给调用方）。

    返回 (Series 或 None, 错误文本)。错误文本要能原样喂回模型让它改 —— 所以带 traceback 尾部。
    """
    try:
        spec = importlib.util.spec_from_file_location(f"_probe_{path.stem}", path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        s = m.calculate_factor(panel)
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-900:]}"
    if not isinstance(s, pd.Series):
        return None, f"返回值类型是 {type(s).__name__}，必须是 pd.Series"
    if not s.index.equals(panel.index):
        return None, (f"返回 Series 的 index 与 panel.index 不一致"
                      f"（得到 {len(s)} 行 / 面板 {len(panel)} 行）—— 用 reindex(panel.index) 对齐")
    # 🔴 2026-11-24：光看「类型对、index 对」不够 —— 全 NaN 的因子也能过这两关，
    # 然后被评成「days=0 / IC=None / 四门全红」的**假成功**（e2e2 那轮就是这样）。
    # 覆盖率是硬门（MIN_COV=0.9），太稀疏的直接当实现失败退回自愈。
    nn = int(s.notna().sum())
    cov = nn / max(len(s), 1)
    if nn == 0:
        return None, "因子输出全是 NaN —— 一根 bar 都没有有效值，检查 rolling 窗口/对齐/单位"
    if cov < 0.30:
        return None, (f"因子非 NaN 只有 {cov:.1%}（{nn}/{len(s)} 行）—— 太稀疏，"
                      f"覆盖率门 MIN_COV=0.9 必红；先用 min_periods 放宽预热、或换更稳的字段")
    # 🔴 2026-11-25：**非 NaN 占比 100% 也不等于能算 IC**。实测 6 个因子全部 `非NaN=100%`，
    # 但 coverage 只有 0.006~0.804 —— 差别在"每根 bar 上有几个不同值"：
    # `_stats` 逐 bar 要求 `nunique(factor) >= 3`，同分/0-1 标记/false_score 兜底都会被整根剔掉。
    # 这种因子在评价阶段只会拿到「覆盖 0.01」的红条，白烧 6 分钟 —— 在这里就退回让它重写。
    _lvl = 0
    if s.index.names and "datetime" in s.index.names:
        _lvl = list(s.index.names).index("datetime")
    _nuniq = s.groupby(level=_lvl).nunique()
    _dense = float((_nuniq >= 3).mean())
    if _dense < 0.50:
        return None, (
            f"因子在 {1 - _dense:.0%} 的 bar 上只有 <3 个不同值（每 bar 不同值中位 {_nuniq.median():.0f}）"
            f"—— 这会让逐 bar IC 算不出来、coverage 掉到 0.0x 量级。**必须对所有标的给出连续可比的打分**："
            f"不许用 `false_score=-1.0` 这类兜底常数、不许输出 0/1 或 ±1 标记、不许只在满足条件时才给分而其余留同值。"
            f"如果机制本身是「只在事件发生时触发」，就把它改成「事件强弱」的连续度量（例如距离/幅度/持续时长）。"
        )
    return s, ""


def fix_code(*, code: str, err: str, sel: dict, side: str = "long") -> dict:
    """把报错喂回去让它改代码（RD-Agent 没有这一步；窄调用便宜，加得起）。"""
    body = [f"# 任务\n下面这段因子代码跑不通，按报错改好它。**机制不许换**，只修实现。\n",
            f"# 报错\n```\n{err[:1500]}\n```\n",
            f"# 现有代码\n```python\n{code}\n```\n",
            f"# 代码契约\n{CONTRACT_SHORT if side == 'short' else CONTRACT}"]
    r = _call([{"role": "user", "content": "\n".join(body)}], sel=sel, max_tokens=16000)
    return {"code": _code_of(r["text"]), "elapsed": r["elapsed"], "model": r["model"]}


def _gates_from_sim(sim: dict, *, cov: float | None, n_sell: int,
                    extra: list[tuple[str, bool, str]] | None = None,
                    topnext_bp: float | None = None,
                    topnext_label: str | None = None,
                    ) -> tuple[dict[str, bool], list[str]]:
    """把「一次评价的 sim 结果」变成反向闸（**唯一实现**，纯多与做法 B 共用）。

    2026-11-26 抽出来：做法 B（固定多头 + 只挖空头）要复用同一套闸，再追加一条
    「空头腿超额 > 镜像」。如果两处各写一遍，键名/文案迟早漂 —— 那会让 30 轮老读数
    与新一轮读数不可比。抽取前后用 `工作区/接续会话_20261125/_eval_baseline.py` 钉住
    `evaluate()` 的读数逐位不变。

    `extra` = 追加闸 [(键名, 是否通过, 不通过时的理由)]，追加在最后（键序稳定，便于读 rounds.jsonl）。
    """
    gates: dict[str, bool] = {}
    reasons: list[str] = []
    # 第 ① 条：可交易口径净年化必须为正。这条最基础 —— 亏钱的因子不管其它指标多好看都不算数。
    # （2026-11-25 补：首版只有「样本够不够 / 单期依赖 / 覆盖」三条，
    #  实测 R2 净年化 −97.68% 却 qualified=True ⇒ 反向闸漏掉了「是不是在亏钱」这一层。）
    _net = sim.get("net_ann")
    gates["净年化>0"] = isinstance(_net, float) and _net > 0
    if not gates["净年化>0"]:
        reasons.append(f"可交易净年化 {_net if _net is None else f'{_net:+.2%}'} ≤ 0："
                       f"扣完真实换手成本与资金费之后不赚钱")
    gates[f"交易次数≥{MIN_SELL}"] = n_sell >= MIN_SELL
    if not gates[f"交易次数≥{MIN_SELL}"]:
        reasons.append(f"只卖出 {n_sell} 次 < {MIN_SELL}：样本太少，任何指标都不可信")
    # 第 ② 条：**超额必须为正**（老板 2026-11-25 口径：只赚 beta 直接毙）。
    # 2026-11-25 实测依据：首批 5 轮里 R1 净 +14.32% 但超额 −22.36%、R5 净 +3.96% 但超额 −33.84%
    # ⇒ 两个「净正」的其实都跑输同池等权，赚的只是大盘 beta。
    _exc = sim.get("excess_ann")
    gates["超额>0"] = isinstance(_exc, float) and _exc > 0
    if not gates["超额>0"]:
        reasons.append(
            f"同池超额 {_exc if _exc is None else f'{_exc:+.2%}'} ≤ 0："
            f"跑输「闭眼等权买同池全部标的」⇒ 只有 beta 没有 alpha（老板口径直接毙）")
    # 第 ③ 条：换手太高 ⇒ 成本不可持续。
    _turn = sim.get("turnover_per_day")
    gates[f"换手≤{MAX_TURNOVER:g}/天"] = (not isinstance(_turn, float)) or _turn <= MAX_TURNOVER
    if not gates[f"换手≤{MAX_TURNOVER:g}/天"]:
        reasons.append(
            f"换手 {float(_turn):.2f}/天 > {MAX_TURNOVER:g}/天："
            f"按 5bp+5bp 计约 {float(_turn) * 0.001 * 365:.1%}/年成本，超额撑不住")
    # 第 ④ 条（2026-11-25 老板令「不准出现退化成买入持有的策略」）：换手太低 ⇒ 判退化。
    # 依据：20 轮里 dev 最好的 R18 换手 **0.002/天**、卖出仅 15 次，dev 净 +37.2%
    # ≈ 92 只买入持有 +38.56% —— 它不是 alpha，是「选 10 只 ≈ 买 92 只」的抽样结果。
    gates[f"换手≥{MIN_TURNOVER:g}/天"] = (not isinstance(_turn, float)) or _turn >= MIN_TURNOVER
    if not gates[f"换手≥{MIN_TURNOVER:g}/天"]:
        reasons.append(
            f"换手 {float(_turn):.3f}/天 < {MIN_TURNOVER:g}/天：几乎不交易 ⇒ 退化成「买入持有」，"
            f"读数即使为正也只是抽样/择时运气，不是可复制的 alpha")
    ymax = sim.get("year_contrib_max")
    gates[f"单年占比≤{MAX_YEAR_SHARE:.0%}"] = (ymax is None) or (float(ymax) <= MAX_YEAR_SHARE)
    if not gates[f"单年占比≤{MAX_YEAR_SHARE:.0%}"]:
        reasons.append(f"正面贡献最大的年份占 {float(ymax):.0%} > {MAX_YEAR_SHARE:.0%}：单期依赖")
    gates["覆盖≥0.9"] = (cov is not None) and (float(cov) >= 0.9)
    if not gates["覆盖≥0.9"]:
        reasons.append(f"覆盖 {cov} < 0.9：大量 bar 算不出因子")
    # 第 ⑦⑧ 条（2026-11-26 老板口径）：「盈亏比最好 > 1.5」「基础胜率 ≥ 60%」。
    # 默认阈值读环境变量，缺省 0 = **不判**（老 run 的读数与 qualified 逐位不变）。
    # 逐回合口径见 `eval_core._rt_stats`：这里用 **纯价格腿**（不含资金费）那组，
    # 因为老板要的是「非资金费收益」的盈亏比/胜率。
    _pay = sim.get("payoff_price")
    if PAYOFF_MIN > 0:
        gates[f"盈亏比≥{PAYOFF_MIN:g}"] = isinstance(_pay, float) and _pay >= PAYOFF_MIN
        if not gates[f"盈亏比≥{PAYOFF_MIN:g}"]:
            reasons.append(
                f"纯价格腿盈亏比 {_pay if _pay is None else f'{_pay:.2f}'} < {PAYOFF_MIN:g}："
                f"赚的钱靠少数大赢单，胜率/稳定性不够（老板口径：最好 > 1.5）")
    _win = sim.get("win_rate_price")
    if WIN_RATE_MIN > 0:
        gates[f"胜率≥{WIN_RATE_MIN:.0%}"] = isinstance(_win, float) and _win >= WIN_RATE_MIN
        if not gates[f"胜率≥{WIN_RATE_MIN:.0%}"]:
            reasons.append(
                f"纯价格腿胜率 {_win if _win is None else f'{_win:.1%}'} < {WIN_RATE_MIN:.0%}："
                f"基础胜率不足（老板口径 ≥ 60%），期望全靠盈亏比撑")
    # 第 ⑨ 条（2026-11-27 老板 m05029：「判为不合格」）：头腰差必须 > TOPNEXT_MIN。
    # 为什么放在最后：它是**因子层**的性质（排序在顶部有没有信息），不是策略层读数，
    # 所以它排在 ①~⑧ 那些"策略赚不赚钱"的闸之后 —— 但一旦不过，一律不合格。
    if TOPNEXT_GATE:
        _lbl = topnext_label or f"头腰差>{TOPNEXT_MIN:g}bp"
        _ok = isinstance(topnext_bp, float) and topnext_bp > TOPNEXT_MIN
        gates[_lbl] = _ok
        if not _ok:
            reasons.append(
                f"头腰差（top5 等权 − 紧接其后 5 名等权）= "
                f"{'算不出' if topnext_bp is None else f'{float(topnext_bp):+.2f}bp'} ≤ {TOPNEXT_MIN:g}bp："
                f"排序在顶部不带信息（实测形态：第 1 名 0bp、6~20 名 +1.4bp，钱全在腰部），"
                f"「取前几名」这件事本身无效 ⇒ 按老板 2026-11-27 口径判不合格")
    for key, ok, why in (extra or []):
        gates[key] = bool(ok)
        if not ok:
            reasons.append(why)
    return gates, reasons


def _rank_ic_fast(s, panel: pd.DataFrame, *, start: str, end: str,
                  min_cs: int | None = None) -> float | None:
    """窗口内逐 bar 的 **RankIC 均值**（向量化版；口径与 `eval_core._rank_ic_mean` 一致）。

    为什么要自己写：`eval_core._rank_ic_mean` 是逐 bar `concat + rank + corr` 的循环，
    在 4h 面板（10.6k 根）上要 ~15s；而「按 IC 定向」（老板 2026-11-27 m05029
    「根据 IC 的用法来决定怎么使用这个因子」）每次评价都要跑一遍 ⇒ 必须走矩阵版。

    口径（与 `eval_core._rank_ic_mean` / `factor_metrics.l1_metrics` 同源）：
      · 预测 = bar t 的分数；目标 = `close[t+1]/close[t] - 1`（先 `shift(-1)` 再切窗口）
      · 逐 bar 只取两者都非 NaN 的截面，成员数 ≥ `min_cs` 才参与
      · bar 内对分数与目标各取**平均秩**后算 Pearson（= Spearman RankIC）
      · 返回参与 bar 的算术均值；一根算不出 ⇒ `None`
    """
    mc = int(eval_core.MIN_CS if min_cs is None else min_cs)
    try:
        w = s.unstack("instrument").sort_index()
        px = eval_core._wide(panel, "$close").reindex(index=w.index, columns=w.columns)
        fwd = px.shift(-1) / px - 1.0          # 先 shift，保证窗口末根用窗口外的下一根
        w, fwd = w.loc[start:end], fwd.loc[start:end]
        if w.empty:
            return None
        valid = w.notna() & fwd.notna()
        n = valid.sum(axis=1)
        a = w.where(valid).rank(axis=1, method="average").mask(n < mc)
        b = fwd.where(valid).rank(axis=1, method="average").mask(n < mc)
        am = a.sub(a.mean(axis=1), axis=0)
        bm = b.sub(b.mean(axis=1), axis=0)
        num = (am * bm).sum(axis=1, min_count=1)
        den = a.std(axis=1, ddof=0) * b.std(axis=1, ddof=0) * n
        r = (num / den).replace([float("inf"), float("-inf")], float("nan")).dropna()
        return float(r.mean()) if len(r) else None
    except Exception:  # noqa: BLE001 —— 算不出 ⇒ 调用方按"不翻向"处理（fail-closed 在闸那边）
        return None


def _l1_headline(s, panel: pd.DataFrame, *, start: str, end: str,
                 k: int = 5) -> tuple[float | None, dict]:
    """算「头腰差」（top-k 等权 − 紧接着 k 名等权，单位 bp）+ t 值。

    2026-11-27 老板 m05029 把「头腰差（top5 − 次5）≤ 0」定为**不合格** ⇒ 这条读数进了反向闸。

    口径与 `apps/research_lab/factor_metrics.py::l1_metrics` 的 `top_minus_next_bp` **一致**
    （同一面板、同一根前瞻收益、`rank(method="first")` 降序）；实测两端互证：
    `r9_h1` 本函数 −1.596bp vs 因子层 −1.59bp。

    为什么不直接调 `factor_metrics.l1_metrics`：它还要算 7 档 IC 衰减与分桶，
    在 4h 面板上**单次 41.4s**，而 `evaluate()` 每轮要被调用 3 次（3 个因子）⇒
    多花 2 分钟/轮。这里只算"每根 bar 两行的均值差"，实测 ~1s，够用且不改变判据。
    半衰期（需要多档 lag）在 `rd_loop` 里按需算，不在热路径上。

    失败**不抛异常**：因子本身可能退化/全 NaN，闸那边会以 None 判红并写明「算不出」。
    """
    try:
        w = s.unstack("instrument").sort_index().loc[start:end]
        if w.empty:
            return (None, {"err": "空窗口"})
        px = eval_core._wide(panel, "$close").reindex(index=w.index, columns=w.columns)
        fwd = px.shift(-1) / px - 1.0
        valid = w.notna() & fwd.notna()
        rk = w.where(valid).rank(axis=1, ascending=False, method="first")
        n = valid.sum(axis=1)
        top = fwd.where(rk <= float(k)).mean(axis=1)
        nxt = fwd.where((rk > float(k)) & (rk <= float(2 * k))).mean(axis=1)
        keep = (n >= int(eval_core.MIN_CS)) & top.notna() & nxt.notna()
        d = (top - nxt)[keep]
        if d.empty:
            return (None, {"err": f"没有一根 bar 有效（需每 bar ≥ MIN_CS={eval_core.MIN_CS} 只）"})
        mean_bp = float(d.mean()) * 1e4
        sd = float(d.std(ddof=1)) if len(d) > 1 else 0.0
        t = (float(d.mean()) / sd * (len(d) ** 0.5)) if sd > 0 else None
        return (mean_bp, {"top_minus_next_bp": round(mean_bp, 6),
                          "top_minus_next_t": (round(t, 4) if t is not None else None),
                          "n_bars": int(len(d)), "k": int(k)})
    except Exception as exc:  # noqa: BLE001  —— 评价不能因为"配角指标算不出"整条炸掉
        return (None, {"err": f"{type(exc).__name__}: {exc}"})


def _half_life(s, panel: pd.DataFrame, start: str, end: str) -> int | None:
    """该因子自己的 IC 半衰期（根），算不出返回 None（**不编数**）。

    2026-11-27 老板 m05694：「为什么现在是每根都换？它半衰期 12 根…不是说按照半衰期来的吗？」
    ⇒ 换仓节奏必须由**信息半衰期**决定，不能沿用滞回带的「逐 bar 重排」。
    半衰期只依赖 IC 的衰减形状（与方向无关），所以这里直接吃 `factor_metrics` 的口径；
    延迟 0.9s（实测 r4_h2），可以每因子都算。
    """
    try:
        import factor_metrics as FM  # 延迟导入：避免 narrow_loop 顶层的循环/启动成本
        d = FM.l1_metrics(s, panel, start=start, end=end)
    except Exception:  # noqa: BLE001 - 算不出半衰期是"退化"，退回到显式常量
        return None
    hl = d.get("half_life_bars") if isinstance(d, dict) else None
    try:
        hl = int(hl) if hl is not None else None
    except (TypeError, ValueError):
        return None
    return hl if (hl is not None and hl >= 1) else None


def evaluate(path: Path, panel: pd.DataFrame, *, auto_flip: bool = False,
             hold_band: bool | None = None, rebalance_bars: int | None = None,
             hl_rebalance: bool = False) -> dict:
    """评 **dev 段**（2021-01-01~2024-12-31），OOS 绝不进反馈循环。

    ## 2026-11-25 老板令：主评分改「可交易口径」

    旧口径是 `_stats(dev, H_ALT, decompose=True)` —— 分位组口径、成本按 `2×5bp/h` 均摊。
    实测它把 r3 变体报成 +34.04%，引擎真跑 −77.17%（docs §20.1/§20.4）。**让 agent 爬错坡**。
    现在主评分 = `eval_core.simulate_strategy`：92 只可交易池 + 滞回带（进 `TOP_N` 出 `EXIT_RANK`）
    + 逐 bar 真实换手成本。与引擎同池同规则，读数可直接对 verdict。

    ## 2026-11-25 晚老板拍板：改成多空组合 + 10 只分层加权

    - **多空**（`BOTTOM_N=5`）：做多分数前 5、做空分数后 5，每侧滞回带 进 5 / 出 `EXIT_RANK`(10)，
      **总持仓锁 10 只**（老板：「十个已经是极限，我甚至想继续缩减」）。
      多空的总敞口仍恒为 1.0（每侧 0.5），与纯多的风险预算可比。
    - **分层加权**（`WEIGHT_MODE=tiered`）：每侧前 3 名合计拿 30%、其余 70% 均分
      （老板：「持仓保持 10 只，改分层加权，前 3 名给更大权重」）。
    - 🔴 **多空时 `excess_ann == net_ann`**（不再减同池等权）：多空 beta≈0，它本身就是 alpha；
      纯多的超额必须减基准，因为纯多是 beta 搬运工。
    - **资金费按持仓符号**：多头付费、空头**收**费 —— 这是多空的天然优势，
      也是「纯多正面刚不过 congs/equal-weight」的结构性原因之一。

    ## 评分结构（agent 每轮看到这些）

    - **主**：`excess_ann`（对同池等权超额，**这才是目标**）与 `net_ann`（净年化，会被 beta 骗）
    - **腿**：`price_leg_ann` / `funding_leg_ann` / `cost_leg_ann`（成本腿显形，才知道贵在哪）
    - **副**：`IC` / `IC_t` / `coverage`（防 0 区分度信号混进来）
    - **反向闸**（2026-11-25 五条，全过才 `qualified`）：
      ① `净年化>0`（亏钱不算）② `超额>0`（跑输同池等权 = 只有 beta，直接毙）
      ③ `n_sell ≥ MIN_SELL`（交易太少）④ `year_contrib_max ≤ MAX_YEAR_SHARE`（单期依赖）
      ⑤ `MIN_TURNOVER ≤ turnover_per_day ≤ MAX_TURNOVER`（太低=退化成买入持有；太高=成本撑不住）

    反向闸不通过时 `ok=True` 但 `qualified=False` 并把理由写进 `gates` ——
    让 agent 看到「你分数高但不算数」，而不是被静默丢掉。

    ## 换仓口径（2026-11-27 老板 m05694）

    缺省（三个新参都不传）= **滞回带 + 逐 bar 重排**（历史口径，逐位可比）。
    `hl_rebalance=True` = **按该因子的 IC 半衰期换仓**（`hold_band=False`、
    `rebalance_bars=半衰期`），这才是老板要的口径：中间 H 根不动，到点才重排一次。
    换手/赔率/胜率/价腿/九条闸全部在这个口径下算，所以读数与"真打算怎么交易"一致。
    """
    s, err = probe_exec(path, panel)
    if s is None:
        return {"ok": False, "err": err}
    # 按 IC 定向（老板 2026-11-27 m05029「反向族正面立项…根据 IC 的用法来决定怎么使用这个因子」）：
    # 只用 **dev 段** RankIC 的符号决定用正向还是反向；OOS 绝不参与（那是未来数据）。
    # 缺省 `auto_flip=False` ⇒ 与老读数逐位可比（历史 run 全部是正向口径）。
    flip = False
    # 无论翻不翻都算一遍 RankIC：①翻向判据要用它 ②审阅时必须能看到「这条因子本来是正向还是反向」。
    # 成本 0.38s（`_rank_ic_fast` 实测，vs `eval_core._rank_ic_mean` 的 ~15s），可以每轮都算。
    rank_ic = _rank_ic_fast(s, panel, start=eval_core.DEV_START, end=eval_core.DEV_END)
    if auto_flip and isinstance(rank_ic, float) and rank_ic < 0:
        s = -s
        flip = True
    # 换仓口径（2026-11-27 老板 m05694）：只有显式要求/传参时才改，缺省一键不加 ⇒ 老读数逐位不变。
    sim_kw: dict = {}
    hl_used: int | None = None
    if hl_rebalance:
        if hold_band is None:
            hold_band = False          # 半衰期换仓：中间不动，没有"掉出前 10 才卖"的带
        if rebalance_bars is None:
            hl_used = _half_life(s, panel, eval_core.DEV_START, eval_core.DEV_END)
            rebalance_bars = int(hl_used) if hl_used else HL_FALLBACK
    if hold_band is not None:
        sim_kw["hold_band"] = bool(hold_band)
    if rebalance_bars is not None:
        sim_kw["rebalance_bars"] = max(1, int(rebalance_bars))
        if hl_used is None and hl_rebalance:
            hl_used = sim_kw["rebalance_bars"]
    sim = eval_core.simulate_strategy(
        s, panel, top_n=TOP_N, exit_rank=EXIT_RANK,
        bottom_n=BOTTOM_N, exit_rank_short=EXIT_RANK_SHORT, weight_mode=WEIGHT_MODE,
        start=eval_core.DEV_START, end=eval_core.DEV_END, **sim_kw)
    if not sim.get("n_days"):
        return {"ok": False,
                "err": (f"可交易口径 days(dev)=0 —— 没有任何 bar 进入统计"
                        f"（每根 bar 有效标的数须 ≥ MIN_CS={eval_core.MIN_CS}；"
                        f"n_names_med={sim.get('n_names_med')}）")}
    # 副指标：横截面 IC（不带 decompose，省一次三腿计算）
    st = eval_core._stats(s, panel, eval_core.DEV_START, eval_core.DEV_END,
                          h=eval_core.H_ALT, mode="long")
    ic = st.get("IC")
    ic_t = st.get("IC_t")
    cov = st.get("coverage")

    # -------------------------------------------------- 反向闸（能变红）
    n_sell = int(sim.get("n_sell") or 0)
    # 头腰差（老板 2026-11-27 m05029）：因子层的「取前几名到底有没有用」，进第 ⑨ 条闸。
    tnext, l1 = _l1_headline(s, panel, start=eval_core.DEV_START, end=eval_core.DEV_END)
    gates, reasons = _gates_from_sim(sim, cov=cov, n_sell=n_sell, topnext_bp=tnext)
    ymax = sim.get("year_contrib_max")
    qualified = all(gates.values())

    legs = {
        "净年化": sim.get("net_ann"),
        "超额(同池)": sim.get("excess_ann"),
        "价格腿": sim.get("price_leg_ann"),
        "funding腿": sim.get("funding_leg_ann"),
        "成本腿": sim.get("cost_leg_ann"),
        # 纯价格腿（扣成本、剔除资金费）：2026-11-26 老板口径的排序/判据口径
        "纯价格腿": sim.get("price_net_ann"),
        "换手/天": sim.get("turnover_per_day"),
        "h": eval_core.H_ALT,
    }
    legs = {k: (round(float(v), 6) if isinstance(v, (int, float)) else v) for k, v in legs.items()}
    met = {
        # —— 主评分（可交易口径，与引擎对齐）。🔴 超额排第一：它是老板口径的判据，
        #     净年化会被 beta 骗（2026-11-25 首批 5 轮两只净正、超额全负）。
        "超额(同池,dev)": sim.get("excess_ann"),
        "净年化(可交易,dev)": sim.get("net_ann"),
        "毛年化(可交易,dev)": sim.get("gross_ann"),
        # —— 纯价格腿（2026-11-26 加）：剔除资金费后的净年化，老板新挖掘的**排序指标**
        "纯价格腿年化(dev)": sim.get("price_net_ann"),
        # 2026-11-26 老板 m03853：显式加权评分（满 1；任一硬闸不过 ⇒ 0）
        "评分(score)": eval_core.score_of(sim, gates=gates)["score"],
        # 2026-11-27 加：**不看闸的探索分**。为什么需要两条 —— 硬闸是合格判据，
        # 「单年占比 ≤70%」这类闸一次就能把整批因子打成 0 分（实测 R4.2 在 4h 上 79% ⇒
        # 评分 0.0），SOTA 演进于是失去梯度、模型看不到"谁更好一点"。所以：
        #   评分(score)          = 合格分，进闸、fail-closed，报告里判 qualified 用
        #   探索分(score,不看闸) = 只按分项加权排梯度，供挖掘循环排序 / SOTA 演进用
        # 两者都不含资金费腿，口径一致；差别只在"要不要被闸清零"。
        "探索分(score,不看闸)": eval_core.score_of(sim, gates=None)["score"],
        "MDD(可交易,dev)": sim.get("mdd"),
        "夏普(可交易,dev)": sim.get("sharpe"),
        "换手/天": sim.get("turnover_per_day"),
        "卖出次数": n_sell,
        "单年最大占比": ymax,
        # —— 逐回合（round-trip）统计：老板要的盈亏比/胜率，两套口径都给
        "回合数": sim.get("rt_n"),
        "回合(多/空)": f"{sim.get('rt_n_long')}/{sim.get('rt_n_short')}",
        "胜率(纯价格腿)": sim.get("win_rate_price"),
        "盈亏比(纯价格腿)": sim.get("payoff_price"),
        "胜率(全成本)": sim.get("win_rate"),
        "盈亏比(全成本)": sim.get("payoff"),
        "均盈/均亏(纯价格腿)": f"{sim.get('avg_win_price')}/{sim.get('avg_loss_price')}",
        # —— 副指标
        "IC": ic, "ICIR": st.get("ICIR"), "IC_t": ic_t, "coverage": cov,
        # —— 因子层 L1（2026-11-27 老板 m05029）：头腰差进闸，t 只作报告
        "头腰差(bp)": tnext,
        "头腰差t": l1.get("top_minus_next_t"),
        # 按 IC 定向的留痕：`翻向=True` ⇒ 上面的所有读数都是**取负之后**的（= 反向族正面立项）
        "翻向(auto_flip)": flip,
        "RankIC(dev,正向)": rank_ic,
        # 换仓口径留痕（2026-11-27 老板 m05694）：不写清楚，读者分不清这份读数是
        # 「按半衰期换仓」还是「滞回带逐 bar 重排」—— 同一因子两者可以差几十个百分点。
        "换仓口径": (f"半衰期 {hl_used} 根" if hl_used
                    else ("指定 {0} 根".format(sim_kw["rebalance_bars"]) if "rebalance_bars" in sim_kw
                          else "滞回带(每根重排)")),
        "半衰期(根)": hl_used,
        # —— 口径标记：这些读数**只对 dev 有效**，不能当 OOS 结论
        "口径": f"可交易(池={len(panel.index.get_level_values(0).unique())}只,"
                f"进{TOP_N}出{EXIT_RANK},成本{sim.get('cost_rate'):.4f})",
        "scope": "dev-only", "h": eval_core.H_ALT,
        "qualified": qualified,
    }
    return {"ok": True, "metrics": met, "legs": legs,
            "gates": gates, "qualified": qualified, "reasons": reasons,
            "short_sample": bool(sim.get("short_sample"))}


# -------------------------------------------------------------- 做法 B：固定多头 + 只挖空头
def _ls_group(sim: dict) -> dict:
    """把一次 `simulate_strategy` 的读数裁成对照表要用的那几列（rounds.jsonl 用它留痕）。"""
    keys = ("excess_ann", "net_ann", "gross_ann", "mdd", "sharpe", "turnover_per_day",
            "n_sell", "n_buy", "year_contrib_max", "n_names_med", "n_short_med",
            # 2026-11-26 加：纯价格腿 + 逐回合（老板口径的盈亏比/胜率）
            "price_net_ann", "win_rate_price", "payoff_price", "rt_n")
    out: dict = {}
    for k in keys:
        v = sim.get(k)
        out[k] = (round(float(v), 6) if isinstance(v, (int, float)) else v)
    return out


def evaluate_ls(short_path: Path, panel: pd.DataFrame, *, long_s,
                start: str | None = None, end: str | None = None,
                hold_band: bool | None = None, rebalance_bars: int | None = None,
                hl_rebalance: bool = False) -> dict:
    """做法 B 的评价：**固定多头 + 候选空头**，三组同口径对照。

    2026-11-26 老板令（「走 B」）—— 目的不是再挖一条多头，而是回答
    **「独立的空头腿到底有没有增量」**。所以每评一个候选都要同时算出三组：

    | 组 | 多头 | 空头 | 含义 |
    |:--|:--|:--|:--|
    | `independent` | 固定多头因子 | **候选空头因子**（独立排名） | 要评的对象 |
    | `mirror` | 固定多头因子 | 多头分数镜像（分最低的 N 只） | 老口径基线 |
    | `no_short` | 固定多头因子 | 不做空 | 空头腿整体的基线 |

    主判据 = `indep.excess_ann − mirror.excess_ann`（**空头腿增量**），
    并要求它 > 0（追加成第 ⑥ 条反向闸）。**只看 indep 的绝对超额会自欺**：
    多头腿本身就能把数字撑起来，那与空头因子无关。

    `start/end` 缺省 = dev 段；OOS 只在循环结束后对最终候选算一次（不许进反馈循环）。

    换仓口径（2026-11-27 老板 m05694）：同 `evaluate()` —— 缺省滞回带逐 bar 重排；
    `hl_rebalance=True` 时按**空头因子自己的** IC 半衰期换仓（`hold_band=False`）。
    """
    if long_s is None:
        return {"ok": False, "err": "固定多头因子没加载成功（long_s=None），拒绝评价"}
    s_sh, err = probe_exec(short_path, panel)
    if s_sh is None:
        return {"ok": False, "err": err, "side": "short"}
    rng = dict(start=start or eval_core.DEV_START, end=end or eval_core.DEV_END)
    # 换仓口径：缺省一键不加（老读数逐位不变）；`hl_rebalance` 时按空头因子半衰期换仓。
    if hl_rebalance:
        if hold_band is None:
            hold_band = False
        if rebalance_bars is None:
            _hl = _half_life(s_sh, panel, rng["start"], rng["end"])
            rebalance_bars = int(_hl) if _hl else HL_FALLBACK
    kw = dict(top_n=TOP_N, exit_rank=EXIT_RANK, exit_rank_short=EXIT_RANK_SHORT,
              weight_mode=WEIGHT_MODE, **rng)
    if hold_band is not None:
        kw["hold_band"] = bool(hold_band)
    if rebalance_bars is not None:
        kw["rebalance_bars"] = max(1, int(rebalance_bars))
    indep = eval_core.simulate_strategy(long_s, panel, bottom_n=BOTTOM_N,
                                        short_factor=s_sh, **kw)
    if not indep.get("n_days"):
        return {"ok": False,
                "err": (f"可交易口径 days={indep.get('n_days')} —— 没有任何 bar 进入统计"
                        f"（每根 bar 有效标的数须 ≥ MIN_CS={eval_core.MIN_CS}；"
                        f"空头腿 n_short_med={indep.get('n_short_med')}）"),
                "side": "short"}
    mirror = eval_core.simulate_strategy(long_s, panel, bottom_n=BOTTOM_N, **kw)
    noshort = eval_core.simulate_strategy(long_s, panel, bottom_n=0, **kw)

    exc_i, exc_m, exc_n = (indep.get("excess_ann"), mirror.get("excess_ann"),
                           noshort.get("excess_ann"))
    delta = (float(exc_i) - float(exc_m)) if isinstance(exc_i, float) and isinstance(exc_m, float) else None
    # 空头因子的 IC：`_stats(mode="long")` 是「分数越高收益越高」的方向，
    # 空头腿要的正好相反 ⇒ 取负号，正数 = 这个空头因子方向对。
    st = eval_core._stats(s_sh, panel, rng["start"], rng["end"], h=eval_core.H_ALT, mode="long")
    ic_raw, cov = st.get("IC"), st.get("coverage")
    ic = (-float(ic_raw)) if isinstance(ic_raw, (int, float)) else None
    n_sell = int(indep.get("n_sell") or 0)
    # 头腰差（2026-11-27 老板 m05029）：空头因子「分数越高越该做空」⇒ 有信息时
    # 「头5名」的前瞻收益应当是**负的**，所以取负号后再与阈值比（正数=方向对）。
    _tnext_sh, _l1_sh = _l1_headline(s_sh, panel, start=rng["start"], end=rng["end"])
    tnext_bp = (-float(_tnext_sh)) if isinstance(_tnext_sh, float) else None
    gates, reasons = _gates_from_sim(
        indep, cov=cov, n_sell=n_sell, topnext_bp=tnext_bp,
        topnext_label=f"空头头腰差>{TOPNEXT_MIN:g}bp",
        extra=[("空头腿超额>镜像", bool(delta is not None and delta > 0),
                f"空头腿增量 {delta if delta is None else f'{delta:+.2%}'} ≤ 0："
                f"独立空头分数没有跑赢「用多头分数镜像做空」⇒ 这条机制不构成增量")])

    legs = {
        "净年化": indep.get("net_ann"), "超额(同池)": indep.get("excess_ann"),
        "价格腿": indep.get("price_leg_ann"), "funding腿": indep.get("funding_leg_ann"),
        "成本腿": indep.get("cost_leg_ann"), "换手/天": indep.get("turnover_per_day"),
        "镜像超额": exc_m, "无空头超额": exc_n, "空头腿增量": delta,
        "h": eval_core.H_ALT,
    }
    legs = {k: (round(float(v), 6) if isinstance(v, (int, float)) else v) for k, v in legs.items()}
    met = {
        # 第一条永远是这次要回答的问题：空头腿有没有增量。
        "空头腿超额(dev)": delta,
        "组合超额(dev)": exc_i,
        "镜像超额(dev)": exc_m,
        "无空头超额(dev)": exc_n,
        "组合净年化(dev)": indep.get("net_ann"),
        "镜像净年化(dev)": mirror.get("net_ann"),
        "MDD(可交易,dev)": indep.get("mdd"),
        "夏普(可交易,dev)": indep.get("sharpe"),
        "换手/天": indep.get("turnover_per_day"),
        "卖出次数": n_sell,
        "单年最大占比": indep.get("year_contrib_max"),
        # 纯价格腿 + 逐回合（2026-11-26 老板口径）
        "纯价格腿年化(dev)": indep.get("price_net_ann"),
        "评分(score)": eval_core.score_of(indep, gates=gates)["score"],
        # 不看闸的探索分（同 evaluate()：硬闸清零会让整批因子同分、SOTA 没梯度）
        "探索分(score,不看闸)": eval_core.score_of(indep, gates=None)["score"],
        "纯价格腿增量(dev)": (
            (float(indep.get("price_net_ann")) - float(mirror.get("price_net_ann")))
            if isinstance(indep.get("price_net_ann"), float)
            and isinstance(mirror.get("price_net_ann"), float) else None),
        "胜率(纯价格腿)": indep.get("win_rate_price"),
        "盈亏比(纯价格腿)": indep.get("payoff_price"),
        "回合数": indep.get("rt_n"),
        "回合(多/空)": f"{indep.get('rt_n_long')}/{indep.get('rt_n_short')}",
        "IC(空头,已取负)": ic, "ICIR": st.get("ICIR"),
        "IC_t": st.get("IC_t"), "coverage": cov,
        # —— 空头因子的 L1（2026-11-27 老板 m05029）：头腰差取负号（分数高=该做空=未来跌）
        "空头头腰差(bp)": tnext_bp,
        "空头头腰差t": _l1_sh.get("top_minus_next_t"),
        "空头RankIC(已取负)": (
            -float(_l1_sh["rank_ic_mean"]) if isinstance(_l1_sh.get("rank_ic_mean"), (int, float))
            else None),
        "口径": (f"做法B(固定多头+候选空头,池={len(panel.index.get_level_values(0).unique())}只,"
                 f"进{TOP_N}出{EXIT_RANK}/空{TOP_N}出{EXIT_RANK_SHORT},"
                 f"成本{indep.get('cost_rate'):.4f})"),
        # 换仓口径留痕（2026-11-27 老板 m05694）：与 `evaluate()` 同名同义。
        "换仓口径": (f"半衰期 {kw['rebalance_bars']} 根" if hl_rebalance
                    else ("指定 {0} 根".format(kw["rebalance_bars"]) if "rebalance_bars" in kw
                          else "滞回带(每根重排)")),
        "半衰期(根)": (int(kw["rebalance_bars"])
                      if (hl_rebalance and "rebalance_bars" in kw) else None),
        "scope": "dev-only", "h": eval_core.H_ALT,
        "qualified": all(gates.values()),
    }
    return {"ok": True, "metrics": met, "legs": legs, "gates": gates,
            "qualified": all(gates.values()), "reasons": reasons, "side": "short",
            "short_sample": bool(indep.get("short_sample")),
            "ls": {"independent": _ls_group(indep), "mirror": _ls_group(mirror),
                   "no_short": _ls_group(noshort)}}



def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        prog="narrow_loop",
        description="窄循环（默认挖掘后端）：五步窄任务 + 分数反馈，343.6s/轮实测")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--model", default="", help="留空=自动选（免费优先）")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--dry-run", action="store_true", help="只生成假设与代码，不评价")
    ap.add_argument("--panel", default=str(PANEL), help=f"面板 parquet（默认 {PANEL}）")
    ap.add_argument("--seed", default=str(SEED), help=f"种子文件（默认 {SEED}）")
    ap.add_argument("--long-factor", default="",
                    help="做法B：固定多头因子文件（给了它 ⇒ 只挖空头腿，"
                         "每轮方向取自 SHORT_DIRECTIONS，评价用 evaluate_ls 三组对照）")
    a = ap.parse_args(argv)

    panel_path = Path(a.panel)
    seed_path = Path(a.seed)
    if not panel_path.is_file() and not a.dry_run:
        print(f"✗ 面板不存在：{panel_path}")
        return 2
    # 🔴 频率一致性守门（fail-closed）：`eval_core` 的 BARS_YEAR/H_MAIN/H_ALT 在**模块导入时**
    # 求值，本模块导入时已按默认 PANEL 调过 freq_adapt.apply_env。若 --panel 换了频率，
    # 读数会错口径（1h 面板按 365 根/年算 ⇒ 年化放大 24 倍），必须当场拒绝而不是静默跑。
    if panel_path.is_file():
        info = freq_adapt.infer(panel_path)
        want = {"bars_year": info["bars_year"], "h": info["h"], "h5": info["h5"]}
        got = {"bars_year": eval_core.BARS_YEAR, "h": eval_core.H_MAIN, "h5": eval_core.H_ALT}
        if want != got:
            print(f"✗ 频率口径不一致：面板推断 {want}（{info['freq']}）vs eval_core 实际 {got}")
            print("  ⇒ 拒绝运行（读数会错口径）。手工设 ADATA_RESEARCH_BARS_YEAR/H/H5 "
                  "为面板真实频率后重跑。")
            return 2
        print(f"⊙ 频率口径：{info['freq']}（bars_year={got['bars_year']} "
              f"h={got['h']} h5={got['h5']}）✓")

    out = Path(a.out_dir) if a.out_dir else (
        WORK / "runs" / f"narrow-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True, exist_ok=True)

    sel = ({"model": a.model, "credit": None, "reason": "手动指定",
            "chain": [a.model], "quota": None}
           if a.model else model_picker.choose(need_tools=False))
    print(f"=== 窄循环 rounds={a.rounds} model={sel['model']} ===")
    print(f"选择理由：{sel['reason']}")
    print(f"out={out}")

    seed_text = seed_path.read_text(encoding="utf-8") if seed_path.exists() else ""
    if not seed_text:
        print(f"⚠️ 种子文件不存在或为空：{seed_path}（继续，但 agent 没有排除表）")
    # dry-run 只测 LLM 链路，不加载 700 万行面板（省 1.5 GB 内存、省 20s）
    panel = None if a.dry_run else eval_core.load_panel(panel_path)
    # 做法 B：固定多头因子（一次性加载，后续每轮复用同一个 Series）
    ls_mode = bool(a.long_factor)
    long_s = None
    if ls_mode:
        long_path = Path(a.long_factor)
        if not long_path.is_file():
            print(f"✗ --long-factor 不存在：{long_path}")
            return 2
        if panel is None:
            print(f"LONG={long_path.name}（dry-run 不加载分数）")
        else:
            long_s, lerr = probe_exec(long_path, panel)
            if long_s is None:
                # fail-closed：多头腿都加载不了，后面每一轮的空头读数都无从谈起
                print(f"✗ 固定多头因子跑不起来：\n{lerr}")
                return 2
            print(f"⊙ 做法B：固定多头 = {long_path.name}（{int(long_s.notna().sum())} 个非 NaN 分数）")
    _mode = "ls-fixed-long" if ls_mode else "long"
    if panel is None:
        print(f"PANEL=skip（dry-run）mode={_mode} BARS_YEAR={eval_core.BARS_YEAR}")
    else:
        print(f"PANEL={panel.shape} mode={_mode} BARS_YEAR={eval_core.BARS_YEAR} "
              f"H_MAIN={eval_core.H_MAIN} H_ALT={eval_core.H_ALT}")

    #: 2026-11-25 老板令「每次提三种假设」：一轮里串行试 N 个不同假设，
    #: 每个假设独立走「写代码 → 评价 → 反馈」，best 仍按超额全局排。
    N_HYP = int(os.environ.get("ADATA_NARROW_HYP_PER_ROUND", "3"))

    rounds: list[dict] = []
    explored: list[str] = []
    ops: list[str] = []
    best: dict | None = None
    last: dict | None = None

    for r in range(1, a.rounds + 1):
        if ls_mode:
            # 做法 B：方向清单换成 C（做空侧），按轮次轮转 5 条子机制
            _dtag, _ddesc = SHORT_DIRECTIONS[(r - 1) % len(SHORT_DIRECTIONS)]
            _side = "short"
            print(f"\n=== ROUND {r}（空头腿方向 {_dtag}，{N_HYP} 个假设）===")
        else:
            # 方向按轮次强制交替（老板 2026-11-25 令：超跌反弹 + 突破形成趋势两个方向都要试）
            _dtag, _ddesc = DIRECTIONS[(r - 1) % len(DIRECTIONS)]
            _side = "long"
            print(f"\n=== ROUND {r}（强制方向 {_dtag}，{N_HYP} 个假设）===")
        for k in range(1, N_HYP + 1):
            print(f"\n--- R{r}.{k} ---")
            t_round = time.time()
            rec: dict = {"round": r, "hyp_idx": k, "model": sel["model"],
                         "direction": _dtag, "side": _side}
            try:
                h = gen_hypothesis(seed_text=seed_text, explored=explored, best=best,
                                   last=last, sel=sel, direction=(_dtag, _ddesc),
                                   side=_side)
                hyp = h["hyp"]
                rec["hyp"] = hyp
                rec["t_hyp"] = {"elapsed": h["elapsed"], "model": h["model"]}
                print(f"[假设 {h['elapsed']}s] {hyp.get('mechanism')} — {hyp.get('formula', '')[:80]}")

                c = gen_code(hyp=hyp, explored_ops=ops, sel=sel, side=_side)
                rec["t_code"] = {"elapsed": c["elapsed"], "model": c["model"]}
                f = out / f"factor_r{r}_h{k}.py"
                f.write_text(c["code"], encoding="utf-8")
                print(f"[代码 {c['elapsed']}s] {f.name} {len(c['code'])} 字符")

                if a.dry_run:
                    rec["status"] = "dry_run"
                else:
                    t0 = time.time()
                    if ls_mode:
                        ev = evaluate_ls(f, panel, long_s=long_s)
                    else:
                        ev = evaluate(f, panel)
                    # 🔴 代码自愈：跑不通就把报错喂回去改（最多 2 次）。机制不许换、只修实现。
                    # 2026-11-24 实测：agent 第一版就踩了 `dropna(how=...)`（本机 pandas 会报错），
                    # 没有这步的话 5 轮里会白扔好几轮。
                    fixes: list[dict] = []
                    for attempt in range(3):
                        if ev.get("ok") or a.dry_run:
                            break
                        if attempt == 2:
                            break
                        print(f"  ↻ 自愈 {attempt + 1}/2：把报错喂回去改代码")
                        try:
                            fx = fix_code(code=f.read_text(encoding="utf-8"),
                                          err=str(ev.get("err") or ""), sel=sel, side=_side)
                            f.write_text(fx["code"], encoding="utf-8")
                            fixes.append({"elapsed": fx["elapsed"], "model": fx["model"],
                                          "err_before": str(ev.get("err") or "")[:300]})
                            print(f"  ↻ 改好了 {len(fx['code'])} 字符（{fx['elapsed']}s）")
                            ev = (evaluate_ls(f, panel, long_s=long_s) if ls_mode
                                  else evaluate(f, panel))
                        except Exception as e2:  # noqa: BLE001
                            print(f"  ↻ 自愈失败：{type(e2).__name__}: {e2}")
                            break
                    if fixes:
                        rec["fixes"] = fixes
                    rec["t_eval"] = round(time.time() - t0, 1)
                    rec.update(ev)
                    if ev.get("ok"):
                        m = ev["metrics"]
                        # 做法 B 的「排序指标」= 空头腿增量（相对镜像）；纯多 = 同池超额。
                        # 两个口径的键名不同，这里显式分开，别指望同一个 key 通用。
                        _k_rank = "空头腿超额(dev)" if ls_mode else "超额(同池,dev)"
                        _k_net = "组合净年化(dev)" if ls_mode else "净年化(可交易,dev)"
                        _k_ic = "IC(空头,已取负)" if ls_mode else "IC"
                        exc = m.get(_k_rank)                      # 排序指标（ls = 增量）
                        exc_abs = (m.get("组合超额(dev)") if ls_mode else exc)  # 组合绝对超额
                        net = m.get(_k_net)
                        ic = m.get(_k_ic)
                        _mdd = m.get("MDD(可交易,dev)")
                        _turn = m.get("换手/天")
                        # 🔴 别把三元表达式套在 f-string 外层：`f"{m['IC']:.4f}" if cond else ...`
                        # 会**先求值 f-string**再判断条件 ⇒ IC 为 None 时
                        # `TypeError: unsupported format string passed to NoneType.__format__`
                        # （2026-11-24 e2e4 就这么崩的，而评价其实已经成功）。
                        if isinstance(net, float) or isinstance(exc, float):
                            parts = []
                            if isinstance(exc, float):
                                parts.append(("空头腿增量=" if ls_mode else "超额=") + f"{exc:+.2%}")
                            if ls_mode and isinstance(exc_abs, float):
                                parts.append(f"组合超额={exc_abs:+.2%}")
                            if isinstance(net, float):
                                parts.append(f"净年化={net:+.2%}")
                            if isinstance(ic, float):
                                parts.append(f"IC={ic:.4f}")
                            if isinstance(_mdd, float):
                                parts.append(f"MDD={_mdd:+.2%}")
                            if isinstance(_turn, float):
                                parts.append(f"换手={_turn:.2f}/天")
                            print(f"[评价 {rec['t_eval']}s] " + " ".join(parts))
                        else:
                            print(f"[评价 {rec['t_eval']}s] 读数不全：exc={exc} net={net}")
                        # 反向闸（2026-11-25 老板令）：分数好看但样本太少 / 只赚某一年 ⇒ 不算数
                        _g = ev.get("gates") or {}
                        if _g:
                            print("  闸：" + " ".join(f"{k}{'✓' if v else '✗'}"
                                                     for k, v in _g.items()))
                        for _rs in (ev.get("reasons") or []):
                            print(f"  ⚠️ {_rs}")
                        # 副指标：横截面门槛（IC 显著不等于能赚钱，只作辅助）
                        _ic = m.get(_k_ic) or 0.0
                        _t = m.get("IC_t") or 0.0
                        _cov = m.get("coverage") or 0.0
                        print(f"  副指标：|IC|={abs(_ic):.4f}"
                              f"{'✓' if abs(_ic) >= 0.02 else '✗'} "
                              f"|t|={abs(_t):.2f}{'✓' if abs(_t) >= 3 else '✗'} "
                              f"cov={_cov:.3f}{'✓' if _cov >= 0.9 else '✗'}")
                        fb = gen_feedback(hyp=hyp, met=m, legs=ev.get("legs"), sel=sel,
                                          side=_side)
                        rec["feedback"] = fb["feedback"]
                        rec["t_fb"] = {"elapsed": fb["elapsed"], "model": fb["model"]}
                        print(f"[反馈 {fb['elapsed']}s] {fb['feedback'].get('next', '')[:100]}")
                        # 同样别把三元套在 f-string 外面（net/exc 可能是 None）
                        if ls_mode:
                            note = (f" ⇒ 空头腿增量 {exc:+.2%}" if isinstance(exc, float)
                                    else " ⇒ 空头腿增量 n/a")
                            note += (f" / 组合超额 {exc_abs:+.2%}" if isinstance(exc_abs, float) else "")
                        else:
                            note = (f" ⇒ 超额 {exc:+.2%}" if isinstance(exc, float) else " ⇒ 超额 n/a")
                        note += (f" / 净 {net:+.2%}" if isinstance(net, float) else "")
                        if ev.get("qualified") is False:
                            note += "（未过反向闸）"
                        explored.append(f"{hyp.get('mechanism')}（{hyp.get('formula', '')[:40]}）{note}")
                        # 🔴 「最好」按**排序指标**排：纯多 = 超额，做法 B = 空头腿增量
                        # （2026-11-25 老板口径：净年化会被 beta 骗；做法 B 的绝对值会被多头腿骗）。
                        if isinstance(exc, float) and (
                                best is None or exc > float(best.get("exc") or -9e9)):
                            best = {"mechanism": hyp.get("mechanism"), "formula": hyp.get("formula"),
                                    "exc": exc, "exc_abs": exc_abs, "net": net, "IC": ic,
                                    "mdd": _mdd, "qualified": ev.get("qualified"),
                                    "factor": f"factor_r{r}_h{k}.py",
                                    "direction": _dtag}
                        last = {"mechanism": hyp.get("mechanism"), "net": net,
                                "feedback": fb["feedback"]}
                    else:
                        print(f"[评价] ✗ {ev.get('err')}")
                        explored.append(f"{hyp.get('mechanism')}（实现失败）")
                        last = {"mechanism": hyp.get("mechanism"), "net": None,
                                "feedback": {"why": ev.get("err")}}
                    rec["status"] = "ok" if ev.get("ok") else "eval_failed"
            except Exception as e:  # noqa: BLE001
                rec["status"] = "error"
                rec["err"] = f"{type(e).__name__}: {e}"
                print(f"✗ R{r}.{k} 失败：{rec['err']}")
                if "-v" in (argv or sys.argv):
                    traceback.print_exc()
            rec["elapsed"] = round(time.time() - t_round, 1)
            rounds.append(rec)
            with (out / "rounds.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"--- R{r}.{k} 结束 {rec['elapsed']}s status={rec['status']} ---")

    llm = sum(v["elapsed"] for rec in rounds for k, v in rec.items()
              if k.startswith("t_") and isinstance(v, dict) and "elapsed" in v)
    ev_sum = sum(rec.get("t_eval", 0) or 0 for rec in rounds)
    total = sum(rec["elapsed"] for rec in rounds)
    print(f"\n=== 汇总 {len(rounds)} 轮 ===")
    print(f"总墙钟 {total:.1f}s（平均 {total / max(len(rounds), 1):.1f}s/轮）")
    print(f"LLM 累计 {llm:.1f}s（占 {llm / max(total, 1e-9):.0%}）· 本地评价累计 {ev_sum:.1f}s")
    ok = [r for r in rounds if r.get("ok")]
    # dry-run 不评价，`ok` 天然为空 —— 但它验证的链路本身就是成功的，不能被判成失败。
    # 🔴 2026-11-25 转正时修：原型算了 `good` 却仍 `return 0 if ok else 1` ⇒ dry-run 恒 rc=1
    # （`cli.py native-run --dry-run` 实测踩到）。判据要用 `good`。
    good = ok or [r for r in rounds if r.get("status") == "dry_run"]
    print(f"成功评价 {len(ok)}/{len(rounds)} 轮"
          + (f"（dry-run {len(good)} 轮链路已验）" if not ok and good else ""))
    if best:
        _be, _bn = best.get("exc"), best.get("net")
        _label = "最好（按空头腿增量排）" if ls_mode else "最好（按超额排）"
        _mname = "空头腿增量" if ls_mode else "超额"
        print(_label + "：" + str(best.get("mechanism"))
              + (f" {_mname} {_be:+.2%}" if isinstance(_be, float) else f" {_mname} n/a")
              + (f" 净 {_bn:+.2%}" if isinstance(_bn, float) else "")
              + f" IC {best.get('IC')} 过闸={best.get('qualified')}")

    # ---------------------------------------------------------------- OOS 复核（只在循环结束后）
    # 🔴 OOS 绝不进反馈循环（见模块 docstring 口径纪律）：这里只对**最终选出的那一个**候选
    # 算一次全窗口 OOS，写进 summary.json 供验收；不回头影响已跑完的轮次、也不进 prompt。
    oos: dict | None = None
    if ls_mode and best and best.get("factor") and panel is not None and not a.dry_run:
        bpath = out / str(best["factor"])
        if bpath.is_file():
            print(f"\n=== OOS 复核（{bpath.name}，固定多头 + 该空头腿）===")
            ev_oos = evaluate_ls(bpath, panel, long_s=long_s,
                                 start=eval_core.OOS_START, end=eval_core.OOS_END)
            if ev_oos.get("ok"):
                _m = ev_oos["metrics"]
                oos = {"factor": bpath.name, "ls": ev_oos.get("ls"),
                       "metrics": {k: _m.get(k) for k in (
                           "空头腿超额(dev)", "组合超额(dev)", "镜像超额(dev)", "无空头超额(dev)",
                           "组合净年化(dev)", "镜像净年化(dev)", "MDD(可交易,dev)",
                           "夏普(可交易,dev)", "换手/天", "qualified")},
                       "gates": ev_oos.get("gates")}
                print("  OOS：" + " ".join(
                    f"{k}={v:+.2%}" if isinstance(v, float) and k.endswith(("(dev)",))
                    else f"{k}={v}" for k, v in oos["metrics"].items() if v is not None))
            else:
                oos = {"factor": bpath.name, "err": ev_oos.get("err")}
                print(f"  OOS 复核失败：{ev_oos.get('err')}")

    (out / "summary.json").write_text(
        json.dumps({"model": sel["model"], "reason": sel["reason"], "rounds": len(rounds),
                    "mode": _mode, "long_factor": (a.long_factor or None),
                    "n_hyp_per_round": N_HYP,
                    "total_s": round(total, 1), "llm_s": round(llm, 1),
                    "eval_s": round(ev_sum, 1), "best": best, "oos": oos,
                    "n_ok": len(ok), "n_dry_run": len(good) - len(ok),
                    "per_round_s": [r["elapsed"] for r in rounds]},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
