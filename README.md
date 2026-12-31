# A-data

**由 AI agent 团队长期运营的量化研究与实盘系统** —— 从行情数据、策略回测到实盘执行与运维，全部在一套有约束、有证据、可审计的 AI agent 协作机制里长期运转。

[![CI](https://github.com/PRTSPro/dsh-MagicTransaction/actions/workflows/ci.yml/badge.svg)](https://github.com/PRTSPro/dsh-MagicTransaction/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/PRTSPro/dsh-MagicTransaction.svg)](LICENSE)

> 数据、报告与运行态不入 git；本仓库只保留可复核的代码、契约、文档、技能与离线测试。中文为主，English summary 见文末。

## 这是什么

一个把「数据层 → 策略 / 回测 → 实盘容器 → AI agent 工程层」串成闭环的个人量化投资系统：

- **数据层**：三层架构（原始层 `raw` → 事实层 Parquet → **10 个在役 DuckLake**）＋ 免费数据源适配 / 代理 / 校准 ＋ 日更机械编排 ＋ 质量门禁 / 备份。
- **策略 / 回测**：Python 策略文件（`apps/strategy`）＋ **Rust 策略 / 回测引擎**（`apps/strategy_rs`，`crates/sim_core` 共享口径层）＋ verdict 合格线 ＋ 交易复盘。
- **实盘容器**：`apps/live_crypto`（magic / tick / executor / manage_live / risk / 对账 / selfcheck）＋ Docker 容器化与调度 / 健康检查；成交、信号、持仓是事实，人工签认。
- **AI agent 工程层**：`AGENTS.md` 必驻层 ＋ `.agents/skills` **25 个渐进披露技能** ＋ **3 个岗位模式**（`staff` 助理 / `dev` 开发 / `prod` 生产）＋ 子代理 / Agent team 协作协议 ＋ **88 域门禁** ＋ 每日复盘 / 质检固化 prompt ＋ 缺陷单 / 陷阱台账 / 证据链。

## 为什么难

1. **正确性跨层**：同一策略在回测与实盘的撮合、费用、资金费、强平、定仓权益、stepSize 取整必须同口径；一个 4h 领先偏差、一个 1/3 取整差异就会改变路径（见下文「AI agent 如何参与」里的真实案例）。
2. **数据可复现与时点一致（PIT）**：三层数据、时点池、审计账本、复权 / 分红事件；「新数据可重建、已过期历史不可重建」的边界被诚实登记，不糊过去。
3. **agent 要长期自治**：跨会话记忆、角色权限边界（谁改系统、谁出投资结论、谁验收）、工具 / 技能路由、夜间自动化、失败可追溯——不是一次性 prompt。
4. **护栏不能自己松绑**：风控 / 门禁 / 判据的放宽必须由项目负责人拍板并留痕；开发与验收分离，证据可复核。

## 架构

```mermaid
flowchart TB
  subgraph DATA["数据层 (Data)"]
    R["原始层 raw/ (源字节)"]
    F["事实层 fact/ (Parquet)"]
    L["业务层: 10 个 DuckLake<br/>biz / fin / idx / pools / ind / crypto / ann / rep / fut / tradfi"]
    SRC["免费数据源适配 · 代理 · 校准 · 原始层缺口账本"]
    SRC --> R --> F --> L
  end

  subgraph BT["策略 / 回测 (Strategy & Backtest)"]
    ST["策略文件 + Python runner<br/>apps/strategy"]
    EN["Rust 引擎 apps/strategy_rs<br/>撮合 · 费率/滑点 · 保证金 · 强平 · 资金费"]
    CORE["crates/sim_core 口径层"]
    VER["verdict 合格线 / 复盘 / 9 件套产物"]
    ST --> EN --> VER
    CORE --- EN
    L --> EN
  end

  subgraph LIVE["实盘容器 (Live)"]
    LC["apps/live_crypto<br/>magic / tick / executor / manage_live"]
    RISK["风控 risk + 虚拟子账户<br/>g1 档 · 日亏/额度/仓位守门"]
    OPS["对账 reconcile · selfcheck · healthcheck · 容器编排"]
    LC <--> RISK
    LC --> OPS
  end

  subgraph AGENT["AI agent 层 (Harness & Governance)"]
    A1["AGENTS.md 必驻层 + 渐进披露"]
    A2[".agents/skills · 25 个技能"]
    A3["3 模式预设<br/>staff 助理 / dev 开发 / prod 生产"]
    A4["子代理 / Agent team 协作<br/>Call & Return · 写权隔离 · 不可嵌套"]
    A5["门禁 88 域 + 每日复盘/质检 prompt<br/>缺陷单 · 陷阱台账 · 证据链"]
  end

  F --> ST
  L --> LC
  VER --> LC
  A1 --> BT
  A2 --> DATA
  A2 --> BT
  A2 --> LIVE
  A3 --> A4
  A4 --> A5
  A5 -. 持久化/变更审计 .-> DATA
  A5 -. 回归/对拍/门禁 .-> BT
  A5 -. 护栏不变式 .-> LIVE
```

## 关键数字（本树重算，2026-12-31）

| 指标 | 数值 | 复算口径（可本地执行） |
|:--|--:|:--|
| 提交数 | **1,705** | `git rev-list --count HEAD` |
| 受版本控制文件 | **1,636** | `git ls-files \| wc -l` |
| Python | **674 文件 / 373,202 行** | `git ls-files '*.py'` + `wc -l` |
| Rust | **67 文件 / 85,672 行** | `git ls-files '*.rs'` + `wc -l` |
| Markdown | **256 文件 / 约 5.7 万行** | `git ls-files '*.md'` |
| 技能（Skills） | **25 个** | `.agents/skills/*/SKILL.md` |
| `.agents/docs` 正式文档 | **47 篇** | `.agents/docs/*.md` |
| 固化 Prompt | **4 个** | `.agents/prompts/*.md`（每日复盘 / 质检 / 运维等） |
| 门禁域 | **88 个** | `python scripts/v2/质检/门禁.py --dry-run --full` |
| Python 测试文件 | **183 个** | `test_*.py` / `*_test.py`（按文件名计） |
| Rust `#[test]` | **740 个**（51 个文件） | 对 `*.rs` 统计 `#[test]` / `#[tokio::test]` |
| 实盘离线回归 | **86 个测试文件全绿** | `python apps/live_crypto/tests/run_all.py` |
| 在役 DuckLake | **10 个** | 代码注册表 `scripts/v2/lakedb.py`（数据目录不入 git） |
| 版本控制内 apps | **11 个** | `git ls-files 'apps/*'`（`sim_train` 为独立本地仓、不入远端） |
| Rust workspace 成员 | **5 个** | `Cargo.toml`（md_tools / sim_train_rs / sim_core / strategy_rs / adata_log） |
| 三模式 | **3 个**（`staff`/`dev`/`prod`） | `apps/dsh_modes_preset/cordis.patch.yml` + `.agents/docs/投资系统总纲.md` §6 |

> 数据面 / 报告面不入 git：`ducklake*`、`raw/`、`fact/`、`报告/`、`工作区/` 被 `.gitignore` 排除。

## 必读路径

1. **[AGENTS.md](AGENTS.md)** — 必驻层入口：投资偏好、硬边界（不改生产台账 / 不自我放宽护栏）、从数据到实盘的技能 / 文档路由表。
2. **[.agents/docs/投资系统总纲.md](.agents/docs/投资系统总纲.md)** — 系统定义、七层链路与 §6 三模式设计（谁负责系统、谁出投资结论、谁验收）。
3. **[.agents/docs/实盘容器化.md](.agents/docs/实盘容器化.md)** — 实盘容器化、风控 / 对账 / 健康检查，以及真实事故与对齐修复档案。
4. **[.agents/skills/team-collab/SKILL.md](.agents/skills/team-collab/SKILL.md)** — AI agent 协作协议：Call & Return 生命周期、显式 `mode`、写权不重叠、不可嵌套建团、独立验收与缺陷单。
5. **[apps/strategy_rs/src/engine_crypto.rs](apps/strategy_rs/src/engine_crypto.rs)** — Rust 加密回测引擎（撮合 / 权重定仓 / stepSize / 费用 / 保证金 / 强平），「代码即口径」的主战场。

## 3 分钟演示（全部离线、无需数据 / key）

> 依赖：Python 3.12（`pandas` / `duckdb` 等仅完整套件需要）；下面命令只依赖仓内文件，其中第 1 条需 `requests`。若要看 Rust：`cargo test --release -p sim_core`（无需数据库）。

| 时间 | 命令 | 看什么 |
|:--|:--|:--|
| 0:00–0:30 | 打开本页 + [`AGENTS.md`](AGENTS.md) | 一屏定位；AGENTS.md 如何用几百行做「必驻层」，其余按需路由到 47 篇 docs + 25 skills |
| 0:30–1:15 | `python apps/research_lab/model_picker.py --self-test` | 纯函数判据 10/10 通过（`ADATA_LLM_BASE` 端点可达时追加真端点段共 14/14；不可达自动跳过，仍 rc=0） |
| 1:15–2:00 | `python apps/live_crypto/tests/test_w83_live_fixes.py` | 34 条断言：实盘 scaled 翻向、窗口对齐、部分成交、反手不吞单、确定性排序、g1 白名单豁免（每条都有「能变红的变异」） |
| 2:00–2:40 | `python scripts/v2/质检/门禁.py --dry-run --full` | 88 个门禁域、五档分类与按改动面分档 |
| 2:40–3:00 | `git log --oneline -20` + 看 `.agents/skills` / `.agents/prompts` 目录 | 真实的长期迭代轨迹；技能 / 固化 prompt / 每日复盘如何作为「机制」沉淀 |

> 说明：`test_w83_live_fixes.py` 需要 `pandas`、`pyarrow`、`duckdb`；只想零第三方依赖演示，改用 `python apps/live_crypto/tests/test_risk.py`（39/39，纯标准库）。

## AI agent 如何参与

> 这一节讲机制本身（可核对文件 / 提交），不是「AI 写代码」的口号。

### 三个岗位 = 三种被约束的 agent

- **`dev` 开发模式**（维护系统本体）：改引擎 / 脚本 / 文档 / 门禁 / 预设；必须带**能变红的回归**与**可证伪的对拍**，跑门禁后交付。
- **`prod` 生产模式**（投资全能员工）：出策略 / 回测 / 投顾 / 操作单 / 复盘；发现系统缺陷只能**绕行 + 出缺陷单**，不能顺手改系统。
- **`staff` 助理模式**（项目负责人的日常接口）：小事自办、大事派单与验收；能力面与 `prod` 对齐但装 / 卸插件工具保持禁用。

约束写在 `.agents/docs/投资系统总纲.md` §6 与 `apps/dsh_modes_preset/cordis.patch.yml`；岗位手册在 `.agents/skills/{dev,prod,staff}-mode/SKILL.md`。边界不靠口头约定，而靠预设装配 + 门禁（预设体检）校验。

### 协作：写权隔离 + 独立验收 + 「验收不转述」

- **explicit mode**：跨 agent 派单必须显式 `mode: dev|prod`（未知 id fail-closed），且**不能嵌套建团**；队友是新上下文，任务书必须自足。
- **写权不重叠**：并行任务前先列「谁写哪个文件」；系统本体只归 dev，prod 只写投资产出 / 台账；合并 / 制品重建 / 门禁由 dev 收口。
- **验收不转述**：自己改的东西自己不算验过；能拉独立队友就做只读验收，拉不到则把「已核 / 未验证 / 怎么验证」逐条写进交付。
- **交付模板**：改了什么 / 判据怎么红绿 / 哪些没验证怎么验证；附绝对路径、数字、sha、门禁输出。
- 机制细节与历史教训在 `.agents/skills/team-collab/SKILL.md` 与其 `references/`；缺陷单落在 `工作区\缺陷单\`（载体 `scripts/v2/缺陷单.py`，门禁「缺陷单域」判据 D1~D8）。

### 门禁：把「别搞坏」变成可执行判据

`scripts/v2/质检/门禁.py` 目前 **88 个域**（`--dry-run --full` 实测），按改动面分档（`--affect` / `--sec` / `--dev` / `--full --yes`）。覆盖示例：

- **数据契约**：layer 视图路径、原始层、加密 / 公告 / 研报 / 期货 / TradFi 质检、CLI 注册表与契约、跨盘一致性；
- **代码**：Rust 四环（check / test / clippy / fmt / 制品新鲜度）、策略层测试、策略契约、实盘测试（快档）、内存红线、孤儿进程；
- **文档 / 治理**：必驻层预算、文档守卫、陷阱台账、会话异常、缺陷单域、预设域、门禁可信度、判据自检。

门禁的判据来自真实事故：`.agents/docs/已知陷阱.md`（规则版陷阱台账，配 `陷阱台账.json`）与 `门禁域清单与演进.md` 记录了「为什么有这条红线」。

### 每日复盘与固化 prompt

- `.agents/prompts/` 下 4 个固化 prompt（每日复盘 / 每日质检 / 每日运维等），配合技能 `daily-review` 与 `.agents/docs/复盘日报.md`：每日自我审查、查缺陷、清空已批事项、改进机制（判据 / 门禁 / 技能 / 预设）。
- 每日收尾是硬交付：台账 `kind=approved` 当天清零（否则门禁「复盘域」判红）；夜间自走必须留 `[night-auth]` 痕迹与回滚命令；三类红线（放宽判据 / 改台账 / 真实下单）不自走。
- 这套「自我审查 → 改进判据 → 下一次自动判红」的循环，是项目持续演进而不腐烂的原因。

### 一个真实闭环（代码提交可查）

- **对齐审计 → 修复**：跨 live 实盘链路与 Rust 回测引擎做代码行为对齐审计，发现 F1~F14；项目负责人拍板后分头修：`engine_crypto.rs` 的定仓权益与 stepSize 取整（`b804763c`）、`apps/live_crypto` 的 scaled 翻向 / 窗口对齐 / 部分成交 / merge_trim / 排序（`05fdbdc3`），每项都补「能变红」的回归与门禁。
- **事故入档**：`实盘容器化.md` 附「W73 事故入档：实盘执行与策略行为一致性」等章节；错误不止修掉，还变成规则、判据和测试。
- 每一步都留报告与可复核证据（grep / 命令输出 / 数字）。

## English summary

**A-data** is a personal quantitative research and trading system operated by a small team of long-lived AI agents. It combines a three-tier market-data stack (raw → Parquet fact layer → 10 DuckLakes), a Rust backtest engine with a shared Rust/Python contract layer, a Dockerized testnet live-execution service with risk guards and reconciliation/self-checks, and an AI-agent governance layer: a must-read `AGENTS.md`, 25 progressively disclosed skills, three role presets (`staff` / `dev` / `prod`), a sub-agent/Agent-team collaboration protocol with non-overlapping write scopes and independent verification, **88 automated gate domains**, daily review/QA prompts, and an evidence-first delivery culture (every change ships with failing-then-passing regressions, verifiable numbers, and an explicit "what was not verified" section).

The hard part is semantic consistency across layers — a backtest and live runner must agree on sizing equity, step-size rounding, funding, margin, forced liquidation, and manage/trim state machines — plus keeping autonomous agents inside explicit permission and safety boundaries. The repository is not a prompt demo: it grew through 1,700+ real commits, incident post-mortems, a rule-based trap ledger, and a working audit-and-fix loop. It shows agent workflows with memory, tool/skill routing, role-scoped permissions, automated gates, and auditable evidence chains.

## 仓库约定

- **License**：MIT（见 [LICENSE](LICENSE)）。
- **不入 git**：运行态 / 数据 / 报告 / 工作区；`ducklake*`、`raw/`、`fact/`、`报告/`、`工作区/` 被 `.gitignore` 排除。
- **CI**：`.github/workflows/ci.yml`（Linux，无数据无 key）只跑 `compileall` + 纯函数单测 + 无依赖 Rust crate `sim_core` / `adata_log` 测试；需要 DuckLake / 凭据的测试不在 CI 中执行（本地 / 门禁环境跑）。
- **文档入口**：[`AGENTS.md`](AGENTS.md)（必驻层 + 路由表）· [`.agents/docs/`](.agents/docs/)（47 篇正式文档）· [`.agents/skills/`](.agents/skills/)（25 个技能）· [`apps/README.md`](apps/README.md)（应用清单）· [`docs/运维手册.md`](docs/运维手册.md)（原 README 正文：数据层 / 日更 / 运维细节）。
