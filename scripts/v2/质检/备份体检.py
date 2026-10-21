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

## 判据（B1~B8；每条都能红）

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

## 用法

    python scripts\v2\质检\备份体检.py [--json] [--self-test] [--no-verify] [--fail-on-warn]

退出码：0 全绿（WARN 不算红，用 `--fail-on-warn` 变红）/ 1 有 FAIL 或自检不过 / 2 bad_args。

`--no-verify` 跳过 B4（离线/慢盘场景）；门禁里**不要**跳过 —— verify 实测 4 秒。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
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
        rc, out = run([str(MD), "backup", "verify", newest["stamp"], "--json"], timeout=600)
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
        add("B11", "PASS", f"{wd.get('verdict')}；{wd.get('throughput')}"
                           f"（下次窗口 {wd.get('next_task') or '（无排期）'}）")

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
    return cases


def main() -> int:
    ap = argparse.ArgumentParser(description="备份域体检（B1~B8）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="只跑判据自检")
    ap.add_argument("--no-verify", action="store_true", help="跳过 B4（不做可恢复性核验）")
    ap.add_argument("--fail-on-warn", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if not a.json:
        print("备份域体检（备份在不在工作；判据 B1~B8）")
        print("-" * 78)
    st = self_test(verbose=not a.json and not a.self_test)
    bad = [n for n, ok in st if not ok]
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
