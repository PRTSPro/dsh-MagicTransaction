# -*- coding: utf-8 -*-
r"""回看与自我优化 —— 一个模块管两件资产：① **DSH 会话归档** ② **操作台账（含结果）**

**为什么合并（2026-10-12 用户要求）**：这两件事本来就是一件事的两面 ——
  · 日志系统只覆盖"经过已接入脚本"的运行；
  · dsh-session-miner 只挖会话、不管操作台账；
  · 而"回看操作 → 找出缺陷 → 找优化方向 → 自我优化"需要**同一份解码结果**（会话是 zstd 的 v4 事件流，
    解两次纯属浪费）。⇒ 合并成本模块 + 一个资产目录。
  · 合并前：`工作区\DSH会话盘点\`（技能 dsh-session-miner 的产物）+ `操作台账.py`；
    合并后：本模块 + **根目录资产 `dsh_sessions\`**（工作区只放临时/过程性文件 —— 用户 2026-10-12 定）。

🔴 **只收 E:\A-data 这一个工作区**：本机 .dsh\sessions 下有 13 个工作区
（--F-A-data-- 237 段是旧 F 盘、--D-... 若干），**一个都不许混进来**（用户明确要求）。
过滤在解码器里做（源目录 + 逐会话 cwd 纵深防御），非本工作区的会话跳过并计数上报。

**被动来源（不需要任何人配合记日志）**：
  ① DSH 会话轨迹（本工作区 --E-A-data--）：tool/ptc-dispatch 事件 = 真正执行的动作
     （pwsh/read/write/edit/grep/glob/job_output…），自带 arguments + content(**结果文本**) + isError，
     并与 ptc-dispatch-start 按 subCallId 配对 ⇒ 可算耗时。⚠️ 解码要 zstandard，项目 venv 不装
     ⇒ 由 _dsh解码.py 在**隔离解释器**里跑（技能 dsh-session-miner 铁律 1/2），本脚本只做落盘/判据。
  ② PowerShell 命令历史（PSReadLine ConsoleHost_history.txt）= 人手工敲过的命令。
  ③ **已接入脚本的运行**（日志.py 的 run.* 记录）本来就在同一本账里。
  ④ 兜底：命令「回看.py run -- <任意命令>」包装（rc/耗时/输出尾/产物变更全记）。

**落盘**：与统一日志同一本账（logs\<日期>\<run_id>.jsonl，一次 ingest = 一个 run 文件），
事件名 op.*（op.call / op.human / op.run / op.ingest），字段契约见 .agents\docs\日志系统.md §9。
"操作时刻"记在 data.op_ts（记录自身的 ts 是**写入时刻**，两回事）。

用法：
    回看.py ingest   [--source dsh|ps|all] [--since YYYY-MM-DD] [--full] [--max-ops N] [--json]
                     # 采集：会话归档（对话/轨迹/状态）+ 操作台账 + PS 历史 + 重建索引
    回看.py list     [--days N] [--source X] [--tool T] [--errors] [--limit N] [--json]   # 操作流水
    回看.py stats    [--days N] [--json]                        # 操作汇总（按来源/工具/天）
    回看.py sessions [--days N] [--limit N] [--json]            # 会话清单（窗口=活动区间，不是创建日）
    回看.py show SID [--head N]                                 # 看某段会话：路径 + 首问 + 摘要
    回看.py 分析     [--json]                                   # 四维度复盘（自动化/backlog/效率/洞察）
    回看.py 索引     [--json]                                   # 只重建 索引.md / 索引.json
    回看.py audit-index [--reindex] [--json]                    # 索引/状态/归档文件一致性审计 + 窗口口径对照
    回看.py run -- <命令...>                                    # 兜底：包一层，rc/输出尾/产物全记
    回看.py hook     install|status|uninstall [--every MIN=30] [--json]   # 被动触发（计划任务）
    回看.py --self-test
退出码：0 成功 / 1 业务失败（如隔离解释器缺失、schtasks 失败）/ 2 bad_args / 3 内部错误

资产（落 <仓库根>\dsh_sessions\，入 G 盘快照、不入 git）：
    对话\<sid>.md · 轨迹\<sid>.jsonl · 状态.json · 索引.md/.json · 分析报告\总览.md,<日期>.md
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
V2 = ROOT / "scripts" / "v2"
sys.path.insert(0, str(V2))
import 日志 as LOG                                                    # noqa: E402
# 🔴 TMP 钉扎（2026-10-22 老板批准的机制修复；**只改临时根，不动判据/业务逻辑**）：
#    本机受限会话下 %TEMP% 不可写 ⇒ `mkdtemp()` 静默回落到 **cwd**（= 仓根）⇒ 见门禁
#    「仓根洁净度」R1。`also_env=True` 连 TMP/TEMP/TMPDIR 一起钉（子进程继承）。
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402

DECODER = V2 / "_dsh解码.py"
CST = LOG.CST                                                                   # 时区（内核正本）
ARCHIVE = Path(os.environ.get("ADATA_DSH_ARCHIVE") or (ROOT / "dsh_sessions"))   # 会话归档（资产）
WORKSPACE = os.environ.get("ADATA_WS") or r"E:\A-data"                          # 只收这一个工作区
ISO_PY_DEFAULT = (Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default"
                  / "Scripts" / "python.exe")
PS_HISTORY = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "PowerShell" / "PSReadLine" / "ConsoleHost_history.txt"
TASK = "A-data review ingest"          # 计划任务名（2026-10-12 由 A-data ops ingest 更名）
OPS_PREFIX = "op."
_DRY_RUN = False                      # 由 main() 设置：干跑时不许写归档/索引/报告
STATE_DSH = LOG.DEFAULT_DIR / ".ops_state.json"
STATE_PS = LOG.DEFAULT_DIR / ".ops_ps_state.json"
SEEN = LOG.DEFAULT_DIR / ".ops_seen.json"        # 已入账操作的 subCallId 指纹（防 --full/重叠窗口重复入账）


def _iso_py() -> Path:
    return Path(os.environ.get("ADATA_ISO_PY") or ISO_PY_DEFAULT)


def _now_iso() -> str:
    return datetime.now(LOG.CST).isoformat(timespec="milliseconds")


def _env(command: str, ok: bool, data: dict, code: str = "", msg: str = "") -> None:
    env = {"schema": 1, "ok": bool(ok), "command": command}
    if ok:
        env["data"] = data
    else:
        env["error"] = {"code": code or "error", "message": msg}
    print(json.dumps(env))


def _summary_of(tool: str, args) -> str:
    """人读一行摘要：命令/路径/模式优先。"""
    if not isinstance(args, dict):
        return str(args)[:120]
    for k in ("command", "file_path", "pattern", "path", "description", "name", "url"):
        v = args.get(k)
        if isinstance(v, str) and v:
            if k == "path" and args.get("pattern"):
                return str(args["pattern"])[:60] + "  in  " + v[:60]
            return v.replace("\n", " ")[:140]
    try:
        return json.dumps(args, ensure_ascii=False)[:140]
    except Exception:                                                 # noqa: BLE001
        return str(args)[:140]


# ---------------------------------------------------------------- ① DSH 轨迹
def ingest_dsh(log, *, since: str = "", full: bool = False, max_ops: int = 20000,
               dry_run: bool = False) -> dict:
    iso = _iso_py()
    if not DECODER.is_file():
        return {"ok": False, "reason": "解码器不存在：%s" % DECODER}
    if not iso.is_file():
        return {"ok": False, "reason": "隔离解释器不存在：%s（装 zstandard 的那个；可用 ADATA_ISO_PY 覆盖）" % iso}
    if not since and not full:
        since = (date.today() - timedelta(days=7)).isoformat()        # 默认回看 7 天（有水位后自动增量）
    cmd = [str(iso), str(DECODER), "--state", str(STATE_DSH), "--seen", str(SEEN),
           "--archive", str(ARCHIVE), "--workspace", WORKSPACE]
    if since:
        cmd += ["--since", since]
    if full:
        cmd += ["--full"]
    if dry_run:
        cmd += ["--dry-run"]        # 干跑不许推进解码器水位（否则真跑时那批操作永远拿不回来）
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True)
    out = p.stdout.decode("utf-8", "replace")
    if p.returncode != 0:
        return {"ok": False, "reason": "解码器 rc=%s: %s" % (p.returncode, p.stderr.decode("utf-8", "replace")[:300])}
    n = bad = dup = 0
    summary = {}
    by_tool: dict = {}
    sess_meta: list = []
    seen: set = set()
    if SEEN.is_file():
        try:
            seen = set(json.loads(SEEN.read_text(encoding="utf-8")).get("subs") or [])
        except Exception:                                             # noqa: BLE001
            seen = set()
    seeded = False
    if not seen and not dry_run:
        seen = _seed_seen(7)                                          # 首次：从既有账本播种
        seeded = bool(seen)
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:                                             # noqa: BLE001
            bad += 1
            continue
        if rec.get("_summary"):
            summary = rec
            continue
        if rec.get("_session"):                                       # 会话元数据（归档产物）
            sess_meta.append(rec.get("meta") or {})
            continue
        if rec.get("error"):
            bad += 1
            continue
        fp = hashlib.sha1(("%s|%s" % (rec.get("sid"), rec.get("sub"))).encode("utf-8")).hexdigest()[:16]
        if fp in seen:
            dup += 1
            continue
        n += 1
        seen.add(fp)
        by_tool[rec.get("tool", "?")] = by_tool.get(rec.get("tool", "?"), 0) + 1
        if n > max_ops or dry_run:
            continue
        log.event("op.call", "%s %s" % (rec.get("tool"), _summary_of(rec.get("tool"), rec.get("args"))),
                  data={"source": "dsh", "session": rec.get("sid"), "tool": rec.get("tool"),
                        "ok": rec.get("ok"), "dur_ms": rec.get("dur_ms"), "op_ts": rec.get("op_ts"),
                        "turn": rec.get("turn"), "step": rec.get("step"), "top": rec.get("top"),
                        "args": rec.get("args"), "result_len": rec.get("result_len"),
                        "result": rec.get("result"), "sub": rec.get("sub")})
    if not dry_run:
        LOG.DEFAULT_DIR.mkdir(parents=True, exist_ok=True)
        SEEN.write_text(json.dumps({"subs": sorted(seen)[-200000:], "updated": _now_iso()},
                                   ensure_ascii=False), encoding="utf-8")
    res = {"ok": True, "ops": n, "dup_skipped": dup, "seen_seeded": seeded, "bad_lines": bad, "by_tool": by_tool,
           "sessions_total": summary.get("sessions_total"), "sessions_skipped": summary.get("sessions_skipped"),
           "sessions_archived": summary.get("sessions_archived"),
           "sessions_foreign": summary.get("sessions_foreign"),       # 🔴 非本工作区、被挡掉的段数
           "foreign_cwd_sample": summary.get("foreign_cwd_sample"),
           # 格式漂移读数（2026-10-19 加护栏）：`source_format_counts` = 源目录里各格式版本的文件数。
           # 出现比 4 更高的版本时解码器直接 rc=2（本函数上面就返回 ok:False），这里只是在健康时留痕。
           "session_format_version": summary.get("session_format_version"),
           "source_format_counts": summary.get("source_format_counts"),
           "format_drift_count": summary.get("format_drift_count"),
           "sessions_new": len(sess_meta), "archive": None if dry_run else str(ARCHIVE),
           "since": since or "(水位增量)", "dry_run": dry_run, "elapsed_s": round(time.time() - t0, 1),
           "capped": max(0, n - max_ops)}
    if not dry_run and sess_meta:
        res["index"] = build_index()                                  # 归档有新增 ⇒ 重建索引
    if not dry_run:
        log.event("op.ingest", "DSH 会话归档 %d 段 / 操作入账 %d 条" % (res.get("sessions_new") or 0, n),
                  data=dict(res, source="dsh"))
    return res


# ---------------------------------------------------------------- ② PSReadLine 历史
def ingest_ps(log, *, dry_run: bool = False, max_ops: int = 5000) -> dict:
    if not PS_HISTORY.is_file():
        return {"ok": True, "ops": 0, "reason": "无 PSReadLine 历史：%s" % PS_HISTORY}
    st = {"done": []}
    if STATE_PS.is_file():
        try:
            st = json.loads(STATE_PS.read_text(encoding="utf-8"))
        except Exception:                                             # noqa: BLE001
            pass
    done = set(st.get("done") or [])
    lines = PS_HISTORY.read_text(encoding="utf-8", errors="replace").splitlines()
    mt = datetime.fromtimestamp(PS_HISTORY.stat().st_mtime, LOG.CST).isoformat(timespec="milliseconds")
    n = 0
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        h = hashlib.sha1(s.encode("utf-8")).hexdigest()
        if h in done:
            continue
        done.add(h)
        n += 1
        if dry_run or n > max_ops or log is None:
            continue
        log.event("op.human", s[:200],
                  data={"source": "human", "tool": "console", "ok": None, "line": i + 1,
                        "sha1": h[:12], "op_ts": mt, "note": "PSReadLine 历史（时刻取历史文件 mtime，近似）"})
    if not dry_run:
        LOG.DEFAULT_DIR.mkdir(parents=True, exist_ok=True)
        keep = sorted(done)[-20000:]
        STATE_PS.write_text(json.dumps({"done": keep, "updated": _now_iso()}, ensure_ascii=False, indent=1),
                            encoding="utf-8")
    return {"ok": True, "ops": n, "path": str(PS_HISTORY), "total_lines": len(lines)}


# ---------------------------------------------------------------- ② 会话归档：索引 / 查询 / 分析
def _load_archive() -> dict:
    p = ARCHIVE / "状态.json"
    if not p.is_file():
        return {"sessions": {}, "last_run": None}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        d.setdefault("sessions", {})
        return d
    except Exception:                                                 # noqa: BLE001
        return {"sessions": {}, "last_run": None}


def _sessions_sorted(arc: dict) -> list:
    ss = list((arc.get("sessions") or {}).values())
    ss.sort(key=lambda m: (m.get("createdAt") or m.get("tmin") or 0), reverse=True)
    return ss


def _last_active(m: dict) -> int:
    r"""会话的**最后活动时刻**（epoch ms）= `max(tmax, createdAt, tmin)`。

    🔴 2026-11-15 加（DEF-20261115-02 根因）：DSH 会话是**可恢复续用**的 —— 同一段会话能跨
    好几天反复续聊，`createdAt` 只记"第一次开"，`tmax` 才记"最后一次动"。窗口查询若按
    `createdAt` 截断，那么"创建于 11-12、一直干到 11-14"的长会话在 `--days 2/3` 下**整段消失**：
    实测 `session-6ebdfe8f-…`（创建 11-12 20:06、最后活动 11-14 21:14、50 用户轮）就是被这样漏掉的，
    下游 `复盘.py::write_dialog_index` 的"区间重叠"口径再对也救不回来（输入已被砍掉）。
    """
    vals = []
    for k in ("tmax", "createdAt", "tmin"):
        try:
            v = int(m.get(k) or 0)
        except Exception:                                             # noqa: BLE001
            v = 0
        if v:
            vals.append(v)
    return max(vals) if vals else 0


def _ms_of(m: dict, *keys: str) -> int:
    """按给定顺序取第一个非零毫秒值（缺/坏 ⇒ 0）。窗口与审计共用的取时刻口径。"""
    for k in keys:
        try:
            v = int(m.get(k) or 0)
        except Exception:                                             # noqa: BLE001
            v = 0
        if v:
            return v
    return 0


def build_index(arc: dict | None = None) -> dict:
    """从 状态.json 重建 索引.md / 索引.json（人读 + 机器接口）。

    口径与合并前的 dsh-session-miner 提取.py 保持一致（字段名不变），只是搬到了这里。
    """
    arc = arc or _load_archive()
    ss = _sessions_sorted(arc)
    g_ptc, g_top = {}, {}
    for m in ss:
        for k, v in (m.get("ptc_tools") or {}).items():
            g_ptc[k] = g_ptc.get(k, 0) + v
        for k, v in (m.get("topcall_tools") or {}).items():
            g_top[k] = g_top.get(k, 0) + v
    md = ["# DSH 在 E:\\A-data 的会话归档（增量）",
          "",
          "生成：%s ｜ 工作区：%s ｜ 会话总数：**%d**" % (datetime.now(CST).strftime("%Y-%m-%d %H:%M"), WORKSPACE, len(ss)),
          "",
          "> 只收本工作区（非本工作区的会话在解码器里就被挡掉了，见 回看.py ingest 的 sessions_foreign）。",
          "", "## 一、全局轨迹调用汇总（底层 tool/ptc-dispatch）", "", "| 工具 | 次数 |", "|:--|--:|"]
    for nm, c in sorted(g_ptc.items(), key=lambda x: -x[1]):
        md.append("| %s | %d |" % (nm, c))
    md += ["", "## 二、全局顶层调用（tool/call）", "", "| 工具 | 次数 |", "|:--|--:|"]
    for nm, c in sorted(g_top.items(), key=lambda x: -x[1]):
        md.append("| %s | %d |" % (nm, c))
    md += ["", "## 三、会话清单（倒序）", "",
           "| # | 时间 | 模式 | 标题 | 用户 | 助手 | 顶层 | 底层 | 主要底层 |",
           "|:--:|:--|:--|:--|--:|--:|--:|--:|:--|"]
    for i, m in enumerate(ss, 1):
        top = ", ".join("%s×%d" % (k, v) for k, v in
                        sorted((m.get("ptc_tools") or {}).items(), key=lambda x: -x[1])[:6])
        md.append("| %d | %s | %s | %s | %s | %s | %s | %s | %s |"
                  % (i, _ms2txt(m.get("createdAt") or m.get("tmin")), _preset_label(m),
                     m.get("title") or "(无标题)",
                     m.get("n_user"), m.get("n_asst"), m.get("n_call"), m.get("n_ptc"), top))
    n_sel = sum(1 for m in ss if m.get("preset_source") == "selected")
    n_ses = sum(1 for m in ss if m.get("preset") and m.get("preset_source") != "selected")
    n_none = sum(1 for m in ss if not m.get("preset"))
    md += ["", "> **模式**：`selected` 值取自会话流 `agent-preset/selected` 事件（**权威**）；",
           "> 带 `*` 的取自 `session` 事件（**会话创建快照**，新建会话常是创建瞬间的默认值 `PTC`，",
           "> 而老会话（该 selected 事件出现之前）里它就是当时真实用的原生预设）⇒ 标来源、不臆断。",
           "> 图例：开发/生产 = 本仓预设；创造/PTC/标准/极简 = DSH 原生（**`ptc` = PTC 模式，不是「未选」**）。",
           "> 分布：selected **%d** ｜ 会话快照 **%d** ｜ 无记录 **%d** ／ 共 %d 段。"
           % (n_sel, n_ses, n_none, len(ss))]
    md += ["", "## 四、首问预览"]
    for i, m in enumerate(ss, 1):
        if m.get("first_user"):
            md.append("")
            md.append("**%d. %s · %s**" % (i, _ms2txt(m.get("createdAt") or m.get("tmin")),
                                           m.get("title") or "(无标题)"))
            md.append("> " + str(m["first_user"]))
    if not _DRY_RUN:
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        (ARCHIVE / "索引.md").write_text("\n".join(md), encoding="utf-8")
        (ARCHIVE / "索引.json").write_text(json.dumps(
            {"count": len(ss), "workspace": WORKSPACE, "generated": _now_iso(),
             "global_ptc": g_ptc, "global_topcall": g_top, "sessions": ss},
            ensure_ascii=False, indent=1), encoding="utf-8")
    return {"count": len(ss), "global_ptc": g_ptc, "global_topcall": g_top,
            "total_ptc": sum(g_ptc.values()), "total_topcall": sum(g_top.values())}


def _short_sid(sid) -> str:
    s = str(sid or "")
    return (s[8:] if s.startswith("session-") else s)[:8]


def _ms2txt(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, CST).strftime("%Y-%m-%d %H:%M")
    except Exception:                                                 # noqa: BLE001
        return "-"


#: DSH 预设的中文名（**原生 4 个 + 本仓 2 个**）。
#: 原生名取自 DSH 自带 UI 文案 `dsh-client-ui-agent-preset\lib\client.js`
#: （`presetStandardName/presetPtcName/presetMinimalName/presetCordisName`，2026-10-13 实测）。
#: 🔴 **`ptc` 不是"未选模式/占位"** —— 它是 DSH 的 **PTC 模式**（"包含标准模式的所有能力，
#: 更适合批量调用工具…"，2026-10-13 老板纠正 + 实测确认）。
_PRESET_NAMES = {
    "dev": "开发",        # 本仓（**改造自原生「创造模式」**：33/33 插件相同、只换 persona）
    "prod": "生产",       # 本仓（dev 去掉 tool-cordis、加上 tool-presentation）
    "cordis": "创造",     # DSH 原生
    "ptc": "PTC",         # DSH 原生
    "standard": "标准",   # DSH 原生
    "minimal": "极简",    # DSH 原生
}


def _preset_label(m: dict) -> str:
    """会话的**模式**标签 —— 人读。带 `*` = 该值来自**会话创建快照**（未经 selected 确认）。

    数据来源（2026-10-13 实测确认）：
    - `agent-preset/selected` 事件 → `data.agentPreset` ⇒ **权威**（用户选定/切换的那一刻）；
    - 没有该事件时回落 `session` 事件的 `agentPreset` ⇒ **会话创建时的快照**。

    ⚠️ 为什么要区分来源：**新建会话**的 `session.agentPreset` 常是 `ptc`（创建瞬间的默认值），
    而用户随后在任务开始处选了 dev/prod —— 那种会话的 `session` 值**不代表实际模式**（要靠 selected 覆盖）。
    但**老会话**（`agent-preset/selected` 这个事件出现之前，约 2026-10-11 前）没有 selected，
    它们的 `session.agentPreset` 是**当时真实使用的原生预设**（实测有 `standard`/`cordis`/`ptc`）
    ⇒ 所以**不能一律说"session 值不可信"**，只能标来源、让人自己判。
    """
    p = m.get("preset")
    if not p:
        return "?"
    name = _PRESET_NAMES.get(p, p)
    return name if m.get("preset_source") == "selected" else name + "*"


def cmd_sessions(a) -> int:
    r"""会话清单。`--days N` 的口径 = **活动区间与最近 N 天有重叠**（不是"创建于最近 N 天"）。

    🔴 2026-11-15 修（DEF-20261115-02）：旧实现只按 `createdAt` 截断 ⇒ 被恢复续用的长会话
    （如 `session-6ebdfe8f-…`：创建 11-12 20:06、干到 11-14 21:14、50 用户轮）在 `--days 2/3`
    下**整段消失**；`复盘.py::write_dialog_index` 自己在第二级按区间重叠筛（口径正确）也救不回来
    —— 输入已被砍掉 ⇒ 2026-11-14 的 `对话索引.md` 里老板 6 轮真人指令整段缺席。
    现口径与本仓 `scan_sessions` / `复盘.py` 一致：`tmax`（缺则 tmin/createdAt）≥ cutoff。
    """
    arc = _load_archive()
    ss = _sessions_sorted(arc)
    n_created = n_resumed = 0
    if getattr(a, "days", 0):
        cutoff = (datetime.now(CST) - timedelta(days=a.days)).timestamp() * 1000
        keep = []
        for m in ss:
            if _ms_of(m, "createdAt", "tmin") >= cutoff:              # 创建于窗口内
                keep.append(m)
                n_created += 1
            elif _last_active(m) >= cutoff:                           # 创建更早，但窗口内动过
                keep.append(m)
                n_resumed += 1
        ss = keep
        # 窗口视图按**最后活动**倒序：最近动过的才是首要线索（创建时刻仍单列在表里）
        ss.sort(key=lambda m: (_last_active(m), _ms_of(m, "createdAt", "tmin")), reverse=True)
    want = (getattr(a, "preset", "") or "").strip()
    if want:
        ss = [m for m in ss if (m.get("preset") or "") == want]
    total = len(ss)
    if getattr(a, "limit", 0):
        ss = ss[: a.limit]
    if not a.json:
        print("会话归档：%s    命中 %d 段（显示 %d）" % (ARCHIVE, total, len(ss)))
        if getattr(a, "days", 0):
            print("  窗口口径：最近 %d 天**有活动**（按最后活动倒序）⇒ 窗口内新建 %d 段 ｜ "
                  "窗口内续用 %d 段（创建更早、窗口内仍动过）" % (a.days, n_created, n_resumed))
        rows = [[str(i), _ms2txt(_ms_of(m, "createdAt", "tmin")), _ms2txt(_last_active(m)),
                 _short_sid(m.get("id")), _preset_label(m), str(m.get("title") or "")[:30],
                 m.get("n_user"), m.get("n_ptc")]
                for i, m in enumerate(ss, 1)]
        print(LOG._table([("#", True), ("创建", False), ("最后活动", False), ("会话", False),
                          ("模式", False), ("标题", False), ("用户轮", True), ("底层调用", True)], rows))
        all_ = _sessions_sorted(arc)
        n_sel = sum(1 for m in all_ if m.get("preset_source") == "selected")
        n_ses = sum(1 for m in all_ if m.get("preset") and m.get("preset_source") != "selected")
        n_none = sum(1 for m in all_ if not m.get("preset"))
        print("  模式来源：selected（权威）%d ｜ 会话快照（带 *）%d ｜ 无记录（?）%d ／ 共 %d 段"
              % (n_sel, n_ses, n_none, len(all_)))
        print("  图例：开发/生产 = 本仓预设 ｜ 创造/PTC/标准/极简 = DSH 原生 ｜ "
              "* = 值来自会话创建快照（未经 selected 确认）")
    if a.json:
        out = []
        for m in ss:
            d = dict(m)                        # 浅拷贝：别把 last_active_ms 写进状态里的原件
            d["last_active_ms"] = _last_active(m)
            out.append(d)
        _env("sessions", True, {"n": total, "shown": len(ss), "archive": str(ARCHIVE),
                                "window_days": getattr(a, "days", 0),
                                "n_created": n_created, "n_resumed": n_resumed,
                                "sessions": out})
    return 0


#: `audit-index` 的窗口对照天数：给出「按 createdAt 截断」vs「按活动区间截断」的差额读数
#: （DEF-20261115-02 要求 days=2/3 各给差额；口径变更前后各跑一次即可对比）。
AUDIT_WINDOW_DAYS = (2, 3)


def _window_diff(ss: list, days: int, now_ms: int | None = None) -> dict:
    """窗口对照（只读）：`days` 天内两种截断口径各命中多少段、差在哪几段。

    · 旧口径 `n_created` = `createdAt`（缺则 tmin）≥ cutoff；
    · 新口径 `n_interval` = `_last_active` ≥ cutoff（= 活动区间与"最近 N 天"有重叠）；
    · `n_lost` = 旧口径漏掉、新口径才收进来的段（"被恢复续用的老会话"）。
    """
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    cutoff = now_ms - days * 86400 * 1000
    created = [m for m in ss if _ms_of(m, "createdAt", "tmin") >= cutoff]
    active = [m for m in ss if _last_active(m) >= cutoff]
    cids = {str(m.get("id") or "") for m in created}
    lost = [m for m in active if str(m.get("id") or "") not in cids]
    return {"days": days, "n_created": len(created), "n_interval": len(active),
            "n_lost": len(lost),
            "lost": [{"id": str(m.get("id") or ""),
                      "created": _ms2txt(_ms_of(m, "createdAt", "tmin")),
                      "last_active": _ms2txt(_last_active(m)),
                      "n_user": m.get("n_user")}
                     for m in sorted(lost, key=_last_active, reverse=True)]}


def audit_index_doc(state: dict | None = None, index: dict | None = None) -> dict:
    r"""索引/状态/归档文件 **一致性审计**（纯读；`--self-test` ⑱ 与 `audit-index` 共用本实现）。

    判据（任一不满足 ⇒ `ok=False`，`n_diffs` 给项数）：
      ① `索引.json` 的 sid 集合 == `状态.json` 的 sid 集合（双向差集都为空）；
      ② 每个 sid：`索引.tmax` **不早于** `状态.tmax`（索引行必须跟着状态行走）；
      ③ `对话\<sid>.md` / `轨迹\<sid>.jsonl` 的集合 == `状态.json` 的 sid 集合。
    附带读数（**不参与判定**）：`windows` = 各窗口天数下两种截断口径的差额（见 `_window_diff`）、
    `processed_at_lag`（索引处理时刻落后状态，只影响"索引有多新"，不改内容）。

    ⚠️ 本函数**不修**任何东西；要修 = `audit-index --reindex`（先 `build_index()` 再审计，幂等）。
    2026-11-15 背景：复盘轮怀疑"索引陈旧"导致漏段，逐字段实测**推翻**（961 段全一致）——
    真根因是 `cmd_sessions` 的窗口口径。本判据留下来当**防回归**：索引/状态一旦真的漂移，当场红。
    """
    st = state if state is not None else _load_archive()
    ip = ARCHIVE / "索引.json"
    index_missing = not ip.is_file()
    index_corrupt = ""
    if index is not None:
        idx = index
    elif index_missing:
        idx = {"sessions": []}
    else:
        try:
            idx = json.loads(ip.read_text(encoding="utf-8"))
        except Exception as e:                                        # noqa: BLE001
            idx, index_corrupt = {"sessions": []}, str(e)[:120]
    S = {str(k): (v or {}) for k, v in (st.get("sessions") or {}).items()}
    I, blank_ids = {}, []
    for m in (idx.get("sessions") or []):
        m = m or {}
        sid = str(m.get("id") or "")
        if not sid:
            blank_ids.append(m)
            continue
        I[sid] = m
    missing_in_index = sorted(set(S) - set(I))
    missing_in_state = sorted(set(I) - set(S))
    tmax_lag, pt_lag = [], []
    for sid in sorted(set(S) & set(I)):
        a_t, b_t = _ms_of(S[sid], "tmax"), _ms_of(I[sid], "tmax")
        if b_t < a_t:
            tmax_lag.append({"id": sid, "state_tmax": a_t, "index_tmax": b_t,
                             "lag_s": int((a_t - b_t) / 1000)})
        pa, pb = str(S[sid].get("processed_at") or ""), str(I[sid].get("processed_at") or "")
        if pa and pb and pa > pb:
            pt_lag.append({"id": sid, "state": pa, "index": pb})
    d_dir, t_dir = ARCHIVE / "对话", ARCHIVE / "轨迹"
    md = {p.stem for p in d_dir.glob("*.md")} if d_dir.is_dir() else set()
    tr = {p.stem for p in t_dir.glob("*.jsonl")} if t_dir.is_dir() else set()
    md_only, md_missing = sorted(md - set(S)), sorted(set(S) - md)
    tr_only, tr_missing = sorted(tr - set(S)), sorted(set(S) - tr)
    n_diffs = (len(missing_in_index) + len(missing_in_state) + len(tmax_lag) + len(blank_ids)
               + len(md_only) + len(md_missing) + len(tr_only) + len(tr_missing)
               + (1 if index_missing else 0) + (1 if index_corrupt else 0))
    ss = list(S.values())
    return {"ok": n_diffs == 0, "n_diffs": n_diffs,
            "n_state": len(S), "n_index": len(I),
            "index_missing": index_missing, "index_corrupt": index_corrupt,
            "missing_in_index": missing_in_index, "missing_in_state": missing_in_state,
            "tmax_lag": tmax_lag, "processed_at_lag": pt_lag,
            "md_only": md_only, "md_missing": md_missing,
            "trace_only": tr_only, "trace_missing": tr_missing,
            "index_blank_id": len(blank_ids),
            "windows": [_window_diff(ss, d) for d in AUDIT_WINDOW_DAYS]}


def cmd_audit_index(a) -> int:
    r"""`audit-index`：全量审计 索引/状态/归档文件 + 窗口口径对照读数。

    `--reindex` = 先 `build_index()` 再审计（**幂等**：索引本就一致时重建不改变内容，只会刷新
    `generated` 时刻）⇒ 这是"用代码修、不手改 索引.json"的唯一入口。
    退出码：0 = 一致；1 = 有差（明细在输出里，`--json` 时 envelope `ok=false` 且**仍带 data**）。
    """
    info = None
    if getattr(a, "reindex", False):
        info = build_index()
    res = audit_index_doc()
    if info is not None:
        res["reindexed"] = info.get("count")
    ok = bool(res.get("ok"))
    if not a.json:
        print("索引审计：%s" % ARCHIVE)
        print("  状态 %d 段 ｜ 索引 %d 段 ｜ 差 %d 项%s%s"
              % (res["n_state"], res["n_index"], res["n_diffs"],
                 "（索引文件缺失）" if res.get("index_missing") else "",
                 "（索引解析失败：%s）" % res["index_corrupt"] if res.get("index_corrupt") else ""))
        if info is not None:
            print("  已重建索引（%s 段）后再审计 —— --reindex 幂等" % res.get("reindexed"))
        for title, key in (("索引缺行（状态有 / 索引无）", "missing_in_index"),
                           ("索引多行（索引有 / 状态无）", "missing_in_state"),
                           ("tmax 落后（索引行没跟上状态行）", "tmax_lag"),
                           ("对话 md 多出（无对应状态）", "md_only"),
                           ("对话 md 缺失（状态有 / 文件无）", "md_missing"),
                           ("轨迹 jsonl 多出", "trace_only"),
                           ("轨迹 jsonl 缺失", "trace_missing")):
            lst = res.get(key) or []
            if not lst:
                continue
            print("  ✗ %s：%d 条" % (title, len(lst)))
            for x in lst[:20]:
                if isinstance(x, dict):
                    print("      %s · 状态 tmax=%s / 索引 tmax=%s（落后 %s 秒）"
                          % (x.get("id"), x.get("state_tmax"), x.get("index_tmax"), x.get("lag_s")))
                else:
                    print("      %s" % x)
        if res.get("index_blank_id"):
            print("  ✗ 索引里有 %d 行没有 id（无法与状态对账）" % res["index_blank_id"])
        if res.get("processed_at_lag"):
            print("  ⚠ processed_at 落后 %d 条（不改内容，只说明索引没重建过；仅供判读）"
                  % len(res["processed_at_lag"]))
        print("  · 窗口口径对照（旧：createdAt ≥ cutoff ／ 新：活动区间 ≥ cutoff）")
        for w in res.get("windows") or []:
            print("      --days %d：旧 %d 段 ／ 新 %d 段 ／ 旧口径漏 %d 段"
                  % (w["days"], w["n_created"], w["n_interval"], w["n_lost"]))
            for x in w["lost"][:8]:
                print("        - %-44s 创建 %s ｜ 最后活动 %s ｜ 用户轮 %s"
                      % (x["id"][:44], x["created"], x["last_active"], x["n_user"]))
        print("  ==> %s" % ("索引/状态/归档文件一致 ✓" if ok
                            else "索引与状态不一致 ✗（修法：audit-index --reindex 幂等重建）"))
    if a.json:
        from _cli import emit_envelope                               # noqa: PLC0415
        emit_envelope("回看 audit-index", ok, data=res,
                      code="" if ok else "stale_index",
                      msg="" if ok else "索引/状态/归档文件不一致：%d 项" % res["n_diffs"])
    return 0 if ok else 1


def _pick_session(sessions: dict, sid: str):
    r"""按 `<sid>` 找一段会话 → `(meta | None, 候选数)`；**精确 > 前缀 > 剥 `session-` 前缀**。

    🔴 2026-11-03 修（现场实测）：`回看.py show 7a0b04b2` 报 `rejected: 归档里没有这段会话`，
    而归档目录里明明是 `session-7a0b04b2-…` —— 旧实现只做 `id == sid or id.startswith(sid)`，
    而 DSH 有些段落的 id 带 `session-` 前缀 ⇒ **短 id 一律匹配不到**。
    为什么必须修：复盘证据包 / 对话索引 / 判断篇里一律用 **8 位短 id**，
    `.agents\prompts\每日复盘_0300.md` 也是让人 `回看.py show <sid>` 读原文 ⇒
    "按任务书给的 id 读会话"直接读不到（2026-11-03 三个只读审计子代理全都撞上，各自改用
    zstd 原档或全 sid 绕过）。候选 >1 ⇒ 调用方必须报歧义，**不许随便挑一个**。

    ⚠️ 本 docstring 必须保持 **raw**（前缀 r 的三引号）：里面写的是 Windows 路径，
    非 raw 会触发 `SyntaxWarning: invalid escape sequence` —— 与 IMP-20261102-02 同族。
    """
    sid = (sid or "").strip()
    if not sid:
        return None, 0
    vals = list(sessions.values())
    for m in vals:
        if str(m.get("id") or "") == sid:
            return m, 1
    hits = [m for m in vals if str(m.get("id") or "").startswith(sid)]
    if not hits:
        hits = [m for m in vals if str(m.get("id") or "").startswith("session-" + sid)]
    if not hits:
        hits = [m for m in vals if ("-" + sid) in str(m.get("id") or "")]
    if len(hits) == 1:
        return hits[0], 1
    return (hits[0] if hits else None), len(hits)


def cmd_show(a) -> int:
    sid = a.sid
    arc = _load_archive()
    meta, n_hits = _pick_session(arc.get("sessions", {}), sid)
    if n_hits > 1:
        print("rejected: 短 id `%s` 命中 %d 段会话（有歧义）；请给更长前缀或完整 sid"
              % (sid, n_hits), file=sys.stderr)
        _env("show", False, {}, code="bad_args", msg="ambiguous session id: %s（%d 个候选）"
             % (sid, n_hits))
        return 2
    if meta is None:
        print("rejected: 归档里没有这段会话（%s）；用 回看.py sessions 看清单" % sid, file=sys.stderr)
        _env("show", False, {}, code="rejected", msg="no such session: %s" % sid)
        return 1
    md_path = ARCHIVE / "对话" / (meta["id"] + ".md")
    tr_path = ARCHIVE / "轨迹" / (meta["id"] + ".jsonl")
    head = []
    if md_path.is_file():
        head = md_path.read_text(encoding="utf-8", errors="replace").splitlines()[: a.head]
    if not a.json:
        print("会话 %s" % meta["id"])
        print("  标题：%s ｜ 时间：%s" % (meta.get("title") or "(无标题)", _ms2txt(meta.get("createdAt") or meta.get("tmin"))))
        print("  轮次：用户 %s / 助手 %s ｜ 顶层调用 %s ｜ 底层调用 %s"
              % (meta.get("n_user"), meta.get("n_asst"), meta.get("n_call"), meta.get("n_ptc")))
        print("  对话：%s（%s）" % (md_path, _fmt_size(md_path)))
        print("  轨迹：%s（%s）" % (tr_path, _fmt_size(tr_path)))
        print("  ---- 开头 %d 行 ----" % a.head)
        for ln in head:
            print("  " + ln)
    if a.json:
        _env("show", True, {"session": meta, "对话": str(md_path), "轨迹": str(tr_path), "head": head})
    return 0


def _fmt_size(p: Path) -> str:
    try:
        return LOG._fmt_bytes(p.stat().st_size)
    except Exception:                                                 # noqa: BLE001
        return "-"


def cmd_分析(a) -> int:
    """四维度复盘（合并自 dsh-session-miner 的 分析.py）：自动化机会 / backlog / 效率 / 洞察。"""
    import collections
    import re
    arc = _load_archive()
    ss = _sessions_sorted(arc)
    if not ss:
        print("没有归档会话：先跑 回看.py ingest", file=sys.stderr)
        _env("分析", False, {}, code="rejected", msg="archive empty")
        return 1
    pair = collections.Counter()
    re_read = collections.Counter()
    for fp in (ARCHIVE / "轨迹").glob("*.jsonl"):
        names = []
        seen_read = collections.Counter()
        for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                t = json.loads(line)
            except Exception:                                         # noqa: BLE001
                continue
            nm = t.get("name")
            # ⚠️ 只统计**底层操作**序列（kind=ptc）：混进顶层 tool/call 会让
            # "pwsh → run_code" 这类无意义组合霸榜（2026-10-12 实测），失去"可脚本化环节"的意义。
            if nm and t.get("kind") == "ptc":
                names.append(nm)
            if nm == "read":
                mm = re.search(r'file_path["\s:]+([^"\}\s,]+)', t.get("args") or "")
                if mm:
                    seen_read[mm.group(1).strip()] += 1
        for x, y in zip(names, names[1:]):
            pair[(x, y)] += 1
        for f, c in seen_read.items():
            if c >= 3:
                re_read[f] += 1
    backlog_pat = re.compile(r"(待办|待完成|未完成|技术债|待决策|待定|遗留|未决|下一步|TODO|待跟进|待修复|待验证|待补|待升级|待签字|待处理)", re.I)
    pit_pat = re.compile(r"(踩坑|报错|失败|异常|修复|bug|Error|fix)", re.I)
    backlog, pits = [], []
    for fp in (ARCHIVE / "对话").glob("*.md"):
        for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            if 4 < len(line) < 200 and backlog_pat.search(line):
                backlog.append((fp.stem[:8], line.strip()[:160]))
            if 4 < len(line) < 200 and pit_pat.search(line) and len(pits) <= 240:
                pits.append(line.strip()[:160])
    eff = sorted(((m.get("id", ""), m.get("title"), m.get("n_ptc", 0), m.get("n_user", 0),
                   (m.get("ptc_tools") or {}).get("read", 0), (m.get("ptc_tools") or {}).get("write", 0))
                  for m in ss), key=lambda x: -x[2])[:15]
    today = datetime.now(CST).strftime("%Y-%m-%d")
    md = ["# DSH 会话四维度复盘（总览）", "",
          "生成：%s ｜ 工作区：%s ｜ 会话 **%d** 段 ｜ 底层调用累计 **%d** 次"
          % (datetime.now(CST).strftime("%Y-%m-%d %H:%M"), WORKSPACE, len(ss),
             sum(m.get("n_ptc", 0) for m in ss)),
          "", "> 用途：回看操作 -> 找缺陷 -> 找优化方向（自我优化）。操作流水用 回看.py list/stats。",
          "", "## 一、工作流自动化机会（可脚本化/技能化的环节）",
          "", "### 高频相邻工具对（常连续出现 ⇒ 可合并成一步或固化成技能）", "",
          "| 工具对 | 次数 |", "|:--|--:|"]
    for (x, y), c in pair.most_common(20):
        md.append("| %s → %s | %d |" % (x, y, c))
    md += ["", "### 同一会话内被反复读取的同一文件（≥3 次 ⇒ 提示可缓存/批量/常驻上下文）", "",
           "| 文件 | 被反复读取的会话数 |", "|:--|--:|"]
    for f, c in re_read.most_common(15):
        md.append("| %s | %d |" % (f, c))
    md += ["", "## 二、项目 backlog 与待决策（对话里命中的待办信号）",
           "", "命中线数：**%d**" % len(backlog), "", "### 抽样（≤30 条）"]
    for sid, line in backlog[:30]:
        md.append("- %s %s" % (sid, line))
    md += ["", "## 三、调用效率（按底层调用数 Top 会话）", "",
           "| 会话 | 标题 | 底层调用 | 用户轮 | read | write |", "|:--|:--|--:|--:|--:|--:|"]
    for sid, title, n_ptc, n_user, r, w in eff:
        md.append("| %s | %s | %d | %d | %d | %d |" % (sid[:8], str(title or "")[:24], n_ptc, n_user, r, w))
    md += ["", "## 四、内容洞察（踩坑/报错信号抽样 ≤30 条）"]
    for p in pits[:30]:
        md.append("- " + p)
    rep = ARCHIVE / "分析报告"
    if not _DRY_RUN:
        rep.mkdir(parents=True, exist_ok=True)
        (rep / "总览.md").write_text("\n".join(md), encoding="utf-8")
        last = (arc.get("last_run") or "")[:10]
        new = [m for m in ss if str(m.get("processed_at") or "") >= (arc.get("last_run") or "")]
        day = ["# DSH 会话复盘 · %s 快照" % today, "",
               "会话总数 %d ｜ 本次新增 **%d** 段（上次采集 %s）" % (len(ss), len(new), last or "-"),
               "", "## 本次新增会话", "", "| 会话 | 标题 | 底层调用 | 用户轮 |", "|:--|:--|--:|--:|"]
        for m in new:
            day.append("| %s | %s | %s | %s |" % (m.get("id", "")[:8], str(m.get("title") or "")[:30],
                                                  m.get("n_ptc", 0), m.get("n_user", 0)))
        start = next((i for i, t in enumerate(md) if t.startswith("## 一、")), 0)
        day += ["", "## 四维度要点（同总览）", ""] + md[start:]
        (rep / ("%s.md" % today)).write_text("\n".join(day), encoding="utf-8")
    if not a.json:
        print("四维度复盘已生成：%s" % (rep / "总览.md"))
        print("  会话 %d 段 ｜ 高频工具对 %d 组 ｜ 反复读同一文件 %d 个 ｜ 待办信号 %d 条 ｜ 踩坑信号 %d 条"
              % (len(ss), len(pair), len(re_read), len(backlog), len(pits)))
        print("  当日快照：%s" % (rep / ("%s.md" % today)))
    if a.json:
        _env("分析", True, {"report": str(rep / "总览.md"), "day": str(rep / ("%s.md" % today)),
                            "sessions": len(ss), "tool_pairs": [["%s→%s" % k, v] for k, v in pair.most_common(20)],
                            "repeat_reads": re_read.most_common(15), "backlog_n": len(backlog),
                            "pit_n": len(pits)})
    return 0


# ---------------------------------------------------------------- 查询
def _guard_cap(fn, a) -> int:
    """读取上限非法（DEF-20261017-02 N2）⇒ **仪器拒跑**：给一句人话 + rc=2，不留裸栈。

    为什么在这里兜：`iter_runs` 现在对越界的 cap（含环境变量通道）**fail-closed 抛 ValueError**
    —— 那是"仪器死了"的正确语义，但直接漏到 CLI 就是一段 traceback（rc=1），
    而 `回看.py` 的 ingest/list/stats 既有手工调用也有计划任务在跑 ⇒ 报错要**可读且可判**。
    ⚠️ 不许把它降级成"回落默认继续跑"：那就把"仪器拒跑"变成了静默降级。
    """
    try:
        LOG.resolve_max_files()
    except ValueError as e:
        print("bad_args: 读取上限非法 ⇒ 仪器拒跑：%s" % e, file=sys.stderr)
        return 2
    return fn(a)


def _collect_ops(days: int):
    """→ (ops, scan)。`scan` = `日志.iter_runs` 的 **RunList**（带 已读/总数/截断）。

    ⚠️ 必须把 scan 交出去并打印（缺陷单 DEF-20261017-01 的同类）：台账是"人对本项目做过什么"的账本，
    静默截断 = **有人做过的事看不见**。旧版这里直接吞掉上限，看起来像"那几天没操作"。
    """
    ops = []
    scan = LOG.iter_runs(days=days)
    for r in scan:
        for e in LOG.read_events(r):
            if str(e.get("event", "")).startswith(OPS_PREFIX):
                e["_run_id"] = r.run_id
                ops.append(e)
    return ops, scan


def _scan_note(scan) -> list:
    """截断告警（人读 + --json 都带）—— 不截断时返回空。"""
    if scan is None or not getattr(scan, "truncated", False):
        return []
    return ["⚠ 台账窗口被上限截断：%s —— 更早的操作**没读到**（不是没发生）；"
            "提高 ADATA_LOG_MAX_FILES 或分天跑" % scan.coverage()]


def _seed_seen(days: int = 7) -> set:
    """从既有账本回填"已入账操作"指纹 —— 首次引入去重时用，防 --full 把历史又写一遍。

    2026-10-12 实测踩过：seen 是空集时 --full 回补会把同一批操作再写一次（查询侧去重只救了人读视图，
    文件体积照样翻倍）。故 SEEN 缺失/为空时先播种。
    2026-10-17（DEF-20261017-01）：播种窗口本身被上限截断时**必须吭声** —— 静默截断会让旧操作
    漏进 seen，等价于把上面那条 bug 重新放回来（只是更隐蔽）。
    """
    seen = set()
    scan = LOG.iter_runs(days=days)
    for note in _scan_note(scan):
        print(note, file=sys.stderr)
    for r in scan:
        for e in LOG.read_events(r):
            if e.get("event") != "op.call":
                continue
            d = e.get("data") or {}
            if d.get("session") and d.get("sub"):
                seen.add(hashlib.sha1(("%s|%s" % (d["session"], d["sub"])).encode("utf-8")).hexdigest()[:16])
    return seen


def _dedup(ops: list) -> list:
    """同一操作只留最早那条（防 --full 回补与增量窗口重叠造成重复行）。"""
    best = {}
    for e in ops:
        d = e.get("data") or {}
        k = (d.get("session"), d.get("sub"))
        if k == (None, None):
            best[id(e)] = e
            continue
        cur = best.get(k)
        if cur is None or _op_time(e) < _op_time(cur):
            best[k] = e
    return list(best.values())


def _op_time(e) -> str:
    d = e.get("data") or {}
    return str(d.get("op_ts") or e.get("ts") or "")


def cmd_list(a) -> int:
    _ops, scan = _collect_ops(a.days)
    ops = _dedup([e for e in _ops
                  if e.get("event") in ("op.call", "op.human", "op.run")])
    cutoff = (datetime.now(LOG.CST) - timedelta(days=a.days)).isoformat()
    ops = [e for e in ops if _op_time(e) >= cutoff]
    if a.source:
        ops = [e for e in ops if (e.get("data") or {}).get("source") == a.source]
    if a.tool:
        ops = [e for e in ops if (e.get("data") or {}).get("tool") == a.tool]
    if a.errors:
        ops = [e for e in ops if (e.get("data") or {}).get("ok") is False]
    ops.sort(key=_op_time, reverse=True)
    total = len(ops)
    ops = ops[: a.limit]
    if not a.json:
        print("操作台账：窗口 %d 天    命中 %d 条（显示前 %d）    日志账本 %s"
              % (a.days, total, len(ops), scan.coverage()))
        for note in _scan_note(scan):
            print("  " + note)
        rows = []
        for e in ops:
            d = e.get("data") or {}
            ok = {True: "✓", False: "✗", None: "-"}.get(d.get("ok"), "-")
            rows.append([_op_time(e)[11:19], d.get("source") or "", d.get("tool") or "",
                         ok, d.get("dur_ms") if d.get("dur_ms") is not None else "-",
                         str(e.get("msg", ""))[:88]])
        print(LOG._table([("时刻", False), ("来源", False), ("工具", False), ("结果", False),
                          ("耗时ms", True), ("操作/摘要", False)], rows))
    if a.json:
        _env("ops list", True, {"days": a.days, "n": total, "shown": len(ops),
                                "scan": scan.as_dict(), "scan_warnings": _scan_note(scan),
                                "ops": [{k: v for k, v in e.items() if k != "_run_id"} for e in ops]})
    return 0


def cmd_stats(a) -> int:
    ops, scan = _collect_ops(a.days)
    calls = _dedup([e for e in ops if e.get("event") in ("op.call", "op.human", "op.run")])
    cutoff = (datetime.now(LOG.CST) - timedelta(days=a.days)).isoformat()
    calls = [e for e in calls if _op_time(e) >= cutoff]
    by_src, by_tool, by_day, fails = {}, {}, {}, []
    for e in calls:
        d = e.get("data") or {}
        src = d.get("source") or "?"
        by_src[src] = by_src.get(src, 0) + 1
        tool = d.get("tool") or "?"
        t = by_tool.setdefault(tool, {"tool": tool, "n": 0, "ok": 0, "err": 0, "ms": 0})
        t["n"] += 1
        t["ms"] += int(d.get("dur_ms") or 0)
        if d.get("ok") is False:
            t["err"] += 1
            fails.append({"op_ts": _op_time(e), "tool": tool, "msg": str(e.get("msg"))[:120],
                          "result": str(d.get("result"))[:160]})
        elif d.get("ok") is True:
            t["ok"] += 1
        day = _op_time(e)[:10]
        by_day[day] = by_day.get(day, 0) + 1
    ingests = [e for e in ops if e.get("event") == "op.ingest"]
    newest = max([_op_time(e) for e in calls], default="")
    lag_h = None
    if newest:
        try:
            lag_h = round((datetime.now(LOG.CST) - datetime.fromisoformat(newest)).total_seconds() / 3600, 1)
        except Exception:                                             # noqa: BLE001
            pass
    if not a.json:
        print("操作台账：窗口 %d 天    操作 %d 条    最新一条 %s（%s 小时前）    日志账本 %s"
              % (a.days, len(calls), newest or "-", lag_h if lag_h is not None else "-", scan.coverage()))
        for note in _scan_note(scan):
            print("  " + note)
        if by_src:
            print("  来源：" + "  ".join("%s=%d" % kv for kv in sorted(by_src.items(), key=lambda x: -x[1])))
        if by_day:
            print(LOG._table([("日期", False), ("操作", True)],
                             [[k, v] for k, v in sorted(by_day.items(), reverse=True)]))
        if by_tool:
            print(LOG._table([("工具", False), ("次数", True), ("成功", True), ("失败", True), ("总耗时ms", True)],
                             [[t["tool"], t["n"], t["ok"], t["err"], t["ms"]]
                              for t in sorted(by_tool.values(), key=lambda x: -x["n"])]))
        if fails:
            print("最近失败操作（前 8）：")
            for f in fails[:8]:
                print("  %s  %-8s %s" % (f["op_ts"][11:19], f["tool"], f["msg"]))
        if ingests:
            last = ingests[-1]
            print("最近入库：%s  %s" % (_op_time(last), str(last.get("msg"))[:80]))
    if a.json:
        _env("ops stats", True, {"days": a.days, "n_ops": len(calls), "by_source": by_src,
                                 "by_day": by_day, "by_tool": sorted(by_tool.values(), key=lambda x: -x["n"]),
                                 "fails": fails[:50], "newest_op": newest, "lag_hours": lag_h,
                                 "scan": scan.as_dict(), "scan_warnings": _scan_note(scan),
                                 "last_ingest": (str(ingests[-1].get("msg")) if ingests else None)})
    return 0


# ---------------------------------------------------------------- ④ run 包装
def _git_changed() -> set:
    try:
        p = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                           capture_output=True, timeout=30)
        return set(p.stdout.decode("utf-8", "replace").splitlines())
    except Exception:                                                 # noqa: BLE001
        return set()


def cmd_run(a) -> int:
    if not a.cmd:
        print("bad_args: run 需要命令（用法：回看.py run -- <cmd...>）", file=sys.stderr)
        return 2
    log = LOG.setup("回看", console=False)
    before = _git_changed()
    t0 = time.time()
    p = subprocess.run(a.cmd, capture_output=True, cwd=str(ROOT))
    dur = int((time.time() - t0) * 1000)
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    changed = sorted(_git_changed() - before)[:50]
    log.event("op.run", " ".join(a.cmd)[:200],
              data={"source": "wrapped", "tool": "run", "ok": p.returncode == 0, "dur_ms": dur,
                    "op_ts": _now_iso(), "rc": p.returncode, "args": {"command": " ".join(a.cmd)[:400]},
                    "result_len": len(out) + len(err),
                    "result": (out[-300:] + ("\n[stderr]\n" + err[-300:] if err else "")).strip(),
                    "artifacts": changed})
    log.done(p.returncode)
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    if err:
        print(err, end="" if err.endswith("\n") else "\n", file=sys.stderr)
    if a.json:
        _env("ops run", p.returncode == 0, {"rc": p.returncode, "dur_ms": dur, "artifacts": changed,
                                            "stdout_tail": out[-500:], "stderr_tail": err[-500:]},
             code="rejected", msg="rc=%d" % p.returncode)
    return p.returncode


# ---------------------------------------------------------------- ③ 被动触发（计划任务）
def cmd_hook(a) -> int:
    action = a.action
    every = a.every
    py = str(ROOT / ".venv" / "Scripts" / "python.exe")
    script = str(Path(__file__).resolve())
    tr = '"%s" "%s" ingest --source all' % (py, script)
    if action == "install":
        p = subprocess.run(["schtasks", "/Create", "/TN", TASK, "/TR", tr,
                            "/SC", "MINUTE", "/MO", str(every), "/F"], capture_output=True)
        ok = p.returncode == 0
        sout = p.stdout.decode("utf-8", "replace").strip()
        serr = p.stderr.decode("utf-8", "replace").strip()
        if not a.json:
            if ok:
                print("[hook] 已注册计划任务「%s」：每 %d 分钟 ingest 一次（被动采集，无需人管）" % (TASK, every))
                print("[hook] 命令: %s" % tr)
            else:
                print("[hook] 注册失败：%s%s" % (sout, serr), file=sys.stderr)
        if a.json:
            _env("ops hook install", ok, {"action": "install", "task": TASK, "every_min": every,
                                          "cmd": tr, "stdout": sout, "stderr": serr},
                 code="rejected", msg=serr or sout)
        return 0 if ok else 1
    if action in ("uninstall", "remove"):
        p = subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], capture_output=True)
        ok = p.returncode == 0
        if not a.json:
            print("[hook] %s「%s」" % ("已注销" if ok else "注销失败", TASK))
        if a.json:
            _env("ops hook uninstall", ok, {"action": "uninstall", "task": TASK,
                                            "stdout": p.stdout.decode("utf-8", "replace").strip()},
                 code="rejected", msg=p.stderr.decode("utf-8", "replace").strip())
        return 0 if ok else 1
    p = subprocess.run(["schtasks", "/Query", "/TN", TASK, "/FO", "LIST", "/V"], capture_output=True)
    registered = p.returncode == 0
    text = p.stdout.decode("utf-8", "replace") if registered else ""
    next_run = last_run = last_result = ""
    for ln in text.splitlines():
        if ":" not in ln:
            continue
        k, _, v = ln.partition(":")
        k, v = k.strip().lower(), v.strip()
        if k in ("next run time", "下次运行时间"):
            next_run = v
        elif k in ("last run time", "上次运行时间"):
            last_run = v
        elif k in ("last result", "上次结果"):
            last_result = v
    if not a.json:
        if registered:
            print("[hook] 「%s」已注册：下次 %s ｜ 上次 %s（结果 %s）" % (TASK, next_run or "-", last_run or "-", last_result or "-"))
        else:
            print("[hook] 「%s」未注册 —— 用 回看.py hook install 注册（否则只能手动 ingest）" % TASK)
    if a.json:
        _env("ops hook status", True, {"action": "status", "task": TASK, "registered": registered,
                                       "next_run": next_run, "last_run": last_run, "last_result": last_result})
    return 0 if registered else 1


# ---------------------------------------------------------------- 自检
def self_test() -> int:
    n_pass = n_fail = 0
    results = []

    def check(name: str, cond: bool, note: str = "") -> None:
        nonlocal n_pass, n_fail
        if cond:
            n_pass += 1
        else:
            n_fail += 1
        results.append((name, bool(cond), note))
        print(("PASS  " if cond else "FAIL  ") + name + (("    " + note) if note and not cond else ""))

    env_back = {k: os.environ.get(k) for k in ("ADATA_LOG_DIR", "ADATA_LOG_CONSOLE", "ADATA_LOG")}
    tmp = Path(tempfile.mkdtemp(prefix="adata_ops_st_"))
    global PS_HISTORY, STATE_PS, STATE_DSH
    keep_ps = (PS_HISTORY, STATE_PS)
    keep_dsh = STATE_DSH
    try:
        os.environ["ADATA_LOG_DIR"] = str(tmp)
        os.environ["ADATA_LOG_CONSOLE"] = "0"
        LOG._reset_for_test()
        lg = LOG.setup("回看自检", console=False)
        lg.event("op.call", "edit x.py",
                 data={"source": "dsh", "session": "s1", "tool": "edit", "ok": True, "dur_ms": 12,
                       "op_ts": "2026-10-12T16:36:37.459+08:00",
                       "args": {"file_path": r"E:\A-data\x.py", "new_string_chars": 999},
                       "result_len": 5, "result": "Done"})
        lg.event("op.call", "grep bad", data={"source": "dsh", "tool": "grep", "ok": False,
                                              "op_ts": "2026-10-12T16:40:00.000+08:00"})
        lg.event("op.call", "pwsh token", data={"source": "dsh", "tool": "pwsh", "ok": True,
                                                "op_ts": "2026-10-12T16:41:00.000+08:00",
                                                "args": {"command": "curl -H 'Authorization: Bearer abcdef123456' --token SUPERSECRET123456"}})
        lg.done(0)
        f = Path(lg.path)
        recs = [json.loads(l) for l in f.read_text(encoding="utf-8").strip().splitlines()]
        call = [r for r in recs if r.get("event") == "op.call"]
        check("① 一条操作落一条 op.call（含结果与耗时）",
              len(call) == 3 and call[0]["data"]["dur_ms"] == 12 and call[0]["data"]["result"] == "Done")
        check("① 内容类参数不落正文（只记 *_chars）",
              "new_string_chars" in call[0]["data"]["args"] and "new_string" not in call[0]["data"]["args"])
        check("② 失败操作 ok=false 且级别不误报（INFO）",
              any((r.get("data") or {}).get("ok") is False and r.get("level") == "INFO" for r in call))
        txt = f.read_text(encoding="utf-8")
        check("③ 负例：Bearer/令牌明文不得进盘", "abcdef123456" not in txt and "SUPERSECRET123456" not in txt)
        check("④ 摘要优先取 command/file_path",
              _summary_of("pwsh", {"command": "echo hi"}).startswith("echo hi")
              and _summary_of("read", {"file_path": r"E:\A-data\a.py"}).endswith("a.py"))

        hist = tmp / "ConsoleHost_history.txt"
        hist.write_text("git status\npython 日志.py list\n", encoding="utf-8")
        PS_HISTORY, STATE_PS = hist, tmp / ".ops_ps_state.json"
        r1 = ingest_ps(None, dry_run=True)
        check("⑤ PS 历史识别 2 条（dry-run）", r1["ops"] == 2, str(r1))
        if _iso_py().is_file() and DECODER.is_file():
            STATE_DSH = tmp / ".ops_state.json"
            r1 = ingest_dsh(None, since=(date.today() - timedelta(days=1)).isoformat(),
                            max_ops=50, dry_run=True)
            r2 = ingest_dsh(None, since=(date.today() - timedelta(days=1)).isoformat(),
                            max_ops=50, dry_run=True)
            check("⑥ 解码器可用（首次入账计数 > 0 或 0 由窗口决定）", r1.get("ok") and r2.get("ok"), str(r1)[:200])
        else:
            check("⑥ 解码器（跳过：隔离解释器缺失）", True, "skip")

        LOG._reset_for_test()
        lg2 = LOG.setup("回看自检2", console=False)

        class _R:
            cmd = [sys.executable, "-c", "import sys;print('hello-ops');sys.exit(3)"]
            json = False
        rc = cmd_run(_R())
        lg2._flush()
        recs = [json.loads(l) for l in Path(lg2.path).read_text(encoding="utf-8").strip().splitlines()]
        runs = [r for r in recs if r.get("event") == "op.run"]
        check("⑦ run 包装：rc=3 且输出尾落账", rc == 3 and runs and runs[0]["data"]["rc"] == 3
              and "hello-ops" in runs[0]["data"]["result"], str(runs[:1])[:200])

        class _L:
            days, source, tool, errors, limit, json = 3, "dsh", "", True, 50, False
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            cmd_list(_L())
        finally:
            sys.stdout = old
        check("⑧ list --errors 能跑出人读表", "命中" in buf.getvalue(), buf.getvalue()[:120])

        class _H:
            action, every, json = "status", 30, False
        rc = cmd_hook(_H())
        # ⚠️ 不许写成"未注册 ⇒ rc=1"这种**环境相关**断言（2026-10-12 踩过：装上计划任务后自检就红了）。
        # 正确的不变量：rc 必须与 schtasks 的真实状态一致（在挂=0 / 没挂=1），且不许假报在挂。
        reg = subprocess.run(["schtasks", "/Query", "/TN", TASK], capture_output=True).returncode == 0
        check("⑨ hook status 的 rc 与计划任务真实状态一致", rc == (0 if reg else 1),
              "schtasks registered=%s rc=%s" % (reg, rc))

        # ⑩ 工作区过滤（负例 + 正例）：夹具会话 cwd 不在 E:\A-data 的**必须被挡掉**
        if _iso_py().is_file() and DECODER.is_file():
            fix = tmp / "sessions"
            mk = ("import sys,zstandard;"
                  "open(sys.argv[2],'wb').write(zstandard.ZstdCompressor().compress(open(sys.argv[1],'rb').read()))")
            for name, cwd in (("ours", r"E:\A-data"), ("theirs", r"D:\other")):
                d = fix / "--E-A-data--" / name
                d.mkdir(parents=True, exist_ok=True)
                payload = "\n".join([
                    json.dumps({"type": "session", "cwd": cwd, "time": 1791800000000}),
                    json.dumps({"type": "tool/ptc-dispatch-start", "time": 1791800000000,
                                "data": {"name": "pwsh", "subCallId": "c:1", "arguments": {"command": "echo hi"}}}),
                    json.dumps({"type": "tool/ptc-dispatch", "time": 1791800001000,
                                "data": {"name": "pwsh", "subCallId": "c:1", "arguments": {"command": "echo hi"},
                                         "isError": False, "content": [{"type": "text", "text": "hi"}]}}),
                ])
                src = tmp / ("payload_%s.jsonl" % name)
                src.write_text(payload, encoding="utf-8")
                subprocess.run([str(_iso_py()), "-c", mk, str(src), str(d / "session.v4.jsonl.zstd")],
                               capture_output=True)
            pp = subprocess.run([str(_iso_py()), str(DECODER), "--root", str(fix), "--workspace", r"E:\A-data",
                                 "--state", str(tmp / "ops_ws.json"), "--dry-run"], capture_output=True)
            ls = [json.loads(l) for l in pp.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
            summ = ([x for x in ls if x.get("_summary")] or [{}])[-1]
            check(r"⑩ 负例：非本工作区会话被挡掉（cwd=D:\other）", summ.get("sessions_foreign") == 1, str(summ)[:220])
            check(r"⑩ 正例：本工作区会话照收（cwd=E:\A-data）",
                  summ.get("sessions_archived") == 1 and summ.get("ops") == 1, str(summ)[:220])

            # ⑩b 格式漂移护栏（负例）：源里出现**比 v4 更高的格式**时，解码器必须 rc=2 明确报错，
            #     而不是"glob 匹配不到 ⇒ 归档空写、水位照推、门禁照绿"。
            #     2026-10-19 加（DEF-20261019-03 连带项）：DSH 升级改会话格式是**发生过两次**的事
            #     （v0→v3→v4），这条改动把"静默漏"变成"当场红"。
            fix2 = tmp / "drift_sessions"
            d5 = fix2 / "--E-A-data--" / "future"
            d5.mkdir(parents=True, exist_ok=True)
            (d5 / "session.v5.jsonl.zstd").write_bytes(b"not-a-real-frame")
            pp2 = subprocess.run([str(_iso_py()), str(DECODER), "--root", str(fix2), "--workspace", r"E:\A-data",
                                  "--state", str(tmp / "ops_drift.json"), "--dry-run"], capture_output=True)
            ls2 = [json.loads(l) for l in pp2.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
            summ2 = ([x for x in ls2 if x.get("_summary")] or [{}])[-1]
            check("⑩b 负例：v5 格式漂移被判红（rc=2 + 明确报错，不静默漏）",
                  pp2.returncode == 2 and "格式漂移" in str(summ2.get("error", "")), str(summ2)[:240])
            check("⑩b 正例：健康源给出格式读数（format_drift_count=0 且计数里有 v4）",
                  isinstance(summ.get("source_format_counts"), dict)
                  and summ.get("format_drift_count") == 0
                  and summ.get("session_format_version") == 4
                  and summ.get("source_format_counts", {}).get("4", 0) >= 1,
                  str(summ.get("source_format_counts"))[:160])
        else:
            check("⑩ 工作区过滤（跳过：隔离解释器缺失）", True, "skip")

        # ⑪⑫⑬ 归档三件套（索引用**临时归档**，不动真资产）
        global ARCHIVE
        keep_arc, ARCHIVE = ARCHIVE, tmp / "arc"
        (ARCHIVE / "对话").mkdir(parents=True, exist_ok=True)
        (ARCHIVE / "轨迹").mkdir(parents=True, exist_ok=True)
        (ARCHIVE / "状态.json").write_text(json.dumps(
            {"last_run": "2026-10-12T00:00:00",
             "sessions": {"s1": {"id": "s1", "title": "示例会话", "n_user": 2, "n_asst": 3, "n_call": 4, "n_ptc": 5,
                                 "ptc_tools": {"read": 3, "write": 2}, "topcall_tools": {"run_code": 4},
                                 "createdAt": 1791800000000, "first_user": "帮我看看日志",
                                 "processed_at": "2026-10-12T01:00:00"}}}, ensure_ascii=False), encoding="utf-8")
        (ARCHIVE / "对话" / "s1.md").write_text("### 用户\n帮我看看日志\n### 助手\n踩坑：这里失败过\n", encoding="utf-8")
        (ARCHIVE / "轨迹" / "s1.jsonl").write_text("\n".join([
            json.dumps({"session": "s1", "time": 1, "kind": "ptc", "name": "read",
                        "args": json.dumps({"file_path": r"E:\A-data\a.py"})}),
            json.dumps({"session": "s1", "time": 2, "kind": "ptc", "name": "read",
                        "args": json.dumps({"file_path": r"E:\A-data\a.py"})}),
            json.dumps({"session": "s1", "time": 3, "kind": "ptc", "name": "edit", "args": "{}"}),
        ]) + "\n", encoding="utf-8")
        info = build_index()
        check("⑪ 索引重建：会话数 + 汇总 + 两个文件落盘",
              info["count"] == 1 and (ARCHIVE / "索引.md").is_file() and (ARCHIVE / "索引.json").is_file()
              and "示例会话" in (ARCHIVE / "索引.md").read_text(encoding="utf-8"), str(info)[:160])

        class _A:
            json = False
        buf, old = io.StringIO(), sys.stdout
        sys.stdout = buf
        try:
            rc_an = cmd_分析(_A())
        finally:
            sys.stdout = old
        check("⑫ 四维度复盘：报告落盘且不炸", rc_an == 0 and (ARCHIVE / "分析报告" / "总览.md").is_file(),
              buf.getvalue()[:160])

        class _S:
            days, limit, json = 0, 5, False
        buf, old = io.StringIO(), sys.stdout
        sys.stdout = buf
        try:
            rc_s = cmd_sessions(_S())
        finally:
            sys.stdout = old
        check("⑬ 会话清单能出人读表", rc_s == 0 and "示例会话" in buf.getvalue(), buf.getvalue()[:140])
        # ⑱（2026-11-15 加，DEF-20261115-02）：索引/状态/归档文件一致性审计。
        #   为什么有这条：复盘轮曾把"对话索引漏段"误判成"`索引.json` 陈旧"（逐字段实测推翻：
        #   961 段全一致）。索引本身没错，但**没有任何判据在看它** —— 真漂移时只能靠人肉对账。
        #   正例 = 索引刚由 build_index() 重建；负例 = 索引 tmax 落后 / 索引缺行（必须判红）。
        _ok0 = audit_index_doc()
        check("⑱ 正例：索引.json ↔ 状态.json ↔ 对话/轨迹 三集合一致 ⇒ ok、差 0 项",
              _ok0["ok"] and _ok0["n_diffs"] == 0,
              "n_diffs=%s missing=%s" % (_ok0["n_diffs"], _ok0["missing_in_index"]))
        _st_doc = _load_archive()
        _idx_doc = json.loads((ARCHIVE / "索引.json").read_text(encoding="utf-8"))
        _bad = json.loads(json.dumps(_idx_doc))
        _bad["sessions"][0]["tmax"] = int(_bad["sessions"][0].get("tmax") or 0) - 7200 * 1000
        _r1 = audit_index_doc(_st_doc, _bad)
        check("⑱-2 负例：索引行 tmax 比状态早 2h ⇒ 判红 + 点出落后秒数",
              (not _r1["ok"]) and bool(_r1["tmax_lag"]) and _r1["tmax_lag"][0]["lag_s"] == 7200,
              str(_r1["tmax_lag"])[:160])
        _bad2 = json.loads(json.dumps(_idx_doc))
        _bad2["sessions"] = [m for m in _bad2["sessions"] if m.get("id") != "s1"]
        _r2 = audit_index_doc(_st_doc, _bad2)
        check("⑱-3 负例：索引缺一行（sid 集合不等）⇒ 判红 + 点名缺的 sid",
              (not _r2["ok"]) and _r2["missing_in_index"] == ["s1"],
              str(_r2["missing_in_index"]))

        # ⑰（2026-11-15 加，DEF-20261115-02 主判据）：`sessions --days N` 的截断口径必须是
        #   **活动区间**，不是 createdAt。现场样本 `session-6ebdfe8f-…`：创建 2026-11-12 20:06、
        #   被恢复续用到 11-14 21:14（50 用户轮 / 842 助手轮）⇒ 旧口径 `--days 2` 里 0 次，
        #   下游 `复盘.py::write_dialog_index` 的"区间重叠"筛选拿到的已是残缺输入 ⇒ 漏段。
        #   正例：老创建 + 窗口内有活动 ⇒ **必须入选**；负例：老创建 + 老活动 ⇒ **必须排除**
        #   （防"全放行/直接把 days 忽略掉"式假绿 —— 那会让负例也入选）。
        _now_ms = int(time.time() * 1000)
        _D = 86400 * 1000
        (ARCHIVE / "状态.json").write_text(json.dumps(
            {"last_run": "2026-11-15T00:00:00", "sessions": {
                "s_old_active": {"id": "s_old_active", "title": "被恢复续用的老会话",
                                 "createdAt": _now_ms - 10 * _D, "tmin": _now_ms - 10 * _D,
                                 "tmax": _now_ms - 600 * 1000, "n_user": 50, "n_asst": 842,
                                 "n_ptc": 889, "ptc_tools": {}, "topcall_tools": {}},
                "s_new": {"id": "s_new", "title": "窗口内新建",
                          "createdAt": _now_ms - 1 * _D, "tmin": _now_ms - 1 * _D,
                          "tmax": _now_ms - 1 * _D, "n_user": 1, "n_asst": 2, "n_ptc": 3,
                          "ptc_tools": {}, "topcall_tools": {}},
                "s_old_idle": {"id": "s_old_idle", "title": "老且停更",
                               "createdAt": _now_ms - 10 * _D, "tmin": _now_ms - 10 * _D,
                               "tmax": _now_ms - 9 * _D, "n_user": 1, "n_asst": 1, "n_ptc": 0,
                               "ptc_tools": {}, "topcall_tools": {}}}},
            ensure_ascii=False), encoding="utf-8")
        build_index()

        class _S2:
            days, limit, preset, json = 2, 0, "", True
        buf, old = io.StringIO(), sys.stdout
        sys.stdout = buf
        try:
            rc_w = cmd_sessions(_S2())
        finally:
            sys.stdout = old
        try:
            _envd = json.loads(buf.getvalue().strip().splitlines()[-1]).get("data") or {}
        except Exception:                                             # noqa: BLE001
            _envd = {}
        _ids = {str(m.get("id")) for m in (_envd.get("sessions") or [])}
        check("⑰ sessions --days N 按活动区间截断：老创建 + 窗口内续用 ⇒ 必须入选",
              rc_w == 0 and "s_old_active" in _ids, "ids=%s" % sorted(_ids))
        check("⑰-2 负例：老创建 + 老活动 ⇒ 必须排除（防全放行式假绿）",
              "s_old_idle" not in _ids, "ids=%s" % sorted(_ids))
        check("⑰-3 读数：n_created/n_resumed 分摊正确（新建 1 ＋ 续用 1）",
              _envd.get("n_created") == 1 and _envd.get("n_resumed") == 1,
              "n_created=%s n_resumed=%s" % (_envd.get("n_created"), _envd.get("n_resumed")))
        ARCHIVE = keep_arc

        # ⑭ 增量：**同一会话继续产生新调用**时只入账新操作（按指纹判新，不看时间戳）
        if _iso_py().is_file() and DECODER.is_file():
            inc_root = tmp / "inc"
            d = inc_root / "sessions" / "--E-A-data--" / "s"
            d.mkdir(parents=True, exist_ok=True)
            seen_f = tmp / "inc_seen.json"
            seen_f.write_text(json.dumps({"subs": []}), encoding="utf-8")

            def _zipev(events):
                src = tmp / "inc_raw.jsonl"
                src.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events), encoding="utf-8")
                subprocess.run([str(_iso_py()), "-c", mk, str(src), str(d / "session.v4.jsonl.zstd")],
                               capture_output=True)

            def _ev(t, sub):
                return {"type": "tool/ptc-dispatch", "time": t,
                        "data": {"name": "pwsh", "subCallId": sub, "arguments": {"command": "echo " + sub},
                                 "content": [{"type": "text", "text": "ok"}]}}

            sess_ev = {"type": "session", "cwd": r"E:\A-data", "time": 1791800000000}

            def _run():
                p = subprocess.run([str(_iso_py()), str(DECODER), "--root", str(inc_root / "sessions"),
                                    "--workspace", r"E:\A-data", "--no-archive",
                                    "--state", str(tmp / "inc_ops.json"), "--seen", str(seen_f)],
                                   capture_output=True)
                got = [json.loads(l) for l in p.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
                return [x for x in got if not x.get("_session") and not x.get("_summary")]

            _zipev([sess_ev, _ev(1791800001000, "s:1")])
            first = _run()
            subs = set(json.loads(seen_f.read_text(encoding="utf-8"))["subs"])
            for o in first:                       # 模拟台账"已入账"登记指纹
                subs.add(hashlib.sha1(("%s|%s" % (o["sid"], o["sub"])).encode("utf-8")).hexdigest()[:16])
            seen_f.write_text(json.dumps({"subs": sorted(subs)}), encoding="utf-8")
            time.sleep(1.05)                      # 让 mtime 明确前进
            _zipev([sess_ev, _ev(1791800001000, "s:1"), _ev(1791800002000, "s:2"),
                    _ev(1791800000500, "s:9")])   # s:9 时间戳**早于** s:2（乱序）
            second = _run()
            check("⑭ 增量：续聊只入账新操作 + 乱序也抓到（不看时间戳）",
                  len(first) == 1 and sorted(o["sub"] for o in second) == ["s:2", "s:9"],
                  "first=%s second=%s" % ([o["sub"] for o in first], [o["sub"] for o in second]))
        else:
            check("⑭ 增量（跳过：隔离解释器缺失）", True, "skip")

        # ⑮ 读取上限非法 ⇒ **仪器拒跑**：CLI 必须给"可读的一句 + rc=2"，不许裸栈
        #    （DEF-20261017-02 N2；这是每 30 分钟跑一次的计划任务，报错必须可读且可判）
        keep_cap = os.environ.get(LOG.ENV_MAX_FILES)
        os.environ[LOG.ENV_MAX_FILES] = str(LOG.MAX_FILES_CEILING + 1)
        err_buf, old_err = io.StringIO(), sys.stderr
        try:
            sys.stderr = err_buf
            try:
                rc_cap = _guard_cap(cmd_list, _L())
            finally:
                sys.stderr = old_err
            check("⑮ 负例：读取上限越界 ⇒ 仪器拒跑 rc=2 + 人话（不许裸栈）",
                  rc_cap == 2 and "仪器拒跑" in err_buf.getvalue(),
                  "rc=%s msg=%s" % (rc_cap, err_buf.getvalue()[:80]))
        except Exception as e:                                   # noqa: BLE001
            check("⑮ 负例：读取上限越界 ⇒ 仪器拒跑 rc=2 + 人话（不许裸栈）", False, repr(e))
        finally:
            if keep_cap is None:
                os.environ.pop(LOG.ENV_MAX_FILES, None)
            else:
                os.environ[LOG.ENV_MAX_FILES] = keep_cap
    finally:
        LOG._reset_for_test()
        PS_HISTORY, STATE_PS = keep_ps
        STATE_DSH = keep_dsh
        for k, v in env_back.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
    # ⑯（2026-11-03 加）：短 id 找会话 —— `show <8 位>` 必须能命中 `session-<8 位>-…`。
    #    负例现场：`回看.py show 7a0b04b2` 报 rejected（旧实现只 startswith，前缀对不上）。
    _S = {"a": {"id": "session-7a0b04b2-f430-4ae0"}, "b": {"id": "42710495-dffd-47a3"},
          "c": {"id": "session-7a0b04b2-ffff-0000"}}
    _m, _n = _pick_session(_S, "7a0b04b2")
    check("⑯ 短 id 命中带 `session-` 前缀的归档（show 7a0b04b2 ≠ rejected）",
          _n == 2 and _m is not None, "候选=%d" % _n)
    _m2, _n2 = _pick_session(_S, "42710495")
    check("⑯-2 不带前缀的短 id 仍按前缀命中", _n2 == 1 and _m2["id"].startswith("42710495"))
    _m3, _n3 = _pick_session(_S, "7a0b04b2-f430")
    check("⑯-3 更长前缀唯一 ⇒ 唯一命中（歧义已消）", _n3 == 1 and _m3["id"].startswith("session-7a0b04b2-f430"),
          "候选=%d" % _n3)
    _m4, _n4 = _pick_session(_S, "zzzz")
    check("⑯-4 查不到 ⇒ None + 0（不许瞎挑一个）", _m4 is None and _n4 == 0)
    print("")
    print("自检：%d PASS / %d FAIL" % (n_pass, n_fail))
    return 0 if n_fail == 0 else 1


# ---------------------------------------------------------------- CLI
#: 子命令单一来源（`help --json` 与门禁 F13 判据都读它；与下面 `add_parser` 的十个解析器一一对应）
SUBCOMMANDS = (
    ("ingest", "采集（DSH 轨迹 / PS 历史；--source/--since/--full/--dry-run）"),
    ("list", "列出操作（--days/--source/--tool/--errors/--limit）"),
    ("stats", "汇总（--days）"),
    ("run", "包装任意命令并记账"),
    ("sessions", "会话清单（归档资产；--days/--limit/--preset；口径=活动区间）"),
    ("show", "看某段会话（归档；<sid> --head N）"),
    ("分析", "四维度复盘（自我优化）"),
    ("索引", "只重建索引"),
    ("audit-index", "索引/状态/归档文件一致性审计 + 窗口口径对照（--reindex 幂等重建）"),
    ("hook", "计划任务（install|status|uninstall|remove；--every）"),
)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                             # noqa: BLE001
            pass
    # `help --json` 必须在 argparse **之前**拦：argparse 会把 `help` 当未知子命令（rc=2），
    # 机器侧就枚举不到子命令了（门禁 F13；envelope 与 `md_tools help --json` 同构）。
    _argv = sys.argv[1:]
    if _argv and _argv[0] == "help" and "--json" in _argv[1:]:
        from _cli import emit_subcommands_json                        # noqa: PLC0415
        emit_subcommands_json("回看", SUBCOMMANDS)
        return 0
    ap = argparse.ArgumentParser(description="回看（DSH 会话归档 + 操作台账 + 四维度复盘）")
    sub = ap.add_subparsers(dest="sub")

    p = sub.add_parser("ingest", help="采集（DSH 轨迹 / PS 历史）")
    p.add_argument("--source", default="all", choices=["dsh", "ps", "all"])
    p.add_argument("--since", default="")
    p.add_argument("--full", action="store_true")
    p.add_argument("--max-ops", type=int, default=20000)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("list", help="列出操作")
    p.add_argument("--days", type=int, default=3)
    p.add_argument("--source", default="")
    p.add_argument("--tool", default="")
    p.add_argument("--errors", action="store_true")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("stats", help="汇总")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("run", help="包装任意命令并记账")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("sessions", help="会话清单（归档资产；--days=最近 N 天有活动）")
    p.add_argument("--days", type=int, default=0,
                   help="窗口：最近 N 天**有活动**（活动区间重叠，不是创建日；0=不限）")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--preset", default="", help="按模式过滤：dev / prod（只认 agent-preset/selected 记录）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("show", help="看某段会话（归档）")
    p.add_argument("sid")
    p.add_argument("--head", type=int, default=20)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("分析", help="四维度复盘（自我优化）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("索引", help="只重建索引")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("audit-index", help="索引/状态/归档文件一致性审计（--reindex 幂等重建）")
    p.add_argument("--reindex", action="store_true", help="先 build_index() 再审计（幂等）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("hook", help="计划任务（被动触发）")
    p.add_argument("action", choices=["install", "status", "uninstall", "remove"])
    p.add_argument("--every", type=int, default=30)
    p.add_argument("--json", action="store_true")

    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.sub:
        ap.print_help()
        return 2
    if a.sub == "run":
        a.cmd = [c for c in a.cmd if c != "--"]
        # REMAINDER 会把 run 之后的 --json 一并吞给被包装的命令 ⇒ 只认**紧跟 run 的那一个**
        if a.cmd and a.cmd[0] == "--json":
            a.cmd = a.cmd[1:]
            a.json = True
        return cmd_run(a)
    global _DRY_RUN
    _DRY_RUN = bool(getattr(a, "dry_run", False))
    log = LOG.setup("回看", console=False)
    if a.sub == "ingest":
        # 读取上限非法 ⇒ 仪器拒跑：明确报错 + rc=2（这是每 30 分钟跑一次的计划任务），
        # 但**不许静默**（它就是"仪器死了"）；见 _guard_cap 的说明
        try:
            LOG.resolve_max_files()
        except ValueError as e:
            print("bad_args: 读取上限非法 ⇒ 仪器拒跑：%s" % e, file=sys.stderr)
            log.error("读取上限非法 ⇒ 仪器拒跑", data={"env": LOG.ENV_MAX_FILES, "err": str(e)[:200]})
            log.done(2)
            return 2
        out = {}
        if a.source in ("dsh", "all"):
            out["dsh"] = ingest_dsh(log, since=a.since, full=a.full, max_ops=a.max_ops, dry_run=a.dry_run)
        if a.source in ("ps", "all"):
            out["ps"] = ingest_ps(log, dry_run=a.dry_run)
        ok = all(v.get("ok") for v in out.values())
        for k, v in out.items():
            if not v.get("ok"):                                       # 失败原因**必须进账本**
                log.error("采集失败[%s]：%s" % (k, v.get("reason") or "未知"),
                          data={kk: vv for kk, vv in v.items() if kk != "by_tool"})
        if not a.json:
            for k, v in out.items():
                print("  %-4s %s" % (k, json.dumps(v, ensure_ascii=False)[:220]))
            if not ok:
                print("  提示：DSH 侧缺隔离解释器/解码器时，台账只收 PS 历史与已接入脚本的运行。", file=sys.stderr)
        rc = 0 if ok else 1
        if a.json:
            _env("ops ingest", ok, out, code="rejected", msg="部分来源失败")
    elif a.sub == "list":
        rc = _guard_cap(cmd_list, a)
    elif a.sub == "stats":
        rc = _guard_cap(cmd_stats, a)
    elif a.sub == "hook":
        rc = cmd_hook(a)
    elif a.sub == "sessions":
        rc = cmd_sessions(a)
    elif a.sub == "audit-index":
        rc = cmd_audit_index(a)
    elif a.sub == "show":
        rc = cmd_show(a)
    elif a.sub == "分析":
        rc = cmd_分析(a)
    elif a.sub == "索引":
        info = build_index()
        if getattr(a, "json", False):
            _env("索引", True, info)
        else:
            print("索引已重建：%s（会话 %d 段 ｜ 底层调用累计 %d）"
                  % (ARCHIVE / "索引.md", info["count"], info["total_ptc"]))
        rc = 0
    else:
        rc = 2
    # ⚠️ 必须**显式**收尾：sys.exit(main()) 会在 main() 之前就解析好内建 sys.exit，
    # 而 setup() 是在 main 内部才装"sys.exit 补丁"的 ⇒ 靠补丁的路径全部落 run.abort
    # （2026-10-12 实测踩过：list/stats/hook 共 12 条全记"未收尾"，正是契约 §2.6 陷阱①）。
    log.done(rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
