#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""复盘日报 —— 把「今天一天的工作」按 **日 × 模式（开发 / 生产）** 拼成证据包，并管改进台账闭环。

## 为什么需要（2026-10-14 老板要求）

老板要："**每天凌晨开一个自动化任务，专门复盘今天一天的所有工作，区分生产模式和开发模式，
从中查找不足、实现自我优化自我迭代**"。已有的两块各只覆盖一半：

- `回看.py`：会话归档 + 操作台账 + 四维度复盘 —— 但**不分模式、不分天**（它看的是工具模式，不是"干了什么"）；
- `日志.py`：一次运行的 rc/耗时 —— 但**只覆盖已接入脚本**，看不见会话里的真实工作。

本模块把两者**按"日 × 模式"拼成一份证据包**，再交给夜间 DSH 复盘会话写判断篇 + 登记改进项；
下次复盘先查台账的闭环状态 ⇒ 计划→执行→检查→处置（PDCA）闭环，而闭环率本身就是判据。

## 三层落盘（都在 `报告\复盘\`，随 G 盘快照走；`报告/` 与 `_state/` 均不入 git）

| 层 | 谁写 | 路径 |
|:--|:--|:--|
| ① 证据包（事实） | **本脚本唯一写者** | `报告\复盘\<D>\证据.json` + `证据.md` |
| ② 判断篇 | **夜间复盘会话（开发模式）** | `报告\复盘\<D>\复盘.md` |
| ③ 改进台账 | **本脚本 `台账` 子命令唯一写者** | `报告\复盘\改进台账.jsonl` + `改进台账.md` |

🔴 **边界（本模块只做事，不做决定）**：它只**读**事实（日志/会话归档/git/工作区/报告/知识库建议）
并落**证据**与**台账**；不写生产台账、不改判据、不放宽任何约束 —— 那些是老板的签字权。

## 用法

```powershell
%PY% scripts\v2\复盘.py 日报 [--date YYYY-MM-DD]     # 缺省 = 昨天（凌晨跑 ⇒ 刚结束的那一天）
%PY% scripts\v2\复盘.py 会话收尾 [--date YYYY-MM-DD]  # 机械层「读→抽」：待办/错误面/技能面/收尾清单
%PY% scripts\v2\复盘.py 台账 add --mode dev --title "..." --action "..." --accept "..." [--evidence ...] [--ref ...] [--severity high|mid|low]
%PY% scripts\v2\复盘.py 台账 list [--open] [--limit N]
%PY% scripts\v2\复盘.py 台账 close --id IMP-20261014-01 --note "证据"
%PY% scripts\v2\复盘.py 台账 drop  --id IMP-... --why "理由"
%PY% scripts\v2\复盘.py 台账 review --id IMP-... --review-by 2026-11-20 --why "为什么定这个复核日"
%PY% scripts\v2\复盘.py 台账 block --id IMP-... --why "卡什么；触发条件=什么"
%PY% scripts\v2\复盘.py 台账 reopen --id IMP-... --why "达成的是哪个触发条件 + 证据"
%PY% scripts\v2\复盘.py 台账 reaffirm|kind|audit ...
%PY% scripts\v2\复盘.py 体检 [--days 3]              # 门禁「复盘域」入口：自检 + 判断篇新鲜度 + 台账结构
%PY% scripts\v2\复盘.py 待验收 add --title "..." --accept "..." --due YYYY-MM-DD [--ref ...] [--owner staff]
%PY% scripts\v2\复盘.py 待验收 list [--due today|YYYY-MM-DD] [--status open|done|all]
%PY% scripts\v2\复盘.py 待验收 done --id WAIT-YYYYMMDD-NN --evidence "证据路径/命令/读数"
%PY% scripts\v2\复盘.py 待验收 defer --id WAIT-... --due YYYY-MM-DD --why "为什么顺延"
%PY% scripts\v2\复盘.py --self-test                  # 夹具负例自证（不碰真库）
```

🔴 **待验收清单（2026-11-14 老板令）**：单次回访的**默认载体** —— 不再"当场建一条一次性提醒"
（那会任务套任务）。默认把事项登记进 `_state\复盘\待验收.jsonl`，由既有固定轮
（02:40 夜间运维 / 03:00 系统复盘 / 10:00 早晨批次检查）开轮 `list --due today` 逐条核销；
只有三类例外才允许新建一次性 schedule（外部硬时点 / 精确到分钟窗口 / 老板点名）。
判红规则在**任务书**里（有 due≤today 未核 ⇒ 本轮红），本子命令只做载体、不判红。

退出码：0 成功 / 1 业务失败（判据不过、id 不存在、日期没活动）/ 2 bad_args / 3 内部错误。
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from datetime import time as _dtime
from pathlib import Path

# 脚本所在目录 = scripts\v2（**不能**用 --root 推：夹具模式下 root 是临时目录，而 日志 内核只在真仓里）
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import 日志 as LOG                                                      # noqa: E402
# ⚠️ 这一行**不是**冗余：日志质检 L3a 的静态接入判据按字面量 `from 日志 import setup` 认接入
#    （只 `import 日志 as LOG` 会被判"未接入" —— 2026-10-14 实测：加进 ADOPTED 登记表后 L3a 判红）。
from 日志 import setup as _日志setup                                     # noqa: E402
# 🔴 TMP 钉扎（2026-10-22 老板批准的机制修复；**只改临时根，不动判据/业务逻辑**）：
#    本机受限会话下 %TEMP% 不可写时，CPython `tempfile` 的候选表最后一项是 **cwd**
#    （stdlib 原话 "As a last resort, the current directory."）⇒ 本链 spawn 的子脚本
#    会把临时目录建进**仓根**（判据 = 门禁「仓根洁净度」R1）。`also_env=True` 连
#    TMP/TEMP/TMPDIR 一起钉，**子进程继承**（只改 `tempfile.tempdir` 管不到子进程）。
from 路径 import harden_tempfile as _harden_tmp                          # noqa: E402
from 路径 import is_junction as _is_junction                             # noqa: E402
# 显示宽度：唯一实现 = `scripts/v2/宽度.py`（DEF-20261110-67）
from 宽度 import disp_width as _disp_width                              # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                   # noqa: E402

CST = LOG.CST
DEFAULT_ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")
DEFAULT_VAULT = Path(os.environ.get("ADATA_KB_VAULT") or r"E:\投资知识库")
REPORT_SUB = Path("报告") / "复盘"
LEDGER = "改进台账.jsonl"
LEDGER_MD = "改进台账.md"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LINE_CAP = 30                     # 人读清单每节最多列多少条
OVERDUE_DAYS = 3                  # 改进项超过几天未闭环算逾期（只在报告里标，不判红）
#: 复盘产物的**出片时点** = D+1 的 03:00 任务 + 90 分钟宽限（缺陷单 `DEF-20261101-03`）。
#: 起因（2026-11-01 02:10 实测）：02:10 质检轮跑全量门禁时要求「昨天」的复盘产物，
#: 而它由**今天 03:00** 的复盘轮才产出 ⇒ 每天 02:10 必红、全量档永远拿不到「全绿」。
#: 宽限取 90 分钟而不是「hour<3」：03:00 那轮自身要跑 20~90 分钟，而 02:10 轮的
#: 全量门禁实测跑 40 分钟（02:18:37→02:59）会**跨过 03:00** ⇒ 硬锚 03:00 仍会假红。
#: 🔴 这是**放宽**（原：缺就红 → 新：未到出片时点不红）⇒ 按夜间授权留痕
#: （`[night-auth]` commit 写「原判据→新判据→为什么→回滚」），判据双向可证伪：自检 ⑯c~⑯g。
REVIEW_DUE_AT = (3, 0)            # 出片任务的起跑时刻（本地时区 CST）
REVIEW_DUE_GRACE_MIN = 90         # 起跑后的宽限分钟
JUDGE_MIN_SECTIONS = 5            # 判断篇节数下限（九节模板；≤4 节 = 薄判断篇，`IMP-20261031-05`）
SYS_PREFIXES = ("scripts/", "crates/", "apps/", ".agents/", "docs/", ".dsh/")
SYS_FILES = ("AGENTS.md", "README.md", "Cargo.toml", "Cargo.lock")


# ---------------------------------------------------------------- 小工具
def _now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now(CST).date()


def _env(command: str, ok: bool, data: dict, code: str = "", msg: str = "") -> None:
    # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
    # 成功态**逐字节一致**；失败态 `error{code,message}` 形态不变，按契约 §1.A 额外补扁平 `code`/`msg`。
    # 失败时仍**不带 data**（与旧形态一致；要带 data 得单独评估消费方）。
    from _cli import emit_envelope                                  # noqa: PLC0415
    if ok:
        emit_envelope(command, True, data=data)
    else:
        emit_envelope(command, False, code=code or "error", msg=msg)


def _fails_msg(fails: list, limit: int = 8, cap: int = 3000) -> str:
    """JSON envelope 的失败摘要：**前 limit 条 + 总条数 + 余量提示**（2026-11-14 加，变严方向）。

    为什么不是 `fails[:3]`（当天实测的假象）：envelope 里失败信息**只有 `error.message` 一个出口**
    （`_env` 在 ok=False 时不带 `data`），所以 `"；".join(fails[:3])` 会把第 4 条以后的**红静默丢掉**。
    实测：`复盘.py 体检 --days 30` 人读模式列 **7 条 ✗**，`--json` 的 message 只有 **3 条** ——
    门禁「复盘域」读的就是 message，于是「有 7 条红」在门禁侧显示成「3 条」。
    改法**只加不减**：条目一条不少（截断的只是每条文本长度），尾部显示「另有 N 条」+ 总条数。
    """
    if not fails:
        return ""
    head = [str(x) for x in fails[:max(1, int(limit))]]
    rest = len(fails) - len(head)
    body = "；".join(head)
    if len(body) > cap:
        body = body[:cap] + "…"
    if rest > 0:
        body += ("；**另有 %d 条未展开**（本轮共 %d 条红；看全部 ⇒ `复盘.py 体检` 不带 `--json`）"
                 % (rest, len(fails)))
    elif len(fails) > 1:
        body = "（本轮共 %d 条红）" % len(fails) + body
    return body


def _disp_w(s: str) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`）—— 对齐不能用 len()。"""
    return _disp_width(str(s))


def _pad(s: str, w: int, right: bool = False) -> str:
    s = str(s)
    gap = max(0, w - _disp_w(s))
    return (" " * gap + s) if right else (s + " " * gap)


def _table(headers: list, rows: list) -> str:
    """headers = [(标题, 右对齐?)]；rows = [[单元格, ...]]。返回多行文本。"""
    rows = [[str(c) for c in r] for r in rows]
    widths = []
    for i, (h, _r) in enumerate(headers):
        widths.append(max([_disp_w(h)] + [_disp_w(r[i]) for r in rows] if rows else [_disp_w(h)]))
    out = ["| " + " | ".join(_pad(h, widths[i], r) for i, (h, r) in enumerate(headers)) + " |"]
    out.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in rows:
        out.append("| " + " | ".join(_pad(r[i], widths[i], headers[i][1]) for i in range(len(headers))) + " |")
    return "\n".join(out)


def _rel(root: Path, p) -> str:
    try:
        return str(Path(p).relative_to(root)).replace("\\", "/")
    except Exception:                                                   # noqa: BLE001
        return str(p)


def _mtime_day(p: Path):
    try:
        return datetime.fromtimestamp(p.stat().st_mtime, CST).date().isoformat()
    except Exception:                                                   # noqa: BLE001
        return None


def _read_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                                                   # noqa: BLE001
        return None


def _sid_key(s) -> str:
    """会话 id 归一：归档里主会话带 `session-` 前缀、子会话不带 ⇒ 两边都能对上。"""
    s = str(s or "")
    return s[len("session-"):] if s.startswith("session-") else s


def _short(s, n: int = 8) -> str:
    return (str(s or "")[:n])


def _day_bounds(d: str):
    lo = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=CST)
    return lo, lo + timedelta(days=1)


def _in_day(ts: str, d: str) -> bool:
    """ISO 时间戳（可带偏移）是否落在本地日 d 内。"""
    if not ts:
        return False
    return str(ts)[:10] == d


# ---------------------------------------------------------------- ① 运行账本 + 操作台账
def scan_logs(root: Path, d: str, around: int = 1) -> dict:
    """扫 `logs\\<D±around>\\*.jsonl`。

    - `runs`：**只取 D 当天写入**目录（文件在 run.start 时创建 ⇒ 归属明确）；
    - `ops`：按 `data.op_ts` 判归属，所以要扫**前后各一天**（回看 ingest 每 30 分钟，
      D 晚发生的操作可能落在 D+1 的目录里；乱序落盘也见过）。
    """
    days = []
    base = datetime.strptime(d, "%Y-%m-%d")
    for k in range(-around, around + 1):
        days.append((base + timedelta(days=k)).strftime("%Y-%m-%d"))
    day_dir = root / "logs" / d
    runs: dict = {}
    ops: list = []
    errors: list = []
    n_files = 0
    for dd in days:
        lg = root / "logs" / dd
        if not lg.is_dir():
            continue
        for f in sorted(lg.glob("*.jsonl")):
            n_files += 1
            try:
                fh = f.open("r", encoding="utf-8", errors="replace")
            except Exception:                                           # noqa: BLE001
                continue
            with fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:                                   # noqa: BLE001
                        continue
                    ev = rec.get("event") or ""
                    rid = rec.get("run_id") or ""
                    is_day = dd == d
                    if ev == "run.start" and is_day:
                        r = runs.setdefault(rid, {})
                        r.update(run_id=rid, command=rec.get("logger") or "?", start=rec.get("ts") or "",
                                 file=_rel(root, f), finished=False, rc=None, ms=None, aborted=False)
                    elif ev == "run.finish" and is_day:
                        r = runs.setdefault(rid, {})
                        r.update(run_id=rid, command=rec.get("logger") or "?", finished=True, rc=rec.get("rc"),
                                 ms=rec.get("dur_ms"), file=_rel(root, f))
                    elif ev == "run.abort" and is_day:
                        r = runs.setdefault(rid, {})
                        r.update(run_id=rid, aborted=True, file=_rel(root, f),
                                 command=r.get("command") or "?")
                    elif ev.startswith("op."):
                        data = rec.get("data") or {}
                        if not _in_day(data.get("op_ts"), d):
                            continue
                        args = data.get("args") if isinstance(data.get("args"), dict) else {}
                        ops.append({
                            "ts": data.get("op_ts") or rec.get("ts"),
                            "source": data.get("source"), "tool": data.get("tool"),
                            "ok": bool(data.get("ok")), "session": data.get("session"),
                            "dur_ms": data.get("dur_ms"),
                            "path": args.get("file_path") or args.get("path") or "",
                            "summary": (rec.get("msg") or "")[:200],
                            "result": (data.get("result") or "")[:200],
                        })
                    elif str(rec.get("level") or "").upper() in ("ERROR", "CRITICAL") and is_day:
                        errors.append({"run_id": rid, "logger": rec.get("logger"),
                                       "ts": rec.get("ts"), "msg": (rec.get("msg") or "")[:200]})
    failed = [r for r in runs.values() if r.get("finished") and (r.get("rc") or 0) != 0]
    unfinished = [r for r in runs.values() if not r.get("finished")]
    unfinished.sort(key=lambda r: r.get("start") or "")
    failed.sort(key=lambda r: r.get("start") or "")
    # ⚠️ 汇总必须基于**全量**列表：明细被 LINE_CAP 截断，若拿截断后的算汇总，
    #    会给出"只有 28 条失败"的错觉（实测 498 条、前 30 条只覆盖 28 条）。
    return {"n_files": n_files, "runs": list(runs.values()), "n_runs": len(runs),
            "failed": failed, "unfinished": unfinished, "errors": errors,
            "ops": ops, "n_ops": len(ops),
            "n_failed": len(failed), "n_unfinished": len(unfinished), "n_errors": len(errors),
            "failed_by": [[str(k[0]), k[1], v]
                          for k, v in Counter((r.get("command"), r.get("rc")) for r in failed).most_common(15)],
            "unfinished_by": [[str(k), v] for k, v in Counter(r.get("command") for r in unfinished).most_common(10)],
            "day_dir_exists": day_dir.is_dir()}


# ---------------------------------------------------------------- ② 会话（按模式）
MODE_CN = {"dev": "开发", "prod": "生产", "cordis": "创造", "ptc": "PTC",
           "standard": "标准", "minimal": "极简"}


def mode_label(m: dict) -> str:
    """会话模式标签：中文名 +（`*` = 值来自**会话创建快照**，未经 `agent-preset/selected` 确认）。

    ⚠️ 铁律（`回看.py` §2.1）：`ptc` 是 DSH 的 **PTC 模式**，**不许**当"未选/占位"；无记录写 `?`。
    """
    p = m.get("preset") or ""
    if not p:
        return "?"
    return MODE_CN.get(p, p) + ("" if m.get("preset_source") == "selected" else "*")


def scan_sessions(root: Path, d: str, op_sids: set) -> dict:
    arc = _read_json(root / "dsh_sessions" / "状态.json") or {}
    ss = list((arc.get("sessions") or {}).values())
    lo, hi = _day_bounds(d)
    lo_ms, hi_ms = lo.timestamp() * 1000, hi.timestamp() * 1000
    by_key = {}
    for m in ss:
        by_key[_sid_key(m.get("id"))] = m
        by_key[str(m.get("id"))] = m
    active, unknown_ops = [], set()
    for m in ss:
        tmin, tmax = m.get("tmin") or 0, m.get("tmax") or 0
        sid_key = _sid_key(m.get("id"))
        hit = (tmin and tmax and tmin < hi_ms and tmax >= lo_ms) or (sid_key in op_sids)
        if hit:
            active.append(m)
    for s in op_sids:
        if s and _sid_key(s) not in by_key and s not in by_key:
            unknown_ops.add(_sid_key(s))
    buckets: dict = {}
    for m in active:
        lab = mode_label(m)
        b = buckets.setdefault(lab, {"label": lab, "sessions": [], "n_user": 0, "n_ptc": 0,
                                     "n_call": 0, "tools": Counter(), "subagent": 0})
        b["sessions"].append({
            "id": _sid_key(m.get("id")), "title": (m.get("title") or "(无标题)")[:80],
            "origin": m.get("origin") or "main", "parent": _sid_key(m.get("parentSession")) or None,
            "tmin": m.get("tmin"), "tmax": m.get("tmax"),
            "n_user": m.get("n_user") or 0, "n_asst": m.get("n_asst") or 0,
            "n_ptc": m.get("n_ptc") or 0, "preset": m.get("preset") or "",
            "preset_source": m.get("preset_source") or "",
        })
        b["n_user"] += m.get("n_user") or 0
        b["n_ptc"] += m.get("n_ptc") or 0
        b["n_call"] += m.get("n_call") or 0
        if (m.get("origin") or "main") != "main":
            b["subagent"] += 1
        for k, v in (m.get("topcall_tools") or {}).items():
            b["tools"][k] += v
    mode_of_sid = {}
    for m in ss:
        mode_of_sid[_sid_key(m.get("id"))] = mode_label(m)
    return {"n_archive": len(ss), "buckets": buckets, "active": active,
            "mode_of_sid": mode_of_sid, "unknown_ops_sids": sorted(unknown_ops)}


def scan_traces(root: Path, d: str) -> dict:
    """从 `dsh_sessions\\轨迹\\*.jsonl` 统计**当天**的顶层工具调用（全量），并派生三类信号。

    为什么不能只看操作台账（2026-10-14 实测）：台账的 `op.*` 来自 DSH 的 `tool/ptc-dispatch`
    （**批量调用风格**的会话才产出），普通会话的工具调用只落在**轨迹归档**里（`kind=call`）。
    实测当天台账 192 条操作**全部来自生产会话**，四个开发会话在台账里是 **0 条** ⇒ 只看台账，
    开发模式这一半会凭空消失。两个来源都要看：轨迹给"谁干了多少"（全量、无结果文本），
    台账给"结果是什么"（局部、带 rc/输出尾）。

    返回值：
      `sessions` {sid: {n, tools, paths}} · `n_calls`
      `retry`   [(tool, sig, n)] —— 同一调用**完整参数一致**当天重复 ≥3 次（轮询/编排类工具已排除：
                `job_output`/`todo_write`/… 重复是正常行为）。含义：`read` 类 = 反复读同一文件
                （缓存/常驻上下文问题）；`pwsh`/`run_code` 类 = **返工/卡住，或该固化成脚本·技能·插件**
                （2026-10-14 实测：早先按"参数前缀"归组会把样板相同的几百条命令并成一组 = 假信号，
                 故改为按工具类型取签名 + 全参数指纹判同一）
      `skills`  {skill_name: n} —— `skill` 工具的调用次数（**技能触发面**）
      `todos`   {sid: [{content, status}]} —— 每段会话**最后一次** todo_write 的内容（遗留项从这里看）
    """
    lo, hi = _day_bounds(d)
    lo_ms, hi_ms = lo.timestamp() * 1000, hi.timestamp() * 1000
    out: dict = {"sessions": {}, "retry": [], "skills": Counter(), "todos": {}, "n_calls": 0}
    tr = root / "dsh_sessions" / "轨迹"
    if not tr.is_dir():
        return out
    retry: Counter = Counter()
    retry_sample: dict = {}
    for f in tr.glob("*.jsonl"):
        try:
            if datetime.fromtimestamp(f.stat().st_mtime, CST).date().isoformat() < d:
                continue                     # 会话文件早于该日就不再触碰 ⇒ 不可能有当天的调用
        except Exception:                                               # noqa: BLE001
            pass
        n, tools, paths = 0, Counter(), set()
        last_todo = None
        try:
            fh = f.open("r", encoding="utf-8", errors="replace")
        except Exception:                                               # noqa: BLE001
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:                                       # noqa: BLE001
                    continue
                t = rec.get("time") or 0
                if not (lo_ms <= t < hi_ms):
                    continue
                nm = rec.get("name") or "?"
                n += 1
                tools[nm] += 1
                raw = rec.get("args") or ""
                if nm == "skill":
                    try:
                        out["skills"][str((json.loads(raw) or {}).get("name") or "?")] += 1
                    except Exception:                                   # noqa: BLE001
                        out["skills"]["?"] += 1
                elif nm == "todo_write":
                    try:
                        last_todo = (json.loads(raw) or {}).get("todos") or []
                    except Exception:                                   # noqa: BLE001
                        last_todo = None
                elif nm not in POLL_TOOLS:
                    key = (nm, _fingerprint(raw))
                    retry[key] += 1
                    retry_sample.setdefault(key, _sig(nm, raw))
                if nm in ("write", "edit", "notebook_edit"):
                    try:
                        args = json.loads(raw or "{}")
                    except Exception:                                   # noqa: BLE001
                        args = {}
                    p = str(args.get("file_path") or "")
                    if p:
                        paths.add(p)
        if n:
            out["sessions"][_sid_key(f.stem)] = {"n": n, "tools": dict(tools.most_common()),
                                                 "paths": sorted(paths)}
            out["n_calls"] += n
        if last_todo:
            out["todos"][_sid_key(f.stem)] = [
                {"content": str(x.get("content") or "")[:160], "status": str(x.get("status") or "")}
                for x in last_todo if isinstance(x, dict)]
    out["retry"] = [[k[0], retry_sample.get(k, ""), v] for k, v in retry.most_common(40) if v >= 3]
    out["skills"] = dict(out["skills"].most_common())
    return out


#: 轮询/编排类工具：重复调用是**正常行为**（等作业、看目标），不算"返工"
POLL_TOOLS = {"job_output", "job_list", "get_goal", "list_agents", "wait_agent", "todo_write",
              "present", "read_image", "schedule_list", "send_message"}
_BOILER_RE = re.compile(r"^(?:cd\s+[^;]{1,90};\s*)?(?:\$env:[A-Za-z_0-9]+=[^;]*;\s*)*")
_PYCALL_RE = re.compile(r'&?\s*"?[^"\s]*python(?:\.exe)?"?\s+')


def _sig(tool: str, args_raw: str) -> str:
    """给一次工具调用一个人读签名（**用于"同一条命令反复敲"的归组**，不是完整参数）。

    ⚠️ 不能直接取 args 的前 120 字：本仓的 pwsh 命令**开头样板一样**
    （`cd E:\\A-data; $env:PYTHONIOENCODING="utf-8"; & ...python.exe ...`）⇒ 截断前缀会把
    "几百条不同命令"并成一组（2026-10-14 实测：假信号 `pwsh×71`）。所以按**工具类型**取特征：
    写文件→路径；检索→模式+范围；命令→**去掉样板后的命令文本**。
    """
    try:
        args = json.loads(args_raw or "{}")
    except Exception:                                                   # noqa: BLE001
        args = {}
    if not isinstance(args, dict):
        args = {}
    if tool in ("read", "write", "edit", "notebook_edit"):
        return str(args.get("file_path") or " ".join(str(args_raw).split()))[:140]
    if tool in ("grep", "glob", "find"):
        return ("%s @ %s" % (args.get("pattern") or "", args.get("path") or args.get("glob") or ""))[:140]
    if tool in ("pwsh", "run_code", "bash", "shell", "ops_bash"):
        txt = " ".join(str(args.get("command") or args.get("code") or args_raw).split())
        txt = _BOILER_RE.sub("", txt)
        txt = _PYCALL_RE.sub("python ", txt)
        return txt[:140]
    return " ".join(str(args_raw).split())[:140]


# ---------------------------------------------------------------- ③b 错误 / 遗留 / 技能 / 模块 / harness
#: 用户"纠正/不满"的信号**族**：族名 → 正则（**启发式**：命中只代表"值得人工看一眼"，不代表真是错）。
#:
#: 🔴 2026-11-09 扩召回（立单证据 = 2026-11-08 老板一天内 **8 处**纠正/追问，旧词表**一条都没抓到**）：
#: 旧表收的是"**发火的词**"（不对 / 搞错 / 重新做 / 别用），而老板真实的纠正形态是
#: **要解释 / 改口径 / 收口**，一个"错"字都不带：
#:
#: | 老板原话（`session-cb4b927d` 逐字） | 旧词表 | 新族 |
#: |:--|:--|:--|
#: | 你归因的的引擎层原因是什么，我没太看懂 | ✗ | 没听懂 |
#: | （减太多 → 释放保证金 → 后续仓位更大）这是为什么，什么机制造成的 | ✗ | 追问机制 |
#: | 规则全关 这个里面的规则是什么 | ✗ | 问内部概念 |
#: | 我要对比的是原版材料和对恐慌腿修改后他们在2026年的对比… | ✗ | 口径纠正 |
#: | 不是，我就让你回答一下，这个版本比之原版，它有没有提升？ | ✗ | 口径纠正 |
#: | 之前让你做的那个中文数研究，你得再详细一些，把分布给我列出来 | ✗ | 要更细 |
#: | 不跌幅 1.5%也要加仓的 | ✗ | 补条件 |
#: | 消融实验暂时不用做，先把我要的版本做出了看看效果，别做其他的 | ✗ | 收口 |
#: | 讲道理1.135%是先亏后赢的亏损峰值中位数吧，为什么超过3%的止损会爆增 | ✗ | 读数不自洽 |
#:
#: 同一类事 **11-07 也发生了 5 处**（「什么意思/什么叫」×3 + 口径追问 ×2，见
#: `工作区\系统复盘\20261108\验收报告.md` §2）⇒ **连续两天、13 处、旧表召回 0**：这不是"词不够多"，
#: 是**形态认错了**（老板很少骂人，他是在说"我没看懂 / 不是这个意思 / 只做这个"）。
#:
#: 逐条正例/反例 = `--self-test` ⑳（13 条正例逐句断言 + 正常说话反例 + 队友回传不算）；
#: 全量语料误报面（真人 4654 块命中 3.6%、机器块 0）→ `工作区\判据整改_20261109\报告.md`。
_CORRECTION_SPEC: "tuple[tuple[str, str], ...]" = (
    # ① 否定/不满：旧表原文**一字不减**（只加了"不是我要的"，去掉了会被"重新"误伤的旧宽泛写法）
    ("否定/不满", r"不对|不是这个|不是这样|不是我要的|错了|搞错|弄错|理解错|误解|你搞反|反了|"
                 r"谁让你|不应该|重新(?:做|来|写|跑|想|查)"),
    # ② 没听懂 / 讲不通：老板说"我看不懂"就是交付失败（2026-11-07 的 3 处也全在这族）
    ("没听懂", r"没(?:太|大|怎么)?(?:听懂|明白|看懂|理解)|看不明白|听不明白|没(?:讲|说)(?:清|明白)|"
              r"什么意思|啥意思|什么叫|意味着什么"),
    # ③ 要更细/要分布：交付颗粒度不够（老板要的是"分布"，不是"均值"）
    ("要更细", r"再详细|更详细|详细一(?:些|点)|再展开|展开(?:说|讲|列)|把分布|分布(?:给|列|拉|画)"),
    # ④ 口径纠正：领句"不是，"（否定上一句）/ "我要…的是"（重述需求）/ "之前让你做的"（指认漏做）
    ("口径纠正", r"^[（(【\[]*不是[，,、]|我(?:要|想|问|说|指)[^，。！？\n]{0,10}的是|"
                r"之前(?:让|叫|跟)你做|我说过|我让你|我的意思是"),
    # ⑤ 补条件/放宽口径：把一个带量的条件改成"不…也要…"（2026-11-08 U87 的形态）
    ("补条件", r"不[^，。；！？\n]{0,14}(?:%|百分点|涨|跌|亏|盈)[^，。；！？\n]{0,10}"
              r"(?:也要|都要|也得|也是)"),
    # ⑥ 收口/只做这个：老板叫停旁支（"别做其他的"）
    #    🔴 `别用|别改|别动|别碰` 是旧词表的原件，**一个都不许丢**（丢了 = 放宽判据）；
    #       `再想想` 同理（旧表有，新表放在这一族的尾巴上）。
    ("收口", r"(?:暂时|先|都)?不用(?:做|跑|管|改|看)|别(?:用|改|动|碰|做|跑|管|搞)|先把我要的|"
            r"不要(?:做|跑|管|用|改|动)|再想想"),
    # ⑦ 问内部概念：内部术语/开关名没解释就用了（"规则全关 这个里面的规则是什么"）
    ("问内部概念", r"(?:里面|当中|其中|这里|这个|这些|那些|规则|开关)[^。！？\n]{0,8}"
                r"(?:是什么|什么意思|指什么|指的是什么)"),
    # ⑧ 追问机制：要"为什么/什么机制"= 交付只给了结论没给机制
    ("追问机制", r"什么机制|机制是什么|机制造成的|这是为什么|怎么造成的|什么原因|"
              r"为什么(?:会|要|这么|就)"),
    # ⑨ 读数不自洽：老板拿两个读数互相戳（"讲道理 1.135%…为什么超过 3% 的止损会爆增"）
    ("读数不自洽", r"讲道理|不自洽|对不上|说不通|为什么[^，。！？\n]{0,24}(?:爆增|暴涨|激增|反而)|"
                 r"(?:爆增|暴涨|激增)"),
)
CORRECTION_RULES: "tuple[tuple[str, re.Pattern], ...]" = tuple(
    (k, re.compile(p)) for k, p in _CORRECTION_SPEC)
#: 兼容视图：按 `CORRECTION_RE` grep 的旧代码/文档仍能命中（判据内部**按族判定**，不看这条）。
CORRECTION_RE = re.compile("|".join("(?:%s)" % p for _k, p in _CORRECTION_SPEC))
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S | re.I)
#: 会话归档里"看着像用户轮、其实是**机器注入**"的块首标记（**不是老板的话**）。
#: 2026-11-09 实测：新词表会命中 456 个机器块中的 16 个（全是 Lead 派的活与后台结束通知）
#: ⇒ 不滤掉会把"用户的纠正信号"写成队友的话（与"排除子代理会话"同一个道理）。
_MACHINE_RE = re.compile(r"^(?:Team message from |Background subagent |Background job |"
                         r"\[model changed[:：]|Current runtime context|"
                         r"The following skills are available)", re.I)


def _corr_match(body: str) -> "tuple[str, re.Match] | None":
    """→ (族名, 命中对象)；无命中 → None。**单点判定**：`scan_dialogue` 与 `--self-test` 共用。"""
    for kind, pat in CORRECTION_RULES:
        m = pat.search(body)
        if m:
            return kind, m
    return None

#: 质检/门禁类命令名（用于"当天哪些判据红了"视图 —— 只筛名字，不跑任何东西）
GATE_CMDS = ("门禁", "run_all", "健康检查", "财务质检", "内容指纹", "元数据一致性", "未定义名检查",
             "lake视图路径", "落地回归", "原始层质检", "加密质检", "公告质检", "研报质检", "期货质检",
             "ETF质检", "东财质检", "知识库质检", "知识库检索验收", "因子对拍", "因子统计", "因子诊断",
             "量级合理性", "日志质检", "技能体检", "预设体检", "日更自动化体检", "复盘", "门禁可信度",
             "池库体检", "契约兼容性", "引擎对拍", "制品新鲜度", "内存守卫", "复盘体检")


def _fingerprint(*parts) -> str:
    import hashlib
    return hashlib.sha1("|".join(str(x) for x in parts).encode("utf-8")).hexdigest()[:12]


def _seen_path(root: Path) -> Path:
    return root / REPORT_SUB / ".seen.json"


def _seen_load(root: Path) -> dict:
    return _read_json(_seen_path(root)) or {"schema": 1, "seen": {}}


def _seen_save(root: Path, doc: dict) -> None:
    p = _seen_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def scan_dialogue(root: Path, d: str, active_ids: set, seen: dict, cap: int = 20) -> list:
    """从 `dsh_sessions\\对话\\<sid>.md` 抽**用户纠正信号**（"我犯的错 / 误读需求"的证据面）。

    口径（**启发式，必须人工确认**）：
      · 只看当天**活跃会话**；只看 `### 用户` 块，且剔除 `<system-reminder>` 注入块
        （那是系统提示，不是老板的话 —— 不剔会把系统提示里的"不要…"全算成纠正）；
      · **排除子代理会话**（那里的"用户"其实是 Lead 派的活/任务书，不是老板在纠正 —— 2026-10-14 实测：
        不过滤时 6 条命中**全**是子代理任务书里的"不要碰这个文件"）；
      · **只认短句**（≤600 字：老板的纠正通常是短句，而任务书很长）；
      · 跳过**机器注入块**（`Team message from …` / `Background subagent …` 等，见 `_MACHINE_RE`）；
      · 命中 `CORRECTION_RULES` 任一族即取该行（≤160 字），并带上**族名** `kind`（03:00 按族读）；
      · **指纹去重**（`报告\\复盘\\.seen.json`）：同一句只算"新"一次，但**条目仍列出**并标
        `first_seen` —— 证据包保持可重建，只有"新不新"依赖时间。
    """
    out = []
    dr = root / "dsh_sessions" / "对话"
    if not dr.is_dir():
        return out
    for sid in sorted(active_ids):
        f = dr / ("%s.md" % sid)
        if not f.is_file():
            f = dr / ("session-%s.md" % sid)
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:                                               # noqa: BLE001
            continue
        text = _REMINDER_RE.sub(" ", text)
        blocks, cur = [], None
        for ln in text.splitlines():
            s = ln.strip()
            if s.startswith("### "):
                if cur is not None:
                    blocks.append(cur)
                cur = [] if s == "### 用户" else None
                continue
            if cur is not None:
                cur.append(ln)
        if cur is not None:
            blocks.append(cur)
        for blk in blocks:
            body = " ".join(" ".join(blk).split())
            if not body or len(body) > 600:          # 长文 = 任务书，不是纠正
                continue
            if _MACHINE_RE.match(body):              # 队友回传/后台通知：不是老板的话
                continue
            hitm = _corr_match(body)
            if not hitm:
                continue
            kind, m = hitm
            i = max(0, m.start() - 60)
            excerpt = body[i:i + 160]
            fp = _fingerprint("corr", sid, excerpt[:80])
            first = (seen.get("seen") or {}).get(fp)
            out.append({"session": sid[:8], "kind": kind, "hit": m.group(0), "excerpt": excerpt,
                        "fingerprint": fp, "first_seen": first or d, "new": first is None})
            if len(out) >= cap:
                return out
    return out


def scan_modules(root: Path, d: str, runs: list, external: bool = True, timeout: int = 120) -> dict:
    """模块级健康：`md_tools status`（全链路新鲜度）+ 当天质检/门禁类命令的 rc 视图。

    ⚠️ `status` 要连库（实测 ~6s）⇒ 可 `--no-external` 跳过，但跳过时**显式记缺口**（不静默空着）。
    """
    out: dict = {"status": None, "gate": {"n_runs": 0, "red": [], "by_cmd": {}}, "gaps": []}
    if external:
        exe = root / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
        if not exe.is_file():
            out["status"] = {"error": "md_tools.exe 不在盘（未构建？）"}
        else:
            try:
                p = subprocess.run([str(exe), "status", "--json"], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout)
                tail = [x for x in (p.stdout or "").strip().splitlines() if x.strip()]
                doc = json.loads(tail[-1]) if tail else {}
                data = doc.get("data") or {}
                out["status"] = {
                    "rc": p.returncode, "basis": data.get("basis"),
                    "sections": [{"name": s.get("name"), "status": s.get("status"),
                                  "latest": s.get("latest"),
                                  "note": str(s.get("note") or "")[:110]}
                                 for s in (data.get("sections") or [])],
                }
            except Exception as e:                                      # noqa: BLE001
                out["status"] = {"error": str(e)[:200]}
    else:
        out["gaps"].append("模块健康（md_tools status）本次未跑：--no-external")
    by: dict = {}
    for r in runs:
        cmd = str(r.get("command") or "")
        if cmd not in GATE_CMDS:
            continue
        b = by.setdefault(cmd, {"n": 0, "red": 0, "rcs": Counter(), "last": ""})
        b["n"] += 1
        if r.get("finished") and (r.get("rc") or 0) != 0:
            b["red"] += 1
            b["last"] = r.get("start") or ""
        if r.get("finished"):
            b["rcs"][str(r.get("rc"))] += 1
    out["gate"] = {"n_runs": sum(b["n"] for b in by.values()),
                   "by_cmd": {k: {"n": v["n"], "red": v["red"], "rcs": dict(v["rcs"]), "last": v["last"]}
                              for k, v in sorted(by.items(), key=lambda x: -x[1]["red"])},
                   "red": [[k, v["red"], v["last"]] for k, v in
                           sorted(by.items(), key=lambda x: -x[1]["red"]) if v["red"]]}
    return out


def scan_harness(root: Path, external: bool = True, timeout: int = 120) -> dict:
    """harness 工程面：预设体检（facts/problems）+ profile 声明的 bundles + patch 指纹 + 技能清单。"""
    out: dict = {"preset_check": None, "profile_bundles": None, "patch": None,
                 "skills_available": [], "gaps": []}
    py = root / ".venv" / "Scripts" / "python.exe"
    pp = root / "scripts" / "v2" / "质检" / "预设体检.py"
    if external and pp.is_file() and py.is_file():
        try:
            p = subprocess.run([str(py), str(pp), "--json"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout)
            tail = [x for x in (p.stdout or "").strip().splitlines() if x.strip()]
            doc = json.loads(tail[-1]) if tail else {}
            out["preset_check"] = {"rc": p.returncode, "ok": doc.get("ok"),
                                   "problems": (doc.get("problems") or [])[:5],
                                   "facts": doc.get("facts") or {}}
        except Exception as e:                                          # noqa: BLE001
            out["preset_check"] = {"error": str(e)[:200]}
    else:
        out["gaps"].append("预设体检本次未跑（--no-external 或脚本缺失）")
    prof = Path(os.environ.get("USERPROFILE", "")) / ".dsh" / "profiles" / "desktop"
    pkg = _read_json(prof / "package.json") or {}
    out["profile_bundles"] = (((pkg.get("dsh") or {}).get("profile") or {}).get("bundles")) or None
    pf = root / "apps" / "dsh_modes_preset" / "cordis.patch.yml"
    if pf.is_file():
        try:
            raw = pf.read_bytes()
            out["patch"] = {"path": _rel(root, pf), "bytes": len(raw),
                            "mtime_day": _mtime_day(pf),
                            "sha1_12": _fingerprint(raw[:200000])}
        except Exception:                                               # noqa: BLE001
            pass
    sk = root / ".agents" / "skills"
    if sk.is_dir():
        out["skills_available"] = sorted(x.name for x in sk.iterdir() if (x / "SKILL.md").is_file())
    return out


def classify_scale(ev_like: dict) -> dict:
    """**轻量 / 常规 / 大型** —— 决定复盘会话花多少力气（老板："什么都没做也可能很轻量"）。

    大型 = 轨迹调用 ≥1500 或 会话≥15 或 系统本体改动 ≥8 或 提交 ≥5 或 机械层 FAIL ≥3；
    轻量 = 轨迹 <200 且 台账 <50 且 无提交 且 无系统改动；
    其余 = 常规。**只给读数与建议，不替代判断**（阈值写在 `why` 里，便于事后调）。
    """
    a = ev_like.get("activity") or {}
    calls = a.get("n_trace_calls", 0)
    ops = a.get("n_ops", 0)
    sess = a.get("n_sessions_active", 0)
    commits = len(((ev_like.get("dev") or {}).get("git") or {}).get("commits") or [])
    sysf = len(((ev_like.get("dev") or {}).get("system_files") or []))
    mech_fail = sum(1 for m in (ev_like.get("machine") or []) if (m.get("verdict") or "") == "FAIL")
    why = {"轨迹调用": calls, "台账操作": ops, "活跃会话": sess, "git 提交": commits,
           "系统本体改动": sysf, "机械层 FAIL": mech_fail}
    if calls >= 1500 or sess >= 15 or sysf >= 8 or commits >= 5 or mech_fail >= 3:
        lvl = "大型"
    elif calls < 200 and ops < 50 and commits == 0 and sysf == 0:
        lvl = "轻量"
    else:
        lvl = "常规"
    hint = {
        "轻量": "≤10 行结论 + 更新判断篇；**不动代码**；只清台账（把过期/无效项 drop 或说明）",
        "常规": "按七节写全；改进项照常登记；低风险项可直接处置（改完跑门禁 --fast）",
        "大型": "七节写全 + **逐项深入**：长程任务的未闭环项、模块缺陷、技能/预设/harness 面都要给结论与动作",
    }[lvl]
    return {"level": lvl, "why": why, "hint": hint}


def _classify_path(root: Path, p: str) -> tuple:
    """→ (类别, 相对路径)：system / workspace / report / other / outside。"""
    if not p:
        return "", ""
    q = p.replace("\\", "/")
    r = str(root).replace("\\", "/")
    if not q.startswith(r + "/"):
        return "outside", q
    rel = q[len(r) + 1:]
    if rel.startswith("工作区/"):
        return "workspace", rel
    if rel.startswith("报告/"):
        return "report", rel
    if rel.startswith(SYS_PREFIXES) or rel in SYS_FILES:
        return "system", rel
    return "other", rel


# ---------------------------------------------------------------- ③ git / 机械层 / 目录活跃
#: 独立本地仓（主仓 `.gitignore` 之外，各自一个仓；见 AGENTS.md「Git 与远端边界」）。
#: 🔴 2026-10-27 加：工作树判据此前**只看主仓** ⇒ `apps/strategy` 5 项未提交（4 个新策略文件 +
#: README 改 15 行，10-26 生产会话的交付）在 体检 ④b / 证据包 ⑥ / 会话收尾 ⑥ 里**全部不可见**，
#: 三处异口同声报「脏 0 项」。主仓干净 ≠ 工作树干净 —— 这就是「空壳判据」的第 5 次复发形态：
#: 判据不是没跑，是**分母缺了三个仓**。
#: 🔴 2026-11-04 加 `apps/dsh_modes_preset`：预设源码是**第四个独立仓**（自己 `.git` + 主仓 ignore），
#: 而 2026-11-03 晚对它做的两处改动（prod 路由 `trade-review` / staff「次日验收必须落成本会话内提醒」）
#: 在 ④b / 证据包 ⑥ / 会话收尾 ⑥ **三处都报 0 项** —— 与 10-27 漏 `apps/strategy` 是同一形态的复发。
#: 教训：**每新增一个独立仓，必须同时把它加进这里**（判据的分母不能靠记性）。
#: 🔴 2026-11-11 缩减为**一个**：`apps/strategy` / `apps/live` / `apps/dsh_modes_preset` 已以 subtree 并入主仓
#: （老板令「所有仓库统一到同一个仓库」，270 提交全保留、原 `.git` 归档后删除）⇒ 它们的未提交改动现在由
#: **主仓** `git status` 直接看见，不必再单独登记；分母口径回到「主仓 + 唯一例外 sim_train」。
SUB_REPOS: tuple[str, ...] = ("apps/sim_train",)


def _unregistered_sub_repos(root: Path) -> list:
    """`apps\\*\\` 下带自己 `.git` 却**没登记进 `SUB_REPOS`** 的目录（一层扫描）。

    为什么需要它（2026-11-04 实测，真事故）：`apps/dsh_modes_preset` 是独立仓，2026-11-03 晚对它做了
    两处未提交改动（prod 路由 `trade-review` + staff「次日验收落成本会话内提醒」），而体检 ④b 报的
    「脏 49 项」里**没有它** —— 与 2026-10-27 漏 `apps/strategy` 是同一形态的复发。
    `SUB_REPOS` 是手写清单，判据的分母不能靠记性 ⇒ 这条把「新增独立仓忘了登记」变成可见读数。
    """
    out: list = []
    try:
        cands = [p for p in (root / "apps").glob("*")
                 if p.is_dir() and (p / ".git").exists()]
    except OSError:
        return out
    for p in cands:
        rel = "apps/" + p.name
        if rel not in SUB_REPOS:
            out.append(rel)
    return out


def _sub_repo_lines(root: Path, timeout: int = 60) -> tuple[list, dict]:
    """把各独立仓的 `git status --porcelain` 并成与主仓同形的行（`XY 相对路径`）。

    行的形态必须与主仓一致（`ln[:2] + " " + rel`），否则下游 `rel = ln[3:]` 解析会错位。
    `safe.directory` 逐仓显式给（不动全局 .gitconfig，见 AGENTS.md 独立仓纪律）。
    """
    out: list = []
    stat: dict = {}
    for rel in SUB_REPOS:
        repo = root / rel
        if not (repo / ".git").exists():
            stat[rel] = "缺失"
            continue
        try:
            sp = subprocess.run(["git", "-C", str(repo),
                                 "-c", "safe.directory=%s" % str(repo).replace("\\", "/"),
                                 "-c", "core.quotepath=false",
                                 "status", "--porcelain"],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
        except Exception as e:                                          # noqa: BLE001
            stat[rel] = "失败：%s" % str(e)[:60]
            continue
        if sp.returncode != 0:
            stat[rel] = "rc=%d" % sp.returncode
            continue
        n = 0
        for ln in (sp.stdout or "").splitlines():
            if not ln.strip() or len(ln) < 4:
                continue
            out.append("%s %s/%s" % (ln[:2], rel, ln[3:]))
            n += 1
        stat[rel] = n
    return out, stat


def git_dirty(root: Path, limit: int = 200, ref_day: str | None = None) -> dict:
    """工作树未提交项（IMP-20261016-01 的**取数**部分）。

    🔴 为什么单独成函数（2026-10-19 复盘实测）：`scan_git()` **只算 commits**，而证据包 ⑥ 节与
    体检读的是 `git["dirty"]` —— 该键**从来没有产出点** ⇒ 「git 工作树未提交」**永远报 0 项**。
    而 2026-10-19 当天实测 22 文件 / 5543 行未提交（策略层 P0~P6 交付整批）—— 判据全程绿灯。
    **空壳判据比没有判据更坏**：它让人以为"今天没有未提交交付"，本仓这条已复发 4 次。

    口径：
      · `items`    = `git status --porcelain` 原样行（截 limit 条）；`core.quotepath=false`
        保证中文路径不被转义成 `\\345\\212\\240…`（否则下面 stat 全 miss）。
      · `crossday` = 其中 **mtime ≤ ref_day**（缺省 = 今天）的项。只有"过了夜还没提交"才算交付风险；
        当天正在改的文件不报警（否则开发途中每跑一次体检都 WARN = 噪声，噪声会训练人忽略告警）。
        🔴 `ref_day` 必须传**复盘目标日**而不是"今天"：03:00 跑时，00:00–03:00 之间完成的交付
        属于**上一个活动日**（2026-10-19 实测：策略层 P0~P6 整批在 00:20–01:28 落盘，
        锚"今天"会把它们判成"今天刚改的" ⇒ 这批 5543 行交付一条都不报）。
      · 已删除/改名的旧路径没有 mtime ⇒ **不计入 crossday**（保守：宁可漏报不误报）。
    """
    if not (root / ".git").exists():
        return {"available": False, "reason": "不是 git 仓（夹具/恢复场景）",
                "items": [], "crossday": [], "crossday_fresh": [], "by_repo": {}}
    try:
        p = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false",
                            "status", "--porcelain"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except Exception as e:                                              # noqa: BLE001
        return {"available": False, "reason": "git status 失败：%s" % e,
                "items": [], "crossday": [], "crossday_fresh": [], "by_repo": {}}
    if p.returncode != 0:
        return {"available": False, "reason": (p.stderr or "").strip()[:200],
                "items": [], "crossday": [], "crossday_fresh": [], "by_repo": {}}
    lines = [x for x in (p.stdout or "").splitlines() if x.strip()]
    # 三个独立仓并进来（2026-10-27）：不带进来，主仓干净就把工作树判成干净。
    _sub, _substat = _sub_repo_lines(root)
    lines = lines + _sub
    today = datetime.now().strftime("%Y-%m-%d")
    ref = ref_day or today
    cross = []
    fresh = []                                  # 跨天项里"最近 30 分钟内还被改过"的（= 并发会话进行中）
    for ln in lines[:limit]:
        rel = ln[3:].strip()
        if " -> " in rel:                       # 改名：取新路径判 mtime
            rel = rel.split(" -> ", 1)[1]
        if rel.startswith('"') and rel.endswith('"'):
            rel = rel[1:-1]
        try:
            _st = (root / rel).stat()
            mt = datetime.fromtimestamp(_st.st_mtime).strftime("%Y-%m-%d")
            _age_min = (datetime.now() - datetime.fromtimestamp(_st.st_mtime)).total_seconds() / 60.0
        except OSError:
            continue
        # 两种场景口径不同，必须分开判（2026-10-20 自检抓到的第一版 bug：统一用 `<= ref`
        # 会把"今天刚改的"也算跨天 ⇒ 日间跑体检时开发中的文件全被报警 = 噪声）：
        #   · 日间体检（ref == today）：只有**过夜**的算（mt != today）
        #   · 03:00 复盘（ref = 复盘目标日 < today）：目标日**和**今天凌晨（00:00–03:00）都算
        #     —— 凌晨那几个小时是"上一个活动日的尾巴"，今天这批 5543 行就是这样落盘的
        hit = (mt != today) if ref == today else (ref <= mt <= today)
        if hit:
            cross.append("%s  ← mtime %s" % (ln, mt))
            # ⚠️ 但"最近半小时还在被改"的不是隔夜交付，是**并发会话正在进行中**（2026-10-28 实测：
            #    03:05 起另一会话每 2~3 分钟一提交，它新建的 `apps/live_crypto/tests/history_replay.py`
            #    被报成"跨天未提交"）。单列出来，避免用"跨天未提交 1 项"去催一个正在写的文件。
            if _age_min <= 30:
                fresh.append("%s  ← mtime %s（%.0f 分钟前）" % (ln, mt, _age_min))
    return {"available": True, "items": lines, "crossday": cross, "crossday_fresh": fresh,
            "by_repo": _substat}


def _with_dirty(out: dict, root: Path, ref_day: str | None = None) -> dict:
    """把工作树读数并进 scan_git 的返回（三处 return 共用，避免"某个分支漏字段"）。

    `ref_day` 传**证据包日期**（scan_git 的 `d`）：证据包是给"那一天"看的，跨天口径必须锚那天，
    不能锚"脚本运行日"（03:00 生成 D 日证据包时两者差一天）。
    """
    gd = git_dirty(root, ref_day=ref_day)
    out.update({"dirty": gd["items"], "dirty_crossday": gd["crossday"],
                "dirty_available": gd["available"], "dirty_reason": gd.get("reason", "")})
    return out


def scan_text_encoding(root: Path) -> list:
    """静态判据：`scripts/v2/**` 里 `subprocess.*(text=True)` **必须**显式给 `encoding=`。

    机理（2026-10-26 实测，不是理论）：Windows 下 `text=True` 缺省按 **locale（cp936）** 解码子进程
    输出；一旦子进程吐 UTF-8 中文，`subprocess` 的 `_readerthread` 抛 `UnicodeDecodeError`
    —— 它发生在**旁路线程**里，主流程只看到 `p.stdout is None`，于是症状变成"读数莫名变空"而不是"报错"。
    10-26 08:40~09:22 因此砸了 8 条 ERROR（源头是 `复盘.py` 自检里那条 `cmd /c mklink` 夹具），
    而自检当时**仍报 PASS** ⇒ 典型的"日志里有错、判据全绿"。

    为什么零容忍（当前计数 0 ⇒ 有任何一条就判红）：这类 bug 复发时不会挑同一个脚本，
    而它的症状（读数变空）比报错更难发现。
    """
    base = root / "scripts" / "v2"
    if not base.is_dir():
        return []
    bad = []
    for p in sorted(base.rglob("*.py")):
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue                    # 读不了/语法错的文件不在这里判（有别的域管）
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute):
                if not (isinstance(fn.value, ast.Name) and fn.value.id == "subprocess"):
                    continue
                name = fn.attr
            elif isinstance(fn, ast.Name):          # from subprocess import run 的写法
                name = fn.id
            else:
                continue
            if name not in ("run", "Popen", "check_output", "call", "check_call"):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            if "text" not in kw or "encoding" in kw:
                continue
            if isinstance(kw["text"], ast.Constant) and kw["text"].value is False:
                continue                    # text=False ⇒ 走字节，无解码风险
            bad.append("%s:%d" % (p.relative_to(root).as_posix(), node.lineno))
    return bad


#: 🔴 2026-10-28 新增：**护栏放宽必须留痕**（`[night-auth]` + 原判据→新判据→回滚命令）。
#: 起因（当场抓到的实例）：`6fa282c`（subject = `fix(crypto-tests): live_dryrun 三处"自己造的假象"`）
#: 把两处与主题无关的高危修复扫进同一个提交：`派生频率落地.py`（DEF-20261028-02 真 bug）**和**
#: `t5_业务层.py` 新增 `_BOARD_SIGNED = {".BJ": ("KE-004", "2026-11-22")}`（**放宽判据 = 红线**）。
#: 提交正文**一个字都没提** t5、没有 `[night-auth]`、没有回滚命令 ⇒ 复盘想回答"护栏有没有变"
#: 时，只能靠人逐个 diff 去翻 —— 而"安全边界不许由被约束者自己松绑"的前提是**松绑看得见**。
#: 判据只认两种"放宽通道"（精度优先，避免把"变严"误判成放宽）：
#:   ① 判据/落地代码里**新增**的豁免白名单常量（名字含 SIGNED/KNOWN/EXEMPT/ALLOW/WHITELIST/ACCEPTED）；
#:   ② 缺口类登记文件（`_state\判据\已知异常.json` / `_state\缺口账本\*` / `_state\原始层\已接受缺口.json`）
#:      里**新增**的任意行（登记一条就能把红降成 WARN，见 IMP-20261019-07）。
#: 留痕要求：subject 含 `[night-auth]`，或正文同时含「回滚」与「原判据/新判据」。
#: 时效口径（新单先生效）：**24 小时内 = FAIL**（当场违规，必须立刻补留痕）；更早 = WARN（存量，逐条追溯）。
RELAX_CONST_RE = re.compile(
    r"^\+\s*(?:_)?[A-Z][A-Z0-9_]*"
    r"(?:SIGNED|KNOWN|EXEMPT|EXEMPTIONS|ALLOW|WHITELIST|ALLOWLIST|ACCEPTED)"
    r"\s*(?::[^=\n]+)?=\s*\{")
RELAX_LEDGER_FILES = ("_state/判据/已知异常.json", "_state/原始层/已接受缺口.json")
RELAX_LEDGER_PREFIXES = ("_state/缺口账本/",)
TRACE_SUBJECT = "[night-auth]"


def scan_relax_trace(root: Path, days: int = 14, fresh_hours: int = 24) -> list:
    """扫近 `days` 天提交：**放宽判据/登记缺口**的改动有没有留痕？→ `[{hash,time,subject,why,fresh}]`。

    只读（`git log`/`git show`），不改任何东西。判据本身的理由见 `RELAX_CONST_RE` 上方注释。
    留痕的两种合法形态：① 该提交自带 `[night-auth]`（或正文写全 回滚 + 原判据/新判据）；
    ② 事后补一条**追溯**提交，正文含「补留痕/追溯留痕」并点名原 hash（披露可以晚，但不能没有）。
    """
    if not (root / ".git").exists():
        return []
    try:
        p = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", "log",
                            "--no-merges", "--since=%d days ago" % int(days),
                            "--date=format:%Y-%m-%d %H:%M",
                            "--pretty=format:\x01%h\x1f%ad\x1f%s\x1f%b\x1e", "--", "."],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=180)
        # 第二次调用专取「每个提交改了哪些文件」：`--name-only` 的路径跟在提交头**之后**，
        # 与 `%b` 混在同一段里无法区分 ⇒ 必须单独一次调用（用 `\x01` 当记录分隔符，路径在头行之后）。
        p2 = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", "log",
                             "--no-merges", "--since=%d days ago" % int(days),
                             "--name-only", "--pretty=format:\x01%h", "--", "."],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=180)
    except Exception:                                                   # noqa: BLE001
        return []
    if p.returncode != 0:
        return []
    paths_by_hash: dict = {}
    for chunk in (p2.stdout or "").split("\x01"):
        if not chunk.strip():
            continue
        lines = [x.strip() for x in chunk.splitlines() if x.strip()]
        if not lines:
            continue
        paths_by_hash[lines[0]] = [x.replace("\\", "/") for x in lines[1:]]
    recs = []
    for rec in (p.stdout or "").split("\x1e"):
        # ⚠️ 只能 strip 换行：Python 把 `\x1c`~`\x1f` 也当空白，用 `rec.strip()` 会把
        #    分隔符吃掉 ⇒ 空 body 的提交只剩 3 段、被下面的长度检查静默跳过（2026-10-28 自检抓到）。
        rec = rec.strip("\n\r")
        if not rec.strip():
            continue
        parts = rec.split("\x1f")
        if len(parts) < 3:
            continue
        parts += [""] * (4 - len(parts))
        h = parts[0].strip().lstrip("\x01")
        tm, subj, body = parts[1].strip(), parts[2].strip(), parts[3]
        paths = paths_by_hash.get(h) or []
        recs.append((h, tm, subj, body, paths))
    # 第一遍：算出「已披露」集合（两种合法形态）：
    #   ① 该提交自带 `[night-auth]`（或正文写全 回滚 + 原判据/新判据）；
    #   ② 事后补一条**追溯**提交（正文含「补留痕/追溯留痕」并点名原 hash）；
    #   ③ 窗口内**有带留痕的提交改过同一批文件**（同一处放宽已被披露过 —— 实测形态：
    #      `6fa282c` 把 t5 的放宽扫进无关提交，3 分钟后另一会话的 `[night-auth]` 提交把 t5 写清楚了）。
    covered: set = set()
    traced_paths: set = set()
    for h, _tm, subj, body, paths in recs:
        traced = (TRACE_SUBJECT in subj or TRACE_SUBJECT in body
                  or ("回滚" in body and ("原判据" in body or "新判据" in body)))
        if traced:
            covered.add(h)
            traced_paths.update(paths)
        _txt = subj + "\n" + body
        if "留痕" in _txt:
            covered.add(h)
            for other in re.findall(r"\b[0-9a-f]{7,40}\b", _txt):
                covered.add(other)
    out = []
    now = datetime.now()
    for h, tm, subj, body, paths in recs:
        if h in covered:
            continue
        # 只看"可能是放宽通道"的文件，避免对每个提交都跑一次 git show（14 天窗口下会慢一个量级）
        if not any(_relax_candidate_path(x) for x in paths):
            continue
        why, tgt = _relax_reason(root, h)
        if not why or tgt in traced_paths:
            continue
        try:
            age_h = (now - datetime.strptime(tm, "%Y-%m-%d %H:%M")).total_seconds() / 3600.0
        except ValueError:
            age_h = 9999.0
        out.append({"hash": h, "time": tm, "subject": subj[:100], "why": why,
                    "fresh": age_h <= float(fresh_hours)})
    return out


def _relax_candidate_path(p: str) -> bool:
    """该路径是否属于"可能写豁免/登记"的文件（粗筛，只用来省 git show 的次数）。"""
    q = p.replace("\\", "/")
    return (q.startswith("scripts/v2/") and q.endswith(".py")) or \
        any(q.endswith(f) for f in RELAX_LEDGER_FILES) or \
        any(q.startswith(pre) for pre in RELAX_LEDGER_PREFIXES)


def _relax_reason(root: Path, h: str) -> tuple:
    """该提交是否属"放宽通道"写入？是则返回 `(一句理由, 命中文件路径)`，否则 `("", "")`。"""
    try:
        p = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false",
                            "show", "--unified=0", "--format=",
                            "--no-color", h],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
    except Exception:                                                   # noqa: BLE001
        return "", ""
    if p.returncode != 0:
        return "", ""
    cur = ""
    hits = []
    for ln in (p.stdout or "").splitlines():
        if ln.startswith("diff --git "):
            cur = ln.rsplit(" b/", 1)[-1].strip().strip('"')
            continue
        if not ln.startswith("+") or ln.startswith("+++"):
            continue
        norm = cur.replace("\\", "/")
        if any(norm.endswith(f) for f in RELAX_LEDGER_FILES) or \
                any(norm.startswith(pre) for pre in RELAX_LEDGER_PREFIXES):
            # 缺口登记：**新增**一行就是一次"把红降级"的动作，必须留痕
            if ln.strip() not in ("+", "+]", "+}", "+[", "+{}"):
                hits.append(("缺口登记 %s" % norm.split("/")[-1], norm))
                break
            continue
        if RELAX_CONST_RE.match(ln):
            hits.append(("新增豁免白名单 %s" % (norm.split("/")[-1] or "?"), norm))
            break
    return hits[0] if hits else ("", "")


def git_activity(root: Path, minutes: int = 90) -> dict:
    """近 `minutes` 分钟**有没有别的会话在写**（并发写者提示）。

    🔴 为什么需要（2026-10-28 实测）：`体检` 03:01 报「脏 0 项」，03:05 同一棵树上就有 7 项脏 ——
    另一个会话正在 2~3 分钟一个提交地推 `apps/live_crypto`。读数本身没错，**错在它被当成"干净"**。
    工作树判据是**快照**，多会话共享同一工作树时（本机常态）必须把"此刻有人在写"一并报出。
    """
    if not (root / ".git").exists():
        return {"available": False}
    try:
        p = subprocess.run(["git", "-C", str(root), "log", "--no-merges",
                            "--since=%d minutes ago" % int(minutes),
                            "--date=format:%H:%M", "--pretty=format:%h|%ad|%s", "-n", "50"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except Exception:                                                   # noqa: BLE001
        return {"available": False}
    if p.returncode != 0:
        return {"available": False}
    rows = [x for x in (p.stdout or "").splitlines() if "|" in x]
    if not rows:
        return {"available": True, "n": 0, "latest": "", "latest_subject": ""}
    h, t, s = rows[0].split("|", 2)
    return {"available": True, "n": len(rows), "latest": t, "latest_subject": s[:80]}


def scan_git(root: Path, d: str) -> dict:
    nxt = (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    if not (root / ".git").exists():
        return _with_dirty({"available": False, "reason": "不是 git 仓（夹具/恢复场景）", "commits": []}, root, d)
    cmd = ["git", "-C", str(root), "log", "--no-merges",
           "--since=%s 00:00:00" % d, "--until=%s 00:00:00" % nxt,
           "--date=format:%H:%M", "--pretty=format:%h|%ad|%s", "--", ".",
           ":(exclude)apps/sim_train"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except Exception as e:                                              # noqa: BLE001
        return _with_dirty({"available": False, "reason": "git 调用失败：%s" % e, "commits": []}, root, d)
    if p.returncode != 0:
        return _with_dirty({"available": False, "reason": (p.stderr or "").strip()[:200], "commits": []}, root, d)
    commits = []
    for ln in (p.stdout or "").splitlines():
        if "|" in ln:
            h, t, s = ln.split("|", 2)
            commits.append({"hash": h, "time": t, "subject": s[:120]})
    return _with_dirty({"available": True, "commits": commits}, root, d)


def scan_machine(root: Path, d: str) -> list:
    """Windows 机械层台账：`_state\\日更\\机械_*.json`（字段见 日更编排.md §4）。

    🆕 2026-10-15（IMP-20261015-08）：verdict 现在有**第三态** `PARTIAL` —— 表示
    "本轮有步**没跑完**（如加密域预算窗口耗尽）但**没有真失败**"，由 `日更机械.summarize()`
    按脚本自陈标记判定（真失败/关键步一律仍 FAIL）。这里把它**单列**出来：
    `pending` 字段 + `partial` 计数，避免"未跑完"被当成"失败"灌水，也避免被当成"成功"。
    """
    out = []
    base = root / "_state" / "日更"
    if not base.is_dir():
        return out
    for f in sorted(base.glob("机械_*.json")):
        if _mtime_day(f) != d:
            continue
        doc = _read_json(f) or {}
        steps = doc.get("steps") or []
        out.append({
            "file": f.name, "phase": doc.get("phase"), "verdict": doc.get("verdict"),
            "ok": doc.get("ok"), "elapsed_s": doc.get("elapsed_s"),
            "failed": (doc.get("failed") or [])[:8],
            "pending": (doc.get("pending") or [])[:8],
            "n_steps": len(steps) if isinstance(steps, list) else None,
            "busy": "busy" in f.name,
        })
    out.sort(key=lambda x: (str(x.get("phase")), str(x.get("file"))))
    return out


def scan_dirs(base: Path, d: str, cap: int = 400) -> list:
    """`base` 下一层子目录中，**当天有文件改动**的目录（用于"今天产出了什么"）。"""
    out = []
    if not base.is_dir():
        return out
    for sub in sorted(base.iterdir()):
        if not sub.is_dir():
            continue
        n, newest = 0, 0.0
        try:
            for f in sub.rglob("*"):
                if not f.is_file():
                    continue
                try:
                    mt = f.stat().st_mtime
                except Exception:                                       # noqa: BLE001
                    continue
                if datetime.fromtimestamp(mt, CST).date().isoformat() == d:
                    n += 1
                    newest = max(newest, mt)
                if n >= cap:
                    break
        except Exception:                                               # noqa: BLE001
            continue
        if n:
            out.append({"dir": sub.name, "files_today": n,
                        "last": datetime.fromtimestamp(newest, CST).strftime("%H:%M") if newest else "-",
                        "has_notes": (sub / "NOTES.md").is_file()})
    out.sort(key=lambda x: -x["files_today"])
    return out


def scan_workspace(root: Path, d: str) -> list:
    ws = root / "工作区"
    out = []
    if not ws.is_dir():
        return out
    for sub in sorted(ws.iterdir()):
        if not sub.is_dir():
            continue
        # 🔴 2026-10-24 工作区归档（scripts\v2\工作区归档.py）：已归档条目在 E 盘只剩 junction，
        #    其 mtime = **建链接那天** ⇒ 不跳过会把几百个归档目录误报成"今天的留痕"
        #    （且每个要跨盘读一层 G 盘机械盘）。归档 ≠ 本日工作，必须排除。
        if _is_junction(sub):
            continue
        files = [f for f in sub.glob("*") if f.is_file()]
        today = [f for f in files if _mtime_day(f) == d]
        if not today and _mtime_day(sub) != d:
            continue
        out.append({"task": sub.name, "files_today": len(today),
                    "defect": sorted(f.name for f in files if f.name.startswith("缺陷单")),
                    "deliverables": sorted(f.name for f in files
                                           if f.name.endswith((".md", ".json")) and not f.name.startswith("_"))[:6]})
    out.sort(key=lambda x: (-x["files_today"], x["task"]))
    return out


# ---------------------------------------------------------------- ④ 生产侧产物
#: 夹具产物目录前缀（`报告\回测\t_cli_managed` / `报告\因子\t_*` …）。
#: 🔴 2026-10-30 加（IMP-20261016-23 的落地）：`fixtures\t_cli_*.py` 的产物落在 `报告\回测\` 下，
#:    以前被 §五「生产侧」当成**生产产出**列出来（t_cli_managed 7,632 文件 / t_cli_sizing_ref 3,440），
#:    于是"当天生产做了什么"这条读数是假的。**夹具产物单独一栏（fixtures），不计入服务产出。**
#:    判据 = 自检 ⑥c/⑥d（把过滤删掉 ⇒ ⑥c 必红）。
_PROD_FIXTURE_PREFIX = ("t_", "tmp_", "_tmp")


def _is_fixture_dir(name) -> bool:
    return str(name or "").startswith(_PROD_FIXTURE_PREFIX)


def prod_product_counts(p: dict) -> dict:
    """生产侧四类产出的条数（**不含夹具**）。"""
    return {"backtests": len(p.get("backtests") or []),
            "alpha_runs": len(p.get("alpha_runs") or []),
            "live_orders": len(p.get("live_orders") or []),
            "kb_advice": len(p.get("kb_advice") or [])}


def _prod_summary_line(p: dict) -> str:
    """§五 的一句总账（IMP-20261016-24：「当天服务产出 = 0」必须是**显式行**，不能靠读者自己数）。"""
    c = prod_product_counts(p)
    n = sum(c.values())
    if n == 0:
        return ("**当日服务产出 = 0**（回测 0 / 因子 run 0 / 操作单 0 / 建议台账 0）"
                " —— 这一天生产模式没有留下任何**投资服务**产物（研发/运维不算服务产出）")
    return ("**当日服务产出 = %d**（回测 %d / 因子 run %d / 操作单 %d / 建议台账 %d）"
            % (n, c["backtests"], c["alpha_runs"], c["live_orders"], c["kb_advice"]))


def scan_prod(root: Path, d: str, vault: Path) -> dict:
    _bt = scan_dirs(root / "报告" / "回测", d)
    _al = scan_dirs(root / "报告" / "因子", d)
    out: dict = {"backtests": [x for x in _bt if not _is_fixture_dir(x["dir"])],
                 "alpha_runs": [x for x in _al if not _is_fixture_dir(x["dir"])],
                 "fixtures": [x for x in _bt + _al if _is_fixture_dir(x["dir"])],
                 "live_orders": [], "kb_advice": [], "kb_review": []}
    rep = root / "apps" / "live" / "data" / "reports"
    if rep.is_dir():
        for pat in ("*/%s/操作单*.json" % d, "*/%s/操作单*.md" % d, "%s/操作单*.json" % d):
            for f in rep.glob(pat):
                out["live_orders"].append(_rel(root, f))
        out["live_orders"] = sorted(set(out["live_orders"]))
    adv = vault / "90-日志" / "建议"
    if adv.is_dir():
        for f in sorted(adv.glob("%s-*.json" % d)):
            doc = _read_json(f) or {}
            parts = f.stem.split("-")
            code = doc.get("code") or (parts[1] if len(parts) > 1 else f.stem)
            out["kb_advice"].append({"file": f.name, "code": code,
                                     "dir": doc.get("dir") or doc.get("side") or "",
                                     "verdict": doc.get("verdict") or doc.get("decision") or ""})
    mon = vault / "90-日志" / "月报"
    if mon.is_dir():
        out["kb_review"] = [f.name for f in sorted(mon.glob("%s.md" % d[:7]))]
    # IMP-20261016-24 的机器可读版：四类产出全 0 ⇒ 显式 True（§五 会打一句显式行）
    out["service_output_zero"] = not any(prod_product_counts(out).values())
    return out


def scan_defects(root: Path, d: str, days_back: int = 30) -> list:
    """缺陷单 = 生产模式交给开发模式的输入（`工作区\\<任务>_<日期>\\缺陷单_*.md`）。"""
    ws = root / "工作区"
    out = []
    if not ws.is_dir():
        return out
    for pat in ("*/缺陷单*.md", "*/*/缺陷单*.md"):
        for f in ws.glob(pat):
            md = _mtime_day(f)
            if not md:
                continue
            if (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(md, "%Y-%m-%d")).days > days_back:
                continue
            head = ""
            try:
                for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    if ln.strip().startswith("#"):
                        head = ln.strip().lstrip("# ").strip()[:100]
                        break
            except Exception:                                           # noqa: BLE001
                pass
            out.append({"path": _rel(root, f), "mtime_day": md, "on_day": md == d, "title": head})
    out.sort(key=lambda x: (not x["on_day"], x["path"]))
    return out


def scan_known_anomalies(root: Path) -> list:
    doc = _read_json(root / "_state" / "判据" / "已知异常.json") or {}
    out = []
    for it in (doc.get("items") or []):
        out.append({"id": it.get("id"), "status": it.get("状态"), "judge": it.get("判据"),
                    "what": str(it.get("现象") or "")[:90]})
    return out


# ---------------------------------------------------------------- ⑤ 改进台账
LEDGER_REQ = ("id", "created", "date", "mode", "title", "action", "accept", "status")


def ledger_path(root: Path) -> Path:
    return root / REPORT_SUB / LEDGER


def ledger_load(root: Path) -> tuple:
    """→ (items, bad_lines)。坏行不抛异常（fail-open 读、fail-closed 判 —— 由 体检 判红）。"""
    p = ledger_path(root)
    items, bad = [], []
    if not p.is_file():
        return items, bad
    for i, ln in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        ln = ln.strip()
        if not ln:
            continue
        try:
            doc = json.loads(ln)
        except Exception as e:                                          # noqa: BLE001
            bad.append("第 %d 行不是 JSON：%s" % (i, e))
            continue
        miss = [k for k in LEDGER_REQ if not str(doc.get(k) or "").strip()]
        if miss:
            bad.append("第 %d 行缺必填 %s" % (i, ",".join(miss)))
        if doc.get("status") not in ("open", "done", "dropped", "blocked"):
            # `blocked`（2026-10-15 加）= 卡在外部、带"理由 + 触发条件"的挂起态；
            # 判据见 check_closeout：blocked 降级为 WARN，但**仍然可见**（不许当 done 悄悄消掉）。
            bad.append("第 %d 行 status 非法：%r" % (i, doc.get("status")))
        if doc.get("kind") not in (None, "", "approved", "track"):
            bad.append("第 %d 行 kind 非法：%r（只允许 approved|track）" % (i, doc.get("kind")))
        items.append(doc)
    ids = [x.get("id") for x in items]
    dup = [k for k, v in Counter(ids).items() if v > 1]
    if dup:
        bad.append("id 重复：%s" % ",".join(map(str, dup)))
    return items, bad


def _merge_ledger(disk: list, mine: list) -> list:
    """并发写合并：以 `mine` 为准（**同一 id 我的版本赢**），把"我读盘之后别人新加的行"接在后面。

    🔴 为什么必须有它（2026-10-31 03:0x 现场实测）：`ledger_save` 是**整份重写**
    （read 全部 → 改一条 → 写回全部），而夜间两段自动化**同时在写同一份 jsonl**
    —— 02:10 质检轮的「⑥ 落盘」与 03:00 复盘轮的「台账闭环」都会 add。
    没有合并时，后写的进程会用自己早先读到的快照覆盖全文件 ⇒ **先写的那条静默消失**，
    而且两边都打印"已登记"（写后读回也不会发现，因为它读的是自己刚写的文件）。
    这与 IMP-20261029-05 的"每小时任务少跑一小时无人发现"同型：**动作发生了但账上看不见**。

    合并规则（不用文件锁 ⇒ 不会有死锁/超时，也不改变各子命令的语义）：
    · `mine` 的顺序与内容原样保留（同一 id 的更新以内存版本为准 = 后写赢）；
    · 只把磁盘上 **id 不在 mine 里** 的行补回来（别人新增的）；
    · 解析不了的行（坏行）不参与合并 —— 既有口径是"坏行必须手工修"，不许借合并把它复活。
    """
    known = {str(x.get("id") or "") for x in mine}
    extra = [d for d in disk if str(d.get("id") or "") not in known]
    return list(mine) + extra


def ledger_save(root: Path, items: list, *, merge: bool = True) -> None:
    p = ledger_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    if merge and p.is_file():
        disk, _bad = ledger_load(root)
        items = _merge_ledger(disk, items)
    tmp = p.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items), encoding="utf-8")
    os.replace(tmp, p)


def ledger_render(root: Path, items: list) -> list:
    order = {"open": 0, "done": 1, "dropped": 2}
    rows = []
    for x in sorted(items, key=lambda t: (order.get(t.get("status"), 9), str(t.get("id")))):
        age = ""
        if x.get("status") == "open":
            try:
                age = "%d 天" % (_today() - date.fromisoformat(x["date"])).days
            except Exception:                                           # noqa: BLE001
                age = "-"
        rows.append([x.get("id") or "", x.get("date") or "", x.get("mode") or "",
                     x.get("severity") or "", (x.get("title") or "")[:60],
                     x.get("status") or "", age, (x.get("note") or "")[:40]])
    md = ["# 改进台账（复盘闭环）", "",
          "> 由 `scripts\\v2\\复盘.py 台账` 维护（**唯一写者**）；每次写入自动重生成本视图。",
          "> 口径：`open` = 待处置；`done` = 已闭环（须有 note 证据）；`dropped` = 明确不做（须有 why）。",
          "> ⚠️ 涉及**放宽判据/动生产台账/改预设立场**的条目**只能老板拍板**，不得由 Agent 自行闭环。",
          "", "生成：%s ｜ 共 %d 条（open %d / done %d / dropped %d）"
          % (_now_iso(), len(items),
             sum(1 for x in items if x.get("status") == "open"),
             sum(1 for x in items if x.get("status") == "done"),
             sum(1 for x in items if x.get("status") == "dropped")), ""]
    if rows:
        md.append(_table([("id", False), ("登记日", False), ("模式", False), ("严重度", False),
                          ("标题", False), ("状态", False), ("年龄", True), ("闭环备注", False)], rows))
    else:
        md.append("（空）")
    (root / REPORT_SUB).mkdir(parents=True, exist_ok=True)
    (root / REPORT_SUB / LEDGER_MD).write_text("\n".join(md) + "\n", encoding="utf-8")
    return md


def ledger_open_summary(root: Path) -> dict:
    items, bad = ledger_load(root)
    opens = [x for x in items if x.get("status") == "open"]
    overdue = []
    for x in opens:
        try:
            age = (_today() - date.fromisoformat(x["date"])).days
        except Exception:                                               # noqa: BLE001
            age = 0
        if age >= OVERDUE_DAYS:
            overdue.append({"id": x.get("id"), "age_days": age, "title": x.get("title"),
                            "mode": x.get("mode")})
    return {"n": len(items), "open": opens, "n_open": len(opens), "overdue": overdue,
            "n_done": sum(1 for x in items if x.get("status") == "done"),
            "n_dropped": sum(1 for x in items if x.get("status") == "dropped"), "bad": bad}


# ---------------------------------------------------------------- ⑥ 证据包
def build_evidence(root: Path, d: str, vault: Path, external: bool = True,
                   seen: dict | None = None) -> dict:
    lg = scan_logs(root, d)
    op_sids = {o.get("session") for o in lg["ops"] if o.get("session")}
    se = scan_sessions(root, d, op_sids)
    tr_all = scan_traces(root, d)
    tr = tr_all["sessions"]
    for _lab, _b in se["buckets"].items():
        for _s in _b["sessions"]:
            _t = tr.get(_s["id"]) or {}
            _s["calls"] = _t.get("n") or 0
            _s["calls_tools"] = list((_t.get("tools") or {}).items())[:6]
        _b["n_calls"] = sum(_s["calls"] for _s in _b["sessions"])
    # 操作（台账：带结果，只覆盖 ptc 来源）与轨迹（全量：谁干了多少）**双源**合并
    per_mode: dict = {}

    def _bucket(lab: str) -> dict:
        return per_mode.setdefault(lab, {"n": 0, "fail": 0, "tools": Counter(), "call_tools": Counter(),
                                         "systems": [], "workspace": [], "reports": [], "failures": [],
                                         "n_calls": 0})

    def _put(b: dict, cat: str, rel: str) -> None:
        if cat == "workspace":
            b["workspace"].append(rel)
        elif cat == "report":
            b["reports"].append(rel)
        elif cat == "system":
            b["systems"].append(rel)

    for o in lg["ops"]:
        sid = _sid_key(o.get("session"))
        lab = se["mode_of_sid"].get(sid, "未归档")
        b = _bucket(lab)
        b["n"] += 1
        b["tools"][o.get("tool") or "?"] += 1
        if not o.get("ok"):
            b["fail"] += 1
            if len(b["failures"]) < LINE_CAP:
                b["failures"].append({"session": sid[:8], "tool": o.get("tool"),
                                      "when": (o.get("ts") or "")[11:16], "what": o.get("summary")})
        _put(b, *_classify_path(root, o.get("path") or ""))
    for _m in se["active"]:
        _sid = _sid_key(_m.get("id"))
        _t = tr.get(_sid)
        if not _t:
            continue
        b = _bucket(se["mode_of_sid"].get(_sid, "未归档"))
        b["n_calls"] += _t["n"]
        for _k, _v in (_t.get("tools") or {}).items():
            b["call_tools"][_k] += _v
        for _p in _t.get("paths") or []:
            _put(b, *_classify_path(root, _p))
    for k, b in per_mode.items():
        b["tools"] = dict(b["tools"].most_common())
        b["call_tools"] = dict(b["call_tools"].most_common())
        for key in ("systems", "workspace", "reports"):
            b[key] = sorted(set(b[key]))
    dev_sys = sorted({p for lab, b in per_mode.items() if lab.startswith("开发")
                      for p in b["systems"]})
    dev_reports = sorted({p for lab, b in per_mode.items() if lab.startswith("开发")
                          for p in b["reports"]})
    # ── 错误面（老板 2026-10-14 明确要求："总结工作中遇到的问题和你犯的错误，比如错误地调用了什么工具、
    #    错误地理解了需求"）：三个来源——① 台账里 ok=false 的工具调用（带结果尾）
    #    ② 轨迹里**同一条命令反复敲**（≥3 次 ⇒ 返工/卡住/该固化成脚本·技能·插件）
    #    ③ 对话归档里**用户纠正信号**（启发式，必须人工确认）
    _seen = seen if seen is not None else {"schema": 1, "seen": {}}
    _seen.setdefault("seen", {})
    _sub_ids = {_sid_key(m.get("id")) for m in se["active"] if (m.get("origin") or "main") != "main"}
    active_ids = ({_sid_key(m.get("id")) for m in se["active"]} | set(tr.keys())) - _sub_ids
    corrections = scan_dialogue(root, d, active_ids, _seen)
    for _c in corrections:
        if _c["new"]:
            _seen["seen"][_c["fingerprint"]] = d
    tool_fail = [{"session": (o.get("session") or "")[:8], "tool": o.get("tool"),
                  "when": (o.get("ts") or "")[11:16], "what": o.get("summary")}
                 for o in lg["ops"] if not o.get("ok")][:LINE_CAP]
    todos = []
    for _sid, _items in (tr_all["todos"] or {}).items():
        for _it in _items:
            if str(_it.get("status") or "") in ("completed", "done", "cancelled"):
                continue
            _fp = _fingerprint("todo", _sid, _it.get("content"))
            _first = _seen["seen"].get(_fp)
            if _first is None:
                _seen["seen"][_fp] = d
            todos.append({"session": _sid[:8], "content": _it.get("content"),
                          "status": _it.get("status"), "fingerprint": _fp,
                          "first_seen": _first or d, "new": _first is None})
    # ⚠️ 2026-10-17：轨迹通道的 `todos` **不可信**（args 被 `arg_summary` 截断到 220 字 ⇒ json 必失败，
    #    实测截断率 12/12 ⇒ 待办恒 0）。优先用 `会话收尾` 落盘的结果（原始流、未截断）；
    #    没有它就用轨迹回退，并在证据里**标出来源**（不许把"没读到"当"没有"）。
    _wp = root / "报告" / "复盘" / d / "会话收尾.json"
    _wd = _read_json(_wp) or {}
    _st_todos = _wd.get("stream_todos") or []
    todos_src = "会话收尾.json（原始会话流，未截断）" if _st_todos else "轨迹归档（⚠️ args 截断 220 字 ⇒ 可能少报）"
    if _st_todos:
        todos = [{"session": x.get("session"), "content": x.get("content"),
                  "status": x.get("status"), "fingerprint": _fingerprint("todo", x.get("session"), x.get("content")),
                  "first_seen": x.get("first_seen") or d, "new": bool(x.get("new"))}
                 for x in _st_todos]
    todos = todos[:40]
    mod = scan_modules(root, d, lg["runs"], external=external)
    har = scan_harness(root, external=external)
    _used = tr_all.get("skills") or {}
    har["skills_used"] = _used
    har["skills_unused"] = [s for s in (har.get("skills_available") or []) if s not in _used][:40]
    ev = {
        "schema": 1, "date": d, "generated": _now_iso(), "root": str(root), "vault": str(vault),
        "activity": {"log_files": lg["n_files"], "n_runs": lg["n_runs"], "n_ops": lg["n_ops"],
                     "n_sessions_active": len(se["active"]),
                     "n_sessions_archive": se["n_archive"],
                     "n_trace_calls": tr_all["n_calls"],
                     "n_trace_sessions": len(tr)},
        "runs": {"failed": lg["failed"][:LINE_CAP], "unfinished": lg["unfinished"][:LINE_CAP],
                 "n_failed": lg["n_failed"], "n_unfinished": lg["n_unfinished"],
                 "failed_by": lg["failed_by"], "unfinished_by": lg["unfinished_by"],
                 "by_command": dict(Counter(r.get("command") for r in lg["runs"]).most_common(15)),
                 "errors": lg["errors"][:LINE_CAP], "n_errors": lg["n_errors"]},
        "modes": per_mode,
        "sessions": {lab: {k: v for k, v in b.items() if k != "tools"}
                     for lab, b in se["buckets"].items()},
        "modes_tools": {lab: dict(b["tools"]) for lab, b in se["buckets"].items()},
        "unknown_session_ops": se["unknown_ops_sids"][:20],
        "todos_src": todos_src,
        "machine": scan_machine(root, d),
        "dev": {"git": scan_git(root, d), "system_files": dev_sys, "report_files": dev_reports,
                "workspace": scan_workspace(root, d)},
        "prod": scan_prod(root, d, vault),
        "defects": scan_defects(root, d),
        "known_anomalies": scan_known_anomalies(root),
        "improvements": ledger_open_summary(root),
        "mistakes": {
            "tool_fail": tool_fail,
            "retry": [{"tool": x[0], "args_head": x[1], "n": x[2]} for x in (tr_all["retry"] or [])],
            "corrections": corrections,
            "notes": [
                "口径：`tool_fail` 来自操作台账（**只覆盖 ptc 来源**）；`retry` 来自轨迹"
                "（同一调用**完整参数一致** ≥3 次；`read` 类命中 = 反复读同一文件 ⇒ 提示缓存/常驻上下文）",
                "`corrections` 是**启发式**（按 `CORRECTION_RULES` 九族命中 + 已剔除 system-reminder 注入块"
                " + 已跳过队友回传/后台通知块）—— 只代表「值得人工看一眼」，"
                "不等于真是错；`kind` = 命中族（没听懂/追问机制/问内部概念/口径纠正/要更细/补条件/收口/"
                "否定不满/读数不自洽）；`new=false` 表示该句之前已报过",
                "轨迹**不带结果文本** ⇒ 「工具调用本身失败」只在台账覆盖的会话里可见，轨迹侧只能靠「反复重试」间接反映",
            ],
        },
        "todos": todos,
        "modules": mod,
        "harness": har,
        "scale": {"level": None},          # 由 classify_scale 在下面填（它要读整个 ev 的读数）
        "gaps": [
            "实盘成交/持仓台账（apps\\live\\data\\live.duckdb）**不在本证据包内** —— 属生产模式自证范围（本脚本不读个人台账）",
            "会话正文**只用于抽纠正信号**（启发式），正文原文仍在 dsh_sessions\\对话\\",
            "操作台账 `op.*` **只覆盖 ptc 来源**（批量调用风格的会话）：2026-10-14 实测当天 192 条全部来自生产会话，"
            "开发会话是 0 条 ⇒ 开发侧读数以**轨迹调用**（全量、无结果文本）为准；要结果文本用 `日志.py grep` / `回看.py list`",
            "外部访问（网页/搜索）只以工具调用的摘要形态出现",
            "工作区只统计**一层**任务目录（更深层用 回看.py list 查）",
            "skill 调用只见「调了哪个」（轨迹的 `skill` 工具）—— 调了但**内容不合用**无从自动判定，需人工看对话",
        ],
    }
    ev["scale"] = classify_scale(ev)
    return ev


def _span(tmin, tmax) -> str:
    """会话时间跨度：跨天时必须带日期（只印 HH:MM 会显示成 `21:23~09:23` 这种看起来倒着走的）。"""
    if not tmin or not tmax:
        return "-"
    try:
        a = datetime.fromtimestamp(tmin / 1000, CST)
        b = datetime.fromtimestamp(tmax / 1000, CST)
    except Exception:                                                   # noqa: BLE001
        return "-"
    if a.date() != b.date():
        return "%s~%s" % (a.strftime("%m-%d %H:%M"), b.strftime("%m-%d %H:%M"))
    return "%s~%s" % (a.strftime("%H:%M"), b.strftime("%H:%M"))


def render_evidence_md(ev: dict) -> str:
    d = ev["date"]
    a = ev["activity"]
    sc = ev.get("scale") or {}
    L = ["# 复盘证据包 · %s" % d, "",
         "> 生成 %s ｜ 库根 `%s`" % (ev["generated"], ev["root"]),
         "> **本文件是事实层**（由 `scripts\\v2\\复盘.py 日报` 生成，唯一写者）；",
         "> **判断篇**由夜间复盘会话写：`报告\\复盘\\%s\\复盘.md`。" % d,
         "> 判断篇**八节模板**（老板 2026-10-14 定）：① 一句话结论与规模 ② 做了什么（开发/生产分列）"
         " ③ **我犯的错与遇到的问题**（工具误用/误读需求/返工，逐条给证据） ④ **系统模块缺陷**（要改代码的写这里）"
         " ⑤ **技能体系**（触发/执行/编排升级/新增/退役） ⑥ **模式与预设 / harness 工程**（预设调整、要不要写插件）"
         " ⑦ **遗留问题一并处置**（白天遗留 + 本次发现 → 统一进改进台账） ⑧ 未验证项与怎么验证。", "",
         "## 〇、读数", "",
         "- **规模判定：%s**（%s）—— %s" % (sc.get("level") or "?",
                                          "、".join("%s %s" % (k, v) for k, v in (sc.get("why") or {}).items()),
                                          sc.get("hint") or ""),
         "- 活动：日志文件 **%d**（扫 D-1~D+1）｜ 运行 **%d** 次 ｜ 轨迹调用 **%d** 次（**全量**，%d 段会话）"
         " ｜ 台账操作 **%d** 条（**只覆盖 ptc 来源**）｜ 当天活跃会话 **%d** 段"
         % (a["log_files"], a["n_runs"], a.get("n_trace_calls", 0), a.get("n_trace_sessions", 0),
            a["n_ops"], a["n_sessions_active"]),
         "- 运行异常：rc≠0 **%d** ｜ 未收尾 **%d** ｜ ERROR 事件 **%d**"
         % (ev["runs"]["n_failed"], ev["runs"]["n_unfinished"], ev["runs"]["n_errors"]),
         "- 操作失败：%s" % ("、".join("%s %d/%d" % (k, v["fail"], v["n"])
                                       for k, v in sorted(ev["modes"].items())) or "无"),
         "- 错误面：工具失败 **%d** ｜ 反复重试 **%d** 组 ｜ 用户纠正信号 **%d**（新 %d）｜ 未完成 todo **%d**"
         % (len((ev.get("mistakes") or {}).get("tool_fail") or []),
            len((ev.get("mistakes") or {}).get("retry") or []),
            len((ev.get("mistakes") or {}).get("corrections") or []),
            sum(1 for x in ((ev.get("mistakes") or {}).get("corrections") or []) if x.get("new")),
            len(ev.get("todos") or [])),
         "- 改进台账：未闭环 **%d**（逾期 %d）／ 已闭环 %d ／ 不做 %d"
         % (ev["improvements"]["n_open"], len(ev["improvements"]["overdue"]),
            ev["improvements"]["n_done"], ev["improvements"]["n_dropped"]),
         "", "## 一、会话与操作（按模式）", ""]
    rows = []
    for lab, b in sorted(ev["sessions"].items()):
        op = ev["modes"].get(lab, {})
        tools = "、".join("%s×%d" % (k, v) for k, v in list((op.get("call_tools") or {}).items())[:3])
        rows.append([lab, str(len(b["sessions"])), str(b["subagent"]), str(b["n_user"]),
                     str(b.get("n_calls", 0)), str(op.get("n", 0)), str(op.get("fail", 0)), tools])
    for lab, op in sorted(ev["modes"].items()):
        if lab not in ev["sessions"]:
            tools = "、".join("%s×%d" % (k, v) for k, v in list((op.get("call_tools") or {}).items())[:3])
            rows.append([lab, "0", "0", "0", str(op.get("n_calls", 0)), str(op.get("n", 0)),
                         str(op.get("fail", 0)), tools])
    L.append(_table([("模式", False), ("会话", True), ("其中子代理", True), ("用户轮", True),
                     ("轨迹调用", True), ("台账操作", True), ("失败", True), ("主要工具", False)],
                    rows) if rows else "（无活动）")
    if ev.get("unknown_session_ops"):
        L += ["", "> ⚠️ 有操作来自**未归档会话**（回看 ingest 每 30 分钟一轮，当天新会话可能还没归档）：%s"
              % "、".join(ev["unknown_session_ops"][:8])]
    L += ["", "### 会话清单", ""]
    for lab, b in sorted(ev["sessions"].items()):
        for s in b["sessions"][:12]:
            tools = "、".join("%s×%d" % (k, v) for k, v in (s.get("calls_tools") or [])[:4])
            L.append("- **%s** %s ｜ %s ｜ %s ｜ 轮 %s ／ 轨迹 %s%s%s"
                     % (s["id"][:8], lab, _span(s["tmin"], s["tmax"]), s["title"],
                        s["n_user"], s.get("calls", 0),
                        (" ／ " + tools) if tools else "",
                        "（子代理）" if s["origin"] != "main" else ""))
    L += ["", "## 二、运行账本（rc≠0 / 未收尾 / ERROR）", ""]
    if ev["runs"]["failed"]:
        L.append("**rc≠0 按命令 × rc**（**全量 %d 条**；rc=1 业务失败 / rc=2 bad_args·用法错 / rc=3 内部错误）"
                 % ev["runs"]["n_failed"])
        L.append(_table([("命令", False), ("rc", True), ("次数", True)],
                        [[str(x[0]), str(x[1]), str(x[2])] for x in ev["runs"]["failed_by"]]))
        L += ["", "**明细**（共 %d 条，列前 %d）" % (ev["runs"]["n_failed"], LINE_CAP)]
        L.append(_table([("run_id", False), ("命令", False), ("起始", False), ("rc", True), ("耗时ms", True)],
                        [[r.get("run_id", ""), r.get("command"), (r.get("start") or "")[11:19],
                          str(r.get("rc")), str(r.get("ms") or "-")] for r in ev["runs"]["failed"]]))
    else:
        L.append("**rc≠0**：无 ✓")
    if ev["runs"]["unfinished"]:
        L += ["", "**未收尾**（全量 %d 条 —— 崩溃/被 kill/漏 done；按命令：%s）"
              % (ev["runs"]["n_unfinished"],
                 "、".join("%s×%d" % (x[0], x[1]) for x in ev["runs"]["unfinished_by"]) or "-"),
              "`日志.py tail <run_id>` 看末条",
              _table([("run_id", False), ("命令", False), ("起始", False), ("文件", False)],
                     [[r.get("run_id", ""), r.get("command"), (r.get("start") or "")[11:19],
                       (r.get("file") or "").split("/")[-1]] for r in ev["runs"]["unfinished"]])]
    else:
        L += ["", "**未收尾**：无 ✓"]
    if ev["runs"]["errors"]:
        L += ["", "**ERROR/CRITICAL 事件**（%d 条，列前 %d）" % (ev["runs"]["n_errors"], LINE_CAP)]
        for e in ev["runs"]["errors"][:12]:
            L.append("- `%s` %s ｜ %s" % (e["logger"], (e["ts"] or "")[11:19], e["msg"]))
    L += ["", "## 三、机械层（Windows 计划任务台账）", ""]
    if ev["machine"]:
        L.append(_table([("phase", False), ("结论", False), ("耗时s", True), ("步数", True),
                         ("失败步", False), ("台账文件", False)],
                        [[m.get("phase") or "-", m.get("verdict"), str(m.get("elapsed_s") or "-"),
                          str(m.get("n_steps") or "-"),
                          ",".join(map(str, m.get("failed") or [])) or "-",
                          ("(busy) " if m.get("busy") else "") + str(m.get("file"))]
                         for m in ev["machine"]]))
    else:
        L.append("（当天无机械台账 —— 也许是非交易日/机器没开）")
    L += ["", "## 四、开发侧（改了什么）", ""]
    g = ev["dev"]["git"]
    if g.get("available"):
        if g["commits"]:
            L.append("**git 提交**（%d 条）" % len(g["commits"]))
            for c in g["commits"][:20]:
                L.append("- `%s` %s %s" % (c["hash"], c["time"], c["subject"]))
        else:
            L.append("**git 提交**：当天无提交")
    else:
        L.append("**git 提交**：不可用（%s）" % g.get("reason"))
    if ev["dev"]["system_files"]:
        L += ["", "**系统本体被写入的文件**（来自会话轨迹/台账的 write·edit；%d 个）"
              % len(ev["dev"]["system_files"])]
        for p in ev["dev"]["system_files"][:40]:
            L.append("- `%s`" % p)
    else:
        L += ["", "**系统本体被写入的文件**：无（当天没改系统？）"]
    if ev["dev"].get("report_files"):
        L += ["", "**开发侧写入的报告类文件**：%d 个（如审查报告）" % len(ev["dev"]["report_files"])]
        for p in ev["dev"]["report_files"][:15]:
            L.append("- `%s`" % p)
    L += ["", "### 工作区留痕（当天有改动）", ""]
    if ev["dev"]["workspace"]:
        L.append(_table([("任务目录", False), ("当天文件", True), ("缺陷单", False)],
                        [[w["task"], str(w["files_today"]), ",".join(w["defect"]) or "-"]
                         for w in ev["dev"]["workspace"]]))
    else:
        L.append("（无）")
    L += ["", "## 五、生产侧（产出了什么）", ""]
    p = ev["prod"]
    # 🔴 2026-10-30（IMP-20261016-24）：先给**一句总账**，再给分项 —— 「服务产出 = 0」必须是
    #    显式行。理由：2026-10-16 那轮复盘里，生产侧整天没有操作单/建议台账，而证据包只逐项写
    #    "当天无"，读者（和下一轮的我）会当成"没什么可看的"跳过 ⇒ 服务面为零这件事**没人报警**。
    L.append(_prod_summary_line(p))
    for key, name in (("backtests", "回测产物 `报告\\回测\\`"), ("alpha_runs", "因子 run `报告\\因子\\`")):
        if p[key]:
            L.append("**%s**：%s" % (name, "、".join("%s（%d 文件）" % (x["dir"], x["files_today"])
                                                   for x in p[key][:10])))
        else:
            L.append("**%s**：当天无" % name)
    if p.get("fixtures"):
        # 夹具产物单独一栏：它们**不是**生产产出（IMP-20261016-23），但仍要可见 ——
        # 否则「报告\回测 里有东西」这件事会从读数里整段消失，下一个人又要重新怀疑一次。
        L.append("**（夹具产物，不算生产产出）**：" + "、".join(
            "%s（%d 文件）" % (x["dir"], x["files_today"]) for x in p["fixtures"][:10]))
    if p["live_orders"]:
        L.append("**实盘操作单**：" + "、".join("`%s`" % x for x in p["live_orders"][:10]))
    else:
        L.append("**实盘操作单**：当天无（`apps\\live\\data\\reports\\<账本>\\<日期>\\操作单.json`）")
    if p["kb_advice"]:
        L.append("**知识库建议台账**：%d 条 —— %s" % (len(p["kb_advice"]),
                 "、".join(x["file"] for x in p["kb_advice"][:10])))
    else:
        L.append("**知识库建议台账**：当天无")
    L += ["", "## 六、我犯的错 / 遇到的问题（**老板 2026-10-14 明确要求的重点**）", ""]
    mk = ev.get("mistakes") or {}
    retry = mk.get("retry") or []
    corr = mk.get("corrections") or []
    tf = mk.get("tool_fail") or []
    L.append("- 工具调用失败（台账口径，**只覆盖 ptc 来源**）：**%d** 条%s"
             % (len(tf), "" if tf else " ✓"))
    for x in tf[:12]:
        L.append("    - `%s` %s ｜ %s" % (x["tool"], x["when"], (x["what"] or "")[:110]))
    L.append("- **反复重试/反复读同一处**（同一调用**完整参数一致** ≥3 次 ⇒ 返工、卡住，或**该固化成"
             "脚本·技能·插件**）：**%d** 组" % len(retry))
    for x in retry[:12]:
        L.append("    - `%s`×%d ｜ %s" % (x["tool"], x["n"], (x["args_head"] or "")[:110]))
    L.append("- **用户纠正信号**（启发式；新 %d / 共 %d）—— 逐条人工确认，别当成结论："
             % (sum(1 for x in corr if x.get("new")), len(corr)))
    if corr:
        _by: dict = {}
        for x in corr:
            _by[x.get("kind") or "?"] = _by.get(x.get("kind") or "?", 0) + 1
        L.append("    - 按族：%s" % "、".join("%s %d" % (k, v)
                                          for k, v in sorted(_by.items(), key=lambda kv: -kv[1])))
    for x in corr[:12]:
        L.append("    - %s%s【%s】 ｜ %s" % ("🆕 " if x.get("new") else "", x["session"],
                                          x.get("kind") or "?", (x["excerpt"] or "")[:130]))
    for n in (mk.get("notes") or []):
        L.append("")
        L.append("> ⚠️ " + n)
    L += ["", "## 七、白天没做完的事（遗留项）", ""]
    td = ev.get("todos") or []
    _src = ev.get("todos_src") or "?"
    L.append("> 来源：**%s**" % _src)
    if td:
        L.append("**未完成 todo %d 条**（取每段会话**最后一次** todo_write 的状态；`new=false` = 之前已报过）" % len(td))
        L.append("> 截断：显示 %d / 共 %d（`todos[:40]`）" % (min(len(td), 20), len(td)))
        L.append(_table([("会话", False), ("状态", False), ("新", False), ("内容", False)],
                        [[x["session"], x["status"], "🆕" if x.get("new") else "", (x["content"] or "")[:70]]
                         for x in td[:20]]))
    elif "原始会话流" in _src:
        L.append("**未完成 todo**：当天没有未完成的 `todo_write` 条目（来源=原始会话流，未截断）")
    else:
        # 🔴 不许印"无 ✓"：轨迹通道 args 被截断到 220 字 ⇒ 读不到 ≠ 没有（2026-10-17 实测截断率 12/12）
        L.append("**未完成 todo：读不到**（⚠️ 不是「没有」）—— 轨迹通道的 `todo_write` 参数被截断到 "
                 "220 字，json 解析必失败。修法：先跑 `%PY% scripts\\v2\\复盘.py 会话收尾 --date <D>`"
                 "（它走**原始会话流**，未截断），再重跑本证据包。")
    L += ["", "## 八、模块级健康（系统各块）", ""]
    mod = ev.get("modules") or {}
    st = mod.get("status")
    if st and st.get("sections"):
        bad = [s for s in st["sections"] if (s.get("status") or "") != "ok"]
        L.append("`md_tools status`（基准日 %s）：**%d 节，非 ok %d 节**"
                 % (st.get("basis"), len(st["sections"]), len(bad)))
        L.append(_table([("节", False), ("状态", False), ("最新", False), ("说明", False)],
                        [[s.get("name"), s.get("status"), str(s.get("latest") or "-"),
                          (s.get("note") or "")[:60]] for s in st["sections"]]))
    else:
        L.append("`md_tools status`：**未取得**（%s）" % ((st or {}).get("error") or "未跑"))
    gate = mod.get("gate") or {}
    L.append("")
    L.append("**当天质检/门禁类命令**：共 %d 次运行；**报红的域**：%s"
             % (gate.get("n_runs", 0),
                "、".join("%s×%d" % (k, n) for k, n, _t in (gate.get("red") or [])[:12]) or "无 ✓"))
    L += ["", "## 九、技能与 harness（触发面 / 预设 / 插件）", ""]
    har = ev.get("harness") or {}
    used = har.get("skills_used") or {}
    avail = har.get("skills_available") or []
    L.append("- **技能调用**（轨迹里的 `skill` 工具）：%s"
             % ("、".join("%s×%d" % (k, v) for k, v in sorted(used.items(), key=lambda x: -x[1])) or "当天没调任何技能"))
    L.append("- 在册技能 **%d** 个；当天**未触发** %d 个（不代表有问题 —— 但连续多天未触发就该考虑退役/合并）：%s"
             % (len(avail), len(har.get("skills_unused") or []),
                "、".join((har.get("skills_unused") or [])[:18])))
    pc = har.get("preset_check")
    if pc and pc.get("facts"):
        f = pc["facts"]
        L.append("- **预设体检** rc=%s ｜ problems=%s ｜ dev %s 行/persona %s 字；prod %s 行/persona %s 字；patch %s B"
                 % (pc.get("rc"), pc.get("problems") or "无",
                    (f.get("preset:dev") or {}).get("rows"), (f.get("preset:dev") or {}).get("persona_chars"),
                    (f.get("preset:prod") or {}).get("rows"), (f.get("preset:prod") or {}).get("persona_chars"),
                    f.get("bytes:cordis.patch.yml")))
    else:
        L.append("- **预设体检**：未取得（%s）" % ((pc or {}).get("error") or "未跑"))
    if har.get("profile_bundles") is not None:
        L.append("- profile 声明的 bundles（%d）：%s"
                 % (len(har["profile_bundles"]), "、".join(har["profile_bundles"])))
    pt = har.get("patch")
    if pt:
        L.append("- 预设源码指纹：`%s` %s B ｜ sha1[:12]=%s ｜ mtime %s"
                 % (pt.get("path"), pt.get("bytes"), pt.get("sha1_12"), pt.get("mtime_day")))
    L += ["", "## 十、缺陷单（生产 → 开发的输入）", ""]
    if ev["defects"]:
        for x in ev["defects"][:20]:
            L.append("- %s `%s` ｜ %s" % ("🆕" if x["on_day"] else "  ", x["path"], x["title"]))
    else:
        L.append("（近 30 天无缺陷单）")
    L += ["", "## 十一、已知异常登记（**已见过**，别当新缺陷重复报）", ""]
    if ev["known_anomalies"]:
        for x in ev["known_anomalies"]:
            L.append("- `%s` [%s] %s（判据：%s）" % (x["id"], x["status"], x["what"], x["judge"]))
    else:
        L.append("（空）")
    L += ["", "## 十二、改进台账（闭环检查）", ""]
    imp = ev["improvements"]
    if imp["open"]:
        L.append("**未闭环 %d 条**（逾期 ≥%d 天：%d）" % (imp["n_open"], OVERDUE_DAYS, len(imp["overdue"])))
        L.append(_table([("id", False), ("登记", False), ("模式", False), ("严重度", False), ("标题", False)],
                        [[x.get("id"), x.get("date"), x.get("mode"), x.get("severity") or "-",
                          (x.get("title") or "")[:60]] for x in imp["open"][:20]]))
    else:
        L.append("**未闭环**：无 ✓")
    if imp["bad"]:
        L.append("")
        L.append("🔴 **台账结构问题**（体检会判红）：" + "；".join(imp["bad"][:5]))
    L += ["", "## 十三、本证据包看不到的（诚实边界）", ""]
    for x in ev["gaps"]:
        L.append("- " + x)
    return "\n".join(L) + "\n"


def write_evidence(root: Path, ev: dict) -> tuple:
    day_dir = root / REPORT_SUB / ev["date"]
    day_dir.mkdir(parents=True, exist_ok=True)
    jp, mp = day_dir / "证据.json", day_dir / "证据.md"
    jp.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
    mp.write_text(render_evidence_md(ev), encoding="utf-8")
    return jp, mp


# ---------------------------------------------------------------- ⑦ 子命令
# ---------------------------------------------------------------- 对话索引（2026-10-16）
# 🔴 老板 2026-10-16 定：复盘**第一步是读一遍当天的对话**，然后由会话自己判断"派谁、审什么"。
#    ⇒ 机械层要保证"对话读得到、读了有痕"：把当天会话清单落成 `报告\复盘\<D>\对话索引.md`，
#    判据（复盘域）断言它存在且非空 —— 否则"读了没有"就无从判定（自动化会静默腐烂）。
def _sid8(s) -> str:
    """会话 id 的短标识：`session-<uuid>` 取 uuid 段前 8（首版直接 [:8] ⇒ 整列都是 `session-`，零信息量）。"""
    raw = str((s or {}).get("id") or "")
    if raw.startswith("session-"):
        raw = raw[len("session-"):]
    return (raw[:8] or "-")


def _first_task_line(s) -> str:
    """取「第一条真人/Lead 写的任务句」—— 跳过 `<system-reminder>` 注入块。

    首版直接拿 first_user ⇒ 子代理那几行的首条消息全是 `You are teammate "..."`，
    看不出"被派去干什么"（真正有价值的任务书在注入块之后）。
    """
    txt = str((s or {}).get("first_user") or "")
    if "</system-reminder>" in txt:
        txt = txt.split("</system-reminder>", 1)[1]
    keep = []
    for line in txt.splitlines():
        t = line.strip()
        if not t or t.startswith("<system-reminder") or t.startswith("</system-reminder"):
            continue
        if t.startswith("You are teammate") or t.startswith("You are an AI agent"):
            continue
        keep.append(t)
    out = " ".join(" ".join(keep).split()).replace("|", "/")
    if not out:
        out = " ".join(str((s or {}).get("title") or "").split()).replace("|", "/")
    return out[:70] or "(无真人任务句)"


def write_dialog_index(root: Path, d: str, days_back: int = 3) -> Path | None:
    r"""当天会话清单 → `报告\复盘\<D>\对话索引.md`（取不到就返回 None，不阻断证据包）。

    ⚠️ `回看.py sessions --json` 的 `createdAt` 是 **epoch 毫秒**（实测 1792131855882），
    不是 ISO 串 —— 首版按 `str(...)[:10]` 过滤 ⇒ **恒空**，索引写成"当天没有会话归档"的假象
    （判据同时把它标红 ⇒ 假绿没发生，但功能是错的）。本版按本地时间换算。
    """
    try:
        from datetime import datetime as _dt
        # 🔴 `--limit 0` = **不要截断**（2026-11-15 修，DEF-20261115-02 连带项）：
        #    `回看.py sessions` 的 `--limit` 缺省 40，而 `--days 3` 的命中量实测 **84 段**
        #    （2026-11-15 读数：窗口内新建 61 + 续用 23）⇒ 不显式传 0 时，本函数拿到的
        #    只是"最近活动的 40 段"，其余 44 段**静默消失**在第二级（区间重叠）筛选之前。
        #    这也是同族缺陷：第一级按 createdAt 砍（已修）、第二级按区间留（口径对的），
        #    中间还夹着一个**默认 limit** 的隐形截断。
        r = subprocess.run([sys.executable, str(root / "scripts" / "v2" / "回看.py"),
                            "sessions", "--days", str(days_back), "--limit", "0", "--json"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=300, cwd=str(root))
        doc = json.loads((r.stdout or "").strip().splitlines()[-1])
        raw = ((doc.get("data") or {}).get("sessions") or [])
    except Exception:                                                # noqa: BLE001
        return None

    def _ms(s):
        try:
            return int(s.get("createdAt"))
        except Exception:                                            # noqa: BLE001
            return 0

    def _day(s):
        try:
            return _dt.fromtimestamp(_ms(s) / 1000.0).strftime("%Y-%m-%d")
        except Exception:                                            # noqa: BLE001
            return ""

    # ⚠️ **口径 = 区间重叠，不是"创建日 == D"**（2026-10-17 修）。
    #    起因（红队评审实测）：`61605b17` 创建于 10-16 21:21、10-17 02:45~15:40 一直在干活，
    #    但按 createdAt 过滤 ⇒ **它在 10-17 的索引里出现 0 次** ⇒ 复盘"读当天会话"看不见它，
    #    而它恰恰是跨零点长会话（夜里的活最没有别的痕迹）。与 `scan_sessions` 同口径：
    #    `tmin < 次日 00:00 and tmax >= 当日 00:00`。`tmin/tmax` 缺省 0 时按"未知"保守纳入。
    lo, hi = _day_bounds(d)
    lo_ms, hi_ms = lo.timestamp() * 1000, hi.timestamp() * 1000

    def _span_ms(s):
        try:
            return int(s.get("tmin") or 0), int(s.get("tmax") or 0)
        except Exception:                                            # noqa: BLE001
            return 0, 0

    def _hit(s):
        a, b = _span_ms(s)
        if not a and not b:
            return _day(s) == d                     # 两段都缺 ⇒ 退回创建日
        if not b:
            b = a
        if not a:
            a = b
        return a < hi_ms and b >= lo_ms

    rows = [s for s in raw if _hit(s)]
    out = root / "报告" / "复盘" / d / "对话索引.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    L = ["# 对话索引 · %s（复盘第一步：先读这里，再自己判断派谁 / 审什么）" % d, "",
         "> 来源 = `回看.py sessions --days %d --json`；**筛选口径 = 会话区间与 %s 有重叠**"
         "（不是「创建日 == 当天」）—— 跨零点长会话因此不会被漏掉。" % (days_back, d),
         "> 读法：按本表挑重点（模式 / 用户轮 / 底层调用 / 首条用户消息），"
         "再 `%PY% scripts\\v2\\回看.py show <sid> --head N` 或直接读 `dsh_sessions\\对话\\<sid>.md`；"
         "**>200 KB 要分段读**（别把整段对话灌进上下文）。", ""]
    if not rows:
        L += ["**当天没有会话归档**（机器没开 / 会话未落档）⇒ 复盘只能依据证据包与机械层台账。", ""]
    else:
        L += ["| # | 时间 | sid | 模式 | 用户轮 | 助手轮 | 底层调用 | 父会话 | 首条用户消息 |",
              "|--|--|--|--|--|--|--|--|--|"]
        for i, s in enumerate(sorted(rows, key=_ms), 1):
            try:
                t = _dt.fromtimestamp(_ms(s) / 1000.0).strftime("%H:%M")
            except Exception:                                        # noqa: BLE001
                t = "-"
            msg = _first_task_line(s)
            L.append("| %d | %s | `%s` | %s | %s | %s | %s | %s | %s |" % (
                i, t, _sid8(s), s.get("preset") or "-", s.get("n_user"),
                s.get("n_asst"), s.get("n_call"),
                _sid8({"id": s.get("parentSession")}), msg))
        n_dev = sum(1 for s in rows if str(s.get("preset")) == "dev")
        L += ["", "**合计 %d 段**（dev %d / prod %d / 其他 %d）—— 开发与生产的**执行效果**要分开看。"
              % (len(rows), n_dev, sum(1 for s in rows if str(s.get("preset")) == "prod"),
                 len(rows) - n_dev - sum(1 for s in rows if str(s.get("preset")) == "prod")), ""]
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out


def check_dialog_index(root: Path, activity_days: list, now: datetime | None = None) -> list:
    """最新有活动日必须有**非空**对话索引 ⇒ 否则 FAIL（判据本身可判红：删/清空该文件即可）。

    ⚠️ 与 `check_freshness` 同一条「未到出片时点」规则（`DEF-20261101-03`）：`对话索引.md` 是
    `复盘.py 日报` 的产物，由 D+1 03:00 那轮生成 ⇒ 之前判它缺就是**提前判缺**。
    """
    if not activity_days:
        return []
    p = root / "报告" / "复盘" / activity_days[0] / "对话索引.md"
    if not p.is_file():
        if review_pending(activity_days[0], now):
            return []
        return ["缺 `对话索引.md`（复盘第一步「读当天对话」没有留痕）：%s ⇒ 跑 `复盘.py 日报 --date %s`"
                % (p, activity_days[0])]
    body = p.read_text(encoding="utf-8", errors="replace").strip()
    if len(body) < 200:
        return ["`对话索引.md` 内容过短（<200 字符）⇒ 疑似空壳：%s" % p]
    if "`session-`" in body:
        return ["`对话索引.md` 出现**无信息 sid**（`session-`）⇒ sid 取值写错（`session-<uuid>` 要取 uuid 段）：%s" % p]
    return []


READ_HEAD = ("会话阅读", "会话阅读与引用", "读了哪些会话")


def check_reading(root: Path, activity_days: list) -> list:
    r"""判断篇必须有「会话阅读」节 + 引用真 sid（2026-10-17 老板令：**不读原文 = 这轮没做完**）。

    🔴 起因：2026-10-17 03:00 复盘会话**只读了对话索引、没读任何原文** —— 索引只有「首条用户消息
    70 字 + 轮数」，而用户纠正与我们犯的错都**藏在对话中段**。老板原话：「你不读有个屁用啊」
    「自动化任务提示词，这个才是保证你以后不会犯错的」。
    ⇒ 判据是**事实面**（数得出 sid）：缺节或零 sid 判红；引用 <3 段给 WARN。
    """
    if not activity_days:
        return []
    p = root / "报告" / "复盘" / activity_days[0] / "复盘.md"
    if not p.is_file():
        return []
    body = p.read_text(encoding="utf-8", errors="replace")
    if not any(h in body for h in READ_HEAD):
        return ["判断篇缺「**会话阅读**」节（读原文的留痕）⇒ 本轮等于没读会话：%s" % p]
    seg = body.split("会话阅读", 1)[1][:8000]
    if not set(re.findall(r"\b[0-9a-f]{8}\b", seg)):
        return ["「会话阅读」节没引用任何 sid（8 位十六进制会话 id）⇒ 证明不了读了哪几段：%s" % p]
    return []


def read_reading_warn(root: Path, activity_days: list) -> list:
    """引用 <3 段 ⇒ WARN（大型日至少读 3 段：用户轮最多的 2 段 + 含用户纠正的段）。"""
    if not activity_days:
        return []
    p = root / "报告" / "复盘" / activity_days[0] / "复盘.md"
    if not p.is_file():
        return []
    body = p.read_text(encoding="utf-8", errors="replace")
    if "会话阅读" not in body:
        return []
    n = len(set(re.findall(r"\b[0-9a-f]{8}\b", body.split("会话阅读", 1)[1][:8000])))
    if n < 3:
        return ["「会话阅读」只引用了 %d 段会话（大型日建议 ≥3）" % n]
    return []


def cmd_日报(root: Path, a) -> int:
    d = getattr(a, "date", "") or (_today() - timedelta(days=1)).isoformat()
    if not DAY_RE.match(d):
        print("bad_args: --date 必须是 YYYY-MM-DD（实得 %r）" % d, file=sys.stderr)
        if getattr(a, "json", False):
            _env("复盘 日报", False, {}, code="bad_args", msg="--date 格式错")
        return 2
    seen_doc = _seen_load(root)
    ev = build_evidence(root, d, Path(getattr(a, "vault", DEFAULT_VAULT)),
                        external=not getattr(a, "no_external", False), seen=seen_doc)
    # ⚠️ 先判"这天有没有活动"，**再**决定落不落盘：空日不落证据文件
    #    （否则会给 freshness 判据留下一份"有证据、没判断"的空壳，把判据搞脏）
    if ev["activity"]["n_ops"] == 0 and ev["activity"]["n_runs"] == 0:
        print("rejected: %s 没有任何活动记录（logs\\%s 无内容）—— 确认日期/机器是否开着" % (d, d),
              file=sys.stderr)
        if getattr(a, "json", False):
            _env("复盘 日报", False, ev, code="rejected", msg="该日无活动记录")
        return 1
    if not getattr(a, "no_write", False):
        jp, mp = write_evidence(root, ev)
        ip = write_dialog_index(root, d)
        # ⚠️ 只有**真落盘**时才推进"已报过"水位：干跑不许推进（同 回看.py 的教训：
        #    `--dry-run` 忘了传 ⇒ 13,323 条操作被永久跳过）
        _seen_save(root, seen_doc)
    else:
        jp = mp = Path("(no-write)")
    if not getattr(a, "json", False):
        print(render_evidence_md(ev))
        print("证据包已落盘：")
        print("  机器：%s" % jp)
        print("  人读：%s" % mp)
    else:
        _env("复盘 日报", True, {"date": d, "evidence_json": str(jp), "evidence_md": str(mp),
                                 "scale": (ev.get("scale") or {}).get("level"),
                                 "activity": ev["activity"], "improvements": {
                                     "n_open": ev["improvements"]["n_open"],
                                     "overdue": ev["improvements"]["overdue"]},
                                 "mistakes": {"tool_fail": len((ev.get("mistakes") or {}).get("tool_fail") or []),
                                              "retry": len((ev.get("mistakes") or {}).get("retry") or []),
                                              "corrections": len((ev.get("mistakes") or {}).get("corrections") or [])},
                                 "todos_open": len(ev.get("todos") or [])})
    return 0


def _next_id(items: list, d: str) -> str:
    n = 0
    for x in items:
        m = re.match(r"^IMP-(\d{8})-(\d+)$", str(x.get("id") or ""))
        if m and m.group(1) == d.replace("-", ""):
            n = max(n, int(m.group(2)))
    return "IMP-%s-%02d" % (d.replace("-", ""), n + 1)


def cmd_台账(root: Path, a) -> int:
    items, bad = ledger_load(root)
    act = getattr(a, "action", "") or ""
    if act == "add":
        miss = [k for k, v in (("title", a.title), ("action", a.action_txt), ("accept", a.accept))
                if not str(v or "").strip()]
        if miss or a.mode not in ("dev", "prod", "both"):
            msg = ("缺必填：" + ",".join(miss)) if miss else "mode 必须是 dev|prod|both"
            print("bad_args: %s" % msg, file=sys.stderr)
            if getattr(a, "json", False):
                _env("复盘 台账 add", False, {}, code="bad_args", msg=msg)
            return 2
        d = getattr(a, "date", "") or _today().isoformat()
        if not DAY_RE.match(d):
            print("bad_args: --date 必须是 YYYY-MM-DD", file=sys.stderr)
            return 2
        sev = getattr(a, "severity", "") or "mid"
        if sev not in ("high", "mid", "low"):
            print("bad_args: --severity 必须是 high|mid|low", file=sys.stderr)
            return 2
        kind = (getattr(a, "kind", "") or "track").strip()
        if kind not in ("approved", "track"):
            print("bad_args: --kind 必须是 approved（老板已批/已下达，**要求当天清**）| track（长期跟踪）",
                  file=sys.stderr)
            return 2
        rec = {"id": _next_id(items, d), "created": _now_iso(), "date": d, "mode": a.mode,
               "severity": sev, "kind": kind, "title": a.title.strip(),
               "evidence": (getattr(a, "evidence", "") or "").strip(),
               "action": a.action_txt.strip(), "accept": a.accept.strip(),
               "ref": (getattr(a, "ref", "") or "").strip(),
               # 🔵 2026-10-28（IMP-20261027-04）：每条**带复核日**（缺省 = 登记日 +14 天）。
               #    原本 track 只有"登记日"，`audit` 只报"多少条 >14 天"，**不逼人表态** ⇒
               #    实测 121 条 open 里 93 条 >3 天、停滞面 77%，台账变成"丢进去就不再被追问"的垃圾场。
               #    带复核日之后：到期就必须表态（做 / block / drop），并且是**逐条**的（无批量通道）。
               "review_by": _review_by_of(a, d),
               "status": "open", "note": "", "closed": ""}
        items.append(rec)
        ledger_save(root, items)
        ledger_render(root, items)
        if getattr(a, "json", False):
            _env("复盘 台账 add", True, rec)
        else:
            print("已登记改进项 %s（%s / %s / %s）" % (rec["id"], rec["mode"], rec["severity"], kind))
            print("  标题：%s" % rec["title"])
            print("  验收：%s" % rec["accept"])
            if kind == "approved":
                print("  ⚠️ kind=approved ⇒ **当天必须清**（跨天即判红；卡外部就 `台账 block --why '理由 + 触发条件'`）")
        return 0
    if act == "review":
        # 🔵 2026-11-06 新增（本轮现场需求）：给 **open|blocked** 项**定/改复核日**。
        #
        # 为什么必须有这条通道（实测，不是设想）：2026-11-06 03:0x 要按分诊结论给 7 条 blocked 项补复核日，
        # 三条老路**全被拒** ——
        #   · `reaffirm` 只收 open ⇒ `rejected: 已是 blocked（对已关项复核没有意义）`（rc=1）
        #   · `block` 根本不接受 review_by（它只写状态 + note）
        #   · `drop`/`close` 只收 open，且都会**改状态**（用它们"补日期"= 篡改结论）
        # 结果只剩"手改 改进台账.jsonl"一条路 ⇒ 绕过唯一写者（连 `ledger_save` 的并发合并也绕过，
        # 见自检 ㉕）⇒ 这就是"没有合规通道"的标准形态：**逼着人违规**。
        #
        # 口径（与 `reaffirm` 对齐，但不产生"顺延"语义、不计 reaffirm_n）：
        #   · 只收 `open` / `blocked`；`done` / `dropped` 判 rejected（已终态，翻案请新登记一条）；
        #   · `--review-by` **必须晚于今天**（就地归零 = 变相 drop，那种意图请用 drop）；
        #   · `--why` ≥10 字（否则复核日会退化成"随手挂个日期"）；
        #   · 写成功在 `note` 留痕：谁（`_whoami()`）+ 什么时候 + 原来的复核日 + 为什么。
        tid = getattr(a, "id", "") or ""
        hit = next((x for x in items if x.get("id") == tid), None)
        if hit is None:
            print("rejected: 台账里没有 id=%s" % tid, file=sys.stderr)
            if getattr(a, "json", False):
                _env("复盘 台账 review", False, {}, code="rejected", msg="id 不存在：%s" % tid)
            return 1
        st = (hit.get("status") or "open")
        if st not in ("open", "blocked"):
            print("rejected: %s 是 %s（review 只收 open|blocked；done/dropped 不许翻案，"
                  "要重来做请新登记一条）" % (tid, st), file=sys.stderr)
            if getattr(a, "json", False):
                _env("复盘 台账 review", False, {}, code="rejected", msg="状态已是 %s" % st)
            return 1
        rb = (getattr(a, "review_by", "") or "").strip()
        if not DAY_RE.match(rb):
            print("bad_args: review 必须给 --review-by（YYYY-MM-DD）", file=sys.stderr)
            return 2
        if rb <= _today().isoformat():
            print("bad_args: 新的复核日必须晚于今天（%s）—— 就地归零 = 变相 drop，"
                  "那种意图请用 `drop --why`" % _today(), file=sys.stderr)
            return 2
        why = (getattr(a, "why", "") or "").strip()
        if len(why) < 10:
            print("bad_args: review 必须给 --why（≥10 字：为什么定这个复核日、到日子该看什么）",
                  file=sys.stderr)
            return 2
        old = str(hit.get("review_by") or "")
        by = (getattr(a, "by", "") or "").strip() or _whoami()
        hit["review_by"] = rb
        hit["note"] = ("[复核日 %s 由 %s 设定] 原 %s → %s；%s"
                       % (_today().isoformat(), by, old or "(缺)", rb, why))[:400]
        ledger_save(root, items)
        ledger_render(root, items)
        if getattr(a, "json", False):
            _env("复盘 台账 review", True, hit)
        else:
            print("%s 复核日 → %s（原 %s，%s）" % (tid, rb, old or "(缺)", by))
        return 0
    if act in ("block", "kind", "reaffirm"):
        tid = getattr(a, "id", "") or ""
        hit = next((x for x in items if x.get("id") == tid), None)
        if hit is None:
            print("rejected: 台账里没有 id=%s" % tid, file=sys.stderr)
            return 1
        if act == "reaffirm":
            # 🔵 2026-10-28（IMP-20261027-04）：**复核后继续跟踪**（到期表态的第四种合法选择）。
            #    没有它，到期的人只有"升 approved / block / drop"三条路 ⇒ 会为了消 Warning 而 drop 真问题。
            #    要求：必须写理由（为什么还不能做）+ 新的复核日（缺省 +90 天），并留痕到 note。
            #    🔴 2026-10-30 加**次数上限 2**（见 track_overdue_audit 的 re2 注释）：顺延是唯一
            #    不产生动作的选项 ⇒ 不封顶就能把问题一轮轮推下去（实测 130 open / 98 条停滞 >3 天）。
            if (hit.get("status") or "open") != "open":
                print("rejected: %s 已是 %s（对已关项复核没有意义）" % (tid, hit.get("status")),
                      file=sys.stderr)
                return 1
            if int(hit.get("reaffirm_n") or 0) >= 2:
                print("rejected: %s 已顺延 %d 次 ⇒ 第 3 次必须表态为 **做**（kind approved）"
                      "或 **不做**（drop，带逐条理由）；不许再顺延"
                      % (tid, int(hit.get("reaffirm_n") or 0)), file=sys.stderr)
                return 1
            why = (getattr(a, "why", "") or "").strip()
            if len(why) < 10:
                print("bad_args: reaffirm 必须给 --why（≥10 字：为什么现在不做、下一步第一步是什么）",
                      file=sys.stderr)
                return 2
            nxt = (getattr(a, "review_by", "") or "").strip()
            if not nxt:
                nxt = (date.fromisoformat(hit.get("review_by") or _today().isoformat())
                       + timedelta(days=90)).isoformat()
            if not DAY_RE.match(nxt):
                print("bad_args: --review-by 必须是 YYYY-MM-DD", file=sys.stderr)
                return 2
            if nxt <= _today().isoformat():
                print("bad_args: 新的复核日必须晚于今天（顺延不能就地归零）", file=sys.stderr)
                return 2
            hit["review_by"] = nxt
            hit["reaffirm_n"] = int(hit.get("reaffirm_n") or 0) + 1
            hit["note"] = ("[复核#%d %s] %s" % (hit["reaffirm_n"], _today().isoformat(), why))[:400]
            ledger_save(root, items)
            ledger_render(root, items)
            if getattr(a, "json", False):
                _env("复盘 台账 reaffirm", True, hit)
            else:
                print("%s 复核 → 顺延到 %s（%s）" % (tid, nxt, why[:70]))
            return 0
        if act == "block":
            why = (getattr(a, "why", "") or "").strip()
            if not why:
                print("bad_args: block 必须给 --why（**理由 + 触发条件**，只有理由不算）", file=sys.stderr)
                return 2
            if "触发" not in why and "条件" not in why:
                print("bad_args: --why 必须写清**触发条件**（什么时候该动它），否则等于把它藏起来",
                      file=sys.stderr)
                return 2
            if hit.get("status") != "open":
                print("rejected: %s 已是 %s" % (tid, hit.get("status")), file=sys.stderr)
                return 1
            hit["status"] = "blocked"
            hit["note"] = why
            hit["closed"] = _now_iso()
            msg = "%s → blocked（%s）" % (tid, why[:70])
        else:
            k2 = (getattr(a, "to_kind", "") or "").strip()
            if k2 not in ("approved", "track"):
                print("bad_args: --kind 必须是 approved|track", file=sys.stderr)
                return 2
            hit["kind"] = k2
            msg = "%s kind → %s" % (tid, k2)
        ledger_save(root, items)
        ledger_render(root, items)
        if getattr(a, "json", False):
            _env("复盘 台账 %s" % act, True, hit)
        else:
            print(msg)
        return 0
    if act in ("close", "drop", "reopen"):
        tid = getattr(a, "id", "") or ""
        hit = next((x for x in items if x.get("id") == tid), None)
        if hit is None:
            print("rejected: 台账里没有 id=%s" % tid, file=sys.stderr)
            if getattr(a, "json", False):
                _env("复盘 台账 %s" % act, False, {}, code="rejected", msg="id 不存在：%s" % tid)
            return 1
        if act != "reopen" and hit.get("status") != "open":
            print("rejected: %s 已是 %s（不许静默改写历史）" % (tid, hit.get("status")), file=sys.stderr)
            if getattr(a, "json", False):
                _env("复盘 台账 %s" % act, False, {}, code="rejected", msg="状态已是 %s" % hit.get("status"))
            return 1
        note = (getattr(a, "note", "") or "").strip()
        why = (getattr(a, "why", "") or "").strip()
        if act == "close" and not note:
            print("bad_args: close 必须给 --note（闭环证据）", file=sys.stderr)
            return 2
        if act == "drop" and not why:
            print("bad_args: drop 必须给 --why（理由）", file=sys.stderr)
            return 2
        if act == "reopen":
            # 🔵 2026-10-31：blocked 的**唯一出口**原本是"永远挂着"或 drop ⇒ 触发条件达成后
            #    只能靠人手工改 jsonl（= 绕过唯一写者）。现场：`IMP-20261030-06`（258 提交未推）
            #    的触发条件"老板点头推 / 需要交付远端"在 10-30 已达成（18011d37 真推了），
            #    而 close 拒绝非 open 项、reaffirm 也只收 open ⇒ 没有合规通道。
            #    口径：**只有 blocked 能 reopen**（dropped = 明确不做，要重来请新登记一条，不许翻案）；
            #    必须写清"达成的是哪个触发条件 + 证据"。
            if hit.get("status") != "blocked":
                print("rejected: %s 是 %s（reopen 只收 blocked；dropped 不许翻案，open 无需重开）"
                      % (tid, hit.get("status")), file=sys.stderr)
                return 1
            if len(why) < 10:
                print("bad_args: reopen 必须给 --why（≥10 字：达成的是哪个触发条件 + 证据）", file=sys.stderr)
                return 2
            hit["status"] = "open"
            hit["note"] = ("[reopen %s] %s" % (_today().isoformat(), why))[:400]
            hit.pop("closed", None)
            ledger_save(root, items)
            ledger_render(root, items)
            if getattr(a, "json", False):
                _env("复盘 台账 reopen", True, hit)
            else:
                print("%s → open（触发条件已达成：%s）" % (tid, why[:70]))
            return 0
        hit["status"] = "done" if act == "close" else "dropped"
        hit["note"] = note or why
        hit["closed"] = _now_iso()
        ledger_save(root, items)
        ledger_render(root, items)
        if getattr(a, "json", False):
            _env("复盘 台账 %s" % act, True, hit)
        else:
            print("%s → %s（%s）" % (tid, hit["status"], hit["note"][:60]))
        return 0
    if act == "audit":
        to = check_track_overdue(items, days=int(getattr(a, "days", 14) or 14))
        sev = (getattr(a, "severity", "") or "").strip()
        rows = [r for r in to["overdue"] if not sev or r["severity"] == sev]
        if getattr(a, "json", False):
            _env("复盘 台账 audit", True, {"threshold_days": to["days"], "n_track_open": to["n_track_open"],
                                          "n_overdue": to["n_overdue"], "rate": round(to["rate"], 4),
                                          "by_severity": to["by_severity"], "rows": rows,
                                          "n_past_review": to["n_past_review"],
                                          "past_review": to["past_review"][:50]})
        else:
            print("track 超期审计（阈值 >%d 天；**本命令只读数，不改台账**）" % to["days"])
            print("  open track %d 条，其中超期 **%d** 条（%.0f%%）｜high %d / mid %d / low %d"
                  % (to["n_track_open"], to["n_overdue"], to["rate"] * 100,
                     to["by_severity"]["high"], to["by_severity"]["mid"], to["by_severity"]["low"]))
            if rows:
                print(_table([("id", False), ("登记", False), ("天", False), ("严重度", False),
                              ("标题", False)],
                             [[r["id"], r["date"], r["age"], r["severity"], r["title"]]
                              for r in rows[: (getattr(a, "limit", 0) or 40)]]))
            print("  🔵 **过复核日** %d 条（每条缺省 登记日+14 天到期；到期必须表态 —— IMP-20261027-04）"
                  % to["n_past_review"])
            if to["past_review"]:
                print(_table([("id", False), ("登记", False), ("复核日", False), ("严重度", False),
                              ("标题", False)],
                             [[r["id"], r["date"], r["review_by"], r["severity"], r["title"]]
                              for r in to["past_review"][: (getattr(a, "limit", 0) or 40)]]))
            print("  逐条分类（**没有批量 drop 通道** —— 老板 2026-10-26 03:12 拍板）：")
            print("    · 要做 ⇒ `台账 kind --id <id> --kind approved`（进当日收尾清单，跨天判红）")
            print("    · 卡外部 ⇒ `台账 block --id <id> --why '理由 + 触发条件'`")
            print("    · 确实不做 ⇒ `台账 drop --id <id> --why <逐条理由>`（按条写，不许一把清）")
        return 0
    if act == "list":
        rows = [[x.get("id"), x.get("date"), x.get("mode"), x.get("severity") or "-",
                 x.get("kind") or "track", (x.get("title") or "")[:50], x.get("status")] for x in items]
        if getattr(a, "open_only", False):
            rows = [r for r in rows if r[6] in ("open", "blocked")]
        rows = rows[: (getattr(a, "limit", 0) or 40)]
        if not getattr(a, "json", False):
            print("改进台账：%s" % ledger_path(root))
            print(_table([("id", False), ("登记", False), ("模式", False), ("严重度", False),
                          ("类型", False), ("标题", False), ("状态", False)], rows) if rows else "（空）")
            if bad:
                print("⚠️ 台账结构问题：%s" % "；".join(bad[:5]))
        else:
            _env("复盘 台账 list", True, {"n": len(items), "shown": len(rows), "bad": bad, "items": items})
        return 0
    print("bad_args: 台账 需要 add|list|close|drop|block|kind", file=sys.stderr)
    return 2


# ---------------------------------------------------------------- ⑧ 体检（门禁入口）
def review_due_at(day: str) -> datetime:
    """`day` 的复盘产物**最晚应出现**的时刻 = 次日 `REVIEW_DUE_AT` + `REVIEW_DUE_GRACE_MIN`。

    唯一口径来源：`check_freshness` / `check_dialog_index` / `check_wrap` **都走这一份**
    （缺陷单 `DEF-20261101-03` 的验收 ③：三处判据共用一个 due 函数，别各写一套时点）。
    """
    d = date.fromisoformat(day) + timedelta(days=1)
    base = datetime.combine(d, _dtime(*REVIEW_DUE_AT)).replace(tzinfo=CST)
    return base + timedelta(minutes=REVIEW_DUE_GRACE_MIN)


def review_pending(day: str, now: datetime | None = None) -> bool:
    """`day` 的产物**还没到出片时点**（now < due）⇒ 缺了不算红，只登记为「待出」。

    ⚠️ 只对**前一天**生效（宽限 90 分钟跨不过一个自然日）⇒ 更早的日仍按原口径判红，
    不会把「掉了两档」洗白（自检 ⑯c 专测这条）。
    """
    return (now or datetime.now(CST)) < review_due_at(day)


def check_judge_quality(root: Path, days: int = 7) -> list:
    r"""近 `days` 天**已存在**的判断篇质量下限（`IMP-20261031-05`）→ WARN 列表。

    起因（2026-10-31 03:00 轮实测）：判据只看**最新一天**的判断篇，实测「3 天薄、6 天缺『护栏有没有变』行」
    全部看不见 ⇒ 判断篇这一层没有下限，写得再薄也全绿。老板 2026-10-15 定的「九节」是硬结构：
    ⇒ 低于 `JUDGE_MIN_SECTIONS` 节、或缺「机制迭代」（⑨ 必填）⇒ **WARN**。

    **为什么只 WARN 不判红**：散文质量硬判红会逼人写空话（同「机制迭代只 WARN」的取舍）；
    能判红的只有事实面（缺文件/缺节标题）。⚠️ 本判据**不评内容好坏**（那是人读的事）。
    """
    out = []
    for k in range(1, days + 1):
        d = (_today() - timedelta(days=k)).isoformat()
        p = root / REPORT_SUB / d / "复盘.md"
        if not p.is_file():
            continue                                    # 缺文件由 check_freshness 管，别重复报
        body = p.read_text(encoding="utf-8", errors="replace")
        n_sec = len(re.findall(r"(?m)^##\s+\S", body))
        miss = []
        if n_sec < JUDGE_MIN_SECTIONS:
            miss.append("只有 %d 节（<%d）" % (n_sec, JUDGE_MIN_SECTIONS))
        if "机制迭代" not in body:
            miss.append("缺「机制迭代」")
        if miss:
            out.append("%s 判断篇 %s ⇒ %s" % (d, "、".join(miss), p))
    return out


def check_freshness(root: Path, days: int = 3, now: datetime | None = None) -> dict:
    """**最新一个有活动的工作日**必须有判断篇（`报告\\复盘\\<D>\\复盘.md`）。

    为什么这样定口径（防假红，同 `日志质检` O1 的思路）：机器没开/没人用 ⇒ 没有 logs 目录 ⇒
    **不报**（否则长期误报会训练人忽略告警）；但只要有活动，夜间复盘就必须真的发生过。

    🔴 **2026-10-22 收严（现场：2026-10-20 整日无复盘产物）**：旧口径只对 `i == 0`（最新有活动日）
    判红、更早只 WARN ⇒ 实测掉档：10-20 有活动但 `报告\\复盘\\2026-10-20\\` **整个目录不存在**，
    而 10-21 03:00 那次补的是 10-19（上一档）⇒ 10-20 掉进两档之间的缝里，**只 WARN、永久静默**。
    更早的实例：03:00 任务 2026-10-21 那次执行在看板上记 `failed / aborted`（跑了 4h20m 才断），
    产物却是齐的 ⇒ "执行记录红"与"产物缺失"是两件事，判据只能锚**产物**。
    ⇒ 口径改为：**近 2 个有活动日**缺判断篇一律判红（下一轮还接得住上一轮的掉档）；
    第 3 天及更早只 WARN（补历史不该堵住今天）。

    🔴 **2026-11-01 加「未到出片时点」（缺陷单 `DEF-20261101-03`）**：D 的产物由 **D+1 03:00**
    的复盘轮产出 ⇒ 02:10 的质检轮判它"缺"是**提前 50 分钟判缺**（每天必红，全量档永远不绿）。
    现在：`now < review_due_at(D)` ⇒ 记进 `pending`（**不算红、不算 WARN，但要打印**），
    到点之后仍缺 ⇒ 照旧判红（自检 ⑯d/⑯g 证明它还能变红）。
    """
    today = _today()
    act, fails, warns, pending = [], [], [], []
    for k in range(1, days + 1):
        d = (today - timedelta(days=k)).isoformat()
        ld = root / "logs" / d
        if ld.is_dir() and any(f for f in ld.glob("*.jsonl") if f.stat().st_size > 0):
            act.append(d)
    act.sort(reverse=True)
    for i, d in enumerate(act):
        day_dir = root / REPORT_SUB / d
        miss = [n for n in ("复盘.md", "证据.md", "证据.json") if not (day_dir / n).is_file()]
        if not miss:
            continue
        txt = "%s 缺 %s" % (d, "、".join(miss))
        if review_pending(d, now):
            # 未到出片时点：产物**在物理上还不可能存在**。不判红也不 WARN，但必须显形（别静默）。
            pending.append("%s（产物待出：%s 03:00 任务，判红时点 %s）"
                           % (txt, review_due_at(d).date().isoformat(),
                              review_due_at(d).strftime("%H:%M")))
            continue
        # 🔴 i < 2（2026-10-22 收严，见 docstring）：近 2 个有活动日都判红。
        #    旧口径 `i == 0` ⇒ 2026-10-20 整日缺产物却只 WARN，跨两档后永久静默。
        (fails if i < 2 else warns).append(txt)
    return {"activity_days": act, "fails": fails, "warns": warns, "pending": pending}


def check_wrap(root: Path, activity_days: list, now: datetime | None = None) -> list:
    r"""有活动日必须有**非空壳**的 `会话收尾.md` ⇒ 否则 FAIL（红队评审 2026-10-17 抓的「无判据」洞）。

    为什么需要：这条自动化的中心产物就是会话收尾清单，而**在此之前没有任何判据要求它存在**
    ⇒ 链路静默空转、门禁照样全绿。判据只查**结构**（五节标题 + 分母表 + 生成时间行），
    **不查内容质量** —— 质量是判断面（人读），硬判红会逼人写空话（同「机制迭代」只 WARN 的思路）。
    能判红：删掉该文件 / 只留标题的 20 字节空壳 ⇒ 必红。

    ⚠️ 与 `check_freshness` 同一条「未到出片时点」规则（`DEF-20261101-03`）：`会话收尾.md` 也由
    D+1 03:00 那轮生成 ⇒ 之前缺文件不判红；但**文件在、内容是空壳** ⇒ 照红（那是真做坏了）。
    """
    if not activity_days:
        return []
    p = root / REPORT_SUB / activity_days[0] / "会话收尾.md"
    if not p.is_file():
        if review_pending(activity_days[0], now):
            return []
        return ["缺 `会话收尾.md`（会话收尾自动化没跑或没落盘）：%s ⇒ 跑 `复盘.py 会话收尾 --date %s`"
                % (p, activity_days[0])]
    body = p.read_text(encoding="utf-8", errors="replace")
    if len(body.strip()) < 400:
        return ["`会话收尾.md` 过短（<400 字符）⇒ 疑似空壳：%s" % p]
    need = ("〇 读数与规模", "① 待办", "② 脚本/命令/调用里的错误", "③ 技能触发面", "④ 缺陷单 open")
    miss = [x for x in need if x not in body]
    if miss:
        return ["`会话收尾.md` 缺节：%s（五节结构是判据）⇒ %s" % ("、".join(miss), p)]
    if "生成" not in body:
        return ["`会话收尾.md` 缺「生成 <时间>」行 ⇒ 无法判新鲜度：%s" % p]
    return []


#: 「投递 → 首步」的夜间档（`IMP-20261019-02` 的 E1，2026-11-05 落地）。
#: 🔴 **2026-11-16 老板拍板改判据**（红线①，老板明确表态；登记见 `.agents\docs\history\域演进与审查记录.md`）：
#:   旧口径 = 「`会话收尾` 的**执行时刻**必须落在 D+1 的 00:00–06:00」；
#:   新口径 = 「**03:00 档有没有被投递进夜间档**」+「**D+1 当天有没有把「会话收尾」跑完**」，
#:            **不再判执行时刻**（D+1 当天任意时刻跑完都算；白天补位只 WARN，但必须可见）。
#: 为什么改：2026-11-14 现场 —— 夜轮 03:00–03:40 确实起来了（10+ 条 `复盘` 命令：`体检`/`台账`），
#:   只是 `会话收尾` 由 10:00 幕僚轮补做（10:10:14 起 / 10:12:16 rc=0），旧口径判「白天补跑不算」
#:   = 把「某个子命令在哪个会话里执行」当成可靠性指标，判据锚错了对象（累计误红 1 例）。
#: 为什么不许更松：仍必须抓 **真漏跑**（投递了、当日一次都没跑 = 10-18 那次 429 猝死的形态）·
#:   **根本没投递**（卡被停用/删除/没投）· **投递在白天**（catch-up 推迟）—— 见 `classify_handoff` 五档。
HANDOFF_WINDOW = ("00:00", "06:00")


#: DSH 定时任务库 = **投递记录的唯一真源**（`日更自动化体检.py` 判「登记/时点」也读它）。
#: ⚠️ 时间字段是 **UTC ISO（`…Z`）**：`复盘日报.md` §10 的坑① —— naive 解析会让目标日偏一天。
def _schedule_store() -> Path:
    env = os.environ.get("ADATA_SCHEDULE_STORE")
    if env:
        return Path(env)
    return Path(os.environ.get("USERPROFILE") or str(Path.home())) / ".dsh" / "storages" / "schedule.json"


def _to_local(ts, tz=None) -> datetime | None:
    """ISO 时间串 → **本地 naive** `datetime`（缺省 `CST` = +08:00，本仓统一口径）。

    `…Z` / 带偏移 ⇒ 先解析再转本地；已是不带时区的裸时间 ⇒ 视为本地（自检夹具可直接写）。
    解析失败返回 `None`（调用方按"读不到"处理，**不许**当 0 点）。
    """
    s = str(ts or "").strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(tz or CST).replace(tzinfo=None)


def _is_review_card(rec: dict) -> bool:
    """「每日复盘」卡：标题含「复盘」，或 cron 就是 03:00 那一档（改名/换 id 也还认得出）。"""
    if "复盘" in str(rec.get("title") or ""):
        return True
    return str(rec.get("expression") or "").replace(" ", "") == "0 3 * * *"


def load_review_deliveries(path: Path | None = None, tz=None) -> dict:
    r"""读 DSH 定时任务库，抽「每日复盘」卡的投递记录（`复盘日报.md` §10 的**投递面**）。

    → `{"records": [{"task_id","title","scheduled","delivered"}], "err": str|None, "src": str,
         "pruned": bool, "first_day": "YYYY-MM-DD"|None}`
    `scheduled` / `delivered` 已成本地 naive `datetime`；`err` 非空 = 读不到或没找到卡
    （调用方 **fail-closed 判红**：不许因为外部文件读不到就静默变绿）。
    """
    p = Path(path) if path is not None else _schedule_store()
    base = {"records": [], "err": None, "src": str(p), "pruned": False, "first_day": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return dict(base, err="%s: %s" % (type(e).__name__, e))
    tasks = (data.get("tables") or {}).get("tasks")
    if not isinstance(tasks, dict):
        return dict(base, err="`tables.tasks` 不是以任务 id 为键的对象")
    cards = [(tid, v) for tid, v in tasks.items()
             if isinstance(v, dict) and _is_review_card(v.get("record") or {})]
    if not cards:
        return dict(base, err="没找到「复盘」定时卡（标题含「复盘」或 cron `0 3 * * *`）—— 被改名/删除？")
    recs, pruned = [], False
    for tid, v in cards:
        h = v.get("deliveryHistory") or {}
        pruned = pruned or bool(h.get("earlierRecordsPruned") or h.get("earlierRecordsUnavailable"))
        for r in (h.get("records") or []):
            if not isinstance(r, dict):
                continue
            sc, dl = _to_local(r.get("scheduledAt"), tz), _to_local(r.get("deliveredAt"), tz)
            if sc is None or dl is None:
                continue
            recs.append({"task_id": tid, "title": str((v.get("record") or {}).get("title") or ""),
                         "scheduled": sc, "delivered": dl})
    first = min((r["scheduled"] for r in recs), default=None)
    return {"records": recs, "err": None, "src": str(p), "pruned": pruned,
            "first_day": first.date().isoformat() if first else None}


def _read_wrap_runs(lg: Path, d: str) -> tuple:
    r"""从 `logs\<D+1>\*.jsonl` 抽「`会话收尾 --date D`（缺省 = 昨天 = D）」的 run.start / run.finish。

    → `(starts, outs)`；`starts` 按开始时刻升序，`outs[run_id] = rc`。只认 `logger=复盘` +
    `argv[0]=="会话收尾"`（别的脚本同名子串不算，同旧口径的边界④）。
    """
    starts, outs = [], {}
    if not lg.is_dir():
        return starts, outs
    for f in sorted(lg.glob("*.jsonl")):
        try:
            fh = f.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:                              # noqa: BLE001
                    continue
                ev = rec.get("event") or ""
                rid = rec.get("run_id") or ""
                if ev == "run.finish":
                    outs[rid] = rec.get("rc")
                elif ev == "run.start":
                    if str(rec.get("logger") or "") != "复盘":
                        continue
                    argv = [str(x) for x in ((rec.get("data") or {}).get("argv") or [])]
                    if not argv or argv[0] != "会话收尾":
                        continue
                    eff = d
                    if "--date" in argv:
                        i = argv.index("--date")
                        eff = argv[i + 1] if len(argv) > i + 1 else ""
                    if eff != d:
                        continue
                    ts = str(rec.get("ts") or "")
                    starts.append({"run_id": rid, "hhmm": ts[11:16], "ts": ts})
    starts.sort(key=lambda s: s["ts"])
    return starts, outs


def classify_handoff(root: Path, activity_days: list, now: datetime | None = None,
                     deliveries: dict | list | None = None) -> list:
    r"""E1 的**判读面**：逐活动日一行，五档（2026-11-16 老板拍板改判「投递时点」后的口径）。

    档位（`state`）：
      · `没投递`     —— 该日（D+1）**没有** 03:00 复盘卡的投递记录 ⇒ 红（真·没投/卡被停用）；
      · `投递在白天` —— 投了，但 `deliveredAt` 本地时刻不在 `HANDOFF_WINDOW`（00:00–06:00）⇒ 红；
      · `投了没跑`   —— 投递在夜间档，但 `logs\<D+1>` 里**没有**「会话收尾 --date D」⇒ 红（**真漏跑**）；
      · `跑了一半`   —— 有 `run.start` 但**无配对 `run.finish`** ⇒ 红；
      · `跑失败`     —— `run.finish.rc != 0` ⇒ 红；
      · `全绿`       —— 投递在夜间档 + 当日跑完 rc=0；`全绿（补位）` = 收尾不在夜间档跑（只 WARN）。
    另有 `无法判定`：该日早于库里首条投递记录（或 `earlierRecordsPruned`）⇒ 无 occurrence 可比，
    **不判红也不判绿**、只 WARN（`复盘日报.md` §10「不许静默绿」）。

    参数 `deliveries`：省略 ⇒ 读真库（`load_review_deliveries`）；自检传夹具（保持 hermetic）。
    返回行：`{"d","nxt","state","fail","warn","delivered","ran"}`（`fail`/`warn` 可为 `None`）。
    """
    rows: list = []
    if not activity_days:
        return rows
    lo, hi = HANDOFF_WINDOW
    store = deliveries
    if store is None:
        store = load_review_deliveries()
    elif isinstance(store, list):                       # 夹具便捷形态：直接给 records
        store = {"records": store, "err": None, "pruned": False, "first_day": None}
    src = str(store.get("src") or "注入的投递夹具")
    recs = []
    for r in (store.get("records") or []):
        sc, dl = r.get("scheduled"), r.get("delivered")
        sc = sc if isinstance(sc, datetime) else _to_local(sc)
        dl = dl if isinstance(dl, datetime) else _to_local(dl)
        if sc is None or dl is None:
            continue
        recs.append({"scheduled": sc, "delivered": dl})
    first_day = store.get("first_day") or min((r["scheduled"] for r in recs), default=None)
    if isinstance(first_day, datetime):
        first_day = first_day.date().isoformat()
    err = store.get("err")
    for d in activity_days:
        if review_pending(d, now):
            continue
        nxt = (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        row = {"d": d, "nxt": nxt, "state": "", "fail": None, "warn": None,
               "delivered": None, "ran": None}
        rows.append(row)
        if err:
            row["state"] = "投递面不可判定"
            row["fail"] = ("复盘投递记录读不到（`%s`：%s）⇒ 无法判「投递时点」，本条 **fail-closed 判红**"
                           "（不许无证据变绿）：D=%s" % (src, err, d))
            continue
        occ = [r for r in recs if r["scheduled"].date().isoformat() == nxt]
        if not occ:
            if store.get("pruned") or (first_day and nxt < first_day):
                row["state"] = "无法判定"
                row["warn"] = ("`%s` 无 03:00 复盘卡投递记录（早于库里首条 %s 或记录已 prune）⇒ D=%s "
                               "无 occurrence 可比：不判红也不判绿，须人工看产物" % (nxt, first_day or "-", d))
            else:
                row["state"] = "没投递"
                row["fail"] = ("`%s` **没有** 03:00 复盘卡的投递记录（库：`%s`）⇒ D=%s 的复盘轮"
                               "**根本没投递**（不是补位问题）" % (nxt, src, d))
            continue
        inwin = [r for r in occ if lo <= r["delivered"].strftime("%H:%M") <= hi]
        if not inwin:
            late = "、".join(sorted({r["delivered"].strftime("%m-%d %H:%M") for r in occ})[:3])
            row["state"] = "投递在白天"
            row["fail"] = ("`%s` 的 03:00 复盘卡**投递在白天**（实际 %s，夜间档 %s–%s）⇒ D=%s 的复盘轮"
                           "没在夜间档投出（catch-up/推迟都不算）" % (nxt, late, lo, hi, d))
            continue
        row["delivered"] = min(inwin, key=lambda r: r["delivered"])["delivered"].strftime("%H:%M")
        starts, outs = _read_wrap_runs(root / "logs" / nxt, d)
        inwin_runs = [s for s in starts if lo <= s["hhmm"] <= hi]
        if inwin_runs:
            row["ran"] = inwin_runs[0]["hhmm"]
        elif starts:
            row["ran"] = starts[0]["hhmm"]
        if not starts:
            row["state"] = "投了没跑"
            row["fail"] = ("投递在 %s（夜间档内）却**一次都没跑**：`logs\\%s` 里没有「会话收尾 --date %s」"
                           "的运行记录 ⇒ D=%s **真漏跑**（隔日补位也不算）"
                           % (row["delivered"], nxt, d, d))
            continue
        nofin = [s for s in starts if s["run_id"] not in outs]
        badrc = [s for s in starts if s["run_id"] in outs and int(outs[s["run_id"]] or 0) != 0]
        if nofin:
            row["state"] = "跑了一半"
            row["fail"] = ("「会话收尾」%s（%s）**没有配对 run.finish** ⇒ 起了没收尾：`logs\\%s`"
                           % (nofin[0]["hhmm"], nofin[0]["run_id"], nxt))
            continue
        if badrc:
            row["state"] = "跑失败"
            row["fail"] = ("「会话收尾」%s（%s）**rc=%s** ⇒ 首步失败：`logs\\%s`"
                           % (badrc[0]["hhmm"], badrc[0]["run_id"], outs[badrc[0]["run_id"]], nxt))
            continue
        if inwin_runs:
            row["state"] = "全绿"
        else:
            row["state"] = "全绿（补位）"
            row["warn"] = ("D=%s 的「会话收尾」没在夜间档跑，**%s 补位**（投递 %s 在夜间档内；"
                           "2026-11-16 老板拍板：判据改判「投递时点」⇒ 不判红，但补位必须可见）"
                           % (d, row["ran"], row["delivered"]))
    return rows


def check_handoff_first_step(root: Path, activity_days: list, now: datetime | None = None,
                             deliveries: dict | list | None = None) -> list:
    r"""E1（`IMP-20261019-02`）**判红项**：`classify_handoff` 里所有带 `fail` 的行。

    🔴 **2026-11-16 老板拍板改判据（红线①，老板明确表态）**：
      判 **投递时点**（DSH 03:00 卡的 `deliveredAt` 落在 D+1 本地 00:00–06:00）+ **当日跑完
      「会话收尾」**（任意时刻）；**不再要求执行时刻在夜间档**。
    原口径（执行时刻必须在 00:00–06:00）的现场反例：2026-11-14 —— 夜轮 03:00–03:40 确实起来了
    （10+ 条 `复盘` 命令），只是「会话收尾」由 10:00 幕僚轮补做（10:10:14 起 / 10:12:16 rc=0），
    旧口径判「白天补跑不算」= 误红。累计误红 1 例。

    **仍然必须判红的**（放松后不许丢的护栏）：
      · **真漏跑**：投递在夜间档，但 D+1 **一次都没跑**「会话收尾 --date D」（10-17/10-18 那次
        429 猝死的形态）—— 隔日补位不算；
      · **根本没投递**：该日没有 03:00 卡的投递记录（卡被停用/删除/没投）；
      · **投递在白天**：`deliveredAt` 本地不在 00:00–06:00；
      · **跑了一半 / 跑失败**：无配对 `run.finish` / `rc≠0`。

    边界（沿用旧口径）：① 未到出片时点（`review_pending`）不判；② 早于库里首条投递记录的日子
    只 WARN（无 occurrence 可比 —— 不许静默绿，也不许空判红）；③ 只认 `logger=复盘` +
    `argv[0]=="会话收尾"`；④ 带 `--date X` 只对 X 生效、不带按「昨天」= D。
    ⚠️ 能力边界：`deliveredAt` 由 DSH 写、判据只读；"宿主关机导致跨日 catch-up 投递"仍按
    「投递在白天」判红（未实测到这种现场）。
    """
    return [r["fail"] for r in classify_handoff(root, activity_days, now=now, deliveries=deliveries)
            if r.get("fail")]


def check_ledger_evidence(items: list, root: Path | None = None) -> list:
    r"""**台账「当天即撤销」判据**（红队评审 2026-10-17 抓的 elenco 洞：`drop` 无证据即清零）。

    口径：`kind=approved` 的项**当天**被 `drop` ⇒ FAIL（等于"工单当天作废"，正是老板
    「不想听到未实施的工单」要防的事）；被 `close` 但**证据太短（<20 字）** ⇒ FAIL。
    ⚠️ 判据**不改台账**（脚本不猜）；只是"这样做必须留够证据"，否则 `台账` 就成了橡皮图章。
    """
    out = []
    for x in items:
        if (x.get("kind") or "track") != "approved":
            continue
        st = x.get("status")
        if st not in ("done", "dropped"):
            continue
        note = (x.get("note") or x.get("why") or "").strip()
        if len(note) < 20:
            out.append("%s（approved）以 `%s` 结案但留痕只有 %d 字 ⇒ 必须写清「怎么做的 / 证据路径」"
                       % (x.get("id"), st, len(note)))
        if st == "dropped" and (x.get("date") or "") and (x.get("date") or "") == (x.get("closed") or "")[:10]:
            out.append("%s（approved）**登记当天就 drop** ⇒ 等于工单当天作废：要么做掉、要么写清"
                       "为什么不必做（老板口径：不想听到未实施的工单）" % x.get("id"))
        if st == "dropped" and not ((x.get("closed") or "").strip()):
            out.append("%s（approved）drop 无 `closed` 留痕 ⇒ 无法判「哪天撤销的」" % x.get("id"))
    return out


def check_closeout(items: list, today=None) -> dict:
    """**收尾判据**（老板 2026-10-15 定：“不想再听到有什么未做的工单/未实施的工单”）。

    台账项分两类（`kind` 字段）：
      · `approved` = **老板已批 / 已下达的改动**（工单类）—— 要求**当天清**；
      · `track`    = 长期跟踪/观察项（缺省）—— 允许跨天，只 WARN。

    判红（FAIL）条件：`kind=approved` 且 `status=open` 且登记日**早于今天**
      ⇒ 也就是"批准的活跨天了还没做" —— 这正是老板明确不要再看到的东西。
    为什么不是"所有 open 都判红"：那会把长期跟踪项（如"日志未收尾率"）也烧成红 ⇒ 假红泛滥 ⇒
    训练人忽略告警（同 `日志质检` O1 的取舍）。
    为什么要有 `blocked` 通道：有些项**卡在外部**（要老板决策 / 要外部条件），不给出口就会逼人说谎
    或反复假红 ⇒ `blocked` 必须写**理由 + 触发条件**，降级为 WARN 但**仍然可见**。
    """
    today = today or _today()
    reds, warns = [], []
    for x in items:
        st = x.get("status") or "open"
        d = str(x.get("date") or "")
        try:
            old = bool(d) and date.fromisoformat(d) < today
        except ValueError:
            old = False
        kind = x.get("kind") or "track"
        if kind == "approved" and st == "open" and old:
            reds.append("%s（%s 登记，已批未实施跨天）%s" % (x.get("id"), d, (x.get("title") or "")[:40]))
        elif st == "blocked" and old:
            warns.append("%s blocked：%s" % (x.get("id"), (x.get("note") or "")[:60]))
            age = (today - date.fromisoformat(d)).days if d else 0
            if age > 14:
                warns.append("%s blocked 已 %d 天 —— 触发条件到了吗？（到了就该做，不该一直挂着）" % (x.get("id"), age))
        elif st == "open" and old:
            warns.append("%s（%s 登记，跨天未闭环）%s" % (x.get("id"), d, (x.get("title") or "")[:40]))
    return {"reds": reds, "warns": warns}


def _whoami() -> str:
    """执行者标识 —— `台账 review` 的 note 要记"**谁**定的复核日"（2026-11-06）。

    优先环境变量（Agent 会话可注入），否则本机 `用户@主机`。
    为什么不留空：`note` 只写"复核日 → 日期"的话，事后没人知道该找谁问"为什么定这天"。
    """
    for _k in ("ADATA_AGENT", "DSH_AGENT_NAME", "DSH_AGENT"):
        _v = (os.environ.get(_k) or "").strip()
        if _v:
            return _v
    return "%s@%s" % (os.environ.get("USERNAME") or os.environ.get("USER") or "?",
                      os.environ.get("COMPUTERNAME") or "?")


def _review_by_of(a, d: str) -> str:
    """台账项的**复核日**：给 `--review-by` 就用它，否则 `登记日 +14 天`（IMP-20261027-04）。"""
    rb = str(getattr(a, "review_by", "") or "").strip()
    if rb:
        return rb if DAY_RE.match(rb) else ""
    try:
        return (date.fromisoformat(d) + timedelta(days=14)).isoformat()
    except ValueError:
        return ""


def _review_by_effective(x: dict) -> str:
    """取一条台账项的复核日；**老条目没有该字段** ⇒ 按「登记日 +14」推（否则存量永久躲过复核）。"""
    rb = str(x.get("review_by") or "").strip()
    if rb:
        return rb
    d = str(x.get("date") or "")
    try:
        return (date.fromisoformat(d) + timedelta(days=14)).isoformat()
    except ValueError:
        return ""


def check_track_overdue(items: list, today=None, days: int = 14, stale_days: int = 3) -> dict:
    r"""**track 超期率**（IMP-20261024-07 / 老板 2026-10-26 03:12 拍板）。

    口径（老板选的那一档，**不是**"批量 drop"）：
      · 台账 98 条 open 里 74 条逾期 ≥3 天、`approved` 恒为 0 ⇒「当天清零」判据**结构性空转**
        （track 变成垃圾场：往里一丢就再也不会被追问）。
      · 处置 = **track 超 `days`（14）天 ⇒ 必须逐条分类**：升 `approved`（= 进当日收尾清单，
        会连着几天很重）或 `block --why '理由 + 触发条件'` 或 `drop --why`（**逐条、带理由**）。
        ⚠️ **不提供批量 drop 通道** —— 那等于被约束者自己给自己清工单（红线①）。
      · 本函数只**读数**（纯函数、不改台账），用它在门禁里**可见**。

    ⚠️ **两个阈值都要报**（2026-10-26 实测踩到）：老板看到的"74 条逾期"是按 **3 天**算的，
    而"升 approved"的规则是 **14 天** —— 台账最老一条是 10-14（12 天）⇒ 只看 14 天会得到
    **0 条 / 0%** 的一片绿，正好把老板要治的那个现象**报成没事**。故：
      `n_overdue`（>14，触发"逐条分类"）与 `n_stale`（>3，可见的"停滞面"）分别读数。
    """
    today = today or _today()
    track_open, overdue, stale, past_review = [], [], 0, []
    for x in items:
        if (x.get("kind") or "track") != "track" or (x.get("status") or "open") != "open":
            continue
        track_open.append(x)
        d = str(x.get("date") or "")
        try:
            age = (today - date.fromisoformat(d)).days if d else 0
        except ValueError:
            age = 0
        if age > stale_days:
            stale += 1
        if age > days:
            overdue.append({"id": x.get("id"), "date": d, "age": age,
                            "severity": x.get("severity") or "mid",
                            "title": (x.get("title") or "")[:60]})
        # 🔵 2026-10-28（IMP-20261027-04）：**过复核日**（逐条期限，缺省 登记日+14）—— 与
        #    ">14 天"的区别：这里逼的是"到期表态"，到期日随登记日走，不会因为日历推移而永远为 0。
        rb = _review_by_effective(x)
        if rb and rb <= today.isoformat():
            past_review.append({"id": x.get("id"), "date": d, "review_by": rb,
                                "severity": x.get("severity") or "mid",
                                "title": (x.get("title") or "")[:60]})
    overdue.sort(key=lambda r: (-{"high": 3, "mid": 2, "low": 1}.get(r["severity"], 0), -r["age"]))
    past_review.sort(key=lambda r: (r["review_by"], -{"high": 3, "mid": 2, "low": 1}.get(r["severity"], 0)))
    # 🔴 2026-10-30（本轮机制迭代）：**顺延次数上限**。`reaffirm` 是"到期表态"的第四种合法选择，
    #    但它是**唯一一种不产生动作**的选择 ⇒ 不设上限就会被用来把问题一轮轮推下去
    #    （2026-10-30 实测：open 130 条 / 停滞 >3 天 98 条 / 最老的 10-14 登记）。
    #    口径：同一项**最多顺延 2 次**，第 3 次必须"做（approved）或不做（drop）"。
    #    判红（不是 WARN）：这一条判的就是"台账会不会烂在顺延里"，WARN 等于没判。
    re2 = [{"id": x.get("id"), "n": int(x.get("reaffirm_n") or 0),
            "review_by": _review_by_effective(x), "title": (x.get("title") or "")[:60]}
           for x in items if (x.get("status") or "open") == "open"
           and (x.get("kind") or "track") == "track" and int(x.get("reaffirm_n") or 0) >= 2]
    n = len(track_open)
    return {"days": days, "stale_days": stale_days, "n_track_open": n, "n_overdue": len(overdue),
            "n_stale": stale,
            "n_past_review": len(past_review), "past_review": past_review,
            "n_reaffirm2": len(re2), "reaffirm2": re2,
            "rate": (len(overdue) / n) if n else 0.0,
            "stale_rate": (stale / n) if n else 0.0,
            "by_severity": {s: sum(1 for r in overdue if r["severity"] == s)
                            for s in ("high", "mid", "low")},
            "overdue": overdue}


def cmd_体检(root: Path, a, with_self_test: bool = True) -> int:
    days = int(getattr(a, "days", 3) or 3)
    fails, warns = [], []
    # 判据的"现在"取一次、全程复用（三处判据共用一个时点，`DEF-20261101-03` 验收 ③）
    _tj_now = datetime.now(CST)
    # ⚠️ 自检里会调本函数（要验"缺判断篇必须红"）⇒ 必须可关掉内嵌自检，否则**互递归**。
    #    门禁入口（CLI）缺省 True：判据既要"脚本自身没错"，也要"日报真的在跑"。
    # 静音：自检夹具里的子命令会 print（会污染门禁「结论」列 —— 2026-10-14 实测，门禁那行显示成
    # 夹具里那句 "rejected: …无活动"，而不是本域的判读）
    if with_self_test:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            st_rc, st_fail = self_test()[:2]
    else:
        st_rc, st_fail = 0, []
    if st_rc != 0:
        fails.append("自检 %d 项不过：%s" % (len(st_fail), "；".join(st_fail[:4])))
    fr = check_freshness(root, days, now=_tj_now)
    fails += ["最新有活动日（%s）的判断篇/证据包缺失：%s" % (fr["activity_days"][0] if fr["activity_days"] else "-", x)
              for x in fr["fails"]]
    warns += fr["warns"]
    # ⑨ 判断篇必须含「机制迭代」节（2026-10-15 老板定：复盘的一等产出是"改这套自动化本身"）。
    # 只 WARN 不判红：这是散文内容，硬判红会逼人写空话（同"已知异常登记"的思路）；但要可见。
    if fr["activity_days"]:
        jd = root / REPORT_SUB / fr["activity_days"][0] / "复盘.md"
        if jd.is_file() and "机制迭代" not in jd.read_text(encoding="utf-8", errors="replace"):
            warns.append("最新判断篇（%s）缺「机制迭代」节 —— 没改机制也要写「无 + 为什么」" % jd.name)
    items, bad = ledger_load(root)
    fails += check_dialog_index(root, fr["activity_days"], now=_tj_now)
    fails += check_reading(root, fr["activity_days"])
    fails += check_wrap(root, fr["activity_days"], now=_tj_now)
    # ④g 投递→首步（`IMP-20261019-02` 的 E1；**2026-11-16 老板拍板改判「投递时点」**）：
    #    判「03:00 卡有没有被投进夜间档」+「D+1 当天有没有把「会话收尾」跑完」；
    #    **不再判执行时刻**（白天补位只 WARN，但必须可见）。与 check_wrap 分工：它判产物结构，本条判投递/执行。
    hrows = classify_handoff(root, fr["activity_days"], now=_tj_now)
    hf = [r["fail"] for r in hrows if r.get("fail")]
    warns += [r["warn"] for r in hrows if r.get("warn")]
    fails += hf
    fails += check_ledger_evidence(items)
    warns += read_reading_warn(root, fr["activity_days"])
    # ⑨-b 薄判断篇判据（`IMP-20261031-05`，2026-11-01 落地）：判据原来只看**最新一天**，
    #    实测「3 天薄、6 天缺护栏行」全看不见 ⇒ 判断篇这一层没有质量下限。只 WARN（散文质量不该判红，
    #    同「机制迭代只 WARN」的取舍），但**必须可见**。
    warns += check_judge_quality(root, 7)
    if bad:
        fails.append("改进台账结构问题：%s" % "；".join(bad[:5]))
    co = check_closeout(items)
    fails += ["收尾未清（已批未实施跨天）：%s" % x for x in co["reds"]]
    warns += co["warns"]
    # ④c **track 超期率**（IMP-20261024-07，老板 2026-10-26 03:12 拍板"不许批量 drop、
    #    超 14 天强制升 approved + 门禁报超期率"）。只读数 + WARN，不判红：
    #    超期本身可能是"还没排期"的正常状态，硬判红会把整片台账烧成红墙（同日志质检 O1 的取舍）；
    #    但欠账必须**可见** —— 否则 track 就是垃圾场（实测 98 条 open / 74 条逾期 ≥3 天）。
    to = check_track_overdue(items)
    if to["n_overdue"]:
        warns.append("track **超期 %d 条**（>%d 天，占 open track %.0f%%）：high %d / mid %d / low %d "
                     "⇒ 必须**逐条**分类（升 approved / block --why / drop --why），看 `复盘.py 台账 audit`；"
                     "**没有批量 drop 通道**（老板 2026-10-26 03:12 拍板）"
                     % (to["n_overdue"], to["days"], to["rate"] * 100,
                        to["by_severity"]["high"], to["by_severity"]["mid"], to["by_severity"]["low"]))
    elif to["stale_rate"] >= 0.6 and to["n_track_open"] >= 20:
        # 14 天口径还没咬到，但"停滞面"已经很大（2026-10-26 实测：最老一条 12 天 ⇒ 超期 0/107，
        # 而 >3 天已是 74/107）⇒ 必须让这个数可见，否则老板要治的现象被报成"没事"。
        warns.append("track 停滞面 %.0f%%（>%d 天 %d/%d 条；超期(>%d 天) %d 条）—— 台账正在变垃圾场，"
                     "逐条分类见 `复盘.py 台账 audit`"
                     % (to["stale_rate"] * 100, to["stale_days"], to["n_stale"], to["n_track_open"],
                        to["days"], to["n_overdue"]))
    # 🔵 2026-10-28（IMP-20261027-04）：**过复核日**是"逐条期限"口径（缺省 登记日+14），
    #    与">14 天"的区别是它会随登记日滚动到期，不会因为日历推移永远为 0。到期必须表态。
    if to["n_past_review"]:
        warns.append("track **过复核日 %d 条**（逐条期限已到，必须表态：做 ⇒ kind approved / 卡外部 ⇒ block / "
                     "不做 ⇒ drop，均带理由）：%s"
                     % (to["n_past_review"],
                        "｜".join("%s(%s)" % (r["id"], r["review_by"]) for r in to["past_review"][:5])))
    # 🔴 2026-10-30 机制迭代：**顺延上限**（判红，不是 WARN）—— 判的就是"台账会不会烂在顺延里"。
    if to.get("n_reaffirm2"):
        fails.append("track **顺延已满 2 次仍未做** %d 条（必须做 ⇒ kind approved 或不做 ⇒ drop，"
                     "禁止第 3 次 reaffirm）：%s"
                     % (to["n_reaffirm2"],
                        "｜".join("%s(%s)" % (r["id"], r.get("review_by")) for r in to["reaffirm2"][:5])))
    # ⑯ 工作树未提交（IMP-20261016-01；2026-10-19 复盘实测该判据此前是**空壳**：读取点存在、
    #    产出点从来没有 ⇒ 永远报 "0 项"）。只 WARN 不判红：正在开发中的当天改动不该判红，
    #    "过了夜还没提交"才是交付风险（本仓已复发 4 次：10-16 / 10-17 / 10-19 各一批）。
    _ref = fr["activity_days"][0] if fr["activity_days"] else None
    gs = git_dirty(root, ref_day=_ref)
    gs.update({"dirty": gs["items"], "dirty_crossday": gs["crossday"],
               "dirty_available": gs["available"]})
    if gs.get("dirty_available") and gs.get("dirty_crossday"):
        warns.append("工作树有**跨天未提交** %d 项（共 %d 项脏，锚 %s；分仓 %s）—— 先 `git diff` 确认是否已完成交付，"
                     "是则提交；不是则写清下一步：%s"
                     % (len(gs["dirty_crossday"]), len(gs.get("dirty") or []), _ref or "-",
                        gs.get("by_repo") or "-",
                        "｜".join(gs["dirty_crossday"][:3])))
    # ㉘ 独立仓**登记完整**（2026-11-04 新增，变严）：见 `_unregistered_sub_repos()`。
    #    只 WARN 不判红：可能是临时克隆/试验仓；但「分母少一个仓」必须可见。
    unreg = _unregistered_sub_repos(root)
    if unreg:
        warns.append("独立仓**未登记进 SUB_REPOS** %d 个：%s ⇒ 它们的未提交改动在 ④b / 证据包 ⑥ / "
                     "会话收尾 ⑥ 里都不可见；若该仓属于系统本体，请登记进 SUB_REPOS 并跑 `--self-test`"
                     % (len(unreg), "、".join(unreg)))
    # ⑱ 子进程文本编码反模式（2026-10-27 新增，零容忍棘轮）：见 scan_text_encoding() 的机理注释。
    #    判红的理由：这类缺陷的症状是"读数变空"而非报错 ⇒ 只能靠静态判据咬住，且当前基线是 0。
    enc_bad = scan_text_encoding(root)
    if enc_bad:
        fails.append("subprocess `text=True` 缺 `encoding=` 共 %d 处（locale 解码会在 _readerthread 里炸，"
                     "主流程只看到空读数）：%s ⇒ 补 `encoding=\"utf-8\", errors=\"replace\"`"
                     % (len(enc_bad), "｜".join(enc_bad[:5])))
    # ⑲ 护栏放宽**留痕**判据（2026-10-28 新增）：见 scan_relax_trace() 的 docstring。
    #    24h 内 = FAIL（当场违规必须立刻补 `[night-auth]` 或 revert）；更早 = WARN（存量逐条追溯）。
    #    ⚠️ 这条是**变严**：它不禁止放宽，只要求"放宽看得见"（原判据→新判据→为什么→回滚命令）。
    relax = scan_relax_trace(root)
    _rf = [x for x in relax if x["fresh"]]
    _ro = [x for x in relax if not x["fresh"]]
    for x in _rf:
        fails.append("护栏放宽**没有留痕**（24h 内）：%s「%s」%s ⇒ 立刻补一条 `[night-auth]` commit"
                     "（正文写 原判据→新判据→为什么→回滚命令），或 revert"
                     % (x["hash"], x["subject"], x["why"]))
    if _ro:
        warns.append("护栏放宽**存量无留痕** %d 条（>24h）：%s ⇒ 逐条追溯补留痕（别让放宽只存在于 diff 里）"
                     % (len(_ro), "｜".join("%s「%s」（%s）" % (x["hash"], x["subject"], x["why"])
                                            for x in _ro[:3])))
    # ⑳ 并发写者（2026-10-28 实测：03:01 报「脏 0 项」，03:05 同树 7 项脏 —— 另一会话在推）
    act = git_activity(root)
    n_open = sum(1 for x in items if x.get("status") == "open")
    n_appr = sum(1 for x in items if (x.get("kind") or "track") == "approved" and x.get("status") == "open")
    info = {"root": str(root), "self_test": {"rc": st_rc, "fails": st_fail},
            "freshness": fr, "ledger": {"n": len(items), "n_open": n_open, "n_approved_open": n_appr,
                                        "bad": bad},
            "git": {"available": gs.get("dirty_available"), "n_dirty": len(gs.get("dirty") or []),
                    "n_crossday": len(gs.get("dirty_crossday") or []),
                    "by_repo": gs.get("by_repo") or {},
                    "crossday": (gs.get("dirty_crossday") or [])[:10]},
            "enc_antipattern": enc_bad[:10],
            "relax_trace": {"n": len(relax), "fresh": [x["hash"] for x in _rf],
                            "items": relax[:8]},
            "git_activity": act,
            "closeout": co, "track_overdue": {k: to[k] for k in
                                              ("days", "stale_days", "n_track_open", "n_overdue",
                                               "n_stale", "rate", "stale_rate", "by_severity")},
            # ④g 的**逐日判读档**（2026-11-16 加）：红/绿之外还要能看见「补位」「无法判定」，
            # 否则「不红」会被读成「夜间档跑过了」（同 ④c pending 的取舍）。
            "handoff": {"window": list(HANDOFF_WINDOW), "rows": hrows},
            "activity_days_checked": days}
    if getattr(a, "json", False):
        # 2026-11-14（IMP 见 `_fails_msg` docstring）：`fails[:3]` 会让第 4 条以后的**红在 JSON 侧消失**，
        # 而门禁「复盘域」只读 envelope 的 `error.message` ⇒ 显示条数 ≥8 + 「另有 N 条」。
        _env("复盘 体检", not fails, info, code="rejected", msg=_fails_msg(fails))
    else:
        print("复盘域体检（自检 + 判断篇新鲜度 + 台账结构 + **收尾判据**）")
        print("  ① 夹具自检：%s" % ("PASS" if st_rc == 0 else "FAIL"))
        print("  ② 有活动的日（近 %d 天）：%s" % (days, "、".join(fr["activity_days"]) or "无"))
        print("     判断篇缺失：%s" % ("无" if not fr["fails"] and not fr["warns"]
                                    else "；".join(fr["fails"] + fr["warns"])))
        if fr.get("pending"):
            # **不静默**：未到出片时点也要看得见（否则「不红」会被读成「齐了」）
            print("     ⏳ 未到出片时点（D+1 %02d:%02d + %d 分钟，不算缺）：%s"
                  % (REVIEW_DUE_AT[0], REVIEW_DUE_AT[1], REVIEW_DUE_GRACE_MIN,
                     "；".join(fr["pending"])))
        print("  ③ 改进台账：%d 条（未闭环 %d，其中**已批未实施** %d）｜结构：%s"
              % (len(items), n_open, n_appr, "OK" if not bad else "；".join(bad[:3])))
        print("  ④ 收尾：已批未实施跨天 %d 条（判红量）｜其余跨天未闭环 %d 条（WARN）"
              % (len(co["reds"]), len(co["warns"])))
        print("  ④c track 停滞/超期：>%d 天 %d/%d 条（%.0f%%）｜**超期(>%d 天) %d 条**"
              "（high %d / mid %d / low %d）｜**过复核日 %d 条**%s"
              % (to["stale_days"], to["n_stale"], to["n_track_open"], to["stale_rate"] * 100,
                 to["days"], to["n_overdue"], to["by_severity"]["high"], to["by_severity"]["mid"],
                 to["by_severity"]["low"], to["n_past_review"],
                 " ⇒ 逐条分类：`复盘.py 台账 audit`" if to["n_overdue"] or to["n_stale"] else ""))
        print("  ④b 工作树：%s" % (
            "不可用（%s）" % (gs.get("dirty_reason") or "-") if not gs.get("dirty_available")
            else "脏 %d 项，其中**跨天未提交 %d 项**（分仓：%s）%s" % (
                len(gs.get("dirty") or []), len(gs.get("dirty_crossday") or []),
                "，".join("%s=%s" % (k, v) for k, v in (gs.get("by_repo") or {}).items()) or "主仓 only",
                "｜其中 **%d 项最近 30 分钟内被改过**（并发会话进行中，别当隔夜交付催）"
                % len(gs.get("crossday_fresh") or []) if gs.get("crossday_fresh") else "")))
        print("  ④d 子进程编码反模式（text=True 缺 encoding=）：%s" % (
            "0 处" if not enc_bad else "**%d 处**：%s" % (len(enc_bad), "｜".join(enc_bad[:3]))))
        print("  ④e 护栏放宽留痕：%s" % (
            "0 条" if not relax else "**%d 条无留痕**（%d 条 ≤24h 判红）：%s" % (
                len(relax), len(_rf),
                "｜".join("%s「%s」" % (x["hash"], x["subject"][:40]) for x in relax[:3]))))
        print("  ④g 投递→首步（夜间档 %s–%s；判**投递时点** + 当天跑完，不判执行时刻）：%s"
              % (HANDOFF_WINDOW[0], HANDOFF_WINDOW[1],
                 "PASS（%d 个活动日：投递都在夜间档且「会话收尾」当日跑完 rc=0）" % len(hrows)
                 if not hf else "**%d 条红**（没投递/投递在白天/真漏跑/跑了一半；详见下方 ✗）" % len(hf)))
        for _r in hrows:
            print("      · D=%s → %s（投递 %s / 收尾 %s）"
                  % (_r["d"], _r["state"], _r.get("delivered") or "-", _r.get("ran") or "-"))
        print("  ④f 并发写者：%s" % (
            "读不到（非 git 仓）" if not act.get("available")
            else ("近 90 分钟**无**提交 ⇒ 工作树读数可当稳定" if not act.get("n")
                  else "近 90 分钟 **%d 条**提交（最新 %s「%s」）⇒ 工作树读数只是**快照**，"
                       "别把「脏 0 项」当「没人写」" % (act["n"], act["latest"], act["latest_subject"]))))
        for f in fails:
            print("  ✗ " + f)
        for w in warns:
            print("  ⚠ " + w)
        if fails:
            print("\n修法：缺判断篇 ⇒ 跑 `%PY% scripts\\v2\\复盘.py 日报` 再让复盘会话写 `报告\\复盘\\<D>\\复盘.md`；")
            print("      台账坏行 ⇒ 用 `复盘.py 台账 list` 看是哪一行（坏行必须手工修，脚本不猜）；")
            print("      已批未实施跨天 ⇒ **当天做完**（做完 `台账 close --id … --note 证据`）；")
            print("      确实卡在外部（要老板决策/要外部条件）⇒ `台账 block --id … --why '理由 + 触发条件'`。")
        print("  ⑤ 对话索引（复盘第一步：先读当天对话）：%s" % (
            "在" if not fr["activity_days"] or not check_dialog_index(root, fr["activity_days"])
            else "✗ 缺失/过短（见上）"))
        # ⚠️ 「判读」必须是**最后一行**：门禁的「判读」列取输出尾部 12 行（2026-10-15 实测被修法文字顶掉过）
        print("判读：%s（收尾判据：已批未实施跨天 %d 条 / 跨天未闭环 %d 条）"
              % ("PASS" if not fails else "FAIL", len(co["reds"]), len(co["warns"])))
    return 0 if not fails else 1


# ---------------------------------------------------------------- ⑨ 自检
def _mklog(p: Path, recs: list) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")


def _touch(p: Path, d: str, hhmm: str = "12:00") -> None:
    """把文件 mtime 设成指定日（夹具要测"当天有改动"这类判据，不能用"刚刚"）。"""
    dt = datetime.strptime("%s %s" % (d, hhmm), "%Y-%m-%d %H:%M").replace(tzinfo=CST)
    os.utime(p, (dt.timestamp(), dt.timestamp()))


def _fixture(root: Path) -> tuple:
    """造一个最小真仓结构（夹具）→ (D, D+1)。"""
    d0 = _today() - timedelta(days=1)
    D, D1 = d0.isoformat(), _today().isoformat()
    ms0 = datetime.strptime(D + " 09:00", "%Y-%m-%d %H:%M").replace(tzinfo=CST).timestamp() * 1000
    ms1 = ms0 + 3 * 3600 * 1000
    _mklog(root / "logs" / D / ("%s-100000-1-演示脚本.jsonl" % D.replace("-", "")), [
        {"schema": 1, "ts": D + "T10:00:00.000+08:00", "level": "INFO", "logger": "演示脚本",
         "event": "run.start", "msg": "开始", "run_id": "r-ok", "seq": 1, "data": {"argv": []}},
        {"schema": 1, "ts": D + "T10:00:01.000+08:00", "level": "INFO", "logger": "演示脚本",
         "event": "run.finish", "msg": "结束 rc=0", "run_id": "r-ok", "seq": 2, "rc": 0, "dur_ms": 1000},
    ])
    _mklog(root / "logs" / D / ("%s-110000-2-坏脚本.jsonl" % D.replace("-", "")), [
        {"schema": 1, "ts": D + "T11:00:00.000+08:00", "level": "INFO", "logger": "坏脚本",
         "event": "run.start", "msg": "开始", "run_id": "r-bad", "seq": 1},
        {"schema": 1, "ts": D + "T11:00:02.000+08:00", "level": "ERROR", "logger": "坏脚本",
         "event": "error", "msg": "炸了", "run_id": "r-bad", "seq": 2, "err": {"type": "X", "msg": "炸了", "tb": ""}},
        {"schema": 1, "ts": D + "T11:00:02.100+08:00", "level": "INFO", "logger": "坏脚本",
         "event": "run.finish", "msg": "结束 rc=1", "run_id": "r-bad", "seq": 3, "rc": 1, "dur_ms": 2100},
    ])
    _mklog(root / "logs" / D / ("%s-120000-3-崩溃.jsonl" % D.replace("-", "")), [
        {"schema": 1, "ts": D + "T12:00:00.000+08:00", "level": "INFO", "logger": "崩溃",
         "event": "run.start", "msg": "开始", "run_id": "r-crash", "seq": 1},
    ])
    ops = [
        {"schema": 1, "ts": D + "T13:00:00.000+08:00", "level": "INFO", "logger": "回看", "event": "op.call",
         "msg": "edit scripts/v2/demo.py", "run_id": "r-ops", "seq": 1,
         "data": {"source": "dsh", "session": "session-aaa", "tool": "edit", "ok": True, "op_ts": D + "T13:00:00.000+08:00",
                  "args": {"file_path": str(root / "scripts" / "v2" / "demo.py"), "old_string_chars": 1}, "result": "ok"}},
        {"schema": 1, "ts": D + "T13:05:00.000+08:00", "level": "INFO", "logger": "回看", "event": "op.call",
         "msg": "pwsh 不存在的命令", "run_id": "r-ops", "seq": 2,
         "data": {"source": "dsh", "session": "session-aaa", "tool": "pwsh", "ok": False, "op_ts": D + "T13:05:00.000+08:00",
                  "args": {"command": "nosuchcmd"}, "result": "not recognized"}},
        {"schema": 1, "ts": D + "T14:00:00.000+08:00", "level": "INFO", "logger": "回看", "event": "op.call",
         "msg": "write 工作区产出", "run_id": "r-ops", "seq": 3,
         "data": {"source": "dsh", "session": "session-bbb", "tool": "write", "ok": True, "op_ts": D + "T14:00:00.000+08:00",
                  "args": {"file_path": str(root / "工作区" / "演示任务_20260101" / "产出.md")}, "result": "ok"}},
        {"schema": 1, "ts": D + "T14:10:00.000+08:00", "level": "INFO", "logger": "回看", "event": "op.call",
         "msg": "边界外操作（属次日）", "run_id": "r-ops", "seq": 4,
         "data": {"source": "dsh", "session": "session-bbb", "tool": "read", "ok": True, "op_ts": D1 + "T00:10:00.000+08:00",
                  "args": {"file_path": str(root / "AGENTS.md")}, "result": "ok"}},
    ]
    _mklog(root / "logs" / D / ("%s-140000-4-回看.jsonl" % D.replace("-", "")), ops)
    # 乱序落盘：op_ts 属 D，但写在 D+1 的目录里（必须也计入）
    _mklog(root / "logs" / D1 / ("%s-000500-5-回看.jsonl" % D1.replace("-", "")),
           [dict(ops[2], seq=1, data=dict(ops[2]["data"], op_ts=D + "T23:30:00.000+08:00",
                                          session="session-aaa"))])
    # 🔴 2026-11-05：新增「投递→首步」判据（`IMP-20261019-02` E1）⇒ 夹具必须造一对
    #    「D+1 夜间窗口内的 会话收尾 run.start + run.finish(rc=0)」，否则 ⑨/⑭b 两条自检自己红。
    #    ⚠️ 时点故意放在 03:05（窗口内）而不是 09:00：白天补跑必须判红（见自检 ⑧g 的负例）。
    _mklog(root / "logs" / D1 / ("%s-030500-7-复盘.jsonl" % D1.replace("-", "")), [
        {"schema": 1, "ts": D1 + "T03:05:00.000+08:00", "level": "INFO", "logger": "复盘",
         "event": "run.start", "msg": "开始：复盘", "run_id": "r-wrap", "seq": 1,
         "data": {"argv": ["会话收尾", "--date", D], "cwd": str(root)}},
        {"schema": 1, "ts": D1 + "T03:05:20.000+08:00", "level": "INFO", "logger": "复盘",
         "event": "run.finish", "msg": "结束 rc=0", "run_id": "r-wrap", "seq": 2, "rc": 0,
         "dur_ms": 20000},
    ])
    # 同理：夹具还有第 2 个有活动日 D2（= 今天−2，见自检 ⑯），它的首步落在 logs\D 的窗口内。
    _mklog(root / "logs" / D / ("%s-030500-8-复盘.jsonl" % D.replace("-", "")), [
        {"schema": 1, "ts": D + "T03:05:00.000+08:00", "level": "INFO", "logger": "复盘",
         "event": "run.start", "msg": "开始：复盘", "run_id": "r-wrap2", "seq": 1,
         "data": {"argv": ["会话收尾", "--date", (_today() - timedelta(days=2)).isoformat()],
                  "cwd": str(root)}},
        {"schema": 1, "ts": D + "T03:05:20.000+08:00", "level": "INFO", "logger": "复盘",
         "event": "run.finish", "msg": "结束 rc=0", "run_id": "r-wrap2", "seq": 2, "rc": 0,
         "dur_ms": 20000},
    ])
    # 会话归档（模式标签：selected 权威 / session 快照带 *）
    (root / "dsh_sessions").mkdir(parents=True, exist_ok=True)
    (root / "dsh_sessions" / "状态.json").write_text(json.dumps({"last_run": D1 + "T00:30:00+08:00", "sessions": {
        "x1": {"id": "session-aaa", "cwd": str(root), "createdAt": ms0, "preset": "dev", "preset_source": "selected",
               "title": "开发会话", "n_user": 3, "n_asst": 5, "n_call": 9, "n_ptc": 4, "topcall_tools": {"edit": 2},
               "tmin": ms0, "tmax": ms1},
        "x2": {"id": "session-bbb", "cwd": str(root), "createdAt": ms0, "preset": "prod", "preset_source": "selected",
               "title": "生产会话", "n_user": 2, "n_asst": 4, "n_call": 6, "n_ptc": 3, "topcall_tools": {"write": 1},
               "tmin": ms0, "tmax": ms1},
        "x3": {"id": "ccc", "cwd": str(root), "createdAt": ms0, "preset": "ptc", "preset_source": "session",
               "title": "PTC 会话", "n_user": 1, "n_asst": 1, "n_call": 1, "n_ptc": 0, "topcall_tools": {},
               "tmin": ms0, "tmax": ms1},
    }}, ensure_ascii=False), encoding="utf-8")
    # 轨迹归档（全量调用，含窗口外的一条：必须不计入）
    tr = root / "dsh_sessions" / "轨迹"
    tr.mkdir(parents=True, exist_ok=True)
    t0 = datetime.strptime(D + " 10:00", "%Y-%m-%d %H:%M").replace(tzinfo=CST).timestamp() * 1000
    t_out = datetime.strptime(D1 + " 09:00", "%Y-%m-%d %H:%M").replace(tzinfo=CST).timestamp() * 1000
    (tr / "session-aaa.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in [
        {"session": "session-aaa", "time": t0, "kind": "call", "name": "pwsh", "args": '{"command":"ls"}'},
        {"session": "session-aaa", "time": t0 + 60000, "kind": "call", "name": "edit",
         "args": json.dumps({"file_path": str(root / "scripts" / "v2" / "demo2.py")}, ensure_ascii=False)},
        {"session": "session-aaa", "time": t_out, "kind": "call", "name": "read", "args": "{}"},
    ]), encoding="utf-8")
    # 错误面/遗留/技能：3 次同命令（重试）+ 1 次 skill + 1 次 todo_write（1 条未完成）
    _mklog(root / "logs" / D / ("%s-150000-6-回看.jsonl" % D.replace("-", "")), [
        {"schema": 1, "ts": D + "T15:00:%02d.000+08:00" % i, "level": "INFO", "logger": "回看",
         "event": "op.call", "msg": "pwsh 同一条命令", "run_id": "r-fl", "seq": i,
         "data": {"source": "dsh", "session": "session-aaa", "tool": "pwsh", "ok": True,
                  "op_ts": D + "T15:00:%02d.000+08:00" % i,
                  "args": {"command": "python -m strategy backtest --strategy X"}, "result": "ok"}}
        for i in (1, 2, 3)])
    (tr / "session-aaa.jsonl").write_text(
        (tr / "session-aaa.jsonl").read_text(encoding="utf-8") + "".join(
            json.dumps(x, ensure_ascii=False) + "\n" for x in [
                {"session": "session-aaa", "time": t0 + 120000, "kind": "call", "name": "skill",
                 "args": json.dumps({"name": "dev-mode"}, ensure_ascii=False)},
                {"session": "session-aaa", "time": t0 + 180000, "kind": "call", "name": "todo_write",
                 "args": json.dumps({"todos": [
                     {"content": "收尾：把 X 判据补上", "status": "pending"},
                     {"content": "侦察", "status": "completed"}]}, ensure_ascii=False)},
                {"session": "session-aaa", "time": t0 + 240000, "kind": "call", "name": "pwsh",
                 "args": json.dumps({"command": "python -m strategy backtest --strategy X"}, ensure_ascii=False)},
                {"session": "session-aaa", "time": t0 + 300000, "kind": "call", "name": "pwsh",
                 "args": json.dumps({"command": "python -m strategy backtest --strategy X"}, ensure_ascii=False)},
                {"session": "session-aaa", "time": t0 + 360000, "kind": "call", "name": "pwsh",
                 "args": json.dumps({"command": "python -m strategy backtest --strategy X"}, ensure_ascii=False)},
            ]), encoding="utf-8")
    # 对话归档（纠正信号）：一条真纠正 + 一条**只出现在 system-reminder 里**的（不许算）
    (root / "dsh_sessions" / "对话").mkdir(parents=True, exist_ok=True)
    (root / "dsh_sessions" / "对话" / "session-aaa.md").write_text(
        "# 夹具会话\n\n## 对话记录\n\n### 用户\n你搞错了，我说的是另一个口径\n\n### 助手\n收到\n\n"
        "### 用户\n<system-reminder>不要用这个工具</system-reminder>\n好的，继续\n", encoding="utf-8")
    sk = root / ".agents" / "skills"
    for nm in ("dev-mode", "unused-skill"):
        (sk / nm).mkdir(parents=True, exist_ok=True)
        (sk / nm / "SKILL.md").write_text("# %s\n" % nm, encoding="utf-8")
    # 工作区 + 缺陷单 + 已知异常 + 机械台账
    ws = root / "工作区" / ("演示任务_%s" % D.replace("-", ""))
    ws.mkdir(parents=True, exist_ok=True)
    (ws / ("缺陷单_演示缺陷_%s.md" % D.replace("-", ""))).write_text("# 缺陷：演示用的假缺陷\n\n现象...\n", encoding="utf-8")
    (ws / "交付物.md").write_text("# 交付\n", encoding="utf-8")
    for f in ws.iterdir():
        _touch(f, D, "16:00")
    (root / "_state" / "判据").mkdir(parents=True, exist_ok=True)
    (root / "_state" / "判据" / "已知异常.json").write_text(json.dumps(
        {"schema": 1, "items": [{"id": "KE-000", "现象": "夹具假异常", "状态": "open", "判据": "复盘域"}]},
        ensure_ascii=False), encoding="utf-8")
    (root / "_state" / "日更").mkdir(parents=True, exist_ok=True)
    mech = root / "_state" / "日更" / ("机械_main_%s.json" % D.replace("-", ""))
    mech.write_text(json.dumps(
        {"schema": 1, "day": D, "phase": "main", "verdict": "FAIL", "ok": False, "elapsed_s": 12.5,
         "steps": [{"id": "f1"}, {"id": "f2"}], "failed": ["f2"], "failed_critical": ["f2"]},
        ensure_ascii=False), encoding="utf-8")
    _touch(mech, D, "17:30")
    # 生产侧产物
    bt = root / "报告" / "回测" / "demo_strategy"
    bt.mkdir(parents=True, exist_ok=True)
    (bt / "NOTES.md").write_text("# demo\n", encoding="utf-8")
    _touch(bt / "NOTES.md", D, "18:00")
    # 夹具产物（IMP-20261016-23 的负例）：`fixtures\t_cli_managed.py` 的产落在 报告\回测\ 下，
    # 它与 demo_strategy **同一天**有改动 ⇒ 若过滤失效，二者會被一起当成"生产产出"。
    _fx = root / "报告" / "回测" / "t_cli_managed"
    _fx.mkdir(parents=True, exist_ok=True)
    (_fx / "NOTES.md").write_text("# 夹具产物（不是生产产出）\n", encoding="utf-8")
    _touch(_fx / "NOTES.md", D, "13:59")
    lo = root / "apps" / "live" / "data" / "reports" / "主账户" / D
    lo.mkdir(parents=True, exist_ok=True)
    (lo / "操作单.json").write_text('{"schema":1}', encoding="utf-8")
    adv = root / "vault" / "90-日志" / "建议"
    adv.mkdir(parents=True, exist_ok=True)
    (adv / ("%s-600000.SH-1.json" % D)).write_text(json.dumps(
        {"schema": 1, "code": "600000.SH", "dir": "long"}, ensure_ascii=False), encoding="utf-8")
    return D, D1


def self_test() -> tuple:
    """夹具负例自证 —— **不碰真库**（--root 走临时目录）。→ (rc, fails, n_checks)"""
    tmp = Path(tempfile.mkdtemp(prefix="复盘自检_"))
    fails: list = []
    n = 0

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal n
        n += 1
        if not cond:
            fails.append("%s%s" % (name, ("（%s）" % detail) if detail else ""))

    # 「未到出片时点」判据要能双向证伪 ⇒ 夹具必须能把"现在"钉死（`DEF-20261101-03`）
    def _at_hhmm(hh: int, mm: int) -> datetime:
        return datetime.combine(_today(), _dtime(hh, mm)).replace(tzinfo=CST)

    def _noon() -> datetime:
        return _at_hhmm(12, 0)

    # 🔴 2026-11-16（E1 改判「投递时点」）：判据现在要读 DSH 定时任务库 ⇒ **自检不许依赖真库**
    #    （真库只留最近 ~11 条投递记录，滚走那天自检就随机红/绿）。用临时库把投递钉死在 03:00。
    _store_prev = os.environ.get("ADATA_SCHEDULE_STORE")

    def _utc3(_d: str) -> str:
        """本地 `_d` 的 03:00 → 库里的 UTC `…Z` 形态（防坑①：库里是 UTC，naive 解析会偏一天）。"""
        return (datetime.combine(date.fromisoformat(_d), _dtime(3, 0)).replace(tzinfo=CST)
                .astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")

    try:
        D, D1 = _fixture(tmp)
        # 🔴 2026-10-16：本脚本新加了「对话索引」判据 ⇒ 夹具必须也造它（否则 ⑨/⑭b 两条自检自己红）。
        for _d in (D, D1):
            _dp = tmp / "报告" / "复盘" / _d / "对话索引.md"
            _dp.parent.mkdir(parents=True, exist_ok=True)
            _dp.write_text("# 对话索引 · %s\n\n%s" % (_d, '（夹具占位：对话索引 ' * 20) + "）\n",
                           encoding="utf-8")
            # 🔴 2026-10-17：本轮新加「会话收尾」判据 ⇒ 夹具同样要造它（否则 ⑨/⑭b 两条自检自己红）。
            #    五节标题 + 生成行是判据的**结构**要求，此处按判据口径造一份最小的合规件。
            (tmp / "报告" / "复盘" / _d / "会话收尾.md").write_text(
                "# 会话收尾清单 · %s\n\n## 〇 读数与规模\n%s\n\n## ① 待办（未完成任务）\n_（夹具）_\n\n"
                "## ② 脚本/命令/调用里的错误（按粗因）\n_（夹具）_\n\n## ③ 技能触发面（当天被调）\n_（夹具）_\n\n"
                "## ④ 缺陷单 open\n_（夹具）_\n\n生成 2026-01-01T00:00:00+08:00\n"
                % (_d, "| 量 | 值 |\n|:--|:--|\n" + "填充" * 120), encoding="utf-8")
        root = tmp
        # 投递面夹具：复盘卡（cron `0 3 * * *`）在 D、D1 各投递一次本地 03:00 ⇒ ⑨/⑪ 的体检判据有据可判。
        _fix_store = tmp / "_schedule_夹具.json"
        _fix_store.write_text(json.dumps({"tables": {"tasks": {"schedule-fix-0001": {
            "record": {"id": "schedule-fix-0001", "kind": "cron", "title": "系统复盘（幕僚轮）",
                       "expression": "0 3 * * *", "timeZone": "Asia/Shanghai"},
            "target": {"kind": "new", "create": {"cwd": str(root)}},
            "deliveryHistory": {"records": [
                {"scheduledAt": _utc3(D), "deliveredAt": _utc3(D)},
                {"scheduledAt": _utc3(D1), "deliveredAt": _utc3(D1)},
            ], "earlierRecordsUnavailable": False, "earlierRecordsPruned": False}}}}},
            ensure_ascii=False), encoding="utf-8")
        os.environ["ADATA_SCHEDULE_STORE"] = str(_fix_store)
        # ── ⑯ 判断篇新鲜度（2026-10-22 收严）：**近 2 个有活动日**缺判断篇一律判红 ──────────
        #   现场：2026-10-20 有活动但 `报告\复盘\2026-10-20\` 整个目录不存在，旧口径只对
        #   最新有活动日（10-21）判红 ⇒ 中间日掉档只 WARN ⇒ 静默腐烂。
        #   夹具：造出"两天都有活动、两天都没判断篇" ⇒ 新口径必须两条都红（旧口径只有 1 条）。
        D2 = (_today() - timedelta(days=2)).isoformat()
        _mklog(root / "logs" / D2 / ("%s-100000-9-演示脚本.jsonl" % D2.replace("-", "")), [
            {"schema": 1, "ts": D2 + "T10:00:00.000+08:00", "level": "INFO", "logger": "演示脚本",
             "event": "run.start", "msg": "开始", "run_id": "r-d2", "seq": 1},
            {"schema": 1, "ts": D2 + "T10:00:01.000+08:00", "level": "INFO", "logger": "演示脚本",
             "event": "run.finish", "msg": "结束 rc=0", "run_id": "r-d2", "seq": 2, "rc": 0},
        ])
        _fr0 = check_freshness(root, 3, now=_noon())          # 出片时点之后判 ⇒ 缺就算缺
        chk("⑯ 近 2 个有活动日都缺判断篇 ⇒ 两条都判红（旧口径只红最新那天）",
            len(_fr0["fails"]) >= 2, str(_fr0))
        # ── ⑯c~⑯e 复盘域「未到出片时点」双向判据（缺陷单 DEF-20261101-03，2026-11-01 加）─────────
        #   现场：02:10 质检轮的全量门禁每天判红，因为「昨天」的产物由**今天 03:00** 那轮才产出。
        #   判据必须能两向证伪：① 02:10 ⇒ 昨日不计缺（但仍可见）；② 12:00 ⇒ 同形态必红（没被洗白）。
        _fr_pre = check_freshness(root, 3, now=_at_hhmm(2, 10))
        chk("⑯c 02:10（未到出片时点）⇒ 昨日缺判断篇**不判红**、且进 `pending` 可见",
            not any(x.startswith(D) for x in _fr_pre["fails"])
            and any(x.startswith(D) for x in _fr_pre.get("pending") or []),
            str(_fr_pre))
        chk("⑯d 02:10 也**不许洗白更早的日**：中间日 D2 仍判红（掉两档照样报警）",
            any(x.startswith(D2) for x in _fr_pre["fails"]), str(_fr_pre["fails"]))
        chk("⑯e 12:00（已过出片时点）⇒ 同一形态**必须红**（证明 ⑯c 不是永久放宽）",
            any(x.startswith(D) for x in _fr0["fails"]), str(_fr0["fails"]))
        # 会话收尾 / 对话索引 必须走**同一份** due（验收 ③）：两条判据各测"未到时点不红 / 过了必红"
        _pend_root = root / "_pending_夹具"
        _pend_root.mkdir(parents=True, exist_ok=True)
        chk("⑯f 02:10：缺 `会话收尾.md`/`对话索引.md` ⇒ 不判红（未到出片时点）",
            check_wrap(_pend_root, [D], now=_at_hhmm(2, 10)) == []
            and check_dialog_index(_pend_root, [D], now=_at_hhmm(2, 10)) == [])
        chk("⑯g 12:00：同一形态 ⇒ 两条都必红（能变红）",
            any("缺 `会话收尾.md`" in x for x in check_wrap(_pend_root, [D], now=_noon()))
            and any("缺 `对话索引.md`" in x for x in check_dialog_index(_pend_root, [D], now=_noon())))
        # ── ㉚ 薄判断篇判据（`IMP-20261031-05`，2026-11-01 落地）：近 7 天任何一篇 <5 节或缺「机制迭代」⇒ WARN
        _jq = root / "_judge_q_夹具"
        _jq_ok = "\n".join("## %s 小节\n正文\n" % _x
                           for _x in ("① 结论", "② 做了什么", "③ 我犯的错", "④ 系统缺陷", "⑤ 技能",
                                      "⑥ 模式", "⑦ 遗留", "⑧ 未验证", "⑨ 机制迭代"))
        for _dd, _tt in (((_today() - timedelta(days=3)).isoformat(), _jq_ok),
                         ((_today() - timedelta(days=4)).isoformat(), "## ① 结论\n太薄了\n")):
            _pp = _jq / REPORT_SUB / _dd / "复盘.md"
            _pp.parent.mkdir(parents=True, exist_ok=True)
            _pp.write_text(_tt, encoding="utf-8")
        _jw = check_judge_quality(_jq, 7)
        chk("㉚ 薄判断篇（1 节）必 WARN，九节齐全那篇不报",
            len(_jw) == 1 and _jw[0].startswith((_today() - timedelta(days=4)).isoformat()), str(_jw))
        chk("㉚b 判断篇**不存在**的日子不由本判据报（避免与 freshness 重复报）",
            all(not x.startswith((_today() - timedelta(days=5)).isoformat()) for x in _jw), str(_jw))
        for _n in ("复盘.md", "证据.md", "证据.json"):       # 只补最新那天
            _p = root / "报告" / "复盘" / D / _n
            _p.parent.mkdir(parents=True, exist_ok=True)
            _p.write_text("夹具\n", encoding="utf-8")
        _fr1 = check_freshness(root, 3, now=_noon())
        chk("⑯b 只补最新那天、中间日仍缺 ⇒ **仍判红**（这就是 2026-10-20 掉档的现场）",
            len(_fr1["fails"]) == 1 and _fr1["fails"][0].startswith(D2), str(_fr1))
        for _n in ("复盘.md", "证据.md", "证据.json"):       # 补上中间日 ⇒ 后续 ⑨/⑭b 的"全绿"前提
            _p = root / "报告" / "复盘" / D2 / _n
            _p.parent.mkdir(parents=True, exist_ok=True)
            _p.write_text("夹具\n", encoding="utf-8")
        # ⑥b 归档 junction 夹具（2026-10-24）：源在别处、mtime=今天，但它不是"本日留痕"
        _arc = root / "_归档源" / "已归档_演示"
        _arc.mkdir(parents=True, exist_ok=True)
        (_arc / "old.md").write_text("# 归档证据\n", encoding="utf-8")
        _touch(_arc / "old.md", D, "16:10")
        # 🔴 `encoding=` 必须显式给：Windows 下 `text=True` 缺省会按 locale（cp936）解码子进程输出，
        #    而 `cmd /c mklink` 在 UTF-8 代码页下吐 UTF-8 中文 ⇒ `_readerthread` 抛 UnicodeDecodeError
        #    （2026-10-26 08:40~09:22 实测 8 次，全部来自本行 ⇒ 每次跑自检都在日志里砸 ERROR）。
        #    判据 = `scan_text_encoding()`（体检 ⑱），本条只是它的第 1 个现场。
        _jr = subprocess.run(["cmd", "/c", "mklink", "/J",
                              str(root / "工作区" / "已归档_演示"), str(_arc)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        ev = build_evidence(root, D, tmp / "vault")
        # ① 运行账本：rc≠0 与未收尾都被抓到
        chk("① rc≠0 必须进 failed", any(r.get("command") == "坏脚本" for r in ev["runs"]["failed"]),
            json.dumps(ev["runs"]["failed"], ensure_ascii=False)[:200])
        chk("① 未收尾必须进 unfinished", any(r.get("command") == "崩溃" for r in ev["runs"]["unfinished"]))
        chk("① ERROR 事件被抓到", ev["runs"]["n_errors"] >= 1)
        # ② 操作按模式分组 + 边界（夹具：edit + 失败 pwsh + 跨目录乱序 write + 3 条重试 pwsh = 开发 6）
        chk("② 开发模式操作数 = 6", ev["modes"].get("开发", {}).get("n") == 6,
            str({k: v.get("n") for k, v in ev["modes"].items()}))
        chk("② 生产模式操作数 = 1", ev["modes"].get("生产", {}).get("n") == 1)
        chk("② 窗口外（次日 00:10）的 op 不得计入", ev["activity"]["n_ops"] == 7,
            "n_ops=%s" % ev["activity"]["n_ops"])
        chk("② 失败操作被抓到", ev["modes"].get("开发", {}).get("fail") == 1)
        # ②b 轨迹（全量调用）：按调用时刻算，窗口外的一条必须排除（夹具：2 原有 + 5 新增 = 7）
        chk("②b 轨迹调用按天计数（窗口外不计）",
            ev["activity"]["n_trace_calls"] == 7 and ev["modes"]["开发"]["n_calls"] == 7,
            "trace=%s modes=%s" % (ev["activity"]["n_trace_calls"],
                                   {k: v.get("n_calls") for k, v in ev["modes"].items()}))
        chk("②b 会话行的轨迹调用数进了归档视图", ev["sessions"]["开发"]["n_calls"] == 7)
        # ③ 系统本体改动按模式归属（台账来源 + 轨迹来源都算）
        chk("③ 开发侧系统文件被抓到（台账来源）", "scripts/v2/demo.py" in ev["dev"]["system_files"],
            str(ev["dev"]["system_files"]))
        chk("③ 开发侧系统文件被抓到（轨迹来源）", "scripts/v2/demo2.py" in ev["dev"]["system_files"],
            str(ev["dev"]["system_files"]))
        # ④ 模式标签：ptc 不许当"未选"，快照值带 *
        chk("④ PTC 必须显示为 PTC*（不是未选/占位）", "PTC*" in ev["sessions"], str(list(ev["sessions"])))
        # ⑤ 缺陷单 / 已知异常 / 机械台账
        chk("⑤ 缺陷单被发现", any("缺陷单_演示缺陷" in x["path"] for x in ev["defects"]))
        chk("⑤ 已知异常登记被读入", ev["known_anomalies"][0]["id"] == "KE-000")
        chk("⑤ 机械台账 verdict 被读入", ev["machine"] and ev["machine"][0]["verdict"] == "FAIL")
        # ⑥ 生产侧：回测产物 / 操作单 / 知识库建议
        chk("⑥ 回测产物被发现", any(x["dir"] == "demo_strategy" for x in ev["prod"]["backtests"]))
        chk("⑥ 实盘操作单被发现", any("操作单.json" in x for x in ev["prod"]["live_orders"]))
        chk("⑥ 知识库建议台账被发现", len(ev["prod"]["kb_advice"]) == 1, str(ev["prod"]["kb_advice"]))
        chk("⑥ 工作区留痕（当天改动）被发现",
            any(w["task"].startswith("演示任务") and w["files_today"] >= 2 for w in ev["dev"]["workspace"]),
            str(ev["dev"]["workspace"]))
        # ⑥b 归档 junction：mtime=建链接日，但它是归档不是留痕（2026-10-24，能变红的回归）
        if _jr.returncode == 0:
            chk("⑥b 归档 junction 不计入工作区留痕",
                not any(w["task"] == "已归档_演示" for w in ev["dev"]["workspace"]),
                str([w["task"] for w in ev["dev"]["workspace"]]))
        else:
            chk("⑥b 归档 junction 不计入工作区留痕（跳过：mklink 不可用）", True, "")
        # ⑥c/⑥d/⑥e 生产侧口径（2026-10-30，IMP-20261016-23 + IMP-20261016-24）
        #    把 `_is_fixture_dir` 过滤删掉 ⇒ ⑥c 必红；把 `_prod_summary_line` 的零值分支删掉 ⇒ ⑥e 必红。
        chk("⑥c `t_*` 夹具产物单独成栏、**不计入**生产产出",
            any(x["dir"] == "t_cli_managed" for x in ev["prod"].get("fixtures") or [])
            and not any(x["dir"] == "t_cli_managed" for x in ev["prod"]["backtests"]),
            str({"fixtures": [x["dir"] for x in ev["prod"].get("fixtures") or []],
                 "backtests": [x["dir"] for x in ev["prod"]["backtests"]]}))
        chk("⑥e 只有夹具时总账必须是「服务产出 = 0」（生产侧为零不被静默吞掉）",
            "当日服务产出 = 0" in _prod_summary_line(
                {"backtests": [], "alpha_runs": [], "live_orders": [], "kb_advice": [],
                 "fixtures": [{"dir": "t_cli_managed", "files_today": 99}]})
            and ev["prod"].get("service_output_zero") is False,
            _prod_summary_line({"backtests": [], "alpha_runs": [], "live_orders": [], "kb_advice": []})[:80])
        # ⑦ 渲染 + 落盘
        md = render_evidence_md(ev)
        chk("⑦ 人读证据包含关键节", all(k in md for k in ("读数", "运行账本", "改进台账", "看不到的")))
        # ⑥d（真正的断言，要用渲染后的 md）：夹具那天有 demo_strategy + 操作单 + 建议台账 = 3
        chk("⑥d 服务产出总账行出现在 §五（有产物 ⇒ 显式 3，且不是 = 0）",
            "当日服务产出 = 3" in md and "当日服务产出 = 0" not in md,
            [ln for ln in md.splitlines() if "服务产出" in ln][:2])
        jp, mp = write_evidence(root, ev)
        chk("⑦ 证据包落盘", jp.is_file() and mp.is_file())

        # ⑧ 台账：add 缺必填 ⇒ bad_args 且不落盘
        before = ledger_path(root).exists()
        ns = argparse.Namespace(action="add", mode="dev", title="缺验收", action_txt="做点事",
                                accept="", evidence="", ref="", severity="mid", date=D, json=True)
        rc = cmd_台账(root, ns)
        chk("⑧ add 缺 --accept ⇒ rc=2 且不落盘", rc == 2 and ledger_path(root).exists() == before)
        ns2 = argparse.Namespace(action="add", mode="dev", title="夹具改进项", action_txt="改 X",
                                 accept="跑 复盘.py 体检 rc=0", evidence="证据", ref="scripts/v2/复盘.py",
                                 severity="high", date=D, json=True)
        chk("⑧ add 正例 rc=0", cmd_台账(root, ns2) == 0)
        items, bad = ledger_load(root)
        chk("⑧ 台账 id 形如 IMP-<日期>-NN 且无坏行",
            items and re.match(r"^IMP-\d{8}-\d{2}$", items[0]["id"]) and not bad, str(bad))
        tid = items[0]["id"]
        chk("⑧ close 缺 --note ⇒ rc=2", cmd_台账(root, argparse.Namespace(
            action="close", id=tid, note="", why="", json=True)) == 2)
        chk("⑧ close 未知 id ⇒ rc=1", cmd_台账(root, argparse.Namespace(
            action="close", id="IMP-19700101-99", note="x", why="", json=True)) == 1)
        chk("⑧ close 正例 ⇒ status=done", cmd_台账(root, argparse.Namespace(
            action="close", id=tid, note="已修，判据转绿", why="", json=True)) == 0)
        items2, _ = ledger_load(root)
        chk("⑧ close 后状态与闭环时间都落了", items2[0]["status"] == "done" and items2[0]["closed"])
        chk("⑧ 台账人读视图重生成", (root / REPORT_SUB / LEDGER_MD).is_file())
        chk("⑧ 重复 close 必须被拒（不许改写历史）", cmd_台账(root, argparse.Namespace(
            action="close", id=tid, note="再来一次", why="", json=True)) == 1)
        # ⑧f 顺延上限（2026-10-30 机制迭代）：reaffirm 是唯一"不产生动作"的表态 ⇒ 最多 2 次，
        #    第 3 次必须做(approved)或不做(drop)。负例化身：把上限判断删掉 ⇒ 本条由 1 变 0（必红）。
        ns_r = argparse.Namespace(action="add", mode="dev", title="夹具顺延项", action_txt="以后做",
                                  accept="跑 复盘.py 体检 rc=0", evidence="证据", ref="",
                                  severity="mid", date=D, json=True)
        cmd_台账(root, ns_r)
        _it, _ = ledger_load(root)
        rid = [x["id"] for x in _it if (x.get("title") or "") == "夹具顺延项"][-1]
        _r = []
        for _i in range(3):
            _r.append(cmd_台账(root, argparse.Namespace(
                action="reaffirm", id=rid, why="下一步第一步：先量一次基线再排期（夹具理由足够长）",
                review_by="2099-01-%02d" % (_i + 1), json=True)))
        chk("⑧f 顺延最多 2 次，第 3 次必须被拒（rc 序列 0,0,1）", _r == [0, 0, 1], str(_r))
        _it2, _ = ledger_load(root)
        _rr = next((x for x in _it2 if x.get("id") == rid), {})
        chk("⑧f 顺延次数落账（reaffirm_n=2）且复核日被推到最后一档",
            int(_rr.get("reaffirm_n") or 0) == 2 and _rr.get("review_by") == "2099-01-02",
            str({k: _rr.get(k) for k in ("reaffirm_n", "review_by")}))
        # 清掉夹具项：它已 reaffirm_n=2，留着会让后面的 ⑨/⑭b/⑭e 看见"顺延满 2 次"⇒ 假红
        cmd_台账(root, argparse.Namespace(action="drop", id=rid, why="夹具清理：本条只为验顺延上限", json=True))

        # ⑧g 投递→首步（`IMP-20261019-02` 的 E1）：**2026-11-16 老板拍板改判「投递时点」**后的五档。
        #    旧口径的负例（09:30/10:10 白天补跑 ⇒ 红）**必须翻转成绿** —— 那正是老板拍板放松的那一条；
        #    但「真漏跑 / 没投递 / 投递在白天 / 跑了一半 / rc≠0」五条护栏**一条都不许丢**。
        _noon2 = _noon()

        def _hdel(day: str, hhmm: str = "03:00") -> dict:
            """投递面夹具：`day` 的 03:00 卡在 `hhmm` 投出（本地裸时间 = 库里 UTC 记录转本地后的形态）。"""
            return {"records": [{"scheduled": day + "T03:00:00", "delivered": day + "T" + hhmm + ":00"}],
                    "err": None, "pruned": False, "first_day": day}

        def _wrap(start_hhmm: str, rc: int = 0, run_id: str = "r-1", day: str | None = None,
                  finish: bool = True) -> list:
            """一对「会话收尾」run.start/run.finish（ts 用 D+1 的本地 +08:00）。"""
            recs = [{"schema": 1, "ts": D1 + "T" + start_hhmm + ":00.000+08:00", "level": "INFO",
                     "logger": "复盘", "event": "run.start", "msg": "开始", "run_id": run_id, "seq": 1,
                     "data": {"argv": ["会话收尾", "--date", day or D]}}]
            if finish:
                recs.append({"schema": 1, "ts": D1 + "T" + start_hhmm + ":20.000+08:00", "level": "INFO",
                             "logger": "复盘", "event": "run.finish", "msg": "结束 rc=%d" % rc,
                             "run_id": run_id, "seq": 2, "rc": rc})
            return recs

        chk("⑧g 正例：投递 03:00 + 窗口内跑完「会话收尾」rc=0 ⇒ 不报红",
            check_handoff_first_step(root, [D], now=_noon2, deliveries=_hdel(D1)) == [],
            str(check_handoff_first_step(root, [D], now=_noon2, deliveries=_hdel(D1))))
        _h = Path(tempfile.mkdtemp(prefix="复盘首步_"))
        (_h / "logs" / D1).mkdir(parents=True, exist_ok=True)

        def _handoff_case(recs: list, deliveries=None) -> list:
            for _f in (_h / "logs" / D1).glob("*.jsonl"):
                _f.unlink()
            _mklog(_h / "logs" / D1 / "x-030000-1-复盘.jsonl", recs)
            return check_handoff_first_step(_h, [D], now=_noon2,
                                            deliveries=_hdel(D1) if deliveries is None else deliveries)

        # 正/负例：判读档也要断言（只断言"红不红"会漏掉"分错档"这类静默错）
        _r0 = _handoff_case(_wrap("03:05"))
        _s0 = classify_handoff(_h, [D], now=_noon2, deliveries=_hdel(D1))
        chk("⑧g 正例②：投递 03:00 + 03:05 跑完 rc=0 ⇒ 判读档 = 全绿",
            _r0 == [] and len(_s0) == 1 and _s0[0]["state"] == "全绿", str((_r0, _s0)))
        # 🔴 老板 2026-11-16 拍板的现场形态：11-14 10:10 补位（旧口径判「晚于夜间窗口」的那条）
        _r1 = _handoff_case(_wrap("10:10"))
        _s1 = classify_handoff(_h, [D], now=_noon2, deliveries=_hdel(D1))
        chk("⑧g 翻转：投递 03:00 + **10:10 白天补位** rc=0 ⇒ 不再判红，但 WARN 点名补位时刻",
            _r1 == [] and len(_s1) == 1 and _s1[0]["state"] == "全绿（补位）"
            and "10:10" in (_s1[0]["warn"] or "") and "投递时点" in (_s1[0]["warn"] or ""),
            str((_r1, _s1)))
        _r2 = _handoff_case([])
        chk("⑧g 负例①（真漏跑）：投递在夜间档但当日一次都没跑 ⇒ 判红",
            len(_r2) == 1 and "真漏跑" in _r2[0], str(_r2))
        _r3 = _handoff_case(_wrap("03:05"), deliveries=[])
        chk("⑧g 负例②（没投递）：库里没有该日投递记录 ⇒ 判红（不是补位问题）",
            len(_r3) == 1 and "根本没投递" in _r3[0], str(_r3))
        _r4 = _handoff_case(_wrap("03:05"), deliveries=_hdel(D1, "10:00"))
        chk("⑧g 负例③（投递在白天）：收尾 03:05 跑完也没用 ⇒ 判红并点名实际投递时刻",
            len(_r4) == 1 and "投递在白天" in _r4[0] and "10:00" in _r4[0], str(_r4))
        _r5 = _handoff_case(_wrap("03:05", finish=False))
        chk("⑧g 负例④：起了没收尾（无配对 run.finish）⇒ 判红",
            len(_r5) == 1 and "没有配对" in _r5[0], str(_r5))
        _r6 = _handoff_case(_wrap("03:05", rc=1, run_id="r-bad"))
        chk("⑧g 负例⑤：当日跑完但 rc≠0 ⇒ 判红",
            len(_r6) == 1 and "rc=1" in _r6[0], str(_r6))
        _r7 = _handoff_case(_wrap("03:05", day=(_today() - timedelta(days=5)).isoformat()))
        chk("⑧g 边界：`--date` 指向别的一天 ⇒ 对 D 不算（不许张冠李戴）",
            len(_r7) == 1 and "真漏跑" in _r7[0], str(_r7))
        _r8 = classify_handoff(_h, [D], now=_noon2,
                               deliveries={"records": [], "err": None, "pruned": True, "first_day": None})
        chk("⑧g 边界：库里记录已 prune（无 occurrence 可比）⇒ 不判红也不判绿，必须 WARN",
            not any(x.get("fail") for x in _r8) and _r8 and _r8[0]["state"] == "无法判定"
            and "prune" in (_r8[0]["warn"] or ""), str(_r8))
        _r9 = _handoff_case(_wrap("03:05"),
                            deliveries={"records": [], "err": "FileNotFoundError: x", "src": "夹具"})
        chk("⑧g 边界：投递库读不到 ⇒ fail-closed 判红（不许无证据变绿）",
            len(_r9) == 1 and "fail-closed" in _r9[0], str(_r9))
        chk("⑧g 边界：未到出片时点（now < review_due_at(D)）⇒ 不判红",
            check_handoff_first_step(_h, [D], now=review_due_at(D) - timedelta(minutes=5),
                                     deliveries=_hdel(D1)) == [])
        # 投递面解析（`复盘日报.md` §10 坑①）：库里的 `…Z` 是 UTC，naive 解析会让目标日**偏一天**
        _st = tmp / "_schedule_unit.json"
        _z = (datetime.combine(date.fromisoformat(D1), _dtime(3, 0)).replace(tzinfo=CST)
              .astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")
        _st.write_text(json.dumps({"tables": {"tasks": {"schedule-fix": {
            "record": {"id": "schedule-fix", "kind": "cron", "title": "系统复盘（幕僚轮）",
                       "expression": "0 3 * * *", "timeZone": "Asia/Shanghai"},
            "target": {"kind": "new", "create": {"cwd": str(root)}},
            "deliveryHistory": {"records": [{"scheduledAt": _z, "deliveredAt": _z}]}}}}}), encoding="utf-8")
        _ld = load_review_deliveries(_st)
        chk("⑧g 投递面解析：UTC `…Z` 必须转成本地同一天 03:00（偏一天就是坑①复发）",
            _ld["err"] is None and len(_ld["records"]) == 1
            and _ld["records"][0]["delivered"] == datetime.combine(date.fromisoformat(D1), _dtime(3, 0))
            and _ld["first_day"] == D1, str({k: _ld.get(k) for k in ("err", "first_day")}))
        _st2 = tmp / "_schedule_nocard.json"
        _st2.write_text(json.dumps({"tables": {"tasks": {}}}), encoding="utf-8")
        chk("⑧g 投递面解析：库里没有「复盘」卡 ⇒ err 非空（调用方据此 fail-closed）",
            "没找到" in (load_review_deliveries(_st2)["err"] or ""), str(load_review_deliveries(_st2)))

        # ⑨ 体检：缺判断篇 ⇒ 红；补上 ⇒ 绿（with_self_test=False：避免自检↔体检互递归）
        a = argparse.Namespace(days=3, json=True)
        rc_fail = cmd_体检(root, a, with_self_test=False)
        chk("⑨ 有活动日缺判断篇 ⇒ 体检 rc=1", rc_fail == 1)
        # 🔴 2026-10-17：新判据要求判断篇含「会话阅读」节 + 真 sid ⇒ 夹具同步造。
        (root / REPORT_SUB / D / "复盘.md").write_text(
            "# 判断篇\n\n## 会话阅读\n\n- `deadbeef` 夹具：读了第 1~20 行（占位）\n",
            encoding="utf-8")
        chk("⑨ 判断篇补齐 ⇒ 体检 rc=0", cmd_体检(root, a, with_self_test=False) == 0)
        # ⑩ 台账坏行 ⇒ 体检必须红（否则"静默降级"会从这里爬进来）
        with ledger_path(root).open("a", encoding="utf-8") as fh:
            fh.write("{不是 JSON\n")
        chk("⑩ 台账坏行 ⇒ 体检 rc=1", cmd_体检(root, a, with_self_test=False) == 1)
        # ⑪ 无活动日不得误报（防长期假红）
        empty = tmp / "empty"
        empty.mkdir()
        chk("⑪ 无活动 ⇒ 体检不因缺日报判红", cmd_体检(empty, a, with_self_test=False) == 0)
        # ⑫ 日报：无活动日 ⇒ rc=1（rejected，别假装有内容）
        chk("⑫ 无活动日跑日报 ⇒ rc=1", cmd_日报(empty, argparse.Namespace(
            date=D, json=True, no_write=True, vault=str(tmp / "vault"))) == 1)
        # ⑬ 门禁入口必须**默认**带自检（否则判据变成"只查新鲜度"，脚本烂了也不红）
        import inspect
        chk("⑬ 体检缺省 with_self_test=True（门禁入口带自检）",
            inspect.signature(cmd_体检).parameters["with_self_test"].default is True)

        # ⑯ 工作树判据（IMP-20261016-01）—— 2026-10-19 实测：该判据此前是**空壳**（读取点存在、
        #    产出点从来没有）⇒ 证据包永远报「未提交 0 项」，而当天实际 22 文件 / 5543 行没提交。
        #    这里的负例必须让"退回空实现"立刻变红。
        gfix = tmp / "gitfix"
        gfix.mkdir()
        if shutil.which("git"):
            subprocess.run(["git", "init", "-q", str(gfix)], capture_output=True, timeout=60)
            f_old = gfix / "a.py"
            f_old.write_text("x = 1\n", encoding="utf-8")
            try:
                _mt = (datetime.now() - timedelta(days=1)).timestamp()
                os.utime(f_old, (_mt, _mt))
            except OSError:
                pass
            gd1 = git_dirty(gfix)
            chk("⑯ 跨天未提交 ⇒ 必须报出（空壳判据会在这里变红）",
                gd1["available"] and len(gd1["crossday"]) == 1, str(gd1)[:200])
            f_new = gfix / "b.py"
            f_new.write_text("y = 2\n", encoding="utf-8")
            gd2 = git_dirty(gfix)
            chk("⑯ 当天改的脏文件**不**计入跨天（防噪声）",
                len(gd2["crossday"]) == 1 and len(gd2["items"]) >= 2, str(gd2)[:200])
        else:
            chk("⑯ git 不可用 ⇒ 判据标 SKIP 而非误报", True, "no git")
        chk("⑰ 非 git 仓 ⇒ 工作树判据不报警（夹具/恢复场景）",
            git_dirty(tmp)["available"] is False)
        chk("⑰ scan_git 的返回必带 dirty 三键（防某个分支漏字段又变空壳）",
            all(k in scan_git(tmp, D) for k in ("dirty", "dirty_crossday", "dirty_available")))

        # ㉒ **子仓工作树**（2026-10-27 实测）：主仓干净 ≠ 工作树干净。10-26 全天 `apps/strategy`
        #    有 5 项未提交（4 个新策略文件 + README 15 行 = 生产会话的交付），而 体检/证据包/会话收尾
        #    三处**异口同声报 0 项** —— 判据没坏，是分母漏了三个独立仓。负例：退回"只扫主仓"这里必红。
        #    🔴 2026-11-11 起夹具改用 `apps/sim_train`：strategy / live / dsh_modes_preset 已 subtree 并入主仓，
        #    `SUB_REPOS` 只剩 sim_train —— 判据形态不变，只是拿剩下的那个真独立仓当夹具。
        gsub = tmp / "gitsub"
        if shutil.which("git"):
            sub = gsub / "apps" / "sim_train"
            sub.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", str(gsub)], capture_output=True, timeout=60)
            subprocess.run(["git", "init", "-q", str(sub)], capture_output=True, timeout=60)
            fu = sub / "crypto_new.py"
            fu.write_text("k = 1\n", encoding="utf-8")
            try:
                _mt2 = (datetime.now() - timedelta(days=1)).timestamp()
                os.utime(fu, (_mt2, _mt2))
            except OSError:
                pass
            gd3 = git_dirty(gsub)
            chk("㉒ 子仓（apps/sim_train）的脏文件必须报出，且路径带仓前缀",
                gd3["available"] and any("apps/sim_train/crypto_new.py" in x for x in gd3["items"])
                and gd3.get("by_repo", {}).get("apps/sim_train", 0) >= 1, str(gd3)[:260])
            chk("㉒ 子仓脏项也进「跨天未提交」（主仓干净时不能报 0）",
                len(gd3["crossday"]) >= 1, str(gd3.get("crossday"))[:200])
        else:
            chk("㉒ git 不可用 ⇒ 跳过（不误报）", True, "no git")
        # ㉓ 子进程文本编码反模式：正例必红、负例必绿（口径变了这里就红）
        efix = tmp / "encfix" / "scripts" / "v2"
        efix.mkdir(parents=True, exist_ok=True)
        (efix / "bad.py").write_text(
            "import subprocess\nsubprocess.run(['x'], capture_output=True, text=True)\n", encoding="utf-8")
        (efix / "good.py").write_text(
            "import subprocess\nsubprocess.run(['x'], text=True, encoding='utf-8', errors='replace')\n",
            encoding="utf-8")
        _hits = scan_text_encoding(tmp / "encfix")
        chk("㉓ text=True 缺 encoding 的调用必须被抓（正例）",
            len(_hits) == 1 and _hits[0].startswith("scripts/v2/bad.py"), str(_hits))
        chk("㉓ 带 encoding 的调用不得误报（负例）", all("good.py" not in h for h in _hits), str(_hits))

        # ㉔ **护栏放宽必须留痕**（2026-10-28 新增；现场 = `6fa282c` 把 t5 的 `_BOARD_SIGNED`
        #    扫进一个 subject 写「live_dryrun 三处假象」的提交，正文一字未提 ⇒ 护栏放宽在账面上不可见）。
        #    正例：加了白名单常量又没有 `[night-auth]` ⇒ 必报；负例：带 `[night-auth]`、以及
        #    "只加了普通代码（没有任何豁免常量）"⇒ 都不许误报。
        if shutil.which("git"):
            rfix = tmp / "relaxfix" / "scripts" / "v2" / "质检"
            rfix.mkdir(parents=True, exist_ok=True)
            repo = tmp / "relaxfix"

            def _gc(msg: str, path: Path, content: str) -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, timeout=60)
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                                "commit", "-q", "-m", msg], capture_output=True, timeout=60)

            subprocess.run(["git", "init", "-q", str(repo)], capture_output=True, timeout=60)
            _gc("chore: 初始化", repo / "README.md", "x\n")
            # 正例①：无留痕地新增豁免白名单
            _gc("fix(crypto): 演练工具三处假象",
                rfix / "t5_业务层.py",
                "_BOARD_SIGNED = {'.BJ': ('KE-004', '2026-11-22')}\n")
            _rl1 = scan_relax_trace(repo)
            chk("㉔ 无留痕地新增豁免白名单 ⇒ 必须报出（正例）",
                len(_rl1) == 1 and "白名单" in _rl1[0]["why"] and _rl1[0]["fresh"] is True,
                str(_rl1)[:240])
            _bad_hash = _rl1[0]["hash"] if _rl1 else ""
            # 负例①：同一文件随后有一条带 [night-auth] 的提交 ⇒ 该处放宽已被披露，不再报
            _gc("[night-auth] fix(qc): t5 已签字豁免（红线）",
                rfix / "t5_业务层.py",
                "_BOARD_SIGNED = {'.BJ': ('KE-004', '2026-11-22')}\n_OTHER = {'.SH': ('KE-9', '2026-12-01')}\n")
            chk("㉔ 同文件的放宽随后被 [night-auth] 提交披露 ⇒ 原提交不再报（负例，实测形态）",
                all(x["hash"] != _bad_hash for x in scan_relax_trace(repo)),
                str(scan_relax_trace(repo))[:240])
            # 负例②：只是普通代码追加（没有任何豁免常量）⇒ 不报
            _gc("fix(qc): 收紧判据（变严不需要留痕）", rfix / "t6.py", "fails.append('x')\n")
            chk("㉔ 变严类改动不得被当成放宽（负例，防红墙）",
                all("t6" not in x["why"] and "收紧" not in x["subject"]
                    for x in scan_relax_trace(repo)), str(scan_relax_trace(repo))[:200])
            # 正例②：缺口登记文件新增一行 = 一次把红降级的动作 ⇒ 必须留痕
            _gc("data: 登记公告缺口",
                repo / "_state" / "缺口账本" / "ann.json",
                '{"k": "2026-08-25", "missing": 5, "accepted": true}\n')
            _rl2 = scan_relax_trace(repo)
            _gap_hash = [x["hash"] for x in _rl2 if "缺口登记" in x["why"]]
            chk("㉔ 缺口登记新增一行而没留痕 ⇒ 必须报出（正例②）",
                len(_gap_hash) == 1, str(_rl2)[:240])
            # 负例③：事后补一条**追溯**提交（正文含「追溯留痕」+ 点名原 hash）⇒ 该条不再报
            _gc("chore(qc): 追溯留痕 —— 补 %s 的护栏放宽说明" % (_gap_hash[0] if _gap_hash else "-"),
                rfix / "t6.py", "fails.append('y')\n")
            chk("㉔ 事后追溯留痕点名原 hash ⇒ 原提交不再报（披露可以晚，不能没有）",
                all(x["hash"] not in _gap_hash for x in scan_relax_trace(repo)),
                str(scan_relax_trace(repo))[:240])
            chk("㉔ 并发写者读数：近 90 分钟有提交 ⇒ n>0（工作树读数是快照）",
                git_activity(repo)["n"] >= 1, str(git_activity(repo))[:160])
        else:
            chk("㉔ git 不可用 ⇒ 跳过（不误报）", True, "no git")

        # ⑲ **会话收尾自己的 git 读数**（2026-10-22 复盘实测的第二个空壳判据）：
        #    `build_wrap` 原实现从 `证据.json` 取 `dev.git.dirty`，而口径顺序是
        #    `会话收尾` → `日报` ⇒ 收尾跑时证据.json 不存在 ⇒ 结构性恒报 0 项。
        #    当天实测同一条命令：证据.json 缺失 ⇒ `git 脏 0`；补跑日报后再跑 ⇒ `git 脏 39`。
        #    负例要求：**没有 证据.json 时也必须报出脏项**（退回读证据.json 的实现会判 0 ⇒ 这里红）。
        gwrap = tmp / "gitwrap"
        (gwrap / "报告" / "复盘" / D).mkdir(parents=True, exist_ok=True)
        if shutil.which("git"):
            subprocess.run(["git", "init", "-q", str(gwrap)], capture_output=True, timeout=60)
            (gwrap / "dirty_x.py").write_text("z = 3\n", encoding="utf-8")
            ev_missing = not (gwrap / "报告" / "复盘" / D / "证据.json").is_file()
            wr = build_wrap(gwrap, D, external=False, with_audit=False)
            chk("⑲ 会话收尾在**无证据.json**时也报出 git 未提交（空壳判据会在这里变红）",
                ev_missing and wr["readings"]["n_git_dirty"] >= 1,
                "证据.json 缺失=%s readings=%s" % (ev_missing, wr["readings"].get("n_git_dirty")))
            chk("⑲ 报出的条目就是那条脏文件（不是随便编一个数）",
                any("dirty_x.py" in x for x in (wr.get("git_dirty") or [])),
                str(wr.get("git_dirty"))[:200])
        else:
            chk("⑲ git 不可用 ⇒ 跳过（不误报）", True, "no git")

        # ㉖ **群聊/团队口径**（DEF-20261202-01，2026-12-02）：
        #    DS Bot 群聊里的队友是**平级独立会话**（无 parentSession、无 spliced 回传）
        #    ⇒ 旧口径把「103 次 delegate_work」报成「回传 0」。这里用夹具轨迹钉死：
        #    ① 有 `delegate_work` 的会话必须被单列（段数/次数都对）；
        #    ② 只读工具（没派活）的会话**不许**被算进群聊栏；
        #    ③ 负例：把那段会话从输入拿掉 ⇒ 计数归 0（证明不是恒真）；
        #    ④ md 三行必须真渲染出来（读数对了、正文没接上 = 假绿）。
        #    🔴 性能（2026-12-02 修，Builder 报 17× 回归）：本段**不许**读真实原始流 ——
        #       `build_wrap` 默认会起 node 解 `~/.dsh/sessions/--E-A-data--`，按日期 3~60s
        #       （旧日期 `2026-10-15` 实测 57s/次，两次 = +120s）。夹具传 `with_stream=False`。
        #       为什么不改成只测纯函数 `group_delegate_sessions()`：本单的病灶恰恰是**接线**
        #       （函数写对了、主路径没接上才会报 0）；只测纯函数会重演「单测绿、主路径没接」，
        #       所以这里保留 `build_wrap` 的**真实接线**（by_sid → readings → md），只关掉最贵的那步。
        _GD = "2026-10-15"
        gwrap2 = tmp / "groupwrap"
        (gwrap2 / "报告" / "复盘" / _GD).mkdir(parents=True, exist_ok=True)
        gtr = gwrap2 / "dsh_sessions" / "轨迹"
        gtr.mkdir(parents=True, exist_ok=True)
        _glo, _ = _day_bounds(_GD)
        _gts = int(_glo.timestamp() * 1000) + 60_000
        (gtr / "session-groupA.jsonl").write_text(
            json.dumps({"time": _gts, "name": "delegate_work", "args": "{}"}) + "\n",
            encoding="utf-8")
        (gtr / "session-soloB.jsonl").write_text(
            json.dumps({"time": _gts, "name": "read", "args": "{}"}) + "\n",
            encoding="utf-8")
        _gw1w = build_wrap(gwrap2, _GD, external=False, with_audit=False, with_stream=False)
        _gw1 = _gw1w["readings"]
        chk("㉖ 群聊/团队：有 delegate_work 的会话被单列（1 段 / 1 次）",
            _gw1.get("n_group_sessions") == 1 and _gw1.get("n_group_delegate_work") == 1,
            str(_gw1.get("group_sessions"))[:200])
        chk("㉖ 只读会话（没派活）不被算进群聊栏",
            all("soloB" not in (g.get("id") or "") for g in (_gw1.get("group_sessions") or [])),
            str(_gw1.get("group_sessions"))[:200])
        _gmd1 = _wrap_render_md(_gw1w)
        chk("㉖ md 三行真渲染：栏 / 派活最多 / 口径说明（读数对但正文没接 = 假绿）",
            ("群聊/团队会话" in _gmd1) and ("**1 段 / 1 次**" in _gmd1)
            and ("不是 DSH 子代理" in _gmd1) and ("groupA" in _gmd1),
            ("命中栏=%s 次数行=%s 口径=%s"
             % ("群聊/团队会话" in _gmd1, "**1 段 / 1 次**" in _gmd1, "不是 DSH 子代理" in _gmd1)))
        (gtr / "session-groupA.jsonl").unlink()
        _gw2w = build_wrap(gwrap2, _GD, external=False, with_audit=False, with_stream=False)
        _gw2 = _gw2w["readings"]
        chk("㉖ 负例：拿掉该会话 ⇒ 群聊栏归 0（不是恒真）",
            _gw2.get("n_group_sessions") == 0 and _gw2.get("n_group_delegate_work") == 0,
            str(_gw2.get("group_sessions"))[:160])
        _gmd2 = _wrap_render_md(_gw2w)
        chk("㉖ 负例：md 也要写 0 段 / 0 次 + 明说「已扫轨迹、真没有派活」",
            ("**0 段 / 0 次**" in _gmd2) and ("真没有派活" in _gmd2),
            ("0段行=%s 已扫行=%s" % ("**0 段 / 0 次**" in _gmd2, "真没有派活" in _gmd2)))
        # ㉖b（2026-12-02 实修）：无审计证据时 md 那行 `%PY%` 曾被 `%` 格式化吃掉 ⇒
        #   `ValueError: unsupported format character 'P'`（夹具此前从不渲染 md，所以没暴露；
        #   生产上 audit 自愈失败时同样会崩）。修法 = 写成 `%%PY%%`。这条钉住它。
        chk("㉖b 无审计证据时 md 仍能渲染（`%PY%` 不许被 `%` 格式化吃掉）",
            ("%PY% .agents" in _gmd1) and ("这不是绿灯" in _gmd1),
            "命中=%s" % ("%PY% .agents" in _gmd1))

        # ⑭ 收尾判据（老板 2026-10-15：不想再看到"未实施的工单"）—— 已批项跨天必须红
        from datetime import date as _d
        T = _d(2026, 10, 15)
        y = "2026-10-14"
        co = check_closeout([
            {"id": "A1", "date": y, "status": "open", "kind": "approved", "title": "已批未做"},
            {"id": "A2", "date": "2026-10-15", "status": "open", "kind": "approved", "title": "今天刚批"},
            {"id": "A3", "date": y, "status": "open", "kind": "track", "title": "长期跟踪"},
            {"id": "A4", "date": y, "status": "blocked", "kind": "approved", "title": "卡外部",
             "note": "要老板决策；触发条件=他下次提这件事"},
            {"id": "A5", "date": y, "status": "done", "kind": "approved", "title": "做完了"},
            {"id": "A6", "date": y, "status": "open", "title": "无 kind 字段（老条目）"},
        ], today=T)
        chk("⑭ 已批未实施跨天 ⇒ 判红恰 1 条（且指名 A1）",
            len(co["reds"]) == 1 and "A1" in co["reds"][0], str(co["reds"]))
        chk("⑭ 当天刚批 / 已完成 / track / blocked 都不判红",
            not any(x in " ".join(co["reds"]) for x in ("A2", "A5", "A3", "A4")), str(co["reds"]))
        chk("⑭ 老条目缺 kind ⇒ 按 track 处理（不追溯判红，防上线即红一片）",
            any("A6" in w for w in co["warns"]), str(co["warns"]))

        # ⑭c track 超期读数（IMP-20261024-07，老板 2026-10-26 拍板"不许批量 drop、报超期率"）
        #     夹具刻意用**两个阈值交叉**的形态：最老一条 20 天（>14 ⇒ 超期）、一条 10 天（>3 但 ≤14）。
        #     负例化身：把 days 阈值调大到 30 ⇒ ⑭c-① 由真变假（超期 0），即"超期判据被调松"必红。
        _ov = check_track_overdue([
            {"id": "B1", "date": "2026-09-25", "status": "open", "kind": "track",
             "severity": "high", "title": "最老一条"},
            {"id": "B2", "date": "2026-10-05", "status": "open", "kind": "track",
             "severity": "mid", "title": "停滞但未超期"},
            {"id": "B3", "date": "2026-10-05", "status": "done", "kind": "track", "title": "做完了"},
            {"id": "B4", "date": "2026-09-25", "status": "open", "kind": "approved", "title": "已批"},
        ], today=T)
        chk("⑭c 超期(>14天) 恰 1 条且指名 B1（done/approved 不算）",
            _ov["n_overdue"] == 1 and _ov["overdue"][0]["id"] == "B1", str(_ov["overdue"]))
        chk("⑭c 停滞面(>3天) 含 B1+B2 = 2 条（超期率与停滞率分开报）",
            _ov["n_stale"] == 2 and _ov["n_track_open"] == 2, str(_ov["n_stale"]))
        chk("⑭c 阈值调大到 30 天 ⇒ 超期 0（判据可被证明是活的，不是恒真）",
            check_track_overdue([{"id": "B1", "date": "2026-09-25", "status": "open",
                                  "kind": "track"}], today=T, days=30)["n_overdue"] == 0)
        # ⑭c-④ **audit 必须只读**：台账文件字节级不变（它是"报欠账"的入口，
        #       一旦它自己会改台账，"逐条分类"就变成脚本替人签字 —— 红线①）。
        _lp = Path(ledger_path(root))
        _before = _lp.read_bytes() if _lp.is_file() else b""
        with contextlib.redirect_stdout(io.StringIO()):
            _rc_audit = cmd_台账(root, argparse.Namespace(action="audit", days=14, severity="",
                                                         limit=5, json=False))
        _after = _lp.read_bytes() if _lp.is_file() else b""
        chk("⑭c 台账 audit 只读（跑完台账字节不变）", _rc_audit == 0 and _before == _after,
            "rc=%s changed=%s" % (_rc_audit, _before != _after))

        # ⑭b CLI：--kind approved 落盘；block 缺"触发条件"必须拒（否则等于把事藏起来）
        ns3 = argparse.Namespace(action="add", mode="dev", title="已批的活", action_txt="今天做完",
                                 accept="做完并 close", evidence="", ref="", severity="high",
                                 kind="approved", date=y, json=True)
        chk("⑭b add --kind approved 落盘", cmd_台账(root, ns3) == 0)
        # 🔵 2026-10-28（IMP-20261027-04）：每条台账必须**带复核日**（缺省 登记日+14）；且过复核日
        #    的条目必须被 `check_track_overdue` 数出来 —— 否则"到期表态"是句空话。
        _it_l, _ = ledger_load(root)
        _one = next((x for x in _it_l if x.get("kind") == "approved"), {})
        chk("⑭e 台账项自带 `review_by`（缺省 = 登记日 +14 天）",
            bool(_one.get("review_by")) and _one["review_by"] > _one.get("date", ""),
            "%s → %s" % (_one.get("date"), _one.get("review_by")))
        _fake = [{"id": "IMP-19000101-01", "date": "2026-01-01", "kind": "track", "status": "open",
                  "severity": "high", "title": "假件"},
                 {"id": "IMP-19000101-02", "date": "2026-01-01", "kind": "track", "status": "open",
                  "severity": "low", "title": "假件2", "review_by": "2099-01-01"}]
        _to2 = check_track_overdue(_fake, today=date(2026, 10, 28))
        chk("⑭e 过复核日必须数得出来（老条目无字段 ⇒ 按 登记日+14 推；显式远期复核日不数）",
            _to2["n_past_review"] == 1 and _to2["past_review"][0]["id"] == "IMP-19000101-01",
            str(_to2["past_review"])[:180])
        # reaffirm：到期表态的第 4 条路 —— 顺延必须**写理由**且新复核日**必须晚于今天**（不许就地归零）
        _it3, _ = ledger_load(root)
        _tid = next((x.get("id") for x in _it3 if (x.get("status") or "open") == "open"), "")
        chk("⑭e reaffirm 缺 --why（<10 字）必须拒（不许无理由顺延）",
            cmd_台账(root, argparse.Namespace(action="reaffirm", id=_tid, why="回头再看",
                                             review_by="", json=False)) == 2)
        chk("⑭e reaffirm 复核日不许 ≤ 今天（就地归零 = 变相 drop）",
            cmd_台账(root, argparse.Namespace(action="reaffirm", id=_tid, why="理由够十个字了吧",
                                             review_by=_today().isoformat(), json=False)) == 2)
        _rc_re = cmd_台账(root, argparse.Namespace(action="reaffirm", id=_tid,
                                                  why="本轮无链窗口不足，下一步第一步先做 P0 部分", json=False))
        _it4, _ = ledger_load(root)
        _hit4 = next((x for x in _it4 if x.get("id") == _tid), {})
        chk("⑭e reaffirm 生效：复核日顺延 + note 留痕 + 仍 open",
            _rc_re == 0 and _hit4.get("status") == "open" and _hit4.get("review_by", "") > _today().isoformat()
            and "复核" in (_hit4.get("note") or ""), str(_hit4)[:200])
        # ㉕ 台账**并发写**不许丢行（2026-10-31 新增）：`ledger_save` 整份重写，而夜间两段自动化
        #    （02:10 质检落盘 + 03:00 复盘闭环）会同时 add 同一份 jsonl ⇒ 后写者用早先快照覆盖全文件。
        #    现场：2026-10-31 03:0x 两段会话确实同时在写（`改进台账.md` 在我列台账时被另一段刷新）。
        #    正例 = 磁盘上别人的行必须保留；负例（变异）= 关掉合并必须丢行（证明这条判据是活的）。
        _lroot = tmp / "ledgermerge"
        _lroot.mkdir(parents=True, exist_ok=True)
        _lp2 = Path(ledger_path(_lroot))
        _lp2.parent.mkdir(parents=True, exist_ok=True)

        def _lrow(_id: str, _title: str) -> dict:
            return {"id": _id, "created": _now_iso(), "date": y, "mode": "dev",
                    "status": "open", "kind": "track", "severity": "mid",
                    "title": _title, "action": "x", "accept": "x"}

        _foreign, _myrow = _lrow("IMP-19000102-77", "别人刚加的行"), _lrow("IMP-19000102-78", "我加的行")
        _lp2.write_text(json.dumps(_foreign, ensure_ascii=False) + "\n", encoding="utf-8")
        ledger_save(_lroot, [_myrow])
        _got = {x["id"] for x in ledger_load(_lroot)[0]}
        chk("㉕ 并发 add 不许丢别人的行（正例：磁盘上已有行必须保留）",
            _got == {_foreign["id"], _myrow["id"]}, str(sorted(_got)))
        _lp2.write_text(json.dumps(_foreign, ensure_ascii=False) + "\n", encoding="utf-8")
        ledger_save(_lroot, [_myrow], merge=False)
        _got2 = {x["id"] for x in ledger_load(_lroot)[0]}
        chk("㉕ 关掉合并就必须丢行（负例：这条判据能红，不是恒真）",
            _got2 == {_myrow["id"]}, str(sorted(_got2)))
        _same = _lrow("IMP-19000102-79", "同一 id 旧标题")
        _same2 = dict(_same, title="同一 id 新标题")
        chk("㉕ 同一 id 以内存版本为准（我的更新赢，不被磁盘旧值顶回去）",
            [x["title"] for x in _merge_ledger([_same], [_same2])] == ["同一 id 新标题"])
        # ㉖ 待办节的"假遗留"止血（2026-10-31）：**只写过 1 次 todo_write 的会话**，
        #    它报的"未完成"只是开局计划（IMP-20261019-04；实测 10-30 16/16 条全是这种）。
        chk("㉖ 单次写入的待办行必须打 `⚠单次写入`（正例）",
            _todo_status_cell({"status": "pending", "n_writes": 1}) == "pending ⚠单次写入")
        chk("㉖ 多次更新的会话不得误标（负例）",
            _todo_status_cell({"status": "in_progress", "n_writes": 3}) == "in_progress")
        chk("㉖ 单次写入行数必须数得出来（0/1/多次三档）",
            _count_single_writer_rows([{"n_writes": 1}, {"n_writes": 1}, {"n_writes": 2}]) == 2)
        # ㉖b **根治**（2026-11-02，IMP-20261019-04）：两类必须**分开计数**，不是只打标。
        #    现场：11-01 待办 35/35 条全来自单次写入的会话 ⇒ 混在一张表里，
        #    "今天还有什么没做完"被 35 条假遗留淹没。
        _sp_real, _sp_plan = _split_todo_rows(
            [{"n_writes": 1, "content": "开局计划"}, {"n_writes": 3, "content": "真遗留"},
             {"n_writes": 0, "content": "没写过"}])
        chk("㉖b 单次写入 ⇒ 进「开局计划快照」，多次更新 ⇒ 进「真遗留」（两类分开）",
            [x["content"] for x in _sp_real] == ["真遗留"]
            and sorted(x["content"] for x in _sp_plan) == ["开局计划", "没写过"])
        chk("㉖b 分开后**一条都不丢**（证据要留，结论才分）",
            len(_sp_real) + len(_sp_plan) == 3)
        chk("㉖b 全单次写入的会话 ⇒ 真遗留必须是 0（11-01 的形态：35/35）",
            _split_todo_rows([{"n_writes": 1}] * 35)[0] == [])
        # ㉗ blocked 的**出口**（2026-10-31）：触发条件达成后必须能回到 open ——
        #    否则只能"永远挂着"或 drop（= 把真问题删掉看 Warning 消失）。现场 = IMP-20261030-06。
        _blk = _lrow("IMP-19000102-80", "卡外部的一项")
        _blk.update(status="blocked", note="卡外部：等 X；触发条件=Y 达成")
        _lp2.write_text(json.dumps(_blk, ensure_ascii=False) + "\n", encoding="utf-8")
        chk("㉗ reopen 缺理由（<10 字）必须拒",
            cmd_台账(_lroot, argparse.Namespace(action="reopen", id="IMP-19000102-80",
                                              why="好了", json=False)) == 2)
        _rc_ro = cmd_台账(_lroot, argparse.Namespace(action="reopen", id="IMP-19000102-80",
                                                    why="触发条件已达成：X 在 10-30 真的做了，证据=commit",
                                                    json=False))
        _it_ro, _ = ledger_load(_lroot)
        _ro = next((x for x in _it_ro if x["id"] == "IMP-19000102-80"), {})
        chk("㉗ blocked 触发条件达成 ⇒ reopen 回 open 并留痕",
            _rc_ro == 0 and _ro.get("status") == "open" and "reopen" in (_ro.get("note") or "")
            and "closed" not in _ro, str(_ro)[:200])
        chk("㉗ 对 open 项再 reopen 必须拒（只能从 blocked 回，不许洗状态）",
            cmd_台账(_lroot, argparse.Namespace(action="reopen", id="IMP-19000102-80",
                                               why="再开一次试试看能不能过", json=False)) == 1)
        # ⑭f `台账 review`（2026-11-06 新增）：给 open|blocked 项**定/改复核日**。
        #    为什么要有它（现场，不是设想）：2026-11-06 03:0x 要给 7 条 blocked 项补复核日，
        #    三条老路**全被拒**（reaffirm 只收 open / block 不吃 review_by / drop 只收 open 且改状态）
        #    ⇒ 只剩"手改 改进台账.jsonl"= 绕过唯一写者（连 ㉕ 的并发合并也绕过）。
        #    下面 5 例 = 3 条负例（缺理由 / 日期 ≤ 今天 / 日期格式非法）+ 1 条终态负例 + 1 条正例。
        _rvb = (_today() + timedelta(days=14)).isoformat()
        _rv = _lrow("IMP-19000102-90", "卡外部、要补复核日的一项")
        _rv.update(status="blocked", note="卡外部：等 X；触发条件=Y 达成")
        _dn = _lrow("IMP-19000102-91", "已经 dropped 的一项")
        _dn.update(status="dropped", note="明确不做")
        _lp2.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (_rv, _dn)) + "\n",
                        encoding="utf-8")
        chk("⑭f review 缺 --why（<10 字）必须拒（不许无理由定复核日）",
            cmd_台账(_lroot, argparse.Namespace(action="review", id="IMP-19000102-90",
                                               review_by=_rvb, why="以后再", json=False)) == 2)
        chk("⑭f review 复核日 ≤ 今天必须拒（就地归零 = 变相 drop）",
            cmd_台账(_lroot, argparse.Namespace(action="review", id="IMP-19000102-90",
                                               review_by=_today().isoformat(),
                                               why="理由够十个字了吧再见", json=False)) == 2)
        chk("⑭f review 复核日格式非法必须拒（不许写 2026/12/01 这种）",
            cmd_台账(_lroot, argparse.Namespace(action="review", id="IMP-19000102-90",
                                               review_by="2026/12/01",
                                               why="理由够十个字了吧再见", json=False)) == 2)
        chk("⑭f review 对 dropped 必须 rejected（终态不许翻案，rc=1）",
            cmd_台账(_lroot, argparse.Namespace(action="review", id="IMP-19000102-91",
                                               review_by=_rvb,
                                               why="理由够十个字了吧再见", json=False)) == 1)
        _rc_rv = cmd_台账(_lroot, argparse.Namespace(
            action="review", id="IMP-19000102-90", review_by=_rvb, by="夹具",
            why="blocked 项补复核日：严重度 mid，等外部条件，到日子只看触发条件", json=False))
        _it_rv, _ = ledger_load(_lroot)
        _hit_rv = next((x for x in _it_rv if x["id"] == "IMP-19000102-90"), {})
        chk("⑭f review 正例：blocked 项复核日写入 + note 留痕（谁/何时/原值）+ 状态仍 blocked",
            _rc_rv == 0 and _hit_rv.get("review_by") == _rvb
            and _hit_rv.get("status") == "blocked"
            and "复核日" in (_hit_rv.get("note") or "") and "夹具" in (_hit_rv.get("note") or ""),
            str(_hit_rv)[:200])

        it3, _ = ledger_load(root)
        ap = [x for x in it3 if x.get("title") == "已批的活"]
        chk("⑭b kind=approved 写进了台账", ap and ap[0].get("kind") == "approved", str(ap[:1]))
        # ⑩ 往夹具账本里塞过坏行 ⇒ 这里先"治好"再验收尾判据（否则红的是坏行，不是收尾）
        ledger_save(root, it3)
        chk("⑭b 该条目跨天 ⇒ 体检判红（收尾判据真的接进了门禁入口）",
            cmd_体检(root, a, with_self_test=False) == 1)
        chk("⑭b block 缺 --why ⇒ rc=2", cmd_台账(root, argparse.Namespace(
            action="block", id=ap[0]["id"], why="", json=True)) == 2)
        chk("⑭b block 写了理由但没写触发条件 ⇒ rc=2", cmd_台账(root, argparse.Namespace(
            action="block", id=ap[0]["id"], why="因为不好做", json=True)) == 2)
        chk("⑭b block 正例（理由 + 触发条件）⇒ rc=0 且转 blocked",
            cmd_台账(root, argparse.Namespace(
                action="block", id=ap[0]["id"],
                why="卡外部：要老板拍板；触发条件=他下次提到这条时", json=True)) == 0)
        it4, _ = ledger_load(root)
        blocked_ok = next(x for x in it4 if x["id"] == ap[0]["id"])["status"] == "blocked"
        _buf = io.StringIO()
        with contextlib.redirect_stdout(_buf):
            # ⚠️ 诊断用 json=False：json=True 时体检只打 JSON 信封，抓不到 ✗ 行（2026-10-15 踩过）
            rc_green = cmd_体检(root, argparse.Namespace(days=3, json=False), with_self_test=False)
        _tail = [l.strip() for l in _buf.getvalue().splitlines() if l.strip().startswith("✗")]
        chk("⑭b blocked 后体检转绿（豁免通道有效）", blocked_ok and rc_green == 0,
            "status=%s rc=%s | 仍红：%s" % (next(x for x in it4 if x["id"] == ap[0]["id"])["status"],
                                        rc_green, _tail[:2]))
        chk("⑭b 已完成项再 block 必须被拒（不许把 done 改回挂起）",
            cmd_台账(root, argparse.Namespace(action="block", id=tid, why="想撤回；触发条件=x",
                                              json=True)) == 1)

        # ⑭ 错误面 / 遗留 / 技能 / harness / 规模（老板 2026-10-14 追加的四个维度）
        _seen = {"schema": 1, "seen": {}}
        ev2 = build_evidence(root, D, tmp / "vault", external=False, seen=_seen)
        mk = ev2.get("mistakes") or {}
        chk("⑭ 反复重试被抓到（同一条命令 5 次 ⇒ ≥3 组内）",
            any(x["n"] >= 3 and "strategy backtest" in x["args_head"] for x in (mk.get("retry") or [])),
            str(mk.get("retry"))[:200])
        chk("⑭ 用户纠正信号抓到 1 条，且 system-reminder 里那句**不算**",
            len(mk.get("corrections") or []) == 1
            and "搞错" in (mk["corrections"][0]["excerpt"] or ""),
            str(mk.get("corrections"))[:200])
        chk("⑭ 未完成 todo 被抓到（completed 的不算）",
            len(ev2.get("todos") or []) == 1 and "收尾" in ev2["todos"][0]["content"],
            str(ev2.get("todos"))[:200])
        har2 = ev2.get("harness") or {}
        chk("⑭ 技能触发面：dev-mode 记为用过，unused-skill 进未用清单",
            (har2.get("skills_used") or {}).get("dev-mode") == 1
            and "unused-skill" in (har2.get("skills_unused") or []), str(har2.get("skills_used")))
        chk("⑭ --no-external 必须**显式记缺口**（不许静默空着）",
            any("--no-external" in g for g in ((ev2.get("modules") or {}).get("gaps") or []))
            and any("未跑" in g for g in (har2.get("gaps") or [])),
            str((ev2.get("modules") or {}).get("gaps")) + str(har2.get("gaps")))
        chk("⑭ 规模判定：空日=轻量 / 大日=大型",
            classify_scale({"activity": {"n_trace_calls": 0, "n_ops": 0, "n_sessions_active": 0},
                            "dev": {}, "machine": []})["level"] == "轻量"
            and classify_scale({"activity": {"n_trace_calls": 3000}, "dev": {"git": {"commits": []}},
                                "machine": []})["level"] == "大型")
        chk("⑭ 水位推进：第二次同 seen 构建时 new 必须为 False（同一句不重复报）",
            all(not x["new"] for x in (build_evidence(root, D, tmp / "vault", external=False,
                                                     seen=_seen).get("mistakes") or {}).get("corrections") or []))
        # ㉛ 用户纠正信号**召回**（2026-11-09 加；立单证据 = 老板 2026-11-08 一天 8 处纠正/追问，
        #    旧词表在那 8 句上 **0 命中** ⇒ 03:00 复盘永远看不见那一类，同一类错第二天照犯）。
        #    正例 = 11-08 的 9 句（8 处 + 读数不自洽，**逐字逐条**断言）+ 11-07 的 4 句（泛化：不许只对
        #    11-08 过拟合）；反例 = 正常说话必须不中（含"要图/要重跑/给意见"这类真需求）；
        #    另验"队友回传块不算老板的话"（`_MACHINE_RE`）—— 否则命中面会被 Lead 派活污染。
        #    判据只看 `scan_dialogue`（生产入口），不复制一份正则 —— 词表改了这里必须跟着红。
        _cfix = [
            ("你归因的的引擎层原因是什么，我没太看懂", "没听懂"),
            ("（减太多 → 释放保证金 → 后续仓位更大）这是为什么，什么机制造成的", "追问机制"),
            ("规则全关 这个里面的规则是什么", "问内部概念"),
            ("我要对比的是原版材料和对恐慌腿修改后他们在2026年的对比，两个层面，总体层面和恐慌腿层面", "口径纠正"),
            ("不是，我就让你回答一下，这个版本比之原版，它有没有提升？", "口径纠正"),
            ("之前让你做的那个中文数研究，你得再详细一些，把分布给我列出来", "要更细"),
            ("不跌幅 1.5%也要加仓的", "补条件"),
            ("消融实验暂时不用做，先把我要的版本做出了看看效果，别做其他的", "收口"),
            ("讲道理1.135%是先亏后赢的亏损峰值中位数吧，为什么超过3%的止损会爆增", "读数不自洽"),
            # 2026-11-07 同类 5 处的可抓部分（泛化验证：这两天是同一类事，词表不许只记住 11-08）
            ("你站回入场价什么意思", "没听懂"),
            ("什么叫抬到 1%后抬到入场价", "没听懂"),
            ("什么叫减 25%仓位会削其他腿", "没听懂"),
            ("有 ~91% 的 panic 持仓在下一根 4h 被调度层平掉这个什么意思，要修啊", "没听懂"),
        ]
        _cneg = ["继续", "试试吧", "执行 3 吧", "那挂个缺陷单吧", "做腿级归因",
                 "你画张图给我，让我直观的理解", "把孤儿进程杀掉，然后 A",
                 "那就把这个版本注册成 Magic R5D 版本。", "那再单独对比一下2026年的情况",
                 "我还要你去帮我看一下 Magic R5C 的全窗口交易，恐慌反转腿的交易由亏转盈的交易数是多少",
                 "对延后 2 根 K线入场，12 根 K线平仓未盈利仓位的版本进行滚动回测对比原版是否有绩效提升",
                 "那你基于R5D跑吧，把延迟2根K线的规则去掉"]
        _cl = ["# 夹具会话：老板原话 2026-11-08（逐字，取自 `session-cb4b927d` 归档）", "",
               "## 对话记录", ""]
        for _u in [x[0] for x in _cfix] + _cneg:
            _cl += ["### 用户", _u, "", "### 助手", "（夹）", ""]
        _cl += ["### 用户", "Team message from lead: 别做其他的，先停全量门禁", "", "### 助手", "（夹）", ""]
        (root / "dsh_sessions" / "对话").mkdir(parents=True, exist_ok=True)
        (root / "dsh_sessions" / "对话" / "session-corr.md").write_text("\n".join(_cl), encoding="utf-8")
        _cg = scan_dialogue(root, D, {"session-corr"}, {"schema": 1, "seen": {}}, cap=99)
        for _i, (_u, _k) in enumerate(_cfix, 1):
            _hit = next((x for x in _cg if _u[:12] in (x.get("excerpt") or "")), None)
            chk("㉛ 第 %d 句必须命中且归到「%s」族：%s" % (_i, _k, _u[:26]),
                _hit is not None and _hit.get("kind") == _k,
                "命中=%s 族=%s 实得=%s" % (bool(_hit), (_hit or {}).get("kind"),
                                          [x["excerpt"][:20] for x in _cg][:4]))
        _leak = [_u for _u in _cneg if any(_u[:12] in (x.get("excerpt") or "") for x in _cg)]
        chk("㉛ 正常说话不许命中（误报会让 03:00 那屏没法读）", not _leak, "误报：%s" % _leak)
        chk("㉛ 队友回传块（`Team message from …`）不算老板的话 ⇒ 命中数必须 = 正例数",
            len(_cg) == len(_cfix), "命中 %d / 正例 %d" % (len(_cg), len(_cfix)))
        # 🔴 ㉛b **旧词表一个词元都不许丢**（扩召回 ≠ 换词表；丢一个就是放宽判据，
        #    2026-11-09 自查实测曾漏掉 `别用/别改/别动/别碰/再想想` 五个）
        _old_words = ["这个不对", "不是这个", "不是这样", "你错了", "你搞错了", "弄错了", "你理解错",
                      "误解了", "我说的是另一个", "我的意思是", "我指的是", "我让你做的", "重新做",
                      "重新来", "重新写", "重新跑", "重新想", "重新查", "别用这个", "别改", "别动",
                      "别碰", "不要用", "不要改", "不要动", "你搞反了", "反了", "没听懂", "没明白",
                      "再想想", "谁让你", "不应该"]
        _lost = [_w for _w in _old_words if not _corr_match(_w)]
        chk("㉛b 旧词表的 %d 个词元**全部仍能命中**（扩召回不许拿丢召回换）" % len(_old_words),
            not _lost, "丢了：%s" % _lost)
        # ⑮ **会话收尾判据 + 台账证据判据**（2026-10-17 红队评审抓的两个"无判据/橡皮图章"洞）
        #    红队原话：这条链的中心产物 `会话收尾.md` **没有任何判据要求它存在**；`drop` 可无证据清零。
        #    本段证明两条判据**都能红**（判据自身没被"装饰化"）。
        _wp = tmp / "报告" / "复盘" / D / "会话收尾.md"
        _wgood = ("# 会话收尾清单 · %s\n\n## 〇 读数与规模（先看分母）\n%s\n\n"
                  "## ① 待办（未完成任务）\n_（夹具）_\n\n"
                  "## ② 脚本/命令/调用里的错误（按粗因）\n_（夹具）_\n\n"
                  "## ③ 技能触发面（当天被调）\n_（夹具）_\n\n"
                  "## ④ 缺陷单 open\n_（夹具）_\n\n生成 2026-01-01T00:00:00+08:00\n"
                  % (D, "| 量 | 值 |\n|:--|:--|\n| 测试 | 1 |\n" + "填充" * 120))
        _wp.write_text(_wgood, encoding="utf-8")
        chk("⑮ 会话收尾判据：完好 ⇒ 不报", not check_wrap(tmp, [D], now=_noon()),
            str(check_wrap(tmp, [D], now=_noon())[:1]))
        _wp.write_text("# 会话收尾清单\n\n太短的空壳。\n", encoding="utf-8")
        chk("⑮ 会话收尾判据：空壳（<400 字符）⇒ 必红", bool(check_wrap(tmp, [D], now=_noon())))
        _wp.write_text(_wgood.replace("## ③ 技能触发面（当天被调）", "## 三、技能"), encoding="utf-8")
        chk("⑮ 会话收尾判据：缺节 ⇒ 必红", any("缺节" in x for x in check_wrap(tmp, [D], now=_noon())),
            str(check_wrap(tmp, [D], now=_noon())[:1]))
        _wp.unlink()
        chk("⑮ 会话收尾判据：文件不在 ⇒ 必红（出片时点之后）",
            any("缺 `会话收尾.md`" in x for x in check_wrap(tmp, [D], now=_noon())))
        chk("⑮b 会话收尾判据：文件不在 + 未到出片时点 ⇒ 不红（同一份 due 口径）",
            check_wrap(tmp, [D], now=_at_hhmm(2, 10)) == [])
        _wp.write_text(_wgood, encoding="utf-8")                       # 复原（后面的检查还要用）
        _li = [{"id": "IMP-X-1", "kind": "approved", "status": "done", "note": "做了",
                "date": D, "closed": D + "T10:00:00+08:00"},
               {"id": "IMP-X-2", "kind": "approved", "status": "done", "note": "证据：工作区\\x\\y.md，回归 3 例全过",
                "date": D, "closed": D + "T10:00:00+08:00"}]
        _le = check_ledger_evidence(_li)
        chk("⑮ 台账证据判据：留痕 <20 字 ⇒ 必红", any("IMP-X-1" in x for x in _le), str(_le[:1]))
        chk("⑮ 台账证据判据：留痕充分 ⇒ 不报", not any("IMP-X-2" in x for x in _le), str(_le[:2]))
        _li2 = [{"id": "IMP-X-3", "kind": "approved", "status": "dropped",
                 "note": "这条不必做，因为重复登记了别处已经覆盖的同一件事",
                 "date": D, "closed": D + "T09:00:00+08:00"}]
        chk("⑮ 台账证据判据：当天登记当天 drop ⇒ 必红",
            any("当天就 drop" in x for x in check_ledger_evidence(_li2)),
            str(check_ledger_evidence(_li2)[:1]))
        chk("⑮ 台账证据判据：track 项不受此判据管（只管 approved）",
            not check_ledger_evidence([{"id": "IMP-X-4", "kind": "track", "status": "done",
                                        "note": "x", "date": D}]))

    finally:
        # 投递面 env 必须还原：后面还有几段自检要跑，且不许把夹具路径泄漏给真实仓库根。
        if _store_prev is None:
            os.environ.pop("ADATA_SCHEDULE_STORE", None)
        else:
            os.environ["ADATA_SCHEDULE_STORE"] = _store_prev
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- 工作树子命令（DEF-20261027-06）：脏 ⇒ 看得见 / 提交后 ⇒ 干净 ----
    # 用**临时 git 仓**做夹具（不碰真仓）；这三条变了就说明 git_dirty 的取数或子仓合并坏了。
    try:
        import subprocess as _sp                                    # noqa: PLC0415
        _wt = tmp / "wtrepo"
        _wt.mkdir(parents=True, exist_ok=True)
        _sp.run(["git", "init", "-q", str(_wt)], capture_output=True)
        (_wt / "a.txt").write_text("x", encoding="utf-8")
        _d1 = git_dirty(_wt)
        chk("工作树：新仓里未跟踪文件必须被看见", bool(_d1.get("items")),
            f"items={_d1.get('items')}")
        _sp.run(["git", "-C", str(_wt), "add", "-A"], capture_output=True)
        _sp.run(["git", "-C", str(_wt), "-c", "user.email=a@b", "-c", "user.name=a",
                 "commit", "-qm", "x"], capture_output=True)
        _d2 = git_dirty(_wt)
        chk("工作树：提交后必须报干净", not _d2.get("items"), f"items={_d2.get('items')}")
        chk("工作树：by_repo 必须含**每个**独立仓键",
            all(k in (_d2.get("by_repo") or {}) for k in SUB_REPOS),
            f"by_repo={_d2.get('by_repo')}")
        # ㉘ `SUB_REPOS` 是手写清单 ⇒ 新增独立仓时很容易漏登记（2026-11-03 的 `apps/dsh_modes_preset`
        #    就是这样漏的：预设改动未提交且三处读数全报 0）。夹具：未登记仓必须被点名、已登记仓不许误报。
        _sc = tmp / "subscan"
        (_sc / "apps" / "sim_train" / ".git").mkdir(parents=True, exist_ok=True)
        (_sc / "apps" / "brand_new_repo" / ".git").mkdir(parents=True, exist_ok=True)
        (_sc / "apps" / "not_a_repo").mkdir(parents=True, exist_ok=True)
        _un = _unregistered_sub_repos(_sc)
        chk("㉘ 未登记的独立仓必须被点名（分母不许靠记性）",
            _un == ["apps/brand_new_repo"], f"unregistered={_un}")
        chk("㉘ 已登记仓/非仓目录不许误报",
            "apps/sim_train" not in _un and "apps/not_a_repo" not in _un, f"unregistered={_un}")
    except Exception as _e:                                          # noqa: BLE001
        chk("工作树自检未抛异常", False, f"{type(_e).__name__}: {_e}")

    # ---- 待验收清单（2026-11-14）：正例 + 负例都要能变红 ----
    # 这是「不新建 schedule 任务」新模型的**唯一载体**：它坏了，回访就会退回"人肉记/再建卡"。
    _wt = Path(tempfile.mkdtemp(prefix="待验收自检_"))

    def _wrun(**kw) -> tuple:
        args = argparse.Namespace(sub="待验收", json=True, root=str(_wt))
        args.__dict__.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_待验收(_wt, args)
        out = buf.getvalue().strip()
        doc = {}
        if out:
            try:
                doc = json.loads(out.splitlines()[-1])
            except Exception:                                       # noqa: BLE001
                doc = {}
        return rc, doc, out

    try:
        _d0 = _today().isoformat()
        _d1 = (_today() + timedelta(days=1)).isoformat()
        _title = "夹具：核 crypto-batch b3/b4"
        rc, doc, _o = _wrun(action="add", title=_title, accept="b3/b4 state=ok", due=_d0,
                            ref="夹具", owner="staff")
        chk("待验收：add 成功且 envelope schema=1",
            rc == 0 and doc.get("schema") == 1
            and ((doc.get("data") or {}).get("created") is True), _o)
        _wid = ((doc.get("data") or {}).get("item") or {}).get("id")
        rc, doc, _o = _wrun(action="add", title=_title, accept="b3/b4 state=ok", due=_d0,
                            ref="夹具", owner="staff")
        chk("待验收：同 title+due 重复 add ⇒ 幂等不新增（只 1 条）",
            rc == 0 and (doc.get("data") or {}).get("created") is False
            and len(wait_load(_wt)[0]) == 1, _o)
        rc, doc, _o = _wrun(action="add", title="夹具：明天的项", accept="x", due=_d1,
                            ref="", owner="staff")
        chk("待验收：未来 due 能登记（明天的项）",
            rc == 0 and len(wait_load(_wt)[0]) == 2, _o)
        rc, doc, _o = _wrun(action="list", due="today", status="open")
        _ids = [x.get("id") for x in ((doc.get("data") or {}).get("items") or [])]
        chk("待验收：list --due today 只命中 due≤today（明天的项不进来）",
            rc == 0 and _ids == [_wid], _o)
        _before = wait_path(_wt).read_bytes()
        rc, doc, _o = _wrun(action="done", id="WAIT-X-99", evidence="夹具")
        chk("待验收：未知 id 的 done ⇒ rc=1 且**不写盘**",
            rc == 1 and doc.get("ok") is False and wait_path(_wt).read_bytes() == _before, _o)
        rc, doc, _o = _wrun(action="done", id=_wid, evidence="报告\\夹具\\证据.md")
        _hit = next(x for x in wait_load(_wt)[0] if x.get("id") == _wid)
        chk("待验收：done 后状态 done + 证据落账",
            rc == 0 and _hit.get("status") == "done"
            and _hit.get("closed_evidence") == "报告\\夹具\\证据.md", _o)
        rc, doc, _o = _wrun(action="done", id=_wid, evidence="再来一次")
        chk("待验收：重复 done ⇒ 幂等（already_done，证据不被覆盖）",
            rc == 0 and (doc.get("data") or {}).get("already_done") is True
            and next(x for x in wait_load(_wt)[0]
                     if x.get("id") == _wid).get("closed_evidence") == "报告\\夹具\\证据.md", _o)
        _before = wait_path(_wt).read_bytes()
        rc, doc, _o = _wrun(action="add", title="夹具：坏日期", accept="x", due="2026-13-99",
                            ref="", owner="staff")
        chk("待验收：due 非法 ⇒ rc=2 且不写盘",
            rc == 2 and wait_path(_wt).read_bytes() == _before, _o)
        rc, doc, _o = _wrun(action="done", id=_wid, evidence="")
        chk("待验收：done 缺证据 ⇒ rc=2（不许空证据核销）", rc == 2, _o)
        _d2 = (_today() + timedelta(days=2)).isoformat()
        rc, doc, _o = _wrun(action="defer", id="WAIT-X-99", due=_d2, why="夹具：没有这个 id")
        chk("待验收：未知 id 的 defer ⇒ rc=1", rc == 1, _o)
        _open_id = next(x["id"] for x in wait_load(_wt)[0] if x.get("status") == "open")
        rc, doc, _o = _wrun(action="defer", id=_open_id, due=_d2, why="夹具：等外部硬时点")
        _hit = next(x for x in wait_load(_wt)[0] if x.get("id") == _open_id)
        chk("待验收：defer 顺延 due 且留痕理由",
            rc == 0 and _hit.get("due") == _d2
            and (_hit.get("history") or [{}])[-1].get("why") == "夹具：等外部硬时点", _o)
        # 并发写幂等：两个不同 id 的同 title+due 行（模拟两个进程各自盲写）⇒ 写侧收成一条
        _dup = [
            {"id": "WAIT-DUP-01", "created": "2026-01-01T00:00:00+08:00", "due": _d0,
             "title": "夹具：并发重复", "accept": "x", "ref": "", "status": "open", "owner": "staff"},
            {"id": "WAIT-DUP-02", "created": "2026-01-01T00:00:01+08:00", "due": _d0,
             "title": "夹具：并发重复", "accept": "x", "ref": "", "status": "open", "owner": "staff"},
        ]
        _kept = wait_save(_wt, _dup)
        chk("待验收：写侧按 title+due 收口（两个 id 的重复行 ⇒ 只留一条）",
            len([x for x in _kept if x.get("title") == "夹具：并发重复"]) == 1, str(_kept))
    except Exception as _e:                                          # noqa: BLE001
        chk("待验收自检未抛异常", False, f"{type(_e).__name__}: {_e}")
    finally:
        shutil.rmtree(_wt, ignore_errors=True)

    return (0 if not fails else 1), fails, n


# ================================================================ 会话收尾（机械层「读 → 抽」）
#: 老板 2026-10-17 的自动化要求：① 读当天所有会话记录 ② 抽未完成任务（结合子代理回复与缺陷单）
#: ③ 收集脚本/命令/工具调用里的缺陷与错误 ④ 收集技能触发与漂移 ⑤ 主会话验收总结。
#: 本子命令做 ①②③④ 的**机械部分**：把四处事实拼成一张**可派单的清单** —— 不判读、不修东西。
#: 判读与处置在夜间会话（判断层）与队友（写权隔离）手里，见
#: `工作区\会话收尾自动化_20261017\设计稿_会话收尾自动化.md`。
#:
#: 🔴 纪律（与证据包同款）：
#:   · **只报事实**，每条带来源（文件/命令/sid）；判断一律留给下游；
#:   · **空读数必须报总量**（"0 条"前先给分母）—— 2026-10-16 一天内 4 次「少报失败」的教训；
#:   · **截断必须显式**（显示数 / 总数 都印出来），不许静默截。
#:   · 失败面/会话面**以会话审计证据包为源**（它有工具三态与 isError 真相）；台账 op 只是兜底。

WRAP_CAP = 30                       # 单节明细上限（截断会显式印出）


def _wrap_trace_counts(root: Path, d: str) -> dict:
    """轨迹侧的**工具计数**（含顶层与程序内）—— 供口径对账与「todo_write 用没用」取证。

    为什么单列：轨迹记录的是**每一次工具分派**（顶层 `run_code` 与它程序内调的
    `pwsh`/`read`/`grep` 各记一条），而会话审计证据包的 `n_calls_window` 是**顶层**口径
    （2026-10-17 实测同一段会话：轨迹 1523 = 审计顶层 657 + 程序内 866）。
    ⚠️ 两个数**都对**，差在口径 ⇒ 必须标清，否则下一个人会以为有一方在少报。
    """
    lo, hi = _day_bounds(d)
    lo_ms, hi_ms = lo.timestamp() * 1000, hi.timestamp() * 1000
    cnt: Counter = Counter()
    tr = root / "dsh_sessions" / "轨迹"
    if not tr.is_dir():
        return {"n": 0, "by_tool": {}, "n_todo_write": 0}
    for f in tr.glob("*.jsonl"):
        try:
            fh = f.open("r", encoding="utf-8", errors="replace")
        except Exception:                                               # noqa: BLE001
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:                                       # noqa: BLE001
                    continue
                t = rec.get("time") or 0
                if isinstance(t, str):
                    try:
                        t = int(t)
                    except Exception:                                   # noqa: BLE001
                        t = 0
                if lo_ms <= t < hi_ms:
                    cnt[rec.get("name") or "?"] += 1
    return {"n": sum(cnt.values()), "by_tool": dict(cnt.most_common(20)),
            "n_todo_write": cnt.get("todo_write", 0)}


def _wrap_py(root: Path) -> str:
    """本仓 python 解释器（子进程只用它，避免系统 python 缺依赖）。"""
    p = root / ".venv" / "Scripts" / "python.exe"
    return str(p if p.is_file() else sys.executable)


def _wrap_audit_pack(root: Path, d: str, timeout: int = 900) -> dict:
    """**自愈**：调会话审计的原生生成器产出/刷新 `_evidence.json`（红队评审 2026-10-17 抓的缺口）。

    为什么必须自愈：错误面（老板诉求③的主数据）**只**来自这份证据包，而全项目此前**没有任何生产者**
    —— 谁跑谁手动跑，03:00 一跑就是"台账兜底"，而开发会话台账恒 0 条 ⇒ 每晚静默退化。
    ⚠️ 不在这里重写解码器（那会造出**第二套口径**，正是 `P-口径复核` 在查的病）：
    直接复用 `.agents\\Agent\\会话审计\\lib\\证据包.py`，口径单源。
    """
    bp = root / ".agents" / "Agent" / "会话审计" / "lib" / "证据包.py"
    if not bp.is_file():
        return {"ok": False, "why": "采集器不在：%s" % bp}
    try:
        p = subprocess.run([_wrap_py(root), str(bp), "--workspace", str(root), "--day", d],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, cwd=str(root))
        tail = [x for x in (p.stdout or "").strip().splitlines() if x.strip()]
        return {"ok": p.returncode == 0, "rc": p.returncode, "line": (tail[-2] if len(tail) >= 2 else "")[:200]}
    except Exception as e:                                              # noqa: BLE001
        return {"ok": False, "why": str(e)[:200]}


def _wrap_dialogue_meta(root: Path, d: str) -> dict:
    """会话归档元数据：来源（main/subagent/teammate）、父会话、时间。

    为什么读它：`状态.json` 只给 origin（main/subagent），**不给来源枚举**；归档 `对话\\<sid>.md`
    头部有「来源：subagent」与「父会话：」⇒ 判"这段是不是队友/子代理"要用它。
    ⚠️ 归档有滞后（`回看.py ingest` 每 30 分钟），**没归档 ≠ 没活动**。
    """
    out: dict = {}
    dr = root / "dsh_sessions" / "对话"
    if not dr.is_dir():
        return out
    re_hdr = re.compile(r"^- 时间：(.+?) ｜ 来源：(\S+)")
    re_par = re.compile(r"^- 父会话：(\S+)")
    re_cnt = re.compile(r"^- 用户轮：(\d+) ｜ 助手轮：(\d+) ｜ 顶层调用：(\d+) ｜ 底层调用：(\d+)")
    for f in dr.glob("*.md"):
        try:
            with io.open(f, encoding="utf-8", errors="replace") as fh:
                head = [ln for _, ln in zip(range(8), fh)]
        except Exception:                                               # noqa: BLE001
            continue
        t = src = par = None
        cnt = None
        for ln in head:
            m = re_hdr.match(ln)
            if m:
                t, src = m.group(1), m.group(2)
            m = re_par.match(ln)
            if m:
                par = m.group(1)
            m = re_cnt.match(ln)
            if m:
                cnt = m.groups()
        out[_sid_key(f.stem)] = {"archived_time": t or "", "day": (t or "")[:10],
                                 "source": src or "?", "parent": par or "", "counts": cnt}
    return out


_HEADS = ("结论", "交付", "我没验证", "诚实边界", "改进建议", "建议动作", "未验证",
          "回传", "边界", "遗留", "未完成", "待办", "todo", "to-do")


def _wrap_notes(root: Path, d: str, sids: list, per_file: int = 3, cap: int = 12) -> tuple:
    """从**非主会话**（队友/子代理）归档尾部抽"它说了什么 / 它说没验证什么"。

    口径：只取尾部 60 行内的 `##`/`###` 小节及其首句；命中 `_HEADS` 的优先。
    **是候选不是结论**（判读在判断层）。返回 `(items, n_sessions_matched, n_truncated)`。
    """
    items, matched, trunc = [], 0, 0
    dr = root / "dsh_sessions" / "对话"
    for sid in sids:
        f = dr / ("%s.md" % sid)
        if not f.is_file():
            f = dr / ("session-%s.md" % sid)
        if not f.is_file():
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:                                               # noqa: BLE001
            continue
        cur, blocks = None, []
        for ln in lines[-60:]:
            s = ln.strip()
            if s.startswith("## ") or s.startswith("### "):
                if cur:
                    blocks.append(cur)
                cur = [s.lstrip("# ").strip(), ""]
                continue
            if cur is not None and not cur[1] and s and not s.startswith("|"):
                cur[1] = " ".join(s.split())[:150]
        if cur:
            blocks.append(cur)
        take = [b for b in blocks if any(h in b[0] for h in _HEADS)][:per_file]
        if take:
            matched += 1
        for b in take:
            if len(items) >= cap:
                trunc += 1
                continue
            items.append({"session": sid[:8], "head": b[0][:60], "first": b[1]})
    return items, matched, trunc


#: zstd 帧魔数（会话文件是**多帧**；整文件解只出首帧 ⇒ 必须逐帧解）
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _wrap_node() -> str:
    """node 可执行（逐帧 zstd 解压只有 node 24 的 zlib.zstdDecompressSync 可用；.venv 无 zstandard）。"""
    for c in ("node", "node.exe"):
        w = shutil.which(c)
        if w:
            return w
    return ""


def _todo_status_cell(row: dict) -> str:
    """待办行的"状态"列：**单次写入**的会话必须打标。

    口径（2026-10-31，IMP-20261019-04 的止血）：待办节取的是"最后一次 `todo_write` 的快照"，
    对"开局列一次计划、之后再不更新"的长会话，它报的"未完成"是**计划**不是**遗留**。
    实测 2026-10-30：16/16 条都来自 `n_writes<=1` 的会话，逐条核对**全部已交付**。
    """
    return str(row.get("status") or "") + (" ⚠单次写入" if int(row.get("n_writes") or 0) <= 1 else "")


def _count_single_writer_rows(rows: list) -> int:
    return sum(1 for x in rows if int(x.get("n_writes") or 0) <= 1)


def _split_todo_rows(rows: list) -> tuple[list, list]:
    """把待办行分成 **(真遗留, 开局计划快照)** —— `IMP-20261019-04` 的**根治**（2026-11-02）。

    口径：`n_writes <= 1` 的会话，"最后一次 `todo_write`" 就是**开局那张计划**，之后从未更新
    ⇒ 它报的"未完成"是**计划**、不是**遗留**。

    为什么必须分开（实测两晚）：
      · 2026-10-30：16/16 条待办都来自单次写入的会话，逐条核对**全部已交付**；
      · 2026-11-01：**35/35 条**同样如此 —— 收尾清单整节变成噪声源，"今天还有什么没做完"
        这个问题的答案被 35 条假遗留淹没。
    10-31 只做了止血（打 `⚠单次写入` 标），**计数与判读仍混在一起** ⇒ 本函数把两类切开。

    ⚠️ **不是丢掉**：单次写入的行仍然**逐条打印**（单列一节 `①b`），只是不计入待办条数、
    不进"遗留"判读 —— 证据要留，结论要分开。
    """
    real: list = []
    plan: list = []
    for x in rows:
        (plan if int(x.get("n_writes") or 0) <= 1 else real).append(x)
    return real, plan


def _wrap_stream_scan(root: Path, d: str, cap_todo: int = 40, cap_msg: int = 24) -> dict:
    """从**原始会话流**（`~/.dsh/sessions/--E-A-data--/<sid>/session.v4.jsonl.zstd`）抽：

      · `todos`   每段会话**最后一次** `todo_write` 的未完成项（**全文**，不受 220 字截断之害）
      · `msgs`    队友/子代理**回传给 Lead 的消息**（`agent/inbox/spliced`，带发件人+时刻）

    口径与陷阱（同 `会话审计\\lib\\证据包.py`，**不另造解码器**）：
      · 多帧 zstd ⇒ 逐帧解；`arguments` 可能是"已序列化过一次的字符串" ⇒ 双重 json.loads；
      · 只认窗口内的记录；读数里**报总量**（`n_sessions_with_todo` / `n_msg_total`），免得又少报。
    返回 `{todos:[…], msgs:[…], n_msg_total, n_sessions, n_sessions_with_todo, note}`。
    """
    out = {"todos": [], "msgs": [], "n_msg_total": 0, "n_sessions": 0,
           "n_sessions_with_todo": 0, "note": ""}
    node = _wrap_node()
    if not node:
        out["note"] = "node 不在 PATH ⇒ 原始流读不了（待办与队友回传**本轮读不到**，不是没有）"
        return out
    sess_root = Path(os.environ.get("USERPROFILE") or str(Path.home())) / ".dsh" / "sessions" / "--E-A-data--"
    if not sess_root.is_dir():
        out["note"] = "会话目录不在：%s" % sess_root
        return out
    helper = (Path(__file__).resolve().parent / "_wrap_stream.js")
    if not helper.is_file():
        out["note"] = "解帧脚本不在：%s" % helper
        return out
    lo, hi = _day_bounds(d)
    lo_ms, hi_ms = lo.timestamp() * 1000, hi.timestamp() * 1000
    dirs = [x for x in sess_root.iterdir() if x.is_dir()]
    out["n_sessions"] = len(dirs)
    todo_by_sid: dict = {}
    writes_by_sid: dict = {}
    msgs: list = []
    try:
        p = subprocess.run([node, str(helper), str(sess_root), str(int(lo_ms)), str(int(hi_ms))],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=900)
        lines = [x for x in (p.stdout or "").splitlines() if x.strip()]
    except Exception as e:                                              # noqa: BLE001
        out["note"] = "解帧失败：%s" % str(e)[:160]
        return out
    for ln in lines:
        try:
            rec = json.loads(ln)
        except Exception:                                               # noqa: BLE001
            continue
        sid = _sid_key(rec.get("sid") or "")
        kind = rec.get("kind")
        if kind == "todo":
            todo_by_sid[sid] = rec.get("todos") or []                   # 只留最后一次（覆盖写）
            writes_by_sid[sid] = writes_by_sid.get(sid, 0) + 1          # 写了几次（判"假待办"用）
        elif kind == "msg":
            _w = rec.get("when")
            try:                                                        # 原始流给的是 epoch 毫秒
                _when = datetime.fromtimestamp(int(_w) / 1000.0, CST).strftime("%Y-%m-%dT%H:%M")
            except Exception:                                           # noqa: BLE001
                _when = str(_w or "")[:16]
            msgs.append({"session": sid[:8], "from": (rec.get("from") or "?")[:40],
                         "transport": rec.get("transport") or "", "when": _when,
                         "head": (rec.get("head") or "")[:120],
                         "text": (rec.get("text") or "")[:400]})
    out["n_msg_total"] = len(msgs)
    if p.returncode != 0 and not lines:
        out["note"] = "解帧进程 rc=%s（读不到 ≠ 没有）" % p.returncode
    for sid, items in todo_by_sid.items():
        pend = [x for x in items if str((x or {}).get("status") or "") not in
                ("completed", "done", "cancelled")]
        if pend:
            out["n_sessions_with_todo"] += 1
        for it in pend[:cap_todo]:
            out["todos"].append({"session": sid[:8],
                                 "content": str(it.get("content") or "")[:160],
                                 "status": str(it.get("status") or ""),
                                 "n_writes": writes_by_sid.get(sid, 0),
                                 "first_seen": d, "new": False})
        if len(out["todos"]) >= cap_todo:
            break
    out["todos"] = out["todos"][:cap_todo]
    out["msgs"] = msgs[:cap_msg]
    return out



#: 失败关键词 → 改进指向（**查表给线索，不是结论**；判读在判断层/队友）
_WRAP_SHARP = (
    ("file changed since it was read", "edit/write 版本守卫命中 ⇒ 文件被并发改过或读写字间隔太久；改法：先 re-read 再 edit，或同文件写权收敛到一人"),
    ("cannot edit", "同上：版本守卫"),
    ("isError", "工具失败"),
    ("only `run_code` is callable directly", "该组合只有 run_code 可直调 ⇒ 提示词要点名可直调工具，别让执行者试探"),
    ("Expected ',', got 'ident'", "run_code 内层语言的语法契约没写清（JavaScript 而非 Python？）⇒ 提示词点名语言与最小样例"),
    ("Expected unicode escape", "同上：转义/语言契约"),
    ("Expression expected", "同上：转义/语言契约"),
    ("deadline reached", "该走后台的长命令被同步跑（>90s 要后台）⇒ 与既有纪律同源"),
    ("timeout", "超时：先剖分计时再修最大头（硬约束 8）"),
    ("fetch failed", "网络/代理：加密域与境外站要显式走 127.0.0.1:7897（既有结论）"),
    ("SSRF", "网络/代理或 SSRF 白名单"),
    ("queries must contain at most 4", "调用参数越界：一次最多 4 条查询"),
    ("unknown tool", "工具名不在该会话组合里 ⇒ 提示词点名可用工具"),
    ("程序抛错", "内层程序报错 ⇒ 看是否该走脚本/后台/加 fail-open"),
    ("上下文失效", "版本守卫/上下文失效：并发写或读写字间隔太久"),
    ("超时或被杀", "超时：剖分计时后修最大头；该走后台就走后台"),
    ("网络或代理或SSRF", "网络/代理/白名单"),
    ("其它", "未归类：需人工看 tail 定性（别默认它无害）"),
)


def _wrap_sharp(kind: str, tail: str = "") -> str:
    for src in (kind or "", tail or ""):
        low = src.lower()
        for k, v in _WRAP_SHARP:
            if k.lower() in low:
                return v
    return ""


def group_delegate_sessions(by_sid: dict) -> list:
    """当天**用 `delegate_work` 派过活**的会话（群聊/团队口径；DEF-20261202-01，2026-12-02）。

    ## 为什么要单列（这是本函数存在的唯一理由）

    DS Bot 群聊（如 `MagicOS`）里的队友是**平级独立会话**：预设 `标准*`、**没有 `parentSession`**、
    也没有 `agent/inbox/spliced` 回传 ⇒ 既不在 `subs`（子代理口径）里，也不在 `_wrap_notes` 的
    归档命中里。于是 2026-12-01 的 Leader 会话 `6da4e2ea`（当天 103 次 `delegate_work`）在
    会话收尾里被报成「队友/子代理回传 0 / 0」——**那是口径盲区，不是"没有回传"**。

    ## 口径（别混）

    * 本函数只认**轨迹里的顶层工具计数** `delegate_work`（当天窗口内）；
    * 它**不改** `n_sessions_sub` / `n_notes_matched` 的旧语义（那两个仍是 DSH 子代理口径）；
    * 群聊消息不是"子代理回传"⇒ 单独一栏 + 单独字段，不往旧字段里掺。

    返回 `[{id, title, preset, n_delegate_work}]`，按次数降序（同数按 id 稳定排序）。
    """
    out: list = []
    for s in (by_sid or {}).values():
        try:
            n = int(((s.get("trace_tools") or {}).get("delegate_work")) or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            out.append({"id": str(s.get("id") or ""),
                        "title": str(s.get("title") or "")[:60],
                        "preset": str(s.get("preset") or ""),
                        "n_delegate_work": n})
    out.sort(key=lambda x: (-x["n_delegate_work"], x["id"]))
    return out


def _wrap_render_md(w: dict) -> str:
    L = []
    L.append("# 会话收尾清单 · %s" % w["date"])
    L.append("")
    L.append("> 机械层「读 → 抽」：**只报事实、不判读**；判读与处置在夜间会话与队友手里。")
    L.append("> 生成 %s ｜ 载体 `scripts\\v2\\复盘.py 会话收尾` ｜ 规模档由判据机械给出" % w["generated"])
    L.append("")
    r = w["readings"]
    L.append("## 〇 读数与规模（先看分母，再看分项）")
    L.append("")
    L.append("| 量 | 值 |")
    L.append("|:--|:--|")
    L.append("| 轨迹调用（`复盘.py` 解码器，**顶层+程序内**） | %s |" % r["n_calls"])
    L.append("| 会话审计：窗口调用 / 成功 / 失败 / 未知 | %s |" % r["tristate_txt"])
    L.append("| └ **顶层 vs 程序内**（口径差，别当矛盾） | 顶层 %s ／ 程序内 %s |"
             % (r["n_calls_top"], r["n_calls_inner"]))
    L.append("| `todo_write` 调用次数（**待办节的源**） | 轨迹 %s ｜ 原始流段数 %s |"
             % (r["n_todo_write"], (w.get("stream") or {}).get("n_sessions_with_todo")))
    L.append("| 队友/子代理回传（原始流 / md 归档命中） | %s / %s |"
             % ((w.get("stream") or {}).get("n_msg_total"), r["n_notes_matched"]))
    L.append("| 有活动的会话段（轨迹口径 / 审计口径） | %s / %s |" % (r["n_sessions_active"], r["n_sessions_audit"]))
    L.append("| └ 其中队友/子代理段 | %s |" % r["n_sessions_sub"])
    L.append("| 队友/子代理 **归档命中**（能读到它说了什么） | %s |" % r["n_notes_matched"])
    # 🔴 群聊/团队口径（DEF-20261202-01）：单列一栏，避免把"平级会话"误读成"没有回传"。
    L.append("| **群聊/团队会话（当天 `delegate_work` 派活）** | **%s 段 / %s 次** |"
             % (r.get("n_group_sessions"), r.get("n_group_delegate_work")))
    if r.get("group_sessions"):
        L.append("| └ 派活最多的会话 | %s |"
                 % " ｜ ".join("%s×%s" % ((g.get("id") or "")[:8], g.get("n_delegate_work"))
                               for g in (r.get("group_sessions") or [])[:5]))
        L.append("| └ 口径说明 | 这些是**平级独立会话**（群聊/团队），不是 DSH 子代理；"
                 "**不计入**上面的 `队友/子代理` 两行 |")
    else:
        L.append("| └ 群聊/团队 | 已扫轨迹当日 `delegate_work`：**0 次 = 真没有派活**（不是未纳入） |")
    L.append("| 运行账本：rc≠0 / 未收尾 / 日志文件 | %s / %s / %s |" % (r["n_failed"], r["n_unfinished"], r["n_log_files"]))
    if r.get("failed_top"):
        L.append("| └ rc≠0 按命令（top5，**含判据负例自测的预期非零**） | %s |" % r["failed_top"])
    L.append("| 同参数 ≥3 次重试组 | %s |" % r["n_retry_groups"])
    L.append("| 技能：在册 / 当天被调 | %s / %s |" % (r["n_skills"], r["n_skills_used"]))
    L.append("| 缺陷单 open / 台账 open / 其中 approved | %s / %s / %s |" % (r["n_defect_open"], r["n_ledger_open"], r["n_ledger_approved"]))
    L.append("| git 工作树未提交 | %s 项（其中**跨天未提交 %s**） |"
             % (r["n_git_dirty"], r.get("n_git_crossday")))
    if r.get("git_dirty_available") is False:
        L.append("| └ git 读数不可用 | %s —— **这不是「0 项」** |" % (r.get("git_dirty_reason") or ""))
    L.append("| **规模档** | **%s** |" % w["tier"])
    L.append("")
    if not w.get("audit_evidence"):
        L.append("⚠️ **会话审计证据包缺失**（`%s`）⇒ 三态/失败按粗因/失败样本**读不到**，本节按台账兜底。"
                 % w["audit_evidence_expected"])
        L.append("   补：`%%PY%% .agents\\Agent\\会话审计\\lib\\证据包.py --workspace E:/A-data --day %s`（≈16s）。**这不是绿灯。**" % w["date"])
        sh = w.get("audit_selfheal")
        if sh:
            L.append("   本轮自愈尝试：%s" % ("成功" if sh.get("ok") else "**失败** — %s"
                                              % (sh.get("why") or sh.get("rc"))))
        L.append("")
    if r["n_sessions_sub"] and not r["n_notes_matched"]:
        L.append("⚠️ 今天有队友/子代理段，但**归档里一条回传都读不到**（`回看.py ingest` 未必已跑）"
                 "⇒「结合子代理回复」这条**本轮没做到**，不许当做到了。")
        L.append("")

    def _tbl(title, rows, cols, cap, trunc):
        L.append("## %s" % title)
        L.append("")
        if not rows:
            L.append("_0 条_（分母见 〇 节；**0 条 ≠ 没人干活**）")
            L.append("")
            return
        L.append("| " + " | ".join(cols) + " |")
        L.append("|" + "|".join([":--"] * len(cols)) + "|")
        for x in rows:
            L.append("| " + " | ".join(str(c).replace("|", "/") for c in x) + " |")
        if trunc:
            L.append("")
            L.append("_截断：显示 %d / 共 %d（`WRAP_CAP=%d`）_" % (len(rows), len(rows) + trunc, cap))
        L.append("")

    _todo_rows = w["todos"] + w["stream_todos"]
    # 🔴 2026-11-02 **根治**（IMP-20261019-04，10-31 只做过止血=打标）：**两类分开算**。
    #    `n_writes<=1` 的会话，"最后一次 todo_write" 就是开局那张计划 ⇒ 它报的"未完成"是**计划**
    #    不是**遗留**。实测 10-30 16/16、11-01 **35/35** 全属此类 ⇒ 混在一张表里会把
    #    "今天还有什么没做完"这个问题整个淹没。真遗留进 ①，计划快照进 ①b（仍逐条打印，不丢证据）。
    _real_todos, _plan_todos = _split_todo_rows(_todo_rows)
    _tbl("① 待办（未完成任务 · **真遗留**：来自多次更新 todo 的会话）",
         [[x["session"], x["content"], _todo_status_cell(x),
           (x.get("first_seen") or "") + ("（新）" if x.get("new") else "")]
          for x in _real_todos],
         ["会话", "内容", "状态", "首次报出"], WRAP_CAP,
         w["todos_trunc"] + max(0, len(w["stream_todos"]) - WRAP_CAP))
    _n_single = len(_plan_todos)
    if _n_single:
        _tbl("①a 开局计划快照（**不作遗留**：这些会话只写过 1 次 `todo_write`）",
             [[x["session"], x["content"], str(x.get("status") or ""),
               (x.get("first_seen") or "") + ("（新）" if x.get("new") else "")]
              for x in _plan_todos],
             ["会话", "内容", "状态", "首次报出"], WRAP_CAP, 0)
        L.append("> ⚠️ **%d/%d 条是「只写过 1 次 todo_write」的会话**（本节 `①a`）—— 那是**开局计划**，"
                 "不是遗留；**不计入待办条数、不进遗留判读**（IMP-20261019-04 根治，2026-11-02）。"
                 "实测 10-30 16/16、11-01 35/35 条全属此类，逐条核对后均已交付。"
                 "当遗留之前先看那段会话的**最后一条助手消息**。" % (_n_single, len(_todo_rows)))
        L.append("")
    _st = w.get("stream") or {}
    if _st.get("note"):
        L.append("⚠️ **原始会话流读不到**：%s ⇒ 待办与回传要点本轮**读不全**（不是没有）。" % _st["note"])
        L.append("")
    _tbl("①b 队友/子代理回传（**原始流通道**：`agent/inbox/spliced`，带发件人与时刻）",
         [[x["when"][11:16] if len(x.get("when") or "") > 11 else (x.get("when") or ""), x["session"],
           x.get("from"), x.get("transport"), (x.get("text") or x.get("head") or "")[:150]]
          for x in w["stream_msgs"]],
         ["时刻", "会话", "发件人", "通道", "正文（截 150 字）"], 24, 0)
    _tbl("①c 回传要点（**旧通道**：md 归档尾部启发式，保留作对照 —— 命中率低，别只信它）",
         [[x["session"], x["head"], x["first"]] for x in w["notes"]],
         ["会话", "小节", "首句（截 150 字）"], 12, w["notes_trunc"])
    _tbl("② 脚本/命令/调用里的错误（按粗因）",
         [[x["kind"], x["n"], x["improve"]] for x in w["err_classes"]],
         ["粗因", "次数", "改进指向（线索，不是结论）"], WRAP_CAP, w["err_trunc"])
    _tbl("②b 最典型失败（尾部 90 字）",
         [[(x.get("t") or "")[11:16], (x.get("sid") or "")[:8], x.get("tool") or "", (x.get("tail") or "")[:90]]
          for x in w["err_samples"]], ["时刻", "会话", "工具", "尾部"], WRAP_CAP, w["err_sample_trunc"])
    _tbl("②c 同参数重复 ≥3 次的调用（返工/该固化）",
         [[x[0], x[2], (x[1] or "")[:110]] for x in w["retry"]], ["工具", "次数", "参数签名"], WRAP_CAP, 0)
    _tbl("③ 技能触发面（当天被调）", [[x[0], x[1]] for x in w["skills_used"]],
         ["技能", "调用次数"], WRAP_CAP, w["skills_trunc"])
    _tbl("④ 缺陷单 open", [[x["id"], x["sev"], x["title"], x["area"]] for x in w["defects_open"]],
         ["id", "严重度", "标题", "域"], WRAP_CAP, w["defect_trunc"])
    _tbl("⑤ 改进台账 open（approved 置顶 = 今天必须清的工单）",
         [[x["id"], x.get("kind") or "-", x["status"], x.get("severity") or "-", (x.get("title") or "")[:80]]
          for x in w["ledger_open"]], ["id", "kind", "状态", "严重度", "标题"], WRAP_CAP, w["ledger_trunc"])
    _tbl("⑥ 未提交的工作树", [[x] for x in w["git_dirty"]], ["git status --short"], WRAP_CAP, 0)

    auto = w.get("automation") or {}
    L.append("## ⑦ 自动化自身（体检）")
    L.append("")
    if auto.get("error"):
        L.append("⚠️ 体检跑不起来：%s" % auto["error"])
    else:
        L.append("- `日更自动化体检.py` **rc=%s**" % auto.get("rc"))
        for f in (auto.get("fails") or [])[:6]:
            L.append("- %s" % f)
        if auto.get("rc") == 0:
            L.append("- 判读：PASS（在册任务与脚本面齐）")
    L.append("")
    L.append("## ⑧ 诚实边界（本轮**没**做到的）")
    L.append("")
    for g in w["gaps"]:
        L.append("- %s" % g)
    L.append("")
    return "\n".join(L)


def build_wrap(root: Path, d: str, external: bool = True, with_audit: bool = True,
               with_stream: bool = True) -> dict:
    """拼「会话收尾清单」（机械层）。只读；不写任何库、不碰生产台账。

    `with_stream=False`（**只给自检夹具用**）：跳过原始会话流解码 —— 那一步起 node 读
    **真实**的 `~/.dsh/sessions/--E-A-data--`，按日期 3~60s 不等，夹具不该读用户真实会话。
    跳过时 `stream` 返回与早退分支同形状的空读数（`note` 会写明未读，不是"没有"）。
    """
    if not DAY_RE.match(d):
        raise ValueError("bad date %r" % d)
    lg = scan_logs(root, d)
    tr = scan_traces(root, d)
    tc = _wrap_trace_counts(root, d)
    se = scan_sessions(root, d, {o.get("session") for o in lg["ops"] if o.get("session")})
    dmeta = _wrap_dialogue_meta(root, d)
    evidence = _read_json(root / "报告" / "复盘" / d / "证据.json") or {}

    # —— 会话审计证据包（三态 / 失败面 / 会话面）
    ae = root / "工作区" / ("会话审计_%s" % d.replace("-", "")) / d / "_evidence.json"
    audit = _read_json(ae) if ae.is_file() else None
    audit_selfheal = None
    if audit is None and with_audit:
        # 缺失 ⇒ 自愈（只在**缺**时跑，避免每次收尾多花 ~16s；失败不许静默，见 gaps）
        audit_selfheal = _wrap_audit_pack(root, d)
        audit = _read_json(ae) if ae.is_file() else None
    tf, rt, modes = {}, {}, {}
    if audit:
        dv = audit.get("derived") or {}
        tf = dv.get("tool_fail") or {}
        rt = dv.get("retry") or {}
        modes = dv.get("modes") or {}

    # —— 会话分桶：主 / 子（含队友）
    by_sid: dict = {}
    for m in se.get("active") or []:
        sid = _sid_key(m.get("id"))
        by_sid[sid] = {"id": sid, "origin": m.get("origin") or "main",
                       "parent": _sid_key(m.get("parentSession")) or "",
                       "preset": m.get("preset") or "", "n_user": m.get("n_user") or 0,
                       "title": (m.get("title") or "")[:60], "n_calls": 0,
                       "n_fail": None, "src": "", "source_txt": "状态.json"}
    if audit:
        for s in audit.get("sessions") or []:
            sid = _sid_key(s.get("sid"))
            if not s.get("n_calls_window"):
                continue
            b = by_sid.setdefault(sid, {"id": sid, "origin": "?", "parent": "", "preset": "",
                                        "n_user": 0, "title": "", "n_calls": 0, "n_fail": None,
                                        "src": "", "source_txt": ""})
            b["n_calls"] = s.get("n_calls_window") or b["n_calls"]
            b["n_fail"] = s.get("n_fail")
            b["preset"] = b["preset"] or (s.get("preset") or "")
            b["title"] = b["title"] or (s.get("title") or "")[:60]
            b["audit"] = True
    for sid, v in tr["sessions"].items():
        b = by_sid.setdefault(sid, {"id": sid, "origin": "?", "parent": "", "preset": "",
                                    "n_user": 0, "title": "", "n_calls": 0, "n_fail": None,
                                    "src": "", "source_txt": ""})
        b["n_calls"] = b["n_calls"] or v["n"]
        b["trace_tools"] = v["tools"]
    for sid, v in dmeta.items():
        if sid in by_sid and v["day"] == d:
            by_sid[sid]["src"] = v["source"]
            by_sid[sid]["parent"] = by_sid[sid].get("parent") or (v["parent"] or "")
            by_sid[sid]["source_txt"] = (by_sid[sid].get("source_txt") or "") + "+归档"
    subs = [s for s in by_sid.values()
            if (s.get("origin") not in (None, "", "main")) or s.get("src") == "subagent"]
    # 群聊/团队口径单列（DEF-20261202-01）：平级独立会话用 delegate_work 派活 ⇒ 不计入 subs。
    group_sessions = group_delegate_sessions(by_sid)
    n_group_delegate = sum(g["n_delegate_work"] for g in group_sessions)

    n_user_rounds = 0
    for o in lg["ops"]:
        pass
    notes, n_matched, notes_trunc = _wrap_notes(root, d, [s["id"] for s in subs])
    # —— **原始会话流**（唯一能拿到未截断 `todo_write` 参数与 `agent/inbox/spliced` 回传的通道）
    #    为什么必须下沉：轨迹 args 被 `arg_summary` 截断到 220 字 ⇒ json 必失败 ⇒ 待办**假 0**
    #    （实测截断率 12/12；真值 10-16=24 / 10-17=7 条）；md 尾启发式只命中 6/39 段。
    if with_stream:
        stream = _wrap_stream_scan(root, d)
    else:
        # 夹具路径：不碰真实会话存储（形状与 `_wrap_stream_scan` 的早退分支一致）
        stream = {"todos": [], "msgs": [], "n_msg_total": 0, "n_sessions": 0,
                  "n_sessions_with_todo": 0, "note": "with_stream=False（夹具路径，未读原始流）"}
    stream_todos = stream.get("todos") or []
    stream_msgs = stream.get("msgs") or []

    # —— 待办（复用 日报 的 todos 与"新报"口径）
    seen = _seen_load(root)
    seen.setdefault("seen", {})
    todos, todo_trunc = [], 0
    for sid, items in (tr.get("todos") or {}).items():
        for it in items:
            if str(it.get("status") or "") in ("completed", "done", "cancelled"):
                continue
            fp = _fingerprint("todo", sid, it.get("content"))
            first = (seen.get("seen") or {}).get(fp)
            if first is None:
                seen["seen"][fp] = d
            if len(todos) >= WRAP_CAP:
                todo_trunc += 1
                continue
            todos.append({"session": sid[:8], "content": it.get("content"),
                          "status": it.get("status"), "first_seen": first or d,
                          "new": first is None})

    # —— 错误面
    err_classes, err_samples, err_trunc, err_sample_trunc = [], [], 0, 0
    tristate = {}
    if audit and tf:
        tristate = {"n_total": tf.get("n_total"), "n_ok": tf.get("n_ok"),
                    "n_fail": tf.get("n_fail"), "n_unknown": tf.get("n_unknown"),
                    "coverage_pct": tf.get("coverage_pct")}
        by_cause = tf.get("by_cause") or {}
        for k, v in sorted(by_cause.items(), key=lambda kv: -(kv[1] or 0)):
            if len(err_classes) >= WRAP_CAP:
                err_trunc += 1
                continue
            err_classes.append({"kind": str(k), "n": v, "improve": _wrap_sharp(str(k))})
        for x in (tf.get("top") or []):
            if len(err_samples) >= WRAP_CAP:
                err_sample_trunc += 1
                continue
            err_samples.append(x)
    else:
        for o in lg["ops"]:
            if o.get("ok"):
                continue
            if len(err_classes) >= WRAP_CAP:
                err_trunc += 1
                continue
            err_classes.append({"kind": "台账 op 失败（%s）" % (o.get("tool") or "?"), "n": 1,
                                "improve": _wrap_sharp("", o.get("summary") or "")})

    # —— 技能面
    sk_dir = root / ".agents" / "skills"
    skills_all = sorted(x.name for x in sk_dir.iterdir() if (x / "SKILL.md").is_file()) if sk_dir.is_dir() else []
    used = sorted((tr.get("skills") or {}).items(), key=lambda kv: -kv[1])

    # —— 缺陷单 / 台账 / git / 自动化体检
    defects_open = []
    ddir = root / "工作区" / "缺陷单"
    if ddir.is_dir():
        for f in sorted(ddir.glob("*/缺陷单.md")):
            head = f.read_text(encoding="utf-8", errors="replace")[:1500]
            st = re.search(r"^status:\s*(\S+)", head, re.M)
            sv = re.search(r"^severity:\s*(\S+)", head, re.M)
            ti = re.search(r"^title:\s*(.+)$", head, re.M)
            ar = re.search(r"^area:\s*(.+)$", head, re.M)
            if st and st.group(1) == "open":
                defects_open.append({"id": f.parent.name, "sev": (sv.group(1) if sv else "-"),
                                     "title": (ti.group(1) if ti else "").strip()[:70],
                                     "area": (ar.group(1) if ar else "").strip()[:30]})
    ledger_items, _bad = ledger_load(root)
    ledger_open = [x for x in ledger_items if x.get("status") == "open"]
    ledger_open.sort(key=lambda x: (0 if x.get("kind") == "approved" else 1, x.get("date") or ""))
    # 🔴 2026-10-22 复盘实测（**又一个空壳判据**，与 `git_dirty()` docstring 记的是同一个病、换了位置复发）：
    #    原先这里读 `报告\复盘\<D>\证据.json` 的 `dev.git.dirty`，但**口径规定的执行顺序是
    #    `会话收尾` → `日报`**（daily-review §1）⇒ 收尾跑时 证据.json **还不存在** ⇒
    #    「git 工作树未提交」与「⑥ 未提交的工作树」**结构性恒为 0 项**。
    #    当天实测：主仓 39 + apps/strategy 32 + apps/live 1 + apps/sim_train 1 = **60 项未提交**，
    #    而 会话收尾 打印 `git 脏 0`；把 日报 先跑完再重跑同一命令 ⇒ 打印 `git 脏 39`（同一命令两个数）。
    #    ⇒ 一律**直接取数**（证据.json 在不在都一样）。判据 = `--self-test` ⑲（旧实现必红）。
    #    ⚠️ 局部变量**不能**叫 `git_dirty`（同名 ⇒ Python 把整函数内的该名字判成局部，
    #    上面这行调用立刻 UnboundLocalError）—— 实测踩过，故用 `git_items`。
    _gd = git_dirty(root, ref_day=d)
    git_items = list(_gd.get("items") or [])
    git_crossday = list(_gd.get("crossday") or [])
    auto = {}
    if external:
        hp = root / "scripts" / "v2" / "质检" / "日更自动化体检.py"
        try:
            p = subprocess.run([_wrap_py(root), str(hp)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=600)
            tail = (p.stdout or "").strip().splitlines()
            auto = {"rc": p.returncode,
                    "fails": [x.strip() for x in tail if x.strip().startswith("✗")][:8]}
        except Exception as e:                                          # noqa: BLE001
            auto = {"error": str(e)[:200]}
    else:
        auto = {"error": "未跑（--no-external）：**这不是绿灯**"}

    r = {
        "n_calls": tr["n_calls"], "n_sessions_active": len(by_sid),
        "n_calls_top": tristate.get("n_total"), "n_calls_inner": None,
        "n_todo_write": tc.get("n_todo_write"),
        "n_sessions_audit": (audit or {}).get("n_sessions_active"),
        "n_sessions_sub": len(subs), "n_notes_matched": n_matched,
        # 🔴 群聊/团队口径（DEF-20261202-01，2026-12-02）：与子代理口径**分开**，不掺旧字段。
        #    `n_group_sessions` = 当天用 delegate_work 派过活的会话段数（含 Leader 的群聊会话）；
        #    `n_group_delegate_work` = 这些会话当天的 delegate_work 总次数。
        "n_group_sessions": len(group_sessions),
        "n_group_delegate_work": n_group_delegate,
        "group_sessions": group_sessions[:10],
        "group_scan": "轨迹 topcall（当日窗口）· 只认 delegate_work",
        "n_failed": lg["n_failed"], "n_unfinished": lg["n_unfinished"], "n_log_files": lg["n_files"],
        "failed_top": " ｜ ".join("%s×%s" % (x[0], x[2]) for x in (lg.get("failed_by") or [])[:5]),
        "tristate_txt": (("总 %s / 成功 %s / 失败 %s / 未知 %s（覆盖 %s%%）"
                          % (tristate.get("n_total"), tristate.get("n_ok"), tristate.get("n_fail"),
                             tristate.get("n_unknown"), tristate.get("coverage_pct")))
                         if tristate else "**证据包缺失**（见下缺口）"),
        "n_tool_fail": tristate.get("n_fail"),
        "n_retry_groups": (rt.get("n_groups") if rt else None) if audit else len(tr.get("retry") or []),
        "n_skills": len(skills_all), "n_skills_used": len(used),
        "n_defect_open": len(defects_open), "n_ledger_open": len(ledger_open),
        "n_ledger_approved": sum(1 for x in ledger_open if x.get("kind") == "approved"),
        "n_git_dirty": len(git_items),
        "n_git_crossday": len(git_crossday),
        "git_dirty_available": _gd.get("available"),
        "git_dirty_reason": _gd.get("reason", ""),
    }
    # 口径差：轨迹总数 − 审计顶层数 = 程序内分派次数（<0 说明两源时点差 ⇒ 显示 —
    # 但**不许静默**：把它写进 gaps，让下游知道两个数不是同一口径）
    try:
        if r["n_calls_top"] is not None:
            r["n_calls_inner"] = int(r["n_calls"]) - int(r["n_calls_top"])
            if r["n_calls_inner"] < 0:
                r["n_calls_inner"] = None
    except Exception:                                                   # noqa: BLE001
        r["n_calls_inner"] = None
    w = {
        "schema": 1, "date": d, "generated": _now_iso(),
        "audit_evidence": bool(audit), "audit_evidence_expected": _rel(root, ae),
        "audit_selfheal": audit_selfheal,
        "readings": r, "tristate": tristate, "modes": modes,
        "sessions": sorted(by_sid.values(), key=lambda s: -(s.get("n_calls") or 0)),
        "n_user_rounds": n_user_rounds,
        "todos": todos, "todos_trunc": todo_trunc,
        "stream": {"ok": not stream.get("note"), "note": stream.get("note") or "",
                   "n_msg_total": stream.get("n_msg_total"), "n_sessions": stream.get("n_sessions"),
                   "n_sessions_with_todo": stream.get("n_sessions_with_todo"),
                   "n_trace_todo_writes": tc.get("n_todo_write")},
        "stream_todos": stream_todos, "stream_msgs": stream_msgs,
        "notes": notes, "notes_trunc": notes_trunc,
        "err_classes": err_classes, "err_trunc": err_trunc,
        "err_samples": err_samples, "err_sample_trunc": err_sample_trunc,
        "retry": tr.get("retry") or [],
        "skills_all": skills_all, "skills_used": used, "skills_trunc": 0,
        "skills_unused": [s for s in skills_all if s not in dict(used)],
        "defects_open": defects_open, "defect_trunc": 0,
        "ledger_open": ledger_open, "ledger_trunc": 0,
        "git_dirty": git_items, "git_crossday": git_crossday, "automation": auto,
        "corrections": scan_dialogue(root, d, set(tr["sessions"].keys()), seen),
        "gaps": [
            "**两套解码器口径不同，不是矛盾**：轨迹 `轨迹\\` 记**每一次工具分派**（含 run_code 程序内调的 "
            "pwsh/read/grep），会话审计 `_evidence.json` 的 `n_calls_window` 只算**顶层** ⇒ "
            "两个总数必须标口径读（本清单 〇 节两者并列）",
            "**待办/回传以原始会话流为准**（`agent/inbox/spliced` + 未截断的 `todo_write` 参数）："
            "轨迹 JSONL 的 args 截断到 220 字 ⇒ 待办**假 0**；md 归档尾部启发式只命中约 15% 的段",
            "**读数窗口 = 生成时刻，不是整天**：本清单是快照（〇 节有生成时间）；生成之后的失败/回传"
            "不在里面 ⇒ 要整天口径请**当天收盘后**再跑一次（03:00 跑即覆盖前一整天）",
            "失败明细 `②b` 是**样本**（`top` 上限 40 条），`②` 的全量按粗因计数才是分母",
            "粗因按结果**尾部**切（约 300 字）⇒ 有相当比例从堆栈中段起，真因可能被截；"
            "要精读请看 `_evidence.json` 的 `top[].tail` 全文",
            "会话归档 `对话\\` 有滞后（`回看.py ingest` 每 30 分钟）⇒ 仍在写的会话可能读不全",
            "生产侧 `apps\\live\\data\\live.duckdb` **不在本链**（属生产模式自证范围）",
            "「调了技能但内容不合用」无从自动判定 ⇒ 需人工看对话",
            "本清单**只报事实**：待办与回传都是**候选**，是否算事、谁去做由判断层定",
        ],
    }
    if (r["n_sessions_active"] <= 6 and (r["n_calls"] or 0) < 200
            and r["n_defect_open"] == 0 and r["n_ledger_approved"] == 0):
        w["tier"] = "轻量"
    elif ((r["n_calls"] or 0) >= 1500 or (r["n_tool_fail"] or 0) >= 50
          or r["n_defect_open"] >= 3 or r["n_ledger_approved"] >= 1):
        w["tier"] = "大型"
    else:
        w["tier"] = "常规"
    return w


def cmd_工作树(root: Path, a) -> int:
    """工作树未提交项（主仓 + `SUB_REPOS` 各独立仓）—— **生产/开发模式收尾自检**（DEF-20261027-06）。

    为什么单独一条命令：生产会话"自述全部完成"后工作树仍脏，**已复发 4 次**
    （10-16 / 10-17 / 10-19 / 10-26），此前只有次日 03:00 的复盘会看见 ——
    那靠的是"另一班的记性"，不是判据。本条把**同一个真值**（`git_dirty()`，已含 `SUB_REPOS`
    各独立仓；2026-11-11 起只剩 `apps/sim_train`，另三仓已 subtree 并入主仓）暴露成收尾时能自己跑、rc 直接判的一条命令。

    口径与 `体检` / `证据包 ⑥` **完全一致**（都读 `git_dirty()`），不另写一份解码器。
    退出码：0 = 全部干净；1 = 有未提交项（或 git 不可用）。
    """
    g = git_dirty(root)
    if not g.get("available"):
        print(f"工作树：不可用（{g.get('reason')}）")
        return 1
    items = g.get("items") or []
    cross = g.get("crossday") or []
    by_repo = g.get("by_repo") or {}
    if getattr(a, "json", False):
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("复盘 工作树", not items,
                      data={"items": items, "crossday": cross, "by_repo": by_repo})
    else:
        head = f"工作树：{len(items)} 项未提交"
        if cross:
            head += f"（其中**跨夜** {len(cross)} 项 —— 过了夜还没提交 = 交付风险）"
        print(head)
        for ln in items[:30]:
            print("  " + ln)
        if len(items) > 30:
            print(f"  …… 另 {len(items) - 30} 项")
        if by_repo:
            print("  按仓：" + " · ".join(f"{k}={v}" for k, v in by_repo.items()))
        print("⇒ 收尾前必须：提交 / 或登记为未完成（**别在报告里说「全部完成」**）"
              if items else "✓ 工作树干净 —— 可以在报告里说「完成」")
    return 0 if not items else 1


def cmd_会话收尾(root: Path, a) -> int:
    d = getattr(a, "date", "") or (_today() - timedelta(days=1)).isoformat()
    if not DAY_RE.match(d):
        print("bad_args: --date 必须是 YYYY-MM-DD（实得 %r）" % d, file=sys.stderr)
        return 2
    try:
        w = build_wrap(root, d, external=not getattr(a, "no_external", False),
                       with_audit=not getattr(a, "no_audit", False))
    except Exception as e:                                              # noqa: BLE001
        print("internal: %s" % e, file=sys.stderr)
        return 3
    od = root / "报告" / "复盘" / d
    if not getattr(a, "no_write", False):
        od.mkdir(parents=True, exist_ok=True)
        (od / "会话收尾.json").write_text(json.dumps(w, ensure_ascii=False, indent=1), encoding="utf-8")
        (od / "会话收尾.md").write_text(_wrap_render_md(w), encoding="utf-8")
    if getattr(a, "json", False):
        _env("复盘 会话收尾", True, {"date": d, "tier": w["tier"], "readings": w["readings"],
                                     "out": _rel(root, od / "会话收尾.md")})
    else:
        r = w["readings"]
        print("会话收尾 · %s ｜ 规模 %s" % (d, w["tier"]))
        print("  调用 %s ｜ 会话段 %s（子/队友 %s，回传命中 %s）｜ 失败 %s ｜ 重试组 %s"
              % (r["n_calls"], r["n_sessions_active"], r["n_sessions_sub"], r["n_notes_matched"],
                 r["n_tool_fail"], r["n_retry_groups"]))
        _r_todo, _p_todo = _split_todo_rows(w["todos"] + w["stream_todos"])
        print("  待办 %s（**真遗留 %s** + 开局计划快照 %s）｜ 回传 原始流 %s 条 ｜ 技能 %s/%s ｜ 缺陷 open %s ｜ 台账 open %s（approved %s）｜ git 未提交 %s（跨天 %s）"
              % (len(_r_todo) + len(_p_todo), len(_r_todo), len(_p_todo),
                 (w.get("stream") or {}).get("n_msg_total"),
                 r["n_skills_used"], r["n_skills"], r["n_defect_open"],
                 r["n_ledger_open"], r["n_ledger_approved"],
                 r["n_git_dirty"], r.get("n_git_crossday")))
        print("  自动化体检 rc=%s %s" % (w["automation"].get("rc"),
                                       ((w["automation"].get("fails") or [""])[0])))
        print("  清单：报告\\复盘\\%s\\会话收尾.md" % d)
    return 0



# ---------------------------------------------------------------- ⑥ 待验收清单（2026-11-14）
# 🔴 为什么有它（老板 2026-11-14 08:25）：以前"单次回访"靠**当场 `schedule_create` 一条一次性提醒**，
#    结果"做一个就要设一个自动化任务"，任务套任务（提醒到点又写"到点再建一条"）⇒ 连环。
#    新模型：**默认动作 = 登记到待验收清单**，由既有固定轮（02:40 / 03:00 / 10:00）开轮逐条消费；
#    只有三类例外才允许新建一次性提醒（外部硬时点 / 精确到分钟窗口 / 老板点名）——
#    条款正本 = `apps\dsh_modes_preset\cordis.patch.yml` 的 staff persona。
#    本子命令**只做载体**（add/list/done/defer），不判红；判红在任务书（due≤today 未核 ⇒ 本轮红）。
WAIT_SUB = Path("_state") / "复盘"
WAIT_FILE = "待验收.jsonl"
WAIT_REQ = ("id", "created", "due", "title", "accept", "status", "owner")
WAIT_STATUS = ("open", "done", "dropped")


def wait_path(root: Path) -> Path:
    return root / WAIT_SUB / WAIT_FILE


def wait_load(root: Path) -> tuple:
    """→ (items, bad_lines)。与改进台账同口径：读 fail-open，坏行由调用方 fail-closed 处置。"""
    p = wait_path(root)
    items, bad = [], []
    if not p.is_file():
        return items, bad
    for i, ln in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        ln = ln.strip()
        if not ln:
            continue
        try:
            doc = json.loads(ln)
        except Exception as e:                                          # noqa: BLE001
            bad.append("第 %d 行不是 JSON：%s" % (i, e))
            continue
        miss = [k for k in WAIT_REQ if not str(doc.get(k) or "").strip()]
        if miss:
            bad.append("第 %d 行缺必填 %s" % (i, ",".join(miss)))
        if doc.get("status") not in WAIT_STATUS:
            bad.append("第 %d 行 status 非法：%r" % (i, doc.get("status")))
        items.append(doc)
    ids = [x.get("id") for x in items]
    dup = [k for k, v in Counter(ids).items() if v > 1]
    if dup:
        bad.append("id 重复：%s" % ",".join(map(str, dup)))
    return items, bad


def _wait_merge(disk: list, mine: list) -> list:
    """并发写合并（与 `_merge_ledger` 同规则）：同一 id 以内存版本为准，别人新增的行补回来。"""
    known = {str(x.get("id") or "") for x in mine}
    extra = [d for d in disk if str(d.get("id") or "") not in known]
    return list(mine) + extra


def _wait_dedupe(items: list) -> list:
    """同一 (title, due) 只留一条 —— 幂等判据的**写侧**兜底。

    读时判定挡不住并发：两个进程各自读到"没有"、各自 append 不同 id，最后会留下两条。
    这里在写侧再收一次口：优先留 done（有证据的那条），否则 created 最早的，再否则 id 最小。
    输出按 (due, id) 稳定排序 ⇒ 同一份账重复保存得到同样结果。
    """
    best: dict = {}
    for x in items:
        key = (str(x.get("title") or "").strip(), str(x.get("due") or ""))
        cur = best.get(key)
        if cur is None:
            best[key] = x
            continue
        rank_new = (0 if x.get("status") == "done" else 1,
                    str(x.get("created") or ""), str(x.get("id") or ""))
        rank_cur = (0 if cur.get("status") == "done" else 1,
                    str(cur.get("created") or ""), str(cur.get("id") or ""))
        if rank_new < rank_cur:
            best[key] = x
    return sorted(best.values(), key=lambda t: (str(t.get("due") or ""), str(t.get("id") or "")))


def wait_save(root: Path, items: list, *, merge: bool = True) -> list:
    p = wait_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    if merge and p.is_file():
        disk, _bad = wait_load(root)
        items = _wait_merge(disk, items)
    items = _wait_dedupe(items)
    tmp = p.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items), encoding="utf-8")
    os.replace(tmp, p)
    return items


def _wait_next_id(items: list, day: str) -> str:
    tag = day.replace("-", "")
    used = set()
    for x in items:
        m = re.match(r"^WAIT-%s-(\d+)$" % re.escape(tag), str(x.get("id") or ""))
        if m:
            used.add(int(m.group(1)))
    return "WAIT-%s-%02d" % (tag, max(used, default=0) + 1)


def _wait_err(a, act: str, code: str, msg: str, rc: int) -> int:
    if getattr(a, "json", False):
        _env("待验收 " + act, False, {}, code, msg)
    else:
        print("待验收 %s 失败（%s）：%s" % (act, code, msg), file=sys.stderr)
    return rc


#: 已签字账本里「到期要表态」的复核日（IMP-20261130-07 / DEF-20261130-06）：
#: `已知异常.json` 用 `复查日`、`缺口账本/*.json` 用 `复核日`。到期当天必须在
#: `复盘.py 待验收 list` 里可见 —— 否则账本"到期自动变红"却没人被提醒（KE-004 红了 8 天）。
LEDGER_DUE_WINDOW_DAYS = 7


def ledger_due_rows(root: Path, until: date, days: int = LEDGER_DUE_WINDOW_DAYS) -> list:
    """只读：扫已签字账本，返回**7 天内到期 / 已过期**的复核日条目。

    不判定、不改账本 —— 只把"该表态的条目"列出来（到期是否变红由各账本/判据自己管）。
    """
    horizon = until + timedelta(days=days)
    out: list = []

    def _add(src: str, item: dict, key: str) -> None:
        due = str(item.get(key) or "").strip()
        if not DAY_RE.match(due):
            return
        try:
            d = date.fromisoformat(due)
        except ValueError:
            return
        if d <= horizon:
            out.append({"source": src, "id": str(item.get("id") or "?"),
                        "due": due, "status": str(item.get("状态") or ""),
                        "why": str(item.get("定性") or item.get("判据")
                                   or item.get("现象") or "")[:90]})

    doc = _read_json(root / "_state" / "判据" / "已知异常.json") or {}
    for it in (doc.get("items") or []):
        if isinstance(it, dict):
            _add("已知异常", it, "复查日")
    gap_dir = root / "_state" / "缺口账本"
    if gap_dir.is_dir():
        for p in sorted(gap_dir.glob("*.json")):
            d2 = _read_json(p) or {}
            for it in (d2.get("items") or []):
                if isinstance(it, dict):
                    _add("缺口账本:" + p.stem, it, "复核日")
    out.sort(key=lambda r: (r["due"], r["source"], r["id"]))
    return out


def cmd_待验收(root: Path, a) -> int:
    act = str(getattr(a, "action", "") or "")
    items, bad_lines = wait_load(root)
    if bad_lines:
        # 坏行不静默：先修账（fail-closed），免得"清单看着空、其实有未核项"
        if getattr(a, "json", False):
            _env("待验收 " + act, False, {}, "bad_ledger", "；".join(bad_lines[:3]))
        else:
            print("待验收清单有坏行，先修账：" + "；".join(bad_lines[:3]), file=sys.stderr)
        return 1

    if act == "add":
        title = str(getattr(a, "title", "") or "").strip()
        accept = str(getattr(a, "accept", "") or "").strip()
        due = str(getattr(a, "due", "") or "").strip()
        if not title or not accept:
            return _wait_err(a, "add", "bad_args",
                             "title 与 accept 都必填（accept = 写死的验收判据）", 2)
        if not DAY_RE.match(due):
            return _wait_err(a, "add", "bad_due", "due 必须是 YYYY-MM-DD：%r" % due, 2)
        try:
            date.fromisoformat(due)
        except ValueError:
            return _wait_err(a, "add", "bad_due", "due 不是合法日期：%r" % due, 2)
        for old in items:
            if str(old.get("title") or "").strip() == title and str(old.get("due") or "") == due:
                if getattr(a, "json", False):
                    _env("待验收 add", True, {"created": False, "reason": "same_title_due",
                                              "item": old, "total": len(items)})
                else:
                    print("已存在（同 title+due 幂等，不新增）：%s  %s" % (old.get("id"), title))
                return 0
        item = {
            "id": _wait_next_id(items, _today().isoformat()),
            "created": _now_iso(),
            "due": due,
            "title": title,
            "accept": accept,
            "ref": str(getattr(a, "ref", "") or ""),
            "status": "open",
            "owner": str(getattr(a, "owner", "") or "").strip() or _whoami(),
            "closed_evidence": "",
            "closed_at": "",
            "history": [],
        }
        wait_save(root, items + [item])
        back, _ = wait_load(root)
        got = next((x for x in back if x.get("id") == item["id"]), None)
        if not got:
            return _wait_err(a, "add", "write_readback_failed",
                             "写后读回没找到 %s" % item["id"], 1)
        if getattr(a, "json", False):
            _env("待验收 add", True, {"created": True, "item": got, "total": len(back)})
        else:
            print("已登记：%s  due=%s  owner=%s  %s" % (got.get("id"), got.get("due"),
                                                        got.get("owner"), got.get("title")))
        return 0

    if act == "list":
        due = str(getattr(a, "due", "") or "").strip()
        st = str(getattr(a, "status", "open") or "open")
        today = _today().isoformat()
        rows = list(items)
        if st != "all":
            rows = [x for x in rows if x.get("status") == st]
        if due in ("today", "今日"):
            rows = [x for x in rows if str(x.get("due") or "") <= today]
            scope = "due<=%s" % today
        elif due in ("", "all"):
            scope = "all"
        else:
            if not DAY_RE.match(due):
                return _wait_err(a, "list", "bad_due",
                                 "due 只接受 today / YYYY-MM-DD / 省略：%r" % due, 2)
            rows = [x for x in rows if str(x.get("due") or "") == due]
            scope = "due=%s" % due
        rows.sort(key=lambda t: (str(t.get("due") or ""), str(t.get("id") or "")))
        open_due = [x for x in items
                    if x.get("status") == "open" and str(x.get("due") or "") <= today]
        # IMP-20261130-07：已签字账本的复核日（7 天内到期 / 已过期）也必须在同一处可见
        ldue = ledger_due_rows(root, _today())
        if getattr(a, "json", False):
            _env("待验收 list", True, {"scope": scope, "status": st, "n": len(rows),
                                       "n_open_due_today": len(open_due), "items": rows,
                                       "ledger_due": ldue, "n_ledger_due": len(ldue)})
        else:
            if not rows:
                print("待验收：0 条（%s / status=%s）" % (scope, st))
            else:
                print("待验收：%d 条（%s / status=%s）" % (len(rows), scope, st))
                print(_table(
                    [("id", False), ("due", False), ("owner", False),
                     ("status", False), ("title", False)],
                    [[x.get("id"), x.get("due"), x.get("owner"), x.get("status"), x.get("title")]
                     for x in rows]))
            if open_due:
                print("⚠️ due≤today 未核 %d 条（按任务书本轮判红）" % len(open_due))
            if ldue:
                print("🔵 账本复核日到期/临期 %d 条（7 天内或已过期，需表态：顺延/补数/转 accepted）："
                      % len(ldue))
                print(_table(
                    [("来源", False), ("id", False), ("复核日", False), ("状态", False), ("摘要", False)],
                    [[x["source"], x["id"], x["due"], x["status"], x["why"]] for x in ldue]))
        return 0

    if act == "done":
        wid = str(getattr(a, "id", "") or "").strip()
        ev = str(getattr(a, "evidence", "") or "").strip()
        if not ev:
            return _wait_err(a, "done", "bad_args",
                             "done 必须带 --evidence（证据路径 / 命令 / 读数摘录）", 2)
        hit = next((x for x in items if x.get("id") == wid), None)
        if hit is None:
            return _wait_err(a, "done", "unknown_id", "清单里没有 id=%r（未写盘）" % wid, 1)
        if hit.get("status") == "done":
            if getattr(a, "json", False):
                _env("待验收 done", True, {"already_done": True, "item": hit})
            else:
                print("已核销过（幂等）：%s" % wid)
            return 0
        hit["status"] = "done"
        hit["closed_at"] = _now_iso()
        hit["closed_evidence"] = ev
        hit["closed_by"] = str(getattr(a, "by", "") or "").strip() or _whoami()
        wait_save(root, items)
        back, _ = wait_load(root)
        got = next((x for x in back if x.get("id") == wid), None)
        if not got or got.get("status") != "done" or not got.get("closed_evidence"):
            return _wait_err(a, "done", "write_readback_failed",
                             "写后读回状态不对：%s" % wid, 1)
        if getattr(a, "json", False):
            _env("待验收 done", True, {"already_done": False, "item": got})
        else:
            print("已核销：%s  evidence=%s" % (wid, ev))
        return 0

    if act == "defer":
        wid = str(getattr(a, "id", "") or "").strip()
        due = str(getattr(a, "due", "") or "").strip()
        why = str(getattr(a, "why", "") or "").strip()
        if len(why) < 5:
            return _wait_err(a, "defer", "bad_args", "顺延必须写 --why（≥5 字）", 2)
        if not DAY_RE.match(due):
            return _wait_err(a, "defer", "bad_due", "新 due 必须是 YYYY-MM-DD：%r" % due, 2)
        try:
            if date.fromisoformat(due) <= _today():
                return _wait_err(a, "defer", "bad_due",
                                 "新 due 必须晚于今天（%s），否则不叫顺延" % _today().isoformat(), 2)
        except ValueError:
            return _wait_err(a, "defer", "bad_due", "新 due 不是合法日期：%r" % due, 2)
        hit = next((x for x in items if x.get("id") == wid), None)
        if hit is None:
            return _wait_err(a, "defer", "unknown_id", "清单里没有 id=%r（未写盘）" % wid, 1)
        if hit.get("status") != "open":
            return _wait_err(a, "defer", "bad_status",
                             "只有 open 项能顺延（%s 现在是 %s）" % (wid, hit.get("status")), 1)
        hist = list(hit.get("history") or [])
        hist.append({"at": _now_iso(), "from": hit.get("due"), "to": due, "why": why,
                     "by": str(getattr(a, "by", "") or "").strip() or _whoami()})
        hit["history"] = hist
        hit["due"] = due
        wait_save(root, items)
        back, _ = wait_load(root)
        got = next((x for x in back if x.get("id") == wid), None)
        if not got or got.get("due") != due:
            return _wait_err(a, "defer", "write_readback_failed",
                             "写后读回 due 不对：%s" % wid, 1)
        if getattr(a, "json", False):
            _env("待验收 defer", True, {"item": got})
        else:
            print("已顺延：%s → due=%s（理由：%s）" % (wid, due, why))
        return 0

    return _wait_err(a, act or "(none)", "bad_args", "动作只接受 add|list|done|defer", 2)


# ---------------------------------------------------------------- main
#: 子命令单一来源（`help --json` 与门禁 F13 判据都读它；与下面 `add_parser` 的五个子解析器一一对应）
SUBCOMMANDS = (
    ("日报", "采集一天的事实 → 证据包（--date/--no-write/--no-external）"),
    ("台账", "改进项台账闭环（add|list|block|kind|close|drop）"),
    ("体检", "门禁入口：自检 + 判断篇新鲜度 + 台账结构（--days）"),
    ("会话收尾", "读当天所有会话 → 抽待办/错误面/技能面/收尾清单"),
    ("待验收", "待验收清单载体（add|list|done|defer；due≤today 未核由任务书判红）"),
    ("工作树", "四仓工作树未提交项（收尾自检，rc 0=干净）"),
)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                               # noqa: BLE001
            pass
    # `help --json` 必须在 argparse **之前**拦：argparse 会把 `help` 当未知子命令（rc=2），
    # 机器侧就枚举不到子命令了（门禁 F13；envelope 与 `md_tools help --json` 同构）。
    _argv = sys.argv[1:]
    if _argv and _argv[0] == "help" and "--json" in _argv[1:]:
        from _cli import emit_subcommands_json                          # noqa: PLC0415
        emit_subcommands_json("复盘", SUBCOMMANDS)
        return 0
    ap = argparse.ArgumentParser(description="复盘日报（按日 × 模式复盘 + 改进台账闭环）")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="库根（自检用夹具目录）")
    ap.add_argument("--vault", default=str(DEFAULT_VAULT), help="投资知识库根")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="sub")

    p = sub.add_parser("日报", help="采集一天的事实 → 证据包")
    p.add_argument("--date", default="")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--no-external", action="store_true",
                   help="不跑外部探针（md_tools status / 预设体检）；会在证据里**登记缺口**")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("台账", help="改进项台账（闭环）")
    nest = p.add_subparsers(dest="action")
    q = nest.add_parser("add")
    q.add_argument("--mode", required=True, choices=["dev", "prod", "both"])
    q.add_argument("--title", required=True)
    q.add_argument("--action", dest="action_txt", required=True)
    q.add_argument("--accept", required=True)
    q.add_argument("--evidence", default="")
    q.add_argument("--ref", default="")
    q.add_argument("--severity", default="mid", choices=["high", "mid", "low"])
    q.add_argument("--kind", default="track", choices=["approved", "track"],
                   help="approved = 老板已批/已下达（**要求当天清**，跨天判红）；track = 长期跟踪（缺省）")
    q.add_argument("--date", default="")
    q.add_argument("--review-by", dest="review_by", default="",
                   help="复核日 YYYY-MM-DD（缺省 = 登记日 +14 天）；到期必须表态：做/block/drop（IMP-20261027-04）")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("list")
    q.add_argument("--open", dest="open_only", action="store_true")
    q.add_argument("--limit", type=int, default=40)
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("audit", help="track 超期审计（**只读数、不批量改**；超期项必须逐条分类）")
    q.add_argument("--days", type=int, default=14, help="超期阈值（天，缺省 14）")
    q.add_argument("--severity", default="", choices=["", "high", "mid", "low"],
                   help="只看某一档严重度（缺省全看）")
    q.add_argument("--limit", type=int, default=40)
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("block", help="卡在外部 ⇒ 挂起（**必须写理由 + 触发条件**，降级为 WARN 但仍可见）")
    q.add_argument("--id", required=True)
    q.add_argument("--why", required=True)
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("kind", help="改 kind（approved ⇄ track）")
    q.add_argument("--id", required=True)
    q.add_argument("--kind", dest="to_kind", required=True, choices=["approved", "track"])
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("reaffirm",
                        help="复核后继续跟踪（到期表态的第 4 条路：顺延复核日 + 写清为什么现在不做）")
    q.add_argument("--id", required=True)
    q.add_argument("--why", required=True)
    q.add_argument("--review-by", dest="review_by", default="")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("reopen",
                        help="blocked → open（**触发条件已达成**才能回到待办：卡外部时用 block，条件到了用它）")
    q.add_argument("--id", required=True)
    q.add_argument("--why", required=True, help="达成的是哪个触发条件 + 证据（≥10 字）")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("review",
                        help="定/改**复核日**（只收 open|blocked；必须晚于今天 + 写理由；"
                             "不产生顺延语义、不计 reaffirm_n）")
    q.add_argument("--id", required=True)
    q.add_argument("--review-by", dest="review_by", required=True)
    q.add_argument("--why", required=True,
                   help="为什么定这个复核日、到日子该看什么（≥10 字）")
    q.add_argument("--by", default="",
                   help="执行者标识（缺省 = 环境变量 ADATA_AGENT / DSH_AGENT_NAME，否则 用户@主机）")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("close")
    q.add_argument("--id", required=True)
    q.add_argument("--note", required=True)
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("drop")
    q.add_argument("--id", required=True)
    q.add_argument("--why", required=True)
    q.add_argument("--json", action="store_true")

    p = sub.add_parser("体检", help="门禁入口：自检 + 判断篇新鲜度 + 台账结构")
    p.add_argument("--days", type=int, default=3)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("会话收尾", help="机械层「读当天所有会话 → 抽待办/错误面/技能面/收尾清单」")
    p.add_argument("--date", default="")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--no-external", action="store_true", help="不跑自动化体检（会在清单里登记缺口）")
    p.add_argument("--no-audit", action="store_true",
                   help="缺会话审计证据包时不自愈（默认自愈：调 .agents\\Agent\\会话审计\\lib\\证据包.py）")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("待验收", help="待验收清单（单次回访的默认载体；不新建 schedule 任务）")
    nest = p.add_subparsers(dest="action")
    q = nest.add_parser("add", help="登记待验收项（同 title+due 幂等，不产生两条）")
    q.add_argument("--title", required=True)
    q.add_argument("--accept", required=True, help="写死的验收判据（到点照它核，不许含糊）")
    q.add_argument("--due", required=True, help="到期日 YYYY-MM-DD")
    q.add_argument("--ref", default="", help="关联引用（改进台账 id / 缺陷单 / 报告路径）")
    q.add_argument("--owner", default="", help="责任人（缺省 = 当前 Agent 标识；固定轮消费时填 staff）")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("list", help="列清单（--due today = 含逾期未核项）")
    q.add_argument("--due", default="", help="today | YYYY-MM-DD | 省略=全部")
    q.add_argument("--status", default="open", choices=["open", "done", "dropped", "all"])
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("done", help="核销（必须带证据；未知 id ⇒ rc=1 且不写盘）")
    q.add_argument("--id", required=True)
    q.add_argument("--evidence", required=True, help="证据路径 / 命令 / 读数摘录")
    q.add_argument("--by", default="", help="执行者标识（缺省 = 当前 Agent）")
    q.add_argument("--json", action="store_true")
    q = nest.add_parser("defer", help="顺延到期日（必须晚于今天 + 写理由；留痕在 history）")
    q.add_argument("--id", required=True)
    q.add_argument("--due", required=True, help="新到期日 YYYY-MM-DD（必须晚于今天）")
    q.add_argument("--why", required=True, help="为什么顺延（≥5 字）")
    q.add_argument("--by", default="")
    q.add_argument("--json", action="store_true")
    p = sub.add_parser("工作树", help="四仓工作树未提交项（收尾自检，rc 0=干净）")
    p.add_argument("--json", action="store_true")


    a = ap.parse_args()
    if a.self_test:
        # 自检不写生产账本（临时夹具）；夹具输出**一律静音**（只留最后的判读行）
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc, fails, n = self_test()
        print("复盘自检：%s（%d 项检查，失败 %d）" % ("PASS" if rc == 0 else "FAIL", n, len(fails)))
        for f in fails:
            print("  ✗ " + f)
        return rc
    if not a.sub:
        ap.print_help()
        return 2
    root = Path(a.root)
    log = _日志setup("复盘", console=False)
    if a.sub == "日报":
        rc = cmd_日报(root, a)
    elif a.sub == "台账":
        if not getattr(a, "action", ""):
            print("bad_args: 台账 需要 add|list|close|drop|block|kind", file=sys.stderr)
            rc = 2
        else:
            rc = cmd_台账(root, a)
    elif a.sub == "工作树":
        rc = cmd_工作树(root, a)
    elif a.sub == "会话收尾":
        rc = cmd_会话收尾(root, a)
    elif a.sub == "待验收":
        if not getattr(a, "action", ""):
            print("bad_args: 待验收 需要 add|list|done|defer", file=sys.stderr)
            rc = 2
        else:
            rc = cmd_待验收(root, a)
    elif a.sub == "体检":
        rc = cmd_体检(root, a)
    else:
        rc = 2
    # ⚠️ 必须显式收尾（契约 §2.6 陷阱①：sys.exit(main()) 先解析内建 exit）
    log.done(rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())