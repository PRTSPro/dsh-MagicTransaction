---
name: backtest-cli
description: 'A-data 回测规范手册(E:\A-data，把策略跑成回测并解读产物)。Use when 用户要跑回测/回测一下这个策略/回测某某年表现/回测到最新/给回测结果/交付读数/合格不合格/复现上次 run（两次结果不一样）/重放对拍/查回测结果或产物在哪/绩效怎么解读/基准怎么算/超额与 alpha 怎么算/事件研究/成交配对，或提到 pipeline、verdict、复现五件套、--end latest、--json-out、fill_mode、decisions_final、bars-intraday、runs list·scan·prune、9 件套、快照导出、fin-sql、bars 双视图（后复权信号+原始价撮合）、除权除息会计层、xdxr、corporate_actions、kline 与冻结库退役、sweep/verify/stress/diagnose/gates 时使用。策略文件的建/改/迭代走 strategy-dev；股票池走 pool-cli；行情数据本身走 data-cli。'
---

# A-data 回测规范手册(backtest-cli)

> 代码正本 `apps\strategy\pipeline.py`(run_backtest_pipeline 编排) · `sources.py`(数据源装配:五域注册表 + **lake 双视图**) ·
> `returns_oracle.py`(收益率路径 oracle) · `snapshot.py`(**已退役**，遗留) · `reports.py`(产物) · `study.py`(研究统计) ·
> `verify.py`/`sweep.py`/`stress.py`/`diagnose.py`/`gates.py`/`runs_lifecycle.py`/`matcache.py`（后处理与产物生命周期）;
> 引擎 `apps\strategy_rs`(`strategy.exe`,任意目录可跑;价格口径 `input.rs`、**除权除息会计层 `ca.rs`**)
> + 口径层 `crates\sim_core\src\portfolio.rs`(组合会计 `Pf::apply_xdxr`)。
> 规范正本 `.agents\docs\回测产物规范.md`（产物/基准/段标注/临时目录）· `对拍规范.md` · 口径配方 `.agents\docs\高频任务配方.md`(策略段)。
> **本文件=铁律+路由**；细节按 §2 读 references\。

## ★ 先看这里：老板要回测 = **3 条命令 + 1 张必给的图**（2026-10-31 定 + 2026-11-06 补图，动手前照抄）

> 起因（实测，不是推测）：一次「回测某个策略某年的表现」，旧走法 **42 步 / 8.9 分钟**，
> 而**跑回测本身只要 29 秒**；32 步全耗在读数与探路环节 —— 找水位 5 步 / 从 stdout 里捞 JSON 4 步 /
> **手写脚本算基准与 alpha 8 步** / 为一个"help 没写但其实存在"的成本开关空转 13 步。
> 现在这套是 **3 条命令 / ≈31 秒**，交付物一样齐。
> ⚠️ 本技能**不绑定任何具体策略**：下面的命令一律用占位符（`<策略路径>`/`<YYYYMMDD>`/`<任务目录>`），
> 策略随时会改、也会新增，别把某只策略的名字/某个 run 的读数写成技能的一部分。

| 步 | 命令（照抄，把 `<>` 换掉） | 判据 / 产出 |
|:--|:--|:--|
| ① 跑 | `%PY% scripts\v2\adata.py app strategy backtest --strategy <策略绝对路径> --start <YYYYMMDD> --end latest --json-out <任务目录>\_envelope.json` | ≈30s（加密 5m × 40 标的 × ~300 天实测）。`--end latest` = **库里最后一根 bar 的日期**（不用先探水位/不用问 status）；`--json-out` = **纯 JSON 信封**（不用从进度条里捞 `{"schema"`） |
| ② 读 | `cd E:\A-data\apps` 再 `%PY% -m strategy verdict --run <①信封里的 data.artifact_dir> --md <任务目录>\交付读数.md` | **≈1s**。窗口绩效 / 基准 / **numeric 超额 pp** / beta / **beta 中性化年化 alpha（对同池 与 对 BTC，含 t）** / 季度+月度 / **反方证据（top5 集中度 · 末日敏感 · 正收益日占比）** / 成本与资金费（含符号） / **老板三条线判定（合格\|不合格）** / `caveats` = 没验证项 |
| ③ 交付 | md 内容贴回老板 + 落 `工作区\<任务>_<YYYYMMDD>\` | 五要素齐才算交付：①区间+**总收益（金额 + 百分比，缺金额不算）** ②年化+夏普+MDD ③同期同池基准+numeric 超额 ④口径四件 ⑤alpha 写清对哪个基准 |
| ④ 出图（**必给，缺 = 不算交付**） | `%PY% scripts\v2\交付图表.py --run <①信封里的 data.artifact_dir> --out <任务目录>\月度收益热力图.png --append-md <任务目录>\交付读数.md` | **1~2s**。产出三联 PNG（**月收益热力** / 逐月开仓笔数 / 各月合计）+ 打印**总收益（金额 + 百分比）**，并把「总收益/热力图/交易频率」交付块**幂等写进 ② 的 md**。判据 = `%PY% scripts\v2\质检\交付口径体检.py --md <交付读数.md> --png <图>`（缺总收益或缺图 ⇒ rc=1） |

- **别在 ① 之前"先探水位"**：老板说"回测到数据库最新"就是 `--end latest`；说"某年"就是
  `--start <该年>0101 --end latest`。② 的 `run.watermark` 会把**实际用到的最后一根 bar** 写进交付。
- **交付分档，别混**：默认到 ② 为止。复现对拍（`verify repro`）、成本敏感性（换成本旗标再跑一次）、
  显著性、IS/OOS（`sweep`）属于**老板点名"能不能上 / 上线体检"**那一档 —— 不点名不做，
  但 ② 的 `caveats`（含"这几项没做"）必须**原样带进交付**，那是"哪些没验证"的交付内容。
  （实战里"补反方证据"是有价值的，但它属于**加餐**：先按 ② 出读数，再决定加不加。）
- ② 是**只读产物**（不重跑、不写库）：`metrics.json` 是唯一口径来源，别自己再算一遍；
  alpha/beta 也别再手写脚本（曾经就是这么花掉 8 步的）。
- 任何窗口的交付读数一律用 **`window_perf`**（引擎 `perf` 按整段 bars 算，含区间前预热平坦段）；
  两者同屏时**标明是哪一支**，别混着念。
- 口径陷阱（②已内置判断，但交付时要说清）：`funding_paid` **正 = 净支出 / 负 = 净收**（`pf_crypto.rs`）；
  `benchmarks` 的同池等权有 `pool_equal_weight` / `_daily` / `_daily_true` **三个不可互换**的变体，
  alpha 的表头必须写明对哪一个。
- "两次结果不一样" ⇒ 复现五件套（铁律 1）+ `verify repro`（比 decisions，**不比 sha256**）。

## 0. 铁律(任何回测任务先过一遍)

1. **复现五件套缺一不可**:`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 / converge=4` —— 少一个结果就不同（`defer_max` 曾漏出 run.json 致 236 vs 244 笔）。⚠️ `capital` **不传 = 引擎缺省 `1e6`**、`fill_mode`/`defer_max`/`sell_fill` 不传则与上表同值 ⇒ 复现请**显式传齐**并核 run.json 的 `defaults_applied`。
   `--converge-tol T`（缺省 0 = 相邻两轮决策**逐位相同**）改变收敛语义 ⇒ 带 T 的 run 与历史 run 不严格可比。个别策略有官方口径变体（如 B2 day_min 用 `sell_fill=next_open`），以该 run.json 为准。
   **组合类**策略常需 `capital` 放大（100 元级 ETF 在 1e5 下"一手"门槛系统性拒单）与 `sell_fill=next_open`（轮动卖出与新买入同刻、卖出先执行 ⇒ 现金可复用；缺省 close 晚一天到账）—— 变体必须写进 docstring + `NOTES.md`。
   🔴 **五件套是 A 股口径，加密/期货域用不了那两件**（2026-11-01 实测踩到）：`--sell-fill` / `--defer-max` 是
   **A 股专属**（停牌/跌停顺延、T+1 现金到账语义），传进 `--market crypto|fut` 会在跑完信号后被
   `bad_args` 拒（"要么去掉它们，要么把 --market 改回 ashare"）—— 白烧一次信号（实测 129s）。
   加密域正确旗标 = `--fill-mode next_open --capital 100000 --converge 4` +（缺省即）taker 0.0005 /
   maker 0.0002 / slippage 0.0005 / **平仓主口径 `taker`**（显式 `--exit-fill taker` 最稳；引擎缺省
   自 2026-11-10 `g2` 起已是 taker）；成本开关只许换**值**，不许换成宽松口径。
   🔴 **平仓 maker 只作敏感性对照，不得当主口径**（老板 2026-11-13 拍板）：线上 `executor.py` 只下
   MARKET + reduceOnly ⇒ 平仓 **100% taker**；用 `--exit-fill maker` 的读数（如 R5E 42 天窗 +22.09%
   vs taker +21.78%，差 0.31pp / 费用 285）必须在报告里标「敏感性」并与 taker 版并列给出。
   🔴 **大窗口 5m 策略会撞 4GB 内存上限**（2026-11-01 实测）：`crypto_magic_r3` 全窗（12.35M bars /
   11.55M 决策行）在缺省 `memory_limit=4GB` 下**信号链路 OOM**（`failed to pin block ... 3.7 GiB/3.7 GiB used`，
   98~112s 失败，且**非确定性** —— 同一命令上一次能过），跑法 = 先 `$env:ADATA_STRATEGY_MEM_LIMIT='6GB'`
   （`apps\strategy\ctx.py` 的官方覆盖点）+ 跑前 `scripts\v2\内存守卫.py --check`。**`--end latest` 还会把
   不完整的当日尾段读进来**（今日 5m 到 04:50 但 522 只里只有 56 只有数据）⇒ 交付读数用**完整日水位**（如 `--end <上一个完整日>`）。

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
8. 🔴 **交付必含「总收益（金额 + 百分比）」+「月度收益热力图 PNG」**（老板 2026-11-05 两次原话：
   「不是，你这个总收益多少呀？也不给我看一下。」/「…你再给我出一张图，把它的收益热力图给我一份，以月为单位。」）。
   - 总收益**百分比 = `metrics.json.window_perf.total_return`**（交付口径，锚=区间首日），
     **金额 = `run.json.capital × 该比例`**；另给曲线口径（`equity_curve.csv` 末值÷本金−1，含首日）作对照。
     **只给比例 = 答不了「赚了多少」；只给金额 = 答不了「多少比例」**。
   - 热力图口径：月末权益÷上月末权益−1、**首月分母 = 本金**、0 交易月不省略；文字版「月度：…」**不能替代图**。
   - 出图**不许现场手写脚本**（每次版式和口径都会漂）：一律 `scripts\v2\交付图表.py`。
   - 判据 `scripts\v2\质检\交付口径体检.py`（D1 缺总收益 / D2 缺金额或百分比 / D3 图不存在 /
     D4 图 <20KB ⇒ rc=1）。口径正本 → `.agents\docs\回测产物规范.md` ★「交付必给」一节。
   - 🔴 **`total_return` 是分数不是百分数**（`31.43` = **+3142.54%**）；凡引用收益率，必须同时给期末权益
     并与 `equity_curve.csv` 反推核对，否则不得写进汇报（判据 = 同一脚本的 **B6 收益率量纲门**：
     B6a 裸数字无量纲 / B6b 与权益反推差 ≥8 倍 / B6c 无期末权益也无金额可反推）。
9. 🔴 **交付前必跑 B1/B2 可读性判据**（2026-11-08 加，老板 2026-11-07/08 连问四句的由来：
   「你站回入场价什么意思」/「什么叫抬到 1% 后抬到入场价」/「你止盈设的是多大的窗口」/
   「…这个什么意思，要修啊」）：
   ```bat
   %PY% scripts\v2\质检\交付口径体检.py --md 工作区\<任务>_<YYYYMMDD>\交付读数.md
   ```
   - **B1 术语门**：交付里出现 `prio`/`weight_rebalance`/`frac`/`qty`/`notional`/`槽位`/`腿`
     等内部术语而**同一文件没给人话定义** ⇒ 红。写法：`术语（≥6 字说明）` / `术语：<说明>` /
     `真实口径（内部名 X）` 任一即可。
   - **B2 解读门**：策略/回测类交付必须给**一张存在且 ≥20KB 的图**，**或一段**
     「这张图/这段数说明什么」且 ≥20 字含数字的解读句。
   - 口径正本 → `.agents\docs\回测产物规范.md` ★「术语与解读（B1/B2）」。
   - ⚠️ 别在交付里写内部字段名当解释（硬性约定 3b）：要给内部名就写「真实口径（内部名 X）」。

## 0.5 产物与读数口径（★ 流程见开头；这里是要手查时的字段表）

**产物在哪、读哪几个字段**（① 的输出已把这些打印成人读表；这里只留"要手查时看哪"）

- 正式产物 `报告\回测\<策略名>\<run_id>\`（九件套；`run_id` = 信封里 `data.artifact_dir` 的末段）；
  中间件 `工作区\回测\runs\<策略文件名>_<时刻>\`（可整体清理，**不是交付目录**）。
- `metrics.json`：**`window_perf` = 本区间口径（交付读数一律用它）**；`perf` = 引擎整段 bars 口径
  （含区间前预热平坦段，短窗口会被稀释 —— 同一次 run 实测 `perf.sharpe` 1.2362 vs `window_perf.sharpe` 1.2494，两者不可混念）；
  `bars_source.time_max` = 实际用到最后一根 bar；`stats` = 成交/拒单/胜率/费用；
  加密口径看 `crypto.costs` / `crypto.funding_mode` / `crypto.funding_paid`。
- `report.md`：「绩效摘要」与「窗口口径绩效（本区间）」并列表（引用后者）+ 基准表 / 漏斗 / 参数 / 池指纹。
- `equity_curve.csv` = **日频**（1 行/日，首日锚 = `capital`）；`benchmark_curve.csv` = **逐 bar**
  （≈288 行/日），列 = **区间首日归一的累计收益**（不可连乘；日频口径 = 当日末值两两相除），
  且全窗曲线**截段不能当子窗基准**（铁律 6）。
- 口径四件 = 窗口（实际首末交易日）+ 数据水位（`bars_source.time_max`）+ 成本与资金费口径 +
  `run.strategy_sha256` —— ② 的「口径四件」小节直接印这四行，交付必须带。

**耗时基线（2026-10-31 实测，量级参考、随策略/数据规模变）**：加密 5m × 40 标的 × ~300 天 ≈ **回测 30s + verdict 1s**
（`--end latest` 的水位解析 0.5s 已含在 29.7s 内）；A 股 2 个月窗口 9s / 官方全窗 15.7s
（2026-10-07，见铁律 7 与 §3 末条，不重复测）。**端到端 >2 分钟 ⇒ 先按组件计时再动手，
不要靠"换路子硬扛"。**

## 1. 命令面

| 入口 | 用途 |
|:--|:--|
| **`%PY% scripts\v2\adata.py app strategy backtest --strategy F ...`** | **首选入口(任意 cwd 可用,2026-10-21 统一入口)**：全管线一条命令出九件套;缺省五件套、ind 快照自建。`--end latest` = 库里最后一根 bar 的日期；`--json-out F` = 纯 JSON 信封落文件。等价的传统写法 = `cd E:\A-data\apps && %PY% -m strategy backtest ...` |
| **`… app strategy verdict --run R [--md F] [--json-out F]`** | **★ 交付读数（2026-10-31）**：只读 run 产物，一次算完 窗口绩效 / 三条基准 / numeric 超额 / beta 中性化 alpha（对同池 + 对 BTC，含 t）/ 季度月度 / 成本占比 / 老板三条线判定 / 未验证清单。口径正本 `apps\strategy\verdict.py`；判据 `tests\test_verdict.py` |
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
:: ★ 标准交付（老板说"回测一下 X 2026 年的表现"就是这两条，2026-10-31 实测共 30.6s）
%PY% scripts\v2\adata.py app strategy backtest --strategy <绝对路径> --start 20260101 ^
    --end latest --json-out 工作区\<任务>_<YYYYMMDD>\_envelope.json
cd /d E:\A-data\apps && %PY% -m strategy verdict ^
    --run <上一条的 data.artifact_dir> --md 工作区\<任务>_<YYYYMMDD>\交付读数.md

:: A 股换池 / 调参（一条命令 = 数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 九件套产物）
%PY% scripts\v2\adata.py app strategy backtest --strategy apps\strategy\examples\ashare\b2_lowvol.py ^
    --pool pool:b2_lowvol_800 --start 20260807 --end 20260930 --json
:: 换池 = 换 --pool(缺省用 CONFIG.universe);调参 = --params '{"stop_touch":"day"}'(键须已声明)
:: 缺省即五件套;未显式指定的项在 --json 的 cli_defaulted 里回报;--no-report 不进产物区
:: 要留 bars/ind 原件（研究/归档/对拍）加 --keep-inputs（缺省成功 run 只留 decisions + *.source.json）
```

- **manage 策略的 ind 快照由管线自建**(2026-10-07,`sources.materialize_ind_lake`)——不必再复刻 `prep_ind`;显式给 `--ind`(或 `pl["ind"]`)时尊重调用侧。库内/脚本走 `run_backtest_pipeline(pl)`(pl 键更全,见 references\契约速查.md §1)。
- 实测耗时(2026-10-07,含物化 + 两遍 manage):2 个月窗口(1001 码)**9s**、官方全窗 2024-01~2026-08(767 obs)**15.7s**;旧基线 ~203s 是 2,385 码池的存量环境数。
