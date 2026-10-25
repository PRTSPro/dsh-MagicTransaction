# -*- coding: utf-8 -*-
r"""apps/live_crypto —— 加密实盘（币安 U 本位合约）。

与 `apps/live`（A 股伪实盘）**并列、互不 import**：两边故障域隔离（AGENTS.md 三层架构口径，
加密域独立成域）。共用原语以后放 `apps/live_core`，不在这里反向依赖 A 股模块。

模块：
  · `risk.py`       下单前风控闸门（纯函数，老板 2026-10-23 定的保守档
                    + 2026-10-24 的 `intraday` 档 = **testnet-only**，5x/3.80）
  · `binance_um.py` 币安 U 本位私有端点客户端（testnet / live）
  · `reconcile.py`  本地台账 vs 交易所真值对账
  · `ledger.py`     本地台账（订单/成交/权益 + 5m 事件仓 `intraday_positions`）
  · `tick.py`       **日频**一轮（目标权重口径：`strategy_bridge` 取最新交易日权重）
  · `intraday.py`   **5m 事件**一轮（`crypto_panic_rev_5m_2layer`：触发→入场→止损/移动止盈/到期）
  · `soak.py`       14 天对账晋级判据
  · `scheduler.py`（在 `apps/live_core`）按 `ADATA_CRYPTO_MODE=daily|intraday` 分派
"""
from __future__ import annotations

__all__ = ["risk", "intraday"]
