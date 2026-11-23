# -*- coding: utf-8 -*-
r"""财务域口径层（Python 侧，纯常量；正本 = 本文件）。

为什么单开一层（DEF-20261110-40）
--------------------------------
「九张财务事实表是哪九张」原先在三处各写一份：
  ① `scripts\v2\落地\财务数据落地.py::FIELDS`（tushare 拉取用的逐表字段串，dict 的键即表名）
  ② `scripts\v2\落地\财务视图重铸.py::TABLES`（建/核 9 个 lake 视图）
  ③ `scripts\v2\质检\财务质检.py`（T6 九张视图判据）—— 2026-11-18 复核：该处**已改为**
     动态 import `财务视图重铸` 并调其 `year_gaps()`，副本已不存在，无需再改。
三处不同源 ⇒ 加一张表只改一处，另一处静默漏掉（视图不建、判据不查），且**没有任何判据会红**。

分工（改这里之前先读）
--------------------
* **表清单**（有哪九张、什么顺序）→ 本文件 `TABLES`，**唯一正本**。
* **逐表字段串**（tushare `fields` 参数、含"默认不显示"字段）→ 仍留在
  `落地\财务数据落地.py::FIELDS`（那是一大坨 tushare 协议数据，且该脚本模块级 import tushare，
  反向依赖会把它拖进来）。
* 两者的一致性由 `财务数据落地.py` 的 **fail-closed 断言**守住：
  `set(FIELDS) == set(TABLES)`，谁少一张、谁多一张，**import 那一刻就炸**，不会静默。

⚠️ 不要在此文件 import 任何带副作用的东西（tushare / duckdb / 网络）——
`落地\财务视图重铸.py`、`质检\财务质检.py` 都要 import 它，而视图重铸的注释写明了
「不 import 财务数据落地 是为了不连带 tushare」。
"""
from __future__ import annotations

__all__ = ["TABLES", "is_fin_table"]

#: 九张财务事实表（顺序 = 事实层目录名 = `FACT_ROOT/<表>/<YYYY>.parquet`）。
#: 加/删表必须同时改 `落地\财务数据落地.py::FIELDS`；不一致会在该脚本 import 时抛 SystemExit。
TABLES: tuple[str, ...] = (
    "income",
    "balancesheet",
    "cashflow",
    "fina_indicator",
    "express",
    "forecast",
    "fina_audit",
    "fina_mainbz",
    "disclosure_date",
)


def is_fin_table(name: str) -> bool:
    """是否是九张财务事实表之一（大小写敏感，与事实层目录名一致）。"""
    return name in TABLES
