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


def load_gate_history(days: int):
    """扫近 N 天的门禁运行日志（布局无关，见 `_gate_run_files`）→ 每次运行的 argv 与逐域 rc。"""
    cut = date.today() - timedelta(days=days)
    runs = []
    for f in _gate_run_files(days):
        d = _date_of(f)
        if d is None or d < cut:
            continue
        argv, doms, ts = None, [], None
        try:
            # 时间戳：老布局 `20261014-021141-33032-门禁.jsonl`；分段布局 `seg-misc~pXXXX-0001.jsonl`
            # **拿不到文件名时间戳不算错**（下面仍会用 gate.domain 事件里的 ts），只是排序退化。
            m = re.match(r"(\d{8})-(\d{6})-", f.name)
            if m:
                ts = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    j = json.loads(ln)
                except Exception:
                    continue
                ev = j.get("event")
                if ev == "run.start":
                    argv = (j.get("data") or {}).get("argv")
                elif ev == "gate.domain":
                    doms.append({"name": str(j.get("msg", "")).split(" rc=")[0],
                                 "rc": j.get("rc"),
                                 "warn": bool((j.get("data") or {}).get("warn")),
                                 "skip": bool((j.get("data") or {}).get("skip"))})
        except Exception:
            continue
        if doms:
            runs.append({"file": f.name, "date": d, "ts": ts, "argv": argv or [], "doms": doms})
    runs.sort(key=lambda r: (r["date"], r["file"]))
    return runs


# ─────────────────────────────────────────────── G1 / G4
def _is_full_run(argv) -> bool:
    """只有**既不带 --fast 也不带 --only（以及将来的子集档旗标）**的运行才算「全量档」。

    🔴 2026-10-20 收严（门禁体系评估轮）：原先只判 `"--fast" not in argv` ⇒ **`--only` 单域
    运行被当成全量覆盖**。日志实测：473 次门禁运行里 226 次带 `--only`，其中 40 次无 `--fast`
    ⇒ 这 40 次只跑了 1~2 个域，却给 G1 记了"真覆盖"。这是**元判据自己的假绿通道**：
    G1 存在的唯一理由就是回答"某域最近到底真跑过没有"，而它把"只跑了一个域"读成了"跑过全部"。
    一旦将来有数据类域标 `fast=False`（现在只有 T1~T10），假绿会立刻放大成"数据域从未真跑却全绿"。
    ⇒ 口径：**任何档位选择旗标在场 ⇒ 本次运行一律算子集档**（宁可低估覆盖，不可高估）。
    这不是放宽：它只会让 G1 更容易判红（变严）。
    """
    a = list(argv or [])
    return not any(x in a for x in ("--fast", "--only", "--affect", "--sec"))


def judge_coverage(gates, runs, days, fresh_gates=None):
    """→ (rows, fails, warns, n_full, n_all)。只有全量档运行才算"真覆盖"。

    `fresh_gates`：None = 自动判定（门禁 GATES 在上次运行后被改过 ⇒ 新域宽限）；
    自检里显式传 True/False 以便两个方向都断言。
    """
    cov = {}
    for r in runs:
        full = _is_full_run(r["argv"])        # 2026-10-20：--only 也算子集档（见 _is_full_run）
        for d in r["doms"]:
            c = cov.setdefault(d["name"], {"runs": 0, "full": 0, "rcs": [], "last": None})
            c["runs"] += 1
            if full:
                c["full"] += 1
            c["rcs"].append(d["rc"])
            c["last"] = r["date"]
    rows, fails, warns = [], [], []
    full_runs = [r for r in runs if _is_full_run(r["argv"])]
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
        elif n_full == 0 and not g["fast"]:
            # 只有 fast=False 的域才有"必须靠全量档才跑到"的问题；fast=True 的域在 --fast 档
            # 本来就会跑 ⇒ 出现即算覆盖（2026-10-14 首跑误报过「原始层质检（自检）」这类域）。
            fails.append(f"G1 {g['name']}：最近 {days} 天只在 --fast/子集档（--only 等）运行过 —— "
                         f"该域标着 fast=False，却没有任何一次全量门禁覆盖它（等于从未真跑）")
            flag = "✗ 仅 --fast 档"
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

    rows, f1, w1, n_full, n_all = judge_coverage(gates, runs, a.days)
    out("")
    out("  ── G1 覆盖度（非 --fast 才算真覆盖）──")
    out("    %-26s %5s %6s %-12s %s" % ("域", "次数", "全量档", "最后一次", "近5次rc"))
    for name, na, nf, last, rcs, flag in rows:
        out("    %-26s %5d %6d %-12s %s %s" % (name[:24], na, nf, last,
                                               "".join(str(r) if r is not None else "?" for r in rcs), flag))
    out(f"    ⇒ 近 {a.days} 天门禁共 {n_all} 次，其中**全量档 {n_full} 次**")

    # 日更闭环缺口（只报事实，不判 FAIL）：日更收尾跑的是 --fast，跳过的正是 fast=False 的那批域。
    # 「日更是否必须覆盖它们」属"定义什么算合格"（老板 2026-10-14 标准 ①），故此处只列出让缺口可见。
    skipped = [g["name"] for g in gates if not g["fast"]]
    last_full = max((r["date"] for r in runs if "--fast" not in r["argv"]), default=None)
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
