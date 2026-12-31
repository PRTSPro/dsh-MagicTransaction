# -*- coding: utf-8 -*-
r"""磁盘水位：工作区 / 回测中间件 / 缓存 / 盘可用空间的**秒级**水位判据（2026-10-26 新增，DEF-20261026-18）。

## 为什么需要

本次膨胀（`工作区` 两天 **103 GB**：`工作区\回测` 从 28.3 GB → 131.81 GB）**没有任何判据报警** ——
是老板问"是不是要物化"才被人盘出来的。现有 78 个门禁域里**没有资源/磁盘域**：
数据、日志、备份、契约、测试都有判据，**体积与目录数没有**。

⇒ 治理这件事**没有回归网**：只要有人绕过缓存、或缓存失效风暴重跑一遍，
体积会重新涨回去而无人知晓；而磁盘打满会**同时打断日更与备份**。

## 判据（阈值表 = 缺陷单 §5，**改动纪律：变严不用批，放宽要老板表态**）

| 指标 | 采集方式 | WARN | FAIL |
|:--|:--|--:|--:|
| **已完成 run 数**（`run.marker.json` 判 success；**2026-12-01 起判它**） | `runs_lifecycle`（与 prune 同一口径） | > 300 | > 600 |
| `工作区\回测\runs` **总目录数**（2026-12-01 降为信息行） | `os.scandir` **一层** | 不判红（**信息行**） | — |
| **`工作区\回测\runs` 可回收量**（2026-11-04） | `runs_lifecycle.plan()` **只读**（不删） | 不判红（**信息行**） | — |
| **已完成** run（有 `metrics.json`）的 `inputs\` **最大**体积 | 枚举全部 run，逐个 `st_size` | 任一个 > 20 MB | 任一个 > 40 MB |
| **未完成** run（无 `metrics.json`）带 `inputs\` 的**个数 / 总量** | 同上（体积量到 `MEASURE_CAP`=50 个） | > 20 个 / > 2 GB | > 50 个 / > 5 GB |
| 未完成 run 的**单 run** 体积 | 同上 | 任一个 > 20 MB | **不判红**（保留原始件是刻意的） |
| **`报告\回测` run 目录数**（2026-11-04 新增；**2026-11-18 起只数实体目录**） | 两层 `scandir`（策略 × run），junction 进 `archived` 不计入 | > 3000 | > 6000 |
| **`报告\回测` 体量**（2026-11-04 新增） | 递归 `st_size`（**只读元数据**） | > 20 GB | > 50 GB |
| **`_state\tmp` 体量**（2026-11-04 新增） | 递归 `st_size`（读不到的**不计** ⇒ 下界） | > 2 GB | > 5 GB |
| **`_state\tmp` 一层项数 / 不可读项数**（2026-11-04 新增） | `os.scandir` + 逐目录 `try/except` | > 5000 项 / **不可读 > 0** | > 20000 项 |
| `_cache\mat` 总量（物化缓存，P1 尚未落地） | 递归（约千级 key） | > 150 GB | > 250 GB |
| **归档区总量**（2026-11-05 新增；根 = `路径.py::ARCHIVE_ROOT`） | 递归 `st_size`（跳过 junction，条目闸 `TREE_CAP`） | > 600 GB | > 1200 GB |
| E 盘可用 | `shutil.disk_usage` | < 80 GB | < 50 GB |
| `工作区` 根下**游离** `回测runs` 之类误落点名 | 一层 + junction 判定 | 存在即 WARN | — |

## 2026-12-01（DEF-20261103-01 ③ / 老板批 A：runs 规模改判**已完成 run 数**）

实测（12-01 归档 262 个之后）：`runs` **978** 个目录，其中 `protected_no_artifact` **230** +
`protected_no_report` **110** 是**按设计保留**的（失败 run 的 `inputs\` 是唯一副本）⇒
**数总目录永远 > 600**（恒红 ⇒ 判据腐烂、训练人忽略告警）。改为判 `runs_lifecycle` 的
`n_success`（**582**），阈值 `300/600` **一个都没动**；总目录数降为**信息行**。
能红：把判据改回"数总目录" ⇒ 自检 ②c（总目录 1200 / 已完成 299 ⇒ PASS）立刻红。

## 2026-11-04（一次性补齐 5 张缺陷单的盲区，DEF-20261104-04 / -03 / 12 / 14 / DEF-20261103-01）

这一轮改的是**同屏可执行**，不是阈值：

1. **判据与可回收量同屏**（DEF-20261104-03 ③ / DEF-20261103-01 ③）：原来只报「1000 个目录 > 600」
   ⇒ 红是恒定的，因为**没人知道自己能删什么**。现在多了「runs 可回收量」行 —— 它直接调
   `apps\strategy\runs_lifecycle.py::plan()`（**只读**，一个字节都不动），并给出
   `默认策略 0 候选` 的**逐条原因分解**，加一条 **`--older-than` 探针阶梯**（1 / 3 / 7 天）：
   「降到 3 天窗能收 197 个 / 3.23 GB」这种话才是可执行的。
   🔴 阈值一个都没动（`RUNS_WARN/RUNS_FAIL` 仍是 300/600）——**红照红，只是红得知道下一步**。
2. **正式产物区进视野**（DEF-20261103-12）：`报告\回测` 此前**没有任何判据**（310 个策略 /
   5098 个 run / 8.84 GB 只增不减），判据却给 PASS 的假安心。
3. **`_state\tmp` 进视野 + 不可读项报数**（DEF-20261104-04 ② / DEF-20261103-14 ③）：
   306 个目录 ACL 拒绝（`Everyone:(I)(CI)(DENY)(DC)`，当前用户不在 ACL 里）⇒
   任何 `os.walk` / `du` / 洁净度判据都**看不见**它们。本判据用 `os.scandir` + 逐目录
   `try/except` **先报数再点名**（读不到也计数），并把"不可读 > 0"直接记 WARN ——
   **读不到 ≠ 干净**，这是本仓复发率最高的一类假绿。
4. **处置提示指向真能跑的命令**（DEF-20261104-04 ①）：`strategy.exe` **没有 `runs` 子命令**
   （`%MDT% strategy runs --help` ⇒ rc=2 `bad_args`），真入口是 **Python 侧**
   `cd E:\A-data\apps && %PY% -m strategy runs prune`。本脚本里**三处**提示全部改成后者，
   并加了静态自检（`--self-test` ①⑦）把"改回去"当场判红。

## 两个桶 + 不抽样（2026-10-27 改口径，DEF-20261027-02）

原口径「抽样最近 20 个 run 的 `inputs\` **均值**」会在**同一现状**下红绿交替：实测 26 分钟内
49.91 MB（抽 2 个 ⇒ FAIL）→ 19.88 MB（抽 1 个 ⇒ WARN），差别只是新来一个空 run 目录把
`macd_csi1000_*` 挤出了"最近 20 个"。一个会自己变色的判据等于教人「过一会儿再跑一次就绿了」。

现口径把"run 在囤数据"拆成**两个语义不同的桶**（**阈值一个都没动**：20 / 40 MB、300 / 600 目录）：

1. **已完成 run**（目录里有 `metrics.json`）：成功路径会 `_prune_run_inputs` ⇒
   **任何 `inputs\` > 阈值就是 prune 没生效** ⇒ 用**最大**（不是均值）判，> 40 MB 直接 FAIL。
   语义比旧口径**更严**（旧：20 个里凑够均值才红；新：1 个就红）。
2. **未完成/中断 run**（无 `metrics.json`）：保留 `inputs\` 是**刻意**的（失败 run 要留原始件复盘），
   但它们没有 TTL ⇒ 按**个数 / 总量**判 WARN / FAIL，单 run 体积只到 WARN。
3. **分母是全量**：`runs` 目录一层 `scandir` 枚举**所有** run（478 个目录 = 毫秒级），
   带 `inputs\` 的一个都不漏 ⇒ 不再有"挤进挤出"造成的跳变；体积递归只量到
   `MEASURE_CAP`=50 个（新→旧），超出时显式打 `measured/with_inputs`（**超了也不静默**）。

## 为什么这么快（设计约束：门禁每轮都跑，必须秒级）

全量 `du` 要几十秒（`工作区\架构审计_20261025\measure_workdir.py` 实测），**不能进门禁**。
所以这里一律**只读元数据**：一层 scandir 数目录、抽 50 个 run 看 `st_size`、
缓存按 key 递归（千级）、盘可用一次系统调用。

**2026-11-04 实测**（加入 `报告\回测` 8.84 GB / 5098 目录 + `_state\tmp` 2.67 GB / 6535 项
两块新面之后）：`collect` **3.0 s**（tmp 2.4 s · 报告 0.86 s · 可回收量 0.42 s），
整条命令 **3.8 s**。加面前是 0.15 s。慢的根因不是本脚本：`nt.scandir` 在这台机器
E: 盘上**每次 43 µs**，而 `_state\tmp` 一个临时区就有 **22,975 个目录** ——
这笔钱**正是本判据要量的东西**（临时区失控），清干净就自动回落。

**2026-11-05 实测**（加「归档区总量」一行之后）：**+1.2 s**（归档区 345.3 GB / 70,922 条目 /
在另一块盘上），整条命令 **4.6 s**。这 1.2 s 是「只增不减的区第一次进入视野」的固定成本
（此前**零成本、也零可见性**）；条目闸 `TREE_CAP=150,000` 仍在 2 倍余量上。
两条已做的优化（都是实测出来的）：
1. junction 判定用 `DirEntry.stat(follow_symlinks=False)`（scandir 缓存）而非
   `os.path.isjunction()+lstat` 两次 syscall ⇒ 11.9 万条目上 **10.75 s → 3.8 s**；
2. 递归体积加**条目闸** `TREE_CAP`（150,000，防病态挂死，**不是抽样**）：触闸则
   `truncated=True` 且读数**改写成下界**并显示出来。

## 两条已知陷阱（不处理就会给出假读数）

1. **NTFS junction 必须跳过**：`工作区\回测runs`（DEF-20261022-15 的误落点，71.93 GB）已归档到
   `G:\A-data_archive\` 并在原路径留 **junction**。`os.path.islink()` 对 junction 返回 **False**，
   `os.walk`/`scandir` 会**走进去** ⇒ 把 G 盘的体积算成 E 盘（审计脚本初版因此把工作区报成
   360.88 GB，真实 250.42 GB）。本脚本用 `st_reparse_tag` 判（Python 3.12+ 也有 `os.path.isjunction`）。
   **入口也要判**：顶层就是 junction 时 `scandir(顶层)` 一样会进去。
2. **`_cache\mat` 现在不存在**：物化缓存是 P1 的**计划**（`strategy mat`），尚未落地 ⇒
   不存在记 **SKIP**（打印出来，不判红、不假装验过）；落地后本判据自动生效，不用改代码。

## 判据自检（`--self-test`，离线毫秒级）

真造目录树 + 纯函数喂合成事实，**每个阈值两侧各一例**（299/301/601 个目录、
19.9/20.1/45 MB、19/21/51 个未完成 run、1.9/2.1/5.1 GB、149/151/251 GB、可用 49/79/100 GB、
误落点存在/是 junction/不存在）—— 把任一阈值往上调 ⇒ 对应负例当场红。
**两个桶各有一对正反例**（DEF-20261027-02 的验收判据）：已完成 run 真造 45 MB `inputs\` ⇒ **FAIL**；
未完成 run 真造 45 MB ⇒ **WARN**。把口径改回旧的"抽样均值"⇒ 后者变成 FAIL、前者可能变绿 ⇒ 两条当场红。

## 用法

    %PY% scripts\v2\质检\磁盘水位.py [--json] [--self-test] [--root E:\A-data]

退出码：0 PASS/WARN/SKIP（WARN 只标注）· 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
COMMAND = "磁盘水位"

# ── 阈值（**唯一来源**；`--self-test` 里写死期望值 ⇒ 谁想调大必须同时改自检并留 diff）──
RUNS_WARN, RUNS_FAIL = 300, 600                      # **已完成** run 数（2026-12-01 改口径；总目录仅信息行）
#: 体积递归的**上限**（不是抽样窗）：枚举是**全量**（`scan_inputs` 看每一个 run 有没有 inputs\），
#: 只有"量体积"这一步限量。为什么还要限：真出现几百个囤数据的 run 时递归会到秒级，而门禁每轮都跑。
MEASURE_CAP = 50
DONE_MB_WARN, DONE_MB_FAIL = 20.0, 40.0              # **已完成** run（有 metrics.json）的**最大** inputs 体积
PARTIAL_N_WARN, PARTIAL_N_FAIL = 20, 50              # **未完成** run 带 inputs 的**个数**
PARTIAL_GB_WARN, PARTIAL_GB_FAIL = 2.0, 5.0          # **未完成** run 带 inputs 的**总量**（GB）
INPUT_MB_WARN = DONE_MB_WARN                         # 未完成桶的**单 run** 体积只到 WARN（同一 20 MB 线）
CACHE_GB_WARN, CACHE_GB_FAIL = 150.0, 250.0          # `_cache\mat` 总量
FREE_GB_WARN, FREE_GB_FAIL = 80.0, 50.0              # E 盘可用（WARN 是下界、FAIL 更低）
#: **归档区总量**（2026-11-05 新增；路径单一来源 = `路径.py::ARCHIVE_ROOT`，**本文件不写盘符字面量**
#: —— 门禁「跨盘一致性」D1 对本文件登记的字面量数是 1，多一处就红）。
#: 为什么要判：`runs prune --apply` 与 `工作区归档.py` **都往归档区搬**，而此前**一条判据都没有**
#: 看这个区 ⇒ 只增不减，涨到把归档盘打满才被发现（届时同时打断备份与归档）。
#: 取值依据（2026-11-05 实测）：**345.3 GB / 70,922 条目**，归档盘总 2.79 TB；WARN 600 GB ≈ 21% 盘、
#: FAIL 1200 GB ≈ 43% 盘 —— 两个数都远在现值之上（判据不是为了立刻变红），越线意味着
#: 「只增不减已成规模、保留窗该由人定」。本判据**只报水位、不删任何东西**。
ARCHIVE_GB_WARN, ARCHIVE_GB_FAIL = 600.0, 1200.0
#: 归档区根的环境变量逃生口（自检夹具用；生产不设 ⇒ 走 `路径.py::ARCHIVE_ROOT`）。
ENV_ARCHIVE_ROOT = "ADATA_ARCHIVE_ROOT"

# ── 2026-11-04 新增三块面的阈值（**新面，不是放宽**：这些读数此前根本不存在）─────────────
#: `报告\回测`（正式产物区）的 run 目录数：310 策略 × 累计 run。
#: 缺省按 DEF-20261103-12 §5 的建议"**先只 WARN**"（正式产物是**证据**，不能像临时区那样删）：
#: WARN 3000 / FAIL 6000 = 2 倍线，给的是"真该定保留策略了"的时点，不是"该删了"。
#: 实测 2026-11-04：310 策略 / 5098 个 run / 8.84 GB ⇒ 目录数 WARN、体量 PASS。
REPORT_RUNS_WARN, REPORT_RUNS_FAIL = 3000, 6000
REPORT_GB_WARN, REPORT_GB_FAIL = 20.0, 50.0
#: `_state\tmp`（写盘临时区）：缺陷单建议 WARN 2 GB / FAIL 5 GB（DEF-20261103-14 §5）。
#: 一层项数另判：> 5000 项 WARN（实测稳态 6554 项）、> 20000 项 FAIL。
TMP_GB_WARN, TMP_GB_FAIL = 2.0, 5.0
TMP_ITEMS_WARN, TMP_ITEMS_FAIL = 5000, 20000
#: **不可读项 > 0 即 WARN**（DEF-20261104-04 ②：读不到 = 不可审计空间，不许当 0 报）。
#: 这类目录（ACL `Everyone:(I)(CI)(DENY)(DC)`）既算不出体积也删不掉，只有报数才有人管。
TMP_UNREADABLE_WARN = 1
#: 可回收量**探针阶梯**（天）：默认保留窗是 7 天，实测 1000 个 run 全部 < 7 天 ⇒ 候选恒 0。
#: 阶梯只给读数（"降到 3 天窗能收 197 个 / 3.23 GB"），**不改默认策略、不删任何东西**。
RECLAIM_WINDOWS = (1.0, 3.0, 7.0)
#: 🔴 **`runs-archive-plan` 的每日计划读数接进判据**（2026-12-20，DEF-20261204-03 ③ 防复发）：
#: 它每晚 02:20 只跑 `runs prune --plan` 落 `_state\回测runs\归档计划.jsonl`（不搬一个字节），
#: 此前**没有任何判据在读它** ⇒「默认 prune 0 候选 / 1 天窗 559 个」这种入口读数只能靠人肉发现。
#: 两支下游：① 判据同屏「默认候选 / 窗口候选 / 超线量」三数；② 计划档陈旧（> 36h）或自报失败 ⇒ WARN。
ARCHIVE_PLAN_STALE_H = 36.0
ARCHIVE_PLAN_LEDGER = Path("_state") / "回测runs" / "归档计划.jsonl"
#: 🔴 清理入口的**唯一正确写法**（DEF-20261104-04 ①）：
#: `strategy.exe`（Rust `md_tools`）**没有 `runs` 子命令**（`%MDT% strategy runs --help` ⇒ rc=2
#: `{"code":"bad_args","message":"未知子命令 strategy"}`）；真入口在 **Python 侧**
#: `apps\strategy\cli.py::_runs`，且必须先 `cd apps`（`-m strategy` 靠 cwd 解析包）。
#: 本文件里**任何**处置提示只许用 `PRUNE_FULL`，`--self-test` ⑱ 组会把裸写法当场判红。
#:
#: 🔴 **盘符一个都不许写字面量**（AGENTS 硬约束 3b + 门禁「跨盘一致性」域 D1 棘轮）：
#: 三个常量一律从 `ROOT`（本文件唯一登记的根字面量）派生 —— 与 `业务层重建.py::PY` /
#: `事实台账.py::PY` 同一写法。⚠️ 2026-11-04 第一版写的是 `PRUNE_CWD = r"E:\A-data\apps"`，
#: 当场被 D1 判红（`rs-root` 规则只认"引号里的三层根"，裸字符串也算 ⇒ 该文件字面量 2 处 > 基线 1 处）；
#: 派生之后判词恢复基线，**提示文案照样显示绝对路径**（那是给人照抄的，值由 ROOT 算出而非写死）。
PY_EXE = str(ROOT / ".venv" / "Scripts" / "python.exe")
PRUNE_CWD = str(ROOT / "apps")
PRUNE_CMD = f'"{PY_EXE}" -m strategy runs prune'
#: 照抄可执行（cmd）：`cd /d` 才能跨盘切目录；路径加引号防空格。
PRUNE_FULL = f'cd /d "{PRUNE_CWD}" && {PRUNE_CMD}'
#: 收尾「处置」行（`main` 末尾唯一出口）。**必须**从 `PRUNE_FULL` 拼出来，
#: 这样"提示与真入口"只有一处可漂（`--self-test` ⑱e 断言它指向真入口）。
DISPOSAL_HINT = (f"① 回测中间件 → `{PRUNE_FULL}`（**缺省 dry-run**，看清候选再加 `--apply`；"
                 f"`strategy.exe` 没有 runs 子命令）或 `工作区归档.py --plan`；"
                 f"② 缓存 → `strategy mat prune`（P1 落地后）；③ 空间 → 清理工作区/归档到 G:；"
                 f"④ `_state\\tmp` → `门禁.py::_sweep_safe_tmp` 的 `failed` 数（删不掉的需人改 ACL）；"
                 f"⑤ **阈值不许为了让本条变绿而调大**（放宽要老板表态）")
#: 「已跑完产物层」的**终态标记**（DEF-20261027-02 的口径校准，2026-10-27 实测）：
#: 缺陷单原写「有 `metrics.json`」，但实测 `工作区\回测\runs` 下 **478 个 run 一个都没有**
#: （`metrics.json` 跟着**报告产物目录**走，不在 run 目录里；`find -name metrics.json` = 0）。
#: 所以改成"任一终态标记在"：两遍管线落 `decisions_final.parquet`（13 个），
#: 单遍落 `entries*.parquet`，`metrics.json` 留着以备将来落进 run 目录。
#: ⚠️ 这只是**识别口径**的校准，不是放宽：真正的红/绿由下面的桶阈值判，而"未识别为已完成"
#:    的 run 一律进未完成桶（个数/总量照样能升 FAIL），所以方向是**更严**。
DONE_MARKERS = ("run.marker.json", "metrics.json", "decisions_final.parquet",
                "entries.parquet", "entries_buy.parquet")
#: 🔴 **2026-11-04 补 `run.marker.json`（盲区实测）**：`apps\strategy\cli.py` 的 run 生命周期
#: 现在落的是 **`run.marker.json`**（`runs_lifecycle.write_marker`，含 status/finished_at），
#: 而本判据的四个旧标记名**一个都没收它** ⇒ 实测 875 个 run 里 **758 个有 `run.marker.json`**，
#: 判据却报"无已完成 run（875 个 run 都没终态标记）" ⇒ 「已完成 run 的 inputs 最大」这条
#: **恒 SKIP**（"哪个绿是靠不检查换来的"的典型）。方向 = **更严**（更多 run 进已完成桶，
#: 用 20/40 MB 的更紧阈值判），不是放宽。
#: 已知**误落点**点名（`工作区` 根一层）：DEF-20261022-15 把 runs 写到了 `工作区\回测runs`
#: （少一层目录），71.93 GB / 1,442 个目录。留着目录名当判据，是为了"下次再误落"当天可见。
MISPLACED_NAMES = ("回测runs", "回测_runs", "回测中间件", "回测临时")

RUNS_DIR = Path("工作区") / "回测" / "runs"
CACHE_DIR = Path("_cache") / "mat"
#: 2026-11-04 新增两块面（此前完全不在判据视野里）
REPORT_DIR = Path("报告") / "回测"
TMP_DIR = Path("_state") / "tmp"


def _prompt_hits(text: str) -> list:
    """找出**指向不存在命令**的处置提示：裸 `strategy runs prune`（前面没有 `-m `）。

    DEF-20261104-04 ①：`strategy.exe`（Rust `md_tools`）没有 `runs` 子命令 ⇒
    `%MDT% strategy runs --help` 返回 rc=2 `{"code":"bad_args","message":"未知子命令 runs"}`。
    真入口是 Python 侧 `cd apps && %PY% -m strategy runs prune`。
    这条判据是**静态可证伪**的：谁把提示改回裸写法，`--self-test` 当场红
    （比"人肉读一遍"可靠 —— 实测该文案漂了 3 处而没人发现）。
    """
    return [ln.strip() for ln in str(text or "").splitlines()
            if re.search(r"(?<!-m )strategy runs prune", ln)]


def _entry_reparse(e) -> bool:
    """**用 scandir 缓存**判一个 `DirEntry` 是不是 junction/symlink（0 次额外 syscall）。

    为什么单独有这一个（2026-11-04 性能实测）：`dir_bytes` 要过 **118,766** 个条目，
    而 `is_junction(Path)` 每次都额外付 `os.path.isjunction`（内部又一次 stat）+ `os.lstat`
    ⇒ 实测 `is_junction` 独占 **4.5 s / 全量 10.75 s**（`_state\\tmp` + `报告\\回测` 两棵树）。
    `DirEntry.stat(follow_symlinks=False)` 在 Windows 上由 scandir 一次性填好，**不再 syscall**。
    """
    try:
        if e.is_symlink():
            return True
        return bool(getattr(e.stat(follow_symlinks=False), "st_reparse_tag", 0))
    except OSError:
        return False


def is_junction(p: Path) -> bool:
    """NTFS junction / symlink 判定（`os.path.islink` 对 junction 返回 False —— 见模块 docstring）。"""
    try:
        if os.path.isjunction(p):                                  # type: ignore[attr-defined]
            return True
    except AttributeError:
        pass
    except OSError:
        return False
    try:
        return bool(getattr(os.lstat(p), "st_reparse_tag", 0))
    except OSError:
        return False


def count_subdirs(p: Path) -> dict:
    """**一层**数目录（不进子目录）。返回 {path, exists, dirs, junctions, error}。"""
    out = {"path": str(p), "exists": p.is_dir(), "dirs": 0, "junctions": 0, "error": None}
    if not out["exists"]:
        return out
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                out["dirs"] += 1
                if _entry_reparse(e):
                    out["junctions"] += 1
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def dir_bytes_ex(p: Path, cap: int | None = None) -> tuple:
    """递归体积（**跳过 junction**；入口也判）。返回 `(bytes, entries, truncated)`。

    `cap` = **条目数**上限（不是抽样！）：只为"病态目录不让门禁挂死"兜底。
    实测本机 `nt.scandir` 一次 43 µs（E: 盘 + 2.3 万个目录 = 1.26 s），所以
    `_state\\tmp` / `报告\\回测` 这种面必须有闸；超限时 `truncated=True` 且**读数改写成下界**
    （调用方必须把它显示出来 —— 见 `tmp_stats` / `reports_stats` 的 `bytes_lower_bound`）。
    """
    if not p.is_dir() or is_junction(p):
        return 0, 0, False
    total = 0
    entries = 0
    truncated = False
    stack = [p]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    entries += 1
                    if cap is not None and entries > cap:
                        truncated = True
                        stack.clear()
                        break
                    try:
                        if _entry_reparse(e):                   # scandir 缓存判定，不额外 stat
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            # `follow_symlinks=False` 用的是 scandir 缓存（0 syscall）；
                            # 缺省 `e.stat()` 会**再付一次 os.stat**。
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, entries, truncated


def dir_bytes(p: Path) -> int:
    """递归体积（**跳过 junction**；入口也判）。只用 `st_size`，不读内容。"""
    return dir_bytes_ex(p)[0]


#: 递归体积的**条目闸**（`_state\\tmp` / `报告\\回测` 两棵树）：**不是抽样**，
#: 只是不让病态目录把门禁挂死（当前实测 5.7 万 / 5.2 万条目 ⇒ 远未触闸）。
TREE_CAP = 150000


def scan_inputs(runs: Path, cap: int = MEASURE_CAP) -> dict:
    r"""枚举**全部** run，按 `metrics.json` 分两桶，量出 `inputs\` 的体积（DEF-20261027-02）。

    为什么改成"全量枚举 + 限量量体积"（旧实现是"抽样最近 20 个算均值"，已删）：
    旧口径的**分母会自己变** —— 新来一个空 run 目录就能把"囤数据"那个挤出窗口，
    同一现状 26 分钟内读出 49.91 MB(FAIL) 与 19.88 MB(WARN)。一个会自己变色的判据=没判据。

    现口径：
      · **分母 = 全部 run**（一层 `scandir`，478 个 = 毫秒级）⇒ 带 `inputs\` 的一个都不漏；
      · 每个 run 只做 2 次 `stat`（`inputs\` 在不在、`metrics.json` 在不在），**不递归**；
      · 体积递归只对**真的带 inputs** 的 run 做，且**限量 `cap` 个**（新→旧）；
      · 超限量时 `truncated=True` 并把 `measured / with_inputs` 一起报出来（**不许静默**）。
      · `inputs\` 为空（0 字节）= 没囤数据，不计入任何桶（老的"只算非空"口径保留）。

    返回：{runs_seen, with_inputs, empty_inputs, no_inputs, measured, cap, truncated,
           done:{n, max_mb, sum_mb, rows}, partial:{n, sum_gb, max_mb, rows}}
    """
    out = {"runs_seen": 0, "with_inputs": 0, "empty_inputs": 0, "no_inputs": 0,
           "measured": 0, "cap": cap, "truncated": False,
           "done": {"n": 0, "max_mb": 0.0, "sum_mb": 0.0, "rows": []},
           "partial": {"n": 0, "sum_gb": 0.0, "max_mb": 0.0, "rows": []}}
    if not runs.is_dir():
        return out
    try:
        names = sorted((e.name for e in os.scandir(runs) if e.is_dir(follow_symlinks=False)),
                       reverse=True)
    except OSError:
        return out
    out["runs_seen"] = len(names)
    for nm in names:
        d = runs / nm
        inp = d / "inputs"
        try:
            if not inp.is_dir():
                out["no_inputs"] += 1
                continue
        except OSError:
            out["no_inputs"] += 1
            continue
        out["with_inputs"] += 1
        if out["measured"] >= cap:
            out["truncated"] = True
            continue
        size = dir_bytes(inp)
        out["measured"] += 1
        if size <= 0:                       # 空夹具 run 不计入分母（t_cli_single_* 这类）
            out["empty_inputs"] += 1
            continue
        mb = round(size / 1e6, 2)
        try:
            done = any((d / mk).is_file() for mk in DONE_MARKERS)
        except OSError:
            done = False
        if done:
            b = out["done"]
            b["n"] += 1
            b["sum_mb"] = round(b["sum_mb"] + mb, 2)
            b["max_mb"] = max(b["max_mb"], mb)
            b["rows"].append((nm, mb))
        else:
            b = out["partial"]
            b["n"] += 1
            b["sum_gb"] = round(b["sum_gb"] + mb / 1000.0, 4)
            b["max_mb"] = max(b["max_mb"], mb)
            b["rows"].append((nm, mb))
    return out


def cache_stats(root: Path) -> dict:
    """`_cache\\mat` 总量（GB）。不存在 ⇒ exists=False（判 SKIP，不装作验过）。"""
    d = root / CACHE_DIR
    out = {"path": str(d), "exists": d.is_dir(), "gb": 0.0}
    if out["exists"]:
        out["gb"] = round(dir_bytes(d) / 1e9, 2)
    return out


def archive_stats(root: Path) -> dict:
    r"""**归档区总量**（GB）—— 「只增不减」的第三块面（2026-11-05 新增）。

    路径单一来源 = `scripts\v2\路径.py::ARCHIVE_ROOT`（**不在本文件写盘符字面量**：门禁「跨盘一致性」
    的 D1 棘轮对本文件登记的路径字面量数是 1，多一处即判红）；`ADATA_ARCHIVE_ROOT` 环境变量优先
    （自检夹具用，生产不设）。

    口径：`dir_bytes_ex(..., TREE_CAP)` 递归 `st_size`（只读元数据、跳过 junction、有条目闸）；
    触闸时 `truncated=True` ⇒ 读数改写成**下界**并显示出来（与 `_state\tmp` / `报告\回测` 同口径）。
    实测 2026-11-05：345.3 GB（十进制）/ 70,922 条目 / 走一遍 **1.2 s**（未触闸，闸 150,000）。

    ⚠️ 本函数**只读**：归档区怎么清、留多久属运维/老板决策，判据只负责「涨到多大有人知道」。
    """
    p = os.environ.get(ENV_ARCHIVE_ROOT, "").strip()
    out = {"path": "?", "exists": False, "gb": 0.0, "entries": 0, "truncated": False,
           "source": "env" if p else "路径.py", "error": None}
    if p:
        ap = Path(p)
    else:
        try:
            import sys as _sys
            _v2 = str(Path(__file__).resolve().parents[1])          # scripts\v2
            if _v2 not in _sys.path:
                _sys.path.insert(0, _v2)
            from 路径 import ARCHIVE_ROOT as _AR                     # noqa: PLC0415
            ap = Path(_AR)
        except Exception as e:                                       # noqa: BLE001
            out["source"] = "unavailable"
            out["error"] = f"{type(e).__name__}: {e}"
            return out
    out["path"] = str(ap)
    out["exists"] = ap.is_dir()
    if out["exists"]:
        b, n, tr = dir_bytes_ex(ap, TREE_CAP)
        out.update(gb=round(b / 1e9, 2), entries=n, truncated=tr)
    return out


def disk_stats(root: Path) -> dict:
    """仓所在盘的可用空间（GB）。"""
    anchor = root if root.exists() else Path(root.anchor or "E:/")
    try:
        u = shutil.disk_usage(str(anchor))
    except OSError as e:
        return {"path": str(anchor), "free_gb": -1.0, "total_gb": 0.0,
                "error": f"{type(e).__name__}: {e}"}
    return {"path": str(anchor), "free_gb": round(u.free / 1e9, 2),
            "total_gb": round(u.total / 1e9, 1), "error": None}


def misplaced_dirs(root: Path) -> list:
    """`工作区` 根一层的**已知误落点名**。junction（已归档到 G:）= 已修复 ⇒ 只登记不告警。"""
    ws = root / "工作区"
    found: list[dict] = []
    if not ws.is_dir():
        return found
    try:
        names = {e.name for e in os.scandir(ws)}
    except OSError:
        return found
    for nm in MISPLACED_NAMES:
        if nm in names:
            p = ws / nm
            found.append({"path": str(p), "junction": is_junction(p)})
    return found


def reports_stats(root: Path) -> dict:
    """`报告\\回测`（**正式产物区**）的 run 目录数 / 体量（DEF-20261103-12 的盲区）。

    为什么必须进判据：这是**证据区**（回测结论的可复现凭据），只增不减，而此前
    一条判据都不看它 ⇒ 磁盘水位给"PASS"的**假安心**（实测 2026-11-04：310 个策略 /
    5098 个 run / 8.84 GB，而判据的 rows 里一个字都没有）。

    口径：两层 `scandir`（`<策略>/<run>/`）+ `run.json` 存在性（**反向索引的同源**），
    体量递归 `st_size`（**只读元数据**，不读内容；实测 5098 目录 / 0.5 s）。

    🔴 **2026-11-18 口径修正（老板 21:17 批准「报告区按冷却归档到 G: + 原路径留 junction」的配套）**：
    `runs` 只数**实体目录**，junction（已归档到 G:）单独进 `archived`，**不参与阈值**。
    理由：junction 是链接、不占 E: 空间；把它算进"E: 报告区 run 数"会让归档永远清不掉这条红
    （实测归档 1,982 个 run 后目录数仍 6117）。`archived` 照常打印，**看得见、藏不了**；
    实体 run 增长仍然照判 ⇒ 这条修的是"链接被当成实体"的事实错误，**不是放宽**。
    """
    d = root / REPORT_DIR
    out = {"path": str(d), "exists": d.is_dir(), "strategies": 0, "runs": 0, "archived": 0,
           "with_run_json": 0, "bytes": 0, "gb": 0.0, "entries": 0, "truncated": False,
           "bytes_lower_bound": False, "error": None}
    if not out["exists"]:
        return out
    try:
        with os.scandir(d) as it:
            names = [e.name for e in it if e.is_dir(follow_symlinks=False)]
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["strategies"] = len(names)
    for st in names:
        sp = d / st
        try:
            with os.scandir(sp) as it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    if _entry_reparse(e):           # 已归档（junction）⇒ 不计入实体 run 数
                        out["archived"] += 1
                        continue
                    out["runs"] += 1
                    try:
                        if (Path(e.path) / "run.json").is_file():
                            out["with_run_json"] += 1
                    except OSError:
                        pass
        except OSError:
            continue
    out["bytes"], out["entries"], out["truncated"] = dir_bytes_ex(d, TREE_CAP)
    out["gb"] = round(out["bytes"] / 1e9, 2)
    out["bytes_lower_bound"] = bool(out["truncated"])
    return out


def tmp_stats(root: Path, days: float = 7.0) -> dict:
    """`_state\\tmp`（写盘临时区）的**项数 / 不可读项数 / >7 天项数 / 体量**（DEF-20261104-04 ②）。

    🔴 **核心口径：读不到也计数**。实测（2026-11-04）`_state\\tmp` 一层 **6554** 项，其中
    **306** 个目录 `os.scandir` 抛 `PermissionError`（ACL `Everyone:(I)(CI)(DENY)(DC)`，
    当前用户 `WORKSTATION\\<用户名>` 不在 ACL 里）⇒ `Get-ChildItem -Recurse` / `du` / `os.walk`
    对它们**全部静默跳过**，所以任何"洁净度"判据都报不出这块空间。
    本函数逐目录 `try/except`：**能读的进体积、读不到的进 `unreadable` 并点名** ——
    `bytes_gb` 因此是**下界**（显式标注 `bytes_lower_bound=True`），不许当真实体量。

    另：`older` 用 mtime 判（`e.stat()` 对 ACL-拒锁**仍可读** —— 实测 81 项 >7 天且 stat 成功，
    但它们**删不掉**：`rmtree` 会先要 listdir。所以"删不掉"这件事归 `门禁.py::_sweep_safe_tmp`
    的 `failed` 计数报，本判据只负责"有多大、看不见多少"）。
    """
    d = root / TMP_DIR
    out = {"path": str(d), "exists": d.is_dir(), "items": 0, "unreadable": 0,
           "older": 0, "older_unreadable": 0, "older_denied": 0, "bytes": 0, "gb": 0.0,
           "entries": 0, "truncated": False, "bytes_lower_bound": True,
           "unreadable_names": [], "older_denied_names": [], "error": None}
    if not out["exists"]:
        return out
    cutoff = time.time() - float(days) * 86400
    try:
        with os.scandir(d) as it:
            entries = list(it)
    except OSError as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["items"] = len(entries)
    for e in entries:
        is_old = False
        try:
            st = e.stat(follow_symlinks=False)          # stat 不要求 listdir 权限
            is_old = st.st_mtime <= cutoff
        except OSError:
            # stat 都读不到 ⇒ 新旧不知道 ⇒ **按"可能很旧"计**，不许当新的放过
            out["older_unreadable"] += 1
            is_old = True
        if is_old:
            out["older"] += 1
        try:
            if e.is_dir(follow_symlinks=False):
                with os.scandir(e.path) as sub:        # 只是"能不能进去看一眼"
                    next(iter(sub), None)
        except PermissionError:
            out["unreadable"] += 1
            if len(out["unreadable_names"]) < 5:
                out["unreadable_names"].append(e.name)
            if is_old:                                  # 旧的 + 读不进去 = **必然删不掉**
                out["older_denied"] += 1
                if len(out["older_denied_names"]) < 5:
                    out["older_denied_names"].append(e.name)
        except OSError:
            pass
    # 体积：`dir_bytes_ex` 对读不到的目录 `continue` ⇒ 结果本身是**下界**；
    # 再加"条目闸截断"这一种下界原因 ⇒ `bytes_lower_bound` 两种任一成立都是 True。
    out["bytes"], out["entries"], out["truncated"] = dir_bytes_ex(d, TREE_CAP)
    out["gb"] = round(out["bytes"] / 1e9, 2)
    out["bytes_lower_bound"] = bool(out["truncated"] or out["unreadable"] or out["older_unreadable"])
    return out


def _load_runs_lifecycle():
    """按**文件路径**载入 `apps\\strategy\\runs_lifecycle.py`（回收口径的**唯一来源**）。

    为什么不 `from strategy import runs_lifecycle`：那会先执行 `strategy\\__init__.py`
    （ctx/loader/runner）⇒ 实测 **872 ms**；按路径载入 **21 ms**，而门禁每轮都要跑本判据。
    为什么不在这里重写一份 plan()：**回收口径只许有一个**（`runs_lifecycle.plan()` 已被
    CLI `runs prune`、`auto_gc`、`tests/test_runs_lifecycle.py` 共用）——
    判据侧另写一份必然漂移成"判据说能删、工具说不能"（正是 DEF-20261103-01 的形态）。
    """
    import importlib.util

    p = ROOT / "apps" / "strategy" / "runs_lifecycle.py"
    spec = importlib.util.spec_from_file_location("_adata_runs_lifecycle", str(p))
    if spec is None or spec.loader is None:              # pragma: no cover
        raise ImportError(f"载入不了 {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def reclaim_stats(runs: Path, windows: tuple = RECLAIM_WINDOWS, **plan_kw) -> dict:
    """`工作区\\回测\\runs` 的**可回收量**（**只读**：调 `plan()`，一个字节都不动）。

    DEF-20261104-03 ③ / DEF-20261103-01 ③ 的验收面：**目录数必须与可回收量同屏**，
    否则"红"永远不可执行（实测默认策略恒 0 候选：1000 个 run 全部 < 7 天，
    再被 `keep_last=20` 与 `protect_hours=24` 各吃掉一截 ⇒ 20+149+831=1000，**全保护**）。

    返回：{ok, error, dirs, default:{candidates,gb,skipped_by_reason},
           ladder:[{older_than_days,candidates,gb,skipped_by_reason}], advice, ms}
    `ok=False` ⇒ 判据必须报 SKIP/WARN 而**不许**当成"0 可回收"（读不到 ≠ 没有）。
    `plan_kw` **只给自检用**（夹具里 `keep_last=0` 才测得到"分桶语义"）：
    生产调用恒用默认保留策略 —— 本判据不替老板决定保留口径。
    """
    import time as _t

    t0 = _t.time()
    out: dict = {"ok": False, "error": None, "dirs": 0, "default": None, "ladder": [],
                 "advice": "", "ms": 0.0, "n_marker": 0, "index_needed": False,
                 "n_success": 0, "n_no_report": 0, "n_unknown": 0}
    try:
        rl = _load_runs_lifecycle()
        # 🔴 **不在这里重写分诊**：`runs_lifecycle.triage()` 是唯一实现（CLI 与判据共用），
        #    否则必然漂移成"判据说能删、工具说不能"——那正是 DEF-20261103-01 的形态。
        tri = rl.triage(root=str(runs), windows=tuple(windows), **plan_kw)
        out.update(dirs=tri.get("dirs") or 0, default=tri.get("default"),
                   ladder=tri.get("ladder") or [], advice=tri.get("advice") or "",
                   n_marker=tri.get("n_marker") or 0,
                   n_success=tri.get("n_success") or 0,
                   n_no_report=tri.get("n_success_no_report") or 0,
                   n_unknown=tri.get("n_unknown") or 0,
                   index_needed=bool(tri.get("index_needed")))
        if tri.get("error"):
            out["error"] = tri["error"]
        else:
            out["ok"] = True
    except Exception as e:                                # noqa: BLE001 —— 判据不许因它崩
        out["error"] = f"{type(e).__name__}: {e}"
    out["ms"] = round((_t.time() - t0) * 1000, 1)
    return out


def archive_plan_stats(root: Path, ledger: Path | None = None) -> dict:
    """读 `runs-archive-plan` 的**最近一条**计划读数（只读）。

    为什么（DEF-20261204-03 ③）：`runs归档计划.py` 每晚把 `runs prune --plan` 的
    「候选数 / 可回收 MB / 总目录 / 跳过理由」落 jsonl，但**没有判据在读数** ⇒
    计划步漏跑、自报失败、或「默认 0 候选、1 天窗 559 个」这种入口读数都只能靠人肉发现。
    本函数只读最后一行；读不到/解析失败 ⇒ `ok=False`（判据报 WARN/SKIP，不当 0 候选）。
    """
    p = Path(ledger) if ledger else (Path(root) / ARCHIVE_PLAN_LEDGER)
    out: dict = {"ok": False, "error": None, "path": str(p), "at": None, "age_h": None,
                 "candidates": None, "reclaim_mb": None, "runs_total": None,
                 "skipped_by_reason": {}}
    try:
        if not p.is_file():
            out["error"] = f"台账不存在：{p}"
            return out
        last = ""
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if ln.strip():
                    last = ln.strip()
        if not last:
            out["error"] = "台账为空（计划步没写过一条）"
            return out
        rec = json.loads(last)
        if not isinstance(rec, dict):
            out["error"] = "最后一行不是 JSON 对象"
            return out
        out.update(ok=bool(rec.get("ok")), at=rec.get("at"),
                   candidates=rec.get("candidates"), reclaim_mb=rec.get("reclaim_mb"),
                   runs_total=rec.get("runs_total"),
                   skipped_by_reason=rec.get("skipped_by_reason") or {},
                   error=rec.get("error"))
        try:
            out["age_h"] = round(
                (datetime.now() - datetime.fromisoformat(str(rec.get("at")))).total_seconds()
                / 3600.0, 1)
        except Exception:                                          # noqa: BLE001
            out["age_h"] = None
        return out
    except Exception as e:                                         # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out


def collect(root: Path) -> dict:
    """采全部事实（**只读元数据**）。"""
    runs = root / RUNS_DIR
    return {
        "root": str(root),
        "runs": count_subdirs(runs),
        "inputs": scan_inputs(runs),
        "reclaim": reclaim_stats(runs),
        "archive_plan": archive_plan_stats(root),
        "reports": reports_stats(root),
        "tmp": tmp_stats(root),
        "cache": cache_stats(root),
        "archive": archive_stats(root),
        "disk": disk_stats(root),
        "misplaced": misplaced_dirs(root),
    }


def judge_runs_scale(dirs: int, completed: int) -> tuple[str, str]:
    """**runs 规模判据**（2026-12-01 改口径，DEF-20261103-01 ③ / 老板批 A）→ `(verdict, row_note)`。

    🔴 判的是**已完成 run 数**（`runs_lifecycle` 的 marker 口径：`reclaim.n_success`），
    **不是**总目录数。为什么（实测，2026-12-01）：
      · 总目录里有一部分是**按设计保留**的（失败 run 的 `inputs\\` 是唯一副本 ⇒ `protected_no_artifact`；
        无正式产物的 run ⇒ `protected_no_report`）。972 个里这类占 340+ ⇒ **数总目录必然恒红**
        （长期恒红 = 判据腐烂，训练人忽略告警）；
      · 已完成 run 才是"该归档没归档"的信号：它 > 600 说明 `runs prune` 没跟上。
    ⚠️ 阈值**一个都没动**（仍是 `RUNS_WARN=300 / RUNS_FAIL=600`），只把被数的对象换掉；
    `dirs` 降为**信息行**继续展示（不判红）。
    """
    n = int(completed or 0)
    if n > RUNS_FAIL:
        return "FAIL", (f"已完成 run **{n}** 个 > {RUNS_FAIL} ⇒ 回测中间件失控"
                        f"（总目录 {dirs}，其中失败/无报告 run 按设计保留，不计入）")
    if n > RUNS_WARN:
        return "WARN", (f"已完成 run **{n}** 个 > {RUNS_WARN}（硬线 {RUNS_FAIL}；总目录 {dirs}）⇒ 该 prune 了")
    return "PASS", f"已完成 run {n} 个（总目录 {dirs}）"


def judge(facts: dict) -> dict:
    """判读（**纯函数**，自检直接喂合成事实）。返回 {verdict, fails, warns, skips, rows}。"""
    fails: list[str] = []
    warns: list[str] = []
    skips: list[str] = []
    rows: list[tuple[str, str, str, str]] = []          # (指标, 读数, 阈值, PASS/WARN/FAIL/SKIP)

    # ① runs 规模 —— **判「已完成 run 数」**（2026-12-01 改口径，DEF-20261103-01 ③ / 老板批 A）。
    #    总目录数降为**信息行**：失败/无报告 run 是**按设计保留**的（inputs 是唯一副本），
    #    数它必然恒红 ⇒ 判据腐烂。判据本体见 `judge_runs_scale()`（纯函数，自检直接喂合成值）。
    r = facts.get("runs") or {}
    _rc0 = facts.get("reclaim") or {}
    if r.get("error"):
        fails.append(f"`{RUNS_DIR}` 数不出来：{r['error']}（读不到 ≠ 没膨胀）")
        rows.append(("runs 总目录数", "读取失败", "不判红（信息行）", "FAIL"))
    else:
        n = int(r.get("dirs") or 0)
        rows.append(("runs 总目录数",
                     str(n) if r.get("exists") else "目录不存在",
                     "不判红（**信息行**；判据 = 下一行「已完成 run 数」）",
                     "SKIP" if not r.get("exists") else "PASS"))
        if not r.get("exists"):
            skips.append(f"`{RUNS_DIR}` 不存在（没跑过回测？）—— 本项没验")
    _done = _rc0.get("n_success")
    # 超线量 = 已完成 run − 硬线 600（>0 才需要收）；同屏进「可回收量 / 归档计划」两行。
    _over = max(0, int(_done) - RUNS_FAIL) if isinstance(_done, int) else None
    if isinstance(_done, int):
        v, _why = judge_runs_scale(int(r.get("dirs") or 0), _done)
        rows.append(("已完成 run 数", f"{_done}（总目录 {r.get('dirs')}）",
                     f"> {RUNS_WARN} / > {RUNS_FAIL}", v))
        if v == "FAIL":
            fails.append(_why + f"（**能收多少见下一行「runs 可回收量」**；入口："
                                f"`{PRUNE_FULL}` / `工作区归档.py --plan`）")
        elif v == "WARN":
            warns.append(_why + f"（入口：`{PRUNE_FULL}`）")
    elif r.get("exists"):
        rows.append(("已完成 run 数", "读不出来", f"> {RUNS_WARN} / > {RUNS_FAIL}", "SKIP"))
        skips.append("runs 已完成数没验成（`runs_lifecycle` 不可用）—— 不许当 0 报绿；"
                     f"按 `{PRUNE_FULL}` 手查")

    # ①b **可回收量**（2026-11-04，DEF-20261104-03 ③ / DEF-20261103-01 ③）：
    #     为什么必须与目录数**同屏**：实测默认策略恒 0 候选（1000 个 run 全部 < 7 天 +
    #     keep_last=20 + protect_hours=24 ⇒ 全保护）⇒ 只报"1000 > 600"的红是**不可执行**的，
    #     长期恒红会训练人忽略告警。这一行把"能删多少、为什么现在删不了"直接摆出来。
    rc = facts.get("reclaim") or {}
    if not rc or not rc.get("ok"):
        rows.append(("runs 可回收量", f"读不出来：{rc.get('error') or '未采集'}",
                     "不判红（**信息行**；读不到 ≠ 没东西可回收）", "SKIP"))
        skips.append(f"runs 可回收量没验成（{rc.get('error') or '未采集'}）—— "
                     f"按 `{PRUNE_FULL}` 手查")
    else:
        _d = rc.get("default") or {}
        _lad = [x for x in (rc.get("ladder") or []) if x.get("candidates")]
        _lad_s = "；".join(f"{x['older_than_days']:g} 天窗 ⇒ {x['candidates']} 个 / {x['gb']} GB"
                          for x in _lad[:2]) or "1/3/7 天窗都 0 候选"
        rows.append(("runs 可回收量",
                     f"默认 {_d.get('candidates', 0)} 个 / {_d.get('gb', 0)} GB"
                     f"（跳过 {'／'.join(f'{k}={v}' for k, v in sorted((_d.get('skipped_by_reason') or {}).items())) or '无'}）"
                     f" · 探针：{_lad_s}"
                     + (f" · 超线量 {_over} 个（已完成 − {RUNS_FAIL}）" if _over else "")
                     + f" · 三桶：完成 {rc.get('n_success', 0)} / 无报告 {rc.get('n_no_report', 0)}"
                     f" / 无 marker {rc.get('n_unknown', 0)}",
                     "不判红（**信息行**：红由「已完成 run 数」判）", "PASS"))
        _why = rc.get("advice") or ""
        if not _d.get("candidates") and int(rc.get("n_success") or 0) > RUNS_FAIL:
            warns.append(f"已完成 run 数多（{rc.get('n_success')} 个；总目录 {rc.get('dirs')}）"
                         f"但默认策略可回收 0 个 ⇒ {_why}。"
                         f"⚠️ 处置要老板拍板（删数据），判据侧只给读数与命令")

    # ①c **runs-archive-plan 的计划读数接进判据**（2026-12-20，DEF-20261204-03 ③ 防复发）：
    #    `runs归档计划.py` 每晚 02:20 落一行「候选 / 可回收 MB / 跳过理由」，但此前**没有判据读它**
    #    ⇒ 计划步漏跑、自报失败、「默认 0 候选而 1 天窗 559 个」只能靠人肉发现。
    #    现在：① 同屏「默认候选 / 窗口候选 / 超线量」（超线量已进上一行）；② 计划档陈旧/自报失败 ⇒ WARN；
    #         ③ 默认候选 < 超线量 ⇒ 点名「默认入口不够，需窗口档」（不改保留口径 —— 那是老板拍板面）。
    plan = facts.get("archive_plan") or {}
    _win_c = None
    if rc.get("ok"):
        _lad0 = [x for x in (rc.get("ladder") or []) if isinstance(x, dict)]
        if _lad0:
            _win_c = int(_lad0[0].get("candidates") or 0)
    if not plan:
        rows.append(("runs 归档计划（runs-archive-plan）", "未采集",
                     "不判红（**信息行**）", "SKIP"))
    elif plan.get("error") or plan.get("ok") is False or not plan.get("at"):
        rows.append(("runs 归档计划（runs-archive-plan）",
                     f"读不出来/最近一次自报失败：{plan.get('error') or 'ok=false'}",
                     f"陈旧线 {ARCHIVE_PLAN_STALE_H:g}h（每晚 02:20）", "WARN"))
        warns.append(f"runs-archive-plan 计划读数不可用（{plan.get('error') or 'ok=false'}）"
                     f"⇒ 计划步可能漏跑/失败，归档入口的候选数没有判据在看")
    else:
        _age = plan.get("age_h")
        _stale = _age is not None and float(_age) > ARCHIVE_PLAN_STALE_H
        _pc = plan.get("candidates")
        rows.append((
            "runs 归档计划（runs-archive-plan）",
            f"最近 {plan.get('at')}（{_age}h 前）· 候选 {_pc} 个 / {plan.get('reclaim_mb')} MB"
            f" / 总目录 {plan.get('runs_total')}"
            f" · 窗口候选 {_win_c if _win_c is not None else '?'} 个（1 天窗）"
            f" · 超线量 {_over if _over is not None else '?'} 个",
            f"陈旧线 {ARCHIVE_PLAN_STALE_H:g}h（每晚 02:20）", "WARN" if _stale else "PASS"))
        if _stale:
            warns.append(f"runs-archive-plan 读数已 {_age}h 未更新（> {ARCHIVE_PLAN_STALE_H:g}h，"
                         f"每晚 02:20 一次）⇒ 计划步漏跑/调度停摆")
        if (_over and isinstance(_pc, int) and _pc < _over):
            warns.append(
                f"runs 归档计划：默认候选 {_pc} 个 < 超线量 {_over} 个"
                f"（已完成 {_done} − {RUNS_FAIL}）⇒ 默认入口不足以收回 600 线以内"
                + (f"；1 天窗候选 {_win_c} 个" if _win_c is not None else "")
                + "（窗口档/保留口径是老板拍板面，判据只给读数）")

    # ② run 的 inputs 体积 —— **两个桶**（DEF-20261027-02；阈值一个都没动）
    #    已完成（有 metrics.json）：成功路径该 prune ⇒ 用**最大**判，> 40 MB 即 FAIL（比旧"均值"更严）；
    #    未完成（无 metrics.json）：留原始件是刻意的 ⇒ 单 run 体积只到 WARN，个数/总量才升 FAIL。
    i = facts.get("inputs") or {}
    dn = (i.get("done") or {}).get("n", 0)
    pt = (i.get("partial") or {}).get("n", 0)
    n_in = int(dn) + int(pt)
    if n_in == 0:
        rows.append(("run inputs 体积", f"无带 inputs 的 run（枚举 {i.get('runs_seen', 0)} 个 run）",
                     f"已完成 > {DONE_MB_FAIL} MB / 未完成 个数 > {PARTIAL_N_WARN} 个 / 总量 > {PARTIAL_GB_WARN} GB",
                     "SKIP"))
        skips.append(f"没有带 `inputs\\` 的 run（枚举了 {i.get('runs_seen', 0)} 个）—— 单 run 体积**没验**")
    else:
        _dd = i.get("done") or {}
        _pp = i.get("partial") or {}
        dmax = float(_dd.get("max_mb") or 0.0)
        pn, pg, pmax = int(_pp.get("n") or 0), float(_pp.get("sum_gb") or 0.0), float(_pp.get("max_mb") or 0.0)
        # 已完成桶
        if dn:
            v = "FAIL" if dmax > DONE_MB_FAIL else ("WARN" if dmax > DONE_MB_WARN else "PASS")
            rows.append(("已完成 run 的 inputs 最大", f"{dmax} MB（{dn} 个已完成 run）",
                         f"> {DONE_MB_WARN} / > {DONE_MB_FAIL} MB", v))
            if v == "FAIL":
                fails.append(f"{dn} 个**已完成** run 的 `inputs\\` 最大 {dmax} MB > {DONE_MB_FAIL} MB"
                             f" ⇒ 成功路径的 prune 没生效（DEF-20261026-17；该走物化缓存，别每 run 存一份）")
            elif v == "WARN":
                warns.append(f"已完成 run 的 `inputs\\` 最大 {dmax} MB > {DONE_MB_WARN} MB"
                             f"（硬线 {DONE_MB_FAIL} MB）—— prune 之后本该是 0")
        else:
            rows.append(("已完成 run 的 inputs 最大", f"无已完成 run（{i.get('runs_seen', 0)} 个 run 都没终态标记）",
                         f"> {DONE_MB_WARN} / > {DONE_MB_FAIL} MB", "SKIP"))
        # 未完成桶（单 run 体积只到 WARN；个数/总量可升 FAIL）
        if pn:
            v = "FAIL" if (pn > PARTIAL_N_FAIL or pg > PARTIAL_GB_FAIL) else (
                "WARN" if (pn > PARTIAL_N_WARN or pg > PARTIAL_GB_WARN or pmax > INPUT_MB_WARN) else "PASS")
            rows.append(("未完成 run 的 inputs", f"{pn} 个 / {round(pg, 2)} GB / 单 run 最大 {pmax} MB",
                         f"个数 > {PARTIAL_N_WARN}/>{PARTIAL_N_FAIL} · 总量 > {PARTIAL_GB_WARN}/{PARTIAL_GB_FAIL} GB"
                         f" · 单 run > {INPUT_MB_WARN} MB", v))
            if v == "FAIL":
                fails.append(f"**未完成** run 带 `inputs\\` 的 {pn} 个 / {round(pg, 2)} GB"
                             f"（硬线 {PARTIAL_N_FAIL} 个 / {PARTIAL_GB_FAIL} GB）⇒ 中断 run 的原始件没有 TTL"
                             f"（入口：`{PRUNE_FULL}` / `工作区归档.py --plan`）")
            elif v == "WARN":
                warns.append(f"未完成 run 带 `inputs\\` 的 {pn} 个 / {round(pg, 2)} GB / 单 run 最大 {pmax} MB"
                             f"（硬线 {PARTIAL_N_FAIL} 个 / {PARTIAL_GB_FAIL} GB）—— 保留是刻意的，但**没有 TTL**")
        if i.get("truncated"):
            warns.append(f"带 `inputs\\` 的 run {i.get('with_inputs', 0)} 个 > 量体积上限 {i.get('cap')} 个"
                         f"（只量了最新的 {i.get('measured')} 个）—— 读数只覆盖较新的一批，别当全量")

    # ③ `报告\回测` —— **正式产物区**（2026-11-04 新增，DEF-20261103-12）
    #    为什么：这是"证据区"（回测结论的可复现凭据），只增不减，而此前**一条判据都不看它**
    #    ⇒ 判据给 PASS 的假安心（实测 310 策略 / 5098 个 run / 8.84 GB）。
    #    阈值按缺陷单建议"先只 WARN"：正式产物不能像临时区那样删，所以 FAIL 线设在 2 倍处。
    rp = facts.get("reports") or {}
    if not rp.get("exists"):
        rows.append(("报告\\回测 目录", "目录不存在（没落过正式产物？）",
                     f"run 数 > {REPORT_RUNS_WARN} / > {REPORT_RUNS_FAIL} · > {REPORT_GB_WARN} / > {REPORT_GB_FAIL} GB",
                     "SKIP"))
        skips.append("`报告\\回测` 不存在 —— 正式产物区本项没验")
    else:
        rn, r_gb = int(rp.get("runs") or 0), float(rp.get("gb") or 0.0)
        arc = int(rp.get("archived") or 0)
        v = "FAIL" if (rn > REPORT_RUNS_FAIL or r_gb > REPORT_GB_FAIL) else (
            "WARN" if (rn > REPORT_RUNS_WARN or r_gb > REPORT_GB_WARN) else "PASS")
        rows.append(("报告\\回测 run 数/体量",
                     f"{rn} 个实体 run（{rp.get('strategies')} 策略 / {rp.get('with_run_json')} 有 run.json）"
                     f"{f' + {arc} 个已归档 junction（G:）' if arc else ''}"
                     f" / {r_gb} GB",
                     f"> {REPORT_RUNS_WARN} / > {REPORT_RUNS_FAIL} 个 · > {REPORT_GB_WARN} / > {REPORT_GB_FAIL} GB",
                     v))
        if v == "FAIL":
            fails.append(f"`报告\\回测` {rn} 个 run / {r_gb} GB 超硬线（{REPORT_RUNS_FAIL} 个 / "
                         f"{REPORT_GB_FAIL} GB）⇒ 正式产物区的保留策略必须定下来"
                         f"（**证据区，不许按临时区删**：先归档到 G: 再删，入口 `工作区归档.py --plan`）")
        elif v == "WARN":
            warns.append(f"`报告\\回测` {rn} 个 run / {r_gb} GB > WARN 线（{REPORT_RUNS_WARN} 个 / "
                         f"{REPORT_GB_WARN} GB，硬线 {REPORT_RUNS_FAIL} 个 / {REPORT_GB_FAIL} GB）"
                         f" ⇒ **看得见**了，回收口径要老板定（证据区只增不减）")

    # ④ `_state\tmp` —— 写盘临时区（2026-11-04 新增，DEF-20261104-04 ② / DEF-20261103-14 ③）
    #    🔴 两条读数必须都在：**体量**（下界）+ **不可读项数**（读不到 = 不可审计空间，
    #    任何 `os.walk`/`du`/洁净度判据都静默跳过它们；实测 306 个 ACL 拒锁目录）。
    tp = facts.get("tmp") or {}
    if not tp.get("exists"):
        rows.append(("_state\\tmp 体量", "目录不存在",
                     f"> {TMP_GB_WARN} / > {TMP_GB_FAIL} GB", "SKIP"))
        skips.append("`_state\\tmp` 不存在 —— 临时区体量本项没验")
    else:
        t_gb = float(tp.get("gb") or 0.0)
        lb = "（下界）" if tp.get("bytes_lower_bound") else ""
        v = "FAIL" if t_gb > TMP_GB_FAIL else ("WARN" if t_gb > TMP_GB_WARN else "PASS")
        rows.append(("_state\\tmp 体量", f"{t_gb} GB{lb}（{tp.get('items')} 项 / >7 天 {tp.get('older')}）",
                     f"> {TMP_GB_WARN} / > {TMP_GB_FAIL} GB（只统计读得到的）", v))
        if v == "FAIL":
            fails.append(f"`_state\\tmp` {t_gb} GB{lb} > {TMP_GB_FAIL} GB ⇒ 写盘临时区没有收敛"
                         f"（回收口 = `门禁.py::_sweep_safe_tmp`，7 天 TTL；删不掉的会报 `failed`）")
        elif v == "WARN":
            warns.append(f"`_state\\tmp` {t_gb} GB{lb} > {TMP_GB_WARN} GB（硬线 {TMP_GB_FAIL} GB）"
                         f" —— 稳态不该这么大，看看是不是有域在自己的 `mkdtemp()` 里囤东西")
        unr, un = int(tp.get("unreadable") or 0), int(tp.get("older_unreadable") or 0)
        _names = "、".join(tp.get("unreadable_names") or [])
        vu = "WARN" if unr >= TMP_UNREADABLE_WARN else "PASS"
        rows.append(("_state\\tmp 不可读项", f"{unr} 个（scandir 被拒）"
                     + (f"；点名：{_names}" if _names else "")
                     + (f"；mtime 都读不到 {un} 个" if un else ""),
                     f">= {TMP_UNREADABLE_WARN} 即 WARN（**读不到 ≠ 干净**）", vu))
        if vu == "WARN":
            warns.append(f"`_state\\tmp` 有 {unr} 个目录**读不进去**（ACL 拒绝，实测形如 "
                         f"`Everyone:(I)(CI)(DENY)(DC)`；{_names}）⇒ 它们既算不进体积也删不掉"
                         f"（`门禁.py` 的 `_sweep_safe_tmp` 会报 `failed`），属**不可审计空间**。"
                         f"清理需人改 ACL（命令见 `工作区\\磁盘洁净_20261104\\修复报告.md`）")
        ti = int(tp.get("items") or 0)
        if ti > TMP_ITEMS_FAIL:
            fails.append(f"`_state\\tmp` 一层 {ti} 项 > {TMP_ITEMS_FAIL} ⇒ 临时区项数失控"
                         f"（不是体积问题，是条目数问题：`mkdtemp` 只增不删）")
        elif ti > TMP_ITEMS_WARN:
            warns.append(f"`_state\\tmp` 一层 {ti} 项 > {TMP_ITEMS_WARN}（硬线 {TMP_ITEMS_FAIL}）")
        # 🔴 ④b「>7 天残留数」（2026-11-04，DEF-20261103-14 ③）：**7 天 TTL 承诺"应为 0"**。
        #    判 WARN 而不是 FAIL：实测 82 个残留**全部**因 ACL/属主（非当前用户）删不掉，
        #    不是"判据松"，是"修它要管理员权限"——判红会让**每一轮门禁都红**，
        #    正是本仓反复治的"恒红 ⇒ 训练人忽略告警"。所以：报数 + 点名 + 给归因与处置命令。
        od = int(tp.get("older") or 0)
        od_denied = int(tp.get("older_denied") or 0)
        _od_names = "、".join(tp.get("older_denied_names") or [])
        rows.append(("_state\\tmp >7 天残留", f"{od} 个" + (f"（其中不可读=必删不掉 {od_denied} 个"
                                                          f"{'：' + _od_names if _od_names else ''}）"
                                                          if od_denied else ""),
                     "7 天 TTL 的承诺 = 0；删不掉的要给清单与原因", "WARN" if od else "PASS"))
        if od:
            warns.append(f"`_state\\tmp` 有 **{od} 个 >7 天残留**本该被 7 天 TTL 收掉却没被收"
                         f"（其中 {od_denied} 个连 listdir 都被拒 ⇒ **必然删不掉**，点名："
                         f"{_od_names or '—'}）。归因与「回收/失败」两个数见 `门禁.py` 启动行"
                         f"（`_sweep_safe_tmp`：**成功才 +1、失败单独计数**）；"
                         f"处置需管理员 `takeown` + `icacls /reset`（命令见 "
                         f"`工作区\\磁盘洁净_20261104\\修复报告.md` §2.3）")

    # ⑤ `_cache\mat` 总量
    c = facts.get("cache") or {}
    if not c.get("exists"):
        rows.append(("_cache\\mat 总量", "目录不存在（P1 未落地）",
                     f"> {CACHE_GB_WARN} / > {CACHE_GB_FAIL} GB", "SKIP"))
        skips.append("`_cache\\mat` 不存在（物化缓存是 P1 计划，尚未落地）—— 本项没验")
    else:
        gb = float(c.get("gb") or 0.0)
        v = "FAIL" if gb > CACHE_GB_FAIL else ("WARN" if gb > CACHE_GB_WARN else "PASS")
        rows.append(("_cache\\mat 总量", f"{gb} GB", f"> {CACHE_GB_WARN} / > {CACHE_GB_FAIL} GB", v))
        if v == "FAIL":
            fails.append(f"`_cache\\mat` {gb} GB > {CACHE_GB_FAIL} GB ⇒ 缓存该 prune 了")
        elif v == "WARN":
            warns.append(f"`_cache\\mat` {gb} GB > {CACHE_GB_WARN} GB（硬线 {CACHE_GB_FAIL} GB）")

    # ⑤b **归档区总量**（2026-11-05 新增）：`runs prune --apply` 与 `工作区归档.py` 都往这里搬，
    #     此前**没有任何判据**看它 ⇒ 只增不减（实测已 345.3 GB）。只报水位、不删东西：
    #     归档保留窗是运维/老板决策，判据的职责是「涨到多大有人知道」。
    a = facts.get("archive") or {}
    _ath = f"> {ARCHIVE_GB_WARN} / > {ARCHIVE_GB_FAIL} GB"
    if a.get("error"):
        rows.append(("归档区总量", f"读不出来：{a['error']}", _ath, "SKIP"))
        skips.append(f"归档区总量读不出来（{a['error']}）—— 本项没验（读不到 ≠ 没涨）")
    elif not a.get("exists"):
        rows.append(("归档区总量", "归档区不存在（未配/未归档过）", _ath, "SKIP"))
        skips.append(f"归档区 `{a.get('path')}` 不存在 —— 本项没验")
    else:
        gb = float(a.get("gb") or 0.0)
        v = "FAIL" if gb > ARCHIVE_GB_FAIL else ("WARN" if gb > ARCHIVE_GB_WARN else "PASS")
        lb = "（下界：条目超闸）" if a.get("truncated") else ""
        rows.append(("归档区总量", f"{gb} GB{lb} / {a.get('entries')} 条目", _ath, v))
        if v == "FAIL":
            fails.append(f"归档区（`路径.py::ARCHIVE_ROOT`）{gb} GB > {ARCHIVE_GB_FAIL} GB ⇒ 只增不减已到硬线；"
                         f"保留窗属运维决策：先看 `工作区归档.py --plan` 与 `回测runs_gc_*` 的 `_台账.jsonl`"
                         f"（本判据只报水位、不删任何东西）")
        elif v == "WARN":
            warns.append(f"归档区（`路径.py::ARCHIVE_ROOT`）{gb} GB > {ARCHIVE_GB_WARN} GB（硬线 "
                         f"{ARCHIVE_GB_FAIL} GB）⇒ 归档只增不减已成规模，**保留窗该由老板定**；"
                         f"复查入口 `工作区归档.py --plan`（只出计划不动盘）")

    # ⑥ 盘可用
    d = facts.get("disk") or {}
    if d.get("error") or float(d.get("free_gb") or -1) < 0:
        fails.append(f"盘可用空间读不出来（{d.get('path')}）：{d.get('error')}（读不到 ≠ 空间够）")
        rows.append(("盘可用", "读取失败", f"< {FREE_GB_WARN} / < {FREE_GB_FAIL} GB", "FAIL"))
    else:
        free = float(d.get("free_gb") or 0.0)
        v = "FAIL" if free < FREE_GB_FAIL else ("WARN" if free < FREE_GB_WARN else "PASS")
        rows.append(("盘可用", f"{free} GB / {d.get('total_gb')} GB（{d.get('path')}）",
                     f"< {FREE_GB_WARN} / < {FREE_GB_FAIL} GB", v))
        if v == "FAIL":
            fails.append(f"{d.get('path')} 只剩 {free} GB < {FREE_GB_FAIL} GB ⇒ 日更与备份都会被打断")
        elif v == "WARN":
            warns.append(f"{d.get('path')} 只剩 {free} GB < {FREE_GB_WARN} GB（硬线 {FREE_GB_FAIL} GB）")

    # ⑦ 误落点名
    mis = [m for m in (facts.get("misplaced") or []) if not m.get("junction")]
    if mis:
        warns.append(f"`工作区` 根出现**误落**条目 {len(mis)} 个："
                     + ", ".join(Path(m["path"]).name for m in mis[:6])
                     + " —— 回测落点应是 `工作区\\回测\\runs`（多/少一层目录 = 归档与清理都找不到它）")
        rows.append(("工作区误落目录", f"{len(mis)} 个（未归档）", "存在即 WARN", "WARN"))
    else:
        arch = [m for m in (facts.get("misplaced") or []) if m.get("junction")]
        rows.append(("工作区误落目录", f"{len(arch)} 个已归档（junction）" if arch else "无",
                     "存在即 WARN", "PASS"))

    verdict = "FAIL" if fails else ("WARN" if warns else ("SKIP" if skips else "PASS"))
    return {"verdict": verdict, "fails": fails, "warns": warns, "skips": skips, "rows": rows}


def _self_test() -> int:
    """判据自证：**阈值两侧各一例**（真目录树 3 例 + 纯函数 14 例）。

    真目录树只测"数目录 / 分桶"这两项（造 601 个空目录 ≈ 0.05s；其余靠合成事实，
    否则要在临时盘上造 250 GB 缓存 —— 判据自检不许自己变成事故源）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), "" if ok else detail))

    def _inp(**kw) -> dict:
        """合成一份 `scan_inputs()` 的返回（默认：1 个已完成 run、1 MB，健康态）。"""
        d = {"runs_seen": 30, "with_inputs": 1, "empty_inputs": 0, "no_inputs": 29,
             "measured": 1, "cap": MEASURE_CAP, "truncated": False,
             "done": {"n": 1, "max_mb": 1.0, "sum_mb": 1.0, "rows": []},
             "partial": {"n": 0, "sum_gb": 0.0, "max_mb": 0.0, "rows": []}}
        for k, v in kw.items():
            if k in ("done", "partial"):
                d[k] = {**d[k], **v}
                continue
            d[k] = v
        d["with_inputs"] = d["done"]["n"] + d["partial"]["n"]
        d["measured"] = d["with_inputs"]
        d["runs_seen"] = max(d["runs_seen"], d["with_inputs"])
        return d

    base = {"root": str(ROOT),
            "runs": {"path": "x", "exists": True, "dirs": 10, "junctions": 0, "error": None},
            "inputs": _inp(),
            # 2026-11-04 新增三块面的**健康态**夹具（不加进 base ⇒ 老用例会被新行拖成 SKIP/WARN，
            # 那不是判据变严，是夹具缺字段 —— 自检必须只测一条口径）
            "reclaim": {"ok": True, "error": None, "dirs": 10, "n_success": 10,
                        "n_no_report": 0, "n_unknown": 0,
                        "default": {"candidates": 0, "mb": 0.0, "gb": 0.0,
                                    "keep_last": 20, "older_than_days": 7.0,
                                    "protect_hours": 24.0,
                                    "skipped_by_reason": {"keep_last": 10}},
                        "ladder": [], "advice": "默认策略 0 候选（夹具）", "ms": 1.0},
            "reports": {"path": "x", "exists": True, "strategies": 3, "runs": 100,
                        "with_run_json": 100, "bytes": 0, "gb": 0.5, "error": None},
            "tmp": {"path": "x", "exists": True, "items": 100, "unreadable": 0, "older": 0,
                    "older_unreadable": 0, "bytes": 0, "gb": 0.01,
                    "bytes_lower_bound": True, "unreadable_names": [], "error": None},
            "cache": {"path": "x", "exists": True, "gb": 1.0},
            # 2026-11-05 新增「归档区总量」的**健康态**夹具（同 cache 的理由：不放进 base 会让
            # 老用例被新行拖成 SKIP ⇒ 自检就不再是「只测一条口径」）
            "archive": {"path": "x", "exists": True, "gb": 1.0, "entries": 10,
                        "truncated": False, "source": "夹具", "error": None},
            "disk": {"path": "E:", "free_gb": 500.0, "total_gb": 512.0, "error": None},
            # 2026-12-20 新增 `runs-archive-plan` 计划读数的**健康态**夹具（同 cache 理由：
            # 不放进 base 会把老用例拖成 WARN）
            "archive_plan": {"ok": True, "error": None, "at": "2026-12-20T02:20:00",
                             "age_h": 1.0, "candidates": 0, "reclaim_mb": 0.0,
                             "runs_total": 10, "skipped_by_reason": {}},
            "misplaced": []}

    chk("① 全部正常 ⇒ PASS", judge(base)["verdict"] == "PASS", judge(base)["verdict"])

    # ① runs 规模（**2026-12-01 改口径**，DEF-20261103-01 ③ / 老板批 A）：判**已完成 run 数**，
    #    阈值 300/600 一个都没动。能红：把判据改回"数总目录" ⇒ 下面 ②b（总目录 1200 但完成 582）
    #    会从 PASS 变 FAIL。
    for n, want in ((RUNS_WARN - 1, "PASS"), (RUNS_WARN + 1, "WARN"), (RUNS_FAIL + 1, "FAIL")):
        j = judge({**base, "runs": {**base["runs"], "dirs": 978},
                   "reclaim": {**base["reclaim"], "dirs": 978, "n_success": n}})
        chk(f"② 已完成 run {n} 个 ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "runs": {**base["runs"], "dirs": 1200},
               "reclaim": {**base["reclaim"], "dirs": 1200, "n_success": 582}})
    chk("②b 总目录 1200 但已完成 582 ⇒ **不判红**（WARN 带 300~600；阈值没动 ⇒ 域 rc=0）",
        j["verdict"] == "WARN" and not j["fails"],
        (j["verdict"], [r for r in j["rows"] if "已完成 run 数" in r[0]]))
    j = judge({**base, "runs": {**base["runs"], "dirs": 1200},
               "reclaim": {**base["reclaim"], "dirs": 1200, "n_success": RUNS_WARN - 1}})
    chk("②c 总目录 1200 但已完成 299 ⇒ PASS（口径=已完成 run，**不是放宽阈值**）",
        j["verdict"] == "PASS",
        (j["verdict"], [r for r in j["rows"] if "已完成 run 数" in r[0]]))

    # ② **已完成** run（有 metrics.json）的**最大** inputs：19.9 / 20.1 / 45（阈值 20 / 40）
    #    🔴 DEF-20261027-02 验收判据 ①：已完成 run 带 45 MB inputs ⇒ **FAIL**。
    #    **改回旧口径（抽样均值 / 未完成桶也算 FAIL 面）这条立刻绿 ⇒ 当场红**。
    for mb, want in ((DONE_MB_WARN - 0.1, "PASS"), (DONE_MB_WARN + 0.1, "WARN"), (45.0, "FAIL")):
        j = judge({**base, "inputs": _inp(done={"n": 1, "max_mb": mb, "sum_mb": mb})})
        chk(f"③ 已完成 run 的 inputs 最大 {mb} MB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ③ **未完成** run（无 metrics.json）单 run 带 45 MB ⇒ **WARN 而不是 FAIL**
    #    🔴 DEF-20261027-02 验收判据 ②（正例）。旧口径把它算进均值 ⇒ 会 FAIL；
    #    新口径里"保留原始件"是刻意的，只有个数/总量才升 FAIL。
    j = judge({**base, "inputs": _inp(partial={"n": 1, "max_mb": 45.0, "sum_gb": 0.045})})
    chk("④ 未完成 run 带 45 MB inputs ⇒ WARN（不判红 —— 保留原始件是刻意的）",
        j["verdict"] == "WARN" and not j["fails"], j["verdict"])

    # ④ **未完成** 桶的个数 / 总量档：19/21/51 个、1.9/2.1/5.1 GB
    for n, want in ((PARTIAL_N_WARN - 1, "PASS"), (PARTIAL_N_WARN + 1, "WARN"),
                    (PARTIAL_N_FAIL + 1, "FAIL")):
        j = judge({**base, "inputs": _inp(partial={"n": n, "max_mb": 1.0, "sum_gb": 0.001 * n})})
        chk(f"⑤ 未完成 run 个数 {n} ⇒ {want}", j["verdict"] == want, j["verdict"])
    for gb, want in ((PARTIAL_GB_WARN - 0.1, "PASS"), (PARTIAL_GB_WARN + 0.1, "WARN"),
                     (PARTIAL_GB_FAIL + 0.1, "FAIL")):
        j = judge({**base, "inputs": _inp(partial={"n": 3, "max_mb": 1.0, "sum_gb": gb})})
        chk(f"⑥ 未完成 run 总量 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ⑤ 量体积超上限 ⇒ WARN 点名（"读数只覆盖较新的一批"，不许静默当全量）
    j = judge({**base, "inputs": _inp(with_inputs=80, measured=MEASURE_CAP, truncated=True,
                                      done={"n": 1, "max_mb": 1.0, "sum_mb": 1.0})})
    chk("⑦ 带 inputs 的 run 超过量体积上限 ⇒ WARN 且点名 truncated",
        any("量体积上限" in w for w in j["warns"]), str(j["warns"][:1]))

    # ── 2026-11-04 新增三块面（报告\回测 / _state\tmp / runs 可回收量）的**两侧夹具** ────────
    # ⑮ `报告\回测`（DEF-20261103-12 ②③）：2999/3001/6001 个 run、19.9/20.1/50.1 GB。
    #    能红：把这条从判据里摘掉 ⇒ 本组全部找不到对应行 ⇒ 当场红。
    for n, want in ((REPORT_RUNS_WARN - 1, "PASS"), (REPORT_RUNS_WARN + 1, "WARN"),
                    (REPORT_RUNS_FAIL + 1, "FAIL")):
        j = judge({**base, "reports": {**base["reports"], "runs": n}})
        chk(f"⑮ 报告\\回测 run 数 {n} ⇒ {want}", j["verdict"] == want, j["verdict"])
    for gb, want in ((REPORT_GB_WARN - 0.1, "PASS"), (REPORT_GB_WARN + 0.1, "WARN"),
                     (REPORT_GB_FAIL + 0.1, "FAIL")):
        j = judge({**base, "reports": {**base["reports"], "gb": gb}})
        chk(f"⑮b 报告\\回测 体量 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    # ⑮c 🔴 2026-11-18：`archived`（已归档 junction）**不参与阈值** —— 实体 run 未超线时，
    #    哪怕有 5,000 个 junction 也必须是 PASS。能红：把 judge 里的 rn 换成 rn+archived ⇒ 本例红。
    j = judge({**base, "reports": {**base["reports"], "runs": REPORT_RUNS_WARN - 1,
                                   "archived": 5000}})
    chk("⑮c 已归档 junction 不计入实体 run 数（5,000 junction + 实体未超线 ⇒ PASS）",
        j["verdict"] == "PASS", j["verdict"])

    # ⑯ `_state\tmp`（DEF-20261103-14 ③ / DEF-20261104-04 ②）：体量 + **不可读项数**两条都要在
    for gb, want in ((TMP_GB_WARN - 0.1, "PASS"), (TMP_GB_WARN + 0.1, "WARN"),
                     (TMP_GB_FAIL + 0.1, "FAIL")):
        j = judge({**base, "tmp": {**base["tmp"], "gb": gb}})
        chk(f"⑯ _state\\tmp 体量 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "tmp": {**base["tmp"], "unreadable": 1,
                               "unreadable_names": ["ac_contract"]}})
    chk("⑯b `_state\\tmp` 不可读 1 个 ⇒ WARN 且**点名**（读不到 ≠ 干净；这是 306 个 ACL 拒锁的形态）",
        j["verdict"] == "WARN" and any("ac_contract" in w for w in j["warns"]),
        (j["verdict"], [w[:60] for w in j["warns"]]))
    j = judge({**base, "tmp": {**base["tmp"], "items": TMP_ITEMS_WARN + 1}})
    chk(f"⑯c `_state\\tmp` 项数 {TMP_ITEMS_WARN + 1} ⇒ WARN", j["verdict"] == "WARN", j["verdict"])
    j = judge({**base, "tmp": {"path": "x", "exists": False, "items": 0, "unreadable": 0,
                               "older": 0, "older_unreadable": 0, "bytes": 0, "gb": 0.0,
                               "unreadable_names": [], "error": None}})
    chk("⑯d `_state\\tmp` 不存在 ⇒ SKIP 不判红（不假装验过）",
        j["verdict"] == "SKIP" and not j["fails"], j["verdict"])

    # ⑰ 🔴 **DEF-20261104-03 ⑥③ 的负例**：`已完成 601 但默认可回收 0` ⇒ 判据必须**说清"数多但无可回收"**，
    #    而不是只丢一句 FAIL。能红：把 ①b 那段"可回收量/全保护原因"删掉 ⇒ 本用例立刻红。
    j = judge({**base, "runs": {**base["runs"], "dirs": RUNS_FAIL + 1},
               "reclaim": {"ok": True, "dirs": RUNS_FAIL + 1, "n_success": RUNS_FAIL + 1,
                           "n_no_report": 0, "n_unknown": 0,
                           "default": {"candidates": 0, "mb": 0.0, "gb": 0.0,
                                       "keep_last": 20, "older_than_days": 7.0,
                                       "protect_hours": 24.0,
                                       "skipped_by_reason": {"keep_last": 20,
                                                             "protected_recent": 149,
                                                             "younger_than_older_than": 831}},
                           "ladder": [{"older_than_days": 3.0, "candidates": 197, "gb": 3.23,
                                       "skipped_by_reason": {}}],
                           "advice": "降到 --older-than 3 可收 197 个 / 3.23 GB", "ms": 1.0}})
    chk("⑰ 【负例】601 个目录但可回收 0 ⇒ FAIL 且**同屏说清**（读数行给跳过原因+探针，告警给结论）",
        j["verdict"] == "FAIL"
        and any("可回收 0 个" in w for w in j["warns"])
        and any("可回收量" in r[0] and "197" in r[1] and "younger_than_older_than=831" in r[1]
                for r in j["rows"]),
        (j["verdict"], [w[:70] for w in j["warns"]], [r[0] for r in j["rows"]]))
    j = judge({**base, "reclaim": {"ok": False, "error": "ImportError: xxx", "dirs": 0,
                                   "default": None, "ladder": [], "advice": "", "ms": 0.0}})
    chk("⑰b 可回收量**读不出来** ⇒ SKIP + 明确写「读不到 ≠ 没东西可回收」（不许当 0 报绿）",
        any("runs 可回收量" in r[0] and r[3] == "SKIP" for r in j["rows"])
        and any("没验成" in s for s in j["skips"]),
        (j["verdict"], j["skips"][:1]))

    # ⑰c 🔴 2026-12-20（DEF-20261204-03 ③）：`runs-archive-plan` 的计划读数接进判据。
    #    能红：把 ①c 那段删掉 ⇒ ⑰c~⑰f 全红（计划步漏跑/自报失败/默认入口不足再也没人看见）。
    _ap_ok = {"ok": True, "error": None, "at": "2026-12-20T02:20:00", "age_h": 1.0,
              "candidates": 0, "reclaim_mb": 0.0, "runs_total": 10, "skipped_by_reason": {}}
    j = judge({**base, "archive_plan": {**_ap_ok, "age_h": ARCHIVE_PLAN_STALE_H + 5}})
    chk("⑰c 归档计划读数陈旧（>36h）⇒ WARN 点名「计划步漏跑/调度停摆」",
        any("未更新" in w for w in j["warns"])
        and any("runs 归档计划" in r[0] and r[3] == "WARN" for r in j["rows"]),
        (j["verdict"], j["warns"][:1]))
    j = judge({**base, "archive_plan": {"ok": False, "error": "计划步 rc=1"}})
    chk("⑰d 归档计划自报失败 ⇒ WARN（不当 0 候选）",
        any("计划读数不可用" in w for w in j["warns"]), j["warns"][:1])
    _rc_over = {**base["reclaim"], "n_success": RUNS_FAIL + 252,
                "default": {"candidates": 16, "mb": 0.0, "gb": 0.0, "keep_last": 20,
                            "older_than_days": 7.0, "protect_hours": 24.0,
                            "skipped_by_reason": {}},
                "ladder": [{"older_than_days": 1.0, "candidates": 559, "gb": 1.144,
                            "skipped_by_reason": {}}]}
    j = judge({**base, "runs": {**base["runs"], "dirs": 1250}, "reclaim": _rc_over,
               "archive_plan": {**_ap_ok, "candidates": 16}})
    chk("⑰e 默认候选 16 < 超线量 252 ⇒ 告警「默认入口不足」+ 同屏 1 天窗 559 / 超线量 252",
        any("默认候选 16 个 < 超线量 252 个" in w for w in j["warns"])
        and any("runs 归档计划" in r[0] and "559" in r[1] and "252" in r[1] for r in j["rows"])
        and any("超线量 252" in r[1] for r in j["rows"] if "可回收量" in r[0]),
        (j["verdict"], [w[:80] for w in j["warns"]]))
    j = judge({**base, "runs": {**base["runs"], "dirs": 1250},
               "reclaim": {**_rc_over,
                           "default": {"candidates": 300, "mb": 1.0, "gb": 0.001,
                                       "keep_last": 20, "older_than_days": 7.0,
                                       "protect_hours": 24.0, "skipped_by_reason": {}}},
               "archive_plan": {**_ap_ok, "candidates": 300}})
    chk("⑰f 反向控制：默认候选 300 ≥ 超线量 252 ⇒ 不报「默认入口不足」",
        not any("默认入口不足" in w for w in j["warns"]), j["warns"][:2])
    try:
        sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        from 路径 import tempdir as _tempdir
        _apd = Path(_tempdir("磁盘水位_selftest"))
        _apl = _apd / "归档计划.jsonl"
        _apl.write_text(
            json.dumps({"at": "2026-12-19T02:20:00", "ok": True, "candidates": 1,
                        "reclaim_mb": 0.1, "runs_total": 5, "skipped_by_reason": {}}) + "\n"
            + json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "ok": True,
                          "candidates": 145, "reclaim_mb": 556.7, "runs_total": 628,
                          "skipped_by_reason": {"keep_last": 20}}) + "\n",
            encoding="utf-8")
        _aps = archive_plan_stats(_apd.parent, ledger=_apl)
        _ap_missing = archive_plan_stats(_apd.parent, ledger=_apd / "nope.jsonl")
        _apl_bad = _apd / "bad.jsonl"
        _apl_bad.write_text("not-json\n", encoding="utf-8")
        _ap_bad = archive_plan_stats(_apd.parent, ledger=_apl_bad)
        chk("⑰g 读归档计划台账：取最后一行（145 个）／缺文件与坏行 ⇒ ok=False 不崩",
            _aps.get("ok") and _aps.get("candidates") == 145
            and _aps.get("age_h") is not None
            and _ap_missing.get("ok") is False and _ap_bad.get("ok") is False,
            (_aps.get("candidates"), _ap_missing.get("error"), _ap_bad.get("error")))
    except Exception as _e:                                         # noqa: BLE001
        chk("⑰g 读归档计划台账", False, str(_e))

    # ⑱ 🔴 处置提示必须指向**真能跑的命令**（DEF-20261104-04 ①③ 的可证伪负例）。
    #    为什么**不扫源文全文**：源文里必然有"裸写法"的反面教材（docstring / 正则 / 本用例），
    #    全文扫会把自己判红（试过）。改为**行为判据**：让判据在一个必然失败+必然告警的夹具上
    #    真跑一遍，检查它**吐出来的每一句处置/告警**都指向真入口。
    chk("⑱ 提示检查器：`-m strategy runs prune` 不算违规", _prompt_hits(
        "%PY% -m strategy runs prune") == [], _prompt_hits("%PY% -m strategy runs prune"))
    chk("⑱b 提示检查器：裸 `strategy runs prune` 必被点名（能变红）",
        len(_prompt_hits("清理入口：`strategy runs prune`")) == 1,
        _prompt_hits("清理入口：`strategy runs prune`"))
    _jf = judge({**base, "runs": {**base["runs"], "dirs": RUNS_FAIL + 1},
                 "inputs": _inp(partial={"n": PARTIAL_N_FAIL + 1, "max_mb": 1.0, "sum_gb": 5.1})})
    _out = "\n".join(_jf["fails"] + _jf["warns"] + _jf["skips"])
    chk("⑱c 判据吐出的处置提示**没有**裸 `strategy runs prune`（改回去 ⇒ 这里红）",
        not _prompt_hits(_out), _prompt_hits(_out)[:3])
    chk("⑱d 判据吐出的处置提示里给了真入口（`-m strategy runs prune`）",
        "-m strategy runs prune" in _out, _out[:160])
    chk("⑱e 收尾「处置」行也走真入口常量（`DISPOSAL_HINT`）",
        "-m strategy runs prune" in DISPOSAL_HINT and not _prompt_hits(DISPOSAL_HINT),
        DISPOSAL_HINT[:160])

    # ⑥ 缓存：149 / 151 / 251 GB，以及"不存在 ⇒ SKIP 不判红"
    for gb, want in ((CACHE_GB_WARN - 1, "PASS"), (CACHE_GB_WARN + 1, "WARN"),
                     (CACHE_GB_FAIL + 1, "FAIL")):
        j = judge({**base, "cache": {**base["cache"], "gb": gb}})
        chk(f"⑧ 缓存 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "cache": {"path": "x", "exists": False, "gb": 0.0}})
    chk("⑨ 缓存目录不存在 ⇒ 只记「未落地」、不判红（也不假装验过）",
        j["verdict"] == "SKIP" and not j["fails"], j["verdict"])

    # ⑥b 归档区总量（2026-11-05 新增）：**两条阈值线各两侧 + 不存在 ⇒ SKIP + 触闸读数写下界**。
    #     把 ARCHIVE_GB_WARN/FAIL 往上调 ⇒ 对应负例当场红（阈值有唯一来源、自检写死期望）。
    for gb, want in ((ARCHIVE_GB_WARN - 1, "PASS"), (ARCHIVE_GB_WARN + 1, "WARN"),
                     (ARCHIVE_GB_FAIL + 1, "FAIL")):
        j = judge({**base, "archive": {**base["archive"], "gb": gb}})
        chk(f"⑨b 归档区 {gb} GB ⇒ {want}", j["verdict"] == want, j["verdict"])
    j = judge({**base, "archive": {"path": "x", "exists": False, "gb": 0.0,
                                   "entries": 0, "truncated": False, "error": None}})
    chk("⑨c 归档区不存在 ⇒ SKIP、不判红（也不假装验过）",
        j["verdict"] == "SKIP" and not j["fails"], j["verdict"])
    j = judge({**base, "archive": {"path": "x", "exists": False, "gb": 0.0,
                                   "entries": 0, "truncated": False,
                                   "error": "OSError: boom"}})
    chk("⑨d 归档区读不出来 ⇒ SKIP + 明说「读不到 ≠ 没涨」（不许当 0 报绿）",
        j["verdict"] == "SKIP" and not j["fails"]
        and any("归档区" in s for s in j["skips"]), j["skips"][:2])
    j = judge({**base, "archive": {**base["archive"], "gb": ARCHIVE_GB_WARN + 1,
                                   "truncated": True}})
    chk("⑨e 触闸（truncated）⇒ 读数标「下界」且照样按阈值判",
        any(r[0] == "归档区总量" and "下界" in r[1] for r in j["rows"]),
        [r for r in j["rows"] if r[0] == "归档区总量"])

    # ⑦ 盘可用：100 / 79 / 49 GB（**下界**方向：越小越坏）
    for free, want in ((100.0, "PASS"), (FREE_GB_WARN - 1, "WARN"), (FREE_GB_FAIL - 1, "FAIL")):
        j = judge({**base, "disk": {**base["disk"], "free_gb": free}})
        chk(f"⑩ 盘可用 {free} GB ⇒ {want}", j["verdict"] == want, j["verdict"])

    # ⑧ 误落点名：未归档 ⇒ WARN；已归档 junction ⇒ 不告警
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": False}]})
    chk("⑪ 工作区误落目录（未归档）⇒ WARN", j["verdict"] == "WARN", j["verdict"])
    j = judge({**base, "misplaced": [{"path": "x/回测runs", "junction": True}]})
    chk("⑫ 误落点名已是 junction（已归档）⇒ 不告警",
        j["verdict"] == "PASS", j["verdict"])

    # ⑨ 读取失败不许当绿
    j = judge({**base, "runs": {**base["runs"], "error": "PermissionError"}})
    chk("⑬ runs 读不到 ⇒ FAIL（读不到 ≠ 没膨胀）", j["verdict"] == "FAIL", j["verdict"])
    j = judge({**base, "disk": {"path": "E:", "free_gb": -1.0, "total_gb": 0.0,
                                "error": "OSError"}})
    chk("⑭ 盘可用读不到 ⇒ FAIL", j["verdict"] == "FAIL", j["verdict"])

    # ⑩ 真目录树：造 601 / 301 / 299 个空目录（真跑 count_subdirs）；
    #    并真造 3 个 run 树验**分桶**：已完成 45 MB ⇒ FAIL、未完成 45 MB ⇒ WARN、未完成 1 KB ⇒ PASS
    import shutil as _shutil

    made = []
    try:
        sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        from 路径 import tempdir                               # 共享层：绝不落仓根
        for cnt, want in ((RUNS_FAIL + 1, "FAIL"), (RUNS_WARN + 1, "WARN"), (RUNS_WARN - 1, "PASS")):
            d = Path(tempdir("磁盘水位_selftest")) / f"runs_{cnt}"
            d.mkdir(parents=True, exist_ok=True)
            made.append(d)
            for k in range(cnt):
                (d / f"run_{k:04d}").mkdir(exist_ok=True)
            j = judge({**base, "runs": count_subdirs(d), "inputs": _inp(),
                       "reclaim": {**base["reclaim"], "dirs": cnt, "n_success": cnt}})
            chk(f"⑮ 真目录树 {cnt} 个目录 / 已完成 {cnt} ⇒ {want}（信息行显示总目录数）",
                j["verdict"] == want and j["rows"][0][1] == str(cnt),
                f"verdict={j['verdict']} 行={j['rows'][0]}")
        blob = b"x" * 1024
        for idx, (label, with_done, nfiles, want) in enumerate((
                ("已完成 run 真造 45 MB inputs", True, 45 * 1000, "FAIL"),
                ("未完成 run 真造 45 MB inputs", False, 45 * 1000, "WARN"),
                ("未完成 run 真造 1 MB inputs", False, 1000, "PASS"))):
            d = Path(tempdir("磁盘水位_selftest")) / f"runs_bucket_{idx}"
            run = d / "r20261027_000000"
            (run / "inputs").mkdir(parents=True, exist_ok=True)
            made.append(d)
            for k in range(nfiles):
                (run / "inputs" / f"f{k:05d}.bin").write_bytes(blob)
            if with_done:
                (run / "metrics.json").write_text("{}", encoding="utf-8")
            got = scan_inputs(d)
            j = judge({**base, "runs": count_subdirs(d), "inputs": got})
            chk(f"⑯ {label} ⇒ {want}（分桶实测：done {got['done']['n']} / "
                f"partial {got['partial']['n']}）",
                j["verdict"] == want, f"实测 verdict={j['verdict']} 行={j['rows'][1]}")
        # ⑯b 🔴 2026-11-04 盲区回归：`run.marker.json`（cli.py 生命周期真写的那个）必须算**已完成**。
        #    能红：把 `run.marker.json` 从 DONE_MARKERS 摘掉 ⇒ 本用例立刻 FAIL，
        #    而症状正是「已完成桶恒空 + 该指标恒 SKIP」（实测 758/875 个 run 就是这么被漏掉的）。
        d = Path(tempdir("磁盘水位_selftest")) / "runs_marker"
        run = d / "r_crypto_magic_20261104_000000"
        (run / "inputs").mkdir(parents=True, exist_ok=True)
        made.append(d)
        (run / "inputs" / "bars.parquet").write_bytes(blob * 45)
        (run / "run.marker.json").write_text(
            '{"status": "success", "run_id": "x"}', encoding="utf-8")
        got = scan_inputs(d)
        chk("⑯b `run.marker.json` ⇒ 归**已完成**桶（cli.py 生命周期真标记；缺它则 758/875 被漏判）",
            got["done"]["n"] == 1 and got["partial"]["n"] == 0,
            f"done={got['done']['n']} partial={got['partial']['n']}")

        # ⑯c 🔴 DEF-20261103-12 ③ 的验收面：**在临时目录真造 N 个 run 目录**，判据必须能红
        #    （不是只喂合成事实）。报告区结构 = `报告\回测\<策略>\<run>\`。
        d_rep = Path(tempdir("磁盘水位_selftest")) / "report_tree"
        (d_rep / "报告" / "回测" / "st_a").mkdir(parents=True, exist_ok=True)
        made.append(d_rep)
        for k in range(REPORT_RUNS_FAIL + 1):        # 6001 个 run 目录（跨 2 个策略）
            (d_rep / "报告" / "回测" / ("st_a" if k % 2 else "st_b") / f"r{k:05d}").mkdir(
                parents=True, exist_ok=True)
        _rs = reports_stats(d_rep)
        _jr = judge({**base, "reports": _rs})
        chk(f"⑯e 真目录树 {REPORT_RUNS_FAIL + 1} 个 run（{_rs['strategies']} 策略）⇒ 报告区 FAIL"
            f"（判据真看得见正式产物区）",
            _rs["runs"] == REPORT_RUNS_FAIL + 1 and _jr["verdict"] == "FAIL",
            (_rs["runs"], _rs["strategies"], _jr["verdict"]))

        # ⑯f 🔴 2026-11-18（真目录树）：已归档 junction **不计入实体 run 数**。
        #    能红：把 reports_stats 里的 `_entry_reparse` 判定摘掉 ⇒ junction 被算成实体 run ⇒ 本例红。
        d_j = Path(tempdir("磁盘水位_selftest")) / "report_tree_junction"
        (d_j / "报告" / "回测" / "st_j").mkdir(parents=True, exist_ok=True)
        made.append(d_j)
        tgt = d_j / "_archive_target"
        tgt.mkdir(parents=True, exist_ok=True)
        (tgt / "run.json").write_text("{}", encoding="utf-8")
        link = d_j / "报告" / "回测" / "st_j" / "r_archived"
        _mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tgt)],
                             capture_output=True)
        (d_j / "报告" / "回测" / "st_j" / "r_real").mkdir(parents=True, exist_ok=True)
        _rj = reports_stats(d_j)
        chk("⑯f 已归档 junction 不计入实体 run 数（实体 1 / 归档 1）",
            _rj["runs"] == 1 and _rj["archived"] == 1,
            (_mk.returncode, _rj["runs"], _rj["archived"]))

        # ⑰ 🔴 DEF-20261103-01 ④ 的验收面：临时目录造 **3 个 run（1 完成 / 1 中断 / 1 进行中）**，
        #    证明 `runs_lifecycle.plan()` 的分桶与**本判据**的 `DONE_MARKERS` 口径一致。
        #    能红：判据把 `run.marker.json` 摘掉 ⇒ 完成桶变 partial（⑯b 先红）；
        #    plan 把 `protected_no_artifact` 放开 ⇒ "中断 run 进候选"当例红（那会删掉唯一证据）。
        d3 = Path(tempdir("磁盘水位_selftest")) / "runs_three"
        art = Path(tempdir("磁盘水位_selftest")) / "artifact_three"
        art.mkdir(parents=True, exist_ok=True)
        made.extend([d3, art])
        _now = time.time()
        _fmt = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))  # noqa: E731
        for nm, mins_ago, with_marker in (
                ("done_20261101_000000", 4 * 86400, True),      # 完成（4 天前，有正式产物）
                ("dead_20261101_000001", 4 * 86400, False),     # 中断（4 天前，**无** marker）
                ("live_20261104_000002", 60, True)):            # 进行中（1 小时前）
            rd = d3 / nm
            (rd / "inputs").mkdir(parents=True, exist_ok=True)
            (rd / "inputs" / "bars.parquet").write_bytes(blob)
            os.utime(rd, (_now - mins_ago, _now - mins_ago))   # 无 marker 的 run 靠目录 mtime 定年龄
            if with_marker:
                (rd / "run.marker.json").write_text(json.dumps(
                    {"schema": 1, "status": "success", "run_dir": str(rd),
                     "run_id": nm, "artifact_dir": str(art), "artifact_exists": True,
                     "strategy_stem": nm.split("_")[0],
                     "finished_at": _fmt(_now - mins_ago)}, ensure_ascii=False), encoding="utf-8")
        _rl = _load_runs_lifecycle()
        _sc = _rl.scan(str(d3), index={"entries": {}}, sizes=False)
        _pl = _rl.plan(_sc["rows"], older_than_days=3.0, keep_last=0)
        _cand = {c["name"] for c in _pl["candidates"]}
        _why = {s["name"]: s["why"] for s in _pl["skipped"]}
        chk("⑰ 3 个 run 分桶一致：完成 ⇒ 候选；中断 ⇒ protected_no_artifact；进行中 ⇒ protected_recent",
            _cand == {"done_20261101_000000"}
            and _why.get("dead_20261101_000001") == "protected_no_artifact"
            and _why.get("live_20261104_000002") == "protected_recent",
            (_cand, _why))
        # 同源核对：本判据的「已完成桶」必须与 plan 认定的完成态同口径（都认 marker）
        _gi = scan_inputs(d3)
        chk("⑰b 判据侧与 prune 侧**同口径**：done 桶=2（完成+进行中）/ partial 桶=1（中断）",
            _gi["done"]["n"] == 2 and _gi["partial"]["n"] == 1,
            (_gi["done"]["n"], _gi["partial"]["n"]))
        # ⑰c 「全保护」形态：3 个 run 全部落在默认 7 天窗内 ⇒ 默认 0 候选，但**阶梯说得出**能收多少
        _rc3 = reclaim_stats(d3, windows=(1.0, 3.0, 7.0), keep_last=0)
        chk("⑰c 默认窗全保护时，可回收量仍**说得出**探针数（3 天窗 ≥1 个；默认 0 个）",
            _rc3.get("ok") and (_rc3.get("default") or {}).get("candidates") == 0
            and any(x["older_than_days"] == 3.0 and x["candidates"] >= 1
                    for x in (_rc3.get("ladder") or [])),
            (_rc3.get("default"), _rc3.get("ladder")))
    finally:
        for d in made:
            _shutil.rmtree(d, ignore_errors=True)

    # ⑱ 🔴 **真入口可执行性**（DEF-20261104-04 ①③ 的端到端面）：
    #    `strategy.exe strategy runs --help` ⇒ rc=2「未知子命令 runs」（那根本不是入口），
    #    真入口 `cd apps && %PY% -m strategy runs prune` 必须**真能跑**。
    #    这里用一个**不存在的 runs 根**去跑：期望 rc=2 + `bad_args` 文案 ⇒ 证明 dispatch 通、
    #    且**不会**因为自检而碰到任何真 run 目录（零副作用）。实测 0.56 s。
    import subprocess as _sp
    try:
        _pr = _sp.run([sys.executable, "-m", "strategy", "runs", "prune",
                       "--root", str(Path(tempdir("磁盘水位_selftest")) / "__no_such_runs__")],
                      cwd=PRUNE_CWD, capture_output=True, timeout=180,
                      encoding="utf-8", errors="replace",
                      env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        _txt = (_pr.stdout or "") + (_pr.stderr or "")
        chk(f"⑱ 真入口 `{PRUNE_FULL}` 可执行"
            f"（不存在的根 ⇒ rc=2 bad_args，实测 rc={_pr.returncode}）",
            _pr.returncode == 2 and "runs 目录不存在" in _txt, _txt[-200:])
    except Exception as _e:                         # noqa: BLE001
        chk("⑱ 真入口可执行性探针", False, f"{type(_e).__name__}: {_e}")

    # ⑲ 🔴 把 `门禁.py::_sweep_tree` 的回收记账回归**绑进聚合器**：
    #    `自检覆盖.py` 用「脚本名 in 命令串」判 C1 覆盖，而 `门禁.py` 是 `契约门禁.py` /
    #    `落地前门禁.py` 的**子串** ⇒ 它被误判成"已覆盖"，实测 `门禁.py --self-test` 的 52 例
    #    **没有任何门禁域在跑**。本判据的 `--self-test` 收在 `判据自检.py::TARGETS` ⇒ 由这一行
    #    真正把它跑起来（DEF-20261103-15 ③：假绿回归必须有执行点）。
    try:
        _gr = _sp.run([sys.executable, str(ROOT / "scripts" / "v2" / "质检" / "门禁.py"),
                       "--self-test", "--json"], capture_output=True, timeout=180,
                      encoding="utf-8", errors="replace",
                      env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        _gj = {}
        for _ln in (_gr.stdout or "").splitlines():
            if _ln.strip().startswith("{"):
                try:
                    _gj = json.loads(_ln)
                except ValueError:
                    pass
        chk("⑲ `门禁.py --self-test` 全绿（含 ⑪ `_sweep_tree` 回收记账回归：删不掉 ⇒ 不计已回收）",
            _gr.returncode == 0 and bool(_gj.get("ok")),
            (_gr.returncode, (_gj.get("data") or {}).get("fails")))
    except Exception as _e:                         # noqa: BLE001
        chk("⑲ `门禁.py --self-test` 探针", False, f"{type(_e).__name__}: {_e}")

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例（阈值：runs {RUNS_WARN}/{RUNS_FAIL} · "
          f"已完成 run 最大 inputs {DONE_MB_WARN}/{DONE_MB_FAIL} MB · "
          f"未完成 run {PARTIAL_N_WARN}/{PARTIAL_N_FAIL} 个 · {PARTIAL_GB_WARN}/{PARTIAL_GB_FAIL} GB · "
          f"cache {CACHE_GB_WARN}/{CACHE_GB_FAIL} GB · free {FREE_GB_WARN}/{FREE_GB_FAIL} GB）")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{COMMAND}：工作区/缓存/回测中间件/盘可用的秒级水位判据")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true",
                    help="判据自证（阈值两侧各一例 + 两桶正负例 + 新三面负例 + 真入口探针，"
                         "57 例 ≈ 60 s（大头是 91k 个夹具文件，改动前就如此））")
    ap.add_argument("--root", default=str(ROOT), help="仓根（默认 E:\\A-data；自检/对拍用）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    t0 = time.time()
    facts = collect(Path(a.root))
    res = judge(facts)
    ms = (time.time() - t0) * 1000
    ok = res["verdict"] in ("PASS", "WARN", "SKIP")

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": COMMAND,
                          "data": {"verdict": res["verdict"], "fails": res["fails"],
                                   "warns": res["warns"], "skips": res["skips"],
                                   "rows": [list(x) for x in res["rows"]],
                                   "facts": facts, "ms": round(ms, 1)}},
                         ensure_ascii=False))
        return 0 if ok else 1

    print(f"[{COMMAND}] 根 {facts['root']}（只读元数据，耗时 {ms:.0f} ms）")
    w0 = max(len(r[0]) for r in res["rows"]) if res["rows"] else 8
    w1 = max(len(r[1]) for r in res["rows"]) if res["rows"] else 8
    print(f"  {'指标':<{w0}}  {'读数':<{w1}}  {'阈值':<22}  判读")
    for name, reading, thr, v in res["rows"]:
        print(f"  {name:<{w0}}  {reading:<{w1}}  {thr:<22}  {v}")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    for s in res["skips"]:
        print(f"  - 未验：{s}")
    if res["fails"]:
        print(f"  处置：{DISPOSAL_HINT}")
    print(f"==> {res['verdict']}"
          + (f"（{len(res['fails'])} 项红 / {len(res['warns'])} 项告警 / {len(res['skips'])} 项未验）"
             if res["fails"] or res["warns"] or res["skips"] else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
