---
name: backtest-cli
description: A-data 回测规范手册(E:\A-data,把策略跑成回测并解读产物)。本技能应在用户要求"跑回测/回测一下这个策略"、"复现历史 run/两次结果不一样"、"重放对拍/改完管线验证"、"查回测结果/上次的 run 在哪/产物在哪/绩效怎么解读/基准怎么算"、"事件研究/信号有没有肉/成交配对",或提到 pipeline、复现五件套、fill_mode、decisions_final、bars-intraday、runs list、9 件套、快照导出、fin-sql、bars 双视图(后复权信号/原始价撮合)、除权除息会计层、xdxr、corporate_actions、kline/冻结库退役 时使用。策略文件的建/改/迭代走 strategy-dev;股票池走 pool-cli;行情数据本身走 data-cli。
whenToUse: '当用户说「跑回测/回测一下/复现上次 run/重放对拍/绩效解读/基准怎么算/事件研究/成交配对/数据源怎么配/双视图/原始价撮合/除权除息/分红送转/fin-sql/分钟撮合」等,或 Agent 需要驱动 E:\A-data 的回测管线与产物区时。策略文件本身的开发走 strategy-dev。'
---

# A-data 回测规范手册(backtest-cli)

> 代码正本:`apps\strategy\pipeline.py`(run_backtest_pipeline 编排)、`sources.py`(数据源装配:**lake 双视图**)、
> `returns_oracle.py`(**收益率路径 oracle**:因子研究快路径 + 引擎独立验收基准)、`snapshot.py`(快照导出,遗留)、
> `reports.py`(产物)、`study.py`(研究统计);
> 引擎 `apps\strategy_rs`(binary `strategy.exe`,任意目录可跑;价格口径 `input.rs`、**除权除息会计层 `ca.rs`**)
> + 口径层 `crates\sim_core`(组合会计 `portfolio.rs::Pf::apply_xdxr`)。
> 产物规范正本 `.agents\docs\回测产物规范.md`;口径配方 `.agents\docs\高频任务配方.md`(策略段)。
> **本文件=铁律+路由**,细节按 §2 读 references\。

## 0. 铁律(任何回测任务先过一遍)

1. **复现五件套缺一不可**:`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 /
   converge=4` —— 少一个结果就不同(defer_max 曾漏出 run.json 致 236 vs 244 笔)。
   个别策略有官方口径变体(如 B2 day_min 用 `sell_fill=next_open`),复现时以该 run.json 为准。
2. **数据源正本 = `bars="lake"` 双视图**(2026-09-29 定稿;`"lake2"` 为**等价历史别名**,语义完全相同):
   `sources.py::materialize_bars_lake` 现场装配 —— `open/high/low/close` = **后复权**(信号/指标;
   历史不变 → 可复现、PIT) + `raw_open/raw_high/raw_low/raw_close`(含别名 `close_raw`,fin_sql 衍生视图
   按此名取价算市值)= **原始价**(撮合/涨跌停/手数/资金等**绝对量路径**) + `adj_factor`/`vol`/`amount`;
   **f_end 缩放环节已整体删除**(旧实现锚点非 PIT、改区间就改价)。
   分钟 `bars_intraday="lake[:5min|:15min|:30min]"`(缺省 5min,2009-01-05 起;60min 无物化表 → bad_args)。
   **逐日成分列(**2026-09-30**)**:策略 `universe_mode="daily"` 时 bars 快照多一列 `in_universe`
   (当日是否在池,区间取自池库、物化于 sources.py)——下游一行过滤即得逐日成员约束,
   并集仍决定物化代码集;口径与区间 sha 进 `inputs/*.source.json` 与 run.json 的 `pool` 块。
   **`bars="kline"` / `bars_intraday="kline:…"` 已退役 fail fast**(bad_args,文案指向 `bars="lake"`;
   冻结库 `ducklake_bt` 2026-09-29 删除);快照机制 2026-09-28 退役。全链路 ~203s、内存 4GB 封顶。
3. **信号/撮合价格分离(双视图价格纪律)**:引擎 `Bar::exec_open/exec_close` 在 `raw_*` **四列齐备**时
   取原始价,否则回退 `open/close`(= 旧行为,逐位不变);撮合价、**涨跌停两侧判定**、持仓市值、
   positions.mark 全走原始价。**混价拒绝**:`bars` 与 `bars_intraday` 一侧有 raw 一侧没有 → bad_args
   (混价失真难发现,宁可显性拒单)。
   为何绝对量路径不能用复权价:后复权把老股放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单
   (2026-09-25 B2 实锤 +52% vs +126%);前复权(÷装配区间末因子)则锚点非 PIT、改区间就改价。
   三口径实测对照与验收断言见 references\数据源.md §6。
4. **除权除息会计层默认开启**(`apps\strategy_rs\src\ca.rs` + `crates\sim_core\portfolio.rs::Pf::apply_xdxr`):
   消费 `parquet_v2\xdxr\<年>.parquet`,除权日**开盘前**按除权前股数分红入现金 → 配股(现金不足整笔放弃)
   → 送转;股数与交易所公式同分母 `s2 = s0 × (1 + 送转率 + 配股率)`,成本价按总成本不变摊薄;
   **除权日涨跌停基准改用除权参考价**(10 送 10 当天否则误判跌停)。
   事件表缺失 / 该股无事件 → **静默降级**(行为与改造前逐位一致);`--no-xdxr` 显式关闭。
   `ex_date` 含已公告未实施的未来事件 → 按 `ex_date <= 回测日` 过滤。可观测字段 `run.json` 的
   `corporate_actions` 块:`corporate_actions_applied / dividends / send_shares / pei_applied /
   pei_skipped / events_loaded / path`。
5. **重放对拍是参数漏传的唯一可靠探针**:同一 decisions parquet + 同引擎参数重放
   `strategy.exe backtest` 必须**逐位复现** perf;改 pipeline 后必做
   (惯犯:单/两遍路径参数组装分裂)。
6. **产物区 `报告\回测\` 不入 git**;验收对拍以**绩效逐位**为准,刀锋边沿例外须留痕
   (实锤:涨幅恰 4.00% 门槛处 2.2e-16 差翻转 1 条边沿,经济影响为零也要写清)。
   口径改造轮的**两条低成本断言**:① 前后复权比值常数性(同票 `hfq/raw` 去重后只 1 种值);
   ② 成交价必须落在当日**原始价** `[raw_low, raw_high]` 内。
7. **性能与资源纪律**(AGENTS.md 硬约束 8):回测单链路目标 **≤3 分钟级**;超限必须**先给
   组件计时**(signals/物化/引擎单次/每轮 manage)再修最大头;DuckDB 上限 4GB 级、
   禁亿级行无界 CAST 连接、后台任务盯内存。

## 1. 命令面

| 入口 | 用途 |
|:--|:--|
| `run_backtest_pipeline(pl)`(python,**apps 下**执行) | 全管线:数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 9 件套产物 |
| `python -m strategy snapshot` | 快照两件套(**已退役**,2026-09-28;存档) |
| `strategy.exe backtest` | 单次撮合(重放对拍/参数实验;decisions 由管线产出);`--xdxr <目录\|parquet>`(默认 `E:\A-data\parquet_v2\xdxr`)/ `--no-xdxr` 关闭会计层 |
| `python -m strategy runs list [策略名]`（apps 下执行） | 产物区检索（Rust 二进制无此子命令） |
| `python -m strategy study events\|trades` | 研究统计(事件研究 / 成交配对) |
| `python -m strategy returns --bars F --weights F [--price-col close] [--initial 1.0] [--out nav.csv]`（apps 下执行） | **收益率路径 oracle CLI**（2026-09-30 审计 P2-7 补：此前只能 import）:权重 × 后复权收益率 → 净值;因子研究快路径 + 撮合引擎独立验收基准。⚠ 无撮合,不能替代引擎验收 |
| `apps\strategy\returns_oracle.py`(库) | 同上 oracle 的实现（`nav_from_weights()`/`metrics()`），供 Python 侧直接 import |

- 退出码同契约:BadArgs→2 / 业务拒绝→1 / 兜底→3;`--json` envelope schema=1。

## 2. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| lake 双视图跑回测 / 一行换池 / 装配列契约 | references\数据源.md §1 |
| 分钟装配 `bars_intraday="lake:5min"` 与实测 | references\数据源.md §2 |
| **除权除息会计层**(xdxr 事件表 / 股数现金 / 涨跌停基准 / 可观测字段) | references\数据源.md §3 |
| kline 冻结库退役与 `bars="kline"` fail fast | references\数据源.md §4 |
| fin_sql 财务衍生列(口径正本 fin_point_views.sql) / 快照退役说明 | references\数据源.md §5 |
| 三口径实测对照 / 验收断言 / returns_oracle 用法 | references\数据源.md §6 |
| 引擎参数与五件套展开 / 重放对拍 | references\回测与产物.md §1~3 |
| 分钟撮合(--bars-intraday)与实测结论 | references\回测与产物.md §4 |
| 产物 9 件套 / 基准口径 / run 检索 | references\回测与产物.md §5 |
| 事件研究 / 成交配对(study) | references\回测与产物.md §6 |
| **契约速查**(pl 键全表/引擎参数/run.json 指纹字段/decisions 契约/size_fraction·prio/常见 bad_args) | references\契约速查.md |
| 策略文件怎么建/改/迭代(loop/防前视/契约) | 技能 **strategy-dev** |
| 股票池(选池/区间语义/pit) | 技能 **pool-cli** |

## 3. 高频模板(lake 双视图直跑;全参数与失败处置见 references\)

> 数据源正本见铁律 2:`bars="lake"`(双视图)与 `bars_intraday="lake[:5min]"`;
> `bars="kline"` 已退役 fail fast,不要再出现在新配方里。

```python
# 在 E:\A-data\apps 下执行;换池 = 一行 pl["universe"];五件套见铁律 1
from strategy.pipeline import run_backtest_pipeline
res = run_backtest_pipeline({
    "strategy": r"E:\A-data\apps\strategy\examples\ashare\b2_managed.py",
    "bars": "lake", "bars_intraday": "lake",             # 双视图;分钟成交窗自动生成(缺省 5min)
    "universe": ["pool:np_growth2v2_mainboard"],         # 一行换池(缺省=策略 CONFIG.universe)
    "out_dir": r"<工作区>\run_x",
    "report_root": r"E:\A-data\报告\回测\b2_managed",    # 产物区;None=不进产物区(实验)
    "fill_mode": "next_open", "sell_fill": "next_open",  # B2 day_min 官方口径
    "defer_max": 3, "capital": 100000.0, "converge": 4,
    "start": "20240116", "end": "20260828",
    "params_override": {"stop_touch": "day", "partial_touch": "min"},
    # ↑ 调参不改文件:键须已在策略 CONFIG["params"] 声明(未知键 → bad_args,防拼错静默失效)
})
# 除权除息会计层默认开启(引擎默认读 E:\A-data\parquet_v2\xdxr;管线不传该参数);
# 要关掉须直接调 strategy.exe backtest --no-xdxr;会计层账见 run.json 的 corporate_actions
```

组件基线(2026-09-27 实测,2,385 码池):signals 4s / bars 物化 9s / 分钟窗 12s /
引擎单次 6.6s / manage 单轮 ~30s(3 轮) → **全链路 ~203s**;数据源物化与行数记在
`<out_dir>\inputs\*.source.json`(含 sha256)。
双视图口径下的单点实测(2026-09-29):业务层日线装配 **1.6s / 975,625 行 / 821 只(2020~2024)**;
分钟装配 **45 票 × 49 决策日 → 92,784 行 / 1.78s**;**双视图口径下的端到端全链路计时未做**(仍引上表旧基线)。
