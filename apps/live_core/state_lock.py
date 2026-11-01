# -*- coding: utf-8 -*-
r"""state_lock.py —— **同一 state 目录的单飞锁**（跨进程、崩溃自动释放）。

## 为什么需要它（DEF-20261031-13 第 ③ 条，2026-11-01 出单）

2026-10-31 实测：`/state/crypto/magic_rounds.jsonl` 里 **15:36:46** 有一条 `dry=true`，
而同一 state 的 `scheduler.log` 里 `dry-run` 出现 **0 次** ⇒ 有**外部进程**在
`ADATA_CRYPTO_EXEC=on` 的环境里对**同一个 `/state`** 跑过 magic 轮。
这次是 dry 轮，**非 dry 就会真下单**（cid 幂等只能挡住"同一根 bar 重复下单"，
挡不住"两个进程各自算目标、各自下单"）。

`live_core.scheduler._acquire_lock` 只保护**调度器自己**（一个 role 一个实例），
它管不到"有人在容器里手工 `docker exec python -m live_crypto.magic`"这种路径。
⇒ 需要一个**引擎级**的单飞锁：谁要跑这一轮，先抢锁；抢不到就**拒跑**（不是排队）。

## 为什么不用 pid 文件（`scheduler.lock` 那种）

pid 文件是"读 → 判断 → 写"三步，**没有原子性**：两个进程可以同时读到"锁不存在"，
然后双双写入 → 双双认为自己拿到了锁。而且**进程被 kill -9 后文件还在**，
只能靠"猜它是不是活的"来回收（猜错就是死锁或双跑）。
⇒ 本模块用**操作系统级文件锁**（POSIX `flock` / Windows `msvcrt.locking`）：
抢锁是原子的；进程死亡时内核自动释放，**不存在陈旧锁**。

## 用法

```python
from live_core.state_lock import single_flight, LockHeld

with single_flight(state_dir, key="magic"):     # 抢不到 ⇒ 抛 LockHeld（fail-closed）
    run_one_round(...)
```

或者不抛异常、自己决定：

```python
lk = try_lock(state_dir, key="magic")
if lk is None:
    log("已有一轮在跑 ⇒ 本轮不跑"); return
with lk: ...
```

⚠️ **判据取向**：抢不到锁 ⇒ **本轮不跑**（跳过），**不许**"等它跑完再跑"
（等待会让调度器卡在锁上，看起来像"引擎停了"）。要等的话显式给 `timeout_s`。

## 平台事实（实测）

* Windows：`msvcrt.locking(fd, LK_NBLCK, nbytes)` 锁定**当前文件位置起**的 n 字节；
  锁是"强制"的（同进程第二次抢同一文件也会失败 —— 因为锁跟着 fd/句柄走）。
* POSIX：`fcntl.flock(fd, LOCK_EX|LOCK_NB)`；同进程内**不同 fd** 也能互斥，
  同一 fd 重复加锁是幂等的。
"""
from __future__ import annotations

import errno
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 锁文件后缀（`<state>/<key>.lock`）
LOCK_SUFFIX = ".lock"
#: 抢锁时最多重试几次（非阻塞模式 = 1 次）
_RETRY_SLEEP_S = 0.05


class LockHeld(RuntimeError):
    """锁已被别的进程持有 —— **fail-closed**：调用方必须"本轮不跑"，不许排队硬等。"""


def lock_path(state_dir: Any, key: str = "magic") -> Path:
    """锁文件路径（`<state>/<key>.lock`）。"""
    return Path(state_dir) / f"{key}{LOCK_SUFFIX}"


class FileLock:
    """跨进程独占锁。用 `acquire()`/`release()` 或 `with`。

    `key` / `state_dir` 只用于**诊断**（写进锁文件内容，读得出来是谁占着）。
    """

    def __init__(self, path: Path, *, key: str = "", tag: str = "") -> None:
        self.path = Path(path)
        self.key = key or self.path.stem
        self.tag = tag
        self._fd: int | None = None

    # ── 平台原语 ──────────────────────────────────────────────
    def _os_lock(self, fd: int) -> bool:
        """尝试加锁；成功 True，被占 False（**不抛**）。"""
        try:
            if sys.platform.startswith("win"):
                import msvcrt                                # noqa: PLC0415

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl                                 # noqa: PLC0415

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK,
                           getattr(errno, "EDEADLK", -1), 13, 36):
                return False
            raise

    def _os_unlock(self, fd: int) -> None:
        try:
            if sys.platform.startswith("win"):
                import msvcrt                                # noqa: PLC0415

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl                                 # noqa: PLC0415

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass                                             # 关 fd 也会释放，这里失败不致命

    # ── 对外 ──────────────────────────────────────────────
    def acquire(self, *, timeout_s: float = 0.0) -> bool:
        """抢锁。`timeout_s=0` = 抢不到立刻返回 False（**缺省，也是生产口径**）。"""
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if os.fstat(fd).st_size == 0:                    # 锁要锁到"存在的那个字节"
                os.write(fd, b"\n")
        except OSError:
            pass
        deadline = time.time() + max(0.0, float(timeout_s))
        while True:
            if self._os_lock(fd):
                self._fd = fd
                self._write_holder(fd)
                return True
            if time.time() >= deadline:
                os.close(fd)
                return False
            time.sleep(_RETRY_SLEEP_S)

    def _write_holder(self, fd: int) -> None:
        """把持有者写进锁文件（**append，不动被锁的第 0 字节**）。失败不影响锁本身。"""
        try:
            info = {"pid": os.getpid(), "key": self.key, "tag": self.tag,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "argv": " ".join(sys.argv)[:200]}
            os.lseek(fd, 0, os.SEEK_END)
            os.write(fd, (json.dumps(info, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        self._os_unlock(fd)
        try:
            os.close(fd)                                     # 关 fd = 兜底释放
        except OSError:
            pass

    def holder(self) -> dict:
        """读锁文件里的**最后一个**持有者记录（诊断用；抢不到锁时告诉人"谁占着"）。"""
        try:
            lines = [ln for ln in self.path.read_text(encoding="utf-8", errors="replace").splitlines()
                     if ln.strip()]
        except OSError:
            return {}
        for ln in reversed(lines):
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                return d
        return {}

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            h = self.holder()
            raise LockHeld(f"锁被占用：{self.path}（持有者 pid={h.get('pid')} "
                           f"key={h.get('key')} at={h.get('at')}）")
        return self

    def __exit__(self, *exc) -> bool:
        self.release()
        return False


def try_lock(state_dir: Any, key: str = "magic", *, tag: str = "") -> FileLock | None:
    """抢锁：抢到返回 `FileLock`（**用完必须 release / 走 with**），被占返回 `None`。"""
    lk = FileLock(lock_path(state_dir, key), key=key, tag=tag)
    return lk if lk.acquire() else None


@contextmanager
def single_flight(state_dir: Any, key: str = "magic", *, timeout_s: float = 0.0,
                  tag: str = ""):
    """单飞上下文：抢不到 ⇒ 抛 `LockHeld`（**fail-closed**，不许"算了照跑"）。"""
    lk = FileLock(lock_path(state_dir, key), key=key, tag=tag)
    if not lk.acquire(timeout_s=timeout_s):
        h = lk.holder()
        raise LockHeld(
            f"同一 state 目录已有另一轮在跑：{lk.path}"
            f"（持有者 pid={h.get('pid')} key={h.get('key')} at={h.get('at')} "
            f"argv={h.get('argv')}）⇒ 本进程**拒跑**（并发跑会重复下单）")
    try:
        yield lk
    finally:
        lk.release()


def main(argv: list[str] | None = None) -> int:
    """`python -m live_core.state_lock <state> [--key magic] [--hold S]` —— 冒烟/诊断用。"""
    import argparse                                                # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="live_core.state_lock",
                                 description="同一 state 目录的单飞锁（诊断/冒烟）")
    ap.add_argument("state")
    ap.add_argument("--key", default="magic")
    ap.add_argument("--hold", type=float, default=0.0, help="抢到后持有多少秒（冒烟用）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    lk = FileLock(lock_path(a.state, a.key), key=a.key)
    got = lk.acquire()
    res = {"ok": got, "lock": str(lk.path), "holder": (lk.holder() if got else lk.holder()),
           "pid": os.getpid()}
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(("✓ 抢到" if got else "✗ 已被占用") + f"：{lk.path}"
              + ("" if got else f"（持有者 {res['holder']}）"))
    if got and a.hold > 0:
        time.sleep(a.hold)
    lk.release()
    return 0 if got else 1


if __name__ == "__main__":
    raise SystemExit(main())
