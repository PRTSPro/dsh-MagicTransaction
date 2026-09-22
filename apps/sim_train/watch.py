"""Agent 感知的推送通道：等使用者的下一步操作，出现即返回

背景（AGENTS.md 产品方向）：「使用者操作 → Agent 感知」原先只有**拉** —— Agent 得主动查
journal。本模块补上**推**，且不依赖任何插件，只用既有原语：

    sim_train watch --once --timeout 900 --json --actor user

阻塞等待台账里出现下一条（使用者）操作：出现即打印并**立即退出**（退出码 0）；
超时则输出 timeout（退出码 2）。Agent 把这条命令挂成后台任务后，任务结束会收到完成通知 ——
于是「使用者在网页点了买入」→ Agent 立刻被唤醒，闭环成立。

--follow 则持续流式输出（人读模式一行一条，滚动安全，可直接丢进终端面板）。
游标：默认记在 DATA_DIR/cursor.<name>.json，首次运行从「当前末尾」起算，之后不重不漏。
"""
import json
import sys
import time

from . import journal


def _who(e):
    return "Agent" if e.get("actor") == "agent" else "使用者"


def _human(e):
    mark = "✓" if e.get("ok") else "✗"
    ts = str(e.get("ts") or "")
    return "[%s] %s [%s] %s %s %s" % (ts[11:], _who(e), e.get("source", ""),
                                      e.get("cmd", ""), mark, e.get("summary", ""))


def _match(e, session=None, actor=None, source=None):
    if session and e.get("session") != session:
        return False
    actors, sources = journal._as_set(actor), journal._as_set(source)
    if actors and e.get("actor") not in actors:
        return False
    if sources and e.get("source") not in sources:
        return False
    return True


def resolve_start(since_seq=None, cursor="default"):
    """起点序号：显式 since_seq（整数 / "now"）> 游标 > 当前末尾"""
    if isinstance(since_seq, int):
        return since_seq
    if isinstance(since_seq, str) and since_seq.strip():
        s = since_seq.strip().lower()
        if s in ("now", "end", "tail", "last"):   # last = 跳过回放，只看接下来
            return journal.last_seq()
        if s in ("start", "head", "all"):
            return 0
        try:
            return int(s)
        except ValueError:
            pass
    got = journal.get_cursor(cursor)
    # 无游标 = 本 Agent 从没读过 → **从头回放**（否则会静默漏掉历史操作；
    # 只需要「从现在起」时显式传 --since-seq now）
    return 0 if got is None else got


def watch(session=None, since_seq=None, timeout=300.0, follow=False, cursor="default",
          actor=None, source=None, as_json=False, out=None, poll=0.3, limit=50):
    """等台账新条目 → 返回退出码（0=有事件并已输出 / 2=超时 / 130=中断）"""
    out = out or (lambda s: print(s, flush=True))

    def emit(line):
        out(line)

    base = resolve_start(since_seq, cursor)
    if base < 0:                              # 首次运行：从当前末尾起算，不回放历史
        base = journal.last_seq()
    last_at_start = journal.last_seq()
    if base < last_at_start:
        # 积压按过滤条件数（不能按裸 seq 差：会把 Agent 自己的操作也算进去）
        backlog = len(journal.read(since_seq=base, session=session, actor=actor,
                                   source=source, limit=0))
    else:
        backlog = 0
    start = "end" if base >= last_at_start else 0
    tailer = journal.Tailer(start=start)
    t0 = time.monotonic()
    seen = base
    sent = 0
    shown = False
    if not as_json:
        emit("（已挂上监听：%s%s；超时 %.0fs%s%s）"
             % ("全部通道" if not actor else "actor=%s" % actor,
                "" if not session else " session=%s" % session,
                timeout or 0, "，Ctrl-C 停止" if follow else "",
                "；积压 %d 条会先回放（最多 %d 条）" % (backlog, limit) if backlog else ""))
    while True:
        batch = [e for e in tailer.poll()
                 if int(e.get("seq") or 0) > seen and _match(e, session, actor, source)]
        if batch:
            dropped = 0
            if not follow and limit and len(batch) > limit:   # 回放有界：只取最近 limit 条
                dropped = len(batch) - limit
                batch = batch[-limit:]
                if dropped:
                    emit("⚠️ 积压超过 %d 条：更早的 %d 条未回放（完整历史用 journal --since-seq）" % (limit, dropped))
                if dropped:
                    emit("⚠️ 积压超过 %d 条：更早的 %d 条未回放（完整历史用 journal --since-seq）" % (limit, dropped))
            seen = max(seen, max(int(e.get("seq") or 0) for e in batch))
            sent += len(batch)
            if as_json:
                for e in batch:
                    emit(json.dumps({"schema": 1, "ok": True, "command": "watch",
                                     "data": {"event": e, "cursor": seen}},
                                    ensure_ascii=False))
            else:
                for e in batch:
                    emit(_human(e))
            shown = True
            if not follow:
                journal.set_cursor(seen, cursor)
                if as_json:
                    emit(json.dumps({"schema": 1, "ok": True, "command": "watch",
                                     "data": {"events": sent, "cursor": seen,
                                              "backlog": backlog, "dropped_old": dropped,
                                              "waited_s": round(time.monotonic() - t0, 1)}},
                                    ensure_ascii=False))
                return 0
            journal.set_cursor(seen, cursor)
        if timeout and (time.monotonic() - t0) >= timeout:
            if as_json:
                emit(json.dumps({"schema": 1, "ok": False, "command": "watch",
                                 "error": {"code": "timeout",
                                           "message": "%.0fs 内没有新操作" % timeout},
                                 "data": {"cursor": seen, "backlog": backlog}},
                                ensure_ascii=False))
            else:
                print("（%.0fs 内没有新操作，退出）" % timeout, file=sys.stderr)
            return 2 if not shown else 0
        try:
            time.sleep(poll)
        except KeyboardInterrupt:
            if not as_json:
                print("")
            return 0 if shown else 130
