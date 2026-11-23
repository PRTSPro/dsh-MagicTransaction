---
name: backup-cli
description: 'A-data 整仓快照备份与灾备手册(E:\A-data 仓 + D 盘 raw/fact → G:\A-data_snapshots)。用户说「备份/打个快照/灾备/容灾」「数据变了吗/有没有备份/上次备份是什么时候/备份落后了吗/自动备份怎么没跑」「自动备份/定时备份/hook/一改数据就备份」「恢复/恢复演练/灾难恢复/回滚到某时刻/快照能不能用/恢复后业务层怎么重建」「核验快照/verify 不过/快照坏了吗」「清理旧快照/prune/空间不够/空间水位/G 盘快照」「锚点/anchor/锚点变了」「硬链接去重/为什么实拷这么小」时用;或提到 md_tools backup、八个子命令 snapshot·list·prune·verify·restore·anchor·auto·hook、_snapshot.json、_COMPLETE、保留策略/硬链接边界时使用。日更十步(⑨ 步位置/怎么跑)走 data-cli;lake 数据语义与查询走 data-cli;回测/股票池/策略文件分别走 backtest-cli/pool-cli/strategy-dev。'
---

# 整仓快照备份手册(backup-cli)

> 实现正本 `scripts\md_tools\src\backup.rs`(约 2,200 行 + 内嵌测试);
> 方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`;
> 演练正本 `.agents/docs/history/legacy-docs\质检\恢复演练_20260927.md`;envelope/退出码契约 `.agents\docs\CLI接口规范.md`。
> **本文件 = 铁律 + 路由**;细节按 §4 读 `references\`。

## 0. 铁律(违反必判错或必翻车)

1. **判成败只看退出码 + `--json` 的 `ok`**。人读日志走 **stderr**;PowerShell 5.1(本机只有它)
   会把 stderr 报成 `NativeCommandError`/`rc=1` 的**假失败**——别据此判失败。
   退出码:0 成功 / 1 `rejected`(空间不足·快照不存在·verify 不过) / 2 `bad_args` / 3 `error`。
   **禁止 `| tail` 收尾**(吞退出码)。
2. **`--json` 的 envelope 一律走 stdout**:八个子命令成功时都在 stdout 给
   `{"schema":1,"ok":true,"command":…,"data":{…}}`(`snapshot|list|prune|verify|restore` → `"backup"`,
   `anchor|auto|hook` → 各自子命令名);失败时 stdout 给 `{"ok":false,"error":{code,message}}` + stderr 一行 `ERROR: …`。
   `auto` 真打快照时**转调 `snapshot`**:给的是**清单本体、没有 `action` 字段**(看 `data.stamp`);逐字段口径 → `references\命令手册.md` §0.3/§0.4。
3. **档位有三个,别背成两个(2026-10-30 按 `backup.rs` 核对)**:`light`(默认)/`full`/**`raw`**。
   **light 与 full 内容集相同**(`BIG_DBS` 现为空);🔴 **业务层 9 个 `ducklake*` 不进任何档**(2026-10-17 老板令);
   light/full 也**不含 `工作区`**(2026-10-18;`工作区/缺陷单` 例外照进)。
   **`raw` 档只含原始层两个大域** `data/raw/{ashare_minute,crypto}`(2026-10-15 老板批 a):计划任务
   「A-data backup raw」每周日 05:30 跑、只保最新 **2** 份;主档**跳过**这两域,其余 raw 域随主档。
   🆕 **D 盘两层走 `data/` 命名空间**:快照里 `data/raw/*`、`data/fact/*` 与 `repo/*` 并列,恢复按 `--to-data`
   (缺省 `D:/A-data`)分派 —— 别以为「全在 `repo/` 里」。**`EXCLUDE_PREFIXES`(任何档都不进)≠ `BIG_DBS`(只豁免 light)**,
   现行 19 条清单与逐条理由 → `.agents\docs\备份体系.md` §3。
   🆕 **`logs` 2026-10-17 重新进档**:只纳**已封口段** + `_seal/*.json` + `.ops_*`;在写 `.tmp` 与迁移前旧文件跳过(计 `skipped_inflight`),安全性靠**不可变性**(门禁 L10)。
4. **DuckLake 对快照极友好**:lake 的 `data\*.parquet` 是 append-only、写后不改 → 内容未变即
   **硬链接复用**(2026-09-29 实测那次:首份实拷 32.60 GB/308s、紧接着下一份只实拷 5.2 MB/5.5s;
   反之 `catalog.db*`/`*.duckdb`/`*.wal`/`*.local`/`_state` 下 json·log·txt·csv/`.git` 里 <1 MiB
   小文件都是**就地改写** → 永不硬链接(共享 inode 会让旧快照跟着变),一律实拷。
5. **🔴 恢复 ≠ 纯回拷(2026-10-17 起)**:快照里**没有业务层** ⇒ 回拷后必须**重建业务层**
   (`%PY% scripts\v2\质检\业务层重建.py`,门禁「业务层重建」域);`ann` 7.52% / `crypto` 19.79% 的历史
   **物理不可再生**(原始层 10-13 才上线)——这两条必须写进任何恢复结论,别承诺「回拷即用」。
   **lake catalog 硬绑定原始绝对路径**(只对**含 lake 的旧快照**或**重建出来的库**有意义):恢复到原路径才免改写直接挂;异路径直接挂载被拒,加
   `OVERRIDE_DATA_PATH true` 能挂上但是**假象**(删掉副本 `data\` 仍查得出结果 = 读的是源路径)⇒ 须 `--rewrite-catalog`。
   `backup restore <stamp> [--to DIR] [--to-data DIR] [--yes] [--verify] [--rewrite-catalog] [--dry-run]`:
   只增不删、覆盖在役仓库须 `--yes`、`--rewrite-catalog` 只改**副本** catalog(源快照不动)。**先 `--dry-run` 看计划**。
6. **`anchor` 只反映"数据层变化"**,五个维度(2026-10-30 `backup anchor --json` 实测键):
   **`data`**(D 盘 `raw`+`fact` 两层,2026-10-17 新增 —— 迁 D 盘后不显式列根就整层漏出锚点) ·
   **`lakes`**(**10 个键**:在役 9 个 + `bt` 恒 `-1/-1`) · **`parquet_v2`**(**历史字段名**,值 = raw+fact 合计,
   改名会让所有历史快照被判「变了」) · `fact_1min`(最新月细节) · `meta`(元数据目录)。
   **不含代码/文档/工作区** → 纯改代码文档**不会**触发 `auto` 打快照(要保就手动 `snapshot`)。
7. **触发 = 写方挂钩为主 + 计划任务兜底;日更第 ⑨ 步**(⑧ 财务四步之后),紧随 **⑨b `lake-maintain`**。
   **`hook` 与写方挂钩都只是「触发」,判定全在 `auto`;两者都不替代 ⑨ 步**(写方挂钩 = `build-biz`/`build-ind`/
   `strategy pool` 写命令 + `scripts\v2\落地\` 16 个脚本 23 处 `notify_backup()`;`ADATA_NO_AUTO_BACKUP=1` 可临时禁用)。
   **🔴 2026-10-20 老板令:一天一份 = 1440 分钟(RPO 24h)** —— 三处同源全部 1440;计划任务那条命令仍写 480 但**改它要管理员权限** ⇒ `cmd_auto` 加**策略下限** `backup_daily_floor()`=1440(`..._FLOOR=0` 可关);**立刻打一份用 `backup snapshot`**(不走节流)。事故/判据阈值 → `references\锚点与自动备份.md` §节奏。**🔴 2026-10-23(DEF-20261020-01):互斥改成「判活不判时间」+ 背压** —— 锁被**还活着**的写者持有 ⇒ `skip/reason=locked`(**绝不抢锁**;旧实现只看锁 mtime>1800 s ⇒ 活着的持有者被抢锁 ⇒ **并发快照**:2026-10-20 同时 4 个 `backup auto` / 4 份 `_COMPLETE=False`);`dest` 下已有写者活着的 `_COMPLETE=False` ⇒ `skip/reason=in_progress`(连 `backup snapshot` 手工/周任务这条**不持 auto 锁**的路径也挡得住);写者已退出 ⇒ 宽限 120 s 回收、`_INCOMPLETE` 标记超 6 h 才允许起新一轮。细节/实测 → `references\锚点与自动备份.md` §互斥与背压。
   **删除(prune)与快照解耦**:`auto`/⑨ 步一律 `--no-prune`(删一份 **110,487 条目**要 **18~33 分钟**,且 `.auto.lock`
   全程被持 ⇒ 会把快照堵住)⇒ 删除只走**周末夜间的一次性窗口**(老板 2026-10-16 令);**载体/时点/参数/判据/产能账 → `references\命令手册.md`「删除窗口」节**。
8. **空间守卫**:落盘前算实拷字节,`G 余量 < 需实拷 + 水位(默认 150 GB)` → 先按桶删最老,
   仍不够则 **rejected(rc=1)**,**不会写出半成品**。别在快照目录里手改文件(快照间共享 inode)。
   ⚠️ 这条守卫在持 `.auto.lock` 时也会删 ⇒ **别让它成为第一道删除**(那会退化成 §0.7 的事故链)。
9. **判据 = 门禁「备份域」`%PY% scripts\v2\质检\备份体检.py`**(B1~B8 + B10~B12 —— **B12 = 堆积**：`_COMPLETE=False` 份数 >1 / **长命(≥120 s)**写快照进程 >1 / 单份残骸(写者已退出且标记 >6 h) ⇒ 红;`--self-test` **61 例**)。
   🔴 **「任务在挂」≠「任务成功」**:`schtasks` 的 `Status: Ready` + `Scheduled Task State: Enabled`
   与 `Last Result: 1` 可以同时成立(2026-10-16 实测该任务天天 rc=1 而无人知);
   `Last Result` 里 **267008/267011 不是失败**(READY / 还没跑过),见 WinError.h 常量表。

## 1. 命令面(逐参数 / envelope 字段 / 失败处置 → `references\命令手册.md`)

| 子命令 | 一句话 | 关键点 |
|:--|:--|:--|
| `snapshot` | 打一份整仓快照 | `--tier light\|full\|raw`(默认 light) `--label S`(永不自动删) `--dry-run` `--no-prune` `--reserve-gb N`(150) |
| `list` | 份数/逻辑/实占/盘余 | **真实占用看"实占"列**(= size ÷ st_nlink 分摊);资源管理器"大小"列会偏大 |
| `prune` | 按保留策略清理(**慢活**:55 项/秒,一份 ≈ 20~33 分钟) | **缺省 dry-run**、`--yes` 才真删（2026-10-15 起变严）· `--include-labeled`(会释放 label 保护) · `--self-test` · **`--max-seconds N` 时间闸**(每开一份前查预算,用尽就停、剩余如实回报 `remaining`/`stopped_reason`) · **先改名 `<stamp>.deleting` 再逐条目删**(删一半被打断的目录不再伪装成"完整快照",且可续删;`--json` 有 `stale_deleting`) · 顺带回收 >30 天的 `.aborted-*` 与 `_INCOMPLETE` 孤儿档 —— **别手工长跑**:走删除窗口(见 §2) |
| `verify <stamp>` | 可恢复性核验(最新一份秒~十几秒) | 树 vs 清单 + duckdb 只读打开 + **逐 catalog 引用完整性** + parquet 抽样;`--deep` 加行数对拍;不过 rc=1。⚠️ **现行快照没有 `catalog.db`**(业务层不入档)⇒ 该维度只对**旧快照**有内容。**易失侧车 `-shm/-wal` 单列对账**(verify 自己会建 `-shm` ⇒ 核完即清) |
| `restore <stamp>` | 回拷恢复(**唯一推荐恢复路径**) | `--to DIR`(缺省原路径 `E:/A-data`)`--to-data DIR`(缺省 `D:/A-data`,接 `data/**` 两层)`--yes`(覆盖在役仓库必给,否则 bad_args)`--verify` `--rewrite-catalog` `--dry-run`;**只增不删**(与 robocopy `/MIR` 相反);**回拷后须重建业务层** |
| `anchor` | 打印数据层锚点 | `--json`;排障/编排用 |
| `auto` | **锚点变了才打**(写方挂钩/计划任务三条触发链都调它) | `--min-interval MIN` `--tier` `--label` `--dest` `--dry-run` `--json`;幂等、可反复跑;自带 `.auto.lock` 进程间互斥(抢不到 → `reason":"locked"`);`--dry-run` 用 `blocked_by` 预答「真跑会不会被拦」;**2026-10-16 起自带 `--no-prune`**;**2026-10-23 起:抢锁挪到算锚点之前 + 判活 + 背压**(跳过原因 = `unchanged`/`throttled`/`locked`/`in_progress`/`incomplete_recent`;口径见 §0.7) |
| `hook` | 注册**兜底**用的 Windows 计划任务(主触发是写方挂钩,不是它) | `install\|status\|uninstall [--every MIN=1440] [--min-interval MIN=1440]`(缺省值 2026-10-30 读源码核对;**现役任务仍是每 120 分钟醒 + 命令里 `--min-interval 480`,被策略下限抬到 1440**)。⚠️ `--every ≥ 1440` 会撞 `schtasks /MO` 上限(实测 `Invalid value for /MO`);`status --json` 的 `detail.Last Result` 才是「在不在工作」 |
| (`lake-maintain`) | ⑨b 收尾步 + **小文件治理** | 属 data-cli:`--key … --keep-snapshots N --dry-run`;**🆕 `--compact [--target-file-size 64MB] [--delete-threshold 0.05] [--compact-rounds 8]`** = rewrite_data_files(消 `-delete.parquet`)+ merge 收敛循环 + cleanup;⚠️ `--target-file-size` **必须带单位**(传裸字节数引擎拒) |

## 2. 现状基线(以 `backup list` / `备份体检.py` 实时为准)

- 快照区 `G:\A-data_snapshots\`:2026-10-30 实测 **43 份 / 实占 557.6 GiB / 盘余 1.52 TiB**;最新一份 light =
  **311,814 文件 / 逻辑 99.3 GB / 实拷 1.82 GB / 795 s**;近期实拷 1.4~32 GB、430~1387 s(G: 是 3TB 机械盘)。
  **一律以 `backup list --json` 实时为准**;与 2026-10-16 样张(212 份/463.9 GiB)之差**不是异常**而是两个口径变更:
  ① 保留策略加 **≤80 份硬上限** + 一天一份;② **业务层移出备份**(2026-10-17)⇒ 逻辑 246 GB → 99 GB、文件数反增。
- **保留策略**(逐条 → `备份体系` §7):24h 全留 · 1~7 天每天留最新 **4** 份(2026-10-16 老板拍板)· 7~30 天每天 1 份 ·
  30~180 天每 7 天 1 份 · ≥180 天每月 1 份 · **light 完整非 label 档 ≤80 份** · `raw` 只保 2 份 · 永远留最新一份完整快照 ·
  `label` 永不自动删 · `.aborted-*` >30 天回收。
- **单位陷阱**:`human_bytes` 是二进制(÷1024)却标 `KB/MB/GB` → 178.55 GB = 191.7e9 字节。
- **触发现状**:主 = 写方挂钩(已实测 `build-ind`/`strategy pool`);兜底 = 计划任务「A-data backup auto」
  (每 120 分钟探、命令里 `--min-interval 480` → 被策略下限抬到 1440);正式 = 日更 ⑨ 步(走 `auto` 节流);
  **删除 = 周末夜间窗口**`%PY% scripts\v2\备份删除窗口.py --status|--install|--run|--uninstall`(无常驻任务)。

## 3. 高频配方

```bat
set MD=E:\A-data\scripts\md_tools\target\release\md_tools.exe

%MD% backup snapshot --dry-run             :: 先看计划与成本(不落盘)
%MD% backup snapshot --label 里程碑         :: 正式打一份(label 永不自动删)；不带 label = 立刻打一份(不走节流)
%MD% backup verify 20261016_093029         :: 打完必验(日常不加 --deep；stamp 换成刚打的)
%MD% backup list                           :: 份数/实占/盘余
%MD% backup auto --min-interval 1440        :: 幂等:没变秒级跳过;没满 1440 分钟也跳过;有写者在打同样跳过(locked/in_progress)
%MD% backup hook status --json              :: detail.installed + detail.Last Result(0=成功；人读视图看不到它)
%MD% backup restore <stamp> --dry-run --json :: 恢复前先看计划(要拷多少/目标多出多少；只增不删)
%MD% backup restore <stamp> --yes --verify   :: 覆盖在役仓库必给 --yes；**回拷后重建业务层**(见 §4)
%PY% scripts\v2\质检\备份体检.py             :: 门禁「备份域」:B1~B8+B10~B12 / 61 例(含真跑 verify + 删除窗口判读)
```

## 4. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| 某子命令精确参数、`--json` 字段、清单字段、失败文案处置、**删除窗口细节** | `references\命令手册.md` |
| 锚点是什么 / `auto` 判定逻辑 / **写方挂钩** / hook 注册与运维 / **怎么验证它在工作** / **互斥与背压(判活·未完成档·抢锁顺序)** | `references\锚点与自动备份.md` |
| 恢复步骤、恢复演练、**档位覆盖边界(三档)**、最坏恢复时间、业务层重建 | `references\恢复与演练.md` |
| 日更十步、`lake-maintain`(**含 `--compact` 小文件治理**)、lake 查询语义 | 技能 **data-cli** |
| 回测数据源 / 股票池 / 策略文件 | backtest-cli / pool-cli / strategy-dev |

## 5. 新增或修改本域功能时

照 `.agents\docs\CLI接口规范.md`:envelope schema=1 **走 stdout**(`emit::ok`/`emit::fail`,或直接 `println!`;
**别用 `out()` 发 JSON`——它是人读通道 = stderr,2026-09-29 修过这个坑)、退出码 0/1/2/3、参数只加不改、未知参数 fail fast;
改完四环必过(`build.py check/test/clippy/fmt/build`,全程 `--release`);新增子命令后同步三处:`main.rs` 分发、本技能 §1 表、`references\命令手册.md`。
