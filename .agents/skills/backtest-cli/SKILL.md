---
name: backtest-cli
description: A-data 回测规范手册(F:\A-data,把策略跑成回测并解读产物)。本技能应在用户要求"跑回测/回测一下这个策略"、"复现历史 run/两次结果不一样"、"重放对拍/改完管线验证"、"查回测结果/上次的 run 在哪/产物在哪/绩效怎么解读/基准怎么算"、"事件研究/信号有没有肉/成交配对",或提到 pipeline、复现五件套、fill_mode、decisions_final、bars-intraday、runs list、9 件套、快照导出、fin-sql、kline 冻结库、ducklake_bt 时使用。策略文件的建/改/迭代走 strategy-dev;股票池走 pool-cli;行情数据本身走 data-cli。
whenToUse: "当用户说「跑回测/回测一下/复现上次 run/重放对拍/绩效解读/基准怎么算/事件研究/成交配对/数据源怎么导/快照/fin-sql/分钟撮合/kline」等,或 Agent 需要驱动 F:\A-data 的回测管线与产物区时。策略文件本身的开发走 strategy-dev。"
---

# A-data 回测规范手册(backtest-cli)

> 代码正本:`apps\strategy\pipeline.py`(run_backtest_pipeline 编排)、`sources.py`(kline 数据源)、
> `snapshot.py`(快照导出,遗留)、`reports.py`(产物)、`study.py`(研究统计);
> 引擎 `apps\strategy_rs`(binary `strategy.exe`,任意目录可跑)+ 口径层 `crates\sim_core`。
> 产物规范正本 `.agents\docs\回测产物规范.md`;口径配方 `.agents\docs\高频任务配方.md`(策略段)。
> **本文件=铁律+路由**,细节按 §2 读 references\。

## 0. 铁律(任何回测任务先过一遍)

1. **复现五件套缺一不可**:`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 /
   converge=4` —— 少一个结果就不同(defer_max 曾漏出 run.json 致 236 vs 244 笔)。
   个别策略有官方口径变体(如 B2 day_min 用 `sell_fill=next_open`),复现时以该 run.json 为准。
2. **数据源正本 lake 直连**(`bars="lake"`,2026-09-28 直连改造定;此前 2026-09-27 起为 kline):
   业务层现场前复权化装配 + `CONFIG["fin_sql"]` 财务衍生视图,挂载与事件表水位由 `dblink.py` 守门;
   **快照机制退役**(fin-sql 财务衍生列走 `fin_sql` 口径正本 `fin_sql\fin_point_views.sql` 事件表);
   分钟级需求用 `bars="kline[:5min]"` 冻结库。全链路 ~203s、内存 4GB 封顶。
3. **价格一律前复权**:kline 库已内置(`qfq = 后复权 ÷ f_end`,锚定 2026-09-24);自建快照(如仍用遗留路径)必须
   每码 ×1/f_end —— 后复权价把老股放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单
   (2026-09-25 B2 实锤 +52% vs +126%,比例类指标看不出、成交数/拒单暴露);
   自建分钟快照的 k 系数只能从日线 qfq 反推(见 references\数据源.md §3)。
4. **重放对拍是参数漏传的唯一可靠探针**:同一 decisions parquet + 同引擎参数重放
   `strategy.exe backtest` 必须**逐位复现** perf;改 pipeline 后必做
   (惯犯:单/两遍路径参数组装分裂)。
5. **产物区 `报告\回测\` 不入 git**;验收对拍以**绩效逐位**为准,刀锋边沿例外须留痕
   (实锤:涨幅恰 4.00% 门槛处 2.2e-16 差翻转 1 条边沿,经济影响为零也要写清)。
6. **性能与资源纪律**(AGENTS.md 硬约束 8):回测单链路目标 **≤3 分钟级**;超限必须**先给
   组件计时**(signals/物化/引擎单次/每轮 manage)再修最大头;DuckDB 上限 4GB 级、
   禁亿级行无界 CAST 连接、后台任务盯内存。

## 1. 命令面

| 入口 | 用途 |
|:--|:--|
| `run_backtest_pipeline(pl)`(python,**apps 下**执行) | 全管线:数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 9 件套产物 |
| `python -m strategy snapshot` | 快照两件套(**已退役**,2026-09-28;存档) |
| `strategy.exe backtest` | 单次撮合(重放对拍/参数实验;decisions 由管线产出) |
| `python -m strategy runs list [策略名]`（apps 下执行） | 产物区检索（Rust 二进制无此子命令） |
| `python -m strategy study events\|trades` | 研究统计(事件研究 / 成交配对) |

- 退出码同契约:BadArgs→2 / 业务拒绝→1 / 兜底→3;`--json` envelope schema=1。

## 2. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| lake 直连跑回测 / 一行换池 / 全链路模板与组件基线 | references\数据源.md §1 + §3 |
| fin_sql 财务衍生列(口径正本 fin_point_views.sql) / 快照退役说明 | references\数据源.md §2 |
| 自建分钟快照的 k 系数(反推铁律) | references\数据源.md §3 |
| 引擎参数与五件套展开 / 重放对拍 | references\回测与产物.md §1~3 |
| 分钟撮合(--bars-intraday)与实测结论 | references\回测与产物.md §4 |
| 产物 9 件套 / 基准口径 / run 检索 | references\回测与产物.md §5 |
| 事件研究 / 成交配对(study) | references\回测与产物.md §6 |
| 策略文件怎么建/改/迭代(loop/防前视/契约) | 技能 **strategy-dev** |
| 股票池(选池/区间语义/pit) | 技能 **pool-cli** |

## 3. 高频模板(kline 直跑;全参数与失败处置见 references\)

> 数据源正本见铁律 2：`bars="lake"`（业务层现场前复权化）为准；下表模板用 `bars="kline"`
> 只是分钟级/冻结口径的现成例子，换 `"lake"` 即走正本路径（`kline` 库现为 `ducklake_bt`）。

```python
# 在 F:\A-data\apps 下执行;换池 = 一行 pl["universe"];五件套见铁律 1
from strategy.pipeline import run_backtest_pipeline
res = run_backtest_pipeline({
    "strategy": r"F:\A-data\apps\strategy\examples\b2_managed.py",
    "bars": "kline", "bars_intraday": "kline",          # 冻结库直连;分钟成交窗自动生成
    "universe": ["pool:np_growth2v2_mainboard"],         # 一行换池(缺省=策略 CONFIG.universe)
    "out_dir": r"<工作区>\run_x",
    "report_root": r"F:\A-data\报告\回测\b2_managed",    # 产物区;None=不进产物区(实验)
    "fill_mode": "next_open", "sell_fill": "next_open",  # B2 day_min 官方口径
    "defer_max": 3, "capital": 100000.0, "converge": 4,
    "start": "20240116", "end": "20260828",
    "params_override": {"stop_touch": "day", "partial_touch": "min"},
    # ↑ 调参不改文件:键须已在策略 CONFIG["params"] 声明(未知键 → bad_args,防拼错静默失效)
})
```

组件基线(2026-09-27 实测,2,385 码池):signals 4s / bars 物化 9s / 分钟窗 12s /
引擎单次 6.6s / manage 单轮 ~30s(3 轮) → **全链路 ~203s**;数据源物化与行数记在
`<out_dir>\inputs\*.source.json`(含 sha256)。
