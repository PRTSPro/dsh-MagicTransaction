#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""夜间轮**心跳台账**：开工写 `started`、收尾写 `finished`、下一轮 `check` 报「上轮中断」。

为什么有它（`DEF-20261113-01`，2026-12-01）：
    2026-11-12 的 03:00 复盘轮在 04:49 停住（会话尾部三条 `Background subagent failed`、
    之后无任何消息），该轮产物 `工作区\系统复盘\20261112\验收报告.md` 没落盘，而**没有任何
    主动告警** —— 直到次日 02:10 的 `日更自动化体检.py` ⑩c 判「缺幕僚轮产物」才发现，
    延迟 22 小时。缺口不在判据（⑩c 判得对），在**「谁记得上一轮没写完」**：轮次自己不留痕。

本工具只做三件事（**不改任何轮次内容、不判业务对错**）：
    start  <round> --artifact P…   开工：记 run_id + 声明本轮该产出的产物清单
    finish <round> --verdict ok|fail [--artifact P…] [--note T]   收尾：记终态 + 产物实测
    check  [--round R]            读台账：上轮有 `started` 没 `finished`，或 `finished` 但产物缺失
                                  ⇒ 打印「上轮中断 + 缺失产物名」（首屏一行）+ 追加 `interrupted` 记录

🔴 判定「轮次死没死」**只许**依据：台账（本文件）+ 产物在不在/多大/mtime + 起止时间差。
    **禁止**用父进程 CPU / 窗口/WS 连接 / 有无输出 —— 编排器父进程天生低 CPU，2026-11-13
    已因此把健康门禁误判成僵死（单内反方考量原文）。

跑法
====
    %PY% scripts\v2\质检\夜间轮心跳.py start --round 0300-复盘 --artifact "工作区\系统复盘\{day}\验收报告.md"
    %PY% scripts\v2\质检\夜间轮心跳.py finish --round 0300-复盘 --verdict ok
    %PY% scripts\v2\质检\夜间轮心跳.py check            # rc=1 有上轮中断 / rc=0 干净
    %PY% scripts\v2\质检\夜间轮心跳.py check --json
    %PY% scripts\v2\质检\夜间轮心跳.py --self-test      # 自证能红（含反向控制）

台账
====
    `_state\夜间轮\心跳.jsonl`（**只增不改**，一行一事件）：
      {"kind":"started","round","run_id","at","artifacts":[...]}
      {"kind":"finished","round","run_id","at","verdict","artifacts":[{path,exists,bytes,mtime}],"note"}
      {"kind":"interrupted","round","run_id","started_at","detected_at","reason","missing":[...]}

退出码：0 无中断 / 1 有中断（或收了 finished 但产物缺失）/ 2 用法错
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from 路径 import ROOT                                              # noqa: E402
from _common import emit_verdict                                   # noqa: E402

COMMAND = "夜间轮心跳"
LEDGER = ROOT / "_state" / "夜间轮" / "心跳.jsonl"
#: `check` 只看最近这么多天的 `started`（更老的按"历史遗留"不报，避免一次清理刷屏）；
#: `--days 0` = 全部。缺省 3 天与 ⑩c/复盘窗口同口径。
DEFAULT_DAYS = 3


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load(path: Path) -> list[dict]:
    rows: list = []
    try:
        if not path.exists():
            return rows
        with path.open(encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    o = json.loads(ln)
                except Exception:                                  # noqa: BLE001
                    continue
                if isinstance(o, dict) and o.get("kind"):
                    rows.append(o)
    except OSError:
        return rows
    return rows


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _probe(p: str) -> dict:
    """产物实测：只记**可证事实**（在不在/多大/mtime），不猜内容对不对。"""
    try:
        q = Path(p)
        if not q.is_absolute():
            q = ROOT / q
        st = q.stat()
        return {"path": str(p), "exists": True, "bytes": int(st.st_size),
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")}
    except OSError:
        return {"path": str(p), "exists": False, "bytes": 0, "mtime": ""}


def open_runs(rows: list[dict]) -> dict:
    """→ `{run_id: {"round","started_at","artifacts":[...]}}`（有 started、还没有 finished 的）。"""
    started: dict = {}
    finished: set = set()
    for o in rows:
        k = o.get("kind")
        rid = o.get("run_id") or ""
        if k == "started":
            started[rid] = {"run_id": rid, "round": o.get("round") or "",
                            "started_at": o.get("at") or "",
                            "artifacts": list(o.get("artifacts") or [])}
        elif k in ("finished", "interrupted"):
            # `interrupted` 也算"已处理"：同一 run 只报一次，避免每轮 check 都刷同一条
            finished.add(rid)
    return {rid: v for rid, v in started.items() if rid and rid not in finished}


def judge_finished(rows: list[dict]) -> list[dict]:
    """`finished` 但**产物缺失**的轮次（收尾时自己声明 ok、产物却没落 ⇒ 同样是中断形态）。"""
    out = []
    seen = set()
    for o in rows:
        if o.get("kind") != "finished":
            continue
        rid = o.get("run_id") or ""
        if rid in seen:
            continue
        seen.add(rid)
        miss = [a for a in (o.get("artifacts") or []) if isinstance(a, dict) and not a.get("exists")]
        if miss:
            out.append({"run_id": rid, "round": o.get("round") or "",
                        "finished_at": o.get("at") or "",
                        "missing": [a.get("path") for a in miss]})
    return out


def check(rows: list[dict], *, days: int = DEFAULT_DAYS, only_round: str | None = None,
          detect: bool = True, now: float | None = None) -> dict:
    """纯判定：→ `{opened, broken, lines, new_interrupted}`（不做 IO，自检直接喂夹具）。

    `detect=False` 是**反向控制的化身**：关掉"未收尾即中断"这条，`opened` 必须变空
    ⇒ 证明自检 ① 不是恒真。
    """
    ts_now = datetime.fromtimestamp(time.time() if now is None else now)
    rows = list(rows or [])
    opened = list(open_runs(rows).values()) if detect else []
    if only_round:
        opened = [r for r in opened if r.get("round") == only_round]
    if days and opened:
        keep = []
        for r in opened:
            try:
                age = (ts_now - datetime.fromisoformat(r["started_at"])).total_seconds()
            except Exception:                                  # noqa: BLE001
                age = 0.0
            if age <= days * 86400:
                keep.append(r)
        opened = keep
    broken = judge_finished(rows)
    if only_round:
        broken = [b for b in broken if b.get("round") == only_round]
    lines, new_rows = [], []
    for r in opened:
        missing = [a for a in (r.get("artifacts") or []) if not _probe_exists(a)]
        try:
            elapsed = (ts_now - datetime.fromisoformat(r["started_at"])).total_seconds() / 60.0
        except Exception:                                      # noqa: BLE001
            elapsed = 0.0
        reason = ("started 后 %.0f 分钟仍无 finished ⇒ 轮次中途退出（被杀/崩溃/提前结束）；"
                  "只据台账+产物判定，未用 CPU/WS/输出" % elapsed)
        if missing:
            reason += "；产物缺失 %d/%d" % (len(missing), len(r.get("artifacts") or []))
        lines.append("⚠ 上轮中断：%s @ %s（run_id=%s）｜%s｜缺失产物：%s"
                     % (r.get("round") or "?", r.get("started_at") or "?", r.get("run_id") or "?",
                        reason, "、".join(missing) or "（无声明产物）"))
        new_rows.append({"kind": "interrupted", "round": r.get("round") or "",
                         "run_id": r.get("run_id") or "", "started_at": r.get("started_at") or "",
                         "detected_at": ts_now.isoformat(timespec="seconds"),
                         "reason": reason, "missing": missing})
    for b in broken:
        lines.append("⚠ 收尾了但产物缺失：%s（run_id=%s）｜缺失：%s"
                     % (b.get("round") or "?", b.get("run_id") or "?", "、".join(b.get("missing") or [])))
    return {"opened": opened, "broken": broken, "lines": lines, "new_interrupted": new_rows}


def _probe_exists(p) -> bool:
    try:
        q = Path(str(p))
        if not q.is_absolute():
            q = ROOT / q
        return q.exists()
    except OSError:
        return False


def cmd_start(a, path: Path) -> int:
    run_id = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    row = {"kind": "started", "round": a.round, "run_id": run_id, "at": _now(),
           "artifacts": list(a.artifact or [])}
    _append(path, row)
    if a.json:
        emit_verdict(COMMAND, "PASS",
                     extra={"event": "started", "run_id": run_id, "round": a.round,
                            "artifacts": row["artifacts"], "ledger": str(path)})
    else:
        print(f"♥ started：{a.round}（run_id={run_id}）→ {path}")
    return 0


def cmd_finish(a, path: Path) -> int:
    rows = _load(path)
    open_now = open_runs(rows)
    rid = a.run_id or (next(iter(open_now)) if len(open_now) == 1 else "")
    if not rid:
        print("bad_args：finish 需要 --run-id（当前有 %d 个未收尾轮次）" % len(open_now),
              file=sys.stderr)
        return 2
    arts = [_probe(p) for p in (a.artifact or [])]
    if not arts:
        # 没显式给产物 ⇒ 沿用 started 里声明的清单，避免"收尾忘了带产物"导致 check 空转
        arts = [_probe(p) for p in (open_now.get(rid, {}).get("artifacts") or [])]
    row = {"kind": "finished", "round": a.round, "run_id": rid, "at": _now(),
           "verdict": a.verdict, "artifacts": arts, "note": a.note or ""}
    _append(path, row)
    miss = [x["path"] for x in arts if not x["exists"]]
    if a.json:
        emit_verdict(COMMAND, "FAIL" if miss else "PASS",
                     extra={"event": "finished", "run_id": rid, "verdict": a.verdict,
                            "artifacts": arts, "missing": miss, "ledger": str(path)})
    else:
        print(f"♥ finished：{a.round}（run_id={rid}，verdict={a.verdict}）"
              + (f"｜⚠ 产物缺失：{'、'.join(miss)}" if miss else ""))
    return 0 if not miss else 1


def cmd_check(a, path: Path) -> int:
    rows = _load(path)
    res = check(rows, days=a.days, only_round=a.round, detect=not a.no_detect)
    for r in res["new_interrupted"]:
        _append(path, r)
    bad = bool(res["lines"])
    if a.json:
        emit_verdict(COMMAND, "FAIL" if bad else "PASS",
                     extra={"lines": res["lines"],
                            "opened": [{"round": r["round"], "run_id": r["run_id"],
                                        "started_at": r["started_at"]} for r in res["opened"]],
                            "broken": res["broken"], "ledger": str(path),
                            "detect": not a.no_detect})
    else:
        print(f"[{COMMAND}] 台账 {path}｜未收尾 {len(res['opened'])} 个｜收尾但产物缺 {len(res['broken'])} 个")
        for ln in res["lines"]:
            print("  " + ln)
        if not res["lines"]:
            print("  ✓ 上轮均已收尾且产物齐（无需告警）")
    return 1 if bad else 0


def self_test() -> int:
    import tempfile

    cases: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        cases.append((name, bool(ok), detail))

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        art_ok = tdp / "验收报告.md"
        art_ok.write_text("ok", encoding="utf-8")
        art_miss = tdp / "判断篇.md"          # 故意不创建
        # 夹具时间锚点必须**固定**：若用 `time.time()`，写死的 2026-12-01 会随真实日期滑出
        # DEFAULT_DAYS(3) 窗口 ⇒ ①/①b 随日历自毁（2026-12-04 实测 4/6 = 日期炸弹），
        # 连带 b4「判据自检」整域判红。锚定 = 夹具日期当天 04:00（距 started 1 小时）。
        now = datetime(2026, 12, 1, 4, 0, 0).timestamp()

        rows = [{"kind": "started", "round": "0300-复盘", "run_id": "r1", "at": "2026-12-01T03:00:00",
                 "artifacts": [str(art_ok), str(art_miss)]}]
        r1 = check(rows, now=now)
        chk("① started 后无 finished ⇒ 判中断，点名缺失产物（验收报告在/判断篇缺）",
            bool(r1["lines"]) and len(r1["opened"]) == 1
            and any("判断篇" in ln for ln in r1["lines"])
            and any("上轮中断" in ln for ln in r1["lines"]), str(r1["lines"])[:200])
        chk("①b 中断记录带 reason/missing（可 grep 到中断原因与缺失产物名）",
            bool(r1["new_interrupted"])
            and "中途退出" in (r1["new_interrupted"][0].get("reason") or "")
            and any("判断篇" in m for m in r1["new_interrupted"][0].get("missing") or []),
            str(r1["new_interrupted"])[:200])

        rows2 = rows + [{"kind": "finished", "round": "0300-复盘", "run_id": "r1",
                         "at": "2026-12-01T03:20:00", "verdict": "ok",
                         "artifacts": [_probe(str(art_ok))]}]
        r2 = check(rows2, now=now)
        chk("② 有 finished 且产物齐 ⇒ 不告警（rc=0）", not r2["lines"], str(r2["lines"])[:200])

        r3 = check(rows2, now=now, detect=False)
        chk("③ 反向控制：关掉『未收尾即中断』判定 ⇒ 同一夹具不再报（① 不是恒真）",
            not r3["lines"], str(r3["lines"])[:200])

        rows3 = rows + [{"kind": "finished", "round": "0300-复盘", "run_id": "r1",
                         "at": "2026-12-01T03:20:00", "verdict": "ok",
                         "artifacts": [_probe(str(art_ok)), _probe(str(art_miss))]}]
        r4 = check(rows3, now=now)
        chk("④ 收了 finished 但产物缺失 ⇒ 仍告警（不许收尾自证清白）",
            bool(r4["lines"]) and any("产物缺失" in ln for ln in r4["lines"]), str(r4["lines"])[:200])

        # ⑤ 幂等：同一 run 已经写过 interrupted ⇒ 再 check 不重复追加
        rr = judge_round_trip = None
        rows5 = rows + [{"kind": "interrupted", "round": "0300-复盘", "run_id": "r1",
                         "started_at": "2026-12-01T03:00:00", "detected_at": "2026-12-01T03:10:00",
                         "reason": "x", "missing": []}]
        r5 = check(rows5, now=now)
        chk("⑤ 已记过 interrupted ⇒ 不重复报/不重复追加（每轮只叫一次）",
            not r5["lines"] and not r5["new_interrupted"], str(r5["lines"])[:200])

        # ⑥ 窗口保护：比 --days 更老的 started 不报（历史遗留不刷屏）。
        #    这条同时钉住 ① 用的 days 过滤 —— 否则"把窗口改成 0"也能让 ① 变绿，自检就没牙了。
        rows6 = [{"kind": "started", "round": "0300-复盘", "run_id": "r-old",
                  "at": "2026-11-20T03:00:00", "artifacts": []}]
        r6 = check(rows6, now=now)
        chk("⑥ 超 --days 窗口的老 started 不报（历史遗留不刷屏；反之窗口必须生效）",
            not r6["lines"], str(r6["lines"])[:200])

    ok = sum(1 for _, p, _ in cases if p)
    print(f"【{COMMAND} 自检】{len(cases)} 例")
    for name, passed, detail in cases:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail and not passed else ""))
    print(f"自检：{ok}/{len(cases)} 通过")
    return 0 if ok == len(cases) else 1


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(add_help=True, prog=f"{COMMAND}.py")
    ap.add_argument("sub", nargs="?")
    ap.add_argument("--round", default="")
    ap.add_argument("--artifact", action="append", default=[])
    ap.add_argument("--run-id", dest="run_id", default="")
    ap.add_argument("--verdict", default="ok")
    ap.add_argument("--note", default="")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--no-detect", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--ledger", default="")
    a = ap.parse_args(argv)
    path = Path(a.ledger) if a.ledger else LEDGER

    if a.self_test:
        return self_test()
    if a.sub == "start":
        if not a.round:
            print("bad_args：start 需要 --round（如 0300-复盘）", file=sys.stderr)
            return 2
        return cmd_start(a, path)
    if a.sub == "finish":
        if not a.round:
            print("bad_args：finish 需要 --round", file=sys.stderr)
            return 2
        if a.verdict not in ("ok", "fail"):
            print("bad_args：--verdict 只接受 ok|fail", file=sys.stderr)
            return 2
        return cmd_finish(a, path)
    if a.sub == "check":
        return cmd_check(a, path)
    if not a.sub:
        print(__doc__ or "", file=sys.stderr)
        return 2
    print(f"bad_args：未知子命令 {a.sub!r}（start|finish|check|--self-test）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
