---
name: data-cli
description: 'A-data 数据层(E:\A-data)CLI 驱动手册——覆盖跑日更/补数据/回补、查行情与K线、算指标(MACD/KDJ)、看数据状态与新鲜度/缺哪天/落后了吗、质检与对账不过、lake 维护、整仓快照(⑨ 步位置与快照红了怎么判)、原始层缺口与补拉，也覆盖解析这些 CLI 的 --json/退出码/失败处置：凡驱动行情库与日更链路的操作即使没点明"数据层"也走本技能（md_tools、build-biz、build-ind、query-ind、archive-month、lake-maintain、backup、import_log、ducklake、事实层）。Use when 用户要跑日更、补数据、查行情/指标、看数据状态或质检、建或核快照、查原始层缺口，或某个 CLI 报错要判处置。边界：股票池走 pool-cli；回测规范走 backtest-cli；策略文件走 strategy-dev；数据源接入与校准走 free-source-data；快照命令细节走 backup-cli。'
---

# A-data 数据层 CLI 驱动手册

> 契约正本 `.agents\docs\CLI接口规范.md`(envelope schema=1 / 退出码 / data 字段)；CLI 全清单 `.agents\docs\CLI清单.md`；
> 坑集 `.agents\docs\已知陷阱.md`。本文件=铁律+机器接口+md_tools 12 顶层子命令+status 判读+路由。
> **统一入口 = `%PY% scripts\v2\adata.py <域> <动词> [参数…]`**（`adata help` 列全部，`adata which` 打真实命令；
> 域/命令唯一真相 `scripts\v2\CLI注册表.py`，判据 = 门禁「CLI 注册表」域）——新写脚本、手工补数优先走它。
> **日更十步逐步操作** → `references\日更十步.md`；**查询三路径与质检** → `references\查询与质检.md`；
> **日更 ⑨ 步快照的位置与判读** → `references\备份快照.md`（命令/档位/清理/恢复 → 技能 `backup-cli`）。

## 0. 铁律(违反必翻车)

1. **退出码是成败判据**:0 成功 / 1 业务失败(部分拉取失败、校验不过、库锁)/ 2 用法错误 / 3 内部错误。**禁止用 `| tail` 等管道收尾**(吞退出码,2026-09-24 fmt 门破防实锤)——单独跑看 `$?`,或 `${PIPESTATUS[0]}`。
2. **写入互斥只剩「同一 catalog 不并发写」**（全线 lake 化；**在役 9 库** biz/fin/idx/pools/ind/crypto/ann/rep/fut，`bt`
   注册项暂留、目录 2026-09-29 已删）：读者可在写入期间并发查询；唯一约束是 catalog.db 为 SQLite WAL **单写者** ——
   `build-biz`/`派生频率落地`/`build-ind`/`pool refresh` 等**写方之间**不要并发（老的写时独占语义只在 `ADATA_DB_MODE=legacy` 时成立）。
   **被锁不杀他人进程**，记「未入库」，幂等自愈 `P = D ∪ (事实层有 − import_log 缺)` 下次自动补做。
3. **幂等可重跑**:`build-biz`/`build-ind`/各落地脚本重复跑自动跳过已入库日(import_log/ind_log/hash 拦截);
   `--force` 才重导。日更步失败后**直接重跑同一命令**即可,不要手工修数据。
4. **参数名零臆造**:`复权因子落地.py` 是 `--日期`(传 `--date` 会**误触全量逐只拉取**,踩过);
   其余中文参数(`--期/--回填/--重建视图/--起/--止`)同样不可英译。逗号列表一律加引号(`--freqs "1m,1d"`,PowerShell 会吃掉 `d`)。
5. 查询库一律 `read_only=True`;**取数路径按三层架构**：**事实层** = `D:\A-data\fact\<子域>\`（1min/xdxr/etf/cyq/news/adj_factor/index_day…），
   **原始层** = `D:\A-data\raw\<域>\`，**业务层** = `ducklake*\`；正本常量 `scripts\v2\路径.py`（`ROOT`/`RAW_ROOT`/`FACT_ROOT`）。
   1min 事实层取数按 `fact\1min\<YYYY-MM>\<YYYY-MM-DD>.parquet` 显式列表扫描(归档月为 `data.parquet`);
   确需 glob 时用 `*.parquet` 并**排除名字含 `.tmp` 的**(写盘半成品)。
   ⚠ E 盘 `parquet_v2\` 已于 2026-10-17 迁 D 盘、目录不再存在，任何 `parquet_v2\…` 都是死路径;历史 glob 老写法
   （九个 `?` + `.parquet`）**一个文件也匹配不到 → 会静默漏数据**,禁止再用。
6. 解释器恒为 `E:\A-data\.venv\Scripts\python.exe`(下称 `%PY%`)。
7. **帮助与参数守卫**:全脚本 `--help` 可用、未知参数一律 fail fast(rc=2)；判据 = 门禁「CLI 契约」域
   (`scripts\v2\质检\CLI体检.py --check`，计数与红绿以它为准，别在本文件抄死数字)。新脚本接 `scripts\v2\_cli.py::guard_argv`
   （契约 `.agents\docs\CLI接口规范.md` §6）。**stdout 重定向防 GBK 崩**:脚本已内置 UTF-8 兜底，手工拼命令可加
   `$env:PYTHONIOENCODING='utf-8'`——否则 `✓/✗/⚠` 在 GBK 管道下 `UnicodeEncodeError` → rc=1 且 `--json` envelope 丢失。
8. **新增/改落地脚本的收尾三件(缺一即门禁红)**：① 新脚本进回归网 —— `scripts\v2\质检\落地回归.py` 补一条离线用例
   （用例体引用 `LANDING / "<脚本名>"`）或登记 `KNOWN_UNCOVERED`，否则门禁「落地脚本回归」判 FAIL；② 派生了新产物
   就在用例里钉**金标 + 契约**（样例：ETF 公司行为事件表 7 列契约 + 588200.SH 2026-07-21 = 1:3 折算）；
   ③ 收尾跑 `落地回归.py` →（动了技能/台账）`技能体检.py --sync` → `门禁.py --dev`；交付前
   `门禁.py --full --yes`（**全量必须显式确认**：2026-11-03 起无旗标/`--fast` 都会被拒）。
   **门禁分档以 `门禁.py --dry-run --full` 实测为准**（`--sec`/`--dev`/`--affect <改动路径>`/`--full --yes`），别抄域数。

## 自动化载体（机械式更新全在 Windows；DSH 只剩两条判断类任务）

- **Windows 计划任务 → 编排器 `scripts\v2\日更机械.py`（唯一入口，9 个 phase）**：
  `A-data 日更机械`(`--phase ingest`，**17:00**，拉取族 id `0/1/2/3/3g/6/6c/6d/8a/8c/8d`) · `A-data 业务层派生`
  (`--phase derive`，**01:30**，业务层 id `0/4/5/5g/7/7b/7g/8b/8e/9/9b`；两族表 = `日更机械.py::_INGEST_IDS`/`_DERIVE_IDS`) ·
  `A-data 加密日批`(`--phase cryptobatch`，**每日 08:30**，2026-12-20 起只取数 b0/b0b/b0c/b0d) ·
  `A-data 加密事实链`(`--phase cryptofact`，**每日 10:40**，事实链 b1/b2/b3/b4/b7/b8/b9 —— 拆任务 DEF-20261203-06) ·
  `A-data 加密机械`(`--phase crypto`，**每日 11:15 / 15:15 两次带闸重试**，当天已齐 ⇒ 0 步 0.1s；🔴 2026-11-02 起**没有每小时链**) ·
  `A-data 期货机械`(futures，17:40) · `A-data 研报机械`(research，22:40) · `A-data 原始层补拉`(rawbackfill，03:30，
  含 b4 全项目门禁) · `A-data 月度池刷新`(pools，09:00 探测) · `backup auto`/`backup raw`/`review ingest`。
- **DSH 判断类 = 三张「开发轮」**：`数据层夜间运维检查（开发轮）`（**02:40**，门禁全量）/
  `系统复盘（开发轮）`（**03:00**）/ `数据层早晨批次检查（开发轮）`（**10:00**）；三份正本在
  `.agents\prompts\`，2026-11-26 起均为 **dev 直跑**（不依赖 `spawn_teammate`）；
  时点以 `scripts\v2\质检\日更自动化体检.py::EXPECT_TASKS` 与 `--plan` 实况为准。
- 实况/排障：`日更机械.py --plan`（总表）· `--phase <族> --dry-run`（逐步）· `--status N`（执行台账）· `--pause-status`。
- 长停机补数（2026-12-20 加，DEF-20261220-01）：`日更机械.py --catchup-since <YYYYMMDD> [--dry-run]` ——
  按 `数据水位.py --json` 实测缺日出「按源窗口从紧到松」的补数计划并持锁执行；引擎存活判据 =
  `质检\调度引擎存活.py`（门禁域「调度引擎存活」：runs.jsonl 末条 >24h / engine.lock pid 已死 ⇒ 红）。
- **暂停机制**：写 `_state\日更\暂停_<phase>.json`（必填 `reason`/`approved_by`/`until`，到期自动失效）⇒ 该 phase
  `SKIP(paused)` + rc=0 并单列台账；**暂停 ≠ 故障**但**绝不静默**（每轮打印 + 体检 ⑨ 可见）。口径 `.agents\docs\日更编排.md` §3.0。
- 🔴 这类自动化的失效形态是**静默消失**：2026-10-04 实测 DSH `schedule.json` 的 tasks 曾为空而无人发现
  ⇒ 第 0 步固定是 `日更自动化体检.py`（任务在不在 / `/TR` 参数有没有被改 / 脚本面通不通）。

## 1. 机器接口解析规则

- `--json` 时:成功末尾(stdout)一行 `{"schema":1,"ok":true,"command":...,"data":{...}}`；失败
  `{"ok":false,"error":{"code","message"}}`。**Python 脚本人读日志也在 stdout**，逐行扫描取最后一行以 `{` 开头者;
  md_tools 的人读日志在 stderr(2>/dev/null 后 stdout 只剩 JSON)。**退出码优先于 JSON 判断成败**;
  `error.code`:`bad_args`(2) / `rejected`·`partial_fail`·`no_data`·`period_fail`·`db_locked`(1) / `error`(3)。

## 2. md_tools 顶层子命令（12 个，`E:\A-data\scripts\md_tools\target\release\md_tools.exe`）

| 子命令 | 关键参数 | 幂等载体 | data 关键字段 |
|:--|:--|:--|:--|
| `build-biz` | `--date YYYYMMDD`(日更)/ `--auto`(自愈补做) / `--full` / `--force` | import_log | mode、rows、coverage{fact,biz,delta}(delta=NULL价占位+无因子,非错误) |
| `build-ind` | `--freq day\|30min\|15min\|5min\|1min --date D`;全量 `--full`;⚠ `--out` 传 **lake 目录**(缺省 `E:/A-data/ducklake_ind`)，传 `.duckdb` 报 bad_args | ind_log | stocks、out_rows、booked_days |
| `query-ind` | `--codes A,B --date/--start+--end --out x.parquet`(现算不进库；`--warmup` 缺省 900 根预热) | —(无副作用) | rows、out;⚠ `--json` 必须配 `--out` |
| `archive-month` | `--ym YYYY-MM`(次月首个交易日跑;当月拒绝) | 月文件存在性 | files、rows、deleted |
| `mirror` | （**已退役**：调用即 rejected；指标消费直连 `ducklake_ind`） | — | — |
| `crypto` | `status` / `query --symbol S [--freq]` / `overview`（**只读不联网**） | — | 水位/规模、K 线导出、市场总览；细目走 `crypto-cli` |
| `rep` | `status` / `query [--date\|--start+--end] [--category\|--org\|--code\|--rating-dir\|--theme]` / `summary` / `find`（**只读不联网**） | — | 水位/账本/派生覆盖、清单、日汇总、关键词；细目走 `rep-cli` |
| `kb` | `stats/search/find/advise/log/review/decide`（**投资知识库 + 投研台**） | `--vault D`（缺省 `E:\投资知识库`） | 细目走 `investment-desk` |
| `alpha` | `list/show/check/panel/compute/bench/compare/runs/picks/note`（**因子研究系统**；`note` = 研究台账） | `--zoo/--alpha/--pool/--source` | 细目走 `alpha-cli` 与 `.agents\docs\因子系统.md` |
| `lake-maintain` | `[--key biz\|fin\|idx\|pools\|ind\|bt\|all] [--keep-snapshots N] [--dry-run]` | —(就地维护) | lakes[{key,snapshots_before/after,expired,deleted_files}]、total_deleted_files |
| `status` | 无参(只读,秒级) | — | sections[{name,status,latest}]、summary |
| `backup` | `snapshot [--tier light\|full\|raw]` / `list` / `prune` / `verify <stamp>` / `restore <stamp> [--to DIR] [--yes] [--verify]` / `anchor` / `auto [--min-interval N]` / `hook install\|status\|uninstall`（**8 个子命令**，细目走 `backup-cli`） | 快照目录+`_COMPLETE` | snapshot:stamp、files、bytes_copied/linked、skipped_big_dbs、link_fallbacks;verify 不过→rc=1;restore 只增不删、覆盖在役仓库须 `--yes`；🔴 **业务层 9 个 `ducklake*` 不进任何档**（`backup.rs::EXCLUDE_PREFIXES`）⇒ 恢复 = 回拷 + 重建业务层 |

> `lake-maintain` 挂在日更收尾(⑨b，快照之后、质检之前)：清过期旧快照与无引用数据文件，先 `--dry-run` 预览。
> `mirror` **已退役**(2026-09-29)：调用即 `rejected`，子命令本体暂留但不再是日更步骤；指标消费直连 `ducklake_ind`。

## 3. `md_tools status` 判读(日更前先跑,一命令看全链路)

| status | 含义 | 动作 |
|:--|:--|:--|
| ok | 不落后基准 | 继续 |
| stale | 该层落后上游(基准=事实层最新日) | 跑对应日更步(biz_1min→build-biz;indicators→build-ind;index_db→指数日线腾讯;channel→通道巡检) |
| busy | 库被占用(写入中?) | **不算失败**,等写入步结束再查(lake 化后已少见) |
| missing | 库/文件/状态文件不存在 | 查库路径(`.agents\docs\投资系统总纲.md` **§附：关键路径与数据规格**)与上游是否跑过;v2_health/channel missing → 补跑健康检查/通道巡检 |
| finance stale | fin_import_log 有 fail 期文件 | 重跑 财务免费源日更.py(hash 幂等)或排查网络 |

**11 节**（顺序 = `--json` 的 `sections[]`，2026-10-30 实测）:`fact_1min` / `biz_1min` / `indicators` / `index_db` /
`finance` / `crypto` / `ann` / `rep` / `fut` / `channel` / `v2_health` —— 其中 **crypto/ann/rep/fut 四节只报不判**
（各有自域节奏:加密 UTC 7×24、公告按源窗口、研报按发布日、期货夜盘；故障域不串线)。退出码:0 全新鲜;1 有 stale/missing(busy 不计)。

## 4. 任务路由(做什么 → 读哪份)

| 任务 | 去处 |
|:--|:--|
| 跑日更 / 补数据 / 某步失败处置 | `references\日更十步.md`(逐步:命令→判据→处置) |
| 查行情/指标(选路径,选错慢 10 倍) · 跑质检/健康检查/判读 FAIL | `references\查询与质检.md` §1（查询三路径）、§2（质检） |
| 因子统计口径（IC 半衰期/推荐调仓周期/Fama-MacBeth+Newey-West/滚动 WFO） · regime 分层诊断/分组缩尾（C3/C5） | `references\因子统计C1C2.md`、`references\因子诊断C3C5.md`（⚠️ **因子系统总入口走 `alpha-cli`**） |
| 单模块质检（不经 run_all） | `%PY% scripts\v2\质检\t5_业务层.py --json` —— T1~T10/财务质检/性能验收 均支持 `--json` 且 **FAIL→rc=1**（可作门禁） |
| 元数据变更(退市/新上市/缺因子) | `.agents\docs\高频任务配方.md` **§⑤ 元数据**（`元数据清洗.py` → `同步元数据表.py` → `strategy pool refresh`） |
| 月归档时点与操作 | `references\日更十步.md`「月归档」段 |
| 日更第 ⑨ 步快照的位置与判读 | `references\备份快照.md`（**命令/档位/清理/恢复 → `backup-cli`**） |
| **公告域**（查公告/公告正文/日更 ⑧c·⑧d） | 技能 `ann-cli`；源协议 → `free-source-data` `references\巨潮公告流.md` |
| **研报域** / **期货域** / **加密域** | 技能 `rep-cli` / `fut-cli` / `crypto-cli`（加密是**三个独立脚本 + 七步入库**，别按 `build-biz` 直觉套） |
| **原始层**（进 lake 的数据必须先落"源原样字节"） | 正本 `scripts\v2\原始层.py`（`--stats`/`--check`/`--self-test`）· 规则 `scripts\v2\原始层规则.py` · 判据 `质检\原始层质检.py`（门禁「原始层质检」域）· 补拉 `scripts\v2\补拉原始层.py [--dry-run] [--only 域]`。⚠️ 坑见 `.agents\docs\已知陷阱.md`「分页覆盖」「"全量"三处不同步」 |

## 5. 新增/修改本域 CLI 时

照 `.agents\docs\CLI接口规范.md` 全文执行:envelope schema=1、退出码 0/1/2/3、`bad_args:`/`rejected:` 前缀分类、
参数名只加不改、成功收尾构造 data；新命令登记进 `scripts\v2\CLI注册表.py`（否则门禁「CLI 注册表」判红），并同步
`.agents\docs\CLI清单.md`（`CLI体检.py --write-doc`，门禁「CLI 契约」域判）。md_tools 新子命令照 `build-biz` 模式
(手写 argv + take_val + classify);改完四环必过(`build.py` check/test/clippy/fmt/build)。
