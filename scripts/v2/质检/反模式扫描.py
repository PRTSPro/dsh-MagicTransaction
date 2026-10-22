# -*- coding: utf-8 -*-
r"""反模式扫描：把「文档里反复警告、却没人守」的写库/查库写法钉成一条判据（2026-10-22 新增）。

## 为什么需要

`.agents\docs\已知陷阱.md` 里有一族条目是**纯纪律**：写着"禁用 X"，但**没有任何判据**守着，
于是每过一阵就有新代码照抄一遍。2026-10-22 机械扫描实测（`工作区\已知陷阱工程化_20261022\_纪律扫描.json`）：

| 纪律 | 文档出处 | 当时还违反几次 | 真实风险 |
|:--|:--|--:|:--|
| DuckLake 上禁用 `executemany` | 已知陷阱「executemany = 性能黑洞且可能静默不落库」 | **3 处真违规**（`指数日线腾讯.py`） | 4320 行 157 秒；且出现过"自报成功、count=0" |
| 禁 `INSERT OR IGNORE/REPLACE`、`ON CONFLICT` | 已知陷阱「DuckLake 硬限制③」 | 0 处代码（只剩 5 处注释） | 不报错但**静默退化成普通 INSERT** |
| `DATE ?` 参数化 | 已知陷阱「DuckDB 不支持 DATE ?」 | 0 | Parser Error |
| `count(*) rows`（保留字） | 已知陷阱「rows 是保留字」 | 0 | Parser Error，被 try 包住就**静默失败** |
| `LEFT ASOF JOIN` | 已知陷阱「ASOF 修饰词必须在 JOIN 前」 | 0 | Parser Error |
| 表函数带括号 `FROM (read_parquet(...))` | 已知陷阱「DuckDB 表函数不能包括号」 | 0 | Parser Error |
| `VIEW` 里 `*.parquet` glob | 已知陷阱「raw_adj_factor 视图用 glob」 | 1（`main.rs` 模板） | 撞 `.tmp` 半成品 / 文件增删时视图静默变空 |

⇒ 本判据把它们做成**棘轮**：存量登记进 `ALLOW`（带理由），**新增即红**。

## 判据

    R1 命中登记表之外的禁用写法 ⇒ FAIL（点名 文件:行 + 该行）
    R2 登记表里的条目**已扫不到** ⇒ WARN（提示收紧/删掉 —— 否则白名单会长成遮羞布）
    R3 分母：已扫 N 个源文件 / 命中 K 处（其中已登记 M）

⚠️ **不当判据的那两条**（避免假红）：
  · `count(*) AS rows` 是**合法**的（`元数据清洗.py:90` 在用）：只认**没有 `AS`** 的 `count(*) rows`；
  · `executemany` 在**内存库/临时表**上是无害的（自检夹具）⇒ 那 5 处进登记表，带原因。

## 用法

    %PY% scripts\v2\质检\反模式扫描.py [--json] [--self-test]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import re
import sys
import tokenize
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "反模式扫描"
ROOT = Path(r"E:\A-data")
SCAN_DIRS = ["scripts/v2", "scripts/md_tools/src", "apps/strategy", "apps/live", "crates"]
SKIP_DIRS = {"__pycache__", "target", ".git", "node_modules", "fixtures"}
EXTS = {".py", ".rs", ".sql"}

#: **判据自身**不参与扫描：它的 `RULES` 表与自检夹具**必须**原样写出那些禁用写法
#: （否则规则没法自证能红）。本仓同类先例：`挂载硬编码收敛.py` 的「自计数守卫」。
#: 另两个是**命令面台账**（`门禁.py::GATES` 的说明串、`CLI注册表.py` 的 doc 字段）——
#: 它们要**描述**这些禁用写法才能起作用（"禁用 `DATE ?`"），本身不执行任何 SQL。
#: 2026-10-22 实测：不加这两条，判据会把自己的说明文字判成违规（假红）。
EXCLUDE_FILES = {
    "scripts/v2/质检/反模式扫描.py",
    "scripts/v2/质检/门禁.py",
    "scripts/v2/CLI注册表.py",
}

#: (kind, 正则, 人读说明)。**正则只匹配"写法"，判语义留给登记表**。
RULES: list[tuple[str, re.Pattern, str]] = [
    ("executemany", re.compile(r"\.executemany\s*\("),
     "DuckLake 上禁用 executemany（157s vs 0.04s，且可能静默不落库）"),
    ("insert_or", re.compile(r"INSERT\s+OR\s+(?:IGNORE|REPLACE)|ON\s+CONFLICT\s*\("),
     "DuckLake 不支持 OR IGNORE/REPLACE/ON CONFLICT（静默退化成普通 INSERT）"),
    ("date_param", re.compile(r"DATE\s+\?"),
     "DuckDB 不接受 `DATE ?`（用 CAST(? AS DATE)）"),
    ("rows_alias", re.compile(r"count\s*\(\s*\*\s*\)\s+rows\b", re.I),
     "`rows` 是保留字：`count(*) rows` 报错（`count(*) AS rows` 才合法）"),
    ("asof_order", re.compile(r"\b(?:LEFT|RIGHT|FULL)\s+ASOF\s+JOIN", re.I),
     "ASOF 修饰词必须在前：`ASOF LEFT JOIN`"),
    ("table_fn_paren", re.compile(r"FROM\s*\(\s*(?:read_parquet|read_csv|range|read_json)\s*\(", re.I),
     "DuckDB 表函数不能加括号：`FROM read_parquet(...)`"),
    ("view_glob", re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW[^;]{0,400}?\*\.parquet", re.I | re.S),
     "视图里禁用 `*.parquet` glob（撞 .tmp 半成品 / 增删文件后视图静默变空）"),
    ("tmp_parquet", re.compile(r"\.tmp\.parquet\b"),
     "原子落盘的中间名必须是 `<name>.parquet.tmp`（**不能**是 `<name>.tmp.parquet`）："
     "后者会被事实层的 `*.parquet` glob 视图读到半成品（`raw_adj_factor` 的已知隐患）"),
]

#: 棘轮登记表：{rel, sha12, kind, reason}。**新增即红**；扫不到 ⇒ WARN 可收紧。
ALLOW: list[dict] = [
    # 自检夹具里的"内存库/临时表"用法：DuckLake 的性能与静默失败风险都不适用。
    {"rel": "scripts/v2/落地/加密日更.py", "sha12": "*", "kind": "executemany",
     "reason": "自检用 mock 连接 `_mc`（内存库），非产线写路径"},
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "*", "kind": "executemany",
     "reason": "自检/夹具用 in-memory 连接 `_c`，非产线写路径"},
    {"rel": "scripts/v2/落地/ETF日更.py", "sha12": "*", "kind": "executemany",
     "reason": "写 `CREATE OR REPLACE TEMP TABLE ev`（临时表，非 DuckLake）"},
    {"rel": "scripts/v2/质检/落地回归.py", "sha12": "*", "kind": "executemany",
     "reason": "离线回归夹具：往 `duckdb.connect()` 的**内存库**灌 import_log 造场景"},
    {"rel": "apps/strategy/tests/test_reports.py", "sha12": "*", "kind": "executemany",
     "reason": "单测夹具：内存库造 parquet 输入（20 行级），非产线写路径"},
]


def _sha12(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:12]


def _skip_spans(p: Path, text: str) -> list[tuple[int, int]]:
    """返回"不算违规"的字符区间：**注释** 与 **docstring**。

    为什么必须剔：本仓大量**注释/文档**在讲"禁用 executemany"、"不能用 INSERT OR IGNORE"
    （2026-10-22 首跑 29 处命中里 **19 处**是这类说明文字）。判据要抓的是**代码**，
    不是"提到这个词的句子" —— 否则它只会训练人把注释删掉。
    """
    spans: list[tuple[int, int]] = []
    if p.suffix.lower() == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    body = getattr(node, "body", None)
                    if not body:
                        continue
                    first = body[0]
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                            and isinstance(first.value.value, str):
                        spans.append((first.lineno, first.end_lineno or first.lineno))
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    spans.append((tok.start[0], tok.end[0]))
        except (tokenize.TokenError, IndentationError):
            pass
    else:                                    # .rs / .sql：整行注释 + 块注释粗略处理
        in_block = False
        for i, ln in enumerate(text.split("\n"), 1):
            s = ln.strip()
            if in_block or s.startswith("//") or s.startswith("/*") or s.startswith("*"):
                spans.append((i, i))
            if "/*" in s and "*/" not in s:
                in_block = True
            elif "*/" in s:
                in_block = False
    return spans


def scan() -> dict:
    hits: list[dict] = []
    n_files = 0
    for d in SCAN_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.suffix.lower() not in EXTS or any(x in p.parts for x in SKIP_DIRS):
                continue
            n_files += 1
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            if rel in EXCLUDE_FILES:
                continue
            skips = _skip_spans(p, text)

            def _skipped(line: int) -> bool:
                return any(a <= line <= b for a, b in skips)

            for kind, rx, _desc in RULES:
                # `view_glob` 只看 Rust/SQL：`.py` 里出现 `CREATE VIEW … *.parquet` 全是
                # "故意造坏样本"的自检（实测 `lake视图路径.py:135`），算违规就是假红。
                if kind == "view_glob" and p.suffix.lower() not in {".rs", ".sql"}:
                    continue
                for m in rx.finditer(text):
                    line = text.count("\n", 0, m.start()) + 1
                    if _skipped(line):
                        continue
                    src = text.split("\n")[line - 1].strip()[:140]
                    hits.append({"rel": rel, "line": line, "kind": kind,
                                 "sha12": _sha12(src), "src": src})
    return {"n_files": n_files, "hits": hits}


def judge(facts: dict, allow: list[dict] | None = None) -> dict:
    allow = ALLOW if allow is None else allow
    def _allowed(h):
        return any(a["rel"] == h["rel"] and a["kind"] == h["kind"]
                   and (a["sha12"] == "*" or a["sha12"] == h["sha12"]) for a in allow)

    fails, warns = [], []
    registered, unreg = 0, []
    for h in facts.get("hits", []):
        if _allowed(h):
            registered += 1
        else:
            unreg.append(h)
    desc = {k: d for k, _rx, d in RULES}
    for h in unreg[:10]:
        fails.append(f"{h['rel']}:{h['line']} [{h['kind']}] {desc.get(h['kind'], '')} —— {h['src']}")
    if len(unreg) > 10:
        fails.append(f"… 另有 {len(unreg) - 10} 处未登记命中（见 --json）")
    hit_keys = {(h["rel"], h["kind"], h["sha12"]) for h in facts.get("hits", [])}
    stale = [a for a in allow
             if a["sha12"] != "*" and (a["rel"], a["kind"], a["sha12"]) not in hit_keys]
    if stale:
        warns.append(f"ALLOW 里 {len(stale)} 条已扫不到（可收紧）：{[a['rel'] for a in stale][:4]}")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_files": facts.get("n_files", 0), "n_hits": len(facts.get("hits", [])),
            "n_registered": registered}


def _self_test() -> int:
    """判据自证：**7 例**（纯函数喂合成事实 + 规则自身的正反例）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    def hit(src, rel="x.py", kind="executemany", line=1):
        return {"rel": rel, "line": line, "kind": kind, "sha12": _sha12(src), "src": src}

    j = judge({"n_files": 1, "hits": []}, [])
    chk("① 无命中 ⇒ PASS", j["verdict"] == "PASS", j["verdict"])

    j = judge({"n_files": 1, "hits": [hit("con.executemany(...)")]}, [])
    chk("② 未登记的 executemany ⇒ FAIL 且点名",
        j["verdict"] == "FAIL" and "x.py:1" in j["fails"][0], j["fails"][:1])

    j = judge({"n_files": 1, "hits": [hit("con.executemany(...)")]},
              [{"rel": "x.py", "kind": "executemany", "sha12": "*", "reason": "夹具"}])
    chk("③ 登记过（内存库夹具）⇒ PASS", j["verdict"] == "PASS" and j["n_registered"] == 1, j["verdict"])

    # 规则本身的真假两向（防止正则写反）
    rx = dict((k, r) for k, r, _ in RULES)
    chk("④ `count(*) AS rows` **不**命中（合法写法不误伤）",
        not rx["rows_alias"].search("select count(*) AS rows from t"),
        rx["rows_alias"].search("select count(*) AS rows from t"))
    chk("⑤ `count(*) rows` 命中（保留字）",
        bool(rx["rows_alias"].search("select count(*) rows from t")), "")
    chk("⑥ `ASOF LEFT JOIN` 不命中、`LEFT ASOF JOIN` 命中",
        (not rx["asof_order"].search("ASOF LEFT JOIN x"))
        and bool(rx["asof_order"].search("LEFT ASOF JOIN x")), "")
    chk("⑦ `DATE ?` 命中、`CAST(? AS DATE)` 不命中",
        bool(rx["date_param"].search("where d = DATE ?"))
        and not rx["date_param"].search("where d = CAST(? AS DATE)"), "")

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
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    facts = scan()
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND,
                          "data": {**res, "hits": facts["hits"]}}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 扫描 {facts['n_files']} 个源文件（{', '.join(SCAN_DIRS)}）"
          f" ⇒ 命中 {res['n_hits']} 处（已登记 {res['n_registered']}）")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["fails"]:
        print("  处置：① 能改就改（`executemany` → 注册 Arrow + `INSERT … SELECT`；"
              "`DATE ?` → `CAST(? AS DATE)`；`LEFT ASOF` → `ASOF LEFT`）；"
              "② 确实是内存库/临时表/注释 ⇒ 登记进本文件 `ALLOW` 并写**为什么**")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
