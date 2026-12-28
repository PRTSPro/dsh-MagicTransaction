# -*- coding: utf-8 -*-
r"""preflight.py —— 「**现在能不能让 magic 引擎正确稳定地跑**」的**单一答案**。

跑法：
    %PY% -m live_crypto.preflight                 # 人读
    %PY% -m live_crypto.preflight --json          # 机器读（envelope schema=1）
    %PY% -m live_crypto.preflight --strict        # unknown 也当 blocked（发布前/切 live 前用）

## 为什么要这个模块（2026-10-28）

此前回答这个问题要拼 **五族判据**：`health`（H1~H6，容器级）、`selfcheck`（C1~C9，进程级）、
`soak`（S1~S6，14 天晋级）、`加密质检`（C1~C14，数据面）、`window_parity`（信号口径）。
它们的**阈值互相矛盾**（心跳 3600s vs 90s；对账 ∞ vs 660s），而且都只回答自己那一小块。
⇒ 值班时"现在能不能跑"这个**唯一该被问的问题**没人回答。

本模块把它们收成一个 verdict：`tradable` / `blocked` / `unknown` + **blockers 点名**。

## 三态语义（不是两态，别把它拍扁）

| 状态 | 含义 | 退出码 |
|:--|:--|:--|
| `tradable` | 所有能判的项都过 | 0 |
| `blocked` | **有确定不过的项** | 1 |
| `unknown` | 关键项**判不了**（缺数据/缺状态/依赖不可用） | 2（`--strict` 时按 blocked） |

🔴 **`unknown` 不许当 `tradable`** —— 这正是本仓反复踩的"不适用=绿"（DEF-20261027-18 同族）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 300_000
#: 策略池 5m 齐整度下限（与 `加密质检` C11b 同口径：近 20 天、≥99%）
POOL_FULL_RATIO_MIN = 0.99
POOL_WINDOW_DAYS = 20
#: `magic_last_bar` 允许落后几根 5m bar。
#: ⚠️ **不是** `bars_cache.MAX_LAG_BARS`（那个是"缓存 vs 本轮拉取"的 10 分钟口径，另一件事）。
#: 这里判的是"引擎有没有在处理新的已收盘 bar"：bar 每 5 分钟收盘、引擎每 60s 跑一轮，
#: 正常时落后 **1~2 根**；一次容器重启（40s）就可能摸到 2 根 ⇒ 阈值定 2 会**误红**。
#: 定 3 根 = 容忍一次重启/一次网络抖动，但仍能在 15 分钟内抓住真停摆（`ROUND_GAP_MAX_S` 同档）。
MAX_BAR_LAG = 3
#: P4 对账新鲜度上限的**下限/回落值** = **18 分钟**（老板 2026-11-10 09:3x 签字：「改成 18 分钟」）。
#:
#: 口径：**= 策略 bar 周期 + 3 分钟容差**，与 C2（`selfcheck.STALE_TOLERANCE_MS`）同口径；
#: 实际判定走 `reconcile_stale_limit_s()`（按**活跃策略**折算，见该函数 docstring），
#: 本常量是它的**下限**（也是取不到策略时的回落值）⇒ 15m 策略两边同为 **1080s**。
#:
#: 🔴 为什么 11 分钟（原值）是假红：magic 是 **15 分钟一个 bar**，而 `reconcile.json`
#: 只在**完整轮**里写 ⇒ 对账/轮明细严格 15 分钟一条（2026-11-10 实测
#: `00:02:39 / 00:17:31 / 00:32:34 / 00:47:08 / 01:02:04 / 01:17:06`）。
#: ⇒ 11 分钟阈值在**健康状态**下每 15 分钟就有约 4 分钟为红（≈27%），
#: 判据失去故障分辨力（"习惯性红 = 判据失效"）。18 分钟 = 一根 bar + 3 分钟容差。
RECONCILE_STALE_S = 1080.0
#: P4 的容差（毫秒）：**与 C2 同一个 3 分钟**（`selfcheck.STALE_TOLERANCE_MS`）
RECONCILE_TOLERANCE_MS = 180_000
#: 轮次账本文件名（`magic.run_round` 每轮 append 一行）
MAGIC_ROUNDS_FILE = "magic_rounds.jsonl"
#: P8 两轮之间允许的最大间隔的**下限/回落值** = **1080s（18 分钟）**
#: （老板 2026-11-10 10:0x 签字：「P8 一并修」）。
#:
#: 口径与 P4/C2 **同一套**：**= 策略 bar + 3 分钟容差**（实际判定走 `round_gap_limit_s()`，
#: 按活跃策略折算；本常量是下限 + 取不到策略时的回落值）⇒ 15m 策略 = **1080s**。
#:
#: 🔴 为什么 900s（原值）是假红：magic 现在是**一根 bar 一轮**，实测近 500 轮间隔
#: **中位 897s / 最长 1011s**（45.3% 的间隔 > 900s）⇒ 每个周期末尾有 0~111 秒判红，
#: 那一刻 `preflight` 整体 BLOCKED（2026-11-10T02:47:36 实测命中一次，02:50:20 自动恢复）。
ROUND_GAP_MAX_S = 1080.0
#: P8 的容差（毫秒）：**与 P4/C2 同一个 3 分钟**（`selfcheck.STALE_TOLERANCE_MS`）
ROUND_GAP_TOLERANCE_MS = 180_000
#: 保证金模式快照的新鲜度上限（`state/margin_mode.json`，由 execute 每轮回读后落盘）。
#: 取 1 小时：magic 每 60s 一轮，一小时没更新 = 引擎已停，此时"逐仓"是历史事实，不能当现在的绿。
MARGIN_MODE_STALE_S = 3600.0


def _ok(name: str, detail: str, **kw) -> dict:
    return {"id": name, "state": "ok", "detail": detail, **kw}


def _bad(name: str, detail: str, **kw) -> dict:
    return {"id": name, "state": "blocked", "detail": detail, **kw}


def _unknown(name: str, detail: str, **kw) -> dict:
    return {"id": name, "state": "unknown", "detail": detail, **kw}


def _warn(name: str, detail: str, **kw) -> dict:
    """**提示**：不影响 verdict，但必须显示出来。

    用来表达"这条判据在本环境**不适用**"（例：容器里没有数据湖，而实盘走 REST 取行情）。
    ⚠️ 与 `unknown` 的区别：`unknown` 是"我该判但判不了"；`warn` 是"这条本来就不该拦"。
    """
    return {"id": name, "state": "warn", "detail": detail, **kw}


# ─────────────────────── 周期折算（P3/P4 共用，单一来源） ───────────────────────
def active_bar_ms() -> tuple[int, str]:
    """当前**活跃策略**的 bar 宽度（毫秒）+ 周期名；取不到 ⇒ `(BAR_MS, "5m")`。

    🔴 **必须与引擎同源解析**（`intraday.load_spec(None)`：指针 > env > 内置缺省）——
    否则 P3/P4 会按"另一支策略"的周期折算（2026-10-28 出现过 P6 报 env 那支、
    P7 判指针那支的自相矛盾）。`load_spec` **在调用时查模块属性**，
    所以测试里 `intraday.load_spec = …` 的桩对它生效（`test_preflight_p3_interval` 就这么打桩）。
    """
    try:
        from .intraday import load_spec                          # noqa: PLC0415

        spec = load_spec(None)
        return int(spec.get("bar_ms") or BAR_MS), str(spec.get("interval") or "5m")
    except Exception:                                            # noqa: BLE001
        return BAR_MS, "5m"


def reconcile_stale_limit_s() -> tuple[float, str]:
    """P4 的新鲜度上限（秒）+ 口径说明：**= 活跃策略 bar + 3 分钟容差**。

    * 15m 策略 ⇒ `900 + 180 = 1080s`（= 老板 2026-11-10 签字的值，与 C2 的 1080s 同口径）；
    * 更短的周期（5m）⇒ **取下限** `RECONCILE_STALE_S`（1080s）；
      （下限就是签字值本身：签的是"这条判据的阈值"，不是"给 5m 单独留 8 分钟"）
    * 更长的周期（4h 等）⇒ 跟着放大（`4h + 3 分钟`）——
      否则固定 18 分钟对 4h 策略**必然周期性假红**（P3/C2/C3 都踩过同一个坑）。
    """
    bar_ms, iv = active_bar_ms()
    derived = (float(bar_ms) + float(RECONCILE_TOLERANCE_MS)) / 1000.0
    mins = RECONCILE_TOLERANCE_MS // 60_000
    if derived >= float(RECONCILE_STALE_S) - 1e-9:
        return derived, f"{iv} bar + {mins} 分钟容差 = {derived / 60:g} 分钟"
    return float(RECONCILE_STALE_S), (f"下限 {RECONCILE_STALE_S / 60:g} 分钟"
                                      f"（{iv} bar + {mins} 分钟容差 = {derived / 60:g} 分钟 < 下限）")


def round_gap_limit_s() -> tuple[float, str]:
    """P8 的轮间隔上限（秒）+ 口径说明：**= 活跃策略 bar + 3 分钟容差**（与 P4/C2 同口径）。

    * 15m 策略 ⇒ `900 + 180 = 1080s`（= 老板 2026-11-10 签字的值，与 C2/P4 的 1080s 同口径）；
    * 更短周期（5m）⇒ 取下限 `ROUND_GAP_MAX_S`（1080s，与 P4 同一处理：签的是判据阈值本身）；
    * 更长周期（4h）⇒ 跟着放大（`4h + 3 分钟`），否则固定 18 分钟对 4h 策略**必然周期性假红**
      （P3/C2/C3/P4 都踩过同一个坑）。
    """
    bar_ms, iv = active_bar_ms()
    derived = (float(bar_ms) + float(ROUND_GAP_TOLERANCE_MS)) / 1000.0
    mins = ROUND_GAP_TOLERANCE_MS // 60_000
    if derived >= float(ROUND_GAP_MAX_S) - 1e-9:
        return derived, f"{iv} bar {bar_ms / 1000:g}s + {mins} 分钟容差 = {derived:g}s"
    return float(ROUND_GAP_MAX_S), (f"下限 {ROUND_GAP_MAX_S:g}s"
                                    f"（{iv} bar {bar_ms / 1000:g}s + {mins} 分钟容差 = {derived:g}s < 下限）")


# ─────────────────────────── 逐项检查 ───────────────────────────
def _active_strategy_name() -> str | None:
    """活跃策略名（给 `g1` 专属风控档的白名单守卫用）；读不到 ⇒ None（守卫 fail-closed）。"""
    try:
        from .intraday import load_spec                            # noqa: PLC0415

        return str(load_spec(None).get("name") or "") or None
    except Exception:                                              # noqa: BLE001
        return None


def check_risk_profile() -> dict:
    """P1 风控档 × 环境：`intraday` 档只能 testnet；`g1` 档只对白名单策略。"""
    from . import risk as R

    prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
    env = (os.environ.get("BINANCE_ENV") or "testnet").strip().lower()
    try:
        lim = R.load_limits_for_trading(env, prof, strategy_name=_active_strategy_name())
    except RuntimeError as e:
        return _bad("P1 风控档", f"{prof} + {env} ⇒ 拒绝：{e}", profile=prof, env=env)
    return _ok("P1 风控档",
               f"{prof} + {env}｜单笔≤{lim.max_notional:g} 总敞口≤{lim.max_gross_ratio:g}× "
               f"杠杆≤{lim.max_leverage:g} 日笔数≤{lim.max_orders_per_day}",
               profile=prof, env=env)


def check_exec_switch() -> dict:
    """P2 执行开关：`ADATA_CRYPTO_EXEC=on` 才会真下单；off 是安全态但"不交易"。"""
    on = (os.environ.get("ADATA_CRYPTO_EXEC") or "").strip().lower() in ("1", "true", "on", "yes")
    if on:
        return _ok("P2 执行开关", "EXEC=on（会真下单）", exec_on=True)
    return _bad("P2 执行开关", "EXEC 未开 ⇒ 本轮只对账、不下单（安全态，但不是「在跑」）",
                exec_on=False)


def check_bar_freshness(state: Path, now_ms: int) -> dict:
    """P3 bar 闸新鲜度：`magic_last_bar` 落后太多 ⇒ 引擎没在算。

    🔴 2026-11-04（magicr5 15m 上实盘时踩到）：原先**写死 5m**（`BAR_MS` + `MAX_BAR_LAG`）
    ⇒ 非 5m 策略的 marker 只在**它自己的** bar 边界推进（15m ⇒ 每 15 分钟才推一次），
    按 5m 折算必然"落后 3 根以上" ⇒ **15m 策略的 P3 大多数时间是红的**（r5 实测：
    marker 12:30、墙钟 12:57 ⇒ 按 5m 算 5 根 > 3 ⇒ 判红，而引擎完全正常）。
    改法：按**当前活跃策略自己的周期**折算（`spec['bar_ms']`）；取不到 spec ⇒ 回落 5m
    （5m 策略逐位不变 —— 有回归钉住）。折算实现收在 `active_bar_ms()`（P3/P4 共用一份）。
    """
    bar_ms, iv_note = active_bar_ms()
    f = state / "magic_last_bar"
    if not f.exists():
        return _bad("P3 bar 闸", f"{f} 不存在 ⇒ magic 一次都没跑过（或状态目录不对）")
    try:
        last = int(f.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as e:
        return _bad("P3 bar 闸", f"读不懂 {f}：{type(e).__name__}: {e}")
    lag = (now_ms - last) // max(1, int(bar_ms))
    if lag > MAX_BAR_LAG:
        return _bad("P3 bar 闸",
                    f"最后处理的 bar 距今 {lag} 根（{iv_note}，上限 {MAX_BAR_LAG}）⇒ 引擎没在算",
                    lag_bars=int(lag), interval=iv_note)
    return _ok("P3 bar 闸", f"最后处理的 bar 距今 {lag} 根（{iv_note}）", lag_bars=int(lag))


def check_reconcile(state: Path) -> dict:
    """P4 对账新鲜度 + 内容（与 selfcheck C3 / health H5 **同一份** `accepted_gaps.json` 语义）。

    🔴 2026-11-04（老板明确批准「认 accepted」）：原来只看 `zero_anomaly` ⇒ 已登记的既有缺口
    （`_state\\缺口账本\\实盘对账.json`）在 P4 眼里照样红，导致**部署闸门永久 BLOCKED**。
    现在与 C3 对齐：**已登记 + 未过期**的 key 不算异常；但

    * **已过复核日** ⇒ 照红（到期自动重判，不许"登记一次永久免检"）；
    * **未登记的 key** ⇒ 照红（⇒ 任何**新**出现的异常——典型：一笔无 `client_order_id` 的成交
      产生新的 `trade-without-order:oid:<新号>`——都是新 key ⇒ 必红）；
    * **账本文件缺失/坏 JSON/结构不对** ⇒ **fail-closed 全红**（绝不当"全接受"）。

    语义实现在 `live_core.health.sort_accepted_gaps()`（与 H5 共用，杜绝三处漂移）。

    🔴 **2026-11-10（老板签字）**：新鲜度阈值 `RECONCILE_STALE_S` **11 分钟 → 18 分钟**。
    口径 = **策略 bar 周期 + 3 分钟容差**（与 C2 的 1080s 同口径，实现见
    `reconcile_stale_limit_s()`）。原值在**健康状态**下每 15 分钟就有 ~27% 时间假红
    （对账严格 15 分钟一条），实证见常量处的注释。
    """
    f = state / "reconcile.json"
    if not f.exists():
        return _bad("P4 对账", f"{f} 不存在 ⇒ 从未对过账")
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _bad("P4 对账", f"读不懂：{type(e).__name__}: {e}")
    gaps_note_txt = ""
    try:
        from live_core.health import (gaps_all_accepted, gaps_note, has_anomalies,
                                      reconcile_anomalies_consistent, sort_accepted_gaps)
    except Exception as e:                                   # noqa: BLE001
        return _bad("P4 对账", "拿不到缺口账本判据（live_core 不可导入）"
                               f"：{type(e).__name__}: {str(e)[:80]} —— 判据缺失不许当绿")
    # 🔴 2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）：P4 的入口判据从聚合字段
    #    `zero_anomaly` 改成**明细条数**（`has_anomalies`）。原因：`zero_anomaly` 已改吃缺口
    #    账本 ⇒ 它可以是 true 而明细里仍有已登记异常；若还按它跳过，「已过复核日 / 未登记 key /
    #    明细被截断」三件事在 P4（**部署闸**）就全被跳过 ⇒ 登记一次永久免检。
    if has_anomalies(rec):
        # 🔴 先验文件自洽（明细齐不齐），再按 key 比对账本 —— 否则"没有明细"会被蒙混成绿
        _bad_shape = reconcile_anomalies_consistent(rec)
        if _bad_shape:
            return _bad("P4 对账", f"最近一次对账**有异常**且文件不自洽：{_bad_shape}"
                                   f"（verdict={rec.get('verdict')!r}）⇒ fail-closed 判红")
        gaps = sort_accepted_gaps(rec.get("anomalies") or [], state)
        if not gaps_all_accepted(gaps):
            return _bad("P4 对账", f"最近一次对账**有异常**：verdict={rec.get('verdict')!r} "
                                   f"n={rec.get('n_anomalies')!r}（{gaps_note(gaps)}）")
        gaps_note_txt = f"，异常全部已登记（{gaps_note(gaps)}）"
    try:
        from live_core.health import reconcile_age_s
    except Exception:                                    # noqa: BLE001
        return _unknown("P4 对账", "内容正常，但拿不到新鲜度判据（live_core 不可导入）")
    age = reconcile_age_s(rec)
    limit_s, limit_note = reconcile_stale_limit_s()
    if age is None:
        return _bad("P4 对账", f"缺 ts（ts={rec.get('ts')!r}）⇒ 无法判新鲜度")
    if age > limit_s:
        return _bad("P4 对账", f"对账**停更** {age / 60:.1f} 分钟 > {limit_s / 60:g} 分钟"
                              f"（上限口径：{limit_note}；文件停在 ts={rec.get('ts')}）")
    return _ok("P4 对账", f"零异常{gaps_note_txt}，{age / 60:.1f} 分钟前"
                          f"（上限 {limit_s / 60:g} 分钟 = {limit_note}）")


def check_rounds(state: Path, now_ms: int) -> dict:
    """P8 轮次连续性：读 `magic_rounds.jsonl`，判「调度器还在跑、且没连续失败」。

    为什么 P3（bar 闸新鲜度）不够：P3 只看**最后处理的 bar**。
    如果调度器活着但每轮都失败（缺行情/凭据/缓存），P3 会一直停在旧 bar ——
    看上去像"没信号"，实际是"跑一轮挂一轮"。本判据直接看**轮次账本**。

    判据（都不看"有没有下单"——没信号时不下单是正确的）：
    * 最近一行 `ts` 距现在 > 轮间隔上限 ⇒ 调度器停了；上限 = **策略 bar + 3 分钟容差**
      （`round_gap_limit_s()`；15m ⇒ 1080s。2026-11-10 老板签字：900s → 1080s，
      原值在健康态下每周期末尾假红 0~111 秒，实测近 500 轮间隔中位 897s / 最长 1011s）；
    * 最近 6 轮里出现 `failed > 0` ⇒ 连续失败，点名最近的失败轮。

    🔴 `detail` 必须**自证上限口径**（"上限 Xs = bar Ys + 180s"）—— 读的人要能一眼看出
    这个上限是按 15m 还是 4h 算的，而不是又一个写死的常数。
    """
    f = state / MAGIC_ROUNDS_FILE
    if not f.exists():
        return _unknown("P8 轮次连续", f"{f} 不存在（magic 还没跑过）")
    rows = []
    try:
        with f.open("r", encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if ln:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        continue
    except OSError as e:
        return _unknown("P8 轮次连续", f"读不了 {f}：{type(e).__name__}")
    if not rows:
        return _unknown("P8 轮次连续", f"{f} 是空的")
    last = rows[-1]
    try:
        import datetime as _dt
        ts = _dt.datetime.fromisoformat(str(last.get("ts"))).timestamp()
    except (TypeError, ValueError):
        return _unknown("P8 轮次连续", f"最后一行 ts 读不懂：{last.get('ts')!r}")
    gap_s = now_ms / 1000 - ts
    recent = rows[-6:]
    fails = [r for r in recent if int(r.get("failed") or 0) > 0]
    # 🔴 **缓存不可用是静默失败**（2026-10-28 查出来的盲区）：fail-closed 那一轮
    #    `exec` 根本没产生 ⇒ `failed` 恒 0，只靠 `failed` 判会一直绿。
    #    而"缓存不可用"意味着**引擎在空转、一张单都不会下** —— 必须判红。
    cache_bad = [r for r in recent if (r.get("cache") or {}).get("ok") is False]
    # 🔴 **跨源对拍**（2026-10-28）：`cache.mismatch` 把"本轮 REST 的 bar"与"缓存里的同键旧值"
    #    比一遍（在 merge 之前）。实测旧镜像写坏过 251 行（SANDUSDT 差 −9.2%，
    #    源字节仲裁缓存错），而这类污染在任何日志里都看不出来。
    #    口径：**>1% 算污染**（判红）；1e-3~1% 算精度漂移（判黄，湖与 REST 的小数位不同）；
    #    ≤1e-3 视为一致。
    _mm = [(r.get("cache") or {}).get("mismatch") or {} for r in recent]
    _mm = [m for m in _mm if m.get("ok")]
    _pol = [m for m in _mm if float(m.get("max_rel") or 0) > 1e-2]
    _prec = [m for m in _mm if 1e-3 < float(m.get("max_rel") or 0) <= 1e-2]
    detail = (f"共 {len(rows)} 轮｜最近 6 轮 failed={sum(int(r.get('failed') or 0) for r in recent)}"
              f"｜cache_ok 异常 {len(cache_bad)} 轮"
              f"｜最后 {gap_s / 60:.1f} 分钟前（bar={last.get('bar')}）")
    gap_limit_s, gap_note = round_gap_limit_s()
    if gap_s > gap_limit_s:
        return _bad("P8 轮次连续",
                    detail + f"｜间隔 {gap_s:.0f}s > 上限 {gap_limit_s:g}s"
                             f"（= {gap_note}）⇒ 调度器停摆",
                    gap_s=round(gap_s, 1), gap_limit_s=gap_limit_s)
    if fails:
        return _bad("P8 轮次连续", detail + f"｜最近失败轮：{[r.get('ts') for r in fails][-3:]}",
                    failed=len(fails))
    if cache_bad:
        _c = (cache_bad[-1].get("cache") or {}).get("detail")
        return _bad("P8 轮次连续",
                    detail + f"｜**缓存不可用 ⇒ 引擎在空转**（最近：{_c}）",
                    cache_bad=len(cache_bad))
    if _pol:
        _w = (_pol[-1].get("worst") or [{}])[0]
        return _bad("P8 轮次连续",
                    detail + f"｜**缓存里有污染行**：最大相对差 {_pol[-1].get('max_rel')}"
                             f"（{_w.get('sym')} {_w.get('t')} 缓存 {_w.get('old')} vs 本轮 "
                             f"{_w.get('new')}）⇒ 旧值与本轮行情不符，会污染策略目标",
                    polluted=len(_pol))
    if _prec:
        return _warn("P8 轮次连续",
                     detail + f"｜缓存与本轮有精度级差异（最大 {_prec[-1].get('max_rel')}，"
                              f"{_prec[-1].get('n_over_tol')} 行）—— 多源小数位不同，非污染")
    return _ok("P8 轮次连续",
               detail + f"（上限 {gap_limit_s:g}s = {gap_note}）")


def check_pool_data(now_ms: int) -> dict:
    """P5 策略池 5m 齐整度（C11b 同口径）：本机有 lake 才判，没有就 unknown。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
        import duckdb                                          # noqa: PLC0415

        from lakedb import lake_attach                          # noqa: PLC0415
    except Exception as e:                                     # noqa: BLE001
        return _unknown("P5 池数据", f"lake 栈不可用（{type(e).__name__}）⇒ 本轮不判数据面")
    try:
        from .intraday import load_spec                          # noqa: PLC0415

        syms = list(load_spec()["symbols"])
        q = ",".join("'%s'" % s for s in syms)
        con = duckdb.connect()
        lake_attach(con, "crypto", ro=True, use=True)
        end = con.execute(f"SELECT max(ts) FROM crypto.kline WHERE freq='5m' "
                          f"AND symbol IN ({q})").fetchone()[0]
        if end is None:
            con.close()
            # 🔴 容器里的 lake **只有 1d+funding，没有 5m**（省体积），而**实盘走 REST 取行情、
            #    不读这个库** ⇒ 这条在容器里本来就不该拦。2026-10-28 首次在生产跑 preflight 时
            #    它红着，若当 blocking 就会变成"永远红"（习惯性红 = 判据失效）。
            return _warn("P5 池数据", "本机 lake 没有池内 5m 数据"
                                      "（容器只有 1d+funding；实盘走 REST 取行情，不读此库）"
                                      "⇒ 本项不参与判定")
        start = con.execute("SELECT ?::TIMESTAMP - (? * INTERVAL 1 DAY)",
                            [end, POOL_WINDOW_DAYS]).fetchone()[0]
        rows = con.execute(
            f"SELECT ts, count(*) n FROM crypto.kline WHERE freq='5m' AND symbol IN ({q}) "
            f"AND ts >= ? AND ts < ? GROUP BY 1", [start, end]).fetchall()
        con.close()
    except Exception as e:                                     # noqa: BLE001
        return _unknown("P5 池数据", f"查库失败（{type(e).__name__}: {str(e)[:80]}）")
    if not rows:
        return _bad("P5 池数据", "窗口内一条记录都没有")
    full = sum(1 for _, n in rows if n == len(syms))
    ratio = full / len(rows)
    lag_days = (now_ms / 1000 - end.replace(tzinfo=__import__("datetime").timezone.utc)
                .timestamp()) / 86400
    detail = (f"近 {POOL_WINDOW_DAYS} 天全齐 {full}/{len(rows)} = {ratio:.1%}"
              f"（下限 {POOL_FULL_RATIO_MIN:.0%}）｜库内末根 {end}（落后 {lag_days:.1f} 天）")
    if ratio + 1e-9 < POOL_FULL_RATIO_MIN:
        return _bad("P5 池数据", detail, ratio=ratio)
    return _ok("P5 池数据", detail, ratio=ratio)


def _limits_for_p9():
    """P9 用的风控限额 —— **与 P7 同一入口**（`load_limits_for_trading`），不另造一套口径。

    拿不到就返回 `None`，让 P9 报 `unknown`（**不许拿缺省值去判"有没有超限"**）。
    """
    try:
        from .risk import load_limits_for_trading                                  # noqa: PLC0415

        env = (os.environ.get("BINANCE_ENV") or "testnet").strip().lower()
        prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
        return load_limits_for_trading(env, prof, strategy_name=_active_strategy_name())
    except Exception:                                                              # noqa: BLE001
        return None


def check_orders_today(state: Path, limits) -> dict:
    """P9 成交可核：今天的单**记没记价、有没有超上限**（2026-10-28）。

    台账 `orders` 是过程账，已经有 `qty / price / px_source` ⇒ 够判：
    * 单笔名义 `qty × price > max_notional` ⇒ **风控漏了**（红线级，判 blocked）；
    * 有单但 `price` 为空 ⇒ 事后无法归因盈亏（judge: warn，能交易但不可核）。

    ⚠️ **只判今天（UTC）**：历史单是旧镜像年代留下的，不许它们把今天的判据染红；
    今天没单也**不是问题** —— 本策略实测最长会安静 4 天。
    """
    import datetime as _dt
    from decimal import Decimal, InvalidOperation                                    # noqa: PLC0415

    if limits is None:
        return _unknown("P9 成交可核", "拿不到风控限额（判不了单笔是否超限）")
    # 台账还没建 ⇒ **没有可核的单**，不是"判不了"。
    # 若连状态目录都指错了，P4（reconcile.json）会先判红，这里不必重复兜。
    db = state / "ledger.duckdb"
    if not db.exists():
        return _ok("P9 成交可核", "台账还没建 ⇒ 今日无单可核")
    today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        from .ledger import Ledger                                                   # noqa: PLC0415

        rows = [r for r in Ledger(db).recent_orders()
                if str(r.get("intent_ts") or "").startswith(today)]
    except Exception as e:                                                           # noqa: BLE001
        return _unknown("P9 成交可核", f"读台账失败（{type(e).__name__}: {str(e)[:60]}）")
    if not rows:
        return _ok("P9 成交可核", f"{today} 无成交（策略没出信号时不下单是正确的）")

    over, no_px, bad_px = [], [], []
    for r in rows:
        px = r.get("price")
        try:
            qty = abs(Decimal(str(r.get("qty") or "0")))
        except (InvalidOperation, TypeError):
            continue
        if px is None:
            no_px.append(r.get("symbol"))
            continue
        try:
            pxf = float(px)
        except (TypeError, ValueError):
            no_px.append(r.get("symbol"))
            continue
        if pxf <= 0:
            bad_px.append(f"{r.get('symbol')}@{pxf}")
            continue
        notional = float(qty) * pxf
        if notional > float(limits.max_notional) * 1.001:
            over.append(f"{r.get('symbol')} {notional:.0f}U")
    detail = (f"{today} 共 {len(rows)} 张单｜无价 {len(no_px)}｜非正价 {len(bad_px)}"
              f"｜超单笔上限 {len(over)}（上限 {limits.max_notional:g}U）")
    if over:
        return _bad("P9 成交可核",
                    detail + f"｜**超限单**：{over[:3]} ⇒ 风控漏了，立刻停",
                    over=len(over))
    if bad_px:
        return _bad("P9 成交可核", detail + f"｜非正成交价：{bad_px[:3]}", bad_px=len(bad_px))
    if no_px:
        return _warn("P9 成交可核",
                     detail + f"｜**成交价缺失**：{no_px[:3]} ⇒ 事后无法归因盈亏（查 px_source）",
                     no_px=len(no_px))
    return _ok("P9 成交可核", detail)


def check_strategy() -> dict:
    """P6 策略可载入 + 形状（腿数 / 符号数；不跑策略，只验契约）。

    ⚠️ **必须与引擎同源解析**：`magic` 的策略路径来自 `ADATA_CRYPTO_STRATEGY_FILE`
    （`--strategy` 的缺省值），只有它没给时才回落到 `intraday.DEFAULT_STRATEGY_REL`。
    这里若直接用 `load_spec(None)` 会报出**另一个策略**（默认那支 panic），
    值班时就会对着错误的策略名判断"在跑的那支对不对"——那是比不知道更坏的答案。
    """
    try:
        from . import bars_cache                                    # noqa: PLC0415
        from .intraday import DEFAULT_STRATEGY_REL, load_spec        # noqa: PLC0415

        # 传 None ⇒ 走 `active.resolve()`：指针 > env > 内置缺省（与引擎同一口径，
        # 否则 P6 报 env 那支、P7 判指针那支 —— 2026-10-28 验收实测出现过这种自相矛盾）
        spec = load_spec(None)
        src = {"pointer": "活跃指针 active_strategy.json",
               "env": "ADATA_CRYPTO_STRATEGY_FILE",
               "default": f"缺省 {DEFAULT_STRATEGY_REL}",
               "explicit": "显式参数"}.get(str(spec.get("source")), str(spec.get("source")))
    except Exception as e:                                     # noqa: BLE001
        return _bad("P6 策略", f"载入失败：{type(e).__name__}: {str(e)[:80]}")
    legs = len(spec.get("layers") or {})
    # 窗口需求（2026-10-28 P2.5）：按**策略自己的周期**算，别再把 5m 口径套到 4h/1d 策略上。
    # 🔴 2026-11-05 换源：必须用**实盘口径**（`need_for_live`，含 4h 重采样行数下限 MIN_4H_ROWS）
    #    —— 否则这里报"够"、引擎按 38,400 根判"不够"，值班时会被误导。
    try:
        need = bars_cache.need_for_live(str(spec.get("interval") or "5m"),
                                        warmup_bars=spec.get("warmup_bars"),
                                        bucket_4h=(spec.get("mode") == "layer_event"))
        need_txt = f"{need['criterion']}（{need['source']}）"
    except Exception:                                          # noqa: BLE001
        need = {}
        need_txt = "窗口需求算不出"
    # 🔴 策略文件的**哈希**：容器里的策略文件是**打进镜像**的，仓库改了不会自动跟进去。
    #    没有这个指纹，就只能靠"名字一样"判断，而名字一样、内容改了正是最难发现的那种漂移。
    sha8 = ""
    try:
        import hashlib
        from pathlib import Path as _P

        _p = _P(str(spec.get("path")))
        sha8 = hashlib.sha256(_p.read_bytes()).hexdigest()[:8]
    except Exception:                                       # noqa: BLE001
        sha8 = ""
    return _ok("P6 策略", f"{spec.get('name')}｜{len(spec.get('symbols') or [])} 只｜"
                          f"{spec.get('mode')}｜腿 {legs}｜周期 {spec.get('interval')}"
                          f"｜窗口需求 {need_txt}｜来源 {src}｜文件 sha={sha8 or '?'}",
               strategy=spec.get("name"), legs=legs, strategy_sha=sha8,
               interval=spec.get("interval"), mode=spec.get("mode"),
               need_bars=(need or {}).get("min_bars"),
               need_criterion=(need or {}).get("criterion"))


def check_engine_mode() -> dict:
    """P10 引擎 × 策略腿数（DEF-20261031-11，2026-11-01）——**硬判据**，不再是"打印腿数"。

    ## 为什么必须有

    P6 只**打印**了腿数（`legs=2`），没有任何闸门。于是 `.env` 一行手误
    （`ADATA_CRYPTO_MODE=intraday`）就能把三腿策略静默跑成一条腿：**日志全绿、成交照常**，
    只有事后比对回测才发现"跑的不是那支"。2026-10-27 真踩过一次。

    ## 判什么（双向，任一即 blocked）

    * 策略声明/启用了**引擎没有实现**的腿 ⇒ 引擎会静默丢掉它们；
    * 引擎会跑的腿被策略**明确关掉**（`panic_en=0`）⇒ 引擎会静默多做。

    能力表 = `intraday.ENGINE_CAPABILITIES`（**单一来源**，不在本模块另写一份）；
    `ADATA_CRYPTO_MODE → 引擎`映射 = `intraday.MODE_TO_ENGINE`（与 scheduler 分派同源）。
    """
    try:
        from . import intraday as I                                  # noqa: PLC0415

        mode = I.engine_mode()
        eng = I.MODE_TO_ENGINE.get(mode)
        if eng is None:
            return _bad("P10 引擎×策略",
                        f"ADATA_CRYPTO_MODE={mode!r} 不是已知引擎 "
                        f"{sorted(I.MODE_TO_ENGINE)} ⇒ 调度器本轮不跑（= 引擎没在干活）",
                        mode=mode)
        spec = I.load_spec(None)              # 与引擎**同源解析**（指针 > env > 缺省）
        r = I.engine_can_carry(spec.get("params") or {}, engine=eng)
    except Exception as e:                                           # noqa: BLE001
        return _unknown("P10 引擎×策略", f"判不了（{type(e).__name__}: {str(e)[:100]}）")
    kw = {"mode": mode, "engine": eng, "missing": r["missing"], "extra": r["extra"],
          "strategy": spec.get("name")}
    if not r["ok"]:
        return _bad("P10 引擎×策略", r["detail"], **kw)
    return _ok("P10 引擎×策略", r["detail"], **kw)


def _latest_targets_max_weight(state: Path | None = None) -> dict | None:
    """从 `<state>/magic_rounds.jsonl` **最后一轮**取 `targets_full` 的最大 `|w|`。

    用途：`mode=target_weight` 的策略没有 `layers`（`load_spec` 只在 `layer_event` 分支产），
    P7 的"单腿权重 × 权益 ≤ 单笔上限"就没法按声明算 —— 但**实际目标**是现成的可测量事实
    （引擎每轮都写 `targets_full`）⇒ 用它判，比"判不了"严，也比"不适用"诚实。

    返回 `{"max_abs_w": float, "ts": str, "n": int}`；文件缺失/读不懂/最后一轮没有目标 ⇒ `None`
    （调用方据此保持 `unknown`，**不假装判过**）。
    """
    st = Path(state) if state else Path(
        os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")
    f = st / "magic_rounds.jsonl"
    try:
        if not f.exists():
            return None
        lines = [ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if not lines:
            return None
        last = json.loads(lines[-1])
        tgt = last.get("targets_full") or {}
        vals = [abs(float(v)) for v in tgt.values() if v is not None]
        if not vals:
            return {"max_abs_w": 0.0, "ts": str(last.get("ts") or ""), "n": 0}
        return {"max_abs_w": max(vals), "ts": str(last.get("ts") or ""), "n": len(vals)}
    except (OSError, ValueError, TypeError):
        return None


def check_strategy_vs_limits() -> dict:
    """P7 策略权重 / 杠杆 与风控限额**自洽**（2026-10-28）。

    核心一句：**单腿权重 × 权益 不能超过单笔名义上限**，否则每一张开仓单都会被拒，
    而现象只是"引擎在跑、日志全绿、就是不交易"。

    🔴 2026-11-04（magicr5 上实盘时踩到）：`mode=target_weight` 的策略 `layers={}`
    ⇒ 旧实现直接 `unknown` ⇒ `deploy-strategy` 只认 TRADABLE ⇒ **这类策略永远部署不上去**，
    而"每单都被拒"的检测对它等于不存在。现在改成：无 `layers` 时用
    **最近一轮的实际目标**（`magic_rounds.jsonl` 的 `targets_full`）算同一个判定；
    连实际目标都拿不到 ⇒ 仍然 `unknown`（不假装判过）。
    """
    try:
        from .intraday import load_spec                            # noqa: PLC0415

        spec = load_spec(None)
        legs = spec.get("layers") or {}
        from .risk import load_limits_for_trading                   # noqa: PLC0415

        prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
        env = (os.environ.get("BINANCE_ENV") or "testnet").strip().lower()
        lim = load_limits_for_trading(env, prof, strategy_name=spec.get("name"))
    except Exception as e:                                         # noqa: BLE001
        return _unknown("P7 权重自洽", f"判不了（{type(e).__name__}: {str(e)[:80]}）")

    if legs:
        max_w = max(float((v or {}).get("weight") or 0) for v in legs.values())
        max_lev = max(float((v or {}).get("lev") or 1) for v in legs.values())
        src = "layers 声明"
    else:
        tw = _latest_targets_max_weight()
        if tw is None:
            return _unknown("P7 权重自洽",
                            "策略没有 layers 声明，且拿不到最近一轮实际目标（magic_rounds.jsonl），判不了")
        max_w, max_lev = float(tw["max_abs_w"]), float(lim.max_leverage)
        src = f"最近一轮实际目标 max|w|（{tw['ts'] or '?'}，{tw['n']} 个标的）"
    # 权益按**上限**算（这是最乐观的假设：真账户更小 ⇒ 可表达的权重更小）
    # W71 C9/P1-1：若启用虚拟子账户（`ADATA_CAPITAL_CAP_USDT` 或 spec.live.capital_cap_usdt），
    # 可表达权重按**本金口径**（如 300）算，而不是旧 `equity_cap`（缺省 10000）。
    try:
        from . import subaccount as _sa                              # noqa: PLC0415
        _vcap = _sa.parse_cap(os.environ, spec)
    except Exception:                                                # noqa: BLE001
        _vcap = None
    if _vcap:
        eq_basis = float(_vcap)
        eq_txt = f"虚拟子账户本金 {eq_basis:g}"
    else:
        eq_basis = float(lim.equity_cap)
        eq_txt = f"权益基数≤{lim.equity_cap:g}"
    expressible = (lim.max_notional / eq_basis) if eq_basis > 0 else 0.0
    detail = (f"{spec.get('name')}｜最大腿权重 {max_w:g}（来源：{src}）｜层杠杆 {max_lev:g}｜"
              f"限额 单笔≤{lim.max_notional:g} {eq_txt} "
              f"杠杆≤{lim.max_leverage:g}"
              + (f" 并发≤{lim.max_positions}" if lim.max_positions is not None else "")
              + f" ⇒ 单腿最多能表达 {expressible:.3f}")
    # 🔴 并发总敞口（2026-10-28）：策略的 `{layer}_cap` 是**并发仓数上限**，
    #    `cap × weight` 才是它能同时压上的最大敞口。风控 `max_gross_ratio` 小于它就
    #    必然有腿被 `R_GROSS` 拒 —— 而**回测引擎没有总敞口闸**（全仓 grep 0 命中）
    #    ⇒ 实盘跑出来的不是回测那条策略。判 **warn** 不是 blocked：
    #    风控拒单是对的（系统能跑），红的是"和回测不一致"。
    total_w, legs_desc, cap_known = 0.0, [], True
    warn_msgs: list[str] = []
    params = spec.get("params") or {}
    for nm, lay in legs.items():
        w = float((lay or {}).get("weight") or 0)
        cap = params.get(f"{nm}_cap")
        if cap is None:                       # 策略没声明并发上限 ⇒ 这条判不了
            cap_known = False
            continue
        total_w += float(cap) * w
        legs_desc.append(f"{nm} {int(cap)}×{w:g}")
    gross_cap = float(getattr(lim, "max_gross_ratio", 0) or 0) * float(lim.equity_cap)
    detail_gross = (f"｜并发 {('+'.join(legs_desc) if legs_desc else '?')}"
                    f" = 最坏敞口 {total_w:.3f}×权益" if cap_known else
                    "｜策略未声明 `*_cap`，并发总敞口判不了")
    if cap_known and lim.max_gross_ratio > 0 and total_w > float(lim.max_gross_ratio) + 1e-9:
        warn_msgs.append(
            f"并发总敞口 {total_w:.2f} > 风控 {lim.max_gross_ratio:g}"
            f"（约 {gross_cap:.0f} U）⇒ 同时触发的第 N 条腿会被 R_GROSS 拒；"
            f"**回测引擎没有这个闸** ⇒ 实盘与回测不一致")

    bad = []
    if max_w > expressible + 1e-9:
        bad.append(f"权重 {max_w:g} > 可表达 {expressible:.3f}"
                   f"（单腿名义 {max_w * lim.equity_cap:.0f} > 上限 {lim.max_notional:g}）"
                   f"⇒ **每一张开仓单都会被 R_NOTIONAL 拒**")
    if max_lev > lim.max_leverage + 1e-9:
        bad.append(f"层杠杆 {max_lev:g} > 限额 {lim.max_leverage:g}"
                   f"⇒ 策略按 {max_lev:g}x 下注，风控只允许 {lim.max_leverage:g}x")
    detail = detail + detail_gross
    if bad:
        return _bad("P7 权重自洽", detail + "｜" + "；".join(bad)
                    + "｜修法二选一（**均属改生产约束，须老板拍板**）：抬限额 或 降策略权重")
    if warn_msgs:
        return _warn("P7 权重自洽", detail + "｜" + "；".join(warn_msgs))
    return _ok("P7 权重自洽", detail)


def check_margin_mode(state: Path, now_ms: int) -> dict:
    """**P11 保证金模式**（2026-11-02 交易口径统一 P4，缺陷单 20261102-01）。

    为什么它必须是判据：回测按**逐仓**建模（强平判据 + `liq_forfeit_margin` 都是逐仓语义），
    而本仓原先**从不设、从不读** `marginType` ⇒ 下单后继承交易所设置（开户默认 CROSSED），
    回测的强平/亏损读数与实盘不是一个形状，且没有任何一处会报警。

    **数据来源**：`execute` 每轮已回读 `positionRisk.marginType` 并落
    `state/margin_mode.json`（`executor._write_margin_snapshot`）—— 预检读文件，
    不额外打签名接口（限额与故障面都不加）⇒ 逐标的模式能直接打印（缺陷单验收项之一）。
    """
    f = state / "margin_mode.json"
    if not f.exists():
        return _unknown("P11 保证金模式",
                        f"{f} 不存在 ⇒ 还没有任何一轮回读过保证金模式（判不了，不当绿）")
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _bad("P11 保证金模式", f"读不懂：{type(e).__name__}: {e}")
    mode = rec.get("mode_by_symbol") or {}
    bad = rec.get("bad") or []
    shown = "，".join(f"{s}={mode.get(s) or '?'}" for s in sorted(mode)) or "（无持仓/无标的）"
    if bad:
        return _bad("P11 保证金模式",
                    f"**不是逐仓**：{'，'.join(sorted(bad))} ⇒ 回测按逐仓建模，实盘却可能是全仓，"
                    f"强平/亏损读数是两个形状｜逐标的：{shown}")
    try:
        age = (now_ms - int(rec.get("ts_ms") or 0)) / 1000.0
    except (TypeError, ValueError):
        age = None
    if age is None or age < 0:
        return _unknown("P11 保证金模式", f"快照缺 ts_ms/时间倒挂 ⇒ 判不了新鲜度｜逐标的：{shown}")
    if age > MARGIN_MODE_STALE_S:
        return _unknown("P11 保证金模式",
                        f"快照 {age / 60:.0f} 分钟未更新 > {MARGIN_MODE_STALE_S / 60:.0f} 分钟"
                        f" ⇒ 判不了当前模式｜上次：{shown}")
    return _ok("P11 保证金模式", f"全部逐仓（{age / 60:.1f} 分钟前回读）｜{shown}")


# ─────────────────── P12 `/state` 卷产物白名单（DEF-20261111-21 acceptance ⑥）───────────────────
#
# 2026-11-11 事故里 `/srv/adata/state/crypto/` 多出一个手建 `probe/` 目录（探针脚本），同一目录
# 还躺着 15 个 2026-10-28 的 `_` 前缀遗留文件 —— **当时没有任何判据能发现它们**（只有"能不能写" H2）。
# 本判据就是那个缺口：**白名单外 ⇒ 判红并点名**。
#
# 白名单**来源**（不是凭印象列的）：① 代码里真实落这些名字的地方（`apps/live_crypto` 全量 grep）；
# ② 2026-12-01 对生产 `/state` 的**只读** `ls -1A` 实测（39 条）。
STATE_WHITELIST_FILES: frozenset[str] = frozenset({
    # 引擎状态与台账
    "ledger.duckdb", "active_strategy.json", "version.json", "version.prev.json",
    "reconcile.json", "accepted_gaps.json", "selfcheck_alert.json", "heartbeat.json",
    "margin_mode.json", "liquidity.json", "liquidity_volumes.json",
    # 轮次/水位戳
    "magic_rounds.jsonl", "magic_last_bar", "magic_last_action.json", "magic.lock",
    "intraday_last_bar", "scheduler.lock", "scheduler.log",
    # 资金费与派生指标缓存（`magic.py`）
    "funding_cache.parquet", "funding_meta.json", "funding_cursor", "funding_last_date",
    "funding_sync_ok_at",
    "metrics_seed.parquet", "metrics_cache.parquet", "metrics_meta.json",
    # 探针/演练台账（DEF-20261111-21，2026-12-01 新增）
    "probe_guard.jsonl", "exec_engine_creds.jsonl",
})
STATE_WHITELIST_DIRS: frozenset[str] = frozenset({
    "magic_work",      # bars/decisions 缓存目录（`bars_cache.py`）
    "strategies",      # 策略外置目录（`active.py` 指针指向）
    "_archive",        # 约定归档位（改动前备份）
})
#: 允许的**形态**（不是名字）：DuckDB 的 wal/shm、原子写的 `.tmp`、指针的日期备份。
STATE_WHITELIST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^ledger\.duckdb(-wal|-shm)?$"),
    re.compile(r"^active_strategy\.json\.bak-\d{8}$"),
    re.compile(r".*\.tmp$"),
)
#: 白名单里**必须有**的条目（缺了真跑不起来）。**只 warn 不 blocked**：判红是
#: P3（bar 闸）/P4（对账）/P7 那些检查的职责，本判据只保证"缺了不会被判绿"。
STATE_REQUIRED: tuple[str, ...] = ("ledger.duckdb", "active_strategy.json", "version.json")


def _state_name_allowed(name: str, *, is_dir: bool) -> bool:
    if is_dir:
        return name in STATE_WHITELIST_DIRS
    if name in STATE_WHITELIST_FILES:
        return True
    return any(p.match(name) for p in STATE_WHITELIST_PATTERNS)


def check_state_hygiene(state: Path) -> dict:
    """P12：`/state` 卷**只许放白名单产物**；白名单外 ⇒ 判红并点名。

    * 白名单外条目 ⇒ `blocked`（点名，最多 20 个）—— 2026-11-11 的 `probe/` 就属于这类；
    * 白名单内该有的缺失 ⇒ `warn` 并点名（**不是绿**；判红由 P3/P4 等各自负责）；
    * 白名单内的 **0 字节**文件 ⇒ `warn` 并点名（同上，语义归各自检查）；
    * 目录不存在/不可读 ⇒ `unknown`（判不了 ≠ 通过）。
    """
    st = Path(state)
    if not st.is_dir():
        return _unknown("P12 状态卷卫生", f"{st} 不是目录 ⇒ 判不了（缺 state 卷或路径不对）")
    try:
        names = sorted(os.listdir(st))
    except OSError as e:
        return _unknown("P12 状态卷卫生", f"读不了 {st}：{type(e).__name__}: {e}")
    unknown: list[str] = []
    for n in names:
        p = st / n
        try:
            is_dir = p.is_dir()
        except OSError:
            is_dir = False
        if not _state_name_allowed(n, is_dir=is_dir):
            unknown.append(n)
    missing = [n for n in STATE_REQUIRED if not (st / n).exists()]
    empty: list[str] = []
    for n in names:
        p = st / n
        try:
            if p.is_file() and p.stat().st_size == 0:
                empty.append(n)
        except OSError:
            continue
    if unknown:
        head = "、".join(unknown[:20]) + ("…" if len(unknown) > 20 else "")
        return _bad("P12 状态卷卫生",
                    f"出现 {len(unknown)} 个**白名单外**条目：{head} ⇒ 生产 state 卷只许放部署产物"
                    f"（`probe/`、`_diag_*.py` 这类一律不许；2026-11-11 就是它们把对账/健康搞红的）",
                    n_unknown=len(unknown), unknown=unknown[:20])
    notes: list[str] = []
    if missing:
        notes.append(f"缺 {missing}（判红由各自检查负责，本判据只点名）")
    if empty:
        notes.append(f"0 字节文件 {empty[:10]}（同上）")
    if notes:
        return _warn("P12 状态卷卫生", "；".join(notes),
                     missing=missing, empty=empty[:10])
    return _ok("P12 状态卷卫生", f"白名单内 {len(names)} 个条目，无外来产物")


def preflight(*, state: Path | None = None, now_ms: int | None = None,
              strict: bool = False) -> dict:
    """跑全部检查，返回 `{verdict, blockers, checks}`。**纯只读**。"""
    st = Path(state) if state is not None else Path(
        os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    checks = [
        check_risk_profile(),
        check_exec_switch(),
        check_bar_freshness(st, now),
        check_reconcile(st),
        check_rounds(st, now),
        check_orders_today(st, _limits_for_p9()),
        check_pool_data(now),
        check_strategy(),
        check_engine_mode(),
        check_strategy_vs_limits(),
        check_margin_mode(st, now),
        # DEF-20261111-21 acceptance ⑥：state 卷产物白名单（白名单外 ⇒ blocked 并点名）
        check_state_hygiene(st),
    ]
    blockers = [c for c in checks if c["state"] == "blocked"]
    unknowns = [c for c in checks if c["state"] == "unknown"]
    # `warn` **不参与** verdict（它是"本环境不适用"，不是"不通过"）
    if blockers:
        verdict = "blocked"
    elif unknowns and strict:
        verdict = "blocked"
    elif unknowns:
        verdict = "unknown"
    else:
        verdict = "tradable"
    return {"schema": 1, "verdict": verdict, "state_dir": str(st),
            "blockers": [{"id": c["id"], "detail": c["detail"]} for c in blockers],
            "unknown": [{"id": c["id"], "detail": c["detail"]} for c in unknowns],
            "checks": checks}


_ICON = {"ok": "✓", "blocked": "✗", "unknown": "?", "warn": "·"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.preflight",
                                 description="magic 引擎「现在能不能正确稳定地跑」的唯一答案")
    ap.add_argument("--state", default=None, help="状态目录（缺省 ADATA_STATE_DIR / LIVE_DATA / .）")
    ap.add_argument("--strict", action="store_true", help="unknown 也当 blocked（发布前用）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = preflight(state=Path(a.state) if a.state else None, strict=a.strict)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return {"tradable": 0, "blocked": 1, "unknown": 2}[res["verdict"]]
    print(f"=== magic 预检（state={res['state_dir']}）===")
    for c in res["checks"]:
        print(f"  {_ICON[c['state']]} {c['id']:<10} {c['detail']}")
    print(f"\n结论：**{res['verdict'].upper()}**")
    if res["blockers"]:
        print("  阻塞项：")
        for b in res["blockers"]:
            print(f"    ✗ {b['id']}：{b['detail']}")
    if res["unknown"]:
        print(f"  ⚠ 判不了的项（**不等于通过**，`--strict` 下按 blocked）：")
        for u in res["unknown"]:
            print(f"    ? {u['id']}：{u['detail']}")
    return {"tradable": 0, "blocked": 1, "unknown": 2}[res["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
