#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""调度引擎存活 —— data-daily 调度引擎「还活着吗」的独立判据（DEF-20261220-01）。

## 为什么需要它（2026-12-20）

`data-daily` 调度引擎 12-16 02:36 启动后即死，**5 天没人拉起**；而所有既有判据都跑在链内
（门禁由 rawbackfill 的 b4 驱动、日更自动化体检由 ingest/derive 的 0 步驱动）⇒ **链停了判据也停**，
没有任何东西发现 `runs.jsonl` 已 5 天没有新行。本域**独立于调度**：不读链的结果，只读引擎自己的账：

  · `runs.jsonl`      —— 最近一条终态记录的 endedAt（连续 >24h 无记录 ⇒ 红）
  · `engine.lock`     —— 持锁 pid 是否还活着（pid 已死 ⇒ 红；缺锁 ⇒ 红）
  · `scheduler.log`   —— 最近一行的时间（只报、不单独判红；给归因用）

判定：`runs_fresh` 与 `engine_lock` 两条都过 ⇒ PASS（rc=0）；任一不过 ⇒ FAIL（rc=1）+ 点名。
阈值 `--max-age-hours` 缺省 24（acceptance 原文：「runs.jsonl 连续 24h 无记录 ⇒ 某个判据判红」）。

用法：
    %PY% scripts\\v2\\质检\\调度引擎存活.py             # 人读（10:00 轮首屏第一条）
    %PY% scripts\\v2\\质检\\调度引擎存活.py --json       # 机器读（envelope schema=1）
    %PY% scripts\\v2\\质检\\调度引擎存活.py --self-test  # 临时目录夹具自检（红/绿/边界都验）
rc：0 = 引擎活着且 runs 新鲜；1 = 判红（停摆/陈旧/缺件 fail-closed）；2 = 用法错误。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from _cli import emit_envelope                                        # noqa: E402

COMMAND = "调度引擎存活"
DEFAULT_MAX_AGE_HOURS = 24.0

# 调度账本所在目录：HOST 的 DSH_HOME（缺省 ~/.dsh）下的 storages/data-daily
def default_state_dir() -> Path:
    home = os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
    return Path(home) / "storages" / "data-daily"


def pid_alive(pid: int) -> bool:
    """pid 是否存活（Windows：`os.kill(pid,0)` 会 TerminateProcess 杀进程，绝不能用）。

    实现：`OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess == 259`。
    拿不到句柄（不存在 / 无权限）⇒ False（fail-closed：当作死了）。
    """
    if not pid or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return False


def last_nonempty_line(path: Path, max_bytes: int = 262144) -> str | None:
    """只从文件尾部读一段（runs.jsonl 9MB 级，不整份读进内存），取最后一条非空行。"""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size == 0:
        return None
    start = max(0, size - max_bytes)
    try:
        with open(path, "rb") as f:
            f.seek(start)
            chunk = f.read(size - start)
    except OSError:
        return None
    text = chunk.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return None


def read_last_run(runs_path: Path) -> tuple[float | None, str | None, str | None]:
    """→ (endedAt ms, runId, 错误说明)。读不到/解析不了 ⇒ (None, None, why)（fail-closed）。"""
    line = last_nonempty_line(runs_path)
    if line is None:
        return None, None, f"runs.jsonl 不存在或为空：{runs_path}"
    try:
        rec = json.loads(line)
    except Exception as e:  # noqa: BLE001
        return None, None, f"runs.jsonl 末行不是合法 JSON：{e}"
    ts = rec.get("endedAt") or rec.get("startedAt")
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None, None, "runs.jsonl 末行缺 endedAt/startedAt"
    return float(ts), rec.get("runId"), None


def read_engine_lock(lock_path: Path) -> tuple[dict | None, str | None]:
    try:
        doc = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"engine.lock 不存在：{lock_path}"
    except Exception as e:  # noqa: BLE001
        return None, f"engine.lock 读不出/解析失败：{e}"
    if not isinstance(doc, dict) or not isinstance(doc.get("pid"), int):
        return None, "engine.lock 缺 pid 字段"
    return doc, None


def read_scheduler_last_line(log_path: Path) -> tuple[float | None, str | None, str | None]:
    """scheduler.log 末行 → (epoch 秒, 原文, 错误说明)。时间取行首 `YYYY-MM-DD HH:MM:SS`（本机 +08:00）。"""
    line = last_nonempty_line(log_path)
    if line is None:
        return None, None, f"scheduler.log 不存在或为空：{log_path}"
    try:
        dt = _dt.datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
        return dt.timestamp(), line, None
    except Exception as e:  # noqa: BLE001
        return None, line, f"scheduler.log 末行时间解析失败：{e}"


def evaluate(state_dir: Path, now_s: float, max_age_hours: float) -> dict:
    """纯读判定（不写任何东西）。→ 结果 dict（含 checks / failed / verdict）。

    now_s 是 epoch 秒；阈值 = max_age_hours。**24h 边界**：age <= 阈值 ⇒ 过；age > 阈值 ⇒ 红。
    """
    runs_path = state_dir / "runs.jsonl"
    lock_path = state_dir / "engine.lock"
    log_path = state_dir / "scheduler.log"

    checks: list[dict] = []

    ts_ms, run_id, runs_err = read_last_run(runs_path)
    if ts_ms is None:
        checks.append({"id": "runs_fresh", "ok": False,
                       "why": f"runs 判不了（fail-closed）：{runs_err}"})
        age_h = None
        last_run_txt = None
    else:
        age_h = max(0.0, (now_s - ts_ms / 1000.0) / 3600.0)
        last_run_txt = _dt.datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d %H:%M:%S")
        ok = age_h <= max_age_hours
        checks.append({"id": "runs_fresh", "ok": ok,
                       "why": (f"runs.jsonl 最近一条 {last_run_txt}（runId={run_id}，"
                               f"{age_h:.1f}h 前，阈值 {max_age_hours:g}h）"
                               + ("" if ok else " ⇒ 连续超阈值无记录"))
                       })

    lock, lock_err = read_engine_lock(lock_path)
    lock_info: dict = {"exists": lock is not None}
    if lock is None:
        checks.append({"id": "engine_lock", "ok": False, "why": f"引擎锁异常：{lock_err}"})
    else:
        pid = int(lock["pid"])
        alive = pid_alive(pid)
        lock_info.update({"pid": pid, "alive": alive,
                          "engineId": lock.get("engineId"),
                          "startedAt": lock.get("startedAt")})
        checks.append({"id": "engine_lock", "ok": alive,
                       "why": (f"engine.lock pid={pid} 活着" if alive
                               else f"engine.lock pid={pid} 已不在（调度引擎死了）")})

    sched_ts, sched_line, sched_err = read_scheduler_last_line(log_path)
    sched_age_h = None
    if sched_ts is not None:
        sched_age_h = max(0.0, (now_s - sched_ts) / 3600.0)

    failed = [c["id"] for c in checks if not c["ok"]]
    ok = not failed
    verdict = ("✅ 调度引擎活着且 runs 新鲜" if ok
               else "❌ 调度引擎异常：" + "；".join(c["why"] for c in checks if not c["ok"]))

    return {
        "state_dir": str(state_dir),
        "checked_at": _dt.datetime.fromtimestamp(now_s).strftime("%Y-%m-%d %H:%M:%S"),
        "max_age_hours": max_age_hours,
        "last_run_at": last_run_txt,
        "last_run_age_h": None if age_h is None else round(age_h, 2),
        "engine_lock": lock_info,
        "scheduler_last_at": (None if sched_ts is None else
                              _dt.datetime.fromtimestamp(sched_ts).strftime("%Y-%m-%d %H:%M:%S")),
        "scheduler_last_age_h": None if sched_age_h is None else round(sched_age_h, 2),
        "scheduler_last_line": (sched_line or sched_err or "")[:200],
        "checks": checks,
        "failed": failed,
        "verdict": verdict,
    }


def render(res: dict) -> None:
    print(f"[{COMMAND}] {res['checked_at']}  账本目录 {res['state_dir']}")
    for c in res["checks"]:
        print(("  ✓ " if c["ok"] else "  ✗ ") + c["id"] + "：" + c["why"])
    print(f"  · scheduler.log 最近一行：{res['scheduler_last_at'] or '—'}"
          + (f"（{res['scheduler_last_age_h']}h 前）" if res.get("scheduler_last_age_h") is not None else ""))
    print(res["verdict"])


def self_test() -> int:
    """临时目录夹具：正例 + 三红（runs 超 24h / pid 已死 / 缺锁）+ 边界（24h 内过、24h 外红）。"""
    ok_all = True

    def ck(name: str, cond: bool) -> None:
        nonlocal ok_all
        ok_all = ok_all and bool(cond)
        print(("  [OK] " if cond else "  [FAIL] ") + name)

    now = 1_800_000_000.0
    with tempfile.TemporaryDirectory(prefix="sched_alive_") as td:
        d = Path(td)
        (d / "scheduler.log").write_text(
            _dt.datetime.fromtimestamp(now - 60).strftime("%Y-%m-%d %H:%M:%S +08:00 [info] x\n"),
            encoding="utf-8")

        def write_case(age_h: float, pid: int | None) -> None:
            ended = int((now - age_h * 3600) * 1000)
            (d / "runs.jsonl").write_text(json.dumps(
                {"runId": "t-1", "task": "review-ingest", "startedAt": ended - 1000,
                 "endedAt": ended, "status": "success"}) + "\n", encoding="utf-8")
            if pid is None:
                (d / "engine.lock").unlink(missing_ok=True)
            else:
                (d / "engine.lock").write_text(json.dumps(
                    {"engineId": "e1", "pid": pid, "startedAt": 1}), encoding="utf-8")

        write_case(1.0, os.getpid())
        r = evaluate(d, now, DEFAULT_MAX_AGE_HOURS)
        ck("正例：runs 1h 前 + pid 活着 ⇒ PASS", r["failed"] == [])

        write_case(30.0, os.getpid())
        r = evaluate(d, now, DEFAULT_MAX_AGE_HOURS)
        ck("负例①：runs 30h 前 ⇒ runs_fresh 红（rc 应为 1）",
           r["failed"] == ["runs_fresh"])

        write_case(23.9, os.getpid())
        ck("边界①：23.9h ⇒ PASS", evaluate(d, now, DEFAULT_MAX_AGE_HOURS)["failed"] == [])
        write_case(24.1, os.getpid())
        ck("边界②：24.1h ⇒ 红", evaluate(d, now, DEFAULT_MAX_AGE_HOURS)["failed"] == ["runs_fresh"])

        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        dead_pid = p.pid
        write_case(1.0, dead_pid)
        r = evaluate(d, now, DEFAULT_MAX_AGE_HOURS)
        ck("负例②：engine.lock pid 已死 ⇒ engine_lock 红", r["failed"] == ["engine_lock"])

        write_case(1.0, None)
        r = evaluate(d, now, DEFAULT_MAX_AGE_HOURS)
        ck("负例③：缺 engine.lock ⇒ engine_lock 红（fail-closed）", r["failed"] == ["engine_lock"])

        # 负例④：runs.jsonl 不存在 ⇒ fail-closed 红（不许静默当"没数据所以通过"）
        write_case(1.0, os.getpid())
        (d / "runs.jsonl").unlink()
        r = evaluate(d, now, DEFAULT_MAX_AGE_HOURS)
        ck("负例④：runs.jsonl 缺失 ⇒ runs_fresh 红（fail-closed）", r["failed"] == ["runs_fresh"])

        ck("pid_alive：本进程 ⇒ True", pid_alive(os.getpid()) is True)
        ck("pid_alive：不存在的 pid ⇒ False", pid_alive(999999) is False)

    print("==> 自检 " + ("PASS" if ok_all else "FAIL"))
    return 0 if ok_all else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="data-daily 调度引擎存活判据（独立于调度）")
    ap.add_argument("--json", action="store_true", help="机器视图（envelope schema=1）")
    ap.add_argument("--state-dir", default=None,
                    help="调度账本目录（缺省 DSH_HOME/storages/data-daily）")
    ap.add_argument("--max-age-hours", type=float, default=DEFAULT_MAX_AGE_HOURS,
                    help="runs.jsonl 最近一条的最大龄期（小时，缺省 24）")
    ap.add_argument("--now-s", type=float, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--self-test", action="store_true", help="夹具自检（不读产线账本）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if a.self_test:
        rc = self_test()
        if a.json:
            emit_envelope(COMMAND, rc == 0, data={"self_test": "PASS" if rc == 0 else "FAIL"})
        return rc
    if a.max_age_hours <= 0:
        print("bad_args：--max-age-hours 必须 > 0", file=sys.stderr)
        return 2
    state_dir = Path(a.state_dir) if a.state_dir else default_state_dir()
    now_s = a.now_s if a.now_s is not None else _dt.datetime.now().timestamp()
    res = evaluate(state_dir, now_s, float(a.max_age_hours))
    ok = not res["failed"]
    if a.json:
        emit_envelope(COMMAND, ok, data=res)
    else:
        render(res)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
