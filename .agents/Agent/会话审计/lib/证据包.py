# -*- coding: utf-8 -*-
"""会话审计子代理 —— 机械证据包采集器（Evidence Collector）

口径（2026-10-17 立档；教训来自 2026-10-16 那轮通读）：
  * 只读：不写仓库/台账，不跑写库命令；唯一写入 = 证据包输出目录。
  * 不静默截断：任何到顶就停都要显式记 n_total（2026-10-16 实测日志读取器静默截断 => 失败漏报 93%）。
  * 空读数显式化：每个统计带 n_total 基线；分母为 0 时写 EMPTY，不许让 0 条看起来像全绿。
  * 单趟扫描：一次遍历会话归档，产出会话元数据 / 工具结果 / 调用指纹 / 产物写入。

用法：
  %PY% 证据包.py --workspace E:/A-data --day 2026-10-16
  %PY% 证据包.py --day 2026-10-16 --days 3 --out E:/A-data/工作区/会话审计_20261017/2026-10-16
"""
import argparse
import collections
import datetime as _dt
import hashlib
import json
import re
import sys
from pathlib import Path

CST = _dt.timezone(_dt.timedelta(hours=8))
MAX_ARG = 400
FINGER_CHARS = 600
POLL_TOOLS = ("job_output", "wait_agent", "list_agents")
WRITE_TOOLS = ("write", "edit", "create_file", "apply_patch", "str_replace")
BS = chr(92)
Q = chr(34)
RE_FIELD = Q + "file_path" + Q + BS + "s*:" + BS + "s*" + Q + "((?:[^" + Q + BS + BS + "]|" + BS + BS + BS + BS + ".)*)" + Q
RE_FIELD2 = Q + "path" + Q + BS + "s*:" + BS + "s*" + Q + "((?:[^" + Q + BS + BS + "]|" + BS + BS + BS + BS + ".)*)" + Q
RE_OFF = Q + "offset" + Q + BS + "s*:" + BS + "s*(" + BS + "d+)"
RE_LIM = Q + "limit" + Q + BS + "s*:" + BS + "s*(" + BS + "d+)"
RE_JOB = Q + "job_id" + Q + BS + "s*:" + BS + "s*" + Q + "([^" + Q + "]+)" + Q
RE_INLINE = "python([0-9.]*)?(" + BS + ".exe)?" + BS + "s+-c|<<'?PY"
# ⚠️ 2026-10-17 实测修正：isError 有**两种写法** —— 会话流里是 JSON 的 "isError":false（小写），
# 旧正则只认 Python repr 的 'isError': True ⇒ 实测某 dev 会话 555 条 result **一条都没匹配上**，
# 全部落进「未知」（10-16 全天 3980 次调用里 3372 次如此）—— 正是本项目反复发生的"仪器少报"。
RE_ISERR = "['" + Q + "]isError['" + Q + "]" + BS + "s*:" + BS + "s*(True|False|true|false)"
RE_CALLID = "'callId'" + BS + "s*:" + BS + "s*'([^']+)'"
# 🔴 2026-10-19：补 "timed out"/"killed" —— ops_bash 的超时文案是 `command timed out after …`
# （不含 "timeout" 连写）⇒ 旧正则把这 6 条全落进「其它」（队友实测）。
RE_ABORT = "aborted|deadline|timeout|timed out|killed"
RE_NET = "enoent|getaddrinfo|econn|proxy|tls|ssl|remotedisconnected|reset"
RE_TOPDIR = "^([A-Za-z]:[" + BS + BS + "/][^" + BS + BS + "/]+[" + BS + BS + "/][^" + BS + BS + "/]+)"


def iso(ms):
    return "" if not ms else _dt.datetime.fromtimestamp(ms / 1000.0, CST).isoformat(timespec="seconds")


def day_of(ms):
    return "" if not ms else _dt.datetime.fromtimestamp(ms / 1000.0, CST).strftime("%Y-%m-%d")


def trunc(s, n=MAX_ARG):
    s = "" if s is None else str(s)
    s = s.replace(chr(13), " ").replace(chr(10), " ")
    return s if len(s) <= n else s[:n]


def sha1(s):
    return hashlib.sha1((s or "").encode("utf-8", "replace")).hexdigest()


def sid_short(s):
    """人读用短 id：**先剥掉 `session-` 前缀再截 8 字**。
    旧写法 `sid[:8]` 对带前缀的目录名一律显示成 `session-`，整列等于没给 id
    （2026-10-17 自查发现；AGENT.md §0 判据 3 要求每条结论带可复算 sid）。"""
    s = s or ""
    t = s[8:] if s.startswith("session-") else s
    return t[:8]


def deep_text(x):
    """把 dict / list / str 任意嵌套拍成文本（tool/result 的 message 是 dict，必须显式展开）。"""
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return text_of(x.get("content")) or str(x.get("text") or "")
    if isinstance(x, list):
        return text_of(x)
    return str(x)


def call_id_of_message(msg):
    """tool/result 的 message 里取 callId（dict 归正，str 用正则兜）。"""
    if isinstance(msg, dict):
        src = msg.get("source") or {}
        return msg.get("toolCallId") or src.get("callId") or msg.get("callId") or ""
    if isinstance(msg, str):
        m = re.search(RE_CALLID, msg)
        return m.group(1) if m else ""
    return ""


def text_of(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "")
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, str):
                out.append(b)
            elif isinstance(b, dict):
                out.append(str(b.get("text") or b.get("content") or ""))
        return chr(10).join(out)
    return str(content)


def ws_dir_name(ws):
    """DSH 按工作区编码出的目录名（实测：E:/A-data -> --E-A-data--）。"""
    s = str(ws).replace(":", "-").replace("/", "-").replace(chr(92), "-")
    while "--" in s:
        s = s.replace("--", "-")
    return "--" + s.strip("-") + "--"


def find_session_dirs(workspaces=None, all_ws=False):
    """DSH 会话目录：<~/.dsh/sessions>/<encoded-ws>/<sid>/session.v4.jsonl.zstd。

    workspaces=None 且 all_ws=False => 只看 E:/A-data 那一个（默认，最快）。
    all_ws=True => 扫全部工作区（跨项目审计用）。
    """
    root = Path.home() / ".dsh" / "sessions"
    if not root.is_dir():
        return []
    want = None
    if not all_ws:
        ws = workspaces[0] if workspaces else "E:/A-data"
        want = ws_dir_name(ws).lower()
    seen, out = set(), []
    for enc in root.iterdir():
        if not enc.is_dir():
            continue
        if want is not None and enc.name.lower() != want:
            continue
        for sid_dir in enc.iterdir():
            f = sid_dir / "session.v4.jsonl.zstd"
            if not f.is_file():
                continue
            k = str(sid_dir)
            if k in seen:
                continue
            seen.add(k)
            out.append((sid_dir, sid_dir.name))
    return out


CACHE_DIR = None          # 由 main 注入的本次运行缓存目录


def read_session_text(fp, sid):
    """把会话事件流读成文本。三级回落：zstandard 库 -> 缓存命中 -> node（Node24 自带 zstd）。

    ⚠️ 本机实测（2026-10-17）：`.venv` 与系统 python **都没有** zstandard 库
    （那就别硬依赖它）；node v24 `zlib.zstdDecompressSync` 实测可用（解 26 万字节会话秒级）。
    """
    if CACHE_DIR is not None:
        c = Path(CACHE_DIR) / (sid + ".jsonl")
        if c.is_file():
            return c.read_text(encoding="utf-8", errors="replace")
    try:
        import zstandard
        with open(fp, "rb") as fh:
            return zstandard.ZstdDecompressor().stream_reader(fh).read().decode("utf-8", "replace")
    except ImportError:
        pass
    raise RuntimeError("没有 zstd 解码通道（先跑 main 里的 node 预解压）")


def node_decompress(fps, cache_dir):
    """一批会话文件 -> <cache_dir>/<sid>.jsonl。用 node 一次性做完（比逐文件起进程快得多）。"""
    import subprocess
    js = chr(10).join([
        "const fs=require('fs'),z=require('zlib');",
        "const magic=Buffer.from([0x28,0xb5,0x2f,0xfd]);",
        "const jobs=JSON.parse(fs.readFileSync(process.argv[1],'utf8'));",
        "for(const [src,dst,sid] of jobs){try{",
        "  const buf=fs.readFileSync(src); const offs=[]; let i=0;",
        "  while((i=buf.indexOf(magic,i))!==-1){offs.push(i);i+=4;}",
        "  if(!offs.length){throw new Error('no zstd frame magic');}",
        "  const outs=[];",
        "  for(let k=0;k<offs.length;k++){const end=k+1<offs.length?offs[k+1]:buf.length;",
        "    try{outs.push(z.zstdDecompressSync(buf.subarray(offs[k],end)));}catch(e){} }",
        "  fs.writeFileSync(dst,Buffer.concat(outs));",
        "}catch(e){console.error(sid+' '+e.message);}}",
    ])
    jobs = [[str(fp), str(Path(cache_dir) / (sid + ".jsonl")), sid] for fp, sid in fps]
    jobf = Path(cache_dir) / "_jobs.json"
    jobf.write_text(json.dumps(jobs), encoding="utf-8")
    r = subprocess.run(["node", "-e", js, str(jobf)], capture_output=True, text=True)
    return r.returncode, (r.stderr or "")[:500]


def scan_session(fp, sid):
    raw = read_session_text(fp, sid)
    meta = {"sid": sid}
    counts = collections.Counter()
    handlers = collections.Counter()
    results = {}
    subs = {}
    calls = []
    writes = []
    reads = []
    first_user = None
    title = None
    bad_lines = 0
    ev_types = collections.Counter()
    for line in raw.split(chr(10)):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except Exception:
            bad_lines += 1
            continue
        t = o.get("type")
        ev_types[t] += 1
        d = o.get("data") or {}
        tm = o.get("time") or 0
        if t in ("session", "session/meta"):
            if not meta.get("cwd"):
                meta["cwd"] = o.get("cwd") or d.get("cwd")
                meta["createdAt"] = o.get("createdAt") or d.get("createdAt")
                meta["origin"] = o.get("origin") or d.get("origin")
                meta["parent"] = o.get("parentSession") or d.get("parentSession")
        elif t == "agent-preset/selected":
            sel = d.get("agentPreset")
            if sel:
                meta["preset"] = sel
                meta["preset_source"] = "selected"
        elif t == "session/title" and not title:
            title = d.get("title") or o.get("title")
        elif t == "user/message":
            counts["user"] += 1
            txt = text_of(d.get("content", ""))
            if first_user is None:
                head = txt[:200]
                if "<system-reminder>" not in head and "Instructions from:" not in head:
                    first_user = txt[:200].replace(chr(10), " ")
        elif t == "assistant/message":
            counts["asst"] += 1
        elif t == "tool/call":
            counts["call"] += 1
            nm = d.get("name") or ""
            cid = d.get("callId") or ""
            raw_args = d.get("arguments")
            # ⚠️ 实测（2026-10-17）：部分会话里 `arguments` 是**已被序列化过一次的字符串**
            # （形如 "{\"file_path\":\"E:\\\\A-data\\...\"}"）—— 若再 json.dumps 就是**双重转义**，
            # 任何按真实字段名写的正则都会失配（本脚本因此一度 reads/writes 恒为 0）。
            # 口径：尽量把参数归正成"一次序列化"的文本；归不正就原样保留并标 double_encoded。
            args_txt = None
            if isinstance(raw_args, str):
                try:
                    obj = json.loads(raw_args)
                    args_txt = json.dumps(obj, ensure_ascii=False)
                except Exception:
                    args_txt = raw_args
            else:
                try:
                    args_txt = json.dumps(raw_args, ensure_ascii=False)
                except Exception:
                    args_txt = str(raw_args)
            calls.append({"sid": sid, "callId": cid, "tool": nm, "t": tm, "day": day_of(tm),
                          "args": trunc(args_txt), "arg_len": len(args_txt),
                          "arg_trunc": len(args_txt) > MAX_ARG,
                          "fp": sha1(nm + "|" + trunc(args_txt, FINGER_CHARS))})
            if nm:
                handlers[nm] += 1
        elif t in ("tool/result", "tool/ptc-dispatch"):
            counts["result"] += 1
            if t == "tool/ptc-dispatch":
                counts["ptc"] += 1
            # DSH 会话里两种结果事件形态（2026-10-17 实测）：
            #   tool/result       : data = {turn, step, message}  —— message 是**内嵌 repr 字符串**
            #                       （含 role/source.callId/toolCallId/content[].text 与 isError）
            #   tool/ptc-dispatch : data = {subCallId, parentCallId, name, isError, content}
            #                       —— content 是 repr 字符串；isError 是**顶层真布尔**
            is_err = d.get("isError")
            msg = d.get("message")
            content = d.get("content")
            if is_err is None:
                # 取值优先级（2026-10-17 修订）：① message 是 dict ⇒ 直接读键（实测命中）；
                # ② 退到文本扫描（JSON 的 "isError":false 与 repr 的 'isError': True 两种写法都认）；
                # ③ 都没有 ⇒ 才是真未知。**「没匹配上」不等于「没有失败」**（旧版把两者混了）。
                if isinstance(msg, dict) and isinstance(msg.get("isError"), bool):
                    is_err = msg.get("isError")
                else:
                    probe = msg if isinstance(msg, str) else (str(msg) if msg is not None else "")
                    if not re.search(RE_ISERR, probe or ""):
                        probe = deep_text(msg)
                    m = re.search(RE_ISERR, probe or "")
                    if m:
                        is_err = (m.group(1).lower() == "true")
            blob = deep_text(msg)
            if content is not None:
                extra = deep_text(content)
                blob = (blob + chr(10) + extra) if blob else extra
            src = d.get("source") or {}
            # 配对键优先取 message 里的 callId（实测 tool/result 的 data 里没有 callId，只有 message/source 有）
            cid = call_id_of_message(msg) or d.get("subCallId") or d.get("callId") or src.get("callId")
            if not cid:
                counts["result_noid"] += 1
            if cid:
                results[cid] = {"ok": (not bool(is_err)) if is_err is not None else None,
                                "isError": is_err, "result_len": len(blob),
                                "tail": trunc(blob[-300:], 300)}
                counts["paired"] += 1
            if t == "tool/ptc-dispatch":
                par = d.get("parentCallId") or cid
                if par:
                    subs.setdefault(par, []).append(
                        {"tool": d.get("name"), "ok": (not bool(is_err)) if is_err is not None else None,
                         "tail": trunc(blob[-220:], 220)})
    ev_calls = []
    for c in calls:
        r = results.get(c["callId"]) or {}
        c2 = dict(c)
        ok = r.get("ok")
        tail = r.get("tail")
        sub = subs.get(c["callId"]) or []
        # 批量调用（ptc/run_code）的顶层结果自带 isError 吗？实测：**不带**
        # （只有 tool/ptc-dispatch 的子调用带布尔）⇒ 用「子调用全败才算顶层败」的保守规则，
        # 并显式记 n_sub / n_sub_fail，让下游看得见这是**推导值**而不是直接读数。
        if ok is None and sub:
            nf = sum(1 for s in sub if s["ok"] is False)
            ok = (nf == 0) if any(s["ok"] is not None for s in sub) else None
            c2["n_sub"] = len(sub)
            c2["n_sub_fail"] = nf
            c2["sub_note"] = "ok 由子调用推导（全败=败）"
            bad = [s for s in sub if s["ok"] is False]
            if bad:
                tail = " | ".join("%s: %s" % (s["tool"], s["tail"]) for s in bad[:2])
        c2["ok"] = ok
        # 三态要能追责到底：ok=None 有四种完全不同的来因，混在一起会让"未知"变成垃圾桶
        # （2026-10-17 独立验收实测：--full 多出来的调用全是 None，必须能一眼看出是哪一种）。
        if r.get("ok") is not None:
            c2["ok_basis"] = "result"
        elif c2.get("n_sub") is not None:
            c2["ok_basis"] = "sub-derived" if ok is not None else "sub-all-unknown"
        elif r:
            c2["ok_basis"] = "result-no-iserror"
        else:
            c2["ok_basis"] = "no-result"
        c2["result_len"] = r.get("result_len")
        c2["tail"] = tail
        ev_calls.append(c2)
        a = c["args"]
        if c["tool"] in WRITE_TOOLS:
            m = re.search(RE_FIELD, a) or re.search(RE_FIELD2, a)
            if m:
                writes.append({"sid": sid, "day": c["day"], "tool": c["tool"],
                               "path": m.group(1).replace(BS + BS, BS), "t": c["t"]})
        if c["tool"] in ("read", "Read"):
            m = re.search(RE_FIELD, a) or re.search(RE_FIELD2, a)
            if m:
                mo = re.search(RE_OFF, a)
                ml = re.search(RE_LIM, a)
                reads.append({"sid": sid, "day": c["day"], "path": m.group(1).replace(BS + BS, BS),
                              "off": mo.group(1) if mo else None,
                              "lim": ml.group(1) if ml else None})
    meta.update(n_user=counts["user"], n_asst=counts["asst"], n_call=counts["call"],
                n_ptc=counts["ptc"], n_result=counts["result"], n_paired=counts["paired"],
                title=title, first_user=first_user, bad_lines=bad_lines,
                handlers=dict(handlers.most_common()),
                tmin=min([c["t"] for c in calls]) if calls else None,
                tmax=max([c["t"] for c in calls]) if calls else None)
    return {"meta": meta, "calls": ev_calls, "writes": writes, "reads": reads,
            "event_types": dict(ev_types.most_common())}


def cause_of(c):
    """粗因分桶。**2026-10-17 下钻修订**（错误面审计实测，两条桶名在骗人——下钻≠放宽，FAIL 计数不变）：

    ① `edit/write` 旧版只认 `fs_stale_version`（**死分支**：真实文案是
       "file changed since it was read — re-read the file, then retry"）⇒ 12 例一律被贴
       「上下文失效」，把"版本守卫 / old_string 没命中 / 未先读"三件**完全不同的事**混成一个桶
       —— 这正是"任务书前提写错"的来源。
    ② `run_code` 旧版把「语法错」「内层工具被拒」「自撞 deadline」全塞进「程序抛错/其它」
       ⇒ 抓不到真正的头号失败链（今天最大一类 = 内层工具被拒）。

    新增桶（判据侧只看总数，不受影响）：`edit/write:版本失效(守卫)` / `edit/write:匹配失败(old_string)`
    / `edit/write:未先读` / `run_code:语法错(内层语言)` / `run_code:内层工具被拒(color)` / `run_code:自撞预算`。
    自证：`证据包.py --self-test`（4 组夹具正反例 + 变异）。
    """
    tail = (c.get("tail") or "")
    tl = tail.lower()
    t = c["tool"]
    if t == "read":
        if "fs_stale_version" in tl or "file changed since it was read" in tl:
            return "read:版本失效"
        if "binary" in tl:
            return "read:二进制或编码"
        if "unknown tool" in tl or "callable directly" in tl:
            return "read:该组合不可直调"
        return "read:目标或参数"
    if t in ("edit", "write"):
        if "fs_stale_version" in tl or "file changed since it was read" in tl or "re-read" in tl:
            return "edit/write:版本失效(守卫)"
        if "old_string" in tl or "not found in file" in tl or "no match" in tl or "multiple" in tl:
            return "edit/write:匹配失败(old_string)"
        if "unknown tool" in tl or "callable directly" in tl:
            return "edit/write:该组合不可直调"
        return "edit/write:上下文失效"
    # 🔴 2026-10-19：补 ops_bash —— 本机 shell 工具的正名是 ops_bash，
    # 元组漏了它 ⇒ 6 条 ops_bash 失败全被归到「其它」（队友实测）。
    if t in ("pwsh", "bash", "shell", "ops_bash"):
        if re.search(RE_ABORT, tl):
            return "shell:超时或被杀"
        if re.search(RE_NET, tl):
            return "shell:网络或代理"
        return "shell:其它"
    if t == "run_code":
        # run_code 是 harness 的 JS 编排工具（不是 shell）；失败多为程序内异常/超时/被 abort
        if re.search(RE_ABORT, tl):
            return "run_code:超时或被杀"
        if re.search(RE_NET, tl):
            return "run_code:网络或代理"
        if "unknown tool" in tl or "callable directly" in tl:
            return "run_code:该工具不可直调"
        if ("unknown tool" in tl) or ("already registered" in tl) or ("not found in file" in tl):
            return "run_code:该工具不可直调"
        if "job_output" in tl and ("deadline" in tl or "timeout" in tl):
            return "run_code:自撞预算(等待≥deadline)"
        if re.search(RE_ABORT, tl) and ("deadline" in tl or "timeout" in tl):
            return "run_code:自撞预算(等待≥deadline)"
        if re.search(r"expected [',\"`]|expected unicode escape|expression expected|unexpected token|"
                     r"got 'ident'|invalid or unexpected token|unterminated", tl):
            return "run_code:语法错(内层语言)"
        if "error" in tl or "exception" in tl or "reject" in tl:
            return "run_code:程序抛错"
        return "run_code:其它"
    if t in ("web_fetch", "web_search"):
        return "web:网络或代理或SSRF"
    if t in ("spawn_teammate", "send_message", "team_task_update", "team_task_create", "interrupt_agent"):
        return "team:协议或宿主态"
    if t in POLL_TOOLS:
        return "jobs:无效等待"
    return "其它"


_CAUSE_FIXTURES = [
    # (tool, tail, 期望桶) —— 正反例成对：每个新桶都有一条必中 + 一条**不许**误中
    ("edit", "Error: cannot edit \"x.py\": file changed since it was read — re-read the file, then retry",
     "edit/write:版本失效(守卫)"),
    ("edit", "Error: old_string not found in file", "edit/write:匹配失败(old_string)"),
    ("edit", "Error: unknown tool \"edit\": only `run_code` is callable directly",
     "edit/write:该组合不可直调"),
    ("edit", "Error: cannot edit \"x.py\": file changed since it was read",
     "edit/write:版本失效(守卫)"),   # 短文案（无 re-read）也必须认版本守卫
    ("run_code", "Error: code run failed (exception): Expected ',', got 'ident'", "run_code:语法错(内层语言)"),
    ("run_code", "Error: code run failed (exception): Expected unicode escape", "run_code:语法错(内层语言)"),
    ("run_code", "Error: code run failed (exception): Expression expected", "run_code:语法错(内层语言)"),
    ("run_code", "Error: code run failed (exception): TypeError: foo is not a function",
     "run_code:程序抛错"),
    ("run_code", "Error: code run failed (timeout): execution deadline reached (120000ms) Captured output: ok: true",
     "run_code:超时或被杀"),
    ("run_code", "Error: unknown tool \"read\": only `run_code` is callable directly — call `read` from inside",
     "run_code:该工具不可直调"),
    ("read", "Error: unknown tool \"read\": only `run_code` is callable directly", "read:该组合不可直调"),
    ("pwsh", "bash: syntax error near unexpected token `('", "shell:其它"),   # 反例：shell 的语法错不许算进 run_code
    # 🔴 2026-10-19：ops_bash 是本机 shell 工具的正名 —— 旧元组漏了它，6 条 ops_bash 失败全落「其它」。
    ("ops_bash", "Error: command timed out after 600000ms", "shell:超时或被杀"),
    ("ops_bash", "Error: unknown tool \"bash\"", "shell:其它"),
    ("web_fetch", "Error: web fetch failed: TypeError: fetch failed", "web:网络或代理或SSRF"),
    # 张力夹具：真实文案同时含 file changed… 与 old_string ⇒ **按优先级**必须落"版本失效(守卫)"。
    # 旧版（只认 fs_stale_version）会把它落进「上下文失效」—— 这就是"桶名骗人"的现场。
    ("edit", "Error: cannot edit \"x.py\": file changed since it was read; "
             "check your old_string and re-read the file", "edit/write:版本失效(守卫)"),
]


def _force_utf8():
    """GBK 控制台下打印 ✗ / ⇒ 会 UnicodeEncodeError 把「报告失败」变成「崩溃」——入口先兜住。"""
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                        # noqa: BLE001
            pass


def self_test() -> int:
    """夹具自证（**能变红**）：每个粗因桶一条必中 + 反例不误中 ⇒ 改回旧键（fs_stale_version）即失败。

    用法：`python .agents\\Agent\\会话审计\\lib\\证据包.py --self-test`
    """
    _force_utf8()
    bad = []
    for tool, tail, want in _CAUSE_FIXTURES:
        got = cause_of({"tool": tool, "tail": tail})
        if got != want:
            bad.append("%s | %r ⇒ 期望 %s，实得 %s" % (tool, tail[:60], want, got))
    # 负例：旧死分支必须**不再**吞掉真实文案（把它改回旧写法 ⇒ 本条必红）
    if cause_of({"tool": "edit", "tail": "Error: cannot edit \"x\": file changed since it was read — "
                                        "re-read the file, then retry"}) == "edit/write:上下文失效":
        bad.append("负例：真实版本守卫文案仍被贴成「上下文失效」（分桶修正没生效）")
    n = len(_CAUSE_FIXTURES) + 1
    print("证据包自检：%s（%d 例，失败 %d）" % ("PASS" if not bad else "FAIL", n, len(bad)))
    for x in bad:
        print("  ✗ " + x)
    return 0 if not bad else 1


def derive(sessions, day):
    calls = [c for s in sessions for c in s["calls"]]
    if day:
        calls = [c for c in calls if c["day"] == day]
    out = {}
    fail = [c for c in calls if c.get("ok") is False]
    okn = [c for c in calls if c.get("ok") is True]
    unk = [c for c in calls if c.get("ok") is None]
    out["tool_fail"] = {
        "n_total": len(calls), "n_ok": len(okn), "n_fail": len(fail), "n_unknown": len(unk),
        "coverage_pct": round(100.0 * (len(fail) + len(okn)) / len(calls), 1) if calls else None,
        "by_tool": dict(collections.Counter(c["tool"] for c in fail).most_common()),
        "unknown_basis": dict(collections.Counter(c.get("ok_basis") for c in unk).most_common()),
        "by_cause": dict(collections.Counter(cause_of(c) for c in fail).most_common()),
        "by_sid": dict(collections.Counter(c["sid"] for c in fail).most_common(12)),
        "top": [{"sid": c["sid"], "tool": c["tool"], "t": iso(c["t"]),
                 "tail": (c.get("tail") or "")[:170]} for c in fail[:40]]}
    if not calls:
        out["tool_fail"]["note"] = "EMPTY：窗口内没有任何顶层 tool/call —— 不许当成零失败"
    elif not okn and not fail:
        out["tool_fail"]["note"] = "EMPTY：有调用但一条结果都没配上 —— 先修仪器，再谈失败率"
    grp = collections.Counter(c["fp"] for c in calls)
    rep = []
    used = set()
    for c in calls:
        if grp[c["fp"]] >= 3 and c["fp"] not in used:
            used.add(c["fp"])
            rep.append({"n": grp[c["fp"]], "tool": c["tool"], "sid": c["sid"], "args": c["args"][:180]})
    rep.sort(key=lambda r: -r["n"])
    trunc_pct = round(100.0 * sum(1 for c in calls if c["arg_trunc"]) / max(1, len(calls)), 1)
    out["retry"] = {"n_groups": len(rep), "rows": rep[:30], "arg_trunc_pct": trunc_pct,
                    "polarity_warn": "指纹打在 args 前 %d 字上，截断率 %.1f%% => 同参数是前缀级判定" % (FINGER_CHARS, trunc_pct)}
    # ⚠️ 2026-10-17 口径修正：旧版用 `s["reads"]`（**该会话全部历史**，不按窗口过滤）⇒
    #   指标会随"扫了几段会话"变化，而与"这一天发生了什么"无关（实测两天都恰好 326，
    #   因为它只取决于扫描集）。现按 `day` 过滤；未过滤基数单列 `n_pairs_all_scanned`。
    rd = []
    n_rd_all = 0
    for s in sessions:
        per = collections.defaultdict(list)
        for r in s["reads"]:
            per[r["path"]].append(r)
        for _p, _rows in per.items():
            if len(_rows) >= 3:
                n_rd_all += 1
        for path, rows in per.items():
            if day:
                rows = [r for r in rows if r.get("day") == day]
            if len(rows) < 3:
                continue
            ols = [r["off"] for r in rows]
            same = len(ols) - len(set(ols))
            rd.append({"sid": s["meta"]["sid"], "path": path, "n": len(rows), "n_same_offset": same,
                       "kind": "真重复读同一段" if same >= 2 else "翻页式(缺导航手段,非浪费)"})
    rd.sort(key=lambda r: -r["n"])
    out["reread"] = {"n_pairs": len(rd), "n_pairs_all_scanned": n_rd_all, "rows": rd[:25]}
    polls = collections.defaultdict(int)
    for c in calls:
        if c["tool"] in POLL_TOOLS:
            m = re.search(RE_JOB, c["args"])
            polls[(c["sid"], (m.group(1) if m else "?"))] += 1
    pl = [{"sid": k[0], "job": k[1], "n": v} for k, v in polls.items() if v >= 3]
    pl.sort(key=lambda r: -r["n"])
    out["poll"] = {"n_groups": len(pl), "rows": pl[:20]}
    inline = [c for c in calls if re.search(RE_INLINE, c["args"])]
    out["inline"] = {"n": len(inline), "pct": round(100.0 * len(inline) / max(1, len(calls)), 1)}
    w = [x for s in sessions for x in s["writes"]]
    if day:
        w = [x for x in w if x["day"] == day]
    top = collections.Counter()
    for x in w:
        m = re.match(RE_TOPDIR, x["path"])
        top[m.group(1) if m else "(相对或未知)"] += 1
    out["writes"] = {"n": len(w), "by_top": dict(top.most_common(15))}
    # ⚠️ 2026-10-17 口径修正：modes/event_types 旧版按**扫描集**（264 段）统计，
    #   而报告读作"这一天的模式分布" ⇒ 把两天的分布都算成同一份。现按**当天有活动的会话**统计，
    #   扫描集口径单列 *__scanned 供对照。
    _act_sids = set(c["sid"] for c in calls)
    _act = [s for s in sessions if s["meta"].get("sid") in _act_sids]
    out["modes"] = dict(collections.Counter((s["meta"].get("preset") or "?") for s in _act).most_common())
    out["modes_scanned"] = dict(collections.Counter((s["meta"].get("preset") or "?") for s in sessions).most_common())
    out["event_types"] = dict(collections.Counter(k for s in _act for k in s["event_types"]).most_common(20))
    return out


def session_index(sessions, day):
    """每会话一行的索引（2026-10-17 加）：`_evidence.json` 顶层必须能回答
    「这个数是从哪几段会话来的、哪几段当天有活动」。旧版把 meta 算完就丢 ⇒
    预筛漏数据**藏得住**（独立验收 D1/D3 正是这么发现的）。"""
    out = []
    for s in sessions:
        m = s["meta"]
        cs = [c for c in s["calls"] if (not day) or c["day"] == day]
        out.append({"sid": m.get("sid"), "preset": m.get("preset"), "title": m.get("title"),
                    "n_calls_window": len(cs),
                    "n_ok": sum(1 for c in cs if c.get("ok") is True),
                    "n_fail": sum(1 for c in cs if c.get("ok") is False),
                    "n_unknown": sum(1 for c in cs if c.get("ok") is None),
                    "tmin": iso(min([c["t"] for c in cs]) if cs else None),
                    "tmax": iso(max([c["t"] for c in cs]) if cs else None),
                    "handlers": m.get("handlers"),
                    "event_types": s.get("event_types")})
    out.sort(key=lambda r: -r["n_calls_window"])
    return out


def _cache_size_mb(d):
    try:
        return sum(f.stat().st_size for f in Path(d).glob("*")) / 1048576.0
    except Exception:
        return 0.0


def _rm_cache(d):
    import shutil
    try:
        mb = _cache_size_mb(d)
        shutil.rmtree(d, ignore_errors=True)
        print("cache freed -> %.0f MB" % mb)
    except Exception as e:
        print("WARN cache 未清理 %s: %s" % (d, e))


def main(argv=None):
    ap = argparse.ArgumentParser(description="会话审计证据包采集器（只读）")
    ap.add_argument("--day", default=None)
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--fast", action="store_true",
                    help="mtime 预筛（快，但会漏跨零点/仍在写的会话；会把排除段数显式报出来）")
    ap.add_argument("--full", action="store_true", help="[2026-10-17 起已默认] 扫全部会话；保留仅为兼容")
    ap.add_argument("--keep-cache", action="store_true", help="保留解压缓存（默认跑完即删，防 %TEMP% 泄漏）")
    ap.add_argument("--all-ws", action="store_true", help="扫全部工作区的会话（跨项目）")
    ap.add_argument("--self-test", action="store_true",
                    help="只跑粗因分桶夹具自证（不扫会话；能变红才算判据）")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    ws = Path(a.workspace or "E:/A-data")
    stem = (a.day or "all").replace("-", "")
    out_dir = Path(a.out) if a.out else (ws / "工作区" / ("会话审计_" + stem) / (a.day or "all"))
    out_dir.mkdir(parents=True, exist_ok=True)
    dirs = find_session_dirs([str(ws)], all_ws=a.all_ws)
    scanned = len(dirs)
    # 窗口预筛（2026-10-17 修订：**默认不预筛**）
    # 教训（独立验收实测）：按 mtime 预筛会漏掉"跨零点长会话 / 仍在写的会话 / 父会话"——
    #   同一条 --day 2026-10-15 命令：默认 1436 次调用 vs --full 2769 次（漏 48.1%）；
    #   2026-10-16：3496 vs 3980（漏 13.8%）。
    # 全量扫描实测很便宜（264 段会话解压 ~16s）⇒ 正确优先：默认扫全部；
    # 预筛降级为显式 --fast，且**必须把排除段数报出来**（不许静默，见 判读陷阱 ①）。
    n_prescreen_skipped = 0
    if a.fast:
        if not a.day:
            print("WARN --fast 被忽略：mtime 预筛需要 --day")
        else:
            d0 = _dt.date.fromisoformat(a.day)
            lo = (d0 - _dt.timedelta(days=max(a.days, 1))).isoformat()
            keep = []
            for sd, sid in dirs:
                mt = day_of((sd / "session.v4.jsonl.zstd").stat().st_mtime * 1000)
                if lo <= mt <= a.day:
                    keep.append((sd, sid))
            n_prescreen_skipped = len(dirs) - len(keep)
            dirs = keep
    global CACHE_DIR
    import tempfile
    # 解压后的 JSONL 体量大（实测 9MB 压缩 -> 36MB 文本），**放系统临时目录**：
    # 不进工作区、不进快照、不当交付物；**跑完即删** —— 2026-10-17 实测：不删会留
    # 2.19 GB / 11 份，而 Windows **不会**自动清 %TEMP%（旧注释写"由 OS 清理"是错的）。
    # 要留痕用 --keep-cache（会打印路径与体积）。
    CACHE_DIR = Path(tempfile.mkdtemp(prefix="session_audit_"))
    print("cache -> %s (跑完即删；--keep-cache 可保留)" % CACHE_DIR)
    todo = [(sd / "session.v4.jsonl.zstd", sid) for sd, sid in dirs
            if not (CACHE_DIR / (sid + ".jsonl")).is_file()]
    if todo:
        rc_n, err_n = node_decompress(todo, CACHE_DIR)
        if rc_n != 0:
            print("WARN node 预解压 rc=%s：%s" % (rc_n, err_n))
    sessions, skipped = [], []
    for sd, sid in dirs:
        try:
            sessions.append(scan_session(sd / "session.v4.jsonl.zstd", sid))
        except Exception as e:
            skipped.append({"sid": sid, "err": "%s: %s" % (type(e).__name__, e)})
    d = derive(sessions, a.day)
    idx = session_index(sessions, a.day)
    n_active = sum(1 for r in idx if r["n_calls_window"] > 0)
    manifest = {"generated_at": _dt.datetime.now(CST).isoformat(timespec="seconds"),
                "day": a.day, "days": a.days, "workspace": str(ws),
                "n_session_dirs_found": scanned, "n_session_dirs_scanned": len(dirs),
                "n_prescreen_skipped": n_prescreen_skipped, "prescreen": ("fast" if a.fast else "off"),
                "n_sessions_ok": len(sessions), "n_sessions_skipped": len(skipped),
                "n_sessions_active": n_active,
                "skipped": skipped[:20],
                "n_bad_lines": sum(s["meta"]["bad_lines"] for s in sessions),
                "n_calls_window": d["tool_fail"]["n_total"],
                "sessions": idx,
                "rollup": ("window_calls=%s ok=%s fail=%s unknown=%s | sessions_active=%s scanned=%s"
                           " | retry_groups=%s | reread=%s | poll=%s | prescreen=%s") % (
                    d["tool_fail"]["n_total"], d["tool_fail"]["n_ok"], d["tool_fail"]["n_fail"],
                    d["tool_fail"]["n_unknown"], n_active, len(sessions), d["retry"]["n_groups"],
                    d["reread"]["n_pairs"], d["poll"]["n_groups"], ("fast-off %d" % n_prescreen_skipped)
                    if a.fast else "off"),
                "derived": d}
    (out_dir / "_evidence.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    L = ["# 会话审计证据包 · " + (a.day or "(全窗口)"), "",
         "> 生成 %s ｜ 采集器 `.agents/Agent/会话审计/lib/证据包.py` ｜ **机械层：只报事实，不判读**" % manifest["generated_at"],
         "> 口径：调用三态（成功/失败/**未知**）分开报；分母为 0 显式写 EMPTY；指纹类指标标注截断率。",
         "", "## 0. 基线（先看这里再看分项）", "", "| 量 | 值 |", "|:--|:--|",
         "| 会话目录（全局找到） | %d |" % scanned,
         "| 采集口径 | prescreen=%s（预筛排除 %d 段） |" % (("fast" if a.fast else "off"), n_prescreen_skipped),
         "| 扫描会话段 | %d |" % len(dirs),
         "| 窗口内**有活动**的会话 | %d |" % n_active,
         "| 成功解析 | %d |" % len(sessions),
         "| 解析失败 | %d |" % len(skipped),
         "| 坏行 | %d |" % manifest["n_bad_lines"],
         "| 窗口内顶层调用 | %s |" % d["tool_fail"]["n_total"],
         "| 结果覆盖率 | %s%% |" % d["tool_fail"]["coverage_pct"],
         "| 模式分布(会话数) | %s |" % json.dumps(d["modes"], ensure_ascii=False),
         "", "## 1. 工具失败（三态）", "",
         "失败 **%s** ｜ 成功 %s ｜ **未知 %s（未知 != 成功）** ｜ 覆盖率 %s%%" % (
             d["tool_fail"]["n_fail"], d["tool_fail"]["n_ok"], d["tool_fail"]["n_unknown"],
             d["tool_fail"]["coverage_pct"]), "",
         "- 按工具：%s" % json.dumps(d["tool_fail"]["by_tool"], ensure_ascii=False),
         "- 按粗因：%s" % json.dumps(d["tool_fail"]["by_cause"], ensure_ascii=False),
         "- **未知的来因**（result=有结果带 isError / sub-derived=由子调用推导 / result-no-iserror=有结果但没布尔 / no-result=压根没配上结果）：%s"
         % json.dumps(d["tool_fail"].get("unknown_basis") or {}, ensure_ascii=False),
         "- 按会话：%s" % json.dumps(d["tool_fail"]["by_sid"], ensure_ascii=False), ""]
    if d["tool_fail"].get("note"):
        L.append("  ALERT: " + d["tool_fail"]["note"])
    L += ["| 时刻 | 会话 | 工具 | 尾部 |", "|:--|:--|:--|:--|"]
    for r in d["tool_fail"]["top"]:
        L.append("| %s | %s | `%s` | %s |" % (r["t"], sid_short(r["sid"]), r["tool"], (r["tail"] or "").replace("|", "/")[:130]))
    L += ["", "## 2. 幂等重试（同参数前缀 >=3 次）", "", "组数 **%d** ｜ %s" % (d["retry"]["n_groups"], d["retry"]["polarity_warn"]), "",
          "| 次 | 工具 | 会话 | 参数前缀 |", "|--:|:--|:--|:--|"]
    for r in d["retry"]["rows"]:
        L.append("| %d | `%s` | %s | %s |" % (r["n"], r["tool"], sid_short(r["sid"]), r["args"][:120].replace("|", "/")))
    L += ["", "## 3. 反复读同一文件（翻页 vs 真重复）", "", "| 次 | 同 offset | 类型 | 会话 | 文件 |", "|--:|--:|:--|:--|:--|"]
    for r in d["reread"]["rows"]:
        L.append("| %d | %d | %s | %s | `%s` |" % (r["n"], r["n_same_offset"], r["kind"], sid_short(r["sid"]), r["path"]))
    L += ["", "## 4. 忙轮询（同一 job >=3 次）", "", "| 次 | 会话 | job |", "|--:|:--|:--|"]
    for r in d["poll"]["rows"]:
        L.append("| %d | %s | %s |" % (r["n"], sid_short(r["sid"]), r["job"]))
    L += ["", "## 5. 内联脚本与产物写入面", "",
          "- 内联 python：**%d** 次（%.1f%% 的窗口调用）—— 合规，但要判「第二次还要跑就该转正」" % (d["inline"]["n"], d["inline"]["pct"]),
          "- 产物写入 %d 次，按顶层目录：%s" % (d["writes"]["n"], json.dumps(d["writes"]["by_top"], ensure_ascii=False)),
          "", "## 6. 诚实边界", "",
          "- 调用结果只来自会话事件（`tool/result` 或 `tool/ptc-dispatch`）；无结果事件的调用记为**未知**。",
          "- `args` 保留前 %d 字，指纹打在 %d 字前缀上 => 「同参数」是**前缀级**判定。" % (MAX_ARG, FINGER_CHARS),
          "- 本采集器**不读**运行账本 / 改进台账 / 缺陷单 / 工作区留痕 —— 由子代理按 `references/证据源.md` 另取。", ""]
    (out_dir / "证据.md").write_text(chr(10).join(L) + chr(10), encoding="utf-8")
    print(manifest["rollup"])
    print("evidence -> " + str(out_dir))
    if not a.keep_cache:
        _rm_cache(CACHE_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
