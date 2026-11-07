# -*- coding: utf-8 -*-
"""子代理静默体检 —— 「子代理停了但没人知道」的可判据化检测（team-collab 技能自带工具）

## 为什么要有它（2026-11-06 A1 单，老板 11-05 一天内 5 次说「子代理停了」）

DSH 的子代理有两条**完全不同的收尾路径**，而 Lead 侧工具把两者显示成同一个样子：

| 路径 | 会话日志 | Lead 收到的通知 |
|:--|:--|:--|
| 正常收尾（模型交出最终答复） | `turn/end reason.kind=completed` | ✅ `Background subagent <id> finished …`（实测 0~10 秒内到） |
| 运行时中断（进程被 dispose/重启、loop 被 abort） | **没有 live 收尾**；下次唤醒时由 `@deepseek-ai/dsh-session/lib/types/repair.js::openTurnClosers` 补写**合成** `step/end` + `turn/end reason.kind=interrupted`（时间戳复用最后一条真实事件） | ❌ **什么都不发** |

`list_agents` 对「做完在等下一单」和「被切断」都报 `status:"inactive"`（`team/member` 只有
`provisioning` / `active` / `failed` 三种相位，**没有 finished**）⇒ Lead 不主动轮询就永远不知道；
老板看到的就是「子代理停了」。

`dsh-subagent/lib/index.js::settlementSummary` 里 `aborted` / `error` / `max-tokens` / `refusal`
都有一句结算通知，**唯独"被切断"这条路径压根不产生结算通知**（Activation 没 settle）。

## 判据（红 = 存在静默）

对每个子代理 turn，从它的**死亡时刻** `t0`（= 该 turn 最后一条真实事件时间；正常收尾时 = `turn/end` 时间）
往后看父会话，判断"是谁发现的"：

* **A 类 异常收尾静默**（`turn/end kind != completed`：`interrupted` / `aborted` / `error` / `max-tokens` / 未收尾的 `open`）：
  * **红①（外部发现）**：`t0` 之后父会话里**第一条**"人还在"的事件是**老板/用户的输入** ⇒ 说明是老板先发现
    子代理停了，不是 Lead 自己盯到的（= 2026-11-05 五次抱怨的形态）。
  * **红②（Lead 发现太晚）**：Lead 自己第一次动作（`list_agents` / `send_message` / `interrupt_agent`）
    距 `t0` ≥ `--max-silence-min` 分钟（默认 10）。无任何后续动作 ⇒ 用父会话末事件判，标 `open`。
  * 绿：Lead 在阈值内自己发现（查状态 / 续派 / 停掉重派），或 DSH 结算通知 / 队友回传到得比老板早。
* **B 类 缺结算通知**：`kind == completed`，但父会话在 N 分钟内既没有 `Background subagent <id> …`
  结算通知、也没有该队友的 `Team message from <name>` 回传 ⇒ 红（说明通知链本身掉了）。

退出码：`0` 无静默 / `1` 有静默（红）/ `2` bad_args / `3` 读不了会话（缺 zstandard、目录不存在）。

## 用法

```bat
set PY=E:\\A-data\\.venv\\Scripts\\python.exe
:: ① 自证（纯内存夹具，不需要 zstandard；10 例，含必红负例）
%PY% .agents\\skills\\team-collab\\references\\子代理静默体检.py --self-test

:: ② 查一个 Lead 会话（自动从 team/member 事件发现它拉起的子代理）
%PY% ...\\子代理静默体检.py --sid 8eab3df4-fdcf-419a-bce3-f7e8644c1fee
::    真读会话日志需要 zstandard ⇒ 用隔离解释器（%PY% 不装）"C:\\Users/<user>\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe" ...\\子代理静默体检.py --sid <uuid>

:: ③ 机器接口 / 收紧阈值
... --json
... --max-silence-min 5
```

⚠️ 本脚本**只读** `~/.dsh/sessions/--<工作区编码>--/`（源目录绝不写）；
`--workspace` 可换工作区（默认 `E:\\A-data`）。

## 判据怎么变绿（机制侧）

不是"改写历史"，而是把 Lead 侧的动作变成硬要求（SKILL.md §2.5 / 协作细则 §D）：
子代理收工前必须 `send_message` 三行回执；Lead 只有在拿到「结算通知」或「回执」时才算这一轮结束，
`inactive` + 无通知 = **异常中断**，必须立刻续派或回报老板。这条判据就是它的机械眼睛。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

CST = datetime.timezone(datetime.timedelta(hours=8))
NOTICE_KEY = "Background subagent"
# Lead 侧「人还在」的动作（出现任一即视为 Lead 已经注意到，静默计时停止）
LEAD_ACTIONS = {"send_message", "list_agents", "interrupt_agent", "wait_agent"}
DEFAULT_ROOT = os.path.join(os.path.expanduser("~"), ".dsh", "sessions")


def ws_dir_name(ws: str) -> str:
    r"""DSH 工作区目录编码：E:\A-data → --E-A-data--（**连续分隔符折叠成一个 `-`**，别逐字符替换）。"""
    import re
    return "--%s--" % re.sub(r"[:\\/]+", "-", str(ws)).strip("-")


def hhmmss(ms) -> str:
    try:
        return datetime.datetime.fromtimestamp(ms / 1000, CST).strftime("%m-%d %H:%M:%S")
    except Exception:                                              # noqa: BLE001
        return "?"


# --------------------------------------------------------------------------- 核心（纯函数，自检直接调）
def turns_of(events: list[dict]) -> list[dict]:
    """把事件列表折叠成 turn 记录。

    返回每项：turn / kind / steps / end_time / last_real / cut_mid_step
      · kind        = turn/end 的 reason.kind（日志尾部未收尾的 turn 记 `open`）
      · last_real   = 最后一条**真实**事件（step/start·tool/call·tool/result·assistant/message）
      · cut_mid_step= 该 turn 的**最后一步里没有任何 assistant/message** ⇒ 模型还没来得及回话就被切断
    """
    out: list[dict] = []
    cur = None
    step_has_msg = {}
    for idx, ev in enumerate(events):
        t = ev.get("type")
        d = ev.get("data") or {}
        tm = ev.get("time") or 0
        if t == "turn/start":
            cur = {"turn": d.get("turn"), "kind": None, "steps": 0, "end_time": None,
                   "start_time": tm, "last_real": None, "last_step": None}
            step_has_msg = {}
            out.append(cur)
        elif cur is None:
            continue
        elif t == "step/start":
            cur["steps"] += 1
            cur["last_step"] = d.get("step")
            step_has_msg[d.get("step")] = False
            cur["last_real"] = (t, tm, idx)
        elif t == "assistant/message":
            if cur["last_step"] is not None:
                step_has_msg[cur["last_step"]] = True
            cur["last_real"] = (t, tm, idx)
        elif t in ("tool/call", "tool/result", "tool/ptc-dispatch", "job/settled"):
            cur["last_real"] = (t, tm, idx)
        elif t == "turn/end":
            cur["kind"] = (d.get("reason") or {}).get("kind") or "unknown"
            cur["end_time"] = tm
            last_step = cur["last_step"]
            cur["cut_mid_step"] = bool(last_step is not None and not step_has_msg.get(last_step, True))
    for c in out:
        c.setdefault("cut_mid_step", False)
        if c["kind"] is None:                    # 日志尾部还没收尾的 turn（= 可能正被切断）
            c["kind"] = "open"
            c["end_time"] = (c["last_real"] or (None, c["start_time"], None))[1]
    return out


def _text_of(ev: dict) -> str:
    d = ev.get("data") or {}
    c = d.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for x in c:
            if isinstance(x, dict) and isinstance(x.get("text"), str):
                parts.append(x["text"])
            elif isinstance(x, str):
                parts.append(x)
        return "".join(parts)
    msg = d.get("message") or {}
    c2 = msg.get("content")
    if isinstance(c2, list):
        return "".join(x.get("text", "") for x in c2 if isinstance(x, dict))
    return ""


def _first_activity_after(parent_events: list[dict], t0: int):
    """t0 之后父会话里第一条"人还在"的事件 ⇒ (事件, 时间, 类别)。

    类别：`lead`（Lead 自己动作）/ `boss`（老板或用户输入）/ `notice`（DSH 结算通知）/
          `team`（队友回传）/ None（没有）。
    """
    for ev in parent_events:
        tm = ev.get("time") or 0
        if tm <= t0:
            continue
        t = ev.get("type")
        if t == "tool/call":
            nm = (ev.get("data") or {}).get("name")
            if nm in LEAD_ACTIONS:
                return ev, tm, "lead"
            continue
        if t == "user/message":
            txt = _text_of(ev)
            head = txt[:120]
            if head.startswith("<system-reminder>") or head.startswith("Current runtime context."):
                continue
            if NOTICE_KEY in txt:
                return ev, tm, "notice"
            if txt.startswith("Team message from "):
                return ev, tm, "team"
            return ev, tm, "boss"
    return None, None, None


def find_silences(child_events: list[dict], parent_events: list[dict], *,
                  name: str = "", max_silence_min: float = 10.0, child_id: str = "") -> list[dict]:
    """核心判据：返回静默事件列表（空 = 绿）。见模块 docstring 的 A/B 两类。"""
    thr_ms = max_silence_min * 60_000
    turns = turns_of(child_events)
    p_times = [ev.get("time") or 0 for ev in parent_events]
    p_last = max(p_times) if p_times else 0
    found = []
    for c in turns:
        t0 = c["end_time"]
        if not t0:
            continue
        ev, t1, who = _first_activity_after(parent_events, t0)
        gap_ms = ((t1 if t1 is not None else p_last) - t0) if (t1 is not None or p_last) else 0
        gap_min = round(max(0, gap_ms) / 60_000.0, 1)
        if c["kind"] != "completed":
            if who == "boss":
                why = "被 %s 切断，是老板先发现的（%.1f 分钟后）" % (c["kind"], gap_min)
            elif who in ("lead", "notice", "team") and gap_ms >= thr_ms:
                why = "被 %s 切断，Lead %.1f 分钟后才发现（阈值 %.0f 分钟）" % (c["kind"], gap_min, max_silence_min)
            elif who is None and gap_ms >= thr_ms:
                why = "被 %s 切断后至今无人管（%.1f 分钟）" % (c["kind"], gap_min)
            else:
                continue
            found.append({"class": "A", "child": child_id, "name": name, "turn": c["turn"],
                          "kind": c["kind"], "cut_mid_step": c["cut_mid_step"],
                          "steps": c["steps"], "dead": hhmmss(t0), "dead_ms": t0,
                          "gap_min": gap_min, "open": who is None, "found_by": who or "none",
                          "why": why})
            continue
        # B 类：正常收尾却没通知
        got = False
        for pev in parent_events:
            tm = pev.get("time") or 0
            if tm < t0 or tm > t0 + thr_ms:
                continue
            txt = _text_of(pev)
            if (NOTICE_KEY in txt and child_id and child_id in txt) or \
               (name and ("Team message from " + name) in txt):
                got = True
                break
        if not got and (p_last - t0) >= thr_ms:
            found.append({"class": "B", "child": child_id, "name": name, "turn": c["turn"],
                          "kind": c["kind"], "cut_mid_step": c["cut_mid_step"], "steps": c["steps"],
                          "dead": hhmmss(t0), "dead_ms": t0, "gap_min": gap_min, "open": False,
                          "found_by": "none",
                          "why": "正常收尾但 %.0f 分钟内既无结算通知也无回传" % max_silence_min})
    return found


# --------------------------------------------------------------------------- 自检（13 例，含必红负例）
def _mk(t, tm, **data):
    return {"type": t, "time": tm, "data": data}


def _child_turn(turn, t0, *, steps=5, kind="completed", msg_in_last_step=True, cut=False):
    ev = [_mk("turn/start", t0, turn=turn)]
    base = t0
    for i in range(1, steps + 1):
        ev.append(_mk("step/start", base + i * 1000, turn=turn, step=i))
        if i == steps and msg_in_last_step:
            ev.append(_mk("assistant/message", base + i * 1000 + 10, turn=turn, step=i,
                          message={"role": "assistant", "content": [{"type": "text", "text": "done"}]}))
        ev.append(_mk("step/end", base + i * 1000 + 20, turn=turn, step=i))
    if kind == "open":
        # 尾部未收尾：最后的 step/start 没有 step/end
        ev.append(_mk("step/start", base + (steps + 1) * 1000, turn=turn, step=steps + 1))
        return ev
    if cut:
        # 复刻 DSH 崩溃恢复的合成 closer：时间戳 == 最后一条真实事件
        last_tm = ev[-1]["time"]
        ev.append(_mk("step/end", last_tm, turn=turn, step=steps + 1))
        ev.append(_mk("turn/end", last_tm, turn=turn, reason={"kind": kind}))
    else:
        ev.append(_mk("turn/end", base + steps * 1000 + 30, turn=turn, reason={"kind": kind}))
    return ev


def _end(cev: list[dict]) -> int:
    """夹具的 turn 死亡时刻 = 最后一条事件时间（合成 closer 也是这个时间）。"""
    return max(ev.get("time") or 0 for ev in cev)


def self_test() -> int:
    cid, cname = "child-1", "kid"
    m = 60_000
    P0 = 1_000_000_000_000           # 基准毫秒
    notice = lambda t, extra=0: _mk("user/message", t + extra,
                                    content=[{"type": "text",
                                              "text": "Background subagent %s finished and will do no further work." % cid}])
    boss = lambda t: _mk("user/message", t, content=[{"type": "text", "text": "子代理停了"}])
    cases = [
        # ① 被 interrupted 切断 + 老板 12 分钟后才发现 ⇒ 必红（红①：外部发现 = 2026-11-05 实测形态）
        ("①interrupted+老板 12min 才发现 → 红", _child_turn(1, P0, kind="interrupted", cut=True),
         [boss(P0 + 12 * m)], 10, 1),
        # ② 同形态但 Lead 2 分钟内自己 list_agents ⇒ 绿
        ("②interrupted+Lead 2min 自查 → 绿", _child_turn(1, P0, kind="interrupted", cut=True),
         [_mk("tool/call", P0 + 2 * m, name="list_agents", arguments="{}")], 10, 0),
        # ③ 正常收尾 + 结算通知 8 秒内到 ⇒ 绿
        ("③completed+结算通知 8s → 绿", _child_turn(1, P0, kind="completed"),
         [notice(P0 + 30_000)], 10, 0),
        # ④ 正常收尾但通知链掉了 ⇒ 红（B 类）
        ("④completed 无通知 30min → 红", _child_turn(1, P0, kind="completed"),
         [boss(P0 + 30 * m)], 10, 1),
        # ⑤ 阈值只豁免「Lead 迟滞」，**不豁免外部发现** ⇒ 仍是红（把语义钉死在自检里）
        ("⑤老板先开口不受阈值豁免 → 红", _child_turn(1, P0, kind="interrupted", cut=True),
         [boss(P0 + 12 * m)], 120, 1),
        # ⑤b 同一单，Lead 30 分钟后自查、阈值 120 分钟 ⇒ 绿（阈值确实作用于 Lead 迟滞）
        ("⑤bLead 30min 自查 / 阈值 120min → 绿", _child_turn(1, P0, kind="interrupted", cut=True),
         [_mk("tool/call", P0 + 30 * m, name="list_agents", arguments="{}")], 120, 0),
        # ⑥ turn 还没结束（open）且 20 分钟无活动 ⇒ 红（僵尸）
        ("⑥open turn 20min 无活动 → 红", _child_turn(1, P0, kind="open"),
         [boss(P0 + 20 * m)], 10, 1),
        # ⑦ aborted（如 interrupt_agent）同样算异常收尾 ⇒ 红
        ("⑦aborted+老板 15min 才发现 → 红", _child_turn(1, P0, kind="aborted"),
         [boss(P0 + 15 * m)], 10, 1),
        # ⑧ 回传（Team message）在 1 分钟内到 ⇒ 绿
        ("⑧completed+队友回传 1min → 绿", _child_turn(1, P0, kind="completed"),
         [_mk("user/message", P0 + m, content=[{"type": "text", "text": "Team message from kid: 交了什么/没交什么/下一步"}])],
         10, 0),
        # ⑨ 边界：Lead 正好 10 分钟才自查 ⇒ 红（判据取 ≥ 阈值，宁严不松）
        ("⑨interrupted+Lead 正好 10min 才发现 → 红", _child_turn(1, P0, kind="interrupted", cut=True),
         [_mk("tool/call", P0 + 10 * m, name="list_agents", arguments="{}")], 10, 1),
        # ⑩ 空事件 ⇒ 绿不崩
        ("⑩空事件 → 绿", [], [], 10, 0),
        # ⑪ 被切断但 Lead 1 分钟后自己续派（send_message）⇒ 绿（机制要的行为）
        ("⑪interrupted+Lead 1min 后续派 → 绿", _child_turn(1, P0, kind="interrupted", cut=True),
         [_mk("tool/call", P0 + m, name="send_message", arguments="{}")], 10, 0),
        # ⑫ 老板先说话、Lead 随后才动 ⇒ 仍是红（发现权不在 Lead）
        ("⑫老板先发现、Lead 随后动 → 红", _child_turn(1, P0, kind="interrupted", cut=True),
         [boss(P0 + 3 * m), _mk("tool/call", P0 + 3 * m + 8_000, name="list_agents", arguments="{}")], 10, 1),
    ]
    bad = 0
    for label, cev, pev, thr, want in cases:
        # 夹具里"死亡时刻"以最后一条事件为准 ⇒ 父会话的后续活动按它对齐（否则 ±几秒会把边界用例算飘）
        t0 = _end(cev) if cev else P0
        pev = [dict(ev, time=(t0 + (ev.get("time", P0) - P0))) for ev in pev]
        got = find_silences(cev, pev, name=cname, max_silence_min=thr, child_id=cid)
        red = 1 if got else 0
        ok = red == want
        bad += 0 if ok else 1
        print("%s %-42s 判红=%d 期望=%d  %s" % ("✓" if ok else "✗", label, red, want,
                                                (got[0]["why"] if got else "无静默")))
    print("\n自检 %d 例：%d 例通过 / %d 例失败" % (len(cases), len(cases) - bad, bad))
    return 0 if bad == 0 else 1


# --------------------------------------------------------------------------- 读真实会话（需 zstandard）
def load_events(path: str) -> list[dict]:
    import zstandard                                          # 只在读真实会话时才需要
    with open(path, "rb") as fh:
        raw = zstandard.ZstdDecompressor().stream_reader(fh).read().decode("utf-8", "replace")
    out = []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except Exception:                                     # noqa: BLE001
            continue
    return out


def session_path(root: str, sid: str) -> str:
    """父会话目录带 `session-` 前缀，子代理目录不带 —— 两种都接受。"""
    for cand in (os.path.join(root, sid), os.path.join(root, "session-" + sid)):
        fp = os.path.join(cand, "session.v4.jsonl.zstd")
        if os.path.isfile(fp):
            return fp
    return ""


def children_of(parent_events: list[dict]) -> list[dict]:
    seen, out = set(), []
    for ev in parent_events:
        if ev.get("type") != "team/member":
            continue
        mm = (ev.get("data") or {}).get("member") or {}
        if mm.get("id") and mm["id"] not in seen:
            seen.add(mm["id"])
            out.append({"id": mm["id"], "name": mm.get("name") or ""})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="子代理静默体检（team-collab）")
    ap.add_argument("--sid", action="append", default=[], help="Lead 会话 id（可重复；子代理自动从其 team/member 事件发现）")
    ap.add_argument("--max-silence-min", type=float, default=10.0)
    ap.add_argument("--workspace", default=r"E:\A-data")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="DSH sessions 根（默认 ~/.dsh/sessions）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.sid:
        print("需要 --sid <Lead会话uuid>（或 --self-test）")
        return 2
    root = os.path.join(a.root, ws_dir_name(a.workspace))
    if not os.path.isdir(root):
        print("会话根不存在：%s" % root)
        return 3
    findings, scanned = [], []
    try:
        for sid in a.sid:
            pfp = session_path(root, sid)
            if not pfp:
                print("找不到父会话：%s" % sid)
                return 3
            pev = load_events(pfp)
            kids = children_of(pev)
            for kid in kids:
                cfp = session_path(root, kid["id"])
                if not cfp:
                    print("找不到子代理会话：%s（父 %s）" % (kid["id"], sid))
                    continue
                cev = load_events(cfp)
                scanned.append({"parent": sid, "child": kid["id"], "name": kid["name"],
                                "turns": len(turns_of(cev))})
                findings += find_silences(cev, pev, name=kid["name"], child_id=kid["id"],
                                          max_silence_min=a.max_silence_min)
    except ImportError:
        print("读真实会话需要 zstandard（项目 venv 不装）⇒ 用隔离解释器跑；--self-test 不受影响")
        return 3
    if a.json:
        print(json.dumps({"schema": 1, "ok": not findings, "command": "子代理静默体检",
                          "max_silence_min": a.max_silence_min,
                          "scanned": scanned, "findings": findings}, ensure_ascii=False))
        return 1 if findings else 0
    print("扫描：%d 个子代理（阈值 %.0f 分钟）" % (len(scanned), a.max_silence_min))
    for s in scanned:
        print("  · %-38s %-22s turns=%d" % (s["child"], s["name"] or "-", s["turns"]))
    if not findings:
        print("\n✓ 无静默事件")
        return 0
    print("\n✗ 静默事件 %d 条（红）：" % len(findings))
    print("  %-4s %-38s %-6s %-12s %-8s %-6s %s"
          % ("类", "子代理", "turn", "收尾", "死亡时刻", "静默", "判据"))
    for f in findings:
        print("  %-4s %-38s %-6s %-12s %-8s %5.1fm %s%s"
              % (f["class"], f["child"], f["turn"], f["kind"], f["dead"][6:], f["gap_min"],
                 f["why"], "（至今无人管）" if f["open"] else ""))
    return 1


if __name__ == "__main__":
    sys.exit(main())
