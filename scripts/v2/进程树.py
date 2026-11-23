# -*- coding: utf-8 -*-
r"""进程树.py —— **Windows 进程树收尾的唯一实现**：父进程怎么死的，整棵子树都跟着死。

## 为什么要有这个文件（2026-11-19 事故）
rawbackfill 的 b2（原始层质检 全量）在 **04:38:46** 因 1200s 超时 rc=124 收工（`日更机械.py`
`_run_capture_with_heartbeat` 的 `p.kill()` 确已执行），但**两个** `原始层质检.py --json`
进程一直跑到 **07:41**（其中一个累计 **113,572 CPU 秒** ≈ 8 核连跑 3h50m），最后是老板手工杀的；
同一夜另有 3 个门禁会话各跑同一份全量质检、各自 1800s 超时 ⇒ **至少 4 份并发**。

根因**不是"忘了 kill"**（`Popen.kill()` / `subprocess.run(timeout=)` 的 kill 都执行了），是两条结构性缺陷：

1. **`kill()` 只杀直接子进程。** 只要那一刻已经有孙辈在跑（本仓真实存在：门禁域里的落地脚本会
   fire-and-forget 拉 `backup auto`、`加密重建` 会拉 `md_tools`），孙辈就活下来，而且**还握着父管道的写端**
   —— 与 2026-10-14 门禁从 `capture_output=True` 改成临时文件是同一个病灶的另一面。
2. **父进程自己被打死时，没有任何一行 Python 代码有机会执行**（插件看门狗 / 会话终止 / `job_kill` /
   `TerminateProcess`）⇒ 一切"在 `finally` 里 kill"的设计在这种死亡方式面前都不成立。

## 正解 = Job Object + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
把进程放进一个 job，并让"**最后一个 job 句柄关闭 ⇒ 内核杀掉 job 内全部进程**"。
job 句柄随进程死亡由**内核**关闭 ⇒ 父进程怎么死都不影响结论，孙辈一样被收走；
这比 `taskkill /T` 强的地方在于：`/T` 要求父**还活着**才谈得上"树"。
2026-11-19 原型实测（`工作区\原始层质检孤儿_20261119\证据_JobObject原型.txt`）：
`taskkill /F /PID <父>`（**不带** `/T`）后 **0.4 秒**内子、孙全灭。

## 两个入口
* `self_guard(name="")` —— 给**长驻编排器**（`日更机械.py` / `门禁.py`）在启动时调一次：自己进 job，
  之后所有后代自动继承。**正常退出**时 `atexit` 先摘掉 KILL_ON_JOB_CLOSE 再关句柄 ⇒
  故意 fire-and-forget 的后台件（如 `backup auto`）**照旧存活**（不改变既有语义）；
  **非正常死亡**时内核兜底，整棵子树全收。
* `kill_tree(pid)` —— 只收**一棵**子树（父还活着时才谈得上树）：`taskkill /F /T` + 轮询确认是否真没了。
* `run(argv, ...)` —— `subprocess.run` 的替身：超时时**先收子树再杀父**（避开"父已退出、孙已重挂"的竞态）。

## 开关与边界
* `ADATA_NO_PROC_JOB=1` ⇒ 全部退化成"什么都不做"（排障用；也是 `--self-test` 里「撤掉修复必须变红」的对照组）。
* 非 Windows ⇒ `self_guard()` 返回 None（无副作用）、`kill_tree()` 退化成 `os.kill`。
  本仓只跑 Windows，不为此引入依赖（pywin32 不装，全部走 ctypes）。
* **已知残余竞态（诚实登记）**：`self_guard()` 之后就绪的后代**必然**在 job 内（内核保证，无竞态）；
  而 `kill_tree(pid)` 依赖"父还活着"来枚举后代 —— 若调用时父已退出、孙辈已被重挂，就枚举不到。
  超时路径里我们**先 `taskkill /T` 再 `kill` 父**，正是为避开这个竞态；父被别人暴力杀的场景由 job 兜底。

## 用法
```python
import 进程树 as PT

PT.self_guard("日更机械")          # 进程入口调一次，之后什么都不用改
r = PT.run(argv, timeout=1200, cwd=..., env=..., stdout=f1, stderr=f2)   # 超时 ⇒ 连子树一起收
PT.kill_tree(p.pid)                # 已有 Popen（心跳式读输出）时的收尾
```

自检：`%PY% scripts\v2\进程树.py --self-test`（真起"父→子→孙"，三种收尾各验一遍）。
"""

from __future__ import annotations

import atexit
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

__all__ = ["self_guard", "kill_tree", "run", "alive", "disabled", "job_of_self", "release_guard"]

_IS_WIN = os.name == "nt"
_ENV_OFF = "ADATA_NO_PROC_JOB"          #=1 ⇒ 关闭全部守护（排障 / 自检对照组）
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259

_GUARD_JOB: int | None = None            # 本进程的守护 job（句柄）
_GUARD_ATEXIT_REGISTERED = False

if _IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                             wintypes.LPVOID, wintypes.DWORD]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.IsProcessInJob.restype = wintypes.BOOL
    _k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                    ctypes.POINTER(wintypes.BOOL)]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
else:                                    # pragma: no cover - 本仓只跑 Windows
    _k32 = None


def disabled() -> bool:
    """守护是否被环境变量关掉（`ADATA_NO_PROC_JOB=1`）。"""
    return os.environ.get(_ENV_OFF, "").strip().lower() in ("1", "true", "yes", "on")


# ── job 基本操作 ────────────────────────────────────────────────────────────


def _new_job() -> int | None:
    """建一个 job（先不带 KILL_ON_JOB_CLOSE，由 `_set_kill_on_close` 决定）。"""
    if not _IS_WIN:
        return None
    h = _k32.CreateJobObjectW(None, None)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(h)


def _set_kill_on_close(job: int, on: bool) -> bool:
    """`LimitFlags` 里的 KILL_ON_JOB_CLOSE 开关（结构体在 64 位下 144 B，LimitFlags 在偏移 16）。"""
    if not _IS_WIN or not job:
        return False
    buf = ctypes.create_string_buffer(144)
    flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if on else 0
    ctypes.memmove(ctypes.byref(buf, 16), flags.to_bytes(4, "little"), 4)
    return bool(_k32.SetInformationJobObject(wintypes.HANDLE(job),
                                             _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                             buf, 144))


def _assign(job: int, proc_handle: int) -> bool:
    if not _IS_WIN or not job:
        return False
    return bool(_k32.AssignProcessToJobObject(wintypes.HANDLE(job),
                                              wintypes.HANDLE(proc_handle)))


def _close(job: int) -> None:
    if _IS_WIN and job:
        _k32.CloseHandle(wintypes.HANDLE(job))


def job_of_self() -> int | None:
    """本进程的守护 job 句柄（没装 ⇒ None）。"""
    return _GUARD_JOB


def _graceful_release() -> None:
    """正常退出：先摘 KILL_ON_JOB_CLOSE 再关句柄 ⇒ 故意 fire-and-forget 的后台件不被误杀。"""
    global _GUARD_JOB
    j, _GUARD_JOB = _GUARD_JOB, None
    if not j:
        return
    try:
        _set_kill_on_close(j, False)
    except Exception:                     # noqa: BLE001
        pass
    _close(j)


def release_guard() -> None:
    """手动释放守护（等价于正常退出时的 atexit 行为）。"""
    _graceful_release()


def self_guard(name: str = "") -> int | None:
    """把自己放进"父死则全灭"的 job（幂等；`ADATA_NO_PROC_JOB=1` / 非 Windows ⇒ None）。

    之后本进程的所有后代**自动继承**该 job ⇒ 本进程被任何方式打死（含 `taskkill /F` 裸杀），
    内核都会把整棵子树收走。**正常退出**走 atexit 摘旗标，不影响故意留下的后台件。
    """
    global _GUARD_JOB, _GUARD_ATEXIT_REGISTERED
    if disabled() or not _IS_WIN:
        return None
    if _GUARD_JOB:
        return _GUARD_JOB
    job = _new_job()
    if job is None:
        return None
    if not _set_kill_on_close(job, True):
        _close(job)
        return None
    if not _assign(job, int(_k32.GetCurrentProcess())):
        _close(job)
        return None
    _GUARD_JOB = job
    if not _GUARD_ATEXIT_REGISTERED:
        atexit.register(_graceful_release)
        _GUARD_ATEXIT_REGISTERED = True
    _ = name                              # 预留：将来写日志时标注是谁装的
    return job


# ── 查活 / 收树 ─────────────────────────────────────────────────────────────


def alive(pid: int) -> bool:
    """进程是否还活着（**不靠 `tasklist` 文本**，避免同名/编码/语言包问题）。"""
    if not pid:
        return False
    if not _IS_WIN:                        # pragma: no cover
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not _k32.GetExitCodeProcess(wintypes.HANDLE(h), ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        _k32.CloseHandle(wintypes.HANDLE(h))


def kill_tree(pid: int, *, wait: float = 10.0, poll: float = 0.1) -> dict:
    """杀掉 `pid` **及其全部后代**，并轮询确认真的没了。

    Windows 用 `taskkill /F /T`（`/T` = 连子进程树；父必须还活着才枚举得到，见模块 docstring
    的「已知残余竞态」）。返回现场读数字典，供调用方记日志/断言：

        {"pid": int, "killed": bool, "waited_s": float, "returncode": int|None, "tail": str}
    """
    out = {"pid": int(pid or 0), "killed": False, "waited_s": 0.0, "returncode": None, "tail": ""}
    if not pid:
        return out
    t0 = time.time()
    try:
        if _IS_WIN:
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(int(pid))],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
            out["returncode"] = int(r.returncode)
            msg = ((r.stdout or "") + (r.stderr or "")).strip().replace("\r", "")
            out["tail"] = msg.splitlines()[-1][:200] if msg else ""
        else:                              # pragma: no cover
            import signal
            os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
    except Exception as e:                 # noqa: BLE001
        out["tail"] = f"{type(e).__name__}: {e}"[:200]
    deadline = t0 + max(0.0, float(wait))
    while time.time() < deadline and alive(pid):
        time.sleep(poll)
    out["waited_s"] = round(time.time() - t0, 2)
    out["killed"] = not alive(pid)
    return out


def run(argv, *, timeout: float | None = None, cwd=None, env=None, stdin=None,
        stdout=None, stderr=None, text: bool = False, encoding: str | None = None,
        errors: str | None = None, creationflags: int = 0):
    """`subprocess.run` 的替身：**超时时先收子树、再杀父**（其余语义逐字保留）。

    超时仍然抛 `subprocess.TimeoutExpired`（调用方 `except subprocess.TimeoutExpired` 一行不用改），
    只是**先把 `taskkill /F /T` 打出去**，避免"父被杀、孙辈带着管道活着"的孤儿。
    """
    p = subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=cwd, env=env,
                         text=text, encoding=encoding, errors=errors,
                         creationflags=creationflags)
    try:
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(p.pid)              # 父还活着 ⇒ /T 能枚举到孙辈；必须赶在杀父之前
            try:
                p.communicate(timeout=30)
            except Exception:             # noqa: BLE001
                pass
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:         # noqa: BLE001
                    pass
            raise
    finally:
        if p.poll() is None:              # 兜底：不留孤儿
            kill_tree(p.pid)
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:         # noqa: BLE001
                    pass
    return subprocess.CompletedProcess(args=argv, returncode=int(p.returncode or 0),
                                       stdout=out, stderr=err)


# ── 自检（真起"父→子→孙"，三种收尾各验一遍；撤掉修复必须变红）────────────────

#: 假树：子进程再起一个孙进程（各自 sleep 600s，谁都不许自己退出）
_TREE_SRC = r"""
import json, os, subprocess, sys, time
pidfile, gcfile = sys.argv[1], sys.argv[2]
g = subprocess.Popen([sys.executable, "-c",
                      "import time,sys; open(sys.argv[1],'w').write('x'); time.sleep(600)", gcfile])
json.dump({"child": os.getpid(), "grand": g.pid}, open(pidfile, "w"))
time.sleep(600)
"""

#: 被守护的父：self_guard() 后起树，把子 pid 打到 stdout
_GUARDED_SRC = r"""
import ctypes, json, os, subprocess, sys, time
sys.path.insert(0, ARGS_ROOT)
import 进程树 as PT
PT.self_guard(SELFTEST_TAG)
c = subprocess.Popen([sys.executable, "-c", TREE_SRC, sys.argv[1], sys.argv[2]])
print("CHILD", c.pid, flush=True)
time.sleep(600)
"""


def _wait_file(path: Path, timeout: float = 20.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if path.exists():
            try:
                import json
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:             # noqa: BLE001
                pass
        time.sleep(0.1)
    return {}


def _selftest(spawn_guarded_parent, tmp: Path, *, tag: str, expect_guard: bool) -> list[tuple]:
    """起一个"被守护的父 → 子 → 孙"，然后把父 **裸杀**（不带 /T），看子孙几秒内消失。"""
    import json
    pidfile = tmp / f"pids_{tag}.json"
    gcfile = tmp / f"gc_{tag}.txt"
    for p in (pidfile, gcfile):
        if p.exists():
            p.unlink()
    env = dict(os.environ)
    env.pop(_ENV_OFF, None)
    if not expect_guard:
        env[_ENV_OFF] = "1"               # 对照组：撤掉守护（= 修复前的行为）
    gp = subprocess.Popen([sys.executable, "-c", spawn_guarded_parent, str(pidfile), str(gcfile)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", env=env)
    child = None
    t0 = time.time()
    while time.time() - t0 < 20:
        ln = gp.stdout.readline()
        if not ln:
            break
        if ln.startswith("CHILD"):
            child = int(ln.split()[1])
            break
    pids = _wait_file(pidfile)
    child = pids.get("child", child)
    grand = pids.get("grand")
    rows = [("起树：爷 pid", gp.pid, True),
            ("起树：子 pid", child, bool(child)),
            ("起树：孙 pid（子再生一层）", grand, bool(grand)),
            ("杀前 子 alive", alive(child), True),
            ("杀前 孙 alive", alive(grand), True)]
    if not (child and grand):
        # 起不来时把被守护父的输出打出来（否则只看得到"拿不到 pid"，排不动）
        try:
            gp.kill()
        except Exception:                 # noqa: BLE001
            pass
        rest = ""
        try:
            rest = (gp.stdout.read() or "")[:600]
        except Exception:                 # noqa: BLE001
            pass
        if rest.strip():
            print(f"  · 被守护父的输出（诊断用）：{rest.strip()[:600]}")
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(gp.pid)], capture_output=True)
        return rows + [("起树失败：拿不到子/孙 pid", False, True)]

    # 裸杀父（不带 /T）—— 模拟插件看门狗 / 会话终止 / TerminateProcess
    subprocess.run(["taskkill", "/F", "/PID", str(gp.pid)], capture_output=True)
    gone_at, child_gone, grand_gone = None, False, False
    t0 = time.time()
    while time.time() - t0 < 15:
        time.sleep(0.2)
        child_gone, grand_gone = not alive(child), not alive(grand)
        if child_gone and grand_gone:
            gone_at = round(time.time() - t0, 2)
            break
    rows += [
        # 这两行的 `want` 就是"该 pid 还活着的期望值"：守护臂要求 False，对照臂要求 True
        ("裸杀父后 子 alive", alive(child), not expect_guard),
        ("裸杀父后 孙 alive", alive(grand), not expect_guard),
        ("父子孙全灭用时(s)", gone_at, gone_at is not None),
    ]
    if expect_guard:
        rows.append(("守护臂：孙辈必须在 15s 内消失", gone_at is not None, True))
    else:
        rows.append(("对照臂：撤掉守护后孙辈**应当活着**（证明本自检有牙）",
                     grand_gone is False, True))
    # 清理（对照组要手工收）
    for p in (child, grand):
        if p and alive(p):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p)], capture_output=True)
    if alive(gp.pid):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(gp.pid)], capture_output=True)
    _ = json
    return rows


def _self_test() -> int:
    import tempfile
    here = Path(__file__).resolve().parent
    tmp = Path(tempfile.mkdtemp(prefix="_进程树自检_", dir=str(Path(os.environ.get(
        "TMP") or tempfile.gettempdir()))))
    rows: list[tuple] = []
    mode = "（守护已关闭：ADATA_NO_PROC_JOB=1）" if disabled() else ""

    # ── 例 1：kill_tree 收一棵活着的树（超时路径用的就是它）
    pidfile = tmp / "pids_killtree.json"
    gcfile = tmp / "gc_killtree.txt"
    p = subprocess.Popen([sys.executable, "-c", _TREE_SRC, str(pidfile), str(gcfile)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pids = _wait_file(pidfile)
    child, grand = pids.get("child", p.pid), pids.get("grand")
    rows.append(("例1 起树：子/孙都活着", bool(child and grand and alive(child) and alive(grand)),
                 True))
    info = kill_tree(child, wait=10.0)
    rows.append((f"例1 kill_tree 收树（taskkill /T 返回 {info['returncode']}）",
                 info["killed"] and not alive(grand), True))
    rows.append(("例1 收树用时 ≤10s", info["waited_s"] <= 10.0, True))
    for q in (child, grand, p.pid):
        if q and alive(q):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(q)], capture_output=True)

    # ── 例 2：run() 超时 ⇒ 抛 TimeoutExpired 且子、孙全灭
    env2 = dict(os.environ)
    env2.pop(_ENV_OFF, None)
    pidf2 = tmp / "pids_run.json"
    try:
        run([sys.executable, "-c", _TREE_SRC, str(pidf2), str(tmp / "gc_run.txt")],
            timeout=3.0, env=env2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rows.append(("例2 run() 超时必须抛 TimeoutExpired", False, True))
    except subprocess.TimeoutExpired:
        rows.append(("例2 run() 超时抛 TimeoutExpired", True, True))
    pids2 = _wait_file(pidf2)
    c2, g2 = pids2.get("child"), pids2.get("grand")
    rows.append((f"例2 超时后 子 alive=False（子 pid={c2}）", c2 is not None and not alive(c2), True))
    rows.append((f"例2 超时后 孙 alive=False（本次修复的核心；孙 pid={g2}）",
                 g2 is not None and not alive(g2), True))
    for q in (c2, g2):
        if q and alive(q):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(q)], capture_output=True)

    # ── 例 2b：**修复前行为**的对照（`subprocess.run(timeout=)` 只杀直接子进程）——
    #    证明"这个夹具真的会留孤儿"：孙进程在超时之后**仍然活着**，并把它的 pid 报出来。
    #    ⇒ 谁把 `run()` 里的 `kill_tree` 换回 `p.kill()`，例 2 立刻红；谁把夹具改成"孙会自己退出"，
    #       例 2b 立刻红（假绿防守）。
    env2b = dict(os.environ)
    env2b.pop(_ENV_OFF, None)
    pidf2b = tmp / "pids_run_old.json"
    old_grand = None
    try:
        subprocess.run([sys.executable, "-c", _TREE_SRC, str(pidf2b), str(tmp / "gc_run_old.txt")],
                       timeout=3.0, env=env2b, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rows.append(("例2b 修复前行为：subprocess.run(timeout) 必须抛 TimeoutExpired", False, True))
    except subprocess.TimeoutExpired:
        rows.append(("例2b 修复前行为：subprocess.run(timeout) 抛 TimeoutExpired", True, True))
    pids2b = _wait_file(pidf2b)
    c2b, g2b = pids2b.get("child"), pids2b.get("grand")
    rows.append((f"例2b 修复前行为：孙仍在跑（孙 pid={g2b}）⇒ 孤儿事故可复现",
                 g2b is not None and alive(g2b), True))
    old_grand = g2b
    for q in (c2b, g2b):
        if q and alive(q):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(q)], capture_output=True)

    # ── 例 3：守护臂 vs 对照臂（父被裸杀）
    guarded = (_GUARDED_SRC.replace("ARGS_ROOT", repr(str(here)))
               .replace("SELFTEST_TAG", repr("进程树自检"))
               .replace("TREE_SRC", repr(_TREE_SRC)))
    rows += _selftest(guarded, tmp, tag="guarded", expect_guard=True)
    rows += _selftest(guarded, tmp, tag="noguard", expect_guard=False)

    ok = True
    for name, got, want in rows:
        good = (bool(got) == bool(want))
        ok = ok and good
        print(f"  {'✓' if good else '✗'} {name}：{got}")
    print(f"自检：{'PASS' if ok else 'FAIL'}（{sum(1 for _, g, w in rows if bool(g) == bool(w))}/{len(rows)} 通过）{mode}")
    try:
        for f in tmp.glob("*"):
            f.unlink()
        tmp.rmdir()
    except Exception:                     # noqa: BLE001
        pass
    return 0 if ok else 1


_KNOWN_FLAGS = ("--self-test", "--json")


def main(argv: list[str]) -> int:
    # 走全仓统一的参数守卫（`_cli.guard_argv`）：`--help` 自动出用法+旗标表、未知旗标
    # `bad_args: … 未知参数` **rc=2**（门禁「CLI 契约」F2/F6 的判据就是这两条；
    # 自己手写 `in argv` 比较虽然能过 F2，但未知旗标会被静默吞成 rc=0 ⇒ F6 红）。
    from _cli import emit_envelope, guard_argv
    guard_argv(_KNOWN_FLAGS,
               "用法：进程树.py [--self-test | --json]（无参打印模块说明）",
               command="进程树", allow_positional=False)
    if "--self-test" in argv:
        return _self_test()
    if "--json" in argv:
        # envelope **不自己拼**：门禁「跨域写登记」D3 把「JSON envelope」列为只许一份实现的职责，
        # 正本在共享层 `scripts\v2\_cli.py::emit_envelope`（`契约冻结清单` §1 的 schema=1 形态）。
        # 私有副本（本次 2026-11-19 就是它把 D3 顶红的）会让格式各自漂移。
        emit_envelope("进程树", True,
                      {"disabled": disabled(), "job": job_of_self(),
                       "kill_tree": kill_tree.__doc__.splitlines()[0].strip()})
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                     # noqa: BLE001
        pass
    sys.exit(main(sys.argv[1:]))
