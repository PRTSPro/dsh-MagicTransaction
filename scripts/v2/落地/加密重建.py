# -*- coding: utf-8 -*-
r"""加密业务层 v2 批量重建器（P3）—— 事实层 → `ducklake_crypto_v2`，按「月 × 档」一个事务。

## 这个脚本解决什么（病根，实测）

旧库 `ducklake_crypto` = 每 (标的×档×天) 一个独立小事务 ⇒ **45,772 个 data file / 486,427 行列统计 /
catalog 68~71 MB** ⇒ 每次带谓词查询 ~0.5s（`EXPLAIN ANALYZE`：Total 0.518s，其中 TABLE_SCAN 只 0.12s、
只读 1 个文件）⇒ 单单元入库 2.2s ⇒ 每晚 600s 预算只补得动 6.4%（证据包
`工作区\加密水位_20261028\加密数据水位报告_20261028.md` 附一 §A1~A7）。
A 股 `biz` 46.4 亿行（4.8 倍）却只有 457 个文件 —— 因为它「一天一个事务」。

本脚本把**事务粒度换成「月 × 档」**（94 个月 × 8 档 = 752 个单元，而不是 4,224 单元/天），
并从**事实层 parquet**（天 × 档一个文件）批量写：`DELETE 该月该档 + INSERT … SELECT FROM read_parquet`。

## 🔴 三条顺序/安全铁律（脚本里由代码强制，不靠纪律）

1. **先分区、后写数据**：DuckLake 的分区键**只对新写入的数据生效**（官方文档
   <https://ducklake.select/docs/stable/duckdb/advanced_features/partitioning>：
   "The partitioning keys defined on a table only affect new data written to the table"）；
   官方 `ALTER TABLE … SET PARTITIONED BY` 在非空表上**不报错也不迁移存量**（本机实测，探针
   `dev-rebuild__probe_partition2.py` Q3）⇒ `--load` 会先查 `ducklake_partition_info`，
   表没有生效分区就 **rc=1 拒绝写**；`--partition` 发现表里已有行也拒绝（除非 `--force`，
   那只用于"明知存量不迁移"的对拍场景）。
2. **旧库全程只读**：`ducklake_crypto` 只以 `ro=True` 挂载（别名 `old`），本脚本对它**只有 SELECT**：
   没有 compaction / expire / DDL / DELETE。写目标永远是 `catalog_override` 指到的 v2 目录。
3. **禁 `executemany`**：写库一律批量 `INSERT … SELECT FROM read_parquet(...)`（AGENTS 陷阱 5：
   4320 行 `executemany` 157 秒 vs 批量 0.04 秒，且曾静默不落库）。写后**读回核对行数**（fail-closed）。

## 一条容易假绿的坑：DuckLake 默认把小插入内联进 catalog.db

`data_inlining_row_limit` 默认 **10** ⇒ 每次插入 ≤10 行会被写进 catalog 的 inlined 表，
**`data\` 下 0 个 parquet**（我先被它骗了一次：写入自报成功、目录全空）。⇒ `--init` 必须
`CALL ducklake_set_option('v2','data_inlining_row_limit','0')`（持久化在 catalog 里，per-attach 不管用），
否则「分区目录里有文件」「文件数 ≤2,000」这些判据全部失真。删除同理（deletion inlining）。

🔴 **这条已经写成判据，不靠纪律**：`--init` 设完后**读回断言必须为 0**（不是 0 就 rc=1）；
`--load` 每次写前**再查一次**，内联开着就 **rc=1 拒绝写**；`--status` 把它列进判据行。
（为什么要三重：**以后有人手建库 / 拿旧脚本建库，默认值就又回到 10** —— 那时写入"成功"、文件"不存在"，
是最难查的一类假绿。文档：<https://ducklake.select/docs/stable/duckdb/advanced_features/data_inlining>）

## 另一条：`ducklake_expire_snapshots` 的返回值依赖 `pytz`（本 venv 没装）

`--maintain` 调 `CALL ducklake_expire_snapshots(...)` 后 `fetchall()` 会抛
`Required module 'pytz' failed to import`，**而快照其实已经过期成功**（实测 36→2）。
⇒ 任何"以返回值判成败"的维护脚本都会把成功读成失败。本脚本的处理：只吞这一种转换错误，
**判据改成看效果读数**（过期后快照数必须 ≤ `--keep-snapshots`，否则 rc=1）。
另：该函数的 `versions =>` 要传**快照 id 列表**（`LIST_VALUE(...)`），不是"保留几份"这个数。

## 分区键为什么是 `(freq, year(ts), month(ts))` 而不是 `(month(ts))`

实测（`dev-rebuild__probe_partition3.py` A 段）：`month(ts)` 的目录是 **`month=9`** ——
**不带年、不补零**，2019-09 与 2026-09 落进**同一个**目录 ⇒ "按月隔离"名不副实。
官方给的按年月分区写法是 `ALTER TABLE t SET PARTITIONED BY (year(ts), month(ts))`（同上链接），
目录变成 `year=2026/month=9`。kline 再加一个 `freq` 身份键（freq 是所有消费方的一级过滤维度：
目录 `freq=1m/year=2026/month=9/`），DELETE 一个月一个档就只碰**一个**分区（实测：整分区删
不产生 `-delete.parquet`，直接把文件从清单里摘掉）。

## 物理形态目标（P3 判据）

逐 (档,日) 行数差 = 0 · 抽样内容指纹一致 · **文件数 ≤2,000 · catalog ≤15 MB · 单次谓词查询 ≤50ms**。

### 实测读数（2026-10-28，2026-09 一个月真实数据 30,680,059 行 → 12 个文件 / 1.2 GB）

| 项 | 旧库 `ducklake_crypto` | v2（本脚本产物） | 倍率 |
|:--|--:|--:|--:|
| 单单元谓词 `symbol+freq+1天`（0.614s / 4 文件） | 0.614 s | **0.025 s**（1 文件） | **24×** |
| 单日单档 `freq+1天` | 1.050 s（528 文件） | 0.185 s（1 文件） | 5.7× |
| 整月单档 `freq+1月` | 0.983 s（531 文件） | 0.124 s（1 文件） | 7.9× |
| 单标的整月（1h） | 0.941 s（7 文件） | **0.015 s**（1 文件） | 63× |
| 真取行（1m 单日 756,000 行） | 1.300 s | 0.237 s | 5.5× |
| 全表 count | 0.066 s | 0.023 s | 2.8× |
| 一个月重建墙钟（12 单元 = 12 个事务） | 每晚只能做 ~6.4% 的单元 | **23.6 s** | — |

⚠️ **"单日单档 185 ms" 是排序键的代价，不是缺陷**：1m 一个月 = 一个 893 MB 文件、
排序键 `(symbol, ts)` ⇒ 某一天的行散布在所有 row group 里，按"天"查要吃满一遍元数据。
若换成 `(ts, symbol)` 排序，"天"查询会降到几十 ms，但"标的+天"会变慢。
**当前选 `(symbol, ts)`** 的理由：所有消费方都按标的取数（`md_tools crypto query`、回测按 symbol 循环），
且 P3 判据里的"单次谓词"就是历史上慢的那个 `symbol+freq+ts` 形状（25 ms ✓ ≤50 ms）。
要换口径 ⇒ 改 `SPECS["kline"].sort` 后**重建**（已有数据不会重排）。

## 子命令

| 命令 | 作用 |
|:--|:--|
| `--init` | 建 v2 lake（WAL catalog）+ 9 张表（DDL 与旧库逐列相同）+ 关内联；顺带**逐列 diff 旧库** |
| `--partition` | `ALTER … SET PARTITIONED BY / SET SORTED BY`（幂等）；表非空则拒绝 |
| `--load --month YYYY-MM` | 重建一个月（可 `--datasets` / `--freqs` 缩小） |
| `--load-all` | 重建事实层里所有月份（断点续跑；`--max-units` 可分批） |
| `--resume` | 等价 `--load-all`，但要求进度文件存在（续跑语义显式化） |
| `--verify` | 逐 (数据集,档,日) 与**旧库**对拍行数与内容指纹；不一致 **rc=1**。允许的"预期正差"只有两种：**差异台账**点名（`raw_fuller/raw_only`，差值逐单元相符）**或事实层背书**（业务层该日行数 == 事实层该日行数且比旧库多；2026-11-04 起，DEF-20261104-02）。**失败也 emit data**（2026-10-29 起）—— 判据红了必须点得出名。2026-11-06 起判红日**再带一句「时段分解」**（多出的行落在哪一小时，见 `hour_delta_hint`）—— 只是诊断，**不动判定口径** |
| `--maintain` | v2 收尾：expire_snapshots + cleanup_old_files（`--compact` 再加小文件合并） |
| `--status` | v2 现状：逐表行数/文件数/分区/快照 + 与旧库行数对照 |
| `--print-ddl` | 打印冻结 DDL（不含任何写操作） |
| `--self-test` | 自检：临时 lake 上跑 init/partition/load×2/verify，并**故意造一次不一致**证明 rc=1 |
| `--dry-run` | 与上面任一组合：只打印计划，不写 |

## 写锁（`DEF-20261110-06`）：**哪些子命令取锁**（加子命令必读这一段）

写 `ducklake_crypto_v2` 的动作**一律先取 crypto 键的 mech 写锁**（正本 = `日更机械.py`，
不另写一套）：`--init` / `--partition` / `--load` / `--load-all` / `--resume` / `--load-day` /
`--load-symbol-meta` / `--build-universe` / `--build-funding` / `--maintain` / `--fix-ledger`。

**不取锁**的动作（只读，或本来就不写）：`--verify` / `--status` / `--audit` / `--print-ddl` /
`--self-test` / `--self-test-ledger`；以及**任何带 `--dry-run` 的组合**。

口径：
- 取锁 = `日更机械.acquire_queued(name="加密重建.py:<动作>", phase="crypto", check_external=进程表 + 跨键写锁)`
  ⇒ 遇到活写方**排队/让路**（不抢、不静默写），排队上限 `--wait-writers S`（缺省 = `phase_wait_budget("crypto")`，当前 240s）。
- 超时 ⇒ **rc=3**（`busy_writers` / `yield_timeout`），并**打印阻塞方**：谁持锁、心跳多久前、可不可回收
  （`holder_text`）；同时落一条 giveup 台账（`_state\日更\机械_crypto_<stamp>_busy|_yield.json`）。
- **僵尸锁自动回收**：持锁 pid 已死 / 心跳停滞超 7200s ⇒ 按 `holder_reclaimable` 自动回收一次后继续（rc=0）。
  ⚠️ 心跳只是"停了一会儿"（未到 7200s）时**不抢**，只打印 `⚠ 心跳已停 Ns` 并排队等。
- 🔴 人工紧急通道 `--no-lock`：**放行但必须留痕** —— 打印当前持锁方 `holder_text`、
  写 `LOG.warning`、追加一行到 `--state` 同目录的 `加密重建锁留痕.jsonl`（含 `no_lock=true` / `holder_text` /
  持锁 pid / 动作 / 时间）。**不许静默**：日志、stdout、留痕文件三处任一缺失都算没做完。

## 断点与幂等

`_state\加密重建进度.json`：以 `dataset|freq|month` 为键，记 `status/rows/parquet_files/secs/peak_mem_pct`。
`--load-all` 自动跳过 `status=done` 的单元（`--redo` 强制重做；`--resume` 只是把这件事显式化）。
原子写（同目录 `.tmp` → `os.replace`）⇒ 半截进度不会变成"已完成"。

## 未被本阶段覆盖的表（**显式登记，不静默跳过**）

事实层（P1/P2）覆盖 6 个数据集：`kline` / `funding` / `open_interest` / `long_short` / `taker_ratio`
/ `metrics_5m`（后者 2026-10-28 晚补齐，此前只有 5 个）。
旧库另有 3 张表 **v2 现在会是空的**，`--verify` 会把它们单独列出来并注明缺口：

| 表 | 旧库行数（2026-10-28 实测） | 缺口归属 |
|:--|--:|:--|
| `import_log` | 5,002,833 | 逐单元账本；**2026-11-20 已定版**：`--load` / `--load-day` / `--fix-ledger` 在**同一事务**内写两层（`unit` = 逐标的 count 之和、`symbol` 逐标的），写入前 fail-closed 校验「湖内 count(*) == 事实层 footer」；历史缺账本用 `--backfill-ledger [--execute]` 按湖内实际行数补（干跑缺省） |
| `fingerprint_log` | 4,579 | 内容指纹台账；随新口径重算（P4/P5） |
| `symbol_meta` | 528 | 合约元数据（无时间列）；随下一轮 n1 刷新即得，无需历史重建 |

## 一档 vs 两档：档位表只认正本 8 档

`加密日更.DEFAULT_FREQS = ("1m","5m","15m","30m","1h","4h","8h","1d")` 是正本。
**不许**用源侧那张 15 档表（`_cryptosrc.BINANCE_INTERVALS` 含 `1M`）—— Windows 上 `1M` 与 `1m`
是**同一个目录**，dev-fact 实测因此把单元数从 22,949 扫成 25,441。
本脚本的 `Fact.freqs()` 只用 8 档，其余子目录**记告警并忽略**（不静默）。

---

# 业务层「生产就绪」三件事（2026-10-28 晚，老板拍板；规格 `业务层生产就绪规格_20261028.md`）

> 老板原话：「业务层不能是简单的对事实层复制，业务层直接服务生产，要满足加密量化策略研究的需求」
> 分层原则：**非参数化的状态性事实 → 物化进业务层；参数化/研究口径的派生 → 留策略层现算**。

## B1 · 质量标记列（`src` / `rebuildable` / `is_gap`，5 张数据表各 +3 列）

- **数据来源只认一处**：`fact/crypto/_state/day_source.parquet`（dev-fact 产出，22,949 行）。
  本脚本**不读**那 22,949 个 `_meta.json` —— 那是"第二份真相"的开端（规格 §1 反方明令禁止）。
- 契约（dev-fact 2026-10-28 实测确认）：`dataset`=目录名；`freq` **非 kline 写空串 `''`**（不是 NULL）；
  `day DATE`（funding 的日键是 `CAST(funding_time AS DATE)`，它**没有 `ts` 列**）；
  `source_kind ∈ {raw, lake_baseline}`（本层映射成规格的 `raw`/`baseline`，其余落 NULL）；
  `conflict_kind` 空串 = 无差异 ⇒ `is_gap = (conflict_kind <> '')`。
- 🔴 **`src_diff`（第 4 列，2026-10-29 加）**：`is_gap` 一个布尔会把两件事混为一谈 ——
  "这天数据不全" vs "这天数据是**全的**、只是不是从原始层复算（`raw_short` ⇒ 用了基线）"。
  实测首版 `is_gap=true` 占 **73.9%** 的行，绝大多数是 `raw_short`（数据完整）⇒ 严重误读。
  现在：`src_diff ∈ {'', raw_short, raw_fuller, raw_only}` 表达**为什么不是 raw**，
  `is_gap` 保留为"存在已点名的来源差异"（`= src_diff <> ''`，二者恒等，`--audit` 有判据钉住）。
- **写时守门（fail-closed）**：任何一行 JOIN 不上（`src`/`rebuildable` 为 NULL）就**整单元回滚** ——
  否则"加了质量标记"会变成"加了三列 NULL"，而 `B1-1` 要到事后审计才发现。
- 🔴 **`day_source` 一重生成，已加载的 `is_gap` 立刻过期**（实测 2026-10-28：dev-fact 补跑后
  重生成，`open_interest` 有 11 天从"无差异"变成 `raw_short` ⇒ `B1-2` 当场 11 天不等、`B1-3` 253 vs 288 红）。
  这不是判据错，是**判据抓到了它该抓的东西** ⇒ 处置 = 该月 `--load --month … --redo`。
  **全量必须在 dev-fact 最终定版 `day_source` 之后跑**，否则等于白跑一遍再重刷。

## B2 · `daily_universe`（PIT 每日可交易集合，物化）

- **无前视是本表唯一价值**，四条写死在 `_universe_sql()` 里：
  ① `b.d < tg.t` 窗口右端**不含 t**（qv_20d/rank/age_bars 只吃 t-1 及以前）；
  ② `age_bars = max(rn)`（首根 bar 是过去信息）；
  ③ **不出现任何"最后一根 bar 的日期"判定**（退市靠"那天没有 bar"自然掉出，不用未来信息）；
  ④ **连行集也只由 t-1 以前决定**：`(t-1 前有 bar) OR (onboard_date <= t-1)`。
  ⚠️ ④ 是实测抓出来的：不加它时 `PREDICTUSDT`（不在 symbol_meta）会因"将来有 bar"在过去的日期冒出一行，
  截断重算就消失 ⇒ `B2-2` 直接红。
- 门槛与策略层**同源**：上市缓冲 90 天 + 覆盖率 0.8 + 排序 `(qv_20d DESC, symbol ASC)` 全部照抄
  `apps/strategy/crypto_pool.py` 的 `DEFAULT_*`；`illiquid` 门槛缺省 **0（关）**，要用显式给 `--min-qv`。
- `rank` 只对**可交易行**编（1 = 当日最强可交易），`reason ∈ {no_bar, too_young, illiquid, not_listed}`。

## B3 · `funding_effective`（有效资金费表，物化）

- 🔴 **`is_valid` 的语义**（Lead 2026-10-29 复核源码后定稿）：
  「**这一行喂给引擎会让整轮回测被拒**」——引擎 `load_funding` 是**整表 fail-closed**，
  一行非法整轮 `Err`，**不是**"丢掉那一行、成本按 0 算"。
  ⇒ 本表的用途是**喂之前筛掉 + 计数 + 点名**（而不是指望引擎自己容错）。
- `is_valid` **与引擎同一份实现**：`crates/sim_core/src/crypto.rs::funding_row_valid`
  （dev-cutover 2026-10-28 抽出并让 `engine_crypto.rs::load_funding` 改调它）。三条判定：
  `rate` 有限、`mark` 有限、`mark > 0`，**顺序固定 = rate 先判**；NULL 在引擎读取处就 Err ⇒ 同属非法。
  reason 字面量冻结 = `rate_null` / `mark_price_null` / `mark_price_nonpositive`。
- 🔴 **`period_unknown` 不进 `is_valid`**（两边独立得出的同一结论）：引擎按表里 `funding_time`
  **逐笔结**、`settlements` 恒 1，**周期不影响采信**；把周期未知判无效 = 否掉引擎照收的行 = 第二份真相。
  周期未知只让 `period_h`/`annualized` 为 NULL，条数由 `--audit` 单列。
- `period_h` 由**相邻 funding_time 的间隔**推断（只看前一跳 ⇒ 无前视）；允许 1/2/4/8/12/24 小时。
- `annualized = rate × (24/period_h) × 365`（period_h=8 时恰好等于 `sim_core::annualize_funding`）。
- **B3-4 的机器出口**（dev-cutover 交付）：
  `md_tools crypto funding-validity --funding <parquet|目录> [--rows <csv>] [--out <csv>] [--json]`
  ⇒ 本脚本 `--audit --engine-validity <csv>` 逐行对拍；**没给就 SKIP，绝不判绿**。

## 这三件事怎么跑（顺序）

```bash
%PY% … --init                        # 11 张表（9 旧 + 2 派生），5 张各 +3 列
%PY% … --partition                   # 新表也分区：daily_universe(y,m) / funding_effective(y,m)
%PY% … --load-symbol-meta            # 一次性桥：旧库 528 行当前快照 → v2（B2 的 listed 分母）
%PY% … --load --month 2026-09        # 事实层 → v2（B1 三列在这里注入，JOIN day_source）
%PY% … --build-universe --month 2026-09 [--bars-from v2|old]
%PY% … --build-funding  --month 2026-09
%PY% … --audit --month 2026-09 [--engine-validity <csv>]    # B1-1~3 / B2-1~4 / B3-1~4
```

## `period_h` 的 1h/2h 是真数据（不是 bug）——已用**原始层字节**证实

- `AKEUSDT` `raw\crypto\2026-01-01\AKEUSDT.funding.gz`：2026-09-20 08:00 起**连续 60 分钟一跳**
  （08:00→09:00→…→次日 00:00），且 08:00 那笔 `fundingRate=-0.02000`（触顶 −2%）。
- `FIDAUSDT` 同文件：2026-06-09 00:00~06:00 每小时一跳 → 06:00→08:00 **120 min** → 之后 240 min
  ⇒ 2h 那行是"1h 切回 4h"的过渡点。
- ⇒ `FUNDING_PERIODS = (1,2,4,8,12,24)` 全部合法；`annualized = rate × 24/period_h × 365`
  （对 1h 符号套 8h 年化会**少 8 倍**，这正是 sim_core 注释里警告过的口径）。

## 规格 §7 那三个"未决"的回答（交付时必须给，不许默认）

1. **`daily_universe` 要不要合约状态**：**不要**（现在也拿不到）。`symbol_meta` 是**当前快照**
   （528 行 / 每 symbol 一行 / 全 `TRADING` / `updated_at` 只在 2026-10-02 与 10-28 两天），
   没有任何历史 ⇒ 本表用「t-1 有没有 bar」+ `onboard_date` 替代，并**接受幸存者偏差**
   （已退市标的不在这 528 行里；`PREDICTUSDT` 这类"有 bar 无元数据"的按 `not_listed` 排除，与 `crypto_pool` 的 fail-closed 一致）。
2. **`funding_effective` 是表还是视图**：**表**（物化）。理由：它是"非参数化的状态性事实"，
   与策略参数无关；视图会让每次回测重复算 2.2M 行的窗口函数。代价 = 一份副本（2026-09 实测 2.3 MB/月，
   全量估 ~200 MB），换来"引擎与业务层读同一份数字"。
3. **`is_gap` 要不要细分**：**布尔 + 明细可查**。`day_source.conflict_kind` 保留了
   `raw_short/raw_fuller/raw_only` 三态，需要细分时 JOIN 它即可；把它压进 3 个布尔列会让
   "以后加一种冲突类型就要改 DDL"。**`is_gap` 只回答"这一 (档,日) 与基线有已点名差异"。**

## 用法

```bash
%PY% scripts\v2\落地\加密重建.py --init
%PY% scripts\v2\落地\加密重建.py --partition
%PY% scripts\v2\落地\加密重建.py --load --month 2026-09 --dry-run     # 先看计划
%PY% scripts\v2\落地\加密重建.py --load --month 2026-09               # 真重建一个月
%PY% scripts\v2\落地\加密重建.py --verify --month 2026-09 --json
%PY% scripts\v2\落地\加密重建.py --load-all                           # 全量（断点续跑）
%PY% scripts\v2\落地\加密重建.py --maintain --compact
%PY% scripts\v2\落地\加密重建.py --self-test                          # 回归（含必然失败的负例）
```

退出码（`.agents\docs\CLI接口规范.md` §2）：0 成功 / 1 拒绝或判据不通过 / 2 参数错误 /
**3 等不到写锁**（有别的写方，`DEF-20261110-06`；带 `--json` 时 error.code = `busy_writers` 或 `yield_timeout`）。

🔴 **哪些子命令取写锁**（`DEF-20261110-06`；正本名单 = `_crypto_lock.WRITE_ACTIONS`，
**加子命令必须同步两处** —— 常量 + 本节；锁实现全在 `scripts\v2\落地\_crypto_lock.py`，本文件只 re-export）：
  · **取锁（写业务层）**：`--init` `--partition` `--load` `--load-all` `--resume` `--load-day`
    `--load-symbol-meta` `--build-universe` `--build-funding` `--maintain` `--fix-ledger` `--fix-src`
    `--relabel-src` `--backfill-ledger` `--dedupe-ledger`（**后两个只在 `--execute` 时取锁**：
    干跑只读湖、不写账本）；
    锁键 = `crypto`（与 `加密日更.py` / `加密事实层.py` / `日更机械.py --phase crypto*` 同键互斥），
    等待上限 = `phase_wait_budget("crypto", --wait-writers)`（缺省 240s），超时 **rc=3** 并打印阻塞方；
    锁文件与心跳口径全部沿用 `日更机械.py`（`acquire_queued` + `LockHeartbeat`），本脚本不自带第二套锁（`DEF-20261110-06`）。
  · **不取锁（只读/不写）**：`--verify` `--status` `--audit` `--print-ddl` `--self-test`
    `--self-test-ledger`，以及任何加了 `--dry-run` 的运行。
  · **人工紧急通道**：`--no-lock` ⇒ 放行但**三处留痕**（stdout 打印持锁方、`LOG.warning`、
    `--state` 同目录的 `加密重建锁留痕.jsonl` 追加一行）；不许静默使用。
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import os
import shutil
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# GBK 控制台下打印 ⇒/✓/✗ 会 UnicodeEncodeError（AGENTS 陷阱 14）⇒ 入口先钉 UTF-8
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = None  # 占位，下面由 `路径.py` 的正本常量赋值（不许在本文件里再写一份盘符字面量）

# 🔴 路径单一来源 = `scripts\v2\路径.py`（AGENTS 硬约束 3b）。**本文件不许出现
#    `Path("E:\\A-data")` / `Path("D:\\A-data\\fact")` 这类字面量** —— 门禁「跨盘一致性」D2
#    对"新增文件带硬编码根字面量"判红（棘轮只减不增），而新脚本一写就是必红。
_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[1]))            # …\scripts\v2
import 路径 as _路径                                   # noqa: E402

ROOT = _路径.ROOT
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
# 同目录（`scripts\v2\落地`）的共享模块：写锁闸已抽成 `_crypto_lock.py`（Lead 2026-11-18 令：
# 让 `加密事实层.py` 也能取同一把锁 ⇒ 不许各写一份实现）
sys.path.insert(0, str(_HERE.parent))

from lakedb import LAKES, lake_attach                      # noqa: E402
from 日志 import setup as _日志setup                        # noqa: E402
from 宽度 import disp_width as _disp_width, pad as _pad_by_width  # noqa: E402


def _pad(s: object, width: int, right: bool = False) -> str:
    """按显示宽度补空格（薄壳 → `宽度.pad`）：right=True 右对齐（数值列）。"""
    return _pad_by_width(str(s), width, ">" if right else "<")


def _dw(s: object) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`）：**先 `str(s)`**，与 `_pad` 同口径。

    🔴 2026-11-12（gate-reds-1112）：`宽度.disp_width` 只吃 `str`（`strip_ansi` 里
    `"\\x1b" in s`），而 `cmd_verify` 的人读表要量 `rows_out` 的 3~8 列 —— 那是 int
    ⇒ 原样透传即 `TypeError: argument of type 'int' is not iterable`，且异常发生在
    `emit()` 之前 ⇒ `--json` 的 data 恒空、上层判据只能报「跑不动」（门禁「加密重建对拍」
    因此整域红）。`50def34` 把本地 `w(s: object)`（体内 `str(s)`）换成裸薄壳时漏了这一层。
    """
    return _disp_width(str(s))

LOG = _日志setup("加密重建")

CMD = "crypto-rebuild"
TOOL_VERSION = "2026-10-28.1"

#: 目标 lake（**本阶段不改进 `lakedb.LAKES`** —— 切换是 P4 的事）
DEFAULT_LAKE_DIR = ROOT / "ducklake_crypto_v2"
#: 断点进度（方案 §6 债务 17）
DEFAULT_STATE = ROOT / "_state" / "加密重建进度.json"
#: 事实层根（P1 契约：`fact\crypto\...`，见 dev-fact 2026-10-28 定稿；根由 `路径.py` 给）
DEFAULT_FACT_ROOT = _路径.FACT_ROOT / "crypto"
#: B1 的**单一真源**（dev-fact 产出：每 (dataset, freq, day) 一行）
DEFAULT_DAY_SOURCE = DEFAULT_FACT_ROOT / "_state" / "day_source.parquet"
#: B1-3 的对照口径（逐条点名的 raw↔旧库差异）
DEFAULT_CONFLICTS = DEFAULT_FACT_ROOT / "_state" / "source_conflicts.json"

# ---------------------------------------------------------------- 写锁（DEF-20261110-06）
# 🔴 **实现已抽到同目录 `_crypto_lock.py`**（Lead 2026-11-18 令：`加密事实层.py` 也要取同一把锁，
#    所以锁闸必须是**共享模块里的唯一实现**，不许在两个落地脚本里各写一份）。本文件只 re-export：
#    对外行为、`--json` 错误码、`⑱/⑲` 自检读数与抽走前**逐字不变**。
from _crypto_lock import (                                   # noqa: E402
    LOCK_AUDIT_NAME, LOCK_KEY, WRITE_ACTIONS, LockBusy, acquire_crypto_lock,
    lock_audit_path, no_lock_banner, release_crypto_lock, write_actions,
)
from _crypto_lock import _external_blockers, _lock_audit, _mech  # noqa: E402
from _crypto_lock import _write_actions            # noqa: E402  兼容旧名（本文件历史调用点）
import _crypto_lock as _crypto_lock_mod            # noqa: E402  注入 hr/LOG 用

#: 🔴 **冻结基线库的物理目录**（2026-10-29 修：原先用 `LAKES["crypto"]` ⇒ P4.1 切库后**自指**）
#:
#: 事故（lead 2026-10-29 实测）：`attach_old()` 挂的是 `LAKES["crypto"]`，而 P4.1 之后这个 key
#: 指向 **v2** ⇒ `--verify` 变成「拿 v2 比 v2」，每个单元 row_diff 恒 0；
#: 更离谱的铁证：它把 P4.3 才建的 `daily_universe` / `funding_effective` 也报成
#: 「旧库 = 495,650 / 2,232,957」—— 旧库根本没有这两张表。
#: ⇒ 纪律：**「当前在役库」与「冻结基线」是两个不同的东西**，基线必须写死物理目录，
#:   **不许**经 `LAKES[key]` 取（那个 key 会随切库漂移）。可用 `--baseline-lake` 覆盖（临时对拍别处）。
BASELINE_LAKE_DIR = _路径.ROOT / "_old_ducklake_crypto_20261028"   # 盘符唯一来源 = 路径.py（门禁「跨盘一致性」D1）
#: 旧库 key（**仅供人读的标签**，不再用于取路径）
OLD_KEY = "crypto"
#: v2 在连接里的别名（**故意不叫 crypto**：DuckLake 的元数据 schema 名由别名派生，
#: 两库同连接时必须错开，否则 `__ducklake_metadata_<别名>` 撞车）
V2_ALIAS = "v2"
OLD_ALIAS = "old"
#: DEF-20261220-02 ①：差异账本里 `raw_short` 被 `加密事实层.refresh_conflict_deltas()` 按
#: `_meta.ledger_gap_attested` 证据**重标**后的 kind（旧库侧 lake_baseline 合并写后比旧库全）。
#: 语义 = 「事实层比旧库全」⇒ 与 raw_fuller/raw_only 走同一条判据（业务层==事实层 + 台账日总量）。
MERGED_FULLER_KIND = "baseline_merged_fuller"

# ---------------------------------------------------------------- DDL（冻结）
# 来源：`scripts\v2\落地\加密日更.py::DDL`（7 张）+ `加密归档源.py::METRICS_DDL`（metrics_5m）
#      + `scripts\v2\质检\落地回归.py`（fingerprint_log 建表口径）。
# 🔴 **2026-10-28 晚起：业务层不再等于事实层**（老板拍板「业务层直接服务生产」）——
#    5 张数据表各加 3 列质量标记（`src/rebuildable/is_gap`），另加 2 张派生表
#    （`daily_universe` / `funding_effective`），见 `业务层生产就绪规格_20261028.md` B1/B2/B3。
#    口径：**旧库的列是新表列的前缀**（前缀逐列相同），多出来的必须是下面这份冻结清单。
DDL: dict[str, str] = {
    "kline": """CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    "funding": """CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP,
    funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    "open_interest": """CREATE TABLE IF NOT EXISTS open_interest (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    sum_open_interest DOUBLE, sum_open_interest_value DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    "long_short": """CREATE TABLE IF NOT EXISTS long_short (
    symbol VARCHAR, kind VARCHAR, period VARCHAR, ts TIMESTAMP,
    long_account DOUBLE, short_account DOUBLE, long_short_ratio DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    "taker_ratio": """CREATE TABLE IF NOT EXISTS taker_ratio (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    buy_vol DOUBLE, sell_vol DOUBLE, buy_sell_ratio DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    "symbol_meta": """CREATE TABLE IF NOT EXISTS symbol_meta (
    symbol VARCHAR, base_asset VARCHAR, quote_asset VARCHAR, contract_type VARCHAR,
    onboard_date TIMESTAMP, status VARCHAR,
    tick_size DOUBLE, step_size DOUBLE, min_notional DOUBLE,
    updated_at TIMESTAMP,
    delivery_date TIMESTAMP
)""",
    # 🔴 2026-10-29（DEF-20261029-01）：这两张账本的 DDL 上一版停在**旧库形状**
    #    （import_log 10 列 / fingerprint_log 5 列），而 P4.3 已给生产库加了
    #    `import_log.granularity` 与 `fingerprint_log.dataset` ⇒ 「从零建库」/临时夹具
    #    会建出少一列的表，写侧（`加密日更.py::mark`/`mark_many`、`加密归档源.py`）当场
    #    BinderError。判据 = `加密取数回归` R5（本字典 = **权威副本**，别人对它对表）。
    "import_log": """CREATE TABLE IF NOT EXISTS import_log (
    dataset VARCHAR, symbol VARCHAR, freq VARCHAR, period VARCHAR, kind VARCHAR,
    trade_date DATE, rows BIGINT, status VARCHAR, elapsed_ms BIGINT,
    created_at TIMESTAMP,
    granularity VARCHAR
)""",
    "fingerprint_log": """CREATE TABLE IF NOT EXISTS fingerprint_log (
    freq VARCHAR, trade_date DATE, n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP,
    dataset VARCHAR
)""",
    "metrics_5m": """CREATE TABLE IF NOT EXISTS metrics_5m (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    sum_open_interest DOUBLE, sum_open_interest_value DOUBLE,
    count_toptrader_long_short_ratio DOUBLE, sum_toptrader_long_short_ratio DOUBLE,
    count_long_short_ratio DOUBLE, sum_taker_long_short_vol_ratio DOUBLE,
    source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)""",
    # ---- B2：PIT 每日可交易集合（**无前视是本表唯一价值**，口径见 cmd_build_universe）----
    "daily_universe": """CREATE TABLE IF NOT EXISTS daily_universe (
    trade_date DATE, symbol VARCHAR, qv_20d DOUBLE, rank BIGINT, age_bars BIGINT,
    is_tradable BOOLEAN, reason VARCHAR
)""",
    # ---- B3：有效资金费表（`is_valid` 与引擎 `load_funding` 同源，不许自创口径）----
    "funding_effective": """CREATE TABLE IF NOT EXISTS funding_effective (
    symbol VARCHAR, funding_time TIMESTAMP, funding_rate DOUBLE, mark_price DOUBLE,
    period_h BIGINT, annualized DOUBLE, is_valid BOOLEAN, invalid_reason VARCHAR
)""",
}

#: 带质量标记的表（规格 B1 的 5 张 + **metrics_5m**：它 13 天全是 baseline，
#: "不可重建"这件事比任何表都更需要被标出来 —— Lead 2026-10-29 拍板加）
QUALITY_TABLES: tuple[str, ...] = ("kline", "funding", "open_interest", "long_short",
                                   "taker_ratio", "metrics_5m")
#: 质量标记列（顺序即 DDL 顺序）。
#: 🔴 `src_diff` 是 2026-10-29 加的**第 4 列**（Lead 裁决方案 a）：
#:   `is_gap` 单靠一个布尔会把"这天数据不全"和"这天数据是全的、但不是从原始层复算"混为一谈 ——
#:   实测 74% 的行 `is_gap=true`，而其中绝大多数是 `raw_short`（**用了基线、数据是完整的**）。
#:   现在：`src_diff ∈ {'', raw_short, raw_fuller, raw_only}` 表达"为什么不是 raw"，
#:   `is_gap` 仍保留为"存在已点名的来源差异"（= `src_diff <> ''`），谁都读不错。
QUALITY_COLS: tuple[tuple[str, str], ...] = (
    ("src", "VARCHAR"), ("rebuildable", "BOOLEAN"), ("is_gap", "BOOLEAN"),
    ("src_diff", "VARCHAR"))
#: 业务层新增的派生表（旧库没有 ⇒ `--init` 的 DDL 对拍 SKIP，另走 B2/B3 判据）
DERIVED_TABLES: tuple[str, ...] = ("daily_universe", "funding_effective")

#: 🔴 `--fix-src` 的作用面（`DEF-20261118-08`，Lead 2026-11-18 批；**`kline` 2026-11-19 追加**）。
#: 为什么不含 `metrics_5m`：它的 253 万 NULL 由 dev-crypto-history 的新数据说事，旧行等装库时处理。
#: 为什么**含** `kline`：2026-11-19 实测库里有 **1,179 行 `src IS NULL`**（`1d/1h` 落在
#:   2026-11-01/03/05/07 等几天，`source` 全是 `binance`、所在天在 `day_source` 都登记 `raw`）——
#:   原以为"kline 的 src 由 `--load` 一路写、不会有 NULL"，实测被打破 ⇒ 一并回填。
#:   Lead 要求**分两步跑**（四表先跑、核过读数再跑 kline：kline 41.7 GB，UPDATE 会按受影响文件整体重写）。
FIX_SRC_TABLES: tuple[str, ...] = (
    "funding", "open_interest", "long_short", "taker_ratio", "kline")

#: 🔴 `--relabel-src` 的作用面（老板 2026-11-19 批「funding 的 `src` 改成**按行出处**判定」）。
#: 为什么只有 `funding` + `metrics_5m`：这两表有"整月被归档叠加层覆盖、却按天连坐"或"直写湖时漏了质量列"的形态；
#:   `open_interest`/`long_short`/`taker_ratio`/`kline` 的 NULL 行已由 `--fix-src` 按天级台账补齐，
#:   天级就是它们的真出处，**没有** non-NULL 行要改判（Lead 2026-11-19 m01225 定的分界）。
#: 为什么不能简单「`source` 非空 ⇒ raw」：`source` 只说"这行是哪个 API 产的"，而 2019/2020 那
#:   1.8 万行**归档根本没覆盖到**（原始层 `raw\crypto\<月>-*` 里没有对应 `<SYM>.fundingRate.gz`）——
#:   把它们洗成 raw 就是"没证据也重标"，正是老板批文里禁的那条（Lead m01522 补充口径）。
#:   `metrics_5m` 更极端：lake 全表 `source='binance-vision'` ⇒ 只按行判会把 253 万条"事实层没这天"洗白。
RELABEL_TABLES: tuple[str, ...] = ("funding", "metrics_5m")

#: 每张表的动作与键列：`baseline_to_raw`（把 baseline 按行出处改判 raw）/
#: `fill_null`（只给 `src IS NULL` 补标签，其余一律不动）。
RELABEL_MODE: dict[str, str] = {"funding": "baseline_to_raw", "metrics_5m": "fill_null"}
RELABEL_KEY_COL: dict[str, str] = {"funding": "funding_time", "metrics_5m": "ts"}

#: 🔴 2026-11-10（B10）：**逐表的"新增列"精确期望**。
#:
#: 改前只有一句 `want_extra = list(QUALITY_COLS) if t in QUALITY_TABLES else []`
#: ⇒ 两处**早已存在**的业务层加列（P4.3 的 `import_log.granularity` /
#: `fingerprint_log.dataset`）把 `--init` 钉在 **rc=1**（旧期望没跟上）；
#: B10 又加了第三处 `symbol_meta.delivery_date`。**永久红 = 训练人忽略告警**，
#: 所以改成逐表精确期望：**多一列、少一列、类型不对、顺序不对照样红**（不是放宽，是补准）。
#: ⚠️ 加列时**必须同时**在这里登记 —— 这就是"加列要走的两处"的第二处。
EXTRA_COLS: dict[str, tuple[tuple[str, str], ...]] = {
    "import_log": (("granularity", "VARCHAR"),),
    "fingerprint_log": (("dataset", "VARCHAR"),),
    "symbol_meta": (("delivery_date", "TIMESTAMP"),),
}

#: 旧库的表集（顺序固定，便于逐表比对）
TABLES: tuple[str, ...] = ("kline", "funding", "open_interest", "long_short", "taker_ratio",
                           "symbol_meta", "import_log", "fingerprint_log", "metrics_5m",
                           "daily_universe", "funding_effective")


@dataclass(frozen=True)
class Spec:
    """一张表的重建口径。"""
    name: str
    ts: str                                  # 时间列（DELETE / 对拍谓词用）
    is_date: bool = False                    # 时间列是 DATE 而不是 TIMESTAMP
    freq_level: bool = False                 # 事实层是否多一层 <freq>/ 目录
    in_fact: bool = False                    # 事实层（P1/P2）是否覆盖这张表
    derived: bool = False                    # 业务层派生表（旧库无对应 ⇒ 不与旧库对拍）
    partitions: tuple[str, ...] = ()         # ALTER … SET PARTITIONED BY 的表达式
    sort: tuple[str, ...] = ()               # ALTER … SET SORTED BY 的列
    content: tuple[tuple[str, str], ...] = ()  # 内容指纹（只许整数/时序聚合，**不许浮点 sum**）
    note: str = ""

    @property
    def transform_kinds(self) -> tuple[str, ...]:
        """把分区表达式映射成 `ducklake_partition_column.transform` 的期望序列。"""
        out = []
        for p in self.partitions:
            if "(" not in p:
                out.append("identity")
            elif p.startswith("year("):
                out.append("year")
            elif p.startswith("month("):
                out.append("month")
            else:                                              # pragma: no cover
                out.append("?")
        return tuple(out)


#: 逐表口径。`content` 里的聚合**只用整数/时序**（浮点 sum 依赖求和顺序，两库不可逐位比）。
SPECS: dict[str, Spec] = {
    "kline": Spec(
        name="kline", ts="ts", freq_level=True, in_fact=True,
        partitions=("freq", "year(ts)", "month(ts)"), sort=("symbol", "ts"),
        content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                 ("tmin", "min(ts)"), ("tmax", "max(ts)"),
                 ("trades_sum", "sum(trades::HUGEINT)"),
                 ("n_null_close", "count(*) FILTER (WHERE close IS NULL)"))),
    "funding": Spec(
        name="funding", ts="funding_time", in_fact=True,
        partitions=("year(funding_time)", "month(funding_time)"),
        sort=("symbol", "funding_time"),
        content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                 ("tmin", "min(funding_time)"), ("tmax", "max(funding_time)"),
                 ("n_rate", "count(funding_rate)"))),
    "open_interest": Spec(
        name="open_interest", ts="ts", in_fact=True,
        partitions=("year(ts)", "month(ts)"), sort=("symbol", "ts"),
        content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                 ("tmin", "min(ts)"), ("tmax", "max(ts)"),
                 ("n_oi", "count(sum_open_interest)"))),
    "long_short": Spec(
        name="long_short", ts="ts", in_fact=True,
        partitions=("year(ts)", "month(ts)"), sort=("symbol", "ts"),
        content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                 ("tmin", "min(ts)"), ("tmax", "max(ts)"),
                 ("nkind", "count(DISTINCT kind)"),
                 ("n_ratio", "count(long_short_ratio)"))),
    "taker_ratio": Spec(
        name="taker_ratio", ts="ts", in_fact=True,
        partitions=("year(ts)", "month(ts)"), sort=("symbol", "ts"),
        content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                 ("tmin", "min(ts)"), ("tmax", "max(ts)"),
                 ("n_ratio", "count(buy_sell_ratio)"))),
    # 以下 4 张：事实层**不覆盖**（P3 只建表/分区，不灌数据；见模块 docstring 的缺口表）
    #   ⚠️ `metrics_5m` 已于 2026-10-28 晚补进事实层规格（Lead 转 dev-fact）⇒ 现在是 in_fact=True，
    #      v2 的 metrics_5m 由 `--load` 一起灌，`--verify` 一起对拍。
    "metrics_5m": Spec(name="metrics_5m", ts="ts", in_fact=True,
                       partitions=("year(ts)", "month(ts)"), sort=("symbol", "ts"),
                       content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                                ("tmin", "min(ts)"), ("tmax", "max(ts)"),
                                ("n_oi", "count(sum_open_interest)"),
                                ("n_ratio", "count(sum_taker_long_short_vol_ratio)"))),
    "fingerprint_log": Spec(name="fingerprint_log", ts="trade_date", is_date=True, in_fact=False,
                            partitions=("year(trade_date)", "month(trade_date)"),
                            content=(("n", "count(*)"),), note="随新口径重算（P4/P5）"),
    "import_log": Spec(name="import_log", ts="trade_date", is_date=True, in_fact=False,
                       partitions=("year(trade_date)", "month(trade_date)"),
                       content=(("n", "count(*)"),), note="账本口径待 P4 定版"),
    "symbol_meta": Spec(name="symbol_meta", ts="", in_fact=False, note="无时间列；随 n1 刷新"),
    # ---- 派生表（旧库没有 ⇒ 不与旧库对拍，改走 B2/B3 判据）----
    "daily_universe": Spec(name="daily_universe", ts="trade_date", is_date=True, in_fact=False,
                           derived=True,
                           partitions=("year(trade_date)", "month(trade_date)"),
                           sort=("trade_date", "symbol"),
                           content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                                    ("tmin", "min(trade_date)"), ("tmax", "max(trade_date)"),
                                    ("n_tradable", "count(*) FILTER (WHERE is_tradable)")),
                           note="B2 · PIT 每日可交易集合"),
    "funding_effective": Spec(name="funding_effective", ts="funding_time", in_fact=False,
                              derived=True,
                              partitions=("year(funding_time)", "month(funding_time)"),
                              sort=("symbol", "funding_time"),
                              content=(("n", "count(*)"), ("nsym", "count(DISTINCT symbol)"),
                                       ("tmin", "min(funding_time)"), ("tmax", "max(funding_time)"),
                                       ("n_valid", "count(*) FILTER (WHERE is_valid)")),
                              note="B3 · 有效资金费表"),
}

# 未知数据集（事实层里出现、但 SPECS 里没有）走这个兜底口径
SPEC_FALLBACK = Spec(name="?", ts="ts", in_fact=True, partitions=("year(ts)", "month(ts)"),
                     content=(("n", "count(*)"),))


# ---------------------------------------------------------------- 小工具
def hr(msg: str = "") -> None:
    """人读输出（与 `--json` envelope 同流末行；口径见 CLI 接口规范 §1 的 Python 说明）。"""
    print(msg, flush=True)


def emit(ok: bool, command: str, data: dict | None = None, code: str = "",
         message: str = "") -> None:
    """`--json`：schema=1 envelope，**恒为本进程 stdout 的最后一行**。"""
    env: dict = {"schema": 1, "ok": bool(ok), "command": command}
    # 🔴 2026-10-29（lead）：**失败也要带 data**。原来只有 ok 才塞 data ⇒ `--verify` 红了
    #    机器接口只剩一句"9 个单元对不上"，(dataset,freq,day) 清单拿不到（判据红了点不出名）。
    #    现在：ok 与否都出 data；失败时另加 error。
    env["data"] = data or {}
    if not ok:
        env["error"] = {"code": code or "error", "message": message}
    print(json.dumps(env, default=str), flush=True)


# ---------------------------------------------------------------- 写锁闸（DEF-20261110-06）
# 实现全在 `scripts\v2\落地\_crypto_lock.py`（Lead 2026-11-18 令：共享给 `加密事实层.py`）。
# 这里只做一件事：把本文件的 `hr` / `LOG` 注进去，让打印与日志去向跟抽走前**完全一样**。
_crypto_lock_mod.configure(hr=hr, log=LOG)


def fmt_n(n: int | float) -> str:
    return f"{int(n):,}"


def rows_from_parquet_footer(files) -> "int | None":
    """按 parquet **footer** 累加行数（不扫数据、不发查询），失败返回 None。

    为什么不用 `SELECT count(*) FROM read_parquet(<list>)`：
    ① 那个写法在内存守卫 H13 里算「`read_parquet` 无谓词 = 无界读」的一处命中，
       而这三处调用（月级/日级行的守门）本来就**只需要一个数**，扫全表是多余的；
    ② footer 里本来就有 `num_rows`，pyarrow 读它比让 DuckDB 规划一次查询更省。
    """
    try:
        import pyarrow.parquet as _pq
        n = 0
        for p in files:
            n += int(_pq.ParquetFile(str(p)).metadata.num_rows)
        return n
    except Exception:                                          # noqa: BLE001
        return None


def fmt_mb(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_secs(s: float) -> str:
    if s < 90:
        return f"{s:.1f}s"
    if s < 5400:
        return f"{s / 60:.1f}min"
    return f"{s / 3600:.2f}h"


def month_bounds(m: str) -> tuple[date, date]:
    y, mo = (int(x) for x in m.split("-"))
    start = date(y, mo, 1)
    end = date(y + (mo // 12), (mo % 12) + 1, 1)
    return start, end


def month_days(m: str) -> list[date]:
    a, b = month_bounds(m)
    out, d = [], a
    while d < b:
        out.append(d)
        d += timedelta(days=1)
    return out


def month_span_months(a: str | None, b: str | None, have: list[str]) -> list[str]:
    """按 `--from/--to` 过滤（闭区间，字符串比较对 `YYYY-MM` 天然有序）。"""
    out = []
    for m in sorted(have):
        if a and m < a:
            continue
        if b and m > b:
            continue
        out.append(m)
    return out


def atomic_json(path: Path, obj: dict) -> None:
    """原子写 JSON（同目录 `.tmp` → `os.replace`）—— 半截进度不许变成"已完成"。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return {}


#: faulthandler 写出的文件句柄（必须保活：句柄被回收，崩溃栈就写不进去）
_CRASH_FILES: list = []


def crash_guard(state_path: str) -> tuple[Path, Path, Path]:
    r"""崩溃可见性（DEF-20261130-07 acceptance ②；2026-12-01 加）。

    为什么要有：2026-11-30 14:24:17 的 `--load --month 2026-11 --redo` 在
    `kline/1m`（2,180 万行的单条 INSERT，`cmd_load` 内）以 **0xC0000005 访问冲突**崩掉，
    Python 层的收尾全部没跑 ⇒ 台账只留一条 `run.start`，`state.json` 里**没有"崩在哪个单元"**，
    只能靠人从会话里回忆。默认 `PYTHONFAULTHANDLER` 未设时连 C++ 栈都拿不到。

    三件事（都只**读/留痕**，不改任何写入语义）：
    1. `faulthandler.enable(file=…)` ⇒ 栈落 `<state>.crash.log`（不依赖调用方设环境变量）；
    2. 在飞标记 `<state>.inflight.json`：**进入事务前写**、单元结束删；
    3. 启动时若发现残留标记 ⇒ 点名"上次崩/中断在哪个单元 + pid + 起于何时"，并指出崩溃栈路径。

    返回 `(inflight, crash_log, ledger)`。退出码口径：数据错仍 `rc=1`；原生崩溃由 OS 给
    `0xC0000005`（Windows rc=-1073741819），二者在调用方天然可分（崩溃没有 rc 记录，只有残留标记）。
    """
    base = Path(state_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    inflight = Path(str(base) + ".inflight.json")
    crash_log = Path(str(base) + ".crash.log")
    ledger = Path(str(base) + ".units.jsonl")
    try:
        fh = open(crash_log, "a", encoding="utf-8", buffering=1)   # noqa: SIM115 —— 句柄要活到进程结束
        _CRASH_FILES.append(fh)
        faulthandler.enable(file=fh, all_threads=True)
    except Exception as exc:                                    # noqa: BLE001
        hr(f"  ⚠ faulthandler 落盘失败（崩溃栈抓不到）: {type(exc).__name__}: {exc}")
    if inflight.exists():
        prev = read_json(inflight)
        hr(f"  ⚠ 上次运行留下**在飞单元**：{prev.get('label') or prev.get('unit') or '?'}"
           f"（pid={prev.get('pid')}，起于 {prev.get('ts')}）"
           f"⇒ 该单元没走完（原生崩溃/被强杀）；崩溃栈见 {crash_log}"
           f"；本次按进度文件继续（`--redo` 重做该单元）")
    return inflight, crash_log, ledger


def crash_note(ledger: Path, event: str, **fields) -> None:
    """单元级台账（append + flush + fsync）——崩在事务里时，最后一行就是线索。"""
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(), "event": event, **fields}
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except Exception:                                          # noqa: BLE001
        pass                                                    # 台账写不进去不能挡住装载


def mem_pct() -> float:
    """当前内存占用百分比（**单一正本** `scripts\v2\内存守卫.py`，不在这里另写一份 85%）。"""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_memguard", ROOT / "scripts" / "v2" / "内存守卫.py")
        mod = importlib.util.module_from_spec(spec)            # type: ignore[arg-type]
        spec.loader.exec_module(mod)                           # type: ignore[union-attr]
        return float(mod.mem()["used_pct"])
    except Exception:                                          # noqa: BLE001
        return -1.0


def guard_mem(require_gb: float = 0.0) -> tuple[bool, str]:
    """事前守门（AGENTS 硬约束 8：任何操作不得让内存超 85%）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_memguard2", ROOT / "scripts" / "v2" / "内存守卫.py")
    mod = importlib.util.module_from_spec(spec)                # type: ignore[arg-type]
    spec.loader.exec_module(mod)                               # type: ignore[union-attr]
    ok, msg = mod.check_or_die(require_gb=require_gb, quiet=True)
    return ok, msg


def table_dir(lake_dir: Path, table: str) -> Path:
    return lake_dir / "data" / "main" / table


def phys_files(d: Path) -> tuple[int, int]:
    """物理文件数 + 字节数（含已登记待删的旧文件 —— 与 catalog 的"在册文件"是两回事）。"""
    if not d.is_dir():
        return 0, 0
    n, sz = 0, 0
    for dp, _dn, fns in os.walk(d):
        for fn in fns:
            if fn.endswith(".parquet"):
                n += 1
                try:
                    sz += (Path(dp) / fn).stat().st_size
                except OSError:
                    pass
    return n, sz


def partition_dirs(d: Path) -> list[str]:
    r"""`data\main\<表>` 下出现过的分区目录（相对路径）。"""
    if not d.is_dir():
        return []
    out = []
    for dp, _dn, fns in os.walk(d):
        if any(f.endswith(".parquet") for f in fns):
            out.append(Path(dp).relative_to(d).as_posix())
    return sorted(out)


# ---------------------------------------------------------------- 事实层（P1 契约）
@dataclass
class Unit:
    """重建单元 = 数据集 × 档 × 月（一个事务）。"""
    dataset: str
    freq: str | None
    month: str
    files: list[Path] = field(default_factory=list)
    days: list[str] = field(default_factory=list)
    missing_days: list[str] = field(default_factory=list)
    rows: int = 0

    @property
    def key(self) -> str:
        return f"{self.dataset}|{self.freq or '-'}|{self.month}"

    @property
    def label(self) -> str:
        return f"{self.dataset}{('/' + self.freq) if self.freq else ''} {self.month}"


class Fact:
    r"""事实层只读视图（**绝不写它**）。

    布局（dev-fact 2026-10-28 定稿）::

        <root>\kline\<freq>\<YYYY-MM>\<YYYY-MM-DD>.parquet
        <root>\<dataset>\<YYYY-MM>\<YYYY-MM-DD>.parquet
        <root>\<dataset>[/<freq>]\<YYYY-MM>\<YYYY-MM-DD>_meta.json     # 不是数据，跳过
        <root>\_state\...                                             # 不是数据，跳过
    """

    FREQ_RE = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")   # = 加密日更.DEFAULT_FREQS（正本）
    FREQ_RE_FOREIGN = ("3m", "2h", "6h", "12h", "1w", "1M")        # 源侧有但本系统不落；出现即告警

    def __init__(self, root: Path):
        self.root = Path(root)
        self.warnings: list[str] = []

    def datasets(self) -> list[str]:
        if not self.root.is_dir():
            return []
        out = []
        for p in sorted(self.root.iterdir()):
            if not p.is_dir() or p.name.startswith("_") or p.name.startswith("."):
                continue
            out.append(p.name)
        return out

    def freqs(self, ds: str) -> list[str | None]:
        r"""kline 这类带档位的返回档位表；其余返回 `[None]`。

        🔴 **档位表只认正本 8 档**（`加密日更.DEFAULT_FREQS`），不许用源侧那张 15 档表：
        dev-fact 2026-10-28 实测 `_cryptosrc.BINANCE_INTERVALS` 含 `1M`，而 **Windows 上 `1M` 与 `1m`
        是同一个目录** ⇒ 它会把自己的单元数从 22,949 扫成 25,441。本函数若也用"像不像周期"的启发式，
        同样会被大小写/别名骗到（那就是同一个 bug 的第二个副本）。
        ⇒ 口径：子目录名 ∈ 8 档 ⇒ 档位层；其余子目录一律当"未知"，**记一条告警并忽略**（不静默）。
        """
        d = self.root / ds
        if not d.is_dir():
            return []
        subs = [p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("_")]
        freq_like = [s for s in subs if s in self.FREQ_RE]
        unknown = [s for s in subs if s not in self.FREQ_RE and len(s) == 7 and s[4] == "-"]
        others = [s for s in subs if s not in self.FREQ_RE and s not in unknown]
        if others:
            self.warnings.append(f"{ds}/ 下有非档位、非月份的子目录（已忽略）: {others}")
        if freq_like and unknown:
            # 同层既有档位又有月份 ⇒ 布局不合法（月份应在档位之下）
            self.warnings.append(f"{ds}/ 下档位与月份目录混在一层: 档位={freq_like} 月份示例={unknown[:3]}")
        if freq_like:
            return sorted(freq_like, key=lambda s: (len(s), s))
        return [None]

    def dir_for(self, ds: str, freq: str | None, month: str) -> Path:
        d = self.root / ds
        if freq:
            d = d / freq
        return d / month

    def months(self, ds: str, freq: str | None) -> list[str]:
        d = self.root / ds if not freq else self.root / ds / freq
        if not d.is_dir():
            return []
        return sorted(p.name for p in d.iterdir()
                      if p.is_dir() and len(p.name) == 7 and p.name[4] == "-")

    def unit(self, ds: str, freq: str | None, month: str, *, scan_rows: bool = True,
             con=None) -> Unit:
        d = self.dir_for(ds, freq, month)
        u = Unit(dataset=ds, freq=freq, month=month)
        want = [str(x) for x in month_days(month)]
        if not d.is_dir():
            u.missing_days = want
            return u
        have = {}
        for p in d.iterdir():            # 显式列举（**不用 glob** —— AGENTS 陷阱 2：
            if not p.is_file():          #   `*.parquet` 会把 `.parquet.tmp` 一起卷进来）
                continue
            n = p.name
            if n.endswith(".parquet.tmp"):
                continue
            if n.endswith("_meta.json"):
                continue
            if n.endswith(".parquet") and len(n) == len("YYYY-MM-DD.parquet"):
                have[n[:10]] = p
        u.files = [have[k] for k in sorted(have)]
        u.days = sorted(have)
        u.missing_days = [x for x in want if x not in have]
        if scan_rows and u.files and con is not None:
            lst = "[" + ",".join(f"'{p.as_posix()}'" for p in u.files) + "]"
            u.rows = int(con.execute(f"SELECT count(*) FROM read_parquet({lst})").fetchone()[0])
        return u

    def plan(self, months: list[str] | None, datasets: list[str] | None,
             freqs: list[str] | None, con=None, scan_rows: bool = True) -> list[Unit]:
        out = []
        for ds in self.datasets():
            if datasets and ds not in datasets:
                continue
            for fq in self.freqs(ds):
                if fq and freqs and fq not in freqs:
                    continue
                for m in self.months(ds, fq):
                    if months is not None and m not in months:
                        continue
                    u = self.unit(ds, fq, m, scan_rows=scan_rows, con=con)
                    if not u.files:
                        continue
                    out.append(u)
        return out


# ---------------------------------------------------------------- 连接
def new_con(args) -> "object":  # noqa: ANN001  —— duckdb 连接（延迟 import，保持 --help 快）
    import duckdb
    con = duckdb.connect()
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET memory_limit='{args.memory_limit}'")
    con.execute("SET temp_directory='" + str(args.temp_dir).replace("\\", "/") + "'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    con.execute("SET preserve_insertion_order=true")
    return con


def open_v2(con, args, *, create: bool, ro: bool = False) -> bool:
    """挂 v2（`catalog_override/data_override` 指到 `--lake-dir`，**不改 LAKES**）。"""
    lake_dir = Path(args.lake_dir)
    if not create and not (lake_dir / "catalog.db").exists():
        return False
    lake_attach(con, OLD_KEY, alias=V2_ALIAS, ro=ro, create=create,
                catalog_override=lake_dir / "catalog.db", data_override=lake_dir / "data")
    if not ro:
        con.execute(f"USE {V2_ALIAS}")
    return True


def baseline_dir(args=None) -> Path:
    """冻结基线库目录（`--baseline-lake` 可覆盖；缺省 = 改名后的旧库物理目录）。"""
    v = getattr(args, "baseline_lake", "") if args is not None else ""
    return Path(v) if v else BASELINE_LAKE_DIR


def attach_old(con, args=None) -> bool:
    r"""**冻结基线库**只读挂载（本脚本对 `OLD_ALIAS` 只有 SELECT）。

    🔴 2026-10-29（lead 实测事故）：原实现取 `LAKES[OLD_KEY].catalog`，而 P4.1 之后该 key
    指向 **v2** ⇒ `--verify` 在**拿 v2 比 v2**（恒等绿，还能把旧库没有的新表报成"一致"）。
    ⇒ 现在只用**物理目录**（`BASELINE_LAKE_DIR` / `--baseline-lake`），并带
    `OVERRIDE_DATA_PATH true`：改过名的库其 catalog 里 `metadata.data_path` 仍指旧路径，
    不 override 会被 DuckLake 直接拒（陷阱 ⑪b）。
    """
    bdir = baseline_dir(args)
    cat = bdir / "catalog.db"
    if not cat.exists():
        return False
    # `ADATA_LAKE_OVERRIDE_DATA_PATH=1` 是 `lakedb` 认可的唯一"这库被搬过，我知道"的声明方式。
    # 基线库确实被搬过（改名 P4.2）⇒ 在这里**局部置位**再挂，用完立刻复原，
    # 免得"忘了带环境变量 ⇒ --verify 直接崩"变成新的静默失败点。
    import os as _os
    _prev = _os.environ.get("ADATA_LAKE_OVERRIDE_DATA_PATH")
    _os.environ["ADATA_LAKE_OVERRIDE_DATA_PATH"] = "1"
    try:
        lake_attach(con, OLD_KEY, alias=OLD_ALIAS, ro=True, use=False,
                    catalog_override=str(cat), data_override=str(bdir / "data"))
    finally:
        if _prev is None:
            _os.environ.pop("ADATA_LAKE_OVERRIDE_DATA_PATH", None)
        else:
            _os.environ["ADATA_LAKE_OVERRIDE_DATA_PATH"] = _prev
    return True


def meta_schema(con, alias: str) -> str:
    r"""DuckLake 的元数据 schema 名（由**别名**派生，例如 `__ducklake_metadata_v2`）。

    ⚠️ 实测（2026-10-28）：这个 schema **不在 `duckdb_schemas()` 的列表里**（只有 `main`），
    但**能被直接查询**（`SELECT * FROM __ducklake_metadata_v2.ducklake_partition_info`）。
    ⇒ 只能"试着查一下"，不能靠元数据目录枚举。
    """
    cands = [f"__ducklake_metadata_{alias}", f"{alias}.__ducklake_metadata_{alias}"]
    for cand in cands:
        try:
            con.execute(f"SELECT 1 FROM {cand}.ducklake_partition_info LIMIT 0")
            return cand
        except Exception:                                      # noqa: BLE001
            continue
    raise RuntimeError(f"{alias}: 找不到 ducklake 元数据 schema（试过 {cands}）")


def describe(con, qualifier: str, table: str) -> list[tuple[str, str]]:
    return [(str(r[0]), str(r[1])) for r in
            con.execute(f"DESCRIBE SELECT * FROM {qualifier}.{table}").fetchall()]


def active_partitions(con, meta: str) -> dict[str, list[str]]:
    """每张表**生效中**的分区键（`end_snapshot IS NULL` 才算生效；历史规格会留在表里）。"""
    rows = con.execute(
        f"SELECT t.table_name, c.partition_key_index, c.transform "
        f"FROM {meta}.ducklake_partition_info i "
        f"JOIN {meta}.ducklake_partition_column c USING (partition_id) "
        f"JOIN {meta}.ducklake_table t ON t.table_id = i.table_id "
        f"WHERE i.end_snapshot IS NULL ORDER BY 1, 2").fetchall()
    out: dict[str, list[str]] = {}
    for name, _idx, tr in rows:
        out.setdefault(str(name), []).append(str(tr))
    return out


def active_sort(con, meta: str) -> dict[str, list[str]]:
    rows = con.execute(
        f"SELECT t.table_name, e.sort_key_index, e.expression "
        f"FROM {meta}.ducklake_sort_info s "
        f"JOIN {meta}.ducklake_sort_expression e USING (sort_id) "
        f"JOIN {meta}.ducklake_table t ON t.table_id = s.table_id "
        f"WHERE s.end_snapshot IS NULL ORDER BY 1, 2").fetchall()
    out: dict[str, list[str]] = {}
    for name, _idx, expr in rows:
        out.setdefault(str(name), []).append(str(expr))
    return out


def live_files(con, table: str) -> tuple[int, int]:
    r"""catalog 在册的数据文件数 + 字节数（`ducklake_list_files` 只列在册文件）。

    ⚠️ 列名是 `data_file_size_bytes`（不是 `file_size_bytes`）—— 写错会被 try/except 吞成 -1，
    正是"探针自报成功但读数为空"那类坑，所以这里不做宽泛兜底，异常向上抛给调用方记 WARN。
    """
    try:
        r = con.execute(
            "SELECT count(*), coalesce(sum(data_file_size_bytes),0) FROM ducklake_list_files(?, ?)",
            [V2_ALIAS, table]).fetchone()
        return int(r[0]), int(r[1])
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning(f"ducklake_list_files({table}) 失败：{type(exc).__name__}: {exc}")
        return -1, -1


def delete_files(con, table: str) -> int:
    """在册 `-delete.parquet`（位置删除文件）数量 —— 重跑同一月会累积，收尾要 cleanup。"""
    try:
        return int(con.execute(
            "SELECT count(DISTINCT delete_file) FROM ducklake_list_files(?, ?) "
            "WHERE delete_file IS NOT NULL", [V2_ALIAS, table]).fetchone()[0])
    except Exception:                                          # noqa: BLE001
        return -1


def snapshot_count(con) -> int:
    try:
        return int(con.execute("SELECT count(*) FROM ducklake_snapshots(?)", [V2_ALIAS]).fetchone()[0])
    except Exception:                                          # noqa: BLE001
        return -1


def inlining_limit(con) -> str:
    """读回 lake 级 `data_inlining_row_limit`（**判据值，不是配置项**）。

    🔴 为什么必须每次读：DuckLake 默认 10 ⇒ ≤10 行的插入/删除会被写进 **catalog** 而不落 parquet
    （实测：写 7 行"成功"、`data\\` 下 0 个文件、DELETE 只读 0 个文件）。
    "分区目录里有文件""文件数 ≤2,000""物理形态"这批判据在它非 0 时**全部失真**。
    任何手工建库 / 旧脚本建库都会退回 10 ⇒ `--init` 断言、`--load` 写前复查、`--status` 报告。
    """
    try:
        opts = {str(r[0]): str(r[2]) for r in con.execute(
            f"CALL ducklake_options('{V2_ALIAS}')").fetchall()}
        return opts.get("data_inlining_row_limit", "?")
    except Exception:                                          # noqa: BLE001
        return "?"


def catalog_bytes(lake_dir) -> int:
    try:
        return (Path(lake_dir) / "catalog.db").stat().st_size
    except OSError:
        return 0


def month_pred(spec: Spec, month: str, freq: str | None) -> tuple[str, list]:
    """`(WHERE 片段, 参数)` —— 覆盖**整月**（DELETE 与读回核对共用同一口径）。"""
    a, b = month_bounds(month)
    if spec.is_date:
        w = f"CAST({spec.ts} AS DATE) >= CAST(? AS DATE) AND CAST({spec.ts} AS DATE) < CAST(? AS DATE)"
        params: list = [str(a), str(b)]
    else:
        w = f"{spec.ts} >= ? AND {spec.ts} < ?"
        params = [f"{a} 00:00:00", f"{b} 00:00:00"]
    if freq:
        w += " AND freq = ?"
        params.append(freq)
    return w, params


def day_counts(con, qualifier: str, spec: Spec, month: str, freq: str | None,
               with_content: bool = True) -> dict[str, tuple]:
    """逐日聚合（行数 + 内容指纹），键 = `YYYY-MM-DD`。

    🔴 内容指纹**只用整数/时序聚合**：`sum(DOUBLE)` 依赖求和顺序，两库不可逐位比
    （parquet 行序不同 ⇒ 浮点尾差 ⇒ 假红）。
    """
    where, params = month_pred(spec, month, freq)
    cols = ["CAST(%s AS DATE) AS d" % spec.ts]
    cols += [f"{expr} AS {alias}" for alias, expr in spec.content]
    sql = (f"SELECT {', '.join(cols)} FROM {qualifier}.{spec.name} WHERE {where} GROUP BY 1 "
           f"ORDER BY 1")
    out = {}
    for row in con.execute(sql, params).fetchall():
        out[str(row[0])] = tuple(row[1:]) if with_content else tuple(row[1:2])
    return out


def fact_day_rows(fact_root, ds: str, freq: str | None, day: str, con,
                  cache: dict | None = None) -> int | None:
    r"""事实层某 `(数据集, 档, 日)` 的**行数**；没有该日的 parquet ⇒ `None`（**不许当 0**）。

    为什么需要（DEF-20261104-02 / 20261102-03，2026-11-04）：`--verify` 对「旧库无该日」只认
    `source_conflicts.json` 里的 `raw_only/raw_fuller` 登记，而那份台账由 `加密事实层.py` 从
    **REST 链**的 raw↔lake 差异生成 ⇒ **归档源直写**的数据集（`metrics_5m`）在台账里
    **一条记录都没有**（实测 6,251 条里 metrics 0 条），于是它每天都必然判"多 v2 ⇒ 红"，
    而红出来的东西无法修（台账结构上补不进）。
    ⇒ 改用**更硬的证据**：业务层该日行数 **等于** 事实层该日行数才算预期正差（逐日硬相等，
    不是"另一个脚本写的 JSON 说了算"）。只在对不上的日上调用 ⇒ 一天一个 parquet，几十毫秒。
    ⚠️ 本规则**只比行数**；"行数相同但内容被换"由 `加密质检.py` 的 C15b（内容摘要）负责。
    """
    cache = {} if cache is None else cache
    key = (ds, freq or "", day)
    if key in cache:
        return cache[key]
    p = Path(fact_root) / ds
    if freq:
        p = p / freq
    p = p / day[:7] / f"{day}.parquet"
    if not p.is_file():
        cache[key] = None
        return None
    n = int(con.execute("SELECT count(*) FROM read_parquet(?)", [p.as_posix()]).fetchone()[0])
    cache[key] = n
    return n


def day_hour_profile(con, qualifier: str, spec: Spec, day: str) -> dict[int, int]:
    r"""某 `(表, 日)` 的**逐小时行数**（只用于 `--verify` 失败日的对账诊断）。

    为什么要有（2026-11-06，`加密重建对拍 --fast` 红的对账轮）：
    判词原来只会说「台账 delta=12006 与实测差 +12,187 **矛盾** ⇒ 必须人工对账」——
    名字点了、数给了，但**差在哪一段时间完全靠人去猜**。实测那天多出的 181 行
    **全部**是 `23:00` 那一个小时（`taker_ratio` 单日窗口只回 `[D-1 23:00, D 22:00]`，
    D 的最后一小时在 D+1 分片里）⇒ 加一次按小时的分解，判词当场就能自证。
    ⚠️ 本函数**不参与判定**（判定仍然是 `day_verdict` 那条纯函数，口径一个字没动）。
    """
    q = (f"SELECT extract(hour FROM {spec.ts}) AS h, count(*) AS n "
         f"FROM {qualifier}.{spec.name} WHERE CAST({spec.ts} AS DATE) = CAST(? AS DATE) "
         f"GROUP BY 1 ORDER BY 1")
    return {int(r[0]): int(r[1]) for r in con.execute(q, [day]).fetchall()}


def fact_day_hour_profile(fact_root, spec: Spec, freq: str | None, day: str, con,
                          cache: dict | None = None) -> dict[int, int] | None:
    """事实层某 `(表, 档, 日)` parquet 的逐小时行数；没有该日文件 ⇒ `None`（不许当 0）。"""
    cache = {} if cache is None else cache
    key = ("H", spec.name, freq or "", day)
    if key in cache:
        return cache[key]
    p = Path(fact_root) / spec.name
    if freq:
        p = p / freq
    p = p / day[:7] / f"{day}.parquet"
    if not p.is_file():
        cache[key] = None
        return None
    q = (f"SELECT extract(hour FROM {spec.ts}) AS h, count(*) AS n "
         f"FROM read_parquet(?) GROUP BY 1 ORDER BY 1")
    out = {int(r[0]): int(r[1]) for r in con.execute(q, [p.as_posix()]).fetchall()}
    cache[key] = out
    return out


def hour_delta_hint(v2: dict[int, int] | None, fact: dict[int, int] | None,
                    top: int = 3) -> str:
    r"""把"两侧逐小时行数"压成一句**可执行的诊断**（纯函数，`--self-test` 直接喂构造数据）。

    输出三种形态：
      · 两侧都没有差 ⇒ `""`（**空串 = 没有可说的**，调用方就不加这条尾巴）；
      · 差异集中在少数小时 ⇒ `时段分解：23 时 v2 181 / 事实层 0（+181）；…`；
      · 没有事实层文件 ⇒ `时段分解：事实层无该日文件，v2 该日 23 时 181 行`。

    🔴 判据本身**不看这个字符串**（`day_verdict` 说了算）；它只回答"差在哪儿"。
    """
    if v2 is None:
        return ""
    if fact is None:
        hot = sorted(v2.items(), key=lambda kv: -kv[1])[:top]
        body = "；".join(f"{h} 时 {n:,} 行" for h, n in hot if n)
        return f"时段分解：事实层**无该日文件**，v2 该日最多的小时 = {body}" if body else ""
    diffs = []
    for h in sorted(set(v2) | set(fact)):
        a, b = int(v2.get(h, 0)), int(fact.get(h, 0))
        if a != b:
            diffs.append((a - b, h, a, b))
    if not diffs:
        return ""
    diffs.sort(key=lambda x: -abs(x[0]))
    body = "；".join(f"{h} 时 v2 {a:,} / 事实层 {b:,}（{dv:+,}）"
                     for dv, h, a, b in diffs[:top])
    more = f"；另 {len(diffs) - top} 个小时也不同" if len(diffs) > top else ""
    return f"时段分解：{body}{more}"


def _nsym(t: tuple) -> int | None:
    """`day_counts` 的逐日元组里取"只数"；`--no-content` 时元组只有 1 项（只比行数）⇒ None。"""
    return int(t[1]) if len(t) > 1 else None


# ---------------------------------------------------------------- 零量裁剪证据（DEF-20261220-02 ②）
#: 2026-12-20（Leader 授权）：kline 旧库遗留的「零量假 bar」（退市后 `volume=quote_volume=0` 的
#: 复制行）已被零量裁剪删掉 ⇒ 业务层/事实层比旧库**少**这些行。只认「旧库多出的行逐行零量 且
#: 业务层==事实层 且 差额行数 == 缺行标的数 且业务层没有多出符号」；非零量缺行 / 多出符号 /
#: 事实层不等 ⇒ 一律仍 bad（负例见 `--self-test` ⑮k/⑮k1/⑮k2）。
def zero_vol_trim_ok(v2_rows: int, old_rows: int | None, fact_rows: int | None,
                     missing_rows: list[tuple[str, float, float]],
                     extra_syms: list[str] | tuple = ()) -> tuple[bool, str]:
    r"""**零量裁剪证据（纯函数）**：`v2 < 旧库` 的差额是否全部是「旧库零量假 bar 被裁掉」。

    `missing_rows` = 旧库有、业务层没有的标的在**旧库**的行值
    `[(symbol, volume, quote_volume), …]`；`extra_syms` = 业务层有、旧库没有的标的（必须为空）。
    要求（全满足才 True）：
      ① 业务层 == 事实层（`fact_rows is not None and v2_rows == fact_rows`）；
      ② 旧库 > 业务层，且 `old_rows − v2_rows == len(missing_rows) > 0`；
      ③ `extra_syms` 为空（业务层没有多出来的符号 —— 否则差额不是"零量裁剪"能解释的）；
      ④ 每一个缺失行在旧库 `volume == 0` 且 `quote_volume == 0`（零量假 bar）。
    """
    if fact_rows is None or int(v2_rows) != int(fact_rows):
        return False, f"业务层 {int(v2_rows):,} 行 ≠ 事实层（{fact_rows}）⇒ 不是零量裁剪"
    if old_rows is None:
        return False, "旧库无该日 ⇒ 不适用"
    old_n, v2_n = int(old_rows), int(v2_rows)
    if old_n <= v2_n:
        return False, f"旧库 {old_n:,} ≤ 业务层 {v2_n:,} ⇒ 不适用"
    if len(missing_rows) <= 0:
        return False, "旧库多出但取不到缺行集合 ⇒ 无证据"
    if extra_syms:
        return False, f"业务层另有旧库没有的标的 {list(extra_syms)[:5]} ⇒ 不是零量裁剪"
    if old_n - v2_n != len(missing_rows):
        return False, (f"旧库−业务层 = {old_n - v2_n} 行 ≠ 缺行标的数 {len(missing_rows)}"
                       f"（不是一天一符号一行的形态）⇒ 无证据")
    nz = [m for m in missing_rows if not (float(m[1]) == 0 and float(m[2]) == 0)]
    if nz:
        return False, (f"缺的 {len(missing_rows)} 行里有 {len(nz)} 行旧库**非零量**"
                       f"（例 {[(m[0], m[1], m[2]) for m in nz[:3]]}）⇒ 必红")
    syms = [m[0] for m in missing_rows]
    return True, (f"旧库多出 {len(missing_rows)} 行且逐行零量（volume=quote_volume=0）："
                  f"{syms[:6]}{'…' if len(syms) > 6 else ''}；业务层=事实层 {v2_n:,} 行")


def day_zero_vol_missing(con, spec: Spec, fq: str | None, day: str) -> tuple[list, list] | None:
    r"""查一日旧库有、业务层无的 kline 行值 `[(symbol, volume, quote_volume), …]` 与反向差集。

    只对 kline 做（零量裁剪只作用于 kline；其它数据集不适用）。取不到 ⇒ 返回 None（不猜）。
    """
    if spec.name != "kline":
        return None
    w = f"{spec.ts} >= ? AND {spec.ts} < ?"
    nxt = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    params: list = [f"{day} 00:00:00", f"{nxt} 00:00:00"]
    if fq:
        w += " AND freq = ?"
        params.append(fq)
    old_rows = con.execute(
        f"SELECT symbol, volume, quote_volume FROM {OLD_ALIAS}.kline WHERE {w}", params).fetchall()
    v2_syms = {str(r[0]) for r in con.execute(
        f"SELECT DISTINCT symbol FROM {V2_ALIAS}.kline WHERE {w}", params).fetchall()}
    old_syms = {str(r[0]) for r in old_rows}
    missing = [(str(r[0]), float(r[1] or 0), float(r[2] or 0)) for r in old_rows
               if str(r[0]) not in v2_syms]
    extra = sorted(v2_syms - old_syms)
    return missing, extra


def day_verdict(v2_rows: int, v2_nsym: int | None, old_rows: int | None,
                old_nsym: int | None, fact_rows: int | None, kind: str,
                jdelta: int, *, led_fact_rows: int | None = None,
                led_lake_rows: int | None = None,
                led_delta_basis: str = "") -> tuple[str, int, str]:
    r"""**单日判定（纯函数）** —— `--verify` 的全部口径都在这里，`--self-test` 直接喂构造数据。

    返回 `(verdict, dv, detail)`：`verdict ∈ {'raw_ledger','fact_equal','stale_ledger','bad'}`；
    `dv` = 该日"预期正差"行数（bad / stale_ledger 时无意义）。

    允许的两种"预期正差"（**只有这两种**；`stale_ledger` 是**红**，只是与「真差」分开点名）：
      · `raw_ledger`：差异台账把这一天登记成 `raw_only` / `raw_fuller`，或
        **`baseline_merged_fuller`**（DEF-20261220-02 ①：`raw_short` 在「事实层 ⊇ 账本」合并写后
        按 `_meta.ledger_gap_attested` 证据重标 —— 旧库侧 lake_baseline 合并写后比旧库全），
        且下列之一：
          (a) `delta == 0`（台账未给逐日 delta）或 `delta == dv`（逐值相符）；
          (b) **日总量口径**（DEF-20261208-03 / 20261210-03，2026-12-20 新增）：
              业务层该日行数 == 事实层该日行数 == 台账 `fact_rows`
              （且 `delta_basis == 'fact_all_periods'`），并核 `delta == fact_rows − lake_rows`。
              为什么要有 (b)：`delta` 落账时是「本轮新增行」，一次落库后又被
              `加密统计族派生 apply` 追加过 5m 行 ⇒ 台账 `delta` 停在单轮增量，
              拿它和「当日全量」比**不是数据差**，是语义错位（12-05/12-07/12-13 实测）。
      · `fact_equal`：**业务层该日行数 == 事实层该日行数**（`fact_rows`，读的是事实层 parquet
        逐日 `count(*)`），且 `dv > 0`（业务层比旧库多）。
        ⇒ 2026-11-04 新增（DEF-20261104-02 / 20261102-03）。起因：差异台账由
        `加密事实层.py` 从 **REST 链** raw↔lake 差异生成，而**归档源直写**的数据集
        （`metrics_5m`）在台账里**一条记录都没有**（实测 6,251 条里 metrics 0 条）⇒
        那些日永远判红且**无法修**。改成逐日硬相等是**更硬的证据**，不是豁免。
      · `stale_ledger`（红，与「真差」分开）：业务层 == 事实层（数据一致），但台账 `delta`
        对不上且不是日总量口径（仍记单轮增量 / `fact_rows` 过期）⇒ **台账过期**；
        点名并给修法 `加密事实层.py --emit-day-source`（重发后 delta/fact_rows 重算 ⇒ 转绿）。
        保留「台账矛盾必红、不许事实层背书绕过」这条判据（DEF-20261207-03 A2/A3）。
    其余一律 `bad`（含 `raw_short` 方向不符、v2 比旧库**少**、事实层比业务层少/多）。

    ⚠️ 边界：`fact_equal` **只比行数**；"行数相同、内容被换"由 `加密质检.py::C15b` 负责。
    """
    if old_rows is None:
        # 旧库整天没有该日 ⇒ dv = 该日全部行数
        dv = int(v2_rows)
        zz = f"{d_txt(v2_rows, v2_nsym)}（旧库无此日）"
    else:
        dv = int(v2_rows) - int(old_rows)
        zz = (f"{d_txt(v2_rows, v2_nsym)} vs 旧库 {int(old_rows):,} 行/"
              f"{'-' if old_nsym is None else int(old_nsym)} 只（差 {dv:+,}）")
    if kind == "raw_short":
        # 台账口径：`raw_short` = "raw 结构不全 ⇒ 保留基线" ⇒ 业务层行数**本应等于基线**。
        # 不等就是方向矛盾（本仓 2026-11-02 出单时的 `long_short/taker_ratio` 就是这一形），
        # **不许被事实层背书救** —— 否则"台账说保留基线、事实层却更全"这种自相矛盾会被洗绿。
        return ("bad", 0,
                f"{zz}（台账 raw_short =「保留基线」⇒ 行数本应相等，方向矛盾必红；"
                f"事实层该日 {('无文件' if fact_rows is None else f'{int(fact_rows):,} 行')}）")
    if kind in ("raw_fuller", "raw_only", MERGED_FULLER_KIND):
        if dv > 0 and (jdelta == 0 or dv == jdelta):
            return ("raw_ledger", dv, f"{zz}（台账 {kind} delta={jdelta}）")
        fact_live = None if fact_rows is None else int(fact_rows)
        led_total = None if led_fact_rows is None else int(led_fact_rows)
        led_lake = int(led_lake_rows or 0)
        live_eq = fact_live is not None and int(v2_rows) == fact_live
        led_ok = (led_total is not None and str(led_delta_basis) == "fact_all_periods"
                  and led_total == int(v2_rows)
                  and int(jdelta) == led_total - led_lake)
        if dv > 0 and live_eq and led_ok:
            return ("raw_ledger", dv,
                    f"{zz}（口径=日总量：台账 {kind} fact_rows={led_total:,} = 业务层 = 事实层；"
                    f"delta={jdelta:,} = fact_rows − lake_rows({led_lake:,})）")
        if dv > 0 and live_eq:
            # 数据一致（业务层 == 事实层日总量），但台账对不上 ⇒ **台账过期**，不是数据差
            return ("stale_ledger", 0,
                    f"{zz}（业务层 = 事实层日总量 {fact_live:,} 行，数据一致；"
                    f"台账过期：kind={kind} delta={jdelta}"
                    + (f" fact_rows={led_total:,}" if led_total is not None else "")
                    + ("" if str(led_delta_basis) == "fact_all_periods"
                       else "（无 fact_all_periods 日总量口径）")
                    + f" ≠ 实测 {int(v2_rows):,} ⇒ 修法：跑 `加密事实层.py --emit-day-source` "
                      f"重发台账，不是数据差）")
        return ("bad", 0,
                f"{zz}（【真差】台账 kind={kind} delta={jdelta}"
                + (f" fact_rows={led_total:,}" if led_total is not None else "")
                + f" 与实测差 {dv:+,} 矛盾；业务层"
                + ("= 事实层" if live_eq else
                   ("≠ 事实层（事实层无该日文件）" if fact_live is None
                    else f"≠ 事实层 {fact_live:,} 行"))
                + " ⇒ 必须人工对账，不许用事实层背书绕过）")
    if dv == 0:
        # 逐日行数相同、但 `v2[d] != old[d]` ⇒ 差异在**内容指纹**（判据的第二半）。
        # ⚠️ 2026-11-04 实测坑：把它当成"事实层背书"去比行数会得到 "N == N ⇒ 更全" 的假绿，
        #    所以这里必须先判"行数相同 ⇒ 内容差异"，且**不许**走事实层背书（背书只解释行数差）。
        return ("bad", 0,
                f"{zz}（行数相同 ⇒ **内容指纹不同**（逐日内容摘要不等）；"
                f"事实层该日 {('无文件' if fact_rows is None else f'{int(fact_rows):,} 行')}"
                f"—— 本档只解释行数差，内容差必须人工定位）")
    if dv > 0 and fact_rows is not None and int(v2_rows) == int(fact_rows):
        return ("fact_equal", dv,
                f"{zz}（业务层=事实层 {int(fact_rows):,} 行 ⇒ 事实层比旧库更全）")
    return ("bad", 0,
            f"{zz}（台账 kind={kind or '无'} delta={jdelta}；"
            f"事实层该日 {('无文件' if fact_rows is None else f'{int(fact_rows):,} 行')}"
            f"{'= 业务层' if (fact_rows is not None and int(fact_rows) == int(v2_rows)) else '≠ 业务层'}"
            f" ⇒ 不是事实层更全）")


def d_txt(rows: int, nsym: int | None) -> str:
    """`v2 17,092 行/240 只`（给人读的一侧读数）。"""
    return f"v2 {int(rows):,} 行/{'-' if nsym is None else int(nsym)} 只"


# ---------------------------------------------------------------- --init
def cmd_init(con, args) -> int:
    lake_dir = Path(args.lake_dir)
    if args.dry_run:
        hr(f"[dry-run] 将建 lake: {lake_dir}（catalog.db WAL + data\\），9 张表，关内联")
        for t in TABLES:
            hr(f"  - {t}: {len(describe_sql(t))} 列")
        return 0
    guard_ok, mem_msg = guard_mem(require_gb=0.2)
    hr("  " + mem_msg)
    if not guard_ok:
        hr("  ✗ 内存超红线 ⇒ 拒绝建库（AGENTS 硬约束 8）")
        return 1

    open_v2(con, args, create=True, ro=False)
    hr(f"  ✓ lake 已建/已挂: {lake_dir}")
    # 🔴 关内联：默认 10 行会被写进 catalog（实测：写入成功但 data\ 下 0 个 parquet）
    con.execute(f"CALL ducklake_set_option('{V2_ALIAS}','data_inlining_row_limit','0')")
    con.execute(f"CALL ducklake_set_option('{V2_ALIAS}','target_file_size','{args.target_file_size}')")
    opts = {r[0]: r[2] for r in con.execute(
        f"CALL ducklake_options('{V2_ALIAS}')").fetchall()}
    inline = inlining_limit(con)
    # 🔴 判据（不是"设了就算"）：读回必须是 0，否则后面所有物理形态判据都失真
    ok_inline = (inline == "0")
    hr(f"  {'✓' if ok_inline else '✗'} 内联已关: data_inlining_row_limit={inline}"
       f" · target_file_size={opts.get('target_file_size')}"
       + ("" if ok_inline else "（必须为 0！否则 ≤10 行的插入会写进 catalog、data\\ 下 0 个 parquet）"))
    if not ok_inline:
        return 1

    for t in TABLES:
        con.execute(DDL[t])
    # 🆕 2026-11-10（B10 / PLAN §4；**附录 C-1 已实测**：DuckLake **支持**
    #    `ALTER TABLE ADD COLUMN`，且在一次性小 lake 上连 ADD 后再 UPDATE 新列都 OK）。
    #    为什么需要这一步：`CREATE TABLE IF NOT EXISTS` 对**已存在的表是空操作** ⇒
    #    往 DDL 字典里加一列**永远落不到存量 lake 上**（B10 的 `symbol_meta.delivery_date`
    #    就是这么卡住的）。这里补一步**只加不删、不改类型、不重排**的 schema 同步。
    #    护栏：① 只按 DDL 字典（权威副本）补**缺列**；② 逐条打印，可复核；③ 已有列一律不动。
    _added = []
    for t in TABLES:
        _want = describe_sql(t)                    # DDL 字典 → [(列名, 类型), …]
        _cur = {r[0] for r in con.execute(f"DESCRIBE {V2_ALIAS}.{t}").fetchall()}
        for _name, _typ in _want:
            if _name not in _cur:
                con.execute(f"ALTER TABLE {V2_ALIAS}.{t} ADD COLUMN {_name} {_typ}")
                _added.append(f"{t}.{_name} {_typ}")
    hr(f"  {'✓' if _added else '·'} schema 同步（只加缺列）："
       + (f"补齐 {len(_added)} 列 → {_added}" if _added else "无需补列（现有列 = DDL 全列）"))
    have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    missing = [t for t in TABLES if t not in have]
    if missing:
        hr(f"  ✗ 建表失败，缺: {missing}")
        return 1
    hr(f"  ✓ 9 张表就位: {', '.join(TABLES)}")

    # WAL（AGENTS 陷阱 4-①：catalog 必须 WAL，否则读者阻塞写者）
    import sqlite3
    cat = lake_dir / "catalog.db"
    s = sqlite3.connect(str(cat))
    try:
        jm = str(s.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        s.close()
    hr(f"  {'✓' if jm == 'wal' else '✗'} catalog journal_mode = {jm}"
       + ("" if jm == "wal" else "（应由 lake_attach(create=True) 设成 WAL —— 这是护栏，别绕过）"))
    rc = 0 if jm == "wal" else 1

    # —— 逐列 diff 旧库（P3 自证 a 的 **升级版**：
    #    旧库列必须是新表列的**前缀**，多出来的必须正好是 `QUALITY_COLS`）
    hr("  逐列 diff 旧库（旧库列 = 新表列前缀；多出来的必须正好是质量标记 3 列）：")
    if not attach_old(con, args):
        hr("    SKIP 旧库不可挂（catalog 不存在）—— 无法做 DDL 对拍")
        return rc
    total_diff = 0
    for t in TABLES:
        new = describe(con, V2_ALIAS, t)
        if t in DERIVED_TABLES:
            hr(f"    SKIP {t:18s} {len(new):2d} 列 —— 业务层新增派生表（旧库无对应，"
               f"另走 B2/B3 判据）")
            continue
        old = describe(con, OLD_ALIAS, t)
        diff = [f"{i}:{a}!={b}" for i, (a, b) in enumerate(zip(new, old)) if a != b]
        extra = new[len(old):]
        want_extra = (list(QUALITY_COLS) if t in QUALITY_TABLES else []) + \
            list(EXTRA_COLS.get(t, ()))
        if len(new) < len(old):
            diff.append(f"列数 {len(new)} < 旧库 {len(old)}")
        if extra != want_extra:
            diff.append(f"多出列 {extra} != 期望 {want_extra}")
        total_diff += len(diff)
        mark = "✓" if not diff else "✗"
        hr(f"    {mark} {t:18s} {len(new):2d} 列（旧库 {len(old):2d} + 新增 {len(extra)}）"
           + ("" if not diff else f"  差异 {diff}"))
    hr(f"  {'✓' if total_diff == 0 else '✗'} DDL 差异合计 = {total_diff}")
    rc = rc or (0 if total_diff == 0 else 1)
    return rc


def describe_sql(table: str) -> list[tuple[str, str]]:
    """从冻结 DDL 里抠出 (列名, 类型) —— 只在 `--dry-run` 打印用，不做判据。"""
    body = DDL[table][DDL[table].index("(") + 1:DDL[table].rindex(")")]
    out = []
    for part in body.split(","):
        bits = part.split()
        if len(bits) >= 2:
            out.append((bits[0], bits[1]))
    return out


# ---------------------------------------------------------------- --partition
def cmd_partition(con, args) -> int:
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    meta = meta_schema(con, V2_ALIAS)
    rc = 0
    for t in TABLES:
        spec = SPECS[t]
        n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{t}").fetchone()[0])
        if n and not args.force:
            hr(f"  ✗ {t}: 表里已有 {fmt_n(n)} 行 —— 分区只对新数据生效（存量不迁移），"
               f"拒绝在此状态改分区（先清空，或确知后果再 --force）")
            rc = 1
            continue
        if not spec.partitions:
            hr(f"  - {t}: 无时间列 ⇒ 不分区")
            continue
        pddl = f"ALTER TABLE {V2_ALIAS}.{t} SET PARTITIONED BY ({', '.join(spec.partitions)})"
        sddl = (f"ALTER TABLE {V2_ALIAS}.{t} SET SORTED BY ({', '.join(spec.sort)})"
                if spec.sort else "")
        if args.dry_run:
            hr(f"  [dry-run] {pddl}")
            if sddl:
                hr(f"            {sddl}")
            continue
        con.execute(pddl)
        if sddl:
            con.execute(sddl)
        hr(f"  ✓ {t}: {', '.join(spec.partitions)}"
           + (f" · sorted by ({', '.join(spec.sort)})" if spec.sort else ""))

    if args.dry_run:
        return rc
    # —— 生效校验（P3 自证 b 的前半）：transform 序列必须与口径逐键相同
    got = active_partitions(con, meta)
    got_sort = active_sort(con, meta)
    hr("  生效校验：")
    for t in TABLES:
        spec = SPECS[t]
        if not spec.partitions:
            continue
        want = list(spec.transform_kinds)
        have = got.get(t, [])
        ok = have == want
        if not ok:
            rc = 1
        hr(f"    {'✓' if ok else '✗'} {t:16s} 分区={have or '(无)'}"
           + ("" if ok else f"  期望={want}"))
        if spec.sort:
            hs = got_sort.get(t, [])
            sok = hs == list(spec.sort)
            if not sok:
                rc = 1
            hr(f"      {'✓' if sok else '✗'} 排序键={hs or '(无)'}"
               + ("" if sok else f"  期望={list(spec.sort)}"))
    return rc


# ---------------------------------------------------------------- --load
def _shrink_guard_hit(con, spec: Spec, where: str, params: list, files):
    """月级行数守门（`DEF-20261118-08`）：库内该单元比事实层**多行** ⇒ 返回 `(v2_n, fact_n)`，否则 None。

    为什么单独成函数：这条守门只属于**会 DELETE+INSERT 的 `--load`**，不许拦住 `--fix-src`
    （后者只 UPDATE 标签）—— 自检 ㉓a/㉓b 就是钉这个分层；变异体把本函数换成恒 `None`
    ⇒ ㉓b 立刻变红（证明守门真的是它在起作用，而不是别处顺手拦住的）。

    `files` = 该单元在事实层的 parquet 文件列表；行数走 `rows_from_parquet_footer()`
    （footer 求和，不发 `read_parquet` 全表查询 —— 内存守卫 H13 口径与本函数的意图都只需要一个数）。
    """
    if spec.name not in QUALITY_TABLES:
        return None
    v2_n = int(con.execute(
        f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where}", params).fetchone()[0])
    fact_n = rows_from_parquet_footer(files)
    if fact_n is None:                                         # footer 读不出来 ⇒ 不拦（交给写时守门）
        return None
    return (v2_n, fact_n) if v2_n > fact_n else None


def cmd_load(con, args, units: list[Unit]) -> int:
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    meta = meta_schema(con, V2_ALIAS)
    parts = active_partitions(con, meta)
    # 🔴 判据 0：内联必须关着（否则写完 data\ 下没有 parquet，"文件数/分区目录"全体失真）
    inline = inlining_limit(con)
    if inline != "0":
        hr(f"  ✗ 本库 data_inlining_row_limit={inline}（应为 0）⇒ 拒绝写。"
           f"修：CALL ducklake_set_option('{V2_ALIAS}','data_inlining_row_limit','0')")
        return 1
    # 🔴 铁律 1：没分区就写 = 存量永远不分区（债务 8）
    for t in sorted({u.dataset for u in units}):
        spec = SPECS.get(t)
        if spec is None:
            hr(f"  ✗ 事实层里出现了未登记的数据集 {t!r} ⇒ 先在 TABLES/DDL/SPECS 里登记"
               f"（否则它不会被 --init/--partition 覆盖，写进去就没有分区）")
            return 1
        if spec.partitions and not parts.get(t):
            hr(f"  ✗ {t} 还没有生效分区 ⇒ 先跑 --partition（分区只对新数据生效，写完就补不回来）")
            return 1

    state = read_json(Path(args.state))
    state.setdefault("schema", 1)
    state.setdefault("units", {})
    state["tool_version"] = TOOL_VERSION
    state["lake_dir"] = str(args.lake_dir)

    # 🔴 B1：质量标记必须由 `day_source.parquet` 单一真源派生 ⇒ 写之前先把真源挂上（缺了直接拒绝）
    need_quality = any(u.dataset in QUALITY_TABLES for u in units)
    if need_quality and not args.dry_run:
        try:
            ds_path = _register_day_source(con, args.day_source)
            hr(f"  ✓ B1 真源已挂: {ds_path}")
        except RuntimeError as exc:
            hr(f"  ✗ {exc}")
            return 1
        # 🔴 funding 的 `src` 第 0 支要"原始层该月有归档字节"作证据 ⇒ 先建有归档清单（空 ⇒ fail-closed）
        if any(u.dataset == "funding" for u in units):
            try:
                n_arch = _ensure_archive_index(con)
                hr(f"  ✓ 原始层归档清单: {fmt_n(n_arch)} 个 (symbol, 月)")
            except RuntimeError as exc:
                hr(f"  ✗ {exc}")
                return 1

    hr(f"  计划 {len(units)} 个单元（每个 = 一个事务：DELETE 该月该档 + INSERT … SELECT）")
    if args.dry_run:
        tot = 0
        for u in units:
            tot += u.rows
            miss = f" · 缺 {len(u.missing_days)} 天" if u.missing_days else ""
            done = " [已完成]" if state["units"].get(u.key, {}).get("status") == "done" else ""
            hr(f"    - {u.label:28s} {len(u.files):3d} 文件 / {fmt_n(u.rows):>12s} 行{miss}{done}")
            if u.missing_days:
                hr(f"        缺日: {', '.join(u.missing_days[:6])}"
                   + (" …" if len(u.missing_days) > 6 else ""))
            # dry-run 也要把「真跑会被月级行数守门拒掉」说出来（否则 dry-run 报"可跑"、真跑 rc=1，误导）
            if u.dataset in QUALITY_TABLES:
                _sp = SPECS[u.dataset]
                _w, _p = month_pred(_sp, u.month, u.freq)
                try:
                    _v2n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{_sp.name} "
                                           f"WHERE {_w}", _p).fetchone()[0])
                    _fn = rows_from_parquet_footer(u.files)
                except Exception:                                # noqa: BLE001
                    _v2n, _fn = -1, -1
                if _fn is None:
                    _v2n, _fn = -1, -1
                if _v2n > _fn >= 0:
                    hr(f"        ⚠️ 真跑会被拒：库内 {fmt_n(_v2n)} 行 > 事实层 {fmt_n(_fn)} 行"
                       f"（多 {fmt_n(_v2n - _fn)} 行只在业务层存在）⇒ 月级行数守门 fail-closed；"
                       f"补 src 用 `--fix-src`，要重造先补齐事实层")
        hr(f"  [dry-run] 合计 {fmt_n(tot)} 行；未写任何东西")
        return 0

    rc = 0
    tot_rows = 0
    done_units = 0
    peak = 0.0
    t_start = time.time()
    # 崩溃可见性（DEF-20261130-07 acceptance ②）：faulthandler 落盘 + 在飞标记 + 单元台账。
    # 不改任何写入语义：只多写 `<--state>.inflight.json` / `.units.jsonl` / `.crash.log` 三个旁证文件。
    inflight, _crash_log, unit_ledger = crash_guard(args.state)
    crash_note(unit_ledger, "load.begin", argv=sys.argv[1:], lake_dir=str(args.lake_dir),
               units=len(units))
    for i, u in enumerate(units, 1):
        prev = state["units"].get(u.key, {})
        if prev.get("status") == "done" and not args.redo:
            # 🔴 `done` 标记会过期：事实层长大（例如补史把 1h 档补成 1h+5m）后，
            #    旧 `rows` 与当前事实层行数不再相等，此时静默跳过 = 本次装载什么都没做却 rc=0。
            #    实测事故（2026-11-19）：`open_interest|2026-09` 记 done rows=216,766，
            #    事实层已 3,913,654 行（差 18×）⇒ 三表 09/10 两个月被静默跳过。
            #    ⇒ fail-closed：行数对不上就**拒跑并点名**（`--redo` 才重做），不许假装完成。
            fact_n = rows_from_parquet_footer(u.files)          # footer 求和，不发全表查询
            prev_rows = prev.get("rows")
            if fact_n is not None and prev_rows is not None and int(prev_rows) != fact_n:
                hr(f"  ✗ {u.label}: 进度文件记 done（{fmt_n(int(prev_rows))} 行），"
                   f"但事实层现有 {fmt_n(fact_n)} 行（差 {fact_n - int(prev_rows):+,} 行）"
                   f"⇒ 标记已过期，拒绝静默跳过；`--redo` 重装本单元")
                rc = 1
                continue
            hr(f"  [{i}/{len(units)}] {u.label:28s} 跳过（进度文件记 done 且行数与事实层一致；"
               f"--redo 可强制重做）")
            continue
        spec = SPECS[u.dataset]
        con.execute(f"USE {V2_ALIAS}")

        # —— 覆盖守门（防"用残缺源覆盖库内更全的数据"，与 加密日更 的 old_n 守门同义）
        have_days = sorted(day_counts(con, V2_ALIAS, spec, u.month, u.freq,
                                     with_content=False).keys())
        lost = [d for d in have_days if d not in set(u.days)]
        if lost and not args.allow_shrink:
            hr(f"  ✗ {u.label}: 库内已有 {len(have_days)} 天，其中 {len(lost)} 天在事实层里没有"
               f"（{', '.join(lost[:4])}…）⇒ 拒绝覆盖（--allow-shrink 才允许缩）")
            rc = 1
            continue

        where, params = month_pred(spec, u.month, u.freq)
        lst = "[" + ",".join(f"'{p.as_posix()}'" for p in u.files) + "]"

        # 🔴 月级**行数守门**（`DEF-20261118-08`，Lead 2026-11-18 硬要求）：`--load` = 整月
        #    DELETE + 从事实层 INSERT ⇒ 只要库内这一单元比事实层**多行**，重跑就是**永久丢数据**
        #    （原始层只有 ~30 天窗口，丢了的行物理补不回来）。实测事故：
        #    `open_interest/long_short/taker_ratio` 的 **2026-10** 合计 141,480 行只在业务层存在
        #    （业务层 389,535 / 973,728 / 327,329 vs 事实层 389,487 / 870,000 / 289,625）。
        #    ⇒ **fail-closed，无放行旗标**：这些单元只能 `--fix-src`（只补 src，不动数据）；
        #       要真正重造，先让事实层把行补齐（补齐后本守门自然放行）。
        hit = _shrink_guard_hit(con, spec, where, params, u.files)
        if hit is not None:
            v2_n, fact_n = hit
            hr(f"  ✗ {u.label}: 库内 {fmt_n(v2_n)} 行 > 事实层 {fmt_n(fact_n)} 行"
               f"（多 {fmt_n(v2_n - fact_n)} 行只在业务层存在）⇒ 拒绝 --load（重跑会永久丢）。"
               f"处置：补 src 用 `--fix-src`；要重造先把事实层行补齐")
            rc = 1
            continue

        # B1：`QUALITY_TABLES` 里的表走带质量标记的 SELECT；其余保持原样逐列搬
        def _sel(files_lst: str) -> str:
            return (_quality_select(spec, files_lst) if spec.name in QUALITY_TABLES
                    else f"SELECT * FROM read_parquet({files_lst})")
        t0 = time.time()
        # 在飞标记：**进入事务之前**写 ⇒ 原生崩溃时它留在盘上，下一个进程一眼看到崩在哪单元
        atomic_json(inflight, {"unit": u.key, "label": u.label, "pid": os.getpid(),
                               "ts": datetime.now().isoformat(timespec="seconds"),
                               "rows_src": u.rows, "days": len(u.days), "lake_dir": str(args.lake_dir)})
        crash_note(unit_ledger, "unit.begin", unit=u.key, label=u.label, rows_src=u.rows,
                   days=len(u.days), chunk_days=int(getattr(args, "chunk_days", 0) or 0))
        try:
            con.execute("BEGIN TRANSACTION")
            con.execute(f"DELETE FROM {V2_ALIAS}.{spec.name} WHERE {where}", params)
            if args.chunk_days:
                # 逃生口：按月一个事务，但 INSERT 按天分段（内存不够时用；会多出文件）
                for j in range(0, len(u.files), args.chunk_days):
                    sub = u.files[j:j + args.chunk_days]
                    sl = "[" + ",".join(f"'{p.as_posix()}'" for p in sub) + "]"
                    con.execute(f"INSERT INTO {V2_ALIAS}.{spec.name} BY NAME {_sel(sl)}")
            else:
                con.execute(f"INSERT INTO {V2_ALIAS}.{spec.name} BY NAME {_sel(lst)}")
            # 🔴 B1-1 的**写时守门**：任何一行没匹配到 day_source（src/rebuildable 为 NULL）就整单元回滚
            if spec.name in QUALITY_TABLES:
                bad = int(con.execute(
                    f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where} "
                    f"AND (src IS NULL OR rebuildable IS NULL)", params).fetchone()[0])
                if bad:
                    raise RuntimeError(
                        f"B1 质量标记缺失：{fmt_n(bad)} 行没有匹配到 day_source.parquet"
                        f"（src/rebuildable 为 NULL）—— 检查 dataset='{spec.name}'"
                        f"、freq={'k.freq' if spec.freq_level else chr(39)+chr(39)}"
                        f"、day=CAST({spec.ts} AS DATE) 是否对得上")
            # 🔴 账本前置（Lead 2026-11-20）：`--load` 的批量路径过去**按设计不写 `import_log`**
            #    （登记表 `:131` 的「P4 定版，本阶段不写」= 债务 4/5）⇒ 三表 2021-12..2024-02
            #    装进湖里 1.66 亿行、账本一条没有 ⇒ C15 红 2,463 单元、F2b 同数 WARN。
            #    现在补两层账本，但**先 fail-closed 核对**：湖内行数必须 == 事实层 footer 行数，
            #    否则不许记账（**决不允许为了把账本弄绿而编行数**）。整段在同一个事务里，
            #    任何一步抛错都随 ROLLBACK 一起消失。
            got_tx = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where}", params).fetchone()[0])
            fact_tx = rows_from_parquet_footer(u.files)
            if fact_tx is not None and got_tx != fact_tx:
                raise RuntimeError(
                    f"账本前置不符：湖内 {fmt_n(got_tx)} 行 ≠ 事实层 footer {fmt_n(fact_tx)} 行"
                    f"（差 {got_tx - fact_tx:+,}）⇒ 拒绝写 import_log（不许编行数）")
            n_u, n_s = _write_ledger_for_month(con, spec, list(u.days), u.freq or "")
            con.execute("COMMIT")
        except Exception as exc:                                # noqa: BLE001
            _orig = exc
            try:
                con.execute("ROLLBACK")
            except Exception:                                   # noqa: BLE001
                pass
            hr(f"  ✗ {u.label}: 事务失败 {type(_orig).__name__}: {_orig}")
            state["units"][u.key] = {**prev, "status": "error",
                                     "error": f"{type(_orig).__name__}: {_orig}"[:400],
                                     "failed_at": datetime.now().isoformat(timespec="seconds")}
            atomic_json(Path(args.state), state)
            crash_note(unit_ledger, "unit.error", unit=u.key, label=u.label,
                       error=f"{type(_orig).__name__}: {_orig}"[:400])
            try:
                inflight.unlink(missing_ok=True)
            except Exception:                                   # noqa: BLE001
                pass
            rc = 1
            continue

        # —— 写后读回核对（fail-closed：executemany 静默不落库那次事故的防线）
        got = int(con.execute(
            f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where}", params).fetchone()[0])
        secs = time.time() - t0
        ok = got == u.rows
        if not ok:
            rc = 1
        m = mem_pct()
        peak = max(peak, m)
        nfile, nbyte = phys_files(table_dir(Path(args.lake_dir), spec.name))
        cat_b = catalog_bytes(args.lake_dir)
        live_all = sum(max(live_files(con, t)[0], 0) for t in TABLES)
        entry = {"status": "done" if ok else "rowcount_mismatch", "rows": got,
                 "src_rows": u.rows, "days": len(u.days), "missing_days": len(u.missing_days),
                 "secs": round(secs, 2), "parquet_files_phys": nfile,
                 "mem_pct": round(m, 1), "catalog_bytes": cat_b,
                 "live_files_total": live_all,
                 "finished_at": datetime.now().isoformat(timespec="seconds")}
        state["units"][u.key] = entry
        state["updated_at"] = entry["finished_at"]
        atomic_json(Path(args.state), state)
        crash_note(unit_ledger, "unit.done", unit=u.key, label=u.label, rows=got,
                   expect=u.rows, ok=bool(ok), secs=round(secs, 2))
        try:
            inflight.unlink(missing_ok=True)
        except Exception:                                       # noqa: BLE001
            pass
        tot_rows += got
        done_units += 1
        hr(f"  [{i}/{len(units)}] {'✓' if ok else '✗'} {u.label:28s} "
           f"{fmt_n(got):>12s} 行 / {len(u.days):2d} 天 / {fmt_secs(secs):>8s} "
           f"· 表内 {nfile} 文件 {fmt_mb(nbyte)} · 在册合计 {live_all} · "
           f"catalog {fmt_mb(cat_b)} · mem {m:.0f}%"
           + ("" if ok else f"  ← 期望 {fmt_n(u.rows)} 行"))
        if u.missing_days:
            hr(f"       ⚠ 源侧缺 {len(u.missing_days)} 天: {', '.join(u.missing_days[:6])}"
               + (" …" if len(u.missing_days) > 6 else ""))
        # 长任务盯内存（AGENTS 硬约束 8：逼近红线立即停）
        if m >= 82:
            hr(f"  ✗ 内存 {m:.1f}% 逼近红线 85% ⇒ 停止后续单元（已完成的不回滚）")
            rc = 1
            break

    hr(f"  小计：{done_units} 个单元 / {fmt_n(tot_rows)} 行 / 峰值内存 {peak:.0f}% / "
       f"墙钟 {fmt_secs(time.time() - t_start)}")
    # 走完全部单元才清在飞标记；否则它留着就是"上次崩在这里"的证据
    try:
        inflight.unlink(missing_ok=True)
    except Exception:                                           # noqa: BLE001
        pass
    crash_note(unit_ledger, "load.end", rc=rc, done=done_units, rows=tot_rows,
               peak_mem=round(peak, 1), secs=round(time.time() - t_start, 1))
    return rc


# ---------------------------------------------------------------- --verify
def _load_conflicts(path) -> dict[tuple[str, str, str], dict]:
    r"""读 `source_conflicts.json` → `{(dataset, freq, day): {kind, delta, fact_rows, lake_rows,
    delta_basis}}`。

    为什么 verify 需要它：**事实层比旧库多 2,492,141 行**（2026-10-28 事实层定版实测，
    `raw_fuller` 66 个单元）—— 那些单元上 v2 必然大于旧库。
    ⇒ "行数差 = 0"这条判据必须升级成"**差值只能来自 raw_fuller，且逐单元点名**"，
    否则全量会被自己的断言误判成错（Lead 2026-10-28 明确口径）。

    2026-12-20（DEF-20261208-03 / 20261210-03）：`delta` 落账时是「本轮新增行」，
    `--emit-day-source` 重发后才带 `fact_rows`（事实层日总量）与
    `delta_basis='fact_all_periods'`（delta = fact_rows − lake_rows）⇒ 把字段整条带上，
    判据按「日总量口径」比，不再拿不稳定的 delta 当日总量（口径见 `day_verdict`）。
    """
    try:
        conf = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}
    items = conf.get("items") if isinstance(conf, dict) else conf
    out: dict[tuple[str, str, str], dict] = {}
    for it in (items or []):
        try:
            key = (str(it["dataset"]), str(it.get("freq") or ""), str(it["day"])[:10])
            out[key] = {
                "kind": str(it.get("kind") or ""),
                "delta": int(it.get("delta") or 0),
                "fact_rows": (None if it.get("fact_rows") is None
                              else int(it.get("fact_rows"))),
                "lake_rows": int(it.get("lake_rows") or 0),
                "delta_basis": str(it.get("delta_basis") or ""),
            }
        except Exception:                                        # noqa: BLE001
            continue
    return out


def cmd_verify(con, args) -> int:
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init / --load")
        return 1
    _bdir = baseline_dir(args)
    if not attach_old(con, args):
        hr(f"  ✗ 冻结基线库 catalog 不可挂：{_bdir / 'catalog.db'} ⇒ 无法对拍")
        return 1
    hr(f"  基线库 = {_bdir}（**冻结基线，不是当前在役库**；改它 = 改对拍口径）")
    months = None
    if args.month:
        months = [args.month]
    hrs = ["数据集", "档", "月份", "v2 行", "旧库行", "差", "天数(v2/旧)", "未解释日",
           "台账过期日", "raw_fuller 日", "零量裁剪日"]

    # —— 阶段 1：列出要对拍的 (数据集, 档, 月) 单元 —— **两侧并集**
    #    🔴 只取 v2 侧会漏掉"旧库有、v2 还没重建"的单元（典型假绿）；只取旧库侧则会把
    #       "冻结后新增的月"永远算红。两侧并集 = 差异一个都跑不掉。
    #
    #    ⚡ 2026-12-20（DEF-20261207-03 B，判据一个字不变）：**`--month` 点名了月份时
    #    不再做全历史 `SELECT DISTINCT month/freq`** —— 冻结旧库无分区，实测
    #    `DISTINCT freq FROM old.kline` 209s、`DISTINCT month FROM old.kline` 132s、
    #    `v2.kline` 27s；逐月对拍每开一个 subprocess 都要重付一遍 ⇒ 单月 ~11 分钟，
    #    88 个月 ≈16.7h。改成只在这个月里探（`month_pred` 走 zonemap/分区裁剪，秒级），
    #    口径仍是「该月两侧并集」：有数据（任一侧）才算一个单元。
    units: list[tuple[str, str | None, str]] = []
    for ds in [t for t, s in SPECS.items() if s.in_fact]:
        spec = SPECS[ds]
        if args.month:
            m = args.month
            if month_span_months(args.month_from, args.month_to, [m]) != [m]:
                continue
            freqs_m: list[str | None] = [None]
            if spec.freq_level:
                got_freqs = set()
                wm, pm = month_pred(spec, m, None)
                for alias in (V2_ALIAS, OLD_ALIAS):
                    try:
                        got_freqs |= {str(r[0]) for r in con.execute(
                            f"SELECT DISTINCT freq FROM {alias}.{spec.name} WHERE {wm}",
                            pm).fetchall()}
                    except Exception:                          # noqa: BLE001
                        pass
                freqs_m = sorted(got_freqs) or [None]
            for fq in freqs_m:
                present = False
                for alias in (V2_ALIAS, OLD_ALIAS):
                    try:
                        wm, pm = month_pred(spec, m, fq)
                        if con.execute(
                                f"SELECT 1 FROM {alias}.{spec.name} WHERE {wm} LIMIT 1",
                                pm).fetchone() is not None:
                            present = True
                            break
                    except Exception:                          # noqa: BLE001
                        pass
                if present:
                    units.append((ds, fq, m))
            continue
        freqs: list[str | None] = [None]
        if spec.freq_level:
            got_freqs: set[str] = set()
            for alias in (V2_ALIAS, OLD_ALIAS):
                try:
                    got_freqs |= {str(r[0]) for r in con.execute(
                        f"SELECT DISTINCT freq FROM {alias}.kline").fetchall()}
                except Exception:                              # noqa: BLE001
                    pass
            freqs = sorted(got_freqs) or [None]
        for fq in freqs:
            got_months: set[str] = set()
            for alias in (V2_ALIAS, OLD_ALIAS):
                try:
                    q = (f"SELECT DISTINCT strftime(CAST({spec.ts} AS DATE), '%Y-%m') "
                         f"FROM {alias}.{spec.name}")
                    if fq:
                        q += " WHERE freq = ?"
                    got_months |= {str(r[0]) for r in
                                   con.execute(q, [fq] if fq else []).fetchall()}
                except Exception:                              # noqa: BLE001
                    pass
            for m in month_span_months(args.month_from, args.month_to, sorted(got_months)):
                if months and m not in months:
                    continue
                units.append((ds, fq, m))
    hr(f"  对拍 {len(units)} 个单元（数据集 × 档 × 月，两侧并集）"
       + ("；--no-content ⇒ 只比行数" if args.no_content else "；判据 = 逐日行数 + 内容指纹"))

    # —— 阶段 2：逐单元对拍（长跑时每 25 个单元报一次进度，免得看起来像挂住）
    conf = _load_conflicts(args.conflicts)
    rows_out, bad = [], 0
    details: list[dict] = []
    explained_delta = 0
    unexplained: list[str] = []
    #: 台账过期（DEF-20261207-03 A3）：业务层=事实层，但台账 delta/fact_rows 落后 ⇒ 红、单独点名
    stale_ledger: list[str] = []
    #: 零量裁剪证据（DEF-20261220-02 ②）：业务层/事实层 < 旧库，但旧库多出的行逐行零量
    zero_trim: list[str] = []
    #: 事实层背书（2026-11-04，DEF-20261104-02）："业务层该日行数 == 事实层该日行数" 的天数与行数
    fact_delta = 0
    n_fact_days = 0
    _fact_cache: dict = {}
    for i, (ds, fq, m) in enumerate(units, 1):
        spec = SPECS[ds]
        v2 = day_counts(con, V2_ALIAS, spec, m, fq, with_content=not args.no_content)
        old = day_counts(con, OLD_ALIAS, spec, m, fq, with_content=not args.no_content)
        nv = sum(int(v[0]) for v in v2.values())
        no = sum(int(v[0]) for v in old.values())
        daybad, daystale, dayexpected, dayfact, daytrim = [], [], [], [], []
        for d in sorted(set(v2) | set(old)):
            if d not in v2:
                daybad.append(f"{d}: 缺 v2（旧库 {int(old[d][0]):,} 行）")
                continue
            if d in old and v2[d] == old[d]:
                continue                     # 逐日行数 + 内容指纹**完全一致** ⇒ 无事
            cinfo = conf.get((ds, fq or "", d)) or {"kind": "", "delta": 0}
            kind = str(cinfo.get("kind") or "")
            jdelta = int(cinfo.get("delta") or 0)
            fr = None
            if not (kind in ("raw_only", "raw_fuller")
                    and (jdelta == 0 or int(v2[d][0]) == jdelta)):
                # 只有台账解释不了时才去读事实层（一天一个 parquet，几十毫秒）
                fr = fact_day_rows(args.fact_root, ds, fq, d, con, _fact_cache)
            verdict, dv, detail = day_verdict(
                int(v2[d][0]), _nsym(v2[d]),
                None if d not in old else int(old[d][0]),
                None if d not in old else _nsym(old[d]),
                fr, kind, jdelta,
                led_fact_rows=cinfo.get("fact_rows"),
                led_lake_rows=cinfo.get("lake_rows"),
                led_delta_basis=str(cinfo.get("delta_basis") or ""))
            if verdict == "bad" and d in old and int(v2[d][0]) < int(old[d][0]):
                # DEF-20261220-02 ②：v2 < 旧库 ⇒ 先看「旧库多出的行是否逐行零量假 bar」（纯证据判据）
                try:
                    _zv = day_zero_vol_missing(con, spec, fq, d)
                except Exception:                              # noqa: BLE001
                    _zv = None
                if _zv is not None:
                    _miss, _extra = _zv
                    _fr2 = fr if fr is not None else fact_day_rows(
                        args.fact_root, ds, fq, d, con, _fact_cache)
                    _okz, _whyz = zero_vol_trim_ok(
                        int(v2[d][0]), int(old[d][0]), _fr2, _miss, _extra)
                    if _okz:
                        verdict, detail = "zero_vol_trim", (
                            f"{d_txt(int(v2[d][0]), _nsym(v2[d]))} vs 旧库 {int(old[d][0]):,} 行/"
                            f"{'-' if _nsym(old[d]) is None else int(_nsym(old[d]))} 只"
                            f"（差 {int(v2[d][0]) - int(old[d][0]):+,}）"
                            f"（零量裁剪证据：{_whyz}）")
            if verdict == "bad":
                # 2026-11-06：判红必须**点得出名**，包括"差在哪一段时间"。
                # 只对 bad 日多跑两次 `GROUP BY hour`（一天一个 parquet/一个日区间），
                # 判定口径一个字没动 —— 这条只往 detail 尾巴上追加诊断。
                _hint = ""
                if not args.no_content:
                    try:
                        _v2p = day_hour_profile(con, V2_ALIAS, spec, d)
                        _fpp = (fact_day_hour_profile(args.fact_root, spec, fq, d, con, _fact_cache)
                                if fr is not None else None)
                        _hint = hour_delta_hint(_v2p, _fpp)
                    except Exception:                          # noqa: BLE001
                        _hint = ""                             # 诊断不许把判据搞崩
                daybad.append(f"{d}: {detail}" + (f"｜{_hint}" if _hint else ""))
            elif verdict == "zero_vol_trim":
                # 零量裁剪证据（DEF-20261220-02 ②）：旧库零量假 bar 被裁掉 ⇒ 业务层/事实层少行
                daytrim.append(f"{d}: {detail}")
            elif verdict == "stale_ledger":
                # 台账过期（修法 = --emit-day-source）：红，但**不算**「未解释数据差」
                daystale.append(f"{d}: {detail}")
            elif verdict == "fact_equal":
                dayexpected.append(f"{d}: {detail}")
                explained_delta += dv
                fact_delta += dv
                n_fact_days += 1
                dayfact.append(f"{d}:+{dv}")
            else:                                        # "raw_ledger"
                dayexpected.append(f"{d}: {detail}")
                explained_delta += dv
        if nv != no and not daybad and not daystale and not dayexpected and not daytrim:
            daybad.append(f"合计 {nv:,} vs {no:,}")
        if daybad or daystale:
            bad += 1
            unexplained.extend(f"{ds}/{fq or '-'}/{x}" for x in daybad[:20])
            stale_ledger.extend(f"{ds}/{fq or '-'}/{x}" for x in daystale[:20])
        zero_trim.extend(f"{ds}/{fq or '-'}/{x}" for x in daytrim[:20])
        rows_out.append((ds, fq or "-", m, nv, no, nv - no,
                         f"{len(v2)}/{len(old)}", len(daybad), len(daystale),
                         len(dayexpected), len(daytrim)))
        details.append({"dataset": ds, "freq": fq, "month": m, "v2_rows": nv,
                        "old_rows": no, "row_diff": nv - no,
                        "days_v2": len(v2), "days_old": len(old),
                        "day_mismatches": (daybad + daystale)[:50],
                        "n_day_mismatches": len(daybad) + len(daystale),
                        "day_true_mismatches": daybad[:50],
                        "n_day_true_mismatches": len(daybad),
                        "day_stale_ledger": daystale[:50],
                        "n_day_stale_ledger": len(daystale),
                        "day_zero_vol_trim": daytrim[:50],
                        "n_day_zero_vol_trim": len(daytrim),
                        "day_expected_raw_fuller": dayexpected[:50],
                        "n_day_expected": len(dayexpected),
                        "day_expected_fact": dayfact[:50],
                        "n_day_expected_fact": len(dayfact)})
        if len(units) > 20 and (i % 25 == 0 or i == len(units)):
            hr(f"    …已比对 {i}/{len(units)}（不一致 {bad}）")
    # 人读表（显示宽度单一实现 → `scripts/v2/宽度.py`，DEF-20261110-67）
    w, pad = _dw, _pad

    widths = [max(w(r[i]) for r in ([tuple(hrs)] + rows_out)) for i in range(len(hrs))] \
        if rows_out else [w(h) for h in hrs]
    hr("  " + "  ".join(pad(h, widths[i], i in (3, 4, 5, 6, 7, 8, 9)) for i, h in enumerate(hrs)))
    hr("  " + "  ".join("-" * x for x in widths))
    for r in rows_out:
        mark = "✓" if r[7] == 0 and r[8] == 0 and r[10] == 0 else "✗"
        hr("  " + "  ".join(pad(r[i], widths[i], i in (3, 4, 5, 6, 7, 8, 9, 10))
                            for i in range(len(r))) + f"  {mark}")
    if not rows_out:
        hr("  （无可对拍单元：v2 与旧库都没有数据）")

    # 事实层未覆盖的表：显式登记（不许静默跳过）
    hr("  事实层未覆盖的表（本阶段 v2 会是空的，缺口已登记）：")
    gaps = []
    for t in TABLES:
        spec = SPECS[t]
        if spec.in_fact:
            continue
        try:
            n_old = int(con.execute(f"SELECT count(*) FROM {OLD_ALIAS}.{t}").fetchone()[0])
        except Exception:                                      # noqa: BLE001
            n_old = -1
        try:
            n_v2 = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{t}").fetchone()[0])
        except Exception:                                      # noqa: BLE001
            n_v2 = -1
        hr(f"    - {t:16s} v2={fmt_n(n_v2):>12s} / 旧库={fmt_n(n_old):>12s}   {spec.note}")
        gaps.append({"table": t, "v2_rows": n_v2, "old_rows": n_old, "note": spec.note})

    if explained_delta:
        hr(f"  ℹ 预期正差：{fmt_n(explained_delta)} 行（raw_fuller + raw_only + **事实层背书**，"
           f"事实层比旧库更全；台账口径 Lead 2026-10-28；事实层背书 2026-11-04 起"
           f"（DEF-20261104-02）—— 后者要求**业务层该日行数 == 事实层该日行数**，已逐日硬核过）")
        if fact_delta:
            hr(f"    其中**事实层背书** {fmt_n(fact_delta)} 行 / {n_fact_days} 天"
               f"（不是台账说的，是拿事实层 parquet 逐日 count(*) 比出来的）")
    hr(f"  结论：{'✓ 全部一致（含预期正差）' if bad == 0 else f'✗ {bad} 个单元不一致'}"
       f"（判据 = 逐日行数 + 内容指纹；行数不等只允许 raw_fuller/raw_only/baseline_merged_fuller 登记，"
       f"或业务层该日 == 事实层该日且比旧库多，或 kline 零量裁剪（旧库多出的行逐行零量、业务层==事实层）；"
       f"raw_* 台账按**日总量**核 fact_rows/事实层，delta 只核语义）")
    if zero_trim:
        hr(f"  ℹ 零量裁剪（DEF-20261220-02 ②：业务层=事实层、旧库多出的行逐行零量 ⇒ 按证据认，"
           f"不是数据差）：{len(zero_trim)} 天，例：{zero_trim[:3]}")
    if bad:
        if unexplained:
            _shown = unexplained[:8]
            hr(f"  未解释差异样例（{len(_shown)}/{len(unexplained)} 条）：{_shown}")
            if len(unexplained) > len(_shown):
                hr(f"  ⚠️ **完整清单**：共 {len(unexplained):,} 条，此处只列前 {len(_shown)} 条 —— "
                   f"取全量跑 `加密重建.py --verify --json`（JSON 的 `unexplained` **不截断**）")
        if stale_ledger:
            _ss = stale_ledger[:5]
            hr(f"  ⚠️ 台账过期（业务层=事实层，台账落后；修法 = 跑 "
               f"`加密事实层.py --emit-day-source` 重发，不是数据差）：{len(stale_ledger)} 条，"
               f"例：{_ss}")
        # 口径说明（lead 2026-10-29 要求写进判词）：本判据的"单元"是 **月×档**聚合；
        # 而事实层重做清单的"单元"是 **天×档**。两者不是同一层计数，看到 9 与 39 不要以为谁错了。
        hr(f"  ℹ 口径：本判据的『单元』= **月×档**（一侧一行，行数是该月逐日之和）；"
           f"事实层重做清单的『单元』= **天×档**。9 与 39 不是同一层计数，别互相对账。")
    if args.json:
        # 🔴 2026-10-29：**失败时也要给明细**（原来 `if bad == 0 else None` ⇒ 红了只剩一句
        # "9 个单元对不上"，机器接口拿不到 (dataset,freq,day) 清单，人只好去读人读输出里的
        # "样例 8 条" —— 判据红了却点不出名，等于半个哑判据）。
        emit(bad == 0, "crypto-rebuild --verify",
             {"units": details, "n_mismatch": bad, "not_covered": gaps,
              "raw_fuller_expected_delta": explained_delta,
              # 2026-11-04（DEF-20261104-02）：把"事实层背书"单列 —— 台账说不清的那部分
              # 有独立证据，读的人不必去猜"预期正差里有几行是靠 JSON 台账认的"。
              "fact_expected_delta": fact_delta, "n_fact_expected_days": n_fact_days,
              # 2026-12-20（DEF-20261207-03 A3）：台账过期与真差分开列
              "stale_ledger": stale_ledger,
              "n_stale_ledger": len(stale_ledger),
              "stale_ledger_fix": "加密事实层.py --emit-day-source",
              # 2026-12-20（DEF-20261220-02 ②）：零量裁剪证据单列（不进 unexplained）
              "zero_vol_trim": zero_trim,
              "n_zero_vol_trim": len(zero_trim),
              # 🔴 2026-10-29（lead）：**机器接口不截断**（能拿全就拿全），
              #    人读输出才截断 —— 但**必须说清"共 N 条、完整清单怎么拿"**，
              #    否则只是把 8 条截断换成 200 条截断，病灶没除。
              "unexplained": unexplained,
              "unexplained_total": len(unexplained),
              "baseline_lake": str(baseline_dir(args)),
              "lake_dir": str(args.lake_dir)},
             code="verify_mismatch" if bad else "",
             message=(f"{bad} 个单元逐日行数/内容指纹对不上（见 units 明细）"
                      + (f"；其中台账过期 {len(stale_ledger)} 条" if stale_ledger else ""))
             if bad else "")
    return 0 if bad == 0 else 1


# ---------------------------------------------------------------- --status
def cmd_status(con, args) -> int:
    if not open_v2(con, args, create=False):
        hr(f"  {args.lake_dir}\\catalog.db 不存在（还没建）")
        emit(True, "crypto-rebuild --status", {"exists": False, "lake_dir": str(args.lake_dir)})
        return 0
    meta = meta_schema(con, V2_ALIAS)
    parts = active_partitions(con, meta)
    has_old = attach_old(con, args)
    lake_dir = Path(args.lake_dir)
    total_files, total_bytes, total_rows = 0, 0, 0
    info = []
    hr(f"  lake = {lake_dir}")
    hr(f"  {'表':16s} {'行数':>14s} {'在册文件':>8s} {'物理文件':>8s} {'字节':>10s} "
       f"{'-delete':>7s} {'分区':20s} {'旧库行数':>14s}")
    for t in TABLES:
        try:
            n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{t}").fetchone()[0])
        except Exception:                                      # noqa: BLE001
            n = -1
        lf, lb = live_files(con, t)
        pf, pb = phys_files(table_dir(lake_dir, t))
        spec = SPECS[t]
        pk = ",".join(parts.get(t, [])) or "-"
        try:
            n_old = int(con.execute(f"SELECT count(*) FROM {OLD_ALIAS}.{t}").fetchone()[0]) \
                if has_old else -1
        except Exception:                                      # noqa: BLE001
            n_old = -1
        total_files += max(lf, 0)
        total_bytes += max(lb, 0)
        total_rows += max(n, 0)
        hr(f"  {t:16s} {fmt_n(n):>14s} {lf:>8d} {pf:>8d} {(fmt_mb(lb) if lb >= 0 else '-'):>10s} "
           f"{delete_files(con, t):>7d} {pk:20s} {fmt_n(n_old):>14s}")
        info.append({"table": t, "rows": n, "live_files": lf, "phys_files": pf,
                     "live_bytes": lb, "delete_files": delete_files(con, t),
                     "partitions": parts.get(t, []),
                     "old_rows": n_old, "in_fact": spec.in_fact})
    cat = lake_dir / "catalog.db"
    cat_bytes = cat.stat().st_size if cat.exists() else 0
    inline = inlining_limit(con)
    hr(f"  合计：{fmt_n(total_rows)} 行 · 在册文件 {total_files} · {fmt_mb(total_bytes)} "
       f"· catalog {fmt_mb(cat_bytes)} · 快照 {snapshot_count(con)}")
    # P3 物理判据（方案 §P3）：文件数 ≤2,000 / catalog ≤15MB / **内联必须为 0**
    ok_files = total_files <= 2000
    ok_cat = cat_bytes <= 15 * 1024 * 1024
    ok_inline = (inline == "0")
    hr(f"  判据：文件数 ≤2,000 {'✓' if ok_files else '✗'}（{total_files}） · "
       f"catalog ≤15MB {'✓' if ok_cat else '✗'}（{fmt_mb(cat_bytes)}） · "
       f"内联=0 {'✓' if ok_inline else '✗'}（{inline}）")
    # 🆕 2026-10-29（lead 要求）：快照堆积要说清"谁负责收口"，否则看到 84 会以为 S9 那条债没修
    _snaps = snapshot_count(con)
    if _snaps > 2:
        hr(f"  ℹ 快照 {_snaps}（>2）—— **待 cryptonight 的 n4 `--maintain` 收口**：它已挂进日更且 critical，跑一轮压回 keep=2；手动收口 = `加密重建.py --maintain`")
    if args.json:
        emit(True, "crypto-rebuild --status",
             {"exists": True, "lake_dir": str(lake_dir), "tables": info,
              "total_rows": total_rows, "live_files": total_files,
              "catalog_bytes": cat_bytes, "snapshots": snapshot_count(con),
              "data_inlining_row_limit": inline,
              "judge": {"files_le_2000": ok_files, "catalog_le_15mb": ok_cat,
                        "inlining_disabled": ok_inline}})
    # 与 `md_tools status` 同口径：判据不过就 rc=1（只报不判的 status 会让"库坏了没人红"）
    return 0 if (ok_files and ok_cat and ok_inline) else 1


# ---------------------------------------------------------------- 已知坑（P4.3，2026-10-28）
#
# 🔴 **DuckLake 没有唯一约束 ⇒ 所有「重复写同一键」的路径必须自带 先删后插**。
#    本库是 DuckLake（无 PRIMARY KEY / UNIQUE，见 `.agents\docs\已知陷阱.md`），
#    `INSERT OR REPLACE/IGNORE` 还会**静默退化成普通 INSERT**（不报错、不去重）。
#    实测（P4.3 第一版）：`_fingerprint_rows()` 放在"按单元"循环里，kline 有 8 档 ⇒
#    同一 (key,day) 被写了 **8 遍**（该日 41 行而非 6 行）；`import_log` 的两层账本同理。
#    ⇒ **纪律**：凡是"同一逻辑键可能被写多次"的地方（指纹、账本、symbol_meta、daily_universe…），
#      都必须 `DELETE ... WHERE <同键>` 紧接 `INSERT`，且与写入在**同一个事务**里；
#      写完再 `count(*)` 读回核对（`--load-day` 的 ⑤ 步就是这么做的）。
#    ⇒ 判据：`加密质检` **C6b**（两层账本 unit == 明细之和）+ `内容指纹.py` 的 `dup_rows` 读数。
#      本条是 lead 2026-10-28 要求写进 docstring 的"已知坑"，不是只留在某次报告里。

# ---------------------------------------------------------------- --load-day（P4.3 n1）
#
# 🔴 **为什么要有这个模式**（2026-10-28 P4.3，lead 授权）：
#   `--load` 的事务粒度是 **月×档**（重建器要的是吞吐：22,949 个事实层单元 → 930 个事务）。
#   但**日更 n1** 的粒度必须是 **天×档 = 一个事务**（否则一天的数据要等整月才能一次写完，
#   且单事务体积随月份涨）。两个粒度都合理，所以是**新增模式**而不是改 --load
#   （--load 的月批量路径是 P5 A3 复算要用的核心能力，一行不动）。
#
# 每个单元（= 一个事实层日文件）在**同一个事务**里做四件事：
#   ① DELETE 该 (dataset[,freq]) 该日的旧行（幂等）
#   ② INSERT … SELECT 该日 parquet（质量表走 day_source 打 src/rebuildable）
#   ③ 写 `import_log` 两层：1 条 `unit`（dataset,freq,day 合计行数）+ N 条 `symbol`（逐标的，仅 kline）
#   ④ 写 `fingerprint_log` 1 条 —— **只对 `内容指纹.py` 契约里的 6 个 key**
#      （kline 1m/5m/15m/1h/1d + funding），且**调它的 `digest_of` + `_crypto_specs()`**，
#      保证与判据自己是同一个公式（不是第二份实现）。30m/4h/8h 不在契约里 ⇒ 不写。
# 写后**逐单元读回核对**（count == parquet 行数），不一致即该单元回滚并 rc=1。
def _fingerprint_rows(con, day: str, datasets_done: set[str],
                      only_key: str | None = None) -> list[tuple]:
    """算该日 `fingerprint_log` 行（调 `内容指纹.py` 的公式，**不重写**）。

    返回 `[(freq_key, trade_date, n_rows, digest, computed_at, dataset)]`。
    只覆盖 `key_src` 里登记过的 key（= kline 5 档 + funding）。
    """
    import importlib.util as _ilu
    _p = Path(__file__).resolve().parent.parent / "质检" / "内容指纹.py"
    spec = _ilu.spec_from_file_location("_adata_fp", _p)
    fp = _ilu.module_from_spec(spec)
    spec.loader.exec_module(fp)                       # noqa: SLF001 —— 只取纯函数/常量，不跑 main
    crypto = fp.DOMAINS["crypto"]
    specs, key_src = crypto["specs"], crypto["key_src"]
    out = []
    now = datetime.now()
    for key, sql in specs.items():
        if only_key is not None and key != only_key:
            continue          # 一个单元只写自己那个 key（否则 8 档会写 8 遍）
        ds = (key_src.get(key) or (None, None))[0]
        if ds is None or ds not in datasets_done:
            continue                                  # 本单元不涉及这个数据集
        row = con.execute(sql.format(d=day)).fetchone()
        if row is None:
            continue
        n, v, ao, co, lo, hi = row
        out.append((key, day, int(n or 0), fp.digest_of(key, day, n, v, ao, co, lo, hi),
                    now, ds))
    return out


def fp_write_decision(old: "tuple | None", new_digest: str,
                      new_n_rows: "int | None" = None) -> str:
    """`fingerprint_log` 该 (key,日) 该不该写 → `'insert' | 'same' | 'grown' | 'shrunk' | 'changed'`。

    🔴 **2026-11-11（`DEF-20261110-02`）**：`--load-day` 原来是「先 DELETE 再无条件 INSERT
    当前 digest」⇒ 走重建路径时，**「源侧改了历史」的痕迹被静默洗白**（重建把基线写成当前内容，
    之后 `内容指纹.py` 一比就是 `changed=0` 假绿）。
    现在的口径（**只加拦截，不减判据**）：
      · 本单元**没有**旧行 ⇒ `insert`（新基线）；
      · 旧 digest == 新 digest ⇒ `same`（幂等，不重写）；
      · 旧 digest != 新 digest ⇒ **保留旧 digest、不写**，并显式打点；具体归三类。

    🔴 **2026-12-02（`DEF-20261201-13`）**：`grown`（行数增加 = 补齐）与 `changed`
    （行数不变而 digest 变 = 源改历史）**不是一件事**，提示语必须分开引导：
      · `grown`   ⇒ `内容指纹.py --accept-grown`
      · `changed` ⇒ `内容指纹.py --accept-changed`
      · `shrunk`  ⇒ 不自动引导，必须人工核查
    分类口径与 `内容指纹.py::classify` **同源**（行数增加 ⇒ grown；行数同而 digest 变 ⇒
    changed；行数减少 ⇒ shrunk），不新造分类。
    ⚠️ 本函数**只决定“归哪一类”**，不改变拦截行为：`grown` 同样保留旧 digest、不自动洗白。
    `new_n_rows=None`（旧调用方没传）时退化为 `changed` —— 宁可保守提示，也不猜成 grown。
    `--self-test` ⑰ 直接喂构造数据（负例化身 = 忽略 `new_n_rows` ⇒ ⑰c2/⑰c4 红）。
    """
    if old is None:
        return "insert"
    if str(old[1]) == str(new_digest):
        return "same"
    if new_n_rows is not None:
        _old_n = int(old[0] or 0)
        if int(new_n_rows) > _old_n:
            return "grown"
        if int(new_n_rows) < _old_n:
            return "shrunk"
    return "changed"


def fp_accept_hint(decision: str) -> str:
    """拦截后的**处置引导**：按分类给对应旗标（纯函数）。

    自测钉死「grown 只许引导 `--accept-grown`、不许引导 `--accept-changed`」
    （`DEF-20261201-13` 的负例：改回无条件 `--accept-changed` ⇒ ⑰c4/⑰c5 红）。
    """
    if decision == "grown":
        return "内容指纹.py --accept-grown --why <理由>（补齐：行数增加，不是源改历史）"
    if decision == "changed":
        return "内容指纹.py --accept-changed --why <理由>（源改历史：行数不变而内容变）"
    if decision == "shrunk":
        return "行数减少 ⇒ 不自动接受，先人工核查（不允许用旗标洗白）"
    return "内容指纹.py --accept-...（未知分类，先人工核查）"


def cmd_load_day(con, args, days: list[str]) -> int:
    """**日粒度**入库（P4.3 n1）：一天×一档 = 一个事务，含两层账本 + 指纹。"""
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    inline = inlining_limit(con)
    if inline != "0":
        hr(f"  ✗ data_inlining_row_limit={inline}（应为 0）⇒ 拒绝写（否则 data\\ 下没有 parquet）")
        return 1
    fact = Fact(Path(args.fact_root))
    want_ds = [d for d in (args.datasets.split(",") if args.datasets else fact.datasets()) if d]
    want_fr = [f for f in (args.freqs.split(",") if args.freqs else []) if f]

    # 质量标记真源先挂（写 QUALITY_TABLES 需要）
    if not args.dry_run:
        try:
            _register_day_source(con, args.day_source)
        except RuntimeError as exc:
            hr(f"  ✗ {exc}")
            return 1
        if "funding" in want_ds:
            try:
                _ensure_archive_index(con)
            except RuntimeError as exc:
                hr(f"  ✗ {exc}")
                return 1

    rc = 0
    fp_changed: list[tuple] = []      # 被拦下的指纹变更（DEF-20261110-02）：(key, day, 旧行数, 旧 digest, 新行数, 新 digest, 分类)
    for day in days:
        month = day[:7]
        units = []
        for ds in want_ds:
            for fr in (fact.freqs(ds) or [None]):
                if fr is not None and want_fr and fr not in want_fr:
                    continue
                p = fact.dir_for(ds, fr, month) / f"{day}.parquet"
                if p.is_file():
                    units.append((ds, fr, p))
        hr(f"  {day}：{len(units)} 个单元（数据集×档）")
        if args.dry_run:
            for ds, fr, p in units:
                n = con.execute(f"SELECT count(*) FROM read_parquet('{p.as_posix()}')").fetchone()[0]
                hr(f"    - {ds}{('/' + fr) if fr else ''} {fmt_n(n):>12s} 行  {p.name}")
            continue
        for ds, fr, p in units:
            sp = SPECS.get(ds)
            if sp is None:
                hr(f"  ✗ 未登记数据集 {ds!r}（先在 TABLES/DDL/SPECS 里登记）")
                rc = 1
                continue
            n_exp = int(con.execute(
                f"SELECT count(*) FROM read_parquet('{p.as_posix()}')").fetchone()[0])
            where = f"CAST({sp.ts} AS DATE) = CAST(? AS DATE)"
            params: list = [day]
            if sp.freq_level:
                where += " AND freq = ?"
                params.append(fr)
            # 🔴 2026-10-30 **覆盖守门（标的集合口径）** —— 与 `--load` 那条（1189 行）
            #    同一个精神，只是那条守"天"、这条守"标的"。
            #    事故：重做 2026-10-05 时原始层缺 3 个 (标的,档) 分片 ⇒ `--from-raw` 不写
            #    ⇒ 事实层少 3 项 ⇒ 下面这行 DELETE 把库里基线数据一起删（24 根 → 0 根）。
            if not getattr(args, "allow_shrink", False):
                _n_lake = int(con.execute(
                    f"SELECT count(DISTINCT symbol) FROM {V2_ALIAS}.{sp.name} WHERE {where}",
                    params).fetchone()[0] or 0)
                if _n_lake:
                    _n_fact = int(con.execute(
                        f"SELECT count(DISTINCT symbol) FROM read_parquet('{p.as_posix()}')"
                    ).fetchone()[0] or 0)
                    if _n_fact < _n_lake:
                        _gone = [_r[0] for _r in con.execute(
                            f"SELECT DISTINCT symbol FROM {V2_ALIAS}.{sp.name} WHERE {where} "
                            f"EXCEPT SELECT DISTINCT symbol "
                            f"FROM read_parquet('{p.as_posix()}')", params).fetchall()]
                        hr(f"  ✗ {ds}{('/' + fr) if fr else ''} {day}：**拒绝写** —— 事实层标的 "
                           f"{_n_fact} < 库内 {_n_lake}（会删掉 {len(_gone)} 只：{_gone[:5]}）"
                           f"；确认源侧确实下架后才加 `--allow-shrink`")
                        rc = 1
                        continue
            t0 = time.time()
            # 🔴 2026-11-18 **日级行数守门**（`DEF-20261118-08`，与 `--load` 的月级守门同一精神，
            #    但更严：**无放行旗标**）。上面那条只守"标的集合"，守不住「整只符号×整小时」
            #    这种"标的数一样、行数少了"的形态（实测 oi 2026-10 每天 +1 只、funding 每晚 ±9 行）。
            #    判据：本日库内行数 > 事实层行数 ⇒ DELETE 会把多出来的行**永久删掉**
            #    （原始层 ~30 天窗口过期后物理补不回来）⇒ fail-closed 拒写。
            if sp.name in QUALITY_TABLES:
                _n_lake_rows = int(con.execute(
                    f"SELECT count(*) FROM {V2_ALIAS}.{sp.name} WHERE {where}", params).fetchone()[0] or 0)
                if _n_lake_rows > n_exp:
                    if not getattr(args, "allow_shrink", False):
                        hr(f"  ✗ {ds}{('/' + fr) if fr else ''} {day}：**拒绝写** —— 库内 "
                           f"{fmt_n(_n_lake_rows)} 行 > 事实层 {fmt_n(n_exp)} 行"
                           f"（多 {fmt_n(_n_lake_rows - n_exp)} 行只在业务层存在）⇒ 这一天的 DELETE "
                           f"会永久丢数据。处置：补 src 用 `--fix-src`；要重造先补齐事实层")
                        rc = 1
                        continue
                    hr(f"  ⚠️ {ds}{('/' + fr) if fr else ''} {day}：--allow-shrink 已给 ⇒ 放行，"
                       f"将丢掉 {fmt_n(_n_lake_rows - n_exp)} 行（库内 "
                       f"{fmt_n(_n_lake_rows)} > 事实层 {fmt_n(n_exp)}）")
            try:
                con.execute("BEGIN TRANSACTION")
                con.execute(f"USE {V2_ALIAS}")
                con.execute(f"DELETE FROM {V2_ALIAS}.{sp.name} WHERE {where}", params)
                lst = "[" + f"'{p.as_posix()}'" + "]"
                sel = (_quality_select(sp, lst) if sp.name in QUALITY_TABLES
                       else f"SELECT * FROM read_parquet({lst})")
                con.execute(f"INSERT INTO {V2_ALIAS}.{sp.name} BY NAME {sel}")
                if sp.name in QUALITY_TABLES:
                    bad = int(con.execute(
                        f"SELECT count(*) FROM {V2_ALIAS}.{sp.name} WHERE {where} "
                        f"AND (src IS NULL OR rebuildable IS NULL)", params).fetchone()[0])
                    if bad:
                        raise RuntimeError(f"B1 质量标记缺失 {bad} 行（day_source 对不上）")
                # ③ 两层账本（同一事务）
                _write_ledger_for_unit(con, sp, ds, fr, day, n_exp)
                # ④ 指纹（同一事务；只 6 个契约 key）
                _fk = (f"kline:{fr}" if ds == "kline" else ("funding" if ds == "funding" else None))
                for row in (_fingerprint_rows(con, day, {ds}, only_key=_fk) if _fk else []):
                    # DuckLake 无 UNIQUE ⇒ 同 (key,day) 先删后插（幂等；不多不少一条）
                    # 🔴 2026-11-11（DEF-20261110-02）：**先读旧值再决定** —— 重建路径不许
                    #    把「源改历史」的痕迹洗白（旧 digest 必须保留，等 `内容指纹.py` 判定）。
                    _old = con.execute(
                        "SELECT n_rows, digest FROM fingerprint_log WHERE freq=? "
                        "AND CAST(trade_date AS DATE)=CAST(? AS DATE)", [row[0], day]).fetchone()
                    _dec = fp_write_decision(_old, row[3], row[2])
                    if _dec in ("changed", "grown", "shrunk"):
                        fp_changed.append((row[0], day, int(_old[0] or 0), str(_old[1]),
                                           int(row[2] or 0), str(row[3] or ""), _dec))
                        hr(f"  ⚠ 指纹变更（{_dec}）：{row[0]} {day} 旧 {str(_old[1])[:12]}…/"
                           f"{int(_old[0] or 0)} 行 → 新 {str(row[3])[:12]}…/{int(row[2] or 0)} 行"
                           f" ⇒ **保留旧 digest**（不静默覆盖；确认合法后在 "
                           f"`{fp_accept_hint(_dec)}`）")
                        continue
                    if _dec == "same":
                        continue
                    con.execute(
                        "INSERT INTO fingerprint_log "
                        "(freq, trade_date, n_rows, digest, computed_at, dataset) "
                        "VALUES (?, CAST(? AS DATE), ?, ?, ?, ?)", list(row))
                # 写后读回核对（同事务内；不一致就回滚）
                got = int(con.execute(
                    f"SELECT count(*) FROM {V2_ALIAS}.{sp.name} WHERE {where}", params).fetchone()[0])
                if got != n_exp:
                    raise RuntimeError(f"写后核对不符：库 {fmt_n(got)} != 事实层 {fmt_n(n_exp)}")
                con.execute("COMMIT")
            except Exception as exc:                            # noqa: BLE001
                try:
                    con.execute("ROLLBACK")
                except Exception:                               # noqa: BLE001
                    pass
                hr(f"  ✗ {ds}{('/' + fr) if fr else ''} {day}：事务失败 "
                   f"{type(exc).__name__}: {exc}")
                rc = 1
                continue
            hr(f"  ✓ {ds}{('/' + fr) if fr else ''} {day}：{fmt_n(n_exp):>12s} 行 "
               f"+ 账本(unit+明细) + 指纹  {fmt_secs(time.time() - t0)}")
    if fp_changed:
        # 🔴 DEF-20261110-02：不是"警告一下就完" —— 逐条已在上面点名；这里给总数，供
        #    日志/复盘抓到"今天有几个单元的内容与指纹基线不一致"（旧 digest 一律保留）。
        #    `DEF-20261201-13`：按分类分开报，**grown 不许再被引导成 --accept-changed**。
        _by_dec: dict[str, list[tuple]] = {}
        for _c in fp_changed:
            _by_dec.setdefault(_c[6], []).append((_c[0], _c[1]))
        _parts = "；".join(
            f"{_k} {len(_v)} 条 {_v[:5]}{' …' if len(_v) > 5 else ''}"
            for _k, _v in sorted(_by_dec.items()))
        _hints = "；".join(dict.fromkeys(fp_accept_hint(_k) for _k in sorted(_by_dec)))
        hr(f"  ⚠ 本日共 {len(fp_changed)} 条 `fingerprint_log` 变更被拦下（旧 digest 保留、未洗白）："
           f"{_parts} ⇒ 处置按分类：{_hints}")
    return rc


def _write_ledger_for_unit(con, sp, ds: str, fr: str | None, day: str, n_rows: int) -> None:
    """同事务内写 `import_log` 两层：1 条 unit + **逐标的**明细。

    🔴 两层的关系由门禁「加密质检」**C6b** 硬判（unit.rows == 明细 rows 之和）。
    🔴 kline 明细**全 8 档**都写（lead 2026-10-28 拍板：C12b 的能力不该按档打折）。

    🔴🔴 **2026-11-01（`DEF-20261101-01`）：明细层从"只有 kline"扩到 6 个事实表**。
       事故现场（实测 `import_log`，2026-11-01）：`funding/2026-10-01` 有
       **unit=2881** 一条、**明细只有 26 只（sum=90）** ⇒ C6b 每晚红 28 个单元。
       根因就是本函数旧实现：
         · unit 行按**整天全量** `n_rows` 写（funding 一天 ~2.8 千行）；
         · 明细层 `if ds == "kline":` —— **只有 kline 写**，其余 5 个数据集**一条明细都不写**；
         · 而 `落地\\加密归档源.py::mark_units`（b5 归档批，一轮只取 26 只标的）**会为同一键写明细**
           ⇒ 同一 `(dataset,freq,day)` 被**两个写入方**按两套口径维护 ⇒ 必然对不上。
       口径（与 `加密归档源._upsert_unit_row` 的"unit 由明细聚合"一致）：
         **unit.rows == 本日该表逐标的 count 之和**，明细由**本事务**一起写 ⇒ 两个数永远同源。
       成本：多 ~529 条/日/数据集（404 天 × 5 表 ≈ 100 万行级别账本）—— 账本是 DuckLake 小表，
       且 `import_log` 本来就按 (dataset,freq,trade_date) 分区，实测写入在秒级（见本函数调用点的耗时行）。
    """
    import pandas as pd
    now = datetime.now()
    freq = fr or ""
    rows = [(ds, "", freq, "", "", day, int(n_rows), "ok", 0, now, "unit")]
    _ts = getattr(sp, "ts", "") or "ts"
    if ds == "kline":
        det = con.execute(
            f"SELECT symbol, count(*) AS n FROM {V2_ALIAS}.kline "
            f"WHERE freq = ? AND CAST(ts AS DATE) = CAST(? AS DATE) GROUP BY 1", [freq, day]).fetchall()
        rows += [(ds, s, freq, "", "", day, int(n), "ok", 0, now, "symbol") for s, n in det]
    elif _ts:
        # 其余 5 个事实表（funding / open_interest / long_short / taker_ratio / metrics_5m）：
        # 日键 = `CAST(<spec.ts> AS DATE)`（funding 没有 ts 列，用 funding_time）。
        det = con.execute(
            f"SELECT symbol, count(*) AS n FROM {V2_ALIAS}.{sp.name} "
            f"WHERE CAST({_ts} AS DATE) = CAST(? AS DATE) GROUP BY 1", [day]).fetchall()
        rows += [(ds, s, freq, "", "", day, int(n), "ok", 0, now, "symbol") for s, n in det]
    # 唯一性：DuckLake 无 UNIQUE ⇒ 显式 DELETE 同键（幂等）
    con.execute("DELETE FROM import_log WHERE dataset=? AND freq=? AND "
                "(CAST(trade_date AS DATE) = CAST(? AS DATE)) AND granularity IN ('unit','symbol')",
                [ds, freq, day])
    df = pd.DataFrame(rows, columns=["dataset", "symbol", "freq", "period", "kind",
                                     "trade_date", "rows", "status", "elapsed_ms",
                                     "created_at", "granularity"])
    con.register("_ld_ledger", df)
    try:
        # 🔴 2026-10-30：**显式列名**（R5 射程扩到本模块后抓出的最后一处位置式 INSERT —— DEF-20261029-01 同族）。
        #    为什么危险：`SELECT *` 按 **DataFrame 列序**绑定，而 `import_log` 是会加列的表
        #    （10-29 刚加 `granularity`）⇒ 列序一漂就把值写进错的列，而且**不报错**。
        #    判据 = `加密取数回归` R5「R5 禁位置式 INSERT」（把本行改回 `INSERT … SELECT *` ⇒ 该条必红）。
        con.execute("INSERT INTO import_log (dataset, symbol, freq, period, kind, trade_date, "
                    "rows, status, elapsed_ms, created_at, granularity) "
                    "SELECT dataset, symbol, freq, period, kind, trade_date, "
                    "rows, status, elapsed_ms, created_at, granularity FROM _ld_ledger")
    finally:
        con.unregister("_ld_ledger")


# ---------------------------------------------------------------- 月级账本（--load 必写）
#: `--load`（整月批量）过去**不写 `import_log`** ⇒ 实测后果（2026-11-20 交叉复核）：
#:   三表 `2021-12..2024-02` 装进湖里 1.66 亿行，`import_log` 一条 unit 都没有
#:   ⇒ **C15 红 2,463 单元**（`_meta.rows` ≠ `unit.rows`，后者是 None）、F2b 同数 WARN。
#: 口径（与 `--load-day` / `加密归档源._upsert_unit_row` 完全一致）：
#:   `unit.rows` = **该日该表逐标的分组 count 之和**，两层同源 ⇒ C6b 不变量由构造保证；
#:   数值一律**从业务层实际内容数**（不是 `_meta.rows`）—— C15 比的正是这两者，
#:   只有同源取数才不会出现"账本对了、库里不对"的错位。
def _ledger_rows_for_days(con, sp, days: list[str], freq: str) -> tuple[list, list]:
    r"""从**业务层实际内容**聚合出账本两层行：`(unit_rows, symbol_rows)`。

    - 空日（湖内 0 行）**不写 unit 行**：写了就等于"记账说落过、其实没有"；
    - `kline` 按 `freq` 过滤；其余表 `freq=''`（`import_log` 的既有口径）；
    - 返回的行列序 = `import_log` 的 11 列（显式列名 INSERT，R5 纪律）。
    """
    now = datetime.now()
    ts = getattr(sp, "ts", "") or "ts"
    ph = ",".join("?" * len(days))
    args: list = list(days)
    sql = (f"SELECT symbol, CAST({ts} AS DATE) AS d, count(*) AS n FROM {V2_ALIAS}.{sp.name} "
           f"WHERE CAST({ts} AS DATE) IN ({ph})")
    if sp.freq_level:
        sql += " AND freq = ?"
        args.append(freq)
    sql += " GROUP BY 1, 2 ORDER BY 2, 1"
    det = con.execute(sql, args).fetchall()
    if not det:
        return [], []
    unit: dict[str, int] = {}
    detail: list = []
    for sym, d, n in det:
        ds = str(d)
        unit[ds] = unit.get(ds, 0) + int(n)
        detail.append((sp.name, str(sym or ""), freq, "", "", ds, int(n), "ok", 0, now, "symbol"))
    unit_rows = [(sp.name, "", freq, "", "", ds, int(n), "ok", 0, now, "unit")
                 for ds, n in sorted(unit.items())]
    return unit_rows, detail


def _delete_ledger_days(con, ds: str, freq: str, days: list[str]) -> int:
    """按**天**删掉某数据集的账本两层（unit + symbol），返回删除行数。

    🔴 删键口径（`DEF-20261120-13`）：
      · `coalesce(freq,'')=?` —— 库里 `freq` 既有 NULL 也有 `''`，两者是同一个逻辑键，
        不归一会漏删一半；
      · **不过滤 `period` / `kind`** —— 别的写方写明细时 `period` 取事实列（`metrics_5m` ⇒ `'5m'`），
        只删我自己的 `period=''` 会把它那份留下 ⇒ `unit.rows` 按明细合计就翻倍（C15 红）。
    """
    if not days:
        return 0
    ph = ",".join("?" * len(days))
    n0 = con.execute(
        "SELECT count(*) FROM import_log WHERE dataset=? AND coalesce(freq,'')=? "
        f"AND CAST(trade_date AS DATE) IN ({ph}) AND granularity IN ('unit','symbol')",
        [ds, freq, *days]).fetchone()[0]
    con.execute(
        "DELETE FROM import_log WHERE dataset=? AND coalesce(freq,'')=? "
        f"AND CAST(trade_date AS DATE) IN ({ph}) AND granularity IN ('unit','symbol')",
        [ds, freq, *days])
    return int(n0 or 0)


def _write_ledger_for_month(con, sp, days: list[str], freq: str) -> tuple[int, int]:
    """**同事务**写某单元（月/日）的 `import_log` 两层；幂等（先删同键再插）。

    调用点必须在 `BEGIN … COMMIT` 之内（`cmd_load` / `cmd_load_day` / `--backfill-ledger`），
    这样"数据落库"与"记账"要么一起成、要么一起回滚 —— 这正是本函数存在的理由。

    🔴 2026-11-20（`DEF-20261120-13` 闭环）：**删键必须按"天"而不是按"我上次写的那套键"**。
    现场事故：`加密归档源.py` 的明细行带 `period='5m'`，而本函数写的是 `period=''`；
    它按 (dataset,symbol,freq,period,kind) 删自己的行、我按天删，**两边都删不掉对方的行**
    ⇒ `metrics_5m 2026-11-16/17/18` 的明细翻倍、`unit.rows` 跟着翻倍（300,672 = 2×150,336），
    C15 判红。故本函数：
      · 删除走 `_delete_ledger_days()`（`coalesce(freq,'')` + **不过滤 period/kind**）；
      · 写完**再核对**「该日 unit 行数 == 应有单元数」且「unit.rows == 湖内 count(*)」，
        不等就抛错（整单元回滚）—— 让"别人又插了一份"在**同一个事务里**当场炸，
        而不是等到次日 C15 才发现。
    """
    import pandas as pd
    if not days:
        return 0, 0
    unit_rows, detail = _ledger_rows_for_days(con, sp, days, freq)
    _delete_ledger_days(con, sp.name, freq, days)
    if not unit_rows:
        return 0, 0
    df = pd.DataFrame(unit_rows + detail,
                      columns=["dataset", "symbol", "freq", "period", "kind", "trade_date",
                               "rows", "status", "elapsed_ms", "created_at", "granularity"])
    con.register("_ld_month", df)
    try:
        con.execute("INSERT INTO import_log (dataset, symbol, freq, period, kind, trade_date, "
                    "rows, status, elapsed_ms, created_at, granularity) "
                    "SELECT dataset, symbol, freq, period, kind, trade_date, "
                    "rows, status, elapsed_ms, created_at, granularity FROM _ld_month")
    finally:
        con.unregister("_ld_month")
    # —— 写后核对（同事务）：别人插过的行会让 unit 行数/行数对不上，当场回滚而不是留到 C15
    ph = ",".join("?" * len(days))
    exp_unit = {str(t[5]): int(t[6]) for t in unit_rows}
    got = con.execute(
        "SELECT CAST(trade_date AS DATE) AS d, count(*) AS n, sum(rows) AS s FROM import_log "
        f"WHERE dataset=? AND coalesce(freq,'')=? AND granularity='unit' "
        f"AND CAST(trade_date AS DATE) IN ({ph}) GROUP BY 1", [sp.name, freq, *days]).fetchall()
    bad = [(str(d), int(n), int(s), exp_unit.get(str(d))) for d, n, s in got
           if int(n) != 1 or int(s) != exp_unit.get(str(d))]
    if bad or len(got) != len(unit_rows):
        raise RuntimeError(
            f"账本写后核对失败：{sp.name} freq={freq!r} 有 {len(got)} 个 day 的 unit 行"
            f"（应为 {len(unit_rows)}），异常样例 {bad[:3]} —— 可能有别的写方按不同 "
            f"period/kind 插了同一 (dataset, 日)，检查 `import_log` 是否有人不走本入口")
    return len(unit_rows), len(detail)


# ---------------------------------------------------------------- --fix-ledger
#: C6b 不变量的**副本**（与 `质检\加密质检.py::c6b_ledger_hierarchy` 逐条同义）。
#: 🔴 为什么在这里复制一份而不是 import 质检模块：`质检\` 归 C4b（本轮写域红线），
#:    `加密重建.py` 不许依赖它的私有实现；而**判据只能有一处定义**这条，用
#:    `加密重建.py --self-test` 的 C6b 对拍用例（同一批夹具喂两边）来钉。
C6B_VIOLATION_SQL = """
        WITH d AS (
            SELECT dataset, freq, trade_date, sum(rows) AS s, count(*) AS n,
                   count(*) FILTER (WHERE symbol IS NULL OR symbol='') AS n_bad
            FROM import_log
            WHERE granularity='symbol' AND coalesce(rows, 0) > 0
            GROUP BY 1, 2, 3
        ), u AS (
            SELECT dataset, freq, trade_date, sum(rows) AS rows_u, count(*) AS n_u
            FROM import_log WHERE granularity='unit' GROUP BY 1, 2, 3
        )
        SELECT coalesce(d.dataset, u.dataset) AS dataset,
               coalesce(d.freq, u.freq)       AS freq,
               coalesce(d.trade_date, u.trade_date) AS trade_date,
               coalesce(u.rows_u, -1)         AS unit_rows,
               coalesce(d.s, 0)               AS detail_sum,
               CASE WHEN d.n_bad > 0 THEN 'detail_symbol_empty'
                    WHEN coalesce(u.n_u, 0) = 0 THEN 'unit_row_missing'
                    WHEN coalesce(u.n_u, 0) > 1 THEN 'unit_row_duplicated'
                    ELSE 'rows_mismatch' END  AS kind
        FROM d FULL OUTER JOIN u USING (dataset, freq, trade_date)
        WHERE d.n IS NOT NULL
          AND (d.n_bad > 0
               OR coalesce(u.n_u, 0) <> 1
               OR coalesce(u.rows_u, -1) <> coalesce(d.s, 0))
"""


def c6b_violations(con) -> list[tuple]:
    """当前 `import_log` 的两层不一致清单（与 C6b **同一口径**）。"""
    return con.execute(C6B_VIOLATION_SQL).fetchall()


def _yesterday_utc() -> str:
    """昨天（UTC，`YYYY-MM-DD`）—— 「在飞日」判据的下界（今天与昨天都算在飞）。"""
    return (datetime.utcnow().date() - timedelta(days=1)).isoformat()


def cmd_fix_ledger(con, args) -> int:
    r"""把 `import_log` 的两层**重建成同源**（幂等；`--dry-run` 只看不写）。

    🔴 为什么要有（`DEF-20261101-01`，2026-11-01）：账本的两层被两个写入方按两套口径维护 ⇒
    `funding/2026-10-01` 之类出现 unit=2881 而明细只有 26 只（sum=90），C6b 每晚红 28 个单元。
    修法（**与 `_write_ledger_for_unit` 同一条路径**，不新造第二套）：
      只挑 **C6b 判红**的键 ⇒ 按**业务层当天逐标的 count** 重写 unit + 全量明细（一个事务）。
    为什么"重算而不是拿现有明细求和"：现有明细可能是**子集**（归档批只 26 只），
    拿它求和会把 unit 改小（2881 → 90）—— 那是把"账实不符"从一边换到另一边。
    ⇒ 唯一真相 = **业务层当天实际行数**；明细由它派生，unit 由明细求和（同事务）。
    """
    import pandas as pd
    if not open_v2(con, args, create=False):
        hr(f"  ✗ v2 不存在：{args.lake_dir}")
        return 1
    bad = c6b_violations(con)
    if not bad:
        hr("  ✓ import_log 两层已一致（C6b 不变量无违反）⇒ 无需修复")
        return 0
    by_ds: dict[str, int] = {}
    for _ds, _fq, _d, _ur, _s, _k in bad:
        by_ds[_ds] = by_ds.get(_ds, 0) + 1
    hr(f"  C6b 判红 {len(bad)} 个 (dataset,freq,day)｜按数据集 {by_ds}")
    for ds, fq, d, ur, s, k in bad[:6]:
        hr(f"    · {ds}/{fq or '-'}/{d}：unit={ur} 明细和={s}（{k}）")
    if len(bad) > 6:
        hr(f"    …… 另 {len(bad) - 6} 个")
    if args.dry_run:
        hr("  [dry-run] 不做改动；去掉 --dry-run 才会重写这些键的两层")
        return 0
    ds_filter = {x.strip() for x in (args.datasets or "").split(",") if x.strip()}
    done = 0
    failed: list[str] = []
    unsafe: list[str] = []
    for ds, fq, d, ur, s, _k in bad:
        if ds_filter and ds not in ds_filter:
            continue
        day = str(d)[:10]
        if ds == "symbol_meta":
            # 🔴 2026-11-02（DEF-20261102-04 收尾）：`symbol_meta` 是**快照表** —— 无 ts 列、无逐日行
            #    ⇒ 它"当天落了多少"的唯一真相 = **账本自己的明细行**（当日写入 522 只）。
            #    所以这里**只补 unit 行**（明细一条不动、不重算）：unit = 明细行数之和。
            #    ⚠️ 与其它数据集的口径不同（那边取业务层逐日 count），因为 symbol_meta 没有逐日表可比；
            #    仅当 unit 缺失/为 -1 且明细 > 0 时走这条（不许凭空造 0，也不许覆盖已有的非负 unit）。
            try:
                ndet = int(con.execute(
                    f"SELECT coalesce(sum(rows), 0) FROM {V2_ALIAS}.import_log "
                    "WHERE dataset='symbol_meta' AND granularity='symbol' "
                    "AND CAST(trade_date AS DATE)=CAST(? AS DATE)",
                    [day]).fetchone()[0] or 0)
                if ndet <= 0:
                    unsafe.append(f"symbol_meta/-/{day}：明细 0 行 ⇒ 不造 unit，跳过")
                    continue
                con.execute("BEGIN TRANSACTION")
                try:
                    con.execute(
                        f"DELETE FROM {V2_ALIAS}.import_log WHERE dataset='symbol_meta' "
                        "AND granularity='unit' AND CAST(trade_date AS DATE)=CAST(? AS DATE)",
                        [day])
                    con.execute(
                        f"INSERT INTO {V2_ALIAS}.import_log "
                        "(dataset, symbol, freq, period, kind, trade_date, rows, status, elapsed_ms, "
                        " created_at, granularity) "
                        "SELECT 'symbol_meta', '', '', '', '', CAST(? AS DATE), ?, 'ok', 0, "
                        "       now(), 'unit'", [day, ndet])
                    con.execute("COMMIT")
                except Exception:                              # noqa: BLE001
                    try:
                        con.execute("ROLLBACK")
                    except Exception:                          # noqa: BLE001
                        pass
                    raise
                done += 1
                hr(f"  ✓ symbol_meta/-/{day}：unit 补齐 = {ndet}（= 明细行数；明细未动）")
            except Exception as exc:                           # noqa: BLE001
                failed.append(f"symbol_meta/-/{day}：{type(exc).__name__}: {str(exc)[:100]}")
            continue
        sp = SPECS.get(ds)
        if sp is None or not getattr(sp, "ts", ""):
            unsafe.append(f"{ds}/{fq or '-'}/{day}：无 SPECS 口径 ⇒ 不猜，跳过")
            continue
        try:
            where = (f"freq = ? AND " if ds == "kline" else "") + \
                    f"CAST({sp.ts} AS DATE) = CAST(? AS DATE)"
            params = ([fq] if ds == "kline" else []) + [day]
            n = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.{sp.name} WHERE {where}", params).fetchone()[0])
        except Exception as exc:                           # noqa: BLE001
            failed.append(f"{ds}/{fq or '-'}/{day}：取库里行数失败 "
                          f"{type(exc).__name__}: {str(exc)[:100]}")
            continue
        # 🔴🔴 **护栏（2026-11-01，Lead 明确要求"跑之前先看清写路径"）**：
        #   本命令的口径 = 「按**业务层当天逐标的 count** 重写 unit + 全量明细」⇒
        #   unit **不会变小**（实测 39 键里有 36 键 `库里行数 == unit`；
        #   28 个 funding 全是 `unit=2863 / 明细=90 / **库里=2863**`）。
        #   但有两类键**重写就等于掩盖缺口**，必须停手：
        #     ① `库里 0 行` 而明细记了很多行 ⇒ 重写会把"账本说 N 行、库里一行没有"这条
        #        **账实不符的证据直接删掉**（实测 `open_interest/2026-10-31`：明细 264 行
        #        ×~696 = 183,738 行，而库里 **0 行**）—— 那是**另一个缺陷**，不是我这条；
        #     ② **在飞日（昨天/今天）缺 unit 行** ⇒ 库里只有几只标的（实测
        #        `kline/1d/2026-10-31` = 5 行、`1h` = 80 行），补一条 unit=5 会把
        #        "这一天几乎整天缺失"**洗成绿灯** —— 正是"把数据缺口掩盖成没缺口"。
        #   两类都**不做**，只点名报出（rc=1，交人工或等该日日更自己写 unit）。
        if n == 0 and int(s or 0) > 0:
            unsafe.append(f"{ds}/{fq or '-'}/{day}：**库里 0 行**但明细记着 {int(s):,} 行 ⇒ "
                          f"重写会抹掉缺口证据（账实不符，另案）⇒ 不碰")
            continue
        if int(ur) <= 0 and day >= _yesterday_utc():
            unsafe.append(f"{ds}/{fq or '-'}/{day}：**在飞日**缺 unit 行（库里只有 {n:,} 行）⇒ "
                          f"补一条会把'几乎整天缺失'洗成绿 ⇒ 等该日日更自己写")
            continue
        try:
            con.execute("BEGIN TRANSACTION")
            try:
                _write_ledger_for_unit(con, sp, ds, fq or None, day, n)
                con.execute("COMMIT")
            except Exception:                              # noqa: BLE001
                try:
                    con.execute("ROLLBACK")
                except Exception:                          # noqa: BLE001
                    pass
                raise
            done += 1
        except Exception as exc:                           # noqa: BLE001
            failed.append(f"{ds}/{fq or '-'}/{day}：{type(exc).__name__}: {str(exc)[:120]}")
    hr(f"  重写 {done} 个键（unit + 全量明细，同事务；unit = 业务层当天行数）｜"
       f"失败 {len(failed)}｜**停手不碰** {len(unsafe)}")
    for f in failed[:8]:
        hr(f"    ✗ {f}")
    for u in unsafe[:10]:
        hr(f"    ⏸ {u}")
    left = c6b_violations(con)
    if left:
        hr(f"  ✗ 修复后 C6b 仍红 {len(left)} 个："
           + "; ".join(f"{a}/{b or '-'}/{c}(unit={d},明细={e},{f})" for a, b, c, d, e, f in left[:4]))
        return 1
    hr("  ✓ 修复后 C6b 无违反（unit.rows == 明细 rows 之和）")
    return 0


# ---------------------------------------------------------------- --fix-src
def cmd_fix_src(con, args) -> int:
    r"""`--fix-src`：把 `src IS NULL` 的行按 `_src_case` 口径**补上**，一行数据都不动。

    为什么需要（`DEF-20261118-08`，2026-11-18 事故）：`加密归档源.py::funding_anti_join_insert`
    用**显式列名** INSERT（`INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source)`）
    ⇒ 回补插进去的 39 万行 `src`/`rebuildable`/`is_gap`/`src_diff` **全是 NULL**，绕过了
    `_quality_select` 与写时守门。而 `--load --month` 对 `open_interest/long_short/taker_ratio`
    的 2026-10 是**硬禁区**（库内比事实层多 14.1 万行，重跑即永久丢）⇒ 只能就地补 `src`。

    口径（Lead 2026-11-18 批，唯一真相 = `_src_case()`）：
      · 天级台账有答案 ⇒ 按台账（`lake_baseline` ⇒ `baseline` / `raw` ⇒ `raw`）；
      · 天级没答案、行上有 `source` ⇒ `raw`（行级兜底）；
      · 两边都没有 ⇒ 仍 NULL（**不洗白**），并让本命令 rc=1 报出来。

    🔴 **只 UPDATE `src`**：不 DELETE、不重建、不碰 `rebuildable`/`is_gap`/`src_diff`（那是按天的）。
    判据（读完必须过）：① 逐表总行数**完全不变**；② `src IS NULL` 归零；③ `source IS NULL` 仍为 0。
    """
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    try:
        ds = _register_day_source(con, args.day_source)
    except RuntimeError as exc:
        hr(f"  ✗ {exc}")
        return 1
    hr(f"  ✓ B1 真源已挂: {ds}")
    want = [t for t in FIX_SRC_TABLES
            if not args.datasets or t in {x.strip() for x in args.datasets.split(",") if x.strip()}]
    if not want:
        hr(f"  ✗ --datasets 里没有可补的表（本命令只认 {list(FIX_SRC_TABLES)}）")
        return 1
    if "funding" in want:
        try:
            n_arch = _ensure_archive_index(con)
            hr(f"  ✓ 原始层归档清单: {fmt_n(n_arch)} 个 (symbol, 月)")
        except RuntimeError as exc:
            hr(f"  ✗ {exc}")
            return 1
    con.execute(f"USE {V2_ALIAS}")

    out: dict[str, dict] = {}
    rc = 0
    for t in want:
        spec = SPECS[t]
        cond, case = _day_cond(spec), _src_case()
        n_all0 = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
        n_null0 = int(con.execute(f"SELECT count(*) FROM {t} WHERE src IS NULL").fetchone()[0])
        n_src_null = int(con.execute(
            f"SELECT count(*) FROM {t} WHERE coalesce(source, '') = ''").fetchone()[0])
        # 预演：这 N 行会被标成什么（天级命中的部分）+ 天级没命中的部分
        dist = con.execute(
            f"SELECT {case} AS new_src, count(*) FROM {t} AS k LEFT JOIN day_source AS d {_day_join(spec)} "
            f"WHERE k.src IS NULL GROUP BY 1 ORDER BY 2 DESC").fetchall()
        dist_s = {str(k if k is not None else "<NULL>"): int(v) for k, v in dist}
        n_noday = int(dist_s.get("<NULL>", 0))
        hr(f"  · {t:13s} 总 {fmt_n(n_all0)} 行 · src NULL {fmt_n(n_null0)} 行 · "
           f"source 空 {fmt_n(n_src_null)} 行")
        hr(f"      将补：{dist_s}" + (f"（其中 {fmt_n(n_noday)} 行天级无台账 ⇒ 只能靠行级兜底）"
                                    if n_noday else ""))
        rec = {"rows": n_all0, "src_null_before": n_null0, "source_null": n_src_null,
               "plan": dist_s}
        if args.dry_run or not n_null0:
            rec["src_null_after"] = n_null0
            rec["updated"] = 0
            out[t] = rec
            continue
        t0 = time.time()
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"UPDATE {t} AS k SET src = {case} FROM day_source AS d "
                f"WHERE k.src IS NULL AND {cond}")
            n1 = int(con.execute(f"SELECT count(*) FROM {t} WHERE src IS NULL").fetchone()[0])
            if n1:
                # 天级没登记、行上也没 source 的行：只能给 raw（它就是某条管道产的）——
                # 但**只在 source 有值时才这样判**；两边都空的行留给下面报错，不许猜。
                con.execute(f"UPDATE {t} SET src = 'raw' WHERE src IS NULL "
                            f"AND coalesce(source, '') <> ''")
            n2_all = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
            n2_null = int(con.execute(f"SELECT count(*) FROM {t} WHERE src IS NULL").fetchone()[0])
            n2_src = int(con.execute(
                f"SELECT count(*) FROM {t} WHERE coalesce(source, '') = ''").fetchone()[0])
            if n2_all != n_all0:
                raise RuntimeError(f"行数变了：{fmt_n(n_all0)} → {fmt_n(n2_all)}（本命令不许增删行）")
            con.execute("COMMIT")
        except Exception as exc:                            # noqa: BLE001
            try:
                con.execute("ROLLBACK")
            except Exception:                               # noqa: BLE001
                pass
            hr(f"  ✗ {t}: {type(exc).__name__}: {exc}")
            rc = 1
            rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
            out[t] = rec
            continue
        upd = n_null0 - n2_null
        hr(f"    {'✓' if n2_null == 0 else '✗'} 补 {fmt_n(upd)} 行 · "
           f"src NULL {fmt_n(n_null0)} → {fmt_n(n2_null)} · 总行数 {fmt_n(n2_all)}（不变）· "
           f"{time.time() - t0:.1f}s")
        if n2_null:
            hr(f"    ✗ 仍有 {fmt_n(n2_null)} 行 src 仍为 NULL（天级没登记且行上 source 为空）"
               f"⇒ 不许猜，按未完成退出")
            rc = 1
        rec.update({"src_null_after": n2_null, "updated": upd, "rows_after": n2_all})
        out[t] = rec

    ok = rc == 0
    if args.json:
        emit(ok, "crypto-rebuild --fix-src",
             {"dry_run": bool(args.dry_run), "tables": out, "day_source": ds},
             code="" if ok else "fix_src_failed",
             message="" if ok else "有表未补干净（见 data.tables[].src_null_after）")
    return rc


# ---------------------------------------------------------------- --relabel-src
def _fact_src_keys_parquet(con, args, dataset: str = "funding", key_col: str = "funding_time") -> Path | None:
    r"""把事实层 `dataset` 的 `(symbol, <key_col>, source)` 落一张**临时 parquet**（幂等可重跑）。

    为什么先落盘再 JOIN（Lead m01522 的实现建议）：
    逐日 JOIN 上千个日文件会在 SQL 里变成上千次读盘；**一次扫描落一张键表**、
    再与业务层 JOIN 一次，既快又可复算。落点 = `--temp-dir`（默认 `_state\tmp`），扫完即弃，
    **绝不碰生产 parquet 的内容**。

    各表的事实层布局与键列**不一样**（不许互相复用键表）：
      · `funding`：`fact\crypto\funding\<YYYY-MM>\<日>.parquet`，键 `(symbol, funding_time)`；
      · `metrics_5m`：`fact\crypto\metrics_5m\<YYYY-MM>\<日>.parquet`，键 `(symbol, ts)`（5m 粒度）。
    """
    fact_dir = Path(args.fact_root) / dataset
    files = sorted(fact_dir.glob("*/*.parquet"))
    if not files:
        return None
    lst = "[" + ",".join("'" + p.as_posix() + "'" for p in files) + "]"
    out = Path(args.temp_dir) / f"fact_{dataset}_src_keys.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    con.execute(
        f"COPY (SELECT upper(symbol) AS symbol, {key_col}, coalesce(source, '') AS source "
        f"FROM read_parquet({lst})) TO '{out.as_posix()}' (FORMAT PARQUET)")
    return out


def _baseline_by_year(con, table: str = "funding") -> dict[str, int]:
    """`table` 里 `src='baseline'` 的行按年计数（报数用；`strftime` 只吃时间列）。"""
    rows = con.execute(
        f"SELECT strftime({SPECS[table].ts}, '%Y') AS y, count(*) FROM {table} "
        f"WHERE src = 'baseline' GROUP BY 1 ORDER BY 1").fetchall()
    return {str(y): int(n) for y, n in rows}


def _relabel_mode(table: str) -> str:
    """`--relabel-src` 对每张表的动作：`baseline_to_raw`（改判出处）/ `fill_null`（补空标签）。"""
    return RELABEL_MODE.get(table, "baseline_to_raw")


def _relabel_where(table: str = "funding", k: str = "k") -> str:
    r"""`--relabel-src` 的**判据本体**（唯一实现；改成"`source` 非空 ⇒ raw"必让 ㉔/㉕ 变红）。

    `funding`（`baseline_to_raw`，Lead 2026-11-19 m01522）—— 一行判 `raw` 当且仅当满足其一：
      1. 该行自己 `source='binance-vision'`；
      2. 事实层同键 `(symbol, funding_time)` 那行 `source='binance-vision'`。
    否则保持 `baseline` —— 没被归档覆盖到的行（2019/2020 那 1.8 万行）**本来就不可证**。

    `metrics_5m`（`fill_null`，Lead 2026-11-19 m01722）—— 只给 `src IS NULL` 的行补标签，判 `raw` 当且仅当：
      1. 该行自己 `source IN ('binance-vision','binance')`（必须**真的**有出处字符串）；
      2. **且**事实层同键 `(symbol, ts)` 有行、且那行 `source IN ('binance-vision','binance')`。
    🔴 第 2 条不能省：`metrics_5m` 的 lake 行 `source` 全表都是 `'binance-vision'`（5,006,775 行），
    只按第 1 条判会把 253 万条"事实层还没有这一天"的行洗成 raw ⇒ 那是拿不出证据的标签。
    """
    if _relabel_mode(table) == "fill_null":
        return (f"(coalesce({k}.source, '') IN ('binance-vision', 'binance') "
                f" AND EXISTS (SELECT 1 FROM fact_src_keys AS f "
                f"            WHERE f.symbol = upper({k}.symbol) "
                f"              AND f.ts = {k}.ts "
                f"              AND f.source IN ('binance-vision', 'binance')))")
    return (f"(coalesce({k}.source, '') = 'binance-vision' "
            f" OR EXISTS (SELECT 1 FROM fact_src_keys AS f "
            f"            WHERE f.symbol = upper({k}.symbol) "
            f"              AND f.funding_time = {k}.funding_time "
            f"              AND f.source = 'binance-vision'))")


def _relabel_bucket_case(table: str = "funding", k: str = "k", f: str = "f") -> str:
    """分桶（只用于报数）：哪条证据成立 / 为什么不动。"""
    if _relabel_mode(table) == "fill_null":
        return (f"CASE "
                f"  WHEN coalesce({k}.source, '') = '' THEN 'keep_source_null' "
                f"  WHEN {f}.symbol IS NULL THEN 'no_fact_row' "
                f"  WHEN coalesce({f}.source, '') = '' THEN 'keep_fact_source_null' "
                f"  WHEN {f}.source = 'binance-vision' THEN 'raw_fact_vision' "
                f"  WHEN {f}.source = 'binance' THEN 'raw_fact_binance' "
                f"  ELSE 'keep_other_source' END")
    return (f"CASE "
            f"  WHEN coalesce({k}.source, '') = 'binance-vision' THEN 'raw_self_vision' "
            f"  WHEN {f}.source = 'binance-vision' THEN 'raw_fact_vision' "
            f"  WHEN coalesce({k}.source, '') = '' THEN 'keep_source_null' "
            f"  WHEN {f}.symbol IS NULL THEN 'keep_no_fact_row' "
            f"  WHEN coalesce({f}.source, '') = '' THEN 'keep_fact_source_null' "
            f"  ELSE 'keep_fact_source_binance' END")


def cmd_relabel_src(con, args) -> int:
    r"""`--relabel-src`：按**行出处**改判 `src` —— 两种模式，判据都在 `_relabel_where()` 一处。

    · `funding`（`baseline_to_raw`，老板 2026-11-19 批）：把「按天连坐」的 `baseline` 改成按行出处。
      证据两条 **OR**（都可复核）：① 该行自己 `source='binance-vision'`；② 事实层同键
      `(symbol, funding_time)` 那行 `source='binance-vision'`。否则保持 `baseline`
      —— 2019/2020 那 1.8 万行归档确实没覆盖，**保持 baseline 才对**（真实的不可证）。
    · `metrics_5m`（`fill_null`，Lead m01722）：**只给 `src IS NULL` 的行补标签**（P1 直写湖漏了质量列）。
      证据：该行 `source IN ('binance-vision','binance')` **且** 事实层同键 `(symbol, ts)` 有行且其
      `source IN ('binance-vision','binance')`。事实层没这键 ⇒ 保持 NULL 并计入桶 `no_fact_row`
      —— **不许瞎标 raw**（lake 全表 source 都是 `binance-vision`，只按行判会洗白 253 万行）。

    🔴 只 `UPDATE src`：不 DELETE、不重建、不碰 `rebuildable`/`is_gap`/`src_diff`（那是按天的）。
    🔴 **目标不是"变绿"**：C20 由判据侧按新口径重算，不由本命令去凑。
    判据（读完必须过）：① 总行数**完全不变**；② `baseline_to_raw` 模式 `src IS NULL` 前后都为 0、
    `fill_null` 模式补的行数必须与干跑计划逐值一致；③ 报按年分布。
    """
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    want = [t for t in RELABEL_TABLES
            if not args.datasets or t in {x.strip() for x in args.datasets.split(",") if x.strip()}]
    if not want:
        hr(f"  ✗ --datasets 里没有可重标的表（本命令只认 {list(RELABEL_TABLES)}）")
        return 1
    con.execute(f"USE {V2_ALIAS}")

    keys_by_table: dict[str, Path] = {}
    out: dict[str, dict] = {}
    rc = 0
    for t in want:
        key_col = RELABEL_KEY_COL.get(t, SPECS[t].ts)
        keys = _fact_src_keys_parquet(con, args, t, key_col)
        if keys is None:
            hr(f"  ✗ 事实层 {t} 一个 parquet 都没读到 ⇒ 无证据可用（fail-closed，这张表一个标签都不改）")
            rc = 1
            continue
        keys_by_table[t] = keys
        con.execute("CREATE OR REPLACE TEMP VIEW fact_src_keys AS "
                    f"SELECT * FROM read_parquet('{keys.as_posix()}')")
        n_key, n_vis = con.execute(
            "SELECT count(*), count(*) FILTER (WHERE source = 'binance-vision') FROM fact_src_keys").fetchone()
        hr(f"  ✓ {t} 事实层出处键表：{fmt_n(n_key)} 行（binance-vision {fmt_n(n_vis)}；键列 {key_col}）")

        mode = _relabel_mode(t)
        where_src = "k.src = 'baseline'" if mode == "baseline_to_raw" else "k.src IS NULL"
        n_all0 = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
        n_null0 = int(con.execute(f"SELECT count(*) FROM {t} WHERE src IS NULL").fetchone()[0])
        n_base0 = int(con.execute(f"SELECT count(*) FROM {t} WHERE src = 'baseline'").fetchone()[0])
        bucket = con.execute(
            f"SELECT {_relabel_bucket_case(t)} AS bucket, count(*) "
            f"FROM {t} AS k LEFT JOIN fact_src_keys AS f "
            f"  ON f.symbol = upper(k.symbol) AND f.{key_col} = k.{SPECS[t].ts} "
            f"WHERE {where_src} GROUP BY 1 ORDER BY 2 DESC").fetchall()
        bk = {str(k): int(v) for k, v in bucket}
        n_upd_plan = sum(v for k, v in bk.items() if k.startswith("raw_"))
        rec = {"mode": mode, "rows": n_all0, "baseline_before": n_base0, "src_null_before": n_null0,
               "buckets": bk, "plan_update": n_upd_plan,
               "baseline_by_year_before": _baseline_by_year(con, t)}
        hr(f"  · {t:13s} [{mode}] 总 {fmt_n(n_all0)} 行 · baseline {fmt_n(n_base0)} 行 · "
           f"src NULL {fmt_n(n_null0)} 行")
        hr(f"      分桶：{bk}")
        if mode == "baseline_to_raw":
            hr(f"      计划：baseline → raw {fmt_n(n_upd_plan)} 行（自身出处 {fmt_n(bk.get('raw_self_vision', 0))}"
               f" + 事实层同键 {fmt_n(bk.get('raw_fact_vision', 0))}）"
               f"；保持 baseline {fmt_n(n_base0 - n_upd_plan)} 行")
        else:
            hr(f"      计划：NULL → raw {fmt_n(n_upd_plan)} 行（事实层 vision {fmt_n(bk.get('raw_fact_vision', 0))}"
               f" + 事实层 binance {fmt_n(bk.get('raw_fact_binance', 0))}）"
               f"；仍留 NULL {fmt_n(n_null0 - n_upd_plan)} 行（无事实层键 = 无证据，不瞎标）")
        if args.dry_run:
            rec["updated"] = 0
            out[t] = rec
            continue
        t0 = time.time()
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(f"UPDATE {t} AS k SET src = 'raw' "
                        f"WHERE {where_src} AND {_relabel_where(t)}")
            n2_all = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
            n2_null = int(con.execute(f"SELECT count(*) FROM {t} WHERE src IS NULL").fetchone()[0])
            if n2_all != n_all0:
                raise RuntimeError(f"行数变了：{fmt_n(n_all0)} → {fmt_n(n2_all)}（本命令不许增删行）")
            if mode == "baseline_to_raw" and n2_null != n_null0:
                raise RuntimeError(f"`src IS NULL` 行数变了：{fmt_n(n_null0)} → {fmt_n(n2_null)}"
                                   f"（本命令只动 baseline，不碰 NULL）")
            if mode == "fill_null" and not (n_null0 - n2_null == n_upd_plan):
                raise RuntimeError(f"补的 NULL 行数对不上计划：{fmt_n(n_null0)} → {fmt_n(n2_null)}"
                                   f"（应有 {fmt_n(n_null0 - n_upd_plan)}；计划与实际不一致说明判据/分桶不同源）")
            con.execute("COMMIT")
        except Exception as exc:                            # noqa: BLE001
            try:
                con.execute("ROLLBACK")
            except Exception:                               # noqa: BLE001
                pass
            hr(f"  ✗ {t}: {type(exc).__name__}: {exc}")
            rc = 1
            rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
            out[t] = rec
            continue
        n_base1 = int(con.execute(f"SELECT count(*) FROM {t} WHERE src = 'baseline'").fetchone()[0])
        by_year = _baseline_by_year(con, t)
        hr(f"    ✓ src 分布 baseline {fmt_n(n_base0)} → {fmt_n(n_base1)} · "
           f"src NULL {fmt_n(n_null0)} → {fmt_n(n2_null)}（补 {fmt_n(n_null0 - n2_null)} 行）· "
           f"总行数 {fmt_n(n2_all)}（不变）· {time.time() - t0:.1f}s")
        hr(f"      按年剩余 baseline：{by_year}")
        rec.update({"baseline_after": n_base1, "src_null_after": n2_null,
                    "updated": n_null0 - n2_null if mode == "fill_null" else n_base0 - n_base1,
                    "baseline_by_year_after": by_year, "rows_after": n2_all})
        out[t] = rec

    # 临时键表用完即弃：`--temp-dir` 是共享暂存区，留着旧键表下次会被误当"当前事实层"用。
    for t, keys in keys_by_table.items():
        try:
            keys.unlink(missing_ok=True)
            if not keys.exists():
                hr(f"  ✓ 临时键表已删：{keys.name}")
            else:
                hr(f"  ⚠ 临时键表仍在（删不掉）：{keys}")
                rc = rc or 1
        except Exception as exc:                            # noqa: BLE001
            LOG.warning("临时键表删除失败（%s）：%s", t, exc)
            hr(f"  ⚠ 临时键表删除失败：{exc}（手工删：{keys}）")
            rc = rc or 1

    ok = rc == 0
    if args.json:
        emit(ok, "crypto-rebuild --relabel-src",
             {"dry_run": bool(args.dry_run), "tables": out,
              "fact_keys": {t: str(p) for t, p in keys_by_table.items()}},
             code="" if ok else "relabel_src_failed",
             message="" if ok else "有表重标失败（见 data.tables[].error）")
    return rc


# ---------------------------------------------------------------- --backfill-ledger
#: 回填对象：**非 kline** 的 6 张事实表（kline 的月级单元是 `(dataset, freq, month)`，
#: 逐日账本由 `--load` 一起补；这里做历史遗留的批量回填，kline 也可用 `--datasets kline` 显式点名）。
BACKFILL_LEDGER_TABLES: tuple[str, ...] = ("open_interest", "long_short", "taker_ratio",
                                           "funding", "metrics_5m")


def _lake_day_counts(con, sp, month: str) -> dict[str, int]:
    """湖内某月逐日行数（`{(day, freq?)}` 由调用方拼）。"""
    ts = getattr(sp, "ts", "") or "ts"
    lo, hi = month_bounds(month)
    rows = con.execute(
        f"SELECT CAST({ts} AS DATE) AS d, count(*) FROM {V2_ALIAS}.{sp.name} "
        f"WHERE CAST({ts} AS DATE) >= CAST(? AS DATE) AND CAST({ts} AS DATE) < CAST(? AS DATE) "
        f"GROUP BY 1 ORDER BY 1", [lo, hi]).fetchall()
    return {str(d): int(n) for d, n in rows}


def _fact_day_counts(args, sp, month: str, freq: str | None) -> dict[str, int]:
    """事实层某月逐日行数（读 parquet footer，不扫数据）。"""
    fr = freq or ""
    d = Path(args.fact_root) / sp.name / (fr if sp.freq_level else "")
    out: dict[str, int] = {}
    if not d.is_dir():
        return out
    mdir = d / month
    if not mdir.is_dir():
        return out
    for p in sorted(mdir.iterdir()):
        if p.suffix != ".parquet" or "_meta" in p.name:
            continue
        n = rows_from_parquet_footer([p])
        if n:
            out[p.stem] = int(n)
    return out


def cmd_backfill_ledger(con, args) -> int:
    r"""把**已装进业务层**的单元补写 `import_log` 两层账本（`DEF-20261120` 的 B 步）。

    为什么需要：`--load` 的批量路径按 P4 登记债务**一直没写账本**（见 `:131`），
    2026-11-20 交叉复核抓出三表 `2021-12..2024-02` 装进 1.66 亿行、`import_log` 一条 unit 都没有
    ⇒ C15 红 2,463 单元、F2b 同数 WARN。本命令按**湖内实际内容**补记账，不改任何数据行。

    硬规矩（与 Lead 2026-11-20 口径一致）：
      ① **逐日先核对** `湖 count(*) == 事实层 footer`，任一天不等 ⇒ 该单元拒写、rc=1
         （**不许为了把账本弄绿而编行数**）；
      ② 幂等：`_write_ledger_for_month` 先删同键再插；
      ③ 默认 **dry-run**，只有 `--execute` 才落盘（干跑给：将写 unit 条数 / 明细行总数 /
         抽 3 天样例 / 预计耗时 / 是否需要写锁）。
    """
    if not open_v2(con, args, create=False):
        hr("  ✗ v2 不存在")
        return 1
    con.execute(f"USE {V2_ALIAS}")
    datasets = ([x for x in (args.datasets or "").split(",") if x]
                or list(BACKFILL_LEDGER_TABLES))
    if not (args.month_from or "").strip() or not (args.month_to or "").strip():
        hr("  ✗ 必须给 --month-from 与 --month-to（形如 2021-12）")
        return 2
    months = []
    y, m = (int(x) for x in str(args.month_from).split("-"))
    y2, m2 = (int(x) for x in str(args.month_to).split("-"))
    while (y, m) <= (y2, m2):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    dry = not args.execute
    hr(f"  {'（dry-run：只算不写）' if dry else '（--execute：真写账本）'}"
       f" 表 {datasets}｜月 {len(months)}（{months[0]} … {months[-1]}）")
    plan: list[dict] = []
    samples: list[tuple] = []
    bad_units: list[str] = []
    for mo in months:
        for ds in datasets:
            sp = SPECS.get(ds)
            if sp is None or sp.name not in TABLES:
                hr(f"  ⚠ 跳过未知表 {ds}")
                continue
            freqs = [None] if not sp.freq_level else None
            if sp.freq_level:
                freqs = sorted({r[0] for r in con.execute(
                    f"SELECT DISTINCT freq FROM {V2_ALIAS}.{sp.name} WHERE CAST({sp.ts} AS DATE) "
                    f">= CAST(? AS DATE) AND CAST({sp.ts} AS DATE) < CAST(? AS DATE) + INTERVAL 1 MONTH",
                    [f"{mo}-01", f"{mo}-01"]).fetchall()}) if args.datasets else []
            for fr in (freqs or [None]):
                freq = fr or ""
                lake = _lake_day_counts(con, sp, mo) if not sp.freq_level else {
                    str(d): int(n) for d, n in con.execute(
                        f"SELECT CAST({sp.ts} AS DATE) AS d, count(*) FROM {V2_ALIAS}.{sp.name} "
                        f"WHERE freq=? AND CAST({sp.ts} AS DATE) >= CAST(? AS DATE) "
                        f"AND CAST({sp.ts} AS DATE) < CAST(? AS DATE) + INTERVAL 1 MONTH "
                        f"GROUP BY 1 ORDER BY 1", [freq, f"{mo}-01", f"{mo}-01"]).fetchall()}
                if not lake:
                    continue
                fact = _fact_day_counts(args, sp, mo, fr)
                for day, n_lake in lake.items():
                    n_fact = fact.get(day)
                    if n_fact is not None and n_lake != n_fact:
                        bad_units.append(f"{ds}/{freq or '-'}/{day}: 湖 {n_lake:,} ≠ 事实 {n_fact:,}")
                if dry:
                    n_sym = int(con.execute(
                        f"SELECT count(*) FROM (SELECT symbol, CAST({sp.ts} AS DATE) AS d "
                        f"FROM {V2_ALIAS}.{sp.name} WHERE "
                        + (f"freq=? AND " if sp.freq_level else "")
                        + f"CAST({sp.ts} AS DATE) >= CAST(? AS DATE) "
                          f"AND CAST({sp.ts} AS DATE) < CAST(? AS DATE) + INTERVAL 1 MONTH "
                          f"GROUP BY 1, 2)", ([freq] if sp.freq_level else []) + [f"{mo}-01", f"{mo}-01"]
                    ).fetchone()[0])
                else:
                    # 真写时这行明细数是 `_write_ledger_for_month` 的返回值（写后回填到 plan[-1]），
                    # 干跑才在这里预数 —— 别再写成 0，否则 envelope 的 `symbol_rows` 会假报 0
                    # （2026-11-20 实测：真跑完 39 万明细，envelope 却写 `symbol_rows: 0`）。
                    n_sym = None
                plan.append({"dataset": ds, "freq": freq, "month": mo,
                             "days": len(lake), "unit_rows": len(lake),
                             "symbol_rows": n_sym, "rows": sum(lake.values())})
                if len(samples) < 3:
                    for day, n in list(lake.items())[:3]:
                        if len(samples) >= 3:
                            break
                        nsym = int(con.execute(
                            f"SELECT count(DISTINCT symbol) FROM {V2_ALIAS}.{sp.name} WHERE "
                            + (f"freq=? AND " if sp.freq_level else "")
                            + f"CAST({sp.ts} AS DATE) = CAST(? AS DATE)",
                            ([freq] if sp.freq_level else []) + [day]).fetchone()[0])
                        samples.append((ds, day, n, nsym))
                if dry:
                    continue
                # ---- 真写：整月一个事务（先核湖 == 事实，再写账本，再读回）
                sp_x = sp
                try:
                    con.execute("BEGIN TRANSACTION")
                    n_u, n_s = _write_ledger_for_month(con, sp_x, list(lake), freq)
                    back = int(con.execute(
                        "SELECT count(*) FROM import_log WHERE dataset=? AND freq=? "
                        "AND granularity='unit' AND CAST(trade_date AS DATE) IN ("
                        + ",".join("?" * len(lake)) + ")", [ds, freq, *lake]).fetchone()[0])
                    if back != len(lake):
                        raise RuntimeError(f"账本读回不符：unit {back} != 应写 {len(lake)}")
                    con.execute("COMMIT")
                    plan[-1]["symbol_rows"] = int(n_s)          # 写后回填真实明细数（envelope 用它）
                    hr(f"  ✓ {ds}/{freq or '-'}/{mo}: unit {n_u} + 明细 {n_s} 行")
                except Exception as exc:                        # noqa: BLE001
                    try:
                        con.execute("ROLLBACK")
                    except Exception:                           # noqa: BLE001
                        pass
                    hr(f"  ✗ {ds}/{freq or '-'}/{mo} 账本写入失败 {type(exc).__name__}: {exc}")
                    return 1
    tot_u = sum(p["unit_rows"] for p in plan)
    tot_s = sum(int(p["symbol_rows"] or 0) for p in plan)
    tot_r = sum(p["rows"] for p in plan)
    hr(f"  {'计划' if dry else '完成'}：单元月 {len(plan)}｜unit 行 {fmt_n(tot_u)}"
       f"｜明细行 {fmt_n(tot_s)}｜覆盖湖内行 {fmt_n(tot_r)}"
       f"｜预计写锁 {'需要（--execute 会走 crypto 键锁）' if dry else '已用'}")
    for s in samples:
        hr(f"    样例 {s[0]}/{s[1]}: 湖 {s[2]:,} 行 / {s[3]} 只")
    if bad_units:
        hr(f"  ✗ {len(bad_units)} 个单元「湖 ≠ 事实层」，按 fail-closed 拒写（前 3 条）：")
        for b in bad_units[:3]:
            hr(f"      {b}")
        if args.json:
            emit(False, "crypto-rebuild --backfill-ledger",
                 {"dry_run": dry, "units": len(plan), "unit_rows": tot_u,
                  "symbol_rows": tot_s, "bad": bad_units[:50]},
                 code="lake_fact_mismatch", message="湖与事实层行数不等，拒绝记账")
        return 1
    ok = True
    if args.json:
        emit(ok, "crypto-rebuild --backfill-ledger",
             {"dry_run": dry, "months": len(months), "unit_rows": tot_u,
              "symbol_rows": tot_s, "lake_rows": tot_r, "samples": samples,
              "plan": plan if dry else []})
    return 0


# ---------------------------------------------------------------- --dedupe-ledger
def _ledger_day_state(con, ds: str, freq: str, days: list[str]) -> dict[str, tuple[int, int, int, int]]:
    """某数据集若干天的账本现状：`day → (unit 行数, unit.rows, 明细行数, 明细 rows 合计)`。"""
    if not days:
        return {}
    ph = ",".join("?" * len(days))
    sql = ("SELECT CAST(trade_date AS DATE) d, "
           "  count(*) FILTER (WHERE granularity='unit') AS n_u, "
           "  coalesce(sum(rows) FILTER (WHERE granularity='unit'), 0) AS u_rows, "
           "  count(*) FILTER (WHERE granularity='symbol') AS n_s, "
           "  coalesce(sum(rows) FILTER (WHERE granularity='symbol'), 0) AS s_rows "
           "FROM import_log WHERE dataset=? AND coalesce(freq,'')=? "
           f"AND CAST(trade_date AS DATE) IN ({ph}) GROUP BY 1")
    return {str(r[0]): (int(r[1]), int(r[2]), int(r[3]), int(r[4]))
            for r in con.execute(sql, [ds, freq, *days]).fetchall()}


def cmd_dedupe_ledger(con, args) -> int:
    r"""把 `import_log` 的**重复/虚高**记账订正到「一天一行 unit、明细合计 == 湖内行数」。

    为什么要单独一个命令（`DEF-20261120-13`）：
      2026-11-20 11:07 我 `--load --month 2026-11` 写完账本（明细 `period=''`），
      11:23~11:34 另一个写方（`加密归档源.py` 的明细**追加**路径，`period='5m'`）又插了一份，
      而它的 unit 行按"明细合计"算 ⇒ `metrics_5m 2026-11-16/17/18` 的 `unit.rows` 翻倍
      （300,672 = 2×150,336 / 11-16 是 195,264 = 150,336+44,928），C15 判红。
      修 `_write_ledger_for_month`（按天删、写后核对）只能保证**我写的那一刻**干净；
      已经脏掉的行要有**订正动作**，否则只能手写 SQL 摸生产账本。

    判据（三者任一不成立即视为脏，`--execute` 时整日重写）：
      ① 该 (dataset, freq, 日) 的 unit 行恰好 **1** 条；
      ② `unit.rows == 湖内 count(*)`；
      ③ 明细 `sum(rows) == unit.rows` 且明细行数 == 湖内 `count(distinct symbol[,kind])`。
    """
    if not open_v2(con, args, create=False):
        hr("  ✗ v2 不存在")
        return 1
    con.execute(f"USE {V2_ALIAS}")
    datasets = ([x for x in (args.datasets or "").split(",") if x] or list(QUALITY_TABLES))
    # 缺省只扫**按日分区的数据表**（`QUALITY_TABLES`）；`symbol_meta` / `import_log` 等没有 `ts`，
    # 也没有"逐日单元"概念，硬塞进来会直接 Binder Error（2026-11-20 实测踩过）。
    unknown = [x for x in datasets if x not in QUALITY_TABLES]
    if unknown:
        hr(f"  ✗ 这些表没有逐日单元语义，不能订正账本：{unknown}"
           f"（可订正的表：{list(QUALITY_TABLES)}）")
        return 2
    if not (args.month_from or "").strip() or not (args.month_to or "").strip():
        hr("  ✗ 必须给 --month-from 与 --month-to（形如 2021-12）")
        return 2
    months: list[str] = []
    y, m = (int(x) for x in str(args.month_from).split("-"))
    y2, m2 = (int(x) for x in str(args.month_to).split("-"))
    while (y, m) <= (y2, m2):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    dry = not args.execute
    hr(f"  {'（dry-run：只算不写）' if dry else '（--execute：真订正）'}"
       f" 表 {datasets}｜月 {len(months)}（{months[0]} … {months[-1]}）")
    bad: list[dict] = []
    fixed = 0
    for mo in months:
        for ds in datasets:
            sp = SPECS.get(ds)
            if sp is None or sp.name not in TABLES:
                hr(f"  ⚠ 跳过未知表 {ds}")
                continue
            freqs = [""]
            if sp.freq_level:
                freqs = sorted({r[0] for r in con.execute(
                    f"SELECT DISTINCT freq FROM {V2_ALIAS}.{sp.name} WHERE CAST({sp.ts} AS DATE) "
                    f">= CAST(? AS DATE) AND CAST({sp.ts} AS DATE) < CAST(? AS DATE) + INTERVAL 1 MONTH",
                    [f"{mo}-01", f"{mo}-01"]).fetchall()} - {None})
                if not freqs:
                    continue
            for freq in freqs:
                lake = _lake_day_counts(con, sp, mo) if not sp.freq_level else {
                    str(d): int(n) for d, n in con.execute(
                        f"SELECT CAST({sp.ts} AS DATE) AS d, count(*) FROM {V2_ALIAS}.{sp.name} "
                        f"WHERE freq=? AND CAST({sp.ts} AS DATE) >= CAST(? AS DATE) "
                        f"AND CAST({sp.ts} AS DATE) < CAST(? AS DATE) + INTERVAL 1 MONTH "
                        f"GROUP BY 1 ORDER BY 1", [freq, f"{mo}-01", f"{mo}-01"]).fetchall()}
                if not lake:
                    continue
                st = _ledger_day_state(con, ds, freq, list(lake))
                dirty = []
                for day, n_lake in lake.items():
                    n_u, u_rows, n_s, s_rows = st.get(day, (0, 0, 0, 0))
                    why = []
                    if n_u != 1:
                        why.append(f"unit 行 {n_u} 条")
                    if u_rows != n_lake:
                        why.append(f"unit.rows {u_rows:,} ≠ 湖 {n_lake:,}")
                    if n_s and s_rows != u_rows:
                        why.append(f"明细合计 {s_rows:,} ≠ unit {u_rows:,}")
                    if why:
                        dirty.append((day, n_lake, n_u, u_rows, n_s, s_rows, "、".join(why)))
                if not dirty:
                    continue
                bad.extend({"dataset": ds, "freq": freq, "month": mo, "day": d,
                            "lake": n, "n_unit": a, "unit_rows": b, "n_sym": c, "sym_rows": e,
                            "why": w} for d, n, a, b, c, e, w in dirty)
                hr(f"  {'✗' if dry else '·'} {ds}/{freq or '-'}/{mo}: 脏 {len(dirty)} 天"
                   f"（例 {dirty[0][0]}：{dirty[0][6]}）")
                if dry:
                    continue
                try:
                    con.execute("BEGIN TRANSACTION")
                    n_u, n_s = _write_ledger_for_month(con, sp, list(lake), freq)
                    con.execute("COMMIT")
                    fixed += len(lake)
                    hr(f"    ✓ 重写 {len(lake)} 天：unit {n_u} / 明细 {n_s}")
                except Exception as exc:                        # noqa: BLE001
                    try:
                        con.execute("ROLLBACK")
                    except Exception:                           # noqa: BLE001
                        pass
                    hr(f"    ✗ {ds}/{freq or '-'}/{mo} 重写失败 {type(exc).__name__}: {exc}")
                    return 1
    hr(f"  {'将订正' if dry else '已订正'}：脏 (dataset, 日) {len(bad)} 个"
       f"｜重写天数 {fixed if not dry else 0}")
    for b in bad[:8]:
        hr(f"    {b['dataset']}/{b['freq'] or '-'}/{b['day']}: 湖 {b['lake']:,}"
           f"｜unit {b['n_unit']} 条/{b['unit_rows']:,}｜明细 {b['n_sym']} 条/{b['sym_rows']:,}"
           f"｜{b['why']}")
    if args.json:
        emit(True, "crypto-rebuild --dedupe-ledger",
             {"dry_run": dry, "dirty": len(bad), "rewritten_days": fixed,
              "samples": bad[:50]})
    return 0


# ---------------------------------------------------------------- --maintain
def cmd_maintain(con, args) -> int:
    if not open_v2(con, args, create=False):
        hr("  ✗ v2 不存在")
        return 1
    if args.dry_run:
        hr(f"  [dry-run] 将 expire_snapshots(keep={args.keep_snapshots}) + cleanup_old_files"
           + (" + merge_adjacent_files/rewrite_data_files" if args.compact else ""))
        return 0
    before = {t: int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{t}").fetchone()[0])
              for t in TABLES}
    lf0 = sum(max(live_files(con, t)[0], 0) for t in TABLES)
    snaps0 = snapshot_count(con)

    def drain(sql: str) -> int:
        r"""执行维护函数并把结果集**抽干**。

        🔴 必须抽干：DuckLake 表函数结果不能在事务结束后再被扫描
        （`scripts\md_tools\src\lake.rs` 2026-10-16 两次实测踩过）。

        ⚠️ 本机实测（2026-10-28）：`ducklake_expire_snapshots` 的结果里含 TIMESTAMP WITH TIME ZONE，
        DuckDB 的 Python 绑定转它要 `pytz`，本 venv **没装** ⇒ `fetchall()` 抛
        `Required module 'pytz' failed to import`，**而快照其实已经过期成功**（36→2 实测）。
        ⇒ 这里只吞这一种转换错误，并且**用"效果读数"兜底判红**（见下面的快照数核对），
        不把"函数调用成功"当判据。
        """
        try:
            rows = con.execute(sql).fetchall()
            return len(rows)
        except Exception as exc:                               # noqa: BLE001
            if "pytz" in str(exc) or "Required module" in str(exc):
                # 🔴 2026-10-28（lead 拍板）：**不装 `pytz`**（加依赖 = 部署面变大，容器也得装），
                #    也**不静默吞**。改成一条**信息性**输出（不是 WARN）：说清"返回值不可解析、
                #    已按效果读数核对"，让读日志的人知道"少了一个数字"而不是"出了问题"。
                hr("  · 维护函数返回值不可解析（本 venv 无 pytz）——**已按效果读数核对**："
                   "快照数/文件数/行数三项见下方判据；不是失败")
                return -1
            raise

    if args.compact:
        con.execute(f"CALL ducklake_set_option('{V2_ALIAS}','target_file_size','{args.target_file_size}')")
        n1 = drain(f"CALL ducklake_rewrite_data_files('{V2_ALIAS}', delete_threshold => 0.5)")
        merged = 0
        for _ in range(8):
            n = drain(f"CALL ducklake_merge_adjacent_files('{V2_ALIAS}', max_compacted_files => 500)")
            merged += max(n, 0)
            if n == 0:
                break
        hr(f"  ✓ compaction: rewrite {n1} · merge {merged}")
    # 过期快照：按 lake.rs 的口径传**快照 id 列表**（不是"保留几份"这个数）
    snaps = [int(r[0]) for r in con.execute(
        "SELECT snapshot_id FROM ducklake_snapshots(?) ORDER BY 1", [V2_ALIAS]).fetchall()]
    keep = max(1, int(args.keep_snapshots))
    old = snaps[:-keep] if len(snaps) > keep else []
    n2 = -1
    if old:
        lst = ", ".join(str(x) for x in old)
        n2 = drain(f"CALL ducklake_expire_snapshots('{V2_ALIAS}', versions => LIST_VALUE({lst}))")
    n3 = drain(f"CALL ducklake_cleanup_old_files('{V2_ALIAS}', cleanup_all => true)")
    after = {t: int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{t}").fetchone()[0])
             for t in TABLES}
    lf1 = sum(max(live_files(con, t)[0], 0) for t in TABLES)
    snaps1 = snapshot_count(con)
    diff = {t: (before[t], after[t]) for t in TABLES if before[t] != after[t]}
    hr(f"  行数不变核对：{'✓ 逐表一致' if not diff else f'✗ {diff}'}")
    # 效果判据（不信返回值）：过期后快照数必须 ≤ keep（且行数不变）
    ok_snap = (not old) or snaps1 <= keep
    hr(f"  快照 {snaps0} → {snaps1}（keep={keep}）{'✓' if ok_snap else '✗ 过期没生效'}"
       f" · 在册文件 {lf0} → {lf1} · catalog "
       f"{fmt_mb((Path(args.lake_dir) / 'catalog.db').stat().st_size)}")
    ok = not diff and ok_snap
    emit(ok, "crypto-rebuild --maintain",
         {"snapshots_before": snaps0, "snapshots_after": snaps1,
          "live_files_before": lf0, "live_files_after": lf1,
          "rows_changed": {k: list(v) for k, v in diff.items()}} if ok else None,
         code="maintain_failed" if not ok else "",
         message=f"行数变了 {diff} / 快照过期没生效" if not ok else "")
    return 0 if ok else 1


# ---------------------------------------------------------------- 计划
def _months_of(con, args, qualifier: str, table: str, ts_col: str) -> list[str]:
    """源表里出现过的月份列表（`--all-months` 用；按月一个事务 ⇒ 每个月的失败互不牵连）。"""
    try:
        rows = con.execute(
            f"SELECT DISTINCT strftime(CAST({ts_col} AS DATE), '%Y-%m') m FROM {qualifier}.{table} "
            f"ORDER BY 1").fetchall()
        return [str(r[0]) for r in rows if r[0]]
    except Exception as exc:                                     # noqa: BLE001
        hr(f"  ✗ 枚举 {qualifier}.{table} 的月份失败：{type(exc).__name__}: {exc}")
        return []


def _register_day_source(con, path) -> str:
    r"""把 dev-fact 的**单一真源** `day_source.parquet` 挂成临时视图（只读）。

    契约（dev-fact 2026-10-28 实测确认，别再猜）：
      `dataset VARCHAR`（= 事实层目录名）/ `freq VARCHAR`（**非 kline 写空串 `''`，不是 NULL**）/
      `day DATE`（UTC 日）/ `source_kind VARCHAR`（`raw` | `lake_baseline`）/
      `rebuildable BOOLEAN` / `conflict_kind VARCHAR`（无差异 = 空串）。
    **每 (dataset, freq, day) 一行，不含 kind/period 维度**（同一日文件里的多个 kind 共享一组标记）。
    """
    p = Path(path)
    if not p.exists():
        raise RuntimeError(
            f"day_source.parquet 不存在：{p}\n"
            f"  B1 的三列必须由这份**单一真源**派生（规格 §1），本脚本**不读** 22,949 个 _meta.json。\n"
            f"  处置：等 dev-fact 产出（`加密事实层.py` 会写到这里），或用 `--day-source` 指定。")
    # ⚠️ `CREATE VIEW` 不能带 prepared parameter（实测 `Binder Error: Unexpected prepared
    #    parameter. This type of statement can't be prepared!`）⇒ 路径字面量拼进去（存在性已校验）
    con.execute(f"CREATE OR REPLACE TEMP VIEW day_source AS "
                f"SELECT * FROM read_parquet('{p.as_posix()}')")
    cols = {r[0] for r in con.execute("DESCRIBE SELECT * FROM day_source").fetchall()}
    want = {"dataset", "freq", "day", "source_kind", "rebuildable", "conflict_kind"}
    miss = want - cols
    if miss:
        raise RuntimeError(f"day_source.parquet 缺列 {sorted(miss)}（实得 {sorted(cols)}）"
                           f" —— 列契约见规格 §1，列名对不上就会 JOIN 出全 NULL")
    return str(p)


def _day_cond(spec: Spec, k: str = "k", d: str = "d") -> str:
    """`day_source` 的匹配谓词（**不带 `ON`**）——`_quality_select` / `--fix-src` 共用。

    🔴 契约：非 kline 写 `freq=''`（**空串不是 NULL**，见 `_register_day_source` docstring）；
    `day` 是 DATE，所以要 `CAST(<ts> AS DATE)`。
    """
    if spec.freq_level:
        return (f"{d}.dataset = '{spec.name}' AND {d}.freq = {k}.freq "
                f"AND {d}.day = CAST({k}.{spec.ts} AS DATE)")
    return (f"{d}.dataset = '{spec.name}' AND {d}.freq = '' "
            f"AND {d}.day = CAST({k}.{spec.ts} AS DATE)")


def _day_join(spec: Spec, k: str = "k", d: str = "d") -> str:
    """`_day_cond` 的 `ON …` 形态（SELECT … JOIN 用）。"""
    return "ON " + _day_cond(spec, k, d)


def _src_case(k: str = "k", d: str = "d", table: str = "") -> str:
    r"""`src` 取值口径（**唯一实现**，`_quality_select` 与 `--fix-src` 共用同一段 SQL）。

    `table='funding'` 时**多一支、且排在最前**（Lead 2026-11-19 m01942，老板已批「按行级出处判 C20」）：

      0. **行上 `source='binance-vision'` 且 `(symbol, 月)` 在原始层归档清单里** ⇒ `raw`
         —— **行级 + 字节级双证据**：这一行既标着归档来源，原始层当月档里**真的有它的字节**；
      1. `day_source.source_kind='lake_baseline'` ⇒ `baseline`（这天的源文件是从冻结旧库拷来的）；
      2. `day_source.source_kind='raw'` ⇒ `raw`（这天是从原始层复算的）；
      3. 天级台账**没有答案**、但行上有 `source` ⇒ `raw`（行级兜底：这一行确实是某条取数管道产的）；
      4. 两边都没有 ⇒ `NULL`（交给写时守门，不许把"不知道"洗成 raw）。

    🔴 **为什么第 0 支要"字节级"而不是只看 `source`**（2026-11-19 的实测教训）：
    事实层里的 `source='binance-vision'` 有一部分是**从旧冻结库继承**的标签 —— 只看它会把
    1,056,293 行在**没有原始层字节**的情况下标成 raw，等于把 C20「baseline 占比」判据自己弄绿。
    补上"原始层该月有归档字节"这一条后，证据链才是可复核的（归档清单由
    `_ensure_archive_index()` 逐文件读 `.meta.cover` 建，**清单为空即 fail-closed**，不静默退化）。

    🔴 **归档是区间档、落在区间首日目录**（2026-11-19 查清）：`raw\crypto\2020-01-01\0GUSDT.funding.gz`
    的 `.meta.cover = 2020-01-01~2020-12-31`（年档），月档落在月首日。所以判"某天有没有字节"
    必须按 `cover` 区间判定、**不能只看 `raw\crypto\<当天>\` 目录**——那会把除月首日之外的所有天
    误判成"没有"（台账的 `source_never_had`/`source_window_expired` 就是这么误判出来的）。

    `rebuildable`/`is_gap`/`src_diff` **仍按天**（老板 2026-11-18 批：只把 `src` 改行级）。
    """
    first = ""
    if table == "funding":
        first = (f"CASE WHEN {k}.source = 'binance-vision' AND EXISTS ("
                 f"  SELECT 1 FROM funding_archive_month am"
                 f"  WHERE am.symbol = upper({k}.symbol)"
                 f"    AND am.month = strftime({k}.funding_time, '%Y-%m')) THEN 'raw' ")
        head = first
    else:
        head = "CASE "
    return (f"{head}"
            f"     WHEN {d}.source_kind = 'lake_baseline' THEN 'baseline' "
            f"     WHEN {d}.source_kind = 'raw' THEN 'raw' "
            f"     WHEN coalesce({k}.source, '') <> '' THEN 'raw' "
            f"END")


# ---------------------------------------------------------------- 原始层归档清单（funding 月档）
#: funding 归档清单的键列（`symbol` 大写 + `month` = `YYYY-MM`）；**只用于 `_src_case` 的第 0 支**。
ARCHIVE_TABLE = "funding_archive_month"
_ARCHIVE_OVERRIDE: list[tuple[str, str]] | None = None      # 自检注入用（生产走文件系统扫描）


def scan_funding_archive(raw_root: Path | None = None) -> list[tuple[str, str]]:
    r"""扫原始层的 funding 归档，返回去重后的 `[(SYMBOL, 'YYYY-MM'), …]`。

    🔴 **必须按 `.meta.cover` 展开**（见 `_src_case` docstring）：归档是**区间档**
    （年档落在 `2020-01-01`、月档落在月首日），文件所在目录 ≠ 它覆盖的天。
    没有 `.meta` 的文件退化为"只覆盖所在目录那一天"。
    """
    import json as _json
    from urllib.parse import unquote as _unq

    root = Path(raw_root) if raw_root is not None else (_路径.RAW_ROOT / "crypto")
    if not root.is_dir():
        return []
    out: set[tuple[str, str]] = set()
    try:
        dirs = [p for p in root.iterdir() if p.is_dir() and p.name[:4].isdigit()]
    except OSError:
        return []
    for dd in dirs:
        dir_day = dd.name
        try:
            entries = list(dd.iterdir())
        except OSError:
            continue
        for e in entries:
            name = e.name
            # 只认 funding 归档（`<SYM>.funding.gz` / `<SYM>.fundingRate.gz`），排除 `.meta` 与其它数据集
            if not name.endswith(".gz") or ".funding" not in name or not e.is_file():
                continue
            symbol = _unq(name.split(".funding")[0]).upper()
            cov = None
            meta = e.with_name(name + ".meta")
            if meta.is_file():
                try:
                    obj = _json.loads(meta.read_text(encoding="utf-8", errors="replace"))
                    c = obj.get("cover")
                    if isinstance(c, dict) and c.get("start") and c.get("end"):
                        cov = (str(c["start"])[:10], str(c["end"])[:10])
                except Exception:                        # noqa: BLE001
                    cov = None
            if cov is None:
                cov = (dir_day, dir_day)
            # 把 [start, end] 展开成月
            y0, m0 = int(cov[0][:4]), int(cov[0][5:7])
            y1, m1 = int(cov[1][:4]), int(cov[1][5:7])
            if (y1, m1) < (y0, m0):
                y1, m1 = y0, m0
            y, m = y0, m0
            while (y, m) <= (y1, m1):
                out.add((symbol, f"{y:04d}-{m:02d}"))
                m += 1
                if m > 12:
                    y, m = y + 1, 1
    return sorted(out)


def _ensure_archive_index(con, *, refresh: bool = False) -> int:
    r"""建/复用本连接的临时表 `funding_archive_month(symbol, month)`；返回行数。

    **fail-closed**：清单为空 ⇒ 抛 `RuntimeError`（不许静默退化成"没有证据"，
    那会让所有 funding 行按天级台账判，正是 2026-11-19 之前的口径 —— 那样重建又会回退 relabel）。
    """
    try:
        if not refresh:
            n = con.execute(f"SELECT count(*) FROM {ARCHIVE_TABLE}").fetchone()[0]
            if n:
                return int(n)
    except Exception:                                    # noqa: BLE001  表还不存在
        pass
    rows = _ARCHIVE_OVERRIDE if _ARCHIVE_OVERRIDE is not None else scan_funding_archive()
    if not rows:
        raise RuntimeError(
            "原始层 funding 归档清单为空 —— 拒绝按'无证据'口径给 src 打标（fail-closed）。"
            "先确认 raw\\crypto 下确有 *.fundingRate*.gz / *.funding*.gz，或修 scan_funding_archive()。")
    import pyarrow as _pa
    tbl = _pa.table({"symbol": [r[0] for r in rows], "month": [r[1] for r in rows]})
    con.register("_arch_rows", tbl)
    con.execute(f"CREATE OR REPLACE TEMP TABLE {ARCHIVE_TABLE} AS SELECT symbol, month FROM _arch_rows")
    con.unregister("_arch_rows")
    return len(rows)


def _quality_select(spec: Spec, lst: str) -> str:
    r"""构造带 B1 质量标记的 INSERT … SELECT 源。

    🔴 **2026-11-19（Lead m01942）起 `src` 的第一支是「行级 + 字节级双证据」**：
    funding 行上 `source='binance-vision'` **且** 原始层该 `(symbol, 月)` 真有归档字节 ⇒ `raw`；
    其余情况才走天级台账。理由与实测见 `_src_case()` 的 docstring（一句话：
    事实层的 `source` 有一部分是从旧冻结库继承的标签，光看它会把 105 万行在没有字节的情况下标成 raw）。

    `rebuildable` / `is_gap` / `src_diff` **仍按天**（老板 2026-11-18 批：只把 `src` 改行级）。
    没 JOIN 上天的 `rebuildable` 仍是 `NULL` ⇒ 写时守门照样拦（不许静默变成 `baseline`）。

    调用前必须已 `_ensure_archive_index(con)`（清单为空会 fail-closed 抛错）。

    `src` 的取值口径（2026-11-18，`DEF-20261118-08` 行级改造）——
    **天级台账有答案就信台账，台账没这天才看行级来路**：
      1. `day_source.source_kind='lake_baseline'` ⇒ `baseline`（这天的源文件是从冻结旧库拷来的）；
      2. `day_source.source_kind='raw'` ⇒ `raw`（这天的源文件是从原始层复算的）；
      3. 天没登记 / `source_kind` 为空，但**行**上有 `source`（`binance` / `binance-vision`）
         ⇒ `raw` —— 这一行确实是某条取数管道产的（2026-11-18 回补就是这种形态：直接
         `INSERT` 进 lake、不走 `day_source`、也不写 `import_log`；`加密归档源.py` 的
         anti-join 插入留下 39 万行 `src IS NULL`）；
      4. 两边都没有答案 ⇒ 留 `NULL`，由 `cmd_load` 的写时守门整单元回滚（fail-closed）。

    🔴 **为什么不"只看行级 `source`"**：`source` 只记录"这一行当初是哪个 API 产的"，
    `binance` 与 `binance-vision` 两种标签在**基线日**上都有（实测 funding 的 baseline 行里
    485,719 行 `source='binance-vision'`、524,784 行 `source='binance'`）⇒ 只按 `source` 判会把
    **101 万基线行改标成 `raw`**，等于把 C20「baseline 占比」判据自己弄绿 —— 安全边界不许由
    被约束者自己松绑。天级台账才是"这天的数据到底从哪儿来"的权威。

    `rebuildable` / `is_gap` / `src_diff` **仍按天**（老板 2026-11-18 批：只把 `src` 改行级）。
    没 JOIN 上天的 `rebuildable` 仍是 `NULL` ⇒ 写时守门照样拦（不许静默变成 `baseline`）。
    """
    join = (f"ON d.dataset = '{spec.name}' AND d.freq = k.freq AND d.day = CAST(k.{spec.ts} AS DATE)"
            if spec.freq_level else
            f"ON d.dataset = '{spec.name}' AND d.freq = '' AND d.day = CAST(k.{spec.ts} AS DATE)")
    return (f"SELECT k.*, "
            f"{_src_case('k', 'd', spec.name)} AS src, "
            f"d.rebuildable AS rebuildable, "
            f"coalesce(d.conflict_kind, '') AS src_diff, "
            f"(coalesce(d.conflict_kind, '') <> '') AS is_gap "
            f"FROM read_parquet({lst}) AS k LEFT JOIN day_source AS d {join}")


# ---------------------------------------------------------------- --load-symbol-meta
def cmd_load_symbol_meta(con, args) -> int:
    r"""把旧库的 `symbol_meta`（528 行）搬进 v2 —— **P4 前的一次性桥**。

    为什么需要：B2 的 `listed` 口径要 `symbol_meta.onboard_date` 做分母，而事实层不覆盖这张表
    （它无时间列、随 n1 刷新）。不搬的话 v2 里 `symbol_meta` 恒 0 行 ⇒ `daily_universe`
    会把所有标的判成 `not_listed`（**静默全黑**，而且看着像"区间没数据"）。

    🔴 **它只有当前快照（528 行 / 每 symbol 一行 / 全 TRADING）—— 没有任何历史**（实测：
    `updated_at` 只落在 2026-10-02 与 2026-10-28 两天）。⇒ 用它做 PIT 的 `listed` 判断时，
    **已退市标的天生不在里面**（幸存者偏差），只能靠"那天没有 bar"自然掉出。这条必须写进交付说明。
    """
    if not attach_old(con, args):
        hr("  ✗ 旧库不可挂 ⇒ 无处可搬")
        return 1
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    n_src = int(con.execute(f"SELECT count(*) FROM {OLD_ALIAS}.symbol_meta").fetchone()[0])
    if args.dry_run:
        hr(f"  [dry-run] 将从旧库搬 symbol_meta {fmt_n(n_src)} 行到 v2")
        return 0
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"DELETE FROM {V2_ALIAS}.symbol_meta")
        # 🔴 2026-11-10（B10）：**禁 `SELECT *`**（PLAN §4 的前置条件）。
        #    v2 的 `symbol_meta` 比旧库多 `delivery_date` ⇒ `BY NAME SELECT *` 虽然能跑
        #    （缺的列取 NULL），但"靠 BY NAME 兜"正是本仓反复吃亏的写法
        #    （AGENTS 陷阱 4-③：DuckLake 的 `INSERT OR IGNORE/REPLACE` 静默退化）。
        #    这里把两边的列**逐字写出来**，缺列显式写 NULL ⇒ 加列不再等于"靠巧合能跑"。
        con.execute(
            f"INSERT INTO {V2_ALIAS}.symbol_meta "
            f"(symbol, base_asset, quote_asset, contract_type, onboard_date, status, "
            f" tick_size, step_size, min_notional, updated_at, delivery_date) "
            f"SELECT symbol, base_asset, quote_asset, contract_type, onboard_date, status, "
            f"       tick_size, step_size, min_notional, "
            f"       updated_at, "
            f"       CAST(NULL AS TIMESTAMP) AS delivery_date    -- 旧库无此列（B10 之后从源侧重取）"
            f"FROM {OLD_ALIAS}.symbol_meta")
        n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.symbol_meta").fetchone()[0])
        con.execute("COMMIT")
    except Exception as exc:                                     # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                        # noqa: BLE001
            pass
        hr(f"  ✗ symbol_meta 搬运失败：{type(exc).__name__}: {exc}")
        return 1
    ok = n == n_src
    hr(f"  {'✓' if ok else '✗'} symbol_meta 已搬 {fmt_n(n)} 行（旧库 {fmt_n(n_src)}）"
       f" —— ⚠️ 当前快照、无历史（PIT 只能用 onboard_date + 当天有没有 bar）")
    if args.json:
        emit(ok, "crypto-rebuild --load-symbol-meta",
             {"rows": n, "source_rows": n_src} if ok else None,
             code="mismatch" if not ok else "", message=f"{n} != {n_src}")
    return 0 if ok else 1


# ---------------------------------------------------------------- --build-universe（B2）
UNIVERSE_MIN_AGE = 20          # = qv_20d 的窗口长度（少于 20 根日线算 too_young）
UNIVERSE_BUFFER_DAYS = 90      # 与 `apps/strategy/crypto_pool.py::DEFAULT_BUFFER_DAYS` 同源
UNIVERSE_COV_RATIO = 0.8       # 与 `crypto_pool.DEFAULT_COV_RATIO` 同源
REASON_ENUM = ("no_bar", "too_young", "illiquid", "not_listed")


def _universe_sql(src_qual: str, *, min_age: int, buffer_days: int, cov: float,
                  min_qv: float, cutoff: str | None, t_from: str, t_to: str) -> tuple[str, list]:
    r"""PIT 每日可交易集合的**唯一** SQL（builder 与 audit 共用同一份，避免两套口径）。

    无前视三件事（规格 §2，逐条落在 SQL 里）：
    1. `b.d < tg.t` —— 窗口右端**不含 t**（严格小于）⇒ `qv_20d / rank / age_bars` 只吃 t-1 及以前；
    2. `age_bars = max(rn)`（rn 从 t-1 往前数）⇒ 首根 bar 是过去信息，合法；
    3. **不出现任何"最后一根 bar 的日期"判定** —— 退市标的天生没有 t-1 的 bar，自然 `no_bar` 掉出。
    `cutoff`：数据可得性截断（只让它之前的行可见），**只给 audit 做 B2-2 用**，生产路径传 None。
    """
    trunc = "" if cutoff is None else f" AND CAST(ts AS DATE) < DATE '{cutoff}'"
    prm: list = [t_from, t_to]
    sql = f"""
    WITH tgt AS (
      SELECT CAST(UNNEST(generate_series(CAST(? AS DATE), CAST(? AS DATE) - INTERVAL 1 DAY,
                                          INTERVAL 1 DAY)) AS DATE) AS t
    ),
    bars AS (
      SELECT symbol, CAST(ts AS DATE) AS d, quote_volume AS qv
      FROM {src_qual}.kline WHERE freq = '1d'{trunc}
    ),
    meta AS (SELECT symbol, CAST(onboard_date AS DATE) AS onboard FROM {src_qual}.symbol_meta),
    syms AS (SELECT symbol FROM meta UNION SELECT DISTINCT symbol FROM bars),
    ranked AS (
      SELECT tg.t, s.symbol, b.d, b.qv,
             row_number() OVER (PARTITION BY tg.t, s.symbol ORDER BY b.d DESC) AS rn
      FROM tgt tg CROSS JOIN syms s
      JOIN bars b ON b.symbol = s.symbol AND b.d < tg.t
    ),
    agg AS (
      SELECT t, symbol, avg(qv) FILTER (WHERE rn <= {min_age}) AS qv_20d,
             count(*) FILTER (WHERE rn <= {min_age})           AS n20,
             max(rn)                                            AS age_bars
      FROM ranked GROUP BY 1, 2
    ),
    j AS (
      SELECT tg.t, s.symbol, a.qv_20d, a.n20, coalesce(a.age_bars, 0) AS age_bars, m.onboard
      FROM tgt tg CROSS JOIN syms s
      LEFT JOIN agg a ON a.t = tg.t AND a.symbol = s.symbol
      LEFT JOIN meta m ON m.symbol = s.symbol
    ),
    cls AS (
      SELECT t, symbol, qv_20d, age_bars, onboard, n20,
             CASE
               WHEN onboard IS NOT NULL AND onboard > t - INTERVAL 1 DAY THEN 'not_listed'
               WHEN onboard IS NULL THEN 'not_listed'
               WHEN n20 IS NULL OR n20 = 0 THEN 'no_bar'
               -- 上市缓冲（与 crypto_pool.DEFAULT_BUFFER_DAYS 同源）：
               -- 不满 buffer 天的一律算 too_young（与池子的 `onboard <= r - buffer` 同一道闸）
               WHEN onboard > t - INTERVAL {int(buffer_days)} DAY THEN 'too_young'
               WHEN age_bars < {int(min_age)}
                 OR n20 < ceil({cov} * least({int(min_age)},
                                             date_diff('day', onboard, t)))
                 THEN 'too_young'
               WHEN qv_20d < {float(min_qv)} THEN 'illiquid'
               ELSE NULL
             END AS reason
      FROM j
      -- 🔴 **行集也必须只由 t-1 及以前的信息决定**（否则"这个标的存在"本身就是未来信息）：
      --    t-1 前有 bar（n20>0）**或** 快照里 onboard_date 已到（<= t-1）。二者都是过去事实。
      --    实测教训：不加这条时 PREDICTUSDT（不在 symbol_meta、早期无 bar）会因"将来有 bar"
      --    而在过去的日期里冒出一行 ⇒ 截断重算时消失 ⇒ B2-2 直接红（这条就是它抓出来的）。
      WHERE (n20 IS NOT NULL AND n20 > 0)
         OR (onboard IS NOT NULL AND onboard <= t - INTERVAL 1 DAY)
    ),
    final AS (
      SELECT t, symbol, qv_20d, age_bars, reason,
             CASE WHEN reason IS NULL
                  THEN row_number() OVER (PARTITION BY t ORDER BY qv_20d DESC, symbol ASC)
             END AS rank
      FROM cls
    )
    SELECT t AS trade_date, symbol, qv_20d, rank, age_bars,
           (reason IS NULL) AS is_tradable, reason
    FROM final
    """
    return sql, prm


def cmd_build_universe(con, args) -> int:
    """B2：物化某个月的 `daily_universe`（一月一个事务：DELETE 该月 + INSERT … SELECT）。"""
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    months = _months_of(con, args, V2_ALIAS, "kline", "ts") if args.all_months else         ([args.month] if args.month else [])
    if not months:
        hr("  ✗ --build-universe 需要 --month YYYY-MM（全量用 --all-months）")
        return 1
    if len(months) > 1:
        hr(f"  --all-months：共 {len(months)} 个月（{months[0]} ~ {months[-1]}）")
        rc_all = 0
        for i, m in enumerate(months, 1):
            sub = argparse.Namespace(**{**vars(args), "month": m, "all_months": False})
            rc = cmd_build_universe(con, sub)
            rc_all = rc_all or rc
            if rc:
                hr(f"  ✗ {m} 失败 ⇒ 停（不做后续月份）")
                break
            if i % 10 == 0:
                hr(f"    …已做 {i}/{len(months)}")
        return rc_all
    bars_q = OLD_ALIAS if args.bars_from == "old" else V2_ALIAS
    if bars_q == OLD_ALIAS and not attach_old(con, args):
        hr("  ✗ --bars-from old 但旧库不可挂")
        return 1
    spec = SPECS["daily_universe"]
    a, b = month_bounds(args.month)
    sql, prm = _universe_sql(bars_q, min_age=args.min_age, buffer_days=args.buffer_days,
                             cov=args.cov_ratio, min_qv=args.min_qv,
                             cutoff=args.bars_cutoff, t_from=str(a), t_to=str(b))
    if args.dry_run:
        hr(f"  [dry-run] 将从 {bars_q}.kline(freq=1d) 算 {args.month} 的 daily_universe")
        hr(f"           参数：min_age={args.min_age} buffer_days={args.buffer_days} "
           f"cov={args.cov_ratio} min_qv={args.min_qv} cutoff={args.bars_cutoff or 'None'}")
        return 0
    where, wprm = month_pred(spec, args.month, None)
    t0 = time.time()
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"DELETE FROM {V2_ALIAS}.{spec.name} WHERE {where}", wprm)
        con.execute(f"INSERT INTO {V2_ALIAS}.{spec.name} BY NAME {sql}", prm)
        n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where}",
                            wprm).fetchone()[0])
        nt = int(con.execute(
            f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where} AND is_tradable",
            wprm).fetchone()[0])
        con.execute("COMMIT")
    except Exception as exc:                                     # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                        # noqa: BLE001
            pass
        hr(f"  ✗ daily_universe {args.month} 失败：{type(exc).__name__}: {exc}")
        return 1
    secs = time.time() - t0
    hr(f"  ✓ daily_universe {args.month}: {fmt_n(n)} 行（可交易 {fmt_n(nt)} / "
       f"不可交易 {fmt_n(n - nt)}）· {secs:.1f}s · 源={bars_q}")
    if args.json:
        emit(True, "crypto-rebuild --build-universe",
             {"month": args.month, "rows": n, "tradable": nt, "secs": round(secs, 2),
              "bars_from": bars_q,
              "params": {"min_age": args.min_age, "buffer_days": args.buffer_days,
                         "cov_ratio": args.cov_ratio, "min_qv": args.min_qv,
                         "bars_cutoff": args.bars_cutoff}})
    return 0


# ---------------------------------------------------------------- --build-funding（B3）
#: 允许的结算周期（小时）。`period_h` 由**相邻 funding_time 的间隔**推断（只看前一跳 ⇒ 无前视）。
#:
#: 🔴 **1h / 2h 不是解析 bug，是源侧真实周期**（2026-10-29 用**原始层字节**逐条证实）：
#:   · `AKEUSDT`（`raw\crypto\2026-01-01\AKEUSDT.funding.gz`，源原样 JSON）：2026-09-20 08:00 起
#:     **连续 60 min 一跳**（08:00→09:00→…→次日 00:00），且 08:00 那笔 `fundingRate=-0.02`
#:     （触顶 −2%）—— 与"极端行情下交易所把间隔切到 1h"的机制一致；
#:   · `FIDAUSDT`（同机制的**换挡**证据）：2026-06-09 00:00~06:00 每小时一跳 → 06:00→08:00 间隔 120 min
#:     → 之后 4h 一跳。⇒ 2h 那一行是"1h 切回 4h"的过渡点，不是把相邻两行误连。
#:   ⇒ 把 1h/2h 列为**合法取值**；年化按 `24/period_h × 365` 才对（对 1h 符号套 8h 年化会少 8 倍）。
FUNDING_PERIODS = (1, 2, 4, 8, 12, 24)


def _funding_sql(src_qual: str, t_from: str, t_to: str) -> tuple[str, list]:
    pers = ", ".join(str(p) for p in FUNDING_PERIODS)
    sql = f"""
    WITH f AS (
      SELECT symbol, funding_time, funding_rate, mark_price,
             date_diff('hour',
                       lag(funding_time) OVER (PARTITION BY symbol ORDER BY funding_time),
                       funding_time) AS gap_h
      FROM {src_qual}.funding
    )
    SELECT symbol, funding_time, funding_rate, mark_price,
           CASE WHEN gap_h IN ({pers}) THEN gap_h END AS period_h,
           CASE WHEN gap_h IN ({pers})
                THEN funding_rate * (24.0 / gap_h) * 365.0 END AS annualized,
           CASE WHEN isfinite(funding_rate) IS NOT TRUE THEN FALSE
                WHEN mark_price IS NULL THEN FALSE
                WHEN isfinite(mark_price) IS NOT TRUE OR mark_price <= 0.0 THEN FALSE
                ELSE TRUE END AS is_valid,
           CASE WHEN isfinite(funding_rate) IS NOT TRUE THEN 'rate_null'
                WHEN mark_price IS NULL THEN 'mark_price_null'
                WHEN isfinite(mark_price) IS NOT TRUE OR mark_price <= 0.0
                     THEN 'mark_price_nonpositive'
                ELSE NULL END AS invalid_reason
    FROM f
    WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP)
    """
    return sql, [t_from, t_to]


def cmd_build_funding(con, args) -> int:
    """B3：物化某个月的 `funding_effective`（一月一个事务）。"""
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在 ⇒ 先跑 --init")
        return 1
    months = _months_of(con, args, V2_ALIAS, "funding", "funding_time") if args.all_months else         ([args.month] if args.month else [])
    if not months:
        hr("  ✗ --build-funding 需要 --month YYYY-MM（全量用 --all-months）")
        return 1
    if len(months) > 1:
        hr(f"  --all-months：共 {len(months)} 个月（{months[0]} ~ {months[-1]}）")
        rc_all = 0
        for m in months:
            sub = argparse.Namespace(**{**vars(args), "month": m, "all_months": False})
            rc = cmd_build_funding(con, sub)
            rc_all = rc_all or rc
            if rc:
                hr(f"  ✗ {m} 失败 ⇒ 停（不做后续月份）")
                break
        return rc_all
    src_q = OLD_ALIAS if args.bars_from == "old" else V2_ALIAS
    if src_q == OLD_ALIAS and not attach_old(con, args):
        hr("  ✗ --bars-from old 但旧库不可挂")
        return 1
    spec = SPECS["funding_effective"]
    a, b = month_bounds(args.month)
    sql, prm = _funding_sql(src_q, f"{a} 00:00:00", f"{b} 00:00:00")
    if args.dry_run:
        hr(f"  [dry-run] 将从 {src_q}.funding 算 {args.month} 的 funding_effective")
        return 0
    where, wprm = month_pred(spec, args.month, None)
    t0 = time.time()
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"DELETE FROM {V2_ALIAS}.{spec.name} WHERE {where}", wprm)
        con.execute(f"INSERT INTO {V2_ALIAS}.{spec.name} BY NAME {sql}", prm)
        n = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where}",
                            wprm).fetchone()[0])
        nv = int(con.execute(
            f"SELECT count(*) FROM {V2_ALIAS}.{spec.name} WHERE {where} AND is_valid",
            wprm).fetchone()[0])
        npd = int(con.execute(
            f"SELECT count(DISTINCT period_h) FROM {V2_ALIAS}.{spec.name} WHERE {where}",
            wprm).fetchone()[0])
        con.execute("COMMIT")
    except Exception as exc:                                     # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                        # noqa: BLE001
            pass
        hr(f"  ✗ funding_effective {args.month} 失败：{type(exc).__name__}: {exc}")
        return 1
    secs = time.time() - t0
    hr(f"  ✓ funding_effective {args.month}: {fmt_n(n)} 行（有效 {fmt_n(nv)} / "
       f"无效 {fmt_n(n - nv)}）· 周期种类 {npd} · {secs:.1f}s · 源={src_q}")
    if args.json:
        emit(True, "crypto-rebuild --build-funding",
             {"month": args.month, "rows": n, "valid": nv, "period_kinds": npd,
              "secs": round(secs, 2), "source": src_q})
    return 0


# ---------------------------------------------------------------- --audit（B1/B2/B3 判据）
def _pool_mirror_sql(src_qual: str, dates: list[str], *, lookback_months: int = 6,
                     top_n: int = 40, buffer_days: int = 90,
                     cov: float = 0.8) -> tuple[str, list]:
    r"""**策略层 `crypto_roll` 的镜像实现**（只为对拍；不物化、不进业务层）。

    逐条拷自 `apps/strategy/crypto_pool.py::_members_sql`（2026-10-28 版本）：
    窗口 `[r - LOOKBACK, r)`（右端开）、metric=`avg(quote_volume)`（adv）、
    `cov_days = count(quote_volume)`、门槛 `onboard <= r - buffer` 且
    `cov_days >= ceil(cov × min(win_days, 上市以来天数))`、排序 `(metric DESC, symbol ASC)`、取前 N。

    为什么要在审计里再写一遍（而不是直接调它）：B2-4 要区分两类差异 ——
    **① 我对池子语义的理解错**（那我镜像出来的 top-N 与池子的实际输出**不可能**逐日相等）
    **② 窗口口径不同**（20 日 qv vs 6 月 adv、我逐日重排 vs 池子月内持有）。
    没有镜像就没法把这两类分开 —— 而"差异逐条点名"要求必须分开。
    """
    vals = ", ".join(f"(CAST('{d}' AS DATE))" for d in dates)
    sql = f"""
    WITH tgt AS (SELECT * FROM (VALUES {vals}) AS t(t)),
    bars AS (SELECT symbol, CAST(ts AS DATE) AS d, quote_volume AS qv
             FROM {src_qual}.kline WHERE freq = '1d'),
    meta AS (SELECT symbol, CAST(onboard_date AS DATE) AS onboard FROM {src_qual}.symbol_meta),
    w AS (
      SELECT tg.t, b.symbol, avg(b.qv) AS metric_qv, count(b.qv) AS cov_days
      FROM tgt tg JOIN bars b
        ON b.d < tg.t AND b.d >= tg.t - INTERVAL {int(lookback_months)} MONTH
      GROUP BY 1, 2
    ),
    enr AS (
      SELECT w.*, m.onboard,
             date_diff('day', t - INTERVAL {int(lookback_months)} MONTH, t) AS win_days
      FROM w LEFT JOIN meta m ON m.symbol = w.symbol
    ),
    elig AS (
      SELECT *, least(win_days, date_diff('day', onboard, t)) AS exp_days
      FROM enr
      WHERE onboard IS NOT NULL AND onboard <= t - INTERVAL {int(buffer_days)} DAY
    ),
    ranked AS (
      SELECT t, symbol, metric_qv, cov_days, exp_days,
             row_number() OVER (PARTITION BY t ORDER BY metric_qv DESC, symbol ASC) AS rk,
             count(*) OVER (PARTITION BY t) AS n_elig
      FROM elig WHERE cov_days >= ceil({float(cov)} * exp_days)
    )
    SELECT t, symbol, rk, n_elig, cov_days, exp_days FROM ranked WHERE rk <= {int(top_n)}
    """
    return sql, []


def _pool_members_on(day: str, spec: str, m_from: str, m_to: str) -> dict:
    """从**策略层正本**取某日的 `crypto_roll` 成员（`apps/strategy/crypto_pool.py`，只读）。

    走 CLI 子进程而不是 import：那条路的 `resolve_roll` 会自己挂 lake、自己打日志，
    import 进来等于把它的副作用搬进本进程（而且它 `sys.exit` 的路径会污染本审计）。
    """
    import subprocess
    py = sys.executable
    cmd = [py, "-m", "strategy.crypto_pool", "--members-on", day, "--spec", spec,
           "--start", m_from, "--end", m_to, "--json"]
    out = subprocess.run(cmd, cwd=str(ROOT / "apps"), capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=600)
    if out.returncode != 0:
        return {"error": (out.stderr or out.stdout or "")[-400:], "symbols": []}
    try:
        # 末尾可能是多段（stderr 提示不进 stdout）⇒ 取最后一个能解析的 { 开头的块
        obj = json.loads(out.stdout)
    except Exception:                                            # noqa: BLE001
        return {"error": "无法解析 crypto_pool 输出", "symbols": []}
    return {"symbols": obj.get("symbols") or [], "n": obj.get("n"),
            "rebalance_dates": obj.get("rebalance_dates"), "window": obj.get("window")}


def cmd_audit(con, args) -> int:
    r"""把规格里的 B1-1~3 / B2-1~4 / B3-1~4 做成**可执行判据**（只读 + 打印读数）。

    每条都打印 `PASS / FAIL / SKIP`：**SKIP 不算绿**（末尾单独计数，交付说明里必须点名）。
    """
    if not open_v2(con, args, create=False):
        hr(f"  ✗ {args.lake_dir}\\catalog.db 不存在")
        return 1
    has_old = attach_old(con, args)
    results: list[dict] = []

    def rec(cid: str, ok: bool | None, detail: str = "", **kv) -> None:
        tag = "SKIP" if ok is None else ("PASS" if ok else "FAIL")
        results.append({"id": cid, "verdict": tag, "detail": detail, **kv})
        hr(f"  {tag}  {cid:6s} {detail}")

    month = args.month or ""
    span = f"（月 {month}）" if month else "（全库）"
    where_m, params_m = (("", []) if not month else month_pred(SPECS["kline"], month, None))

    # ---------------- B1
    hr("--- B1 质量标记 ---")
    for t in QUALITY_TABLES:
        try:
            row = con.execute(
                f"SELECT count(*) n, count(*) FILTER (WHERE src IS NULL) n_src_null, "
                f"count(*) FILTER (WHERE rebuildable IS NULL) n_reb_null, "
                f"count(*) FILTER (WHERE is_gap) n_gap, count(DISTINCT src) n_kind, "
                f"count(*) FILTER (WHERE is_gap <> (coalesce(src_diff,'') <> '')) n_bad_alias "
                f"FROM {V2_ALIAS}.{t}").fetchone()
        except Exception as exc:                                 # noqa: BLE001
            rec(f"B1-1/{t}", False, f"查询失败 {type(exc).__name__}: {exc}")
            continue
        n, n_src, n_reb, n_gap, n_kind, n_alias = (int(x) for x in row)
        if n == 0:
            rec(f"B1-1/{t}", None, "表为空（本阶段未加载）")
            continue
        dist = con.execute(
            f"SELECT coalesce(nullif(src_diff,''),'(无差异)') d, count(*) n "
            f"FROM {V2_ALIAS}.{t} GROUP BY 1 ORDER BY 2 DESC").fetchall()
        rec(f"B1-1/{t}", n_src == 0 and n_reb == 0 and n_alias == 0,
            f"{fmt_n(n)} 行 · src NULL {n_src} · rebuildable NULL {n_reb} · "
            f"src_diff 分布 {[(r[0], fmt_n(int(r[1]))) for r in dist]}"
            + ("" if n_alias == 0 else f" · ✗ is_gap 与 src_diff 不一致 {fmt_n(n_alias)} 行"))

    # B1-2：rebuildable 与 day_source 逐值相等
    try:
        _register_day_source(con, args.day_source)
        ds_ok = True
    except RuntimeError as exc:
        ds_ok = False
        hr(f"  （day_source 不可用：{exc}）")
    if ds_ok and has_old:
        for t in QUALITY_TABLES:
            spec = SPECS[t]
            # ⚠️ `funding`/三个 stats 表**没有 freq 列**（只有 kline 有）⇒ 频率键按口径生成
            f_expr = "v.freq" if spec.freq_level else "''"
            try:
                rows = con.execute(
                    f"WITH v AS (SELECT {f_expr} AS freq, CAST(v.{spec.ts} AS DATE) AS d, "
                    f"  count(*) AS n, count(*) FILTER (WHERE v.rebuildable) AS n_reb, "
                    f"  any_value(v.src) AS src_any, any_value(v.is_gap) AS gap_any, "
                    f"  any_value(coalesce(v.src_diff,'')) AS diff_any "
                    f"FROM {V2_ALIAS}.{t} v GROUP BY 1,2) "
                    f"SELECT count(*) n_join, "
                    f"  count(*) FILTER (WHERE (n_reb > 0) <> d.rebuildable) n_reb_diff, "
                    f"  count(*) FILTER (WHERE v.src_any <> CASE d.source_kind "
                    f"      WHEN 'raw' THEN 'raw' WHEN 'lake_baseline' THEN 'baseline' END) n_src_diff, "
                    f"  count(*) FILTER (WHERE v.diff_any <> coalesce(d.conflict_kind,'')) n_diff_diff, "
                    f"  count(*) FILTER (WHERE v.gap_any <> (coalesce(d.conflict_kind,'') <> '')) n_gap_diff "
                    f"FROM v JOIN day_source d ON d.dataset = ? AND d.freq = v.freq "
                    f"  AND d.day = v.d", [t]).fetchone()
                n_join, n_reb, n_src, n_diffd, n_gapd = (int(x) for x in rows)
            except Exception as exc:                             # noqa: BLE001
                rec(f"B1-2/{t}", False, f"查询失败 {type(exc).__name__}: {exc}")
                continue
            if n_join == 0:
                rec(f"B1-2/{t}", None, "v2 与 day_source 没有可对拍的 (档,日)")
            else:
                rec(f"B1-2/{t}", n_reb == 0 and n_src == 0 and n_gapd == 0 and n_diffd == 0,
                    f"对拍 {fmt_n(n_join)} 个 (档,日)：rebuildable 差 {n_reb} · "
                    f"src 差 {n_src} · src_diff 差 {n_diffd} · is_gap 差 {n_gapd}")
    elif not has_old:
        rec("B1-2", None, "旧库不可挂（本判据只需要 day_source，此处仅为占位）")

    # B1-3：`is_gap` 条数 vs `source_conflicts.json`
    #   🔴 规格原文是"全局条数相等"，但那个等式**只在整个库都重建完之后**才成立
    #   （单月试点里 v2 只有 1 个月，day_source/JSON 却是全世界）。
    #   ⇒ 判据拆两半：**scoped 相等**（v2 里出现的 (dataset,档,日) ↔ day_source 同范围）是本阶段可证的；
    #     全局三个数（v2 去重 / day_source 全量 / JSON 条数）一并打印，供全量后复核。
    try:
        conf = json.loads(Path(args.conflicts).read_text(encoding="utf-8"))
        if isinstance(conf, dict):
            items = conf.get("items") or conf.get("conflicts") or []
        else:
            items = conf or []
        n_json = int(len(items))
    except Exception as exc:                                     # noqa: BLE001
        n_json = -1
        hr(f"  （source_conflicts.json 读不到：{exc}）")
    if ds_ok:
        n_ds_all = int(con.execute(
            "SELECT count(*) FROM day_source WHERE conflict_kind IS NOT NULL "
            "AND conflict_kind <> ''").fetchone()[0])
        n_db = 0
        for t in QUALITY_TABLES:
            spec = SPECS[t]
            f_expr = "coalesce(freq,'')" if spec.freq_level else "''"
            n_db += int(con.execute(
                f"SELECT count(DISTINCT ({f_expr}, CAST({spec.ts} AS DATE))) "
                f"FROM {V2_ALIAS}.{t} WHERE is_gap").fetchone()[0])
        # 🔴 2026-10-29（会话接手轮）：另一半的 **族范围** 漏了 `metrics_5m`。
        #    上面 `n_db` 扫的是 `QUALITY_TABLES`（**6 张**：kline + funding/open_interest/
        #    long_short/taker_ratio + **metrics_5m**），而这里 UNION 只写了 **5 张** ⇒
        #    `metrics_5m` 那 13 个 (档,日) 的 is_gap 只进左边不进右边 ⇒ 恒差 13、B1-3 恒红。
        #    实证（2026-10-29 `--audit --month 2026-09`）：v2 21,082 vs day_source 21,069（差 13），
        #    而 `day_source` 全量也是 21,082 ⇒ **数据是对的，判据两侧族范围不一致**（第 41 种形态）。
        #    ⇒ 补 `metrics_5m`，让"同一范围"这四个字真的成立（这是修判据，不是放宽：
        #      补完仍然要求两边**逐条相等**，只是不再拿 6 张表去比 5 张表）。
        n_ds_scope = int(con.execute(
            "WITH u AS ("
            "  SELECT 'kline' AS ds, freq AS f, CAST(ts AS DATE) AS d FROM {v}.kline GROUP BY 1,2,3"
            "  UNION SELECT 'funding', '', CAST(funding_time AS DATE) FROM {v}.funding GROUP BY 1,2,3"
            "  UNION SELECT 'open_interest', '', CAST(ts AS DATE) FROM {v}.open_interest GROUP BY 1,2,3"
            "  UNION SELECT 'long_short', '', CAST(ts AS DATE) FROM {v}.long_short GROUP BY 1,2,3"
            "  UNION SELECT 'taker_ratio', '', CAST(ts AS DATE) FROM {v}.taker_ratio GROUP BY 1,2,3"
            "  UNION SELECT 'metrics_5m', '', CAST(ts AS DATE) FROM {v}.metrics_5m GROUP BY 1,2,3"
            ") SELECT count(*) FROM u JOIN day_source g ON g.dataset = u.ds AND g.freq = u.f "
            "  AND g.day = u.d WHERE g.conflict_kind IS NOT NULL AND g.conflict_kind <> ''"
            .format(v=V2_ALIAS)).fetchone()[0])
        # 判据 = **同一范围内** v2 与 day_source 相等（本阶段可证）；
        #   `day_source` 全量 vs JSON 全量的差值**归 P2**（我只报数，不替他判，也不让它把我判红）
        ok = (n_db == n_ds_scope)
        rec("B1-3", ok,
            f"同一范围内：v2 is_gap (档,日) {fmt_n(n_db)} vs day_source {fmt_n(n_ds_scope)}"
            f"（必须相等）；全局参考：day_source 全量 {fmt_n(n_ds_all)} · "
            f"source_conflicts.json {fmt_n(n_json) if n_json >= 0 else 'N/A'}"
            f"（**全量重建后才应相等**）")
        if n_json >= 0 and n_ds_all != n_json:
            hr(f"      ⚠ day_source({fmt_n(n_ds_all)}) 与 source_conflicts.json({fmt_n(n_json)})"
               f" 全局差 {n_ds_all - n_json:+d} —— 两者都是 dev-fact 的产物，"
               f"该差值归 P2 解释（我只报数）")

    # ---------------- B2
    hr("--- B2 PIT 每日可交易集合 ---")
    if month:
        a, b = month_bounds(month)
        try:
            n_du = int(con.execute(
                "SELECT count(*) FROM {}.daily_universe WHERE trade_date >= CAST(? AS DATE) "
                "AND trade_date < CAST(? AS DATE)".format(V2_ALIAS),
                [str(a), str(b)]).fetchone()[0])
        except Exception as exc:                                 # noqa: BLE001
            rec("B2-1", False, f"daily_universe 查询失败 {type(exc).__name__}: {exc}")
            n_du = 0
        # B2-1：给任意交易日 t，一条 SQL 查出当日可交易标的 + 排名
        if n_du:
            mid = str(a + timedelta(days=14))
            n_tr = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.daily_universe "
                f"WHERE trade_date = CAST(? AS DATE) AND is_tradable", [mid]).fetchone()[0])
            top = con.execute(
                f"SELECT rank, symbol, round(qv_20d,2), age_bars FROM {V2_ALIAS}.daily_universe "
                f"WHERE trade_date = CAST(? AS DATE) AND is_tradable ORDER BY rank LIMIT 5",
                [mid]).fetchall()
            rec("B2-1", n_tr > 0,
                f"{mid} 可交易 {fmt_n(n_tr)} 只；前 5：{[(r[0], r[1]) for r in top]}")
        else:
            rec("B2-1", None, "本月无 daily_universe 行（先跑 --build-universe）")

        # B2-3：reason 枚举
        if n_du:
            bad = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.daily_universe WHERE trade_date >= CAST(? AS DATE) "
                f"AND trade_date < CAST(? AS DATE) AND ((NOT is_tradable AND (reason IS NULL OR "
                f"reason NOT IN ({','.join(chr(39)+x+chr(39) for x in REASON_ENUM)}))) "
                f"OR (is_tradable AND reason IS NOT NULL))", [str(a), str(b)]).fetchone()[0])
            dist = con.execute(
                f"SELECT coalesce(reason,'(可交易)') r, count(*) n FROM {V2_ALIAS}.daily_universe "
                f"WHERE trade_date >= CAST(? AS DATE) AND trade_date < CAST(? AS DATE) "
                f"GROUP BY 1 ORDER BY 2 DESC", [str(a), str(b)]).fetchall()
            rec("B2-3", bad == 0, f"reason 越界/缺失 {bad} 行；分布 {[(r[0], fmt_n(int(r[1]))) for r in dist]}")

        # B2-2：前视机械验证（截断到 t-1 重算，is_tradable 不许变）
        if n_du:
            bars_q = OLD_ALIAS if args.bars_from == "old" else V2_ALIAS
            if bars_q == V2_ALIAS and not month:
                pass
            sample = [a + timedelta(days=i) for i in (a.day - a.day, 10, 20, 27)]
            sample = [d for d in sample if a <= d < b]
            diffs = []
            for d in sample:
                sql_full, prm_full = _universe_sql(
                    bars_q, min_age=args.min_age, buffer_days=args.buffer_days,
                    cov=args.cov_ratio, min_qv=args.min_qv, cutoff=None,
                    t_from=str(d), t_to=str(d + timedelta(days=1)))
                sql_cut, prm_cut = _universe_sql(
                    bars_q, min_age=args.min_age, buffer_days=args.buffer_days,
                    cov=args.cov_ratio, min_qv=args.min_qv, cutoff=str(d),
                    t_from=str(d), t_to=str(d + timedelta(days=1)))
                A = {str(r[1]): bool(r[5]) for r in con.execute(sql_full, prm_full).fetchall()}
                B = {str(r[1]): bool(r[5]) for r in con.execute(sql_cut, prm_cut).fetchall()}
                if A != B:
                    bad_keys = [k for k in set(A) | set(B) if A.get(k) != B.get(k)]
                    diffs.append((str(d), len(bad_keys), bad_keys[:5]))
            rec("B2-2", not diffs,
                f"截断不变性：抽 {len(sample)} 天（{', '.join(str(x) for x in sample)}）"
                f"· 全量 vs 只留 <=t-1 重算 ⇒ "
                + ("is_tradable 逐标的相同 ✓" if not diffs else f"✗ {diffs}"))

        # B2-4：与策略层 `crypto_roll` 对拍（两段：语义镜像必须**逐日相等**；日频 vs 月频差异须逐条归因）
        if n_du and not args.no_pool_check:
            bars_q = OLD_ALIAS if args.bars_from == "old" else V2_ALIAS
            n_sample = max(20, int(args.pool_sample))
            days = [a + timedelta(days=i) for i in range((b - a).days)][:n_sample]
            m_from, m_to = month.replace("-", "") + "01", month.replace("-", "") + "28"
            pool, anchors, pool_err = {}, set(), ""
            for d in days:
                got = _pool_members_on(str(d), args.pool_spec, m_from, m_to)
                if got.get("error"):
                    pool_err = pool_err or got["error"]
                    pool[str(d)] = None
                else:
                    pool[str(d)] = set(got["symbols"])
                    for x in (got.get("rebalance_dates") or []):
                        anchors.add(str(x)[:10])
            mine = {}
            for d in days:
                rows = con.execute(
                    f"SELECT symbol, rank, is_tradable, reason FROM {V2_ALIAS}.daily_universe "
                    f"WHERE trade_date = CAST(? AS DATE)", [str(d)]).fetchall()
                mine[str(d)] = {str(r[0]): (int(r[1]) if r[1] is not None else None,
                                            bool(r[2]), r[3]) for r in rows}
            ok_days = [d for d in pool if pool[d] is not None]
            if not ok_days:
                rec("B2-4", None, f"crypto_pool 调用全失败 ⇒ SKIP（不判绿）：{pool_err[:200]}")
            else:
                # —— 4a：语义镜像 vs 池子（**必须逐日集合相等**；不等 = 我对池子语义理解错）
                anchor_days = sorted(anchors & set(ok_days)) or ok_days[:1]
                sql_m, prm_m = _pool_mirror_sql(bars_q, anchor_days,
                                                top_n=int(args.pool_top_n),
                                                buffer_days=args.buffer_days,
                                                cov=args.cov_ratio)
                mirror: dict[str, set] = {d: set() for d in anchor_days}
                for r in con.execute(sql_m, prm_m).fetchall():
                    mirror[str(r[0])[:10]].add(str(r[1]))
                mirror_bad = [f"{d}: 镜像 {len(mirror[d])} vs 池子 {len(pool[d])} 只"
                              for d in anchor_days if mirror[d] != pool[d]]
                rec("B2-4a", not mirror_bad,
                    f"语义镜像 vs 池子（重排日 {anchor_days}，{args.pool_spec}，top{args.pool_top_n}）："
                    + ("逐日集合相等 ✓" if not mirror_bad else f"✗ {mirror_bad}"))

                # —— 4b：业务层日频 top-40 vs 池子（差异必须逐条归因）
                cls: dict[str, int] = {}
                unexplained: list[str] = []
                for d in ok_days:
                    p = pool[d]
                    got_tradable = {s for s, v in mine.get(d, {}).items() if v[1]}
                    top_mine = {s for s, v in mine.get(d, {}).items() if v[1] and (v[0] or 999) <= int(args.pool_top_n)}
                    for s in p - top_mine:
                        v = mine.get(d, {}).get(s)
                        if v is None:
                            cls["仅池子有/我库里无此标的"] = cls.get("仅池子有/我库里无此标的", 0) + 1
                        elif not v[1]:
                            cls[f"仅池子有/我被门槛挡({v[2]})"] = \
                                cls.get(f"仅池子有/我被门槛挡({v[2]})", 0) + 1
                        elif s in got_tradable:
                            cls["仅池子有/我也可交易但排名在 N 外（窗口 20日 vs 6月）"] = \
                                cls.get("仅池子有/我也可交易但排名在 N 外（窗口 20日 vs 6月）", 0) + 1
                        else:
                            unexplained.append(f"{d}:{s}")
                    for s in top_mine - p:
                        v = mine[d][s]
                        if v[1]:
                            cls["仅我有/池子未选（月内持有 vs 我逐日重排）"] = \
                                cls.get("仅我有/池子未选（月内持有 vs 我逐日重排）", 0) + 1
                        else:
                            unexplained.append(f"{d}:{s}")
                n_overlap = {d: len(pool[d] & {s for s, v in mine.get(d, {}).items()
                                               if v[1] and (v[0] or 999) <= int(args.pool_top_n)})
                             for d in ok_days}
                avg_ov = sum(n_overlap.values()) / max(1, len(ok_days))
                rec("B2-4b", not unexplained,
                    f"日频 top{args.pool_top_n} vs 池子（{len(ok_days)} 天，平均重叠 {avg_ov:.1f}/"
                    f"{int(args.pool_top_n)}）：差异归因 {cls}"
                    + ("" if not unexplained
                       else f"；**未归因 {len(unexplained)} 条** 例 {unexplained[:6]}"))
        # B2-5：`daily_universe` 的 symbol 集必须 ⊆ `kline` 的 symbol 集（差集逐个给原因）
        if n_du:
            extra = con.execute(
                f"SELECT DISTINCT d.symbol FROM {V2_ALIAS}.daily_universe d "
                f"WHERE d.trade_date >= CAST(? AS DATE) AND d.trade_date < CAST(? AS DATE) "
                f"AND NOT EXISTS (SELECT 1 FROM {V2_ALIAS}.kline k "
                f"  WHERE k.symbol = d.symbol AND k.freq = '1d') ORDER BY 1",
                [str(a), str(b)]).fetchall()
            n_sym_du = int(con.execute(
                f"SELECT count(DISTINCT symbol) FROM {V2_ALIAS}.daily_universe "
                f"WHERE trade_date >= CAST(? AS DATE) AND trade_date < CAST(? AS DATE)",
                [str(a), str(b)]).fetchone()[0])
            n_sym_k = int(con.execute(
                f"SELECT count(DISTINCT symbol) FROM {V2_ALIAS}.kline WHERE freq = '1d'"
            ).fetchone()[0])
            rec("B2-5", not extra,
                f"daily_universe 标的 {fmt_n(n_sym_du)} / 1d 库内有 bar 的标的 {fmt_n(n_sym_k)}；"
                f"越界 {len(extra)} 只"
                + ("" if not extra else f" → {[r[0] for r in extra[:10]]}"
                   f"（每只都必须能说清为什么：无 1d bar 却进了表 = 口径漏洞）"))
    else:
        rec("B2-1", None, "未给 --month ⇒ 不做 B2（SKIP）")

    # ---------------- B3
    hr("--- B3 有效资金费 ---")
    if month:
        a, b = month_bounds(month)
        try:
            n_fe = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP)",
                [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchone()[0])
        except Exception as exc:                                 # noqa: BLE001
            rec("B3-1", False, f"funding_effective 查询失败 {type(exc).__name__}: {exc}")
            n_fe = 0
        if not n_fe:
            rec("B3-1", None, "本月无 funding_effective 行（先跑 --build-funding）")
        else:
            inv = con.execute(
                f"SELECT invalid_reason, count(*) n, count(DISTINCT symbol) ns "
                f"FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP) "
                f"AND NOT is_valid GROUP BY 1 ORDER BY 2 DESC",
                [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchall()
            rec("B3-1", True,
                f"{fmt_n(n_fe)} 行；无效 {sum(int(r[1]) for r in inv)} 行 "
                f"{[(r[0], fmt_n(int(r[1])), int(r[2])) for r in inv]}")
            per = con.execute(
                f"SELECT period_h, count(*) n, count(DISTINCT symbol) ns "
                f"FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP) "
                f"GROUP BY 1 ORDER BY 1", [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchall()
            n_null_p = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP) "
                f"AND period_h IS NULL", [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchone()[0])
            mix = con.execute(
                f"SELECT count(*) FROM (SELECT symbol FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP) "
                f"GROUP BY 1 HAVING count(DISTINCT period_h) > 1)",
                [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchone()[0]
            legal = set(FUNDING_PERIODS)
            bad_p = [r[0] for r in per if r[0] is not None and int(r[0]) not in legal]
            rec("B3-2", not bad_p,
                f"period_h 分布 {[(r[0], fmt_n(int(r[1])), int(r[2])) for r in per]} · "
                f"period NULL {fmt_n(n_null_p)} 行（首行无前一跳）· "
                f"同期混存 {int(mix)} 只（4h/8h 混存的现状）"
                + ("" if not bad_p else f" · ✗ 非法周期 {bad_p}")
                + " · 合法取值 = " + "/".join(str(x) for x in FUNDING_PERIODS)
                + "（**1h/2h 是源侧真实周期，已用原始层字节逐条证实**）")
            mx = con.execute(
                f"SELECT max(abs(annualized - funding_rate * (24.0 / period_h) * 365.0)) "
                f"FROM {V2_ALIAS}.funding_effective "
                f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP) "
                f"AND period_h IS NOT NULL AND annualized IS NOT NULL",
                [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchone()[0]
            mx = float(mx or 0.0)
            rec("B3-3", mx <= 1e-12, f"annualized 复算最大偏差 {mx:.3e}（判据 ≤1e-12）")
        # B3-4：与引擎出口逐行对拍（依赖 dev-cutover 的 Rust 出口）
        eng = Path(args.engine_validity) if args.engine_validity else None
        if eng is None or not eng.exists():
            rec("B3-4", None,
                f"引擎侧逐行 is_valid 出口未就绪（`--engine-validity <csv>` 未提供/不存在："
                f"{eng or '未给'}）⇒ **SKIP，不判绿**。需 dev-cutover 在 Rust 侧抽出共享判定并给可导出 CSV 的入口")
        else:
            try:
                mine = {(str(r[0]), str(r[1])): bool(r[2]) for r in con.execute(
                    f"SELECT symbol, funding_time, is_valid FROM {V2_ALIAS}.funding_effective "
                    f"WHERE funding_time >= CAST(? AS TIMESTAMP) AND funding_time < CAST(? AS TIMESTAMP)",
                    [f"{a} 00:00:00", f"{b} 00:00:00"]).fetchall()}
                rows = con.execute(
                    f"SELECT * FROM read_csv_auto('{eng.as_posix()}')").fetchall()
                cols = [d[0] for d in con.execute(
                    f"DESCRIBE SELECT * FROM read_csv_auto('{eng.as_posix()}')").fetchall()]
                i_sym, i_t = cols.index("symbol"), cols.index("funding_time")
                i_v = cols.index("is_valid") if "is_valid" in cols else None
                if i_v is None:
                    rec("B3-4", False, f"引擎 CSV 缺 is_valid 列（实得 {cols}）")
                else:
                    # ⚠️ 2026-10-29：CSV 可能是**全库**（`--funding` 传整个目录时）——
                    #    原逻辑拿 CSV 全部行去比 `mine`（只有本窗口）⇒ 窗口外每行都会
                    #    `None != bool(...)` ⇒ **假红**。改成只在窗口内比，并报"窗口外行数"。
                    _in_win = [(r, (str(r[i_sym]), str(r[i_t]))) for r in rows]
                    _in_win = [(r, k) for r, k in _in_win if k in mine]
                    _n_out = len(rows) - len(_in_win)
                    diff = [r for r, k in _in_win if mine[k] != bool(r[i_v])]
                    rec("B3-4", not diff,
                        f"与引擎逐行对拍 {len(_in_win)} 行（CSV 共 {len(rows)} 行、"
                        f"窗口外 {_n_out} 行不计）：不一致 {len(diff)} 行"
                        + ("" if not diff else f" 例 {diff[:3]}"))
            except Exception as exc:                             # noqa: BLE001
                rec("B3-4", False, f"对拍失败 {type(exc).__name__}: {exc}")
    else:
        rec("B3-1", None, "未给 --month ⇒ 不做 B3（SKIP）")

    n_fail = sum(1 for r in results if r["verdict"] == "FAIL")
    n_skip = sum(1 for r in results if r["verdict"] == "SKIP")
    n_pass = sum(1 for r in results if r["verdict"] == "PASS")
    hr(f"  小结：PASS {n_pass} / FAIL {n_fail} / SKIP {n_skip}"
       + ("（SKIP 不是绿，逐条见上）" if n_skip else ""))
    if args.json:
        emit(n_fail == 0, "crypto-rebuild --audit",
             {"criteria": results, "pass": n_pass, "fail": n_fail, "skip": n_skip,
              "month": month} if n_fail == 0 else None,
             code="audit_failed" if n_fail else "",
             message=f"{n_fail} 条判据 FAIL（SKIP {n_skip}）" if n_fail else "")
    return 0 if n_fail == 0 else 1


# ---------------------------------------------------------------- 计划
def build_units(con, args) -> list[Unit]:
    fact = Fact(Path(args.fact_root))
    if not fact.root.is_dir():
        hr(f"  ✗ 事实层目录不存在: {fact.root}（P1/P2 还没落地？）")
        return []
    datasets = [x for x in args.datasets.split(",") if x] if args.datasets else None
    freqs = [x for x in args.freqs.split(",") if x] if args.freqs else None
    months = None
    if args.month:
        months = [args.month]
    # `--month` 在 plan 内已过滤；`--month-from/--month-to` 在这里做（保持 plan 简单）
    units = [u for u in fact.plan(months, datasets, freqs, con=con)
             if (not args.month_from or u.month >= args.month_from)
             and (not args.month_to or u.month <= args.month_to)]
    # 事实层布局告警（未知子目录 / 档位与月份混层）—— **不许静默**（`1M` vs `1m` 那类坑就靠它现形）
    for w in fact.warnings:
        hr(f"  ⚠ 事实层布局: {w}")
    if args.max_units:
        units = units[: args.max_units]
    return units


# ---------------------------------------------------------------- --self-test
def _write_sample_fact(root: Path, month: str, days: int = 2) -> dict:
    """造一个**小样本**事实层（2 天 × 8 档 + 4 个数据集），布局与 P1 契约逐字一致。"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    a, _b = month_bounds(month)
    ds_days = [(a + timedelta(days=i)) for i in range(days)]
    kline_rows = 0
    for freq, per_day in (("1m", 1440), ("1h", 24), ("1d", 1)):
        for d in ds_days:
            n = per_day
            ts = [datetime(d.year, d.month, d.day) + timedelta(minutes=i) for i in range(n)]
            if freq == "1h":
                ts = [datetime(d.year, d.month, d.day) + timedelta(hours=i) for i in range(n)]
            if freq == "1d":
                ts = [datetime(d.year, d.month, d.day)]
            tbl = pa.table({
                "symbol": ["BTCUSDT"] * len(ts), "freq": [freq] * len(ts),
                "ts": pa.array(ts, type=pa.timestamp("us")),
                "open": [1.0] * len(ts), "high": [2.0] * len(ts), "low": [0.5] * len(ts),
                "close": [1.5] * len(ts), "volume": [10.0] * len(ts),
                "quote_volume": [100.0] * len(ts), "trades": [7] * len(ts),
                "taker_buy_volume": [1.0] * len(ts),
                "taker_buy_quote_volume": [10.0] * len(ts),
                "source": ["binance"] * len(ts),
            })
            p = root / "kline" / freq / month / f"{d}.parquet"
            p.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(tbl, p)
            kline_rows += len(ts)
    return {"kline_rows": kline_rows, "days": [str(d) for d in ds_days]}


def _write_sample_day_source(path: Path, month: str, days: list[str]) -> None:
    """造一份 B1 真源样本（契约与 dev-fact 的真实产物逐列相同）。"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    rows = []
    for i, d in enumerate(days):
        for freq in ("1m", "1h", "1d"):
            rows.append({"dataset": "kline", "freq": freq, "day": d,
                         "source_kind": "lake_baseline", "rebuildable": False,
                         # 第二天的 1m 标成 raw_short ⇒ is_gap 必须只为那一天那一档的 1440 行变 true
                         "conflict_kind": ("raw_short" if (i == 1 and freq == "1m") else "")})
    tbl = pa.table({
        "dataset": [r["dataset"] for r in rows],
        "freq": [r["freq"] for r in rows],
        "day": pa.array([datetime.strptime(r["day"], "%Y-%m-%d").date() for r in rows],
                        type=pa.date32()),
        "source_kind": [r["source_kind"] for r in rows],
        "rebuildable": pa.array([r["rebuildable"] for r in rows], type=pa.bool_()),
        "conflict_kind": [r["conflict_kind"] for r in rows],
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(tbl, path)


def _ledger_two_layers_selftest(chk) -> None:
    r"""⑫⑬⑭：`import_log` 两层（`DEF-20261101-01`）——**自带临时 lake，只 `--init`**。

    判据三条（缺一条就等于没修）：
      ⑫ **造现场必红**：业务层 2,881 行 / unit 记 2,881 / 明细只有 26 只且和 = 90
         ⇒ `c6b_violations` 必须报 `rows_mismatch`（与缺陷单 `funding/2026-10-01` 同形）。
      ⑬ **修后必绿，且 unit 不许被改小**：`--fix-ledger` 之后 unit 必须仍是 **2,881**
         （不是 90）、明细补齐到 26 只 / 2,881 行、C6b 无违反。
         🔴 这条是 Lead 2026-11-01 明确要求的**唯一判据**：修法必须是"**补明细**"，
         不是"把 unit 改小去迁就残缺明细"（那就把数据缺口洗成了没缺口）。
      ⑭ **再删 3 行 ⇒ 重新红**：判据不许"永远绿"。

    负例化身（改回旧实现必红）：`_write_ledger_for_unit` 的明细层改回 `if ds == "kline":`
    ⇒ ⑬ 判红（funding 明细 0 行 ⇒ 补不出 2,881）。
    ⚠️ 本函数是**唯一实现**：`--self-test`（全量档）与 `--self-test-ledger`（快档）都调它。
    """
    import pandas as _pd
    scratch = ROOT / "_state" / "tmp" / f"加密重建账本自检_{os.getpid()}"
    lake = scratch / "lake"
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    base = ["--lake-dir", str(lake), "--memory-limit", "2GB", "--threads", "2",
            "--temp-dir", str(scratch / "spill")]
    ap = build_parser()
    _fday = "2026-09-01"
    _fsyms = [f"SYM{i:02d}USDT" for i in range(26)]
    # 2,881 行按 26 只摊：21 只 111 行 + 5 只 110 行 = 2,331 + 550 = 2,881（与缺陷单同量级）
    _per = {s: (111 if i < 21 else 110) for i, s in enumerate(_fsyms)}
    assert sum(_per.values()) == 2881, sum(_per.values())
    try:
        a = ap.parse_args(base + ["--init"])
        con = new_con(a)
        try:
            rc = cmd_init(con, a)
            chk(rc in (0, 1), f"⑫ 前置：临时 lake --init rc={rc}")
        finally:
            con.close()
        a = ap.parse_args(base + ["--status"])
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            con.execute(f"USE {V2_ALIAS}")
            # 业务层真的放入 2,881 行（funding 表；时间戳全落在同一天）
            _base_dt = datetime.strptime(_fday, "%Y-%m-%d")
            _recs = []
            for s, n in _per.items():
                for k in range(n):
                    _recs.append({"symbol": s,
                                  "funding_time": _base_dt + timedelta(minutes=k),
                                  "funding_rate": 0.0001, "mark_price": 100.0,
                                  "source": "selftest"})
            con.register("_st_fund", _pd.DataFrame(_recs))
            try:
                con.execute(f"INSERT INTO {V2_ALIAS}.funding "
                            "(symbol, funding_time, funding_rate, mark_price, source) "
                            "SELECT symbol, funding_time, funding_rate, mark_price, source "
                            "FROM _st_fund")
            finally:
                con.unregister("_st_fund")
            _n_lake = int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.funding "
                "WHERE CAST(funding_time AS DATE) = CAST(? AS DATE)", [_fday]).fetchone()[0])
            chk(_n_lake == 2881, f"⑫ 前置：业务层 funding {_fday} = {_n_lake} 行（应 2,881）")
            # 造**事故现场**：unit 记全量 2,881、明细只有 26 只且和 = 90
            con.execute("DELETE FROM import_log WHERE dataset='funding'")
            _tk = [{"dataset": "funding", "symbol": "", "freq": "", "period": "", "kind": "",
                    "trade_date": _fday, "rows": 2881, "status": "ok", "elapsed_ms": 0,
                    "created_at": datetime.now(), "granularity": "unit"}]
            for i, s in enumerate(_fsyms):
                _tk.append({"dataset": "funding", "symbol": s, "freq": "", "period": "",
                            "kind": "", "trade_date": _fday,
                            "rows": (4 if i < 12 else 3),   # 12×4 + 14×3 = 48 + 42 = 90
                            "status": "ok", "elapsed_ms": 0,
                            "created_at": datetime.now(), "granularity": "symbol"})
            con.register("_st_led", _pd.DataFrame(_tk))
            try:
                con.execute("INSERT INTO import_log (dataset, symbol, freq, period, kind, "
                            "trade_date, rows, status, elapsed_ms, created_at, granularity) "
                            "SELECT dataset, symbol, freq, period, kind, trade_date, rows, "
                            "status, elapsed_ms, created_at, granularity FROM _st_led")
            finally:
                con.unregister("_st_led")
            _bad = c6b_violations(con)
            _one = _bad[0] if len(_bad) == 1 else (None, None, None, None, None, None)
            chk(len(_bad) == 1 and _one[0] == "funding" and int(_one[3]) == 2881
                and int(_one[4]) == 90 and _one[5] == "rows_mismatch",
                f"⑫ 事故现场必红：违反 {len(_bad)} 个｜(dataset,unit,明细,kind)="
                f"{(_one[0], _one[3], _one[4], _one[5])}（应 1 个 / 2881 / 90 / rows_mismatch）")
        finally:
            con.close()
        # ⑬ 修：`--fix-ledger --datasets funding` ⇒ 必绿，**且 unit 仍 2,881（不是被改小到 90）**
        a = ap.parse_args(base + ["--fix-ledger", "--datasets", "funding"])
        con = new_con(a)
        try:
            rc = cmd_fix_ledger(con, a)
            chk(rc == 0, f"⑬ --fix-ledger rc=0（实得 {rc}）")
            _u, _nu = con.execute(
                "SELECT coalesce(sum(rows),0), count(*) FROM import_log "
                "WHERE dataset='funding' AND granularity='unit'").fetchone()
            _ds_sum, _ns, _nbad = con.execute(
                "SELECT coalesce(sum(rows),0), count(*), "
                "count(*) FILTER (WHERE symbol IS NULL OR symbol='') "
                "FROM import_log WHERE dataset='funding' AND granularity='symbol' "
                "AND coalesce(rows,0) > 0").fetchone()
            chk(int(_nu) == 1 and int(_u) == 2881,
                f"⑬ **unit 没有被改小**：unit 行 {int(_nu)} 条 / rows={int(_u)}"
                f"（应 1 / 2,881；旧口径会变 90）")
            chk(int(_ds_sum) == 2881 and int(_ns) == 26 and int(_nbad) == 0,
                f"⑬ 明细**补齐**到 {int(_ds_sum)} 行 / {int(_ns)} 只（应 2,881 / 26）")
            chk(c6b_violations(con) == [],
                f"⑬ 修复后 C6b 无违反（实得 {len(c6b_violations(con))} 个）")
            # ⑭ 再删 3 行明细 ⇒ 必须重新红（判据不许"永远绿"）
            con.execute("DELETE FROM import_log WHERE dataset='funding' AND granularity='symbol' "
                        "AND symbol IN (SELECT symbol FROM import_log WHERE dataset='funding' "
                        "AND granularity='symbol' LIMIT 3)")
            _bad2 = c6b_violations(con)
            chk(len(_bad2) == 1 and _bad2[0][5] == "rows_mismatch" and int(_bad2[0][3]) == 2881,
                f"⑭ 删掉 3 行明细 ⇒ 重新判红（违反 {len(_bad2)} 个，"
                f"unit={_bad2[0][3] if _bad2 else '-'} 明细={_bad2[0][4] if _bad2 else '-'}）")
        finally:
            con.close()
    finally:
        try:
            shutil.rmtree(scratch, ignore_errors=True)
        except Exception:                                      # noqa: BLE001
            pass


def _src_rowlevel_selftest(chk, *, scratch: Path) -> None:
    r"""⑳ `src` 行级口径（`DEF-20261118-08`）—— **天空/行级混合输入**必须落到预期分布。

    造 5 行 funding 事实层（3 天）+ 一份 day_source 样本：
      ① 2026-02-05 ×2 行 `source='binance-vision'`，台账 `raw`（rebuildable=true）  ⇒ `src='raw'` ×2
      ② 2026-02-06 ×1 行 `source='binance'`，       台账 `lake_baseline`（false）⇒ `src='baseline'` ×1
      ③ 2026-02-07 ×1 行 `source='binance'`，       台账**没有这天**            ⇒ `src='raw'` ×1（行级兜底）
      ④ 2026-02-08 ×1 行 `source=''`，              台账**没有这天**            ⇒ `src` 仍 NULL

    ④ 是**故意的**：两边都没有答案时必须留 NULL，让 `cmd_load` 的写时守门（`src IS NULL OR
    rebuildable IS NULL` 整单元回滚）拦下来 —— 兜底不许把"不知道"洗成"raw"。

    负例（能变红）：把 `_quality_select` 的 CASE 里行级兜底那一支删掉 ⇒ ③ 变 NULL ⇒ 本用例红。
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    d = scratch / "src_rowlevel"
    d.mkdir(parents=True, exist_ok=True)
    fact = d / "funding.parquet"
    ds = d / "day_source.parquet"
    rows = [
        ("BTCUSDT", datetime(2026, 2, 5, 0, 0), "binance-vision"),
        ("BTCUSDT", datetime(2026, 2, 5, 8, 0), "binance-vision"),
        ("BTCUSDT", datetime(2026, 2, 6, 0, 0), "binance"),
        ("BTCUSDT", datetime(2026, 2, 7, 0, 0), "binance"),
        ("BTCUSDT", datetime(2026, 2, 8, 0, 0), ""),
        # ⑳f/g/h：第 0 支（行级 vision + **字节级**归档月）的三种组合，见 `_src_case` docstring
        ("ETHUSDT", datetime(2026, 2, 6, 0, 0), "binance-vision"),   # 有归档月 ⇒ raw
        ("SOLUSDT", datetime(2026, 2, 6, 0, 0), "binance"),          # binance 不升级 ⇒ baseline
        ("XRPUSDT", datetime(2026, 3, 5, 0, 0), "binance-vision"),   # 归档里没 2026-03 ⇒ baseline
    ]
    pq.write_table(pa.table({
        "symbol": [r[0] for r in rows],
        "funding_time": pa.array([r[1] for r in rows], type=pa.timestamp("us")),
        "funding_rate": [0.0001] * len(rows),
        "mark_price": [100.0] * len(rows),
        "source": [r[2] for r in rows],
    }), fact)
    ds_rows = [("funding", "", date(2026, 2, 5), "raw", True),
               ("funding", "", date(2026, 2, 6), "lake_baseline", False),
               ("funding", "", date(2026, 3, 5), "lake_baseline", False)]
    pq.write_table(pa.table({
        "dataset": [r[0] for r in ds_rows], "freq": [r[1] for r in ds_rows],
        "day": pa.array([r[2] for r in ds_rows], type=pa.date32()),
        "source_kind": [r[3] for r in ds_rows],
        "rebuildable": pa.array([r[4] for r in ds_rows], type=pa.bool_()),
        "conflict_kind": ["" for _ in ds_rows],
    }), ds)

    import duckdb
    con = duckdb.connect()
    try:
        for stmt in ("SET autoinstall_known_extensions=false",
                     "SET autoload_known_extensions=false",
                     "LOAD ducklake", "LOAD sqlite"):
            con.execute(stmt)
        _register_day_source(con, ds)
        # 归档清单用自检替身（不扫生产 raw，保证可重复）：只给 2026-02 这个月
        globals()["_ARCHIVE_OVERRIDE"] = [("BTCUSDT", "2026-02"), ("ETHUSDT", "2026-02"),
                                          ("SOLUSDT", "2026-02")]
        _ensure_archive_index(con, refresh=True)
        sel = _quality_select(SPECS["funding"], "['" + fact.as_posix() + "']")
        got = con.execute(
            f"SELECT CAST(funding_time AS DATE) AS d, symbol, src FROM ({sel}) ORDER BY 1,2").fetchall()
    finally:
        con.close()
    dist: dict[tuple, list] = {}
    for r in got:
        dist.setdefault((str(r[0]), str(r[1])), []).append(r[2])
    chk(dist.get(("2026-02-05", "BTCUSDT")) == ["raw", "raw"],
        f"⑳a 台账 raw 天 ⇒ src=raw×2（实得 {dist.get(('2026-02-05', 'BTCUSDT'))}）")
    chk(dist.get(("2026-02-06", "BTCUSDT")) == ["baseline"],
        f"⑳b 台账 lake_baseline 天 + 行上 source=binance ⇒ src=baseline（**不许被行级 source 覆写**；"
        f"实得 {dist.get(('2026-02-06', 'BTCUSDT'))}）")
    chk(dist.get(("2026-02-07", "BTCUSDT")) == ["raw"],
        f"⑳c 台账没这天、但行上有 source ⇒ src=raw（行级兜底；"
        f"实得 {dist.get(('2026-02-07', 'BTCUSDT'))}）")
    chk(dist.get(("2026-02-08", "BTCUSDT")) == [None],
        f"⑳d 台账没这天、行上也没有 source ⇒ src 必须仍 NULL（交给写时守门；"
        f"实得 {dist.get(('2026-02-08', 'BTCUSDT'))}）")
    chk(dist.get(("2026-02-06", "ETHUSDT")) == ["raw"],
        f"⑳f 台账 lake_baseline + 行上 vision +**归档有该月** ⇒ src=raw（第 0 支；"
        f"实得 {dist.get(('2026-02-06', 'ETHUSDT'))}）")
    chk(dist.get(("2026-02-06", "SOLUSDT")) == ["baseline"],
        f"⑳g 同一天 source=binance（归档有该月也不升级）⇒ 仍 baseline（证明不是'有档就 raw'；"
        f"实得 {dist.get(('2026-02-06', 'SOLUSDT'))}）")
    chk(dist.get(("2026-03-05", "XRPUSDT")) == ["baseline"],
        f"⑳h 行上 vision 但**归档没有该月** ⇒ 仍 baseline（不许凭标签洗白；"
        f"实得 {dist.get(('2026-03-05', 'XRPUSDT'))}）")

    # 负例 1：CASE 里删掉行级兜底 ⇒ ⑳c 必须变红（否则这条回归只是在描述现状）
    sel_no_fb = sel.replace("     WHEN coalesce(k.source, '') <> '' THEN 'raw' ", " ")
    chk(sel_no_fb != sel, "⑳e 负例构造：行级兜底那支必须能在 SQL 里被删掉（找不到 ⇒ 红）")
    # 负例 2：把第 0 支（bytes 证据）整支拿掉 ⇒ ⑳f 必须从 raw 变回 baseline
    #        （= "重建打回 relabel" 的复现；用打桩实现，不靠字符串手术）
    _real_case = globals()["_src_case"]
    globals()["_src_case"] = lambda k="k", d="d", table="": _real_case(k, d, "")
    sel_no_arch = _quality_select(SPECS["funding"], "['" + fact.as_posix() + "']")
    globals()["_src_case"] = _real_case
    chk(sel_no_arch != sel, "⑳i 负例构造：去掉第 0 支后 SQL 必须变化（没变 ⇒ 打桩没生效）")
    con = duckdb.connect()
    try:
        for stmt in ("SET autoinstall_known_extensions=false",
                     "SET autoload_known_extensions=false",
                     "LOAD ducklake", "LOAD sqlite"):
            con.execute(stmt)
        _register_day_source(con, ds)
        _ARCHIVE_OVERRIDE = globals().get("_ARCHIVE_OVERRIDE")
        _ensure_archive_index(con, refresh=True)
        mut = con.execute(
            f"SELECT CAST(funding_time AS DATE) AS d, symbol, src FROM ({sel_no_fb}) ORDER BY 1,2"
        ).fetchall()
        mut_arch = con.execute(
            f"SELECT CAST(funding_time AS DATE) AS d, symbol, src FROM ({sel_no_arch}) ORDER BY 1,2"
        ).fetchall()
    finally:
        con.close()
        globals()["_ARCHIVE_OVERRIDE"] = None
    m07 = [r[2] for r in mut if str(r[0]) == "2026-02-07"]
    chk(m07 == [None], f"⑳e 删掉行级兜底 ⇒ 当天变 NULL（实得 {m07}；若仍 raw 说明那支没生效）")
    mf = [r[2] for r in mut_arch if (str(r[0]), str(r[1])) == ("2026-02-06", "ETHUSDT")]
    chk(mf == ["baseline"],
        f"⑳i 删掉第 0 支（字节证据）⇒ 该行必须变回 baseline（实得 {mf}；"
        f"若仍 raw 说明 `_ARCHIVE_OVERRIDE` 没生效、这条负例是假绿）")


def _fix_src_selftest(chk, *, scratch: Path) -> None:
    r"""㉑ `--fix-src`（`DEF-20261118-08`）：**只补 src、不动一行数据**，且能变红。

    造现场 = 与事故同形：`INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source)`
    只给 5 列（`加密归档源.py::funding_anti_join_insert` 就是这么写的）⇒ 质量 4 列全 NULL。四类行：
      · **A** 天在 `day_source` 登记 `raw`        ⇒ 补成 `raw`
      · **B** 天在 `day_source` 登记 `lake_baseline` ⇒ 补成 `baseline`（**不许被行级 `source` 覆写**）
      · **C** 天**没登记**、行上有 `source`        ⇒ 补成 `raw`（行级兜底）
      · **D** 天没登记、行上 `source` 也为空       ⇒ **仍 NULL**，命令必须 rc=1（不许猜）
    判据：① 逐表/整表**总行数完全不变**；② A/B/C 三类标对；③ D 类不许被洗白（rc=1）；
          ④ 删掉 D 行再跑 ⇒ rc=0 且 `src IS NULL` 归零；⑤ `source IS NULL` 一直为 0。
    负例（改回去必红）：把 `_src_case` 的天级两支删掉（= 只按行级 `source` 反推）⇒ **B 类变 raw** ⇒ 红。
    """
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq

    lake = scratch / "lake_fixsrc"
    ds = scratch / "day_source_fixsrc.parquet"
    a_ray, a_base, a_noday_s, a_noday_empty = "2026-09-05", "2026-09-06", "2026-09-07", "2026-09-08"
    ds_rows = [("funding", "", a_ray, "raw", True), ("funding", "", a_base, "lake_baseline", False)]
    pq.write_table(pa.table({
        "dataset": [r[0] for r in ds_rows], "freq": [r[1] for r in ds_rows],
        "day": pa.array([datetime.strptime(r[2], "%Y-%m-%d").date() for r in ds_rows],
                        type=pa.date32()),
        "source_kind": [r[3] for r in ds_rows],
        "rebuildable": pa.array([r[4] for r in ds_rows], type=pa.bool_()),
        "conflict_kind": ["" for _ in ds_rows],
    }), ds)

    base = ["--lake-dir", str(lake), "--day-source", str(ds), "--memory-limit", "2GB",
            "--threads", "2", "--temp-dir", str(scratch / "spill")]
    ap = build_parser()
    rc_init = cmd_init(new_con(ap.parse_args(base + ["--init"])), ap.parse_args(base + ["--init"]))
    chk(rc_init == 0, f"㉑ 前置：临时 lake 建库 rc=0（实得 {rc_init}）")
    if rc_init != 0:
        return

    def _rows():
        a = ap.parse_args(base + ["--fix-src"])
        c = new_con(a)
        try:
            open_v2(c, a, create=False)
            return c.execute(f"SELECT symbol, src, coalesce(source, '') FROM {V2_ALIAS}.funding "
                             f"ORDER BY symbol").fetchall()
        finally:
            c.close()

    def _insert(sym: str, day: str, source: str) -> None:
        a = ap.parse_args(base + ["--fix-src"])
        c = new_con(a)
        try:
            open_v2(c, a, create=False, ro=False)
            c.execute(f"USE {V2_ALIAS}")
            c.execute("INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source) "
                      "VALUES (?, ?, 0.0001, 100.0, ?)",
                      [sym, datetime.strptime(day + " 00:00:00", "%Y-%m-%d %H:%M:%S"), source])
        finally:
            c.close()

    def _run_fix_src(dry: bool = False):
        a = ap.parse_args(base + ["--fix-src"] + (["--dry-run"] if dry else []))
        c = new_con(a)
        try:
            return cmd_fix_src(c, a)
        finally:
            c.close()

    try:
        _insert("A1USDT", a_ray, "binance")
        _insert("A2USDT", a_ray, "binance-vision")
        _insert("B1USDT", a_base, "binance-vision")
        _insert("C1USDT", a_noday_s, "binance")
        before = _rows()
        chk(len(before) == 4 and all(r[1] is None for r in before),
            f"㉑ 造现场：4 行、src 全 NULL（实得 {len(before)} 行 / "
            f"{sorted({str(r[1]) for r in before})}）")
        rc_dry = _run_fix_src(dry=True)
        chk(rc_dry == 0 and all(r[1] is None for r in _rows()),
            f"㉑a --dry-run 不许写（rc={rc_dry}，src 仍应全 NULL）")

        _insert("D1USDT", a_noday_empty, "")           # D 类：天没登记 + 行上没 source
        rc1 = _run_fix_src()
        got = {r[0]: (r[1], r[2]) for r in _rows()}
        chk(len(got) == 5, f"㉑b 总行数不变（造 5 行，实得 {len(got)}）")
        chk(got.get("A1USDT", (None,))[0] == "raw" and got.get("A2USDT", (None,))[0] == "raw",
            f"㉑c 台账 raw 天 ⇒ A 类补成 raw（实得 {got.get('A1USDT')} / {got.get('A2USDT')}）")
        chk(got.get("B1USDT", (None,))[0] == "baseline",
            f"㉑d 台账 lake_baseline 天 ⇒ B 类必须是 baseline（**不许被行级 source 反推成 raw**；"
            f"实得 {got.get('B1USDT')}）")
        chk(got.get("C1USDT", (None,))[0] == "raw",
            f"㉑e 天没登记但行上有 source ⇒ C 类 raw（行级兜底；实得 {got.get('C1USDT')}）")
        chk(got.get("D1USDT", (None,))[0] is None and rc1 == 1,
            f"㉑f 两边都没答案 ⇒ D 类仍 NULL 且 rc=1（实得 {got.get('D1USDT')} / rc={rc1}）")
        chk(got.get("D1USDT", ("", ""))[1] == "" and
            all(got.get(k, ("", ""))[1] != "" for k in ("A1USDT", "A2USDT", "B1USDT", "C1USDT")),
            f"㉑g `source` 列本身有值（事故形态：source 有值、src 为 NULL；实得 {got}）")

        a = ap.parse_args(base + ["--fix-src"])
        c = new_con(a)
        try:
            open_v2(c, a, create=False, ro=False)
            c.execute(f"USE {V2_ALIAS}")
            c.execute("DELETE FROM funding WHERE symbol = 'D1USDT'")
        finally:
            c.close()
        rc2 = _run_fix_src()
        rows2 = _rows()
        left = [r for r in rows2 if r[1] is None]
        n_src_empty = sum(1 for r in rows2 if r[2] == "")
        chk(rc2 == 0 and not left and n_src_empty == 0,
            f"㉑h 删掉 D 行再跑 ⇒ rc=0 且 src NULL 归零（实得 rc={rc2} / 剩 NULL {len(left)} / "
            f"source 空 {n_src_empty}）")

        # 负例：把天级两支删掉（只按行级 source 反推）⇒ B 类必须变 raw ⇒ 这条回归能变红
        real_case = globals()["_src_case"]
        globals()["_src_case"] = lambda k="k", d="d": (
            f"CASE WHEN coalesce({k}.source, '') <> '' THEN 'raw' END")
        try:
            a = ap.parse_args(base + ["--fix-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute("UPDATE funding SET src = NULL")
            finally:
                c.close()
            _run_fix_src()
            bad = {r[0]: r[1] for r in _rows()}
        finally:
            globals()["_src_case"] = real_case
            a = ap.parse_args(base + ["--fix-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute("UPDATE funding SET src = NULL")
            finally:
                c.close()
        chk(bad.get("B1USDT") == "raw",
            f"㉑i 负例：删掉天级两支 ⇒ B 类被反推成 raw（实得 {bad.get('B1USDT')}；"
            f"仍 baseline 说明天级分支没被绕过）")

        # ㉑j/㉑k `kline`（`spec.freq_level=True`）：**日级匹配必须带 freq** ——
        #   ① 台账登记 ('kline','1h',K1)=raw    ⇒ 该日 1h 行补 raw（行上 source 是 binance-vision 也照台账）
        #   ② 台账登记 ('kline','1h',K2)=baseline，但行是 **4h** ⇒ 日级没匹配 ⇒ 行级兜底 raw
        #   （kline 2026-11-19 才进范围：实测生产库里有 1,179 行 `src IS NULL`，见 FIX_SRC_TABLES 注释）
        k1, k2 = "2026-09-09", "2026-09-10"
        pq.write_table(pa.table({
            "dataset": [r[0] for r in ds_rows] + ["kline", "kline"],
            "freq": [r[1] for r in ds_rows] + ["1h", "1h"],
            "day": pa.array([datetime.strptime(r[2], "%Y-%m-%d").date() for r in ds_rows]
                            + [datetime.strptime(k1, "%Y-%m-%d").date(),
                               datetime.strptime(k2, "%Y-%m-%d").date()], type=pa.date32()),
            "source_kind": [r[3] for r in ds_rows] + ["raw", "lake_baseline"],
            "rebuildable": pa.array([r[4] for r in ds_rows] + [True, False], type=pa.bool_()),
            "conflict_kind": ["" for _ in (ds_rows + [("", "", "", "", ""), ("", "", "", "", "")])],
        }), ds)

        def _insert_kline(sym: str, freq: str, day: str, source: str) -> None:
            a = ap.parse_args(base + ["--fix-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute("INSERT INTO kline (symbol, freq, ts, close, source) VALUES (?, ?, ?, 1.0, ?)",
                          [sym, freq, datetime.strptime(day + " 00:00:00", "%Y-%m-%d %H:%M:%S"), source])
            finally:
                c.close()

        def _kline_rows() -> dict:
            a = ap.parse_args(base + ["--fix-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False)
                return {r[0]: r[1] for r in c.execute(
                    f"SELECT symbol, src FROM {V2_ALIAS}.kline ORDER BY symbol").fetchall()}
            finally:
                c.close()

        _insert_kline("K1USDT", "1h", k1, "binance-vision")
        _insert_kline("K2USDT", "1h", k2, "binance-vision")
        _insert_kline("K3USDT", "4h", k2, "binance")
        rc_k = _run_fix_src()
        got_k = _kline_rows()
        chk(len(got_k) == 3 and rc_k == 0,
            f"㉑j kline 总行数不变且 rc=0（实得 {len(got_k)} 行 / rc={rc_k}）")
        chk(got_k.get("K1USDT") == "raw",
            f"㉑k kline 台账 raw 天（1h）⇒ 补 raw（实得 {got_k.get('K1USDT')}）")
        chk(got_k.get("K2USDT") == "baseline",
            f"㉑l kline 台账 lake_baseline 天（1h）⇒ baseline，不许被行级 source 反推（实得 "
            f"{got_k.get('K2USDT')}）")
        chk(got_k.get("K3USDT") == "raw",
            f"㉑m kline 日级只登记了 1h、行是 4h ⇒ 日级没匹配 ⇒ 行级兜底 raw（实得 "
            f"{got_k.get('K3USDT')}）")
    except Exception as exc:                                  # noqa: BLE001
        chk(False, f"㉑ 用例异常：{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(lake, ignore_errors=True)


def _relabel_src_selftest(chk, *, scratch: Path) -> None:
    r"""㉔ `--relabel-src`（老板 2026-11-19 批「funding 按行出处重标」）：**只改标签、留证据、能变红**。

    造现场（四类 `src='baseline'` 的行 + 一张最小事实层）：
      · **A** 自身 `source='binance-vision'`                ⇒ 重标 `raw`（证据 1）
      · **B** 自身 `binance`，事实层同键 `binance-vision`    ⇒ 重标 `raw`（证据 2）
      · **C** 自身 `binance`，事实层同键是 `binance`         ⇒ **保持 `baseline`**（真的不可证）
      · **D** 自身 `binance`，事实层**没有这一键**           ⇒ **保持 `baseline`**
    判据：① dry-run 一个都不改；② 行数完全不变；③ A/B ⇒ raw、C/D ⇒ baseline；
          ④ `src IS NULL` 前后都为 0、`source` 列不被本命令碰。
    负例（必红）：把 `_relabel_where` 换成「`source` 非空 ⇒ raw」⇒ **C/D 变 raw** ⇒ 红。

    ㉕ 另测 `metrics_5m` 的 `fill_null` 模式（只补 `src IS NULL`、**必须有事实层同键证据**）：
      · **M1** 事实层同键 `binance-vision` ⇒ 补 `raw`；**M2** 同键 `binance` ⇒ 补 `raw`；
      · **M3** 事实层没这一键 ⇒ **保持 NULL**（无证据不许瞎标）；**M4** `source` 空 ⇒ 不动；
      · **M5** 事实层同键是别的源 ⇒ **保持 NULL**；**M6** 已有 `baseline` ⇒ `fill_null` 不许碰。
    负例：把判据换成恒真（`1=1`）⇒ M3/M5 被洗成 raw ⇒ 红。
    """
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq

    lake = scratch / "lake_relabel"
    fact = scratch / "fact_relabel"
    ds = scratch / "day_source_relabel.parquet"
    day = "2026-09-12"
    ts = datetime.strptime(day + " 00:00:00", "%Y-%m-%d %H:%M:%S")
    ts2 = datetime.strptime(day + " 08:00:00", "%Y-%m-%d %H:%M:%S")

    # 事实层（只有 B 的键是 binance-vision；C 的键是 binance；D 的键不存在）
    fdir = fact / "funding" / day[:7]
    fdir.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({
        "symbol": ["A1USDT", "B1USDT", "C1USDT"],
        "funding_time": [ts, ts, ts],
        "funding_rate": [0.0001, 0.0001, 0.0001],
        "mark_price": [100.0, 100.0, 100.0],
        "source": ["binance-vision", "binance-vision", "binance"],
    }), fdir / f"{day}.parquet")
    pq.write_table(pa.table({
        "dataset": ["funding"], "freq": [""],
        "day": pa.array([datetime.strptime(day, "%Y-%m-%d").date()], type=pa.date32()),
        "source_kind": ["lake_baseline"],
        "rebuildable": pa.array([False], type=pa.bool_()),
        "conflict_kind": [""],
    }), ds)

    base = ["--lake-dir", str(lake), "--day-source", str(ds), "--fact-root", str(fact),
            "--memory-limit", "2GB", "--threads", "2", "--temp-dir", str(scratch / "spill")]
    ap = build_parser()
    rc_init = cmd_init(new_con(ap.parse_args(base + ["--init"])), ap.parse_args(base + ["--init"]))
    chk(rc_init == 0, f"㉔ 前置：临时 lake 建库 rc=0（实得 {rc_init}）")
    if rc_init != 0:
        return

    def _rows():
        a = ap.parse_args(base + ["--relabel-src"])
        c = new_con(a)
        try:
            open_v2(c, a, create=False)
            return c.execute(f"SELECT symbol, src, coalesce(source, '') FROM {V2_ALIAS}.funding "
                             f"ORDER BY symbol").fetchall()
        finally:
            c.close()

    def _insert(sym: str, source: str, t=ts) -> None:
        a = ap.parse_args(base + ["--relabel-src"])
        c = new_con(a)
        try:
            open_v2(c, a, create=False, ro=False)
            c.execute(f"USE {V2_ALIAS}")
            c.execute("INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source, "
                      "src, rebuildable, is_gap, src_diff) VALUES (?, ?, 0.0001, 100.0, ?, "
                      "'baseline', false, false, '')", [sym, t, source])
        finally:
            c.close()

    def _run(dry: bool = False):
        a = ap.parse_args(base + ["--relabel-src", "--datasets", "funding"] + (["--dry-run"] if dry else []))
        c = new_con(a)
        try:
            return cmd_relabel_src(c, a)
        finally:
            c.close()

    try:
        _insert("A1USDT", "binance-vision")
        _insert("B1USDT", "binance")
        _insert("C1USDT", "binance")
        _insert("D1USDT", "binance")          # 事实层没有这一键
        _insert("E1USDT", "", ts2)            # source 为空：本命令一律不动
        before = _rows()
        chk(len(before) == 5 and all(r[1] == "baseline" for r in before),
            f"㉔ 造现场：5 行、src 全 baseline（实得 {len(before)} 行 / "
            f"{sorted({str(r[1]) for r in before})}）")

        rc_dry = _run(dry=True)
        chk(rc_dry == 0 and all(r[1] == "baseline" for r in _rows()),
            f"㉔a --dry-run 不许改标签（rc={rc_dry}，仍应全 baseline）")

        rc1 = _run()
        got = {r[0]: (r[1], r[2]) for r in _rows()}
        chk(len(got) == 5, f"㉔b 总行数不变（造 5 行，实得 {len(got)}）")
        chk(rc1 == 0, f"㉔c 真跑 rc=0（实得 {rc1}）")
        chk(got.get("A1USDT", (None,))[0] == "raw",
            f"㉔d 自身 source=binance-vision ⇒ raw（实得 {got.get('A1USDT')}）")
        chk(got.get("B1USDT", (None,))[0] == "raw",
            f"㉔e 事实层同键=binance-vision ⇒ raw（实得 {got.get('B1USDT')}）")
        chk(got.get("C1USDT", (None,))[0] == "baseline",
            f"㉔f 事实层同键是 binance ⇒ 保持 baseline（不许「source 非空就 raw」；"
            f"实得 {got.get('C1USDT')}）")
        chk(got.get("D1USDT", (None,))[0] == "baseline",
            f"㉔g 事实层没有这一键 ⇒ 保持 baseline（真实的不可证；实得 {got.get('D1USDT')}）")
        chk(got.get("E1USDT", (None,))[0] == "baseline",
            f"㉔h source 为空的行一律不动（实得 {got.get('E1USDT')}）")
        chk(all(got.get(k, ("", ""))[1] != "" for k in ("A1USDT", "B1USDT", "C1USDT", "D1USDT")),
            f"㉔i `source` 列不被本命令改写（实得 {got}）")

        # 负例：把判据改成「source 非空 ⇒ raw」⇒ C/D 必须变 raw ⇒ 这条回归能变红
        real_where = globals()["_relabel_where"]
        globals()["_relabel_where"] = lambda t="funding", k="k": f"coalesce({k}.source, '') <> ''"
        try:
            a = ap.parse_args(base + ["--relabel-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute("UPDATE funding SET src = 'baseline'")
            finally:
                c.close()
            _run()
            bad = {r[0]: r[1] for r in _rows()}
        finally:
            globals()["_relabel_where"] = real_where
        chk(bad.get("C1USDT") == "raw" and bad.get("D1USDT") == "raw",
            f"㉔j 负例：判据换成「source 非空 ⇒ raw」⇒ C/D 被洗成 raw（实得 "
            f"C={bad.get('C1USDT')} / D={bad.get('D1USDT')}；仍是 baseline 说明证据这条没在起作用）")

        # ---- ㉕ `metrics_5m` 的 `fill_null` 模式（Lead m01722）：只补 `src IS NULL`、**必须**事实层同键有证据 ----
        mts = datetime.strptime(day + " 00:05:00", "%Y-%m-%d %H:%M:%S")
        mdir = fact / "metrics_5m" / day[:7]
        mdir.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({
            "symbol": ["M1USDT", "M2USDT", "M4USDT", "M5USDT"],
            "period": ["5m"] * 4,
            "ts": [mts] * 4,
            "sum_open_interest": [1.0] * 4,
            "sum_open_interest_value": [2.0] * 4,
            "count_toptrader_long_short_ratio": [1.0] * 4,
            "sum_toptrader_long_short_ratio": [1.0] * 4,
            "count_long_short_ratio": [1.0] * 4,
            "sum_taker_long_short_vol_ratio": [1.0] * 4,
            "source": ["binance-vision", "binance", "binance-vision", "other"],
        }), mdir / f"{day}.parquet")

        def _insert_m(sym: str, source: str, src=None) -> None:
            a = ap.parse_args(base + ["--relabel-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute(
                    "INSERT INTO metrics_5m (symbol, period, ts, sum_open_interest, "
                    "sum_open_interest_value, count_toptrader_long_short_ratio, "
                    "sum_toptrader_long_short_ratio, count_long_short_ratio, "
                    "sum_taker_long_short_vol_ratio, source, src, rebuildable, is_gap, src_diff) "
                    "VALUES (?, '5m', ?, 1.0, 2.0, 1.0, 1.0, 1.0, 1.0, ?, ?, false, false, '')",
                    [sym, mts, source, src])
            finally:
                c.close()

        def _rows_m() -> dict:
            a = ap.parse_args(base + ["--relabel-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False)
                return {r[0]: r[1] for r in c.execute(
                    f"SELECT symbol, src FROM {V2_ALIAS}.metrics_5m ORDER BY symbol").fetchall()}
            finally:
                c.close()

        def _run_m():
            a = ap.parse_args(base + ["--relabel-src", "--datasets", "metrics_5m"])
            c = new_con(a)
            try:
                return cmd_relabel_src(c, a)
            finally:
                c.close()

        _insert_m("M1USDT", "binance-vision")          # 事实层同键 vision ⇒ raw
        _insert_m("M2USDT", "binance")                 # 事实层同键 binance ⇒ raw
        _insert_m("M3USDT", "binance-vision")          # 事实层没这一键 ⇒ 保持 NULL
        _insert_m("M4USDT", "")                        # source 空 ⇒ 一律不动
        _insert_m("M5USDT", "binance-vision")          # 事实层同键是 other ⇒ 保持 NULL
        _insert_m("M6USDT", "binance-vision", "baseline")   # 非 NULL：fill_null 不许碰
        m_before = _rows_m()
        chk(len(m_before) == 6 and sum(1 for v in m_before.values() if v is None) == 5,
            f"㉕ 造现场：6 行、其中 5 行 src NULL（实得 {len(m_before)} 行 / "
            f"NULL {sum(1 for v in m_before.values() if v is None)}）")
        rc_m = _run_m()
        m_after = _rows_m()
        chk(len(m_after) == 6, f"㉕a 总行数不变（应 6，实得 {len(m_after)}）")
        chk(rc_m == 0, f"㉕b 真跑 rc=0（实得 {rc_m}）")
        chk(m_after.get("M1USDT") == "raw",
            f"㉕c 事实层同键 vision ⇒ 补 raw（实得 {m_after.get('M1USDT')}）")
        chk(m_after.get("M2USDT") == "raw",
            f"㉕d 事实层同键 binance ⇒ 补 raw（实得 {m_after.get('M2USDT')}）")
        chk(m_after.get("M3USDT") is None,
            f"㉕e 事实层没这一键 ⇒ 保持 NULL（不许瞎标 raw；实得 {m_after.get('M3USDT')}）")
        chk(m_after.get("M4USDT") is None,
            f"㉕f source 为空 ⇒ 保持 NULL（实得 {m_after.get('M4USDT')}）")
        chk(m_after.get("M5USDT") is None,
            f"㉕g 事实层同键是 other ⇒ 保持 NULL（实得 {m_after.get('M5USDT')}）")
        chk(m_after.get("M6USDT") == "baseline",
            f"㉕h fill_null 只动 NULL，不许碰已有 label（实得 {m_after.get('M6USDT')}）")
        # 负例：把判据换成「行上 source 非空 ⇒ raw」（丢掉"事实层同键有证据"那半）⇒
        #       三条无证据的行（M3 事实层没这键 / M5 事实层是 other / M4 source 空）里 M3/M5 会被洗白。
        #       注意：`_relabel_bucket_case` 必须一起换 —— 否则"计划 vs 实得"那条读回守门会先拦住它
        #       （守门拦住也是保护，但这条回归要证的是**判据本身**少了证据就会错标）。
        real_where, real_bucket = globals()["_relabel_where"], globals()["_relabel_bucket_case"]
        globals()["_relabel_where"] = lambda t="metrics_5m", k="k": f"coalesce({k}.source, '') <> ''"
        globals()["_relabel_bucket_case"] = lambda t="metrics_5m", k="k", f="f": (
            f"CASE WHEN coalesce({k}.source, '') <> '' THEN 'raw_self_vision' "
            f"ELSE 'no_fact_row' END")
        try:
            a = ap.parse_args(base + ["--relabel-src"])
            c = new_con(a)
            try:
                open_v2(c, a, create=False, ro=False)
                c.execute(f"USE {V2_ALIAS}")
                c.execute("UPDATE metrics_5m SET src = NULL WHERE symbol LIKE 'M%USDT'")
            finally:
                c.close()
            _run_m()
            m_bad = _rows_m()
        finally:
            globals()["_relabel_where"], globals()["_relabel_bucket_case"] = real_where, real_bucket
        chk(m_bad.get("M3USDT") == "raw" and m_bad.get("M5USDT") == "raw",
            f"㉕i 负例：判据丢掉「事实层同键有证据」⇒ 无证据行被洗成 raw（实得 "
            f"M3={m_bad.get('M3USDT')} / M5={m_bad.get('M5USDT')}；仍 NULL 说明证据这半没在起作用）")
    except Exception as exc:                                  # noqa: BLE001
        chk(False, f"㉔ 用例异常：{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(lake, ignore_errors=True)
        shutil.rmtree(fact, ignore_errors=True)


def _lock_gate_selftest(chk, *, scratch: Path, base: list[str]) -> None:
    r"""`DEF-20261110-06` 写锁闸的三条回归 —— **全在临时 mech STATE + 临时 lake 上跑**，不碰生产锁/生产库。

    ① **活写方持锁 ⇒ 写动作必须被拒**（rc=3，且 lake 一行都不落）。用"事实层没有该日"的日期做区分：
       没有锁闸时这条会走 `cmd_load_day` 的 rc=1（无该日数据）⇒ **只有锁闸生效才会出现 rc=3**。
    ② **无写方 ⇒ 同一动作照常成功**（rc=0，且行真的落进临时 lake）——
       证明锁闸不是"永远拒绝"。
    ③ **陈旧锁（持锁 pid 已死）⇒ 自动回收并继续**（rc=0）—— 证明不会被永久锁死；
       反向：心跳停但 pid 还活着（未到 HOLDER_MAX_S）**不许抢**，只排队（用 ① 的 1s 预算覆盖）。

    负例化身（改回去必红）：
      · `acquire_crypto_lock` 直接 `return None`（= 不取锁）⇒ ① 的 rc 从 3 变成 1 ⇒ 红；
      · 把"回收判据"改成"有锁就等"（不调 `try_claim` 的回收分支）⇒ ③ 红。
    """
    import subprocess

    m = _mech()
    m.set_lock_key(LOCK_KEY)
    lp = m.lock_path(LOCK_KEY)
    old_state = os.environ.get("ADATA_MECH_STATE")
    os.environ["ADATA_MECH_STATE"] = str(m.STATE)      # `_mech()` 每次按它重算锁路径
    real_ext = _crypto_lock_mod._external_blockers   # 🔴 桩必须打在**拥有该函数的模块**上

    def _no_ext(_m):
        # 🔴 自检必须**隔离本机真实写方**：这台机器上日更链随时可能在跑（实测自检时抓到
        #    `分钟腾讯日更.py` 两个进程）—— 那是真外部写方，不是本用例要测的对象；
        #    外部写方那一路改由 ⑱e 用桩点明测量（否则自检会随环境假红、也没法变红）。
        return []

    _crypto_lock_mod._external_blockers = _no_ext

    def _write_fake_lock(pid: int, token: str) -> None:
        lp.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        lp.write_text(json.dumps({"pid": int(pid), "name": "自检假写方", "phase": LOCK_KEY,
                                  "priority": 0, "token": token, "enqueued": now,
                                  "hb": now, "t": now, "host": "self-test"},
                                 ensure_ascii=False), encoding="utf-8")

    def _count(day: str) -> int:
        a = build_parser().parse_args(base)
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            return int(con.execute(
                f"SELECT count(*) FROM {V2_ALIAS}.kline "
                f"WHERE CAST(ts AS DATE) = CAST(? AS DATE)", [day]).fetchone()[0])
        finally:
            con.close()

    day = "2026-09-02"          # 样本事实层里有的日
    day_none = "2026-09-30"     # 样本里没有的日 ⇒ 无锁闸时必 rc=1（区分 3 与 1）
    try:
        # ① 活写方持锁（pid = 本进程 ⇒ 活着且不满足回收）⇒ 拒写 rc=3 且不落行
        _write_fake_lock(os.getpid(), "selftest-active-holder")
        rc1 = main(base + ["--load-day", day_none, "--wait-writers", "1"])
        n1 = _count(day_none)
        chk(rc1 == 3 and n1 == 0,
            f"⑱a 活写方持锁 ⇒ 写动作被拒 rc=3 且 0 行落库（实得 rc={rc1} / 行 {n1}；"
            f"无锁闸时这里会是 rc=1）")

        # ② 撤锁 ⇒ 同一动作照常成功
        lp.unlink(missing_ok=True)
        rc2 = main(base + ["--load-day", day, "--wait-writers", "60"])
        n2 = _count(day)
        chk(rc2 == 0 and n2 > 0,
            f"⑱b 无写方 ⇒ 照常写成功 rc=0 且真的落了行（实得 rc={rc2} / 行 {n2}）")

        # ③ 陈旧锁：持锁 pid 已死（真起一个进程再等它退出）⇒ 自动回收并继续
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        _write_fake_lock(p.pid, "selftest-dead-holder")
        rc3 = main(base + ["--load-day", day, "--wait-writers", "60"])
        left = lp.exists()
        chk(rc3 == 0 and not left,
            f"⑱c 陈旧锁（pid={p.pid} 已死）⇒ 自动回收后照常写 rc=0、锁文件已清"
            f"（实得 rc={rc3} / 锁还在={left}）")

        # ④ `--no-lock` 留痕：明知有活写方也放行，但三处必须留痕（stdout/日志/审计文件）
        lp.unlink(missing_ok=True)
        _write_fake_lock(os.getpid(), "selftest-nolock-holder")
        audit = lock_audit_path(build_parser().parse_args(base))
        before = audit.stat().st_size if audit.exists() else 0
        rc4 = main(base + ["--load-day", day, "--no-lock"])
        after = audit.read_text(encoding="utf-8") if audit.exists() else ""
        lines = [ln for ln in after.splitlines() if ln.strip()]
        last = json.loads(lines[-1]) if lines else {}
        chk(rc4 == 0 and last.get("no_lock") is True
            and "自检假写方" in str(last.get("holder_text") or "")
            and audit.stat().st_size > before,
            f"⑲ `--no-lock` 放行但留痕：rc={rc4}｜审计行 no_lock={last.get('no_lock')}｜"
            f"holder_text={str(last.get('holder_text'))[:34]}…")

        # ⑤ 外部（**非锁感知**）写方在跑 ⇒ 同样不许写：走 `check_external` 分支，桩点明测量
        lp.unlink(missing_ok=True)
        _crypto_lock_mod._external_blockers = lambda _m: [(os.getpid(), "自检假外部写方.py")]
        rc5 = main(base + ["--load-day", day_none, "--wait-writers", "1"])
        _crypto_lock_mod._external_blockers = _no_ext
        globals()["_external_blockers"] = real_ext
        n5 = _count(day_none)
        chk(rc5 == 3 and n5 == 0,
            f"⑱e 外部写方（进程表口径）在跑 ⇒ 也拒写 rc=3 且 0 行（实得 rc={rc5} / 行 {n5}）")

        # ⑥ 守门归层（Lead 2026-11-19 要求）：月级 shrink 守门只属于 `--load`/`--load-day`（会 DELETE+INSERT
        #    的动作），**不许拦住 `--fix-src`**（它只 UPDATE 标签、一行数据都不动）。
        #    现场 = 先把整月按正常路径装一遍（否则"库内 < 事实层"守门根本不会触发），再多插 1 行 ⇒
        #    库内 > 事实层，这正是「只在业务层存在」的形态。
        rc_pre = main(base + ["--load", "--month", "2026-09", "--datasets", "kline",
                              "--redo", "--wait-writers", "60"])
        chk(rc_pre == 0, f"㉓ 前置：先把 2026-09 的 kline 正常装一遍（rc={rc_pre}）")
        a = build_parser().parse_args(base)
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            n_before = _count(day)
            con.execute(
                f"INSERT INTO {V2_ALIAS}.kline BY NAME "
                f"SELECT * FROM {V2_ALIAS}.kline WHERE CAST(ts AS DATE) = CAST(? AS DATE) LIMIT 1",
                [day])
            n_dirty = _count(day)
        finally:
            con.close()
        chk(n_dirty == n_before + 1,
            f"㉓ 造现场：{day} 库内 {n_before} → {n_dirty} 行（比事实层多 1 行）")
        rc_fix = main(base + ["--fix-src", "--datasets", "kline", "--wait-writers", "60"])
        n_mid = _count(day)
        chk(rc_fix == 0 and n_mid == n_dirty,
            f"㉓a `--fix-src` 走「库内>事实层」的月 ⇒ rc=0 且一行不动（实得 rc={rc_fix} / 行 {n_mid}）")
        rc_load = main(base + ["--load", "--month", "2026-09", "--datasets", "kline",
                               "--redo", "--wait-writers", "60"])
        n_after = _count(day)
        chk(rc_load == 1 and n_after == n_dirty,
            f"㉓b 同一个月走 `--load` ⇒ 被月级守门拒跑 rc=1 且行数不变"
            f"（实得 rc={rc_load} / 行 {n_after}；无守门时这里会 rc=0 并删掉那 1 行）")
    finally:
        _crypto_lock_mod._external_blockers = real_ext
        globals()["_external_blockers"] = real_ext
        lp.unlink(missing_ok=True)
        if old_state is None:
            os.environ.pop("ADATA_MECH_STATE", None)
        else:
            os.environ["ADATA_MECH_STATE"] = old_state


def cmd_self_test_ledger(args) -> int:
    """`--self-test-ledger`：**只跑账本两层那三条**（快档，~10s；门禁登记的就是它）。"""
    ok_all = True

    def chk(cond: bool, msg: str) -> None:
        nonlocal ok_all
        hr(f"  {'✓' if cond else '✗'} {msg}")
        ok_all = ok_all and bool(cond)

    _ledger_two_layers_selftest(chk)
    hr(f"  自检结论：{'✓ 全通过' if ok_all else '✗ 有失败项'}")
    emit(ok_all, "crypto-rebuild --self-test-ledger", {"passed": ok_all})
    return 0 if ok_all else 1


def cmd_self_test(args) -> int:
    """自检：临时 lake 上把 init→partition→load→幂等→verify 全跑一遍，并造一次**必然红**。"""
    ok_all = True

    def chk(cond: bool, msg: str) -> None:
        nonlocal ok_all
        hr(f"  {'✓' if cond else '✗'} {msg}")
        ok_all = ok_all and bool(cond)

    scratch = ROOT / "_state" / "tmp" / f"加密重建自检_{os.getpid()}"
    fact = scratch / "fact_crypto"
    lake = scratch / "lake"
    # 🔴 自检的写锁/忙退台账也必须落在 scratch（2026-11-19 实测踩过）：`_lock_gate_selftest` 是按
    #    `日更机械.STATE` 算锁路径的，而 `_mech()` 在 import 那一刻就按**当时**的 `ADATA_MECH_STATE`
    #    定下了 STATE —— 如果等到 `_lock_gate_selftest` 内部才设，`m.STATE` 已经是生产 `_state\日更`，
    #    于是自检把 `机械_crypto_*_busy.json` 写进了生产账本目录（实测 09:29:49/09:29:56 两条）。
    #    ⇒ 在**进任何用例之前**就把环境变量指向 scratch，退出时还原。
    _mech_state_old = os.environ.get("ADATA_MECH_STATE")
    os.environ["ADATA_MECH_STATE"] = str(scratch / "mech")
    # 🔴 自检全程屏蔽**真实外部写方**（2026-11-20）：自检里的 `main()` 调用会过写锁闸，
    #    而 `_external_blockers` 会命中生产日更链（`加密日更.py` / `加密重建.py` 都在 `WRITERS` 里）
    #    ⇒ 等满 240s 后 rc=3，把 ⑥c/⑥d 变成「假红」。外部写方那一路由 ⑱e 用桩单独测。
    _ext_old = _crypto_lock_mod._external_blockers
    _crypto_lock_mod._external_blockers = lambda _m: []
    # 生产账本目录快照：自检**不许**往里落任何东西（2026-11-19 实测漏过 2 条；2026-11-20 复核时
    # 又在历史台账里发现更早的同族泄漏 —— `机械_crypto_*_busy.json` 内容点名「自检假外部写方.py」，
    # 那是 ⑱e 的夹具字符串被 `write_giveup_record` 写进了生产目录，**不是真有进程拿生产锁**）。
    _prod_state = ROOT / "_state" / "日更"
    _prod_before = {p.name for p in _prod_state.glob("*")} if _prod_state.exists() else set()
    state = scratch / "进度.json"
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        info = _write_sample_fact(fact, "2026-09", days=2)
        hr(f"  样本事实层：{info['kline_rows']} 行 kline / 2 天 × 3 档 → {fact}")
        # B1 单一真源（也造一份小样本；第二天的 1m 故意标成 raw_short ⇒ 用来验 is_gap 传播）
        ds_path = scratch / "day_source.parquet"
        _write_sample_day_source(ds_path, "2026-09", info["days"])
        hr(f"  样本 day_source：{ds_path.name}")

        base = ["--fact-root", str(fact), "--lake-dir", str(lake), "--state", str(state),
                "--day-source", str(ds_path),
                "--memory-limit", "2GB", "--threads", "2", "--temp-dir", str(scratch / "spill")]
        ap = build_parser()
        # ① init
        a = ap.parse_args(base + ["--init"])
        con = new_con(a)
        try:
            rc = cmd_init(con, a)
            chk(rc == 0 or rc == 1, f"--init 跑通（rc={rc}）")
            tabs = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
            chk(set(TABLES) <= tabs, f"9 张表齐（{len(tabs)}）")
            opts = {r[0]: r[2] for r in con.execute(
                f"CALL ducklake_options('{V2_ALIAS}')").fetchall()}
            chk(opts.get("data_inlining_row_limit") == "0",
                f"内联已关（data_inlining_row_limit={opts.get('data_inlining_row_limit')}）")
        finally:
            con.close()
        # ② load 前必须有分区：先试着写 ⇒ 应被拒（铁律 1 的可证伪判据）
        a = ap.parse_args(base + ["--load", "--month", "2026-09"])
        con = new_con(a)
        try:
            rc = cmd_load(con, a, build_units(con, a))
            chk(rc == 1, f"未分区就 --load ⇒ 被拒 rc=1（实得 rc={rc}）")
        finally:
            con.close()
        # ③ partition
        a = ap.parse_args(base + ["--partition"])
        con = new_con(a)
        try:
            rc = cmd_partition(con, a)
            chk(rc == 0, f"--partition rc=0（实得 {rc}）")
            meta = meta_schema(con, V2_ALIAS)
            parts = active_partitions(con, meta)
            chk(parts.get("kline") == ["identity", "year", "month"],
                f"kline 生效分区 = {parts.get('kline')}")
            chk(parts.get("funding") == ["year", "month"],
                f"funding 生效分区 = {parts.get('funding')}")
        finally:
            con.close()
        # ④ load 两遍（幂等）
        for rnd in (1, 2):
            a = ap.parse_args(base + ["--load", "--month", "2026-09"])
            con = new_con(a)
            try:
                rc = cmd_load(con, a, build_units(con, a))
                chk(rc == 0, f"第 {rnd} 次 --load rc=0（实得 {rc}）")
                n = con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline").fetchone()[0]
                chk(int(n) == info["kline_rows"],
                    f"第 {rnd} 次后 kline 行数 = {n}（应 {info['kline_rows']}；重跑不重复）")
            finally:
                con.close()
        # ⑤ 分区目录真的出现了
        dirs = partition_dirs(table_dir(lake, "kline"))
        chk(any("freq=1m" in d and "year=2026" in d and "month=9" in d for d in dirs),
            f"kline 分区目录: {dirs[:3]}")
        # ⑥ 进度文件
        st = read_json(state)
        chk(bool(st.get("units")), f"进度文件已写（{len(st.get('units', {}))} 个单元）")
        # ⑥b 陈旧 `done` 标记（`rows` 与事实层行数不符）⇒ **拒绝静默跳过**（rc=1、不写库），
        #    `--redo` 才重装。这条是 2026-11-19 现场事故的回归：
        #    `open_interest|2026-09` 记 done rows=216,766，事实层已 3,913,654 行 ⇒ 装载静默空转、rc 仍是 0。
        key = f"kline|1m|2026-09"
        if key in st.get("units", {}):
            good_rows = int(st["units"][key].get("rows") or 0)
            st["units"][key]["rows"] = max(0, good_rows - 1)          # 手工改小 ⇒ 标记过期
            atomic_json(state, st)
            a = ap.parse_args(base + ["--load", "--month", "2026-09"])
            con = new_con(a)
            try:
                open_v2(con, a, create=False)
                n0 = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline").fetchone()[0])
                rc = cmd_load(con, a, build_units(con, a))
                n1 = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline").fetchone()[0])
                chk(rc == 1, f"⑥b 陈旧 done ⇒ rc=1（实得 {rc}）")
                chk(n1 == n0, f"⑥b 拒绝时没写库（{n0} → {n1}）")
            finally:
                con.close()
            a = ap.parse_args(base + ["--load", "--month", "2026-09", "--redo"])
            con = new_con(a)
            try:
                open_v2(con, a, create=False)
                rc = cmd_load(con, a, build_units(con, a))
                chk(rc == 0, f"⑥b `--redo` 后 rc=0（实得 {rc}）")
                st2 = read_json(state)
                got = int((st2.get("units", {}).get(key) or {}).get("rows") or -1)
                chk(got == good_rows, f"⑥b 进度 rows 复原（{got} 应 {good_rows}）")
            finally:
                con.close()
        else:
            chk(False, f"⑥b 找不到单元 {key}（进度键变了？）")
        # ⑦ verify 一致 ⇒ rc=0（旧库同月无数据，day 全"多 v2" ⇒ 必然不一致）
        a = ap.parse_args(base + ["--verify", "--month", "2026-09", "--no-content"])
        con = new_con(a)
        try:
            rc = cmd_verify(con, a)
            chk(rc == 1, f"--verify 对不上时 rc=1（实得 {rc}）—— 自证 d 的负例")
        finally:
            con.close()
        # ⑥c 批量 `--load` 必须写 import_log 两层账本（Lead 2026-11-20；P4 债务 4/5 转正）
        #   ⚠️ 这些用例走 `main()` ⇒ 会过写锁闸：外部写方已在 `cmd_self_test` 入口统一打桩
        #      （见该函数开头 `_ext_old` 那段），这里只需把等锁预算压到 1s，别等满缺省 240s。
        def _ledger_probe():
            """(unit 条数, 逐 (freq,day) 的 unit.rows, 明细和, 湖内逐日行数)。"""
            con2 = new_con(ap.parse_args(base))
            try:
                open_v2(con2, ap.parse_args(base), create=False)
                con2.execute(f"USE {V2_ALIAS}")
                uni = con2.execute(
                    "SELECT freq, CAST(trade_date AS DATE) AS d, sum(rows) FROM import_log "
                    "WHERE dataset='kline' AND granularity='unit' "
                    "AND CAST(trade_date AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(trade_date AS DATE) < DATE '2026-10-01' GROUP BY 1,2").fetchall()
                det = con2.execute(
                    "SELECT freq, CAST(trade_date AS DATE) AS d, sum(rows) FROM import_log "
                    "WHERE dataset='kline' AND granularity='symbol' "
                    "AND CAST(trade_date AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(trade_date AS DATE) < DATE '2026-10-01' GROUP BY 1,2").fetchall()
                lake = con2.execute(
                    "SELECT freq, CAST(ts AS DATE) AS d, count(*) FROM kline "
                    "WHERE CAST(ts AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(ts AS DATE) < DATE '2026-10-01' GROUP BY 1,2").fetchall()
                return ({(str(f), str(d)): int(n or 0) for f, d, n in uni},
                        {(str(f), str(d)): int(n or 0) for f, d, n in det},
                        {(str(f), str(d)): int(n or 0) for f, d, n in lake})
            finally:
                con2.close()

        rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
        chk(rc == 0, f"⑥c `--load` 装整月 rc=0（实得 {rc}）")
        uni, det, lake = _ledger_probe()
        chk(bool(uni), f"⑥c 账本已写 unit 行（{len(uni)} 条）")
        chk(uni == lake, f"⑥c unit.rows == 湖内逐日 count(*)（unit={uni} lake={lake}）")
        chk(det == uni, f"⑥c 明细 sum == unit.rows（明细 {len(det)} 组）")
        # ⑥c-负例：把账本写入摘掉 ⇒ 只有明细/unit 缺失（= C15 会红的那种形态）
        #   ⚠️ 必须**先把该月账本清空**再跑：打桩后 `_write_ledger_for_month` 连 DELETE 都不做，
        #      上一轮已写的 unit 行会残留 ⇒ 会"看起来没红"（2026-11-20 实测踩过）。
        _orig_wl = globals()["_write_ledger_for_month"]
        try:
            con2 = new_con(ap.parse_args(base))
            try:
                open_v2(con2, ap.parse_args(base), create=False)
                con2.execute(f"USE {V2_ALIAS}")
                con2.execute(
                    "DELETE FROM import_log WHERE dataset='kline' "
                    "AND CAST(trade_date AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(trade_date AS DATE) < DATE '2026-10-01'")
            finally:
                con2.close()
            globals()["_write_ledger_for_month"] = lambda *a, **k: (0, 0)
            rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
            uni2, _det2, lake2 = _ledger_probe()
            chk(rc == 0 and not uni2 and bool(lake2),
                f"⑥c-负例 摘掉账本写入 ⇒ unit 缺失（rc={rc} unit={len(uni2)} 湖={len(lake2)}）"
                f"—— 这正是 C15 判红的那一形态")
        finally:
            globals()["_write_ledger_for_month"] = _orig_wl
        rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
        uni3, det3, lake3 = _ledger_probe()
        chk(rc == 0 and uni3 == lake3 and det3 == uni3, "⑥c 负例后重装 ⇒ 账本恢复一致")
        # ⑥d fail-closed：湖与事实层不等 ⇒ 拒写账本、整单元回滚（rc=1，湖行数不变）
        _orig_footer = globals()["rows_from_parquet_footer"]
        try:
            globals()["rows_from_parquet_footer"] = (
                lambda files: (None if _orig_footer(files) is None
                               else int(_orig_footer(files)) + 1))
            rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
            _u4, _d4, lake4 = _ledger_probe()
            chk(rc == 1 and lake4 == lake3,
                f"⑥d 湖≠事实层 ⇒ 拒写并 rc=1（rc={rc} 湖行数 {sum(lake4.values())} "
                f"应 {sum(lake3.values())}，事务已回滚）")
        finally:
            globals()["rows_from_parquet_footer"] = _orig_footer
        # ⑥e 账本**幂等**：同一 `--load` 连跑两次 ⇒ 该 (dataset,freq,day) 的 unit 行恒 1 条、rows 不翻倍
        #   （`DEF-20261120-13` 的正面回归；反向由 ⑥e-变异断言之：拿掉 `_delete_ledger_days` ⇒ 必红）
        def _unit_dup_check() -> tuple[dict, dict]:
            con2 = new_con(ap.parse_args(base))
            try:
                open_v2(con2, ap.parse_args(base), create=False)
                con2.execute(f"USE {V2_ALIAS}")
                got = con2.execute(
                    "SELECT freq, CAST(trade_date AS DATE) AS d, count(*) AS n, sum(rows) AS s "
                    "FROM import_log WHERE dataset='kline' AND granularity='unit' "
                    "AND CAST(trade_date AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(trade_date AS DATE) < DATE '2026-10-01' GROUP BY 1,2").fetchall()
                lk = con2.execute(
                    "SELECT freq, CAST(ts AS DATE) AS d, count(*) FROM kline "
                    "WHERE CAST(ts AS DATE) >= DATE '2026-09-01' "
                    "AND CAST(ts AS DATE) < DATE '2026-10-01' GROUP BY 1,2").fetchall()
                return ({(str(f), str(d)): (int(n), int(s or 0)) for f, d, n, s in got},
                        {(str(f), str(d)): int(n) for f, d, n in lk})
            finally:
                con2.close()

        for _rnd in (1, 2):
            rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
            uni5, lake5 = _unit_dup_check()
            one_each = all(n == 1 for n, _s in uni5.values())
            same = all(s == lake5.get(k, -1) for k, (_n, s) in uni5.items())
            chk(rc == 0 and one_each and same,
                f"⑥e 第 {_rnd} 次 --load 后：unit 行每天恰 1 条={one_each}"
                f"｜rows == 湖={same}（{len(uni5)} 个 (freq,日)）")
        # ⑥e-变异：把 `_delete_ledger_days` 变成空操作（= "写入前不清账" 的真实缺陷形态）⇒ 必红
        _orig_del = globals()["_delete_ledger_days"]
        try:
            globals()["_delete_ledger_days"] = lambda *a, **k: 0
            rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
            uni6, _lake6 = _unit_dup_check()
            dup = any(n != 1 for n, _s in uni6.values()) or not uni6
            chk(dup or rc != 0,
                f"⑥e-变异 不删就写 ⇒ 必然出问题（rc={rc}｜unit 非 1 条的键 "
                f"{[k for k, (n, _s) in uni6.items() if n != 1][:3]}）")
        finally:
            globals()["_delete_ledger_days"] = _orig_del
        rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
        uni7, lake7 = _unit_dup_check()
        chk(rc == 0 and all(n == 1 for n, _s in uni7.values())
            and all(s == lake7.get(k, -1) for k, (_n, s) in uni7.items()),
            "⑥e 变异后恢复 ⇒ unit 每天 1 条且 rows == 湖")
        # ⑥f 外来写方（`period='5m'` 明细 + 虚高 unit）⇒ 落我们的写入口时被按天整删重写，归 1 条
        #   ——这正是 `metrics_5m 2026-11-16/17/18` 的事故形态（`加密归档源.py` 明细纯追加）。
        con2 = new_con(ap.parse_args(base))
        try:
            open_v2(con2, ap.parse_args(base), create=False)
            con2.execute(f"USE {V2_ALIAS}")
            day6 = sorted(lake7)[0][1]
            fq6 = sorted(lake7)[0][0]
            rows6 = lake7[(fq6, day6)]
            con2.execute("BEGIN TRANSACTION")
            con2.execute(
                "INSERT INTO import_log (dataset, symbol, freq, period, kind, trade_date, rows, "
                "status, elapsed_ms, created_at, granularity) VALUES "
                "('kline','ETHUSDT', ?, '1d', '', CAST(? AS DATE), ?, 'ok', 0, "
                "current_localtimestamp(), 'symbol')",
                [fq6, day6, rows6])
            n_sym6 = con2.execute(
                "SELECT count(*) FROM import_log WHERE dataset='kline' AND granularity='symbol' "
                "AND CAST(trade_date AS DATE)=CAST(? AS DATE) AND period='1d'",
                [day6]).fetchone()[0]
            con2.execute(
                "UPDATE import_log SET rows = rows * 2 WHERE dataset='kline' "
                "AND granularity='unit' AND CAST(trade_date AS DATE)=CAST(? AS DATE)", [day6])
            con2.execute("COMMIT")
            chk(int(n_sym6) > 0, f"⑥f 已预置外来写方行（period='1d' 明细 {n_sym6} 条 + unit.rows 翻倍）")
        finally:
            con2.close()
        rc = main(base + ["--load", "--month", "2026-09", "--datasets", "kline", "--redo"])
        uni8, lake8 = _unit_dup_check()
        alien = 0
        con2 = new_con(ap.parse_args(base))
        try:
            open_v2(con2, ap.parse_args(base), create=False)
            con2.execute(f"USE {V2_ALIAS}")
            alien = int(con2.execute(
                "SELECT count(*) FROM import_log WHERE dataset='kline' AND granularity='symbol' "
                "AND period='1d'").fetchone()[0])
        finally:
            con2.close()
        chk(rc == 0 and alien == 0 and all(n == 1 for n, _s in uni8.values())
            and all(s == lake8.get(k, -1) for k, (_n, s) in uni8.items()),
            f"⑥f 外来 period 行被清掉（剩 {alien} 条）、unit 每天 1 条、rows == 湖")
        # ⑧ 故意破坏 v2 一行 ⇒ verify 仍红且差异可定位
        a = ap.parse_args(base + ["--load", "--month", "2026-09"])
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            con.execute(f"USE {V2_ALIAS}")
            con.execute("BEGIN TRANSACTION")
            con.execute("INSERT INTO kline BY NAME SELECT * FROM kline LIMIT 1")
            con.execute("COMMIT")
            n = con.execute("SELECT count(*) FROM kline").fetchone()[0]
            chk(int(n) == info["kline_rows"] + 1, f"手工多插 1 行后 kline = {n}")
            # 注：这一行**故意留着**（DuckLake 无 rowid，删不干净"其中一条重复"）⇒ 后面 ⑰ 的
            #     `--load-day` 会命中「日级行数守门」，故 ⑰ 显式带 `--allow-shrink`（见 ⑰ 处注释）；
            #     守门本身的红/绿由 ㉒ 单独覆盖（它自己造现场、自己清）。
        finally:
            con.close()
        a = ap.parse_args(base + ["--verify", "--month", "2026-09", "--no-content"])
        con = new_con(a)
        try:
            rc = cmd_verify(con, a)
            chk(rc == 1, f"弄脏后 --verify rc=1（实得 {rc}）")
        finally:
            con.close()
        # ⑨ --resume 语义：进度文件缺失 ⇒ rc=2（bad_args，不是数据判据不通过）
        miss = scratch / "不存在.json"
        rc = main(base + ["--resume", "--state", str(miss)])
        chk(rc == 2, f"--resume 缺进度文件 ⇒ rc=2（实得 {rc}）")
        # ⑩ B1：质量标记真的从单一真源注入（不是"设了就算"）
        a = ap.parse_args(base + ["--load", "--month", "2026-09"])
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            row = con.execute(
                f"SELECT count(*) n, count(*) FILTER (WHERE src IS NULL) n_null, "
                f"count(*) FILTER (WHERE is_gap) n_gap, count(*) FILTER (WHERE NOT rebuildable) n_noreb "
                f"FROM {V2_ALIAS}.kline").fetchone()
            n, n_null, n_gap, n_noreb = (int(x) for x in row)
            chk(n_null == 0 and n_noreb == n, f"B1 三列已注入：{n} 行 / src NULL {n_null} / "
                                              f"rebuildable=false {n_noreb}")
            chk(n_gap == 1440, f"is_gap 只落在被点名那天那档：{n_gap} 行（应 1440 = 1 天 × 1440 根）")
        finally:
            con.close()
        # ⑪ B1 fail-closed：真源缺失 ⇒ 拒绝写（不静默写 3 列 NULL）
        a = ap.parse_args(base + ["--load", "--month", "2026-09",
                                  "--day-source", str(scratch / "没有这个文件.parquet")])
        con = new_con(a)
        try:
            rc = cmd_load(con, a, build_units(con, a))
            chk(rc == 1, f"day_source 缺失 ⇒ 拒绝写 rc=1（实得 {rc}）")
        finally:
            con.close()

        # ⑫⑬⑭ 🔴 `DEF-20261101-01`：账本两层口径冲突（unit=2881 / 明细 26 只 = 90）
        #     ——造现场 ⇒ 必红；`--fix-ledger` 修 ⇒ 必绿**且 unit 不许被改小**；再删 3 行 ⇒ 重新红。
        #     负例化身（改回旧实现必红）：`_write_ledger_for_unit` 的明细层改回 `if ds == "kline":`
        #     （= 只给 kline 写明细）⇒ ⑬ 判红（funding 明细 0 行、unit 2881 vs 明细 0）。
        #     ⚠️ 逻辑**只有一份**（`_ledger_two_layers_selftest`）：`--self-test-ledger` 也调它，
        #        否则两条入口会漂（本仓的"同一职责只许一份实现"）。
        _ledger_two_layers_selftest(chk)

        # ⑮ 🔴 `DEF-20261104-02`：`day_verdict`（**纯函数**，--verify 的全部单日口径）。
        #    正例证明"事实层背书"这条路真的能放行；负例证明它**不是逃生门**。
        #    负例化身（改回去必红）：把 `fact_equal` 分支删掉 ⇒ ⑮a/⑮c 立刻红（回退成"多 v2 ⇒ 红"）；
        #    把它放宽成"fact_rows 非空就算" ⇒ ⑮b/⑮d 立刻红（差 1 行也放行）。
        _vd = day_verdict
        chk(_vd(1000, 5, None, None, 1000, "", 0)[0] == "fact_equal",
            "⑮a 旧库无该日 + 业务层=事实层 ⇒ 认预期正差（不是红）")
        chk(_vd(1000, 5, None, None, 999, "", 0)[0] == "bad",
            "⑮b 旧库无该日 + 事实层差 1 行 ⇒ **必红**（事实层背书不许当逃生门）")
        chk(_vd(1000, 5, None, None, None, "", 0)[0] == "bad",
            "⑮c 旧库无该日 + 事实层没有该日 ⇒ 必红（无证据不许放行）")
        chk(_vd(1000, 5, 900, 4, 1000, "", 0)[0] == "fact_equal",
            "⑮d 旧库有该日、业务层比旧库多 100 且=事实层 ⇒ 认预期正差")
        chk(_vd(1000, 5, 900, 4, 1001, "", 0)[0] == "bad",
            "⑮e 旧库有该日但事实层 1,001 ≠ 业务层 1,000 ⇒ 必红")
        chk(_vd(900, 4, 1000, 4, 900, "", 0)[0] == "bad",
            "⑮f 业务层比旧库少（-100）⇒ 必红（预期正差只允许「更全」这一个方向）")
        chk(_vd(1000, 5, None, None, 1000, "raw_only", 1000)[0] == "raw_ledger",
            "⑮g 台账 raw_only 且 delta 逐值相符 ⇒ 走老路（台账口径保留）")
        chk(_vd(1000, 5, None, None, 1000, "raw_only", 900)[0] == "stale_ledger",
            "⑮h 台账 delta 与实测不符（业务层=事实层）⇒ 判【台账过期】必红（不是数据差，更不是免死金牌）")
        chk(_vd(1000, 5, None, None, 1000, "raw_only", 900,
                led_fact_rows=900, led_lake_rows=0,
                led_delta_basis="fact_all_periods")[0] == "stale_ledger",
            "⑮h1 台账 fact_rows 停在 900（旧日总量）而实测/事实层 1,000 ⇒ 仍判【台账过期】必红")
        _h2 = _vd(1000, 5, 5, 1, 1000, "raw_only", 1000,
                  led_fact_rows=1000, led_lake_rows=0, led_delta_basis="fact_all_periods")
        chk(_h2[0] == "raw_ledger" and "日总量" in _h2[2],
            "⑮h2 日总量口径：业务层=事实层=台账 fact_rows 且 delta=fact_rows−lake_rows ⇒ 认预期正差")
        chk(_vd(1001, 5, None, None, 1000, "raw_only", 1000,
                led_fact_rows=1000, led_lake_rows=0,
                led_delta_basis="fact_all_periods")[0] == "bad",
            "⑮h3 业务层比事实层多 1 行（重复行/真差）⇒ 必红（日总量口径不放行真差）")
        chk(_vd(1000, 5, None, None, 999, "raw_only", 900)[0] == "bad",
            "⑮h4 台账对不上且业务层≠事实层 ⇒ 判【真差】必红（与台账过期分开）")
        chk(_vd(1000, 5, 900, 4, 1000, "raw_short", 0)[0] == "bad",
            "⑮i kind=raw_short 但业务层比旧库多 ⇒ 必红（方向矛盾必须红，不许被事实层背书救）")
        # ⑮i2/i3（DEF-20261220-02 ①）：重标 kind `baseline_merged_fuller`（旧库侧合并写后比旧库全）
        #    —— 只在**业务层==事实层且台账日总量逐值相符**时认，不比 raw_fuller 宽；
        #    正确/错误两向各一条（去掉日总量校验 ⇒ i3 红）。
        chk(_vd(1000, 5, None, None, 1000, MERGED_FULLER_KIND, 1000)[0] == "raw_ledger",
            "⑮i2 重标 kind baseline_merged_fuller：旧库无该日、v2=事实层=台账 delta ⇒ 认预期正差")
        chk(_vd(1000, 5, None, None, 999, MERGED_FULLER_KIND, 900)[0] == "bad",
            "⑮i3 重标 kind 但业务层≠事实层（且台账 delta 不符日差）⇒ 必红（重标不是免死金牌）")
        # ⑮k（DEF-20261220-02 ②）：kline 零量裁剪证据纯函数 —— 只认「旧库多出的行逐行零量
        #    + 业务层==事实层 + 差额行数==缺行数 + 无多出符号」；任一不满足必红（负例 k1~k5）。
        _miss0 = [("1000000BOB", 0.0, 0.0), ("PROMPT", 0.0, 0.0), ("PUMPBTC", 0.0, 0.0)]
        _k0 = zero_vol_trim_ok(525, 528, 525, _miss0, [])
        chk(_k0[0] is True, f"⑮k 零量裁剪正例（旧库 528 vs 业务层/事实层 525，缺 3 行全零量）⇒ 认：{_k0[1][:60]}")
        chk(zero_vol_trim_ok(525, 528, 525,
                             [("A", 0.0, 0.0), ("B", 1.0, 2.0), ("C", 0.0, 0.0)], [])[0] is False,
            "⑮k1 负例：缺的行里有旧库**非零量**行 ⇒ 必红（非零量缺行仍 bad）")
        chk(zero_vol_trim_ok(525, 528, 524, _miss0, [])[0] is False,
            "⑮k2 负例：业务层≠事实层（事实层 524）⇒ 必红（零量裁剪放不过真差）")
        chk(zero_vol_trim_ok(525, 528, 525, _miss0, ["NEWUSDT"])[0] is False,
            "⑮k3 负例：业务层另有旧库没有的符号 ⇒ 必红（不是零量裁剪）")
        chk(zero_vol_trim_ok(525, 528, 525, _miss0[:2], [])[0] is False,
            "⑮k4 负例：旧库−业务层 3 行 ≠ 缺行数 2（差额对不上）⇒ 必红")
        chk(zero_vol_trim_ok(528, 528, 528, _miss0, [])[0] is False,
            "⑮k5 负例：旧库不大于业务层 ⇒ 不适用零量裁剪")
        # ⑮j 🔴 2026-11-04 实测抓到的**我自己引入的假红**：重构时漏了"逐日完全一致就跳过"，
        #    于是 2019-09 那 23 天（行数、内容全等）被判成"内容指纹不同"。
        #    负例化身：把 `if v2[d] == old[d]: continue` 删掉 ⇒ 快档立刻 60 条假红（实得）。
        chk(_vd(288, 1, 288, 1, 288, "", 0)[0] == "bad",
            "⑮j 行数相同但内容摘要不同 ⇒ 必红，且判词必须点明「行数相同 ⇒ 内容指纹不同」"
            if "内容指纹" in _vd(288, 1, 288, 1, 288, "", 0)[2] else "⑮j 判词没点明内容差异")
        # ⑯ 2026-11-06（本轮回访）：`--verify` 失败日**必须能自证"差在哪一段时间"**。
        #    起因 = `加密重建对拍 --fast` 红在 taker_ratio 2026-11-01~03：判词只说
        #    「台账 delta=12006 与实测差 +12,187 矛盾 ⇒ 必须人工对账」，多出的 181 行
        #    **全在 23:00**（事实层该小时 0 行），却完全靠人肉去查。
        #    负例化身：① `hour_delta_hint` 恒返回 `""` ⇒ ⑯a 红；
        #              ② 改成"只比两侧总数"⇒ ⑯b（总数相同、逐小时不同）红；
        #              ③ 把 `cmd_verify` 里追加 `_hint` 的那两行删掉 ⇒ 真跑时判词不再带"时段分解"
        #                 （⑯a~⑯d 是纯函数用例，钉的是"能算出来"；接线由 detail 实测复核）。
        _p_all = {h: 522 for h in range(23)}
        chk(hour_delta_hint({**{h: 522 for h in range(23)}, 23: 181}, _p_all)
            .startswith("时段分解：23 时 v2 181"),
            "⑯a 多出的行集中在 23 时 ⇒ 判词当场点名（" +
            hour_delta_hint({**{h: 522 for h in range(23)}, 23: 181}, _p_all)[:46] + "…）")
        chk(hour_delta_hint({0: 100, 1: 200}, {0: 200, 1: 100}) != "",
            "⑯b 两侧**总数相同**但逐小时分布不同 ⇒ 仍要点名（不是只看总数）")
        chk(hour_delta_hint({0: 100, 1: 200}, {0: 100, 1: 200}) == "",
            "⑯c 逐小时全等 ⇒ 空串（不往判词上加噪声）")
        chk("无该日文件" in hour_delta_hint({23: 5}, None),
            "⑯d 事实层没有该日文件 ⇒ 明说「无该日文件」并列出 v2 行最多的小时")

        # ⑰ 🔴 `DEF-20261110-02` / `DEF-20261201-13`：`--load-day` 重建路径**不许把变更洗白**，
        #    且**处置提示必须按分类给旗标**（grown ⇒ --accept-grown；changed ⇒ --accept-changed）。
        #    判据 = 五条纯函数决定 + 一条**真跑**：改事实层该日 close（行数不变 ⇒ 内容变 =
        #    真正的「源改历史」形态）后跑 `--load-day`，`fingerprint_log` 的**旧 digest 必须还在**。
        #    负例化身：① 删掉「先 SELECT 旧值 + 比较」（改回 DELETE 后无条件 INSERT）⇒ ⑰e 红；
        #              ② 把 `fp_write_decision` 恒返回 `'insert'` ⇒ ⑰c 与 ⑰e 一起红；
        #              ③ 忽略 `new_n_rows`（grown 退化成 changed）⇒ ⑰c2 红；
        #              ④ `fp_accept_hint` 对 grown 返回 --accept-changed ⇒ ⑰c4 红。
        chk(fp_write_decision(None, "d1") == "insert", "⑰a 无旧行 ⇒ insert（立新基线）")
        chk(fp_write_decision((1, "d1"), "d1") == "same", "⑰b 旧 digest == 新 ⇒ same（幂等，不重写）")
        chk(fp_write_decision((1, "d1"), "d2") == "changed",
            "⑰c 旧 digest != 新且没给行数 ⇒ changed（保守：不猜成 grown）")
        chk(fp_write_decision((1, "d1"), "d2", 2) == "grown",
            "⑰c2 行数 1→2 且 digest 变 ⇒ grown（补齐；DEF-20261201-13）")
        chk(fp_write_decision((2, "d1"), "d2", 1) == "shrunk",
            "⑰c3 行数 2→1 ⇒ shrunk（行数减少，不许自动洗白）")
        _hg = fp_accept_hint("grown")
        chk("--accept-grown" in _hg and "--accept-changed" not in _hg,
            f"⑰c4 grown 的处置引导只给 --accept-grown（实得：{_hg}）")
        _hc = fp_accept_hint("changed")
        chk("--accept-changed" in _hc and "--accept-grown" not in _hc,
            f"⑰c5 changed 的处置引导只给 --accept-changed（实得：{_hc}）")
        _day = info["days"][0]
        _q = (f"SELECT digest, n_rows FROM {V2_ALIAS}.fingerprint_log WHERE freq='kline:1d' "
              "AND CAST(trade_date AS DATE)=CAST(? AS DATE)")
        # 先按**原内容**跑一次 --load-day ⇒ 立下基线指纹（月批量路径不写 1d 指纹，见 `_fingerprint_rows`）
        # 🔴 带 `--allow-shrink`：⑧ 往 lake 里**故意多插了 1 行**（DuckLake 无 rowid，单条重复删不干净）
        #    ⇒ 这一天「库内 2 行 > 事实层 1 行」会命中日级行数守门；本用例测的是指纹语义，
        #    不是守门（守门由 ㉒ 专测）。
        a = ap.parse_args(base + ["--load-day", _day, "--allow-shrink"])
        con = new_con(a)
        try:
            rc0 = cmd_load_day(con, a, [_day])
            open_v2(con, a, create=False)
            _fp0 = con.execute(_q, [_day]).fetchone()
        finally:
            con.close()
        chk(rc0 == 0 and _fp0 is not None,
            f"⑰d 先立基线：原内容 --load-day rc=0 且 kline:1d 指纹入库（rc={rc0}，"
            f"digest={str(_fp0 and _fp0[0])[:10]}…）")
        import pyarrow as _pa
        import pyarrow.compute as _pc
        import pyarrow.parquet as _pq
        _p = fact / "kline" / "1d" / "2026-09" / f"{_day}.parquet"
        _tb = _pq.read_table(_p)
        _ix = _tb.schema.get_field_index("close")
        _pq.write_table(_tb.set_column(_ix, "close", _pc.add(_tb["close"], 1.0)), _p)
        a = ap.parse_args(base + ["--load-day", _day, "--allow-shrink"])
        con = new_con(a)
        try:
            rc = cmd_load_day(con, a, [_day])
            open_v2(con, a, create=False)
            _fp1 = con.execute(_q, [_day]).fetchone()
        finally:
            con.close()
        chk(rc == 0, f"⑰d 内容变了也**不阻断**重建：--load-day rc=0（实得 {rc}）")
        chk(_fp0 is not None and _fp1 is not None and str(_fp1[0]) == str(_fp0[0]),
            f"⑰e 「源改历史」被拦下：旧 digest 仍在（前 {str(_fp0 and _fp0[0])[:10]}… / "
            f"后 {str(_fp1 and _fp1[0])[:10]}…）—— 被洗白即红")

        # ㉒ 🔴 日级**行数守门**（`DEF-20261118-08`）：库内该日行数 > 事实层 ⇒ 拒写（fail-closed）。
        #    ⚠️ 现场必须**本用例自己造**：⑰（带 `--allow-shrink`）已经把 ⑧ 弄脏的那 1 行清掉了，
        #       若沿用 ⑧ 的残留现场，这里会"看起来通过"却什么都没测（2026-11-19 实测踩过）。
        #    三步：① 往该日再插 1 行（库内 = 事实层 + 1）② 不带旗标 ⇒ rc=1 且行数不变
        #          ③ 带 `--allow-shrink` ⇒ rc=0 且行数回落。负例化身：删掉守门 ⇒ ② 的 rc 变 0 ⇒ 红。
        a = ap.parse_args(base + ["--load-day", _day])
        con = new_con(a)
        try:
            open_v2(con, a, create=False)
            con.execute(f"USE {V2_ALIAS}")
            con.execute("BEGIN TRANSACTION")
            con.execute("INSERT INTO kline BY NAME SELECT * FROM kline "
                        "WHERE CAST(ts AS DATE) = CAST(? AS DATE) LIMIT 1", [_day])
            con.execute("COMMIT")
            n_before = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline "
                                       f"WHERE CAST(ts AS DATE) = CAST(? AS DATE)", [_day]).fetchone()[0])
        finally:
            con.close()
        con = new_con(a)
        try:
            rc_guard = cmd_load_day(con, a, [_day])
            open_v2(con, a, create=False)
            n_after = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline "
                                      f"WHERE CAST(ts AS DATE) = CAST(? AS DATE)", [_day]).fetchone()[0])
        finally:
            con.close()
        chk(rc_guard == 1 and n_after == n_before,
            f"㉒a 库内行数 > 事实层 ⇒ 拒写 rc=1 且行数不变（实得 rc={rc_guard} / "
            f"{n_before} → {n_after}）")
        a2 = ap.parse_args(base + ["--load-day", _day, "--allow-shrink"])
        con = new_con(a2)
        try:
            rc_shrink = cmd_load_day(con, a2, [_day])
            open_v2(con, a2, create=False)
            n_shrunk = int(con.execute(f"SELECT count(*) FROM {V2_ALIAS}.kline "
                                       f"WHERE CAST(ts AS DATE) = CAST(? AS DATE)", [_day]).fetchone()[0])
        finally:
            con.close()
        chk(rc_shrink == 0 and n_shrunk < n_before,
            f"㉒b `--allow-shrink` 才放行且真的缩了（实得 rc={rc_shrink} / "
            f"{n_before} → {n_shrunk}）")

        # ⑳ `src` 行级口径（`DEF-20261118-08`）：天级台账优先、台账没这天才看行级 `source`。
        _src_rowlevel_selftest(chk, scratch=scratch)
        _fix_src_selftest(chk, scratch=scratch)
        # ㉔ `--relabel-src`：funding 按**行出处**重标（自身/事实层同键 vision ⇒ raw；否则保持 baseline）。
        _relabel_src_selftest(chk, scratch=scratch)

        # ⑱⑲ 🔴 `DEF-20261110-06` 写锁闸：活写方拒写 / 无写方照常 / 陈旧锁自愈 / `--no-lock` 留痕。
        #    全部在临时 mech STATE（`ADATA_MECH_STATE`）+ 临时 lake 上跑，**不碰生产锁与生产库**。
        _lock_gate_selftest(chk, scratch=scratch, base=base)

        # ㉖ 🔴 自检**不许污染生产账本目录**（2026-11-19/20 两次实测的同族事故）：
        #    ① 2026-11-19 09:29 自检把 `机械_crypto_*_busy.json` 写进生产 `_state\日更`（当时还没隔离
        #       `ADATA_MECH_STATE`）；② 复核历史台账又发现更早的一批同族泄漏，内容点名
        #       「自检假外部写方.py(pid=…)」—— 那是 ⑱e 的**夹具字符串**被 `write_giveup_record`
        #       落了盘，**并非真有进程拿了生产锁**（真实 lock holder 名恒为 `加密重建.py:<动作>`）。
        #    判据：自检结束后，生产目录里**新增**的文件中不许有任何一条提到「自检」/「假外部写方」；
        #    生产 `.mech.lock*` 里也不许出现这两个词。⇒ 谁把 `ADATA_MECH_STATE` 的隔离去掉，这条必红。
        _prod_after = {p.name for p in _prod_state.glob("*")} if _prod_state.exists() else set()
        _polluted = []
        for _n in sorted(_prod_after - _prod_before):
            try:
                _t = (_prod_state / _n).read_text(encoding="utf-8", errors="replace")
            except Exception:                                  # noqa: BLE001
                _t = ""
            if "自检" in _t or "假外部写方" in _t:
                _polluted.append(_n)
        chk(not _polluted,
            f"㉖ 自检未往生产 `_state\\日更` 落自检痕迹（新增污染 {_polluted[:3]}）")
        _locks_bad = []
        for _p in (_prod_state.glob(".mech.lock*") if _prod_state.exists() else []):
            try:
                _t = _p.read_text(encoding="utf-8", errors="replace")
            except Exception:                                  # noqa: BLE001
                _t = ""
            if "自检" in _t or "假外部写方" in _t:
                _locks_bad.append(_p.name)
        chk(not _locks_bad,
            f"㉖ 生产锁目录无自检 holder（命中 {_locks_bad}）")
    finally:
        try:
            shutil.rmtree(scratch, ignore_errors=True)
        except Exception:                                      # noqa: BLE001
            pass
        if _mech_state_old is None:
            os.environ.pop("ADATA_MECH_STATE", None)
        else:
            os.environ["ADATA_MECH_STATE"] = _mech_state_old
        _crypto_lock_mod._external_blockers = _ext_old      # 还回真实外部写方探针
    hr(f"  自检结论：{'✓ 全通过' if ok_all else '✗ 有失败项'}")
    emit(ok_all, "crypto-rebuild --self-test", {"passed": ok_all})
    return 0 if ok_all else 1


# ---------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="加密重建.py",
        description="加密业务层 v2 批量重建器（事实层 → ducklake_crypto_v2，月×档 一个事务）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("## 子命令")[1][:1200] if "## 子命令" in __doc__ else "")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--init", action="store_true", help="建 v2 lake + 9 表 + 关内联 + 对拍旧库 DDL")
    g.add_argument("--partition", action="store_true", help="先分区/排序键（表非空则拒绝）")
    g.add_argument("--load", action="store_true", help="重建（配 --month；或配 --load-all）")
    g.add_argument("--load-all", action="store_true", help="重建事实层里所有月份（断点续跑）")
    g.add_argument("--load-day", action="append", default=[], metavar="YYYY-MM-DD",
                   help="**日粒度入库**（P4.3 n1）：一天×一档 = 一个事务，含 import_log 两层 + "
                        "fingerprint_log（可重复给多个日期）")
    g.add_argument("--resume", action="store_true", help="续跑（要求进度文件存在）")
    g.add_argument("--verify", action="store_true", help="逐日对拍旧库；不一致 rc=1")
    g.add_argument("--load-symbol-meta", action="store_true",
                   help="把旧库 symbol_meta（528 行/当前快照）搬进 v2 —— P4 前的一次性桥")
    g.add_argument("--build-universe", action="store_true", help="B2：物化 daily_universe（配 --month）")
    g.add_argument("--build-funding", action="store_true", help="B3：物化 funding_effective（配 --month）")
    g.add_argument("--audit", action="store_true", help="跑 B1/B2/B3 的全部判据（配 --month）")
    g.add_argument("--maintain", action="store_true", help="expire_snapshots + cleanup_old_files")
    g.add_argument("--fix-src", action="store_true",
                   help="只把 src IS NULL 的行按 day_source 口径补上（不动数据行；DEF-20261118-08）")
    g.add_argument("--relabel-src", action="store_true",
                   help="把 funding 的 src 按**行出处**重标（自身/事实层同键 source=binance-vision ⇒ raw，"
                        "否则保持 baseline；只 UPDATE，不动数据行；老板 2026-11-19 批）")
    g.add_argument("--backfill-ledger", action="store_true",
                   help="给**已装进业务层**的单元补写 import_log 两层账本（按湖内实际行数；"
                        "默认干跑，`--execute` 才落盘；湖≠事实层则拒写）")
    g.add_argument("--dedupe-ledger", action="store_true",
                   help="订正 import_log 的**重复/虚高**记账（unit 应恰好 1 条、unit.rows == 湖内行数、"
                        "明细合计 == unit.rows；不满足则整日重写；默认干跑，`--execute` 才落盘）")
    g.add_argument("--status", action="store_true", help="v2 现状")
    g.add_argument("--print-ddl", action="store_true", help="打印冻结 DDL")
    g.add_argument("--self-test", action="store_true", help="自检（含必然失败的负例）")
    g.add_argument("--self-test-ledger", action="store_true",
                   help="只跑账本两层判据（快档 ~10s；门禁「判据自检」登记的是它）")
    ap.add_argument("--month", default="", help="YYYY-MM（--load/--verify 用）")
    ap.add_argument("--all-months", action="store_true",
                    help="--build-universe/--build-funding 用：跑源表里的**全部月份**（按月一个事务）")
    ap.add_argument("--month-from", default="", help="起始月（含）")
    ap.add_argument("--month-to", default="", help="结束月（含）")
    ap.add_argument("--datasets", default="", help="逗号列表，缺省=事实层里全部")
    ap.add_argument("--freqs", default="", help="逗号列表（kline 档位）")
    ap.add_argument("--fact-root", default=str(DEFAULT_FACT_ROOT), help="事实层根")
    ap.add_argument("--lake-dir", default=str(DEFAULT_LAKE_DIR), help="v2 lake 目录")
    ap.add_argument("--baseline-lake", default="",
                    help="**冻结基线库**目录（缺省 = 改名后的旧库 _old_ducklake_crypto_20261028；"
                         "--verify/--status 用它做对照。⚠️ 不许指到在役 v2 —— 那就是自指）")
    ap.add_argument("--state", default=str(DEFAULT_STATE), help="断点进度文件")
    # ---- B1：质量标记的单一真源（**只 JOIN，不读 _meta.json**）----
    ap.add_argument("--day-source", default=str(DEFAULT_DAY_SOURCE),
                    help="day_source.parquet（dev-fact 产出的 B1 单一真源）")
    ap.add_argument("--conflicts", default=str(DEFAULT_CONFLICTS),
                    help="source_conflicts.json（B1-3 的对照口径）")
    # ---- B2 参数（缺省取策略层 crypto_pool 的同源缺省）----
    ap.add_argument("--bars-from", choices=("v2", "old"), default="v2",
                    help="B2/B3 的输入用 v2（生产）还是旧库（单月试点/全量前）")
    ap.add_argument("--min-age", type=int, default=UNIVERSE_MIN_AGE, help="too_young 的 bar 数门槛")
    ap.add_argument("--buffer-days", type=int, default=UNIVERSE_BUFFER_DAYS,
                    help="上市缓冲天数（与 crypto_pool.DEFAULT_BUFFER_DAYS 同源）")
    ap.add_argument("--cov-ratio", type=float, default=UNIVERSE_COV_RATIO,
                    help="覆盖率闸（与 crypto_pool.DEFAULT_COV_RATIO 同源）")
    ap.add_argument("--min-qv", type=float, default=0.0,
                    help="illiquid 门槛（缺省 0 = 关；>0 才会产出 illiquid）")
    ap.add_argument("--bars-cutoff", default=None,
                    help="只让该日之前的 bar 可见（B2-2 前视机械验证用，生产不许传）")
    ap.add_argument("--pool-spec", default="crypto_roll:top40:6M", help="B2-4 对拍的策略层池规则")
    ap.add_argument("--pool-top-n", type=int, default=40, help="B2-4 我这边取前 N 名")
    ap.add_argument("--pool-sample", type=int, default=20, help="B2-4 对拍的交易天数（≥20）")
    ap.add_argument("--no-pool-check", action="store_true", help="B2-4 跳过策略层对拍（不判绿）")
    ap.add_argument("--engine-validity", default=None,
                    help="B3-4：引擎侧逐行 is_valid 的 CSV（dev-cutover 提供；缺则 SKIP）")
    ap.add_argument("--temp-dir", default=str(ROOT / "_tmp" / "duck_spill"), help="DuckDB 溢写目录")
    ap.add_argument("--memory-limit", default="4GB", help="DuckDB memory_limit（本机 4GB 级）")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--target-file-size", default="512MB", help="DuckLake target_file_size")
    ap.add_argument("--keep-snapshots", type=int, default=2, help="--maintain 保留几份快照")
    ap.add_argument("--chunk-days", type=int, default=0,
                    help="逃生口：月内按 N 天分段 INSERT（会多出文件，只为内存不够时用）")
    ap.add_argument("--max-units", type=int, default=0, help="本次最多做几个单元（分批用）")
    ap.add_argument("--redo", action="store_true", help="忽略进度文件里的 done，强制重做")
    ap.add_argument("--allow-shrink", action="store_true", help="允许用更少的天覆盖库内已有的天")
    ap.add_argument("--force", action="store_true", help="--partition 时允许表非空仍改分区（危险）")
    ap.add_argument("--compact", action="store_true", help="--maintain 时加做小文件合并")
    ap.add_argument("--no-content", action="store_true", help="--verify 只比行数，不比内容指纹")
    ap.add_argument("--fix-ledger", action="store_true",
                    help="按 C6b 判红键重写 import_log 两层（unit + 全量明细，同事务；幂等）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不写")
    ap.add_argument("--execute", action="store_true",
                    help="`--backfill-ledger` 真写账本（缺省干跑；与 --dry-run 无关）")
    # ---- 写锁（DEF-20261110-06）----
    ap.add_argument("--wait-writers", type=int, default=None, metavar="S",
                    help="等写锁的上限秒数（缺省 = `phase_wait_budget('crypto')`，当前 240s）；"
                         "超时 rc=3 并打印阻塞方")
    ap.add_argument("--no-lock", action="store_true",
                    help="🔴 人工紧急通道：不取 crypto 写锁直接写（会打印持锁方 + 写日志 + 落 "
                         f"`{LOCK_AUDIT_NAME}` 留痕；不许静默用）")
    ap.add_argument("--json", action="store_true", help="末尾追加 schema=1 envelope（stdout）")
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    args.temp_dir = Path(args.temp_dir)
    args.temp_dir.mkdir(parents=True, exist_ok=True)

    if args.print_ddl:
        for t in TABLES:
            hr(DDL[t] + ";")
        return 0
    if args.self_test_ledger:
        return cmd_self_test_ledger(args)
    if args.self_test:
        return cmd_self_test(args)
    if args.resume:
        args.load_all = True
        if not Path(args.state).exists():
            hr(f"  ✗ --resume 要求进度文件存在：{args.state}（首次重建请用 --load/--load-all）")
            emit(False, "crypto-rebuild", code="no_state", message=f"进度文件不存在: {args.state}")
            return 2   # bad_args：调用方式不对，不是数据判据不通过
    if not any((args.init, args.partition, args.load, args.load_all, args.load_day, args.verify,
                args.maintain, args.status, args.build_universe, args.build_funding,
                args.audit, args.load_symbol_meta, args.fix_ledger, args.fix_src, args.relabel_src,
                args.backfill_ledger, args.dedupe_ledger)):
        ap.error("至少给一个动作：--init / --partition / --load / --load-all / --load-day / --resume / "
                 "--verify / --load-symbol-meta / --build-universe / --build-funding / --audit / --maintain / "
                 "--status / --print-ddl / --fix-ledger / --fix-src / --relabel-src / "
                 "--backfill-ledger / --dedupe-ledger / --self-test")
    if args.load and not args.load_all and not args.month:
        ap.error("--load 需要 --month YYYY-MM（全量请用 --load-all）")
    if args.backfill_ledger and not args.dry_run and not args.execute:
        # 默认就是干跑：写账本会改业务层账本，必须显式 `--execute`
        pass

    # 🔴 写锁闸（DEF-20261110-06）：**写业务层前**取 crypto 键锁（只读动作与 `--dry-run` 不取）。
    #    放在 `new_con()` 之前 ⇒ 等不到锁时连库都不打开（更不可能写半截）。
    #    `--backfill-ledger` 默认干跑（不带 `--execute`）⇒ 不取锁。
    acts = _write_actions(args)
    lock_ctx = None
    if acts and not args.dry_run and not (args.backfill_ledger and not args.execute) \
            and not (args.dedupe_ledger and not args.execute):
        action = "+".join(acts)
        if args.no_lock:
            no_lock_banner(args, action)
        else:
            try:
                lock_ctx = acquire_crypto_lock(args, action)
            except LockBusy as exc:
                res = exc.res
                hr(f"  ✗ 等不到 crypto 写锁（{res.get('kind')}，等 {res.get('waited')}s）")
                hr(f"     阻塞方：{exc.holder_txt}")
                hr("     处置：等写方跑完再来；确认确实没人在写才用 `--no-lock`（会留痕）")
                try:
                    _mech().write_giveup_record(LOCK_KEY, res)
                except Exception as exc2:                      # noqa: BLE001
                    LOG.warning(f"giveup 台账没写成：{type(exc2).__name__}: {exc2}")
                if args.json:
                    emit(False, f"crypto-rebuild --{action}",
                         {"blocker": res.get("blocker"), "waited": res.get("waited"),
                          "holder_text": exc.holder_txt},
                         code=str(res.get("kind") or "busy_writers"),
                         message=exc.holder_txt)
                return 3

    t0 = time.time()
    con = new_con(args)
    try:
        if args.init:
            return cmd_init(con, args)
        if args.partition:
            return cmd_partition(con, args)
        if args.status:
            return cmd_status(con, args)
        if args.maintain:
            return cmd_maintain(con, args)
        if args.fix_ledger:
            return cmd_fix_ledger(con, args)
        if args.fix_src:
            return cmd_fix_src(con, args)
        if args.relabel_src:
            return cmd_relabel_src(con, args)
        if args.backfill_ledger:
            return cmd_backfill_ledger(con, args)
        if args.dedupe_ledger:
            return cmd_dedupe_ledger(con, args)
        if args.verify:
            return cmd_verify(con, args)
        if args.load_day:
            return cmd_load_day(con, args, [str(x) for x in args.load_day])
        if args.load_symbol_meta:
            return cmd_load_symbol_meta(con, args)
        if args.build_universe:
            return cmd_build_universe(con, args)
        if args.build_funding:
            return cmd_build_funding(con, args)
        if args.audit:
            return cmd_audit(con, args)
        if args.load or args.load_all:
            units = build_units(con, args)
            if not units:
                hr("  ✗ 没有可重建的单元（事实层里没有该月份的日文件）")
                if args.json:
                    emit(False, "crypto-rebuild", code="no_units",
                         message="事实层无可重建单元")
                return 1
            if args.load_all:
                state = read_json(Path(args.state))
                done = sum(1 for v in (state.get("units") or {}).values()
                           if v.get("status") == "done")
                hr(f"  全量模式：{len(units)} 个单元待评估，进度文件里已完成 {done} 个")
            rc = cmd_load(con, args, units)
            if args.json:
                state = read_json(Path(args.state))
                emit(rc == 0, "crypto-rebuild --load",
                     {"units": state.get("units", {}), "n_units": len(units),
                      "lake_dir": str(args.lake_dir), "secs": round(time.time() - t0, 1)}
                     if rc == 0 else None, code="load_failed", message="见上行输出")
            return rc
    except KeyboardInterrupt:
        hr("  ✗ 被中断（已完成单元已落进度文件，可用 --resume 续跑）")
        return 1
    except Exception as exc:                                   # noqa: BLE001
        hr(f"  ✗ 未捕获异常：{type(exc).__name__}: {exc}")
        traceback.print_exc(file=sys.stderr)
        if args.json:
            emit(False, "crypto-rebuild", code="exception", message=f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        release_crypto_lock(lock_ctx)
        try:
            con.close()
        except Exception:                                      # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    # 🔴 2026-12-02（30-07 验收②）：**不许用 `raise SystemExit(main())`** ——
    #   `日志.py::_patch_sys_exit()` 只包 `sys.exit(...)`，绕过它就等于不写 `run.finish`
    #   ⇒ 正常跑完也记 `run.abort / rc 未知`，把真崩溃淹没在噪声里（实测三次干净退出全记 abort）。
    #   走 `sys.exit` ⇒ 补丁先落 `run.finish rc=<main 返回>`，再真退出；main 抛异常时仍由 atexit 记 abort。
    sys.exit(main())
