# -*- coding: utf-8 -*-
r"""selfcheck.py —— 加密实盘的**运行体检**（一条命令回答"策略在服务器上正确运行吗"）。

跑法（容器内）：`python -m live_crypto.selfcheck`
    容器外：`远端部署.py ssh -- 'docker exec adata-crypto python -m live_crypto.selfcheck'`

## 为什么要有它（2026-10-25 老板令「你先去确定一下策略正在服务器正确运行」）

原来判断"在不在跑"只能手工翻日志，而**"在跑"不等于"正确运行"**：
2026-10-24 那次事故里，容器 `healthy`、日志每 5 分钟一行、对账零异常 ——
但**到期平仓连续失败 96 次**，仓位挂了一整天。手工看日志根本看不出来。

## 六条判据（每条都能单独变红）

| 判据 | 查什么 | 红了说明 |
|:--|:--|:--|
| **C1 心跳** | 台账 `equity` 最近两条间隔 ≤ 90s | 调度器停了 / 卡死 |
| **C2 bar 新鲜** | `intraday_last_bar` 距现在 ≤ 8 分钟（5m bar + 容差） | bar 不推进 = 引擎没在算 |
| **C3 对账** | `reconcile.json` 的 `zero_anomaly` | 账对不上 |
| **C4 卡仓** | 没有 `status='open'` 且已过 `planned_exit_ms + 2根` 的事件 | **到期了没平掉**（10-24 事故正是这个） |
| **C5 下单失败** | 最近 24h `orders.status='ERROR'` 计数 | 下单被拒在反复重试 |
| **C6 风控事件** | 最近 24h `risk_events` 计数（只报告不判红） | 有单被风控挡住 |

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

    # ── C3 对账 ──
    rec_file = sd / "reconcile.json"
    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        add("C3", "对账", bool(rec.get("zero_anomaly")),
            f"verdict={rec.get('verdict')} n={rec.get('n_anomalies')} ts={rec.get('ts')}")
    except Exception as e:                                # noqa: BLE001
        add("C3", "对账", False, f"读不到 {rec_file}：{type(e).__name__}: {e}")

    # ── 台账相关 C1 / C4 / C5 / C6 ──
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
    finally:
        con.close()

    ok = all(c["ok"] for c in out)
    return {"ok": ok, "checks": out, "state_dir": str(sd), "ledger": str(lp),
            "now": _iso(now)}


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
