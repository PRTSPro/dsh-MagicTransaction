# AGENTS.md — A-data 分钟库 AI 协作指引
>
> **渐进式披露（2026-09-23 重构）**：本文件 = 必驻层，只保留 **偏好、硬约束、速查**；
> 详情不在本文件 —— 命中下方索引场景时，再读 .agents/docs/ 下对应文档。
>
> **新鲜度约定（2026-09-23 用户要求）**：项目结构、关键参数实测值、迁移进度一有变化 ——
> **先改本文件与对应 docs 再交付**；每轮任务收尾自检：本轮是否改变了结构 / 参数 / 进度？

> 本文件供 AI Agent 在本数据库上工作时使用。**动任何东西之前先读完本文件。**
> 数据与脚本概览 → 同级 `README.md`（人读版）。
> 可复用技能库 → `.agents\skills\<名字>\SKILL.md`（DSH 项目级技能根，**热加载**，改完即生效；
> **统一结构 2026-09-26 起**：SKILL.md=铁律+任务路由（**上限 120 行**，与体检脚本阈值同值；
> 2026-10-01 全项目 review 统一三处口径——此前 AGENTS.md 写 ≤100、体检脚本 120、技能体系.md 120，
> 使 100~120 成为拿不到任何反馈的静默区），细节在各自 `references\` 按需读）：
> `data-cli`（数据层：日更十步/七子命令/status 判读/查询与质检）、`backup-cli`（备份：快照子命令/数据层锚点/auto 自动备份/hook 计划任务/恢复与演练）、`strategy-dev`（策略文件：建/改/迭代、loop 研发循环、信号模式与契约）、`backtest-cli`（回测规范：数据源 lake 双视图（后复权信号＋原始价撮合）/除权除息会计层（xdxr）/五件套、产物与复现、研究统计；kline 冻结库与快照均已退役）、`pool-cli`（股票池：pool 十二子命令/区间制时点语义/pit 真伪判定/已知问题）、**`crypto-cli`（加密域：UTC 口径/三条硬边界/日更 ⑥b/回测目标方向协议/质检与运维）**、`free-source-data`（免费数据源：源地图路由/四源接入配方/方法论与资产索引）、`doc-sync`（文档同步：事实基线探针/过期十五类处置/核验与提交）、**`deep-review`（全项目深度审查：分批编排（**并发≤4**）+ **结论强制落盘** + 分档对抗式证伪 + 分级 + 预算与收敛 DoD + 修复批次纪律）**、`mtw`（交易模拟器控制台，输入 `/mtw`；仓库副本 `apps/sim_train/mtw.skill.md`，改完两边同步）。

> **技能资产化（2026-09-30）**：正本 = `.agents\skills\`（入 git、跨 Agent 通用）；Harness 侧镜像 = `.dsh\skills\`
> （DSH 双根发现、同名技能自动去重）；**改动技能后必跑** `python scripts\v2\质检\技能体检.py`
> （frontmatter 可解析/name=目录名/引用完整性/SKILL.md 行数/镜像一致性）再 `--sync`。
> 细节（frontmatter 铁律 / 判定"技能不存在" / 自足性判据）见 **`.agents\docs\技能体系.md`**。
> ⚠️ frontmatter 标量一律**单引号**：双引号内含 Windows 反斜杠（`unknown escape sequence`）或
> 未转义内层引号（`bad indentation of a mapping entry`）会让 YAML 解析失败，**加载器静默跳过**
> —— 2026-09-30 实测 `strategy-dev`/`backtest-cli`/`backup-cli` 三例因此"技能不存在"。


## 索引（详情按需读）

| 场景 | 详情文档 |
|:--|:--|
| 产品愿景 / TUI 三形态 / 运维形态 / 推进顺序 | .agents/docs/产品方向与推进.md |
| Rust 四环工作流详情 / workspace / 冷编清单 | .agents/docs/Rust工作流与分层.md |
| 关键路径 / 数据规格速查 | .agents/docs/关键路径与数据规格.md |
| v2 管线配方（日更十步 / 质检 / 财务） | .agents/docs/高频任务配方.md |
| CLI 接口规范（envelope schema=1 / 退出码 0-3 / status 口径） | .agents/docs/CLI接口规范.md |
| 已知陷阱全集（动手前命中场景先查） | .agents/docs/已知陷阱.md |
| **全项目门禁 / 交付前自检**（数据层 T1~T10 · 池库 · **加密域** · 技能 · 健康检查 · **财务质检（PIT）** · **落地回归** · 策略层 9 套件 · Rust 四环） | `scripts\v2\质检\门禁.py [--fast] [--json]`（2026-10-01 review #28 新增；2026-10-02 加入加密域与「制品新鲜度」；**2026-10-03 review 再补「财务质检（PIT 事件表）」与「落地脚本回归」→ 共 12 域**） |
| 工作区目录 / 命名 / 存放边界细则 | .agents/docs/文件与工作区约定.md |
| sim_train 迁移进度 / 契约映射（Python→Rust） | .agents/docs/sim_train迁Rust契约映射.md |
| 回测产物规范（策略层，参照 CHESHI 规则） | .agents/docs/回测产物规范.md |
| **对拍验收**（改动配可证伪的对拍 / 四种形式判据 / 留痕与例外登记） | .agents/docs/对拍规范.md |
| 备份 / 灾备 / 快照 / 自动备份 hook / 恢复演练 | .agents/docs/备份体系.md |
| 技能库（按域：数据 / 备份 / 策略文件 / 回测 / 股票池 / **加密** / 数据源 / 文档同步 / **深度审查** / `/mtw`） | .agents/skills/<名字>/SKILL.md |
| **深度审查**（**并发守卫·结论落盘·预算与收敛 DoD** / 判据与分级 / 分档对抗式证伪 / 修复批次纪律 / 报告模板） | .agents/skills/deep-review/SKILL.md |
| **技能体系**（frontmatter 铁律 / 技能不存在怎么查 / 体检与镜像 / 自足性判据） | .agents/docs/技能体系.md |

## 定位

A 股分钟级行情库：**后复权 1min（35.4 亿行 × 4311 交易日，2026-10-01 实测；最新交易日见 `md_tools status`）、5/15/30min 物化
+ 60min/周K 视图**，活水至最新交易日；事实层 Parquet + **业务层 DuckLake**
（`ducklake\` 88.3 GB（2026-10-02 实测）：SQLite catalog + parquet 数据文件；2026-09-28 自 minute_v2.duckdb
152 GB 单文件全量迁移并删除原库——MVCC 读写并发，业务层读写互斥自此解除）。
> **五库 DuckLake 化（2026-09-29）**：financial / index / pools / indicators / backtest_kline 已全部
> 由单体 `.duckdb` 迁为**分 catalog 的 DuckLake**（各自目录含 `catalog.db` + `data\*.parquet`；
> 其中 backtest_kline → `ducklake_bt` 已于同日**退役删除**，见下条），
> 旧单体库**已于 2026-09-29 迁移验收后删除**（仓库只留最前沿；历史形态与冗余由 G 盘快照承担）；统一挂载层 `scripts\v2\lakedb.py` +
> Rust `main.rs::LakeSpec`（同构注册表），`ADATA_DB_MODE=legacy` 为形态开关（旧库已删，仅当从快照恢复出旧库时可用）。

配套**指数日线库** `ducklake_idx\`（2026-09-25 新增，2026-09-29 迁 lake：**19 只 = 9 宽基 + 10 中证行业**，
上证指数 1990-12-19 起，独立库与业务层并行互不影响，腾讯免费源日更；旧 `index.duckdb` 已于 2026-09-29 删除）。
配套**加密库** `ducklake_crypto\`（**2026-10-02 新增，第 7 个库**，`key=crypto`；**独立成域，不与 A 股混合**）：
7 张表 = `kline`（K 线，symbol×freq×ts）/ `funding`（资金费）/ `open_interest`（持仓量）/
`long_short`（多空比三口径）/ `taker_ratio`（主动买卖量）/ `symbol_meta`（标的静态信息）/ `import_log`（幂等账本）；
落地 = `scripts\v2\落地\加密日更.py`（Python，属"拉取"职责；**日更序列 ⑥b 步**，见
`.agents\skills\data-cli\references\日更十步.md`），查询与面板 = `md_tools crypto status|query|overview`，
质检 = `scripts\v2\质检\加密质检.py`（C1~C8，**已挂 `门禁.py`**；`--online` 加抽样对拍）；
`md_tools status` 增第 8 节 `crypto`（**只报不判** —— 加密与 A 股故障域不串线）。
> ⚠️ **`status` 的"落后"按更新节奏判，不按数据粒度判**（2026-10-02 修正）：加密在日更里是
> **每日一步**，缺省基准 **26h**（`crypto status --cadence-hours N` 可覆盖）。首版按"连续行情"
> 给了 2h/3h 阈值，结果刚跑完日更 3 小时就报 stale —— **长期误报会训练人忽略告警**。
> ⚠️ **加密的三条硬边界（写死，勿凭直觉）**：
> ① **时间一律 UTC naive**，日频 date = **UTC 日**，与 A 股 `Asia/Shanghai` 交易日**正交**；
> ② 资金费率是 **per-8h 小数**，**年化 = rate × 3 × 365**（不是 ×244、也不是 ×365）；
> ⚠️ **但结算周期不都是 8h**（2026-10-02 扩库实测）：Binance 会在高波动期把某些合约调成 **4h**
> —— 实测 20 只里 3 只（ENA/MOVR/TAOUSDT）是 `[0,4,8,12,16,20]`、一天 6 次。
> ⇒ **要准确必须用 `--funding` 真实费率表**（按表里实际时刻结）；`--funding-rate` 固定路径
> 假设 8h，对 4h 合约**少收一半**。质检 C4 也**按间隔判**（不写死 {0,8,16}，否则误报）。
> ③ 持仓量/多空比/主动买卖量**交易所只保留最近 30 天** —— 更早区间要不到，**不算缺口**；
> ⚠️ 且这几个端点**窗口超过 500 条时返回的是「最近 500 条」**（不是"从起点起的前 500 条"）→
> **前向分页完全失效**，实测「请求 30 天只拿到 21 天」且**静默**（`verify_rows` 只核写入行数）。
> 已改**倒序分页**（`_page_binance_stats`）：500 → 688 条，覆盖满 30 天。
> 口径层 = `crates\sim_core\src\crypto.rs`（纯规则）；数值锚点来自参考实现
> `D:\Vibe trading\Vibe-Trading`，并由 `scripts\v2\质检\加密口径对拍.py` 生成金标做
> **跨语言逐例对拍**（476 例）。
> **回测引擎（2026-10-02 第 2 轮）**：`strategy backtest --market crypto` →
> `apps\strategy_rs\src\engine_crypto.rs`（**与 A 股 `engine.rs` 并列，后者一行未改**）
> + 账本 `sim_core::pf_crypto::PfCrypto`。决策用**目标方向协议**：
> `buy` = 目标持多（空仓开多 / 持空平空）、`sell` = 目标持空（空仓开空 / 持多平多）——
> ⚠️ **与 A 股的 `sell`（减多头）语义不同**。每根 bar 次序：资金费 → 强平 → 撮合 → 成交后复查强平。
> **资金费三选一**（`--funding` 优先）：真实费率表（`crypto query --dataset funding` 导出，
> 列契约 `symbol,funding_time,funding_rate,mark_price`）/ 固定 `--funding-rate` / `--no-funding`。
> ⚠️ **表里缺决策标的 → 拒单**（fail-closed，不静默按 0 计）；`crypto.funding_mode` = `real|fixed|off`
> 会标出口径 —— **年化含义随口径变**（real = 实付/平均权益×365/天数；fixed = 费率×3×365 的假设值）。
> 绩效年化 **365**（`perf::metrics_with_days`；`metrics` 仍是 244 且逐位不变）。
> 🔴 **`equity[D]` 用 `close[D]` 计价**（2026-10-02 跨实现对拍修的真 bug）：原实现日切时用
> `marks` 记账，而 `marks` 已在循环开头被更新成**新一天第一根**的收盘 → `equity[D]` 实为
> `close[D+1]`，**日期标签整体前移一根 bar**。症状隐蔽（能跑、总收益/回撤也像样），
> 但按日期 join 基准或算日收益时**会拿到前视**。实测 `engine[01-01]=1,025,233` 而当天
> 收盘市值应为 `1,000,000`。回归测试 `equity_uses_same_day_close_not_next_day`。
> **加密成本可覆盖**（对拍/敏感性用）：`--taker-rate R` / `--maker-rate R` / `--slippage R`
> / `--no-liquidation`；不传 = 用 `sim_core::crypto` 缺省值。
> **策略层接入（2026-10-02 第 3 轮）**：`bars="crypto[:1d|1h|1m|5m|15m|30m]"`（缺省 1d）
> → `sources.materialize_bars_crypto` 从 `ducklake_crypto.kline` 现场装配，
> **列契约逐列对齐 A 股双视图**（`ts_code`=symbol、`time`=UTC 时间戳）。
> 🔴 **加密无复权概念** → **恒等双视图**（`raw_*` == 信号价、`adj_factor` **恒 1.0**）：
> 写成恒等而非缺列，是让引擎的 `exec_open/exec_close` 判据自然成立，且语义**显式**
> （"已考虑过复权，结论是不需要" ≠ "忘了填"）。
> 标的在 `CONFIG.universe` 里用 **`crypto:BTCUSDT,ETHUSDT`** 声明（与 A 股 ts_code/池语法
> **刻意不重叠**，故可共用同一个 universe 键）；`CONFIG.freq` 必须与 bars 粒度一致
> （1d→`day` / 1h→`60min` / 1m→`1min`），**不一致即 bad_args**。
> ⚠️ **两域不混跑**（fail-closed）：universe 里同时有 `crypto:` 与 `pool:`/裸代码 → 报错；
> 加密不支持 `bars_intraday` / `universe_mode="daily"`（A 股专用机制）。
> 示例策略 `apps\strategy\examples\crypto_momentum.py`（**同时是两域语义差异的活文档**）。
> 🔴 **决策是「朝目标走一步」，不是「一步到位」**（2026-10-02 实测修正，此前文档写错过）：
> `buy` = 无仓开多 / 持多加多 / **持空平空**；`sell` = 无仓开空 / 持空加空 / **持多平多**。
> ⇒ **框架的 `0→1`=buy、`1→0`=sell 交替边沿做不了空** —— 实测序列是
> `open buy → close sell → open buy → close sell`，`positions.direction` 恒为 long。
> **要做空需连发两条 `sell`**（先平多再开空）或从空仓起步 sell。
> ⚠️ 另一条会让人误判的规则：落在**同一根 bar** 的决策按「**卖先于买**」处理 ——
> 排查序列异常时先确认两条决策是否落在不同 bar。
> **状态三件套（`--emit-state`）加密版已落地**（2026-10-02 第 8 轮）：单开
> `apps\strategy_rs\src\state_crypto.rs`，**不复用** A 股 `state.rs`（后者是
> `qty BIGINT`/恒多头/复权批次调整；加密是 `size DOUBLE`/**有 `direction`**/无复权）。
> 列契约：`trades(symbol,…,action,side,size,notional,…)` /
> `positions(symbol,…,size,direction,entry_price,entry_time,leverage,margin,mark_price,unrealized)` /
> `equity(date,cash,equity,margin_used,unrealized)`。
> ⚠️ 是**引擎账本的逐 bar 快照**（A 股那版是重放）—— 独立性由 `returns_oracle` 对拍承担。
> ⚠️ **规模守卫**：持仓行 > 200 万即 bad_args（1m × 多标的 × 长区间会爆量），不静默截断。
> **manage(ctx) 两遍路径已打通**（2026-10-02 第 9 轮）：单开
> `apps\strategy\managed_crypto.py`（**不复用** `managed.py` —— 后者是 A 股语义：
> `qty Int64`/恒多头/复权因子/`ctx.sell(qty:int)`）。
> **决策文件契约两域相同**（引擎 `input.rs`：`ts_code,time,action`+`qty`/`frac`），
> 故 `merge`/`write_decisions` **原样复用**，只单开**状态读取 + ctx**。
> 🔴 **止损必须带方向**：多头亏在价跌、空头亏在价涨 —— 不加方向就是错的。
> `ctx.close(sym)` 按当前方向自动选 action（多→`sell`/空→`buy`），
> **空仓调用直接报错**（空仓发 `sell` 是**开空**，不是平仓）；
> `ctx.target(sym,"short")` 自动展开反手所需的**两条**决策。
> 状态三件套加载时**逐列断言**（缺列或混入 A 股列即 bad_args），不让 A 股状态表静默通过。
> 示例 `apps\strategy\examples\crypto_manage_demo.py`（双向止损）；
> 实测 3 个月 3 标的：events 2131 / decisions 42 / rounds 3 / **converged=True** / manage_rejects 0。
> 🔴 **资金费曾把权益扣两次**（同轮修的真 bug）：`apply_funding` 除 `cash -= payment` 外还照抄
> 参考实现写了 `p.margin -= payment`，但**参考实现的权益不读那个 dict**
> （它按 `_calc_margin(size, entry, lev)` **重算** `locked_margin`）——
> 本实现 `equity()` 直接加 `p.margin`、`close()` 又按 `p.margin` 还现金 ⇒ 净 **−2×payment**。
> 实测（名义 5 万 × 0.1% × 2 次）权益掉 **200** 而实付 **100**，比值 2.0000；修后 1.0000。
> 回归 `funding_hits_equity_exactly_once`（含**平仓后**现金差）+ `funding_does_not_change_liquidation_price`
> （强平是纯价格判定，不读 `p.margin`，故去掉那行不削弱风控）。
> **全项目深度审查（2026-10-02，16 子代理：8 路审查 + 8 路对抗证伪）**：71 条提出 / **67 条确认** /
> 4 条证伪剔除，报告 `工作区\加密支持_20261002\审查报告_全项目_20261002.md`。**已修项**：
> 🔴 **成交价前视**：`engine_crypto` 的 `FillMode::Close` 曾落进 `_ =>` 兜底取**当根开盘**，
> 而信号用当根 `close`、决策时刻也标在该 bar ⇒ 一根 bar 的前视（对照 A 股 `engine.rs` 用
> `exec_close()`）。实测同策略 2 年：缺省 close 下 +2749%（夏普 6.83）vs next_open −38%（−0.80）。
> **管线缺省已改为加密域用 `next_open`**（引擎自身缺省；示例策略注释本就写 next_open）。
> 🔴 **1d 资金费只结 1 次/天**：固定费率路径恒传 `funding_settlements(None, ..)` = 1，
> 而 1d bar 时刻恒 `00:00` ⇒ 每天 1 次（真实 3 次、低估 2/3）。已加 `infer_bar_span_hours`
> 从时刻网格推跨度（1d → 3 次/天；4h → 3 次/天；1h/1m → 槽位各 1 次）。
> 🔴 **`ctx.target()` 反手被 `merge` 去重折叠成平仓**：反手要发**两条同刻 sell**，
> 而 `merge` 按 `(time, ts_code, action)` 去重吃掉第二条 ⇒ `target(sym,"short")` 静默变平仓。
> 已加 `step` 列（同刻同标的同 action 的序号，**只参与去重键、不落盘**）；A 股不产 step ⇒ 行为不变。
> 🔴 **`positions.parquet` 3× 膨胀**（逐 bar 对全部持仓落行）：实测 77,892 行 / 25,964 唯一，
> **16,244 组 `mark_price` 互相矛盾**，而 `ctx.pos()` 取 `iloc[0]` 恰好拿**陈旧价**。
> 已改为**每时刻落一次** + 落盘前 `(time,symbol)` 唯一性断言（fail-closed）。
> 🔴 **`equity` 日级 `margin_used`/`unrealized` 用次日首根 bar 的状态**：恒等式最大残差 657,483
> （本金 1e6）、399/731 行破恒等式。已与 `prev_cash/prev_eq` 并列回填。
> 🔴 **加密日更把未走完的当日记 `ok`** ⇒ 尾段**永不重取**（实测 1m 当日只 146 根止于 02:25、
> 账本 `created_at` 恰 02:25:44）。已改为记 `partial`（`logged_days` 只认 ok ⇒ 下次仍重取）。
> 🟠 **两域旗标静默互串**：A 股丢 8 个加密旗标（实测与不带**逐字节相同**、rc=0）、
> 加密丢 4 个 A 股旗标。已加 `*_explicit` 标记 + 分派时 fail-closed。
> 🟠 **门禁不建制品** ⇒ e2e/对拍跑**旧 exe**（实测在盘制品不含资金费修复、门禁全绿）。
> 已加第 9 个域「制品新鲜度」（产物必须 >= 依赖的最新 `.rs`，报明是哪个源文件更新）。
> 🟠 **overview 年化写死 ×3×365** 而质检 C4 按间隔判 ⇒ 4h 合约少算一半
> （TAOUSDT 5.48% → 实测 **11.21%**）。已改为从 `funding` 表算 `funding_per_day`。
> ⚠️ **资金费可把现金扣成负数且不触发强平**（模型允许透支，与参考实现同）——
> 高费率 + 满仓时 `cash_final` 会等于 `-funding_paid`；已在对拍测试里显式提示，未改行为。
>
> **交付评估与修复（2026-10-02 第二轮，4 路只读子代理 + 实测复核）**：
> 报告 `工作区\加密交付评估_20261002\交付评估_加密域_20261002.md`（5 条阻断项 + 20 余条缺陷）。
> **本轮已修（全部配可证伪用例）**：
> 🔴 **B1 当日数据被账本冻结**：`logged_days` 加**读取侧终态守门**（只认 `trade_date < 今天UTC`
> 的 `ok`）—— `_status_for` 只管写入，纠正不了修复前已写成 `ok` 的当日行（实测 10-02 的
> 1h×528/1m×20/1d×527/funding×20 全是 02:25~08:20 写的 ok ⇒ 当日 1h 只 8/24、1m 396/1440、
> 1d 中位 23.3% 日量、资金费 1/3，且 3 天窗口滚出后**永不重取**）。读取侧过滤让当日自动重回
> `todo`，**无需数据迁移**；已实跑补齐（缺省 10 只 + funding 覆盖的 20 只，1h 24/24 根）。
> 🔴 **B3 1h 不在日更缺省周期**：`DEFAULT_FREQS = ("1m","1h","1d")`（实测 1h 的 385,968 条账本行
> **全部写于建库日**，此后日更从不碰 ⇒ 官方推荐的 `crypto:1h` 静默停更）；`crypto status` 与
> `md_tools status` 第 8 节改 **kline 逐 freq 报**（1m/1h/1d 各一行），质检 C7 加逐 freq 判据。
> 🔴 **B2 `--funding` 无区间覆盖判据**：入口对每个决策标的断言 `表首条 − 首根bar ≤ 24h` 且
> `末根bar − 表末条 ≤ 24h`，否则 `rejected`（实测 BTC 1d 2019~2026 + 表 2024-10 起 = **71.7%
> 区间 0 费**、年化稀释 **3.53×**，而 `funding_mode` 仍报 `real`）。头尾各容忍 24h 是刻意的：
> 资金费每 4/8h 才结一次，"首根 bar → 表首条"天然有间隔，严格判会误拒。
> 🔴 **B4/B5 日结事件双重失效**：`held_at` 支持**纯日期**键（事件轴 = positions 时刻 ∪
> `equity.date`，原先只按带时刻匹配 ⇒ 日结事件 `ctx.held==[]` ⇒ `close_all()` **静默 no-op**）；
> 日结决策偏移按域分：A 股 `15:00`（逐位不变）/ **加密 `23:59:59`**（7×24 无收盘时刻，
> 照抄 15:00 会让 1h 网格上的日结决策在 **D 16:00** 成交，而依据的 `equity[D]` 是当日末根收盘
> ⇒ **前视 ≤8h**）。`merge` 与拒单键三处**同源**（`day_offset_s`）。
> 🟠 **D2 装配不过滤未走完的当日**：`materialize_bars_crypto` 默认 `ts < 当日00:00(UTC)`
> （显式 `allow_partial_day=True` 可关），meta 记 `partial_tail_excluded`。
> 🟠 **F-02 权益穿零无守门**：`perf::metrics_with_days` 只认**正分母**（原先负分母让"权益改善"
> 记成亏损：实测 1e6→−425k→1e6 时第二天实际 +142.5 万却记 **−335%**、`total_return` 报 0.0、
> `annualized` 报 −581）；新增 `perf::ever_nonpositive` + `crypto.bankrupt` 字段。
> 🟠 **F-03 价格守门**：`close()`/`liquidate()` 补正价校验（CE-12 只补了 `open()`）、
> `liquidation_mark` 过滤条件含"正数"；**F-05** 强平流水 `price` 改记**实际成交价**（原记裸极值，
> 判定价另存 `mark_price`）。
> 🟠 **F-06/F-07 资金费跨度接线**：删掉引擎按槽位的早退（`span≥8h` 分支本就不看 hour，
> 早退会让 06:00 对齐的日线**一次都不收**）；`infer_bar_span_hours` 改**逐标的众数**（原取全库
> 最小间隔，一根离网格 bar 就塌成 1h ⇒ 每天只结 1 次）。
> 🟠 **可观测性**：`trades.decision_time` 回填（原恒空串，反手两笔成交无法回溯）；
> pipeline **透传 `rejects` 明细**（原只有计数，实测 103 笔"资金不足"看不到原因）；
> `stats.decisions_real`（真决策数，原 `trades+rejects` 把强平流水算成决策：20× run 报 2150 vs 真 2095）；
> 成本开关（`--taker/maker-rate/--slippage`）**非负校验**（负值会反向加钱）；
> `--no-xdxr` 补进加密 fail-closed 旗标清单（原静默忽略）。
> 🟠 **门禁 GBK 崩溃**：`门禁.py` 与 `tests\run_all.py` 强制 stdout/stderr UTF-8 + subprocess
> 注入 `PYTHONIOENCODING=utf-8`（原先在管道/重定向下 `UnicodeEncodeError` ⇒ `--json` 打不出来、
> 策略层域**假红**）；加密质检 **C3 补"整天缺失"判据**（原只遍历已存在的组，挖掉一整天仍 PASS）、
> **C4 日均只看完整日**（当日未走完会误报：实测 LTCUSDT 2.67≠3）、C7 逐 freq。
> ⚪ **对拍矩阵扩展**：`test_crypto_xcheck.py` 补"平仓往返"三条独立不变量（平仓后 equity==cash /
> Δcash==Σpnl / 成交价==该 bar 收盘）—— 原先只跑"单条 buy 从不卖"，**平仓与已实现盈亏零覆盖**。
> ⚠️ **仍登记未修**（LOW，见报告 §2.3）：`frac=1.0` 满仓恒被拒（引擎按未滑点价算 size、
> 账本按滑点价收保证金 —— 实测需 1,000,000.03/可用 1,000,000.00；改它会变动全部既有 run 的
> size 口径，故留作显式已知项）；平仓一律 maker 费率（可用 `--maker-rate 0.0005` 对齐）；
> 强平惩罚费恒 0 且无 CLI 入口；账本轨档位表生产零消费者。
> **全项目深度审查（2026-10-03，第 3 轮：6 批 / ~124 子代理 / 82 条 → 3 critical）**：
> 报告 `工作区\深度review_20261003\审查报告_全项目_20261003.md`，**本轮已修 3 critical + 5 high
> + 一批 medium**（全部配可证伪回归并"验牙"，细节见各提交信息与
> `工作区\深度review_20261003\_fix\`）：
> 🔴 **C-1 公告流四关键词互删**：`ann_disclosure` 由 4 个关键词共写，merge 却是「删整窗+只插本关键词」
> ⇒ 后写的删掉先写的（实测窗口 503 → 304）、状态照常推进。已改**按表聚合一次写入** + **写后读回核对**
> （fail-closed）；重跑 20260715~20261003：ann_forecast 709→752 / ann_express 25→46 /
> **ann_disclosure 311→12,792**（四类 report_type 齐）。
> 🔴 **C-2 加密 manage 止损被执行成开仓**：决策契约新增 **`reduce_only`**（v4 可选列）——
> `ctx.close()` 的平仓单带 true，引擎对这类决策**只允许平掉反向持仓**（空仓/同向一律拒单）。
> 根因：两遍管线的 manage 读**冻结参考态**、与终跑实时态分叉，而加密是目标方向协议
> （`buy` 空仓=开多/持多=加多）⇒ 实测真实 run 125 笔成交**全是 buy**、0 笔平仓、仓位放大 8~11 倍。
> 🔴 **C-3 财务 PIT 视图 inner ASOF JOIN 丢 17.7% 事件**：`lag_p`/`ly` 改 `ASOF LEFT JOIN`；
> `ev1` 的 `arg_max` 改 `first(... ORDER BY end_date DESC)`（arg_max 忽略 NULL ⇒ 借更早报告期值，FIN-04）。
> fin_ttm_ev 211,344 → **234,123 行**；财务质检补 **T5.PIT 事件级守恒（ly==ttm）** 并**挂进门禁**。
> 🟠 **F-XD-02 北交所除权事件恒取不到**：`market_of` 只有沪/深市场号，92xxxx.BJ 被当沪市查 ⇒ xdxr 表
> BJ **0 行**（因子表却有 351 只 BJ）。已映射 `MARKET_BJ=2` + BJ 前收改走事实层 1min；
> 重跑：事件 63,396 → **66,867 行**（**BJ 0 → 3,423 条 / 330 只**）；T4 补"BJ 为 0 即 FAIL"。
> 🟠 **QC-01 无任何"标的集合"判据**：北交所自 2026-09-21 整板消失（343 只 / ≈57.9 万行）而 T1~T10 全绿。
> T5 补三档判据（相邻日骤降 / 整板消失 / 板块覆盖 vs `has_data`）；已知项须**显式登记**才能静音：
> 落盘 `_state\质检\板块豁免.txt`（每行一个市场后缀 + `#` 理由，可审计可撤销），
> env `ADATA_QC_BOARD_GAP_EXEMPT` 可临时覆盖。**`BJ` 已按用户决策登记豁免**（2026-10-03：北交所暂不使用，
> 断更起点 2026-09-21，根因在数据源通道 east/TDX）—— 判据本身未削弱，**删掉该行即恢复 FAIL**（实测 rc=1）。
> 🟠 **MDT-01 `build-ind --out` 假旗标**（只解析不生效）⇒ 改**显式拒绝非注册目录**；
> 🟠 **MINE-01 五件套缺省与文档相反**（`fill_mode=close`/`defer_max=0`/`sell_fill=跟随`）⇒ 对齐
> 《契约速查》（`next_open`/`3`/`close`）；`capital` 不动缺省值改为留痕；`run.json` 增
> `effective_params`（引擎自报生效值 + `defaults_applied`）；
> 🟠 **POOL-01 中证链静默剔除"自X退市日起"事件** ⇒ 标的从 1900 起永久在池、csi800_pit 单时点 798
> 持续 917 天。已按 `delist_date` 回填（回填不出的**不落库+告警**），重建后恢复 **800**；
> 🟠 **池库遗留探针池** + 体检补三条卫生断言；⚪ **A 股跨实现差分转正为套件**（见上）。
> 另有 medium 若干（加密报告资金费口径/bankrupt/`ctx.bars` 别名/T2 归档残差/财务免费源 `--期`
> 强制重导/加密日更守门/指数 `--json` 死开关…）与一批文档漂移修正。
>
> **回测冻结 K 线库 `ducklake_bt\` 已于 2026-09-29 退役删除**（2026-09-27 新增 → 2026-09-29 迁 lake
> 完成并逐表对拍 PASS：8 表 / `day_qfq` 1,467 万行 · `min5_qfq` 5.35 亿行、2016~2026 **前复权**
> 5/15/30/60min + 日线 2009 起、锚定 2026-09-24，**曾 22.16 GB**；与旧 `backtest_kline.duckdb` 一并
> 删除，删除后 F 盘可用 624.6 GB）。**退役理由**：它冻的是**前复权视图**（锚定装配区间末因子 →
> 不可复现、改区间就改价），而行业做法是冻**不可变事实**（原始价 + 因子 + 公司行为表）——事实层 +
> `biz.raw_adj_factor` + 新落的 `parquet_v2\xdxr\` 事件表（63,396 条 / 5,126 只 / 1990~2026）已齐备，
> 且业务层覆盖更广（分钟 2009-01-05 起 vs 旧库 2016 起）、现场装配 1.6s 无性能劣势。消费侧
> `bars="kline"` / `bars_intraday="kline:…"` 现 **fail fast**（bad_args，文案指向 `bars="lake"`）；
> 建库/验证脚本归档 `工作区\回测复权口径_20260929\_退役归档\`。
> **回测数据源 = `bars="lake"` 双视图（2026-09-29 定稿，`"lake2"` 为等价历史别名）**：业务层现场装配
> `open/high/low/close` = **后复权**（信号/指标；历史不变 → 可复现、PIT）+ `raw_open/raw_high/raw_low/raw_close`
> （含别名 `close_raw`，`fin_sql` 衍生视图按此名取价算市值）= **原始价**（撮合/涨跌停/手数/资金等绝对量路径）
> + `adj_factor`/`vol`/`amount`；**f_end 缩放环节整体删除**。引擎侧信号/撮合价格分离
> （`Bar::exec_open/exec_close`，raw 四列齐备才用原始价、否则逐位回退旧行为；`bars` 与 `bars_intraday`
> 一侧有 raw 一侧没有 → `bad_args` 拒绝混价）；**除权除息会计层默认开启**
> （`apps\strategy_rs\src\ca.rs` + `sim_core::Pf::apply_xdxr`，消费 `parquet_v2\xdxr\`，除权日开盘前应用、
> 涨跌停基准改用除权参考价；`--no-xdxr` 关闭 / 事件表缺失静默降级=旧行为逐位一致）；
> 分钟 `bars_intraday="lake[:5min|:15min|:30min]"`（缺省 5min，2009-01-05 起）。
配套**股票池库** `ducklake_pools\`（2026-09-24 新增，2026-09-29 迁 lake：区间制成员 + pit 语义，
`strategy pool` CLI 12 子命令，`--db` 默认即该目录；策略 `CONFIG.universe=["pool:<名>"]` 一行引用；
在役 40 池——真时点规则池 all_listed/mainboard/csi800_mainboard +
**中证宽基族 csi300_pit/csi500_pit/csi800_pit/csi1000_pit/csi_a500_pit**
（2026-09-30 池资产化：csindex 调样公告链重建 + 官方 cons.xls 锚点 + 成员数守恒断言；
000852 floor 2022-06-11、000510 floor 2024-12-14）+ 预增池
np_growth2_mainboard·np_growth2v2_mainboard + **B2 专用池 b2_lowvol_800**
（2026-10-01：中证800真时点 ∩ 上月末60日波动率∈(1.2%,3%)，月度调仓；B2 超跌反弹在高波动票上
被 ATR 止损反复打出——真实引擎同窗 +80.7% vs 真时点800池 +57.8%、回撤 6.8% vs 11.8%、夏普 1.62 vs 1.07；
规则 SQL/研究/对拍见 `工作区\B2专用池_20260930\`），另有 29 个 CHESHI 静态迁移池
（无时点、成分前视知情使用）；池语义与陷阱见 pool-cli 技能；**逐日成分约束 2026-09-30 起可选**
（策略 `CONFIG.universe_mode="daily"` → 数据源期物化 `bars.in_universe` 列，信号一行过滤；
并集仍决定物化代码集），池资产体检 `scripts\v2\质检\池库体检.py`（台账 `pool-cli\references\池资产台账.md`））；**新增池**走 `scripts\v2\质检\新池脚手架.py`（模板 SQL/CSV + 五步判据 + 收尾清单，缺省只出计划不写库）与 pool-cli 技能 `references\新增池指南.md`；引擎侧 `pool create --check`＝登记前编译/列契约校验（不过不登记）、`resolve --strict`＝解析 **0 行**（规则池未物化 / 区间不覆盖该时点）即判 rejected rc=1（默认只 warning，`list` 带 `empty` 标记）。
配套**整仓快照备份** `G:\A-data_snapshots\`（2026-09-27 新增，G 盘 3 TB 到位后启用）：
`md_tools backup snapshot|list|prune|verify|restore` —— 硬链接去重（内容未变零成本）+ 时间桶保留
（7 天全留/30 天每天 1/180 天每周 1/更久每月 1）+ 空间守卫（水位 150 GB）；双档
light（**2026-10-02 实测 6,390 文件 / 173.0 GB 逻辑（1000 进制）**：含**在役 6 个 lake 全部**（biz/fin/idx/pools/ind/crypto）、
事实层与 `tsh_*` 基线；首次纳入 ind/bt 实拷 32.6 GB / 5 分钟，**其后每份增量 MB 级**——DuckLake 的 data 文件
append-only，未改写即走硬链接，故“大 lake 每份实拷 42 GB”的旧判断有误；`mirror/` 只读镜像走 EXCLUDE 不进档；
`ducklake_ind` 随 light 档（2026-09-29 修正：曾误列 EXCLUDE 致 full 名不副实）；`ducklake_bt`
（**已于 2026-09-29 退役删除**：注册项暂留、目录不存在，**新快照不再含**、历史快照内仍有其数据））/
full（**与 light 等同** —— 在役 6 个 lake 已全部纳入 light 档，full 不再有额外内容）；
**挂日更序列第 ⑨ 步**（⑧ 财务四步＋财务时点事件落地之后）；**数据层锚点自动备份已改为「写方挂钩为主 + 计划任务兜底」**：
**数据写方收尾即自动触发**（Rust `build-biz`/`build-ind`/`strategy pool` 写命令；Python **16 个落地脚本
23 处** `notify_backup()` —— 2026-10-02 实测校正（新增 `加密日更.py` 2 处；上一版记 15/21 是 2026-10-01
review #56 的数，原写"16 个脚本"曾把 `lakedb.py` 里的**定义**也数进去）。⚠️ **元数据两个写方
（`元数据\元数据清洗.py`/`同步元数据表.py`）未挂钩**：
它们的产物进备份锚点的 `meta` 维，改了**不会**触发自动备份，需靠 `backup hook` 逐时兜底或手工 `backup snapshot`）
→ `backup auto` 按数据层锚点判定（锚点=**在役 6 个 lake** 的 catalog 快照水位
＋`bt`（注册项暂留，恒 `-1/-1`）＋`parquet_v2` 全量＋
元数据目录），变了才打；另有 `backup hook install` 注册的 Windows 计划任务「A-data backup auto」逐时兜底
（**每 60 分钟、最小间隔 30 分钟**）；**不替代日更 ⑨ 步**；细节见
`.agents/docs/备份体系.md` 与 `backup-cli` 技能；方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`。
**恢复演练已实演（2026-09-27 首演 PASS）**：快照实拷恢复 62GB/14.7 分钟 + 914 parquet/18 表
行数逐一一致；季度演练流程与时间基线（**在役 6 个 lake 全在快照内** → **恢复=纯回拷**，完整份约 40 分钟级外推；
重建链路只在极端场景才用）见
`docs\质检\恢复演练_20260927.md`。
本目录（`F:\A-data`）自包含：数据/脚本/元数据/文档。

> **v1 冻结层已于 2026-09-22 退役删除**（`parquet\1min` 62.3 GB / 5841 文件 / 3,529,767,283 行、
> `minute.duckdb`、`scripts\{拉取,聚合,校验,监控}`、建设期进度汇报与拉取状态；v1 派生目录 9/19 已删）。
> 全量备份 `E:\A-data_backup\v1_退役_20260922\`（校验记录见 `工作区\v1退役_20260922\`）。
> **现行系统只有 v2 一层**；下文路径与配方均为 v2，任何 v1 路径引用均已失效。

## 三条硬性约定（新功能一律照此设计，验收必查）

1. **人机双接口**：同一功能同时给出
   - **机器接口**：结构化子命令 + `--json`（或 NDJSON）输出 —— 稳定 schema、退出码有语义、可解析；
   - **人类视图**：TUI 面板 / 表格 / 树 / 进度条 —— 与机器接口共用同一数据源，
     **TUI 内不得藏业务逻辑**（否则 Agent 走不到那条路径）。
2. **非交互可降级**：TUI 在非 tty、`--no-tui`、`NO_COLOR` 下必须退化为纯文本输出，
   否则 Agent 一驱动就被阻塞。Agent 默认走**结构化 CLI**，PTY 驱动 TUI 只作兜底
   （必须交互的场景，如 `sim_train ind` 答题）。
3. **可读性达标**：中文按**显示宽度**对齐（不能用 `len()` 补位）、数值带符号/单位/千分位、
   关键状态用颜色或标记；每个界面人眼过一遍再交付
   （2026-09-22 用户反馈：当前 `sim_train` CLI 输出可读性不强，是反面样本）。

## 硬约束（违反会出错或损坏数据）

1. **查询一律 `read_only=True` 打开 duckdb**（**全线已 lake 化，2026-09-29**：业务层 biz +
   fin/idx/pools/ind/crypto **在役六个 lake**（`crypto` 为 2026-10-02 新增）都是 DuckLake
   （**注册项共七条**，其中 **`bt` 目录已于 2026-09-29
   退役删除**、注册项暂留、挂载即失败）；
   旧单体 `.duckdb` 已于 2026-09-29 删除，
   仓库只留最前沿、冗余与历史交给 G 盘快照）。统一挂载层 **`scripts\v2\lakedb.py`（Python）/ `main.rs::LakeSpec`（Rust）**：
   ```python
   import sys; sys.path.insert(0, r"F:\A-data\scripts\v2")
   from lakedb import lake_attach                    # LAKES 注册表 biz/fin/idx/pools/ind/bt
   con = duckdb.connect()                            # 内部 LOAD ducklake + LOAD sqlite
   lake_attach(con, "biz", ro=True, use=True)        # 业务层 → USE biz
   lake_attach(con, "ind", ro=True, use=False)       # 指标库 → ind.<表> 前缀访问
   # 等价手写（biz 为例；fin/idx/pools/ind/bt 换 catalog/data 路径即可）：
   # ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' AS biz
   #        (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)  → USE biz
   ```
   ⚠️ **指标库消费查询现直连 `ducklake_ind\`（MVCC 并发）——`mirror\` 只读镜像已退役**
   （2026-09-29；`md_tools mirror` 子命令本体暂留但不再是日更步骤）；
   lake 原生 MVCC：写入期间读者可并发查询，无需再绕写窗口；
   `ADATA_DB_MODE=legacy` 为形态开关：旧库已于 2026-09-29 删除，仅当从快照恢复出旧库时可用。
2. **禁止用 `*.parquet` 直接 glob 事实层**：写盘临时文件是 `<name>.parquet.tmp`（`.tmp` 后缀），
   `*.parquet` 虽不会撞上它，但**不要**改成历史的 `?????????.parquet`——事实层实际命名是
   `parquet_v2\1min\<YYYY-MM>\<YYYY-MM-DD>.parquet`（stem 10 字符，月份文件名又不同），
   9 个 `?` 一个都匹配不到（**静默漏数据**）。正解：**按月目录/日文件显式列表扫描**
   （归档月用 `data.parquet`）；确需 glob 时用 `*.parquet` 并排除名字含 `.tmp` 的。
   （2026-10-01 全项目 review 更正：旧文案写的 `?????????.parquet` 全仓零使用、且与命名脱节。）
3. **禁止直接写事实层 `parquet_v2\` 目录**：写入必须走脚本（原子落盘 `.tmp` → `os.replace`）。
   自造写入绕过原子性，断电时会损坏数据。
4. **文件级读写互斥只对 legacy 单体库成立；在役 6 个 lake 走 MVCC（2026-09-29 起；crypto 2026-10-02 加入）**：
   biz/fin/idx/pools/ind/crypto 六个在役 lake（`bt` 注册项暂留、目录已删）全部 DuckLake 化后，**读者可在写入期间并发查询**，
   产线不再需要「避开写入窗口」；唯一残留约束是 **catalog.db 是 SQLite WAL 单写者**——
   **两个写入方不要并发跑**（如 `build-biz` × `派生频率落地`、`strategy pool refresh` × 池库维护）。
   独立 `.duckdb` 文件的「写时独占、常驻只读挡写方」语义随旧库删除一并失效
   （legacy 仅在从快照恢复出旧库时可用；2026-09-22 踩过：Python 版 serve 常驻只读卡住日更第 4~6 步）。
   被锁时**不杀他人进程**，记「未入库」，下次运行按待处理日集合
   `P = D ∪ (事实层有 − import_log 缺)` 自愈补做
   （2026-09-26 已实现：`build-biz --auto` 幂等补做"事实层有 − import_log 缺"，
   `status` 报中段缺日并提示；"D 日历缺日"仍由拉取层配方覆盖）。
5. **改完 v2 事实层 1min 数据必须重跑下游**：`build-biz`（复权入库）→ `派生频率落地`
   （5/15/30min+日K 物化、60min/周K 视图）→ `build-ind`（指标），不会自动更新。
6. **Python 解释器一律 `F:\A-data\.venv\Scripts\python.exe`**（自包含 duckdb/pyarrow/pandas/
   tushare/mootdx/tdxpy；系统 python 无这些包，本项目已无 D 盘依赖）。
7. **同一 token 的拉取任务永不并行**（tushare 财务链路互相限频，失败会成片出现，实测 1547 只）；
   拉取运行时禁止另开并发测速。
8. **资源占用与使用性能必须兼顾（2026-09-27 用户定，所有开发适用）**：
   脚本/管线/查询按**本机实际配置**设温和资源上限 —— DuckDB `memory_limit`/`threads` 按机器定
   （本机总内存 31.9GB，**脚本上限取 4GB 级，禁止抄 14GB 惯例**），长时间窗口排序必须配
   `temp_directory` 溢写；**亿级行表禁止无界 CAST 连接**，必须先按日期/键预过滤走 zonemap；
   后台长任务必须**盯内存**（`avail` 检查），顶满立即停并降配重跑。
   端到端回测管线追求 **≤3 分钟级**：超时必须**先给组件计时（剖分到每次引擎调用/每个物化环节）
   再修最大头**，禁止以"能跑完"交付。
   （2026-09-27 实锤与基线：kline 验收白名单丢 ts_code 维度致分钟快照 18 倍膨胀（4.6GB/1.68 亿行
   vs 应有 274MB/919 万行）+ 抄 14GB 惯例 → 单次回测 ~14 分钟、31.9GB 机器剩 1.4GB。
   当日修复并优化后的 B2 基线：signals 4s / bars 物化 9s / 分钟窗物化 12s / **引擎单次 6.6s** /
   manage 单轮 ~30s（MultiIndex .loc is_unique 全量扫描与全表深拷贝两热点已修）/
   **全链路 ~203s**。教训：单 ulp 浮点差可翻转刀锋边沿（pct_chg=4.00% 门槛实测翻转），
   验收对拍以绩效逐位为准、此类例外须留痕。
   **存量与新增分界（2026-09-27 清账）**：存量日更管线（`scripts\v2\` 与 `md_tools` 的
   6~20GB）为**实测调优值**，保留——但运行其间勿并发重任务；**新开发与研究脚本**一律
   4GB 级起步，需要更高按组件实测上调并在注释注明；遗留路径（如 `snapshot.py`）已按本条对齐。）

## 技术栈与分层约束（2026-09-19 定稿）

> **正式技术栈 = Rust；Python 只负责拉取、测试、临时。** 判据一句话：
> **这段逻辑要长期重复运行吗？** 是 → Rust（`scripts\md_tools\`）；
> 否 → Python（拉取 / 质检 / 工作区）。两侧结果必须可互验。

### Python —— 拉取 / 测试 / 临时（越界即违例）

只允许四类：
1. **拉取**：tushare 仅有 Python SDK，落地拉取链路（`scripts\v2\落地\` 的 T1 日切片 / T3 因子）维持 Python
2. **测试与质检**：口径原型、正确性 oracle、`scripts\v2\质检\` 全套（验证属于测试范畴）
3. **临时探查**：工作区任务目录内的 `_` 前缀脚本，一次性，可整体清理
4. **应用**（2026-09-21 用户决策新增）：`apps\` 下的交互式工具——交易模拟训练
   `apps\sim_train\`（CLI + Python 库）；只读业务库/指标库，重计算走 DuckDB SQL，
   用户数据在各自 `data\`（不入 git）；2026-09-23 起 apps/sim_train 为独立本地仓、永不入远端 —— 见 Git 边界节。
   2026-09-24 新增**策略层 Python 运行器** `apps\strategy\`（loader/ctx/runner + manage 两遍管线 +
   回测产物 reports + 股票池 universe；独立本地仓永不推送；Rust 侧 = `apps\strategy_rs`）。
   **2026-09-28 直连改造（快照机制退役）**：回测数据源改 `bars="lake"`（业务层现场
   装配 + `CONFIG["fin_sql"]` 衍生视图现算，`dblink.py` 统一挂载与事件表水位守门）；
   **2026-09-29 复权口径定稿（双视图 + 会计层 + 冻结库退役）**：装配改**双视图**（后复权做信号/指标、
   `raw_*` 原始价做撮合/涨跌停/资金，`f_end` 缩放环节整体删除），引擎信号/撮合价格分离且
   **除权除息会计层默认开启**（`apps\strategy_rs\src\ca.rs`，消费 `parquet_v2\xdxr\`），
   分钟装配切业务层（`bars_intraday="lake[:5min|:15min|:30min]"`，2009-01-05 起），
   `ducklake_bt` 冻结库退役删除、`bars="kline"` fail fast；新增收益率路径 oracle
   `apps\strategy\returns_oracle.py`（因子研究快路径 + 撮合引擎的独立验收基准；**2026-09-30 起有 CLI**：`python -m strategy returns --bars F --weights F`（**须在 `F:\A-data\apps` 下运行**，否则 `No module named strategy`），此前只能 import）；
   策略层测试总入口 **`apps\strategy\tests\run_all.py`**（2026-10-01 review #4 新增：core/manage/universe/loop/reports 5 套件 + **2026-10-02 增 `crypto` / `crypto_xcheck` /
   `crypto_manage` → 共 8 套件**；**2026-10-03 review 增 `ashare_xcheck`（A 股 engine.rs ↔
   returns_oracle 跨实现差分，报告称"本轮最值得做的一件"）→ 共 9 套件**，逐套件实测（2026-10-03）：
   core 26 / manage 41 / universe 52 / loop 15 / reports 40 / crypto 52 / **crypto_xcheck 18** /
   **crypto_manage 57** / **ashare_xcheck 8** = **309 例**（55 个比较点最大相对误差 4.383e-16），
   退出码可作门禁；
   `crypto_manage` 含**端到端真跑一次加密两遍管线**（~60s，是套件里最慢的一个））；
   改造记录与三种口径对拍 `工作区\回测复权口径_20260929\实施记录_复权口径改造.md`。
   财务 PIT 口径下推为**口径正本** `apps\strategy\fin_sql\fin_point_views.sql`（事件溯源，
   消除旧快照的更正公告/年报晚公告/窗口起点塌缩/生效日平局四类前视与任意性），
   物化于 `ducklake_fin` 的 `fin_ttm_ev/fin_share_ev`——重建脚本
   `scripts\v2\落地\财务时点事件落地.py` **已挂日更序列固定步骤**（⑧ 财务数据落地之后、
   整仓快照之前；2026-09-29，幂等 ~47s；消费侧水位过期即报错兜底）。改造记录与对拍：
   `工作区\策略直连改造_20260928\`

- 禁止把 Python 计算逻辑固化为新正式资产：`scripts\` 下**不再新增** Python 正式计算脚本
- 存量例外：`派生频率落地.py` 等 SQL 编排脚本维持运行，**需要实质修改时优先迁移为 md_tools 子命令**

### 栈分层原则

1. **口径在 Python，实现在 Rust，验证在 Python**：公式先在 Python 打样并冻结数值口径
   （pandas / DuckDB SQL 均可），Rust 实现后与 oracle 比对（逐位或 ≤1e-9），一致才上线——
   「Python 打样 → Rust 转正 → 两侧互验」三步缺一不可
2. **制品模式**：编译频率 = 引擎改动频率，与数据规模、日更频率无关；
   性能优化先实测（同机对比）再动手，不凭感觉
3. **性能敏感路径禁用 Python 循环**：递归指标等 O(n) 全库扫描必须在 Rust 或 DuckDB SQL 内完成；
   Python 只做一次性、小数据、分钟级以内的活


### Rust 引擎速查（四环详情：.agents/docs/Rust工作流与分层.md）

- 判据：长期重复运行的计算/写入 → Rust（scripts/md_tools），单二进制制品模式，日更运维永不触发编译
- 子命令（2026-09-25 起全量 CLI 化，接口契约见 .agents/docs/CLI接口规范.md）：
  `build-biz`（复权入库；**2026-09-27 起过滤"不可能值"**：任一价 ≤0 或 vol<0 的 bar 不进业务层，
  与 NULL 占位同一 WHERE，fact_valid 对账口径同步——事故与修复见 工作区\无效价修复_20260927\；
  被过滤坏值按 码×日×问题 记入 `quality_events` 台账（**2026-10-01 起带处置闭环列
  `status`/`reviewed_at`/`review_note`** —— 实测 `open` 359 / `accepted` 10，可区分「已复核」与「从未看过」），
  `import_log.dropped` 记无因子丢行
  —— ⚠️ **该列目前全库恒 0，不可当因子断供信号**（2026-10-01 全项目 review 实测：
  事实层 3,541,222,637 − 业务层 3,540,675,942 = 546,695 行的真实丢行里，无因子占 543,455
  却没有任何一日 `dropped > 0`；根因是它只在 2026-09-27 加列后**重导**的日才写入，
  而各日早已导入过。看因子断供请用 `biz.factor_gap`（`sum(gap_rows)`）或 T8 缺口归因）/
  `build-ind`（指标；**2026-09-29 起输出为 lake**：默认 `F:/A-data/ducklake_ind`，`--out` 传的是
  **lake 目录**，传 `.duckdb` 报 bad_args）/ `query-ind`（现算）/ `archive-month`（月归档）/
  `lake-maintain`（**日更收尾步**：`[--key biz|fin|idx|pools|ind|bt|all] [--keep-snapshots N]
  [--dry-run] [--json]`，过期旧快照 + 清理无引用数据文件；实测 ind 快照 12→8、清理 3 文件、行数不变）/
  `status`（全链路新鲜度只读聚合，基准=事实层最新日，busy 不计失败）/
  `backup`（整仓快照：`snapshot|list|prune|verify` + **`restore`**（**2026-09-30 新增**：回拷快照到目标，覆盖在役仓库须 `--yes`、异路径配 `--rewrite-catalog`、`--verify` 逐文件核对）/ **`anchor`**（数据层锚点）/ **`auto`**（锚点变了才打）/ **`hook`**（注册为 Windows 计划任务，`install|status|uninstall`），硬链接去重 + 时间桶保留 + 空间守卫）/
  `mirror`（**已退役**：只读镜像 `indicators.duckdb` → `F:\A-data\mirror\`；lake 化后指标消费直连
  `ducklake_ind\`（MVCC），子命令本体暂留但不再是日更步骤，`mirror\` 也自 2026-09-29 起排除出所有备份档）——
  全部支持 `--json`（envelope schema=1 走 stdout）+ 退出码 0/1/2/3（bad_args→2 / rejected·db_locked→1）；
  未知参数 fail fast（不再静默忽略）；**子命令级 `--help` 可用（2026-09-30 CLI 审计后补齐，退出 0）**
- 四环（全部经 build.py 包装，实测基线）：编辑环 check（0.5~0.8 秒）→ 验证环 test --release（**≈34 秒 / 193 例，2026-10-03 实测**；旧记 1.7 秒）→
  lint 门 clippy --release + 格式门 fmt -- --check → 交付环 build --release（增量 6.6 秒 / no-op 0.6 秒）
- **dev profile 全面禁用**：碰 dev = DuckDB C++ 冷编 10~30 分钟 + 7.4 GB —— build.py 硬性拦截
  （强制注入 --release、拒绝 --profile dev、拒绝 cargo clean、锁死 CARGO_TARGET_DIR）
- Cargo workspace：库根 Cargo.toml（成员 scripts/md_tools + apps/sim_train_rs + crates/sim_core +
  apps/strategy_rs **四个已落地成员**），Cargo.lock 权威在库根；
  `sim_core` = **策略层口径层**（2026-09-24 抽自 sim_train_rs：rules 停牌·涨跌停 / portfolio 组合会计·费用·T+1 批次账本 / perf 回撤 / fmt 舍入·千分位），
  供 sim_train_rs 与 strategy_rs 共用，**防口径分裂**（设计见 工作区/策略层设计_20260923/策略层设计方案_20260923.md）；
  `apps/strategy_rs` = 策略层 Rust 侧（撮合引擎 binary `strategy` + 股票池 CLI `strategy pool`，2026-09-24 落地；
  策略文件在 `apps\strategy\examples\`，回测产物区 `报告\回测\` 见 .agents/docs/回测产物规范.md）
- sim_train_rs 已接管 `serve` / `watch` / `tui`（**`/mtw` 控制台 2026-09-23 起走 Rust 二进制**；契约互验 = 25 项测试 + 27 例 HTTP golden）
- 冷编触发清单（动前先告知用户）：新增/升级依赖、改 features、升级 rustc、删 target/release —— 均 30 分钟级

## Git 与远端边界（2026-09-23 用户定稿）

> 判据：**长期资产入远端；过程性/过渡性代码走本地独立仓** —— 边界由仓库结构保证，不靠纪律。

| 类别 | 归属 | 做法 |
|:--|:--|:--|
| 数据层拉取/质检/元数据脚本、Rust 引擎、文档与技能 | **资产 → 入远端** | 正常 track 于主仓（`scripts/`、`docs/`、`.agents/` 等） |
| 过程性/过渡性 Python（如 `apps/sim_train` 模拟交易、`apps/strategy` 策略层运行器，最终整体重构 Rust） | **不入远端** | 独立本地仓管理 + 主仓 ignore，永不推送 |
| 会话数据 / 令牌 / 工作区过程文件 | 不入远端 | 既有 ignore（`工作区/`、`*web_token*`、`apps/sim_train/` 等） |

- **主仓（推 origin）永远零 `apps/sim_train`**：2026-09-23 已树上剥离（`git rm -r --cached` + ignore，
  commit `ac20c84` 并已推送）；远端**历史**中已有的 27 个 sim_train 提交保留（private 仓 —— 不重写历史、不 force push）。
- **独立本地仓**（`apps/sim_train/.git`）：29 文件、**remotes 为空、永不 git remote add**；exFAT 不记录所有权 →
  每条 git 命令带 `-c safe.directory=<该目录>`（不动全局 .gitconfig）；自管 `__pycache__/` ignore。
- **主仓 remote 已改为 SSH（2026-10-02）**：`origin = git@github.com:PRTSPro/dsh-MagicTransaction.git`。
  起因：`gh` 的 token **已失效**（`gh auth status` → `The token in default is invalid`），
  https 路线（原 origin）fetch/push 都要凭据而被挡（`failed to execute prompt script`）；
  实测 **SSH 公钥有效且免代理**（`Hi PRTSPro! You've successfully authenticated`），
  故切 SSH 一次性解决 fetch 与 push。验证：`git ls-remote origin HEAD` / `git fetch origin` 均 rc=0。
  ⚠️ **取舍**：SSH 在**受限沙箱**下会撞命名管道（`couldn't create signal pipe`）——那种场景需要
  https + 有效 token（技能 `github-connect` §配方 E：`GIT_CONFIG_COUNT/KEY_0/VALUE_0` 注入
  `http.extraheader`，token 不落盘）。**即若要恢复 https 兜底，得先 `gh auth login` 刷新 token。**
  `maintenance.autoRepack=false` 已持久配置（本机 geometric repack 必失败成噪音）；
  ⚠️ **别用临时 `GIT_CONFIG_GLOBAL` 顶掉全局配置**（会丢代理 `http.proxy=127.0.0.1:7897` → 直连被重置 →
  误判成 token 失效）。完整配方与症状速查见全局技能 `github-connect`。
- Python 端后续改动一律提交到独立仓，直至整体重构为 Rust（迁移映射见 .agents/docs/sim_train迁Rust契约映射.md）。


## 文件与工作区（细则：.agents/docs/文件与工作区约定.md）

- **一任务一目录**：全部产物进 工作区/<任务名>_<YYYYMMDD>/，**目录即交付边界**；
  库根 / scripts / 元数据 / parquet_v2 / docs 下禁止新增临时文件
- **命名判据**：下划线开头 = 过程文件（可整体清理）；无前缀 + 中文日期 = 正式交付物；
  NN_<中文动作>.py 序号即执行顺序
- **资产判据**：需要第二次运行 → scripts/（长期重复运行的计算用 Rust md_tools）；看完即弃 → 工作区任务目录

## 环境与运行

- 解释器：`F:\A-data\.venv\Scripts\python.exe`（自包含；本项目已无 D 盘依赖，v2 配方统一用 %PY%）
- 代理环境变量 `HTTP_PROXY/HTTPS_PROXY` 本机不可用 → 脚本已内置清空；requests 还会读注册表
  代理，故 https 请求必须 `Session().trust_env = False`（见 SKILL.md 铁律 1）
- 全部脚本使用 `F:\A-data` 内的**绝对路径**，可在任意工作目录运行
- ⚠️ **本机没有 PowerShell 7**：工具与自动化跑的是 Windows PowerShell 5.1，`pwsh -File` 会报
  「不是可识别的命令」；PS 5.1 读**无 BOM** 的 UTF-8 脚本会按 GBK 解析 → 含中文的 .ps1
  必须存成 UTF-8 with BOM（2026-09-22 踩过）
- 完整建设过程存档：`D:\CHESHI\工作区\分钟库建设\`（历史，只读）；
  v1 退役备份 `E:\A-data_backup\v1_退役_20260922\`


## 已知陷阱（全集：.agents/docs/已知陷阱.md —— 动手前命中场景先查）

- **cargo 碰 dev profile = DuckDB C++ 冷编黑洞**（10~30 分钟 + 7.4 GB/份）→ 一切构建走 build.py（已硬性防呆）
- **F 盘 exFAT**：write/edit 工具原子写 2026-09-22 曾必失败（EISDIR link）→ 2026-09-26 曾复测不复现，
  **但 2026-09-29 又复现一次**：`write` **新建**文件仍报 `EISDIR ... link`，`edit` 改**已存在**文件正常 →
  **新建文件先落一个占位（pwsh `Set-Content`）再用 write/edit 填**；若仍失败改用 Python/pwsh 写文件
  （bash heredoc 大段写盘仍有截断风险，见 已知陷阱.md）。查询 duckdb 一律只读（硬约束 1）
- **读写互斥现状**：**6 个在役 lake（biz/fin/idx/pools/ind/crypto）**MVCC 并发，读者不再挡写方
  （`bt` 注册项暂留、目录 2026-09-29 已删，挂载即失败）；
  单体 `.duckdb` 的「写时独占 / 常驻只读挡写方」随旧库删除一并失效（legacy 仅在从快照恢复出旧库时可用）；
  任何模式下**同一 catalog 的写方永不并发**（SQLite WAL 单写者），被锁不杀进程、记未入库待自愈（硬约束 4）
- **Rust duckdb 里 `current_date`/时区函数触发 icu 联网 autoload → 本机坏代理下无限挂死**（2026-09-24 踩过）
  → 连接先 `SET autoinstall/autoload_known_extensions = false`（pool.rs `harden()`），日期用 `CAST(now() AS DATE)`
- **管道 `| tail` 会吞四环退出码**：`build.py fmt -- --check | tail` 恒 rc=0，格式门形同虚设
  （2026-09-24 review 抓到 fmt 门破防）→ 每环单独跑并看退出码，或用 `PIPESTATUS`
- **DuckDB `CHECKPOINT` 不回收主文件空间**：反复 DELETE+INSERT 的库会死块堆积
  （2026-09-27 审计实测 `indicators.duckdb` 46.6% / 8.37 GB 空洞；该库 2026-09-29 已迁 `ducklake_ind`，本条为 legacy 历史）→ 判定看
  `pragma_database_size()` 的 free_blocks 占比；只追加的库（minute_v2/backtest_kline）死块率 0.0% 是干净基线
- **快照硬链接的边界**：`*.duckdb`/`*.wal`/`*.local`/`_state` 的 json·log/`.git` 小文件都是**就地改写**
  → 永不硬链接（共享 inode 会让旧快照跟着变）；parquet 事实层走 `.tmp`+`os.replace`（新 inode）可安全硬链接
- **DuckDB 1.5.5 里 `rows` 是保留字**：`count(*) rows` 报 Parser Error；被 try/except 包住时**静默失败**
  （2026-09-27 探针 213 个月全灭却只打印空结果）→ 别名用 `n_rows`，探针 except 分支必须打印错误
- **DuckLake（在役 6 库全 lake：biz/fin/idx/pools/ind/crypto；`bt` 注册项暂留、目录已删）
  硬限制与坑**：① catalog.db 必须 **WAL 模式**
  （否则读者共享锁阻塞写者提交，POC 写者 0 成功 5 错误实锤；**新迁库默认 `delete` 模式**——
  2026-09-29 收尾实测五个新 lake 全是 delete 并已全改 WAL）→ **建库后必查
  `PRAGMA journal_mode`（lake 模板固定验收项）**，防复发用 `lakedb.ensure_catalog_wal()`
  （`lake_attach(create=True, ro=False)` 首次建库即落 WAL）；② **不支持 PRIMARY KEY / UNIQUE /
  CHECK / SEQUENCE / nextval**（建表即报 `constraints are not implemented`）→ 唯一性与取值约束
  **一律上移应用层**（`NOT EXISTS` 守卫、序号 `MAX+1`），`ON CONFLICT` 会报错且可能被 try/except 静默吞掉；
  ③ 更隐蔽：**`INSERT OR IGNORE` / `INSERT OR REPLACE` 不报错但静默退化为普通 INSERT（不再去重）**；
  ④ 小表数据默认**内联进 `catalog.db`**（不能靠"扫 data/*.parquet"核对数据，要看 catalog）；
  ⑤ 分区语法 `ALTER TABLE t SET PARTITIONED BY (month(trade_time))`（不是 PARTITIONED BY 子句）；
  ⑥ 连接模式固定 `内存库 → LOAD ducklake → LOAD sqlite → ATTACH … (DATA_PATH …[, READ_ONLY]) → USE`，
  ATTACH 选项**逗号分隔**，扩展需手动装在 `~\.duckdb\extensions\v1.5.5\windows_amd64\`（直连 CDN 限速挂死）；
  ⑦ 生命周期维护 `md_tools lake-maintain`（过期旧快照 + 清无引用数据文件，日更收尾跑）；
  ⑧ **catalog 硬绑定原始绝对路径**：快照副本恢复到异路径后直接挂载会被拒，`OVERRIDE_DATA_PATH true`
  只是绕过校验（**实测删掉副本 data\ 仍能查出结果 = 读的是源路径**）→ 恢复到原路径 `F:\A-data\ducklake*\`
  才「回拷即用」，跨盘恢复必须先改写 catalog 内的路径（见 `docs\质检\恢复演练_20260927.md`）。
  全集见 已知陷阱.md
- **DuckLake 上 `executemany` = 性能黑洞，且可能静默不落库**（2026-10-02 实测）：
  `con.executemany("INSERT INTO t VALUES (?,…)")` 写 4320 行耗 **157 秒**（≈36ms/行），
  且探针中出现过"跑完 157s、`count(*)`=0"的**静默不提交**；同一批数据改
  「显式事务 + `con.register(df)` + 单条 `INSERT INTO t SELECT * FROM df`」只需 **0.04 秒**（≈4000×）。
  **全项目纪律：写 DuckLake 一律走批量 `INSERT ... SELECT`，禁用 `executemany`。**
  项目内既有先例同结论（`指数成分月度落地.py::_insert_batch` 注释「曾卡 40 分钟，禁用」）。
  ⚠️ 遗留待修：`指数日线腾讯.py` 仍有 3 处 `executemany`（L291/378/380）。
  推论：**写库路径不能只信返回值** —— 落地脚本必须"写后读回核对行数"（fail-closed），
  否则静默不落库会一路绿灯。
- **DuckLake 上「逐行记账」和 `executemany` 一样是黑洞**（2026-10-02 实测，扩库时才暴露）：
  `加密日更.py` 原先每落一天就调一次 `mark()`（**2 条 DuckLake 语句/天**）。日更节奏下
  每天只补 3 天 = 6 条语句、0.2 秒，**永远看不出问题**；但 `--full` 补 1d 全历史 = 2,589 天
  → **5,178 次事务/标的 = 3.2 分钟/标的**，乘 528 只 = **28 小时**，而真正取数只要 2 页 ≈ 3 秒
  —— **99.8% 的时间花在记账上**。改成「一个连续区间一次事务」（`mark_many`：DELETE 区间 +
  `register(df)` + `INSERT ... SELECT`）后 **3.7 秒/标的，52 倍**。
  **纪律：批量场景下，账本/状态表的写入必须与业务数据同等批量** —— 别因为"它只有几列"就逐行写。
  这条是 AGENTS.md 硬约束 8「先给组件计时再修最大头」的教科书案例：不剖分就只会觉得"扩库怎么这么慢"。
- **加密数据源必须走代理，与项目其他源相反**（2026-10-02 实测）：直连（`trust_env=False`）
  对 Binance/OKX/CoinGecko **全部超时**且 **DNS 被污染**（实测 `www.okx.com → 169.254.0.2`）；
  显式走 Clash `127.0.0.1:7897` 则全部 200。⇒ 加密脚本仍 `trust_env=False`（保持确定性）但
  **显式注入代理**，只认专属变量 `ADATA_CRYPTO_PROXY`（`direct` = 强制直连）。
  **踩坑留痕**：首测用 `Invoke-WebRequest` 得到"全部 200"并据此误判为直连可达 ——
  PS 5.1 默认走 **WinINET 系统代理**。**凡"本机能否连通某外部服务"的结论，
  必须用生产同款 HTTP 栈复测。**
- **`edit`/`write` 工具会把存量文件的 CRLF 改成 LF** → `git diff` 把整文件报成重写
  （2026-10-02 实测：`main.rs`/`status.rs` 真实改动 167 行，diff 却显示 2582 行）。
  本仓库 `.rs` 是**混合行尾**（HEAD 里 12 个 CRLF / 26 个 LF，无全局约定）。
  ⇒ **改过 CRLF 存量文件后，交付前必看 `git diff --stat`**；发现整文件重写就还原行尾
  （照 `工作区\加密支持_20261002\_fix_eol.py`：只改行尾、不动内容）。
- **改文件一律 `open(p,'rb')` 读 + `open(p,'wb')` 写 —— 绝不用文本模式**（2026-10-02 实测）：
  用 `io.open(p, 'w', ...)` 后 `.write(bytes)` 时，**`'w'` 在 `open` 那一刻就截断了文件**，
  随后的 `TypeError: write() argument must be str, not bytes` 只是**事后**报错 ——
  实测把 `scripts\v2\质检\加密质检.py` 变成 **0 字节**（原 18,203 字节），
  靠 `git checkout --` 才恢复，代价是**丢掉当次未提交的补丁**（已重做）。
  文本模式还有 universal-newlines 转行尾的老问题（见上一条）⇒ **一律二进制模式**。
  ⚠️ 恢复前先看 `git status`：`git checkout --` 会连**同批未提交的正确改动**一起丢掉。
- **PowerShell 会把 `1d` / `1l` / `1kb` 当数值字面量后缀吃掉**：`--freqs 1m,1d` 不加引号 →
  Python 实收 `['1m,1']`（`d` 没了），报"未知周期 '1'"。**逗号列表一律加引号**：
  `--freqs "1m,1d"`。加密日更脚本对该症状有专门提示。
