# -*- coding: utf-8 -*-
"""研究工场（Research Lab）· 加密因子研究流水线的正式资产。

定位：**假说产能**，不是 alpha 机器 —— 把「一个研究问题」变成「一组带净收益读数、
可复算、可证伪的因子候选」。RD-Agent 只是**第一个可替换后端**（pandas 因子实现 +
h5 面板契约），后端自报读数**不进入结论**，结论只走这里的评价器 / `strategy backtest`。

模块分工（🟢 宿主侧 / 🔵 容器内 / ⚠️ 非默认入口）：

| 模块 | 侧 | 职责 |
|:--|:--|:--|
| **`rd_loop.py`** | 🟢 | **P0 默认挖掘入口**（RD-Agent 骨架：全量 trace + SOTA 演进 + 因子库组合 + 判词；2026-11-27 老板令） |
| `narrow_loop.py` | 🟢 | ⚠️ **非默认入口**·次级资产：窄循环五步，作库被 `rd_loop` 调用（`_call`/`evaluate`/闸） |
| `native_driver.py` | 🟢 | ⚠️ **非默认入口**·遗留：OpenCode 运行时多轮（`--engine serve|legacy`） |
| `ts/` | 🔵 | ✅ **已解冻（2026-12-03）**：时序栈（`ts_*` 子命令在役；评测含资金费净口径） |
| `panel_crypto.py` | 🟢 | ducklake_crypto_v2 → 日频面板 parquet（防前视：is_tradable + qv_20d 前 N） |
| `model_select.py` | 🟢 | OpenCode 模型的**免费优先解析**（逐候选探活；全不可用 fail-closed，不回落付费）—— 两个 driver 共用 |
| `parquet_to_h5.py` | 🔵 | parquet → h5（宿主无 pytables，转换放容器） |
| `crypto_scen.py` | 🔵 | 场景世界观（换掉官方 A 股/CSI300 背景） |
| `crypto_runner.py` | 🔵 | 自建 Runner：面板 IC / 五分位多空 / 成本 / OOS，**不跑 qlib** |
| `crypto_feedback.py` | 🔵 | 自建 feedback：读数表自绘 + 加密判据写进 system prompt |
| `llm_shim.py` `oc_backend.py` | 🔵 | LLM 网关垫片（补 UA/session 头 + 调用账本）与 embedding 适配 |
| `selftest.py` | 🔵 | 评价器自检（已知方向因子 + 随机因子 + 契约键），**可红** |
| `report.py` | 🟢 | 由账本生成人读报告 + 判定（只读事实、不重算） |
| `parity.py` | 🔵 | 对拍：由 `result.h5` 重算读数，与历史账本逐值比对 |
| `cli.py` | 🟢 | 唯一入口（panel / h5 / selftest / loop / report / parity / doctor） |

正本文档：`.agents/docs/研究工场.md`；技能：`.agents/skills/research-lab/SKILL.md`。
"""

__version__ = "1.0.0"
