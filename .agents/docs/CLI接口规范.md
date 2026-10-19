# CLI 接口规范(2026-09-25 定稿)

> 全项目机器接口的统一契约。新增/修改任何 CLI(含 md_tools 子命令、apps 侧、
> scripts\v2 落地与质检脚本)一律照此执行;Agent 驱动 CLI 时按本规范解析。
> **契约版本：schema=1 语义版 1.0**（2026-10-04 冻结）—— 正本 .agents\docs\契约冻结清单.md，
> 机器判据 scripts\v2\质检\契约兼容性.py（已挂门禁「契约兼容性」域）；
> 变更须三处同改版本号：本行 · lakedb.py::CONTRACT_VERSION · 契约兼容性.py::EXPECT_VERSION。

## 1. envelope schema=1(机器输出,全项目逐字段一致)

正本实现:`apps\sim_train_rs\src\emit.rs`(Rust 完整版,含 LAST 记账)、
`scripts\md_tools\src\emit.rs`(精简版)、`apps\strategy\cli.py`(Python 版)。

> 🆕 **运行账本（2026-10-12 起）**：所有 CLI 与脚本每次运行都落
> `logs\<YYYY-MM-DD>\<run_id>.jsonl`（契约 `.agents\docs\日志系统.md`，驱动技能 `log-cli`）。
> 它是**旁路**：人读输出与本 envelope **一字未变**，`run.start / run.finish(rc) / run.abort` 恒只落盘、
> 不上 console。查：`python scripts\v2\日志.py list|tail|stats|grep|prune`（同样遵守本节 schema 与 §2 退出码）。

```json
// 成功(退出码 0)
{"schema": 1, "ok": true,  "command": "build-biz", "data": {...}}
// 失败(退出码按 §2)
{"schema": 1, "ok": false, "command": "build-biz", "error": {"code": "...", "message": "..."}}
```

⚠️ `command` 一律填**子命令名**（`build-biz` / `kb stats` / `kb find` / `alpha bench` / `alpha check` /
`alpha runs list` / `alpha picks` …）—— 2026-10-08 审查 L11-03：alpha 各子命令此前一律填笼统的
`"alpha"`，机器侧分辨不出是哪个子命令（已逐个改具体名，与 kb 口径一致）。
```

- `--json` 时 envelope 恒走 **stdout**;人读日志恒走 **stderr**(md_tools 本就如此;
  Python 脚本人读 print 在 stdout,JSON 行追加在最后一行,逐行解析取最后一行 `{` 开头者)
- **Python 侧 json.dumps 一律不带 ensure_ascii=False**(默认 ASCII 转义):Windows
  重定向 stdout 时 Python 按 locale(GBK)编码写管道,ensure_ascii=False 会产出
  GBK 字节流,下游按 UTF-8 解析必乱;ASCII 转义零编码歧义,json.loads 后还原中文
- Rust 侧 serde_json 直接输出 UTF-8 字节,无编码转换问题,保持中文原样

## 2. 退出码语义(0/1/2/3)

| 退出码 | error.code | 语义 | 实例 |
|:--|:--|:--|:--|
| 0 | — | 成功(含幂等 skip、部分成功但无失败项) | 已入库日重跑自动跳过 |
| 1 | `rejected` / `partial_fail` / `no_data` / `period_fail` / `db_locked` | 业务失败:校验不过、部分拉取失败、库锁 | 归档校验失败、缺口>腾讯深度、fin_import_log 有 fail |
| 2 | `bad_args` | 用法错误:未知子命令、未知参数、缺参、格式错 | `--date 2026-09-24` 格式错、`--date` 缺值 |
| 3 | `error` | 内部错误(意外 IO/duckdb 异常兜底) | 磁盘满等 |

- md_tools 的分类机制:错误字符串前缀 `bad_args:` / `rejected:`,main() 统一
  classify(照 strategy_rs 模式);duckdb 锁错误(消息含「另一个程序」/ lock)识别为
  `db_locked` → 1
- Python 侧 `raise SystemExit(main())` / `sys.exit(main())`,main 返回 0/1;
  argparse 自身的用法错误天然退出 2,与规范咬合

## 3. 各命令 data 摘要字段(机器侧拿统计不必解析人读日志)

| 命令 | data 关键字段 |
|:--|:--|
| `md_tools build-biz` | mode(full/date)、date、rows、skipped、trade_days、stocks、coverage{fact,biz,delta}、elapsed_ms |
| `md_tools build-ind` | freq、mode(full/date/range)、start/end、stocks、skipped、out_rows、table_rows、booked_days、elapsed_ms |
| `md_tools query-ind` | freq、start/end、codes、out、stocks、skipped、rows、elapsed_ms;⚠ **--json 必须配 --out**(stdout 数据流与 envelope 冲突 → 否则 bad_args) |
| `md_tools archive-month` | ym、dry_run、files、rows、deleted、out |
| `md_tools status` | basis(基准日)、sections[{name,status,latest,note,detail}]、summary{stale,missing,busy} |
| `md_tools backup snapshot` | stamp、tier(light/full)、files、dirs、bytes_total、files_copied、bytes_copied、files_linked、bytes_linked、free_before/after、git_head、skipped_big_dbs[]、unreadable[]、pruned_before/pruned_after |
| `md_tools backup list` | dest、count、bytes_logical、bytes_real、free、snapshots[{stamp,tier,label,complete,files,bytes_total,bytes_copied,seconds}] |
| `md_tools backup prune` | dry_run、deleted[]、kept、bytes_logical_freed、free_before/after |
| `md_tools backup verify` | stamp、complete、ok、files、bytes、expected_files/bytes、duckdb[{file,ok,tables,database_size}]、parquet_sample[{file,ok,rows}]、deep[]、issues[];⚠ **核验不过 → 退出码 1**(issues 非空) |
| `md_tools backup restore` | **2026-09-30 新增（审计 P1-5）**：stamp、tier、to、in_place、dry_run、files、bytes_total、to_copy、bytes_to_copy、identical、extra_in_target/extra_sample、copied、bytes_copied、seconds、rewritten_catalogs[{catalog,from,to}]、verify{ok,expected_files,present,missing,mismatched,…}；⚠ **只增不删**；覆盖在役仓库须 `--yes`；异路径配 `--rewrite-catalog`；`--verify` 不过 → 退出码 1 |
| `md_tools lake-maintain` | **2026-09-29 新增**：key(单库或 all)、keep_snapshots、dry_run、lakes[{key,snapshots_before/after,expired,pending_before,deleted_files,deleted_sample}]、total_deleted_files；⚠ 日更收尾步（过期旧快照 + 清理无引用数据文件）|
| `md_tools alpha bench\|compare` | **2026-10-08 新增（因子/alpha 子系统 S6；修复批后口径）**：run_id、out_dir、out_root、panel{pool,pool_pit,pool_watermark,universe_mode,start,end,n_dates,n_codes,rows_read,nan_ratio_close,in_universe_ratio,min_listed_days,codes_without_list_date,sampled,unmodeled[],watermark_lag_trading_days,universe_coverage_days/ratio/covered_range,eval_days,limit_days_is_eval_only,mem_estimate_gb}、horizons、primary_horizon、n_tested、n_rows、n_skipped、domain_fingerprint、by_category{}、top5[{id,category,ic_mean,t,ir,n}]、skipped[{id,reason}]、multiple_testing{applied,method,alpha,n_trials,n_rejected,categories_pre_fdr}（**`--strict` 下是真值**；非 strict 给 {applied:false,reason}）、opset_version、needed_columns[]、elapsed_ms；`compare` 另给 sort、sort_scope、winner、ranking[{id,category,key,delta_vs_best}]、n_compared；产物：report.md/bench.json/rows.csv/panel_meta.json/_provenance.json/ic_series/group_equity/（+ `--oos-folds K>1` 时的 folds/）；⚠ **`alpha compute`/`panel` 的 `--json` 必须配 `--out`**（stdout 数据流与 envelope 冲突）；⚠ 判据不过（静态门/池水位/覆盖不足）→ **退出码 1**，参数错 → 2，运行错 → 3 |
| `md_tools alpha runs` | **2026-10-08 修复批（R-14）**：`runs list [--dir D] [--json]` → {n,dir,ledger_files,runs[{run_id,**rel_path,parent**,created_unix,bytes,in_ledger,n_factors,domain_fingerprint}]}（**以磁盘目录为准**，**递归**收集（深度 ≤4）并合并各支线就近的 `_台账.jsonl`；旧 run 标 `in_ledger:false`）；`runs prune --keep N [--dir D] [--yes] [--json]` → {keep,n_runs,n_deleted,freed_bytes,executed,dry_run,deleted[{rel_path,bytes,created_unix}]}，**缺省 dry-run**；⚠️ **`--keep 0` 是 `bad_args` rc=2**（显式拒绝，不静默清空）；⚠️ **L11-01 修**：`--json` 走 **envelope**（此前是裸 JSON）、`prune --json` 此前被静默吞掉、人读表此前混在 stdout（现走 stderr） |
| `md_tools alpha panel\|compute` | **两个"显式承担风险"开关（默认 fail-closed，R-02/R-03）**：`--allow-static-pit`（static 快照池却按 pit=true 跑）、`--allow-partial-coverage`（请求窗口只被池区间部分覆盖）；⚠ **`--limit-days N` 只裁评估日**（IC/净值只在这些日子复利），**不改滚动窗口** —— 窗口仍用区间内更早数据（R-01） |
| `md_tools alpha list\|show\|check` | support `--zoo/--theme/--universe/--alpha/--zoo-dir/--json`；⚠️ **2026-10-08 审查 L11-03 更正（本节曾与实测不符）**：`check` 的 data **实际是** `{verdict,n_checked,n_ok,n_invalid,n_warn,invalid[],warn[],load_errors[],smoke,opset_version,zoo_dir}`（此前文档写 `{passed,failed,warned}`，三个键**都不存在**）；`--smoke` = 在**合成面板（全 14 列）**上真跑三条硬门；⚠️ `check` 不过 → 退出码 1 |
| `md_tools alpha picks` | **2026-10-08 修复批（P0-3 + L11-01）**：`picks --alpha ID [--side top\|bottom] [--n N] [--diff] [--out-dir D] [--run R] [--json]` → {alpha,run,**run_rel_path**,side,group,date,prev_date,n,picks[{rank,ts_code}],added_vs_prev[],removed_vs_prev[],note}；⚠️ run 选取按 **run_id 尾部时间戳**取最新（不是目录名字典序），多候选时 stderr 提示候选数；⚠️ `--json` 走 envelope、人读走 stderr |
| `md_tools kb`（**8 个入口，2026-10-08 审查 L11-03 补：本节此前对 kb **零覆盖**）** | `stats [--vault D] [--json]` → {exists,n_cards,n_cards_total,n_excluded,n_indexed,n_parse_failed,level{},by_dir{},decide_signed,decide_unsigned,falsified,ledger{}}；`search TEXT [--level L] [--tag T] [--limit N] [--vault D] [--json]` → {query,n_hits,hits[{id,title,level,score,rel,source,review_by,snippet}]}（自建中文 bigram+BM25）；`find PATTERN [--glob] [--fm] [--path-only] [--case] [--level L] [--tag T] [--context N] [--limit N] [--vault D] [--json]` → {pattern,vault,glob,case_sensitive,include_frontmatter,context,limit,total_hits,n_files,n_shown,files[{rel,path,path_hit,n_hits,lines[]}]}（**未命中 rc=1**）；`advise --code C --dir long\|short\|watch [--reason R] [--price P] [--stop S] [--hold-days N] [--asof YYYYMMDD] [--with-baserate] [--batch F] [--vault D] [--json]` → {parsed,verdict,as_of,pattern,market,baserate,rules,evidence,informs,**evidence_pool{fetched,pool_size,dropped_published_after_asof,dropped_valid_to_expired,after_filters,used,pool_exhausted,note}**,disconfirm,provenance}（rc=1 = 触及底线集拒）；`log`/`review`/`decide` 同族；⚠️ 2026-10-08 修：`stats`/`self-check` 加**旗标白名单**（未知参数 / `--vault` 缺值 ⇒ rc=2）；`find` 补 `--json` |
| `md_tools mirror` | mode(verify)、dst(镜像目录,默认 `E:\A-data\mirror\`)、src(主库 `indicators.duckdb`)、files、bytes、elapsed_ms、ok；⚠ **已退役（2026-09-29）**：不再作为日更步骤，指标消费改直连 `ducklake_ind`（MVCC）；子命令本体暂留，`mirror\` 目录已排除出所有备份档 |
| 落地/质检 Python 脚本 | 各自统计(landed_days/rows/failed_codes、planned_days、produced、fail_total、matched 等),结构见各脚本 emit 调用处 |
| **质检层 T1~T10 / 财务质检 / 性能验收** | **2026-09-30 新增(审计 P1-6)**:`--json` → `{verdict, notes}`(T*)、`{date, checks, failed}`(财务质检)、`{date, accept{...}, matrix[...], out}`(性能验收);⚠ **FAIL/ERROR → 退出码 1**(此前独立跑恒 rc=0,不能当门禁);`run_all` 仍走 import 调用(契约不变) |
| **元数据/同步元数据表** | **2026-09-30 新增**:`--table stock_universe\|factor_gap\|all`(缺省 all=原行为)、`--json` → `{tables, elapsed_s}` |
| **元数据/元数据清洗** | **2026-09-30 新增**:`--dry-run`(只算不写:跳过备份/CSV 写回/业务库写入)、`--json` → `{dry_run, stocks, with_data, with_factor, delisted, fixed_list_date, factor_gap, elapsed_s}` |
| **落地/财务时点事件落地** | **2026-09-30 新增**:`--dry-run`(只读预览:报正本字符数/tsh_* 水位/当前事件表,不重放)、`--json` → `{watermark, rows_ttm, rows_share, seconds}` |

## 4. status 判定口径(全链路数据新鲜度)

- `md_tools status [--json]`:只读聚合各库最新日,秒级;基准=**事实层最新日**
  (链条起点;不用"今天"——非交易日/未到日更时间会误报)
- 节名固定**九**节:`fact_1min` / `biz_1min` / `indicators` / `index_db` / `finance` / **`crypto`**（加密域,2026-10-02 新增;只报不判,与 A 股故障域不串线）/ **`ann`**（公告域,2026-10-05 新增;只报不判）/ `channel` / `v2_health`
  （2026-09-29 起 `indicators`/`index_db`/`finance` 三节已切 lake 直读,实跑全绿:
  `indicators ✓ 2026-09-28`、`index_db ✓ 19 只,8562 日`、`finance ✓ 20260630`）
- 层间比较:biz_1min 落后 fact → stale;indicators 落后 biz → stale;
  index_db 落后 fact → stale;**finance 独立期节奏只报不判**;通道健康 primary_alive
  失活 → stale;v2_health 状态 FAIL → stale
- 库被锁(日更写入中)→ 该节 `busy`,不计入失败退出码;退出码 0=无 stale/missing,1=有
- 派生 5/15/30min 大表**不做** max 扫描(可能慢)——新鲜度由 派生频率落地.py
  幂等对账与健康检查兜底;连接先 `SET autoinstall/autoload_known_extensions=false`
  (icu 联网挂死陷阱)

## 5. 兼容约定

- **只加不改**：存量参数名永不改名（如 复权因子落地.py 的 `--日期`，传 `--date`
  会误触全量——已知陷阱）；人读输出格式不变，JSON 只追加在末尾
- **`md_tools mirror` 已退役（2026-09-29）**：原日更第 ⑨b 步「`mirror --verify` 刷新
  `E:\A-data\mirror\indicators.duckdb`」取消——五库 lake 化后指标消费直连 `ducklake_ind`
  （lake MVCC，读者不再被写窗口挡住），子命令本体暂留但不再调用；
  新增子命令 `lake-maintain` 接管日更收尾（DuckLake 生命周期维护）
- **md_tools build-ind 的 `--out` 语义变更（2026-09-29）**：传 **lake 目录**（默认 `E:/A-data/ducklake_ind`），
  传 `.duckdb` 报 `bad_args: --out 现为 DuckLake 目录…`
- 新增 md_tools 子命令照 build-biz 模式:手写 argv 解析 + take_val 缺值报 bad_args +
  未知参数 fail fast(不静默忽略)+ 成功收尾构造 data + `--json` 分支
- 帮助:md_tools 无参数或 `help/--help/-h` 打 usage(退出 0);未知子命令打 usage
  并退出 2

## 6. 帮助与参数守卫(2026-09-30 CLI 审计后全项目统一)

审计实测(脚本集 = `scripts\v2\` 下的 CLI 脚本 —— 非 `_` 前缀、不含库模块 `lakedb.py`,当次 33 个):**25 个原先既不认 `--help`、也不拦未知参数**
—— 传 `--help` 会**直接执行主流程**(实测触发过全量财务重导与元数据写回)。现统一为下表口径,**新增脚本一律照此办理**
(**2026-10-01 复测**:集合已增至 **36 个** —— 审计后新增 `质检\技能体检.py`/`质检\池库体检.py`/`质检\新池脚手架.py`;
**2026-10-02 复测:37 个** —— 再新增 `质检\门禁.py`(全项目统一门禁入口,argparse,`--help` rc=0、未知旗标 rc=2,合规);例外见下表):

> 🔴 **2026-10-19 复核：上面这条「全量达标」结论已失效**（历史记录保留，见下表标注）——
> 同口径重数（`scripts\v2\` + `落地\` + `质检\` + `元数据\` 下非 `_`、不含 `lakedb.py`），脚本集现为 **129 个**：
> **66 个 argparse**（`-h` 自动可用）· **43 个无 argparse 但有 `--help` 字面/守卫** · **20 个两者皆无**
> —— 后者 = `交易日历.py 公告规则.py 原始层.py 原始层规则.py 期货规则.py 研报规则.py 补落调样公告.py 补拉原始层.py 东财质检.py 原始层质检.py 因子算子金标生成.py 暖机声明同步.py 期货史实单日对拍.py 期货平今平昨对拍.py 期货强平对拍.py 期货换月对拍.py 知识库检索验收.py 缺陷单体检.py 预设体检.py 路径.py`。
> ⚠️ **实测反例（正是本节开头警告的形态，今天仍成立）**：`%PY% scripts\v2\质检\原始层质检.py --help` → **rc=124（60s 超时未退出 = 它把主流程跑起来了，没打用法）**；
> `质检\因子组合层.py --help` 输出「OK K2 最小 bench 可跑 rc=0」、`质检\知识库检索验收.py --help` 输出「金题集：24 题」—— 同样是"跑主流程"而非帮助。
> ⇒ **新增脚本"照此办理"目前没有判据兜底**。待做（**属"变严"，不需请示**）：把「`--help` rc=0 且不跑主流程 / 未知旗标 rc=2」做成门禁域（扫 `scripts\v2\**` 新脚本，**单跑 + 超时**，超时即判红）。
> 逐个脚本的实测结论以本节为**历史基线**，**别当成现状**；引用前请重跑一次带 `timeout` 的 `--help`。

| 要求 | 历史达标记录（2026-10-01 / 10-02 复测；⚠️ **现状见上方 2026-10-19 复核**） |
|:--|:--|
| `-h/--help` 可发现(rc=0) | 【历史】**37/37 Python 脚本**（2026-10-02 复测）;原 2 例例外（`质检\池库体检.py`/`质检\新池脚手架.py` 能打用法但 rc=2 —— `except SystemExit: return 2` 把 argparse 的 `--help` 退出 0 一起吞了）**已修**（按 `e.code` 区分 --help 与真用法错误）;md_tools 支持子命令级(`build-biz --help`);`strategy pool <子命令> --help`;`sim_train --help` 与 `<命令> --help` |
| 未知参数 fail fast(rc=2) | 【历史】**37/37 Python 脚本**(审计 33 个 + 后续新增 4 个实测 `--bogus-flag`→rc=2);md_tools / sim_train / strategy backtest 原生达标;`strategy pool` 子命令已补旗标白名单(此前**静默忽略**) |
| 取值旗标缺值 → `bad_args` | `_cli.guard` 统一拦截(此前 `sys.argv.index(x)+1` 会 IndexError → 内部错误 3) |
| envelope `message` 不带分类前缀 | md_tools 已对齐(此前 `build-ind/query-ind` 的 message 带 `bad_args: `) |

- **Python 脚本接法**:`scripts\v2\_cli.py` 提供 `guard_argv(known, usage, value_flags, command, allow_positional)`;
  脚本里写 `_KNOWN_FLAGS` 白名单常量 + 入口一行调用(参考 `质检\财务质检.py`=无参脚本、
  `落地\复权因子落地.py`=带取值旗标)。**不接守卫的新脚本视为违反本节**。
- **编码兜底(必查)**:Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码,打印 `✓/✗/⚠`
  会 `UnicodeEncodeError` → **rc=1 且 envelope 丢失**(日更 ②⑤⑩ 曾全线中招)。`_cli.py` 导入即
  `reconfigure(encoding="utf-8", errors="replace")`;未接守卫的脚本在文件头自行兜底(照 `质检\run_all.py`)。
  ⚠️ **2026-10-19 复核**：上面那句"未接守卫的脚本自行兜底"目前是**未兑现的承诺** —— 见 §6 顶部复核中那 **20 个既无 argparse 也无 `--help` 字面/守卫**的脚本（它们是否自行兜底**未逐个实核**，只做了一步静态筛查）。
  待做：把「导入即 `reconfigure`」也纳入同一条门禁判据（与 §6 的 `--help`/未知旗标判据同一批）。
  Agent 驱动兜底:`$env:PYTHONIOENCODING='utf-8'`（这条**任何时候都建议加**，与脚本自身是否兜底无关）。
