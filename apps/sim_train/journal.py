"""操作台账（journal.jsonl）：谁、在哪个通道、做了什么

双向感知的载体（AGENTS.md「产品方向」：人机双接口）：
- 使用者在 Web / 控制台里的每次操作，与 Agent 走 CLI 的每次操作，都追加一行；
- 每条记录带**单调序号 seq**（跨进程唯一，由日志锁 + 序号文件保证）与操作后的会话 rev；
- Agent 读历史用 journal --json / --since-seq，等下一步操作用 watch（见 watch.py）。

性能：读取走「尾部窗口 + 字节偏移增量」（Tailer），Web 每 1.5 秒轮询不再全量扫文件。
台账只追加、不入 git（在 DATA_DIR 下）。
"""
import json
import os
from datetime import datetime
from pathlib import Path

from . import locking
from .config import DATA_DIR

JOURNAL = DATA_DIR / "journal.jsonl"
DEFAULT_LIMIT = 200
MAX_TAIL_BYTES = 512 * 1024      # 尾部窗口：末尾这么多字节足够覆盖常用 limit
TAIL_LINES = 2000


def path():
    return JOURNAL


def seq_path():
    return JOURNAL.parent / (JOURNAL.name + ".seq")


def cursor_path(name="default"):
    return JOURNAL.parent / ("cursor.%s.json" % name)


def actor_for(source):
    """通道 → 操作者：cli 是 Agent 的通道，web/console 是使用者的界面"""
    env = os.environ.get("SIM_TRAIN_ACTOR")
    if env:
        return env
    return "agent" if source == "cli" else "user"


def _as_set(v):
    if v is None:
        return None
    if isinstance(v, (list, tuple, set)):
        return {str(x).strip() for x in v if str(x).strip()}
    return {s.strip() for s in str(v).split(",") if s.strip()}


# ---------- 写 ----------
def _parse(raw):
    raw = raw.strip()
    if not raw:
        return None
    try:
        e = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except Exception:
        return None
    return e if isinstance(e, dict) else None


def _tail_last(nbytes=8192):
    """台账最后一条完整记录（只读末尾几 KB，O(1) 而不是全量扫描）"""
    try:
        size = JOURNAL.stat().st_size
    except OSError:
        return None
    with open(JOURNAL, "rb") as f:
        f.seek(max(0, size - nbytes))
        chunk = f.read()
    for raw in reversed([x for x in chunk.split(b"\n") if x.strip()]):
        e = _parse(raw)
        if e is not None:
            return e
    return None


def next_seq():
    """锁内调用：分配下一个序号

    序号文件是快路径；同时兜底看一眼台账尾部 —— 序号文件被删/落后时也不会重号。
    """
    p = seq_path()
    try:
        cur = int(p.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        cur = 0
    last = _tail_last()
    if last is not None:
        cur = max(cur, int(last.get("seq") or 0))
    n = cur + 1
    try:
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(str(n), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass
    return n


def record(session_name, cmd, ok=True, summary="", source="cli", actor=None, extra=None,
           rev=None):
    """追加一条台账（加锁：seq 分配与写行在一起，跨进程不重号不串行）"""
    actor = actor or actor_for(source)
    with locking.exclusive("journal"):
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "seq": next_seq(),
            "rev": rev,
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


# ---------- 读 ----------
def _iter_entries(full=False, max_bytes=MAX_TAIL_BYTES):
    """按时间正序解析台账；默认只读末尾 max_bytes（够用且快）"""
    try:
        size = JOURNAL.stat().st_size
    except OSError:
        return []
    start = 0 if (full or size <= max_bytes) else size - max_bytes
    out = []
    with open(JOURNAL, "rb") as f:
        if start:
            f.seek(start)
            f.readline()                     # 丢掉半行（可能截断在多个字节中间）
        for raw in f:
            e = _parse(raw)
            if e is not None:
                out.append(e)
    return out


def read(since=None, limit=DEFAULT_LIMIT, session=None, since_seq=None, actor=None,
         source=None, full=False):
    """按时间正序返回台账（末尾 limit 条）

    since      ISO 时间戳（严格大于）
    since_seq  只取 seq 严格大于它的记录
    actor/source  过滤（逗号分隔或列表）
    """
    entries = _iter_entries(full=full)
    if since_seq is not None and entries and not full:
        first = int(entries[0].get("seq") or 0)
        if first > int(since_seq) + 1:       # 窗口把要的记录截掉了 → 全量重读
            entries = _iter_entries(full=True)
    elif since and entries and not full:
        first_ts = str(entries[0].get("ts") or "")
        if first_ts and str(since) < first_ts:
            entries = _iter_entries(full=True)
    elif since and entries and not full:     # since= 同样的窗口截断问题（同步修复）
        first_ts = str(entries[0].get("ts") or "")
        if first_ts and str(since) < first_ts:
            entries = _iter_entries(full=True)
    actors, sources = _as_set(actor), _as_set(source)
    out = []
    for e in entries:
        if since and str(e.get("ts", "")) <= str(since):
            continue
        if since_seq is not None and int(e.get("seq") or 0) <= int(since_seq):
            continue
        if session and e.get("session") != session:
            continue
        if actors and e.get("actor") not in actors:
            continue
        if sources and e.get("source") not in sources:
            continue
        out.append(e)
    if limit and limit > 0:
        return out[-limit:]
    return out


def last_seq():
    e = _tail_last()
    return int(e.get("seq") or 0) if e else 0


class Tailer:
    """按字节偏移增量读取（watch 用）：只在文件增长时读新增部分"""

    def __init__(self, path=None, start=0):
        self.path = Path(path or JOURNAL)
        if start == "end":
            try:
                self.offset = self.path.stat().st_size
            except OSError:
                self.offset = 0
        else:
            self.offset = int(start)
        self._partial = b""

    def poll(self):
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.offset:               # 截断/轮转 → 从头再来
            self.offset, self._partial = 0, b""
        if size == self.offset:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            chunk = f.read()
            self.offset = f.tell()
        lines = (self._partial + chunk).split(b"\n")
        self._partial = lines.pop()          # 末段无换行 = 可能写了一半，留待下次
        out = []
        for raw in lines:
            e = _parse(raw)
            if e is not None:
                out.append(e)
        return out


# ---------- 游标（Agent 的「上次看到哪儿」） ----------
def get_cursor(name="default"):
    try:
        return int(json.loads(cursor_path(name).read_text(encoding="utf-8"))["seq"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def set_cursor(seq, name="default"):
    p = cursor_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"seq": int(seq),
                               "ts": datetime.now().isoformat(timespec="seconds")},
                              ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return int(seq)
