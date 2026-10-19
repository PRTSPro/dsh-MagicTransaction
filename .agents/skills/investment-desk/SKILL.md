---
name: investment-desk
description: 'A-data 投研台：知识库(E:\投资知识库，md_tools kb) + 下单前建议闭环。本技能应在用户要求"查知识库/库里有没有这条/我的纪律是什么/这条知识可靠吗"、"下单前给个意见/这个信号能不能做/帮我评估这笔交易"、"复盘上次建议/建议台账/我做了没做"、"把这条知识入库/知识库体检/知识库门禁"时使用，或提到 md_tools kb、kb advise/search/stats/log/review、ADATA_KB_VAULT、decide 签字、DEC-4/DEC-10/DEC-11、底线集、知识库质检.py 时使用。行情数据与日更走 data-cli；回测执行走 backtest-cli；策略文件走 strategy-dev。'
whenToUse: '当用户说「查查知识库/有没有这条知识/我的仓位纪律是什么/这个信号能做吗/帮我评估这笔交易/我该买多少/复盘一下上次的建议/那条建议后来对了吗/把这篇研报入库/知识库体检」等，或 Agent 需要在**下单前**给建议·规劝·约束、需要引用纪律规则、需要把外部结论或本机实测沉淀进知识库、或要跑 md_tools kb 与 质检\知识库质检.py 时。⚠️ 这是**判读与路由层**：口径在 Rust(kb.rs)、事实数据在七个 lake —— 本技能不复制数据、不自己算基率、不替代 data-cli/backtest-cli。'
---

# 投研台（investment-desk）：知识库 + 建议闭环

> 三层职责（设计正本 `工作区\投资知识库_20261006\设计方案_20261006.md`，DEC-1~DEC-13）：
> **知识层** `E:\投资知识库\`（markdown 卡片，独立 git 仓）｜**计算层** `scripts\md_tools\src\kb.rs`
> （检索 BM25 + 底线集裁决 + 事件基率，**只读、不联网**）｜**执行层** 本技能（判读与话术，**不藏业务逻辑**）。
> 细节与陷阱 → `references\口径与陷阱.md`；**入库正本 → `references\入库规范.md`**；**维护 → `references\维护手册.md`**；卡片契约 → vault 的 `_模板\卡片模板.md` + 设计正本 §3.4。

## 0. 铁律（违反必翻车）

1. **没有证据就说没有**：库内无命中 / `verdict=insufficient` / 基率关闭时，**必须直说「证据不足，不给方向性判断」**。
   **禁止**用叙事、常识或印象补一个方向（DEC-12）。
2. **基率默认关闭**（DEC-13，2026-10-06 实测口径错误：原口径用「下一个同类事件」当持有期末，
   报出的 +1675%/−96% 实为**跨年总涨跌**）：要看必须**显式**加 `--with-baserate`，
   且 **不得据此下单**；`baserate.enabled=false` + `note_disabled` 就是这条的机器回显。
3. **`decide` 未签字只有引用权**（DEC-4）：`rules[].signed=false` 或检索行带 `*` 时，
   只能说"候选纪律、未经签字、约束力为零"。**不许**拿它否决或放行交易。
4. **`inform` 永远不构成买卖理由**（DEC-2）：命中 inform 的内容一律标「背景，不构成买卖理由」。
5. **来源四分类必须分开写**（DEC-10）：`[本机实测: 表/SQL]`、`[知识: 卡片 id]`、`[外部: 本地存档 + 抓取时间]`、`[推断]`。
   **联网得到的结论一律 `[外部: …]`**，但**卡片正文不得出现裸 `http(s)://` 链接**（2026-10-10 新规）：
   先把网页/文档抓到 `E:\投资知识库\95-网页存档\`，卡片里只写 `[外部: 标题](95-网页存档/<file>)（抓取 2026-10-10）`；
   原始 URL 只记在 `95-网页存档/README.md` 索引。**抓取不可达（付费墙/403）⇒ 不写卡，只进 `0-索引\待验证.md`**（铁律 13 / `references\入库规范.md` R11.4；旧写法「写来源名 + 不可达」2026-10-12 起作废）。
   外部结论**不得与本机实测混在一句里**。
6. **解析必须回显**（DEC-11）：入口是自然语言，`kb advise` 的 `parsed{code,dir,reason,price,stop,hold_days}`
   要**原样回显并请用户纠正**；理解错了当场改，不许默默按自己的理解走。
7. **过期知识显式标注**：引用前看 `review_by`，早于今天即写「已过期未复核」，**不许**把过期结论当现状
   （研报卡按发布日 +1 年设保质期 ⇒ 历史研报**必然**已过期）。机器侧（2026-10-06）人读视图打「⏳ ⚠ 已过保质期 N 天」、
   `--json` 给 `shelf_life_days`（负 = 已过期）与 `expired`。⚠️ **参照日不是今天**：`kb search` 用今天、`kb advise` 用**基准日**
   —— 同一张 2018-11-27 研报卡，今天看「已过期 2772 天」，`--asof 20190115` 看「还剩 43 天」。
8. **Agent 只 create/append，不静默改已有卡片**（DEC-6）：行情/财务/指标/公告**事实**禁止入正文，
   只存"哪张表怎么算"的指针；写入走 `scripts\v2\落地\知识库入库.py`（.tmp → 原子替换）。
9. **运行记录不是知识卡，但也绝不许"静默消失"**（2026-10-06 lead 定案）：建议台账等日志类 `.md` 必须带
   frontmatter + `kb_index: false` **显式**排除出检索面；vault 里任何 `.md` 的**解析失败数必须为 0**
   （kb.rs 对解析失败只打一行 stderr WARN 就丢 ⇒ 检索里等于不存在，人却以为入库了）。

10. **取代链：已被取代的结论不许当现行结论**（G，2026-10-06）。`superseded_by` 非空的卡**不进检索面**；
    检索没命中 **≠** 库里没有 —— 也可能是「已被取代」，看 `kb search` 的被滤注脚与 `kb stats` 的取代链段。
    **`--asof` 只保证「这条知识在基准日已经存在」，不保证「当时还没被推翻」**：回看历史决策时，
    要用 `supersedes`/`valid_from`/`valid_to` 自己判断当时哪条有效。发现新旧冲突**不要自己改卡**，
    报告给用户、由他决定取代关系（只认人工登记的指针，不做相似度自动取代）。

11. **卡片内禁止裸网络链接**（2026-10-10；质检 K13 命中即 FAIL，`95-网页存档\` 目录豁免）：正文不得出现 `http(s)://`；
    外部内容一律先存档到 `95-网页存档\`（PDF/HTML/JSON 或转出的 `.md`），卡片只链本地副本，原始 URL 只留该目录 README 索引。

12. **入库须提炼，禁整段复制**（2026-10-10）：入库不是**搬运** —— 正文必须是「自己的话」提炼的「主张 + 依据强度
    + 适用边界 + 证伪判据 + 连接」（`references\入库规范.md` R2）；禁原文整段 / 机械截断 / 模板填空；**脚本只落盘、不生成内容**。

13. **无信源不入库（禁自撰）**（2026-10-12，用户定）：**禁止**无确切权威信源就自主撰写知识卡（含"通识提炼"式自撰）；
    写卡前必须先把信源原文抓存 `95-网页存档\` —— 能转 Markdown 的转 Markdown（`scripts\v2\落地\知识库源存档.py`），
    不能转的原样存档；抓取不可达（付费墙/403）**不得凭记忆写卡**，只能进 `0-索引\待验证.md`。信源分级与细则见入库规范 R11。

## 1. 任务路由（先查表再动手）

| 场景 | 走哪条 |
|:--|:--|
| 给了标的 + 方向/纪律疑问（"这个能做吗"） | **`kb advise`**（下单前必跑）：底线集裁决 + 市场数字 + 命中纪律/背景 |
| 找库里的知识 / 找方法论 / 找纪律原文 | **先 `kb find` 定位、再 `kb search` 补语义**（路由理由见 §2 末） |
| 已知一句原文或术语，要找它**出现在哪个文件哪一行** | **`kb find PATTERN`**（grep 优先：绝对路径 + 绝对行号 + 行窗，可直接喂 `read` 的 offset） |
| 库体检 / 有无腐烂（无来源、过期、未签字、口径漂移） | `md_tools kb stats` + `python scripts\v2\质检\知识库质检.py` |
| 「这条结论过时了吗 / 被取代了吗」 | `kb stats` 看**取代链段**（已被取代 N 张 / 悬挂 / 不对称）+ 看卡片的 `superseded_by`/`valid_to` |
| 回看建议、D+1/D+5/D+20 到期复查 | `kb log` / `kb review`（按**卡内基准日 + 交易日历**算，不读系统时钟）；`--month YYYY-MM` 取整月、`--write` 落月报 |
| **「这工具会不会骗我 / 自检」** | `kb self-check`：在**真库真数据**上逐条验证 9 项诚实性保证（丢卡/无来源/检索不硬凑/过期标注/取代链/前视闸门/方向判断/无止损不放行/基率默认关）。**SKIP ≠ 通过**（缺样本时该保证没被真数据检验过）；任一 FAIL ⇒ rc=1 |
| **回填「我做没做」**（归因闭环的输入） | **`kb decide --date D --code C [--seq N] (--did|--not) [--why T]`** —— 只对**已存在**的建议台账回填，**默认不覆盖**（决定是事实记录，静默改写会让归因失真） |
| 入库新知识（研报/公告/实操/外部资料） | **先读 `references\入库规范.md`**（R1~R11：**禁脚本生成 / 机械截断 / 无信源自撰**）；落盘走 `scripts\v2\落地\知识库入库.py` |
| 库外事实（源协议、法规、行业惯例、有没有现成轮子） | **先抓存再写卡**：`%PY% scripts\v2\落地\知识库源存档.py --url <URL>`（**能转 MD 转 MD，不能原样存**）→ 卡片标 `[外部: 标题](95-网页存档/<file>)（抓取 时间）`；**禁止裸 `http(s)://` 入卡**，原始 URL 只留 `95-网页存档/README.md`；**抓不到 = 不许写卡**（只记 `0-索引\待验证.md`）。能本机实测的**先本机实测** |
| 行情/财务/指标/公告**事实数据** | 走 `data-cli`（本技能只存指针、不复制）；实盘账本/操作单/undo 走 `live-cli` |

## 2. 机器接口（准确用法与默认值）

```bash
%PY% = E:\A-data\.venv\Scripts\python.exe
$MD  = E:\A-data\scripts\md_tools\target\release\md_tools.exe   # envelope schema=1 走 stdout，人读日志走 stderr
$KB  = E:\投资知识库                                            # vault；--vault DIR 或环境变量 ADATA_KB_VAULT 可覆盖
```

| 命令 | 准确用法 | 默认值 / 关键字段 |
|:--|:--|:--|
| stats | `md_tools kb stats [--vault DIR] [--json]` | `n_cards`=**纳入检索**（另 `n_cards_total`/`n_excluded`/`n_parse_failed`）、分级/`no_source`/`decide_signed`（**只数纳入**）+ 台账进度 `ledger{}`；只读、秒级 |
| search | `md_tools kb search TEXT [--level decide|inform] [--tag T] [--limit N] [--vault DIR] [--json]` | **`--limit` 缺省 8**；TEXT 可多段（空格拼接）；无 `--json` 时人读表 |
| find | `md_tools kb find PATTERN [--glob] [--fm] [--path-only] [--case] [--level L] [--tag T] [--context N] [--limit N] [--vault DIR] [--json]` | **grep 优先通道**：逐行**字面**匹配；**空格分词 = AND**；缺省只搜正文（`--fm` 含 frontmatter、`--path-only` 只认路径即标题/日期/机构）；输出**绝对路径 + 绝对行号 + 行窗**（`--context` 缺省 2），可直接喂 `read` 的 offset。⚠️ `--glob` 是**布尔开关**（不带值）；`--json` 给 `files[]{rel,path,path_hit,lines[]}`，未命中 **rc=1**（2026-10-08 审查 KB-3 补齐） |
| decide | `md_tools kb decide --date D --code C [--seq N] (--did|--not) [--why T] [--force] [--vault DIR] [--json]` | **回填决定**。只对已存在的建议台账回填（否则 rc=1 拒，不造孤儿记录）；已存在决定**默认拒绝覆盖**（`--force` 才改）；未填原因写成「（未说明）」而不是留空 |
| advise | `md_tools kb advise --code C --dir long|short|watch [--reason R] [--price P] [--stop S] [--hold-days N] [--asof YYYYMMDD] [--with-baserate] [--batch FILE.json] [--vault DIR] [--json]` | `--code`/`--dir` **必填**（其余可空）；骨架 `parsed/verdict/as_of/market/baserate/rules/evidence/informs/disconfirm/provenance`，**缺字段=bug**。`--batch FILE.json` = 批量裁决（**契约 A：任一被拒则 rc=1**） |
| log / review | `md_tools kb log [--days N] [--json]`（台账清单，只读文件**不连库**）· `md_tools kb review [--days N] [--json]`（D+1/D+5/D+20 复查，只读 biz；到期 = 卡内基准日 + 交易日历，**不读系统时钟**，可复现） |
| self-check | `md_tools kb self-check [--json]` | **9 项诚实性保证**跑真库真数据；**SKIP ≠ 通过**（缺样本未被真数据检验）；任一 FAIL ⇒ rc=1 |

- 退出码与全仓同源：`0` 成功 ｜ `1` **reject（触及底线，禁止放行）** ｜ `2` bad_args ｜ `3` 内部错误。
- `advise` 命中底线集即 `verdict=reject` 且 **rc=1**（如 `BASE-01` 止损在现价反向侧、`BASE-02` 数据不新鲜）——
  **rc=1 不是"命令出错"，是"不许做"**：照实转述 `rules[].detail`，不许绕过、不许重跑凑通过。
- 建议自动落 `90-日志\建议\`（task-1 起；落盘失败只 WARN、不影响建议本身，JSON 回显 `ledger.log_path/error`）。

- 🔴 **为什么检索要 grep 优先**（外部预注册研究实测，不是偏好）：用**人工/模型写的摘要索引**去路由，
  金标文档定位率只有 **52.0%**，而 search-then-read（grep）是 **80.4%**；端到端准确率 47.1% vs **72.5%**，
  错误率 52.9% vs **27.5%**。机理是 **44% 的问题与自己的金标摘要没有任何共同词** —— 索引会把 Agent 指到**错文件**。
  ⇒ 先用 `kb find` 拿到真实文件与行号（可核对），再用 `kb search` 补 BM25 语义召回。
- 🔴 **知识前视闸门**（2026-10-06）：`kb advise --asof D` 回看时，知识库**也**会按知识日期
  （研报卡 id 前缀 `RP-YYYYMMDD`/`LIT-YYYYMMDD`，2026-10-11 修 KB-01：此前只认 RP-，LIT- 精华卡整体漏闸）**截断到基准日**，被滤条数**显式上报**（「⏳ 另有 N 条知识因发布于基准日之后被排除」）。
  `METHOD/PRAC/DISC` 这类方法论与纪律卡无时点、任何基准日都可用。**引用历史结论前先确认它当时已经存在。**
- ⚠️ **检索面去噪**：卡片模板行（行级 DF ≥ 30% 的重复行）**不入 snippet**；结果做**标题系列多样性**
  （同系列在前段最多 2 条、不足则回填）。所以看到「同系列只出现 2 条」不是漏检，是排序偏好。
## 3. 输出骨架（照抄顺序，别自创）

1. `parsed` **回显**（铁律 6）→ 2. `verdict`（pass/warn/reject/insufficient）+ `as_of` →
3. `market` 5~8 个**带分位数**的数字（DEC-5：用数据不用叙事）→ 4. `baserate`（默认关闭；开了也须带
`n_slices_tried` 与**幸存者偏差**声明）→ 5. `rules` 逐条（id/是否签字/通过与否/detail）→
6. `evidence`（decide 级引用）与 `informs`（**显式标"不构成买卖理由"**）→ 7. `disconfirm`（这条建议最可能错在哪，照实说）→
8. `provenance`（四类来源分开）。

**证伪义务**：凡给结论，必须同时能说出「什么数据出现就说明我错了」（判据取自卡片「判据」段）；
说不出判据的结论不许给（DEC-7：能证伪 > 好读，接受啰嗦）。

## 4. 自检与门禁

- 改本技能后：`python scripts\v2\质检\技能体检.py`（**0 硬失败**）→ `--sync`（镜像到 `.dsh\skills`）。
- 改 vault 卡片后：`python scripts\v2\质检\知识库质检.py`（K1~**K14**；**无来源卡片即判红**；K13 裸链接、**K14 未加工原文摘录**；低质清理与判据维护见 `references\维护手册.md`）。
- 交付前：`python scripts\v2\质检\门禁.py --fast`（「知识库域」**能红**，与其它域并列）。
