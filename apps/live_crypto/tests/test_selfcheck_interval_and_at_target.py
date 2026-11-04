# -*- coding: utf-8 -*-
r"""selfcheck 两条判据的**周期/口径**修正回归（2026-11-04，magicr5 15m 上线收尾）。

跑法：`%PY% apps\live_crypto\tests\test_selfcheck_interval_and_at_target.py`（离线，秒级）

## 病灶

**C2 bar 新鲜**：原先写死 5m（`BAR_MS` + 8 分钟上限）⇒ 15m 策略的 `magic_last_bar`
每 15 分钟才推一次 ⇒ 按 5m 折算**必然"陈旧"** ⇒ C2 假红（实测报错文本自己露馅：
bar 标 `13:45` 却写"`13:50` 收盘"）。改法：按**活跃策略的 `bar_ms`** 折算，
上限 = bar 宽度 + 3 分钟容差（5m ⇒ 8 分钟，与旧口径逐位一致）。

**C7 信号未落单**：把「目标差额 < 最小名义 / 不可量化」的合法拒单当成"信号丢了"。
r5 实测：目标 −0.1855455 ≈ 824.6U、实际 820.46U ⇒ 差 1.4~4.5U < 5U 最小名义 ⇒
引擎拒单是**对的**。改法：拒单码**全部**∈{BELOW_MIN_NOTIONAL, QTY_UNQUANTIZABLE} 且 failed=0
⇒ 记「已到目标」，不算红；**其它码 / 无任何拒单理由 / 有 failed ⇒ 照旧判红**。

## 判据（七例，全部能变红）

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 | **15m** 策略：marker 13:45、墙钟 14:05（收盘后 5 分钟）⇒ **C2 ok**（旧实现判红） | 把 bar_ms 退回 5m ⇒ T1 红 |
| T2 | **5m** 策略：收盘后 6 分钟 ⇒ ok；10 分钟 ⇒ 红（口径逐位不变） | 把上限放大 ⇒ T2 的后半红 |
| T3 | **15m** 策略：收盘后 20 分钟 ⇒ **红**（真陈旧照红） | 让它恒 ok ⇒ T3 红 |
| T4 | C7：planned=1/placed=0，拒单**全是** `BELOW_MIN_NOTIONAL` ⇒ **ok** | 删掉"已到目标"分支 ⇒ T4 红 |
| T5 | C7：拒单是 `R_GROSS_EXCEEDED`（别的码）⇒ **红** | 把判据改成"有拒单就算过" ⇒ T5 红 |
| T6 | C7：planned=1/placed=0、**没有任何拒单** ⇒ **红** | 同上 ⇒ T6 红 |
| T7 | C7：`BELOW_MIN_NOTIONAL` + `failed=1` ⇒ **红** | 忽略 failed ⇒ T7 红 |
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                           # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))

from live_crypto.selfcheck import check                          # noqa: E402

PASS = FAIL = 0
M5, M15 = 300_000, 900_000
T0 = 1793796000000        # 2026-11-04T14:00:00Z（固定时钟，避免随墙钟腐烂）


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def run(state_dir: Path, *, interval: str, bar_ms: int, now_ms: int,
        name: str = "t") -> dict:
    """跑真 `check()`，把 `load_spec` 换成给定周期；返回 {id: check}。"""
    import live_crypto.intraday as IN

    old = IN.load_spec
    try:
        IN.load_spec = lambda *a, **k: {"name": name, "interval": interval,
                                        "bar_ms": bar_ms}      # noqa: ARG005
        res = check(state_dir, now_ms=now_ms)
    finally:
        IN.load_spec = old
    return {c["id"]: c for c in res["checks"]}


def state_with_rounds(rounds: list[dict]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="_sc_"))
    (d / "magic_last_bar").write_text(str(T0 - M15), encoding="utf-8")
    (d / "magic_rounds.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rounds), encoding="utf-8")
    return d


def rnd(**kw) -> dict:
    base = {"ts": "2026-11-04T13:45:00", "bar": "2026-11-04T13:45:00", "strategy": "t",
            "targets": 57, "gross": 0.185546, "sizing": "frac_x_lev",
            "planned": 1, "placed": 0, "rejected": 1, "failed": 0,
            "rejected_codes": {"BELOW_MIN_NOTIONAL": 1}, "exec_on": True, "dry": False,
            "targets_full": {"STXUSDT": -0.1855455}}
    base.update(kw)
    return base


def main() -> int:
    print("=" * 78)
    print("selfcheck C2/C7 · 周期与「已到目标」口径")
    print("=" * 78)
    d = Path(tempfile.mkdtemp(prefix="_sc_c2_"))
    (d / "magic_last_bar").write_text(str(T0 - M15), encoding="utf-8")   # 13:45

    print("\n== T1 15m：收盘(14:00)后 5 分钟 ⇒ C2 ok ==")
    c2 = run(d, interval="15m", bar_ms=M15, now_ms=T0 + 5 * 60_000)["C2"]
    ok("T1 C2 ok", c2["ok"] is True, c2["detail"])
    ok("T1 明细标明 15m", "15m" in c2["detail"], c2["detail"][:160])

    print("\n== T2 5m：收盘后 1 分钟 ok / 11 分钟红（旧口径不变）==")
    d5 = Path(tempfile.mkdtemp(prefix="_sc_c2_5m_"))
    (d5 / "magic_last_bar").write_text(str(T0 - M5), encoding="utf-8")   # 13:55 ⇒ 14:00 收盘
    c2a = run(d5, interval="5m", bar_ms=M5, now_ms=T0 + 1 * 60_000)["C2"]
    ok("T2a 收盘后 1 分钟 ⇒ ok", c2a["ok"] is True, c2a["detail"])
    c2b = run(d5, interval="5m", bar_ms=M5, now_ms=T0 + 11 * 60_000)["C2"]
    ok("T2b 收盘后 11 分钟 ⇒ 红", c2b["ok"] is False, c2b["detail"])

    print("\n== T3 15m：收盘后 20 分钟 ⇒ 红（真陈旧照红）==")
    c2c = run(d, interval="15m", bar_ms=M15, now_ms=T0 + 20 * 60_000)["C2"]
    ok("T3 C2 红", c2c["ok"] is False, c2c["detail"])

    print("\n== T4 C7：拒单全是 BELOW_MIN_NOTIONAL ⇒ ok（已到目标）==")
    c7a = run(state_with_rounds([rnd()]), interval="15m", bar_ms=M15,
              now_ms=T0 + 5 * 60_000)["C7"]
    ok("T4 C7 ok", c7a["ok"] is True, c7a["detail"])
    ok("T4 明细写「已到目标」", "已到目标" in c7a["detail"], c7a["detail"][:200])

    print("\n== T5 C7：别的拒单码 ⇒ 红 ==")
    c7b = run(state_with_rounds([rnd(rejected_codes={"R_GROSS_EXCEEDED": 1})]),
              interval="15m", bar_ms=M15, now_ms=T0 + 5 * 60_000)["C7"]
    ok("T5 C7 红", c7b["ok"] is False, c7b["detail"])

    print("\n== T6 C7：planned>0 却无任何拒单理由 ⇒ 红 ==")
    c7c = run(state_with_rounds([rnd(rejected=0, rejected_codes={})]),
              interval="15m", bar_ms=M15, now_ms=T0 + 5 * 60_000)["C7"]
    ok("T6 C7 红", c7c["ok"] is False, c7c["detail"])

    print("\n== T7 C7：BELOW_MIN_NOTIONAL 但 failed=1 ⇒ 红 ==")
    c7d = run(state_with_rounds([rnd(failed=1)]),
              interval="15m", bar_ms=M15, now_ms=T0 + 5 * 60_000)["C7"]
    ok("T7 C7 红", c7d["ok"] is False, c7d["detail"])

    print("\n== T8 C3 对账新鲜度：15m ⇒ 上限 31 分钟（20 分钟 ok / 40 分钟红）==")
    def c3_case(minutes_ago: int) -> dict:
        dd = Path(tempfile.mkdtemp(prefix="_sc_c3_"))
        (dd / "magic_last_bar").write_text(str(T0 - M15), encoding="utf-8")
        import datetime as _dt
        # `_reconcile_age_s()` 用**真实墙钟**算年龄（不吃注入的 now_ms）⇒ ts 必须相对墙钟写，
        # 否则测试会"随墙钟腐烂"（这正是本仓已知陷阱里那条）。
        # `_reconcile_age_s()` 用**本地 naive** 时钟（容器里 TZ=UTC 所以与生产一致；
        # 开发机上本地是 +0800 ⇒ 测试必须用同一个钟写 ts，否则差 8 小时）。
        t = _dt.datetime.now() - _dt.timedelta(minutes=minutes_ago)
        (dd / "reconcile.json").write_text(json.dumps({
            "verdict": "OK", "zero_anomaly": True, "n_anomalies": 0,
            "ts": t.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
        (dd / "accepted_gaps.json").write_text(json.dumps({"n_items": 0, "items": []}),
                                               encoding="utf-8")
        return run(dd, interval="15m", bar_ms=M15, now_ms=T0)["C3"]

    ok("T8a 20 分钟前 ⇒ ok（旧实现 11 分钟上限会判红）", c3_case(20)["ok"] is True,
       c3_case(20)["detail"])
    ok("T8b 40 分钟前 ⇒ 红（真不更新照红）", c3_case(40)["ok"] is False, c3_case(40)["detail"])

    print("\n== T9 C7 只判当前策略：别的策略的坏轮次不算 ==")
    mixed = state_with_rounds([
        rnd(ts="2026-11-04T11:31:45", strategy="crypto_magic_r1_b", placed=0, rejected=1,
            rejected_codes={"NOTIONAL_EXCEEDED": 1}),          # 退休策略的坏轮次
        rnd(strategy="crypto_magic_r5"),                        # 当前策略：已到目标
    ])
    c7e = run(mixed, interval="15m", bar_ms=M15, now_ms=T0 + 5 * 60_000,
              name="crypto_magic_r5")["C7"]
    ok("T9 当前策略干净 ⇒ C7 ok", c7e["ok"] is True, c7e["detail"])
    ok("T9 明细写「其它策略跳过」", "其它策略跳过" in c7e["detail"], c7e["detail"][:200])

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
