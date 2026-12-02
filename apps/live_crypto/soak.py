# -*- coding: utf-8 -*-
r"""soak.py —— **14 天对账晋级判据**（老板 2026-10-23 定：连续 14 天零异常才允许切实盘）。

## 这条判据要回答的问题

> 「跑了一段时间」这句话不构成发车条件。必须能机械回答：**过去 14 个 UTC 日，每天的对账是不是都零异常？**

## 判据（全部满足才 PASS）

| # | 判据 | 为什么 |
|:--|:--|:--|
| S1 | 覆盖 **≥ N 个不同 UTC 日**（缺省 14） | 少一天就是"没跑"，不能算 |
| S2 | 每个覆盖日**至少 1 次**对账 | 空日不算"零异常" |
| S3 | **每一天的最后一次**对账 `zero_anomaly = true` | 一天里最后一次是当日终态 |
| S4 | 覆盖窗口内**没有任何** `zero_anomaly = false` 的记录 | 中途错过一次就是真错过（不因为"后来又对了"而抹掉） |
| S5 | 覆盖窗口**连续**（无缺日）；`--allow-gap` 可放宽到"缺日 ≤ K" | 断档 3 天不能算"连续 14 天" |
| S6 | 每日至少一次 **exec 被打开过**（`runs` 表有非 dry-run 记录）—— 否则只是"只读监测" | 只读跑 14 天不等于"模拟盘跑过" |

> 🔴 **2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）**：S3/S4 读的是台账
> `reconcile.zero_anomaly`，而该字段**已改吃缺口账本**（异常"全部已登记且未过复核日"⇒ `true`）
> ⇒ **S3/S4 因此跟着变宽**：只有已登记缺口的那些日子，不再算"对账有异常"。
> 这是该口径变更的**第 6 个消费点**（前 5 个 = CLI rc / P4 / C3 / verdict+summary / 写台账），
> 不是 bug。要看"到底有几条异常"，读同一行的 `n_anomalies`（明细行照旧保留），
> 判"已登记缺口是否过期"由 `selfcheck` C13 独立负责（与本判据分工）。

## 口径细节

* **UTC 日**（加密域口径，与资金费 00/08/16 UTC 一致）；
* `--since` 可指定起点（缺省：从最早记录起）；
* 天数不足 14 时输出 `NOT_READY`（**不是失败**，是"还没到"）；
* 退出码：0 = READY（可切实盘）/ 1 = NOT_READY 或有异常 / 2 = 用法错误。

用法（容器内）：
    python -m live_crypto.soak --days 14 --json
本机（经控制面）：
    %PY% scripts\v2\远端实盘.py exec --role crypto -- python -m live_crypto.soak --days 14 --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or "/state")


def collect(ledger_path: Path) -> dict:
    """从台账读对账与运行记录（只读）。"""
    import duckdb

    if not ledger_path.exists():
        return {"error": f"台账不存在：{ledger_path}"}
    con = duckdb.connect(str(ledger_path), read_only=True)
    try:
        rec = con.execute(
            "SELECT ts, zero_anomaly, verdict, n_anomalies FROM reconcile ORDER BY ts").fetchall()
        runs = con.execute(
            "SELECT date, verdict, summary FROM runs ORDER BY ts").fetchall()
    finally:
        con.close()
    return {"reconcile": rec, "runs": runs}


def _summary_dry(summary) -> bool | None:
    """从 `runs.summary` 里读出「这一轮是不是只读轮」。`None` = 该行没这个字段（旧数据）。

    🔴 DEF-20261027-18 的同族（2026-10-27 修，B2）：S6 原先只拿 `runs.date` 判"这天有没有跑过"，
    而 `intraday` / `magic` 在 `ADATA_CRYPTO_EXEC=off` 时**照样写 runs 行**（`dry_run` 只进
    `summary` 文本）。结果：**14 天全是只读轮也能刷成 READY** —— 唯一的晋级硬门槛可以在
    完全不交易的条件下满足。现在按 `summary.dry_run` 判；缺字段的老行如实标 unknown（不冒充 exec）。
    """
    if summary is None:
        return None
    obj = summary
    if isinstance(summary, (str, bytes)):
        try:
            obj = json.loads(summary)
        except (ValueError, TypeError):
            return None
    if not isinstance(obj, dict):
        return None
    if "dry_run" in obj:
        return bool(obj.get("dry_run"))
    if "exec_on" in obj:
        return not bool(obj.get("exec_on"))
    return None


def judge(data: dict, days: int = 14, allow_gap: int = 0) -> dict:
    """**纯函数**判读（便于自测喂合成数据）。"""
    if data.get("error"):
        return {"ready": False, "status": "ERROR", "fails": [data["error"]], "days": {}}
    recs = data.get("reconcile") or []
    runs = data.get("runs") or []
    by_day: dict[str, list[tuple[bool, str | None]]] = {}
    for ts, zero, verdict, n_anom in recs:
        d = str(ts)[:10]
        by_day.setdefault(d, []).append((bool(zero), verdict))
    today = datetime.now(timezone.utc).date()
    # 🔴 窗口 = **最近 `days` 个已完成的 UTC 日**（到昨天为止；今天还没过完不算）。
    #    ⚠️ 2026-10-23 自测暴露：原实现"从最早记录起算"，台账只有 1 天时窗口长度是 0
    #    ⇒ 判据永远 NOT_READY（看起来像"还没到"，实际是窗口算错）。
    end = today - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    window = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    # "系统是否已跑满整个窗口"：最早记录日必须 ≤ 窗口起点，否则就是**还没跑够**（NOT_READY）
    span_ok = bool(by_day) and min(by_day) <= start.isoformat()

    fails: list[str] = []
    detail: dict[str, dict] = {}
    bad_days: list[str] = []
    missing: list[str] = []
    for day in window:
        rows = by_day.get(day) or []
        if not rows:
            missing.append(day)
            detail[day] = {"n": 0}
            continue
        last_zero, last_verdict = rows[-1]
        any_bad = any(not z for z, _ in rows)
        detail[day] = {"n": len(rows), "last_zero": last_zero,
                       "last_verdict": last_verdict, "any_bad": any_bad}
        if not last_zero or any_bad:
            bad_days.append(day)

    n_cov = len(window) - len(missing)
    if not span_ok:
        fails.append(f"S1 覆盖天数不足：台账最早记录 {min(by_day) if by_day else '无'}"
                     f" 晚于窗口起点 {start.isoformat()}（需要 {days} 天）")
    if missing and len(missing) > allow_gap:
        fails.append(f"S5 断档 {len(missing)} 天 > 允许 {allow_gap}：{missing[:5]}")
    if bad_days:
        fails.append(f"S3/S4 有异常的对账日 {len(bad_days)} 天：{bad_days[:5]}")

    # S6：每日至少一次"非只读"运行（runs 表的 date 是 UTC 紧凑日）
    # 🔴 2026-10-27（B2）：**必须读 `summary.dry_run`**，光看 date 会让"14 天全只读"也 READY。
    def _norm(s: str) -> str:
        return f"{s[:4]}-{s[4:6]}-{s[6:]}" if len(s) == 8 and s.isdigit() else s

    runs_by_day: dict[str, list] = {}
    for row in runs:
        if not row or not row[0]:
            continue
        runs_by_day.setdefault(_norm(str(row[0])), []).append(
            _summary_dry(row[2] if len(row) > 2 else None))
    no_exec: list[str] = []
    exec_unknown: list[str] = []
    for day in window:
        flags = runs_by_day.get(day) or []
        if not flags:
            # 有对账记录（说明引擎当天在跑）却一条 runs 都没有 ⇒ 同样归"没执行"
            if day in by_day:
                no_exec.append(day)
            continue                                  # 连对账都没有 = 缺日，归 S5
        if any(f is False for f in flags):
            continue                                  # 这天有真执行
        if any(f is True for f in flags):
            no_exec.append(day)                       # 全天只有只读轮 ⇒ 红
        else:
            exec_unknown.append(day)                  # 老数据没有该字段 ⇒ 不冒充 exec
    if no_exec:
        fails.append(f"S6 这些天只有只读监测、没有开过执行开关：{no_exec[:5]}")
    # 全是"说不清"（旧数据/写入方没升级）⇒ **不许**判 READY：S6 这条根本没被验证过。
    # 这跟"不适用=绿"是同一类病，所以宁可红，也不把"没判"当"判过"。
    if exec_unknown and not any(f is False for flags in runs_by_day.values() for f in flags
                                if f is not None):
        fails.append(f"S6 无法判定：{len(exec_unknown)} 天的 runs.summary 都没有 dry_run 字段"
                     f"（写入方未升级到记录执行开关状态）")

    ready = not fails
    # `NOT_READY` = "系统还没跑满窗口"（时间不够，不是问题）；窗口已满但判据红 = `BLOCKED`。
    # ⚠️ 缺日属于"跑了但断了"⇒ BLOCKED（2026-10-23 自测抓到：原实现把缺日算成 NOT_READY，
    #    那会让"断档 3 天"看起来像"还没到"，把真问题伪装成等待）。
    status = "READY" if ready else ("NOT_READY" if not span_ok else "BLOCKED")
    return {"ready": ready, "status": status, "fails": fails, "days": detail,
            "window": window, "covered": n_cov, "missing": missing,
            "bad_days": bad_days, "no_exec_days": no_exec,
            "exec_unknown_days": exec_unknown,
            "span_ok": span_ok,
            "n_reconcile_rows": len(recs), "n_run_rows": len(runs)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.soak",
                                 description="14 天对账晋级判据（连续 N 天 zero_anomaly）")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--allow-gap", type=int, default=0, help="允许缺日数（缺省 0 = 必须连续）")
    ap.add_argument("--state", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    st = Path(a.state) if a.state else _state()
    data = collect(st / "ledger.duckdb")
    res = judge(data, days=a.days, allow_gap=a.allow_gap)
    if a.json:
        print(json.dumps({"schema": 1, "days_required": a.days, **res}, ensure_ascii=False))
    else:
        print(f"=== 14 天晋级判据（要求 {a.days} 天 · 允许缺 {a.allow_gap} 天）===")
        print(f"状态：**{res['status']}**  覆盖 {res.get('covered')}/{a.days} 天  "
              f"对账记录 {res.get('n_reconcile_rows')} 条")
        for day, d in (res.get("days") or {}).items():
            mark = "✓" if d.get("last_zero") and not d.get("any_bad") else ("✗" if d.get("n") else "·")
            print(f"  {mark} {day}  对账 {d.get('n', 0)} 次  last={d.get('last_verdict')}")
        for f in res.get("fails") or []:
            print(f"  ✗ {f}")
        if res["ready"]:
            print("\n✓ READY —— 满足老板定的发车条件（可把 BINANCE_ENV 从 testnet 切成 live）")
    return 0 if res["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
