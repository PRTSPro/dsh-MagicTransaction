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
SCAN_FILES = ["scripts/v2/沟通台账.py"]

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
            "aggregator": sorted(_aggregator_targets())}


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
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_candidates": len(facts.get("candidates", [])),
            "c1": n_c1, "c2": n_c2, "c3": n_c3, "c4": n_c4,
            "uncovered": uncovered, "missing": missing}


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
    ap.add_argument("--self-test", action="store_true", help="判据自证（9 例）")
    ap.add_argument("--with-self-test", action="store_true",
                    help="先跑 9 例自检，再跑真判据（同 `模块级引用顺序检查.py` 的做法）")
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

    facts = collect()
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND, "data": res}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 判据脚本里**带自检旗标**的 {res['n_candidates']} 个："
          f"门禁带旗标 {res['c1']} · 聚合器 {res['c2']} · 豁免 {res['c3']} · 无条件 {res['c4']} · "
          f"**未覆盖 {len(res['uncovered'])}**")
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
