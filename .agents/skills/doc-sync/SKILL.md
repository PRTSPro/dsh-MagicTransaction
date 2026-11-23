---
name: doc-sync
description: 'A-data 文档同步手册(E:\A-data):把过期文档对齐到项目现状。本技能应在要求"文档同步/文档过期/文档与代码对不上/文档审计/收尾对齐"、改动后按 AGENTS.md 新鲜度约定做"交付前自检"（结构·参数·进度变了 → 先改文档）、或要把实测值回填进 AGENTS.md·README·docs·技能时使用。🔴 台账自身也会过期:文档与过期台账同值=假绿,先跑 `文档同步自检.py --fresh`(台账↔权威源)再 `--drift`;`--facts` 命中按 必改/待判/合理保留 三档。事实基线、过期十八类处置、终检与提交口径都在这里。Use when doc sync / 文档同步 / 文档过期 / 交付前自检 / 文档与代码对不上 / 台账过期 / 假绿。'

---

# A-data 文档同步手册(doc-sync)

> 权威口径:AGENTS.md(必驻层/新鲜度约定/硬约束)、.agents\docs\已知陷阱.md。
> 本文件=铁律+五步流程;细节按 §4 路由到 references\。

## 0. 铁律(违反本轮作废)

1. **事实先行,禁止凭记忆改数字**:每个要写的数/命令/状态都当场实测(库行数、最新日、
   文件大小、`--help` 子命令、测试计数、池清单)。记忆与旧文档只能当"待验证的假设"。
2. **只改文档,不改行为**:文档轮不顺手改代码/库/配置。发现真问题(数据语义/脚本 bug/死代码)
   → 登记到对应"已知陷阱/已知问题"文件 **并** 在交付里点名,等用户拍板另立任务。
3. **保结构(CRLF/表格/单行表格段)**:改文件一律 Edit/Write 工具;禁用 `sed -i`;
   必须用 Python 改时以**二进制或 `newline=''`** 读写(默认 `open(..., encoding='utf-8')`
   读会把 CRLF 静默转 LF → 整文件重写污染 diff,踩过)。⚠️ `edit`/`write` 还会**静默吞掉 UTF-8 BOM**
   (2026-10-02 实测 3 例):带 BOM 的文件改完首 3 字节消失(`git diff -U0` 现 `@@ -1 +1 @@`),
   须按 HEAD 字节补回(工具改不了 BOM;修法与探针见 references\核验与交付.md §2)。
4. **一任务一目录**:探针脚本与实测输出落 `工作区\文档同步_<YYYYMMDD>\`(`_` 前缀过程文件)。
5. **过期条目三分法**:**改**(事实变了)/ **补**(新资产没登记)/ **标史**(历史存档只加
   一行"历史归档"横幅 + 指向现行文档,**不动旧数字**)——迁移方案/验收报告/调研属存档。
6. **拿不准不猜**:无法实测的值宁可删掉或标"实测日期",不写推断值;同一事实跨文档必须同值。
7. **双向核验才算完**:全仓 grep 过期串归零 + 行尾无污染 + 改了代码里的文档字符串要跑测试
   (核验清单见 references\核验与交付.md)。⚠️ **grep 有两种语义,别信"库根 0 命中"**:DSH 的 `grep` 工具
   (ripgrep)默认**跳过隐藏目录(`.agents`/`.dsh`)与 `.gitignore` 路径(`工作区`/`报告`)**,命令行 `grep -r` 不跳(它不读 `.gitignore`)
   → 核验一律跑 **`文档守卫.py`**(它自己遍历三处根,不受这条影响);手写 grep 时必须**显式给 path**
   (三处分别跑),否则拿到的是**假归零**(2026-10-02 实测)。
8. **能从权威源机械测的,不许以散文形式存在**(2026-10-14 新增,治的是本节最贵的一类漂移):
   会漂移的从来不是"口径",而是**计数** —— 「在役 lake 数」全仓 4 种写法(真值 9,2026-10-14 实测 39 处命中/37 处不同值)、
   「门禁域数」历史上 6 种说法、「doc-sync 自己的过期类型数」13→14→15→16。
   ⇒ 结构计数/口径值一律登记进 **`.agents\state\事实台账.json`**,文档只负责与它同值,
   一致性由 **`%PY% scripts\v2\质检\事实台账.py --drift`** 核验(细则 references\事实台账.md)。
   找不到权威源的事实**不许进台账**(只能人工判据) —— 台账不是许愿池。
9. **同值 ≠ 正确（2026-11-07 新增，治的是"假绿"）**：`--drift` 全绿只证明"文档与台账写了**同一个**数"，
   **不证明那个数是对的** —— 台账自己也会过期。实测：`技能数` 在台账与文档里**同时**停在 22，
   真值 24（`staff-mode`/`trade-review` 加了没登记），整整 20 天没人发现：`--drift` 绿、
   `--check` 对这 4 条直接 `[SKIP]（权威源需人工实测）`，而 SKIP 在收尾时与 PASS 长得一样。
   ⇒ 顺序**不可颠倒**：① `文档同步自检.py --fresh`（台账 ↔ 权威源）→ ② 台账对了 → ③ 才 `--drift` 改文档。
   **先改文档 = 把文档改到错值上。** 凡"每天要人判断一次"的环节，要么做成机械解析器，
   要么显式豁免（台账里写 `freshness_exempt` + 理由）——**不许静默 SKIP**。

## 1. 五步流程

1. **建基线**:建任务目录 → ① 跑 **`%PY% .agents\skills\doc-sync\references\文档同步自检.py --fresh`**
   （🔴 **先核台账自身**:台账 value ↔ 权威源实测值;过期就先改台账 —— 否则第 ② 步拿到的是**假绿**）
   → ② 跑 **`%PY% scripts\v2\质检\事实台账.py --drift`**(一次性拿到全部"文档与台账不同值"的处,含 `文件:行`)
   → ③ 需要时补跑数据类探针
   (库/命令/结构/状态四类;清单与模板见 references\基线探针.md),输出存 `_ground_truth.txt`;
   **同时圈定上一轮变更**:读上轮交付报告 / 缺陷清单 / `git log`,列出"改过什么、声称改了什么",
   并按 §3 链路**预标**可能过期点(本轮最大宗问题就是"上轮只改必驻层、链路没走完")。
2. **清点分级**:列出全部文档(AGENTS.md / README.md / .agents\docs\ / .agents\skills\ /
   apps\*.md / docs\ / 报告与元数据存档)并标"必驻层 / 常读 / 存档"三级。
3. **逐份比对**:按 references\过期类型清单.md 列出的 18 条过期类型逐条过;命中即记
   "文档:行 → 实测事实 → 处置(改/补/标史/登记待修)";**并抽查上轮声称"已修"的项**(尤其只改过一处的)
   —— "自称已修"与"链路已同值"是两件事。
4. **修改**:顺序 **AGENTS.md(必驻层)→ README.md → .agents\docs → .agents\skills →
   apps/README 与各仓 README → 报告/元数据存档 → docs 历史档(只加横幅)**;
   每批改完立即回读确认表格/编号/链接没破。**改到"台账那一条同值"为止**(不是改到"看起来对了")。
   🔴 **2026-10-18 起 AGENTS.md 是指针层**（行数/字节预算由 `必驻层体检.py` 判 —— 会变，别抄读数）：历史演进 / 实测数字 / 逐条案例
   **不再回填 AGENTS.md**，回填目标是 `.agents\docs\history\域演进与审查记录.md`（等域文档）；
   AGENTS.md 只加**一行指针**，且加之前先跑 `%PY% scripts\v2\质检\必驻层体检.py`
   （超预算 / 铁律锚点丢失 / 索引死链 ⇒ 判红；门禁「必驻层」域）。
5. **终检与提交**:跑 **`%PY% scripts\v2\质检\文档守卫.py --guard`**(BOM/行尾,`--fix-bom` 可自动补)
   + **`%PY% .agents\skills\doc-sync\references\文档同步自检.py --all`**(🔴 必跑:① 台账↔权威源
   ② 命中三档;**必改档非空 ⇒ rc=1**) + **`--all --sweep`**(收尾全量,附带"未登记声明方"发现档)
   + **`%PY% scripts\v2\质检\事实台账.py --drift`**(文档↔台账;应干净或只剩已登记的 known_legit)
   + **`%PY% scripts\v2\质检\台账体检.py`**(台账结构:缺权威源/模式无锚点/指针腐烂);再照 references\核验与交付.md 走全文清单;
   ⚠️ **`文档守卫.py --facts` 不再单独用来判红**:实测 2026-11-07 它合计吐 **55,210 条**命中
   （`在役lake数` 一个模式被全仓重复扫 5 遍 = 48,375、`dsh_sessions\` 会话归档单独贡献 47,540），
   人无法逐条看 ⇒ 等于没有判据。改用 `文档同步自检.py --all` —— 它按 `claims` 的**声明作用域**扫、
   排除会话归档与镜像，并给 必改/待判/合理保留 三档条数（实测降到 **47 条命中 / 必改 1**）。
   提交信息照仓库风格 `docs(域): 中文摘要 —— 关键点`;只提交被要求提交的仓(独立仓按各自 Git 边界)。
   **技能面收尾(2026-09-30 起必做)**:`python scripts\v2\质检\技能体检.py`(frontmatter/引用完整性/
   SKILL.md 行数/镜像一致性;0 硬失败才算过)→ `... --sync`(正本 `.agents\skills` → 镜像 `.dsh\skills`)。
   ⚠️ 本轮若新增/改动技能,frontmatter 标量一律单引号(双引号内的 Windows 反斜杠或内层引号会让
   YAML 解析失败且**加载器静默跳过**,表现为"技能不存在" —— 2026-09-30 实测 3 例)。

## 2. 事实基线最小集(逐项实测,模板与脚本见 references\基线探针.md)

- **数据**:每库 `count(*)`/最新日期/文件大小;parquet 最新月与日切片;新库的表清单与口径
  —— ⚠️ **要写进文档的行数一律 `count(*)` 实取**:`duckdb_tables().estimated_size` 是估算值
  (2026-10-02 实测某侧表估 8,468 / 实际 4,234),照它写会造出不存在的"口径差"
- **命令**:每个 CLI 实测 `--help`(或未知子命令报错)——**子命令归属要实测**
  (曾把 `runs list` 误标为 Rust 二进制,实为 Python 侧 `cd apps && %PY% -m strategy runs list` —— 在库根直跑会报 `No module named strategy`)
- **结构**:目录树、新增脚本/应用/workspace 成员、技能清单(与 .agents\README.md 对账)
- **状态**:池清单与计数(实测 `resolve --at`)、产物区 run、计划任务是否挂、
  元数据存档目录、`.gitignore` 边界
- **计数类**:测试/冒烟**实测跑一次拿打印值**,不要用 grep 数 `#[test]`/`ok(` 顶替
- **备份**:快照清单与实占(`backup list --json`)、数据层锚点(`backup anchor --json`)、
  数据层是否相对最近快照有变化(`backup auto --dry-run --json`)、hook 是否在册(`backup hook status --json`)
  ——文档里出现过的快照数字怎么复核见 references\基线探针.md §4

## 3. 必须同步的对象(结构/参数/进度一变,就沿链路改到"同一事实同值")

> 判据:命中"变更信号"就必须把链路走完——只改一处会留下跨文档矛盾;新增资产按同一格式追加本表。
> ⚠ **先分"口径变"与"数字涨"**:备份/数据体量类数字(份数·水位·实占·最新 stamp)是**样张**、
> 随写入随时变 —— 判过期前先跑实时命令(`backup list`/`backup anchor`)核对,只有**口径本身**
> (档位构成/锚点维度/排除常量语义/命令签名)变了才需全链路改;纯数字增长不必追。

| 对象 | 变更信号(实测到就必须同步) | 要改的文件(顺序=改的先后) |
|:--|:--|:--|
| **回测复权口径**（2026-09-29 登记） | ① `bars` / `bars_intraday` 的写法或语义变（现 `"lake"` = `"lake2"` **双视图**；`"kline…"` **fail fast**）② 装配列契约变（信号列 `open/high/low/close`=后复权／执行列 `raw_open/raw_high/raw_low/raw_close` + 别名 `close_raw` + `adj_factor`；`f_end` 缩放已删）③ **除权除息会计层**开关与口径变（默认开、`--xdxr`/`--no-xdxr`、事件表路径与列名、除权参考价做涨跌停基准、静默降级语义）④ `D:\A-data\fact\xdxr\` 事件表覆盖变（按年分片；2026-10-30 实测 37 个分片，条数随日更增长不追）⑤ **冻结库/快照类资产退役**（`ducklake_bt` 已删、旧 `backtest_kline.duckdb` 已删、`bars="kline"` fail fast、`回测冻结库*.py` 已归档 2026-09-29）⑥ `corporate_actions` 可观测字段增删改名 ⑦ 引擎价格选择规则变（`exec_open/exec_close` 回退条件、`bars`×`bars_intraday` 混价 → bad_args）⑧ 验收工具/断言变（`apps\strategy\returns_oracle.py`、比值常数性、成交价落在原始价 `[low,high]` 内）⑨ 三种口径实测对照值变 | `AGENTS.md`（定位段「回测冻结库」「回测数据源」+ 技能清单 + Python 应用段）→ **`.agents\docs\投资系统总纲.md`**（**§附：关键路径与数据规格**；冻结库行 / 新资产 `D:\A-data\fact\xdxr\` / 「三价换算关系」表 + 回测数据源现行口径）→ **`.agents\docs\高频任务配方.md`**（「策略回测产物」警告段 + ③e 冻结库段 + xdxr `--落地事件` 行）→ `README.md`（层表 / 资产表 / lake 注册表 / 应用（策略层）行 / 已知坑 lake 计数）→ **`.agents\skills\backtest-cli\`**（`SKILL.md` 铁律 2·3·4 + §3 模板；references 下的 `数据源.md` 全篇 §1~§6、`回测与产物.md` 分钟双快照段）→ **`.agents\skills\strategy-dev\`**（`SKILL.md` 铁律 7·8 + references 下的 `策略开发循环.md` §2 步 1·4）→ **`.agents\docs\回测产物规范.md`**（数据源段 + bars 快照归档段）→ **`.agents\README.md`**（backtest-cli 技能表行）→ `apps\README.md`（`strategy\` 行）→ **`.agents\skills\free-source-data\`** 技能的 references 下 `方法论与资产索引.md`（事实层/冻结库行）→ 存档 `工作区\回测复权口径_20260929\实施记录_复权口径改造.md`（**存档**：只加"现行口径"指引，旧数字不动） |
| **策略文件分域**（2026-10-03 登记） | ① `apps\strategy\examples\` 下的**目录结构变**（现 `{ashare,crypto}\` 两域：A 股 / 加密）② `loader._check_domain_dir` 校验规则或报错文案变（根目录/域不符 ⇒ bad_args；`<inline>` 与 examples 外路径不校验）③ 某策略文件**换域或改名/新增** ④ 两域管理模块归属变（`managed.py`×`managed_crypto.py` / `engine.rs`×`engine_crypto.rs` / `state.rs`×`state_crypto.rs` / `Pf`×`PfCrypto`） | `AGENTS.md`（定位段示例策略行 + Rust 速查「策略文件在 …」+ Python 应用段）→ **`.agents\skills\strategy-dev\`**（`SKILL.md` frontmatter `description` + §1 路径行；references 下 `策略开发循环.md` §2 步 5 与「策略文件分域」节、`契约速查.md`）→ **`.agents\skills\backtest-cli\`**（`SKILL.md` §3 模板 + references 下 `契约速查.md` 的 `strategy` 行、`数据源.md`）→ **`pool-cli` 技能的 `references\池清单与刷新节奏.md`**（池清单里的策略文件列）→ `.agents\docs\高频任务配方.md`（回测配方 `%PY% -c` 那行）→ `README.md`（应用（策略层）行）→ `apps\README.md`（`strategy\` 行）→ 各策略 `NOTES.md` 里的路径提法 |
| **备份体系**(2026-09-29 登记) | ① `backup` 子命令增删/改名(现为 snapshot / list / prune / verify / anchor / auto / hook)② 档位内容变(哪些 lake·目录进 light·full)或排除常量语义变(`EXCLUDE_PREFIXES`=任何档都不进 / `BIG_DBS`=只豁免 light、full 会纳入)③ 保留策略、水位(`--reserve-gb` 默认 150 GB)、`--keep-full` 默认值变 ④ 快照实测数字变(份数/文件/逻辑体量/实拷量/耗时)⑤ hook 计划任务在册状态或参数(`--every`/`--min-interval`)变 ⑥ 恢复流程、`verify` 核验维度(含逐 lake 明细是否进人读/`--json`)、catalog 硬绑定原路径口径变 ⑦ 恢复演练结论变 ⑧ **触发机制变更**(写方挂钩触发点增删——`notify_backup()`/`spawn_auto_backup()` 挂在哪些写命令与落地脚本;`.auto.lock` 互斥语义与陈旧阈值变;`ADATA_NO_AUTO_BACKUP` 等禁用开关增删/语义变;计划任务与写方挂钩的主/兜底定位变化)⑨ **锚点维度变更**(`data_anchor()` 组成项增删——2026-09-29 新增 `parquet_v2` 全量,现为**在役 lake 全数水位**(2026-10-30 实测 9 个 + 注册项 `bt` 恒 `-1/-1`；实键以 `backup anchor --json` 的 `lakes` 为准,别抄数量) + `fact_1min` 最新月 + `parquet_v2` 全量 + 元数据目录;增删会让 `auto` 判定口径与旧快照 `data_anchor` 匹配关系一起变) | `AGENTS.md`(定位段「整仓快照备份」)→ **`.agents\docs\备份体系.md`**(体系正本:目标原则/资产地图/档位/硬链接/锚点与 auto·hook/恢复/保留/演练/边界)→ `.agents\docs\投资系统总纲.md`(**§附：关键路径与数据规格**，「备份快照区」行)→ `.agents\docs\高频任务配方.md`(日更 ⑨/⑨b + 「整仓快照备份」节)→ `README.md` → **`.agents\skills\backup-cli\`** 技能的 `SKILL.md` + **三个 references**(`命令手册.md`=子命令参数/输出样张/退出码/失败处置、`锚点与自动备份.md`=锚点构成·`auto` 判定·写方挂钩·hook、`恢复与演练.md`=恢复流程与演练) → `docs\质检\恢复演练_*.md`(口径与结论)→ 方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`(**存档**:旧数字不动,只加口径/结论说明) |

- 其余资产按同一格式追加:先写"变更信号",再按 **必驻层 → 详情 docs → 技能 → README → 子仓/产物 README → 存档** 排链路。
- ⚠️ 单位口径是本轮实锤:**`backup` 输出的 GB/MB 是 1024 进制,而 AGENTS.md/关键路径 里的
  "88.2 GB"、"11.2 GB"等是 1000 进制** → 同一事实两种写法,判"数字过期"前先换算,
  别把单位差当成体量漂移(换算表见 `.agents\docs\备份体系.md` 文首)。

## 4. 任务路由

| 任务 | 读 |
|:--|:--|
| **🔴 交付前必跑：台账↔权威源 + 命中三档**（"台账这个数过没过期、文档里的旧值该怎么分档"） | **跑 `%PY% .agents\skills\doc-sync\references\文档同步自检.py --all`**（`--fresh` 台账新鲜度 / `--facts` 声明作用域三档 / `--sweep` 未登记声明方 / `--list` 看哪条事实缺解析器）；细则 references\事实台账.md §3 |
| **结构计数/口径值对不上（"这个数到底是多少、谁在写它"）** | **references\事实台账.md** + 跑 `%PY% scripts\v2\质检\事实台账.py --drift` |
| 建事实基线 / 写探针脚本（数据类：库/表/池/备份样张） | references\基线探针.md |
| 判断"这条是不是过期、该怎么改" | references\过期类型清单.md |
| 终检 / 行尾·BOM / grep 语义 / 提交 / 记忆维护 | references\核验与交付.md（脚本一律用 `scripts\v2\质检\文档守卫.py`） |
| **大轮次协作**（分域审查 / 审执分离 / 执行 agent 边界） | references\并行分工.md |
| **守卫脚本**（BOM·行尾比对 / 过期串归零 / 事实漂移，「合理保留」四类判读） | references\守卫脚本.md |

## 5. 维护本技能

- 每轮同步发现**新的过期类型** → 追加进 references\过期类型清单.md(带实锤例子与判据)。
  ⚠️ 该文件的**类型数**已登记进 `.agents\state\事实台账.json`（`过期类型数`）并配机械解析器
  ⇒ 加了类型不改台账，`文档同步自检.py --fresh` 当场判红（这是它自己漂过 13→14→15→16 四次的反制）。
- 新增/改名一条台账事实 → **必须**在 references\文档同步自检.py 的 `RESOLVERS` 里加一行解析器，
  否则 `--fresh` 对它是 `NO_RESOLVER` 判红（fail-closed：核不了的新鲜度 = 结构性假绿风险）；
  确实只能人工的，写 `"freshness_exempt": "<理由>"` 显式豁免，**不许静默 SKIP**。
- 探针覆盖到新资产(新库/新 CLI/新目录) → 更新 references\基线探针.md 的清单表
- 命中"必须同步的对象"(§3)里登记过的资产变更 → 按该行链路走完,别只改正本
- 本技能自身也是文档:项目结构变化后回看 §2 与 references 是否还成立
- 改完技能**必跑** `%PY% scripts\v2\质检\技能体检.py`(0 硬失败)→ `--sync`。镜像/三副本规则的正本是
  `.agents\docs\技能体系.md` §4~§5（改了 `mtw` 还要手工同步 `apps\sim_train\mtw.skill.md`）—— 本技能不再复述。
