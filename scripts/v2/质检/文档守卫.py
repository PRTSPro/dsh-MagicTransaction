#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""文档守卫 —— 把 doc-sync 每轮「手工复制两个脚本」的两件事合并成一条命令（只读，除 --fix-bom）。

它替代的两件手工活（原先内联在 .agents\skills\doc-sync\references\守卫脚本.md 里）：
  ① BOM / 行尾族 / 真尾随空格 逐文件比对 HEAD   ← `--guard`
  ② 过期串归零 / 关键事实存在性 全仓扫描         ← `--scan` / `--facts`

为什么要做成正式资产（判据「需要第二次运行吗」）：
  这两个检查**每轮文档同步都要跑**，却一直是"从 references 复制代码块到工作区"——
  实测 2026-10-14：`scripts\v2\质检\` 59 个文件里**没有这两个工具**；复制路线导致
  清单与实现随轮次漂移（守卫脚本.md 的 STALE 表停在 2026-10-03 轮的值）。

用法：
  %PY% scripts\v2\质检\文档守卫.py --guard              # 与 HEAD 比 BOM/行尾（硬判据）
  %PY% scripts\v2\质检\文档守卫.py --guard --fix-bom    # 顺带把被 edit 吞掉的 BOM 补回（**唯一写操作**）
  %PY% scripts\v2\质检\文档守卫.py --scan "旧串1" "旧串2" # 三处根全扫（自遍历，不受 ripgrep 跳目录影响）
  %PY% scripts\v2\质检\文档守卫.py --facts              # 用 .agents\state\事实台账.json 的旧值自动扫
  %PY% scripts\v2\质检\文档守卫.py --facts --json
退出码：0 干净 / 1 有违规 / 2 bad_args。

⚠️ 为什么必须由本工具来扫（doc-sync 铁律 7 的实锤）：DSH 的 grep 工具是 ripgrep，
   默认**跳过隐藏目录（.agents/.dsh）与 .gitignore 路径（工作区/报告）** —— 在库根 grep 得 0 命中
   是「假归零」（2026-10-02 实测）。本工具**自己遍历**，并把三处根分开报数。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# stdout/stderr 强制 UTF-8（2026-10-12 起全仓质检脚本同款；与 _common.py 的教训一致）：
# Windows 管道/重定向下默认 locale(cp936) ⇒ 打印 ✓/✗ 会在判据之前 UnicodeEncodeError 崩掉，
# 而 rc=1 会被读成"判据判红"= 假红（2026-10-14 深度审查 DELTA-SCRIPTS-01 / TEST-EFFICACY-01）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


ROOT = Path(r"E:\A-data")
BOM = b"\xef\xbb\xbf"
LEDGER = ROOT / ".agents" / "state" / "事实台账.json"

# 三处根：各扫一次（缺一处就是假归零）
SCAN_ROOTS = [".agents", ".dsh", "."]
EXCLUDE_PARTS = ("\\工作区\\", "/工作区/", "\\.git\\", "/.git/", "\\报告\\", "/报告/",
                 "\\_state\\", "/_state/", "\\_tmp\\", "/_tmp/", "\\node_modules\\",
                 "/node_modules/")


def git(*args: str) -> tuple[int, bytes]:
    import subprocess
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)
    return r.returncode, r.stdout


# --------------------------------------------------------------------- ① BOM / 行尾守卫
def eol_family(data: bytes) -> str:
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and not lf:
        return "CRLF"
    if lf and not crlf:
        return "LF"
    if crlf and lf:
        return f"混合({crlf}/{lf})"
    return "无"


def changed_files() -> list[str]:
    """工作区相对 HEAD 的改动文件（含未入库的暂存）。中文名用 -z 防转义。"""
    out = b""
    for args in (("diff", "--name-only", "-z"), ("diff", "--cached", "--name-only", "-z")):
        rc, o = git(*args)
        out += o
    return [f for f in dict.fromkeys(out.decode("utf-8", "replace").split("\0")) if f.strip()]


def fix_bom(path: Path, head_bytes: bytes) -> bool:
    """HEAD 有 BOM 而工作区没有 → 补回。字节级操作，不动其它任何字节。"""
    cur = path.read_bytes()
    if cur.startswith(BOM) or not head_bytes.startswith(BOM):
        return False
    path.write_bytes(BOM + cur)
    return True


def guard(fix: bool, strict_trailing: bool) -> int:
    problems, fixed, checked = [], [], 0
    for rel in changed_files():
        p = ROOT / rel
        if not p.is_file():
            continue
        rc, head = git("show", f"HEAD:{rel}")
        if rc != 0:
            continue  # 新增文件：HEAD 没有，无对照（行尾随目录惯例，人工确认一次即可）
        checked += 1
        cur = p.read_bytes()
        # BOM
        if head.startswith(BOM) != cur.startswith(BOM):
            if fix and fix_bom(p, head):
                fixed.append(rel)
                cur = p.read_bytes()
            else:
                problems.append(f"{rel}: BOM {head.startswith(BOM)} → {cur.startswith(BOM)}（edit/write 会静默吞 BOM）")
        # 行尾族
        if eol_family(head) != eol_family(cur):
            problems.append(f"{rel}: 行尾族 {eol_family(head)} → {eol_family(cur)}（整篇重写风险）")
        # 真尾随空格（LF 文件里 \r 不算）
        trail = sum(1 for ln in cur.split(b"\n")
                    if (b := ln[:-1] if ln.endswith(b"\r") else ln) != b.rstrip(b" \t") and b.strip())
        if trail:
            problems.append(f"{rel}: {trail} 行真尾随空格")
    print(f"① BOM/行尾守卫：核 {checked} 个已入库的改动文件")
    for x in problems:
        print("   ✗", x)
    for x in fixed:
        print("   ✅ 已补回 BOM：", x)
    if not checked:
        print("   （工作区相对 HEAD 无改动 —— 或全部是新增文件）")
    hard = [x for x in problems if "尾随空格" not in x]
    soft = [x for x in problems if "尾随空格" in x]
    if soft and not strict_trailing:
        print(f"   ⚠️ {len(soft)} 条尾随空格（默认不判失败；--strict-trailing 才算）")
    return 1 if (hard or (soft and strict_trailing)) else 0


# --------------------------------------------------------------------- ② 过期串 / 事实扫描
def iter_files():
    for rel_root in SCAN_ROOTS:
        base = (ROOT / rel_root) if rel_root != "." else ROOT
        if not base.exists():
            continue
        for p in base.rglob("*.md"):
            s = str(p).replace("/", "\\")
            if any(x.replace("/", "\\") in s for x in EXCLUDE_PARTS):
                continue
            # 技能自身的模式清单含大量旧串（命中属预期）
            if "\\.agents\\skills\\doc-sync\\" in s:
                continue
            yield rel_root, p


def scan_patterns(patterns: dict[str, str], as_json: bool) -> int:
    """patterns: {标签: 正则或字面串}。→ 命中数 / 前几处。"""
    import re
    rows = {k: {"n": 0, "hits": []} for k in patterns}
    for rel_root, p in iter_files():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        for k, pat in patterns.items():
            try:
                rx = re.compile(pat)
            except re.error:
                rx = re.compile(re.escape(pat))
            for i, ln in enumerate(lines, 1):
                if rx.search(ln):
                    rows[k]["n"] += 1
                    if len(rows[k]["hits"]) < 6:
                        rows[k]["hits"].append(f"{p.relative_to(ROOT)}:{i}")
    if as_json:
        print(json.dumps({"schema": 1, "patterns": rows}, ensure_ascii=False, indent=2))
    else:
        print(f"② 过期串扫描（三处根：{', '.join(SCAN_ROOTS)}；各自遍历，不受 ripgrep 跳目录影响）")
        for k, r in rows.items():
            mark = "✓ 0 命中" if r["n"] == 0 else f"✗ {r['n']} 命中"
            print(f"   {mark}  {k}")
            for h in r["hits"]:
                print(f"          {h}")
        print("   判读：非 0 命中先判「合理保留」四类（历史说明/禁用说明/同名不同义/存档旧数字），"
              "见 doc-sync references\\守卫脚本.md §3；确实该归零的才改。")
    return 1 if any(r["n"] for r in rows.values()) else 0


def facts_patterns() -> dict[str, str]:
    """从事实台账生成「旧值串」——文档里写别的数字就是要找的漂移。"""
    if not LEDGER.exists():
        raise SystemExit(f"[bad_args] 台账不存在：{LEDGER}")
    d = json.loads(LEDGER.read_text(encoding="utf-8"))
    pats = {}
    for k, s in (d.get("facts") or {}).items():
        if s.get("value") is None or s.get("decay") == "grows":
            continue
        for c in (s.get("claims") or []):
            f = (c.get("file") or "").replace("/", "\\")
            pats[f"{k} @ {f}"] = c["pattern"]
    if not pats:
        pats["（台账无可扫事实）"] = r"(?!)"
    return pats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="文档守卫（BOM/行尾 + 过期串；只读，除 --fix-bom）")
    ap.add_argument("--guard", action="store_true", help="与 HEAD 比 BOM/行尾族/尾随空格")
    ap.add_argument("--fix-bom", action="store_true", help="把被吞的 BOM 补回（唯一写操作）")
    ap.add_argument("--strict-trailing", action="store_true", help="尾随空格也判失败")
    ap.add_argument("--scan", nargs="+", metavar="PAT", help="要归零的旧串（可多个）")
    ap.add_argument("--facts", action="store_true", help="用事实台账的声明模式扫描")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.fix_bom and not a.guard:
        ap.error("--fix-bom 只能与 --guard 同用")
    rc = 0
    did = False
    if a.guard:
        did = True
        rc = max(rc, guard(a.fix_bom, a.strict_trailing))
    if a.scan:
        did = True
        rc = max(rc, scan_patterns({x: x for x in a.scan}, a.json))
    if a.facts:
        did = True
        rc = max(rc, scan_patterns(facts_patterns(), a.json))
    if not did:
        ap.error("至少给一个动作：--guard / --scan / --facts")
    return rc


if __name__ == "__main__":
    sys.exit(main())
