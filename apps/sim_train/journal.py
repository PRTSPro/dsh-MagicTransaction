"""操作台账（journal.jsonl）：谁、在哪个通道、做了什么

双向感知的载体（AGENTS.md「产品方向」：人机双接口）：
- 使用者在 Web / 控制台里的每次操作，与 Agent 走 CLI 的每次操作，都追加一行；
- Agent 用 `sim_train journal --json` 读取，即可知道"使用者刚做了什么"。
台账只追加、不入 git（在 DATA_DIR 下）。
"""
import json
import os
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

JOURNAL = DATA_DIR / "journal.jsonl"
DEFAULT_LIMIT = 200


def actor_for(source):
    """通道 → 操作者：cli 是 Agent 的通道，web/console 是使用者的界面"""
    env = os.environ.get("SIM_TRAIN_ACTOR")
    if env:
        return env
    return "agent" if source == "cli" else "user"


def record(session_name, cmd, ok=True, summary="", source="cli", actor=None, extra=None):
    actor = actor or actor_for(source)
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "session": session_name or "",
        "actor": actor,
        "source": source,
        "cmd": cmd,
        "ok": bool(ok),
        "summary": summary,
    }
    if extra:
        entry.update(extra)
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with open(JOURNAL, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read(since=None, limit=DEFAULT_LIMIT, session=None):
    """按时间正序返回台账末尾 limit 条；since 为 ISO 时间戳（严格大于）"""
    if not JOURNAL.exists():
        return []
    out = []
    with open(JOURNAL, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if since and str(e.get("ts", "")) <= str(since):
                continue
            if session and e.get("session") != session:
                continue
            out.append(e)
    return out[-limit:]


def path():
    return JOURNAL
