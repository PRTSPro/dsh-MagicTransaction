---
name: strategy-cli
description: A-data 策略层 CLI 驱动手册 — strategy 研发循环(loop 六步+审阅门)、strategy_rs 撮合回测、股票池 pool 命令组、回测产物检索(runs list)、复现五件套与前复权快照铁律。当任务涉及跑回测、迭代策略、建/查股票池、检索回测产物时使用。
whenToUse: "当用户说「跑回测/迭代策略/建股票池/查回测结果/策略上机」时,或 Agent 需要驱动 F:\\A-data 策略层时。"
---

# A-data 策略层 CLI 驱动手册

> 契约正本 `.agents/docs/CLI接口规范.md`；命令/口径正本 `.agents/docs/高频任务配方.md`（策略段）+
> `.agents/docs/回测产物规范.md`；设计 `.agents/docs/sim_train迁Rust契约映射.md` 与 工作区/策略层设计_20260923。
> 两入口：`python -m strategy`（研发循环 runs，**须在 `F:\A-data\apps` 目录下执行**）与
> `apps\strategy_rs` 的 `strategy.exe`（撮合回测 + 股票池）。退出码/envelope 与数据层同契约。

## 0. 铁律（违反结果必错或必翻车）

1. **复现参数五件套缺一不可**：`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 / converge=4`
   ——少一个结果就不同（defer_max 曾漏出 run.json 致 236 vs 244 笔，已补进指纹）。
2. **bars 快照必须前复权化**（每码价格 × 1/该码期末累计 adj_factor，常数缩放）：后复权价把老股
   放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单（2026-09-25 B2 实锤 +52% vs 前复权 +126%）。
   比例类指标看不出问题，只有成交数/拒单暴露。
3. **上线须人显式确认**：`candidate` 审阅点超时默认 **reject**（hypothesis=confirm / conclusion=iterate）；
   Agent 不得代替人 confirm 上线。
4. **pool refresh / 快照导出会 ATTACH 业务库只读**——避开 `build-biz`/`build-ind` 日更写入窗口；
   被锁报 rejected 不杀进程，等窗口过再跑。
5. 产物区 `报告\回测\` **不入 git**；策略级结论写 `<策略名>\NOTES.md`。
6. **分钟双快照（2026-09-25 新增）：分钟快照的前复权系数 k 必须从日线 qfq 快照反推**
   （k = day_qfq.close / day_adj.close 每码常数），**不得**用当前 adj_factor 的 f_end——
   日线快照生成于日更前、日更会更新 adj_factor 末行（除息），两体系差每码常数
   （001287 实测 1.0108、极端码 88.9%），止损线两侧错位（B2 分钟化 M3 实锤）。
   配方见 工作区\B2分钟化_20260925\_m1b_导出5min窗口快照.py。
7. **重放对拍是参数漏传的唯一可靠探针**（2026-09-25 实锤抓出单遍路径 max_positions
   漏传）：同一 `decisions_final.parquet` + 同引擎参数重放 `strategy.exe backtest` 必须
   **逐位复现** perf——不一致 = 管线实际传参与 run.json 声明不符（单/两遍路径参数组装
   分裂是惯犯，改 pipeline 后必做重放对照）。

## 0.5 新策略从零到回测（2026-09-25 市盈回归轮沉淀）

1. **探数据**：先读 关键路径与数据规格.md「基本面策略字段速查」+ 已知陷阱.md；
   库根四库（financial / minute_v2 / pools / indicators）SHOW TABLES + information_schema 查列
2. **打样 oracle**：口径锚点对拍（已知数值逐位对）+ PIT 验证 + 切换方向验证，
   全过才准导快照（模板：`工作区\市盈回归策略_20260925\_01_口径打样.py`）
3. **池**：先 `strategy pool list` 看现有池（csi800_mainboard=800∩主板 578 只等）；
   新规则池 `create` + `refresh`（避日更写入窗口）
4. **快照**：`strategy snapshot` 两件套（基础层+衍生层）；衍生列写 fin-sql 配方
   存 `apps\strategy\fin_sql\`（口径正本引用打样脚本）
5. **策略文件**：`examples\<名>.py`；signals 用 ctx.sql_signal 全量 SQL；衍生列
   `LEFT JOIN ind`（缺行=NULL=信号 0）；双条件进出场用滞回状态机（见模式库）
6. **回测**：pipeline 直跑（五件套）或 loop；解读用同窗口径（产物规范「perf 口径提示」）
7. **收尾**：结论入 `<策略名>\NOTES.md`；对照实验用 params_override；口径变更先打样再互验

信号形态模式库（单列 signal；runner 边沿 0→1=buy、1→0=sell，lag 只向后看）：
- **单条件入场**：`signal = 条件::INT`（出场交 manage 或到期）
- **双条件进出场（滞回状态机）**：`ev = CASE 买入条件 THEN 1 WHEN 卖出条件 THEN 0 ELSE NULL END`；
  `state = coalesce(last_value(ev IGNORE NULLS) OVER (PARTITION BY ts_code ORDER BY time
  ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0)` —— 底部进顶部出，卖出后可重入
- **事件驱动（财报/公告）**：PIT 列在快照导出时对齐（fin-sql + ASOF），信号只读列不做财务计算；
  事件生效 = f_ann_date 次一交易日（8 位日期串比较，字节序陷阱见已知陷阱.md）

## 1. 研发循环（`python -m strategy loop …`，工作目录 `F:\A-data\apps`）

```bat
python -m strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
python -m strategy loop status  --work <dir> [--json]
python -m strategy loop resume  --work <dir> [--json]
python -m strategy loop step    --work <dir> <step> [--payload JSON | --payload-file F] [--ttl MIN] [--json]
python -m strategy loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
python -m strategy loop journal --work <dir> [--since-seq N] [--json]
python -m strategy runs list [策略名] [--root DIR] [--json]   :: 产物区检索
```

- 步序（线性）：`hypothesis →[审阅A]→ code → backtest → feedback →[审阅B]→ done | iterate`；
  卡住/超时用 `loop status` 看当前点、`loop resume` 续跑、`loop review` 回应审阅门、
  `loop journal` 看全部事件（回放决策依据）。
- `loop step backtest` 自动接完整管线：策略文件 → loader → run_to_parquet →
  `strategy.exe backtest`（close 模式 + defer0）→ 摘窄指标（perf/stats）存快照/台账
  ——**代码算数，Agent 解读**；直接手跑长管线命令见 配方.md 策略回测段。

## 2. 撮合回测与产物（规范正本 `apps/strategy/reports.py`）

- 产物区：`报告\回测\<策略名>\<时刻>_<区间>_<模式>\`，每轮 9 件：
  `metrics.json / run.json / report.md / trades.json / equity_curve.csv /
  benchmark_curve.csv / decisions_final.parquet / state/（manage 三件套）`
- `run.json` 含**策略 sha256 + bars 快照 sha + 引擎 sha + 池指纹** → 任一历史 run 可回答
  "当时用了什么"；复现 = 五件套 + 同一策略/快照/引擎 sha。
- `benchmark_curve.csv` 三列（等权 buy&hold + 指数 000300.SH）；**指数库无中证800/000906**，
  000300 为价格指数不含分红；换基准传 `pl["index_code"]`。

### 2.1 分钟双快照撮合（2026-09-25，feat/b2-minute）

日线信号不动，成交挪到 5min 层（详见 工作区\B2分钟化_20260925\B2分钟化对照报告_20260925.md）：

```bat
strategy.exe backtest --bars <日线快照> --bars-intraday <5min窗口快照> --decisions <决策parquet>
                      --fill-mode next_open|next_close|close --defer-max 3 [--json]
```

- `--bars-intraday`：分钟成交快照（**窗口化**：每 buy 决策日 +41 交易日 (码,日) 白名单，
  ≈锚点数×41×48 行）——成交 bar 只从它找，权益/prev_close/持仓重放仍走日线 `--bars`；
  决策 time 须为分钟刻度（日线信号标 **T 日 15:00**，NextOpen → T+1 09:35 桶）
- `next_close`：决策 T → T+1 收盘成交（择时双基准的"收盘买"端）
- **顺延按交易日计数**（分钟频同日多根只计 1 天，defer_max 语义恒为天数）
- pipeline 侧：`pl["bars_intraday"]` 贯穿试跑/终跑/manage（entries 自动标 15:00、
  manage 纯日期决策自动补 15:00 防当日开盘成交前视）、`pl["params_override"]` 写回
  CONFIG 本体（manage/signals 读模块全局 CONFIG["params"]，改 strat.params 副本无效）
- B2 实测结论：**止损分钟化（5min low touch 即时卖）负优化**（+125.7%→+76.9%，早盘假止损）；
  **止盈分钟化（12% 盘中 touch 锁盈）风险调整正优化**（夏普 1.74→1.80、回撤 -12.9%→-11.2%、
  收益 -18pp）；入场"收盘买 vs 开盘买"空间 +10pp（B2 强势股次日开盘溢价）
- 策略样例 `apps\strategy\examples\`（B2 = `b2_managed.py`；市盈错位回归 = `pe_gap_reversion.py`，
  2026-09-25：财务衍生列在快照导出时 PIT 对齐（ASOF 公告日次一交易日生效）+ 分位滞回状态机信号，
  run 20260925_210445 +86.6%/夏普1.45）；官方 run 复现实录见产物规范.md。

## 3. 股票池（`strategy pool …`，pools.duckdb）

| 命令 | 说明 |
|:--|:--|
| `init` / `list` / `log <名>` | 建库 / 池清单 / 变更留痕 |
| `import <名> <csv> --asof DATE` | 静态池（6位码自动补后缀；**pit=0 无时点，回测全程可用但有成分前视偏差**） |
| `create <名> --sql-file rule.sql` + `refresh <名>` | 规则池（**pit=1 时点正确**）；refresh 重新物化，避日更窗口 |
| `show <名> [--limit N]` / `resolve <名> --at D / --from A --to B [--format codes\|count\|json]` | 元数据+抽样 / 时点·区间解析 |
| `add/rm <名> <代码> --from D [--all]` / `drop <名> --yes` / `export <名> --out x.csv` | 手工增删 / 删池 / 导出 |

- 策略一行引用：`CONFIG.universe = ["pool:csi800_real"]`（可混 `csv:<路径>` 与裸 ts_code）；
  解析在快照导出时执行，产出代码集 + 指纹进快照 manifest。
- 迁移池 provenance：CHESHI `csi*_real` 为 2026-07-14 腾讯市值快照（无时点）。

## 3.5 快照导出（`strategy snapshot`，2026-09-25 固化）

基础层（bars=行情定格）+ 衍生层（ind=fin-sql 插件）两件套；正本 `apps/strategy/snapshot.py`，
内置配方 `apps/strategy/fin_sql/`（现为 pe_gap）。**取代**工作区一次性导出脚本
（B2 `_export_b2_snapshot.py` / pe_gap `_02_导出快照.py` 勿再复制骨架）。

```bat
python -m strategy snapshot --pool pool:csi800_mainboard --start 20220101 --end 20260828
    --out base.parquet --ind-out ind.parquet --fin-sql apps\strategy\fin_sql\pe_gap.sql
    [--limit N] [--manifest m.json] [--json]
```

- 基础层列：`ts_code, time(DATE), d8(8位日串), open, high, low, close(前复权), vol, amount,
  close_raw(真实价)` —— 前复权化按 B2 正本（÷期末因子），close_raw 供市值/PE 绝对值口径
- fin-sql 占位符 `{codes}/{start}/{end}/{bars}`（显式 replace，SQL 内 {} 安全）；输出前两列
  须 `ts_code, time(DATE)`；行数可少于基础层（策略 SQL LEFT JOIN ind，缺行=衍生列 NULL）；
  运行时 ATTACH `financial.duckdb AS fin2`
- 分工：口径常变 → 只重写衍生层（小文件）；行情/区间/池变 → 重导基础层；
  `--out` 已存在即拒绝（快照即版本）；manifest 记 sha256，官方 run 快照长期保留（见产物规范）

## 3.6 研究统计（`strategy study`，2026-09-26 固化）

事件研究与成交配对的**口径正本** `apps/strategy/study.py`（代码算数，Agent 解读）——
禁止再手写事件研究 SQL（三轮踩坑：8 位日串、ASOF 语法、把未成交决策当买点），口径
（1M=21交易日、T+1开盘买入、超额=同期指数、停牌 ffill）已固化不漂移：

```bat
:: 事件研究：增长财报生效日 → T+N 前瞻收益（绝对+超额+分位）；--diff-q 0.1 限策略买点特征
python -m strategy study events --bars base.parquet --ind ind.parquet
    --start 20240116 --end 20260828 [--windows 21,63] [--yoy-min 0] [--diff-q 0] [--out x.csv]
:: 成交配对：官方 run → FIFO 买卖对（持有时间/盈亏清单，CSV 可进 Excel 看图对照）
python -m strategy study trades --run <run目录> [--bars base.parquet] [--out x.csv]
```

- 常用工作流：策略问"信号触发后短窗有没有肉"→ `study events`（全事件基线）+ `--diff-q`
  （买点特征子集）+ `study trades`（实际成交配对）三件套；相关性与自定义分组拿
  `--out` 明细 CSV 自算（明细含每事件 r/x/窗口收益）
- 实测基线（pe_gap 快照 2024~2026）：全事件 n=2861 超额 21d≈0/63d +2.77%；
  diff≤10% n=606；策略买点 21d 超额 -2.4%（买后首月逆风）——**结论：PEAD 第 2~3 月
  才启动，1 个月持有无 alpha**，与 已知陷阱 同级的重要机制事实

## 4. 新增/修改本域 CLI 时

同 `.agents/docs/CLI接口规范.md`；Python 侧退出码映射 `BadArgs→2 / StrategyError→1 / 兜底→3`，
`_ok()/_err()` envelope 已在 `apps/strategy/cli.py` 固化，照抄不改 schema。
口径变更（费用/舍入/撮合规则）必须走 `crates/sim_core`（sim_train_rs 与 strategy_rs 共用，防口径分裂），
两侧 golden 互验后才能动引擎。
