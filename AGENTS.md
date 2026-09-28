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
> **统一结构 2026-09-26 起**：SKILL.md=铁律+任务路由（≤100 行），细节在各自 `references\` 按需读）：
> `data-cli`（数据层：日更十步/六子命令/status 判读/查询与质检/整仓快照备份）、`strategy-dev`（策略文件：建/改/迭代、loop 研发循环、信号模式与契约）、`backtest-cli`（回测规范：数据源 lake 直连/kline 冻结库（快照已退役）、五件套、产物与复现、研究统计）、`pool-cli`（股票池：pool 十二子命令/区间制时点语义/pit 真伪判定/已知问题）、`free-source-data`（免费数据源：源地图路由/四源接入配方/方法论与资产索引）、`doc-sync`（文档同步：事实基线探针/过期十三类处置/核验与提交）、`mtw`（交易模拟器控制台，输入 `/mtw`；仓库副本 `apps/sim_train/mtw.skill.md`，改完两边同步）。


## 索引（详情按需读）

| 场景 | 详情文档 |
|:--|:--|
| 产品愿景 / TUI 三形态 / 运维形态 / 推进顺序 | .agents/docs/产品方向与推进.md |
| Rust 四环工作流详情 / workspace / 冷编清单 | .agents/docs/Rust工作流与分层.md |
| 关键路径 / 数据规格速查 | .agents/docs/关键路径与数据规格.md |
| v2 管线配方（日更十步 / 质检 / 财务） | .agents/docs/高频任务配方.md |
| CLI 接口规范（envelope schema=1 / 退出码 0-3 / status 口径） | .agents/docs/CLI接口规范.md |
| 已知陷阱全集（动手前命中场景先查） | .agents/docs/已知陷阱.md |
| 工作区目录 / 命名 / 存放边界细则 | .agents/docs/文件与工作区约定.md |
| sim_train 迁移进度 / 契约映射（Python→Rust） | .agents/docs/sim_train迁Rust契约映射.md |
| 回测产物规范（策略层，参照 CHESHI 规则） | .agents/docs/回测产物规范.md |
| 技能库（按域：数据 / 策略文件 / 回测 / 股票池 / 数据源 / 文档同步 / `/mtw`） | .agents/skills/<名字>/SKILL.md |

## 定位

A 股分钟级行情库：**后复权 1min（35.4 亿行 × 4309 交易日，2026-09-29 实测）、5/15/30min 物化
+ 60min/周K 视图**，活水至最新交易日；事实层 Parquet + **业务层 DuckLake**
（`ducklake\` 88.2 GB（2026-09-29 实测）：SQLite catalog + parquet 数据文件；2026-09-28 自 minute_v2.duckdb
152 GB 单文件全量迁移并删除原库——MVCC 读写并发，业务层读写互斥自此解除）。
配套**指数日线库** `index.duckdb`（2026-09-25 新增：19 只宽基+中证行业，上证指数 1990-12-19 起，
独立库与业务层并行互不影响，腾讯免费源日更）。
配套**回测冻结 K 线库** `backtest_kline.duckdb`（2026-09-27 新增：2016~2026 前复权
5/15/30/60min + 日线 2009 起供预热；独立静态、不参与日更，直接用于回测；建库/验证正本
`scripts\v2\落地\回测冻结库{落地,验证}.py`，消费侧 `apps\strategy\sources.py` 的 `bars="kline"`）。
配套**股票池库** `pools.duckdb`（2026-09-24 新增：区间制成员 + pit 语义，`strategy pool` CLI 12 子命令；
策略 `CONFIG.universe=["pool:<名>"]` 一行引用；在役 34 池——真时点规则池 all_listed/mainboard/
csi800_mainboard + 预增池 np_growth2_mainboard·np_growth2v2_mainboard，另有 29 个 CHESHI 静态迁移池
（无时点、成分前视知情使用）；池语义与陷阱见 pool-cli 技能）。
配套**整仓快照备份** `G:\A-data_snapshots\`（2026-09-27 新增，G 盘 3 TB 到位后启用）：
`md_tools backup snapshot|list|prune|verify` —— 硬链接去重（内容未变零成本）+ 时间桶保留
（7 天全留/30 天每天 1/180 天每周 1/更久每月 1）+ 空间守卫（水位 150 GB）；双档
light（≈155 GB，含 ducklake 业务层、事实层与**不可重建**的 `financial.duckdb` tsh_* 基线；
2026-09-28 迁移后首档实测 155.10 GB / 实拷 94.11 GB / 859s，此后增量 ≈10 秒级）/
full（≈200 GB，另含两大可重建库 indicators+backtest_kline；**默认只保 1 份**——两大库不能硬链接、
每份实拷 ~45 GB 不 scale，日常只跑 light）；
**挂日更序列第 ⑨ 步**（⑧ 财务四步＋财务时点事件落地之后）；方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`。
**恢复演练已实演（2026-09-27 首演 PASS）**：快照实拷恢复 62GB/14.7 分钟 + 914 parquet/18 表
行数逐一一致；季度演练流程与最坏恢复时间基线（恢复 15 分钟 + 三大库重建 ~2 小时）见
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

1. **查询一律 `read_only=True` 打开 duckdb**（指标库/财务库/指数库/股票池库都一样）；
   **业务层 = DuckLake（2026-09-28 起，minute_v2.duckdb 已退役删除）**：连接走
   内存库 + LOAD 扩展 + ATTACH（READ_ONLY），Python/Rust 同构：
   ```python
   con = duckdb.connect()
   con.execute("LOAD ducklake"); con.execute("LOAD sqlite")
   con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' AS biz "
               "(DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)")
   con.execute("USE biz")   # 表/视图不带 biz. 前缀时必须 USE
   ```
   指标库消费查询默认连只读镜像 `F:\A-data\mirror\indicators.duckdb`（⑨b 刷新）；
   lake 原生 MVCC：`build-biz` 写入期间读者可并发查询，无需再绕写窗口。
2. **glob 禁用 `*.parquet`**：写盘临时文件可能被匹配（IO Error 或读到半成品）。
   用 `?????????.parquet`，或 `*.parquet` + 过滤文件名含 `.tmp.` 的。
3. **禁止直接写事实层 `parquet_v2\` 目录**：写入必须走脚本（原子落盘 `.tmp` → `os.replace`）。
   自造写入绕过原子性，断电时会损坏数据。
4. **独立 duckdb 文件读写互斥（双向）仍然成立**（指标库/财务库/指数库/股票池库）：
   写入方运行期间其他进程连只读都打不开；任何进程常驻只读连接（如 **Python 版**
   `apps\sim_train` 控制台 serve）也会阻塞写入方（2026-09-22 踩过：全链路日更第 4~6 步被卡；
   2026-09-23 Rust 版 serve 已改为每请求开连接）。**业务层 lake 无此问题**（MVCC 并发，
   2026-09-28 起），但 lake 的 catalog.db 是 SQLite WAL **单写者**——两个写入方
   （`build-biz` × `派生频率落地`）不要并发跑。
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
   **2026-09-28 直连改造（快照机制退役）**：回测数据源改 `bars="lake"`（业务层现场前复权化
   装配 + `CONFIG["fin_sql"]` 衍生视图现算，`dblink.py` 统一挂载与事件表水位守门）；
   财务 PIT 口径下推为**口径正本** `apps\strategy\fin_sql\fin_point_views.sql`（事件溯源，
   消除旧快照的更正公告/年报晚公告/窗口起点塌缩/生效日平局四类前视与任意性），
   物化于 `financial.duckdb` 的 `fin_ttm_ev/fin_share_ev`——重建脚本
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
  被过滤坏值按 码×日×问题 记入 `quality_events` 台账，`import_log.dropped` 记无因子丢行）/
  `build-ind`（指标）/ `query-ind`（现算）/ `archive-month`（月归档）/
  `mirror`（只读镜像：`md_tools mirror --verify` 整库拷贝 `indicators.duckdb` 9.95GB 到
  `F:\A-data\mirror\`，解耦 build-ind 写窗口与消费查询；minute_v2 镜像已随 2026-09-28
  lake 迁移退役——lake MVCC 并发不再需要业务层副本）/
  `status`（全链路新鲜度只读聚合，基准=事实层最新日，busy 不计失败）/
  `backup`（整仓快照：`snapshot|list|prune|verify`，硬链接去重 + 时间桶保留 + 空间守卫）——
  全部支持 `--json`（envelope schema=1 走 stdout）+ 退出码 0/1/2/3（bad_args→2 / rejected·db_locked→1）；
  未知参数 fail fast（不再静默忽略）
- 四环（全部经 build.py 包装，实测基线）：编辑环 check（0.5~0.8 秒）→ 验证环 test --release（约 1.7 秒）→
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
- 主仓推送：`maintenance.autoRepack=false` 已持久配置（本机 geometric repack 必失败成噪音）；push 走 GCM 凭证需提权。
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
- **F 盘 exFAT**：write/edit 工具原子写 2026-09-22 曾必失败（EISDIR link）→ **2026-09-26 复测已不复现**
  （新建+编辑共 7 次全成功），当前可直接用；若复发改用 Python/pwsh 写文件（bash heredoc 大段写盘
  仍有截断风险，见 已知陷阱.md）。查询 duckdb 一律 read_only=True（硬约束 1）
- **业务库读写互斥双向**：常驻只读连接会挡住 build-biz/build-ind 写入方（Rust serve 已不持有，Python 版仍会）；
  日更写入窗口前先确认无持有者，被锁不杀进程、记未入库待自愈（硬约束 4）
- **Rust duckdb 里 `current_date`/时区函数触发 icu 联网 autoload → 本机坏代理下无限挂死**（2026-09-24 踩过）
  → 连接先 `SET autoinstall/autoload_known_extensions = false`（pool.rs `harden()`），日期用 `CAST(now() AS DATE)`
- **管道 `| tail` 会吞四环退出码**：`build.py fmt -- --check | tail` 恒 rc=0，格式门形同虚设
  （2026-09-24 review 抓到 fmt 门破防）→ 每环单独跑并看退出码，或用 `PIPESTATUS`
- **DuckDB `CHECKPOINT` 不回收主文件空间**：反复 DELETE+INSERT 的库会死块堆积
  （2026-09-27 审计实测 `indicators.duckdb` 46.6% / 8.37 GB 空洞）→ 判定看
  `pragma_database_size()` 的 free_blocks 占比；只追加的库（minute_v2/backtest_kline）死块率 0.0% 是干净基线
- **快照硬链接的边界**：`*.duckdb`/`*.wal`/`*.local`/`_state` 的 json·log/`.git` 小文件都是**就地改写**
  → 永不硬链接（共享 inode 会让旧快照跟着变）；parquet 事实层走 `.tmp`+`os.replace`（新 inode）可安全硬链接
- **DuckDB 1.5.5 里 `rows` 是保留字**：`count(*) rows` 报 Parser Error；被 try/except 包住时**静默失败**
  （2026-09-27 探针 213 个月全灭却只打印空结果）→ 别名用 `n_rows`，探针 except 分支必须打印错误
- **DuckLake（业务层 lake，2026-09-28 起）四大坑**：① catalog.db 必须 **WAL 模式**
  （否则读者共享锁阻塞写者提交，POC 写者 0 成功 5 错误实锤）；② **不支持 PRIMARY KEY/UNIQUE**
  （quality_events 去重改应用层 NOT EXISTS，ON CONFLICT 会报错且可能被 try/except 静默吞掉）；
  ③ 分区语法 `ALTER TABLE t SET PARTITIONED BY (month(trade_time))`（不是 PARTITIONED BY 子句）；
  ④ 连接模式固定 `内存库 → LOAD ducklake → LOAD sqlite → ATTACH … (DATA_PATH …) → USE`，
  扩展需手动装在 `~\.duckdb\extensions\v1.5.5\windows_amd64\`（直连 CDN 限速挂死）。全集见 已知陷阱.md
