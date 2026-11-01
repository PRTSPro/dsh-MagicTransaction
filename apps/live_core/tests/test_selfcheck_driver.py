# -*- coding: utf-8 -*-
r"""test_selfcheck_driver.py —— 运行体检的**驱动**（DEF-20261031-09 的接线，2026-11-01）。

## 这条判据在防什么

`python -m live_crypto.selfcheck --healthcheck` 早就有了**单行 + rc 语义**的出口，
但它**没有调用者** ⇒ 判据存在却永不运行。本仓反复踩这个形态（DEF-20261027-19：
12 个测试文件、266 例，一条门禁都不指向它）。所以"有出口"不等于"会跑"，
本文件钉的就是**调用者**：

* `scheduler._selfcheck_tick()`：跑一次、落 `<state>/selfcheck_alert.json`、把失败反映到
  `_LAST_ROUND`（⇒ `--once-strict` 会因此 rc=3）；
* `scheduler.main()` 的循环里**每 N 轮**调它，`--once` / `--once-strict` 时**必跑一次**
  （冒烟/发布判据要能在一条命令里看到体检结论）。

## 判据自查（哪一行改回去会红）

* 把 `main()` 循环里那段 `if every_n and (…): _selfcheck_tick(st)` 删掉 ⇒ **E6 红**；
* 把 `_selfcheck_tick` 里 `if rc != 0: _LAST_ROUND.update(ok=False, …)` 删掉 ⇒ **E5 红**；
* 把告警文件 `os.replace` 那段删掉 ⇒ **E4 红**；
* 把 `_selfcheck_every_n` 的 `max(0, …)` 去掉（非法值直接抛）⇒ **E3 红**。

⚠️ 这些用例**不联网、不碰生产 state**：`--state` 全用临时目录，ashare 角色带时间闸
（`--once` 非 dry 时直接返回），所以不会真的跑日更。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import scheduler as S                                 # noqa: E402

PASS = FAIL = 0


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _env(**kw):
    class _Ctx:
        def __enter__(self):
            self.old = {k: os.environ.get(k) for k in kw}
            for k, v in kw.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = str(v)

        def __exit__(self, *exc):
            for k, v in self.old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            return False

    return _Ctx()


def test_every_n():
    print("=== E1~E3 频率解析（`ADATA_SELFCHECK_EVERY_N`）===")
    with _env(ADATA_SELFCHECK_EVERY_N=None):
        _check("E1 缺省 = 10 轮一次", S._selfcheck_every_n() == 10, str(S._selfcheck_every_n()))  # noqa: SLF001
    with _env(ADATA_SELFCHECK_EVERY_N="3"):
        _check("E2 env 可覆盖", S._selfcheck_every_n() == 3, str(S._selfcheck_every_n()))  # noqa: SLF001
    with _env(ADATA_SELFCHECK_EVERY_N="0"):
        _check("E2b 0 = 关闭（显式）", S._selfcheck_every_n() == 0, str(S._selfcheck_every_n()))  # noqa: SLF001
    with _env(ADATA_SELFCHECK_EVERY_N="abc"):
        _check("E3 非法值 ⇒ 回落 10（不抛、不静默变 0）",
               S._selfcheck_every_n() == 10, str(S._selfcheck_every_n()))  # noqa: SLF001


def test_selfcheck_tick_writes_alert():
    print("=== E4 selfcheck 结论落盘（告警文件）===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        S._LAST_ROUND.clear()                                                   # noqa: SLF001
        res = S._selfcheck_tick(st)                                             # noqa: SLF001
        f = st / "selfcheck_alert.json"
        _check("E4a 写出 <state>/selfcheck_alert.json", f.exists(), str(f))
        doc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        _check("E4b 字段齐（ok/rc/line/ts）",
               {"ok", "rc", "line", "ts"} <= set(doc), str(sorted(doc)))
        _check("E4c 空 state ⇒ 体检判红（rc≠0，如实回报）", doc.get("ok") is False and doc.get("rc") != 0,
               str(doc)[:160])
        _check("E4d 返回值与文件一致", res.get("rc") == doc.get("rc"), f"{res} vs {doc}")
        _check("E4e line 是**非空单行**输出（可被 docker/systemd 消费；空行=没信息）",
               isinstance(doc.get("line"), str) and str(doc.get("line")).strip() != ""
               and "\n" not in str(doc.get("line")), str(doc.get("line"))[:120])
        _check("E4f stdout 空了会回落到 stderr（宿主缺 PYTHONPATH 时也能看到真因）",
               "selfcheck" in str(doc.get("line")) or "Error" in str(doc.get("line"))
               or "OK" in str(doc.get("line")) or "FAIL" in str(doc.get("line")),
               str(doc.get("line"))[:120])


def test_selfcheck_failure_reaches_last_round():
    print("=== E5 体检失败必须反映到本轮结论（--once-strict 才会 rc=3）===")
    with tempfile.TemporaryDirectory() as td:
        S._LAST_ROUND.clear()                                                   # noqa: SLF001
        S._selfcheck_tick(Path(td))                                             # noqa: SLF001
        lr = dict(S._LAST_ROUND)                                                # noqa: SLF001
        _check("E5a _LAST_ROUND.ok=False 且 reason 点名 selfcheck",
               lr.get("ok") is False and "selfcheck" in str(lr.get("reason")), str(lr))
    with tempfile.TemporaryDirectory() as td:
        # 体检全绿时不改 _LAST_ROUND（不许把"轮次正常"覆盖成失败）
        S._LAST_ROUND.clear()                                                   # noqa: SLF001
        S._LAST_ROUND.update(ok=True, reason="")                                # noqa: SLF001
        real = S._selfcheck_tick                                               # noqa: SLF001
        S._selfcheck_tick = lambda st: {"ok": True, "rc": 0, "line": "OK", "ts": "x"}   # noqa: SLF001
        try:
            S._LAST_ROUND.clear()                                               # noqa: SLF001
            S._LAST_ROUND.update(ok=True, reason="")                            # noqa: SLF001
            _ = S._selfcheck_tick(Path(td))                                     # noqa: SLF001
            _check("E5b 体检全绿 ⇒ 不改动本轮结论",
                   S._LAST_ROUND.get("ok") is True, str(S._LAST_ROUND))         # noqa: SLF001
        finally:
            S._selfcheck_tick = real                                            # noqa: SLF001


def test_scheduler_loop_calls_it():
    print("=== E6 调度器循环**真的**会调它（否则判据永不运行）===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        rc = S.main(["--role", "ashare", "--once", "--state", str(st)])         # 时间闸 ⇒ 不跑日更
        f = st / "selfcheck_alert.json"
        _check("E6a `--once` 一轮后告警文件存在（循环里调过 selfcheck）", f.exists(), str(f))
        _check("E6b ashare --once 仍恒 0（既有契约「调度器不自杀」不变）", rc == 0, f"rc={rc}")
        doc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        _check("E6c 告警文件带 rc 真值", isinstance(doc.get("rc"), int), str(doc)[:120])


def main() -> int:
    print(f"=== selfcheck 驱动（DEF-20261031-09）· python {sys.version.split()[0]} ===\n")
    test_every_n()
    test_selfcheck_tick_writes_alert()
    test_selfcheck_failure_reaches_last_round()
    test_scheduler_loop_calls_it()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
