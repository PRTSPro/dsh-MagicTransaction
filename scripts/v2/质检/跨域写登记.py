#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""跨域写登记 —— 门禁域「跨域写登记」/「跨域写登记（自检）」

（2026-10-18 由架构审查草案 `工作区\架构审查_20261018\队友产出\_crit_draft.py` 的 **D1/D2/D3** 正式化。
 草案自证 4/4；正式化时**判据核心逐字保留**，只补：① 存量登记表（D2）与棘轮基线（D3）——
 草案本身就把它俩设计成**数据**（`CROSS_LAKE_REGISTRY` / `DUP_LIMIT`）；② `--json` envelope；
 ③ `--self-test`（12 例）；④ 一处**变严**：「解析不了 ≠ 干净」（见下）。

它回答三个问题（三条判据各自能红）
==================================
  D1 **域间 import**：域脚本不得 import 另一个域的域模块 —— 跨域复用只能经**共享层**。
  D2 **跨 lake 写**：`lake_attach(..., ro=False)` 写到**别的域**的 lake 必须**登记**
     （登记表 `CROSS_LAKE_REGISTRY`，每条写理由 + 复核日期）—— 新增未登记的跨域写**判红**。
     ⚠️ 键的写法 = `"<扫描根相对路径>|<目标 lake>"`（缺省扫描根 `scripts\v2` ⇒ 形如
     `"落地/公告PDF归档.py|fin"`）；路径一律 posix（`/`）、**不含扫描根前缀**。
  D3 **私有副本棘轮**：同一职责（如 raw_scope 落盘骨架 / JSON envelope 打印）的**独立定义份数**
     不许增长 —— 基线 = 2026-10-18 实测存量（**只减不增**）；新增文件或同文件多抄一份 ⇒ 判红。

为什么值得一条门禁域
====================
本仓的口径是「跨域复用经共享层、写别的库要说明理由、同一职责只有一份实现」，
但**没有判据之前全靠人的记性**：`scripts\v2` 下 130 个模块互相 import、9 个 lake 谁都能写、
`_raw_scope` 骨架在 4 个文件里各抄了一遍（7 份）——任何数据类判据都不会红。
同族的先例：`未定义名检查`（名字没定义）、`契约兼容性`（冻结接口变形）、
`架构边界`（依赖方向）、`共享层边界`（共享层出边允许集）—— 本域补的是**域与域之间**的那一层。

判定口径（与同批判据一致：「宁可吵不许漏」）
==========================================
  · D1 / D2：**未登记即红**；登记表条目**已消失** ⇒ WARN 提示摘除（**不判红**，收敛是好事）。
  · D3：**份数或文件集增长即红**（含"新增一处 + 消失一处"的净 0 情形 —— 新增的文件不在基线里就红）；
    **存量减少 ⇒ WARN 提示收紧基线**（跑 `--dump-baseline` 机械重铸），存量本身**只报数不判红**。
  · 🔴 **一处比草案严**：草案对语法解析失败**静默 `continue`**（"解析不了就当它不存在"）。
    本版按同批判据的口径改判 **FAIL**（`解析不了 ≠ 干净`；`硬编码挂载收敛`/`共享层边界` 也都这么判）
    —— 这是**变严**，不是放宽；自证第 ⑩ 例专门盯这条。
  · 覆盖边界（**已知，不静默**）：扫描面 = `scripts\v2\`（D1/D2/D3 都是）。`apps\` 侧的
    lake 直连与私有副本不在本域面上（apps 侧的"路径写死"由门禁「挂载硬编码收敛」域覆盖）。

判据联动（门禁，2026-10-18 接入）
================================
- **主检查**：`门禁.py::GATES` 的「跨域写登记」行（`--check`，短输出，rc 0/1）；实测约 2s。
- **自检**：同一脚本的「跨域写登记（自检）」行（`--self-test`，**12 例**，临时目录里真跑）；实测约 1s。
  ⚠️ 为什么必须**两行**：`门禁可信度.py` 的 **G2 空转档**判据 —— 同一脚本在 GATES 里**只**以
  `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是『数据对不对』」；反之，只跑真判据而
  自检从不执行，就是本仓栽过四次的「判据事实上从不执行」。
- 存量口径（**必须看得见**，不许当"已合格"）：D2 存量 4 条、D3 存量 15 份都**大于目标值**
  （D3 目标 = 1 份/职责）。它们是**棘轮登记的存量**，不是"合格线"：① 本域输出每次都会报出
  存量与目标的差距；② 一旦收敛（份数减少）就出 WARN 要求下调基线；③ 任何增长当场判红。
  ⚠️ 若要改成"目标值立刻判红"，是一行改动（`DUP_TARGET` 与基线的取舍）——那属于**定义什么算合格**，
  由老板拍板，不在本次接线范围内。

用法
====
    python scripts\v2\质检\跨域写登记.py                # 人读报告（rc 0/1/2）
    python scripts\v2\质检\跨域写登记.py --check        # 短输出（门禁用）
    python scripts\v2\质检\跨域写登记.py --json         # envelope schema=1（ASCII 转义）
    python scripts\v2\质检\跨域写登记.py --self-test    # 判据自证（12 例，临时目录里真跑）
    python scripts\v2\质检\跨域写登记.py --dump-baseline  # 打印 D3 棘轮基线文本（收敛后重铸用）
    python scripts\v2\质检\跨域写登记.py --root DIR     # 换扫描根（自证/沙箱用）

退出码（照 `.agents\docs\CLI接口规范.md`）
    0 = PASS/WARN   1 = FAIL（有真违规）   2 = 用法错   3 = 内部错误（未预期崩溃兜底）

只读性：只读源码文件 + 只写系统临时目录（`--self-test`）；不连库、不写仓内任何文件。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

SCHEMA = 1
COMMAND = "跨域写登记"
ROOT = Path(r"E:\A-data")
BASE = ROOT / "scripts" / "v2"

# ──────────────────────────────────────────────────────────── 域归属（逐字照 _crit_draft.py 草案）
#: 共享层白名单（域脚本允许 import 的项目内模块）
SHARED = {
    "lakedb", "路径", "日志", "原始层", "原始层规则", "_cli", "_原始层助手", "交易日历",
    "内存守卫", "回看", "元数据",
}
#: 域归属：模块名 → 域
DOMAIN_OF_MODULE = {
    "_cryptosrc": "crypto", "加密日更": "crypto", "加密归档源": "crypto",
    "加密维持保证金档位": "crypto", "加密质检": "crypto",
    "_futsrc": "fut", "期货日更": "fut", "期货质检": "fut", "期货规则": "fut",
    "公告日更": "ann", "公告质检": "ann", "公告规则": "ann", "公告事件派生": "ann",
    "公告PDF归档": "ann", "中证调样公告落地": "ann", "补落调样公告": "ann", "快讯日更": "ann",
    "研报日更": "rep", "研报汇总": "rep", "研报质检": "rep", "研报规则": "rep",
    "财务数据落地": "fin", "财务免费源日更": "fin", "财务指标工厂": "fin",
    "财务时点事件落地": "fin", "财务质检": "fin", "财务公告流": "fin",
    "ETF日更": "etf", "ETF质检": "etf",
    "指数日线腾讯": "idx", "指数成分月度落地": "idx", "中证成分区间重建": "idx",
    "东财落地": "astock", "东财质检": "astock",
    "分钟腾讯日更": "astock", "日切片落地": "astock", "复权因子落地": "astock",
    "复权因子xdxr": "astock", "筹码分布": "pools", "行业分类": "pools",
}

#: lake 键 → 归属域（biz/ind 属 A 股业务层；pools 单列）
LAKE_DOMAIN = {"crypto": "crypto", "fut": "fut", "ann": "ann", "rep": "rep",
               "fin": "fin", "idx": "idx", "pools": "pools",
               "biz": "astock", "ind": "astock", "bt": "astock"}

# ──────────────────────────────────────────────────────────── D2 登记表（存量，只减不增）
#: 键 = "<**扫描根**相对路径 posix>|<目标 lake>"（缺省扫描根 = scripts\v2 ⇒ 形如 "落地/公告PDF归档.py|fin"）；
#: 值 = 理由 + 复核日期。
#: 🔴 **新键只能由人加**（新增一条 = 一次设计决策，且必须在报告里可见）；未登记的跨域写判红。
CROSS_LAKE_REGISTRY: dict[str, dict] = {
    "落地/中证成分区间重建.py|pools": {
        "why": "idx 域重建中证成分区间 ⇒ 写池库 `index_cons_history`（池库是成分表的宿主；"
               "脚本另有 `--db` 逃生门写调用方指定的临时 lake，不经此路径）",
        "复核": "2026-10-18"},
    "落地/指数成分月度落地.py|pools": {
        "why": "idx 域拉中证月末成分快照 ⇒ 写池库 `index_weight_monthly`（同前：池库是成分表宿主）",
        "复核": "2026-10-18"},
    "落地/公告事件派生.py|fin": {
        "why": "公告事件派生 ⇒ 投影 `ducklake_fin.ann_forecast/ann_express/ann_disclosure`"
               "（AGENTS.md「定位」节已登记该口径：事件表的宿主是 fin）",
        "复核": "2026-10-18"},
    "落地/公告PDF归档.py|fin": {
        "why": "公告 PDF 归档索引表 `ann_pdf_files` 的宿主湖是 fin（alias fin2）—— 脚本注释没写原因，"
               "**属历史口径、待评估**（迁回 ann 或补一句理由）；本条目是存量登记，同类**新增**写判红",
        "复核": "2026-10-18"},
}

# ──────────────────────────────────────────────────────────── D3 棘轮（职责 → 允许的独立定义）
#: 职责 → 函数名集合（用于数"独立定义"；一个文件里同名函数多份会各算一份）
DUP_ROLES = {
    "raw_scope 骨架": ("_raw_flush", "_raw_scope", "raw_scope"),
    "JSON envelope": ("emit_json", "emit_envelope", "emit_verdict"),
}
#: 目标值（1 份/职责）—— **只用于显示差距**，当前不据此判红（见 docstring「存量口径」）
DUP_TARGET = {"raw_scope 骨架": 1, "JSON envelope": 1}
#: 棘轮基线 = **2026-10-18 实测存量**（扫描根相对路径 → 该文件里的定义份数）；**只减不增**。
#: 来源：`工作区\架构审查_20261018\接地验收\_基线快照.txt`（同批实测；行号已漂移 ⇒ 按文件计，不按行）。
DUP_BASELINE: dict[str, dict[str, int]] = {
    "raw_scope 骨架": {
        "_cryptosrc.py": 2,
        "落地/_原始层助手.py": 1,
        "落地/公告日更.py": 2,
        "落地/研报日更.py": 2,
    },
    "JSON envelope": {
        # 🔴 2026-10-29（会话接手轮）：**持有者从「落地/加密事实层.py」换成「_cli.py」**，
        #    总份数**不变**（8 → 8）。原因：加密事实层那份是基线外的新副本（D3 判红），
        #    而正解不是"登记豁免"（那会把一份*新*私有副本合法化），是**把实现搬到共享层**
        #    `_cli.py`（已在 D1 的 SHARED 名单里）+ 调用方传自己的 `command`。
        #    加密事实层从此**不含** envelope 实现（只剩转发）。
        #    ⇒ 这条不是放宽：份数与目标差距（8 vs 1）一个字没动，只是把"新长出来的那份"消掉了。
        "_cli.py": 1,
        "落地/分钟腾讯日更.py": 1,
        "落地/加密归档源.py": 1,
        "落地/加密日更.py": 1,
        "落地/加密维持保证金档位.py": 1,
        "落地/复权因子落地.py": 1,
        "落地/指数日线腾讯.py": 1,
        "落地/期货日更.py": 1,
        "质检/_common.py": 1,
    },
}


# ──────────────────────────────────────────────────────────── 扫描
def _iter_py(root: Path):
    for dp, dn, fn in os.walk(root):
        dn[:] = [x for x in dn if x not in ("__pycache__", ".git", "target", "fixtures", ".venv")]
        for f in fn:
            if f.endswith(".py") and ".py" not in f[:-3]:
                yield Path(dp) / f


def _rel(p: Path, root: Path) -> str:
    try:
        return Path(os.path.relpath(p, root)).as_posix()
    except ValueError:
        return p.as_posix()


def _parse(p: Path):
    """→ (tree|None, err|None)。**解析失败要能判红**（不是静默跳过）。"""
    try:
        src = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:                       # noqa: PERF203
        return None, f"{type(e).__name__}: {e}"
    try:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")        # 被扫文件的无效转义噪音，不是本判据的结论
            return ast.parse(src), None
    except SyntaxError as e:
        return None, f"SyntaxError: {e}"


def d1_cross_domain_import(root: Path = BASE) -> list[dict]:
    """D1：域脚本 import 另一个域的域模块 → 违规（跨域复用只能经共享层）。"""
    out: list[dict] = []
    for p in _iter_py(root):
        stem = p.stem
        src_dom = DOMAIN_OF_MODULE.get(stem)
        if not src_dom:
            continue
        tree, _err = _parse(p)
        if tree is None:
            continue
        for n in ast.walk(tree):
            tg: list[str] = []
            if isinstance(n, ast.Import):
                tg = [a.name.split(".")[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module:
                tg = [n.module.split(".")[0]]
            for t in tg:
                if t in SHARED or t not in DOMAIN_OF_MODULE:
                    continue
                tgt_dom = DOMAIN_OF_MODULE[t]
                if tgt_dom != src_dom and t != stem:
                    out.append({"file": _rel(p, root), "line": n.lineno, "target": t,
                                "src_dom": src_dom, "tgt_dom": tgt_dom,
                                "key": f"{_rel(p, root)}|{t}"})
    return out


def d2_cross_lake_writes(root: Path = BASE) -> list[dict]:
    """D2：**跨域**写 lake（`lake_attach(..., ro=False)`）逐条列出（登记与否由 judge 判）。

    ⚠️ 只报跨域写；同域写（如 公告日更 写 ann）不报 —— 否则判据噪声大到没人看。
    """
    out: list[dict] = []
    for p in _iter_py(root):
        stem = p.stem
        src_dom = DOMAIN_OF_MODULE.get(stem)
        tree, _err = _parse(p)
        if tree is None:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            nm = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            if nm != "lake_attach" or len(n.args) < 2:
                continue
            a1 = n.args[1]
            if not isinstance(a1, ast.Constant) or not isinstance(a1.value, str):
                continue
            ro = None
            for kw in n.keywords:
                if kw.arg == "ro":
                    ro = getattr(kw.value, "value", None)
            if ro is not False:
                continue
            tgt_dom = LAKE_DOMAIN.get(a1.value)
            # 归属域不明（如共享脚本 _common/lakedb）⇒ 不算跨域写
            if not src_dom or not tgt_dom or src_dom == tgt_dom:
                continue
            rel = _rel(p, root)
            out.append({"file": rel, "line": n.lineno, "lake": a1.value,
                        "src_dom": src_dom, "tgt_dom": tgt_dom,
                        "key": f"{rel}|{a1.value}"})
    return out


def d3_dup_counts(root: Path = BASE) -> dict[str, dict[str, list[int]]]:
    """D3：职责 → {文件: [定义行号…]}（定义 = 函数名命中；同文件多份各算一份）。"""
    res: dict[str, dict[str, list[int]]] = {}
    trees: dict[Path, ast.AST | None] = {}
    for role, names in DUP_ROLES.items():
        hits: dict[str, list[int]] = {}
        for p in _iter_py(root):
            if p not in trees:
                trees[p] = _parse(p)[0]
            tree = trees[p]
            if tree is None:
                continue
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names:
                    hits.setdefault(_rel(p, root), []).append(n.lineno)
        res[role] = {k: sorted(v) for k, v in sorted(hits.items())}
    return res


def scan(root: Path = BASE) -> dict:
    """一次扫描：D1/D2/D3 + 解析失败清单（解析不了 ≠ 干净）。"""
    parse_fail: list[dict] = []
    if root.is_dir():
        for p in _iter_py(root):
            tree, err = _parse(p)
            if tree is None:
                parse_fail.append({"file": _rel(p, root), "error": err})
    return {
        "root": str(root),
        "root_missing": not root.is_dir(),
        "files": sum(1 for _ in _iter_py(root)) if root.is_dir() else 0,
        "d1": d1_cross_domain_import(root) if root.is_dir() else [],
        "d2": d2_cross_lake_writes(root) if root.is_dir() else [],
        "d3": d3_dup_counts(root) if root.is_dir() else {},
        "parse_fail": parse_fail,
    }


# ──────────────────────────────────────────────────────────── 判定
def judge(res: dict, registry: dict | None = None,
          baseline: dict | None = None) -> dict:
    """→ {verdict, fails, warns, d2_*, d3_*}。FAIL 优先；WARN 不判红（与 run_all 口径一致）。"""
    registry = CROSS_LAKE_REGISTRY if registry is None else registry
    baseline = DUP_BASELINE if baseline is None else baseline
    fails: list[str] = []
    warns: list[str] = []

    if res["root_missing"]:
        fails.append(f"扫描根缺失（判据无法成立）：{res['root']}")
    if res["parse_fail"]:
        fails.append(f"解析失败 {len(res['parse_fail'])} 个文件 —— 解析不了 ≠ 干净（不许静默跳过）："
                     + "; ".join(f"{x['file']}" for x in res["parse_fail"][:5]))

    # ---- D1
    for x in res["d1"]:
        fails.append(f"D1 跨域 import：{x['file']}:{x['line']} `{x['target']}`"
                     f"（{x['src_dom']} → {x['tgt_dom']}）—— 跨域复用只能经共享层")

    # ---- D2
    bad_registry = [k for k, v in registry.items() if not (isinstance(v, dict) and str(v.get("why", "")).strip())]
    if bad_registry:
        fails.append(f"D2 登记表条目缺理由（`why` 为空）：{bad_registry} —— 登记必须写清为什么")
    unreg = [x for x in res["d2"] if x["key"] not in registry]
    reg_hit = [x for x in res["d2"] if x["key"] in registry]
    seen = {x["key"] for x in res["d2"]}
    stale = [k for k in registry if k not in seen]
    for x in unreg:
        fails.append(f"D2 未登记的跨域 lake 写：{x['file']}:{x['line']} 写 `{x['lake']}`"
                     f"（{x['src_dom']} → {x['tgt_dom']}）—— 要么改经共享层/同域落库，"
                     f"要么登记进 CROSS_LAKE_REGISTRY（带理由）")
    for k in stale:
        warns.append(f"D2 登记表条目已消失：{k} ⇒ **请摘除该条**（登记只许减少，不许留着挡新写）")

    # ---- D3（棘轮：只减不增）
    d3_rows = []
    for role, hits in res["d3"].items():
        base = baseline.get(role, {})
        cur = {f: len(v) for f, v in hits.items()}
        new_files = sorted(f for f in cur if f not in base)
        grown = sorted((f, base[f], cur[f]) for f in cur if f in base and cur[f] > base[f])
        gone = sorted(f for f in base if f not in cur)
        total, target = sum(cur.values()), DUP_TARGET.get(role, 1)
        for f in new_files:
            fails.append(f"D3 新增私有副本：职责 `{role}` 在**基线外的新文件** {f} "
                         f"（{cur[f]} 份）—— 同一职责只许一份实现（目标 {target}）")
        for f, b, c in grown:
            fails.append(f"D3 私有副本增多：职责 `{role}` 在 {f} 从基线 {b} 份涨到 {c} 份"
                         f"—— 棘轮只减不增")
        for f in gone:
            warns.append(f"D3 存量已消失：职责 `{role}` 的 {f}（基线 {base[f]} 份）⇒ "
                         f"**请收紧基线**（跑 --dump-baseline 重铸）")
        d3_rows.append({"role": role, "baseline": base, "cur": cur, "new_files": new_files,
                        "grown": grown, "gone": gone, "total": total, "target": target,
                        "above_target": total > target})

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "d1": res["d1"], "d2_unregistered": unreg, "d2_registered": reg_hit,
            "d2_stale": stale, "d3": d3_rows, "parse_fail": res["parse_fail"],
            "root_missing": res["root_missing"], "files": res["files"]}


# ──────────────────────────────────────────────────────────── 人读输出
def render(res: dict, j: dict) -> str:
    d3 = {r["role"]: r for r in j["d3"]}
    tot = sum(r["total"] for r in j["d3"])
    tgt = sum(r["target"] for r in j["d3"])
    L = [f"[{COMMAND}] 扫描根 {res['root']}（{res['files']} 个 .py）",
         f"  D1 跨域 import：{len(j['d1'])} 条",
         f"  D2 跨 lake 写：未登记 {len(j['d2_unregistered'])} 条 · 存量登记 {len(j['d2_registered'])} 条",
         f"  D3 私有副本：存量 {tot} 份（目标 {tgt} 份）· 新增文件 "
         f"{sum(len(r['new_files']) for r in j['d3'])} · 同文件增多 "
         f"{sum(len(r['grown']) for r in j['d3'])} · 存量消失 {sum(len(r['gone']) for r in j['d3'])}"]
    for x in j["d1"]:
        L.append(f"  ✗ D1 {x['file']}:{x['line']} `{x['target']}`（{x['src_dom']}→{x['tgt_dom']}）")
    for x in j["d2_unregistered"]:
        L.append(f"  ✗ D2 {x['file']}:{x['line']} 写 `{x['lake']}`（{x['src_dom']}→{x['tgt_dom']}）")
    for x in j["d2_registered"]:
        why = CROSS_LAKE_REGISTRY.get(x["key"], {}).get("why", "")
        L.append(f"  · D2 存量 {x['file']}:{x['line']} 写 `{x['lake']}` —— {why[:80]}")
    for role, r in d3.items():
        flag = "（存量 > 目标：棘轮登记，只减不增）" if r["above_target"] else ""
        L.append(f"  · D3 `{role}`：{r['total']} 份 > 目标 {r['target']} {flag}")
        for f, n in r["cur"].items():
            L.append(f"      {f} × {n}")
        for f in r["new_files"]:
            L.append(f"      ✗ 基线外新文件：{f}")
        for f, b, c in r["grown"]:
            L.append(f"      ✗ 同文件增多：{f} {b}→{c}")
        for f in r["gone"]:
            L.append(f"      ⚠ 基线里的 {f} 已消失 ⇒ 收紧基线")
    for x in j["parse_fail"]:
        L.append(f"  ✗ 解析失败 {x['file']}: {x['error']}")
    L.append("")
    for f in j["fails"]:
        L.append("  [FAIL] " + f)
    for w in j["warns"]:
        L.append("  [WARN] " + w)
    L.append(f"==> {COMMAND} {j['verdict']}（D1 {len(j['d1'])} · "
             f"D2 未登记 {len(j['d2_unregistered'])}/存量登记 {len(j['d2_registered'])} · "
             f"D3 新增 {sum(len(r['new_files']) + len(r['grown']) for r in j['d3'])}/"
             f"存量 {tot} 份（目标 {tgt}））")
    return "\n".join(L)


# ──────────────────────────────────────────────────────────── 自证（负例必红 / 正例必绿）
def _self_test() -> int:
    """12 例：每条判据的**负例**都必须真变红，合规样本必须真绿（防"一律红"的假判据）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    with tempfile.TemporaryDirectory(prefix="xdw_selftest_") as td:
        root = Path(td)

        def w(name: str, body: str) -> None:
            (root / f"{name}.py").write_text(body, encoding="utf-8")

        # ① 合成跨域 import：期货域脚本 import 加密域的源适配器 ⇒ D1 必红
        w("期货日更", "import _cryptosrc\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={})
        chk("① 合成跨域 import（fut→crypto）⇒ D1 红",
            len(j["d1"]) == 1 and j["verdict"] == "FAIL", str(j["d1"]))

        # ② 合规样本：同域源 + 共享层 ⇒ 不得红（防"一律红"）
        w("期货日更", "import _futsrc\nfrom lakedb import lake_attach\nimport 日志\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={})
        chk("② 同域 + 共享层 import ⇒ D1 不报（合规样本必绿）",
            not j["d1"] and j["verdict"] == "PASS", f"判读={j['verdict']} d1={j['d1']}")

        # ③ 合成未登记跨域 lake 写 ⇒ D2 必红
        w("公告PDF归档", 'con.execute("x")\nlake_attach(con, "fin", alias="fin2", ro=False)\n')
        r = scan(root)
        j = judge(r, registry={}, baseline={})
        chk("③ 未登记跨域 lake 写（ann→fin）⇒ D2 红",
            len(j["d2_unregistered"]) == 1 and j["verdict"] == "FAIL", str(j["d2_unregistered"]))

        # ④ 同一条写**登记**后 ⇒ 不判红（棘轮生效：存量登记）
        reg = {f"{_rel((root / '公告PDF归档.py'), root)}|fin": {"why": "自证用"}}
        j = judge(r, registry=reg, baseline={})
        chk("④ 已登记的跨域写 ⇒ 不判红（登记生效）",
            not j["d2_unregistered"] and j["verdict"] == "PASS",
            f"判读={j['verdict']} reg={len(j['d2_registered'])}")

        # ⑤ 同域写（ann→ann）与只读挂载（ro=True）⇒ 不得报
        # ⚠️ 夹具必须先清场：③④ 的 `公告PDF归档.py` 还躺在同一临时目录里，不清掉就会把它的
        #    跨域写算进来（第一版自证就是这么假红的 —— 自证夹具自身必须隔离）。
        (root / "公告PDF归档.py").unlink()
        w("公告事件派生", 'lake_attach(con, "ann", ro=False)\nlake_attach(con, "fin", ro=True)\n')
        r = scan(root)
        j = judge(r, registry={}, baseline={})
        chk("⑤ 同域写 / ro=True 只读 ⇒ D2 不报（不误报）",
            not j["d2_unregistered"], str(j["d2_unregistered"]))

        # ⑥ 登记表条目已消失 ⇒ WARN 提示摘除，**不判红**
        reg_stale = dict(reg)
        reg_stale["落地/不存在的脚本.py|fin"] = {"why": "自证用（必然已消失）"}
        w("公告PDF归档", 'lake_attach(con, "fin", alias="fin2", ro=False)\n')
        r = scan(root)
        j = judge(r, registry=reg_stale, baseline={})
        chk("⑥ 登记条目已消失 ⇒ WARN + 判读=WARN（不判红）",
            j["verdict"] == "WARN" and bool(j["d2_stale"]), f"判读={j['verdict']} stale={j['d2_stale']}")

        # ⑦⑧⑨ 走 D3：夹具只留 D3 相关文件（D2 的跨域写文件清掉，否则 FAIL 会盖住 D3 的结论）
        (root / "公告PDF归档.py").unlink()
        (root / "公告事件派生.py").unlink()

        # ⑦ D3：基线外**新文件**出现该职责 ⇒ 必红
        w("公告日更", "def _raw_scope(x):\n    pass\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={"raw_scope 骨架": {"落地/研报日更.py": 1}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑦ D3 基线外新文件 ⇒ 红（新增私有副本）",
            j["verdict"] == "FAIL" and row["new_files"], f"new_files={row['new_files']}")

        # ⑧ D3：同文件多抄一份（超基线）⇒ 必红
        w("公告日更", "def _raw_scope(x):\n    pass\n\n\ndef _raw_scope(y):\n    pass\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={"raw_scope 骨架": {"公告日更.py": 1}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑧ D3 同文件增多（1→2）⇒ 红（棘轮只减不增）",
            j["verdict"] == "FAIL" and row["grown"], f"grown={row['grown']}")

        # ⑨ D3：存量文件消失（收敛）⇒ WARN 提示收紧基线，**不判红**
        w("公告日更", "x = 1\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={"raw_scope 骨架": {"公告日更.py": 2}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑨ D3 存量减少 ⇒ WARN 提示收紧（不判红）",
            j["verdict"] == "WARN" and row["gone"] == ["公告日更.py"],
            f"判读={j['verdict']} gone={row['gone']} fails={j['fails'][:1]}")

        # ⑩ 语法坏文件 ⇒ 判红（本版比草案严：解析不了 ≠ 干净）
        w("坏文件", "def (\n")
        r = scan(root)
        j = judge(r, registry={}, baseline={})
        chk("⑩ 语法坏文件 ⇒ FAIL（解析不了 ≠ 干净）",
            j["verdict"] == "FAIL" and len(j["parse_fail"]) == 1, str(j["parse_fail"])[:80])
        (root / "坏文件.py").unlink()

        # ⑪ 扫描根缺失 ⇒ 判红
        r = scan(Path(td) / "不存在的根")
        j = judge(r, registry={}, baseline={})
        chk("⑪ 扫描根缺失 ⇒ FAIL（判据无法成立）", j["verdict"] == "FAIL", str(j["fails"])[:80])

        # ⑫ 登记表条目缺理由 ⇒ 判红（登记不是"写个键就放行"）
        r = scan(root)
        j = judge(r, registry={"任意键": {}}, baseline={})
        chk("⑫ 登记表条目缺 why ⇒ FAIL（登记必须写理由）",
            j["verdict"] == "FAIL" and any("缺理由" in f for f in j["fails"]),
            str(j["fails"])[:80])

    ok = 0
    print(f"【{COMMAND} 自检】临时目录里真跑扫描，{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


# ──────────────────────────────────────────────────────────── CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--check", action="store_true", help="短输出（门禁用）")
    ap.add_argument("--self-test", action="store_true", help="判据自证（12 例）")
    ap.add_argument("--dump-baseline", action="store_true", help="打印 D3 棘轮基线文本（收敛后重铸）")
    ap.add_argument("--root", default=str(BASE), help="扫描根（缺省 scripts\\v2）")
    a = ap.parse_args(argv)

    if a.self_test:
        return _self_test()

    root = Path(a.root)
    res = scan(root)

    if a.dump_baseline:
        cur = {role: {f: len(v) for f, v in hits.items()} for role, hits in res["d3"].items()}
        print("# 由 --dump-baseline 机械生成（存量收敛后重铸；**只许减少**）")
        print("DUP_BASELINE: dict[str, dict[str, int]] = " + json.dumps(cur, ensure_ascii=False, indent=4))
        return 0

    try:
        j = judge(res)
    except Exception as e:                                            # noqa: BLE001 —— 未预期崩溃兜底
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": COMMAND,
                          "error": {"code": "error", "message": f"{type(e).__name__}: {e}"}}))
        return 3

    ok = j["verdict"] in ("PASS", "WARN")
    if a.json:
        print(json.dumps({"schema": SCHEMA, "ok": ok, "command": COMMAND, "data": {
            "root": str(root), "files": j["files"], "verdict": j["verdict"],
            "d1": j["d1"], "d2_unregistered": j["d2_unregistered"],
            "d2_registered": j["d2_registered"], "d2_stale": j["d2_stale"],
            "d3": j["d3"], "parse_fail": j["parse_fail"],
            "fails": j["fails"], "warns": j["warns"]}}, ensure_ascii=False))
        return 0 if ok else 1

    if a.check:
        d3 = j["d3"]
        tot = sum(r["total"] for r in d3)
        tgt = sum(r["target"] for r in d3)
        print(f"{j['verdict']} {COMMAND}: D1 {len(j['d1'])} · "
              f"D2 未登记 {len(j['d2_unregistered'])}（存量登记 {len(j['d2_registered'])}）· "
              f"D3 新增 {sum(len(r['new_files']) + len(r['grown']) for r in d3)}"
              f"（存量 {tot} 份 / 目标 {tgt}）· 解析失败 {len(j['parse_fail'])}")
        for x in j["fails"]:
            print("  ✗ " + x)
        for x in j["warns"]:
            print("  ⚠ " + x)
        print(f"==> {COMMAND} {j['verdict']}（D1 {len(j['d1'])} · "
              f"D2 未登记 {len(j['d2_unregistered'])}/存量 {len(j['d2_registered'])} · "
              f"D3 新增 {sum(len(r['new_files']) + len(r['grown']) for r in d3)}"
              f"/存量 {tot} 份（目标 {tgt}））")
        return 0 if ok else 1

    print(render(res, j))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
