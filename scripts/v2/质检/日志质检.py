# -*- coding: utf-8 -*-
r"""日志域质检（门禁「日志域质检」，2026-10-12 新增 · 第 30 域）
================================================================
**为什么单开一域**：日志系统最典型的失效是「静默退化成没有」——
脚本还在跑、终端还在滚，但 logs\ 里什么都没留下（接入被回退 / 目录不可写 / 字段被改残 /
令牌明文进盘 / 无人剪枝撑爆盘）。这些**没有任何数据域会红**：T1~T10 查的是库里的数、
健康检查查的是新鲜度。本域把「日志系统本身还活着、且没在漏水」变成机械判据。

判据（每条都有**必然失败的负例**，--self-test 自证能红，见 .agents\docs\日志系统.md §6.1）：
  L1 布局与字段：目录/文件名/必填字段/类型/run_id 与文件名一致/ts 格式/level 值域/无越界字段
  L2 完整性：每行可解析、seq 恰为 1..N 的排列、只有最新文件末行可为截断（在跑的 run）、其余坏行=0
  L3 覆盖：登记表（日更十步写方 + 门禁入口）里的脚本必须**源码级已接入**（缺 = FAIL）
             动态部分（近 N 天真跑过）只报 WARN —— 今天没跑不等于坏
  L4 脱敏：近期日志里不得出现已注册令牌字面量 / token 类键名的明文值 / Bearer 明文
  L5 保留：最老日期不得超期、总量不得超上限、prune 计划可算、目录里不得有非日志垃圾
  L6 跨语言同构：Rust adata_log::SCHEMA 与 Python 日志.SCHEMA 同值；两侧记录字段集合一致

用法：
    python 日志质检.py [--json] [--days 3] [--root DIR] [--keep-days 30]
    python 日志质检.py --self-test        # 判据自证（正例必过 + 负例必红）
退出码：0 PASS（含 WARN）/ 1 FAIL / 2 bad_args
"""
_KNOWN_FLAGS = ("--json", "--days", "--root", "--keep-days", "--self-test")

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
V2 = ROOT / "scripts" / "v2"
sys.path.insert(0, str(ROOT / "scripts" / "v2" / "质检"))
from _common import emit_verdict, out                                  # noqa: E402

sys.path.insert(0, str(V2))
import 日志 as LOGMOD                                                  # noqa: E402
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402


SEGMOD = LOGMOD                                                       # 段命名/封口口径与工具**同源**
SEG_MANIFEST_DIR = "_seal"
L9_MAX_FILES_PER_DAY = 20        # 判据 1（老板口径）：单日文件数 ≤20；ADATA_LOG_L9_MAX_FILES 可调
ENV_L9_MAX_FILES = "ADATA_LOG_L9_MAX_FILES"

# ---------------------------------------------------------------- 存量 / 新增 分账线（**只影响读数，不影响判据**）
# 2026-10-22 的封口并发事故在 2026-10-23 09:50 前后修完落盘 ⇒ 用这个时刻把「事故期存量」与「修复后新增」
# 分开报。**归属按段文件 mtime**（不是按记录内容时间；段被合并时记录会被搬走，内容年龄不可再追溯）。
# ⚠️ 这一行不参与任何档位判定：判据仍是「任一条不合规 ⇒ FAIL」，分账只是让人一眼分清"老账 / 新病"。
ACCIDENT_CUT = "2026-10-23 09:50:00"
ACCIDENT_CUT_TS = datetime.strptime(ACCIDENT_CUT, "%Y-%m-%d %H:%M:%S").timestamp()

PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
MD_TOOLS = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
ADATA_LOG_RS = ROOT / "crates" / "adata_log" / "src"

REQUIRED = list(LOGMOD.REQUIRED_FIELDS)
OPTIONAL = ["chain_id", "dur_ms", "rc", "ok", "data", "err"]
LEVELS_OK = {"DEBUG", "INFO", "WARN", "ERROR", "CRITICAL"}
RUN_RE = re.compile(r"^(\d{8}-\d{6})-(\d+)-(.+?)\.jsonl(\.\d+)?$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+08:00$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------- L2 窄豁免（2026-11-13，REQ-20261113-10 B）
# 背景（现场取证见 `.agents\docs\已知陷阱.md`「同秒同 pid 撞 run_id」条）：**修复前** run_id 只有秒级精度
# （`20261111-010517-33040-md_tools`）⇒ 同一秒里批量起进程 + pid 复用，两个进程算出**同一个 run_id**，
# 段里于是出现 `seq=1,1,2,2`（两对 start/finish）。修复侧：Python `fb200c0`（`日志.py::make_run_id` 加
# 6 位微秒 ⇒ 时间戳 15 位）/ Rust `3150d93`（`adata_log/src/lib.rs::run_stamp`）—— 11-12 / 11-13 实测零重复。
# ⚠️ 这是**存量窄豁免**，不是放宽判据：四条必须同时满足（缺一条就按原判据判红）——
#   ① 日目录 < LEGACY_DUP_CUTOFF（截点写死；要动截点 = 重新取证，不是改个数字）；
#   ② run_id 的时间段是 **6 位秒级**（无微秒）—— 新格式带微秒（15 位）⇒ **11-12 之后的新日志一个字不豁免**；
#   ③ 该 (日,run) 恰好只有「2×run.start + 2×run.finish」四行、同 pid、同一秒（就是那次撞 id 的形态；
#      多一行 msg / 跨秒 / 两个 pid 都不算）；
#   ④ 全窗最多 LEGACY_DUP_MAX_SITES 处 —— **超出即自动失效**（新事故/回归不许被这条洗绿）。
LEGACY_DUP_CUTOFF = "2026-11-12"
LEGACY_DUP_MAX_SITES = 1
LEGACY_DUP_RID_RE = re.compile(r"^\d{8}-\d{6}-\d+-.+$")

# 接入登记表（契约 §6.2 正本）：日更十步写方 + 质检/门禁入口。改名单 = 改判据。
ADOPTED = [
    "落地/交易日历刷新.py", "落地/日切片落地.py", "落地/分钟腾讯日更.py", "落地/复权因子xdxr.py",
    "落地/复权因子落地.py", "落地/派生频率落地.py", "落地/加密日更.py", "落地/公告日更.py",
    "落地/公告事件派生.py", "落地/公告PDF归档.py", "落地/研报日更.py", "落地/研报汇总.py",
    "落地/ETF日更.py", "落地/ETF公司行为.py", "落地/财务数据落地.py", "落地/财务免费源日更.py",
    "落地/财务指标工厂.py", "落地/财务时点事件落地.py", "落地/指数日线腾讯.py",
    "落地/知识库入库.py", "落地/知识库源存档.py", "落地/分钟备用通道.py",
    "元数据/元数据清洗.py", "元数据/同步元数据表.py",
    "质检/门禁.py", "质检/run_all.py", "质检/健康检查.py", "质检/未定义名检查.py", "质检/_common.py",
    "复盘.py",           # 2026-10-14 新增：每日复盘（门禁「复盘域」入口，夜间 DSH 任务的驱动脚本）
]


def _bootstrap_ok(rel: str) -> bool:
    p = V2 / rel
    if not p.is_file():
        return False
    t = p.read_text(encoding="utf-8", errors="replace")
    return ("from 日志 import setup" in t) or ("from _common import" in t) or ("import _common" in t)


# ---------------------------------------------------------------- 扫描
def legacy_dup_exempt(day: str, rid: str, acc: dict) -> tuple:
    """L2 窄豁免的**唯一判据**（纯函数：只读 day/rid/acc，不改任何状态；条件见 LEGACY_DUP_CUTOFF 上方注释）。

    返回 `(是否豁免, 原因)`：`真` 表示这个 (日,run) 的 `seq=1,1,2,2` 属**修复前 run_id 撞号**存量。
    额度（全窗 ≤ LEGACY_DUP_MAX_SITES）由调用方在 scan() 里记账 —— 纯函数不持有状态，才能被自检逐条证伪。
    """
    if not day or day >= LEGACY_DUP_CUTOFF:
        return False, "日目录 %s ≥ 截点 %s（新日志不豁免）" % (day or "?", LEGACY_DUP_CUTOFF)
    if not LEGACY_DUP_RID_RE.match(rid):
        return False, "run_id 时间段不是 6 位秒级（修复后带微秒）⇒ 不豁免"
    ev = acc.get("ev_c") or {}
    if ev.get("run.start") != 2 or ev.get("run.finish") != 2 or sum(ev.values()) != 4:
        return False, "事件形态不是「2×start + 2×finish 共 4 行」（实得 %s）" % dict(sorted(ev.items()))
    pids = list(acc.get("pids") or ())
    if len(pids) != 1:
        return False, "pid 不唯一（%s）⇒ 不是同秒撞 id 形态" % pids
    secs = list(acc.get("secs") or ())
    if len(secs) != 1:
        return False, "跨秒（%s）⇒ 不是同秒撞 id 形态" % secs
    return True, ("存量：修复前 run_id 无微秒，同秒同 pid（%s）撞成同一 run_id ⇒ seq 1,1,2,2"
                  % pids[0])


def scan(root: Path, days: int) -> dict:
    """扫日志根：**按 run_id 聚合**读（2026-10-17 分段改造），L1/L2 的语义不变、写法更严。

    三处随分段而变的写法（都是**更严**，见设计确认稿 O7）：
      ① 文件名规则：段名 `seg-<key>-<NNNN>.jsonl[.tmp]` 与旧的 `<run_id>.jsonl[.N]` 都合规；
         **旧规则「run_id == 文件名」只对旧布局成立**；段布局改判「run_id 的日期前缀 == 所在日目录」
         （抓「写错天」，旧规则抓不到）且「同一 run_id 不跨日目录」；
      ② 末行截断：**只有 `.tmp`（在写）与旧的单 run 活文件的末行可以写一半**；
         **已封口 `.jsonl` 一行坏行都不许有**（旧口径下「最新文件末行」是唯一的容忍点）；
      ③ seq 判据从「每文件」改成「每 run」（段里有很多 run）——语义本来就是 per-run（契约 §2.2）。
    """
    st = {"root": str(root), "exists": root.is_dir(), "files": 0, "records": 0, "bytes": 0,
          "l1": [], "l2": [], "days": {}, "oldest": "", "newest": "", "raw_hits": [],
          "seg_files": 0, "old_files": 0, "tmp_files": 0, "sealed_files": 0,
          "bad_sealed": [], "orphan_tmp": [], "n_runs": 0, "run_days": {}}
    if not root.is_dir():
        return st
    day_dirs = [p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)]
    day_dirs.sort(key=lambda p: p.name, reverse=True)
    picked = day_dirs[: max(1, days)]
    if day_dirs:
        st["oldest"], st["newest"] = day_dirs[-1].name, day_dirs[0].name
    import time as _t
    now = _t.time()
    for d in picked:
        sizes = 0
        for f in sorted(d.iterdir()):
            if not f.is_file():
                continue
            sizes += f.stat().st_size
            st["bytes"] += f.stat().st_size
            if f.name == "README.md":
                continue
            is_seg = bool(SEGMOD.SEG_NAME_RE.match(f.name))
            is_tmp = f.name.endswith(SEGMOD.SEG_TMP_SUFFIX)
            if not is_seg and not RUN_RE.match(f.name):
                st["l1"].append("L1 文件名不合契约：%s（应为 <run_id>.jsonl[.N] 或 seg-<key>-<NNNN>.jsonl[.tmp]）" % f)
                continue
            st["files"] += 1
            if is_seg:
                st["seg_files"] += 1
                if is_tmp:
                    st["tmp_files"] += 1
                    try:
                        age = now - f.stat().st_mtime
                        if age > SEGMOD.ORPHAN_AGE:
                            st["orphan_tmp"].append("%s（%.1f 小时没人写也没封口）" % (f.name, age / 3600.0))
                    except Exception:                            # noqa: BLE001
                        pass
                else:
                    st["sealed_files"] += 1
            else:
                st["old_files"] += 1
            tolerate_tail = bool(is_tmp or (not is_seg and f.name.endswith(".jsonl")
                                            and not re.search(r"\.jsonl\.\d+$", f.name)))
            # 「存量 / 新增」归属：**按段文件 mtime**（不是按记录内容时间）。切点 = 事故修复落盘时刻。
            # 只用于**读数分账**，不参与任何判据档位（判据仍是"任一条即 FAIL"）。
            try:
                f_new = f.stat().st_mtime >= ACCIDENT_CUT_TS
            except Exception:                                    # noqa: BLE001
                f_new = False
            st.setdefault("file_new", {})[f.name] = f_new
            per_run = {}                       # run_id -> 该 run 在本文件里的聚合（seqs/bad/trunc/n/pid）
            seqs, bad, trunc, n = [], 0, False, 0
            bad_sealed_here = 0
            cur = None
            l1_here = [0]
            def _l1add(note):                 # L1 条目同一处收口：既进明细，也按段做存量/新增计数
                st["l1"].append(note)
                l1_here[0] += 1
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                pend = None
                lines = []
                for line in fh:
                    lines.append(line)
                for i, line in enumerate(lines):
                    is_last = (i == len(lines) - 1)
                    s = line.rstrip("\n")
                    if not s.strip():
                        continue
                    try:
                        r = json.loads(s)
                    except Exception:                            # noqa: BLE001
                        if is_last and tolerate_tail:
                            trunc = True                          # 在写文件的末行写一半：容忍
                        else:
                            bad += 1                              # 已封口段/中间坏行 ⇒ L2 要红
                            if is_seg and not is_tmp:
                                bad_sealed_here += 1
                        continue
                    n += 1
                    st["records"] += 1
                    for k in REQUIRED:
                        if k not in r:
                            _l1add("L1 缺必填字段 %s：%s:seq=%s" % (k, f.name, r.get("seq")))
                    for k in r:
                        if k not in REQUIRED and k not in OPTIONAL:
                            _l1add("L1 越界字段 %s：%s" % (k, f.name))
                    if r.get("schema") != LOGMOD.SCHEMA:
                        _l1add("L1 schema != %s：%s" % (LOGMOD.SCHEMA, f.name))
                    if r.get("level") not in LEVELS_OK:
                        _l1add("L1 level 非法 %r：%s" % (r.get("level"), f.name))
                    if not TS_RE.match(str(r.get("ts", ""))):
                        _l1add("L1 ts 不合契约 %r：%s" % (r.get("ts"), f.name))
                    rid = str(r.get("run_id") or "")
                    # ① 旧布局：run_id 必须等于文件名；② 段布局：run_id 的日期前缀必须 == 目录日（更严）
                    if is_seg:
                        if rid[:8] != d.name.replace("-", ""):
                            _l1add("L1 run_id(%s) 的日期前缀与目录日(%s) 不一致：%s" % (rid, d.name, f.name))
                    elif rid != f.name.split(".jsonl")[0]:
                        _l1add("L1 run_id(%s) 与文件名(%s) 不一致" % (rid, f.name))
                    if not isinstance(r.get("seq"), int):
                        _l1add("L1 seq 非整数：%s" % f.name)
                    if not isinstance(r.get("pid"), int):
                        _l1add("L1 pid 非整数：%s" % f.name)
                    seqs.append(r.get("seq"))
                    pr = per_run.setdefault(rid, {"seqs": [], "bad": 0, "trunc": False, "n": 0})
                    pr["seqs"].append(r.get("seq"))
                    pr["n"] += 1
                    # 🔴 2026-10-19 修：L2 的 seq 校验必须**按 (日,run) 跨段聚合** ——
                    # 段会在 run 中途滚（实测 20261018-233231-31336-md_tools：seq1 在 seg-misc-0619、
                    # seq2 在 seg-misc-0622）⇒ 逐文件判会把"合法的跨段 run"误判成跳号（假红）。
                    # 聚合后重复/跳号照样能红（双写 1|1,2 必红），所以**不是放宽**。
                    _acc = st.setdefault("seq_by_run", {}).setdefault(
                        "%s|%s" % (d.name, rid), {"seqs": [], "files": []})
                    _acc["seqs"].append(r.get("seq"))
                    if f.name not in _acc["files"]:
                        _acc["files"].append(f.name)
                    # L2 窄豁免的取证（2026-11-13）：只在 seq 判红时才用（见 legacy_dup_exempt）。
                    # 全量记录都是 list/dict（**不用 set**：st 会被 json 序列化），pid/秒各留前 4 个即可判形态。
                    _ev = str(r.get("event") or "")
                    _evc = _acc.setdefault("ev_c", {})
                    _evc[_ev] = _evc.get(_ev, 0) + 1
                    _pid = r.get("pid")
                    _pids = _acc.setdefault("pids", [])
                    if _pid not in _pids and len(_pids) < 4:
                        _pids.append(_pid)
                    _ts_s = str(r.get("ts") or "")
                    _secs = _acc.setdefault("secs", [])
                    if len(_ts_s) >= 19 and _ts_s[:19] not in _secs and len(_secs) < 4:
                        _secs.append(_ts_s[:19])
                    st["run_days"].setdefault(rid, set()).add(d.name)      # 同一 run 不许跨日目录
                    lvl = str(r.get("level"))
                    st.setdefault("by_level", {})
                    st["by_level"][lvl] = st["by_level"].get(lvl, 0) + 1
                    if r.get("event") == "run.finish":
                        st.setdefault("finished", 0)
                        st["finished"] = st.get("finished", 0) + 1
                        st.setdefault("rcs", {})
                        st["rcs"][str(r.get("rc"))] = st["rcs"].get(str(r.get("rc")), 0) + 1
            # 坏行归账：旧布局（一 run 一文件）可归到那个 run 头上；段布局只记文件级（L2 判文件）
            if l1_here[0]:
                # L1 的**存量 / 新增分账**（与 L2 同口径：按段文件 mtime 归属）
                if f_new:
                    st["l1_new"] = st.get("l1_new", 0) + l1_here[0]
                    st.setdefault("l1_new_files", set()).add(f.name)
                else:
                    st["l1_old"] = st.get("l1_old", 0) + l1_here[0]
                    st.setdefault("l1_old_files", set()).add(f.name)
            if bad:
                st["l2"].append("L2 坏行 %d 条：%s（%s）" % (bad, f.name,
                                                              "已封口段 ⇒ 一行都不许坏"
                                                              if bad_sealed_here
                                                              else "**新增**（在写段 + 旧布局）坏行"))
                if bad_sealed_here:
                    st["bad_sealed_lines"] = st.get("bad_sealed_lines", 0) + bad_sealed_here
                    st["l2_bad_entries"] = st.get("l2_bad_entries", 0) + 1
                    if f_new:
                        st["bad_new_lines"] = st.get("bad_new_lines", 0) + bad_sealed_here
                        st.setdefault("bad_new_files", set()).add(f.name)
                else:
                    # 「存量 vs 新增」分账：在写段/旧布局的坏行单列（对用户口径就是"新增"）
                    st["bad_tmp_lines"] = st.get("bad_tmp_lines", 0) + (bad - bad_sealed_here)
                    st["bad_tmp_files"] = st.get("bad_tmp_files", 0) + 1
            if trunc and not tolerate_tail:
                st["l2"].append("L2 已封口文件出现截断末行：%s（封口段必须完整）" % f.name)
                st["l2_trunc_entries"] = st.get("l2_trunc_entries", 0) + 1
            if bad_sealed_here:
                st["bad_sealed"].append("%s（%d 条坏行）" % (f.name, bad_sealed_here))
            if not is_seg and (bad or trunc):
                rid_one = f.name.split(".jsonl")[0]
                if rid_one in per_run:
                    per_run[rid_one]["bad"] += bad
                    per_run[rid_one]["trunc"] = per_run[rid_one]["trunc"] or trunc
            # L2 的 seq 判据**挪到日循环之后按 (日,run) 跨段判**（2026-10-19 修，见 seq_by_run）
            st["n_runs"] = st.get("n_runs", 0) + len(per_run)
        st["days"][d.name] = sizes
    # L2：seq 必须是 1..N 的排列 —— **按 (日,run_id) 跨段聚合**后判（段会在 run 中途滚）
    st.setdefault("legacy_dup_exempt", 0)
    st.setdefault("legacy_dup_sites", [])
    st.setdefault("legacy_dup_over_quota", 0)
    for _k, _acc in sorted(st.get("seq_by_run", {}).items()):
        _xs = [x for x in _acc["seqs"] if isinstance(x, int)]
        if _xs and sorted(_xs) != list(range(1, len(_xs) + 1)):
            _day_k, _rid_k = _k.split("|", 1)
            _ex, _why = legacy_dup_exempt(_day_k, _rid_k, _acc)
            if _ex and st["legacy_dup_exempt"] < LEGACY_DUP_MAX_SITES:
                # 存量窄豁免（2026-11-13，REQ-20261113-10 B）：命中 ⇒ 不记判据条目、不判红；原因进 L2 notes
                st["legacy_dup_exempt"] += 1
                st["legacy_dup_sites"].append("%s in %s（%s）" % (_rid_k, "+".join(_acc["files"]), _why))
                continue
            if _ex:
                st["legacy_dup_over_quota"] += 1
                _why += "；⚠️ 豁免额度已用尽（上限 %d 处）⇒ 按原判据判红" % LEGACY_DUP_MAX_SITES
            st["l2"].append("L2 seq 不是 1..N 的排列（重复/跳号）：run=%s in %s（n=%d, uniq=%d%s）%s"
                            % (_rid_k, "+".join(_acc["files"]), len(_xs), len(set(_xs)),
                               "，跨 %d 段已聚合" % len(_acc["files"]) if len(_acc["files"]) > 1 else "",
                               ("｜" + _why) if _ex else ""))
            st["l2_seq_entries"] = st.get("l2_seq_entries", 0) + 1
            # seq 条目同样做存量/新增归属：**任一**参与段是老的 ⇒ 记存量（保守，不把老账算成新增）
            _fn = st.get("file_new") or {}
            _is_new = all(_fn.get(_n, False) for _n in _acc["files"])
            if _is_new:
                st["l2_seq_new"] = st.get("l2_seq_new", 0) + 1
                st.setdefault("l2_seq_new_runs", set()).add(_k)
            else:
                st["l2_seq_old"] = st.get("l2_seq_old", 0) + 1
                st.setdefault("l2_seq_old_runs", set()).add(_k)
    # 🔴 截断必须**先记总数再截**（2026-10-23 修：原来直接 `[:20]` ⇒ 判据只报前 20 条、
    #    一次"6 段坏行"其实有 32 段 725 条 ⇒ 读数骗人，和 DEF-20261017-01「别把上限当总数」同型）。
    st["l1_total"] = len(st["l1"])
    st["l2_total"] = len(st["l2"])
    st["l1"] = st["l1"][:20]
    st["l2"] = st["l2"][:20]
    return st


# ---------------------------------------------------------------- 脱敏扫描（L4）
def scan_secrets(root: Path, days: int) -> list:
    hits = []
    try:
        LOGMOD._load_token_file()
        literals = [v for v in list(LOGMOD._LITERALS) if len(v) >= 8]
    except Exception:                                                # noqa: BLE001
        literals = []
    literals += [s for s in (os.environ.get("ADATA_LOG_SECRETS") or "").split(",") if len(s.strip()) >= 8]
    key_re = re.compile(r'"(token|secret|password|passwd|pwd|authorization|cookie|api[_-]?key|'
                        r'access[_-]?key|private[_-]?key)"\s*:\s*"([^"]{6,})"', re.I)
    bearer_re = re.compile(r'(?i)\b(?:bearer|authorization)\b\s*[:=]?\s*[A-Za-z0-9._\-]{8,}')
    if not root.is_dir():
        return hits
    day_dirs = sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                      key=lambda p: p.name, reverse=True)[: max(1, days)]
    for d in day_dirs:
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.name == "README.md":
                continue
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except Exception:                                        # noqa: BLE001
                continue
            for lit in literals:
                if lit and lit in txt:
                    hits.append("L4 已注册令牌明文出现在 %s" % f.name)
            for m in key_re.finditer(txt):
                if m.group(2).strip() not in ("***", "", "null"):
                    hits.append("L4 键名 %s 的明文值出现在 %s" % (m.group(1), f.name))
            for m in bearer_re.finditer(txt):
                if "***" not in m.group(0):
                    hits.append("L4 Bearer/Authorization 明文出现在 %s" % f.name)
            if len(hits) > 20:
                return hits[:20]
    return hits[:20]


# ---------------------------------------------------------------- L6 跨语言同构
def rust_schema() -> "tuple[int | None, str]":
    """从 Rust 源里取 pub const SCHEMA（源级比对，不依赖 exe 是否重建）。"""
    if not ADATA_LOG_RS.is_dir():
        return None, "crates/adata_log/src 不存在（Rust 侧未落地）"
    for f in sorted(ADATA_LOG_RS.glob("*.rs")):
        t = f.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"pub const SCHEMA:\s*i64\s*=\s*(\d+)", t)
        if m:
            return int(m.group(1)), f.name
    return None, "未找到 pub const SCHEMA"


def l6_compare(py_schema, rs_schema, py_keys, rs_keys) -> "tuple[str, list]":
    """纯函数：同构判据本体（自检可直接喂负例）。"""
    notes = []
    if rs_schema is None:
        return "WARN", ["L6 无法比对：Rust adata_log 未落地或未找到 SCHEMA"]
    if int(py_schema) != int(rs_schema):
        notes.append("L6 SCHEMA 不一致：Python=%s Rust=%s" % (py_schema, rs_schema))
    allowed = set(REQUIRED) | set(OPTIONAL)
    for who, keys in (("Python", py_keys), ("Rust", rs_keys)):
        miss = [k for k in REQUIRED if k not in keys]
        if miss:
            notes.append("L6 %s 记录缺必填字段：%s" % (who, miss))
        extra = [k for k in keys if k not in allowed]
        if extra:
            notes.append("L6 %s 记录含越界字段：%s" % (who, extra))
    if rs_keys and py_keys and set(rs_keys) - set(py_keys):
        notes.append("L6 Rust 有 Python 没有的字段：%s" % sorted(set(rs_keys) - set(py_keys)))
    if notes:
        return "FAIL", notes
    return "PASS", ["L6 两侧 SCHEMA=%s 且字段集合同构（%d 必填 + %d 可选）"
                    % (py_schema, len(REQUIRED), len(OPTIONAL))]


def _probe_log_files(d: Path) -> list:
    """探针取文件：**段（.jsonl / .jsonl.tmp）与旧布局都要认** —— `*.jsonl` glob 匹配不到 `.jsonl.tmp`，
    分段后会得到空列表（症状 = L6 假红「Python 记录缺必填字段」全空，2026-10-17 分段改造时实测）。"""
    out = [p for p in d.rglob("*.jsonl") if p.is_file()]
    out += [p for p in d.rglob("*.jsonl.tmp") if p.is_file()]
    return sorted(out)


def rust_runtime_keys(tmp: Path) -> "tuple[list, str]":
    """实跑 md_tools.exe（无参，rc=2）写进临时日志目录，取一条记录的字段集合。"""
    if not MD_TOOLS.is_file():
        return [], "md_tools.exe 不存在"
    d = tmp / "rust"
    d.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "ADATA_LOG_DIR": str(d), "ADATA_LOG_CONSOLE": "0"}
    try:
        subprocess.run([str(MD_TOOLS)], capture_output=True, env=env, timeout=60)
    except Exception as e:                                           # noqa: BLE001
        return [], "跑 md_tools.exe 失败：%s" % e
    files = _probe_log_files(d)
    if not files:
        return [], "md_tools.exe 未写出日志（未接入 adata_log 或未重建）"
    for line in files[-1].read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            return sorted(json.loads(line).keys()), files[-1].name
        except Exception:                                            # noqa: BLE001
            continue
    return [], "Rust 日志无可解析记录"


def python_keys(tmp: Path) -> "tuple[list, str]":
    """子进程用 Python 内核写一条记录，取字段集合（与 Rust 侧同法比对）。"""
    d = tmp / "py"
    code = ("import sys,os;sys.path.insert(0,%r);import 日志;"
            "lg=日志.setup('契约探针');lg.info('x');lg.done(0)") % str(V2)
    env = {**os.environ, "ADATA_LOG_DIR": str(d), "ADATA_LOG_CONSOLE": "0"}
    try:
        subprocess.run([PY, "-c", code], capture_output=True, env=env, timeout=120)
    except Exception as e:                                           # noqa: BLE001
        return [], "跑 Python 探针失败：%s" % e
    files = _probe_log_files(d)
    if not files:
        return [], "Python 探针未写出日志"
    for line in files[-1].read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            return sorted(json.loads(line).keys()), files[-1].name
        except Exception:                                            # noqa: BLE001
            continue
    return [], "Python 日志无可解析记录"


# ---------------------------------------------------------------- O1/O2 操作台账（2026-10-12 新增）
OPS_HOOK = "A-data review ingest"      # 2026-10-12 由 A-data ops ingest 更名（模块合并为 回看.py）
OPS_STATE = LOGMOD.DEFAULT_DIR / ".ops_state.json"


def _ops_source_dir() -> Path:
    env = os.environ.get("ADATA_DSH_SESSIONS")
    if env:
        return Path(env)
    return Path(os.environ.get("USERPROFILE", "")) / ".dsh" / "sessions" / "--E-A-data--"


def ops_freshness(root: Path) -> list:
    """O1 台账新鲜度 + O2 被动触发是否挂着（操作台账：人对本项目的操作 + 结果）。

    判据口径：**源有新活动、台账没跟上**才算问题；源本身不动（没人用机器）⇒ PASS，不误报。
      · 源 = DSH 会话文件最新 mtime（本工作区 --E-A-data--）
      · 水位 = logs 目录下 .ops_state.json 的 updated（每次成功 ingest 都写）
      · 滞后 > 3h ⇒ WARN；> 24h ⇒ FAIL（等于被动采集死了）
    ⚠️ 没有 op 记录且没有水位文件 ⇒ 视为"操作台账未启用"PASS（不拿未启用的功能判红）。
    """
    import datetime as _dt
    res = []
    has_ops = False
    if root.is_dir():
        for d in sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                        key=lambda p: p.name, reverse=True)[:2]:
            for f in d.glob("*.jsonl"):
                try:
                    with open(f, "r", encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            if '"event":"op.' in line.replace(" ", ""):
                                has_ops = True
                                break
                except Exception:                                    # noqa: BLE001
                    pass
                if has_ops:
                    break
            if has_ops:
                break
    state = root / ".ops_state.json"
    if not state.is_file() and not has_ops:
        res.append({"id": "O1", "verdict": "PASS", "notes": ["O1 操作台账未启用（无 op.* 记录、无水位文件）"]})
        return res
    src = _ops_source_dir()
    files = sorted(src.glob("*/session.v4.jsonl.zstd")) if src.is_dir() else []
    if not files:
        res.append({"id": "O1", "verdict": "WARN",
                    "notes": ["O1 观测不到 DSH 会话源（%s）⇒ 台账新鲜度本次未验" % src]})
    else:
        newest = max(f.stat().st_mtime for f in files)
        wm = None
        try:
            upd = json.loads(state.read_text(encoding="utf-8")).get("updated") if state.is_file() else None
            if upd:
                wm = _dt.datetime.fromisoformat(upd)
        except Exception:                                            # noqa: BLE001
            wm = None
        if wm is None:
            res.append({"id": "O1", "verdict": "WARN",
                        "notes": ["O1 台账有记录但读不到水位（%s 缺失/坏）⇒ 跑 回看.py ingest" % state.name]})
        else:
            lag_h = (newest - wm.timestamp()) / 3600.0
            if lag_h > 24:
                res.append({"id": "O1", "verdict": "FAIL",
                            "notes": ["O1 台账滞后 %.1f 小时（源已更新、水位没动）—— 被动采集死了："
                                      "跑 回看.py ingest 或 hook install" % lag_h]})
            elif lag_h > 3:
                res.append({"id": "O1", "verdict": "WARN",
                            "notes": ["O1 台账滞后 %.1f 小时（>3h）—— 计划任务可能没在跑：回看.py hook status" % lag_h]})
            else:
                src_txt = _dt.datetime.fromtimestamp(newest, LOGMOD.CST).strftime("%m-%d %H:%M")
                res.append({"id": "O1", "verdict": "PASS",
                            "notes": ["O1 台账新鲜：源最新 %s，水位滞后 %.1f 小时，观测 %d 个会话"
                                      % (src_txt, lag_h, len(files))]})
    st = _ops_hook_state()
    verdict_o2, notes_o2 = judge_ops_hook(st)
    res.append({"id": "O2", "verdict": verdict_o2, "notes": notes_o2})
    return res


#: O2 的"新鲜"窗口：与 O1 的 WARN 线同口径（3 小时）。
O2_MAX_AGE_S = 3 * 3600
#: 插件侧载体（2026-11-19 起 review-ingest 的真正载体；Windows 任务已 Disabled）
_DSH_HOME = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
PLUGIN_TASKS_JSON = str(_DSH_HOME / "profiles" / "web" / "node_modules"
                        / "@local" / "dsh-data-daily" / "tasks.json")
#: 引擎的**终态**流水（每行一次 run 的终态；路径见 engine.js 头注释 `$DSH_HOME/storages/data-daily/`）
PLUGIN_RUNS_JSONL = str(_DSH_HOME / "storages" / "data-daily" / "runs.jsonl")


def judge_ops_hook(st: dict, *, now: float = None, max_age_s: float = O2_MAX_AGE_S):
    r"""O2 判定（**纯函数**，可复算 ⇒ 能变红）：被动采集是不是**真的还在跑**。

    🔴 2026-11-19 修（假绿）：旧实现只问 `schtasks /Query` 的 **rc==0**（= 任务还在不在），
    不看 Enabled / next_run / last_run。实测：`\A-data review ingest` 自 2026-11-03 起
    **Disabled + next_run=N/A**、16 天没跑过，而 O2 一直 PASS —— 只有 O1 叫。
    （DEF：迁移到 DSH 插件时这条链掉了；现在载体 = 插件 `tasks.json` 的 `review-ingest`。）

    判定（任一不满足 ⇒ WARN 并点名是哪条，不合并成一句"在挂着"）：
      A. 载体存在：插件侧 `review-ingest` 在案 **或** 计划任务已注册；
      B. 载体**启着**：插件侧 `enabled!=false` **且** Windows 任务非 Disabled；
      C. 有**下次运行**：插件侧 `nextFireLocal` 非空 **或** `next_run` 不是 N/A；
      D. 最近一次**真跑过**：插件侧 `runs.jsonl` 最近 success 在 `max_age_s` 内
         **或** `last_run` 在窗口内。
    """
    now = time.time() if now is None else float(now)
    bad = []
    if not st.get("plugin_task") and not st.get("registered"):
        return "WARN", ["O2 被动采集**载体不存在**：插件 `review-ingest` 与计划任务「%s」都不在 ⇒ "
                        "台账只能手动 ingest：回看.py hook install" % OPS_HOOK]
    if st.get("plugin_task") and st.get("plugin_enabled") is False:
        bad.append("插件任务 `review-ingest` 是 enabled=false")
    if st.get("registered") and st.get("windows_state") == "Disabled" and not st.get("plugin_task"):
        bad.append("计划任务「%s」状态 Disabled（且没有插件载体接棒）" % OPS_HOOK)
    if not st.get("next_run") and not (st.get("plugin_task") and st.get("plugin_cron")):
        bad.append("没有下次运行时间（next_run=N/A 且插件任务无 cron）")
    last = st.get("last_success_ts")
    if last is None:
        bad.append("没有任何成功记录（%s / runs.jsonl 均无 success）"
                   % ("计划任务" if st.get("registered") else "计划任务未注册"))
    elif (now - float(last)) > max_age_s:
        bad.append("最近一次成功在 %.1f 小时前（>%.0f 小时）"
                   % ((now - float(last)) / 3600.0, max_age_s / 3600.0))
    if bad:
        return "WARN", ["O2 被动采集**看着在挂、其实没在跑**：" + "；".join(bad) +
                        "（载体 = 插件 `review-ingest`；Windows 任务保持 Disabled 是预期）"]
    return "PASS", ["O2 被动采集在跑：载体=%s，cron/下次 %s，最近成功 %s"
                    % ("插件 review-ingest" if st.get("plugin_task") else "计划任务「%s」" % OPS_HOOK,
                       st.get("plugin_cron") or st.get("next_run") or "-",
                       datetime.fromtimestamp(float(last), LOGMOD.CST).strftime("%m-%d %H:%M"))]


def _run_record_name(rec: dict) -> str:
    """`runs.jsonl` 一行属于哪个任务 —— **字段名是 `task`**（2026-11-19 实测；`taskId`/`id` 只在旧形态/别处出现）。

    单独抽出来是为了让「只认 taskId」这种回退**能被自检直接判红**（回归 c）。
    """
    return str(rec.get("task") or rec.get("taskId") or rec.get("id") or "")


def _run_record_ok(rec: dict) -> bool:
    """`runs.jsonl` 的一行是不是「成功」。

    🔴 2026-11-19 实测的真实形状（引擎 `apps/dsh_data_daily`）：
        `{"runId","task","trigger","startedAt":<epoch ms>,"endedAt":<epoch ms>,
          "exitCode":0,"signal":null,"timedOut":false,"spawnError":null,"durationMs",…}`
       —— **任务名字段叫 `task`**（不是 `taskId`），也**可能没有 `status`**。
       旧实现按 `taskId` + `status=='success'` 判 ⇒ 13:00 review-ingest 真成功却被判成
       「没有任何成功记录」（O2 假红）。因此这里两种形态都要认：
         · 有 `status` ⇒ 只认 `success`；
         · 没有 `status` ⇒ `exitCode == 0` 且未超时、无 spawn 错、无信号。
    """
    st = rec.get("status")
    if st is not None:
        return str(st) == "success"
    return (rec.get("exitCode") == 0
            and not rec.get("timedOut")
            and not rec.get("spawnError")
            and rec.get("signal") in (None, "", 0))


def _run_record_ts(rec: dict):
    """取一行的结束/开始时刻（epoch 秒，float）；取不到 ⇒ None（**不抛**）。"""
    for k in ("endedAt", "finishedAt", "startedAt", "at"):
        if rec.get(k) is not None:
            try:
                return _parse_iso_ts(rec.get(k))
            except Exception:                                    # noqa: BLE001
                continue
    return None


def _ops_hook_state() -> dict:
    """收集 O2 需要的四类事实（**只读**，任何一路取不到就给 None，绝不抛）。"""
    st = {"registered": False, "windows_state": None, "next_run": None,
          "last_run": None, "last_success_ts": None,
          "plugin_task": False, "plugin_enabled": None, "plugin_cron": None}
    try:
        p = subprocess.run(["schtasks", "/Query", "/TN", OPS_HOOK, "/FO", "LIST"],
                           capture_output=True, timeout=30)
        st["registered"] = p.returncode == 0
        txt = (p.stdout or b"").decode("utf-8", "replace")
        for ln in txt.splitlines():
            k, _, v = ln.partition(":")
            k, v = k.strip(), v.strip()
            if k in ("Status", "状态"):
                st["windows_state"] = v
            elif k in ("Next Run Time", "下次运行时间"):
                st["next_run"] = None if v.upper().startswith("N/A") else v
            elif k in ("Last Run Time", "上次运行时间"):
                st["last_run"] = v
    except Exception:                                                # noqa: BLE001
        pass
    # 插件侧（真正载体）：tasks.json 里有没有 review-ingest + runs.jsonl 最近一次 success
    try:
        doc = json.loads(open(PLUGIN_TASKS_JSON, encoding="utf-8").read())
        for t in doc.get("tasks") or []:
            if str(t.get("id")) == "review-ingest":
                st["plugin_task"] = True
                st["plugin_enabled"] = t.get("enabled") is not False
                st["plugin_cron"] = (t.get("schedule") or {}).get("expr") or t.get("cron")  # 引擎由 cron 算下次运行时刻
                break
    except Exception:                                                # noqa: BLE001
        pass
    try:
        newest_success = None
        with open(PLUGIN_RUNS_JSONL, encoding="utf-8") as f:          # 逐行读，只看 review-ingest
            for ln in f:
                ln = ln.strip()
                if not ln or "review-ingest" not in ln:
                    continue
                try:
                    rec = json.loads(ln)
                except Exception:                                    # noqa: BLE001
                    continue
                name = _run_record_name(rec)
                if name != "review-ingest":
                    continue
                if _run_record_ok(rec):
                    ts = _run_record_ts(rec)
                    if ts is None:
                        continue
                    newest_success = max(newest_success or 0, ts)
        st["last_success_ts"] = newest_success
    except Exception:                                                # noqa: BLE001
        pass
    if st["last_success_ts"] is None and st.get("last_run"):
        try:
            st["last_success_ts"] = _parse_iso_ts(st["last_run"])
        except Exception:                                            # noqa: BLE001
            st["last_success_ts"] = None
    return st


def _parse_iso_ts(v) -> float:
    """把 `2026/11/3 15:57:01` / ISO8601（含 +08:00 / Z）/ **epoch 秒或毫秒** 解成 epoch 秒；解不出就抛。

    🔴 引擎 `runs.jsonl` 的时间是 **epoch 毫秒整数**（2026-11-19 实测 `startedAt:1795064400692`），
       按 ISO 解会抛 ⇒ 整个"最近成功"判据静默失效（O2 据此误报过）。数值分支必须在这里。
    """
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        n = float(v)
        return n / 1000.0 if n > 1e11 else n                      # >1e11 必是毫秒
    s = str(v).strip()
    if s.isdigit():                                               # 字符串形态的 epoch
        n = float(s)
        return n / 1000.0 if n > 1e11 else n
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except Exception:                                    # noqa: BLE001
            continue
    s2 = s.replace("Z", "+00:00")
    return datetime.fromisoformat(s2).timestamp()


# ---------------------------------------------------------------- L7 未收尾
#: 文件 mtime 在这个时间窗内 = 可能**正在跑**的进程 ⇒ 不计入未收尾（否则每次跑日更都会假红）。
L7_TOL_MIN = 30
#: **常驻进程白名单**（argv 里出现这些子命令就**不算未收尾**）—— 它们的设计就是"被 kill 才结束"，
#: 没有 run.finish 是**预期**，不是静默失效。实测（2026-10-14）：sim_train 的 14 个未收尾
#: 全是 `serve --port N --quiet`（控制台/服务端被关掉）。
#: ⚠️ 白名单必须**窄**：只放交互式/常驻工具，**数据链路脚本一律不许进**（那才是要抓的）
#: ——每加一条都要写明"为什么它的未收尾是正常的"。
L7_DAEMON_ARGS: tuple[str, ...] = ("serve", "watch")


def l7_unfinished(root: Path, days: int = 3, tol_min: int = L7_TOL_MIN, now: float | None = None,
                  hist_hours: float | None = None) -> dict:
    """→ {"days": [{day, runs, unfinished, ratio, top, runs_stale, unfinished_stale}],
         "worst_ratio": float, "n_unf_stale": int, "n_run_stale": int}

    **为什么需要 L7**（2026-10-14 实测缺口）：L1~L6 没有一条判据看"run 有没有收尾"，
    而当天 1871 个 run 文件里 **180 个只有 run.start、既无 run.finish 也无 run.abort**
    （≈9.6%）—— 全部来自 `md_tools` 里仍走 `std::process::exit` 的路径（kb/alpha/…，
    见 `main.rs` 的注释）。⇒ 这类"进程起过、结果没落账"的事实在日志系统里
    **只能靠人想起来去看 `日志.py stats`**，判据侧一片绿（L3b 只要求"有任意 run.finish"）。

    口径（严进）：只认**同一天内**既有 run.start、又没有 run.finish / run.abort 的文件；
    `tol_min` 内改动过的文件**整体排除**（可能是活着的进程，不是缺陷）。

    **`hist_hours`（缺省 None = 全算）**：把"很久以前那些**已知已修**的历史文件"单列
    （`*_stale`），只在 `ratio/worst_ratio` 里用窗口内的量。
    为什么：修完根因之后，旧文件会带着旧账在保留期里赖 30 天 —— 那期间 L7 会一直红，
    而"长期红"正是训练人忽略告警的经典路径。窗口内的量才是"现在还有没有在漏"。
    ⚠️ 历史量**必须照报不误**（不许静默丢弃），只是不参与判档 —— 否则就是拿窗口当遮羞布。
    """
    now = time.time() if now is None else now
    out = {"days": [], "worst_ratio": 0.0, "n_unf_stale": 0, "n_run_stale": 0}
    if not root.is_dir():
        return out
    dd = sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                key=lambda p: p.name, reverse=True)[: max(1, days)]
    for d in dd:
        n_run = n_unf = 0
        n_run_s = n_unf_s = 0
        top: dict[str, int] = {}
        for f in sorted(d.glob("*.jsonl")):
            try:
                age = now - f.stat().st_mtime
                if age < tol_min * 60:
                    continue                       # 可能正在跑 ⇒ 不判
                stale = bool(hist_hours) and age > hist_hours * 3600
                starts = finishes = aborts = 0
                logger = ""
                argv: list = []
                with open(f, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        try:
                            r = json.loads(line)
                        except Exception:          # noqa: BLE001
                            continue
                        ev = r.get("event")
                        if ev == "run.start":
                            starts += 1
                            if not argv:
                                a = (r.get("data") or {}).get("argv")
                                if isinstance(a, list):
                                    argv = a
                        elif ev == "run.finish":
                            finishes += 1
                        elif ev == "run.abort":
                            aborts += 1
                        if not logger and r.get("logger"):
                            logger = str(r.get("logger"))
                if not starts:
                    continue
                # 常驻进程白名单（见 L7_DAEMON_ARGS）：**精确匹配 argv 元素**（不做子串匹配 ——
                # `--watch-dir` 这类参数会被子串误命中，那是假阴性）。
                if any(str(x) in L7_DAEMON_ARGS for x in argv):
                    continue
                bad = finishes == 0 and aborts == 0
                if stale:
                    n_run_s += 1
                    if bad:
                        n_unf_s += 1
                    continue
                n_run += 1
                if bad:
                    n_unf += 1
                    top[logger or f.stem] = top.get(logger or f.stem, 0) + 1
            except Exception:                      # noqa: BLE001
                continue
        ratio = (n_unf / n_run) if n_run else 0.0
        out["days"].append({"day": d.name, "runs": n_run, "unfinished": n_unf, "ratio": ratio,
                            "top": sorted(top.items(), key=lambda kv: -kv[1])[:5],
                            "runs_stale": n_run_s, "unfinished_stale": n_unf_s})
        out["worst_ratio"] = max(out["worst_ratio"], ratio)
        out["n_unf_stale"] += n_unf_s
        out["n_run_stale"] += n_run_s
    return out


#: **实测窗口**（小时）：只有这个窗口内的 run 参与判档；更老的只报数、不判档。
#: 为什么需要（2026-10-14）：修掉 `process::exit` 根因后，**旧文件会带着旧账在 30 天保留期里赖着**
#: ⇒ 期间 L7 天天红 ⇒ "长期红训练人忽略告警"。窗口 = "拿现在的代码去量现在的行为"；
#: 历史量照报（`n_unf_stale`），只是不当成"现在还在漏"。
#: ⚠️ 取 24h 的理由：一天足够跑满所有日更/每小时任务；再短会让"今天凌晨的正常量"忽隐忽现。
L7_HIST_HOURS = 24.0


def l7_exit_paths(src_dir: Path = None) -> list[str]:
    """→ 违规列表：调了 `std::process::exit` 却没在**前 3 行内**收尾的 site。

    **为什么要这条**：L7 抓到的未收尾里最大一坨就是我们自己的代码走 `process::exit`
    绕过 `run.finish`（2026-10-14 实测 md_tools×1278 一天）。修法只有一种：exit 前先
    `adata_log::finish(rc)`。**修完必须有判据守住"别再长回来"** ——
    否则下一个人加个 exit 分支，L7 只会变成一条天天红、慢慢被忽略的告警（长期误报训练人忽略告警）。

    口径：`exit(...)` 前 3 行内出现 `adata_log::finish(` 即视为已收尾（Python 侧是 `log.done(`）。
    不做跨函数分析（那会把判据做脆），只抓"一眼可见的漏接"。
    """
    src_dir = src_dir or (ROOT / "scripts" / "md_tools" / "src")
    bad: list[str] = []
    if not src_dir.is_dir():
        return bad
    for f in sorted(src_dir.glob("*.rs")):
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        for i, ln in enumerate(lines):
            s = ln.strip()
            if s.startswith("//") or s.startswith("///"):
                continue
            if "std::process::exit(" not in s:
                continue
            if s.startswith("pub fn") or s.startswith("fn "):
                continue
            win = "\n".join(lines[max(0, i - 3): i])
            if ("adata_log::finish(" in win) or ("log.done(" in win):
                continue
            bad.append("%s:%d  %s" % (f.name, i + 1, s[:80]))
    return bad


# ---------------------------------------------------------------- 判据汇总
def l7_level(n_unf: int, n_run: int, worst_ratio: float) -> str:
    """L7 档位（纯函数，便于自证）：宽限见 l7_unfinished；错开当日记账。

    数值取法（**实测标定，不是拍脑袋**）：2026-10-14 修掉 md_tools 的 `process::exit` 分支前，
    近 3 天未收尾率稳定在 8.4~8.7%（1763/20895）—— 其中绝大部分是 md_tools 的已知路径 +
    少量被 kill 的长任务。修掉之后这个数会掉到 2% 以下（历史文件仍带着旧账，会随保留期滚出）。
    ⇒ WARN 线取 **20%**（远高于"少量被 kill"的正常水位，又低于"整条链路静默失效"的量级）；
      FAIL 线取 **50% 或 150 个/天**（那种量级只可能是系统性旁路收尾）。
    ⚠️ 不许把档位放宽成"只要不是 100% 就不报"：这条判据要抓的正是"**一小部分**路径静默失效"
    （2026-10-14 实测：9% 来自 `std::process::exit` 那条分支，其余 91% 全正常）。
    """
    if not n_run:
        return "PASS"                       # 没跑过任何东西 ⇒ L3b 会报，不在本条重复报
    if worst_ratio > 0.50 or n_unf > 150:
        return "FAIL"
    if worst_ratio > 0.20 or n_unf > 20:
        return "WARN"
    return "PASS"


#: **默认窗口余量提前告警线**（%）：默认窗口余量 < 此值 ⇒ WARN（**提示，不是判据主体**；
#: 见 DEF-20261017-02 建议动作 3）。可用 `ADATA_LOG_L8_MARGIN_PCT` 调；设 0 = 关掉这条提示。
L8_MARGIN_WARN_PCT = 20.0
ENV_MARGIN_PCT = "ADATA_LOG_L8_MARGIN_PCT"


def l8_level(day_max: int, window_sum: int, cap: int) -> str:
    """L8 档位（纯函数，便于自证）—— **仪器量程**：日志.py 的**默认读数**会不会被上限截断。

    口径（2026-10-17 立，缺陷单 DEF-20261017-01；**同日按 DEF-20261017-02 收严**）：
      · `day_max > cap` ⇒ **FAIL**：窗口内**某一天**的 run 文件数超过默认上限 ⇒ 那天（及之后的天）
        的 `stats/grep/回看` 读数会被截断（**方向永远是少报**，10-15 真值 6838/929 失败 vs 工具只报 4000/405 就是这条）；
      · `window_sum > cap` ⇒ **FAIL**（2026-10-17 **由 WARN 收严**）：**默认窗口**累计超上限
        ⇒ `stats --days 7`（工具默认读数）就是被截断的，正是本单要防的"默认读数少报"；
        ⚠️ 收严前的 WARN 口径建于"门禁那条命令的 3 天窗口"上 —— 那是**看错窗口**（N1），
        3 天不超并不能说默认 7 天不超（实测同一时刻：3 日余量 1,936，7 日余量仅 5,194 / 上限 50,000）。
      · 都不超 ⇒ PASS，并把余量报出来。

    ⚠️ 用 `>`（不是 `>=`）：单日文件数**恰好**等于上限时，`iter_runs` 全部读到了（已读==总数）
    ⇒ 判红是**假红**；而假红会训练人忽略告警（本仓反复踩过）。判据要咬的是"真截断"。
    """
    if cap and day_max > cap:
        return "FAIL"
    if cap and window_sum > cap:
        return "FAIL"
    return "PASS"


def l8_margin_level(window_sum: int, cap: int, pct: float = None) -> str:
    """余量提前告警（纯函数）：默认窗口余量 < `pct`% ⇒ WARN，否则 PASS。

    **为什么单列**：它是**提示**（"快溢出了，趁早处理"），不是"读数已经错了"——
    所以只 WARN、且只在 `l8_level` 已 PASS 时参与档位（**不许拿它盖过 FAIL，也不许拿它放宽 FAIL**）。
    """
    if pct is None:
        try:
            pct = float(os.environ.get(ENV_MARGIN_PCT, "") or L8_MARGIN_WARN_PCT)
        except Exception:                                            # noqa: BLE001
            pct = L8_MARGIN_WARN_PCT
    if not cap or pct <= 0:
        return "PASS"
    return "WARN" if (cap - window_sum) < cap * pct / 100.0 else "PASS"


def l8_range(root: Path, days: int = 3, max_files=None, judge_days=None) -> dict:
    """仪器量程判据：逐日数 run 文件（只列目录、不解析 —— 与 `日志.py` 的"总数"同源同法）。

    **判据窗口 = 工具的默认窗口**（`LOGMOD.DEFAULT_DAYS`，现为 7 天），`days`（本次命令窗口）
    只作为**对照**报出来 —— 这是 N1 的修法：判据断言的对象是"**默认**读数会不会少报"，
    就必须拿默认窗口去算，而不是拿门禁那条命令恰好传的 `--days 3`。
    两个数都印在输出里（"本次窗口 / 默认窗口"），谁也别想含糊。
    """
    # ① 仪器能不能跑（N2）：cap 非法（0/负数/超上界，含环境变量通道）⇒ 仪器拒跑 ⇒ FAIL
    cap_err = ""
    try:
        cap = LOGMOD.resolve_max_files(max_files)
    except ValueError as e:
        cap = 0
        cap_err = str(e)
    win = int(judge_days if judge_days else getattr(LOGMOD, "DEFAULT_DAYS", 7))
    per_day = []
    if root.is_dir():
        dd = sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                    key=lambda p: p.name, reverse=True)[: max(1, win)]
        for d in dd:
            try:
                names = [n for n in os.listdir(d) if ".jsonl" in n and os.path.isfile(d / n)]
            except Exception:                                        # noqa: BLE001
                continue
            groups = {n.split(".jsonl")[0] for n in names}
            per_day.append({"day": d.name, "n_runs": len(groups), "n_files": len(names)})
    day_max = max([p["n_files"] for p in per_day], default=0)
    window_sum = sum(p["n_files"] for p in per_day)
    head = ("L8 仪器量程：**判据窗口 = 工具默认 %d 天**（本次命令窗口 %d 天；实际存在 %d 个日目录）｜"
            "累计 %d 个 run 文件 / 最大单日 %d（%s）  vs 日志.py 读取上限 %s" % (
                win, days, len(per_day), window_sum, day_max,
                next((p["day"] for p in per_day if p["n_files"] == day_max), "-"),
                ("拒跑（cap 非法）" if cap_err else str(cap))))
    if cap_err:
        # 仪器死了 —— 这一条必须红：判据算的是"读数可不可信"，仪器根本不跑时"绿"是**假绿**（N2）
        return {"verdict": "FAIL", "per_day": per_day, "max_files": cap, "day_max": day_max,
                "window_sum": window_sum, "judge_days": win, "cap_error": cap_err,
                "notes": [head,
                          "L8 ✗ **仪器当前拒跑**（读取上限非法）⇒ 本条判据无法成立、且 `日志.py` 的 "
                          "stats/grep/回看 全部拒跑：%s" % cap_err,
                          "L8 修法：把 %s 设回 [1, %d] 区间（或删掉该环境变量用默认 %d）；"
                          "也可对单条命令传 `--max-files N`" % (
                              LOGMOD.ENV_MAX_FILES, LOGMOD.MAX_FILES_CEILING, LOGMOD.DEFAULT_MAX_FILES)]}
    v = l8_level(day_max, window_sum, cap)
    margin = cap - window_sum
    margin_pct = (margin / cap * 100.0) if cap else 100.0
    notes = [head]
    if v == "FAIL":
        if day_max > cap:
            notes.append("L8 ✗ 判据窗口内最大单日（%s，%d 个）超过上限 ⇒ 那天的 stats/grep/回看 读数**被截断**："
                         "提高上限（--max-files / %s）或改按 --day 分天读" % (
                             next((p["day"] for p in per_day if p["n_files"] == day_max), "-"),
                             day_max, LOGMOD.ENV_MAX_FILES))
        else:
            notes.append("L8 ✗ 判据窗口（工具默认 %d 天）累计 %d 个 run 文件超过上限 %d"
                         " ⇒ **工具默认读数（stats --days %d）已被截断**（只会少报）："
                         "提高上限（--max-files / %s）或缩短保留期（日志.py prune）" % (
                             win, window_sum, cap, win, LOGMOD.ENV_MAX_FILES))
    else:
        notes.append("L8 余量 %d 个文件（%.1f%%）⇒ 判据窗口（工具默认 %d 天）不会被截断"
                     % (margin, margin_pct, win))
        mv = l8_margin_level(window_sum, cap)
        if mv == "WARN" and win == int(getattr(LOGMOD, "DEFAULT_DAYS", 7)):
            v = "WARN"
            notes.append("L8 ! **默认窗口余量 %.1f%% < %.0f%%（提前告警，非失败）** —— 该窗口再增长 %.1f%% 就溢出，"
                         "那时默认读数开始少报：趁早提高上限（--max-files / %s）或缩短保留期；"
                         "阈值入口 `%s`（设 0 关掉这条提示）" % (
                             margin_pct, L8_MARGIN_WARN_PCT,
                             ((cap - window_sum) / window_sum * 100.0) if window_sum else 0.0,
                             LOGMOD.ENV_MAX_FILES, ENV_MARGIN_PCT))
    if per_day:
        notes.append("L8 逐日：" + "、".join("%s %d 个" % (p["day"], p["n_files"]) for p in per_day))
    return {"verdict": v, "notes": notes, "per_day": per_day, "max_files": cap,
            "day_max": day_max, "window_sum": window_sum, "judge_days": win,
            "margin": margin, "margin_pct": margin_pct,
            "command_days": int(days), "cap_error": ""}


# ---------------------------------------------------------------- L9/L10（2026-10-17 分段不可变日志）
def l9_level(day_max_files: int, limit: int, orphan_n: int) -> str:
    """L9 档位（纯函数，**旧口径，2026-10-17**）：单日文件数超限 ⇒ FAIL；有孤儿 `.tmp` ⇒ WARN。

    ⚠️ 2026-10-19 起**主判据换成比例**（见 `l9_level_ratio`）；本函数保留作"小日子"的绝对地板与
    自检里的历史回归点（老板 2026-10-17 的口径没被废：单日 3.9k~15.6k 个小文件仍然要红）。
    """
    if limit and day_max_files > limit:
        return "FAIL"
    if orphan_n > 0:
        return "WARN"
    return "PASS"


#: L9 比例口径（2026-10-19 老板拍板改；缺陷单 DEF-20261018-01）：
#: 「单日段数 ≤20」与「跑一次全量门禁 = 47~61 个子进程各写一段」**结构性冲突** ⇒ 跑两次门禁必红。
#: 新口径判的是**写侧有没有退化**（一 run 一文件），而不是"今天并发多不多"：
#:   · 已封口段 / run 数 ≤ 0.2（= 每 5 次运行最多 1 个段）；且
#:   · 当日新增文件总数 ≤ run 数 × 1.2（部分退化 = 一半段一半单文件，靠这条抓）；
#:   · 段数 ≤ 20 的小日子不判比例（分母太小，噪声大 —— 绝对地板仍由 `l9_level` 管）。
L9_SEG_PER_RUN = 0.2
L9_NONSEG_PER_RUN = 0.1


def l9_level_ratio(sealed: int, nonseg: int, runs: int, floor: int = L9_MAX_FILES_PER_DAY) -> str:
    """L9 档位（纯函数，**2026-10-19 比例口径**）：判"写侧是否退化"，不判"今天忙不忙"。

    · 段/文件都不过 `floor`（缺省 20）⇒ 不看比例（小日子的分母太小，噪声大）；
    · 已封口段 > max(floor, runs×0.2) ⇒ FAIL（**封口太碎**：段比 run 还密）；
    · **非段文件**（旧布局 `<run_id>.jsonl`，即"一 run 一文件"的形态）> max(5, runs×0.1) ⇒ FAIL；
    · 否则 PASS。

    为什么"非段文件"才是退化信号：新写侧一个 run 只往段里追加，**不产生**独立 run 文件；
    一旦退回旧布局，文件数就会追平 run 数（比值 1.0），而 `non_seg/runs` 从 0 直接跳到 ~1。
    负例化身：把 `非段文件` 数改成 `runs` ⇒ 第一条判红（自检里有这条用例）。
    """
    if runs <= 0:                       # 没有 run（空目录）：只有文件即为异常
        return "PASS" if (sealed + nonseg) <= floor else "FAIL"
    allowed_seg = max(floor, int(runs * L9_SEG_PER_RUN) + 1)
    allowed_nonseg = max(5, int(runs * L9_NONSEG_PER_RUN) + 1)
    if sealed > allowed_seg or nonseg > allowed_nonseg:
        return "FAIL"
    return "PASS"


def l10_level(sealed_n: int, missing_n: int, changed: list) -> str:
    """L10 档位（纯函数）：已封口段被**改写** ⇒ FAIL；有封口段**没有指纹** ⇒ **FAIL**（2026-10-17 收严）。

    不可变性是硬链接的**唯一**前提（`备份体系.md` §4）：段一封口就一个字节都不许改，
    否则旧快照的硬链接会跟着变（= 备份被污染，而且没人发现）。

    🔴 **为什么「缺指纹」也从 WARN 收严成 FAIL**（独立验收复验单 ① 的抹红通道）：
    判据的作用是**防篡改的机械证明**，而指纹是这条证明的**唯一凭据** —— 它一旦可以被「删掉/移走」
    就退回「无凭据」状态；旧口径下 `mv _seal/<day>.json` 一个动作就能把「已改写的段」洗成 rc=0 的 WARN。
    ⇒ **凭据缺失即判红**（`seal --backfill` 只补**缺失**条目，见 `cmd_seal`：已存在且 sha 不同 ⇒ 拒绝）。
    """
    if changed:
        return "FAIL"
    if sealed_n and missing_n:
        return "FAIL"
    return "PASS"


def _seal_manifest(day: str, root: Path) -> dict:
    try:
        p = Path(root) / SEG_MANIFEST_DIR / (day + ".json")
        return json.loads(p.read_text(encoding="utf-8")).get("sealed") or {}
    except Exception:                                            # noqa: BLE001
        return {}


def l9_scope_day(d: Path) -> dict:
    """一天的**迁移后新增文件数**：以该日**第一个段文件**的 mtime 为界，之前的算「迁移前遗留」。

    为什么要这样切：历史日目录是审计账本（**不许改**），迁移当天上午还写过几千个旧文件，
    拿「当天总文件数 ≤20」去判它们就是假红（假红会训练人忽略告警）。而「迁移后新增」
    是可机械计算、且**不放过退化**的口径：写侧一旦退回一 run 一文件，迁移后新增就会爆。
    """
    out = {"day": d.name, "total": 0, "legacy": 0, "fresh": 0, "segs": 0, "t0": None,
           "sealed": 0, "tmp": 0, "nonseg": 0}
    try:
        files = [x for x in d.iterdir() if x.is_file() and x.name != "README.md"]
    except Exception:                                            # noqa: BLE001
        return out
    out["total"] = len(files)
    segs = [x for x in files if SEGMOD.SEG_NAME_RE.match(x.name)]
    out["segs"] = len(segs)
    if segs:
        try:
            out["t0"] = min(x.stat().st_mtime for x in segs)
        except Exception:                                        # noqa: BLE001
            out["t0"] = None
    if out["t0"] is None:
        out["legacy"] = len(files)                               # 没有段 ⇒ 整天的文件都算迁移前
        return out
    for x in files:
        try:
            if x.stat().st_mtime < out["t0"]:
                out["legacy"] += 1
        except Exception:                                        # noqa: BLE001
            pass
    out["fresh"] = out["total"] - out["legacy"]
    # 比例口径（2026-10-19）要分开三类：**已封口段**（稳定、进判据）/ **在写 .tmp**（≈ 并发写方数、不进判据）/
    #   **非段文件**（旧布局 `<run_id>.jsonl` ⇒ "一 run 一文件"退化的直接证据）。
    for x in files:
        try:
            if x.stat().st_mtime < out["t0"]:
                continue
        except Exception:                                        # noqa: BLE001
            continue
        if x.name.endswith(SEGMOD.SEG_TMP_SUFFIX):
            out["tmp"] += 1
        elif SEGMOD.SEG_NAME_RE.match(x.name):
            out["sealed"] += 1
        else:
            out["nonseg"] += 1
    return out


def l9_segments(root: Path, days: int = 3, st: dict = None) -> list:
    """L9 分段与文件数：**判「写侧有没有退化成一 run 一文件」**（2026-10-19 改比例口径）。

    档位（纯函数见 `l9_level_ratio`；旧绝对地板 `l9_level` 仍管小日子）：
      · `ADATA_LOG_SEGMENT=0`（逃生门被显式打开）⇒ **FAIL**；
      · 窗口内**没有任何段文件**、而最新日有日志 ⇒ **FAIL**（新写侧没生效 —— 变异自证要红的那条）；
      · 每天：`已封口段 > max(20, run数×0.2)` 或 `当日新增文件 > max(20, run数×1.2)` ⇒ **FAIL**；
      · 孤儿 `.tmp`（>6h 没人写也没封口）⇒ WARN（可 `日志.py seal` 收尾，但要可见）。

    🔴 为什么要改（缺陷单 DEF-20261018-01，老板 2026-10-19 拍板 A）：
      「单日 ≤20」是拍在**段**上的绝对阈值，而跑一次全量门禁就有 47~61 个子进程各写一段
      （2026-10-19 实测 63），⇒ 跑两次门禁那天**必红**；红的理由与"写侧退化"无关，纯噪声。
      新口径把**在写段**排除（它 ≈ 并发写方数，由 sweep 收），只判**已封口段**，并除以**当日 run 数**：
      真正要抓的"一 run 一文件"会让 `文件数/run数 → 1.0`（新口径下 1.2 倍即红），
      而"今天跑了很多子进程"只抬高分母 ⇒ 不误红。
    """
    try:
        limit = int(os.environ.get(ENV_L9_MAX_FILES) or L9_MAX_FILES_PER_DAY)
    except Exception:                                            # noqa: BLE001
        limit = L9_MAX_FILES_PER_DAY
    st = st or scan(root, days)
    dd = sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                key=lambda p: p.name, reverse=True)[: max(1, days)] if root.is_dir() else []
    per_day = {p.name: l9_scope_day(p) for p in dd}
    in_scope = [k for k, v in per_day.items() if v["segs"]]
    # 当日 run 数：`scan` 已按 run_id 聚合过（`run_days`：run_id → 所在日集合）⇒ 直接数分母。
    runs_of: dict = {}
    for _rid, _ds in (st.get("run_days") or {}).items():
        for _d in _ds:
            runs_of[_d] = runs_of.get(_d, 0) + 1
    # 人读行**分开报三个数**：已封口 / 在写 / run 数 —— 一眼分清「并发多」还是「文件数失控」
    _tmp_n = st.get("tmp_files", 0)
    _worst = max(in_scope, key=lambda k: per_day[k]["sealed"], default="")
    _ratio_txt = ("｜最多一天：%s 已封口 %d 段 / %d run = %.2f 段/run"
                  % (_worst, per_day[_worst]["sealed"], runs_of.get(_worst, 0),
                     per_day[_worst]["sealed"] / max(1, runs_of.get(_worst, 0)))) if _worst else ""
    ln = [("L9 分段与文件数：窗口 %d 天｜**已封口段 / run ≤ %.1f 即合格**"
           "（旧绝对地板 %d 段只对小日子生效）"
           "｜已封口段合计 %d 个 / 在写段 %d 个（在写 ≈ 并发写方数，由 sweep 收）"
           "｜未迁移遗留 %d 个文件（历史目录不改，不参与判分）%s")
          % (days, L9_SEG_PER_RUN, limit,
             sum(v["sealed"] for v in per_day.values()), _tmp_n,
             sum(v["legacy"] for v in per_day.values()), _ratio_txt)]
    enabled = LOGMOD.segment_enabled()
    v = "PASS"
    if not enabled:
        v = "FAIL"
        ln.append("L9 ✗ 写侧被显式关掉（%s=0）⇒ 又回到一 run 一文件（逃生门开着必须可见）" % LOGMOD.ENV_SEGMENT)
    elif not in_scope and per_day and max(v2["total"] for v2 in per_day.values()) > 0:
        v = "FAIL"
        ln.append("L9 ✗ 窗口内**没有任何段文件**、却有日志 ⇒ 新写侧没生效（写侧改动被回退 / 二进制未重建）")
    else:
        bad = []
        for k in in_scope:
            lv = l9_level_ratio(per_day[k]["sealed"], per_day[k]["nonseg"], runs_of.get(k, 0), limit)
            if lv == "FAIL":
                bad.append((k, per_day[k]["sealed"], per_day[k]["nonseg"], runs_of.get(k, 0)))
        if bad:
            v = "FAIL"
            ln.append("L9 ✗ 写侧在退化（已封口段/run > %.1f 或 非段文件/run > %.1f）：%s"
                      % (L9_SEG_PER_RUN, L9_NONSEG_PER_RUN,
                         "，".join("%s=封口%d/非段%d/run%d" % b for b in bad[:5])))
        else:
            ln.append("L9 ✓ 比例在界内（%s）"
                      % "，".join("%s=封口%d/非段%d/run%d"
                                  % (k, per_day[k]["sealed"], per_day[k]["nonseg"], runs_of.get(k, 0))
                                  for k in sorted(in_scope)[:7] or sorted(per_day)[:7]))
    # 孤儿 `.tmp`：**扫全树**（2026-11-28 修 WAIT-20261126-01）。
    # 旧实现只扫 `_merge\` 中转站 ⇒ 实测全树 110 个、门禁只看见 2 个：写进程崩在 fsync 前时，
    # 段留在**日目录**里、永远不进中转站 ⇒ 判据面窄于真实 ⇒ 判绿也是假绿。
    # 判法：`logs\**\*.tmp` 里 mtime 老于 `ORPHAN_AGE`（6h，与 `日志.py` 同源常量）⇒ 点名。
    # >6h 才算孤儿（在写段由单写者进程持有，正常不会跨 6 小时还没封口）。
    orphans: list = []
    try:
        now9 = time.time()
        if root.is_dir():
            for sp in root.rglob("*" + SEGMOD.SEG_TMP_SUFFIX):
                try:
                    if not sp.is_file():
                        continue
                    age = now9 - sp.stat().st_mtime
                except Exception:                                # noqa: BLE001
                    continue
                if age <= LOGMOD.ORPHAN_AGE:
                    continue
                _rel = str(sp.relative_to(root)).replace("\\", "/")
                _where = ("停在合并中转站" if LOGMOD.MERGE_DIRNAME in _rel.split("/")[1:-1]
                          else "留在日目录未封口")
                orphans.append("%s（%.1f 小时 %s）" % (_rel, age / 3600.0, _where))
    except Exception:                                            # noqa: BLE001
        pass
    st["orphan_tmp"] = orphans
    if orphans:
        v = "WARN" if v == "PASS" else v
        ln.append("L9 ! 孤儿 .tmp %d 个（扫全树 `logs\\**\\%s`，>%.0fh；跑 `日志.py seal --days 30` "
                  "收尾；**不许静默丢**）：%s"
                  % (len(orphans), SEGMOD.SEG_TMP_SUFFIX, LOGMOD.ORPHAN_AGE / 3600.0,
                     "、".join(orphans[:4])))
    return [{"id": "L9", "verdict": v, "notes": ln}]


def l10_immutability(root: Path, days: int = 3, st: dict = None) -> list:
    """L10 封口不可变性：已封口 `.jsonl` 与封口时指纹（sha256/size）必须一致。

    判法（为什么这样判）：指纹台账 `logs\\_seal\\<day>.json` 由封口动作**当次**写入；
    之后每次判：size/mtime 与台账一致 ⇒ 直接过（**零成本**，绝大多数文件走这条）；
    不一致 ⇒ **重算 sha256**：内容一样 ⇒ 只是被 touch（WARN 级提示，不算改写）；内容不同 ⇒ **FAIL**。
    """
    st = st or scan(root, days)
    sealed, missing, changed, touched = 0, 0, [], []
    missing_names = []
    for d in sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                    key=lambda p: p.name, reverse=True)[: max(1, days)] if root.is_dir() else []:
        man = _seal_manifest(d.name, root)
        for f in sorted(d.iterdir()):
            if not f.is_file() or not SEGMOD.SEG_NAME_RE.match(f.name):
                continue
            if f.name.endswith(SEGMOD.SEG_TMP_SUFFIX):
                continue                                             # 在写段不进不可变性判据
            sealed += 1
            ent = man.get(f.name)
            if not ent or "sha256" not in ent:
                missing += 1
                missing_names.append("%s/%s" % (d.name, f.name))
                continue
            try:
                sx = f.stat()
            except Exception:                                    # noqa: BLE001
                continue
            if ent.get("size") == sx.st_size and abs(float(ent.get("mtime") or 0) - sx.st_mtime) < 1.5:
                continue                                         # 快路径：没动过
            try:
                if LOGMOD._sha256_file(f) == ent.get("sha256"):
                    touched.append(f.name)
                else:
                    changed.append("%s（%s 封口后内容变了）" % (d.name, f.name))
            except Exception:                                    # noqa: BLE001
                changed.append("%s（%s 读不出，无法证明未改）" % (d.name, f.name))
    lv = l10_level(sealed, missing, changed)
    ln = ["L10 封口不可变性：窗口内已封口段 %d 个，有指纹 %d 个" % (sealed, sealed - missing)]
    if missing:
        ln.append("L10 ✗ **有 %d 个已封口段没有指纹**（凭据缺失 ⇒ 无法证明未被改写；`日志.py seal --backfill` 只补缺失条目）"
                  % missing)
        ln.append("L10 ✗ 点名（最多 5 个）：%s" % "、".join(missing_names[:5]))
    if changed:
        ln.append("L10 ✗ 已封口段被改写（硬链接会污染旧快照）——**只增不改**，补记要写新段：%s"
                  % "、".join(changed[:5]))
    elif missing:
        ln.append("L10 ✗ 凭据缺失已判红（不是提示）：跑 `日志.py seal --backfill` 只补**缺失**条目；"
                  "若某条目已存在且 sha 不同 ⇒ 那是**段被改写过**，backfill **拒绝覆盖**（要 --force）")
    else:
        ln.append("L10 ✓ 已封口段与封口指纹逐一致（sha256/size）")
    if touched:
        ln.append("L10 提示：%d 个段 mtime 变了但内容一致（被 touch，非改写）：%s"
                  % (len(touched), "、".join(touched[:4])))
    return [{"id": "L10", "verdict": lv, "notes": ln}]


def run_checks(root: Path, days: int = 3, keep_days: int = 30, adopted=None, tmp=None,
               with_runtime: bool = True, unf_tol_min: int = L7_TOL_MIN) -> list:
    adopted = ADOPTED if adopted is None else adopted
    res = []
    st = scan(root, days)
    if not st["exists"]:
        res.append({"id": "L1", "verdict": "FAIL", "notes": ["L1 日志根不存在：%s" % root]})
    else:
        v = "FAIL" if st["l1"] else "PASS"
        _l1n = list(st["l1"][:6])
        # 🔴 读数口径（2026-10-23 生产模式现场验收后改**表达**，判据强度不变）：
        #   ① 首行固定给「合计 / 存量 / 新增」三件事（与 L2 同口径，切点见 ACCIDENT_CUT）；
        #   ② 明确写「不是坏行数」—— 合计是**判据条目数**（一条记录可贡献多条），别让人误读成 710 行坏数据；
        #   ③ 术语统一成「新增（在写段 + 旧布局）」，不再单用内部黑话「在写/旧布局」。
        _l1_old = st.get("l1_old", 0)
        _l1_new = st.get("l1_new", 0)
        _l1_line = ("L1 合计 %d 条不合规（**不是坏行数**：一条记录可贡献多条）"
                    "｜存量 %d 条 / %d 段（已封口段）｜新增 %d 条 / %d 段（在写段 + 旧布局）"
                    % (st.get("l1_total", 0), _l1_old, len(st.get("l1_old_files") or set()),
                       _l1_new, len(st.get("l1_new_files") or set())))
        _n_cross = len([rid for rid, ds in (st.get("run_days") or {}).items() if len(ds) > 1])
        if _n_cross:
            _l1_line += "｜另有 %d 条「同一 run 跨日目录」（不计入存量/新增分账）" % _n_cross
        _l1n.insert(0, _l1_line)
        if st.get("l1_total", 0) > len(_l1n) - 1:
            _l1n.insert(1, "L1 下面只列前 6 条明细（合计 %d 条；分账切点 = mtime ≥ %s，按段文件归属）"
                        % (st["l1_total"], ACCIDENT_CUT))
        res.append({"id": "L1", "verdict": v,
                    "notes": _l1n if st["l1"] else
                    ["L1 %d 个 run 文件 / %d 条记录 / %d 个 run：目录·文件名·必填字段·类型·ts·level 全合规"
                     % (st["files"], st["records"], st.get("n_runs", 0))]})
    # 同一 run 不许跨日目录（分段后新增的更严判据；旧布局天然满足）
    cross = [rid for rid, ds in (st.get("run_days") or {}).items() if len(ds) > 1]
    if cross:
        st["l1"].append("L1 同一 run_id 出现在多个日目录：%s" % ", ".join(sorted(cross)[:5]))
    v = "FAIL" if st["l2"] else "PASS"
    _l2n = list(st["l2"][:6])
    # 窄豁免必须**在读数里显形**（2026-11-13）：PASS/FAIL 都要打印命中条数与截点，别让豁免成为隐形放宽。
    _ld_notes = []
    if st.get("legacy_dup_exempt"):
        _ld_notes.append(
            "L2 窄豁免 %d 处 / %d 对 start-finish（截点 %s：只认 6 位秒级 run_id 的「2×start + 2×finish 同秒同 pid」"
            "存量——修复前 run_id 无微秒撞号，见 fb200c0 / 3150d93；**新日志不豁免**）：%s"
            % (st["legacy_dup_exempt"], 2 * st["legacy_dup_exempt"], LEGACY_DUP_CUTOFF,
               "；".join(st.get("legacy_dup_sites") or [])[:300]))
    if st.get("legacy_dup_over_quota"):
        _ld_notes.append("L2 豁免额度已用尽（上限 %d 处）⇒ 另有 %d 处同形 seq 已按原判据判红（自动失效）"
                         % (LEGACY_DUP_MAX_SITES, st["legacy_dup_over_quota"]))
    # 🔴 读数必须给**总数 + 分账**（2026-10-23）：只列前 6 条会把"32 段 725 条坏行"报成"6 段"，
    #    让人以为是小噪声。存量（已封口段）/ 新增（在写段+旧布局）分开报。
    #    ⚠️ 再收一次口径（生产模式现场验收 2026-10-23）：
    #      · 合计是**判据条目数**（坏行条目 + seq 排列条目），不是坏行数 —— 必须写明，否则会被读成"17108 条坏数据"；
    #      · 术语对用户统一成「新增（在写段 + 旧布局）」，不再只写内部黑话；
    #      · 判据强度一点没动：任一条目 ⇒ FAIL（存量也判红，老板 2026-10-23 选 A：不动存量、保留红）。
    _l2_old = st.get("bad_sealed_lines", 0) - st.get("bad_new_lines", 0)          # 事故期存量（已封口段）
    _l2_old_files = len(st.get("bad_sealed") or []) - len(st.get("bad_new_files") or set())
    _l2_new = st.get("bad_new_lines", 0) + st.get("bad_tmp_lines", 0)             # 新增 = 新段 + 在写段/旧布局
    _l2_new_files = len(st.get("bad_new_files") or set()) + st.get("bad_tmp_files", 0)
    _l2_bad_entries = st.get("l2_bad_entries", 0)
    _l2_seq = st.get("l2_seq_entries", 0)
    _l2_seq_old = st.get("l2_seq_old", 0)
    _l2_seq_new = st.get("l2_seq_new", 0)
    _sum = ("L2 合计 %d 条判据条目（**不是坏行数**：坏行条目 %d + seq 排列条目 %d）"
            "｜存量 %d 条坏行 / %d 段（已封口段）｜新增 %d 条坏行 / %d 段（在写段 + 旧布局）"
            % (st.get("l2_total", 0), _l2_bad_entries, _l2_seq, _l2_old, _l2_old_files,
               _l2_new, _l2_new_files))
    if _l2n:
        _l2n.insert(0, _sum)
        _l2n.insert(1, "（分账切点 = mtime ≥ %s，按段文件归属；seq 排列条目 %d 个＝存量 %d / 新增 %d。"
                       "判据强度未变：任一条目 ⇒ FAIL，存量也判红）"
                    % (ACCIDENT_CUT, _l2_seq, _l2_seq_old, _l2_seq_new))
        if st.get("l2_total", 0) > 6:
            _l2n.insert(2, "（下面只列前 6 条明细；合计见上一行 %d 条）" % st["l2_total"])
    res.append({"id": "L2", "verdict": v,
                "notes": (_l2n + _ld_notes) or ["L2 每个 run 的 seq 均为 1..N 排列；已封口段零坏行（只有 `.tmp`/旧布局活文件的末行可为截断）"]})
    # L3 覆盖：静态 FAIL / 动态 WARN
    static_bad = [r for r in adopted if not _bootstrap_ok(r)]
    # ⚠️ 必须是 set：写成 [] 时 dyn.add(...) 会抛 AttributeError，且被外层 except 静默吞掉
    # —— 症状就是"近 N 天没有任何收尾记录"的假 WARN（2026-10-12 实测踩过）
    dyn, seen = set(), set()
    for r in adopted:
        stem = Path(r).stem
        if stem in ("_common",):
            continue
        if stem in seen:
            continue
        seen.add(stem)
    if root.is_dir():
        for d in sorted([p for p in root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                        key=lambda p: p.name, reverse=True)[: max(1, days)]:
            # ⚠️ 必须含在写段（`*.jsonl.tmp`）：`*.jsonl` glob 匹配不到它 ⇒ 白天还没封口时
            # L3b 会假 WARN「近 N 天没有任何 run.finish」（2026-10-17 分段改造实测）
            for f in _probe_log_files(d):
                try:
                    with open(f, "r", encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            try:
                                r = json.loads(line)
                            except Exception:                        # noqa: BLE001
                                continue
                            if r.get("event") == "run.finish":
                                dyn.add(str(r.get("logger")))
                except Exception:                                    # noqa: BLE001
                    pass
    res.append({"id": "L3a", "verdict": "FAIL" if static_bad else "PASS",
                "notes": (["L3 登记表里有脚本未接入统一日志：%s" % ", ".join(static_bad)] if static_bad
                          else ["L3 登记表 %d 个脚本源码级均已接入（日更十步写方 + 门禁入口）" % len(adopted)])})
    res.append({"id": "L3b", "verdict": "WARN" if not dyn else "PASS",
                "notes": (["L3 近 %d 天没有任何 run.finish 记录（日志系统可能整体没在跑）" % days] if not dyn
                          else ["L3 近 %d 天收到 %d 个命令的收尾记录：%s"
                                % (days, len(dyn), ", ".join(sorted(dyn)[:8]))])})
    # L4 脱敏
    hits = scan_secrets(root, days)
    res.append({"id": "L4", "verdict": "FAIL" if hits else "PASS",
                "notes": hits[:6] or ["L4 近 %d 天日志无令牌/密钥明文（已注册字面量 %d 个参与扫描）"
                                      % (days, len(LOGMOD._LITERALS))]})
    # L5 保留
    notes, v = [], "PASS"
    if st["oldest"]:
        from datetime import date, datetime
        try:
            age = (date.today() - datetime.strptime(st["oldest"], "%Y-%m-%d").date()).days
            if age > keep_days + 1:
                v = "FAIL"
                notes.append("L5 最老日志 %s 已 %d 天 > 保留 %d 天（prune 没跑）" % (st["oldest"], age, keep_days))
        except Exception:                                            # noqa: BLE001
            pass
    cap = LOGMOD._env_float("ADATA_LOG_TOTAL_GB", LOGMOD.DEFAULT_TOTAL_GB) * 1024 ** 3
    if st["bytes"] > cap:
        v = "FAIL"
        notes.append("L5 日志总量 %.2f GB 超上限 %.2f GB" % (st["bytes"] / 1024 ** 3, cap / 1024 ** 3))
    try:
        plan = LOGMOD.prune(keep_days=keep_days, total_gb=cap / 1024 ** 3, dry_run=True, root=root)
        notes.append("L5 prune 计划可算：待删 %d 个 / 保留 %d 个（%s -> %s）"
                     % (plan["deleted_n"], plan["kept"],
                        LOGMOD._fmt_bytes(plan["bytes_before"]), LOGMOD._fmt_bytes(plan["bytes_after"])))
    except Exception as e:                                           # noqa: BLE001
        v = "FAIL"
        notes.append("L5 prune 计划算不出来：%s" % e)
    res.append({"id": "L5", "verdict": v, "notes": notes})
    # L6 跨语言
    rs_val, where = rust_schema()
    py_keys, py_file = python_keys(tmp) if (tmp and with_runtime) else (list(REQUIRED), "")
    rs_keys, rs_file = rust_runtime_keys(tmp) if (tmp and with_runtime) else ([], "")
    if with_runtime and (not rs_keys or not py_keys):
        rv, rnotes = l6_compare(LOGMOD.SCHEMA, rs_val, list(py_keys), list(rs_keys))
        if rv == "FAIL":
            rnotes = ["L6 源级 SCHEMA 比对失败"] + rnotes
        else:
            rv = "WARN"
            rnotes = ["L6 源级 SCHEMA：Python=%s Rust=%s（%s）" % (LOGMOD.SCHEMA, rs_val, where),
                      "L6 运行时字段集合比对跳过：%s" % (rs_file or py_file)]
    else:
        rv, rnotes = l6_compare(LOGMOD.SCHEMA, rs_val, list(py_keys), list(rs_keys))
    res.append({"id": "L6", "verdict": rv, "notes": rnotes})
    # L7 未收尾（run.start 无 run.finish/run.abort）—— 档位见 l7_unfinished() 的注释
    l7 = l7_unfinished(root, days, unf_tol_min, hist_hours=L7_HIST_HOURS)
    worst = l7["worst_ratio"]
    n_unf = sum(d["unfinished"] for d in l7["days"])
    n_run = sum(d["runs"] for d in l7["days"])
    lv = l7_level(n_unf, n_run, worst)
    per = "；".join("%s %d/%d(%.1f%%)" % (d["day"], d["unfinished"], d["runs"], d["ratio"] * 100)
                    for d in l7["days"] if d["unfinished"]) or "无"
    ln = ["L7 近 %.0fh 内 %d/%d 个 run 未收尾（最高占比 %.1f%%）：%s"
          % (L7_HIST_HOURS, n_unf, n_run, worst * 100, per)]
    if l7["n_unf_stale"]:
        ln.append("L7 另有 %.0fh 之前的**历史**未收尾 %d/%d 个（不参与判档，随保留期滚出；"
                  "若近期已修真因，这个数会随天数自然下降）" % (L7_HIST_HOURS,
                                                              l7["n_unf_stale"], l7["n_run_stale"]))
    bad_exit = l7_exit_paths()
    if bad_exit:
        lv = "FAIL"
        ln.append("L7 还有 %d 处 `process::exit` 没收尾（exit 前必须先 adata_log::finish(rc)）：%s"
                  % (len(bad_exit), "; ".join(bad_exit[:5])))
    tops = [d for d in l7["days"] if d["top"]]
    if tops:
        ln.append("L7 未收尾最多的命令：" + "；".join(
            "%s: %s" % (d["day"], ", ".join("%s×%d" % kv for kv in d["top"])) for d in tops))
    if lv != "PASS":
        ln.append("L7 修法：① 进程被 kill/超时 ⇒ 看差集与 `run.abort`；② 代码路径走 "
                  "`std::process::exit`/`os._exit` 绕过收尾 ⇒ 改成 return rc 并让外层 finish(rc)"
                  "（Rust 侧见 `main.rs` 的说明）；③ 跑得比 `tol_min`(%d 分钟) 还短的在跑进程不会被计"
                  % unf_tol_min)
    res.append({"id": "L7", "verdict": lv, "notes": ln})
    # L8 仪器量程（2026-10-17 新增）：读数会不会被 `日志.py` 的上限截断
    l8 = l8_range(root, days)
    res.append({"id": "L8", "verdict": l8["verdict"], "notes": l8["notes"]})
    res.extend(l9_segments(root, days, st))                       # L9 分段与文件数（2026-10-17）
    res.extend(l10_immutability(root, days, st))                  # L10 封口不可变性（2026-10-17）
    res.extend(ops_freshness(root))                                  # O1 台账新鲜度 / O2 被动触发
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="日志域质检（门禁第 30 域）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--root", default=str(LOGMOD.DEFAULT_DIR))
    ap.add_argument("--keep-days", type=int, default=LOGMOD.DEFAULT_KEEP_DAYS)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    root = Path(a.root)
    tmp = Path(tempfile.mkdtemp(prefix="adata_logqc_"))
    try:
        res = run_checks(root, days=max(1, a.days), keep_days=max(1, a.keep_days), tmp=tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    fails = [r for r in res if r["verdict"] == "FAIL"]
    warns = [r for r in res if r["verdict"] == "WARN"]
    out("日志域质检：根 %s   窗口 %d 天" % (root, a.days))
    for r in res:
        mark = {"PASS": "✓", "WARN": "!", "FAIL": "✗"}[r["verdict"]]
        out("  %s %-4s %s" % (mark, r["id"], r["notes"][0] if r["notes"] else ""))
        for n in r["notes"][1:]:
            out("           %s" % n)
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out("判读：%s（FAIL %d / WARN %d）" % (verdict, len(fails), len(warns)))
    if a.json:
        emit_verdict("日志域质检", verdict, notes=[n for r in res for n in r["notes"]],
                     extra={"checks": res, "root": str(root), "days": a.days,
                            "keep_days": a.keep_days})
    return 1 if fails else 0


# ---------------------------------------------------------------- 判据自证（正例必过 / 负例必红）
def _fixture(root: Path, *, good: bool = True, day: str = "", drop: str = "", dup_seq: bool = False,
             bad_line: bool = False, secret: bool = False, name: str = "", days_old: int = 0) -> Path:
    from datetime import date, timedelta
    d = root / (day or (date.today() - timedelta(days=days_old)).isoformat())
    d.mkdir(parents=True, exist_ok=True)
    run_id = name or "20261012-120000-4242-夹具"
    rec = {"schema": 1, "ts": "2026-10-12T12:00:00.000+08:00", "level": "INFO", "logger": "夹具",
           "event": "msg", "msg": "ok", "run_id": run_id, "pid": 4242, "seq": 1}
    if secret:
        rec["data"] = {"token": "PLAIN-SECRET-abcdef"}
    if drop:
        rec.pop(drop, None)
    lines = [json.dumps(rec, ensure_ascii=False)]
    r2 = dict(rec, seq=1 if dup_seq else 2, event="run.finish", rc=0)
    if dup_seq:
        r2["seq"] = 1
    lines.append(json.dumps(r2, ensure_ascii=False))
    if bad_line:
        lines.insert(1, "{ 这不是 JSON")
    if not good and not any([drop, dup_seq, bad_line, secret, name, days_old]):
        pass
    (d / (run_id + ".jsonl")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def self_test() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="adata_logqc_st_"))
    n_pass = n_fail = 0
    # 🔴 自检必须**对环境免疫**（DEF-20261017-02 实测）：cap 环境变量越界时，自检里那些走 CLI 的
    #    端到端断言会撞 `bad_args`（`_max_files_opt` 抛 SystemExit）⇒ 自检**崩掉**而不是报红。
    #    而"越界 ⇒ 判红"的正确落点是 **L8 判据**（下面显式设/还原），不是让自检跟着环境抖。
    _amb_cap = os.environ.get(LOGMOD.ENV_MAX_FILES)
    os.environ.pop(LOGMOD.ENV_MAX_FILES, None)

    def check(name: str, cond: bool, note: str = "") -> None:
        nonlocal n_pass, n_fail
        if cond:
            n_pass += 1
        else:
            n_fail += 1
        out(("PASS  " if cond else "FAIL  ") + name + (("    " + note) if note and not cond else ""))

    def verdict(res, cid):
        return [r["verdict"] for r in res if r["id"] == cid][0]

    try:
        # 正例：全判据（除 L3 动态/L6 运行时）都必须 PASS
        g = tmp / "good"
        _fixture(g)
        res = run_checks(g, days=3, keep_days=30, adopted=[], tmp=None, with_runtime=False)
        for cid in ("L1", "L2", "L4", "L5", "L7"):
            check("正例 %s 应 PASS" % cid, verdict(res, cid) == "PASS", str(res))

        # L1 负例：缺必填字段
        b = tmp / "bad_field"
        _fixture(b, drop="msg")
        check("负例 L1 缺必填字段必须红", verdict(run_checks(b, adopted=[], with_runtime=False), "L1") == "FAIL")

        # L1 负例：文件名不合契约
        b2 = tmp / "bad_name"
        _fixture(b2, name="随便起的名字")
        check("负例 L1 文件名不合契约必须红", verdict(run_checks(b2, adopted=[], with_runtime=False), "L1") == "FAIL")

        # L2 负例：seq 重复
        b3 = tmp / "bad_seq"
        _fixture(b3, dup_seq=True)
        check("负例 L2 seq 重复必须红", verdict(run_checks(b3, adopted=[], with_runtime=False), "L2") == "FAIL")

        # L2 负例：中间坏行
        b4 = tmp / "bad_line"
        _fixture(b4, bad_line=True)
        check("负例 L2 中间坏行必须红", verdict(run_checks(b4, adopted=[], with_runtime=False), "L2") == "FAIL")

        # 🔴 读数锁（2026-10-23 生产模式现场验收后加）：L1/L2 的**首行**必须同时给出
        #  「合计（判据条目数，不是坏行数）· 存量 · 新增」三件事 —— 否则又会退回
        #  "✗ + 17108" 让人误读成"17108 条坏数据"，或退回只列前 6 条把 32 段报成 6 段。
        _r_read = run_checks(b4, adopted=[], with_runtime=False)
        _r_read_l1 = run_checks(b, adopted=[], with_runtime=False)     # `b` = 缺必填字段 ⇒ L1 红
        _l1read = " ".join(n for r in _r_read_l1 if r["id"] == "L1" for n in r["notes"])
        _l2read = " ".join(n for r in _r_read if r["id"] == "L2" for n in r["notes"])
        check("L1 读数：首行必须有「合计 / 存量 / 新增」且写明不是坏行数",
              ("L1 合计" in _l1read and "不是坏行数" in _l1read
               and "存量" in _l1read and "新增" in _l1read), _l1read[:130])
        check("L2 读数：首行必须有「合计 / 存量 / 新增」+ 坏行与 seq 条目的拆分（不是坏行数）",
              ("L2 合计" in _l2read and "不是坏行数" in _l2read and "坏行条目" in _l2read
               and "seq 排列条目" in _l2read and "存量" in _l2read and "新增" in _l2read
               and "在写段 + 旧布局" in _l2read), _l2read[:170])
        check("L2 读数：术语对用户统一成「新增（在写段 + 旧布局）」，不再只写内部黑话「在写/旧布局」",
              "在写/旧布局" not in _l2read, _l2read[:170])

        # L3 负例：登记表里有未接入的脚本
        check("负例 L3 未接入脚本必须红",
              verdict(run_checks(g, adopted=["落地/不存在的脚本.py"], with_runtime=False), "L3a") == "FAIL")
        check("正例 L3 已接入脚本应 PASS",
              verdict(run_checks(g, adopted=["质检/日志质检.py"], with_runtime=False), "L3a") == "PASS")

        # L4 负例：token 明文
        b5 = tmp / "bad_secret"
        _fixture(b5, secret=True)
        check("负例 L4 token 明文必须红", verdict(run_checks(b5, adopted=[], with_runtime=False), "L4") == "FAIL")

        # L5 负例：超期未剪
        b6 = tmp / "old"
        _fixture(b6, days_old=45)
        check("负例 L5 超期日志必须红", verdict(run_checks(b6, keep_days=30, adopted=[], with_runtime=False), "L5") == "FAIL")

        # L6 纯函数正/负例
        pk = list(REQUIRED) + ["data"]
        check("正例 L6 字段同构应 PASS",
              l6_compare(1, 1, pk, pk)[0] == "PASS", str(l6_compare(1, 1, pk, pk)))
        check("负例 L6 SCHEMA 不一致必须红", l6_compare(1, 2, pk, pk)[0] == "FAIL")
        check("负例 L6 越界字段必须红", l6_compare(1, 1, pk + ["nope"], pk)[0] == "FAIL")

        # L7 未收尾（2026-10-14 新增）：**必须能红**
        # ① 档位纯函数：过半未收尾 ⇒ FAIL；刚过 20% ⇒ WARN；干净 ⇒ PASS
        check("负例 L7 档位（60% 未收尾）必须 FAIL", l7_level(60, 100, 0.60) == "FAIL",
              l7_level(60, 100, 0.60))
        check("负例 L7 档位（25%）必须 WARN", l7_level(25, 100, 0.25) == "WARN", l7_level(25, 100, 0.25))
        check("负例 L7 档位（单日 200 个）必须 FAIL", l7_level(200, 5000, 0.04) == "FAIL")
        check("正例 L7 档位（10% 少量被 kill）应 PASS", l7_level(10, 100, 0.10) == "PASS")
        check("正例 L7 档位（全部收尾）应 PASS", l7_level(0, 100, 0.0) == "PASS")
        check("正例 L7 档位（没跑过任何东西）应 PASS（交给 L3b 报）", l7_level(0, 0, 0.0) == "PASS")
        # ② 扫描器：造 3 个只有 run.start 的文件 + 1 个正常文件 ⇒ 75% 未收尾
        #    （用 now 后移一天绕开 30 分钟宽限，否则在跑的进程会被误计 —— 这本身也是判据）
        b7 = tmp / "unfinished"
        day = (datetime.now() - timedelta(days=1)).date().isoformat()
        d7 = b7 / day
        d7.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (d7 / ("20261013-12000%d-42%d-夹具.md_tools.jsonl" % (i, i))).write_text(
                json.dumps({"schema": 1, "ts": "2026-10-13T12:00:0%d.000+08:00" % i,
                            "level": "INFO", "logger": "md_tools", "event": "run.start",
                            "msg": "开始：md_tools", "run_id": "20261013-12000%d-42%d-md_tools" % (i, i),
                            "pid": 4200 + i, "seq": 1}, ensure_ascii=False) + "\n",
                encoding="utf-8")
        _fixture(b7, day=day, name="20261013-130000-9999-正常脚本")
        l7 = l7_unfinished(b7, days=3, now=time.time() + 86400)
        # ⚠️ 不断言"恰好 0.75"：`_fixture()` 写的是**今天**目录（本夹具造不出"旧 mtime"），
        #    在"今天也在扫描窗口内"时会一起被数进来（4/4）。断言要钉的是**牙口**：
        #    3 个只有 run.start 的文件必须全被认出、且点名到 md_tools。
        check("负例 L7 未收尾扫描（3 个只有 run.start 的文件）必须命中 3 个",
              all(d["unfinished"] >= 3 for d in l7["days"]) and l7["worst_ratio"] >= 0.75, str(l7))
        check("负例 L7 必须点名到具体命令（md_tools）",
              any(dict(d["top"]).get("md_tools") == 3 for d in l7["days"]), str(l7))
        # ③ 静态：`process::exit` 前没 finish 必须被抓（这是 L7 那一大坨未收尾的根因守卫）
        ex_probe = tmp / "rustprobe"
        ex_probe.mkdir(parents=True, exist_ok=True)
        (ex_probe / "bad.rs").write_text(
            "fn f() -> i32 {\n    println!(\"x\");\n    std::process::exit(1);\n}\n", encoding="utf-8")
        (ex_probe / "good.rs").write_text(
            "fn f() -> i32 {\n    adata_log::finish(1);\n    std::process::exit(1);\n}\n", encoding="utf-8")
        hit = l7_exit_paths(ex_probe)
        check("负例 L7 静态：exit 前没收尾必须命中", any("bad.rs" in x for x in hit) and
              not any("good.rs" in x for x in hit), str(hit))
        check("正例 L7 静态：现网 md_tools 无漏接收尾", not l7_exit_paths(), "; ".join(l7_exit_paths()[:4]))

        # O1 操作台账新鲜度：源新 + 水位旧 ⇒ 必须红；水位跟上 ⇒ 必须 PASS（负例+正例都自证）
        import time as _t
        src = tmp / "dsh_src"
        (src / "sess1").mkdir(parents=True, exist_ok=True)
        (src / "sess1" / "session.v4.jsonl.zstd").write_bytes(b"x")
        o1root = tmp / "ops_stale"
        (o1root / "2026-10-12").mkdir(parents=True, exist_ok=True)
        (o1root / "2026-10-12" / "20261012-000000-1-x.jsonl").write_text(
            json.dumps({"schema": 1, "ts": "2026-10-12T00:00:00+08:00", "level": "INFO",
                        "logger": "回看", "event": "op.call", "msg": "x",
                        "run_id": "r", "pid": 1, "seq": 1}) + chr(10), encoding="utf-8")
        old = (tmp / "ops_old")
        (o1root / ".ops_state.json").write_text(
            json.dumps({"updated": (datetime.now().astimezone() - timedelta(days=3)).isoformat()}),
            encoding="utf-8")
        os.environ["ADATA_DSH_SESSIONS"] = str(src)
        check("负例 O1 台账滞后 3 天必须红", verdict(run_checks(o1root, adopted=[], with_runtime=False), "O1") == "FAIL")
        (o1root / ".ops_state.json").write_text(
            json.dumps({"updated": datetime.now().astimezone().isoformat()}), encoding="utf-8")
        check("正例 O1 水位跟得上应 PASS", verdict(run_checks(o1root, adopted=[], with_runtime=False), "O1") == "PASS")
        check("O2 计划任务判据不该崩（在挂 PASS / 没挂 WARN）",
              verdict(run_checks(o1root, adopted=[], with_runtime=False), "O2") in ("PASS", "WARN"))
        # 🔴 O2 假绿回归（2026-11-19）：载体"在"不等于"在跑"。
        _now = 1_760_000_000.0
        _ok_st = {"plugin_task": True, "plugin_enabled": True, "plugin_cron": "*/30 * * * *",
                  "registered": True, "windows_state": "Ready", "next_run": "2026-11-19 13:00:00",
                  "last_success_ts": _now - 600}
        check("O2 正例：载体在 + 启着 + 有下次 + 刚跑过 ⇒ PASS", judge_ops_hook(_ok_st, now=_now)[0] == "PASS")
        _dis = dict(_ok_st, plugin_enabled=False, windows_state="Disabled", next_run=None)
        check("🔴 O2 负例 1：插件任务 enabled=false 且无下次运行 ⇒ 不许 PASS（16 天没跑却判绿就是这条）",
              judge_ops_hook(_dis, now=_now)[0] == "WARN"
              and "enabled=false" in "".join(judge_ops_hook(_dis, now=_now)[1]))
        _winOnly = {"plugin_task": False, "registered": True, "windows_state": "Disabled",
                    "next_run": None, "last_success_ts": _now - 600}
        check("🔴 O2 负例 1b：只有 Windows 任务且 Disabled ⇒ WARN 点名 Disabled",
              judge_ops_hook(_winOnly, now=_now)[0] == "WARN"
              and "Disabled" in "".join(judge_ops_hook(_winOnly, now=_now)[1]))
        _stale = dict(_ok_st, last_success_ts=_now - 16 * 86400)
        check("🔴 O2 负例 2：最近一次成功在 16 天前 ⇒ WARN 并点名小时数",
              judge_ops_hook(_stale, now=_now)[0] == "WARN"
              and "384.0 小时前" in "".join(judge_ops_hook(_stale, now=_now)[1]))
        _none = {"plugin_task": False, "registered": False}
        check("O2 负例 3：载体完全不存在 ⇒ WARN 且给 install 指引",
              judge_ops_hook(_none, now=_now)[0] == "WARN"
              and "hook install" in "".join(judge_ops_hook(_none, now=_now)[1]))
        # 🔴 O2 假红回归（2026-11-19 13:00 实测）：runs.jsonl 的真实形状是
        #    {"task": "review-ingest", "startedAt": <epoch ms>, "exitCode": 0, …}，**没有 status**。
        #    旧实现按 taskId + status=='success' 判 ⇒ 明明跑成功也报「没有任何成功记录」。
        _rec_real = {"runId": "mwn2zw37-b5bf2f", "task": "review-ingest", "trigger": "schedule",
                     "startedAt": 1795064400692, "endedAt": 1795064403693, "exitCode": 0,
                     "signal": None, "timedOut": False, "spawnError": None, "durationMs": 3001}
        check("🔴 O2 回归 a：真形状（task + epoch 毫秒 + 无 status）必须认成成功",
              _run_record_ok(_rec_real) is True
              and abs((_run_record_ts(_rec_real) or 0) - 1795064403.693) < 1e-3)
        check("🔴 O2 回归 b：判据吃真记录 ⇒ 最近成功时间必须非空（taskId 版才是 bug 形状）",
              judge_ops_hook(dict(_ok_st, last_success_ts=_run_record_ts(_rec_real)),
                             now=1795064404.0)[0] == "PASS")
        check("🔴 O2 回归 c1：真记录的任务名必须取得到（旧实现只认 taskId ⇒ 恒空 ⇒ 永远匹配不上）",
              _run_record_name(_rec_real) == "review-ingest")
        check("🔴 O2 回归 c2：既无 task 也无 exitCode 的假记录 ⇒ 不算成功（防回退）",
              not _run_record_ok({"taskId": "review-ingest", "status": None, "startedAt": None}))
        check("🔴 O2 回归 d：exitCode≠0 或超时/spawn 错 ⇒ 不算成功（不许只看 status 缺省）",
              not _run_record_ok(dict(_rec_real, exitCode=1))
              and not _run_record_ok(dict(_rec_real, timedOut=True))
              and not _run_record_ok(dict(_rec_real, spawnError="EPERM")))
        os.environ.pop("ADATA_DSH_SESSIONS", None)

        # L8 仪器量程（2026-10-17 新增，缺陷单 DEF-20261017-01）：判据 + CLI 端到端**都要能红**
        # ① 档位纯函数（含"恰好等于上限 ⇒ 不许假红"的边界）
        check("负例 L8 单日超上限必须 FAIL", l8_level(5, 5, 3) == "FAIL", l8_level(5, 5, 3))
        # 2026-10-17 **收严**（DEF-20261017-02 N1）：判据窗口 = 工具默认窗口 ⇒ 窗口累计超上限
        # 就是"默认读数被截断"，从 WARN 改成 FAIL（原口径建在门禁那条 3 天命令上 = 看错窗口）
        check("负例 L8 窗口累计超上限必须 FAIL（2026-10-17 由 WARN 收严）", l8_level(2, 9, 3) == "FAIL", l8_level(2, 9, 3))
        check("正例 L8 余量够应 PASS", l8_level(9, 9, 20) == "PASS", l8_level(9, 9, 20))
        check("正例 L8 单日恰好等于上限**不判红**（读全了，判红=假红）", l8_level(3, 3, 3) == "PASS")
        # 余量提前告警（提示级）：默认窗口余量 <20% ⇒ WARN；≥20% ⇒ PASS；阈值可关
        check("负例 L8 余量告警：余量 <20% 必须 WARN", l8_margin_level(85, 100) == "WARN", l8_margin_level(85, 100))
        check("正例 L8 余量告警：余量 ≥20% 应 PASS", l8_margin_level(70, 100) == "PASS")
        check("正例 L8 余量告警可关（pct=0 ⇒ PASS）", l8_margin_level(99, 100, 0) == "PASS")
        # ② 扫描器：一天 5 个文件、上限 3 ⇒ FAIL；上限 100 ⇒ PASS
        b8 = tmp / "range"
        day8 = (datetime.now()).date().isoformat()
        d8 = b8 / day8
        d8.mkdir(parents=True, exist_ok=True)
        for i in range(5):
            rid = "20261017-12000%d-88%d-夹具%d" % (i, i, i)
            (d8 / (rid + ".jsonl")).write_text(
                json.dumps({"schema": 1, "ts": "2026-10-17T12:00:0%d.000+08:00" % i, "level": "INFO",
                            "logger": "夹具%d" % i, "event": "run.start", "msg": "开始",
                            "run_id": rid, "pid": 880 + i, "seq": 1}, ensure_ascii=False) + "\n",
                encoding="utf-8")
        check("负例 L8 扫描器（单日 5 个 / 上限 3）必须 FAIL",
              l8_range(b8, days=1, max_files=3)["verdict"] == "FAIL", str(l8_range(b8, days=1, max_files=3)))
        check("正例 L8 扫描器（上限 100）应 PASS", l8_range(b8, days=1, max_files=100)["verdict"] == "PASS")

        # ②b **窗口口径哨兵**（DEF-20261017-02 N1 的回归）：造"3 日不超、7 日超"的现场 ——
        #     判据必须按**工具默认窗口**算 ⇒ FAIL；把它改回按"本次命令窗口"（= 变异）⇒ PASS。
        #     ⚠️ 这条抓的就是"判据看错窗口"，不是别的：两档的差异只有窗口天数。
        w8 = tmp / "win"
        base = datetime.now().date()
        for back, n_files in ((0, 1), (1, 1), (2, 1), (3, 10), (4, 10), (5, 10), (6, 10)):
            dw = w8 / (base - timedelta(days=back)).isoformat()
            dw.mkdir(parents=True, exist_ok=True)
            for i in range(n_files):
                (dw / ("20261017-1200%02d-9%03d-窗口夹具%d.jsonl" % (i, back * 100 + i, i))).write_text(
                    "{}\n", encoding="utf-8")
        r8 = l8_range(w8, days=3, max_files=5)                 # 3 日 3 个 / 7 日 43 个，cap 5
        check("负例（窗口口径哨兵）L8: 『3 日不超、7 日超』必须 FAIL",
              r8["verdict"] == "FAIL" and r8["window_sum"] == 43 and r8["judge_days"] == LOGMOD.DEFAULT_DAYS,
              str({k: r8.get(k) for k in ("verdict", "window_sum", "judge_days", "max_files")}))
        check("负例（窗口口径哨兵）L8: 变异（判据窗口改回本次命令窗口 3 天）⇒ 变绿",
              l8_range(w8, days=3, max_files=5, judge_days=3)["verdict"] == "PASS",
              str(l8_range(w8, days=3, max_files=5, judge_days=3)["verdict"]))

        # ②c **仪器拒跑哨兵**（DEF-20261017-02 N2）：cap 越界（显式通道与环境变量通道）
        #     ⇒ 必须 FAIL 且明示"仪器当前拒跑"，**不许 PASS**（"仪器死了门禁还是绿的"是假绿）
        keep_cap_env = os.environ.get(LOGMOD.ENV_MAX_FILES)
        os.environ[LOGMOD.ENV_MAX_FILES] = str(LOGMOD.MAX_FILES_CEILING + 1)
        r8b = l8_range(b8, days=1)
        check("负例 L8 仪器拒跑（环境变量越界）必须 FAIL 且明示『仪器当前拒跑』",
              r8b["verdict"] == "FAIL" and any("仪器当前拒跑" in n for n in r8b["notes"]),
              str(r8b["notes"][:2]))
        os.environ.pop(LOGMOD.ENV_MAX_FILES, None)
        # L9/L10（2026-10-17 分段不可变日志）：**判据 1（文件数）与判据 5（不可变性）必须能红**
        check("负例 L9 档位：单日文件数超上限必须 FAIL", l9_level(21, 20, 0) == "FAIL", l9_level(21, 20, 0))
        check("正例 L9 档位：在界内应 PASS", l9_level(20, 20, 0) == "PASS")
        check("负例 L9 档位：恰好超一个也 FAIL（上限 20 不许抬）", l9_level(21, 20, 0) == "FAIL")
        check("负例 L9 档位：有孤儿 .tmp 必须 WARN（不静默）", l9_level(3, 20, 1) == "WARN")
        check("负例 L10 档位：已封口段被改写必须 FAIL",
              l10_level(3, 0, ["seg-misc-0001.jsonl（改了）"]) == "FAIL")
        # 🔴 2026-10-17 收严（独立验收 ①）：**缺指纹 = 凭据缺失 ⇒ FAIL**（旧口径 WARN 是抹红通道：
        #    `mv _seal\<day>.json` 就能把「已改写的段」洗成 rc=0）
        check("负例 L10 档位：有封口段**没指纹** ⇒ 必须 FAIL（凭据缺失，不是 WARN）",
              l10_level(3, 2, []) == "FAIL", l10_level(3, 2, []))
        # 变异（独立验收 ①）：整份指纹台账被移走 ⇒ 所有封口段都缺凭据 ⇒ 必须红
        check("负例（变异）L10：指纹**全缺**（`_seal` 被移走）⇒ 必须 FAIL", l10_level(5, 5, []) == "FAIL")
        check("正例 L10 档位：无改写无缺指纹应 PASS", l10_level(3, 0, []) == "PASS")
        # ② 扫描器：造一个**全段**的合成日（≤20 个文件）⇒ L9 PASS；再把写侧开关关掉 ⇒ FAIL（变异）
        segroot = tmp / "segs"
        day9 = segroot / (datetime.now()).date().isoformat()
        day9.mkdir(parents=True, exist_ok=True)
        _seal_rows = []
        for i in range(3):
            run_id = "%s-12%02d00-77%d-段夹具%d" % (day9.name.replace("-", ""), i, i, i)
            seg = day9 / ("seg-misc-%04d.jsonl" % (i + 1))
            recs = [{"schema": 1, "ts": "%sT12:00:00.000+08:00" % day9.name, "level": "INFO",
                     "logger": "段夹具%d" % i, "event": ev, "msg": "x", "run_id": run_id,
                     "pid": 770 + i, "seq": k + 1}
                    for k, ev in enumerate(("run.start", "msg", "run.finish"))]
            seg.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
            _seal_rows.append(seg)
        _mf = segroot / "_seal" / (day9.name + ".json")
        _mf.parent.mkdir(parents=True, exist_ok=True)
        _mf.write_text(json.dumps({"day": day9.name, "sealed": {
            p.name: {"size": p.stat().st_size, "mtime": p.stat().st_mtime,
                     "sha256": LOGMOD._sha256_file(p)} for p in _seal_rows}}, ensure_ascii=False),
            encoding="utf-8")
        check("正例 L9 扫描器：全段的一天（3 个文件）应 PASS",
              verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L9") == "PASS")
        # 🔴 2026-11-28（WAIT-20261126-01）：孤儿 `.tmp` 判据**必须扫全树**。
        #    旧实现只扫 `_merge\` 中转站 ⇒ 实测全树 110 个、门禁只看见 2 个 = 假绿（写进程崩在
        #    fsync 前时段留在日目录、永远进不了中转站）。两条互为反向变异：
        #      ① 日目录里 12h 未封口 ⇒ 必须点名（回退成"只扫中转站"这条立刻红）；
        #      ② 刚写的在写段（<6h）⇒ 不许算孤儿（把并发写方报成孤儿 = 每晚假红）。
        orproot = tmp / "orphans"
        _oday = orproot / (datetime.now()).date().isoformat()
        _oday.mkdir(parents=True, exist_ok=True)
        _old9 = _oday / ("seg-misc-%04d%s" % (1, SEGMOD.SEG_TMP_SUFFIX))
        _old9.write_text("{}\n", encoding="utf-8")
        _t9 = time.time() - 12 * 3600
        os.utime(str(_old9), (_t9, _t9))
        _n_orph9 = [n for n in l9_segments(orproot, days=1)[0]["notes"] if "孤儿 .tmp" in n]
        check("负例 L9 孤儿：日目录里 12h 未封口的 `.tmp` 必须被点名"
              "（退回『只扫 _merge\\』⇒ 本行立刻红 = 假绿防线）",
              bool(_n_orph9) and "孤儿 .tmp 1 个" in _n_orph9[0] and _old9.name in _n_orph9[0],
              f"notes={_n_orph9[:1]}")
        _new9 = _oday / ("seg-misc-%04d%s" % (2, SEGMOD.SEG_TMP_SUFFIX))
        _new9.write_text("{}\n", encoding="utf-8")
        _n_orph9b = [n for n in l9_segments(orproot, days=1)[0]["notes"] if "孤儿 .tmp" in n]
        check("正例 L9 孤儿：刚写的在写段（<6h）不许算孤儿（否则每晚把并发写方报成孤儿 = 假红）",
              bool(_n_orph9b) and "孤儿 .tmp 1 个" in _n_orph9b[0] and _new9.name not in _n_orph9b[0],
              f"notes={_n_orph9b[:1]}")
        # 🔴 2026-10-19（老板拍板 A；DEF-20261018-01）：**比例口径**必须能红也能绿。
        #    负例化身：① 把 `non_seg` 换成 `runs`（= 一 run 一文件）⇒ 必须 FAIL；
        #              ② 把已封口段设计成 runs×0.3（比 run 还密）⇒ 必须 FAIL；
        #              ③ 小日子（段 ≤20）不许因比例被判红。
        check("负例 L9 比例：一 run 一文件（非段文件=runs）必须 FAIL",
              l9_level_ratio(0, 1000, 1000) == "FAIL", l9_level_ratio(0, 1000, 1000))
        check("负例 L9 比例：封口比 run 还密（段=runs×0.3）必须 FAIL",
              l9_level_ratio(300, 0, 1000) == "FAIL", l9_level_ratio(300, 0, 1000))
        check("正例 L9 比例：忙的一天（段 13 / 非段 0 / run 150）应 PASS（旧口径 20/天 会误红）",
              l9_level_ratio(13, 0, 150) == "PASS", l9_level_ratio(13, 0, 150))
        check("正例 L9 比例：小日子（段 3 / 非段 0 / run 1）应 PASS（地板管小分母）",
              l9_level_ratio(3, 0, 1) == "PASS", l9_level_ratio(3, 0, 1))
        check("负例 L9 比例：半退化（非段文件 = runs×0.2）也必须 FAIL",
              l9_level_ratio(10, 200, 1000) == "FAIL", l9_level_ratio(10, 200, 1000))
        check("正例 L10 扫描器：指纹与内容一致应 PASS",
              verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L10") == "PASS")
        # 变异（独立验收 ①）：把整份指纹台账移走 ⇒ L10 必须**判红**（旧口径只 WARN ⇒ rc=0 = 抹红通道）
        _mf_backup = _mf.read_bytes()
        _mf.unlink()
        _r_nomf = run_checks(segroot, days=1, adopted=[], with_runtime=False)
        check("负例（变异）L10：移走 `_seal/<day>.json` ⇒ 必须 FAIL 且点名缺指纹的段",
              verdict(_r_nomf, "L10") == "FAIL"
              and any("没有指纹" in n for r in _r_nomf if r["id"] == "L10" for n in r["notes"]),
              str([r["notes"][:2] for r in _r_nomf if r["id"] == "L10"])[:150])
        _mf.write_bytes(_mf_backup)
        check("正例 L10：指纹放回后恢复 PASS（红不是恒红）",
              verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L10") == "PASS")
        # 🔴 **定向负例**（2026-10-23，DEF-20261022-23 的判据自证）：台账**还在**（别的段有指纹），
        #    只把其中**一个**段的条目删掉 ⇒ L10 必须 FAIL 且点名到那个文件。
        #    这条比"整份台账移走"更贴近这次的真实事故形态（补录时被漏掉的就是个别条目）。
        _mf_obj = json.loads(_mf_backup.decode("utf-8"))
        _victim = _seal_rows[1].name
        _mf_obj["sealed"].pop(_victim, None)
        _mf.write_text(json.dumps(_mf_obj, ensure_ascii=False), encoding="utf-8")
        _r_one = run_checks(segroot, days=1, adopted=[], with_runtime=False)
        check("负例 L10：台账在、只缺**一条**条目 ⇒ 必须 FAIL（补录会漏的正是这一条）",
              verdict(_r_one, "L10") == "FAIL",
              str([r["notes"][:2] for r in _r_one if r["id"] == "L10"])[:160])
        check("负例 L10：且必须**点名到那个段**（人一眼能去补）",
              any(_victim in n for r in _r_one if r["id"] == "L10" for n in r["notes"]),
              str([r["notes"][:3] for r in _r_one if r["id"] == "L10"])[:200])
        _mf.write_bytes(_mf_backup)
        check("正例 L10：条目补回后恢复 PASS（红不是恒红）",
              verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L10") == "PASS")
        # 🔴 2026-10-19 修（本轮的真假红）：**run 跨两个段**是合法形态（段在 run 中途滚）
        #     ⇒ L2 必须按 (日,run) 聚合判；逐文件判会报"跳号"。实测现场：
        #     20261018-233231-31336-md_tools 的 seq1 在 seg-misc-0619、seq2 在 seg-misc-0622。
        splitroot = tmp / "split"
        dayS = splitroot / day9.name
        dayS.mkdir(parents=True, exist_ok=True)
        _srid = "%s-120000-123-split" % day9.name.replace("-", "")

        def _mkrec(seq, ev):
            return {"schema": 1, "ts": "%sT12:00:0%d.000+08:00" % (day9.name, seq), "level": "INFO",
                    "logger": "跨段夹具", "event": ev, "msg": "x", "run_id": _srid, "pid": 900, "seq": seq}

        (dayS / "seg-misc-0001.jsonl").write_text(
            json.dumps(_mkrec(1, "run.start"), ensure_ascii=False) + "\n", encoding="utf-8")
        (dayS / "seg-misc-0002.jsonl").write_text(
            json.dumps(_mkrec(2, "run.finish"), ensure_ascii=False) + "\n", encoding="utf-8")
        _r_split = run_checks(splitroot, days=1, adopted=[], with_runtime=False)
        check("正例（本轮修复）L2：**run 跨两个段**（seq 1 | 2）必须 PASS —— 段会在 run 中途滚",
              verdict(_r_split, "L2") == "PASS",
              str([r["notes"][:2] for r in _r_split if r["id"] == "L2"])[:200])
        # 反向：跨段聚合后**真的重复**（第二段又写了 seq 1）⇒ 必须红（不许把双写洗绿）
        (dayS / "seg-misc-0002.jsonl").write_text(
            "\n".join(json.dumps(_mkrec(s, "x" if s == 1 else "run.finish"), ensure_ascii=False)
                      for s in (1, 2)) + "\n", encoding="utf-8")
        check("负例 L2：跨段聚合后仍有重复 seq（1 | 1,2）必须 FAIL（聚合=口径修正，不是放宽）",
              verdict(run_checks(splitroot, days=1, adopted=[], with_runtime=False), "L2") == "FAIL")
        # 🔴 2026-11-13（REQ-20261113-10 B）：L2 窄豁免的**能变红的回归** ——
        #    存量撞号（旧格式 run_id + 恰好 2 对 start/finish 同秒同 pid）放过；把四条条件任一条改坏 ⇐ 这些用例必红。
        _L_DUP = [("run.start", 1, ".030", 33040), ("run.start", 1, ".768", 33040),
                  ("run.finish", 2, ".031", 33040), ("run.finish", 2, ".769", 33040)]

        def _dup_write(dirp, rid, rows, seg="seg-misc-0001.jsonl"):
            dirp.mkdir(parents=True, exist_ok=True)
            _ls = [json.dumps({"schema": 1, "ts": "%sT01:05:17%s+08:00" % (dirp.name, _ms),
                               "level": "INFO", "logger": "撞号夹具", "event": _ev, "msg": _ev,
                               "run_id": rid, "pid": _pid, "seq": _sq}, ensure_ascii=False)
                   for _ev, _sq, _ms, _pid in rows]
            (dirp / seg).write_text("\n".join(_ls) + "\n", encoding="utf-8")
            return dirp.parent

        _rid_old = "20261111-010517-33040-md_tools"
        _q1 = tmp / "dup_a"
        _dup_write(_q1 / "2026-11-11", _rid_old, _L_DUP)
        _rd = run_checks(_q1, days=1, adopted=[], with_runtime=False)
        check("正例 L2 窄豁免：11-12 前旧格式 run_id 撞号（seq 1,1,2,2 且恰好 2 对同秒同 pid）⇒ PASS",
              verdict(_rd, "L2") == "PASS",
              str([r["notes"][:2] for r in _rd if r["id"] == "L2"])[:300])
        check("正例 L2 窄豁免必须**在读数里显形**（「窄豁免 1 处 / 2 对」+ 截点；PASS 时也不许隐形）",
              any(("窄豁免 1 处" in n) and ("2 对" in n) and (LEGACY_DUP_CUTOFF in n)
                  for r in _rd if r["id"] == "L2" for n in r["notes"]),
              str([r["notes"][:3] for r in _rd if r["id"] == "L2"])[:400])
        _q2 = tmp / "dup_cut"
        _dup_write(_q2 / LEGACY_DUP_CUTOFF, "20261112-010517-33040-md_tools", _L_DUP)
        check("负例 L2 窄豁免：截点当天（%s）同形必须 FAIL —— 11-12 之后的新日志一个字都不豁免" % LEGACY_DUP_CUTOFF,
              verdict(run_checks(_q2, days=1, adopted=[], with_runtime=False), "L2") == "FAIL")
        _q3 = tmp / "dup_micro"
        _dup_write(_q3 / "2026-11-11", "20261111-010517123456-33040-md_tools", _L_DUP)
        check("负例 L2 窄豁免：run_id 带微秒（修复后格式）必须 FAIL",
              verdict(run_checks(_q3, days=1, adopted=[], with_runtime=False), "L2") == "FAIL")
        _q4 = tmp / "dup_msg"
        _dup_write(_q4 / "2026-11-11", _rid_old, _L_DUP + [("msg", 3, ".900", 33040)])
        check("负例 L2 窄豁免：多一行 msg（不是「恰好 4 行 = 两对」）必须 FAIL",
              verdict(run_checks(_q4, days=1, adopted=[], with_runtime=False), "L2") == "FAIL")
        _q5 = tmp / "dup_pid"
        _dup_write(_q5 / "2026-11-11", _rid_old,
                   _L_DUP[:2] + [("run.finish", 2, ".031", 99999), ("run.finish", 2, ".769", 33040)])
        check("负例 L2 窄豁免：两个 pid ⇒ 不是同秒撞号形态必须 FAIL",
              verdict(run_checks(_q5, days=1, adopted=[], with_runtime=False), "L2") == "FAIL")
        _q6 = tmp / "dup_quota"
        _dup_write(_q6 / "2026-11-11", _rid_old, _L_DUP)
        _dup_write(_q6 / "2026-11-11", "20261111-010518-33041-md_tools", _L_DUP, seg="seg-misc-0002.jsonl")
        _rq = run_checks(_q6, days=1, adopted=[], with_runtime=False)
        check("负例 L2 窄豁免额度：同窗第二处同形必须 FAIL（上限 1 处 ⇒ 超出即自动失效，新事故不许洗绿）",
              verdict(_rq, "L2") == "FAIL" and any("额度已用尽" in n for r in _rq if r["id"] == "L2"
                                                 for n in r["notes"]),
              str([r["notes"][:3] for r in _rq if r["id"] == "L2"])[:400])
        _l9_note = " ".join(n for r in run_checks(segroot, days=1, adopted=[], with_runtime=False)
                             if r["id"] == "L9" for n in r["notes"])
        check("L9 人读行必须**分开报**「已封口段 / 在写段」两个数（独立验收 ③）",
              ("已封口段" in _l9_note) and ("在写段" in _l9_note), _l9_note[:120])
        # 判据 5 的红：**封口后往段里追加一行**（模拟「把封口改成继续追加」）⇒ L10 必须 FAIL
        with open(_seal_rows[0], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"schema": 1, "ts": "%sT12:09:00.000+08:00" % day9.name,
                                 "level": "INFO", "logger": "篡改", "event": "msg", "msg": "事后补记",
                                 "run_id": "%s-120000-000-篡改" % day9.name.replace("-", ""),
                                 "pid": 1, "seq": 1}, ensure_ascii=False) + "\n")
        _l10_red = run_checks(segroot, days=1, adopted=[], with_runtime=False)
        check("负例（变异）L10：已封口段被事后追加一行 ⇒ 必须 FAIL（判据 5 的红）",
              verdict(_l10_red, "L10") == "FAIL",
              str([r["notes"][:1] for r in _l10_red if r["id"] == "L10"]))
        check("负例（变异）L10 的红必须点名到文件",
              any("seg-misc-0001.jsonl" in n for r in _l10_red if r["id"] == "L10" for n in r["notes"]))
        _seal_rows[0].write_text(_seal_rows[0].read_text(encoding="utf-8").replace(
            json.dumps({"schema": 1, "ts": "%sT12:09:00.000+08:00" % day9.name, "level": "INFO",
                        "logger": "篡改", "event": "msg", "msg": "事后补记",
                        "run_id": "%s-120000-000-篡改" % day9.name.replace("-", ""),
                        "pid": 1, "seq": 1}, ensure_ascii=False) + "\n", ""), encoding="utf-8")
        check("正例 L10 还原后应恢复 PASS（红不是恒红）",
              verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L10") == "PASS")
        # 判据 1/9 的红（变异）：把写侧开关关掉 ⇒ L9 必须 FAIL（写侧退回一 run 一文件）
        os.environ[LOGMOD.ENV_SEGMENT] = "0"
        try:
            check("负例（变异）L9：ADATA_LOG_SEGMENT=0（退回一 run 一文件）必须 FAIL",
                  verdict(run_checks(segroot, days=1, adopted=[], with_runtime=False), "L9") == "FAIL")
        finally:
            os.environ.pop(LOGMOD.ENV_SEGMENT, None)
        # 负例：一天里塞 25 个旧布局文件（没有任何段）⇒ 「新写侧没生效」必须 FAIL
        stale = tmp / "stale"
        dayS = stale / (datetime.now()).date().isoformat()
        dayS.mkdir(parents=True, exist_ok=True)
        for i in range(25):
            (dayS / ("20261017-1300%02d-9%02d-旧夹具%d.jsonl" % (i % 60, i, i))).write_text("{}\n", encoding="utf-8")
        check("负例 L9：有日志但一个段都没有 ⇒ 必须 FAIL（新写侧没生效）",
              verdict(run_checks(stale, days=1, adopted=[], with_runtime=False), "L9") == "FAIL")
        check("负例 L8 仪器拒跑（显式值越界）同样 FAIL",
              l8_range(b8, days=1, max_files=LOGMOD.MAX_FILES_CEILING + 1)["verdict"] == "FAIL")
        check("正例 L8 仪器可用：非法 env 还原后照常判 PASS",
              l8_range(b8, days=1, max_files=100)["verdict"] == "PASS")
        if keep_cap_env is not None:
            os.environ[LOGMOD.ENV_MAX_FILES] = keep_cap_env

        # ③ 端到端：`日志.py list --day` 的表头**必须**给出真总数与截断状态（这是 DEF-20261017-01 的正身）
        #    变异自证：把"显式计数"改回硬编码 4000（或改回 `str(len(runs))`）⇒ 下面两条必红。
        import contextlib
        import io as _io8
        keep_ls = os.environ.get("ADATA_LOG_DIR")
        os.environ["ADATA_LOG_DIR"] = str(b8)

        def _cli8(argv):
            b = _io8.StringIO()
            with contextlib.redirect_stdout(b):
                LOGMOD.cmd_list(argv) if argv[0] == "list" else LOGMOD.cmd_stats(argv)
            return b.getvalue()

        # `--limit` > 上限 ⇒ 先撞上限（截断路径）；`--limit` < 上限 ⇒ 按需读（下一格）
        t8 = _cli8(["list", "--day", day8, "--limit", "9", "--max-files", "3"])
        check("负例（变异哨兵）L8: `list --day` 表头必须同时有 真总数5 / 已读3/5 / 截断：是",
              ("总数 5" in t8) and ("已读 3/5" in t8) and ("截断：是" in t8),
              (t8.splitlines() or [""])[0])
        j8 = json.loads([l for l in _cli8(["list", "--day", day8, "--limit", "9",
                                           "--max-files", "3", "--json"]).splitlines() if l.strip()][-1])
        check("负例（变异哨兵）L8: --json 也必须带读数（truncated/n_runs_total/max_files）",
              j8["data"].get("truncated") is True and j8["data"].get("n_runs_total") == 5
              and j8["data"].get("max_files") == 3,
              str({k: j8["data"].get(k) for k in ("truncated", "n_runs_total", "n_scanned", "max_files")}))
        t8b = _cli8(["stats", "--day", day8])
        check("负例（变异哨兵）L8: `stats --day` 必须给出该日行与真总数（旧版只有最近 N 天）",
              (day8 in t8b) and ("已读 5/5" in t8b), (t8b.splitlines() or [""])[0])
        t8c = _cli8(["list", "--day", day8, "--limit", "2"])
        check("正例 L8: 未撞上限时读数 = 真总数（按需读不算截断）",
              ("已读 2/5" in t8c) and ("截断：否" in t8c), (t8c.splitlines() or [""])[0])
        if keep_ls is None:
            os.environ.pop("ADATA_LOG_DIR", None)
        else:
            os.environ["ADATA_LOG_DIR"] = keep_ls

        # ④ 现网一致性（不写死 6838）：`list --day` 报的总数必须等于**目录真值**
        #    （本进程与其它会话会边跑边写新日志 ⇒ 取调用前后的文件数区间，落在区间内才算对）
        real_root = Path(LOGMOD.DEFAULT_DIR)
        newest = sorted([p for p in real_root.iterdir() if p.is_dir() and DAY_RE.fullmatch(p.name)],
                        key=lambda p: p.name, reverse=True)[:1] if real_root.is_dir() else []
        if newest:
            d = newest[0]
            _all = lambda: [n for n in os.listdir(d)          # noqa: E731
                            if (".jsonl" in n) and (d / n).is_file()]
            n_before = len(_all())
            txt = _cli8(["list", "--day", d.name, "--limit", "3"])
            n_after = len(_all())
            # 2026-10-17 分段后：**文件数**才是「只列目录」的真值（一个段里有很多 run，run 数必须读出来）
            # ⇒ 表头必须报文件数，且与目录真值一致（缺陷单 DEF-20261017-01 的口径换到文件维度）
            mf = re.search(r"本窗口 (\d+) 个文件", txt)
            gotf = int(mf.group(1)) if mf else -1
            gotr = int((re.search(r"总数 (\d+)", txt) or [None, -1])[1]) if re.search(r"总数 (\d+)", txt) else -1
            check("现网 L8: %s 的文件总数 = 目录真值（不许是读取上限/硬编码）" % d.name,
                  n_before <= gotf <= n_after and n_before > 0,
                  "工具报文件 %d（run %d），目录真值 %d~%d" % (gotf, gotr, n_before, n_after))

        # 真库：只验 L6 源级（Rust 至少要有 SCHEMA 常量或明确 WARN）
        real = Path(LOGMOD.DEFAULT_DIR)
        if real.is_dir():
            rs, where = rust_schema()
            check("现网 L6 源级：Python SCHEMA=%s 且 Rust 侧可识别或明确 WARN"
                  % LOGMOD.SCHEMA, rs is None or rs == LOGMOD.SCHEMA, "Rust=%s (%s)" % (rs, where))
    finally:
        if _amb_cap is None:
            os.environ.pop(LOGMOD.ENV_MAX_FILES, None)
        else:
            os.environ[LOGMOD.ENV_MAX_FILES] = _amb_cap
        shutil.rmtree(tmp, ignore_errors=True)
    out("")
    out("判据自证：%d PASS / %d FAIL（正例必过、负例必红才算数）" % (n_pass, n_fail))
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
