# -*- coding: utf-8 -*-
r"""test_scheduler.py —— 调度器的离线自测（不起容器、不联网）。

跑法：`%PY% apps\live_core\tests\test_scheduler.py`

判据取向（每条都能变红）：
  · **单飞**：同 state 目录起第二个调度器必须被拒（否则两个进程同时下单/出单）
  · **陈旧锁回收**：pid 不活的锁要能自动回收（否则崩溃一次就永远起不来）
  · **时区口径**：ashare=UTC+8 / crypto=UTC（这条错了 = 前视一天）
  · **任务异常不杀调度器**：tick 抛异常后循环还要继续
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import scheduler  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="sched_"))
    try:
        print("=== scheduler 自测 ===")
        st = tmp / "s"

        # 时区口径（这两条错了就是前视一天）
        chk("ashare 时区 = UTC+8", scheduler._now("Asia/Shanghai").utcoffset().total_seconds(), 8 * 3600)
        chk("crypto 时区 = UTC", scheduler._now("UTC").utcoffset().total_seconds(), 0)

        # 正常起 + --once
        rc = scheduler.main(["--role", "ashare", "--state", str(st), "--once", "--interval", "1"])
        chk("--once rc=0", rc, 0)
        chk("version.json 落盘", (st / "version.json").exists(), True)
        chk("heartbeat 落盘", (st / "heartbeat.json").exists(), True)
        chk("锁已释放", (st / "scheduler.lock").exists(), False)

        # 单飞：造一把"**别的**活着的 pid"的锁（用自己的 pid 不行 —— 实现里对 self-pid
        # 有幂等短路，那是刻意的：同进程重复 acquire 不该自杀）
        st2 = tmp / "s2"
        st2.mkdir(parents=True)
        import subprocess
        import os
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            (st2 / "scheduler.lock").write_text(f"{sleeper.pid} fake\n", encoding="utf-8")
            try:
                scheduler.main(["--role", "ashare", "--state", str(st2), "--once"])
            except SystemExit as e:
                chk("活锁 ⇒ 拒绝起第二个", "已有调度器在跑" in str(e), True)
            else:
                chk("活锁 ⇒ 拒绝起第二个", "没有抛 SystemExit", "应抛")
        finally:
            sleeper.kill()
            sleeper.wait(timeout=10)

        # 陈旧锁回收：pid 一定不存在的
        st3 = tmp / "s3"
        st3.mkdir(parents=True)
        (st3 / "scheduler.lock").write_text("999999999 dead\n", encoding="utf-8")
        rc = scheduler.main(["--role", "crypto", "--state", str(st3), "--once"])
        chk("陈旧锁可回收", rc, 0)

        # 任务异常不杀调度器：monkeypatch tick 抛错
        st4 = tmp / "s4"
        orig = scheduler._ashare_tick

        def boom(_st, _dry):
            raise RuntimeError("故意炸")

        scheduler._ashare_tick = boom
        try:
            rc = scheduler.main(["--role", "ashare", "--state", str(st4), "--once"])
        finally:
            scheduler._ashare_tick = orig
        chk("tick 抛错仍 rc=0（调度器不自杀）", rc, 0)
        chk("异常写进了 scheduler.log",
            (st4 / "scheduler.log").exists()
            and "故意炸" in (st4 / "scheduler.log").read_text(encoding="utf-8"), True)

        # 执行开关关闭时：必须明确说"不下单"（不许假装在交易）
        # 2026-10-23 更新：执行层已接线（P4），文案从"未接线"改为"只读账户+对账，不下单"；
        # 判据的**实质**不变 —— 开关 off 时日志必须出现"不下单"。
        st5 = tmp / "s5"
        rc = scheduler.main(["--role", "crypto", "--state", str(st5), "--once", "--dry-run"])
        log = (st5 / "scheduler.log").read_text(encoding="utf-8") if (st5 / "scheduler.log").exists() else ""
        chk("crypto 开关关闭时明确记账", "不下单" in log, True)
        chk("crypto --dry-run rc=0", rc, 0)

        # ── `--once-strict`：**退出码带本轮结论**（2026-10-28 加）────────────────────
        #    与 `--once` 的区别是刻意的：`--once` 保「调度器不自杀」（失败仍 rc=0），
        #    `--once-strict` 给冒烟/发布判据用 —— 轮次失败必须能被外部看见。
        st6 = tmp / "s6"
        rc6 = scheduler.main(["--role", "crypto", "--state", str(st6), "--once-strict",
                              "--dry-run"])
        log6 = (st6 / "scheduler.log").read_text(encoding="utf-8")

        # 桩掉 tick 让它"报成功"，验 rc=0 的那一侧（否则本机没交易所 ⇒ 恒失败）
        import live_core.scheduler as S
        orig_tick = S._crypto_tick
        orig_self = S._selfcheck_tick

        def _ok_tick(st, dry):
            S._LAST_ROUND.update(ok=True)

        def _ok_self(st):
            return {"ok": True, "rc": 0, "line": "OK", "ts": "x"}

        # 🔴 DEF-20261031-09（2026-11-01）：调度器现在**每 N 轮**（且 `--once*` 必跑一次）
        #    拉起 `selfcheck --healthcheck`，体检失败会把 `_LAST_ROUND.ok` 压成 False
        #    ⇒ `--once-strict` 随之 rc=3。所以"轮次成功 ⇒ rc=0"这条必须先桩掉**体检**，
        #    否则它测的是体检而不是轮次。
        S._crypto_tick = _ok_tick
        S._selfcheck_tick = _ok_self
        try:
            st7 = tmp / "s7"
            rc7 = scheduler.main(["--role", "crypto", "--state", str(st7), "--once-strict",
                                  "--dry-run"])

            def _bad_self(st):
                S._LAST_ROUND.update(ok=False, reason="selfcheck rc=1：桩")
                return {"ok": False, "rc": 1, "line": "FAIL", "ts": "x"}

            # 反方向：轮次成功 + **体检红** ⇒ rc=3（体检失败必须浮上退出码，不许被轮次掩盖）
            S._selfcheck_tick = _bad_self
            st8 = tmp / "s8"
            rc8 = scheduler.main(["--role", "crypto", "--state", str(st8), "--once-strict",
                                  "--dry-run"])
        finally:
            S._crypto_tick = orig_tick
            S._selfcheck_tick = orig_self

        chk("--once-strict 轮次失败 ⇒ rc=3（不再静默绿）", rc6, 3)
        chk("--once-strict 失败原因写进日志", "--once-strict：本轮失败" in log6, True)
        chk("--once-strict 轮次成功 ⇒ rc=0", rc7, 0)
        chk("轮次成功但体检红 ⇒ rc=3（体检失败浮上退出码，DEF-20261031-09）", rc8, 3)

        # ── 调度器 → magic 的胶水（2026-10-28）─────────────────────────────────
        #    生产入口是 `_crypto_magic_tick`（起子进程 `python -m live_crypto.magic`），
        #    单独测 magic.run_round 覆盖不到这条缝。
        import live_core.scheduler as S2

        # G1 子进程 rc 必须进 `_LAST_ROUND`，否则 --once-strict 在 magic 模式下永远"没判据"
        seen = {}
        orig_run = S2._run

        def _fake_run(cmd, st_, label, timeout):
            seen["cmd"] = cmd
            seen["label"] = label
            return 1                      # 模拟"magic 子进程失败"

        S2._run = _fake_run
        S2._LAST_ROUND.clear()
        try:
            st8 = tmp / "s8"
            st8.mkdir(parents=True, exist_ok=True)
            S2._crypto_magic_tick(st8, dry=False)
        finally:
            S2._run = orig_run
        chk("G1 magic 子进程失败 ⇒ _LAST_ROUND.ok=False", S2._LAST_ROUND.get("ok"), False)
        chk("G2 传给子进程的是 live_crypto.magic",
            "live_crypto.magic" in " ".join(seen.get("cmd") or []), True)

        # G3 `--once-strict` 在 magic 模式下据此返回 3
        os.environ["ADATA_CRYPTO_MODE"] = "magic"
        S2._LAST_ROUND.clear()
        S2._run = _fake_run
        try:
            st9 = tmp / "s9"
            rc9 = S2.main(["--role", "crypto", "--state", str(st9), "--once-strict"])
        finally:
            S2._run = orig_run
            os.environ.pop("ADATA_CRYPTO_MODE", None)
        chk("G3 magic 模式下 --once-strict 轮次失败 ⇒ rc=3", rc9, 3)

        # G4 `_run` 必须给子进程显式传 ADATA_STATE_DIR（否则 --state 起的调度器写错目录）
        cap = {}

        class _P:
            returncode = 0
            stdout = "ok"
            stderr = ""

        orig_sp = S2.subprocess.run

        def _fake_sp(cmd, **kw):
            cap.update(kw)
            return _P()

        S2.subprocess.run = _fake_sp
        try:
            S2._run([sys.executable, "-c", "pass"], tmp / "s10", "probe", 5.0)
        finally:
            S2.subprocess.run = orig_sp
        chk("G4 子进程 env 里 ADATA_STATE_DIR = 本次 state",
            (cap.get("env") or {}).get("ADATA_STATE_DIR"), str(tmp / "s10"))

        print(f"=== {_pass} PASS / {_fail} FAIL ===")
        return 1 if _fail else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
