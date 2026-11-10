# -*- coding: utf-8 -*-
r"""加密域文档断言 —— 把「文档说'尚未修'、代码其实早修好了」这类**过期断言**变成能红的判据。

（加密域重构 PLAN §4 **B0b**，2026-11-10）

## 为什么需要它（M2）

`crypto-cli` 的 `references\表结构与引擎口径.md` §15.2 曾是一张「已确认但尚未修的偏差」清单，
7 条里**第 2 / 4 / 5 条早已修好**（逐标的维持保证金档位 / 部分强平 / 下单精度）。
后果不是"文字不雅"，而是**下一轮任何人（含未来的我）照那份清单排期 = 重做已做完的活**
——2026-11-09 那轮建模核实的两个调查队友都栽在这上面（PLAN §4 B0b 的 M2 段）。

`文本完整性` 域抓不到它：它只判**编码 / 控制字符 / 行尾族**三件事，**不判内容过期**。
⇒ 本脚本按 `.agents\docs\加密域数据源与完整性.md` 的「加密域文档断言台账」（```json 块）
**逐条跑 `proof`**，并额外守一条最狠的：**「错句还在 = 红」**。

## 判据（任一 FAIL ⇒ rc=1，且**点名 id**）

- **P1 台账可读**：文档里必须有含 `items` 的 ```json 块；缺 ⇒ 红（判据没有可读的断言表）。
- **P2 每条 `proof` 必须真跑通**：`grep_gte`（片段出现次数 ≥ N）/ `doc_absent`（片段必须已消失）/
  `doc_present`（片段必须在场）/ `cmd_rc0`（命令 rc=0）。proof 指向的文件不存在 ⇒ 红（不许静默跳过）。
- **P3 状态自洽**：`status=fixed(...)` ⇒ 必须给 `claim_fixed`（"改成了什么"）；
  `status=partial` ⇒ 另须给 `claim_remaining`（"还剩什么、归谁"）。空 ⇒ 红。
- **P4 命名规范（PLAN 的 D-11）**：每条 `doc` 必须**含文件名**（`.md`）—— 仓里有**两个 §15.2**
  （技能的偏差台账 vs 本域 doc 的增量窗口缺陷）⇒ 只写 "docs §15.2" 是**不可定位**的引用，判红。
- **P5 错句还在 = 红**：`must_be_gone` 里的片段（如旧文案 `LIQUIDATION_FEE_RATE = 0`）
  在其声明的文件里**逐字 grep**，命中即红并给出 `文件:行号` ——
  这条专门抓"改了台账没改原文"（台账说 fixed、原文还写着旧话）。

## 自证（**恒跑，不靠旗标**；纯临时目录夹具）

| # | 夹具 | 必须 |
|:--|:--|:--|
| A | `proof` 指向不存在的符号 | 红（点名 id） |
| B | `status=fixed` 但 `claim_fixed` 为空 | 红 |
| C | **原文里还留着`must_be_gone`的旧句** | 红（"错句还在"） |
| D | `doc` 只写 "docs §15.2"（无文件名） | 红（D-11） |
| E | 正向控制：断言成立、旧句已消失 | **绿**（防"恒红也算红"） |

本仓复发 4 次的病是「判据写了 `--self-test`，而没人带那个旗标跑」⇒ 这 5 例内建在主路径里，
每次运行都真跑；任一不自证 ⇒ rc=1（判据自己不准，它给的绿也不可信）。

## 用法

    %PY% scripts\v2\质检\加密文档断言.py            # 人读
    %PY% scripts\v2\质检\加密文档断言.py --json     # envelope schema=1

退出码：0 全过 / 1 有红 / 2 bad_args。
成本：约 10 次文件 grep（实测 <0.2s）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from _cli import emit_envelope, guard_argv                            # noqa: E402
# 🔴 路径单一来源（门禁「跨盘一致性」D1：**新文件不许写盘符字面量**）⇒ 用共享层 `路径.py`。
from 路径 import ROOT                                                 # noqa: E402

LEDGER_DOC = ROOT / ".agents" / "docs" / "加密域数据源与完整性.md"
CMD = "加密文档断言"
_KNOWN_FLAGS = ("--json", "--help")

#: 台账段名（文档里那个 ```json 块就在这一节；找不到本节但找到了含 `items` 的 json 块也能用）
LEDGER_SECTION = "加密域文档断言台账"

#: `status` 的三种合法前缀（`fixed(日期)` 带日期，便于复核"什么时候修的"）
STATUS_PREFIXES = ("open", "fixed", "partial")

#: `cmd_rc0` 的单条超时（秒）——判据不许挂住整轮门禁
CMD_TIMEOUT_S = 120.0

#: P4（D-11）的"引用必须可定位"判定式：`doc` 里要出现形如 `xxx.md` / `xxx.rs` / `xxx.py` 的文件名。
_FILE_LIKE = re.compile(r"[\w.\-]+\.(?:md|rs|py)\b")


# ─────────────────────────────────────────────────────────── 台账解析
def parse_ledger(text: str) -> dict:
    """从文档里找出**含 `items`** 的 ```json 块 → dict；找不到 ⇒ `{"error": ...}`（P1 判红）。"""
    blocks = []
    parts = (text or "").split("```json")
    for seg in parts[1:]:
        body = seg.split("```", 1)[0]
        blocks.append(body)
    if not blocks:
        return {"error": "文档里没有 ```json 机器可读块（判据没有可读的断言表）"}
    first_err = ""
    for body in blocks:
        try:
            d = json.loads(body)
        except json.JSONDecodeError as e:
            first_err = first_err or f"json 块解析失败：{e}"
            continue
        if isinstance(d, dict) and "items" in d:
            return d
    return {"error": first_err or "没有找到含 `items` 的 json 块（台账段被改名/删了？）"}


def _count(path: Path, fragment: str) -> int:
    return path.read_text(encoding="utf-8", errors="replace").count(fragment)


def _first_line(path: Path, fragment: str) -> int:
    for i, ln in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if fragment in ln:
            return i
    return 0


def run_proof(proof: dict, root: Path) -> tuple:
    """跑一条 proof → `(ok, 读数说明)`。**任何异常都算不通过**（fail-closed）。"""
    kind = str(proof.get("kind") or "")
    frag = str(proof.get("fragment") or "")
    rel = str(proof.get("path") or "")
    if kind == "cmd_rc0":
        argv = [str(x) for x in (proof.get("argv") or [])]
        if not argv:
            return False, "cmd_rc0 没给 argv"
        try:
            r = subprocess.run(argv, cwd=str(root), capture_output=True,
                               timeout=float(proof.get("timeout_s") or CMD_TIMEOUT_S))
        except (OSError, subprocess.SubprocessError) as e:
            return False, f"cmd 跑不起来：{type(e).__name__}: {e}"
        tail = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        return r.returncode == 0, f"cmd rc={r.returncode}｜{(tail[-1][:100] if tail else '')}"
    if not rel:
        return False, f"{kind} 没给 path"
    p = Path(rel) if Path(rel).is_absolute() else (root / rel)
    if not p.is_file():
        return False, f"proof 指向的文件不存在：{rel}"
    if not frag:
        return False, f"{kind} 没给 fragment"
    n = _count(p, frag)
    if kind == "grep_gte":
        need = int(proof.get("n") or 1)
        return n >= need, f"`{frag}` 出现 {n} 次（要求 ≥{need}）｜{rel}"
    if kind == "doc_absent":
        return n == 0, f"`{frag}` 出现 {n} 次（要求 0）｜{rel}"
    if kind == "doc_present":
        return n >= 1, f"`{frag}` 出现 {n} 次（要求 ≥1）｜{rel}"
    return False, f"未知 proof.kind={kind!r}（只认 grep_gte / doc_absent / doc_present / cmd_rc0）"


def judge(led: dict, root: Path) -> dict:
    """纯函数式判读（夹具喂临时 root）→ `{errors, warns, items, n_ok}`。"""
    errs: list = []
    warns: list = []
    if "error" in led:
        return {"errors": [led["error"]], "warns": warns, "items": [], "n_ok": 0}
    items = led.get("items")
    if not isinstance(items, list) or not items:
        return {"errors": ["台账 `items` 必须是非空列表"], "warns": warns, "items": [], "n_ok": 0}
    seen = set()
    n_ok = 0
    rows = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            errs.append(f"items[{i}] 不是对象")
            continue
        iid = str(it.get("id") or "").strip() or f"items[{i}]"
        if iid in seen:
            errs.append(f"{iid}: id 重复（台账里每个 id 只能出现一次）")
        seen.add(iid)
        doc = str(it.get("doc") or "")
        status = str(it.get("status") or "").strip()
        cf = str(it.get("claim_fixed") or "").strip()
        cr = str(it.get("claim_remaining") or "").strip()
        # P4（D-11）：引用必须带**文件名**（`.md` / `.rs` / `.py` 都行 —— 断言可能落在代码文件上；
        # 不许只写 "docs §15.2" 这种不可定位的引用）
        if not _FILE_LIKE.search(doc):
            errs.append(f"{iid}: `doc`={doc!r} 不含文件名（D-11：仓里有两个 §15.2，"
                        "引用一律写全文件名，如 `docs/xxx.md` / `scripts/xxx.py`）")
        # P3：状态自洽
        if not any(status.startswith(x) for x in STATUS_PREFIXES):
            errs.append(f"{iid}: `status`={status!r} 必须是 {' / '.join(STATUS_PREFIXES)} 之一")
        if status.startswith("fixed") and not cf:
            errs.append(f"{iid}: `status=fixed` 但 `claim_fixed` 为空 —— "
                        "「改成了什么」必须写出来（否则就是「声称修了」）")
        if status.startswith("partial"):
            if not cf:
                errs.append(f"{iid}: `status=partial` 但 `claim_fixed` 为空")
            if not cr:
                errs.append(f"{iid}: `status=partial` 但 `claim_remaining` 为空 —— "
                            f"「还剩什么、归哪批」必须写出来")
        # P2：逐条 proof
        proofs = it.get("proof")
        proofs = proofs if isinstance(proofs, list) else ([proofs] if proofs else [])
        if not proofs:
            errs.append(f"{iid}: 没有 `proof`（断言必须有可执行证据）")
        bad = 0
        detail = []
        for pr in proofs:
            ok, why = run_proof(pr if isinstance(pr, dict) else {}, root)
            detail.append(("✓ " if ok else "✗ ") + why)
            if not ok:
                bad += 1
                errs.append(f"{iid}: proof 不通过 —— {why}")
        if proofs and not bad:
            n_ok += 1
        rows.append({"id": iid, "doc": doc, "status": status,
                     "proof": detail, "ok": bool(proofs) and not bad})
    # P5：错句还在 = 红
    for g in (led.get("must_be_gone") or []):
        if not isinstance(g, dict):
            errs.append("`must_be_gone` 的条目必须是对象")
            continue
        frag = str(g.get("fragment") or "")
        paths = g.get("paths") or []
        if not frag or not isinstance(paths, list) or not paths:
            errs.append(f"`must_be_gone` 条目缺 fragment/paths：{g!r}")
            continue
        for rel in paths:
            p = Path(str(rel)) if Path(str(rel)).is_absolute() else (root / str(rel))
            if not p.is_file():
                errs.append(f"must_be_gone `{frag}` 的路径不存在：{rel}"
                            f"（路径写错 = 这条判据静默失效，必须红）")
                continue
            n = _count(p, frag)
            if n:
                errs.append(f"**错句还在**：`{frag}` 在 {rel}:{_first_line(p, frag)} "
                            f"出现了 {n} 次（必须已消失 —— 台账说修好了，原文还写着旧话）")
    return {"errors": errs, "warns": warns, "items": rows, "n_ok": n_ok}


# ─────────────────────────────────────────────────────────── 自证（恒跑 5 例）
def self_test() -> list:
    """恒跑自证 → `[(标签, OK?, 读数)]`（临时目录夹具，跑完即删；不碰真仓）。"""
    out = []

    def rec(label, ok, detail):
        out.append((label, bool(ok), detail))

    led_ok = {
        "schema": 1,
        "items": [{"id": "X-1", "doc": "docs/真文档.md", "status": "fixed(2026-11-10)",
                   "claim_fixed": "改成新口径",
                   "proof": [{"kind": "grep_gte", "path": "src/真代码.py",
                              "fragment": "def real_symbol", "n": 1},
                             {"kind": "doc_absent", "path": "docs/真文档.md",
                              "fragment": "旧错句"}]}],
        "must_be_gone": [{"fragment": "旧错句", "paths": ["docs/真文档.md"], "why": "自证夹具"}],
    }
    with tempfile.TemporaryDirectory(prefix="doc_assert_") as td:
        root = Path(td)
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "src" / "真代码.py").write_text("def real_symbol():\n    return 1\n", encoding="utf-8")
        (root / "docs" / "真文档.md").write_text("已经改成新口径。\n", encoding="utf-8")

        # E 正向控制：断言成立 + 旧句已消失 ⇒ 必绿
        r = judge(led_ok, root)
        rec("E 正向控制：proof 成立且旧句已消失 ⇒ 判绿", not r["errors"] and r["n_ok"] == 1,
            f"errors={r['errors'][:2]} n_ok={r['n_ok']}")

        # A proof 指向不存在的符号 ⇒ 必红（点名 id）
        bad = json.loads(json.dumps(led_ok))
        bad["items"][0]["proof"][0]["fragment"] = "绝对不存在的符号_zzz"
        r = judge(bad, root)
        rec("A proof 指向不存在的符号 ⇒ 判红并点名 id",
            any(e.startswith("X-1:") and "proof 不通过" in e for e in r["errors"]),
            (r["errors"] or ["<没红>"])[0][:110])

        # B fixed 但 claim_fixed 空 ⇒ 必红
        bad = json.loads(json.dumps(led_ok))
        bad["items"][0]["claim_fixed"] = ""
        r = judge(bad, root)
        rec("B `status=fixed` 但 `claim_fixed` 空 ⇒ 判红",
            any("claim_fixed" in e for e in r["errors"]), (r["errors"] or ["<没红>"])[0][:110])

        # C 错句还在 ⇒ 必红（"改了台账没改原文"）
        (root / "docs" / "真文档.md").write_text("旧错句 还在这里。\n", encoding="utf-8")
        r = judge(led_ok, root)
        rec("C 原文里还留着旧句 ⇒ 判红（错句还在 = 红）",
            any("错句还在" in e for e in r["errors"]), (r["errors"] or ["<没红>"])[0][:110])
        (root / "docs" / "真文档.md").write_text("已经改成新口径。\n", encoding="utf-8")

        # D doc 无文件名（D-11）⇒ 必红
        bad = json.loads(json.dumps(led_ok))
        bad["items"][0]["doc"] = "docs §15.2"
        r = judge(bad, root)
        rec("D `doc` 只写 'docs §15.2'（无文件名）⇒ 判红（D-11）",
            any("D-11" in e for e in r["errors"]), (r["errors"] or ["<没红>"])[0][:110])

        # F partial 缺 claim_remaining ⇒ 必红（P3 的另一半）
        bad = json.loads(json.dumps(led_ok))
        bad["items"][0]["status"] = "partial"
        bad["items"][0]["claim_remaining"] = ""
        r = judge(bad, root)
        rec("F `status=partial` 缺 `claim_remaining` ⇒ 判红",
            any("claim_remaining" in e for e in r["errors"]), (r["errors"] or ["<没红>"])[0][:110])
    return out


# ─────────────────────────────────────────────────────────── 主流程
def main(argv: list) -> int:
    as_json = "--json" in argv
    if LEDGER_DOC.is_file():
        led = parse_ledger(LEDGER_DOC.read_text(encoding="utf-8", errors="replace"))
    else:
        led = {"error": f"台账文档不存在：{LEDGER_DOC}"}
    res = judge(led, ROOT)
    st = self_test()
    st_bad = [x for x in st if not x[1]]

    print(f"{CMD}（加密域文档断言台账 · PLAN §4 B0b）")
    print(f"  台账：{LEDGER_DOC.relative_to(ROOT).as_posix()}｜节「{LEDGER_SECTION}」")
    if "error" in led:
        print(f"  ✗ 台账：{led['error']}")
    else:
        print(f"  断言 {len(led.get('items') or [])} 条 / proof 通过 {res['n_ok']} 条"
              f" / must_be_gone {len(led.get('must_be_gone') or [])} 条")
        for row in res["items"]:
            mark = "✓" if row["ok"] else "✗"
            print(f"  {mark} {row['id']:<12s} {row['status']:<18s} {row['doc']}")
            for d in row["proof"]:
                print(f"      {d}")
    print(f"  自证（恒跑 {len(st)} 例）："
          + ("全部自证 ✓" if not st_bad else f"**{len(st_bad)} 例不自证** ⇒ 判据本身不可信"))
    for label, ok, detail in st:
        if not ok:
            print(f"    ✗ {label} :: {detail}")
    if res["errors"]:
        print(f"  ✗ 失败 {len(res['errors'])} 条：")
        for e in res["errors"]:
            print(f"    ✗ {e}")
    n_fail = len(res["errors"]) + len(st_bad)
    print(f"结论 {'PASS' if not n_fail else 'FAIL'}"
          f"（FAIL {n_fail} / WARN {len(res['warns'])} / SKIP 0）")
    if as_json:
        emit_envelope(CMD, ok=not n_fail, data={
            "n_items": len(led.get("items") or []),
            "n_ok": res["n_ok"],
            "items": res["items"],
            "errors": res["errors"],
            "selftest": [{"case": a, "ok": b, "detail": c} for a, b, c in st],
        })
    return 1 if n_fail else 0


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
