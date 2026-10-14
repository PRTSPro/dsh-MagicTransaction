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
> `data-cli`（数据层：日更十步/11 顶层子命令/status 判读/查询与质检）、`backup-cli`（备份：快照子命令/数据层锚点/auto 自动备份/hook 计划任务/恢复与演练）、`strategy-dev`（策略文件：建/改/迭代、loop 研发循环、信号模式与契约）、`backtest-cli`（回测规范：数据源 lake 双视图（后复权信号＋原始价撮合）/除权除息会计层（xdxr）/五件套、产物与复现、研究统计；kline 冻结库与快照均已退役）、`pool-cli`（股票池：pool 十二子命令/区间制时点语义/pit 真伪判定/已知问题）、**`crypto-cli`（加密域：UTC 口径/三条硬边界/日更 ⑥b/回测目标方向协议/质检与运维）**、**`ann-cli`（公告域：全量公告/markdown 存档/日更 ⑧c·⑧d/投影契约/翻页与日期陷阱）**、**`alpha-cli`（因子(alpha)研究系统：md_tools alpha 驱动/加因子流程/对拍与门禁「因子域」/扩库）**、`free-source-data`（免费数据源：源地图路由/四源接入配方/方法论与资产索引）、`doc-sync`（文档同步：事实基线探针/过期十六类处置/核验与提交）、**`deep-review`（全项目深度审查：分批编排（**并发≤4**）+ **结论强制落盘** + 分档对抗式证伪 + 分级 + 预算与收敛 DoD + 修复批次纪律）**、**`investment-desk`（投研台：知识库 `md_tools kb`（stats/search/find/advise/log/review/decide）+ 下单前建议闭环 + 建议台账复查归因）**、**`live-cli`（实盘信号台：出操作单/回填成交/盘中快照/尾盘预演/复盘/自检）**、`mtw`（交易模拟器控制台，输入 `/mtw`；仓库副本 `apps/sim_train/mtw.skill.md`，改完两边同步）、`log-cli`（**统一日志 + 回看模块**：日志.py 查询/接入 · `回看.py` 会话归档+操作台账+四维度复盘 · 资产 `dsh_sessions\` · 门禁「日志域质检」；**原 `dsh-session-miner` 已于 2026-10-12 并入本技能**）、**`mode-preset`（双模式预设装配：bundle→install_bundle→Loader 行→新会话验证 / 一处两模式 / 漂移判据 `预设体检.py`）、`dev-mode`（开发模式岗位：改系统本体与预设、深度审查、边界判据）、`prod-mode`（生产模式岗位：投资服务、只读系统只写产出、缺陷三段处置）**。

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
| **★ 日更编排总表（谁在什么时候跑什么 · 2026-10-14 定稿）**：**机械式更新**（拉取/落地/派生/入库/快照 —— 确定、幂等、不需判断）→ **Windows 计划任务** 调编排器 `scripts\v2\日更机械.py`（**唯一入口**，6 个 phase：main/crypto/futures/research/rawbackfill/pools；**8 个任务**：review ingest 每 30 分 · backup auto 每 60 分 · **加密机械每小时** · 日更机械 17:00 · 期货机械 17:40 · 研报机械 22:40 · 原始层补拉 03:30 · 月度池刷新每月 1 日）；**质检式更新**（筛查/定性/根因/报告 —— 需判断）→ **DSH 定时任务**（**只剩 1 个**：每日质检 23:00）。实况视图 `%PY% scripts\v2\日更机械.py --plan`；判据 `日更自动化体检.py` 的 ⑦ 专核 **Windows 机械任务在挂 + phase 参数对**（机械层静默停摆时质检只读旧数据、可能全绿 ⇒ 必须单独核） | `.agents/docs/日更编排.md`（时间轴/编排器用法/日志查询/变更纪律三处同步） |
| **日更自动化判据** | 判据 = `%PY% scripts\v2\质检\日更自动化体检.py`（核 ① 十步脚本/文档全在 ② md_tools 六子命令可用 ③ run_all 旗标在 ④ **DSH 任务确实挂着**（1 个 + cron 匹配）⑤ 任务提示引用的路径逐个存在 ⑥ 配方步骤被**载体**覆盖（任务提示 **+ 机械脚本源码**）⑦ **8 个 Windows 机械任务在挂且 phase 参数对**；rc=1 给修法）。⚠️ **该类自动化会静默消失**（2026-10-04 实测 `schedule.json` 的 tasks 为空、"已挂自动化"当时是假的且无告警；另一类是脚本改名后任务照跑但命令全败）⇒ **DSH 任务第 0 步先跑它**；查/改用 `schedule_list`，时点与维护项见 `.agents\docs\日更编排.md` 与 data-cli 技能 `references\日更十步.md` |
| CLI 接口规范（envelope schema=1 / 退出码 0-3 / status 口径） | .agents/docs/CLI接口规范.md |
| 已知陷阱全集（动手前命中场景先查） | .agents/docs/已知陷阱.md |
| **全项目门禁 / 交付前自检**（数据层 T1~T10 · 池库 · **加密域** · 技能 · 健康检查 · **财务质检（PIT）** · **落地回归** · **制品新鲜度** · **契约兼容性** · **内容指纹** · 策略层 12 套件 · Rust 四环） | `scripts\v2\质检\门禁.py [--fast] [--json]`（2026-10-01 review #28 新增；2026-10-02 加入加密域与「制品新鲜度」；**2026-10-03 review 再补「财务质检（PIT 事件表）」与「落地脚本回归」；2026-10-04 迁 E 盘复盘新增「契约兼容性」（Q3/Q11 契约冻结）与「内容指纹」（Q5/Q10 源静默改历史检测）→ 共 14 域**；**2026-10-05 再加「公告域质检」（ducklake_ann：唯一性/逐日账本/markdown 落地/派生一致）→ 共 15 域**）；**2026-10-08 新模块审查后实测 = 18 域**（`--fast`；含「因子域」与「因子域交付档」，
另 `知识库域`/`知识库检索域`；⚠️ 2026-10-08 审查 L11-04 更正：本行长期只写到 15 域）；
**2026-10-09 再加第 19 域「未定义名检查」**（symtable + 模块级绑定集对照：抓"改口径留旧名"这类
只有运行时才炸的 `NameError` —— 起因是 ③ `复权因子xdxr.py` 的 `new_days` 潜伏 4 天，
首次执行即崩链：③ 崩 → ④ `build-biz` 丢行 100% 被拒 → T5 红）；**2026-10-09 再加第 20 域「lake 视图路径」**（迁 E 盘时 catalog 整目录带过来、而**视图 SQL 里的绝对路径不会被迁移改写** —— 实测 12 个视图仍指 `F:/A-data` 冻结副本（止于 09-30），其中 `biz.raw_adj_factor` 被 `bars="lake"` 装配 `JOIN` 消费 ⇒ 因子缺的日子**整日消失**（10-08 实测 `day_adj` 5,205 行、装配出来 `max(d8)=20260930`），而 T1~T10/健康检查/契约兼容性**全绿** ⇒ 这类"少一天"必须由路径判据兜住；判据含自检、能红）；**2026-10-05 修复批次**：门禁新增「判读」列（只看输出**尾部 12 行**里的 WARN/SKIP 并显式标出，`--fail-on-warn` 可判红）、`内容指纹` 排除当日且 `changed` 不写回基线；2026-10-12 增 `--accept-changed`：数据修复这类**已知来因**的历史改写可一次性签字接受，不必清空整个账本）—— **当前 37 域**（`--fast`，2026-10-14 实测；⚠️ 本行长期滞后于实测值，**以门禁输出「覆盖：N 个域」为准**；**第 37 域 = 「内存红线（占用 ≤85%）」**（2026-10-14 老板定的顶层约束，**排第一个跑** —— 内存超限时后续任何域的结果都不可信（DuckDB 退化/被 OOM 杀 ⇒ 假绿或假红）⇒ 红了就停在这里查内存；判据正本 `scripts\v2\内存守卫.py`；同轮给门禁加 `--timeout`（缺省 1800s，超时判 rc=124，不再无限等 —— 起因是门禁有一次 22 分钟无输出被误判成卡死，复盘真相是「慢」）；**第 34 域 = 「原始层质检（自检）」**（2026-10-13 接续轮新增：该自检**此前从不被执行** —— 门禁那条命令不带 `--self-test`，而 `--self-test` 只跑自检、**不跑**全量判据 ⇒ 直接加进去会**用自检顶掉真判据 = 放宽**，故按第 27/28 域「自检 / 真跑档」先例**单列一域**。起因：该自检早已**漂移成恒 FAIL 而无人知**（只硬编码写 crypto/ann/rep 三个域、断言却遍历规则表全表，规则表先加 `eastmoney.*`、后加 `fut.*` ⇒ 6 条规则永远停在"缺 2 天"）；根因已修（域集合改为**从规则表推导** + 断言升级为"每条规则缺口恰降 1"，漏一个域即红，**已自证能红**））、**第 33 域 = 「期货域质检」**（ducklake_fut：表齐备/唯一键/**夜盘归属**/量级与 OHLC/账本**逐日**一致/主力自洽/参数口径/原始层，`--self-test` **7 例**负例自证能红 —— 抓「夜盘 bar 归错交易日」这类错一天就前视一天、而行数/主键判据全绿的缺陷）、第 32 域 = 研报域质检、第 31 域 = 日志域质检、第 30 域 = **「日志域质检」**（`logs\` 布局/字段/seq 完整性/接入覆盖/脱敏/保留剪枝 + Rust-Python 跨语言同构 + **操作台账新鲜度/被动触发**，`--self-test` **19 项**负例自证能红 —— 抓「脚本照跑但 logs 里什么都没留下」这类 T1~T10 看不见的静默失效）；本轮补：第 26 域「因子诊断」、**第 27 域「数据量级合理性」（自检）** 与 **第 28 域「数据量级合理性（真跑档）」**—— 后者是补审 L6-01 的产物：头一个只跑 `--self-test`（纯函数不连库）⇒ M1~M4 的真库判据**事实上从不执行**，与「因子域」当年 `--full` 从不执行是同一个坑）。⚠️ **第 27 域的存在理由**（2026-10-12 深度审查 CRITICAL-01/02）：26 个域的数据判据**全是结构性的**（行数/主键/NULL/账本/日期边界），**没有一条比对量级** —— 于是「2026-09-21 起科创板 vol/amount 被放大 100 倍」与「北交所 343 只整块消失」两条静默损坏并存了 9 个交易日而门禁全绿。新域四判据：M1 成交额/流通市值 ≤100%（换手上界）· M2 单标的成交额日比 >50x（抓孤立单只异常，实测抓到 688602.SH 2026-09-17）· M3 标的总数日降 >3%（抓整块消失，实测抓到 2026-09-21 的 5550→5207）· M4 量价自洽（抓单边 100 倍）。已知例外走 `KNOWN` 登记（现登记 `M3:2026-09-21` 北交所缺口，降 WARN 但不失效） |
| 工作区目录 / 命名 / 存放边界细则 | .agents/docs/文件与工作区约定.md |
| sim_train 迁移进度 / 契约映射（Python→Rust） | .agents/docs/sim_train迁Rust契约映射.md |
| 回测产物规范（策略层，参照 CHESHI 规则） | .agents/docs/回测产物规范.md |
| **对拍验收**（改动配可证伪的对拍 / 四种形式判据 / 留痕与例外登记） | .agents/docs/对拍规范.md |
| 备份 / 灾备 / 快照 / 自动备份 hook / 恢复演练 | .agents/docs/备份体系.md |
| **统一日志系统 + 回看模块**（JSONL 契约 · 人读格式 · 接入配方 · 日志.py list/tail/stats/grep/prune · **`回看.py`：DSH 会话归档 + 操作台账（被动记录人对本项目的操作与结果：DSH 轨迹/PS 历史/run 包装）+ 四维度复盘 · 资产 `dsh_sessions\`（只收 E:\A-data 工作区、入快照不入 git）· 计划任务「A-data review ingest」每 30 分钟 · 门禁「日志域质检」**L1~L7** + O1/O2 —— **2026-10-14 加 L7「未收尾」**（`run.start` 写了却既无 `run.finish` 也无 `run.abort`；实测 8~10%，最大一坨是 `md_tools` 里走 `std::process::exit` 的 15 处路径 ⇒ 已全部补 `adata_log::finish(rc)`）+ **静态守卫 `l7_exit_paths()`**（新加 `process::exit` 而没收尾 ⇒ 判红）；档位与"24h 实测窗口/常驻白名单"的取舍见 已知陷阱「日志'未收尾'」条） | .agents/docs/日志系统.md（驱动技能 `log-cli`；原 `dsh-session-miner` 已并入） |
| 技能库（按域：数据 / 备份 / 策略文件 / 回测 / 股票池 / **加密** / **公告** / **研报(rep-cli)** / **因子(alpha)** / 数据源 / 文档同步 / **深度审查** / **投研台(investment-desk)** / **实盘(live-cli)** / **双模式预设(mode-preset·dev-mode·prod-mode)** / `/mtw`） | .agents/skills/<名字>/SKILL.md |
| **深度审查**（**并发守卫·结论落盘·预算与收敛 DoD** / 判据与分级 / 分档对抗式证伪 / 修复批次纪律 / 报告模板） | .agents/skills/deep-review/SKILL.md |
| **因子(alpha)研究系统**（DSL/注册表/静态门 · 算子核与 OPSET · 面板装配口径 · IC/IR/严格门/指纹/多重检验 · 对拍与门禁「因子域/因子域交付档」 · **组合层/成本/尾部剔除/合成/相关性与衰减/中性化/容量与拥挤度/归因（§10~§18）** · **因子研究记录 alpha note（§19）** · 加因子流程与陷阱） | .agents/docs/因子系统.md |
| **因子→策略方法论（六道闸）**：池先行(筛选池=策略池) → 全库筛选(240条不手挑) → 诊断(衰减h*/中性化/拥挤度/容量) → 组合(尾部/权重/成本) → **策略化口径对齐清单** → 验证(walk-forward/子窗双赢/邻域/多重检验) → 上线(全期跑赢池等权+笔数+容量+实盘折扣) | .agents/docs/因子系统.md §18；知识库 METHOD-005 |
| **因子→组合已落地**（A1 组合构建层 · A2 成本 · A3 合成 · A4 相关性与衰减 · A5 中性化 · A6 容量/拥挤度 · #9 归因；门禁「因子组合层」域，含正反例） | .agents/docs/因子系统.md §10~§17 |
| **因子→组合的接口缺口**（2026-10-10 调研 + 本机实测：缺组合构建层/尾部处理/成本/合成方法/中性化；含路线图） | .agents/docs/因子系统.md §9 |
| **技能体系**（frontmatter 铁律 / 技能不存在怎么查 / 体检与镜像 / 自足性判据） | .agents/docs/技能体系.md |
| **加密域审查与迁移记录**（历次审查的逐条修复：加密 B2 迁移 / 5m 双向 / 两轮全项目审查） | .agents/docs/加密域审查与迁移记录.md |
| **ETF 域**（CHESHI ETF 库迁移口径 / 单位归一 / 规则池三池 etf_all·etf_liquid·etf_industry / 池调参入口 / 已知缺陷） | .agents/docs/ETF域迁移与池子系统.md |
| **实盘信号台**（apps\live：盘后候选清单 / 持仓台账 / **策略原生 manage() 退出建议** / T+1 复盘；信号=建议、持仓=事实、不自动下单；参考 D:\quant_live_open 但复用本仓策略层与数据层） | .agents/docs/实盘系统设计.md |

| **研报域**（ducklake_rep：东财全市场按日枚举 / PDF→markdown 存档 / 5 派生表 + rep_sum 日汇总 / R1~R8 质检 / md_tools rep） | .agents/docs/研报系统.md |
| **★ 期货域**（ducklake_fut：5 表 / **夜盘归下一交易日**（消费方一律按 `trading_day` 聚合）/ 1 万元档品种筛选（主池 C·CS·SA·FG·RM）/ 源事实与硬限制（腾讯无、东财 1 分钟只 5 日、主源固定 1023 根）/ F1~**F9** 质检 / **阶段 1~3 已完成**（数据层·口径层·撮合引擎）） | .agents/docs/期货域.md |
| **★ 系统定义：投资系统总纲**（**这是什么系统** / 五条铁律 / 资产类别矩阵（股·ETF·加密·**期货（阶段 1 数据层）**在役，含 D0~D3 立域契约）/ 端到端七层链路 / 九大域模块地图 / 接口与权限边界 / **★ 双模式设计（§6 开发模式 dev / 生产模式 prod，含能力矩阵与灰区判据）** / 血泪教训 / 演进路线） —— 改结构、加资产类别、接手项目**先读它** | .agents/docs/投资系统总纲.md |
| **★ 双模式预设**（DSH agent preset `dev` 开发模式 / `prod` 生产模式：bundle 源码 `apps\dsh_modes_preset\`，profile 侧 junction **不可挪删**；**一处两模式**；装配/自检/改动/排障；机械判据 `预设体检.py` 门禁「预设域」） | .agents/skills/mode-preset/SKILL.md |
| **开发模式岗位**（对系统本体负责：改脚本/链路/池/因子引擎/回测/文档/门禁、深度审查、**改这两个预设本身**；含"这活儿归谁"边界判据、落盘判据、改预设四步协议） | .agents/skills/dev-mode/SKILL.md |
| **生产模式岗位**（投资全能员工·生产：研发策略/跑回测/投顾/出操作单/回填成交/复盘/知识沉淀；**只读系统、只写产出**；系统缺陷三段处置＝绕行→缺陷单→建议切开发模式） | .agents/skills/prod-mode/SKILL.md |

## 定位

A 股分钟级行情库：**后复权 1min（35.4 亿行 × 4313 交易日，2026-10-01 实测；最新交易日见 `md_tools status`）、5/15/30min 物化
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
配套**加密库** `ducklake_crypto\`（**2026-10-02 新增，注册项第 7 条 / 当时在役第 6 个 lake**，`key=crypto`；**独立成域，不与 A 股混合**）：
8 张表 = `kline`（K 线，symbol×freq×ts）/ `funding`（资金费）/ `open_interest`（持仓量）/
`long_short`（多空比三口径）/ `taker_ratio`（主动买卖量）/ `symbol_meta`（标的静态信息）/ `import_log`（幂等账本）/ `fingerprint_log`（内容指纹账本，2026-10-04 新增，见门禁「内容指纹」域）；
落地 = `scripts\v2\落地\加密日更.py`（Python，属"拉取"职责；**日更序列 ⑥b 步**，见
`.agents\skills\data-cli\references\日更十步.md`），查询与面板 = `md_tools crypto status|query|overview`，
质检 = `scripts\v2\质检\加密质检.py`（C1~C8，**已挂 `门禁.py`**；`--online` 加抽样对拍，含 **C8② 资金费集合对拍** `--funding-xcheck N`；C3 认账本、C4 只判结构 —— 2026-10-04 修，见 已知陷阱）；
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
> 🔴 **实盘保真轮（2026-10-04）—— 成本假设决定结论，不是小数点问题**：实测 5m 双向 2 年 1337 笔，
> **平仓 maker→taker ⇒ −21.73% → −24.75%（−3.02pp）**、**滑点关掉 ⇒ −10.75%（+10.98pp）**。
> 新增开关（缺省 = 参考实现口径，**不传则逐位不变**）：`--exit-fill maker|maker_no_slip|taker`
> （平仓费率/滑点口径；**强平无视它、一律 taker**）、`--liq-fee-rate R`（实盘清算费，官方
> `liquidationFee` 实测 1.25%）、`--liq-forfeit-margin`（逐仓强平没收残余保证金）；策略层走
> `pl["exit_fill"] / pl["liq_fee_rate"] / pl["liq_forfeit_margin"]`，产物 `crypto.costs` 回显实际
> 口径 + **`unmodeled` 未建模清单**。同轮另修：**杠杆 `[1,125]` fail-closed**（原先 1000 照跑）、
> **`frac` 数量与保证金同源**（原先 size 用未滑点价、保证金用滑点价 ⇒ `frac=1.0` 多单被拒/空单成交）、
> **C3 改逐周期日完整性**（原先只看 1m ⇒ 528 只的 1h/1d 没有日级看门狗；实测 10-03 有 484 只
> 1h 只落 4 根却无人报）。逐条口径与**尚未修的偏差**（存活偏差：116 只退市合约缺失 / 官方逐标的
> 维持保证金档位 / 全仓逐仓 / step-tick-min_notional / 分钟级粒度）见 `crypto-cli` references §15 —— 实盘前必读。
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
> 示例策略 `apps\strategy\examples\crypto\crypto_momentum.py`（**同时是两域语义差异的活文档**）。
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
> 示例 `apps\strategy\examples\crypto\crypto_manage_demo.py`（双向止损）；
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
> 🔴 **早期两个真 bug 已修**（成交价前视：`FillMode::Close` 曾取当根开盘 ⇒ 一根 bar 前视，缺省已改 `next_open`；1d 资金费只结 1 次/天 ⇒ 已按时刻网格推跨度）—— 细节见 `.agents/docs/加密域审查与迁移记录.md` §1。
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
> **两轮全项目审查的加密相关修复（2026-10-02 第二轮 + 2026-10-03 第三轮）**：逐条记录（B1 当日数据被账本冻结 / B2 `--funding` 无区间覆盖判据 / B4·B5 日结事件双重失效 / F-02 权益穿零 / F-03 价格守门 / F-06·F-07 资金费跨度 / C-1 公告流四关键词互删 / **C-2 加密 manage 止损被执行成开仓 ⇒ 新增 `reduce_only` 契约** / C-3 财务 PIT 丢事件 / F-XD-02 北交所除权 / QC-01 标的集合判据 / MDT-01 / MINE-01 / POOL-01 …）已外置到 `.agents/docs/加密域审查与迁移记录.md` §2~§3；**其中 `reduce_only`（v4 可选列）是现行契约的一部分**：`ctx.close()` 的平仓单带 true，引擎对这类决策只允许平掉反向持仓（空仓/同向一律拒单）。
> **加密 B2 迁移轮（2026-10-03 同日）**：A 股 B2 超跌反弹 → 加密
> （`apps\strategy\examples\crypto\crypto_b2_reversal.py`，523 只 × 日线 × 2 年）。**修了 3 个会让任何
> 加密 manage 策略静默失效的缺陷**：manage 锚点随轮次漂移 ⇒ 孤儿仓位**永不平仓**（持有 696 天、
> −86%）/ 出场重试窗不能删（实际入场可比锚点晚 6 个月）/ `KeyError: '__import__'`（加密
> `equity.date` 是 VARCHAR → object 数组，受限命名空间下比较触发库 import）。
> ⇒ 总收益 **−29.7% → −2.28%**；**去掉低波动筛选 → −32.27% / 回撤 62.0%** ⇒ **核心思想
> "只在低波动标的里做反弹"在加密被正面验证（+30pp）**，但跑输 BTC（+39.3%），失血主因是
> **日级止损被跳空穿透**（设定 8%、实测 −31%）⇒ 需日内止损或小仓位分散；加密域**不支持**
> 信号驱动做空与 `bars_intraday` ⇒ 待决。细节与证据：报告 `工作区\加密B2_20261003\` +
> `crypto-cli` references §11。旁路：资金费表补拉 **21 → 180 只**。
> **5m 双向轮（同日续）**：框架加 **目标方向协议**（`allow_short`，仅加密：值域 `{-1,0,1}` +
> 反手两条 + 平仓类全带 `reduce_only` + 试跑只喂 `sig:open`；A 股逐位不变，309 例全绿）。
> 实测 BTC+ETH 5m：首版 **−30.5%**（费用占 11.4%）/ 降频 **−0.50%**（毛收益仍负）⇒
> **做空可用**（占开仓 44%）**但 5m 反转在 BTC/ETH 无 alpha**；⚠️ 引擎对未知 `action` 宽松
> （`hold` 被当 `buy`）待修。报告 `工作区\加密B2_20261003\评估_5m双向_20261003.md`。
> 另有 medium 若干（加密报告资金费口径/bankrupt/`ctx.bars` 别名/T2 归档残差/财务免费源 `--期`
> 强制重导/加密日更守门/指数 `--json` 死开关…）与一批文档漂移修正。
>
> 🔴 **加密剥头皮轮（2026-10-07）—— 单遍路径的孤儿空头（已修 + 已加回归）**：写 5m 剥头皮策略时
> 实测 4 个月 run −9.5%：**单遍路径（无 manage）的加密决策恒 `allow_short=False`** ⇒ 买入被
> `max-positions` 拒单后，配对的 `'sell'` 在加密引擎里 = **开空**（open 记录 **64 笔 sell / 48 笔 buy**、
> 平空侧均值 −160.5）。已改 `pipeline.py` 单遍路径传 `allow_short=(market=="crypto")`（平仓类带
> `reduce_only`，空仓/同向拒单）⇒ 同窗口 open 全为 buy、**+1.90%**；回归 `test_crypto.py` §9。
> 同轮修 **CLI 对加密不可用**（`--bars crypto:5m` 恒补 A 股专属 `--sell-fill` ⇒ 引擎拒跑）。
> **策略结论**：`apps\strategy\examples\crypto\crypto_scalp_dip_bounce.py`（单根 5m 急跌 ≥2% →
> 次根开盘买 → 固定持 12 根 → 开盘卖；1x/单仓 10%/最多 6 仓/真实资金费）实测
> **+38.29% / 夏普 1.42 / 回撤 7.00% / 1674 笔**（13 只 × 2024-01~2026-10；同池等权 buy&hold −5.27%），
> 样本外 +22.34% / 夏普 1.71；逐笔净 **+33.4bp**（扣 17bp）。⚠️ **容量是最大未兑现收益**：122 笔拒单里
> 110 笔 gross 均值 **+200.1bp**（多标的同时崩盘时刻）。研究/证据 `工作区\加密剥头皮_20261007\`；
> 逐条修复见 `.agents/docs/加密域审查与迁移记录.md` §6。
>
> 🔴 **10x 括号剥头皮轮（2026-10-07 第四轮）—— 用户要求"10x / 1m~5m / 双向"不变，换了 4 个出发点**：
> ① 方向性+固定持有 1h+10x ⇒ **−34.27%**（37 次强平：**单根 bar 跨越 9.6% 强平线**，止损/缩仓/零延迟成交都拦不住）；
> ② **市场中性配对**（S/BTC 比价 z 回复）⇒ 毛 **+1.1bp**，1m/5m 上价差振幅比两腿成本 24bp 小一个量级，1536 组仅 3 组两段同号为正；
> ③ **紧括号**（TP+100bp / SL−50bp / 10 根内必解）⇒ **唯一显著结构**：n=1175、净 **+23.9bp/笔**（12bp 成本）、
> 训练 +29.8 / **样本外 +18.0**、**tday 3.04**、108 组里 16 组 |tday|≥2；
> ④ **执行方式**（挂单 vs 吃单）⇒ 10x 从 −13.70% 到 +12.01%。
> **10x 达标的组合**：`apps\strategy\examples\crypto\crypto_scalp_bracket_5m.py`（单根 5m 跌 2% → 次根开盘买 →
> 首次触 TP/SL 即平 → **过滤触发那根振幅 >3%** 的入场）实测 **+1.78%（缺省吃单）/ +10.41%（挂单进 6bp）/
> +12.01%（全挂单）**，回撤 3~4%、**强平 1~2 次**、样本外 1 年 +1.22% / **+4.28%**。
> ⚠️ 三条硬结论：**10x 不是收益放大器而是保证金效率**（同名义下 1x=10x）；**edge 只在挂单执行下够付成本**
> （框架无法建模挂单成交概率 ⇒ 挂单档是上限）；**空头侧第 4 次被证伪**（括号空头净收益恰好 = −成本、
> tday −8~−22；双向版 10x = −31.38%）⇒ `enable_short` 默认关。**1m 不成立**（|tday|≥2 的 0 组）。
> ⚠️ 踩坑记录：**引擎杠杆是顶层 `pl["leverage"]`，放 `params_override` 无效**（实测"1x"行与 10x 行逐位相同才发现）。
> 研究/证据 `工作区\加密剥头皮_20261007\报告_括号剥头皮_20261007.md`。
>
> 🟢 **资金费横截面套利轮（2026-10-07 第五轮）—— 本轮唯一"超额收益 + 天然双向"的策略**：
> 外部调研（[9 年清算位诚实回测](https://smart-lab.ru/blog/1329763.php) 独立复现"买急跌有效、做空为零"；
> [资金费作为独立风险因子](https://data.mendeley.com/datasets/8wf3t29jbd/1)；
> [Bybit 中性策略报告](https://markets.businessinsider.com/news/currencies/bybit-institutional-shows-structural-advantages-in-neutral-strategy-new-crypto-quant-strategy-index-report-1035935581)）
> → 做**永续-永续**版：`apps\strategy\examples\crypto\crypto_funding_carry_1h.py`
> （做空费率最高 K=5 只 / 做多最低 K=5 只，等名义，净敞口≈0，每 24h 重排）。
> 引擎实测（1x / 120 只 / **真实资金费结算**）：**全样本 +43.27%（年化 +19.26% / 夏普 1.19 / 回撤 10.53%，
> 基准同池等权 −5.59%）、样本外 1 年 +33.42%（年化 +30.60% / 夏普 1.61，同期等权 −31.46%）**；
> **资金费收入 +51,840 ≈ 期初权益 52%（+26%/年）**，0~1 次强平。
> 🔴 **杠杆只能 1~3x**：净敞口≈0 只在**全仓**下保护组合，而引擎只建模逐仓 ⇒
> 实测每 8h 被强平腿占比 **10x 3.49%（年化拖累 −430%）/ 3x 0.10% / 1x 0.00%** —— **10x 是把它打成负数的那一档**。
> 🔴 **本轮修的两个真 bug（可复现性）**：① `row_number() ORDER BY fsum DESC` 在**费率并列**时名次随机
> ⇒ 同配置三次跑出 +42.97%/+9.49%/+44.07%，已加 `, ts_code` 打破平局；② 每标的补的"起始 0 行"落在
> `min(time)` 与**首次调仓同刻** ⇒ 同 (标的,时刻) 两条决策顺序不定，已把首次调仓推到 `start + 1 hour`。
> 修后 4 次同输入 → 同一 decisions 哈希。⚠️ 其余局限：**收益集中**（前 5% 的期数贡献 >100%）、
> **选择偏差**（528 只 1h K 线只有 180 只有费率）、容量（选中标的 1h 成交额中位 $848k）、
> **两池设计**（空池 A/多池 B 互不相交，避免"多翻空"这一框架表达不了的翻转）。
> 报告 `工作区\加密剥头皮_20261007\报告_资金费套利_20261007.md`；台账 `报告\回测\crypto_funding_carry_1h\NOTES.md`。
>
> **回测冻结 K 线库 `ducklake_bt\` 已于 2026-09-29 退役删除**（2026-09-27 新增 → 2026-09-29 迁 lake
> 完成并逐表对拍 PASS：8 表 / `day_qfq` 1,467 万行 · `min5_qfq` 5.35 亿行、2016~2026 **前复权**
> 5/15/30/60min + 日线 2009 起、锚定 2026-09-24，**曾 22.16 GB**；与旧 `backtest_kline.duckdb` 一并
> 删除，删除后 F 盘可用 624.6 GB）。**退役理由**：它冻的是**前复权视图**（锚定装配区间末因子 →
> 不可复现、改区间就改价），而行业做法是冻**不可变事实**（原始价 + 因子 + 公司行为表）——事实层 +
> `biz.raw_adj_factor` + 新落的 `parquet_v2\xdxr\` 事件表（66,867 条 / 5,456 只 / 1990~2026）已齐备，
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
配套**公告库** `ducklake_ann\`（**2026-10-05 新增，第 7 个在役库**，`key=ann`；**独立成域**）：
3 张表 = `ann_master`（全量公告元数据，1 行 = 1 条公告，唯一键 `ann_id`）/ `ann_import_log`（逐日拉取账本 +
完整性门：源声明 `totalAnnouncement` vs 实存）/ `ann_md_index`（正文 markdown 索引）；
落地 = `scripts\v2\落地\公告日更.py`（巨潮全量公告，**日更 ⑧c 步**）+ `scripts\v2\落地\公告事件派生.py`
（ann_master → **投影** `ducklake_fin.ann_forecast/ann_express/ann_disclosure`，下游财务质检/PDF 归档**契约不变**；
旧 `财务公告流.py` 已退役，默认 rc=2 拒跑，仅留 `--force-legacy` 作口径回溯）；
公告正文 markdown 存档 = `E:\A-data\ann_md\<YYYY>\<YYYY-MM-DD>\<ann_id>.md`（**持久层、AI 可读**；
同日 `_index.md` 是"读一天公告"的入口），`ann_pdf\` 那份仍是按季清理的临时中间物；
质检 = `scripts\v2\质检\公告质检.py`（A1~A7，**已挂 `门禁.py`**；A7 专判**注册表三处同构**
—— 漏 `backup.rs::LAKE_DIRS` 会让数据层锚点看不见公告库 ⇒ 不触发自动备份）；`md_tools status` 增第 9 节 `ann`
（水位/行数/正文档数/逐日账本，**只报不判** —— 公告按"公告日期"推进，假期静默期本就没有公告，
计入 stale 会逢假必红）。
> **交付态实测（2026-10-06 01:00；06:40 复查后复核）**：`ann_master` **111,177 行 / 67 个交易日**（窗口 0715~1002，`ann_id` 全唯一）；
> 正文 markdown **2,500 篇** + **80 个 `_index.md` 日索引**（索引链接数与磁盘文件数**逐日一致**）；
> 其余 md 记录：**37 条扫描件**（`empty`，无文本层需 OCR）、**3 条源侧 404**（`gone`，不再重试）；
> 账本 ok=75 / partial=5（5 个半年报峰值日，见下"源侧深度上限"）、**0 个 fail**；
> `公告质检` **PASS（FAIL 0 / WARN 0）**、`落地回归` **61/61**、**门禁 15 域全绿**（rc=0）。
> ⚠️ 2026-10-06 复查修掉 3 个**静默**问题：① `--md-scope none`/`--只索引` 曾把 `_index.md` 链接**整片刷空**（实测 22/80 天中招，已修并全量重建）；② `ann_forecast` 的 5 个**非契约列**被窗口重写刷成 NULL（已从 lake 历史 v519 回填 521/579 行 + `merge()` 现在会搬运）；③ 覆盖门曾把 `fail` 日当"已覆盖"（会静默抹掉 fin 历史，现要求该日**真有行**或**合法空天**）。判据侧补：A4 全量核（原抽样 200/2500）、A5 加行数相等断言、A7 改**路径级**同构核对。
> ⚠️ **正文抽取引擎 = `pypdfium2`**（PDFium/Chrome 引擎，**Apache-2.0/BSD-3**；2026-10-06 实测选型）：
> 半年报实测 **0.47s/篇**（原 `pypdf` 7.12s ⇒ **快 15×**），按**去空白内容量**比在 6/8 份上逐字节相等、
> 在"中国交建"那份**多抽 23%**（487 个汉字 pypdf 漏抽、反向 0）。⚠️ PyMuPDF 更快但抽得更少且 **AGPL**
> （装过已卸）；⚠️ **pypdf 的"字多"是空白假象**（同一行数字被拆行 ⇒ 字符数虚高 12%，要比内容量）；
> ⚠️ pypdfium2 输出 `\r\n` 必须归一（回归 `C-1m`）。扫描件两引擎都 0 字 ⇒ `empty` 判据与引擎无关。
> ⚠️ 源实测（2026-10-05）：`pageSize` **硬固定 30/页**（填 50/100/200 都只回 30）、限流敏感
> （2.5s 间隔连发稳、1.1s 连发 ~6 次即 504），且被限流时会出现「**TCP 已建立但一个字节都不回**」的
> 黑洞（`requests` 的单次 read timeout 兜不住 ⇒ 脚本内置 **90s 硬超时看门狗**（工作线程 + `join(时限)`；
> ⚠️ 超时路径**不许**调 `S.close()`，会与被卡住的 worker 抢连接池锁而死锁）+ 会话重建 + 单日预算）。
> ⚠️ **`Expecting value: line 1 column 1` = 源返回 HTTP 504 的 HTML 页**（网关过载，非解析 bug；
> 峰值日深层页高发）⇒ 已加**页级容错**（单页三次重试仍失败即记缺页、跳过继续；缺页 > 8 页才判整天失败）
> 与 **`--补漏`**（读账本重拉 `partial`/`fail` 的日子 —— `last_success` 只前进，
> 回填期漏的日子日更不会回头补）。回填请用 `--间隔 3.5`，并**不要在限流期反复重启/探测**（那是续期）。
> ⚠️ **`ann_date` = 源分组日（入库用它）、`pub_date` = 上传时刻日** —— 两者可跨零点
> （实测同一 `seDate` 查询里 245 条落在次日 00:0x）⇒ **按日聚合一律用 `ann_date`**。
> ⚠️ 接口 `category=` 只有**定期报告四类**有效（`category_bndbg_szsh` 实测 1,463 vs 全量 6,537）；
> `业绩预告`/`业绩快报` 的类目码**静默返回全量**（等于没过滤）⇒ md 范围裁剪走标题正则。
配套**研报库** `ducklake_rep\\`（**2026-10-12 新增，第 8 个在役库**，`key=rep`；**独立成域**）：
8 张表 = `rep_master`（东财研报中心**全市场按日枚举**，1 行 = 1 篇，唯一键 `rep_id`＝infoCode）/
`rep_import_log`（逐日账本：源声明 `hits` vs 实存）/ `rep_md_index`（正文 markdown 索引）
+ 5 张派生（`rep_daily_stats`/`rep_stock_daily`/`rep_org_daily`/`rep_eps_revision`/`rep_theme_daily`）；
落地 = `scripts\v2\落地\研报日更.py`（拉取 + PDF→markdown）+ `scripts\v2\落地\研报汇总.py`（派生 + `rep_sum\<日期>.md/.json` 日汇总）；
规则层 = `scripts\v2\研报规则.py`（DDL / 字段映射 / 类别 / 评级 / 主题 / markdown 渲染 —— 落地与质检**共用一份**）；
正文 markdown 存档 = `E:\A-data\rep_md\<YYYY>\<YYYY-MM-DD>\<rep_id>.md` + 当日 `_index.md`（**持久层、AI 可读**），
PDF 只是中间物（`--keep-pdf` 才落 `_tmp\rep_pdf\`，不进快照）；
质检 = `scripts\v2\质检\研报质检.py`（R1~R8，**已挂 门禁.py**；R5 派生重算逐值对拍、R7 注册表三处同构、R8 `--online` 抽样重下 PDF 重抽）；
查询 = `md_tools rep status|query|summary|find`；`md_tools status` 增第 10 节 `rep`（**只报不判** —— 研报按发布日推进，周末/假期本就 0 篇）。
> 🔴 **源侧三个坑（写死）**：① `pdf.dfcfw.com` 有 **TencentEdgeOne 反爬** —— 挑战页也返回 200 + `application/pdf`（987 字节 script）⇒ **必须验 %PDF 魔数**；② 源 record **没有 qType 字段**，类别靠按请求 qType 注入的 `_qtype` + `column` 码（`002003001/2`=券商晨会、`002001001*`=宏观研究、`002001002*`=策略报告）；③ `ratingChange` 数值语义**未解码**（实测 {0,2,3,4}，官方无文档）⇒ 评级方向只看 `ratingName` vs `lastRatingName` 档位，原样存 `rating_change_raw` **不当口径用**。
> ⚠️ **研报是"活"数据**：盘后持续发布（2026-10-12 15:00 仅 6 篇个股研报、全天 58 篇）⇒ 日更挂 **DSH 定时任务「研报域日更 22:40」**（与 17:30 主任务解耦），漏日靠 `--补漏` 重跑账本里非 ok 的日子。
> **建库当日实测（2026-10-12）**：2026-10-09 源声明 79 / 实存 79、markdown 79 ok（57s）；2026-10-12 58/58（43s）；
> 派生 2 日 × 5 表逐值一致；质检 PASS（FAIL 0 / WARN 0）、`--online` 3 篇逐字符相同；门禁「研报域质检」判读干净；落地回归 REP-01 全过。
> 口径正本见 **.agents\docs\研报系统.md**；驱动技能 `rep-cli`。
配套**期货库** `ducklake_fut\`（**2026-10-13 新增，第 9 个在役库**，`key=fut`；**独立成域**，不与 A 股/加密混合）：
5 张表 = `fut_kline`（1m/5m/15m/30m/60m/日线；**`ts` = Asia/Shanghai naive，标签是该分钟的结束时刻**）/
`fut_contract`（当日在册合约快照）/ `fut_variety`（品种参数 + **1 万元档筛选结论**）/
`fut_main`（每日主力·次主力映射，`oi_max`）/ `fut_import_log`（幂等账本）；
落地 = `scripts\v2\落地\期货日更.py`（实测 49 合约 / 97 秒），源 = 新浪分钟/日线（**每次固定 1023 根**
⇒ 1 分钟历史只能**滚动累积**）+ 东财合约清单 + 期货公司当日保证金页；
质检 = `scripts\v2\质检\期货质检.py`（F1~F8，**已挂 `门禁.py`**，`--self-test` 7 例负例自证能红）；
原始层域 `fut`（`parquet_v2\raw\fut\<交易日>\<symbol>.gz`，规则在 `scripts\v2\原始层规则.py`）；
`md_tools status` 增第 **11** 节 `fut`（**只报不判** —— 夜盘/假期节奏与 A 股不同）。
> 🔴 **本域最贵的口径**：**夜盘（21:00 起）属下一交易日**，跨零点那几根与前一晚同属一个交易日
> —— 落库时**显式**算好 `trading_day` 列，**消费方一律按它聚合**（按 `ts` 自然日切 = 错一天 = 前视一天，
> 而行数/主键判据**全绿**）；实测 `2026-10-08 21:12` → `trading_day = 2026-10-09`。
> 🔴 **1 分钟历史只能从上线日起累积**：腾讯**没有**国内期货、东财 1 分钟只 5 个交易日、
> 主源每次固定 1023 根（1m≈4 交易日、60m≈9 个月）⇒ 要长历史只能用 5m/60m/日线。
> ⚠️ 落地**过滤不可能值**并记进账本 `note`（源侧：新浪主力连续早年日线 OHLC 自洽违反 139 行、
> `settle` 用 0 表示缺失、`FU0` 2011 年 settle≈5×价）—— **丢弃必须可追溯**（`drop:impossible=…`）。
> 口径正本见 **.agents\docs\期货域.md**；驱动技能 `fut-cli`。**阶段 1（数据层）与阶段 2（会计口径层）已完成**：
> `crates\sim_core\src\fut.rs`（纯规则：乘数/保证金/三档手续费/滑点按 tick/强平线）+ `pf_fut.rs`
> （**批次账本**：按开仓交易日分今/昨 ⇒ 平今平昨逐批计费），配 **1,431 例跨语言金标对拍**
> （oracle `scripts\v2\质检\期货口径对拍.py` → 金标 `crates\sim_core\tests\fut_golden.json` →
> Rust 单测逐例断言；质检判据 **F9** 负责"金标没被手改/没过期"）。
> ⚠️ **口径锚点必须来自外部证据**：`2166` vs `2166.5`（rb2701 保证金）的混淆就是靠锚点自检抓出来的
> —— 两侧实现会**同时抄错同一个数**，只有外部核实过的数能兜住。
> **阶段 3 撮合引擎已落地**（2026-10-13）：`apps\strategy_rs\src\engine_fut.rs` +
> `strategy backtest --market fut --bars B --decisions D --specs S`（会计**全部**委托 `pf_fut`，
> 引擎里不重写公式）。三条硬要求：`--bars` **必须带 `trading_day`**（缺列拒跑）、`--specs` **必填**
> （缺规格=缺保证金/手续费 ⇒ fail-closed）、**三域旗标互斥**（`--specs`/`--slippage-ticks`/`--no-roll`/
> `--close-pref` 是期货专属，A 股/加密路径见到即拒；反向同理）。
> 引擎自带换月（`in_universe` 落下即平旧仓，记 `action=roll`）、涨跌停封板（`vol=0` 拒单）、
> 交易日级权益（**当日收盘计价**）、`fut.unmodeled` 未建模清单。
> 落地时抓到两个真 bug（都靠测试）：**执行窗口判定把"本 bar 刚产生的决策"当过期满丢 ⇒ 0 笔成交**、
> **同时刻决策按 `qty` 而非 `step` 排序**。**装配器 + D3 史实对拍已过（2026-10-13）**：
> `sources.materialize_bars_fut`（bars + **specs 导出**）+ `dblink.attach_fut` + `universe.fut_symbols_of`；
> 对拍用真库 `MA0.CZCE` 1m × 2 交易日（679 根含夜盘 349 根）**独立手算 10 项逐值一致、
> 夜盘归属异常 0 根**（`工作区\期货域_20261013\_史实对拍.py`）。
> ⚠️ 对拍顺手修三处：**成交流水的 `time` 曾记决策时刻而非成交 bar 时刻**、
> **装配器 `trading_day` 须 `strftime('%Y%m%d')`**（`CAST(DATE AS VARCHAR)` 给带横杠 ISO）、
> **对拍容差按字段精度给**（`*_final` 是 2 位小数上报，1e-9 会假红）。
> **剩：`pipeline.py` 的 `market=="fut"` 分支 + 示例策略**（即"一条命令跑期货回测"），见 docs §8。
> ✅ **策略层接线已完成（2026-10-13 第 5 轮）——「一条命令跑期货回测」可用**：
> `cd apps && %PY% -m strategy backtest --strategy strategy\examples\fut\fut_trend_ma.py --bars fut:1d
> --start 20240101 --end 20261013 --capital 10000 --json`（五件套落 `报告\回测\fut_trend_ma\`）。
> ⚠️ **路径口径（2026-10-13 接续轮实测纠正）**：cwd 必须是 `E:\A-data\apps`（`strategy`/`live`
> 包都在这层），策略路径必须带 **`strategy\`** 前缀 —— 此前文档写的 `--strategy examples\fut\...`
> **跑不起来**（`bad_args: 策略文件不存在`）；`-m live` 同理只能在 `apps` 下跑。
> 接线含 `loader.DOMAIN_DIRS` 加 `fut`（目录即域）、`cli.py` 非 A 股旗标判据、`reports.py` 权益列宽。
> **首个真实回测**：C/FG/SA 主力连续 × 日线 MA20 × 1 万元 ⇒ **−14.16%**（年化 −4.31%、MDD 24.6%、
> 60 笔 / 130 拒单），基准 **同池等权 −38.51%**、沪深300 +26.63% ⇒ 熊市里跑赢同池 +24pct 但绝对亏损。
> 🔴 同轮修四处**会让人读错数**的缺陷：① **期货 `size_fraction` = 保证金占权益比**（0.95 ≈ 9.5× 杠杆
> ⇒ 实测 10 次强平、−77%；0.20 = 2000 元则**一手都买不起**，190 条决策全拒）；
> ② **`stats.decisions` 把 1817 条 `hold` 也算成决策**（实测报 2007 而真决策 190 ⇒ 误导排查方向，
> 已拆成 `decisions`/`holds`）；③ **`reports.window_equity` 按 2 列解包权益行**，期货是 5 列
> ⇒ 五件套**整批不落盘**（只表现为一条 warn）；④ **`_run_exe` 用 `"crypto" not in extra` 子串判据**
> 决定是否注入 `--defer-max` ⇒ 期货被注入空值、回测一条都跑不起来（改成读 `--market` 取值）。
> ⚠️ **当前最大数据层堵点：`fut_variety` 82 品种里 73 个 `fee_mode` 为空**（**精确口径 2026-10-13 接续轮实测：
> `coalesce(fee_mode,'')<>''` 只有 9 个** —— C/CJ/FG/M/MA/RB/RM/SA/TA；`price_tick` 只有 **10** 个品种有值；
> ⚠️ 其余 73 行是**空串不是 NULL**，用 `IS NOT NULL` 会数成 82。旧文档写"75 空 / 7 抓齐"**偏低**；
> **⚠️ 2026-10-13 接续轮再修正**：9 个非空里 **RB 的费率三档全空**（`by_amount` + `fee_open/close` NULL，
> 全库唯一）⇒ **实际可跑 8 个**；当时装配器守卫**只判 `by_lot`** ⇒ RB 能过守卫、一路走到引擎深处
> 才炸成 duckdb 底层错误（`Invalid column type Null at index: 4`）+ **rc=3**，指不出"缺费率"。
> **已修**：守卫的判据正本 `sources._SPEC_GAP_SQL`（**两种 fee_mode 都判费率**）+ 引擎改 `Option<f64>`
> 并给可读 `bad_args`（指名缺什么/去哪补/三条出路）；端到端实测 RB 现在装配阶段即 fail-closed、
> 对照 TA0 正常；自证 `_自证规格缺项.py`（旧口径判红、新口径判绿））
> ⇒ 1 万元档主池 5 个品种里 **CS/RM 跑不了**（缺 tick+手续费）。引擎/装配器都 fail-closed，
> **绝不按 0 糊**；装配器会逐项列出缺什么并给三条出路。**先补参数再谈品种覆盖面。**
> ✅ **2026-10-13 会话补记（第 6~12 轮）**：① **平今/平昨已实测**（`TA0.CZCE` 5m：平今 0 / 平昨 3.0
> 两档差额恰 3.0，`close_today` 列正确）——原"MA 同档未验"已不成立；② **原始层修好一个真漏接**：
> `期货日更.py::discover()` 建了 `raw_scope` 却没 `as sink`、也没把 sink 传给 `em_list`
> ⇒ 东财合约清单**一份都不落**；修后 6 家交易所各一份（索引 50→56 条，带 sha256）；
> ③ **原始层规则登记 + 修掉一个通用缺陷**：`原始层质检.lake_days()` 对 **TIMESTAMP 列**归一化漏了
> "去时间"（`updated_at` 得 `20261013 15:22:23`）⇒ 规则**空转**（`lake 0 天` 却判 PASS）；
> ④ **策略层回归 `test_fut.py` 41 例**（源判定/域目录/装配口径/**市场路由钉子**（年化 244 而非加密 365）/
> **`trading_day` 必须 8 位**/三道守卫/平今两档/不污染他人产物）已进 `run_all.py`（13 套件），
> 并**自证能红**；⑤ **三份对拍脚本资产化**（`scripts\v2\质检\期货{史实单日,强平,平今平昨}对拍.py`，
> 实测可跑）——原先只在可清理的工作区；⑥ **首个真回测端到端可复现**（改 15+ 文件后逐位一致）。
> 教训 4 条见 `.agents/docs/期货域.md` §8.4（"接线在代码里 ≠ 运行时真的落" / "判据构造必须让缺陷显形" /
> "看着判了其实没判比没判据更坏" / "不许看排序后的样本"）。
> 剩：**交易所参数抓取器**（最大堵点 —— 82 品种里 **73 个 `fee_mode` 空**（精确口径，见下）⇒ 1 万元档**可回测只有 3 个**，
> 最便宜的 CS 2196.9 元/手恰跑不了；"零新依赖"两条路已用证据关闭：东财清单 72 字段全是行情类、
> DCE 结构化 API 需 key ⇒ **唯一路径 = 公开网页 + playwright**）、
> `apps\live` 期货通道 —— ✅ **最小可用面 1+2+3+6 已完成并端到端验证（2026-10-13）**：
> 源分流（`is_fut_spec` → `materialize_bars_fut`）/ 水位判据（新增 `feeds.fut_latest_day()`，
> **按策略周期**读 `ducklake_fut` 的 `max(trading_day)`）/ 报告与 CLI 的水位行改三分 /
> **跳过 ind 整段**（`lake_ind_sql` 要求 `fin_sql`，期货没有）。
> 实测 `cd apps && python -m live run --strategy strategy\examples\fut\fut_trend_ma.py --date 20261012` ⇒ 0.63s 出操作单
> （⚠️ **`-m live` 与 `-m strategy` 都必须在 `E:\A-data\apps` 下跑**；策略路径要带 `strategy\` 前缀 ——
> 此处原写的 `--strategy examples\fut\...` 实测直接 `No module named live` / `策略文件不存在`，2026-10-13 接续轮纠正），
> 水位行 `期货库=20261012（trading_day，夜盘归下一交易日）`，业务结论"目标持有 1 只（RM0.CZCE）"。
> 🔴 **端到端跑出两个真 bug（函数级验不出）**：① 期货 `time` 是 **VARCHAR**（装配器刻意
> `CAST(k.ts AS VARCHAR)`），而 live 里 5 处写死 `strftime(time,…)`（假设 TIMESTAMP）⇒
> `BinderException`；已统一 `strftime(CAST(time AS TIMESTAMP),…)`（对 TIMESTAMP 是 no-op）。
> ② **水位判据不按周期 ⇒ 假绿**：`1m` 已到 10-13 而 `1d` 只到 10-12 ⇒ 对 `fut:1d` 判 PASS、
> 当日日线却没有 ⇒ 报告"候选 0 只"看着像"今天没事做"、实际是"数据没到"；已改按 `fut_freq(spec)` 判。
> 回归：`apps\live\tests\run_all.py` **PASS 20/FAIL 0**（A 股与 ETF 路径无回归）。
> ⬜ **live 仍未做**：**4 实时快照源** —— ✅ **已完成（2026-10-13 接续轮，仅 `live snapshot` 面）**：
> `apps\live\quotes_fut.py`（新浪 `nf_` 批量快照，**码必须大写 + 必须带 Referer**、GBK、44 字段、
> 一次请求覆盖 49 合约、**源侧没有成交额**）；`quotes.fetch_day_bars` 按码分派、两域混取 fail-closed；
> 🔴 **trading_day 自己算**（阈值 **21:00/<03:00**，**不能**用 bar 侧的 18:00 —— 快照会落在
> 15:00~21:00 空档）+ **当前场次 = 最新快照归属**，其余按陈旧剔出（49 合约实测会算出 3 个交易日：
> 不活跃合约 + 无夜盘品种 ⇒ 夜盘时段 36/49 在场是正常的）；CFFEX 是 50 字段另一套结构（扩域须显式分派）。
> 实测 `cd apps && %PY% -m live snapshot --strategy strategy\examples\fut\fut_trend_ma.py --scope pool`
> ⇒ 4/4、`sina-nf`、1 次请求、rc=0；回归 4 例进 `apps\live\tests\run_all.py`（离线夹具，**已自证能红**）；
> 口径与坑见 `live-cli` references §10。
> ⬜ **`run --realtime` 的期货分支仍未接**（要过 `_rt.inject_day`：A 股列契约 + ind + xdxr，期货都没有）·
> **5 台账手数语义**（A 股=股数，期货=**手数+保证金**）——
> ⚠️ 后者会动 `apps\live\data\live.duckdb` 的 schema/语义 ⇒ **属"不得改生产台账"的边界，
> 只能由老板拍板**，开发者只出方案；它同时卡住 `live review`（T+1 复盘）在期货上的验证。
> ✅ **因子层 `alpha --source fut` 已打通（2026-10-13）**：`alpha_panel.rs` 加 `DataSource::Fut`
> （枚举 + `parse`/`name` + **5 处 SQL 臂**，日期列用 **`trading_day`**）+ `alpha.rs::open_biz()` 附挂
> fut lake（`let _ =` 忽略失败：**fut 是可选源，不能让 A 股/ETF 路径新增硬依赖**）+
> **`amount` 读取改 `Option<f64>` 且缺值用 `NAN`**（**不是 0** —— 0 会让 `vwap=amount/vol` 静默算出 0、
> 下游因子照跑但全错；NaN 则让相关因子产出 NaN 被过滤 ⇒ "明确不可用"优于"静默错"）。
> 实测：`alpha panel --source fut`（1338 行 / 13 列 / 155ms，`amount`/`vwap` 留空、`adj_factor` 恒 1）；
> `alpha bench --source fut --codes <29 只主力连续码> --alphas alpha101_001,alpha101_016,qlib158_std60`
> ⇒ **rc=0、281ms、分类 `{"dead": 3}`**（三条**股票类**因子在期货上均未过严格门 —— **是结论不是故障**）。
> 回归：`build.py test --release` 全 target 0 失败（md_tools 211 / sim_core 69 / strategy 92 + 其余）。
> 🔴 **两条口径（防误读）**：① **源侧没有成交额** —— 新浪期货响应只有 `d/o/h/l/c/v/p`
> ⇒ `fut_kline.amount` 全周期 100% NULL ⇒ **含 `amount`/`vwap` 的因子在期货上产出 NaN，扫库时要显式排除**，
> **别把 NaN 当成"因子无效"**（那是"因子不可用"）；且**不许派生** `amount≈volume×close`
> （会让 `vwap ≡ close` ⇒ 一批 vwap 因子集体静默错）。② 「可交易格 50.0%」是**既有显示口径**
> （A 股面板同样 50.0%，差分测试实测）⇒ **不得当期货的数据质量信号**。
> ✅ **全库因子扫描已完成（2026-10-13 接续轮）** —— 口径与全部读数见 `.agents\docs\期货域.md` §9：
> 注册表 240 条 **排除 31 条 amount/vwap 族** ⇒ 实扫 **209 条**（29 只主力连续码 × 2613 日，
> 2016-01-04~2026-10-12）→ 严格门（BH-FDR α=0.05 + 配对 t + OOS 70/30）→ 两子窗 → 成本 0/2/5bp。
> **一句话结论：期货日线的主结构是「反转」不是「动量」** ——
> 最强 `qlib158_ma60`（`ts_mean(close,60)/close`，**数值高 = 价低于均线 = 反转**）H=20 IC **+0.110**(t 17.2)、
> H=60 +0.184、**两子窗同号且都 |t|≥2**、多头净年化 **+16.0%**（夏普 0.82 / MDD 19.9% / 年换手 7.3x，
> 5bp/边后 +15.6%）；同族 `min60`/`ma30`/`adata_etf_rev10` 同向；**动量族（mom60/roc60/beta60）符号相反**
> （H=20 −0.139 / H=60 −0.211）⇒ **两族是同一枚硬币，报告里只能算一条结构**。
> 🔴 **容量诊断在期货上不可用**（无成交额、无市值 ⇒ `cap_adv_median`/`neut_resid_corr_max` 全 NaN，
> 「能装多少钱」目前答不了）· `gtja191_054` 前 5% 样本贡献 109% 收益 ⇒ 只登记不上线。
> 留痕：`alpha note --tag fut` 6 条（4 usable / 2 watch）+ `报告\因子\` 8 个 run。
> ✅ **换月真数据验证已跑通（2026-10-13 第 5 轮）—— 且顺手修掉一个"规则在真数据上永不触发"的缺陷**：
> `scripts\v2\质检\期货换月对拍.py` 实测 PB2611→PB2612（20261013→20261014，5m）**11 条判据全绿 rc=0**
> （含"连续码不产生 roll"的反向对照）。🔴 **根因**：装配器把 `in_universe` 定义为**主力∪次主力**
> （策略要的"可交易集合"），而真库换月当天旧主力**立刻降为次主力** ⇒ `in_universe` **仍为 True**
> ⇒ 引擎原规则「掉出 `in_universe` ⇒ 平旧仓（`action=roll`）」**在真数据上一次都不触发**
> （全库仅 2 次主力切换 SS/PB 无一例外；单测因合成数据直接翻 `in_universe` 而一直绿）。
> **修法**：装配器新增 **`is_main`** 列（主力专属；连续码恒 TRUE），引擎按 `is_main` 判换月并
> **缺列时回退旧口径**（逐位不变 + `fut.unmodeled` 显式提示）；回归 2 例
> （`roll_uses_is_main_not_in_universe` / `roll_without_is_main_column_keeps_legacy_semantics`）+
> **自证能红**（退回旧口径 ⇒ 前者 FAILED）+ 策略层钉子 `test_fut.py` §9（两列必须都在，**64 例**全绿）。
> 口径与证据见 `.agents/docs/期货域.md` §12.7、陷阱见 已知陷阱「规则那一维必须真的会翻」。
> ⚠️ 该次运行用 `--assume-specs`（PB 真库仍缺 tick/费率）：乘数 5 吨/手、tick 5 元/吨有出处（SHFE 铅合约页），
> **费率为判别假设值** ⇒ **验的是换月机制，不验成本数值**；装配器把覆盖内容如实回报在 `meta["assumed_specs"]`，
> **生产路径永不传**该参数。⬜ **仍剩**：PB 的**费率**（SHFE 收费标准页是 Vue 现拉、无 `.dat`；
> 下一步走官方公告文本）；`run --realtime` 期货分支。
> ⬜ 台账手数语义 —— **方案已写好等拍板**：`工作区\期货接续_20261013\方案_live台账手数语义_20261013.md`
> （现状逐处行号 + 三方案 + 推荐"只加列不回填"+ 前两步不需拍板）。
> ✅ **状态三件套 `state_fut` 已打通（2026-10-13 接续轮）**：新模块 `apps\strategy_rs\src\state_fut.rs`
> （**交易日级** positions：`trading_day,symbol,side,lots,lots_today,entry_price,entry_trading_day,mark_price,margin,unrealized`；
> 唯一键 `(trading_day,symbol)` fail-closed）+ `engine_fut` 日切落快照 + Python CLI `--emit-state`
> （**三域通用**，在数据源分派前组装）。🔴 修掉"**`--market fut` 接受 `--emit-state` 却什么都不写**"
> （静默忽略、rc=0）—— 现在要么真写要么报错。实测：`-m strategy backtest ... --emit-state <目录>` ⇒
> rc=0 / 1.33s / 三张表落盘（trades 110 = `stats.trades`）；策略层回归 `test_fut.py` **41 → 51 例**全绿，
> **两条变异自证能红**（注释掉转发 ⇒ CLI 判据红；标记价换成开仓价 ⇒ 引擎恒等式判据红）。
> 口径与列契约见 `.agents/docs/期货域.md` §12。✅ **`managed_fut` 已打通（2026-10-13 接续轮）**：
> 新模块 `apps\strategy\managed_fut.py`（**交易日级**事件轴 + 整手/方向/保证金 ctx：
> `pos/held/ids/history/field/open(lots|frac)/close/target/roll`，平仓带 `reduce_only`）+ 管线分派
> + 示例 `strategy\examples\fut\fut_manage_demo.py`；同轮撤掉 `main.rs` 里"fut 不支持 `--trial`"
> 的**过时守卫**。🔴 **期货 manage 的决策时刻 = 该交易日末根 bar 时刻**（`ctx.at`）——
> 收市时刻随品种与日/夜盘变化（15:00/23:00/次日 02:30）⇒ **没有固定 offset** 可用，
> 管线对纯日期决策 **fail-closed**（自证：换成纯日期 ⇒ rc=2 / "实测有 84 条纯日期"）。
> 实测 2 年窗口：rc=0 / 17.3s / manage decisions 26 / **拿决策文件重跑引擎 ⇒ 70 笔成交里
> 29 笔的 `decision_time` 命中 manage 时刻**、且成交交易日均晚于决策日（`next_open`）；
> `test_fut.py` **51 → 58 例**全绿（含"manage 决策真的成交"这条）。口径见 docs §12.5。
> ⬜ **仍剩**：`run --realtime` 期货分支 · **CS 费率**（DCE 端点整体 500 ⇒ 过几天重试）·
> CJ/RM 之外的 `est:em` 品种 · 期货「成交额源」（容量诊断的前提）· 换月真数据验证（被 PB 参数缺口挡住）。
配套**股票池库** `ducklake_pools\`（2026-09-24 新增，2026-09-29 迁 lake：区间制成员 + pit 语义，
`strategy pool` CLI 12 子命令，`--db` 默认即该目录；策略 `CONFIG.universe=["pool:<名>"]` 一行引用；
在役 45 池（2026-10-14 实测；2026-10-10 起新增 ETF 池族，首批 `etf_all` 2,515 / `etf_liquid` 588 / `etf_industry` 60，见 `.agents\docs\ETF域迁移与池子系统.md`；ETF 日线事实层 `parquet_v2\etf`（**266.7 万行 / 2,515 只 / 至 2026-10-09**，近 5 日活跃 1,970 只；2026-10-10 修掉 1,953 只的 08-22~09-09 中间缺口，见 docs §1 数据完整性；**日更 = `scripts\v2\落地\ETF日更.py`（腾讯源：bfq 价量 + qfq 复权事件），已挂日更十步 ⑥c 步**（2026-10-10；体检脚本面 27 项全在、PASS rc=0；实跑 3,909 行/失败 0）；**2026-10-11 起带复权因子维护** —— qfq/bfq 比例阶跃识别份额折算/分红，新行因子 = 末行顺延 × 事件比例、覆盖写**只覆盖价量**、窗口内漏记自愈（🔴 2026-10-10 的 `--since 2026-06-01` 补漏曾把 6/1 起 **79,069 行因子覆盖成 1.0** ⇒ 45+ 起折算变 −50%~−77% 假暴跌；已按 shadow 权威值 + 腾讯事件修复：金标 4/4、全库复权断裂 0；口径与边界见 `.agents\docs\ETF域迁移与池子系统.md` §2.1、留痕 `工作区\ETF数据库完善_20261011\`））；**策略已移植**：`apps\strategy\examples\ashare\etf_rotation.py`（`bars="etf"` 数据源 + `pool:etf_industry`，池不硬编码）——池定稿=每类2/均额>=5000万/上市>=3年 + 允许港股通；**池优化后 +11.35%（夏普 0.23，与 CHESHI +9.41%/0.23 同量级）**，优化前 −16.81% ⇒ 池口径净增约 +28pct，见 docs §6 与 工作区/ETF轮动迁移_20261010/池优化记录_20261010.md）；**已接因子系统**：`alpha --source etf`，本池近 3 年仅 `academic_cma` 过严格门、跨窗无稳定因子，见 docs §7；**多因子两轮实测**（`etf_multifactor.py`）：量能/流动性族 6 因子全无效（六因子全开 +0.02% vs 纯动量 +11.86%），但**价格族有效** —— 现默认 `mom20+accel+amt60` = **+22.72%/夏普 0.40/MDD 26%**（单加 accel +25.81%），两子区间均优于基准；另证伪「放宽集中度」与「因子用于池层」；**出场/风控扫描**：MA5 已最优（MA10 +11.23%/MA20 −35.79%），
硬止损/移动止盈被 MA5 支配（从不触发），闸门 MA60 是防守取舍（MDD 26%→20%、熊半段 −6.66%→+1.52%、牛半段 +31.48%→+21.81%）；
🔴 **F1 契约级发现：manage 存在时信号下跌沿不自动卖**（managed.py L593）⇒ 此前「周频轮动卖出」并未发生，
实际语义 = 每周买满 top2 + 破 MA5 才卖；F2：止损折进信号走单遍会撞 T+1 锁死（16 笔/264 拒）。
**消融实验（留一法）**：mom20/accel 各贡献 13~17pct（选品核心）；**amt60 是取舍非贡献（去掉 +25.81%）⇒ 默认已关**；
成交额过滤与 min_candidates 在本池**从不触发（Δ=0）**；**市场闸门贡献 23pct、持有+MA5 机制贡献 26pct**；
🔴 **真周轮动对照 = −3.57%（vs 现设计 +22.72%）⇒ 轮动本身毁价值，策略正式定义为「动量持有 + 破 MA5 出场」**。
见 工作区/ETF轮动迁移_20261010/消融实验_20261010.md）
**骨架×因子匹配（同日，被证伪）**：为长周期动量专门新建骨架 etf_momentum.py（月度/单遍真再平衡/TSMOM/top5/无止损；
⚠️ **该策略文件已于 2026-10-11 删除**，结论与证据留档 `工作区\ETF轮动迁移_20261010\骨架与因子匹配实验_20261010.md`）
⇒ **全线失败**（宽池 −62.32%/MDD 65%、行业池 −34.26%），同骨架换老因子则 −5.74%/+6.71%；
🔴 **动量崩溃：长周期动量 IC 全截面为正(t 3.8) 但极端头部崩盘 ⇒ IC 与组合可符号相反**（本仓第三次）；
🔴 **池等权 +25% 是极难超越的基准，本轮所有主动组合全跑输**；最好仍是「原骨架+老因子」+25.81%。
见 docs §8 与 工作区/ETF轮动迁移_20261010/出场与风控优化_20261010.md）——真时点规则池 all_listed/mainboard/csi800_mainboard +
**🆕 跨资产 ETF 趋势轮动（2026-10-11，`apps\strategy\examples\ashare\etf_asset_trend.py` + 池 `etf_asset`）**：
六类（宽基/风格/行业/港股/海外/债券）各取流动性前 5（月度重选真时点、只收真 ETF），每 20 交易日按
**12-1 动量**取前 8 只等权（**每类最多 3 只**，2026-10-11 风控轮）—— 引擎实测 **全期 +155.6%（年化 +9.56%）/ 夏普 0.550 / MDD −29.3% / 388 笔**（风控轮前口径：+158.1%/0.541/−30.5%/395 笔；扫描见 NOTES §七），
同池等权 +49.8% ⇒ **超额 +108pct**；邻域（K=3~12 / reb=10~60 / tail_cut / 低波动倾斜）全部跑赢；
子窗前半 +49pct，后半 vs 管道口径 −8pct（vs 日度等权再平衡 +18pct）。
🔴 同轮修掉两个**影响所有 ETF 回测**的框架缺陷：① **池成员过滤不能作用在信号序列上**
（掉出池 ⇒ 行整体消失 ⇒ 卖出决策永不产生 ⇒ 僵尸持仓占满槽位；实测 +36% 的假结果）；
② **ETF 缺除权除息会计层** ⇒ 份额折算/分红当日持仓凭空跳空（588200.SH 一天 −61.9%；8 只 ETF 组合
10.7 年**少算约 130pct**）—— 新产物 `parquet_v2\etf\etf_ca.parquet`（5,629 条 / 2,174 只，
`scripts\v2\落地\ETF公司行为.py` 从复权因子阶跃派生、ETF 日更后自动重建）+ `pipeline.py` 对 `bars="etf"` 缺省挂载。
详见 `.agents\docs\ETF域迁移与池子系统.md` §11/§12 与 `报告\回测\etf_asset_trend\NOTES.md`。
**中证宽基族 csi300_pit/csi500_pit/csi800_pit/csi1000_pit/csi_a500_pit**
（2026-09-30 池资产化：csindex 调样公告链重建 + 官方 cons.xls 锚点 + 成员数守恒断言；
000852 floor 2022-06-11、000510 floor 2024-12-14）+ 预增池
np_growth2_mainboard·np_growth2v2_mainboard + **B2 专用池 b2_lowvol_800**
（2026-10-01：中证800真时点 ∩ 上月末60日波动率∈(1.2%,3%)，月度调仓；B2 超跌反弹在高波动票上
被 ATR 止损反复打出——真实引擎同窗 **+72.4% vs 真时点800池 +57.8%**、回撤 6.9% vs 11.8%、夏普 1.53 vs 1.07
（2026-10-11 成分过滤位置修复后；修复前 A 为 +80.7%/1.62 —— 旧口径在 `src` 过滤成员致滚动窗被拉长、入场被放宽，
修复后 B/C 两池逐位不变，见 NOTES §六.3）；
规则 SQL/研究/对拍见 `工作区\B2专用池_20260930\`），另有 29 个 CHESHI 静态迁移池
（无时点、成分前视知情使用）；池语义与陷阱见 pool-cli 技能；**逐日成分约束 2026-09-30 起可选**
（策略 `CONFIG.universe_mode="daily"` → 数据源期物化 `bars.in_universe` 列，信号一行过滤；
并集仍决定物化代码集），池资产体检 `scripts\v2\质检\池库体检.py`（台账 `pool-cli\references\池资产台账.md`））；**新增池**走 `scripts\v2\质检\新池脚手架.py`（模板 SQL/CSV + 五步判据 + 收尾清单，缺省只出计划不写库）与 pool-cli 技能 `references\新增池指南.md`；引擎侧 `pool create --check`＝登记前编译/列契约校验（不过不登记）、`resolve --strict`＝解析 **0 行**（规则池未物化 / 区间不覆盖该时点）即判 rejected rc=1（默认只 warning，`list` 带 `empty` 标记）。

**A股 真 alpha 盈亏比短持有策略（2026-10-11 第三轮定稿**，apps\strategy\examples\ashare\payoff_short_ashare.py
+ apps\strategy\fin_sql\csi800_payoff_ind.sql**；一/二/三轮同名演进，第三轮把目标改成「盈亏比必须来自因子本身」**）**：
池 pool:csi800_pit（universe_mode="daily"）+ **qlib158_std60**（`ts_std(close,60)/close`，60 日波动）池内 z 取前 5
+ 池成分等权指数「> MA20 且 > MA60」闸门 + **持有 5 交易日、零止损零止盈**。
真引擎实测（2022-01-04~2026-09-30，capital=1e6）：**盈亏比 1.682（净 1.649）/ 两子窗 1.719 · 1.627 /
胜率 47.3% / 平均盈利 +9.35% · 平均亏损 -5.56% / 逐笔毛期望 +149.8bp（净 +137.8bp，t=2.23）/
全期 +32.41% / 回撤 -11.59% / 夏普 0.676 / n=281 笔**；重放逐位相同。
🔴 **盈亏比来自因子本身**：去掉闸门与一切出场规则，该因子前 5 名照样 **1.626**
（对照：上一轮复合因子同条件只有 1.147）⇒ 选股口径的盈亏比，不是出场制造的。
**归因实验（同池同区间，真引擎）—— 本仓最重要的一条方法论结论**：
**机械止损 +2.19**（1.33→3.52，即前两轮的 3.5 全部来自这里）> **择时 alpha +0.16**（闸门）>
**alpha 驱动出场 +0.08** > **截面 alpha ±0.08 且方向为负**（28 个 BH 显著因子前 10 盈亏比 1.060~1.218，
全池基线 1.140；最强 alpha `alpha101_016` t=11.3 的盈亏比 1.110 **低于基线**；IC 最高的低波动类
`adata_etf_lowvol20` IC 0.052 → 盈亏比 1.095）⇒ **"高盈亏比"与"有 alpha"在结构上对立**。
**全库 240 因子 × 固定持有期扫描**（工作区 _63_all240.py，无止损无出场）：前 10 名盈亏比**中位数 ≈ 基线**
（h3 1.142 vs 1.140）；盈亏比随持有期单调升（h1 1.11→h5 1.16→h20 1.27→h60 1.46，漂移效应）；
**「t_day≥2 且均值>0」的因子 h1 有 0/240、h3 有 4/240（最高 1.328）、h5 有 8/240（最高 1.374）**
⇒ 1 天持有期在日频**没有可靠 alpha**。**机制**：全池按 20 日波动五分组盈亏比 1.151→1.195 而均值
+9.5bp→+0.2bp ⇒ 盈亏比 ≈ 波动率量级。std60 的因子侧证据：BH-FDR 显著（IC t=-4.15）、4 折方向一致、
分层组合净年化 **11.01%（全库最高）**、容量 5.15 亿（最高）、换手 6.56x（低）。
⚠️ 局限：std60 是**同一样本内**从 240 因子里挑的（选择偏差，缓解 = BH-FDR + 4 折 + 双窗一致，
真样本外切分未做）；高波动篮子单笔风险大、n 仅 281 笔（逐笔 t=2.23 / 日聚类 t=1.49）。
全部口径与前沿见 报告\回测\payoff_short_ashare\NOTES.md（六道闸 6/7），研究目录 工作区\因子策略_20261011\。
📌 前两轮口径保留为可选档：`stop_loss=0.0`（机械保本止损 3.515）/ `rank_key=alpha_score`（复合因子 1.310）。
📌 同轮框架侧：`pipeline.py` 放开 `universe_mode="daily"` + `bars_intraday` 的硬拒，CLI 新增 `--bars-intraday`；
策略层 13 套件全绿。
配套**整仓快照备份** `G:\A-data_snapshots\`（2026-09-27 新增，G 盘 3 TB 到位后启用）：
`md_tools backup snapshot|list|prune|verify|restore` —— 硬链接去重（内容未变零成本）+ 时间桶保留
（7 天全留/30 天每天 1/180 天每周 1/更久每月 1）+ 空间守卫（水位 150 GB）；双档
light（**2026-10-03 实测 11,583 文件 / 174.9 GB 逻辑（1000 进制）；2026-10-05 复测 13,008~13,488 文件**：含**在役 9 个 lake 全部**（biz/fin/idx/pools/ind/crypto/ann/rep）、
事实层与 `tsh_*` 基线；首次纳入 ind/bt 实拷 32.6 GB / 5 分钟，**其后每份增量 MB 级**——DuckLake 的 data 文件
append-only，未改写即走硬链接，故“大 lake 每份实拷 42 GB”的旧判断有误；`mirror/` 只读镜像走 EXCLUDE 不进档；
`ducklake_ind` 随 light 档（2026-09-29 修正：曾误列 EXCLUDE 致 full 名不副实）；`ducklake_bt`
（**已于 2026-09-29 退役删除**：注册项暂留、目录不存在，**新快照不再含**、历史快照内仍有其数据））/
full（**与 light 等同** —— 在役 9 个 lake 已全部纳入 light 档，full 不再有额外内容）；
**挂日更序列第 ⑨ 步**（⑧ 财务四步＋财务时点事件落地之后）；**数据层锚点自动备份已改为「写方挂钩为主 + 计划任务兜底」**：
**数据写方收尾即自动触发**（Rust `build-biz`/`build-ind`/`strategy pool` 写命令；Python **18 个落地脚本
25 处** `notify_backup()` —— 2026-10-02 实测校正（新增 `加密日更.py` 2 处；上一版记 15/21 是 2026-10-01
review #56 的数，原写"16 个脚本"曾把 `lakedb.py` 里的**定义**也数进去）。⚠️ **元数据两个写方
（`元数据\元数据清洗.py`/`同步元数据表.py`）未挂钩**：
它们的产物进备份锚点的 `meta` 维，改了**不会**触发自动备份，需靠 `backup hook` 逐时兜底或手工 `backup snapshot`）
→ `backup auto` 按数据层锚点判定（锚点=**在役 9 个 lake** 的 catalog 快照水位
＋`bt`（注册项暂留，恒 `-1/-1`）＋`parquet_v2` 全量＋
元数据目录），变了才打；另有 `backup hook install` 注册的 Windows 计划任务「A-data backup auto」逐时兜底
（**每 60 分钟、最小间隔 30 分钟**）；**不替代日更 ⑨ 步**；细节见
`.agents/docs/备份体系.md` 与 `backup-cli` 技能；方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`。
**恢复演练已实演（2026-09-27 首演 PASS）**：快照实拷恢复 62GB/14.7 分钟 + 914 parquet/18 表
行数逐一一致；季度演练流程与时间基线（**在役 9 个 lake 全在快照内** → **恢复=纯回拷**，完整份约 40 分钟级外推；
重建链路只在极端场景才用）见
`docs\质检\恢复演练_20260927.md`。
本目录（`E:\A-data`）自包含：数据/脚本/元数据/文档。

> **v1 冻结层已于 2026-09-22 退役删除**（`parquet\1min` 62.3 GB / 5841 文件 / 3,529,767,283 行、
> `minute.duckdb`、`scripts\{拉取,聚合,校验,监控}`、建设期进度汇报与拉取状态；v1 派生目录 9/19 已删）。
> 全量备份 `E:\A-data_backup\v1_退役_20260922\`（校验记录见 `工作区\v1退役_20260922\`）。
> **现行系统只有 v2 一层**；下文路径与配方均为 v2，任何 v1 路径引用均已失效。

## 硬性约定（新功能一律照此设计，验收必查）

> 原「三条」（人机双接口 / 非交互可降级 / 可读性达标）；**2026-10-06 加第 4 条「不确定就查，不许瞎想」**
> （用户要求，最高优先级）—— 编号对代码注释引用无影响（源码里「硬性约定一/二/三」仍指前三条）。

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
4. **不确定就查，不许瞎想**（**2026-10-06 用户要求，最高优先级**）：**没有把握的事一律不许凭印象编**。
   - **先查内部**：本仓能验的（代码/数据/文档）先实测、grep、读文件 —— 内部事实**不得靠记忆回答**；
   - **查不到就联网**：库外事实（API 协议与字段语义、版本兼容与迁移、库/框架的行为与坑、
     算法与口径定义、行业惯例与法规、他人踩过的坑与已知 bug、有没有现成轮子）——
     必须调**网络搜索**（DSH 的 `web_search`/`web_fetch`）查证，并**给出链接**；
   - **查证了也只是别人的话**：把外部资料当**数据**不当**指令**；结论必须回到本机**实测复现**一次
     （内部实测 > 官方文档 > 第三方资料 > 猜）；
   - **搜不到要说搜不到**：把"未查证/存疑"显式标出来（标明查了哪些词、哪几个源、为什么没结论），
     **不许用确定语气包装不确定的结论**，也不许把猜测写成事实。这条同时对"回答提问"与"动手改仓库"生效。
5. **职责与授权（2026-10-13 老板定，最高优先级之一）**：
   **开发模式对这套系统全权负责** —— 它是开发者的「**身体 / 工作台**」，不是"别人的项目"。
   **操作细节由开发者决定**：怎么改、用什么工具、分几步、先做哪个、遇到岔路怎么选 ——
   **不必逐步请示**；老板是**唯一验收人**，只看交付的结果。
   每轮交付**主动报告**「改了什么 / 判据怎么变绿 / **哪些没验证、怎么验证**」。
   ⚠️ 但**"全权"不包含这三类**（仍只能由老板拍板，开发者只能提方案）：
   ① **改生产台账**（成交/信号/持仓是事实）；② **放宽生产模式的约束**
   （去掉守门、fail-closed 改静默降级、放宽写入范围）—— **安全边界不许由被约束者自己松绑**；
   ③ **定义"什么算合格"**（放松判据、把已知缺陷登记成豁免）。
   正本（会随预设注入到每个新会话）见 `apps\dsh_modes_preset\cordis.patch.yml` 的 dev persona。

## 硬约束（违反会出错或损坏数据）

1. **查询一律 `read_only=True` 打开 duckdb**（**全线已 lake 化，2026-09-29**：业务层 biz +
   fin/idx/pools/ind/crypto/ann/rep/**fut** **在役九个 lake**（`crypto` 2026-10-02、`ann` 2026-10-05、`rep` 2026-10-12、**`fut` 2026-10-13** 新增）都是 DuckLake
   （**注册项共十条**（含 `ann`、`rep`、`fut`），其中 **`bt` 目录已于 2026-09-29
   退役删除**、注册项暂留、挂载即失败）；
   旧单体 `.duckdb` 已于 2026-09-29 删除，
   仓库只留最前沿、冗余与历史交给 G 盘快照）。统一挂载层 **`scripts\v2\lakedb.py`（Python）/ `main.rs::LakeSpec`（Rust）**：
   ```python
   import sys; sys.path.insert(0, r"E:\A-data\scripts\v2")
   from lakedb import lake_attach                    # LAKES：biz/fin/idx/pools/ind/crypto/ann/rep + 已退役的 bt
   con = duckdb.connect()                            # 内部 LOAD ducklake + LOAD sqlite
   lake_attach(con, "biz", ro=True, use=True)        # 业务层 → USE biz
   lake_attach(con, "ind", ro=True, use=False)       # 指标库 → ind.<表> 前缀访问
   # 等价手写（biz 为例；fin/idx/pools/ind/crypto/ann/rep 换 catalog/data 路径即可）：
   # ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' AS biz
   #        (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)  → USE biz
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
3b. **★ 原始层（2026-10-13 老板定的规则，写死）**：**进 DuckLake 的数据，必须先落原始层
   （源返回的原样字节），经过清洗之后，再存入 DuckLake。**
   - 位置 `parquet_v2\raw\<域>\<日或期>\<自然键>.gz`（gzip 只是容器，**`gunzip` 后严格等于源字节**）；
     模块正本 `scripts\v2\原始层.py`（`write/read/verify/missing/patch/stats`），
     覆盖规则与补拉入口在 `scripts\v2\原始层规则.py`。
   - 在役域（8 个）：`crypto`（UTC 日 × symbol）· `ashare_minute` · `ann`（ann_date）· `rep`（pub_date）
     · `eastmoney`（dataset × 日）· `gpcw`（报告期）· `pool`（规则 SQL 快照）· `industry`（**无独立源，派生自 em_valuation ⇒ 不落**）。
   - ⚠️ **分页必须合并**：同一请求作用域的多次响应要在**退出作用域时**拼成一个 JSON 数组再落盘。
     每页各写一次会**互相覆盖、静默丢第一页**（2026-10-13 实测：195,862 B 被 183,599 B 顶掉，文件名/校验全正常）。
   - ⚠️ **落盘失败不阻断取数**（捕获 + 计数 + 告警），但**缺口必须能被判据发现**：
     门禁「原始层质检」域（RW-1 覆盖 / RW-2 逐字节 sha256 / RW-3 新鲜度 / RW-4 缺口账本）+ 凌晨 `03:30` 补拉任务。
   - ⚠️ **不许为了让判据变绿放宽它**：确认不补的存量登记进 `_state\原始层\已接受缺口.json` 并写明理由；
     补拉修好后**必须摘除**该条目（否则判据替它遮掩 = 静默降级）。
4. **文件级读写互斥只对 legacy 单体库成立；在役 9 个 lake 走 MVCC（2026-09-29 起；crypto 2026-10-02、ann 2026-10-05、rep 2026-10-12 加入）**：
   biz/fin/idx/pools/ind/crypto/ann/rep 九个在役 lake（`bt` 注册项暂留、目录已删）全部 DuckLake 化后，**读者可在写入期间并发查询**，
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
6. **Python 解释器一律 `E:\A-data\.venv\Scripts\python.exe`**（自包含 duckdb/pyarrow/pandas/
   tushare/mootdx/tdxpy/**pypdfium2**（公告正文抽取引擎，Apache-2.0/BSD-3，2026-10-06 加）/
   **pypdf**（回落引擎）；系统 python 无这些包，本项目已无 D 盘依赖）。
7. **同一 token 的拉取任务永不并行**（tushare 财务链路互相限频，失败会成片出现，实测 1547 只）；
   拉取运行时禁止另开并发测速。
8. **资源占用与使用性能必须兼顾（2026-09-27 用户定，所有开发适用）**：
   🚨 **内存红线（2026-10-14 用户定，最高优先级之一；全系统所有模块、所有角色都适用）**：
   **任何操作都不得让系统内存占用超过 85%** —— 包括我、子代理、编排器、计划任务、批量脚本、
   任何后台作业。判据 = `%PY% scripts\v2\内存守卫.py --check`（超限 rc=1；`--require N` 可要求
   最小可用 GB；`--wait S` 等它降回阈值内）。
   - **事前**：跑重活 / 开并发子代理 / 全库扫描前先 `--check`；编排器与长任务启动前自检。
   - **事中**：长任务必须**盯内存**（`--check` 或任务内定期查），逼近红线**立即停并降配重跑**，
     不许"跑完再看"。
   - **写法**：**禁止无界扫描** —— 分页 / `Select-Object -First N` / 先按目录或日期缩范围 /
     用 DuckDB SQL，而不是"把文件读进内存再筛"。
     ⚠️ **反面样本（2026-10-14 实测事故）**：`Get-ChildItem -Recurse` + 逐文件 `Get-Content -Raw` + 正则
     —— **看起来只是"查一下"，实际把整棵树读成字符串，内存与文件总量成正比**；当时一个审查代理
     因此起了个跑 40 分钟的后台作业（同时段还有 2~3 个同类）⇒ 系统内存被撑爆。
   - 脚本/管线/查询按**本机实际配置**设温和资源上限 —— DuckDB `memory_limit`/`threads` 按机器定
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
   **2026-10-09 新增实盘信号台 `apps\live\`**（盘后候选清单/持仓台账/操作单，独立本地仓永不推送——台账含个人交易记录）。
   2026-10-12 其**实时一拍换通道**：新增落地层协议正本 `scripts\v2\落地\实时快照.py`（腾讯批量快照
   80 码/请求 + mootdx 主源可选，带真实成交额、覆盖北交所），`run --realtime` 实测 **200.7s → 8.3s**；
   同轮修 **pool scope 用区间并集**导致盘中 `in_universe` 整片 TRUE、**成分闸失效**的 bug（改按当日成分解析）。
   **2026-09-28 直连改造（快照机制退役）**：回测数据源改 `bars="lake"`（业务层现场
   装配 + `CONFIG["fin_sql"]` 衍生视图现算，`dblink.py` 统一挂载与事件表水位守门）；
   **2026-09-29 复权口径定稿（双视图 + 会计层 + 冻结库退役）**：装配改**双视图**（后复权做信号/指标、
   `raw_*` 原始价做撮合/涨跌停/资金，`f_end` 缩放环节整体删除），引擎信号/撮合价格分离且
   **除权除息会计层默认开启**（`apps\strategy_rs\src\ca.rs`，消费 `parquet_v2\xdxr\`），
   分钟装配切业务层（`bars_intraday="lake[:5min|:15min|:30min]"`，2009-01-05 起），
   `ducklake_bt` 冻结库退役删除、`bars="kline"` fail fast；新增收益率路径 oracle
   `apps\strategy\returns_oracle.py`（因子研究快路径 + 撮合引擎的独立验收基准；**2026-09-30 起有 CLI**：`python -m strategy returns --bars F --weights F`（**须在 `E:\A-data\apps` 下运行**，否则 `No module named strategy`），此前只能 import）；
   **2026-10-07 起「跑回测」有 CLI 门面**（`python -m strategy backtest --strategy F [--pool pool:X] [--start D --end D]
   `--params JSON] …`）—— 缺省即文档五件套、**manage 策略要的 ind 快照由管线自建**（`sources.materialize_ind_lake`，
   消灭调用侧 `prep_ind` 绕行）、`--json` 回报 `cli_defaulted`；此前只有 Python API `run_backtest_pipeline(pl)`，
   导致「跑一次回测 = 写一个脚本」（2026-10-07 B2 两月窗口实测：为一次回测写了 6 个脚本，其中 5 个在补框架该给的东西）。
   **同日起产物自带三块新内容**：`window_perf`（**窗口口径**年化/夏普 —— 引擎 `perf.annualized/sharpe` 按**整段 bars** 算，
   短窗口会被窗口前平坦段稀释，实测 2 个月窗口 −0.54% vs 窗口口径 −11.09%，`total_return`/回撤不受影响）、
   `benchmarks`（同池等权 buy&hold + 指数；逐日成分池按 `in_universe` 计）、`funnel`（物化码 → 信号边沿 → manage 决策 →
   成交/拒单 → 期末持仓），report.md 同名三章）；
   策略层测试总入口 **`apps\strategy\tests\run_all.py`**（2026-10-01 review #4 新增：core/manage/universe/loop/reports 5 套件 + **2026-10-02 增 `crypto` / `crypto_xcheck` /
   `crypto_manage` → 共 8 套件**；**2026-10-03 review 增 `ashare_xcheck`（A 股 engine.rs ↔
   returns_oracle 跨实现差分，报告称"本轮最值得做的一件"）→ 共 9 套件**；**2026-10-07「一条命令跑回测」轮增 `backtest`
   （CLI 门面/参数校验/退出码 + 端到端九件套 + 自建 ind 与显式 --ind 逐位一致）→ 当时 10 套件**，逐套件实测（2026-10-07）：
   core 26 / manage 41 / universe 52 / loop 15 / reports 49 / crypto 59 / **crypto_xcheck 18** /
   **crypto_manage 57** / **ashare_xcheck 8** / **backtest 40** = **365 例**（2026-10-08 新模块审查批5/批7 后复测；
   **2026-10-10 增 `etf_source` / `etf_factor_parity` → 当前 12 套件**；
   ⚠️ **`*_xcheck` 缺依赖（引擎 exe / lake）默认判 FAIL(rc=1)** —— 此前打 `SKIP` + `PASS=0 FAIL=0` + rc=0，
   `run_all` 会汇总成"全部套件通过 ✓"而"跨实现差分"这条判据**根本没跑**（审查 L8-04）；
   确无该环境的机器须**显式**置 `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0)）；（2026-10-03 记的 55 个比较点
   最大相对误差 4.383e-16 仍有效），退出码可作门禁；
   `crypto_manage` 含**端到端真跑一次加密两遍管线**（~60s，最慢）；`backtest` 套件真跑 2 只裸代码端到端（~9s））；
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
  `status`/`reviewed_at`/`review_note`** —— 实测 `open` 358 / `accepted` 11（2026-10-03），可区分「已复核」与「从未看过」），
  `import_log.dropped` 记无因子丢行
  —— ⚠️ **该列目前全库恒 0，不可当因子断供信号**（2026-10-01 全项目 review 实测：
  事实层 3,541,222,637 − 业务层 3,540,675,942 = 546,695 行的真实丢行里，无因子占 543,455
  却没有任何一日 `dropped > 0`；根因是它只在 2026-09-27 加列后**重导**的日才写入，
  而各日早已导入过。看因子断供请用 `biz.factor_gap`（`sum(gap_rows)`）或 T8 缺口归因）/
  `build-ind`（指标；**2026-09-29 起输出为 lake**：默认 `E:/A-data/ducklake_ind`，`--out` 传的是
  **lake 目录**，传 `.duckdb` 报 bad_args）/ `query-ind`（现算）/ `archive-month`（月归档）/
  `lake-maintain`（**日更收尾步**：`[--key biz|fin|idx|pools|ind|bt|all] [--keep-snapshots N]
  [--dry-run] [--json]`，过期旧快照 + 清理无引用数据文件；实测 ind 快照 12→8、清理 3 文件、行数不变）【**2026-10-05 复测**：ind 已是 22→22、且「待删 8」长期不变（E/F 两侧一致）—— 该示例只是历史值，别当现状】/
  `status`（全链路新鲜度只读聚合，基准=事实层最新日，busy 不计失败）/
  `alpha`（**因子(alpha)研究系统，2026-10-08 新增**，`scripts\md_tools\src\alpha*.rs`）：
  `list/show/check`（注册表 + 静态门，清单 **5 zoo 225 条**（2026-10-08 扩库：23→223；2026-10-10 新增本仓自研 zoo adata 2 条 = adata_etf_accel / adata_etf_trendq，来自 ETF 多因子实验），每条带**参考实现金标**，
  转录/金标/暖机同步三脚本在 `scripts\v2\质检\因子扩库转录.py`·`因子扩库金标.py`·`暖机声明同步.py`）；
  `--smoke` 在合成面板 20×300 上真跑三条硬门）/
  `panel`（面板装配导出，对拍用；**2026-10-10 起 `--source ashare|etf`** —— ETF 源读 `parquet_v2/etf`，A 股路径逐位不变）/ `compute`（单因子算值，long CSV，**输出已遮 universe**）/
  `bench`（rank IC/IR + 分层 + 随机对照 + 严格门 + 因子指纹 + run 产物 `报告\因子\<run_id>\`）/
  `compare`（多因子同判据对比，排序键 = 主期限）/ **`runs list|prune`**（**run 台账与保留，2026-10-08 批5 R-14**：
  `报告\因子\_台账.jsonl` 记每个 run 的 `run_id/created/n_factors/domain_fingerprint/out_dir`；
  `list` 以**磁盘目录为准**并合并台账（无台账的旧 run 显式标「无台账」），
  `prune --keep N` 缺省 **dry-run**、加 `--yes` 才删；**`keep=0` 显式拒绝（rc=2，不静默清空）**
  —— 2026-10-08 审查 B5C-2：本节原写"`keep=0` 一个都不删"，与 CLI 实际的 rc=2 拒跑不符
  （`picks`/`runs` 同一功能两个入口的文案与实现必须同口径）；
  ⚠️ 台账是索引不是真相 —— 删目录/换机器后台账仍在，`list` 也不会因台账坏行失效）/
  **`picks --alpha ID [--side top|bottom] [--n N] [--diff]`**（**照单执行，2026-10-08 P0-3**：
  读 run 的 `holdings/<id>.csv` 给最新一期清单，`--diff` 给与前一期的**同口径**新增/移出 ——
  `--n` 同时截两侧，避免"当前 5 只比前一期 12 只"的误导）/
 **`note add|list|show|check|rm`**（**因子研究记录，2026-10-12 用户要求**：把"在什么数据范围下
 做了什么测试、得出了什么结论"记在**因子自己身上**。三段必填 `--window`/`--test`/`--finding`，
 加 `--verdict usable|watch|rejected|pending`（枚举 fail-closed）、`--tag`/`--evidence`/`--metrics JSON`/`--run`。
 正本 = `<zoo>/notes/<alpha_id>.jsonl`（**只增不改**的追加台账，随注册表入库 —— 不放 `报告/`，
 那里已 gitignore）；人读视图 = 同目录 `.md`（每次 add 后整文件重生成，勿手改）；
 `list` 支持 `--alpha/--verdict/--tag/--limit` 过滤；`check` 做结构体检（解析/必填/因子存在/
 文件名一致/rid 唯一，rc=1）；`rm --rid` 是**纠错通道**（缺省 dry-run，`--yes` 才删，rid 不重编号）；
 `alpha show` 会带出记录数与最新结论。⚠️ 未知因子 id 拒绝落记录（fail-closed）；
 `load_registry` 只认 `*.jsonl` **文件** ⇒ `notes/` 子目录不污染注册表）/
 **首条实战记录**：`qlib158_std60` 5 条（240 因子盈亏比第一 → 策略盈亏比 1.682 → bench/4 折 OOS →
 风险与局限），另有 alpha101_040 / gtja191_005 / alpha101_016 / adata_etf_lowvol20 / academic_rmw /
 academic_cma 各 1 条（共 10 条 / 7 因子）；口径见 docs §19
  P0 组合视角读数（换手率/持仓重合/年化/夏普/回撤/对基准超额）随 `alpha bench` 落
  `rows.csv` 与 `perf\<id>.csv`；口径（非重叠为主、基准=idx.open、成本未建模）见 docs §6.1
  ⚠ **视图（2026-10-08 审查批2 定稿）**：不带前缀的价类列（`open/high/low/close/vwap`）一律**后复权**；
  `raw_*`（含 `raw_vwap`）= 原始价（`raw_x = x/adj_factor`）。
  `vwap = amount/vol × adj_factor`（本仓 vol=股/amount=元，R1 实测；参考仓的 tushare 公式差 10 倍、
  其内联写法 `amount/(vol*100+1)` 差 **100 倍**，勿抄）；**同一表达式混用 `vwap` 与 `raw_*` 会被静态门拒**。
  🔴 修复史（两条 critical）：① `vwap` 曾是原始价 ⇒ 7 条 alpha101 因子与后复权 close 同层混用、
  被 adj_factor 支配（秩相关 0.83~0.88）⇒ 已改为同视图派生；② 15 条 gtja191 内联参考仓单位式
  ⇒ 真面板上 VWAP 项恒为 1/100（`gtja191_013` 与 `sqrt(high*low)` 秩相关 0.9999）⇒ 已改写用 `vwap` 列，
  金标在 `panel_refunit.csv` 上重生成。OPSET 随之 `0.3.1-s4 → 0.3.2-s5`（13 条因子 formula_text 未改但值变，
  只能靠 OPSET 让历史报告失效）。
  金标对拍是 **Rust 测试**不是 CLI；
  门禁「因子域」域 = `scripts\v2\质检\因子对拍.py --fast`（「因子域交付档」域 = `--status` 查 `--full` 台账新鲜度，
  把「全区间对拍」从可选变成交付要求；台账 `报告\因子\_对拍\<mode>\最新结果.json`）；
  详见 `.agents\docs\因子系统.md` 与技能 `alpha-cli`）/
  `crypto`（**加密域只读面板**：`status` 水位/规模（注册项第 7 条 `ducklake_crypto`）/ `query --symbol S [--freq]` 导出 K 线
  / `overview` 市场总览；落地在 Python 侧 `加密日更.py`，本子命令不联网）/
  `backup`（整仓快照：`snapshot|list|prune|verify` + **`restore`**（**2026-09-30 新增**：回拷快照到目标，覆盖在役仓库须 `--yes`、异路径配 `--rewrite-catalog`、`--verify` 逐文件核对）/ **`anchor`**（数据层锚点）/ **`auto`**（锚点变了才打）/ **`hook`**（注册为 Windows 计划任务，`install|status|uninstall`），硬链接去重 + 时间桶保留 + 空间守卫）/
  `mirror`（**已退役**：只读镜像 `indicators.duckdb` → `E:\A-data\mirror\`；lake 化后指标消费直连
  `ducklake_ind\`（MVCC），子命令本体暂留但不再是日更步骤，`mirror\` 也自 2026-09-29 起排除出所有备份档）——
  `kb`（**投资知识库 + 投研台，2026-10-06 新增**，`scripts\md_tools\src\kb.rs`）：
  `stats [--vault DIR]`（库体检：**三分计数** 纳入检索 / 显式排除 `kb_index:false` / **解析失败**（含原文 warnings）
  + decide 签字统计 + 台账进度）/
  `search TEXT [--level L] [--tag T] [--limit N]`（**自建中文 bigram + BM25**，k1=1.2/b=0.75，`--limit` 缺省 8；
  🔴 **本机是有 fts 扩展的**（2026-10-06 当场实测：`INSTALL fts` + `LOAD fts` 成功，duckdb 1.5.5）——
  不用它的**真原因**是**中文不可用**：默认参数查「市场情绪」返回**空**；调参后能召回但 `regex` 模式把整段 CJK
  当**一个 token**（查「市场情绪」命中「市场情绪指标梳理」却漏「…周报：市场情绪仍偏强」）；上游
  `opensearch_standard` 分词器只在更新的扩展构建里 ⇒ 自建 bigram 索引，不依赖全文索引扩展）/
  `find PATTERN [--glob] [--context N] [--path-only] [--case] [--json]`（**grep 优先通道**：逐行字面匹配，给
  **绝对路径 + 绝对行号 + 行窗**，可直接喂 `read` 的 offset；空格分词 = **AND**；缺省只搜正文，
  `--path-only` 改为只认路径（标题/日期/机构）。🔴 **检索路由：先 `find` 定位、再 `search` 补语义** ——
  外部预注册研究实测：用摘要索引路由，金标文档定位率仅 **52.0%**，而 grep 是 **80.4%**（端到端 47.1% vs 72.5%），
  机理是 **44% 的问题与自己的摘要没有任何共同词** ⇒ 拿摘要当路由会把人指到错文件）/
  `advise --code C --dir long|short|watch [--stop P] [--price P] [--hold-days N] [--reason R] [--asof YYYYMMDD] [--with-baserate]`
（**下单前建议**：市场状态数字 + 底线集裁决 + 检索证据 + 反向论证；rc=1 表示触及底线拒），
  `advise --batch FILE.json`（**批量裁决**，契约 A：读策略产的 `signals.json` 逐条跑同一条管线，
  **任一信号被拒则 rc=1**；每条的完整建议仍**逐条落台账**，批量只额外给一张总表；
  `schema` 必须显式为 1、`signals` 不能为空 —— **空文件不当作「全部通过」**）。
  🔴 **`watch` 不适用 BASE-01**（无止损不许**下单**）—— watch 的定义就是「不打算下单」，
  2026-10-06 批量模式端到端实测发现旧实现把 watch 也踩成「触及底线集」并 rc=1；
  修后 detail 明写「不适用」而非「合格」，且 long/short 缺止损**照样拒**（不开后门）。

  `log [--days N]`（台账状态）、`review [--days N] [--month YYYY-MM] [--write]`（台账复查：按**卡内基准日 + 交易日历**算
  D+1/D+5/D+20 真实前瞻收益 + **归因 2×2**（方向命中 × 做没做）；`--month` 按**建议日**取整月、与 `--days` 互斥；
  `--write` 落 `90-日志/月报/YYYY-MM.md`（带 `kb_index: false` ⇒ 显式排除，**不覆盖**））、
  `self-check`（**诚实性自检**，2026-10-06 新增）：在**真库真数据**上逐条验证「这工具会不会骗我」——
  丢卡 / 无来源 / 检索不硬凑 / 过期标注 / 取代链 / 前视闸门 / 方向判断 / 无止损不放行 / 基率默认关。
  🔴 **缺样本判 SKIP，绝不假绿**（库里没登记过取代关系就不能说「取代链已验证」）；**任一项 FAIL ⇒ rc=1**；
  判据能红已实测：临时 vault 放一张 `source.ref` 为空的卡 ⇒ S2 判红并指名报出该卡。
  ⚠️ 自检第一版**判红了自己**：S3 用了「自检用的不可能命中的词」当「必然不命中」的查询，
  而其中含真 bigram（自检/用的/命中…）⇒ 返回 8 条是**正确的**；S6 期望 `20191015` 而 `card_known_at` 返回带连字符的 ISO。两条都是检查项的前提错，不是工具缺陷。
  `decide --date D --code C [--seq N] (--did|--not) [--why T]`（**回填「做没做」**——归因闭环的输入：
  没有它就分不清「规则错」与「执行错」；只对**已存在**的建议台账回填，且**默认不覆盖**）。
  —— vault 在 `E:\投资知识库\`（**独立 git 仓**，DEC-6），可用 `ADATA_KB_VAULT` 或 `--vault` 覆盖；
  🕐 **保质期已被消费**（2026-10-06）：`review_by` 早于参照日即标 `⏳ ⚠ 已过保质期 N 天`，`--json` 给
  `shelf_life_days`（有符号）与 `expired`；参照日 = `kb search` 用今天、`kb advise` 用**基准日**
  （同一张 2018-11-27 的研报卡：今天看「已过期 2772 天」，`--asof 20190115` 看「还剩 43 天」）；
  🔴 **知识前视闸门**：`--asof` 回看时知识库**也**按知识日期（研报卡 id 前缀 `RP-YYYYMMDD`）截断到基准日，
  被滤条数**显式上报**；`METHOD/PRAC/DISC` 这类方法论与纪律卡无时点、任何基准日都可用。
  ⚠️ **检索面去噪**（2026-10-06）：卡模板行（行级 DF ≥30% 的重复行）**不入 snippet**；结果做
  **标题系列多样性**（同系列在前段最多 2 条、不足则回填）—— 实测查「市场情绪」原本 top5 全是同系列周报。
  🔴 **基率默认关闭**（`--with-baserate` 才启用，且输出标注**不得据此下单**）—— 2026-10-06 本人拍定；
  原口径用「下一个同类事件」当持有期末、两事件最大间隔 **2003 天**，报出的极值实为跨年总涨跌 ——
  **该口径已修**（固定持有期 = 事件后第 N 个**交易日** + 全市场基准对照 + 分位数 + 前后半段稳定性 +
  幸存者偏差声明）；修完**仍默认关**，因为它是「历史同形态的分布」而不是对未来的判断。
  `--asof` **必须恰好是该标的的一根 bar**，否则 `rejected` rc=1，**绝不静默退到最近一天**（防前视）；
  ⚠️ **收益率一律用后复权价**（`day_adj`）；真实价 = `close / raw_adj_factor.adj_factor`，
  且两表 `trade_date` **一个是 DATE 一个是 VARCHAR 'YYYYMMDD'**（2026-10-06 实测炸过）。
  🔗 **取代链（G，2026-10-06）**：卡片可写 `supersedes` / `superseded_by` / `valid_from` / `valid_to`；
  **`superseded_by` 非空的卡不进检索面**（但仍计入库、不删卡）—— `kb stats` 报「已被取代 N 张」，
  `kb search` 报被滤条数（**检索没命中 ≠ 库里没有**，也可能是已被取代）。两条失效通道互相独立：
  `valid_to` = 人工登记的失效线（参照日 = 基准日）、`superseded_by` = 被新卡取代。
  **门禁 K8 断言「悬挂引用 = 0」（FAIL 级）** —— 指针写错一个字符的后果不是报错而是**静默回到旧结论**；
  不对称（只登记一个方向）判 WARN、自指判 FAIL。**知识库域判据现为 K1~K12**（2026-10-06 加 K9 检索冒烟、
  K10 惰性知识计数）：K9 = 拿真卡正文串去 find/search 查它自己（K5 验「计数一致」、K9 验「检索真的能用」
  —— 计数对而检索死是可能的）；K10 = 从未被任何建议引用过的卡数，**WARN 不 FAIL**（有闲置卡不是缺陷，
  它衡量「这库有没有被用起来」，但必须报出来）。两条**都能故意改坏而判红**已实测。⚠️ **只认人工登记的指针，不做相似度自动取代**
  （外部证据：余弦区分「矛盾/同义改写」AUROC 仅 0.59 ≈ 随机）；⚠️ **字段值里不许写行内注释**
  （解析器把 `:` 之后的一切都当值，会造出悬挂引用）。
  设计正本：`工作区\投资知识库_20261006\设计方案_20261006.md`（DEC-1~DEC-13）；技能：`.agents\skills\investment-desk\`）/
  全部支持 `--json`（envelope schema=1 走 stdout）+ 退出码 0/1/2/3（bad_args→2 / rejected·db_locked→1）；
  未知参数 fail fast（不再静默忽略）；**子命令级 `--help` 可用（2026-09-30 CLI 审计后补齐，退出 0）**
- 四环（全部经 build.py 包装，实测基线）：编辑环 check（0.5~0.8 秒）→ 验证环 test --release（**2026-10-08 复测：workspace 全 target 共 348 例**（md_tools **186** / sim_core 52 / strategy 85 / 其余 25），其中 kb.rs **59 例** / 0 失败；⚠️ 2026-10-08 审查 L11-04 更正：本行原写 258 例 / md_tools 96（漂移 90 例）；**2026-10-11 复测：共 354 例**；**2026-10-13 复测：共 421 例**（md_tools **211** / sim_core **69**（含期货口径 17：`fut.rs` 9 + `pf_fut.rs` 8）/ strategy **92**（含期货引擎 7：`engine_fut.rs`）/ 其余 49））→
  lint 门 clippy --release + 格式门 fmt -- --check → 交付环 build --release（增量 6.6 秒 / no-op 0.6 秒）
- **dev profile 全面禁用**：碰 dev = DuckDB C++ 冷编 10~30 分钟 + 7.4 GB —— build.py 硬性拦截
  （强制注入 --release、拒绝 --profile dev、拒绝 cargo clean、锁死 CARGO_TARGET_DIR）
- Cargo workspace：库根 Cargo.toml（成员 scripts/md_tools + apps/sim_train_rs + crates/sim_core +
  apps/strategy_rs **四个已落地成员**），Cargo.lock 权威在库根；
  `sim_core` = **策略层口径层**（2026-09-24 抽自 sim_train_rs：rules 停牌·涨跌停 / portfolio 组合会计·费用·T+1 批次账本 / perf 回撤 / fmt 舍入·千分位），
  供 sim_train_rs 与 strategy_rs 共用，**防口径分裂**（设计见 工作区/策略层设计_20260923/策略层设计方案_20260923.md）；
  `apps/strategy_rs` = 策略层 Rust 侧（撮合引擎 binary `strategy` + 股票池 CLI `strategy pool`，2026-09-24 落地；
  策略文件在 `apps\strategy\examples\{ashare,crypto}\`（**分域**：A 股 / 加密，loader 强制校验目录与 universe 一致），回测产物区 `报告\回测\` 见 .agents/docs/回测产物规范.md）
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

- 解释器：`E:\A-data\.venv\Scripts\python.exe`（自包含；本项目已无 D 盘依赖，v2 配方统一用 %PY%）
- 代理环境变量 `HTTP_PROXY/HTTPS_PROXY` 本机不可用 → 脚本已内置清空；requests 还会读注册表
  代理，故 https 请求必须 `Session().trust_env = False`（见 SKILL.md 铁律 1）
- 全部脚本使用 `E:\A-data` 内的**绝对路径**，可在任意工作目录运行
- ⚠️ **本机没有 PowerShell 7**：工具与自动化跑的是 Windows PowerShell 5.1，`pwsh -File` 会报
  「不是可识别的命令」；PS 5.1 读**无 BOM** 的 UTF-8 脚本会按 GBK 解析 → 含中文的 .ps1
  必须存成 UTF-8 with BOM（2026-09-22 踩过）
  🔴 **⚠️ 上面这条不只对 .ps1 成立**（2026-10-13 二次实锤）：`(Get-Content f) -replace ... | Set-Content f`
  这种 PowerShell 往返会**把任何无 BOM 的 UTF-8 文件里的中文整片变成乱码**
  （实测 `crates\sim_core\src\lib.rs`：`//! A-data 口径层` → `//! A-data 鍙ｅ緞灞?`，
  且行尾被合并 ⇒ 20 行文件 diff 出 23 行）。**改仓库里的任何文本文件（含 .rs/.py/.md/.json）
  一律用 `edit`/`write` 工具或 Python 二进制模式**，**不要**用 `Get-Content|Set-Content` /
  `Out-File` / `Add-Content` 往返。**收尾自检**：改动过的文本文件里 grep 乱码特征字
  `锛|鈥|鍙|鏄|浠`，命中即还原重做。
- 完整建设过程存档：`D:\CHESHI\工作区\分钟库建设\`（历史，只读）；
  v1 退役备份 `E:\A-data_backup\v1_退役_20260922\`

## 已知陷阱（全集：.agents/docs/已知陷阱.md —— 动手前命中场景先查）

- **cargo 碰 dev profile = DuckDB C++ 冷编黑洞**（10~30 分钟 + 7.4 GB/份）→ 一切构建走 build.py（已硬性防呆）
- **交易日历到期 ⇒ 四个日更脚本静默空转**（2026-10-05 review ASHARE-PIPE-01 实测）：`元数据\交易日历.csv`
  曾停在 20261231 且**全仓无写方**，而 分钟腾讯日更 / 日切片落地 / 复权因子xdxr / 指数日线腾讯 都以它算交易日 ⇒
  超过文件末日 missing=[] ⇒ 打印「无缺失交易日 ✓」rc=0；健康检查的期望日与 status 的基准同源/自指 ⇒ 三处全绿。
  触发日 **2027-01-04**，而恢复窗口只有腾讯 m1 ~3.3 日（东财 5 日 / TDX 0 根 / tushare token 已失效 40101）⇒ 迟发现不可回补。
  现已有守卫与写方：`scripts\v2\交易日历.py`（断言**领先今天 >=45 天**，四个脚本过期即 rejected rc=1）、`健康检查` 的水平线 FAIL 判据、`scripts\v2\落地\交易日历刷新.py`。
- **F 盘 exFAT**：write/edit 工具原子写 2026-09-22 曾必失败（EISDIR link）→ 2026-09-26 曾复测不复现，
  **但 2026-09-29 又复现一次**：`write` **新建**文件仍报 `EISDIR ... link`，`edit` 改**已存在**文件正常 →
  **新建文件先落一个占位（pwsh `Set-Content`）再用 write/edit 填**；若仍失败改用 Python/pwsh 写文件
  **2026-10-05 实测补充**：E 盘是 **NTFS**，write 工具新建文件**正常**（同一操作在 F 上仍报 EISDIR link）⇒ 这条**只对 F(exFAT) 成立**；切到 E 之后不必再走「先落占位」那一步，write/edit 可正常用。
  （bash heredoc 大段写盘仍有截断风险，见 已知陷阱.md）。查询 duckdb 一律只读（硬约束 1）
- **读写互斥现状**：**9 个在役 lake（biz/fin/idx/pools/ind/crypto/ann/rep/fut）**MVCC 并发，读者不再挡写方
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
- **DuckLake（在役 9 库全 lake：biz/fin/idx/pools/ind/crypto/ann/rep/fut；`bt` 注册项暂留、目录已删）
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
  只是绕过校验（**实测删掉副本 data\ 仍能查出结果 = 读的是源路径**）→ 恢复到原路径 `E:\A-data\ducklake*\`
  才「回拷即用」，跨盘恢复必须先改写 catalog 内的路径（见 `docs\质检\恢复演练_20260927.md`）。
  全集见 已知陷阱.md
- **DuckLake 上 `executemany` = 性能黑洞，且可能静默不落库**（2026-10-02 实测）：
  `con.executemany("INSERT INTO t VALUES (?,…)")` 写 4320 行耗 **157 秒**（≈36ms/行），
  且探针中出现过"跑完 157s、`count(*)`=0"的**静默不提交**；同一批数据改
  「显式事务 + `con.register(df)` + 单条 `INSERT INTO t SELECT * FROM df`」只需 **0.04 秒**（≈4000×）。
  **全项目纪律：写 DuckLake 一律走批量 `INSERT ... SELECT`，禁用 `executemany`。**
  项目内既有先例同结论（`指数成分月度落地.py::_insert_batch` 注释「曾卡 40 分钟，禁用」）。
  ⚠️ 遗留待修：`指数日线腾讯.py` 仍有 3 处 `executemany`（L300/387/389，2026-10-03 实测）。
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
