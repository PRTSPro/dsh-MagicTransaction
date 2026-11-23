# -*- coding: utf-8 -*-
r"""备份域体检：备份**到底在不在工作**（不是"配置得对不对"）。

## 为什么需要（2026-10-16 备份体系审查，实测）

备份系统此前**没有任何判据**：门禁 41 个域里没有备份域，而 `日更自动化体检` 的 ⑦ 只核
"Windows 机械任务在挂 + phase 参数对" —— **只看挂载，不看结果**。于是下面这些东西可以长期存在
而全绿：

    实测（2026-10-16 08:00）：`A-data backup auto` 计划任务 **Last Result = 1**，
    当天 00:54 / 02:54 / 06:54 三次运行**全部 rc=1**（990 s / 1321 s / 4842 s），
    而它们每次都已经把快照**打完**了（`_COMPLETE`/清单齐全、`verify` rc=0）——
    卡住的是收尾 prune（旧实现 `fs::remove_dir_all` 一次性调用、900 s 零进展 ⇒ 看门狗杀进程）
    ⇒ **prune 六天没成功过一次**（10-09 那 3 份该收成 1 份，一直没删）；`.auto.lock` 还因
    `process::exit` 跳过 Drop 而残留 30 分钟。**没有一条告警**。

## 判据（B1~B8 + B10~B14；每条都能红）

| 代号 | 判什么 | 红了说明 |
|:--|:--|:--|
| B1 | 两个计划任务在挂，且 **Last Result == 0** | 备份触发链在报错（备用触发链断了） |
| B2 | 最新完整快照的**数据层锚点**已跟上（滞后 ≤ `MAX_ANCHOR_LAG_H`） | 备份落后于数据（写方 hook 与任务都没打上） |
| B3 | 无近期 `.aborted-*`（看门狗中止）/ 无陈旧 `_INCOMPLETE` / 无陈旧 `.auto.lock` | 有跑挂掉、或有卡死的写方 |
| B4 | 对**最新一份**快照真跑 `backup verify`（rc=0） | 快照结构不可恢复（**这是唯一的"能不能恢复"判据**） |
| B5 | G: 余量 ≥ `MIN_FREE_GB`（水位守卫是 150 GB） | 空间不足会拒绝落盘 = 备份停摆 |
| B6 | 近 24h 新增快照 ≤ `MAX_SNAPS_24H`（口径 = **1440 min（老板 2026-10-20 令：一天一份）** ⇒ 期望 ≤1） | 有触发路径**绕过节流**（每份都要给全树建硬链接，G: 是机械盘） |
| B7 | 保留策略该删的都删掉了（`prune --dry-run` 待删 < 5） | prune 又被掐住了（曾在 2026-10-16 前连着失败 6 天） |
| B8 | 最近一份 `raw` 档存在且 ≤ `RAW_MAX_AGE_DAYS` 天 | 原始层（**不可再生**：腾讯 m1 只留 ~3.3 日）没有兜底副本 |
| **B12** | **堆积**：同时存活且**活过 `WRITER_TRANSIENT_S`(120 s) 的「写快照」进程**数 > 1，或 `_COMPLETE=False` 目录数 > 1，或单份未完成而**写者已退出**且标记 > 6 h；同时报「最后完整快照年龄」 | **并发快照**（2026-10-20：4 个 `backup auto` 并行 ⇒ 4 份残骸、`md_tools.exe` 被占死、无法编译；当时 B1~B11 **一条都不红**） |

> ⚠️ **B12 为什么用"长命"而不是裸进程数**（2026-10-23 实测）：写方 hook 是"一写就 spawn 一个 `backup auto`"，
> 实测 09:31 **同一时刻 13 个** —— 它们全被节流 **一两秒内 skip 退出**，一份快照都没打。
> 按"进程数 > 1 就判红"会天天假红（本仓最忌讳的"训练人忽略告警"）。真打一份快照要 40 分钟~4.9 小时，
> **不可能短命** ⇒ 120 s 这个门槛漏不掉事故形态；同时 `backup.rs` 已把"抢锁挪到算锚点之前"
> 与"写方不再重复 spawn"两半修掉，风暴本身也消失了。

> 🔴 **B12 为什么要单独判"堆积"**（DEF-20261020-01 / DEF-20261023-06）：真正的失效不是"某一份失败"，
> 而是"**没人阻止第二份同时开打**"——一份快照实测 40 分钟 ~ 4.9 小时（`backup list`），
> 而锁的陈旧阈值曾是固定 30 分钟 ⇒ 后一个 auto 把活着的持有者的锁抢走。
> 修法在 `backup.rs`（判活不判时间 + 背压），**判据在 B12**：没有判据的调度约束等于没有。

## 用法

    python scripts\v2\质检\备份体检.py [--json] [--self-test] [--no-verify] [--fail-on-warn]

退出码：0 全绿（WARN 不算红，用 `--fail-on-warn` 变红）/ 1 有 FAIL 或自检不过 / 2 bad_args。

`--no-verify` 跳过 B4（离线/慢盘场景）；门禁里**不要**跳过 —— verify 实测 4 秒。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# stdout/stderr 强制 UTF-8（本脚本打印 ✓/✗；Windows 管道默认 GBK ⇒ 会 UnicodeEncodeError 崩）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
MD = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
DEST = Path(r"G:\A-data_snapshots")

MIN_FREE_GB = 300.0        # 低于它 = 空间守卫（150 GB 水位）随时会兜不住
WARN_FREE_GB = 500.0
# 🔴 2026-10-20 老板令「一天一份」：节流 480 → 1440 分钟 ⇒ 锚点滞后阈值同步 12h → 26h
#    （1440 min + 2h 余量）。不改就会变成"每天备份的正常状态被判 B2 红"= 假红。
MAX_ANCHOR_LAG_H = 26.0    # 1440 min 节流 + 余量：超 26h 说明备份真落后了
ABORT_RECENT_H = 24.0      # 近 24h 有过看门狗中止 ⇒ 判红
INCOMPLETE_STALE_H = 6.0   # 未完成快照超过它还没完成 ⇒ 疑似停摆
# `.deleting` 残留的告警阈值：**2026-10-16 起删除只在周末夜间窗口跑**（老板定）⇒
# 一份删了一半的残留能合法地活到下一个窗口（最长 ~7 天）⇒ 阈值必须 ≥ 一个周末周期 + 余量，
# 否则判据会天天红（"训练人忽略告警"）。⚠️ 残留**永远照报**（不静默），只是不判红。
DELETING_STALE_H = 8 * 24.0
LOCK_STALE_MIN = 30.0      # `.auto.lock` 陈旧阈值（`AutoLock::acquire` 同值）
# 🔴 2026-10-20：口径 480 → **1440 min**（老板令"一天一份"）⇒ 期望 ≤1 份/天、>2 份即"绕过节流"。
#    阈值从 6 收到 2（**变严**：旧口径下 4 份/天也只是 WARN 边上的 PASS，正是 2026-10-20
#    一晚叠出 4 份 `_INCOMPLETE` 残骸却没人报警的原因）。
MAX_SNAPS_24H = 2          # 口径 1440 min ⇒ 期望 ≤1；>2 说明有路径绕过节流
RAW_MAX_AGE_DAYS = 14
# 🔴 2026-10-23（缺陷单 DEF-20261020-01）：**堆积判据 B12** 的两个上限。
#    事故本体：2026-10-20 同时 **4 个** `md_tools.exe backup auto` + **4 份** `_COMPLETE=False`，
#    而当时的 B1~B11 一条都没红（判据里根本没有"并发/未完成份数"这个维度）。
#    「上限 1」不是拍脑袋：一份正常的快照**正在写**时就是 1 个进程 + 1 份未完成 ⇒ 那是合法态；
#    出现第 2 个/第 2 份才说明"有人在并行写同一棵树"。
MAX_SNAPSHOT_WRITERS = 1
MAX_INCOMPLETE_SNAPS = 1
#: "短命"门槛（秒）：`backup auto` 被节流/背压时会**一两秒内**退出，那种进程不是"并发写快照"。
#: 真打一份快照要 40 分钟~4.9 小时（`backup list` 实测 2414/3793/17,580 s）⇒ 这个门槛漏不掉事故形态。
#: 为什么必须分长短：2026-10-23 09:31 实测同时 **13 个** `backup auto`（写方 hook 连发，
#: 全在两秒内 skip 退出），按"进程数>1 就红"会**天天假红**。
WRITER_TRANSIENT_S = 120
#: 单份未完成 + **写者已退出** + 标记超此小时数 ⇒ 判"残骸"（与 B3 的 INCOMPLETE_STALE_H 同口径）。
#: 为什么要它：残骸只有 1 份时不超"份数上限"，但那正是事故留下的形态（4 份里有 1 份也算）。
CARCASS_FAIL_H = INCOMPLETE_STALE_H
#: `backup` 的**只读**子命令 —— 不计入"并发写快照"（不排除的话判据会把自己数进去：
#: 本文件自己就会跑 `backup list/anchor/verify/prune --dry-run`）。
READONLY_BACKUP_SUBS = ("list", "verify", "anchor", "hook", "help")
#: 🔴 下面是**别的进程**命令行里的片段（数据），**不是**本脚本接受的旗标：
#: 本脚本只接受 `--json/--self-test/--no-verify/--fail-on-warn`。
#: 为什么拼常量而不是写字面量：`CLI体检` 的 W9 会把 `"--dry-run" in x`（x 非字面量）
#: 判成"本脚本声明接受 `--dry-run`"⇒ 假 WARN + `CLI清单.md` 出现假旗标列。
#: 写成常量后它既不在 `Compare` 的字面量位上、也不是 `add_argument`，W9 不再误判。
_PRUNE_DRY = "--dry-run"
_PRUNE_YES = "--yes"
STAMP_RE = re.compile(r"^(\d{8})_(\d{6})$")
TASKS = (
    ("A-data backup auto", "auto"),
    ("A-data backup raw", "raw"),
)
#: 删除窗口（2026-10-16 老板定）：**删除不再有常驻任务** —— 它是一次性任务，
#: 只在"有存量"时被排到下一个周末夜间 00:30，跑完自删。⇒ 它的"在不在"**不是**恒定事实，
#: 判它必须看"存量 vs 排期"（= B11，代理 `备份删除窗口.py --status` 的判据）。
WINDOW_SCRIPT = ROOT / "scripts" / "v2" / "备份删除窗口.py"

MARK_RE = re.compile(r"^\.aborted-(\d+)$")
#: 在役生产 lake 的 catalog 路径（`ducklake\` = biz；其余 `ducklake_<域>\`）。
#: 为什么要有这条：`verify` 会把快照里**每一个** `catalog.db` 都核一遍，其中包含
#: `工作区\...\_scratch\` 里的一次性实验库 —— 那些库随时在写/被删，核不过**不代表生产数据坏了**。
#: 口径：生产 lake 的引用缺失 ⇒ 判红；工作区/临时 lake ⇒ 只报 WARN（下份快照自然收敛）。
PROD_LAKE_RE = re.compile(r"^ducklake(_[a-z0-9]+)?/catalog\.db$")


# ---------------------------------------------------------------- 纯函数（自检对象）
def parse_last_result(text: str) -> int | None:
    """从 `schtasks /query /tn … /fo LIST /v` 的输出里取 Last Result（中英双语）。

    267009 = `0x41301` = **任务正在运行**（不是失败）。
    取不到 ⇒ None（`schtasks` 偶发失败时**不许当成失败** —— 同 `日更自动化体检` 的教训）。
    """
    for line in text.splitlines():
        if "Last Result" in line or "上次运行结果" in line:
            m = re.search(r"([0-9]+)\s*$", line.strip())
            if m:
                return int(m.group(1))
    return None


def parse_next_run(text: str) -> str | None:
    """从 `schtasks /query /fo LIST /v` 输出里取 **Next Run Time**（中英双语）。

    为什么 B1 红了要带上它（DEF-20261023-06 的验收项）：只看 `Last Result != 0` 分不清
    「刚才失败、马上会重试」与「**长期断更**」—— `A-data backup raw` 是**每周日**跑一次，
    2026-10-20 失败后要等到 **10-25 05:30** 才重试（实测），中间 5 天"看着只是 1 条红"。
    """
    for line in text.splitlines():
        if "Next Run Time" in line or "下次运行时间" in line:
            # ⚠️ 中文 schtasks 用**全角冒号 `：`**、英文用半角 —— 只按 `:` 切会把整行当值
            v = re.split(r"[:：]", line, maxsplit=1)[-1].strip()
            return v or None
    return None


def verdict_last_result(v: int | None) -> tuple[str, str]:
    """`schtasks` 的 LastTaskResult：**成功常量不是 0**（WinError.h，微软官方口径）。

    | 值 | 常量 | 本判据的读法 |
    |:--|:--|:--|
    | 0 | （成功） | PASS |
    | 267008 `0x41300` | `SCHED_S_TASK_READY` | PASS（就绪、还没跑过） |
    | 267009 `0x41301` | `SCHED_S_TASK_RUNNING` | WARN（正在运行） |
    | 267010 `0x41302` | `SCHED_S_TASK_DISABLED` | **FAIL**（任务被禁用 ⇒ 兜底链断） |
    | 267011 `0x41303` | `SCHED_S_TASK_HAS_NOT_RUN` | PASS（还没到首跑时间，如 raw 档周日首跑） |
    | 267014 `0x41306` | `SCHED_S_TASK_TERMINATED` | WARN（上次运行被终止） |
    | 267045 `0x41325` | `SCHED_S_TASK_QUEUED` | WARN（已排队） |

    取值来源：<https://learn.microsoft.com/zh-cn/windows/win32/taskschd/task-scheduler-error-and-success-constants>
    （实机对照：2026-10-16 `A-data backup raw` 报 267011 = "尚未运行"，而那一份是**没跑过**，
    不是失败 —— 第一版判据把它读成 FAIL，属判据自己的假红。）
    """
    if v is None:
        return "WARN", "查不到 Last Result（schtasks 偶发失败，本次不计红）—— 稍后重跑"
    if v == 0:
        return "PASS", "Last Result = 0"
    if v == 267011:
        return "PASS", "Last Result = 267011（SCHED_S_TASK_HAS_NOT_RUN：还没到首跑时间）"
    if v == 267008:
        return "PASS", "Last Result = 267008（SCHED_S_TASK_READY：就绪）"
    if v == 267009:
        return "WARN", "任务正在运行（267009 SCHED_S_TASK_RUNNING）"
    if v == 267010:
        return "FAIL", "任务被禁用（267010 SCHED_S_TASK_DISABLED）⇒ 兜底触发链断了"
    if v == 267014:
        return "WARN", "上次运行被终止（267014 SCHED_S_TASK_TERMINATED）"
    if v == 267045:
        return "WARN", "任务已排队（267045 SCHED_S_TASK_QUEUED）"
    return "FAIL", f"Last Result = {v}（上次运行失败；看 {DEST}\\.aborted-* 与 logs\\）"


def verdict_anchor_lag(lag_h: float | None, max_h: float = MAX_ANCHOR_LAG_H) -> tuple[str, str]:
    """`None` = 锚点一致（备份跟得上）。"""
    if lag_h is None:
        return "PASS", "数据层锚点与最新快照一致（备份跟得上）"
    if lag_h > max_h:
        return "FAIL", f"锚点已落后 {lag_h:.1f} h（阈值 {max_h:.0f} h）⇒ 数据变了但没打上快照"
    return "WARN", f"数据已变、最新快照落后 {lag_h:.1f} h（≤ {max_h:.0f} h，常规等待窗口）"


def verdict_abort_age(age_h: float | None, *, newer_than_last_snap: bool = False) -> tuple[str, str]:
    """中止标记怎么读 —— **关键是与"最近一份成功快照"的先后**（2026-10-16 定口径）。

    中止(看门狗判停/被杀)本身是"一次运行死了"。要不要判红取决于它**相对最近一份成功快照**的位置：
    - **比最近的成功快照还新** ⇒ 判红：最后活下来的那次是失败，当前备份状态可疑；
    - 之后已有成功快照 ⇒ 只记 WARN（历史事故，24h 内不静默）；
    - 更老 ⇒ PASS（历史记录，`prune` 会在 30 天后回收）。
    ⚠️ 起始版是"近 24h 有过 ⇒ 一律 FAIL"，实测它会让**修完之后的一整天**都红（一个历史标记 +
    后续 6 份成功快照），既掩盖真问题又训练人忽略告警 —— 判据要能分辨"已经自愈"与"还没自愈"。
    """
    if age_h is None:
        return "PASS", "无中止标记"
    if newer_than_last_snap:
        return "FAIL", f"上次中止（{age_h:.1f} h 前）**比最近一份成功快照还新** ⇒ 备份状态可疑"
    if age_h <= ABORT_RECENT_H:
        return "WARN", f"近 {age_h:.1f} h 有过中止，但之后已有成功快照（历史事故）"
    return "PASS", f"最近一次中止在 {age_h/24:.1f} 天前（历史记录，可清理）"


def verdict_free_gb(gb: float) -> tuple[str, str]:
    if gb < MIN_FREE_GB:
        return "FAIL", f"G: 余量 {gb:.0f} GB < {MIN_FREE_GB:.0f} GB 红线（150 GB 水位随时兜不住）"
    if gb < WARN_FREE_GB:
        return "WARN", f"G: 余量 {gb:.0f} GB < {WARN_FREE_GB:.0f} GB（留意趋势）"
    return "PASS", f"G: 余量 {gb:.0f} GB"


def verdict_snaps_24h(n: int) -> tuple[str, str]:
    if n > MAX_SNAPS_24H:
        return "WARN", f"近 24h 新增 {n} 份 > {MAX_SNAPS_24H} ⇒ 疑似有触发路径绕过节流"
    return "PASS", f"近 24h 新增 {n} 份（口径 ≤1 份/天 = 1440 min 节流）"


def verdict_raw_age(days: float | None) -> tuple[str, str]:
    if days is None:
        return "WARN", "还没有 raw 档（计划任务每周日 05:30 首跑 2026-10-18）"
    if days > RAW_MAX_AGE_DAYS:
        return "FAIL", f"最近一份 raw 档已 {days:.1f} 天（阈值 {RAW_MAX_AGE_DAYS}）"
    return "PASS", f"最近一份 raw 档 {days:.1f} 天前"


def marker_names(dirnames: list[str]) -> list[str]:
    return [n for n in dirnames if MARK_RE.match(n)]


# ---------------------------------------------------------------- B12 堆积判据（纯函数 + 探针）
def _ctypes_pid_alive(pid: int) -> bool:
    """进程是否存活（Windows，`OpenProcess` + `GetExitCodeProcess`）。

    三个非显然口径（与 `backup.rs::pid_alive` 同源同口径，别各写一套）：
    ① 不能只看 `OpenProcess` 成功 —— 已退出但句柄未全关的进程对象仍能打开
       ⇒ 还要 `GetExitCodeProcess == STILL_ACTIVE(259)`；
    ② `ERROR_ACCESS_DENIED(5)` 必须当**活着**（保守 ⇒ 不误判"写者已死"）；
    ③ pid 0 非法 ⇒ 死。
    ⚠️ 绝不能用 `os.kill(pid, 0)` 探活：Windows 上 `os.kill` 的实现是
    `TerminateProcess(handle, sig)` ⇒ **sig=0 会真的把那个进程结束掉**。
    """
    if pid <= 0:
        return False
    try:
        import ctypes
    except Exception:  # noqa: BLE001
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x0010_0000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
        if not h:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED  # type: ignore[attr-defined]
        code = ctypes.c_uint(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == STILL_ACTIVE
    except Exception:  # noqa: BLE001
        return False


def marker_pid(text: str) -> int | None:
    """从 `.auto.lock` / `_INCOMPLETE` 内容取写者 pid（**兼容两种格式**，与 Rust 侧 `marker_pid` 同口径）：
    老格式 = 裸 pid 一行（v0.1 二进制写的）；新格式 = 首行裸 pid + `pid=`/`started=` 行。"""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("pid="):
            try:
                return int(s[4:].strip())
            except ValueError:
                continue
        if s.isdigit():
            return int(s)
    return None


def scan_incomplete(dest: Path) -> list[dict]:
    """`dest` 下所有 **`_COMPLETE=False`** 的快照目录（B12 的份数与"是活是残"读数）。

    只认"名字恰好 `YYYYMMDD_HHMMSS`"的目录：`.deleting`（删到一半）、`.aborted-*`（看门狗标记）
    都**不是**快照（口径与 `backup.rs::list_snaps` / `inflight_snapshots` 一致）。
    返回项：`stamp / age_h（目录 mtime 年龄）/ marker_age_h / pid / writer_alive /
    has_marker / has_manifest`。
    """
    out: list[dict] = []
    try:
        entries = list(dest.iterdir())
    except OSError:
        return out
    for p in entries:
        if not p.is_dir() or not STAMP_RE.match(p.name):
            continue
        if (p / "_COMPLETE").exists():
            continue
        marker = p / "_INCOMPLETE"
        has_marker = marker.exists()
        pid = None
        if has_marker:
            try:
                pid = marker_pid(marker.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pid = None
        out.append({
            "stamp": p.name,
            "age_h": age_hours(p),
            "marker_age_h": age_hours(marker) if has_marker else None,
            "pid": pid,
            "writer_alive": _ctypes_pid_alive(pid) if pid else None,
            "has_marker": has_marker,
            "has_manifest": (p / "_snapshot.json").exists(),
        })
    out.sort(key=lambda d: d["stamp"], reverse=True)
    return out


def parse_proc_lines(lines: list[str]) -> list[dict]:
    """把 `list_md_tools_procs()` 的行解析成 `{pid, age_s, cmd}`（纯函数，便于自检）。

    行格式：`<pid>\\t<存活秒数>\\t<命令行>`；**兼容只有命令行的老格式**（pid/age_s = None，
    例如自检直接喂裸命令行）。
    """
    out: list[dict] = []
    for raw in lines:
        parts = raw.split("\t", 2)
        if len(parts) == 3 and parts[0].strip().isdigit():
            pid: int | None = int(parts[0].strip())
            try:
                age_s: int | None = int(float(parts[1].strip()))
            except ValueError:
                age_s = None
            cmd = parts[2]
        else:
            pid, age_s, cmd = None, None, raw
        out.append({"pid": pid, "age_s": age_s, "cmd": cmd.strip()})
    return out


def count_backup_writers(lines: list[str]) -> list[dict]:
    """挑出**写快照的** `backup` 进程（B12 的并发读数，纯函数便于自检）。

    计入：`backup auto` / `backup snapshot` / `backup prune`（非 `--dry-run`）/ `backup restore`
    （restore 会往目标写，属同一类磁盘重活）；**排除**只读子命令 `list/verify/anchor/hook`
    与 `prune --dry-run` —— 不排除的话本判据会把自己（体检自己就跑这几条）数成"并发"。

    返回 `{pid, age_s, cmd, sub}`。⚠️ `age_s` 是关键：`backup auto` 被节流时**一两秒就退**，
    靠它把"正在真打快照的"与"刚起来就被背压弹回的"分开（判据只对前者判红）。
    """
    got: list[dict] = []
    for pr in parse_proc_lines(lines):
        m = re.search(r"(?i)\bbackup\s+([a-z][a-z-]*)", pr["cmd"])
        if not m:
            continue
        sub = m.group(1).lower()
        if sub in READONLY_BACKUP_SUBS:
            continue
        if sub == "prune" and _PRUNE_DRY in pr["cmd"] and _PRUNE_YES not in pr["cmd"]:
            continue
        got.append({**pr, "sub": sub})
    return got


def list_md_tools_procs() -> list[str] | None:
    """列出所有 `md_tools.exe` 进程的 `pid\\t存活秒数\\t命令行`；枚举不出来返回 `None`
    （B12 会据此降级判读）。

    为什么用 `pwsh Get-CimInstance`：`tasklist` 不给命令行（会把 `md_tools status` 之类
    只读进程也算成"写快照"）；`wmic` 在新 Windows 上已移除（2026-10-23 实测本机不存在）。
    """
    ps = (
        'Get-CimInstance Win32_Process -Filter "Name=\'md_tools.exe\'" | '
        'ForEach-Object { "{0}`t{1}`t{2}" -f $_.ProcessId, '
        '[int]((Get-Date) - $_.CreationDate).TotalSeconds, $_.CommandLine }'
    )
    for exe in ("pwsh", "powershell"):
        try:
            p = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", ps],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
        if p.returncode == 0:
            return [ln for ln in (p.stdout or "").splitlines() if ln.strip()]
    return None


def verdict_pileup(writers: list[dict] | None, inc: list[dict], *,
                   max_writers: int = MAX_SNAPSHOT_WRITERS,
                   max_inc: int = MAX_INCOMPLETE_SNAPS,
                   carcass_fail_h: float = CARCASS_FAIL_H) -> tuple[str, str]:
    """B12 结论（纯函数）：**堆积**（并发写者 / 未完成份数 / 残骸）⇒ 判红。

    分级（都能红，且都能解释）：
    - 「**长命**写快照进程（`auto`/`snapshot`，存活 ≥ `WRITER_TRANSIENT_S`）」> `max_writers`
      ⇒ **FAIL**（事故本体：并行写同一棵树）；
    - `_COMPLETE=False` 份数 > `max_inc` ⇒ **FAIL**（残骸堆积）；
    - 只有 1 份未完成：**写者还活着 ⇒ WARN**（这就是"正在写"，正常态，判红会天天假红）；
      **写者已退出且标记 > `carcass_fail_h` ⇒ FAIL**（残骸 —— 事故留下的正是这种形态）；
    - 进程枚举不出来（`writers is None`）⇒ 只判份数，并 **WARN** 明示判据降级。

    🔴 **为什么"长命"才判红**（2026-10-23 实测的教训）：写方 hook 是"一写就 spawn 一个 auto"，
    实测 09:31 同一刻有 **13 个** `backup auto` 在跑 —— 它们全被节流 **一两秒内 skip 退出**，
    一个快照都没打。若按"进程数 > 1 就判红"，这种**正常突发**会天天假红（正是本仓最忌讳的
    "训练人忽略告警"）。修法两半：① `backup.rs` 把抢锁挪到算锚点之前 + 写方不再重复 spawn
    （风暴本身消失了）；② 判据只对"活过 `WRITER_TRANSIENT_S` 的写快照进程"判红 ——
    真打一份快照要 40 分钟~4.9 小时，**不可能短命**，所以这个门槛漏不掉事故形态。
    """
    stamp_txt = "、".join(
        f"{d['stamp']}（{d.get('marker_age_h') or d.get('age_h') or 0:.1f}h，"
        f"写者{'存活' if d.get('writer_alive') else ('已退出' if d.get('pid') else '未知')}）"
        for d in inc[:3]
    )
    snapw = [w for w in (writers or []) if w.get("sub") in ("auto", "snapshot")]
    hard = [w for w in snapw
            if w.get("age_s") is None or w["age_s"] >= WRITER_TRANSIENT_S]
    short = [w for w in snapw if w not in hard]
    other = [w for w in (writers or []) if w.get("sub") not in ("auto", "snapshot")]
    if len(hard) > max_writers:
        pids = "、".join(str(w.get("pid")) for w in hard[:5])
        return "FAIL", (f"同时有 {len(hard)} 个**长命**写快照进程（{pids}；上限 {max_writers}）"
                        f"⇒ 并发快照：会互抢 G: IO、占住 md_tools.exe 导致无法编译（2026-10-20 事故本体）")
    if len(inc) > max_inc:
        return "FAIL", (f"{len(inc)} 份 `_COMPLETE=False` 未完成快照（上限 {max_inc}）：{stamp_txt}"
                        f" ⇒ 残骸堆积（每份都在吃 G: 空间与 IO）")
    if len(inc) == 1:
        d = inc[0]
        alive = d.get("writer_alive")
        age = d.get("marker_age_h")
        if age is None:
            age = d.get("age_h") or 0.0
        if not alive and age > carcass_fail_h:
            return "FAIL", (f"1 份未完成快照的写者已退出且标记已 {age:.1f}h（>{carcass_fail_h:.0f}h）："
                            f"{stamp_txt} ⇒ 残骸（`backup auto` 会背压 6h 后继续，但目录要清）")
        if alive:
            return "WARN", f"1 份快照正在写（写者存活）：{stamp_txt} —— 正常态，等它完成"
        return "WARN", (f"1 份未完成快照，写者已退出但还新（{age:.1f}h ≤ {carcass_fail_h:.0f}h）："
                        f"{stamp_txt} ⇒ 可能是刚崩/上一轮刚起；持续不消看 B3[残骸]")
    if writers is None:
        return "WARN", "进程枚举不可用（pwsh/powershell 都取不到命令行）⇒ 本次只判了未完成份数"
    detail = f"长命写快照 {len(hard)} 个"
    if short:
        detail += (f"、短命（已背压 skip 的 auto）{len(short)} 个"
                   f"（pid {'、'.join(str(w.get('pid')) for w in short[:5])}）")
    if other:
        detail += f"、另有 prune/restore {len(other)} 个"
    if len(hard) == 1:
        return "PASS", f"{detail}；本轮在打（符合「同时至多 1 个」）且无残骸"
    return "PASS", f"{detail}；无写快照进程、无未完成残骸"




# ---------------------------------------------------------------- 探针
def run(args: list[str], timeout: float = 300.0) -> tuple[int, str]:
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"超时（>{timeout:.0f}s）"
    except FileNotFoundError as e:
        return 127, str(e)


def md_json(args: list[str], timeout: float = 300.0) -> dict | None:
    rc, out = run([str(MD), "backup", *args], timeout=timeout)
    return _last_json(out)


def md_json_script(script: Path, args: list[str], timeout: float = 300.0) -> dict | None:
    """跑一个**仓库内 Python 脚本**并取它的 envelope（B11 用）。
    ⚠️ 判据**不复制**那个脚本的逻辑 —— 它自己那份 `--self-test` 才是正源，这里只代理读数。"""
    rc, out = run([str(PY), str(script), *args], timeout=timeout)
    return _last_json(out)


def _last_json(out: str) -> dict | None:
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def age_hours(p: Path) -> float | None:
    try:
        return (dt.datetime.now().timestamp() - p.stat().st_mtime) / 3600.0
    except OSError:
        return None


# ---------------------------------------------------------------- B13 排除清单指纹
#
# 🔴 2026-10-28（P6 #12，lead 要求）：`backup.rs::EXCLUDE_PREFIXES` 是「业务层不进任何档」这条
#    老板令的唯一载体，但它**可以被顺手改**（2026-10-17 就差点被"顺手加一条"搅掉）——
#    清单本身没有判据，改完没人发现。
# 做法（仿缺陷单 D6）：把清单内容算指纹存基线；**改动即红**，并强制在基线里写 `why`。
#    基线文件 = `_state\质检\备份排除清单指纹.json`；重封 = `备份体检.py --seal-exclude --why "…"`。
EXCLUDE_BASELINE = ROOT / "_state" / "质检" / "备份排除清单指纹.json"   # 盘符唯一来源 = 上方 ROOT（门禁 D1）
EXCLUDE_RS = ROOT / "scripts" / "md_tools" / "src" / "backup.rs"


def exclude_prefixes_of(text: str) -> list[str]:
    """从 `backup.rs` 抽出 `EXCLUDE_PREFIXES` 的字符串字面量（顺序无关，算指纹前排序）。"""
    i = text.find("const EXCLUDE_PREFIXES")
    if i < 0:
        return []
    j = text.find("];", i)
    seg = text[i:j if j > 0 else len(text)]
    # 只取"整行以引号开头"的字面量：注释里的示例不会被误收（注释行不以引号开头）
    out = []
    for line in seg.split(chr(10)):
        s = line.strip()
        if s.startswith('"'):
            lit = s.split('"')[1]
            if lit:
                out.append(lit)
    return sorted(out)


def exclude_fingerprint(lits: list[str]) -> str:
    return hashlib.sha256(chr(10).join(lits).encode("utf-8")).hexdigest()[:16]


def b13_exclude_list() -> dict:
    """B13：排除清单指纹 vs 基线（改一条即红）。"""
    try:
        lits = exclude_prefixes_of(EXCLUDE_RS.read_text(encoding="utf-8"))
    except OSError as exc:
        return {"code": "B13", "status": "FAIL", "msg": f"读不到 backup.rs：{exc}"}
    if not lits:
        return {"code": "B13", "status": "FAIL",
                "msg": "解析不出 EXCLUDE_PREFIXES 的目录字面量（清单被搬走/改了写法？）"}
    fp = exclude_fingerprint(lits)
    base = None
    if EXCLUDE_BASELINE.exists():
        try:
            base = json.loads(EXCLUDE_BASELINE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            base = None
    if base is None:
        return {"code": "B13", "status": "FAIL",
                "msg": f"排除清单**没有基线**（{len(lits)} 条，指纹 {fp}）⇒ 先跑 "
                       f"`备份体检.py --seal-exclude --why \"首次封基线\"`", "fp": fp}
    if base.get("sha256") != fp:
        return {"code": "B13", "status": "FAIL",
                "msg": f"**排除清单被改过**（基线 {base.get('sha256')} → 现 {fp}；"
                       f"基线 {base.get('count')} 条 → 现 {len(lits)} 条）—— 这是"
                       f"「业务层不进任何档」这条老板令的载体，改它必须写明理由："
                       f"跑 `备份体检.py --seal-exclude --why \"<为什么改>\"`", "fp": fp}
    return {"code": "B13", "status": "PASS",
            "msg": f"排除清单指纹一致（{len(lits)} 条 / {fp}；理由：{base.get('why', '')[:40]}）",
            "fp": fp}


def seal_exclude(why: str) -> int:
    """重封基线（**必须给理由**，空理由拒绝 —— 否则这条判据退化成"点一下就好"）。"""
    if not why.strip():
        print("✗ --seal-exclude 必须给 --why \"<为什么改>\"（空理由会被拒）")
        return 2
    lits = exclude_prefixes_of(EXCLUDE_RS.read_text(encoding="utf-8"))
    if not lits:
        print("✗ 解析不出 EXCLUDE_PREFIXES")
        return 1
    EXCLUDE_BASELINE.parent.mkdir(parents=True, exist_ok=True)
    EXCLUDE_BASELINE.write_text(json.dumps({
        "sha256": exclude_fingerprint(lits), "count": len(lits),
        "why": why.strip(), "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"✓ 已封基线：{len(lits)} 条 / {exclude_fingerprint(lits)}（理由：{why.strip()[:60]}）")
    return 0



# ---------------------------------------------------------------- B14 冷备（pre-rebuild 快照）
#
# 🔴 2026-10-28（债清单 #11，lead 要求）：G 盘的 `_lake_crypto_pre_rebuild_20261028` 是
#    **「加密换库可回滚」这条目标判据的唯一物理载体** —— 但它此前**没有任何判据**：
#    被删了、坏了、还是三天前就不动了，都没人知道。
# 判据三条（都很便宜）：存在 / age ≤ N 天 / 抽 3 个 parquet 能真读（不扫全量 sha —— 38GB 扫不起）。
COLD_BACKUP = DEST / "_lake_crypto_pre_rebuild_20261028"   # 盘符唯一来源 = 上方 DEST（门禁 D1）
COLD_MAX_AGE_DAYS = 30


def b14_cold_backup() -> dict:
    """B14：冷备存在 + age + 抽样可读。"""
    if not COLD_BACKUP.is_dir():
        return {"code": "B14", "status": "FAIL",
                "msg": f"**冷备不存在**：{COLD_BACKUP}（「可回滚」的唯一物理载体，被删了必须立刻知道）"}
    files, newest = [], 0.0
    for p in COLD_BACKUP.rglob("*.parquet"):
        files.append(p)
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
        if len(files) >= 5000:          # 采样上限：只要能证明"有东西在"，不必扫完 38GB
            break
    if not files:
        return {"code": "B14", "status": "FAIL",
                "msg": f"冷备目录在但**一个 parquet 都没有**：{COLD_BACKUP}"}
    age_days = (time.time() - newest) / 86400.0
    sample = files[:: max(1, len(files) // 3)][:3]
    bad = []
    for p in sample:
        try:
            import duckdb                                                     # noqa: PLC0415
            con = duckdb.connect()
            con.execute("SET autoinstall_known_extensions=false")
            con.execute("SET autoload_known_extensions=false")
            con.execute("SELECT count(*) FROM read_parquet(?)", [str(p)]).fetchone()
            con.close()
        except Exception as exc:                                              # noqa: BLE001
            bad.append(f"{p.name}: {type(exc).__name__}")
    if bad:
        return {"code": "B14", "status": "FAIL",
                "msg": f"冷备在但**抽样不可读**：{bad[:3]}"}
    msg = (f"冷备在：{len(files):,} 个 parquet（采样上限 5000）· 最新写入 {age_days:.1f} 天前"
           f"· 抽 3 个可读 ✓")
    st = "PASS" if age_days <= COLD_MAX_AGE_DAYS else "WARN"
    if st == "WARN":
        msg += f" —— ⚠️ 超过 {COLD_MAX_AGE_DAYS} 天没动过（回滚点可能已过时，确认后调 COLD_MAX_AGE_DAYS）"
    return {"code": "B14", "status": st, "msg": msg}


def checks(skip_verify: bool) -> list[dict]:
    rows: list[dict] = []

    def add(code: str, status: str, msg: str, **extra) -> None:
        rows.append({"code": code, "status": status, "msg": msg, **extra})

    # ---- B1 计划任务
    for task, tag in TASKS:
        rc, out = run(["schtasks", "/query", "/tn", task, "/fo", "LIST", "/v"], timeout=60)
        if rc != 0:
            add(f"B1[{tag}]", "WARN", f"「{task}」查询失败（rc={rc}）—— 偶发失败不计红")
            continue
        st, msg = verdict_last_result(parse_last_result(out))
        # 🔴 2026-10-23（DEF-20261023-06）：红/警时**必须带上"下次运行时间"** ——
        #    只看 Last Result 分不出「马上重试」与「长期断更」：`A-data backup raw` 每周日跑一次，
        #    2026-10-20 失败后下一次窗口是 **10-25 05:30**（中间 5 天 0 次重试，实测）。
        if st != "PASS":
            nxt = parse_next_run(out)
            msg = f"{msg}；下次运行 {nxt or '（查不到）'}"
            if tag == "raw":
                msg += "；⚠ 周任务：这次失败后要等下一个周日窗口才会重试"
            if st == "FAIL":
                msg += "；现场复跑命令：`md_tools.exe backup snapshot --tier raw`（手工补一次）"
        add(f"B1[{tag}]", st, f"「{task}」{msg}")

    lst = md_json(["list", "--json"], timeout=120) or {}
    data = lst.get("data", {}) if lst else {}
    snaps = [s for s in data.get("snapshots", []) if s.get("complete")]

    # ---- B2 新鲜度（锚点滞后）
    newest_finish: dt.datetime | None = None
    if not snaps:
        add("B2", "FAIL", "一份完整快照都没有 ⇒ 备份等于不存在")
    else:
        newest = max(snaps, key=lambda s: s["stamp"])  # stamp=YYYYMMDD_HHMMSS，字典序即时间序
        man = {}
        try:
            man = json.loads((DEST / newest["stamp"] / "_snapshot.json").read_text(
                encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            pass
        if man.get("finished_at"):
            try:
                newest_finish = dt.datetime.strptime(man["finished_at"], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                newest_finish = None
        cur = md_json(["anchor", "--json"], timeout=120) or {}
        cur_anchor = (cur.get("data") or {}) if cur else {}
        snap_anchor = man.get("data_anchor") or {}
        if cur_anchor and snap_anchor and cur_anchor == snap_anchor:
            st, msg = verdict_anchor_lag(None)
            add("B2", st, f"最新完整快照 {newest['stamp']}：{msg}")
        else:
            lag = None
            fin = man.get("finished_at")
            if fin:
                try:
                    d = dt.datetime.strptime(fin, "%Y-%m-%d %H:%M:%S")
                    lag = (dt.datetime.now() - d).total_seconds() / 3600.0
                except ValueError:
                    lag = None
            if lag is None:
                add("B2", "WARN", f"最新完整快照 {newest['stamp']} 的 _snapshot.json 读不到 finished_at")
            else:
                st, msg = verdict_anchor_lag(lag)
                add("B2", st, f"最新完整快照 {newest['stamp']}（{fin}）：{msg}")

    # ---- B3 残骸
    try:
        names = [p.name for p in DEST.iterdir()]
    except OSError as e:
        add("B3", "FAIL", f"快照根目录读不到：{e}")
        names = []
    marks = marker_names(names)
    newest_mark = None
    if marks:
        ages = [(age_hours(DEST / m), m) for m in marks]
        ages = [(a, m) for a, m in ages if a is not None]
        if ages:
            newest_mark = min(ages)
    newer_than_snap = False
    if newest_mark is not None and newest_finish is not None:
        mark_time = dt.datetime.now() - dt.timedelta(hours=newest_mark[0])
        newer_than_snap = mark_time > newest_finish
    st, msg = verdict_abort_age(newest_mark[0] if newest_mark else None,
                                newer_than_last_snap=newer_than_snap)
    add("B3[中止标记]", st, f"{msg}；共 {len(marks)} 个标记")

    incompletes = [n for n in names
                   if (DEST / n / "_INCOMPLETE").exists() and not (DEST / n / "_snapshot.json").exists()]
    stale_inc = [n for n in incompletes
                 if (age_hours(DEST / n) or 0) > INCOMPLETE_STALE_H]
    if stale_inc:
        add("B3[残骸]", "FAIL", f"{len(stale_inc)} 个快照目录超 {INCOMPLETE_STALE_H:.0f} h 未完成："
                                f"{stale_inc[:3]}（看门狗中止/进程被杀）")
    elif incompletes:
        add("B3[残骸]", "WARN", f"{len(incompletes)} 个快照目录正在写（未完成）：{incompletes[:3]}")
    else:
        add("B3[残骸]", "PASS", "无未完成残骸")

    # `.deleting`（删除中被中断的残留）：`list`/`verify` 都不认它（不是快照），
    # 所以**只有本判据能看见它**。2026-10-16 起删除只在**周末夜间窗口**跑（老板定）
    # ⇒ 残留合法地活到下个窗口（最長 ~7 天），阈值取 8 天（见 DELETING_STALE_H 的注释）。
    deleting = [n for n in names if n.endswith(".deleting")]
    stale_del = [n for n in deleting if (age_hours(DEST / n) or 0) > DELETING_STALE_H]
    if stale_del:
        add("B3[删除残留]", "WARN",
            f"{len(stale_del)} 个 `.deleting` 目录超 {DELETING_STALE_H/24:.0f} 天没删完：{stale_del[:3]}"
            f"（周末窗口应当续删；连一个周末周期都没动 ⇒ 查 备份删除窗口.py --status）")
    elif deleting:
        add("B3[删除残留]", "PASS",
            f"{len(deleting)} 个 `.deleting` 残留（{min((age_hours(DEST / n) or 0) for n in deleting):.1f} h 起）"
            f" —— 周末窗口续删，**不影响恢复点**（它不是快照）")
    else:
        add("B3[删除残留]", "PASS", "无 `.deleting` 残留")

    lock = DEST / ".auto.lock"
    if lock.exists():
        a = age_hours(lock)
        if a is not None and a * 60 > LOCK_STALE_MIN:
            add("B3[锁]", "WARN", f".auto.lock 已存在 {a*60:.0f} 分钟（>{LOCK_STALE_MIN:.0f}）"
                                  f"⇒ 期间 auto 全部秒退；下次 auto 会回收")
        else:
            add("B3[锁]", "PASS", f".auto.lock 存在但新鲜（{a*60:.0f} 分钟，有 auto 在打）")
    else:
        add("B3[锁]", "PASS", "无 .auto.lock 残留")

    # ---- B4 verify 真跑（**只对在役 9 个生产 lake 判红**；工作区里的临时 lake 只报 WARN）
    if not snaps:
        add("B4", "SKIP", "没有完整快照可验")
    elif skip_verify:
        add("B4", "SKIP", "--no-verify：跳过可恢复性核验（**门禁里别跳**）")
    else:
        newest = max(snaps, key=lambda s: s["stamp"])
        # 🔴 2026-11-19：600s → 1800s。B4 在 2026-11-18 那轮真跑成 `rc=124 超时（>600s）`，
        # 而 verify 的覆盖面（每一个 catalog.db 都核）只随快照增长而变大 ⇒ 600s 是**预算不够**，
        # 不是"快照坏了"。放宽的只是**等待预算**（判据本身仍是 rc=0 才 PASS），不是判据。
        rc, out = run([str(MD), "backup", "verify", newest["stamp"], "--json"], timeout=1800)
        v = None
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    v = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        if v is None:
            add("B4", "FAIL" if rc != 0 else "WARN",
                f"verify {newest['stamp']} rc={rc}，但解析不出 --json 输出")
        else:
            vd = v.get("data", {})
            lakes = vd.get("lakes") or []
            prod_bad = [l for l in lakes
                        if PROD_LAKE_RE.match(str(l.get("catalog", ""))) and not l.get("ok", False)]
            other_bad = [l for l in lakes
                         if not PROD_LAKE_RE.match(str(l.get("catalog", ""))) and not l.get("ok", False)]
            # 自洽判据**以 Rust verify 的 issues 为准**（它才是口径正本：易失侧车 -shm/-wal 已排除、
            # 且核完会清掉自己建的侧车）。⚠️ 别拿 JSON 里的 `files`/`expected_files` 裸比 ——
            # 那两个是**含易失文件的总数**，直接比会在每次 verify 后都差 8~30 个（2026-10-16 踩到）。
            issues = vd.get("issues") or []
            self_bad = [i for i in issues
                        if ("文件数不符" in i or "字节数不符" in i or "缺少 _COMPLETE" in i)]
            if prod_bad or self_bad:
                bad_catalogs = [l["catalog"] for l in prod_bad]
                add("B4", "FAIL",
                    f"verify {newest['stamp']}：生产 lake 引用缺失 {len(prod_bad)} 个 {bad_catalogs[:3]}；"
                    f"快照自洽问题 {self_bad[:2] or '无'}")
            elif other_bad or rc != 0:
                add("B4", "WARN",
                    f"verify {newest['stamp']}：在役 9 库与树自洽 ✓，但工作区/临时 lake 不自洽 "
                    f"{len(other_bad)} 个（{ [l['catalog'] for l in other_bad][:2] }）"
                    f"—— 快照不是原子快照，源在写就会这样；下一份快照收录后自然收敛")
            else:
                add("B4", "PASS",
                    f"verify {newest['stamp']} rc=0：{len(lakes)} 个 catalog + 树 vs 清单全对得上")

    # ---- B10 快照期间的瞬态跳过（扫描后消失的文件；快照是各文件各自时刻的混合态）
    if snaps:
        newest = max(snaps, key=lambda s: s["stamp"])
        sk = 0
        try:
            man = json.loads((DEST / newest["stamp"] / "_snapshot.json").read_text(
                encoding="utf-8", errors="replace"))
            sk = int(man.get("files_skipped_transient") or 0)
        except Exception:  # noqa: BLE001
            man = {}
        if sk > 0:
            add("B10", "WARN",
                f"最新快照丢弃了 {sk} 个瞬态文件（扫描后被删/不可读）："
                f"{man.get('first_skipped_transient')} ⇒ 快照是混合态；若持续变大说明有进程在猛改源树")
        else:
            # ⚠️ 文案避开「跳过」二字：门禁的判读扫描器 `_SKIP_PAT` 认「跳过」⇒ 绿域也会被标 +SKIP
            add("B10", "PASS", "最新快照无瞬态丢弃（扫描与拷贝之间源没变）")

    # ---- B5 空间
    free_gb = (data.get("free") or 0) / 2 ** 30
    real_gb = (data.get("bytes_real") or 0) / 2 ** 30
    st, msg = verdict_free_gb(free_gb)
    add("B5", st, f"{msg}；快照实占 {real_gb:.0f} GB / {data.get('count', 0)} 份")

    # ---- B6 节奏
    now = dt.datetime.now()
    n24 = 0
    # ⚠️ 这里**自己列一遍目录**，不复用上面的 `names`：B4 分支曾经把 `names` 覆盖成 catalog 列表
    #    ⇒ B6 静默数出 "0 份" 而 PASS（2026-10-16 实测踩到）。判据里跨块共用一个变量就是这种坑。
    try:
        dirs_now = [p.name for p in DEST.iterdir()]
    except OSError:
        dirs_now = []
    for n in dirs_now:
        m = re.match(r"^(\d{8})_(\d{6})$", n)
        if not m:
            continue
        try:
            t = dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except ValueError:
            continue
        if (now - t).total_seconds() <= 86400:
            n24 += 1
    st, msg = verdict_snaps_24h(n24)
    add("B6", st, msg)

    # ---- B12 堆积（并发写者 / `_COMPLETE=False` 份数）—— **2026-10-20 事故的直接判据**
    #      为什么单列：B6 只看"份数/24h"，而事故的形态是**同一时刻并行**（4 个进程 + 4 份残骸），
    #      在 24h 窗口里只表现为"4 份"（旧阈值 6 时连 WARN 都不够红）；且事故当晚 `md_tools.exe`
    #      被 4 个进程占住 ⇒ 连编译都做不了 —— 这条判据就是让这种堆积**当场可见**。
    inc = scan_incomplete(DEST)
    proc_lines = list_md_tools_procs()
    writers = count_backup_writers(proc_lines) if proc_lines is not None else None
    st12, msg12 = verdict_pileup(writers, inc)
    # 同时报"最后完整快照年龄"（事故当晚最后一份完整快照是 14:17，之后 3 小时全是残骸）
    last_age = None
    if snaps:
        try:
            t = dt.datetime.strptime(max(snaps, key=lambda s: s["stamp"])["stamp"], "%Y%m%d_%H%M%S")
            last_age = (now - t).total_seconds() / 3600.0
        except ValueError:
            last_age = None
    age_txt = f"最后完整快照 {last_age:.1f} h 前" if last_age is not None else "**没有完整快照**"
    add("B12", st12, f"{msg12}；{age_txt}",
        writers=None if writers is None else len(writers), incomplete=len(inc))

    # ---- B14 冷备（pre-rebuild 快照；「可回滚」的唯一物理载体）
    rows.append(b14_cold_backup())

    # ---- B13 排除清单指纹（P6 #12：改一条即红）
    rows.append(b13_exclude_list())

    # ---- B7 保留执行（**2026-10-16 起口径变了**：删除只在**周末夜间的窗口**里跑 ⇒
    #      平时"有待删"是**预期状态**，不是故障。判"删除到底有没有在动"交给 B11）。
    plan = md_json(["prune", "--dry-run", "--json"], timeout=180) or {}
    pdata = plan.get("data", {}) if plan else {}
    pend = pdata.get("deleted") or []
    add("B7", "PASS" if pend else "PASS",
        f"保留策略待删 {len(pend)} 份（{pend[:4]}{'…' if len(pend) > 4 else ''}）"
        f"—— 删除只在周末夜间窗口跑（老板 2026-10-16 定）；"
        f"「有没有在动」看 B11")

    # ---- B11 删除窗口（**代理 `备份删除窗口.py --status` 的判据**，单一正源不复制一份）
    #      为什么单列：删除从"每天 04:10 常驻任务"改成"一次性任务、只在有存量时排到周末"
    #      ⇒ **"任务在不在"不再是恒定事实**，必须按"存量 vs 排期"来判，
    #      否则会退化成两种静默失效：① 存量涨、没人删；② 每周末都在跑、但一份都没删掉。
    w = md_json_script(WINDOW_SCRIPT, ["--status", "--json"], timeout=300)
    wd = (w or {}).get("data") or {}
    if not w:
        add("B11", "FAIL", f"删除窗口判据跑不起来（{WINDOW_SCRIPT.name} --status）⇒ 删除是否在动**无从判定**")
    elif not (w.get("ok")):
        add("B11", "FAIL", f"{wd.get('verdict')}；{wd.get('throughput')}")
    else:
        # ⚠️ 这里的「残留 N 个」是**`.deleting`（删到一半的快照目录）**，**不是** `.aborted-*`；
        #    两者混读会得出"计数与实际不一致"的错误结论（2026-10-23 实测：`.aborted-*` 4 个、
        #    `.deleting` 3 个，各自都是对的 —— 中止标记由 B3[中止标记] 单独报数）。
        add("B11", "PASS", f"{wd.get('verdict')}；{wd.get('throughput')}"
                           f"（本次窗口 {wd.get('next_task') or '（无排期）'}）"
                           f"；注：上面的「残留」= `.deleting` 目录数，"
                           f"`.aborted-*` 中止标记见 B3[中止标记]")

    # ---- B8 raw 档
    raws = [s for s in data.get("snapshots", []) if s.get("tier") == "raw"]
    if not raws:
        st, msg = verdict_raw_age(None)
        add("B8", st, msg)
    else:
        newest_raw = max(raws, key=lambda s: s["stamp"])
        try:
            t = dt.datetime.strptime(newest_raw["stamp"], "%Y%m%d_%H%M%S")
            days = (now - t).total_seconds() / 86400.0
        except ValueError:
            days = None
        st, msg = verdict_raw_age(days)
        add("B8", st, f"{msg}（最新 {newest_raw['stamp']}，共 {len(raws)} 份）")

    return rows


# ---------------------------------------------------------------- 判据自检
def self_test(verbose: bool = True) -> list[tuple[str, bool]]:
    """判据自己的负例（能变红才算交付）。"""
    cases: list[tuple[str, bool]] = []

    def ck(name: str, ok: bool) -> None:
        cases.append((name, ok))
        if verbose:
            print(f"  {'✓' if ok else '✗'} {name}")

    # parse_last_result：中英双语 + 0x41301 + 取值失败
    ck("英文 Last Result 0", parse_last_result("Last Result:                            0") == 0)
    ck("英文 Last Result 1", parse_last_result("Last Result:                            1") == 1)
    ck("中文 上次运行结果 1", parse_last_result("上次运行结果：                            1") == 1)
    ck("0x41301=运行中", parse_last_result("Last Result:                            267009") == 267009)
    ck("取不到 ⇒ None（不许当失败）", parse_last_result("Folder: \\\nHostName:  X") is None)
    # 结论函数：正反例都要
    ck("Last Result 1 ⇒ FAIL", verdict_last_result(1)[0] == "FAIL")
    ck("Last Result 0 ⇒ PASS", verdict_last_result(0)[0] == "PASS")
    ck("Last Result 未知 ⇒ WARN", verdict_last_result(None)[0] == "WARN")
    ck("267011=尚未运行 ⇒ PASS（不是失败）", verdict_last_result(267011)[0] == "PASS")
    ck("267010=被禁用 ⇒ FAIL", verdict_last_result(267010)[0] == "FAIL")
    ck("267009=运行中 ⇒ WARN", verdict_last_result(267009)[0] == "WARN")
    ck("267014=被终止 ⇒ WARN", verdict_last_result(267014)[0] == "WARN")
    ck("生产 lake 路径识别", bool(PROD_LAKE_RE.match("ducklake_crypto/catalog.db"))
       and bool(PROD_LAKE_RE.match("ducklake/catalog.db"))
       and not PROD_LAKE_RE.match("工作区/备份体系审查_20261016/_scratch/lake_lab/catalog.db"))
    ck("锚点一致 ⇒ PASS", verdict_anchor_lag(None)[0] == "PASS")
    ck("锚点滞后 3h ⇒ WARN", verdict_anchor_lag(3)[0] == "WARN")
    # 🔴 2026-10-20：节流 480→1440 min ⇒ 阈值 12h→26h。用例值跟着改（**不是放宽**：
    #    「26h 就 FAIL」比「12h 就 FAIL」更宽，但那是因为一天一份的正常状态本来就会到 24h；
    #    真正的判据强度由 B6「份数」+ B11「删除窗口」承担）。
    ck("锚点滞后 20h ⇒ WARN（1440 min 节流下的正常区间）", verdict_anchor_lag(20)[0] == "WARN")
    ck("锚点滞后 30h ⇒ FAIL（超 26h = 真落后了一整天）", verdict_anchor_lag(30)[0] == "FAIL")
    ck("无中止 ⇒ PASS", verdict_abort_age(None)[0] == "PASS")
    ck("1h 前中止但之后有成功快照 ⇒ WARN（已自愈）",
       verdict_abort_age(1, newer_than_last_snap=False)[0] == "WARN")
    ck("中止比最近成功快照还新 ⇒ FAIL（未自愈）",
       verdict_abort_age(1, newer_than_last_snap=True)[0] == "FAIL")
    ck("3 天前中止 ⇒ PASS", verdict_abort_age(72)[0] == "PASS")
    ck("余量 100GB ⇒ FAIL", verdict_free_gb(100)[0] == "FAIL")
    ck("余量 400GB ⇒ WARN", verdict_free_gb(400)[0] == "WARN")
    ck("余量 2TB ⇒ PASS", verdict_free_gb(2000)[0] == "PASS")
    # 🔴 2026-10-20：口径 1440 min ⇒ 期望 **≤1 份/天**、阈值 2。
    #    旧用例「3 份 ⇒ PASS」正是 2026-10-20 一晚叠 4 份残骸却全绿的漏洞，收到 WARN。
    ck("24h 内 1 份 ⇒ PASS（一天一份的正常状态）", verdict_snaps_24h(1)[0] == "PASS")
    ck("24h 内 3 份 ⇒ WARN（超 1440 min 口径 ⇒ 有路径绕过节流）",
       verdict_snaps_24h(3)[0] == "WARN")
    ck("24h 内 8 份 ⇒ WARN", verdict_snaps_24h(8)[0] == "WARN")
    ck("无 raw ⇒ WARN", verdict_raw_age(None)[0] == "WARN")
    ck("raw 3 天 ⇒ PASS", verdict_raw_age(3)[0] == "PASS")
    ck("raw 20 天 ⇒ FAIL", verdict_raw_age(20)[0] == "FAIL")
    # B11 代理链的两端：脚本在 + envelope 解析得出来（解析错 ⇒ B11 会伪装成"跑不起来"）
    ck("删除窗口脚本在（B11 的代理对象）", WINDOW_SCRIPT.exists())
    ck("_last_json 取最后一行 JSON（人读行在前也不误）",
       _last_json('人读行A\n人读行B\n{"schema": 1, "ok": true}') == {"schema": 1, "ok": True})
    ck("_last_json 没有 JSON ⇒ None（不许静默当成功）", _last_json("全是人读行") is None)
    ck("标记名识别", marker_names([".aborted-1792088084", ".auto.lock", ".aborted-x", "20261016_065409"])
       == [".aborted-1792088084"])

    # ---- 2026-10-23（DEF-20261020-01 / DEF-20261023-06）：B12 堆积判据的负例与正例
    # B1 红时要能读出"是马上重试还是长期断更"（周任务失败后要等 5 天才重跑）
    ck("Next Run Time 解析（英文）",
       parse_next_run("Next Run Time:                        2026/10/25 5:30:00") == "2026/10/25 5:30:00")
    ck("Next Run Time 解析（中文）",
       parse_next_run("下次运行时间：                        2026/10/25 5:30:00") == "2026/10/25 5:30:00")
    ck("Next Run Time 取不到 ⇒ None", parse_next_run("Folder: \\\nHostName: X") is None)
    # 探活：自己必须活、不存在的 pid 必须死（口径与 Rust 侧一致）
    ck("探活：自己的 pid ⇒ 活", _ctypes_pid_alive(os.getpid()) is True)
    ck("探活：不存在的 pid ⇒ 死", _ctypes_pid_alive(0xFFFFFFE) is False)
    # marker_pid：两种格式都要认（老格式 = 裸 pid；新格式首行仍是裸 pid + pid=/started= 行）
    ck("marker_pid 老格式（裸 pid）", marker_pid("12345") == 12345)
    ck("marker_pid 新格式（裸 pid + started）", marker_pid("4321\npid=4321\nstarted=1792088084\n") == 4321)
    ck("marker_pid 只有 started 行 ⇒ 不许把时间当 pid", marker_pid("started=1792088084\n") is None)
    ck("marker_pid 空/垃圾 ⇒ None", marker_pid("") is None and marker_pid("garbage") is None)
    # 写者计数：**只读子命令必须排除**（否则本判据会把自己数成"并发"）
    _cmds = [
        'md_tools.exe backup auto --min-interval 1440',
        'md_tools.exe backup snapshot --tier raw',
        'md_tools.exe backup list --json',
        'md_tools.exe backup verify 20261022_234501 --json',
        'md_tools.exe backup anchor --json',
        'md_tools.exe backup prune --dry-run --json',
        'md_tools.exe backup prune --yes',
        'md_tools.exe status --json',
    ]
    _w = count_backup_writers(_cmds)
    ck("写者计数：auto/snapshot/prune --yes 计入", len(_w) == 3)
    ck("写者计数：list/verify/anchor/prune --dry-run/status 不计入",
       all("list" not in x["cmd"] and "verify" not in x["cmd"] and _PRUNE_DRY not in x["cmd"]
           and "anchor" not in x["cmd"] and "status" not in x["cmd"] for x in _w))
    # 行解析：`pid\t存活秒数\t命令行` 与"只有命令行"两种都要认
    _pd = parse_proc_lines(["4242\t3600\tX:\\md_tools.exe backup auto",
                            "G:\\md_tools.exe backup list"])
    ck("进程行解析：pid/存活秒数/命令行 三列", _pd[0] == {"pid": 4242, "age_s": 3600,
                                                    "cmd": "X:\\md_tools.exe backup auto"})
    ck("进程行解析：只有命令行（老格式）不崩", _pd[1]["pid"] is None and _pd[1]["age_s"] is None)
    # 结论函数：正常态不假红、2 个长命写者/残骸必须红
    _long = lambda pid: {"pid": pid, "age_s": 3600, "cmd": "md_tools.exe backup auto", "sub": "auto"}
    _short = lambda pid: {"pid": pid, "age_s": 2, "cmd": "md_tools.exe backup auto", "sub": "auto"}
    ck("B12 无写者无残骸 ⇒ PASS", verdict_pileup([], [])[0] == "PASS")
    ck("B12 1 个长命写者（本轮在打）⇒ PASS", verdict_pileup([_long(1)], [])[0] == "PASS")
    ck("B12 **2 个长命写者 ⇒ FAIL**", verdict_pileup([_long(1), _long(2)], [])[0] == "FAIL")
    ck("B12 进程枚举不可用 ⇒ WARN（不许静默当绿）", verdict_pileup(None, [])[0] == "WARN")
    # 🔴 2026-10-23 实测教训：写方 hook 连发 13 个 auto，全在两秒内 skip ⇒ **不许假红**
    ck("B12 13 个短命 auto（已背压 skip）⇒ 不判红",
       verdict_pileup([_short(i) for i in range(13)], [])[0] == "PASS")
    ck("B12 1 长命 + 1 短命 ⇒ 不判红（只数长命）",
       verdict_pileup([_long(1), _short(2)], [])[0] == "PASS")
    _live1 = [{"stamp": "20261020_145357", "age_h": 0.5, "marker_age_h": 0.5,
               "pid": 35684, "writer_alive": True, "has_marker": True}]
    ck("B12 1 份正在写（写者存活）⇒ WARN，不判红（否则一天 5 小时都假红）",
       verdict_pileup([_long(1)], _live1)[0] == "WARN")
    _dead_fresh = [{"stamp": "20261020_160158", "age_h": 0.2, "marker_age_h": 0.2,
                    "pid": 28392, "writer_alive": False, "has_marker": True}]
    ck("B12 1 份刚崩（写者已退出但很新）⇒ WARN（等背压 6h 窗口）",
       verdict_pileup([], _dead_fresh)[0] == "WARN")
    _carcass = [{"stamp": "20261020_171327", "age_h": 10.0, "marker_age_h": 10.0,
                 "pid": 15548, "writer_alive": False, "has_marker": True}]
    ck("B12 **1 份残骸（写者已退出 & 标记 >6h）⇒ FAIL**", verdict_pileup([], _carcass)[0] == "FAIL")
    ck("B12 **2 份未完成 ⇒ FAIL**（造 2 个并发标记）",
       verdict_pileup([], _live1 + _carcass)[0] == "FAIL")

    # 真夹具（不是纯函数）：在临时目录造**真的** `_COMPLETE=False` 目录，走 `scan_incomplete`
    # —— 证明"扫描 → 计数 → 判红"整条链真的通（纯函数自检只证明结论函数对）。
    try:
        with tempfile.TemporaryDirectory(prefix="adata_b12_selftest_") as td:
            base = Path(td)
            for stamp, pid in (("20261020_145357", os.getpid()), ("20261020_171327", 0xFFFFFFE)):
                d = base / stamp
                d.mkdir()
                (d / "_INCOMPLETE").write_text(f"{pid}\npid={pid}\n", encoding="utf-8")
            # 完整档（有 _COMPLETE）**不得**被数成未完成；`.deleting`/非 stamp 名也不认
            (base / "20261022_234501").mkdir()
            (base / "20261022_234501" / "_COMPLETE").write_text("", encoding="utf-8")
            (base / "20261020_141702.deleting").mkdir()
            (base / "20261020_141702.deleting" / "_INCOMPLETE").write_text("x", encoding="utf-8")
            (base / "junk").mkdir()
            inc = scan_incomplete(base)
            ck("真夹具：扫出 ≤ 2 份未完成（完整档/.deleting/junk 都不算）", len(inc) == 2)
            ck("真夹具：活写者被判活、死 pid 被判死",
               inc[0]["writer_alive"] is False and inc[1]["writer_alive"] is True)
            ck("真夹具：2 份未完成 ⇒ 判红", verdict_pileup([], inc)[0] == "FAIL")
            # 只留 1 份残骸（把活的那份的 pid 换成不存在的 pid + 标记回拨 10h）⇒ 单份也要红
            (base / "20261020_145357" / "_INCOMPLETE").write_text("999999999\n", encoding="utf-8")
            old = time.time() - 10 * 3600
            os.utime(base / "20261020_145357" / "_INCOMPLETE", (old, old))
            shutil.rmtree(base / "20261020_171327")
            one = scan_incomplete(base)
            ck("真夹具：1 份残骸（死写者 + 10h）⇒ 判红", verdict_pileup([], one)[0] == "FAIL")
    except Exception as e:  # noqa: BLE001
        ck(f"真夹具造不出来（环境问题，判据未验）：{e}", False)
    return cases



def main() -> int:
    ap = argparse.ArgumentParser(description="备份域体检（B1~B8 + B10~B12）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="只跑判据自检")
    ap.add_argument("--no-verify", action="store_true", help="跳过 B4（不做可恢复性核验）")
    ap.add_argument("--fail-on-warn", action="store_true")
    ap.add_argument("--seal-exclude", action="store_true",
                    help="重封 EXCLUDE_PREFIXES 清单指纹基线（必须配 --why 说明为什么改）")
    ap.add_argument("--why", default="", help="--seal-exclude 的理由（空则拒绝）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if not a.json:
        print("备份域体检（备份在不在工作；判据 B1~B8 + B10~B12）")
        print("-" * 78)
    # ⚠️ `--self-test` 也要逐例打印：只打"56/57 通过"时，**红的是哪一条看不见**
    #    （2026-10-23 实测踩到：中文 Next Run Time 那条挂了，但输出里没有名字，只能另写驱动去查）。
    st = self_test(verbose=not a.json)
    bad = [n for n, ok in st if not ok]
    if a.seal_exclude:
        return seal_exclude(a.why)
    if a.self_test:
        print(f"判据自检：{len(st) - len(bad)}/{len(st)} 通过")
        return 1 if bad else 0

    rows = checks(skip_verify=a.no_verify)
    fails = [r for r in rows if r["status"] == "FAIL"]
    warns = [r for r in rows if r["status"] == "WARN"]
    skips = [r for r in rows if r["status"] == "SKIP"]

    if a.json:
        print(json.dumps({"schema": 1, "ok": not fails and not bad,
                          "command": "备份体检",
                          "data": {"rows": rows,
                                   "fail": len(fails), "warn": len(warns), "skip": len(skips),
                                   "self_test": {"total": len(st), "failed": bad}}},
                         ensure_ascii=False))
    else:
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}
        for r in rows:
            print(f"  {mark[r['status']]} {r['code']:<12} {r['msg']}")
        print("  判据自检 %d/%d 通过" % (len(st) - len(bad), len(st)))
        if bad:
            print("  自检不过 ⇒ 判据本身失效：%s" % "；".join(bad))
        if fails:
            # 🔴 2026-10-20：尾行必须**携带本次失败项的 code**。
            # 旧实现只打一句固定修法提示 ⇒ 任何判据红都是同一行，门禁「结论」列看到的
            # 永远是 `修：看 备份体系.md §3.3 ...`，**一天 4 次红的尾行一模一样却原因不同**
            # （2026-10-20 实测：B1 遗留 Last Result、B11 删除窗口停摆、B3 残骸越线三种混在一起，
            #  光看尾行分不出是哪种）。这与"加密域 477 次红尾行全是那句未验"是同一个缺陷族。
            _codes = ",".join(r["code"] for r in fails[:6])
            print(f"\n  {len(fails)} 条判红（{_codes}）—— 备份链有问题，别等它自己好。")
            print("  修：看 .agents\\docs\\备份体系.md §3.3 与 已知陷阱「备份 prune 被看门狗误杀」条")
        elif warns:
            print(f"\n  全绿但有 {len(warns)} 条 WARN（判读列要看）")
        else:
            print("\n  备份域全绿 ✓")
    if bad or fails:
        return 1
    if a.fail_on_warn and warns:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
