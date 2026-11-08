#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""门禁可信度（元判据）—— 回答「**门禁自己可不可信**」，而不是「数据对不对」。

为什么需要（2026-10-14 老板定标准 ①③）：
  A-data 深度审查（工作区\数据系统深度审查_20261013\）暴露：门禁**既会漏（假绿）也会误（假红）**，
  而**没有任何机制**能回答"某个判据到底多久没跑了 / 它跑的是真判据还是空转 /
  已知异常有没有判据覆盖"。三个实锤：
    · `t6_指标库` 近 30 天只被跑 **4 次**（同期其它域 55~93 次）⇒ 它与产线口径脱钩 2 天无人发现；
    · 原始层域集合**从规则表推导**，而声明要落的 `ashare_minute` 从未登记 ⇒ 结构上永远判不到、一路 PASS；
    · 门禁里 **4 个域**只跑 `--self-test`（空转档；2026-10-15 实测 G2 报 4 条：因子统计 / 因子诊断 /
      日更机械 / 落地前门禁），其中「数据量级合理性」当年就是因此"事实上从不执行"。

五条判据（全部从**事实**读，不看配置的自我声明）：
  G1 覆盖度      — 每个域在最近 N 天的**非 --fast** 门禁运行里真跑过吗？（事实源：门禁自身的 gate.domain 事件）
                   **按 `run_id` 归组**（2026-11-09 修：按"文件"归组会把 argv 张冠李戴 ⇒ 覆盖度误报，见 `load_gate_history`）
  G2 空转        — 该域是否**只**以 `--self-test` 形式出现（自检顶替真判据）；有真跑档的不算
  G3 声明≠登记   — 原始层"声明在役的域"必须**全部**登记进规则表（F3 那类假绿的机械版）
  G4 rc 分布     — 连续红（长期红=训练人忽略）与"从未红过且无负例"（假绿嫌疑）都要报出来
  G5 闭环        — 每条已知异常必须指向一个**存在的判据**；无判据覆盖的已知异常 ⇒ FAIL

CLI：`--json` / `--self-test`（5 条合成断言，各自能红）/ `--days N`（默认 30）
退出码：0 PASS/WARN，1 FAIL，2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
LOGS = ROOT / "logs"
GATE_SRC = ROOT / "scripts" / "v2" / "质检" / "门禁.py"
RAW_DECL = ROOT / "scripts" / "v2" / "原始层.py"
RAW_RULES = ROOT / "scripts" / "v2" / "原始层规则.py"
KNOWN = ROOT / "_state" / "判据" / "已知异常.json"

sys.path.insert(0, str(ROOT / "scripts" / "v2"))

# 🔴 TMP 钉扎（2026-10-22 老板批准的机制修复；**只改临时根，不动判据**）：
#    自检 G5 用**无前缀** `mkdtemp()` 造「已知异常」台账夹具；受限会话下 %TEMP% 不可写时
#    CPython 回落到 **cwd**（stdlib 原话 "As a last resort, the current directory."）⇒
#    临时目录落进**仓根**（= 门禁「仓根洁净度」R1 的同款症状）。`also_env=True` 让子进程继承。
from 路径 import harden_tempfile as _harden_tmp                         # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                  # noqa: E402

KNOWN_STATES = ("open", "accepted", "known")

#: 原始层「声明在役」但**不纳入 RW-1 判据**的域 —— **必须写明理由，且输出里可见**（不许静默豁免）。
#: 判据：老板 2026-10-13 的规则 3b 管的是"**进 DuckLake 的数据**必须先落原始层"；
#: 下列域不进任何 lake ⇒ 不在该规则适用范围内（它们若仍落了原始层，属**额外保护**，不构成缺口）。
RAW_DOMAIN_EXEMPT = {
    "news": "快讯（财联社/东财/新浪 7×24）只落 D:/A-data/fact/news 事实层、不进任何 lake "
            "⇒ 不在 3b 规则适用范围内；快讯日更.py 仍会落原始层（额外保护），但不纳入 RW-1 逐日判据",
}


def out(msg=""):
    """人读输出（UTF-8 兜底见 `_utf8()` —— 本脚本打印 `⇒`，被管道/重定向接管时 GBK 会崩）。"""
    print(msg, flush=True)


def _utf8() -> None:
    """把 stdout/stderr 切成 UTF-8 —— **为什么必须有**（2026-10-15 实测）：
    本脚本 `main()` 里打印 `⇒`（`\\u21d2`）。当输出被**管道/重定向**接管且没有
    `PYTHONIOENCODING` 时，Windows 默认 gbk(cp936) ⇒ `UnicodeEncodeError` ⇒ **rc=1**，
    而它正是门禁的一个域入口（域"崩了"会被读成"判据不过"）。
    同一类事故当轮已修过两处（日更机械的 `⏳`、本脚本的 `⇒`）；公共设施见 `日志.force_utf8`。
    """
    import sys as _s
    for s in (_s.stdout, _s.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                            # noqa: BLE001
            pass


# ─────────────────────────────────────────────── 事实层：解析 GATES 表（不 import，避免副作用）
def _last_str(node):
    """取 AST 节点里**源码位置最后**的字符串常量 = 路径的 basename。

    ⚠️ 不能用 ast.walk 的遍历顺序（BFS 会先给最深层的左孩子，实测返回 "scripts" 而不是
    "run_all.py" —— 2026-10-14 首跑时因此把所有域的 entry 都解析成同一个 slug）。
    """
    best, pos = None, None
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            p = (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))
            if pos is None or p > pos:
                best, pos = n.value, p
    return best


def load_gates():
    """→ [(name, entry_basename|None, argv_all, why, fast)]"""
    src = GATE_SRC.read_text(encoding="utf-8")
    tree = ast.parse(src)
    lst = None
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        if any(getattr(t, "id", None) == "GATES" for t in targets) and \
                isinstance(getattr(node, "value", None), ast.List):
            lst = node.value
            break
    if lst is None:
        raise RuntimeError("解析不到 GATES 表（门禁.py 结构变了？）")
    gates = []
    for el in lst.elts:
        if not isinstance(el, ast.Tuple) or len(el.elts) < 5:
            continue
        name = _last_str(el.elts[0]) or "?"
        argv_nodes = el.elts[1].elts if isinstance(el.elts[1], ast.List) else []
        argv = [_last_str(a) for a in argv_nodes]
        why = _last_str(el.elts[3]) or ""
        fast = bool(getattr(el.elts[4], "value", False))
        entry = None
        for a in argv:
            if a and a.endswith(".py"):
                entry = Path(a).stem
                break
        gates.append({"name": name, "entry": entry, "argv": argv, "why": why,
                      "fast": fast, "self_only": any(a == "--self-test" for a in argv)})
    return gates


def _date_of(p: Path):
    try:
        return date.fromisoformat(p.parent.name)
    except Exception:
        return None


def _gate_run_files(days: int, logs_root: Path | None = None) -> list[Path]:
    """找出近 N 天**门禁运行**的日志文件（**布局无关**）。

    🔴 2026-10-18 修：原实现是 `LOGS.glob("*/*门禁*.jsonl")`，靠**文件名里有「门禁」**来认。
    而 2026-10-18 起日志改成**分段**布局（`logs\\<日>\\seg-misc-NNNN.jsonl`，
    见 `.agents\\docs\\日志系统.md`）⇒ 门禁的运行记录**文件名里没有「门禁」二字**
    ⇒ 本判据一天都读不到（实证：10-18 三次门禁运行 0 条命中，事实源停在 10-17）。
    后果不是"少几个数字"，而是 **G1 覆盖度事实上失明**：新加的门禁域永远走
    「新域宽限，非缺陷」分支，**再也不会有人发现某个域从没跑过**（这正是本判据存在的理由）。

    改法（**布局无关**，不写死任何一种命名）：
      ① 保留原通配（老布局 / 人读日志）；
      ② 额外纳入所有 `*.jsonl`，但用内容过滤 —— **必须真的含 `gate.domain` 事件**才算门禁运行
         （否则会把别的命令的分段日志当成门禁运行，那是另一种假绿）。
      ③ 🔴 **还要覆盖 `.jsonl.tmp`**（2026-10-30 实测）：分段写盘时写入中的段是 `seg-*.jsonl.tmp`，
         封口后才重命名 ⇒ 只 glob `.jsonl` 会**看不见正在跑的/刚跑完的那一段**，
         G1 覆盖度会因此把"刚跑过"记成"没跑"（或反之），是同一族假读数。
    """
    cut = date.today() - timedelta(days=days)
    out: list[Path] = []
    seen = set()
    _root = logs_root or LOGS
    for pat in ("*/*门禁*.jsonl*", "*/*.jsonl*"):
        for f in _root.glob(pat):
            if f in seen:
                continue
            d = _date_of(f)
            if d is None or d < cut:
                continue
            try:
                if "gate.domain" not in f.read_text(encoding="utf-8", errors="replace"):
                    continue
            except OSError:
                continue
            seen.add(f)
            out.append(f)
    return sorted(out)


def _parse_ts(s):
    """日志 `ts`（ISO 8601 带 +08:00）→ **naive 本地** `datetime`；认不出 ⇒ ``None``。

    为什么必须转 naive：`judge_coverage` 要拿它与 `GATE_SRC` 的 mtime
    （`datetime.fromtimestamp(...)`，naive）比较来判"新域宽限"；naive 与 aware 相减会
    `TypeError`。本机时钟 = +08:00 ⇒ `astimezone()` 到本地后抹掉 tzinfo 即为本地墙钟时刻。
    """
    if not s:
        return None
    if isinstance(s, datetime):
        return s.replace(tzinfo=None) if s.tzinfo else s
    try:
        return datetime.fromisoformat(str(s)).astimezone().replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _domain_rows(j):
    """把一条 `gate.domain` 事件压成覆盖度需要的四元组。"""
    return {"name": str(j.get("msg", "")).split(" rc=")[0],
            "rc": j.get("rc"),
            "warn": bool((j.get("data") or {}).get("warn")),
            "skip": bool((j.get("data") or {}).get("skip"))}


def load_gate_history(days: int, logs_root: Path | None = None):
    r"""扫近 N 天的门禁运行日志（布局无关，见 `_gate_run_files`）→ 每次运行的 argv 与逐域 rc。

    🔴 2026-11-09 修「覆盖度事实源串行」真缺陷（**按文件**归组 → **按 `run_id`** 归组）：
      旧实现把一个**分段文件**当成一次门禁运行，argv 取该文件里**最后一个** `run.start`。
      分段布局（`logs\<日>\seg-misc-NNNN.jsonl`）是**多进程共享**的，于是：
        ① 一个文件里常装**多次**门禁运行 ⇒ 它们的逐域 rc 被并成一条记录（次数/rc 序列失真）；
        ② 文件里最后那个 `run.start` 往往属于**别的命令**（`md_tools backtest`、
           `archive-month --help`、交付图表 …）⇒ **门禁运行被记成 `unknown` 档**
           ⇒ G1 判"没有一次 `--sec` 覆盖"**全是误报**。
      实证（2026-11-09 02:xx）：「会话异常」7 条记录档位全是 `unknown`；
      按 `run_id` 归组后实为 `--sec`×3 + `--only/--affect`×3 + `--full`×1
      ⇒ 该域**一直有 sec 档覆盖**，读数错、判据没错。同理，旧读法把"每次运行 77 域"压成
      "每文件 1 次"，全量档次数也从 `--full` 真实的 49 次读成 19 次。
      改法：`gate.domain` 自带 `run_id`，**同一 `run_id` 的 `run.start` + 全部 `gate.domain`** 才是一次运行。
      · 找不到该 `run_id` 的 `run.start` ⇒ ``argv=None``（**档位 unknown，不给任何覆盖**）——
        **不许**退回 ``[]``：`run_tier([])` 会按"无旗标 = 历史全量"记成真覆盖（那是假绿）。
      · 老日志若连 `run_id` 都没有（2026-10 以前的布局）⇒ 退回**按文件**归组（旧行为）；
        这类记录同样受上一条约束（argv 缺失即 unknown）。
    `logs_root`：只给自检注入临时目录用（真实调用一律缺省 = `LOGS`）。
    """
    cut = date.today() - timedelta(days=days)
    by_id: dict[str, dict] = {}
    legacy: list[dict] = []
    for f in _gate_run_files(days, logs_root=logs_root):
        d = _date_of(f)
        if d is None or d < cut:
            continue
        # 时间戳：老布局 `20261014-021141-33032-门禁.jsonl`（**拿不到不算错**，下面用事件的 ts）
        m = re.match(r"(\d{8})-(\d{6})-", f.name)
        fname_ts = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S") if m else None
        f_argv, f_doms = None, []          # 本文件里**无 run_id** 的老格式记录（≤2026-10 的布局）
        try:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    j = json.loads(ln)
                except Exception:
                    continue
                ev = j.get("event")
                if ev not in ("run.start", "gate.domain"):
                    continue
                rid = j.get("run_id")
                if not rid:                     # 老格式：按文件归组（旧行为）
                    if ev == "run.start":
                        f_argv = (j.get("data") or {}).get("argv")
                    else:
                        f_doms.append(_domain_rows(j))
                    continue
                rec = by_id.setdefault(str(rid), {"file": f.name, "date": d, "ts": None,
                                                  "argv": None, "doms": []})
                if ev == "run.start":
                    rec["argv"] = (j.get("data") or {}).get("argv")
                else:
                    rec["doms"].append(_domain_rows(j))
                    rec["ts"] = rec["ts"] or _parse_ts(j.get("ts"))
        except OSError:
            continue
        if f_doms:
            legacy.append({"file": f.name, "date": d, "ts": fname_ts,
                           "argv": f_argv, "doms": f_doms})
    runs = [r for r in by_id.values() if r["doms"]] + legacy
    # 排序按**事件时刻**（同一文件里多次运行也能按真实先后排；G4 的"连续 3 次红"依赖此序）。
    runs.sort(key=lambda r: (r["date"], r["ts"] or datetime.min, r["file"]))
    return runs


# ─────────────────────────────────────────────── G1 / G4
#: 档位阶梯（覆盖判据用）：sec < dev < full。2026-11-03 新增（REQ-20261103-06 第②项）。
TIER_RANK = {"sec": 1, "dev": 2, "full": 3}

#: 每域**最小覆盖档**（由 `门禁.py::DOMAIN_CLASS` 派生，本模块**不存第二份真相**）：
#:   struct → `--sec`（改文档/技能那一档就会跑到它）
#:   code   → `--dev`（结构+代码档）
#:   data / external / meta → `--full`（这几类在 `--sec`/`--dev` 档**被整类跳过** ⇒ 只有全量档会扫到）
#: 判据一句话：**"这一域要被哪一档跑过一次，才算它真的验过"** —— 档位不再当"唯一凭据"。
MIN_COVER_TIER = {"struct": "sec", "code": "dev", "data": "full",
                  "external": "full", "meta": "full"}

#: `--affect`/`--only` 定向运行的**等效档位**：它们**真的执行了该域**（所以对 sec/dev 级域算覆盖），
#: 但**不是全量档** —— data/external/meta 类域仍需要一次真 `--full`（与 2026-10-20 收严同口径，
#: 不拿"只跑了一两个域"冒充全域扫描）。
EXPLICIT_RANK = TIER_RANK["dev"]


def run_tier(argv) -> str:
    """本次门禁运行属于哪一档 → `full` / `dev` / `sec` / `explicit` / `fast` / `unknown`。

    🔴 2026-11-03（REQ-20261103-06 第②项）：旧实现 `_is_full_run` 只排除
    `--fast/--only/--affect/--sec`，**漏了 `--dev`** ⇒ `--dev`（46 域，跳过 data/external/meta）
    被记成"全量档覆盖"。当时**无实害**（唯一 `fast=False` 的域是 data 类的 T1~T10，`--dev` 根本不跑它），
    属**潜伏假绿**；但一旦有 data/code 类域被要求"需全量"，`--dev` 就会替它冒充覆盖。
    现在改为**每域最小覆盖档**（`MIN_COVER_TIER` + `covers()`），档位只回答"这次扫到了哪一类"。
    """
    a = [str(x) for x in (argv or [])]
    if "--full" in a:
        return "full"
    if "--dev" in a:
        return "dev"
    if "--sec" in a:
        return "sec"
    if "--affect" in a or "--only" in a:
        return "explicit"
    if "--fast" in a:
        return "fast"
    if not a:
        return "full"          # 2026-11-03 前的"无旗标 = 全量"历史口径（旧日志就是这种）
    return "unknown"


def rec_tier(rec: dict) -> str:
    """一条运行记录属于哪一档 —— **argv 未知（没见过该 `run_id` 的 `run.start`）⇒ `unknown`**。

    为什么不能退回 `run_tier(rec.get("argv") or [])`：`run_tier([])` 的语义是"**老日志没记旗标
    ⇒ 按历史口径算全量**"。把"读不到 argv"混进"argv 真的是空"，等于给一次来路不明的运行
    记真覆盖 —— 那正是 `covers()` 里 `unknown` 分支要防的假绿（2026-11-09 修覆盖度事实源时补上）。
    """
    if rec.get("argv") is None:
        return "unknown"
    return run_tier(rec["argv"])


def covers(tier: str, cls: str) -> bool:
    """这一档是否**算作** `cls` 类域的真覆盖（该域需要的档位见 `MIN_COVER_TIER`）。

    · `--fast` / `unknown` 一律不算 —— `--fast` 是"≈全量但跳过 T1~T10"的历史旗标，它从来不是
      全量档（2026-10-20 起就这么判）；`unknown` = 认不出的 argv（探针/坏记录），不许猜。
    · `explicit`（`--affect`/`--only`）按 dev 级算：真执行了该域，但不是全域扫描。
    """
    need = MIN_COVER_TIER.get(cls, "full")
    if tier == "explicit":
        return EXPLICIT_RANK >= TIER_RANK[need]
    if tier in ("fast", "unknown"):
        return False
    return TIER_RANK.get(tier, 0) >= TIER_RANK[need]


def _is_full_run(argv) -> bool:
    """历史接口（保留给旧调用/文档）：等价于 `run_tier(argv) == "full"`。

    ⚠️ 2026-11-03 起**它不再是覆盖判据**（覆盖按 `covers()` 逐域判）；`--dev` 现在正确地
    返回 False（旧实现返回 True = 潜伏假绿，见 `run_tier` docstring）。
    """
    return run_tier(argv) == "full"


def load_domain_class() -> dict:
    """从 `门禁.py::DOMAIN_CLASS` 读「域 → struct/code/data/external/meta」（AST 解析，不 import）。

    为什么不用第二张表：`门禁.py` 的 `DOMAIN_CLASS` 是分档的**唯一真相**（缺一即 I5 判红），
    这里抄一份必然漂移 —— 同 `load_gates()` 的理由。
    """
    import ast as _ast

    try:
        tree = _ast.parse(GATE_SRC.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return {}
    for n in tree.body:
        tg = n.targets if isinstance(n, _ast.Assign) else (
            [n.target] if isinstance(n, _ast.AnnAssign) else [])
        if not any(getattr(t, "id", None) == "DOMAIN_CLASS" for t in tg):
            continue
        try:
            v = _ast.literal_eval(n.value)
        except (ValueError, SyntaxError):
            return {}
        return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}
    return {}


def judge_coverage(gates, runs, days, fresh_gates=None, classes=None):
    """→ (rows, fails, warns, n_full, n_all)。**只有满足该域最小覆盖档的运行才算"真覆盖"**。

    `classes`：`{域名: struct|code|data|external|meta}`（缺省 = `load_domain_class()` 的结果；
    自检用合成表注入）。**没给分档信息时退回旧口径**（`fast=False` 才要求全量），
    这样合成夹具与历史调用行为不变 —— 但**真实运行一律带 classes**，不靠 `fast` 当代理。
    `fresh_gates`：None = 自动判定（门禁 GATES 在上次运行后被改过 ⇒ 新域宽限）；
    自检里显式传 True/False 以便两个方向都断言。
    """
    cls_of = classes if classes is not None else load_domain_class()
    cov = {}
    for r in runs:
        tier = rec_tier(r)
        for d in r["doms"]:
            c = cov.setdefault(d["name"], {"runs": 0, "full": 0, "rcs": [], "last": None,
                                           "tiers": {}})
            c["runs"] += 1
            c["tiers"][tier] = c["tiers"].get(tier, 0) + 1
            if covers(tier, cls_of.get(d["name"], "full")):
                c["full"] += 1
            c["rcs"].append(d["rc"])
            c["last"] = r["date"]
    rows, fails, warns = [], [], []
    full_runs = [r for r in runs if rec_tier(r) == "full"]
    # 「新域宽限」：门禁.py 的 GATES 被改过之后还没跑过 ⇒ 该域"从未出现"是**必然**的，
    # 不是缺陷（2026-10-14 首跑就撞上：新加的两条域自己判自己"从未跑过" = 假红）。
    gate_mtime = datetime.fromtimestamp(GATE_SRC.stat().st_mtime)
    last_run_ts = max((r.get("ts") for r in runs if r.get("ts")), default=None)
    if fresh_gates is None:
        fresh_gates = bool(last_run_ts and gate_mtime > last_run_ts)
    for g in gates:
        c = cov.get(g["name"])
        n_all = c["runs"] if c else 0
        n_full = c["full"] if c else 0
        last = c["last"].isoformat() if c and c["last"] else "—"
        rcs = c["rcs"] if c else []
        tail_rc = rcs[-5:]
        flag = ""
        if n_all == 0 and fresh_gates:
            warns.append(f"G1 {g['name']}：GATES 在上次门禁运行之后被改过 ⇒ 该域尚未有机会跑"
                         f"（新域宽限，非缺陷）")
            flag = "· 新域待跑"
        elif n_all == 0:
            fails.append(f"G1 {g['name']}：最近 {days} 天**从未**在任何门禁运行里出现")
            flag = "✗ 从未跑过"
        elif n_full == 0 and cls_of.get(g["name"]) is None:
            # 没有分档信息（合成夹具 / 旧调用）⇒ 退回旧口径：只有 fast=False 的域才要求"全量覆盖"。
            if not g["fast"]:
                fails.append(f"G1 {g['name']}：最近 {days} 天只在 --fast/子集档（--only 等）运行过 —— "
                             f"该域标着 fast=False，却没有任何一次全量门禁覆盖它（等于从未真跑）")
                flag = "✗ 仅 --fast 档"
        elif n_full == 0:
            _cls = cls_of.get(g["name"], "?")
            _need = MIN_COVER_TIER.get(_cls, "full")
            _seen = "、".join(f"{k}×{v}" for k, v in sorted((c.get("tiers") or {}).items())) or "—"
            fails.append(f"G1 {g['name']}：最近 {days} 天**没有一次 `--{_need}` 档覆盖**"
                         f"（class={_cls} ⇒ 该域的最小覆盖档是 `--{_need}`；"
                         f"窗口内出现过 {n_all} 次，档位分布 {_seen}）")
            flag = f"✗ 无 {_need} 档"
        # G4 只报**真信号**：连续红（训练人忽略告警）。
        # ⚠️ 不再把"自检域全绿"当假绿嫌疑 —— 自检域本来就不检查数据、全绿是设计使然，
        #    那类空转风险由 G2 单独承担（2026-10-14 首跑：G4 报了 5 条"只跑自检的全绿"=纯噪音，
        #    而"长期误报会训练人忽略告警"是本项目写进 docs 的教训）。
        if rcs and len(rcs) >= 3 and all(rc not in (0, None) for rc in rcs[-3:]):
            warns.append(f"G4 {g['name']}：连续 {len(rcs[-3:])} 次红（长期红会训练人忽略告警；"
                         f"要么修、要么进已知异常台账）")
        rows.append((g["name"], n_all, n_full, last, tail_rc, flag))
    return rows, fails, warns, len(full_runs), len(runs)


# ─────────────────────────────────────────────── G2
def judge_selfonly(gates):
    by_entry = {}
    for g in gates:
        if g["entry"]:
            by_entry.setdefault(g["entry"], []).append(g)
    fails, warns, rows = [], [], []
    for entry, gs in sorted(by_entry.items()):
        all_self = all(g["self_only"] for g in gs)
        names = ", ".join(g["name"] for g in gs)
        rows.append((entry, names,
                     "只跑自检" if all_self else f"有真跑档（{[g['name'] for g in gs if not g['self_only']]}）"))
        if all_self:
            warns.append(f"G2 {entry}：门禁里**只**以 --self-test 出现（{names}）"
                         f"⇒ 它守的是『自己不会坏』，不是『数据对不对』")
    return rows, fails, warns


# ─────────────────────────────────────────────── G3
def judge_declared_vs_registered():
    """原始层：声明要在役的域 vs 规则表登记的域。"""
    decl_src = RAW_DECL.read_text(encoding="utf-8")
    rules_src = RAW_RULES.read_text(encoding="utf-8")
    m = re.search(r"DOMAINS\s*[:=]\s*[\[(](.*?)[\])]", decl_src, re.S)
    if not m:
        return [], [f"G3 解析不到 原始层.py::DOMAINS"], []
    declared = set()
    for c in re.findall(r'["\']([a-z_]+)["\']', m.group(1)):
        declared.add(c)
    # 规则表：取 RULES 字典的键（形如 "crypto.kline": {...}）
    mr = re.search(r"RULES\s*[:=]\s*\{(.*)\n\}", rules_src, re.S)
    body = mr.group(1) if mr else rules_src
    registered = set()
    # ① 旧形态：键名直接是 `"crypto.kline": {...}`（BACKFILL/LIMITS 也是这种，行首即键）
    for k in re.findall(r'^\s*["\']([a-z_]+)[\.\"]', body, re.M):
        registered.add(k)
    # ② 现形态：`{"name": "xdxr.events", ...}` —— 域前缀在**值的中间**，①抓不到。
    #    🔴 2026-10-18 修：只留①会让"新增域已登记"被误判成"未登记"
    #    （实测：`xdxr` 明明在 RULES 里，G3 仍报 FAIL）。取**并集**而不是替换，
    #    是因为 `gpcw` 有独立判据（`gpcw_check`）但不在 RULES 里，只按②会误报它。
    for k in re.findall(r'"name"\s*:\s*["\']([a-z_]+)\.', body):
        registered.add(k)
    # 显式排除项（规则表里注明"不落/派生"的域）
    exempt = {"industry"} | set(RAW_DOMAIN_EXEMPT)   # industry：派生自 em_valuation ⇒ 不落（规则表已注明）
    missing = sorted(declared - registered - exempt)
    exempted = sorted((declared - registered) & set(RAW_DOMAIN_EXEMPT))
    fails = [f"G3 原始层：声明在役但**规则表未登记** ⇒ 判据结构上永远判不到它：{missing}"] if missing else []
    warns = []
    if exempted:
        warns.append("G3 原始层：以下域**显式豁免**（不进 lake ⇒ 不在 3b 规则适用范围内，"
                     "非静默）：" + "；".join(f"{k}（{RAW_DOMAIN_EXEMPT[k][:40]}…）" for k in exempted))
    rows = [("声明", str(sorted(declared))), ("登记", str(sorted(registered))),
            ("未登记", str(missing) or "无"), ("显式豁免", str(exempted) or "无")]
    return rows, fails, warns


# ─────────────────────────────────────────────── G5
def judge_known_ledger(gates):
    gate_names = {g["name"] for g in gates}
    entries = {g["entry"] for g in gates if g["entry"]}
    if not KNOWN.exists():
        return [], [], [f"G5 已知异常登记表不存在（{KNOWN}）—— ②③ 的载体还没建立"]
    try:
        doc = json.loads(KNOWN.read_text(encoding="utf-8"))
    except Exception as e:                       # noqa: BLE001
        return [], [f"G5 已知异常登记表解析失败：{type(e).__name__}: {e}"], []
    items = doc.get("items") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        return [], ["G5 登记表结构应为 {\"items\": [...]}"], []
    rows, fails = [], []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            fails.append(f"G5 第 {i} 条不是对象")
            continue
        iid = str(it.get("id", f"#{i}"))
        st = str(it.get("状态", "")).lower()
        jg = str(it.get("判据", "")).strip()
        bad = []
        if st not in KNOWN_STATES:
            bad.append(f"状态={st!r} 不在 {KNOWN_STATES}")
        if not jg:
            bad.append("缺『判据』字段（= 无判据覆盖）")
        elif jg not in gate_names and jg not in entries:
            bad.append(f"指向的判据 {jg!r} 不在门禁 GATES 里")
        rows.append((iid, it.get("状态", "?"), jg or "—", it.get("现象", "")[:40]))
        if bad:
            fails.append(f"G5 {iid}：" + "；".join(bad))
    return rows, fails, []


# ─────────────────────────────────────────────── 自检
def _selftest():
    """5 条断言，各自**能红**（合成输入，不读真库、不依赖当天状态）。"""
    out("【门禁可信度 自检】")
    ok = True

    def chk(name, cond, detail=""):
        nonlocal ok
        out(f"  {'✓' if cond else '✗'} {name}{('  ' + detail) if detail else ''}")
        ok = ok and bool(cond)

    # G1：fast=False 的域只在 --fast 档出现 ⇒ 必须判红（这正是"T1~T10 在日更档不跑"的形态）
    gates = [{"name": "X域", "entry": "x", "argv": ["x.py"], "why": "", "fast": False,
              "self_only": False}]
    runs = [{"file": "f1", "date": date(2026, 10, 13), "argv": ["--fast"],
             "doms": [{"name": "X域", "rc": 0, "warn": False, "skip": False}]}]
    rows, fails, warns, nf, nr = judge_coverage(gates, runs, 30)
    chk("G1 仅 --fast 档 ⇒ 判红", bool(fails) and "从未真跑" in fails[0], fails[0][:60] if fails else "")

    # 🔴 G1 收严（2026-10-20）：**--only / --affect / --sec 单域运行不许冒充全量覆盖**。
    #    事故形态：日志里 40 次"只跑了 1~2 个域"的 --only 运行被记成 full（见 _is_full_run docstring）。
    #    两个方向的断言都要有：子集档 ⇒ 必红；无旗标全量档 ⇒ 不红（不误报）。
    for _flag in (["--only", "加密"], ["--affect", r"scripts\v2\lakedb.py"], ["--sec"]):
        _r = [{"file": "f-only", "date": date(2026, 10, 13), "argv": _flag,
               "doms": [{"name": "X域", "rc": 0, "warn": False, "skip": False}]}]
        _, _f, _, _nf, _ = judge_coverage(gates, _r, 30)
        chk(f"G1 子集档 {' '.join(_flag)} 冒充全量覆盖 ⇒ 必红",
            bool(_f) and _nf == 0, (_f[0][:60] if _f else "未判红（假绿！）"))
    _r = [{"file": "f-full", "date": date(2026, 10, 13), "argv": [],
           "doms": [{"name": "X域", "rc": 0, "warn": False, "skip": False}]}]
    _, _f, _, _nf, _ = judge_coverage(gates, _r, 30)
    chk("G1 无档位旗标的全量运行 ⇒ 记真覆盖、不判红（不误报）", not _f and _nf == 1, str(_f))

    # G1 反向：fast=True 的域在 --fast 档出现 ⇒ **不报**（不误报；首跑曾把自检域误判成 FAIL）
    gates_fast = [{"name": "X域", "entry": "x", "argv": ["x.py"], "why": "", "fast": True,
                   "self_only": True}]
    rows, fails, warns, nf, nr = judge_coverage(gates_fast, runs, 30)
    chk("G1 fast=True 的域在 --fast 档出现 ⇒ 不报（不误报）", not fails, str(fails))

    # G1：从未出现 ⇒ 判红（显式关掉新域宽限）
    rows, fails, warns, nf, nr = judge_coverage(gates, [], 30, fresh_gates=False)
    chk("G1 从未出现 ⇒ 判红", bool(fails), fails[0][:50] if fails else "")

    # G1 反向：新域宽限（GATES 刚改过、还没跑过）⇒ **不判红**（首跑时新域自判"从未跑过"=假红）
    rows, fails, warns, nf, nr = judge_coverage(gates, [], 30, fresh_gates=True)
    chk("G1 新域宽限 ⇒ 不判红（只 WARN）", not fails and bool(warns),
        (warns[0][:50] if warns else "无 WARN"))

    # 🔴 2026-11-03（REQ-20261103-06 第②项）：**覆盖判据与档位解耦** —— 每域按 `MIN_COVER_TIER`
    #    判"这一档算不算覆盖"，不再拿"这次跑没跑全量"当唯一凭据。下面 6 例各自能红：
    #    · 把 `--dev` 重新当全量（旧 `_is_full_run` 口径）⇒ G1e 绿 ⇒ 判红；
    #    · 把 data 类的最小覆盖档从 full 降到 dev ⇒ G1e 也会绿 ⇒ 判红；
    #    · 把 `--affect` 也算 full 级 ⇒ G1h 绿 ⇒ 判红。
    _cls = {"X域": "struct", "Y域": "code", "Z域": "data"}
    _g3 = [{"name": n, "entry": n[0].lower(), "argv": ["x.py"], "why": "", "fast": True,
            "self_only": False} for n in ("X域", "Y域", "Z域")]

    def _mk(argv, names):
        return [{"file": "f", "date": date(2026, 11, 3), "argv": argv,
                 "doms": [{"name": n, "rc": 0, "warn": False, "skip": False} for n in names]}]

    # 夹具：一次 `--dev`（跑 struct+code）+ 一次 `--affect`（定向跑 data 域 = 真跑了，但不是全量）
    _runs_dev = _mk(["--dev"], ["X域", "Y域"]) + _mk(["--affect", "p"], ["Z域"])
    _, f, _, nf, _ = judge_coverage(_g3, _runs_dev, 30, fresh_gates=False, classes=_cls)
    chk("G1e 只跑 `--dev` + `--affect` ⇒ data 域必须报「没有一次 full 档覆盖」"
        "（旧口径会把 --dev 记成全量 ⇒ 这里会绿）",
        bool(f) and any("Z域" in x and "full" in x for x in f), str(f)[:120])
    chk("G1f 同一批运行 ⇒ struct/code 域算覆盖（不误报）",
        not any("X域" in x or "Y域" in x for x in f), str(f)[:120])
    # G1e2 **专钉旧口径的假绿**：把 data 域硬塞进 `--dev` 运行（现实里 `--dev` 会整类跳过它，
    #   所以这是合成夹具）。旧 `_is_full_run` 正是这样把 `--dev` 记成"全量覆盖"⇒ 这里会绿。
    _, f, _, _, _ = judge_coverage(_g3, _mk(["--dev"], ["X域", "Y域", "Z域"]), 30,
                                   fresh_gates=False, classes=_cls)
    chk("G1e2 data 域只在 `--dev` 里出现 ⇒ 仍判「没有一次 full 档覆盖」（钉死旧口径的假绿）",
        bool(f) and any("Z域" in x and "full" in x for x in f), str(f)[:120])
    _, f, _, nf, _ = judge_coverage(_g3, _mk(["--full", "--yes"], ["X域", "Y域", "Z域"]), 30,
                                    fresh_gates=False, classes=_cls)
    chk("G1g 真 `--full` 档 ⇒ 三类域都算覆盖，且全量档计数=1", not f and nf == 1, str((f, nf))[:120])
    _, f, _, _, _ = judge_coverage(_g3, _mk(["--affect", "p"], ["Z域"]), 30,
                                   fresh_gates=False, classes=_cls)
    chk("G1h `--affect` 定向跑 data 域 ⇒ **不冒充** full 级覆盖（同 2026-10-20 收严口径）",
        bool(f) and any("Z域" in x for x in f), str(f)[:120])
    _, f, _, _, _ = judge_coverage(_g3, _mk(["--affect", "p"], ["Y域"]), 30,
                                   fresh_gates=False, classes=_cls)
    chk("G1i `--affect` 定向跑 code 域 ⇒ 算覆盖（真执行了它，不再误报'只在子集档'）",
        not any("Y域" in x for x in f), str(f)[:120])
    _t = [run_tier([]), run_tier(["--full", "--yes"]), run_tier(["--dev"]),
          run_tier(["--sec"]), run_tier(["--affect", "p"]), run_tier(["--only", "x"]),
          run_tier(["--fast"])]
    chk("G1j 档位识别：[]=full / --full / --dev / --sec / --affect|--only=explicit / --fast",
        _t == ["full", "full", "dev", "sec", "explicit", "explicit", "fast"], str(_t))

    # G2：同一脚本只有 --self-test 档 ⇒ WARN
    rows, fails, warns = judge_selfonly(
        [{"name": "Y域", "entry": "y", "argv": ["y.py", "--self-test"], "why": "",
          "fast": True, "self_only": True}])
    chk("G2 只跑自检 ⇒ WARN", bool(warns), warns[0][:50] if warns else "")
    # G1 事实源：日志**布局无关**（2026-10-18 回归）
    #   事故形态：读法靠"文件名里有『门禁』"。10-18 起日志改成分段布局
    #   （`seg-misc-NNNN.jsonl`）⇒ **一天都读不到**（实证 0 条命中），于是 G1 事实源冻结在旧日期，
    #   新域永久走「新域宽限」⇒ **覆盖度事实上失明**（本判据存在的唯一理由被架空）。
    #   这条用例保证：换布局也读得到，且**别的命令的分段日志不会被冒充成门禁运行**。
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _root = Path(_td)
        _d = (date.today() - timedelta(days=1)).isoformat()
        (_root / _d).mkdir(parents=True)
        # ① 老布局（文件名带"门禁"）
        (_root / _d / "20261014-021141-33032-门禁.jsonl").write_text(
            '{"event":"gate.domain","msg":"X域 rc=0","rc":0}\n', encoding="utf-8")
        # ② 新布局（分段，**文件名里没有门禁**）—— 事故当天就是这种
        (_root / _d / "seg-misc~p12345678-0001.jsonl").write_text(
            '{"event":"gate.domain","msg":"Y域 rc=0","rc":0}\n', encoding="utf-8")
        # ③ 干扰项：别的命令的分段日志（**不含 gate.domain**）⇒ 不许被当成门禁运行
        (_root / _d / "seg-misc~p99999999-0001.jsonl").write_text(
            '{"event":"run.start","data":{"argv":["别的命令.py"]}}\n', encoding="utf-8")
        _got = {f.name for f in _gate_run_files(30, logs_root=_root)}
        chk("G1 事实源：分段布局也读得到（2026-10-18 回归）",
            "seg-misc~p12345678-0001.jsonl" in _got, str(sorted(_got)))
        chk("G1 事实源：老布局仍读得到", "20261014-021141-33032-门禁.jsonl" in _got, str(sorted(_got)))
        chk("G1 事实源：不含 gate.domain 的分段日志不被冒充",
            "seg-misc~p99999999-0001.jsonl" not in _got, str(sorted(_got)))

    # 🔴 2026-11-09 **归组方式**回归（真缺陷：见 `load_gate_history` docstring 与
    #    `工作区\数据运维\20261109\门禁红域定性.md`）：分段日志是**多进程共享**的 ——
    #    一个文件里可以装多次运行，且文件里最后那个 `run.start` 常属于**别的命令**。
    #    旧实现（一个文件 = 一次运行、argv 取文件里最后一个）⇒ 门禁运行被记成 `unknown`。
    #    事故读数：「会话异常」7 次全 `unknown` ⇒ G1 判"最近 30 天没有一次 --sec 覆盖"，
    #    而按 `run_id` 归组后实为 `--sec`×3 + `--only/--affect`×3 + `--full`×1（一直有覆盖）。
    #    下面 5 例各自能红：把归组退回"按文件" ⇒ G1k/G1l 红；argv 缺失退回 `[]`（假绿）⇒ G1n/G1o 红。
    with _tf.TemporaryDirectory() as _td2:
        _root2 = Path(_td2)
        _d2 = (date.today() - timedelta(days=1)).isoformat()
        (_root2 / _d2).mkdir(parents=True)
        (_root2 / _d2 / "seg-misc~p11111111-0001.jsonl").write_text("\n".join([
            json.dumps({"event": "run.start", "run_id": "G-A", "ts": "2026-11-08T09:26:11+08:00",
                        "data": {"argv": ["--sec"]}}),
            json.dumps({"event": "gate.domain", "run_id": "G-A", "ts": "2026-11-08T09:26:13+08:00",
                        "msg": "X域 rc=0", "rc": 0}),
            # ↓ 同一个文件里**后面**还有别的命令的 run.start —— 旧实现就是被它带错的
            json.dumps({"event": "run.start", "run_id": "O-B",
                        "data": {"argv": ["backtest", "--json"]}}),
            json.dumps({"event": "gate.domain", "run_id": "G-C", "ts": "2026-11-08T10:46:14+08:00",
                        "msg": "Y域 rc=0", "rc": 0}),
            json.dumps({"event": "run.start", "run_id": "G-C", "ts": "2026-11-08T10:46:14+08:00",
                        "data": {"argv": ["--only", "Y域"]}}),
            # ↓ 这条运行**没有** run.start（日志缺段/被清理）⇒ argv 未知
            json.dumps({"event": "gate.domain", "run_id": "G-D", "ts": "2026-11-08T11:00:00+08:00",
                        "msg": "Z域 rc=0", "rc": 0}),
        ]), encoding="utf-8")
        _hist = load_gate_history(30, logs_root=_root2)
        _by = {}
        for _r in _hist:
            for _dd in _r["doms"]:
                _by[_dd["name"]] = _r
        chk("G1k 同一分段文件里的多次运行**按 run_id 分开**（不被并成一条）",
            sorted(_by) == ["X域", "Y域", "Z域"], str(sorted(_by)))
        chk("G1l argv 取自**同一 run_id** 的 run.start（`--sec` 不被文件末尾的 backtest 顶掉）",
            rec_tier(_by["X域"]) == "sec", rec_tier(_by["X域"]))
        chk("G1m 同文件内另一条运行仍认出自己的档位（`--only` ⇒ explicit）",
            rec_tier(_by["Y域"]) == "explicit", rec_tier(_by["Y域"]))
        chk("G1n 该 run_id 没有 run.start ⇒ `unknown`（**不许**当「无旗标 = 全量」给覆盖）",
            rec_tier(_by["Z域"]) == "unknown", rec_tier(_by["Z域"]))
        _g1 = [{"name": n, "entry": "x", "argv": ["x.py"], "why": "", "fast": False,
                "self_only": False} for n in ("X域", "Y域", "Z域")]
        _f1k = judge_coverage(_g1, _hist, 30, fresh_gates=False, classes={
            "X域": "struct", "Y域": "struct", "Z域": "struct"})[1]
        chk("G1o struct 域：`--sec`/`--only` 算覆盖，argv 缺失的那条**判红**（不放宽）",
            len(_f1k) == 1 and "Z域" in _f1k[0], str(_f1k)[:120])
    rows, fails, warns = judge_selfonly(
        [{"name": "Y域", "entry": "y", "argv": ["y.py", "--self-test"], "why": "",
          "fast": True, "self_only": True},
         {"name": "Y域（真跑档）", "entry": "y", "argv": ["y.py"], "why": "",
          "fast": True, "self_only": False}])
    chk("G2 有真跑档 ⇒ 不报（不当噪音）", not warns, str(warns))

    # G5：登记表条目缺『判据』或指向不存在的判据 ⇒ 判红
    import tempfile                                               # noqa: PLC0415
    global KNOWN
    saved = KNOWN
    try:
        tmp = Path(tempfile.mkdtemp()) / "已知异常.json"
        tmp.write_text(json.dumps({"items": [
            {"id": "K1", "现象": "缺判据", "状态": "open"},
            {"id": "K2", "现象": "指向不存在", "状态": "open", "判据": "不存在的域"},
            {"id": "K3", "现象": "合规", "状态": "accepted", "判据": "X域"},
        ]}, ensure_ascii=False), encoding="utf-8")
        KNOWN = tmp
        rows, fails, warns = judge_known_ledger(gates)
        chk("G5 缺判据/指向不存在 ⇒ 判红，合规条目放行",
            len(fails) == 2 and any("K1" in f for f in fails) and any("K2" in f for f in fails),
            f"{len(fails)} 条红")
        KNOWN = saved
    finally:
        KNOWN = saved

    out(f"  ==> 自检 {'PASS' if ok else 'FAIL'}")
    return ok


# ─────────────────────────────────────────────── main
def main() -> int:
    ap = argparse.ArgumentParser(description="门禁可信度（元判据）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if a.self_test:
        return 0 if _selftest() else 1

    out("【门禁可信度】门禁自己可不可信（判据覆盖/空转/声明≠登记/rc 分布/已知异常闭环）")
    gates = load_gates()
    runs = load_gate_history(a.days)
    out(f"  事实源：门禁 GATES {len(gates)} 域 · logs\\ 里 {len(runs)} 次门禁运行（近 {a.days} 天）")

    rows, f1, w1, n_full, n_all = judge_coverage(gates, runs, a.days,
                                                 classes=load_domain_class())
    out("")
    out("  ── G1 覆盖度（**每域最小覆盖档**：struct→--sec / code→--dev / data|external|meta→--full；"
        "`--fast` 档不算全量覆盖）──")
    out("    %-26s %5s %6s %-12s %s" % ("域", "次数", "全量档", "最后一次", "近5次rc"))
    for name, na, nf, last, rcs, flag in rows:
        out("    %-26s %5d %6d %-12s %s %s" % (name[:24], na, nf, last,
                                               "".join(str(r) if r is not None else "?" for r in rcs), flag))
    out(f"    ⇒ 近 {a.days} 天门禁共 {n_all} 次，其中**全量档 {n_full} 次**"
        f"（全量档 = `--full`；`--dev`/`--sec`/`--affect`/`--only`/`--fast` 一律单列，见 `run_tier`）")

    # 日更闭环缺口（只报事实，不判 FAIL）：日更收尾跑的是 --fast，跳过的正是 fast=False 的那批域。
    # 「日更是否必须覆盖它们」属"定义什么算合格"（老板 2026-10-14 标准 ①），故此处只列出让缺口可见。
    skipped = [g["name"] for g in gates if not g["fast"]]
    last_full = max((r["date"] for r in runs if rec_tier(r) == "full"), default=None)
    out(f"    ⇒ 日更档（--fast）会跳过 {len(skipped)} 个 fast=False 的域：{', '.join(skipped)}")
    out(f"    ⇒ 最近一次**全量档**门禁：{last_full.isoformat() if last_full else '（近期没有）'}"
        f"  ← 上述域只有全量档或独立调用才会真跑")

    r2, f2, w2 = judge_selfonly(gates)
    out("")
    out("  ── G2 空转档（只跑 --self-test 的脚本）──")
    for entry, names, note in r2:
        out("    %-22s %-40s %s" % (entry, names[:38], note))

    r3, f3, w3 = judge_declared_vs_registered()
    out("")
    out("  ── G3 原始层：声明 vs 登记 ──")
    for k, v in r3:
        out("    %-8s %s" % (k, v))

    r5, f5, w5 = judge_known_ledger(gates)
    out("")
    out("  ── G5 已知异常闭环（每条必须指向一个存在的判据）──")
    if r5:
        for iid, st, jg, ph in r5:
            out("    %-10s %-10s %-24s %s" % (iid, st, jg[:22], ph))
    else:
        out("    （无条目）")

    fails, warns = f1 + f2 + f3 + f5, w1 + w2 + w3 + w5
    out("")
    for f in fails:
        out("  [FAIL] " + f)
    for w in warns:
        out("  [WARN] " + w)
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> 门禁可信度 {verdict}"
        + (f"（FAIL {len(fails)} / WARN {len(warns)}）" if (fails or warns) else ""))

    if a.json:
        print(json.dumps({"schema": 1, "ok": not fails, "command": "门禁可信度",
                          "data": {"gates": len(gates), "runs": len(runs), "full_runs": n_full,
                                   "fails": fails, "warns": warns, "days": a.days}},
                         ensure_ascii=False))
    return 1 if fails else 0


if __name__ == "__main__":
    _utf8()
    sys.exit(main())
