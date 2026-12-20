# -*- coding: utf-8 -*-
r"""test_magic_lock.py —— **magic 单飞锁 × 调度器**的变红回归（DEF-20261101-06，2026-11-01）。

跑法：`%PY% apps\live_crypto\tests\test_magic_lock.py`（rc=0 全绿）

## 这次事故（生产，2026-11-01 05:22:50 → 05:31:39，全停 9 分钟）

部署后 magic 引擎**每轮 0.2 秒 rc=1**、9 分钟一轮没跑成。两处根因，**缺一不可**：

1. **父子抢同一把锁**：`live_core/scheduler.py::_crypto_magic_tick` 在**调度器进程内**先
   `single_flight(key="magic")`，然后把 magic 当**子进程**拉起；而子进程里的
   `magic._single_flight_magic` 再抢**同一个** `<state>/magic.lock` ⇒ 必然 `LockHeld`
   （锁文件实证：`{"pid":1,"key":"magic","argv":".../scheduler.py --role crypto"}` = 调度器自己）。
2. **LOCK_HELD 返回体缺字段**：跳过分支只回 `schema/ok/engine/skipped/dry_run/code/reason`，
   **没有 `env`/`exec_on`** ⇒ `main()` 打印 `res['env']` KeyError ⇒ 本该 rc=0 的跳过变成 rc=1 崩溃。

## 判据（每条都能"改回错实现就变红"）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 | 锁被占时 `main()` **rc=0** 且打印 `[skip]`（不崩） | 把 `main()` 改回 `res['env']` ⇒ KeyError ⇒ rc=1 |
| T2 | `--json` 的跳过返回体含 `env`/`exec_on`/`dry_run` | 删掉任一字段 ⇒ 红 |
| T3 | **外部**（另一个真进程）并发跑 magic 仍被拒，且 rc=0 | 去掉引擎级锁 ⇒ 红（单飞锁原始目的不能丢） |
| T3c | 反证：同一探针在**没人持锁**时必须能抢到 | 探针本身失效（永远 HELD）⇒ 红（防假绿） |
| T4 | 持锁的轮内调 `_fills_sync` 返回真实结果（三键） | 把 @_single_flight_magic 挂回 `_fills_sync` ⇒ 回 LOCK_HELD ⇒ 红 |
| S1 | **调度器拉起的子进程能真抢到锁**（本次事故的回归主线） | 把 `_guarded(st,"magic",…)` 加回调度器 ⇒ 子进程 HELD ⇒ 红 |
| S2 | 子进程成功后 `_LAST_ROUND.ok=True`（`--once-strict` 据此判通过） | 不把 rc 写进 `_LAST_ROUND` ⇒ 红 |
| S3 | 子进程的命令仍是 `live_crypto.magic`（别靠"换个入口"绕过） | 改成别的模块 ⇒ 红 |
| S4 | 外部持锁时调度器这一轮也**拿不到**（引擎级锁仍是真锁） | 去掉引擎级锁 ⇒ 红 |
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_APPS = Path(__file__).resolve().parents[2]                 # <repo>/apps
sys.path.insert(0, str(_APPS))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import scheduler as S                         # noqa: E402
from live_core.state_lock import LockHeld, single_flight      # noqa: E402
from live_crypto import magic                                # noqa: E402

PASS = FAIL = 0

#: 子进程探针：**只抢锁**（不联网、不读策略），把结果打在 stdout 上。
_PROBE = r"""
import os, sys
sys.path.insert(0, os.environ["_T_APPS"])
from live_core.state_lock import single_flight, LockHeld
try:
    with single_flight(os.environ["_T_STATE"], key="magic", tag="magic-round"):
        print("GOT")
except LockHeld:
    print("HELD")
    raise SystemExit(1)
"""


def chk(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}: got={got!r} want={want!r}")


def _child_env(state: Path, **extra) -> dict:
    """子进程 env：显式给 state 与 PYTHONPATH（容器里没这两样就 ImportError/写错目录）。"""
    env = {**os.environ, "ADATA_STATE_DIR": str(state),
           "PYTHONPATH": str(_APPS) + os.pathsep + (os.environ.get("PYTHONPATH") or "")}
    env.pop("ADATA_ROOT", None)          # `_root()` 若要反推就别被宿主容器变量带偏
    env.update({k: str(v) for k, v in extra.items()})
    return env


def _run_probe(state: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", _PROBE],
                          env=_child_env(state, _T_APPS=_APPS, _T_STATE=state),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def _run_magic_cli(state: Path, *args: str) -> subprocess.CompletedProcess:
    """**真起一个 magic 进程**（= 容器外 `docker exec … live_crypto.magic` 的同款路径）。"""
    return subprocess.run([sys.executable, "-m", "live_crypto.magic", *args],
                          env=_child_env(state), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="magiclock_"))
    old_state = os.environ.get("ADATA_STATE_DIR")
    try:
        print("=== magic 单飞锁 × 调度器（DEF-20261101-06）===")

        # ── T1/T2/T3：锁被占时的三条路径（同进程 / 真子进程 / --json）──
        st = tmp / "held"
        st.mkdir(parents=True)
        os.environ["ADATA_STATE_DIR"] = str(st)
        with single_flight(st, key="magic", tag="test-holds-it"):
            # T1：人读分支 —— 事故现场（调度器就是这么调子进程的：不带 --json）
            buf = io.StringIO()
            crash = ""
            try:
                with contextlib.redirect_stdout(buf):
                    rc1 = magic.main([])
            except BaseException as e:                               # noqa: BLE001
                # 事故形态就是这里抛 KeyError ⇒ 记下来当红的证据（别让整个测试栈崩掉，
                # 否则 S1/S2 那几条根本跑不到，报告里就只剩一个 traceback）
                crash = f"{type(e).__name__}: {e}"
                rc1 = 1
            out = buf.getvalue()
            chk("T1 锁被占 ⇒ main() rc=0（跳过不是故障）", rc1, 0)
            chk("T1a main() 不许抛异常（事故 = KeyError: env）", crash or "(未抛)", "(未抛)")
            chk("T1b 打印了 [skip]（不是崩栈）", "[skip]" in out, True)
            chk("T1c 表头里 env/exec 有值（不再 KeyError）",
                ("env=testnet" in out) and ("exec=" in out), True)
            try:
                res = magic.run_round(env="testnet", dry_run=True)
            except Exception as e:                                   # noqa: BLE001
                res = {"_raised": f"{type(e).__name__}: {e}"}
            chk("T1d run_round 锁被占时**返回**结果（不抛）", "_raised" in res, False)
            chk("T1e code=LOCK_HELD", res.get("code"), "LOCK_HELD")

            # T2：机器接口 —— 返回体必须含 env/exec_on/dry_run（缺一个就红）
            for k in ("env", "exec_on", "dry_run"):
                chk(f"T2 跳过返回体含 {k}", k in res, True)
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = magic.main(["--json"])
            try:
                body = json.loads((buf2.getvalue() or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                body = {}
            chk("T2b --json rc=0", rc2, 0)
            chk("T2c --json 返回体含 env/exec_on/dry_run",
                all(k in body for k in ("env", "exec_on", "dry_run")), True)

            # T3：**外部**（另一个真进程）并发跑 magic —— 单飞锁的原始目的
            p3 = _run_magic_cli(st)
            chk("T3 外部并发进程 rc=0（引擎把『拒跑』记成跳过）", p3.returncode, 0)
            # ⚠️ 判据用 `single_flight` 自己的措辞（"同一 state 目录已有另一轮在跑"），
            #    不用 `FileLock.__enter__` 的那句"锁被占用"—— 后者是另一条路径。
            # ⚠️ 也别断言消息里带 pid：Windows 上 msvcrt 的锁**连读都拒**（实测 PermissionError），
            #    所以 `holder()` 在 Windows 恒返回 `{}`（pid=None），Linux 上才有值。
            chk("T3b 外部并发进程打印 [skip] + 拒跑原因",
                ("[skip]" in (p3.stdout or ""))
                and ("已有另一轮在跑" in (p3.stdout or "")), True)

            # T4（DEF-20261207-04 acceptance ④）嵌套负例：**在持锁的 run_round 内**调
            #    `_fills_sync` 必须返回真实同步结果（fetched/added/symbols 三键），不得回
            #    LOCK_HELD 字典。修法前 `_fills_sync` 自己挂 @_single_flight_magic ⇒ 恒 LOCK_HELD。
            class _NoTradeClient:
                def user_trades(self, symbol, start_ms=0, end_ms=0):
                    return []

            class _EmptyLedger:
                def recent_orders(self):
                    return []

                def record_fills(self, rows):
                    return len(rows)

            r4 = magic._fills_sync(_NoTradeClient(), _EmptyLedger(),
                                   positions=[], tgts={"BTCUSDT": 0.1})
            chk("T4 持锁内 _fills_sync 返回真实同步结果（code 不是 LOCK_HELD）",
                r4.get("code"), None)
            chk("T4b 含 fetched/added/symbols 三键",
                all(k in r4 for k in ("fetched", "added", "symbols")), True)
            chk("T4c 符号数按目标计（该轮确实同步了 BTCUSDT）", r4.get("symbols"), 1)

        # T3c：反证 —— 没人持锁时同一个探针必须能抢到（否则 T3 是假绿）
        st_free = tmp / "free"
        st_free.mkdir(parents=True)
        pf = _run_probe(st_free)
        chk("T3c 反证：无人持锁时探针能抢到（GOT）", (pf.stdout or "").strip(), "GOT")

        # ── S1~S3：调度器 → 子进程这条缝（本次事故的回归主线）──
        st2 = tmp / "sched"
        st2.mkdir(parents=True)
        cap: dict = {}
        orig_run = S._run

        def _fake_run(cmd, st_, label, timeout):
            """把"起 magic 子进程"换成"起一个真的去抢 magic 锁的进程"（离线、确定性）。"""
            cap.update(cmd=list(cmd), label=label)
            p = _run_probe(Path(st_))
            cap["probe"] = (p.stdout or "").strip()
            return p.returncode

        S._run = _fake_run
        S._LAST_ROUND.clear()
        try:
            S._crypto_magic_tick(st2, dry=False)
        finally:
            S._run = orig_run
        chk("S1 调度器拉起的子进程能抢到 magic 锁（父子不再互斥）", cap.get("probe"), "GOT")
        chk("S2 子进程成功后 _LAST_ROUND.ok=True", S._LAST_ROUND.get("ok"), True)
        chk("S3 子进程入口仍是 live_crypto.magic",
            "live_crypto.magic" in " ".join(cap.get("cmd") or []), True)
        chk("S3b 日志标签仍是 crypto.magic（判据/巡检按它取行）", cap.get("label"), "crypto.magic")

        # ── S4：外部持锁时，调度器这一轮照样拿不到（引擎级锁是真的）──
        S._LAST_ROUND.clear()
        S._run = _fake_run
        cap.clear()
        try:
            with single_flight(st2, key="magic", tag="external-holds-it"):
                S._crypto_magic_tick(st2, dry=False)
        finally:
            S._run = orig_run
        chk("S4 外部持锁 ⇒ 调度器侧子进程拿不到（引擎级锁仍生效）", cap.get("probe"), "HELD")
        chk("S4b 且这一轮被判失败（ok=False）", S._LAST_ROUND.get("ok"), False)

        print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
        return 0 if FAIL == 0 else 1
    finally:
        if old_state is None:
            os.environ.pop("ADATA_STATE_DIR", None)
        else:
            os.environ["ADATA_STATE_DIR"] = old_state
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
