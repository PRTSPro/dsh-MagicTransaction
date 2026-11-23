# -*- coding: utf-8 -*-
"""研究工场 · 加密场景：把 `QlibFactorScenario` 的「背景」换成 USDT 永续日频横截面。

为什么只换背景：`QlibFactorScenario` 的六段 prompt 里，
`_source_data` 由 `get_data_folder_intro()` 自动生成（会读我们 h5 的列名喂给 LLM），
`_interface` / `_output_format` / `_simulator` 是「h5 进、result.h5 出」的通用契约，
只有 `_background` 写死了 A 股 / CSI300 的世界观 —— 换这一段，其余照用。

注册：`QLIB_FACTOR_SCEN=crypto_scen.CryptoFactorScenario`
"""
from __future__ import annotations

from copy import deepcopy

from rdagent.scenarios.qlib.experiment.factor_experiment import QlibFactorScenario

CRYPTO_BACKGROUND = """\
You are a quantitative researcher on **USDT-margined crypto perpetual futures**.

## Universe
Daily bars, one row per (symbol, day). Each day the tradable set is the top-60 symbols by
20-day rolling quote volume (already filtered by our universe table for listing age and
tradability), so the panel you get is **point-in-time**: delisted / illiquid symbols simply
stop appearing. Never assume every symbol exists on every day.

## What the panel gives you (columns in the h5 file)
- $open, $high, $low, $close: daily OHLC in quote currency (USDT)
- $volume: base-asset volume; $amount: quote volume; $trades: number of trades that day
- $taker_buy_ratio: taker BUY volume / total volume (order-flow imbalance, 0..1)
- $funding_sum: sum of the 8-hour funding rates settled during that day (longs pay short when positive)
- $funding_n: number of funding settlements that day (usually 3)
- $factor: always 1.0 (adjustment factor, crypto has no splits)

## What makes money here
- Cross-sectional ranking: each day we go long the top quintile and short the bottom quintile,
  equal weight, gross exposure 1.0, rebalanced daily at the close.
- Costs: **taker 5bp per side**, so a full daily rebalance costs ~5bp of equity; funding is
  settled per position (longs pay positive funding, shorts receive it).
- The market is 24/7, no overnight gaps, high volatility, and funding/basis effects are strong.
  Order-flow imbalance ($taker_buy_ratio), funding carry, short-term reversal and medium-term
  momentum, volatility and liquidity conditions are all economically motivated directions.

## Evaluation you will be scored on
Rank IC between your factor value at day t and the next-day return, plus the annualised return
and max drawdown of the long-short quintile portfolio net of the costs above. A factor that only
works in one regime, or that needs look-ahead information, is worthless.

## Hard rules
- The factor value at day t may only use data **up to and including** day t close (rolling
  windows per symbol are fine: group by `level='instrument'` before any `shift`/`rolling`).
- No cross-sectional leakage: never shift or aggregate across instruments in a way that mixes
  different dates.
- Keep it simple and robust: a handful of pandas operations beats a complex model.
"""


class CryptoFactorScenario(QlibFactorScenario):
    def __init__(self) -> None:
        super().__init__()
        self._background = deepcopy(CRYPTO_BACKGROUND)
