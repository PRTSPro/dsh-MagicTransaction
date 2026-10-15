---
name: backup-cli
description: A-data 整仓快照备份与灾备手册(E:\A-data → G:\A-data_snapshots)。本技能应在用户要求"备份/打个快照/快照备份/灾备/容灾"、"数据变了吗/有没有备份/上次备份是什么时候/备份落后了吗"、"自动备份/定时备份/hook/计划任务/一改数据就备份"、"恢复/恢复演练/灾难恢复/回滚到某时刻/快照能不能用"、"核验快照/verify 不过/快照坏了吗"、"清理旧快照/prune/空间不够/空间水位/G 盘快照"、"锚点/anchor/锚点变了"、"硬链接去重/为什么实拷这么小",或提到 md_tools backup、backup snapshot·list·prune·verify·restore·anchor·auto·hook、_snapshot.json、_COMPLETE、保留策略、快照硬链接边界时使用。日更十步本身(⑨ 步挂在序列哪里、怎么跑日更/补数据)走 data-cli;在役 9 个 lake 的数据语义与查询走 data-cli;回测/股票池/策略文件分别走 backtest-cli/pool-cli/strategy-dev。
whenToUse: '当用户说「备份/快照/灾备/恢复/恢复演练/自动备份/hook/锚点/anchor/有没有备份/数据变了吗/G 盘快照/空间水位/硬链接去重/verify/prune/快照占用」等,或 Agent 要驱动 md_tools backup 八个子命令(snapshot|list|prune|verify|restore|anchor|auto|hook)、判读快照清单与核验结果、设计恢复步骤、排查"自动备份怎么没跑"时。'
---

# 整仓快照备份手册(backup-cli)

> 实现正本 `scripts\md_tools\src\backup.rs`(约 2,200 行 + 内嵌测试);
> 方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md`;
> 演练正本 `docs\质检\恢复演练_20260927.md`;envelope/退出码契约 `.agents\docs\CLI接口规范.md`。
> **本文件 = 铁律 + 路由**;细节按 §4 读 `references\`。

## 0. 铁律(违反必判错或必翻车)

1. **判成败只看退出码 + `--json` 的 `ok`**。人读日志走 **stderr**;PowerShell 5.1(本机只有它)
   会把 stderr 报成 `NativeCommandError`/`rc=1` 的**假失败**——别据此判失败。
   退出码:0 成功 / 1 `rejected`(空间不足·快照不存在·verify 不过) / 2 `bad_args` / 3 `error`。
   **禁止 `| tail` 收尾**(吞退出码)。
2. **`--json` 的 envelope 一律走 stdout(2026-09-29 修正)**:八个子命令
   (`snapshot|list|prune|verify|restore|anchor|auto|hook`)成功时都在 **stdout** 输出
   `{"schema":1,"ok":true,"command":…,"data":{…}}`(`command` 字段:`snapshot|list|prune|verify|restore` →
   `"backup"`,`anchor|auto|hook` → 各自子命令名);失败时 stdout 给
   `{"schema":1,"ok":false,"command":"backup","error":{code,message}}`,stderr 另有一行 `ERROR: …`。
   ⚠ 历史坑:`anchor`/`auto`/`hook` 曾误发到人读通道 **stderr**(`2>$null` 就把 JSON 丢了),已统一;
   解析时取 stdout 最后一行以 `{` 开头者即可,保险起见可 `2>&1` 合并(兼容老二进制)。
   `auto` 真打快照时是**转调 `snapshot`**:给的是**清单本体、没有 `action` 字段**(看 `data.stamp`)。
3. **档位现状(2026-09-29 修正;2026-10-05 起 7 个)**:**在役 9 个 lake(biz/fin/idx/pools/ind/crypto/ann)全部随 light 档**,
   `full` 目前**与 light 等同**。`ducklake_bt` 已于 2026-09-29 **退役删除**(注册项暂留、目录不存在 →
   **新快照不再含 bt**;历史快照内仍有其数据)。配置两套语义极易混:
   **`EXCLUDE_PREFIXES` = 任何档都不进**(`.venv`/`_tmp`/`scripts/md_tools/target`/`parquet_v2_test`/
   `mirror`/Rust 测试现场);**`BIG_DBS` = 只豁免 light 档**(full 会纳入,**当前为空**)。
   (踩过的坑:`ducklake_ind`/`ducklake_bt` 曾被误列 EXCLUDE → full 名不副实;`bt` 退役后该项已无对象。)
4. **DuckLake 对快照极友好**:lake 的 `data\*.parquet` 是 append-only、写后不改 → 内容未变即
   **硬链接复用**。实测:把 ind+bt 纳入 light 的**首份**实拷 32.60 GB / 308s,**紧接着的下一份
   只实拷 5.2 MB / 5.5s**。旧文档"两大 lake 每份实拷 42 GB、不 scale"**是错的**,别再引用。
   反之 `catalog.db*`/`*.duckdb`/`*.wal`/`*.local`/`_state` 下 json·log·txt·csv/`.git` 里 <1 MiB
   小文件都是**就地改写** → 永不硬链接(共享 inode 会让旧快照跟着变),一律实拷。
5. **恢复铁律:lake catalog 硬绑定原始绝对路径**。回拷到原路径 `E:\A-data\ducklake*\` 才
   「回拷即用」;异路径直接挂载被拒,加 `OVERRIDE_DATA_PATH true` 能挂上但是**假象**
   (实测:把副本 `data\` 删掉仍能查出结果 = 读的是源路径)→ 跨盘恢复**必须先改写 catalog 内路径**。
   **2026-09-30 起有 CLI**:`backup restore <stamp> [--to DIR] [--yes] [--verify] [--rewrite-catalog] [--dry-run]`
   —— 只增不删、覆盖在役仓库须 `--yes`、`--rewrite-catalog` 改写**副本** catalog 的
   `ducklake_metadata.data_path`(源快照不动)。**先 `--dry-run` 看计划**。
6. **`anchor` 只反映"数据层变化"**(**在役 9 个 lake** 的 catalog 快照水位 + `bt`(注册项暂留,
   目录已删 → **恒输出 `-1/-1`**,优雅降级) + **`parquet_v2` 全量**(2026-09-29 扩维:
   补上 `adj_factor`/财务九表/补写历史月份这类"不动 1min 最新月"的写入) + 事实层最新月细节 + 元数据目录),
   **不含代码/文档/工作区** → 纯改代码文档**不会**触发 `auto` 打快照(要保就手动 `snapshot`)。
7. **触发 = 写方挂钩为主 + 计划任务兜底;日更序列位置 = 第 ⑨ 步**(⑧ 财务四步 + 财务时点事件落地之后),
   紧随其后 **⑨b `lake-maintain`**(过期 lake 快照 + 清无引用数据文件)。
   **`hook`(计划任务)与写方挂钩都只是"触发",判定全在 `auto`;两者都不替代 ⑨ 步。**
   (写方挂钩 = `build-biz`/`build-ind`/`strategy pool` 写命令收尾 + `scripts\v2\落地\` 16 个脚本 23 处
   `notify_backup()`;`ADATA_NO_AUTO_BACKUP=1` 可临时禁用;细节见 `references\锚点与自动备份.md`。)
8. **空间守卫**:落盘前算实拷字节,`G 余量 < 需实拷 + 水位(默认 150 GB)` → 先按桶删最老,
   仍不够则 **rejected(rc=1)**,**不会写出半成品**。别在快照目录里手改文件(快照间共享 inode)。

## 1. 命令面(逐参数 / envelope 字段 / 失败处置 → `references\命令手册.md`)

| 子命令 | 一句话 | 关键点 |
|:--|:--|:--|
| `snapshot` | 打一份整仓快照 | `--tier light\|full`(默认 light) `--label S`(永不自动删) `--dry-run` `--no-prune` `--reserve-gb N`(150) |
| `list` | 份数/逻辑/实占/盘余 | **真实占用看"实占"列**(= size ÷ st_nlink 分摊);资源管理器"大小"列会偏大 |
| `prune` | 按保留策略清理 | **缺省 dry-run**、`--yes` 才真删（2026-10-15 起变严）· `--dry-run` `--include-labeled`(会释放 label 保护) · `--self-test` · 新规则：`_INCOMPLETE` 且无 `_snapshot.json` 且 mtime>**30 天** ⇒ 待删（今天 0 候选，~2026-11 起生效） |
| `verify <stamp>` | 可恢复性核验 | 树 vs 清单 + duckdb 只读打开 + **逐 lake catalog 引用完整性(文件名+大小;在役 7 个 + 历史快照里的 `bt`)** + parquet 抽样 12 个;`--deep` 加行数对拍;不过 rc=1 |
| `restore <stamp>` | 回拷恢复(**唯一推荐恢复路径**,2026-09-30 新增) | `--to DIR`(缺省原路径 `E:/A-data`)`--yes`(覆盖在役仓库必给,否则 bad_args)`--verify`(逐文件核对)`--rewrite-catalog`(异路径改写副本 catalog)`--dry-run`;**只增不删**(与 robocopy `/MIR` 相反) |
| `anchor` | 打印数据层锚点 | `--json`;排障/编排用 |
| `auto` | **锚点变了才打**(写方挂钩/计划任务/⑨ 步三条触发链都调它) | `--min-interval MIN` `--tier` `--label` `--dest` `--dry-run` `--json`;幂等、可反复跑;自带 `.auto.lock` 进程间互斥(抢不到 → `reason":"locked"`) |
| `hook` | 注册**兜底**用的 Windows 计划任务(主触发是写方挂钩,不是它) | `install\|status\|uninstall [--every MIN=60] [--min-interval MIN=30]` |
| (`lake-maintain`) | ⑨b 收尾步 | 属 data-cli:`--key … --keep-snapshots N --dry-run` |

## 2. 现状基线(2026-09-29 实测;以 `backup list` 实时为准)

- 快照区 `G:\A-data_snapshots\`:**19 份 light / 逻辑合计 2.65 TB / 实占 204.91 GB / 盘余 2.40 TB**
  （2026-09-29 `strategy pool` 写路径挂钩实测**后**的总账;份数随写入继续涨 →
  **份数与最新 stamp 以 `backup list` 实时为准**）；
  最新 `20260929_180228`(4,840 文件 / 178.55 GB 逻辑 / 实拷 5.13 MB / 5s / verify ✓ / `_COMPLETE` 齐全)。
- **单位陷阱**:`human_bytes` 是二进制(÷1024)却标 `KB/MB/GB` → 178.55 GB = 191.7e9 字节。
- **触发现状(2026-09-29 改)**:**主 = 数据写方收尾挂钩**(写完即 spawn `backup auto`),已实测两条链:
  ① `build-ind` **强制重算**真写库后 20 秒内自动多出一份快照(`20260929_173739`,历史事件);
  ② **`strategy pool` create/add/drop 三步各自动一份**(16 → 17 → 18 → 19 份,各 5.1~5.4 MB / 5~6s,
  最新 `20260929_180228`)。**兜底 = hook 计划任务「A-data backup auto」**(每 120 分钟、最小间隔 30 分钟,
  实测无需管理员权限);**正式 = 日更 ⑨ 步**。三者共用 `auto` 一条判定链,不产生两份逻辑。

## 3. 高频配方

```bat
set MD=E:\A-data\scripts\md_tools\target\release\md_tools.exe

%MD% backup snapshot --dry-run             :: 先看计划与成本(不落盘)
%MD% backup snapshot --label 里程碑         :: 正式打一份(label 永不自动删)
%MD% backup verify 20260929_180228         :: 打完必验(日常不加 --deep)
%MD% backup list                           :: 份数/实占/盘余
%MD% backup auto --min-interval 30         :: 幂等:数据层没变就秒级跳过
%MD% backup hook status                    :: 计划任务在不在、上次跑成没成
```

## 4. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| 某子命令精确参数、`--json` 字段、清单字段、失败文案处置 | `references\命令手册.md` |
| 锚点是什么 / `auto` 判定逻辑 / **写方挂钩(谁在什么位置触发、怎么验证、怎么禁用)** / hook 注册与运维 / **怎么验证它在工作** | `references\锚点与自动备份.md` |
| 恢复步骤、恢复演练、light 覆盖边界、最坏恢复时间 | `references\恢复与演练.md` |
| 日更十步(⑨ 步前后是什么、日更怎么跑)、`lake-maintain`、lake 查询语义 | 技能 **data-cli** |
| 回测数据源 / 股票池 / 策略文件 | backtest-cli / pool-cli / strategy-dev |

## 5. 新增或修改本域功能时

照 `.agents\docs\CLI接口规范.md`:envelope schema=1 **走 stdout**(`emit::ok`/`emit::fail`,或直接
`println!`;**别用 `out()` 发 JSON**——它是人读通道 = stderr,2026-09-29 修过这个坑)、
退出码 0/1/2/3、参数只加不改、未知参数 fail fast;
改完四环必过(`build.py check/test/clippy/fmt/build`,全程 `--release`)。
新增子命令后同步三处:`main.rs` 分发、本技能 §1 表、`references\命令手册.md`。
