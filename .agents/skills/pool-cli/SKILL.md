---
name: pool-cli
description: 'A-data 股票池 CLI 驱动手册(ducklake_pools / strategy pool 12 子命令)。用户说「建股票池/建个池子」「刷新池/refresh 成分」「查池/池里有哪些票/成分股列表」「加票/删票/导出池」「时点解析/区间解析(resolve)」「这池有没有前视偏差/静态池还是规则池/时点正不正确」「建池脚手架/池库体检/池资产台账」时用;或提到 strategy pool、pool_members、csi800、中证800、沪深300、all_listed、universe、pit 时点、区间制成员、pool create --check、resolve --strict 时使用。给策略配 CONFIG.universe / universe_mode 也用它;回测执行走 backtest-cli,策略文件走 strategy-dev。'

---

# A-data 股票池 CLI 驱动手册(pool-cli)

> 代码正本 `apps\strategy_rs\src\pool.rs`(Rust 引擎 12 子命令 + 14 组内嵌测试,2026-10-30 实测 `grep -c '#\[test\]'`)+ `apps\strategy\universe.py`(Python 消费端:universe 校验/解析/指纹);
> envelope 与退出码契约 `.agents\docs\CLI接口规范.md`(与数据层同契约)。
> **渐进披露**:本技能按需读 `references\`:**命令手册**(逐命令参数/envelope/失败处置)、**池语义与设计**(区间制/pit/指纹/解析三语义)、**已知问题与陷阱**(动手前命中场景先查)、**新增池指南**(建池五步/静默空池)、**池清单与刷新节奏**(逐池清单)、**池资产台账**(体检生成物)。**找命令**:`%PY% scripts\v2\adata.py help`(全域命令面)—— ⚠️**池子命令不在其中**(`strategy pool` 是 `strategy.exe` 的 Rust 子命令、不在 `CLI注册表`;`adata help` 里只有「工作台 中证成分区间重建 / 补落调样公告」这类池相关作业),池命令一律以本技能 §1 为准。

## 0. 铁律(违反必错或必翻车)

1. **二进制与成败判据**:`E:\A-data\scripts\md_tools\target\release\strategy.exe pool <子命令>`;
   全局旗标 `--json`(envelope schema=1)/ `--db <目录>`(默认 `E:\A-data\ducklake_pools`——**2026-09-29 起是 lake 目录**,
   不是 `.duckdb` 文件)。
   退出码 0 成功 / 1 rejected(池已存在·空规则结果·**写方冲突**)/ 2 bad_args / 3 error;
   先看退出码再看 JSON。**禁止 `| tail` 收尾**(吞退出码,2026-09-24 fmt 门破防同款)。
2. **锁语义(2026-09-29 lake 化后)**:池库是 DuckLake(`ducklake_pools\`),**MVCC——没有"写时独占",
   读者(含常驻只读)不再挡住写方,`refresh` 也不再需要避日更写入窗口**。唯一约束是 catalog.db 为 SQLite WAL **单写者**:两个**写方**不要并发(如 `refresh` 与另一个 `pool` 写命令、
   或与池库回填脚本)。纯读子命令(list/show/resolve/log)只读短连接。
   连接已 `harden()`(禁扩展 autoload,icu 联网挂死同款防呆)。
3. **静态池 pit=0 无时点**(回测全程可用、成分前视偏差知情使用);**pit=1 才时点正确**。
   但 pit 标志按"规则 SQL 是否返回区间列"**机制判定**,不保证语义——历史上 `csi800_mainboard`
   曾标时点正确而实为静态成分(区间继承静态池);2026-09-26 起已按 csindex 公告链重建为**真时点**
   (区间表 `index_cons_history`,floor=2022-01,区间随调样真变化)。判池真伪仍须三步实测:
   看 `pool list` 的 kind/pit → 用 `resolve --at` 双时点对拍 → `show` 看规则 SQL 的区间来源
   (继承静态池 = 失真;细节见 已知问题与陷阱.md §1)。
4. **规则 SQL 契约**:单条 SELECT(可含 `--` 注释),首列须名 `ts_code`,列形 1 列(全区间常量)
   或 3 列 `ts_code, valid_from, valid_to`(真实区间);引用业务库表加 `biz.` 前缀;
   返回 0 行拒绝覆盖(空池保护)。池名仅 ascii 字母数字与 `_ -`(≤64 字符)。
5. **写操作语义**:`refresh`=覆盖重物化(先删后插,单事务+pool_log 留痕,每次会把 pit 重算为
   机制判定值——手工改 pools.pit 会被下次 refresh 打回);静态池不能 refresh(用 add/rm 调整);
   `import` 同名须 `--replace`;`rm` 缺省保历史(区间关到前一日),`--all` 才整只抹除;
   `drop` 必须显式 `--yes`(级联删成员)。
6. **解析语义三模式,别混用**:`resolve --at D` 单时点在池;`resolve --from A --to B` 区间重叠
   并集(默认);**逐日成员约束(2026-09-30 起可用)** = 策略 `CONFIG.universe_mode="daily"`
   + `universe=["pool:<名>"]` —— 数据源期把"当日是否在池"物化为 `bars.in_universe` 列,
   信号 SQL 一行 `WHERE in_universe` 即得(旧写法:各策略在 fin_sql 里自行 join 区间表,已退役)。
   并集仍决定**物化哪些代码**,daily 只多一列、不改并集语义(详见 池语义与设计.md §4)。

## 1. 命令速查(逐命令参数/envelope 字段/失败处置见 references\命令手册.md)

| 命令 | 一句话 | 关键点 |
|:--|:--|:--|
| `init` | 建库建表(幂等) | 库已存在,一般无需手动 |
| `list` | 池清单 | kind(static/rule)+pit+asof+成员数/区间数;`empty`=规则池未物化(人读加 ⚠) |
| `show <名> [--limit N]` | 元数据+规则SQL+成员样本 | 样本区间 NULL 显示为 9999-12-31 |
| `import <名> <csv>` | 导静态池 | 1~6 位码自动补后缀;CSV `# asof:` 注释自动取;同名须 `--replace` |
| `create <名>` | 登记规则池 | `--sql S`/`--sql-file F`(自动剥 BOM);**`--check`=登记前编译校验,不过不登记**;**只登记不物化**,须再 refresh |
| `refresh <名> [<名>...]` | 规则物化(**可多个池一次刷**) | 覆盖重写;`biz.` 自动 ATTACH;只须避开其它写方(lake MVCC 读者不挡) |
| `add <名> <码...>` | 加票 | `--from` 缺省全区间起点;该时点已覆盖自动跳过 |
| `rm <名> <码...>` | 除票 | `--from` 缺省今日、历史保留;`--all` 整只抹除 |
| `resolve <名>` | 解析代码集 | `--at` / `--from --to`;`--count` 只数;缺省逐行码可管道;**`--strict`=规则池未物化判 rejected**(默认只 warning) |
| `drop <名> --yes` | 删池 | 级联删成员,危险操作 |
| `export <名> --out f.csv` | 导出 CSV | 含 valid_from/valid_to 两列;原子 .tmp→改名 |
| `log <名> [--limit N]` | 变更留痕 | seq 倒序;每次写操作一条 |

## 2. 典型任务配方

```bat
:: 建规则池(三步:登记+校验 → 物化 → 自检;物化时只要没有别的写方在跑即可)
:: 脚手架可直接生成模板与命令：python scripts\v2\质检\新池脚手架.py --name mypool --type rule --desc "口径说明" --out-dir <任务目录> [--run]   (缺省只出计划,不写库)
strategy.exe pool create mypool --sql-file rule.sql --desc "一句话说明(别留空)" --check
strategy.exe pool refresh mypool --json          :: 成本≈0.2~0.5ms/行(5,563 段实测 2.3s;2026-09-30 写入路径优化)
strategy.exe pool resolve mypool --count --strict  :: 0 行即失败(兜住静默空池)

:: 查池:先清单 → 下钻 → 时点/区间解析(直接管道给下游)
strategy.exe pool list
strategy.exe pool show csi800_mainboard --limit 5
strategy.exe pool resolve mypool --at 20240104 --count
strategy.exe pool resolve mypool --from 20220101 --to 20260828

:: 策略引用:CONFIG["universe"] = ["pool:mypool"](可混 csv:<路径> 与裸 ts_code)
:: 需要"当日是否在池"的逐日约束再配 CONFIG["universe_mode"] = "daily"(数据源期物化 bars.in_universe)
:: ⚠️ 消费路径 = 回测管线直连(bars="lake" 现场装配);**快照机制 2026-09-28 已退役**
::    (2026-10-30 核实:`strategy snapshot` 子命令已从源码/二进制移除;解析指纹随 run.json 的 pool 块落盘)
```

## 3. ducklake_pools 现状（结论 + 路由）

> **45 个池 = 16 规则池（全部 pit=true，含 5 个 ETF 池）+ 29 静态池**（2026-10-30 `pool list --json` 复测同值；权威命令见 `.agents\state\事实台账.json` 的「池数」）；库形态 `E:\A-data\ducklake_pools\`
> （lake：catalog.db + data\*.parquet；**小表数据多内联在 catalog**，别扫 parquet 核对）。
> 逐池清单（口径/规模/floor/归档脚本）、口径注意、刷新节奏、体检与台账 → **references\池清单与刷新节奏.md**。
> 2026-10-01 新增 **`b2_lowvol_800`**（B2 专用：中证800真时点 ∩ 上月末60日波动率∈(1.2%,3%)，月度调仓；
> 规则 SQL 正本 `工作区\B2专用池_20260930\b2_lowvol_800.rule.sql`，池库内亦存 `rule_sql`）。

六条最常踩的：
1. 🔴 **中证链「换股吸收合并」公告**（正文只写「自 X 退市日起」、**不含日期**）用 `stock_universe.delist_date` 回填生效日；
   **回填不出的公告不落库 + 显式告警**（不是静默剔除）；退市日确定后重跑即自愈（细节 → 已知问题与陷阱.md §10）。
2. **池库卫生三条断言**（`池库体检.py`，已进门禁）：`kind='rule'` ⇒ `pit=true`；池名不得含 `probe`/以 `_` 开头；
   **池集合必须与 `references\池资产台账.md` 一致** ⇒ 改池后重跑 `池库体检.py --out <台账路径>` 更新台账。
3. **成员数口径**：人读表 `list`/`show` 的**成员列 = 去重代码数**、`show` 另给「区间 N 条」；
   `--json` 才有 `intervals`（含已退市与调样往复的全历史段数）。单时点在池数必须用
   `resolve --at <日> --count`（all_listed 5,841 段 vs 单时点 5,563）。**早于池 floor 返回空且
   rc=0（默认模式；`--strict` 下为 rejected rc=1）**（静默空池，见 新增池指南.md §4.2）。
4. ✅ **中证系锚点日断崖 2026-10-01 已修**（曾波及全 5 个中证池 + csi800_mainboard +
   b2_lowvol_800，且 `universe_mode="daily"` 逐日列同样失真）—— 见 已知问题与陷阱.md §9。
5. ✅ **`resolve --strict` 已覆盖「请求时点 0 行」**（2026-10-01 修复）：此前只对「规则池未物化」
   判 rejected，区间不覆盖时点仍 rc=0 —— 月度池（`b2_lowvol_800` 末段止 2026-10-31）不 refresh
   就静默归零而自检恰好放行。现 0 行即 rejected（不加 strict 仍 rc=0 + `warning`）。
6. **刷新节奏**：中证系每年 6/12 调样后重跑重建脚本 → `refresh`；**`b2_lowvol_800` 须月度 refresh**；
   预增池财报季（4/8/10 月）后重跑存档脚本 → `refresh`。新增池走 新增池指南.md。

> **池资产体检 / 台账（2026-09-30）**：`python scripts\v2\质检\池库体检.py`（人读）/ `--json` / `--out <md>` 出台账 ——
> 池清单（pit 时点对拍）+ `index_cons_history` 区间审计（重叠/抽样日守恒）+ 静态池警示；
> 台账正本 `references\池资产台账.md`（**生成物**，`--out` 覆盖生成、别手改；改池后必须重跑，否则门禁「池库体检」域判池集合不一致）。消费侧一行引用：
> `CONFIG.universe=["pool:<名>"]`，需要逐日成分约束再配 `CONFIG.universe_mode="daily"`。
> `--db <lake 目录>`（2026-09-30 新增）可体检非产线/scratch lake；该库无 `index_cons_history` 时自动跳过区间审计。

## 4. 何时读哪个 reference

| 场景 | 读 |
|:--|:--|
| 写命令参数、envelope 字段、失败处置、CSV/代码规范化 | references\命令手册.md |
| 判时点正确性、写规则 SQL、指纹与 universe 解析、池层设计 | references\池语义与设计.md |
| 动 csi800_mainboard、建池前、评估前视对结论的影响 | references\已知问题与陷阱.md |
| **新增池（五步清单 / 规则 SQL / 静默空池 / 收尾）** | references\新增池指南.md |
| 45 池逐池清单、刷新节奏、体检与台账限制（**台账正本** = `池资产台账.md`，生成物别手改） | references\池清单与刷新节奏.md |
