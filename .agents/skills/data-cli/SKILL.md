---
name: data-cli
description: A-data 数据层(E:\A-data)CLI 驱动手册。本技能应在用户要求"跑日更"、"数据更新/补数据/回补"、"查数据/查行情/查K线/查某只票"、"算指标/MACD/KDJ"、"数据状态/新鲜度/缺哪天/数据落后了吗"、"健康检查/质检/对账不过"、"备份/快照(⑨ 步位置与失败处置,细节走 backup-cli)"、"lake 维护/清快照",或提到 md_tools、build-biz、build-ind、query-ind、archive-month、lake-maintain、backup、import_log、ducklake、D:\A-data\fact(事实层),或需要解析这些 CLI 的 --json/退出码/失败处置时使用——涉及驱动 DuckDB 行情库与日更链路的一切操作,即使没点明"数据层"也应使用。股票池(ducklake_pools)走 pool-cli;回测规范(数据源/产物/复现)走 backtest-cli,策略文件开发走 strategy-dev;数据源协议与接入配方走 free-source-data。
whenToUse: '当用户说「跑日更/今天数据更了吗/补数据/回补/缺日/查行情/查K线/查茅台/算指标/数据状态/新鲜度/健康检查/质检/T几挂了/build-biz 报错/query-ind/建快照/备份/恢复/核验快照/清快照/lake 维护」等,或 Agent 要读写 ducklake **在役 9 个 lake(biz/fin/idx/pools/ind/crypto/ann/rep/fut;bt 注册项暂留、目录已退役删除)**、跑 md_tools 或 v2 落地/质检脚本、建或清理整仓快照时(快照命令细节走 backup-cli;公告/研报/期货三域分别走 ann-cli/rep-cli/fut-cli)。'
---

# A-data 数据层 CLI 驱动手册

> 契约正本 `.agents\docs\CLI接口规范.md`(envelope schema=1 / 退出码 / data 字段);
> 命令正本 `.agents\docs\高频任务配方.md`;坑集 `.agents\docs\已知陷阱.md`。
> 本文件=铁律+机器接口+12 顶层子命令+status 判读(高频热路径);
> **日更十步逐步操作** → `references\日更十步.md`;**查询三路径与质检** → `references\查询与质检.md`;
> **整仓快照的 ⑨ 步位置与判读** → `references\备份快照.md`（命令/档位/清理/恢复细节 → 技能 `backup-cli`）。
> ⚙️ **自动化载体（2026-10-14 老板定"机械式下沉 Windows"；2026-10-19 实测 `日更机械.py --plan`）**：
> **Windows 计划任务跑机械层** —— `A-data 日更机械`（`--phase ingest`，**17:00**）/`A-data 业务层派生`（`--phase derive`，**01:30**）/
> `A-data 加密机械`（`--phase crypto`，每小时，**只落原始层**）/`A-data 期货机械`（`--phase futures`，**17:40**）/`A-data 研报机械`（`--phase research`，**22:40**）；
> 加密的**入库/归档/质检**在 **23:00 质检任务的 `--phase cryptonight`**（2026-10-20 老板令，避免与别的写方争锁；库内数据当天最多落后 1 天）/
> `A-data 原始层补拉`（`--phase rawbackfill`，**03:30**）/`A-data 月度池刷新`（`--phase pools`，09:00 探测）/`backup auto`·`backup raw`·`review ingest`；
> 🟢 **2026-10-29 起 `cryptonight` 已解闸**（加密业务层重建收官，老板批；当时 `--pause-status` 报「暂停中 0」）：
> 暂停机制本身仍在 —— 写 `_state\日更\暂停_<phase>.json`（必填 `reason`/`approved_by`/`until`，`until` 到期自动失效），
> 命中即该 phase `SKIP(paused)` + rc=0 并单列台账；**暂停 ≠ 故障**但**绝不静默**（每轮打印 + 体检 ⑨ 可见）。
> 正本 = `工作区\加密业务层重建_20261028\会话收尾_20261030.md`；口径 → `.agents\docs\日更编排.md` §3.0。
> **DSH 只留 2 条**：`A-data 每日质检`（23:00）、`A-data 每日复盘`（03:00）。编排器 `scripts\v2\日更机械.py`（`--plan` 看实况），
> 第 0 步跑 `日更自动化体检.py` 核"任务在不在 / `/TR` 参数有没有被改掉 / 脚本面通不通"。
> 🔴 历史勘误：**2026-10-04 实测** 那套 DSH 任务 `tasks` 为空（"已挂自动化"是假的、且无告警）⇒ 这类自动化**会静默消失**。
> 细节与判据见 `references\日更十步.md` 开头。

## 0. 铁律(违反必翻车)

1. **退出码是成败判据**:0 成功 / 1 业务失败(部分拉取失败、校验不过、库锁)/ 2 用法错误 / 3 内部错误。
   **禁止用 `| tail` 等管道收尾**(吞退出码,2026-09-24 fmt 门破防实锤)——单独跑看 `$?`,或 `${PIPESTATUS[0]}`。
2. **写入互斥只剩「同一 catalog 不并发写」**（2026-09-29 全线 lake 化；2026-10-05 起 **在役 9 库**）：biz/fin/idx/pools/ind/crypto/ann/rep/fut 都是
   DuckLake（`bt` 注册项暂留、目录 2026-09-29 已删），**读者可在写入期间并发查询**，不再需要避开写窗口；唯一约束是 catalog.db 为 SQLite WAL
   **单写者**——`build-biz`/`派生频率落地`/`build-ind`/`pool refresh` 等**写方之间**不要并发。
   老语义（写时独占、常驻只读挡写方）只在 `ADATA_DB_MODE=legacy` 回落单体 `.duckdb` 时成立。
   **被锁不杀他人进程**，记「未入库」——幂等自愈:下次跑 `P = D ∪ (事实层有 − import_log 缺)` 自动补做。
3. **幂等可重跑**:`build-biz`/`build-ind`/各落地脚本重复跑自动跳过已入库日(import_log/ind_log/hash 拦截);
   `--force` 才重导。日更步失败后**直接重跑同一命令**即可,不要手工修数据。
4. **参数名零臆造**:`复权因子落地.py` 是 `--日期`(传 `--date` 会**误触全量逐只拉取**,踩过);
   其余中文参数(`--期/--回填/--重建视图/--起/--止`)同样不可英译。
5. 查询库一律 `read_only=True`;**取数路径按三层架构**：**事实层** = `D:\A-data\fact\<子域>\`（1min/xdxr/etf/cyq/news/adj_factor/index_day…），
   **原始层** = `D:\A-data\raw\<域>\`，**业务层** = `ducklake*\`；正本常量 `scripts\v2\路径.py`（`ROOT`/`RAW_ROOT`/`FACT_ROOT`）。
   1min 事实层取数按 `fact\1min\<YYYY-MM>\<YYYY-MM-DD>.parquet` 显式列表扫描
   (归档月为 `data.parquet`);确需 glob 时用 `*.parquet` 并**排除名字含 `.tmp` 的**(写盘半成品)。
   ⚠ **E 盘 `parquet_v2\` 已于 2026-10-17 迁 D 盘、目录不再存在**，任何 `parquet_v2\…` 都是死路径（会静默读到空/失败）;
   历史文案里的 glob 老写法（九个 `?` + `.parquet`）**全仓零使用、一个文件也匹配不到 → 会静默漏数据**,禁止再用。
6. 解释器恒为 `E:\A-data\.venv\Scripts\python.exe`(下称 `%PY%`)。
7. **帮助与参数守卫(2026-09-30 CLI 审计后统一)**:全脚本 `--help` 可用(**37/37**,rc=0;2026-10-02 复测,含新增 `质检\门禁.py`)、未知参数一律
   fail fast(rc=2,不再静默忽略);新写脚本接 `scripts\v2\_cli.py::guard_argv`(契约见 `CLI接口规范.md` §6)。
   **stdout 重定向防 GBK 崩**:脚本已内置 UTF-8 兜底,手工拼命令可加 `$env:PYTHONIOENCODING='utf-8'`
   ——否则 `✓/✗/⚠` 在 GBK 管道下 `UnicodeEncodeError` → rc=1 且 `--json` envelope 丢失(2026-09-30 实测)。

8. **新增/改落地脚本的收尾三件（2026-10-11 实测,缺一即门禁红）**：① 新脚本必须进回归网 ——
   `scripts\v2\质检\落地回归.py` 里**补一条离线用例**（用例体内引用 `LANDING / "<脚本名>"`）或登记进
   `KNOWN_UNCOVERED`，否则门禁「落地脚本回归」按 TE-01 判 FAIL；② 派生了新产物就在用例里钉**金标 + 契约**
   （样例：ETF 公司行为事件表的 7 列契约 + 588200.SH 2026-07-21 = 1:3 折算 + 价值连续性误差 < 1e-3）；
   ③ 收尾顺序 `落地回归.py` →（若动了技能/台账）`技能体检.py --sync` → `门禁.py --fast`（**93 个域**，`--fast` 跑 92 个，2026-10-28 实测）。

## 1. 机器接口解析规则

- `--json` 时:成功末尾(stdout)一行 `{"schema":1,"ok":true,"command":...,"data":{...}}`;
  失败 `{"ok":false,"error":{"code","message"}}`。**Python 脚本人读日志也在 stdout**,
  逐行扫描取最后一行以 `{` 开头者;md_tools 的人读日志在 stderr(2>/dev/null 后 stdout 只剩 JSON)。
- 退出码优先于 JSON 判断成败;`error.code`:`bad_args`(2) / `rejected`·`partial_fail`·`no_data`·
  `period_fail`·`db_locked`(1) / `error`(3)。

## 2. md_tools 顶层子命令（12 个，`E:\A-data\scripts\md_tools\target\release\md_tools.exe`）

| 子命令 | 关键参数 | 幂等载体 | data 关键字段 |
|:--|:--|:--|:--|
| `build-biz` | `--date YYYYMMDD`(日更)/ `--full`(32 分钟)/ `--force` | import_log | mode、rows、coverage{fact,biz,delta}(delta=NULL价占位+无因子,非错误) |
| `build-ind` | `--freq day\|30min\|15min\|5min\|1min --date D`;全量 `--full`;⚠ `--out` 传 **lake 目录**(默认 `E:/A-data/ducklake_ind`),传 `.duckdb` 报 bad_args | ind_log | stocks、out_rows、booked_days |
| `query-ind` | `--codes A,B --date/--start+--end --out x.parquet`(现算不进库) | —(无副作用) | rows、out;⚠ `--json` 必须配 `--out` |
| `archive-month` | `--ym YYYY-MM`(次月首个交易日跑;当月拒绝) | 月文件存在性 | files、rows、deleted |
| `mirror` | （**已退役**：调用即 rejected；lake 化后指标消费直连 `ducklake_ind`） | — | — |
| `crypto` | `status` / `query --symbol S [--freq]` / `overview`（**只读不联网**，落地在 Python 侧 `加密日更.py`） | — | 水位/规模、K 线导出、市场总览；细目走 `crypto-cli` 技能 |
| `rep` | `status` / `query [--date\|--start+--end] [--category\|--org\|--code\|--rating-dir\|--theme] [--limit]` / `summary --date D [--window N]` / `find --keyword K`（**只读不联网**，落地在 Python 侧 `研报日更.py`+`研报汇总.py`） | — | 水位/账本/派生覆盖、研报清单、日汇总、关键词；细目走 `rep-cli` 技能 |
| `kb` | `stats/find/search/advise/log/review/decide/self-check`（**投资知识库 + 投研台**，2026-10-06 新增） | `--vault D`（默认 `E:\投资知识库`） | 细目走 `investment-desk` 技能 |
| `alpha` | `list/show/check/panel/compute/bench/compare/runs/picks/note`（**因子(alpha)研究系统**，2026-10-08 起；`note` = 研究记录台账） | `--zoo/--alpha/--pool/--source` | 细目走 `alpha-cli` 技能与 `.agents\docs\因子系统.md` |
| `lake-maintain` | `[--key biz\|fin\|idx\|pools\|ind\|bt\|all] [--keep-snapshots N] [--dry-run]` | —(就地维护) | lakes[{key,snapshots_before/after,expired,pending_before,deleted_files}]、total_deleted_files |
| `status` | 无参(只读,秒级) | — | sections[{name,status,latest}]、summary |
| `backup` | `snapshot [--tier light\|full]` / `list` / `prune` / `verify <stamp>` / `restore <stamp> [--to DIR] [--yes] [--verify] [--rewrite-catalog]`（2026-09-30 新增） / `anchor` / `auto` / `hook install\|status\|uninstall`（**8 个子命令**，细目见 `backup-cli` 技能） | 快照目录+`_COMPLETE` | snapshot:stamp、files、bytes_copied/linked、skipped_big_dbs、link_fallbacks;verify 不过→退出码 1;restore 只增不删、覆盖在役仓库须 `--yes`;light 档排除 `mirror`（**在役 9 个 lake 全在 light 档**） |

- `mirror` 子命令**已退役**(2026-09-29):指标消费直连 `ducklake_ind`,不再是日更步骤,**调用即 rejected**(子命令本体暂留)
- **`lake-maintain` 挂在日更收尾(⑨b,快照之后、质检之前)**——清过期旧快照与无引用数据文件;
  实测 ind 快照 12→8 / 清理 3 文件 / 行数不变;先 `--dry-run` 预览

## 3. `md_tools status` 判读(日更前先跑,一命令看全链路)

| status | 含义 | 动作 |
|:--|:--|:--|
| ok | 不落后基准 | 继续 |
| stale | 该层落后上游(基准=事实层最新日) | 跑对应日更步(biz_1min→build-biz;indicators→build-ind;index_db→指数日线腾讯;channel→通道巡检) |
| busy | 库被占用(写入中?) | **不算失败**,等写入步结束再查(lake 化后已少见) |
| missing | 库/文件/状态文件不存在 | 查库路径(**在役 9 个 lake 目录**，见 `.agents\docs\投资系统总纲.md` **§附：关键路径与数据规格**)与上游是否跑过;v2_health/channel missing → 补跑健康检查/通道巡检 |
| finance stale | fin_import_log 有 fail 期文件 | 重跑 财务免费源日更.py(hash 幂等)或排查网络 |

**11 节**（顺序 = `--json` 的 `sections[]`，2026-10-19 实测）:`fact_1min` / `biz_1min` / `indicators` / `index_db` / `finance` / `crypto` / `ann` / `rep` / `fut` / `channel` / `v2_health`
—— 其中 **crypto/ann/rep/fut 四节只报不判**（各有自域节奏:加密 UTC 7×24、公告按源窗口、研报按发布日、期货夜盘;故障域不串线）。
(2026-09-29 起 indicators/index_db/finance 三节已切 lake 直读)。退出码:0 全新鲜;1 有 stale/missing(busy 不计)。

## 4. 任务路由(做什么 → 读哪份)

| 任务 | 去处 |
|:--|:--|
| 跑日更 / 补数据 / 某步失败处置 | references\日更十步.md(逐步:命令→判据→处置) |
| 查行情/指标(选路径,选错慢 10 倍) | references\查询与质检.md §1 |
| 跑质检 / 健康检查 / 判读 FAIL 项 | references\查询与质检.md §2 |
| 因子统计口径（IC 半衰期/推荐调仓周期/Fama-MacBeth+Newey-West/滚动 WFO 稳定性） | references\因子统计C1C2.md（⚠️ **因子系统总入口走 `alpha-cli` 技能**；data-cli 只放统计口径细节） |
| 因子 regime 分层诊断 / 分组缩尾（C3/C5） | references\因子诊断C3C5.md（同上，总入口 `alpha-cli`） |
| 单模块质检（不经 run_all） | `%PY% scripts\v2\质检\t5_业务层.py --json` —— 2026-09-30 起 T1~T10/财务质检/性能验收 均支持 `--json` 且 **FAIL→rc=1**（可作门禁） |
| 元数据变更(退市/新上市/缺因子) | 高频任务配方.md ⑤ 元数据段(元数据清洗.py) |
| 月归档时点与操作 | references\日更十步.md 第⑩步后收尾段 |
| 日更第 ⑨ 步快照的位置与判读 | references\备份快照.md（**命令/档位/清理/恢复细节走 `backup-cli` 技能**） |
| **公告域**（查公告/公告正文/公告日更 ⑧c·⑧d） | 技能 `ann-cli`；源协议 → 技能 `free-source-data` `references\巨潮公告流.md` |
| **研报域**（拉/查研报、日汇总、R1~R8、22:40 独立任务） | 技能 `rep-cli` |
| **期货域**（期货行情/日更/1 万元档/期货回测） | 技能 `fut-cli` |
| **原始层**（进 lake 的数据必须先落"源原样字节"）：查缺口 / 补拉 / 判读 | 正本 `scripts\v2\原始层.py`（`--stats` / `--check` / `--self-test`）· 规则 `scripts\v2\原始层规则.py` · 判据 `%PY% scripts\v2\质检\原始层质检.py`（门禁「原始层质检」域）· 补拉 `%PY% scripts\v2\补拉原始层.py [--dry-run] [--only 域]`（**凌晨 03:30 任务同款**）。⚠️ 坑见 `.agents\docs\已知陷阱.md`「分页覆盖」「全量三处不同步」 |

## 5. 新增/修改本域 CLI 时

照 `.agents\docs\CLI接口规范.md` 全文执行:envelope schema=1、退出码 0/1/2/3、
`bad_args:`/`rejected:` 前缀分类、参数名只加不改、成功收尾构造 data。
md_tools 新子命令照 `build-biz` 模式(手写 argv + take_val + classify);改完四环必过(build.py check/test/clippy/fmt/build)。

## 2026-10-28 加密 ⑥b 改版（cryptonight 五步）

`--phase cryptonight` = **n0 原始层→事实层**（`加密事实层.py --from-raw`）→ **n1 事实层→业务层**
（`加密重建.py --load-day`，**每单元一个事务**，含 `import_log` 两层 + `fingerprint_log`）→ n2 归档源 →
n3 加密质检 → **n4 `加密重建.py --maintain`**（expire+cleanup，**critical**：失败整轮红）。
n0/n1 的日期窗口来自**同一个函数** `日更机械.crypto_night_days()`（已收线 UTC 日 [今天-2, 今天-1]）；
判据 = `日更机械.py --self-test` ⑬c/⑬d，真造例见 `工作区/加密业务层重建_20261028/dev-cutover_P43d_n0n1_共有窗口自证.py`。
详情 → 技能 `crypto-cli` 末节「2026-10-28 P4：换库到 v2」。


> 🔴 **加密域的日更链不是本技能的 `md_tools` 那套**：它是 `落地\加密日更.py`（原始层）/
> `落地\加密事实层.py`（事实层 + 台账）/ `落地\加密重建.py`（业务层 v2）**三个独立脚本**，
> 手工补/换某一天是**七步顺序**（漏 ②`--plan` 或 ④`--emit-day-source` 会被**拒写**）
> ⇒ 一律走技能 **`crypto-cli`**，别按 A 股 `build-biz`/`派生频率落地` 的直觉套。
> 2026-10-29 起重建已收官、写链已解闸（`日更机械.py --pause-status` 应报「暂停中 0」）。
