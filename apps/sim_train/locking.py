"""跨进程互斥锁：会话写与台账追加的串行化

为什么需要（2026-09-22 一致性加固）：
- Web 控制台是**常驻进程**，CLI / TUI 是**每次一个进程** —— 两边会同时改同一份会话；
- 只靠「每个请求重新 load」只能缩小窗口，不能消除**丢失更新**
  （两个进程都基于 rev=N 读出、各自写回，后写者覆盖前写者）。

实现：OS 级文件锁（Windows 用 msvcrt.locking 的字节区间锁，POSIX 用 fcntl.flock）。
- 进程崩溃/被杀时由内核自动释放，不存在需要人工清理的陈旧锁；
- 同一线程可重入（计数），跨线程用 RLock 串行化；
- 锁只在「读会话 / 写会话 / 追加台账」的瞬间持有（毫秒级），不覆盖业务计算。

用法：
    with locking.exclusive("sessions"):
        ...
"""
import os
import threading
import time
from contextlib import contextmanager

from .config import DATA_DIR

try:                      # Windows
    import msvcrt
except ImportError:       # pragma: no cover - 非 Windows
    msvcrt = None
try:                      # POSIX
    import fcntl
except ImportError:
    fcntl = None

LOCK_DIR = DATA_DIR / "locks"
DEFAULT_TIMEOUT = 10.0
POLL = 0.02

_TLS = threading.local()
_GUARD = threading.RLock()


class LockTimeout(TimeoutError):
    """等锁超时：通常是另一个进程正持有该锁且未退出"""


def lock_path(name):
    return LOCK_DIR / (name + ".lock")


def _lock_fd(fd):
    if msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)            # msvcrt 从当前位置起锁，必须回到 0
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd):
    try:
        if msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        os.close(fd)


def _acquire(name, timeout):
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = lock_path(name)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")                 # 锁 1 字节，文件至少要有 1 字节
        end = time.monotonic() + (DEFAULT_TIMEOUT if timeout is None else timeout)
        while True:
            try:
                _lock_fd(fd)
                return fd
            except OSError:
                if time.monotonic() >= end:
                    raise LockTimeout("等待锁超时（%.1fs）：%s"
                                      % (DEFAULT_TIMEOUT if timeout is None else timeout, path))
                time.sleep(POLL)
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def exclusive(name, timeout=DEFAULT_TIMEOUT):
    """互斥进入临界区（同线程可重入；跨线程/跨进程串行）"""
    held = getattr(_TLS, "held", None)
    if held is None:
        held = _TLS.held = {}
    with _GUARD:
        depth = held.get(name, 0)
    if depth == 0:
        # 首次进入本线程才抢 OS 锁；等待期间不能持 _GUARD —— Windows 字节区间锁
        # 同进程不同句柄也互斥，等锁线程若攥住全局锁，持锁线程的释放路径会被堵死（踩过）。
        fd = _acquire(name, timeout)
        with _GUARD:
            held[name] = 1
    else:
        fd = None
        with _GUARD:
            held[name] = depth + 1
    try:
        yield
    finally:
        with _GUARD:
            cur = held.get(name, 0)
            if cur and cur > 1:
                held[name] = cur - 1
                unlock = False
            else:
                held.pop(name, None)
                unlock = fd is not None
        if unlock:
            _unlock_fd(fd)
