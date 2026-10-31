# -*- coding: utf-8 -*-
r"""selfcheck.py —— 加密实盘的**运行体检**（一条命令回答"策略在服务器上正确运行吗"）。

跑法（容器内）：`python -m live_crypto.selfcheck`
    容器外：`远端部署.py ssh -- 'docker exec adata-crypto python -m live_crypto.selfcheck'`

## 为什么要有它（2026-10-25 老板令「你先去确定一下策略正在服务器正确运行」）

原来判断"在不在跑"只能手工翻日志，而**"在跑"不等于"正确运行"**：
2026-10-24 那次事故里，容器 `healthy`、日志每 5 分钟一行、对账零异常 ——
但**到期平仓连续失败 96 次**，仓位挂了一整天。手工看日志根本看不出来。

## 九条判据（每条都能单独变红；C6 只报不判）

| 判据 | 查什么 | 红了说明 |
|:--|:--|:--|
| **C1 心跳** | 台账 `equity` 最近两条间隔 ≤ 90s | 调度器停了 / 卡死 |
| **C2 bar 新鲜** | `intraday_last_bar` / `magic_last_bar` 距现在 ≤ 8 分钟（5m bar + 容差） | bar 不推进 = 引擎没在算 |
| **C3 对账** | `reconcile.json` 的 `zero_anomaly` | 账对不上 |
| **C4 卡仓** | 没有 `status='open'` 且已过 `planned_exit_ms + 2根` 的事件 | **到期了没平掉**（10-24 事故正是这个） |
| **C5 下单失败** | 最近 24h `orders.status='ERROR'` 计数 | 下单被拒在反复重试 |
| **C6 风控事件** | 最近 24h `risk_events` 计数（只报告不判红） | 有单被风控挡住 |
| **C7 信号未落单** | 最近 30 轮里**计划要下单（`planned>0`）却 0 落单**且 exec 开着 | 策略算出目标但引擎没落地（10-24 那类静默失败）。🔴 2026-10-31 改口径：旧口径 `targets>0` 恒真（`map_targets` 对 `signal=0` 也写 0.0 ⇒ 恒 40）⇒ 稳态常红；现按 `planned` 判，旧格式跳过、最新交易轮缺 `planned` 判红 |
| **C8 持仓在白名单外**（2026-10-27 加，**只报不拦**） | 最新持仓快照里 `amt≠0` 的标的是否都在 `<state>/liquidity.json` 的 narrowed 白名单内 | 标的掉出白名单 ⇒ **平仓单会被 R_SYMBOL 拒**（老板 2026-10-27 选"保持 fail-closed + 只报警"） |
| **C9 bars 缓存覆盖**（2026-10-27 加；2026-10-28 按周期） | `bars_cache.stats()`：判据随**活跃策略周期**（5m/layer_event ⇒ 完整 4h 桶 ≥ 60；其它 ⇒ bar 根数 ≥ min_bars），且水位落后 ≤ 2 根本周期 bar | 窗口不够 ⇒ 策略 4h 腿口径失真（DEF-20261027-14，magic 引擎专用） |

退出码：`0` 全绿 / `1` 有红。`--json` 给 envelope。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 300_000           # 5m
STALE_LIMIT_MS = 8 * 60_000
HEARTBEAT_LIMIT_S = 90
#: C3 对账新鲜度阈值（DEF-20261027-18）：缺省 11 分钟 = 2 根 5m bar + 60s 余量
#: （老板 2026-10-27 拍板的口径：对账死了要在个位数分钟内被发现，而不是等 14 天 soak）。
#: 可用 `ADATA_RECONCILE_STALE_S` 覆盖（daily 引擎 15 分钟一轮，需要调大）。
RECONCILE_STALE_S = float(os.environ.get("ADATA_RECONCILE_STALE_S") or 660.0)


def _load_reconcile_age():
    """把「ts 距今多少秒」的**唯一定义点**（`live_core.health.reconcile_age_s`）接进来。

    H5 与 C3 必须用同一份时限口径 —— 两处各写一个阈值正是 DEF-20261027-18 的成因。
    容器里 `PYTHONPATH=/opt/adata/apps` 直接可导入；以脚本方式直接跑时把 `apps/` 补进
    sys.path 再试一次。**真导不到就返回 None，由 C3 判红**（判据缺失 ≠ 通过）。
    """
    try:
        from live_core.health import reconcile_age_s  # noqa: PLC0415
        return reconcile_age_s
    except Exception:                                     # noqa: BLE001
        pass
    apps = Path(__file__).resolve().parents[1]
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    try:
        from live_core.health import reconcile_age_s  # noqa: PLC0415
        return reconcile_age_s
    except Exception:                                     # noqa: BLE001
        return None


_reconcile_age_s = _load_reconcile_age()


def _state_dir() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


def _ledger_path() -> Path:
    p = Path(os.environ.get("ADATA_CRYPTO_LEDGER") or (_state_dir() / "ledger.duckdb"))
    return p


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def check(state_dir: Path | None = None, *, now_ms: int | None = None) -> dict:
    """返回 `{"ok": bool, "checks": [...]}`；不抛异常（失败也进结果）。"""
    import duckdb                                       # noqa: PLC0415

    sd = Path(state_dir) if state_dir else _state_dir()
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    out: list[dict] = []

    def add(cid: str, name: str, ok: bool, detail: str) -> None:
        out.append({"id": cid, "name": name, "ok": bool(ok), "detail": detail})

    # ── C2 bar 新鲜（不依赖台账，最先查）──
    # 🔴 两种引擎的状态文件名不同（`intraday.py` = `intraday_last_bar`，
    #    `magic.py` = `magic_last_bar`）—— 取**存在且最新**的那个，
    #    否则切到 magic 模式后 C2 会一直报"读不到"（假红，2026-10-27 切引擎时踩到）。
    bar_file, last_bar, best = None, None, -1
    for cand in (sd / "intraday_last_bar", sd / "magic_last_bar"):
        try:
            v = int(cand.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if v > best:
            best, bar_file, last_bar = v, cand, v
    if bar_file is None:
        add("C2", "bar 新鲜", False,
            f"读不到 intraday_last_bar / magic_last_bar（{sd}）")
    else:
        # 🔴 **判据基准是 bar 的「收盘时刻」，不是「开盘时刻」**（2026-10-27 修）：
        #    两个引擎存的都是 bar 的 **open_ms**（`<engine>_last_bar`）。
        #    一根 5m bar 在 open+5min 才收盘、才能被处理 ⇒ 用 open 直接比"距今"
        #    会**恒定多算 5 分钟**，把正常状态判成红（实测 07:49 时 last_bar=07:40
        #    被算成 558s，而它 07:45 才收盘、实际只"老"了 4 分钟）。
        closed_ms = last_bar + BAR_MS
        age_ms = now - closed_ms
        add("C2", "bar 新鲜", age_ms <= STALE_LIMIT_MS,
            f"{bar_file.name} 最后处理 bar {_iso(last_bar)}（{_iso(closed_ms)} 收盘），"
            f"距今 {age_ms/1000:.0f}s（上限 {STALE_LIMIT_MS/1000:.0f}s）")

    # ── C3 对账（内容 + **新鲜度**）──
    # 🔴 DEF-20261027-18（2026-10-27 修）：原来只判 `zero_anomaly` 的**内容**。
    #    引擎一旦不再写这个文件（magic 的两条早退路径都在 `_reconcile` 之前 return），
    #    文件就永远停在最后一次成功值上 ⇒ C3 永久绿。现在补 ts 判据：
    #    缺 ts / ts 读不懂 / 超阈值 都判红。`ts` 一直是有写的，只是从来没消费者。
    rec_file = sd / "reconcile.json"
    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        content_ok = bool(rec.get("zero_anomaly"))
        age = _reconcile_age_s(rec) if _reconcile_age_s is not None else None
        if _reconcile_age_s is None:
            add("C3", "对账", False,
                "新鲜度判据不可用（live_core.health 导入失败）—— 判据缺失不许当绿")
        elif not content_ok:
            add("C3", "对账", False,
                f"verdict={rec.get('verdict')} n={rec.get('n_anomalies')} ts={rec.get('ts')}")
        elif age is None:
            add("C3", "对账", False,
                f"对账文件缺 ts / 读不懂（ts={rec.get('ts')!r}）⇒ 无法判新鲜度，不许当绿")
        elif age > RECONCILE_STALE_S:
            add("C3", "对账", False,
                f"对账**不再更新** {age / 60:.1f} 分钟 > {RECONCILE_STALE_S / 60:.0f} 分钟"
                f"（文件停在 ts={rec.get('ts')}，内容仍是 zero_anomaly ⇒ 旧值假绿）")
        else:
            add("C3", "对账", True,
                f"verdict={rec.get('verdict')} n={rec.get('n_anomalies')} "
                f"ts={rec.get('ts')}（{age / 60:.1f} 分钟前）")
    except Exception as e:                                # noqa: BLE001
        add("C3", "对账", False, f"读不到 {rec_file}：{type(e).__name__}: {e}")

    # ── C7 有信号但一单没下（2026-10-27 老板令加；防 10-24 那类静默失败）──
    # 🔴 **放在台账分支之前**：C7 只读 `<state>/magic_rounds.jsonl`，**不依赖台账**。
    #    原先写在台账 `try` 块里 ⇒ 台账打不开时第 117 行直接 return，C7 **整个消失**，
    #    而 `all()` 只看存在的判据 ⇒ 又变成"判据缺失静默放过"（S5 抓到，2026-10-27）。
    try:
        add("C7", "信号未落单", *_check_signal_no_fill(sd, lookback=_c7_lookback()))
    except Exception as e:                                # noqa: BLE001
        add("C7", "信号未落单", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

    # ── C9 bars 缓存覆盖（2026-10-27 加，DEF-20261027-14）──
    #    同样放在台账分支之前：它只读 `<state>/magic_work/bars_cache.parquet`，不依赖台账。
    #    只在 magic 引擎（有 `magic_last_bar`）时判；别的引擎没有这个缓存 ⇒ 明说"未启用"，
    #    **不**判红（判据不适用 ≠ 通过，所以叙述里写清原因）。
    if (sd / "magic_last_bar").exists():
        try:
            add("C9", "bars 缓存覆盖", *_check_bars_cache(sd))
        except Exception as e:                            # noqa: BLE001
            add("C9", "bars 缓存覆盖", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")
    else:
        add("C9", "bars 缓存覆盖", True, "未启用 magic 引擎（无 magic_last_bar）⇒ 本判据不适用")

    # ── 台账相关 C1 / C4 / C5 / C6 / C8 ──
    lp = _ledger_path()
    con = None
    try:
        con = duckdb.connect(str(lp), read_only=True)
    except Exception as e:                                # noqa: BLE001
        # 🔴 **判据缺失 = 不许静默放过**（2026-10-25 被 `test_selfcheck.py` 的 S5 抓到）：
        #    台账打不开时若只记一条 C1 就 return，C4/C5/C6 会**整个消失**，
        #    而 `all()` 只看存在的判据 ⇒ 结果可能是"全绿"。必须显式判红。
        msg = f"台账打不开：{type(e).__name__}: {str(e)[:80]}"
        add("C1", "心跳", False, msg)
        add("C4", "无卡仓", False, msg + "（无法判定是否卡仓）")
        add("C5", "无下单失败", False, msg + "（无法判定下单错误）")
        add("C6", "风控事件(仅报告)", False, msg)
        add("C8", "持仓在白名单外", False, msg + "（无法判定持仓是否可平）")
        return {"ok": False, "checks": out, "state_dir": str(sd), "ledger": str(lp)}

    try:
        # C1 心跳：equity 最近两条间隔
        try:
            rows = con.execute(
                "SELECT ts FROM equity ORDER BY ts DESC LIMIT 2").fetchall()
            if len(rows) < 2:
                add("C1", "心跳", False, f"equity 记录不足 2 条（{len(rows)}）")
            else:
                fmt = "%Y-%m-%dT%H:%M:%S"
                t1 = datetime.strptime(str(rows[0][0])[:19], fmt)
                t0 = datetime.strptime(str(rows[1][0])[:19], fmt)
                gap = (t1 - t0).total_seconds()
                last_age = (datetime.now(timezone.utc).replace(tzinfo=None) - t1).total_seconds()
                # 🔴 **心跳阈值按引擎自适应**（2026-10-27）：
                #    `intraday` 一轮 ~4s ⇒ 60s 节拍，90s 阈值够；
                #    `magic` 一轮 8~15s（拉 40 只 × 1000 根），偶发令牌桶等待会拖到 100s+
                #    ⇒ 用同一 90s 会把正常轮次判红。取 `HEARTBEAT_LIMIT_S`（默认）与
                #    环境变量 `ADATA_SELFCHECK_HEARTBEAT_S` 的较大者，由部署侧按引擎定。
                limit_s = max(HEARTBEAT_LIMIT_S,
                              int(os.environ.get("ADATA_SELFCHECK_HEARTBEAT_S") or 0))
                ok = gap <= limit_s and last_age <= 3 * limit_s
                add("C1", "心跳", ok,
                    f"最近两跳间隔 {gap:.0f}s（上限 {limit_s}s），"
                    f"最后一跳距今 {last_age:.0f}s")
        except Exception as e:                            # noqa: BLE001
            add("C1", "心跳", False, f"{type(e).__name__}: {str(e)[:80]}")

        # C4 卡仓：open 且已过 planned_exit + 2 根
        try:
            rows = con.execute(
                "SELECT symbol, planned_exit_ms FROM intraday_positions "
                "WHERE status = 'open'").fetchall()
            stuck = [(s, int(m)) for s, m in rows
                     if m is not None and now > int(m) + 2 * BAR_MS]
            if stuck:
                det = "；".join(f"{s} 该平于 {_iso(m)}（已过 {(now-m)/60000:.0f} 分钟）"
                               for s, m in stuck[:3])
                add("C4", "无卡仓", False, f"{len(stuck)} 笔到期未平：{det}")
            else:
                add("C4", "无卡仓", True, f"open {len(rows)} 笔，均未超过 planned_exit+2根")
        except Exception as e:                            # noqa: BLE001
            add("C4", "无卡仓", False, f"{type(e).__name__}: {str(e)[:80]}")

        # C5 最近 24h 下单失败
        try:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
            n_err = con.execute(
                "SELECT count(*) FROM orders WHERE status = 'ERROR' AND result_ts >= ?",
                [since]).fetchone()[0]
            # 同一条 client_order_id 反复失败更要命（10-24 事故形态）
            dup = con.execute(
                "SELECT count(*) FROM (SELECT client_order_id FROM orders "
                "WHERE status='ERROR' AND result_ts >= ? GROUP BY 1 HAVING count(*) >= 3)",
                [since]).fetchone()[0]
            add("C5", "无下单失败", n_err == 0,
                f"近 24h ERROR {n_err} 条" + (f"，其中 {dup} 个 cid 反复失败(≥3次)" if dup else ""))
        except Exception as e:                            # noqa: BLE001
            add("C5", "无下单失败", False, f"{type(e).__name__}: {str(e)[:80]}")

        # C6 风控事件（只报不判）
        try:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
            n_risk = con.execute(
                "SELECT count(*) FROM risk_events WHERE ts >= ?", [since]).fetchone()[0]
            add("C6", "风控事件(仅报告)", True, f"近 24h {n_risk} 条")
        except Exception:                                 # noqa: BLE001
            add("C6", "风控事件(仅报告)", True, "（本版无 risk_events 时间列，跳过）")

        # C8 持仓在白名单外（2026-10-27 加；老板口径 = **只报不拦**）
        try:
            add("C8", "持仓在白名单外", *_check_position_in_whitelist(con, sd))
        except Exception as e:                            # noqa: BLE001
            add("C8", "持仓在白名单外", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")
    finally:
        con.close()

    ok = all(c["ok"] for c in out)
    return {"ok": ok, "checks": out, "state_dir": str(sd), "ledger": str(lp),
            "now": _iso(now)}


def _c7_lookback() -> int:
    """C7 回看多少轮（缺省 30 轮 ≈ 30 分钟@60s 调度）。"""
    try:
        return max(1, int(os.environ.get("ADATA_SELFCHECK_C7_LOOKBACK") or 30))
    except ValueError:
        return 30


def _check_signal_no_fill(state_dir: Path, *, lookback: int = 30) -> tuple[bool, str]:
    """C7：最近 `lookback` 轮里**计划层想下单（`planned>0`）却一单没落**（且 exec 开着）⇒ 红。

    ## 这条判的是哪类病（老板 2026-10-27 令）

    「策略算出目标 → 引擎却什么都没做 → 日志全绿」是**本项目反复踩的静默失败**：
    10-24 那笔到期平仓连错 96 次（日志只显示 `expiry None → None`）、
    以及更早的"信号出了但风控全拒"。C1~C6 都抓不到这类 —— 它们只看基础设施，
    不看"**业务结果**"。

    数据源 = `<state>/magic_rounds.jsonl`（`magic.py` 每轮落一条明细；
    台账 `runs` 按天去重，回答不了这个问题）。

    ## 🔴 判红口径（2026-10-31 改，老板批准；与 DEF-20261031-02 同批）

    旧口径是 `targets > 0 且 placed == 0` ⇒ **健康稳态下必然常红**（狼来了）：
    `targets` = `map_targets()` 返回的字典长度，而策略对 `signal=0` 也写 `0.0`
    ⇒ 它**恒等于 40**（"策略有话要说"≠"本轮要下单"）；而持仓已在目标附近时
    `plan_orders` 只产出 `skip(within_deadband)`，本轮本来就无单可下。
    实测 2026-10-31T07:52:16 轮：`targets=40 / planned=0 / placed=0 / rejected=0 / skipped=40`。

    新口径（真正的静默失败形态 = **计划层想下、执行层没落**）：

      ① 判红：`planned > 0` 且 `placed == 0` 且 `exec_on` 且非 `dry`；
      ② **旧格式轮次**（明细里没有 `planned` 键）⇒ **跳过**：既不判红，也不计入"已落单"；
      ③ **最新一个交易轮次**（`targets>0` / `exec_on` / 非 dry）若缺 `planned` 键 ⇒ **判红**
         （「明细缺 planned 字段 ⇒ 无法判定」，**防写出方静默回退**）。
         ⚠️ 不要"缺字段一律判红"——那会让旧明细把 C7 空红一整个窗口（~2.5 小时）。
      ④ `rejected` / `failed` 只用于**说清原因**，不参与判定（目标是"没落地"这件事本身）。
    """
    path = state_dir / "magic_rounds.jsonl"
    if not path.exists():
        # 文件不存在：如果根本没跑过 magic 引擎（无 magic_last_bar），这不算错；
        # 跑了却没有明细 ⇒ 无法判定 ⇒ **报红**（判据缺失不许静默放过）。
        if not (state_dir / "magic_last_bar").exists():
            return True, "未启用 magic 引擎（无 magic_rounds.jsonl / magic_last_bar）"
        return False, "magic 引擎在跑但缺 magic_rounds.jsonl ⇒ 无法判定（不许静默放过）"
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        recs = [json.loads(ln) for ln in lines[-lookback:]]
    except Exception as e:                                # noqa: BLE001
        return False, f"magic_rounds.jsonl 读不懂：{type(e).__name__}: {str(e)[:60]}"

    def _is_trading_round(r: dict) -> bool:
        """会真下单的轮次（有目标 + exec 开着 + 非 dry）。"""
        return (int(r.get("targets") or 0) > 0 and bool(r.get("exec_on"))
                and not r.get("dry"))

    def _planned(r: dict) -> int | None:
        """本轮计划层想下几单；`None` = 旧格式（无 `planned` 键）或值不可解 ⇒ 无法判定。"""
        if "planned" not in r or r.get("planned") is None:
            return None
        try:
            return int(r["planned"])
        except (TypeError, ValueError):
            return None

    # ③ 最新一个**交易轮次**缺 planned ⇒ 判红（防写出方回退；旧明细不至于把整个窗口空红）
    latest_trading = next((r for r in reversed(recs) if _is_trading_round(r)), None)
    if latest_trading is not None and "planned" not in latest_trading:
        return False, (f"最新一轮交易明细 {latest_trading.get('ts')} **缺 planned 字段** ⇒ "
                       f"无法判定「计划下单」几笔（防写出方回退：确认部署版本含 "
                       f"magic.py 的 planned 字段）")

    bad: list[dict] = []
    n_planned_rounds = 0        # planned>0 的轮次数（"计划要下单"）
    n_placed_rounds = 0         # planned>0 且真的落单的轮次数
    n_old = 0                   # 旧格式（无 planned）跳过的轮次数
    for r in recs:
        if not _is_trading_round(r):
            continue
        p = _planned(r)
        if p is None:                 # ② 旧格式 ⇒ 跳过，不判红、不计入"已落单"
            n_old += 1
            continue
        if p <= 0:                    # 本轮计划层无事可做（持仓已在目标附近）⇒ 正常
            continue
        n_planned_rounds += 1
        if int(r.get("placed") or 0) > 0:
            n_placed_rounds += 1
        else:
            bad.append(r)

    if not bad:
        tail = f"，旧格式跳过 {n_old} 轮（无 planned 字段）" if n_old else ""
        return True, (f"最近 {len(recs)} 轮：计划下单 {n_planned_rounds} 轮 / 已落单 "
                      f"{n_placed_rounds} 轮{tail}" if recs else "无明细")
    r = bad[-1]
    # 拒单原因码（DEF-20261031-02 起 `magic_rounds.jsonl` 里有）—— 让"为什么没下单"一眼可见，
    # 不必再兜 selfcheck → rounds → risk_events 三步。
    codes = r.get("rejected_codes") or {}
    why = "、".join(f"{k}×{v}" for k, v in list(codes.items())[:4]) if codes else "旧版明细无 code"
    return False, (f"最近 {len(recs)} 轮里有 {len(bad)} 轮「计划下单但 0 落单」"
                   f"（最近一次 {r.get('ts')}：planned={r.get('planned')}、placed=0、"
                   f"rejected={r.get('rejected')}[{why}]、failed={r.get('failed')}）")


def _check_bars_cache(state_dir: Path) -> tuple[bool, str]:
    """C9：策略窗口够不够（`bars_cache.stats()` 的 `ok`）。

    为什么单独一条判据：`limit` 调到天上也不够 60 个 4h 桶（DEF-20261027-14），
    而窗口不够时策略**照常算、照常出目标**，只是口径与回测不同 —— C1~C7 全绿也抓不到。
    缓存覆盖不足时引擎会 fail-closed 不交易；这里再判一次，是为了让"**不交易的原因**"可追溯。

    🔴 **2026-10-28 P2.5**：判据跟着**活跃策略的周期**走（原先写死 5m/4h 桶 ⇒ 4h/1d 策略
    永远判红、5m 的判据也被套到别的周期上）。取不到 spec 时退回 5m/layer_event 并在叙述里说明。
    """
    from . import bars_cache                                  # noqa: PLC0415

    iv, bucket, warm, why = "5m", True, None, "解不出策略 ⇒ 按 5m/layer_event 口径判"
    try:
        from .intraday import load_spec                        # noqa: PLC0415

        spec = load_spec(None)
        iv = str(spec.get("interval") or "5m")
        bucket = spec.get("mode") == "layer_event"
        warm = spec.get("warmup_bars")
        why = f"策略 {spec.get('name')}｜{iv}"
    except Exception as e:                                    # noqa: BLE001
        why = f"{why}（{type(e).__name__}: {str(e)[:60]}）"
    s = bars_cache.stats(state_dir=state_dir, interval=iv, bucket_4h=bucket, warmup_bars=warm)
    ok = bool(s.get("ok"))
    cov = (f"4h 桶 中位 {s.get('buckets_4h_median')} / 最小 {s.get('buckets_4h_min')}"
           f"（需 ≥ {bars_cache.MIN_BUCKETS_4H}）" if s.get("criterion", "").startswith("完整")
           else f"bar 根数 最小 {s.get('bars_min')}（需 ≥ {s.get('need_bars')}）")
    return ok, (f"{why}｜{cov} · 水位落后 {s.get('lag_bars')} 根"
                f"（需 ≤ {bars_cache.MAX_LAG_BARS}）· {s.get('symbols')} 只 · "
                f"{str(s.get('detail') or '')[:120]}")


def _check_position_in_whitelist(con, state_dir: Path, *, recent_min: int = 30) -> tuple[bool, str]:
    """C8：最近 `recent_min` 分钟内的持仓快照里 `amt≠0` 的标的，是否都在
    `<state>/liquidity.json` 的白名单内。

    背景（DEF-20261027-13）：`risk.evaluate()` 的**减仓单也要过白名单**（设计意图：池算错了
    宁可人工介入）。因此标的掉出白名单 = **平仓单会被 `R_SYMBOL` 拒**，属于"可能卡仓"。
    老板 2026-10-27 口径：**不放开拦截，但必须提前报警** ⇒ 本判据只报不拦（不改任何 gate）。

    🔴 **为什么只看"最近 N 分钟"的快照**（2026-10-27 部署后实测到的假阳性）：
    `positions` 表**只在有仓时写行**（`magic` 用 `[p for p in positions if amt≠0]`）⇒
    持仓平掉之后**不会**再写一行"0 仓"，表里最后一行永远是"上一笔持仓"。
    原实现取 `max(ts)` 全表 ⇒ 会把**已经平掉 40 小时**的 COMPUSDT 当成当前持仓，
    报"C8 红/或持仓 1 只"（实测 2026-10-27T11:12：快照 10-25T18:05，滞后 2467 分钟）。
    现在：只认 `now - recent_min` 内的快照；没有 ⇒ **视为无仓**（口径写进 detail，可追溯）。
    """
    liq_file = state_dir / "liquidity.json"
    try:
        liq = json.loads(liq_file.read_text(encoding="utf-8"))
    except Exception as e:                                    # noqa: BLE001
        return False, (f"读不到 {liq_file.name}（{type(e).__name__}）⇒ 无法判定持仓是否可平"
                       "（不许静默放过）")
    allowed = set(liq.get("allowed") or [])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    since = (now - timedelta(minutes=int(recent_min))).strftime("%Y-%m-%dT%H:%M:%S")
    row = con.execute("SELECT max(ts) FROM positions").fetchone()
    ts_all = row[0] if row else None
    rows = con.execute(
        "SELECT symbol, amt FROM positions WHERE ts >= ? AND abs(amt) > 0", [since]).fetchall()
    tail = f"｜白名单 {len(allowed)} 只 source={liq.get('source')} floor={liq.get('floor')}"
    if not rows:
        return True, (f"近 {int(recent_min)} 分钟无持仓快照 ⇒ 视为无仓（快照只在有仓时写；"
                      f"表内最后快照 {ts_all}）{tail}")
    held = {str(s) for s, _ in rows}
    outside = sorted(held - allowed)
    ts_last = con.execute(
        "SELECT max(ts) FROM positions WHERE ts >= ?", [since]).fetchone()[0]
    if outside:
        return False, (f"持仓 {len(held)} 只里 {len(outside)} 只不在白名单 ⇒ 平仓单会被 R_SYMBOL 拒："
                       f"{outside[:5]}（快照 {ts_last}）{tail}")
    return True, f"持仓 {len(held)} 只均在白名单内（快照 {ts_last}）{tail}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.selfcheck",
                                 description="加密实盘运行体检（六条判据）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--state-dir", default=None)
    a = ap.parse_args(argv)
    res = check(Path(a.state_dir) if a.state_dir else None)
    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False))
    else:
        print(f"=== 加密实盘运行体检 @ {res['now']} ===")
        for c in res["checks"]:
            mark = "✓" if c["ok"] else "✗"
            print(f" {mark} {c['id']} {c['name']:16s} {c['detail']}")
        print("---")
        print("结论：" + ("全部通过 ✅" if res["ok"] else "有判据变红 ❌"))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
