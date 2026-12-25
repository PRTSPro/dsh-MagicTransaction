#!/usr/bin/env python
"""重活前置检查 —— **任何重 IO / 长任务起手前的第一条命令**。

由来（2026-12-13~15 连续三次同类事故）：起备份 / 起质检 / 起门禁前没查"有没有别的东西正在跑"，
两个重活抢同一块 G: 机械盘 ⇒ 速度掉到 1/35（12-14 02:4x 实测：851 MB / 10 分钟，按 900,456
文件估要 25 小时）。「三查」只写进文档不够 —— 必须有一条命令能被复制粘贴、能返回 rc。

查四项（全部只读，秒级）：
  1. **门禁锁** `_state\\门禁.lock`：存在 + pid 存活 ⇒ 重活（门禁/质检/备份）一律让路；
  2. **md_tools 进程**：快照/备份/verify 正在跑 ⇒ 不许再起第二个 md_tools 长任务；
  3. **日更机械长步**：`_state\\日更\\.mech.lock*` 有活 pid ⇒ 数据链在写，别抢盘；
  4. **内存**：`内存守卫.py --check` 的读数（>85% ⇒ 不许起重活）。

用法：
    %PY% scripts\\v2\\质检\\重活前置检查.py            # 人读
    %PY% scripts\\v2\\质检\\重活前置检查.py --json      # 机器读（envelope schema=1）
    %PY% scripts\\v2\\质检\\重活前置检查.py --self-test # 纯函数自检

rc：0 = 可以起（无阻塞）；1 = **有阻塞，别起**；2 = 用法错误。
⚠️ 它只**报告**，不 kill、不删锁、不改任何状态 —— 处置仍归人/轮次。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # scripts\v2
from 路径 import ROOT                                              # noqa: E402（路径单一来源，D1）
from _cli import emit_envelope, guard_argv                         # noqa: E402（CLI 契约：--help/未知旗标拒绝/D3 共享 envelope）

STATE = ROOT / "_state"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_KNOWN_FLAGS = ("--json", "--self-test", "--help", "-h")


# ---------------------------------------------------------------- 纯函数（可自检）

def pid_alive(pid: int) -> bool:
    """pid 是否存活（Windows：`tasklist /FI` 太慢，用 os.kill(pid,0) 语义的 ctypes 替代）。

    实现：`OpenProcess` 拿句柄；拿不到 ⇒ 不存在（或没权限，同样当"不可用"处理）。
    """
    if not pid or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            STILL_ACTIVE = 259
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except Exception:                                              # noqa: BLE001
        return False


LOCK_RE = re.compile(r"pid\D{0,4}(\d+)")


def parse_lock_pid(text: str) -> int | None:
    """从锁文件正文里取 pid（兼容 `pid=123` / `{"pid":123}` / 纯数字）。"""
    t = str(text or "")
    m = LOCK_RE.search(t)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"\s*(\d+)\s*", t)
    return int(m.group(1)) if m else None


def verdict(blockers: list[str]) -> tuple[bool, str]:
    """→ (能不能起, 人读结论)。纯函数，自检直接喂夹具。"""
    if blockers:
        return False, "❌ 不要起：%d 项阻塞（%s）" % (len(blockers), "；".join(blockers))
    return True, "✅ 可以起：四项全清（门禁锁 / md_tools / 日更长步 / 内存）"


# ---------------------------------------------------------------- 检查项

def check_gate_lock() -> dict:
    p = STATE / "门禁.lock"
    if not p.exists():
        return {"id": "gate_lock", "ok": True, "why": "无锁"}
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:                                          # noqa: BLE001
        return {"id": "gate_lock", "ok": False, "why": "锁文件读不出：%s" % e}
    pid = parse_lock_pid(txt)
    if pid is None:
        return {"id": "gate_lock", "ok": False, "why": "锁文件在但读不出 pid（%r）" % txt[:60]}
    alive = pid_alive(pid)
    return {"id": "gate_lock", "ok": not alive,
            "why": ("门禁/质检在跑 pid=%d（活着）" % pid) if alive else ("陈旧锁 pid=%d 已死 ⇒ 可起（建议顺手清）" % pid),
            "pid": pid, "alive": alive}


def check_md_tools(ps_output: str | None = None) -> dict:
    if ps_output is None:
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "Get-Process md_tools -ErrorAction SilentlyContinue | "
                                "Select-Object -ExpandProperty Id"],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=20)
            ps_output = r.stdout or ""
        except Exception as e:                                      # noqa: BLE001
            return {"id": "md_tools", "ok": False, "why": "查不出 md_tools 进程：%s（fail-closed）" % e}
    pids = [int(x) for x in re.findall(r"\d+", ps_output)]
    return {"id": "md_tools", "ok": not pids,
            "why": ("md_tools 在跑 pid=%s" % pids) if pids else "无 md_tools 进程", "pids": pids}


def check_mech_locks() -> dict:
    locks = sorted(STATE.glob("日更/.mech.lock*"))
    live = []
    for p in locks:
        try:
            pid = parse_lock_pid(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:                                           # noqa: BLE001
            pid = None
        if pid and pid_alive(pid):
            live.append((p.name, pid))
    return {"id": "mech_lock", "ok": not live,
            "why": ("日更机械在写 %s" % live) if live else "无活的日更写锁", "live": live}


def check_memory() -> dict:
    p = ROOT / "scripts" / "v2" / "内存守卫.py"
    if not p.exists():
        return {"id": "memory", "ok": True, "why": "内存守卫不存在（跳过）"}
    try:
        r = subprocess.run([str(PY), str(p), "--check"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        ok = r.returncode == 0
        tail = (r.stdout or r.stderr or "").strip().splitlines()
        return {"id": "memory", "ok": ok, "why": (tail[-1] if tail else "无输出")[:160], "rc": r.returncode}
    except Exception as e:                                          # noqa: BLE001
        return {"id": "memory", "ok": False, "why": "内存守卫跑不起来：%s（fail-closed）" % e}


def main(argv: list[str]) -> int:
    argv = guard_argv(_KNOWN_FLAGS, __doc__, command="重活前置检查", allow_positional=False)
    as_json = "--json" in argv
    if "--self-test" in argv:
        return self_test()

    checks = [check_gate_lock(), check_md_tools(), check_mech_locks(), check_memory()]
    blockers = [c["why"] for c in checks if not c["ok"]]
    ok, msg = verdict(blockers)

    if as_json:
        emit_envelope("重活前置检查", ok,
                      data={"checks": checks, "blockers": blockers, "verdict": msg})
    else:
        print("[重活前置检查] 起长任务/重 IO 前必看")
        for c in checks:
            print(("  ✓ " if c["ok"] else "  ✗ ") + c["id"] + "：" + c["why"])
        print(msg)
    return 0 if ok else 1


def self_test() -> int:
    ok_all = True

    def ck(name, cond):
        nonlocal ok_all
        ok_all = ok_all and bool(cond)
        print(("  [OK] " if cond else "  [FAIL] ") + name)

    ck("parse_lock_pid：`pid=1234` ⇒ 1234", parse_lock_pid("pid=1234") == 1234)
    ck("parse_lock_pid：JSON `{\"pid\": 99}` ⇒ 99", parse_lock_pid('{"pid": 99}') == 99)
    ck("parse_lock_pid：纯数字 ⇒ 取该数字", parse_lock_pid(" 4321\n") == 4321)
    ck("parse_lock_pid：读不出 ⇒ None（不猜）", parse_lock_pid("nothing here") is None)
    ck("verdict：无阻塞 ⇒ 可起", verdict([])[0] is True)
    ck("verdict：有阻塞 ⇒ 不可起，且结论点名", verdict(["A", "B"])[0] is False and "A" in verdict(["A", "B"])[1])
    ck("check_md_tools：无 pid ⇒ ok", check_md_tools("")["ok"] is True)
    ck("check_md_tools：有 pid ⇒ 阻塞", check_md_tools("1234\r\n5678")["ok"] is False)
    ck("pid_alive：不存在的 pid ⇒ False", pid_alive(999999) is False)
    ck("pid_alive：本进程 ⇒ True", pid_alive(os.getpid()) is True)
    print("==> 自检 " + ("PASS" if ok_all else "FAIL"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
