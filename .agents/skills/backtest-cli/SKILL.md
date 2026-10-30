---
name: backtest-cli
description: 'A-data 回测规范手册(E:\A-data，把策略跑成回测并解读产物)。Use when 用户要跑回测/回测一下这个策略/复现上次 run（两次结果不一样）/重放对拍/查回测结果或产物在哪/绩效怎么解读/基准怎么算/事件研究/成交配对，或提到 pipeline、复现五件套、fill_mode、decisions_final、bars-intraday、runs list·scan·prune、9 件套、快照导出、fin-sql、bars 双视图（后复权信号+原始价撮合）、除权除息会计层、xdxr、corporate_actions、kline 与冻结库退役、sweep/verify/stress/diagnose/gates 时使用。策略文件的建/改/迭代走 strategy-dev；股票池走 pool-cli；行情数据本身走 data-cli。'
---

# A-data 回测规范手册(backtest-cli)

> 代码正本 `apps\strategy\pipeline.py`(run_backtest_pipeline 编排) · `sources.py`(数据源装配:五域注册表 + **lake 双视图**) ·
> `returns_oracle.py`(收益率路径 oracle) · `snapshot.py`(**已退役**，遗留) · `reports.py`(产物) · `study.py`(研究统计) ·
> `verify.py`/`sweep.py`/`stress.py`/`diagnose.py`/`gates.py`/`runs_lifecycle.py`/`matcache.py`（后处理与产物生命周期）;
> 引擎 `apps\strategy_rs`(`strategy.exe`,任意目录可跑;价格口径 `input.rs`、**除权除息会计层 `ca.rs`**)
> + 口径层 `crates\sim_core\src\portfolio.rs`(组合会计 `Pf::apply_xdxr`)。
> 规范正本 `.agents\docs\回测产物规范.md`（产物/基准/段标注/临时目录）· `对拍规范.md` · 口径配方 `.agents\docs\高频任务配方.md`(策略段)。
> **本文件=铁律+路由**；细节按 §2 读 references\。

## 0. 铁律(任何回测任务先过一遍)

1. **复现五件套缺一不可**:`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 / converge=4` —— 少一个结果就不同（`defer_max` 曾漏出 run.json 致 236 vs 244 笔）。⚠️ `capital` **不传 = 引擎缺省 `1e6`**、`fill_mode`/`defer_max`/`sell_fill` 不传则与上表同值 ⇒ 复现请**显式传齐**并核 run.json 的 `defaults_applied`。
   `--converge-tol T`（缺省 0 = 相邻两轮决策**逐位相同**）改变收敛语义 ⇒ 带 T 的 run 与历史 run 不严格可比。个别策略有官方口径变体（如 B2 day_min 用 `sell_fill=next_open`），以该 run.json 为准。
   **组合类**策略常需 `capital` 放大（100 元级 ETF 在 1e5 下"一手"门槛系统性拒单）与 `sell_fill=next_open`（轮动卖出与新买入同刻、卖出先执行 ⇒ 现金可复用；缺省 close 晚一天到账）—— 变体必须写进 docstring + `NOTES.md`。

2. **数据源正本 = `bars="lake"` 双视图**(`"lake2"` 为**等价历史别名**):`sources.py::materialize_bars_lake` 现场装配 —— `open/high/low/close` = **后复权**(信号/指标;历史不变 → 可复现、PIT) + `raw_open/raw_high/raw_low/raw_close`(含别名 `close_raw`,fin_sql 按此名取价算市值) = **原始价**(撮合/涨跌停/手数/资金等**绝对量路径**) + `adj_factor`/`vol`/`amount`;**`f_end` 缩放环节已整体删除**。
   分钟 `bars_intraday="lake[:5min|:15min|:30min]"`(缺省 5min，2009-01-05 起;60min 无物化表 → bad_args)。**五域注册表**(`sources.DOMAINS`,`DOMAIN_ORDER=crypto/fut/etf/ashare/kline`):`crypto[:freq]` / `fut[:1d]` / `etf` / `lake`(=ashare) —— 域口径见 §2 路由;**`bars="kline"` 已退役 fail fast**(冻结库 `ducklake_bt` 2026-09-29 删)。
   逐日成分列 `in_universe` 见铁律 3;全链路 **9~16s**(2026-10-07 实测)、内存 4GB 封顶。

3. **信号/撮合价格分离(双视图价格纪律)**:引擎 `Bar::exec_open/exec_close` 在 `raw_*` **四列齐备**时取原始价，否则回退 `open/close`(= 旧行为,逐位不变);撮合价、**涨跌停两侧判定**、
   持仓市值、`positions.mark` 全走原始价。**混价拒绝**:`bars` 与 `bars_intraday` 一侧有 raw 一侧没有 → bad_args。
   为何绝对量路径不能用复权价:后复权把老股放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单(2026-09-25 B2 实锤 +52% vs +126%);前复权(÷装配区间末因子)则锚点非 PIT、改区间就改价。
   三口径实测对照与验收断言见 references\数据源.md §6。
   **逐日成分列(2026-09-30)**:`universe_mode="daily"` 时 bars 快照多一列 `in_universe`(当日是否在池,区间取自池库、物化于 sources.py)——下游一行过滤即得逐日成员约束,并集仍决定物化代码集;口径与区间 sha 进 `inputs/*.source.json` 与 run.json 的 `pool` 块。
4. **除权除息会计层默认开启**(`apps\strategy_rs\src\ca.rs` + `crates\sim_core\src\portfolio.rs::Pf::apply_xdxr`):消费 `D:\A-data\fact\xdxr\<年>.parquet`(事实层;路径单一来源 `scripts\v2\路径.py`),除权日**开盘前**按除权前股数分红入现金 → 配股(现金不足整笔放弃) → 送转;股数与交易所公式同分母 `s2 = s0 × (1 + 送转率 + 配股率)`,成本价按总成本不变摊薄;**除权日涨跌停基准改用除权参考价**(10 送 10 当天否则误判跌停)。
   事件表缺失 / 该股无事件 → **静默降级**(与改造前逐位一致);`--no-xdxr` 显式关闭;`ex_date` 含已公告未实施的未来事件 ⇒ 按 `ex_date <= 回测日` 过滤。可观测 `run.json.corporate_actions`(applied/dividends/send_shares/pei_applied/pei_skipped/events_loaded/path)。

   **ETF 域(2026-10-11)**:`bars="etf"` 缺省挂 ETF 事件表 `D:\A-data\fact\etf\etf_ca.parquet`(份额折算/分红,`scripts\v2\落地\ETF公司行为.py` 派生、日更后自动重建;`pl["no_xdxr"]` 可关)—— 不挂时实测 8 只组合 10.7 年**少算约 130pct**。
5. **重放对拍是参数漏传的唯一可靠探针**:同一 decisions parquet + 同引擎参数重放 `strategy.exe backtest` 必须**逐位复现** perf;改 pipeline 后必做(惯犯:单/两遍路径参数组装分裂)。
   **比较决策文件用 `python -m strategy verify repro --run-a A --run-b B`，不要比 sha256**(DuckDB 并行聚合让 `frac` 末位抖动,同代码两跑 sha 就不同)。
6. **产物与基准口径**:产物区 `报告\回测\` 不入 git;验收对拍以**绩效逐位**为准,刀锋边沿例外须留痕(实锤:涨幅恰 4.00% 门槛处 2.2e-16 差翻转 1 条边沿,经济影响为零也要写清)。
   口径改造轮的**两条低成本断言**:① 前后复权比值常数性(同票 `hfq/raw` 去重后只 1 种值);② 成交价必须落在当日**原始价** `[raw_low, raw_high]` 内。
   **基准两条别用错**:① `benchmarks.pool_equal_weight` = **窗口内首次成为成员时收盘锚定、等权 buy&hold** ⇒ **锚点随窗口变** ⇒ **全窗 run 的曲线不能截段当子窗基准**(实测同一段:全窗截段 +4.2% vs 子窗 run +41.9%),子窗必须跑子窗 run;② 第二基准 = **当日成分的日度等权再平衡**(`benchmarks.pool_equal_weight_daily`,已进产物,ETF 全期 +79.9% vs 管道口径 +49.8%)。**两个都报**。
   🔴 **短窗口以 `window_perf` 为准**:引擎 `perf.annualized/sharpe` 按整段 bars 算,会被区间前预热平坦段稀释(2 个月 −0.54% vs 窗口 −11.09%);`--no-report` 时 `window_perf`/`benchmarks`/`funnel` **根本不生成**(CLI 会显示"未生成",2026-10-20 修)。
7. **性能与资源纪律**(AGENTS.md 硬约束 8):回测单链路目标 **≤3 分钟级**;超限必须**先给组件计时**(signals/物化/引擎单次/每轮 manage)再修最大头;DuckDB 上限 4GB 级、禁亿级行无界 CAST 连接、
   后台任务盯内存。**溢写三项 + 加密口径字段 + bars 行阀 `ADATA_BAR_ROWS_LIMIT`(缺省 1500 万行)** 见 `references\资源与加密口径.md`;
   自查一句话:**跑完大回测 `apps\.tmp` 新增文件数 = 0**。

## 1. 命令面

| 入口 | 用途 |
|:--|:--|
| **`%PY% scripts\v2\adata.py app strategy backtest --strategy F ...`** | **首选入口(任意 cwd 可用,2026-10-21 统一入口)**：全管线一条命令出九件套;缺省五件套、ind 快照自建。等价的传统写法 = `cd E:\A-data\apps && %PY% -m strategy backtest ...` |
| `strategy.exe backtest` | 单次撮合(重放对拍/参数实验;decisions 由管线产出);`--xdxr <目录\|parquet>`(默认 `D:\A-data\fact\xdxr`)/ `--no-xdxr`;A 股成本四开关 `--commission-rate/--min-commission/--stamp-tax/--slippage-bp`(不传 ⇒ 逐位不变) |
| `… app strategy runs list\|scan\|prune` | 产物检索（`list`）/ **临时 run 目录盘点与回收**（`scan` 只读;`prune` 缺省 `--plan` 一个字节都不动,`--apply` 先归档到 `G:\A-data_archive\` 下的 `回测runs_gc_<日>` 目录;缺省**要正式产物证据**,失败 run 的 `inputs\` 永远保留）。Rust 二进制无 runs 子命令 |
| `… app strategy study events\|trades` | 研究统计(事件研究 / 成交配对;输入 parquet 现取自 run 的 `inputs\{bars.day,ind.day}.parquet`,snapshot 已退役) |
| **`… app strategy verify metrics\|repro\|significance\|regret\|turnover\|all --run R`** / **`sweep --spec spec.json`** / **`stress --run R`** / **`diagnose --run R`** | **后处理验证集 + 参数寻优 + 成本压力 + 结果归因（2026-10-11/12）**:全部只读产物**不重跑**(`stress` 例外 —— 成本进撮合必须重跑);`verify repro` = 两份 decisions 的结构多重集等价(FP 抖动 PASS/真改动 FAIL);`sweep` 网格→平坦区→推荐**已测值中距平坦区中点最近者**→OOS 只验证;`diagnose` 四步归因。均带 `--self-test` |
| `… app strategy gates --strategy F` | **六道闸上线体检**(台账行/实测列/闸 0/5/6 机械判据;只回答"有没有留痕") |
| `… app strategy mat list\|prune\|verify\|restore` | 物化缓存（bars/ind/entries 内容寻址;🔴 **缺省 `off`**，`ADATA_MAT_CACHE=pointer\|link` 才启用;`mat verify` 三态 entity/cached/**broken**=不可复现 rc=1） |
| `… app strategy returns --bars F --weights F --annual-days N` | **收益率路径 oracle CLI**:权重 × 后复权收益率 → 净值;因子研究快路径 + 引擎独立验收基准。⚠ 无撮合,不能替代引擎验收;🔴 `--annual-days` 必须与市场匹配(A 股 244 缺省 / **加密 365**,不传夏普差 ≈22%) |
| `… app strategy paper --strategy F --dir 账户目录` | 模拟盘(逐日推进 + 账户跨日续跑) —— 契约与坑见技能 strategy-dev |

- 退出码同契约:BadArgs→2 / 业务拒绝→1 / 兜底→3;`--json` envelope schema=1。`snapshot` **已退役**(2026-09-28):仍可跑但 stderr 打 `[deprecated]`、`--json` 带 `deprecated` 字段,其基础层是**前复权**、与双视图不一致 ⇒ 只用于复现历史快照产物。

## 2. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| lake 双视图跑回测 / 一行换池 / 装配列契约 / 五域数据源形态 | references\数据源.md §1 |
| 分钟装配 `bars_intraday="lake:5min"` 与实测 | references\数据源.md §2 |
| **除权除息会计层**(xdxr 事件表 / 股数现金 / 涨跌停基准 / 可观测字段) | references\数据源.md §3 |
| kline 冻结库退役与 `bars="kline"` fail fast | references\数据源.md §4 |
| fin_sql 财务衍生列(口径正本 fin_point_views.sql) / 快照退役说明 | references\数据源.md §5 |
| 三口径实测对照 / 验收断言 / returns_oracle 用法 | references\数据源.md §6 |
| 引擎参数与五件套展开 / 重放对拍 / 分钟撮合实测 | references\回测与产物.md §1~§4 |
| 产物 9 件套 / inputs 生命周期 / 基准口径（含**第二基准**）/ run 检索 | references\回测与产物.md §5 |
| 事件研究 / 成交配对(study) / **结果异常四步归因**（`diagnose`） | references\回测与产物.md §6~§7 |
| **后处理验证集 + 参数寻优 + 成本压力**（verify/sweep/stress 口径、移植差异表、平坦区符号回归、成本开关） | references\回测与产物.md §8~§11 |
| **溢写与资源三项 / bars 行阀 / 加密口径三条**（维持保证金档位 · 强平费 · 资金费结算间隔 · 强平次序） | references\资源与加密口径.md |
| **契约速查**(pl 键全表/引擎参数/run.json 指纹/decisions 13 列/常见 bad_args) | references\契约速查.md |
| 策略文件怎么建/改/迭代(loop/防前视/契约) / 股票池(选池/区间语义/pit) | 技能 **strategy-dev** · **pool-cli** |

## 3. 高频模板(**一条命令**;全参数与失败处置见 references\)

```bat
:: 工作目录任意（统一入口）；一条命令 = 数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 九件套产物
%PY% scripts\v2\adata.py app strategy backtest --strategy apps\strategy\examples\ashare\b2_lowvol.py ^
    --pool pool:b2_lowvol_800 --start 20260807 --end 20260930 --json
:: 换池 = 换 --pool(缺省用 CONFIG.universe);调参 = --params '{"stop_touch":"day"}'(键须已声明)
:: 缺省即五件套;未显式指定的项在 --json 的 cli_defaulted 里回报;--no-report 不进产物区
:: 要留 bars/ind 原件（研究/归档/对拍）加 --keep-inputs（缺省成功 run 只留 decisions + *.source.json）
```

- **manage 策略的 ind 快照由管线自建**(2026-10-07,`sources.materialize_ind_lake`)——不必再复刻 `prep_ind`;显式给 `--ind`(或 `pl["ind"]`)时尊重调用侧。库内/脚本走 `run_backtest_pipeline(pl)`(pl 键更全,见 references\契约速查.md §1)。
- 实测耗时(2026-10-07,含物化 + 两遍 manage):2 个月窗口(1001 码)**9s**、官方全窗 2024-01~2026-08(767 obs)**15.7s**;旧基线 ~203s 是 2,385 码池的存量环境数。
