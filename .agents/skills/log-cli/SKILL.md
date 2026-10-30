---
name: log-cli
description: 'A-data 统一日志系统驱动手册(E:\A-data)：JSONL 契约/字段/目录布局、人读与落盘双 sink、接入配方(Python setup/tee/_common 桥接、Rust adata_log)、查询 CLI(日志.py list/tail/stats/grep/prune)、分段与封口、门禁「日志域质检」L1~L10+O1/O2 判读与排障；另含回看模块(回看.py：会话归档+操作台账+四维度复盘，资产 dsh_sessions\)。Use when 用户说查日志/看日志/这次日更跑到哪了/为什么失败/有没有报错/rc 几/多久/日志怎么接/给脚本加日志/日志格式是什么/日志太大/清理日志/保留多久/prune/未收尾是什么/崩溃了吗/日志质检不过/日志域红/run_id 怎么串/chain_id/查历史会话，或提到 logs 目录、日志.py、回看.py、adata_log、run.start·finish·abort、ADATA_LOG、JSONL 记录。⚠️ 每日复盘/改进台账/门禁「复盘域」走技能 daily-review。'
---

# A-data 统一日志系统（log-cli）

> 契约正本 `.agents\docs\日志系统.md`（v1 冻结；回看模块 = 同文档 §9）；实现 = `scripts\v2\日志.py`（Python）+
> `crates\adata_log\`（Rust，零新增外部依赖）；判据 = `scripts\v2\质检\日志质检.py`（门禁「日志域质检」）。
> 跑单域：`%PY% scripts\v2\质检\门禁.py --only 日志域质检`（**域序号随新增域漂移，不记位置**）。

## 1. 三条铁律

1. **不许改人读输出**：接入后 console 与旧实现**逐字节一致**（`[HH:MM:SS] msg`）；`run.start / run.finish / run.abort` 恒 quiet（只落盘）—— 要看就 `log.done(rc, quiet=False)` 显式打开。
2. **fail-open**：目录不可写 / 磁盘满 / 字段序列化失败 —— **绝不能让业务脚本失败**；写不了盘就只留 console。
3. **不许污染 stdout 的 envelope 行**：机器接口只认最后一行 JSON（CLI 规范 §1）；落盘与 console 是两个 sink。

## 2. 查询 `日志.py`（人机双接口，schema=1；`回看.py` 见 §7）

| 命令 | 用途 | data 关键字段 |
|:--|:--|:--|
| `日志.py list --days N [--day D] [--command C] [--limit L] [--max-files N]` | 运行清单（rc/耗时/级别计数/体积） | **n_scanned, n_runs_total, truncated, stop_reason, per_day[]**, runs[{run_id,command,rc,finished,ms,levels,bytes}] |
| `日志.py tail latest\|<run_id> [-n N] [--level L]` | 某次运行的尾部事件（**排障主入口**） | run_id, n, events[] |
| `日志.py stats --days N [--day D] [--max-files N]` | 按天/命令/级别汇总 + **失败(rc≠0) / 未收尾** 清单（`--day` 可查**指定历史日**） | by_day[{day,runs,n_error,failed[],unfinished[],complete}], by_command, by_level + 同上读数 |
| `日志.py grep PATTERN --days N` | 正则检索消息/事件/结构化字段 | pattern, n, hits[] |
| `日志.py prune --keep-days 30 [--yes]` | 保留剪枝（**默认 dry-run**） | deleted[], kept, bytes_before/after |
| `日志.py seal [--day D] [--max-age S] [--backfill] [--force] [--dry-run]` | **封口**：合并老小段 → 原子落 `seg-<键>-NNNN.jsonl` + 写指纹（幂等；`_undel` 删不掉的 `.tmp` 会点名） | 见 `seal --help` |

- 全部子命令 `--json` 走 envelope（追加在 stdout 末行）；退出码 0/1/2/3；`--keep-days 0` 显式 `bad_args`（防静默清空历史）。
- **排障顺序**：`stats`（有没有失败/未收尾）→ `tail <run_id>`（尾部 30 条）→ `grep 关键词`。
- **取路径**：`日志.py path` 打印落盘根/今日目录/文件数/体积（`--json` 字段 dir/today/files/bytes）。
- 🔴 **读数三件套**（2026-10-17 起，DEF-20261017-01/-02）：表头一律 `总数 M / 已读 K/M / 截断：是|否`；**别把 `已读` 当总数**，看到 `截断：是` ⇒ 那次统计**只是下界** ⇒ `--day <D>` 读全或 `--max-files N` 提高上限。口径 / `stop_reason` 三态 / 环境开关 / L8 量程 → **`references\读数与量程.md`**。

## 3. 判读口径（别误读）

| 现象 | 含义 | 处置 |
|:--|:--|:--|
| `finished=false`（未收尾） | 没走到 `run.finish`：崩溃 / 被 kill / 脚本没接收尾 | `tail` 看末条 + 有无 `err.tb`；已修则重跑同一命令 |
| `run.abort` | atexit/panic 兜底写的"没正常收尾"（**rc 缺省是设计如此**） | 同上 |
| `rc≠0` | 业务失败/用法错误/内部错误（CLI 规范 §2） | 按 rc 语义处置，别只看日志 |
| `WARN` 记录 | 不阻断（如"未调 done"、"人读行达上限"） | 逐条看，不整片忽略 |
| `E`（ERROR/CRITICAL 计数） | 有 error 事件（含未捕获异常栈） | `grep --level ERROR` 或 `tail` |
| 表头 `截断：是` | 读窗口撞上 `--max-files` 上限 ⇒ **那次的失败/未收尾/级别计数只是下界** | `--day <D>` 单天读全 / `--max-files` 提高上限；别拿它下结论 |
| 表头 `截断：否（…按需读…）` | `list` 只解析了显示所需的 `--limit` 行（顺序=新→旧，行集与全量一致） | 正常；要全窗口读数用 `stats` |

> ⚠️ **"未收尾"是重要信号不是噪声**：修这类误报要修**根因**（漏接 done / 惰性建立日志），不许把判据放宽 —— 长期误报会训练人忽略告警。
> ⚠️ **"读数"同理**：不许把 `已读`/上限/预筛结果当分母（DEF-20261017-01 就是这么漏掉 41.5% 的）—— 读侧优化可以，但**必须把分母一起报出来**。

## 4. 接入配方（新脚本照抄）

**A. 普通脚本（有 `def log(msg)` 的那种，调用点零改动）**
```python
import sys; sys.path.insert(0, r"E:\A-data\scripts\v2")
from 日志 import setup as _日志setup
_LOG = _日志setup("公告日更")        # 模块级！见下方陷阱①
log = _LOG.info                    # 旧 log("...") 调用点原样可用（__call__ 也行）
with _LOG.step("③ 复权入库"):        # step.start / step.finish(+dur_ms/ok)，失败自动记 err.tb
    ...
raise SystemExit(_LOG.run(main))   # rc 落账（覆盖正常返回 / 内部 sys.exit / 未捕获异常）
```

**B. 裸 print 型脚本（改不动调用点）**：`_LOG = 日志setup("X")` 后加一行 `_LOG.tee()`
—— 人读字节不变，逐行同时落盘（上限 20000 行）。

**C. 质检脚本**：`from _common import out` 即自动桥接（`out()` 仍 print，同时落盘）；无需逐个改。

**D. Rust**：`adata_log::init("md_tools")` → `info/warn/error/event`、`scope(name)`、`finish(rc)`。
零新增外部依赖（只用 workspace 已有的 serde_json）；**必须重建 exe**，否则门禁「制品新鲜度」域红。

### 两个实测陷阱（各踩过一次，勿重犯）
1. **`sys.exit(main())` 先解析 `sys.exit`、再调用 `main()`** ⇒ 惰性建立日志的模块解析到的是**内建 exit**，补丁装了却永不触发（症状：那些脚本永远"未收尾"）。⇒ **必须模块级建立**。
2. **`RotatingFileHandler.shouldRollover()` 会二次调用 `format()`** ⇒ `seq` 不能在 formatter 里分配（实测跳号 `1,3,5,…`），内核已在 `_emit` 里分配（别挪回去）。⇒ 推论：**并发下文件顺序 ≠ seq 顺序**（契约只保证 `seq` 是 1..N 的排列）—— 判据一律 `sorted(seqs) == 1..N`（2026-10-17 实测：按"文件内递增"断言会 2~4/8 轮假红）。

## 5. 分段、封口、保留与判据

- **写侧分段**（2026-10-17）：在写 = `logs\<日>\seg-<键>~p<pid><rand>-NNNN.jsonl.tmp`（**每进程一个 ⇒ 零锁**）；封口 = `日志.py seal` 按 run_id 整块合并 → 原子落 `seg-<键>-NNNN.jsonl`，同一(天,键)超 6 个已封口段自动压成一个，幂等（`.tmp` 删不掉会点名）。`ADATA_LOG_SEGMENT=0` 退回"一 run 一文件"（**判据 L9 会红，逃生门必须可见**）。
- **保留**：**30 天 / 总量 2 GB**（`ADATA_LOG_KEEP_DAYS` / `ADATA_LOG_TOTAL_GB`）；`prune` 护栏：今日目录与 **30 分钟内改过**的文件永不删；日更/夜间复核可顺手 `日志.py prune --yes`。
- **日志进 G 盘快照**（用户 2026-10-12 定）：`backup.rs::always_copy` 把 `logs/**` 钉成**实拷**；只纳已封口段 + 指纹。
- 门禁「日志域质检」**L1~L10 + O1/O2**（布局字段/完整性 seq（**按 run_id 分组**）/接入覆盖/脱敏/保留/跨语言同构/**未收尾**/**仪器量程**/**分段与文件数**/**封口不可变性** + O1 台账新鲜 / O2 被动触发）：每条都有必然失败的负例，自检 `日志质检.py --self-test`（2026-10-30 实测 **80 PASS**；数字会涨，**以命令输出为准**）；红了的修法就在判据输出里。
  - **L8 量程**：判据窗口 = **工具默认窗口**（`DEFAULT_DAYS`=7，与门禁命令的 `--days 3` **解耦**）—— 累计或最大单日 > 上限 ⇒ 红；cap 越界（含 env）⇒ 红「仪器当前拒跑」；余量 <20% ⇒ WARN。
  - **L9 分段**（2026-10-19 改**比例口径**）：`已封口段/run ≤0.2` 且 `非段文件/run ≤0.1` 才合格（单日 20 段只是小日子的地板），比例越界 = 写侧退化成"一 run 一文件"；在写段 ≥ `ADATA_LOG_SWEEP_N`(8) 时立即合并。
  - **L10 封口不可变**：已封口段被改写**或缺指纹** ⇒ 红；`seal --backfill` **只补缺失**，不一致 ⇒ 拒绝覆盖 + rc=1。

## 6. 环境开关（Python / Rust 同名同义）

| 变量 | 默认 | 说明 |
|:--|:--|:--|
| `ADATA_LOG` | 1 | 0/off = 关文件 sink（console 不变） |
| `ADATA_LOG_LEVEL` | INFO | DEBUG/INFO/WARN/ERROR（非法值回落 INFO） |
| `ADATA_LOG_DIR` | E:\A-data\logs | 落盘根（**测试务必换成临时目录**） |
| `ADATA_LOG_CONSOLE` | 1 | 0 = 静默 console（仍落盘） |
| `ADATA_LOG_SECRETS` | — | 逗号分隔字面量，出现即打码（≥8 字符才登记） |
| `ADATA_LOG_MAX_FILES` | 50000 | **读窗口上限**（只影响读侧）。`--max-files` 优先；**越界（0/负/>200000）⇒ 拒跑**（env 也拒；只有"解析不了"才回落默认）。 |
| `ADATA_LOG_L8_MARGIN_PCT` | 20 | L8 的**默认窗口余量提前告警线**（%）；设 0 关掉这条提示（提示，不是判据主体）。 |
| `ADATA_LOG_SEGMENT` | 1 | 0 = 关分段（回退一 run 一文件；判据 L9 判红） |
| `ADATA_RUN_ID` / `ADATA_CHAIN_ID` | — | 显式 run_id（复跑对拍）/ 跨进程链路号 |

## 7. 回看模块 `回看.py`（会话归档 + 操作台账 + 四维度复盘）

> 用户要求：① 日志系统要**被动运行**（操作与结果都留账）；② 与 DSH 会话挖掘（原 `dsh-session-miner`）合并成一个模块；③ **只收 E:\A-data 一个工作区**；④ 会话数据是**资产** ⇒ 落仓库根 `dsh_sessions\`。

| 子命令 | 用途 |
|:--|:--|
| `ingest` / `索引` | 采集（会话归档 + 操作台账 + PS 历史 + 重建索引） / 只重建 `索引.md/.json` |
| `list\|stats` / `sessions\|show <sid> [--head N]` | 操作流水（含失败+结果尾，`--errors` 只看失败；表头带 `日志账本 总数X（已读Y/X）`） / 会话清单与单段会话 |
| `分析` / `run -- <cmd>` / `hook install\|status` | 四维度复盘 / 兜底包装（rc+产物变更） / 被动触发（计划任务 30 分钟） |

- **资产** = 仓库根 `dsh_sessions\`（对话/轨迹/状态/索引/分析报告）；**入 G 盘快照、不入 git**（除 README）。🔴 **只收 E:\A-data 这一个工作区**（源目录 = `~/.dsh/sessions` 下按工作区编码命名的目录（本工作区 `--E-A-data--`）+ 逐会话 `cwd` 纵深防御；非本工作区的段跳过并计数 `sessions_foreign`）。台账来源：DSH 轨迹 `tool/ptc-dispatch`（自带结果文本 + isError + 耗时）· PSReadLine 手工命令 · 已接入脚本的 `run.*`。
- 🔴 **会话有「模式」**（来源 = `agent-preset/selected` 事件，**不是** `session.agentPreset`）：`回看.py sessions --preset prod|dev`；**未记录的老会话显示 `?`，不许猜**（把 `ptc` 当"未选"是 2026-10-13 老板纠正过的错）→ `references\回看模块.md` §2.1。
- **判据 = 日志域质检 O1**（台账新鲜：源比水位新 >3h WARN / >24h FAIL；源不动不误报）+ **O2**（计划任务「A-data review ingest」在挂着）。细节（资产布局/去重水位/脱敏/已知边界）→ **`references\回看模块.md`**。
- ⚠️ **职责边界**：本技能只管**回看基础设施**（归档/台账/查询）；**每日复盘（`复盘.py` 日报·台账·体检·会话收尾·工作树）、改进台账、门禁「复盘域」全在技能 `daily-review`**（2026-10-14 起独立成技能，本技能不再承载）。
- 改本技能后跑 `%PY% scripts\v2\质检\技能体检.py` 再 `--sync`（frontmatter 一律单引号 / `name`=目录名 / 镜像一致）。
