# -*- coding: utf-8 -*-
r"""必驻层（AGENTS.md）体检 —— 防止"必驻层重新膨胀成第二个 docs"

## 为什么需要这个判据（2026-10-18）
`AGENTS.md` 被注入到**每个会话**（项目级指令），它的每一个字节都是**固定上下文成本**。
它曾涨到 **836 行 / 122 KB**（≈ 每个会话先烧掉十几万字符的预算），而膨胀的机制很朴素：
每轮交付顺手补一句"这次实测/这次踩坑/这次修复"，单条都合理，累积起来就把必驻层变成了
第二个 docs 目录 —— 真正的成本不在写的时候（看不见），在**每次开会话**（没人会去查）。

同一天做了一次彻底瘦身：把"历史演进 / 实测数字 / 逐条案例 / 子命令细节"逐字下沉到
`.agents/docs/`，必驻层只留 **偏好 / 铁律 / 边界 / 指针**（377 行 / 38 KB）。
**但瘦身是一次性动作，膨胀是持续过程** ⇒ 没有判据就一定会复发。本脚本就是那条判据。

## 判据（任一 FAIL ⇒ rc=1）
- **A1 预算**：行数 ≤ `MAX_LINES`、字节 ≤ `MAX_BYTES`（超了就是又胖了）。
- **A2 铁律在场**：一组"不读就会做错事"的锚点句必须字面在场
  （防止瘦身时顺手把铁律删掉 —— 那比膨胀严重得多）。
- **A3 索引无反死链**：`AGENTS.md` 里提到的 `.agents/docs/*.md`、`.agents/skills/*/SKILL.md`
  目标必须**存在**（下沉的前提是指针有效；指针坏了 = 内容彻底失联）。
- **A4 无孤儿承接**：带下沉标记的 docs 必须被 `AGENTS.md` 索引或正文引用到
  （否则就是"搬出来了但没人找得到"—— 2026-10-18 曾出现过这种半成品）。
- **A5 门禁域清单覆盖 GATES**：`.agents/docs/门禁域清单与演进.md` 必须逐字出现
  `门禁.py::GATES` 的**每一个域名**（新增域忘了登记 ⇒ 红；口径见该文档头部）。
- **A6 易漂移写法**（WARN）：出现"第 N 节 / 第 N 域"这类**序号引用** ⇒ 提示改用标签名
  （实测 `md_tools status` 早已改成标签行，旧文案的"第 8 节 crypto"是错的）。
- **A7 超长行**（WARN）：单行 > `MAX_LINE_CHARS` ⇒ 提示（超长行是膨胀前兆，且人读不了）。

## 用法
    python scripts\v2\质检\必驻层体检.py            # 人读
    python scripts\v2\质检\必驻层体检.py --json     # 机器（envelope schema=1）
    python scripts\v2\质检\必驻层体检.py --self-test  # 夹具负例：逐条自证能红（14 例）
退出码：0 全过（WARN 不影响）/ 1 有 FAIL / 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
AGENTS = ROOT / "AGENTS.md"
GATE_PY = ROOT / "scripts" / "v2" / "质检" / "门禁.py"
GATE_DOC = ROOT / ".agents" / "docs" / "门禁域清单与演进.md"

MAX_LINES = 420          # 必驻层行数上限（2026-10-18 瘦身后 377 行，留 ~11% 余量）
MAX_BYTES = 52_000       # 字节上限（瘦身后 38.5 KB）
MAX_LINE_CHARS = 500     # 单行字符上限（WARN）
DOWNMARK = "AGENTS-DOWNMIG"

# A2：不读就会做错事的锚点（**短、稳定、只增不删**；改口径时同步改这里）
ANCHORS: list[tuple[str, str]] = [
    ("投资偏好-毙掉低超额", "收益低的策略直接毙掉"),
    ("合格线-夏普", "夏普 **≥ 1.00**"),
    ("合格线-MDD", "−20.41%"),
    ("合格线-纯alpha", "+12.57%"),
    ("偏好-不放宽护栏", "不放宽任何安全护栏"),   # 2026-11-01 老板授权「合格线数值可演进」后排他改的新锚点：安全护栏仍不许放宽
    ("硬性约定1-人机双接口", "人机双接口"),
    ("硬性约定2-非交互可降级", "非交互可降级"),
    ("硬性约定3-可读性达标", "可读性达标"),
    ("硬性约定4-不确定就查", "不确定就查，不许瞎想"),
    ("硬性约定5-三类红线", "三类红线"),
    ("红线-不许自松绑", "不许由被约束者自己松绑"),
    ("硬约束1-只读查询", "read_only=True"),
    ("硬约束3b-三层架构", "原始层 → 事实层 → DuckLake 业务层"),
    ("硬约束3b-路径单一来源", "路径单一来源"),
    ("硬约束3b-禁写事实层", "禁止直接写事实层"),
    ("硬约束8-内存红线", "85%"),
    ("陷阱-批量写库", "禁用 `executemany`"),
    ("陷阱-dev profile", "dev profile"),
    ("期货-夜盘归属", "夜盘归下一交易日"),
    ("实盘-信号只是建议", "信号=建议、持仓=事实、不自动下单"),
    ("自指-预算判据", "必驻层体检.py"),
]


# ---------------------------------------------------------------- 判据（纯函数，便于自检）
def judge_budget(n_lines: int, n_bytes: int, max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if n_lines > max_lines:
        out.append(("FAIL", f"A1 行数 {n_lines} > 上限 {max_lines}（又胖了 ⇒ 把细节下沉到 .agents\\docs\\ 并留指针）"))
    if n_bytes > max_bytes:
        out.append(("FAIL", f"A1 字节 {n_bytes} > 上限 {max_bytes}（同上）"))
    if not out:
        out.append(("PASS", f"A1 预算内：{n_lines} 行 / {n_bytes} B（<={max_lines} 行 / <={max_bytes} B）"))
    return out


def judge_anchors(text: str, anchors: list[tuple[str, str]] = ANCHORS) -> list[tuple[str, str]]:
    miss = [name for name, pat in anchors if pat not in text]
    if miss:
        return [("FAIL", f"A2 铁律锚点缺失 {len(miss)}/{len(anchors)}：{', '.join(miss)}"
                          "（瘦身不许删铁律；若口径确实改了，同步改本脚本 ANCHORS）")]
    return [("PASS", f"A2 铁律锚点 {len(anchors)}/{len(anchors)} 全在场")]


def extract_refs(text: str) -> set[str]:
    """从 AGENTS.md 抽出需要验存在的仓内引用（只认 .agents/ 下的文档/技能）。"""
    refs: set[str] = set()
    for m in re.finditer(r"\.agents[\\/]docs[\\/]([\w\u4e00-\u9fff\-\.]+\.md)", text):
        refs.add(".agents/docs/" + m.group(1))
    for m in re.finditer(r"\.agents[\\/]skills[\\/]([\w\-]+)[\\/]SKILL\.md", text):
        refs.add(f".agents/skills/{m.group(1)}/SKILL.md")
    return refs


def judge_refs(text: str, root: Path) -> list[tuple[str, str]]:
    refs = extract_refs(text)
    if not refs:
        return [("FAIL", "A3 AGENTS.md 里没有任何 .agents 文档引用（索引被删光了？）")]
    miss = sorted(r for r in refs if not (root / Path(r.replace("/", "\\"))).exists())
    if miss:
        return [("FAIL", f"A3 索引死链 {len(miss)}/{len(refs)}：" + "; ".join(miss))]
    return [("PASS", f"A3 索引无反死链：{len(refs)} 个引用全部存在")]


def judge_orphans(text: str, root: Path, mark: str = DOWNMARK) -> list[tuple[str, str]]:
    """带下沉标记的 docs 必须被 AGENTS.md 引用（索引表或正文），否则 = 孤儿。"""
    docs_dir = root / ".agents" / "docs"
    if not docs_dir.is_dir():
        return [("FAIL", "A4 .agents\\docs 不存在")]
    marked = [p for p in sorted(docs_dir.glob("*.md")) if mark in p.read_text(encoding="utf-8", errors="replace")]
    if not marked:
        return [("PASS", "A4 无下沉承接文档（尚未做下沉，跳过）")]
    orphan = [p.name for p in marked if f".agents/docs/{p.name}" not in text and f".agents\\docs\\{p.name}" not in text]
    if orphan:
        return [("FAIL", f"A4 孤儿承接文档 {len(orphan)} 个（搬出来了但 AGENTS.md 没引用 ⇒ 没人找得到）：" + "; ".join(orphan))]
    return [("PASS", f"A4 下沉承接：{len(marked)} 个文档全部被必驻层引用")]


def load_gate_names(gate_py: Path) -> list[str]:
    """静态解析 门禁.py::GATES 的域名（只认字符串字面量，与 门禁可信度.py 同口径）。"""
    tree = ast.parse(gate_py.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "GATES":
            for el in node.value.elts:
                first = el.elts[0]
                names.append(first.value if isinstance(first, ast.Constant) else "<非字面量>")
    return names


def judge_gate_doc(gate_names: list[str], doc_text: str) -> list[tuple[str, str]]:
    if not gate_names:
        return [("FAIL", "A5 无法从 门禁.py 解析出 GATES 域名")]
    miss = [n for n in gate_names if n not in doc_text]
    if miss:
        return [("FAIL", f"A5 门禁域清单缺 {len(miss)}/{len(gate_names)} 个域（新增域要登记进 "
                          f".agents\\docs\\门禁域清单与演进.md）：" + "; ".join(miss))]
    return [("PASS", f"A5 门禁域清单覆盖 GATES 全部 {len(gate_names)} 个域")]


def judge_drift(text: str) -> list[tuple[str, str]]:
    hits = [ln.strip()[:80] for ln in text.splitlines() if re.search(r"第\s*\d+\s*[节域]", ln)]
    if hits:
        return [("WARN", f"A6 出现 {len(hits)} 处易漂移的序号引用（改用标签名，如 status 的 `crypto` 行）："
                          + " | ".join(hits[:3]))]
    return [("PASS", "A6 无「第 N 节/域」式序号引用")]


def judge_lines(text: str, max_chars: int = MAX_LINE_CHARS) -> list[tuple[str, str]]:
    long = [(i, len(ln)) for i, ln in enumerate(text.splitlines(), 1) if len(ln) > max_chars]
    if long:
        return [("WARN", f"A7 超长行 {len(long)} 处（>={max_chars} 字，建议拆分或下沉）：" +
                          ", ".join(f"L{i}={n}" for i, n in long[:5]))]
    return [("PASS", f"A7 无超长行（<{max_chars} 字）")]


# ---------------------------------------------------------------- 自检（夹具负例）
def self_test() -> int:
    cases: list[tuple[str, list[tuple[str, str]], bool]] = []  # (名, 结果, 是否期望有 FAIL)

    def rec(name: str, res: list[tuple[str, str]], want_fail: bool) -> None:
        has_fail = any(lv == "FAIL" for lv, _ in res)
        cases.append((name, res, has_fail == want_fail))

    rec("A1 超行数判红", judge_budget(MAX_LINES + 1, 100), True)
    rec("A1 超字节判红", judge_budget(10, MAX_BYTES + 1), True)
    rec("A1 预算内判绿", judge_budget(100, 1000), False)
    rec("A2 缺锚点判红", judge_anchors("只有一句话", [("x", "不存在的锚点")]), True)
    rec("A2 锚点齐判绿", judge_anchors("不存在的锚点", [("x", "不存在的锚点")]), False)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".agents" / "docs").mkdir(parents=True)
        (root / ".agents" / "docs" / "存在.md").write_text("x", encoding="utf-8")
        rec("A3 死链判红", judge_refs("见 `.agents/docs/不存在.md`", root), True)
        rec("A3 无死链判绿", judge_refs("见 `.agents/docs/存在.md`", root), False)
        rec("A3 零引用判红", judge_refs("一句引用都没有", root), True)

        # A4：带标记的文档没被引用 ⇒ 孤儿
        (root / ".agents" / "docs" / "孤儿.md").write_text(f"<!-- {DOWNMARK}-T -->\n正文", encoding="utf-8")
        rec("A4 孤儿判红", judge_orphans("没有引用", root), True)
        rec("A4 被引用判绿", judge_orphans("见 `.agents/docs/孤儿.md`", root), False)

    rec("A5 缺域判红", judge_gate_doc(["域A", "域B"], "只有域A"), True)
    rec("A5 全在判绿", judge_gate_doc(["域A", "域B"], "域A 与 域B 都在"), False)
    rec("A6 序号引用判WARN", judge_drift("`md_tools status` 第 8 节 crypto"), False)  # WARN 不算 FAIL
    rec("A7 超长行判WARN", judge_lines("x" * (MAX_LINE_CHARS + 1)), False)

    bad = [n for n, _, ok in cases if not ok]
    print(f"自检：{len(cases) - len(bad)}/{len(cases)} 例通过")
    for n, res, ok in cases:
        print(f"  {'✓' if ok else '✗'} {n}: {res[0][0]} — {res[0][1][:70]}")
    return 0 if not bad else 1


# ---------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser(description="必驻层（AGENTS.md）体检")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="夹具负例自证能红")
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    if not AGENTS.is_file():
        print(f"必驻层不存在：{AGENTS}")
        return 1
    text = AGENTS.read_text(encoding="utf-8")
    n_lines, n_bytes = len(text.splitlines()), len(AGENTS.read_bytes())

    items: list[tuple[str, str]] = []
    items += judge_budget(n_lines, n_bytes)
    items += judge_anchors(text)
    items += judge_refs(text, ROOT)
    items += judge_orphans(text, ROOT)
    if GATE_DOC.is_file() and GATE_PY.is_file():
        items += judge_gate_doc(load_gate_names(GATE_PY), GATE_DOC.read_text(encoding="utf-8", errors="replace"))
    else:
        items.append(("FAIL", f"A5 缺少 {GATE_DOC.name} 或 门禁.py（无法核对域清单）"))
    items += judge_drift(text)
    items += judge_lines(text)

    n_fail = sum(1 for lv, _ in items if lv == "FAIL")
    n_warn = sum(1 for lv, _ in items if lv == "WARN")
    if a.json:
        print(json.dumps({"schema": 1, "gate": "必驻层", "rc": 0 if n_fail == 0 else 1,
                          "summary": {"fail": n_fail, "warn": n_warn, "lines": n_lines, "bytes": n_bytes},
                          "items": [{"id": d.split()[0], "level": lv, "detail": d} for lv, d in items]},
                         ensure_ascii=False, indent=2))
    else:
        print("必驻层体检（AGENTS.md）")
        for lv, d in items:
            print(f"  {'✓' if lv == 'PASS' else ('WARN ' if lv == 'WARN' else '✗ FAIL')} {d}")
        print(f"\n结论：{n_lines} 行 / {n_bytes} B · FAIL {n_fail} · WARN {n_warn} ⇒ "
              f"{'OK' if n_fail == 0 else 'RED'}")
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
