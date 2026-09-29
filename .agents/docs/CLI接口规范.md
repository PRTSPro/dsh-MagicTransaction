# CLI 接口规范(2026-09-25 定稿)

> 全项目机器接口的统一契约。新增/修改任何 CLI(含 md_tools 子命令、apps 侧、
> scripts\v2 落地与质检脚本)一律照此执行;Agent 驱动 CLI 时按本规范解析。

## 1. envelope schema=1(机器输出,全项目逐字段一致)

正本实现:`apps\sim_train_rs\src\emit.rs`(Rust 完整版,含 LAST 记账)、
`scripts\md_tools\src\emit.rs`(精简版)、`apps\strategy\cli.py`(Python 版)。

```json
// 成功(退出码 0)
{"schema": 1, "ok": true,  "command": "build-biz", "data": {...}}
// 失败(退出码按 §2)
{"schema": 1, "ok": false, "command": "build-biz", "error": {"code": "...", "message": "..."}}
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
| `md_tools lake-maintain` | **2026-09-29 新增**：key(单库或 all)、keep_snapshots、dry_run、lakes[{key,snapshots_before/after,expired,pending_before,deleted_files,deleted_sample}]、total_deleted_files；⚠ 日更收尾步（过期旧快照 + 清理无引用数据文件）|
| `md_tools mirror` | mode(verify)、dst(镜像目录,默认 `F:\A-data\mirror\`)、src(主库 `indicators.duckdb`)、files、bytes、elapsed_ms、ok；⚠ **已退役（2026-09-29）**：不再作为日更步骤，指标消费改直连 `ducklake_ind`（MVCC）；子命令本体暂留，`mirror\` 目录已排除出所有备份档 |
| 落地/质检 Python 脚本 | 各自统计(landed_days/rows/failed_codes、planned_days、produced、fail_total、matched 等),结构见各脚本 emit 调用处 |

## 4. status 判定口径(全链路数据新鲜度)

- `md_tools status [--json]`:只读聚合各库最新日,秒级;基准=**事实层最新日**
  (链条起点;不用"今天"——非交易日/未到日更时间会误报)
- 节名固定七节:`fact_1min` / `biz_1min` / `indicators` / `index_db` / `finance` / `channel` / `v2_health`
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
  `F:\A-data\mirror\indicators.duckdb`」取消——五库 lake 化后指标消费直连 `ducklake_ind`
  （lake MVCC，读者不再被写窗口挡住），子命令本体暂留但不再调用；
  新增子命令 `lake-maintain` 接管日更收尾（DuckLake 生命周期维护）
- **md_tools build-ind 的 `--out` 语义变更（2026-09-29）**：传 **lake 目录**（默认 `F:/A-data/ducklake_ind`），
  传 `.duckdb` 报 `bad_args: --out 现为 DuckLake 目录…`
- 新增 md_tools 子命令照 build-biz 模式:手写 argv 解析 + take_val 缺值报 bad_args +
  未知参数 fail fast(不静默忽略)+ 成功收尾构造 data + `--json` 分支
- 帮助:md_tools 无参数或 `help/--help/-h` 打 usage(退出 0);未知子命令打 usage
  并退出 2
