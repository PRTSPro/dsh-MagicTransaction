# -*- coding: utf-8 -*-
r"""apps/live_crypto —— 加密实盘（币安 U 本位合约）。

与 `apps/live`（A 股伪实盘）**并列、互不 import**：两边故障域隔离（AGENTS.md 三层架构口径，
加密域独立成域）。共用原语以后放 `apps/live_core`，不在这里反向依赖 A 股模块。

模块：
  · `risk.py`       下单前风控闸门（纯函数，老板 2026-10-23 定的保守档）
  · `binance_um.py` 币安 U 本位私有端点客户端（testnet / live）
  · `reconcile.py`  本地台账 vs 交易所真值对账
  · `ledger.py`     本地台账（订单/成交/权益，duckdb）
  · `scheduler.py`  日频调度（UTC 调仓 + 分钟级对账）
"""
from __future__ import annotations

__all__ = ["risk"]
