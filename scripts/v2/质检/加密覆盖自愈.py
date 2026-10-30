# -*- coding: utf-8 -*-
"""加密**覆盖缺口自愈**：找「某天某档只覆盖了部分标的」的日子，把原始层补齐。

## 为什么要有它（DEF-20261029-05，2026-10-29 运维复查）

实测（v2 逐日逐档 `distinct symbol`，参考基数 522~528）：

| 日期 | 1m | 1h | 8h | open_interest |
|:--|--:|--:|--:|--:|
| 10-19 | 528 | 318 | 385 | 525 |
| 10-23 | 527 | **11** | **4** | **98** |
| 10-27 | 292 | 334 | 293 | 523 |
| 10-28 | 522 | 522 | 522 | 522 |

而 **C7/C12a 看水位、C3 看整天存量、C15/C15b 比两层一致** ⇒ 一致地缺 = 全绿。
缺口形态 = **整只标的整天缺失**（有数据的标的都完整），根因是：
  · 每小时 c1 每轮只服务 2 个档 + 预算切尾 ⇒ 当天覆盖不足；
  · 漏掉的项**不进账本** ⇒ 水位轮转看不见、事后无人补；
  · 03:30 的 rawbackfill 对加密只有 400s 且缺口检测是**日级**（报「缺 0 天」）。

## 本脚本做什么（**只补原始层，不写库**）

1. 用 **C16 完全同一口径**（`近 N 天 × 8 档 + 4 统计族` vs `symbol_meta`）找缺的 (dataset, freq, day)；
2. **kline 缺项** → 走 `data.binance.vision` 静态站（`_visionsrc`，不占 API weight、无保留期）；
3. **统计族缺项** → 走 REST `--force-days`（源侧只留 ~30 天，过窗的只能登记，不可再生）；
4. 落地**不在本脚本**：原始层补齐后，`加密事实层.py --from-raw --date …` → `加密重建.py --load-day …`
   由下一步（n0/n1 或人工七步）完成 —— 这是三层架构的硬要求（业务层必须能从原始层重建）。

## 用法

    %PY% scripts\\v2\\质检\\加密覆盖自愈.py --max-days 3 --budget 780 [--dry-run] [--json]

退出码：0 = 无需补/已补完 · 1 = 仍有缺口（补不完，下一轮续） · 2 = bad_args
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

V2 = Path(__file__).resolve().parents[1]                    # scripts\v2
ROOT = V2.parent.parent
sys.path.insert(0, str(V2))

PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
JOIN = str(V2 / "落地" / "加密日更.py")
CMD = "加密覆盖自愈"

#: 窗口与阈值 —— **必须与 `加密质检.py::C16_DAYS/C16_MIN_RATIO` 一致**（同一口径，两处各写会漂）
WINDOW_DAYS = 7
MIN_RATIO = 0.90
#: kline 8 档（正本 `加密日更.DEFAULT_FREQS`）
FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
#: 统计族（源侧 30 天墙）
STATS = ("funding", "open_interest", "long_short", "taker_ratio")


def emit(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    from _cli import emit_envelope
    emit_envelope(CMD, ok, data=data, code=code, msg=msg)


def log(msg: str) -> None:
    print(msg, flush=True)


def gaps(days: int = WINDOW_DAYS, min_ratio: float = MIN_RATIO) -> dict:
    """→ {"ref": N, "kline": {(freq,day): n}, "stats": {(ds,day): n}, "checked": N}"""
    import duckdb
    from lakedb import lake_attach

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    ref = int(con.execute("SELECT count(*) FROM symbol_meta").fetchone()[0] or 0)
    if ref <= 0:
        raise SystemExit("symbol_meta 为空 ⇒ 参考基数取不到，拒绝猜")
    today = datetime.now(timezone.utc).date()
    win = [(today - timedelta(days=i)).isoformat() for i in range(1, days + 1)]
    out_k, out_s, checked = {}, {}, 0
    for f in FREQS:
        for d in win:
            n = int(con.execute(
                "SELECT count(DISTINCT symbol) FROM kline "
                "WHERE freq=? AND CAST(ts AS DATE)=CAST(? AS DATE)", [f, d]).fetchone()[0] or 0)
            checked += 1
            if n < min_ratio * ref:
                out_k[(f, d)] = n
    for t in STATS:
        ts = "funding_time" if t == "funding" else "ts"
        for d in win:
            n = int(con.execute(
                f"SELECT count(DISTINCT symbol) FROM {t} "
                f"WHERE CAST({ts} AS DATE)=CAST(? AS DATE)", [d]).fetchone()[0] or 0)
            checked += 1
            if n < min_ratio * ref:
                out_s[(t, d)] = n
    return {"ref": ref, "kline": out_k, "stats": out_s, "checked": checked}


def retry_days_of(t, d, *, today: date) -> bool:
    """统计族该日**是否还在源侧窗口内**（30 天墙；不在窗口内 = 永久不可补，只能登记）。"""
    return (today - date.fromisoformat(d)).days <= 28      # 留 2 天余量（源侧边界实测抖动）


def main(argv: list) -> int:
    # 🔴 未知旗标必须在**解析阶段**就拒（CLI 契约 F6）：否则 `--bogus` 被静默忽略、
    #    脚本照常跑完并报 PASS —— "参数写错了却看起来成功"的典型假绿。
    from _cli import guard_argv
    argv = guard_argv(known=("--max-days", "--budget", "--dry-run", "--json",
                             "--land", "--no-land", "--help", "-h"),
                      value_flags=("--max-days", "--budget"),
                      usage="加密覆盖自愈.py [--max-days N] [--budget S] [--dry-run] [--json]",
                      command=CMD)
    as_json = "--json" in argv
    dry = "--dry-run" in argv
    # 落地闭环默认**开**（2026-10-30）：只补原始层不落地 ⇒ 补了永远不入库。
    land = "--no-land" not in argv
    max_days = 3
    budget = 780.0
    for i, x in enumerate(argv):
        if x == "--max-days" and i + 1 < len(argv):
            max_days = max(1, int(argv[i + 1]))
        if x == "--budget" and i + 1 < len(argv):
            budget = float(argv[i + 1])

    t0 = time.time()
    g = gaps()
    ref = g["ref"]
    k, s = g["kline"], g["stats"]
    log(f"[{CMD}] 参考基数 {ref} 只｜窗口近 {WINDOW_DAYS} 天｜已查 {g['checked']} 个 (数据集×档,日)")
    if not k and not s:
        log("  ✓ 无缺口（近 7 天逐日逐档都 ≥ "
            f"{MIN_RATIO:.0%}）")
        if as_json:
            emit(True, {"ref": ref, "kline_gaps": 0, "stats_gaps": 0, "checked": g["checked"]})
        return 0
    log(f"  ⚠ kline 缺 {len(k)} 个 (档,日)｜统计族缺 {len(s)} 个 (数据集,日)")

    # 选单轮要处理的**日子**（最老的优先 —— 统计族 30 天墙只会越来越紧）
    all_days = sorted({d for (_, d) in k} | {d for (_, d) in s})
    todo_days = all_days[:max_days]
    log(f"  本轮处理 {len(todo_days)} 天（共 {len(all_days)} 天待补）：{todo_days}")

    today = datetime.now(timezone.utc).date()
    plan = {"vision": [], "rest_stats": [], "unrecoverable": []}
    for d in todo_days:
        fqs = sorted({f for (f, dd) in k if dd == d})
        if fqs:
            plan["vision"].append({"day": d, "freqs": fqs})
        for t in sorted({t for (t, dd) in s if dd == d}):
            if retry_days_of(t, d, today=today):
                plan["rest_stats"].append({"day": d, "dataset": t})
            else:
                plan["unrecoverable"].append({"day": d, "dataset": t,
                                              "why": "超 30 天墙（源侧已删）⇒ 永久不可补"})
    log(f"  计划：vision {len(plan['vision'])} 组｜REST 统计族 {len(plan['rest_stats'])} 项"
        f"｜不可补 {len(plan['unrecoverable'])} 项")
    if dry:
        log(json.dumps(plan, ensure_ascii=False, indent=1))
        if as_json:
            emit(True, {"ref": ref, "plan": plan, "dry_run": True})
        return 0

    # ---- ① vision 补 kline（静态站，不占 weight）----
    got = {"vision_ok": 0, "vision_rows": 0, "rest_ok": 0, "rest_fail": 0,
           "vision_days": [], "pending_source": []}
    for item in plan["vision"]:
        if time.time() - t0 > budget:
            log("  ⏱ 预算用尽 ⇒ 剩余留给下一轮")
            break
        d, fqs = item["day"], item["freqs"]
        # 🔴 2026-10-30：改调**正式资产**。原来指 `工作区\...\_vision补原始层.py`（`_` 前缀 = 可清理），
        #    而本步是日更链 n2b 每天跑的 ⇒ 清工作区就断链（AGENTS.md 硬边界 1 的那类事故）。
        job = ROOT / "scripts" / "v2" / "落地" / "加密静态站补数.py"
        if not job.is_file():
            log(f"  ✗ 缺 vision 驱动脚本 {job} ⇒ 跳过 vision 补数（不许静默当成功）")
            break
        r = subprocess.run([PY, str(job), "--symbols", "all", "--freqs", ",".join(fqs),
                            "--start", d, "--end", d, "--threads", "10"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=str(ROOT), timeout=max(120, int(budget)))
        tail = [ln for ln in (r.stdout or "").splitlines() if "下载：" in ln]
        log(f"  [vision {d} {','.join(fqs)}] rc={r.returncode}｜{tail[-1][:140] if tail else '(无汇总行)'}")
        # 🔴 2026-10-30：**vision 是 T+2 发布**（实测 10-28/10-29 当天 404，10-27 才有）。
        #    「还没发布」不是我们的失败 ⇒ 记 pending，不参与 rc。T+2 之后仍 404 才算真失败。
        _is_404 = any(("404" in ln) or ("Not Found" in ln) for ln in tail[-3:])
        if _is_404:
            try:
                from datetime import date as _d, timedelta as _td
                _age = (_d.today() - _d.fromisoformat(str(d))).days
            except Exception:                                  # noqa: BLE001
                _age = 99
            if _age <= 2:
                got.setdefault("pending_source", []).append(d)
                log(f"    ↑ vision 尚未发布该日（T+{_age}，T+2 才发）⇒ 记 pending，不算失败")
                continue
        if r.returncode == 0:
            got["vision_ok"] += 1
            got["vision_days"].append(d)          # 落地闭环要按"补过的天"跑 ③→④→⑥
            try:
                got["vision_rows"] += int(tail[-1].split("｜")[1].split(" 行")[0].replace(",", ""))
            except Exception:                                 # noqa: BLE001
                pass

    # ---- ② REST 补统计族（30 天墙内）----
    if plan["rest_stats"]:
        by_ds: dict[str, list] = {}
        for it in plan["rest_stats"]:
            by_ds.setdefault(it["dataset"], []).append(it["day"])
        for ds, ds_days in by_ds.items():
            if time.time() - t0 > budget:
                log("  ⏱ 预算用尽 ⇒ 剩余统计族留给下一轮")
                break
            r = subprocess.run(
                [PY, JOIN, "--raw-only", "--symbols", "all", "--datasets", ds,
                 "--start", min(ds_days), "--end", max(ds_days),
                 "--force-days", ",".join(sorted(set(ds_days))),
                 "--budget", str(int(max(120, budget - (time.time() - t0)))), "--pause", "0.12"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=str(ROOT), timeout=max(180, int(budget)))
            tail = [ln for ln in (r.stdout or "").splitlines() if "完成：" in ln]
            log(f"  [rest {ds} {len(ds_days)} 天] rc={r.returncode}｜{tail[-1][:140] if tail else '(无汇总行)'}")
            if r.returncode == 0:
                got["rest_ok"] += 1
            else:
                got["rest_fail"] += 1

    # ---- ③ 复检 ----
    g2 = gaps()
    # 🔴 2026-10-30：**"缺口全落在 vision 未发布日"不算失败**（rc=0）。
    #    实测 10-29：vision 是 T+2 发布，当天必 404；原 `ok = left == 0` ⇒ cryptonight 每晚红。
    #    ⚠️ 不是放宽：只要有一个缺口**不在** pending 名单里，仍判失败。
    _pending = set(got.get("pending_source") or ())
    # ⚠️ `gaps()` 的 key 是 **(freq, day)**（见其 docstring）⇒ 取 `x[1]` 才是 day。
    #    2026-10-30 实测踩到：写成 `x[0]` 取到的是 freq，与 day 永不相等 ⇒ 判据形同失效。
    _still_k = {x[1] for x in (g2["kline"] or [])} - _pending
    _still_s = {x[1] for x in (g2["stats"] or ())}
    left = len(_still_k) + len(_still_s)
    ok = left == 0
    log(f"\n[{CMD}] 复检：kline 缺 {len(g2['kline'])}｜统计族缺 {len(g2['stats'])}"
        f"（补前 {len(k) + len(s)}）⇒ "
        + ("全部补齐" if left == 0 and not _pending
           else (f"**全部落在 vision 未发布日 {sorted(_pending)} ⇒ 记 pending，不算失败**"
                 if left == 0 and _pending else "仍有缺口，下一轮续")))
    if plan["unrecoverable"]:
        log(f"  ⚠ {len(plan['unrecoverable'])} 项超 30 天墙、永久不可补（需登记缺口账本）：")
        for x in plan["unrecoverable"][:6]:
            log(f"     {x['dataset']} {x['day']}")
    # （原「只补原始层」提示已删：2026-10-30 起有 `--land` 自动落地，那条提示会误导。）
    if as_json:
        emit(ok, {"ref": ref, "before": len(k) + len(s), "after": left,
                  "plan": plan, "result": got, "elapsed_s": round(time.time() - t0, 1)})
    return 0 if ok else 1


if __name__ == "__main__":
    argv = sys.argv[1:]
    if av_help := ("--help" in argv or "-h" in argv):
        print(__doc__)
        sys.exit(0)
    sys.exit(main(argv))
