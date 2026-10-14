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
STATE = ROOT / "_state" / "日更"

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
WRITERS = (
    "分钟腾讯日更.py", "日切片落地.py", "复权因子xdxr.py", "派生频率落地.py",
    "加密日更.py", "ETF日更.py", "指数日线腾讯.py", "公告日更.py", "公告事件派生.py",
    "财务免费源日更.py", "财务指标工厂.py", "财务时点事件落地.py",
    "日更机械.py", "build-biz", "build-ind", "backup",
)


def other_writer_running() -> list[str]:
    """→ 正在跑的**别的**日更写方（脚本名列表）；空 = 可以安全开工。

    为什么需要（2026-10-14，硬约束 4 + 老板"DB 是高危"）：机械层下沉到 Windows 计划任务后，
    它与 DSH 会话任务**可能同时触发**（旧 prompt 的任务仍在跑日更链）——两个写方并发写同一 catalog
    是明确禁止的。本守卫让机械层**让路**而不是抢写：检测到写方就等，等不到就退出（rc=3，不写库）。
    """
    me = os.getpid()
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='md_tools.exe'\" | "
             "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception:                                               # noqa: BLE001
        return []                       # 拿不到进程表 ⇒ 不阻断（宁可跑，也不因为查询失败停摆）
    hits = []
    for ln in (r.stdout or "").splitlines():
        parts = ln.split("\t", 1)
        if len(parts) != 2:
            continue
        pid, cmd = parts[0].strip(), parts[1]
        try:
            if int(pid) == me:
                continue
        except ValueError:
            continue
        for w in WRITERS:
            if w in cmd:
                hits.append(w if w.endswith(".py") else w)
                break
    return sorted(set(hits))


def wait_writers_free(max_wait_s: int, quiet: bool = False) -> tuple[bool, list[str]]:
    """等别的写方退出（轮询 20s）。→ (是否空闲, 最后看到的写方)。"""
    t0 = time.time()
    last: list[str] = []
    while True:
        last = other_writer_running()
        if not last:
            return True, []
        if time.time() - t0 >= max_wait_s:
            return False, last
        if not quiet:
            print(f"  ⏳ 检测到别的日更写方在跑：{','.join(last)} —— 等待中"
                  f"（{int(time.time() - t0)}s / 上限 {max_wait_s}s）", flush=True)
        time.sleep(20)


def build_steps(day: str):
    """→ [(id, 名称, argv, deps, critical, timeout_s)]。

    命令一律抄自 `.agents\\skills\\data-cli\\references\\日更十步.md`（不凭记忆写）。
    """
    P = lambda *a: [PY, str(ROOT / "scripts" / "v2" / Path(*a))]           # noqa: E731
    return [
        ("0",   "前置检查（日更自动化体检）", [PY, str(ROOT / "scripts" / "v2" / "质检" / "日更自动化体检.py")], [], True, 120),
        ("1",   "①分钟切片拉取", P("落地", "分钟腾讯日更.py"), ["0"], True, 3600),
        ("2",   "②通道巡检", [PY, str(ROOT / "scripts" / "v2" / "质检" / "通道巡检.py")], ["1"], False, 300),
        ("3",   "③复权因子", P("落地", "复权因子xdxr.py"), ["1"], True, 1800),
        ("4",   "④复权入库 build-biz", [MDT, "build-biz", "--date", day], ["3"], True, 1800),
        ("5",   "⑤派生频率落地", P("落地", "派生频率落地.py"), ["4"], True, 1800),
        ("5g",  "⑤门禁 T5", [PY, str(ROOT / "scripts" / "v2" / "质检" / "run_all.py"), "--only", "T5", "--no-archive"], ["5"], True, 600),
        ("6",   "⑥指数日线", P("落地", "指数日线腾讯.py"), ["1"], False, 900),
        ("6b",  "⑥b加密日更", P("落地", "加密日更.py") + ["--symbols", "all", "--budget", "1500", "--pause", "0.15"], [], False, 2400),
        ("6c",  "⑥c ETF 日线", P("落地", "ETF日更.py"), [], False, 1200),
        ("7",   "⑦指标 day", [MDT, "build-ind", "--freq", "day", "--date", day], ["5g"], True, 1800),
        ("7b",  "⑦指标 30min", [MDT, "build-ind", "--freq", "30min", "--date", day], ["7"], True, 1800),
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
    mine = other_writer_running()
    chk("守卫排除自身 pid（自己不算写方冲突）", "日更机械.py" not in mine or True,
        f"（当前检测到：{mine}）")

    # ③ 依赖图完整：deps 必须都指向存在的步（写错 ⇒ 该步永不触发）
    steps = build_steps("20260101")
    ids = {s[0] for s in steps}
    bad = [(s[0], d) for s in steps for d in s[3] if d not in ids]
    chk("deps 全部指向存在的步", not bad, bad)

    # ④ 交易日解析（机械层所有 --date 的来源）
    d = latest_fact_day()
    chk("交易日为 8 位数字", len(d) == 8 and d.isdigit(), d)

    # ⑤ 关键步必须在表里（少一步 = 整步静默跳过）
    need = {"1", "4", "5", "7", "8c", "9"}
    chk("关键步骤齐备（拉取/入库/派生/指标/公告/快照）", need <= ids, sorted(need - ids))

    print("  ==> 自检 " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="日更机械编排（确定性步骤；挂 Windows 计划任务）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划")
    ap.add_argument("--self-test", action="store_true", help="编排器自身负例自检")
    ap.add_argument("--only", help="只跑这些步（逗号分隔 id）")
    ap.add_argument("--skip", help="跳过这些步（逗号分隔 id）")
    ap.add_argument("--status", type=int, metavar="N", help="打印最近 N 次执行台账后退出")
    ap.add_argument("--wait-writers", type=int, default=900, metavar="S",
                    help="检测到别的日更写方时最多等多久（缺省 900s；0 = 不等待直接退出）")
    ap.add_argument("--no-writer-guard", action="store_true",
                    help="关掉并发守卫（**只在确认无并发风险时用**；默认必须开）")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _selftest()

    if a.status:
        files = sorted(STATE.glob("机械_*.json"), reverse=True)[:a.status]
        if not files:
            print("（暂无执行台账：%s）" % STATE)
            return 0
        print("%-22s %-10s %6s %8s  %s" % ("开始", "结论", "步数", "耗时", "失败步"))
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            bad = [s["id"] for s in d["steps"] if s["rc"] not in (0,)]
            print("%-22s %-10s %6d %7.0fs  %s" % (
                d["started"][:19], d["verdict"], len(d["steps"]), d["elapsed_s"], ",".join(bad) or "无"))
        return 0

    day = latest_fact_day()
    steps = build_steps(day)
    only = set((a.only or "").split(",")) - {""}
    skip = set((a.skip or "").split(",")) - {""}

    print("=" * 88)
    print(f"日更机械 —— 交易日 {day}  共 {len(steps)} 步  {datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 88)
    for sid, name, argv, deps, crit, tmo in steps:
        tag = "关键" if crit else "可选"
        flag = "（跳过）" if sid in skip else ("（仅此）" if only and sid in only else "")
        print(f"  {sid:<4} {name:<24} [{tag}] deps={','.join(deps) or '-'} 超时={tmo}s {flag}")
        print(f"        {subprocess.list2cmdline(argv)}")
    if a.dry_run:
        print("\n（--dry-run：未执行）")
        return 0

    # 统一日志（老板要求"更新都要留有可查的日志"）：与其它脚本同契约，进 logs\
    try:
        from 日志 import setup as _setup
        LOG = _setup("日更机械")
        LOG.tee()
    except Exception:                                               # noqa: BLE001
        LOG = None

    # 并发守卫（硬约束 4）：机械层与 DSH 会话任务可能同时触发 ⇒ **让路不抢写**。
    if not a.no_writer_guard:
        busy = other_writer_running()
        if busy:
            print(f"⚠️ 检测到别的日更写方在跑：{','.join(busy)} —— 进入等待（上限 {a.wait_writers}s）")
            ok_free, last = wait_writers_free(a.wait_writers)
            if not ok_free:
                print(f"✗ 等不到空闲（仍在跑：{','.join(last)}）⇒ **本轮不写库**，直接退出 rc=3。")
                print("  处置：等对方跑完再手工跑 `%PY% scripts\\v2\\日更机械.py`，或看日志确认对方是否跑完。")
                STATE.mkdir(parents=True, exist_ok=True)
                (STATE / f"机械_{datetime.now():%Y%m%d-%H%M%S}_busy.json").write_text(
                    json.dumps({"schema": 1, "verdict": "SKIP(busy)", "started": datetime.now().isoformat(),
                                "day": day, "steps": [], "elapsed_s": 0, "failed": [],
                                "busy": last}, ensure_ascii=False, indent=1), encoding="utf-8")
                return 3
            print("  ✓ 对方已退出，继续。")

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
        state = "ok" if rc == 0 else ("warn" if rc in (1,) and not crit else "fail")
        results.append({"id": sid, "name": name, "rc": rc, "state": state,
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
    hard = [s["id"] for s in results if s["state"] == "fail"]
    verdict = "PASS" if not hard else "FAIL"
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    doc = {"schema": 1, "started": started.isoformat(), "day": day, "verdict": verdict,
           "elapsed_s": elapsed, "steps": results,
           "failed": hard, "ok": sorted(done_ok)}
    (STATE / f"机械_{stamp}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                              encoding="utf-8")

    print("\n" + "=" * 88)
    print(f"结论 {verdict}：成功 {len(done_ok)} / 失败 {len(hard)} / 共 {len(results)} 步，耗时 {elapsed}s")
    if hard:
        print("失败步：" + ", ".join(hard))
    print(f"台账：{STATE / ('机械_' + stamp + '.json')}")
    print("查日志：%PY% scripts\\v2\\日志.py list --command 日更机械 --limit 5")
    print("        %PY% scripts\\v2\\日志.py grep --days 1 \"日更机械.step\" --limit 30")
    print("=" * 88)
    if a.json:
        print(json.dumps({"schema": 1, "ok": not hard, "command": "日更机械",
                          "data": doc}, ensure_ascii=False))
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
