---
name: strategy-cli
description: A-data 策略层 CLI 驱动手册。本技能应在用户要求"跑回测/回测一下这个策略"、"迭代策略/改参数再跑"、"写个策略/新策略上机"、"导快照/导数据快照"、"查回测结果/上次的 run 在哪"、"复现历史 run/两次结果不一样"、"事件研究/信号有没有肉/成交配对",或提到 python -m strategy、loop、review、snapshot、fin-sql、study、backtest、runs list、decisions_final、复现五件套、fill_mode、前复权快照、bars-intraday、回测产物/9 件套时使用。建/查股票池(pools.duckdb)走 pool-cli;数据层日更与行情查询走 data-cli。
whenToUse: "当用户说「跑回测/迭代策略/新策略/策略上机/导快照/查回测结果/复现 run/事件研究/成交配对/信号有没有肉/基准怎么算/回测产物在哪/绩效怎么解读」等,或 Agent 需要驱动 F:\A-data 的 apps\strategy 与 apps\strategy_rs 时(股票池任务走 pool-cli)。"
---

# A-data 策略层 CLI 驱动手册(strategy-cli)

> 代码正本:`apps\strategy\`(Python 运行器 loop/snapshot/study/pipeline/reports)+
> `apps\strategy_rs\`(Rust 撮合引擎 binary `strategy.exe`)+ `crates\sim_core`(口径层)。
> 股票池独立技能 `pool-cli`;契约正本 `.agents\docs\CLI接口规范.md`;
> 口径配方 `.agents\docs\高频任务配方.md`(策略段);产物规范 `.agents\docs\回测产物规范.md`。
> **本文件=铁律+路由**:查 §2 路由表再按需读 references\,不要全文扫描;高频命令模板在 §3。

## 0. 铁律(任何策略任务先过一遍;细节展开在对应 reference)

1. **复现参数五件套缺一不可**:`fill_mode=next_open / sell_fill=close / defer_max=3 /
   capital=1e5 / converge=4` —— 少一个结果就不同(defer_max 曾漏出 run.json 致 236 vs 244 笔)。
2. **bars 快照必须前复权化**(每码价格 ×1/该码期末累计 adj_factor):后复权价把老股放大到数千元/股
   → "一手 100 股"预算失真 → 系统性拒单(2026-09-25 B2 实锤 +52% vs +126%)。
   比例类指标看不出问题,只有成交数/拒单暴露。
3. **上线须人显式确认**:loop 审阅点 `candidate` 超时默认 **reject**
   (hypothesis=confirm / conclusion=iterate);Agent 不得代替人 confirm 上线。
4. **重放对拍是参数漏传的唯一可靠探针**:同一 decisions parquet + 同引擎参数重放
   `strategy.exe backtest` 必须**逐位复现** perf;改 pipeline 后必做(惯犯:单/两遍路径参数组装分裂)。
5. **产物区 `报告\回测\` 不入 git**;策略级结论写 `<策略名>\NOTES.md`。
6. **分钟快照的 k 系数必须从日线 qfq 快照反推**(`k = day_qfq.close / day_adj.close` 每码常数),
   不得用当前 adj_factor 的 f_end —— 日更会更新因子末行,两体系差每码常数
   (001287 实测 1.0108、极端码 88.9%),止损线两侧错位;配方见 references\快照导出.md §5。

## 1. 命令面(四组入口)

| 入口 | 用途 |
|:--|:--|
| `python -m strategy loop <子命令>` | 研发循环:init / status / resume / step / review / journal |
| `python -m strategy snapshot` | 快照导出两件套(基础层 bars + 衍生层 ind) |
| `python -m strategy study events\|trades` | 研究统计(事件研究 / 成交配对) |
| `strategy.exe backtest` / `strategy.exe runs list` | 撮合回测 / 产物区检索(路径 `F:\A-data\scripts\md_tools\target\release\strategy.exe`) |

- **工作目录**:`python -m strategy …` 须在 `F:\A-data\apps` 下执行(import 语义);
  `strategy.exe` 任意目录可跑。
- 退出码同契约:BadArgs→2 / 业务拒绝→1 / 兜底→3;`--json` envelope schema=1
  (`_ok()/_err()` 已在 `apps\strategy\cli.py` 固化,照抄不改 schema)。

## 2. 任务路由(做什么 → 入口 + 读哪份,不读全文)

| 任务 | 入口 | 细节文档 |
|:--|:--|:--|
| 迭代策略想法、跑研发循环、回应审阅门 | loop | references\研发循环.md §1~2 |
| 新策略从零到回测(七步工作流) | loop+snapshot+backtest | references\研发循环.md §3 |
| 写策略信号(单条件/滞回/事件驱动形态) | — | references\研发循环.md §4 模式库 |
| 导快照、写 fin-sql 衍生列 | snapshot | references\快照导出.md §1~4 |
| 分钟双快照导出(k 系数反推) | snapshot 侧 | references\快照导出.md §5 |
| 跑一次回测 / 复现历史 run / 重放对拍 | backtest | references\回测与产物.md §1~3 |
| 分钟撮合(--bars-intraday) | backtest | references\回测与产物.md §4 |
| 检索产物、解读 9 件套 / 基准口径 | runs list | references\回测与产物.md §5 |
| 信号有没有肉、成交配对归因 | study | references\回测与产物.md §6 |
| 建/查/刷股票池 | — | 技能 pool-cli |

## 3. 高频命令模板(拿走就用;全参数与失败处置见对应 reference)

```bat
:: 导快照两件套(快照即版本:--out 已存在即拒绝;须在 F:\A-data\apps 下)
python -m strategy snapshot --pool pool:csi800_mainboard --start 20220101 --end 20260828
    --out base.parquet --ind-out ind.parquet --fin-sql apps\strategy\fin_sql\pe_gap.sql [--json]

:: 跑一次回测(五件套见铁律 1;decisions 由 pipeline 产出)
strategy.exe backtest --bars base.parquet --decisions decisions_final.parquet
    --fill-mode next_open --sell-fill close --defer-max 3 --capital 1e5 --converge 4 [--json]

:: 产物区检索
strategy.exe runs list [策略名] [--root DIR] [--json]
```

## 4. 新增/修改本域 CLI 时

Python 侧退出码映射 `BadArgs→2 / StrategyError→1 / 兜底→3`,envelope 照抄 `apps\strategy\cli.py`
的 `_ok()/_err()` 不改 schema;**口径变更(费用/舍入/撮合规则)必须走 `crates\sim_core`**
(sim_train_rs 与 strategy_rs 共用,防口径分裂),两侧 golden 互验后才能动引擎;改完四环必过。
