#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""定时卡**投递级执行台账**：投递 ≠ 执行，别再让"已投递"冒充"跑过了"。

为什么有它（`DEF-20261120-07`，2026-12-01）：
    2026-11-19 10:00 的定时卡「数据层早晨批次检查」**投递成功**
    （`schedule.json` 的 `lastDelivery.targetSessionId` 有值），但那个会话
    **用户轮 6 / 助手轮 0**、轨迹 0 字节 ⇒ 整轮静默消失；台账上"已投递"看起来像"跑过了"，
    直到次日 02:10 的体检 ⑩c / 门禁「会话异常」Z1 才发现（晚 23 小时）。
    `lastDelivery` 只证明"投出去了"，**不证明"有人接"**。

本工具（**只读判定 + 落台账**，不碰 schedule 卡、不改任何卡内容）：
    · 读 `~\.dsh\storages\schedule.json` 的 `lastDelivery` / `deliveryHistory.records`；
    · 对每条投递，用**会话归档**判：投递后 grace 分钟内助手轮是否 ≥1、是否真跑过工具；
    · 结论分三档：`executed`（有助手回合）/ `pending`（还没到判定时刻）/ **`zero_response`**（已过窗口仍零回应）；
    · `zero_response` 追加进 `_state\定时卡\执行台账.jsonl`（去重键 `messageId`），并 rc=1、
      打印一行「⓪ 投递未执行：<卡>@<槽位>｜target=<会话>｜助手轮 0｜已过 N 分钟」供 02:40/03:00 首屏引用。

🔴 **本工具不做"自动重投"**（`DEF-20261120-07` ①）：重投要由 **DSH schedule 运行时**在投递层触发
（`~\.dsh\` 的 `schedule.json` 归运行时所有，脚本直接改它 = 抢运行时的写权）。本工具给的是
**可判红的检测 + 台账 + 升级入口**；重投开关的归属见单内 note。

跑法
====
    %PY% scripts\v2\质检\定时卡执行台账.py                 # 人读（最近 7 天，宽限 10 分钟）
    %PY% scripts\v2\质检\定时卡执行台账.py --json
    %PY% scripts\v2\质检\定时卡执行台账.py --days 3 --grace-min 10
    %PY% scripts\v2\质检\定时卡执行台账.py --self-test      # 5 例（含反向控制）
    %PY% scripts\v2\质检\定时卡执行台账.py --ledger         # 只读台账

退出码：0 全部 executed/pending / 1 有 zero_response / 2 用法错
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from 路径 import ROOT                                            # noqa: E402
from _common import emit_verdict                                 # noqa: E402

COMMAND = "定时卡执行台账"
SCHEDULE = Path.home() / ".dsh" / "storages" / "schedule.json"
LEDGER = ROOT / "_state" / "定时卡" / "执行台账.jsonl"
DEFAULT_DAYS = 7
DEFAULT_GRACE_MIN = 10


def _parse_iso(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def load_deliveries(path: Path | None = None) -> list[dict]:
    """`schedule.json` → 投递记录列表（**只读**；坏条目跳过不猜）。

    每卡两个来源：`lastDelivery`（最近一次）与 `deliveryHistory.records`（历史）；
    两者按 `messageId` 去重。字段：`card/title/scheduledAt/deliveredAt/messageId/sessionId/status`。
    """
    p = Path(path or SCHEDULE)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[dict] = []
    seen: set = set()

    def _add(card: str, title: str, status: str, rec: dict) -> None:
        if not isinstance(rec, dict):
            return
        mid = rec.get("messageId")
        if not mid or mid in seen:
            return
        seen.add(mid)
        out.append({"card": card, "title": title, "card_status": status,
                    "scheduledAt": rec.get("scheduledAt"),
                    "deliveredAt": rec.get("deliveredAt") or "",
                    "messageId": mid,
                    "sessionId": rec.get("targetSessionId") or ""})

    tasks = ((doc.get("tables") or {}).get("tasks") or {})
    for card, item in tasks.items():
        if not isinstance(item, dict):
            continue
        rec = item.get("record") or {}
        title = rec.get("title") or ""
        status = item.get("status") or ""
        _add(card, title, status, item.get("lastDelivery") or {})
        for r in ((item.get("deliveryHistory") or {}).get("records") or []):
            _add(card, title, status, r)
    return out


def judge(deliveries: list[dict], sessions: dict, *, now: float | None = None,
          grace_min: int = DEFAULT_GRACE_MIN, days: int = DEFAULT_DAYS,
          detect: bool = True) -> dict:
    """纯判定：→ `{rows, fails, zero}`（`detect=False` 是反向控制化身）。

    `sessions` = `{sid: {"u": 用户轮, "a": 助手轮, "traj_bytes": 轨迹字节, ...}}`；
    口径与 `会话异常体检.scan()` 一致（**复用同一扫描**，不另写一套）。
    """
    ts_now = time.time() if now is None else now
    since = ts_now - days * 86400
    rows, zero = [], []
    for d in deliveries:
        delivered = _parse_iso(d.get("deliveredAt"))
        if delivered is None:
            rows.append(dict(d, verdict="unknown", why="deliveredAt 缺失/不可解析"))
            continue
        if delivered.timestamp() < since:
            continue
        age_min = (ts_now - delivered.timestamp()) / 60.0
        sess = sessions.get(str(d.get("sessionId") or "").replace("session-", "")) \
            or sessions.get(str(d.get("sessionId") or "")) or {}
        a = int(sess.get("a") or 0)
        traj = int(sess.get("traj_bytes") or 0)
        row = dict(d, age_min=round(age_min, 1), assistant_turns=a, traj_bytes=traj)
        if a >= 1:
            row.update(verdict="executed", why="投递后已有助手回合")
        elif age_min < grace_min:
            row.update(verdict="pending", why="未到判定窗口（%d 分钟）" % grace_min)
        elif not detect:
            row.update(verdict="pending", why="检测已关闭（反向控制）")
        else:
            row.update(verdict="zero_response",
                       why="投递后已过 %d 分钟仍零助手回合（轨迹 %d 字节）⇒ 投出去没人接"
                           % (grace_min, traj))
            zero.append(row)
        rows.append(row)
    fails = ["⓪ 投递未执行：%s @ %s｜target=%s｜助手轮 0｜已过 %.0f 分钟"
             % (r.get("title") or r.get("card") or "?", r.get("scheduledAt") or "?",
                r.get("sessionId") or "?", r.get("age_min") or 0.0) for r in zero]
    return {"rows": rows, "zero": zero, "fails": fails}


def record(zero: list[dict], path: Path | None = None, *, now: float | None = None) -> dict:
    """把 zero_response 追加进台账（去重键 `messageId`；写失败 fail-soft 但不改 rc）。"""
    p = Path(path or LEDGER)
    out = {"added": 0, "skipped": 0, "path": str(p), "error": ""}
    if not zero:
        return out
    seen: set = set()
    try:
        if p.exists():
            with p.open(encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        o = json.loads(ln)
                    except Exception:                            # noqa: BLE001
                        continue
                    if isinstance(o, dict) and o.get("messageId"):
                        seen.add(o["messageId"])
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.fromtimestamp(time.time() if now is None else now).isoformat(timespec="seconds")
        rows = []
        for r in zero:
            if r.get("messageId") in seen:
                out["skipped"] += 1
                continue
            seen.add(r.get("messageId"))
            rows.append({"kind": "delivery_zero_response", "status": "failed",
                         "card": r.get("card"), "title": r.get("title"),
                         "scheduledAt": r.get("scheduledAt"), "deliveredAt": r.get("deliveredAt"),
                         "messageId": r.get("messageId"), "sessionId": r.get("sessionId"),
                         "assistant_turns": r.get("assistant_turns"),
                         "traj_bytes": r.get("traj_bytes"), "recorded_at": ts})
        if rows:
            with p.open("a", encoding="utf-8") as fh:
                for o in rows:
                    fh.write(json.dumps(o, ensure_ascii=False) + "\n")
        out["added"] = len(rows)
    except OSError as e:                                     # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def print_ledger(n: int = 10, *, as_json: bool = False) -> int:
    p = LEDGER
    rows: list = []
    try:
        if p.exists():
            with p.open(encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        o = json.loads(ln)
                    except Exception:                            # noqa: BLE001
                        continue
                    if isinstance(o, dict) and o.get("messageId"):
                        rows.append(o)
    except OSError as e:                                     # noqa: BLE001
        print(f"✗ 读不了台账：{e}", file=sys.stderr)
        return 1
    tail = rows[-n:]
    if as_json:
        emit_verdict(COMMAND, "PASS",
                     extra={"path": str(p), "total": len(rows), "tail": tail})
        return 0
    print(f"[{COMMAND}] 台账 {len(rows)} 条 → {p}")
    for o in tail:
        print(f"  {o.get('deliveredAt') or '?'}｜{o.get('title') or o.get('card')}"
              f"｜target={o.get('sessionId')}｜助手轮 {o.get('assistant_turns')}")
    if not rows:
        print("  （空：还没有任何投递被判定为「投出去没人接」）")
    return 0


def self_test() -> int:
    cases: list[tuple[str, bool]] = []

    def ck(name: str, ok: bool) -> None:
        cases.append((name, bool(ok)))

    base = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)     # = 10:00 +08:00
    now = base.timestamp() + 3600.0                            # 投递后 60 分钟

    def deliv(mid: str, sid: str, minutes_after: float = 0.0) -> dict:
        t = base + timedelta(minutes=minutes_after)
        return {"card": "schedule-x", "title": "数据层早晨批次检查（开发轮）",
                "scheduledAt": base.isoformat(), "deliveredAt": t.isoformat(),
                "messageId": mid, "sessionId": sid}

    # ① 投递后零助手回合且过窗口 ⇒ zero_response
    j = judge([deliv("m1", "session-aaa")], {"aaa": {"a": 0, "traj_bytes": 0}},
              now=now, grace_min=10)
    ck("① 投递成功但零助手回合（过 10 分钟窗口）⇒ 判 zero_response 并给出 fail 行",
       len(j["zero"]) == 1 and j["rows"][0]["verdict"] == "zero_response"
       and any("投递未执行" in f for f in j["fails"]))
    # ② 正常会话（有助手回合）⇒ executed，不得误报（反向控制）
    j = judge([deliv("m2", "session-bbb")], {"bbb": {"a": 3, "traj_bytes": 900}},
              now=now, grace_min=10)
    ck("② 有助手回合 ⇒ executed，不得误报（反向控制）",
       not j["zero"] and j["rows"][0]["verdict"] == "executed")
    # ③ 未到窗口 ⇒ pending（防误报）：投递发生在 now-9.5 分钟（now = base+60）
    j = judge([deliv("m3", "session-ccc", 50.5)], {"ccc": {"a": 0, "traj_bytes": 0}},
              now=now, grace_min=10)
    ck("③ 未到 10 分钟窗口 ⇒ pending，不判红（防在飞误报）",
       not j["zero"] and j["rows"][0]["verdict"] == "pending")
    # ④ 反向控制：关掉检测 ⇒ 同一夹具不报（证明 ① 不是恒真）
    j = judge([deliv("m1", "session-aaa")], {"aaa": {"a": 0, "traj_bytes": 0}},
              now=now, grace_min=10, detect=False)
    ck("④ 关掉检测 ⇒ 同夹具不再判 zero_response（① 不是恒真）",
       not j["zero"] and not j["fails"])

    # ⑤ 台账幂等（同一 messageId 只记一条）+ 写失败不改判红
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "l.jsonl"
        z = judge([deliv("m9", "session-ddd")], {"ddd": {"a": 0, "traj_bytes": 0}},
                  now=now, grace_min=10)["zero"]
        r1 = record(z, path=lp)
        r2 = record(z, path=lp)
        n = len(lp.read_text(encoding="utf-8").splitlines())
        ck("⑤ 台账幂等（重复判只记一条）+ 记录含 key 字段",
           r1["added"] == 1 and r2["added"] == 0 and r2["skipped"] == 1 and n == 1
           and '"kind": "delivery_zero_response"' in lp.read_text(encoding="utf-8"))

    ok = sum(1 for _, p in cases if p)
    print(f"【{COMMAND} 自检】{len(cases)} 例")
    for name, passed in cases:
        print(("  ✓ " if passed else "  ✗ ") + name)
    print(f"自检：{ok}/{len(cases)} 通过")
    return 0 if ok == len(cases) else 1


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(add_help=True, prog=f"{COMMAND}.py")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--grace-min", type=int, default=DEFAULT_GRACE_MIN)
    ap.add_argument("--no-detect", action="store_true")
    ap.add_argument("--ledger", action="store_true")
    ap.add_argument("--tail", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--schedule", default="")
    ap.add_argument("--ledger-path", dest="ledger_path", default="")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.ledger:
        return print_ledger(a.tail, as_json=bool(a.json))
    if a.days < 1:
        print("bad_args: --days 必须 ≥1", file=sys.stderr)
        return 2
    if a.grace_min < 1:
        print("bad_args: --grace-min 必须 ≥1", file=sys.stderr)
        return 2

    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    mon = importlib.import_module("会话异常体检")       # 复用同一套会话扫描口径
    facts = mon.scan(ROOT)
    sessions = {}
    for r in facts.get("rows") or []:
        sid = str(r.get("sid") or "")
        sessions[sid] = {"u": r.get("u"), "a": r.get("a"),
                         "traj_bytes": r.get("traj_bytes")}
    deliveries = load_deliveries(Path(a.schedule) if a.schedule else None)
    res = judge(deliveries, sessions, grace_min=a.grace_min, days=a.days,
                detect=not a.no_detect)
    rec = record(res["zero"], Path(a.ledger_path) if a.ledger_path else None)
    if rec.get("error"):
        print(f"  ⚠ 台账写入异常（不改变判红）：{rec['error']}", file=sys.stderr)

    if a.json:
        emit_verdict(COMMAND, "FAIL" if res["fails"] else "PASS",
                     extra={"fails": res["fails"],
                            "rows": [{k: r.get(k) for k in
                                      ("card", "title", "scheduledAt", "deliveredAt",
                                       "sessionId", "verdict", "why", "assistant_turns",
                                       "traj_bytes", "age_min")} for r in res["rows"]],
                            "zero": len(res["zero"]), "ledger": rec})
        return 0 if not res["fails"] else 1

    print(f"[{COMMAND}] 投递 {len(res['rows'])} 条（最近 {a.days} 天，宽限 {a.grace_min} 分钟）")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    cnt: dict = {}
    for r in res["rows"]:
        cnt[r.get("verdict")] = cnt.get(r.get("verdict"), 0) + 1
    print("  分布：" + " · ".join(f"{k} {v}" for k, v in sorted(cnt.items())))
    if rec["added"] or rec["skipped"]:
        print(f"  台账：新增 {rec['added']} 条 / 已存在 {rec['skipped']} 条 → {rec['path']}")
    return 0 if not res["fails"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
