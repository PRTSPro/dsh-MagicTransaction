# AGENTS.md — A-data 分钟库 AI 协作指引

> 本文件供 AI Agent 在本数据库上工作时使用。**动任何东西之前先读完本文件。**
> 数据与脚本概览 → 同级 `README.md`（人读版）。
> 可复用技能库 → `.agent\skills\free-source-data\SKILL.md`（免费数据源工程实战手册：接入配方/校准方法论/陷阱表；⚠️ 该根目录 DSH 不热加载，如需被识别要先迁至 `.agents\skills\`）

## 定位

A 股分钟级行情库：**后复权 1min（35.3 亿行 × 4304 交易日）、5/15/30min 物化
+ 60min/周K 视图**，活水至最新交易日；Parquet 落地 + DuckDB 视图入口。
本目录（`F:\A-data`）自包含：数据/脚本/元数据/文档。

> **v1 冻结层已于 2026-09-22 退役删除**（`parquet\1min` 62.3 GB / 5841 文件 / 3,529,767,283 行、
> `minute.duckdb`、`scripts\{拉取,聚合,校验,监控}`、建设期进度汇报与拉取状态；v1 派生目录 9/19 已删）。
> 全量备份 `E:\A-data_backup\v1_退役_20260922\`（校验记录见 `工作区\v1退役_20260922\`）。
> **现行系统只有 v2 一层**；下文路径与配方均为 v2，任何 v1 路径引用均已失效。

## 产品方向：TUI 化 + Agent 可驱动（2026-09-22 用户规划，长期主线）

> **愿景**：整个项目（含数据库部分）从「CLI + 脚本」演进为 **TUI 交互界面**；
> 这个 TUI 不只给人用，也能被 AI Agent 以 CLI/PTY 方式驱动 —— 人与 Agent 共用同一个界面层，
> 实现丝滑协作：人看得懂、Agent 解析得了、双方操作的是同一份状态。

### 三条硬性约定（新功能一律照此设计，验收必查）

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

### 技术栈（沿用既有分层，勿另起炉灶）

- 遵循「**Python 打样 → Rust 转正 → 两侧互验**」：TUI 原型可先用 Python 快速打样，
  定型后迁 Rust 单二进制（制品模式，日更运维不触发编译）
- **选型已定（2026-09-22 用户决策）**：先用 Python `textual` 把交互形态打样定形，定型后迁 Rust
  （`ratatui`，单二进制制品模式）；**机器接口（JSON 契约）先行冻结**，迁移时两侧互验
- 参照实现：`apps\sim_train\` v0.3.0 已按三条约定落地（人读表格 + `--json` schema=1 +
  TUI 面板 + 非 tty 降级）—— 迁 Rust 时以它为准绳
- **人读视图三形态（2026-09-22 用户确认，v0.4.0 落地框架）**：
  ① CLI 表格（单步/脚本化）② 终端控制台 `tui`（只追加、滚动安全）③ **本地 Web 控制台** `serve`
  （常驻共享操作台：浏览器窗口或 DSH 侧边栏内嵌浏览器，与 Agent 对话同屏）。
  三者 + `--json` 共用同一份会话状态与同一套命令语义（`console.dispatch`），界面层零业务逻辑；
  「使用者操作 → Agent 感知」由**操作台账** `data/journal.jsonl`（`sim_train journal --json`）承载。
- **交互态基础设施三件套（2026-09-22 用户要求先做，v0.5.0 落地；界面/功能深化须先设计）**：
  ① **一致性**：会话 `state.rev` 每次落盘 +1；`Session.save()` 做 **CAS**（盘上 rev ≠ 加载基线即
  拒写，报 `conflict`）；`locking.py` 跨进程文件锁串行化读/写瞬间；`.tmp`+`os.replace` 原子落盘；
  已删会话拒绝复活；CLI 写命令支持 `--if-rev`。—— **多端共写同一份状态的前提**。
  ② **安全**：Web `/api/*` 一律要令牌（`auth.py`：`X-Sim-Token` 头 / `Bearer` / `?token=`，
  `hmac.compare_digest`，失败递增延迟）；`serve --token` 打印、`--rotate-token` 轮换、`--no-auth` 关闭。
  ③ **感知（推）**：`sim_train watch --once --json --timeout 900 --actor user` ——
  Agent 把它挂成**后台任务**，使用者在 Web/控制台一操作即返回并唤醒 Agent（DSH 后台任务结束时会给
  Agent 完成通知，无需任何插件）；`--follow` 为持续流式（一行一条，只追加，滚动安全）。
  台账条目带 **`seq`（跨进程单调）** 与 `rev`，`journal --since-seq` 增量拉取。
  ⚠️ **实时性是会话级的，记忆是磁盘级的**：`watch` 挂在**本会话**的后台任务上 ——
  关掉 DSH / 重启电脑它就没了（网页服务也可能没在跑）。但**台账与游标在磁盘上**：
  `data\journal.jsonl`（带 seq）+ `data\cursor.agent.json`（记着我读到哪）。
  ✅ **开场协议（2026-09-22 修订：默认只回放，不自动开任何服务/后台任务）**：
  ① `sim_train watch --once --json --timeout 2 --actor user --cursor agent` ——
  立刻回放「你不在时使用者做了什么」（`backlog` 字段是积压条数，`waited_s≈0` 表示这是回放）；
  ② 先把结果告诉用户（他做了哪几件事），然后**停手**。
  ③ **不自动挂长监听**（2026-09-22 用户明确要求）：后台 `watch` 监听、`supervise.py`/`serve` 服务
  一律**只在用户主动要时才开** —— 输入 `/mtw`（起服务 + 挂 2 小时监听），
  或直接说「挂上监听」「起服务」；没点名就一个后台任务都不开、一个服务都不起。
- **一键入口 `/mtw`（2026-09-22 用户要求）**：用户输入 `/mtw` 后 Agent 一次做完 ——
  ① 确保服务在跑（`netstat -ano` 探活；没有就把 `supervise.py` 挂成 DSH **后台任务**，形态见下一条）
  ② 取令牌并把带令牌地址推进侧边栏 ③ 回放「你不在时的操作」④ 挂 2 小时实时监听（以 SKILL 步骤4 的 --timeout 7200 为准）。
  生效副本 `<项目根>/.agents/skills/mtw/SKILL.md`（DSH 热加载，改完即生效）；仓库副本
  `apps\sim_train\mtw.skill.md`（双生地要同步）。会话级监听的边界与开场协议见上一条。
- **服务运行形态（2026-09-22 用户定稿）：DSH 后台任务 + 监督器 `supervise.py`** ——
  `pwsh` 工具 `run_in_background` 挂 `supervise.py --port 8770`；监督器拉起 `serve` 子进程，
  **故意不自动重启**：服务一死它就退出 → 后台任务结束 → **Agent 收到完成通知**，
  退出码（`0x…` = 原生崩溃）连同存活时长落进 `data/crash.log`；端口被占时拒绝起第二个实例
  （`SO_REUSEADDR` 会让两个实例同时 LISTENING 同一端口 —— 2026-09-22 实测踩过）。
  ⚠️ 旧自愈链已按用户要求**退役删除**（2026-09-22）：计划任务 `sim_train_console_keeper` +
  `keeper.ps1`/`keeper_hidden.vbs`/`serve_hidden.vbs`/`keeper.py` 全部移除（任务已从系统里删掉，实测 `Test-Path`=False），
  `sim_train keeper` 子命令从 CLI 摘掉。代价要清楚：控制台现在**跟着 DSH 会话走**，
  DSH 关掉/重启后不自启，由 `/mtw` 重新拉起。保留的历史教训：① 整条链（含看门狗）一起消失时
  看门狗救不了自己；② `--daemon` 看门狗秒级重启会**掩盖崩溃**（60 秒粒度探针看不见；该开关与 `serve_daemon` 已于同日从 CLI 摘除）
  —— 这正是改用监督器的原因。⚠️ 崩溃根因仍未定：服务仍会原生崩溃
  （0xC0000005，主线程空闲在 select 时崩，疑似他线程写坏内存）。
- 归属：交互式界面仍归 `apps\`（Python 第四类职责）；长期重复运行的计算/写入仍归
  `scripts\md_tools\` 子命令 —— TUI 只是外壳，不新增计算资产

### 推进顺序（先易后难，每步三条约定全绿才算完成）

1. `apps\sim_train\`：输出可读性改造 → `--json` 契约 → 交易 TUI（K 线 / 持仓 / 下单 / 复盘面板）
   —— **v0.4.0 框架初版（CLI + 终端控制台 + Web 控制台 + 操作台账）；v0.5.0 补齐
   一致性 / 安全 / 感知三件套**；界面与功能深化**先设计再动手**；形态定型后再按同一 JSON
   契约迁 Rust；后续迭代见 sim_train README 路线图
2. 数据库侧：查询、巡检、日更的 TUI 面板（进度、健康、缺口），与 `_state\` 状态联动
3. 财务域：财报 / 公告浏览与指标核对面板
4. Agent 通道：以结构化 CLI 为主驱动上述界面；PTY 仅用于必须交互的场景

## 硬约束（违反会出错或损坏数据）

1. **查询一律 `read_only=True` 打开 duckdb**（业务库/指标库/财务库都一样）：
   `duckdb.connect(r'F:\A-data\minute_v2.duckdb', read_only=True)`
2. **glob 禁用 `*.parquet`**：写盘临时文件可能被匹配（IO Error 或读到半成品）。
   用 `?????????.parquet`，或 `*.parquet` + 过滤文件名含 `.tmp.` 的。
3. **禁止直接写事实层 `parquet_v2\` 目录**：写入必须走脚本（原子落盘 `.tmp` → `os.replace`）。
   自造写入绕过原子性，断电时会损坏数据。
4. **业务库读写互斥（双向）**：`build-biz` / `派生频率落地` 运行期间，其他进程连只读都打不开
   （报 `另一个程序正在使用此文件`）——质检与查询请避开写入窗口。**反向同样成立**：
   任何进程常驻只读连接（如 `apps\sim_train` Web 控制台 serve）会阻塞 `build-biz` /
   `build-ind` 的写入方，直到该进程退出（2026-09-22 踩过：全链路日更第 4~6 步被卡住）。
   日更写入窗口前先确认无只读持有者；被锁时**不杀他人进程**，记「未入库」，
   下次运行按待处理日集合 `P = D ∪ (事实层有 − import_log 缺)` 自愈补做。
5. **改完 v2 事实层 1min 数据必须重跑下游**：`build-biz`（复权入库）→ `派生频率落地`
   （5/15/30min+日K 物化、60min/周K 视图）→ `build-ind`（指标），不会自动更新。
6. **Python 解释器一律 `F:\A-data\.venv\Scripts\python.exe`**（自包含 duckdb/pyarrow/pandas/
   tushare/mootdx/tdxpy；系统 python 无这些包，本项目已无 D 盘依赖）。
7. **同一 token 的拉取任务永不并行**（tushare 财务链路互相限频，失败会成片出现，实测 1547 只）；
   拉取运行时禁止另开并发测速。

## 技术栈与分层约束（2026-09-19 定稿）

> **正式技术栈 = Rust；Python 只负责拉取、测试、临时。** 判据一句话：
> **这段逻辑要长期重复运行吗？** 是 → Rust（`scripts\md_tools\`）；
> 否 → Python（拉取 / 质检 / 工作区）。两侧结果必须可互验。

### 一、Rust —— 正式计算引擎（唯一正式计算资产）

- 位置：`scripts\md_tools\`，单二进制制品模式：编译一次反复运行，日更运维**永不触发编译**
- 职责：一切长期重复运行的计算与写入——复权入库（`build-biz`）、指标计算（`build-ind`），
  以及后续新增的派生/聚合/导出类正式计算
- 新计算需求一律以子命令形式加入，照抄 `build-biz` 模式
  （全量/日更/对账三模式 + import_log 幂等 + 事务原子落库）
- **开发工作流（2026-09-23 定稿；全文见 `工作区/Rust工作流_20260923/Rust开发工作流_20260923.md`）：单 profile 制 + 四环 + 三重防呆（实测 rustc 1.98.1）：
  ① 编辑环 `build.py check`（自动注入 --release，0.5~0.8 秒）；② 验证环 `build.py test --release`（~1.7 秒）；
  ③ lint 门 `build.py clippy --release`（~1.2 秒）+ 格式门 `build.py fmt -- --check`（存量未 rustfmt 化，首次全量 fmt 待拍板）；
  ④ 交付环 `build.py build --release`（增量 6.6 秒 / no-op 0.6 秒）。冷编（bundled DuckDB C++ 首次拉起）只发生一次；
  **dev profile 全面禁用**（debug/release 各存一份 C++，碰 dev = 10~30 分钟 + 7.4 GB）—— `build.py` 硬性拦截：
  强制注入 --release、拒绝 --profile dev、拒绝 cargo clean、CARGO_TARGET_DIR 锁定原位。
  `target/release` **永不清理**（5.4 GB；`target/debug` 为纯残渣可删）；bash 中 cargo 不在 PATH，构建一律走 `build.py` 包装。
- **Cargo workspace（2026-09-23 库根落地）**：`F:/A-data/Cargo.toml`（resolver=3，成员 `scripts/md_tools`，预留
  `apps/sim_train_rs` = sim_train 迁 Rust 落点）+ `F:/A-data/.cargo/config.toml` 兜底 target-dir；全项目共享
  一份 DuckDB C++ 缓存（新成员免二次冷编）。`Cargo.lock` 权威在库根（成员目录旧 lock 勿改）；新增成员两步 =
  建 crate（edition 2024）→ 加进根 members。冷编触发清单（动前先告知用户）：新增/升级依赖、改 features、升级 rustc、删 target/release，均 30 分钟级。

### 二、Python —— 拉取 / 测试 / 临时（越界即违例）

只允许四类：
1. **拉取**：tushare 仅有 Python SDK，落地拉取链路（`scripts\v2\落地\` 的 T1 日切片 / T3 因子）维持 Python
2. **测试与质检**：口径原型、正确性 oracle、`scripts\v2\质检\` 全套（验证属于测试范畴）
3. **临时探查**：工作区任务目录内的 `_` 前缀脚本，一次性，可整体清理
4. **应用**（2026-09-21 用户决策新增）：`apps\` 下的交互式工具——交易模拟训练
   `apps\sim_train\`（CLI + Python 库）；只读业务库/指标库，重计算走 DuckDB SQL，
   用户数据在各自 `data\`（不入 git）

- 禁止把 Python 计算逻辑固化为新正式资产：`scripts\` 下**不再新增** Python 正式计算脚本
- 存量例外：`派生频率落地.py` 等 SQL 编排脚本维持运行，**需要实质修改时优先迁移为 md_tools 子命令**

### 三、栈分层原则

1. **口径在 Python，实现在 Rust，验证在 Python**：公式先在 Python 打样并冻结数值口径
   （pandas / DuckDB SQL 均可），Rust 实现后与 oracle 比对（逐位或 ≤1e-9），一致才上线——
   「Python 打样 → Rust 转正 → 两侧互验」三步缺一不可
2. **制品模式**：编译频率 = 引擎改动频率，与数据规模、日更频率无关；
   性能优化先实测（同机对比）再动手，不凭感觉
3. **性能敏感路径禁用 Python 循环**：递归指标等 O(n) 全库扫描必须在 Rust 或 DuckDB SQL 内完成；
   Python 只做一次性、小数据、分钟级以内的活

## 关键路径

| 内容 | 路径 |
|:--|:--|
| 数据（v2 事实层） | `F:\A-data\parquet_v2\{1min\<月或日>,adj_factor\<年>,<财务表>\<年>}.parquet`（月分区 + 当月按日；财务九表 income/balancesheet/cashflow/fina_indicator/express/forecast/fina_audit/fina_mainbz/disclosure_date 按报告期年分区，约 311 万行）|
| 查询入口（v2 业务层） | `F:\A-data\minute_v2.duckdb`（表 `minute_1_adj` 后复权1min / `minute_5_adj`·`minute_15_adj`·`minute_30_adj`·`day_adj` 派生频率 / `import_log` / `stock_universe` / `factor_gap`；视图 `raw_1min`、`raw_adj_factor`、`week_adj` 周K、`minute_60_adj` 60min(30min 两桶合成) + 财务九表同名视图）|
| 指标库（v2） | `F:\A-data\indicators.duckdb`（表 `ind_day`/`ind_30min`（15/5/1min 按需构建）+ `ind_log`；由 `md_tools build-ind` 生成，时间列与业务库同名同义，指标列 MACD/KDJ/RSI/ATR）|
| 财务库（v2） | `F:\A-data\financial.duckdb`（`tsh_*`=tushare 九表冻结基线约 311 万行 / `src_gpcw`=通达信期文件列位原始层 c001.. / `dic_gpcw_item`=科目映射字典 / `v_gpcw_core`=核心科目视图 155 列(151 科目+4 key 列) / `v_ind_base`=指标基座(含同期对齐列) / `ind_calc`=自产派生指标表 39 个(roe/yoy/周转/单季等，公式注册 `dic_ind_formula`) / `ann_*`=公告事件(预告/快报/定期报告) / `ann_pdf_files`=公告 PDF 索引 / `fin_import_log`=导入记账；由 `scripts\v2\落地\财务免费源日更.py`+`财务指标工厂.py`+`财务公告流.py` 维护，代理 2026-09 到期后为财务主力库）|
| 公告 PDF | `F:\A-data\ann_pdf\<日期>\<id>.PDF`（巨潮公告原文归档，深度解析攻坚的源料层；索引在 financial.duckdb 的 `ann_pdf_files`）|
| 运行状态 | `F:\A-data\_state\`（`v2_health.json`=健康检查, `质检\`=质检与性能产物, `分钟\`=通道健康, `财务\`=财务链路状态与日志）|
| 元数据 | `F:\A-data\元数据\`（**交易日历**（日更脚本依赖）/ 全量标的_含退市 / **标的可用性 / 缺因子清单**；`_备份\`=改前备份）|
| 脚本（v2） | `F:\A-data\scripts\v2\{落地,元数据,质检}\`；Rust 引擎 `scripts\md_tools\`（`main.rs`=分发/build-biz/archive-month，`ind.rs`=指标域 build-ind/query-ind）|
| 应用 | `F:\A-data\apps\sim_train\`（交易模拟训练：CLI + 终端控制台 + **本地 Web 控制台** + Python 库；逐日/分钟回放、同行情重练、指标形态训练、尝试对比报表；交易约束（停牌/涨跌停封板不可成交，可 --ignore-* 关闭）；人读三形态 + `--json` 机器接口 + 操作台账（`seq`/`rev`）；**rev+CAS 一致性 / 令牌鉴权 / `watch` 推送感知**；只读业务库/指标库，会话数据在 `apps\sim_train\data\` 不入 git；⚠️ Web 控制台 serve 常驻持有两库只读连接，会阻塞 `build-biz`/`build-ind`，日更写入窗口需先停控制台）|
| 文档 | `F:\A-data\docs\`（`迁移_20260917\` 方案与调研；`质检\` 验收报告）|
| 工作区 | `F:\A-data\工作区\<任务名>_<YYYYMMDD>\`（临时脚本 / 过程文件 / 交付物，见下节）|

## 临时与过程文件存放约定

> 参照 `D:\CHESHI\工作区` 的既有惯例提炼。**凡在本库产生的临时脚本、中间数据、过程记录，
> 一律落到任务目录内，不得散落在库根、`parquet_v2\`、`scripts\`、`元数据\` 等正式目录下。**

### 一、目录规则：一任务一目录

```
F:\A-data\工作区\<任务名>_<YYYYMMDD>\
├── <主题>_<YYYYMMDD>.md            ← 正式交付物（报告 / 清单）
├── <主题>_<YYYYMMDD>.csv           ← 交付数据，与 md 成对产出
├── 01_<步骤名>.py                  ← 过程脚本，两位序号 = 执行顺序
├── 01_<步骤名>_结果.txt            ← 该脚本的输出，与脚本同名配对
├── 02_<步骤名>.py
├── 02_<步骤名>_结果.txt
├── _<中间数据>.json                ← 过程文件：`_` 前缀，可整体清理
└── 过程记录\                        ← 过程文件多时归拢（其内可再分 `中间数据\`）
```

- **任务名用中文**；需区分批次时加日期后缀：`分钟库体检_20260917`、`数据源探测_202607`
- 同一任务的**全部**产物都在其目录内 —— **目录即交付边界**
- 正式脚本（`scripts\` 下的运维脚本）不进工作区；工作区只放**一次性/探查性**代码
- **判据（写代码前先问自己）**：这段代码**需要第二次运行吗**？
  - 需要 → 正式资产 → `scripts\`（v2 用 `scripts\v2\<职能>\`；长期重复运行的计算用 Rust `scripts\md_tools\`）
  - 不需要（看完就完）→ 工作区任务目录
- **反例（2026-09-18 踩过）**：T1 日更脚本、T3 因子脚本、Rust 复权引擎最初写进
  `工作区\架构迁移_20260917\`。工作区目录名带日期 = 可归档可清理，
  **一旦清理，日更链路与复权引擎会一起消失**。已归置到 `scripts\v2\` 与 `scripts\md_tools\`

### 二、命名规则

| 类别 | 规则 | 示例 |
|:--|:--|:--|
| 过程脚本 | `NN_<中文动作>.py`，两位序号，序号即执行顺序 | `01_通道能力探测.py` |
| 脚本输出 | `<同序号>_<同步骤名>_结果.txt`，与脚本配对 | `01_通道能力探测_结果.txt` |
| 分支步骤 | 序号后追加小写字母 | `05b_收益归因.py` |
| 过程 / 中间文件 | **`_` 前缀**，标记「可清理、非交付」 | `_图表数据.json`、`_进度快照.txt` |
| 正式交付物 | 无前缀，**中文主题 + 日期**，csv / md 成对 | `A股T0ETF全清单_20260917.md` |
| 进度 / 汇报 | `<主题>_YYYYMMDD_HHMM.md`，天然可排序 | `拉取进度汇报_20260917_1133.md` |

**一句话判据**：文件名以 `_` 开头 = 过程文件；不带 `_` 且带日期 = 交付物。

### 三、存放边界

- ✅ 合格：任务目录内自由放置
- 📁 需归拢：同一任务的文件超过 ~30 个 → 按类分 `过程记录\`、`中间数据\` 子目录
- ❌ 禁止：在 `F:\A-data\` 根、`scripts\`、`元数据\`、`parquet_v2\`、`docs\` 下新增临时文件
- 🧹 收尾：任务完成后交付物留在任务目录；确认无用后 `_` 前缀文件可**整体删除**

### 四、反例（历史遗留，勿效仿）

- `D:\CHESHI\工作区\ETF轮动回测\`：121 个文件全平铺，`_` 与正式文件混杂，无子目录
- `复核.py / 复核2.py / 复核3.py`：用数字后缀迭代版本 → 应改用 `01_ / 02_` 序号
- 顶层散落 `.zip`、孤立 `.txt`：不属于任何任务却堆在容器根

## 数据规格速查

- 字段：`ts_code, trade_time, open, high, low, close, vol, amount`
- 价格 = **后复权**（原始价 × adj_factor；因子来自 tushare 基线，代理到期后由 xdxr 自算延续）
- 每日根数：1min=241、5min=48、15min=16、30min=8、60min=4（09:30~11:30 / 13:00~15:00）
- 派生频率时间戳 = K 线**桶结束**时刻（5min 首根 label=09:35 含 09:30 集合竞价根；
  60min=10:30/11:30/14:00/15:00）
- 北交所部分标的含 15:01~15:30 盘后固定价格分钟根，折入当日尾根；amount 为 NULL/负时归 0
- 分钟源：腾讯 m1（沪深；深度 800 根≈3.3 交易日，vol 手×100=股，无 amount 用 vol×close 估算，
  **不覆盖北交所**）
- 事实层形态：历史月 `1min\<YYYY-MM>\data.parquet`，当月按日 `<YYYY-MM-DD>.parquet`，
  次月首个交易日 `archive-month` 归档

## 高频任务配方

### 查询
```python
import duckdb
con = duckdb.connect(r'F:\A-data\minute_v2.duckdb', read_only=True)
con.execute("PRAGMA preserve_insertion_order=false")   # 大结果集必加
con.execute("SELECT * FROM minute_15_adj WHERE ts_code='600519.SH' ORDER BY trade_time").fetchdf()
```
- 单只/短窗口查业务层（快 2~34 倍）；大时间窗全市场扫描查事实层 `parquet_v2\1min\`
  （快 ~10 倍，按月/日分区天然剪枝）；指标现算用 ⑦ `query-ind`（不进库）

### v2 管线（parquet_v2 事实层 → minute_v2 业务层）

```bash
# v2 用自包含环境（含 duckdb / pyarrow / pandas / tushare，不依赖 D:\CHESHI\.venv）
set PY=F:\A-data\.venv\Scripts\python.exe

# ① 日更落地：拉当日 → 写 parquet_v2\1min\<月>\<日>.parquet（全市场单日一文件）
%PY% F:\A-data\scripts\v2\落地\日切片落地.py
%PY% F:\A-data\scripts\v2\落地\日切片落地.py --dry-run       # 只看缺哪些交易日

# ①b 分钟备用通道（主通道失效时的独立备用源，统一接口 fetch_m1_any 主备依次尝试）
#     %PY% F:\A-data\scripts\v2\落地\分钟备用通道.py <ts_code> <日期8>   # 手动自测（tencent/east 双源，有限速勿并发）
# ② 复权因子：按日增量（1 请求拉全市场当日，合并进年文件；原子写）
%PY% F:\A-data\scripts\v2\落地\复权因子落地.py --日期 20260918
%PY% F:\A-data\scripts\v2\落地\复权因子落地.py --补漏          # 只拉因子表里缺的标的

# ③ 复权入库（业务层，Rust 引擎；import_log 幂等，重复跑自动跳过）
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918 --force  # 重拉已入库日的重导(先删该日旧数据)
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --full   # 全量 32 分钟，逐月提交可续跑
#    改了 Rust 源码后：%PY% F:\A-data\scripts\md_tools\build.py build --release（增量实测 ~11 秒）

# ③b 派生频率（5/15/30min + 日K 物化表 + week_adj 周K视图 + minute_60_adj 60min视图；无参数=对账自动补缺，幂等可续跑）
%PY% F:\A-data\scripts\v2\落地\派生频率落地.py            # 日更秒级；首跑全量约 20~40 分钟
%PY% F:\A-data\scripts\v2\落地\派生频率落地.py --date 20260918 --force   # 单日重算(修复用)

# ③c 月归档（M2：日切片 → 月文件；先写月文件、校验行数/量/区间、再删日文件）
F:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609 --dry-run
F:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609
#    次月首个交易日执行一次（当月被拒：日更仍在写）；例：2026-10 首个交易日归档 2026-09

# ⑥ 指标计算（Rust 引擎 build-ind；MACD(12,26,9)/KDJ(9,3,3)/RSI(6,12,24)/ATR(14)，幂等）
md_tools.exe build-ind --freq day --date 20260919         # 日更（秒级，900 根预热接力）
md_tools.exe build-ind --freq 30min --date 20260919       # 30min 同；day/30min 已建，15/5/1min 按需
md_tools.exe build-ind --freq day --full                  # 全量（day ~45 秒 / 30min ~9 分钟）
#    参数：--freq day|30min|15min|5min|1min、--full/--date/--start+--end、--codes、
#          --warmup(默认900)、--force、--dry-run、--out、--biz
#    口径 oracle 互验：工作区\指标库_20260919\01_指标互验.py（实测最差相对差 ~5e-14）

# ⑦ 指标现算查询（query-ind；不进指标库、不记账，任意频率/标的集/区间）
md_tools.exe query-ind --freq 1min --codes 601138.SH --date 20260803              # 直接打印 CSV
md_tools.exe query-ind --freq 5min --codes A,B --start 20260101 --end 20260918 --out r.parquet
md_tools.exe query-ind --freq day --start 20240101 --end 20260918 --out r.duckdb  # 落库可查
#    输出按扩展名：无 --out=stdout；.csv/.parquet/.duckdb；区间值由 900 根预热接力，与全量差 ≤1e-9
#    单只短窗毫秒级；全市场 1min 长区间可达数亿行，务必 --out 落盘

# ④ 质检与健康检查（改完数据必跑）
%PY% F:\A-data\scripts\v2\质检\run_all.py      # T1~T6 全套，约 80 秒
%PY% F:\A-data\scripts\v2\质检\健康检查.py      # 3 秒；状态写 _state\v2_health.json
%PY% F:\A-data\scripts\v2\质检\性能验收.py      # 业务层 vs 事实层 × 6 类查询矩阵

# ⑤ 元数据变更后同步到业务库（stock_universe / factor_gap）
%PY% F:\A-data\scripts\v2\元数据\同步元数据表.py
#     上游（变更元数据时先跑）：%PY% F:\A-data\scripts\v2\元数据\元数据清洗.py —— 备份元数据→生成 标的可用性.csv/缺因子清单.csv→写 stock_universe/factor_gap（事实层口径）

# ⑧ 财务数据九表（tushare 代理链路；代理 2026-09 月租到期后停更，数据已冻结为 financial.duckdb 的 tsh_* 基线）
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --增量     # 日更：vip 按报告期拉当期+上期全市场，约 5~15 分钟（幂等）
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --force   # 月度滚动全量（约9小时）：九表逐只全历史，兜底远期更正/audit/mainbz
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --补漏    # 只重拉各表 failed 标的（全历史）
#    vip 实测（工作区 06/07/08 探针）：六表 *_vip(period=) 在代理网关放行，9000 行/页需 offset 翻页；
#    四大报表无标的普通查询被拒（必填参数,标的）；fina_indicator_vip 不带 update_flag——
#    去重键必须含 uf+ann 双层身份（同日双版本靠 uf 区分、vip 缺 uf 行让位给富行），
#    见脚本 KEYS 注释与 dedupe_versions（2026-09-19 踩过 -4,908 与 -151,655 两次折叠，已恢复至 50.8 万）

# ⑨ 财务免费源日更（通达信 gpcw 期文件 → financial.duckdb；代理到期后的财务主力链路，免费 TCP 7709 不限频）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py          # 日更：1 次 TCP 拿全清单 hash，只导有变化的期文件（含老期更正）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py --回填   # 全量回填 120 期（实测可用期数，1990~最新，幂等，断点续跑）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py --重建视图  # 按 dic_gpcw_item 重建 v_gpcw_core
%PY% F:\A-data\scripts\v2\落地\财务指标工厂.py            # gpcw 三大报表 → ind_calc 派生指标表（39 指标，秒级，公式注册在 dic_ind_formula）
%PY% F:\A-data\scripts\v2\落地\财务公告流.py             # 巨潮公告事件日更（业绩预告/快报/定期报告 → ann_*；验证门 94% 命中基线）
%PY% F:\A-data\scripts\v2\落地\公告PDF归档.py            # 公告原文 PDF 归档 → ann_pdf\（限速 1.5s/个，深度解析源料层）
%PY% F:\A-data\scripts\v2\落地\公告PDF归档.py --清理 --止 20260630   # 季度更替时清理上季 PDF（索引永久保留）

# ⑩ 分钟数据免费增量 + 全链路日更（沪深在市；北交所与 amount 为已知缺口，见开发计划表第五章）
#    ⚠️ 本机计划任务中未挂此自动化（2026-09-21 核验 370 个任务无一指向）；当前靠人工按序执行
#    日更顺序（八步串行）：分钟腾讯日更 → 通道巡检 → 因子(tushare --日期,代理到期降级 xdxr 延续)
#    → build-biz --date → 派生频率落地(对账) → build-ind day/30min → 财务域四步 → 财务质检
#    ⚠️ 复权因子落地.py 参数是「--日期」（传成 --date 不识别会误触全量逐只拉取，踩过）
%PY% F:\A-data\scripts\v2\落地\分钟腾讯日更.py       # 腾讯 m1 日更：缺失日自动回补（800 根≈3.3 日深度，幂等）
%PY% F:\A-data\scripts\v2\落地\分钟腾讯日更.py --验证 20260916   # 重拉指定日与已入库切片逐值比对
%PY% F:\A-data\scripts\v2\落地\复权因子xdxr.py --校准  # 因子公式校准（vs tushare 基线 96.6%@1e-3，分红源差 3.4% 已知）
%PY% F:\A-data\scripts\v2\落地\复权因子xdxr.py             # 延续模式：基线末值起累乘新除权事件（接缝连续由构造保证）
%PY% F:\A-data\scripts\v2\质检\通道巡检.py           # 四通道探活（腾讯/东财/tdx bars/xdxr）→ _state\分钟\通道健康.json
#    ⚠️ 腾讯请求必须 trust_env=False；深度 800 根容忍漏拉 3 天；vol 手×100=股；无 amount(估算 vol×close)
#    ⚠️ 腾讯源语义：低流动性股省略部分零成交占位分钟（<241 根/日属正常，非缺口）；北交所 343 只不覆盖（已知缺口）
#    ⚠️ xdxr 公式 96.6% 命中（分红数值源差），自动延续被校准门拒绝，10 月起作降级源用前先复核
#    ⚠️ 巨潮混有港股 5 位码须过滤；北交所 920 段须先于 9 开头 SH 判断
#    ⚠️ PDF 按季滚动存储（当季解析用，下季清理；索引永久，扩容后再议批量存储）
#    📋 文本解析系统的开发计划表：docs\开发计划_文本解析与财务系统.md（P0=预告/快报数值解析）
#    原始层按列位存储（c001..），期文件新增列自动扩表；映射错位改字典后重建视图，永不用重下
#    ⚠️ columns.py[0]='report_date'，c001=CN[1]（建字典时偏移一位会全表错行，踩过）；
#    ⚠️ 个别列名错位（"营业利润"列实测装的是单季值），字典 verified=false 的列禁用，用前先锚点校验
#    指标口径（校准实证）：比率类存百分数、周转/每股类存原值；roe=2×归母净利/(期末+期初权益)×100；
#    adminexp_of_gr=(管理+研发)/营收；yoy 必须按去年同期对齐（不能 lag 错位）
```

- ⚠️ **同一 token 的拉取任务永不并行**（互相限频，失败会成片出现，实测 1547 只）
- 派生频率口径：后复权、时间戳=**桶结束时刻**（5min 首根 label=09:35 含集合竞价根；
  尾根 15:00 含北交所盘后折入），与 v1 聚合线及 tushare 原生多分钟线一致。
  日更顺序 `build-biz` → `派生频率落地` → `build-ind`，漏跑派生会被 T5/健康检查告警
- 指标口径：ewm 严格对齐 **pandas 默认（adjust=False + ignore_na=False）**——含 NaN 间隙时
  old_wt 每根衰减、有效根归一化混合（详见 `md_tools` build-ind 注释与互验脚本）；
  增量以 900 根预热接力，与全量重算差 ≤1e-9（实测 ~5e-14）
- ⚠️ **业务库读写互斥（双向）**：`build-biz` 运行期间，其他进程连只读都打不开（报 `另一个程序正在使用此文件`）；
  反之，`apps\sim_train` Web 控制台（serve）这类常驻只读连接也会把 `build-biz`/`build-ind` 写入方
  挡在门外（2026-09-22 踩过，日更第 4~6 步被卡）——写入前先确认控制台已停；
  被锁时不杀他人进程，记为未入库，靠日更链路第 1.5 步的待处理日集合自愈补做
- ⚠️ v2 业务的性能取舍：**单只/短窗口查业务层**（快 2~34 倍）；
  **大时间窗全市场扫描查事实层**（快 10 倍，按月/日分区天然剪枝）

## 已知陷阱（历史踩过，勿重蹈）

- **cargo 碰 dev profile = DuckDB C++ 冷编黑洞**（2026-09-23 踩过）：`cargo check/build/test/clippy` 不带
  `--release` 即 dev → `target/debug/build/libduckdb-sys-*` 另编一份 C++（10~30 分钟 + 7.4 GB/份；当日一次
  超时任务留 12.82 GB 双份残渣已删）。`build.py` 已硬性防呆（强制 --release / 拒 --profile dev / 拒 cargo clean /
  锁 CARGO_TARGET_DIR）。伴生坑：① 本机 cargo **联网坏**（`cargo search` 37ms 秒败，`SEC_E_NO_CREDENTIALS (0x8009030e)`）——
  本地构建不受影响，**新增依赖**（ratatui 等）须先攻坚网络（--offline 优先 / path 依赖绕道）；② 沙箱首装 rustup 组件会留
  **0 字节** `.cargo/bin/cargo-{clippy,fmt,miri}.exe` 代理 → cargo 报 193「不是有效的 Win32 应用程序」→ 修复 =
  重建为 rustup.exe 硬链接；**cargo 找子命令先 CARGO_HOME/bin 后 PATH**，PATH 注入救不了坏代理；③ DSH 沙箱提权参数
  只对「刚被拒的同一条命令」的重试生效（enforcement: partial 时子操作 Access denied 但命令 exit 0 —— 看子错误）。
- 断电/重启归因看事件日志：`ID=1074`+`TrustedInstaller`=更新重启；
  `ID=41` 且 `BugcheckCode=0`+`PowerButtonTimestamp=0`=纯硬断电（查 UPS/供电）
- 本机 PowerShell 不回传 stdout → `| Out-File` 落盘再读；判进程存活用 PowerShell `Get-Process`
  （bash 的 `tasklist` 恒返回空）
- **Agent 产物只写工作区内**（2026-09-22 用户指出后确立）：默认一切脚本/中间文件落在任务目录；
  确需写到工作区外时（插件配置 ~/.dsh/settings.yaml、Windows 计划任务）**必须在回复里明确列出**。
  ⚠️ **禁止写 <项目根>/.dsh/**：该目录在本环境对 Agent 进程返回 WinError 5（拒绝访问，连 Python/icacls
  都读不了）→ 造成过一次事故：技能放进去后 /mtw 失效、git 无法读取该路径、分支错乱（强推才修好）。
  ✅ 项目级技能的正确位置是 **<项目根>/.agents/skills/<名>/SKILL.md**（DSH 的另一个项目级根，读写正常）。
  另：F: 为 exFAT → DSH 的 write/edit 原子写会失败，须先在 %TEMP% 暂存再拷入（用完即删）。
- **workspace-write 沙箱下 CIM/schtasks 被拒，且是静默的**（2026-09-22 实测）：
  Get-CimInstance / Invoke-CimMethod / Get-NetTCPConnection / schtasks 一律 exit=1、
  **stdout/stderr 全空**、连 `sandbox.denied` 都写 false —— 静默失败会把「服务在跑」误判成
  「未监听」，**自己的工具也会骗自己**：`sim_train keeper status`（该子命令已在 2026-09-22 摘除）曾报「任务未安装」，而任务 XML
  就在 `C:\Windows\System32\Tasks\` 下（实测 **文件层读取不受限**）。
  ✅ **替代通道（每条实测过）**：① 端口→PID 用 `netstat -ano | Select-String ':8770.*LISTENING'`
  （实测可用，被拦的只是 `Get-NetTCPConnection` 这个 cmdlet）；② 端口活性用 socket 直连
  （`tests\soak_probe.py` → `data/soak.log`）；③ 判文件/任务是否存在用 `Test-Path`/`Get-Content`。
  ✅ 服务由 **pwsh 后台任务** 拉起（沙箱内唯一能跨轮次存活的通道）+ `supervise.py` 监督器。
- **F 盘为 exFAT（不支持硬链接）**（2026-09-22 踩过）→ DSH 的 `write`/`edit` 工具原子写
  在 `F:\A-data` 下**一律失败**（报 `EISDIR ... link`）；改法：先写系统临时目录（%TEMP%，C 盘 NTFS）
  再用 `Copy-Item` 落盘，或直接用 Python 写。
- **本机终端不适合「全屏重绘」型 TUI**（2026-09-22 实测，用户反馈「滚动后花屏」）→
  DSH 侧边栏终端 = xterm.js + 转录回放；textual 全屏模式**不启用备用屏**（包内无 ?1049h），
  靠绝对光标定位在普通缓冲区原地重绘，每一帧都进滚动区 → 上下滚动露出半截帧；
  且 textual 的 inline 模式在 Windows 被硬禁用（`app.py: elif inline and not WINDOWS`）。
  ✅ 本项目的交互界面一律**只追加、不重绘**（`apps\sim_train\console.py`：每条命令打印完整面板块），
  全屏版只作 `tui --full` 备选。判据：**不做屏幕级重绘** —— 控制台模式每条命令只追加新内容
  （实测 3 条命令共 8 次绝对定位，且全部来自 ConPTY 的输入行处理）；
  全屏模式同场景 27 次，且写的是「屏幕帧」而非日志（倍率不是重点，形态才是）。
- **DSH 侧边栏内嵌浏览器默认封禁本机地址**（2026-09-22 踩过）→ 插件 `browserAllowedLoopback`
  白名单默认为空（防护设计：免被浏览页面探测本机服务），报「已阻止：不允许在浏览器中访问本机或内部地址」。
  ✅ 设置 → 侧边卡片 → 浏览器卡片 →「允许访问的本机地址」填 `127.0.0.1:<port>`（逗号分隔多个）；
  或写 `~/.dsh/settings.yaml` 的 `dsh-better-sidebar.browserAllowedLoopback`（可能需重载生效）。
  沙箱仍生效（不透明源 iframe）→ 本机页面**必须带 CORS 头**才通。
- **侧边栏 URL 推送会丢 URL（插件缺陷，2026-09-22 实测）**：`sidebar_open` 传 URL 时，标签页能建出来但**地址栏空白**（手动粘贴同一 URL 就能显示 → 说明 URL 本身没问题）。插件源码自证：`src/client/service.ts:214-222` 注释 ——「the id safety net focuses the existing tab and **the new URL is not applied**」。已知两次尝试均无效：① 把白名单补全（含 localhost）；② 给推送加唯一 id（`browser:agent:<id>`，改 `lib/client.js`，备份 `client.js.bak-mtw`）。✅ 可用替代：`apps\sim_train\float_console.ps1`（Edge 应用窗口模式浮窗，无地址栏无标签页，`-Topmost` 可置顶）——`/mtw` 已改为「推侧边栏 + 同时开浮窗」双保险。根治方向：已提上游 issue #745（https://github.com/omdsh-dev/DSH-better-sidebar/issues/745，含行级根因 service.ts:892-935 + 3 个候选修法）。根因：native 分支用 kind=browser 作页面身份且 revealIfOpened=false → 首次建页后每次 open 都是 focus，新 params.url 被丢弃。待上游选定修法后可提 PR。
  ✅ **2026-09-22 实测确认**：白名单按 `host:port` **精确匹配** —— 配了 `127.0.0.1:8770` 就能开，`localhost:8770` 仍被拦（要另配，已补）。客户端白名单在**页面加载时**读入：改完配置需用户 **F5 重载**才生效，否则标签页开成**空白**（`BrowserView.tsx:127` → `normalizeBrowserUrl(..., prefs.browserAllowedLoopback)`，白名单空/不匹配 → 本机 URL 判 blocked → 空白且地址栏不报错）。
- **Agent 终端落点（2026-09-22 晚，用户已改造插件）**：`terminal_create` 支持 `target: "right"`，
  Agent 现在可以把终端开在**右侧栏**（实测 `terminal_list` 回报 target=right、命令正常执行）——
  不再只能落「底部工作台」。⚠️ 仍要注意：① 每会话 pty 上限 3（UI + Agent 共用同一个池），开新终端前先 `terminal_close` 不用的；
  ② 常驻服务依然不能跑在终端里（关标签即终止），服务仍走 pwsh 后台任务 + supervise.py（见「常驻服务不能跑在 Agent 终端里」条）。
- **终端每会话上限 3（UI + Agent 共用同一个 pty 池）**（2026-09-22 查证）→ `PtyManager` 按 sessionId
  统计**全部** pty，`>= maxPerSession`（默认 3）直接抛 `terminal limit reached (3) for this session`；
  而侧卡片「+」菜单的可用性只数 UI 终端（`uiTerminalCount` 显式排除 agent tab）——
  **菜单显示可用 ≠ 真能开**。
  ✅ 开新终端前先 `terminal_close` 不用的；同一会话内「我的终端 + 用户 UI 终端」合计 ≤ 3。
  ✅ 能不进 pty 的活就别进：单次命令用 `pwsh` 工具，只有需要**常驻交互**时才用终端。
- **常驻服务不能跑在 Agent 终端里**（2026-09-22 踩过）→ DSH 侧边栏终端一关，跑在其中的服务
  （如 `sim_train serve`）随 pty 一起终止，浏览器侧表现为「服务未响应」。
  ✅ **`Start-Process` 也不够**（2026-09-22 二次踩过）：pwsh 工具返回时会回收整条进程树，
  用 `Start-Process` 起的子进程**在调用结束的那一刻就被杀**（表现为：同一命令内探测正常，
  下一次工具调用就端口没了）。
  ✅ **定稿（2026-09-22）：服务挂成 `pwsh` 后台任务**（`run_in_background`），由
  `apps\sim_train\supervise.py` 拉起 `serve` 子进程——服务死了监督器就退出，
  任务结束**通知 Agent**，退出码记进 `data\crash.log`。
  ⚠️ 旧写法「WMI 创建独立进程」在 workspace-write 下**不可用**（`Invoke-CimMethod` 被静默拒绝），
  keeper 计划任务链一并退役，故不再依赖它。
  停止按端口找 PID：`netstat -ano | Select-String ':8770'`（`Get-NetTCPConnection` 静默返回空）。
- **Web 控制台 API 要令牌（v0.5.0 起）**（2026-09-22）→ 裸调 `http://127.0.0.1:8770/api/…` 一律 401。
  取令牌：`sim_train serve --token`；带令牌打开页面：地址后拼 `?token=<令牌>`
  （`sidebar_open` 直接把带令牌的地址推给用户，省得他自己填）；令牌文件
  `apps\sim_train\data\web_token.txt`，轮换用 `serve --rotate-token`。
- **要「被使用者的操作唤醒」就挂 watch 后台任务，别轮询**（2026-09-22，v0.5.0）→
  `sim_train watch --once --json --timeout 900 --actor user` 挂成后台任务：
  使用者在 Web / 控制台一动，任务立即结束并触发完成通知（这正是后台任务通知的用法）；
  轮询 `journal` 又慢又会漏。注意带 `--actor user`，否则自己的 CLI 操作会把自己唤醒。
- **ConPTY 会用 `ESC[K`/`ESC[nX`/`ESC[nC` 替我省略空格**（2026-09-22 踩过）→ 从终端转录回读时
  这些「行内优化」被去掉后，表格对齐看起来会错位（如 `收益+0.00%`），**但那只是回读假象**；
  校验对齐要在非 tty 下抓原始输出（本仓库 `smoke_test.py` 的渲染断言即如此）。
- **判缺口必须带成交量**：停牌股返回**零成交占位 K 线**（vol=0，价格列可能仍有值）——
  只看「某日有没有记录」会把停牌当缺口。✅ 判据：**上限之后是否存在 `vol > 0` 的交易日**。
- **「有记录」≠「数据完整」**：2026-09-11 曾有 13 只标的整日 `close=NULL`（241 根空壳）并传染
  派生频率——上限扫描查不出来。✅ 必须查 parquet 的 `null_count`（整列全 null 时 `statistics`
  可能为 None，会漏检）。v2 现存 3,133 个 NULL 价占位（源固有）已计入 T2 对账等式。
- **tushare 限频窗口是分钟级**（v2 迁移期，2026-09-18）→ 重试退避 1~3s 全部落回
  同一个耗尽的窗口，3 次重试全灭记 FAIL（首轮 1547 只、重拉 307 只）。
  ✅ 修法：全局限速（令牌桶）+ 撞"您请求速度过快"退避 30~45s；已修入
  `scripts\v2\落地\复权因子落地.py`。同 token 的多个拉取任务并行会互相限频，**永不并行**。
- **判"源端无数据"必须在无竞争环境下验证**（同日）→ 限频墙上的失败与
  "真没数据"症状难分；000787/000805/301686 三只此前反复 FAIL，
  无竞争下干净返回空 → 确认源端无因子。
- **tushare 财务接口"默认不显示"字段必须显式传 fields**（2026-09-19）→
  income/balancesheet/financial_indicator/express 默认仅返回 85/137/99/15 列
  （文档全量 91/157/168/32，缺的含 q_roe/roe_avg/roic_yearly 等常用指标），
  不传 fields 静默缺列；全字段清单内置在 `财务数据落地.py` 的 FIELDS
- **重拉「已入库」的日切片不会自动进业务层**（2026-09-21 实锤）→ 腾讯补拉救回 9/17 的
  65 只失败码（事实层 +15,664 行），但 `build-biz` 见 `import_log` 已记账直接跳过，
  业务层静默落后一天。✅ 修复配方：`build-biz --date YYYYMMDD --force`（先删该日旧数据重导）
  → `派生频率落地 --date YYYYMMDD --force` → `build-ind --start … --end … --force`；
  日常自检用 `质检\缺口归因.py`（差额是否对平）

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
