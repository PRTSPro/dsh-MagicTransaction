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
   冻结库 `ducklake_bt` 2026-09-29 删除);快照机制 2026-09-28 退役。全链路 **9~16s**(2026-10-07 实测;旧基线 ~203s 是 2,385 码池存量环境数)、内存 4GB 封顶。
3. **信号/撮合价格分离(双视图价格纪律)**:引擎 `Bar::exec_open/exec_close` 在 `raw_*` **四列齐备**时
   取原始价,否则回退 `open/close`(= 旧行为,逐位不变);撮合价、**涨跌停两侧判定**、持仓市值、
   positions.mark 全走原始价。**混价拒绝**:`bars` 与 `bars_intraday` 一侧有 raw 一侧没有 → bad_args
   (混价失真难发现,宁可显性拒单)。
   为何绝对量路径不能用复权价:后复权把老股放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单
   (2026-09-25 B2 实锤 +52% vs +126%);前复权(÷装配区间末因子)则锚点非 PIT、改区间就改价。
   三口径实测对照与验收断言见 references\数据源.md §6。
4. **除权除息会计层默认开启**(`apps\strategy_rs\src\ca.rs` + `crates\sim_core\portfolio.rs::Pf::apply_xdxr`):
   消费 `D:\A-data\fact\xdxr\<年>.parquet`(事实层;路径单一来源 `scripts\v2\路径.py`),除权日**开盘前**按除权前股数分红入现金 → 配股(现金不足整笔放弃)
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
   **ETF 域(2026-10-11)**:`bars="etf"` 缺省挂 ETF 事件表 `D:\A-data\fact\etf\etf_ca.parquet`(份额折算/分红,
   `scripts\v2\落地\ETF公司行为.py` 派生、日更后自动重建;`pl["no_xdxr"]` 可关)—— 不挂时实测 8 只组合 10.7 年**少算约 130pct**。
   **基准口径两条别用错(2026-10-11 实测)**:① `benchmarks.pool_equal_weight`/`benchmark_curve.csv` = **窗口内首次成为成员时收盘锚定、等权 buy&hold**
   ⇒ **锚点随窗口变** ⇒ **全窗 run 的曲线不能截段当子窗基准**(实测同一段:全窗截段 +4.2% vs 子窗 run +41.9%),子窗必须跑子窗 run;
   ② 第二基准 = **当日成分的日度等权再平衡**(2026-10-11 起**已进产物** `benchmarks.pool_equal_weight_daily`,
   不用自己算;实测 ETF 全期 +79.9% vs 管道口径 +49.8%),**两个都报**。
   官方口径变体显式登记:组合型策略常需 `capital` 放大(100 元级 ETF 在 1e5 下"一手"门槛系统性拒单)与
   `sell_fill=next_open`(轮动卖出与新买入同刻、卖出先执行 ⇒ 现金可复用;缺省 close 晚一天到账),写进 docstring + NOTES。
7. **性能与资源纪律**(AGENTS.md 硬约束 8):回测单链路目标 **≤3 分钟级**;超限必须**先给
   组件计时**(signals/物化/引擎单次/每轮 manage)再修最大头;DuckDB 上限 4GB 级、禁亿级行
   无界 CAST 连接、后台任务盯内存。**溢写三项资源 + 加密口径字段**见
   `references\资源与加密口径.md`;自查一句话:**跑完大回测 `apps\.tmp` 新增文件数 = 0**。

## 1. 命令面

| 入口 | 用途 |
|:--|:--|
| **`python -m strategy backtest --strategy F [--pool P] [--start D --end D] [--params JSON] [--json]`**(apps 下执行) | **首选入口(2026-10-07)**：全管线一条命令出九件套;缺省五件套、ind 快照自建。库内/脚本走 `run_backtest_pipeline(pl)`(pl 键更全) |
| `strategy.exe backtest` | 单次撮合(重放对拍/参数实验;decisions 由管线产出);`--xdxr <目录\|parquet>`(默认 `D:\A-data\fact\xdxr`)/ `--no-xdxr` 关闭会计层 |
| `python -m strategy runs list [策略名]`（apps 下执行） | 产物区检索（Rust 二进制无此子命令） |
| `python -m strategy study events\|trades` | 研究统计(事件研究 / 成交配对) |
| **`python -m strategy verify metrics\|significance\|regret\|turnover\|all --run <run目录>`** / **`python -m strategy sweep --spec <spec.json>`** / **`python -m strategy stress --run <run目录>`**(apps 下执行) | **后处理验证集 + 参数寻优(2026-10-11/12,移植自 CHESHI bt/ 与 optimize/,口径本地化)**:verify=扩展指标(Sortino/Calmar/Sterling/盈亏比/连胜连亏)/显著性(符号翻转 p + Bootstrap CI + DW 门)/后悔交易(FIFO + MFE/MAE + 止盈线指引)/换手·持仓·集中度·容量;只读产物+只读 lake 不重跑。sweep=网格→逐参数平坦区/稳定性→推荐**已测值中距平坦区中点最近者**→OOS 只验证(推荐组 vs train 峰顶组对照),产物落 `_sweep/<批次>/`。两者均 `--self-test` 自检 |
| `python -m strategy returns --bars F --weights F [--price-col close] [--initial 1.0] [--annual-days N] [--out nav.csv]`（apps 下执行） | **收益率路径 oracle CLI**（2026-09-30 审计 P2-7 补：此前只能 import）:权重 × 后复权收益率 → 净值;因子研究快路径 + 撮合引擎独立验收基准。⚠ 无撮合,不能替代引擎验收。🔴 **`--annual-days` 必须与市场匹配**（A 股 244 缺省 / **加密 365**）——加密不传会让夏普差 √(365/244)≈**22%** |
| **`python -m strategy diagnose --run <run目录> [--bars F] [--top 10] [--json]`**（apps 下执行） | **结果不符合预期的四步归因**（2026-10-11 起）:持仓结构/逐日残差/权益极值/权重结构;只读产物**不重跑**;`--self-test` 自检 |

- 退出码同契约:BadArgs→2 / 业务拒绝→1 / 兜底→3;`--json` envelope schema=1。`returns` 的库实现 = `apps\strategy\returns_oracle.py`（`nav_from_weights()`/`metrics()`）；`snapshot` **已退役**（2026-09-28，存档）。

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
| 产物 9 件套 / 基准口径（含**第二基准**日度再平衡）/ run 检索 | references\回测与产物.md §5 |
| 事件研究 / 成交配对(study) / **结果异常四步归因**（`strategy diagnose`） | references\回测与产物.md §6~§7 |
| **后处理验证集 + 参数寻优 + 成本压力**（`strategy verify`/`sweep`/`stress`：口径、本地化差异表、平坦区符号回归、成本开关与真引擎重放、移植判据清单） | references\回测与产物.md §8~§11 |
| **溢写与资源三项 / 加密口径三条**（维持保证金档位 · 强平费 · 资金费结算间隔；`D:\A-data\fact` 迁移后新增） | references\资源与加密口径.md |
| **契约速查**(pl 键全表/引擎参数/run.json 指纹字段/decisions 契约/size_fraction·prio/常见 bad_args) | references\契约速查.md |
| 策略文件怎么建/改/迭代(loop/防前视/契约) / 股票池(选池/区间语义/pit) | 技能 **strategy-dev** · **pool-cli** |

## 3. 高频模板(**一条命令**;全参数与失败处置见 references\)

> 数据源正本见铁律 2:`bars="lake"`(双视图)与 `bars_intraday="lake[:5min]"`;`bars="kline"` 已退役 fail fast。

```bat
:: 工作目录 E:\A-data\apps;一条命令 = 数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 九件套产物
python -m strategy backtest --strategy strategy\examples\ashare\b2_lowvol.py ^
    --pool pool:b2_lowvol_800 --start 20260807 --end 20260930 --json
:: 换池 = 换 --pool(缺省用 CONFIG.universe);调参 = --params '{"stop_touch":"day"}'(键须已声明)
:: 缺省即五件套;未显式指定的项在 --json 的 cli_defaulted 里回报;--no-report 不进产物区
```

- **manage 策略的 ind 快照由管线自建**(2026-10-07,`sources.materialize_ind_lake`)——不必再复刻 `prep_ind`;
  显式给 `--ind`(或 `pl["ind"]`)时尊重调用侧。库内/脚本走 `run_backtest_pipeline(pl)`,语义与 CLI 同源。
- 产物自带 **`window_perf`(窗口口径年化/夏普)+ `benchmarks`(同池等权/指数)+ `funnel`(信号漏斗)**
  (2026-10-07),report.md 同名三章。⚠️ **引擎 `perf.annualized/sharpe` 按整段 bars 算**,短窗口被区间前平坦段
  稀释(2 个月 −0.54% vs 窗口 −11.09%;2026-09 −0.80% vs −27.25%)⇒ **短窗口以 `window_perf` 为准**,`total_return`/`max_drawdown` 不受影响。
  🔴 **`--no-report` 时 `window_perf`/`benchmarks`/`funnel` 根本不生成**（随 metrics.json 落盘）⇒ 看窗口口径必须去掉该旗标（CLI 已显示「未生成」，2026-10-20 修）。
- 实测耗时(2026-10-07,含物化 + 两遍 manage):2 个月窗口(1001 码)**9s**、官方全窗 2024-01~2026-08(767 obs)**15.7s**;
  旧基线 ~203s 是 2,385 码池的存量环境数(组件计时:signals 4s / bars 物化 9s / 引擎单次 6.6s)。
