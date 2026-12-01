# -*- coding: utf-8 -*-
r"""test_selfcheck_signals.py —— selfcheck 的**业务判据**回归（DEF-20261028-08 / -09 / -16⑦）。

跑法：`%PY% apps\live_crypto\tests\test_selfcheck_signals.py`

## 钉的四件事

| # | 判据 | 变红方式（把哪行改回去） |
|:--|:--|:--|
| ① | C7「有信号未落单」按 **`gross>0`** 判（不是 `targets` 计数） | `_nonzero_targets()` 改回 `int(r['targets'])>0` ⇒ T2/T3 红 |
| ② | C7 真有非零目标 + `placed=0` ⇒ **仍红** | 删掉 `bad.append(r)` 分支 ⇒ T2 红 |
| ③ | C10「对账非空转」：`checked.orders/trades` 全 0 ⇒ **红** | `_check_reconcile_not_vacuous` 返回 True ⇒ V1/V2 红 |
| ④ | C11「业务非空转」：**连续空决策点** 黄 ≥35 / 红 ≥73（**1 点 = 活跃策略的信号栅格**：`grid_hours=4` ⇒ 4h/点；执行 bar 只是盯市栅格）+ 独立硬判据「连续 3 轮 planned>0 但 placed==0」；观测窗只有 500 轮 ≈31 点 ⇒ 长空窗靠「水位 `magic_last_action.json` / 台账 `orders.max(intent_ts)`」补齐 | 点宽改回执行 bar ⇒ **A1/A2/A3 红**；把栅格一律当 4h ⇒ **B1/B2 红**；红线放大到 75 点 ⇒ A2 红；删掉硬判据 ⇒ I10 绿 ⇒ 红；恢复按 strategy 名过滤 ⇒ **A5 红**；把跨窗口水位/台账兜底关掉（只信窗口）⇒ **N1/N2/N3 红**（2026-11-12） |
| ⑤ | C1 心跳的 `last_age` 用**本地**时间（UTC 基准会让它恒负 ⇒ 永久绿） | 把 `datetime.now()` 改回 `datetime.now(timezone.utc)` ⇒ H2 红 |

## 为什么必须"空仓期绿、真故障红"两条同时钉

C7 曾经**常亮红**（`targets` 恒 40 = 40 只标的都写显式 0.0）⇒ 真出事时红绿分不开，
判据等价于被关掉。只钉"该红时红"会漏掉这一类；只钉"该绿时绿"会放过静默失败。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import selfcheck as S        # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def eq(name: str, got: object, want: object) -> None:
    ok(name, got == want, f"got={got!r} want={want!r}")


def _rounds(recs: list[dict]) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "magic_last_bar").write_text("1792921500000", encoding="utf-8")
    (d / "magic_rounds.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
    return d


def _r(*, ts: str = "2026-11-01T00:00:00", targets: int = 40, gross: float | None = 0.0,
       planned: int = 0, placed: int = 0, exec_on: bool = True,
       dry: bool = False, **kw) -> dict:
    rec = {"ts": ts, "targets": targets, "planned": planned, "placed": placed,
           "rejected": 0, "failed": 0, "exec_on": exec_on, "dry": dry}
    if gross is not None:
        rec["gross"] = gross
    rec.update(kw)
    return rec


# ---------------------------------------------------------------- ① C7 口径

def t_c7() -> None:
    print("\n== C7 信号未落单：按 gross>0 判（DEF-20261028-08）==")

    # T1 空仓期（40 只全 0.0 目标 ⇒ gross=0）⇒ **绿**（这是原 bug 的核心场景）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=0.0, planned=0, placed=0)]))
    ok("T1 全 0 目标（空仓期）⇒ 绿", good, det)
    ok("T1 叙述标出『明确空仓』", "明确空仓" in det, det)

    # T2 真有非零目标 + placed=0 ⇒ **必须红**（判据只能变准、不能变松）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=1.25, planned=4, placed=0,
           rejected=4, rejected_codes={"DAILY_LOSS_HALT": 4})]))
    ok("T2 非零目标 + planned>0 + placed=0 ⇒ 红", not good, det)
    ok("T2 叙述区分『被拒』与『没信号』（带 code）", "DAILY_LOSS_HALT×4" in det, det)

    # T3 非零目标 + placed>0 ⇒ 绿
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-10-28T09:42:07", targets=40, gross=1.25, planned=4, placed=4)]))
    ok("T3 非零目标 + 已落单 ⇒ 绿", good, det)

    # T4 非零目标但本轮无事可做（planned=0，持仓在死区内）⇒ 绿（不许把稳态判红）
    good, det = S._check_signal_no_fill(_rounds([
        _r(gross=1.25, planned=0, placed=0)]))
    ok("T4 非零目标 + planned=0（死区内）⇒ 绿", good, det)

    # T5 中间的老轮（无 gross）⇒ 跳过，不判红（避免旧明细把窗口空红；最新轮有 gross）
    old = _r(ts="2026-10-28T09:00:00", gross=None, targets=40, placed=0)
    good, det = S._check_signal_no_fill(_rounds([old, _r(gross=0.0)]))
    ok("T5 中间老格式（无 gross，targets 恒 40）⇒ 不判红", good, det)
    ok("T5 叙述写明『旧格式跳过』", "旧格式跳过" in det, det)

    # T6 最新活跃轮缺 gross ⇒ 判红（防写出方回退 —— 否则判据会静默退化）
    good, det = S._check_signal_no_fill(_rounds([
        _r(ts="2026-11-01T00:00:00", gross=None, targets=40, planned=0, placed=0)]))
    ok("T6 最新活跃轮缺 gross ⇒ 红（防写出方回退）", not good, det)
    ok("T6 理由点名缺 gross", "缺 gross 字段" in det, det)

    # T7 `targets_nz` 兜底可用（gross 缺、非零目标只数在）
    good, det = S._check_signal_no_fill(_rounds([
        _r(gross=None, targets=40, planned=3, placed=0, targets_nz=5)]))
    ok("T7 仅有 targets_nz 时也能判出『有信号没落单』⇒ 红", not good, det)

    # T8 引擎没跑（无 magic_last_bar / rounds）⇒ 不适用 ⇒ 绿
    d = Path(tempfile.mkdtemp())
    good, det = S._check_signal_no_fill(d)
    ok("T8 未启用 magic 引擎 ⇒ 绿（判据不适用）", good, det)


# ---------------------------------------------------------------- ③ C10 对账空转

def _ledger_with_reconcile(rows: list[tuple[str, dict]]) -> Path:
    import duckdb                                        # noqa: PLC0415
    from live_crypto import ledger as L                  # noqa: PLC0415

    d = Path(tempfile.mkdtemp())
    led = L.Ledger(d / "ledger.duckdb")
    led.stats()                                          # 建表
    con = duckdb.connect(str(d / "ledger.duckdb"))
    try:
        for ts, detail in rows:
            con.execute("INSERT INTO reconcile VALUES (?,?,?,?,?)",
                        [ts, True, "ZERO_ANOMALY", 0, json.dumps(detail, ensure_ascii=False)])
    finally:
        con.close()
    return d / "ledger.duckdb"


def t_c10() -> None:
    print("\n== C10 对账非空转（DEF-20261031-06 ④）==")
    import duckdb                                        # noqa: PLC0415

    # V1 最近 N 条 checked.orders/trades 全 0 ⇒ 红（旧实现的真实形态）
    db = _ledger_with_reconcile([
        (f"2026-11-01T0{i}:00:00", {"checked": {"orders": 0, "trades": 0, "positions": 2},
                                    "vacuous": True}) for i in range(5)])
    con = duckdb.connect(str(db), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V1 全空转 ⇒ 红", not good, det)
    ok("V1 叙述点名 DEF 与 checked 字段", "空转" in det and "DEF-20261031-06" in det, det)

    # V2 只要有一条真的比过 ⇒ 绿（判据不许"永远红"）
    db2 = _ledger_with_reconcile([
        ("2026-11-01T01:00:00", {"checked": {"orders": 0, "trades": 0}}),
        ("2026-11-01T02:00:00", {"checked": {"orders": 6, "trades": 4}}),
    ])
    con = duckdb.connect(str(db2), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V2 混有真核对 ⇒ 绿", good, det)

    # V3 一条裁决都没有 ⇒ 红（无法判定 ≠ 通过）
    db3 = _ledger_with_reconcile([])
    con = duckdb.connect(str(db3), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V3 无裁决 ⇒ 红（不许静默放过）", not good, det)

    # V4 detail 读不懂 ⇒ 红（旧格式/坏数据不许当"比过了"）
    db4 = _ledger_with_reconcile([("2026-11-01T01:00:00", {})])
    con = duckdb.connect(str(db4), read_only=True)
    try:
        good, det = S._check_reconcile_not_vacuous(con)
    finally:
        con.close()
    ok("V4 detail 无 checked 字段 ⇒ 红", not good, det)


# ---------------------------------------------------------------- ④ C11 业务空转

def _iso(ms: int) -> str:
    from datetime import timezone as _tz                     # noqa: PLC0415
    return datetime.fromtimestamp(ms / 1000, tz=_tz.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _spec(*, grid_hours=None, bar_ms: int = 900_000, interval: str = "15m",
          name: str = "t") -> dict:
    """造一个"活跃策略 spec"：`params.grid_hours` = **信号栅格**（点宽）；`bar_ms` = 执行 bar。"""
    return {"name": name, "interval": interval, "bar_ms": bar_ms,
            "params": {} if grid_hours is None else {"grid_hours": grid_hours}}


def t_c11() -> None:
    """C11「业务非空转」= **连续空决策点**，**1 点 = 活跃策略的信号栅格**（不是执行 bar）。

    老板 2026-11-10 签字阈值 黄 35 / 红 73；点宽口径 2026-11-10 更正为「信号栅格」
    （证据：`crypto_magic_r5e.py` §⑤ "信号栅格 = 4h，`bars=crypto:15m` 只是执行/盯市栅格"；
    11-08 空窗基线 "15 个空决策点 ↔ ≈61.7h" ⇒ 1 点 ≈ 4h）。

    变红方式（把哪行/哪个口径改回去）：
      · 点宽从"信号栅格"改回"执行 bar" ⇒ **A1 红、A2 红、A3 红**（Lead 要求的 C）；
      · 把 `grid_hours` 一律当 4h（不读 param）⇒ **B1/B2 红**（15m 栅格策略被误当 4h）；
      · 红线放大到 75 点 ⇒ A2 红；黄线放大到 37 点 ⇒ I5 红；
      · 删掉「连续 N 轮 planned>0 但 placed==0」硬判据 ⇒ I10 变绿 ⇒ 红；
      · 把 `_at_target_only` 的排除去掉 ⇒ I12 红（健康稳态被误判）；
      · 恢复"按 strategy 名过滤" ⇒ **A5 红**（改名/换版会把空窗时钟清零）。
      · 关掉跨窗口兜底（`_idle_ext_last_ms` 返回 None = 只信 500 轮窗口）⇒ **N1/N2/N3 红**
        —— 窗口只有 ≈31 点 < 红线 73，长空窗必须靠水位 / 台账补齐（2026-11-12，REQ-20261112-04）。
    """
    print("\n== C11 业务非空转（点宽 = 信号栅格，2026-11-10 口径更正）==")
    now = int(time.time() * 1000)
    m15, m4h = 900_000, 14_400_000

    def series(span_ms: int, *, step_ms: int = m15, **kw) -> list[dict]:
        """从 now 往回铺 `span_ms` 的轮明细（每 `step_ms` 一轮）。"""
        n = int(span_ms // step_ms)
        return [_r(ts=_iso(now - i * step_ms), **kw) for i in range(n + 1)]

    def verdict(span_ms: int, *, spec: dict | None = None, step_ms: int = m15,
                **kw) -> dict:
        return S._idle_check(_rounds(series(span_ms, step_ms=step_ms, **kw)),  # noqa: SLF001
                             now_ms=now, spec=spec or _spec())

    # ── A 组：4h 信号栅格 + 15m 执行 bar（= 线上 crypto_magic_r5e 的形状）──
    sp4 = _spec(grid_hours=4, bar_ms=m15, interval="15m")

    # A1 空 24 点（96h）⇒ **绿**（按执行 bar 折算会是 384 点 ⇒ 误判红）
    v = verdict(96 * 3_600_000, spec=sp4, gross=0.0)
    ok("A1 4h 栅格空 24 点（96h）⇒ 绿", v["ok"] and v["level"] == "ok", v)
    ok("A1 点数 = 24", int(v["points"]) == 24, v["points"])

    # A2 空 74 点（296h）⇒ **红**（超基线最长 72 点）
    v = verdict(296 * 3_600_000, spec=sp4, gross=0.0)
    ok("A2 4h 栅格空 74 点（296h）⇒ 红", not v["ok"], v["detail"])

    # A3 叙述必须**自证点宽来源**（读的人要能看出不是按 15m 算的）
    v = verdict(96 * 3_600_000, spec=sp4, gross=0.0)
    ok("A3 叙述写明点宽 240 分钟/点", "240 分钟/点" in v["detail"], v["detail"])
    ok("A3 叙述写明来源 grid_hours=4", "grid_hours=4" in v["detail"], v["detail"])
    ok("A3 叙述同时标明执行 bar 15m", "执行 bar 15m" in v["detail"], v["detail"])

    # A4 边界：正好 73 点（292h）⇒ 红；72 点（288h）⇒ 黄
    v = verdict(292 * 3_600_000, spec=sp4)
    ok("A4 4h 栅格 73 点（红线端点）⇒ 红", not v["ok"], v["detail"])
    v = verdict(288 * 3_600_000, spec=sp4)
    ok("A4 4h 栅格 72 点 ⇒ 黄（ok + level=warn）",
       v["ok"] and v["level"] == "warn", v)

    # A5 **不按 strategy 名过滤**：最后一次业务动作是上一版策略名（r5）也照算
    #    （线上正是这种形状：r5e 自 11-09 起 0 动作，但全库最后一次动作是 11-06 的 r5 平仓单）
    recs = series(296 * 3_600_000, gross=0.0)
    recs[-1] = dict(recs[-1], strategy="crypto_magic_r5", planned=1, placed=1, gross=0.0)
    for r in recs[:-1]:
        r["strategy"] = "crypto_magic_r5e"
    v = S._idle_check(_rounds(recs), now_ms=now, spec=sp4)           # noqa: SLF001
    ok("A5 上一版策略名的业务动作照样重置时钟（空窗 74 点 ⇒ 红，不被改名清零）",
       not v["ok"], v["detail"])

    # ── B 组：15m 栅格策略**仍按 15m/点**（别把 A 的改法套成"所有策略都用 4h"）──
    sp15 = _spec(grid_hours=0.25, bar_ms=m15, interval="15m")
    v = verdict(8 * 3_600_000, spec=sp15, gross=0.0)
    ok("B1 15m 栅格空 8h = 32 点 ⇒ 绿（未到黄线 35）", v["ok"] and v["level"] == "ok", v)
    ok("B1 点数 = 32", int(v["points"]) == 32, v["points"])
    v = verdict(96 * 3_600_000, spec=sp15, gross=0.0)
    ok("B2 15m 栅格空 96h = 384 点 ⇒ 红（没被当成 4h）", not v["ok"], v["detail"])

    # B3 没有 grid_hours 的策略 ⇒ **回落**执行 bar 宽度，并在叙述里写明回落
    sp_none = _spec(grid_hours=None, bar_ms=m15, interval="15m")
    v = verdict(96 * 3_600_000, spec=sp_none, gross=0.0)
    ok("B3 无 grid_hours ⇒ 按执行 bar 折算（96h = 384 点 ⇒ 红）", not v["ok"], v["detail"])
    ok("B3 叙述写明『回落执行 bar 宽度』", "回落执行 bar 宽度" in v["detail"], v["detail"])

    # ── I 组：回落路径上的边界与行为（与上一版数值逐位一致，防止口径改造顺手改坏别的）──
    # I1 24h 全空（15m/点 = 96 点）⇒ 红
    v = verdict(24 * 3_600_000, spec=sp_none, gross=0.0)
    ok("I1 24h 全空（96 点）⇒ 红", not v["ok"], v["detail"])
    ok("I1 叙述给出点数与黄/红阈值", "96" in v["detail"] and "73" in v["detail"], v["detail"])
    ok("I1 叙述指出要查 EXEC / 目标解析 / 调度器",
       "ADATA_CRYPTO_EXEC" in v["detail"], v["detail"])

    # I2 正好 73 点 ⇒ 红；I3 72 点 ⇒ 黄；I4 34 点 ⇒ 绿；I5 35 点 ⇒ 黄（全部走回落 15m/点）
    ok("I2 73 点（红线端点）⇒ 红", not verdict(73 * m15, spec=sp_none)["ok"])
    v = verdict(72 * m15, spec=sp_none)
    ok("I3 72 点 ⇒ 黄", v["ok"] and v["level"] == "warn", v)
    v = verdict(34 * m15, spec=sp_none)
    ok("I4 34 点 ⇒ 绿", v["ok"] and v["level"] == "ok", v)
    v = verdict(35 * m15, spec=sp_none)
    ok("I5 35 点（黄线端点）⇒ 黄", v["ok"] and v["level"] == "warn", v)

    # I6 执行 bar 本身是 4h、且没有 grid_hours ⇒ 按 4h/点算（回落 + 24h = 6 点 ⇒ 绿）
    v = verdict(24 * 3_600_000, spec=_spec(grid_hours=None, bar_ms=m4h, interval="4h"))
    ok("I6 无 grid_hours 且执行 bar=4h ⇒ 24h = 6 点 ⇒ 绿",
       v["ok"] and v["level"] == "ok", v)

    # I7 窗口内有业务动作（3 轮前下过单）⇒ 绿；I8 目标变过也算动作
    recs = series(96 * m15, gross=0.0)
    recs[3] = _r(ts=recs[3]["ts"], gross=1.5, planned=3, placed=3)
    v = S._idle_check(_rounds(recs), now_ms=now, spec=sp_none)       # noqa: SLF001
    ok("I7 窗口内有落单 ⇒ 绿（空窗只有 3 点）", v["ok"] and v["level"] == "ok", v)
    recs = series(96 * m15, gross=0.0)
    recs[3] = _r(ts=recs[3]["ts"], gross=2.5, planned=0, placed=0)
    v = S._idle_check(_rounds(recs), now_ms=now, spec=sp_none)       # noqa: SLF001
    ok("I8 目标变化过 ⇒ 算业务动作（空窗 3 点 ⇒ 绿）",
       v["ok"] and v["level"] == "ok", v)

    # I9 EXEC=off / dry 的轮次不算业务机会（既不算动作，也不算空转）
    recs = [_r(ts=_iso(now - i * m15), gross=0.0, exec_on=False, dry=True) for i in range(30)]
    v = S._idle_check(_rounds(recs), now_ms=now, spec=sp_none)       # noqa: SLF001
    ok("I9 EXEC=off 的轮次不进空转窗口", v["ok"], v["detail"])
    ok("I9 叙述写明『观察窗不足』", "观察窗不足" in v["detail"], v["detail"])

    # ── 独立硬判据：连续 N 轮「planned>0 但 placed==0」（**按轮**算，与栅格无关）──
    def nofill(n: int, codes: dict, *, fail: int = 0) -> list[dict]:
        return [_r(ts=_iso(now - i * m15), gross=0.4, planned=2, placed=0,
                   rejected=sum(codes.values()), rejected_codes=dict(codes),
                   failed=fail) for i in range(n)]

    # I10 连续 3 轮「想下单却 0 落单」（被风控拒）⇒ 红，且报 code
    #     ⚠️ 这 3 轮都 `planned>0` ⇒ 空窗点数是 0（算"业务动作"）⇒ 只有硬判据能抓住
    v = S._idle_check(_rounds(nofill(3, {"DAILY_LOSS_HALT": 2})), now_ms=now,
                      spec=sp4)                                   # noqa: SLF001
    ok("I10 连续 3 轮 planned>0 但 placed==0 ⇒ 红", not v["ok"], v["detail"])
    ok("I10 报出 rejected_codes", "DAILY_LOSS_HALT" in v["detail"], v["detail"])

    # I11 只连续 2 轮 ⇒ 不判红（阈值 3；单轮抖动/一次重试不该判死）
    v = S._idle_check(_rounds(nofill(2, {"GROSS_EXCEEDED": 1})), now_ms=now,
                      spec=sp4)                                   # noqa: SLF001
    ok("I11 连续 2 轮 ⇒ 不因硬判据红", v["ok"], v["detail"])

    # I12 「已到目标」的合法拒单（差额 < 最小名义）⇒ 不算漏单（健康稳态不许常红）
    v = S._idle_check(_rounds(nofill(6, {"BELOW_MIN_NOTIONAL": 1})), now_ms=now,
                      spec=sp4)                                   # noqa: SLF001
    ok("I12 连续 6 轮 BELOW_MIN_NOTIONAL（已到目标）⇒ 绿", v["ok"], v["detail"])

    # I13 failed>0 的轮次不算「已到目标」（有报错 ⇒ 不是"无需再动"）
    v = S._idle_check(_rounds(nofill(3, {"BELOW_MIN_NOTIONAL": 1}, fail=1)), now_ms=now,
                      spec=sp4)                                   # noqa: SLF001
    ok("I13 拒单码是 at-target 但带 failed ⇒ 仍判红", not v["ok"], v["detail"])

    # I14 明细读不懂 ⇒ 红（判据缺失 ≠ 通过）
    d = Path(tempfile.mkdtemp())
    (d / "magic_rounds.jsonl").write_text("{不是 JSON\n", encoding="utf-8")
    v = S._idle_check(d, now_ms=now, spec=sp4)                        # noqa: SLF001
    ok("I14 明细读不懂 ⇒ 红（不许静默放过）", not v["ok"], v["detail"])

    # I15 `check()` 里 C11 带 `level` 字段（黄不改 rc，但必须看得见）
    import live_crypto.intraday as IN                            # noqa: PLC0415

    d = _rounds(series(35 * m15, gross=0.0))
    old_spec = IN.load_spec
    try:
        IN.load_spec = lambda *a, **k: _spec(grid_hours=None, bar_ms=m15)
        c11 = {c["id"]: c for c in S.check(d, now_ms=now)["checks"]}["C11"]
    finally:
        IN.load_spec = old_spec
    ok("I15 check() 的 C11 带 level=warn（黄）", c11.get("level") == "warn", c11)
    ok("I15 黄档 ok=True（不改 rc）", c11["ok"] is True, c11)

    # ── N 组：观测窗盲区（2026-11-12，REQ-20261112-04）────────────────────────────
    # 当时线上留存只有 `magic.ROUND_LOG_MAX`=500 轮 × 15m = 125h ≈ **31 个 4h 点** < 红线 73
    # ⇒ 只信窗口时"长空窗"永远报 31 点、红档**结构性不可达**（2026-11-12 实测：真实空窗
    # 36 点，旧实现报 31 点 + "判据未触发"）。修法 = 窗口内无动作时，起点改取
    # 「水位 `magic_last_action.json` / 台账 `orders.max(intent_ts)`」里更晚的那个
    # （两者都是"最后一次业务动作"的直接证据）。
    # ⚠️ 2026-11-13 起上限已提到 2000 轮（≈125 个 4h 点 ≥ 73），但本组用例**继续钉住 31 点
    #    的旧形状**：水位/台账兜底是"上限再变、窗口被截断、文件被清"时仍成立的那一半证据。
    import duckdb                                                # noqa: PLC0415

    from live_crypto import idle as IDLE                         # noqa: PLC0415

    def window31() -> Path:
        """复刻线上留存形状：497 轮 × 15m ≈ 31 点，**全无业务动作**。"""
        return _rounds(series(31 * 4 * 3_600_000, gross=0.0))

    def ledger(d: Path, intent_ts: str) -> None:
        con = duckdb.connect(str(d / "ledger.duckdb"))
        con.execute("CREATE TABLE orders (client_order_id VARCHAR, symbol VARCHAR, side VARCHAR,"
                    " qty DOUBLE, status VARCHAR, intent_ts VARCHAR, result_ts VARCHAR)")
        # 🔴 cid 用**本系统真实形态**（`executor.build_client_order_id` 的产物）：
        #    DEF-20261113-12 起 C11 台账兜底只认本系统前缀，`t-1` 这种假 cid 会被
        #    正确当成"外部单"忽略 —— 那是判据的新语义，不是本用例要测的东西。
        con.execute("INSERT INTO orders VALUES ('20261106-BTCUSDT-001500-1','BTCUSDT','SELL',0.1,'FILLED',?,?)",
                    [intent_ts, intent_ts])
        con.close()

    # N1 水位 35 点（黄线端点）⇒ **黄**。回退兜底 ⇒ 只报 31 点、level=ok ⇒ 本条红。
    d = window31()
    IDLE.write_last_action(d, S._iso(now - 35 * 4 * 3_600_000), why="placed", src="magic")
    v = S._idle_check(d, now_ms=now, spec=sp4)                    # noqa: SLF001
    ok("N1 窗口内无动作、水位 35 点 ⇒ 黄", v["level"] == "warn", v)
    ok("N1 点数 = 35（不再被窗口夹成 31）", int(v["points"]) == 35, v["points"])
    ok("N1 叙述标明起点来自水位", "magic_last_action.json" in v["detail"], v["detail"])
    ok("N1 叙述明说窗口只覆盖 31 点 < 红线", "窗口只覆盖 31 点 < 红线 73" in v["detail"],
       v["detail"])

    # N2 水位 73 点（红线端点）⇒ **红** —— 修复前这一档**不可能**出现
    d = window31()
    IDLE.write_last_action(d, S._iso(now - 73 * 4 * 3_600_000), why="placed", src="magic")
    v = S._idle_check(d, now_ms=now, spec=sp4)                    # noqa: SLF001
    ok("N2 窗口内无动作、水位 73 点 ⇒ 红", not v["ok"] and v["level"] == "fail", v)

    # N3 水位上线**之前**的历史空窗：没有水位文件，只有台账 ⇒ 也要红（bootstrap 路径）
    d = window31()
    ledger(d, S._iso(now - 73 * 4 * 3_600_000))
    v = S._idle_check(d, now_ms=now, spec=sp4)                    # noqa: SLF001
    ok("N3 无水位、台账末次下单 73 点 ⇒ 红", not v["ok"], v["detail"])
    ok("N3 叙述标明台账是下界口径", "下界" in v["detail"], v["detail"])

    # N4 保守性：窗口内**有**动作 ⇒ 不被"更早"的水位拉长空窗（只取更晚者）
    #    ⚠️ `series()` 是**从 now 往回**铺：`recs[0]` = 最新一轮，`recs[-1]` = 最早一轮
    recs = series(31 * 4 * 3_600_000, gross=0.0)
    recs[0] = _r(ts=recs[0]["ts"], gross=0.5, planned=1, placed=1)
    d = _rounds(recs)
    IDLE.write_last_action(d, S._iso(now - 100 * 4 * 3_600_000), why="placed", src="magic")
    v = S._idle_check(d, now_ms=now, spec=sp4)                    # noqa: SLF001
    ok("N4 窗口末轮有动作 + 更早的水位 ⇒ 空窗仍 ≈0（不被拉长）",
       v["ok"] and int(v["points"]) == 0, v)

    # N5 水位**单调**（改名 / 清窗口 / 旧轮次回放都不许把空窗时钟往回拨）
    d = Path(tempfile.mkdtemp())
    ok("N5 水位首次写入成功",
       IDLE.write_last_action(d, "2026-11-12T00:00:00", why="placed", src="magic"))
    ok("N5 更旧的时间戳被拒（不覆盖）",
       IDLE.write_last_action(d, "2026-11-11T00:00:00", why="placed", src="magic") is False)
    eq("N5 读回仍是最新那条", (IDLE.read_last_action(d) or {}).get("ts"),
       "2026-11-12T00:00:00")

    # N6 两来源都在 ⇒ 取**更晚**的那个（空窗更短 = 更保守）
    d = window31()
    IDLE.write_last_action(d, S._iso(now - 40 * 4 * 3_600_000), why="placed", src="magic")
    ledger(d, S._iso(now - 50 * 4 * 3_600_000))
    ext = S._idle_ext_last_ms(d)                                  # noqa: SLF001
    ok("N6 水位(40 点)比台账(50 点)晚 ⇒ 取水位", "magic_last_action.json" in ext["src"], ext)

    # N7 三来源都没有 ⇒ 仍按窗口下界（31 点、ok），且叙述必须说"判据未触发"
    v = S._idle_check(window31(), now_ms=now, spec=sp4)           # noqa: SLF001
    ok("N7 无水位无台账 ⇒ 退回窗口下界 31 点、ok", v["ok"] and int(v["points"]) == 31, v)
    ok("N7 叙述明说『判据未触发』", "判据未触发" in v["detail"], v["detail"])


# ---------------------------------------------------------------- ⑥ C4 magic 目标↔持仓

def t_c4_magic() -> None:
    """C4 半 ②：magic「策略说了什么 vs 台账里还有什么」（DEF-20261031-09 ①）。

    变红方式（把哪行改回去）：
      · 把 C4 恢复成只读 `intraday_positions`（删掉 `_check_magic_positions` 那半）⇒ M1/M2 变绿 ⇒ 红；
      · 把"明细无 `targets_full`"当绿（判据缺失当通过）⇒ M4 红；
      · 把"策略没表态"并进 ①（`no_target` 里也算上 `absent`）⇒ M5 红。
    """
    print("\n== C4 magic 目标↔持仓（DEF-20261031-09 ①）==")
    import os                                              # noqa: PLC0415
    import duckdb                                          # noqa: PLC0415
    from live_crypto import ledger as L                    # noqa: PLC0415

    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    local_now = datetime.now()          # 台账 `ts` 是 ledger._now() = 本地 naive

    def _mk(rounds: list[dict], pos: list[tuple[str, float]], *,
            age_min: int = 1) -> Path:
        d = Path(tempfile.mkdtemp())
        L.Ledger(d / "ledger.duckdb").stats()          # 建表
        con = duckdb.connect(str(d / "ledger.duckdb"))
        try:
            for i in (120, 60):                        # C1 心跳要两条新鲜 equity
                con.execute("INSERT INTO equity VALUES (?,?,?,?,?,?)",
                            [(local_now - timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S"),
                             1000.0, 1000.0, 900.0, 0.0, 0.0])
            for sym, amt in pos:
                # ⚠️ **必须写列名**：`positions` 2026-11-05 加了 `margin_basis`/`margin_entry`
                #    两列（DEF-20261103-23）⇒ 位置式 INSERT 立刻报
                #    "table positions has 10 columns but 8 values were supplied"（本行实测踩到）。
                con.execute("INSERT INTO positions (ts, symbol, amt, entry_price, mark_price, "
                            "unrealized, leverage, margin) VALUES (?,?,?,?,?,?,?,?)",
                            [(local_now - timedelta(minutes=age_min)).strftime(
                                "%Y-%m-%dT%H:%M:%S"), sym, amt, 1.0, 1.0, 0.0, 3.0, 10.0])
        finally:
            con.close()
        (d / "magic_last_bar").write_text(str(int(time.time() * 1000)), encoding="utf-8")
        (d / "magic_rounds.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rounds) + "\n",
            encoding="utf-8")
        return d

    def _rec(tf: dict, *, absent=(), minutes_ago: int = 5) -> dict:
        return {"ts": (now_utc - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S"),
                "bar": (now_utc - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S"),
                "targets": len(tf), "gross": 0.4, "planned": 0, "placed": 0,
                "rejected": 0, "failed": 0, "exec_on": True, "dry": False,
                "targets_full": {k: float(v) for k, v in tf.items()},
                "targets_zero": 0, "targets_absent_symbols": list(absent)}

    def _c4(d: Path) -> dict:
        return {c["id"]: c for c in S.check(d)["checks"]}["C4"]

    # M1 目标=0 却仍有仓 ⇒ C4 **红**（旧实现：只读 intraday_positions ⇒ 恒绿）
    c4 = _c4(_mk([_rec({"AAAUSDT": 0.2})], [("BTCUSDT", 0.05)]))
    ok("M1 magic 有持仓而目标里没有它 ⇒ C4 红", not c4["ok"], c4["detail"])
    ok("M1 叙述点名标的 + 『该平没平』", "BTCUSDT" in c4["detail"] and "该平没平" in c4["detail"],
       c4["detail"])

    # M2 超腿寿命（目标正常，但连续 400 轮都在 ⇒ 持仓 ≥26h）⇒ 红
    long_rounds = [_rec({"AAAUSDT": 0.2}, minutes_ago=5 + 4 * i) for i in range(400, 0, -1)]
    c4b = _c4(_mk(long_rounds, [("AAAUSDT", 0.1)]))
    ok("M2 超腿寿命仍持 ⇒ C4 红", not c4b["ok"], c4b["detail"])
    ok("M2 叙述含『超寿命』", "超寿命" in c4b["detail"], c4b["detail"])

    # M3 正常（持仓在目标内、刚入场）⇒ 绿（防判据永远红）
    c4c = _c4(_mk([_rec({"AAAUSDT": 0.2}, minutes_ago=10), _rec({"AAAUSDT": 0.2})],
                  [("AAAUSDT", 0.1)]))
    ok("M3 持仓在目标内、未超寿命 ⇒ C4 绿", c4c["ok"], c4c["detail"])
    ok("M3 叙述含『均在目标内』", "均在目标内" in c4c["detail"], c4c["detail"])

    # M4 明细没有 targets_full（现场旧形状）⇒ 红（判据缺失 ≠ 通过）
    old = {"ts": now_utc.strftime("%Y-%m-%dT%H:%M:%S"), "targets": 40, "gross": 0.9,
           "planned": 0, "placed": 0, "exec_on": True, "dry": False}
    c4d = _c4(_mk([old], [("BTCUSDT", 0.05)]))
    ok("M4 明细无 targets_full ⇒ C4 红", not c4d["ok"], c4d["detail"])
    ok("M4 叙述含『无法判定』", "无法判定" in c4d["detail"], c4d["detail"])

    # M5 「策略没表态」不算 ①：仍在目标外但属 absent ⇒ 不因这条判红（WARN 叙述）
    c4e = _c4(_mk([_rec({"AAAUSDT": 0.2}, absent=["CCCUSDT"])], [("CCCUSDT", 0.05)]))
    ok("M5 未表态持仓不判红（不算『该平没平』）", c4e["ok"], c4e["detail"])
    ok("M5 叙述含『未表态』", "未表态" in c4e["detail"], c4e["detail"])

    # M6 空仓期（目标全 0 + 无持仓快照）⇒ 绿，且叙述写明"策略明确空仓"
    c4f = _c4(_mk([_rec({})], []))
    ok("M6 空仓期 ⇒ C4 绿", c4f["ok"], c4f["detail"])
    ok("M6 叙述含『策略明确空仓』", "策略明确空仓" in c4f["detail"], c4f["detail"])

    # M7 台账快照陈旧（40 分钟前，超出 30 分钟窗口）⇒ 视为无仓，不把已平标的当持仓
    c4g = _c4(_mk([_rec({"AAAUSDT": 0.2})], [("BTCUSDT", 0.05)], age_min=40))
    ok("M7 陈旧快照（40 分钟前）不算持仓 ⇒ C4 绿（旧坑：取全表 max(ts) 会误报）",
       c4g["ok"], c4g["detail"])

    _ = os  # 与其它用例保持同一 import 风格




def t_c1_clock() -> None:
    print("\n== C1 心跳时区（DEF-20261031-16 ⑦ / C-07）==")
    import os                                          # noqa: PLC0415

    old = os.environ.get("ADATA_CRYPTO_EXEC")
    os.environ["ADATA_CRYPTO_EXEC"] = "on"
    try:
        import duckdb                                    # noqa: PLC0415
        from live_crypto import ledger as L              # noqa: PLC0415

        def _mk(ts_list: list[str]) -> Path:
            d = Path(tempfile.mkdtemp())
            led = L.Ledger(d / "ledger.duckdb")
            led.stats()
            con = duckdb.connect(str(d / "ledger.duckdb"))
            try:
                for ts in ts_list:
                    con.execute("INSERT INTO equity VALUES (?,?,?,?,?,?)",
                                [ts, 1000.0, 1000.0, 900.0, 0.0, 0.0])
            finally:
                con.close()
            (d / "magic_last_bar").write_text(str(int(time.time() * 1000)), encoding="utf-8")
            (d / "reconcile.json").write_text(json.dumps(
                {"zero_anomaly": True, "verdict": "ZERO_ANOMALY", "n_anomalies": 0,
                 "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
            return d

        # H1 心跳新鲜（本地时间写、本地时间读）⇒ C1 绿
        now_local = datetime.now()
        sd = _mk([(now_local - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S"),
                  (now_local - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%S")])
        c1 = {c["id"]: c for c in S.check(sd)["checks"]}["C1"]
        ok("H1 心跳新鲜 ⇒ C1 绿", c1["ok"], c1["detail"])
        ok("H1 叙述里 last_age 是正数（本地口径）",
           "距今 -" not in c1["detail"] and "距今 -0" not in c1["detail"], c1["detail"])

        # H2 心跳停了 2 小时 ⇒ C1 **红**（旧实现：UTC 基准让它恒负 ⇒ 永久绿）
        sd2 = _mk([(now_local - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S"),
                   (now_local - timedelta(hours=2, seconds=-60)).strftime("%Y-%m-%dT%H:%M:%S")])
        c1b = {c["id"]: c for c in S.check(sd2)["checks"]}["C1"]
        ok("H2 心跳停 2 小时 ⇒ C1 红（修前的假绿面）", not c1b["ok"], c1b["detail"])

        # H3 时间戳在未来（时区/时钟不一致）⇒ 判红，不许因"负老化"算通过
        fut = (now_local + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S")
        sd3 = _mk([fut, fut])
        c1c = {c["id"]: c for c in S.check(sd3)["checks"]}["C1"]
        ok("H3 时间戳在未来 ⇒ C1 红（时钟/时区不一致）", not c1c["ok"], c1c["detail"])
        ok("H3 叙述写明『时间戳在未来』", "时间戳在未来" in c1c["detail"], c1c["detail"])
    finally:
        if old is None:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        else:
            os.environ["ADATA_CRYPTO_EXEC"] = old


def main() -> int:
    print("== selfcheck 业务判据（C7 / C10 / C11 / C1 时区 / C4 magic）==")
    t_c7()
    t_c10()
    t_c11()
    t_c1_clock()
    t_c4_magic()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
