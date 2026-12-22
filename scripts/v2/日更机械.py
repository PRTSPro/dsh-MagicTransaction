#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""日更机械 —— **确定性步骤的编排器**（挂 Windows 计划任务，不依赖任何 AI 会话）。

为什么单开（老板 2026-10-14 定的分层）：
  数据更新分两种 —— **机械式更新**（拉取/落地/派生/入库：确定、幂等、不需要判断）
  与 **质检式更新**（筛查/定性/根因：需要判断）。前者不该依赖"AI 会话还活着"，
  故下沉到 Windows 计划任务；后者留在 DSH 定时任务（见 .agents\skills\data-cli\references\日更十步.md）。

本脚本**只编排、不重写**：每一步都是调用既有的落地/构建命令（配方见 `日更十步.md`）。
因此它不会成为"第二套口径"——某步逻辑变了，改的还是那个脚本。

依赖链与失败语义（这是编排器的全部价值）：
  · `deps` 里的任一步失败 ⇒ 本步 **skipped**（不跑），但**独立分支继续**；
    写成 `~X` 的是**软依赖** —— 上游只要**执行过**就放行（rc 不论），用于"**部分失败**不该连累下游"
    （判定正本 `unmet_deps()`；用例：`research` 的 `r2` 对 `r1`，见其注释）
    （例：A 股分钟链断了，加密/ETF/公告照样跑完 —— 它们与本链无依赖）；
  · `critical=True` 的步骤失败 ⇒ 整轮 rc=1 且**跳过所有下游**（依赖链 fail-closed）；
  · 每步独立超时（`timeout_s`），超时按失败计（不留僵尸进程）。

日志（老板要求"更新都要留有可查的日志"）：
  · 统一日志 `logs\<日期>\<run_id>.jsonl`（`日志.py` 的 setup/tee；`%PY% scripts\v2\日志.py tail/stats/grep` 可查）
  · 结构化台账 `_state\日更\机械_<YYYYMMDD-HHMMSS>.json`（逐步 rc/耗时/输出尾行）
  · `--status` 汇总最近 N 次（人读表）

CLI：
  %PY% scripts\v2\日更机械.py                # 真跑一轮
  %PY% scripts\v2\日更机械.py --dry-run      # 只打印计划（不执行）
  %PY% scripts\v2\日更机械.py --only 4,5,5g  # 只跑指定步（单步重跑用）
  %PY% scripts\v2\日更机械.py --skip 9,9b    # 跳过指定步（快照很慢时）
  %PY% scripts\v2\日更机械.py --status 5     # 看最近 5 次执行台账
写锁（2026-10-15 加：优先级 / FIFO 排队 / 让路，口径见下方「写锁」一节）：
  %PY% scripts\v2\日更机械.py --plan                       # 可见锁策略（仲裁规则/缺省值/回收判据）
  %PY% scripts\v2\日更机械.py --phase main --priority 0    # 声明写方优先级（整数，越大越优先；缺省 0）
  %PY% scripts\v2\日更机械.py --phase rawbackfill --yield-max 600   # 让路上限（秒/轮）
  %PY% scripts\v2\日更机械.py --with-lock --priority 100 -- <命令…>  # 高优先级写方（如 03:00 复盘会话）
  %PY% scripts\v2\日更机械.py --lock-probe 名字 --priority 5 --hold 3 [--json]   # 写锁诊断/自检
  %PY% scripts\v2\日更机械.py --phase ingest --skip-proc-guard …   # 只跳过进程表启发式（文件锁照拿；仅隔离 state）
  %PY% scripts\v2\日更机械.py --alarms [--days 7] [--json]   # 放弃轮告警（饿死/让路失败）
退出码：0 全成功 / 1 有失败或超时 / 2 bad_args / 3 等不到空闲或让路失败（本轮不写库）

⚠️ 等待预算（`--wait-writers`）自 2026-11-05 起**按相位分级**（DEF-20261103-18）：
   主链 main/ingest/derive/pools = 14940s（2026-11-12 按"改后阻塞上限 × 1.2"重算；旧 5460s
   是 11-08 一轮的数）· crypto = 240s · 其余 2400s（显式给值一律覆盖）。
   被饿死/让路失败时除了 rc=3，还会写 `_state\日更\告警.jsonl`（`--alarms` 可查）。
"""
from __future__ import annotations

import argparse
import io
import json
import inspect
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"E:\A-data")
# 🔴 2026-10-21：**跟随启动者**，不再硬编码 venv 路径。
#   起因（本轮实测）：工作区内解释器自 2026-10-20 17:26 起写不进 D 盘（原始层/事实层全受影响）。
#   把那 9 条计划任务的 /TR 改成工作区外解释器（C:\adata-venv）后，**本脚本里写死的 venv 路径
#   又把子进程拉回受限位置** ⇒ 改了任务等于没改（10:27 那轮原始层仍 0 落盘，失败 1353 次同前）。
#   现口径：**谁启动我，我就用谁去拉子进程**（sys.executable），保证整条子进程链在同一解释器上；
#   被旧 venv 启动时 sys.executable 就是旧 venv，行为与改动前完全一致（零回归风险）。
#   `ADATA_PY` 可显式覆盖（测试/演练用）；sys.executable 异常为空时才回退旧路径。
PY = (os.environ.get("ADATA_PY")
      or sys.executable
      or str(ROOT / ".venv" / "Scripts" / "python.exe"))
MDT = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe")
STRAT = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe")
# 锁与票据的落点（**沿用既有约定位置** `_state\日更\`，只多一个 `.mech.queue\` 放等待票据）。
# `ADATA_MECH_STATE` 只为**自检/演练**换目录用（产线不设，缺省就是 `_state\日更`）——
# 自检要真起两个进程抢锁，绝不能去抢产线那把锁。
STATE = Path(os.environ.get("ADATA_MECH_STATE") or (ROOT / "_state" / "日更"))
LOCK = STATE / ".mech.lock"          # 写锁（硬约束 4：同一时刻只能有一个机械层在写库）
QUEUE = STATE / ".mech.queue"        # 等待票据目录（一个等待者一个 JSON；**等待者不持锁**）

# ══════════════════════════════════════════════════════════════════════════════
# 写锁**分域键**（A 案，2026-10-15 老板批：「A+B 都做，先 A 再 B」）
#
# 为什么拆：引擎真实的并发单元是 **每个 lake 一个 SQLite catalog**（WAL 单写者），而旧实现
# **一把锁管全项目** ⇒ "只写 ducklake_crypto" 的回补会把 A 股主链、期货、研报全挡在外面。
# 实测代价（2026-10-15）：prio=100 的加密存量回补把 09:00 那轮 crypto 挤成 YIELD_FAILED；
# 子代理 D1 排队 3 次全让路 rc=3（真库写入没做成）。
#
# 设计（**保守优先**）：
#   · `PHASE_LOCK`：phase → 域键；**没声明域的 phase / 未知 phase / 临时会话 ⇒ `global`**；
#   · **同键仍严格互斥**（同一 catalog 的写方永不并发，硬约束 4 一字不改）；
#   · `global` 是"万能键"：**会被任何域键挡住，也挡住任何域键** ⇒ 并行只发生在显式声明域的
#     phase 之间，缺省行为与旧版**逐位相同**；
#   · 跨键互斥靠 `lockfile_holders()`（扫别的键文件，活着的持有者 ⇒ 当外部写方让路/等待），
#     所以不需要"一次取多把键"（也就没有取键顺序/死锁问题）。
# ══════════════════════════════════════════════════════════════════════════════
LOCK_KEYS = ("ashare", "crypto", "fut", "rep", "raw")
PHASE_LOCK = {
    "main": "ashare", "pools": "ashare",     # biz/fin/idx/ind/pools/ann 都在 A 股侧；同键 ⇒ 仍互斥
    # 🔴 2026-10-17 异步两族（老板令）：**同键 `ashare`** ⇒ ingest 与 derive 之间、以及它们与
    #    `main`/`pools` 之间**仍然互斥**。为什么必须互斥（不是顺手写的）：
    #      · `8c 公告日更`（在 ingest 族）写 `ducklake_ann`，而 `8d 公告事件派生`（derive 族）读它；
    #      · `1 分钟拉取`（ingest）写事实层 1min，而 `4 build-biz`（derive）读它 ⇒
    #        两族并发 = 跨族读写竞态（读到的可能是半程状态）。**分时点跑 ≠ 可以并发跑**。
    "ingest": "ashare", "derive": "ashare",
    "crypto": "crypto", "futures": "fut", "research": "rep",
    # 🔴 2026-10-20（老板令「机械只落原始层，入库放 23:00」）：`cryptonight` 与 `crypto` **同键**
    #    —— 两者都写 `ducklake_crypto`（c1 落原始层不写库，n1/n2 写库），同键 ⇒ 天然互斥；
    #    而它与 `ashare`/`rep`/`fut` 键不同 ⇒ 可与它们并行（23:00 那个窗口本来也没人跑）。
    #    为什么不给 `global`：那会把「23:00 的加密入库」变成挡住**所有**域，
    #    而它实际只写 crypto 一个 catalog（`跨域写登记` 判据也是这么登记的）。
    "cryptonight": "crypto",
    # 🔴 2026-10-31（老板令：废每小时日更，改「每天一次整日批处理」）：`cryptobatch` 同样写
    #    `ducklake_crypto`（b0 落原始层 / b4 入库 / b5 归档 / b9 维护）⇒ 与 `crypto` 同键互斥。
    "cryptobatch": "crypto",
    "cryptofact": "crypto",                 # 2026-12-20：事实链从 cryptobatch 拆出，同写 ducklake_crypto（同键互斥）
    "rawbackfill": "global",                 # 见下方 🔴 注释（原写 "raw" 是错的）
}

# 🔴 2026-10-18 修（**实测撞锁**，不是理论风险）：`rawbackfill` 原持 `raw` 键，注释写的是
#    「只写 parquet_v2\raw，不碰任何 catalog」—— 那句话是**错的**。`补拉原始层.py` 的
#    `BACKFILL` 里，crypto/ann/rep/eastmoney 四个域的补拉命令**复用各域日更脚本**
#    （`加密日更.py` → ducklake_crypto、`公告日更.py` → ducklake_ann、
#     `研报日更.py` → ducklake_rep、`东财落地.py` → biz），**每一个都写 DuckLake**。
#    ⇒ 持 `raw` 键时它与 crypto/ann/rep 机械任务**可并发**（键不同 ⇒ 不互斥），
#      而它们写同一个 SQLite WAL catalog（单写者）⇒ 必撞。
#    实测证据（2026-10-18 08:28，恢复机械层后第一轮）：补拉与「加密机械」同时跑，
#      c1 rc=1 `TransactionContext Error: cannot rollback - no transaction is active`、
#      c3 rc=1 `Failed to commit DuckLake transaction: database is locked`。
#    修法 = 改持 **global**（万能键，`lockfile_holders()` 双向可见）⇒ 与**所有**域互斥。
#    ⚠️ 这是**变严**（互斥面变大），不是放宽；代价 = 03:30 补拉会挡住 03:00/04:00 的
#      crypto 轮（它们本就写同一个库，挡是对的 —— 让路语义见 日更编排.md §3.1）。


def lock_path(key: str) -> Path:
    """域键 → 锁文件路径；`global` 沿用旧路径（向后兼容：老进程/旧台账读得懂）。"""
    return STATE / (".mech.lock" if key in ("", "global", None) else f".mech.lock.{key}")


def queue_dir(key: str) -> Path:
    return STATE / (".mech.queue" if key in ("", "global", None) else f".mech.queue.{key}")


def set_lock_key(key: str) -> None:
    """把模块级 `LOCK/QUEUE` 指到该域键 —— 内层全部抢锁/票据代码只认这两个全局，故**不用改内层**。"""
    global LOCK, QUEUE
    LOCK, QUEUE = lock_path(key or "global"), queue_dir(key or "global")


def _key_of(phase: str, explicit: str | None = None) -> str:
    """phase → 域键（`--lock-key` 可显式覆盖）；**认不出就用 `global`**（保守，绝不擅自放宽）。"""
    if explicit:
        return explicit
    return PHASE_LOCK.get(phase or "", "global")


# ══════════════════════════════════════════════════════════════════════════════
# **步骤写集声明 + 跨域写闸门**（2026-10-26 新增；缺陷单 DEF-20261026-30）
#
# 🔴 问题（实测）：锁键是**按 phase 手写**的（`PHASE_LOCK`），与"这一步实际写哪些库"
#    **完全脱钩**。最刺眼的一条是 `9b lake 维护`：`md_tools lake-maintain --key all` 在
#    `lake.rs:129-132` 里会遍历 **LAKES 全部 9 个 spec**（`rewrite_data_files` = 写），
#    而它挂在 `derive`（键 `ashare`）里 ⇒ 持 `ashare` 锁的进程会去写
#    **crypto / fut / rep** 三个别的域的 catalog，而 `lockfile_holders()` 对域键只盯 `global`
#    ⇒ 与 23:00 的 cryptonight / 17:40 的 futures / 22:40 的 research **不互斥**，
#    真撞上就是 `database is locked`（历史已有 `-delete.parquet` 堆积先例）。
#    而 `跨域写登记.py` 也看不见它 —— 那是子进程调 `md_tools`，登记表只静态解析 Python 调用点。
#
# 修法（**声明 → 判据 → 运行期闸门** 三层，判据就是"把 9b 打回原形会红"）：
#   ① `STEP_WRITES`：逐 step 声明写集（`lake 名` / `"fact"` / `"raw"` / `"all"`）；
#   ② `audit_step_writes(phase)`：声明 ⊉ 实际（从 argv 静态推导）即红；声明**超出**该 phase
#      锁键覆盖面而该步又不在 `CROSS_DOMAIN_STEPS` 里 ⇒ 红（= "把 9b 改回普通步"判红）；
#   ③ 运行期：`CROSS_DOMAIN_STEPS` 里的步在跑之前扫**所有**域键（`lockfile_holders("global")`,
#      自己的 pid 天然排除），有别的域写者活着就**等**（`CROSS_WAIT_S`）→ 等不到就
#      `skipped(跨域写方占用…)`（可见状态，不是静默写）。
#
# ⚠️ **为什么不是直接把 `derive` 的键改成 `global`**（缺陷单 §5① 的那条）：`main` 也含 9b，
#    而 `main` 17:00 跑 ~30 分钟 —— 把它变 `global` 会让 17:40 的 futures / 22:40 的 research
#    整段被挡或让路失败（rc=3）。**互斥面放大到"整条主链"不成比例**；所以按**步**收窄
#    （闸门只包住那 5 秒），并把"per-step 锁升级"记为待评估方案（心跳 `LockHeartbeat` 绑在
#    模块级 `LOCK` 上，中途换键会让心跳刷错文件 ⇒ 不能在本进程内换锁，要换只能起子进程）。
STEP_WRITES: dict[str, tuple[str, ...]] = {
    # —— main / ingest / derive（A 股侧）
    "1":   ("fact",),          # ①分钟切片拉取 → 事实层
    "3":   ("fact",),          # ③复权因子 xdxr → 事实层
    "4":   ("biz",),           # ④build-biz --auto → ducklake_biz
    "5":   ("biz",),           # ⑤派生频率落地 → ducklake_biz（5/15/30min 物化）
    "6":   ("idx",),           # ⑥指数日线 → ducklake_idx
    "6c":  ("fact",),          # ⑥c ETF 日线 → 事实层 fact/etf
    # 🔴 2026-10-30 加（东财六族此前**没有任何日常载体**）：它们只在 03:30 的
    #    `补拉原始层.py` 里被顺带一次，而那一轮被 etf/fut 真失败 + 3 个域预算耗尽
    #    ⇒ **每晚都轮不到** ⇒ `em_margin` 连续空批（DEF 见 报告_每日质检_20261029 §3.10 /
    #    2026-10-30 §3.2）。写的是 biz 湖 ⇒ 归 `ashare` 键，与 ④⑤⑦ 同域互斥，不引入新锁。
    "6d":  ("biz",),           # ⑥d 东财数据中心六族 → ducklake_biz
    # 🔴 2026-12-06 加（**DEF-20261205-01 阶段 A 挂链**）：⑥e TradFi 永续日更 → **`ducklake_tradfi`**
    #    （第 10 个 lake，独立 catalog.db；同时写 原始层 raw/tradfi + 事实层 fact/tradfi）。
    #    为什么 `ashare` 键能覆盖它：TradFi 的**唯一 lake 写方**就是这一步（无别的 phase/脚本写
    #    ducklake_tradfi）⇒ 任何两个 tradfi 写者必然同持 `ashare`（main/ingest/derive 同键）或
    #    `global`（rawbackfill 等）⇒ 天然互斥。⚠️ 这不是"它和 biz 共库"，只是锁键覆盖面的事实登记
    #    （判据 = 自检 ⑬t-tradfi：把 tradfi 从 `_KEY_COVERS["ashare"]` 拿掉 ⇒ V3 判红）。
    "6e":  ("tradfi",),        # ⑥e TradFi 永续日更 → ducklake_tradfi
    "7":   ("ind",),           # ⑦build-ind day → ducklake_ind
    "7b":  ("ind",),           # ⑦build-ind 30min → ducklake_ind
    "8a":  ("fin",),           # ⑧财务免费源日更 → ducklake_fin
    "8b":  ("fin",),           # ⑧财务指标工厂 → ducklake_fin
    "8c":  ("ann",),           # ⑧公告日更 → ducklake_ann
    "8d":  ("fin",),           # ⑧公告事件派生 → ducklake_fin（ann_master 投影）
    "8e":  ("fin",),           # ⑧e 财务时点事件 → ducklake_fin
    # 🔴 2026-11-01 加（DEF-20261031-01 走 A：接线）：⑧f 快讯日更 → 原始层 raw/news + 事实层
    #    `fact/news`（**不写任何 lake** ⇒ 与 `1`/`3`/`6c` 同形态：只声明对湖有意义的那部分，
    #    `raw` 不在 `ashare` 键的覆盖面里，声明它反而会触发 V3）。
    "8f":  ("fact",),          # ⑧f 快讯日更 → 事实层 fact/news（原始层 raw/news 同写）
    # 🔴 2026-11-11 加（DEF-20261110-86 走 A：接线）：⑧g 公告 PDF 归档 → `ducklake_fin.ann_pdf_files`
    #    （索引表）+ 原文 markdown 落 `ann_md\`（**不写任何 lake**，同 8f 形态：只声明对湖有意义的那部分）。
    "8g":  ("fin",),           # ⑧g 公告 PDF 归档 → ducklake_fin.ann_pdf_files
    "9":   (),                 # ⑨backup auto → G 盘快照（不写任何 lake；备份目录不在 LAKES 里）
    "9b":  ("all",),           # ⑨b lake-maintain --key all → **9 个 lake 全写**（本条即 DEF-30 主体）
    # —— crypto（每小时只落原始层 / 23:00 cryptonight 入库）
    "c1":  ("raw",),           # 加密日更 --raw-only → 原始层
    "n1":  ("crypto",),        # 加密日更 --from-raw → ducklake_crypto
    "n2":  ("crypto",),        # 加密归档源 → ducklake_crypto
    # —— futures / research / pools
    "f1":  ("fut",),           # 期货日更 → ducklake_fut
    "r1":  ("rep",),           # 研报日更 → ducklake_rep
    "r2":  ("rep",),           # 研报汇总 → ducklake_rep 派生表
    "p2":  ("pools",),         # 刷真时点月度池 → ducklake_pools
}

#: **跨域写步**：这些步的声明写集**超出**它所在 phase 锁键的覆盖面 ⇒ 跑之前必须过闸门。
CROSS_DOMAIN_STEPS: frozenset[str] = frozenset({"9b"})

#: 闸门等待上限（秒）：等到别的域写者收工就正常跑；等不到记
#: `skipped(跨域写方占用…)`。9b 实测 3.5~5.5s（2026-10-26 台账，5 轮），故 180s 足够宽。
CROSS_WAIT_S = 180.0
CROSS_POLL_S = 3.0

#: 域键 → 它能覆盖的写集（`global` 覆盖一切）。**这就是"锁键是不是配得上写集"的判据表。**
_KEY_COVERS: dict[str, frozenset[str]] = {
    # 2026-12-06（DEF-20261205-01 挂链）：`tradfi` 纳入 `ashare` 覆盖面 —— 依据见 `STEP_WRITES["6e"]`
    # 上方注释（tradfi lake 的唯一写方就在 ashare 族里，故互斥成立）。
    "ashare": frozenset({"biz", "fin", "idx", "pools", "ind", "ann", "fact", "tradfi"}),
    "crypto": frozenset({"crypto", "raw"}),
    "fut": frozenset({"fut"}),
    "rep": frozenset({"rep"}),
    "raw": frozenset({"fact", "raw"}),
}

#: `md_tools <子命令>` → 它会写的 lake（**静态口径**；改 md_tools 语义时要同步这张表）
_MDT_WRITES: dict[str, tuple[str, ...]] = {
    "build-biz": ("biz",),
    "build-ind": ("ind",),
    "lake-maintain": ("all",),          # 具体范围由 `--key` 决定，见 `step_actual_writes()`
    "backup": (),                       # 写 G 盘快照，不写 lake
    "archive-month": ("fact",),
    "alpha": (),                        # 写因子产物（报告目录），不写 lake
    "kb": (),                           # 知识库在 E:\投资知识库，不写 lake
}


def step_actual_writes(argv: list) -> set:
    """从 argv **静态推导**这一步会写哪些库（认不出的命令返回空集 = 不判）。

    只认两种确定形态，宁可少认也不乱认（误报会让判据失去信任）：
      · `md_tools <子命令> …`        —— 查 `_MDT_WRITES`；`lake-maintain` 再看 `--key`；
      · `<…>/md_tools.exe <子命令> …` —— 同上（编排器里 MDT 就是 exe 路径）。
    """
    a = [str(x) for x in argv]
    if not a:
        return set()
    base = a[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base != "md_tools" and base != "md_tools.exe":
        return set()
    if len(a) < 2:
        return set()
    sub = a[1]
    if sub not in _MDT_WRITES:
        return set()
    if sub == "lake-maintain":
        key = "all"
        for i, x in enumerate(a):
            if x == "--key" and i + 1 < len(a):
                key = a[i + 1]
        return {"all"} if key == "all" else {key}
    return set(_MDT_WRITES[sub])


def key_covers(key: str, writes: 'set | tuple') -> bool:
    """该锁键能不能覆盖这份写集（`all` = 9 个 lake 全写，只有 `global` 覆盖得了）。"""
    if key in ("global", "", None):
        return True
    if "all" in writes:
        return False
    return set(writes) <= set(_KEY_COVERS.get(key, frozenset()))


def audit_step_writes(phase: str, steps: list, writes: 'dict | None' = None,
                      cross: 'frozenset | set | None' = None) -> list:
    """纯函数：返回写集声明的违规清单（空 = 通过）。判据 = `--self-test` ⑳。

    V1 **md_tools 步必须声明**：argv 走 md_tools 却不在 `STEP_WRITES` 里 ⇒ 红
       （否则"新加一步忘了声明"会静默回到 DEF-30 的老样子）；
    V2 **声明 ⊇ 实际**：从 argv 推导出的写集必须是声明的子集；
    V3 **锁键配得上写集**：声明超出该 phase 锁键覆盖面时，该步必须在 `CROSS_DOMAIN_STEPS` 里
       （运行期闸门兜住），否则红 —— 这一条正是"把 9b 打回普通步/打回 ashare"能变红的地方。

    `writes` / `cross` 是**为了负例自证**可注入的覆盖表（缺省 = 模块级真表）。
    """
    tbl = STEP_WRITES if writes is None else writes
    crs = CROSS_DOMAIN_STEPS if cross is None else cross
    out: list = []
    key = _key_of(phase)
    for st in steps:
        sid, argv = st[0], list(st[2])
        actual = step_actual_writes(argv)
        declared = tbl.get(sid)
        if actual and declared is None:
            out.append(f"V1 [{phase}/{sid}] 走 md_tools 但未在 STEP_WRITES 声明写集（实际 {sorted(actual)}）")
            continue
        if declared is None:
            continue
        miss = actual - set(declared)
        if miss:
            out.append(f"V2 [{phase}/{sid}] 声明写集 {sorted(declared)} ⊉ 实际 {sorted(miss)}")
        if not key_covers(key, declared) and sid not in crs:
            out.append(f"V3 [{phase}/{sid}] 声明写集 {sorted(declared)} 超出锁键 [{key}] 的覆盖面 "
                       f"{sorted(_KEY_COVERS.get(key) or [])}，且不在 CROSS_DOMAIN_STEPS "
                       f"⇒ 会跨域写而不互斥（照 DEF-20261026-30）")
    return out


def cross_domain_blockers() -> list:
    """跨域写闸门：返回**别的域**还活着的写者（`global` 例外语义下扫全部域键）。

    ⚠️ 传 `"global"` 才扫 `LOCK_KEYS` 全部键；自己的 pid 在 `lockfile_holders` 里天然排除。
    """
    return lockfile_holders("global")


def lockfile_holders(exclude_key: str) -> list:
    """**别的键**里活着的持有者 ⇒ 拼进 `check_external`（这就是"跨键互斥"的闸门）。

    冲突关系（**保守**，且是 A 案并行的关键）：
      · 拿**域键**的人：只看 `global` 有没有人持 —— **别的域键与它无关**（这才叫并行）；
      · 拿 `global` 的人（认不出域的临时会话）：**任何域键被持都算挡住**。
    """
    out: list = []
    me = os.getpid()
    watch = LOCK_KEYS if exclude_key in ("", "global", None) else ("global",)
    for k in watch:
        if k == exclude_key:
            continue
        try:
            doc = json.loads(lock_path(k).read_text(encoding="utf-8"))
        except Exception:                                            # noqa: BLE001
            continue
        pid = int(doc.get("pid") or 0)
        if pid and pid != me and _pid_alive(pid):
            out.append((pid, f"写锁[{k}]：{doc.get('name') or doc.get('phase') or '?'}"))
    return out

# ══════════════════════════════════════════════════════════════════════════════
# 编排总表（2026-10-14 老板定："统一好、安排好"）
#
# 设计原则：**编排器 = 唯一入口**（命令与依赖链统一在一处，避免"5 个地方各写一套"）；
#           **调度按触发条件分散**（Windows 计划任务跑机械式，DSH 定时任务跑判断类）。
#
#   时间            载体   任务                phase          内容
#   ─────────────  ─────  ─────────────────  ─────────────  ────────────────────────────
#   每 30 分钟       —      ~~A-data review ingest~~ —           **已取消**（老板 2026-11-03；2026-11-07 起
#                                                                回看归档 = 本编排器的 ingest 族 **⓪d** 步，
#                                                                不进 Windows 任务 ⇒ 别往 Windows 回退）
#   每 60 分钟       Win    A-data backup auto    —            锚点自动备份（既有）
#   17:00 工作日     Win    A-data 日更机械        main         ①~⑨b：A股/指数/加密/ETF/财务/公告/快照
#   17:40 工作日     Win    A-data 期货机械        futures      期货日更 → 期货质检 → 原始层质检
#   22:40 每日       Win    A-data 研报机械        research     研报日更(--补漏) → 汇总 → 质检
#   03:30 每日       Win    A-data 原始层补拉      rawbackfill  补拉原始层 → 原始层质检
#   月度首个交易日    Win    A-data 月度池刷新      pools        池库体检 → 刷 5 个真时点月度池 → 复核
#                                                              （2026-10-18 起：触发器见 `安装编排任务.ps1`
#                                                               `-PoolsProbe`，守卫 `pools_guard` 收敛到
#                                                               「本月首个交易日当天或之后 + 本月未成功刷新」）
#   18:30 工作日     DSH    A-data 每日质检        —            读机械台账 → T1~T10/健康/门禁全量 → 主动筛查
#   22:30 每日       DSH    A-data 夜间质检复核    —            复核机械层遗漏 + 长期红处置 + 报告
#
# 判据：`scripts\v2\质检\日更自动化体检.py`（核任务在挂 + 载体覆盖配方步骤 + 关键参数）；
#       `%PY% scripts\v2\日更机械.py --plan` 打印本表实况（读 schtasks + schedule.json）。
# ══════════════════════════════════════════════════════════════════════════════
PHASES = ("main", "ingest", "derive", "crypto", "cryptonight", "cryptobatch", "cryptofact",
          "cryptoarchive", "futures", "research", "rawbackfill", "pools")

# ══════════════════════════════════════════════════════════════════════════════
# 相位 → 载体（2026-11-18 加，**DEF-20261110-89**）
#
# 病灶：`cryptonight`（n0~n4 七步）在源码里是**完整的可执行相位**，但
# `apps\dsh_data_daily\tasks.json` 里 **一条都不调度它** ⇒ 单里的验收判据
# （`rg -n "cryptonight" tasks.json 日更机械.py` 要么有载体、要么源码标退役）**两边都不满足**：
# 它既没载体、又没标退役 ⇒ 「有相位、没载体」这种**沉默的半成品**就永远没人发现。
# 口径（AGENTS.md 原文 + 老板 2026-10-31 令）：cryptonight **保留作手动补跑/夜间兜底，不删实现**；
# 加密"每天一次"的主载体是 `cryptobatch`（08:30）。⇒ 正解 = **显式登记"手动/无 cron 载体"**，
# 并让判据能红：**声明与 tasks.json 实况必须一致**。
#
# 判据（`--phase-carriers` 出人读/机器视图，`--self-test` ⑬w 钉死）：
#   ① 三态：`"cron"` = tasks.json 里必须**有**任务跑该 phase；`"manual"` = 必须**没有**
#      （有 = 有人偷偷排了 cron 却没改这张表 ⇒ 红）；`"alias"` = 由别的 phase 的代表任务间接承载。
#   ② 表必须**覆盖 PHASES 全集**（新增相位不登记 ⇒ 红）。
#   ③ 反向也判：tasks.json 里出现的 `--phase X` 若 X 不在 PHASES 里 ⇒ 红（拼错相位名不会被静默吞）。
# ⚠️ 别把这张表当"文档"来抄：真值永远是 tasks.json，这张表只声明**期望**。
#: 相位 → 载体声明（见上：cron / manual / alias）
PHASE_CARRIERS: dict[str, tuple[str, str]] = {
    "main":        ("manual", "分相位 cron 之后没有整链任务用 --phase main（缺省值）；"
                              "要整链重跑就手动 `--phase main`"),
    "ingest":      ("cron", "17:00 工作日（daily-ingest）"),
    "derive":      ("cron", "01:30 + 18:30（derive-0130 / derive-1830）"),
    "crypto":      ("cron", "15:15 带闸重试（crypto-retry-1515）；11:15 槽 2026-12-23 删（WAIT-20261222-01："
                            "cryptofact 10:40 最坏 150min，与 11:15 同域重试结构性冲突）"),
    "cryptobatch": ("cron", "08:30 每天一次（crypto-batch，加密主载体：只取数 b0/b0b/b0c/b0d）"),
    "cryptofact": ("cron", "10:40 每天一次（crypto-fact）：b1/b2/b3/b4/b7/b8/b9 事实链"
                           "（2026-12-20 从 cryptobatch 拆出，DEF-20261203-06 老板拍板③）"),
    "cryptoarchive": ("cron", "14:00 每天一次（crypto-archive-1400）：b5/b5b/b6 归档补跑"
                              "（2026-11-19 从 cryptobatch 拆出，老板拍板 A）"),
    "cryptonight": ("manual", "**无 cron = 设计**（DEF-20261110-89）：手动补跑/夜间兜底；"
                              "n0~n4 七步保留，别删实现也别偷偷排 cron"),
    "futures":     ("cron", "17:40 工作日（futures）"),
    "research":    ("cron", "22:40 每日（research）"),
    "rawbackfill": ("cron", "03:30 每日（rawbackfill）"),
    "pools":       ("cron", "09:00 每日（pools）"),
}

#: 🔴 **异步两族的分步清单**（2026-10-17 老板令「异步更新」）。
#: `ingest` = 从源拉数据（落**原始层 + 事实层**）—— 盘后第一时间跑，保**新鲜度**；
#: `derive` = **业务层**（DuckLake）的重计算 —— 夜间跑，不跟白天的活抢资源。
#: ⚠️ 两族**合起来必须等于 `main` 的全部 id**（判据在自检里：漏一个 = 某步永远不跑，
#: 而"某步没跑"在台账上表现为"那一步从没出现过"，不会自己报错 —— 必须由判据兜住）。
#: 🔴 **2026-10-23：`8d 公告事件派生` 从 derive 族移到 ingest 族**（紧跟它唯一的硬依赖 `8c`）。
#:   起因（实测）：`8c` 17:00 写完 `ducklake_ann`，而 `8d` 在 derive 族 01:30 才跑 ⇒
#:   **每天 17:00~次日 01:30 这 8.5 小时里 `fin` 三张公告投影表都滞后于 `ann_master`**，
#:   而 23:00 的质检正好落在这个窗口里 ⇒ 公告质检 `A5 派生一致性` **每天都红**
#:   （2026-10-23 实测：fin 10960 vs 投影 11025，投影多 65 行未派生）。
#:   常红判据 = 训练人忽略告警，正解是**让数据链自洽**（写完立即投影），不是给判据开口子。
#:   ⚠️ 副作用与取舍：`8c` 失败时 `8d` 因硬依赖 skipped ⇒ ingest 族整轮 FAIL —— 这是**要的**
#:   （公告日更挂了必须有人看）；旧形态"derive 次日兜底"并未真正兜住什么（8c 失败那天
#:   派生跑的是旧数据，A5 照样红）。
#: 🔴 **2026-11-07 加 `0d`（⓪d 会话回看归档）**：O1 台账水位的自动载体。
#:   `回看.py ingest` 此前**没有自动载体**（30 分钟任务 2026-11-03 被老板取消、文档说的
#:   「日更 ⓪d」代码里不存在）⇒ `日志质检.py` O1 一路红到 47.5h。它只写会话归档 + 日志水位
#:   （不碰 lake）⇒ 归 **`derive` 族**：那是**每日 7/7** 的族（01:30 / 18:30），
#:   而 `ingest` 族只在**工作日 17:00** 跑 ⇒ 挂 ingest 的话每个周末都有 72h 断采、O1 必红
#:   （实测周末确有会话活动；详见 `steps` 表里该步上方的三条依据）。与 `main` 同投影 ⇒ 自检 ③c 仍成立。
_INGEST_IDS = ("0", "1", "2", "3", "3g", "6", "6c", "6d", "6e", "8a", "8a2", "8c", "8d", "8f", "8g")
#: 🔴 2026-12-02（**DEF-20261202-08**）：**不往本族里塞 8d** —— 自检 ③a 钉着
#:   「ingest/derive 不重复归属（除前置检查 0）」，重复归属会让同一个非幂等步在两族各跑一次。
#:   8d 的"紧跟 ann_master 推进"改挂在 **rawbackfill 族的 `b1d`**（见该步注释）：03:30 的
#:   `b1 原始层补拉` 正是推进 ann_master 的那一步，`b1d` 紧随其后 ⇒ 窗口从"≤72h（等下一个工作日
#:   17:00）"压到**同一轮内**，比挂 derive（≤15h）更准，且不动两族归属。
_DERIVE_IDS = ("0", "0d", "4", "5", "5g", "7", "7b", "7g", "8b", "8e", "9", "9b")

sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT, lake_dir  # noqa: E402  (2026-10-17 三层架构迁移)
try:                                                            # 进程树收尾（2026-11-19 孤儿事故）
    import 进程树 as _进程树                                    # noqa: E402
except Exception:                                               # noqa: BLE001
    _进程树 = None                  # 缺件不阻断编排：退化成旧行为（只杀直接子进程）


def latest_fact_day() -> str:
    """事实层最新交易日（YYYYMMDD）—— 机械层所有 `--date` 都用它，不用"今天"。

    ⚠️ 为什么不用自然日：非交易日跑日更会拿到空切片 ⇒ `build-biz` 报 rejected，
    把"今天放假"误报成失败。事实层最新日才是"这一轮要处理到哪天"的真话。
    """
    base = FACT_ROOT / "1min"
    days = []
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        f = d / "data.parquet"                      # 归档月
        if f.exists():
            days.append((d.name, f))
            continue
        for g in d.glob("*.parquet"):               # 当月逐日
            days.append((g.stem[:10], g))
    return max(days)[0].replace("-", "") if days else datetime.now().strftime("%Y%m%d")


#: 会**写 lake / 事实层**的日更脚本（硬约束 4：同一 catalog 的写方永不并发）。
#: 本编排器启动前要确认这些都不在跑 —— 否则两个日更链并发写库会损坏数据。
#:
#: 🔴 **2026-10-14 23:45 修死锁（实测事故）**：本表原先还含 `"日更机械.py"` 与 `"backup"`，造成
#: **两条编排器互等、双双跑到 2400s 上限**（`--phase research` 等 88 次、`--phase main` 等 76 次，
#: 23:00 的 DSH 任务并发拉起两条；日志实测两者都把对方列进"写方"）。两处删改理由：
#:   ① **`日更机械.py` 不该在这里** —— 编排器之间已由**文件锁** `_state/.mech.lock` 串行化
#:      （锁是权威且 fail-closed），再按进程表互相阻塞就是**循环等待**：A 等 B、B 等 A，永不结束。
#:      ⇒ 删掉；进程表只保留"抓**非锁感知**的外部写方"这个用途（DSH 会话直接跑的落地脚本）。
#:   ② **`backup` 不该在这里** —— 快照是**纯读者**：它不碰任何 DuckLake catalog、不取任何写锁，
#:      并发只影响**它自己**的一致性，**不可能损坏日更写入**（硬约束 4 管的是"两个写方"）。
#:      实测代价：机械盘上一份快照 **68~69 分钟**，每小时都有 ~70 分钟存在"写方"⇒ **日更几乎永远等不到窗口**
#:      （今天 17:00 整日更 rc=1 = 等待 114 次从未 finish）。
#:      ⇒ 改成只认 `backup restore`（它**会覆盖整仓**，是真写方）。
#: ⚠️ **残留风险（已登记，未解决）**：快照若与湖写入并发，**快照自身**可能捕获"catalog 与 data 不同步"
#: 的一刻。这是 `backup` 自己的一致性问题，应由 backup 侧解决（写前查锚点/写后自检），
#: **不该用"堵死日更"来回避**。见 工作区\期货链路修复_20261014\交接工单_20261014.md §6。
WRITERS = (
    "分钟腾讯日更.py", "复权因子xdxr.py", "派生频率落地.py",
    # 🔴 2026-11-18（DEF-20261110-06 / -20261113-06，外域补丁由 dev-crypto-rebuild 出稿）：
    #    加密三层链的**业务层写方**原先一个都不在表内 ⇒ `other_writer_running()` 看不见它们。
    #    事故形态：2026-11-10 17:54 C15 报「17 单元分叉」时 `.mech.lock.crypto` 是一把**死锁**
    #    （pid 30212、心跳停 7,943s），真正在写库的是另一会话的 `加密事实层.py --from-raw` +
    #    `加密重建.py --load-day` —— 既不取锁、也不在本表 ⇒ 从任何守卫视角都是"没人写"。
    #    `加密归档源.py` 更是**完全无锁**（实测用显式列名 INSERT 往 funding 插 39 万行、
    #    src 全 NULL，见 DEF-20261118-08）⇒ 至少要让它能被别人看见。
    "加密日更.py", "加密事实层.py", "加密重建.py", "加密归档源.py",
    "ETF日更.py", "指数日线腾讯.py", "公告日更.py", "公告事件派生.py",
    "财务免费源日更.py", "财务指标工厂.py", "财务时点事件落地.py",
    # 🔴 2026-12-06 加（DEF-20261205-01 挂链）：TradFi 永续日更写 `ducklake_tradfi`（第 10 个 lake）。
    #    默认命令**真写库**（元数据 + 日线 + import_log + notify_backup）⇒ 必须能被别的会话看见；
    #    只读形态见 `WRITERS_NOUNLOCK`（--plan/--status/--self-test/--dry-run 不建写连接）。
    "TradFi日更.py",
    "build-biz", "build-ind",
)
# 🔴 2026-10-19 摘除 **`日切片落地.py`**（幽灵写方）：它**不在任何执行链**（`日更机械.py` 的步骤表里
#    零命中、`日更编排.md` 零命中），上游 tushare 凭据**双死**（官方 `40101` / 自建代理 `token已过期`），
#    实际永不运行；唯一存在感就是在本表里，让"它在跑"这件事**无法从进程表上区分真伪**。
#    同批处置：给它加了退役守卫（默认 rc=2，`--force-legacy` 才跑）⇒ 摘除本表**不降低安全性**
#    （退役的通道本来就不该持有"阻塞日更"的权力）。另三个死通道（复权因子落地/财务数据落地/
#    指数成分月度落地）本来就不在本表，同样加了退役守卫 —— 见 `scripts\v2\质检\日更自动化体检.py` ⑧ 组。


#: **无锁写方**：命令行里带这些旗标 ⇒ 只写原始层、**全程不建 duckdb 连接**，因此
#: **不是** catalog 写方，不该阻塞任何人（判据 = 该脚本 `--self-test` 里的 AST 源码断言 +
#: 2026-10-19 实测 8 路并发写失败 0）。
#:
#: 🔴 为什么必须显式区分（2026-10-19 实测的**假阳性**）：生产侧 8 路 `--raw-only` 历史回补
#: 正在跑（`工作区\加密历史回补_20261019\`），`other_writer_running()` 把它们**全部**算成
#: "阻塞写方 加密日更.py" ⇒ 任何 phase 的写锁守卫都会以为"有 8 个写方在抢库"。
#: 旧口径对 `加密日更.py` 只能整脚本算写方（缺省路径确实写 lake），两阶段后 c1 就是
#: `--raw-only` ⇒ **必须按旗标判**，否则 c1 自己会被别的 c1 挡住（"取数被入库拖住"换个形态复现）。
WRITERS_NOUNLOCK = (
    ("加密日更.py", "--raw-only"),
    # 2026-11-18（外域补丁）：`加密重建.py` 的**只读动作** —— 只读 lake / 打印，不写业务层、不取锁。
    # 为什么必须豁免：`加密重建.py --verify` 全量要跑 10+ 分钟，按"写方"算会把整条日更链挡在门外
    # （正是上面 :496-500 记的那类假阳性）。`--dry-run` 是"任何动作的空跑"，同样不该阻塞。
    ("加密重建.py", "--verify"), ("加密重建.py", "--status"), ("加密重建.py", "--audit"),
    ("加密重建.py", "--print-ddl"), ("加密重建.py", "--self-test"),
    ("加密重建.py", "--self-test-ledger"), ("加密重建.py", "--dry-run"),
    # 2026-12-06（DEF-20261205-01 挂链）：`TradFi日更.py` 的只读入口 —— 都不写 raw/fact/lake
    # （`--plan/--status/--self-test` 只读；`--dry-run` 是任何动作的空跑），按写方算会造成假阳性。
    ("TradFi日更.py", "--plan"), ("TradFi日更.py", "--status"),
    ("TradFi日更.py", "--self-test"), ("TradFi日更.py", "--dry-run"),
)


def _has_flag(cmd: str, flag: str) -> bool:
    """命令行里是否有这个**独立旗标**（防 `--raw-only` 被 `--raw-only-ish` 之类子串误命中）。"""
    return re.search(r"(^|\s)" + re.escape(flag) + r"(\s|$)", cmd or "") is not None

#: 只在**特定子命令**下才是写方的（子串匹配整条命令行）——
#: `backup auto`/`snapshot`/`list`/`verify`/`prune`/`anchor` 全是只读或只写目标盘，**唯 `restore` 覆盖整仓**。
WRITERS_SUBCMD = ("backup restore",)



# ══════════════════════════════════════════════════════════════════════════════
# 写方探测：按 **argv[1]** 判，不按整条命令行子串判（2026-11-20，DEF-20261120-14）
#
# 病灶（实测）：`门禁.py --affect scripts/v2/落地/加密归档源.py` 这条**只读**命令，
# 因为命令行里出现了 `加密归档源.py`，被旧口径判成"外部写方在写" ⇒ 取 crypto 写锁空等
# 180~240s 后 rc=3。同族还有 `加密重建.py --self-test`（只写 scratch）、`--dry-run`、
# 各质检入口 —— 它们都只是"参数里点了那个文件名"。
#
# 新口径（三条，方向只许更严）：
#   ① **argv[1] 的 basename 精确等于写方脚本名** 才算候选（`build-biz`/`backup` 这类
#      md_tools 子命令同样是 argv[1]，天然包含在内）；
#   ② 两条**否决**：argv[1] 是只读入口（`门禁.py` / `*质检.py` / `*体检.py` / `*对拍.py` 等）
#      ⇒ 不算；写方脚本带"只读旗标"（`--self-test` / `--dry-run` / `--status` / `--verify` …）
#      **且**不带写旗标（`--apply` / `--execute` / `--redo` / `--load-day` …）⇒ 不算；
#   ③ **拿不准就当写方**：argv 解析不出脚本（`python -c …` / `-m …`）⇒ 回落旧的整串匹配。
#      ⚠️ 这一条是刻意的保守项：探测的作用是防"非锁感知写方"，误判的代价是**多等**，
#      漏判的代价是**两个写方同时写同一个 catalog** —— 两者不对称，所以宁可多等。
#
# ⚠️ `--json` **不构成**"不算写方"的理由（与工单措辞的差异，方向更严）：
#    `加密日更.py --datasets metrics --json` 是真写方，`--json` 只改输出格式。
# ══════════════════════════════════════════════════════════════════════════════
#: 只读入口（basename 精确匹配）：这些脚本只读 lake / 只跑判据 / 只读进程表，永远不是写方。
READONLY_ENTRIES = ("门禁.py", "加密质检.py", "加密事实层质检.py", "原始层质检.py",
                    "数据层质检.py", "日志质检.py", "公告质检.py", "研报质检.py", "期货质检.py")
#: 只读入口（basename 后缀匹配）：体检 / 对拍 / 回归这类判据脚本。
READONLY_ENTRY_SUFFIX = ("体检.py", "对拍.py", "回归.py", "自检.py")
#: "只读旗标"：写方脚本带这些 ⇒ 该次运行不写库（`--verify`/`--audit`/`--print-ddl` 是只读动作）。
READONLY_FLAGS = ("--self-test", "--self-test-ledger", "--dry-run", "--status",
                  "--verify", "--audit", "--print-ddl", "--plan", "--no-land")
#: "写旗标"：出现任何一个 ⇒ 仍是写方（哪怕同时带了只读旗标，也按写方算）。
WRITE_FLAGS = ("--apply", "--execute", "--redo", "--force", "--fix-src", "--load-day",
               "--maintain", "--emit-day-source", "--recompute-units", "--refresh")

#: 最近一次 `other_writer_running()` 的**候选明细**（含被判"不算写方"的），只供留痕，不参与判定。
_PROBE_LAST: list = []


def split_argv(cmd: str) -> list:
    """把 Windows 命令行切成 argv（够用即可：认双引号，切不开就给空 ⇒ 调用方回落整串匹配）。"""
    cmd = (cmd or "").strip()
    if not cmd:
        return []
    try:
        import shlex
        toks = shlex.split(cmd, posix=False)
    except ValueError:
        return []
    out = []
    for t in toks:
        if len(t) >= 2 and t[0] == t[-1] and t[0] in ("\"", "'"):
            t = t[1:-1]
        out.append(t)
    return out


def argv_script(argv: list) -> str:
    """argv 里的**被执行的脚本/子命令**（通常是 argv[1]）；解析不出 ⇒ ""（⇒ 调用方回落整串）。"""
    if len(argv) < 2:
        return ""
    a1 = argv[1]
    if a1.startswith("-"):
        return ""                       # `python -c …` / `-m …`：没有脚本路径 ⇒ 拿不准
    return a1


def _base_of(p: str) -> str:
    """basename（兼容正反斜杠 + 大小写归一）。"""
    s = (p or "").replace("/", "\\")
    return os.path.normcase(s.rsplit("\\", 1)[-1].strip())


def _is_readonly_entry(base: str) -> bool:
    b = os.path.normcase(base or "")
    if b in {os.path.normcase(x) for x in READONLY_ENTRIES}:
        return True
    return any(b.endswith(os.path.normcase(s)) for s in READONLY_ENTRY_SUFFIX)


def writer_probe(cmd: str) -> dict:
    """命令行 → 探测结论（纯函数，可单测）。

    返回 `{"hit": bool, "name": 写方名|"", "argv1": str, "verdict": 真写方/只读入口/自检模式/非写方/回落整串}`
    """
    argv = split_argv(cmd)
    a1 = argv_script(argv)
    if not a1:                                    # ③ 拿不准 ⇒ 回落旧口径（保守）
        for script, flag in WRITERS_NOUNLOCK:
            if script in (cmd or "") and _has_flag(cmd or "", flag):
                return {"hit": False, "name": "", "argv1": "", "verdict": "自检模式"}
        for w in WRITERS:
            if w in (cmd or ""):
                return {"hit": True, "name": w, "argv1": "", "verdict": "回落整串"}
        for w in WRITERS_SUBCMD:
            if w in (cmd or ""):
                return {"hit": True, "name": w, "argv1": "", "verdict": "回落整串"}
        return {"hit": False, "name": "", "argv1": "", "verdict": "非写方"}

    base = _base_of(a1)
    if _is_readonly_entry(base):                   # ②-a 只读入口
        return {"hit": False, "name": "", "argv1": a1, "verdict": "只读入口"}
    if base == os.path.normcase("backup") and "restore" in [x.lower() for x in argv[2:3]]:
        return {"hit": True, "name": "backup restore", "argv1": a1, "verdict": "真写方"}
    name = ""
    for w in WRITERS:
        if base == _base_of(w):
            name = w
            break
    if not name:
        for w in WRITERS_SUBCMD:
            _sub = w.split()
            if base == _base_of(_sub[0]) and len(_sub) > 1 and \
                    _sub[1].lower() in [x.lower() for x in argv[2:3]]:
                name = w
                break
    if not name:
        return {"hit": False, "name": "", "argv1": a1, "verdict": "非写方"}
    # ②-b 自检/干跑模式：带只读旗标且不带写旗标 ⇒ 不算写方
    if any(_has_flag(cmd or "", f) for f in READONLY_FLAGS) and \
            not any(_has_flag(cmd or "", f) for f in WRITE_FLAGS):
        return {"hit": False, "name": name, "argv1": a1, "verdict": "自检模式"}
    for script, flag in WRITERS_NOUNLOCK:          # 既有的"无锁写方"豁免（两阶段取数）
        # ⚠️ 带写旗标时**不适用**：`加密重建.py --verify --load-day X` 仍然会写库
        if base == _base_of(script) and _has_flag(cmd or "", flag) and \
                not any(_has_flag(cmd or "", f) for f in WRITE_FLAGS):
            return {"hit": False, "name": name, "argv1": a1, "verdict": "自检模式"}
    return {"hit": True, "name": name, "argv1": a1, "verdict": "真写方"}


def other_writer_running() -> list[tuple[int, str]]:
    """→ 正在跑的**别的**日更写方 `[(pid, 脚本名)]`；空 = 可以安全开工。

    为什么需要（2026-10-14，硬约束 4 + 老板"DB 是高危"）：机械层下沉到 Windows 计划任务后，
    它与 DSH 会话任务**可能同时触发**（旧 prompt 的任务仍在跑日更链）——两个写方并发写同一 catalog
    是明确禁止的。本守卫让机械层**让路**而不是抢写：检测到写方就等，等不到就退出（rc=3，不写库）。

    ⚠️ **返回 pid**：自检要断言"自己的 pid 不在结果里"（首版只返回名字，于是断言写成
    `"日更机械.py" not in hits` —— 在**另一次运行正在进行**时必然失败，是断言设计错而非守卫错）。
    🔴 **必须同时排除父进程**（2026-10-14 实测）：`.venv\\Scripts\\python.exe` 是 **redirector**，
    它 spawn 真正的 python 后才执行脚本 ⇒ 进程表里会出现**两条 cmdline 完全相同**的记录
    （父 = redirector，子 = 真解释器）。只排除自己的 pid 会把自己的父当成"别的写方"
    ⇒ **每次运行都自己等自己**（15 分钟后 rc=3 退出，Windows 任务永不工作）。
    """
    me = os.getpid()
    exclude = {me}
    try:
        exclude.add(os.getppid())          # venv redirector（父）—— 见上
    except Exception:                                               # noqa: BLE001
        pass
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='md_tools.exe'\" | "
             "ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.CommandLine)\" }"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception:                                               # noqa: BLE001
        return []                       # 拿不到进程表 ⇒ 不阻断（宁可跑，也不因为查询失败停摆）
    hits: list[tuple[int, str]] = []
    _PROBE_LAST.clear()
    for ln in (r.stdout or "").splitlines():
        parts = ln.split("\t", 2)
        if len(parts) != 3:
            continue
        try:
            pid, ppid = int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            continue
        if pid in exclude or ppid in exclude:      # 自己 / 自己的父（redirector）/ 自己的子
            continue
        pr = writer_probe(parts[2])
        if pr["hit"]:
            hits.append((pid, pr["name"]))
        elif pr["name"] or pr["verdict"] != "非写方":
            # 被判"不算写方"的候选也留痕（只读入口 / 自检模式 / 回落整串）—— 事后可核
            _PROBE_LAST.append({"pid": pid, "argv1": pr["argv1"], "why_verdict": pr["verdict"],
                                "name": pr["name"]})
    return sorted(set(hits))


# ══════════════════════════════════════════════════════════════════════════════
# 全仓 basename 索引（自检 ① 用）—— **必须剪掉 junction / reparse point**
# 2026-11-06（b4 两红归因，Lead 批准「修 bug + 更严」，不是放宽）
#
# 为什么（实测，不是理论）：①步只用这个索引回答"并发守卫名单里的脚本都在盘上吗"。
# 旧实现 `os.walk(ROOT)` 会**穿过工作区的 260 个 junction** 进 `G:\A-data_archive`（**机械盘**）：
# 全仓 431,992 个文件里 **46,731 个文件 / 15,919 个目录其实在机械盘上**
# （工作区含 junction = 61,883 文件 / 1.51s；排除后 = 15,152 文件 / 0.15s）⇒ 单这一项 **41.38s**，
# 而且**冷热差 3.0x**（同一次 walk 35.20s 冷 → 11.80s 热）⇒ 一台机器忙一点就撞穿本聚合器的
# 300s 单目标超时（2026-11-06 04:09 实测 rc=124，`工作区\数据运维\20261106\b4两红归因.md`）。
# 剪掉之后：walk **13.62s（-67%）**、自检 **98.33s → 83.33s**，① 判据结果**不变**
# （WRITERS 的 11 个 .py 全在 `scripts\v2\落地\` 实目录里）。也符合 AGENTS「扫工作区先排除 junction」。
# 🔴 方向是**更严**：存档里若留着一份同名旧副本，旧实现会让"已删掉的写方"看起来还在（假 PASS）；
#    剪掉后骗不过去。判据 = `--self-test` ①b（夹具：junction 里的幽灵写方必须看不见）
#    + ①c（真仓：walk 的跳过数与工作区独立计数对得上）。
# ══════════════════════════════════════════════════════════════════════════════
def is_reparse_point(p: str) -> bool:
    """`p` 是否 reparse point（junction / symlink）。

    ⚠️ **junction 不算 symlink**：`os.path.islink()` 只认 `IO_REPARSE_TAG_SYMLINK`，而工作区那
    260 个是 `IO_REPARSE_TAG_MOUNT_POINT`（`st_reparse_tag = 0xa0000003`）⇒ 只看 islink 的话
    `os.walk(followlinks=False)` 照样会走进去（2026-11-06 实测）。必须看 `st_reparse_tag`。
    """
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return bool(getattr(st, "st_reparse_tag", 0)) or os.path.islink(p)


def walk_basenames(top, *, skip_reparse: bool = True, scan=None,
                   is_reparse=None) -> tuple[set, int]:
    """一次遍历建 `normcase(basename)` 索引 → `(names, skipped_reparse_dirs)`。

    `scan` / `is_reparse` 只为自检注入夹具（产线留空 ⇒ 走 `os.walk` + 真判定）。
    剪枝写法是 `dn[:] = keep`（**就地改 dirnames** ⇒ `os.walk` 不下钻），不是"过滤结果"。

    ⚠️ 2026-11-18 试过给调用方加"集齐要查的名字就提前收工"（想省冷缓存那 54.5s），
    **当场被自检 ①c 抓到**：`skipped`（剪掉的 junction 计数）会归零 ⇒ 与"工作区深度1 独立计数 260"
    对不上 ⇒ ①c 红。⇒ 提前收工与 ①c 的旁证口径**不兼容**，已回退；要提速只能另找路
    （别再把主意打到这个函数的遍历面上）。
    """
    scan = scan or os.walk
    _rep = is_reparse or is_reparse_point
    names: set = set()
    skipped = 0
    for dp, dn, fn in scan(str(top)):
        if skip_reparse:
            keep = []
            for d in dn:
                if _rep(os.path.join(dp, d)):
                    skipped += 1          # 计到就剪掉：**不下钻**（存档/快照不参与判据）
                else:
                    keep.append(d)
            dn[:] = keep
        for f in fn:
            names.add(os.path.normcase(f))
    return names, skipped


def count_reparse_dirs(top, depth: int = 1) -> int:
    """**独立实现**（自己 scandir、不剪枝）数 `top` 下 `depth` 层内的 reparse 目录。

    只给自检 ①c 做旁证：剪枝被删 ⇒ `walk_basenames` 的 `skipped` 会归零而这里仍 >0 ⇒ 判红。
    计到就不再下钻（与剪枝口径一致，避免把 junction 里面的东西算进来）。
    """
    n, frontier = 0, [str(top)]
    for _ in range(max(0, depth)):
        nxt = []
        for d in frontier:
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                        st = e.stat(follow_symlinks=False)
                        if getattr(st, "st_reparse_tag", 0) or e.is_symlink():
                            n += 1
                        else:
                            nxt.append(e.path)
                    except OSError:
                        continue
        frontier = nxt
    return n


def writer_hit(cmd: str) -> str | None:
    """命令行 → 命中的**阻塞写方**名字；None = 不是写方（可以并发）。

    🔴 抽成纯函数是为了**可单测**（2026-10-14 死锁事故的教训）：
    "哪些进程算写方"必须能直接被断言 ——
      · `backup auto|snapshot|list|verify|prune|anchor` ⇒ **None**（纯读者/只写目标盘，不碰 catalog）
      · `backup restore` ⇒ 命中（**它会覆盖整仓**，是真写方）
      · 别的 `日更机械.py` ⇒ **None**（编排器之间由**文件锁**串行；按进程表互相阻塞 = 循环等待）
      · `加密日更.py --raw-only` ⇒ **None**（两阶段的第一阶段：只取数 + 落原始层，**不建 duckdb 连接**，
        见 `WRITERS_NOUNLOCK` —— 2026-10-19 起这是 c1 的形态，把它当写方会让"取数"重新被"入库"拖住）
      · `加密日更.py`（缺省路径 / `--from-raw`）⇒ 命中（两者都写 `ducklake_crypto`）
    """
    pr = writer_probe(cmd)
    return pr["name"] if pr["hit"] else None


def _force_utf8(stream=None):
    """把输出流切成 UTF-8（errors=replace）—— **为什么必须有**（2026-10-15 实测事故）：

    写锁的「等锁/让路」提示里有 `\\u23f3`（⏳），日志/文件里还有 🔴 🆕 等字符。
    当 stdout 是**管道/文件**且**没有**设 `PYTHONIOENCODING` 时，Windows 上默认编码是
    **gbk（cp936）** ⇒ `print("⏳ …")` 抛 `UnicodeEncodeError`，**把"排队等锁"变成"崩溃"**。
    实测：`--with-lock` 撞上别人持锁（09:00 那轮 crypto 正在跑）⇒ rc=1 +
    `UnicodeEncodeError: 'gbk' codec can't encode character '\\u23f3'`；
    而 Windows 计划任务的命令行是 `python.exe …\\日更机械.py --phase crypto`（**不带** PYTHONIOENCODING）
    ⇒ **这是产线可达路径**，不是我的临时环境问题。
    ⇒ 启动即切 UTF-8；`errors="replace"` 保证任何怪字符都不会再让编排器崩掉。
    `stream` 参数只为自检可测（传一个 GBK 流进来断言它被切成 UTF-8）。
    """
    for s in ([stream] if stream is not None else (sys.stdout, sys.stderr)):
        if s is None:
            continue
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                           # noqa: BLE001
            pass
    return stream


def _step_tail(s) -> str:
    """把一步的结果拼成可判文本（优先完整输出，其次 tail 3 行）——给 classify_pending 用。"""
    if isinstance(s, dict):
        if s.get("out"):
            return str(s["out"])
        t = s.get("tail")
        if isinstance(t, (list, tuple)):
            return "\n".join(str(x) for x in t)
        return str(t or "")
    return ""


#: 「脚本自陈没跑完」的机器可读标记 —— **判 pending 的唯一入口**（别在别处再写一份）。
#: 🔴 2026-10-17 扩充（Stage 0，老板当日批）：`c3` / `b1` 与 `c1` 是**同一个语义类**，
#:    此前只认 c1 的两种写法 ⇒ 实测 4 天里 `c3` 的 `--limit` 用尽被记成"真失败" **47 次**、
#:    `b1` 的每晚预算用尽被记成"真失败" **3/3 晚**（假失败把 FAIL 读数灌了水）。
PENDING_MARKERS = (
    "预算窗口耗尽",       # 加密日更 c1：预算切在标的中途
    "budget_exhausted",   # 机器码（加密归档源 / 期货日更）——⚠️ 只写裸词，同时匹配
    "limit_reached",      #   人读形态 `code=xxx` 与 JSON 形态 `"code":"xxx"`（2026-10-17 实测踩过：
    "剩余未跑",           #   只写 `code=limit_reached` ⇒ 真实输出是 `"code":"limit_reached"` ⇒ 判据漏认）
    "未跑完",             # 加密日更 c1 收尾行「完成（**未跑完**）：…」
    "没跑完",             # 原始层补拉 b1 收尾行「判读：没跑完（…下一晚继续）」
    # 🔴 2026-10-22 加（IMP-20261021-04，实测 24 轮/天假 FAIL）：加密日更 `--raw-only` 的
    #    收尾行改成 `｜失败 0｜未跑(预算) 645`（加密日更.py:2526），**一个既有标记都不命中** ⇒
    #    2026-10-21 全天 27 轮 `--phase crypto` 全记 FAIL，而其中大半只是「预算用尽、下轮续」
    #    （设计允许的滚动推进）。同一天 `--phase cryptonight` 又因撞锁 SKIP(busy) ⇒
    #    「机械层 FAIL 33 次」这个复盘读数被灌了水。
    #    ⚠️ 半角/全角括号都收：脚本现写半角 `(预算)`，日志里出现过全角转写，只收一种会再漏。
    #    ⚠️ **不放宽**：同一行若带 `原始层写失败 N 次`（N>0）仍必须判真失败 —— 见
    #    `PENDING_BLOCKERS` 的 `失败\s*[1-9]`（实测 `写失败 1412 次` 会被它拦下，回归用例 ⑱）。
    "未跑(预算)",
    "未跑（预算）",
    # 🔴 2026-11-19 加（**DEF-20261119-02**，b6 的「预算/内层超时」被记成真失败）：
    #    `b6` = `加密覆盖自愈.py --max-days 1 --budget 300`，它到点**优雅退出 rc=1**（设计如此，
    #    见步定义处 2026-11-13 的注释：`--budget` 300 < 步超时 700 ⇒ 绝不被硬砍成 rc=124），
    #    但收尾只打 `⏱ 内层超时 …` / `⏱ 预算用尽 ⇒ 剩余…留给下一轮` / `仍有缺口，下一轮续`
    #    —— **旧标记表一个都不命中** ⇒ 2026-11-18 12:47 那轮 `failed=['b6']`、verdict=FAIL，
    #    而它的真实来因是**已知不可解的算术**：单日 8 档 vision + 4 统计族 ≈ 732s ≫ 300s
    #    （⑬t 末行 + DEF-20261111-20 / DEF-20261112-09）⇒ 与 b5 的「预算窗口耗尽」同口径，记 pending。
    #    ⚠️ **只收这两个字面量，绝不收裸词「超时」**（全仓 grep 实测：这两串的唯一生产端来源就是
    #    该脚本）—— 编排器自己打的 `⏱ 超时（>700s）—— 已按失败计`（步时钟硬砍，rc=124）必须仍判
    #    FAIL（⑬t 的语义；回归 ⑦c-6② 钉死）。`PENDING_BLOCKERS` 照旧一票否决（真失败优先）。
    #    ⚠️ 第一条**不带 `⏱ ` 前缀**：收尾行是「⏱ **本轮**内层超时 N 次（…）」，带前缀的写法匹配不到它，
    #    而台账 re-read 时 tail 只剩末尾几行（回归 ⑦c-6⑥ 钉死这种形态）。
    "内层超时",
    "⏱ 预算用尽",
    # 🔴 2026-12-01 加（**DEF-20261201-12 ②**，Lead 批：b6「真缺口只补一批」被记成真失败）：
    #    生产端 = `加密覆盖自愈.py` 收尾行的**真实缺口**分支（唯一；全仓 grep 除本文件注释/夹具外 0 命中）。
    #    实测形态（`机械_cryptoarchive_20261201-215742.json` 的 b6 tail 逐字）：
    #      `[加密覆盖自愈] 复检：kline 缺 0｜统计族缺 3（补前 3）⇒ 仍有缺口，下一轮续`
    #    ⇒ 记 pending（verdict=PARTIAL），不再记 FAIL。**不是放宽**，三条边界写死：
    #      ① `PENDING_BLOCKERS` 一票否决（子步带 `失败 3` / `failed=1` / `partial_fail` ⇒ 仍 FAIL）；
    #      ② 步时钟硬砍 `⏱ 超时（>700s）—— 已按失败计`（rc=124）⇒ 仍 FAIL（该行不含本标记）；
    #      ③ rc=0 永不算 pending（`classify_pending` 第一道闸）；PARTIAL 仍非 0（exit=4）、
    #         体检 ⑫ 仍非 success。
    #    ⚠️ **T+1 未发布方向不由本标记兜**：producer 只剩未发布窗口时会自己 rc=0 ⇒ b6 记 PASS；
    #       本标记只负责"真缺口、已补一批、明天继续"这一族。
    "仍有缺口，下一轮续",
)

#: 「脚本自报有失败」——命中即**一律判真失败**（真失败优先于"没跑完"，这是不许放宽的那一条）。
PENDING_BLOCKERS = (
    r"failed=([1-9]\d*)",   # 加密族逐数据集统计（人读）
    r"partial_fail",        # 机器码：有失败项（人读 `code=` / JSON `"code":"` 两种形态都收）
    r"失败\s*[1-9]",        # 中文汇总行「…｜失败 3｜未跑 2…」
    # 🔴 2026-10-22 补三条（**prod 队友只读验收实测**，IMP-20261021-04 的收口）：
    #   加了 `未跑(预算)` 标记之后，以下三种**真实生产形态**会从 blocker 的缝里漏过去
    #   （旧 `失败\s*[1-9]` 只认"失败"后面直接跟数字）：
    #   ② `✗ kline BTCUSDT 失败：3`（冒号形态）
    #   ③ `3 项失败`（`加密日更.py:3214` 的真实收尾行形态，数字在"项失败"之前）
    #   ④ `原始层写失败 1412 次`（DEF-20261020-03 的现场；顺带显式写出来，别依赖 `失败\s*[1-9]` 的巧合）
    #   ⚠️ 这三条**只会让更多情况判 FAIL**（变严），不会把任何失败洗成 pending。
    r"失败\s*[：:=]\s*[1-9]",
    r"[1-9]\d*\s*项失败",
    r"写失败\s*[1-9]",
    # 🔴 2026-10-18 加（**包 B / D-04**）：`补拉原始层.py` 的**混合收尾行**
    #    「判读：FAIL（1 个域真失败，另有 1 个域没跑完）」——
    #    前三条**一条都不匹配**（人读路径不打印 `failed=`、不打印 `partial_fail`；`失败` 后面跟的是
    #    「，」「）」而不是数字），而裸词 `没跑完`（PENDING_MARKERS）**正好命中它自己** ⇒
    #    真失败被记成 `pending`、`failed` 为空、verdict 记 `PARTIAL`（读起来像"正常滚动推进"）。
    #    实测（in-vitro 真函数）：`classify_pending('…1 个域真失败，另有 1 个域没跑完…', 1)` → True（错）。
    #    裸词 `真失败` 的**唯一生产端来源**就是这条收尾行（全仓 grep：其余出现都在注释/docstring/
    #    `--self-test` 的断言文案里）⇒ 判据方向仍是"宁可判 FAIL 也不许吞真失败"（本包要修的就是吞）。
    r"真失败",
)


def classify_pending(tail, rc) -> bool:
    """这一步是「**没跑完**」还是「**真失败**」？→ True = 没跑完（pending）。

    🔴 为什么需要它（IMP-20261015-08，老板 2026-10-15 批）：加密域每小时那轮 `c1` 的 rc=1
    有**两种完全不同的来因**，原先在台账里都记 `failed=['c1']` ⇒
    ① **假失败**：预算窗口切在标的中途（脚本自己写"预算窗口耗尽 ⇒ 剩余 N 个标的未跑…这不是失败"）；
    ② **真失败**：某标的真的取数失败。
    两者混在一个 FAIL 里 ⇒ 复盘读数（"机械层 FAIL 数"）被 ① 灌水；而 ① 是**设计允许**的滚动推进。
    ⇒ 判定规则（**从严**，宁可判 FAIL 也不许吞真失败）：
      · rc 必须非 0（rc=0 一律不算 pending）；
      · 尾部必须出现**脚本自己写的机器可读标记**（见 `PENDING_MARKERS`，唯一入口）；
      · 尾部**不许**出现脚本自报的失败（见 `PENDING_BLOCKERS`：`failed=<非零>` / `code=partial_fail` /
        中文「失败 N」）—— 真失败优先；
      · `critical` 步一律不算 pending（关键步没跑完 = 整轮 FAIL，由调用方保证）。
    ⚠️ 这是**语义拆分**不是放宽：`pending` 既不是 PASS 也不进 failed，单独记成
    `verdict=PARTIAL` 并在台账里可见（不许当成功）。真失败仍 FAIL。

    🆕 2026-10-17（Stage 0）：标记表从"写死在函数里"提到模块级常量并补齐 c3/b1 两类；
    判据自检见 `--self-test` ⑦b 组的 ①~⑪（**含 2 条"改回旧行为必判红"的负例**）。
    """
    if rc in (0, None):
        return False
    t = str(tail or "")
    if not any(m in t for m in PENDING_MARKERS):
        return False
    return not any(re.search(p, t) for p in PENDING_BLOCKERS)


# ── 域级「真失败 / 未跑完」抽取（2026-11-23；WAIT-20261119-11）──────────────────────
#: 只认**下游脚本已经在打**的两种机器可读行（不给任何子脚本新增契约）：
#:   ① 门禁逐域分段头 —— `scripts\v2\质检\门禁.py:1775` `print(f"\n--- {n} (rc={rc}) ---")`；
#:   ② 补拉原始层逐域速览 —— `scripts\v2\补拉原始层.py` `[速览] <域>  <before>→<after> … rc=<rc>  <tag>`。
#: ⚠️ 认不出就返回空 —— **"抽不到"是未知，不是"没有失败"**（调用方用 `partial` 标注可能不全）。
_DOMAIN_GATE_RE = re.compile(r"^--- (.+?) \(rc=(-?\d+)\) ---$", re.M)
_DOMAIN_RAW_RE = re.compile(r"^\[速览\]\s+(\S+)\s.*?\brc=(-?\d+)\b", re.M)

#: `补拉原始层.py` 的「预算/超时用尽」机器码（该文件 `RC_NOT_FINISHED = -9`）——
#: **只有它算"没跑完"**；其余非 0 一律算真失败（与 `PENDING_BLOCKERS` 同一条从严口径）。
RC_NOT_FINISHED = -9


def _uniq(seq) -> list:
    """去重保序（纯函数；自检 ㉙a/㉙b 用）。"""
    out, seen = [], set()
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


#: 🆕 2026-12-01（DEF-20261108-05 老板批）：**归档滚动**的机器标记。
#: 生产端 = `补拉原始层.py::tail_digest()`（pool 域 -9 时 tag 写 `archive_pending cleared=N pending=M`）。
#: 判据：速览行 rc=-9 且行内含这个标记 ⇒ 进 `archive_pending`，**不进** `unfinished`。
ARCHIVE_MARK = "archive_pending"


def _dedup_archive(items) -> list:
    """按域去重（同域多行只留最后一条；保持出现顺序）。纯函数，自检 ㉙b 覆盖。"""
    out, idx = [], {}
    for it in items:
        d = it.get("domain")
        if d in idx:
            out[idx[d]] = it
        else:
            idx[d] = len(out)
            out.append(it)
    return out


def archive_only(dom) -> bool:
    """该步的域级明细里**只剩归档滚动**（没有真失败、也没有没跑完）⇒ True。

    用途（2026-12-01，DEF-20261108-05 老板批）：步级 rc 归一 —— pool 的 -9 是
    "滚动存量没爬完"，不是数据缺口；只剩它时应按 PASS 记（`rc_raw` 留原值，仍可审计）。
    ⚠️ 纯函数，自检 ㉙f 钉死；混有任何 failed/unfinished 都必须 False（真失败优先）。
    """
    if not isinstance(dom, dict):
        return False
    return (bool(dom.get("archive_pending"))
            and not dom.get("failed") and not dom.get("unfinished"))


def step_domains(text) -> dict:
    r"""从**一步的完整输出**里抽「域 → rc」，分成真失败 / 没跑完 / **归档滚动** 三族（纯函数）。

    🔴 为什么需要（WAIT-20261119-11，2026-11-23 夜间派单 ②）：
      编排器原先把一步的 rc 当整体报、**不点名是哪个域红的** ⇒ 11-21/11-22 两轮 rawbackfill 的
      b4（全项目门禁）真失败域（备份域 / 复盘域 / 会话异常 / 架构边界）只躺在**被截断的 tail** 里，
      调度台只看到 `b4[非关键] rc=1`。收尾行又恰好以「未跑完…不是失败」结尾 ⇒
      `apps\dsh_data_daily\engine.js::lastMeaningfulLine()` 自下而上抓到那句"非失败"当
      `runs.jsonl` 的 `reason.msg`，把**真失败**报成"不是失败"（本单 ② 的现场）。

    规则（从严，与 `classify_pending` 同族）：
      · 门禁分段头 `--- 域 (rc=N) ---`：**N≠0 ⇒ 该域真失败**（N=0 只是"跑过且绿"）；
      · 补拉原始层速览 `[速览] 域 … rc=N`：
          - `N=-9` 且行内含 `archive_pending` 标记 ⇒ **归档滚动**（pool 的滚动存量，不是缺口；
            带 `cleared=/pending=` 计数，解析不到就记 None —— **不编数字**）；
          - `N=-9` 其余 ⇒ **没跑完**（预算/超时用尽，设计允许）；
          - 其余 N≠0 ⇒ **真失败**；
      · 三族各自去重保序；**抽不到 = 空 = 未知**（绝不当"没有失败"用）。

    ⚠️ 只读输出、不改任何子脚本口径；台账/`--json` 新增字段是 additive，不动 `schema=1` 语义。
    🆕 2026-12-01（DEF-20261108-05）：`archive_pending` 是**第三族**，不是"没跑完"的子集 ——
      只剩它时步级 rc 归一 0（见 `archive_only` / `run_step`），真失败/没跑完的优先级不变。
    """
    t = str(text or "")
    bad = [m.group(1).strip() for m in _DOMAIN_GATE_RE.finditer(t) if int(m.group(2)) != 0]
    unf: list[str] = []
    arch: list[dict] = []
    for m in _DOMAIN_RAW_RE.finditer(t):
        d, rc = m.group(1).strip(), int(m.group(2))
        if rc == RC_NOT_FINISHED:
            _end = t.find("\n", m.start())
            line = t[m.start():] if _end < 0 else t[m.start():_end]
            if ARCHIVE_MARK in line:
                _c = re.search(r"\bcleared=(-?\d+)\b", line)
                _p = re.search(r"\bpending=(-?\d+)\b", line)
                arch.append({"domain": d,
                             "cleared": int(_c.group(1)) if _c else None,
                             "pending": int(_p.group(1)) if _p else None})
            else:
                unf.append(d)
        elif rc != 0:
            bad.append(d)
    return {"failed": _uniq(bad), "unfinished": _uniq(unf),
            "archive_pending": _dedup_archive(arch)}


def normalize_archive_rc(rc, dom, *, critical: bool = False,
                         locked: bool = False, budget_skip: bool = False) -> dict:
    """**步级 rc 归一**：只剩 archive_pending 时把 rc 记 0（纯函数，自检 ㉙j 钉死）。

    返回 `{"normalized": bool, "rc": int|None, "raw_rc": int|None}`：
    `normalized=False` ⇒ rc 原样、`raw_rc=None`（没有"原值"可留）。

    ⚠️ 三个**不归一**的例外（它们各自有更强的语义，不许被归档吞掉）：
      · `critical=True`（关键步没跑完仍是 FAIL）；
      · `locked=True`（撞门禁单例锁 = 一个域都没跑，不是"跑过且归档滚动"）；
      · `budget_skip=True`（尾段预留把步砍了 = 没跑完，不是归档滚动）。
    """
    if (rc not in (0, None) and not critical and not locked and not budget_skip
            and archive_only(dom)):
        return {"normalized": True, "rc": 0, "raw_rc": rc}
    return {"normalized": False, "rc": rc, "raw_rc": None}


_GATE_REUSE_RE = re.compile(r"复用\s+([0-9]{8}-[0-9]+-[0-9]+-门禁)")


def gate_reuse_info(out, *, state_dir=None) -> dict | None:
    """从 b4 的输出里认出「复用了哪一轮门禁」，并读那轮的 done/total/红域（纯函数）。

    🆕 2026-12-14（**DEF-20261211-01**）：`b4` 走 `--reuse-today` 时，它的红是**别人的红**
    （当夜那轮全量门禁的读数）。台账必须能一眼分辨「谁的红」，否则 rawbackfill 恒 FAIL、
    真数据故障会被噪声淹没（12-10~12-14 连续 6 晚都是这个形态）。

    返回 `{"run_id","done","total","reds","progress"}`；**不是复用分支 ⇒ None**。
    `reds` 来自 `_state\\门禁\\<run_id>.progress.json` 的逐域 rc（读不到就给 `[]` 并
    `progress=None`，**不猜**）。
    """
    m = _GATE_REUSE_RE.search(str(out or ""))
    if not m:
        return None
    rid = m.group(1)
    info = {"run_id": rid, "done": None, "total": None, "reds": [], "progress": None}
    try:
        base = Path(state_dir) if state_dir else (STATE / "门禁")
        p = base / f"{rid}.progress.json"
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            info["done"] = d.get("done")
            info["total"] = d.get("total")
            info["reds"] = [str(x.get("name")) for x in (d.get("domains") or [])
                            if x.get("rc") not in (0, None)]
            info["progress"] = str(p)
    except Exception:                                          # noqa: BLE001
        pass                    # 读不到就只报 run_id —— 归因信息少一点，但判定不受影响
    return info


def normalize_gate_reuse_rc(rc, out, *, critical: bool = False, locked: bool = False,
                            budget_skip: bool = False) -> dict:
    """**b4 复用分支的步级 rc 归一**（纯函数；与 `normalize_archive_rc` 同构）。

    口径（DEF-20261211-01 §6 逐字）：复用当夜门禁 ⇒ 记 `warn`（`rc` 记 0、`rc_raw` 留原值），
    整轮 verdict 不再因别人的红被拖成 FAIL；**自跑门禁照旧按 rc 判**。
    ⚠️ 三个不归一的例外与归档同源：`critical` / `locked`（一个域都没跑）/ `budget_skip`（没跑完）。
    ⚠️ 负例（判据不许变瞎）：b1/b2/b3 真失败时整轮仍 FAIL —— 这里只动 **b4 自己那一格**。
    """
    if rc in (0, None) or critical or locked or budget_skip:
        return {"normalized": False, "rc": rc, "raw_rc": None, "info": None}
    info = gate_reuse_info(out)
    if info is None:
        return {"normalized": False, "rc": rc, "raw_rc": None, "info": None}
    return {"normalized": True, "rc": 0, "raw_rc": rc, "info": info}


def failed_domains(results) -> dict:
    """整轮聚合 → `{"failed":[(步,域)], "unfinished":[(步,域)], "archive_pending":[{…}], "partial":bool}`。

    先读运行时已抽好的 `step["domains"]`（真跑路径在 `run_step` 之后立刻算，**输入是完整 out**）；
    老台账/夹具没有该字段 ⇒ 退回从 `_step_tail()` 现抽，并把 `partial=True`
    （台账只留末尾十几行 ⇒ **可能抽不全**，读的人要以该步「完整输出」日志为准）。
    `partial` 只标"可能不全"，**不降低任何判定**：抽不到的域不会因此变成绿。

    🆕 2026-12-01（DEF-20261108-05）：`archive_pending` 是**第三族**（归档滚动，带
    cleared/pending 计数），与 `unfinished` 分开记；`rc=0` 但带 archive 的步也照聚
    （pool 只剩归档滚动时步级 rc 归一 0，若按"rc=0 直接跳过"会把 counts 丢掉）。
    """
    bad, unf, arch, partial = [], [], [], False
    for s in results:
        dd = s.get("domains")
        _has_arch = isinstance(dd, dict) and bool(dd.get("archive_pending"))
        if s.get("rc") in (0, None) and not _has_arch:
            continue
        if not isinstance(dd, dict):
            dd, partial = step_domains(_step_tail(s)), True
        sid = str(s.get("id"))
        bad += [(sid, str(d)) for d in (dd.get("failed") or [])]
        unf += [(sid, str(d)) for d in (dd.get("unfinished") or [])]
        for a in (dd.get("archive_pending") or []):
            if isinstance(a, dict):
                arch.append({"step": sid, "domain": str(a.get("domain")),
                             "cleared": a.get("cleared"), "pending": a.get("pending")})
            else:
                arch.append({"step": sid, "domain": str(a),
                             "cleared": None, "pending": None})
    return {"failed": bad, "unfinished": unf, "archive_pending": arch, "partial": partial}


def terminal_summary(verdict, rc, failed_any, pending_any, busy_any, dom,
                     archive_any=None) -> str:
    r"""stdout 的**最后一条结论行**（纯函数）—— 给调度器 / 插件读的那句。

    🔴 为什么单独做成一行（WAIT-20261119-11 现场）：
      `apps\dsh_data_daily\engine.js::classifyOutcome()` 在 rc≠0 时把 `reason.msg` 取成
      **自下而上第一条**命中 `/(结论|FAIL|失败|错误|异常|超时|Traceback|Error|errno|rc=|不启动)/`
      的行。收尾区原先最后命中那句是「未跑完（下轮续，**非失败**；rc=4 与真失败 rc=1 分开）」
      ⇒ 11-20/21/22 三轮明明 b2/b4 真红，`runs.jsonl` 的 msg 却写"非失败"（读数正好是反话）。
      本函数把三类**一次说清**并保证自己排在那句之后：真失败几点名域、未跑完明说"不是失败"、
      撞锁单列，末尾带 `rc=`。

    🆕 2026-12-01（DEF-20261108-05）：多一族 **archive_pending**（归档滚动，pool）——
    它**不是失败**，单独说清"清了多少/还剩多少"；只剩它时 verdict 是 PASS（步 rc 已归一 0）。

    ⚠️ 只影响**人读 / 调度台文案**：verdict 与退出码全由 `summarize()` / `exit_code()` 决定，
    本函数不参与判定（判据 `--self-test` ㉙c/㉙d/㉙i）。
    """
    bits = ["终态 " + str(verdict)]
    if failed_any:
        by = {}
        for sid, d in (dom.get("failed") or []):
            by.setdefault(sid, []).append(d)
        if by:
            bits.append("真失败 %d 步（真失败域：%s）"
                        % (len(failed_any), "；".join(f"{k}→{'/'.join(v)}" for k, v in by.items())))
        else:
            bits.append("真失败 %d 步（未抽出域级明细，见各步 tail）" % len(failed_any))
    if pending_any:
        bits.append("未跑完 %d 步（%s）—— 这部分**不是失败**，下轮续"
                    % (len(pending_any), ",".join(pending_any)))
    if busy_any:
        bits.append("撞锁/让路 %d 步（%s）—— 也**不是失败**" % (len(busy_any), ",".join(busy_any)))
    if archive_any:
        _txt = []
        for a in (archive_any or []):
            if isinstance(a, dict):
                _txt.append("%s(清 %s/剩 %s)" % (a.get("domain"),
                                                "?" if a.get("cleared") is None else a.get("cleared"),
                                                "?" if a.get("pending") is None else a.get("pending")))
        bits.append("归档滚动 %d 项（%s）—— **不是失败**，下一晚继续"
                    % (len(archive_any), "，".join(_txt) or "见台账 archive_pending"))
    if not (failed_any or pending_any or busy_any or archive_any):
        if str(verdict) == "PASS":
            bits.append("全部成功")
        elif not str(verdict).startswith("YIELD_FAILED"):
            # 撞锁/让路之外的"什么都没干"形态（如 SKIP(paused)）也要原样报出来，**不许**写成功。
            bits.append(str(verdict))
    bits.append("rc=%d" % int(rc))
    return "｜".join(bits)


def classify_busy(tail, rc) -> bool:
    """这一步是「**撞上别的写方**」还是「**真失败**」？→ True = 撞锁（没轮到）。

    🔴 为什么需要它（**IMP-20261016-34，2026-10-16 23:00 质检实测**）：
    同一天里 `c1 加密日更` 与 `9b lake 维护` 双双 rc=1，尾部都是
    `Failed to flush changes into DuckLake: database is locked` /
    `Failed to delete snapshots in DuckLake: database is locked`。
    真因**不是脚本坏了**：22:59 起有个**长跑写方**（`工作区\\加密funding回补_20261016\\_backfill_loop.py`
    + `加密归档源.py --datasets funding`，4 个进程）在写 `ducklake_crypto`，而它
    **没有走 `--with-lock`** ⇒ **应用层锁（`.mech.lock`）看不见它**
    ⇒ 机械层"合法地"拿到应用层锁，却撞上 **DuckLake 的 SQLite WAL 单写者**。

    ⇒ 这是**两套锁的缝隙**：应用层锁与数据库层单写者**只在"所有写方都自愿遵守前者"时才一致**。
    绕过它的写方会让机械层撞墙，而台账把这记成 `failed` ⇒ **读数被灌水**（与 `classify_pending`
    要解决的"假失败"是同一族问题）。

    判定规则（**从严，宁可判 FAIL 也不许吞真失败**）：
      · rc 必须非 0（rc=0 一律不算 busy）；
      · 尾部必须出现 **DuckLake/SQLite 的单写者特征串**（见下）；
      · 尾部**不许**出现 `failed=<非零>`（脚本自报有失败 ⇒ 一律算真失败）；
      · `critical` 步一律不算 busy（关键步撞锁 = 整轮 FAIL，由调用方保证）。

    ⚠️ **这是语义拆分不是放宽**：`busy` 既不是 PASS 也不进 failed，整轮 verdict 记
    **`SKIP(busy)`**（与"让路 SKIP(busy)"同族，台账里可见），**rc 仍非 0**。
    ⚠️ **它治的是症状，不是病**：真正的修法是**长跑写方必须 `--with-lock`**
    （纪律见 `.agents\\docs\\日更编排.md` §3.1）—— 本函数只是让"撞锁"在台账里**不与"真失败"混淆**。
    """
    if rc in (0, None):
        return False
    t = str(tail or "")
    if not any(
        m in t
        for m in (
            "database is locked",
            "Failed to flush changes into DuckLake",
            "Failed to commit DuckLake transaction",
            "Failed to delete snapshots in DuckLake",
        )
    ):
        return False
    return not re.search(r"failed=([1-9]\d*)", t)


#: 「被**门禁单例锁**挡下、一个域都没跑」的机器可读标记（2026-11-08；`门禁.py` rc=4 的两句原文）。
#: ⚠️ 只配合 `rc == 4` 使用：门禁的契约是"被挡 ⇒ 返回 RC_PARTIAL(4)、绝不返回 0"。
LOCK_BLOCKED_MARKERS = (
    "已有门禁在跑",       # 门禁.py：被挡下的第一行（含持有者 PID 与 argv）
    "未执行任何域",       # 门禁.py：等锁超时那行（`--wait-lock` 用尽）与 JSON 口径
)


def classify_lock_blocked(tail, rc) -> bool:
    """这一步是不是**撞上门禁单例锁、连一个域都没跑**？→ True = 锁占用（不是失败、也不是跑过）。

    🔴 为什么需要它（老板 2026-11-08 05:4x 实测，`机械_rawbackfill_20261108-033003.json`）：
    `b4`（`门禁.py --full --yes`）在 03:30 起跑时撞上别的会话的 `门禁.py --affect` ⇒ **0.3 秒**
    返回 rc=4。旧的 `state = "fail"` + `summarize()` 把它归进 `failed` ⇒ 台账写
    `failed=['b1','b4']`、verdict=FAIL，**与"门禁真跑完、有域红了"长得一模一样** ——
    而那一晚 **77 个域一个都没跑**（门禁 `--status` 自述窗口内被挡下 173 次）。
    `rc=4` 本身没错（不返回 0、不冒充绿），错的是**记账把它当成了"跑过"**。

    判定规则（**从严，宁可判 FAIL 也不许吞真失败**）：
      · `rc` 必须**恰好 4**（门禁的"未执行"契约；别的 rc 一律不认 —— 认错方向会把真失败洗成锁）；
      · 尾部必须出现门禁自己的原话（`LOCK_BLOCKED_MARKERS`）—— 不靠"用时 0.3s"这类推断
        （短跑门禁真实存在：`--only` 单域也是秒级，不能拿时长当判据）；
      · 非关键步才享受本分类（关键步被挡 = 整轮 FAIL，由调用方保证）。

    ⚠️ **这是语义拆分不是放宽**：`skipped_locked` 既**不是** PASS（整轮 verdict 落 `SKIP(busy)`）
    ，也**不进** `failed`（它不是"判据红了"），**rc 仍非 0**（`exit_code()` 的 busy 分支 = 1）。
    判据 = `--self-test` ㉗a~㉗c（含"别的脚本的 rc=4 不许认成锁"的负例）+ ㉗d（不许记 PASS）。
    """
    if rc != 4:
        return False
    t = str(tail or "")
    return any(m in t for m in LOCK_BLOCKED_MARKERS)


def classify_lock_info(tail, rc) -> dict:
    """撞门禁单例锁 ⇒ 返回台账用的**结构化明细**；不是锁 ⇒ `{}`（空 dict = 假值）。

    字段：`holder_pid / holder_run_id / holder_started / holder_age / holder_argv / waited_s`。
    为什么要解析而不是只记一句话：事后要回答**"是谁挡的、挡了多久、我等了多久"** ——
    2026-11-08 那次只留了 `rc=4 / el=0.3s`，要靠人去翻 `门禁.py --status` 才知道
    "是被 PID 31388 的 `--affect` 挡的、持锁 9 分钟"。
    2026-11-30（DEF-20261112-05）：门禁侧锁内容与阻塞行都补了 `run_id` / `started`
    ⇒ 这里一并解析；**旧门禁（无这两个字段）仍可解析**，缺项留 None（归因不完整但判定不变）。
    解析失败**不影响判定**（`classify_lock_blocked` 只看 rc 与标记）。
    """
    if not classify_lock_blocked(tail, rc):
        return {}
    t = str(tail or "")
    info = {"holder_pid": None, "holder_run_id": None, "holder_started": None,
            "holder_age": None, "holder_argv": None, "waited_s": None}
    m = re.search(r"已有门禁在跑：PID\s*(-?\d+)", t)
    if m:
        info["holder_pid"] = int(m.group(1))
    m = re.search(r"run_id=([^\s（]+)", t)
    if m:
        info["holder_run_id"] = m.group(1).strip()
    m = re.search(r"started=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+)", t)
    if m:
        info["holder_started"] = m.group(1).strip()
    m = re.search(r"已有门禁在跑：PID\s*-?\d+(?:\s+run_id=\S+)?(?:\s+started=\S+)?\s*（([^）]*)）", t)
    if m:
        info["holder_age"] = m.group(1).strip()
    m = re.search(r"argv=(.+)", t)
    if m:
        info["holder_argv"] = m.group(1).strip().splitlines()[0][:300]
    m = re.search(r"等了\s*([0-9.]+)s", t)
    if m:
        try:
            info["waited_s"] = float(m.group(1))
        except ValueError:
            info["waited_s"] = None
    return info


#: 撞锁且等满预算仍被占时的**明确处置**（DEF-20261112-05 §6：台账必须能回答"接下来怎么办"）
LOCK_NEXT_ACTION = ("记 SKIP（本步未执行任何域）⇒ 08:15 批处理前补跑一次 b4："
                    "`%PY% scripts\\v2\\质检\\门禁.py --full --yes`（或改跑 `--only` 受影响域）")


def lock_holder_record(info: dict) -> dict:
    """从 `classify_lock_info()` 明细里拼出 §6 要求的归因三元组 `lock_holder`。

    键固定为 `run_id / started / argv / pid`（**直接可读**，不再让对方去猜 `holder_*` 前缀）；
    缺项保留 None —— 宁可显示"None"也不编造。
    """
    info = info or {}
    return {"run_id": info.get("holder_run_id"),
            "started": info.get("holder_started"),
            "argv": info.get("holder_argv"),
            "pid": info.get("holder_pid")}


def _step_is_lock_blocked(s) -> bool:
    """台账里的这一步是否"被门禁锁挡下"—— **`state` 优先（新台账），旧台账靠尾部文字重判**。

    `--status`/复盘读的是**历史**台账：2026-11-08 那份写的是 `state=fail`（旧口径），
    这里按新口径重判，所以"那晚门禁没跑"在 `--status` 里**当天就能看见**，不必等新台账。
    """
    if str(s.get("state") or "") == "skipped_locked":
        return True
    return classify_lock_blocked(_step_tail(s), s.get("rc"))


def _step_is_pending(s, rc) -> bool:
    """这一步算不算「没跑完」—— **预计算的 `pending` 优先，但任何可得的 blocker 一律否决**。

    🔴 2026-10-22（**prod 队友只读验收实测 ⑥④**）：`run_step` 是用**完整输出**算出 `pending` 的
    （本文件 `:2792`），可 `summarize` 又拿**台账里只留的 tail 3 行**再分类一次、并用 `or` 合并
    ⇒ 两侧不一致时，「预计算 False（= 真失败）」会被「tail 里恰好还有 `未跑(预算)` 字样」翻成
    PARTIAL —— 只要 blocker 那行掉出 3 行窗口就会发生。方向是**把真失败洗白**，必须堵。
    新口径：`pending` 键在场 ⇒ **以它为准**；但任何可得文本里带 `PENDING_BLOCKERS` ⇒ 一律 False。
    ⚠️ 只会让更多情况判 FAIL（变严），不会把失败洗成 pending。
    """
    tail = _step_tail(s)
    if any(re.search(p, tail) for p in PENDING_BLOCKERS):
        return False
    if "pending" in s:
        return bool(s.get("pending"))
    return classify_pending(tail, rc)


def ledger_path(phase: str, stamp: str) -> Path:
    """本轮执行台账路径（**唯一真相**：写入与打印都必须调它）。

    🔴 2026-12-09（02:40 夜间轮实测）：结尾 `print("台账：…")` 曾自己拼
    `机械_<stamp>.json`（漏了 phase 段），而真正写入的是 `机械_<phase>_<stamp>.json`
    —— 按打印出来的路径去打不开文件，现场白跑一步。两处各自拼串是根因，
    故收敛成一个函数；自检 ⑦g-2 钉死「名字含 phase」。
    """
    return STATE / f"机械_{phase}_{stamp}.json"


def _ledger_started(p: Path) -> str:
    """台账的**开始时刻** —— `--status` 的排序键（ISO 字符串，可直接字典序比较）。

    🔴 为什么要有它（2026-10-23 修 bug）：`--status` 原实现是
    `sorted(STATE.glob("机械_*.json"), reverse=True)[:N]` —— 按**文件名**倒序取 N。
    文件名是 `机械_<phase>_<stamp>.json`，**phase 名参与字典序**
    （`with-lock` > `research`/`rawbackfill` > `pools` > `main` > `ingest` >
    `futures` > `derive` > `cryptonight`/`crypto` > 无 phase 的 `机械_<stamp>`），
    ⇒ 取前 N 条**系统性只看到 with-lock 与 research**，crypto/main/ingest/derive 的台账
    一条都不显示。实测 2026-10-23：`--status 12` 打出 4 条 research + 2 条 with-lock(10-15)，
    而加密机械每小时都在跑、当天就有 20+ 条 crypto 台账 —— 任务提示词把它当核心工具，
    却整天看不见那 4 个 phase（"判据腐烂"的典型：工具还在，读数已经不全面）。

    坏 JSON / 缺 `started` ⇒ 退回文件 mtime（宁可位置略偏，也不要整块看不见）。
    """
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        ts = str(d.get("started") or "")
    except Exception:                                            # noqa: BLE001
        ts = ""
    if not ts:
        try:
            ts = datetime.fromtimestamp(p.stat().st_mtime).isoformat()
        except OSError:
            ts = ""
    return ts


def _ledger_files_recent(n: int) -> list:
    """最近 n 次执行台账 —— **按 `started` 排序**，不按文件名（见 `_ledger_started`）。"""
    items = [(_ledger_started(p), p.name, p) for p in STATE.glob("机械_*.json")]
    items.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [t[2] for t in items[:max(int(n), 0)]]


def exit_code(failed_any, pending_any, busy_any, yield_failed: bool = False) -> int:
    """**整轮退出码**（纯函数，自检 ⑬g 钉死；缺陷单 DEF-20261027-08 验收 ③）。

    | rc | 含义 | 变化 |
    |:--|:--|:--|
    | 0 | 全成功 | 不变 |
    | 1 | **真失败**（`failed_any`）或撞锁（`busy_any`） | 不变 |
    | 2 | bad_args（argparse 自己给，不经本函数） | 不变 |
    | 3 | 让路失败 / 等不到空闲 / 内部错（`yield_failed`） | 不变 |
    | **4** | **未跑完（verdict=PARTIAL）** | 🆕 2026-10-27 |

    🔴 为什么把 PARTIAL 单列（老板 2026-10-27 令）：原先把「未跑完」和「真失败」都返回 1
    ⇒ 计划任务看到的 `LastRC` 分不出"设计允许的滚动推进"与"坏了"；日志里 0 条 ERROR 而
    rc 连续 24h 非 0，两边读出来的是相反结论（本单 §4 仪表失真）。
    ⚠️ **不是放宽**：4 仍然**非 0** ⇒ 计划任务照样标红、门禁照旧判红；只是把两类分开。
      真失败**优先级最高**（同时有真失败与未跑完 ⇒ 1，不许被 4 盖掉）。
    """
    if yield_failed:
        return 3
    if failed_any:
        return 1
    if pending_any:
        return 4
    if busy_any:
        return 1
    return 0


def summarize(results: list) -> tuple[str, list, list, list, list]:
    """→ (verdict, failed_any, hard, warn)。

    🔴 **为什么抽成纯函数**（2026-10-14 实测事故）：原实现
    `state = "ok" if rc == 0 else ("warn" if rc in (1,) and not crit else "fail")`，
    而 verdict 只看 `state == "fail"` ⇒ **非关键步 rc=1 被降级成 warn，整轮仍报 PASS**。
    实测：09:00 `--phase crypto` 的 c1（加密日更）rc=1、c2 因上游失败被跳过，
    编排器却打印「结论 PASS：成功 0 / 失败 0 / 共 2 步」并 **rc=0 退出**
    ⇒ 23:00 的质检任务读台账**看不见这次失败**，"静默失效"再次出现（与门禁那类同族）。

    现行口径（判据与实现同口径）：
      · `rc == 0`                        → 记 ok
      · `rc != 0` 且 `critical is False` → 记 fail，**计入 failed_any**（下游照旧会跳过）
      · `rc != 0` 且 `critical is True`  → 记 fail，计入 failed_any 与 failed_critical
      · `rc is None`（`--skip` 人工跳过）  → 不计失败
      · 🆕 **`rc != 0` 但脚本自陈"没跑完"**（见 `classify_pending`）→ 记 `pending`：**不进 failed_any**，
        整轮 verdict 记 **`PARTIAL`**（**不是 PASS**，台账里可见；若同时还有真失败 ⇒ 仍 FAIL）。
      · 🆕 **`rc == 4` 且是"门禁单例锁占用"**（见 `classify_lock_blocked`）→ 记 `busy`：
        **不进 failed_any**（它一个域都没跑，谈不上"判据红了"），verdict 落 `SKIP(busy)`
        （**不是 PASS**），`exit_code()` 仍非 0。台账另记 `locked` 列表 + 该步
        `state=skipped_locked` + `note`「单例锁占用（PID=…）⇒ 未执行任何域」。
    `failed_any` 决定**整轮退出码**（0 = 全成功；1 = 有任一失败或没跑完）；
    `failed_critical` 仅用于报告"有没有关键步失败"。**缺省 rc=0 才算成功，这条不许放宽**。
    """
    ok, fail, pending, busy = [], [], [], []
    for s in results:
        rc, state = s.get("rc"), s.get("state") or ""
        if rc is None and state.startswith("skipped"):
            continue
        if rc == 0:
            ok.append(s["id"])
        elif not bool(s.get("critical")) and _step_is_lock_blocked(s):
            # 🆕 2026-11-08：**撞门禁单例锁**（`门禁.py` rc=4「未执行任何域」）⇒ 记 busy。
            #    与"撞上别的写方"同族：**没轮到**，不是判据红了。必须先于 pending 判（两者都 rc≠0，
            #    但"没跑"比"没跑完"更彻底）；也先于 fail（否则整晚 77 域没跑会被读成"跑过且红"）。
            #    ⚠️ 不是放宽：verdict 落 `SKIP(busy)`（非 PASS）、`exit_code()` 的 busy 分支仍 rc=1。
            busy.append(s["id"])
        elif not bool(s.get("critical")) and classify_busy(_step_tail(s), rc):
            # 🔴 **撞锁优先于"没跑完"**（2026-10-17 修：实现与下面 verdict 段的注释相反，属真缺陷）：
            #    实测 15:00 那轮 c1 —— 它一边打了 `⏱ …剩余未跑`（预算耗尽，pending 标记），
            #    一边在提交时撞上 DuckLake 单写者（`database is locked`，busy 特征）。
            #    旧顺序先查 pending ⇒ 整个撞锁事件被记成 `PARTIAL`（看起来像"正常滚动推进"），
            #    **真因（有人并发写库）被盖住**。撞锁是更彻底的"没轮到"，必须优先报。
            #    两者都**不是 PASS**、都**不进 failed**、rc 都仍非 0 ⇒ 这不是放宽，是归因更准。
            busy.append(s["id"])
        elif not bool(s.get("critical")) and _step_is_pending(s, rc):
            pending.append(s["id"])
        else:
            fail.append((s["id"], bool(s.get("critical"))))
    failed_any = [i for i, _ in fail]
    failed_critical = [i for i, c in fail if c]
    if failed_any:
        verdict = "FAIL"
    elif busy:
        # 撞锁（没轮到）比"没跑完"更彻底 ⇒ 优先报它；两者都**不是 PASS**、都**不进 failed**。
        verdict = "SKIP(busy)"
    elif pending:
        verdict = "PARTIAL"
    else:
        verdict = "PASS"
    return verdict, failed_any, failed_critical, pending, busy


#: 步标签口径（2026-11-23，WAIT-20261119-11）——**「非关键」≠「可以失败」**。
#: 旧词是「可选」，与判定直接矛盾：`--plan` 把 `critical=False` 的步标成 `[可选]`，
#: 而这类步 rc≠0 **照样计进 `failed_any` ⇒ 整轮 FAIL、退出码 1**（2026-10-14 事故后刻意，不许放宽）
#: ⇒ 读的人以为"可选的挂了凭什么整轮红"（11-19/11-20/11-23 的 derive 就是 `FAIL` + `failed=['0']`）。
#: 改名 + 这句口径说明**只改人读**；判定/退出码一行没动（判据 = `--self-test` ③e-4）。
STEP_TAG_LEGEND = (
    "标签：关键 = 失败即整轮 FAIL 且下游全部跳过（fail-closed）；"
    "非关键 = 失败**不阻塞下游**（依赖按 `~X` 软依赖）、可记「未跑完」顺延下轮，"
    "但 rc≠0 **仍计入 FAIL、退出码仍非 0**（2026-10-14 事故后刻意，不许放宽）"
)


def step_tag(crit) -> str:
    """步标签（纯函数；`--plan` 步表、失败步行、`--status` 共用一处口径）。"""
    return "关键" if crit else "非关键"


def verdict_display(verdict: str, failed_any, failed_crit) -> str:
    """**人读结论串**（纯函数；只拼展示文案，判定仍由 `summarize()` 给）。

    背景（2026-11-20 夜链任务 B，Lead 批「方案 2」）：`summarize()` 把**非关键步**
    （`critical=False`）的 rc≠0 也计入 `failed_any` ⇒ `verdict=FAIL` —— 这是 2026-10-14
    事故之后**刻意**的（详见 `summarize()` docstring 与其「这条不许放宽」），本轮**不动**。
    问题只出在人读层：`--plan` 原给这类步打 `[可选]`，而结论行只打 `FAIL` ⇒ 读成人以为
    "关键步挂了"（11-19/11-20 的 derive 就是 `FAIL` + `failed=['0']`、`failed_critical=[]`）。

    🆕 2026-11-23（WAIT-20261119-11）：把那半个词 `可选` 改成 **`非关键`** ——
    「可选」读起来是"可以失败"，与"仍计入 FAIL"直接打架（老板 2026-11-23 派单 ①）；
    改的只是**词**与口径说明（见 `STEP_TAG_LEGEND`），`summarize()`/`exit_code()` 一个字没动。

    ⚠️ **不改判据、不改退出码**（台账字段 `verdict`/`failed`/`failed_critical` 原样保留，
    机器读者不受影响）。判据 = `--self-test` ③e（把关键/非关键合并回一个数 ⇒ 红）+ ③e-4（改回「可选」⇒ 红）。
    """
    if verdict != "FAIL" or not failed_any:
        return str(verdict)
    crit_set = set(failed_crit or [])
    n_crit = len([i for i in failed_any if i in crit_set])
    return "FAIL（关键 %d / 非关键 %d）" % (n_crit, len(failed_any) - n_crit)


# ══════════════════════════════════════════════════════════════════════════════
# `--phase pools` 月度守卫（**2026-10-18 重写：包 B / D-02**）
#
# 🔴 旧口径的必然故障（实测复算，不是设想）：旧守卫 = "今天是否**本月第一个交易日**"，
#   而 Windows 任务的触发器是 `/SC MONTHLY /D 1`（每月**日历日 1 日**，XML 实核
#   `<ScheduleByMonth><DaysOfMonth><Day>1</Day>`）⇒ **1 日非交易日就整月跳过**，
#   要等下个月的 1 日：`2026-11-01` 是**周日**（11-02 才是首个交易日）⇒ 11 月整月不刷新，
#   5 个真时点月度池（含在役策略 `etf_asset_trend` 的 universe `etf_asset`）覆盖末端停在 10-31。
#   2026-10 同样命中（首个交易日 10-08，日历实读）——**旧触发器窗口 1~7 也盖不住它**。
#
# 新口径（**判据只增不减**，四条逐条判，任一不过就跳过）：
#   ① 日历读不到 ⇒ **放行**（沿用旧口径"不阻断"：池刷新幂等，空跑无害）；
#   ② 本月**已成功刷新**（台账 `pools_refresh.json` 记着本月）⇒ 跳过（**幂等闭锁**，新增）；
#   ③ 今天**早于**本月首个交易日 ⇒ 跳过（新增：说清"在等它到来"，而不是笼统地跳过）；
#   ④ 今天**不是交易日** ⇒ 跳过（新增：不在周末/节假日刷池）；
#   ⑤ 以上都过 ⇒ 放行（= "首个交易日**当天或之后**且本月尚未成功刷新"）。
#   ⇒ 触发器可以放宽到"每天探测"而**不会**变成天天刷池：真正决定跑不跑的是本守卫 + 台账。
#   ⚠️ 跳过**必须留痕**（旧实现零台账零日志 —— 10 月已经这样静默跳过一次）：
#      `_state\日更\pools_guard_skips.json`（滚动最近 N 条）+ 统一日志一行。
# ══════════════════════════════════════════════════════════════════════════════
POOLS_REFRESH_STEP = "p2"          # `build_steps("pools")` 里真正刷池的那一步（记账以它为准）
POOLS_SKIP_KEEP = 40               # 跳过留痕滚动保留条数（约一个月，够复盘）


def _pools_ledger_path() -> Path:
    """成功台账（**不带 `机械_` 前缀**：`--status` 只 glob `机械_*.json`，别把它当成一轮执行）。"""
    return STATE / "pools_refresh.json"


def _pools_skips_path() -> Path:
    return STATE / "pools_guard_skips.json"


def read_pools_refresh() -> dict:
    """读成功台账；**读不到/坏 JSON ⇒ 空 dict**（等价"本月尚未成功刷新" ⇒ 放行 —— 与①②的口径
    一致：宁可多跑一次幂等刷新，也不因台账坏了把整月封死）。"""
    try:
        d = json.loads(_pools_ledger_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:                                               # noqa: BLE001
        return {}


def write_pools_refresh(day: str, verdict: str, extra: dict | None = None) -> Path:
    """记下"本月池刷新已成功"（守卫②靠它闭锁）。只在**真跑成功**时调用（见 main 的收口）。"""
    today = datetime.now().strftime("%Y%m%d")
    doc = {"schema": 1, "phase": "pools", "month": today[:6], "day": day,
           "at": datetime.now().isoformat(), "verdict": verdict,
           "step": POOLS_REFRESH_STEP}
    if extra:
        doc.update(extra)
    p = _pools_ledger_path()
    _atomic_write_json(p, doc)
    return p


def record_pools_skip(today: str, why: str, extra: dict | None = None) -> Path:
    """守卫不放行 ⇒ **留痕**（旧实现零痕迹）。

    🔴 **同一（月, 原因类）只留一条**（就地更新 `n` + `at`，并保留 `first_at`/`first_today`）：
    触发侧改成"**每日** 09:00 探测"后，"本月已成功刷新 ⇒ 幂等不放行"一个月会命中 ~29 次；
    若每次都追加，滚动 40 条会被这 29 条同质条目挤满 ⇒ **月初那几条真有诊断价值的**
    （"早于本月首个交易日"）几周内被顶出去，复盘时反倒查不到。
    去重键 = `extra["kind"]` + `extra["month"]`（由 `pools_guard` 给出，**不是从文案猜的**）。
    """
    p = _pools_skips_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        items = list(doc.get("items") or []) if isinstance(doc, dict) else []
    except Exception:                                               # noqa: BLE001
        items = []
    rec = {"at": datetime.now().isoformat(), "today": today, "why": why, **(extra or {})}
    _key = (rec.get("kind"), rec.get("month"))
    if rec.get("kind") and items and (items[-1].get("kind"), items[-1].get("month")) == _key:
        items[-1] = {**items[-1], **rec,
                     "n": int(items[-1].get("n") or 1) + 1,
                     "first_at": items[-1].get("first_at") or items[-1].get("at"),
                     "first_today": items[-1].get("first_today") or items[-1].get("today")}
    else:
        rec["n"] = 1
        items.append(rec)
    out = {"schema": 1, "phase": "pools", "n": len(items[-POOLS_SKIP_KEEP:]),
           "last": items[-1]["at"], "items": items[-POOLS_SKIP_KEEP:]}
    _atomic_write_json(p, out)
    return p


#: `--phase pools` 的 p2 真正刷的 5 个池（**池覆盖过期的判据只看它们**，与 `build_steps("pools")` 同源）
POOLS_MONTHLY = ("b2_lowvol_800", "etf_asset", "etf_industry", "etf_industry_lc", "etf_liquid")


def expired_monthly_pools(today: str) -> list[str]:
    """月度池里**覆盖末端已过今天**的名字（口径与 `池库体检.py` 的 `coverage_level == expired` 同一实现）。

    为什么要这一条（2026-11-01 02:10 质检轮实测）：`pools_guard` 原本只认「本月首个交易日**当天或之后**」
    ⇒ 若 1 号非交易日（2026-11-01 周日、11-02 才是首个交易日），**1 号这一整天池覆盖都是过期的**：
    `etf_asset` / `etf_industry` / `etf_industry_lc` / `etf_liquid` 末端 2026-10-31 ⇒
    消费侧 `alpha panel/bench` 的覆盖守卫**直接 rejected**，而 `池库体检` 同时判红（4 条 errors）。
    这不是"等一天就好"的噪声：**判据在说实话**（池确实不可用），错的是守卫的放行条件太窄。
    覆盖过期是比"不在非交易日刷池"更硬的约束 ⇒ 过期即放行（刷新幂等 + 月度台账闭锁，不会变成天天刷）。

    ⚠️ 读不到库 ⇒ 返回 `[]`（**不阻断**，与 `first=None` 同一取舍：拿不到状态不改变行为）。
    """
    try:
        import duckdb                                              # noqa: PLC0415
        from lakedb import lake_attach                             # noqa: PLC0415
        con = duckdb.connect()
        try:
            lake_attach(con, "pools", ro=True, use=True)
            rows = con.execute(
                "SELECT pool, max(COALESCE(valid_to, DATE '9999-12-31')) AS e FROM pool_members "
                "WHERE pool IN (" + ",".join("?" * len(POOLS_MONTHLY)) + ") GROUP BY 1",
                list(POOLS_MONTHLY)).fetchall()
        finally:
            con.close()
    except Exception:                                              # noqa: BLE001
        return []
    _t = f"{today[:4]}-{today[4:6]}-{today[6:]}"
    return sorted(n for n, e in rows if str(e)[:10] < _t)


def _month_end(day: str) -> str:
    """`YYYYMMDD` → 该月最后一天的 `YYYY-MM-DD`（纯算术，不读日历、不联网）。"""
    y, m = int(day[:4]), int(day[4:6])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return (datetime(ny, nm, 1) - timedelta(days=1)).strftime("%Y-%m-%d")


def pools_coverage_behind(today: str, spans: dict) -> list:
    """**这一轮刷新把覆盖面推到当月末了吗**（纯函数；回归见 `--self-test` ⑦f-⑳~⑳c）。

    为什么判「当月末」而不是「今天」（别把它和 `expired_monthly_pools` 合并）：
      · `expired_monthly_pools` 问的是**消费侧现在能不能用**（末端 < 今天 ⇒ 池过期 ⇒ 不可用），
        它服务的是守卫「要不要现在跑」；
      · 本函数问的是**这一轮刷新真的推进了吗** —— 月度池规则的口径是「月末快照 → 次月 1 日
        生效、**当月末止**」⇒ 刷新成功的形态就是 `coverage_end >= 当月末`。
        只比「今天」会漏掉**半截推进**：末端进到 11-15（≥ 今天 11-01 但 < 当月末 11-30）会被
        判成「已推进」⇒ 又回到「rc=0 但覆盖没到位」的老形态（本单 DEF-20261101-02 的病）。
    → `[(池名, 覆盖末端 or "", 当月末)]`；**空列表 = 已推进到当月末**（判绿）。
    `spans` 缺池 / 末端为空 ⇒ 也算没推进（「证明不了推进」不许当推进）。
    """
    me = _month_end(today)
    out = []
    for p in POOLS_MONTHLY:
        end = str((spans or {}).get(p) or "")[:10]
        if not end or end < me:
            out.append((p, end, me))
    return out


def pools_coverage_spans(pools=POOLS_MONTHLY) -> dict | None:
    """读库拿月度池的覆盖末端 `{池: 'YYYY-MM-DD'}`；**读不到 ⇒ `None`**。

    ⚠️ 与 `expired_monthly_pools` 的取舍**故意相反**：那个给守卫用（读不到 ⇒ `[]` ⇒ 不阻断，
    沿用旧口径）；本函数给**判据**用，读不到就**证明不了覆盖推进** ⇒ 调用方必须按失败处理
    （否则「读不到库」会变成一条静默的假绿，正是本单要治的形态）。
    """
    try:
        import duckdb                                              # noqa: PLC0415
        from lakedb import lake_attach                             # noqa: PLC0415
        con = duckdb.connect()
        try:
            lake_attach(con, "pools", ro=True, use=True)
            rows = con.execute(
                "SELECT pool, max(COALESCE(valid_to, DATE '9999-12-31')) AS e FROM pool_members "
                "WHERE pool IN (" + ",".join("?" * len(pools)) + ") GROUP BY 1",
                list(pools)).fetchall()
        finally:
            con.close()
    except Exception:                                              # noqa: BLE001
        return None
    return {str(n): str(e)[:10] for n, e in rows}


def assert_pools_coverage(today: str | None = None, as_json: bool = False) -> int:
    """`--pools-coverage-assert`：**刷新之后覆盖真的推进到当月末了吗**（rc=0 绿 / rc=1 红）。

    为什么把它做成编排器里的**一步**（`--phase pools` 的 `p2c`）而不是只写在报告里：
    DEF-20261101-02 的核心病是「**脚本 rc=0 ≠ 东西真的动了**」—— p2 刷新 rc=0、行数一行没变、
    覆盖末端不动，而整轮 verdict 仍可能 PASS 并把「本月已刷新」记进闭锁台账（整月锁死）。
    把断言做成**能变红的步**（rc=1 + 点名依赖）之后，这条静默面才在编排台账上可见。
    """
    from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
    t = today or datetime.now().strftime("%Y%m%d")
    spans = pools_coverage_spans()
    me = _month_end(t)
    dep = ("依赖：月度池规则 SQL 的 `AND s.ym <= ld.dmax`（`ym` = 数据所在月的**次月 1 日**）"
           "要等**下月有数据**才生成下月段 ⇒ 月初数据还没进库时该段物理上不存在；"
           "口径改法须老板签字（见缺陷单 DEF-20261101-02 §5②）")
    if spans is None:
        msg = (f"读不到池库（ducklake_pools）⇒ **无法证明**月度池覆盖已推进到当月末 {me}"
               "（判据不许把「读不到」当「推进了」）")
        if as_json:
            _emit_env("日更机械 --pools-coverage-assert", False,
                      data={"today": t, "month_end": me, "spans": None,
                            "behind": [], "why": msg})
        else:
            print(f"[FAIL] 月度池覆盖推进断言：{msg}")
        return 1
    behind = pools_coverage_behind(t, spans)
    ok = not behind
    if as_json:
        _emit_env("日更机械 --pools-coverage-assert", ok,
                  data={"today": t, "month_end": me, "spans": spans,
                        "behind": [list(x) for x in behind],
                        "why": "" if ok else dep})
        return 0 if ok else 1
    if ok:
        print(f"[OK] 月度池覆盖推进断言：{len(POOLS_MONTHLY)} 个月度池覆盖末端均 ≥ 当月末 {me}")
        for p in POOLS_MONTHLY:
            print(f"   {p:18s} 覆盖末端 {spans.get(p) or '(缺)'}")
        return 0
    print(f"[FAIL] 月度池覆盖**没有**推进到当月末 {me}（今天 {t}）："
          f"{len(behind)}/{len(POOLS_MONTHLY)} 个池不达标")
    for p, end, tgt in behind:
        print(f"   {p:18s} 覆盖末端 {end or '(缺)'} < 当月末 {tgt}")
    print(f"   {dep}")
    return 1


def pools_ledger_allowed(verdict: str, done_ok, expired: list[str] | tuple[str, ...] = ()) -> tuple[bool, str]:
    """**能不能把「本月池刷新已成功」记进闭锁台账**（`pools_refresh.json`）。

    2026-11-01 02:10 质检轮加。起因（实测，不是设想）：`2026-10-29` 那次月度刷新
    **记了 PASS（month=202610）**，但覆盖末端仍停在 `2026-10-31` —— 因为 4 个 ETF 池的
    规则 SQL 带 `s.ym <= ld.dmax`（`ym` = 数据所在月的**次月 1 日**）：数据只到 10-28 时
    `2026-11-01 <= 10-28` 不成立 ⇒ **11 月那一段根本没生成**，而刷新照旧 rc=0、照样记账。
    ⇒ 闭锁台账记的是"刷过"，不是"覆盖面推进了"；一旦 p1/p3 那天恰好没红，**整月闭锁**、
    池永远停在过期状态（消费侧 `alpha panel/bench` 全月 rejected）。

    所以记闭锁前必须多问一句：**覆盖真的推进了吗**。
    🔴 2026-11-01（DEF-20261101-02 清理轮）把口径**变严**一档：判的是「推进到**当月末**」
    （`pools_coverage_behind()`）而不是 `expired_monthly_pools()`（那个只比「今天」）——
    只比今天会放过**半截推进**（末端进到月中 ≥ 今天 < 当月末）⇒ 那正是本单要治的形态。
    没有推进（或读不到池库、证明不了）⇒ **不记**（下一天自动重试；`--phase pools` 是幂等的）。
    → (可否记账, 原因)。纯函数，`--self-test` 见 ⑦f-⑰~⑲。
    """
    if verdict != "PASS":
        return False, f"本轮 verdict={verdict}（非 PASS）⇒ 不记闭锁台账"
    if POOLS_REFRESH_STEP not in set(done_ok or ()):
        return False, f"刷池步 {POOLS_REFRESH_STEP} 没跑成功 ⇒ 不记闭锁台账"
    if expired:
        return False, (f"**覆盖没有推进**（仍过期：{'/'.join(expired)}）⇒ 不记闭锁台账，明天再试"
                       f"（根因：月度池规则要等下月数据才生成下月段，见 `池覆盖推进` 台账）")
    return True, "PASS + p2 成功 + 覆盖已推进 ⇒ 记账"


def pools_guard(today: str, first: str | None, is_open_today: bool,
                refreshed_month: str,
                expired: tuple[str, ...] | list[str] = ()) -> tuple[bool, str, str]:
    """`--phase pools` 月度守卫（**纯函数**，`--self-test` 用注入日期钉死 → 见 ⑦f 组）。

    `today` / `first` = `YYYYMMDD`；`first` = 本月首个交易日（None = 日历读不到）；
    `refreshed_month` = 台账里记的成功月份（`YYYYMM` 或 ""）；
    `expired` = **覆盖末端已过今天**的月度池名（缺省空 = 不启用这条，向后兼容旧调用/旧测试）。
    → **(是否放行, 原因, 原因类)** —— 原因类只用于留痕去重
    （`no_calendar` / `refreshed` / `expired` / `before_first` / `not_open` / `go`），**不许从文案猜**。
    """
    if not first:
        return True, "读不到交易日历 ⇒ 放行（池刷新幂等；沿用旧口径：拿不到日历不阻断）", "no_calendar"
    month = today[:6]
    if refreshed_month == month:
        return False, (f"本月（{month[:4]}-{month[4:]}）**已成功刷新**过（台账 pools_refresh.json）"
                       f"⇒ 幂等跳过"), "refreshed"
    if expired:
        # 🔴 2026-11-01 加（见 `expired_monthly_pools` docstring）：覆盖过期 ⇒ fail-safe 放行，
        #    排在 before_first / not_open 之前 —— 消费侧已经 rejected，再"等首个交易日"只会白丢一天。
        return (True, f"月度池**覆盖已过期**（{'/'.join(expired)}）⇒ 放行"
                      f"（fail-safe：等本月首个交易日 {first} 会让消费侧 alpha panel/bench 整天 rejected；"
                      f"刷新幂等、台账按月度闭锁）", "expired")
    if today < first:
        return (False, f"今天 {today} 早于本月首个交易日 {first} ⇒ 跳过（等它到来，本守卫会放行）",
                "before_first")
    if not is_open_today:
        return (False, f"今天 {today} 不是交易日（本月首个交易日 {first}）⇒ 跳过（不在非交易日刷池）",
                "not_open")
    return True, f"是交易日、已过本月首个交易日 {first}、且本月尚未成功刷新 ⇒ 放行", "go"


def pools_guard_live(today: str | None = None) -> tuple[bool, str, dict]:
    """读日历 + 台账 + 池覆盖 → `pools_guard`。
    → (放行?, 原因, 上下文{kind/month/first/is_open/refreshed_month/expired})

    ⚠️ 日历读不到 ⇒ `first=None` ⇒ 由纯函数判**放行**（不阻断）—— 与旧实现同一取舍。
    ⚠️ 池库读不到 ⇒ `expired=[]` ⇒ 退回旧判据（不让"读不到库"把刷新挡死或放开）。
    """
    t = today or datetime.now().strftime("%Y%m%d")
    first, is_open = None, False
    try:
        import 交易日历 as CAL
        days = CAL.open_days(CAL.read_calendar())
        same = sorted(d for d in days if d[:6] == t[:6])
        first = same[0] if same else None
        is_open = t in set(days)
    except Exception:                                               # noqa: BLE001
        first = None
    refreshed = str((read_pools_refresh() or {}).get("month") or "")
    expired = expired_monthly_pools(t)
    ok, why, kind = pools_guard(t, first, is_open, refreshed, expired)
    return ok, why, {"today": t, "first": first, "is_open": is_open,
                     "refreshed_month": refreshed, "kind": kind, "month": t[:6],
                     "expired": list(expired)}


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（tasklist 查询；失败返回 True = 保守当活着，不抢锁）。"""
    if pid <= 0:
        return False
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30)
        return str(pid) in (r.stdout or "")
    except Exception:                                               # noqa: BLE001
        return True


# ══════════════════════════════════════════════════════════════════════════════
# 原始层域 → **载体**判据（2026-11-01 加；缺陷单 DEF-20261031-01 acceptance ④）
#
# 为什么要有它（**同一形态连出两例**，不是设想）：
#   · 2026-10-30：东财六族「脚本写了、没人调用」（当天修）；
#   · 2026-10-31：`news`（快讯）在 `原始层.DOMAINS` 里登记在册、落地脚本在、`--self-test` 也在，
#     但 `日更机械` 10 个 phase **没有一步调它**、11 条计划任务**没有一条跑它**、原始层规则表里
#     它是显式豁免（不落 lake ⇒ RW-3 新鲜度覆盖不到）⇒ 数据从 2026-10-13 停到 10-31（18 天）
#     **门禁全绿、无人发现**。
#   ⇒ 缺的不是某个脚本，而是**一条判据**：「登记在册 ⇒ 必须有载体在跑」。
#
# 判据三条（`--self-test` ⑳f~⑳h 钉死，`--domain-carriers` 出人读/机器视图）：
#   ① 载体来源 = 各 phase `build_steps` 的 argv 脚本 ∪ `原始层规则.BACKFILL` 的命令脚本
#      （后者由 `rawbackfill/b1 原始层补拉` 执行 —— 不给它算载体，`pool`（调样公告）会被误判）；
#   ② `DOMAINS` 里每个域要么有载体、要么在 `DOMAIN_CARRIER_EXEMPT` 里写明**为什么不需要载体**；
#   ③ 缺口集合必须**恰好等于**已登记待办 `DOMAIN_CARRIER_TODO`（**只许缩小的白名单**）：
#      · 新登记一个域但没人跑 ⇒ 缺口变大 ⇒ **红**（挡住下一例"声明 ≠ 接线"）；
#      · 待办里的域补上了载体（或摘除域）却没清待办 ⇒ 缺口变小 ⇒ **红**（强制单据闭环）；
#      · 待办过了复查日 ⇒ **红**（不许永久挂着）。
#   ⚠️ 为什么不是"缺口必须为空"：今天 `news` 确实没人跑（接线 or 退役还没定），
#      "必须为空"会让门禁**天天红** ⇒ 训练人忽略告警（`门禁可信度` G4 警告的正是这个形态）。
# ══════════════════════════════════════════════════════════════════════════════
#: 域 → 期望载体脚本（**单个文件名**，与 argv 里的 basename 比对；不看路径 ⇒ 目录搬家不误伤）
DOMAIN_CARRIERS: dict[str, tuple[str, ...]] = {
    "crypto": ("加密日更.py",),
    "ashare_minute": ("分钟腾讯日更.py",),
    "ann": ("公告日更.py",),
    "rep": ("研报日更.py",),
    "gpcw": ("财务免费源日更.py",),
    "eastmoney": ("东财落地.py",),
    "pool": ("中证调样公告落地.py",),      # 由 `rawbackfill/b1`（原始层规则.BACKFILL）执行
    "news": ("快讯日更.py",),
    "fut": ("期货日更.py",),
    "index": ("指数日线腾讯.py",),
    "xdxr": ("复权因子xdxr.py",),
    "etf": ("ETF日更.py",),
    # 🔴 2026-12-06 加（**DEF-20261205-01 阶段 A 挂链**）：新域 `tradfi` 的载体 = `TradFi日更.py`
    #    （第 10 个 lake + 原始层域；载体步 = ingest 族 `6e`，见步骤表）。
    #    ⚠️ 不登记这一条 ⇒ 自检 ⑳f 判「新登记但无载体：tradfi」红 —— 这正是"漏登记能被判据抓到"
    #    的那条（实测：先加步、不加本行 ⇒ 自检 FAIL；两处齐 ⇒ PASS）。
    "tradfi": ("TradFi日更.py",),
}

#: **显式豁免**：在 `DOMAINS` 里但在三层的口径上「不落原始层」的域（理由必须写清，别只写"不用"）
DOMAIN_CARRIER_EXEMPT: dict[str, str] = {
    "industry": "派生不落：行业分类由东财估值表派生、不经原始层（AGENTS.md 三层清单原文口径）",
}

#: **已登记待办缺口**（域 → (缺陷单号, 复查日)）。只许缩小 —— 见上方 ③。
#: 2026-12-02：摘除 `news` 过期待办（`DEF-20261031-01` 已于 2026-11-04 关闭；
#: 复查日 2026-12-01 到期后按设计判红 ⇒ 属过期登记，不是新缺陷）。
#: `news` 载体已就位：⑧f 已挂 ingest/main，开关 `_state\日更\启用_news.json` enabled=true（老板 11-01 批，until 12-31）。
DOMAIN_CARRIER_TODO: dict[str, tuple[str, str]] = {}

#: **"代码就位但默认关"的域**：载体脚本在 argv 里**还不够**，启用开关开着才算有载体。
#: 为什么必须这样（Lead 2026-11-01 裁决口径的必然推论）：`8f` 步已经写进 ingest，argv 里
#: 永远有 `快讯日更.py`；若不看开关，④ 会立刻认为 news "已接线" ⇒ 假绿 —— 而它其实默认不跑。
#: 开关正本 = `快讯日更.py::gate_state()`（`_state\日更\启用_news.json`，fail-closed）；
#: 这里做一份**同口径**的读法（本进程属于编排器，`STATE` 就是它自己的目录），
#: `--self-test` ⑳k 交叉核对两份读法一致（防口径分裂）。
DOMAIN_CARRIER_GATE: dict[str, str] = {"news": "快讯日更.py"}


def news_gate_open(path: Path | None = None, today: str = "") -> tuple:
    """`_state\\日更\\启用_news.json` → `(是否启用, 说明)`。**fail-closed**（同 `快讯日更.gate_state`）。"""
    p = Path(path) if path is not None else (STATE / "启用_news.json")
    if not p.exists():
        return False, f"未启用（{p} 不存在）"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                           # noqa: BLE001
        return False, f"未启用（开关文件读不出来：{type(e).__name__}）"
    if not isinstance(d, dict) or d.get("enabled") is not True:
        return False, f"未启用（{p.name} 里 enabled != true）"
    if not str(d.get("approved_by") or "").strip():
        return False, f"未启用（{p.name} 没写 approved_by ⇒ 没有签字人，fail-closed）"
    until = str(d.get("until") or "").strip()
    t = (today or datetime.now().strftime("%Y-%m-%d"))[:10]
    if until and t > until[:10]:
        return False, f"未启用（{p.name} 的 until={until} 已过期）"
    return True, f"已启用（approved_by={d.get('approved_by')}）"


def carrier_scripts() -> set:
    """所有**载体**里出现过的脚本文件名（各 phase 的 step argv ∪ `原始层规则.BACKFILL`）。"""
    out: set = set()

    def _add(argv) -> None:
        for a in (argv or ()):
            b = os.path.basename(str(a)).strip()
            if b.endswith((".py", ".exe")):
                out.add(b)

    for ph in PHASES:
        try:
            steps = build_steps(ph, "20260101", "2026-01-01")
        except Exception:                                            # noqa: BLE001
            continue
        for st in steps:
            _add(st[2])
    try:
        import 原始层规则 as _RULES                                    # noqa: PLC0415
        for _d, spec in (getattr(_RULES, "BACKFILL", {}) or {}).items():
            if isinstance(spec, str):            # 兼容旧形态：直接给一条命令行
                _add(spec.split())
                continue
            if isinstance(spec, dict) and "cmd" in spec and "cmds" not in spec:
                _add(spec.get("cmd"))            # 单条形态（如 pool 的调样公告）
                continue
            cmds = spec.get("cmds") if isinstance(spec, dict) else spec
            if isinstance(cmds, dict):
                cmds = [cmds]
            for c in (cmds or []):
                _add(c.get("cmd") if isinstance(c, dict) else c)
    except Exception:                                                # noqa: BLE001
        pass
    return out


def uncovered_domains(domains=None, scripts=None, gates=None) -> list:
    """在 `DOMAINS` 里但**找不到载体**、也没显式豁免的域（升序）。纯函数，可注入（自检用）。

    `gates` = `{域: 开关是否开}`（注入用；缺省按 `DOMAIN_CARRIER_GATE` 真读开关文件）。
    """
    doms = tuple(domains if domains is not None else _raw_domains())
    have = carrier_scripts() if scripts is None else set(scripts)
    out = []
    for d in doms:
        if d in DOMAIN_CARRIER_EXEMPT:
            continue
        want = set(DOMAIN_CARRIERS.get(d) or ())
        if not (want and (want & have)):
            out.append(d)
            continue
        # 「代码就位但默认关」的域：开关没开 ⇒ **仍然算没有载体**（否则就是这个域在骗自己）
        g = DOMAIN_CARRIER_GATE.get(d)
        if g:
            on = (gates or {}).get(d) if gates is not None else news_gate_open()[0]
            if not on:
                out.append(d)
    return sorted(out)


def domain_carrier_verdict(today: str | None = None, *, domains=None, scripts=None,
                           todo=None, gates=None) -> tuple:
    """→ `(ok, why, 缺口列表)`。见文件头 ③：缺口**恰好等于**待办才绿。"""
    unc = uncovered_domains(domains=domains, scripts=scripts, gates=gates)
    td = dict(DOMAIN_CARRIER_TODO if todo is None else todo)
    t = today or datetime.now().strftime("%Y%m%d")
    new_gap = [d for d in unc if d not in td]
    stale = [d for d in td if d not in unc]
    expired = [f"{d}（{td[d][0]} 复查日 {td[d][1]}）" for d in td
               if d not in new_gap and t > str(td[d][1]).replace("-", "")]
    bad: list[str] = []
    if new_gap:
        bad.append("**新登记但无载体**（声明 ≠ 接线）："
                   + "、".join(f"{d}（期望 {DOMAIN_CARRIERS.get(d) or '未声明载体'}）"
                              for d in new_gap)
                   + " ⇒ 接线（挂进某个 phase 或 `原始层规则.BACKFILL`）或显式退役")
    if stale:
        bad.append("**待办已不成立却没清理**：" + "、".join(
            f"{d}（{td[d][0]}）" for d in stale)
            + " ⇒ 载体已补上/域已摘除，请把 `DOMAIN_CARRIER_TODO` 里这条删掉（否则这张表会变成永久静音）")
    if expired:
        bad.append("**待办过复查日**：" + "、".join(expired) + " ⇒ 补载体或退役，别再挂")
    return (not bad), "；".join(bad), unc


def show_domain_carriers(as_json: bool = False) -> int:
    """`--domain-carriers`：原始层域 → 载体 的**人读/机器视图**（只读源码，不跑任何步骤）。"""
    from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
    unc = uncovered_domains()
    ok, why, _ = domain_carrier_verdict()
    have = carrier_scripts()
    if as_json:
        _emit_env("日更机械 --domain-carriers", ok,
                  data={"domains": list(_raw_domains()),
                        "carriers": {d: list(DOMAIN_CARRIERS.get(d) or ())
                                     for d in _raw_domains()},
                        "carrier_scripts": sorted(have),
                        "exempt": DOMAIN_CARRIER_EXEMPT,
                        "todo": {k: list(v) for k, v in DOMAIN_CARRIER_TODO.items()},
                        "uncovered": unc, "why": why})
        return 0 if ok else 1
    print("=" * 84)
    print("原始层域 → 载体（判据：登记在册 ⇒ 必须有载体在跑；缺口必须恰好等于已登记待办）")
    print("=" * 84)
    for d in _raw_domains():
        if d in DOMAIN_CARRIER_EXEMPT:
            print(f"  {d:16s} 豁免 —— {DOMAIN_CARRIER_EXEMPT[d]}")
            continue
        want = list(DOMAIN_CARRIERS.get(d) or ())
        hit = [w for w in want if w in have]
        _g = DOMAIN_CARRIER_GATE.get(d)
        _gon, _gwhy = (True, "") if not _g else news_gate_open()
        if hit and _gon:
            print(f"  {d:16s} ✓ {hit[0]}")
        elif hit and not _gon:
            _todo = DOMAIN_CARRIER_TODO.get(d)
            print(f"  {d:16s} ⏳ 载体已就位但**默认关**（{_gwhy}）"
                  + (f" —— 待办 {_todo[0]}（复查日 {_todo[1]}）" if _todo else ""))
        elif d in DOMAIN_CARRIER_TODO:
            print(f"  {d:16s} ⏳ **无载体** —— 待办 {DOMAIN_CARRIER_TODO[d][0]}"
                  f"（复查日 {DOMAIN_CARRIER_TODO[d][1]}；期望载体 {want or '未声明'}）")
        else:
            print(f"  {d:16s} ✗ **无载体且未登记** —— 期望 {want or '未声明'}")
    print("-" * 84)
    print(("✓ " if ok else "✗ ") + (why or "全部域都有载体（或显式豁免）"))
    return 0 if ok else 1


def phase_carrier_tasks(phase: str) -> list:
    """`tasks.json` 里**真的**跑该 phase 的任务：`[(task_id, cron_expr, enabled), …]`。

    真值永远是 `apps/dsh_data_daily/tasks.json`（生产调度唯一真相）；本函数**只读**，
    读不到 ⇒ 空列表（判据不许把"读不到"当"没问题"：声明的 cron 相位会因空列表判红）。
    """
    out: list = []
    try:
        p = ROOT / "apps" / "dsh_data_daily" / "tasks.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                                # noqa: BLE001
        return out
    for t in (doc.get("tasks") or []):
        _c = t.get("command") or {}
        args = _c.get("args") or []
        if "--phase" in args:
            try:
                if args[args.index("--phase") + 1] == phase:
                    sch = t.get("schedule") or {}
                    out.append((t.get("id"), sch.get("expr") or "", bool(t.get("enabled"))))
            except IndexError:                                       # `--phase` 在末位（非法 argv）
                continue
    return out


def phase_carrier_verdict() -> tuple:
    """`(ok, why, detail)`：**声明（`PHASE_CARRIERS`）× 实况（`tasks.json`）** 对账。

    `detail[phase] = (kind, 说明, [(task_id, cron, enabled), …])`。
    """
    detail: dict = {}
    bad: list = []
    for ph in PHASES:
        kind, why = PHASE_CARRIERS.get(ph) or ("", "")
        hits = phase_carrier_tasks(ph)
        detail[ph] = (kind, why, hits)
        if not kind:
            bad.append(f"{ph}：相位未登记载体（PHASE_CARRIERS 缺项）")
        elif kind == "manual" and hits:
            bad.append(f"{ph}：声明 manual（无 cron 载体）却在 tasks.json 里被调度："
                       + "、".join(f"{i}({c})" for i, c, _ in hits)
                       + " —— 要么删任务、要么把本表改成 cron")
        elif kind == "cron" and not hits:
            bad.append(f"{ph}：声明 cron 但 tasks.json 里没有任务跑 `--phase {ph}`（声明 ≠ 接线）")
    # 反向：tasks.json 里用了 `--phase X` 而 X 不在 PHASES（拼错相位名不会被静默吞掉）
    try:
        doc = json.loads((ROOT / "apps" / "dsh_data_daily" / "tasks.json").read_text(encoding="utf-8"))
        for t in (doc.get("tasks") or []):
            args = (t.get("command") or {}).get("args") or []
            if "--phase" in args:
                x = args[args.index("--phase") + 1]
                if x not in PHASES:
                    bad.append(f"tasks.json 任务 `{t.get('id')}` 用了不存在的相位 `{x}`")
    except Exception:                                                # noqa: BLE001
        pass
    ok = not bad
    return ok, "；".join(bad), detail


def show_phase_carriers(as_json: bool = False) -> int:
    """`--phase-carriers`：相位 → 载体 的**人读/机器视图**（只读 tasks.json，不跑任何步骤）。"""
    ok, why, detail = phase_carrier_verdict()
    if as_json:
        # 🔴 走共享层 `_cli.emit_envelope`（**不许**在本脚本里再抄一份 envelope）：
        #    门禁「跨域写登记」D3 的 `JSON envelope` 职责是**棘轮只减不增** ——
        #    2026-11-19 我先用 `json.dumps({"schema": 1, …})` 直写，当场把本文件的
        #    份数从基线 4 顶到 5 ⇒ 该域 rc=1。改调正本后回到 4（与 :2279 同一处教训）。
        from _cli import emit_envelope                            # noqa: PLC0415
        emit_envelope("日更机械 --phase-carriers", ok,
                      {"phases": list(PHASES),
                       "carriers": {k: {"kind": v[0], "why": v[1],
                                        "tasks": [{"id": i, "cron": c, "enabled": e}
                                                  for i, c, e in v[2]]}
                                    for k, v in detail.items()},
                       "why": why})
        return 0 if ok else 1
    print("=" * 96)
    print("相位 → 载体（判据：声明 manual ⇒ tasks.json 不许有任务；声明 cron ⇒ 必须有任务；表覆盖 PHASES 全集）")
    print("=" * 96)
    for ph, (kind, why_, hits) in detail.items():
        tag = {"cron": "✓ cron", "manual": "⏳ 手动", "alias": "↪ 别名"}.get(kind, "✗ 未登记")
        where = "、".join(f"{i}({c}{'' if e else '·已禁用'})" for i, c, e in hits) or "—"
        print(f"  {ph:12s} {tag:8s} {where:44s} {why_}")
    print("-" * 96)
    print(("✓ " if ok else "✗ ") + (why or "全部相位都有载体声明，且与 tasks.json 实况一致"))
    return 0 if ok else 1


def _raw_domains() -> tuple:
    """`原始层.DOMAINS`（唯一真相；读不到 ⇒ 空元组 —— 判据不许把"读不到"当"没问题"）。"""
    try:
        import 原始层 as _RAW                                        # noqa: PLC0415
        return tuple(getattr(_RAW, "DOMAINS", ()) or ())
    except Exception:                                                # noqa: BLE001
        return ()


# ══════════════════════════════════════════════════════════════════════════════
# 写锁：优先级 / FIFO 排队 / 让路（2026-10-15 重构，老板明确要求）
#
# 为什么重构（**实测证据**，不是设想）：
#   · 旧实现 = **轮询式互斥、无优先级、无排队**：循环里只有"看有没有别人在跑、有就继续等"，
#     没有队列、没有 tie-break ⇒ 两个编排同时跑就**互等**。2026-10-14 实测（工作区\
#     期货链路修复_20261014\交接工单_20261014.md §6.2）：23:00 的 DSH 质检会话相隔 4 分钟
#     并发拉起 `--phase research` 与 `--phase main`，两条日志里**各自把对方列成写方**
#     （research: "写方：日更机械.py(pid=3032)"；main: "写方：日更机械.py(pid=6692)"），
#     双双跑到 2400s 上限，各写一份 `_busy.json`（23:41:59 / 23:46:04）⇒ **两个 rc=3、什么都没干**；
#     17:00 那轮整日日更 rc=1 也是同一族（日志里等 114 次、从未 finish）。
#     当晚（23:50）的补丁只把"编排器自己的进程名"从写方表里摘掉（确实不再循环等待），
#     **根因没解**：等还是"原地轮询"，没有排队、没有优先级、没有 tie-break。
#   · 新需求（老板 2026-10-15）：**优先级** —— 凌晨 03:00 起的复盘会话用自己的写操作时，
#     机械 phase 必须**让路**而不是和它抢；但让路**必须有上限**（补拉任务不能因为复盘跑 4 小时
#     彻底饿死）——超限就明确"让路失败/稍后再试"并**如实留痕**，不许静默挂死、也不许 rc=0 假装做完。
#
# 设计（三条不变量）：
#   ① **等待者不持锁**：等待只写自己的票据（`.mech.queue\q_*.json` 一个 JSON），不碰锁文件
#      ⇒ 不存在"互相持有对方要的东西"⇒ **死锁在结构上不可能**（不是靠超时兜住的）；
#   ② **锁是权威 + 原子获取**：`os.open(..., O_CREAT|O_EXCL)` 抢占（旧实现是 `write_text`，
#      后写者覆盖先写者 —— 那不是互斥，只是"最后写的人赢"），持锁者每 60s 写心跳
#      （长轮不会被误判成残锁：main 一轮墙钟可超 2h，旧实现 2h 后就允许别人合法抢锁）；
#   ③ **可解释**：每次"为什么在等 / 为什么放弃"都打印 **阻塞方是谁 + 优先级多少 + 心跳多久没动 +
#      按哪条判据回收 + 花的是哪本预算**（等待预算 `--wait-writers` vs 让路预算 `--yield-max`）。
#
# 仲裁规则（纯函数 `decide()` —— 自检直接钉死它，改坏必红）：
#   · **有效持有者存在**：持有者优先级**严格高于**我 ⇒ `yield`（让路，花让路预算）；
#     否则 ⇒ `wait`（排队等，花等待预算，语义与旧 `--wait-writers` 一致）。
#     ⚠️ **持锁者从不被抢占** —— 抢的是**等待者之间的次序**，不是正在跑的写方
#     （与硬约束 4「被锁时不杀他人进程」同一纪律；也让"让路"永远不会造成两个写方并发）。
#   · **无有效持有者（或被回收）**：**队首**才能取锁；排序键 = (优先级↓, 入队时刻↑, pid↑)
#     ⇒ 高优先级可**超车等待中的**低优先级等待者；同优先级 **FIFO（先到先得）**。
#   · **回收判据**（两条决定性 + 一条只告警）：
#     ① 持有者 pid **已不存在** ⇒ 立刻回收（进程都没了，无争议）；
#     ② 持有者 pid 还在、但**心跳停了超过 `HOLDER_MAX_S`（7200s = 沿用旧 2h 上限）** ⇒ 回收
#        （进程还在但不再推进 = 卡死；心跳由持锁线程刷新，正常长轮不会被回收）；
#     ③ 心跳停了但**未到** `HOLDER_MAX_S` ⇒ **只告警、不回收**（可能是超长子进程或机器卡住，
#        这时抢锁会造出两个写方 —— 宁可继续等，宁可让上层等到超时如实报）。
#   · **饥饿有界**：让路预算 `--yield-max`（缺省 600s/轮，老板要求"建议 ≤10 分钟/轮"）用尽
#     ⇒ 放弃本轮、记 `YIELD_FAILED(让路失败，稍后再试)` + rc=3（**不是 rc=0、也不是永久挂**）；
#     等待预算 `--wait-writers`（缺省 2400s，沿用旧值）用尽 ⇒ 记 `SKIP(busy)` + rc=3（旧行为不变）。
# ══════════════════════════════════════════════════════════════════════════════

HEARTBEAT_S = 60          # 持锁期间心跳间隔（秒）
HOLDER_MAX_S = 7200       # 心跳停多久算"持锁者卡死"（沿用旧 2h 上限，但从"最后一次心跳"起算）
TICKET_TTL = 1800         # 等待票据多久没心跳算僵尸（秒）
POLL_S = 20               # 轮询间隔（沿用旧 20s）
DEFAULT_WAIT_S = 2400     # 等待预算缺省（= 旧 --wait-writers 缺省）
DEFAULT_YIELD_S = 600     # 让路预算缺省（老板："让路必须有上限，建议 ≤10 分钟/轮"）


def _now() -> float:
    return time.time()


def _atomic_write_json(path: Path, obj: dict) -> None:
    """原子落盘（tmp + os.replace）—— 读者永不看到半截 JSON（旧实现是就地 write_text）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_holder() -> dict | None:
    """读锁文件 → dict（附 `_mtime`）；不存在 → None；坏 JSON → `{"_malformed": True, ...}`。"""
    if not LOCK.exists():
        return None
    try:
        st = LOCK.stat()
    except OSError:
        # stat 与读取之间被删/换手 ⇒ 当作"此刻无锁"，交给 try_claim 的 O_EXCL 定胜负
        return None
    try:
        d = json.loads(LOCK.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise ValueError("not a dict")
    except Exception:                                               # noqa: BLE001
        return {"_malformed": True, "_mtime": st.st_mtime}
    d["_mtime"] = st.st_mtime
    return d


def _pid_alive_default(pid: int) -> bool:
    return _pid_alive(pid)


def holder_reclaimable(h: dict | None, now: float | None = None, alive=None) -> tuple[bool, str]:
    """锁**可回收**吗 → (可否, 原因)。**纯函数**（`alive`/`now` 可注入 ⇒ 自检不用真进程、不用真等）。

    判据（与本节头部注释同一口径，改这里必须同步自检）：
      · 无锁文件 ⇒ 可（"无持有者"）；
      · 坏 JSON：刚写 300s 内的**不回收**（可能正被原子写入/被杀在半路），更久才回收；
      · pid ≤ 0 或**已不存在** ⇒ 可（判据①）；
      · pid 存活但**心跳停 > HOLDER_MAX_S** ⇒ 可（判据②）；
      · 其余 ⇒ 不可（含"心跳刚停但未到上限"的**告警档**：只告警不抢，见 `holder_text()`）。
    """
    now = _now() if now is None else now
    alive = _pid_alive_default if alive is None else alive
    if h is None:
        return True, "无持有者"
    if h.get("_malformed"):
        age = now - float(h.get("_mtime") or 0)
        if age > 300:
            return True, f"锁文件损坏且已 {int(age)}s 未更新"
        return False, f"锁文件损坏（{int(age)}s 前刚写，可能正在换手）"
    pid = int(h.get("pid") or 0)
    if pid <= 0:
        return True, "锁文件无有效 pid"
    if not alive(pid):
        return True, f"持有者 pid={pid} 已不存在"
    hb = float(h.get("hb") or h.get("t") or 0)
    stalled = (now - hb) if hb else 1e9
    if stalled > HOLDER_MAX_S:
        return True, f"持有者 pid={pid} 心跳已停 {int(stalled)}s（>{HOLDER_MAX_S}s 上限）"
    return False, f"持有者 pid={pid} 存活（心跳 {int(stalled)}s 前）"


def holder_text(h: dict | None, now: float | None = None, alive=None) -> str:
    """人读一行：谁持锁 · 优先级 · 持了多久 · 心跳多久前（含"心跳停但未到回收线"的告警）。"""
    if h is None:
        return "无持有者"
    now = _now() if now is None else now
    alive = _pid_alive_default if alive is None else alive
    pid = int(h.get("pid") or 0)
    hb = float(h.get("hb") or h.get("t") or 0)
    held = now - float(h.get("t") or hb or now)
    txt = (f"{h.get('name') or h.get('phase') or '?'}(pid={pid}, prio={int(h.get('priority') or 0)})"
           f" 持锁 {int(held)}s · 心跳 {int(now - hb) if hb else '?'}s 前")
    bad, why = holder_reclaimable(h, now, alive)
    if bad:
        return txt + f" ⇒ 可回收（{why}）"
    stalled = (now - hb) if hb else 1e9
    if stalled > HEARTBEAT_S * 3:
        txt += f" ⚠️ 心跳已停 {int(stalled)}s（未到回收线 {HOLDER_MAX_S}s，按纪律不抢）"
    return txt


def _blocker_text(blocker, now: float | None = None, alive=None) -> str:
    """阻塞方人读（持有者 / 队首等待者 / 非锁感知的外部写方）。"""
    if not blocker:
        return "无"
    if blocker.get("kind") == "external":
        return "外部写方（非锁感知）：" + (_fmt_busy(blocker.get("items") or []) or "?")
    if "enqueued" in blocker:                       # 队首票据
        return (f"队首 {blocker.get('name')}(pid={blocker.get('pid')}, "
                f"prio={int(blocker.get('priority') or 0)}, "
                f"早 {int((now or _now()) - float(blocker.get('enqueued') or 0))}s 入队)")
    return holder_text(blocker, now, alive)


def _blocker_json(blocker) -> dict | None:
    """阻塞方落台账（**留痕**：谁把我挡住、它什么优先级）。"""
    if not blocker:
        return None
    if blocker.get("kind") == "external":
        return {"kind": "external", "items": [[p, n] for p, n in (blocker.get("items") or [])]}
    return {k: blocker.get(k) for k in ("pid", "name", "phase", "priority", "enqueued", "t", "hb")
            if k in blocker}


def _ticket_live(t: dict, now: float, alive) -> bool:
    """票据还算"活的等待者"吗：pid 在 + 心跳不超过 TICKET_TTL。"""
    pid = int(t.get("pid") or 0)
    if pid <= 0 or not alive(pid):
        return False
    return (now - float(t.get("hb") or t.get("enqueued") or 0)) <= TICKET_TTL


def read_queue(now: float | None = None, alive=None, prune: bool = True) -> list[dict]:
    """读等待票据 → 列表（附 `_path`）。顺手清**明确已死**的票据（pid 不存在 / 心跳过期）。

    ⚠️ 只清死票据：清错一个活等待者会把它挤到队尾甚至让它永远等 —— FIFO 的公平性靠这条。
    """
    now = _now() if now is None else now
    alive = _pid_alive_default if alive is None else alive
    out: list[dict] = []
    if not QUEUE.exists():
        return out
    for f in sorted(QUEUE.glob("q_*.json")):
        d = None
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                           # noqa: BLE001
            try:                                                    # 坏票据：按 mtime 给 300s 宽限
                if now - f.stat().st_mtime > 300:
                    f.unlink()
            except OSError:
                pass
            continue
        if not isinstance(d, dict):
            continue
        d["_path"] = str(f)
        if not _ticket_live(d, now, alive):
            if prune:
                try:
                    f.unlink()
                except OSError:
                    pass
            continue
        out.append(d)
    return out


def decide(me: dict, holder: dict | None, queue: list[dict],
           now: float | None = None, alive=None) -> tuple[str, dict | None, str]:
    """**仲裁（纯函数）** → (动作, 阻塞方, 原因)。动作 ∈ {take, wait, yield}。

    · `take`  = 按规程该由我拿锁（无有效持有者，且我是队首）
    · `yield` = 阻塞方**严格高于**我的优先级 ⇒ 让路（花**让路预算**）
    · `wait`  = 阻塞方同/低于我 ⇒ 排队等（花**等待预算**）

    为什么抽成纯函数（学 2026-10-14 的教训 `writer_hit()`）："谁该先走"必须能被**直接断言** ——
    死锁那一族 bug 全是"看着判了、其实没判"，只能靠负例把它钉死。
    """
    now = _now() if now is None else now
    alive = _pid_alive_default if alive is None else alive
    my_prio = int(me.get("priority") or 0)
    if holder is not None:
        bad, _ = holder_reclaimable(holder, now, alive)
        if not bad:
            if (int(holder.get("pid") or 0) == int(me.get("pid") or 0)
                    and (not holder.get("token") or holder.get("token") == me.get("token"))):
                return "take", None, "已持锁（本进程重入）"          # 幂等：自己就是持有者
            hp = int(holder.get("priority") or 0)
            if hp > my_prio:
                return "yield", holder, f"持有者优先级 {hp} > 本进程 {my_prio} ⇒ 让路"
            return "wait", holder, f"持有者优先级 {hp} ≤ 本进程 {my_prio}（同/低优先级不抢占持有者）"
        # 可回收 ⇒ 当"无持有者"处理（摘锁交给 try_claim，那里靠 O_EXCL 定胜负）
    live = [t for t in queue if int(t.get("pid") or 0) != int(me.get("pid") or 0)
            or t.get("token") == me.get("token")]
    live = [t for t in live if _ticket_live(t, now, alive)]
    if not live:
        return "take", None, "无有效持有者、也没有别的等待者"
    head = min(live, key=lambda t: (-int(t.get("priority") or 0),
                                    float(t.get("enqueued") or 0), int(t.get("pid") or 0)))
    if int(head.get("pid") or 0) == int(me.get("pid") or 0):
        return "take", None, "队首（排序键 = 优先级↓ / 入队时刻↑）"
    if int(head.get("priority") or 0) > my_prio:
        return "yield", head, (f"队首优先级 {int(head.get('priority') or 0)} > 本进程 {my_prio}"
                               f" ⇒ 超车等待中的低优先级（{head.get('name')}）")
    return "wait", head, (f"队首 {head.get('name')}(prio={int(head.get('priority') or 0)}, "
                          f"pid={head.get('pid')}) 先入队 ⇒ 同/低优先级按 FIFO 等")


def _make_me(name: str, phase: str | None = None, priority: int = 0) -> dict:
    """本进程的锁身份（ticket 与 holder 共用同一份字段；token 用来防"心跳刷新到别人的锁上"）。"""
    t = _now()
    return {"pid": os.getpid(), "name": name, "phase": phase or name,
            "priority": int(priority), "token": uuid.uuid4().hex,
            "enqueued": t, "hb": t}


def try_claim(me: dict, alive=None, now: float | None = None) -> tuple[bool, str]:
    """按规程**原子**抢锁 → (成功?, 说明)。调用方负责"该不该抢"（见 `decide()`）。

    · 有效持有者 ⇒ 不抢（返回原因）；
    · 可回收 ⇒ **复核内容未变再删**（防误删刚刚换手的新锁），随后仍靠 `O_EXCL` 定胜负
      —— 两个进程同时摘残锁也不会双持（只有一个能建成新锁）。
    """
    now = _now() if now is None else now
    alive = _pid_alive_default if alive is None else alive
    h = read_holder()
    if h is not None:
        bad, why = holder_reclaimable(h, now, alive)
        if not bad:
            return False, why
        h2 = read_holder()
        if h2 is not None and (h2.get("pid"), h2.get("token")) == (h.get("pid"), h.get("token")):
            try:
                LOCK.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:                                    # noqa: BLE001
                return False, f"残锁摘除失败：{e}"
    STATE.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False, "被别人抢先（O_EXCL：同一瞬间只有一个能建成）"
    except OSError as e:                                            # noqa: BLE001
        return False, f"建锁失败：{e}"
    doc = {**me, "t": now, "hb": now,
           "t_iso": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
           "host": os.environ.get("COMPUTERNAME", "")}
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False))
    except OSError as e:                                            # noqa: BLE001
        try:                                                        # 写失败别留个空锁堵住别人
            LOCK.unlink()
        except OSError:
            pass
        return False, f"写锁失败：{e}"
    return True, ""


def acquire_lock(phase: str, priority: int = 0, name: str | None = None) -> tuple[bool, str]:
    """**单次**取锁尝试（老接口，语义不变：拿到/没拿到 + 原因）。

    为什么保留：`--self-test` ⑥ 用它钉"排他性"（同进程重复获取必须失败）；
    编排器主流程走 `acquire_queued()`（带优先级 + FIFO 排队的版本）。
    为什么必须加锁（2026-10-14 实测事故）：进程表扫描在"由 schtasks 启动的会话"里会失败，
    而原实现**失败即放行**（fail-open）⇒ 09:00 的 `--phase crypto` 与 08:29 的 main 实例
    **并发写同一 lake**，报 `_duckdb.TransactionException: cannot rollback - no transaction is active`
    ⇒ 锁不依赖任何外部命令，能拿到就说明"只有我在跑"（进程表只作辅助，抓非锁感知写方）。
    """
    return try_claim(_make_me(name or phase, phase, priority))


def release_lock(token: str | None = None) -> bool:
    """只在锁**确是自己**持有时删（pid + token 双核对；无 token 的老锁退化为只看 pid）。"""
    h = read_holder()
    if not h or h.get("_malformed"):
        return False
    if int(h.get("pid") or 0) != os.getpid():
        return False
    if token and h.get("token") and h.get("token") != token:
        return False                                                # 已被换手 ⇒ 别删别人的锁
    try:
        LOCK.unlink()
        return True
    except OSError:                                                 # noqa: BLE001
        return False


class LockHeartbeat:
    """持锁期间每 `HEARTBEAT_S` 刷新心跳 → 长轮不会被误判成残锁（旧实现没有心跳）。

    ⚠️ 为什么必须有心跳：`main` 一轮墙钟可超 2h（各步超时之和更大），而**旧实现**判残锁用
    "从持锁起算 > 7200s" ⇒ 活着的长轮会被别人**合法抢走** → 两个写方。心跳把判据换成
    "从**最后一次心跳**起算"，同样的 2h 上限就只在"进程还在但不推进"时才生效。
    （同类缺陷在 Rust 侧也有：`backup.rs::AutoLock` 持锁不刷 mtime ⇒ 单次快照 68 分钟就被判陈旧、
    实测三份快照同时在写 —— 见交接工单 §1.1。）
    锁被换手/心跳掉了 ⇒ 置 `stolen` 并停（不覆盖别人的锁）。
    """

    def __init__(self, interval: float = HEARTBEAT_S, token: str | None = None, quiet: bool = False):
        self.interval = float(interval)
        self.token = token
        self.quiet = quiet
        self.stolen = False
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, name="mech-lock-hb", daemon=True)

    def start(self) -> "LockHeartbeat":
        self._th.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            if not self.beat():
                return

    def beat(self) -> bool:
        """刷一次心跳 → 是否仍由本进程持有（False = 已被换手/心跳停）。"""
        h = read_holder()
        if (not h or h.get("_malformed") or int(h.get("pid") or 0) != os.getpid()
                or (self.token and h.get("token") and h.get("token") != self.token)):
            self.stolen = True
            if not self.quiet:
                print("  ⚠️ 写锁已被换手（心跳停）—— 本进程若仍在写库请立即停手排查", flush=True)
            return False
        h = {k: v for k, v in h.items() if not k.startswith("_")}
        h["hb"] = _now()
        try:
            _atomic_write_json(LOCK, h)
        except OSError:
            pass
        return True


def pending_higher_priority(priority: int, alive=None, now: float | None = None) -> dict | None:
    """队首是否有**严格高于我**优先级的等待者 → 该等待者（用于"让路点"，只报名、不抢）。"""
    now = _now() if now is None else now
    q = read_queue(now, alive)
    if not q:
        return None
    head = min(q, key=lambda t: (-int(t.get("priority") or 0),
                                 float(t.get("enqueued") or 0), int(t.get("pid") or 0)))
    if int(head.get("priority") or 0) > int(priority):
        return head
    return None


def acquire_queued(name: str, phase: str | None = None, priority: int = 0,
                   max_wait: int = DEFAULT_WAIT_S, yield_max: int = DEFAULT_YIELD_S,
                   poll: float = POLL_S, quiet: bool = False, alive=None,
                   check_external=None) -> dict:
    """**带优先级 + FIFO 排队的取锁**（编排器主流程用）→ 结果 dict。

    → `{"ok", "kind": acquired|yield_timeout|busy_timeout, "why", "waited", "yielded",
        "token", "me", "blocker"}`

    · 本函数**先登记票据再排队**（等待者不持锁 ⇒ 死锁不可能）；
    · 预算两本账：被**更高优先级**挡住时计时进"让路预算"（`yield_max`），
      同/低优先级挡住时进"等待预算"（`max_wait`，旧 `--wait-writers` 语义不变）；
    · `check_external` 传 `other_writer_running` ⇒ 还要确认**非锁感知的**外部写方不在跑
      （那类进程不认锁，只能靠进程表兜；旧实现同样这么干）；
    · 无论成功失败都撤掉自己的票据（`finally`）。
    """
    alive = _pid_alive_default if alive is None else alive
    me = _make_me(name, phase, priority)
    STATE.mkdir(parents=True, exist_ok=True)
    QUEUE.mkdir(parents=True, exist_ok=True)
    ticket = QUEUE / f"q_{int(me['enqueued'] * 1000):016d}_{os.getpid()}.json"
    _atomic_write_json(ticket, me)
    t0, last, yielded, last_print = me["enqueued"], me["enqueued"], 0.0, -1e9
    blocker, why, action = None, "", ""
    try:
        while True:
            now = _now()
            action, blocker, why = decide(me, read_holder(), read_queue(now, alive), now, alive)
            if action == "take":
                ext = list(check_external() or []) if check_external else []
                if ext:                                             # 非锁感知写方 ⇒ 让门、不占锁
                    action = "wait"
                    # 留痕（DEF-20261120-14 收口②）：把**判定依据**一起写进 blocker ⇒ 台账
                    # `机械_*_busy.json` 里能看到每个候选的 argv1 与结论（真写方/只读入口/自检模式）。
                    blocker = {"kind": "external", "items": ext, "probe": list(_PROBE_LAST)}
                    why = f"外部写方（非锁感知）：{_fmt_busy(ext)}"
                else:
                    ok, cw = try_claim(me, alive=alive, now=now)
                    if ok:
                        return {"ok": True, "kind": "acquired", "why": why,
                                "waited": round(now - t0, 1), "yielded": round(yielded, 1),
                                "token": me["token"], "me": me, "blocker": None}
                    why = f"取锁未成：{cw}"
            dt = max(0.0, now - last)
            last = now
            if action == "yield":
                yielded += dt
            if action == "yield" and yielded >= max(0.0, float(yield_max)):
                return {"ok": False, "kind": "yield_timeout", "why": why,
                        "waited": round(now - t0, 1), "yielded": round(yielded, 1),
                        "token": me["token"], "me": me, "blocker": blocker}
            if max_wait and (now - t0) >= max_wait:
                return {"ok": False, "kind": "busy_timeout", "why": why,
                        "waited": round(now - t0, 1), "yielded": round(yielded, 1),
                        "token": me["token"], "me": me, "blocker": blocker}
            if not quiet and (now - last_print) >= 60:
                last_print = now
                print(f"  ⏳ {'让路' if action == 'yield' else '排队'}：{why}"
                      f"｜本进程 prio={me['priority']}｜让路 {int(yielded)}s/{int(yield_max)}s"
                      f"｜已等 {int(now - t0)}s/{int(max_wait)}s"
                      f"｜阻塞方：{_blocker_text(blocker, now, alive)}", flush=True)
            me["hb"] = _now()
            _atomic_write_json(ticket, me)                          # 票据心跳（僵尸票据靠它过期）
            time.sleep(poll)
    finally:
        try:
            ticket.unlink()
        except OSError:
            pass


def write_giveup_record(phase: str, res: dict, day: str = "", steps: list | None = None,
                        extra: dict | None = None) -> Path:
    """放弃本轮（让路失败 / 等不到空闲）⇒ **如实留痕**（不是 rc=0 假装做完）。

    文件名沿用旧风格（`机械_<phase>_<stamp>_busy.json`），让路失败另用 `_yield` 后缀 +
    `YIELD_FAILED(让路失败，稍后再试)` —— 因为它的**处置不同**（等对方结束再跑，而不是"等空闲"）。
    """
    STATE.mkdir(parents=True, exist_ok=True)
    kind = res.get("kind") or "busy_timeout"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    p = STATE / f"机械_{phase}_{stamp}_{'yield' if kind == 'yield_timeout' else 'busy'}.json"
    doc = {"schema": 2,
           "verdict": ("YIELD_FAILED(让路失败，稍后再试)" if kind == "yield_timeout" else "SKIP(busy)"),
           "started": datetime.now().isoformat(), "day": day, "phase": phase,
           "steps": steps or [], "elapsed_s": res.get("waited") or 0, "failed": [],
           "why": res.get("why"),
           "give_up": {"kind": kind, "reason": res.get("why"),
                       "waited_s": res.get("waited"), "yielded_s": res.get("yielded"),
                       "priority": (res.get("me") or {}).get("priority"),
                       "blocker": _blocker_json(res.get("blocker"))}}
    if extra:
        doc.update(extra)
    _atomic_write_json(p, doc)
    return p


# ══════════════════════════════════════════════════════════════════════════════
# **放弃轮告警台账**（2026-11-05，**DEF-20261103-18 验收 ③**）
#
# 为什么单开一份 JSONL（而不是只写 `机械_<phase>_<stamp>_busy.json`）：
#   · 放弃轮台账**按 phase 散在几百个文件里** ⇒ 复盘要回答"这一周有没有主链被饿死"
#     必须扫全目录、还得逐份判 verdict；单开一份 append-only JSONL 才一条命令查完；
#   · 旧的 `SKIP(busy)` **看起来就是"正常让路"**（`failed=[]`）⇒ 复盘/门禁的红判据看不见它，
#     "当天整条链一步没跑"在台账里与"让路成功"同形 —— 这是本仓反复强调的"没跑 ≠ 通过"盲区。
# 口径：
#   · **只增不改**（append）：不许去重/覆盖（"同一天被饿死两次"必须留两条）；
#   · `severity=HIGH` 只在**主链**（`PHASE_WAIT_S[phase] == MAIN_CHAIN_WAIT_S`）被饿死时给；
#     其余记 INFO（仍然可查，但不该把"每小时链晚一小时"和"当天 A 股链全缺"混成一个等级）；
#   · rc **仍是 3**（退出码契约不变）—— 告警是**加法**，不改既有语义。
# ══════════════════════════════════════════════════════════════════════════════
ALARM_FILE = "告警.jsonl"


def alarm_path(state_dir: Path | None = None) -> Path:
    """告警台账落点（跟 `STATE` 走 ⇒ 自检换 `ADATA_MECH_STATE` 时不会污染产线）。"""
    return Path(state_dir or STATE) / ALARM_FILE


def _starved_info(phase: str, res: dict, wait_budget: int, pending: list) -> dict:
    """把"本轮为什么一步没跑"结构化（台账 / 告警台账 / 统一日志**共用这一份口径**）。

    纯数据组装（无 IO、无时钟）⇒ 自检可直连断言。
    """
    bl = _blocker_json(res.get("blocker")) or {}
    if bl.get("kind") == "external":
        items = bl.get("items") or []
        b_pid, b_name = (items[0][0], items[0][1]) if items else (None, None)
    else:
        b_pid, b_name = bl.get("pid"), (bl.get("phase") or bl.get("name"))
    main_chain = PHASE_WAIT_S.get(phase) == MAIN_CHAIN_WAIT_S
    return {
        "phase": phase,
        "main_chain": bool(main_chain),
        "kind": res.get("kind"),
        "waited_s": res.get("waited"),
        "yielded_s": res.get("yielded"),
        "wait_budget_s": int(wait_budget),
        "priority": (res.get("me") or {}).get("priority"),
        "blocker_pid": b_pid,
        "blocker_phase": b_name,
        "n_pending": len(pending or []),
        "pending": list(pending or []),
        "consequence": ("当日主链一步没跑（该 phase 每天只有一次机会）" if main_chain
                        else "本轮未跑；该 phase 不是主链，下一轮/次日会再来"),
    }


def write_alarm(kind: str, phase: str, starved: dict, ledger: str = "",
                state_dir: Path | None = None) -> Path:
    """追加一条告警（`_state\\日更\\告警.jsonl`）。写失败**不吞**（打印告警后继续，rc 不受影响）。"""
    p = alarm_path(state_dir)
    rec = {"schema": 1, "ts": datetime.now().isoformat(timespec="seconds"),
           "kind": kind, "severity": "HIGH" if starved.get("main_chain") else "INFO",
           **starved, "ledger": ledger}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:                                            # noqa: BLE001
        print(f"  ⚠️ 告警台账写入失败（{type(e).__name__}: {e}）—— stdout/统一日志里仍有记录")
    return p


def read_alarms(days: int = 7, state_dir: Path | None = None,
                now: datetime | None = None) -> list[dict]:
    """读最近 `days` 天的告警（按 ts 升序）。坏行/半行**跳过**（append 可能被中断在半行）。"""
    p = alarm_path(state_dir)
    if not p.exists():
        return []
    cut = ((now or datetime.now()) - timedelta(days=max(0, int(days)))).isoformat()
    out: list[dict] = []
    try:
        fh = open(p, "r", encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except Exception:                                       # noqa: BLE001
                continue
            if str(rec.get("ts") or "") >= cut:
                out.append(rec)
    out.sort(key=lambda r: str(r.get("ts") or ""))
    return out


#: 本轮「探测/闸门失败」留痕（`commit=False` 的干跑/自检不记；真跑记进台账 `alerts` + `告警.jsonl`）。
_PROBE_ALERTS: list[dict] = []


def probe_fail_alert(detail: str, *, phase: str = "crypto", cmd: str = "",
                     state_dir: Path | None = None) -> dict:
    """探测失败 ⇒ **fail-open 照跑，但必须显式留痕**（2026-11-19，Lead 批；判据 = 体检 ㉜ WARN）。

    病灶（2026-11-19 13:04，`加密归档源.py` 被改坏一整天）：闸门只打一行
    `… 探测失败（rc=1，stdout 无 envelope；stderr 末行=UnboundLocalError…）⇒ 按 fail-open 照跑`，
    把「脚本必崩」显示成「探测抖了一下」⇒ 当天 b5/b5b 全崩、没人报警（详见 `已知陷阱.md`）。

    三条口径（相邻两条都不许省）：
      ① **行为不变**：仍 fail-open 照跑（无待办时 b5 是秒级空跑；关闸会让积压静默长眠）；
      ② **留痕**：append 进 `_PROBE_ALERTS`（由台账 `alerts` 字段落盘）+ `_state\\日更\\告警.jsonl`
         （`kind=probe_failed`，`--alarms` 可查）；
      ③ **判据可见**：`日更自动化体检.py` ㉜ 读它 ⇒ **WARN**（不是 FAIL：一次侦测抖动不该卡死整条链）。
    """
    _rc = re.search(r"rc=(-?\d+)", detail or "")
    _err = re.search(r"stderr 末行=([^）)]*)", detail or "")
    _exc = re.match(r"^探测失败（([A-Za-z_][A-Za-z0-9_]*)\s*:", detail or "")
    rec = {"kind": "probe_failed", "phase": phase,
           "code": (_exc.group(1) if _exc else ""),
           "rc": (int(_rc.group(1)) if _rc else None), "cmd": cmd,
           "stderr_last": ((_err.group(1) if _err else "") or "")[:200],
           "detail": (detail or "")[:300],
           "ts": datetime.now().isoformat(timespec="seconds")}
    _PROBE_ALERTS.append(rec)
    write_alarm("probe_failed", phase,
                {"main_chain": False, "code": rec["code"], "rc": rec["rc"], "cmd": cmd,
                 "stderr_last": rec["stderr_last"], "detail": rec["detail"]},
                state_dir=state_dir)
    return rec


def show_alarms(as_json: bool = False, days: int = 7) -> int:
    """`--alarms`：放弃轮告警的**人机双视图**（复盘/门禁的读入口，与写入同一份口径）。"""
    rows = read_alarms(days=days)
    high = [r for r in rows if r.get("severity") == "HIGH"]
    if as_json:
        # 🔴 走共享层 `_cli.emit_envelope`（**不许**在本脚本里再抄一份 envelope）：
        #    门禁「跨域写登记」D3 把「JSON envelope」列为**只许一份实现**的职责，棘轮
        #    `DUP_BASELINE["JSON envelope"]["日更机械.py"] = 4` **只减不增** —— 首版这里抄了一份
        #    `json.dumps({"schema": 1, …})` ⇒ 该域当场 rc=1（实测）。改调正本后份数回到 4。
        #    ⚠️ 字段形态也随之对齐契约冻结清单 §1：额外字段一律进 `data`，不摊在顶层。
        from _cli import emit_envelope                             # noqa: PLC0415
        emit_envelope("日更机械 --alarms", True,
                      data={"days": int(days), "n": len(rows), "n_high": len(high),
                            "path": str(alarm_path()), "alarms": rows})
        return 0
    print("=" * 88)
    print(f"放弃轮告警（最近 {days} 天）：共 {len(rows)} 条，其中**主链饿死 {len(high)} 条**"
          f"｜台账：{alarm_path()}")
    print("=" * 88)
    if not rows:
        print("  （没有放弃轮告警：既没饿死、也没让路失败）")
        return 0
    for r in rows:
        flag = "🚨 HIGH" if r.get("severity") == "HIGH" else "   INFO"
        print(f"{flag} {str(r.get('ts'))[:19]} {r.get('phase')} "
              f"{r.get('kind')} 等 {r.get('waited_s')}s/{r.get('wait_budget_s')}s "
              f"阻塞方={r.get('blocker_phase') or r.get('blocker_pid')} "
              f"未跑 {r.get('n_pending')} 步")
        print(f"        {r.get('consequence')}")
    return 0


def _fmt_busy(busy) -> str:
    return ",".join(f"{n}(pid={p})" for p, n in busy)


# ══════════════════════════════════════════════════════════════════════════════
# crypto 两阶段的**轮次参数**（2026-10-19 老板令：「加密的增量更新只落原始层」）
#
# 为什么这些参数要在**编排层**解析一次、再以显式值传给两条命令（而不是两边各传 `auto`/缺省）：
#   ① `--freqs auto` 是 `加密日更.py` 在**子进程启动那一刻**按 `datetime.now().hour` 解析的
#      ⇒ c1 跑满一段（实测单轮最长 1763s）后再起 c1b，一旦**跨小时**就解析成**另一组档位**
#      ⇒ 原始层按 A 组档位归档、回放按 B 组档位要字节 ⇒ `--from-raw` 必然报"缺原始层"（fail-closed）。
#   ② 缺省日窗口同理：两边都是"自己启动那一刻的 UTC 今天往前 2 天"，跨 **UTC 日**（本地 08:00）就差一天。
#      `_raw_day_of()`（`_cryptosrc.py`）对 exchangeInfo 这类无窗口参数的请求直接用运行日归档，
#      跨日时连"标的解析"都会缺字节。
#   ③ 所以：**一轮 = 一次解析**，c1/c1b 拿到的是**逐字相同**的 `--freqs/--start/--end`。
#      ⇒ 判据 = `--self-test` ⑫ 组（两条 argv 的三元组必须全等，且档位表与正本 `加密日更.py`
#        的 `FREQ_ROTATION` 逐字一致 —— 副本漂移即判红）。
# ══════════════════════════════════════════════════════════════════════════════

#: `--freqs auto` 轮转表的**副本**；正本 = `scripts\v2\落地\加密日更.py::FREQ_ROTATION`。
#: ⚠️ 只许两边同时改；改一边不改另一边 ⇒ 自检 ⑫ 组判红（同 `加密质检.py` C9 周期契约的思路）。
CRYPTO_FREQ_ROTATION = (("1d", "1h"), ("5m", "30m"), ("15m", "4h"), ("8h", "1m"))

#: 两阶段共用的 UTC 日窗口长度。
#:
#: 🔴 **2026-10-21 从 3 改成 1**（开发模式；根因是实测的容量算术，见下）：
#:   · 每小时 c1 只转 **2 档**，`--budget 150`（每数据集）；取数实测 **0.69s/请求**
#:     ⇒ 每轮 kline 大约只跑得了 **215 个 (标的×日) 单元**；
#:   · 窗口 3 天 ⇒ 那 2 档每轮要覆盖 `525 × 3 = 1,575` 个单元，覆盖率上限 **14%**；
#:     同一档一天只轮到 6 次（8 档 / 2 档一轮）⇒ 6 × 215 = 1,290 < 1,575 ⇒ **永远补不满**；
#:   · 实测证据：2026-10-20 原始层各周期只有 **132~225 / 525 只**（10-19 为 179~332），
#:     而 23:00 的 `--from-raw` 只能回放这些 ⇒ 库里持续落后、C3/C7 天天红。
#: 窗口降到 1 天后：每轮 2 档只需 `525 × 2 = 1,050` 单元…**仍然超**，但配合"每档 3 趟/天"
#: （8 档 / 2 档一轮 = 4 小时一轮 ⇒ 每档 6 趟/天）使"每天可覆盖量 ≥ 每天新增量"成立；
#: 漏掉的日由 c1 自带的**中间洞扫描**（30 天回溯）兜底补，不会因为窗口短而长期缺失。
#: 判据 = `--self-test` ⑬e（容量模型：`每轮容量 × 每天趟数 ≥ 每天新增`，任一侧漂移即红）。
CRYPTO_WINDOW_DAYS = 1

#: c1 的 kline 预算（秒）与实测单请求耗时（秒）—— ⑬e 的容量模型用这两个数，不写魔法数。
#:
#: 🔴 **2026-10-26 从 150 改成 400**（本日质检实测：小时链长期补不满原始层）：
#:   · 事实：c1 每轮 `未跑(预算) 3901~4155` 单元（02:00 那轮 3942 / 请求仅 870 次 / 墙钟 610s），
#:     而 `crypto` phase 现在**只有 c1 一步**（c1b/c2/c3 已在 2026-10-20 移到 `cryptonight`）
#:     ⇒ 一小时那 3600s 里 **80% 是空的**，预算却还停在"与 c1b 入库能力配套"的旧值
#:     （150s ≈ 215 单元 ≈ c1b 240s 的 2 倍，那是**同轮两阶段**时代的算法）。
#:   · 后果实测：原始层 kline 2026-10-24 各档只有 **125~247 / 522 只**、10-25 只有 **97~119 / 522 只**
#:     ⇒ 库里 5m/15m/30m/1h/4h/8h 的水位停在 10-23（`md_tools status` 报最大滞后 53 小时）。
#:   · 400s × 5 个数据集窗口 ≈ 2000s（+ symbol_meta）仍在 3600s 节拍内（步超时 3000s ≤ 3600）。
#:   · 判据：⑬e 容量模型（现在把**尾日补完**那 1 天算进需求）+ 「步超时之和 ≤ 3600s」。
CRYPTO_KLINE_BUDGET_S = 400.0
CRYPTO_SEC_PER_REQUEST = 0.69
CRYPTO_SYMBOLS_EST = 525

#: `--raw-only` 的**尾日补完**额外天数：c1 的窗口是"UTC 今天"，而当天在收线前落的层永远是
#: 半截 ⇒ `加密日更.py` 会把**昨天**并进窗口重取一次（`尾日补完`）。所以真实需求 = 窗口 + 1 天。
#: 🔴 2026-10-26 补进 ⑬e：原模型只算 `CRYPTO_WINDOW_DAYS` ⇒ 需求少算一半，容量"看着够"
#: （1.24×）而实测覆盖率只有 20~45% —— 这就是"判据自己腐烂"的典型形态。
CRYPTO_TAIL_DAYS = 1

# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-10-27（缺陷单 DEF-20261027-08 验收 ③）：**小时链单轮墙钟上限 1800s**
#
# 现场（本单 §1/§4）：`--phase crypto` 每轮实测 948~1696s **且**撞锁那轮 2412s
#   （`机械_crypto_20261027-114014_busy.json`）—— 因为锁等待预算沿用全局 `--wait-writers=2400`
#   而步超时 3000s ⇒ **结构上允许一轮跑到 ~5400s**，远超 1 小时节拍（`MultipleInstancesPolicy=
#   IgnoreNew`：单轮 > 3600s 时下一小时的触发被**静默丢掉**，事后只看到"少了一轮"）。
#
# 新口径（三道闸，任一条回退 ⇒ 自检 ⑬f 当场红）：
#   ① `crypto` phase 的**锁等待预算**收到 `CRYPTO_LOCK_WAIT_S`（240s）：等不到就以 rc=3 让路，
#      一小时后再来 —— 不再用 40 分钟等一把锁（等锁 ≠ 干活，且台账上看不出"在等"）；
#   ② c1 步超时 3000 → `CRYPTO_STEP_TIMEOUT_S`（1500s）；
#   ③ c1 带 `--round-budget`（`加密日更.py`，本轮新增）：**整轮**预算 1400s，到点自停并写
#      "未跑(预算)" 标记 ⇒ 记 PARTIAL（rc=4，见 `exit_code`）而不是被超时杀掉（rc=124 会被
#      误判成"真失败"）。kline 排在最前 ⇒ 它的 400s 窗口不受影响（⑬e 容量模型照旧成立）。
#   ⇒ 240 + 1500 = **1740 ≤ 1800**（⑬f 求和判据）。
# ⚠️ 这三条**不是放宽**：判定口径（谁改回 3600 节拍内"能跑多久就跑多久"）只变紧；代价是
#   每轮预算从"理论 2000s+"降到 1400s 的**确定性**，多出来的工作留给下一轮（滚动推进本来就是设计）。
CRYPTO_ROUND_MAX_S = 1800
CRYPTO_LOCK_WAIT_S = 240
CRYPTO_STEP_TIMEOUT_S = 1500
CRYPTO_ROUND_BUDGET_S = 1400
#: `cryptobatch` 的**锁等待预算**（2026-11-12 老板拍 A：cron 08:15→08:30 + 本预算 2300s）。
#: 依据：步超时之和 **19,200s**（= 2026-11-16 b5 拆 b5+b5b 后的 18,120 + 2026-11-18 新增 b0b 的 300 + b0c 180 + 2026-11-19 b0d 180→600）+ 2,300 = **21,500s** ≤ 6h 窗口 21,600s（自检 ⑬f 真读本值，缺登记即红）；
#: 另一头 rawbackfill 最坏 17,820s ⇒ 08:26 收工 < 08:30，两段不重叠。
CRYPTO_BATCH_WAIT_S = 2300

# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-12-02（**DEF-20261111-20** ② 的 b5 半）：**b5 的两个上限谁主导** —— 定为「时间预算主导」。
#   现场（2026-12-02 14:00 轮，`机械_cryptoarchive_20261202-140003.json` b5 tail）：
#     `⏱ --limit 1200 已用尽 ⇒ 剩余未跑`｜`完成：文件 1200 … 未跑 1 … 1314.6s`｜`窗口=1500s`
#   ⇒ 额度先用尽、窗口还剩 185s，只差 **1 个单元**没跑；而脚本按设计「未跑>0 ⇒ rc=1」
#     ⇒ 整步记 fail、整轮 verdict=PARTIAL。**产能没问题（1.2×日增早达标），是上限先后顺序错了**。
#   判据（自检 ⑬t-b5 逐条钉死）：`--limit × S_PER_FILE_FLOOR ≥ 窗口` ⇒ 额度不许先于窗口用尽。
#   为什么不做"逐日动态算 limit"：需要持久化 s/文件 EMA、且速率变慢时仍会退化成今天这种
#     "差 1 个单元"的边界；而静态取一个**只作防失控**的大额度更简单、可审计、两侧都安全：
#     · 正常日：窗口先到 ⇒ 产能由预算决定（额度 2,000×1.33=2,660s ≫ 1,700s）；
#     · 异常快（<0.85s/文件）：额度先到，但 2,000 文件 > 1.2×日增 827 ⇒ 不可能积压。
#: metrics 单文件的**最坏实测**秒数（2026-11-11 生产 1.328；2026-12-02 1.096；取上界再留余量）。
CRYPTO_B5_S_PER_FILE_FLOOR = 1.33
#: metrics 队列**日增**（2026-11-11 实测 684；12-01/12-02 水位行 ≈689；取大者 ⇒ 判据更严）。
CRYPTO_METRICS_DAILY = 689


# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-11-05（**DEF-20261103-09**）：**b4「全项目门禁」步超时按实测 p95 重定**（原 2400s）
#
# 现场：`门禁.py --dry-run --full` 自报"76 域 / 按最近 3 天 p50 预估 37.9 分钟"（2274s），
#   而 b4 的 timeout=2400s ⇒ 余量 126s（5.5%）。11-03、11-04 **两晚** b4 rc=124（elapsed 打满 2400.0s）。
#
# 实测（`logs\2026-*\seg-*.jsonl` 里 `run.start/run.finish` 的 `dur_ms`，筛 `argv` 含 `--full`
#   且**真跑完**的四轮；`logs\_seal\*.json` 只是封口清单，不含事件）：
#     · 2026-11-03 11:29:27  → **2733.3s**
#     · 2026-11-03 17:21:59  → **2390.5s**
#     · 2026-11-04 00:52:37  → **2463.7s**
#     · 2026-11-04 02:11:26  → **2619.1s**
#     · 2026-11-04 03:30（b4 那轮）→ **2400s 被杀，没有 finish**（第 5 个样本，只有下界）
#   另：`机械_rawbackfill_20261103-164802.json` 的 b4 是 **rc=1 / el=2390.7s**（域有红但跑完了）
#   —— 离 2400s 只差 **9.3s**，这就是"余量 5%"的现场形态。
#   ⇒ p50 = **2541.4s**、p95 = **2733.3s**（n=4 ⇒ p95 即最大）。
#   🔴 关键：**"每域 p50 之和"（2274s）系统性低估"整轮墙钟"（实测 p50 2541s，差 267s = 11.7%）**
#      —— 每域都有方差，方差在总和里累积；所以预算**不许**按"每域 p50 之和"定。
#   ⇒ 旧预算 2400s **低于实测 p50** ⇒ 结构上约一半的夜晚会超时（实测 4 轮里 3 轮 >2400）。
#
# 新预算 = ceil(p95 × 1.2 / 60) × 60 = **3300s**（判据 = `--self-test` ㉕：改小到 2400 即红）。
#   · 覆盖：p95 2733.3s 的 1.2 倍 = 3280s ⇒ 3300s 留 567s（21%）余量；
#   · 时间线：03:30 起跑 ⇒ 最迟 **04:25** 收尾（后面没有别的写方；08:30 才是加密日批）；
#   · **不许靠降档解决**（`--dev`/跳域 = 该跑的域没跑 = 假绿）：argv 仍钉死 `--full --yes`，
#     由 ㉕b 断言"没被降档"。
#   ⚠️ **副作用（必须一起算）**：b4 不再被 2400s 砍 ⇒ `rawbackfill` 的墙钟上限**跟着涨**
#      （见下一段 `RAW_BACKFILL_CEILING_S`）—— 所以等待预算要按"改后上限"定，不是旧实测。
# ══════════════════════════════════════════════════════════════════════════════
GATE_FULL_P50_S = 4308.75    # 实测整轮墙钟中位（2026-11-12 四轮：4183.6 / 4552.5 / 4155.2 / 4433.9）
GATE_FULL_P95_S = 4552.5     # 实测整轮墙钟 p95（n=4 ⇒ 最大；2026-11-12 02:13 那轮）
GATE_BUDGET_S = int(GATE_FULL_P95_S * 1.2 + 59.99) // 60 * 60                   # = 5520（5463 ⇒ 取整到分钟）
GATE_OLD_BUDGET_S = 2400     # 旧值（只用来算"长跑相位的上限被抬高了多少"）

# 🔴 2026-11-12 再定（老板拍板 ②，数据量增长后的**常态上抬**）：3300 → **5520s**
#   （老板批的数是 5460 = 4550×1.2；本常量走"p95×1.2 再向上取整到分钟"的既有公式 ⇒ 实得 5520，
#     比批复值多 60s、更保守，不是放宽。要逐字 5460 就改 `GATE_FULL_P95_S`，那等于改实测值。）
#   实测（`logs\2026-11-12\*.jsonl` 里 `run.finish` 的 dur_ms，80 域全量档）：
#     · 00:58 → 4183.6s · 02:13 → 4552.5s · 03:29 → 4155.2s · 09:25 → 4433.9s
#   旧预算 3300s 的四条依据（p95 2733.3 × 1.2）来自 11-03/11-04；今天**四轮全部超过 4100s**
#   ⇒ b4 就算拿到锁也会在 3300s 被 rc=124 砍掉（这是 11-12 白天最容易被忽略的一条）。
#   归因（02:13 那轮逐域）：+789s 摊在 12 个域、最大单域 +121.6s ⇒ **没有单域爆雷**，是数据量增长；
#   其中 `业务层重建 707.0s` 是**判据变严**（全量 argv 从 idx 扩到 idx,pools），不是变慢。
GATE_FULL_NOTE = "2026-11-12：四轮 4155.2~4552.5s；旧 3300 已系统性低于实测"

# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-11-08：**b4 遇门禁单例锁不再静默放弃**（`--wait-lock 420`）
#
# 现场（老板 2026-11-08 05:4x 实测，`_state\日更\机械_rawbackfill_20261108-033003.json`）：
#   b4 = `门禁.py --full --yes`，03:30 起跑时恰有别的会话在跑 `门禁.py --affect`
#   （03:39 一次、03:5x 一次、还有一次持锁 4 分钟以上）⇒ b4 **0.3 秒**返回 rc=4 就收场。
#   台账写的是 `failed=['b1','b4']`、`state=fail` ⇒ **读的人以为"门禁跑过且红了"**；
#   真相是那晚 **77 个域一个都没跑**（`门禁.py --status` 自述窗口内被挡下 173 次）。
#   `rc=4` 的语义本来就是"没跑、也不是失败"，问题不是记错，是**没人等它**。
#
# 口径（2026-11-08 改；**不放宽任何判据**）：
#   · b4 argv 追加 `--wait-lock GATE_LOCK_WAIT_S`（2026-11-12 起 4800s；门禁侧退避
#     60/120/240/480/900，总等待 ≤ 4800s）；
#     **等待期间不持锁、不跑任何域** ⇒ B0 的单写者语义原样保留；
#   · 等不到 ⇒ 门禁仍 rc=4，但 b4 在台账里记 `state=skipped_locked`（**不进 `failed`**）+
#     `lock_blocked{holder_pid,…}` + `note`「单例锁占用（PID=…）⇒ 未执行任何域」；
#     整轮 verdict 落 `SKIP(busy)`（与"撞锁没轮到"同族：**不是 PASS、rc 仍非 0**）；
#   · 步超时 = `GATE_BUDGET_S + GATE_LOCK_WAIT_S`（5520+4800=10320s）：**等锁不许挤掉跑域的预算**
#     （否则等到锁后只剩 4800s，而今天实测整轮 4155~4552s 已经贴着上限）。
#   ⚠️ 代价（必须一起算）：`rawbackfill` 最坏墙钟 +4800s ⇒ 见 `RAW_BACKFILL_CEILING_S`；
#     `tasks.json` 的 rawbackfill 超时 10800 → **16200s** 同步（b1 3600 + b2 1200 + b3 300 + b4 10320 = 15420）。
#   判据 = `--self-test` ㉕f（argv 里必须在场且值一致、超时必须含等锁预算）+ ㉗a~㉗e（记账口径）。
# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-11-12（老板拍板 B：**只做"门禁让路"，不许绕质检阻断**）：等锁预算 420 → 1800 → **4800s**。
#   现场（`机械_rawbackfill_20261112-033003.json`）：b4 03:30 起跑时 02:10 那轮全量门禁
#   **已持锁 61 分钟**（PID 16016）⇒ 等满 420s 仍拿不到 ⇒ `skipped_locked`、整晚 0 域。
#   4800s 的依据（老板同日实测）：今天 4 轮全量门禁墙钟 4155.2~4552.5s（旧 p95 2733.3 已过时）
#   ⇒ 要等到"别人正在跑的那一轮全量"结束，等待预算必须覆盖**一整轮**（60 分钟不够）。
#   口径没变：**等锁期间不持锁、不跑任何域**；等不到仍 rc=4 + `skipped_locked`（不静默降级）。
#   配套（同一批）：b4 argv 加 `--reuse-today`（今天已跑过 ⇒ 只重跑数据水位域，13s）；
#   代价：`rawbackfill` 最坏墙钟 +4800s ⇒ `RAW_BACKFILL_CEILING_S` / `MAIN_CHAIN_WAIT_S` 公式自动上抬；
#   `tasks.json` 的 rawbackfill 超时同步改为 **16200s**（b1 3600 + b2 1200 + b3 300 + b4 10320 = 15420，留 780s）。
#   判据 = `--self-test` ㉕f/㉕f'（改回 420/1800 或把上限写死回头即红）。
GATE_LOCK_WAIT_S = 4800      # = `门禁.py::LOCK_WAIT_MAX_S`（60+120+240+480+900 退避，上限 4800 = 80min）


# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-11-12（**DEF-20261112-09 §5-A**，老板/Lead 定）：**尾段预算预留 600s**
#
# 现场（09 单 §1，`机械_cryptobatch_20261111-081503.json`）：
#   · 插件 `crypto-batch` 的 `timeoutSec=9000` 是**硬杀**（`runs.jsonl` 记 `timedOut=true`）；
#   · 11-11 那轮 b6 吃到 1200.1s 后 `rc=124`，**b7/b8/b9 一个都没跑**（`elapsed=8176s` 已贴 9000）；
#   · 六天实测里 11-12 直接被杀（`durationMs=9000086`）⇒ 尾段永远没机会。
#
# 口径（**不改 tasks.json 的 9000**，09 单 §6-4 明写"不接受靠加大超时结案"）：
#   · `b7`（事实层自愈，实测 12~28s）、`b8`（加密质检，290~492s）、`b9`（lake 维护，3~6s）
#     是**尾段**，固定预留 `CRYPTO_TAIL_RESERVE_S = 600`（按实测上界留的余量，别手改小）；
#   · 尾段之前的步（尤其 b6）超时 = `min(自身预算, 距任务 deadline 的余量 − 600)`；
#   · 收窄后仍 `rc=124` ⇒ 台账记 `state=skipped(budget：尾段预留 600s)` + `pending=true`
#     ⇒ 整轮 verdict **PARTIAL**（rc=4，不是 PASS、也不是"坏了"）；
#   · 余量 ≤0 ⇒ **不启动该步**，同样记 `skipped(budget)`，让尾段照跑。
#   ⚠️ 这不是"跳过失败"：b6 的自愈工作**没做**，只是不让它把 b7/b8/b9 一起吃掉；
#     判据仍是"台账里三条都有 state"（09 §6-②）。
#   判据 = `--self-test` ㉘a~㉘d（收窄算术 / 尾段不碰 / 零余量 / 仿真记账）。
CRYPTO_TAIL_RESERVE_S = 600.0
TAIL_RESERVE: dict[str, tuple[tuple[str, ...], float]] = {
    # 🔴 2026-12-20（DEF-20261203-06 拆任务）：b7/b8/b9 的尾段随事实链搬到 cryptofact
    "cryptofact": (("b7", "b8", "b9"), CRYPTO_TAIL_RESERVE_S),
}
PHASE_TASK_ID: dict[str, str] = {
    "cryptobatch": "crypto-batch",
    "cryptofact": "crypto-fact",
    "cryptoarchive": "crypto-archive-1400",
}

# 本进程启动时刻 —— 插件 `timeoutSec` 从 spawn 起算，尾段预算也要按同一根时间轴算
# （只用 `t_all`（拿到锁之后）会把等锁时间漏掉）。
_ME_T0 = time.time()


# ══════════════════════════════════════════════════════════════════════════════
# 🔴 2026-11-05（**DEF-20261103-18**）：**锁等待预算按相位分级**（原为全局常量 2400s 一刀切）
#
# 现场（原样台账，`工作区\缺陷单\20261103-18\`）：
#   · 2026-11-03 17:00 的 `ingest`（当天**唯一一次** A 股主链）排队 2415.1s 后 `SKIP(busy)`、
#     `steps=[]` ⇒ 当日分钟/复权/指数/ETF/公告/财务**一步没跑**；同日 `pools` 同签名（2413.2s）。
#   · 阻塞方 = 手工起的一轮 `rawbackfill`（持 `global` 键，实测 4428.2s，到 18:02 才放锁）。
#   · 按现场算：ingest 17:00 开始等，rawbackfill 到 18:01:50 才放 ⇒ **实际需要等 3708s**，
#     旧预算 2400s **差 1308s** ⇒ 结构上必然饿死（不是偶发）。
#   · ⇒ 锁机制**没坏**（互斥、FIFO 排队都对），坏的是**参数**：等待预算**小于**相邻长跑相位的
#     实际耗时。
#   · ⚠️ 口径澄清（原缺陷单标题写"让路预算 2400 未分级"，实测是两本账混了）：
#     台账原文「已等 2391s/2400s」花的是**等待预算**（`--wait-writers`）；
#     **让路预算**是另一本（`--yield-max`，缺省 600s，只在被**更高优先级**写方挡住时花）。
#     本段只分级"等待预算"；让路预算口径不动（600s，老板定的"建议 ≤10 分钟/轮"）。
#
# 实测依据（`_state\日更\机械_*.json`，2026-10-14~11-04；rawbackfill n=21 轮）：
#   · `rawbackfill` 墙钟 **p50 = 3402.0s / max = 4517.1s**（11-04 03:30 那轮）；
#     它是**唯一**持 `global` 键的相位 ⇒ 结构上能挡住任何 phase；
#   · 历史上**真被饿死**的相位（全部是"当天只有一次机会"的）：
#     `ingest` 2415.1s（11-03）· `pools` 2413.2s（11-03）· `derive` 2416.1s（10-28）·
#     `cryptonight` 2402.3 / 2412.8s（10-21 / 10-22）。
#   · 那个 4517.1s 是**下界**：该轮 b4 被 2400s 杀掉。b4 预算改 3300s 后，按实测 p95 2733.3s
#     算 ⇒ 阻塞方上限 = 4517.1 + (2733.3 − 2400) = **4850.4s**（`RAW_BACKFILL_CEILING_S`）。
#     🆕 2026-11-08：b4 再加 `--wait-lock 420`（等门禁单例锁）⇒ b4 步超时 3720s
#     🆕 2026-11-12：等锁上限抬到 4800s、跑域预算抬到 5520s ⇒ b4 步超时 10320s
#     ⇒ 阻塞上限重算 = 4517.1 + (10320 − 2400) = **12437.1s** ⇒ 主链等待预算 **14940s**。
#     （旧值链：4850.4 → 5837.1 → 7217.1；每次抬预算都按同一公式重算，不手填。）
#
# 分级（判据 = `--self-test` ㉖；把任何一条改回 2400 即红）：
#   · **主链**（ashare 键的 4 个 phase：`main`/`ingest`/`derive`/`pools`）⇒ `MAIN_CHAIN_WAIT_S`
#     = ceil(12437.1 × 1.2 / 60) × 60 = **14940s**：> 改后阻塞上限 × 1.2，也 > 缺陷单要求的
#     "≥3000s 长跑相位"。代价 = 最坏多等 209 分钟（17:00 起 ⇒ 20:29 开跑，当晚仍收尾：
#     ingest 实测一轮 2531.9s ⇒ 约 21:10 完）；收益 = 不再出现"当天数据全缺且**没有第二次机会**"。
#   · `crypto`（每小时一轮，错过只晚一小时）⇒ `CRYPTO_LOCK_WAIT_S`（240s，2026-10-27 已定）。
#   · **`cryptobatch` ⇒ `CRYPTO_BATCH_WAIT_S`（2,300s，2026-11-12 老板拍 A）**：08:30 起跑，
#     步超时 **19,200s**（2026-11-16 拆 b5 后 18,120 + 2026-11-18 加 b0b 的 300 + b0c 180 + b0d 600）+ 2,300 = **21,500s** ≤ 6h 窗口 21,600s；rawbackfill 最坏 08:26 收工 ⇒ 不重叠。
#     **必须显式登记**（⑬f 缺登记即红）：未登记就落 2,400s 缺省，最坏 21,620s 会**溢出** 6h 窗口 20s。
#   · 其余（`rawbackfill`/`futures`/`research`/`cryptonight`）⇒ 保持 2400s：
#     它们**没有**实测饿死记录；且 `cryptonight` 的执行窗口已被 ⑬h 的"步超时之和"占满
#     （窗口 11400s − 步超时 8560s = 只剩 2840s 给等待）⇒ 给它加等待预算**必须先减步超时**，
#     属另一单（见修复报告"残余风险"）。
# ══════════════════════════════════════════════════════════════════════════════
RAW_BACKFILL_WALL_MAX_S = 4517.1     # 实测最大墙钟（`机械_rawbackfill_20261104-033002.json`）
RAW_BACKFILL_WALL_P50_S = 3402.0     # 实测中位墙钟（n=21）
#: 改后阻塞上限 = 实测最大 + b4 预算带来的实际增量（**2026-11-08 起 = 新 b4 预算 − 旧 2400**）
#:   新 b4 预算 = `GATE_BUDGET_S`(5520) + `GATE_LOCK_WAIT_S`(4800) = 10320 ⇒ 上限
#:   = 4517.1 + (10320 − 2400) = **12437.1s**（旧值 4850.4 / 5837.1 / 7217.1）。
#:   ⚠️ 用 `GATE_BUDGET_S`（按 p95×1.2 向上取整）而不是裸 p95 4552.5 —— 更保守一点不吃亏：
#:      它才是 b4 真能跑到的墙钟；用裸 p95 会系统性低估阻塞方（见本段 §"不许按每域 p50 之和定"）。
RAW_BACKFILL_CEILING_S = round(
    RAW_BACKFILL_WALL_MAX_S + (GATE_BUDGET_S + GATE_LOCK_WAIT_S - GATE_OLD_BUDGET_S), 1)
MAIN_CHAIN_WAIT_S = int(RAW_BACKFILL_CEILING_S * 1.2 + 59.99) // 60 * 60         # = 14940
PHASE_WAIT_S = {
    "main": MAIN_CHAIN_WAIT_S,       # 手工两族全跑（补链/排障/演练）
    "ingest": MAIN_CHAIN_WAIT_S,     # 17:00 盘后拉取族 —— 当天唯一一次
    "derive": MAIN_CHAIN_WAIT_S,     # 01:30 派生族
    "pools": MAIN_CHAIN_WAIT_S,      # 09:00 池库体检/月刷 —— 实测被饿死过（2413.2s）
    "crypto": CRYPTO_LOCK_WAIT_S,    # 每小时一轮，错过只晚一小时
    "cryptobatch": CRYPTO_BATCH_WAIT_S,  # 08:30 每日主跑；2,300s 装进 6h 窗口（⑬f 真读本值）
}


def phase_wait_budget(phase: str, explicit: "int | None" = None) -> int:
    """本 phase 的**锁等待预算**（秒）。

    `explicit` 非 None ⇒ 用户显式给了 `--wait-writers`，**一律尊重**（显式值不参与分级）；
    None ⇒ 查 `PHASE_WAIT_S`（未登记的 phase 落回 `DEFAULT_WAIT_S`）。
    纯函数（无 IO、无时钟）⇒ `--self-test` ㉖ 直接钉死，改回一刀切 2400 即红。
    """
    if explicit is not None:
        return max(0, int(explicit))
    return int(PHASE_WAIT_S.get(phase, DEFAULT_WAIT_S))


# ══════════════════════════════════════════════════════════════════════════════
# **phase 暂停硬闸**（2026-10-28，加密业务层重建 P-1；正本
# `工作区/加密业务层重建_20261028/方案_20261028.md` §5 P-1 + §6 技术债 1/2）
#
# 为什么要它（不是"再写个开关"）：老板 2026-10-28 下令**冻结加密写锁日更**（旧库
# `ducklake_crypto` 在 v2 建成前全程只读），而冻结当时唯一的载体是 **DSH 卡提示词里的
# 一段话**（软闸）—— 提示词管不住：
#   · Windows 计划任务**不读提示词**（23:00 的 `--phase cryptonight` 照常触发）；
#   · 任何人手工敲一条 `--phase cryptonight` 也照常写库。
# 软闸失效的代价是**写进正在被重建/导出的旧库**（数据污染，且与冷备基线对不上），
# 所以闸必须落在**唯一入口**上（本编排器），且**任何一轮触发都固定返回 rc=0 SKIP(paused)**。
#
# 语义（四条，都由 `read_phase_pause()` 一处判定，人读/机器/体检同源）：
#   ① 文件 `_state\日更\暂停_<phase>.json` 存在且 `until` 未到 ⇒ **暂停**：
#      phase 立刻返回 `SKIP(paused)`、**rc=0**、打印原因/批准人/到期日/还剩几天，并落台账
#      `机械_<phase>_<stamp>_paused.json`（`--status` 里看得见，不是静默返回）。
#   ② `until` 到期 ⇒ **自动失效**（视为未暂停），并打印"已过期"提示 —— 技术债 1 说的
#      "暂停开关忘关 = 永久静默停写"就是靠这条挡住的。
#   ③ 到期前 ≤ `PAUSE_WARN_DAYS`（3）天 ⇒ **每轮都告警**（人读 + 台账 `expiring_soon`）。
#   ④ **fail-closed 的两处**：文件存在但 JSON 坏 / `until` 缺失或不可解析 / `reason` 或
#      `approved_by` 缺失 ⇒ **仍然算暂停**（宁停不写），但每轮把问题打出来、体检判红。
#      理由：读不懂的冻结令**不能**被当成"没冻结"—— 那会让写链在我们不知情时恢复。
#      ⚠️ 过期**不**走 fail-closed：过期是老板批准的自动失效（②）。
# ⚠️ **故意不提供 `--ignore-pause`**：暂停是安全边界，绕过它的正确做法是**删文件**
#   （可见、可审计、一行命令），不是给被约束者再加一个"这次不算"的开关。
# ══════════════════════════════════════════════════════════════════════════════
PAUSE_PREFIX = "暂停_"
PAUSE_WARN_DAYS = 3            # 到期前告警窗口（天）
PAUSE_REQUIRED = ("reason", "approved_by", "until")


def pause_path(phase: str, state_dir: Path | None = None) -> Path:
    """`_state\\日更\\暂停_<phase>.json`（`ADATA_MECH_STATE` 换目录时跟着走，自检用）。"""
    return Path(state_dir or STATE) / f"{PAUSE_PREFIX}{phase}.json"


def _parse_until(s: str) -> datetime | None:
    """`until` → 本地 naive datetime；**纯日期按当日 23:59:59**（写 `2026-11-30` 的人意思是
    "到 11-30 为止"，不是"11-30 零点就解冻"）。解析不出来 ⇒ None（由调用方 fail-closed）。"""
    t = (s or "").strip()
    if not t:
        return None
    t = t.replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    if d.tzinfo is not None:                       # 带时区的按本地时区折算（台账可写 UTC）
        d = d.astimezone().replace(tzinfo=None)
    if len(t) <= 10:                               # 纯日期 ⇒ 当日末刻
        d = d.replace(hour=23, minute=59, second=59)
    return d


def read_phase_pause(phase: str, now: datetime | None = None,
                     state_dir: Path | None = None) -> dict:
    """读一个 phase 的暂停开关（**纯读取、无副作用**；自检/体检/编排器同源）。

    返回 `{phase, path, paused, kind, reason, approved_by, until, days_left, hours_left,
    expiring_soon, problems}`；`kind ∈ absent|active|expired|invalid`。
    `paused=True` 的两种 kind：`active`（正常暂停）/ `invalid`（fail-closed：读不懂也停）。
    """
    p = pause_path(phase, state_dir)
    n = now or datetime.now()
    out = {"phase": phase, "path": str(p), "paused": False, "kind": "absent",
           "reason": "", "approved_by": "", "until": "", "days_left": None,
           "hours_left": None, "expiring_soon": False, "problems": [],
           "expected_red": [], "ticket": "", "note": ""}
    if not p.exists():
        return out
    problems: list[str] = []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("顶层不是对象")
    except Exception as e:                                     # noqa: BLE001
        out.update(paused=True, kind="invalid",
                   problems=[f"文件无法解析（{type(e).__name__}: {e}）⇒ fail-closed：视为**仍在暂停**"])
        return out
    for k in PAUSE_REQUIRED:
        if not str(doc.get(k) or "").strip():
            problems.append(f"缺字段 `{k}`")
    out["reason"] = str(doc.get("reason") or "").strip()
    out["approved_by"] = str(doc.get("approved_by") or "").strip()
    out["until"] = str(doc.get("until") or "").strip()
    out["expected_red"] = list(doc.get("expected_red") or [])
    out["ticket"] = str(doc.get("ticket") or "").strip()
    out["note"] = str(doc.get("note") or "").strip()
    dl = _parse_until(out["until"])
    if dl is None:
        out.update(paused=True, kind="invalid",
                   problems=problems + [f"`until` = {out['until']!r} 不可解析 ⇒ "
                                        "**无法自动到期**（fail-closed：视为仍在暂停）"])
        return out
    secs = (dl - n).total_seconds()
    out["hours_left"] = round(secs / 3600.0, 1)
    out["days_left"] = int((dl - n).days) + (1 if secs > 0 and (dl - n).seconds else 0)
    if secs <= 0:
        # 到期 ⇒ **自动失效**（技术债 1 的核心）。文件留着不是罪，但每轮要说清"它已失效"。
        out.update(paused=False, kind="expired",
                   problems=problems + [f"暂停已于 {out['until']} 到期 ⇒ 视为**未暂停**；"
                                        "重建做完请删掉该文件（体检会把它报出来）"])
        return out
    out.update(paused=True, kind="active",
               expiring_soon=secs <= PAUSE_WARN_DAYS * 86400, problems=problems)
    return out


def scan_phase_pauses(now: datetime | None = None, state_dir: Path | None = None) -> list[dict]:
    """扫 `state_dir` 下**所有** `暂停_<phase>.json`（含已过期/非法），按 phase 排序。"""
    d = Path(state_dir or STATE)
    if not d.exists():
        return []
    rows = []
    for p in sorted(d.glob(f"{PAUSE_PREFIX}*.json")):
        ph = p.stem[len(PAUSE_PREFIX):]
        if ph:
            rows.append(read_phase_pause(ph, now=now, state_dir=d))
    return rows


def pause_banner(info: dict) -> list[str]:
    """人读视图的暂停提示行（编排器与 `--pause-status` 共用一份，避免两套措辞）。"""
    lines = []
    if not info.get("paused"):
        return lines
    tag = "⏸ 暂停" if info["kind"] == "active" else "⛔ 暂停（配置非法，fail-closed）"
    lines.append(f"{tag}：phase `{info['phase']}` **本轮不跑**（硬闸，rc=0 / SKIP(paused)）")
    lines.append(f"   原因：{info.get('reason') or '（未写）'}")
    lines.append(f"   批准：{info.get('approved_by') or '（未写）'}")
    left = ""
    if info.get("days_left") is not None:
        left = f"（还剩 {info['days_left']} 天 / {info['hours_left']}h）"
    lines.append(f"   到期：{info.get('until') or '（未写）'}{left}")
    if info.get("ticket"):
        lines.append(f"   跟踪：{info['ticket']}")
    if info.get("note"):
        lines.append(f"   说明：{info['note']}")
    if info.get("expected_red"):
        lines.append("   冻结期预期红项（**不是新缺陷**）：" + "、".join(info["expected_red"]))
    if info.get("expiring_soon"):
        lines.append(f"   ⚠️ **{PAUSE_WARN_DAYS} 天内到期** —— 重建未完成就延长 `until`，"
                     "已完成就删掉暂停文件（到期会自动解冻 = 写链恢复）")
    for pr in info.get("problems") or []:
        lines.append(f"   ⚠️ {pr}")
    lines.append(f"   载体：{info.get('path')}")
    return lines


def write_pause_record(phase: str, info: dict, day: str = "", today: str = "",
                       pending: list | None = None) -> Path:
    """暂停轮**如实留痕**（`机械_<phase>_<stamp>_paused.json`）。

    为什么不是"直接 return 0 什么都不写"：`--status`/复盘/门禁都靠台账看"这一轮到底跑了没"，
    不落台账就等于**静默停摆**（本仓最恨的那类失效）。verdict 用 `SKIP(paused)`，
    `--status` 会原样显示（与 `SKIP(busy)` 同族，但**rc=0** —— 暂停是**预期状态**，不是故障）。
    """
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    p = STATE / f"机械_{phase}_{stamp}_paused.json"
    doc = {"schema": 2, "verdict": "SKIP(paused)", "started": datetime.now().isoformat(),
           "day": day, "today": today, "phase": phase, "steps": [], "elapsed_s": 0.0,
           "failed": [], "why": f"phase 暂停（{info.get('kind')}）：{info.get('reason')}",
           "give_up": {"kind": "paused", "reason": info.get("reason") or "",
                       "paused_kind": info.get("kind"), "until": info.get("until"),
                       "approved_by": info.get("approved_by"),
                       "days_left": info.get("days_left"),
                       "ticket": info.get("ticket")},
           "pause": {k: info.get(k) for k in
                     ("kind", "reason", "approved_by", "until", "days_left",
                      "expiring_soon", "problems", "expected_red", "path")},
           "skipped_pending": pending or []}
    _atomic_write_json(p, doc)
    return p


def crypto_round_plan(now: datetime | None = None) -> tuple[str, str, str]:
    """本轮 crypto 的 `(start, end, freqs_csv)` —— **一次解析、c1/c1b 共用**（纯函数，自检可注入 `now`）。

    `now` 用 UTC：crypto 的日频 date 就是 **UTC 日**（与 A 股 `Asia/Shanghai` 交易日正交），
    见 `加密域数据源与完整性.md` 的三条硬边界之一。
    """
    n = now or datetime.now(timezone.utc)
    end = n.date()
    start = end - timedelta(days=CRYPTO_WINDOW_DAYS - 1)
    freqs = CRYPTO_FREQ_ROTATION[n.hour % len(CRYPTO_FREQ_ROTATION)]
    return start.isoformat(), end.isoformat(), ",".join(freqs)


# ---------------------------------------------------------------- 加密夜间窗口（n0/n1 共用）
#
# 🔴 **2026-10-28（P4.3，lead 拍板）：n0（原始层→事实层）与 n1（事实层→业务层）必须调同一个
#    窗口函数**。判据 = 造一个「原始层有、事实层无」的日子：n0 补齐后 n1 **立刻**必须能入库。
#    ⇒ 窗口只有这一个真源；两条链各自实现 = 迟早分叉（DEF-20261026-04 的同型病）。
def crypto_night_days(*, now_utc=None, window_days: int = 2) -> list[str]:
    """加密夜间窗口 = **已收线的 UTC 日** `[今天-2, 今天-1]`（升序）。

    为什么不含「今天」：c1 每小时只落**当天(UTC)**的分片，且日界前写下的分片是
    `.meta.partial=true`，回放侧对 partial 是 **fail-closed**（见 n1 原有长注释与
    自检 ⑬c'）。⇒ 含今天必然每轮报「缺原始层」，把真失败埋进噪声。
    ⚠️ 本函数是 n0/n1 **唯一**的窗口来源；改窗口 = 只改这里。
    """
    today = (now_utc or datetime.now(timezone.utc)).date()
    end = today - timedelta(days=1)
    start = end - timedelta(days=window_days - 1)
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def crypto_batch_day(*, now_utc=None, lag_days: int = 1) -> str:
    """加密批处理日 = **刚刚收线的 UTC 日**（缺省 = UTC 今天-1）。

    老板 2026-10-31 令：废掉每小时滚动取数，改成「**一个集中的时间点，统一拉取这一天
    所有的数据**（原始层 → 事实层 → 业务层）」。⇒ 批处理只处理**一天**，且必须是
    **已收线**的 UTC 日（否则分片 `partial=true`，回放侧 fail-closed）。

    ⚠️ 时点约束：本 phase 由 DSH 插件任务在**北京 08:30**（= UTC 00:30；2026-11-12 前为 08:15）触发 ⇒
    `lag_days=1` 拿到的正是"昨天(UTC)"，那一刻它刚收线 30 分钟，分片已全部非 partial。
    若有人把任务挪到北京 08:00 之前 ⇒ 拿到的是**还没收线**的那天（判据 ⑬i 会红）。
    """
    today = (now_utc or datetime.now(timezone.utc)).date()
    return (today - timedelta(days=lag_days)).isoformat()


#: 批处理的「尝试账本」（防"失败后每小时重试一整天"把机器打满）
CRYPTO_BATCH_TRY = ROOT / "_state" / "日更" / "加密批处理_尝试.json"
#: 闸参数（**改这两个数 = 改行为**，改前先想清楚）
CRYPTO_BATCH_START_HM = (8, 15)      # 北京时点：UTC 日刚收线（08:00）后再等 15 分钟
CRYPTO_BATCH_MIN_SYMBOLS = 500       # 库里该日 kline/1h 标的数 ≥ 它 ⇒ 该日"已齐"（≠ b5 跑完了）
CRYPTO_BATCH_MAX_TRY = 6             # 同一天最多试 6 次（≈ 6 小时窗口），超了等下一天/人工
#: 🔴 2026-11-05（b5 积压盲区 DEF-20261105-01）：**b5 独立补跑通道**每天的次数上限。
#:   `2` = 11:15 / 15:15 两条带闸重试各一次（本仓现有的两条重试触发器，见 `日更编排.md`）。
#:   **不烧** `CRYPTO_BATCH_MAX_TRY`：那是"整日全档取数"的额度（一轮 ~70 分钟、6000s 级），
#:   而 b5 只补归档源（~35 分钟、2100s 级）；混用一本账会让"便宜的重试"把"贵的那一轮"挤掉。
CRYPTO_B5_MAX_TRY = 2
#: b5 积压**探测**的超时（`加密归档源.py --dry-run --json` 实测 2.3s，只读、不联网；给足余量）
CRYPTO_B5_PROBE_TIMEOUT = 300


def crypto_b5_backlog(data: dict) -> dict:
    """从 `加密归档源.py --dry-run --json` 的 envelope `data` 算出 b5 的**待办单元数**（纯函数）。

    单元口径（与 b5 的 `--limit` 同粒度：**一个单元 = 一个归档 zip**）：
      · `metrics`   —— `(符号, 日)`：dry-run 的 `plan_units`
      · `funding`   —— `(符号, 月)`：dry-run 的 `plan_units`
      · `mark_price` —— `(符号, 月)`：dry-run 的 `plan_units`（历史键 `plan_pairs`，同值）

    ⚠️ 三个 `plan_*` 由 `加密归档源.py` 的 dry-run 分支产出 —— 它算的就是 **b5 真跑时会做的事**
    （同一段规划代码，只是不下载不写库）⇒ 本函数不另立一套待办口径。
    ⚠️ **缺键 ⇒ 记 0**（不是 `None`/无穷大）：宁可漏开一次闸，也不许凭"读不懂"就无界重跑。
    """
    ds = (data or {}).get("datasets") or {}
    per = {}
    for name in ("metrics", "funding", "mark_price"):
        agg = ds.get(name) or {}
        v = agg.get("plan_units")
        if v is None:
            v = agg.get("plan_pairs")                        # 兼容旧 envelope
        per[name] = int(v or 0)
    return {"per": per, "total": sum(per.values())}


#: b5 探测的参数（**唯一一份**：`crypto_b5_probe` 跑它、`crypto_b5_probe_cmd()` 报它、告警里点名它）。
CRYPTO_B5_PROBE_ARGS = ("--datasets", "metrics,funding,mark_price", "--dry-run", "--json")


def crypto_b5_probe_cmd() -> str:
    """b5 探测命令的可读形态（与 `crypto_b5_probe` 的 argv **同源**，别手抄一份）。"""
    return " ".join([str(ROOT / "scripts" / "v2" / "落地" / "加密归档源.py"),
                     *CRYPTO_B5_PROBE_ARGS])


def crypto_b5_probe(*, timeout: int = CRYPTO_B5_PROBE_TIMEOUT) -> tuple[int | None, str]:
    """**实测** b5 还剩多少待办（只读：`加密归档源.py --dry-run --json` 不联网、不写库、不写原始层）。

    → `(待办单元数, 说明)`；`None` = **探测本身失败**（不静默当 0：调用方据此 fail-open 到跑 b5，
    而"无待办时跑 b5"是秒级空跑，代价远小于"积压静默长眠"）。
    """
    argv = [PY, str(ROOT / "scripts" / "v2" / "落地" / "加密归档源.py"), *CRYPTO_B5_PROBE_ARGS]
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    except Exception as e:                                       # noqa: BLE001
        return None, f"探测失败（{type(e).__name__}: {str(e)[:80]}）"
    line = ""
    for _ln in (cp.stdout or "").splitlines()[::-1]:
        if _ln.strip().startswith("{"):
            line = _ln.strip()
            break
    if not line:
        _err = ((cp.stderr or "").strip().splitlines() or [""])[-1]
        return None, f"探测失败（rc={cp.returncode}，stdout 无 envelope；stderr 末行={_err[:80]}）"
    try:
        env = json.loads(line)
    except Exception as e:                                       # noqa: BLE001
        return None, f"探测失败（envelope 解析：{type(e).__name__}: {str(e)[:60]}）"
    bl = crypto_b5_backlog(env.get("data") or {})
    return int(bl["total"]), ("待办 %d 个单元（%s）"
                              % (bl["total"], "｜".join(f"{k}={v}" for k, v in bl["per"].items())))


def crypto_kline_symbols(day: str) -> int:
    """该日库里 `kline/1h` 的标的数（闸②的唯一读数；抽成函数 ⇒ 自检可注入、不靠真库）。"""
    import duckdb
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    from lakedb import lake_attach                              # noqa: PLC0415
    con = duckdb.connect()
    try:
        lake_attach(con, "crypto", ro=True, use=True)
        return int(con.execute(
            "select count(distinct symbol) from kline "
            "where freq='1h' and cast(ts as date) = cast(? as date)", [day]).fetchone()[0])
    finally:
        con.close()


def _crypto_try_state() -> dict:
    """读「尝试账本」→ `{day, attempts, b5_attempts}`（缺键 = 0；坏文件 = 全 0，不抛）。"""
    try:
        st = json.loads(CRYPTO_BATCH_TRY.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        st = {}
    return {"day": str(st.get("day") or ""),
            "attempts": int(st.get("attempts") or 0),
            "b5_attempts": int(st.get("b5_attempts") or 0)}


def _crypto_try_bump(day: str, key: str, n: int, now) -> None:
    """记账一次尝试（`key` ∈ {`attempts`, `b5_attempts`}）。**只由 `commit=True` 触发**。"""
    st = _crypto_try_state()
    if st["day"] != day:
        st = {"day": day, "attempts": 0, "b5_attempts": 0}
    st[key] = n + 1
    st["at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        CRYPTO_BATCH_TRY.parent.mkdir(parents=True, exist_ok=True)
        CRYPTO_BATCH_TRY.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    except Exception:                                            # noqa: BLE001
        pass


def crypto_batch_gate(*, now=None, day: str | None = None, commit: bool = False,
                      probe_fn=None, kline_fn=None) -> tuple[str, str]:
    """**加密批处理闸**（2026-10-31 老板令）→ `(mode, why)`，`mode ∈ {"off","full","b5"}`。

    三道闸（全部通过才开）+ 一条**独立补跑通道**：
      ① **时间闸**：北京 ≥ 08:15 —— UTC 昨天刚收线（08:00）后再等 15 分钟，
         此时它的分片才全部非 `partial`（早于收线跑 = 拿到半截分片，回放侧 fail-closed）；
      ② **数据闸**：库里 `crypto_batch_day()` 那天的 `kline/1h` 标的数
         · < 500 ⇒ 缺 ⇒ **`full`**（十步全跑：取数→事实层→入库→归档→…→维护）；
         · ≥ 500 ⇒ 该日已齐 ⇒ 进 ④ 看 b5；
      ③ **次数闸**：同一天 `full` 已试 ≥ 6 次 ⇒ 关（防"失败后每小时重试一整天"打满机器）；
         同一天 `b5` 已补跑 ≥ `CRYPTO_B5_MAX_TRY` 次 ⇒ 关（防无界重刷）。
      ④ 🔴 **b5 积压闸**（2026-11-05 修盲区，DEF-20261105-01）：
         **"该日 kline 齐" ≠ "这一天的事做完了"** —— b5（归档源 metrics/funding/mark_price）
         有自己的预算/额度，跑不完就把剩余记 `deferred` 等下轮。而旧闸只看"该日 kline 齐不齐"
         ⇒ 实测 2026-11-04：b5 `metrics 2026-11-02 ok=193 deferred=107`，而 11:15 / 15:15
         两条重试都打「该日已齐 ⇒ 跳过」⇒ **107 个单元永远等不到重试**，直到它滑出 7 天默认窗
         变成"没人再看一眼"的暗账（metrics 归档永久可补，但没人会记得手动 `--start`）。
         ⇒ 现在**实测** b5 待办量（`crypto_b5_probe`）：> 0 ⇒ 开 **b5 补跑通道**：
           · 只跑 `b5 + b8`（**不重跑 b0 取数 / b1 事实层 / b4 入库** —— 那三件的成果已在库里，
             重跑一轮 70+ 分钟纯属白烧，而且会和当天的正常批处理抢写锁）；
           · **不烧** `attempts`（全量额度），用自己的 `b5_attempts`（上限 `CRYPTO_B5_MAX_TRY`）；
           · 探测失败 ⇒ **开 b5**（fail-open：无待办时 b5 是秒级空跑，而"关闸"会让积压静默长眠）。

    开机口径（**谁决定跑什么**，一句话）：库不齐 ⇒ `full`；库齐且有积压 ⇒ `b5`；其余 ⇒ `off`。
    ⚠️ 本函数是 `crypto` phase 的**唯一开关**；`cryptobatch` phase = 强制入口（不过闸）。
    ⚠️ `probe_fn` / `kline_fn` 只给自检注入用（产线留空 ⇒ 走真探测/真查库）。
    """
    _now = now or datetime.now()
    _day = day or crypto_batch_day()
    hh, mm = CRYPTO_BATCH_START_HM
    if (_now.hour, _now.minute) < (hh, mm):
        return "off", f"未到 {hh:02d}:{mm:02d}（现在 {_now:%H:%M}）"
    st = _crypto_try_state()
    turns = st["day"] == _day
    tries = st["attempts"] if turns else 0
    b5_tries = st["b5_attempts"] if turns else 0
    # ③ 次数闸（全量批处理）
    if tries >= CRYPTO_BATCH_MAX_TRY:
        return "off", f"{_day} 今天已试 {tries} 次（上限 {CRYPTO_BATCH_MAX_TRY}）⇒ 明天/人工"
    # ② 数据闸
    try:
        n = int((kline_fn or crypto_kline_symbols)(_day))
    except Exception as e:                                       # noqa: BLE001
        if commit:
            _crypto_try_bump(_day, "attempts", tries, _now)
        return "full", (f"{_day} 读库失败（{type(e).__name__}: {str(e)[:60]}）"
                        f"⇒ 照跑（fail-open 到执行）")
    if int(n) >= CRYPTO_BATCH_MIN_SYMBOLS:
        # ④ b5 积压闸 —— **该日 kline 齐了，再看 b5 的账**
        units, detail = (probe_fn or crypto_b5_probe)()
        if units is None and commit and probe_fn is None:
            # 🔴 2026-11-19（Lead 批）：**fail-open 照跑但必须留痕** —— 只打一行「探测失败」
            #    会把「脚本必崩」藏成「探测抖了一下」（当天 b5/b5b 全崩、没人报警）。
            #    留痕去向：台账 `alerts` + `告警.jsonl(kind=probe_failed)` + 体检 ㉜ WARN。
            probe_fail_alert(detail, phase="crypto", cmd=crypto_b5_probe_cmd())
        if units is not None and units <= 0:
            return "off", (f"{_day} 已齐（1h {n} 只 ≥ {CRYPTO_BATCH_MIN_SYMBOLS}）"
                           f"且 b5 无积压（{detail}）⇒ 跳过")
        if b5_tries >= CRYPTO_B5_MAX_TRY:
            return "off", (f"{_day} 已齐（1h {n} 只 ≥ {CRYPTO_BATCH_MIN_SYMBOLS}）但 b5 有积压"
                           f"（{detail}），今日补跑已用满 {b5_tries}/{CRYPTO_B5_MAX_TRY} 次"
                           f"⇒ 明天/人工（明天 08:30 全量批处理会接着补）")
        if commit:
            _crypto_try_bump(_day, "b5_attempts", b5_tries, _now)
        _tail = ("探测失败 ⇒ 按 fail-open 照跑" if units is None else "库齐但归档源未做完")
        return "b5", (f"{_day} 已齐（1h {n} 只 ≥ {CRYPTO_BATCH_MIN_SYMBOLS}）但 b5 有积压"
                      f"（{detail}；{_tail}）⇒ 开 b5 补跑通道"
                      f"{'（第 %d 次）' % (b5_tries + 1) if commit else '（仅探测，未记账）'}")
    # 库不齐 ⇒ 跑整轮批处理 ⇒ 记一次 attempts（失败则下个小时再来，最多 6 次）
    # 🔴 2026-11-02（DEF-20261102-05）：**只有真正要执行该 phase 时才记账**（`commit=True`）。
    #    旧行为：建步骤/自检也会走这里 ⇒ 一次 `--self-test` 把当天 6 次额度烧光，
    #    真跑全被"已试 6 次"挡在门外（实测 2026-11-02 08:25：attempts=6 而当天零次批处理）。
    if commit:
        _crypto_try_bump(_day, "attempts", tries, _now)
    return "full", (f"{_day} 缺（1h {n} 只 < {CRYPTO_BATCH_MIN_SYMBOLS}）⇒ "
                    f"{'跑批处理（第 %d 次）' % (tries + 1) if commit else '可跑（仅探测，未记账）'}")


def _crypto_fact_dir(dataset: str, freq: str | None) -> Path:
    """事实层单元目录（**与 `加密事实层.py` 的目录契约同源**，不另写一套）。"""
    import sys as _sys
    _sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    from 路径 import FACT_ROOT as _FR          # noqa: PLC0415 —— 路径单一来源
    d = Path(_FR) / "crypto" / dataset
    return d / freq if freq else d


def _crypto_steps_all() -> list:
    """加密的**整表**（11 步）：`cryptobatch`（08:30 主链）与 `cryptoarchive`（14:00 补跑）各自切片。

    2026-10-31 老板令：废掉每小时滚动取数，改成「一个集中的时间点统一拉取这一天所有数据，
    先落原始层，再更新事实层和业务层」。⇒ 顺序 = 「七步入库顺序」的机械版：
      b0 取数落原始层 → **b0b 注册表刷新** → b1 事实层 → b2 期望清单 → b3 day_source → b4 入库
      → b5 归档源 → b5b 归档源（funding/mark_price）→ b6 覆盖自愈 → b7 事实层自愈 → b8 质检
      → b9 维护（**11 步**；b0b 2026-11-18 加，DEF-20261117-01；b5b 2026-11-16 加）

    🔴 2026-11-19（老板拍板 A）：本函数是**整表**，`b5/b5b/b6` 已拆到独立相位 `cryptoarchive`
    （14:00 独立任务）—— `cryptobatch` 用 `_crypto_batch_steps()` **切片**（只减不加），
    `cryptoarchive` 用 `_crypto_archive_steps()`。
    为什么拆（实测账，2026-11-19）：整轮 p95 8,933.3s / 任务 `timeoutSec=9000` = **99.3%**；
    b0 一门 p95 6,436.3s（63%）、b0+b1 = 74% ⇒ 到 b5 时只剩 **201.57s**（台账
    `budget_orig_s=1900 → budget_s=201.57 capped=true`），b5b/b6 直接 0s ⇒ 结构性装不下。

    **缺一步就卡**（2026-10-31 实测两次）：
      · 漏 b3 ⇒ `--load-day` 直接 `B1 质量标记缺失（day_source 对不上）`；
      · 漏 b2 ⇒ b3 用的还是旧期望清单 ⇒ 新日**根本不进台账**（10-30 第一次入库就是这么失败的）。
    ⚠️ 两份入口**必须同一份**（自检 ⑬b 钉住）：闸入口与强制入口的步骤集合不许漂移。
    """
    P = lambda *a: [PY, str(ROOT / "scripts" / "v2" / Path(*a))]           # noqa: E731
    Q = lambda n: [PY, str(ROOT / "scripts" / "v2" / "质检" / n)]          # noqa: E731
    _bd = crypto_batch_day()
    _ALLF = "1m,5m,15m,30m,1h,4h,8h,1d"
    return [
        # 🔴 2026-11-07（IMP-20261107-02）：b0 的**预算按近期实测 p95 重定**（旧值 `--budget 5400` /
        #    步超时 6300）。依据（**全量 522 只 × 8 档的整日批次**，7 个连续实测，来自 `logs/*` 的
        #    `[raw-only] 完成：rows=1,059,8xx` 收尾行）：
        #      11-01 4,029.9s｜11-02 4,875.7s｜11-03 4,042.7s｜11-04 3,850.7s
        #      11-05 4,214.8s｜11-06 6,061.9s｜11-07 5,727.4s
        #    ⇒ p95（nearest-rank, n=7）= **6,061.9s**（= 样本最大；p50 = 4,214.8s）。
        #    旧预算 5,400 只比 p50 高 28%，**低于 p95 12%** ⇒ 结构上"差不多每 10 天就有 1 天要吃到
        #    `budget_exhausted`"；2026-11-07 实测已吃到 5,727.8s / 6,300s = **91%**（机械自己告警）。
        #    新值 = `ceil(p95 × 1.2 / 60) × 60` = **7,320s**（口径与"锁等待预算"同一套推导，不拍脑袋）。
        #    步超时 = 预算 + 900s 松弛 = **8,220s**（保留旧实现"硬超时永远晚于子进程自停"的关系，
        #    这样"跑不完"一定以 child 的 `budget_exhausted` + `未跑(预算) N` 形态出现 ——
        #    可幂等重跑、能被 `classify_pending` 认出来，而**不是**被硬超时砍成 rc=124）。
        ("b0", f"加密取数（整日全档 → 原始层 · {_bd}）",
         P("落地", "加密日更.py") + ["--raw-only", "--symbols", "all", "--freqs", _ALLF,
                                    "--start", _bd, "--end", _bd, "--budget", "7320"],
         [], True, 8220),
        # 🔴 2026-11-18（**DEF-20261117-01 + DEF-20261118-03**，dev-daily-chain）：b0 之后补
        #    **注册表刷新步**。病灶：b0 恒 `--raw-only`（= 原始层不碰 duckdb 的不变量），而十步里
        #    **没有任何一步**把 exchangeInfo 物化进 `symbol_meta` 并记账 ⇒ 实测 2026-11-17：
        #    表 `updated_at` 冻结在 **11-11**（人工重刷一次才推到 11-16、C19c 立刻 PASS）、
        #    `import_log` 的 `dataset='symbol_meta'` 全库只有 4 ok + 4 partial、11-17/11-18 各 0 行。
        #    C19c 用 `symbol_meta.updated_at` 判水位（`加密质检.py:1244`，阈值 3 天）⇒ 停更第 4 天
        #    起必 WARN，且新上架标的进不了轮转、下架/交割状态不可见。
        #    ⇒ **独立一步**（不把 b0 改成写库：那会破 --raw-only 契约，且 b0 是 7,300+ 请求的长循环，
        #      混入写库后失败面变大）。
        #    · argv = 正规入口：`--datasets symbol_meta --symbols all` ⇒ 1 次 exchangeInfo、
        #      upsert ~522 行、**同事务写明细 + unit 两行账本**（`加密日更.py::mark_symbol_meta`
        #      写后读回核对、fail-closed）；实测 7.0s（2026-11-17 03:14 人工重刷读数）。
        #    · deps = **`~b0`（软依赖）**：刷新走自己的 exchangeInfo 请求，**不读** b0 落的快照
        #      ⇒ b0 因预算耗尽 rc=1 时，注册表也不该再等一天（软依赖 = 只要求 b0 执行过，rc 不论）。
        #    · `critical=False`：刷新失败只让 C19c 继续 WARN（可观测），不阻断 b1..b9。
        #    · 步超时 **300s**（实测 7s 的 40 倍余量）；墙钟 18,120 → **18,420s**（再加 b0c/b0d 各 180
        #      见 DEF-20261110-87 ⇒ 18,780s；2026-11-19 b0d 180→600 ⇒ **19,200s**）+ 锁等待 2,300 = **21,500s ≤ 21,600s**
        #      （⑬/⑬f 现读步表求和，留 520s 余量）。
        #    · 判据 = 自检 ⑬i'（在册 + 依赖 b0 + b0 仍 --raw-only + `--datasets symbol_meta`）。
        ("b0b", "加密注册表刷新（exchangeInfo → symbol_meta · 写库）",
         P("落地", "加密日更.py") + ["--datasets", "symbol_meta", "--symbols", "all"],
         ["~b0"], False, 300),
        # 🔴 2026-11-18（**DEF-20261110-87**，dev-daily-chain）：加密**真值元数据**的自动重生成。
        #    病灶：三个生成器原先**零调度载体** —— `rg -n "加密杠杆与下单规则|加密维持保证金档位"
        #    apps\dsh_data_daily\tasks.json scripts\v2\日更机械.py` = **0 命中**，而
        #    `apps/strategy/pipeline.py:1743-1747` **每次加密回测都自动吃**真值
        #    （`--maint-tiers` 指向 mmr_tiers_binance.json）⇒ 产物过期 = 回测在算错的维持保证金/
        #    下单过滤器上跑，且**没有任何判据会红**（探针 `加密元数据新鲜度.py` 只在 90/180 天才 WARN/FAIL，
        #    且它自己原先也没载体 —— 现挂 tasks.json 周任务 `crypto-meta-fresh` 04:10 周日）。
        #    ⇒ 两个**独立小步**（可在 `--dry-run` 看见；**不**把重活塞进 `--self-test`）：
        #    · `b0c` = `加密杠杆与下单规则.py --refresh`：数据源是 **2 个聚合端点**
        #      （bapi/futures/.../common/brackets + exchangeInfo），一次拿全市场杠杆档位 + 下单过滤器，
        #      写 `报告\元数据\crypto\{leverage_brackets,symbol_filters}.json`；缓存
        #      `_state\leverage_rules` **无 TTL**（`_fetch_json` 只看 `p.exists() and not refresh`）
        #      ⇒ 必须带 `--refresh`，否则永远吃第一次的缓存。
        #    · `b0d` = `加密维持保证金档位.py`：内部 `Cache` 有 **30 天 TTL**
        #      （`--max-age-days` 默认 30.0、`usable = age <= max_age and not refresh`）⇒ 不带
        #      `--refresh`：大多数日子缓存命中（秒级），满 30 天才真去拉 ⇒ 这正是"自动保鲜"该有的样子，
        #      也避免每天打 OKX/Binance 的档位端点。取数失败**默认不写盘**且 rc=1（旧产物保留、不静默清空）。
        #    · deps = `~b0`（软依赖：两者都是独立 HTTP 取数，不读 b0 的快照）；`critical=False`
        #      （元数据刷新失败只让回测继续吃旧真值 + 探针年龄继续涨，不阻断 b1..b9 的数据链）。
        #    · 步超时：`b0c` **180s**（2 个聚合端点，实测 8.3s）；`b0d` **600s**（2026-11-19 实测
        #      首轮 200 只 × ~1.5s = 300.3s 撞 180s 被砍 ⇒ 首轮一次性成本给足；TTL 内二次跑实测
        #      **2.1s**，且脚本自带判据 `cache_hit_too_slow()`：命中缓存仍 >30s ⇒ rc=1 判红）。
        #      步超时和 18,420 → **19,200s** + 锁等待 2,300 = **21,500s ≤ 21,600s**（只剩 100s；
        #      ⚠️ 真正的余量必须靠 b5/b6 拆相位拿回来，方案见 DEF-20261111-20/-20261112-11，
        #      未经 Lead 批准**不许**再往这张表加步或加超时）。
        #    · 判据 = 自检 ⑬v/⑬v-2/⑬v-3（两脚本在册 + `--refresh` 语义 + 探针在 tasks.json 有载体）。
        #    · ⚠️ **入仓不自动**：仓内快照 `scripts\v2\元数据\crypto\*.json` 是 **git 跟踪文件**，
        #      自动改写会每天弄脏工作树 ⇒ 本步只刷新 `报告\元数据\crypto\`（管线实际吃的那份），
        #      要入仓由人 `git add`（`加密元数据新鲜度.py` 会同时报两层的年龄，别当它是自动同步）。
        ("b0c", "加密杠杆档位 + 下单过滤器（2 个 bapi 聚合端点 → 真值元数据）",
         P("落地", "加密杠杆与下单规则.py") + ["--refresh", "--allow-shrink"],
         ["~b0"], False, 180),
        ("b0d", "加密维持保证金档位（OKX/Binance 档位 · 30 天 TTL 自动保鲜）",
         P("落地", "加密维持保证金档位.py"),
         ["~b0"], False, 600),
        # 🔴 DEF-20261120-09：b1 开头顺手探一次「metrics 待补」台账（`_state\日更\metrics_待补.json`）。
        #    源侧 404 的天已由 `加密事实层.py` 记成 pending（不计关键失败）；这里给它一次自动补齐机会：
        #    归档一旦发布（200）就当场拉原始层 + 物化事实层。**失败只留痕、不改 b1 的 rc**
        #    （否则"源侧抖动"又把 b1 打成红的，等于没修），预算给 240s 留足本步自己的 1,560s。
        ("b1", "加密事实层（原始层 → parquet · 强制重做该日 · 顺带补 metrics 待补日）",
         P("落地", "加密事实层.py") + ["--from-raw", "--date", _bd,
                                       "--pending-catchup", "--pending-max", "1",
                                       "--pending-budget", "240"],
         ["b0"], True, 1800),
        ("b2", "事实层期望清单（--plan --refresh-inventory）",
         P("落地", "加密事实层.py") + ["--plan", "--refresh-inventory"], ["b1"], True, 900),
        ("b3", "day_source 台账（--emit-day-source）",
         P("落地", "加密事实层.py") + ["--emit-day-source"], ["b2"], True, 600),
        ("b4", "加密入库（事实层 → 业务层 · 该日一事务）",
         P("落地", "加密重建.py") + ["--load-day", _bd], ["b3"], True, 900),
        # 🔴 2026-11-04（DEF-20261103-11）：b5 的**预算/额度/超时**按实测重定（只改这三项）。
        #    实测定量依据：
        #      · 单文件成本：2026-11-04 08:15 生产那轮 = **0.565 s/文件**（metrics 193 文件 / 109s 窗口）；
        #        下午复测（代理上有别的活）0.765s、1.27s ⇒ 取 **0.8s/文件**为设计点；
        #      · 日需求 = 归档文件粒度：metrics 每标的每天 1 份 ⇒ **524 个单元/天**
        #        ⇒ 524 × 0.8 ≈ **420s/天**；`funding` 月粒度 ≈ 36 份/月、`mark_price` 近 0 ⇒ 合计 ≈ 460s；
        #      · 旧参数 `--budget 330` 切成 3 份 ⇒ metrics 只有 **110s** ⇒ 137 个文件/轮，
        #        而日增 524 ⇒ **永久积压**（本轮日志的队列水位就是这样：产能 193 vs 日增 524）。
        #    ⇒ `--budget 2100`（metrics 首窗 700s ≈ 875 文件 @0.8s，覆盖 524 且有 1.6× 余量；
        #       没用完的自动滚给 funding/mark_price）；`--limit 900`（旧 300 < 524，单轮**物理上**
        #       做不完一天）；步超时 460 → **2300**（预算 2100 + 启动/落盘余量）。
        # 🔴 2026-11-11（**DEF-20261111-20**，lead 拍板走"方案 A"）：**11-04 的两个前提都漂了** ——
        #    实测（2026-11-11 08:15 批处理日志 · run 20261111-081500978764-22108）：
        #      · 单文件成本 = **1.328 s/文件**（旧设计点 0.8s × 1.66）；
        #      · metrics 日增 = **684 单元/天**（旧 524 × 1.31）⇒ 要 **684×1.328 ≈ 908s** 才不积压；
        #      · 而 `--budget 2100` 被 `take_budget_slice` 按数据集切窗 ⇒ metrics 只拿 **700s**
        #        ⇒ 产能 527 文件 < 日增 684 ⇒ net **−157/天**，水位行自己判「**永久积压**」；
        #        同期 funding/mark_price 每天只有 7 份文件、预算被白占（699s / 1181s 窗，实际十几秒跑完）。
        #    ⇒ 改**每数据集独立预算** `--budget-per-dataset 1000`（metrics 独占 1000s ⇒ 产能 ≈753 文件
        #       > 日增 684 ⇒ 净增转正；另两个数据集各 1000s 只是上限，早退不吃亏）；
        #       **不再传 `--budget`**（两者混用时 per-dataset 优先，留着总预算会让读代码的人误以为还在切窗）；
        #       `--limit 900` 保持（> 日增 684，单轮物理上做得完一天）；
        #       步超时 2300 → **3200**（= 3 个数据集 worst case 3×1000 + 启动/落盘余量 200）。
        #    ⚠️ 6h 墙钟上界仍成立：步超时之和 18,320 − 2300 + 3200 = **19,220s** + 锁等待 2,300s
        #       = **21,520s** ≤ 21,600s（`--self-test` ⑬/⑬f 两条断言会复核：⑬f 真读 `PHASE_WAIT_S["cryptobatch"]`，
        #       缺登记/改大就当场红；⑬s 钉住产能算术）。
        #       ⚠️ 该组数字是 **2026-11-13 当时的账**；2026-11-16 把 b5(3200) 拆成 b5(1900)+b5b(700) 后
        #          现值 = **18,120s** + 2,300 = **20,420s**（见下方该日条目）；2026-11-18 再加 b0b(300)
        #          + b0c(180)/b0d(600) ⇒ **19,200s** + 2,300 = **21,500s**（只剩 100s 余量；余量要靠 b5/b6 拆相位拿回来）。
        #    ⚠️ 判据一条没关：`deferred>0` 仍 rc=1；真失败仍 rc=1（只有"预算不足"与"真失败"分开表述）。
        #    ⚠️ 若实测产能仍 ≤ 日增 ⇒ **不许**动 metrics 的覆盖口径（那是"把积压藏起来"），改走方案 B（提并发，先实测）。
        # 🔴 2026-11-16（**DEF-20261111-20 的残余**，dev-crypto-backfill-1116 夜间轮）：
        #    `--budget-per-dataset 1000` 修完 11-11 那轮后，**11-14 / 11-15 仍然 rc=1（deferred=152）**。
        #    实测根因（11-15 台账 tail + `加密归档源.py --dry-run`）：
        #      · 单轮队列 **1,483 单元 / 1,103s ≈ 0.674s/单元**，其中 metrics 待办 1,111 单元（dry-run plan_units）、
        #        funding 157、mark_price 0；1000s 窗只够 ~1,480 单元 ⇒ **差一点但确实不够**；
        #      · 而 `--budget-per-dataset` 是**每个数据集一份独立墙钟**（不是池子）⇒ metrics 被 1000s 卡住时，
        #        funding/mark_price 的 1000s 窗**空转**（11-15 实测：`funding/mark_price files=0（本轮无待办）`）；
        #      · 更糟：11:15/15:15 重试轮同样在这两个空窗上烧 737~909s/轮（files 常为 0）。
        #    ⇒ **拆两步**（只动预算/步划分，判据语义一条没动）：
        #      b5  = 只做 metrics，独占 1500s 窗（≈2,225 单元 > 队列 1,635 ⇒ 单轮真能清空）；
        #      b5b = funding+mark_price 单独一步，300s 窗（实测每轮 ~120s 做完）；
        #      `--limit 900 → 1200 / 400`：`--limit` 是**每数据集**的文件额度，1200 > metrics 队列 1,111。
        #    ⚠️ **诚实边界**：慢日（b0 近 p95 5,958s）时 b5 的**实际**窗仍被 deadline 收窄到 ≈1,250s
        #      （`min(1500, 9000 − 已用 − 尾段预留 600)`）⇒ 慢日仍可能留少量 deferred（rc=4）。
        #      那是 `crypto-batch` 任务 9,000s 上限下的**结构上限**，不是本参数没调够 ——
        #      真解是 DEF-20261112-11（按域拆独立流水线），不在本单写权。
        #    ⚠️ `--pause 0.15` 不动：降它 = 抬请求速率，无 429 实测依据；瓶颈在窗口不在 pause。
        #    🔴 2026-12-01（DEF-20261118-08）：`加密归档源.py` 的业务层写入**缺省关**
        #       （单里 ① 要求"缺省不 INSERT"，`--land-lake` 才写）⇒ 生产三步 b5/b5b/n2
        #       **必须显式带旗标**，否则 funding/metrics 当天不再进湖 = 静默降级。
        #       判据 = `加密归档源.py --self-test` ㉛e（静态扫本文件这 3 处）。
        # 🔴 2026-12-02（**DEF-20261111-20** 收口）：**时间预算主导、`--limit` 只作防失控上限**。
        #   当日现场（`机械_cryptoarchive_20261202-140003.json` 的 b5 tail）：
        #     `⏱ --limit 1200 已用尽 ⇒ 剩余未跑` / `完成：文件 1200 … 未跑 1 … 1314.6s`
        #     `窗口=1500s` —— **额度先用尽、窗口还剩 185s**，只差 1 个单元就清零，却因
        #     "未跑>0 ⇒ rc=1"（脚本设计如此）把整步记成 fail。这不是产能不足，是**两个上限的
        #     先后顺序错了**：谁先撞谁决定产能。
        #   ⇒ 口径定为「`--limit × s/文件最坏值 ≥ 窗口`」：额度**永远不许**在窗口之前用尽。
        #     现值 2000 × 1.33 = 2,660s ≫ 1700s ⇒ 正常日一定由**窗口**决定收工；
        #     而 2000 文件 > 1.2×日增（827）⇒ 就算某天异常快（<0.85s/文件）先撞额度，
        #     也早已跑过 1.2× 日增，不会有积压。两侧都安全，不需要逐日自适应 limit。
        #   `--budget-per-dataset 1500 → 1700`：窗口要覆盖"队列 1,201 单元 × 1.33s = 1,598s"；
        #     1700 < 步超时 1900 ⇒ 到点仍是**优雅 rc=1**，绝不硬砍成 rc=124；
        #     步超时**不动**（⑬f 的 cryptobatch 墙钟上界因此一字不变）。
        #   判据 = 自检 ⑬t-b5（额度不许先于窗口用尽 + 窗口 ≥ 1.2×日增 + budget<步超时 + 现定值）。
        ("b5", "加密归档源（metrics）",
         P("落地", "加密归档源.py") + ["--land-lake", "--datasets", "metrics",
                                      "--budget-per-dataset", "1700", "--pause", "0.15", "--limit", "2000"],
         ["b4"], False, 1900),
        # b5b：funding + mark_price 单独一步（2026-11-16，同上）。为什么不在 b5 里一起 --：
        #   两者的待办量与 metrics 差一个数量级（funding 157 单元/轮、mark_price 0），
        #   合在一步里只会让 metrics 的窗口被它们的**声明和**挤小（步超时是整步一个数）；
        #   拆开后各自吃完即退，互不吃对方的墙钟。deps 挂在 b4（不挂 b5）：b5 因 deferred rc=1 时
        #   也不要连带跳过 funding/mark_price（它们与 metrics 的队列彼此独立）。
        ("b5b", "加密归档源（funding/mark_price）",
         P("落地", "加密归档源.py") + ["--land-lake", "--datasets", "funding,mark_price",
                                      "--budget-per-dataset", "300", "--pause", "0.15", "--limit", "400"],
         ["b4"], False, 700),
        # 🔴 2026-11-11（**DEF-20261111-20**）：`--max-days` 是**单轮天数上限**、**不是**扫描窗口
        #    （窗口恒为 `加密覆盖自愈.py::WINDOW_DAYS = 7`，与 C16 同口径）⇒ 调小它**不会缩小覆盖**，
        #    只是每轮先做**最老**的 N 天（`todo_days = all_days[:max_days]`）。
        #    🔴 **两次受控实测把"调天数就能不红"这条路堵死了**（2026-11-11 11:45 与 12:00）：
        #      · vision 只花 16~18s/天（08:15 已下过原始层：`ok=0 skip=5264 404=248`）；
        #      · **真正吃预算的是 REST 统计族**：`funding 1 天` + `long_short 1 天` 就吃光 1150s
        #        （≈ **500s/(数据集×日)**）⇒ 4 个统计族/天 ≈ **2000s**，比步超时 1200s 还大；
        #      · `--max-days 3` 与 `--max-days 1` **都是 rc=1 + 「⏱ 预算用尽」+ 复检缺口 84 未变**（1160 / 1159s）；
        #        两者的差别只是"这一轮把 funding 推到第 3 天还是第 1 天"⇒ **保留 3 天（进度更多）**。
        #    ⇒ 那一轮**不再**靠调 argv 求绿：守住「`--budget` < 步超时」这一条 ⇒ 到点**优雅退出 rc=1**
        #      （绝不被硬超时砍成 rc=124，11-11 之前就是 124）；真正的修法见 DEF-20261111-20：
        #      ①vision 404 且已超 T+2 的缺口要**登记为不可补并移出队列**（否则每轮重试、缺口永不降）
        #      ②REST 统计族要**按数据集拆步或提并发**（现为串行 ~684 次 REST/数据集·日）。
        #    🔴 2026-11-13（`DEF-20261112-09 §5-B`，幕僚 02:10 派单）：`3 天 / 1150s` → **`1 天 / 300s`**
        #      + 步超时 `1200 → 700`（预算 300 + 子进程单次上限 `max(120, budget) = 300` + 收尾/复检余量 100）。
        #      为什么不是 500：2026-11-13 02:52 `--only b6` 实测跑 **421s**（预算检查只在
        #      "每个 (数据集×日)" 之前做 ⇒ 在飞子进程会越界 121s；最坏 300 + 300 = 600）⇒
        #      500s 会把 b6 硬砍成 `rc=124`（记 fail，不是 `skipped(budget)`）。700s 才让
        #      "到点优雅 rc=1" 成为常态；它**不**削弱 A 的保护（真实生效值仍是
        #      `min(700, deadline−now−600)`，慢日直接被收窄到几十秒）。
        #      为什么切：11-12 实测 b0..b5 已吃掉 **8,265.9s**（b0 5,589.8 / b1 1,252.7 / b2 321.3 /
        #      b3 26.7 / b4 19.3 / b5 1,056.1），只剩 **734s** 给 b6+b7+b8+b9 —— 而 b6 自身预算
        #      1150s、b8 单项就 290~492s ⇒ **声明和结构性大于任务的 9,000s**。A（尾段预留 600s）保住了
        #      "b7/b8/b9 有份额"，但没给 b6 减负：快日它仍独占 1150s，慢日又被 deadline 收窄到几十秒。
        #      300s ⇒ 单轮只推**最老的那一天**（`todo_days = all_days[:1]`，7 天扫窗口不变 ⇒ 分批≠缩覆盖）。
        #      ⚠️ **派单前提当时不成立（2026-11-13 实测）**：`crypto-retry-1115/1515` 跑的是
        #      `--phase crypto`，而 `crypto_batch_gate()` 在 `crypto_kline_symbols(day) ≥ 500` 时只开
        #      **b5 补跑通道**；当时通道里**无 b6** ⇒ 正常日 b6 的欠账顺延到次日 08:30。
        #      ✅ **2026-11-16 已把 b6 挂进通道**（见下面那段与 `CRYPTO_B5_CHANNEL`）⇒ 本条的前提现在成立。
        #    判据 = 自检 ⑬t（budget < 步超时 ⇒ 优雅 rc=1；max_days < 扫窗口 7 天 ⇒ 分批≠缩覆盖；
        #      并钉死现值 —— 2026-12-01 起 = **1 天 / 700s / 步超时 1200s**（原文 1/300/700 被
    #      DEF-20261111-20 ② 的实测推翻：单日 391~446s > 300 ⇒ 每轮必 rc=1、7 天待补推不完）；
    #      改回 3/1150/1200 那套旧值同样即红）。
        # 🔴 2026-11-16（dev-crypto-backfill-1116）：**b6 进 b5 补跑通道**（`CRYPTO_B5_CHANNEL`）。
        #    实测：08:30 那轮 b6 从不停在"是否有活"上，而是**被 deadline 饿死** ——
        #      pre-b5 已用 6,900~7,152s（b0 中位 5,700 + b1..b4 1,194）⇒ 到 b6 时只剩 142s
        #      （台账 `budget_cap_s=142.19`，rc=124 `skipped(budget)`；11-13/11-14 干脆 0s）。
        #    而 `--phase crypto`（11:15/15:15 重试轮，插件 `timeoutSec=3600`、**无 deadline 收窄**）
        #    过去只跑 b5+b8 ⇒ b6 每天只有 08:30 一次机会。
        #    ⇒ 把 b6 挂进补跑通道：拿两个**全新预算**的窗口（各 300s + 优雅 rc=1），
        #      缺口按"每个 (数据集×日)"逐轮推进（`--max-days 1` 是**单轮天数上限**、扫窗口恒 7 天）。
        #    ⚠️ 不改 `--budget 300` / 步超时 700：`max(120,300)=300` 是子进程单次上限 ⇒ 最坏 600s，
        #      700s 才让"到点优雅 rc=1"成为常态（改大到 780 会把最坏值推到 1,560s ⇒ 又被硬砍成 124）。
        #    ⚠️ 08:30 那轮的 b6 仍是"别人吃饱后剩多少给多少"（结构上限，见 ⑬t 末行）。
        # 🔴 2026-12-01（**DEF-20261111-20 ②**，本单收口轮）：`300s/700s` 的算术不成立 ——
        #    实测近 6 轮 b6 耗时 **391.3 / 406.2 / 421.8 / 445.8s**（11-27~11-30 归档轮），
        #    而 `--budget 300` ⇒ 每轮都在 `stats_fact` 前「预算用尽」优雅 rc=1，
        #    **七天窗口里的待补日永远推不完**（台账原文：「本轮处理 1 天（共 7 天待补）」）。
        #    按本单 acceptance ② 的算术：`max_days × 单日 p95 + REST 余量 ≤ budget ≤ 步超时`：
        #      · 单日 p95 ≈ **446s**（取实测最大，保守）⇒ budget 700 = 1.57×
        #      · 预算检查在"每个 (数据集×日)"之前 ⇒ 在飞子进程会越界（实测最坏 121s，按 300 留余量）
        #        ⇒ 最坏 700 + 300 = 1000 ⇒ 步超时 **1200** 才保证"到点优雅 rc=1、绝不被硬砍成 124"
        #      · `cryptoarchive` 步超时之和 1900+700+1200 = **3,800s** ≤ 任务 9,000s（11-19 拆相位后
        #        这一步不再计入 cryptobatch 的 6h 墙钟断言）⇒ 不挤压 b7/b8/b9、不动 6h 上界。
        #    ⚠️ 判据一条没放宽：仍 `deferred>0 ⇒ rc=1`、真失败仍 rc=1；`--max-days 1` 与 7 天扫窗口不动。
        ("b6", "加密覆盖缺口自愈（vision/REST 补原始层 · 7 天扫窗口 / 单轮最多 1 天）",
         Q("加密覆盖自愈.py") + ["--max-days", "1", "--budget", "700"], ["b4"], False, 1200),
        ("b7", "加密事实层自愈（C3 fact_stale → 重做 + 重载）",
         Q("加密事实层自愈.py") + ["--apply", "--max-days", "3", "--budget", "600"],
         ["b4"], False, 900),
        ("b8", "加密质检（离线）", Q("加密质检.py"), ["~b4"], False, 600),
        ("b9", "加密 lake 维护（expire + cleanup）",
         P("落地", "加密重建.py") + ["--maintain"], ["~b4"], True, 900),
    ]


#: 🔴 2026-11-19（老板拍板 A）：`cryptoarchive` 相位负责的步 —— **只这三步**。
#: 病灶（实测，不是感觉）：`cryptobatch` 整轮 p95 8,933.3s / `timeoutSec=9000` = **99.3%** 无余量；
#:   b0 一门 p95 6,436.3s（63%）、b0+b1 = 74% ⇒ 到 b5 只剩 201.57s，b5b/b6 直接 0s。
#:   而这三步的花钱点（metrics 日增 684 文件 × 1.328 s、REST 统计族 ~500s/(数据集×日)）
#:   与"当天必须取完数"无关 ⇒ 挂在 08:30 只会让主链饿死，拆到 14:00 各自吃独立预算。
#: ⚠️ argv / 步超时**一个字不改**：唯一真源仍是 `_crypto_steps_all()`，这里只切片
#:   （判据 = 自检 ⑬y-3：`cryptoarchive` 三步的 argv 必须与整表**逐字相同**）。
CRYPTO_ARCHIVE_IDS = ("b5", "b5b", "b6")

#: 🔴 2026-12-20（DEF-20261203-06，老板拍板③「拆任务」不是加预算）：**事实链** 7 步
#: 从 `cryptobatch`（08:30）拆到独立相位 `cryptofact`（独立任务 `crypto-fact`，10:40 起）。
#: 依据（实测 c8 轮）：b0 单步 p95 6,061.9s（--budget 7,320）吃满 08:30→10:1x；b1（事实层）
#: 的 1,800s 预算长期贴线（12-05 1,741.4s=96.7%；12-07/12-08 连续 rc=124）⇒ b2/b3/b4/b7 全 skipped、
#: 当日加密业务层零推进。整轮 timeoutSec=9,000 里 b0 就占 5,914~6,062s ⇒ 拆任务把「取数」与
#: 「事实/入库」各自变成独立时间窗，各有独立预算与（catchUp=once）补跑机会。
CRYPTO_FACT_IDS = ("b1", "b2", "b3", "b4", "b7", "b8", "b9")


def _crypto_archive_steps() -> list:
    """`cryptoarchive` 相位（14:00 独立任务）的三步：b5 / b5b / b6，顺序与整表一致。

    deps 一律**夹空**：这三步依赖的是"当天 b0..b4 已在 `cryptobatch` 里跑过"这一**跨相位事实**，
    不是本相位内的上游步；而 `unmet_deps()` 只看本相位里谁失败 ⇒ 写 `["b4"]` 永远满足、
    只会误导读者。真依赖由 cron 时点保证（14:00 在 08:30 之后 5.5 小时）。
    """
    keep = [s for s in _crypto_steps_all() if s[0] in CRYPTO_ARCHIVE_IDS]
    return [(sid, name, argv,
             [d for d in deps if d.lstrip("~") in CRYPTO_ARCHIVE_IDS], crit, tmo)
            for sid, name, argv, deps, crit, tmo in keep]


def _crypto_batch_steps() -> list:
    """`cryptobatch` 相位（08:30 主入口）= 整表 **减** 归档补跑三步 **减** 事实链 7 步。

    ⚠️ 只切片、不另写：argv/超时全部来自 `_crypto_steps_all()`。
    2026-12-20（DEF-20261203-06，老板拍板③「拆任务」）：只保留**取数/元数据**四步
    （b0 / b0b / b0c / b0d）；事实层→期望清单→day_source→入库→自愈→质检→维护
    （`CRYPTO_FACT_IDS`）搬到独立相位 `cryptofact`（10:40 任务 `crypto-fact`）。
    """
    moved = set(CRYPTO_ARCHIVE_IDS) | set(CRYPTO_FACT_IDS)
    return [s for s in _crypto_steps_all() if s[0] not in moved]


def _crypto_fact_steps() -> list:
    """`cryptofact` 相位（10:40 独立任务 `crypto-fact`）：事实链 7 步 = b1/b2/b3/b4/b7/b8/b9。

    只切片、不另写：argv/超时全部来自 `_crypto_steps_all()`；deps 夹到子集内
    （b1 依赖 b0 = **跨相位事实**，由 cron 时点保证：10:40 在 08:30 之后；不许写 `["b0"]`
    否则在本相位里 `unmet_deps` 永远"满足"、只会误导读者 —— 同 `_crypto_archive_steps` 的口径）。
    """
    keep = [s for s in _crypto_steps_all() if s[0] in CRYPTO_FACT_IDS]
    return [(sid, name, argv,
             [d for d in deps if d.lstrip("~") in CRYPTO_FACT_IDS], crit, tmo)
            for sid, name, argv, deps, crit, tmo in keep]


#: b5 **补跑通道**要跑的步（2026-11-05，DEF-20261105-01；2026-11-16 扩到 b5b/b6）。
#: 为什么只有这几步：库内该日 kline 已齐 ⇒ b0（整日全档取数，~70 分钟）/b1（事实层）/b4（入库）
#: 的成果早就在库里，重跑它们既不补任何东西，又会与当天的正常批处理抢 crypto 写锁。
#: b8 = 离线质检（只读）：跑完就能在日志里看到 C3/C10 的前后读数（"补上了没有"不靠猜）。
#: 🔴 2026-11-16（dev-crypto-backfill-1116）：`("b5","b8")` → `("b5","b5b","b6","b8")`。
#:   · b5b 跟着 b5 一起拆了（否则 metrics 独占窗时 funding/mark_price 只可能在 11:15/15:15 补）；
#:   · **b6 必须进来**：08:30 那轮它被 deadline 饿到 142s（rc=124），而本通道的 3,600s 任务
#:     窗口**没有 deadline 收窄**（`PHASE_TASK_ID` 只登记 cryptobatch）⇒ 这才是 b6 真正的第二个窗口。
#:   ⚠️ 依赖：本通道只在 `crypto_batch_gate() == "b5"`（库已齐 + b5 探测有积压）时开。
#:     现在 b5 的积压里长期含 ~957 个「源侧 404」噪声（`加密归档源.py::ABSENT_OLD_DAYS=30` 内
#:     每轮重排）⇒ 闸常开。**若哪天把噪声治了（积压真归零），b6 会连通道一起关掉** ——
#:     那时要按 DEF-20261112-11 给 b6 单独相位/任务，别再挂在 b5 的积压上。
CRYPTO_B5_CHANNEL = ("b5", "b5b", "b6", "b8")


def _crypto_batch_steps_subset(ids: tuple) -> list:
    """从「`cryptobatch` 切片 + `cryptoarchive` 切片」里**按 id 取子集**，并把 deps 夹到子集内。

    2026-11-19：b5/b5b/b6 已搬到 `cryptoarchive` ⇒ 本函数必须跨两张表找，否则 b5 补跑通道
    （`--phase crypto` 闸开 `b5` 模式）会**静默变成空步表**（0 步、rc=0、什么也没补）。

    ⚠️ 不许"另写一份 b5 步骤"：那必然与整表的 argv 漂移（预算/额度改一处漏一处）。
    判据 = `--self-test` ⑬n-2（子集里 b5 的 argv 必须与整表里**逐字相同**）。
    """
    _all = {s[0]: s for s in (_crypto_batch_steps() + _crypto_archive_steps()
                               + _crypto_fact_steps())}
    # ⚠️ 按 `ids` 的顺序取（不是按步表顺序）：通道的步序 = 调用方声明的步序。
    #    若按步表顺序，b5/b5b/b6 搬去 cryptoarchive 后通道会变成 b8→b5→b5b→b6（顺序静默漂移，⑬n-2 当场红）。
    keep = [_all[i] for i in ids if i in _all]
    out = []
    for sid, name, argv, deps, crit, tmo in keep:
        out.append((sid, name, argv,
                    [d for d in deps if d.lstrip("~") in set(ids)], crit, tmo))
    return out


def build_steps(phase: str, day: str, today: str, *, gate: bool = True,
                gate_commit: bool = False):
    """→ [(id, 名称, argv, deps, critical, timeout_s)]。

    命令一律抄自 `.agents\\skills\\data-cli\\references\\日更十步.md` 与各任务原提示词（不凭记忆写）。
    `day` = A 股交易日（YYYYMMDD）；`today` = 自然日（YYYY-MM-DD，研报按发布日推进）。

    🔴 `gate_commit`（2026-11-02 修，DEF-20261102-05）：**建步骤本身不许有副作用**。
    旧行为：`crypto` 分支里直接调 `crypto_batch_gate()`，而该函数**开闸时会写
    `_state\\日更\\加密批处理_尝试.json`（attempts+1）**；而 `build_steps("crypto", …)` 在
    `carrier_scripts()`、自检 ⑬/⑳ 组里会被反复调用（每次 1 次 gate 调用）⇒ **一次 `--self-test`
    就能把当天 6 次额度烧光**，之后每小时的真跑全被闸挡在门外（2026-11-02 08:25 实测：attempts=6
    而当天一次批处理都没跑）。⇒ 只有 `main()` 真正执行该 phase 时才传 `gate_commit=True`；
    🆕 2026-11-05：`--dry-run` 也**不算**真跑（`gate_commit=not a.dry_run`）—— 取证据不该吃额度。
    """
    P = lambda *a: [PY, str(ROOT / "scripts" / "v2" / Path(*a))]           # noqa: E731
    Q = lambda *a: [PY, str(ROOT / "scripts" / "v2" / "质检" / Path(*a))]  # noqa: E731
    if phase == "crypto":
        # 加密**独立成 phase**（2026-10-14 老板要求"频率快一点，比如一个小时一次"）：
        #   · 24h 连续交易（UTC 日，与 A 股交易日正交）+ 自有源/自有 lake/自有日历 ⇒ 与 A 股链零依赖；
        #   · 528 只 × **8 周期**（2026-10-17 起 4h/8h 进缺省集）× 6 数据集**单轮跑不完是设计允许的**（--budget 到点优雅退出、
        #     import_log 记 fail、下一轮按 symbol×freq 续跑）⇒ 高频跑正好让它滚动推进；
        #   · 持仓量/多空比/主动买卖量**交易所只保留最近 30 天** ⇒ 跑得越勤越不漏。
        #
        # 🔴 **2026-10-19 老板令：拆成两阶段（只落原始层的取数 + 单写者的入库）**
        #
        # 起因（老板问："加密增量为什么会被写锁挤掉？三层架构不就是为避开写锁吗？"）：
        #   旧 c1 把「取数 → 落原始层 → 清洗 → 写 DuckLake」串在**同一个进程**里 ⇒ 取数（本可无限并行）
        #   被入库（SQLite WAL 单写者）拖住；撞上别的写方就让路/撞锁。**实测证据（本机台账）**：
        #     · 2026-10-19 21:00 那轮 c1 rc=1 `Failed to flush changes into DuckLake: database is locked`
        #       ⇒ 整轮 verdict=`SKIP(busy)`，c2/c3 全被连带；
        #     · 10-19 全天 15 轮里 **c2（加密质检）15 次 `skipped(上游失败 c1)`，一次都没真跑过** ——
        #       因为 c1 只要 rc≠0（撞锁或预算耗尽）就被记进 `failed`，硬依赖直接跳过下游。
        #   ⇒ 拆成：**c1 = `--raw-only`**（只取数 + 落原始层，**完全不碰 duckdb** ⇒ 无锁、不吃别人的锁）
        #           **c1b = `--from-raw`**（从原始层回放入库，**单写者**：机械层已持 crypto 域键 ⇒
        #           子进程按 `ADATA_MECH_LOCK_HELD` **跳过自锁**，不会父子同抢一把锁）。
        #   口径对拍已在缺陷单 DEF-20261019-04 里验过：A（边拉边写）/B（两阶段）四组 **6240 行 sha256 全同、
        #   diff 0 行**；`--raw-only` 8 路 9,403 行/s、原始层写失败 0。
        #
        # 预算（都是实测算的，不是拍的）：
        #   · c1 `--budget 400`（**每数据集**窗口）：这 400s **全部花在取数上**
        #     （不再被 bulk_insert/verify 吃掉）。取数实测 **0.69s/请求** ⇒ 400s ≈ 580 单元/集。
        #     🔴 **2026-10-26 从 150 改成 400**（8 天后的实测复核，见 `CRYPTO_KLINE_BUDGET_S`
        #     的注释）：150 是"同轮两阶段"时代的数 —— 当时要与 c1b 的入库能力（≈100 单元/集）
        #     配比；而 2026-10-20 起 c1b 已移出小时链 ⇒ `crypto` phase **只剩 c1 一步**，
        #     3600s 里 80% 空转，而每轮仍在 defer 3900+ 单元、原始层 kline 只覆盖 20~45%。
        #   · c1b `--budget 240`（每数据集）：🔴 **必须给预算**（2026-10-19 实测）——
        #     第一版没给（`RawReplayClient.left()` 当时恒 `inf`）⇒ 主循环没有停手点，
        #     528 只 × 2 档 × 3 天**跑到步超时 480s 被杀（rc=124）**，台账上只留一条超时、
        #     看不到它到底做完了多少。真实成本不在回放（实测 **314 请求/s**、3ms/单元，
        #     `_bench_replay.py`），而在**每单元一次 DuckLake 提交 ≈2.4s**
        #     （INSERT + `verify_rows` 写后读回）⇒ 240s ≈ 100 单元/集 × 6 集 ≈ 24 分钟上限。
        #     已给 `RawReplayClient` 补上真预算（`budget_s` / `new_budget_window` / `left`），
        #     语义与网络侧**逐条相同**：窗口耗尽 ⇒ 记「未跑·下轮续」（defer）而不是几百条假失败。
        #   · 单轮总账（**步超时之和**）：crypto phase 现在只有 c1 ⇒ **3000s ≤ 3600s**；
        #     `cryptonight` = n1 3600 + n2 900 + n3 600（那一轮不在每小时节拍上，见它的注释）。
        #     按**预算**算：400×5 个数据集窗口 + symbol_meta ≈ **2000s**（留 1600s 余量）。
        #     （3600 = 每小时一轮的节拍：Windows 任务 `MultipleInstancesPolicy=IgnoreNew`
        #     ⇒ 一旦某轮 > 3600s，下一小时的触发会被**静默丢掉**，事后只看到"少了一轮"。）
        #     判据 = 自检 ⑬ 组（求和 > 3600 即判红，加步/加超时先红）。
        # 🔴🔴 **2026-10-31 老板令（覆盖上面 2026-10-19/20 的"每小时只落原始层"）**：
        #   原话「我不想要每小时日更了。……有没有办法在一个集中的时间点，统一拉取这一天所有的
        #   数据？拉取完存入原始层之后，再进行事实层和业务层的更新。我烦透了这个每小时日更，
        #   它几乎就是最大的不稳定来源。」
        #   ⇒ `crypto` phase **不再是"每小时取 2 档"**，改成**批处理入口 + 闸**：
        #     · 计划任务仍每小时唤醒（**改触发器要提权**，见 `安装编排任务.ps1`；唤醒本身 0.1s 成本）；
        #     · `crypto_batch_gate()` 三闸：北京 ≥08:15（UTC 昨天刚收线）+ 库里该日不齐 + 今日未试满 6 次；
        #     · 🆕 2026-11-05（DEF-20261105-01）**第四道闸 / b5 补跑通道**：库里该日**已齐**
        #       但 b5（归档源）还有待办单元 ⇒ 开一条**只跑 b5+b8** 的通道（不重跑 b0/b1/b4）。
        #       起因见 `crypto_batch_gate` docstring ④ —— "该日 kline 齐"看不见 b5 的 `deferred`。
        #     · 开闸 ⇒ 跑与 `cryptobatch` **完全相同**的 10 步（取数→事实层→清单→台账→入库→…→维护）；
        #     · 关闸 ⇒ 返回空步（本轮 0 步、rc=0，台账只留一条 SKIP）。
        #   为什么这样更稳（实测）：每小时每轮 `未跑(预算)` 82~2,336 个单元，覆盖率靠运气
        #   （10-28 齐 522 / 10-29 只有 155~216 / 10-30 只有 200~215）；整日全档一次拉 = 确定性。
        _mode, _why = (("full", "强制（cryptobatch 入口）") if not gate
                       else crypto_batch_gate(commit=gate_commit))
        print(f"  加密批处理闸：{'关' if _mode == 'off' else '开'}（{_mode}）—— {_why}", flush=True)
        if _mode == "off":
            return []
        if _mode == "b5":
            # 🔴 2026-11-05（DEF-20261105-01）：**b5 独立补跑通道** —— 库内该日已齐，
            #    所以取数/事实层/入库那三件（b0/b1/b4，整日全档一轮 70+ 分钟）**不重跑**；
            #    只补归档源（b5）+ 跑一次离线质检（b8）把补完的读数打出来。
            _sub = _crypto_batch_steps_subset(CRYPTO_B5_CHANNEL)
            print(f"  ↳ b5 独立补跑通道：本次只跑 {'/'.join(s[0] for s in _sub)}"
                  f"（该日 kline 已齐 ⇒ 不重跑 b0 取数 / b1 事实层 / b4 入库）", flush=True)
            return _sub
        # 🔴 2026-12-20（拆任务后）：闸开=整条日链 = 取数（cryptobatch 切片）+ 事实链（cryptofact 切片）
        #    —— 与拆前逐字同一份（19 步表只切片，未增删）；否则 11:15/15:15 的带闸重试只补 b0 不补事实。
        return _crypto_batch_steps() + _crypto_fact_steps()
    if phase == "cryptofact":
        # 🔴 2026-12-20（DEF-20261203-06，老板拍板③）：事实链独立相位 / 独立任务 `crypto-fact`（10:40）。
        #   10:40 在 08:30 crypto-batch（b0 取数 p95 ~101 分钟，最迟 ~10:2x 完成）之后。
        _fact = _crypto_fact_steps()
        print(f"  ↳ cryptofact 相位：只跑 {'/'.join(s[0] for s in _fact)}"
              f"（b1 超时 1800s 曾连续撞满 ⇒ 从 cryptobatch 拆出，独立预算窗口）", flush=True)
        return _fact
    if phase == "cryptoarchive":
        # 🔴 2026-11-19（老板拍板 A）：b5/b5b/b6 单独相位、14:00 独立任务（`crypto-archive-1400`）。
        #    只在 08:30 主链装不下时才拆（整轮 p95 99.3%）—— 拆的是**时间窗**，不是覆盖率：
        #    扫窗口/预算/limit 全部逐字不变（⑬y-3 钉 argv 与整表相同）。
        _arc = _crypto_archive_steps()
        print(f"  ↳ cryptoarchive 相位：只跑 {'/'.join(s[0] for s in _arc)}"
              f"（08:30 主链装不下：p95 8,933.3s / 9,000s = 99.3%）", flush=True)
        return _arc
    if phase == "cryptonight":
        # 🔴 2026-10-20 老板令：**加密的入库 / 归档 / 质检统一在 23:00 这一轮做**。
        #    每小时机械（`crypto` phase）从今天起**只落原始层**，完全不碰 duckdb。
        #
        # **为什么是 23:00**：那个时点 A 股日更（17:00）已结束、研报（22:40）已结束、
        #    原始层补拉（03:30）还没开始 ⇒ 这是全天**唯一没有别的写方**的窗口。
        #    本 phase 持 crypto 写锁时不会与任何人争 —— 这正是老板要的「避免争抢写锁」。
        #    （旧形态：c1b 每小时入库 ⇒ 每小时与日更/研报/补拉/回补编排器各争一次锁，
        #      实测 2026-10-19 撞出 `Failed to flush changes into DuckLake: database is locked`。）
        #
        # 🔴 **n1 必须用「全档」而不是 `crypto_round_plan()` 的轮转档**：
        #    每小时 c1 只取 **2 档**（`CRYPTO_FREQ_ROTATION` 按 UTC 小时轮转，24 轮覆盖 8 档），
        #    所以到 23:00 时，原始层里躺着的是**当天落下来的全部 8 档**。
        #    入库若跟着"当前小时的轮转档"走 ⇒ 只有 2 档被 land，其余 6 档永远不入库。
        #    ⇒ n1 的 `--freqs` = 档位轮转表的**并集**（全档），由自检 ⑬c 钉死。
        #    `--start` 取 **2 天窗（today-1 → today）**（DEF-20261026-04，2026-10-26 定）：
        #    ① c1（`crypto_round_plan`）的窗口是 `CRYPTO_WINDOW_DAYS=1` ⇒ 每小时只 land **当天(UTC)**；
        #       跨 UTC 0 点那几轮落的数据属 D-1 ⇒ 若 n1 只回放 `today`，**D-1 尾巴永远不入库**
        #       （库里"当天最多落后 1 天"是刻意的，但"跨 UTC 日就丢一截"不是）。
        #    ② 原值 **7 天** 是"c1 窗口 3 天 + 两阶段同轮"时代的余量；2026-10-20 拆族后它只是
        #       **每轮重复回放同一批**（幂等但白跑），且把"窗口不一致"的病根藏住了 ——
        #       加密侧 `加密日更.py` 已把"窗外没取过"分流成 `unfetched`（不记 fail），
        #       根因（两链窗口不一致）必须在这里收口。
        #    ③ 🔴 **end 必须是「已收线的 UTC 日」（2026-10-27 收口，实测机理）**：c1 若在 UTC 日
        #       收线前写下分片，`.meta.partial=true`；而回放侧对 partial 是 **fail-closed**
        #       （`RawMissingError`，`加密日更.py` 自检⑥「原始层标了 partial ⇒ RawMissingError」一字未松）。
        #       23:00 / 02:10 跑 n1 时「UTC 今天」必然未收线（北京 02:10 = UTC 前一天 18:10）
        #       ⇒ 每轮回放今天那段**必然**报"缺原始层"，台账上 cryptonight 恒 FAIL，与"真失败"混在一起。
        #       实测（2026-10-27 02:26 那轮）：`raw\crypto\2026-10-26\*.meta` **237/237 全 partial**
        #       ⇒ funding 逐标的刷 "原始层没取过 1 日"。⇒ 窗口整体后移一天，只回放已收线的
        #       `[UTC 今天-2, UTC 今天-1]`。代价 = 0（今天那段本来就进不去库；"库当天最多落后
        #       1 天"是刻意口径），收益 = 台账里 cryptonight 的 FAIL 恢复信息量。
        #    ⇒ 判据 = 自检 ⑬c'：n1 的 `--start`..`--end` 必须是 **1 天跨度且 end = UTC 昨天**，
        #       谁把它改回 7 天窗 / 改成 0 天 / 把 end 改回「今天(UTC)」当场红。
        # 🔴 **2026-10-28（P4.3）三段式**：n0 原始层→事实层 / n1 事实层→业务层（日粒度一事务）
        #    / n2 归档源 / n3 质检 / n4 lake 维护。n0 与 n1 **共用 `crypto_night_days()`**。
        _days = crypto_night_days()
        return [
            # ── n0：原始层 → 事实层（`加密事实层.py --from-raw`，幂等：已存在且 _meta 齐的单元跳过）
            ("n0", "加密事实层（原始层 → 事实层 · 当日窗口）",
             P("落地", "加密事实层.py") + ["--from-raw", "--start", _days[0], "--end", _days[-1]],
             [], False, 2400),
            # ── n1：事实层 → 业务层（**每单元一个事务**；`--load-day` 是 P4.3 新增的日粒度模式）
            #    依赖 n0（硬依赖）：事实层没补齐就谈不上入库。幂等：同键先删后插。
            ("n1", "加密入库（事实层 → 业务层 · 日粒度一事务 · 含两层账本+指纹）",
             P("落地", "加密重建.py") + sum([["--load-day", x] for x in _days], []),
             ["n0"], True, 3600),
            # ── c3 加密归档源（工单 §5 D1，2026-10-15 接续轮补载体）──────────────────────
            # 🔴 **为什么必须有这一步**：`加密归档源.py` 落地后**没有任何载体调用它**
            #    ⇒ 它是孤儿（同一个坑：脚本在、没人跑 ⇒ 数据永不推进，而体检全绿）。
            #    另有一个**时间敏感**的理由：统计族（持仓量/多空比/主动买卖）交易所只留
            #    **最近 30 天**，归档的 `daily/metrics` 是唯一能打穿那道墙的路 ——
            #    也就是说"今天不跑"= "那些天的 5 分钟面板永久拿不到"。
            # 参数取舍（都按实测算过，不是拍的）：
            #   · `--budget 240`：c1(≤960s) + c1b(≤1500s) + c2(≤300s) 之后只剩 ~840s 才到每小时
            #     的节拍上限 ⇒ 取 240s、步超时 360s，让整轮稳定落在 3600s 内（2026-10-19 两阶段后重算；
            #     旧注释写的"编排器单轮 2400s 上限"是 c1 的**步超时**，不是整轮上限）。
            #   · `--limit 300`：**每个数据集各 300 个文件** + `--pause 0.15` ⇒ 157s 睡眠预算，
            #     加取数（实测 0.5~0.7s/文件）≈ 210s ⇒ 与 budget 同量级；**滚动续跑**（下轮接着走）。
            #   · **不设 dependencies**：归档是**补充层**（主数据在 c1/c1b），取数失败不该连累它；
            #     但它**不能**放进 c1 的 critical 链（缺归档 ≠ 数据坏）。
            #   · 写锁：本 phase 已持 crypto 域键 ⇒ 与 c1b 串行、无并发写（硬约束 4）。
            #  🆕 `mark_price` 进本步（2026-10-20）：归档 `fundingRate` **不含标记价**，
            #     c3 每轮补进来的资金费行天然 `mark_price IS NULL`；而引擎对该列 fail-closed
            #     ⇒ 「行补上了、回测里那段成本仍按 0 计」（修前全库 47.2%，见
            #     `加密域数据源与完整性.md` §20）。本步顺手把同月的 `markPriceKlines/1h` 拉下来补上，
            #     于是**新增缺口当场治、不靠人记得跑**。
            #     ⚠️ 代价可控：它的待办是**数据驱动**的（只算"有无效值的 (符号,月)"），
            #     steady state ≈ **0 对 ≈ 2s**；有缺口时被本步 budget 截断就 defer 到下一小时。
            #     ⚠️ 顺序 = metrics **在最前**（30 天墙是唯一"今天不做就永久没有"的），mark_price 在最后。
            #     预算/超时同步上调：240→330s、步超时 360→460s ⇒ 3600s 节拍内仍有余量
            #     （自检 ⑬ 求和判据：960+1500+300+460 = 3220 ≤ 3600）。
            ("n2", "加密归档源（metrics 5m + 资金费归档 + 标记价补齐，滚动续跑）",
             P("落地", "加密归档源.py") + ["--land-lake", "--datasets", "metrics,funding,mark_price",
                                          "--budget", "330",
                                          "--pause", "0.15", "--limit", "300"],
             [], False, 460),
            # ── n2b：**加密覆盖缺口自愈**（2026-10-29 新增，DEF-20261029-05 的 P0-3）
            #
            # 为什么必须有这一步（运维复查实测，不是推测）：
            #   · 每小时 c1 每轮只服务 2 个档 + 预算切尾 ⇒ 当天覆盖只有 50~65%；
            #   · 漏掉的 (标的×档×日) **不进账本**（c1 预算耗尽只打一行"下轮续"）⇒
            #     水位轮转（Q9）看不见它们 ⇒ **事后没有任何机制回头补**；
            #   · 03:30 的 `rawbackfill` 对加密只有 400s（8 域共享 3600s，给不了更多）
            #     且它的缺口检测是**日级**（"该日有任意文件"就算有）⇒ dry-run 报「缺 0 天」。
            #   ⇒ 结果：10-19~10-27 有 9 天覆盖塌到 1%~65%，而所有判据全绿（C7 看水位、
            #     C3 看整天存量、C15 比两层一致 ⇒ 一致地缺 = 假绿）。见 C16 判据。
            #
            # 本步做什么：跑 `加密覆盖自愈.py`（本批新增），它
            #   ① 用 **C16 同一口径**（近 N 天 × 8 档 + 4 统计族 vs `symbol_meta`）找缺的 (档,日)；
            #   ② 对 kline 缺项优先走 **vision 静态站**（不占 API weight，可补任何历史）；
            #      统计族走 REST `--force-days`（30 天墙内才可补，过窗的登记缺口账本）；
            #   ③ **只补原始层**，落地留给下一步的 n0/n1（三层架构：不在本步写库）。
            #
            # 依赖：硬依赖 `n0`（要让"本夜已落的新数据"先就位，避免重复取）；**不依赖 n1**
            #   （补数写完原始层后，下一夜的 n0/n1 自会把它落进库 —— 当晚再跑一遍 n0/n1
            #    会让本 phase 超时；滚动推进本来就是设计）。
            # 预算：step 超时 900s（vision 下载 10 线程实测 ~19 分钟/9 天，故本步是"尽力而为"，
            #   取不完留下一夜；`--max-days` 控制单轮最多处理几天，防止吃满整轮）。
            # 🔴 **2026-10-30 容量实测后上调**（开发模式，**变严不是放宽**）：
            #    · 实测 vision 下载 **0.064 s/文件**（12 线程；80 文件含 1m 档用 5.1s）
            #      ⇒ 全市场一天 8 档 = 528×8 = **4,224 文件 ≈ 270s**；
            #    · 原 `--budget 780` ⇒ 只装得下 **2 天**，而 `--max-days 3` 要 810s
            #      ⇒ **永远差一天**（n2b 的待补清单只增不减）；
            #    · c1 实测每轮 `未跑(预算)` = **261~2,208（今天 15 轮没有一轮是 0）**
            #      ⇒ 缺口是结构性的，vision 回填是唯一能兜住它的通道，不能让它饿着。
            #    ⇒ 780→**1200**（装 4 天）、900→**1200**；⑬h 求和 8,860 ≤ 10,260 ✓。
            ("n2b", "加密覆盖缺口自愈（C16 口径 → vision/REST 补原始层，滚动）",
             P("质检", "加密覆盖自愈.py") + ["--max-days", "7", "--budget", "1200"],
             ["n0"], False, 1200),
            # ── n2c：**事实层自愈**（2026-10-30 新增，老板批准）
            #
            # 为什么必须有这一步（实测规模，不是推测）：
            #   C3 的四类归因里有一类 `fact_stale` —— 该 (标的,档,日) 的**原始层载荷根数 > 库内根数**
            #   ⇒ 数据其实取到了，只是**事实层没重做**（AGENTS 踩过的坑④）。实测 `2026-10-18`
            #   **一个日子就有 224 个**这样的单元（原始层三种形态都 6 根、事实层只 3~5 根）；
            #   重做 7 档后立刻 `[(6, 525)]` 全齐。
            #   在此之前 C3 只**指出**哪几天要重做（给命令），**没人跑** ⇒ 缺口一直躺着。
            #
            # 四条安全边界（写死在 `加密事实层自愈.py` 里，不靠调用方自觉）：
            #   ① 只处理 `fact_stale`（证据 = 原始层载荷 > 库）；`baseline_only`/`raw_missing`/`source_half` 一律不碰；
            #   ② **重做后核对"根数不许变少"** —— 直接防 2026-10-30 那次事故（原始层缺分片时
            #      `--from-raw` 不写、`--load-day` 整档 DELETE 把基线一起删掉）；
            #   ③ 单轮预算 600s + 最多 3 天；
            #   ④ 默认 dry-run，本链显式 `--apply`。
            # 依赖：**不硬依赖 n0**（它自己会 `--from-raw`；原始层也缺时什么都不写、安全判据照跑）。
            # 预算：step 超时 900s（实测单天 266s ⇒ 够 3 天）；⑬h 求和 9,760 ≤ 10,260 ✓。
            ("n2c", "加密事实层自愈（C3 fact_stale → 重做 + 重载，带安全判据）",
             P("质检", "加密事实层自愈.py") + ["--apply", "--max-days", "3", "--budget", "600"],
             [], False, 900),
            # n3 加密质检（读 lake）—— 放在入库之后才看得见新数据。
            # 🔴 依赖必须是**软依赖**（`~n1`）：旧口径 `deps=["c1"]` 时 c1 只要 rc≠0，
            #    c2 就被记 `skipped(上游失败 c1)` —— 2026-10-19 实测 **15/15 轮一次都没真跑过**。
            #    质检是**读者**：上游"部分完成/部分失败"正是最该看现场的时候，跳过它 = 把判据关掉。
            # 🔴 2026-10-30：n3 加软依赖 `~n2c` —— 否则质检在"事实层自愈"之前跑，
            #    看到的还是旧现场（与当年 c2 依赖 c1 那次同型：上游一红质检就被 skip）。
            # 🔴 2026-10-31（02:10 质检轮实测，本项为**修 bug**不是放宽）：步超时 300s **短于判据本身耗时** ——
            #   单独跑 `加密质检.py` 实测 **306.9s**（逐项：c2_unique 246s 占 80%，c3_continuity 19s，
            #   c3_台账扫描 11s，其余 ≤10s），而 n3 的超时是 300s ⇒ **每晚必 rc=124**（超时被杀、
            #   输出丢弃 ⇒ 判据结论根本没落盘，台账里只剩一行"超时"）。超时不会让判据更快，只会制造假失败。
            #   300 → 600（⑬h 复核：合计 10,060s ≤ 11,400×90% = 10,260s ✓）。
            #   根治方向 = 给 c2_unique 做性能（246s），属独立议题，**不许用超时掩盖**。
            ("n3", "加密质检（离线）", Q("加密质检.py"), ["~n1", "~n2c"], False, 600),
            # ── n4：lake 生命周期维护（lead 2026-10-28 要求挂进日更收尾）
            #    🔴 **为什么必须常驻**：dev-rebuild 实测「单单元成本随文件数上升」
            #    （1m 单月 17.9s@3 文件 → 66~73s@255 文件）⇒ 不常驻 expire/cleanup，文件数会再涨、
            #    入库会再慢，形成正反馈。`--maintain` = `expire_snapshots` + `cleanup_old_files`（幂等）。
            #    非关键步：维护失败不该把当天入库判成失败（但它自己红了照样进 failed_any）。
            #    ⚠️ **critical=True**（lead 2026-10-28 明确要求）：维护失败必须让整轮红 ——
            #    「文件数判据有、常驻 expire 没挂」这条债的判据就是"维护真的在跑且有效"，
            #    非关键步会让它红成静默 WARN。代价：维护撞锁时当晚整轮 FAIL（比 silently 不修好）。
            ("n4", "加密 lake 维护（expire + cleanup，防文件数正反馈）",
             P("落地", "加密重建.py") + ["--maintain"], ["~n1"], True, 900),
        ]
    if phase == "cryptobatch":
        # 🔴 **2026-10-31 老板令（原话）**：「我不想要每小时日更了。……有没有办法在一个集中的
        #    时间点，统一拉取这一天所有的数据？拉取完存入原始层之后，再进行事实层和业务层的更新。」
        #
        # **为什么这样更稳（实测数字，不是偏好）**：
        #   · 每小时链每轮只转 2 档 + `--budget 400` ⇒ 实测每轮 `未跑(预算)` 82~2,336 个单元，
        #     覆盖率靠运气：10-28 齐 522 / **10-29 只有 155~216** / **10-30 只有 200~215**；
        #   · 整日全档一次拉：522 标的 × 8 档 ≈ 4,176 请求 × 0.69s ≈ **48 分钟**（确定性），
        #     加统计族约 70 分钟 ⇒ 一个窗口跑完，不再有"这轮没轮到 / 预算切在标的中途"。
        #   · 时点 = **UTC 日刚收线之后**（北京 08:30 = UTC 00:30；2026-11-12 前为 08:15）⇒ 昨天(UTC) 的分片全是
        #     已收线（非 partial），回放侧不会 fail-closed。
        #
        # 🔴 顺序 = 「七步入库顺序」的机械版（**缺一步就卡**，2026-10-31 实测）：
        #    b0 取数落原始层 → b1 事实层 → b2 期望清单 → b3 day_source → b4 入库
        #    → b5 归档源 → b6 覆盖自愈 → b7 事实层自愈 → b8 质检 → b9 维护
        #    漏 b3 的后果：`--load-day` 直接 `B1 质量标记缺失（day_source 对不上）`；
        #    漏 b2 的后果：b3 用的还是旧期望清单 ⇒ 新日**根本不进台账**（10-31 实测踩到）。
        _bd = crypto_batch_day()
        _ALLF = "1m,5m,15m,30m,1h,4h,8h,1d"
        return _crypto_batch_steps()
    if phase == "futures":
        return [
            ("f1", "期货日更", P("落地", "期货日更.py"), [], True, 1800),
            ("f2", "期货质检", Q("期货质检.py"), ["f1"], True, 600),
            ("f3", "原始层质检", Q("原始层质检.py"), ["f1"], False, 1200),
        ]
    if phase == "research":
        # 🔴 2026-10-22（质检夜修，实测）：r2 原先只算 `--date today`，而 r1 `--补漏` 会**重跑历史日子**、
        #    改写那天的 md 状态（`md_ok/md_empty` 是派生表 `rep_daily_stats` 的列）⇒ 那天派生过时，
        #    研报质检 R5「派生 vs 重算（最近 5 日）」必红。实测 10-21：源侧撤稿 1 篇 + 补漏重跑正文后，
        #    `rep_daily_stats` / `rep_org_daily` / `rep_theme_daily` 三表全不一致（R5 FAIL 3）。
        #    ⇒ 改为**重算最近 7 天**（R5 窗口 5 天 + 2 天余量），幂等、实测 ~1.3s/日。
        _r2_start = (datetime.strptime(today, "%Y-%m-%d").date() - timedelta(days=6)).isoformat()
        return [
            ("r1", "研报日更（含补漏）", P("落地", "研报日更.py") + ["--补漏"], [], True, 2400),
            # `~r1` = **软依赖**（2026-10-15 质检夜修，IMP-20261014-07）：r1 只要**执行过**就放行
            #   （rc 不论）。起因：r1 的"**部分失败**"（78 篇里 3 篇 PDF 抽取失败 ⇒ rc=1）被当成
            #   **整步失败** ⇒ r2/r3 整段跳过 ⇒ **当天研报派生表与质检结果都缺**（10-13/14/15 连续复发，
            #   每次都靠手工补跑 r2+r3）。整轮仍 FAIL（r1 的 critical 不变）⇒ 失败可见，只是不再连累下游。
            ("r2", "研报汇总（今日 + 补漏窗口 7 天）",
             P("落地", "研报汇总.py") + ["--start", _r2_start, "--end", today], ["~r1"], True, 900),
            ("r3", "研报质检", Q("研报质检.py"), ["r2"], False, 600),
            # 🔴 2026-10-22：把「因子对拍 --full 从不执行」这个**孤儿判据**接上自动保鲜
            #   （已知陷阱「模块写了、没人调用」里唯一还没解除的那条）。
            #   口径：`--full-if-stale 10` ⇒ 交付档台账 ≤10 天就**秒退**（0.1s），陈旧才真跑
            #   全区间（2022~2026 + 300 只）。这样"台账新鲜度"这条判据不再靠人记得去跑。
            #   非关键步：它红了不该挡住研报派生，但 `rc != 0` 照旧进 `failed_any` ⇒ 整轮 FAIL 可见。
            #   实测：2026-10-22 首次调用真跑了全区间并 PASS（`ic_max_abs_diff` 5e-11）。
            ("r4", "因子全区间对拍（陈旧才跑）",
             Q("因子对拍.py") + ["--full-if-stale", "10"], [], False, 3600),
        ]
    if phase == "rawbackfill":
        return [
            # 🔴 2026-10-15 质检夜修：**必须给脚本传预算**，否则它必然超时。
            #    实测：03:30 那次 rc=124（>3600s）。根因不是脚本坏 —— 是**参数不匹配**：
            #    脚本缺省按 `原始层规则.LIMITS` 逐域取预算（crypto 3300 + ann 3600 + …= 13,600s）
            #    ⇒ 编排器先到点杀它。当时传 `--timeout 400`（每域 400s，8×400=3200 < 3600）。
            #
            # 🔴 2026-11-08（**b1 三域连续 24 晚 rc=-9 的根因修**）：
            #   "一刀切每域 400s"对三个域**结构上必然 -9**（台账 2026-10-16~11-08 rc 全 1）：
            #     · `ann` 的 7 天窗口每晚整窗重抓（`公告日更.py` 窗口模式**没有**"已 ok 就跳过"），
            #       实测 **160 页 × 2.58s = 413s > 400s** ⇒ 每晚死在窗口中途、**总是从最老的一天
            #       开始**（`公告日更.py:1811` 的 `for d in days:` 按日升序）⇒ 最新 2~3 天永远走不到。
            #       代价是**周末公告的延迟一直压不下去**：`daily-ingest` 的 cron 是 `0 17 * * 1-5`
            #       （**只在周一~周五排槽**，见 `tasks.json`；周六/周日**没有到期槽位，是设计**）⇒
            #       周末公告照发（2026-11-07 周六实测 1095 条）但要等下周一 17:00 的 ingest 才入库
            #       （实测 10-24 六→10-26 一 17:43、10-31 六→11-02 一 17:24，延迟 ~2.4 天）。
            #       **b1 这个日历窗口是唯一能缩短它的通道** —— `--补漏` 兜不住（它只挑账本
            #       `partial/fail`，而"整日无记录"的日子一行都没有）；RW-1 也看不见（它的
            #       `want_days` 来自湖内已有日子）⇒ 400s 让它**从未缩短过**（11-07 那次拖到本文件
            #       修好后的手工补跑才入库，~1.4 天）。⚠️ **别读成"调度器漏跑"** —— 归因与定级见
            #       `工作区\缺陷单\20261108-06\缺陷单.md`（初版曾错判为漏跑，2026-11-08 已更正）。
            #     · `crypto` 三条命令 `timeout_s` 和 = 3250s 被 400 覆盖 ⇒ 后两条从来没跑过；
            #       且本脚本给它加了 `--force-days`（最近 30 天全量 ≈ 47,070 单元 ≈ 32,000s/轮）
            #       ⇒ 物理上永远做不完（实测当前缺口 0，纯空转）。
            #     · `pool` 落地那条 `timeout_s=300` 每晚吃满（源侧存量 ~2200 条、本地 655 条
            #       ⇒ 剩 ~1545 条 × 14.3s/份 ≈ 6.1 小时/晚）⇒ 该域永远 -9（缺口本身是 0：补落跑完）。
            #   ⇒ 改成 `--budget-total 2900`：**全局墙钟 2900s + 每域上限表**
            #     （`补拉原始层.NIGHTLY_BUDGET_S`：ann 900 / 其余按实测最大耗时×1.3，crypto 刻意保持 400）。
            #     最坏耗时 = min(各域上限之和 3010s, 2900 + 后面域里最大上限 400s) = **3010s < 步超时 3600s**
            #     （`补拉原始层 --self-test` ⑨ 现场读本行的 2900 再判红，改这里不改表就红），
            #     03:30 起跑 ⇒ 最迟 **04:20** 收工，与 08:30 的 crypto-batch 不重叠、不抢锁。
            #     ⚠️ 判据一个字没动（RW-1~RW-5 / ACCEPT_RC / "-9 不是成功" 全保留）。
            #
            # 🔴 2026-10-29（DEF-20261029-05 R4）那条结论要**更正一处**：原文写"加密的缺口自愈在
            #    `cryptonight`（23:00）的 n2b 步" —— 自 2026-11-03 起 `cryptonight` **没有调度载体**
            #    （`tasks.json` 只有 `crypto-batch` 08:30 + 11:15/15:15 的 `crypto` 重试），加密的
            #    缺口自愈实际由 **cryptobatch 的 b6**（`加密覆盖自愈 --max-days 1 --budget 300`；
            #    2026-11-13 DEF-20261112-09 §5-B 起：7 天扫窗口不变、单轮 1 天、预算 300s —— 受控实测
            #    REST 统计族 ≈183s/(数据集×日)，单日 4 族 ≈732s ⇒ 300s **只推进不收口**，欠账顺延次日；
            #    旧值 3 天/1150s 在 11-12 的 8,265.9s 前置开销下已无意义）
            #    与 **b7**（`加密事实层自愈 --apply --max-days 3 --budget 600`）承担。
            #    本步仍给 crypto 400s（30 天窗口的兜底），但**不放大**：3250s 装不进 3600s 步超时。
            ("b1", "原始层补拉", [PY, str(ROOT / "scripts" / "v2" / "补拉原始层.py"),
                                  "--budget-total", "2900"], [], False, 3600),
            # 🔴 2026-12-02 加（**DEF-20261202-08**）：⑧d 公告事件派生**紧随 b1 之后**跑。
            #   病灶：8d 的输入是 `ann_master`，而 `b1` 的 ann 补拉会在**任何一天**把它推进
            #   （实测 2026-11-28 03:44 把 11-27 的公告补进库），旧表里 8d 只在工作日 17:00 的
            #   ingest 族 ⇒ 这次推进要等**下一个工作日 17:00** 才被消费（周末最长 ~72h）⇒
            #   fin 的公告投影长期落后 ann_master（11-29 A5 判红就是这一族）。
            #   为什么不挂 derive 族（≤15h）：③a 钉着「ingest/derive 不重复归属（除 0）」，重复归属
            #   会让同一个非幂等步在两族各跑一次；而 b1d 与"推进 ann_master 的那一步"**同轮相邻**，
            #   窗口压到分钟级且不动两族归属。
            #   ⚠️ deps 用**软依赖 `~b1`**：b1 是"尽力补"，实测常年 rc=1（etf 挑战页 / pool 预算
            #   用尽），硬依赖会让本步每晚 skipped —— 那正是要修的"推进了却没人消费"。
            #   `crit=False`：投影失败不该把整轮 verdict 打成 FAIL（8d 自己的 coverage_gap 会红，
            #   且 A5 会在门禁里看见），与 b2/b3/b4 同档。
            #   成本：8d 幂等，实测增量 1.4~4.4s（全窗重投影 100s 级，属异常路径）。
            #   ⚠️ 超时只能给 150s：㉖g 钉着「等待 2400s + 各步超时之和 ≤ 5h（03:30 起 < 08:30 的
            #   加密日批）」，本步加入前该和已到 17,820s、余量仅 180s ⇒ 900s 会把 ㉖g 打红。
            #   150s = 增量实测的 34 倍、全窗重投影的 1.5 倍；真超时记 rc=124 进台账（crit=False，
            #   不会静默 —— 8d 的 coverage_gap 与门禁 A5 都会看见）。
            ("b1d", "⑧d 公告事件派生（b1 推进 ann_master 后立刻投影）",
             P("落地", "公告事件派生.py"), ["~b1"], False, 150),
            # 🔴 2026-11-03（**DEF-20261103-03**）：`b2` 由**硬依赖 b1** 改 **软依赖 `~b1`**。
            #   实测病灶：b1（补拉）连续 12 晚 rc=1（etf 源侧挑战页 + pool 预算用尽）⇒ b2 每晚
            #   `skipped(上游失败 b1)` ⇒ **原始层质检（RW-1 覆盖 / RW-2 逐字节 sha256 / RW-3 新鲜度 /
            #   RW-4 缺口账本）在夜间无人值守链路上一次都没执行过**，而原始层是"业务层可重建"的
            #   **唯一来源**。b2 验的是"原始层**现在**覆盖如何"，与"这一轮补拉成功与否"是两件事：
            #   补拉失败时更需要知道"缺了多少"（这正是 b2 要回答的）。
            #   ⚠️ 判据本身**一个字没动**（RW-1~RW-4 全保留）；b1 的失败照样进 `failed`（整轮仍 FAIL）。
            ("b2", "原始层质检", Q("原始层质检.py"), ["~b1"], False, 1200),
            # 🔴 2026-10-18（A-02）：补拉/质检都在看**数据**，这条看**代码** ——
            #    「取源的脚本有没有落原始层」。原判据 `RAW_USE` 是裸词正则，会被**注释里的
            #    "原始层"** 命中 ⇒ `ETF日更.py` 只于注释提过该词就被判 `has_raw=True`、
            #    **假绿**（这正是 A-02「ETF 整链不落原始层」长期存活的原因之一）。
            #    已收严为代码形态 + 剥注释 + 覆盖三种落盘机制（直连 / `_原始层助手` / `raw_domain=`）；
            #    静态检查 0.05s，放进补拉族每晚跑一次，防止有人新增取源却不接原始层。
            # 🔴 2026-11-29（10:00 轮）：`b3` 由**硬依赖 b2** 改 **软依赖 `~b2`**。
            #   现场：`b2` 因 RW-4 的**证据档口径不一致**连续红（`cover-weak` 被算"已修复"，
            #   而 `--prune-ledger` 按 `PRUNE_MIN_LEVELS` 只摘 `bytes-cover`/`dir-file` ⇒ 谁也摘不掉），
            #   却连带把 b3 **整段跳过 5 晚**（11-12 / 11-20 / 11-27 / 11-28 / 11-29）。
            #   b3 是**代码侧静态检查**（取源脚本有没有落原始层），与 b2 的数据判读结果无关：
            #   b2 红时它照样该跑。改软依赖后整轮 verdict 仍由 b2 的 critical 决定（可见性不变），
            #   只是不再连累这条检查。⚠️ b2 的判据一个字没动。
            ("b3", "原始层接入（代码侧）", Q("原始层接入.py"), ["~b2"], False, 300),
            # 🔴 2026-10-19 新增（**"常态化运维"的结构性缺口**）：**全项目门禁进机械链**。
            #
            # 起因：门禁 61 域**只由 DSH 23:00 那次 LLM 会话触发** —— 会话没跑 / 机器没开 /
            #   任务失败，**没有任何第二个人知道**（`日更机械.py --plan` 里 23:00 那行是 DSH）。
            #   判据再全，触发链断了就等于没有。老板 2026-10-19 明确要"常态化运维管理"。
            #
            # 为什么挂在 `rawbackfill`（03:30）而不是新注册一个任务：
            #   ① 这个 phase 已经是**注册好的 Windows 任务**（S4U，需提权才能新建）；
            #   ② 它持的是**万能锁 `global`** ⇒ 与所有域互斥，不会与日更/加密/研报抢库；
            #   ③ 03:30 之后夜间写方基本结束，门禁跑的是"一夜之后的最终状态"，最接近日更收尾；
            #   ④ 补拉是真跑（前面 b1~b3 查的正是**数据与代码**），门禁跟着跑一次**同一份现场**。
            #
            # ⚠️ `critical=False`（**故意**）：门禁 rc=1 表示"**有域红**"，而那正是我们要**看见**
            #   的东西 —— 把它当 critical 会让"某域真红"这晚被记成**整轮 FAIL**，
            #   与"机械层自己坏了"混成一种形态（`summarize()` 只看 critical 步决定 verdict）。
            #   门禁结果本身有台账（`_LOG.run` rc + 逐域 `gate.domain` 事件），
            #   03:00 复盘与 23:00 质检读得到 ⇒ **不靠这一行的 rc 传话**。
            # 🔴 2026-11-03（REQ-20261103-06）：门禁入口改成「无旗标 ⇒ 拒绝」——
            #   **无人值守脚本必须显式给档位**，否则这一夜门禁会 rc=2 静默不跑（正是老板怕的形态）。
            #   本步语义 = 交付/验收档的**全量**（收尾判据要看全部域）⇒ 显式 `--full --yes`：
            #   `--yes` 是无人值守场景下唯一合法的全量确认凭据（非 tty 下没有它一律拒绝）。
            # 🔴 2026-11-05（DEF-20261103-09）：步超时 2400 → **`GATE_BUDGET_S`（实测 p95 × 1.2，
            #   向上取整到分钟；2026-11-12 起 = 5520s）**。原 2400s **低于当时实测 p50（2541.4s）**
            #   ⇒ 11-03 / 11-04 两晚 rc=124、elapsed 打满 2400.0s（后半程的域一个都没跑）。
            #   2026-11-12 复测：四轮全量 4155.2~4552.5s ⇒ 5520 才真正装得下一整轮。
            #   ⚠️ **不许**改成 `--dev`/跳域来"解决超时"——那是假绿；档位仍由 ㉕b 钉死全量。
            # 🔴 2026-11-08：加 `--wait-lock GATE_LOCK_WAIT_S`（420s）。现场：03:30 起跑时恰有
            #   别的会话在跑 `门禁.py --affect` ⇒ b4 **0.3 秒** rc=4 收场，台账 `failed=['b1','b4']`
            #   把"一个域都没跑"记成"跑过且红"。等锁机制见 `GATE_LOCK_WAIT_S` 段注释；
            #   步超时同步改成 `GATE_BUDGET_S + GATE_LOCK_WAIT_S`（**等锁不许挤掉跑域的预算**：
            #   否则等到锁只剩 2880s，而 11-06 实测整轮 3224.1s 会被砍成 rc=124）。判据 = ㉕f。
            # 🔴 2026-11-12（老板拍 C）：再加 `--reuse-today`。现场：今晚 **4 轮全量门禁 / 4.8 小时**
            #   （00:58 会话自发、02:13 幕僚轮、03:29 会话接力、09:25 合并轮），四轮全量里没有一轮是
            #   b4 自己要的；b4 再加一轮纯属第五遍。⇒ 今天已有「含数据水位域、已 finish、≥40 域、
            #   start 晚于最后一次 ingest|derive」的全量档时，b4 只**当场重跑「数据水位（九域）」**
            #   （13s，覆盖 b1~b3 的原始层增量），其余域复用那轮读数（rc 原样透传、红域逐条列出）。
            #   口径：**只认显式旗标**，不是默认行为；复用不到就照常全量跑（fail-closed）。
            ("b4", "全项目门禁（收尾判据）",
             Q("门禁.py") + ["--full", "--yes", "--wait-lock", str(GATE_LOCK_WAIT_S),
                             "--reuse-today"],
             ["b3"], False, GATE_BUDGET_S + GATE_LOCK_WAIT_S),
        ]
    if phase == "pools":
        return [
            ("p1", "池库体检（前置）", Q("池库体检.py"), [], False, 300),
            # 🔴 `~p1` = **软依赖**（2026-10-19 质检夜修，老板当晚拍板；缺陷单 DEF-20261019-06）：
            #   旧口径 `["p1"]` ⇒ "体检说池要到期 / 调样公告原始层还差几份" 会把**修它的动作（刷新）**
            #   一起挡掉 ⇒ p2 永久 skipped、月度刷新本月 0 次；而 p1 的硬断言里**有一部分是跨日滞后**
            #   （中证调样公告由当天 17:00 的 ⑧a 才补齐，09:00 的体检看到的是旧账）。
            #   口径与 `r2←~r1` / `c1b←~c1` 一致：p1 已是非 critical，它的 rc **仍进整轮 failed**
            #   （整轮照旧 FAIL ⇒ 可见），但不再阻止刷新；刷新后 p3 复核会把"到期"消掉。
            ("p2", "刷真时点月度池（5 个）",
             [STRAT, "pool", "refresh", "b2_lowvol_800", "etf_asset", "etf_industry",
              "etf_industry_lc", "etf_liquid"], ["~p1"], True, 1800),
            # 🔴 2026-11-01 加（DEF-20261101-02 §5③）：**覆盖推进断言**。
            #   为什么必须是独立一步：p2 是 Rust 二进制 `pool refresh`，它只会说「刷新完成」——
            #   而实测（2026-11-01 02:31 / 08:56 两轮）rc=0、行数一行没变（etf_liquid 恒 21,082）、
            #   覆盖末端恒 2026-10-31，整轮却可能 PASS ⇒「脚本 rc=0 ≠ 东西真的动了」。
            #   这一步把「刷新后 coverage_end 必须 ≥ 当月末」做成**能变红的步**（rc=1 + 点名依赖），
            #   编排台账上立刻可见（原先只能靠 p1/p3 体检"顺带"红，而那两条非关键、易被当噪声）。
            #   非关键（crit=False）：它是**判据步**，与 p1/p3 同类 —— 红要看，但不该把整轮绑成
            #   "机械层自己坏了"（verdict 仍 FAIL、rc 仍 1，不会被吞）。
            ("p2c", "月度池覆盖推进断言（≥当月末）",
             [PY, str(ROOT / "scripts" / "v2" / "日更机械.py"), "--pools-coverage-assert"],
             ["p2"], False, 180),
            ("p3", "池库体检（复核）", Q("池库体检.py"), ["p2"], False, 300),
        ]
    # main（缺省）：日更十步 ⓪~⑨b —— 完整一链。
    # 🔴 **2026-10-17 老板令「异步更新」**：这一链自本轮起**可拆成两族**跑（见下方分发）——
    #    · `ingest`（拉取族，盘后 17:05）= ⓪①②③⑥⑥c⑧a⑧c：从源拉数据 → **原始层 + 事实层**
    #      （原始层要**高新鲜度** ⇒ 盘后第一时间落）；
    #    · `derive`（派生族，夜间 01:30）= ④⑤⑦⑧b⑧d⑧e⑨⑨b：**业务层**（DuckLake）的重计算，
    #      放到夜里没有别的工作时跑，不跟白天的研究/回测抢内存与 IO。
    #    两族**各自独立成 Windows 任务**（互不阻塞，各有各的写锁域）：
    #      拉取失败 ⇒ 当晚派生仍会跑（`build-biz --auto` 会按"事实层有 − import_log 缺"自愈补做）；
    #      派生失败 ⇒ 次日 ingest 照拉（原始层不因下游失败而丢数据）。
    #    · `main` 保留 = **两族都跑**（手工补链、排障、演练用）。
    steps = [
        # 🔴 2026-10-14 质检夜修：`critical` 从 True 降为 **False**。
        #    起因（实测事故）：当天第 0 步因 schtasks 查询**偶发失败**而假红（报"backup auto /
        #    review ingest 未挂载"，而几分钟后同一判据 PASS）⇒ 依赖链 fail-closed ⇒
        #    **整条 A 股主链（①分钟拉取/③因子/④入库/⑤派生/⑥指数/⑦指标/⑨快照）全被跳过**
        #    ⇒ 当天 10-14 的数据**根本没更新**，而机械层台账只显示"0 失败"。
        #    口径：**前置体检失败不该阻塞数据链** —— 数据链的正确性由各步自己的判据保证；
        #    体检的 rc 仍记进 `failed_any`（整轮照旧 FAIL ⇒ 可见，不会被吞掉）。
        # 🔴🔴 2026-11-03 质检夜修（**上面那条口径当时并没有真正落地** —— 实测复现）：
        #    `critical=False` **只影响 verdict 严重度与级联，不影响下游跳过** —— `unmet_deps()` 判
        #    `deps` 只看"上游是否在 failed 集合里"，而 `failed` 收 **rc≠0 的一切步**（见 4652 行）。
        #    实测代价（11-02 周一）：体检 ⑦ 因「A-data 加密日批」未装配判红（**与 A 股数据无关**）
        #    ⇒ `0` 步 rc=1 ⇒ `①分钟拉取/②通道巡检/③复权因子/③g/⑥指数日线` 全 `skipped(上游失败 0)`
        #    ⇒ **整个 11-02 的 A 股分钟数据一天没进库**（事实层停在 10-30，健康检查 WARN 才发现），
        #    而复权因子 / 指数日线同步停更 —— 与 10-14 那次是同一个坑，只是换了触发源。
        #    修法：把 `①` 对 `0` 的依赖改成**软依赖 `~0`** —— 这正是 `unmet_deps()` 为本场景
        #    提供的机制（先例：`research` 的 `~r1`、`pools` 的 `~p1`）。
        #    边界（不许误读成本条放宽）：**只对"体检"这一步松**；①→②③⑥ 等**数据步之间仍是硬依赖**，
        #    源全挂时下游照旧跳过、整轮照旧 FAIL。判据 = `--self-test` ③d（能变红）。
        ("0",   "前置检查（日更自动化体检）", [PY, str(ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py")], [], False, 120),
        # 🔴 2026-11-07 加（O1 台账载体修复；按 `工作区\数据运维\20261106\O1口径方案.md` 的 **A2**）：
        #   **病灶**：`质检\日志质检.py::ops_freshness` 的 O1 要求「源有新活动、台账水位跟上」
        #   （水位 = `logs\.ops_state.json` 的 `updated`，唯一写方 = `回看.py ingest`）。
        #   2026-11-03 老板拍板取消 30 分钟任务「A-data review ingest」后，文档（`日更十步.md:24`）
        #   说替代路径是「日更 ⓪d」，而 **`ingest`/`main` 两族的步骤表里根本没有这一步**
        #   （`回看`/`ingest` 在本文件零命中）⇒ 水位停在 `2026-11-05T03:02:02`，
        #   O1 滞后 25.4h → 31.2h → **47.5h(FAIL)**（越拖越红）。
        #   **成本**（实测 1571 次历史 ingest）：全部 rc=0，p50 0.5s / p95 1.1s / max 22.9s（增量）
        #   ⇒ 300s 超时 = 13 倍余量，且它不连网（只读本地会话轨迹 + PS 历史）。
        #   **为什么 `deps=[]` + `crit=False`**：它属**运维步**，一天不采只影响台账新鲜度，
        #   绝不许把 A 股数据链绑死。⚠️ 只写 `crit=False` **不够** —— 2026-11-03 实测过：
        #   `unmet_deps()` 只看"上游在不在 failed"，rc≠0 的非 critical 步照样把下游全 skip
        #   ⇒ 只有 `deps=[]`（没人依赖它）才真正兑现"不连累"，这是 **③c/③d 同族的接线口径**。
        #   **写集**：`dsh_sessions\`（会话归档）+ `logs\.ops_state.json / .ops_seen.json /
        #   .ops_ps_state.json`（水位与去重）—— **不碰任何 DuckLake** ⇒ 不进 `WRITERS`（写方卫兵）、
        #   也不需要在 `STEP_WRITES` 里声明（那张表只管 md_tools 步）。
        #   **进 main 的方式 = 同一张 `steps` 表**（下面按 id 投影）⇒ 与自检 ③c
        #   「`ingest ∪ derive` 恰好等于 `main`」天然一致（新增 id 同时进 `_DERIVE_IDS`）。
        # 🔴 **为什么挂 `derive` 族而不是 `ingest` 族**（偏离 `O1口径方案.md` A2 的族选择，实测依据）：
        #   ① `ingest` 的载体 cron = **`0 17 * * 1-5`（仅工作日）**，而 O1 判据是 **24h**；
        #      周末**确有会话活动**（`_ops_state.json` 实测：2026-10-31 六 26 个、11-01 日 26 个、
        #      11-07 六 8 个）⇒ 挂 ingest 的话，周五 17:00 → 周一 17:00 **72h 无水印推进**
        #      ⇒ **每个周末都必然 FAIL**（正是"常红判据 = 训练人忽略告警"那个反模式）。
        #   ② 02:10 每日质检窗口：`derive-0130` 刚跑完 ⇒ 滞后 ≈0.7h **PASS**；
        #      若挂 17:00 的 ingest ⇒ 滞后 9.2h ⇒ **每天 WARN**（不是 FAIL，但同样会被读成噪声）。
        #   ③ `derive` 族有 **`30 1 * * *` + `30 18 * * *` 两个每日触发点（7/7）**，
        #      且**不新增/变更任何任务**（红线：日更载体已迁 DSH 插件、不退回 Windows）。
        #   ⇒ 族选择只影响**谁跑它**，不影响判据强度；`--phase main` 手工轮照样含它。
        ("0d",  "⓪d 会话回看归档（O1 台账水位；--source all）",
         [PY, str(ROOT / "scripts" / "v2" / "回看.py"), "ingest", "--source", "all"], [], False, 300),
        ("1",   "①分钟切片拉取", P("落地", "分钟腾讯日更.py"), ["~0"], True, 3600),
        ("2",   "②通道巡检", [PY, str(ROOT / "scripts" / "v2" / "质检" / "通道巡检.py")], ["1"], False, 300),
        ("3",   "③复权因子", P("落地", "复权因子xdxr.py"), ["1"], True, 1800),
        # 🔴 2026-10-18（A-01）：③ 之后**立刻**做「因子跳变 × 事件表」逐日对账。
        #    为什么必须进链、且紧跟 ③：
        #      · ③ 的 `mode_extend` 现在**同时**落因子和事件（原先 `--落地事件` 不在管线里，
        #        事件表只在人手工跑时才前进 ⇒ 实测缺口 66 起，而旧判据 `--factor-scan` 对它们 **0/66 全盲**）；
        #      · 对账查询本体 **0.04s**（按 trade_date 下推剪枝），成本可忽略；
        #      · 判据原先只在「门禁」里 ⇒ **不跑门禁的那天就没人看** ⇒ 现在让它当天晚上就红。
        ("3g",  "③门禁 xdxr 对账", [PY, str(ROOT / "scripts" / "v2" / "质检" / "落地前门禁.py"),
                                    "--xdxr-reconcile"], ["3"], False, 600),
        ("4",   "④复权入库 build-biz", [MDT, "build-biz", "--auto"], ["3"], True, 1800),
        ("5",   "⑤派生频率落地", P("落地", "派生频率落地.py"), ["4"], True, 1800),
        ("5g",  "⑤门禁 T5", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T5", "--no-archive"], ["5"], True, 600),
        ("6",   "⑥指数日线", P("落地", "指数日线腾讯.py"), ["1"], False, 900),
        # ⚠️ ⑥b 加密**已移出 main**（2026-10-14）：它现在独立成 `--phase crypto` + 每小时 Windows 任务
        #    （老板要求"频率快一点"）。留在 main 里会变成"两处各跑一遍"= 并发写同一 lake。
        ("6c",  "⑥c ETF 日线", P("落地", "ETF日更.py"), [], False, 1200),
        # 🔴 2026-10-30 加：东财数据中心六族（两融/龙虎榜/大宗/估值/解禁/户数/分红）
        #    **为什么必须进日更链**：这六族此前**没有任何日常载体** —— 只有 03:30 的
        #    `补拉原始层.py` 会顺带跑一次，而实测（10-26/27/28 台账 + 10-30 复核）
        #    那一轮每晚都是 "etf/fut 真失败 + 3 个域预算耗尽" ⇒ **eastmoney 永远排在后面轮不到**
        #    ⇒ `em_margin` 连续 2 个交易日空批（东财质检 FAIL 1），10-29 整日七个数据集**一个都没落**。
        #    **为什么放 17:00 而不是 03:30**：脚本对"请求日取空"有 `_day_candidates` 自动回退上一交易日
        #    （`--no-auto-prev` 才关），而两融/龙虎榜是 **T+1 发布** ⇒ 17:00 请求 D 日会自动落到 D-1，
        #    正好拿到昨天收盘后发布的那批 ⇒ **当天必有一份新数据、且绝不会"连续两个交易日空批"**。
        #    **为什么不进 derive**：`ingest ∪ derive` 的去重判据（自检 ③c）只允许 "0" 重复归属；
        #    而 17:00 这一趟已经够覆盖（01:30 再跑一遍拿到的是同一天），没必要把派生族弄脏。
        #    ⚠️ 非关键步（crit=False）：源侧抽风只让整轮记 FAIL 的**一行**，不拖垮 ④⑤⑦ 主链。
        #    🔴 **必须带 `--date`**：`东财落地.py` 无 `--date/--start` 直接 `bad_args` rc=2
        #    （2026-10-30 02:29 首跑实测踩到 —— 空跑一轮、台账记 FAIL）。用 `{day}` 占位符
        #    = **执行时**解析的事实层最新交易日（17:00 时 = 当天）⇒ 与 ①⑦ 同一口径；
        #    脚本内部 `_day_candidates` 再回退到上一交易日拿 T+1 发布的两融。
        ("6d",  "⑥d 东财数据中心六族",
         P("落地", "东财落地.py") + ["--date", "{day}"], [], False, 1200),
        # 🔴 2026-12-06 加（**DEF-20261205-01 阶段 A 挂链**；老板 2026-12-05「TradFi 加进日更」）：
        #    TradFi 永续（币安 U 本位：美股/港股/商品/外汇）是**新域 `tradfi`（第 10 个 lake）**，
        #    落地 CLI = `落地\TradFi日更.py`，默认命令 = 元数据快照 + 最近 7 天日线（raw→fact→lake）。
        #    **为什么挂 ingest 而不是 derive**：
        #      · 它是**取数 + 落地**（原始层 raw/tradfi → 事实层 fact/tradfi → ducklake_tradfi），
        #        与 ⑥/⑥c/⑥d 同族；derive 是"从已在库的数据算派生"，语义不符。
        #      · 默认命令自带 **7 天回看窗口**（`--days 7`）⇒ 周末不跑**也不会漏日**：周一 17:00
        #        那轮会把周六/周日一起补齐（不像 O1 水位那样要求 24h 推进，故不适用 ⓪d 的族选择理由）。
        #    **预算**：ingest 族**没有共享时间池**（每步只有自己的 timeout）⇒ 本步不占别人墙钟；
        #      900s 的余量口径见下方 ⑬t-tradfi 自检（plan 实测 504 请求、默认 pause 0.02）。
        #    **依赖 `deps=[]`**：只写自己的 lake（独立 catalog.db），不读 A 股/加密任何库，
        #      与 crypto 写锁无关（不调用 `加密日更.py` / `_cryptosrc` 的写链）。
        #    **失败不阻塞主链**：`crit=False` + `deps=[]`（同 ⓪d / ③c 口径：只写 crit=False 不够，
        #      得没人依赖它才真正不连累）；失败在台账 `steps[]` 里点名（state=fail + tail），不静默。
        ("6e",  "⑥e TradFi 永续日更（ducklake_tradfi · 阶段 A 元数据+日线）",
         P("落地", "TradFi日更.py"), [], False, 900),
        # 🔴 2026-12-01（DEF-20261112-10 ①，重签后）：`5g` 只是**软依赖 `~5g`** —— ⑤门禁 T5 红了，
        #    ⑦指标仍按自己的前置（⑤派生数据）执行。**清单里仍保留 5g、顺序不变**，不违反 §7 的
        #    `❌ 7 deps ["5g"]→["5"]` 禁令（那条禁的是把门禁换成数据步 5，不是禁止软化）。
        #    「不并发」有两条代码级依据：① 相位内执行器**严格串行**（5g 跑完才轮到 7）；
        #    ② `main/ingest/derive` 同持 `ashare` 锁键（`PHASE_LOCK`）⇒ 跨相位进程也互斥。
        ("7",   "⑦指标 day", [MDT, "build-ind", "--freq", "day", "--date", "{day}"], ["~5g"], True, 1800),
        ("7b",  "⑦指标 30min", [MDT, "build-ind", "--freq", "30min", "--date", "{day}"], ["7"], True, 1800),
        ("7g",  "⑦门禁 T6", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T6", "--no-archive"], ["7"], True, 600),
        ("8a",  "⑧财务免费源日更", P("落地", "财务免费源日更.py"), [], False, 2400),
        # 🔴 2026-11-18 加（DEF-20261110-88 · 走「接线」而不是「改文档成手工」）：
        #   病灶：`财务视图重铸.py` docstring 自述「在役入口 = `财务免费源日更.py` 的
        #   『重建视图』开关（**挂日更链**）」，而 8a 的 argv 里**没有**这个旗标 ⇒
        #   **九张财务视图的年集合没有任何日常重铸载体**；唯一判据 `财务质检.py::T6`
        #   （视图年集合必须 ⊇ 事实层实际年份）只在"谁想起跑质检"那天才被看到。
        #   ⚠️ 为什么**不能**把 `--重建视图` 直接并进 8a 的 argv（本单的第一步设计，实测否掉）：
        #     它在 `财务免费源日更.py:699` 是**互斥的 rebuild-only 模式**（`:907-929` 重建完
        #     `return`，走不到 `from mootdx.affair import Affair`）⇒ 并进去 = **当天财务入库
        #     整段被跳过**，而 rc 仍是 0（静默不落数据，最坏的一种"绿"）。
        #   ⇒ 正解 = **同脚本、另一个模式的独立一步**（⑬u/⑬u-2 把这两条都钉死）。
        #   · deps `["~8a"]` 软依赖：视图重铸只读事实层目录 + 写 fin 视图，8a 入库失败不该挡它；
        #   · critical=False：重铸失败只让整轮多一行 FAIL，不拖 ⑧b/⑧e；
        #   · 超时 600s：`--dry-run` 实测 1.0s（1 个 CREATE OR REPLACE VIEW × 10 + notify_backup），
        #     留足慢盘余量（九视图只改定义、不搬数据）。
        ("8a2", "⑧财务视图重铸（v_gpcw_core + 九表视图 · 年集合 ⊇ 事实层）",
         P("落地", "财务免费源日更.py") + ["--重建视图"], ["~8a"], False, 600),
        ("8b",  "⑧财务指标工厂", P("落地", "财务指标工厂.py"), ["8a"], False, 1800),
        ("8c",  "⑧公告日更", P("落地", "公告日更.py"), [], False, 2400),
        # 🔴 2026-11-01 加（DEF-20261031-01 · 走 A 接线，**默认关**）：
        #   病灶：`news`（快讯）在 `原始层.DOMAINS` 在册、`快讯日更.py` 在、它自己的 `--self-test`
        #   也在（且被 `落地回归` NW-01 跑着），但**没有任何 phase 调它、没有任何计划任务跑它**
        #   ⇒ 数据从 2026-10-13 停到 10-31（18 天）而门禁全绿（news 在原始层规则表里是显式豁免
        #   ⇒ RW-3 新鲜度覆盖不到它）⇒ 静默 18 天没人发现。这是「声明 ≠ 接线」的第二例。
        #   `--gate` 读 `_state\日更\启用_news.json`（**fail-closed**：缺文件/没签字人/过期 ⇒ 未启用）：
        #   未启用 ⇒ 打印原因 + **rc=0 跳过**（跳过不是失败，否则日更链每天多一条红）；
        #   启用 ⇒ 正常拉三源 → 原始层 + 事实层。
        #   `critical=False`：17:00 主链实测已 65 分钟量级，快讯是三源网络活 ⇒ 非关键 + 独立超时 600s。
        #   deps=[]：与本轮 A 股数据零依赖（快讯是 7×24 自然日流，不读交易日历）。
        ("8f",  "⑧f快讯日更（默认关，见 _state\\日更\\启用_news.json）",
         P("落地", "快讯日更.py") + ["--gate"], [], False, 600),
        # 🔴 2026-12-02（DEF-20261129-01）：deps 由硬 `["8c"]` 改**软 `["~8c"]`**。
        #   实测事故（11-27 周五 17:00）：8c 因「20261127 源 1197 / 入库 1194（差 3，超容差 2）」
        #   rc=1 ⇒ 8d 被 skip ⇒ fin 三表停在 11-26；周末无 ingest ⇒ 直到 11-29 才人工
        #   `--full-window` 补上（11-27/28 的 4+2 行）。
        #   8d 只读 `ann_master`（不读 8c 的返回值）：8c 失败时它仍能投影**已落行**；
        #   真缺口由 8d 自己的 `coverage_gap`（窗口内任一天无 ann_master 覆盖且非合法空天）
        #   fail-closed，`ann_master` 侧的数据缺失由 A1~A4 管 ⇒「8c 红、8d 绿」是正确形态。
        ("8d",  "⑧公告事件派生", P("落地", "公告事件派生.py"), ["~8c"], False, 900),
        # 🔴 2026-11-11 加（DEF-20261110-86 · 走 A 接线，**默认关**）：这是「声明 ≠ 接线」的第三例。
        #   病灶：`公告PDF归档.py` 在仓（`--dry-run`/`--max` 齐全），但 `日更机械.py` 与
        #   `apps\dsh_data_daily\tasks.json` 里 **"公告PDF" 命中 0 次** ⇒ 公告正文 PDF 从未被
        #   日常归档过。**实测覆盖率**（`--coverage --json`，分母 = `ann_forecast`/`ann_express`/
        #   `ann_disclosure` 里带 PDF 链接的公告 15,381 条，**不是全公告库**）：
        #   ok **303**（1.97%）、purged 1,074、pending **14,004**（近 90 天：13,595 里 ok 105 = 0.77%）
        #   ⇒ 源料层基本是空的，且此前**没有任何判据会发现它**。
        #   `--gate` 读 `_state\日更\启用_ann_pdf.json`（**fail-closed**：缺文件/坏 JSON/`enabled != true`/
        #   无 `approved_by`/`until` 过期 ⇒ 未启用）：未启用 ⇒ 打印原因 + **rc=0 跳过**
        #   （跳过不是失败，否则日更链每天多一条红）；启用 ⇒ 按日拉 PDF → markdown + 索引表。
        #   `critical=False`：PDF 是几十~上百份的慢网络活（每份 1~3s），不拖 ④⑤⑦ 主链；
        #   独立超时 600s。deps=["8d"]：分母来自 ⑧d 派生的三张投影表，必须先有事件表。
        ("8g",  "⑧g公告PDF归档（默认关，见 _state\\日更\\启用_ann_pdf.json）",
         P("落地", "公告PDF归档.py") + ["--gate"], ["8d"], False, 600),
        ("8e",  "⑧e财务时点事件", P("落地", "财务时点事件落地.py"), ["8b"], False, 900),
        # 🔴 2026-10-16（备份体系审查）：**`--no-prune`** —— 删除是慢活（实测删一份 3 万文件的快照
        #    在 G: 上要 40 分钟级），留在日更里会把这个 3600s 预算的步骤拖爆。
        #    **实证**：10-15 17:00 ⑨ 就是因 prune 拖长而 rc=3 ⇒ **⑨b 被 skipped（上游失败 9）**
        #    ⇒ crypto 的 superseded / `-delete.parquet` 文件从那时起一路堆（`crypto.snapshots` 涨到 10 万+）。
        #    现行口径：日更只打快照，删除交给「A-data backup prune」（每天 04:10，不占快照锁）。
        # 🔴 2026-10-20 老板令「G 盘备份一天一份」：⑨ 步从 `backup snapshot`（**无节流**，
        #    每跑一次就真打一份）改成 `backup auto --min-interval 1440` —— 与写方 hook 和
        #    计划任务**共用同一道节流**：锚点没变就秒退，变了才真打，一天最多一份。
        #    （`cmd_auto` 内部总是透传 `--no-prune`，所以这里不再显式写，语义与旧命令一致。）
        ("9",   "⑨整仓快照（走 auto 节流 ⇒ 一天一份）",
         [MDT, "backup", "auto", "--min-interval", "1440"], ["4", "5", "7", "8e"], False, 3600),
        ("9b",  "⑨b lake 维护", [MDT, "lake-maintain", "--key", "all"], ["9"], False, 1800),
    ]
    if phase == "main":
        return steps
    # 异步两族（2026-10-17 老板令）：按 id 取子集。**不新增步骤定义、只做投影** ——
    # 两族的依赖（如 derive 的 ④ 依赖 ingest 的 ③）在本 phase 内找不到上游 id，
    # 于是 `unmet_deps` 判它"没失败" ⇒ 依赖满足。这是**有意**的：跨族依赖靠"晚间顺序 +
    # 各步自己的幂等/自愈"保证，不靠编排器跨进程记账（跨进程记账要引入共享状态，脆）。
    want = _INGEST_IDS if phase == "ingest" else _DERIVE_IDS
    return [s for s in steps if s[0] in want]


def unmet_deps(deps: list, failed: set) -> list:
    """依赖判定：返回**未满足**的依赖列表（硬依赖里失败的那些）。

    🔴 **硬/软两档**（2026-10-15 质检夜修，IMP-20261014-07）：
      · `"X"`  = **硬依赖** —— 上游 X 失败 ⇒ 本步 `skipped`（对应**整步失败**：源全挂，下游跑了也没用）；
      · `"~X"` = **软依赖** —— 上游 X 只要**执行过**就放行，rc 不论（对应**部分失败**：
        主体成功、少数项失败 ⇒ 下游应继续，失败项另行登记）。

    起因（实测，连续 3 天复发）：`research` 的 `r1` **部分失败**（78 篇里 3 篇 PDF 抽取失败）⇒ rc=1
    ⇒ 被当成整步失败 ⇒ `r2`（派生）/`r3`（质检）整段跳过 ⇒ **当天研报派生表与质检结果都缺**
    （门禁「研报域」R5 连续判红），每次都靠手工补跑。改软依赖后整轮**仍 FAIL**（`r1` 的 critical 不变）
    ⇒ 失败可见，只是不再连累下游。
    """
    return [d for d in deps if not d.startswith("~") and d in failed]


def only_unmatched(only: set, step_ids: list) -> bool:
    """`--only` 是否**一步都不匹配**（纯函数，供自检与 main 共用同一口径）。

    🔴 2026-10-22 修已知陷阱「编排器对不匹配的 `--only` 不 fail-fast」（2026-10-14 登记、长期未修）：
    旧行为 = 不匹配 ⇒ 每一步都记 `skipped(人工)` ⇒ `summarize()` 跳过 `rc is None` ⇒
    打「结论 PASS：成功 0 / 失败 0」并 **rc=0**。那等于把"参数打错"报成"这一轮没问题"。
    现在 `main()` 用它 fail-fast 成 **bad_args rc=2**。
    """
    return bool(only) and not (set(only) & set(step_ids))


def tail_reserve_of(phase: str) -> tuple[tuple[str, ...], float]:
    """该 phase 的尾段步与预留秒数；没有登记 ⇒ `((), 0.0)`（= 行为与旧版完全一致）。"""
    return TAIL_RESERVE.get(phase, ((), 0.0))


def effective_step_timeout(tmo: float, deadline: float, now: float,
                           reserve: float, is_tail: bool) -> tuple[float, bool]:
    """尾段预留下的**实际步超时**（纯函数，`--self-test` ㉘a 钉死）。

    → `(实际超时, 是否被收窄)`：
      · 尾段步 / 没有 deadline ⇒ `(原预算, False)`；
      · 否则 `min(自身预算, max(0, deadline − now − reserve))`；
      · 被收窄 ⇒ `capped=True`（调用方据此把 `rc=124` 记成 `skipped(budget)`，
        而不是"跑过且失败"）；余量 ≤0 ⇒ 返回 0 ⇒ 调用方**不启动**该步。
    """
    if is_tail or deadline <= 0:
        return float(tmo), False
    remain = deadline - now - reserve
    if remain < float(tmo):
        return max(0.0, float(remain)), True
    return float(tmo), False


def _task_timeout_sec(task_id: str) -> float:
    """从 `apps/dsh_data_daily/tasks.json` 读该任务的 `timeoutSec`（生产调度唯一真相）。

    读不到 / 没这个 task ⇒ **0.0**（调用方据此**不启用**尾段预留 —— 宁可退回旧行为，
    也不许拿手抄的常数冒充生产值；缺值本身由 `日更自动化体检` 判）。
    """
    try:
        p = ROOT / "apps" / "dsh_data_daily" / "tasks.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        for t in doc.get("tasks") or []:
            if t.get("id") == task_id:
                return float(t.get("timeoutSec") or 0)
    except Exception:                                           # noqa: BLE001
        return 0.0
    return 0.0


def _argv_budget_flags(argv: list) -> str:
    """从 argv 里摘出**预算类参数**（人读一行；只打印，不参与任何判据）。"""
    out = []
    for i, x in enumerate(argv):
        if x in ("--budget", "--budget-per-dataset", "--budget-total", "--max-days") \
                and i + 1 < len(argv):
            out.append(f"{x} {argv[i + 1]}")
    return " · ".join(out)


def budget_summary(phase: str, steps: list, now: float | None = None) -> list[str]:
    """本 phase 的**预算摘要**（人读文本；**只打印、不新增判据**）。

    为什么要有（2026-11-13，DEF-20261112-09）：`--dry-run` 打印完步表就 `return 0`，而
    "尾段预算"那行原先只在**拿到写锁之后**才打印 ⇒ 想在 08:25~10:45 之外核对预算算术，
    只能读源码。这里把同一套函数（`tail_reserve_of` / `effective_step_timeout` /
    `_task_timeout_sec`）**照原样**再跑一遍打印出来（同一份代码路径，不另写一份算术）。

    恒等式（**由代码强制**，不是人抄的常数；算术本身 = `--self-test` ㉘a~㉘d 钉死）：
      · 非尾段：`Σ min(自身预算, max(0, D − t − R))` ≤ `D − R`（`t` = 累计用时，`D` = timeoutSec）
        ⇒ **尾段起跑时至少还剩 R 秒**；
      · 尾段：本身**不收窄**（㉘b）⇒ 尾段自己的声明和（b7/b8/b9 = 2,400s）比 R 大，
        **绝对最坏仍可越过 D** —— 这条边界必须明写（保命靠的是尾段**实测**需求 ≤ 526s，见下）；
      另：**声明步超时之和 > D 是设计**：各步自身预算是"这一步最多能花多少"，不是"总预算的分配额"
      （b0 的 7,320s 来自实测 p95 6,061.9s×1.2；按"声明和 ≤ 9000"去砍它，只会让主取数在常态日就失败）。
    """
    tails, reserve = tail_reserve_of(phase)
    if not tails:
        return []
    task_id = PHASE_TASK_ID.get(phase, "")
    total = _task_timeout_sec(task_id)
    if total <= 0:
        return [f"  预算摘要〔{phase}〕：⚠️ 读不到 tasks.json 的 `{task_id}.timeoutSec`"
                f" ⇒ 本相位**不启用**尾段预留（退回旧行为）"]
    _now = time.time() if now is None else now
    deadline = _now + total
    declared = sum(float(s[5]) for s in steps)
    declared_tail = sum(float(s[5]) for s in steps if s[0] in tails)
    out = [f"  预算摘要〔{phase}〕：任务 `{task_id}` timeoutSec={int(total)}s（真读 tasks.json）"
           f"｜声明步超时之和 {int(declared)}s"
           f"（非尾段 {int(declared - declared_tail)} + 尾段 {int(declared_tail)}）"
           f"｜尾段 {'/'.join(tails)} 预留 {int(reserve)}s"]
    t, worst, tail_t = _now, [], 0.0
    for sid, _n, argv, _d, _c, tmo in steps:
        if sid in tails and not tail_t:
            tail_t = t - _now                       # 尾段起跑时的已用时（最坏情况口径）
        eff, capped = effective_step_timeout(float(tmo), deadline, t, reserve, sid in tails)
        worst.append(f"{sid} {int(tmo)}→{int(eff)}{'*' if capped else ''}")
        t += eff
    out.append("    逐步入表（自身→实际；*=被 deadline 收窄；按每步打满算 ⇒ **最坏情况上界**，不是预测）："
               + " · ".join(worst))
    _tail_txt = "/".join(tails)
    if any(s[0] in tails for s in steps):          # `--only` 子集里没有尾段时不谎报"已用 0s"
        out.append(f"    恒等式①（A 的真正的保证）：尾段起跑时已用 {int(tail_t)}s ≤ D−R = {int(total - reserve)}s"
                   f" ⇒ **{_tail_txt} 起跑时至少还剩 {int(reserve)}s**（余量 ≤0 的非尾步直接不启动）")
    # 恒等式② 的数字**从步表里现读**（不硬编码）⇒ 改 b6 参数而忘了改文案时不会说谎
    _b6 = next((s for s in steps if s[0] == "b6"), None)
    if _b6 is not None:
        _b6a, _b6tmo = list(_b6[2]), float(_b6[5])
        _b6bg = float(_b6a[_b6a.index("--budget") + 1]) if "--budget" in _b6a else 0.0
        _b6md = _b6a[_b6a.index("--max-days") + 1] if "--max-days" in _b6a else "?"
        out.append(f"    恒等式②（B 的份额）：b6 自身预算 {int(_b6bg)}s < 步超时 {int(_b6tmo)}s"
                   f" ⇒ 到点**优雅退出 rc=1**（不被硬砍 124）；单轮最多推 {_b6md} 天"
                   f"（扫窗口不变，分批≠缩覆盖）")
    out.append(f"    ⚠️ 已知边界（不是判据）：尾段**不吃收窄**（㉘b）⇒ 声明和 {int(declared_tail)}s > R={int(reserve)}s，"
               f"绝对最坏可越过 D；保命依据是**实测** b7 12~28s + b8 290~492s + b9 3~6s ≤ 526s ≤ {int(reserve)}s"
               f"（2026-11 观测，余量 74s）")
    _bg = [f"{sid}: {_argv_budget_flags(argv)}" for sid, _n, argv, _d, _c, _t in steps
           if _argv_budget_flags(argv)]
    if _bg:
        out.append("    预算类参数：" + " ｜ ".join(_bg))
    return out


#: 台账 `tail` 默认保留行数（2026-11-03 DEF-20261103-06：原来硬编码 3 行，
#: 而「结论/❌」段常被后面的「提示明细/⚠️」段挤出 tail ⇒ 台账里只剩 WARN、看不见真因）。
TAIL_KEEP = int(os.environ.get("ADATA_STEP_TAIL_LINES") or 12)
#: 失败行特征 —— 命中即**必进** tail，**不管它在输出的第几行**（与 TAIL_KEEP 取并集）。
_FAIL_LINE = re.compile(r"✗|❌|FAIL\b|失败|Error|Traceback|超时|判读[:：]\s*(FAIL|PARTIAL)")


def step_tail(out: str, keep: int | None = None) -> list[str]:
    """把一步的完整输出压成**台账 tail**：末尾 `keep` 行 ∪ 最后 3 条失败行（按原顺序）。

    🔴 为什么不是简单的 `[-3:]`（DEF-20261103-06，2026-11-03）：
       `池库体检.py` 的输出顺序是「## 结论（含 ❌ 硬断言）→ ## 提示（34 条 ⚠️）」——
       取末尾 3 行全是 ⚠️，于是台账里 `p1/p3` 显示 `rc=1` 却**看不出为什么红**，
       排障必须重跑一遍。判据的"可见性"必须靠**内容**保证，不能靠"失败恰好在最后几行"。
    """
    keep = TAIL_KEEP if keep is None else int(keep)
    lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    if not lines:
        return []
    picked = set(range(max(0, len(lines) - keep), len(lines))) if keep > 0 else set()
    # 表格行（`| … |`）里的 `✗` 常是**状态列**（如池库体检的"pit=false"），不是失败 ⇒ 不参与失败行挑选。
    bad = [i for i, ln in enumerate(lines) if _FAIL_LINE.search(ln) and not ln.startswith("|")]
    picked.update(bad[-3:])
    return [lines[i] for i in sorted(picked)]


def gate_progress(since_ts: float, log_root: Path | None = None) -> dict:
    """**b4 超时后回答"跑到第几域"**：从 `logs\\<日期>\\seg-*.jsonl*` 数本轮门禁的 `gate.domain`。

    为什么从这里数（而不是让 `门禁.py` 写进度文件）：
      · 门禁**每一步域跑完就落一条 `gate.domain`** 事件（`日志.py` 的 JSONL，逐行 flush），
        所以进程被超时杀掉时，**已完成的域一条不少**地留在日志里；
      · 这属于"只读消费日志"，不动 `门禁.py` 的任何判据/参数（DEF-20261103-09 的写域只有
        `日更机械.py` 的 b4 预算）⇒ 不引入第二个进度口径。
    口径：`run_id` 以 `-门禁` 结尾 + `ts >= since_ts`；域名字段取 `msg` 去掉尾部 ` rc=N`
    （与 `门禁.py::_cost_hints` 同一解析，别各写一套）。
    ⚠️ 读不到（日志被 prune / 时间戳坏）⇒ 返回 `domains_done=None`，**不编数字**。
    """
    root = Path(log_root or (ROOT / "logs"))
    cut = datetime.fromtimestamp(since_ts).astimezone()
    days = sorted({datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d"),
                   datetime.now().strftime("%Y-%m-%d")})
    seen: list[str] = []
    last_ts, rid = None, None
    readable = False
    for d in days:
        dd = root / d
        if not dd.is_dir():
            continue
        for f in sorted(dd.glob("seg-*.jsonl*")):
            try:
                fh = open(f, "r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            readable = True
            with fh:
                for ln in fh:
                    if '"gate.domain"' not in ln:
                        continue
                    try:
                        e = json.loads(ln)
                    except Exception:                       # noqa: BLE001 —— 半行/坏行：跳过
                        continue
                    if not str(e.get("run_id") or "").endswith("-门禁"):
                        continue
                    ts = str(e.get("ts") or "")
                    try:
                        t = datetime.fromisoformat(ts)
                    except ValueError:
                        continue
                    if t.tzinfo is None:
                        t = t.astimezone()
                    if t < cut:
                        continue
                    name = str(e.get("msg") or "").rsplit(" rc=", 1)[0]
                    if name and name not in seen:
                        seen.append(name)
                    last_ts, rid = ts, str(e.get("run_id") or "")
    return {"domains_done": (len(seen) if readable else None),
            "last_domain": (seen[-1] if seen else None),
            "last_ts": last_ts, "run_id": rid,
            "log_root": str(root), "since": cut.isoformat(timespec="seconds")}


# ══════════════════════════════════════════════════════════════════════════════
# 日中缝（原始层有分片 / 事实层 0 单元）—— b3 拒绝产出时的逐日点名
#   2026-12-02（DEF-20261201-10）：b1 只做当日 ⇒ 某天事实层没做成，之后没有任何一步会碰它；
#   b3 只会报「缺 _meta N 个 + 前 5 个路径」，说不出"补哪一天、用哪条命令"。
#   实测事故：11-29 孤悬 ⇒ day_source 整表拒产 ⇒ 业务层连冻两晚（C12a 那一格也看不见）。
#   本块只**增强可执行性**（挂在 b3 输出末尾 ⇒ 进台账 tail），rc / verdict / 判据一个字不动。
#   ⚠️ 为什么不做 b1 自动补（更根因的那条）：一天 12 单元 ≈ 23 分钟，cryptobatch 步超时表
#     只剩 ~100s 余量（见该表头「未经 Lead 批准不许再加步或加超时」），且本单 acceptance ③
#     要求"有 1 天缝 / 没有缝"两种情形的墙钟差 ≤5 分钟 ⇒ 走 acceptance 的另一半：
#     **b3 点名 + 可执行清单**（自动补另单再议）。
# ══════════════════════════════════════════════════════════════════════════════
SEAM_WINDOW_DAYS = 7
#: 原始层目录**最近 45 分钟还在写** ⇒ 视为 b0 当轮仍在取数、该日未收线（不许当缝给补链建议）。
SEAM_LIVE_GUARD_S = 45 * 60
SEAM_JSON_NAME = "加密_日中缝.json"
_SEAM_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _fact_meta_days(fact_crypto: Path) -> set:
    """事实层**有 _meta** 的日集合（按 `<day>_meta.json` 文件名；一次有界遍历，约 2.3 万份）。"""
    out: set = set()
    for f in fact_crypto.rglob("*_meta.json"):
        d = f.name[:-len("_meta.json")]
        if _SEAM_DATE_RE.match(d):
            out.add(d)
    return out


def crypto_seam_days(*, window: int = SEAM_WINDOW_DAYS, today: str | None = None,
                     raw_root: Path | None = None,
                     fact_root: Path | None = None) -> list[dict]:
    """→ `[{"day", "raw_files"}, …]`（最老优先）：最近 `window` 天里**已收线**且
    「原始层有 `.gz` 分片 ∧ 事实层一个 `_meta` 都没有」的日子。

    口径：`today` 缺省 = **UTC 今天**（与归档源/事实层日界一致）；`day < today` 才算已收线。
    另外：原始层目录 **45 分钟内还在写**（b0 当轮仍在取数）⇒ 也不算已收线 —— 否则会把
    "还没取完的今天"当成缝，给出错误的 `--from-raw` 建议（2026-12-02 实测：12-01 只有 939 份
    分片、mtime 新鲜，正是当轮 b0 写到一半）。
    只读目录列举 + 文件名判定；**不读 parquet、不写任何东西**。
    根目录不存在 ⇒ 抛 `RuntimeError`（"判不了"不许写成"没有缝"，调用方会把它显示成扫描失败）。
    """
    raw_c = Path(raw_root if raw_root is not None else RAW_ROOT) / "crypto"
    fact_c = Path(fact_root if fact_root is not None else FACT_ROOT) / "crypto"
    if not raw_c.is_dir():
        raise RuntimeError(f"原始层根不存在：{raw_c}")
    if not fact_c.is_dir():
        raise RuntimeError(f"事实层根不存在：{fact_c}")
    if today:
        s = str(today)
        t = (datetime.strptime(s, "%Y%m%d").date() if len(s) == 8 and s.isdigit()
             else datetime.fromisoformat(s[:10]).date())
    else:
        t = datetime.now(timezone.utc).date()
    have_meta = _fact_meta_days(fact_c)
    out: list[dict] = []
    for i in range(1, max(1, int(window)) + 1):
        day = (t - timedelta(days=i)).isoformat()
        if day in have_meta:
            continue
        d = raw_c / day
        if not d.is_dir():
            continue
        n = 0
        newest = 0.0
        for f in d.glob("*.gz"):
            try:
                st = f.stat()
            except OSError:
                continue
            n += 1
            if st.st_mtime > newest:
                newest = st.st_mtime
        if n <= 0:
            continue
        if newest and (time.time() - newest) < SEAM_LIVE_GUARD_S:
            continue          # 当轮 b0 还在写这一天 ⇒ 未收线，不许当成缝给补链建议
        out.append({"day": day, "raw_files": n})
    return out


def _seam_commands(day: str) -> list[str]:
    """该日的补链命令（逐字照在产 argv；可复制执行）。"""
    py = str(PY)
    fe = str(ROOT / "scripts" / "v2" / "落地" / "加密事实层.py")
    rb = str(ROOT / "scripts" / "v2" / "落地" / "加密重建.py")
    return [f'"{py}" "{fe}" --from-raw --date {day}',
            f'"{py}" "{fe}" --emit-day-source',
            f'"{py}" "{rb}" --load-day {day}']


def b3_seam_block(*, window: int = SEAM_WINDOW_DAYS, days: list | None = None,
                  today: str | None = None, raw_root: Path | None = None,
                  fact_root: Path | None = None, state: Path | None = None,
                  max_show: int = 2) -> str:
    """→ 追加到 b3 输出的人读块（逐日点名 + 可复制命令 + 机器清单路径）。

    `days` 只给自检注入；产线缺省现场扫描。只写 `_state` 一份 additive JSON（清单），
    **不改 rc、不改 verdict、不碰任何数据的写口**。
    """
    err = ""
    seams = days
    if seams is None:
        try:
            seams = crypto_seam_days(window=window, today=today,
                                     raw_root=raw_root, fact_root=fact_root)
        except Exception as e:                                     # noqa: BLE001
            seams, err = [], f"{type(e).__name__}: {e}"
    if err:
        return (f"[日中缝] 扫描失败（{err}）⇒ 判不了有没有整日缝；请人工核 "
                f"RAW_ROOT / FACT_ROOT（本条不改判定）")
    seams = sorted(seams or [], key=lambda x: str(x.get("day")))
    if not seams:
        return (f"[日中缝] 最近 {int(window)} 天未发现「原始层有分片、事实层 0 单元」的整日 —— "
                f"缺 _meta 不是整日缝；按上面的单元清单逐条核（部分数据集/分片缺失，见 C12a/C16）")
    p = (Path(state) if state is not None else STATE) / SEAM_JSON_NAME
    doc = {"schema": 1,
           "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "window_days": int(window),
           "days": [{**s, "commands": _seam_commands(str(s["day"]))} for s in seams]}
    try:
        _atomic_write_json(p, doc)
        jp = str(p)
    except Exception:                                              # noqa: BLE001
        jp = "（清单落盘失败）"
    lines = [f"[日中缝] 最近 {int(window)} 天：原始层有分片、事实层 0 单元的已收线日 "
             f"{len(seams)} 天 —— b3 拒绝产出的根因在此（逐日补，补完再跑 b3）："]
    for s in seams[:max(1, int(max_show))]:
        d = str(s["day"])
        lines.append(f'  · {d}（raw {int(s.get("raw_files") or 0):,} 份）：{_seam_commands(d)[0]}')
    if len(seams) > max_show:
        lines.append(f"  · …另有 {len(seams) - max_show} 天；完整命令清单 → {jp}")
    else:
        lines.append(f"  完整命令清单（含 --emit-day-source / --load-day）→ {jp}")
    return "\n".join(lines)


def append_b3_seam_block(out: str, block: str | None = None) -> str:
    """把日中缝块挂在 b3 输出末尾（幂等）。`block` 只给自检注入；产线缺省现场扫描。"""
    o = str(out or "")
    if block is None:
        try:
            block = b3_seam_block()
        except Exception as e:                                     # noqa: BLE001
            block = f"[日中缝] 生成清单失败（{type(e).__name__}: {e}）；本条不改判定"
    if not block:
        return o
    first = block.splitlines()[0]
    if first and first in o:
        return o
    return (o.rstrip("\n") + "\n" + block + "\n") if o.strip() else (block + "\n")


def maybe_append_b3_seam(out: str, rc, block: str | None = None) -> str:
    """b3 的「缺 _meta」fail-closed ⇒ 追加日中缝块；其余一律原样返回（可单测）。

    触发面刻意收窄：`rc` 非 0 **且** 输出含 `缺 _meta`（b3 的 fail-closed 原话）。
    `block` 只给自检注入；产线缺省现场扫描。
    """
    if rc not in (0, None) and "缺 _meta" in str(out or ""):
        return append_b3_seam_block(out, block=block)
    return str(out or "")


def build_step_env(lock_held: str = "", mech_pid: int | None = None) -> dict:
    """编排器注入给**所有子步**的环境（纯函数，自检直接喂夹具）。

    🔴 2026-12-14（DEF-20261214-01 止血）：这里必须带 `ADATA_NO_AUTO_BACKUP=1`。
    病灶：`lakedb.notify_backup()` 是 fire-and-forget 子进程，只是本任务（DSH 插件 →
    Windows Job 托管）的**孙辈**；任务收尾 Job 整树终止 ⇒ **正在拷贝的快照被硬杀**
    ⇒ `_INCOMPLETE` 残骸 + 陈旧 `.auto.lock` ⇒ 后续 `backup auto` 见到死 pid 的锁秒退。
    实测三点：`20261214_101834` 的 repo 最后写入 10:45:45 vs crypto-batch 收尾 10:46:33（48s）；
    `20261214_112444` 12:04:39 vs retry 收尾 12:05:35（56s）；01:33:28 那份与 derive 收尾同刻。

    ⚠️ 只关**隐式 hook**：⑨ 步显式那条 `backup auto` 不受影响（仍由编排器同步等待），
    23:30 `backup-auto` 任务（`timeoutSec=21600`）是长快照的兜底写者。
    Python `lakedb.py` / Rust `backup.rs` / `pool.rs` 三处都认这个变量（已 grep 实测）。
    """
    return {**os.environ, "PYTHONIOENCODING": "utf-8",
            "ADATA_MECH_LOCK_HELD": lock_held,
            "ADATA_MECH_PID": str(mech_pid if mech_pid is not None else os.getpid()),
            "ADATA_NO_AUTO_BACKUP": "1"}


def run_step(st: tuple, env: dict):
    sid, name, argv, deps, crit, tmo = st
    # `{day}` = **执行时**才解析的事实层最新交易日（不是构建计划时）。
    # 🔴 为什么（2026-10-14 质检夜修）：当天第 0 步假红把整链跳过 ⇒ 次日补跑时，
    #    `latest_fact_day()` 若在**开跑前**算，拿到的是**旧日**（当天还没拉）⇒
    #    `build-ind --date 旧日` 只算旧日、新拉的当天**不算指标**。改为执行时解析后，
    #    ① 拉完当天 ⇒ ⑦ 自然就算到当天。
    if any("{day}" in a for a in argv):
        d = latest_fact_day()
        argv = [a.replace("{day}", d) for a in argv]
    t0 = time.time()
    rc, out = _run_capture_with_heartbeat(argv, sid=sid, tmo=tmo, env=env,
                                          raw_day=_b0_day_of(sid, argv))
    el = time.time() - t0
    # 🔴 2026-12-02（DEF-20261201-10）：b3 因「缺 _meta」fail-closed 时，把「原始层有分片、
    #    事实层 0 单元」的整日缝逐日点名 + 可执行补链命令挂到输出末尾 ⇒ 台账 tail 直接可照抄。
    #    只加可执行性，**不动 rc / verdict / pending / step_domains 的任何判定**。
    out = maybe_append_b3_seam(out, rc)
    tail = step_tail(out)
    return rc, round(el, 1), tail, out


# ─────────────────── 步内心跳（2026-11-07，IMP-20261107-01） ───────────────────
#
# 🔴 为什么必须加（2026-11-07 实测教训）：b0（整日全档取数 → 原始层）实测要 **6,062s（101 分钟）**，
#    而旧 `run_step` 用 `subprocess.run(capture_output=True)` **一口气阻塞到结束** ⇒ 这 95 分钟里
#    机械日志只有开头 4 行（08:15:00~08:15:04）。值班的人 09:02 去看盘，看到的是"库还停在昨天、
#    日志一动不动" ⇒ **判成"没跑/卡住"**（当天真实情况是正常在跑，10:23 才 rc=0 收尾）。
#    ⇒ 心跳不是锦上添花，是"**在动还是卡住**"这条判断的唯一可观测依据。

#: 心跳间隔（秒）。取值依据：值班判断"在动/卡住"的时间尺度是**分钟级**，10 分钟太钝；
#: 300s 既能在一轮 100 分钟的 b0 里给 20 个采样点，又不会被日志量淹没（一轮 ~20 行）。
STEP_HEARTBEAT_S = 300.0
#: 环境覆盖（**只许更小** = 更密的心跳；调大按"更钝"处理但也收下 —— 观测参数不是安全边界）
STEP_HEARTBEAT_ENV = "ADATA_MECH_HB_S"


def _hb_interval_s() -> float:
    try:
        v = float(os.environ.get(STEP_HEARTBEAT_ENV) or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v <= 0:
        return STEP_HEARTBEAT_S
    return max(5.0, min(3600.0, v))


def _b0_day_of(sid: str, argv: list) -> str:
    """b0 的取数日（`--start` 参数）—— 心跳要用它去数"原始层已落几份"；非 b0 返回空串。"""
    if sid != "b0":
        return ""
    try:
        i = argv.index("--start")
        return str(argv[i + 1])
    except (ValueError, IndexError):
        return ""


def _dir_mtime_bytes(p: Path) -> int:
    """目录下文件总字节（**有界**：只数一层，够用来判"在动/静默"）。读不到 ⇒ 0。"""
    try:
        return sum(f.stat().st_size for f in p.iterdir() if f.is_file())
    except OSError:
        return 0


def _raw_gz_count(day: str) -> int:
    """`<原始层>/crypto/<day>` 下已落的 `*.gz` 份数（b0 的真实进度量）。读不到 ⇒ -1（判不了）。"""
    if not day:
        return -1
    try:
        import sys as _sys
        _sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        from 路径 import RAW_ROOT as _RR          # noqa: PLC0415 —— 路径单一来源
        d = Path(_RR) / "crypto" / day
        if not d.is_dir():
            return 0
        return sum(1 for _r, _d, fs in os.walk(d) for f in fs if f.endswith(".gz"))
    except Exception:                              # noqa: BLE001 —— 心跳绝不许把步骤弄崩
        return -1


def _b0_expected_gz(argv: list) -> int:
    """b0 **预计**落多少份（只用于"还剩多少"的心跳估算，不参与任何判据）。

    口径 = 标的数 × (K 线档数 + 6 个数据集文件)。6 = funding 1 + open_interest 1 +
    long_short 3（1h/4h/8h 三档）+ taker_ratio 1 —— 实测 522 只 × 14 = 7,308 份（2026-11-07 核过）。
    取不到参数 ⇒ 0（心跳就不报"预计剩余"）。
    """
    try:
        if "--symbols" not in argv or "--freqs" not in argv:   # 缺参数 ⇒ 不猜（心跳不报预计）
            return 0
        syms = str(argv[argv.index("--symbols") + 1])
        n_sym = 522 if syms.strip().lower() in ("all", "") else len(syms.split(","))
        freqs = str(argv[argv.index("--freqs") + 1])
        n_f = len([f for f in freqs.split(",") if f.strip()])
        if n_sym <= 0 or n_f <= 0:
            return 0
        return int(n_sym) * (int(n_f) + 6)
    except Exception:                              # noqa: BLE001
        return 0


def _hb_line(sid: str, el: float, tmo: float, *, prev_raw: int, raw: int, exp: int,
             log_delta: int, since_s: float) -> str:
    """拼一行心跳（纯函数，便于单测）。`raw/<0` ⇒ 判不了。"""
    pct = (el / tmo * 100.0) if tmo else 0.0
    bits = [f"⏳ {sid} 已跑 {el / 60.0:.1f}min / 预算 {tmo / 60.0:.0f}min（{pct:.0f}%）"]
    moving = False
    if raw >= 0:
        delta = raw - prev_raw if prev_raw >= 0 else 0
        moving = delta > 0
        rate = (delta / (since_s / 60.0)) if since_s > 0 else 0.0
        seg = f"原始层 {raw:,} 份"
        if prev_raw >= 0:
            seg += f"（本轮 +{delta}，{rate:.1f}/min"
            if exp > 0 and rate > 0:
                seg += f"，预计还需 {(exp - raw) / rate:.0f}min"
            elif exp > 0:
                seg += f"，剩 ≈{max(0, exp - raw):,} 份（速率不足，无法估时）"
            seg += "）"
        bits.append(seg)
    elif log_delta or log_delta == 0:
        moving = log_delta > 0
        bits.append(f"生产日志 {log_delta / 1024.0:+.0f}KB/本心跳")
    bits.append("在动" if moving else "⚠️ 本心跳无新增（可能在等网络/限频/锁，尚未超时）")
    return "｜".join(bits)


def _run_capture_with_heartbeat(argv: list, *, sid: str, tmo: float, env: dict,
                                raw_day: str = "") -> tuple[int, str]:
    """跑一步并**心跳**：返回 `(rc, 完整输出)`，语义与旧 `subprocess.run(capture_output=True)` 一致。

    * 每 `_hb_interval_s()` 秒打一行进度（含"在动/静默"）⇒ 值班 10 分钟内能判断卡没卡；
    * 超时仍然 **rc=124**（与旧行为逐字一致，`step_timeout` 告警与台账字段全部照旧）；
    * 输出拼接后原样交给 `step_tail()` / `classify_pending()`，**判据一个字都不动**。
    * 🔴 2026-11-19（孤儿事故）：超时/兜底一律走 `_进程树.kill_tree()`（`taskkill /F /T`）**再** `kill()`，
      只杀直接子进程会把孙辈留下（本仓真实存在：落地脚本 fire-and-forget 拉 `backup auto`）；
      进程级的"父被打死也要收"由 `main()` 里的 `进程树.self_guard()` 兜（Job Object）。
    """
    import subprocess as _sp

    hb = _hb_interval_s()
    exp = _b0_expected_gz(argv)
    logs_today = ROOT / "logs" / time.strftime("%Y-%m-%d")
    prev_raw, prev_log, prev_t = -1, -1, time.time()
    chunks: list[str] = []
    t0 = time.time()
    try:
        p = _sp.Popen(argv, stdout=_sp.PIPE, stderr=_sp.STDOUT, text=True,
                      encoding="utf-8", errors="replace", cwd=str(ROOT), env=env,
                      bufsize=1)
    except Exception as e:                                          # noqa: BLE001
        return 125, f"启动失败：{type(e).__name__}: {e}"
    try:
        while True:
            try:
                # 🔴「catch TimeoutExpired 后重试 communicate 不会丢输出」是官方语义
                #    （CPython 文档 subprocess.Popen.communicate）；这里靠它做心跳，不另起线程。
                part, _ = p.communicate(timeout=hb)
                chunks.append(part or "")
                rc = int(p.returncode)
                break
            except _sp.TimeoutExpired as te:
                got = te.output
                if isinstance(got, bytes):                          # 防御：text 模式下不该出现
                    got = got.decode("utf-8", "replace")
                if got:
                    chunks.append(got)
                el = time.time() - t0
                raw = _raw_gz_count(raw_day) if raw_day else -1
                log_now = _dir_mtime_bytes(logs_today)
                print(_hb_line(sid, el, tmo, prev_raw=prev_raw, raw=raw, exp=exp,
                               log_delta=(log_now - prev_log) if prev_log >= 0 else 0,
                               since_s=time.time() - prev_t), flush=True)
                prev_raw, prev_log, prev_t = max(prev_raw, raw), log_now, time.time()
                if el >= float(tmo):
                    # 「先收子树、再杀父」：父还活着时 /T 才枚举得到孙辈（2026-11-19 孤儿事故）
                    if _进程树 is not None:
                        _进程树.kill_tree(p.pid)
                    p.kill()
                    try:
                        rest, _ = p.communicate(timeout=30)
                        chunks.append(rest or "")
                    except Exception:                           # noqa: BLE001
                        pass
                    return 124, "".join(chunks) + f"\n⏱ 超时（>{tmo}s）—— 已按失败计"
    finally:
        if p.poll() is None:                                        # 兜底：不留孤儿
            try:
                if _进程树 is not None:
                    _进程树.kill_tree(p.pid)
                p.kill()
            except Exception:                                       # noqa: BLE001
                pass
    return rc, "".join(chunks)


def _capacity_report() -> dict | None:
    """结构化产能账（写进台账 `capacity` 段；读不到 ⇒ None，不阻断）。"""
    try:
        qd = ROOT / "scripts" / "v2" / "质检"
        if str(qd) not in sys.path:
            sys.path.insert(0, str(qd))
        import 产能账 as _cap                                     # noqa: PLC0415
        return _cap.report()
    except Exception:                                             # noqa: BLE001
        return None


def _capacity_summary_line() -> str | None:
    """日更前置的一行产能账摘要（DEF-20261112-12 §6-4）。

    只**报**不判：读 `_state\\日更\\机械_*.json` 近 5 次实跑 + `build_steps` 的步超时
    + `tasks.json` 的任务超时，算出九域/两轴的 需求/预算/比值。
    失败只提示、**不阻断**（账是显示器，不是闸；拦数据链由水位判据负责）。
    """
    try:
        qd = ROOT / "scripts" / "v2" / "质检"
        if str(qd) not in sys.path:
            sys.path.insert(0, str(qd))
        import 产能账 as _cap                                     # noqa: PLC0415
        return _cap.summary_line()
    except Exception as e:                                        # noqa: BLE001
        print(f"  ⚠️ 产能账读取失败（不阻断链）：{type(e).__name__}: {e}", file=sys.stderr)
        return None


# ══════════════════════════════════════════════════════════════════════════════
# **步表机器视图：`--plan --json`**（2026-11-30，DEF-20261112-10 ⑤）
#
# 为什么要它（缺陷单原文）：`--plan` 只打人读总表，**"数据步有没有被门禁步挡住"这件事
#   没有任何机械判据** —— 于是 2026-11-02 / 11-13 那两次「⑤门禁 T5 红 ⇒ ⑦指标整天没跑」
#   只能靠人事后读台账发现。老板 2026-11-12 的裁决是「只许动时序与锁，**不许改依赖关系**」，
#   而 acceptance 又要求「5g 红 ⇒ 7 仍执行」—— 两者冲突的地方（单号 12-10 §①）归老板重签；
#   在那之前，**至少要让"现在谁硬依赖门禁步"变成一条能判红/判绿的读数**。
#
# 口径（判红条件，写在这里就是唯一真相）：
#   · **判据步**：argv 里出现 `质检` / `门禁` / `run_all.py` 任一片段（= 该步在判"数据对不对"，
#     不是在产数据）。名单不写死 step id —— 新加一个质检步不该要人记得来改这张表；
#   · **数据步**：同一张表里**不是**判据步的那些步；
#   · **blocking_data_steps**：数据步的**硬依赖**（`deps` 里不带 `~` 前缀）中命中判据步的那些。
#     ⇒ **非空即判红**（rc=1）。软依赖 `~X` 是**设计允许**的形态（先例：`~0`/`~r1`/`~p1`/`~b1`/
#     `~b2`/`~b3`/`~8a`：判据红不该连累数据步），故**不计入** —— 这不是放水，而是它本来就
#     不阻断下游（`unmet_deps()` 只认硬依赖）。
#   · 判据**跨相位合并**：`gate_ids` = 全部相位里出现过的判据步 id 并集（`derive` 的 `4` 依赖
#     `ingest` 的 `3` 这类跨族引用因此也能判到）。
# ══════════════════════════════════════════════════════════════════════════════

#: argv 命中即视为**判据/门禁步**的片段（唯一口径；自检 ㉟ 钉死它不能为弱化而改）。
GATE_ARGV_HINTS = ("质检", "门禁", "run_all.py")

#: `main` 的**投影相位**（同一批 step id、同一语义 ⇒ 判据集可与 `main` 共享，
#: 跨族依赖 `derive.4 ← ingest.3` 才判得到）。其余相位**互不交叉**（id 会撞名，见 `plan_payload`）。
_MAIN_PROJECTIONS = ("ingest", "derive")


def is_gate_step(argv) -> bool:
    """这一步是不是**判据/门禁步**（纯函数：只认 argv 片段，不看 step id）。"""
    s = " ".join(str(x) for x in (argv or []))
    return any(h in s for h in GATE_ARGV_HINTS)


def blocking_data_steps(steps, gate_ids) -> dict:
    """**数据步被判据步硬依赖**的清单 → `{数据步id: [判据步id…]}`（空 dict = 判据绿）。

    纯函数（无 IO、不看时钟）⇒ 自检 ㉟b 用夹具直接断言"能红 / 软依赖不算"。
    """
    out: dict[str, list[str]] = {}
    for sid, _name, argv, deps, _crit, _tmo in steps:
        if is_gate_step(argv):                 # 判据步自己依赖判据步不构成"数据链被挡"
            continue
        hit = [d for d in (deps or []) if not str(d).startswith("~") and d in gate_ids]
        if hit:
            out[str(sid)] = hit
    return out


def _resume_from_of(cur: dict | None, res: dict, sid: str) -> dict | None:
    """`plan` 里某步的 `resume_from`（游标只读视图；没记录 ⇒ None）。"""
    rec = ((cur or {}).get("steps") or {}).get(sid) or {}
    if not rec:
        return None
    skip = (res.get("skip") or {}).get(sid) or {}
    return {"at": rec.get("at"), "rc": rec.get("rc"), "state": rec.get("state"),
            "verified": bool(skip.get("verified")),
            "data_check": skip.get("why") if skip else None}


def plan_payload(day: str, today: str) -> dict:
    """`--plan --json` 的 `data` 段：每个相位逐步的 `deps`/`blocking_data_steps` + 汇总。

    ⚠️ `build_steps()` 自己会往 stdout 打提示（如加密闸门那行）⇒ 这里**必须吞掉**，
    否则 `--json` 的 stdout 就不是合法 JSON（机器接口的前提）。

    🔴 **判据按相位闭合**（2026-11-30 实测踩到，别退回全局并集）：step id **跨相位会撞名**
    —— `b2`/`b3`/`b4` 在 `rawbackfill` 里是【原始层质检 / 原始层接入 / 全项目门禁】，
       在 `cryptobatch` 里却是【期望清单 / day_source / 入库】。首版用"全相位 id 并集"判，
       当场把 cryptobatch 的纯数据步 `b3←b2`、`b4←b3` 误报成"硬依赖门禁步"（假红）。
       现在：**每个相位只在自己的步表里认判据步**；`ingest`/`derive` 是 `main` 的投影
       （同一批 id、同一语义）⇒ 它们的判据集 = 自己 ∪ `main`（跨族依赖 `derive.4 ← ingest.3`
       这类才判得到）。语义不同的相位之间**不交叉**。
    """
    import contextlib                                            # noqa: PLC0415
    import io as _io                                             # noqa: PLC0415
    built: dict[str, list] = {}
    build_errors: dict[str, str] = {}
    for ph in PHASES:
        buf = _io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                built[ph] = build_steps(ph, day, today)
        except Exception as e:                                   # noqa: BLE001 —— 单相位失败不拖垮整表
            built[ph], build_errors[ph] = [], f"{type(e).__name__}: {e}"
    _main_ids = {s[0] for s in (built.get("main") or [])}
    phases: dict[str, dict] = {}
    agg: dict[str, list[str]] = {}
    for ph, st in built.items():
        # 判据步集合：本相位 + （投影相位）main 的同语义步
        _universe = list(st) + (list(built.get("main") or []) if ph in _MAIN_PROJECTIONS else [])
        gate_ids = {s[0] for s in _universe if is_gate_step(s[2])}
        blk = blocking_data_steps(st, gate_ids)
        # 硬依赖指向"本相位根本没有的 id" ⇒ 判不了（跨族引用）。**记录而不判绿**：
        #   不静默吞掉（"读不到 ≠ 没问题"），但也不假红（投影相位靠晚间顺序+幂等保证）。
        _univ_ids = {x[0] for x in _universe}
        unresolved = sorted({d for s in st for d in (s[3] or [])
                             if not str(d).startswith("~") and d not in _univ_ids})
        # 🔴 2026-12-01（DEF-20261112-11 S1）：每步带 `resume_from` —— 断点游标的**只读视图**。
        #    `null` = 游标里没这一步（或不是 ok）；否则给 `{at, rc, state, verified}`，
        #    `verified=true` 表示该步的数据复核也过了（S1 只有 b0 接了复核）。
        _cur, _cerr = cursor_load(ph)
        _res = resume_decision(ph, day, [s[0] for s in st])
        for sid, hits in blk.items():
            agg[f"{ph}:{sid}"] = hits
        phases[ph] = {
            "steps": [{"id": s[0], "name": s[1], "deps": list(s[3] or []),
                       "critical": bool(s[4]), "timeout_s": s[5],
                       "gate": is_gate_step(s[2]),
                       "blocking_data_steps": blk.get(s[0], []),
                       "resume_from": _resume_from_of(_cur, _res, s[0]),
                       "argv": subprocess.list2cmdline(list(s[2] or []))}
                      for s in st],
            "blocking_data_steps": blk,
            "unresolved_hard_deps": unresolved,
            "resume": {"cursor": _res["cursor"], "note": _res["note"],
                       "would_skip": sorted(_res["skip"])},
        }
    return {"day": day, "today": today,
            "gate_argv_hints": list(GATE_ARGV_HINTS),
            "gate_steps_by_phase": {ph: sorted({s[0] for s in (built.get(ph) or [])
                                                if is_gate_step(s[2])}) for ph in built},
            "phases": phases,
            "blocking_data_steps": agg,
            "blocking_total": len(agg),
            "order_policy": ("数据步之间可硬依赖；数据步↔判据步之间**只许软依赖 `~X`**"
                             "（判据红不许把数据链整段跳过）。见 docs\\日更编排.md §优先序"),
            "build_errors": build_errors}


# ══════════════════════════════════════════════════════════════════════════════
# 断点续跑游标（DEF-20261112-11 S1，2026-12-01）
#
# 为什么：cryptobatch 一轮 9,000s 里 b0 就吃 5,200~5,900s，而**任一步失败即整轴重来** ——
#   11-29 b1 rc=124 打满 1800s ⇒ b2/b3/b4/b7 全 `skipped(上游失败)`，次日仍从 b0 重跑。
# 设计（只加“跳过已完成步”的能力，**不改任何步内 argv/业务逻辑**）：
#   · 游标 = `_state\日更\游标\<phase>.json`（每相位一份，原子写 .tmp + os.replace）；
#   · 每次真跑成功一步就记 `{state,rc,at,elapsed_s}`；
#   · `--resume` 时：游标**坏 / 缺 / 日期不匹配 ⇒ fail-closed 全跑**（绝不当“都完成”）；
#     否则只跳过「游标 state=ok **且**（未接复核 或 数据复核通过）」的步；
#   · **不传 `--resume` ⇒ 执行路径与今天逐字相同**（这一点是硬要求，回滚零成本）。
#   · S1 只接 b0 的数据复核（原始层该 UTC 日目录非空）；其余步暂以游标为准，plan 里
#     `resume_from.verified=false` 明示 —— 补各自复核是 S2 的事。
# ══════════════════════════════════════════════════════════════════════════════
CURSOR_DIR = ROOT / "_state" / "日更" / "游标"
CURSOR_SCHEMA = 1


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def cursor_file(phase: str, root: Path | None = None) -> Path:
    """游标文件路径（`--cursor-dir` 可改根；测试/演练必须用它，别碰生产游标）。"""
    return Path(root or CURSOR_DIR) / f"{phase}.json"


def cursor_load(phase: str, root: Path | None = None) -> tuple[dict | None, str | None]:
    """读游标 → `(doc, error)`。文件不存在 ⇒ `(None, None)`；坏 ⇒ `(None, 原因)`（fail-closed）。"""
    p = cursor_file(phase, root)
    if not p.exists():
        return None, None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        return None, f"{type(e).__name__}: {str(e)[:120]}"
    if not isinstance(doc, dict) or not isinstance(doc.get("steps"), dict):
        return None, "结构不对（缺 steps 对象）"
    try:
        schema = int(doc.get("schema") or 0)
    except Exception:                                            # noqa: BLE001
        schema = -1
    if schema != CURSOR_SCHEMA:
        return None, f"schema 不认识：{doc.get('schema')!r}"
    return doc, None


def cursor_write_step(phase: str, day: str, sid: str, *, state: str, rc, elapsed_s,
                      root: Path | None = None, run_id: str = "") -> None:
    """记一步的终态（原子写）。`state` 只允许 `ok` / `fail`（skipped 不记 —— 没做就是没做）。"""
    p = cursor_file(phase, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc, err = cursor_load(phase, root)
    if err or doc is None or str(doc.get("day")) != str(day):
        doc = {"schema": CURSOR_SCHEMA, "phase": phase, "day": str(day),
               "run_id": run_id, "steps": {}, "updated_at": None}
    doc["steps"][sid] = {"state": state, "rc": rc, "at": _iso_now(),
                         "elapsed_s": round(float(elapsed_s or 0.0), 1)}
    doc["phase"] = phase
    doc["run_id"] = run_id or doc.get("run_id") or ""
    doc["updated_at"] = _iso_now()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _resume_data_ok(sid: str, day: str) -> tuple[bool | None, str]:
    """S1 的数据复核：`True/False` = 复核过；`None` = 本步暂未接复核（以游标为准）。

    ⚠️ 日期有两种形态：plan/main 传 8 位（`20261130`），原始层目录是带横线（`2026-11-30`）
    ⇒ 两种都试（只影响本函数，不改任何步 argv）。
    """
    if sid == "b0":
        cands = [str(day)]
        d8 = str(day)
        if len(d8) == 8 and d8.isdigit():
            cands.append(f"{d8[:4]}-{d8[4:6]}-{d8[6:]}")
        for name in cands:
            p = Path(RAW_ROOT) / "crypto" / name
            try:
                if p.is_dir() and any(p.iterdir()):
                    return True, f"raw {p}"
            except OSError as e:                                 # noqa: BLE001
                return False, f"raw {p} 读不到（{e}）"
        return False, f"raw {Path(RAW_ROOT) / 'crypto' / cands[-1]} 空/不存在"
    return None, "未接复核"


def resume_decision(phase: str, day: str, step_ids: list[str], *,
                    root: Path | None = None) -> dict:
    """纯函数（不写盘）：算 `--resume` 该跳过哪些步 → `{skip, run, cursor, note}`。

    规则（DEF-20261112-11 S1）：
      · 游标坏 / 缺 / 日期不匹配 ⇒ **全跑**（`cursor` 记 bad/missing/stale + note 写原因）；
      · 否则跳过 `state == ok` 且（未接复核 或 复核通过）的步；失败/未记录的照跑；
      · 复核不过 ⇒ 重跑并记 note（"游标说做了、数据不在" = 最该抓的假续跑）。
    """
    out: dict = {"skip": {}, "run": list(step_ids), "cursor": "missing", "note": ""}
    doc, err = cursor_load(phase, root)
    if err:
        out["cursor"] = "bad"
        out["note"] = f"游标坏（{err}）⇒ fail-closed 全跑"
        return out
    if doc is None:
        out["note"] = "无游标 ⇒ 全跑"
        return out
    if str(doc.get("day")) != str(day):
        out["cursor"] = "stale"
        out["note"] = f"游标日期 {doc.get('day')!r} ≠ 本日 {day!r} ⇒ 全跑"
        return out
    out["cursor"] = "ok"
    notes: list[str] = []
    for sid in step_ids:
        rec = (doc.get("steps") or {}).get(sid) or {}
        if rec.get("state") != "ok":
            continue
        ok, why = _resume_data_ok(sid, day)
        if ok is None:
            out["skip"][sid] = {"at": rec.get("at"), "verified": False, "why": why}
        elif ok:
            out["skip"][sid] = {"at": rec.get("at"), "verified": True, "why": why}
        else:
            notes.append(f"{sid} 游标 ok 但复核不过（{why}）⇒ 重跑")
    out["run"] = [s for s in step_ids if s not in out["skip"]]
    if notes:
        out["note"] = "；".join(notes)
    return out


def show_plan(as_json: bool = False) -> int:
    """编排可见性入口：人读总表实况（Windows + DSH 任务）/ `--json` 的步表机器视图。

    2026-11-30（DEF-20261112-10 ⑤）起 `--json` 输出**步表 + 判据**：
    `data.blocking_data_steps` 非空 ⇒ `ok=false` + **rc=1**（"数据步被门禁步硬依赖"判红）。
    """
    if as_json:
        from _cli import emit_envelope                          # noqa: PLC0415（D3：envelope 只许一份实现）
        _day = latest_fact_day()
        _today = datetime.now().strftime("%Y-%m-%d")
        _pl = plan_payload(_day, _today)
        _ok = (_pl["blocking_total"] == 0) and not _pl["build_errors"]
        emit_envelope("日更机械 --plan", _ok, data=_pl,
                      code=("" if _ok else "blocking_data_steps"),
                      msg=("" if _ok else
                           f"{_pl['blocking_total']} 个数据步硬依赖判据步："
                           + "；".join(f"{k}←{','.join(v)}"
                                      for k, v in list(_pl["blocking_data_steps"].items())[:5])))
        return 0 if _ok else 1
    print("=" * 96)
    print("A-data 更新编排总表（实况）")
    print("=" * 96)
    _cap = _capacity_summary_line()
    if _cap:
        print(_cap)
        print("-" * 96)
    rows = []
    try:
        r = subprocess.run(["schtasks", "/query", "/fo", "CSV", "/nh"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        # 🔴 2026-10-20（CLI 验收抓到）：此前**不看 returncode** ⇒ 本机 python 子进程里
        # `schtasks` rc=1（`ERROR: The system cannot find the path specified.`，pwsh 直跑正常）
        # 时计划表打成 **0 行且无一字告警** —— "0 任务"会被当成事实读（静默假绿）。
        # 现在 fail-loud：rc≠0 时把 stderr 打出来，并提示"这是查询失败、不是没有任务"。
        if r.returncode != 0:
            print(f"  ⚠️ schtasks 查询失败 rc={r.returncode}（**不代表没有任务**）："
                  f"{(r.stderr or '').strip()[:160]}")
        import csv as _csv, io as _io
        for row in _csv.reader(_io.StringIO(r.stdout or "")):
            if len(row) >= 3 and "A-data" in row[0]:
                rows.append(("Windows", row[0].lstrip("\\"), row[2], row[1]))
    except Exception as e:                                          # noqa: BLE001
        print(f"  ⚠️ 读 Windows 任务失败：{type(e).__name__}: {e}")
    try:
        p = Path.home() / ".dsh" / "storages" / "schedule.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        for _tid, t in d["tables"]["tasks"].items():
            rec = t.get("record", {})
            sched = rec.get("expression") or rec.get("cron") or str(rec.get("scheduledAt") or "")
            rows.append(("DSH", str(rec.get("title", ""))[:52], sched, "—"))
    except Exception as e:                                          # noqa: BLE001
        print(f"  ⚠️ 读 DSH 任务失败：{type(e).__name__}: {e}")

    print("%-8s %-54s %-18s %s" % ("载体", "任务", "计划", "状态"))
    print("-" * 96)
    for carrier, name, sched, status in sorted(rows, key=lambda x: (x[0], x[1])):
        print("%-8s %-54s %-18s %s" % (carrier, name, str(sched)[:18], status))
    print("-" * 96)
    print("机械式 phase（本编排器）：" + " / ".join(PHASES))
    print("  用法：%PY% scripts\\v2\\日更机械.py --phase <phase> [--dry-run] [--only id,id]")
    print("  质检类留在 DSH（判断/定性/报告），机械式一律走本编排器 + Windows 计划任务。")
    # 🆕 2026-11-30（DEF-20261112-10 ⑤）：**数据步有没有被门禁步硬依赖** —— 判据在这里就报一次，
    #    不等到跑完才发现（`--json` 的同一条口径，能否判红见 `plan_payload` 段注释）。
    try:
        _blk = plan_payload(latest_fact_day(), datetime.now().strftime("%Y-%m-%d"))
        if _blk["blocking_total"]:
            print("  ⚠️ 数据步硬依赖判据步（判据红 ⇒ 那步整天不跑）：" + "；".join(
                f"{k} ← {','.join(v)}" for k, v in _blk["blocking_data_steps"].items())
                + "  ※ 允许的形态是软依赖 `~X`；机器视图：`--plan --json`（非空 ⇒ rc=1）")
        else:
            print("  ✓ 数据步没有被判据步硬依赖（`--plan --json` 的 blocking_data_steps 为空）")
    except Exception as e:                                          # noqa: BLE001
        print(f"  ⚠️ 步表判据读取失败（{type(e).__name__}: {e}）—— 不代表没有依赖问题")
    # 🆕 2026-11-23（WAIT-20261119-11 ①）：步标签口径在这里也印一遍 ——
    #   `--plan` 是"先看再跑"的入口，误解必须在这里就被拦掉（不是等跑到收尾才发现）。
    print("  ※ " + STEP_TAG_LEGEND)
    # ── 写锁策略（2026-10-15）：必须**可见**（判据不能只活在源码里，同 ⑦ 那条教训）──
    print("-" * 96)
    # ── 月度池守卫（2026-10-18，包 B / D-02）：**必须可见** —— 旧实现"跳过"零台账零日志，
    #    2026-10 已经这样静默跳过一次（1 日非交易日），没人能从任何读数看出来。
    print("-" * 96)
    print("`--phase pools` 月度守卫（2026-10-18 改：首个交易日**当天或之后** 且 本月尚未成功刷新）：")
    try:
        _ok_p, _why_p, _ctx_p = pools_guard_live()
        print(f"  今天：{'放行' if _ok_p else '跳过'} —— {_why_p}")
        print(f"  本月首个交易日 {_ctx_p.get('first') or '(读不到)'} · 今天是否交易日 "
              f"{_ctx_p.get('is_open')} · 成功台账里的月份 {_ctx_p.get('refreshed_month') or '(无)'}")
    except Exception as e:                                          # noqa: BLE001
        print(f"  读守卫失败：{type(e).__name__}: {e}")
    _led_p = read_pools_refresh()
    if _led_p:
        print(f"  上次成功刷新：{_led_p.get('at')}（月 {_led_p.get('month')} · 事实日 "
              f"{_led_p.get('day')} · {_led_p.get('verdict')}）")
    try:
        _items_p = (json.loads(_pools_skips_path().read_text(encoding="utf-8")).get("items") or [])
        if _items_p:
            print(f"  最近跳过 {len(_items_p)} 次（留痕 {_pools_skips_path().name}）："
                  + "; ".join(str(i.get("today")) for i in _items_p[-3:]))
    except Exception:                                               # noqa: BLE001
        pass
    print("-" * 96)
    print("写锁（**分域键** / 优先级 / FIFO 排队 / 让路）：")
    print("  域键（A 案 2026-10-15）：main·ingest·derive·pools→ashare · crypto→crypto · futures→fut · "
          "research→rep · rawbackfill→**global**（2026-10-18 修：补拉复用各域日更脚本 ⇒ 写多个 catalog）")
    print("  ⇒ **同域仍严格互斥**（同一 catalog 永不并发）；**跨域可并行**")
    print(f"  载体：{LOCK}（持有者）· {QUEUE}\\q_*.json（等待票据；**等待者不持锁** ⇒ 死锁不可能）")
    print("  仲裁：优先级↓ 再入队时刻↑（同优先级 FIFO）；**持锁者不被抢占**（不杀他人进程）")
    print(f"  回收：持有者 pid 不存在 ⇒ 立刻回收 · 心跳停 > {HOLDER_MAX_S}s ⇒ 回收"
          f" · 心跳停但未到线 ⇒ 只告警（抢 = 两个写方）")
    print(f"  缺省：priority=0（机械层一律最低）· 让路预算 {DEFAULT_YIELD_S}s"
          f"（超限 ⇒ 「让路失败，稍后再试」rc=3）")
    # 🔴 2026-11-05（DEF-20261103-18）：**等待预算按相位分级**必须可见（判据不能只活在源码里）。
    print(f"  等待预算（`--wait-writers`，按相位分级；显式给值一律覆盖）：")
    for _ph in sorted(PHASE_WAIT_S, key=lambda k: (-PHASE_WAIT_S[k], k)):
        _why = ("主链：当天唯一一次机会" if PHASE_WAIT_S[_ph] == MAIN_CHAIN_WAIT_S
                else ("每小时一轮，错过只晚一小时" if _ph == "crypto" else ""))
        print(f"    {_ph:<12} {PHASE_WAIT_S[_ph]:>5}s   {_why}")
    _rest = [p for p in PHASES if p not in PHASE_WAIT_S]
    print(f"    {'（其余）':<10} {DEFAULT_WAIT_S:>5}s   {','.join(_rest)}")
    print(f"    依据：rawbackfill 实测墙钟 p50 {RAW_BACKFILL_WALL_P50_S:.0f}s / max "
          f"{RAW_BACKFILL_WALL_MAX_S:.0f}s（唯一持 global 键 ⇒ 能挡住任何 phase）；"
          f"改后上限 {RAW_BACKFILL_CEILING_S:.0f}s（含 b4 预算增量）"
          f"⇒ 主链预算 = ceil(上限×1.2) = {MAIN_CHAIN_WAIT_S}s")
    print("  高优先级写方（如 03:00 复盘会话）：`--priority 100` 或 "
          "`--with-lock --priority 100 -- <命令…>`")
    try:
        h = read_holder()
        print("  当前持有者：" + holder_text(h))
    except Exception as e:                                          # noqa: BLE001
        print(f"  当前持有者：读锁失败（{type(e).__name__}: {e}）")
    q = []
    try:
        q = read_queue()
    except Exception:                                               # noqa: BLE001
        pass
    if q:
        print("  当前等待队列：" + "; ".join(
            f"{t.get('name')}(pid={t.get('pid')}, prio={int(t.get('priority') or 0)})" for t in
            sorted(q, key=lambda t: (-int(t.get("priority") or 0), float(t.get("enqueued") or 0)))))
    return 0


def _lock_probe(a) -> int:
    """写锁诊断 / 自检用：以指定身份与优先级排队取锁 → 拿到就持 `--hold` 秒再放。

    ⚠️ 与编排器主流程的差别：**不查进程表**（`check_external=None`）—— 探针只测"锁仲裁"这一件事，
    否则外部写方会让读数不可控。它**不跑任何日更步骤**，不改库。
    """
    res = acquire_queued(name=a.lock_probe, phase="probe", priority=a.priority,
                         max_wait=phase_wait_budget("probe", a.wait_writers),
                         yield_max=a.yield_max, poll=a.poll)
    # 纯 payload：`schema`/`ok` 由共享层正本 `_cli.emit_envelope` 生成（本函数不再持有私有 envelope）
    out = {"ok": bool(res["ok"]), "kind": res["kind"], "why": res["why"],
           "waited_s": res["waited"], "yielded_s": res["yielded"], "priority": a.priority,
           "name": a.lock_probe, "pid": os.getpid(), "lock": str(LOCK)}
    if res["ok"]:
        hbp = LockHeartbeat(token=res.get("token")).start()
        try:
            time.sleep(max(0.0, a.hold))
        finally:
            hbp.stop()
            release_lock(res.get("token"))
    if a.json:
        from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
        _emit_env("日更机械 --lock-probe", out["ok"],
                  extra={k: v for k, v in out.items() if k != "ok"})
    else:
        print(("✓ 拿到写锁" if out["ok"] else "✗ 没拿到写锁")
              + f"｜{a.lock_probe}(prio={a.priority})｜kind={out['kind']}｜等待 {out['waited_s']}s"
                f"｜让路 {out['yielded_s']}s｜{out['why']}")
    return 0 if res["ok"] else 3


def _with_lock(a) -> int:
    """以本进程的优先级**持锁**跑一条命令：`--with-lock [--priority N] -- <命令…>`。

    给**非本编排器的写方**用（复盘/质检会话的写操作）：它声明高优先级 ⇒ 机械 phase 会让路；
    它自己在持锁期间独占（同一 catalog 不会有两个写方）。

    🔴 2026-10-23（老板当场拍板）：本入口**也认 `--no-writer-guard`** —— 只跳过
    `check_external`（进程名启发式 = "非锁感知写方" 那半条判据），**仍然拿文件锁**
    （`acquire_queued` 的权威那半条不动）。
    起因（实测，非假想）：夜间加密历史回补的 4 个 worker 进程名就是 `加密日更.py`，
    被 `WRITERS` 认定为写方 ⇒ 整段回补期间**任何** `--with-lock` 都只能排队：
    本轮 23:22 那次等 320s+ 仍未开始，只能绕开包装直接跑命令（依据：crypto 与 rep 是两个 catalog，
    分域键本来就允许并行）。这是"逃生口只给了 phase、没给临时会话"的缺口，补的是**一致性**，
    不是把守卫拆掉：文件锁仍独占 ⇒ "同一 catalog 两个写方"这条硬约束不变。
    口径：**每次用都要在报告里写明理由**（我改完必须把护栏有没有变单列进报告）。
    """
    cmd = [x for x in (a.cmd or []) if x != "--"]
    if not cmd:
        print("✗ --with-lock 需要一条命令：`--with-lock [--priority N] -- <命令…>`", file=sys.stderr)
        return 2
    name = a.lock_name or "外部写方"
    _lk = a.lock_key or "global"                # 临时会话**缺省 global**（挡住全部域 / 被全部域挡）
    set_lock_key(_lk)
    # `--no-writer-guard` ⇒ 只关掉"进程名启发式"（check_external），**文件锁照拿**（权威那半条不动）
    _ext = (lambda k=_lk: []) if a.no_writer_guard else (lambda k=_lk: other_writer_running() + lockfile_holders(k))
    res = acquire_queued(name=name, phase="with-lock", priority=a.priority,
                         max_wait=phase_wait_budget("with-lock", a.wait_writers),
                         yield_max=a.yield_max, poll=a.poll,
                         check_external=_ext)
    if not res["ok"]:
        p = write_giveup_record("with-lock", res)
        print(f"✗ {name} 没拿到写锁：{res['why']}（kind={res['kind']}，等待 {res['waited']}s）⇒ rc=3；台账：{p}")
        return 3
    hbw = LockHeartbeat(token=res.get("token")).start()
    print(f"✓ {name}(prio={a.priority}) 持锁运行：{subprocess.list2cmdline(cmd)}"
          f"（等待 {res['waited']}s）"
          + ("｜⚠️ --no-writer-guard：跳过进程表启发式（文件锁仍独占）" if a.no_writer_guard else ""),
          flush=True)
    rc = 125
    try:
        try:
            p = subprocess.run(cmd, cwd=str(ROOT))
            rc = p.returncode
        except Exception as e:                                      # noqa: BLE001
            print(f"✗ 启动失败：{type(e).__name__}: {e}", file=sys.stderr)
            rc = 125
    finally:
        hbw.stop()
        release_lock(res.get("token"))
    print(f"✓ 释放写锁（命令 rc={rc}）")
    return rc


def _selftest() -> int:
    """编排器自身的负例自检 —— 每条都**能红**（项目铁律：判据要能变红才算数）。"""
    global STATE, LOCK, QUEUE      # ⑧ 组要把锁/票据换到临时目录（**绝不碰产线那把锁**），跑完还原
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("日更机械 自检：")
    # ① **守卫名单必须真的能命中**：写错一个脚本名 ⇒ 守卫永不触发 ⇒ "看着判了其实没判"
    # 🔴 2026-10-20 性能修（门禁体系评估轮，实测驱动）：原实现对**每个** .py 写方各做一次
    #    `any(ROOT.glob(f"**/{w}"))` = **全仓递归遍历 ×10**。实测单次 1.6~4.3s（热，`any()` 命中
    #    即停）、冷缓存首个 21.4s ⇒ 合计 **17.8~24.7s，占本自检墙钟 44.7s 的 40~55%**
    #    （证据 `工作区\门禁性能评估_20261020\_t1_结论.md` §1）。
    #    修法 = **一次 `os.walk` 建 `normcase(basename)` 索引**，10 次查找退化成集合查询
    #    （实测 17.80s → 2.57s，-85%；自检 44.7s → ≈29s）。**判据语义逐位等价**，
    #    对拍脚本：`_t1_a2_等价性对拍.py`（真仓 24 探针 + 合成夹具，三实现逐位一致）。
    #    ⚠️ 两个必须守住的点（对拍里都踩过）：
    #      1. `Path.glob` 在 Windows 上**大小写不敏感**（`分钟腾讯日更.PY` 能命中）⇒ 索引必须
    #         `os.path.normcase`，否则真写方会**漏判**（= 判据变松，属放宽红线）；
    #      2. 遍历面仍是 **ROOT 全树**（含点号/隐藏目录，与 `**/` 一致）—— 不许"只扫 scripts\v2"。
    # 🔴 2026-11-06（b4 两红归因）：遍历面**保留全树**，但**剪掉 junction/reparse** ——
    #    工作区 260 个 junction 通向 `G:\A-data_archive`（机械盘），实测占 walk 的 46,731 文件/
    #    15,919 目录、41.38s→13.62s（-67%）、自检 98.33s→83.33s；判据结果不变（见
    #    `walk_basenames` 的注释）。⚠️ 这是**更严**：存档里的旧同名副本不再能冒充"写方还在"。
    # 🔴 2026-11-18（自检瘦身轮）：本段冷缓存实测 54.5s，试过"集齐写方名就提前收工"，
    #    **被 ①c 抓红**（`skipped` 归零 ⇒ 与工作区深度1 独立计数对不上）⇒ 已回退，见
    #    `walk_basenames` docstring。要再提速只能换路子（别再打遍历面/提前收工的主意）。
    _repo_names, _skipped_links = walk_basenames(ROOT)
    miss = []
    for w in WRITERS:
        if not w.endswith(".py"):
            continue
        if os.path.normcase(w) not in _repo_names:
            miss.append(w)
    chk("并发守卫名单里的脚本都在盘上（写错名 ⇒ 守卫永不命中）", not miss, miss)

    # ①b **剪枝语义必须有牙**（2026-11-06 b4 两红归因；Lead 要求的"能变红的对拍"）
    #    夹具：假仓根下 `live/`（真目录）与 `arch/`（假的 junction 指向存档）各放一个写方。
    #    · 剪枝生效 ⇒ `arch/` 里的**幽灵写方看不见**（也不该看见：那是存档旧副本）；
    #    · 把剪枝删掉（`skip_reparse=False` / 删掉 `dn[:] = keep`）⇒ 看得见 ⇒ ①②必红。
    #    负例自证（①b'）：不剪枝时幽灵写方**确实在**索引里 —— 证明 ①b 不是恒真。
    #    ⚠️ 夹具必须**真的模拟 os.walk 的递归语义**（yield 之后按**被就地改过的** `dn` 递归）：
    #    首版写成硬编码 yield 序列，剪枝对它无效 ⇒ ①b 恒红（2026-11-06 实测，正是这条被自己抓到）。
    def _fake_scan(_top):
        tree = {"live": {"real_writer.py": None},        # None = 文件；dict = 子目录
                "arch": {"ghost_writer.py": None}}

        def _rec(rel, node):
            dn = [k for k, v in node.items() if v is not None]
            fn = [k for k, v in node.items() if v is None]
            yield (os.path.join("X", rel) if rel else "X"), dn, fn
            for d in dn:                    # 与 os.walk 一致：用**改后**的 dn 决定下钻
                yield from _rec(os.path.join(rel, d) if rel else d, node[d])

        yield from _rec("", tree)

    _rep = lambda p: os.path.basename(str(p)).lower() == "arch"          # noqa: E731
    _n_pruned, _sk_pruned = walk_basenames("X", scan=_fake_scan, is_reparse=_rep)
    _n_raw, _sk_raw = walk_basenames("X", skip_reparse=False, scan=_fake_scan, is_reparse=_rep)
    chk("①b 剪枝语义（夹具）：junction 里的幽灵写方看不见、且剪枝计数 +1"
        "（删剪枝 ⇒ 看得见 ⇒ 本条红）",
        ("ghost_writer.py" not in _n_pruned) and _sk_pruned == 1,
        f"names={sorted(_n_pruned)} skipped={_sk_pruned}")
    chk("①b' 夹具自证：不剪枝时那个幽灵写方**确实在**（①b 不是恒真）",
        "ghost_writer.py" in _n_raw, f"names={sorted(_n_raw)}")
    # ①c **真仓读数**：walk 的跳过数必须盖住工作区（深度 1）独立数出来的 junction 数。
    #    · 剪枝被删 ⇒ `_skipped_links` 归零而这里仍 >0 ⇒ 红；
    #    · 哪天真把 junction 全清了 ⇒ 两边都是 0 ⇒ 绿（不制造假红）。
    _n_d1 = count_reparse_dirs(ROOT / "工作区", depth=1)
    chk("①c 真仓：walk 跳过的 junction 数 ≥ 工作区（深度1）独立计数"
        "（剪枝被删 ⇒ 0 个跳过 vs %d ⇒ 红）" % _n_d1,
        (_skipped_links >= _n_d1) if _n_d1 else (_skipped_links == 0),
        f"walk 跳过 {_skipped_links} 个 / 工作区深度1 独立计数 {_n_d1} 个")

    # ② 守卫不得把自己算成"别的写方"（否则自己永远让路给自己 = 死锁）
    #    ⚠️ 首版断言写成 `"日更机械.py" not in hits` 且带 `or True`（恒真 = 假绿）；
    #    修成按 pid 断言后又**真红**了 —— 因为当时另一次运行确实在跑（守卫行为是对的，
    #    错的是断言）。现在口径：**自己的 pid 不得出现在结果里**（与"别人在不在跑"无关）。
    pids = {p for p, _ in other_writer_running()}
    chk("守卫排除自身与父进程（venv redirector 不算写方冲突）",
        os.getpid() not in pids and os.getppid() not in pids,
        f"自己/父 pid 出现在写方列表里：自己={os.getpid()} 父={os.getppid()} 列表={sorted(pids)}")

    # ②b **`rawbackfill` 必须持 global 键**（2026-10-18 实测撞锁的回归）
    #    为什么这是判据而不是注释：该 phase 的补拉命令**复用各域日更脚本**（加密日更→crypto、
    #    公告日更→ann、研报日更→rep、东财落地→biz），**每个都写 DuckLake**；一旦有人把它改回
    #    `raw`（听起来很合理："补拉只写原始层嘛"），它就与 crypto/ann/rep 的机械任务**可并发**，
    #    下一次同时跑就会撞 SQLite WAL 单写者 —— 实测症状是 c1 `cannot rollback`、
    #    c3 `database is locked`，而**两边的台账都只写"失败"，不会指向锁键这个根因**。
    chk("rawbackfill 持 global 键（它复用的补拉命令会写 crypto/ann/rep/biz 四个 catalog）",
        PHASE_LOCK.get("rawbackfill") == "global",
        f"PHASE_LOCK['rawbackfill'] = {PHASE_LOCK.get('rawbackfill')!r}（应为 'global'）")

    # ③ 依赖图完整：**每个 phase** 的 deps 都必须指向存在的步（写错 ⇒ 该步永不触发）
    #    ⚠️ 2026-10-17 口径更新（异步两族）：`ingest`/`derive` 是 `main` 的**投影**，
    #    derive 的 `4` 依赖 ingest 的 `3` 是**有意**的跨族依赖（靠晚间顺序 + 各步幂等/自愈保证，
    #    不靠编排器跨进程记账 —— 跨进程记账要引入共享状态，脆）。
    #    ⇒ 判据的"存在"改为**在 main 全集里存在**（漏一个仍然判红）。
    #    ⚠️ 这不是放宽：下面 ③c 补了更严的一条（两族并集必须恰好等于 main，漏一步即红）。
    _all_ids = {s[0] for s in build_steps("main", "20260101", "2026-01-01")}
    bad, empty = [], []
    for ph in PHASES:
        # 2026-10-31：`crypto` 是**带闸入口** —— 闸关时返回 0 步是**设计内**（不是漏步）。
        #   它的步骤集由 `cryptobatch`（强制入口）代表，故这里用 `gate=False` 取"闸开形态"。
        st = build_steps(ph, "20260101", "2026-01-01", gate=False)
        if not st:
            empty.append(ph)
            continue
        ids = {s[0] for s in st}
        # ⚠️ 软依赖写成 `~X` ⇒ 校验前必须剥掉前缀，否则 `~r1` 会被误报成"指向不存在的步"
        # 🔴 存在域 = **本 phase 的 id ∪ main 全集**：前者管 crypto/futures/research/… 这些
        #    自有 id 的独立 phase；后者管 ingest/derive 这类 main 的**投影**（它们会引用
        #    对族的 id，如 derive 的 `4` 依赖 ingest 的 `3` —— 有意为之，见 ③ 的注释）。
        bad += [(ph, s[0], d) for s in st for d in s[3] if d.lstrip("~") not in (ids | _all_ids)]
    chk(f"{len(PHASES)} 个 phase 都能构建出步骤", not empty, empty)
    chk("各 phase 的 deps 全部指向存在的步（含跨族：在 main 全集里即可）", not bad, bad)

    # ③c 异步两族的**全覆盖**（2026-10-17 加）：`ingest ∪ derive` 必须**恰好等于** `main`。
    #    🔴 为什么必须有这条：拆族后漏掉一个 id ⇒ **那一步永远不会跑**，而"某步从没跑过"在
    #    台账上表现为"它压根没出现过"，不会自己报错（门禁也要靠"该有的步"才知道缺）——
    #    这正是本项目反复吃过的"静默漏步骤"型缺陷。判据：漏一个或重复归属一个都判红。
    _ing = {s[0] for s in build_steps("ingest", "20260101", "2026-01-01")}
    _der = {s[0] for s in build_steps("derive", "20260101", "2026-01-01")}
    _miss = sorted(_all_ids - (_ing | _der))
    chk("ingest ∪ derive 覆盖 main 全部步骤（漏一个 ⇒ 那一步永远不跑）", not _miss, _miss)
    _dup = sorted((_ing & _der) - {"0"})   # "0 前置检查"两族都要（幂等只读），是唯一允许的重复
    chk("ingest/derive 不重复归属步骤（除前置检查 0）", not _dup, _dup)
    chk("两族各非空且不为全集（否则等于没拆）",
        bool(_ing) and bool(_der) and (_ing | _der) == _all_ids,
        f"ingest={len(_ing)} derive={len(_der)} main={len(_all_ids)}")

    # ③b 软依赖语义（2026-10-15 加，IMP-20261014-07）—— 走纯函数，能红
    chk("硬依赖失败 ⇒ 判为 unmet（下游跳过）", unmet_deps(["a", "b"], {"a"}) == ["a"],
        unmet_deps(["a", "b"], {"a"}))
    chk("软依赖 `~a` 上游失败 ⇒ 仍放行（部分失败不连累下游）", unmet_deps(["~a"], {"a"}) == [],
        unmet_deps(["~a"], {"a"}))
    chk("软依赖不掩盖硬依赖", unmet_deps(["~a", "b"], {"a", "b"}) == ["b"],
        unmet_deps(["~a", "b"], {"a", "b"}))
    # 2026-10-22（已知陷阱「编排器对不匹配的 --only 不 fail-fast」）：空匹配必须 fail-fast。
    # 负例化身：把 only_unmatched 改回 `return False` ⇒ 本条判红。
    # 2026-10-31：crypto phase 改成"批处理入口 + 闸"（闸关时 0 步是**正常**）⇒
    #   这里改用 `cryptobatch`（强制入口）取步骤集做 `--only` 的样本。
    _ids = [s[0] for s in build_steps("cryptobatch", "20260101", "2026-01-01")]
    chk("⑰ `--only` 空匹配 ⇒ 判为 bad_args（旧行为是「全 skipped 再报 PASS」）",
        only_unmatched({"zzz-none"}, _ids) is True, _ids)
    chk("⑰b `--only` 命中任一步 ⇒ 不算空匹配（不误拦）",
        only_unmatched({"b0"}, _ids) is False, _ids)
    chk("⑰c `--only` 未给 ⇒ 不算空匹配", only_unmatched(set(), _ids) is False, _ids)
    _rdeps = {s[0]: s[3] for s in build_steps("research", "20260101", "2026-01-01")}
    chk("research 的 r2 对 r1 是软依赖（否则 r1 部分失败会跳过派生）", "~r1" in _rdeps.get("r2", []),
        _rdeps.get("r2"))
    # 2026-10-19（DEF-20261019-06）：pools 的 p2 必须对 p1 软依赖 ——
    #   负例化身：把 p2 改回 ["p1"] ⇒ 本条判红；同时 p1 仍须非 critical（否则整轮 verdict 被它绑死）。
    _pdeps = {s[0]: s[3] for s in build_steps("pools", "20260101", "2026-01-01")}
    _pst = {s[0]: s for s in build_steps("pools", "20260101", "2026-01-01")}
    chk("pools 的 p2 对 p1 是软依赖（体检查出『到期/跨日滞后』不许挡刷新）",
        "~p1" in _pdeps.get("p2", []), _pdeps.get("p2"))
    chk("pools 的 p1 仍是非 critical（失败照样进整轮 failed ⇒ 可见，不静默）",
        _pst.get("p1", (None, None, None, None, None))[4] is False,
        _pst.get("p1", (None,) * 5)[4])
    # ③d ①对前置体检 `0` 必须是**软依赖**（2026-11-03 加，实测事故：11-02 整日 A 股没拉）。
    #    机理：`critical=False` 不影响 `unmet_deps()` —— 下游跳过只看"上游在不在 failed 里"，
    #    而 rc≠0 的步（含非 critical）都会进 failed。所以"口径写进注释"不够，**必须改依赖类型**。
    #    负例化身：把 `["~0"]` 改回 `["0"]` ⇒ ③d 判红。
    #    配套 ③d-2 钉死"不许顺手全软化"：数据步之间（①→②③⑥）仍必须是硬依赖。
    _i8 = {s[0]: s for s in build_steps("ingest", "20260101", "2026-01-01")}
    _ideps = {k: v[3] for k, v in _i8.items()}
    chk("③d ①对前置体检 0 是软依赖（体检红 ≠ 数据链断）",
        "~0" in (_ideps.get("1") or []), _ideps.get("1"))
    chk("③d-2 数据步之间仍是硬依赖（②③⑥ 对 ① 不许软化）",
        all("~1" not in (_ideps.get(k) or []) for k in ("2", "3", "6")),
        {k: _ideps.get(k) for k in ("2", "3", "6")})
    # ③d-3/③d-4/③d-5（2026-12-01，DEF-20261128-01 ①③）：derive 的派生步（7/7b/7g/9）**不许**
    #   被前置体检 `0` 的失败阻断。机理同 ③d：`critical=False` 不影响 `unmet_deps()` ——
    #   下游跳过只看"上游在不在 failed 里"。11-27~28 的现场是「体检红（加密历史空洞）⇒
    #   derive 整相位 FAIL」；验收 ③ 要的是**能变红的回归**，不是一句注释。
    #   负例化身：把 7 的 deps 改回 ["0"] ⇒ ③d-4 红；③d-5 用同一判定喂"改坏后的表"证明它**会红**
    #   （否则这条回归就是恒真断言，等于没测）。
    _dsteps = {s[0]: s for s in build_steps("derive", "20260101", "2026-01-01")}
    _ddeps = {k: list(v[3]) for k, v in _dsteps.items()}
    _DERIVED_BY_0 = ("7", "7b", "7g", "9")

    def _derived_blocked_by_step0(deps_by_id: dict) -> list:
        """假编排：体检 `0` 红、其余全绿 ⇒ 哪些派生步会被跳过（空 = 派生照跑）。"""
        return [k for k in _DERIVED_BY_0
                if unmet_deps(deps_by_id.get(k) or [], {"0"})]

    chk("③d-3 派生步 deps 里不许出现 `0`/`~0`（体检红与派生无数据依赖，不该挂它）",
        not [k for k in _DERIVED_BY_0
             if "0" in (_ddeps.get(k) or []) or "~0" in (_ddeps.get(k) or [])],
        {k: _ddeps.get(k) for k in _DERIVED_BY_0})
    chk("③d-4 假编排（体检 0 红 + A 股事实层就绪）⇒ 7/7b/7g/9 照跑，不被整体跳过",
        _derived_blocked_by_step0(_ddeps) == [], _derived_blocked_by_step0(_ddeps))
    chk("③d-5 负例：把 7 的 deps 改回 ['0'] ⇒ ③d-4 必须红（回归不是恒真）",
        _derived_blocked_by_step0(dict(_ddeps, **{"7": ["0"]})) == ["7"],
        _derived_blocked_by_step0(dict(_ddeps, **{"7": ["0"]})))
    # ③e 结论行**显式区分「关键 / 非关键」**（2026-11-20 任务 B 方案 2；2026-11-23 改词）——
    #    背景：非关键步 rc≠0 也计入 failed ⇒ verdict=FAIL（2026-10-14 起刻意如此，**不许放宽**），
    #    但人读只看到 FAIL，容易读成"关键步挂了"（11-20 derive 就是 FAIL + failed=['0'] + failed_critical=[]）。
    #    纯函数 `verdict_display()` 只拼文案：判定与退出码一行没动。
    #    负例化身：①把两个数合并回一个（不拆关键/非关键）⇒ 本断言红；
    #              ②让非 FAIL 也带括号 ⇒ ③e-2 红；
    #              ③把标签改回「可选」（= "标着可选却整轮红"）⇒ ③e-4 红。
    chk("③e 结论行把失败步拆成「关键 N / 非关键 M」（非关键步红 ≠ 关键步红，但仍是 FAIL）",
        verdict_display("FAIL", ["0"], []) == "FAIL（关键 0 / 非关键 1）",
        verdict_display("FAIL", ["0"], []))
    chk("③e-2 关键步失败同样拆分（关键 1 / 非关键 0）+ 非 FAIL 原样不打括号",
        (verdict_display("FAIL", ["6c"], ["6c"]) == "FAIL（关键 1 / 非关键 0）"
         and verdict_display("PASS", [], []) == "PASS"
         and verdict_display("PARTIAL", [], []) == "PARTIAL"),
        (verdict_display("FAIL", ["6c"], ["6c"]), verdict_display("PASS", [], [])))
    chk("③e-3 混合失败按 id 归属（关键 2 / 非关键 1），且不改 `summarize()` 的 verdict 与退出码",
        (verdict_display("FAIL", ["0", "6c", "8c"], ["6c", "8c"]) == "FAIL（关键 2 / 非关键 1）"
         and summarize([{"id": "0", "rc": 1, "critical": False},
                        {"id": "9", "rc": 0}])[0] == "FAIL"
         and exit_code(["0"], [], []) == 1),
        verdict_display("FAIL", ["0", "6c", "8c"], ["6c", "8c"]))
    # ③e-4（2026-11-23，WAIT-20261119-11 ①）：老板指出的「**不得既标可选又让整轮 FAIL**」——
    #    修法是**把词改对**（可选 → 非关键）+ 把"非关键 ≠ 可以失败"印在步表旁边，
    #    **不是**把非关键步的失败洗成非失败（那是放宽，属红线，① 里明写"不许把该红的红静默掉"）。
    #    负例化身：把 `step_tag()` 或 `verdict_display()` 任一处改回「可选」⇒ 本断言红。
    chk("③e-4 步标签不再出现「可选」，且口径说明写明「非关键 ≠ 可以失败 / 仍计入 FAIL」",
        (step_tag(True) == "关键" and step_tag(False) == "非关键"
         and "可选" not in (step_tag(True) + step_tag(False) + STEP_TAG_LEGEND)
         and "非关键" in STEP_TAG_LEGEND and "仍计入 FAIL" in STEP_TAG_LEGEND),
        (step_tag(False), STEP_TAG_LEGEND[:60]))
    # ③f（2026-11-23，派单 ① 指定的那条回归）：**人为把关键步置 rc=1 ⇒ 整轮必须 FAIL 且 rc=1**。
    #    它是 ③e-4 的护栏：只要有人为了"让非关键步别把整轮拖红"去动判定（把 critical 改 False、
    #    或让失败步不进 failed_any），这条立刻红。负例化身：`summarize()` 的 else 分支改成 `continue`。
    _sf = summarize([{"id": "5g", "rc": 1, "critical": True, "state": "fail"},
                     {"id": "7", "rc": None, "state": "skipped(上游失败 5g)"}])
    chk("③f 关键步 rc=1 ⇒ verdict=FAIL、进 failed_any/failed_critical、退出码 1（人为置红必须整轮红）",
        (_sf[0] == "FAIL" and _sf[1] == ["5g"] and _sf[2] == ["5g"]
         and exit_code(_sf[1], _sf[3], _sf[4]) == 1),
        _sf)
    # ㉙ ② 终态口径 + **真失败域点名**（2026-11-23，WAIT-20261119-11：要求"partial 与 failed 不混，
    #    且混合域场景能点名真失败域（如「真失败域=[etf]」）"）。现场：11-20/21/22 三轮 rawbackfill
    #    真红（b2/b4），但 `runs.jsonl` 的 `reason.msg` 被插件抓成「未跑完…**非失败**」= 反话。
    #    负例化身：①把门禁 `(rc=0)` 也算真失败 ⇒ ㉙a 红；②把 `rc=-9` 也算真失败 ⇒ ㉙b 红；
    #              ③把终态行挪到「未跑完…」之前 ⇒ ㉙d 红（插件又会抓到反话）。
    _gt = "--- 备份域 (rc=1) ---\n完整输出：x\n--- 指数域 (rc=0) ---\n--- 架构边界 (rc=1) ---\n"
    chk("㉙a 门禁分段头抽真失败域（rc=0 不算；重复只留一次）",
        (step_domains(_gt)["failed"] == ["备份域", "架构边界"]
         and step_domains("--- 备份域 (rc=1) ---\n--- 备份域 (rc=1) ---\n")["failed"] == ["备份域"]),
        step_domains(_gt))
    _rt = ("[速览] crypto    1218757→1218763    +6   429.0s  rc=-9  bad_rc（仍缺 0 天）\n"
           "[速览] etf         36811→36811    +0    10.3s   rc=1  bad_rc（按批/期）\n"
           "[速览] ann             355→356    +1   662.2s   rc=0  ok（仍缺 0 天）\n")
    chk("㉙b `rc=-9`(RC_NOT_FINISHED) 归「没跑完」、其余非 0 归真失败、rc=0 三族都不进",
        step_domains(_rt) == {"failed": ["etf"], "unfinished": ["crypto"],
                              "archive_pending": []},
        step_domains(_rt))
    _rt_arch = ("[速览] pool        1229→1230    +1   15.1s  rc=-9  archive_pending（按批/期）"
                " cleared=3 pending=12\n"
                "[速览] crypto    1289253→1289262    +9   429.0s  rc=-9  bad_rc（仍缺 0 天）\n")
    _ad = step_domains(_rt_arch)
    chk("㉙b-2 pool 的 -9 带 archive_pending ⇒ 进第三族（带计数）、不进没跑完；"
        "crypto 的 -9 仍进没跑完（老板：crypto 维持现状）",
        (_ad["failed"] == [] and _ad["unfinished"] == ["crypto"]
         and _ad["archive_pending"] == [{"domain": "pool", "cleared": 3, "pending": 12}]), _ad)
    chk("㉙b-3 标记缺计数 ⇒ 计数记 None（**不编 0**；未知不许写成清零）",
        step_domains("[速览] pool 1→1 +0 1s rc=-9 archive_pending（按批/期）\n")
        ["archive_pending"] == [{"domain": "pool", "cleared": None, "pending": None}])
    chk("㉙b-4 同域多行 ⇒ 只留最后一条（去重保序；不许两条 pool 计数打架）",
        len(step_domains("[速览] pool 1→1 +0 1s rc=-9 archive_pending cleared=1 pending=9\n"
                         "[速览] pool 1→2 +1 1s rc=-9 archive_pending cleared=2 pending=8\n")
            ["archive_pending"]) == 1)
    _dm = {"failed": [("b4", "备份域"), ("b4", "架构边界")],
           "unfinished": [("b1", "crypto")], "partial": False}
    _ts = terminal_summary("FAIL", 1, ["b4"], ["b1"], [], _dm)
    chk("㉙c 终态行点名真失败域 + 把「未跑完」明说成不是失败 + 末尾带 rc=",
        ("真失败域" in _ts and "备份域" in _ts and "不是失败" in _ts and _ts.endswith("rc=1")),
        _ts)
    _tp = terminal_summary("PARTIAL", 4, [], ["b1"], [], _dm)
    chk("㉙c-2 全成功 ⇒ 「全部成功」；纯未跑完 ⇒ PARTIAL + rc=4 且说清不是失败（不许写成功）",
        ("全部成功" in terminal_summary("PASS", 0, [], [], [],
                                       {"failed": [], "unfinished": [], "partial": False})
         and _tp.endswith("rc=4") and "不是失败" in _tp and "PARTIAL" in _tp),
        _tp)
    _own = open(__file__, encoding="utf-8").read()
    # ⚠️ 用 `rindex`（取**最后**一次出现）而不是 `index`：本自检自己的源码里就写着这几个字面量，
    #    `index` 会先命中**自检代码那一行**（实测 2026-11-23：`index('print("真失败域：')` 命中 5127 行，
    #    比收尾区 8170 行还早 ⇒ 位置断言恒假、自检红而代码其实是对的）。
    chk("㉙d 终态行**代码位置**排在「未跑完…（非失败）」之后（插件自下而上取 reason.msg ⇒ 反话即红）",
        (_own.rindex('print("未跑完') < _own.rindex("print(terminal_summary(")
         and _own.rindex('print("真失败域：') < _own.rindex("print(terminal_summary(")),
        "见收尾区")
    chk("㉙e 台账新增 `failed_domains`，且域是**运行时**从完整 out 抽（不是事后从截断 tail 猜）",
        ('doc["failed_domains"]' in _own and '_rec["domains"] = _dom' in _own
         and 'step_domains(out)' in _own),
        "见主循环 `_rec` 与收尾 `doc`")
    # ㉙f~㉙i：**归档滚动**第三族（🆕 2026-12-01，DEF-20261108-05 老板批）。
    #   负例化身：①把 `archive_only` 改成 `return bool(dom)` ⇒ ㉙f 红（混族也归一）；
    #             ②去掉 run_step 的 `_arch_only` 分支 ⇒ ㉙g 红（step_domains 不再生效）；
    #             ③终态行不传 archive_any ⇒ ㉙i 红（只剩归档时又写成「全部成功」，读数反话）。
    chk("㉙f 只有 archive_pending ⇒ archive_only=True；混有 failed/unfinished 一律 False",
        (archive_only({"failed": [], "unfinished": [],
                       "archive_pending": [{"domain": "pool"}]})
         and not archive_only({"failed": [], "unfinished": ["crypto"],
                               "archive_pending": [{"domain": "pool"}]})
         and not archive_only({"failed": ["备份域"], "unfinished": [],
                               "archive_pending": [{"domain": "pool"}]})
         and not archive_only({"failed": [], "unfinished": [], "archive_pending": []})
         and not archive_only(None)))
    chk("㉙g 步级归一接线：run_step 调 `normalize_archive_rc` + 归一为 (0, ok, pending=False) + `rc_raw` 留原值",
        ('normalize_archive_rc(rc, _dom' in _own
         and '(0, "ok", False) if _arch_only else (rc, state, _pend)' in _own
         and '_rec["rc_raw"] = rc' in _own))
    chk("㉙h 台账 failed_domains 落 `archive_pending`（additive，带 cleared/pending）",
        '"archive_pending": _dom["archive_pending"]' in _own)
    _ta = terminal_summary("PASS", 0, [], [], [],
                           {"failed": [], "unfinished": [], "archive_pending": []},
                           archive_any=[{"domain": "pool", "cleared": 3, "pending": 12}])
    chk("㉙i 纯归档滚动 ⇒ 终态行写「归档滚动 1 项（pool(清 3/剩 12)）·不是失败」，"
        "且**不许**写「全部成功」",
        ("归档滚动" in _ta and "pool" in _ta and "不是失败" in _ta
         and "全部成功" not in _ta and _ta.endswith("rc=0")), _ta)
    _nd = normalize_archive_rc(1, {"failed": [], "unfinished": [],
                                   "archive_pending": [{"domain": "pool"}]})
    _nd2 = normalize_archive_rc(1, {"failed": [], "unfinished": ["crypto"],
                                    "archive_pending": [{"domain": "pool"}]})
    _nd3 = normalize_archive_rc(1, {"failed": [], "unfinished": [],
                                    "archive_pending": [{"domain": "pool"}]},
                                critical=True)
    _nd4 = normalize_archive_rc(0, {"failed": [], "unfinished": [], "archive_pending": []})
    chk("㉙j 归一语义：纯归档 ⇒ (0, raw=1)；混 crypto 没跑完 / critical / rc=0 ⇒ **不归一**",
        (_nd == {"normalized": True, "rc": 0, "raw_rc": 1}
         and _nd2 == {"normalized": False, "rc": 1, "raw_rc": None}
         and _nd3 == {"normalized": False, "rc": 1, "raw_rc": None}
         and _nd4 == {"normalized": False, "rc": 0, "raw_rc": None}), (_nd, _nd2, _nd3))
    # ⑬u 财务九视图重铸必须**真的挂在日更链上**（2026-11-18 加，DEF-20261110-88）。
    #   为什么要有这条：`财务视图重铸.py` 的 docstring 声称"在役入口 = 财务免费源日更.py 的
    #   `--重建视图`、挂日更链"，而 8a 的 argv 里从来没有这个旗标 ⇒ **声明 ≠ 接线**（本项目第四例），
    #   九张财务视图（年集合 ⊇ 事实层年份，判据 `财务质检.py::T6`）实际**零日常载体**。
    #   负例化身：①把 8a2 从 `steps` 里删掉 ⇒ ⑬u 判红；②把 `--重建视图` 从 8a2 的 argv 里去掉 ⇒ 判红；
    #   ③**把旗标并进 8a 的 argv**（"看起来更省一步"的诱人改法）⇒ ⑬u-2 判红 —— 因为它在
    #   `财务免费源日更.py:699` 是互斥的 rebuild-only 模式（`:907` 重建完就 return），
    #   并进去 = 当天财务入库整段被跳过且 rc=0（静默不落数据）。
    _i8 = {s[0]: s for s in build_steps("ingest", "20260101", "2026-01-01")}
    _v8a2 = _i8.get("8a2")
    _v8a2_argv = (_v8a2 or (None, None, []))[2] or []
    chk("⑬u ⑧财务视图重铸在 ingest 步表里、argv 带 `--重建视图`（DEF-20261110-88）",
        _v8a2 is not None and "--重建视图" in _v8a2_argv, _v8a2_argv)
    chk("⑬u-2 `--重建视图` **不在** 8a 的 argv 里（rebuild-only 是互斥模式，并进去 = 财务入库整段跳过）",
        "--重建视图" not in ((_i8.get("8a") or (None, None, []))[2] or []),
        (_i8.get("8a") or (None, None, []))[2])
    chk("⑬u-3 视图重铸对 8a 是软依赖 + 非 critical（入库失败不许挡重铸、失败只记一行）",
        "~8a" in (((_v8a2 or (None, None, None, []))[3]) or []) and (_v8a2 or (None,) * 5)[4] is False,
        ((_v8a2 or (None,) * 5)[3], (_v8a2 or (None,) * 5)[4]))
    # 2026-10-22：r4 = 「因子全区间对拍（陈旧才跑）」—— 把 `--full` 这个孤儿判据接上自动保鲜。
    # 负例化身：把命令里的 `--full-if-stale` 去掉 ⇒ 本条判红（那就退回"每天跑全区间"或"没人跑"）。
    _rst = {s[0]: s for s in build_steps("research", "20260101", "2026-01-01")}
    _r4 = _rst.get("r4", (None, None, None, None, None))
    chk("⑱ research 有 r4「因子全区间对拍（陈旧才跑）」且带 `--full-if-stale`",
        "--full-if-stale" in " ".join(_r4[2] or []), (_r4[2] or [])[-2:])
    chk("⑱b r4 非 critical（因子对拍红了不该挡住研报派生）但失败仍进 failed_any",
        _r4[4] is False, _r4[4])

    # ⑳ 步骤写集声明（2026-10-26，DEF-20261026-30）—— 9b 跨域写 9 个 lake 的机械判据。
    #    负例化身（每条都能红）：删声明 ⇒ V1；argv 是 --key all 而声明 biz ⇒ V2；
    #    把 9b 从 CROSS_DOMAIN_STEPS 挪走 ⇒ V3（= "把 9b 打回 ashare 普通步"）。
    _all0, _audit = True, []
    for _ph in PHASES:
        _v = audit_step_writes(_ph, build_steps(_ph, "20260101", "2026-01-01"))
        if _v:
            _all0 = False
            _audit += _v[:2]
    chk("⑳ 全部 9 个 phase 的写集声明审计通过（声明⊇实际 且 锁键配得上写集）", _all0, _audit)
    chk("⑳a 9b 声明 = 9 个 lake 全写（`all`）且列在 CROSS_DOMAIN_STEPS",
        STEP_WRITES.get("9b") == ("all",) and "9b" in CROSS_DOMAIN_STEPS,
        (STEP_WRITES.get("9b"), sorted(CROSS_DOMAIN_STEPS)))
    _ds = build_steps("derive", "20260101", "2026-01-01")
    _nowr = {k: v for k, v in STEP_WRITES.items() if k != "9b"}
    chk("⑳b 删掉 9b 的写集声明 ⇒ V1 判红（md_tools 步必须声明）",
        any("V1" in x for x in audit_step_writes("derive", _ds, writes=_nowr)),
        audit_step_writes("derive", _ds, writes=_nowr)[:1])
    _narrow = {**STEP_WRITES, "9b": ("biz",)}
    chk("⑳c 声明写成只有 biz（而 argv 是 --key all）⇒ V2 判红（声明 ⊉ 实际）",
        any("V2" in x for x in audit_step_writes("derive", _ds, writes=_narrow)),
        audit_step_writes("derive", _ds, writes=_narrow)[:1])
    chk("⑳d 把 9b 从跨域闸门名单挪走 ⇒ V3 判红（锁键 ashare 覆盖不了 9 lake）",
        any("V3" in x for x in audit_step_writes("derive", _ds, cross=frozenset())),
        audit_step_writes("derive", _ds, cross=frozenset())[:1])
    chk("⑳e 键覆盖口径：global 覆盖 `all`，ashare 不覆盖 `all`，ashare 覆盖 biz",
        key_covers("global", {"all"}) and not key_covers("ashare", {"all"})
        and key_covers("ashare", {"biz"}) and not key_covers("fut", {"biz"}))
    chk("⑳f argv 推导：`lake-maintain --key all` ⇒ {'all'}；`--key biz` ⇒ {'biz'}；"
        "`build-biz --auto` ⇒ {'biz'}；非 md_tools 命令不推导",
        step_actual_writes(["md_tools.exe", "lake-maintain", "--key", "all"]) == {"all"}
        and step_actual_writes(["md_tools", "lake-maintain", "--key", "biz"]) == {"biz"}
        and step_actual_writes(["md_tools", "build-biz", "--auto"]) == {"biz"}
        and step_actual_writes(["python", "x.py"]) == set())

    # ④ 交易日解析（机械层所有 --date 的来源）
    d = latest_fact_day()
    chk("交易日为 8 位数字", len(d) == 8 and d.isdigit(), d)

    # ⑤ 关键步必须在 main 表里（少一步 = 整步静默跳过）
    ids_main = {s[0] for s in build_steps("main", "20260101", "2026-01-01")}
    need = {"1", "4", "5", "7", "8c", "9"}
    chk("main 关键步骤齐备（拉取/入库/派生/指标/公告/快照）", need <= ids_main, sorted(need - ids_main))

    # ⑤c 子脚本的**必填参数**不许漏（2026-10-30 实测事故：⑥d 首跑 `bad_args` rc=2）
    #    🔴 为什么单列：编排器的"步存在"检查抓不到"步的 argv 少一个必填旗标" ——
    #    那种步**每一步都跑、每一步都 bad_args**，台账只有一行 FAIL，看着像源侧问题。
    #    ⑥d 首次落地时就空跑了一轮（`东财落地.py` 无 `--date` ⇒ rc=2，0.2s）。
    #    判据 = 每个"需要日期"的步，argv 里必须出现日期占位符/旗标。
    _st_main = {s[0]: s for s in build_steps("main", "20260101", "2026-01-01")}
    _need_date = {sid: need_conf for sid, need_conf in (("6d", "--date"),)}
    _bad_date = [sid for sid, flag in _need_date.items()
                 if sid in _st_main and flag not in _st_main[sid][2]]
    chk("需要日期的子脚本步必须带日期旗标（⑥d→--date；漏了 ⇒ 每天 bad_args 空跑）",
        not _bad_date, _bad_date)
    chk("⑥d 的日期用 `{day}` 占位符（执行时解析，不是构建时写死）",
        "{day}" in _st_main["6d"][2], _st_main["6d"][2])

    # ⑥ 写锁的排他性（硬约束 4 的核心判据）—— **2026-10-15 起挪进 ⑧ 组的临时 state 目录里做**。
    # 🔴 为什么挪（实测）：原实现直接操作**产线**锁 `_state\日更\.mech.lock`，而机械层每小时都在跑
    #    ⇒ 一旦撞上（如 08:00 的加密轮）就打 `[SKIP] 写锁排他性` ⇒ **两条判据静默消失、rc 仍 0**
    #    （= 本仓最恨的那类"假绿"：不是判据坏了，而是它在该判的时候根本没判）。
    #    挪到临时目录后：既不再碰产线锁，也**不再有 SKIP 路径**（判据变严，允许）。

    # ⑦ 写方分类（2026-10-14 死锁事故的**回归**）—— 能红：把 backup 放回 WRITERS 就必 FAIL
    mt = r"E:\A-data\scripts\md_tools\target\release\md_tools.exe"
    chk("`backup auto` 不算阻塞写方（快照是纯读者，堵它就是堵死日更）",
        writer_hit(f'"{mt}" backup auto') is None, writer_hit(f'"{mt}" backup auto'))
    chk("`backup snapshot` 不算阻塞写方",
        writer_hit(f'"{mt}" backup snapshot') is None, writer_hit(f'"{mt}" backup snapshot'))
    chk("`backup restore` **算**写方（它会覆盖整仓）",
        writer_hit(f'"{mt}" backup restore --to X --yes') == "backup restore",
        writer_hit(f'"{mt}" backup restore --to X --yes'))
    chk("别的 `日更机械.py` 不算阻塞写方（否则两实例互等 = 循环等待）",
        writer_hit(r"E:\A-data\.venv\Scripts\python.exe scripts\v2\日更机械.py --phase main") is None,
        "循环等待会复现：A 等 B、B 等 A")
    chk("真正的落地脚本仍算写方（守卫没被改瞎）",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all") == "加密日更.py",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all"))
    chk("`build-biz` 仍算写方",
        writer_hit(f'"{mt}" build-biz --auto') == "build-biz",
        writer_hit(f'"{mt}" build-biz --auto'))
    # ⑦b 子步环境（2026-12-14 DEF-20261214-01 止血）—— **能红**：把 ADATA_NO_AUTO_BACKUP 从
    #    `build_step_env()` 里删掉，⑨a 立刻红（hook 拉起的快照会随任务 Job 收尾被硬杀，
    #    留残骸 + 陈旧 .auto.lock，之后 backup auto 全秒退）。
    _envx2 = build_step_env("")
    chk("⑨a 编排器给子步注入 ADATA_NO_AUTO_BACKUP=1（任务 Job 收尾会杀 hook 拉起的快照）",
        _envx2.get("ADATA_NO_AUTO_BACKUP") == "1", _envx2.get("ADATA_NO_AUTO_BACKUP"))
    chk("⑨b 子步环境仍带 ADATA_MECH_PID / PYTHONIOENCODING（没把老注入改丢）",
        bool(_envx2.get("ADATA_MECH_PID")) and _envx2.get("PYTHONIOENCODING") == "utf-8",
        (_envx2.get("ADATA_MECH_PID"), _envx2.get("PYTHONIOENCODING")))
    chk("⑨c 持锁标记原样透传（空串 = 没持锁，不许变成 'None'）",
        build_step_env("").get("ADATA_MECH_LOCK_HELD") == ""
        and build_step_env("crypto").get("ADATA_MECH_LOCK_HELD") == "crypto",
        build_step_env("").get("ADATA_MECH_LOCK_HELD"))
    # ⑦c b4 复用门禁的归一（2026-12-14 DEF-20261211-01）—— **能红**：把
    #    `normalize_gate_reuse_rc` 改成永不归一 ⇒ ⑩a 立刻红（rawbackfill 继续被别人家的红拖成 FAIL）。
    _gr_out = "复用 20261214-024112701627-27244-门禁：FAIL 2/76 个文件红了（279.2s）"
    _gr = normalize_gate_reuse_rc(1, _gr_out)
    chk("⑩a b4 复用门禁 ⇒ 步级归一为 warn（rc 记 0、rc_raw 留原值）",
        _gr["normalized"] and _gr["rc"] == 0 and _gr["raw_rc"] == 1, _gr)
    chk("⑩b 复用行必须解析出 reused_run（否则台账读不出是谁的红）",
        (_gr["info"] or {}).get("run_id") == "20261214-024112701627-27244-门禁",
        (_gr["info"] or {}).get("run_id"))
    chk("⑩c 自跑门禁（输出里没有复用行）⇒ 不归一，仍按 rc 判",
        not normalize_gate_reuse_rc(1, "--- 备份域 (rc=1) ---")["normalized"])
    chk("⑩d critical / 撞锁 / 预算收窄 ⇒ 不归一（三个例外与归档同源）",
        not normalize_gate_reuse_rc(1, _gr_out, critical=True)["normalized"]
        and not normalize_gate_reuse_rc(1, _gr_out, locked=True)["normalized"]
        and not normalize_gate_reuse_rc(1, _gr_out, budget_skip=True)["normalized"])
    # ⑤x 加密三层链写方（2026-11-18 加，外域补丁；DEF-20261110-06 / -20261113-06）：
    #   病灶：`加密事实层.py` / `加密重建.py` / `加密归档源.py` 都写 ducklake_crypto_v2 却**不在 WRITERS**
    #   ⇒ 2026-11-10 17:54 C15 报「17 单元分叉」时，真正写库的是一个既不取锁、也不在名单里的会话，
    #   从任何守卫视角看都是"没人写"。负例化身：把名字从 `WRITERS` 删掉 ⇒ 第一条立刻红；
    #   把 `("加密重建.py","--verify")` 从 `WRITERS_NOUNLOCK` 删掉 ⇒ 第二条立刻红（只读动作会平白阻塞日更）；
    #   把 `_has_flag` 的 `(^|\s)…(\s|$)` 换成 `flag in cmd` ⇒ 第三条红。
    chk("⑤x-1 加密三层链写方都在表内（`加密事实层.py` / `加密重建.py` / `加密归档源.py`）",
        all(writer_hit(f'python.exe scripts\\v2\\落地\\{s} --datasets funding --start 2026-11-17') == s
            for s in ("加密事实层.py", "加密重建.py", "加密归档源.py")),
        [writer_hit(f'python.exe scripts\\v2\\落地\\{s} --datasets funding') for s in
         ("加密事实层.py", "加密重建.py", "加密归档源.py")])
    chk("⑤x-2 `加密重建.py` 的**只读动作**不算写方（`--verify/--status/--audit/--print-ddl/--self-test*`/`--dry-run`）",
        all(writer_hit(f'python.exe scripts\\v2\\落地\\加密重建.py {f} --month 2026-09') is None
            for f in ("--verify", "--status", "--audit", "--print-ddl", "--self-test",
                      "--self-test-ledger", "--dry-run")),
        [writer_hit(f'python.exe scripts\\v2\\落地\\加密重建.py {f} --month 2026-09')
         for f in ("--verify", "--status")])
    chk("⑤x-3 只读豁免不外溢：`--dry-run-ish` / `--verify-ish` 不算旗标，写动作仍算写方",
        _has_flag("--verify-ish", "--verify") is False
        and writer_hit(r"python.exe scripts\v2\落地\加密重建.py --verify-ish --load-day 2026-11-17") == "加密重建.py",
        writer_hit(r"python.exe scripts\v2\落地\加密重建.py --verify-ish --load-day 2026-11-17"))

    # ⑭ 写方探测按 argv[1] 判（2026-11-20，DEF-20261120-14）—— 三条都能红
    #   病灶：旧口径在**整条 CommandLine** 上做子串匹配 ⇒ `门禁.py --affect scripts/v2/落地/加密归档源.py`
    #   被当成"外部写方在写"，取 crypto 锁空等 180~240s 后 rc=3（实测 2026-11-20 12:1x）。
    #   负例化身（缺一不可）：
    #     ① 把 `writer_probe` 改回整串 `w in cmd` ⇒ ⑭a 立刻红（那条只读命令又变写方）；
    #     ② 把只读入口白名单清空 ⇒ ⑭a 红；
    #     ③ 把 `WRITE_FLAGS` 清空 ⇒ ⑭c 的 `--verify --load-day` 那条红（只读旗标会盖掉写动作）；
    #     ④ 把 `--json` 塞进 `READONLY_FLAGS` ⇒ ⑭c 的 `--datasets metrics --json` 那条红（漏检真写方）。
    _ro_cmd = (r"python.exe E:\A-data\scripts\v2\质检\门禁.py "
               r"--affect scripts/v2/落地/加密归档源.py --json")
    _pr_ro = writer_probe(_ro_cmd)
    chk("⑭a 只读入口（门禁 --affect <写方脚本>）**不算**外部写方（旧口径会空等 180~240s）",
        _pr_ro["hit"] is False and _pr_ro["verdict"] == "只读入口" and writer_hit(_ro_cmd) is None,
        _pr_ro)
    _pr_w = writer_probe(r"python.exe E:\A-data\scripts\v2\落地\加密归档源.py --datasets metrics")
    chk("⑭b 反向控制：真写方仍**必须**命中；加上 `--dry-run` ⇒ 不算（自检模式）",
        _pr_w["hit"] is True and _pr_w["name"] == "加密归档源.py"
        and writer_hit(r"python.exe E:\A-data\scripts\v2\落地\加密归档源.py --datasets metrics --dry-run") is None,
        [_pr_w, writer_hit(r"python.exe scripts\v2\落地\加密归档源.py --datasets metrics --dry-run")])
    chk("⑭c `--json` **不**构成豁免（写方带 --json 仍是写方）；带写旗标时只读旗标不豁免",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --datasets metrics --json") == "加密日更.py"
        and writer_hit(r"python.exe scripts\v2\落地\加密重建.py --verify --load-day 2026-11-17") == "加密重建.py",
        [writer_hit(r"python.exe scripts\v2\落地\加密日更.py --datasets metrics --json"),
         writer_hit(r"python.exe scripts\v2\落地\加密重建.py --verify --load-day 2026-11-17")])
    chk("⑭d argv 解析不出时**回落整串**（保守：宁可多等）；判定依据可落台账（argv1/why_verdict）",
        writer_hit('python.exe -c "x 加密归档源.py"') == "加密归档源.py"
        and set(writer_probe("python.exe -c \"x 加密归档源.py\"")) >= {"hit", "name", "argv1", "verdict"}
        and "\"probe\": list(_PROBE_LAST)" in inspect.getsource(acquire_queued),
        writer_hit('python.exe -c "x 加密归档源.py"'))

    # ⑮ b9 相位锁自锁（2026-11-20，DEF-20261120-08）—— 三条都能红
    #    现象：b9（`加密重建.py --maintain`）在 cryptobatch 相位里等 244.1s 后 rc=3，
    #          等的是**它自己的父**（编排器整相位持 `crypto` 键锁，pid=19032 早入队 7843s）。
    #    正解：`_crypto_lock` 加「父确持同键锁 ⇒ 子步沿用」显式语义（**只加不放宽**）：
    #          父 `ADATA_MECH_LOCK_HELD`/`ADATA_MECH_PID` 两个变量本来就在子进程 env 里
    #          （`日更机械.py` 主流程 :7401-7405 一直传），只是 `_crypto_lock` 从没读过。
    #    负例化身：① 去掉 `acquire_crypto_lock` 里那次 `inherited_lock(m)` 调用 ⇒ ⑮a 红
    #                （退回老病：子步排队等父，244s 后 rc=3）；
    #              ② 删掉 `release_crypto_lock` 开头 `if ctx.get("inherited"): return`
    #                ⇒ ⑮a 后半红（子步把父的锁还了 ⇒ 别人能进临界区）；
    #              ③ 把「holder.pid == parent_pid」或「直系父」放掉任一 ⇒ ⑮b 红。
    _clv2 = str(ROOT / "scripts" / "v2" / "落地")
    if _clv2 not in sys.path:
        sys.path.insert(0, _clv2)
    import types as _types15
    import _crypto_lock as _cl15                                   # noqa: N813
    #: 🔴 夹具的 `args.state` **必须在建好临时 STATE 之后再拼**（DEF-20261122-02）：
    #:   `_crypto_lock.lock_audit_path()` = `Path(args.state).parent / 加密重建锁留痕.jsonl`
    #:   ⇒ 这里若拿产线 `STATE` 拼，⑮a 那条"沿用父锁"的留痕会**直接写进产线审计账**
    #:   （实测 2026-11-20 13:17 ~ 11-22 11:52 共 18 行假血缘，全部 `父(夹具·cryptobatch)`）。
    #:   所以 `_cargs15` 挪到 `globals()["STATE"] = _tmp15` 之后、用 `_tmp15` 拼（见下）。
    _saved_ext15 = _cl15._external_blockers
    _cl15._external_blockers = lambda _m: []      # 夹具：进程表维度钉空（本组只测"重入"这一个变量）
    # 🔴 `_cl15._mech()` 默认按名字 `import 日更机械` ⇒ 自检以 `__main__` 跑时会拿到**第二个**
    #    模块实例（STATE 指向产线目录）⇒ 夹具的临时 STATE 不生效、机器上真有写方时 ⑮a 假红。
    #    这里把 `_mech` 钉到当前模块（只影响本组夹具，产线路径不变）。
    _saved_mech15 = _cl15._mech
    _cl15._mech = lambda: sys.modules["__main__"]
    _saved_env15 = {k: os.environ.get(k)
                    for k in ("ADATA_MECH_LOCK_HELD", "ADATA_MECH_PID", "ADATA_LOCK_AUDIT_GUARD")}
    _pctx15 = None
    # 🔴 夹具必须**自带锁目录**：机器上真有写方持 crypto 锁时（2026-11-20 实测 pid=4932 的
    #    crypto-retry 正持锁 ⇒ ⑮a 假红），本进程根本拿不到真锁 ⇒ 这组测的就不是"重入"了。
    _saved_state15 = STATE
    _tmp15 = Path(tempfile.mkdtemp(prefix="mech_st_lock15_"))
    #: 产线审计账快照（只读）：⑮a/⑮b 跑完必须**逐字节**没动过 —— 这是 DEF-20261122-02 的判据
    _prod_aud15 = _cl15.lock_audit_path(_types15.SimpleNamespace(state=str(STATE / "加密重建_自检.json")))
    _sig15_0 = _cl15._file_sig(_prod_aud15)
    try:
        globals()["STATE"] = _tmp15
        os.environ["ADATA_LOCK_AUDIT_GUARD"] = str(_tmp15)     # 审计账只许落临时目录
        _cargs15 = _types15.SimpleNamespace(
            dry_run=False, no_lock=False, wait_writers=2,
            state=str(_tmp15 / "加密重建_自检.json"), lake_dir=str(_tmp15 / "lake"))
        # ── ⑮a 正例：本进程持 crypto 锁，env 指向自己（= 直系父）⇒ 子步沿用 ──
        set_lock_key("crypto")
        _pctx15 = acquire_queued(name="父(夹具·cryptobatch)", phase="crypto", priority=0,
                                 max_wait=3, yield_max=0, poll=0.1, quiet=True,
                                 check_external=lambda: [])
        os.environ["ADATA_MECH_LOCK_HELD"] = "crypto"
        os.environ["ADATA_MECH_PID"] = str(os.getpid())
        _t15 = time.time()
        try:
            _cctx15 = _cl15.acquire_crypto_lock(_cargs15, "maintain", script="加密重建.py")
            _e15 = ""
        except Exception as _exc15:                                # noqa: BLE001
            _cctx15, _e15 = None, f"{type(_exc15).__name__}: {_exc15}"
        _dt15 = time.time() - _t15
        _hold15 = {}
        if _cctx15 is not None:
            _cl15.release_crypto_lock(_cctx15)     # 借用来的 ⇒ 这一步**不该**还父的锁
            try:
                _hold15 = read_holder() or {}
            except Exception:                                      # noqa: BLE001
                _hold15 = {}
        chk("⑮a 同相位子步：父持 crypto 锁 ⇒ 子步**直接沿用**（不排队、<1s），且结束**不还父的锁**",
            bool(_pctx15.get("ok")) and _cctx15 is not None and bool(_cctx15.get("inherited"))
            and _dt15 < 1.0 and int(_hold15.get("pid") or 0) == os.getpid(),
            f"父={_pctx15.get('ok')}/{_pctx15.get('kind')} 子={('inherited' if _cctx15 and _cctx15.get('inherited') else (_e15 or 'none'))}"
            f" 耗时={_dt15:.3f}s 释放后 holder.pid={_hold15.get('pid')}")
        # ⑮a′ 夹具的留痕落点必须在临时目录（DEF-20261122-02：老夹具拿产线 `STATE` 拼 args.state
        #      ⇒ `父(夹具·cryptobatch)` 那 18 行假血缘就是这么进的产线审计账）
        _la15 = _cl15.lock_audit_path(_cargs15)
        try:
            _la15.resolve().relative_to(_tmp15.resolve())
            _la15_ok = True
        except Exception:                                          # noqa: BLE001
            _la15_ok = False
        chk("⑮a′ 夹具留痕落点在**临时目录**内（不往产线审计账里写假血缘）",
            _la15_ok, f"落点={_la15}")

        # ── ⑮d 「垫层父」回归（2026-11-22，DEF-20261122-01）—— b4 自锁死的真根因 ──
        #    生产实测（11-22 08:30 crypto-batch）：venv 的 `python.exe` 实为 **py.exe 垫层**
        #    （`(Get-Item .venv\Scripts\python.exe).VersionInfo.OriginalFilename` == 'py.exe'，
        #      255,200 B；`C:\adata-venv\Scripts\python.exe` 同）⇒ 子步的 `os.getppid()` 是垫层、
        #      `ADATA_MECH_PID` 是编排器 ⇒ 旧判据「只认自己或直系父」**恒不命中** ⇒ b4 排队等
        #      自己爹 245.9s 后 rc=3、b9 连坐被整树终止、业务层当日不闭合。
        #    正解：`_crypto_lock.inherited_lock` 认**真实祖先**（Toolhelp 父链 ≤ MAX_PARENT_HOPS 跳），
        #          持有者 pid 仍须等于 `ADATA_MECH_PID`、仍须活着 —— **只加识别、不放宽互斥**。
        #    负例化身：把 `inherited_lock` 里那步 `_ancestor_hops(...)` 换回 `os.getppid()` 单跳比较
        #              ⇒ ⑮d 红（② 真子进程 hops=2 拿不到、③ 双层垫层 hops=4 也拿不到）。
        _probe15 = ("import sys; sys.path.insert(0, %r)\n"
                    "import _crypto_lock as _m\n"
                    "raise SystemExit(_m._self_test())" % _clv2)
        _t15d = time.time()
        _r15d = subprocess.run([sys.executable, "-c", _probe15], env={**os.environ},
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=600)
        _o15d = (_r15d.stdout or "") + (_r15d.stderr or "")
        _m15d = re.search(r"（(\d+) 组 / (\d+) 红）", _o15d)
        chk("⑮d 子步**穿过 venv 垫层**仍能沿用父锁（`_crypto_lock._self_test()` 九组全绿："
            "② 真子进程 hops=2 / ③ 双层垫层 hops=4 / ④⑤ 负例仍被挡 / ⑦⑧⑨ 审计落地隔离）",
            _r15d.returncode == 0 and bool(_m15d) and _m15d.group(2) == "0",
            f"rc={_r15d.returncode} 组/红={(_m15d.group(1) + '/' + _m15d.group(2)) if _m15d else '?'}"
            f" 耗时={time.time() - _t15d:.1f}s｜{( (_o15d.strip().splitlines() or [''])[-1])[:60]}")

        # ── ⑮b 反向控制：假外来持有者 + env 指向"活但不是直系父"的 pid ⇒ 必须仍排队 ──
        set_lock_key("crypto")
        _fp15 = os.getppid() or 1
        _n15 = time.time()
        _atomic_write_json(LOCK, {"pid": _fp15, "priority": 0, "enqueued": _n15, "hb": _n15,
                                  "name": "假-同域外来写方(非同相位)", "phase": "crypto",
                                  "token": "t-fake15", "t": _n15})
        os.environ["ADATA_MECH_LOCK_HELD"] = "crypto"
        os.environ["ADATA_MECH_PID"] = str(os.getpid())   # 合法父身份（自己），但**不是**持有者
        _t15b = time.time()
        try:
            _bctx15 = _cl15.acquire_crypto_lock(_cargs15, "maintain", script="加密重建.py")
            _be15, _dk15 = "", ""
        except Exception as _exc15b:                               # noqa: BLE001
            _bctx15, _be15 = None, type(_exc15b).__name__
            _dk15 = str(_exc15b)
        _dt15b = time.time() - _t15b
        chk("⑮b 反向控制：**非同相位/非直系父**竞争 ⇒ 仍拒绝（先排队等预算），互斥没放宽",
            _bctx15 is None and _be15 == "LockBusy" and _dt15b >= 1.0,
            f"ctx={('none' if _bctx15 is None else 'got')} err={_be15} 耗时={_dt15b:.2f}s {_dk15[:80]}")
        # ⑮a″ 端到端判据：⑮a/⑮a′/⑮d/⑮b 全跑完，产线审计账**逐字节没动过**
        #     （负例化身：把 `_cargs15.state` 拼回产线 `STATE`、或把 `ADATA_LOCK_AUDIT_GUARD` 拆掉
        #       ⇒ 这行立刻红 —— 它比"看落点在不在临时目录"更硬：直接比文件指纹）
        _sig15_1 = _cl15._file_sig(_prod_aud15)
        chk("⑮a″ 产线审计账跑前跑后**逐字节一致**（⑮a/⑮d/⑮b 一轮不自检不污染生产留痕）",
            _sig15_1 == _sig15_0, f"前={_sig15_0} 后={_sig15_1}｜path={_prod_aud15}")
    finally:
        _cl15._external_blockers = _saved_ext15
        _cl15._mech = _saved_mech15
        for _k15, _v15 in _saved_env15.items():
            if _v15 is None:
                os.environ.pop(_k15, None)
            else:
                os.environ[_k15] = _v15
        if _pctx15 is not None and _pctx15.get("ok"):
            try:
                release_lock(_pctx15.get("token"))
            except Exception:                                      # noqa: BLE001
                pass
        try:
            LOCK.unlink()                        # 清掉 ⑮b 的假持有者
        except OSError:
            pass
        set_lock_key("global")
        globals()["STATE"] = _saved_state15       # 还原产线 state 目录
        shutil.rmtree(_tmp15, ignore_errors=True)

    # ── ⑮c 源码钉：重入必须在「取锁」里、"不还锁"必须在「放锁」里 ──
    _acq_src15 = inspect.getsource(_cl15.acquire_crypto_lock)
    _rel_src15 = inspect.getsource(_cl15.release_crypto_lock)
    # ── ⑯ b1 顺带补 metrics 待补日（DEF-20261120-09）──
    #    负例化身：把 `--pending-catchup` 从 b1 argv 拿掉 ⇒ ⑯ 必红（待补台账再没人探）；
    #              把 b1 改成 critical=False ⇒ 也红（b1 是真入库步，不许顺手降级）。
    _b1s = ({s[0]: s for s in build_steps("cryptofact", "20260101", "2026-01-01")}.get("b1") or (None, None, [], None, None, None))
    _b1argv = list(_b1s[2] or [])
    chk("⑯ b1 顺带探 metrics 待补（`--pending-catchup --pending-max 1 --pending-budget <N>`），"
        "且 b1 仍是 critical、超时未改（待补失败不许把 b1 打成红）",
        "--pending-catchup" in _b1argv
        and _b1argv[_b1argv.index("--pending-max") + 1] == "1"
        and 120 <= int(_b1argv[_b1argv.index("--pending-budget") + 1]) <= 600
        and _b1s[4] is True and float(_b1s[5]) == 1800.0,
        (_b1argv[-6:], _b1s[4], _b1s[5]))
    chk("⑮c 接线钉：`inherited_lock(` 真在 acquire_crypto_lock 里、`ctx.get(\"inherited\")` 真在 release 里",
        "inherited_lock(" in _acq_src15 and 'ctx.get("inherited")' in _rel_src15
        and "if ctx.get(\"inherited\"):" in _rel_src15.replace("'", "\""),
        f"acq={('inherited_lock(' in _acq_src15)} rel={('ctx.get(\"inherited\")' in _rel_src15)}")

    # ⑦d **crypto 两阶段**（2026-10-19 老板令「加密的增量更新只落原始层」）—— 4 条都能红
    # 🔴 为什么 `--raw-only` 不能算写方：它**不建 duckdb 连接**（自检里的 AST 断言钉死），
    #    只写原始层（gzip + os.replace，无锁；实测 8 路并发写失败 0）。旧口径只能整脚本算写方
    #    ⇒ 生产侧 8 路 `--raw-only` 回补在跑时，**任何 phase 的写锁守卫都把 8 个取数进程当写方**。
    chk("`加密日更.py --raw-only` **不算**阻塞写方（只落原始层、不碰 catalog）",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all --freqs 1d,1h "
                   r"--start 2026-10-17 --end 2026-10-19 --budget 350 --raw-only") is None,
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all --raw-only"))
    chk("`加密日更.py --from-raw` **仍算**写方（它写 ducklake_crypto）",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all --from-raw") == "加密日更.py",
        writer_hit(r"python.exe scripts\v2\落地\加密日更.py --symbols all --from-raw"))
    chk("旗标判据不误伤子串（`--raw-only-ish` 不算那个旗标）",
        _has_flag("--raw-only-ish", "--raw-only") is False and _has_flag("--raw-only", "--raw-only"),
        "子串误判会让 write 守卫永久失明")
    # ⑬b/⑬c（2026-10-20 老板令"机械只落原始层、入库放 23:00"的回归）
    #    旧形态是 c1+c1b 同 phase；现在拆成 crypto（只取数）与 cryptonight（入库+归档+质检）。
    #    这两条判据存在的意义：**谁把写库的东西加回每小时机械，谁就必须看见它变红**。
    _cst = {s[0]: s for s in build_steps("crypto", "20260101", "2026-01-01", gate=False)}
    _bst_ids = [s[0] for s in (_crypto_batch_steps() + _crypto_fact_steps())]
    chk("⑬b crypto phase = **加密批处理入口（带闸）**：闸开时与「cryptobatch+cryptofact」**同一份步骤**"
        "（2026-12-20 拆任务后 = 取数切片 + 事实链切片），闸关时 0 步 —— 不许再回到「每小时取 2 档」的滚动形态",
        [s[0] for s in _cst.values()] == _bst_ids
        and any("--raw-only" in x[2] for x in _cst.values())
        and "--load-day" in " ".join(a for x in _cst.values() for a in x[2]),
        f"实得步={sorted(_cst)} 期望={_bst_ids}")
    # ⑬b' **建步骤/自检不许有副作用**（2026-11-02 修，DEF-20261102-05）
    #   为什么：`crypto_batch_gate()` 开闸时会写 attempts+1，而 `build_steps("crypto", …)` 在
    #   `carrier_scripts()` 与自检 ⑬/⑳ 组里被**反复调用** ⇒ 一次 `--self-test` 就把当天
    #   6 次额度烧光，之后每小时的真跑全被"已试 6 次"挡在门外
    #   （2026-11-02 08:25 实测：attempts=6，而当天一次批处理都没跑 ⇒ 11-01 整天没入
    #     库，只能靠人工 `--phase cryptobatch` 补）。
    #   负例：把 `build_steps` 的 `gate_commit` 默认值改回 True，或让 gate 无条件记账 ⇒ 本条必红。
    import tempfile as _tf
    _orig_try = globals()["CRYPTO_BATCH_TRY"]
    # 🔴 2026-11-05：把「读库」与「b5 探测」两个真 IO 在自检里换掉 —— 自检**必须**
    #   与库状态/网络/库锁无关（门禁「日更编排（自检）」域每轮都跑它）。
    #   真 SQL 的可执行性单列一条 ⑬g'（真跑一次、不断言值）；分支口径用注入的假 kline/probe 钉死。
    _orig_kline, _orig_probe = globals()["crypto_kline_symbols"], globals()["crypto_b5_probe"]
    with _tf.TemporaryDirectory() as _td:
        _probe = Path(_td) / "加密批处理_尝试.json"
        _probe.write_text(json.dumps({"day": "2026-01-01", "attempts": 1}, ensure_ascii=False),
                          encoding="utf-8")
        try:
            globals()["CRYPTO_BATCH_TRY"] = _probe
            globals()["crypto_kline_symbols"] = lambda _d: 10        # 假库：该日不齐 ⇒ 走 full
            globals()["crypto_b5_probe"] = lambda **_k: (0, "自检：不探测")
            carrier_scripts()                                    # 内部遍历所有 phase
            build_steps("crypto", "20260101", "2026-01-01")       # 默认 gate_commit=False
            _a1 = json.loads(_probe.read_text(encoding="utf-8"))["attempts"]
            crypto_batch_gate(now=datetime(2026, 11, 2, 9, 0), day="2026-01-01", commit=False)
            _a2 = json.loads(_probe.read_text(encoding="utf-8"))["attempts"]
            crypto_batch_gate(now=datetime(2026, 11, 2, 9, 0), day="2026-01-01", commit=True)
            _a3 = json.loads(_probe.read_text(encoding="utf-8"))["attempts"]
            # ── ⑬n/⑬p/⑬q 组：**b5 积压闸**（2026-11-05，DEF-20261105-01）──────────────────────
            #   起点（实测 2026-11-04 生产那轮）：b5 `metrics 2026-11-02 ok=193 deferred=107`
            #   （`--budget 330 --limit 300`），而 11:15 / 15:15 两条重试都打
            #   「2026-11-03 已齐（1h 522 只 ≥ 500）⇒ 跳过」⇒ 107 个单元**无人接手**：
            #   闸只问"该日 kline 齐不齐"，从不问"b5 的活干完了没有"。
            #   本组每条都能红（负例：把 b5 分支删掉 / 改成"库齐即关" / 去掉 b5 上限 ⇒ 对应条必 FAIL）。

            def _reset_try(attempts: int = 0, b5: int = 0) -> None:
                _probe.write_text(json.dumps({"day": "2026-01-01", "attempts": attempts,
                                              "b5_attempts": b5}, ensure_ascii=False),
                                  encoding="utf-8")

            def _try_state() -> dict:
                return json.loads(_probe.read_text(encoding="utf-8"))

            _W = datetime(2026, 11, 5, 11, 15)
            _reset_try()
            _m1, _w1 = crypto_batch_gate(
                now=_W, day="2026-01-01", commit=True, kline_fn=lambda _d: 600,
                probe_fn=lambda: (527, "待办 527 个单元（metrics=524｜funding=0｜mark_price=3）"))
            _t1 = _try_state()
            chk("⑬n-1 库里该日齐（1h 600 ≥ 500）**但 b5 有积压 527 单元 ⇒ 必须开 b5 补跑通道**"
                "（旧行为只看 kline ⇒ 关闸 ⇒ 积压永远等不到 11:15/15:15 的重试）",
                _m1 == "b5" and _t1.get("b5_attempts") == 1 and _t1.get("attempts") == 0,
                (_m1, _w1, _t1))
            _sub = _crypto_batch_steps_subset(CRYPTO_B5_CHANNEL)
            _full = {s[0]: s for s in (_crypto_batch_steps() + _crypto_archive_steps()
                                       + _crypto_fact_steps())}
            chk("⑬n-2 b5 通道 = 只跑 b5/b5b/b6/b8，且各步 argv 与整表（11 步，b5/b5b/b6 现属"
                " cryptoarchive 切片）里**逐字相同**"
                "（不另写一份 ⇒ 预算/额度不会漂）；b6 **必须**在通道里（否则它每天只有 08:30 "
                "一次机会、还被 deadline 饿到 142s ⇒ rc=124）",
                [s[0] for s in _sub] == list(CRYPTO_B5_CHANNEL)
                and all(_sub[i][2] == _full[_sub[i][0]][2] for i in range(len(_sub)))
                and "b6" in CRYPTO_B5_CHANNEL
                and all(d.lstrip("~") in CRYPTO_B5_CHANNEL for s in _sub for d in s[3]),
                ([s[0] for s in _sub], [s[2] for s in _sub]))
            _reset_try()
            _m2, _w2 = crypto_batch_gate(now=_W, day="2026-01-01", commit=True,
                                         kline_fn=lambda _d: 600,
                                         probe_fn=lambda: (0, "待办 0 个单元"))
            chk("⑬n-3 库齐且 b5 **无积压** ⇒ 关（闸不许退化成「每次都开」；负例：把 ⑬n-1 的判断改成"
                "永远开 b5 ⇒ 本条 FAIL）",
                _m2 == "off" and _try_state().get("b5_attempts") == 0, (_m2, _w2, _try_state()))
            _reset_try()
            _calls = {"n": 0}

            def _probe_noisy():
                _calls["n"] += 1
                return (999, "不该被调用")

            _m3, _w3 = crypto_batch_gate(now=_W, day="2026-01-01", commit=True,
                                         kline_fn=lambda _d: 10, probe_fn=_probe_noisy)
            chk("⑬n-4 库**不齐** ⇒ full（与 b5 积压无关），且**不调用 b5 探测**（省一次子进程；"
                "负例：把探测提到数据闸之前 ⇒ 本条 FAIL）",
                _m3 == "full" and _calls["n"] == 0 and _try_state().get("attempts") == 1,
                (_m3, _w3, _calls, _try_state()))
            _reset_try()
            _m4, _w4 = crypto_batch_gate(now=_W, day="2026-01-01", commit=True,
                                         kline_fn=lambda _d: 600,
                                         probe_fn=lambda: (None, "探测失败（TimeoutExpired）"))
            chk("⑬n-5 探测失败（None）⇒ **开 b5**（fail-open：无待办时 b5 是秒级空跑，"
                "而「关闸」会让积压静默长眠；负例：把 None 当 0 ⇒ 本条 FAIL）",
                _m4 == "b5" and _try_state().get("b5_attempts") == 1, (_m4, _w4))
            _reset_try(b5=CRYPTO_B5_MAX_TRY)
            _m5, _w5 = crypto_batch_gate(now=_W, day="2026-01-01", commit=True,
                                         kline_fn=lambda _d: 600,
                                         probe_fn=lambda: (527, "待办 527 个单元"))
            chk("⑬n-6 b5 补跑今日已用满 %d 次 ⇒ 关（有积压也**不许无界重刷**）"
                % CRYPTO_B5_MAX_TRY,
                _m5 == "off" and _try_state().get("b5_attempts") == CRYPTO_B5_MAX_TRY,
                (_m5, _w5, _try_state()))
            _reset_try(attempts=CRYPTO_BATCH_MAX_TRY)
            _m6, _w6 = crypto_batch_gate(now=_W, day="2026-01-01", commit=True,
                                         kline_fn=lambda _d: 10,
                                         probe_fn=lambda: (527, "待办 527 个单元"))
            chk("⑬n-7 full 今日已试满 %d 次 ⇒ 关（**旧闸语义逐位不变**：次数闸先于数据闸）"
                % CRYPTO_BATCH_MAX_TRY,
                _m6 == "off" and _try_state().get("attempts") == CRYPTO_BATCH_MAX_TRY,
                (_m6, _w6, _try_state()))
        finally:
            globals()["CRYPTO_BATCH_TRY"] = _orig_try
            globals()["crypto_kline_symbols"] = _orig_kline
            globals()["crypto_b5_probe"] = _orig_probe
    chk("⑬b' **建步骤/自检不烧额度**：carrier_scripts()/build_steps(crypto) 不动 attempts，"
        "只有 commit=True 才 +1（旧行为一次 self-test 烧光当天 6 次 ⇒ 真跑全被闸挡）",
        _a1 == 1 and _a2 == 1 and _a3 == 2,
        f"carrier+build_steps 后={_a1}（应 1）/ commit=False 后={_a2}（应 1）/ commit=True 后={_a3}（应 2）")
    # ── ⑬f/g：b5 积压的**跨文件契约**（生产者在 `加密归档源.py` 的 dry-run 分支）──────────
    chk("⑬p-1 积压口径：三集统一读 `plan_units`（mark_price 兼容旧键 `plan_pairs`）并相加",
        crypto_b5_backlog({"datasets": {"metrics": {"plan_units": 524},
                                        "funding": {"plan_units": 36},
                                        "mark_price": {"plan_pairs": 3}}})
        == {"per": {"metrics": 524, "funding": 36, "mark_price": 3}, "total": 563},
        crypto_b5_backlog({"datasets": {"metrics": {"plan_units": 524},
                                        "funding": {"plan_units": 36},
                                        "mark_price": {"plan_pairs": 3}}}))
    chk("⑬p-2 envelope 缺 `plan_units`（命名漂移）⇒ 记 0（不是无穷大：防「读不懂就无界重跑」）",
        crypto_b5_backlog({"datasets": {"metrics": {"plan_days": 2},
                                        "funding": {}, "mark_price": {}}})["total"] == 0,
        crypto_b5_backlog({"datasets": {"metrics": {"plan_days": 2}}}))
    _arch_src = (ROOT / "scripts" / "v2" / "落地" / "加密归档源.py").read_text(encoding="utf-8")
    chk("⑬q-1 **跨文件契约**：`加密归档源.py` 的 dry-run 必须给 metrics/funding/mark_price "
        "**每个数据集**产出 `plan_units`（删/改名 ⇒ 闸永远读成 0 ⇒ 积压盲区静默复活）",
        "plan_units=_units" in _arch_src and 'agg2["plan_units"] = _units' in _arch_src
        and 'agg3["plan_units"] = len(pend)' in _arch_src,
        [ln.strip()[:80] for ln in _arch_src.splitlines() if "plan_units" in ln][:6])
    chk("⑬q-2 `crypto_kline_symbols` 的 SQL 真能跑（真库执行一次、不断言值 —— 抓 SQL 漂移）",
        isinstance(crypto_kline_symbols(crypto_batch_day()), int),
        "读 crypto lake 失败 ⇒ 闸的②数据闸会 fail-open 到 full（旧行为），但那是兜底不是正常路径")
    _nst = {s[0]: s for s in build_steps("cryptonight", "20260101", "2026-01-01")}
    chk("⑬c cryptonight 四段齐备（n0=事实层 / n1=入库 / n2=归档源 / n3=质检 / n4=维护）",
        all(k in _nst for k in ("n0", "n1", "n2", "n3", "n4"))
        and any("加密归档源" in a for x in _nst.values() for a in x[2])
        and any("加密质检" in a for x in _nst.values() for a in x[2]),
        f"实得步={sorted(_nst)} argv={ {k: v[2][:3] for k, v in _nst.items()} }")
    # ⑬d **n0/n1 共用窗口**（2026-10-28 P4.3，lead 拍板）：两条链的日期必须逐字相同。
    #     负例：n1 自己算窗口（或 n0 用 7 天窗）⇒ 立刻不等 ⇒ 红。
    _n0_days = [a for a in _nst["n0"][2] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a)]
    _n1_days = [a for a in _nst["n1"][2] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a)]
    chk("⑬d n0/n1 **共用同一窗口**（日期逐字相同、且来自 crypto_night_days()）",
        _n0_days == _n1_days == crypto_night_days(), f"n0={_n0_days} n1={_n1_days}")
    # ⑬i **cryptobatch 的关键步齐备 + 日 = UTC 昨天**（2026-10-31 老板令：废每小时、改每天一次批处理）
    #   （2026-11-18 注：step 表已 11 步，本条只钉「关键步」全集，不钉顺序/总数；b0b 的钉法见下面 ⑬i'）
    #   为什么必须有这条：b2（期望清单）/b3（day_source）是**易漏步** —— 漏了 b3，`--load-day`
    #   直接 `B1 质量标记缺失（day_source 对不上）`（2026-10-31 实测）；漏了 b2，新日根本不进台账。
    #   负例：删掉 b2/b3 任一 ⇒ 下面 all(...) 立刻 False ⇒ 红。
    _bst = {s[0]: s for s in build_steps("cryptobatch", "20260101", "2026-01-01")}
    _fst = {s[0]: s for s in build_steps("cryptofact", "20260101", "2026-01-01")}
    _b0_days = [a for a in _bst.get("b0", ("", "", []))[2]
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a)]
    chk("⑬i 加密关键步齐备（cryptobatch=取数 b0/b0b/b0c/b0d；cryptofact=事实链 b1 事实层 / b2 期望清单 / "
        "b3 day_source / b4 入库 / b7 自愈 / b8 质检 / b9 维护），且 b0 的日 = UTC 昨天（已收线）",
        all(k in _bst for k in ("b0", "b0b", "b0c", "b0d"))
        and all(k in _fst for k in ("b1", "b2", "b3", "b4", "b7", "b8", "b9"))
        and any("--emit-day-source" in a for a in _fst["b3"][2])
        and any("--refresh-inventory" in a for a in _fst["b2"][2])
        and _b0_days and set(_b0_days) == {crypto_batch_day()}
        and "--raw-only" in _bst["b0"][2],
        f"实得 cryptobatch={sorted(_bst)} cryptofact={sorted(_fst)} b0 日={_b0_days} "
        f"期望={[crypto_batch_day()]}")
    # ⑬i' **b0b = symbol_meta 注册表刷新步**（2026-11-18，DEF-20261117-01 + DEF-20261118-03）：
    #   为什么必须有这条：b0 恒 `--raw-only`（= 原始层不碰 duckdb 的契约）⇒ 注册表只有 b0b 会写。
    #   若有人把 b0b 删掉、或图省事把它并回 b0（去掉 b0 的 `--raw-only`），表 `updated_at` 与
    #   `import_log` 会**再次静默停更**（本次实测停了 6 天、靠人工重刷才转绿），而 C19c 要停更
    #   第 4 天才 WARN ⇒ "链路缺步"在 3 天内**完全不可见**。
    #   负例（任一条都当场红）：删 b0b 元组 / 把 b0 的 `--raw-only` 去掉 / argv 的 datasets 改别的。
    _b0b = _bst.get("b0b")
    _b0b_ds = (_b0b[2][_b0b[2].index("--datasets") + 1]
               if _b0b and "--datasets" in _b0b[2] else "")
    chk("⑬i' cryptobatch 有 b0b（exchangeInfo → symbol_meta **写库**）：argv 含 "
        "`--datasets symbol_meta --symbols all`、软依赖 b0、非 critical；且 b0 仍只 `--raw-only`"
        "（缺这一步 ⇒ 表 updated_at 永不动、import_log 永无行）",
        _b0b is not None
        and _b0b_ds == "symbol_meta"
        and "--symbols" in _b0b[2] and _b0b[2][_b0b[2].index("--symbols") + 1] == "all"
        and "--raw-only" not in _b0b[2]
        and _b0b[3] == ["~b0"] and _b0b[4] is False
        and 120 <= float(_b0b[5]) <= 1180          # 6h 窗口余量 = 21600 − 2300 − 其余步超时
        and "--raw-only" in _bst["b0"][2],
        f"b0b argv={_b0b[2] if _b0b else None} deps={_b0b[3] if _b0b else None} "
        f"crit={_b0b[4] if _b0b else None} tmo={_b0b[5] if _b0b else None}；"
        f"b0 仍 raw-only={'--raw-only' in _bst['b0'][2]}")
    # ⑬v **加密真值元数据的自动重生成载体**（2026-11-18，DEF-20261110-87）：
    #   为什么必须有这条：`apps/strategy/pipeline.py` 每次加密回测**自动吃**真值
    #   （`--maint-tiers` → mmr_tiers_binance.json；杠杆档位 + 下单过滤器同族），而三个生成器
    #   原先**零调度载体**（`rg` 在 tasks.json 与 本文件都 0 命中）⇒ 产物只会越放越旧，
    #   回测在过期真值上算维持保证金，**没有任何判据会红**（探针要到 90/180 天才 WARN/FAIL）。
    #   负例（任一条都当场红）：删 b0c/b0d 元组 / 去掉 b0c 的 `--refresh`（缓存无 TTL ⇒ 永远吃旧值）/
    #   把探针从 tasks.json 摘掉（killed 载体）。反方（不采用）：把三个生成器塞进 `--self-test` ——
    #   自检要跑联网重活、且已顶到门禁 300s 上限；或者让 `日更机械.py` 自己 import 它们 —— 那是
    #   把"数据取数"混进"编排器"，编排器就该只会拼 argv。
    _b0c = _bst.get("b0c")
    _b0d = _bst.get("b0d")
    _b0c_argv = (_b0c or (None, None, []))[2] or []
    _b0d_argv = (_b0d or (None, None, []))[2] or []
    chk("⑬v cryptobatch 有 b0c/b0d 两个**真值元数据重生成步**（杠杆档位+下单过滤器 / 维持保证金档位）",
        "加密杠杆与下单规则.py" in " ".join(_b0c_argv)
        and "加密维持保证金档位.py" in " ".join(_b0d_argv)
        and (_b0c or (None,) * 5)[3] == ["~b0"] and (_b0c or (None,) * 5)[4] is False
        and (_b0d or (None,) * 5)[3] == ["~b0"] and (_b0d or (None,) * 5)[4] is False
        and 60 <= float((_b0c or (None,) * 6)[5]) <= 1180
        and 60 <= float((_b0d or (None,) * 6)[5]) <= 1180,
        f"b0c argv={_b0c_argv[-3:]} deps={( _b0c or (None,)*5)[3]} tmo={(_b0c or (None,)*6)[5]}；"
        f"b0d argv={_b0d_argv[-2:]} deps={(_b0d or (None,)*5)[3]} tmo={(_b0d or (None,)*6)[5]}")
    chk("⑬v-2 b0c **必须**带 `--refresh`（`加密杠杆与下单规则.py` 的缓存无 TTL：不带就永远吃第一次的 json）",
        "--refresh" in _b0c_argv, _b0c_argv)
    _tasks_txt = ""
    try:
        _tasks_txt = (ROOT / "apps" / "dsh_data_daily" / "tasks.json").read_text(encoding="utf-8")
    except OSError:
        _tasks_txt = ""
    chk("⑬v-3 探针 `加密元数据新鲜度.py` 在 tasks.json 仍有载体（killed 载体 ⇒ 过期无人报）",
        "加密元数据新鲜度" in _tasks_txt, f"tasks.json {len(_tasks_txt)} 字符")
    # ⑬v-4 **收缩必须附证据**（2026-11-19 加，DEF-20261118-14）：
    #   病灶：b0c 首跑因 `VELODROMEUSDT`（2026-10-28 09:00 退市、末根 bar 10-27）掉出覆盖而 rc=1，
    #   而"给个 --allow-shrink 就放行"等于把覆盖判据关掉 ⇒ 改成**附证据的收缩**：
    #   被移除的符号必须 status≠TRADING 或末根 bar 早于 7 天，否则判成取数 bug 仍拒。
    #   负例化身：把 `--allow-shrink` 从 b0c argv 删掉 ⇒ 每天有退市就 rc=1（本断言红）；
    #            反过来把它加进 b0d（那个脚本没有收缩判据）也会红。
    chk("⑬v-4 b0c 带 `--allow-shrink`（收缩走「附证据放行」，不是关判据）且 b0d 不带",
        "--allow-shrink" in _b0c_argv and "--allow-shrink" not in _b0d_argv,
        f"b0c argv={_b0c_argv[-3:]} b0d argv={_b0d_argv[-2:]}")
    chk("⑬v-5 b0d 步超时 ≥ 600s（首轮 200 只 × ~1.5s 实测 300.3s；TTL 内二次跑实测 2.1s）",
        float((_b0d or (None,) * 6)[5]) >= 600,
        f"b0d tmo={(_b0d or (None,)*6)[5]}")
    # ⑬w **相位 → 载体**（2026-11-18 加，DEF-20261110-89）：
    #   病灶：`cryptonight` 是**完整可执行相位**（n0~n4 七步），但 tasks.json 里 0 条调度它 ⇒
    #   "有相位、没载体"这种半成品既不会被 cron 报错、也不会有任何判据红（单里就是这么挂着的）。
    #   口径：老板 2026-10-31 令 ⇒ 加密每天一次走 cryptobatch；cryptonight **保留作手动兜底、不删实现**
    #   ⇒ 正解是**显式登记 manual + 判据对账**，而不是删代码、也不是偷偷给它排 cron。
    #   负例化身：①给 cryptonight 在 tasks.json 加一条 cron ⇒ 声明 manual 却命中任务 ⇒ ⑬w 红；
    #   ②把 pools 的 cron 删掉 ⇒ 声明 cron 却没任务 ⇒ ⑬w 红；③PHASES 新增相位不登记 ⇒ 覆盖不全 ⇒ 红。
    _pcar_ok, _pcar_why, _pcar_detail = phase_carrier_verdict()
    chk("⑬w 相位 → 载体：声明与 tasks.json 实况一致 + 覆盖 PHASES 全集"
        "（manual 相位不许被调度、cron 相位必须有任务）",
        _pcar_ok and set(PHASE_CARRIERS) == set(PHASES),
        f"ok={_pcar_ok}；{_pcar_why or '全部一致'}；缺登记="
        f"{sorted(set(PHASES) - set(PHASE_CARRIERS))}")
    chk("⑬w-2 `cryptonight` = 手动兜底（声明 manual 且 tasks.json 里零任务；n0~n4 实现必须还在）",
        (_pcar_detail.get("cryptonight") or ("", "", []))[0] == "manual"
        and not (_pcar_detail.get("cryptonight") or ("", "", []))[2]
        and all(k in {s[0] for s in build_steps("cryptonight", "20260101", "2026-01-01")}
                for k in ("n0", "n1", "n2", "n3", "n4")),
        f"kind={(_pcar_detail.get('cryptonight') or ('',))[0]} "
        f"tasks={[i for i, _, _ in ((_pcar_detail.get('cryptonight') or ('', '', []))[2] or [])]}")
    # ⑬y **b5/b5b/b6 拆相位**（2026-11-19，老板拍板 A）：
    #   病灶：`cryptobatch` 整轮 p95 8,933.3s / 任务 `timeoutSec=9000` = **99.3%**；b0 一门 63%
    #   ⇒ 到 b5 只剩 201.57s、b5b/b6 直接 0s（11-19 台账 `budget_s=201.57 capped=true`）。
    #   口径：三步搬进新相位 `cryptoarchive`（14:00 独立任务、独立 timeout），`cryptobatch` **只减不加**；
    #   argv/步超时仍从 `_crypto_steps_all()` 切片（不许另写一份 ⇒ ⑬y-3 逐字比）。
    #   负例化身：①新相位不登记载体 / tasks.json 没那条任务 ⇒ ⑬y-1 红（⑬w 也会红）；
    #            ②把 b5 塞回 cryptobatch ⇒ ⑬y-2 红；
    #            ③`cryptoarchive` 少一步、顺序变了、或 argv 被偷偷改（比如把 budget 调大）⇒ ⑬y-3 红；
    #            ④新相位步超时之和 + 锁等待超过该任务的 timeoutSec ⇒ ⑬y-4 红。
    _arc = build_steps("cryptoarchive", "20260101", "2026-01-01")
    _arc_ids = [s[0] for s in _arc]
    _cbt_ids = [s[0] for s in build_steps("cryptobatch", "20260101", "2026-01-01")]
    _cft_ids = [s[0] for s in build_steps("cryptofact", "20260101", "2026-01-01")]
    _pcar_arc = PHASE_CARRIERS.get("cryptoarchive") or ("", "")
    chk("⑬y-1 `cryptoarchive` = **cron 载体**（声明 + tasks.json 实况 + PHASE_TASK_ID 三处对上）",
        _pcar_arc[0] == "cron" and bool(phase_carrier_tasks("cryptoarchive"))
        and PHASE_TASK_ID.get("cryptoarchive", "") == "crypto-archive-1400",
        f"kind={_pcar_arc[0]!r} tasks={phase_carrier_tasks('cryptoarchive')} "
        f"task_id={PHASE_TASK_ID.get('cryptoarchive')!r}")
    chk("⑬y-2 `cryptobatch` 只取数（b0/b0b/b0c/b0d）—— 不再含 b5/b5b/b6（归档）也不再含 "
        "b1..b4/b7..b9（事实链，2026-12-20 拆去 cryptofact）",
        not ((set(CRYPTO_ARCHIVE_IDS) | set(CRYPTO_FACT_IDS)) & set(_cbt_ids))
        and set(_cbt_ids) == {"b0", "b0b", "b0c", "b0d"},
        f"cryptobatch={_cbt_ids}")
    _pcar_fact = PHASE_CARRIERS.get("cryptofact") or ("", "")
    chk("⑬y-3a `cryptofact` = **cron 载体**（声明 + tasks.json 实况 + PHASE_TASK_ID 三处对上）",
        _pcar_fact[0] == "cron" and bool(phase_carrier_tasks("cryptofact"))
        and PHASE_TASK_ID.get("cryptofact", "") == "crypto-fact",
        f"kind={_pcar_fact[0]!r} tasks={phase_carrier_tasks('cryptofact')} "
        f"task_id={PHASE_TASK_ID.get('cryptofact')!r}")
    _all_ref = {s[0]: s for s in _crypto_steps_all()}
    chk("⑬y-2b `cryptofact` = CRYPTO_FACT_IDS 且顺序/argv 与整表逐字相同（只切片不另写）",
        _cft_ids == list(CRYPTO_FACT_IDS)
        and all(s[2] == (_all_ref.get(s[0]) or (None, None, []))[2]
                for s in build_steps("cryptofact", "20260101", "2026-01-01")),
        _cft_ids)
    chk("⑬y-3 `cryptoarchive` **恰好** = b5/b5b/b6 且顺序不变、argv 与整表逐字相同、deps 夹空",
        _arc_ids == list(CRYPTO_ARCHIVE_IDS)
        and all(s[2] == (_all_ref.get(s[0]) or (None, None, []))[2] for s in _arc)
        and all(not s[3] for s in _arc),
        f"cryptoarchive={_arc_ids} argv_same="
        f"{[s[2] == (_all_ref.get(s[0]) or (None, None, []))[2] for s in _arc]}")
    _arc_wait = phase_wait_budget("cryptoarchive")
    _arc_sum = sum(s[5] for s in _arc)
    _arc_tmo = _task_timeout_sec(PHASE_TASK_ID.get("cryptoarchive", ""))
    chk("⑬y-4 `cryptoarchive` 墙钟上界 = 锁等待 + 步超时之和 ≤ 该任务的 timeoutSec（真读 tasks.json）",
        _arc_tmo > 0 and _arc_wait + _arc_sum <= _arc_tmo,
        f"wait={_arc_wait}s + 步超时={_arc_sum}s = {_arc_wait + _arc_sum}s"
        f" vs 任务 timeoutSec={_arc_tmo}s")
    _fact_wait = phase_wait_budget("cryptofact")
    _fact_sum = sum(s[5] for s in build_steps("cryptofact", "20260101", "2026-01-01"))
    _fact_tmo = _task_timeout_sec(PHASE_TASK_ID.get("cryptofact", ""))
    chk("⑬y-5 `cryptofact` 墙钟上界 = 锁等待 + 步超时之和 ≤ 该任务的 timeoutSec（真读 tasks.json）",
        _fact_tmo > 0 and _fact_wait + _fact_sum <= _fact_tmo,
        f"wait={_fact_wait}s + 步超时={_fact_sum}s = {_fact_wait + _fact_sum}s"
        f" vs 任务 timeoutSec={_fact_tmo}s")
    # ⑬z **探测失败必须留痕**（2026-11-19，Lead 批）：fail-open 照跑是行为、留痕是判据面。
    #   负例化身：①把 `_PROBE_ALERTS.append(rec)` 删掉 ⇒ ⑬z-1 红（台账 `alerts` 永远空）；
    #            ②把 `write_alarm(...)` 删掉 ⇒ ⑬z-2 红（`--alarms` 查不到 probe_failed）；
    #            ③只解析 rc、不解析 `stderr 末行` ⇒ ⑬z-3 红（告警里没有那行，事后查不出真因）。
    import tempfile as _tfp                                           # noqa: PLC0415
    _zdir = Path(_tfp.mkdtemp(prefix="mech_st_probe_alert_"))
    _zn0 = len(_PROBE_ALERTS)
    _zrec = probe_fail_alert(
        "探测失败（rc=1，stdout 无 envelope；stderr 末行=UnboundLocalError: cannot access local variable "
        "'_t0' where it is not associated）", phase="crypto", cmd="加密归档源.py --dry-run --json",
        state_dir=_zdir)
    chk("⑬z-1 探测失败记进 `_PROBE_ALERTS`（台账 `alerts` 的来源），字段解析出 rc/stderr 末行/命令",
        len(_PROBE_ALERTS) == _zn0 + 1 and _zrec.get("kind") == "probe_failed"
        and _zrec.get("rc") == 1 and "_t0" in (_zrec.get("stderr_last") or "")
        and "加密归档源.py" in (_zrec.get("cmd") or ""), repr(_zrec)[:200])
    _zal = read_alarms(days=1, state_dir=_zdir)
    chk("⑬z-2 同时落 `告警.jsonl`（`--alarms` 读得回来、kind=probe_failed、带 stderr 末行）",
        any(r.get("kind") == "probe_failed" and "_t0" in str(r.get("stderr_last") or "")
            for r in _zal), repr(_zal)[:200])
    chk("⑬z-3 告警条目里 `cmd` 与 `detail` 都在（事后能回答「哪个脚本、什么错」）",
        bool((_zal or [{}])[0].get("cmd")) and "探测失败" in str((_zal or [{}])[0].get("detail") or ""),
        repr((_zal or [{}])[0])[:200])
    _PROBE_ALERTS[:] = _PROBE_ALERTS[:_zn0]        # 自检不污染真跑台账
    import shutil as _shp9                                           # noqa: PLC0415
    _shp9.rmtree(_zdir, ignore_errors=True)        # 临时 state 目录用完即删
    # ⑬x **内存守卫拒绝的机器标记**（P2 生产者侧契约，2026-11-19；引擎 dev-writeback 侧消费）：
    #   格式钉死 `ADATA_SKIP code=memory_guard mem=<1位小数> limit=<整数> avail_gb=<1位小数>`；
    #   纯 ASCII、独占一行、无前导空格、键序固定；三个数必须与 `check_or_die(stats=…)` **同一份采样**。
    #   负例化身：①行内多一个空格/引号/单位（`mem=94.8%`）⇒ ⑬x-1 红；②键序换位 ⇒ ⑬x-1 红；
    #            ③去掉 `stats=` 出参、改成外面再调一次 `mem()` 重采 ⇒ 采样漂了 ⑬x-2 的「两处数字一致」就红；
    #            ④把环境钩子当成放宽开关（不取 min）⇒ ⑬x-3 红（红线被 200 顶掉）。
    _mk94 = memory_skip_marker({"used_pct": 94.8, "limit": 85.0, "avail_gb": 1.6}, 85.0)
    chk("⑬x-1 内存拒绝标记格式钉死（纯 ASCII / 键序 code→mem→limit→avail_gb / 1 位小数 / 无引号无单位）",
        _mk94 == "ADATA_SKIP code=memory_guard mem=94.8 limit=85 avail_gb=1.6"
        and bool(re.match(r"^ADATA_SKIP\s", _mk94)) and _mk94 == _mk94.strip()
        and "  " not in _mk94 and _mk94.isascii(), repr(_mk94))
    # ⑬x-2 假守卫拒绝一次（**零子进程、零副作用**：`memory_gate(check=…)` 注入假守卫）。
    #   验三件：rc=75 / 标记独占一行且全匹配正则 / 标记里的数字与守卫自己报的那行**同源**。
    _xcap: list = []

    def _fake_deny(*, limit: float = 0.0, quiet: bool = False, stats: dict | None = None):
        _xcap.append(float(limit))
        if stats is not None:                      # 真 check_or_die(stats=…) 也是这么填的
            stats.update(used_pct=94.8, avail_gb=1.6, limit=limit)
        return False, f"内存自检：占用 94.8% / 红线 {limit:.0f}%（可用 1.6 GB） ✗"

    import contextlib as _ctx
    _xbuf = io.StringIO()
    with _ctx.redirect_stdout(_xbuf):
        _xrc, _xst = memory_gate(check=_fake_deny)
    _xout = _xbuf.getvalue()
    _xline = next((ln for ln in _xout.splitlines() if ln.startswith("ADATA_SKIP ")), "")
    _xre = re.fullmatch(r"ADATA_SKIP code=memory_guard mem=([\d.]+) limit=(\d+) avail_gb=([\d.]+)", _xline)
    chk("⑬x-2 假守卫拒绝：rc=75 + `ADATA_SKIP` 独占一行，且数字**取自守卫那份 stats**（不重采）",
        _xrc == 75 and bool(_xre) and _xst.get("used_pct") == 94.8
        and float(_xre.group(1)) == float(f"{_xst['used_pct']:.1f}")
        and int(_xre.group(2)) == int(round(float(_xst["limit"]))) == 85
        and float(_xre.group(3)) == float(f"{_xst['avail_gb']:.1f}")
        and _xout.count("ADATA_SKIP") == 1,
        f"rc={_xrc} marker={_xline!r} stats={_xst}")
    # ⑬x-3 环境钩子**只许收紧** + 出参与判据同源：
    #   ①`ADATA_MEM_LIMIT=200` ⇒ 假守卫收到的 limit 必须仍是 85（不许被放宽成逃生门）；
    #   ②真 `check_or_die(stats=…)` 填出来的数，必须**逐位等于它自己打出来的那行**
    #     （`内存自检：占用 X% / 红线 Y%（可用 Z GB）`）—— 这才是"标记与判据同源"。
    #   ⚠️ 2026-11-19 改法（原来是"再调一次 `mem()` 比对、容差 5%/2GB"）：**那个写法在门禁里
    #     偶发红**（12 个域并发时内存 1 秒内能跳 5 个点），是断言不可靠、不是代码坏 ——
    #     改成与**同一次采样的打印行**对比，零抖动；负例化身不变：外面重采一次填 stats
    #     ⇒ 与打印行对不上（重采到的是新值）⇒ 红。
    _osave = os.environ.get("ADATA_MEM_LIMIT")
    os.environ["ADATA_MEM_LIMIT"] = "200"
    try:
        with _ctx.redirect_stdout(io.StringIO()):
            memory_gate(check=_fake_deny)
        _xlim = _xcap[-1] if _xcap else -1.0
    finally:
        if _osave is None:
            os.environ.pop("ADATA_MEM_LIMIT", None)
        else:
            os.environ["ADATA_MEM_LIMIT"] = _osave
    try:
        from 内存守卫 import check_or_die as _cod
        _sreal: dict = {}
        _sbuf = io.StringIO()
        with _ctx.redirect_stdout(_sbuf):
            _cod(limit=0.0, quiet=False, stats=_sreal)      # limit=0 ⇒ 必拒，只为拿那一份采样
        _smsg = _sbuf.getvalue()
        _sm = re.search(r"占用 ([\d.]+)% / 红线 ([\d.]+)%（可用 ([\d.]+) GB）", _smsg)
        _samestat: object = (
            _sm is not None
            and float(_sm.group(1)) == float(f"{_sreal.get('used_pct'):.1f}")
            and float(_sm.group(2)) == float(f"{_sreal.get('limit'):.0f}")
            and float(_sm.group(3)) == float(f"{_sreal.get('avail_gb'):.1f}")
            and 0.0 < float(_sreal.get("used_pct", -1)) <= 100.0
            and float(_sreal.get("avail_gb", -1)) > 0.0
            and _sreal.get("limit") == 0.0
        ) if _sm is not None else f"没打出标准行：{_smsg[:120]!r}"
    except Exception as _e:                                    # noqa: BLE001
        _samestat = f"异常 {_e}"
    chk("⑬x-3 环境钩子**只许收紧**（200 ⇒ 仍 85）+ `check_or_die(stats=…)` 出参与它打印的那行逐位同源",
        _xlim == 85.0 and _samestat is True, f"limit={_xlim} samestat={_samestat}")

    chk("⑬d' n1 已改为 `加密重建.py --load-day`（不再走 加密日更.py --from-raw）",
        "加密重建.py" in " ".join(_nst["n1"][2]) and "--load-day" in _nst["n1"][2]
        and "加密日更.py" not in " ".join(_nst["n1"][2]), _nst["n1"][2][:6])
    chk("⑬d'' n4 = `加密重建.py --maintain` 挂在 n1 之后（防文件数正反馈）",
        "n4" in _nst and "--maintain" in _nst["n4"][2] and _nst["n4"][3] == ["~n1"], _nst.get("n4"))
    # ⑬c' **n1 窗口与 c1 覆盖面对齐**（DEF-20261026-04，2026-10-26；2026-10-27 收口 end）
    #   n1 只回放**已收线**的 UTC 日 `[今天-2, 今天-1]`：
    #   负例①改回 7 天窗 ⇒ 跨度 6 ≠ 1 ⇒ 红；②缩成 0 天（只有昨天）⇒ 跨 UTC 0 点落的那批不入库 ⇒ 红；
    #   ③把 end 改回「今天(UTC)」⇒ 未收线日必然 partial ⇒ 回放侧 fail-closed 每晚必报缺原始层 ⇒ 红。
    _n1_argv = _nst["n1"][2] if "n1" in _nst else []
    _n1_start = _n1_argv[_n1_argv.index("--start") + 1] if "--start" in _n1_argv else ""
    _n1_end = _n1_argv[_n1_argv.index("--end") + 1] if "--end" in _n1_argv else ""
    try:
        _n1_span = (datetime.fromisoformat(_n1_end) - datetime.fromisoformat(_n1_start)).days
    except ValueError:
        _n1_span = -1
    _utc_today = datetime.now(timezone.utc).date()
    _end_want = (_utc_today - timedelta(days=1)).isoformat()

    # ⑫ 轮转表副本 vs 正本（**跨文件契约**）：`crypto_round_plan()` 在本文件里持有一份
    #    `CRYPTO_FREQ_ROTATION`（必须如此：两阶段要**同一组档位**，不能让子进程各按自己的启动时刻解析）。
    #    ⇒ 副本与 `加密日更.py::FREQ_ROTATION` 漂移 = "产线按 A 组取数、判据按 B 组算"，
    #    这正是 2026-10-15「产线加档、判据没加」那类缺陷。判据 = 直接读正本源码比对（能红）。
    _src_crypto = (ROOT / "scripts" / "v2" / "落地" / "加密日更.py").read_text(encoding="utf-8")
    _m = re.search(r"^FREQ_ROTATION\s*=\s*(\(.*?\))\s*$", _src_crypto, re.M)
    _canon = eval(_m.group(1)) if _m else None          # noqa: S307 —— 只 eval 本仓常量字面量
    chk("`CRYPTO_FREQ_ROTATION` 与正本 `加密日更.py::FREQ_ROTATION` 逐字一致（防两处漂移）",
        _canon == CRYPTO_FREQ_ROTATION, f"正本={_canon} 副本={CRYPTO_FREQ_ROTATION}")
    _p0 = crypto_round_plan(datetime(2026, 10, 19, 5, 30, tzinfo=timezone.utc))
    _p1 = crypto_round_plan(datetime(2026, 10, 19, 6, 30, tzinfo=timezone.utc))
    _want_lo = (datetime(2026, 10, 19, tzinfo=timezone.utc).date()
                - timedelta(days=CRYPTO_WINDOW_DAYS - 1)).isoformat()
    chk("crypto_round_plan：窗口起点 = 今天往前 CRYPTO_WINDOW_DAYS-1 天、档位按 UTC 小时轮转",
        _p0[:2] == (_want_lo, "2026-10-19") and _p0[2] == "5m,30m"
        and _p1[2] == "15m,4h", f"05:30Z={_p0} 06:30Z={_p1} 期望起点={_want_lo}")

    # ⑬e **容量模型**（2026-10-21 新增；起因见 `CRYPTO_WINDOW_DAYS` 的注释）——
    #    "小时链声称把每天的原始层落齐"这句话必须能被算术验证：
    #      日容量 = (预算 / 单请求耗时) × **每天轮数 24**（每轮那 2 档共用一份 kline 预算）
    #      日需求 = 标的数 × 窗口天数 × **周期总数 8**（每个 (标的,周期) 一个单元）
    #    要求：日容量 ≥ 日需求。任一侧漂移（窗口变大 / 预算变小 / 加档 / 加标的）即红。
    #    ⚠️ 需求是"全档"而不是"只算轮转里那 2 档"——24 轮滚完 8 档，一天下来每档都要覆盖一次。
    _n_freqs = len({f for g in CRYPTO_FREQ_ROTATION for f in g})
    _cap_per_round = CRYPTO_KLINE_BUDGET_S / CRYPTO_SEC_PER_REQUEST
    _cap_per_day = _cap_per_round * 24
    # 🔴 2026-10-26：需求必须含 **尾日补完**（`CRYPTO_TAIL_DAYS`）—— 每天那 2 档要各取
    #    "今天"+"昨天"两份；原式只算一份 ⇒ 容量"够"而实测覆盖率 20~45%。
    _need_per_day = CRYPTO_SYMBOLS_EST * (CRYPTO_WINDOW_DAYS + CRYPTO_TAIL_DAYS) * _n_freqs
    chk("⑬e 小时链容量模型：日容量 ≥ 日需求（否则原始层永远补不满 ⇒ C3/C7 天天红）",
        _cap_per_day >= _need_per_day,
        f"日容量={_cap_per_day:.0f} 单元（每轮 {_cap_per_round:.0f} × 24 轮）vs "
        f"日需求={_need_per_day} 单元（{CRYPTO_SYMBOLS_EST} 只 × "
        f"({CRYPTO_WINDOW_DAYS}+{CRYPTO_TAIL_DAYS}) 天 × {_n_freqs} 档）⇒ "
        f"余量 {_cap_per_day / _need_per_day:.2f}×")

    # ⑬ crypto 一轮的**节拍预算**：Windows 任务是每 60 分钟一次且 `MultipleInstancesPolicy=IgnoreNew`
    #    ⇒ 任何一轮 > 3600s，**下一小时的触发会被静默丢掉**（不报错、不排队，事后只有"少了一轮"）。
    #    所以"加步/加超时"必须过这一关：填满 3600 就该重新算账，而不是等它某天开始丢槽。
    _tmo = {s[0]: s[5] for s in build_steps("cryptobatch", "20260101", "2026-01-01")}
    _sum = sum(_tmo.values())
    chk("⑬ crypto 批处理步超时之和 ≤ 6h（北京 08:30 起跑 ⇒ 最迟 14:30 收尾，早于 17:00 A 股 ingest）",
        _sum <= 6 * 3600, f"合计 {_sum}s：{_tmo}")

    # ⑬f **批处理墙钟上界**（2026-10-31 改写；2026-11-12 修盲区：原式把 `CRYPTO_LOCK_WAIT_S`(240)
    #   当锁等待，但 `cryptobatch` 真用的是 `PHASE_WAIT_S` 缺省 2400 ⇒ 最坏 21,620 > 21,600 却判绿）。
    #   现在**真读** `phase_wait_budget("cryptobatch")`；未登记 ⇒ 落缺省会溢出 ⇒ 本条 fail-closed 判红
    #   （宁可红，不许静默吃缺省）。锁等待 + 步超时之和必须装进 6h 窗口。
    _cb_wait = phase_wait_budget("cryptobatch")
    chk("⑬f 批处理墙钟上界 = **真读** cryptobatch 锁等待 + 步超时之和 ≤ 6h"
        "（未登记 / 改大 ⇒ 当场红）",
        "cryptobatch" in PHASE_WAIT_S
        and _cb_wait == CRYPTO_BATCH_WAIT_S
        and _cb_wait + _sum <= 6 * 3600,
        f"wait={_cb_wait}s（已登记={'cryptobatch' in PHASE_WAIT_S}）"
        f" + {_sum} = {_cb_wait + _sum}s（上限 21600s）")
    _b0_argv = build_steps("cryptobatch", "20260101", "2026-01-01")[0][2]
    _bg = (_b0_argv[_b0_argv.index("--budget") + 1] if "--budget" in _b0_argv else "")
    # ⑬f' 2026-11-07 改：预算由 **实测 p95 推导**（p95 6,061.9s × 1.2 = 7,274 ⇒ 取整 7,320），
    #   判据从"必须等于 5400"改成"**必须等于 7,320 且 ≥ 实测 p95**" —— 谁把它调小到低于 p95，
    #   这条当场红（不许用"调小预算"来掩盖分布漂移）。
    _p95_b0_s = 6061.9
    chk("⑬f' b0 是**整日全档一次取**（--raw-only + --budget 7320（实测 p95×1.2）+ --freqs 全 8 档）",
        "--raw-only" in _b0_argv and _bg == "7320"
        and float(_bg) >= _p95_b0_s
        and any("1m,5m,15m,30m,1h,4h,8h,1d" == a for a in _b0_argv),
        f"--budget={_bg!r}（p95={_p95_b0_s}s）argv={_b0_argv[-8:]}")
    chk("⑬f''' b0 步超时 > 子进程自停预算（跑不完要以 budget_exhausted 收尾，不许被硬超时砍成 124）",
        build_steps("cryptobatch", "20260101", "2026-01-01")[0][5] > float(_bg or 0),
        f"步超时 {build_steps('cryptobatch', '20260101', '2026-01-01')[0][5]}s vs --budget {_bg}s")
    # ⑬s **b5 的产能算术**（2026-11-11，DEF-20261111-20）：metrics 的**独占窗口**必须 ≥ 908s
    #   （= 日增 684 × 实测 1.328 s/文件）；且**不许**再传 `--budget` 总预算 —— 两者混用时
    #   per-dataset 优先，但留着总预算会让后来的人以为还在按数据集切窗（11-11 就是这么饿回 700s 的）。
    #   负例：改回 `--budget 2100` ⇒ `--budget-per-dataset` 缺席 ⇒ 本断言当场红。
    _b5d = {s[0]: s for s in build_steps("cryptoarchive", "20260101", "2026-01-01")}["b5"]
    _b5argv = _b5d[2]
    _b5pd = (float(_b5argv[_b5argv.index("--budget-per-dataset") + 1])
             if "--budget-per-dataset" in _b5argv else 0.0)
    _b5_daily, _b5_sec = 684, 1.328          # 2026-11-11 08:15 批处理实测：metrics 日增（单元/天）/ 单文件成本
    chk("⑬s b5 用**每数据集预算**且 metrics 窗口 ≥ 日增×单文件成本（908s）；且不再传 --budget 总预算",
        _b5pd >= _b5_daily * _b5_sec and "--budget" not in _b5argv,
        f"--budget-per-dataset={_b5pd}s 需要 ≥{_b5_daily * _b5_sec:.0f}s；"
        f"含 --budget={'--budget' in _b5argv}；argv={_b5argv}")
    # ⑬s-2 **b5/b5b 的数据集切分**（2026-11-16）：metrics 必须独占 b5；funding+mark_price 必须
    #   在 b5b 且各自有 per-dataset 预算；三步合起来必须覆盖原三集（不许在拆步时漏掉某个数据集 ——
    #   漏了不会报错，只会"那个数据集再也没人做"，正是这类静默漏最贵）。
    #   负例：把 b5 改回 `--datasets metrics,funding,mark_price`（旧形态）⇒ 本断言当场红。
    _b5b_argv = {s[0]: s for s in build_steps("cryptoarchive", "20260101", "2026-01-01")}["b5b"][2]
    _b5_sets = (_b5argv[_b5argv.index("--datasets") + 1] if "--datasets" in _b5argv else "")
    _b5b_sets = (_b5b_argv[_b5b_argv.index("--datasets") + 1] if "--datasets" in _b5b_argv else "")
    _b5bpd = (float(_b5b_argv[_b5b_argv.index("--budget-per-dataset") + 1])
              if "--budget-per-dataset" in _b5b_argv else 0.0)
    chk("⑬s-2 b5 = 只做 metrics（独占窗）、b5b = funding+mark_price（各自 per-dataset 预算），"
        "两集合起来 == 原三集（拆步不许静默漏数据集）",
        _b5_sets == "metrics" and _b5b_sets == "funding,mark_price" and _b5bpd >= 300
        and "--budget" not in _b5b_argv
        and {*_b5_sets.split(","), *_b5b_sets.split(",")} == {"metrics", "funding", "mark_price"},
        f"b5={_b5_sets!r} b5b={_b5b_sets!r} b5b预算={_b5bpd}s；argv={_b5b_argv}")
    # ⑬t **b6 的每轮天数算术**（同上）：max_days × 实测单日 p95 必须装进 `--budget`，
    #   而 `--budget` 必须装进步超时（否则又会被硬超时砍成 124 —— 11-11 前的那个状态）。
    #   另钉一条语义：`--max-days` 只是**单轮上限**，必须 < 扫窗口 7 天（`WINDOW_DAYS`，与 C16 同口径）
    #   —— 谁把它当成"窗口"来调小（把 7 天覆盖缩成 3 天）⇒ 这条红。
    #   🔴 2026-12-01（DEF-20261111-20 ②）：钉死值从 (1,300,700) 改成 **(1,700,1200)**。
    #     理由：11-27~11-30 实测单日 391~446s > 300 ⇒ 每轮必然「预算用尽 rc=1」、7 天待补推不完；
    #     700 = 1.57×p95(446)，最坏 700+300(在飞子进程越界) = 1000 ≤ 1200。负例：改回 300/700 即红。
    #     ⚠️ 仍钉死现值（防被悄悄改回 3/1150/1200 那套"独占 1150s"的旧值）。
    _b6d = {s[0]: s for s in build_steps("cryptoarchive", "20260101", "2026-01-01")}["b6"]
    _b6argv, _b6tmo = _b6d[2], _b6d[5]
    _b6md = int(_b6argv[_b6argv.index("--max-days") + 1])
    _b6bg = float(_b6argv[_b6argv.index("--budget") + 1])
    chk("⑬t b6：`--budget` < 步超时（到点**优雅退出 rc=1**，绝不被硬超时砍成 rc=124）；"
        "max_days < 扫窗口 7 天（分批≠缩覆盖）；且 = 2026-12-01 定值 1 天/700s/步超时 1200s",
        _b6bg < _b6tmo and _b6md < 7 and (_b6md, int(_b6bg), int(_b6tmo)) == (1, 700, 1200),
        f"budget={_b6bg}s < tmo={_b6tmo}s = {_b6bg < _b6tmo}；max_days={_b6md} < 7 = {_b6md < 7}；"
        f"现值 ({_b6md}, {int(_b6bg)}, {int(_b6tmo)}) 应为 (1, 700, 1200)"
        "｜算术：单日实测 391~446s，700 = 1.57×p95；最坏 700+300 ≤ 1200")
    # ⑬t-b5 b5 的两个上限：**时间预算主导、`--limit` 只作防失控上限**（**DEF-20261111-20** ②，2026-12-02）
    #   病灶（12-02 14:00 生产）：`--limit 1200` 先于窗口 1500s 用尽 ⇒ 只差 1 个单元、rc=1/整轮 PARTIAL。
    #   负例：把 `--limit` 改回 1200（窗口 1700）⇒ ⑬t-b5 红（1200×1.33=1,596 < 1,700）；
    #        把窗口调回 1500 而额度仍 1200 ⇒ 同样红。
    _b5d = {s[0]: s for s in build_steps("cryptoarchive", "20260101", "2026-01-01")}["b5"]
    _b5argv, _b5tmo = _b5d[2], _b5d[5]
    _b5bg = float(_b5argv[_b5argv.index("--budget-per-dataset") + 1])
    _b5lim = int(_b5argv[_b5argv.index("--limit") + 1])
    _b5cap = _b5bg / CRYPTO_B5_S_PER_FILE_FLOOR
    chk("⑬t-b5 b5：`--limit` **不许先于** `--budget-per-dataset` 用尽"
        "（限额度 × 最坏 s/文件 ≥ 窗口；改回 limit 1200 ⇒ 红）",
        _b5lim * CRYPTO_B5_S_PER_FILE_FLOOR >= _b5bg,
        f"limit={_b5lim} × {CRYPTO_B5_S_PER_FILE_FLOOR}s = "
        f"{_b5lim * CRYPTO_B5_S_PER_FILE_FLOOR:.0f}s vs 窗口 {_b5bg:.0f}s"
        f"（至少需 {_b5cap:.0f} 文件额度）")
    chk("⑬t-b5-2 b5：窗口产能 ≥ 1.2×日增（acceptance ① 口径）且 budget < 步超时（到点优雅 rc=1、不许 124）",
        _b5cap >= 1.2 * CRYPTO_METRICS_DAILY and _b5bg < _b5tmo,
        f"窗口可跑 {_b5cap:.0f} 文件 vs 1.2×{CRYPTO_METRICS_DAILY}="
        f"{1.2 * CRYPTO_METRICS_DAILY:.0f}；budget={_b5bg:.0f}s < tmo={_b5tmo}s")
    chk("⑬t-b5-3 b5 现定值 = 窗口 1700s / 额度 2000 / 步超时 1900s"
        "（步超时**不跟着涨** ⇒ ⑬f 的 cryptobatch 墙钟上界一字不变）",
        (int(_b5bg), _b5lim, int(_b5tmo)) == (1700, 2000, 1900),
        f"现值 ({int(_b5bg)}, {_b5lim}, {int(_b5tmo)}) 应为 (1700, 2000, 1900)；"
        f"实测锚点：12-02 轮 1,200 文件 1,314.6s（1.096s/文件）、11-11 轮 1.328s/文件")
    # ⑬f'''' 步内心跳（2026-11-07）：b0 实测 101 分钟无任何输出 ⇒ 值班判不了"在动/卡住"。
    #   判据：①`run_step` 走带心跳的实现 ②间隔 ≤600s（10 分钟内必有采样）③心跳行含"在动/静默"。
    _src = open(__file__, encoding="utf-8").read()
    chk("⑬f'''' 步内进度心跳已接（run_step → _run_capture_with_heartbeat；间隔 ≤600s；含在动/静默判读）",
        "_run_capture_with_heartbeat(argv, sid=sid, tmo=tmo" in _src
        and STEP_HEARTBEAT_S <= 600
        and "在动" in _src and "本心跳无新增" in _src,
        f"STEP_HEARTBEAT_S={STEP_HEARTBEAT_S}s")
    chk("⑬f'' crypto phase 的锁等待上限单独收紧（不再吃全局缺省 ⇒ 光等锁就吃光整轮）",
        phase_wait_budget("crypto") == CRYPTO_LOCK_WAIT_S < DEFAULT_WAIT_S
        and "phase_wait_budget(a.phase, a.wait_writers)" in open(__file__, encoding="utf-8").read(),
        f"{CRYPTO_LOCK_WAIT_S}s < 缺省 {DEFAULT_WAIT_S}s；调用点已接（源码断言）")

    # ⑬h **cryptonight 的步超时之和必须装得进它的执行窗口**（2026-10-29 新增）。
    #   为什么（实测盲区）：⑬ 只对 `crypto`（每小时链）求和，**cryptonight 从没被算过** ——
    #   而 2026-10-29 加 n2b（覆盖缺口自愈，900s）后，cryptonight 的步超时之和从 7,660s
    #   涨到 8,560s，**没有任何判据会告诉你"这个 phase 已经填满了"**。
    #   窗口 = 23:00（本 phase 主触发）→ 02:10（DSH 卡的同一 phase 再跑一次）= **11,400s**；
    #   取 90% 作为上限（给锁等待与收尾留余量）⇒ **≤ 10,260s**。
    #   ⚠️ 这不是"预测实际耗时"（步超时是上限），而是"**再加一步就必须先算账**"的闸门 ——
    #      与 ⑬ 对 crypto 的用意完全一致。
    _tmo_cn = {s[0]: s[5] for s in build_steps("cryptonight", "20260101", "2026-01-01")}
    _sum_cn = sum(_tmo_cn.values())
    _CN_WINDOW_S = 11400          # 23:00 → 次日 02:10
    chk(f"⑬h cryptonight 步超时之和 ≤ {_CN_WINDOW_S}s 的 90%（加步先算账，别再出现"
        f"「填满了没人知道」）",
        _sum_cn <= int(_CN_WINDOW_S * 0.9),
        f"合计 {_sum_cn}s / 上限 {int(_CN_WINDOW_S * 0.9)}s：{_tmo_cn}")
    # ⑬f''' **调用点 ↔ 子脚本参数守卫**（2026-10-27 现场事故的回归，**必须留着**）：
    #   13:00 那轮 c1 直接 `bad_args: 加密日更 多余的位置参数 '1400'` —— 因为 `--round-budget`
    #   只加进了 `_KNOWN_FLAGS` 与手写 parse_args，**漏了 `guard_argv(value_flags=…)`**
    #   ⇒ 守卫把 `1400` 当位置参数（整轮 0.4s 就 FAIL）。CLI体检 的 F7（旗标 ⊆ 白名单）
    #   抓不到这一层：它只看"旗标登记了没"，不看"旗标带不带值"。
    #   ⇒ 在编排器这一侧按**子脚本源码声明**机械核对：本轮 argv 里所有"带值的旗标"
    #      必须出现在子脚本的 `value_flags=()` 里。
    _child_src = (ROOT / "scripts" / "v2" / "落地" / "加密日更.py").read_text(encoding="utf-8")
    _m_vf = re.search(r"value_flags=\((.*?)\)", _child_src, re.S)
    _child_vf = set(re.findall(r'"(--[a-z0-9-]+)"', _m_vf.group(1))) if _m_vf else set()
    _c1_argv2 = build_steps("cryptobatch", "20260101", "2026-01-01")[0][2]
    _valued = set()
    for _i, _tok in enumerate(_c1_argv2[:-1]):
        if _tok.startswith("--") and not _c1_argv2[_i + 1].startswith("--"):
            _valued.add(_tok)
    _miss = sorted(_valued - _child_vf)
    chk("⑬f''' c1 argv 的**带值旗标**全在子脚本 `guard_argv(value_flags=…)` 里（漏一个 ⇒ 子进程 bad_args）",
        bool(_child_vf) and not _miss,
        f"缺：{_miss}；子脚本 value_flags {len(_child_vf)} 个")


    # ⑬g **退出码语义**（2026-10-27 老板令：PARTIAL 单列 rc=4，1/2/3 一律不变）——
    #   ⚠️ 这条是"账本口径"，不许拿它替代判据：真失败必须仍 rc=1（优先于 4）。
    chk("⑬g 只有 pending ⇒ **rc=4**（未跑完，与真失败分开）",
        exit_code([], ["c1"], [], False) == 4, exit_code([], ["c1"], [], False))
    chk("⑬g 负例：有一处**真失败** ⇒ 仍 **rc=1**（4 不许把 1 盖掉，即便同时有 pending）",
        exit_code(["c1"], ["c2"], [], False) == 1
        and exit_code(["c1"], [], [], False) == 1,
        (exit_code(["c1"], ["c2"], [], False), exit_code(["c1"], [], [], False)))
    chk("⑬g 撞锁（busy）⇒ 仍 rc=1；让路失败 ⇒ 仍 rc=3（3 不许被 4 顶替）",
        exit_code([], [], ["c1"], False) == 1
        and exit_code([], ["c1"], [], True) == 3
        and exit_code([], [], [], True) == 3,
        (exit_code([], [], ["c1"], False), exit_code([], ["c1"], [], True)))
    chk("⑬g 全成功 ⇒ rc=0（未跑完/撞锁/失败任一存在都不许是 0）",
        exit_code([], [], [], False) == 0
        and all(exit_code(*a_, False) != 0 for a_ in
                (([], ["c"], []), (["f"], [], []), ([], [], ["b"]))),
        exit_code([], [], [], False))


    # ⑦ 结论口径（2026-10-14 实测事故的回归）：**非关键步 rc=1 必须让整轮 FAIL**
    #    事故形态：c1 失败被降级成 warn ⇒ 打印"结论 PASS：失败 0"、rc=0
    #    ⇒ 23:00 的质检任务读台账看不见这次失败。这里把三种组合钉死。
    _r = lambda i, rc, crit: {"id": i, "rc": rc, "state": ("ok" if rc == 0 else "fail"),
                              "critical": bool(crit)}
    v1, fa1, fc1, p1, _b1 = summarize([_r("c1", 1, False),
                                       {"id": "c2", "rc": None, "state": "skipped(上游失败 c1)",
                                        "critical": False}])
    chk("非关键步 rc=1（**无未跑完标记**）⇒ verdict=FAIL 且计入 failed",
        v1 == "FAIL" and fa1 == ["c1"] and p1 == [],
        f"实得 verdict={v1} failed={fa1} pending={p1}（旧实现会给出 PASS/[]）")
    chk("非关键步失败不计入 failed_critical", fc1 == [], fc1)
    v2, fa2, fc2, _, _b2 = summarize([_r("a", 0, True), _r("b", 124, True)])
    chk("关键步超时 rc=124 ⇒ FAIL 且在 failed_critical",
        v2 == "FAIL" and fa2 == ["b"] and fc2 == ["b"], (v2, fa2, fc2))
    v3, fa3, _, p3, _b3 = summarize([_r("a", 0, True),
                                     {"id": "z", "rc": None, "state": "skipped(人工)"}])
    chk("人工 --skip 不算失败（全 0 才 PASS）", v3 == "PASS" and fa3 == [] and p3 == [], (v3, fa3))

    # ══════════════════════════════════════════════════════════════════════════
    # ⑦b 「没跑完」vs「真失败」（IMP-20261015-08，老板 2026-10-15 批）
    #   加密域每小时的 c1 有两种来因：预算窗口耗尽（**设计允许**的滚动推进）与真取数失败。
    #   原先都记 failed ⇒ 复盘读数被"假失败"灌水。拆分**从严**：真失败/关键步一律仍 FAIL。
    # ══════════════════════════════════════════════════════════════════════════
    _pend_txt = "[taker_ratio] ok=147 failed=0 deferred=0\n⏱ 预算窗口耗尽 ⇒ 剩余 378 个标的**未跑**"
    chk("① 预算耗尽 + failed=0 ⇒ 判 pending（不进 failed）",
        classify_pending(_pend_txt, 1) is True)
    chk("② 预算耗尽 + failed=3 ⇒ **判真失败**（不许吞真失败）",
        classify_pending(_pend_txt + "\n[taker] failed=3", 1) is False)
    chk("③ 无标记的 rc=1 ⇒ 判真失败", classify_pending("✗ 取数失败：timeout", 1) is False)
    chk("④ rc=0 永不算 pending", classify_pending(_pend_txt, 0) is False)
    vp, fap, _, pp, _bp = summarize([{"id": "c1", "rc": 1, "critical": False, "pending": True,
                                      "state": "fail"},
                                     {"id": "c2", "rc": None, "critical": False,
                                      "state": "skipped(上游失败 c1)"}])
    chk("⑤ 只有 pending ⇒ verdict=PARTIAL（**不是 PASS**）、failed 为空",
        vp == "PARTIAL" and fap == [] and pp == ["c1"], (vp, fap, pp))
    vm, fam, _, pm, _bm = summarize([{"id": "c1", "rc": 1, "critical": False, "pending": True},
                                     {"id": "c2", "rc": 1, "critical": False, "pending": False}])
    chk("⑥ pending + 真失败 ⇒ 仍 FAIL（且两类都报出来）",
        vm == "FAIL" and fam == ["c2"] and pm == ["c1"], (vm, fam, pm))
    vc, fac, fcc, pc, _bc = summarize([{"id": "k1", "rc": 1, "critical": True, "pending": True}])
    chk("⑦ **关键步**即便有未跑完标记也判 FAIL（不接受 pending 分类）",
        vc == "FAIL" and fac == ["k1"] and fcc == ["k1"] and pc == [], (vc, fac, fcc, pc))

    # ── ⑦c 2026-10-17（Stage 0，老板当日批）：补齐 c3 / b1 的"没跑完"写法 ──────────────
    #   实测来因：c3 的 `--limit 300 已用尽`（4 天 47 次）与 b1 的 `rc=-9 预算/超时用尽`
    #   （3/3 晚）都被记成"真失败"⇒ FAIL 读数被假失败灌水。两者与 c1 是**同一语义类**。
    _c3_txt = ("[04:29:27]   ⏱ --limit 300 已用尽 ⇒ 剩余未跑\n"
               "[04:29:28] 完成：文件 0｜入库行 0｜失败 0｜未跑 2｜2.7s")
    chk("⑧ c3「--limit 用尽 ⇒ 剩余未跑」⇒ 判 pending（不进 failed）",
        classify_pending(_c3_txt, 1) is True)
    chk("⑨ c3 的机器码 code=limit_reached ⇒ 判 pending",
        classify_pending('{"ok":false,"error":{"code":"limit_reached"}}', 1) is True)
    _b1_txt = ("   ⏱ ann：rc=-9 预算/超时用尽（下一晚继续）\n"
               "判读：没跑完（3 个域预算/超时用尽，下一晚继续）—— 不是失败，别按失败排查")
    chk("⑩ b1「判读：没跑完」⇒ 判 pending",
        classify_pending(_b1_txt, 1) is True)
    chk("⑪ 同一输出里出现 code=partial_fail ⇒ **判真失败**（真失败优先，不许吞）",
        classify_pending(_c3_txt + '\n{"error":{"code":"partial_fail"}}', 1) is False)
    chk("⑫ 中文汇总行「失败 3｜未跑 2」+ 没跑完标记 ⇒ **判真失败**",
        classify_pending("完成：失败 3｜未跑 2\n判读：没跑完（1 个域预算用尽）", 1) is False)
    chk("⑬ 无任何标记的 rc=2（参数错）⇒ 判真失败",
        classify_pending("bad_args: 未知域 ['zzz']", 2) is False)

    # ── ⑦c-2 2026-10-18（包 B / D-04）：**混合收尾行**（真失败＋没跑完）必须判真失败 ─────────
    #   生产端原文（补拉原始层.py:415-421 的 FAIL 分支，real_bad 非空才走）：
    #     `   ⏱ ann：rc=-9 预算/超时用尽（下一晚继续）`
    #     `判读：FAIL（1 个域真失败，另有 1 个域没跑完）`
    #     `   ✗ crypto：rc=1 None`
    #   修前实测：裸词 `没跑完` 命中它自己的 FAIL 行、三条 blocker 全不匹配 ⇒ 判 pending
    #   ⇒ 真失败从 failed 里消失（b1 是 critical=False，享受这个分类）。
    _mix_txt = ("   ⏱ ann：rc=-9 预算/超时用尽（下一晚继续）\n"
                "判读：FAIL（1 个域真失败，另有 1 个域没跑完）\n"
                "   ✗ crypto：rc=1 None")
    chk("⑭ **混合收尾行**（真失败＋没跑完）⇒ 判真失败（D-04：旧口径吞掉真失败）",
        classify_pending(_mix_txt, 1) is False,
        f"实得 {classify_pending(_mix_txt, 1)}（True = 真失败被记成 pending）")
    _vmix, _famix, _fcmix, _pmix, _bmix = summarize(
        [{"id": "b1", "rc": 1, "critical": False, "state": "fail",
          "tail": _mix_txt.splitlines()}])
    chk("⑮ 混合收尾行在 summarize 里 ⇒ verdict=FAIL 且 b1 进 failed（不许落进 pending）",
        _vmix == "FAIL" and _famix == ["b1"] and _pmix == [] and _bmix == [],
        (_vmix, _famix, _pmix, _bmix))
    chk("⑯ 纯「没跑完」（无 真失败 字样）仍然判 pending —— 别把修复做成过度判红",
        classify_pending(_b1_txt, 1) is True and classify_pending(_mix_txt, 1) is False)

    # ── ⑦c-3 2026-10-22（IMP-20261021-04）：加密 c1 `--raw-only` 的「未跑(预算)」写法则 ─────
    #   生产端原文（`加密日更.py:2522-2526` 的收尾行）：
    #     `[raw-only] 完成：rows=27645｜301.2s = **91.8 行/s**｜请求 258 次｜原始层 258 份文件/
    #      258 个分片｜跳过已有 3291 (标的×日)｜失败 0｜未跑(预算) 645`
    #   修前实测（in-vitro 真函数）：`classify_pending(...) → False` ⇒ 2026-10-21 全天 27 轮
    #   `--phase crypto` 全记 FAIL，其中大半只是「预算用尽、下轮续」（设计允许的滚动推进）。
    #   判据方向不变：**真失败优先**（⑱ 就是这条的反例）。
    _c1_budget = ("[raw-only] 完成：rows=27645｜301.2s = **91.8 行/s**｜请求 258 次"
                  "｜原始层 258 份文件/258 个分片｜跳过已有 3291 (标的×日)｜失败 0｜未跑(预算) 645")
    chk("⑰ 加密 c1「未跑(预算)」+ 失败 0 ⇒ 判 pending（IMP-20261021-04 正例；删标记即判红）",
        classify_pending(_c1_budget, 1) is True,
        f"实得 {classify_pending(_c1_budget, 1)}（False = 预算用尽被记成真失败）")
    _c1_budget_bad = _c1_budget + "\n⚠️ 原始层写失败 1412 次（缺口待门禁/补拉发现）"
    chk("⑱ 同一行再有「原始层写失败 1412 次」⇒ **仍判真失败**（加标记不许吞真失败）",
        classify_pending(_c1_budget_bad, 1) is False,
        f"实得 {classify_pending(_c1_budget_bad, 1)}（True = 加标记把真失败一起吞了）")
    # ── ⑦c-4 2026-10-22（**prod 队友只读验收实测的 4 个吞失败面**，本轮补 3 条 blocker）────────
    chk("⑲ 「失败：3」**冒号形态** + 未跑(预算) ⇒ 判真失败（旧 `失败\\s*[1-9]` 拦不住）",
        classify_pending(_c1_budget.replace("失败 0", "失败：3"), 1) is False,
        f"实得 {classify_pending(_c1_budget.replace('失败 0', '失败：3'), 1)}")
    chk("⑲b 「3 项失败」**后置数量**形态 ⇒ 判真失败（`加密日更.py:3214` 的真实收尾行）",
        classify_pending(_c1_budget + "\n3 项失败（kline/funding/long_short）", 1) is False,
        f"实得 {classify_pending(_c1_budget + '3 项失败', 1)}")
    # ── ⑦c-5 2026-10-22（prod 验收 ⑥④）：**tail 3 行二次分类会把真失败洗成 PARTIAL** ──────────
    _v21, _f21, _, _p21, _ = summarize(
        [{"id": "c1", "rc": 1, "critical": False, "pending": False,     # 完整输出算出的真结论
          "tail": ["[raw-only] 完成：rows=1｜失败 0｜未跑(预算) 645"]}])  # 台账只剩这 3 行
    chk("㉑ 预计算 pending=False（真失败）+ tail 里只剩「未跑(预算)」⇒ **仍判 FAIL**（不许洗成 PARTIAL）",
        _v21 == "FAIL" and _f21 == ["c1"] and _p21 == [], (_v21, _f21, _p21))
    _v22, _f22, _, _p22, _ = summarize(
        [{"id": "c1", "rc": 1, "critical": False, "pending": True,
          "tail": ["[raw-only] 完成：rows=1｜失败 0｜未跑(预算) 645",
                   "⚠️ 原始层写失败 1412 次（缺口待门禁/补拉发现）"]}])
    chk("㉒ 预计算 pending=True 但 tail 带 blocker ⇒ **仍判 FAIL**（blocker 一票否决）",
        _v22 == "FAIL" and _f22 == ["c1"] and _p22 == [], (_v22, _f22, _p22))

    # ── ⑦c-6 2026-11-19（**DEF-20261119-02**）：b6 的「预算/内层超时」不许记成真失败 ──────────
    #   生产端原文（`加密覆盖自愈.py` 收尾段；2026-11-18 12:47 那轮 rc=1 309.7s 被记 failed=['b6']）：
    #     `  ⏱ 内层超时 ⇒ 2026-11-11 未补（八档全档 > 300s）｜子进程被硬砍，留给下一轮（**不算补上**）`
    #     `  ⏱ 内层超时 ⇒ funding 2026-11-11~2026-11-11 未补（统计族 REST > 300s）｜…`
    #     `[加密覆盖自愈] 复检：kline 缺 56｜统计族缺 28（补前 84）⇒ 仍有缺口，下一轮续`
    #     `  ⏱ 本轮内层超时 2 次（…）⇒ **不算通过**，下一轮续；要一次补完请把 --budget 提到…`
    #   rc=1（**不是 124**）：`--budget` 300 < 步超时 700 ⇒ 到点优雅退出（⑬t 的语义）。
    #   修前实测（in-vitro 真函数）：`classify_pending(_b6_txt, 1) → False` ⇒ 整轮 FAIL —— 而真实
    #   来因是「单日 8 档 vision + 4 统计族 ≈ 732s ≫ 300s」这个已知不可解的算术（⑬t 末行）。
    _b6_txt = ("  ⏱ 内层超时 ⇒ 2026-11-11 未补（八档全档 > 300s）"
               "｜子进程被硬砍，留给下一轮（**不算补上**）\n"
               "  ⏱ 内层超时 ⇒ funding 2026-11-11~2026-11-11 未补（统计族 REST > 300s）"
               "｜子进程被硬砍，留给下一轮（**不算补上**）\n"
               "[加密覆盖自愈] 复检：kline 缺 56｜统计族缺 28（补前 84）⇒ 仍有缺口，下一轮续\n"
               "  ⏱ 本轮内层超时 2 次（2026-11-11, 2026-11-12）⇒ **不算通过**，下一轮续；"
               "要一次补完请把 --budget 提到超过单日八档全档耗时")
    chk("⑦c-6① b6「⏱ 内层超时」rc=1 ⇒ 判 pending（DEF-20261119-02 正例；删标记即判红）",
        classify_pending(_b6_txt, 1) is True,
        f"实得 {classify_pending(_b6_txt, 1)}（False = 预算/内层超时被记成真失败）")
    chk("⑦c-6② **步时钟硬砍**「⏱ 超时（>700s）—— 已按失败计」rc=124 ⇒ **仍判真失败**"
        "（⑬t 语义：加标记不许把真超时洗成 pending）",
        classify_pending("⏱ 超时（>700s）—— 已按失败计", 124) is False,
        f"实得 {classify_pending('⏱ 超时（>700s）—— 已按失败计', 124)}（True = 真超时被洗白）")
    _v20, _f20, _fc20, _p20, _b20 = summarize(
        [{"id": "b5", "rc": 0, "critical": False, "pending": False, "state": "ok"},
         {"id": "b6", "rc": 1, "critical": False, "state": "fail",
          "tail": _b6_txt.splitlines()}])
    chk("⑦c-6③ b6 的 pending 进 summarize ⇒ verdict=PARTIAL、failed 为空、b6 落 pending",
        _v20 == "PARTIAL" and _f20 == [] and _p20 == ["b6"] and _fc20 == [],
        (_v20, _f20, _p20, _fc20))
    chk("⑦c-6④ b6 的 budget 分支「⏱ 预算用尽 ⇒ 剩余…留给下一轮」⇒ 也判 pending",
        classify_pending("  ⏱ 预算用尽 ⇒ 剩余统计族留给下一轮", 1) is True)
    _b6_bad = _b6_txt + "\n  ✗ funding 失败 3"
    chk("⑦c-6⑤ b6 输出里同时有真失败（「失败 3」）⇒ **仍判真失败**（blocker 一票否决）",
        classify_pending(_b6_bad, 1) is False,
        f"实得 {classify_pending(_b6_bad, 1)}（True = 加标记把真失败一起吞了）")
    # ⚠️ 台账 **re-read** 形态：`step_tail` 只留末尾几行 ⇒ 早先那几行「⏱ 内层超时 ⇒ …」不在 tail 里，
    #    只剩收尾行「⏱ **本轮**内层超时 N 次（…）」。标记若写成带前缀的 `⏱ 内层超时` 就匹配不到它
    #    ⇒ 同一份台账在 summarize（预计算 pending=True）与「重算」两条路径上给出相反结论。
    _b6_last = ("  ⏱ 本轮内层超时 2 次（2026-11-11, 2026-11-12）⇒ **不算通过**，下一轮续；"
                "要一次补完请把 --budget 提到超过单日八档全档耗时")
    chk("⑦c-6⑥ 只剩**收尾行**（`⏱ 本轮内层超时 N 次`）也判 pending（台账 re-read 形态）",
        classify_pending(_b6_last, 1) is True,
        f"实得 {classify_pending(_b6_last, 1)}（False = 标记带前缀 ⇒ 只匹配逐日行、漏收尾行）")

    # ── ⑦c-7 2026-12-01（**DEF-20261201-12 ②**，Lead 批）：b6「真缺口、已补一批」记 PARTIAL ──────
    #   真实样例（**逐字**取自 `机械_cryptoarchive_20261201-215742.json` 的 b6 tail；rc=1）：
    #   该轮子步全被游标跳过、复检只剩统计族缺 3 ⇒ 旧口径 `failed=['b6']`/FAIL（与 IMP-20261021-04 同形）。
    #   负例化身：①拿掉本标记 ⇒ 正例立刻判红；②同行夹真失败 ⇒ 仍 FAIL；③rc=124 硬砍 ⇒ 仍 FAIL。
    _b6_tail_real = (
        "[加密覆盖自愈] 参考基数 522 只（status='TRADING'，与 C16 同口径）"
        "｜窗口近 7 天｜已查 105 个 (数据集×档,日)\n"
        "⚠ kline 缺 0 个 (档,日)｜统计族缺 3 个 (数据集,日,period)"
        "（1h 走 REST、5m 走 metrics_5m 派生链；见 DEF-20261120-05）\n"
        "本轮处理 1 天（共 1 天待补）：['2026-11-30']\n"
        "计划：vision 0 组｜REST 1h 0 项｜5m 派生链 1 天｜落地 1 天｜不可补 0 项\n"
        "⏭ 2026-11-30 metrics_raw：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）\n"
        "⏭ 2026-11-30 metrics_fact：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）\n"
        "⏭ 2026-11-30 stats_fact：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）\n"
        "⏭ 2026-11-30 fact：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）\n"
        "⏭ 2026-11-30 land：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）\n"
        "[加密覆盖自愈] 复检：kline 缺 0｜统计族缺 3（补前 3）⇒ 仍有缺口，下一轮续")
    chk("⑦c-7① 真实 b6 tail（只剩真缺口）rc=1 ⇒ 判 pending"
        "（DEF-20261201-12 ② 正例；删标记即红）",
        classify_pending(_b6_tail_real, 1) is True,
        f"实得 {classify_pending(_b6_tail_real, 1)}（False = 真缺口仍被记 FAIL）")
    _v7, _f7, _fc7, _p7, _b7 = summarize(
        [{"id": "b5", "rc": 0, "critical": False, "pending": False, "state": "ok"},
         {"id": "b6", "rc": 1, "critical": False, "state": "fail",
          "tail": _b6_tail_real.splitlines()}])
    chk("⑦c-7② summarize ⇒ PARTIAL / failed=[] / pending=['b6']（**不是 PASS**、步 rc 仍 1）",
        _v7 == "PARTIAL" and _f7 == [] and _p7 == ["b6"] and _fc7 == [], (_v7, _f7, _p7))
    chk("⑦c-7③ 同一 tail 混入子步真失败（`失败 3`）⇒ **仍 FAIL**（blocker 一票否决）",
        classify_pending(_b6_tail_real + "\n  [metrics_raw 2026-11-30] rc=1"
                         "｜完成：文件 0｜失败 3｜未跑 0", 1) is False,
        "True = 加标记把真失败一起吞了")
    chk("⑦c-7④ 步时钟硬砍 `⏱ 超时（>700s）—— 已按失败计` rc=124 ⇒ **仍 FAIL**（超时不许洗白）",
        classify_pending("⏱ 超时（>700s）—— 已按失败计", 124) is False)
    chk("⑦c-7⑤ rc=0 永不算 pending（T+1 方向由 producer 的 rc=0 保证 b6 PASS）",
        (classify_pending(_b6_tail_real, 0) is False
         and summarize([{"id": "b6", "rc": 0, "critical": False, "pending": False,
                         "state": "ok", "tail": _b6_tail_real.splitlines()}])[0] == "PASS"))
    _mk_nomark = tuple(m for m in PENDING_MARKERS if m != "仍有缺口，下一轮续")
    _cn = (any(m in _b6_tail_real for m in _mk_nomark)
           or any(re.search(p, _b6_tail_real) for p in PENDING_BLOCKERS))
    chk("⑦c-7⑥ 反证：拿掉本标记的副本 ⇒ 同一 tail 无任何标记命中（标记载重、不是恒真）",
        _cn is False, f"实得 {_cn}（True = 别的标记也命中 ⇒ 本用例证明不了载重）")

    # ══════════════════════════════════════════════════════════════════════════
    # ㉓ 台账 tail 的可见性（**DEF-20261103-06**，2026-11-03）
    #   实测病灶：`池库体检.py` 的输出顺序是「## 结论(❌ 硬断言) → ## 提示(34 条 ⚠️)」，
    #   旧实现 `[-3:]` 取到的是 3 条 ⚠️ ⇒ 台账里 rc=1 但**看不见为什么红**。
    # ══════════════════════════════════════════════════════════════════════════
    _pk_out = ("# 股票池资产台账\n\n## 结论\n\n- 硬断言未过：2 项\n"
               "  - ❌ 中证调样公告·详情：本地 497 份，**原始层只有 478 份** ⇒ 有 19 份没落盘\n"
               + "\n".join(f"  - ⚠️ 提示第 {i} 条：静态池（pit=false）——成分前视，知情使用" for i in range(1, 35)))
    _pk_tail = step_tail(_pk_out)
    chk("㉓ 失败行在中间、末尾 34 条 ⚠️ ⇒ tail **仍带出 ❌ 硬断言行**（旧 `[-3:]` 全是 ⚠️）",
        any("❌ 中证调样公告·详情" in ln for ln in _pk_tail),
        f"tail 前 3 条 = {_pk_tail[:3]}")
    chk("㉓b tail 同时保留末尾上下文（末尾 1 行必须是最后一条 ⚠️）",
        "第 34 条" in _pk_tail[-1], _pk_tail[-1][:60])
    chk("㉓c 顺序不乱：❌ 行仍在 ⚠️ 行**之前**（按原输出顺序，不重排）",
        _pk_tail.index([x for x in _pk_tail if "❌" in x][0]) < _pk_tail.index(_pk_tail[-1]),
        str(_pk_tail[:2]))
    chk("㉓d 空输出 ⇒ 空 tail（不抛异常）", step_tail("") == [] and step_tail(None) == [])
    chk("㉓e `keep=0` 时仍只保留失败行（可配置到极简）",
        step_tail(_pk_out, 0) == [x.strip() for x in _pk_out.splitlines() if "❌" in x][:3],
        str(step_tail(_pk_out, 0))[:80])
    chk("㉓f 表格行里的 `✗`（状态列，如 pit=false）**不**被当成失败行",
        not any(x.startswith("|") for x in step_tail("| research_800 | static | ✗ | 2026-09-04 |\n- ❌ 真失败", 0)),
        str(step_tail("| research_800 | static | ✗ | 2026-09-04 |\n- ❌ 真失败", 0)))

    # ══════════════════════════════════════════════════════════════════════════
    # ㉔ rawbackfill 的 b2（原始层质检）必须是**软依赖 b1**（**DEF-20261103-03**，2026-11-03）
    #   病灶：b1 连续 12 晚 rc=1 ⇒ b2 每晚 skipped ⇒ 原始层四条判据在夜间链路上从未执行。
    #   负例：把 `~b1` 改回 `b1` ⇒ 下面第一条立刻红。
    # ══════════════════════════════════════════════════════════════════════════
    _rst = {s[0]: s for s in build_steps("rawbackfill", "20260101", "2026-01-01")}
    chk("㉔ rawbackfill 的 b2 依赖是**软依赖 `~b1`**（b1 失败也跑质检；改回 `b1` 即红）",
        "~b1" in _rst["b2"][3], f"实得 b2 依赖={_rst['b2'][3]}")
    chk("㉔b 软依赖语义：b1 失败时 b2 **不被挡**，b1 仍进 failed（整轮仍 FAIL，失败可见）",
        unmet_deps(_rst["b2"][3], {"b1"}) == []
        and unmet_deps(["b1"], {"b1"}) == ["b1"], "硬/软两种语义都要对")
    chk("㉔c b2 的 argv 没被改动（RW-1~RW-4 判据载体不变）",
        _rst["b2"][2] and _rst["b2"][2][-1].endswith("原始层质检.py"), str(_rst["b2"][2]))

    # ══════════════════════════════════════════════════════════════════════════
    # ㉔d ⑧d（公告事件派生）对 ⑧c 必须是**软依赖 `~8c`**（**DEF-20261129-01**，2026-12-02）
    #   病灶：11-27 8c 差 3 条超容差 rc=1 ⇒ 8d 硬依赖被 skip ⇒ fin 停在 11-26；
    #   周末无 ingest ⇒ 直到 11-29 人工全窗重投影。8d 只读 ann_master，8c 失败时
    #   仍能投影已落行；真缺口由 8d 的 coverage_gap 与 A1~A4 管。
    #   负例：把 `~8c` 改回 `8c` ⇒ 下面第一条立刻红（unmet_deps 会返回 ["8c"]）。
    # ══════════════════════════════════════════════════════════════════════════
    _rst8 = {s[0]: s for s in build_steps("ingest", "20260101", "2026-01-01")}
    chk("㉔d ⑧d 对 ⑧c 是**软依赖 `~8c`**（8c 失败也参考派生；改回 `8c` 即红）",
        _rst8.get("8d") is not None and "~8c" in _rst8["8d"][3],
        f"实得 8d 依赖={_rst8.get('8d', (None,) * 5)[3]}")
    chk("㉔d-2 软依赖语义：8c 失败时 8d **不被挡**（硬依赖则会挡）",
        unmet_deps(_rst8["8d"][3], {"8c"}) == []
        and unmet_deps(["8c"], {"8c"}) == ["8c"],
        (_rst8["8d"][3], unmet_deps(["8c"], {"8c"})))

    # ══════════════════════════════════════════════════════════════════════════
    # ㉔e ⑧d 还必须挂进 **rawbackfill 族、紧跟 b1**（**DEF-20261202-08**，2026-12-02）
    #   病灶：8c/8d 只在工作日 17:00 的 ingest 族里跑，而 b1（03:30 原始层补拉）会推进
    #   ann_master（11-28 03:44 实测把 11-27 的公告补进库）⇒ 该推进要等**下一个工作日 17:00**
    #   才有 8d 消费它（周末最长 ~72h）⇒ fin 的公告投影与 ann_master 脱节（11-29 A5 判红）。
    #   负例：摘掉 b1d ⇒ ㉔e 立刻红；b1d 挪到 b1 之前 ⇒ ㉔e-2 红；deps 改硬 `b1` ⇒ ㉔e-3 红。
    # ══════════════════════════════════════════════════════════════════════════
    _rb = build_steps("rawbackfill", "20260101", "2026-01-01")
    _rb_ids = [s[0] for s in _rb]
    _rb_map = {s[0]: s for s in _rb}
    chk("㉔e rawbackfill 族含 ⑧d 投影步 b1d（摘掉即红）",
        "b1d" in _rb_map, f"rawbackfill 步={_rb_ids}")
    chk("㉔e-2 b1d **紧跟** b1（b1 = 推进 ann_master 的那一步；挪前/挪后都红）",
        "b1" in _rb_ids and "b1d" in _rb_ids
        and _rb_ids.index("b1d") == _rb_ids.index("b1") + 1,
        f"b1@{_rb_ids.index('b1') if 'b1' in _rb_ids else '-'} / "
        f"b1d@{_rb_ids.index('b1d') if 'b1d' in _rb_ids else '-'}")
    chk("㉔e-3 b1d 对 b1 是**软依赖 `~b1`**（b1 常年 rc=1，硬依赖会让它每晚 skipped）",
        "b1d" in _rb_map and "~b1" in _rb_map["b1d"][3]
        and unmet_deps(_rb_map["b1d"][3], {"b1"}) == [],
        f"实得 deps={_rb_map.get('b1d', (None,) * 6)[3]}")
    chk("㉔e-4 b1d 跑的就是 公告事件派生.py（不是别的派生脚本）",
        "b1d" in _rb_map and "公告事件派生.py" in " ".join(_rb_map["b1d"][2] or []),
        f"实得 cmd={_rb_map.get('b1d', (None,) * 6)[2]}")

    # ══════════════════════════════════════════════════════════════════════════
    # ⑬t-tradfi ⑥e TradFi 永续日更已挂进 ingest 族（**DEF-20261205-01 阶段 A**，2026-12-06）
    #   老板 2026-12-05「币安 TradFi 永续的数据要补，**加进日更**」的兑现点 ——
    #   没有这一步，`ducklake_tradfi` 只有手工/外部调度，日更链永远不碰它。
    #   四条断言（任一条被改回即红）：
    #     ① `6e` 在 ingest 投影里（摘掉 `_INGEST_IDS` 的 "6e" ⇒ 红）；
    #     ② 写集声明 = ("tradfi",) 且 `ashare` 键覆盖它 ⇒ `audit_step_writes` V1~V3 全绿
    #        （把 "tradfi" 从 `_KEY_COVERS["ashare"]` 拿掉 ⇒ V3 判红，见负例）；
    #     ③ 断言不是恒真：`fut` 键盖不住 tradfi（反向对照）；
    #     ④ 命令指向 落地\TradFi日更.py、deps=[]、crit=False（失败不连累主链）。
    #   另核 ⑤：脚本在 `WRITERS` 里（写方卫兵能看见），只读入口进 `WRITERS_NOUNLOCK`（不吃假阳性）。
    #   负例实测见交付回传：去掉 `_KEY_COVERS` 的 tradfi ⇒ ②红；去掉 `_INGEST_IDS` 的 6e ⇒ ①红。
    # ══════════════════════════════════════════════════════════════════════════
    _ing6 = {s[0]: s for s in build_steps("ingest", "20260101", "2026-01-01")}
    _ing6_v = audit_step_writes("ingest", build_steps("ingest", "20260101", "2026-01-01"))
    chk("⑬t-tradfi ⑥e 在 ingest 族里（摘掉 _INGEST_IDS 的 6e 即红）",
        "6e" in _ing6, f"ingest 步={sorted(_ing6)}")
    chk("⑬t-tradfi-2 ⑥e 声明写集=(tradfi,) 且 ashare 键覆盖它（V1~V3 全绿；拿掉覆盖面即 V3 红）",
        STEP_WRITES.get("6e") == ("tradfi",)
        and key_covers(_key_of("ingest"), STEP_WRITES["6e"])
        and _ing6_v == [],
        (STEP_WRITES.get("6e"), sorted(_KEY_COVERS["ashare"]), _ing6_v))
    chk("⑬t-tradfi-3 断言不是恒真：fut 键盖不住 tradfi（反向对照必为 False）",
        not key_covers("fut", ("tradfi",)))
    chk("⑬t-tradfi-4 ⑥e 命令指向 落地\\TradFi日更.py、deps=[]、crit=False（失败不连累主链）",
        "TradFi日更.py" in " ".join(_ing6.get("6e", (None, None, []))[2] or [])
        and _ing6["6e"][3] == [] and _ing6["6e"][4] is False,
        f"cmd={_ing6.get('6e', (None,) * 6)[2]} deps={_ing6.get('6e', (None,) * 6)[3]} "
        f"crit={_ing6.get('6e', (None,) * 6)[4]}")
    chk("⑬t-tradfi-5 TradFi日更.py 在 WRITERS 里（写方卫兵能看见），只读入口已豁免",
        any(w == "TradFi日更.py" for w in WRITERS)
        and ("TradFi日更.py", "--plan") in WRITERS_NOUNLOCK
        and ("TradFi日更.py", "--status") in WRITERS_NOUNLOCK
        and ("TradFi日更.py", "--self-test") in WRITERS_NOUNLOCK,
        f"in_WRITERS={any(w == 'TradFi日更.py' for w in WRITERS)} "
        f"nounlock={[x for x in WRITERS_NOUNLOCK if x[0] == 'TradFi日更.py']}")

    # ══════════════════════════════════════════════════════════════════════════
    # ㉕ b4「全项目门禁」步超时必须按**实测整轮 p95** 定（**DEF-20261103-09**，2026-11-05）
    #   病灶：预算 2400s **低于实测整轮 p50（2541.4s）** ⇒ 11-03/11-04 两晚 rc=124、
    #   elapsed 打满 2400.0s；顺序执行 ⇒ 后半程的域**一个都没跑**（"看起来只是 b4 红"）。
    #   负例：把 b4 的 timeout 改回 2400 ⇒ ㉕ 立刻红（2400 < 2733.3×1.2 = 3279.96）。
    # ══════════════════════════════════════════════════════════════════════════
    _b4_tmo = _rst["b4"][5]
    chk(f"㉕ b4 预算 ≥ 实测全量 p95 × 1.2（{GATE_FULL_P95_S:.1f}s × 1.2 = "
        f"{GATE_FULL_P95_S * 1.2:.1f}s ⇒ 实得 {_b4_tmo}s；改回 2400 即红）",
        _b4_tmo >= int(GATE_FULL_P95_S * 1.2), f"b4 timeout={_b4_tmo}s")
    chk("㉕a 旧预算 2400s 确实不够（p50 已 > 2400 ⇒ 这条断言有意义，不是恒真）",
        GATE_FULL_P95_S * 1.2 > 2400 and GATE_FULL_P50_S > 2400,
        f"p95×1.2={GATE_FULL_P95_S * 1.2:.1f}s / p50={GATE_FULL_P50_S:.1f}s vs 旧 2400s")
    chk("㉕b b4 **没被降档**：argv 仍是 `--full --yes`（降档 = 该跑的域没跑 = 假绿）",
        "--full" in _rst["b4"][2] and "--yes" in _rst["b4"][2]
        and not any(f in _rst["b4"][2] for f in ("--dev", "--sec", "--fast", "--only")),
        f"b4 argv={_rst['b4'][2][-4:]}")
    # ㉕f（2026-11-08）**b4 必须带等锁预算，且等锁不许挤掉跑域预算**
    #   负例：把 `--wait-lock` 从 argv 里摘掉 ⇒ "遇锁立刻 rc=4 收场"复活（11-08 那个坑）⇒ 红；
    #        把步超时改回 `GATE_BUDGET_S`（3300）⇒ 等到锁后只剩 2880s（< 11-06 实测 3224.1s）⇒ 红。
    _b4argv = _rst["b4"][2]
    _wl = (_b4argv[_b4argv.index("--wait-lock") + 1]
           if "--wait-lock" in _b4argv and _b4argv.index("--wait-lock") + 1 < len(_b4argv) else None)
    chk(f"㉕f b4 带 `--wait-lock {GATE_LOCK_WAIT_S}`（缺了 = 遇锁 0.3s 收场、整晚 0 域）",
        _wl is not None and str(_wl) == str(GATE_LOCK_WAIT_S), f"--wait-lock={_wl}")
    chk(f"㉕f' 等锁预算有界（{GATE_LOCK_WAIT_S}s ≤ 80 分钟，够等完一整轮全量）且 > 0（0 = 又变成不等）",
        0 < GATE_LOCK_WAIT_S <= 4800, GATE_LOCK_WAIT_S)
    chk(f"㉕f'' b4 步超时 ≥ 跑域预算 + 等锁预算（{_b4_tmo}s ≥ {GATE_BUDGET_S}+"
        f"{GATE_LOCK_WAIT_S}）：否则等到锁也没时间跑完",
        _b4_tmo >= GATE_BUDGET_S + GATE_LOCK_WAIT_S, f"b4 timeout={_b4_tmo}s")
    # ㉕g（2026-11-12，老板拍 C）：b4 必须带 `--reuse-today` —— 今天已有全量档时只重跑水位域。
    #   负例：摘掉旗标 ⇒ 每晚第 5 轮全量复活（今晚实测 4 轮 / 4.8 小时）。
    chk("㉕g b4 带 `--reuse-today`（缺了 = 今天已跑过的全量不能复用、b4 再全量跑一遍）",
        "--reuse-today" in _b4argv, _b4argv[-3:])
    # ㉕c/㉕d/㉕e 超时后要能说出"跑到第几域"（合成日志夹具，**不读产线 logs**）
    _gtmp = Path(tempfile.mkdtemp(prefix="mech_gate_"))
    try:
        _gday = datetime.now().strftime("%Y-%m-%d")
        (_gtmp / _gday).mkdir(parents=True, exist_ok=True)
        _now_g = time.time()
        _tsg = datetime.fromtimestamp(_now_g).astimezone().isoformat(timespec="milliseconds")

        def _ge(seq, event, msg, rid="20261105-033000-1-门禁"):
            return json.dumps({"schema": 1, "ts": _tsg, "level": "INFO", "logger": "门禁",
                               "event": event, "msg": msg, "run_id": rid, "pid": 1, "seq": seq},
                              ensure_ascii=False)

        (_gtmp / _gday / "seg-misc-0001.jsonl").write_text("\n".join([
            _ge(1, "gate.domain", "域A rc=0"),
            _ge(2, "gate.domain", "域B rc=0"),
            _ge(3, "gate.domain", "域X rc=0", rid="20261105-033000-1-别的"),   # 干扰①：非门禁 run
            _ge(4, "run.start", "开始：门禁"),                                  # 干扰②：非 gate.domain
        ]) + "\n", encoding="utf-8")
        _gp = gate_progress(_now_g - 5, log_root=_gtmp)
        chk("㉕c 超时后能说出「跑到第几域」：只数本轮门禁的 gate.domain（两种干扰项都不算）",
            _gp["domains_done"] == 2 and _gp["last_domain"] == "域B", _gp)
        _gp0 = gate_progress(_now_g + 60, log_root=_gtmp)      # 起点在未来 ⇒ 一个都不该数到
        chk("㉕d 起点之后无域事件 ⇒ domains_done=0（负例：证明 ㉕c 不是恒真）",
            _gp0["domains_done"] == 0 and _gp0["last_domain"] is None, _gp0)
        _gp1 = gate_progress(_now_g - 5, log_root=_gtmp / "no-such-dir")
        chk("㉕e 读不到日志 ⇒ domains_done=None（**不编数字**：0 会被误读成'一个域都没跑'）",
            _gp1["domains_done"] is None, _gp1)
    finally:
        shutil.rmtree(_gtmp, ignore_errors=True)

    # ══════════════════════════════════════════════════════════════════════════
    # ㉖ 锁等待预算**按相位分级**（**DEF-20261103-18**，2026-11-05）
    #   病灶：全局 2400s 一刀切 < `rawbackfill` 实测墙钟（4428.2s / max 4517.1s）⇒ 17:00 主链
    #   排队 2415.1s 后 `SKIP(busy)`、`steps=[]`（当天 A 股链一步没跑），且**只表现成 rc=3**。
    #   负例：把主链预算改回 2400 ⇒ ㉖ 立刻红（2400 < 4517.1×1.2 = 5420.52）。
    # ══════════════════════════════════════════════════════════════════════════
    chk(f"㉖ 主链等待预算 ≥ **改后**阻塞上限 × 1.2（{RAW_BACKFILL_CEILING_S:.1f}s "
        f"= 实测最大 {RAW_BACKFILL_WALL_MAX_S:.1f}s + b4 预算增量 ⇒ × 1.2 = "
        f"{RAW_BACKFILL_CEILING_S * 1.2:.1f}s；实得 {MAIN_CHAIN_WAIT_S}s；改回 2400 即红）",
        MAIN_CHAIN_WAIT_S >= RAW_BACKFILL_CEILING_S * 1.2 and MAIN_CHAIN_WAIT_S > 3000,
        f"MAIN_CHAIN_WAIT_S={MAIN_CHAIN_WAIT_S}s")
    chk("㉖a 分级确实分级：主链 4 phase 拿大预算 · crypto 240s · cryptobatch 2,300s（显式登记）· 其余仍 2400s",
        all(phase_wait_budget(p) == MAIN_CHAIN_WAIT_S
            for p in ("main", "ingest", "derive", "pools"))
        and phase_wait_budget("crypto") == CRYPTO_LOCK_WAIT_S
        and phase_wait_budget("cryptobatch") == CRYPTO_BATCH_WAIT_S
        and all(phase_wait_budget(p) == DEFAULT_WAIT_S
                for p in ("rawbackfill", "futures", "research", "cryptonight")),
        {p: phase_wait_budget(p) for p in PHASES})
    chk("㉖b 显式 `--wait-writers` **一律覆盖**分级（含显式给 2400 / 0）",
        phase_wait_budget("ingest", 2400) == 2400 and phase_wait_budget("ingest", 0) == 0
        and phase_wait_budget("crypto", 9000) == 9000,
        [phase_wait_budget("ingest", 2400), phase_wait_budget("ingest", 0)])
    chk("㉖c 分级表里的 phase 名都真实存在（写错名字 = 分级静默失效）",
        set(PHASE_WAIT_S) <= set(PHASES), sorted(set(PHASE_WAIT_S) - set(PHASES)))
    # ㉖g 预算**不许无限加**：等待 + 步超时之和必须仍装得进该相位自己的窗口
    #   （否则"加预算"会变成"跨窗口占锁"：rawbackfill 持 global，一超就到 08:30 的加密日批）。
    _sum_rb = sum(s[5] for s in _rst.values())
    chk(f"㉖g 等待预算没把相位推出窗口：rawbackfill 最坏墙钟 "
        f"{phase_wait_budget('rawbackfill') + _sum_rb}s（等待+步超时）≤ 5h"
        f"（03:30 起 ⇒ 08:26 收工 < 08:30 的 crypto-batch；旧口径只差 240s 的挤压"
        f"已由 2026-11-12 错峰 15 分钟化解）",
        phase_wait_budget("rawbackfill") + _sum_rb <= 5 * 3600,
        f"{phase_wait_budget('rawbackfill')} + {_sum_rb} = {phase_wait_budget('rawbackfill') + _sum_rb}s")
    _sum_ing = sum(s[5] for s in build_steps("ingest", "20260101", "2026-01-01"))
    chk(f"㉖h 主链 ingest 最坏墙钟 {phase_wait_budget('ingest') + _sum_ing}s ≤ 12h"
        f"（17:00 起 ⇒ 次日 05:00 前收工；超了说明等待预算已经加到荒谬）",
        phase_wait_budget("ingest") + _sum_ing <= 12 * 3600,
        f"{phase_wait_budget('ingest')} + {_sum_ing} = {phase_wait_budget('ingest') + _sum_ing}s")

    # ══════════════════════════════════════════════════════════════════════════
    # ㉗ 「撞门禁单例锁」既不是失败、也不是跑过（**2026-11-08**；老板 05:4x 现场）
    #   病灶：`rawbackfill` 的 b4（全项目门禁）在 03:30 撞上别的会话的 `--affect` ⇒ 0.3s rc=4
    #   ⇒ 台账 `failed=['b1','b4']` / `state=fail` ⇒ **与"跑过且域红"同形**，而实际 **77 域一个没跑**。
    #   这组就是"能变红的回归"：谁能把 rc=4 记回 `fail`（或把整轮记成 PASS）⇒ ㉗d 立刻红；
    #   谁能把"任何 rc=4"都当锁 ⇒ ㉗b 红；谁能把带同样文字的 rc=1/rc=0 也当锁 ⇒ ㉗c 红。
    # ══════════════════════════════════════════════════════════════════════════
    # 真实现场（**原文照抄** `机械_rawbackfill_20261108-033003.json` 的 b4 tail）
    _lk_real = "\n".join([
        "全量档：已确认（--yes）",
        "⋯ 已有门禁在跑：PID 31388 run_id=20261112-032935254446-16016-门禁"
        " started=2026-11-12T03:29:35 （已跑 9 分钟） argv=--affect scripts/v2/落地/ETF日更.py",
        "   —— 本轮**不执行**（rc=4：不是失败，也不是成功）。",
    ])
    _lk_info = classify_lock_info(_lk_real, 4)
    chk("㉗a 真实现场（rc=4 + 门禁原话）⇒ 判「锁挡下」，且解析出持有者 PID（不是只记一句人话）",
        classify_lock_blocked(_lk_real, 4) is True
        and _lk_info.get("holder_pid") == 31388
        and "已跑 9 分钟" in str(_lk_info.get("holder_age")),
        (_lk_info.get("holder_pid"), _lk_info.get("holder_age")))
    _lk_holder = lock_holder_record(_lk_info)
    chk("㉗a' §6 归因三元组齐：run_id / started / argv / pid 全解析（缺一项即红）",
        _lk_holder.get("run_id") == "20261112-032935254446-16016-门禁"
        and _lk_holder.get("started") == "2026-11-12T03:29:35"
        and "ETF日更.py" in str(_lk_holder.get("argv"))
        and _lk_holder.get("pid") == 31388, _lk_holder)
    chk("㉗a'' §6 处置非空且点名 08:15 补跑（不是「等人来看」）",
        bool(LOCK_NEXT_ACTION) and "08:15" in LOCK_NEXT_ACTION
        and "门禁.py" in LOCK_NEXT_ACTION, LOCK_NEXT_ACTION)
    # 旧门禁（无 run_id / started）仍要能解析 → 归因缺项留 None，**不许因此不判锁**
    _lk_old = "⋯ 已有门禁在跑：PID 31388（已跑 9 分钟） argv=--affect x.py"
    _lk_oinfo = classify_lock_info(_lk_old, 4)
    chk("㉗a''' 旧门禁（无 run_id/started）⇒ 仍判锁、pid 照解析、缺项 None（兼容不是放宽）",
        classify_lock_blocked(_lk_old, 4) is True
        and lock_holder_record(_lk_oinfo)["run_id"] is None
        and lock_holder_record(_lk_oinfo)["pid"] == 31388,
        lock_holder_record(_lk_oinfo))
    chk("㉗b 负例：**别的脚本**的 rc=4（没有门禁原话）⇒ 不算锁（不许把任何 rc=4 都当锁）",
        classify_lock_blocked("加密日更：未跑完（预算耗尽）", 4) is False
        and classify_lock_info("加密日更：未跑完（预算耗尽）", 4) == {}, "无标记")
    chk("㉗c 负例：同样文字但 rc=1 / rc=0 ⇒ 不算锁（防把真失败洗成「没跑」）",
        classify_lock_blocked(_lk_real, 1) is False
        and classify_lock_blocked(_lk_real, 0) is False, "rc≠4")
    # ㉗d **负例③（任务书要求的那条）**：b4 被锁挡下 ⇒ 整轮**不得**记 PASS、b4 也不得进 failed
    _lk_rec = {"id": "b4", "name": "全项目门禁（收尾判据）", "rc": 4, "critical": False,
               "state": "skipped_locked", "pending": False, "elapsed_s": 0.3,
               "tail": _lk_real.splitlines()}
    _vl, _fl, _fcl, _pl, _bl = summarize([{"id": "b3", "rc": 0, "state": "ok",
                                           "critical": False}, _lk_rec])
    _el = exit_code(_fl, _pl, _bl, yield_failed=False)
    chk("㉗d **负例③**：b4 被锁挡下 ⇒ verdict≠PASS（落 SKIP(busy)）、不进 failed、"
        "但 `exit_code` 仍非 0（「没跑」不许被当成「跑过」、也不许被当成「通过」）",
        _vl == "SKIP(busy)" and _fl == [] and _bl == ["b4"] and _el != 0,
        (f"verdict={_vl}", f"failed={_fl}", f"busy={_bl}", f"exit_code={_el}"))
    # 对照组：**去掉门禁原话**（把 tail 换成普通 PARTIAL 文本 + rc=4）⇒ 必须**回到 fail**
    #   （证明 ㉗d 不是「任何 rc=4 都算没跑」那条恒真断言的反面）
    _lk_bad = dict(_lk_rec, state="fail", tail=["未跑完（预算耗尽）"])
    _vb, _fb, _, _pb, _bb = summarize([_lk_bad])
    chk("㉗d' 对照组：rc=4 **但没有门禁原话** ⇒ 仍判 FAIL 且进 failed（分类没有放宽「没跑完」）",
        _vb == "FAIL" and _fb == ["b4"] and _bb == [], (_vb, _fb, _bb))
    chk("㉗e 旧台账（`state=fail` + 锁原话）也按新口径认出来 ⇒ `--status` 当天就能看见",
        _step_is_lock_blocked({"id": "b4", "rc": 4, "state": "fail",
                               "tail": _lk_real.splitlines()}) is True,
        _step_is_lock_blocked({"id": "b4", "rc": 4, "state": "fail",
                               "tail": _lk_real.splitlines()}))
    # ── ㉘ 尾段预算预留（2026-11-12，DEF-20261112-09 §5-A）──────────────────────
    _t1, _c1 = effective_step_timeout(1200.0, 1000.0, 100.0, 600.0, False)
    chk("㉘a 收窄算术：deadline=1000 / now=100 / 预留 600 ⇒ 非尾步只剩 300s（capped=True）",
        _t1 == 300.0 and _c1 is True, (_t1, _c1))
    _t2, _c2 = effective_step_timeout(200.0, 1000.0, 100.0, 600.0, False)
    chk("㉘a' 自身预算本就小于余量 ⇒ 不收窄（不许把 200 写成 300）",
        _t2 == 200.0 and _c2 is False, (_t2, _c2))
    _t3, _c3 = effective_step_timeout(1200.0, 1000.0, 100.0, 600.0, True)
    chk("㉘b 尾段步（b7/b8/b9）**不吃收窄**：原预算原样", _t3 == 1200.0 and _c3 is False,
        (_t3, _c3))
    _t4, _c4 = effective_step_timeout(1200.0, 1000.0, 500.0, 600.0, False)
    chk("㉘c 余量 ≤0 ⇒ 返回 0 + capped（调用方据此**不启动**该步）",
        _t4 == 0.0 and _c4 is True, (_t4, _c4))
    _tails_x, _res_x = tail_reserve_of("cryptofact")
    chk("㉘c' 尾段登记（cryptofact）= b7/b8/b9 + 600s；crypto-fact 的任务预算**真读** tasks.json = 10800",
        _tails_x == ("b7", "b8", "b9") and _res_x == 600.0
        and _task_timeout_sec("crypto-fact") == 10800.0,
        (_tails_x, _res_x, _task_timeout_sec("crypto-fact")))
    # ㉘d 仿真（**不执行真进程**）：把 b6 的**自身预算**人为拖到 7200s，
    #   按真实步表 + 真实预算走一遍"收窄 → 超时 → 尾段照跑"的算术。
    #   2026-11-19：b5/b5b/b6 已搬去 `cryptoarchive` ⇒ 仿真要取**两相位并集**，
    #   否则步表里根本没有 b6，这条断言会变成"永远拿不到 state ⇒ 恒红"的假判据。
    _sim_steps = (build_steps("cryptobatch", "20261112", "2026-11-12", gate=False)
                  + build_steps("cryptofact", "20261112", "2026-11-12", gate=False)
                  + _crypto_archive_steps())
    _sim_deadline, _sim_now, _sim = 9000.0, 0.0, {}
    _sim_elapsed = {"b0": 5700.0, "b1": 60.0, "b2": 10.0, "b3": 5.0, "b4": 30.0,
                    "b5": 300.0, "b6": 7200.0, "b7": 20.0, "b8": 300.0, "b9": 5.0}
    for _sid_s, _nm_s, _av_s, _dp_s, _cr_s, _tm_s in _sim_steps:
        if _sid_s == "b6":                   # ← 人为拖长（正是 09 单要证明的场景）
            _tm_s = 7200.0
        _eff_s, _cp_s = effective_step_timeout(_tm_s, _sim_deadline, _sim_now,
                                               _res_x, _sid_s in _tails_x)
        if _cp_s and _eff_s <= 0:
            _sim[_sid_s] = "skipped(budget)"
            continue
        _want_s = _sim_elapsed.get(_sid_s, 1.0)
        if _want_s > _eff_s:
            _sim[_sid_s] = "skipped(budget)" if _cp_s else "fail(124)"
            _sim_now += _eff_s
        else:
            _sim[_sid_s] = "ok"
            _sim_now += _want_s
    chk("㉘d 仿真：b6 预算被拖到 7200s ⇒ 收窄后记 skipped(budget)，"
        "而 b7/b8/b9 仍拿到 state（尾段没被吃掉）",
        _sim.get("b6") == "skipped(budget)"
        and all(_sim.get(_x) == "ok" for _x in ("b7", "b8", "b9")),
        _sim)
    # ── ㉖d 的**判定性**那一半（2026-11-18 加，自检瘦身轮）────────────────────────
    # 为什么抽出来：原 ㉖d 只有"起真进程"版本，而那个子进程的等待预算是**相位分级的默认值
    #   （ingest ≈ 14,940s）**——机器上只要有别的写方（门禁自己那批、别会话的加密质检自检），
    #   它就一直排在后面 ⇒ 自检挂到 300s 被门禁 rc=124 砍掉（2026-11-18 实测 364.6s 超时）。
    #   "被挡住 ⇒ wait（不放弃不抢占）/ 持有者消失 ⇒ take（回收后真起跑）"这两条**逻辑**用
    #   注入时钟 + 注入 alive 的纯函数就能钉死（零等待、零进程），真进程那一半只在机器静时跑。
    _me_d = _make_me("自检-㉖d-纯", "ingest", 0)
    _hold_d = {**_make_me("rawbackfill(夹具)", "rawbackfill", 0), "pid": 999999}
    _act_w, _blk_w, _why_w = decide(_me_d, _hold_d, [], alive=lambda p: True)
    _act_t, _blk_t, _why_t = decide(_me_d, _hold_d, [], alive=lambda p: False)
    chk("㉖d-纯 持有者活着 ⇒ wait（不放弃、不抢占持有者）；持有者进程已消失 ⇒ take（回收残锁后真起跑）",
        _act_w == "wait" and _blk_w is not None and _act_t == "take" and _blk_t is None,
        (f"alive={_act_w}({_why_w})", f"dead={_act_t}({_why_t})"))
    # ㉖d/㉖e **端到端夹具**（时间缩放：真夹具要 ≥3000s，自检不能跑一小时）
    #   `_foreign`：机器上有没有**非锁感知的外部写方**。有 ⇒ ㉖d 的真进程会被拖住（见上），
    #   打 `[SKIP]` 一行**明说跳过**（不伪造绿灯、也不把自检挂死）；没有 ⇒ 照跑真夹具。
    _foreign = other_writer_running()
    _etmp = Path(tempfile.mkdtemp(prefix="mech_starve_"))
    try:
        _estate = _etmp / "state"
        _estate.mkdir(parents=True, exist_ok=True)
        _envx = {**os.environ, "PYTHONIOENCODING": "utf-8",
                 "ADATA_MECH_STATE": str(_estate),
                 "ADATA_LOG_DIR": str(_etmp / "logs"),   # 同 ④-e：不许污染产线日志
                 "ADATA_PY": str(_etmp / "no-such-python.exe")}

        def _hold_lock(seconds: float) -> tuple:
            """夹具：起一个**真进程**持 `global` 锁（到点自己退出 ⇒ pid 消失 ⇒ 锁可回收）。"""
            pr = subprocess.Popen([PY, "-c", f"import time; time.sleep({seconds})"])
            tn = time.time()
            (Path(_estate) / ".mech.lock").write_text(json.dumps(
                {"pid": pr.pid, "name": "rawbackfill(夹具)", "phase": "rawbackfill",
                 "priority": 0, "token": "fixture", "t": tn, "hb": tn, "enqueued": tn},
                ensure_ascii=False), encoding="utf-8")
            return pr, tn

        # 2026-11-30（DEF-20261113-03）：子进程改带 `--skip-proc-guard`（只关进程表启发式、文件锁照拿）
        # ⇒ 机器上有外部写方也不再把这个夹具拖过 300s；因此**不再 SKIP**，每次都跑真夹具。
        # （旧行为：`_foreign` 非空就 SKIP —— 门禁域因此被打上 skip=true，验收要求 skip=false。）
        if _foreign:
            print(f"  [INFO] 机器上有 {len(_foreign)} 个外部写方（{_fmt_busy(_foreign)}）；"
                  f"㉖d 子进程用 --skip-proc-guard 隔离进程表那半，文件锁仍由 14s 夹具持有")
        _holder, _ = _hold_lock(14)
        _t0e = time.time()
        # ⚠️ `--poll 0.5`：等待预算的**有效分辨率 = `--poll`（缺省 20s）** —— 预算小于 poll 时
        #    实际按 poll 粒度收场（首版夹具没给 `--poll`，于是"把预算压到 5s"也照样等到锁空出来，
        #    负例 N3 因此**没变红**）。夹具显式给 0.5s：让"预算"成为唯一变量。
        # ⚠️ `--wait-writers 60`（2026-11-18 加）：这只是**兜底上限**（持有者 14s 到点就回收，
        #    正常要等的是 14s）；缺省 14,940s 一旦碰上外部写方就把 timeout=120 那根线也吃光。
        _pr4 = subprocess.run([PY, __file__, "--phase", "ingest", "--only", "0",
                               "--ignore-memory", "--poll", "0.5", "--json",
                               "--skip-proc-guard",
                               "--wait-writers", "60"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=_envx, cwd=str(ROOT), timeout=120)
        _el4 = time.time() - _t0e
        _holder.wait(timeout=60)
        _led4 = sorted(_estate.glob("机械_ingest_*.json"))
        _d4 = json.loads(_led4[-1].read_text(encoding="utf-8")) if _led4 else {}
        _o4 = (_pr4.stdout or "") + (_pr4.stderr or "")
        chk("㉖d **端到端**：主链被 14s 长跑相位挡住时**不放弃**，放锁后**真起跑**"
            "（不是 steps=0 饿死；rc≠3 且台账有步）",
            _pr4.returncode != 3 and len(_d4.get("steps") or []) >= 1 and _el4 >= 10,
            (f"rc={_pr4.returncode}", f"elapsed={_el4:.0f}s",
             f"steps={len(_d4.get('steps') or [])}", _o4.strip().splitlines()[:2]))
        # ㉖e 饿死告警：显式把预算压到 2s（夹具持锁 30s）⇒ 必须 rc=3 + 告警台账 HIGH
        for _f in _estate.glob("机械_ingest_*.json"):
            _f.unlink()
        _holder2, _ = _hold_lock(30)
        try:
            _pr5 = subprocess.run([PY, __file__, "--phase", "ingest", "--only", "0",
                                   "--ignore-memory", "--poll", "0.5",
                                   "--wait-writers", "2", "--json"],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=_envx, cwd=str(ROOT), timeout=300)
            _led5 = sorted(_estate.glob("机械_ingest_*_busy.json"))
            _d5 = json.loads(_led5[-1].read_text(encoding="utf-8")) if _led5 else {}
            _al = read_alarms(days=1, state_dir=_estate)
            _hi = [r for r in _al if r.get("severity") == "HIGH"]
            _o5 = (_pr5.stdout or "") + (_pr5.stderr or "")
            chk("㉖e 主链**被饿死** ⇒ rc=3 + 台账 `starved.main_chain=true` + 告警台账 HIGH"
                "（不再只表现成「正常让路」）",
                _pr5.returncode == 3 and (_d5.get("starved") or {}).get("main_chain") is True
                and len(_hi) == 1 and "主链被饿死" in _o5,
                (f"rc={_pr5.returncode}", (_d5.get("starved") or {}), len(_hi),
                 _o5.strip().splitlines()[-2:]))
            _pr6 = subprocess.run([PY, __file__, "--alarms", "--json", "--alarms-days", "1"],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=_envx, cwd=str(ROOT), timeout=120)
            _aj = {}
            try:
                _aj = json.loads((_pr6.stdout or "").strip().splitlines()[-1])
            except Exception:                                        # noqa: BLE001
                pass
            chk("㉖f `--alarms --json` 能把它读回来（复盘/门禁的机器读入口）",
                _pr6.returncode == 0 and (_aj.get("data") or {}).get("n_high") == 1
                and ((_aj.get("data") or {}).get("alarms") or [{}])[0].get("phase") == "ingest",
                (_pr6.returncode, list(_aj)[:5]))

            # ── ㉖g / ㉖h（2026-11-30 加，DEF-20261113-03 的两条常态化判据）──────────────
            #   ㉖g：`--skip-proc-guard` **只关进程表那半**，文件锁不可绕过 —— 夹具持锁 30s 时
            #        子进程仍必须 rc=3 + `starved.main_chain=true` + 告警 HIGH 恰 +1。
            #   ㉖h：同一旗标在**产线 state**（未设 ADATA_MECH_STATE）必须 rc=2 bad_args，
            #        且不取锁、不写产线台账（fail-closed；逃生门不许进产线）。
            _hi_before = len([r for r in read_alarms(days=1, state_dir=_estate)
                              if r.get("severity") == "HIGH"])
            for _f in _estate.glob("机械_ingest_*.json"):
                _f.unlink()
            _holder3, _ = _hold_lock(30)
            try:
                _pr7 = subprocess.run([PY, __file__, "--phase", "ingest", "--only", "0",
                                       "--ignore-memory", "--poll", "0.5", "--json",
                                       "--skip-proc-guard", "--wait-writers", "2"],
                                      capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", env=_envx, cwd=str(ROOT), timeout=120)
                _led7 = sorted(_estate.glob("机械_ingest_*_busy.json"))
                _d7 = (json.loads(_led7[-1].read_text(encoding="utf-8")) if _led7 else {})
                _hi7 = [r for r in read_alarms(days=1, state_dir=_estate)
                        if r.get("severity") == "HIGH"]
                _o7 = (_pr7.stdout or "") + (_pr7.stderr or "")
                chk("㉖g `--skip-proc-guard` **只关进程表启发式**：夹具持文件锁 30s ⇒ 子进程仍必须"
                    " rc=3 + `starved.main_chain=true` + 告警 HIGH 恰 +1（文件锁绕不过）",
                    _pr7.returncode == 3
                    and (_d7.get("starved") or {}).get("main_chain") is True
                    and len(_hi7) == _hi_before + 1 and "主链被饿死" in _o7,
                    (f"rc={_pr7.returncode}", (_d7.get("starved") or {}),
                     f"high={len(_hi7)}(before={_hi_before})", _o7.strip().splitlines()[-2:]))
            finally:
                _holder3.kill()
                _holder3.wait(timeout=30)

            _prod_before = {p.name for p in STATE.glob("机械_ingest_*.json")}
            _envh = {k: v for k, v in _envx.items() if k != "ADATA_MECH_STATE"}
            _pr8 = subprocess.run([PY, __file__, "--phase", "ingest", "--only", "0",
                                   "--ignore-memory", "--json", "--skip-proc-guard"],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=_envh, cwd=str(ROOT), timeout=120)
            _prod_after = {p.name for p in STATE.glob("机械_ingest_*.json")}
            _o8 = (_pr8.stdout or "") + (_pr8.stderr or "")
            chk("㉖h `--skip-proc-guard` **不许进产线**：未设 `ADATA_MECH_STATE` ⇒ rc=2 bad_args、"
                "不取锁、不写产线台账（fail-closed，逃生门只给隔离 state 的自检用）",
                _pr8.returncode == 2 and "只在隔离 state" in _o8
                and _prod_after == _prod_before,
                (f"rc={_pr8.returncode}", _o8.strip().splitlines()[-1:],
                 f"prod_ledgers={len(_prod_after - _prod_before)}"))
        finally:
            _holder2.kill()
            _holder2.wait(timeout=30)
    finally:
        shutil.rmtree(_etmp, ignore_errors=True)


    # ══════════════════════════════════════════════════════════════════════════
    # ⑦d 「撞上别的写方」vs「真失败」（**IMP-20261016-34**，2026-10-16 23:00 质检实测）
    #   实测：c1 加密日更 与 9b lake 维护 双双 rc=1，尾部都是 DuckLake
    #   `database is locked` —— 真因是 22:59 起的长跑 funding 回补**没走 --with-lock**，
    #   机械层"合法地"拿到应用层锁却撞上数据库层单写者。
    #   与 ⑦b 同族：**假失败灌水** ⇒ 拆分从严，真失败/关键步一律仍 FAIL。
    # ══════════════════════════════════════════════════════════════════════════
    _lock_txt = ("~~~~~~~~~~~^^^^^^^^^^\n"
                 "_duckdb.TransactionException: TransactionContext Error: Failed to commit: "
                 "Failed to commit DuckLake transaction.\n"
                 "Failed to flush changes into DuckLake: database is locked")
    chk("① 撞锁特征 + 无自报失败 ⇒ 判 busy（不进 failed）",
        classify_busy(_lock_txt, 1) is True)
    chk("② 撞锁特征 + 脚本自报 failed=2 ⇒ **判真失败**（不许吞真失败）",
        classify_busy(_lock_txt + "\n[taker] failed=2", 1) is False)
    chk("③ 无撞锁特征的一般 rc=1 ⇒ 判真失败",
        classify_busy("✗ 取数失败：timeout", 1) is False)
    chk("④ rc=0 永不算 busy", classify_busy(_lock_txt, 0) is False)
    chk("⑤ lake-maintain 的删快照撞锁串也认（9b 实测原文）",
        classify_busy("ERROR: Invalid Error: Failed to delete snapshots in DuckLake: "
                      "database is locked", 1) is True)
    _busy_step = {"id": "c1", "rc": 1, "critical": False, "state": "fail",
                  "tail": _lock_txt}
    vb, fab, _, pb, bb = summarize([_busy_step,
                                    {"id": "c2", "rc": None, "critical": False,
                                     "state": "skipped(上游失败 c1)"}])
    chk("⑥ 只有 busy ⇒ verdict=SKIP(busy)（**不是 PASS**）、failed 为空、busy 单列",
        vb == "SKIP(busy)" and fab == [] and pb == [] and bb == ["c1"], (vb, fab, pb, bb))
    vmb, famb, _, pmb, bmb = summarize([_busy_step,
                                        {"id": "c2", "rc": 1, "critical": False, "pending": False}])
    chk("⑦ busy + 真失败 ⇒ 仍 FAIL（且两类都报出来）",
        vmb == "FAIL" and famb == ["c2"] and bmb == ["c1"], (vmb, famb, bmb))
    vcb, facb, fccb, pcb, bcb = summarize([{"id": "k1", "rc": 1, "critical": True,
                                            "tail": _lock_txt}])
    chk("⑧ **关键步**即便撞锁也判 FAIL（不接受 busy 分类）",
        vcb == "FAIL" and facb == ["k1"] and fccb == ["k1"] and bcb == [], (vcb, facb, bcb))
    # ── ⑨ 2026-10-17（15:00 实测事故）：同一步同时有"撞锁"与"没跑完"两种特征时，**撞锁优先** ──
    #   c1 一边打 `⏱ …剩余未跑`（预算耗尽），一边在提交时撞 DuckLake 单写者（database is locked）；
    #   旧顺序先查 pending ⇒ 撞锁被记成 PARTIAL（看着像正常滚动推进），真因被盖住。
    _both = ("[kline] ok=221 failed=0 deferred=4 rows=45197 ⏱ 预算窗口耗尽 ⇒ 剩余 506 个标的**未跑**\n"
             "Failed to flush changes into DuckLake: database is locked")
    _b = summarize([{"id": "c1", "rc": 1, "critical": False, "pending": False,
                     "state": "fail", "tail": _both.splitlines()}])
    chk("⑨ 同一步既'没跑完'又'撞锁' ⇒ 记 **busy**（撞锁更彻底，优先报）",
        classify_busy(_both, 1) is True and classify_pending(_both, 1) is True
        and _b == ("SKIP(busy)", [], [], [], ["c1"]), (classify_busy(_both, 1), _b))

    # ══════════════════════════════════════════════════════════════════════════
    # ⑦c 输出编码：GBK 管道下不许把「排队等锁」变成「崩溃」（2026-10-15 实测事故的回归）
    #   事故：`--with-lock` 撞上 09:00 那轮 crypto 持锁 ⇒ 打印 ⏳ 时 UnicodeEncodeError ⇒ rc=1。
    #   根因：Windows 计划任务命令行**不带** PYTHONIOENCODING ⇒ stdout 默认 gbk（cp936）。
    # ══════════════════════════════════════════════════════════════════════════
    _gbk = io.TextIOWrapper(io.BytesIO(), encoding="gbk")       # 模拟计划任务的管道/文件
    _force_utf8(stream=_gbk)
    try:
        _gbk.write("⏳ 排队等锁 · 🔴 · 🆕")                        # 打回修法 ⇒ 这里抛 UnicodeEncodeError
        _gbk.flush()
        _enc_err = None
    except Exception as e:                                          # noqa: BLE001
        _enc_err = f"{type(e).__name__}: {e}"
    chk("GBK 输出流经 _force_utf8 后 ⏳/🔴/🆕 可写（否则等锁路径在产线上崩）",
        _enc_err is None and _gbk.encoding.lower().startswith("utf"),
        f"encoding={_gbk.encoding} err={_enc_err}")


    # ══════════════════════════════════════════════════════════════════════════
    # ⑧ 写锁：优先级 / FIFO / 回收 / 让路（2026-10-15 重构的回归）
    #
    # 为什么单开这一组：2026-10-14 的死锁（交接工单 §6.2）根因不是"没加锁"，而是
    # **锁的次序错了**（轮询式互斥、无排队、无优先级 ⇒ 两个编排互等，只能靠超时收场）。
    # 这类缺陷只能靠"谁该先走"的**直接断言**钉死；下面四组每条都配一个"打回旧行为就必红"的负例，
    # 变异测试证据（打回旧行为 ⇒ rc=1）见 `工作区\写锁重构_20261015\`。
    # ⚠️ 自检**绝不碰产线那把锁**：进程内用临时 state 目录，跨进程用 `ADATA_MECH_STATE` 环境变量。
    # ══════════════════════════════════════════════════════════════════════════
    _T0 = 1_000_000.0

    def _tk(pid, prio, enq, name):
        return {"pid": pid, "priority": prio, "enqueued": enq, "hb": enq,
                "name": name, "phase": name, "token": f"t{pid}"}

    _A, _B, _C = _tk(1001, 0, _T0 - 30, "A"), _tk(1002, 0, _T0 - 10, "B"), _tk(1003, 50, _T0 - 5, "C")
    _dead = _tk(999999, 0, _T0 - 100, "已死的持有者")
    _rev = _tk(1004, 100, _T0 - 60, "复盘会话")          # 高优先级持有者
    _peer = _tk(1005, 0, _T0 - 60, "同优先级持有者")
    _all_alive = lambda pid: True                             # noqa: E731
    _not_dead = lambda pid: pid != 999999                     # noqa: E731

    # ① 优先级超车 + 同优先级 FIFO
    _a1, _b1, _w1 = decide(_C, None, [_A, _B, _C], _T0, _all_alive)
    chk("①-a 高优先级可**超车等待中的**低优先级（C 最后到但 prio=50 ⇒ C 先 take）",
        _a1 == "take" and _b1 is None, (_a1, _w1))
    _a2, _b2, _w2 = decide(_A, None, [_A, _B, _C], _T0, _all_alive)
    chk("①-b 低优先级撞上更高优先级的等待者 ⇒ **yield（让路）**，不是无限排队",
        _a2 == "yield" and int((_b2 or {}).get("priority") or 0) == 50, (_a2, _w2))
    _a3, _, _w3 = decide(_A, None, [_A, _B], _T0, _all_alive)
    _a4, _b4, _w4 = decide(_B, None, [_A, _B], _T0, _all_alive)
    chk("①-c 同优先级 **FIFO**：先入队的 A 该 take、后到的 B 该 wait（阻塞方 = A）",
        _a3 == "take" and _a4 == "wait" and int((_b4 or {}).get("pid") or 0) == 1001,
        (_a3, _a4, _w4))
    _a5, _b5, _w5 = decide(_A, _rev, [_A], _T0, _all_alive)
    chk("①-d 持有者优先级更高 ⇒ 让路；**持锁者不被抢占**（只排等待者次序）",
        _a5 == "yield" and int((_b5 or {}).get("pid") or 0) == 1004, (_a5, _w5))
    _a6, _b6, _w6 = decide(_A, _peer, [_A], _T0, _all_alive)
    chk("①-e 同优先级的**持有者** ⇒ 排队等（不许抢正在跑的写方 ⇒ 不会两个写方并发）",
        _a6 == "wait" and int((_b6 or {}).get("pid") or 0) == 1005, (_a6, _w6))

    # ② 死锁不可能（两条等待者不互等；持有者死了也该有人能推进）
    _p1 = decide(_A, None, [_A, _B], _T0, _all_alive)[0]
    _p2 = decide(_B, None, [_A, _B], _T0, _all_alive)[0]
    chk("②-a 两个等待者**不会互相等**：无持有者时恰好一个 take、一个 wait（旧轮询式是俩都等）",
        sorted([_p1, _p2]) == ["take", "wait"], (_p1, _p2))
    _p3, _pb3, _pw3 = decide(_A, _dead, [_A, _B], _T0, _not_dead)
    chk("②-b 持有者已死 + 我是队首 ⇒ take（不许「一起等死」）",
        _p3 == "take", (_p3, _pw3))
    _p4, _pb4, _pw4 = decide(_B, _dead, [_A, _B], _T0, _not_dead)
    chk("②-c 持有者已死但**队首是别人** ⇒ 我排队等（FIFO 不因回收而失效）",
        _p4 == "wait" and int((_pb4 or {}).get("pid") or 0) == 1001, (_p4, _pw4))

    # ③ 持锁者进程消失 ⇒ 锁被回收（用**真退出过的 pid**，不靠注入假定）
    def _reaped_dead_pid() -> int:
        """起一个立刻退出的子进程并回收 → 它的 pid（= 真·已不存在的 pid）。"""
        for _ in range(3):
            try:
                p = subprocess.Popen([PY, "-c", "pass"], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                p.wait()
            except Exception:                                       # noqa: BLE001
                continue
            if not _pid_alive(p.pid):
                return int(p.pid)
        return 0

    _tmp = Path(tempfile.mkdtemp(prefix="mech_lock_st_"))
    _saved = (STATE, LOCK, QUEUE)
    # 🔴 2026-11-04（02:10 质检轮实测）：自检**真起子进程**（④-e 让路 / ⑦h 冻结闸）时，
    #    子进程的日志原本落进**生产日志根**（`E:\A-data\logs`）⇒ `日志.py list/grep` 里出现
    #    一串「n0..n4 rc=125 启动失败」与「让路失败」—— 那是**自检夹具的预期产物**，不是产线故障，
    #    却和真失败混在一起（历史上同一形态灌水过「机械层 FAIL 33 次」）。
    #    ⇒ 自检子进程一律把 `ADATA_LOG_DIR` 指到临时目录：口径不变（仍写日志、仍可追），只是不污染产线。
    _st_logs = _tmp / "logs"
    _env_st = {**os.environ, "ADATA_MECH_STATE": str(_tmp), "PYTHONIOENCODING": "utf-8",
               "ADATA_LOG_DIR": str(_st_logs)}

    def _use_tmp_state():
        global STATE, LOCK, QUEUE
        STATE, LOCK, QUEUE = _tmp, _tmp / ".mech.lock", _tmp / ".mech.queue"

    try:
        _use_tmp_state()
        # ⑥ 写锁排他（硬约束 4 的核心判据；2026-10-15 挪到这里，理由见 ⑥ 处的注释）
        _g1, _w1 = acquire_lock("selftest")
        _g2, _ = acquire_lock("selftest")           # 同一进程再拿 ⇒ 必须被挡住
        release_lock()
        _g3, _w3 = acquire_lock("selftest")         # 释放后应能重拿
        release_lock()
        chk("写锁排他（重复获取必须失败）", _g1 and _g2 is False,
            f"第一次={_g1}({_w1}) 第二次={_g2}（第二次成功 = 锁形同虚设）")
        chk("写锁可释放后重拿", _g3 is True, _w3)

        # ══════════════════════════════════════════════════════════════════════
        # ⑦e A 案：**分域键**（同键互斥 / 跨键并行 / global 双向互斥 / 缺省不变）
        #   打回旧行为（PHASE_LOCK 全映射同一个键）⇒ A-ｂ 必红。
        # ══════════════════════════════════════════════════════════════════════
        chk("A-① phase→键映射：crypto→crypto · main/pools→ashare · 未知 phase→global（保守）",
            (_key_of("crypto"), _key_of("main"), _key_of("pools"), _key_of("不存在")) ==
            ("crypto", "ashare", "ashare", "global"),
            (_key_of("crypto"), _key_of("main"), _key_of("pools"), _key_of("不存在")))
        chk("A-② --lock-key 可显式覆盖（临时会话声明自己在写哪个域）",
            _key_of("crypto", "rep") == "rep" and _key_of("main", "global") == "global")
        set_lock_key("crypto")
        _c1, _ = acquire_lock("crypto-写方")
        set_lock_key("ashare")
        _a1, _wa = acquire_lock("ashare-写方")
        chk("A-③ **跨域并行**：crypto 与 ashare 可同时持有（旧版一把全局锁 ⇒ 必红）",
            bool(_c1) and bool(_a1), f"crypto={_c1} ashare={_a1}({_wa})")
        _c2, _wc = acquire_lock("crypto-第二个")
        chk("A-④ **同域仍严格互斥**：第二个 crypto 拿不到（硬约束 4 一字不改）",
            _c2 is False, f"第二次={_c2}（成功 = 同 catalog 会并发写）")
        # ⚠️ 用**外来 pid**（父进程）造假持有者：`lockfile_holders` 会自排除本进程，
        #    在本进程自检里用自己造的锁必然看不到（首版断言就是这么错的）。
        _fp = os.getppid()
        _atomic_write_json(lock_path("ashare"), {**_tk(_fp, 0, time.time(), "假-ashare写方"),
                                                 "t": time.time(), "hb": time.time()})
        _atomic_write_json(lock_path("global"), {**_tk(_fp, 0, time.time(), "假-global写方"),
                                                "t": time.time(), "hb": time.time()})
        _cv = " ".join(t for _, t in lockfile_holders("crypto"))
        _gv = " ".join(t for _, t in lockfile_holders("global"))
        chk("A-⑤ 跨键闸门：crypto 只被 global 挡（**不被 ashare 挡** = 这就是并行）· global 被域键挡",
            ("global" in _cv) and ("ashare" not in _cv) and ("ashare" in _gv),
            (_cv[:60], _gv[:60]))
        for _k in ("ashare", "global"):
            try:
                lock_path(_k).unlink()
            except Exception:                                        # noqa: BLE001
                pass
        for _k in ("crypto", "ashare"):
            set_lock_key(_k)
            release_lock()
        set_lock_key("global")
        release_lock()
        set_lock_key("ashare")
        release_lock()
        set_lock_key("global")

        # ══════════════════════════════════════════════════════════════════════
        # ⑦d-2 2026-10-18（**包 B / D-03**）：让路点**重取锁**必须带跨键闸门
        #   缺陷：让路前传 `other_writer_running() + lockfile_holders(_lk)`，
        #        让路后只传 `other_writer_running` ⇒ `global`↔域键的互斥在让路后失效
        #        （场景：derive 让路给 03:00 复盘会话，重取锁时 03:30 的 rawbackfill
        #         —— 它持 `global` —— 看不见 ⇒ 两个写方同进一个 catalog，破硬约束 4）。
        #   两条断言：① **机制**（弱回调会拿到锁 / 强回调拿不到 —— 打回旧行为必红）；
        #            ② **调用点**（源码级：让路点那次 `acquire_queued(...)` 里必须有 lockfile_holders）。
        # ══════════════════════════════════════════════════════════════════════
        _fp2 = os.getppid()                     # 外来 pid（父进程）⇒ lockfile_holders 不会自排除
        _now4 = time.time()
        set_lock_key("global")
        _atomic_write_json(LOCK, {**_tk(_fp2, 0, _now4, "假-global写方(如 03:30 rawbackfill)"),
                                  "t": _now4, "hb": _now4})
        set_lock_key("ashare")
        # ⚠️ 把**进程表**这一维钉成"没有非锁感知写方"：本组要测的**只有一个变量** ——
        #    `lockfile_holders` 的贡献。不钉的话，产线上真有人跑落地脚本（实测：同机并发跑
        #    `复权因子xdxr.py` 时）弱回调也会被挡住 ⇒ **假红**（首版就是这么翻车的，实测 rc=1）。
        _saved_owr = globals()["other_writer_running"]
        globals()["other_writer_running"] = lambda: []
        try:
            _weak = acquire_queued(name="弱回调(旧行为)", phase="derive", priority=0,
                                   max_wait=1, yield_max=0, poll=0.2, quiet=True,
                                   check_external=other_writer_running)
            if _weak.get("ok"):                 # 弱回调拿到了（这就是缺陷）⇒ 先放掉再测强回调
                release_lock(_weak.get("token"))
            _strong = acquire_queued(name="强回调(修后)", phase="derive", priority=0,
                                     max_wait=1, yield_max=0, poll=0.2, quiet=True,
                                     check_external=lambda k="ashare": other_writer_running()
                                     + lockfile_holders(k))
        finally:
            globals()["other_writer_running"] = _saved_owr
        chk("⑦d-2a 跨键闸门机制：**弱回调**（只看进程表）会拿到锁、**强回调**（+lockfile_holders）"
            "拿不到 ⇒ 旧行为＝让路后两个写方能并发",
            bool(_weak.get("ok")) and not _strong.get("ok"),
            (f"弱={_weak.get('ok')}({_weak.get('kind')}) 强={_strong.get('ok')}({_strong.get('kind')}) "
             f"/ 强回调原因={_strong.get('why')}"))
        try:
            LOCK.unlink()                       # 清掉假 global 持有者
        except OSError:
            pass
        set_lock_key("ashare")
        release_lock()
        set_lock_key("global")
        release_lock()
        # ── ②调用点（源码级）：把 `main()` 里**每一次** `acquire_queued(...)` 的原文本抠出来断言 ──
        #   ⚠️ 用 `inspect.getsource(main)` 而不是全文件搜：全文件搜会命中**本自检自己**的字符串
        #     字面量（首版就是这么错的：`_src.index("⇄ 让路点")` 命中了自检里那行字面量 ⇒ 假红）。
        import inspect as _inspect
        _main_src = _inspect.getsource(main)
        _calls, _pos = [], 0
        while True:
            _j = _main_src.find("acquire_queued(", _pos)
            if _j < 0:
                break
            _k, _depth = _j + len("acquire_queued("), 1
            while _depth and _k < len(_main_src):
                if _main_src[_k] == "(":
                    _depth += 1
                elif _main_src[_k] == ")":
                    _depth -= 1
                _k += 1
            _calls.append(_main_src[_j:_k])
            _pos = _k
        chk("⑦d-2b main() 里**每一次**取锁都带 `check_external=…+lockfile_holders(…)`"
            "（打回旧行为：让路点那次只传 other_writer_running ⇒ 本断言必红）",
            len(_calls) == 2 and all("lockfile_holders(" in c for c in _calls),
            f"{len(_calls)} 处调用：" + " ｜ ".join(c.replace("\n", " ")[-80:] for c in _calls))

        _nowr = time.time()
        _dpid = _reaped_dead_pid()
        _atomic_write_json(LOCK, {**_tk(_dpid, 100, _nowr, "刚崩掉的写方"), "t": _nowr, "hb": _nowr})
        _bad, _why = holder_reclaimable(read_holder())
        chk("③-a 持有者 pid 已不存在 ⇒ 判**可回收**，且原因指名那个 pid",
            _dpid > 0 and _bad and str(_dpid) in _why, (_dpid, _bad, _why))
        _got, _gw = try_claim(_make_me("回收者", "selftest", 0))
        chk("③-b 真死 pid 的残锁能被**抢到**（回收不是纸上判据）", _got, _gw)
        release_lock()
        _atomic_write_json(LOCK, {**_tk(os.getpid(), 0, _nowr, "活着的持有者"), "t": _nowr, "hb": _nowr})
        _bad2, _why2 = holder_reclaimable(read_holder())
        chk("③-c 持有者存活 + 心跳新鲜 ⇒ **不回收**（抢了就是两个写方）", not _bad2, _why2)
        _got2, _gw2 = try_claim(_make_me("小偷", "selftest", 100))
        chk("③-d 活持有者在前：**优先级再高也不许抢**（只排队）", _got2 is False, _gw2)
        # 心跳停滞的两档：未到上限 ⇒ 只告警不回收；超过上限 ⇒ 回收
        _hb_old = _nowr - HOLDER_MAX_S - 10
        _atomic_write_json(LOCK, {**_tk(os.getpid(), 0, _hb_old, "卡死的持有者"),
                                  "t": _hb_old, "hb": _hb_old})
        _bad3, _why3 = holder_reclaimable(read_holder(), _nowr, _all_alive)
        chk("③-e 存活但心跳停 > 上限 ⇒ 回收（判据②）", _bad3 and "心跳" in _why3, _why3)
        _hb_ok = _nowr - HEARTBEAT_S
        _atomic_write_json(LOCK, {**_tk(os.getpid(), 0, _nowr - 9999, "长轮写方"),
                                  "t": _nowr - 9999, "hb": _hb_ok})
        _bad4, _why4 = holder_reclaimable(read_holder(), _nowr, _all_alive)
        chk("③-f 活着的**长轮**（持锁 9999s 但心跳新鲜）⇒ 不回收（旧实现会按 2h 抢走）",
            not _bad4, _why4)
        try:
            LOCK.unlink()
        except OSError:
            pass

        # ④ 让路超限 ⇒ 「让路失败/稍后再试」（**不是 rc=0，也不永久挂**）
        _nowr2 = time.time()
        _atomic_write_json(LOCK, {**_tk(os.getpid(), 100, _nowr2, "复盘会话"),
                                  "t": _nowr2, "hb": _nowr2})
        _t1 = time.time()
        _res = acquire_queued(name="机械补拉", phase="selftest", priority=0,
                              max_wait=6, yield_max=1, poll=0.3, quiet=True)
        _el = time.time() - _t1
        chk("④-a 被更高优先级挡住的等待者：让路预算用尽 ⇒ kind=yield_timeout（不是 busy_timeout）",
            _res["kind"] == "yield_timeout", (_res["kind"], _res["why"]))
        chk("④-b 让路超限**按预算收场**（1s 预算 ⇒ ≤4s 返回；旧实现会一路等到等待上限 6s）",
            _el <= 4.0, f"实际 {_el:.1f}s（kind={_res['kind']}）")
        chk("④-c 收场原因**可解释**（指名持有者优先级 100 > 本进程 0）",
            "100" in str(_res["why"]), _res["why"])
        _t2 = time.time()
        _res0 = acquire_queued(name="机械补拉", phase="selftest", priority=0,
                              max_wait=6, yield_max=0, poll=0.3, quiet=True)
        chk("④-d `--yield-max 0` = 不让路：立即 yield_timeout（预算不是装饰）",
            _res0["kind"] == "yield_timeout" and (time.time() - _t2) <= 2.0,
            (_res0["kind"], f"{time.time() - _t2:.1f}s"))
        # ④-e 端到端：真跑一次编排器，断言 rc=3 + 「让路失败」台账（不是 rc=0 假装做完）
        # 🔴 A 案（2026-10-15）：`--phase crypto` 的子进程现在取 **crypto 域键** ⇒ 让路测试的持有者
        #    必须也出现在该键文件里；否则子进程拿到的是**另一把锁**、④-e 会假绿（实测踩到）。
        try:
            _blk_doc = json.loads(LOCK.read_text(encoding="utf-8"))
            _atomic_write_json(lock_path("crypto"), _blk_doc)
        except Exception:                                            # noqa: BLE001
            pass
        _r = subprocess.run([PY, __file__, "--phase", "cryptobatch", "--only", "b0",
                             "--yield-max", "2", "--wait-writers", "10", "--ignore-memory"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            env=_env_st, cwd=str(ROOT), timeout=120)
        _tail = ((_r.stdout or "") + (_r.stderr or ""))[-400:]
        _yrec = sorted(_tmp.glob("机械_cryptobatch_*_yield.json"))
        _ydoc = json.loads(_yrec[0].read_text(encoding="utf-8")) if _yrec else {}
        chk("④-e 让路超限的编排器**退出 rc=3**（既不是 rc=0，也没有永久挂）",
            _r.returncode == 3, f"rc={_r.returncode}；尾部：{_tail}")
        chk("④-f 让路超限**如实留痕**：台账 verdict=YIELD_FAILED(让路失败，稍后再试) + blocker + 未跑的步",
            "让路失败" in str(_ydoc.get("verdict")) and bool(
                (_ydoc.get("give_up") or {}).get("blocker"))
            and _ydoc.get("skipped_pending") == ["b0"],
            f"{_ydoc.get('verdict')!r} / give_up={_ydoc.get('give_up')} / pending={_ydoc.get('skipped_pending')}")
        for _f in _tmp.glob("机械_cryptobatch_*_yield.json"):
            _f.unlink()

        # ⑤ 真·两进程并发取锁（旧轮询式会互等到超时 —— 至少一个必须推进）
        # ⚠️ 先把 ④ 组的"高优先级持有者"清掉：那是我自己 pid 的假持有者，留着会让探针一直让路。
        try:
            LOCK.unlink()
        except OSError:
            pass
        for _f in (QUEUE.glob("q_*.json") if QUEUE.exists() else []):
            _f.unlink()
        _probe_args = ["--json", "--hold", "2", "--wait-writers", "25", "--yield-max", "20",
                       "--poll", "1.5"]
        _p1 = subprocess.Popen([PY, __file__, "--lock-probe", "P1"] + _probe_args,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               encoding="utf-8", errors="replace", env=_env_st, cwd=str(ROOT))
        time.sleep(0.4)
        _p2 = subprocess.Popen([PY, __file__, "--lock-probe", "P2"] + _probe_args,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               encoding="utf-8", errors="replace", env=_env_st, cwd=str(ROOT))
        _t3 = time.time()
        _o1, _e1 = _p1.communicate(timeout=90)
        _o2, _e2 = _p2.communicate(timeout=90)
        _wall = time.time() - _t3

        def _last_json(txt):
            for ln in reversed((txt or "").strip().splitlines()):
                try:
                    d = json.loads(ln)
                    if isinstance(d, dict) and "ok" in d:
                        return d
                except Exception:                                   # noqa: BLE001
                    continue
            return {}

        _j1, _j2 = _last_json(_o1), _last_json(_o2)
        chk("⑤-a 真·两进程并发：**至少一个拿到锁**（旧轮询式会双双等到超时、什么都干不了）",
            bool(_j1.get("ok")) or bool(_j2.get("ok")), (_j1, _j2))
        chk("⑤-b 没拿到的那一方必须**明确放弃**（busy/yield_timeout），不许永久挂",
            all((j.get("ok") or j.get("kind") in ("busy_timeout", "yield_timeout"))
                for j in (_j1, _j2)), (_j1, _j2))
        chk("⑤-c 按次序推进（FIFO 不互等）：两个都拿到，且各自 rc=0",
            bool(_j1.get("ok")) and bool(_j2.get("ok")) and _p1.returncode == 0
            and _p2.returncode == 0, (f"rc={_p1.returncode}/{_p2.returncode}", _j1, _j2, _e1, _e2))
        chk("⑤-d 锁过期票据不会残留（等待者退出即撤票 ⇒ 下一个人不用等僵尸）",
            not list(QUEUE.glob("q_*.json")) if QUEUE.exists() else True,
            [f.name for f in QUEUE.glob("q_*.json")] if QUEUE.exists() else [])
        print(f"  （⑤ 实测：两进程并发取锁墙钟 {_wall:.1f}s）")

        # ══════════════════════════════════════════════════════════════════════
        # ⑦f 2026-10-18（**包 B / D-02**）：月度池守卫 —— **注入日期**把"11-01 会怎样"钉死
        #   真实日历（`交易日历.csv` 实读）：2026-10 首个交易日 = **10-08**、11 月 = **11-02**（11-01 是周日）、
        #   12 月 = 12-01。旧口径 = "今天必须**正好**是本月首个交易日"，而 Windows 触发器是
        #   "每月日历日 1 日" ⇒ 1 日非交易日就**整月跳过**（11-01 ⇒ 下次要等 12-01）。
        #   ③ 是"打回旧行为必判红"的那条断言：旧口径在 11-09 会判**跳过**（整月没人兜底）。
        # ══════════════════════════════════════════════════════════════════════
        _g = pools_guard
        _o1, _w1, _k1 = _g("20261101", "20261102", False, "")
        chk("⑦f-① 2026-11-01（周日，早于本月首个交易日 11-02）⇒ **不放行**（拦下），原因**指名**首个交易日",
            _o1 is False and "20261102" in _w1 and _k1 == "before_first", (_o1, _w1, _k1))
        chk("⑦f-② 2026-11-02（本月首个交易日当天）⇒ 放行",
            _g("20261102", "20261102", True, "")[0] is True)
        _o3, _w3, _ = _g("20261109", "20261102", True, "")
        chk("⑦f-③ **关键负例**：2026-11-09（已过首个交易日、本月尚未刷新）⇒ 放行 —— "
            "旧口径（today 必须 == first）在这里**不放行**，即「整月没人兜底」",
            _o3 is True, (_o3, _w3))
        _o4, _w4, _ = _g("20261008", "20261008", True, "")
        chk("⑦f-④ 2026-10：首个交易日是 **10-08**（日历实读）⇒ 修后 10-08 放行；"
            "「只在 day 1~7 探测」这类窗口**盖不住**它（10-01~10-07 全非交易日）",
            _o4 is True and _w4.count("20261008") >= 1, (_o4, _w4))
        chk("⑦f-⑤ 非交易日（周六、已过首个交易日）⇒ **不放行**（不在周末/节假日刷池）",
            _g("20261107", "20261102", False, "")[0] is False)
        chk("⑦f-⑥ 幂等闭锁：本月已成功刷新 ⇒ **不放行**（同月不重复刷）",
            _g("20261103", "20261102", True, "202611")[0] is False)
        chk("⑦f-⑦ 跨月不误闭锁：台账记的是上月 ⇒ 本月照常放行",
            _g("20261201", "20261201", True, "202611")[0] is True)
        chk("⑦f-⑧ 日历读不到（first=None）⇒ 放行（沿用旧口径：拿不到日历不阻断，池刷新幂等）",
            _g("20261101", None, False, "")[0] is True)
        _p1 = write_pools_refresh(day="20261008", verdict="PASS")       # 台账往返（写 → 读 → 闭锁）
        _led = read_pools_refresh()
        _cur = datetime.now().strftime("%Y%m")
        chk("⑦f-⑨ 成功台账往返：写入后 read 得到本月 ⇒ 守卫②闭锁（不重复刷）",
            _p1.exists() and _led.get("month") == _cur
            and _g(_cur + "09", _cur + "02", True, _led.get("month"))[0] is False,
            (_led, _g(_cur + "09", _cur + "02", True, _led.get("month"))))
        _sp = record_pools_skip("20261101", "自检：早于本月首个交易日",
                                {"first": "20261102", "kind": "before_first", "month": "202611"})
        _sd = json.loads(_sp.read_text(encoding="utf-8"))
        chk("⑦f-⑩ **拦下时留痕**真的落盘（旧实现零台账零日志）：文件在 + items 末条记着那天的原因与首个交易日",
            _sp.exists() and _sd["items"][-1]["today"] == "20261101"
            and _sd["items"][-1].get("first") == "20261102", (_sp.name, _sd["items"][-1]))
        # 去重（2026-10-18 加）：每日探测后"同月同原因"一个月会命中 ~29 次 —— 只留一条 + 计数，
        # 否则滚动的 40 条被同质条目挤满、月初那几条有用的被顶出去（打回去重 ⇒ 本断言必红）。
        _n0 = len(_sd["items"])
        record_pools_skip("20261101", "自检：早于本月首个交易日（第二次）",
                          {"first": "20261102", "kind": "before_first", "month": "202611"})
        _sd2 = json.loads(_sp.read_text(encoding="utf-8"))
        chk("⑦f-⑪ 留痕**同月同原因去重**（就地 n+1、保留 first_at），条数不增",
            len(_sd2["items"]) == _n0 and _sd2["items"][-1]["n"] == 2
            and _sd2["items"][-1].get("first_today") == "20261101", _sd2["items"][-1])

        # ══════════════════════════════════════════════════════════════════════
        # ⑦f-b **池覆盖过期 ⇒ fail-safe 放行**（2026-11-01 02:10 质检轮实测缺陷的回归）
        #   现场：`2026-11-01`（周日）池覆盖末端 = `2026-10-31` ⇒ 已过期，而守卫只认
        #   「本月首个交易日（11-02）当天或之后」⇒ **1 号一整天池不可用**：
        #   消费侧 alpha panel/bench rejected + 池库体检 4 条 errors。病根是**放行条件太窄**，
        #   而"不在非交易日刷池"是软约束（刷新幂等 + 月度台账闭锁，多刷一次无副作用）。
        #   ⚠️ 打回旧行为（去掉 expired 分支）⇒ ⑫⑬⑭ 三条必红。
        # ══════════════════════════════════════════════════════════════════════
        _ex = ("etf_asset", "etf_liquid")
        _o12, _w12, _k12 = _g("20261101", "20261102", False, "", _ex)
        chk("⑦f-⑫ **覆盖已过期 + 早于首个交易日 + 非交易日 ⇒ 放行**（旧口径此处拦下 ⇒ 池整天不可用）",
            _o12 is True and _k12 == "expired" and "etf_asset" in _w12, (_o12, _w12, _k12))
        _o13, _w13, _k13 = _g("20261107", "20261102", False, "", _ex)
        chk("⑦f-⑬ 覆盖已过期 + 周末（已过首个交易日）⇒ 仍放行（过期是硬约束，优先于'不在周末刷池'）",
            _o13 is True and _k13 == "expired", (_o13, _w13, _k13))
        _o14, _w14, _k14 = _g("20261103", "20261102", True, "202611", _ex)
        chk("⑦f-⑭ **幂等闭锁优先**：本月已成功刷新过 ⇒ 即便 expired 参数非空也不放行"
            "（否则台账被绕过 = 天天刷池）",
            _o14 is False and _k14 == "refreshed", (_o14, _w14, _k14))
        _o15, _w15, _k15 = _g("20261101", "20261102", False, "", ())
        chk("⑦f-⑮ **空 expired ⇒ 行为逐位不变**（旧调用/旧测试不受影响）",
            _o15 is False and _k15 == "before_first", (_o15, _w15, _k15))
        _exd = expired_monthly_pools("19700101")
        chk("⑦f-⑯ `expired_monthly_pools` 是**真读库**（1970 年视角：5 个月度池应全部'未过期'=空；"
            "读不到库也返回 [] 而不抛）", isinstance(_exd, list), _exd)
        # ⑦f-⑰~⑲ 闭锁台账的**准入判据**（2026-11-01 加；现场 = 10-29 刷新 rc=0 且记了 PASS，
        #   而覆盖末端仍停 10-31 ⇒ 「刷过」≠「覆盖面推进了」）
        _la = pools_ledger_allowed
        chk("⑦f-⑰ **覆盖没推进 ⇒ 不许记账**（打回旧行为：旧口径只判 verdict+PASS 就记 ⇒ 必红）",
            _la("PASS", ["p2"], ["etf_asset"])[0] is False,
            _la("PASS", ["p2"], ["etf_asset"]))
        chk("⑦f-⑱ 覆盖已推进 + PASS + p2 成功 ⇒ 记账（正常路径不能被这条误伤）",
            _la("PASS", ["p1", "p2", "p3"], [])[0] is True, _la("PASS", ["p1", "p2", "p3"], []))
        chk("⑦f-⑲ 两个否决分支各自成红：verdict≠PASS / p2 没跑成功 ⇒ 都不记账",
            _la("FAIL", ["p2"], [])[0] is False and _la("PASS", ["p1"], [])[0] is False)

        # ══════════════════════════════════════════════════════════════════════
        # ⑦f-⑳ **覆盖推进断言**（2026-11-01 清理轮 / DEF-20261101-02 acceptance ②）
        #   现场（实测两轮）：p2 `pool refresh` rc=0、行数一行没变（etf_liquid 恒 21,082）、
        #   覆盖末端恒 2026-10-31，而整轮 verdict 仍可能 PASS。修法 = 把「coverage_end 必须
        #   ≥ 当月末」做成能变红的步（`p2c`）。
        #   ⚠️ 判到**当月末**而不是「今天」：⑳b 就是区分这两者的那条 —— 覆盖进到月中
        #   （11-15 ≥ 今天 11-01，但 < 当月末 11-30）在「只比今天」的实现下会**假绿**。
        # ══════════════════════════════════════════════════════════════════════
        _cb = pools_coverage_behind
        _sp_ok = {p: "2026-11-30" for p in POOLS_MONTHLY}
        chk("⑦f-⑳ 覆盖都到当月末 ⇒ 空列表（判绿；正常路径不许被误伤）",
            _cb("20261101", _sp_ok) == [], _cb("20261101", _sp_ok))
        _sp_bad = dict(_sp_ok, etf_liquid="2026-10-31")
        _cb_bad = _cb("20261101", _sp_bad)
        chk("⑦f-⑳a 覆盖停在 10-31（现场形态）⇒ 命中且点出池名/末端/目标三件套",
            [(p, e, m) for p, e, m in _cb_bad] == [("etf_liquid", "2026-10-31", "2026-11-30")],
            _cb_bad)
        _sp_half = dict(_sp_ok, etf_asset="2026-11-15")
        chk("⑦f-⑳b **半截推进也判红**：末端 11-15 ≥ 今天(11-01) 但 < 当月末(11-30) —— "
            "把断言放宽成「只比今天」⇒ 本条必红（这正是本单的病）",
            _cb("20261101", _sp_half) == [("etf_asset", "2026-11-15", "2026-11-30")],
            _cb("20261101", _sp_half))
        chk("⑦f-⑳c 跨年月份边界：12 月的当月末是 12-31（`_month_end` 不许把 12 月算成 13 月）",
            _month_end("20261205") == "2026-12-31" and _month_end("20260210") == "2026-02-28"
            and _month_end("20261101") == "2026-11-30",
            (_month_end("20261205"), _month_end("20260210"), _month_end("20261101")))
        chk("⑦f-⑳d 池整个读不到（spans 缺项/空）⇒ 也算没推进（「证明不了」不许当「推进了」）",
            len(_cb("20261101", {})) == len(POOLS_MONTHLY)
            and ("etf_liquid", "", "2026-11-30") in _cb("20261101", {"etf_liquid": ""}),
            (_cb("20261101", {}), _cb("20261101", {"etf_liquid": ""})))
        _p2c = {s[0]: s for s in build_steps("pools", "20260101", "2026-01-01")}.get("p2c")
        chk("⑦f-⑳e `--phase pools` 真的挂了 p2c 步（判据写在报告里不算接线）",
            _p2c is not None and "--pools-coverage-assert" in " ".join(_p2c[2])
            and _p2c[3] == ["p2"], _p2c)

        # ══════════════════════════════════════════════════════════════════════
        # ⑳f~⑳k **原始层域 ⇒ 必须有载体**（2026-11-01 加 / DEF-20261031-01 acceptance ④）
        #   同一形态连出两例（10-30 东财六族 / 10-31 news）⇒ 缺的不是脚本，是判据。
        #   ⚠️ 这里是"**只许缩小的白名单**"：缺口必须**恰好等于**已登记待办 ——
        #      新增无载体的域 ⇒ 红；news 接上后忘了清待办 ⇒ 红；待办过复查日 ⇒ 红。
        # ══════════════════════════════════════════════════════════════════════
        _dv = domain_carrier_verdict
        # 自检的 STATE 是隔离临时目录（见上方 `_use_tmp_state`）⇒ 读不到产线开关 ⇒ news 算「开关没开」。
        # 产线形态 = ⑧f 已挂 ingest/main + `_state\日更\启用_news.json` enabled=true（老板 11-01 批，until 12-31）
        # ⇒ 用 `gates={"news": True}` 显式给"今天"；负例方向仍用默认（开关关），证明不自我宣称已覆盖。
        _dneg, _dnegwhy, _dunc = _dv()
        _dprod, _dprodwhy, _dproduc = _dv(gates={"news": True})
        chk("⑳f 今天：缺口**恰好等于**已登记待办（news 已摘 —— 载体就位 + 开关已开 ⇒ 两侧皆空）",
            _dprod is True and _dproduc == [] and set(_dproduc) == set(DOMAIN_CARRIER_TODO),
            (_dproduc, _dprodwhy, _dnegwhy))
        chk("⑳f' 开关没开时 news 确实算缺口（不许自说自话地「已覆盖」）",
            "news" in _dunc, _dunc)
        _ds = carrier_scripts()
        _dm, _dmwhy, _dmunc = _dv(domains=_raw_domains() + ("__新域__",), scripts=_ds)
        chk("⑳g **新登记一个域但没人跑 ⇒ 判红**（这正是「声明 ≠ 接线」的入口）",
            _dm is False and "__新域__" in _dmunc, _dmwhy)
        _dopen = _dv(scripts=_ds | {"快讯日更.py"}, gates={"news": True},
                     todo={"news": ("DEF-20261031-01", "2099-01-01")})
        chk("⑳h news 补上载体（开关也开）而**待办没清** ⇒ 判红（夹具：todo 显式传入）"
            "（强制本单闭环：不许接上了还让待办烂在表里）",
            _dopen[0] is False and "没清理" in (_dopen[1] or ""), _dopen[1])
        _dexp = _dv(today="20261202", gates={"news": True},
                    todo={"news": ("DEF-20261031-01", "2026-12-01")})
        chk("⑳i 待办**过复查日** ⇒ 判红（不许永久挂着；夹具：todo 显式传入）",
            _dexp[0] is False and "复查日" in _dexp[1], _dexp[1])
        chk("⑳j 载体来源同时吃 phase argv 与 BACKFILL（否则 `pool` 的调样公告会被误判成没载体）",
            {"快讯日更.py", "中证调样公告落地.py"} <= _ds, sorted(_ds)[:6])
        _i8f = {s[0]: s for s in build_steps("ingest", "20260101", "2026-01-01")}
        _m8f = {s[0]: s for s in build_steps("main", "20260101", "2026-01-01")}
        chk("⑳k ⑧f 快讯日更已挂进 ingest **与** main，且 argv 带 `--gate`（默认关，不真跑）",
            "8f" in _i8f and "8f" in _m8f and "--gate" in _i8f["8f"][2]
            and "--gate" in _m8f["8f"][2] and _i8f["8f"][4] is False,
            (_i8f.get("8f", [None, None, None, None, None])[4],))
        # ⑳m 同一形态**第三例**：公告正文 PDF（DEF-20261110-86）。改前 `公告PDF归档.py` 在仓、
        #   参数齐全、自己还有 `--self-test`，但编排器与 `tasks.json` 里 **0 命中** ⇒ 从未被
        #   日常跑过，覆盖率实测 ok 303/15,381 = **1.97%** 而没有任何判据会红。这条钉住"挂上了"，
        #   改回"只有脚本没有载体" ⇒ 本断言必红（载体判据不许只写在报告里）。
        chk("⑳m ⑧g 公告PDF归档已挂进 ingest **与** main，argv 带 `--gate`、非关键、依赖 ⑧d",
            "8g" in _i8f and "8g" in _m8f and "--gate" in _i8f["8g"][2]
            and "--gate" in _m8f["8g"][2] and _i8f["8g"][4] is False
            and _i8f["8g"][3] == ["8d"] and "公告PDF归档.py" in _ds,
            (_i8f.get("8g"), _m8f.get("8g")))
        # 两个开关读法必须**同口径**（`快讯日更.gate_state` 是正本，本文件是编排器侧副本）
        try:
            _gd = _tmp / "newsgate"
            _gd.mkdir(exist_ok=True)
            _gf = _gd / "启用_news.json"
            _gf.write_text(json.dumps({"enabled": True, "approved_by": "老板"},
                                      ensure_ascii=False), encoding="utf-8")
            _mine_on = news_gate_open(_gf)[0]
            _gf.write_text(json.dumps({"enabled": True}, ensure_ascii=False), encoding="utf-8")
            _mine_nosign = news_gate_open(_gf)[0]
            _sys_p = str(ROOT / "scripts" / "v2" / "落地")
            _addp = _sys_p not in sys.path
            if _addp:
                sys.path.insert(0, _sys_p)
            try:
                import 快讯日更 as _NEWS                              # noqa: PLC0415
            finally:
                if _addp:
                    sys.path.remove(_sys_p)
            _theirs_ok = _NEWS.gate_state(_gf)[0]
            _gf.write_text(json.dumps({"enabled": True, "approved_by": "老板"},
                                      ensure_ascii=False), encoding="utf-8")
            _theirs_on = _NEWS.gate_state(_gf)[0]
            chk("⑳l 开关两处读法**同口径**（编排器副本 vs `快讯日更.gate_state` 正本）："
                "有签字人 ⇒ 都开；没签字人 ⇒ 都关",
                (_mine_on, _mine_nosign, _theirs_on, _theirs_ok) == (True, False, True, False),
                (_mine_on, _mine_nosign, _theirs_on, _theirs_ok))
        except Exception as _e18:                                    # noqa: BLE001
            chk("⑳l 开关两处读法同口径（**没跑成**：import `快讯日更` 失败）", False,
                f"{type(_e18).__name__}: {_e18}")

        # ══════════════════════════════════════════════════════════════════════
        # ⑦g `--status` 的排序口径（2026-10-23 修 bug 的回归）
        #    旧实现 `sorted(glob("机械_*.json"), reverse=True)[:N]` 按**文件名**倒序 ⇒
        #    phase 名参与字典序，取前 N 只出 with-lock/research（实测当天 --status 12
        #    一条 crypto/main/ingest/derive 都看不到）。这里构造**文件名顺序与时间顺序相反**
        #    的三条台账：改回旧口径 ⇒ 断言必红。
        # ══════════════════════════════════════════════════════════════════════
        for _nm, _ts in (("机械_with-lock_20990101-000000.json", "2099-01-01T00:00:00"),
                         ("机械_research_20990102-000000.json", "2099-01-02T00:00:00"),
                         ("机械_crypto_20990103-000000.json", "2099-01-03T00:00:00")):
            (_tmp / _nm).write_text(
                json.dumps({"schema": 1, "started": _ts, "verdict": "PASS", "steps": []},
                           ensure_ascii=False), encoding="utf-8")
        _got = [p.name for p in _ledger_files_recent(3)]
        chk("⑦g `--status` 按 `started` 排序（旧按文件名 ⇒ crypto/ingest/derive 永远看不见）",
            _got == ["机械_crypto_20990103-000000.json",
                     "机械_research_20990102-000000.json",
                     "机械_with-lock_20990101-000000.json"], _got)

        # ══════════════════════════════════════════════════════════════════════
        # ⑦g-2 台账路径**唯一真相**（2026-12-09，02:40 夜间轮实测 bug 的回归）
        #   病灶：结尾 `print("台账：…")` 自己拼 `机械_<stamp>.json`（漏 phase），
        #   与写入的 `机械_<phase>_<stamp>.json` 不一致 ⇒ 按打印路径打不开文件。
        #   修法 = 写入与打印都调 `ledger_path()`；这里钉死「名字必须含 phase」，
        #   把 `ledger_path` 改回不带 phase ⇒ 断言必红。
        # ══════════════════════════════════════════════════════════════════════
        _lp = ledger_path("derive", "20990104-000000")
        chk("⑦g-2 台账路径含 phase 段（写入/打印同一函数；漏 phase ⇒ 按打印路径打不开文件）",
            _lp.name == "机械_derive_20990104-000000.json", _lp.name)

        # ══════════════════════════════════════════════════════════════════════
        # ⑦h **phase 暂停硬闸**（2026-10-28，加密业务层重建 P-1）
        #   为什么这组必须存在：冷冻期的唯一失效形态是"**闸没生效而没人知道**"——
        #   ① 忘了关 ⇒ 永久静默停写（技术债 1）；② 该停没停 ⇒ 写进正在重建的旧库（污染）。
        #   故四条状态各钉一条纯函数断言，外加**真起一个子进程**的端到端一条（rc 是唯一真判据）。
        # ══════════════════════════════════════════════════════════════════════
        _T0 = datetime(2026, 11, 1, 12, 0, 0)
        _pausew = _tmp / "pause"
        _pausew.mkdir(exist_ok=True)
        _r0 = read_phase_pause("cryptonight", now=_T0, state_dir=_pausew)
        chk("⑦h-① 没有暂停文件 ⇒ 未暂停（kind=absent）",
            _r0["paused"] is False and _r0["kind"] == "absent", _r0["kind"])
        _pf = pause_path("cryptonight", _pausew)
        _pf.write_text(json.dumps({"reason": "自检：冻结写链", "approved_by": "自检",
                                   "until": "2026-11-30"}, ensure_ascii=False), encoding="utf-8")
        _r1 = read_phase_pause("cryptonight", now=_T0, state_dir=_pausew)
        chk("⑦h-② 文件在 + until 未到 ⇒ **暂停**（kind=active，剩 30 天（向上取整），未进 3 天告警窗）",
            _r1["paused"] is True and _r1["kind"] == "active"
            and _r1["days_left"] == 30 and _r1["expiring_soon"] is False,
            (_r1["kind"], _r1["days_left"], _r1["expiring_soon"]))
        _r2 = read_phase_pause("cryptonight", now=datetime(2026, 11, 28, 12, 0, 0), state_dir=_pausew)
        chk("⑦h-③ 到期前 ≤3 天 ⇒ **告警**（expiring_soon=True；忘了关就靠这条被人看见）",
            _r2["paused"] is True and _r2["expiring_soon"] is True, _r2["expiring_soon"])
        _r3 = read_phase_pause("cryptonight", now=datetime(2026, 12, 1, 12, 0, 0), state_dir=_pausew)
        chk("⑦h-④ until 过期 ⇒ **自动失效 = 未暂停**（kind=expired，并说明'已到期'）",
            _r3["paused"] is False and _r3["kind"] == "expired"
            and any("到期" in p for p in _r3["problems"]), (_r3["kind"], _r3["problems"]))
        _pf.write_text(json.dumps({"reason": "自检：缺 until", "approved_by": "自检"},
                                  ensure_ascii=False), encoding="utf-8")
        _r4 = read_phase_pause("cryptonight", now=_T0, state_dir=_pausew)
        chk("⑦h-⑤ `until` 缺失 ⇒ **fail-closed 仍算暂停**（读不懂的冻结令不许当成没冻结）",
            _r4["paused"] is True and _r4["kind"] == "invalid"
            and any("until" in p for p in _r4["problems"]), (_r4["kind"], _r4["problems"]))
        _pf.write_text("{ 这不是 JSON", encoding="utf-8")
        _r5 = read_phase_pause("cryptonight", now=_T0, state_dir=_pausew)
        chk("⑦h-⑥ 坏 JSON ⇒ **fail-closed 仍算暂停**（并说明解析失败）",
            _r5["paused"] is True and _r5["kind"] == "invalid", _r5["kind"])
        _pf.write_text(json.dumps({"reason": "自检：纯日期语义", "approved_by": "自检",
                                   "until": "2026-11-30"}, ensure_ascii=False), encoding="utf-8")
        chk("⑦h-⑦ 纯日期 until 按**当日末刻**：11-30 12:00 仍暂停、12-01 00:30 才失效",
            read_phase_pause("cryptonight", now=datetime(2026, 11, 30, 12, 0, 0),
                             state_dir=_pausew)["paused"] is True
            and read_phase_pause("cryptonight", now=datetime(2026, 12, 1, 0, 30, 0),
                                 state_dir=_pausew)["paused"] is False)
        _pf.unlink()
        # 端到端：**真起一个子进程**跑 `--phase cryptonight`（`ADATA_PY` 指向不存在的解释器 ⇒
        # 万一闸没拦住、真去跑 n1/n3，子进程只会 rc=125 启动失败，**绝不会写到旧库**；
        # 而"rc=0 + SKIP(paused)"只有在闸生效时才可能出现 ⇒ 这条断言能红）。
        _envp = {**os.environ, "PYTHONIOENCODING": "utf-8", "ADATA_MECH_STATE": str(_pausew),
                 "ADATA_LOG_DIR": str(_tmp / "logs"),    # 同 ④-e：自检子进程不许污染产线日志
                 "ADATA_PY": str(_tmp / "no-such-python.exe")}
        # ⚠️ 2026-12-01 修夹具：这条端到端跑的是**真子进程**（用真实时钟），原来写死
        #    `until: 2026-11-30` ⇒ 过了那天闸就按"已到期"放行、断言恒红（12-01 00:16 实测
        #    ⑦h-⑧/⑨ 两条因此 FAIL）。⇒ until 改成"今天 +7 天"，与时钟脱钩；断言一字未改
        #    （仍要求 rc=0 + SKIP(paused) + 原因文本 + 留痕文件）。
        _pf.write_text(json.dumps({"reason": "自检：端到端暂停", "approved_by": "自检",
                                   "until": (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")},
                                  ensure_ascii=False), encoding="utf-8")
        _pr = subprocess.run([PY, __file__, "--phase", "cryptonight", "--ignore-memory",
                              "--json"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", env=_envp, cwd=str(ROOT), timeout=180)
        _po = (_pr.stdout or "") + (_pr.stderr or "")
        chk("⑦h-⑧ **端到端**：暂停时 `--phase cryptonight` ⇒ rc=0 + SKIP(paused) + "
            "打印原因/到期（且一步都没跑）",
            _pr.returncode == 0 and "SKIP(paused)" in _po and "自检：端到端暂停" in _po,
            (f"rc={_pr.returncode}", _po.strip().splitlines()[:3]))
        _pl = sorted(x.name for x in _pausew.glob("机械_cryptonight_*_paused.json"))
        chk("⑦h-⑨ 暂停轮**留痕**：`机械_<phase>_<stamp>_paused.json`（verdict=SKIP(paused)）",
            len(_pl) == 1 and json.loads(
                (_pausew / _pl[0]).read_text(encoding="utf-8"))["verdict"] == "SKIP(paused)",
            _pl)
        _pf.unlink()
        _pr2 = subprocess.run([PY, __file__, "--phase", "cryptonight", "--ignore-memory",
                               "--no-writer-guard", "--json"], capture_output=True, text=True,
                              encoding="utf-8",
                              errors="replace", env=_envp, cwd=str(ROOT), timeout=180)
        chk("⑦h-⑩ 删掉文件 ⇒ **闸不再拦**（rc≠0：真去跑步骤了，`ADATA_PY` 是假解释器 ⇒ 全失败）",
            _pr2.returncode != 0 and "SKIP(paused)" not in ((_pr2.stdout or "") + (_pr2.stderr or "")),
            (f"rc={_pr2.returncode}",))
        # ⑦h-⑫（2026-11-04 加）：**自检的失败噪声必须落在临时日志目录**。
        #   能红：把 `ADATA_LOG_DIR` 从 `_envp` 摘掉 ⇒ 子进程的 rc=125/让路记录会写进产线 `logs\`，
        #   于是 `日志.py list/grep` 把夹具当产线故障（02:10 轮实测踩到）。
        _stlog = Path(_envp["ADATA_LOG_DIR"])
        chk("⑦h-⑫ 自检子进程的日志落**临时目录**（不污染产线 `logs\\`；否则夹具被读成产线失败）",
            _tmp in _stlog.parents and _stlog.exists() and any(_stlog.rglob("*.jsonl*")),
            (str(_stlog), sorted(x.name for x in _stlog.rglob("*") if x.is_file())[:3]))
        _pr3 = subprocess.run([PY, __file__, "--pause-status", "--json"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=_envp,
                              cwd=str(ROOT), timeout=120)
        _pj = {}
        try:
            _pj = json.loads((_pr3.stdout or "").strip().splitlines()[-1])
        except Exception:                                            # noqa: BLE001
            pass
        chk("⑦h-⑪ `--pause-status --json` 可解析、覆盖全部 phase（体检 ⑨ 的机器接口）",
            _pr3.returncode == 0 and len(_pj.get("phases") or []) == len(PHASES),
            (_pr3.returncode, list(_pj)[:3]))
    finally:
        STATE, LOCK, QUEUE = _saved
        shutil.rmtree(_tmp, ignore_errors=True)

    # ㉟ `--plan --json` 的**数据步↔判据步**判据（2026-11-30，DEF-20261112-10 ⑤）—— 四条都能红
    #   病灶：`--plan` 只打人读总表，"数据步有没有被门禁步硬依赖"没有任何机械判据
    #   ⇒ 2026-11-02 / 11-13 那两次「⑤门禁 T5 红 ⇒ ⑦指标整天没跑」只能事后读台账发现。
    #   负例化身：① 把 `is_gate_step` 改成只认 `质检`（丢掉 `门禁`/`run_all.py`）⇒ ㉟a 红；
    #              ② 把 `blocking_data_steps` 里的 `~` 过滤删掉 ⇒ ㉟b 的软依赖那条红；
    #              ③ 把真实表里的 `7 ← 5g` **改回硬依赖** ⇒ ㉟c/㉟d/㉟e 红（2026-12-01 结清后
    #                 的形态：真表应为空集，回到硬依赖就是回归）；
    #              ④ 让 `show_plan(as_json=True)` 不打 envelope（或打两份 stdout）⇒ ㉟d 红。
    chk("㉟a 判据步口径：`质检`/`门禁`/`run_all.py` 命中；数据步命令不命中",
        (is_gate_step([PY, str(ROOT / "scripts" / "v2" / "质检" / "加密质检.py")])
         and is_gate_step([PY, str(ROOT / "scripts" / "v2" / "质检" / "门禁.py"), "--full"])
         and is_gate_step([PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T5"])
         and not is_gate_step([MDT, "build-ind", "--freq", "day"])
         and not is_gate_step([PY, str(ROOT / "scripts" / "v2" / "落地" / "派生频率落地.py")])),
        "口径被改弱 ⇒ 本组判据全变假绿")
    _gp = ("5g", "⑤门禁 T5", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py")],
           ["5"], True, 600)
    _fix = [("5", "⑤派生", [PY, "x.py"], ["4"], True, 1800), _gp,
            # 硬依赖判据步 ⇒ **必须检出**（这就是要判红的形态）
            ("7", "⑦指标", [MDT, "build-ind"], ["5g"], True, 1800),
            # 软依赖判据步 ⇒ **不算**（先例 `~0`/`~r1`/`~b1`：判据红不许连累数据步）
            ("8", "⑧软依赖", [PY, "y.py"], ["~5g"], False, 600)]
    _blk_fix = blocking_data_steps(_fix, {"5g"})
    chk("㉟b 夹具：数据步**硬依赖**判据步 ⇒ 检出；`~5g` 软依赖 ⇒ 不算（删 `~` 过滤即红）",
        _blk_fix == {"7": ["5g"]}, _blk_fix)
    _sts = {s[0]: s for s in build_steps("main", "20260101", "2026-01-01")}
    _mblk = blocking_data_steps(list(_sts.values()),
                                {s[0] for s in _sts.values() if is_gate_step(s[2])})
    chk("㉟c 真表：`7 ← 5g` 已软化为 `~5g` ⇒ `blocking_data_steps` 为空（12-10 ① 结清；"
        "**新增任何一条硬依赖即红**）",
        _mblk == {}, _mblk)
    _allsoft = [("5", "⑤派生", [PY, "x.py"], [], True, 1800), _gp,
                ("7", "⑦指标", [MDT, "build-ind"], ["~5g"], True, 1800)]
    chk("㉟b' 反向控制：全软依赖时 `blocking_data_steps` 为空（㉟c 不是恒红）",
        blocking_data_steps(_allsoft, {"5g"}) == {}, blocking_data_steps(_allsoft, {"5g"}))
    # 🔴 2026-12-01（DEF-20261112-10 ① 重签版）：**5g 与 7 不并发 + 5g 红了 7 照跑**。
    #    判据 = ① `7` 的 deps 里 5g 带 `~`（清单仍保留、顺序在后，main/derive 两相位一致）；
    #    ② 5g rc=1 时 `unmet_deps` 放行（硬依赖会 skip）；③「不并发」的机制依据：
    #    `main/ingest/derive` 同持 `ashare` 锁键。负例：摘掉 `~`（回到 12-10 原形态）⇒ ①② 红。
    _msteps = list(_sts.values())
    _mids = [s[0] for s in _msteps]
    _d7 = {s[0]: s[3] for s in _msteps}.get("7", [])
    _dsteps = list(build_steps("derive", "20260101", "2026-01-01"))
    _dids = [s[0] for s in _dsteps]
    _dd7 = {s[0]: s[3] for s in _dsteps}.get("7", [])
    chk("㉟e 12-10①：`7` 对 `5g` 是软依赖（清单保留 5g、5g 在前；main/derive 两相位一致）",
        ("~5g" in _d7 and "5g" not in _d7 and "~5g" in _dd7 and "5g" not in _dd7
         and _mids.index("5g") < _mids.index("7")
         and _dids.index("5g") < _dids.index("7")), (_d7, _dd7))
    chk("㉟e' 12-10①：5g rc=1 ⇒ `unmet_deps` 放行 7（摘掉 `~` 立刻红：硬依赖会把 7 记 skipped）",
        unmet_deps(_d7, {"5g"}) == [] and unmet_deps(["5g"], {"5g"}) == ["5g"],
        unmet_deps(_d7, {"5g"}))
    chk("㉟e'' 12-10①：不并发有依据 —— main/ingest/derive 同持 `ashare` 锁键",
        PHASE_LOCK.get("main") == PHASE_LOCK.get("derive") == PHASE_LOCK.get("ingest") == "ashare",
        {k: PHASE_LOCK.get(k) for k in ("main", "ingest", "derive")})
    _env_pl = {**os.environ, "PYTHONIOENCODING": "utf-8",
               "ADATA_MECH_STATE": str(Path(tempfile.mkdtemp(prefix="mech_st_plan35_"))),
               "ADATA_LOG_DIR": str(Path(tempfile.mkdtemp(prefix="mech_log_plan35_"))),
               "ADATA_PY": str(ROOT / ".venv" / "Scripts" / "python.exe")}
    try:
        _pr_pl = subprocess.run([PY, __file__, "--plan", "--json"], capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                env=_env_pl, cwd=str(ROOT), timeout=300)
        _lines = [ln for ln in (_pr_pl.stdout or "").splitlines() if ln.strip()]
        _pj = json.loads(_lines[-1]) if _lines else {}
        _pd = _pj.get("data") or {}
        chk("㉟d 端到端 `--plan --json`：stdout 只有一份 envelope、rc=0、"
            "`blocking_data_steps` 与真表同口径（12-10① 结清后为空集）",
            (_pr_pl.returncode == 0 and _pj.get("schema") == 1 and _pj.get("ok") is True
             and _pd.get("blocking_data_steps") == {}
             and len(_lines) == 1),
            (f"rc={_pr_pl.returncode}", _pd.get("blocking_data_steps"), len(_lines)))
    finally:
        shutil.rmtree(_env_pl["ADATA_MECH_STATE"], ignore_errors=True)
        shutil.rmtree(_env_pl["ADATA_LOG_DIR"], ignore_errors=True)

    # ⑳r 🔴 2026-12-01（DEF-20261112-11 S1）：断点续跑决策 —— 三条能红 + 域隔离。
    #    为什么用 cryptoarchive 做夹具：b5/b5b/b6 都**没有**数据复核钩子（S1 只接了 b0），
    #    决策只由游标决定 ⇒ 用例确定、不依赖当天原始层有没有落盘。
    _croot = Path(tempfile.mkdtemp(prefix="mech_cursor40_"))
    try:
        _cp = cursor_file("cryptoarchive", _croot)
        _cp.parent.mkdir(parents=True, exist_ok=True)

        def _wcur(doc):
            _cp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        _wcur({"schema": CURSOR_SCHEMA, "phase": "cryptoarchive", "day": "2026-11-30",
               "steps": {"b5": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                         "b5b": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                         "b6": {"state": "fail", "rc": 1, "at": "t1", "elapsed_s": 1}}})
        _d1 = resume_decision("cryptoarchive", "2026-11-30", ["b5", "b5b", "b6"], root=_croot)
        chk("⑳r-1 注入 b6 失败 + 游标 b5/b5b ok ⇒ `--resume` 只跑 b6（b5/b5b 不重跑）",
            _d1["cursor"] == "ok" and sorted(_d1["skip"]) == ["b5", "b5b"]
            and _d1["run"] == ["b6"], _d1)
        _d2 = resume_decision("cryptoarchive", "2026-12-01", ["b5", "b5b", "b6"], root=_croot)
        chk("⑳r-2 游标日期不匹配 ⇒ fail-closed 全跑（不许当“已完成”）",
            _d2["cursor"] == "stale" and not _d2["skip"]
            and _d2["run"] == ["b5", "b5b", "b6"], _d2)
        _cp.write_text("{bad json", encoding="utf-8")
        _d3 = resume_decision("cryptoarchive", "2026-11-30", ["b5", "b5b", "b6"], root=_croot)
        chk("⑳r-3 游标坏 ⇒ fail-closed 全跑",
            _d3["cursor"] == "bad" and _d3["run"] == ["b5", "b5b", "b6"], _d3)
        _d4 = resume_decision("cryptobatch", "2026-11-30", ["b0", "b1"], root=_croot)
        chk("⑳r-4 域隔离：cryptobatch 没有游标 ⇒ 全跑，不被 cryptoarchive 的游标影响",
            _d4["cursor"] == "missing" and not _d4["skip"], _d4)
        # ⑳r-6 🔴 2026-12-02（DEF-20261112-11 ②）：acceptance 点名的是「注入 b6 失败后 --phase cryptobatch
        #   --resume 只执行未完成步、b0~b4 不重跑」，但 b5/b6 已于 2026-10-31 拆到 cryptoarchive（14:00）⇒
        #   把同一条语义**钉在 cryptobatch 相位本身**：注入 b1 失败，已 ok 的 b0b/b0c/b0d 必须不重跑。
        #   `b0` 走数据复核（`_resume_data_ok` 查 raw 目录）⇒ 它 skip 与否取决于真实落盘，
        #   所以断言写成「与复核结论一致」，而不是写死 skip —— 这样用例不依赖某天的 raw 是否还在。
        _cpb = cursor_file("cryptobatch", _croot)     # cryptobatch 是**另一个**游标文件（按相位分文件）
        _cpb.parent.mkdir(parents=True, exist_ok=True)

        def _wcur_b(doc):
            _cpb.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        _wcur_b({"schema": CURSOR_SCHEMA, "phase": "cryptobatch", "day": "2026-11-30",
                 "steps": {"b0": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0b": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0c": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0d": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b1": {"state": "fail", "rc": 1, "at": "t1", "elapsed_s": 1}}})
        _d6 = resume_decision("cryptobatch", "2026-11-30",
                              ["b0", "b0b", "b0c", "b0d", "b1", "b2"], root=_croot)
        _ok_b0, _why_b0 = _resume_data_ok("b0", "2026-11-30")
        _exp_skip = sorted(["b0b", "b0c", "b0d"] + (["b0"] if _ok_b0 else []))
        _exp_run = (["b1", "b2"] if _ok_b0 else ["b0", "b1", "b2"])
        chk("⑳r-6（11-12-11 ②）注入 b1 失败 + 游标 b0b/b0c/b0d ok ⇒ `--resume` 只跑 b1 及下游，"
            "b0b~b0d 不重跑；b0 按数据复核结论（真落盘才跳）",
            _d6["cursor"] == "ok" and sorted(_d6["skip"]) == _exp_skip
            and _d6["run"] == _exp_run, (_d6, _why_b0))
        # 负例（能变红）：把 b1 也记成 ok ⇒ 它会被一起跳过 ⇒ 上面的 run 断言立刻红。
        _wcur_b({"schema": CURSOR_SCHEMA, "phase": "cryptobatch", "day": "2026-11-30",
                 "steps": {"b0": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0b": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0c": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b0d": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1},
                           "b1": {"state": "ok", "rc": 0, "at": "t1", "elapsed_s": 1}}})
        _d7 = resume_decision("cryptobatch", "2026-11-30",
                              ["b0", "b0b", "b0c", "b0d", "b1", "b2"], root=_croot)
        chk("⑳r-6' 反证：b1 也记 ok ⇒ 它必须进 skip（证明上一条不是恒真）",
            "b1" in _d7["skip"] and _d7["run"] == ([ "b2"] if _ok_b0 else ["b0", "b2"]), _d7)
        _va = summarize([{"id": "b1", "rc": 1, "state": "fail", "critical": True}])
        _vb = summarize([{"id": "b1", "rc": 0, "state": "ok", "critical": True}])
        chk("⑳r-5 域 A 失败不影响域 B：两个域各自 summarize 互不污染（A=FAIL / B=PASS）",
            _va[0] == "FAIL" and _vb[0] == "PASS", (_va[0], _vb[0]))
    finally:
        shutil.rmtree(_croot, ignore_errors=True)

    # b3缝 🔴 2026-12-02（DEF-20261201-10）：b3 失败时逐日点名「raw 有分片 / fact 无单元」的整日缝。
    #   现场：11-29 孤悬 ⇒ day_source 整表拒产 ⇒ 业务层连冻两晚；b3 只说"缺 _meta 12 个"。
    _stm = Path(tempfile.mkdtemp(prefix="mech_seam17_"))
    try:
        _sr, _sf = _stm / "raw", _stm / "fact"
        (_sr / "crypto" / "2026-11-29").mkdir(parents=True)
        (_sr / "crypto" / "2026-11-29" / "AAAUSDT.klines.1h.gz").write_bytes(b"x")
        (_sr / "crypto" / "2026-12-02").mkdir(parents=True)      # 今天：未收线，不算
        (_sr / "crypto" / "2026-12-02" / "AAAUSDT.klines.1h.gz").write_bytes(b"x")
        (_sr / "crypto" / "2026-11-28").mkdir(parents=True)      # 空目录：没有分片
        (_sr / "crypto" / "2026-11-27").mkdir(parents=True)      # mtime 新鲜 ⇒ b0 还在写，不算
        (_sr / "crypto" / "2026-11-27" / "AAAUSDT.klines.1h.gz").write_bytes(b"x")
        _fm = _sf / "crypto" / "kline" / "1h" / "2026-11"
        _fm.mkdir(parents=True)
        (_fm / "2026-11-30_meta.json").write_text("{}", encoding="utf-8")
        (_sr / "crypto" / "2026-11-30").mkdir(parents=True)
        (_sr / "crypto" / "2026-11-30" / "AAAUSDT.klines.1h.gz").write_bytes(b"x")
        _oldt = time.time() - 3 * 86400
        for _d0 in ("2026-11-29", "2026-11-30", "2026-12-02"):
            for _f0 in (_sr / "crypto" / _d0).glob("*.gz"):
                os.utime(_f0, (_oldt, _oldt))
        _sd = crypto_seam_days(window=7, today="2026-12-02", raw_root=_sr, fact_root=_sf)
        chk("b3缝-① 只点名「raw 有分片 ∧ fact 无 _meta」的整日（11-29）；有 _meta 的 11-30、"
            "空目录 11-28、未收线的 12-02、**还在写的 11-27** 都不算",
            _sd == [{"day": "2026-11-29", "raw_files": 1}], _sd)
        _sb = b3_seam_block(days=_sd, window=7, state=_stm)
        chk("b3缝-② 块里逐日点名 + 可复制 `--from-raw --date 11-29` + 机器清单落盘",
            "2026-11-29" in _sb and "--from-raw --date 2026-11-29" in _sb
            and (_stm / SEAM_JSON_NAME).is_file(), _sb)
        _sjson = json.loads((_stm / SEAM_JSON_NAME).read_text(encoding="utf-8"))
        chk("b3缝-③ 机器清单含 3 条补链命令（from-raw / emit-day-source / load-day）",
            _sjson["days"][0]["day"] == "2026-11-29"
            and len(_sjson["days"][0]["commands"]) == 3, _sjson)
        _fake_out = ("有 12 个单元缺 _meta（['funding/-/2026-11-29', 'kline/1h/2026-11-29']）"
                     "⇒ 拒绝产出 day_source")
        _aug = append_b3_seam_block(_fake_out, block=_sb)
        _aug_tail = step_tail(_aug)
        chk("b3缝-④ 追加后：原「缺 _meta」错误行与点名行**同时在 tail 里**（台账可照抄）",
            any("缺 _meta" in x for x in _aug_tail)
            and any("2026-11-29" in x and "--from-raw" in x for x in _aug_tail), _aug_tail)
        chk("b3缝-⑤ 追加块不改判定：step_domains 三族仍空、classify_pending=False",
            step_domains(_aug) == {"failed": [], "unfinished": [], "archive_pending": []}
            and classify_pending(_aug, 1) is False, step_domains(_aug))
        chk("b3缝-⑥ 没有整日缝时明说「未发现」+ 指向单元级核查（不编造日子）",
            "未发现" in b3_seam_block(days=[], window=7, state=_stm), "")
        _bad = b3_seam_block(raw_root=_stm / "不存在", fact_root=_sf, state=_stm)
        chk("b3缝-⑦ 根目录读不到 ⇒ 明说扫描失败（不许把“判不了”写成“没有缝”）",
            "扫描失败" in _bad, _bad)
        _dup = append_b3_seam_block(_aug, block=_sb)
        chk("b3缝-⑧ 幂等：同一块追加两次不重复", _dup.count("[日中缝]") == 1, _dup.count("[日中缝]"))
        chk("b3缝-⑨ rc=1 且含「缺 _meta」⇒ 接线函数真的追加（block 注入）",
            "日中缝" in maybe_append_b3_seam(_fake_out, 1, block=_sb), "")
        chk("b3缝-⑩ rc=0 ⇒ 即使输出里有「缺 _meta」也不追加（PASS 方向不受影响）",
            maybe_append_b3_seam(_fake_out, 0, block=_sb) == _fake_out, "")
        chk("b3缝-⑪ rc≠0 但输出不含「缺 _meta」⇒ 不动（别的失败形态不许被点名块污染）",
            maybe_append_b3_seam("别的真失败 ✗", 1, block=_sb) == "别的真失败 ✗", "")
        chk("b3缝-⑫ 接线：run_step 真的调用 maybe_append_b3_seam（判据写在函数里不算接线）",
            "maybe_append_b3_seam(" in inspect.getsource(run_step), "")
        _f29 = _sr / "crypto" / "2026-11-29" / "AAAUSDT.klines.1h.gz"
        os.utime(_f29, None)                                     # 变成"45 分钟内还在写"
        _sd2 = crypto_seam_days(window=7, today="2026-12-02", raw_root=_sr, fact_root=_sf)
        chk("b3缝-⑬ 同一目录 mtime 变新鲜（45 分钟内）⇒ 立刻不算缝"
            "（防把当轮 b0 还没写完的日当成缝、给出错误补链命令）",
            _sd2 == [], _sd2)
    finally:
        shutil.rmtree(_stm, ignore_errors=True)

    # ㊱ `--catchup-since`（DEF-20261220-01）：缺日算法 / 顺序 / ISO 日期 / 负例
    _cc_since = datetime(2026, 12, 16).date()
    _cc_cal = {"2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-21"}
    _cc_rows = [
        {"domain": "biz", "measured": "2026-12-15", "expected": "2026-12-18", "verdict": "FAIL"},
        {"domain": "crypto", "measured": "2026-12-14", "expected": "2026-12-19", "verdict": "FAIL"},
        {"domain": "fut", "measured": "2026-12-18", "expected": "2026-12-18", "verdict": "PASS"},
        {"domain": "rep", "measured": "2026-12-19", "expected": "2026-12-19", "verdict": "PASS"},
        {"domain": "idx", "measured": "2026-12-18", "expected": "2026-12-18", "verdict": "PASS"},
        {"domain": "etf", "measured": "2026-12-18", "expected": "2026-12-18", "verdict": "PASS"},
        {"domain": "ann", "measured": "2026-12-18", "expected": "2026-12-18", "verdict": "PASS"},
        {"domain": "fin", "measured": "2026-09-30", "expected": "20260930", "verdict": "PASS"},
    ]
    _cc = catchup_plan(_cc_since, _cc_rows, _cc_cal)
    _cc_ids = [s["id"] for s in _cc]
    _cc_by_id = {s["id"]: s for s in _cc}
    chk("㊱a --catchup-since：biz 缺日 12-16..12-18（交易日过滤），a1m 的 --date 是逗号列表",
        "a1m" in _cc_by_id and "20261216,20261217,20261218" in _cc_by_id["a1m"]["argv"],
        _cc_ids)
    chk("㊱b 计划顺序：a1m 在 c_raw 之前（源窗口从紧到松）",
        "a1m" in _cc_by_id and "c_raw" in _cc_by_id
        and _cc_ids.index("a1m") < _cc_ids.index("c_raw"), _cc_ids)
    chk("㊱c 加密事实层 --date 用 ISO（date.fromisoformat 才认）",
        "c_fact20261216" in _cc_by_id and "2026-12-16" in _cc_by_id["c_fact20261216"]["argv"],
        _cc_by_id.get("c_fact20261216"))
    _cc_late = catchup_plan(datetime(2026, 12, 19).date(), _cc_rows, _cc_cal)
    _cc_late_ids = [s["id"] for s in _cc_late]
    _cc_late_craw = next((s for s in _cc_late if s["id"] == "c_raw"), None)
    chk("㊱d 负例：since 推到 12-19 ⇒ biz 不出 a1m，crypto 只补 12-19",
        "a1m" not in _cc_late_ids and _cc_late_craw is not None
        and "2026-12-19" in _cc_late_craw["argv"] and "2026-12-16" not in _cc_late_craw["argv"],
        (_cc_late_ids, _cc_late_craw))
    _cc_rows_ok = [dict(r, measured=r["expected"]) for r in _cc_rows]
    chk("㊱e 正例：九域都到 expected ⇒ 计划为空（无缺日不补）",
        catchup_plan(_cc_since, _cc_rows_ok, _cc_cal) == [], "")
    chk("㊱f parse_catchup_since：两种写法都收，非法值 ⇒ None（bad_args）",
        parse_catchup_since("20261216") == _cc_since
        and parse_catchup_since("2026-12-16") == _cc_since
        and parse_catchup_since("2026-13-40") is None and parse_catchup_since("") is None, "")

    print("  ==> 自检 " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def show_pause_status(as_json: bool = False, now: datetime | None = None) -> int:
    """`--pause-status`：各 phase 暂停开关的**人机双视图**（体检 ⑨ 的机器接口就是它）。

    ⚠️ 为什么体检不直接读文件：判定口径（过期/fail-closed/剩几天）必须**只有一处实现**，
    否则体检与编排器必然漂移（一边说停、一边照跑，或反之）。
    """
    from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
    rows = scan_phase_pauses(now=now)
    phases = list(PHASES)
    known = {r["phase"] for r in rows}
    # 没写文件的 phase 也列出来（`absent` = 未暂停）—— "这个 phase 现在能不能跑"要能一眼查到
    for ph in phases:
        if ph not in known:
            rows.append(read_phase_pause(ph, now=now))
    rows.sort(key=lambda r: (not r["paused"], r["phase"]))
    paused = [r for r in rows if r["paused"]]
    if as_json:
        # 旧形态**没有 `ok` 键**（`{schema, command, n_paused, phases}`）⇒ `ok=True` 是新增键
        # （additive，已记 DEF-20261110-37；键序随正本变为 schema/ok/command/…）。
        _emit_env("日更机械 --pause-status", True,
                  extra={"n_paused": len(paused),
                         "phases": [{k: r.get(k) for k in
                                     ("phase", "paused", "kind", "reason", "approved_by",
                                      "until", "days_left", "hours_left", "expiring_soon",
                                      "problems", "expected_red", "ticket", "note", "path")}
                                    for r in rows]})
        return 0
    print("=" * 88)
    print(f"日更机械 phase 暂停开关（{STATE}）—— 暂停中 {len(paused)} / 共 {len(rows)} 个 phase")
    print("=" * 88)
    if not paused:
        print("  （当前没有 phase 被暂停：所有 phase 都按正常计划执行）")
    for r in rows:
        if r["paused"]:
            for ln in pause_banner(r):
                print("  " + ln)
            print()
    expired = [r for r in rows if r["kind"] == "expired"]
    if expired:
        print("  ⏰ 已过期但仍留着的暂停文件（**已自动失效 = 未暂停**，建议删除）：")
        for r in expired:
            print(f"     - {r['phase']}：until {r['until']}（{r['path']}）")
    print("  用法：暂停某 phase = 写 `_state\\日更\\暂停_<phase>.json`"
          "（必填 reason / approved_by / until，见本文件「phase 暂停硬闸」段注释）；"
          "恢复 = 删掉该文件。")
    print("=" * 88)
    return 0


def memory_skip_marker(stats: dict, limit: float) -> str:
    """内存守卫拒绝时的**机器标记**（P2 生产者侧契约，2026-11-19；引擎 `dev-writeback` 侧消费）。

    格式（**一个字都别改**，引擎按行首正则抓）：
        `ADATA_SKIP code=memory_guard mem=94.8 limit=85 avail_gb=1.6`

    - 纯 ASCII、**独占一行**、无颜色码、无前导空格；键序固定 `code → mem → limit → avail_gb`；
    - `mem` / `avail_gb` 保留 1 位小数，`limit` 整数；值不带引号、不带单位；
    - 三个数**必须**取 `内存守卫.check_or_die(stats=…)` 已算好的那份采样（传 dict 出参），
      不许在这里另调 `mem()` —— 两次采样会漂，两套口径必分裂。
    - `code` 是**封闭枚举**，当前只有 `memory_guard`；加新值必须同时改引擎枚举，
      否则引擎按 `unknown:<原文前80字>` 记 failed（fail-closed）。
    """
    return (f"ADATA_SKIP code=memory_guard mem={float(stats.get('used_pct', 0.0)):.1f}"
            f" limit={int(round(float(stats.get('limit', limit))))}"
            f" avail_gb={float(stats.get('avail_gb', 0.0)):.1f}")


def memory_gate(check=None) -> tuple[int, dict]:
    """内存红线前置自检（老板 2026-10-14 定的顶层约束：任何操作不得让内存 >85%）。

    返回 `(rc, stats)`：`rc=0` 通过；`rc=75` = 拒绝（EX_TEMPFAIL「临时状态」，不是业务失败）。

    2026-11-19（P2 生产者侧契约）：拒绝时打**机器标记** `ADATA_SKIP code=memory_guard …`
    （独占一行、纯 ASCII、键序固定），供 `apps\\dsh_data_daily` 引擎判 `skipped_memory` 并续补；
    引擎**不依赖** rc=75（老引擎按 rc≠0 + 标记缺失回落 failed），标记是主口径。
    `check` 入参只给自检注入**假守卫**（默认真 `内存守卫.check_or_die`），生产调用别传。
    """
    from 内存守卫 import LIMIT_PCT, check_or_die
    fn = check or check_or_die
    # `ADATA_MEM_LIMIT`：**只给自检用**的收紧钩子（测试里设，别当生产开关）。
    # 🔴 只许**收紧**：`min(LIMIT_PCT, 环境值)`；设 200 也还是 85 ⇒ 不可能靠它绕红线。
    lim = LIMIT_PCT
    _raw = os.environ.get("ADATA_MEM_LIMIT", "").strip()
    if _raw:
        try:
            lim = min(LIMIT_PCT, float(_raw))
        except ValueError:
            pass
    stats: dict = {}
    ok, _ = fn(limit=lim, quiet=False, stats=stats)
    if ok:
        return 0, stats
    print(f"  ✗ 内存已超红线 {lim:.0f}% ⇒ **不启动日更**（不是数据问题，是机器状态问题）")
    print("  处置：① 等占用降下来再跑 ② 查是谁在吃内存（长任务/子代理/无界扫描）"
          "③ 确认要硬跑：加 --ignore-memory（留痕，别当默认）")
    print(memory_skip_marker(stats, lim))
    return 75, stats


# ══════════════════════════════════════════════════════════════════════════════
# `--catchup-since` 长停机补数入口（DEF-20261220-01；2026-12-20 老板拍板「建一等入口」）
#
# 场景：调度引擎停摆 N 天（12-16~12-20 实测 5 天），重启后「漏跑超补跑窗口 ⇒ 不补」，
# 只能手工逐条补（2026-12-20 09:20 起手工跑 10 余条命令、1m 窗口差一天就永久丢）。
# 本入口 = 一条命令出「按 数据水位 实测缺日」的补数计划（按源窗口从紧到松排序）并可执行：
#     %PY% scripts\v2\日更机械.py --catchup-since 20261216 --dry-run
#     %PY% scripts\v2\日更机械.py --catchup-since 20261216
# 口径：
#   · 缺日 = 数据水位 九域各自 (measured, expected] 与 >= since 的交集（A 股族过滤交易日，
#     crypto/rep 用日历日）—— **不猜**，直接读 数据水位.py 的 --json 输出同口径；
#   · 步骤 argv 与日更链同款（同一批脚本），顺序：A 股 1m（腾讯 800 根 ≈3.3 交易日，窗口最紧）
#     → 复权/入库/派生/指标 → 指数/ETF/东财 → 公告 → 期货 → 研报 → 加密 raw/事实/重建 → 财务；
#   · 每步持 `global` 写锁（别的写方在跑就排队等，缺省最多 2400s），持锁期间心跳照常；
#   · 结果写 `_state\日更\补数_<stamp>.json`（**不带 `机械_` 前缀**：别被 `--status`/体检当日常轮）。
# ══════════════════════════════════════════════════════════════════════════════

CATCHUP_FREQS = "1m,5m,15m,30m,1h,4h,8h,1d"


def parse_catchup_since(text):
    """`--catchup-since` 的值 → date；接受 `YYYYMMDD` / `YYYY-MM-DD`，非法 ⇒ None（bad_args）。"""
    s = str(text or "").strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _row_date(x):
    """数据水位 的日期字段（`YYYYMMDD` 或 `YYYY-MM-DD`）→ date；解析不了 ⇒ None。"""
    s = str(x or "").strip().replace("-", "")
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def catchup_water_rows():
    """跑 `数据水位.py --json` 取九域 measured/expected（只读；~25s）。失败 ⇒ (None, why)。"""
    cmd = [PY, str(ROOT / "scripts" / "v2" / "质检" / "数据水位.py"), "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except Exception as e:                                             # noqa: BLE001
        return None, f"数据水位 起不来：{e}"
    out = (r.stdout or "").strip()
    try:
        doc = json.loads(out)
        rows = (doc.get("data") or {}).get("domains")
        if not isinstance(rows, list) or not rows:
            return None, "数据水位 输出缺 data.domains"
        return rows, ""
    except Exception as e:                                             # noqa: BLE001
        return None, f"数据水位 输出不是合法 JSON：{e}；tail={out[-200:]!r}"


def catchup_plan(since_d, rows, open_days):
    """数据水位实测 → 补数步骤表（纯函数；自检直接喂夹具）。

    open_days = ISO 字符串（`YYYY-MM-DD`）集合（交易日历），A 股族只在这些日上补。
    每步 = dict(id, name, argv, timeout)。
    """
    by = {str(r.get("domain")): r for r in rows}

    def missing(domain, *, calendar=False):
        row = by.get(domain) or {}
        m = _row_date(row.get("measured"))
        e = _row_date(row.get("expected"))
        if m is None or e is None:
            return []
        out = []
        d = max(m + timedelta(days=1), since_d)
        while d <= e:
            if calendar or d.isoformat() in open_days:
                out.append(d.strftime("%Y%m%d"))
            d += timedelta(days=1)
        return out

    def iso(day):
        return f"{day[:4]}-{day[4:6]}-{day[6:]}"

    P = lambda *a: [PY, str(ROOT / "scripts" / "v2" / Path(*a))]           # noqa: E731
    plan = []

    biz = missing("biz")
    if biz:
        days = ",".join(biz)
        first, last = biz[0], biz[-1]
        plan += [
            {"id": "a1m", "name": f"①分钟腾讯日更（{days}）",
             "argv": P("落地", "分钟腾讯日更.py") + ["--date", days], "timeout": 3600},
            {"id": "a3xdxr", "name": "③复权因子",
             "argv": P("落地", "复权因子xdxr.py"), "timeout": 1800},
            {"id": "a4biz", "name": "④复权入库 build-biz --auto",
             "argv": [MDT, "build-biz", "--auto"], "timeout": 1800},
        ]
        for d in biz:
            plan.append({"id": f"a5f{d}", "name": f"⑤派生频率落地 {d}",
                         "argv": P("落地", "派生频率落地.py") + ["--date", d], "timeout": 1800})
        plan += [
            {"id": "a7indd", "name": f"⑦指标 day（{first}..{last}）",
             "argv": [MDT, "build-ind", "--freq", "day", "--start", first, "--end", last],
             "timeout": 1800},
            {"id": "a7ind30", "name": f"⑦指标 30min（{first}..{last}）",
             "argv": [MDT, "build-ind", "--freq", "30min", "--start", first, "--end", last],
             "timeout": 1800},
            {"id": "a6em", "name": f"⑥d 东财数据中心六族（{first}..{last}）",
             "argv": P("落地", "东财落地.py") + ["--start", first, "--end", last], "timeout": 1200},
        ]

    idx = missing("idx")
    if idx:
        plan.append({"id": "a6idx", "name": f"⑥指数日线腾讯（{','.join(idx)}）",
                     "argv": P("落地", "指数日线腾讯.py") + ["--日期", ",".join(idx)],
                     "timeout": 900})

    etf = missing("etf")
    if etf:
        plan.append({"id": "a6etf", "name": "⑥c ETF 日线",
                     "argv": P("落地", "ETF日更.py"), "timeout": 1200})

    ann = missing("ann")
    if ann:
        plan.append({"id": "a8ann", "name": f"⑧公告日更（{ann[0]}..{ann[-1]}）",
                     "argv": P("落地", "公告日更.py") + ["--起", ann[0], "--止", ann[-1],
                                                  "--md-limit", "1200"], "timeout": 2400})
        plan.append({"id": "a8ann_ev", "name": "⑧公告事件派生",
                     "argv": P("落地", "公告事件派生.py"), "timeout": 900})

    fut = missing("fut")
    if fut:
        plan.append({"id": "fut", "name": f"期货日更（{iso(fut[0])}..{iso(fut[-1])}）",
                     "argv": P("落地", "期货日更.py") + ["--since", iso(fut[0]), "--until", iso(fut[-1])],
                     "timeout": 3600})

    rep = missing("rep", calendar=True)
    if rep:
        plan.append({"id": "rep", "name": f"研报日更（{iso(rep[0])}..{iso(rep[-1])}）",
                     "argv": P("落地", "研报日更.py") + ["--start", iso(rep[0]), "--end", iso(rep[-1])],
                     "timeout": 2400})

    crypto = missing("crypto", calendar=True)
    if crypto:
        c0, c1 = iso(crypto[0]), iso(crypto[-1])
        plan.append({"id": "c_raw", "name": f"加密 raw-only（{c0}..{c1}，8 档）",
                     "argv": P("落地", "加密日更.py") + [
                         "--raw-only", "--symbols", "all", "--freqs", CATCHUP_FREQS,
                         "--start", c0, "--end", c1, "--budget", "7320"], "timeout": 8220})
        for d in crypto:
            plan.append({"id": f"c_fact{d}", "name": f"加密事实层（--from-raw --date {iso(d)}）",
                         "argv": P("落地", "加密事实层.py") + ["--from-raw", "--date", iso(d)],
                         "timeout": 1800})
        plan.append({"id": "c_plan", "name": "加密期望清单（--plan --refresh-inventory）",
                     "argv": P("落地", "加密事实层.py") + ["--plan", "--refresh-inventory"],
                     "timeout": 900})
        plan.append({"id": "c_daysrc", "name": "加密 day_source 台账（--emit-day-source）",
                     "argv": P("落地", "加密事实层.py") + ["--emit-day-source"], "timeout": 600})
        for d in crypto:
            plan.append({"id": f"c_load{d}", "name": f"加密入库（--load-day {iso(d)}）",
                         "argv": P("落地", "加密重建.py") + ["--load-day", iso(d)],
                         "timeout": 900})

    fin_row = by.get("fin") or {}
    if str(fin_row.get("verdict")) == "FAIL":
        plan.append({"id": "fin", "name": "⑧财务免费源日更",
                     "argv": P("落地", "财务免费源日更.py"), "timeout": 2400})
        plan.append({"id": "fin_ind", "name": "⑧财务指标工厂",
                     "argv": P("落地", "财务指标工厂.py"), "timeout": 1800})

    return plan


def run_catchup_since(since_text, *, dry_run=False, as_json=False, priority=50,
                      only=None, skip=None):
    """`--catchup-since` 的**一等入口**实现：出计划（--dry-run）或持锁顺序执行。

    rc：0 = 全部步 rc=0（或无缺日）；1 = 有步失败；2 = bad_args；3 = 拿不到写锁（未执行）。
    """
    from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
    since_d = parse_catchup_since(since_text)
    if since_d is None:
        print(f"bad_args：--catchup-since {since_text!r} 不是 YYYYMMDD / YYYY-MM-DD", file=sys.stderr)
        return 2
    now = datetime.now()
    if since_d > now.date():
        print(f"bad_args：--catchup-since {since_d} 在未来（今天 {now.date()}）", file=sys.stderr)
        return 2
    rows, err = catchup_water_rows()
    if rows is None:
        print(f"✗ 取 数据水位 失败：{err}", file=sys.stderr)
        return 1
    try:
        sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        import 交易日历 as _calmod  # noqa: PLC0415
        _cal = _calmod.load_calendar_or_exit(cmd="日更机械 --catchup-since")
        open_days = {f"{s[:4]}-{s[4:6]}-{s[6:8]}" for s in _calmod.open_days(_cal)}
    except SystemExit as e:
        return int(e.code or 1)
    plan = catchup_plan(since_d, rows, open_days)
    _only = {x for x in (only or "").split(",") if x}
    _skip = {x for x in (skip or "").split(",") if x}
    if _only:
        plan = [s for s in plan if s["id"] in _only or any(s["id"].startswith(o) for o in _only)]
    if _skip:
        plan = [s for s in plan if s["id"] not in _skip]

    print("=" * 88)
    print(f"日更机械 --catchup-since {since_d}  {now:%Y-%m-%d %H:%M:%S}  共 {len(plan)} 步")
    print("  数据水位（同口径实测）：")
    for r in rows:
        print(f"    {str(r.get('domain')):<8} measured={str(r.get('measured')):<12}"
              f" expected={str(r.get('expected')):<12} {r.get('verdict')}")
    for i, st in enumerate(plan, 1):
        print(f"  [{i:>2}] {st['id']:<16} {st['name']}  (timeout {st['timeout']}s)")
        print(f"       {subprocess.list2cmdline(st['argv'])}")

    if dry_run:
        print("\n（--dry-run：只看计划，未执行任何步）")
        if as_json:
            _emit_env("日更机械 --catchup-since", True,
                      data={"since": str(since_d), "dry_run": True, "steps": plan})
        return 0

    if not plan:
        print("✅ 无缺日：数据水位 九域都在 expected 上（since 起没有缺日）⇒ 无需补数")
        if as_json:
            _emit_env("日更机械 --catchup-since", True,
                      data={"since": str(since_d), "steps": [], "verdict": "NO_GAP"})
        return 0

    _mrc, _ = memory_gate()
    if _mrc:
        return _mrc

    set_lock_key("global")
    res = acquire_queued(name="catchup-since", phase="catchup", priority=priority,
                         max_wait=phase_wait_budget("catchup", None),
                         yield_max=DEFAULT_YIELD_S, poll=POLL_S,
                         check_external=lambda k="global": other_writer_running() + lockfile_holders(k))
    if not res["ok"]:
        print(f"✗ 拿不到写锁（{res.get('why')}）⇒ 未执行任何步，rc=3", file=sys.stderr)
        return 3
    print(f"  ✓ 拿到写锁（priority={priority}，等待 {res.get('waited')}s）", flush=True)
    hb = LockHeartbeat(token=res.get("token")).start()
    env = build_step_env("global")
    started = datetime.now()
    t_all = time.time()
    results = []
    try:
        for i, st in enumerate(plan, 1):
            t0 = time.time()
            print(f"\n▶ [{i}/{len(plan)}] {st['id']} {st['name']}", flush=True)
            print("   " + subprocess.list2cmdline(st["argv"]), flush=True)
            try:
                rc = subprocess.run(st["argv"], cwd=str(ROOT), env=env).returncode
            except Exception as e:                                     # noqa: BLE001
                rc = 125
                print(f"  启动失败：{type(e).__name__}: {e}", file=sys.stderr)
            el = round(time.time() - t0, 1)
            results.append({**st, "rc": rc, "elapsed_s": el})
            print(f"  ⇒ {st['id']} rc={rc}  {el}s", flush=True)
    finally:
        hb.stop()
        release_lock(res.get("token"))

    elapsed = round(time.time() - t_all, 1)
    failed = [r["id"] for r in results if r.get("rc") != 0]
    verdict = "PASS" if not failed else "FAIL"
    stamp = started.strftime("%Y%m%d-%H%M%S")
    lp = STATE / f"补数_{stamp}.json"
    try:
        _atomic_write_json(lp, {
            "schema": 1, "since": str(since_d),
            "started": started.isoformat(timespec="seconds"),
            "elapsed_s": elapsed, "verdict": verdict, "failed": failed, "steps": results})
    except Exception as e:                                             # noqa: BLE001
        print(f"⚠️ 补数台账写入失败：{e}")
    print("=" * 88)
    print(f"补数结论 {verdict}：{len(results) - len(failed)}/{len(results)} 步 rc=0"
          + (f"；失败 {failed}" if failed else "") + f"；耗时 {elapsed}s；台账：{lp}")
    if as_json:
        _emit_env("日更机械 --catchup-since", not failed,
                  data={"since": str(since_d), "verdict": verdict, "failed": failed,
                        "steps": results, "ledger": str(lp)})
    return 0 if not failed else 1


def main() -> int:
    _force_utf8()          # 🔴 必须最先：否则 GBK 控制台/管道下打印 ⏳ 会崩（见 _force_utf8 的事故注）
    from _cli import emit_envelope as _emit_env   # noqa: PLC0415（D3：envelope 只许一份实现）
    if _进程树 is not None:            # 父死则全灭（2026-11-19 孤儿事故）：正常退出由 atexit 摘旗标
        _进程树.self_guard("日更机械")
    ap = argparse.ArgumentParser(description="日更机械编排（确定性步骤；挂 Windows 计划任务）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划")
    ap.add_argument("--self-test", action="store_true", help="编排器自身负例自检")
    ap.add_argument("--plan", action="store_true", help="打印编排总表实况（Windows + DSH 任务）")
    ap.add_argument("--phase", choices=PHASES, default="main",
                    help="编排阶段（10 个：" + "/".join(PHASES) + "；缺省 main）。"
                         "⚠️ `cryptonight` 等 `manual` 相位**没有 cron 载体**（手动补跑/兜底），"
                         "查实况用 `--phase-carriers`")
    ap.add_argument("--phase-carriers", action="store_true",
                    help="**相位 → 载体**视图：每相位的声明（cron/manual）与 `tasks.json` 实况对账"
                         "（声明 manual 却被排了 cron ⇒ 红；声明 cron 却没任务 ⇒ 红；"
                         "未登记的相位 ⇒ 红）。只读，不跑步骤；与 `--json` 合用出机器视图")
    ap.add_argument("--only", help="只跑这些步（逗号分隔 id）")
    ap.add_argument("--skip", help="跳过这些步（逗号分隔 id）")
    # 🔴 2026-12-01（DEF-20261112-11 S1）：断点续跑。**缺省关 = 执行路径与旧版逐字相同**。
    ap.add_argument("--resume", action="store_true",
                    help="断点续跑：只跑「未完成 / 上次失败 / 数据复核不过」的步"
                         "（游标 `_state\\日更\\游标\\<phase>.json`；坏/日期不匹配 ⇒ 全跑）")
    ap.add_argument("--force-restart", action="store_true",
                    help="忽略游标全跑（与 --resume 互斥，用来一键放弃断点）")
    ap.add_argument("--cursor-dir", default=None,
                    help="游标目录（缺省 `_state\\日更\\游标`；演练/测试必须用它，别碰生产游标）")
    ap.add_argument("--status", type=int, metavar="N", help="打印最近 N 次执行台账后退出")
    ap.add_argument("--pause-status", action="store_true",
                    help="打印各 phase 的**暂停开关**状态后退出（`_state\\日更\\暂停_<phase>.json`；"
                         "与 `--json` 合用出机器视图）。暂停 = 该 phase 立刻 SKIP(paused) + rc=0")
    ap.add_argument("--domain-carriers", action="store_true",
                    help="**原始层域 → 载体**视图：`原始层.DOMAINS` 里每个域必须在某个 phase 或"
                         "`原始层规则.BACKFILL` 里找到载体（否则判红；缺口必须恰好等于已登记待办）。"
                         "只读源码、不跑步骤；与 `--json` 合用出机器视图")
    ap.add_argument("--pools-coverage-assert", action="store_true",
                    help="**月度池覆盖推进断言**（`--phase pools` 的 p2c 步就是它）：月度池覆盖末端"
                         "必须 ≥ 当月末，否则 rc=1 并点名依赖（规则 SQL 要等下月数据）。"
                         "只读池库、不取锁、不跑任何日更步骤；与 `--json` 合用出机器视图")
    ap.add_argument("--wait-writers", type=int, default=None, metavar="S",
                    help="**等待预算**：被同/低优先级写方挡住时最多等多久（缺省**按相位分级**："
                         "主链 main/ingest/derive/pools = 14940s，crypto = 240s，其余 2400s；"
                         "见 `phase_wait_budget()`）。给值 = **显式覆盖**，一律尊重（0 = 不等待直接退出）。"
                         "⚠️ 2026-10-14：原缺省 900s 短于单轮加密日更 ⇒ 每小时链空转，改 2400s；"
                         "⚠️ 2026-11-05（DEF-20261103-18）：2400s 全局一刀切把 17:00 主链饿死"
                         "（排队 2415.1s 后 SKIP(busy)、steps=[]）⇒ 改成按相位分级。")
    ap.add_argument("--alarms", action="store_true",
                    help="打印**放弃轮告警**（饿死 / 让路失败）后退出：`_state\\日更\\告警.jsonl`"
                         "（`--alarms-days` 限窗口；与 `--json` 合用出机器视图）。"
                         "复盘要回答「这周有没有主链被饿死」就查它")
    ap.add_argument("--alarms-days", type=int, default=7, metavar="N",
                    help="配合 `--alarms`：只看最近 N 天（缺省 7）")
    ap.add_argument("--priority", type=int, default=0, metavar="N",
                    help="本写方的**优先级**（整数，越大越优先；缺省 0 = 机械层最低）。"
                         "高优先级可**超车等待中**的低优先级；同优先级 FIFO。"
                         "用法：03:00 起的复盘会话用它声明高优先级（如 100），机械 phase 会让路。")
    ap.add_argument("--yield-max", type=int, default=DEFAULT_YIELD_S, metavar="S",
                    help=f"**让路预算**：被更高优先级写方挡住时最多让多久（缺省 {DEFAULT_YIELD_S}s；"
                         "0 = 立即放弃）。用尽 ⇒ 记 `YIELD_FAILED(让路失败，稍后再试)` + rc=3"
                         "（**不是 rc=0，也不永久挂** —— 补拉任务不许因为复盘跑 4 小时饿死）")
    ap.add_argument("--lock-key", choices=("global",) + LOCK_KEYS, default=None, metavar="K",
                    help="写锁**域键**（A 案，2026-10-15）：缺省按 PHASE_LOCK 映射"
                         "（main/ingest/derive/pools→ashare、crypto→crypto、futures→fut、research→rep、"
                         "rawbackfill→global）；"
                         "认不出的 phase 与临时会话（--with-lock）⇒ global（保守：挡全部域、也被全部域挡）")
    ap.add_argument("--lock-name", default=None, metavar="S",
                    help="写锁对外显示的名字（缺省 = phase 名）——`--with-lock` 用来说明是「谁」在持锁")
    ap.add_argument("--poll", type=float, default=POLL_S, metavar="S",
                    help=f"排队/让路时的轮询间隔（缺省 {POLL_S:.0f}s，沿用旧值）——"
                         "调小只影响响应速度，不改任何判据")
    ap.add_argument("--lock-probe", default=None, metavar="NAME",
                    help="**写锁诊断/自检**：以 NAME 身份排队取锁，拿到后持 `--hold` 秒再放；"
                         "rc=0 拿到 / 3 让路或等待超限（不跑任何日更步骤）")
    ap.add_argument("--hold", type=float, default=0.0, metavar="S", help="配合 `--lock-probe`：拿到锁后持多久")
    ap.add_argument("--with-lock", action="store_true",
                    help="以本进程的优先级持锁跑一条命令：`--with-lock [--priority N] -- <命令…>`。"
                         "给**非本编排器的写方**（复盘/质检会话）用 —— 它声明高优先级，机械 phase 让路")
    ap.add_argument("cmd", nargs=argparse.REMAINDER,
                    help="（配合 --with-lock）要跑的完整命令行，写在 `--` 之后")
    ap.add_argument("--no-writer-guard", action="store_true",
                    help="关掉并发守卫（**只在确认无并发风险时用**；默认必须开）")
    ap.add_argument("--skip-proc-guard", action="store_true",
                    help="（**只用于隔离 state 的自检/夹具**）关掉 `other_writer_running()` 的"
                         "**进程表启发式**，**文件锁照拿**。未设 `ADATA_MECH_STATE`（= 产线 state）"
                         "时使用 ⇒ bad_args rc=2、不取锁、不写台账（fail-closed）。"
                         "来源：DEF-20261113-03（㉖d 端到端夹具曾被产线写方的全局进程表拖过 300s）")
    ap.add_argument("--force", action="store_true",
                    help="忽略月度守卫（`--phase pools` 在非月初交易日也跑）")
    ap.add_argument("--ignore-memory", action="store_true",
                    # ⚠️ `%%`：argparse 会对 help 串做 `%` 格式化 ⇒ 写成 `85% 红线` 会让
                    # `--help` 直接抛 `ValueError: unsupported format character`（2026-10-15 实测，
                    # 这条潜伏至今 —— 因为从来没人跑过本脚本的 `--help`；现已纳入体检 ⑧ 判据）。
                    help="忽略内存红线前置自检（**只在确认机器状态可控时用**；默认必须过 85%% 红线）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--catchup-since", default=None, metavar="YYYYMMDD",
                    help="长停机补数一等入口（DEF-20261220-01）：按 数据水位 实测缺日，出"
                         "「按源窗口从紧到松」的补数计划并持锁顺序执行；配 --dry-run 只看计划")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    # 🔴 2026-11-30（DEF-20261113-03 / ㉖h）：`--skip-proc-guard` 只许在**隔离 state** 下用。
    #    产线（未设 ADATA_MECH_STATE）传入 ⇒ fail-closed rc=2，**在取锁/写台账之前**返回。
    #    理由：它是自检夹具的逃生门，不是给产线绕过并发守门的开关。
    if a.skip_proc_guard and not os.environ.get("ADATA_MECH_STATE"):
        print("✗ --skip-proc-guard 只在隔离 state 下允许（须设 ADATA_MECH_STATE；"
              "产线并发守卫不许绕过）⇒ 不取锁、不写台账，rc=2 bad_args", file=sys.stderr)
        return 2

    if a.self_test:
        return _selftest()

    if a.catchup_since is not None:
        return run_catchup_since(a.catchup_since, dry_run=a.dry_run, as_json=a.json,
                                 priority=(a.priority if a.priority else 50),
                                 only=a.only, skip=a.skip)

    if a.plan:
        return show_plan(as_json=a.json)

    if a.pause_status:
        return show_pause_status(as_json=a.json)

    if a.phase_carriers:
        # 纯只读入口（同 --domain-carriers）：只读 tasks.json，不取锁、不跑步骤。
        return show_phase_carriers(as_json=a.json)

    if a.alarms:
        # 纯只读入口：不取锁、不跑步骤（复盘/门禁随时可读，与任何写方都能并发）。
        return show_alarms(as_json=a.json, days=a.alarms_days)

    if a.pools_coverage_assert:
        # 纯判据模式：**不取写锁、不跑步骤**（只读池库 ⇒ 与任何写方都能并发）。
        return assert_pools_coverage(as_json=a.json)

    if a.domain_carriers:
        # 纯判据模式：只读源码表（`原始层.DOMAINS` / 各 phase argv / BACKFILL），不取锁、不跑步骤。
        return show_domain_carriers(as_json=a.json)

    if a.lock_probe:
        return _lock_probe(a)

    if a.with_lock:
        return _with_lock(a)

    if a.status:
        files = _ledger_files_recent(a.status)     # 按 started 排序（2026-10-23 修：原按文件名）
        if not files:
            print("（暂无执行台账：%s）" % STATE)
            return 0
        print("%-22s %-10s %6s %8s  %s" % ("开始", "结论", "步数", "耗时", "失败步"))
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            # ⚠️ 失败步**从 steps 现算**，不信台账里的 `failed` 字段 ——
            #    2026-10-14 前写下的台账把"非关键 rc≠0"记成 warn 且 `failed` 为空，
            #    直接读字段会把那次失败显示成"无"（历史台账同样按新口径重判）。
            # 🔴 2026-10-15：**放弃轮**（`SKIP(busy)` / `YIELD_FAILED(让路失败，稍后再试)`）
            #    没有可判的步骤，若照旧"从 steps 现算"会打印成 PASS（= 把"什么都没干"显示成绿）
            #    ⇒ 这类记录**直接显示台账里的 verdict**（它本身就是结论，不是可重判的步骤集）。
            if str(d.get("verdict") or "") not in ("PASS", "FAIL", "PARTIAL"):
                v, f_any = str(d.get("verdict") or "?"), []
                bad = (d.get("give_up") or {}).get("reason") or d.get("why") or "无"
            else:
                v, f_any, _fcrit, pend, _bsy = summarize(d.get("steps") or [])
                bad = ",".join(f_any) or "无"
                if pend:
                    bad = "未跑完：" + ",".join(pend) + ("（真失败：" + bad + "）" if f_any else "")
                if f_any and v == "PASS":               # 旧台账：当时判成了 PASS
                    bad += "（旧台账记为 PASS，按现口径重判为 FAIL）"
                # 2026-11-20（任务 B）：结论列按「关键 / 非关键」拆分显示（只改人读，不改重判口径；
                #   2026-11-23 把词从「可选」改成「非关键」，口径见 `STEP_TAG_LEGEND`）。
                v = verdict_display(v, f_any, _fcrit)
            # 🆕 2026-11-08：**"被门禁锁挡下 ⇒ 一个域都没跑"必须在 `--status` 里一眼看见**
            #    （旧台账按新口径重判，见 `_step_is_lock_blocked`）：否则一行 `FAIL / b4`
            #    与"门禁真跑过且域红"长得一样 —— 后者是正常形态，前者等于那晚没做收尾判据。
            _lk = [str(s.get("id")) for s in (d.get("steps") or []) if _step_is_lock_blocked(s)]
            if _lk:
                bad = ("🔒锁挡下(未执行任何域)：" + ",".join(_lk)
                       + ("" if bad == "无" else "；" + bad))
            print("%-22s %-10s %6d %7.0fs  %s" % (
                d["started"][:19], v, len(d.get("steps") or []), d.get("elapsed_s") or 0, bad))
        return 0

    day = latest_fact_day()
    today = datetime.now().strftime("%Y-%m-%d")

    # 产能账一行摘要（DEF-20261112-12 §6-4）：**只报不判**，不改任何执行逻辑。
    # `--json` 下走 stderr，避免污染 stdout 的 envelope。
    _cap_line = _capacity_summary_line()
    if _cap_line:
        print(_cap_line, file=(sys.stderr if a.json else sys.stdout))

    # 🔴 **phase 暂停硬闸**（2026-10-28，加密业务层重建 P-1；语义见文件上方「phase 暂停硬闸」段）。
    #
    # 位置（刻意选这里）：
    #   · 在 `--self-test/--plan/--status/--pause-status` **之后**：那些入口不干活，暂停不该妨碍诊断；
    #   · 在**锁、内存守卫、任何一步子进程之前**：暂停了就不该去等锁（等锁 ≠ 干活），更不该起子进程。
    #   · 在**参数校验之前**（`--only` 不匹配的 bad_args 判定在下面）：暂停期任何一轮触发都必须
    #     固定返回 rc=0 `SKIP(paused)` —— 否则暂停期有人手滑传错参数，凌晨任务会报 rc=2 的"假失败"，
    #     而真正的原因（暂停）反而看不见。
    # `--dry-run` 不拦：它不执行任何步，但要**看得见**暂停（打印提示 + 照常展示计划）。
    _pause = read_phase_pause(a.phase)
    if _pause["paused"]:
        for ln in pause_banner(_pause):
            print(ln)
        if not a.dry_run:
            _pending = [s[0] for s in build_steps(a.phase, day, today)]
            p = write_pause_record(a.phase, _pause, day=day, today=today, pending=_pending)
            print(f"  ⇒ 本轮**不写库**、退出码 0（暂停是预期状态，不是故障）；未跑的步：{','.join(_pending)}")
            print(f"  台账：{p}")
            print("  查暂停总表：%PY% scripts\\v2\\日更机械.py --pause-status")
            try:                                        # 统一日志：暂停轮也要能被日志侧看到
                from 日志 import setup as _setup_p
                _LS = _setup_p("日更机械")
                _LS.tee()
                _LS.event("日更机械.paused", f"phase {a.phase} 暂停，本轮未跑",
                          phase=a.phase, pause_kind=_pause["kind"], until=_pause["until"],
                          approved_by=_pause["approved_by"], n_pending=len(_pending))
                _LS.done(0)
            except Exception:                           # noqa: BLE001
                pass
            if a.json:
                _emit_env("日更机械", True,
                          data={"verdict": "SKIP(paused)", "phase": a.phase,
                                "paused": _pause, "ledger": str(p)})
            return 0
    elif _pause["kind"] == "expired":
        # 过期要**响一声**：过期 = 写链已恢复（重建没做完就得延长 until，做完了就删文件）。
        # （`invalid` 走上面那条 —— 它 paused=True，fail-closed 仍然停，问题行由 banner 打。）
        for pr in _pause["problems"]:
            print(f"  ⚠️ 暂停开关（{a.phase}）：{pr}")

    # 月度守卫（**2026-10-18 重写，包 B / D-02**）：`--phase pools` 只在"本月首个交易日**当天或之后**、
    # 且**本月尚未成功刷新**"时跑（判据 = `pools_guard` 纯函数 + 台账 `pools_refresh.json`）。
    # 🔴 旧口径是"今天必须**正好**是本月第一个交易日"，而触发器是"每月日历日 1 日" ⇒
    #    1 日非交易日就整月跳过（2026-10-01 / 2026-11-01 都命中），且**零台账零日志**。
    # ⇒ 现在：跳过一律留痕（`pools_guard_skips.json` + 统一日志一行），触发侧可放宽到"每日探测"。
    if a.phase == "pools" and not a.force:
        _pok, _pwhy, _pctx = pools_guard_live()
        if not _pok:
            _sp = record_pools_skip(_pctx["today"], _pwhy, _pctx)
            print(f"⏭ 今天（{datetime.now():%Y-%m-%d}）`--phase pools` 跳过：{_pwhy}")
            print("  月度池刷新只在「本月首个交易日当天或之后、且本月尚未成功刷新」时跑"
                  "（池刷新幂等，跳过无害）；确需强制：加 --force。")
            print(f"  留痕：{_sp}")
            try:                                    # 统一日志（旧实现这里什么都没留）
                from 日志 import setup as _setup_skip
                _LS = _setup_skip("日更机械")
                _LS.tee()
                _LS.event("日更机械.pools_guard", f"跳过：{_pwhy}", **_pctx)
                _LS.done(0)
            except Exception:                       # noqa: BLE001
                pass
            return 0
        print(f"  月度守卫：{_pwhy}", flush=True)

    # 🔴 2026-11-05（DEF-20261105-01 同族）：**`--dry-run` 不许烧额度**。
    #    实测：`--phase crypto --dry-run` 走的是同一个 `build_steps(..., gate_commit=True)`，
    #    而 dry-run 分支在 `if a.dry_run: return 0` 处就返回了 —— 额度却已经记上了
    #    （2026-11-05 09:38 我为了取证据跑了一次 dry-run，`加密批处理_尝试.json` 立刻变成
    #     `{"day":"2026-11-04","attempts":1,"b5_attempts":0}`；若那一次判的是 b5 通道，
    #     就会白吃 2 次里的一次，真重试反而被"今日已补跑满"挡住）。
    #    与 DEF-20261102-05（建步骤/自检不许记账）**同一族病**：判据只该由"真跑"触发。
    steps = build_steps(a.phase, day, today, gate_commit=not a.dry_run)
    only = set((a.only or "").split(",")) - {""}
    skip = set((a.skip or "").split(",")) - {""}

    # 🔴 2026-12-01（DEF-20261112-11 S1）：断点续跑决策（**不传 --resume 时这一步不执行** ⇒
    #    执行路径与旧版逐字相同）。游标坏/缺/日期不匹配 ⇒ resume_decision 返回全跑。
    _cursor_root = Path(a.cursor_dir) if a.cursor_dir else None
    resume_skip: dict = {}
    if a.force_restart:
        print("  ↻ --force-restart：忽略断点游标，全跑", flush=True)
    elif a.resume:
        _res = resume_decision(a.phase, day, [st[0] for st in steps], root=_cursor_root)
        resume_skip = dict(_res.get("skip") or {})
        print(f"  ↺ --resume：游标 {_res['cursor']}｜跳过 {sorted(resume_skip) or '无'}"
              f"｜待跑 {[st[0] for st in steps if st[0] not in resume_skip]}"
              + (f"｜{_res['note']}" if _res.get("note") else ""), flush=True)

    # 🔴 2026-10-22 修（已知陷阱「编排器对不匹配的 `--only` 不 fail-fast」，那条 10-14 就登记了）：
    # 原行为：`--only zzz-none` 不匹配任何步 ⇒ **每一步都记 skipped(人工)**、一步不跑，
    # 而 `summarize()` 跳过 rc=None 的项 ⇒ 打「结论 PASS：成功 0 / 失败 0」并 **rc=0**。
    # 那等于把"我打错了参数"报成"这一轮没问题" —— 与"编排器 PASS 0/0"是同一族病。
    # 现在：不匹配 ⇒ **bad_args rc=2**（fail-fast），并把该 phase 的可用步 id 打出来。
    if only_unmatched(only, [st[0] for st in steps]):
        print(f"✗ --only 与本阶段任何步都不匹配：{sorted(only)}\n"
              f"  阶段 [{a.phase}] 可用步 id：{[st[0] for st in steps]}\n"
              f"  （不匹配时**不跑任何步**，也不会报 PASS —— 这是 bad_args）", file=sys.stderr)
        return 2

    print("=" * 88)
    print(f"日更机械 [{a.phase}] —— 交易日 {day}  共 {len(steps)} 步  {datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 88)
    for sid, name, argv, deps, crit, tmo in steps:
        tag = step_tag(crit)
        flag = ("（跳过）" if sid in skip else ("（仅此）" if only and sid in only else "")
                + ("（续跑跳过）" if sid in resume_skip else ""))
        print(f"  {sid:<4} {name:<24} [{tag}] deps={','.join(deps) or '-'} 超时={tmo}s {flag}")
        print(f"        {subprocess.list2cmdline(argv)}")
    # 🆕 2026-11-23（WAIT-20261119-11 ①）：「非关键」**不等于可以失败** —— 这句必须与步表一起出现，
    #    否则改名只是换了个词、误解照旧（老板原话："不得既标可选又让整轮 FAIL"）。
    print("  ※ " + STEP_TAG_LEGEND)
    # 🔴 2026-11-13（DEF-20261112-09）：**预算摘要**——放在 `--dry-run` 之前，因为原来那行
    #    "尾段预算"只在**拿到写锁之后**才打印 ⇒ 想在主跑窗口（08:25~10:45）之外核对算术，
    #    只能读源码。这里只**打印**（`budget_summary` 复用真跑同一套函数），不新增任何判据。
    for _ln in budget_summary(a.phase, steps):
        print(_ln)
    if a.dry_run:
        print("\n（--dry-run：未执行）")
        return 0

    # 🔴 2026-10-14 新增：**内存红线前置自检**（老板定的顶层约束：任何操作不得让内存 >85%）。
    # 为什么放在"要真跑了"这个点：dry-run/plan/status 不干活，没必要拦；而真跑日更会起
    # 一串重子进程（加密日更/期货日更/研报 PDF 抽取…），内存已超限时硬跑 = 把机器推到
    # 不可控（DuckDB 退化成溢写、子进程被 OOM 杀 → 会表现成"某步莫名 rc≠0"）。
    # 判据与 `scripts\v2\内存守卫.py` 同源（一处口径）；`--ignore-memory` 是显式逃生门。
    # 2026-11-19（P2）：拒绝时打机器标记 + rc=75，逻辑收进 `memory_gate()`（自检可注入假守卫）。
    if not a.ignore_memory:
        _mrc, _ = memory_gate()
        if _mrc:
            return _mrc

    # 统一日志（老板要求"更新都要留有可查的日志"）：与其它脚本同契约，进 logs\
    try:
        from 日志 import setup as _setup
        LOG = _setup("日更机械")
        LOG.tee()
    except Exception:                                               # noqa: BLE001
        LOG = None

    # 并发守卫（硬约束 4）：机械层与别的实例/DSH 会话任务可能同时触发 ⇒ **让路不抢写**。
    # 判据 = **拿到文件锁**（权威、fail-closed、不依赖外部命令）**且进程表无外部写方**（抓非锁感知脚本）。
    # 🔴 **绝不用"进程表为空"当唯一出口**：进程表会包含**别的编排器实例** ⇒ 两个实例互等、永不结束
    #    （2026-10-14 实测：research/main 双双重试 88/76 次后各跑到 2400s 上限）。编排器之间由文件锁串行。
    # 🔴 2026-10-15 重构：等待改成**优先级 + FIFO 排队**（`acquire_queued`）——
    #    旧实现是"原地轮询 + 无排队/无优先级/无 tie-break"，两个编排互等只能靠超时收场（工单 §6.2）。
    hb: LockHeartbeat | None = None
    lock_info: dict = {"ok": True, "kind": "skipped(--no-writer-guard)"}
    if not a.no_writer_guard:
        _lk = _key_of(a.phase, a.lock_key)
        set_lock_key(_lk)                       # A 案：锁只覆盖本 phase 要写的域
        # 🔴 2026-10-27（DEF-20261027-08 ③）：`crypto` phase 的**锁等待预算**单独收到 240s。
        #    理由：小时链一轮的墙钟上限已被定成 1800s（`CRYPTO_ROUND_MAX_S`），而全局缺省
        #    等待预算是 2400s ⇒ 光等锁就能吃掉整轮（实测 11:40 那轮 2412s、什么都没干）。
        #    "等锁"不是在干活，而且台账上看不出"在等" ⇒ 让路快失败（rc=3）、一小时后再来。
        #    ⚠️ 只在**用户没显式指定** `--wait-writers` 时生效（显式值一律尊重）。
        # 🔴 2026-11-05（DEF-20261103-18）：等待预算**按相位分级**（`phase_wait_budget`）。
        #   原实现 = "全局 2400s 一刀切 + crypto 特例压到 240s"，实测代价见分级表上方那段注释：
        #   17:00 主链排队 2415.1s 后 `SKIP(busy)`、`steps=[]`（当天 A 股链一步没跑）。
        #   现口径：主链 4 phase 14940s / crypto 240s / 其余 2400s；**显式 `--wait-writers` 一律尊重**。
        _eff_wait = phase_wait_budget(a.phase, a.wait_writers)
        _wait_src = ("显式 --wait-writers" if a.wait_writers is not None
                     else ("分级表 PHASE_WAIT_S" if a.phase in PHASE_WAIT_S
                           else f"缺省 DEFAULT_WAIT_S={DEFAULT_WAIT_S}"))
        print(f"  写锁：key={_lk} name={a.lock_name or a.phase} priority={a.priority}"
              f"（等待预算 {_eff_wait}s［{_wait_src}］ / 让路预算 {a.yield_max}s）", flush=True)
        # 🔴 2026-11-30（DEF-20261113-03）：`--skip-proc-guard` 只关**进程表启发式**那一半；
        #    `lockfile_holders(k)`（文件锁，权威、fail-closed）照旧进 check_external —— 口子绕不过锁。
        res = acquire_queued(name=a.lock_name or a.phase, phase=a.phase, priority=a.priority,
                             max_wait=_eff_wait, yield_max=a.yield_max, poll=a.poll,
                             check_external=((lambda k=_lk: lockfile_holders(k))
                                             if a.skip_proc_guard
                                             else (lambda k=_lk: other_writer_running()
                                                   + lockfile_holders(k))))
        lock_info = {k: v for k, v in res.items() if k not in ("me",)}
        if not res["ok"]:
            # 让路失败 / 等不到空闲 ⇒ **记清楚"哪些步没跑"**（否则事后只能猜"这轮到底做了没做"）
            _pending = [s[0] for s in steps
                        if s[0] not in skip and (not only or s[0] in only)]
            # 🔴 2026-11-05（DEF-20261103-18 验收 ③）：**主链被饿死必须有显式告警**。
            #   旧行为只有 `rc=3 / SKIP(busy)`（台账 `failed=[]`）⇒ 复盘/门禁的"红"判据看不见它，
            #   一次"当天整条链没更"看起来跟"正常让路"一模一样（本仓反复强调的"没跑 ≠ 通过"盲区）。
            #   现在三处留痕：① 台账 `starved` 字段 ② `_state\日更\告警.jsonl`（`--alarms` 可查）
            #   ③ 统一日志 `日更机械.starved`（WARN）。rc 仍是 3（退出码契约不变）。
            _starved = _starved_info(a.phase, res, _eff_wait, _pending)
            p = write_giveup_record(a.phase, res, day=day,
                                    extra={"skipped_pending": _pending,
                                           "starved": _starved,
                                           "wait_budget_s": _eff_wait})
            _alarm_path = write_alarm("mech.starved" if res["kind"] != "yield_timeout"
                                      else "mech.yield_failed", a.phase, _starved,
                                      ledger=str(p))
            if LOG:
                try:
                    LOG.warn(f"phase {a.phase} 本轮放弃（{res['kind']}）：{res['why']}",
                             event="日更机械.starved", **{k: v for k, v in _starved.items()
                                                         if k in ("phase", "main_chain", "waited_s",
                                                                  "wait_budget_s", "blocker_phase",
                                                                  "blocker_pid", "consequence")})
                except Exception:                                   # noqa: BLE001
                    pass
            if res["kind"] == "yield_timeout":
                print(f"✗ **让路失败（稍后再试）**：{res['why']}")
                print(f"  让路预算 {a.yield_max}s 已用尽（实际让路 {res['yielded']}s / 等待 {res['waited']}s）"
                      f" ⇒**本轮不写库**，退出 rc=3。台账：{p}")
                print(f"  未跑的步：{','.join(_pending) or '（本就没有可跑的步）'}")
                print("  处置：① 等高优先级写方（如 03:00 复盘会话）结束再重跑本轮；"
                      "② 确需现在跑 ⇒ 加 `--priority` 提权（⚠️ 只有真·高优先级写方才该提权）；"
                      "③ 或把本 phase 的 Windows 时点挪出对方窗口。")
            else:
                print(f"✗ 等不到空闲（{res['why']}）⇒ **本轮不写库**，退出 rc=3。台账：{p}")
                print(f"  等待预算 {_eff_wait}s（{_wait_src}）已用尽 ⇒ 这是**饿死**，不是"
                      f"「正常让路」：本轮 {len(_pending)} 步一步没跑。")
                print("  处置：等对方跑完再手工跑 `%PY% scripts\\v2\\日更机械.py --phase <名>`。")
            if _starved["main_chain"]:
                print(f"🚨 **主链被饿死（mech.starved，severity=HIGH）**：{a.phase} 等了 "
                      f"{_starved['waited_s']}s（预算 {_eff_wait}s）仍被 "
                      f"{_starved.get('blocker_phase') or _starved.get('blocker_pid')} 占着 ⇒ "
                      f"当日这一步都没跑（{_starved['consequence']}）")
            print(f"  告警已留痕：{_alarm_path}"
                  "（复盘读法：%PY% scripts\\v2\\日更机械.py --alarms --days 7）")
            if LOG:
                try:
                    LOG.done(3)
                except Exception:                                   # noqa: BLE001
                    pass
            return 3
        print(f"  ✓ 拿到写锁（本轮独占；priority={a.priority}，等待 {res['waited']}s"
              f"，让路 {res['yielded']}s）", flush=True)
        hb = LockHeartbeat(token=res.get("token")).start()

    # 🔴 给子进程标记「父进程已持写锁」（2026-10-16，缺陷：自锁入口不能自我死锁）：
    # 有些入口（如 `加密日更.py` 的 **funding 深拉闭环**）**自己会取锁**（写 lake 的安全边界
    # 不能靠调用方记性）。但它同时是机械层的一步 ⇒ 机械已持锁时它必须**跳过自锁**，
    # 否则同一进程链自己跟自己抢锁。标记形态：`<key>`，空串 = 没持锁。
    # 子步环境（含 `ADATA_MECH_LOCK_HELD` / `ADATA_MECH_PID` / `ADATA_NO_AUTO_BACKUP=1`）
    # —— 口径与病灶说明见 `build_step_env()` 的 docstring（DEF-20261214-01）。
    env = build_step_env(str(_lk) if lock_info.get("kind") == "acquired" else "")
    started = datetime.now()
    t_all = time.time()
    results, done_ok, failed = [], set(), set()
    yields: list[dict] = []             # 让路留痕（让给谁/让了多久/成不成）
    yield_abort: dict | None = None     # 让路失败的收尾信息（非 None ⇒ rc=3，不写库）

    _tail_ids, _tail_reserve = tail_reserve_of(a.phase)
    _deadline = 0.0
    if _tail_ids:                     # 只在登记了尾段的 phase 上生效（当前仅 cryptobatch）
        _tt = _task_timeout_sec(PHASE_TASK_ID.get(a.phase, ""))
        if _tt > 0:
            _deadline = _ME_T0 + _tt
            print(f"  尾段预算：{','.join(_tail_ids)} 预留 {int(_tail_reserve)}s"
                  f"（任务预算 {int(_tt)}s，deadline={datetime.fromtimestamp(_deadline):%H:%M:%S}）",
                  flush=True)
        else:
            print(f"  ⚠️ 尾段预算：读不到 tasks.json 的 timeoutSec ⇒ 本相位**不启用**尾段预留"
                  f"（退回旧行为，不拿手抄常数冒险）", file=sys.stderr, flush=True)

    for idx, st in enumerate(steps):
        sid, name, argv, deps, crit, tmo = st
        # ── 让路点（每步之间，2026-10-15 加）──────────────────────────────────────
        # 为什么在这里：持锁者**从不被抢占**（"被锁时不杀他人进程"是硬约束 4 的纪律），
        # 但机械 phase 必须给**高优先级写方**（如 03:00 的复盘会话）让路 —— 能安全让路的
        # 边界就是**步与步之间**：每步自成一次子进程，让出锁不会让"同一 catalog 两个写方"
        # 同时存在（硬约束 4 的核心不变量仍成立）。
        # 让路花的是**让路预算**（`--yield-max`，缺省 600s/轮）；预算用尽 ⇒ 剩余步记
        # `skipped(让路失败，稍后再试)` + rc=3 + 台账（**不许 rc=0 假装做完**）。
        if idx and hb is not None and not a.no_writer_guard:
            nxt = pending_higher_priority(a.priority)
            if nxt:
                spent = sum(y["seconds"] for y in yields)
                print(f"\n⇄ 让路点（第 {idx + 1}/{len(steps)} 步之前）：更高优先级等待者 "
                      f"{nxt.get('name')}(pid={nxt.get('pid')}, prio={int(nxt.get('priority') or 0)})"
                      f" ⇒ 让出写锁（本进程 prio={a.priority}，本轮已让 {int(spent)}s）", flush=True)
                t_y = time.time()
                hb.stop()
                release_lock()
                # 🔴 2026-10-18 修（**包 B / D-03**）：让路后**重取锁也必须带跨键闸门**。
                #    让路前（上面 `acquire_queued`）传的是
                #    `other_writer_running() + lockfile_holders(_lk)`，这里原先只传
                #    `other_writer_running` ⇒ **跨键互斥在让路之后失效**：
                #      · `lockfile_holders()` 是"`global` ↔ 域键"双向互斥的**唯一实现**（见 :134-154）；
                #      · `other_writer_running()` 只抓**非锁感知**的外部写方（WRITERS 表），
                #        抓不到"另一个持 `global` 键的编排器"（典型：03:30 的 `rawbackfill` ——
                #        它 2026-10-18 起改持 `global`，就为了让各域日更看见它）；
                #      · 于是"让路点恰逢 global 持有者"时，本进程会用弱回调**重新拿到本域锁**
                #        ⇒ 两个写方同时进同一个 SQLite WAL catalog（破硬约束 4），
                #        症状是 `database is locked`，还被 `classify_busy` 记成 `SKIP(busy)`（非失败）
                #        ⇒ 台账上看不出"锁键没互斥"这个真因。
                #    自检钉死两处：`--self-test` ⑦d-2 的机制负例（弱回调会拿到锁）+ 调用点源码断言。
                # 🔴 2026-11-30（DEF-20261113-03）：让路后重取锁同样尊重 `--skip-proc-guard`。
                res2 = acquire_queued(name=a.lock_name or a.phase, phase=a.phase,
                                      priority=a.priority, max_wait=_eff_wait,
                                      yield_max=max(0.0, a.yield_max - spent), poll=a.poll,
                                      check_external=((lambda k=_lk: lockfile_holders(k))
                                                      if a.skip_proc_guard
                                                      else (lambda k=_lk: other_writer_running()
                                                            + lockfile_holders(k))))
                yields.append({"at_step": steps[idx - 1][0], "to": nxt.get("name"),
                               "to_pid": nxt.get("pid"), "to_priority": int(nxt.get("priority") or 0),
                               "seconds": round(time.time() - t_y, 1), "ok": bool(res2["ok"])})
                if not res2["ok"]:
                    yield_abort = res2
                    for st2 in steps[idx:]:                 # 剩余步如实记账（人工跳过的保持原样）
                        sid2, name2 = st2[0], st2[1]
                        state2 = ("skipped(人工)" if (sid2 in skip or (only and sid2 not in only))
                                  else "skipped(让路失败，稍后再试)")
                        results.append({"id": sid2, "name": name2, "rc": None, "state": state2,
                                        "elapsed_s": 0.0, "tail": []})
                    print(f"  ✗ 让路失败（稍后再试）：{res2['why']} ⇒ 剩余 "
                          f"{len(steps) - idx} 步不再跑（`skipped(让路失败，稍后再试)`）", flush=True)
                    break
                hb = LockHeartbeat(token=res2.get("token")).start()
                print(f"  ✓ 让路完成（{yields[-1]['seconds']}s）—— 重新持锁继续本轮", flush=True)
        if sid in skip or (only and sid not in only) or sid in resume_skip:
            _st = ("skipped(人工)" if (sid in skip or (only and sid not in only))
                   else "skipped(续跑：游标已完成)")
            results.append({"id": sid, "name": name, "rc": None, "state": _st,
                            "elapsed_s": 0.0, "tail": []})
            continue
        unmet = unmet_deps(deps, failed)
        if unmet:
            results.append({"id": sid, "name": name, "rc": None,
                            "state": f"skipped(上游失败 {','.join(unmet)})", "elapsed_s": 0.0, "tail": []})
            if crit:
                failed.add(sid)
            continue
        # ── 跨域写闸门（2026-10-26，DEF-20261026-30）──────────────────────────────
        # 为什么必须在这里：`9b`（`lake-maintain --key all`）写 9 个 catalog，而本轮持的是
        # `ashare` 键 —— `lockfile_holders()` 对域键只盯 `global`，所以它与 crypto/fut/rep
        # **不互斥**（编排器的锁在 phase 层，命中不了"某一步跨域写"）。在步与步之间加一道
        # **只读探测**：别的域写者还活着 ⇒ 等它（`CROSS_WAIT_S`），等不到就跳过并如实记账
        # （`skipped(跨域写方占用…)` —— 不是 PASS、也不是静默写库）。
        # ⚠️ 不在这里换锁：`LockHeartbeat` 绑在模块级 `LOCK` 上，换键会让心跳刷错文件
        #    ⇒ 只能"等/跳过"，不能"升级"（升级方案见 STEP_WRITES 段注释）。
        if sid in CROSS_DOMAIN_STEPS and not a.no_writer_guard:
            _blk = cross_domain_blockers()
            if _blk:
                t_w = time.time()
                print(f"\n⇄ 跨域写闸门 {sid}：别的域有写者 —— " +
                      "；".join(f"{w[1]}(pid={w[0]})" for w in _blk[:3]) +
                      f" ⇒ 最多等 {int(CROSS_WAIT_S)}s", flush=True)
                while _blk and (time.time() - t_w) < CROSS_WAIT_S:
                    time.sleep(CROSS_POLL_S)
                    _blk = cross_domain_blockers()
                if _blk:
                    _why = "；".join(f"{w[1]}" for w in _blk[:3])
                    results.append({"id": sid, "name": name, "rc": None,
                                    "state": f"skipped(跨域写方占用：{_why})",
                                    "elapsed_s": round(time.time() - t_w, 1), "tail": []})
                    print(f"  ⏭ {sid} 跳过：等了 {int(time.time() - t_w)}s 仍被占用（{_why}）"
                          f" ⇒ 台账记 skipped(跨域写方占用)；下一轮会重试，不会跨域抢写", flush=True)
                    continue
                print(f"  ✓ 闸门放行（等了 {int(time.time() - t_w)}s）", flush=True)
        # ── 尾段预算预留（2026-11-12，DEF-20261112-09 §5-A）──────────────────────
        # b7/b8/b9 是"每天必须留读数"的尾段（实测 12~28 / 290~492 / 3~6s）；b6 这类
        # 自愈步可以少跑，但不能把尾段吃掉（11-11 的 b6 吃到 1200s ⇒ b7/b8/b9 全灭）。
        _eff_tmo, _capped = effective_step_timeout(tmo, _deadline, time.time(),
                                                   _tail_reserve, sid in _tail_ids)
        if _capped and _eff_tmo <= 0:
            results.append({"id": sid, "name": name, "rc": 124,
                            "state": f"skipped(budget：尾段预留 {int(_tail_reserve)}s 已无余量)",
                            "critical": bool(crit), "pending": True,
                            "elapsed_s": 0.0, "tail": [],
                            "argv": subprocess.list2cmdline(argv),
                            "budget_cap_s": 0.0})
            print(f"  ⏭ {sid} 不启动：距任务 deadline 已不足尾段预留 {int(_tail_reserve)}s"
                  f" ⇒ 记 skipped(budget)，让 {','.join(_tail_ids)} 照跑", flush=True)
            continue
        if _capped:
            print(f"  ⏳ {sid} 预算收窄：{int(tmo)}s → {int(_eff_tmo)}s"
                  f"（尾段 {','.join(_tail_ids)} 预留 {int(_tail_reserve)}s）", flush=True)
        _st_run = st if _eff_tmo == tmo else (sid, name, argv, deps, crit, _eff_tmo)
        print(f"\n▶ {sid} {name} …", flush=True)
        _t_step = time.time()
        rc, el, tail, out = run_step(_st_run, env)
        # 🔴 rc≠0 一律记 fail（**不再按 critical 降级成 warn**）—— 见 summarize() 的根因注释。
        #    critical 只决定"下游是否被跳过"，不决定"这算不算失败"。
        # 🆕 2026-11-08：**唯一例外 = 撞门禁单例锁**（rc=4「未执行任何域」）⇒ `skipped_locked`。
        #    它不是"失败"、也不是"跑过"（那晚 77 个域一个没跑），台账必须让人**一眼看出**；
        #    下游判据照旧不绿（`summarize` 落 SKIP(busy)、`exit_code` 非 0，见 ㉗d）。
        _lockblk = classify_lock_info(out, rc) if (not bool(crit)) else {}
        # 🆕 2026-11-12（DEF-20261112-09 §5-A）：被尾段预留收窄后超时 ⇒ **不是失败、是没跑完**
        #    （`pending=True` ⇒ summarize 记 PARTIAL / rc=4，不把 b6 记成 fail；
        #     b7/b8/b9 照跑，它们的 state 才是本单要保的读数）。
        _budget_skip = bool(_capped and rc == 124)
        state = ("ok" if rc == 0
                 else (("skipped(budget)" if _budget_skip
                        else ("skipped_locked" if _lockblk else "fail"))))
        # 🆕 IMP-20261015-08：在这里就分类"没跑完"（此处有**完整输出** out）。
        #    2026-11-03 DEF-20261103-06 起，台账 tail = 末尾 TAIL_KEEP 行 ∪ 最后 3 条失败行
        #    （见 step_tail）⇒ 失败行不会再被"提示明细"挤出台账。critical 步一律不享受
        #    pending 分类 ⇒ 关键步没跑完仍是 FAIL。
        _pend = bool(rc) and not bool(crit) and not _lockblk and (
            _budget_skip or classify_pending(out, rc))
        # 🆕 2026-11-23（WAIT-20261119-11 ②）：**这一步是哪个域红的** —— 此刻 `out` 是**完整输出**
        #    （台账 `tail` 只有末尾十几行、门禁的 `--- 域 (rc=N) ---` 分段头多半被截掉），
        #    所以必须在这里抽好落盘，否则事后读台账点不出"真失败域"。additive 字段，不改判定。
        _dom = None
        if rc not in (0, None):
            _dom = step_domains(out)
        elif "[速览]" in str(out or ""):
            # 🆕 2026-12-01（DEF-20261108-05）：rc=0 的**纯归档轮**（补拉原始层只有 pool 滚动时
            #   整轮 rc=0）也要能看到"清了多少/剩多少" ⇒ 对带速览的输出照抽一次。
            #   只取 archive_pending（rc≠0 的行才可能进三族），不会凭空造出 failed。
            _dom = step_domains(out)
        # 🆕 2026-12-01（DEF-20261108-05 老板批）：**只剩 archive_pending ⇒ 步级按 PASS 记**。
        #    `rc_raw` 留原值、`domains` 照记 ⇒ 事后仍能看出它原本非 0；真失败/没跑完优先。
        _norm = normalize_archive_rc(rc, _dom, critical=bool(crit),
                                     locked=bool(_lockblk), budget_skip=_budget_skip)
        _arch_only = bool(_norm["normalized"])
        # 🆕 2026-12-14（DEF-20261211-01）：`b4` 走 `--reuse-today` ⇒ 红是**当夜那轮门禁的红**，
        #   不是本相位的失败 ⇒ 记 warn（rc 记 0、rc_raw 留原值、点名 reused_run/done/total/红域）。
        #   负例：b1/b2/b3 真失败时整轮仍 FAIL（这里只动 b4 自己那一格）。
        _reuse_norm = normalize_gate_reuse_rc(rc, out, critical=bool(crit),
                                              locked=bool(_lockblk), budget_skip=_budget_skip)
        _reuse_only = bool(_reuse_norm["normalized"])
        _rc_eff, _state_eff, _pend_eff = (
            (0, "warn", False) if _reuse_only
            else ((0, "ok", False) if _arch_only else (rc, state, _pend)))
        _rec = {"id": sid, "name": name, "rc": _rc_eff, "state": _state_eff,
                "critical": bool(crit), "pending": _pend_eff,
                "elapsed_s": el, "tail": tail,
                "argv": subprocess.list2cmdline(argv)}
        if _arch_only:
            _rec["rc_raw"] = rc
            _rec["note"] = ("仅 archive_pending（归档存量滚动）⇒ 本轮按 PASS 记；"
                            f"子进程 rc={rc}（不是失败，见 DEF-20261108-05）")
        if _reuse_only:
            _ri = _reuse_norm["info"] or {}
            _rec["rc_raw"] = rc
            _rec["reused_run"] = _ri.get("run_id")
            _rec["reused_done"] = _ri.get("done")
            _rec["reused_total"] = _ri.get("total")
            _rec["reused_red_domains"] = _ri.get("reds") or []
            _rec["reused_progress"] = _ri.get("progress")
            _rec["note"] = (
                f"复用当夜门禁 run={_ri.get('run_id')}"
                f"（done {_ri.get('done')}/{_ri.get('total')}"
                f"，红域 {len(_ri.get('reds') or [])} 个）⇒ 本步记 warn、"
                f"整轮不被别人的红拖成 FAIL（子进程 rc={rc}；DEF-20261211-01）")
        if _dom is not None:
            _rec["domains"] = _dom
        if _capped:
            _rec["budget_cap_s"] = round(float(_eff_tmo), 1)
            _rec["budget_orig_s"] = round(float(tmo), 1)
        if _lockblk:
            _rec["lock_blocked"] = _lockblk
            _rec["lock_holder"] = lock_holder_record(_lockblk)   # §6 归因三元组+pid
            _rec["next_action"] = LOCK_NEXT_ACTION                # §6 明确处置
            _hrec = _rec["lock_holder"]
            _rec["note"] = (f"门禁单例锁占用（PID={_lockblk.get('holder_pid')}"
                            f"{'，' + str(_lockblk.get('holder_age')) if _lockblk.get('holder_age') else ''}"
                            f"{'，run_id=' + str(_hrec['run_id']) if _hrec.get('run_id') else ''}）"
                            f" ⇒ **未执行任何域**"
                            + (f"（已等 {_lockblk.get('waited_s')}s 仍未拿到锁）"
                               if _lockblk.get("waited_s") else "")
                            + f"：不是'跑过且红'，本轮该步**等于没跑**；处置={LOCK_NEXT_ACTION}")
            print(f"  🔒 {sid} **被门禁单例锁挡下**：PID {_lockblk.get('holder_pid')}"
                  f"{' run_id=' + str(_hrec['run_id']) if _hrec.get('run_id') else ''}"
                  f"（{_lockblk.get('holder_age') or '已跑 ?'}，argv="
                  f"{str(_lockblk.get('holder_argv') or '')[:120]}）"
                  f" ⇒ **未执行任何域**（等锁 {_lockblk.get('waited_s') or 0}s 后仍被占）")
            print(f"     ⚠️ 这一行**不代表门禁跑过** —— 想真跑：等持锁方结束，或手工 "
                  f"`%PY% scripts\\v2\\质检\\门禁.py --full --yes`", flush=True)
            print(f"     ↪ 处置（已落台账 next_action）：{LOCK_NEXT_ACTION}", flush=True)
            if LOG:
                try:
                    LOG.warn(f"{sid} 被门禁单例锁挡下：未执行任何域",
                             event="日更机械.step_lock_blocked", step=sid, **_lockblk)
                except Exception:                                   # noqa: BLE001
                    pass
        # 🔴 2026-11-05（**DEF-20261103-09** 验收 ②）：**步超时必须能被单独告警**，且要说清
        #    "跑到哪了"。旧实现只留一个 `rc=124` + `⏱ 超时（>2400s）` 的 tail ——
        #    事后只知道"超时"，不知道 b4 的 76 个域里跑完了几个（顺序执行 ⇒ 后半程一个没跑）。
        #    现在：台账加 `timeout{budget_s,elapsed_s,gate_progress}` + 统一日志 WARN
        #    + stdout 显式一行（`gate_progress` 从日志数已完成域，见 `gate_progress()`）。
        if rc == 124:
            _to = {"budget_s": (_eff_tmo if _capped else tmo), "elapsed_s": el, "step": sid}
            if _capped:
                _to["capped"] = True
                _to["budget_orig_s"] = tmo
                _to["tail_reserve_s"] = _tail_reserve
            if sid == "b4":
                _to["gate_progress"] = gate_progress(_t_step)
            _rec["timeout"] = _to
            if _budget_skip:
                print(f"  ⏭ {sid} **预算被收窄后超时**：{int(_eff_tmo)}s 用尽"
                      f"（原预算 {int(tmo)}s；尾段 {','.join(_tail_ids)} 预留 {int(_tail_reserve)}s）"
                      f" ⇒ 台账记 `skipped(budget)`，整轮 PARTIAL —— 不是「跑过且红」")
            else:
                print(f"  ⏰ {sid} **步超时**：预算 {tmo}s 用尽（这不是判据红，是**没跑完**）")
            _gp = _to.get("gate_progress") or {}
            if sid == "b4":
                print(f"     门禁进度：已跑 {_gp.get('domains_done')} 个域"
                      + (f"，最后 = {_gp.get('last_domain')}（{str(_gp.get('last_ts'))[11:19]}）"
                         if _gp.get("last_domain") else "（读不到进度：日志被 prune 或时间戳坏）")
                      + "；**剩余域本轮未跑**（顺序执行）")
            if LOG:
                try:
                    LOG.warn(f"{sid} 步超时（预算 {tmo}s）：本轮未跑完",
                             event="日更机械.step_timeout", step=sid, budget_s=tmo,
                             elapsed_s=el,
                             gate_domains_done=_gp.get("domains_done"),
                             gate_last_domain=_gp.get("last_domain"))
                except Exception:                                   # noqa: BLE001
                    pass
        elif tmo >= 600 and el >= 0.8 * tmo:
            # 🆕 预算**逼近线**告警（比"超时了"早一步）：预算按实测 p95 定的，某天开始常态化
            #    吃到 80% 就说明分布已经漂移 ⇒ 该按新实测重定预算，而不是等它某天超时。
            #    （b4 的历史教训：p50 已用掉 94.8% 预算时没有任何信号，直到 11-03 打满 2400s。）
            print(f"  ⚠️ {sid} 已用掉预算 {el / tmo * 100:.0f}%（{el}s / {tmo}s）"
                  f" ⇒ 分布漂移信号：该按新实测 p95 重定预算")
            if LOG:
                try:
                    LOG.warn(f"{sid} 用时达预算 {el / tmo * 100:.0f}%（{el}s/{tmo}s）",
                             event="日更机械.step_budget_near", step=sid, budget_s=tmo,
                             elapsed_s=el)
                except Exception:                                   # noqa: BLE001
                    pass
        results.append(_rec)
        # 🔴 2026-12-01（DEF-20261112-11 S1）：记断点游标（**只记真跑过并拿到终态的步**；
        #    skipped 不记 —— 没做就是没做）。写失败只告警，不改判据/不阻断本轮。
        try:
            cursor_write_step(a.phase, day, sid, state="ok" if rc == 0 else "fail",
                              rc=rc, elapsed_s=el, root=_cursor_root)
        except Exception as _ce:                                  # noqa: BLE001
            print(f"  ⚠ 断点游标写失败（不阻断执行）：{type(_ce).__name__}: {_ce}", flush=True)
        if LOG:
            try:
                LOG.event("日更机械.step", f"{sid} {name} rc={rc}", rc=rc, seconds=el, tail=tail)
            except Exception:                                       # noqa: BLE001
                pass
        print(f"  → rc={rc}  {el}s  {tail[-1] if tail else ''}", flush=True)
        if rc == 0:
            done_ok.add(sid)
        else:
            failed.add(sid)

    elapsed = round(time.time() - t_all, 1)
    verdict, failed_any, failed_crit, pending_any, busy_any = summarize(results)
    if hb is not None:
        hb.stop()
    release_lock((lock_info or {}).get("token"))   # 写锁：本轮结束即放（残锁按回收判据自动清）
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    doc = {"schema": 1, "started": started.isoformat(), "day": day, "phase": a.phase,
           "verdict": verdict, "elapsed_s": elapsed, "steps": results,
           "failed": failed_any, "failed_critical": failed_crit, "ok": sorted(done_ok),
           "pending": pending_any, "busy": busy_any,
           # 🆕 2026-11-08：**撞门禁单例锁**的步单列（它们是 busy 的子集，但性质不同：
           #    `busy` 是"撞上别的写方（DuckLake 单写者）"，`locked` 是"撞上门禁自己的单例锁
           #    ⇒ 这一轮**一个域都没跑**"）。单列的理由：读台账的人要能一眼分开
           #    "门禁跑过且域红"（正常形态）与"门禁压根没跑"（需要补跑）。判据 = ㉗d/㉗e。
           "locked": [s["id"] for s in results if str(s.get("state") or "") == "skipped_locked"],
           "lock": {k: v for k, v in (lock_info or {}).items() if k != "blocker"},
           "priority": a.priority, "yields": yields,
           # 退出码**写进台账**（2026-10-27，DEF-20261027-08）：事后只看台账就能分清
           # 「未跑完(4)」与「真失败(1)」，不必再反推 rc/verdict 的组合。
           "exit_code": exit_code(failed_any, pending_any, busy_any,
                                  yield_failed=yield_abort is not None)}
    # 🆕 2026-11-23（WAIT-20261119-11 ②）：**域级**真失败 / 未跑完整轮汇总。
    #    为什么进台账：尾行（`tail`）只留十几行，门禁 86 域的 `--- 域 (rc=1) ---` 分段头多半被截掉
    #    ⇒ 事后读台账根本点不出"哪个域红"。这里在**运行时**（`out` 完整）抽好落盘，
    #    字段 additive（`schema=1` 语义不动）；老台账没有它 ⇒ 读方退回 `failed_domains(steps)` 现抽。
    _dom = failed_domains(results)
    doc["failed_domains"] = {"failed": [[s, d] for s, d in _dom["failed"]],
                             "unfinished": [[s, d] for s, d in _dom["unfinished"]],
                             # 🆕 2026-12-01（DEF-20261108-05）：归档滚动单列（带 cleared/pending）。
                             #   additive：老台账没有该键 ⇒ 读方按"无归档滚动"处理。
                             "archive_pending": _dom["archive_pending"],
                             "partial": bool(_dom["partial"]),
                             "note": "域级明细来自子脚本机器可读行（门禁 `--- 域 (rc=N) ---` / "
                                     "补拉原始层 `[速览] 域 … rc=N`）；partial=true ⇒ 只从截断 tail 现抽，可能不全"}
    # 🆕 2026-11-12（DEF-20261112-12 §6-④）：**超支域在台账里显式记 degraded**
    #    —— 不是等它被 rc=124 杀掉才在事后猜（11-12 那轮就是这么"莫名被杀"的）。
    #    账是 `estimated=true` 的历史预测（p90），只报不判；执行逻辑不动（拆轴是 11 号单）。
    _cap_rep = _capacity_report()
    if _cap_rep and (_cap_rep.get("over_budget") or _cap_rep.get("recon_failed")):
        doc["capacity"] = {"degraded": True,
                           "over_budget": _cap_rep["over_budget"],
                           "killed": _cap_rep["killed"],
                           "recon_failed": _cap_rep["recon_failed"],
                           "window": _cap_rep["window"], "estimated": True,
                           "note": "需求=近 N 次实跑 p90；超支域按 DEF-20261112-11 拆轴，"
                                   "本相位不放宽任何步"}
    # 🔴 2026-10-24（老板 grill 选项 A：保留逃生口，但每次使用必须留痕）：
    # `--no-writer-guard` 关掉的是「进程名启发式」这半条守卫（文件锁仍独占），
    # 属**有限放宽**。此前它只打在 stdout 一行里，台账查不到 ⇒ 事后无法回答
    # "这轮为什么没等别人"。现在钉进台账，门禁/复盘可读。
    if getattr(a, "no_writer_guard", False):
        doc["guard_relaxed"] = {"flag": "--no-writer-guard",
                                "scope": "跳过 check_external 进程表启发式；文件锁仍独占",
                                "note": "老板 2026-10-24 批准保留；使用即记，见 IMP-20261024-02"}
    if yield_abort is not None:
        # 🔴 让路失败 ⇒ **不许 rc=0 假装做完**：verdict 换成显式结论、台账单列，退出码 3。
        doc["verdict"] = "YIELD_FAILED(让路失败，稍后再试)"
        doc["yield_failed"] = {"why": yield_abort.get("why"), "kind": yield_abort.get("kind"),
                               "waited_s": yield_abort.get("waited"),
                               "yielded_s": yield_abort.get("yielded"),
                               "blocker": _blocker_json(yield_abort.get("blocker"))}
        doc["skipped_pending"] = [s["id"] for s in results if str(s.get("state") or "").startswith("skipped(让路")]
    # 🔴 2026-11-19（Lead 批）：探测失败 ≠ 没事 —— fail-open 照跑的轮次必须在台账里点名，
    #    否则「闸门探测失败」只在 stdout 一闪，事后复盘读台账看不见（病灶见 `probe_fail_alert`）。
    if _PROBE_ALERTS:
        doc["alerts"] = list(_PROBE_ALERTS)
        print(f"  ⚠️ 本轮探测失败 {len(_PROBE_ALERTS)} 次 ⇒ 已 fail-open 照跑，"
              f"但台账 `alerts` 与 `告警.jsonl` 已留痕（`--alarms` 可查；体检 ㉜ 会 WARN）")
    (ledger_path(a.phase, stamp)).write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                             encoding="utf-8")

    # 🆕 2026-10-18（包 B / D-02）：**月度池刷新成功 ⇒ 记台账**（守卫②靠它闭锁，避免同月重复刷）。
    #    只在"真跑成功"时记：verdict=PASS（无 failed/pending/busy + 没让路失败）**且**刷池那一步
    #    (`p2`) 真跑成功 —— 否则不记账 ⇒ 下一天（触发器若已改每日探测）自动重试，直到成功。
    if (a.phase == "pools" and yield_abort is None and verdict == "PASS"
            and POOLS_REFRESH_STEP in done_ok):
        # 🔴 2026-11-01 加：**覆盖没推进就不许记闭锁台账**（否则整月锁死，见
        #    `pools_ledger_allowed` 的 docstring —— 10-29 那次"成功刷新"实测就是这个形态）。
        # 🔴 2026-11-01 清理轮（DEF-20261101-02）把口径**变严**：判「推进到当月末」而不是
        #    「没过今天」；读不到池库 ⇒ `spans=None` ⇒ **不记账**（证明不了就当没推进 ——
        #    记错的方向只有一个：把"没刷成"记成"本月已刷"，那会锁死一整月）。
        _spans_now = pools_coverage_spans()
        _behind_now = ([f"{p}({e or '缺'}<{m})" for p, e, m in
                        pools_coverage_behind(datetime.now().strftime("%Y%m%d"), _spans_now)]
                       if _spans_now is not None else ["(读不到池库)"])
        _may, _mwhy = pools_ledger_allowed(verdict, done_ok, _behind_now)
        if not _may:
            print(f"\n⚠️ 池刷新**不记账**：{_mwhy}")
            doc["pools_refresh_ledger_skipped"] = _mwhy
        else:
            try:
                _lp = write_pools_refresh(day=day, verdict=verdict,
                                          extra={"steps_ok": sorted(done_ok), "elapsed_s": elapsed})
                doc["pools_refresh_ledger"] = str(_lp)
                print(f"  ✓ 本月池刷新已记账（同月不会再自动跑；下月首个交易日自动放行）：{_lp}")
            except Exception as e:                                  # noqa: BLE001
                print(f"  ⚠️ 池刷新台账写入失败（{type(e).__name__}: {e}）⇒ 下一天会再跑一次（幂等，无害）")

    print("\n" + "=" * 88)
    if yield_abort is not None:
        print(f"结论 YIELD_FAILED(让路失败，稍后再试)：已跑 {len(done_ok)} 步成功 / "
              f"{len(failed_any)} 步失败 / 未跑 {len(doc['skipped_pending'])} 步"
              f"（{','.join(doc['skipped_pending'])}），耗时 {elapsed}s")
        print(f"  原因：{yield_abort.get('why')}（让路预算 {a.yield_max}s 用尽，实际让路 "
              f"{yield_abort.get('yielded')}s / 等待 {yield_abort.get('waited')}s）")
        print("  处置：等高优先级写方结束再重跑本轮（`--only <未跑的步>` 可只补这几步）。")
    else:
        # 结论行按 `verdict_display()` 打「关键 / 非关键」拆分（2026-11-20 任务 B 方案 2；
        #   2026-11-23 把「可选」改成「非关键」，口径见 `STEP_TAG_LEGEND`）：
        #   判定仍是 `summarize()` 给的 FAIL/PASS/PARTIAL/SKIP(busy)，这里只让"这条红是不是关键步"
        #   一眼可见 —— 台账 `failed_critical` 早就有数，缺的只是人读口径。
        print(f"结论 {verdict_display(verdict, failed_any, failed_crit)}："
              f"成功 {len(done_ok)} / 失败 {len(failed_any)} / 共 {len(results)} 步，耗时 {elapsed}s")
    if failed_any:
        _crit_f = set(failed_crit or [])
        print("失败步：" + ", ".join(f"{i}[{step_tag(i in _crit_f)}]"
                                    for i in failed_any))
    if pending_any:
        # ⚠️ 未跑完**不是成功**：rc=4（仍非 0，计划任务照样标红），verdict 单列 PARTIAL、不进 failed。
        #    这条不许改成 rc=0 —— "只做三成却报成功"正是 2026-10-14 那轮刻意防掉的静默降级。
        print("未跑完（下轮续，非失败；rc=4 与真失败 rc=1 分开）：" + ", ".join(pending_any))
    if busy_any:
        # ⚠️ 撞锁**不是成功、也不是"脚本坏了"**：verdict=SKIP(busy)、不进 failed、rc 仍非 0。
        #    病根在"有写方没走 --with-lock"（见 classify_busy 的 docstring 与 日更编排.md §3.1）。
        # 🆕 2026-11-08：busy 里两族要**分开说** —— 门禁单例锁占用是"这步压根没跑"（等于没做
        #    收尾判据），而 DuckLake 单写者是"没轮到"。混成一句会把前者指错处置（去查 with-lock）。
        _lk_ids = [str(s.get("id")) for s in results if _step_is_lock_blocked(s)]
        _bsy_only = [i for i in busy_any if i not in _lk_ids]
        if _lk_ids:
            print("🔒 被门禁单例锁挡下、**一个域都没跑**（不是失败，也**不是跑过**）："
                  + ", ".join(_lk_ids)
                  + " —— 处置：等持锁方结束，或手工 `门禁.py --full --yes`；"
                    "夜间链路已给 `--wait-lock %ds`（等不到才落这里）" % GATE_LOCK_WAIT_S)
        if _bsy_only:
            print("撞上别的写方（database is locked，非失败）：" + ", ".join(_bsy_only)
                  + " —— 病根是「有写方没走 --with-lock」，见 日更编排.md §3.1")
    if yields:
        print("让路记录：" + "; ".join(f"{y['at_step']}→{y['to']}(prio={y['to_priority']}) "
                                       f"{y['seconds']}s {'OK' if y['ok'] else '失败'}" for y in yields))
    print(f"台账：{ledger_path(a.phase, stamp)}")
    print("查日志：%PY% scripts\\v2\\日志.py list --command 日更机械 --limit 5")
    print("        %PY% scripts\\v2\\日志.py grep --days 1 \"日更机械.step\" --limit 30")
    # 🆕 2026-11-23（WAIT-20261119-11 ②）：**真失败域点名** + **给调度器的终态行**。
    #    ⚠️ 顺序是判据的一部分：插件 `lastMeaningfulLine()` 自下而上取第一条命中行当 `reason.msg`
    #    ⇒ 终态行**必须**排在「未跑完…（非失败）」之后，否则真失败轮次的 msg 又是反话（自检 ㉙d 钉死）。
    if _dom["failed"]:
        _by = {}
        for _sid, _d in _dom["failed"]:
            _by.setdefault(_sid, []).append(_d)
        print("真失败域：" + "；".join(f"{k}→{'/'.join(v)}" for k, v in _by.items())
              + ("（⚠️ 只从截断 tail 现抽，可能不全 —— 以该步「完整输出」日志为准）"
                 if _dom["partial"] else ""))
    print(terminal_summary(doc["verdict"], doc["exit_code"], failed_any, pending_any, busy_any, _dom,
                           archive_any=_dom.get("archive_pending")))
    print("=" * 88)
    if a.json:
        _emit_env("日更机械", not failed_any and not pending_any and not busy_any
                  and yield_abort is None, data=doc)
    if LOG:
        try:
            # 日志契约：正常收尾（否则每次留 run.abort WARN）。
            # 退出码与实际退出码**同源**（`exit_code` 纯函数，自检 ⑬g 钉死）：
            #   有失败/撞锁 ⇒ 1；未跑完 ⇒ 4；让路失败 ⇒ 3；全成功 ⇒ 0。
            LOG.done(exit_code(failed_any, pending_any, busy_any,
                               yield_failed=yield_abort is not None))
        except Exception:                                           # noqa: BLE001
            pass
    return exit_code(failed_any, pending_any, busy_any,
                     yield_failed=yield_abort is not None)


if __name__ == "__main__":
    sys.exit(main())
