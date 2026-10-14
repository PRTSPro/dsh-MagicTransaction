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
  · `deps` 里的任一步失败 ⇒ 本步 **skipped**（不跑），但**独立分支继续**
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
退出码：0 全成功 / 1 有失败或超时 / 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(r"E:\A-data")
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
MDT = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe")
STRAT = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe")
STATE = ROOT / "_state" / "日更"
LOCK = STATE / ".mech.lock"          # 写锁（硬约束 4：同一时刻只能有一个机械层在写库）

# ══════════════════════════════════════════════════════════════════════════════
# 编排总表（2026-10-14 老板定："统一好、安排好"）
#
# 设计原则：**编排器 = 唯一入口**（命令与依赖链统一在一处，避免"5 个地方各写一套"）；
#           **调度按触发条件分散**（Windows 计划任务跑机械式，DSH 定时任务跑判断类）。
#
#   时间            载体   任务                phase          内容
#   ─────────────  ─────  ─────────────────  ─────────────  ────────────────────────────
#   每 30 分钟       Win    A-data review ingest  —            回看归档（既有）
#   每 60 分钟       Win    A-data backup auto    —            锚点自动备份（既有）
#   17:00 工作日     Win    A-data 日更机械        main         ①~⑨b：A股/指数/加密/ETF/财务/公告/快照
#   17:40 工作日     Win    A-data 期货机械        futures      期货日更 → 期货质检 → 原始层质检
#   22:40 每日       Win    A-data 研报机械        research     研报日更(--补漏) → 汇总 → 质检
#   03:30 每日       Win    A-data 原始层补拉      rawbackfill  补拉原始层 → 原始层质检
#   月度首个交易日    DSH    A-data 月度池刷新      pools        池库体检 → 刷 5 个真时点月度池 → 复核
#   18:30 工作日     DSH    A-data 每日质检        —            读机械台账 → T1~T10/健康/门禁全量 → 主动筛查
#   22:30 每日       DSH    A-data 夜间质检复核    —            复核机械层遗漏 + 长期红处置 + 报告
#
# 判据：`scripts\v2\质检\日更自动化体检.py`（核任务在挂 + 载体覆盖配方步骤 + 关键参数）；
#       `%PY% scripts\v2\日更机械.py --plan` 打印本表实况（读 schtasks + schedule.json）。
# ══════════════════════════════════════════════════════════════════════════════
PHASES = ("main", "crypto", "futures", "research", "rawbackfill", "pools")

sys.path.insert(0, str(ROOT / "scripts" / "v2"))


def latest_fact_day() -> str:
    """事实层最新交易日（YYYYMMDD）—— 机械层所有 `--date` 都用它，不用"今天"。

    ⚠️ 为什么不用自然日：非交易日跑日更会拿到空切片 ⇒ `build-biz` 报 rejected，
    把"今天放假"误报成失败。事实层最新日才是"这一轮要处理到哪天"的真话。
    """
    base = ROOT / "parquet_v2" / "1min"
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
    "分钟腾讯日更.py", "日切片落地.py", "复权因子xdxr.py", "派生频率落地.py",
    "加密日更.py", "ETF日更.py", "指数日线腾讯.py", "公告日更.py", "公告事件派生.py",
    "财务免费源日更.py", "财务指标工厂.py", "财务时点事件落地.py",
    "build-biz", "build-ind",
)

#: 只在**特定子命令**下才是写方的（子串匹配整条命令行）——
#: `backup auto`/`snapshot`/`list`/`verify`/`prune`/`anchor` 全是只读或只写目标盘，**唯 `restore` 覆盖整仓**。
WRITERS_SUBCMD = ("backup restore",)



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
        h = writer_hit(parts[2])
        if h:
            hits.append((pid, h))
    return sorted(set(hits))


def writer_hit(cmd: str) -> str | None:
    """命令行 → 命中的**阻塞写方**名字；None = 不是写方（可以并发）。

    🔴 抽成纯函数是为了**可单测**（2026-10-14 死锁事故的教训）：
    "哪些进程算写方"必须能直接被断言 ——
      · `backup auto|snapshot|list|verify|prune|anchor` ⇒ **None**（纯读者/只写目标盘，不碰 catalog）
      · `backup restore` ⇒ 命中（**它会覆盖整仓**，是真写方）
      · 别的 `日更机械.py` ⇒ **None**（编排器之间由**文件锁**串行；按进程表互相阻塞 = 循环等待）
    """
    for w in WRITERS:
        if w in cmd:
            return w
    for w in WRITERS_SUBCMD:                    # 只有 `backup restore` 这类才按子命令判
        if w in cmd:
            return w
    return None


def wait_writers_free(max_wait_s: int, quiet: bool = False) -> tuple[bool, list[tuple[int, str]]]:
    """等别的写方退出（轮询 20s）。→ (是否空闲, 最后看到的写方)。"""
    t0 = time.time()
    last: list[tuple[int, str]] = []
    while True:
        last = other_writer_running()
        if not last:
            return True, []
        if time.time() - t0 >= max_wait_s:
            return False, last
        if not quiet:
            print(f"  ⏳ 检测到别的日更写方在跑：{_fmt_busy(last)} —— 等待中"
                  f"（{int(time.time() - t0)}s / 上限 {max_wait_s}s）", flush=True)
        time.sleep(20)


def summarize(results: list) -> tuple[str, list, list, list]:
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
    `failed_any` 决定**整轮退出码**（0 = 全成功；1 = 有任一失败）；
    `failed_critical` 仅用于报告"有没有关键步失败"。**缺省 rc=0 才算成功，这条不许放宽**。
    """
    ok, fail = [], []
    for s in results:
        rc, state = s.get("rc"), s.get("state") or ""
        if rc is None and state.startswith("skipped"):
            continue
        if rc == 0:
            ok.append(s["id"])
        else:
            fail.append((s["id"], bool(s.get("critical"))))
    failed_any = [i for i, _ in fail]
    failed_critical = [i for i, c in fail if c]
    verdict = "PASS" if not failed_any else "FAIL"
    return verdict, failed_any, failed_critical


def _month_first_trading_day() -> bool:
    """今天是否**本月第一个交易日** —— `--phase pools` 的月度守卫。

    为什么需要：月度池刷新只在"月初首个交易日"有意义（5 个真时点月度池延长覆盖），
    而 Windows 的 `/SC MONTHLY /D 1` 只能表达"每月 1 日"（1 日可能放假）。
    拿不到日历时**不阻断**（池刷新幂等，空跑无害）—— 宁可跑一次也不因查询失败停摆。
    """
    try:
        import 交易日历 as CAL
        days = CAL.open_days(CAL.read_calendar())
    except Exception:                                               # noqa: BLE001
        return True
    today = datetime.now().strftime("%Y%m%d")
    same = sorted(d for d in days if d[:6] == today[:6])
    return bool(same) and same[0] == today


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


def acquire_lock(phase: str) -> tuple[bool, str]:
    """**文件锁**（硬约束 4 的 fail-closed 守卫）→ (是否拿到, 说明)。

    为什么必须加（2026-10-14 实测事故）：进程表扫描在"由 schtasks 启动的会话"里会失败，
    而原实现**失败即放行**（fail-open）⇒ 09:00 的 `--phase crypto` 与 08:29 的 main 实例
    **并发写同一 lake**，报 `_duckdb.TransactionException: cannot rollback - no transaction is active`。
    ⇒ 现在改成**文件锁为主 + 进程表为辅**：锁不依赖任何外部命令，能拿到就说明"只有我在跑"。
    残锁处理：pid 不活、或超过 2 小时 ⇒ 视为残锁清掉（崩溃不会永久堵死）。
    """
    STATE.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        pid, started = 0, 0.0
        try:
            d = json.loads(LOCK.read_text(encoding="utf-8"))
            pid, started = int(d.get("pid", 0)), float(d.get("t", 0))
        except Exception:                                           # noqa: BLE001
            pass
        age = time.time() - started if started else 1e9
        if pid and age < 7200 and _pid_alive(pid):
            return False, f"锁被 pid={pid} 持有（已 {int(age / 60)} 分钟）"
        try:
            LOCK.unlink()                                           # 残锁 ⇒ 清掉
        except Exception:                                           # noqa: BLE001
            pass
    LOCK.write_text(json.dumps({"pid": os.getpid(), "t": time.time(), "phase": phase},
                               ensure_ascii=False), encoding="utf-8")
    return True, ""


def release_lock() -> None:
    """只在锁**是自己持有**时删（防止误删别人的锁）。"""
    try:
        d = json.loads(LOCK.read_text(encoding="utf-8"))
        if int(d.get("pid", 0)) == os.getpid():
            LOCK.unlink()
    except Exception:                                               # noqa: BLE001
        pass


def _fmt_busy(busy) -> str:
    return ",".join(f"{n}(pid={p})" for p, n in busy)


def build_steps(phase: str, day: str, today: str):
    """→ [(id, 名称, argv, deps, critical, timeout_s)]。

    命令一律抄自 `.agents\\skills\\data-cli\\references\\日更十步.md` 与各任务原提示词（不凭记忆写）。
    `day` = A 股交易日（YYYYMMDD）；`today` = 自然日（YYYY-MM-DD，研报按发布日推进）。
    """
    P = lambda *a: [PY, str(ROOT / "scripts" / "v2" / Path(*a))]           # noqa: E731
    Q = lambda *a: [PY, str(ROOT / "scripts" / "v2" / "质检" / Path(*a))]  # noqa: E731
    if phase == "crypto":
        # 加密**独立成 phase**（2026-10-14 老板要求"频率快一点，比如一个小时一次"）：
        #   · 24h 连续交易（UTC 日，与 A 股交易日正交）+ 自有源/自有 lake/自有日历 ⇒ 与 A 股链零依赖；
        #   · 528 只 × 5 周期 × 6 数据集**单轮跑不完是设计允许的**（--budget 到点优雅退出、
        #     import_log 记 fail、下一轮按 symbol×freq 续跑）⇒ 高频跑正好让它滚动推进；
        #   · 持仓量/多空比/主动买卖量**交易所只保留最近 30 天** ⇒ 跑得越勤越不漏。
        # budget 取 **350s 每数据集**（2026-10-14 改为"每集独立窗口 + 数据集轮转"；
        #    2026-10-15 按工单 §2 **Q2**（老板 2026-10-14 22:45 已批）由 240 → 350）：
        #    原本 1200s 是**整轮共用**的 deadline，实测 kline 每次都把它烧光 ⇒ funding/open_interest/
        #    long_short/taker_ratio **一次都没跑过**（门禁 C7 一直在报它们滞后 16~18h，而 kline 新鲜）。
        #    240s 的残留问题（实测 2026-10-14~15）：每集只够 ~118~160 标的（525 只），
        #    且切在标的中途会把"时间到"记成"这个标的失败"⇒ 机械层 c1 每小时 rc=1（假失败）。
        #    改 350s：6×350 = 2100s < 编排器 2400s 上限 ⇒ **一轮可跑完**（24 → ~35 分钟/轮）。
        #    ⚠️ 与之配套的两处已同轮修掉：① `CryptoBudgetError` 类型化（超预算记"未跑"而非"失败"）；
        #       ② Q9(a) 水位驱动的标的排序（否则跑不完时固定的一批永远轮不上）。
        # ⚠️ 本参数**必须与** `EXPECT_WIN_TASKS`/配方载体同步（`--budget` 变了要一起改，
        #    否则日更自动化体检的 ⑤b 关键参数判据会红 —— 那是它的职责，别绕过）。
        return [
            ("c1", "加密日更（滚动续跑）",
             P("落地", "加密日更.py") + ["--symbols", "all", "--budget", "350", "--pause", "0.15"],
             [], False, 2400),
            ("c2", "加密质检（离线）", Q("加密质检.py"), ["c1"], False, 300),
        ]
    if phase == "futures":
        return [
            ("f1", "期货日更", P("落地", "期货日更.py"), [], True, 1800),
            ("f2", "期货质检", Q("期货质检.py"), ["f1"], True, 600),
            ("f3", "原始层质检", Q("原始层质检.py"), ["f1"], False, 1200),
        ]
    if phase == "research":
        return [
            ("r1", "研报日更（含补漏）", P("落地", "研报日更.py") + ["--补漏"], [], True, 2400),
            ("r2", "研报汇总", P("落地", "研报汇总.py") + ["--date", today], ["r1"], True, 900),
            ("r3", "研报质检", Q("研报质检.py"), ["r2"], False, 600),
        ]
    if phase == "rawbackfill":
        return [
            ("b1", "原始层补拉", [PY, str(ROOT / "scripts" / "v2" / "补拉原始层.py")], [], False, 3600),
            ("b2", "原始层质检", Q("原始层质检.py"), ["b1"], False, 1200),
        ]
    if phase == "pools":
        return [
            ("p1", "池库体检（前置）", Q("池库体检.py"), [], False, 300),
            ("p2", "刷真时点月度池（5 个）",
             [STRAT, "pool", "refresh", "b2_lowvol_800", "etf_asset", "etf_industry",
              "etf_industry_lc", "etf_liquid"], ["p1"], True, 1800),
            ("p3", "池库体检（复核）", Q("池库体检.py"), ["p2"], False, 300),
        ]
    # main（缺省）：日更十步 ⓪~⑨b
    return [
        # 🔴 2026-10-14 质检夜修：`critical` 从 True 降为 **False**。
        #    起因（实测事故）：当天第 0 步因 schtasks 查询**偶发失败**而假红（报"backup auto /
        #    review ingest 未挂载"，而几分钟后同一判据 PASS）⇒ 依赖链 fail-closed ⇒
        #    **整条 A 股主链（①分钟拉取/③因子/④入库/⑤派生/⑥指数/⑦指标/⑨快照）全被跳过**
        #    ⇒ 当天 10-14 的数据**根本没更新**，而机械层台账只显示"0 失败"。
        #    口径：**前置体检失败不该阻塞数据链** —— 数据链的正确性由各步自己的判据保证；
        #    体检的 rc 仍记进 `failed_any`（整轮照旧 FAIL ⇒ 可见，不会被吞掉）。
        ("0",   "前置检查（日更自动化体检）", [PY, str(ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py")], [], False, 120),
        ("1",   "①分钟切片拉取", P("落地", "分钟腾讯日更.py"), ["0"], True, 3600),
        ("2",   "②通道巡检", [PY, str(ROOT / "scripts" / "v2" / "质检" / "通道巡检.py")], ["1"], False, 300),
        ("3",   "③复权因子", P("落地", "复权因子xdxr.py"), ["1"], True, 1800),
        ("4",   "④复权入库 build-biz", [MDT, "build-biz", "--auto"], ["3"], True, 1800),
        ("5",   "⑤派生频率落地", P("落地", "派生频率落地.py"), ["4"], True, 1800),
        ("5g",  "⑤门禁 T5", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T5", "--no-archive"], ["5"], True, 600),
        ("6",   "⑥指数日线", P("落地", "指数日线腾讯.py"), ["1"], False, 900),
        # ⚠️ ⑥b 加密**已移出 main**（2026-10-14）：它现在独立成 `--phase crypto` + 每小时 Windows 任务
        #    （老板要求"频率快一点"）。留在 main 里会变成"两处各跑一遍"= 并发写同一 lake。
        ("6c",  "⑥c ETF 日线", P("落地", "ETF日更.py"), [], False, 1200),
        ("7",   "⑦指标 day", [MDT, "build-ind", "--freq", "day", "--date", "{day}"], ["5g"], True, 1800),
        ("7b",  "⑦指标 30min", [MDT, "build-ind", "--freq", "30min", "--date", "{day}"], ["7"], True, 1800),
        ("7g",  "⑦门禁 T6", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T6", "--no-archive"], ["7"], True, 600),
        ("8a",  "⑧财务免费源日更", P("落地", "财务免费源日更.py"), [], False, 2400),
        ("8b",  "⑧财务指标工厂", P("落地", "财务指标工厂.py"), ["8a"], False, 1800),
        ("8c",  "⑧公告日更", P("落地", "公告日更.py"), [], False, 2400),
        ("8d",  "⑧公告事件派生", P("落地", "公告事件派生.py"), ["8c"], False, 900),
        ("8e",  "⑧e财务时点事件", P("落地", "财务时点事件落地.py"), ["8b"], False, 900),
        ("9",   "⑨整仓快照", [MDT, "backup", "snapshot"], ["4", "5", "7", "8e"], False, 3600),
        ("9b",  "⑨b lake 维护", [MDT, "lake-maintain", "--key", "all"], ["9"], False, 1800),
    ]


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
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", cwd=str(ROOT), env=env, timeout=tmo)
        rc, out = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        rc, out = 124, f"⏱ 超时（>{tmo}s）—— 已按失败计"
    except Exception as e:                                          # noqa: BLE001
        rc, out = 125, f"启动失败：{type(e).__name__}: {e}"
    el = time.time() - t0
    tail = [ln.strip() for ln in out.splitlines() if ln.strip()][-3:]
    return rc, round(el, 1), tail, out


def show_plan() -> int:
    """打印编排总表**实况**（读 Windows schtasks + DSH schedule.json，不靠记忆）。

    这是"编排可见"的入口：谁在什么时候跑什么、载体是 Windows 还是 DSH、phase 是哪个。
    """
    print("=" * 96)
    print("A-data 更新编排总表（实况）")
    print("=" * 96)
    rows = []
    try:
        r = subprocess.run(["schtasks", "/query", "/fo", "CSV", "/nh"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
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
    return 0


def _selftest() -> int:
    """编排器自身的负例自检 —— 每条都**能红**（项目铁律：判据要能变红才算数）。"""
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("日更机械 自检：")
    # ① **守卫名单必须真的能命中**：写错一个脚本名 ⇒ 守卫永不触发 ⇒ "看着判了其实没判"
    miss = []
    for w in WRITERS:
        if not w.endswith(".py"):
            continue
        if not any(ROOT.glob(f"**/{w}")):
            miss.append(w)
    chk("并发守卫名单里的脚本都在盘上（写错名 ⇒ 守卫永不命中）", not miss, miss)

    # ② 守卫不得把自己算成"别的写方"（否则自己永远让路给自己 = 死锁）
    #    ⚠️ 首版断言写成 `"日更机械.py" not in hits` 且带 `or True`（恒真 = 假绿）；
    #    修成按 pid 断言后又**真红**了 —— 因为当时另一次运行确实在跑（守卫行为是对的，
    #    错的是断言）。现在口径：**自己的 pid 不得出现在结果里**（与"别人在不在跑"无关）。
    pids = {p for p, _ in other_writer_running()}
    chk("守卫排除自身与父进程（venv redirector 不算写方冲突）",
        os.getpid() not in pids and os.getppid() not in pids,
        f"自己/父 pid 出现在写方列表里：自己={os.getpid()} 父={os.getppid()} 列表={sorted(pids)}")

    # ③ 依赖图完整：**每个 phase** 的 deps 都必须指向存在的步（写错 ⇒ 该步永不触发）
    bad, empty = [], []
    for ph in PHASES:
        st = build_steps(ph, "20260101", "2026-01-01")
        if not st:
            empty.append(ph)
            continue
        ids = {s[0] for s in st}
        bad += [(ph, s[0], d) for s in st for d in s[3] if d not in ids]
    chk("5 个 phase 都能构建出步骤", not empty, empty)
    chk("各 phase 的 deps 全部指向存在的步", not bad, bad)

    # ④ 交易日解析（机械层所有 --date 的来源）
    d = latest_fact_day()
    chk("交易日为 8 位数字", len(d) == 8 and d.isdigit(), d)

    # ⑤ 关键步必须在 main 表里（少一步 = 整步静默跳过）
    ids_main = {s[0] for s in build_steps("main", "20260101", "2026-01-01")}
    need = {"1", "4", "5", "7", "8c", "9"}
    chk("main 关键步骤齐备（拉取/入库/派生/指标/公告/快照）", need <= ids_main, sorted(need - ids_main))

    # ⑥ 写锁的排他性（硬约束 4 的核心判据）—— 能红：锁形同虚设时 got2 会是 True
    got1, why1 = acquire_lock("selftest")
    if not got1:
        print(f"  [SKIP] 写锁排他性（锁当前被别人持有：{why1}）")
    else:
        got2, _ = acquire_lock("selftest")          # 同一进程再拿 ⇒ 必须被挡住
        release_lock()
        got3, why3 = acquire_lock("selftest")       # 释放后应能重拿
        release_lock()
        chk("写锁排他（重复获取必须失败）", got2 is False, "第二次获取竟然成功 = 锁形同虚设")
        chk("写锁可释放后重拿", got3 is True, why3)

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

    # ⑦ 结论口径（2026-10-14 实测事故的回归）：**非关键步 rc=1 必须让整轮 FAIL**
    #    事故形态：c1 失败被降级成 warn ⇒ 打印"结论 PASS：失败 0"、rc=0
    #    ⇒ 23:00 的质检任务读台账看不见这次失败。这里把三种组合钉死。
    _r = lambda i, rc, crit: {"id": i, "rc": rc, "state": ("ok" if rc == 0 else "fail"),
                              "critical": bool(crit)}
    v1, fa1, fc1 = summarize([_r("c1", 1, False),
                              {"id": "c2", "rc": None, "state": "skipped(上游失败 c1)",
                               "critical": False}])
    chk("非关键步 rc=1 ⇒ verdict=FAIL 且计入 failed", v1 == "FAIL" and fa1 == ["c1"],
        f"实得 verdict={v1} failed={fa1}（旧实现会给出 PASS/[]）")
    chk("非关键步失败不计入 failed_critical", fc1 == [], fc1)
    v2, fa2, fc2 = summarize([_r("a", 0, True), _r("b", 124, True)])
    chk("关键步超时 rc=124 ⇒ FAIL 且在 failed_critical",
        v2 == "FAIL" and fa2 == ["b"] and fc2 == ["b"], (v2, fa2, fc2))
    v3, fa3, _ = summarize([_r("a", 0, True), {"id": "z", "rc": None, "state": "skipped(人工)"}])
    chk("人工 --skip 不算失败（全 0 才 PASS）", v3 == "PASS" and fa3 == [], (v3, fa3))

    print("  ==> 自检 " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="日更机械编排（确定性步骤；挂 Windows 计划任务）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划")
    ap.add_argument("--self-test", action="store_true", help="编排器自身负例自检")
    ap.add_argument("--plan", action="store_true", help="打印编排总表实况（Windows + DSH 任务）")
    ap.add_argument("--phase", choices=PHASES, default="main",
                    help="编排阶段（main/futures/research/rawbackfill/pools；缺省 main）")
    ap.add_argument("--only", help="只跑这些步（逗号分隔 id）")
    ap.add_argument("--skip", help="跳过这些步（逗号分隔 id）")
    ap.add_argument("--status", type=int, metavar="N", help="打印最近 N 次执行台账后退出")
    ap.add_argument("--wait-writers", type=int, default=2400, metavar="S",
                    help="检测到别的日更写方时最多等多久（缺省 2400s；0 = 不等待直接退出）。"
                         "⚠️ 2026-10-14：原缺省 900s **短于单轮加密日更**（budget 1200s、墙钟实测可达 "
                         "33 分钟）⇒ 每小时的加密任务会以 rc=3 空转；改 2400s 覆盖单轮墙钟上限")
    ap.add_argument("--no-writer-guard", action="store_true",
                    help="关掉并发守卫（**只在确认无并发风险时用**；默认必须开）")
    ap.add_argument("--force", action="store_true",
                    help="忽略月度守卫（`--phase pools` 在非月初交易日也跑）")
    ap.add_argument("--ignore-memory", action="store_true",
                    help="忽略内存红线前置自检（**只在确认机器状态可控时用**；默认必须过 85% 红线）")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _selftest()

    if a.plan:
        return show_plan()

    if a.status:
        files = sorted(STATE.glob("机械_*.json"), reverse=True)[:a.status]
        if not files:
            print("（暂无执行台账：%s）" % STATE)
            return 0
        print("%-22s %-10s %6s %8s  %s" % ("开始", "结论", "步数", "耗时", "失败步"))
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            # ⚠️ 失败步**从 steps 现算**，不信台账里的 `failed` 字段 ——
            #    2026-10-14 前写下的台账把"非关键 rc≠0"记成 warn 且 `failed` 为空，
            #    直接读字段会把那次失败显示成"无"（历史台账同样按新口径重判）。
            v, f_any, f_crit = summarize(d.get("steps") or [])
            bad = ",".join(f_any) or "无"
            if f_any and v == "PASS":                   # 旧台账：当时判成了 PASS
                bad += "（旧台账记为 PASS，按现口径重判为 FAIL）"
            print("%-22s %-10s %6d %7.0fs  %s" % (
                d["started"][:19], v, len(d.get("steps") or []), d.get("elapsed_s") or 0, bad))
        return 0

    day = latest_fact_day()
    today = datetime.now().strftime("%Y-%m-%d")

    # 月度守卫：`--phase pools` 只在"本月首个交易日"跑（Windows 的 /SC MONTHLY /D 1 表达不了
    # "1 日可能放假"这件事）。
    if a.phase == "pools" and not a.force and not _month_first_trading_day():
        print(f"今天（{datetime.now():%Y-%m-%d}）不是本月首个交易日 ⇒ `--phase pools` 跳过。")
        print("  月度池刷新只在月初首个交易日有意义；确需强制：加 --force。")
        return 0

    steps = build_steps(a.phase, day, today)
    only = set((a.only or "").split(",")) - {""}
    skip = set((a.skip or "").split(",")) - {""}

    print("=" * 88)
    print(f"日更机械 [{a.phase}] —— 交易日 {day}  共 {len(steps)} 步  {datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 88)
    for sid, name, argv, deps, crit, tmo in steps:
        tag = "关键" if crit else "可选"
        flag = "（跳过）" if sid in skip else ("（仅此）" if only and sid in only else "")
        print(f"  {sid:<4} {name:<24} [{tag}] deps={','.join(deps) or '-'} 超时={tmo}s {flag}")
        print(f"        {subprocess.list2cmdline(argv)}")
    if a.dry_run:
        print("\n（--dry-run：未执行）")
        return 0

    # 🔴 2026-10-14 新增：**内存红线前置自检**（老板定的顶层约束：任何操作不得让内存 >85%）。
    # 为什么放在"要真跑了"这个点：dry-run/plan/status 不干活，没必要拦；而真跑日更会起
    # 一串重子进程（加密日更/期货日更/研报 PDF 抽取…），内存已超限时硬跑 = 把机器推到
    # 不可控（DuckDB 退化成溢写、子进程被 OOM 杀 → 会表现成"某步莫名 rc≠0"）。
    # 判据与 `scripts\v2\内存守卫.py` 同源（一处口径）；`--ignore-memory` 是显式逃生门。
    if not a.ignore_memory:
        from 内存守卫 import LIMIT_PCT, check_or_die
        ok, _ = check_or_die(quiet=False)
        if not ok:
            print(f"  ✗ 内存已超红线 {LIMIT_PCT:.0f}% ⇒ **不启动日更**（不是数据问题，是机器状态问题）")
            print("  处置：① 等占用降下来再跑 ② 查是谁在吃内存（长任务/子代理/无界扫描）"
                  "③ 确认要硬跑：加 --ignore-memory（留痕，别当默认）")
            return 1

    # 统一日志（老板要求"更新都要留有可查的日志"）：与其它脚本同契约，进 logs\
    try:
        from 日志 import setup as _setup
        LOG = _setup("日更机械")
        LOG.tee()
    except Exception:                                               # noqa: BLE001
        LOG = None

    # 并发守卫（硬约束 4）：机械层与别的实例/DSH 会话任务可能同时触发 ⇒ **让路不抢写**。
    # 判据 = **文件锁可获取**（权威、fail-closed、不依赖外部命令）**且进程表无外部写方**（抓非锁感知脚本）。
    # 🔴 **绝不用"进程表为空"当唯一出口**：进程表会包含**别的编排器实例** ⇒ 两个实例互等、永不结束
    #    （2026-10-14 实测：research/main 双双重试 88/76 次后各跑到 2400s 上限）。编排器之间由文件锁串行。
    if not a.no_writer_guard:
        got, why, busy = False, "", []
        t_wait = time.time()
        while True:
            busy = other_writer_running()
            got, why = acquire_lock(a.phase)
            if got and not busy:
                break
            if got:                                  # 有外部写方 ⇒ **让出锁**再等，别占着门
                release_lock()
                why = f"外部写方：{_fmt_busy(busy)}"
            waited = time.time() - t_wait
            if a.wait_writers <= 0 or waited >= a.wait_writers:
                break
            print(f"  ⏳ 等空闲：{why} —— 等待中（{int(waited)}s / 上限 {a.wait_writers}s）", flush=True)
            time.sleep(20)
        if not got:
            busy = other_writer_running()
            print(f"✗ 等不到空闲（{why}；进程表：{_fmt_busy(busy) or '空'}）⇒ **本轮不写库**，退出 rc=3。")
            print("  处置：等对方跑完再手工跑 `%PY% scripts\\v2\\日更机械.py --phase <名>`。")
            STATE.mkdir(parents=True, exist_ok=True)
            (STATE / f"机械_{a.phase}_{datetime.now():%Y%m%d-%H%M%S}_busy.json").write_text(
                json.dumps({"schema": 1, "verdict": "SKIP(busy)", "started": datetime.now().isoformat(),
                            "day": day, "phase": a.phase, "steps": [], "elapsed_s": 0,
                            "failed": [], "busy": busy, "why": why}, ensure_ascii=False, indent=1),
                encoding="utf-8")
            return 3
        print("  ✓ 拿到写锁（本轮独占）")

    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    started = datetime.now()
    t_all = time.time()
    results, done_ok, failed = [], set(), set()

    for st in steps:
        sid, name, argv, deps, crit, tmo = st
        if sid in skip or (only and sid not in only):
            results.append({"id": sid, "name": name, "rc": None, "state": "skipped(人工)",
                            "elapsed_s": 0.0, "tail": []})
            continue
        unmet = [d for d in deps if d in failed]
        if unmet:
            results.append({"id": sid, "name": name, "rc": None,
                            "state": f"skipped(上游失败 {','.join(unmet)})", "elapsed_s": 0.0, "tail": []})
            if crit:
                failed.add(sid)
            continue
        print(f"\n▶ {sid} {name} …", flush=True)
        rc, el, tail, out = run_step(st, env)
        # 🔴 rc≠0 一律记 fail（**不再按 critical 降级成 warn**）—— 见 summarize() 的根因注释。
        #    critical 只决定"下游是否被跳过"，不决定"这算不算失败"。
        state = "ok" if rc == 0 else "fail"
        results.append({"id": sid, "name": name, "rc": rc, "state": state,
                        "critical": bool(crit),
                        "elapsed_s": el, "tail": tail,
                        "argv": subprocess.list2cmdline(argv)})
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
    verdict, failed_any, failed_crit = summarize(results)
    release_lock()                      # 写锁：本轮结束即放（残锁 2 小时后自动清）
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    doc = {"schema": 1, "started": started.isoformat(), "day": day, "phase": a.phase,
           "verdict": verdict, "elapsed_s": elapsed, "steps": results,
           "failed": failed_any, "failed_critical": failed_crit, "ok": sorted(done_ok)}
    (STATE / f"机械_{a.phase}_{stamp}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                                        encoding="utf-8")

    print("\n" + "=" * 88)
    print(f"结论 {verdict}：成功 {len(done_ok)} / 失败 {len(failed_any)}"
          f"（其中关键 {len(failed_crit)}） / 共 {len(results)} 步，耗时 {elapsed}s")
    if failed_any:
        print("失败步：" + ", ".join(failed_any))
    print(f"台账：{STATE / ('机械_' + stamp + '.json')}")
    print("查日志：%PY% scripts\\v2\\日志.py list --command 日更机械 --limit 5")
    print("        %PY% scripts\\v2\\日志.py grep --days 1 \"日更机械.step\" --limit 30")
    print("=" * 88)
    if a.json:
        print(json.dumps({"schema": 1, "ok": not failed_any, "command": "日更机械",
                          "data": doc}, ensure_ascii=False))
    if LOG:
        try:
            LOG.done(0 if not failed_any else 1)  # 日志契约：正常收尾（否则每次留 run.abort WARN）
        except Exception:                                           # noqa: BLE001
            pass
    return 1 if failed_any else 0


if __name__ == "__main__":
    sys.exit(main())
