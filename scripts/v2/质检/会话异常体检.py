# -*- coding: utf-8 -*-
r"""门禁判据：**零回应会话**（Z1~Z6）—— 用户问了、助手一条都没回。

## 用法（usage）

    python scripts\v2\质检\会话异常体检.py [--days N] [--all] [--deep] [--inflight-min 30] [--json] [--self-test]

· 无旗标 = 判最近 3 天 + 人读输出（退出码 0 无红 / 1 有红 / 2 bad_args）
· `--days N` 判最近 N 天 ／ `--all` 判全量归档（不按窗口过滤）
· `--inflight-min N` 在飞豁免窗口（分钟，缺省 30；0 = 关掉豁免，全部按 Z1 判红）
· `--json` 共享 envelope（schema=1）／ `--self-test` 判据自证 ／ `--deep` 解码命中会话的原始事件流

⚠️ 2026-11-09 加本段：门禁「CLI 契约」域 F5 要求 `--help` 里**有「用法/usage」**
（2026-10-20 起不再接受"只提到旗标"过关）—— 原 docstring 通篇是设计说明、没有用法行 ⇒ F5 一直红。

## 为什么需要（2026-11-08 建，REQ：11-06 派 `dead-session-probe` 未兑付）

会话「出口失明」的两种形态，此前**没有任何判据**：

1. **零回应**：用户发了 4~5 条消息，模型侧 `llm/retry` 连挂 5 次、`assistant/attempt` 全是空流
   ⇒ 助手**一个字都没回**，而对话在归档里长得很正常（有 sid、有标题、有用户轮）。
   2026-11-08 实测 746 段会话里 **4 段**属此类（`d9fc1f17` / `e2ce2d1c` / `session-e2b63909` /
   `session-eb05880a`，11-05~11-07），全部由**同一 provider（`opencode-go`）重试风暴**造成。
   这类会话的代价 = **老板/队友交代的活直接消失**，且没有任何红灯。
2. **派了没给任务**：`用户轮=0 且 助手轮=0`（实测 **30 段**，头部只有 266~332 B）——
   不是"没回应"，是 spawn 之后没喂 prompt。**只报数、不判红**（属清理线索）。

## 🔴 射程（2026-11-08 老板/Lead 拍板，必须原样保留这条理由）

任务书初稿写的是「用户轮 ≥1 且 助手轮 = 0」**或**「轨迹文件 0 字节」⇒ 零回应。
**按字面实现会造 19 条假红**：实测 53 个 0 字节轨迹 = 30 个空会话 + **19 个健康会话**
（有助手回复、只是**没调用任何工具** ⇒ 轨迹文件本来就没内容，例 `0b673cab…` u=5 a=1）。
⇒ 定稿射程（**新判据定射程，不放宽任何现有判据**）：
- **Z1 判红**：`用户轮 ≥ 1 且 助手轮 == 0`（无论轨迹大小）。
- **Z1 在飞豁免（DEF-20261120-15）**：归档 md 的 `mtime` 距判定时刻 < `--inflight-min`（缺省 **30 分钟**）
  且头行 `助手轮 == 0` ⇒ **WARN（在飞未定）**，不进 FAIL；窗口外照旧判 FAIL。
  ⚠️ **例外（加息）**：轨迹里已有 `turn/end` + `aborted`（11-19 真零回应形态：turn 已收线，不是还在跑）
  ⇒ 即使归档很新也**必须**判 FAIL。判据看「是否已收线」，不是看「时间近」。
- **Z3 归并**：轨迹 0 字节**且** `助手轮 == 0` ⇒ 计入 Z1（同源，不重复判）。
- **Z4 只计数不判红**：轨迹 0 字节但 `助手轮 ≥ 1`（= 只对话、没调工具，健康）。
- **Z5 只计数不判红**：`用户轮 == 0 且 助手轮 == 0`。

## 判据

| 编号 | 判据 | 级别 |
|:--|:--|:--|
| Z1 | `用户轮 ≥ 1 且 助手轮 == 0`（窗口内） | **FAIL** |
| Z1i | 同上，但归档 mtime 在 `--inflight-min` 内且无 `turn/end(aborted)` | WARN（在飞未定） |
| Z2 | 对话 md 头部没有「用户轮/助手轮」计数 | **FAIL**（归档坏 ⇒ 本判据失明） |
| Z3 | 轨迹 0 字节 且 助手轮 == 0 | 并入 Z1 |
| Z4 | 轨迹 0 字节 但 助手轮 ≥ 1 | 计数（WARN 行，不判红） |
| Z5 | 用户轮 0 且 助手轮 0（空会话） | 计数（不判红） |
| Z6 | 对话 ↔ 轨迹两侧不同步（缺对应文件） | **FAIL**（归档坏） |

时间窗口：`--days N`（缺省 3）只判最近 N 天（按头部 `- 时间：` 的日期）；`--all` 判全量。
理由：4 例真零回应都在最近 3 天内可查；历史不追（避免永久红把判据训练成噪声）。

## `--deep`（可选，默认关）

用**隔离解释器**解码原始 `~/.dsh/sessions/--E-A-data--/<sid>/session.v4.jsonl.zstd`，
报该会话的 `assistant/attempt` / `llm/retry` 次数与 provider ⇒ 区分"真没回"与"归档解码漏了"。
隔离解释器缺失 ⇒ **SKIP 并写明原因**（fail-soft：不当通过、也不假红）。
⚠️ 项目 venv 不装 zstandard（技能铁律），所以本功能只在隔离解释器里跑。

退出码：0 无红 / 1 有红 / 2 bad_args。`--json` 走共享 envelope（schema=1）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                            # noqa: BLE001
        pass

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent.parent))                     # scripts\v2 → _cli/_common
sys.path.insert(0, str(_HERE.parent))                            # → 本地 import
from _cli import guard_argv                                      # noqa: E402
from _common import emit_verdict                                 # noqa: E402
# 三层根**单一来源** = `scripts\v2\路径.py`（门禁「跨盘一致性」D1：除 路径.py 外不得硬编码根）
from 路径 import ROOT                                            # noqa: E402

DIALOG = ROOT / "dsh_sessions" / "对话"
TRAJ = ROOT / "dsh_sessions" / "轨迹"
COMMAND = "会话异常体检"

#: 缺省判据窗口（天）—— 与「复盘域 `--days 3`」同口径；`--all` 覆盖
DEFAULT_DAYS = 3

#: 在飞窗口（分钟）：归档 mtime 距判定时刻小于它、且头行助手轮=0 ⇒ 记 WARN「在飞未定」，不进 FAIL
#: （DEF-20261120-15）。`--inflight-min 0` 关掉豁免；窗口外照旧判红。
INFLIGHT_MIN_DEFAULT = 30.0

#: 「已收线」证据：轨迹里出现过 `turn/end` 且带 `aborted` ⇒ 即使归档很新也必须按 Z1 判红
#: （11-19 真零回应形态：turn 已 aborted 收尾，不是还在跑）。可用 `abort_escalate=False` 关掉（自检负例用）。
_ABORT_END = "turn/end"
_ABORT_REASON = "aborted"

#: 🔴 零回应的**失败留痕**（DEF-20261113-09 兜底，2026-12-01）：
#: 病灶是**调度侧**把「provider 重试耗尽（EMPTY_RESPONSE ×N）」当成正常收尾 ⇒ 整轮静默消失，
#: 判据只在 3 天窗口里看得见。本仓拿不到调度侧的写点（`~\.dsh\` 的 schedule 存储 + 重试耗尽处），
#: 所以在**判据这一侧**补一条失败台账：每次判红都把「哪一轮零回应」追加进这份 jsonl，
#: 让 03:00 复盘/人读能按 sid+时间 grep 到，不再只活在窗口里。
#: ⚠️ 它是**事后判据**，不等于修好调度侧（单内已如实登记）；去重键 = `sid + time`。
ZERO_LEDGER = ROOT / "_state" / "会话异常" / "零回应.jsonl"

#: 头部计数的两种写法（ingest 换代时别静默失效：两种都认，都不认 ⇒ Z2 判红）
_CNT = re.compile(r"用户轮：(\d+)\s*｜\s*助手轮：(\d+)(?:\s*｜\s*顶层调用：(\d+)\s*｜\s*底层调用：(\d+))?")
_TIME = re.compile(r"^-\s*时间：\s*([0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2})", re.M)
_SRC = re.compile(r"来源：\s*([^｜|\s]+)")

#: 首条用户消息前 N 字（老板要的"能认出来是哪一句"）
FIRST_MSG_CHARS = 60

#: 隔离解释器（解 zstd 用；与 `回看.py::ISO_PY_DEFAULT` 同一台，可 ADATA_ISO_PY 覆盖）
ISO_PY_DEFAULT = (Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default"
                  / "Scripts" / "python.exe")

_DEEP_CODE = r"""
import zstandard, sys, json, collections
d = zstandard.ZstdDecompressor().stream_reader(open(sys.argv[1], "rb")).read().decode("utf-8", "replace")
c = collections.Counter(); prov = set()
for ln in d.splitlines():
    try:
        o = json.loads(ln)
    except Exception:
        continue
    t = o.get("type") or ""
    c[t] += 1
    d2 = o.get("data") or {}
    if t == "llm/retry" and d2.get("provider"):
        prov.add(str(d2["provider"]))
print(json.dumps({"attempts": c["assistant/attempt"], "retries": c["llm/retry"],
                  "user_messages": c["user/message"], "providers": sorted(prov)}, ensure_ascii=False))
"""


# ─────────────────────────── 采集（只读） ───────────────────────────
def _head(p: Path, n: int = 4096) -> str:
    """只读文件头（746 段全量实测 0.52s；**不许**把整份 md 读成字符串 —— 归档共 300+ MB）。"""
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(n)
    except OSError:
        return ""


def first_user_message(p: Path) -> str:
    """首条用户消息前 `FIRST_MSG_CHARS` 字（只对命中的少数几段调用，成本可忽略）。"""
    text = ""
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            text = f.read(64 * 1024)
    except OSError:
        return ""
    if "### 用户" not in text:
        return ""
    seg = text.split("### 用户", 1)[1]
    seg = seg.split("### ", 1)[0]                       # 到下一段为止
    keep: list[str] = []
    for ln in seg.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("<") or s.startswith("<!--"):   # system-reminder / 注入块不当作"用户原话"
            continue
        keep.append(s)
    return (keep[0] if keep else "")[:FIRST_MSG_CHARS]


def parse_head(head: str) -> dict:
    """头部 → {u, a, call, time, src} 或 {"err": ...}（纯函数，自检直接喂字符串）。"""
    m = _CNT.search(head)
    if not m:
        return {"err": "头部无「用户轮/助手轮」计数"}
    t = _TIME.search(head)
    return {"u": int(m.group(1)), "a": int(m.group(2)),
            "call": int(m.group(3) or 0) + int(m.group(4) or 0),
            "time": (t.group(1) if t else ""),
            "src": ((_SRC.search(head).group(1)) if _SRC.search(head) else "")}


def scan(root: Path) -> list[dict]:
    """扫归档：对话 `<sid>.md` 头部 + 轨迹 `<sid>.jsonl` 大小。只读，不写任何东西。"""
    dialog = root / "dsh_sessions" / "对话"
    traj = root / "dsh_sessions" / "轨迹"
    rows: list[dict] = []
    md_stems: set[str] = set()
    if dialog.is_dir():
        for p in sorted(dialog.glob("*.md")):
            md_stems.add(p.stem)
            tp = traj / (p.stem + ".jsonl")
            r = {"sid": p.stem, "path": str(p), "traj_path": str(tp),
                 "traj_bytes": (tp.stat().st_size if tp.exists() else -1),
                 "mtime": p.stat().st_mtime}
            info = parse_head(_head(p))
            r.update(info)
            rows.append(r)
    tr_stems = {p.stem for p in traj.glob("*.jsonl")} if traj.is_dir() else set()
    return {"rows": rows, "only_md": sorted(md_stems - tr_stems),
            "only_traj": sorted(tr_stems - md_stems)}


def enrich_first_user(rows: list[dict]) -> list[dict]:
    """给"零回应"的行补 `first_user`（只对命中的少数几段读正文 ⇒ 成本可忽略）。

    单独抽出来而不是写进 `judge()`：`judge` 保持纯函数（喂 facts 就能判），
    `main` 与 `--self-test` 走**同一条**富化路径 —— 否则自检测的就不是生产路径。
    """
    for r in rows:
        if not r.get("err") and r.get("u", 0) >= 1 and r.get("a", 1) == 0 and "first_user" not in r:
            r["first_user"] = first_user_message(Path(r["path"]))
    return rows


def _aborted_closed(traj: Path) -> bool:
    """轨迹里是否已有「turn/end + aborted」= 这一轮已收线（真零回应，不是还在跑）。

    只对零回应的少数几段调用；轨迹通常很小（0 字节的直接 False，不读）。
    """
    try:
        if not traj.is_file() or traj.stat().st_size == 0:
            return False
        text = traj.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _ABORT_END in text and _ABORT_REASON in text


def enrich_aborted(rows: list[dict]) -> list[dict]:
    """给"零回应"的行补 `aborted`（是否已 turn/end(aborted) 收线）。"""
    for r in rows:
        if not r.get("err") and r.get("u", 0) >= 1 and r.get("a", 1) == 0 and "aborted" not in r:
            r["aborted"] = _aborted_closed(Path(r["traj_path"])) if r.get("traj_path") else False
    return rows


# ─────────────────────────── 判读（纯函数） ───────────────────────────
def _day_of(row: dict) -> str:
    return (row.get("time") or "")[:10]


def judge(facts: dict, today: "date | None" = None, days: int = DEFAULT_DAYS,
          all_: bool = False, inflight_min: float = INFLIGHT_MIN_DEFAULT,
          abort_escalate: bool = True, now_ts: "float | None" = None) -> dict:
    """判读（纯函数）：→ {fails, warns, zero, empty, traj0_ok, inflight, info}。"""
    today = today or date.today()
    now = time.time() if now_ts is None else now_ts
    rows = facts.get("rows") or []
    fails: list[str] = []
    warns: list[str] = []
    zero: list[dict] = []
    empty: list[dict] = []
    traj0_ok: list[dict] = []
    inflight: list[dict] = []
    undated: list[str] = []

    def in_window(row: dict) -> bool:
        if all_:
            return True
        d = _day_of(row)
        if not d:
            undated.append(row["sid"])
            return True                      # 没时间就按"在窗口内"处理（宁可报出来，不静默丢）
        try:
            age = (today - datetime.strptime(d, "%Y-%m-%d").date()).days
        except ValueError:
            undated.append(row["sid"])
            return True
        return 0 <= age < days

    for r in rows:
        if r.get("err"):
            fails.append("Z2 %s：%s ⇒ 归档坏，本判据对它失明（修 `回看.py ingest` 后重跑）"
                         % (r["sid"], r["err"]))
            continue
        u, a = r.get("u", 0), r.get("a", 0)
        if u >= 1 and a == 0:
            if in_window(r):
                mt = r.get("mtime")
                fresh = bool(inflight_min and inflight_min > 0 and mt is not None
                             and 0 <= (now - float(mt)) < inflight_min * 60.0)
                if fresh and not (abort_escalate and r.get("aborted")):
                    inflight.append(r)
                    warns.append("Z1i 在飞未定 %s｜%s｜%s｜用户轮 %d / 助手轮 0｜归档 mtime %.1f 分钟前"
                                 "（窗口 %.0f 分钟）⇒ 不进 FAIL，等收线后再判"
                                 % (r["sid"], r.get("time") or "?", r.get("src") or "?",
                                    u, max(0.0, (now - float(mt)) / 60.0), inflight_min))
                    continue
                zero.append(r)
                fails.append("Z1 %s｜%s｜%s｜零回应（用户轮 %d / 助手轮 0）｜首条用户消息：%s"
                             % (r["sid"], r.get("time") or "?", r.get("src") or "?",
                                u, r.get("first_user") or "（取不到，见 md 原文）"))
        elif u == 0 and a == 0:
            empty.append(r)
        elif r.get("traj_bytes") == 0:
            traj0_ok.append(r)               # Z4：只对话没调工具 = 健康，**不判红**

    for sid in facts.get("only_md") or []:
        fails.append("Z6 %s：有对话归档、没有轨迹文件（两侧不同步）" % sid)
    for sid in facts.get("only_traj") or []:
        fails.append("Z6 %s：有轨迹文件、没有对话归档（两侧不同步）" % sid)

    if empty:
        warns.append("Z5 空会话 %d 段（用户轮 0 / 助手轮 0 ⇒ 派了没给任务，属清理线索，**不判红**）：%s"
                     % (len(empty), "、".join(x["sid"][:8] for x in empty[:8])))
    if traj0_ok:
        warns.append("Z4 轨迹 0 字节但有助手回复 %d 段（只对话、没调工具 ⇒ 健康，**不判红**）：%s"
                     % (len(traj0_ok), "、".join(x["sid"][:8] for x in traj0_ok[:8])))
    if undated:
        warns.append("另有 %d 段读不到时间（按窗口内处理）：%s" % (len(undated),
                                                              "、".join(x[:8] for x in undated[:8])))
    return {"fails": fails, "warns": warns, "zero": zero, "empty": empty,
            "traj0_ok": traj0_ok, "inflight": inflight,
            "info": {"n_sessions": len(rows), "n_zero": len(zero), "n_empty": len(empty),
                     "n_traj0_ok": len(traj0_ok), "n_inflight": len(inflight),
                     "days": days, "all": all_, "inflight_min": inflight_min,
                     "traj0_total": sum(1 for r in rows if r.get("traj_bytes") == 0)}}


# ─────────────────────────── --deep（可选，fail-soft） ───────────────────────────
def deep_probe(sid: str, iso_py: Path | None = None) -> dict:
    """解码原始 zstd，数 `assistant/attempt` / `llm/retry` / provider。缺解释器 ⇒ skip。"""
    iso = iso_py or Path(str(__import__("os").environ.get("ADATA_ISO_PY") or ISO_PY_DEFAULT))
    if not iso.is_file():
        return {"skipped": "隔离解释器不存在：%s（装 zstandard 的那台；ADATA_ISO_PY 可覆盖）" % iso}
    src = Path.home() / ".dsh" / "sessions" / "--E-A-data--" / sid / "session.v4.jsonl.zstd"
    if not src.is_file():
        return {"skipped": "原始会话不存在：%s" % src}
    try:
        p = subprocess.run([str(iso), "-c", _DEEP_CODE, str(src)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:              # noqa: BLE001
        return {"skipped": "解码失败：%s" % type(exc).__name__}
    out = (p.stdout or b"").decode("utf-8", "replace").strip()
    if p.returncode != 0 or not out:
        return {"skipped": "解码 rc=%s：%s" % (p.returncode, (p.stderr or b"").decode("utf-8", "replace")[:160])}
    try:
        return json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        return {"skipped": "输出解析失败"}


# ─────────────────────────── 自检（能红的负例） ───────────────────────────
_HEAD_TMPL = """# 夹具 — `{sid}`
- 时间：{time} ｜ 来源：{src}
- **模式：开发模式（selected）**
- 用户轮：{u} ｜ 助手轮：{a} ｜ 顶层调用：0 ｜ 底层调用：0

## 对话记录
### 用户
{first}
"""


def _mk(root: Path, sid: str, u: int, a: int, time_s: str = "2026-11-08 03:00",
        src: str = "subagent", traj: int = 100, first: str = "帮我把这个判据落地",
        no_count: bool = False, mtime_ago_s: "float | None" = None,
        traj_text: "str | None" = None) -> None:
    d = root / "dsh_sessions" / "对话"
    t = root / "dsh_sessions" / "轨迹"
    d.mkdir(parents=True, exist_ok=True)
    t.mkdir(parents=True, exist_ok=True)
    body = _HEAD_TMPL.format(sid=sid, time=time_s, src=src, u=u, a=a, first=first)
    if no_count:
        body = body.replace("- 用户轮：%d ｜ 助手轮：%d ｜ 顶层调用：0 ｜ 底层调用：0\n" % (u, a), "")
    md = d / (sid + ".md")
    md.write_text(body, encoding="utf-8")
    if mtime_ago_s is not None:
        ts = time.time() - float(mtime_ago_s)
        os.utime(md, (ts, ts))
    if traj_text is not None:
        (t / (sid + ".jsonl")).write_text(traj_text, encoding="utf-8")
    else:
        (t / (sid + ".jsonl")).write_bytes(b"x" * traj)


def record_zero(zero: list[dict], path: Path | None = None, *,
                now: float | None = None) -> dict:
    """把零回应会话追加进**失败台账**（DEF-20261113-09 兜底）→ `{added, skipped, path, error}`。

    为什么写在判据侧（而不是调度侧）：见 `ZERO_LEDGER` 的注释 —— 调度侧的写点
    （`~/.dsh/` 的 schedule 存储 + provider 重试耗尽处）不在本仓；这里至少让
    「这一轮零回应」变成**可 grep 的 failed 记录**，不被 3 天判据窗口带走。

    去重键 = `sid + time`（同一段反复判只记一条，幂等）。
    **fail-soft 但可见**：写盘异常返回 `error`，由 `main()` 打一条 ⚠，**不改判红 rc**
    （台账是旁证；绝不允许"台账写不进去就不判红"）。
    """
    p = Path(path or ZERO_LEDGER)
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
                    if isinstance(o, dict) and o.get("sid"):
                        seen.add((o.get("sid"), o.get("time") or ""))
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.fromtimestamp(time.time() if now is None else now).isoformat(timespec="seconds")
        rows = []
        for r in zero:
            key = (r.get("sid"), r.get("time") or "")
            if key in seen:
                out["skipped"] += 1
                continue
            seen.add(key)
            rows.append({"kind": "zero_response", "status": "failed", "task": COMMAND,
                         "sid": r.get("sid"), "time": r.get("time") or "",
                         "src": r.get("src") or "",
                         "first_user": (r.get("first_user") or "")[:120],
                         "recorded_at": ts})
        if rows:
            with p.open("a", encoding="utf-8") as fh:
                for o in rows:
                    fh.write(json.dumps(o, ensure_ascii=False) + "\n")
        out["added"] = len(rows)
    except OSError as e:                                     # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def print_ledger(n: int = 10, *, as_json: bool = False) -> int:
    """只读失败台账 → 摘要 + 最后 n 条（03:00 复盘/人读一条命令取用）。

    语义：台账是**旁证**，不是判据 —— 本函数**不判红不判绿**（读到了就 rc=0，
    只有读不了文件才 rc=1，避免"台账被人删了/权限坏了"被静默当成"没有零回应"）。
    """
    p = ZERO_LEDGER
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
                    if isinstance(o, dict) and o.get("sid"):
                        rows.append(o)
    except OSError as e:                                     # noqa: BLE001
        msg = f"读不了失败台账：{type(e).__name__}: {e}"
        if as_json:
            emit_verdict(COMMAND, "FAIL", extra={"error": msg})
        else:
            print(f"✗ {msg}", file=sys.stderr)
        return 1
    tail = rows[-n:]
    if as_json:
        emit_verdict(COMMAND, "PASS",
                     extra={"path": str(p), "total": len(rows), "tail": tail})
        return 0
    print(f"[{COMMAND}] 零回应失败台账：{len(rows)} 条 → {p}")
    if not rows:
        print("  （空：还没有任何零回应被判红过）")
        return 0
    for o in tail:
        print(f"  {o.get('time') or '?'}｜{o.get('sid')}｜{o.get('src') or '?'}"
              f"｜{str(o.get('first_user') or '')[:40]}")
    return 0


def self_test() -> int:
    """**13 例**（①③④⑤⑥⑧b/⑧d/⑧e/⑧f 是负例/反误伤，②⑧a/⑧c 是正例）。全部在临时目录造夹具。"""
    import tempfile
    cases: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        cases.append((name, bool(ok), detail))

    today = date(2026, 11, 8)
    with tempfile.TemporaryDirectory() as td:
        # ① 人造零回应：必须抓到（且带 sid / 时间 / 首条消息 60 字）
        r1 = Path(td) / "c1"
        _mk(r1, "aaaa1111-zero", u=3, a=0, first="统计一下这条腿是负贡献还是因为信号太少",
            mtime_ago_s=3 * 3600)
        _f1 = scan(r1)
        enrich_first_user(_f1["rows"])
        enrich_aborted(_f1["rows"])
        j = judge(_f1, today=today, days=3)
        _z = j["zero"][0] if j["zero"] else {}
        chk("① 人造零回应（u=3 a=0，归档 3h 前）必须抓到", j["fails"] and "Z1" in j["fails"][0], str(j["fails"][:1]))
        chk("①b 输出必须带 sid/时间/首条用户消息",
            "aaaa1111-zero" in (j["fails"][0] if j["fails"] else "")
            and "2026-11-08" in (j["fails"][0] if j["fails"] else "")
            and bool(_z.get("first_user")),
            str(_z.get("first_user"))[:40])

        # ② 正常会话必须通过
        r2 = Path(td) / "c2"
        _mk(r2, "bbbb2222-ok", u=2, a=2, traj=800)
        j = judge({**scan(r2), "only_md": [], "only_traj": []}, today=today, days=3)
        chk("② 正常会话（u=2 a=2）必须通过", not j["fails"], str(j["fails"][:1]))

        # ③ 反误伤：轨迹 0 字节但有助手回复 ⇒ **不得**判红（实测 19 段这类健康会话）
        r3 = Path(td) / "c3"
        _mk(r3, "cccc3333-chat-only", u=2, a=2, traj=0)
        j = judge({**scan(r3), "only_md": [], "only_traj": []}, today=today, days=3)
        chk("③ 轨迹 0 字节但 a>=1 ⇒ 不判红（只记 Z4 计数）",
            not j["fails"] and j["info"]["n_traj0_ok"] == 1, str(j["fails"][:1]))

        # ④ 头部坏（无计数）⇒ 判红（归档坏 = 判据失明）
        r4 = Path(td) / "c4"
        _mk(r4, "dddd4444-broken", u=2, a=2, no_count=True)
        j = judge({**scan(r4), "only_md": [], "only_traj": []}, today=today, days=3)
        chk("④ 头部无轮次计数 ⇒ Z2 判红", any("Z2" in x for x in j["fails"]), str(j["fails"][:1]))

        # ⑤ 空会话（派了没给任务）⇒ 只计数不判红
        r5 = Path(td) / "c5"
        _mk(r5, "eeee5555-empty", u=0, a=0, traj=0)
        j = judge({**scan(r5), "only_md": [], "only_traj": []}, today=today, days=3)
        chk("⑤ 空会话（u=0 a=0）⇒ 不判红、只进 Z5 计数",
            not j["fails"] and j["info"]["n_empty"] == 1, str(j["fails"][:1]))

        # ⑥ 窗口对拍：4 天前的零回应，days=3 ⇒ 不红；all=True ⇒ 红
        r6 = Path(td) / "c6"
        _mk(r6, "ffff6666-old", u=3, a=0, time_s="2026-11-04 03:00", mtime_ago_s=4 * 86400)
        j3 = judge({**scan(r6), "only_md": [], "only_traj": []}, today=today, days=3)
        ja = judge({**scan(r6), "only_md": [], "only_traj": []}, today=today, days=3, all_=True)
        chk("⑥ 4 天前的零回应：--days 3 不红 / --all 红（窗口对拍）",
            not j3["fails"] and bool(ja["fails"]), (j3["fails"][:1], ja["fails"][:1]))

        # ⑦ 两侧不同步 ⇒ Z6 判红
        r7 = Path(td) / "c7"
        _mk(r7, "gggg7777-sync", u=1, a=1)
        (r7 / "dsh_sessions" / "轨迹" / "gggg7777-sync.jsonl").unlink()
        j = judge(scan(r7), today=today, days=3)
        chk("⑦ 缺轨迹文件 ⇒ Z6 判红", any("Z6" in x for x in j["fails"]), str(j["fails"][:1]))

        # ⑧ 在飞豁免（DEF-20261120-15）：mtime 新 + 助手轮 0 + 未收线 ⇒ WARN；窗口外/已 aborted 仍红
        r8 = Path(td) / "c8"
        _mk(r8, "hhhh8888-inflight", u=3, a=0, mtime_ago_s=5 * 60)
        f8 = scan(r8)
        enrich_first_user(f8["rows"])
        enrich_aborted(f8["rows"])
        j8 = judge(f8, today=today, days=3)
        chk("⑧a 在飞（mtime 5min，助手轮 0，无 turn/end）⇒ WARN 不进 FAIL",
            not j8["fails"] and j8["info"]["n_inflight"] == 1
            and any("在飞未定" in w for w in j8["warns"]), (j8["fails"][:1], j8["warns"][:1]))

        r8b = Path(td) / "c8b"
        _mk(r8b, "hhhh8888-aborted", u=3, a=0, mtime_ago_s=5 * 60,
            traj_text='{"type":"turn/end","reason":{"kind":"aborted"}}\n')
        f8b = scan(r8b)
        enrich_first_user(f8b["rows"])
        enrich_aborted(f8b["rows"])
        j8b = judge(f8b, today=today, days=3)
        chk("⑧b 已收线（turn/end + aborted）⇒ 窗口内也必须 FAIL",
            any("Z1" in x for x in j8b["fails"]) and not j8b["info"]["n_inflight"],
            str(j8b["fails"][:1]))

        j8c = judge(f8b, today=today, days=3, abort_escalate=False)
        chk("⑧c 关掉 aborted 加息 ⇒ 同夹具变 WARN（证明是这条加息抓的）",
            not j8c["fails"] and j8c["info"]["n_inflight"] == 1, str(j8c["fails"][:1]))

        j8d = judge(f8, today=today, days=3, inflight_min=0)
        chk("⑧d --inflight-min 0 ⇒ 在飞夹具必须变红（反向控制）",
            any("Z1" in x for x in j8d["fails"]), str(j8d["fails"][:1]))

        r8e = Path(td) / "c8e"
        _mk(r8e, "hhhh8888-old", u=3, a=0, mtime_ago_s=3 * 3600)
        f8e = scan(r8e)
        enrich_first_user(f8e["rows"])
        enrich_aborted(f8e["rows"])
        j8e = judge(f8e, today=today, days=3)
        chk("⑧e 窗口外（mtime 3h）零回应仍 FAIL（豁免不延后到永久）",
            any("Z1" in x for x in j8e["fails"]) and not j8e["info"]["n_inflight"],
            str(j8e["fails"][:1]))

        # ⑨ 零回应**失败留痕**（DEF-20261113-09 兜底，2026-12-01）：判红必须把"这一轮"写进
        #    `_state\会话异常\零回应.jsonl`，且同段重复判只记一条；不调用写入时台账不得凭空出现
        #    （⑨c 反向控制，证明 ⑨a 不是恒真）。
        _lp = Path(td) / "ledger" / "零回应.jsonl"
        _rec1 = record_zero(j8e["zero"], path=_lp)
        _lines = [json.loads(x) for x in _lp.read_text(encoding="utf-8").splitlines() if x.strip()] \
            if _lp.exists() else []
        _rec2 = record_zero(j8e["zero"], path=_lp)
        _lines2 = [json.loads(x) for x in _lp.read_text(encoding="utf-8").splitlines() if x.strip()]
        chk("⑨a 零回应判红 ⇒ 失败台账落一条 failed（含 sid/time/first_user/recorded_at）",
            _rec1["added"] == 1 and len(_lines) == 1
            and _lines[0].get("status") == "failed" and _lines[0].get("sid") == "hhhh8888-old"
            and bool(_lines[0].get("recorded_at")),
            (_rec1, _lines[:1]))
        chk("⑨b 同一段重复判 ⇒ 只记一条（幂等，不刷屏）",
            _rec2["added"] == 0 and _rec2["skipped"] == 1 and len(_lines2) == 1, _rec2)
        _empty = Path(td) / "ledger" / "empty.jsonl"
        chk("⑨c 反向控制：没有零回应时不调用写入 ⇒ 台账不得出现（⑨a 不是恒真）",
            record_zero([], path=_empty)["added"] == 0 and not _empty.exists(), str(_empty))

    ok = 0
    print(f"【{COMMAND} 自检】{len(cases)} 例")
    for name, passed, detail in cases:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail and not passed else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(cases)} 通过")
    return 0 if ok == len(cases) else 1


# ─────────────────────────── 主流程 ───────────────────────────
_KNOWN_FLAGS = ("--json", "--self-test", "--days", "--all", "--deep", "--inflight-min", "--ledger")
_VALUE_FLAGS = ("--days", "--inflight-min", "--ledger")


def main(argv: list) -> int:
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command=COMMAND,
               allow_positional=False,
               examples=("%s --json" % COMMAND,
                         "%s --days 7 --json" % COMMAND,
                         "%s --all --deep" % COMMAND,
                         "%s --inflight-min 0 --json" % COMMAND,
                         "%s --self-test" % COMMAND),
               flag_help={"--days": "只判最近 N 天（缺省 %d）" % DEFAULT_DAYS,
                          "--all": "判全量（不按时间窗口过滤）",
                          "--deep": "对命中会话解码原始事件流（需隔离解释器；缺失则 SKIP）",
                          "--inflight-min": "在飞豁免窗口分钟数（缺省 %.0f；0 = 关掉）" % INFLIGHT_MIN_DEFAULT,
                          "--self-test": "判据自证（16 例：正例绿 / 负例红 / 反误伤 / 失败留痕）",
                          "--ledger": "只读零回应失败台账（`_state\\会话异常\\零回应.jsonl`；缺省 10 条）",
                          "--json": "机器接口 envelope schema=1"})
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--inflight-min", type=float, default=INFLIGHT_MIN_DEFAULT)
    ap.add_argument("--ledger", type=int, nargs="?", const=10, default=None)
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.ledger is not None:
        return print_ledger(max(1, int(a.ledger)), as_json=bool(a.json))
    if a.days < 1:
        print("bad_args: --days 必须 ≥1", file=sys.stderr)
        return 2
    if a.inflight_min < 0:
        print("bad_args: --inflight-min 必须 ≥0（0 = 关掉豁免）", file=sys.stderr)
        return 2

    facts = scan(ROOT)
    enrich_first_user(facts["rows"])          # 只对命中的少数几段读正文
    enrich_aborted(facts["rows"])             # 只对零回应的少数几段读轨迹（判断是否已收线）
    res = judge(facts, days=a.days, all_=a.all, inflight_min=a.inflight_min)
    # ⑨ 失败留痕（DEF-20261113-09 兜底）：判红的同时把"哪一轮零回应"追加进 jsonl，
    # 供 03:00 复盘/人读按 sid+时间 grep；写失败不改 rc（台账是旁证，判红仍由 Z1 决定）。
    rec = record_zero(res["zero"])
    if rec.get("error"):
        print(f"  ⚠ 失败台账写入异常（不改变判红）：{rec['error']}", file=sys.stderr)

    if a.deep:
        for r in res["zero"]:
            r["deep"] = deep_probe(r["sid"])
            print(f"  [deep] {r['sid']}: {json.dumps(r['deep'], ensure_ascii=False)}")

    verdict = "FAIL" if res["fails"] else ("WARN" if res["warns"] else "PASS")
    if a.json:
        emit_verdict(COMMAND, verdict, res["fails"], extra={
            "warns": res["warns"], "info": res["info"],
            "zero": [{"sid": r["sid"], "time": r.get("time"), "src": r.get("src"),
                      "first_user": r.get("first_user", "")} for r in res["zero"]],
            "zero_ledger": rec,
            "inflight": [{"sid": r["sid"], "time": r.get("time"), "src": r.get("src"),
                          "mtime_age_min": round(max(0.0, (time.time() - float(r["mtime"])) / 60.0), 1)}
                         for r in res["inflight"] if r.get("mtime") is not None]})
        return 0 if verdict in ("PASS", "WARN") else 1

    i = res["info"]
    print(f"[{COMMAND}] 会话 {i['n_sessions']} 段（窗口 {'全量' if i['all'] else '%d 天' % i['days']}）")
    print(f"  零回应 {i['n_zero']} · 空会话 {i['n_empty']} · 轨迹0字节(健康) {i['n_traj0_ok']}"
          f" / 轨迹0字节合计 {i['traj0_total']} · 在飞未定 {i['n_inflight']} 段"
          f"（窗口 {i['inflight_min']:.0f} 分钟）")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if rec["added"] or rec["skipped"]:
        print(f"  失败台账：新增 {rec['added']} 条 / 已存在 {rec['skipped']} 条 → {rec['path']}")
    print(f"  ==> {verdict}（红 {len(res['fails'])} 条）")
    return 0 if verdict in ("PASS", "WARN") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
