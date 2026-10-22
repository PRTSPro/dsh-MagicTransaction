# -*- coding: utf-8 -*-
r"""陷阱台账：`已知陷阱.md` 的每条都必须**登记状态、载体、判据指针与复核日**（2026-10-22 新增）。

## 为什么需要（老板 2026-10-22 原话："有的已经过时、过期，有的确实存在"）

台账当时是**散文**：2,351 行 / 230 条里只有 **22 条**带"已修"字样、**3 条**带"未修"、
**0 条**有过期机制。于是读的人分不清"还活着"和"早修了"，写的人也不需要交代。

本轮已经做了两件治标的事（删掉 264 行陈旧副本、纠错 8 条），但**根治要靠字段化**：
每条必须能机器回答四件事 —— **什么状态 / 载体在哪 / 判据是谁 / 什么时候该复核**。

## 做法（为什么是 sidecar 而不是往文档里塞标记）

往 230 条里各插一行 `<!-- 台账: … -->` 会让刚减量 11% 的文档重新膨胀，而且**改文档的人不会记得改标记**。
所以索引放 **`.agents\docs\陷阱台账.json`**（sidecar），文档仍是人读正文；两边靠**条目键**
（标题前 40 字的 sha256[:12]）对齐。

## 判据

    R1 文档里有、索引里**没有** ⇒ **FAIL**（新陷阱必须登记；跑 `--write-index` 即可刷新）
    R2 `status` 不在允许集（LIVE/FIXED/KNOW/STALE/HARNESS/UNVERIFIED）⇒ FAIL
    R3 `status=FIXED` 时 `judge` 必须非空，且**能解析**（门禁域名在册，或 `文件::用例` 的文件存在）⇒ FAIL
    R4 `review_due` 早于今天 ⇒ **WARN**（"过期"从此看得见；谁认领谁复核，或把它降级/删除）
    R5 索引里有、文档里没有（条目被删/标题被改）⇒ WARN（提示重跑 `--write-index`）
    R6 分母：条目 N / 已登记 M / 各状态计数

⚠️ **不判**"状态写得对不对"（那需要人/模型判断）—— 判据只保证**四件事都填了且指针能解析**，
外加**过期会被看见**。这是能把"台账腐烂"变成可判事实的最小充分集。

## 用法

    %PY% scripts\v2\质检\陷阱台账.py                     # 判据（门禁用）
    %PY% scripts\v2\质检\陷阱台账.py --write-index        # 按当前文档刷新索引（新增条目落 UNVERIFIED）
    %PY% scripts\v2\质检\陷阱台账.py --self-test          # 7 例自证
    %PY% scripts\v2\质检\陷阱台账.py --json

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "陷阱台账"
ROOT = Path(r"E:\A-data")
DOC = ROOT / ".agents" / "docs" / "已知陷阱.md"
# 🔴 索引放 `.agents\docs\`（**受 git 管理**）：`_state\` 被 .gitignore 忽略，
#    放那里的话，一次恢复/新克隆就会让门禁以"245 条全未登记"报红。
INDEX = ROOT / ".agents" / "docs" / "陷阱台账.json"
GATE = ROOT / "scripts" / "v2" / "质检" / "门禁.py"
STATUS_SET = {"LIVE", "FIXED", "KNOW", "STALE", "HARNESS", "UNVERIFIED"}
DEFAULT_REVIEW_DAYS = 120          # 未分类条目的默认复核期（4 个月）


def _key(title: str) -> str:
    norm = re.sub(r"\s+", " ", re.sub(r"[`*_>#]", "", title)).strip()
    return hashlib.sha256(norm[:40].encode("utf-8")).hexdigest()[:12]


def parse_doc(path: Path = DOC) -> list[dict]:
    """抽顶层条目（`- ` 开头）与 `##/###` 节标题；返回 [{key,title,line,kind}]。"""
    out: list[dict] = []
    lines = path.read_text(encoding="utf-8").split("\n")
    for i, ln in enumerate(lines, 1):
        if ln.startswith("- "):
            title = ln[2:].strip()
            kind = "entry"
        elif re.match(r"^#{2,3} ", ln):
            title = ln.lstrip("# ").strip()
            kind = "header"
        else:
            continue
        if not title:
            continue
        out.append({"key": _key(title), "title": title[:110], "line": i, "kind": kind})
    return out


def load_index(path: Path = INDEX) -> dict:
    if not path.exists():
        return {"seeded_at": None, "entries": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return {"seeded_at": None, "entries": {}}


def write_index(doc_entries: list[dict], old: dict | None = None) -> dict:
    old = old or load_index()
    old_entries = old.get("entries") or {}
    entries: dict[str, dict] = {}
    due = (date.today() + timedelta(days=DEFAULT_REVIEW_DAYS)).isoformat()
    added = 0
    for e in doc_entries:
        prev = old_entries.get(e["key"])
        if prev:
            entries[e["key"]] = {**prev, "title": e["title"], "line": e["line"]}
        else:
            added += 1
            entries[e["key"]] = {"title": e["title"], "line": e["line"],
                                 "kind": e["kind"], "status": "UNVERIFIED",
                                 "carrier": None, "judge": None, "review_due": due,
                                 "note": None}
    idx = {"seeded_at": date.today().isoformat(), "entries": entries}
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"added": added, "total": len(entries)}


def _gate_domains() -> set[str]:
    """门禁域名单（ast 读 GATES 的第一个元素），用于校验 `judge` 指针。"""
    import ast                                                     # noqa: PLC0415
    try:
        tree = ast.parse(GATE.read_text(encoding="utf-8-sig"))
    except SyntaxError:
        return set()
    names: set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "GATES" for t in n.targets) \
                and isinstance(n.value, ast.List):
            for elt in n.value.elts:
                if isinstance(elt, ast.Tuple) and elt.elts and isinstance(elt.elts[0], ast.Constant):
                    names.add(str(elt.elts[0].value))
    return names


def judge(doc_entries: list[dict], idx: dict, domains: set[str] | None = None,
          today: date | None = None) -> dict:
    """判读（纯函数）：R1~R6。"""
    domains = _gate_domains() if domains is None else domains
    today = today or date.today()
    entries = idx.get("entries") or {}
    fails: list[str] = []
    warns: list[str] = []
    counts: dict[str, int] = {}
    n_reg = 0
    doc_keys = set()
    for e in doc_entries:
        doc_keys.add(e["key"])
        row = entries.get(e["key"])
        if row is None:
            fails.append(f"R1 L{e['line']} `{e['title'][:40]}` 未登记进台账索引 "
                         f"⇒ 跑 `陷阱台账.py --write-index` 后补 status/judge/review_due")
            continue
        n_reg += 1
        st = str(row.get("status") or "").upper()
        counts[st or "(空)"] = counts.get(st or "(空)", 0) + 1
        if st not in STATUS_SET:
            fails.append(f"R2 `{e['title'][:30]}`：status=`{row.get('status')}` 不在允许集 {sorted(STATUS_SET)}")
        if st == "FIXED":
            jp = (row.get("judge") or "").strip()
            if not jp:
                fails.append(f"R3 `{e['title'][:30]}`：status=FIXED 但没有 `judge` 判据指针")
            elif "::" in jp or "\\" in jp or "/" in jp:
                f = jp.split("::")[0]
                if not (ROOT / f).exists() and not (ROOT / "scripts" / "v2" / "质检" / f).exists():
                    fails.append(f"R3 `{e['title'][:30]}`：judge 指向的文件不存在（{f}）")
            elif jp not in domains:
                fails.append(f"R3 `{e['title'][:30]}`：judge=`{jp}` 既不是门禁域名也不是文件指针")
        due = (row.get("review_due") or "")[:10]
        try:
            if due and date.fromisoformat(due) < today:
                warns.append(f"R4 `{e['title'][:26]}` 复核日已过（{due}，status={st}）"
                             f"⇒ 复核后改 status/review_due，或降级/删除")
        except ValueError:
            fails.append(f"R4 `{e['title'][:30]}`：review_due=`{due}` 不是 ISO 日期")
    stale = [k for k in entries if k not in doc_keys]
    if stale:
        warns.append(f"R5 索引里 {len(stale)} 条在文档中已找不到（条目被删或标题被改）"
                     f"⇒ 重跑 `--write-index` 收口")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_doc": len(doc_entries), "n_registered": n_reg,
            "counts": counts, "n_stale_rows": len(stale)}


def _self_test() -> int:
    """判据自证：**7 例**（纯函数喂合成事实）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    def e(k="k1", t="标题"):
        return {"key": k, "title": t, "line": 1, "kind": "entry"}

    def row(**kw):
        base = {"title": "标题", "line": 1, "kind": "entry", "status": "KNOW",
                "carrier": "x", "judge": None, "review_due": "2099-01-01", "note": None}
        base.update(kw)
        return base

    dom = {"文本完整性"}
    chk("① 已登记且合规 ⇒ PASS",
        judge([e()], {"entries": {"k1": row()}}, dom)["verdict"] == "PASS", "")
    chk("② 文档有新条目未登记 ⇒ FAIL（棘轮）",
        judge([e("k2", "新条目")], {"entries": {}}, dom)["verdict"] == "FAIL", "")
    chk("③ status 非法 ⇒ FAIL",
        judge([e()], {"entries": {"k1": row(status="TODO")}}, dom)["verdict"] == "FAIL", "")
    chk("④ FIXED 但没 judge 指针 ⇒ FAIL",
        judge([e()], {"entries": {"k1": row(status="FIXED")}}, dom)["verdict"] == "FAIL", "")
    chk("⑤ FIXED + judge=门禁域名 ⇒ PASS",
        judge([e()], {"entries": {"k1": row(status="FIXED", judge="文本完整性")}}, dom)["verdict"] == "PASS", "")
    chk("⑥ FIXED + judge 指向不存在的文件 ⇒ FAIL",
        judge([e()], {"entries": {"k1": row(status="FIXED", judge="scripts/v2/质检/没有这个.py")}},
              dom)["verdict"] == "FAIL", "")
    chk("⑦ 复核日已过 ⇒ WARN（不判红，但要看得见）",
        judge([e()], {"entries": {"k1": row(review_due="2000-01-01")}}, dom)["verdict"] == "WARN", "")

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
    ap.add_argument("--self-test", action="store_true", help="判据自证（7 例）")
    ap.add_argument("--write-index", action="store_true", help="按当前文档刷新索引（新增落 UNVERIFIED）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    doc = parse_doc()
    if a.write_index:
        r = write_index(doc, load_index())
        print(f"索引已刷新：{INDEX}（新增 {r['added']} 条 / 共 {r['total']} 条）")
        return 0

    idx = load_index()
    res = judge(doc, idx)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND, "data": res}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 文档 {res['n_doc']} 条 / 已登记 {res['n_registered']} 条"
          f"（索引：{INDEX}）")
    print(f"  状态分布：{res['counts']}")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["fails"]:
        print("  处置：① 新条目 ⇒ `陷阱台账.py --write-index` 后补 status/carrier/judge/review_due；"
              "② status=FIXED 必须给**能解析**的判据指针（门禁域名或 `文件::用例`）")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
