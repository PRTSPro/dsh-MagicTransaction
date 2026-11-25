# -*- coding: utf-8 -*-
"""研究工场 · 进程内存硬闸（Job Object 提交内存上限 + commit 运行时判据）。

## 为什么需要它（2026-11-24 整机崩溃事故，根因已取证）

`apps\\research_lab` 的挖掘 agent 会**自写探索脚本**并在 run 目录里跑。2026-11-24
11:16:05，`_fast_r5.py` 一次性请求 **9.22 GiB** 的 object 宽表；同一天 15:46 我重新
点起的 `_explore.py` 吃到 **工作集 11.98 GB / 提交 21.71 GB**。两次都远超物理内存，
第二次我 2 分钟内看到 96.1%（可用 1.2 GB）才手动杀掉。

崩溃机理（不是网络/驱动/硬件）：**提交内存（commit charge）耗尽 ⇒ 全系统逐步饿死**。
- 崩溃时提交上限 94,344,769,536 B（87.87 GiB）、已提交 99.9%；Windows 自动扩容页文件
  到实际上限仍不够，随后 1007 事件一次 796 KB 分配都失败（ERROR_NOT_ENOUGH_MEMORY）；
- 后果链：dwm `0xc000012d`(=STATUS_COMMITMENT_LIMIT) → sshd `CreateProcessW failed
  error:1455`（SSH 连得上、起不了 shell）→ 存储重置 → 只能按电源键。

🔴 **`scripts\\v2\\内存守卫.py` 拦不住这个场景**：它的 `mem()`（L435-445）只读
`ullTotalPhys/ullAvailPhys`、`judge()`（L448-454）只判 85% 物理红线，**完全不看
commit/页文件** —— 11:15 那次自检 69.2% 就放行了，而当时 commit 已逼近天花板。

## 本模块给三道闸（前两道在这里，第三道在 driver 的 TASK_TMPL）

1. **`JobGuard`（硬闸，主防线）**：Windows Job Object + `JOB_OBJECT_LIMIT_PROCESS_MEMORY`
   / `JOB_OBJECT_LIMIT_JOB_MEMORY`。给 `opencode serve` 套上后，**它派生的所有子孙进程
   自动继承**，任一进程提交内存超限 ⇒ 该进程 `MemoryError` 失败，**不会拖垮整机**。
   这是唯一不依赖采样的防线：agent 再写一个 12 GB 的脚本，脚本自己死，机器活着。
2. **`commit_snapshot()` / `runtime_ok()`（软闸，兜底）**：`GlobalMemoryStatusEx` 的
   `ullTotalPageFile`(=commit limit) / `ullAvailPageFile`(=剩余可提交) —— 驱动主循环
   与 serve 等待循环用它采样；剩余 commit 低于阈值就 interrupt 当前轮（不杀 serve）。

## 判据（可证伪）

`python mem_guard.py --self-test`：
- 起子进程分配 512 MB，job 限 256 MB ⇒ **必须 MemoryError**（证明限制真生效）；
- 同样分配但限 4 GB ⇒ **必须成功**（证明不是把所有脚本都打死）；
- `commit_snapshot()` 拿到的 limit 必须是 GB 量级正数、且 `avail <= limit`。

⚠️ Job Object 嵌套限制：若本进程已在别人建的 job 里且不允许嵌套（Windows 8+ 才支持
嵌套），`AssignProcessToJobObject` 会失败。本模块**不静默降级**：`attach()` 返回
`(ok, why)`，调用方必须把 why 写进日志；软闸与 TASK_TMPL 纪律仍在，但不是硬限。
"""
from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes as wt

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------- 默认阈值
DEFAULT_PER_PROCESS_MB = 4096      # 单进程提交上限 4 GB（面板 700 万行 + 宽表留足余量）
DEFAULT_JOB_MB = 8192              # 整个 job（含 serve + 所有子孙）8 GB
COMMIT_MIN_GB = 4.0                # 剩余可提交 < 4 GB ⇒ 视为危险
COMMIT_LIMIT_PCT = 85.0            # commit 使用率 > 85% ⇒ 视为危险

# ---------------------------------------------------------------- Job Object 常量
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
ERROR_ACCESS_DENIED = 5

LARGE_INTEGER = ctypes.c_int64


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", LARGE_INTEGER),
                ("PerJobUserTimeLimit", LARGE_INTEGER),
                ("LimitFlags", wt.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wt.DWORD),
                ("SchedulingClass", wt.DWORD)]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class JobGuard:
    """给一棵进程树套提交内存上限（子孙自动继承）。"""

    def __init__(self, per_process_mb: int = DEFAULT_PER_PROCESS_MB,
                 job_mb: int = DEFAULT_JOB_MB, name: str | None = None):
        if sys.platform != "win32":
            raise RuntimeError("JobGuard 只在 Windows 可用")
        self.per_process_mb = per_process_mb
        self.job_mb = job_mb
        self.handle = None
        self.last_error = 0
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateJobObjectW.restype = wt.HANDLE
        self.k32.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
        self.k32.SetInformationJobObject.restype = wt.BOOL
        self.k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int,
                                                     wt.LPVOID, wt.DWORD]
        self.k32.AssignProcessToJobObject.restype = wt.BOOL
        self.k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        self.k32.OpenProcess.restype = wt.HANDLE
        self.k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.k32.CloseHandle.restype = wt.BOOL
        self.k32.CloseHandle.argtypes = [wt.HANDLE]

        self.handle = self.k32.CreateJobObjectW(None, name)
        if not self.handle:
            self.last_error = ctypes.get_last_error()
            raise OSError(f"CreateJobObjectW 失败 err={self.last_error}")
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (JOB_OBJECT_LIMIT_PROCESS_MEMORY
                                                 | JOB_OBJECT_LIMIT_JOB_MEMORY)
        info.ProcessMemoryLimit = int(per_process_mb) * 1024 * 1024
        info.JobMemoryLimit = int(job_mb) * 1024 * 1024
        if not self.k32.SetInformationJobObject(
                self.handle, JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info)):
            self.last_error = ctypes.get_last_error()
            self.close()
            raise OSError(f"SetInformationJobObject 失败 err={self.last_error}")

    def attach(self, pid: int) -> tuple[bool, str]:
        """把 pid 加进 job。返回 (ok, 说明)；失败**不抛**，由调用方决定怎么留痕。"""
        h = self.k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if not h:
            err = ctypes.get_last_error()
            return False, f"OpenProcess(pid={pid}) 失败 err={err}"
        try:
            if not self.k32.AssignProcessToJobObject(self.handle, h):
                err = ctypes.get_last_error()
                hint = ("（本进程可能已在别的 job 里且系统不支持嵌套）"
                        if err == ERROR_ACCESS_DENIED else "")
                return False, f"AssignProcessToJobObject(pid={pid}) 失败 err={err}{hint}"
        finally:
            self.k32.CloseHandle(h)
        return True, (f"已套提交内存上限：单进程 {self.per_process_mb} MB / "
                      f"整个 job {self.job_mb} MB（pid={pid}，子孙继承）")

    def close(self) -> None:
        if self.handle:
            self.k32.CloseHandle(self.handle)
            self.handle = None


# ---------------------------------------------------------------- commit 快照
class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def commit_snapshot() -> dict:
    """物理 + 提交内存快照。`ullTotalPageFile` = 提交上限，`ullAvailPageFile` = 还能提交多少。

    ⚠️ Windows 文档：`ullTotalPageFile` 是「系统或当前进程的提交上限，取**较小者**」。
    本模块只被独立进程（非 job 内）调用时它等于系统值；job 内的进程会看到 job 限制。
    """
    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        raise OSError("GlobalMemoryStatusEx 调用失败")
    total_phys = st.ullTotalPhys
    avail_phys = st.ullAvailPhys
    commit_limit = st.ullTotalPageFile
    commit_avail = st.ullAvailPageFile
    commit_used = max(commit_limit - commit_avail, 0)
    return {
        "phys_total_gb": total_phys / 2**30,
        "phys_avail_gb": avail_phys / 2**30,
        "phys_used_pct": 100.0 * (total_phys - avail_phys) / total_phys,
        "commit_limit_gb": commit_limit / 2**30,
        "commit_avail_gb": commit_avail / 2**30,
        "commit_used_gb": commit_used / 2**30,
        "commit_used_pct": (100.0 * commit_used / commit_limit) if commit_limit else 0.0,
    }


def runtime_ok(snap: dict | None = None,
               commit_min_gb: float = COMMIT_MIN_GB,
               commit_limit_pct: float = COMMIT_LIMIT_PCT) -> tuple[bool, str]:
    """运行时软闸：剩余 commit 或使用率越界 ⇒ (False, 原因)。"""
    m = snap or commit_snapshot()
    why = []
    if m["commit_avail_gb"] < commit_min_gb:
        why.append(f"剩余可提交 {m['commit_avail_gb']:.2f} GB < {commit_min_gb:.1f} GB")
    if m["commit_used_pct"] > commit_limit_pct:
        why.append(f"提交内存占用 {m['commit_used_pct']:.1f}% > {commit_limit_pct:.0f}%"
                   f"（上限于 {m['commit_limit_gb']:.1f} GB）")
    return (not why), "；".join(why)


def describe(snap: dict) -> str:
    return (f"物理 {snap['phys_used_pct']:.1f}%（可用 {snap['phys_avail_gb']:.1f} GB）· "
            f"提交 {snap['commit_used_pct']:.1f}% "
            f"（{snap['commit_used_gb']:.1f}/{snap['commit_limit_gb']:.1f} GB，"
            f"剩余 {snap['commit_avail_gb']:.1f} GB）")


# ---------------------------------------------------------------- self_test
_CHILD = (
    "import sys\n"
    "mb = int(sys.argv[1])\n"
    "b = bytearray(mb * 1024 * 1024)\n"
    "for i in range(0, len(b), 4096):\n"
    "    b[i] = 1\n"          # 真碰页，确保算进 commit charge（不是只保留虚拟地址）
    "print('ALLOC_OK', len(b))\n"
)


def self_test() -> int:
    ok = True
    print(f"⊙ commit 快照：{describe(commit_snapshot())}")

    def run_child(mb: int, guard: JobGuard | None) -> tuple[int, str]:
        p = subprocess.Popen([sys.executable, "-c", _CHILD, str(mb)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace")
        if guard is not None:
            attached, why = guard.attach(p.pid)
            print(f"  [{mb} MB] attach: {why}")
            if not attached:
                p.kill()
                raise RuntimeError("JobGuard.attach 失败，无法验证硬限")
        out, err = p.communicate(timeout=180)
        return p.returncode, (out or "") + (err or "")

    # ① 限 256 MB，子进程要 512 MB ⇒ 必须失败（MemoryError），这是硬限真实生效的判据
    g = JobGuard(per_process_mb=256, job_mb=512, name="adata_mem_guard_test_tight")
    try:
        rc, blob = run_child(512, g)
        hit = ("MemoryError" in blob) or (rc != 0 and "ALLOC_OK" not in blob)
        print(f"  ① 限 256 MB / 申请 512 MB ⇒ rc={rc} "
              f"{'✓ 被拦住（MemoryError）' if hit else '✗ 没拦住'}")
        if not hit:
            print("     stdout/stderr tail:", blob[-400:])
        ok &= hit
    finally:
        g.close()

    # ② 限 4 GB，子进程要 256 MB ⇒ 必须成功（证明不是把所有脚本都打死）
    g2 = JobGuard(per_process_mb=4096, job_mb=8192, name="adata_mem_guard_test_loose")
    try:
        rc2, blob2 = run_child(256, g2)
        good = rc2 == 0 and "ALLOC_OK" in blob2
        print(f"  ② 限 4096 MB / 申请 256 MB ⇒ rc={rc2} {'✓ 成功' if good else '✗ 被误杀'}")
        if not good:
            print("     stdout/stderr tail:", blob2[-400:])
        ok &= good
    finally:
        g2.close()

    # ③ 快照自洽
    s = commit_snapshot()
    sane = (s["commit_limit_gb"] > 1 and s["commit_avail_gb"] > 0
            and s["commit_avail_gb"] <= s["commit_limit_gb"])
    print(f"  ③ commit 快照自洽（limit>1GB 且 0<avail<=limit）⇒ {'✓' if sane else '✗'}")
    ok &= sane

    print(f"SELFTEST {'OK' if ok else 'FAIL'}: Job Object 硬限 + commit 快照"
          f"{'全部生效' if ok else '有红项'}")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="研究工场进程内存硬闸")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--show", action="store_true", help="打印当前 commit 快照并判红线")
    a = ap.parse_args()
    if a.show:
        snap = commit_snapshot()
        good, why = runtime_ok(snap)
        print(f"{'✓' if good else '✗'} {describe(snap)}"
              + ("" if good else f"\n   - {why}"))
        sys.exit(0 if good else 1)
    sys.exit(self_test())
