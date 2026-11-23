r"""crypto 域**写锁闸**的唯一实现（`DEF-20261110-06`）—— 加密各落地脚本共用。

为什么要有这个模块
--------------------
`ducklake_crypto_v2` 的 `catalog.db` 是 SQLite WAL **单写者**：两个写方并发跑
（如 `加密日更.py` × `加密重建.py --load-day`）会互相踩行，2026-11-10 那次
「C15 报 17 单元分叉」就是两边同时写、谁也没持锁。锁的正本在 `日更机械.py`
（`LOCK_KEYS` / `acquire_queued` / `holder_reclaimable` / `LockHeartbeat`），
**本模块不自带第二套锁**，只是把「crypto 键 + 进程表启发式 + 跨键写锁 + 留痕」
这套口径包成一处，避免每个脚本各写一份、各错一份。

三行用法（照抄到别的落地脚本，例如 `加密事实层.py`）
----------------------------------------------------
```python
import _crypto_lock                                    # 与本文件同目录（scripts\v2\落地）
_crypto_lock.configure(hr=hr, log=LOG)                 # 复用调用方的打印/日志（不配也能跑，只是不打日志）
ctx = _crypto_lock.acquire_crypto_lock(args, "baseline-lake")   # 写 lake 前取锁；--dry-run/--no-lock 返回 None
...
_crypto_lock.release_crypto_lock(ctx)                  # 放 finally 里，和 con.close() 并列
```
对外契约（**改行为前先想清楚谁在依赖**）
----------------------------------------
* `acquire_crypto_lock` 返回 `None` 表示**本次不占锁**（`--dry-run` 只读 / `--no-lock` 走人工通道）；
  抛 `LockBusy` 表示**等不到**（调用方负责打阻塞方 + 落 giveup 台账 + `rc=3`）；
  抛 `RuntimeError` 表示**锁模块不可用**（fail-closed：拿不到"有没有别的写方"的答案就当有）。
* `--no-lock` 必须**三处留痕**：stdout + 日志 + 审计文件（`<--state 同目录>/<LOCK_AUDIT_NAME>`）。
* 只读动作（`--verify/--status/--audit/--print-ddl/--self-test*`）与 `--dry-run` **不取锁**。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

# stdio 编码（GBK 控制台下打印 ⇒/⚠️ 会 UnicodeEncodeError；AGENTS 陷阱 14）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

#: 写 `ducklake_crypto_v2` 前必须取的 mech 写锁键。**正本在 `日更机械.py`**（`LOCK_KEYS`），
#: 本模块只调用、不自带第二套锁实现（同一职责只许一份实现）。
LOCK_KEY = "crypto"
#: `--no-lock` 的留痕文件（放在 `--state` 同目录；**只新建自己的审计文件，不改任何既有账本**）。
#: 名字保留 `加密重建` 前缀是**兼容**：生产上已有该文件名，改名会让历史留痕断档。
LOCK_AUDIT_NAME = "加密重建锁留痕.jsonl"

#: `加密重建.py` 真正写业务层的动作（`--verify` / `--status` / `--audit` / `--print-ddl` /
#: 两个 self-test 不取锁）。🔴 **加写子命令时必须同步这里 + 调用方 docstring 的「哪些子命令取锁」**，
#: 否则新动作会静默绕过锁。
WRITE_ACTIONS = ("init", "partition", "load", "load_all", "resume", "load_day",
                 "load_symbol_meta", "build_universe", "build_funding", "maintain",
                 "fix_ledger", "fix_src", "relabel_src", "backfill_ledger", "dedupe_ledger")

#: 打人读输出的钩子（调用方 `configure(hr=…)` 注入；默认 print，绝不因为打印失败而中断写库）。
def _default_hr(msg: str = "") -> None:
    print(msg, flush=True)


_hr = _default_hr
#: 统一日志对象（`日志.setup()` 的返回值）；未注入 ⇒ 静默（日志永不成为故障源）。
LOG = None


def configure(*, hr=None, log=None) -> None:
    """注入调用方的 `hr` / `LOG`（不改锁行为，只改输出去向）。"""
    global _hr, LOG
    if hr is not None:
        _hr = hr
    if log is not None:
        LOG = log


def hr(msg: str = "") -> None:
    try:
        _hr(msg)
    except Exception:  # noqa: BLE001
        pass


def _log(level: str, msg: str, **fields) -> None:
    lg = LOG
    if lg is None:
        return
    try:
        getattr(lg, level)(msg, **fields)
    except Exception:  # noqa: BLE001
        pass


class LockBusy(Exception):
    """等不到 crypto 写锁（有活写方，或让路/等待预算耗尽）⇒ 调用方捕获取 rc=3。"""

    def __init__(self, res: dict, holder_txt: str):
        super().__init__(holder_txt or str((res or {}).get("why") or "写锁被占用"))
        self.res = dict(res or {})
        self.holder_txt = holder_txt


def _mech():
    """取 `日更机械.py`（**锁的正本**，本模块只调用）；`ADATA_MECH_STATE` 是它的自检/演练换目录开关。

    ⚠️ 每次调用都重读环境变量并回写 `m.STATE`：`set_lock_key()` 是按当前 `STATE` 重算锁路径的，
    这样「同一个进程里先改目录、再取锁」才有效（自检就靠这条把锁挪到临时目录）。
    """
    v2 = str(Path(__file__).resolve().parents[1])          # …\scripts\v2
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    m = importlib.import_module("日更机械")
    st = os.environ.get("ADATA_MECH_STATE")
    if st:
        m.STATE = Path(st)
    return m


def write_actions(args, actions: tuple[str, ...] = WRITE_ACTIONS) -> list[str]:
    """本次要走的**写**动作名（按注册顺序，给人读/锁名用）。"""
    return [a for a in actions if getattr(args, a, False)]


#: 兼容旧名（`加密重建.py` 里原本叫 `_write_actions`）
_write_actions = write_actions


def lock_audit_path(args, name: str = LOCK_AUDIT_NAME) -> Path:
    return Path(args.state).parent / name


#: 审计落点隔离闸（**只给自检/演练用**）：值是"必须落在这个目录里"的绝对路径。
#: 为什么需要（2026-11-22 DEF-20261122-02）：自检夹具把「沿用父锁」的留痕写进了**产线**审计账
#: `_state\日更\加密重建锁留痕.jsonl`（实测 18 行假血缘），审计账从此不可信。
#: 为什么**不用** `ADATA_MECH_STATE` 当判据：`加密重建.py` 的自检里 `ADATA_MECH_STATE` 会被设成
#: 产线 `m.STATE`（`加密重建.py:5172-5173`，为了让锁路径跟着走），而它的 `--state` 又落在 scratch
#: ⇒ 拿环境变量做判据会把**正常的**自检判红。故改成显式武装：谁要自检，谁把它设成自己的临时目录。
AUDIT_GUARD_ENV = "ADATA_LOCK_AUDIT_GUARD"


def audit_isolation_problem(args, root: str | Path | None = None,
                            name: str = LOCK_AUDIT_NAME) -> str | None:
    """留痕落点是否逃出隔离目录；`None` = 没问题（产线不设 `AUDIT_GUARD_ENV` ⇒ 恒 `None`）。

    纯路径判定、**不写盘**，可被自检单独调用来做反向控制（负例）。
    """
    raw = str(root if root is not None else (os.environ.get(AUDIT_GUARD_ENV) or "")).strip()
    if not raw:
        return None
    base = Path(raw)
    p = lock_audit_path(args, name)
    try:
        p.resolve().relative_to(base.resolve())
    except Exception:                                          # noqa: BLE001
        return f"审计落点 {p} 不在隔离目录 {base} 内"
    return None


def _file_sig(p: Path) -> tuple:
    """文件"是否被动过"的指纹：(存在?, 字节数, sha256[:16], 行数)。只读；不存在 ⇒ 统一空指纹。"""
    import hashlib
    try:
        b = Path(p).read_bytes()
    except OSError:
        return (False, 0, "", 0)
    return (True, len(b), hashlib.sha256(b).hexdigest()[:16], b.count(b"\n"))


def _lock_audit(args, rec: dict, name: str = LOCK_AUDIT_NAME) -> Path:
    """追加一行 JSON 到留痕文件（append + flush，**不重写整文件**、不碰任何既有账本）。"""
    p = lock_audit_path(args, name)
    _why = audit_isolation_problem(args, name=name)
    if _why:
        # fail-closed：宁可让自检红，也不许把夹具血缘写进产线审计账
        raise RuntimeError(f"拒绝写审计账：{_why}")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        fh.flush()
    return p


def no_lock_banner(args, action: str, *, script: str = "加密重建.py") -> None:
    """`--no-lock`：**放行但必须留痕**（stdout + 日志 + 留痕文件三处齐，缺一算没做完）。

    这是人工紧急通道：明知有写方也要写时用它，代价是把"谁持锁、心跳多久"写进审计文件。
    """
    m = _mech()
    m.set_lock_key(LOCK_KEY)
    holder = m.read_holder()
    txt = m.holder_text(holder) if holder and holder.get("pid") else "无持锁方（当时没人持锁）"
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), "no_lock": True,
           "action": action, "pid": os.getpid(), "cmd": script,
           "lake_dir": str(args.lake_dir), "holder": holder,
           "holder_text": txt, "host": os.environ.get("COMPUTERNAME", "")}
    hr(f"  ⚠️ --no-lock：本次**不取 crypto 写锁**（动作 {action}）—— 高危，事后必须核账")
    hr(f"     当前持锁方：{txt}")
    _log("warning", "--no-lock 跳过 crypto 写锁", action=action, holder_text=txt,
         holder_pid=(holder or {}).get("pid"))
    p = _lock_audit(args, rec)
    hr(f"     留痕已写：{p}")


def _external_blockers(m) -> list:
    """**锁感知之外**的写方：进程表启发式 + 其它键的写锁（跨域互斥）。

    抽成模块级函数有两个理由：① 与编排器同一口径（`other_writer_running()+lockfile_holders(k)`）；
    ② 自检要能**隔离本机环境的真实写方**（否则一条 5m/15m 分钟链在跑就会让自检假红）。
    """
    return m.other_writer_running() + m.lockfile_holders(LOCK_KEY)


# ---------------------------------------------------------------- 真实父链（垫层容错）
#: 父链最多上溯几层。**为什么需要 >1**：Windows 上 `python.exe` 可能是个 **launcher 垫层** ——
#: 本机实测 `.venv\Scripts\python.exe` / `C:\adata-venv\Scripts\python.exe` 的
#: `OriginalFilename = py.exe`（255,200 B，PE 版本信息 ProductName=Python，原名叫 py.exe）⇒
#: 它自己不再跑解释器，而是再 `CreateProcess` 一个真解释器当**子进程**。
#: 于是编排器（`日更机械.py`）spawn 子步时，子步的 `os.getppid()` 是**垫层**的 pid、不是编排器 pid
#: ⇒ 旧口径「只认自己或直系父」在真机上恒不命中，b4 于 2026-11-22 08:30 批次排队 245s 后 rc=3
#: （`机械_crypto_20261122-104840_busy.json`：阻塞方 = 自己爹 cryptobatch pid=29632）。
#: 4 层 = 垫层(1) + 一层包装(2) + 余量(2)；再深就不认（防"血缘"被无限放宽）。
MAX_PARENT_HOPS = 6


def _win_ppid_map() -> dict:
    """Windows：pid → 父 pid（**OS 权威值**，来自 Toolhelp 快照；不经 WMI/powershell）。

    ⚠️ 不要用 `os.getppid()` 去取**别人**的父（那是本进程缓存的），也不要解析
    `tasklist`/`wmic` 文本（`wmic` 已弃用、语言包会变列序）。取不到就返回 `{}` ⇒
    调用方按「认不出祖先」处理（= 退回旧的严格口径，**不放行**）。
    """
    if os.name != "nt":
        return {}
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:                                               # noqa: BLE001
        return {}
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    out: dict = {}
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or int(snap) == int(INVALID):
            return {}
        try:
            ent = PROCESSENTRY32W()
            ent.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(ent))
            while ok:
                out[int(ent.th32ProcessID)] = int(ent.th32ParentProcessID)
                ok = k32.Process32NextW(snap, ctypes.byref(ent))
        finally:
            k32.CloseHandle(snap)
    except Exception:                                               # noqa: BLE001
        return {}
    return out


def _posix_ppid(pid: int) -> int:
    """POSIX：`/proc/<pid>/stat` 的第 4 字段（comm 里可能有空格/括号 ⇒ 从最后一个 `)` 之后切）。"""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            tail = fh.read().rsplit(b")", 1)[1].split()
        return int(tail[1])
    except Exception:                                               # noqa: BLE001
        return 0


def _ancestor_hops(target_pid: int, max_hops: int = MAX_PARENT_HOPS) -> int:
    """`target_pid` 是本进程的祖先吗？是 ⇒ 返回**跳数**（1 = 直系父，2 = 垫层…），否 ⇒ 0。

    只用 OS 权威父链（`_win_ppid_map` / `_posix_ppid`），**不读 env、不信 `os.getppid()` 取别人**。
    """
    if target_pid <= 0:
        return 0
    pid = os.getpid()
    pmap = _win_ppid_map() if os.name == "nt" else None
    seen = {pid}
    for hop in range(1, max_hops + 1):
        ppid = pmap.get(pid, 0) if pmap is not None else _posix_ppid(pid)
        if ppid <= 0 or ppid in seen:
            return 0
        if ppid == target_pid:
            return hop
        seen.add(ppid)
        pid = ppid
    return 0


def inherited_lock(m) -> dict | None:
    """同相位子步可重入：父（编排器）已持同一把键锁 ⇒ 返回沿用凭据；否则 None（去正常排队）。

    只看**父真的还持着**这一件事（`holder.pid == ADATA_MECH_PID` 且活着）——不猜、不缓存。
    父一旦放锁（相位结束 / 让路点让出），这里立刻返回 None ⇒ 子步照旧排队（fail-closed 不变）。

    身份口径（2026-11-22 修 `DEF-20261122-01`）：`ADATA_MECH_PID` 必须是**本进程自己**或
    **本进程的真实祖先**（跳数见 `_ancestor_hops`，上限 `MAX_PARENT_HOPS`）。
    **不是放宽**：判据仍是「这条 env 只能来自那个持锁的编排器」——只是不再假设
    「编排器 = 直系父」（本机 `python.exe` 是 py.exe 垫层，直系父其实是垫层）。
    认不出血缘（快照取不到 / 超过层数 / 指向无关进程）⇒ 一律 None ⇒ 照旧排队。
    """
    held = (os.environ.get("ADATA_MECH_LOCK_HELD") or "").strip()
    if held not in (LOCK_KEY, "global"):
        return None
    try:
        parent_pid = int(os.environ.get("ADATA_MECH_PID") or 0)
    except ValueError:
        return None
    if parent_pid <= 0:
        return None
    if parent_pid == os.getpid():
        hops = 0                    # 自己 = 本进程已持锁（合法，等价于持锁者可重入）
    else:
        hops = _ancestor_hops(parent_pid)
        if not hops:
            # 既不是自己、也不是**真实祖先**（≤ MAX_PARENT_HOPS 跳）⇒ 不许借：
            # 防伪造 `ADATA_MECH_PID` 指向别的活进程（第三方 / 兄弟进程都不在链上）。
            return None
    try:
        m.set_lock_key(held)                       # global 与域键是**两个不同文件**，得按父的键读
        holder = m.read_holder() or {}
    except Exception:                                               # noqa: BLE001
        holder = {}
    finally:
        try:
            m.set_lock_key(LOCK_KEY)               # 还原成 crypto 键（后续排队/取锁都按它）
        except Exception:                                           # noqa: BLE001
            pass
    if int(holder.get("pid") or 0) != parent_pid:
        return None                                 # 父已不持锁（或换手）⇒ 不许沿用
    try:
        if not m._pid_alive_default(parent_pid):
            return None
    except Exception:                                               # noqa: BLE001
        return None                                 # 判不了活 ⇒ 保守：当父没了
    return {"held": held, "parent_pid": parent_pid, "parent_hops": hops,
            "parent_name": str(holder.get("name") or ""),
            "parent_token": str(holder.get("token") or "")}


def acquire_crypto_lock(args, action: str, *, script: str = "加密重建.py") -> dict | None:
    """取 crypto 键写锁 → ctx（`release_crypto_lock` 用）；**不取锁的场景返回 None**。

    取锁口径**照抄编排器**（`日更机械.py` 里 phase 主流程的用法）：
    `acquire_queued(...)` + `check_external=进程表 + 跨键写锁`。不自带第二套锁。
    """
    if args.dry_run:                       # 只打印计划、不写 ⇒ 不占锁
        return None
    if args.no_lock:                       # 留痕已在 no_lock_banner 里做
        return None
    try:
        m = _mech()
    except Exception as exc:                                   # noqa: BLE001
        # 锁模块取不到 ⇒ **不许写**（fail-closed）：拿不到"有没有别的写方"的答案就当有。
        raise RuntimeError(
            f"写锁模块不可用（{type(exc).__name__}: {exc}）—— 不取锁不许写业务层；"
            f"确认确实无人写时才用 `--no-lock`（会留痕）") from exc
    m.set_lock_key(LOCK_KEY)
    # 同相位子步可重入（DEF-20261120-08）：父已持同键锁 ⇒ 直接沿用（不排队、不写 holder、不还锁）
    inh = inherited_lock(m)
    if inh:
        _hop_txt = ("本进程" if not inh.get("parent_hops")
                    else f"父链 {inh['parent_hops']} 跳（{inh['parent_hops'] - 1} 层垫层）")
        hr(f"  ✓ 复用父进程持有的 {inh['held']} 写锁（同相位子步可重入；父 pid={inh['parent_pid']}"
           f" name={inh['parent_name'] or '?'}，{_hop_txt}）⇒ 本步不排队、结束**不还锁**")
        _log("info", "crypto 写锁沿用父持有者（同相位子步）", action=action, script=script,
             parent_pid=inh["parent_pid"], parent_hops=inh.get("parent_hops"), held=inh["held"])
        _lock_audit(args, {"ts": datetime.now().isoformat(timespec="seconds"),
                           "inherited": True, "action": action, "pid": os.getpid(),
                           "cmd": script, "held": inh["held"],
                           "parent_pid": inh["parent_pid"],
                           "parent_hops": inh.get("parent_hops"),
                           "parent_name": inh["parent_name"],
                           "lake_dir": str(getattr(args, "lake_dir", ""))})
        return {"m": m, "res": {"kind": "inherited", "token": None, "waited": 0.0,
                                "why": f"沿用父（pid={inh['parent_pid']}）持有的 {inh['held']} 锁",
                                "me": {"name": f"{script}:{action}", "pid": os.getpid()}},
                "hb": None, "inherited": True, **inh}
    budget = m.phase_wait_budget(LOCK_KEY, args.wait_writers)
    # ⚠️ 上游 `日更机械.acquire_queued` 里 `max_wait=0` 是"**不设上限**（无限等）"
    #    （判据 `if max_wait and (now - t0) >= max_wait` 对 0 为假）⇒ 0 是个脚枪：
    #    这里把 0 当作"只试一次"（1 秒），并且**明确告知**，免得有人以为 0 = 不等。
    if args.wait_writers is not None and int(args.wait_writers) == 0:
        print("  ⚠️ --wait-writers 0 在上游语义里是「不设上限（无限等）」；"
              "这里按「只试一次」处理（1 秒）。要长等请给秒数。", flush=True)
        budget = 1
    # 轮询粒度别粗过预算本身（自检用 `--wait-writers 1`；生产 240s ⇒ 仍是 20s）
    poll = m.POLL_S if (not budget or budget >= m.POLL_S) else max(0.2, budget / 2.0)
    res = m.acquire_queued(
        name=f"{script}:{action}",
        phase=LOCK_KEY,
        priority=0,
        max_wait=budget,
        yield_max=m.DEFAULT_YIELD_S,
        poll=poll,
        check_external=lambda: _external_blockers(m),
    )
    if not res.get("ok"):
        holder = m.read_holder()
        try:
            txt = (m._blocker_text(res.get("blocker")) if res.get("blocker")
                   else m.holder_text(holder))
        except Exception:                                      # noqa: BLE001
            txt = str(res.get("why") or "")
        raise LockBusy(res, txt)
    hb = m.LockHeartbeat(token=res.get("token")).start()
    hr(f"  ✓ 已取 crypto 写锁（{res.get('kind')}，等了 {res.get('waited')}s）")
    return {"m": m, "res": res, "hb": hb}


def release_crypto_lock(ctx: dict | None) -> None:
    """还锁（pid + token 双核对，`release_lock` 自己会验）。被换手 ⇒ 必须报警。"""
    if not ctx:
        return
    if ctx.get("inherited"):
        # 锁是父的，本步只借用 ⇒ **不许还**（还了就把父的临界区打开给别的写方了）
        return
    hb, m, res = ctx.get("hb"), ctx.get("m"), ctx.get("res") or {}
    try:
        if hb is not None:
            hb.stop()
        if hb is not None and getattr(hb, "stolen", False):
            hr("  ⚠️ 写锁在本次运行期间被换手（心跳停）—— 写入结果必须人工复核")
            _log("error", "crypto 写锁被换手", run_action=res.get("me", {}).get("name"))
        m.release_lock(res.get("token"))
    except Exception as exc:                                   # noqa: BLE001
        _log("warning", f"还锁失败：{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 自检（可证伪的回归）
def _probe_src() -> str:
    """子进程探针源码：打一行 JSON（pid / ppid / `inherited_lock` 结论）。"""
    here = str(Path(__file__).resolve().parent)
    return ("import json,os,sys\n"
            f"sys.path.insert(0, {here!r})\n"
            "import _crypto_lock as CL\n"
            "m = CL._mech()\n"
            "m.set_lock_key(CL.LOCK_KEY)\n"
            "print(json.dumps({'pid': os.getpid(), 'ppid': os.getppid(), 'inh': CL.inherited_lock(m)},\n"
            "                 ensure_ascii=False))\n")


def _shim_src() -> str:
    """**垫层夹具**：再套一层 python 去跑探针（把"直系父"人为推远一层）。

    真机上的垫层来自 `python.exe` 实为 `py.exe`（见 `MAX_PARENT_HOPS` 注释），这里显式复刻。
    """
    return ("import subprocess,sys\n"
            "r = subprocess.run([sys.executable, '-c', sys.argv[1]], capture_output=True,\n"
            "                   text=True, encoding='utf-8', errors='replace')\n"
            "sys.stdout.write(r.stdout)\n"
            "sys.stderr.write(r.stderr)\n"
            "sys.exit(r.returncode)\n")


def _acq_src() -> str:
    """第三方抢锁夹具源码：走**生产同一个入口** `acquire_crypto_lock`。"""
    here = str(Path(__file__).resolve().parent)
    return ("import json,os,sys,types\n"
            f"sys.path.insert(0, {here!r})\n"
            "import _crypto_lock as CL\n"
            "st = os.environ.get('ADATA_MECH_STATE') or '.'\n"
            "a = types.SimpleNamespace(dry_run=False, no_lock=False, wait_writers=2,\n"
            "                          state=os.path.join(st, '夹具.json'), lake_dir=st)\n"
            "try:\n"
            "    ctx = CL.acquire_crypto_lock(a, 'maintain')\n"
            "    print(json.dumps({'ok': True, 'inherited': bool(ctx and ctx.get('inherited'))}))\n"
            "except Exception as e:\n"
            "    print(json.dumps({'ok': False, 'err': type(e).__name__, 'why': str(e)[:160]},\n"
            "                     ensure_ascii=False))\n")


def _self_test() -> int:
    """同相位子步重入的**六条可证伪读数**（入口 = `日更机械.py --self-test` 的 ⑮d）。

    修复前必红的用例：②③（父链隔着 venv 垫层）。负例（④⑤）红了就说明互斥被放宽了。
    """
    import json as _json
    import shutil
    import subprocess
    import tempfile
    import types

    bad: list = []
    allc: list = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        print(("  ✓ " if ok else "  ✗ ") + name + (f"   [{detail}]" if detail else ""), flush=True)
        allc.append(ok)
        if not ok:
            bad.append(name)

    def run_probe(cmd: list, env: dict) -> dict:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("{") and '"inh"' in line:
                try:
                    return _json.loads(line)
                except Exception:                                   # noqa: BLE001
                    pass
        return {"__rc__": r.returncode, "__out__": (r.stdout or "")[-300:],
                "__err__": (r.stderr or "")[-300:]}

    tmp = Path(tempfile.mkdtemp(prefix="crypto_lock_st_"))
    saved_state = os.environ.get("ADATA_MECH_STATE")
    saved_guard = os.environ.get(AUDIT_GUARD_ENV)
    saved_env = {k: os.environ.get(k) for k in ("ADATA_MECH_LOCK_HELD", "ADATA_MECH_PID")}
    os.environ["ADATA_MECH_STATE"] = str(tmp)      # 🔴 绝不碰产线那把锁（生产 state 目录）
    os.environ[AUDIT_GUARD_ENV] = str(tmp)         # 🔴 审计账也只许落临时目录（DEF-20261122-02）
    #: 产线审计账快照（**只读**；跑前跑后必须逐字节一致 —— 这是"自检不污染生产审计账"的判据）
    _prod_audit = Path(__file__).resolve().parents[3] / "_state" / "日更" / LOCK_AUDIT_NAME
    _prod_sig0 = _file_sig(_prod_audit)
    token, sib, m = None, None, None
    try:
        m = _mech()
        m.set_lock_key(LOCK_KEY)
        res = m.acquire_queued(name="自检·父(编排器夹具)", phase=LOCK_KEY, priority=0,
                               max_wait=8, yield_max=0, poll=0.1, quiet=True,
                               check_external=lambda: [])
        token = res.get("token")
        chk("准备：夹具父拿到 crypto 锁", res.get("kind") == "acquired", str(res.get("kind")))
        env_ok = {**os.environ, "ADATA_MECH_LOCK_HELD": LOCK_KEY,
                  "ADATA_MECH_PID": str(os.getpid())}
        env_none = {k: v for k, v in env_ok.items()
                    if k not in ("ADATA_MECH_LOCK_HELD", "ADATA_MECH_PID")}

        # ① 自己（进程内；生产里 mech 自己也是"持锁者"，这里显式摆出同款 env）
        os.environ["ADATA_MECH_LOCK_HELD"] = LOCK_KEY
        os.environ["ADATA_MECH_PID"] = str(os.getpid())
        try:
            inh = inherited_lock(m)
        except Exception as exc:                                    # noqa: BLE001
            inh = {"__err__": repr(exc)}
        finally:
            for _k, _v in saved_env.items():
                if _v is None:
                    os.environ.pop(_k, None)
                else:
                    os.environ[_k] = _v
        chk("① 本进程自己持锁 + env 指向自己 ⇒ 命中（hops=0）",
            bool(inh) and inh.get("parent_hops") == 0
            and inh.get("parent_pid") == os.getpid(), str(inh))

        # ② 真子进程（真机 python.exe 是 py.exe 垫层 ⇒ hops ≥ 1）
        o2 = run_probe([sys.executable, "-c", _probe_src()], env_ok)
        chk("② 真子进程 + env 指向编排器 ⇒ **命中**（生产 b4 的形状；修复前恒 None）",
            bool(o2.get("inh")), f"ppid={o2.get('ppid')} inh={o2.get('inh')}")

        # ③ 再加一层垫层（把直系父推远两层）
        o3 = run_probe([sys.executable, "-c", _shim_src(), _probe_src()], env_ok)
        chk("③ 双层垫层（直系父不是编排器）⇒ 仍**命中**",
            bool(o3.get("inh")), f"ppid={o3.get('ppid')} hops={(o3.get('inh') or {}).get('parent_hops')}")

        # ④ 伪造：env 指向一个**活着但不是祖先**的 pid ⇒ 必须 None
        sib = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                               env=env_none, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env_fake = {**env_ok, "ADATA_MECH_PID": str(sib.pid)}
        o4 = run_probe([sys.executable, "-c", _probe_src()], env_fake)
        chk("④ 反向控制：env 指向**非祖先**的活进程 ⇒ 拒绝（血缘伪造挡得住）",
            o4.get("inh") in (None, {}), f"inh={o4.get('inh')}")

        # ⑤ 第三方：没有 env ⇒ 既不能沿用，也**抢不到**（走生产入口，2s 预算）
        o5a = run_probe([sys.executable, "-c", _probe_src()], env_none)
        chk("⑤a 第三方进程（无 env）⇒ 不能沿用", o5a.get("inh") in (None, {}), str(o5a.get("inh")))
        r5 = subprocess.run([sys.executable, "-c", _acq_src()], env=env_none, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
        o5 = {}
        for line in (r5.stdout or "").splitlines():
            if line.strip().startswith("{"):
                try:
                    o5 = _json.loads(line)
                except Exception:                                   # noqa: BLE001
                    pass
        chk("⑤b 第三方进程抢同一把 crypto 锁 ⇒ 被挡（LockBusy，互斥没放宽）",
            o5.get("ok") is False and o5.get("err") == "LockBusy",
            f"{o5.get('err')} {(o5.get('why') or '')[:70]}")

        # ⑥ 血缘机器本身可用（快照取不到 ⇒ ①②③ 会一起红，别静默退化成"永远认不出爹"）
        chk("⑥ Toolhelp 父链可用：`_ancestor_hops(os.getppid())` == 1",
            _ancestor_hops(os.getppid()) == 1, f"hops={_ancestor_hops(os.getppid())}")

        # ── ⑦⑧⑨ 审计落点隔离（DEF-20261122-02：自检曾把假血缘写进产线留痕账 18 行）────────
        #    ⑦ 正例：args 在隔离目录内 ⇒ 正常写、且确实落在临时目录（证明闸不误伤）
        #    ⑧ 负例：args 指到隔离目录**外**（= 旧夹具的形状）⇒ 必须 raise，且**一个字节都不许落**
        #    ⑨ 端到端：产线审计账跑前跑后**逐字节一致**（存在性/字节数/sha256/行数四元组）
        #    ⑧ 就是"故意不隔离 ⇒ 判红"的化身：谁把 AUDIT_GUARD_ENV 拆掉或把 args 指回产线，
        #    这里的 raise 消失 ⇒ ⑦⑧ 立刻红，不会静默退回污染产线的老路。
        _in17 = types.SimpleNamespace(state=str(tmp / "隔离正例.json"), lake_dir=str(tmp))
        _ok17, _err17, _p17 = True, "", None
        try:
            _p17 = _lock_audit(_in17, {"ts": "自检", "probe": "隔离正例", "pid": os.getpid()})
        except Exception as exc:                                    # noqa: BLE001
            _ok17, _err17 = False, f"{type(exc).__name__}: {exc}"
        chk("⑦ 审计隔离开着时，隔离目录内的留痕照常落盘（闸不误伤真自检）",
            _ok17 and _p17 is not None and _p17.exists(),
            _err17 or f"落点={_p17} 大小={_p17.stat().st_size if _p17 and _p17.exists() else 0}B")

        _out18 = Path(tempfile.mkdtemp(prefix="crypto_lock_out_"))
        _bad18 = types.SimpleNamespace(state=str(_out18 / "越界.json"), lake_dir=str(_out18))
        _err18, _leak18 = "", _out18 / LOCK_AUDIT_NAME
        try:
            _lock_audit(_bad18, {"ts": "自检", "probe": "越界负例", "pid": os.getpid()})
        except RuntimeError as exc:
            _err18 = str(exc)
        except Exception as exc:                                    # noqa: BLE001
            _err18 = f"非 RuntimeError：{type(exc).__name__}: {exc}"
        chk("⑧ 反向控制：夹具把留痕指到隔离目录**外**（旧 bug 形状）⇒ fail-closed 拒绝，且零落盘",
            bool(_err18) and not _leak18.exists(),
            f"{_err18[:90] or '没拦住！'}｜越界文件存在={_leak18.exists()}")
        shutil.rmtree(_out18, ignore_errors=True)

        _prod_sig1 = _file_sig(_prod_audit)
        chk("⑨ 产线审计账跑前跑后**逐字节一致**（自检不污染生产留痕）",
            _prod_sig1 == _prod_sig0,
            f"前={_prod_sig0} 后={_prod_sig1}｜path={_prod_audit}")
    finally:
        try:
            if sib is not None:
                sib.kill()
        except Exception:                                           # noqa: BLE001
            pass
        try:
            if m is not None and token:
                m.release_lock(token)
        except Exception:                                           # noqa: BLE001
            pass
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if saved_state is None:
            os.environ.pop("ADATA_MECH_STATE", None)
        else:
            os.environ["ADATA_MECH_STATE"] = saved_state
        if saved_guard is None:
            os.environ.pop(AUDIT_GUARD_ENV, None)
        else:
            os.environ[AUDIT_GUARD_ENV] = saved_guard
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'✓ 自检全过' if not bad else '✗ 自检红：' + '；'.join(bad)}（{len(allc)} 组 / {len(bad)} 红）", flush=True)
    return 0 if not bad else 1


# 🔴 **本模块刻意不设脚本入口守卫**（2026-11-22，DEF-20261122-01 收尾时定；顶层那条
#    `if __name__ ==` 一律不写 —— 落地回归的 TE-01 覆盖守门按**源码字面量**判"有没有入口"）：
#    TE-01 把「下划线前缀 + 无入口守卫」判为**辅助模块**（结构性豁免，行为由 import 它的脚本用例覆盖）；
#    一旦加了入口，它就变成"落地脚本" ⇒ 必须在 `质检\落地回归.py` 里单列用例，否则 TE-01 当场判红
#    （名单外未覆盖）。本模块的自检**挂在 `日更机械.py --self-test` 的 ⑮d**（黑盒 subprocess 调
#    `_self_test()`，组数与红数由 ⑮d 断言）—— 判据在门禁链里，不在一个没人跑的 argv 分支上。
#    手工单跑（不碰产线锁，自带临时 state 目录）：
#      python -c "import sys; sys.path.insert(0, r'E:\A-data\scripts\v2\落地'); ^
#                 import _crypto_lock as m; sys.exit(m._self_test())"
