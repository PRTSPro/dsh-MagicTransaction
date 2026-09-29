# .agents — 本工作区的 AI 技能库与常驻文档

存放可复用的 SKILL 文件（结构化 Markdown + 内嵌实测代码）与渐进披露文档，供 AI 编程助手在
工作区内自动识别并激活。每条配方均来自 2026-09 实战蒸馏，附带验证门与陷阱清单。

## 技能清单（统一结构：`SKILL.md` = 铁律 + 任务路由，细节在各自 `references\`）

| 技能 | 入口 | 用途 |
|:--|:--|:--|
| data-cli | [skills/data-cli/SKILL.md](skills/data-cli/SKILL.md) | 数据层：日更十步、七子命令（build-biz/build-ind/query-ind/archive-month/lake-maintain/status/backup）、status 判读、查询与质检、整仓快照备份 |
| strategy-dev | [skills/strategy-dev/SKILL.md](skills/strategy-dev/SKILL.md) | 策略文件本身：CONFIG/REQUIRES 契约、信号形态、manage、loop 研发循环、参数规范（params_override） |
| backtest-cli | [skills/backtest-cli/SKILL.md](skills/backtest-cli/SKILL.md) | 回测规范：`bars="lake"` **双视图**数据源（后复权信号＋原始价撮合）、**除权除息会计层**（xdxr）、复现五件套、重放对拍、9 件套产物、研究统计（study）；kline 冻结库与快照均已退役 |
| pool-cli | [skills/pool-cli/SKILL.md](skills/pool-cli/SKILL.md) | 股票池（`ducklake_pools`，2026-09-29 由 pools.duckdb 迁入）：12 子命令、区间制语义、pit 真伪判定、csi800/预增池刷新 |
| free-source-data | [skills/free-source-data/SKILL.md](skills/free-source-data/SKILL.md) | A 股免费数据源工程：通达信/腾讯/巨潮/csindex 接入配方、按值锚定、验证门、幂等日更、单位陷阱表 |
| mtw | [skills/mtw/SKILL.md](skills/mtw/SKILL.md) | `/mtw`：打开交易模拟器 Web 控制台 + 挂实时监听（仓库副本 `apps/sim_train/mtw.skill.md`，改完两边同步） |
| doc-sync | [skills/doc-sync/SKILL.md](skills/doc-sync/SKILL.md) | 文档同步：事实基线探针 → 过期十三类清单处置（改/补/标史/登记待修）→ 终检核验与提交 |

## 常驻文档（`.agents/docs\`，AGENTS.md 索引按需读）

`产品方向与推进` / `Rust工作流与分层` / `关键路径与数据规格` / `高频任务配方` / `CLI接口规范` /
`已知陷阱` / `文件与工作区约定` / `sim_train迁Rust契约映射` / `回测产物规范`。

## 约定

- 技能文件格式：YAML frontmatter（name/description 触发条件）+ 结构化正文 + 内嵌 Python
- 新增技能放 `skills/<名称>/SKILL.md`（+ 可选 `references\`）；内容必须经过实测，结论标注验证日期
- **技能解耦口径（2026-09-27 用户定）**：技能文档自载优先，跨技能只提技能名、references 不互指；
  允许指向 `.agents\docs\` 与项目文件
- 相关沉淀入口：`AGENTS.md`（协作指令）、`docs\开发计划_文本解析与财务系统.md`（任务总账）、
  `docs\决策留档_20260917-18.md`（架构决策与教训）、
  `工作区\开发收敛盘点_20260921\`（2026-09-21 收敛盘点/执行/备份记录）
