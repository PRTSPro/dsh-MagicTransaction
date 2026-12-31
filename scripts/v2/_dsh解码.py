# -*- coding: utf-8 -*-
r"""DSH 会话 -> （① 会话归档 + ② 操作台账 NDJSON）（**隔离 python 运行**，需要 zstandard）

一个解码器两个产物（2026-10-12 合并；合并前 = dsh-session-miner 的 提取.py + 操作台账的 _dsh解码.py）：
  ① **会话归档**（资产，落 <仓库根>\dsh_sessions\）：对话\<sid>.md + 轨迹\<sid>.jsonl + 更新 状态.json
     —— 给人/Agent 回看整段对话用；
  ② **操作台账**（落统一日志 logs\）：每行一条 NDJSON（tool/ptc-dispatch = 真动作，自带结果文本）
     —— 给"谁在什么时候对本项目做了什么、结果如何"用。
两者共用同一份解码结果，避免重复解压（会话是 zstd 压缩的 v4 事件流）。

🔴 **只收 E:\A-data 这一个工作区**（用户 2026-10-12 明确要求："不要把其他的混进来"）：
  · 源目录默认就是按工作区编码出来的那一个（~/.dsh/sessions/--E-A-data--），**不是** .dsh/sessions/*；
  · 再加一道**纵深防御**：逐会话校验 session 事件里的 cwd 必须落在工作区内（--workspace）；
    缺 cwd 的按目录名判。被判"非本工作区"的会话**跳过并计数上报**（不静默）；
  · 实测本机 .dsh\sessions 下有 13 个工作区（--F-A-data-- 237 段、--D-... 若干）—— 一个都不许进来。

为什么必须用隔离解释器：项目自包含 venv **不装 zstandard**（技能铁律：不为解码污染项目 venv）⇒
本脚本由 回看.py 以子进程方式用隔离 python（ADATA_ISO_PY 可覆盖）拉起，只往 stdout 吐 NDJSON。
**只读** .dsh\sessions，绝不写源目录。

用法（一般由 回看.py ingest 调用）：
  $ISO scripts\v2\_dsh解码.py --archive E:\A-data\dsh_sessions --state E:\A-data\logs\.ops_state.json
       [--since 2026-10-12] [--full] [--dry-run] [--no-archive] [--keep-harness]
输出：NDJSON（每条一个操作 / 每会话一条 _session 元数据），末行 _summary。
"""
from __future__ import annotations

import argparse
import collections
import datetime
import glob
import hashlib
import json
import os
import sys

BT = chr(96)                                   # 反引号（归档 md 的格式要与既有文件逐字一致）
CST = datetime.timezone(datetime.timedelta(hours=8))

# 🔴 会话文件格式版本（2026-10-19 加护栏，缺陷单 DEF-20261019-03 连带项）：本解码器只认 v4。
# DSH 升级会把格式号 +1（v0 → v3 → v4 都实际发生过）⇒ 下面的 glob 会**静默匹配不到任何文件**：
# 归档照常写、水位照常推进、门禁照绿，而"内容是空的"只有人眼能发现。
# 判据 = main() 里的格式漂移护栏：源里有会话文件、但全是更高版本 ⇒ **rc=2 明确报错**，不静默。
SESSION_FORMAT_VERSION = 4


def _session_format_version(path: str) -> int:
    """认会话文件名里的格式号：`session.jsonl.zstd`→0，`session.v4.jsonl.zstd`→4，不认识→-1。"""
    name = os.path.basename(path)
    if name == "session.jsonl.zstd":
        return 0
    if name.startswith("session.v") and name.endswith(".jsonl.zstd"):
        mid = name[len("session.v"):-len(".jsonl.zstd")]
        return int(mid) if mid.isdigit() else -1
    return -1

# 🔴 **stdout 一律 UTF-8**（2026-10-13 接续轮修的真 bug）：本脚本往 stdout 吐 NDJSON，
#    内含 `✓` 这类非 GBK 字符；而 Windows 下以子进程（`回看.py ingest`）拉起时 stdout 默认是
#    **cp936(GBK)** ⇒ `print(...)` 直接 `UnicodeEncodeError: 'gbk' codec can't encode character
#    '\u2713'`，**整条 ingest 链被一个勾号打断**（当时的绕法是 `PYTHONIOENCODING=utf-8`，
#    而"得靠环境变量才不崩"本身就是缺陷）。`reconfigure` 对已是 UTF-8 的场景是 no-op。
#    ⚠️ 只改编码、**不改换行**（NDJSON 每行一条，换行语义由调用方解析）。
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                              # noqa: BLE001 —— 老 Python/被重定向为管道时忽略
    pass
WS_DEFAULT = r"E:\A-data"
ARCHIVE_DEFAULT = r"E:\A-data\dsh_sessions"
# 纯 harness 内部动作（对项目无副作用）默认不记；要记加 --keep-harness
HARNESS_TOOLS = {"todo_write", "list_agents", "ask_user_question", "get_goal", "update_goal",
                 "create_goal", "exit_plan_mode", "job_list", "wait_agent", "present", "read_image"}
# 这些工具的参数里带**文件内容**，只记长度不记内容（内容可能很大、也可能含密钥）
CONTENT_KEYS = ("content", "new_string", "old_string", "code", "text")


def iso(ms) -> str:
    try:
        return datetime.datetime.fromtimestamp(ms / 1000, CST).isoformat(timespec="milliseconds")
    except Exception:
        return ""


def fmt_ts(ms) -> str:
    try:
        return datetime.datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def trunc(s, n: int) -> str:
    s = s if isinstance(s, str) else str(s)
    return s if len(s) <= n else s[:n] + "…(%d 字)" % len(s)


def head_tail(s: str, n: int = 200) -> str:
    s = (s or "").strip()
    if len(s) <= 2 * n + 20:
        return s
    return s[:n] + " … " + s[-n:]


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for c in content:
        if isinstance(c, dict):
            if isinstance(c.get("text"), str):
                parts.append(c["text"])
            elif c.get("type") == "image":
                parts.append("[image]")
        elif isinstance(c, str):
            parts.append(c)
    return "\n".join(parts)


def slim_args(name: str, args) -> dict:
    """参数瘦身：字符串截断；文件内容类字段只留长度（不把内容写进日志）。"""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            return {"_raw": trunc(args, 300)}
    if not isinstance(args, dict):
        return {"_raw": trunc(json.dumps(args, ensure_ascii=False), 300)}
    out = {}
    for k, v in args.items():
        if k in CONTENT_KEYS:
            out[k + "_chars"] = len(v) if isinstance(v, str) else 0
            continue
        if isinstance(v, str):
            out[k] = trunc(v, 300)
        elif isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        else:
            out[k] = trunc(json.dumps(v, ensure_ascii=False), 200)
    return out


def arg_summary(args, n: int = 220) -> str:
    if isinstance(args, str):
        return trunc(args, n)
    try:
        return trunc(json.dumps(args, ensure_ascii=False), n)
    except Exception:
        return trunc(str(args), n)


def norm(p: str) -> str:
    return str(p or "").replace("/", "\\").rstrip("\\").lower()


def ws_dir_name(ws: str) -> str:
    r"""DSH 把工作区路径编码成目录名：E:\A-data -> --E-A-data--。

    ⚠️ 是**连续分隔符折叠成一个 -**，不是逐个替换（2026-10-12 实测踩过：
    逐个替换算出 --E--A-data-- ⇒ 源目录找不到、静默 0 条）。
    实测样例：C:\Users\<user> -> --C-Users-<user>--。
    """
    import re
    body = re.sub(r"[:\\/]+", "-", str(ws)).strip("-")
    return "--%s--" % body


def in_workspace(cwd: str, ws: str) -> bool:
    c, w = norm(cwd), norm(ws)
    return bool(c) and (c == w or c.startswith(w + "\\"))


def atomic_json(path: str, obj) -> bool:
    """原子写 JSON（写临时文件 -> os.replace），**带重试且不致命**。

    ⚠️ 2026-10-12 实测踩过：os.replace 撞上**并发读者**（门禁 O1 正在读 .ops_state.json）会抛
    PermissionError（Windows 上 Python 打开文件不带 FILE_SHARE_DELETE）⇒ 解码器 rc=1 ⇒ 整条采集判失败
    （症状：计划任务返回 1，但手动重跑就好）。水位只是"省一次重扫"的优化 ⇒ 写不进去**不该算失败**。
    """
    import time as _t
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    for i in range(5):
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
            return True
        except Exception:
            _t.sleep(0.15 * (i + 1))
    try:
        os.unlink(tmp)
    except Exception:
        pass
    return False


def decode(path: str) -> str:
    import zstandard                                      # 只在隔离解释器里有
    with open(path, "rb") as fh:
        return zstandard.ZstdDecompressor().stream_reader(fh).read().decode("utf-8", "replace")


# ---------------------------------------------------------------- 单会话扫描
def scan_session(fp: str, sid: str, ws: str, keep_harness: bool) -> dict:
    """解一个会话 -> {meta, conv(归档 md 的行), traces(轨迹 jsonl 记录), ops(操作台账记录)}。"""
    raw = decode(fp)
    starts, parents = {}, {}
    meta = {"id": sid}
    n_user = n_asst = n_call = n_ptc = 0
    ptc_tools, topcall_tools = collections.Counter(), collections.Counter()
    title = None
    first_user = None
    times = []
    conv, traces, ops = [], [], []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        d = o.get("data") or {}
        tm = o.get("time") or 0
        if isinstance(tm, (int, float)) and tm:
            times.append(tm)
        if t == "session":
            meta["cwd"] = o.get("cwd")
            meta["createdAt"] = o.get("createdAt")
            meta["origin"] = o.get("origin")
            meta["parentSession"] = o.get("parentSession")
            # 会话创建时的**初始**预设（实测多为 "ptc"，即"还没选"）
            meta["preset"] = o.get("agentPreset")
        elif t == "agent-preset/selected":
            # 🔴 **用户选定/切换的模式**（权威）—— 优先于 session 的创建快照值。
            #
            # DSH 预设全景（2026-10-13 实测，**别把 ptc 当"未选/占位"**）：
            #   原生 4 个（中文名取自 DSH 自带 UI 文案 `dsh-client-ui-agent-preset/lib/client.js`）：
            #     `standard` 标准模式 · `ptc` **PTC 模式**（"更适合批量调用工具…"）
            #     · `minimal` 极简模式 · `cordis` **创造模式**（"编写插件、组合工具与提示词创建自己的模式"）
            #   本仓 2 个：`dev` 开发模式（**改造自原生「创造模式」**：33/33 插件相同、只换 persona）
            #     · `prod` 生产模式（dev 去掉 tool-cordis、加上 tool-presentation）
            #
            # 为什么必须优先 selected：**新建会话**的 `session.agentPreset` 是创建瞬间的默认值
            # （实测多为 `ptc`），而用户在任务开始处选的是 dev/prod ⇒ 只看 session 会**判错模式**
            # （实测：老板的生产会话 session=ptc / selected=prod；本开发会话 session=ptc / selected=dev）。
            # ⚠️ 但**老会话**（该 selected 事件出现之前，约 2026-10-11 前）没有它，
            # 那时 `session.agentPreset` 就是**当时真实用的原生预设**（实测有 standard/cordis/ptc）
            # ⇒ 不能一律说"session 值不可信"，故 `preset_source` 显式记录来源、由人判读。
            sel = d.get("agentPreset")
            if sel:
                meta["preset"] = sel
                meta["preset_source"] = "selected"      # 显式记录来源，便于判读可靠性
        elif t == "permission/preset":
            meta["permission_preset"] = d.get("preset")  # danger-full-access 等（**不是**模式）
        elif t == "session/title" and not title:
            title = d.get("title")
        elif t == "user/message":
            n_user += 1
            txt = text_of(d.get("content", ""))
            if first_user is None:
                first_user = txt[:140].replace("\n", " ")
            conv.append("### 用户\n" + txt)
        elif t == "assistant/message":
            n_asst += 1
            conv.append("### 助手\n" + text_of((d.get("message") or {}).get("content", "")))
        elif t == "tool/call":
            n_call += 1
            nm = d.get("name")
            if nm:
                topcall_tools[nm] += 1
            parents[d.get("callId")] = (d.get("turn"), d.get("step"), nm, tm)
            traces.append({"session": sid, "time": tm, "kind": "call", "name": nm,
                           "args": arg_summary(d.get("arguments"))})
        elif t == "tool/ptc-dispatch-start":
            starts[d.get("subCallId")] = tm
        elif t == "tool/ptc-dispatch":
            n_ptc += 1
            nm = d.get("name")
            if nm:
                ptc_tools[nm] += 1
            traces.append({"session": sid, "time": tm, "kind": "ptc", "name": nm,
                           "args": arg_summary(d.get("arguments")), "isError": d.get("isError")})
            if (not keep_harness) and (nm in HARNESS_TOOLS):
                continue
            t0 = starts.get(d.get("subCallId")) or tm
            par = parents.get(d.get("parentCallId")) or (None, None, None, None)
            res = text_of(d.get("content"))
            ops.append({"sid": sid, "op_ts": iso(t0), "op_ms": t0, "tool": nm, "ok": not bool(d.get("isError")),
                        "dur_ms": max(0, int(tm - t0)) if t0 else None, "turn": par[0], "step": par[1],
                        "top": par[2], "args": slim_args(nm, d.get("arguments")),
                        "result_len": len(res), "result": head_tail(res), "sub": d.get("subCallId")})
    meta.update(n_user=n_user, n_asst=n_asst, n_call=n_call, n_ptc=n_ptc, title=title,
                first_user=first_user, ptc_tools=dict(ptc_tools), topcall_tools=dict(topcall_tools),
                tmin=min(times) if times else None, tmax=max(times) if times else None,
                preset=meta.get("preset"),            # dev / prod / cordis / standard / ptc(初始)
                preset_source=meta.get("preset_source") or ("session" if meta.get("preset") else None),
                processed_at=datetime.datetime.now(CST).isoformat(timespec="seconds"))
    return {"meta": meta, "conv": conv, "traces": traces, "ops": ops}


def preset_label(meta: dict) -> str:
    """模式标签（人读）：dev=开发 / prod=生产 / 其他原样 / 未知显式标出。

    ⚠️ **不许把"未记录"猜成 dev 或 prod** —— 老会话没有 `agent-preset/selected` 事件，
    猜错会让"按模式复盘"拿到错样本（比不报更坏）。
    """
    p = meta.get("preset")
    if not p or p == "ptc":
        return "未知（该会话未记录 agent-preset/selected）"
    name = {"dev": "开发模式", "prod": "生产模式"}.get(p, p)
    src = meta.get("preset_source")
    return name + ("（selected）" if src == "selected" else "（初始值）")


def conv_md(meta: dict, conv: list) -> str:
    head = ["# %s — %s%s%s" % (meta.get("title") or "(无标题)", BT, meta["id"], BT),
            "- 时间：%s ｜ 来源：%s" % (fmt_ts(meta.get("createdAt") or meta.get("tmin")), meta.get("origin") or ""),
            "- **模式：%s**" % preset_label(meta),
            "- 用户轮：%s ｜ 助手轮：%s ｜ 顶层调用：%s ｜ 底层调用：%s"
            % (meta.get("n_user"), meta.get("n_asst"), meta.get("n_call"), meta.get("n_ptc")),
            "- 父会话：%s" % (meta.get("parentSession") or "无"), "", "## 对话记录"]
    return "\n".join(head + conv)


def main() -> int:
    ap = argparse.ArgumentParser(description="DSH 会话 -> 归档 + 操作台账 NDJSON（隔离 python）")
    ap.add_argument("--root",
                    default=os.path.join(os.environ.get("DSH_HOME")
                                         or os.path.join(os.path.expanduser("~"), ".dsh"),
                                         "sessions").replace("\\", "/"),
                    help="DSH 会话根（只读）")
    ap.add_argument("--workspace", default=WS_DEFAULT, help=r"只收该工作区（默认 E:\A-data）")
    ap.add_argument("--archive", default=ARCHIVE_DEFAULT, help="会话归档目录（资产）")
    ap.add_argument("--no-archive", action="store_true", help="只出操作 NDJSON，不写归档")
    ap.add_argument("--state", default=r"E:\A-data\logs\.ops_state.json", help="操作台账水位（另存）")
    ap.add_argument("--seen", default=r"E:\A-data\logs\.ops_seen.json",
                    help="已入账操作的 (sid|subCallId) 指纹表（台账侧维护）——**按内容判新**，不依赖时间戳单调")
    ap.add_argument("--since", default="", help="只取该日（YYYY-MM-DD）之后的操作")
    ap.add_argument("--full", action="store_true", help="忽略水位，全量重解")
    ap.add_argument("--dry-run", action="store_true", help="只输出不写任何文件（水位/归档都不动）")
    ap.add_argument("--keep-harness", action="store_true", help="连 todo_write/list_agents 也记")
    ap.add_argument("--limit-sessions", type=int, default=0, help="只处理最新 N 个会话（调试用）")
    a = ap.parse_args()

    since_ms = 0
    if a.since:
        try:
            since_ms = int(datetime.datetime.strptime(a.since, "%Y-%m-%d")
                           .replace(tzinfo=CST).timestamp() * 1000)
        except Exception:
            print("bad_args: --since 需 YYYY-MM-DD", file=sys.stderr)
            return 2

    # 🔴 源目录：**按工作区编码出来的那一个**，不是 sessions 根下的一堆
    base = os.path.join(a.root, ws_dir_name(a.workspace))
    if not os.path.isdir(base) and os.path.isdir(a.root):
        want = os.path.basename(base).lower()          # 兜底：大小写不敏感找回
        for d in os.listdir(a.root):
            if d.lower() == want:
                base = os.path.join(a.root, d)
                break
        else:
            print(json.dumps({"_summary": True, "error": "找不到该工作区的会话目录",
                              "expected": base, "available": sorted(os.listdir(a.root))[:20]},
                             ensure_ascii=False), flush=True)
            return 1
    files = sorted(glob.glob(os.path.join(base, "*", "session.v4.jsonl.zstd")), key=os.path.getmtime)
    # 🔴 格式漂移护栏（2026-10-19）：见文件头 SESSION_FORMAT_VERSION 的说明。
    # 分类统计源目录里的会话文件；**出现比 v4 更高的格式号就判红** ——
    # 因为"/archive 照写、水位照推"的静默漏，只能靠这条判据发现。
    _all_logs = glob.glob(os.path.join(base, "*", "session*.jsonl.zstd"))
    _fmt_counts: dict = collections.Counter()
    _drift: list = []
    for _p in _all_logs:
        _v = _session_format_version(_p)
        _fmt_counts[_v] += 1
        if _v > SESSION_FORMAT_VERSION:
            _drift.append({"file": os.path.relpath(_p, base), "version": _v})
    if a.limit_sessions:
        files = files[-a.limit_sessions:]
    if _drift:
        print(json.dumps({"_summary": True, "error": "会话格式漂移：源目录里有 v%d 以上版本的会话文件" % SESSION_FORMAT_VERSION,
                          "source": base, "format_counts": {str(k): v for k, v in sorted(_fmt_counts.items())},
                          "drifted": _drift[:10], "drifted_total": len(_drift),
                          "matched_v%d" % SESSION_FORMAT_VERSION: len(files),
                          "hint": "DSH 升级改了会话格式 ⇒ 先更新 scripts\\v2\\_dsh解码.py 再跑，"
                                  "别让归档静默变空（水位会照常推进，事后拿不回）"},
                         ensure_ascii=False), flush=True)
        return 2

    arc_state_path = os.path.join(a.archive, "状态.json")
    arc = {"last_run": None, "sessions": {}}
    if os.path.exists(arc_state_path):
        try:
            with open(arc_state_path, encoding="utf-8") as fh:
                arc["sessions"] = (json.load(fh).get("sessions") or {})
        except Exception:
            pass
    seen: set = set()
    if a.seen and os.path.exists(a.seen):
        try:
            with open(a.seen, encoding="utf-8") as fh:
                seen = set(json.load(fh).get("subs") or [])
        except Exception:
            seen = set()
    ops_state = {}
    if not a.full and os.path.exists(a.state):
        try:
            with open(a.state, encoding="utf-8") as fh:
                ops_state = json.load(fh).get("dsh", {})
        except Exception:
            ops_state = {}

    n_ops = n_skip = n_arch = n_foreign = 0
    foreign = []
    # ⚠️ 这个计数器**不能叫 seen**：会遮蔽上面那个"已入账指纹集合"，导致指纹判新永久失效
    #    （2026-10-12 实测踩过：症状是每个会话都把老操作重发一遍，只有时间水位在起作用）。
    per_session = collections.Counter()
    for fp in files:
        sid = os.path.basename(os.path.dirname(fp))
        mt = int(os.path.getmtime(fp) * 1000)
        prev = ops_state.get(sid) or {}
        known = arc["sessions"].get(sid) or {}
        ops_since = max(since_ms, int(prev.get("last_op_ms") or 0))
        fresh = a.full or mt > int(prev.get("mtime") or 0) or (not known)
        need_scan = fresh
        # ---- 纵深防御：先看已知 cwd，再决定要不要为过滤而解码 ----
        if known.get("cwd") and not in_workspace(known["cwd"], a.workspace):
            n_foreign += 1
            foreign.append(known["cwd"])
            continue
        if not need_scan:
            n_skip += 1
            continue
        try:
            sc = scan_session(fp, sid, a.workspace, a.keep_harness)
        except Exception as e:                            # noqa: BLE001
            print(json.dumps({"error": "%s: %s" % (sid, e)}, ensure_ascii=False), flush=True)
            continue
        cwd = sc["meta"].get("cwd")
        if cwd and not in_workspace(cwd, a.workspace):
            n_foreign += 1
            foreign.append(cwd)
            continue
        if not a.no_archive:
            n_arch += 1
            if not a.dry_run:
                os.makedirs(os.path.join(a.archive, "对话"), exist_ok=True)
                os.makedirs(os.path.join(a.archive, "轨迹"), exist_ok=True)
                with open(os.path.join(a.archive, "对话", sid + ".md"), "w", encoding="utf-8") as fh:
                    fh.write(conv_md(sc["meta"], sc["conv"]))
                with open(os.path.join(a.archive, "轨迹", sid + ".jsonl"), "w", encoding="utf-8") as fh:
                    for tr in sc["traces"]:
                        fh.write(json.dumps(tr, ensure_ascii=False) + "\n")
                arc["sessions"][sid] = sc["meta"]
        print(json.dumps({"_session": True, "id": sid, "meta": sc["meta"]}, ensure_ascii=False), flush=True)
        n_sess_ops = 0
        for op in sc["ops"]:
            if op["op_ms"] < since_ms:          # 回看窗口下限（--since）
                continue
            if seen:
                # 🔴 按**内容指纹**判新（台账侧正本）：与时间戳无关 ⇒ 事件乱序/时钟回拨都不会漏采。
                # 2026-10-12 实测踩过：只按时间水位判，新事件时间戳早于水位时被静默跳过。
                fp = hashlib.sha1(("%s|%s" % (sid, op.get("sub"))).encode("utf-8")).hexdigest()[:16]
                if fp in seen:
                    continue
            elif op["op_ms"] < ops_since:       # 没给指纹表时退回时间水位（独立调试用）
                continue
            n_sess_ops += 1
            print(json.dumps(op, ensure_ascii=False), flush=True)
        n_ops += n_sess_ops
        per_session[sid] = n_sess_ops
        ops_state[sid] = {"mtime": mt, "last_op_ms": max([o["op_ms"] for o in sc["ops"]] + [ops_since]),
                          "last_run": datetime.datetime.now(CST).isoformat(timespec="seconds")}

    wrote = []
    if not a.dry_run:
        if not a.no_archive:
            arc["last_run"] = datetime.datetime.now(CST).isoformat(timespec="seconds")
            wrote.append(("archive", atomic_json(arc_state_path, arc)))
        wrote.append(("state", atomic_json(
            a.state, {"dsh": ops_state, "updated": datetime.datetime.now(CST).isoformat(timespec="seconds")})))
    print(json.dumps({"_summary": True, "workspace": a.workspace, "source": base,
                      "session_format_version": SESSION_FORMAT_VERSION,
                      "source_format_counts": {str(k): v for k, v in sorted(_fmt_counts.items())},
                      "format_drift_count": 0,
                      "sessions_total": len(files), "sessions_skipped": n_skip, "sessions_archived": n_arch,
                      "sessions_foreign": n_foreign, "foreign_cwd_sample": foreign[:5],
                      "ops": n_ops, "per_session": per_session, "dry_run": a.dry_run,
                      "watermark_written": dict(wrote),
                      "watermark_note": (None if all(v for _, v in wrote) else
                                         "水位写失败（并发占用）—— 本次结果已产出，下次会重扫该批（不影响正确性）"),
                      "archive": None if a.no_archive else a.archive}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
