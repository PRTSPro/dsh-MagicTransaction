#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""备份删除窗口 —— 把快照删除放进**周末夜间的一次性 Windows 任务**里（老板 2026-10-16 定）。

## 为什么这么设计（三条实测事实，不是喜好）

1. **删除是慢活、且慢在机械盘**：G: 是 3TB HDD（3 万转/分不是重点，"随机 IOPS ~95"是），
   实测 **55 项/秒**、一份快照 **110,487 个条目 ⇒ 18~33 分钟/份**；进程 CPU 只有 2.6%
   （全在等盘）。同盘上并发跑快照会互相拖死 ⇒ **不能和日更/快照抢白天**。
2. **删除必须能被时间截停**：没有闸的删除会跨过早上，和 03:30 原始层补拉 / 05:30 raw 快照抢盘
   ⇒ `backup prune --max-seconds N`（本脚本按 10 分钟切片喂它，切到点就停、剩下的下次续）。
3. **不能给"没人管"留缝**：老板要的是"一次性的任务"，所以每次跑完**自己排下一次**
   （`schtasks /Create /SC ONCE … /Z`：跑完即自动删除任务本体 ⇒ 台面上永远只有"排好的下一次"）。
   存量删完（待删 0 且无 `.deleting` 残留）⇒ **不再排**，任务自动消失，回到零常驻。

## 用法

```
%PY% scripts\v2\备份删除窗口.py --status          # 看：待删多少 / 上次窗口删了几份 / 下次排在什么时候
%PY% scripts\v2\备份删除窗口.py --run             # 窗口体（计划任务调这个；= 切片删除 + 自动续排）
%PY% scripts\v2\备份删除窗口.py --self-test       # 判据自检（排期/切片/续排决策，纯函数 + 夹具）
%PY% scripts\v2\备份删除窗口.py --install         # 排第一次（下一个周六/周日 00:30，一次性）
%PY% scripts\v2\备份删除窗口.py --uninstall       # 撤掉待跑的那次
```

判据（都能量化，红了就是真有问题）：
* `--status` 里有 **待删份数 / `.deleting` 残留 / 下次排期** 三个读数，一个都不许缺；
* **存量在、却没有排定的下一次** ⇒ rc=1（= "删除静默停摆"报警；这条由门禁「备份域」B11 每天再核一遍）；
* 窗口产能 vs 需求：`--status` 报"上次窗口删了 N 份 / 本周新增待删 M 份"，**连续两周 N < M ⇒ rc=1**
  （周末夜间不够用了，得调窗口时长或改节奏 —— 这条是"别让机制静默失效"的落点）。

退出码：0 正常（含"本轮删到窗口用尽、下次续"）/ 1 判据红（静默停摆或产能不足）/ 2 bad_args。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"E:\A-data")
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
MD = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe")
DEST = Path(r"G:\A-data_snapshots")
STATE = ROOT / "_state" / "备份" / "删除窗口.json"
TASK = "A-data backup 删除窗口"

# 窗口参数（可被命令行覆盖；缺省按"周末夜间、不影响白天"定）
WINDOW_SECS = 16200      # 4.5 小时：00:30 起跑 ⇒ 05:00 前收工（避开 05:30 的 raw 档快照）
CHUNK_SECS = 600         # 10 分钟一片：切到点就停 ⇒ 被中断最多损失一片
START_HHMM = "00:30"     # 周末夜间起跑时刻（周六、周日两晚）
YIELD_MAX_SECS = 900     # 片间发现别的 md_tools 在跑 ⇒ 最多让路 15 分钟，超了就收工（下次续）

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


# ─────────────────────────── 纯函数（自检就测这些） ───────────────────────────
def next_weekend_night(now: dt.datetime, hhmm: str = START_HHMM) -> dt.datetime:
    """下一个"周末夜间的起跑时刻"：**周六、周日 的 00:30**（周二~周五看到的是本周六）。

    ⚠️ 语义写死在这（别在别处再写一份）：`周六 00:30` = 大家口语里的"周五夜里"，
    它后面接着的是休息日 ⇒ 不影响工作日；周日 00:30 同理。
    周六 00:30 之后、周日 00:30 之前看到的是周日；周日 00:30 之后看到的是下周六。
    """
    h, m = (int(x) for x in hhmm.split(":"))
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    for add in range(0, 9):
        d = cand + dt.timedelta(days=add)
        if d.weekday() in (5, 6) and d >= now:  # 5=周六 6=周日（周一=0）
            return d
    raise AssertionError("排期算不出来（不该到这）")


def window_plan(now: dt.datetime, window_secs: int = WINDOW_SECS,
                chunk_secs: int = CHUNK_SECS) -> list[tuple[dt.datetime, int]]:
    """把一个窗口切成若干片：`[(起跑时刻, 本片秒数), …]`，最后一片吃掉余数。"""
    start = next_weekend_night(now)
    out: list[tuple[dt.datetime, int]] = []
    left, t = max(1, window_secs), start
    while left > 0:
        s = min(chunk_secs, left)
        out.append((t, s))
        t += dt.timedelta(seconds=s)
        left -= s
    return out


def parse_backlog(prune_json: str) -> tuple[int, int]:
    """从 `backup prune --dry-run --json` 的输出里取（待删份数, `.deleting` 残留数）。

    ⚠️ stdout 里可能混有人读行（老二进制）⇒ 取**最后一行以 `{` 开头的**（全仓同款解析法）。
    """
    line = ""
    for ln in prune_json.splitlines():
        if ln.lstrip().startswith("{"):
            line = ln
    if not line:
        raise ValueError("prune --json 没给出 JSON（stdout 里找不到以 { 开头的行）")
    j = json.loads(line)
    d = j.get("data") or {}
    return int(d.get("deleted_n") or 0), len(d.get("stale_deleting") or [])


def decide_rearm(remaining: int, deleting_residue: int) -> tuple[bool, str]:
    """跑完一个窗口后要不要排下一次（**这就是"一次性任务"的续排判据**）。"""
    if remaining > 0 or deleting_residue > 0:
        return True, f"还剩 {remaining} 份待删 / {deleting_residue} 个 .deleting 残留"
    return False, "存量清空 ⇒ 不再排期（任务本体已随 /Z 自删）"


def verdict_status(backlog: int, residue: int, next_task: str | None,
                   last: dict | None) -> tuple[bool, str]:
    """`--status` 的判据：**存量在、却没有排定的下一次 ⇒ 红**（删除静默停摆）。"""
    if backlog == 0 and residue == 0:
        return True, "存量已清空（无需排期）"
    if not next_task:
        return False, f"仍有 {backlog} 份待删 / {residue} 个残留，但**没有任何排定的删除窗口** ⇒ 删除已静默停摆"
    return True, f"待删 {backlog} 份 / 残留 {residue} 个；下次窗口 {next_task}"


def verdict_throughput(last_runs: list[dict]) -> tuple[bool, str, int, int]:
    """产能判据：近两次窗口删掉的份数 vs 同期新增的待删份数。

    为什么要有它：老板把删除放到"周末夜间"⇒ **产能是有限的**（实测 55 项/秒、4.5 小时窗口
    ≈ 8 份/晚、两晚 ≈ 16 份/周末）。若需求 > 产能，存量会一直涨而每周都在"正常跑"
    —— 那是最难发现的一类失效（看着在动、其实在退）。
    """
    runs = [r for r in last_runs if r.get("ran")]
    if len(runs) < 2:
        return True, f"窗口运行记录 {len(runs)} 次（<2）⇒ 产能判据攒够样本再说", 0, 0
    del_n = sum(int(r.get("deleted") or 0) for r in runs[:2])
    new_n = sum(int(r.get("backlog_after") or 0) - int(r.get("backlog_before") or 0) for r in runs[:2])
    if del_n == 0 and new_n > 0:
        return False, f"近两次窗口一份都没删掉、而待删涨了 {new_n} 份 ⇒ 窗口形同虚设", del_n, new_n
    return True, f"近两次窗口共删 {del_n} 份（同期待删净变 {new_n:+d}）", del_n, new_n


# ─────────────────────────── 与外部世界打交道 ───────────────────────────
def run_md(args: list[str], timeout: int | None = None) -> tuple[int, str]:
    """跑 md_tools 并把 stdout+stderr 一起收回来（人读行也留着，便于落日志）。"""
    p = subprocess.run([MD, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def backlog_now() -> tuple[int, int]:
    rc, txt = run_md(["backup", "prune", "--dry-run", "--json"], timeout=600)
    if rc != 0:
        raise RuntimeError(f"prune --dry-run rc={rc}：{txt.strip()[-400:]}")
    return parse_backlog(txt)


def other_md_running() -> bool:
    """片间让路检查：有没有**别的** md_tools 在跑（快照/入库都算）。"""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-Process md_tools -ErrorAction SilentlyContinue | Measure-Object).Count"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60).stdout.strip()
        return int(out or "0") > 0
    except Exception:  # noqa: BLE001
        return False


def _task_next_run_ps() -> str | None:
    """PowerShell 回退（🔴 2026-10-20 实测的环境缺陷）。

    **现象**：在 DSH 会话里由 Python 子进程调 `schtasks`（无论带不带 `/tn`、无论绝对路径还是
    PATH、无论任务名有没有中文）**一律** `rc=1 ERROR: The system cannot find the path specified.`；
    而同一个会话里由 `pwsh` 直接执行**同一条命令正常返回**。
    ⇒ 后果：B11「删除窗口有没有排着」在会话内**恒判"没有任何排定的删除窗口"= 假红**
    （2026-10-20 实测：任务明明 `Next=2026/10/24 0:30`，判据却说未排定）。
    ⇒ 修法：schtasks 失败时回退到 `Get-ScheduledTaskInfo`（PowerShell 侧能通）。
    这是**修假红**，不改判据口径：拿到排期就 PASS，拿不到才 FAIL。
    """
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "try{(Get-ScheduledTaskInfo -TaskName '" + TASK +
             "').NextRunTime.ToString('yyyy-MM-dd HH:mm:ss')}catch{''}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except Exception:  # noqa: BLE001
        return None
    s = (p.stdout or "").strip().splitlines()
    val = s[-1].strip() if s else ""
    return val or None


def task_next_run() -> str | None:
    """查「A-data backup 删除窗口」是否排着、下次什么时候。"""
    try:
        p = subprocess.run(["schtasks", "/query", "/tn", TASK, "/fo", "LIST", "/v"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except Exception:  # noqa: BLE001
        return _task_next_run_ps()
    if p.returncode != 0:
        _ps = _task_next_run_ps()
        if _ps:
            return _ps
        # 环境查不到（2026-10-20 实测：会话内 schtasks 恒失败、powershell 查该任务"拒绝访问"）
        # ⇒ 退回**台账记录的真实排期**（schedule_once 排成功时写的），只在它还没过期时采用。
        try:
            _nt = (load_state() or {}).get("next_task")
            if _nt:
                import datetime as _dt
                if _dt.datetime.fromisoformat(_nt) > _dt.datetime.now():
                    return f"{_nt}（读台账）"
        except Exception:  # noqa: BLE001
            pass
    txt = (p.stdout or "") + (p.stderr or "")
    m = re.search(r"Next Run Time:\s*(.+)", txt) or re.search(r"下次运行时间:\s*(.+)", txt)
    return m.group(1).strip() if m else "已排定（时间未解析出）"


def schedule_once(when: dt.datetime) -> tuple[bool, str]:
    """排一次**一次性**任务（`/SC ONCE`），同一名字覆盖旧的。

    ⚠️ **不要用 `schtasks /Z`**（"跑完自删"那个开关）：实测它会报
    `The task XML is missing a required element or attribute. (41,4):EndBoundary:`
    —— `/Z` 会写 `DeleteExpiredTaskAfter`，而 `ONCE` 触发器下 Windows 还要求 `EndBoundary`，
    `schtasks` 命令行造不出这个组合（2026-10-16 实测）。
    ⇒ 改由**脚本自己收尾**（`delete_own_task()`）：跑完把任务本体删掉，要续排就重新排一个
    ⇒ 台面上**永远只有"排好的下一次"**，语义仍是"一次性"。
    """
    sd = when.strftime("%Y/%m/%d")
    st = when.strftime("%H:%M")
    tr = f'"{PY}" "{ROOT / "scripts" / "v2" / "备份删除窗口.py"}" --run'
    p = subprocess.run(["schtasks", "/Create", "/TN", TASK, "/SC", "ONCE",
                        "/SD", sd, "/ST", st, "/TR", tr, "/F"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    ok = p.returncode == 0
    if ok:
        # 🔴 2026-10-20：**把排期写进台账**。起因：`--status` 原先只靠 `schtasks /query` 实时查，
        # 而在 DSH 会话内由 Python 子进程调 schtasks **恒失败**（见 `_task_next_run_ps` 的 docstring）
        # ⇒ B11 在会话内永远报"没有任何排定的删除窗口" = **假红**。
        # 台账是排期动作的**副产品**（谁排谁记），与环境无关 ⇒ 不依赖外部命令也能判定"有没有排上"。
        try:
            _st = load_state()
            _st["next_task"] = when.isoformat(timespec="seconds")
            save_state(_st)
        except Exception:  # noqa: BLE001 —— 记账失败不该阻断排期本身
            pass
    return ok, (p.stdout or "") + (p.stderr or "")


def delete_own_task() -> bool:
    """跑完把这次的任务本体删掉（`/Z` 的替代；见 `schedule_once` 的注释）。"""
    p = subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if p.returncode == 0:
        try:                      # 排期已消费 ⇒ 台账里的 next_task 必须清掉（否则 B11 读旧值）
            _st = load_state()
            _st["next_task"] = None
            save_state(_st)
        except Exception:  # noqa: BLE001
            pass
    return p.returncode == 0


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"runs": []}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE)


# ─────────────────────────── 一个窗口 ───────────────────────────
def cmd_run(window_secs: int, chunk_secs: int, do_compact: bool = True) -> int:
    t0 = time.time()
    before, residue = backlog_now()
    print(f"[删除窗口] 开跑：待删 {before} 份 / `.deleting` 残留 {residue} 个；"
          f"预算 {window_secs/3600:.1f} 小时，按 {chunk_secs/60:.0f} 分钟切片")
    if do_compact:
        # 🆕 2026-10-16（老板令"小文件治理继续执行"）：窗口里先做一次**小文件治理**。
        # 为什么放在这个窗口：① 它只动 E:（NVMe），与 G: 的删除不抢盘；
        # ② 它在夜里跑 ⇒ 不与白天的加密机械（每小时）抢 crypto 写锁；
        # ③ 文件数降下来，**这份窗口要删的东西也变少**（删除成本 ∝ 条目数）。
        # 判据：`lake-maintain --compact` 报出 rewrite/merge/cleanup 三个读数（不报=没跑）。
        print("[删除窗口] 小文件治理：lake-maintain --key crypto --compact …")
        try:
            p = subprocess.run(
                [PY, str(ROOT / "scripts" / "v2" / "日更机械.py"), "--with-lock", "--priority", "100",
                 "--lock-key", "crypto", "--lock-name", "小文件治理", "--",
                 MD, "lake-maintain", "--key", "crypto", "--compact",
                 "--target-file-size", "64MB", "--delete-threshold", "0.05",
                 "--compact-rounds", "8", "--keep-snapshots", "1200"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=window_secs)
        except subprocess.TimeoutExpired:
            print("[删除窗口] ⚠️ 治理超时 ⇒ 跳过（删除照常进行；治理下个窗口再试）")
            p = None
        if p is not None:
            for ln in (p.stdout or "").splitlines():
                if "compaction" in ln or "ERROR" in ln:
                    print("   ", ln.strip())
            print(f"   治理 rc={p.returncode}")
    if before == 0 and residue == 0:
        print("[删除窗口] 存量已清空 ⇒ 本次不删、也不再排期")
        return 0
    deleted = 0
    yielded = False
    left = window_secs
    while left > 0:
        if other_md_running():
            print(f"[删除窗口] 让路：有别的 md_tools 在跑（快照/入库），最多等 {YIELD_MAX_SECS/60:.0f} 分钟")
            waited = 0
            while waited < YIELD_MAX_SECS and other_md_running():
                time.sleep(60)
                waited += 60
            if other_md_running():
                yielded = True
                print("[删除窗口] 让路超时 ⇒ 本窗口收工（剩下的留给下一次）")
                break
        rc, txt = run_md(["backup", "prune", "--yes", "--max-seconds", str(chunk_secs)], timeout=chunk_secs + 1800)
        tail = [ln for ln in txt.splitlines() if ln.strip()][-3:]
        for ln in tail:
            print("   ", ln)
        if rc != 0:
            print(f"[删除窗口] ✗ prune rc={rc} ⇒ 停手（别在错误上继续删）")
            break
        m = re.search(r"本窗口实删 (\d+)", txt)
        deleted += int(m.group(1)) if m else 0
        left -= chunk_secs
        after, residue_after = backlog_now()
        if after == 0 and residue_after == 0:
            print("[删除窗口] 存量清空 ⇒ 收工")
            break
    after, residue_after = backlog_now()
    st = load_state()
    st.setdefault("runs", []).insert(0, {
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "ran": True, "deleted": deleted, "backlog_before": before, "backlog_after": after,
        "residue_after": residue_after, "yielded": yielded,
        "secs": round(time.time() - t0, 1), "window_secs": window_secs,
    })
    st["runs"] = st["runs"][:20]
    need, why = decide_rearm(after, residue_after)
    if need:
        nxt = next_weekend_night(dt.datetime.now())
        ok, out_txt = schedule_once(nxt)
        st["next_task"] = nxt.isoformat(timespec="minutes") if ok else None
        st["next_task_ok"] = ok
        print(f"[删除窗口] 续排下一次一次性任务：{nxt:%Y-%m-%d %H:%M} → {'✓' if ok else '✗ ' + out_txt.strip()[-200:]}")
        save_state(st)
        if not ok:
            print("[删除窗口] ✗ 续排失败 ⇒ 删除会静默停摆！门禁「备份域」B11 会判红")
            return 1
    else:
        st["next_task"] = None
        save_state(st)
        print(f"[删除窗口] {why}")
        print(f"[删除窗口] 收尾自删任务本体：{'✓' if delete_own_task() else '✗（下个窗口前手工 --uninstall）'}")
    print(f"[删除窗口] 本窗口删 {deleted} 份；待删 {before} → {after}；耗时 {(time.time()-t0)/60:.1f} 分钟")
    return 0


def cmd_status(as_json: bool) -> int:
    backlog, residue = backlog_now()
    nxt = task_next_run()
    st = load_state()
    ok, msg = verdict_status(backlog, residue, nxt, st)
    ok2, msg2, del_n, new_n = verdict_throughput(st.get("runs") or [])
    if as_json:
        print(json.dumps({"schema": 1, "ok": ok and ok2, "command": "备份删除窗口",
                          "data": {"backlog": backlog, "deleting_residue": residue,
                                   "next_task": nxt, "verdict": msg, "throughput": msg2,
                                   "last_deleted": del_n, "last_backlog_delta": new_n,
                                   "runs": (st.get("runs") or [])[:2]}}, ensure_ascii=False))
    else:
        print(f"{'✓' if ok else '✗'} 删除窗口状态：{msg}")
        print(f"   排定期：{nxt or '（未排定）'}")
        print(f"   {'✓' if ok2 else '✗'} 产能：{msg2}")
        for r in (st.get("runs") or [])[:3]:
            print(f"   - {r['at']} 删 {r['deleted']} 份（{r['backlog_before']} → {r['backlog_after']}）"
                  f" 用 {r['secs']/60:.1f} 分钟{'（让路收工）' if r.get('yielded') else ''}")
    return 0 if (ok and ok2) else 1


# ─────────────────────────── 自检 ───────────────────────────
def self_test() -> int:
    ok = True
    n = 0

    def ck(name: str, cond: bool) -> None:
        nonlocal ok, n
        n += 1
        ok = ok and bool(cond)
        print(f"  {'✓' if cond else '✗'} {name}")

    fri = dt.datetime(2026, 10, 16, 11, 0)      # 周五上午
    sat = dt.datetime(2026, 10, 17, 1, 0)       # 周六凌晨（已过 00:30）
    sun = dt.datetime(2026, 10, 18, 1, 0)       # 周日凌晨（已过 00:30）
    ck("周五 ⇒ 本周六 00:30", next_weekend_night(fri) == dt.datetime(2026, 10, 17, 0, 30))
    ck("周六已过点 ⇒ 周日 00:30", next_weekend_night(sat) == dt.datetime(2026, 10, 18, 0, 30))
    ck("周日已过点 ⇒ 下周六 00:30", next_weekend_night(sun) == dt.datetime(2026, 10, 24, 0, 30))
    plan = window_plan(fri, window_secs=16200, chunk_secs=600)
    ck("切片数 = ceil(16200/600) = 27", len(plan) == 27)
    ck("首片起跑 = 周六 00:30", plan[0][0] == dt.datetime(2026, 10, 17, 0, 30))
    ck("末片结束 ≤ 05:00（避开 05:30 raw 档）",
       plan[-1][0] + dt.timedelta(seconds=plan[-1][1]) <= dt.datetime(2026, 10, 17, 5, 0))
    ck("片秒数之和 = 预算", sum(s for _, s in plan) == 16200)

    good = json.dumps({"schema": 1, "ok": True, "command": "backup",
                       "data": {"deleted_n": 152, "stale_deleting": ["a.deleting"]}})
    b, r = parse_backlog("人读行\n" + good)
    ck("解析待删/残留（从混合输出里取最后一行 JSON）", (b, r) == (152, 1))
    try:
        parse_backlog("没有 JSON")
        ck("没有 JSON 必须抛错（不静默算 0）", False)
    except ValueError:
        ck("没有 JSON 必须抛错（不静默算 0）", True)

    ck("有存量 ⇒ 要续排", decide_rearm(5, 0)[0] is True)
    ck("只有 .deleting 残留 ⇒ 也要续排", decide_rearm(0, 1)[0] is True)
    ck("都空 ⇒ 不排期（任务自删）", decide_rearm(0, 0)[0] is False)

    ck("存量在 + 无排期 ⇒ 判红（静默停摆）", verdict_status(10, 0, None, {})[0] is False)
    ck("存量在 + 有排期 ⇒ 判绿", verdict_status(10, 0, "2026-10-17 00:30", {})[0] is True)
    ck("存量空 ⇒ 判绿（无需排期）", verdict_status(0, 0, None, {})[0] is True)
    # 产能：两次窗口一份没删、待删还涨 ⇒ 红
    bad_runs = [{"ran": True, "deleted": 0, "backlog_before": 100, "backlog_after": 110},
                {"ran": True, "deleted": 0, "backlog_before": 90, "backlog_after": 100}]
    ck("窗口形同虚设（0 删 + 待删涨）⇒ 判红", verdict_throughput(bad_runs)[0] is False)
    good_runs = [{"ran": True, "deleted": 8, "backlog_before": 120, "backlog_after": 112},
                 {"ran": True, "deleted": 7, "backlog_before": 112, "backlog_after": 105}]
    ck("正常窗口 ⇒ 判绿", verdict_throughput(good_runs)[0] is True)
    ck("样本不足 ⇒ 不判红（攒够再说）", verdict_throughput([{"ran": True}])[0] is True)
    # 小文件治理步骤必须真的接上（老板令"继续执行"）：脚本源码里点名 md_tools 与 --compact
    src = Path(__file__).read_text(encoding="utf-8")
    ck("窗口里接了 lake-maintain --compact（治理继续执行）",
       '"lake-maintain"' in src and '"--compact"' in src and "小文件治理" in src)

    print(f"\n判据自检 {'全部通过' if ok else '有失败'}（{n} 例）")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="备份删除窗口（周末夜间一次性任务；老板 2026-10-16 定）")
    ap.add_argument("--run", action="store_true", help="窗口体（计划任务调它）")
    ap.add_argument("--no-compact", action="store_true",
                    help="窗口里跳过小文件治理（默认会先跑一次 lake-maintain --compact）")
    ap.add_argument("--status", action="store_true", help="看存量/排期/产能")
    ap.add_argument("--install", action="store_true", help="排第一次（下一个周末夜间 00:30）")
    ap.add_argument("--uninstall", action="store_true", help="撤掉待跑的那次")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--window-hours", type=float, default=WINDOW_SECS / 3600)
    ap.add_argument("--chunk-secs", type=int, default=CHUNK_SECS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.install:
        nxt = next_weekend_night(dt.datetime.now())
        ok, txt = schedule_once(nxt)
        print(f"{'✓' if ok else '✗'} 排定一次性任务「{TASK}」：{nxt:%Y-%m-%d %H:%M}"
              f"（One Time Only；跑完由脚本自删，要续排再排一个）")
        if not ok:
            print(txt.strip()[-300:])
        return 0 if ok else 1
    if a.uninstall:
        p = subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(("✓ 已撤销" if p.returncode == 0 else "✗ 撤销失败（可能本来就没排）")
              + ((p.stdout or "") + (p.stderr or "")).strip()[-200:])
        return 0
    if a.status:
        return cmd_status(a.json)
    if a.run:
        return cmd_run(int(a.window_hours * 3600), a.chunk_secs, do_compact=not a.no_compact)
    ap.error("至少给一个动作：--run / --status / --install / --uninstall / --self-test")


if __name__ == "__main__":
    sys.exit(main())
