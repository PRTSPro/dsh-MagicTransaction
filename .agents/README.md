# .agents — 本工作区的 AI 技能库与常驻文档

存放可复用的 SKILL 文件（结构化 Markdown + 内嵌实测代码）与渐进披露文档，供 AI 编程助手在
工作区内自动识别并激活。每条配方均来自 2026-09 实战蒸馏，附带验证门与陷阱清单。

## 技能清单（统一结构：`SKILL.md` = 铁律 + 任务路由，细节在各自 `references\`）

共 25 个技能（2026-11-18 实测；判据 = `.agents\skills\` 目录数，与 `技能体检.py` 同源）。

| 技能 | 入口 | 用途 |
|:--|:--|:--|
| data-cli | [skills/data-cli/SKILL.md](skills/data-cli/SKILL.md) | 数据层：日更十步、12 顶层子命令（build-biz/build-ind/query-ind/archive-month/status/crypto/rep/kb/lake-maintain/alpha/backup + mirror(退役)）、status 判读、查询与质检、整仓快照备份 |
| strategy-dev | [skills/strategy-dev/SKILL.md](skills/strategy-dev/SKILL.md) | 策略文件本身：CONFIG/REQUIRES 契约、信号形态、manage、loop 研发循环、参数规范（params_override） |
| backtest-cli | [skills/backtest-cli/SKILL.md](skills/backtest-cli/SKILL.md) | 回测规范：`bars="lake"` **双视图**数据源（后复权信号＋原始价撮合）、**除权除息会计层**（xdxr）、复现五件套、重放对拍、9 件套产物、研究统计（study）；kline 冻结库与快照均已退役 |
| pool-cli | [skills/pool-cli/SKILL.md](skills/pool-cli/SKILL.md) | 股票池（`ducklake_pools`，2026-09-29 由 pools.duckdb 迁入）：12 子命令、区间制语义、pit 真伪判定、csi800/预增池刷新 |
| crypto-cli | [skills/crypto-cli/SKILL.md](skills/crypto-cli/SKILL.md) | 加密域（`ducklake_crypto_v2`，2026-10-02 新增、**2026-10-28 P4 切库**，`lakedb.LAKES` 第 6 条 · **在役 9 个 lake** 之一）：UTC 口径与三条硬边界、日更 ⑥b、资金费三选一、回测目标方向协议（含 `reduce_only`）、加密质检与运维 |
| free-source-data | [skills/free-source-data/SKILL.md](skills/free-source-data/SKILL.md) | A 股免费数据源工程：通达信/腾讯/巨潮/csindex 接入配方、按值锚定、验证门、幂等日更、单位陷阱表 |
| mtw | [skills/mtw/SKILL.md](skills/mtw/SKILL.md) | `/mtw`：打开交易模拟器 Web 控制台 + 挂实时监听（仓库副本 `apps/sim_train/mtw.skill.md`，改完两边同步） |
| doc-sync | [skills/doc-sync/SKILL.md](skills/doc-sync/SKILL.md) | 文档同步：事实基线探针 + 台账新鲜度自检（`--fresh`）→ 过期类型清单处置（改/补/标史/登记待修）→ 终检核验与提交 |
| deep-review | [skills/deep-review/SKILL.md](skills/deep-review/SKILL.md) | 全项目深度审查：分批编排（**并发 ≤4**）+ **结论强制落盘** + 分档对抗式证伪 + 分级 + 预算与收敛 DoD + 修复批次纪律 |
| backup-cli | [skills/backup-cli/SKILL.md](skills/backup-cli/SKILL.md) | 整仓快照备份与灾备：snapshot/list/prune/verify/**restore**/anchor/auto/hook 八子命令、保留策略与空间守卫、恢复与演练 |
| investment-desk | [skills/investment-desk/SKILL.md](skills/investment-desk/SKILL.md) | 投研台：知识库（`E:\投资知识库`，`md_tools kb stats/search/advise/log/review`）＋下单前建议闭环（底线集裁决、**基率默认关闭**、DEC-4 未签字只有引用权、DEC-10 来源四分类、DEC-11 解析回显）；门禁「知识库域」 |
| alpha-cli | [skills/alpha-cli/SKILL.md](skills/alpha-cli/SKILL.md) | 因子(alpha)研究系统（`md_tools alpha` + alpha_ops/panel/bench）：加因子/算因子/对拍/IC·IR·分层·严格门/扩库；行情与日更走 data-cli，策略与回测走 strategy-dev/backtest-cli |
| live-cli | [skills/live-cli/SKILL.md](skills/live-cli/SKILL.md) | 实盘信号台（`apps\live`，独立本地仓）：出操作单/回填成交/持仓台账/盘中快照/尾盘预演/T+1 复盘/doctor 自检；信号=建议、不自动下单 |
| ann-cli | [skills/ann-cli/SKILL.md](skills/ann-cli/SKILL.md) | 公告域（`ducklake_ann`）：全量公告检索/markdown 正文（ann_md）/日更 ⑧c·⑧d/fin 投影契约/翻页与日期陷阱 |
| rep-cli | [skills/rep-cli/SKILL.md](skills/rep-cli/SKILL.md) | 研报域（`ducklake_rep`，2026-10-12 新增）：全市场研报拉取/PDF→markdown 存档/派生汇总/日更 ⑧e·⑧f/R1~R8 质检 |
| fut-cli | [skills/fut-cli/SKILL.md](skills/fut-cli/SKILL.md) | 期货域（`ducklake_fut`，2026-10-13 新增）：1min 多周期落地与查询、**夜盘归下一交易日**、1 万元档品种筛选、期货回测（`--market fut`） |
| log-cli | [skills/log-cli/SKILL.md](skills/log-cli/SKILL.md) | 统一日志系统 + 回看模块（`logs\` 分段/封口、`日志.py` list·tail·stats·grep·prune、`回看.py` 会话归档+操作台账）；门禁「日志域质检」L1~L10 |
| daily-review | [skills/daily-review/SKILL.md](skills/daily-review/SKILL.md) | 每日复盘（DSH 03:00）：证据包 → 判断篇九节 → 改进台账闭环；**零遗留是判据**（approved 跨天判红）；判断分叉先 grill；门禁「复盘域」 |
| trade-review | [skills/trade-review/SKILL.md](skills/trade-review/SKILL.md) | 交易复盘（**逐轮盘内**，`strategy review`）：把已平回合还原成「入场→持仓期内路径→出场」，给 MFE/MAE、八类形态、兑现率、止损止盈反事实与分层统计；**只描述不做合格判定**（合格线 = `backtest-cli` 的 verdict + 老板三条线） |
| mode-preset | [skills/mode-preset/SKILL.md](skills/mode-preset/SKILL.md) | 三模式（dev/prod/staff）预设装配（bundle→install_bundle→Loader 行→新会话验证）：一处三模式、漂移判据 `预设体检.py`、改动四步协议 |
| dev-mode | [skills/dev-mode/SKILL.md](skills/dev-mode/SKILL.md) | 开发模式岗位：对**系统本体**负责（脚本/链路/池/因子/回测/文档/门禁 + 三个预设本身）；落盘判据与"这活儿归谁"边界 |
| prod-mode | [skills/prod-mode/SKILL.md](skills/prod-mode/SKILL.md) | 生产模式岗位：投资全能员工·生产（研发策略/回测/投顾/操作单/复盘/知识沉淀）；**只读系统、只写产出**；缺陷三段处置 |
| staff-mode | [skills/staff-mode/SKILL.md](skills/staff-mode/SKILL.md) | 幕僚模式岗位（`staff`，2026-11-02 新增）：老板的**对外接口** —— 问清需求 / 有 team 时把任务派给 dev·prod 队友 / 验收证据 / 用老板语言汇报；**无 team 提供方时不假装派单**（贴任务书请老板新开会话）；自身不做具体开发与生产（tool-fs 只读、无子代理/编排/装插件工具） |
| team-collab | [skills/team-collab/SKILL.md](skills/team-collab/SKILL.md) | Agent team 跨模式协作：`spawn_teammate` 的 mode 语义与 fail-closed、**提供方缺失时不假装派单**、**不可嵌套建团**、写权不重叠、缺陷单六段格式、拉 prod 做只读验收 |

## 常驻文档（`.agents/docs\`，AGENTS.md 索引按需读）

`md_tools子命令速查` / `高频任务配方` / `日更编排` /
`CLI接口规范` / `CLI清单` / `契约冻结清单` / `已知陷阱` / `门禁域清单与演进` /
`回测产物规范` / `交易复盘口径` / `策略研发方法论` / `对拍规范` / `备份体系` / `复盘日报` / `策略层契约` / `交易口径统一` /
`日志系统` / `技能体系` / `因子系统` / `加密域数据源与完整性` / `加密订单流数据方案` / `加密口径代数登记` /
`ETF域迁移与池子系统` / `期货域` / `研报系统` / `公告域` / `实盘系统设计` / `实盘容器化` / `投资系统总纲` /
`研究工场` / `DSH升级与适配` / `币安自定义指标语法`
（共 **32 篇**，2026-11-23 实测 `ls .agents/docs/*.md`；与 `AGENTS.md` 索引一致）。
> **历史档 = `.agents/docs/history\`**（2026-11-23 起）：`域演进与审查记录`（各域历次审查/策略结论数字/源侧坑）、
> `门禁重构_B0-B4_结案`、`legacy-docs\`（迁移方案与调研、质检验收报告、决策留档、开发计划、分钟库建设说明、数据源规格备忘）。
> 时间线与收录口径 → `.agents/docs/history/README.md`。
> **2026-10-22 文档减量（IMP-20261020-01）**：第 1 批 —— `产品方向与推进` 全文并入 `投资系统总纲` **§附**；
> `sim_train迁Rust契约映射` + `加密域审查与迁移记录` 全文并入 `域演进与审查记录` **§附**；
> 两篇带日期的过程产物（`CLI升级进度_20261020` / `CLI面审计_20261020`）移出 `docs\` 到 `工作区\CLI升级_20261021\`。
> 第 2a 批 —— `关键路径与数据规格` + `文件与工作区约定` 全文并入 `投资系统总纲` **§附**。
> **零信息丢失**（逐字搬运，原文一个字未删）。

## 约定

- 技能文件格式：YAML frontmatter（name/description 触发条件）+ 结构化正文 + 内嵌 Python
- ⚠️ **frontmatter 铁律（2026-09-30 事故）**：标量一律用**单引号**（或纯量）。
  **双引号标量内出现 Windows 路径反斜杠 → `unknown escape sequence`、出现未转义内层双引号 →
  `bad indentation of a mapping entry`**；加载器**只跳过不报错**（表现为"技能不存在"）。
  写完必须跑 `技能体检`。
- **技能体检 / 镜像（2026-09-30 新增）**：`python scripts\v2\质检\技能体检.py`
  （人读）/ `--json`（envelope schema=1）/ `--sync`（`.agents\skills` → `.dsh\skills` 镜像）/
  `--check`（不一致 rc=1）。检查：frontmatter 可解析、name=目录名、长度预算、SKILL.md 行数、
  references 引用完整性、镜像一致性。**正本 = `.agents\skills`（入 git）；`.dsh\skills` = Harness 侧镜像**
  （DSH 双根发现、同名自动去重），**详见 `.agents\docs\技能体系.md`**（frontmatter 铁律/事故记录/自足性判据）。
- 新增技能放 `skills/<名称>/SKILL.md`（+ 可选 `references\`）；内容必须经过实测，结论标注验证日期
- **技能解耦口径（2026-09-27 用户定）**：技能文档自载优先，跨技能只提技能名、references 不互指；
  允许指向 `.agents\docs\` 与项目文件
- 相关沉淀入口：`AGENTS.md`（协作指令）、`.agents\docs\history\legacy-docs\开发计划_文本解析与财务系统.md`（任务总账·历史）、
  `.agents\docs\history\legacy-docs\决策留档_20260917-18.md`（架构决策与教训·历史）、
  `工作区\开发收敛盘点_20260921\`（2026-09-21 收敛盘点/执行/备份记录）
