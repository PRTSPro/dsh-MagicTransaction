# -*- coding: utf-8 -*-
"""研究工场 · 加密场景：把 `QlibFactorScenario` 的「背景」换成我们面板真实的口径。

为什么只换背景：`QlibFactorScenario` 的六段 prompt 里，
`_source_data` 由 `get_data_folder_intro()` 自动生成（会读我们 h5 的列名喂给 LLM），
`_interface` / `_output_format` / `_simulator` 是「h5 进、result.h5 出」的通用契约，
只有 `_background` 写死了世界（原版是 A 股 / CSI300 日频），换这一段，其余照用。

2026-11-27 改造（老板 m05892「重新起 RD Agent 原版跑 10 轮…基于我们给的种子和面板」）：
  ① 频率/池子/成本**不再写死日频 top-60**，由环境变量给（缺省 = 我们 4h × 92 只 × 10bp/边）；
     —— 原版背景写「Daily bars / top-60 / taker 5bp」，而喂进去的面板是 4h × 92 只，
        等于让模型按另一个世界设计因子（实测 2026-11-27 第一轮即如此）。
  ② 种子文件经由 `ADATA_RDAGENT_SEED` 注入到背景末尾（容器里路径形如
     `/workspace/seeds/crypto_xs_4h_ls_price_v1.md`，宿主自测可给本地绝对路径）。

注册：`QLIB_FACTOR_SCEN=crypto_scen.CryptoFactorScenario`
"""
from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path

try:  # 宿主 .venv 没装 rdagent；只有容器里才需要真基类（本地要能 import 本模块跑回归）
    from rdagent.scenarios.qlib.experiment.factor_experiment import QlibFactorScenario as _Base
except ImportError:  # pragma: no cover - 宿主路径
    _Base = object

_HERE = Path(__file__).resolve().parent
_SEED_CAP = 6000  # 种子正文上限（字符）——太长会把 _source_data 挤掉

CRYPTO_BACKGROUND = """\
You are a quantitative researcher on **USDT-margined crypto perpetual futures**.

## Universe
{bars} bars, one row per (symbol, timestamp). Each bar the tradable set is the top
{uni} symbols by rolling quote volume (already filtered by our universe table for listing age
and tradability), so the panel you get is **point-in-time**: delisted / illiquid symbols simply
stop appearing. Never assume every symbol exists on every bar.

## What the panel gives you (columns in the h5 file)
- $open, $high, $low, $close: OHLC in quote currency (USDT)
- $volume: base-asset volume; $amount: quote volume; $trades: number of trades that bar
- $taker_buy_ratio: taker BUY volume / total volume (order-flow imbalance, 0..1)
- $funding_sum: sum of the funding rates settled during that bar (longs pay short when positive)
- $funding_n: number of funding settlements in that bar
- $factor: always 1.0 (adjustment factor, crypto has no splits)

## What makes money here
- Cross-sectional ranking, **long/short**: we go long the top 5 names by your score and short the
  bottom 5, equal weight per leg, gross exposure 1.0.
- Rebalance: we re-rank every H bars, where H is the information half-life of your factor
  (typically 6~48 bars); between rebalances we hold without trading.
- Costs: **taker {cost}bp per side** plus slippage, so a full rebalance costs ~2 x {cost}bp of
  equity; funding is settled per position (longs pay positive funding, shorts receive it).
- The market is 24/7, high volatility; short-term reversal, medium-term momentum, volatility,
  liquidity, order-flow imbalance and funding carry are all economically motivated directions.

## Evaluation you will be scored on
Rank IC between your factor value at bar t and the next-bar return, **plus** the annualised net
return, max drawdown, turnover and payoff ratio of the long/short top-5 / bottom-5 portfolio net
of the costs above. A factor whose information sits in the middle of the ranking (top names are
noise) is useless to us: we need the **head** of the ranking to be predictive.

## Hard rules
- The factor value at bar t may only use data **up to and including** bar t close (rolling
  windows per symbol are fine: group by `level='instrument'` before any `shift`/`rolling`).
- No cross-sectional leakage: never shift or aggregate across instruments in a way that mixes
  different timestamps.
- Keep it simple and robust: a handful of pandas operations beats a complex model.
"""

#: 种子段落标题（回归按这个字符串判断"种子有没有真进去"）
SEED_HEADER = "## Research brief from our team (follow it unless you have a stronger mechanism)"


def _resolve_seed(raw: str) -> Path | None:
    """把 env 里的种子路径解析成宿主可读路径。

    容器里给的是 `/workspace/seeds/xxx.md`（= 挂载点），宿主上同一个文件在模块同级
    `seeds/` 下 —— 两种写法都要能吃，否则容器能读、宿主测不了（或反过来）。
    """
    if not raw:
        return None
    p = Path(raw)
    if raw.startswith("/workspace/"):
        p = _HERE / raw[len("/workspace/") :]
    return p if p.is_file() else None


def seed_guide() -> str:
    """读 `ADATA_RDAGENT_SEED` 指向的种子文件（缺省读本模块 seeds/ 下老板口径那份）。

    返回空串 = 不加种子段（保持原版行为，便于 A/B）；文件不存在时不抛，只在 stdout 提示 ——
    容器里为了一个可选段落而整轮失败不值得，但**绝不能静默**。
    """
    raw = os.environ.get("ADATA_RDAGENT_SEED", "").strip()
    path = _resolve_seed(raw) if raw else (_HERE / "seeds" / "crypto_xs_4h_ls_price_v1.md")
    if path is None or not path.is_file():
        print(f"[crypto_scen] 种子文件没找到（ADATA_RDAGENT_SEED={raw!r}）⇒ 不加种子段")
        return ""
    text = path.read_text(encoding="utf-8").strip()
    if len(text) > _SEED_CAP:
        print(f"[crypto_scen] 种子 {len(text):,} 字符 > {_SEED_CAP}，截断（保头部）")
        text = text[:_SEED_CAP] + "\n\n（种子正文已截断，按上面的要求执行）"
    return text


def background_text() -> str:
    """按环境变量拼背景（缺省 = 我们 4h × 92 只 × 10bp/边的真实口径）。"""
    bars = os.environ.get("ADATA_RDAGENT_BARS", "4-hour").strip() or "4-hour"
    uni = os.environ.get("ADATA_RDAGENT_UNIVERSE_N", "92").strip() or "92"
    cost = os.environ.get("ADATA_RDAGENT_COST_BP", "10").strip() or "10"
    text = CRYPTO_BACKGROUND.format(bars=bars, uni=uni, cost=cost)
    seed = seed_guide()
    if seed:
        text = f"{text}\n{SEED_HEADER}\n\n{seed}\n"
    return text


class CryptoFactorScenario(_Base):  # type: ignore[misc,valid-type]
    def __init__(self) -> None:
        super().__init__()
        self._background = deepcopy(background_text())
