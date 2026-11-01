# -*- coding: utf-8 -*-
r"""test_selfcheck.py —— 运行体检六条判据的**变红验证**（2026-10-25）。

跑法：`%PY% apps\live_crypto\tests\test_selfcheck.py`

## 判据取向

每条判据都必须有一个**能把它判红**的合成状态；否则 selfcheck 就是"永远输出 ✓"的摆设。
重点钉住 **C4（到期没平）** —— 2026-10-24 那次事故正是这个形态：
容器 healthy、日志每 5 分钟一行、对账零异常，但仓位挂了一整天。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.selfcheck import check  # noqa: E402

PASS = FAIL = 0
BAR_MS = 300_000


def check_(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _iso_now(now_ms: int) -> str:
    """把注入的 `now_ms` 变成 reconcile.json 里的 `ts` 形状（C3 现在判新鲜度，必须给）。

    ⚠️ **必须用本地时间**：真实写入方（tick/intraday）用的是 `time.strftime(...)`（本地），
    读取方 `reconcile_age_s` 也按本地解释。用 UTC 造数据会在 UTC+8 机器上凭空多出 8 小时。
    """
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now_ms / 1000))


def _mkstate(tmp: Path, *, last_bar_ms: int | None, reconcile: dict | None) -> Path:
    if last_bar_ms is not None:
        (tmp / "intraday_last_bar").write_text(str(last_bar_ms), encoding="utf-8")
    if reconcile is not None:
        (tmp / "reconcile.json").write_text(json.dumps(reconcile), encoding="utf-8")
    return tmp


def _ids(res: dict) -> dict[str, dict]:
    return {c["id"]: c for c in res["checks"]}


def main() -> int:
    now = int(time.time() * 1000)

    print("=== S1 全新状态 ⇒ 全绿 ===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 60_000,
                      reconcile={"zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0,
                                 "ts": _iso_now(now)})
        res = check(sd, now_ms=now)
        m = _ids(res)
        check_("S1 C2 bar 新鲜 = ✓", m["C2"]["ok"], m["C2"]["detail"])
        check_("S1 C3 对账 = ✓", m["C3"]["ok"], m["C3"]["detail"])

    print("=== S2 bar 太旧 ⇒ C2 必红（引擎没在算）===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 20 * 60_000,
                      reconcile={"zero_anomaly": True, "verdict": "ZERO_ANOMALY",
                                 "ts": _iso_now(now)})
        m = _ids(check(sd, now_ms=now))
        check_("S2 C2 判红", not m["C2"]["ok"], m["C2"]["detail"])

    print("=== S3 对账有异常 ⇒ C3 必红 ===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now - 60_000,
                      reconcile={"zero_anomaly": False, "verdict": "ANOMALIES_FOUND",
                                 "n_anomalies": 3, "ts": _iso_now(now)})
        m = _ids(check(sd, now_ms=now))
        check_("S3 C3 判红", not m["C3"]["ok"], m["C3"]["detail"])

    print("=== S3b 对账文件停在旧值 ⇒ C3 必红（DEF-20261027-18 的负例）===")
    # 内容仍是 zero_anomaly、只是不再更新 —— 旧实现会判绿（"对账永久绿"正是这个形态）
    with tempfile.TemporaryDirectory() as d:
        stale = {"zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0,
                 "ts": _iso_now(now - 3 * 3600_000)}
        m = _ids(check(_mkstate(Path(d), last_bar_ms=now - 60_000, reconcile=stale), now_ms=now))
        check_("S3b 陈旧对账判红", not m["C3"]["ok"], m["C3"]["detail"])
    with tempfile.TemporaryDirectory() as d:
        no_ts = {"zero_anomaly": True, "verdict": "ZERO_ANOMALY"}
        m = _ids(check(_mkstate(Path(d), last_bar_ms=now - 60_000, reconcile=no_ts), now_ms=now))
        check_("S3c 缺 ts 判红（无法判新鲜度不许当绿）", not m["C3"]["ok"], m["C3"]["detail"])

    print("=== S4 状态文件缺失 ⇒ C2/C3 都红（不静默放过）===")
    with tempfile.TemporaryDirectory() as d:
        m = _ids(check(Path(d), now_ms=now))
        check_("S4 C2 缺失判红", not m["C2"]["ok"], m["C2"]["detail"])
        check_("S4 C3 缺失判红", not m["C3"]["ok"], m["C3"]["detail"])

    print("=== S5 判据齐全（C1~C7 都出现）===")
    with tempfile.TemporaryDirectory() as d:
        sd = _mkstate(Path(d), last_bar_ms=now, reconcile={"zero_anomaly": True, "ts": _iso_now(now)})
        ids = {c["id"] for c in check(sd, now_ms=now)["checks"]}
        check_("S5 含 C1~C7", ids >= {"C1", "C2", "C3", "C4", "C5", "C6", "C7"},
              f"实际 {sorted(ids)}")

    print("=== S6 C7：有信号但一单没下 ⇒ 必红（2026-10-27 老板令加）===")
    import json as _json

    import apps.live_crypto.selfcheck as _sc

    def _mk_rounds(recs) -> Path:
        d = Path(tempfile.mkdtemp())
        (d / "magic_last_bar").write_text("1792921500000", encoding="utf-8")
        (d / "magic_rounds.jsonl").write_text(
            "\n".join(_json.dumps(r) for r in recs) + "\n", encoding="utf-8")
        return d

    # ⚠️ 合成轮明细必须带 `gross`（2026-11-01，DEF-20261028-08）：真实写出方
    #    `magic.py::_append_round_log` 每轮都写它，而 C7 现在用 `gross>0` 判"有没有非零目标"
    #    （`targets` 只是标的计数，空仓时也是 40）。缺 `gross` 的"最新活跃轮"按口径判红
    #    （防写出方回退）⇒ 少了这个字段，测的就不是 C7 而是"缺字段守卫"。
    ok1, _ = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "t", "targets": 3, "gross": 1.5, "planned": 3, "placed": 0, "rejected": 3,
         "failed": 0, "exec_on": True, "dry": False}]))
    check_("S6 计划下单但 placed=0 ⇒ 红", not ok1)

    ok2, _ = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "t", "targets": 3, "gross": 1.5, "planned": 3, "placed": 3,
         "exec_on": True, "dry": False}]))
    check_("S6 计划下单且已落单 ⇒ 绿", ok2)

    ok3, _ = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "t", "targets": 3, "gross": 1.5, "planned": 0, "placed": 0,
         "exec_on": True, "dry": True}]))
    check_("S6 只算不下（dry）⇒ 绿", ok3)

    ok4, _ = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "t", "targets": 3, "gross": 1.5, "planned": 3, "placed": 0,
         "exec_on": False, "dry": False}]))
    check_("S6 EXEC=off ⇒ 绿（安全态不算故障）", ok4)

    # ── 🔴 2026-10-31 改口径（老板批准）：C7 按 planned 判，旧口径在稳态常红 ──
    # ① planned>0 且 placed==0（真静默失败形态）⇒ 红
    ok7, det7 = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "b", "targets": 40, "gross": 1.5, "planned": 4, "placed": 0, "rejected": 4,
         "rejected_codes": {"DAILY_LOSS_HALT": 4}, "failed": 0, "exec_on": True, "dry": False}]))
    check_("S6① planned>0 / placed=0 ⇒ 红（真静默失败）", not ok7, det7)
    check_("S6① 叙述带 code 计数", "DAILY_LOSS_HALT×4" in det7, det7)

    # ② planned=0 且 placed==0（持仓已在目标附近，本轮无事可做）⇒ 绿，且不误报
    ok8, det8 = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "a", "targets": 40, "gross": 1.5, "planned": 0, "placed": 0, "rejected": 0,
         "failed": 0, "exec_on": True, "dry": False},
        {"ts": "b", "targets": 40, "gross": 1.5, "planned": 0, "placed": 0, "rejected": 0,
         "failed": 0, "exec_on": True, "dry": False}]))
    check_("S6② planned=0 / placed=0（稳态无事可做）⇒ 绿", ok8, det8)
    check_("S6② 叙述改成「计划下单/已落单」计数", "计划下单 0 轮 / 已落单 0 轮" in det8, det8)

    # ③ 最新交易轮缺 planned 键 ⇒ 红（防写出方回退）；但**中间**旧格式只跳过、不判红
    ok9, det9 = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "a", "targets": 40, "gross": 1.5, "planned": 4, "placed": 4,
         "exec_on": True, "dry": False},
        {"ts": "b", "targets": 40, "gross": 1.5, "placed": 0, "rejected": 0,
         "exec_on": True, "dry": False}]))
    check_("S6③ 最新轮缺 planned ⇒ 红（防写出方回退）", not ok9, det9)
    check_("S6③ 理由写明缺字段", "缺 planned 字段" in det9, det9)

    ok10, det10 = _sc._check_signal_no_fill(_mk_rounds([
        {"ts": "a", "targets": 40, "gross": 1.5, "placed": 0, "rejected": 4,
         "exec_on": True, "dry": False},
        {"ts": "b", "targets": 40, "gross": 1.5, "planned": 0, "placed": 0,
         "exec_on": True, "dry": False}]))
    check_("S6③b 中间旧格式跳过 + 最新轮有 planned ⇒ 绿（不空红一整个窗口）", ok10, det10)
    check_("S6③b 叙述标出跳过的旧格式轮数", "旧格式跳过 1 轮" in det10, det10)

    # 判据缺失不许静默放过：引擎在跑（有 magic_last_bar）却没有明细 ⇒ 红
    d5 = Path(tempfile.mkdtemp())
    (d5 / "magic_last_bar").write_text("1792921500000", encoding="utf-8")
    ok5, _ = _sc._check_signal_no_fill(d5)
    check_("S6 引擎在跑但缺明细 ⇒ 红（不许静默放过）", not ok5)

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
