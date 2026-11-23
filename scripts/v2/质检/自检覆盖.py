# -*- coding: utf-8 -*-
r"""自检覆盖：**有 `--self-test` 的判据脚本，必须真有人跑它**（2026-10-22 新增）。

## 为什么需要

这是本仓**复发 4 次**的病根（见 `.agents\docs\已知陷阱.md`「`--self-test` 只跑自检…
用自检顶掉真判据」与「模块写了、没人调用 = 孤儿」）：

    `--self-test` 的调用点在 `if a.self_test:` 里，而门禁跑它时**不带这个旗标**
    ⇒ 那些自检**从来没执行过**，于是能长期漂移成恒 FAIL 而无人知。

2026-10-22 实测：10 个判据脚本属于这一类，而它们的域说明里都写着"含 N 例自证"。

## 判据（棘轮：只减不增）

对**每个带自检旗标的判据脚本**（扫描面见 `SCAN_DIRS`），下面三选一，否则 **FAIL**：

    C1 门禁域命令**带旗标**跑它     —— `门禁.py::GATES` 里该脚本那一行含 `--self-test` / `--with-self-test`
    C2 收进聚合器 `判据自检.py`      —— 它的 `TARGETS` 登记了该脚本
    C3 显式豁免 `EXEMPT`            —— 必须写理由（例如"自检由另一个域的 EM-06 覆盖"）

    R2 `EXEMPT` 里登记但**脚本已没有自检旗标** ⇒ WARN（可收紧，删掉过期豁免）
    R3 分母：候选 N 个 / C1 a / C2 b / C3 c / 未覆盖 d

## 为什么不是"让每个域都加 --self-test"

那会让该域**只跑自检、不跑真判据**（`if a.self_test: return _self_test()` 是短路）。
分列 10 个「（自检）」域则把约定膨胀成 20 条。所以走 C2 的聚合器（一个域跑全部自检）。

## 用法

    %PY% scripts\v2\质检\自检覆盖.py [--json] [--self-test]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "自检覆盖"
#: 仓根：`ADATA_ROOT` 可覆盖（2026-11-11 加，与 `路径.py` / `共享层边界.py` / `判据自检.py` 同款约定）。
#:
#: 为什么：本判据读的是**仓内文件**（门禁 GATES 表 + 判据自检 TARGETS + 判据脚本面）。
#: 写死 `E:\A-data` ⇒ 在 git worktree（并行缺陷单清理）/ 灾备异路径里跑，读到的是**主仓**的树，
#: 于是「工作树新增的判据登记了没」当场验不了 —— 读数看着 PASS，实际根本没看我的改动（假绿）。
ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")
GATE = ROOT / "scripts" / "v2" / "质检" / "门禁.py"
AGG = ROOT / "scripts" / "v2" / "质检" / "判据自检.py"
#: 判据脚本扫描面（新增判据目录要加在这里 —— 漏加 = 漏检，见已知陷阱「判据的 --path 就是覆盖面」）
SCAN_DIRS = ["scripts/v2/质检", "scripts/v2/策略契约"]

#: 🔴 2026-11-08 加：**目录外的点名脚本**（只收编点名的那一个，不整目录纳入）。
#:
#: 起因：`scripts\v2\沟通台账.py --self-test`（23 例，含「3 条 --dispatch 全部落盘」的负例）
#: **没有任何门禁/聚合器在跑** —— 与「判据腐烂」是同族（写了自检却没人跑 ⇒ 可以长期漂移）。
#: 为什么不把整目录 `scripts/v2` 加进 `SCAN_DIRS`：实测该目录根下**16 个**脚本带 `--self-test`，
#: 按本脚本的三条通道（C1 门禁命令带旗标 / C2 判据自检登记 / C3 豁免）逐个算，
#: **13 个未覆盖**（`CLI注册表` `CLI词表` `_cli` `交付图表` `原始层` `回看` `备份删除窗口` `复盘`
#: `工作区归档` `日志` `缺陷单` `补拉原始层` `沟通台账`）。其中多条其实**由具体域在跑**
#: （例：`复盘.py` 的 self_test 由「复盘域」在主判据路径里无条件调用，静态判据看不见）⇒
#: 整目录纳入会造 13 条假红，正确做法是**逐条核过后点名收编**。本表就是那个名单，按需增长。
SCAN_FILES = ["scripts/v2/沟通台账.py",
              # 2026-11-19（原始层质检孤儿事故）：进程树收尾的唯一实现，自检真起"父→子→孙"。
              # 它在 `scripts\v2\` 根下（不是判据目录），靠本表点名收编；C2 通道 =
              # `判据自检.py` 的 `("进程树收尾", "进程树.py", ["--self-test"])`。
              "scripts/v2/进程树.py"]

#: 豁免表：{脚本文件名: 理由}。**新增条目必须写清"谁在跑它的自检"**，否则不批。
EXEMPT: dict[str, str] = {
    "东财质检.py": "自检 6 例的语义由「落地脚本回归」域 EM-06 覆盖（A6 落后基准口径）；本脚本自检仍可手工跑",
    "契约校验.py": "策略契约域跑的是 --self-test 本体（门禁.py「策略契约」域带旗标执行）",
}

#: **无条件执行**表：{脚本文件名: 证据}——自检函数在**主判据路径**里就被调用（不靠旗标），
#: 所以门禁跑它时自检必然执行（不必再单列域 / 进聚合器）。**理由必须带行号**，便于复核。
UNCONDITIONAL: dict[str, str] = {
    "lake视图路径.py": "self_test() 在 main 里无条件调用（L202 `errs = self_test()`）",
    "备份体检.py": "self_test() 在主路径无条件调用（2026-10-30 复核：`st = self_test(verbose=not a.json)` "
                 "在 argparse 之后**无条件**执行；旧注释『仅 --json 时跳过』已过时）",
    "看板指标库.py": "evaluate() 在默认路径调用 _self_test（L205-206），main 传 self_test=not --no-self-test"
                 "（L224）；门禁「看板指标库」域不带旗标 ⇒ 每次判据都先跑三红一绿自证",
}


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig", errors="replace")


def _selftest_flags(text: str) -> list[str]:
    """自检入口判定：**argparse 选项** 或 **直接查 `sys.argv`** 都算（实测两种写法并存）。

    只要同时满足「有自检函数」+「有自检旗标」就是候选 —— 不看旗标是 argparse 还是手写 `in sys.argv`。
    """
    flags = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None
    if tree is not None:
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and n.func.attr == "add_argument":
                for a in n.args[:1]:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str) \
                            and a.value.startswith("--") and "self-test" in a.value:
                        flags.append(a.value)
    if not flags:                                   # 手写 argv 检查的写法（例：东财质检.py:293）
        for f in ("--self-test", "--with-self-test"):
            if f'"{f}"' in text or f"'{f}'" in text:
                flags.append(f + "（手写 argv）")
    # 自检**入口函数**：只认「本身就叫 self_test / selftest / cmd_self_test」的，
    # 不用宽匹配（否则 `case_XX_selftest()` 这类回归用例函数会把整个文件误算成候选）。
    has_fn = bool(re.search(r"^def\s+(_?self_?test|cmd_self_?test)\s*\(", text, re.M | re.I))
    return sorted(set(flags)) if has_fn else []


def _gate_commands() -> list[tuple[str, str]]:
    """AST 解析 `门禁.py::GATES` ⇒ [(域名, 命令拼接串)]。

    ⚠️ 必须按 **AST 取整条命令**，不能"逐行 grep 脚本名 + 旗标" —— 域元组常跨多行
    （脚本名在一行、`--with-self-test` 在下一行），逐行比对会假红（2026-10-22 实测踩到）。
    """
    out: list[tuple[str, str]] = []
    try:
        tree = ast.parse(_read(GATE))
    except SyntaxError:
        return out
    for n in tree.body:
        if not (isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "GATES" for t in n.targets)):
            continue
        if not isinstance(n.value, ast.List):
            continue
        for elt in n.value.elts:
            if not isinstance(elt, ast.Tuple) or len(elt.elts) < 2:
                continue
            name = elt.elts[0]
            cmd = elt.elts[1]
            name_s = name.value if isinstance(name, ast.Constant) else "?"
            parts: list[str] = []
            if isinstance(cmd, ast.List):
                for c in cmd.elts:
                    if isinstance(c, ast.Constant) and isinstance(c.value, str):
                        parts.append(c.value)
                    else:
                        parts.append(ast.unparse(c))
            out.append((str(name_s), " ".join(parts)))
    return out


def _aggregator_targets() -> set[str]:
    """解析 `判据自检.py::TARGETS` 里的脚本文件名（静态读，不 import）。"""
    try:
        tree = ast.parse(_read(AGG))
    except SyntaxError:
        return set()
    names: set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) \
                and n.target.id == "TARGETS" and isinstance(n.value, ast.List):
            for elt in n.value.elts:
                if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
                    s = elt.elts[1]
                    if isinstance(s, ast.Constant) and isinstance(s.value, str):
                        names.add(s.value)
        elif isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "TARGETS" for t in n.targets) \
                and isinstance(n.value, ast.List):
            for elt in n.value.elts:
                if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
                    s = elt.elts[1]
                    if isinstance(s, ast.Constant) and isinstance(s.value, str):
                        names.add(s.value)
    return names


#: 🔴 2026-11-19 加（Lead 要求）：**自检/夹具写生产状态文件**的静态判据。
#:
#: 为什么要有它：同类事故已经三例 —— ①`原始层质检.py::save_ledger()` 默认写生产账本
#: （自检 `⑧c'` 把 91,084 B 的账本写成 184 B）②同文件 `prune_ledger()` 的 `plan_path` 默认落
#: 生产 `_state\原始层\_prune_plan.json`（每跑一次自检重写一次）③`分钟单位修正_688.py` 的
#: `save_ledger()` 把夹具条目写进生产台账。三例都是"自检体内调了写盘函数、却没把落点换成临时目录"，
#: 光靠人抓必然有第四例 ⇒ 上升成静态判据。
#:
#: 判定口径（三档，只看**自检函数体内**的写盘调用）：
#:   · `kw`   —— 调用带了显式路径参数（`*path=` / `dir=` / `file=` / `dst=` / `target=` / `out=`）；
#:   · `box`  —— 路径实参的根名字是**沙箱变量**（`tmp*` / `temp*` / `sandbox` / `scratch` /
#:               `fixture` / `mkdtemp(...)` 赋值出来的名字，含 `_p22` 这类按本文件约定命名的）；
#:   · `bare` —— 都没有 ⇒ **违规**，按 `文件::函数::调用::实参` 作为稳定键记进基线。
#: 基线棘轮：`SELFTEST_WRITE_BASELINE` 里已有的键放行；**出现新键 ⇒ 判红并点名行号**；
#: 基线里的键消失了 ⇒ 只 WARN（可收紧）。**基线只许变小**（`--write-baseline` 遇到新键直接拒写）。
SELFTEST_WRITE_BASELINE = ROOT / ".agents" / "docs" / "自检写盘基线.json"
#: 写盘调用（Lead 点名的六个 + 同族扩展：删数据/改名同样能破坏生产状态文件）
WRITE_CALLS = {"save_ledger", "prune_ledger", "write_text", "write_bytes", "to_parquet",
               "to_csv", "savefig", "dump", "unlink", "rmtree", "copy", "copy2", "move"}
_PATH_KW = re.compile(r"(^|_)(path|paths|dir|file|fn|dst|target|out|dest)$", re.I)
_BOX_NAME = re.compile(r"(?i)(tmp|temp|scratch|sandbox|sbx|fixture|fx|mkdtemp|_p\d+$)")
_SELFTEST_FN = re.compile(r"^_?(self_?test|cmd_self_?test)$", re.I)

#: C5 基线的**逐条理由**（键 = 文件::函数::调用::实参）。`--write-baseline` 只给写了理由的条目建档：
#: 没理由就拒写 —— 否则"豁免"会变成"谁都能往基线里塞"。
#:
#: 每条**必须写两件**（Lead 2026-11-19 要求，只写"历史遗留"不批）：
#:   ① `怎么被沙箱化的` —— 具体机制（哪个变量/环境/参数把它指向临时目录）；
#:   ② `为什么不能沙箱化` —— 为什么**不能**改成显式路径参数/不能在静态层看见。
#: 分档口径：`沙箱-看不见`（静态分析看不见的沙箱机制）/ `故意留在仓内`（该自检的目的就是写仓内文件）。
WRITE_BASELINE_WHY: dict[str, str] = {
    "scripts/v2/复盘.py::self_test::write_text::content,path":
        "沙箱-看不见：① 写盘在嵌套助手 `_gc(msg, path, content)` 里，`path` 由调用方传 "
        "`with tempfile.TemporaryDirectory()` 造的目录；② 为什么不能沙箱化：`_gc` 是通用的"
        "「写文件并回显」小工具，给它加 `path=` 关键字会让**被测行为**（按给定路径落盘）退化成"
        "字面量断言；且静态分析看不到跨函数的实参来源，只能人工核这一条",
    "scripts/v2/日志.py::_self_test::write_text::json,_sweep_state_path":
        "沙箱-看不见：① 落点由 `ADATA_LOG_DIR` 环境变量在运行期解析（模块加载时缓存），自检在"
        "同段开头 `:3992 os.environ['ADATA_LOG_DIR'] = str(_sa)` 指向临时目录、`:4010` 还原；"
        "② 为什么不能沙箱化：**落点由环境变量决定是这套日志系统的既有契约**（生产就是靠它切目录），"
        "改成显式参数会改生产行为；自检只能通过设环境变量沙箱化",
    "scripts/v2/日更机械.py::_selftest::unlink::_k,lock_path":
        "沙箱-看不见：① `lock_path()` 读模块级 `STATE`，自检在那一段把 `STATE, LOCK, QUEUE` "
        "整体换成临时目录（`:5981`，`:5969` 存/末尾还原）；② 为什么不能沙箱化：这三个是**编排器"
        "全局状态**，要「改成参数」就得贯穿几十个步骤函数的签名（爆炸面大、回归风险高），"
        "而「整体替换全局」本来就是这套自检既定的隔离手法",
    "scripts/v2/落地/分钟单位修正_688.py::_self_test::save_ledger::?":
        "沙箱-看不见：① 自检把 `globals()['LEDGER']` 改指 `_bk`（临时目录）后再连写 7 次，"
        "生产台账另有 `⑨`（自检前后 size/mtime 不变）与 `save_ledger()` 写保护双重钉住；"
        "② 为什么不能沙箱化：该脚本的 `save_ledger()` **没有路径参数**（生产落点写死在 `LEDGER`）；"
        "给它加 `path=` 会让自检与生产共用同一条写路径 ⇒ 反而更容易再写穿（本模块两次事故正是"
        "共用路径所致），故宁可「改指全局 + 双指纹断言」",
    # 2026-11-20 删除一条：`业务层重建.py::self_test::rmtree::out,shutil`。
    # 原理由是「`out` 由 `mkdtemp()` 派生」，**与代码不符**（当时是 `out = ROOT / "工作区" /
    # "_业务层重建自检"` 写进仓内）⇒ 属"豁免理由造假"。已把代码改成真临时目录
    # （`Path(tempfile.mkdtemp(prefix="biz_rebuild_selftest_"))`），基线随之缩小；
    # 若将来有人把它改回 `ROOT/...`，"改回必红"的回归会当场点名（C5 棘轮，基线外新键 ⇒ FAIL）。
    "scripts/v2/质检/业务层重建.py::self_test::write_text::json,per,root":
        "沙箱-看不见：① `root` 是嵌套助手参数（场景临时根，`tempfile.mkdtemp()` 派生）；"
        "② 为什么不能沙箱化：同上 —— 场景根必须由被测流程自己传下来，写成字面量就把被测参数变成常量",
    "scripts/v2/质检/共享层边界.py::_self_test::unlink::bad":
        "沙箱-看不见：① `bad` 是临时目录里造出来的**坏语法**文件（`with tempfile.TemporaryDirectory()`），"
        "自检要验证解析器对坏文件的态度；② 为什么不能沙箱化：文件名必须由「坏内容」场景决定，"
        "加 `path=` 只是把同一路径换个位置传，且在静态层同样看不见（变量间接）",
    "scripts/v2/质检/日志质检.py::self_test::write_text::json,_seal_rows,_seal_rows":
        "沙箱-看不见：① `_seal_rows` 是临时日志段文件列表（`ADATA_LOG_DIR` 在自检里指向临时目录）；"
        "② 为什么不能沙箱化：段文件路径由日志系统按时间桶命名（生产契约），自检只能改根目录、"
        "不能改命名规则；加参数等于把命名规则也参数化，偏离被测行为",
    "scripts/v2/远端实盘.py::cmd_selftest::write_text::marker":
        "**故意留在仓内**：① 本自检的目的就是造一个「**仓内未提交文件**」，验证 `dirty_paths()` "
        "看得见它、而 `export_build_context()` 不许把它带进镜像；② 为什么不能沙箱化：挪进 "
        "`_state/tmp`（gitignore）会让「未提交文件」这条不变量**自动成立**、自检失去意义 —— "
        "这不是历史遗留，而是**必须写在仓内**才能被测；`finally` 必删，被强杀只留 37 B 的 "
        "`apps/live_crypto/_selftest_ctx_marker.py`（git 可见、一眼能发现）",
    "scripts/v2/远端实盘.py::cmd_selftest::unlink::marker":
        "**故意留在仓内**：① 同上，`finally: marker.unlink(missing_ok=True)` 的清理那一步；"
        "② 为什么不能沙箱化：被测对象就是这个仓内 marker，清理它必须指向同一个路径",
}


def _arg_roots(node) -> list[str]:
    """取实参表达式里出现的**所有**名字（`_p22 / "a.json"` ⇒ `_p22`；`open(p, "w")` ⇒ `open,p`）。

    为什么要挖到里面：`json.dump(doc, open(os.path.join(tmp2, "a.json"), "w"))` 的路径藏在
    内层表达式里 —— 只看最外层会把它误判成"裸落点"（假红，2026-11-19 自检 ⑫ 当场抓到）。
    """
    out: list[str] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Name):
            out.append(cur.id)
        elif isinstance(cur, ast.Attribute):
            stack.append(cur.value)
        elif isinstance(cur, ast.BinOp):
            stack.extend([cur.left, cur.right])
        elif isinstance(cur, ast.Subscript):
            stack.extend([cur.value, cur.slice])
        elif isinstance(cur, ast.Call):
            stack.append(cur.func)
            stack.extend(cur.args)
            stack.extend(k.value for k in cur.keywords)
        elif isinstance(cur, ast.JoinedStr):
            stack.extend(cur.values)
        elif isinstance(cur, ast.FormattedValue):
            stack.append(cur.value)
    return out


def _sandbox_names(fn: ast.AST) -> set[str]:
    """自检函数体内的**沙箱变量**：由 `tempfile.*` 或其它沙箱变量派生出来的名字（不动点迭代）。

    为什么要迭代：真实写法是
        `_td = tempfile.mkdtemp()` → `_bad = Path(_td)/"bad.json"` → `_bad.write_text(...)`
    只扫一层只能认出 `_td`，`_bad` 会被误判成"裸落点"（2026-11-19 实测 30+ 条假红都栽在这）。
    """
    box: set[str] = set()
    assigns: list[tuple[list[str], str]] = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            src = ast.dump(n.value) if n.value is not None else ""
            hot = bool(re.search(r"mkdtemp|TemporaryDirectory|NamedTemporary|tmp|temp|sandbox"
                                 r"|scratch|fixture", src, re.I))
            tgts = [nn.id for t in n.targets for nn in ast.walk(t) if isinstance(nn, ast.Name)]
            names = [nn.id for nn in ast.walk(n.value) if isinstance(nn, ast.Name)] \
                if n.value is not None else []
            for t in tgts:
                if hot or _BOX_NAME.search(t):
                    box.add(t)
            assigns.append((tgts, " ".join(names)))
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            # 循环变量跟着**被遍历的目录**走：`for p in tmp.glob("*")` ⇒ p 是沙箱里的文件
            it = n.iter
            src = " ".join(nn.id for nn in ast.walk(it) if isinstance(nn, ast.Name))
            tgts = [nn.id for nn in ast.walk(n.target) if isinstance(nn, ast.Name)]
            assigns.append((tgts, src))
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for it in n.items:
                # 🔴 上下文里出现 tempfile/TemporaryDirectory/mkdtemp/tmp 就一律算沙箱 ——
                #    别只看变量名：真实写法是 `with tempfile.TemporaryDirectory() as td:
                #    run = Path(td)/"run"`，`td` 这名字本身不含 tmp（2026-11-19 实测：只按名字
                #    判 ⇒ 32 条假红全栽在这里）。
                src = ast.dump(it.context_expr) if it.context_expr is not None else ""
                hot = bool(re.search(r"tempfile|TemporaryDirectory|mkdtemp|tmp|temp|sandbox"
                                     r"|scratch|fixture", src, re.I))
                t = it.optional_vars
                for nn in ast.walk(t) if t is not None else []:
                    if isinstance(nn, ast.Name) and (hot or _BOX_NAME.search(nn.id)):
                        box.add(nn.id)
    for _ in range(6):                                  # 不动点：派生变量跟着沙箱走
        grew = False
        for tgts, src in assigns:
            if any(s in box for s in src.split()):
                for t in tgts:
                    if t not in box:
                        box.add(t)
                        grew = True
        if not grew:
            break
    return box


def _selftest_writes(path: Path, rel: str) -> list[dict]:
    """扫一个文件：返回自检函数体里**没换落点**的写盘调用（三档判定见 `WRITE_CALLS` 上方注释）。"""
    try:
        tree = ast.parse(_read(path))
    except SyntaxError:
        return []
    out: list[dict] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not _SELFTEST_FN.match(fn.name):
            continue
        box = _sandbox_names(fn)
        for call in ast.walk(fn):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name not in WRITE_CALLS:
                continue
            # `copy`/`copy2`/`move` 只有 `shutil.*` / `os.*` 才是文件操作 ——
            # `df.copy()`（pandas）在自检里遍地都是（2026-11-19 实测 4 条假红）。
            if name in {"copy", "copy2", "move"}:
                recv = _arg_roots(f.value) if isinstance(f, ast.Attribute) else []
                if not (set(recv) & {"shutil", "os"}):
                    continue
            # open(..., "w") 只在写模式算
            if name == "open" or (isinstance(f, ast.Name) and f.id == "open"):
                mode = ""
                if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
                    mode = str(call.args[1].value or "")
                if "w" not in mode and "a" not in mode and "+" not in mode:
                    continue
            kws = [k.arg or "" for k in call.keywords]
            if any(_PATH_KW.match(k) for k in kws):
                continue                                    # 档 1：显式路径参数
            roots: list[str] = []
            for a in call.args:                             # 位置实参（含内层表达式）
                roots += _arg_roots(a)
            for k in call.keywords:
                roots += _arg_roots(k.value)
            if isinstance(f, ast.Attribute):                # `LEDGER.write_text(...)` 的落点是"接收者"
                roots += _arg_roots(f.value)
            if any(r and (r in box or _BOX_NAME.search(r)) for r in roots):
                continue                                    # 档 2：沙箱变量
            arg = ",".join(roots[:3]) if roots else "?"
            out.append({"rel": rel, "line": call.lineno, "func": fn.name,
                        "callee": name, "arg": arg,
                        "key": f"{rel}::{fn.name}::{name}::{arg}"})
    return out


def scan_selftest_writes() -> dict:
    """全仓扫（`scripts/v2` 递归 + `SCAN_FILES` 点名），并与基线比对。"""
    hits: list[dict] = []
    seen: set[str] = set()
    files = 0
    for p in sorted((ROOT / "scripts" / "v2").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        files += 1
        for h in _selftest_writes(p, rel):
            hits.append(h)
            seen.add(h["key"])
    base: dict = {}
    try:
        if SELFTEST_WRITE_BASELINE.is_file():
            base = json.loads(SELFTEST_WRITE_BASELINE.read_text(encoding="utf-8")).get("hits") or {}
    except Exception:                                              # noqa: BLE001
        base = {}
    new = [h for h in hits if h["key"] not in base]
    gone = sorted(k for k in base if k not in seen)
    return {"files": files, "hits": hits, "new": new, "gone": gone,
            "baseline": base, "baseline_path": str(SELFTEST_WRITE_BASELINE),
            "baseline_exists": bool(base)}


def collect() -> dict:
    """采集事实（不做判读）。"""
    cands: list[dict] = []
    for d in SCAN_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in sorted(base.glob("*.py")):
            flags = _selftest_flags(_read(p))
            if flags:
                cands.append({"rel": str(p.relative_to(ROOT)), "name": p.name, "flags": flags})
    # 目录外的点名脚本（SCAN_FILES）：找不到文件**不静默跳过** —— 名单留着、文件没了
    # 等于"判据被删却没人发现"，这条由 R3「点名脚本不存在」显式报出来。
    for rel in SCAN_FILES:
        p = ROOT / rel
        if not p.is_file():
            cands.append({"rel": rel, "name": p.name, "flags": [], "missing": True})
            continue
        flags = _selftest_flags(_read(p))
        if flags:
            cands.append({"rel": rel, "name": p.name, "flags": flags})
    return {"candidates": cands, "gate_commands": _gate_commands(),
            "aggregator": sorted(_aggregator_targets()),
            "std_writes": scan_selftest_writes()}


def judge(facts: dict, exempt: dict[str, str] | None = None) -> dict:
    """判读（纯函数）：C1/C2/C3 三选一。"""
    exempt = EXEMPT if exempt is None else exempt
    gcmds = facts.get("gate_commands", [])
    agg = set(facts.get("aggregator", []))
    fails: list[str] = []
    warns: list[str] = []
    n_c1 = n_c2 = n_c3 = n_c4 = 0
    uncovered: list[str] = []
    missing: list[str] = []
    for c in facts.get("candidates", []):
        if c.get("missing"):                    # SCAN_FILES 点名了但文件没了 ⇒ 不许静默跳过
            missing.append(c["rel"])
            fails.append(f"{c['rel']}：`SCAN_FILES` 点名的脚本**不存在** ⇒ 判据被删/被挪却没人知道"
                         "（改路径就同步改名单；真要删判据就把名单一行也删掉并在交付里说明）")
            continue
        if any(c["name"] in cmd and ("--self-test" in cmd or "--with-self-test" in cmd)
               for _d, cmd in gcmds):
            n_c1 += 1
            continue
        if c["name"] in agg:
            n_c2 += 1
            continue
        if c["name"] in exempt:
            n_c3 += 1
            continue
        if c["name"] in UNCONDITIONAL:
            n_c4 += 1
            continue
        uncovered.append(c["name"])
    for name in uncovered:
        fails.append(f"{name}：有自检旗标，但门禁/聚合器/豁免三处都没有它 ⇒ 它的自检**从不执行**")
    cand_names = {c["name"] for c in facts.get("candidates", [])}
    stale = [k for k in exempt if k not in cand_names]
    if stale:
        warns.append(f"EXEMPT 里 {len(stale)} 条已没有自检旗标（可收紧删除）：{stale[:5]}")

    # ── C5：自检函数体里**没换落点**的写盘调用（2026-11-19 第三例事故后加，Lead 点名要的静态判据）
    sw = facts.get("std_writes") or {}
    for h in (sw.get("new") or []):
        fails.append(f"{h['rel']}:{h['line']} 自检函数 {h['func']}() 调了 {h['callee']}({h['arg']}) "
                     f"但**没换落点**（既没有 `*path=`/`dir=` 这类显式参数，实参也不是沙箱变量）"
                     f"⇒ 跑一次 `--self-test` 就会写**生产**状态文件（同类事故已三例："
                     f"缺口账本写成 184 B / 生产 prune 计划被重写 / 688 台账被夹具覆盖）")
    if (sw.get("gone") or []):
        warns.append(f"自检写盘基线里 {len(sw['gone'])} 条已消失（可收紧）：{sw['gone'][:3]}")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_candidates": len(facts.get("candidates", [])),
            "c1": n_c1, "c2": n_c2, "c3": n_c3, "c4": n_c4,
            "uncovered": uncovered, "missing": missing,
            "std_writes": {"n_files": sw.get("files", 0),
                           "n_hits": len(sw.get("hits") or []),
                           "n_new": len(sw.get("new") or []),
                           "n_gone": len(sw.get("gone") or []),
                           "baseline_exists": sw.get("baseline_exists", False),
                           "baseline_path": sw.get("baseline_path", "")}}


def _self_test() -> int:
    """判据自证：**9 例**（①~⑦ 纯函数喂合成事实；⑧⑨ 读真仓，只读 ast/文件）。

    ⑧⑨ 是 2026-11-06「治理三件·件1」加的可证伪回归：`交付口径体检.py` 曾经有 `--self-test`
    却没人跑；光"这次补进聚合器"不算修好，**必须钉住"删掉登记 ⇒ 判据红"**，否则下一轮
    重构会把它悄悄删回去而没人知道（本文件存在的理由）。
    """
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    cand = lambda n: {"rel": f"scripts/v2/质检/{n}", "name": n, "flags": ["--self-test"]}  # noqa: E731
    base = {"gate_commands": [], "aggregator": []}

    j = judge({**base, "candidates": [cand("a.py")],
               "gate_commands": [("x", "E:/A-data/scripts/v2/质检/a.py --self-test")]}, {})
    chk("① C1：门禁域带旗标跑它 ⇒ 不进未覆盖", j["verdict"] == "PASS" and j["c1"] == 1, str(j["c1"]))

    j = judge({**base, "candidates": [cand("b.py")], "aggregator": ["b.py"]}, {})
    chk("② C2：收进聚合器 TARGETS ⇒ 通过", j["verdict"] == "PASS" and j["c2"] == 1, str(j["c2"]))

    j = judge({**base, "candidates": [cand("c.py")]}, {})
    chk("③ 三处都没有 ⇒ FAIL 且点名", j["verdict"] == "FAIL" and "c.py" in j["fails"][0], j["fails"][:1])

    j = judge({**base, "candidates": [cand("d.py")]}, {"d.py": "由别的域覆盖"})
    chk("④ C3：豁免带理由 ⇒ 通过", j["verdict"] == "PASS" and j["c3"] == 1, str(j["c3"]))

    j = judge({**base, "candidates": [cand("e.py")],
               "gate_commands": [("x", "e.py --with-self-test")]}, {})
    chk("⑤ `--with-self-test` 也算覆盖（模块级引用顺序那套做法）", j["verdict"] == "PASS", j["verdict"])

    j = judge({**base}, {"gone.py": "旧豁免"})
    chk("⑥ 豁免指向已消失的脚本 ⇒ 只 WARN（可收紧，不误红）",
        j["verdict"] == "WARN" and not j["fails"], j["warns"][:1])

    j = judge({**base, "candidates": [cand("f.py"), cand("g.py")],
               "aggregator": ["f.py"]}, {})
    chk("⑦ 分母：候选 2 / C2 1 / 未覆盖 1",
        j["n_candidates"] == 2 and j["c2"] == 1 and j["uncovered"] == ["g.py"],
        f"{j['n_candidates']}/{j['c2']}/{j['uncovered']}")

    # ── ⑧⑨ 真仓回归（2026-11-06 治理三件·件1）────────────────────────────────────
    # 事故形态：`交付口径体检.py`（判 A2 频率迁移口径 + A3 交付必含「总收益/月度热力图」）
    # 带了 `--self-test`，但门禁/聚合器/豁免**三处都没有它** ⇒ 自检从不执行，而它判的正是
    # 老板连问两次的交付要素。修法 = 登记进 `判据自检.py::TARGETS`（C2）；下面两例把它钉死：
    #   ⑧ **正向**：真仓聚合器必须登记它 —— **把 TARGETS 里那一行删掉，本例立刻变红**（要求的可证伪回归）；
    #   ⑨ **反向**：拿掉这条登记后，判据必须**真的**红并点名（证明覆盖不是被 C1 门禁 / EXEMPT /
    #      UNCONDITIONAL 掩掉的假绿）。若哪天它改由别处覆盖 ⇒ 本例自动改判"不适用"（不误红）。
    _NAME = "交付口径体检.py"
    facts_real = collect()
    agg_real = list(facts_real.get("aggregator") or [])
    chk(f"⑧ 真仓回归：`判据自检.py::TARGETS` 必须登记 {_NAME}（删掉该行 ⇒ 本例红）",
        _NAME in agg_real, f"聚合器共 {len(agg_real)} 条")
    covered_elsewhere = (
        _NAME in EXEMPT or _NAME in UNCONDITIONAL
        or any(_NAME in cmd and ("--self-test" in cmd or "--with-self-test" in cmd)
               for _d, cmd in facts_real.get("gate_commands", [])))
    j = judge({**facts_real, "aggregator": [x for x in agg_real if x != _NAME]})
    if covered_elsewhere:
        chk(f"⑨ 证伪：{_NAME} 已由门禁/豁免覆盖 ⇒ 拿掉聚合器条目不再判红（本例不适用）",
            j["verdict"] != "FAIL", j["verdict"])
    else:
        chk(f"⑨ 证伪：拿掉聚合器条目 ⇒ 判据必须红并点名 {_NAME}（不许被别处掩成假绿）",
            j["verdict"] == "FAIL" and any(_NAME in x for x in j["fails"]),
            (j["verdict"], j["fails"][:1]))

    # ── ⑩⑪ SCAN_FILES（点名收编，2026-11-08）──────────────────────────────────────
    # 事故形态：`scripts\v2\沟通台账.py --self-test`（23 例，含「3 条 --dispatch 全部落盘」）
    # **没有任何门禁/聚合器在跑** —— 与 ⑧⑨ 同族（写了自检却永不执行）。修法 = ①点名收编进
    # `SCAN_FILES` ②登记聚合器 `TARGETS`。下面两例把"名单生效"与"名单漂了会红"钉死：
    #   ⑩ 反向：名单点名的脚本不存在 ⇒ 必须红并点名（删判据/改路径却不改名单 = 静默失明）；
    #   ⑪ 正向：真仓扫描结果里**必须**出现 `scripts/v2/沟通台账.py`（证明 SCAN_FILES 真生效，
    #      不是"名单写了但 collect() 没读"—— 那是最典型的假绿形态）。
    _NAME2 = "沟通台账.py"
    j = judge({**base, "candidates": [{"rel": "scripts/v2/沟通台账.py", "name": _NAME2,
                                       "flags": [], "missing": True}]}, {})
    chk("⑩ 名单点名的脚本不存在 ⇒ 判红且点名（不许静默跳过）",
        j["verdict"] == "FAIL" and any("沟通台账.py" in x for x in j["fails"]),
        (j["verdict"], j["fails"][:1]))
    _rels = [c.get("rel") for c in facts_real.get("candidates") or []]
    chk("⑪ 真仓回归：`SCAN_FILES` 生效 ⇒ 扫描结果里有 scripts/v2/沟通台账.py",
        "scripts/v2/沟通台账.py" in _rels, str(_rels[-3:]))
    chk("⑪b 真仓回归：沟通台账.py 已被判为「已覆盖」（C2 聚合器），不许出现在 uncovered",
        _NAME2 not in (judge(facts_real).get("uncovered") or []),
        str(judge(facts_real).get("uncovered")[:3]))

    # ── ⑫⑬ C5 静态判据：自检写盘落点（2026-11-19 第三例事故后加）─────────────────
    # 事故形态（三例）：自检函数体里调写盘函数却没换落点 ⇒ 跑一次自检就把**生产**状态文件
    # 写成夹具内容。⑫ 钉住三档判定的分界（显式 `path=` / 沙箱变量 / 裸落点），
    # ⑬ 钉住棘轮（基线外新键 ⇒ 判红；基线键消失 ⇒ 只 WARN）。
    import tempfile as _tf
    with _tf.TemporaryDirectory(prefix="stcov_write_") as _td:
        _p = Path(_td) / "sample.py"
        _p.write_text(
            "def _self_test():\n"
            "    LEDGER.write_text('x')\n"                     # 裸落点 ⇒ 违规
            "    save_ledger(doc, path=tmp)\n"                   # 显式 path= ⇒ 放行
            "    tmp2 = tempfile.mkdtemp()\n"
            "    json.dump(doc, open(os.path.join(tmp2, 'a.json'), 'w'))\n"   # 沙箱 ⇒ 放行
            "    open('E:/x.json').close()\n",                   # 只读模式 ⇒ 不算
            encoding="utf-8")
        _hits = _selftest_writes(_p, "sample.py")
        chk("⑫ C5 三档判定：`LEDGER.write_text(...)` 判违规；`path=` / 沙箱变量 / 只读 open 放行",
            len(_hits) == 1 and _hits[0]["callee"] == "write_text" and _hits[0]["arg"] == "LEDGER",
            [(h["callee"], h["arg"]) for h in _hits])
    _h = {"rel": "x.py", "line": 3, "func": "_self_test", "callee": "save_ledger",
          "arg": "LEDGER", "key": "x.py::_self_test::save_ledger::LEDGER"}
    j = judge({**base, "std_writes": {"new": [_h], "gone": []}}, {})
    chk("⑬ C5 棘轮：基线外的新违规 ⇒ 判红并点名行号",
        j["verdict"] == "FAIL" and any("x.py:3" in x for x in j["fails"]), j["fails"][:1])
    j = judge({**base, "std_writes": {"new": [], "gone": ["old.py::_self_test::dump::f"]}}, {})
    chk("⑬b C5 棘轮：基线键消失 ⇒ 只 WARN（可收紧，不误红）",
        j["verdict"] == "WARN" and not j["fails"], j["warns"][:1])

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（12 例）")
    ap.add_argument("--with-self-test", action="store_true",
                    help="先跑 12 例自检，再跑真判据（同 `模块级引用顺序检查.py` 的做法）")
    ap.add_argument("--write-baseline", action="store_true",
                    help="重写 C5 自检写盘基线（**只许变小**：出现基线外的新违规会拒写）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()
    if a.with_self_test:
        _rc_st = _self_test()
        if _rc_st:
            return _rc_st
    if a.write_baseline:
        sw = scan_selftest_writes()
        _no_reason = [h for h in sw["new"] if h["key"] not in WRITE_BASELINE_WHY]
        if _no_reason:
            print(f"✗ 拒绝重写基线：{len(_no_reason)} 条**没写理由**（`WRITE_BASELINE_WHY`）⇒ "
                  "先修掉，或补一条说明它是怎么被沙箱化的：")
            for h in _no_reason[:20]:
                print(f"    - {h['rel']}:{h['line']} {h['func']}() → {h['callee']}({h['arg']})")
            return 1
        doc = {"generated_at": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "note": "自检函数体里**没换落点**的写盘调用（C5）。只许变小：新增违规必须先修，"
                       "不许往这里加。键 = 文件::函数::调用::实参；每条都带 `why`（怎么被沙箱化的）。",
               "hits": {h["key"]: {"rel": h["rel"], "line": h["line"], "func": h["func"],
                                   "callee": h["callee"], "arg": h["arg"],
                                   "why": WRITE_BASELINE_WHY.get(h["key"], "")}
                        for h in sw["hits"]}}
        SELFTEST_WRITE_BASELINE.parent.mkdir(parents=True, exist_ok=True)
        SELFTEST_WRITE_BASELINE.write_text(
            json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"✓ 已重写基线：{SELFTEST_WRITE_BASELINE}（{len(sw['hits'])} 条；"
              f"消失 {len(sw['gone'])} 条）")
        return 0

    facts = collect()
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND, "data": res}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 判据脚本里**带自检旗标**的 {res['n_candidates']} 个："
          f"门禁带旗标 {res['c1']} · 聚合器 {res['c2']} · 豁免 {res['c3']} · 无条件 {res['c4']} · "
          f"**未覆盖 {len(res['uncovered'])}**")
    _sw = res.get("std_writes") or {}
    print(f"[{COMMAND}] C5 自检写盘落点：扫 {_sw.get('n_files', 0)} 个文件、命中 "
          f"{_sw.get('n_hits', 0)} 处、**基线外新违规 {_sw.get('n_new', 0)}**、"
          f"基线已消失 {_sw.get('n_gone', 0)}（基线 {_sw.get('baseline_path')}）")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["fails"]:
        print("  处置：① 最省事 = 加进 `判据自检.py::TARGETS`（一个域跑全部自检）；"
              "② 或在该域命令行加 `--with-self-test`（跑完自检再跑真判据）；"
              "③ 明确由别处覆盖 ⇒ 登记 `EXEMPT` 并写清是谁在跑")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
