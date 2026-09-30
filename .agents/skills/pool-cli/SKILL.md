---
name: pool-cli
description: A-data 股票池 CLI 驱动手册(ducklake_pools)。本技能应在用户要求"建股票池/建个池子"、"刷新池/refresh 成分"、"查池/池里有哪些票/成分股列表"、"加票/删票/导出池"、"时点解析/区间解析(resolve)",或问"这池有没有前视偏差/静态池还是规则池/时点正不正确",或提到 strategy pool、pool_members、csi800、中证800、沪深300、all_listed、universe、pit 时点、区间制成员时使用;给策略配 CONFIG.universe、数据源选池、判池真伪也应使用本技能。回测执行与数据源命令走 backtest-cli;策略文件开发走 strategy-dev。
whenToUse: "当用户说「建股票池/刷新池/查池/池里有哪些票/中证800/成分股/成分前视/universe/池 resolve/加票/删票/静态池/规则池/时点正确」等,或 Agent 需要驱动 ducklake_pools（2026-09-29 由 pools.duckdb 迁入）、给策略配 universe 时。"
---

# A-data 股票池 CLI 驱动手册(pool-cli)

> 代码正本 `apps\strategy_rs\src\pool.rs`(Rust 引擎 12 子命令 + 11 组内嵌测试)+
> `apps\strategy\universe.py`(Python 消费端:universe 校验/解析/指纹);
> envelope 与退出码契约 `.agents\docs\CLI接口规范.md`(与数据层同契约)。
> 本技能渐进披露,按需读 `references\`:**命令手册**(逐命令参数/envelope/失败处置)、
> **池语义与设计**(区间制/pit/指纹/快照衔接)、**已知问题与陷阱**(动手前命中场景先查)。

## 0. 铁律(违反必错或必翻车)

1. **二进制与成败判据**:`F:\A-data\scripts\md_tools\target\release\strategy.exe pool <子命令>`;
   全局旗标 `--json`(envelope schema=1)/ `--db <目录>`(默认 `F:\A-data\ducklake_pools`——**2026-09-29 起是 lake 目录**,
   不是 `.duckdb` 文件)。
   退出码 0 成功 / 1 rejected(池已存在·空规则结果·**写方冲突**)/ 2 bad_args / 3 error;
   先看退出码再看 JSON。**禁止 `| tail` 收尾**(吞退出码,2026-09-24 fmt 门破防同款)。
2. **锁语义(2026-09-29 lake 化后)**:池库是 DuckLake(`ducklake_pools\`),**MVCC——没有"写时独占",
   读者(含常驻只读)不再挡住写方,`refresh` 也不再需要避日更写入窗口**。唯一约束是
   catalog.db 为 SQLite WAL **单写者**:两个**写方**不要并发(如 `refresh` 与另一个 `pool` 写命令、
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
| `list` | 池清单 | kind(static/rule)+pit+asof+成员数/区间数 |
| `show <名> [--limit N]` | 元数据+规则SQL+成员样本 | 样本区间 NULL 显示为 9999-12-31 |
| `import <名> <csv>` | 导静态池 | 1~6 位码自动补后缀;CSV `# asof:` 注释自动取;同名须 `--replace` |
| `create <名>` | 登记规则池 | `--sql S` 或 `--sql-file F`;**只登记不物化**,须再 refresh |
| `refresh <名>` | 规则物化 | 覆盖重写;`biz.` 自动 ATTACH;只须避开其它写方(lake MVCC 读者不挡) |
| `add <名> <码...>` | 加票 | `--from` 缺省全区间起点;该时点已覆盖自动跳过 |
| `rm <名> <码...>` | 除票 | `--from` 缺省今日、历史保留;`--all` 整只抹除 |
| `resolve <名>` | 解析代码集 | `--at` 单时点 / `--from --to` 区间;`--count` 只数;缺省逐行码可管道 |
| `drop <名> --yes` | 删池 | 级联删成员,危险操作 |
| `export <名> --out f.csv` | 导出 CSV | 含 valid_from/valid_to 两列;原子 .tmp→改名 |
| `log <名> [--limit N]` | 变更留痕 | seq 倒序;每次写操作一条 |

## 2. 典型任务配方

```bat
:: 建规则池(两步:登记 → 物化;物化时只要没有别的写方在跑即可)
strategy.exe pool create mypool --sql-file rule.sql --desc "一句话说明(别留空)"
strategy.exe pool refresh mypool --json

:: 查池:先清单 → 下钻 → 时点/区间解析(直接管道给下游)
strategy.exe pool list
strategy.exe pool show csi800_mainboard --limit 5
strategy.exe pool resolve mypool --at 20240104 --count
strategy.exe pool resolve mypool --from 20220101 --to 20260828

:: 策略引用:CONFIG["universe"] = ["pool:mypool"](可混 csv:<路径> 与裸 ts_code)
:: loader 只做语法校验;解析在快照导出时执行,代码集+逐来源指纹进快照 manifest
python -m strategy snapshot --pool pool:mypool --start 20220101 --end 20260828 --out base.parquet
```

## 3. ducklake_pools 现状(2026-09-27 实测,以 `pool list` 实时为准)

> 形态:`F:\A-data\ducklake_pools\`(2026-09-29 由 `pools.duckdb` 迁入 DuckLake:catalog.db + data\*.parquet;
> 旧单体库已于 2026-09-29 删除,`ADATA_DB_MODE=legacy` 回落)。小表数据多内联在 catalog.db 里,别去扫 parquet 核对。

39 个池 = **10 个规则池** + **29 个静态迁移池**（2026-09-30 池资产化：新增中证宽基
真时点池 `csi300_pit`/`csi500_pit`/`csi800_pit`/`csi1000_pit`/`csi_a500_pit`）。
规则池:① `all_listed` 在市底池 5,841 只含退市、② `mainboard` 主板 3,425 只(区间继承
all_listed→业务库 stock_universe 的 list/delist)、③ **`csi800_mainboard` 2026-09-26 起真时点**
(csindex 调样公告链免费重建,区间表 `index_cons_history`,官方锚点 cons.xls,覆盖起点
floor=2022-01-01,2022~2026 命中率均 ≥0.996,回测主区间全覆盖;早于 floor 的 resolve 返回空,
见 已知问题与陷阱.md §1)、④ `np_growth2_mainboard` 预增池 v1(连续两期双增;侧表
`np_growth2_intervals`,4,234 条,floor 2022-01)、⑤ `np_growth2v2_mainboard` 预增池 v2
(两段式预告前置;侧表 `np_growth2v2_intervals`,4,264 条,floor 2022-01;十年 +227.4%/夏普 0.60;
两池并存,存档 `元数据\预增池_*_20260926\`)、⑥ **`csi1000_pit` 2026-09-30 新增真时点**
(csindex 调样公告链重建,区间表 `index_cons_history` index_code='000852',官方锚点 cons.xls
2026-09-29/1000 只,2022-06-10~2026-06-12 共 20 次调整出入成对、单时点成员数恒 1000,
floor=2022-06-11;重建脚本 `工作区\MACD中证1000回测_20260930\01_建中证1000成分区间.py`,
年度调样后重跑 + `pool refresh csi1000_pit`;⚠️ 000852 无 tushare `index_weight_monthly` oracle,
时点校验靠官方锚点+成员数守恒,弱于 csi800_mainboard 的逐年命中率门)、
⑦ **中证宽基族 2026-09-30 补齐**(均 pit=true,规则 SQL 同形 `WHERE index_code='XXXXXX'`):
`csi300_pit`(431 段/floor 2022-01、命中率门 ≥0.996)、`csi500_pit`(951 段/floor 2022-01)、
`csi800_pit`(1232 段,官方口径 800=300∪500 合成)、`csi_a500_pit`(578 段/floor 2024-12-14=
首个调样生效次日,中证A500 2024-09 才发布)。**上证50/中证2000/科创50 不在 csindex 调样公告链内**
(实测 0 事件),暂无法用本链路建真时点池 —— 需要时另找源。
静态迁移池 29 个(CHESHI provenance:csi*_real/csi300_manual/liquid_top500~2000/fyp_* 16 个/
research_250·800/market_all/live_800/etf_rotation_21,asof 2026-07-13~09-24 无时点)。

注意口径:`list`/`show` 的成员数 = 全历史区间数(含已退市与调样往复);`resolve --at 今日`
才是当前在池数(all_listed 区间行 5,841 vs 20260924 单时点 5,563;mainboard 3,425 vs 3,195)。
⚠️ `csi800_mainboard` 在锚点日(cons.xls 快照日,今为 2026-09-24)**之后**有断崖,单时点消费
会少计(605→345)——回测用的区间重叠并集不受影响,详见 已知问题与陷阱.md §9(待修)。

**规则池刷新节奏**:`csi800_mainboard` 每年 6/12 中证调样后,重跑 `scripts/v2/落地/中证调样公告落地.py`
→ `中证成分区间重建.py`(校准报告含逐年命中率)→ `strategy pool refresh csi800_mainboard`;
预增池在财报季(4/8/10 月披露后)按 `元数据\预增池_*_20260926\README_启用与刷新.md` 重跑存档脚本
→ `pool refresh`。带区间的池一律**侧表模式**,别用 import/read_csv(见 已知问题与陷阱.md §8)。

> **池资产体检 / 台账（2026-09-30 新增）**：`python scripts\v2\质检\池库体检.py`
> （人读表格）/ `--json`（envelope schema=1）/ `--out <md>`（写台账）—— 输出：池清单
> （含 pit 时点对拍：两个时点成员集是否变化）、`index_cons_history` 区间审计（重叠段 /
> 抽样日成员数守恒）、静态池警示。台账正本 `references\池资产台账.md`（体检输出，可随时重生成）。
> 消费侧一行引用：`CONFIG.universe=["pool:csi1000_pit"] + CONFIG.universe_mode="daily"`。

## 4. 何时读哪个 reference

| 场景 | 读 |
|:--|:--|
| 写命令要精确参数、envelope data 字段、失败处置、CSV/代码规范化规则 | references\命令手册.md |
| 判池是否时点正确、写规则 SQL、理解指纹与 universe 解析、改池层设计 | references\池语义与设计.md |
| 动 csi800_mainboard、建池前、评估前视偏差对结论的影响 | references\已知问题与陷阱.md |
