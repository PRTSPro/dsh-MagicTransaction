# CLI 接口规范(2026-09-25 定稿)

> 全项目机器接口的统一契约。新增/修改任何 CLI(含 md_tools 子命令、apps 侧、
> scripts\v2 落地与质检脚本)一律照此执行;Agent 驱动 CLI 时按本规范解析。
> **契约版本：schema=1 语义版 1.0**（2026-10-04 冻结）—— 正本 .agents\docs\契约冻结清单.md，
> 机器判据 scripts\v2\质检\契约兼容性.py（已挂门禁「契约兼容性」域）；
> 变更须三处同改版本号：本行 · lakedb.py::CONTRACT_VERSION · 契约兼容性.py::EXPECT_VERSION。
>
> 🔴 **流路由（§1.1，2026-10-23 写死）**：**人读视图 → stderr；`--json` envelope → stdout（末行）**。
> ⇒ **只读 stdout 的消费方读不到人读输出**；要拿人读必须 `2>&1`（**重定向顺序不能反**）或显式读 stderr。
> 机器判据 = 门禁「契约兼容性」域 **A5 / A2**（缺陷单 `工作区\缺陷单\20261016-01`）。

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

> 🔴 **本契约对 Python CLI 同样成立**（2026-10-26 补，DEF-20261026-41）：147 个 Python CLI
> 的 `--json` 末行必须同样是 `{"schema":1,…}`。机器判据 = `质检\CLI体检.py` 的
> **F12**（未登记裸 dict ⇒ FAIL；登记必须绑**仍 open** 的 DEF 锚）与
> **W13**（「走了 envelope」的证据必须来自结构位置 —— dict 键 / `["schema"]` 下标 / `schema=`
> 关键字 / 共享 `emit_*` helper；**解析别人输出的 `if "schema" in payload:` 不算**）。
> 冻结面的完整表格见 `.agents\docs\契约冻结清单.md` §A2。

⚠️ `command` 一律填**子命令名**（`build-biz` / `kb stats` / `kb find` / `alpha bench` / `alpha check` /
`alpha runs list` / `alpha picks` …）—— 2026-10-08 审查 L11-03：alpha 各子命令此前一律填笼统的
`"alpha"`，机器侧分辨不出是哪个子命令（已逐个改具体名，与 kb 口径一致）。
```

- `--json` 时 envelope 恒走 **stdout**;人读日志恒走 **stderr**(md_tools 本就如此;
  Python 脚本人读 print 在 stdout,JSON 行追加在最后一行,逐行解析取最后一行 `{` 开头者)
  —— **消费方判据（只读 stdout 读不到人读输出 / `2>&1` 顺序）见 §1.1**（2026-10-23 写死）
- **Python 侧 json.dumps 一律不带 ensure_ascii=False**(默认 ASCII 转义):Windows
  重定向 stdout 时 Python 按 locale(GBK)编码写管道,ensure_ascii=False 会产出
  GBK 字节流,下游按 UTF-8 解析必乱;ASCII 转义零编码歧义,json.loads 后还原中文
- Rust 侧 serde_json 直接输出 UTF-8 字节,无编码转换问题,保持中文原样

### 1.1 流路由：人读视图 → stderr；`--json` envelope → stdout（2026-10-23 写死）

> **条款（一句话）**：**人读视图恒走 stderr；`--json` 的 envelope 恒在 stdout 的末行。**
> **消费方判据（一句话）**：**只读 stdout ⇒ 读不到人读输出**（那是一条**空流**，不是"命令没干活"）；
> 要人读输出必须 `2>&1`（**顺序不能反**）或显式读 stderr；**`--json` 消费不受影响**（envelope 恒在 stdout）。

**为什么写死**（缺陷单 `工作区\缺陷单\20261016-01`）：`md_tools status` 的人读表**整张走 stderr**，
stdout 在非 `--json` 时**为空**；一个只读 stdout 的消费方（2026-10-16 的 prod 验收队友）拿到 0 字节，
把"流选错"读成了"status 没输出 / 命令没干活"。平台不为这种事报错 —— 它只是**静默地什么都读不到**，
所以必须有可查条款 + 机器判据，不能靠"常见 CLI 直觉"。

**实测事实（本机 2026-10-23，`md_tools` release 二进制）**：

| 调用 | 退出码 | stdout | stderr |
|:--|:--|:--|:--|
| `md_tools status` | 0 / **1**（数据 stale） | **0 字节（空）** | 人读表（≈1.5 KB） |
| `md_tools status --json` | 同上 | **envelope（1 行，末行）** | 人读表（照打，不因 `--json` 消失） |
| `md_tools help` / `md_tools`（无参） | 0 | **0 字节（空）** | usage 全文 |
| `md_tools help --json` | 0 | envelope（含 `data.commands`） | 空 |

**根因位置（Rust 侧）**：`scripts\md_tools\src\main.rs::out()` 写 `std::io::stderr()` —— 所有人读视图走它；
envelope 走 `println!`（stdout）。⇒ 谁把人读"为了方便"改回 stdout，本条款的判据当场红。
另：`md_tools status` **首行**自 2026-10-23 起打印 `(人读表走 stderr；--json 走 stdout)`
（`main.rs::cmd_status` 入口），它同样走 stderr ⇒ 人眼一眼能看到该取哪路；但它**不是判据**（判据是下面的 A5/A2）。

**消费方怎么取（照抄其一）**：

```bash
# ✅ 两路都要进文件（顺序！先定 stdout，再让 stderr 跟随）
md_tools.exe status > out.txt 2>&1
# ❌ 顺序反了：stderr 仍指向终端，out.txt 里只有空的 stdout（实测 0 字节）
md_tools.exe status 2>&1 > out.txt
# ✅ 只要人读（stdout 丢弃）——这个顺序是对的：先把 stderr 接到终端，再把 stdout 丢掉
md_tools.exe status 2>&1 >/dev/null
```

```powershell
& $exe status 2>&1 | Out-String        # 合并两路进管道（此后分不清来源，只适合"两路全要"）
& $exe status 1> out.txt 2> err.txt    # 分队（要判别来源就用这个：实测 out=0B / err≈1.5KB）
& $exe status *> all.txt               # 全合并进文件
$so = & $exe status 2>$null            # 只读 stdout ⇒ 人读表全丢（实测长度 0）
```

- ⚠️ **顺序**：bash 的 `2>&1 >file`（想把两路都收进文件时）会把 stderr 留在终端；**先定 stdout，再让 stderr 跟上**。
- ⚠️ **混流后不可分**：一旦 `2>&1` 合并，就再也分不出哪行是人读、哪行是 envelope；判 envelope 请**只读 stdout**
  （口径同 §1：取最后一个 `{` 开头的行）。
- **`--json` 消费不受本条影响**：envelope 恒在 stdout，`subprocess.run(capture_output=True)` 的 `.stdout` 就是它。

**Python 脚本一侧（与本条不同，别套错）**：`scripts\v2\` 的 Python CLI 人读 `print` 在 **stdout**，
envelope **追加在最后一行**（同一流）⇒ 消费方读 stdout、取最后一行 `{` 开头者（§1 第 2 条）。
本节"两路分流"只对 `md_tools`（及照此实现的 Rust 二进制）成立。

**机器判据**：`%PY% scripts\v2\质检\契约兼容性.py` 的 **A5 / A2 / A1**（门禁「契约兼容性」域）：

| 码 | 判据 | 2026-10-23 实测 |
|:--|:--|:--|
| **A5** | `md_tools help`（人读）**stdout 必须为空**、stderr 非空 ⇒ 否则红（流被 flip / 人读被灌进 stdout） | `stdout 0B / stderr 10039 字符` ⇒ OK |
| **A2** | `md_tools status --json` 的 envelope 必须在 **stdout 末行**且 `schema==1`、`ok` 是布尔（**不看 rc**） | OK |
| **A1** | `md_tools help --json` **rc=0** + envelope `schema=1/ok=true` + `data.commands` 非空（**与数据无关的存活探针**） | OK |

**可复跑的负例（证明这三条真会红）**：`工作区\缺陷单清理_20261023\_负例验证.py`
—— 造假二进制（`rc=0` 但 stdout 不是 envelope / `schema=2` / 人读写进 stdout）⇒ 本域 rc=1；
再用「模拟数据 stale 日」的假二进制证明**数据落后不再假红**（同一夹具喂旧判据则 rc=1）。

### 1.2 质检判定字段 `verdict v1`（B2，2026-10-30）

质检脚本的 envelope 在 `data` 里有三个**约定字段**（由 `质检\_common.py::emit_verdict` 统一产出，
用 `check()` 造单条判据）：

| 字段 | 类型 | 含义 |
|:--|:--|:--|
| `verdict` | `PASS/WARN/FAIL/ERROR` | 该域自己的判定（与退出码同义，但更细） |
| `checks` | `[{id,status,detail}]` | 逐判据结果（`check("C3","PASS","...")`）—— 让门禁能归因到**判据 id**，而不是猜整段文本 |
| `kind` | `data_gap` / `judge_invalid` / `flaky` / `null` | "这条红是谁造成的"：等补数 / 判据失效 / 抖动 |
| `next_step` | string / null | 一句话处置（可粘贴命令，或该看哪份文档） |

**为什么需要**：门禁原来只能扫人读文本的尾 12 行来判断"红了没有、是谁"，实锤过三次误读
（`结论 PASS（FAIL 0 / WARN 0 / SKIP 0）` 被误标 WARN；加密域 477 次红的末行全是"未验证"；
备份域末行是处置提示）。结构化 verdict 把这件事从"猜文本"变成"读字段"。

**门禁的判读规则（🔴 只许加严，不许洗白）**：

| 情形 | 判读 |
|:--|:--|
| `rc≠0` | 永远失败/超时（**rc 是硬信号，不许被 JSON 的 PASS 洗白**） |
| `rc=0` 且 `verdict=FAIL/ERROR` | **判红**（域自己说失败，比出口码细） |
| `rc=0` 且 `verdict=WARN/SKIP` | 判读列标出（文本里可能没打） |
| 找不到 envelope | **完全退回文本判读**（零行为变化，向后兼容） |

判据 = `门禁.py --self-test` 的 ⑥/⑥b/⑥c/⑥d/⑥e（四个方向各一例 + "envelope 不在末行也能找到"）。
**接入进度（2026-11-08）**：`GATES` **64 / 77 域**带 `--json`（2026-11-08 按 GATES 逐条数：77 域里 13 个不带 `--json`，全是测试执行器 + 3 个白名单未登记域）。
13 个豁免：**10 个测试执行器**（pytest / cargo，本来就没有 envelope）+ **3 个"预扫描有 `--json` 但白名单没登记"**
（`加密重建对拍` / `策略契约` / `CLI 统一入口` —— 加了会被 fail-fast 拒，得先补 `_KNOWN_FLAGS`，另案）。
棘轮：**新增域必须带 `--json`**；未接的域仍走文本兜底。

⚠️ **`ok` 字段的语义不统一 ⇒ 不作判据依据**：有的域 `ok` = "判据干净"，而 `rc` = "要不要拦人"。
实锤：`策略死参数` 有 4 个死参数时输出 `ok=false` 但 `rc=0`（缺省 WARN 不拦，`--strict` 才拦）。
所以门禁**只认 `data.verdict`**；对"**没有 `verdict` 字段、但 `ok=false` 且 `rc=0`**"的域，
按 **WARN** 标出（**不判红**）—— 判据 = 门禁自检 **⑧ / ⑧b / ⑧c**。
（这条规则上线前，那 4 个死参数被**静默判 PASS**；上线后判读列看得见 WARN。）

## 2. 退出码语义(0/1/2/3/4)

| 退出码 | error.code | 语义 | 实例 |
|:--|:--|:--|:--|
| 0 | — | 成功(含幂等 skip、部分成功但无失败项) | 已入库日重跑自动跳过 |
| 1 | `rejected` / `partial_fail` / `no_data` / `period_fail` / `db_locked` | 业务失败:校验不过、部分拉取失败、库锁 | 归档校验失败、缺口>腾讯深度、fin_import_log 有 fail |
| 2 | `bad_args` | 用法错误:未知子命令、未知参数、缺参、格式错 | `--date 2026-09-24` 格式错、`--date` 缺值 |
| 3 | `error` | 内部错误(意外 IO/duckdb 异常兜底) | 磁盘满等 |
| **4** | **`partial`（未跑完）** | **设计允许的滚动推进**：本轮没跑完、下轮续 —— **不是失败**，但**也不是成功** | `日更机械.py --phase crypto` 的 c1 预算耗尽（`未跑(预算)`）|

- 🔴 **4 是 2026-10-27 新增（老板令，缺陷单 DEF-20261027-08 验收③）**，只给「未跑完(PARTIAL)」用：
  此前它与**真失败**同为 `1` ⇒ 计划任务的 `LastRC` 分不出"设计允许的滚动推进"与"坏了"，
  日志里 0 条 ERROR 而 rc 连续 24h 非 0，两边读出来的是相反结论。
  - **优先级**：真失败 ⇒ 1（**永远压过 4**）· 让路失败/内部错 ⇒ 3（不变）· 撞锁 `SKIP(busy)` ⇒ 1（不变）·
    只有 pending ⇒ 4 · 全成功 ⇒ 0。判据 = `日更机械.py --self-test` 的 ⑬g（含"真失败仍 rc=1"负例）。
  - **不是放宽**：4 仍然**非 0** ⇒ 计划任务照样标红、门禁照旧判红；只是把两类分开。
  - ⚠️ 消费方写法：`rc in (0,)` 才是"干完了"；`rc == 4` 时**不要**按失败排查，看台账的
    `pending` 列表与下一轮完成量（`加密质检.py` 的 C13 会判"续跑有没有真前进"）。
  - 🔴 **`4` 的第二用法：未执行（2026-10-30，门禁单例锁）** —— `门禁.py` 同一时刻只允许一个实例
    （`_state\门禁.lock`）；已有**活着的**持有者时，本轮**一个域都不跑**，返回 `4` 并打印持有者
    pid/argv/已跑时长 + 三条处置（等它 / `--status` 看台账 / `--only` 只跑受影响域），`--json`
    出口带 `data.lock_holder`。**不返回 0**（没跑报绿是假绿）；**不返回 1**（不是业务失败）。
    陈旧锁（持有进程已死）自动清理接管，不需要人工删文件；逃生阀 `ADATA_GATE_NO_LOCK=1`。
    `--status` 会统计窗口内"被挡下 N 次"（`data.lock_blocked`）。

- md_tools 的分类机制:错误字符串前缀 `bad_args:` / `rejected:`,main() 统一
  classify(照 strategy_rs 模式);duckdb 锁错误(消息含「另一个程序」/ lock)识别为
  `db_locked` → 1
- Python 侧 `raise SystemExit(main())` / `sys.exit(main())`,main 返回 0/1;
  argparse 自身的用法错误天然退出 2,与规范咬合

### 2.1 门禁分档（B1，2026-10-30）—— "该跑多少"从判断变成读数

> 起因（老板 2026-10-30）：3 个并行开发会话，每个开发完都跑 `门禁.py --fast`（91/93 域），
> 7 天实测 **61 次真跑 × 约 28 分钟 ≈ 29 小时**，而其中绝大多数域与本次改动**无因果关系**。

| 档 | 命令 | 跑什么 | 实测成本 | 何时用 |
|:--|:--|:--|:--|:--|
| **秒档** | `门禁.py --sec` | `class=struct`（28 域：结构/静态/契约） | **50 秒** | 改文档/技能/预设/小脚本 |
| **开发档** | `门禁.py --dev` | `struct+code`（47 域，**跳过 data/external/meta**） | **8.2 分钟** | 改了代码但不确定影响面 |
| **影响面档** | `门禁.py --affect <path...>` | 共享层→全部；否则载体/inputs 命中（可用 `--git` 从 `git status` 取） | **~1 分钟**（4 域样例 57s） | 知道改了哪些文件（推荐） |
| **交付档** | `门禁.py --full --yes` | 全部域（现值以 `--dry-run --full` 为准） | 30~35 分钟 | **交付/验收签字唯一有效档**（2026-11-03 起**无旗标不再跑全量**：无档位/单独 `--fast` ⇒ rc=2 拒绝；非 tty 没有 `--yes` ⇒ 拒绝） |
| 计划预览 | 任意档 + `--dry-run` | **不跑任何域**，只打印计划 + 按最近 3 天 p50 预估耗时 | 秒级 | 决定要不要跑 |
| 台账档 | `--status` | 不跑域，读 logs 报"上次真跑/上次全量绿/被锁挡下" | ~10 秒 | 交付前确认数据域验过 |

**分档的唯一真相** = `门禁.py::DOMAIN_CLASS`（93 域逐条登记），**缺一即 I5 判红**（防止新增域被静默跳过 = 假绿）。
`--affect` 的输入面 = `DOMAIN_INPUTS`（只给"载体推不出来"的域填）+ `SHARED_FILES`（共享层 ⇒ 全部域）。

**`--affect` 的 fail-closed 口径（不许放宽）**：推不出来的路径 ⇒ **rc=4 并点名**，
绝不静默退化成全量（浪费）或 `--sec`（漏检）。处置只有两条：给域登记输入面，或显式 `--only`。

⚠️ `--sec` / `--dev` / `--affect` **互斥**（后两者语义不同，叠加会产生空集）；`--fast` / `--only` 仍可叠加（语义未变）。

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
- 🔴 **`status` 的退出码不是「CLI 活着」的证据**（缺陷单 20261020-02 的根因）：数据 stale/missing 即 **rc=1**，
  而且 stale 时它**仍会打印合法 envelope**（`emit::ok` ⇒ `ok=true`，见 `scripts\md_tools\src\status.rs`）
  ⇒ 任何"健康探针/存活检查"**都不许**拿 `status` 的 rc 当二进制存活判据 —— 数据新鲜度与 CLI 契约正交。
  存活探针一律用 **`help --json`**（只读 `SUBCOMMANDS` 常量表、不打开任何 lake）⇒ 见 §1.1 的 A1/A2/A5。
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
- **中文旗标的英文别名（2026-10-21 批 C，纯加法）**：中文旗标**冻结不改名**（本节第 1 条），但
  `scripts\v2\CLI词表.py::ALIASES` 给 **23 条**配了英文别名（`--日期` ⇒ `--date`、`--起` ⇒ `--start`、
  `--补漏` ⇒ `--backfill` …）。两条路线的落地方式**不同**：

  | 路线 | 怎么生效 | 覆盖率 |
  |:--|:--|:--|
  | `_cli` 守卫（`guard`/`guard_argv`） | `_cli.normalize_flags()` 在守卫里归一：**只有目标中文旗标在该脚本自己的白名单里**时才改写 ⇒ 纯加法（没声明的目标不映射；自带英文 `--verify` 的脚本原语义零影响）。`guard_argv` 把结果**回写 `sys.argv`**，`argparse` 才看得到 | 9 个含中文旗标的守卫脚本；65 个守卫脚本统一受益 |
  | argparse / 手写解析 | 必须显式声明：`add_argument("--中文", "--英文", dest=…)`（**`dest` 要写死**），或 `if a in ("--中文", "--英文")` | 6 个脚本（分钟腾讯日更 / 指数日线腾讯 / 日切片落地 / 研报日更 / A股制度与流动性实测 / 知识库源存档） |

  **判据 F15**：非 `_cli` 路线的别名必须出现在 `--help` 里（否则 Agent 发现不到 = 等于没有）。
  **自检**：`%PY% scripts\v2\_cli.py --self-test`（8 例）· `CLI体检.py --self-test`（F15 正反例）。
  **只加不改**：中文原名行为**逐字不变**（改动时逐个脚本做了"中文原名 rc/报错首行 改前=改后"对照）。

## 6. 帮助与参数守卫(2026-09-30 CLI 审计后全项目统一)

审计实测(脚本集 = `scripts\v2\` 下的 CLI 脚本 —— 非 `_` 前缀、不含库模块 `lakedb.py`,当次 33 个):**25 个原先既不认 `--help`、也不拦未知参数**
—— 传 `--help` 会**直接执行主流程**(实测触发过全量财务重导与元数据写回)。现统一为下表口径,**新增脚本一律照此办理**
(**2026-10-01 复测**:集合已增至 **36 个** —— 审计后新增 `质检\技能体检.py`/`质检\池库体检.py`/`质检\新池脚手架.py`;
**2026-10-02 复测:37 个** —— 再新增 `质检\门禁.py`(全项目统一门禁入口,argparse,`--help` rc=0、未知旗标 rc=2,合规);例外见下表):

> 🔴 **2026-10-19 复核：上面这条「全量达标」结论已失效**（历史记录保留，见下表标注）——
> 同口径重数（`scripts\v2\` + `落地\` + `质检\` + `元数据\` 下非 `_`、不含 `lakedb.py`），脚本集现为 **129 个**：
> **66 个 argparse**（`-h` 自动可用）· **43 个无 argparse 但有 `--help` 字面/守卫** · **20 个两者皆无**
> —— 后者 = `交易日历.py 公告规则.py 原始层.py 原始层规则.py 期货规则.py 研报规则.py 补落调样公告.py 补拉原始层.py 东财质检.py 原始层质检.py 因子算子金标生成.py 暖机声明同步.py 期货史实单日对拍.py 期货平今平昨对拍.py 期货强平对拍.py 期货换月对拍.py 知识库检索验收.py 缺陷单体检.py 预设体检.py 路径.py`。
> ⚠️ **实测反例（正是本节开头警告的形态）**：`%PY% scripts\v2\质检\原始层质检.py --help` → **rc=124（60s 超时未退出 = 它把主流程跑起来了，没打用法）**；
> `质检\因子组合层.py --help` 输出「OK K2 最小 bench 可跑 rc=0」、`质检\知识库检索验收.py --help` 输出「金题集：24 题」—— 同样是"跑主流程"而非帮助。
> ⇒ **新增脚本"照此办理"没有判据兜底。**

### 6.1 ✅ 2026-10-20 收口：判据已立项，存量已清零（CLI 建设轮）

**判据**：`%PY% scripts\v2\质检\CLI体检.py`（门禁「CLI 契约」域 + 「CLI 契约（自检）」域）。
**清单**：`.agents\docs\CLI清单.md`（机械生成；`--write-doc` / `--check-doc`，清单过期即判红）。

判据逐条（每条都能红，脚本 docstring 有完整口径）：

| 码 | 判据 | 抓什么 |
|:--|:--|:--|
| F1 | 可解析 | 语法坏文件（所有人都用不了） |
| F2 | **`--help` 路径存在**：argparse（**构造 + `parse_args` 都见过**）/ `_cli` 守卫（**必须在模块级、`__main__`，或被 `__main__` 调到的 `main()` 里**）/ getopt+GetoptError / **与 argv 别名的显式比较** | "传 `--help` 会跑主流程"；⚠️ docstring 里写 `--help` 字面**不算**；⚠️ 无关的 `x == "--help"`（日志统计）**不算** |
| F3 | 编码兜底：**AST 里真有** `reconfigure(encoding="utf-8")` / import `_cli` / import 已兜底的共享模块 | GBK 管道下 `UnicodeEncodeError` ⇒ rc=1 + envelope 丢失（已知陷阱 14）；⚠️ **注释里写一句不算**、`encoding="gbk"` 不算 |
| F4 | 模块级守卫**不污染 import 方** | 守卫写在模块级、而该模块被别人 `import` ⇒ 用调用方的 argv 判 help/bad_args |
| F5 | `--help` **真跑通**：rc=0、非空、**含用法信息**（`用法/usage` 或至少一个 `--旗标`）、不超时（超时=红） | 帮助路径在重活之后 / help 文本崩 / 只打一行"已弃用" |
| F6 | 未知旗标 `rc=2` **且报错点名了那个旗标**（严格 argparse 下 rc=2 即足够；`parse_known_args` 必须有证据） | 未知旗标被静默接受；⚠️ rc=2 来自"缺必填参数"也不算 |
| F7 | **调用点旗标 ⊆ 自己声明的白名单** | 给脚本补白名单时漏一个 ⇒ 03:00 日更当场 bad_args（安全网） |
| F8 | `md_tools` 分派臂（**支持 `"a" \| "b" =>` 多臂**）↔ `SUBCOMMANDS` 登记表**双向一致** | 加了子命令没进 usage 首行（真实事故：`kb` 8 个入口漏了整版；`zoo` 藏在多臂里） |
| F9 | `md_tools help --json` 可枚举（envelope `data.commands`） | 机器侧发现不到子命令 |
| F10 | `md_tools` 未知子命令 `rc=2` | 同上 |
| W1 | `--json` 但无 envelope `"schema"` | 机器接口不合契约（数据流 JSON 走 `BARE_JSON_REGISTRY` 登记豁免） |
| W2/W3 | 无说明（docstring 首行空）/ `--help` 耗时 >12s | 可发现性 & 每次读用法都付重活代价（⚠️ W3 对机器负载敏感：空载 0 条、备份并发时十余条） |
| W4 | `md_tools` 无参 rc≠0 | 规范要求"无参打 usage 退 0" |
| W5 | 疑似纯库未登记（无 CLI 面且被 import） | 逼着把"它不是 CLI"写进 `LIBRARY_REGISTRY` |
| W6 | 数据流 JSON 登记过期 | 该脚本已有 envelope，登记该摘除（否则豁免会永久留着） |
| W7 | 库登记过期（它现在有帮助路径/守卫） | 该脚本已成 CLI，从 `LIBRARY_REGISTRY` 摘除 |
| W8 | 调用点参数形态**静态判不出**（`+变量` / `*展开` / `**字典`） | 安全网宁可吵不可漏：人工确认它传的旗标都在白名单里 |
| W9 | **帮助没提到自己接受的旗标**（每个脚本一条，汇总成 1 行） | 帮助与参数面漂移；照 help 写会漏旗标（先 WARN，收敛后转红） |
| W10 | **帮助提到但脚本不接受** | 文档过期 / 指的是别的命令；照抄就 bad_args（别的命令的旗标走 `HELP_SCOPE_EXEMPT` 登记） |
| F13 | 声明了 `SUBCOMMANDS` 的子命令式 CLI 必须能 `help --json` | 机器侧枚举不到子命令（声明与 JSON 名字集合必须逐一相等）；未声明的不判（opt-in） |
| F14 | **旗标词表**：新增中文旗标（未登记 `CLI词表.LEGACY_CJK`）/ 英文形状不合规（大写·下划线·中英混拼） | 词表腐烂；存量 16 个入口的中文旗标已登记（契约冻结不改名） |
| F15 | **英文别名可发现性**（2026-10-21 批 C）：词表登记了「中文旗标 ⇒ 英文别名」，**非 `_cli` 路线**（argparse/getopt/手写）的脚本必须把别名写进 `--help` | 别名只写在词表里、脚本不认 ⇒ 给 Agent 一个"看着能用、调用就 bad_args"的陷阱（实测 41 条别名里 6 条如此）。`_cli` 路线由 `normalize_flags` 自动生效，不判 |
| W11 | 写数据层但无 `--dry-run`（登记 `CLI体检.DRY_EXEMPT` 可豁免，当前 **7 条**且全部是"只读误判"或"已退役"） | 危险操作无法试跑（先 WARN，补全后转红；矩阵 → `CLI清单.md` §3c，机械生成） |

**帮助生成（2026-10-20 批 B，`_cli.render_help`）**：`guard_argv(..., subcommands=, examples=,
flag_help=, show_exits=)` 可输出「用法 + 旗标表 + 子命令 + 例子 + 退出码」，中文按显示宽度对齐；
**不传则输出与旧版逐字节一致**（保护历史快照）。此外 `guard()` 在 `--help` 时会**自动补齐**白名单里
docstring 未提到的旗标（`known` 与校验同源，天然不漂）—— 新增脚本不必手写旗标表。

🔴 **动态探测只在静态判据通过时执行** —— 没守卫的脚本 `--help` 会跑主流程（历史上真触发过全量财务重导），
**判据不许自己成为事故源**。这也是"修好一个脚本，它才会被真跑验证"的顺序来源。
⚠️ 这条承诺在 2026-10-20 的**对抗审查**里被证伪过一次（F2 首版把无关的 `== "--help"` 当帮助路径 ⇒
判据亲手跑了两次主流程），随后按"结构证据"重写 F2 并补了负例（`dead_compare_help` / `argparse_unwired`）。

**2026-10-21 实测（本机，批 C/D 收口后）**：入口 **136 = CLI 130 + 纯库 6**（argparse / 守卫 / 显式比较）；
**动态探测 130 个**；**失败 0 / 告警 0**（W9/W10/W11 全部清零）；自检 **41 例**（F15 正反例 2 例）。
`adata help --json` 的 `total=145`（130 Python + 12 md_tools + 3 apps）· `--json` 默认列 136（隐藏一次性 6 个）。
成本：静态 ~28s（136 入口 AST + 调用点扫描）、含动态 120~200s（`--jobs 8`；空载 123s / 备份并发时 195s）。

**本轮修掉的存量缺陷**（每类都留了能变红的判据，不是手工宣称）：

1. **19 个脚本补守卫**（`原始层.py` / `补拉原始层.py` / `路径.py` / `补落调样公告.py` / `东财质检.py` /
   `加密取数回归.py` / `原始层质检.py` / `因子算子金标生成.py` / `因子组合层.py` / `日更自动化体检.py` /
   `暖机声明同步.py` / 期货四件套（`史实单日`/`平今平昨`/`强平`/`换月`）/ `生成T9金标.py` /
   `知识库检索验收.py` / `缺陷单体检.py` / `预设体检.py`）+ `研报规则.py` 的 `__main__` 补守卫。
   模式统一：`_KNOWN_FLAGS` + `_VALUE_FLAGS` + `_cli.guard_argv`（取值旗标缺值 → bad_args）。
2. **2 个 `--help` 真崩**（F5 抓的，静态看不出来）：`落地\筹码分布.py`、`质检\落地前门禁.py` ——
   argparse 的 `help` 文本会再走一遍 `% params`，裸 `%` ⇒ `ValueError: unsupported format character`。
   **写法：help 文本里的 `%` 一律 `%%`**（f-string 里直接写 `%%`；别用 `"%.4f%%" % x` —— 那会先塌成单个 `%`）。
3. **`md_tools` 发现面**：`SUBCOMMANDS` 成为子命令**单一来源**（usage 首行由它派生，原来手写 ⇒ `kb` 漏了一整版）；
   新增 `md_tools help --json`（envelope `data.commands=[{name,summary}]`，**只加不改**；人读输出逐字节不变）；
   Rust 单测 `usage_lists_every_subcommand` / `help_json_lists_all_commands` 钉住。
4. **守卫补丁的调用点校验**：F7 从 `日更机械.py` / `门禁.py` / 计划任务实扫每脚本被传的旗标，
   要求 ⊆ 声明白名单（`--` 之后属于被包裹命令，不计）。**先有这条安全网，才敢给 19 个脚本收紧参数面。**
5. **对抗审查的修复批**（2026-10-20 晚，独立队友审出 6 条"改坏仍全绿"）：F2 换**结构证据**
   （argparse 要见 `parse_args`；literal 要见与 argv 别名的比较；守卫要见调用位置）、F3 改 **AST +
   校验 `encoding` 值**（删掉源码正则）、F5 要求**含用法信息**、F6 要求 rc=2 **点名旗标**、
   F7 对"判不出"的调用点报 **W8**、F8 支持**多臂**；自检从 17 例加到 **29 例**并把判定改成
   **fail 集合精确相等**（首版是超集判定 ⇒ 交叉污染看不出来）。同一轮修掉 3 条假红
   （`from argparse import …` / getopt / docstring 里写 `import X`）。
6. **`--help` 无用法的 13 个脚本补齐**（F5 加固后暴露）：t1/t2/t3/t7/t10、`财务质检`、`缺口归因`、
   `落地回归`、`期货平今平昨对拍`、`期货强平对拍`、`同步元数据表`、`财务时点事件落地`、`研报规则`
   —— 文档串首部加一行「用法：…」，`--help` 从此能给 Agent 可执行的信息。

**判据口径要实测定位**（本轮两次假红都出在这里：只比对 `Compare` 的直接两侧 ⇒ `a in ("-h","--help")` 全漏；按"源码出现 `--json`"判 envelope ⇒ 10 个假红）。详见 `工作区\CLI升级_20261021\CLI面审计_20261020.md` §1。

### 6.3 CLI 面审计（2026-10-20，老板追问后补课）

> 正本 → `工作区\CLI升级_20261021\CLI面审计_20261020.md`；逐入口数据 → `工作区\CLI建设_20261020\审计\CLI面审计.json`。

- **F5 旧口径近乎空判据**：允许"至少提到一个 `--旗标`"就过 ⇒ **12/129 纯靠这条通过**（帮助只有一段说明）。
  已收紧为**必须有「用法/usage」行**（argparse 的 `usage:` 算），12 个脚本补了用法行，现 **0/129 缺**。
  W3 阈值同步 12s → **20s**（并发探测下 12s 会飘，长期误报会训练人忽略告警）。
- **help ≠ 接口文档**：**35/129（27%）接受但 help 没提**；**16/129（12%）help 提到但脚本不接受**,
  其中 4 个是**子命令式 CLI**（旗标在子命令解析器里，静态提取的局限），真漂移 1 个（`原始层.py` 的 `--reason` 已修）。
- **设计层结论**：信封/退出码/参数守卫已成体系（107/129 有 `--json`），但有三类债：
  ① 旗标词表**中英混用**（16 个入口有中文旗标；存量按契约**永不改名**，只能约束新增）；
  ② 帮助不写"怎么用"（27% 未文档化，Top = `复盘.py` 19 / `回看.py` 13）；
  ③ 危险操作面薄（`--dry-run` 19%、`--yes/--force` 6%）。
- **判据边界（不硬塞门禁）**："未文档化"与"帮助提了但脚本不接受"**可判但会假红**（子命令式 CLI）⇒
  暂只在审计报告里报；收敛到个位数再进 WARN。下一轮 4 项处方（带验收判据）见审计报告 §5。

**新脚本照此办理（三行）**：

```python
_KNOWN_FLAGS = ("--json",)            # 自己接受的旗标（取值旗标另写 _VALUE_FLAGS）
from _cli import guard_argv           # 导入即做 stdout/stderr 编码兜底
guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command="脚本名")
```

- 位置：**`if __name__ == "__main__":` 块内的第一行**；只有"从不被别人 import"的脚本才允许放模块级
  （否则 F4 判红 —— 拿调用方的 argv 判自己的 help 是运行时才炸的坑）。
- 免登记「纯库」：被多处 import、没有 argv 面的规则表/库模块，登记进 `CLI体检.py::LIBRARY_REGISTRY` 并写理由。
- **apps 侧 CLI**（`apps\strategy\cli.py`、`apps\live\cli.py`、`apps\sim_train\cli.py`）**尚未纳入**本域扫描面
  （各自有 argparse/手写守卫与测试套件）；接入需先补静态识别规则 —— 这是**已知覆盖边界**，不静默。

> 四批升级的**做到哪 / 还欠什么** → `工作区\CLI升级_20261021\CLI升级进度_20261020.md`。

### 6.4 `--dry-run` 怎么验收（2026-10-21 批 C）

旗标加了不等于对：**必须证明它真的一次都没写**。本轮定下的验收口径（三轮迭代，前两轮都是假绿/假红）：

1. **代码层**：短路点必须早于该脚本的**首次写入**（`lake_attach(..., ro=False)` / `CREATE TABLE` /
   `INSERT` / 原始层 `write(` / 落文件），且 `dry_run()` 内部只开**只读**挂载（`ro=True`）；
2. **行为层（对拍）**：跑 `<脚本> --dry-run` 前/后各打一次**存储指纹**，必须完全一致。指纹 =
   各 lake 的 `*.parquet 数量 + 总字节 + catalog.db 字节` + 原始层/`ann_pdf`/`rep_sum` 的文件数与字节。

   ⚠️ **指纹不许用 mtime**：DuckLake 的**只读挂载**也会更新 `catalog.db` 的 mtime（reader 打开就 touch），
   实测把 8 个脚本全判成"写了库" = 100% 假红。
   ⚠️ **排他**：对拍期间若**另一个任务**正在写某个 lake（实测：`加密收敛_20261020\_fill_driver3.py`
   在写 `ducklake_crypto`，**当时（2026-10-28 切库前）的目录名**），该 lake 的体积每几秒就变 ⇒ 必须排除并**显式标注**，不能静默当作"我写的"；
3. **编排层**：`日更机械.py --phase <phase> --dry-run` 仍列出这些步骤（加旗标不能把编排打坏）。

**2026-10-21 实测**：8 个新增 `--dry-run` 的脚本 —— **8/8 通过**（rc=0 且零写入）。
对拍脚本 `工作区\CLI升级_20261021\_dry对拍.py`（只读；下次改 `--dry-run` 复跑）。
同一轮的对拍**抓到 1 个既有缺陷**（不是本轮引入）：`公告事件派生.py --起 2026-10-20`（带横线）
把日期喂成 `"2026--1-0-20"` ⇒ `ConversionException` rc=1 ⇒ 已加 `norm_date()` + 5 例回归（自检 6/6）。

### 6.5 帮助 / 值域 / 子命令作用域（2026-10-26，DEF-20261023-05）

**三条已落地的口径**（Python 侧；判据是能变红的实测，见下）：

| # | 口径 | 为什么 | 现状 |
|:--|:--|:--|:--|
| H1 | **`--help` 走 stdout 且 rc=0** | `--help` 是**被请求的输出**，不是旁路人读视图；`cmd --help > f.txt` / `\| less` 必须拿得到 | Python CLI：✅（`日志.py` / `strategy` 均实测 stdout 非空、stderr 0 字节、rc=0） |
| H2 | **子命令级 `--help` 有自己的作用域** | 修前 `日志.py --help` / `list --help` / `tail --help` **三者逐字节相同**（都是整份模块 docstring）；`strategy backtest --help` 更直接 **rc=2「未知参数 --help」** | ✅ 两者都改成"该子命令的用法块 + 它实际认的旗标表"，且**从单一来源机械抽取**（`日志.py` 从 `KNOWN[sub]`、`strategy` 从 `USAGE`）⇒ 帮助不可能说过解析器不认的旗标 |
| H3 | **值域/格式错 ⇒ rc=2 `bad_args`**（rc=3 只留内部错） | 修前 `日志.py list --days abc` ⇒ **rc=3** + Python traceback ⇒ 自动化分不清"我参数敲错"与"工具坏了" | ✅ `日志.py` 全部数值旗标走 `_num_opt()`：改前 7 个旗标各写一遍 `int(...)`，现在**值域说明与报错共用一份**（`_VALUE_DOMAIN`），报错带合法范围 |

**实测（2026-10-26，可复跑）**：

```
%PY% scripts\v2\日志.py --help              | wc -c   ⇒ 2871 B（stdout；stderr 0 B）   rc=0
%PY% scripts\v2\日志.py list --help         | wc -c   ⇒  765 B  ← 与根帮助**不同**（sha256 不同）
%PY% scripts\v2\日志.py list --days abc                     ⇒ rc=2「--days 必须是整数（得到 'abc'；整数 ≥1…）」
cd apps && %PY% -m strategy backtest --help | wc -c  ⇒ 2869 B（stdout；stderr 0 B）  rc=0
cd apps && %PY% -m strategy bogus --help                     ⇒ rc=0 + 「未知子命令 bogus … 全局用法：python -m strategy --help」
```

**⚠️ 已知冲突（未自行拍板，登记在此）**：`md_tools`（Rust）一侧的 `--help` 走 **stderr**，
而 §1.1 把「人读视图 → stderr」**写死并用「契约兼容性」域 A5（`md_tools help` 的 stdout 必须为空）强制**。
⇒ 缺陷单 `20261023-05` 的 A 项（要求 md_tools 的 `--help` 去 stdout）与 A5 **直接冲突**：
改实现必红 A5，改 A5 就是**改契约**。本轮的处置：

1. **只把 H1/H2/H3 落到 Python 侧**（`日志.py` / `strategy`），md_tools 行为**一行未动**；
2. 冲突写进本节 + 缺陷单不得因"部分达成"关单（该单在 Rust 侧仍 open）；
3. 要动 md_tools 的流路由，必须**同时**改 §1.1 与 A5 并拿到老板表态 —— 属**放宽/改契约**，不是实现细节。

## 7. 统一入口 `adata`（2026-10-20 CLI 升级轮批 A）

### 7.0 🔴 `help` 自洽 fail-closed（2026-10-26，DEF-20261026-22）

**事故**：`STABILITIES` 少一档「实验」（注册表里有 3 条 `stability="实验"`）⇒
`%PY% scripts\v2\adata.py help` **rc=1 崩了 3 天**（栈顶 `adata.py:113`
`REG.STABILITIES.index(...)` → `ValueError: tuple.index(x): x not in tuple`），
`help --json` 同崩；而 `help qc`（走过滤分支）rc=0、头行写「共 162 条（99/54/6）」= **159，静默少 3 条**。
**为什么没人发现**：CLI体检只探每个脚本自己的 `--help`、契约兼容性只探 md_tools
⇒ **没有任何判据执行过 `adata help`**（自指式假绿）。

**现行契约（两条硬约束，都是 fail-closed）**：

1. **注册表导入期校验**：`CLI注册表.py` 在 import 时校验每条命令的 `stability ∈ STABILITIES`
   与 `(域, 动词)` 唯一，违规**直接抛错**（不是等某条代码路径撞上它）——
   注册表是声明，声明坏了要在第一次被读时炸。
2. **`adata help` 条数自洽**：`n == 分档求和 == 域求和 == len(COMMANDS)`，
   任一处不等 ⇒ 人读路径与 `--json`（`ok:false` + `data.consistency=[…]`）**都 rc=1 并点名差在哪**。
   分档汇总行**从 `STABILITIES` 派生**，不许再硬编码档名（事故里"元组少一档 + 头行写死三档"互相掩盖）。

**判据**：门禁「CLI 统一入口」域 = `%PY% scripts\v2\adata.py help` 必须 rc=0（它自己判自洽）；
负例自证 8/8 → `工作区\缺陷单清理_20261026\gov-gate\_DEF22_负例自证.py`
（删掉「实验」档 ⇒ rc=1 且点名 `stability='实验'`；条目 stability 越界 ⇒ rc=1 且点名违规条目）。

**口径提醒**：`实验` 是**如实展示**的一档（远端实盘 / 远端部署 / 实盘数据面），不是"稳定"的同义词；
`adata help` 默认隐藏的仍只有 `一次性`。

**问题**：Python 侧 129 个独立脚本 + Rust 侧 12 个子命令，此前只能靠"记住路径 / 翻目录"找命令，
没有任何一处能回答「系统一共有哪些命令、哪些会改数据、哪些是一次性的」。

**做法**：`scripts\v2\CLI注册表.py` = **命令面唯一真相**；`scripts\v2\adata.py` = **薄壳**（查表 →
拼真实命令 → 原样执行、退出码透传）。**不解析、不改写目标参数**，输出字节与直调一致（实测 `cmp` 全等）。

```powershell
%PY% scripts\v2\adata.py help                 # 按域列命令（默认隐藏一次性；--all 全看）
%PY% scripts\v2\adata.py help qc --json       # 机器枚举（envelope schema=1，与 md_tools help --json 同构）
%PY% scripts\v2\adata.py which land 加密日更    # 打印可直接复制的真实命令
%PY% scripts\v2\adata.py md status --json     # 分派到 md_tools status（rc 原样透传）
%PY% scripts\v2\adata.py 复盘                 # 全域唯一时可省域；多域重名会要求写域（歧义不猜）
```

**域**：`data`（12）· `land`（37 落地）· `qc`（77 质检）· `meta`（2）· `contract`（2 策略契约）·
`md`（12 md_tools 子命令）· `app`（**3**，2026-10-21 批 D 接入：`live` / `strategy` / `sim_train`，
`kind="py-m"` ⇒ 真实命令是 `python -m apps.<名>`，cwd 固定仓根）。
**注册表只存政策**：路由 + `stability`（稳定 / 工作台 / 一次性）+ `writes`（会写数据层）+ `machine`
（必须有 `--json` envelope）+ `doc`。**不存旗标清单** —— 旗标由各脚本自己声明、由「CLI 契约」域实测，
抄两份只会制造第二套真相。
⚠️ `_APPS` 三条的 `writes` 一律 **False**，口径严格照字段定义（"会写 lake / 原始层"）：`live` 写
`apps\live\data\live.duckdb`（实盘台账，不是 lake）、`strategy` 写工作区回测产物、`sim_train` 写自己的
会话数据 —— 三者都不碰数据层；apps 侧真正会写 lake 的能力在 md_tools 侧（`strategy pool refresh` 等）。

**判据**：门禁「CLI 注册表」域（`CLI体检.py --registry-only`，实测 ~0.2s）判 **F11 双向一致**：
有脚本没登记（`adata help` 看不到）红 / 登记了不存在的（死条目）红 / md_tools 子命令与注册表一一对应。
新增脚本忘了登记 ⇒ 当场红，不会静默漏。

**稳定性分层口径**：`一次性` = 看完即弃的对拍/金标生成器 + 已退役（**手工清单，当前 6 条**）；
`稳定` = 被 `门禁.py` / `日更机械.py` / `run_all.py` / `*.ps1` 引用，或 `STABLE_EXTRA` 名单（含 `adata` 自身）；
`工作台` = 其余。`adata help` 默认只展示稳定 + 工作台。

⚠️ **边界**：`adata` **不替代** `日更机械.py`（日更编排仍是编排器的活儿），也不做参数翻译/默认值注入
（那会变成"第二套实现"）。`--dry-run` / `--json` 一律由目标命令自己解释。

### 6.2 历史基线（2026-10-01 / 10-02 复测，逐字保留）

| 要求 | 历史达标记录 |
|:--|:--|
| `-h/--help` 可发现(rc=0) | 【历史】**37/37 Python 脚本**（2026-10-02 复测）;原 2 例例外（`质检\池库体检.py`/`质检\新池脚手架.py` 能打用法但 rc=2 —— `except SystemExit: return 2` 把 argparse 的 `--help` 退出 0 一起吞了）**已修**（按 `e.code` 区分 --help 与真用法错误）;md_tools 支持子命令级(`build-biz --help`);`strategy pool <子命令> --help`;`sim_train --help` 与 `<命令> --help` |
| 未知参数 fail fast(rc=2) | 【历史】**37/37 Python 脚本**(审计 33 个 + 后续新增 4 个实测 `--bogus-flag`→rc=2);md_tools / sim_train / strategy backtest 原生达标;`strategy pool` 子命令已补旗标白名单(此前**静默忽略**) |
| 取值旗标缺值 → `bad_args` | `_cli.guard` 统一拦截(此前 `sys.argv.index(x)+1` 会 IndexError → 内部错误 3) |
| envelope `message` 不带分类前缀 | md_tools 已对齐(此前 `build-ind/query-ind` 的 message 带 `bad_args: `) |

- **Python 脚本接法**:`scripts\v2\_cli.py` 提供 `guard_argv(known, usage, value_flags, command, allow_positional)`;
  脚本里写 `_KNOWN_FLAGS` 白名单常量 + 入口一行调用(参考 `质检\财务质检.py`=无参脚本、
  `落地\复权因子落地.py`=带取值旗标)。**不接守卫的新脚本视为违反本节**（2026-10-20 起由门禁「CLI 契约」域机械判）。
- **编码兜底(必查)**:Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码,打印 `✓/✗/⚠`
  会 `UnicodeEncodeError` → **rc=1 且 envelope 丢失**(日更 ②⑤⑩ 曾全线中招)。`_cli.py` 导入即
  `reconfigure(encoding="utf-8", errors="replace")`;接守卫即同时解决。
  Agent 驱动兜底:`$env:PYTHONIOENCODING='utf-8'`（这条**任何时候都建议加**，与脚本自身是否兜底无关）。
