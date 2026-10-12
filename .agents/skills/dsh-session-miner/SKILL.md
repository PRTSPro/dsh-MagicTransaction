---
name: 'dsh-session-miner'
description: '提取 DSH（DeepSeek Harness）在指定工作目录的全部会话与轨迹调用信息，并做复盘分析（工作流自动化机会 / 项目 backlog / 调用效率 / 内容洞察），用于发现内容与寻找优化方向。当用户要盘点、回顾、挖掘 DSH 对话历史，或想从过往会话中找优化方向时使用。'
---

# dsh-session-miner — DSH 会话挖掘与分析

> 只读挖掘 DSH 在 `E:\A-data` 的会话（对话 + 工具轨迹），并生成复盘分析。
> 源数据：`C:\Users/<user>\.dsh\sessions\--E-A-data--\*\\session.v4.jsonl.zstd`（v4 事件溯源，zstd 压缩）。

## 铁律
1. **只读**：绝不修改 `.dsh\sessions` 下任何文件，只看不写。
2. **解码库**：用隔离 python `C:\Users/<user>\.workbuddy\binaries\python\envs\default\Scripts\python.exe`（已装 `zstandard 0.25`）；禁止用系统/项目 python 以免污染。
3. **增量优先**：提取记录 `工作区\DSH会话盘点\状态.json` 的已处理 session，重跑只补新增，不重复全量解码。
4. **产物归位**：所有输出落 `E:\A-data\工作区\DSH会话盘点\`（索引/对话/轨迹/分析报告），不在技能目录留产物。
5. **cron 零点**：每日任务用 `automation_update` 建 `FREQ=DAILY;BYHOUR=0;BYMINUTE=0`，prompt 调本技能做增量提取+当日分析。

## 任务路由
- **提取历史/全部**：跑 `references\提取.py` → 生成 `索引.md/.json` + `对话\<sid>.md` + `轨迹\<sid>.jsonl`。
- **分析**：跑 `references\分析.py` → 生成 `分析报告\总览.md` + `分析报告\YYYY-MM-DD.md`（四维度）。
- **每日**：自动化 prompt 依次调 提取.py（增量）+ 分析.py。

## 关键路径
- 源 BASE：`C:\Users/<user>\.dsh\sessions\--E-A-data--`
- 旧盘位置：`--F-A-data--`（如要并入历史，加 `--src` 参数重跑）
- 产物 OUT：`E:\A-data\工作区\DSH会话盘点`

## 事件类型速查（v4）
| 事件 | 含义 |
|:--|:--|
| session / session/title | 元数据、cwd、标题 |
| user/message | 对话：用户输入 |
| assistant/message | 对话：助手输出（含 tool-call） |
| tool/call | 顶层工具调用（如 run_code） |
| tool/ptc-dispatch | 底层轨迹（read/write/bash/grep…） |
| tool/result | 调用结果 |

## 用法
```
PY=C:/Users/<user>/.workbuddy/binaries/python/envs/default/Scripts/python.exe
$PY .agents/skills/dsh-session-miner/references/提取.py
$PY .agents/skills/dsh-session-miner/references/分析.py
```

## 输出形态
- `索引.md`：全部会话概览 + 全局轨迹汇总 + 首问预览
- `对话\<sid>.md`：该段完整对话（user/assistant + 工具调用名与结果摘要）
- `轨迹\<sid>.jsonl`：该段逐条工具调用（name/args/isError），供分析
- `分析报告\总览.md`：四维度复盘（自动化机会 / backlog / 效率 / 洞察）
