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
    R4 登记项**必须绑内容指纹**（`sha12` 是那一行的真实 sha256 前 12 位）：
       写 `"*"` / 空 ⇒ **FAIL**（DEF-20261026-33）。原因：`"*"` 只绑 `(rel, kind)`、
       任何内容都放行 ⇒ 棘轮失效（实测 2026-10-26：5 条 `"*"` 让 3 个文件成为免检区，
       改回 `executemany` 也 PASS）。**这条判据自身不许有"恒真分支"**。
    R5 同一 `(rel, kind, sha12)` 的命中**条数**不得超过登记的 `n`（缺省 1）
       —— 否则"照抄一行已豁免的代码"就是零成本绕过。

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
#: 🔴 仓根走**单一来源**（DEF-20261026-38）：本文件原写 `Path(r"E:\A-data")` ——
#: 换盘/异机恢复（恢复演练、容器）时字面量会指到别处，而"读到别的树"这种失败是静默的。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from 路径 import ROOT  # noqa: E402 —— scripts\v2\路径.py 是唯一正本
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

#: 🔴 **授权措辞必须可核**（IMP-20261024-04 ①，2026-10-26 落）：
#: 现场 = 2026-10-23 有一份被放弃的补丁，注释写着「老板拍板 选项A + IMP-20261023-12」，
#: 而**那个 IMP id 根本不存在** ⇒ 改判据的人可以凭空给自己发授权。
#: 判据只认**声明**（claim）：出现 `经老板授权 / 老板已批准 / 老板批准了`，或 `老板拍板`
#: （**且前缀 10 字内没有「须/需/只能/必须/由/要/待/等/走」** —— 那是规则陈述，
#: 例："放宽判据需老板拍板" / "须老板拍板"，不是声明），必须在**同一行或前后 2 行**给出可核锚：
#: `IMP-YYYYMMDD-NN` / `DEF-YYYYMMDD-NN` / `20YY-MM-DD`。找不到 ⇒ 判红。
#: ⚠️ **规则陈述不算声明**是刻意的：把"需老板拍板"也判红，等于逼人删掉护栏说明。
#: 🔴 **2026-11-04 补「须」（误报实测）**：`apps/strategy/compose.py:235` 的提示串写的是
#:    「改这个常量 = 改行为（会改变全窗读数，**须**老板拍板）」—— 与"需老板拍板"同义，
#:    但旧词表只有「需」⇒ 每轮门禁「反模式扫描」恒 FAIL 1 处（G4 连续红，训熟人忽略告警）。
#:    判据只加同义字，**不放宽**判定：声明形态（无锚的"老板拍板 选项A"）照旧命中，见 ①a/①d2。
AUTH_RX = re.compile(r"经老板授权|老板已批准|老板批准了|老板拍板")
AUTH_RULE_STATEMENT = ("须", "需", "只能", "必须", "由", "要", "待", "等", "走")
AUTH_ANCHOR_RX = re.compile(r"(?:IMP|DEF)-\d{8}-\d{2}|20\d\d-\d\d-\d\d")
AUTH_ID_RX = re.compile(r"(?:IMP|DEF)-\d{8}-\d{2}")
AUTH_DATE_RX = re.compile(r"20\d\d-\d\d-\d\d")


def _known_ids() -> tuple[set[str], set[str]]:
    """`(台账里真实存在的 IMP id, 缺陷单库里真实存在的 DEF id)` —— **存在性可核**的依据。

    读不到就返回空集 ⇒ 任何 id 都「核不出来」⇒ 判红（fail-closed：宁红不假绿）。
    """
    imps: set[str] = set()
    led = ROOT / "报告" / "复盘" / "改进台账.jsonl"
    if led.is_file():
        for ln in led.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except Exception:                             # noqa: BLE001
                continue
            if rec.get("id"):
                imps.add(str(rec["id"]))
    defs: set[str] = set()
    base = ROOT / "工作区" / "缺陷单"
    if base.is_dir():
        for d in base.iterdir():
            m = re.match(r"(\d{8})-(\d{2})$", d.name)
            if m:
                defs.add("DEF-%s-%s" % (m.group(1), m.group(2)))
    return imps, defs


def auth_anchor_ok(ctx: str, known: tuple[set[str], set[str]] | None = None) -> bool:
    """`ctx` 里是否有一个**可核**的授权锚（纯函数；`--self-test` 覆盖真假两向）。

    锚的强弱：**id 形**（`IMP-/DEF-`）必须**真实存在**（台账里 / 缺陷单库里）；
    只有日期时算**弱锚**（放行，但只是"那天有这件事"级别的证据 —— 不追求一步到位）。
    `known=None` ⇒ 现读（扫描主路径）；自检注入合成集合。
    """
    ids = AUTH_ID_RX.findall(ctx)
    if ids:
        imps, defs = known if known is not None else _known_ids()
        for i in ids:
            if i.startswith("IMP") and i not in imps:
                return False
            if i.startswith("DEF") and i not in defs:
                return False
        return True
    return bool(AUTH_DATE_RX.search(ctx))

#: 棘轮登记表：{rel, sha12, kind, reason[, n]}。**新增即红**；扫不到 ⇒ WARN 可收紧。
#:
#: 🔴 **2026-10-26 修（DEF-20261026-33）：`sha12` 一律绑**内容指纹**，不许写 `"*"`。**
#: 事故形态：原表 5 条 `sha12: "*"`（只绑 rel+kind），`judge()` 里 `a["sha12"] == "*"` 恒真、
#: stale 检查对 `"*"` 永跳过 ⇒ 那 3 个文件是**免检区**：把 `executemany` 改回去也 PASS，
#: 而 `n_hits=7/n_registered=7` 这份"7/7 已登记"的读数看着像覆盖率。
#: 现口径：`sha12` = **该命中行 strip 后的 sha256 前 12 位**（与 `scan()` 算的 `hits[*].sha12`
#: 同一函数 `_sha12`）⇒ 那行代码一改，豁免立刻失效、扫描立刻红，逼人来复核。
#: 代价是正当修改后要更新指纹 —— 那正是棘轮该有的成本（改豁免必须同时写 `reason`）。
#: `n` = 该 `(rel, kind, sha12)` 允许出现的**条数**（缺省 1，见 R5）。
ALLOW: list[dict] = [
    # 自检夹具里的"内存库/临时表"用法：DuckLake 的性能与静默失败风险都不适用。
    {"rel": "scripts/v2/落地/加密日更.py", "sha12": "4bd6a6b33266", "kind": "executemany",
     "reason": "自检用 mock 连接 `_mc`（内存库），非产线写路径"},
    # 2026-11-01：同内容 `_c.executemany("INSERT INTO funding VALUES (?,?)")` 现在 **2 处**
    # （L3928 的 C4b 四周期夹具 + L4007 的 8h→4h 切换夹具，都是 c4b 本轮为 DEF-20261029-06 补的用例）。
    # 2026-11-17 第 3 处（DEF-20261116-01）：`_mk_funding_times()` —— C4b「日中切换日」夹具要显式指定
    # **逐点的小时**（4h→1h 的 15 点不是均匀网格，`_mk_funding` 的 `24//cnt` 造不出来），仍是
    # `duckdb.connect()` 内存库 + 每标的 ≤24 行级，非产线写路径；夹具代码与另外两处同文同指纹。
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "ebb64b415cbb", "kind": "executemany", "n": 3,
     "reason": "自检/夹具用 in-memory 连接 `_c`，非产线写路径（funding 2 列；**3 处同内容**："
               "C4b 四周期夹具 / 8h→4h 夹具 / 2026-11-17 的日中切换显式时刻夹具 `_mk_funding_times`）"},
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "4ca898c57ba0", "kind": "executemany",
     "reason": "自检/夹具用 in-memory 连接 `_c`，非产线写路径（kline 3 列）"},
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "dadaf6f0c100", "kind": "executemany",
     "reason": "自检/夹具用 in-memory 连接 `_c`，非产线写路径（funding 4 列）"},
    # 2026-11-01（DEF-20261029-05 的 C16 / DEF-20261029-06 的 C4b 自检夹具）：
    # 同一句 `INSERT INTO symbol_meta VALUES (?, NULL)` 现在有 **2 处**（L3210 的 C16 夹具 + L3593 的 C4b 夹具），
    # 都是 `duckdb.connect()` 的**内存库**造 `symbol_meta` 基线，非产线写路径。
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "ab6ba2439134", "kind": "executemany", "n": 1,
     "reason": "自检夹具：内存库 `c.executemany(\"INSERT INTO symbol_meta VALUES (?, NULL)\")` 造基数，"
               "非产线写路径；**2 处同内容**（L3210 C16 夹具 / L3593 C4b 夹具）"},
    {"rel": "scripts/v2/落地/ETF日更.py", "sha12": "c0d820a71f30", "kind": "executemany",
     "reason": "写 `CREATE OR REPLACE TEMP TABLE ev`（临时表，非 DuckLake）"},
    {"rel": "scripts/v2/质检/落地回归.py", "sha12": "9cd602a98d59", "kind": "executemany",
     "reason": "离线回归夹具：往 `duckdb.connect()` 的**内存库**灌 import_log 造场景"},
    {"rel": "apps/strategy/tests/test_reports.py", "sha12": "692da9684cd3", "kind": "executemany", "n": 2,
     "reason": "单测夹具：内存库造 parquet 输入（20 行级），非产线写路径；**2 处同内容**（L496/L576，"
               "run_id/report_dir 与 缓存 两组用例各建一次夹具）"},
    # 2026-10-27 新增（DEF-20261024-08 / -15 的测试夹具）：都是**夹具里的内存库**，非产线写路径。
    {"rel": "apps/strategy/tests/test_crypto_pool.py", "sha12": "c4c6f5f5bab9", "kind": "executemany",
     "reason": "自检夹具：往 `duckdb.connect()` 的**内存库**灌 crypto.kline 造 PIT 场景"},
    {"rel": "apps/strategy/tests/test_crypto_pool.py", "sha12": "468f0c2b20a9", "kind": "executemany",
     "reason": "自检夹具：内存库灌 crypto.symbol_meta（同上，同一夹具的第二张表）"},
    {"rel": "apps/strategy/tests/test_reports.py", "sha12": "30c7795e6407", "kind": "executemany",
     "reason": "同文件第 3 处（run_id/report_dir 用例）：仍是内存库造输入，非产线写路径"},
    # `crypto_pool.py` 的 `--self-test` 夹具（同一份代码在 tests/ 与模块自检里各有一份）：
    {"rel": "apps/strategy/crypto_pool.py", "sha12": "c4c6f5f5bab9", "kind": "executemany",
     "reason": "`--self-test` 的合成库（`duckdb.connect()` 内存库造 crypto.kline），非产线写路径"},
    {"rel": "apps/strategy/crypto_pool.py", "sha12": "468f0c2b20a9", "kind": "executemany",
     "reason": "`--self-test` 的合成库（内存库灌 crypto.symbol_meta），非产线写路径"},
    # 2026-10-27 C14（账本↔库逐日行数对账）新增的自检夹具：内存库造 import_log。
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "e116d6dfe6bf", "kind": "executemany",
     "reason": "C14 自检夹具：`duckdb.connect()` 内存库灌 import_log 造账本场景，非产线写路径"},
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "2b577cd4f1d1", "kind": "executemany",
     "reason": "C14 自检夹具：内存库造 kline(symbol,freq,ts) 造短存场景，非产线写路径"},
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "8f2761d2d292", "kind": "executemany",
     "reason": "C14 自检夹具：内存库灌 kline（整日全缺用例），非产线写路径"},
    # 2026-11-19（C20b funding 出处判据的自证夹具，DEF-20261118-08 期间新增）：
    # `_selftest_c20b_cases()::_mk()` 里的 `c` 是 `duckdb.connect(":memory:")`，
    # 且每用例只灌 2~102 行级 ⇒ DuckLake 的两个风险（157s 级慢、静默不落库）都不适用。
    # 为什么不能改批量 `INSERT … SELECT`：夹具要造"某天 100 行 src 置空"这种**逐行不同**的场景，
    # 用 VALUES 列表最直白；改成 SELECT 反而要把字面量先落临时表，纯增复杂度、不降风险。
    # `executemany(..., [])` 还会抛 `InvalidInputException`（2026-11-19 实测）⇒ 代码里已有 `if rows:` 守卫。
    {"rel": "scripts/v2/质检/加密质检.py", "sha12": "3ea9cb9dd780", "kind": "executemany",
     "reason": "C20b 自证夹具：`_mk()` 用 `duckdb.connect(\":memory:\")` 内存库灌 6 列 funding，"
               "每用例 ≤102 行；非产线写路径（不碰 DuckLake，也不写任何文件）"},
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


def scan(root: Path | None = None, dirs: list[str] | None = None) -> dict:
    """扫 `SCAN_DIRS` 下的 `.py/.rs/.sql`，返回 `{n_files, hits}`。

    `root` / `dirs` 可注入（缺省 = 本仓 / `SCAN_DIRS`）—— `--self-test` 的端到端用例
    在**临时目录**里造夹具真跑，不去动任何在役文件（DEF-20261026-33 回归要求
    "在豁免文件里加一处 executemany ⇒ 判红"，而那份文件不归本判据改）。
    """
    root = ROOT if root is None else root
    dirs = SCAN_DIRS if dirs is None else dirs
    hits: list[dict] = []
    n_files = 0
    _KNOWN = _known_ids()          # 存在性可核：台账/缺陷单只读一次
    for d in dirs:
        base = root / d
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
            rel = str(p.relative_to(root)).replace("\\", "/")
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
            # ── 授权声明必须可核（IMP-20261024-04 ①）：见 AUTH_RX 的注释 ────────────
            for line, src in auth_claims(text, skips, _KNOWN):
                hits.append({"rel": rel, "line": line, "kind": "auth_claim",
                             "sha12": _sha12(src), "src": src})
    return {"n_files": n_files, "hits": hits}


def auth_claims(text: str, skips: list[tuple[int, int]] | None = None,
                known: tuple[set[str], set[str]] | None = None) -> list[tuple[int, str]]:
    r"""抽出**不可核的授权声明** → `[(line, src), …]`（纯函数，`--self-test` 直接覆盖）。

    分清三种形态（这是本判据的全部难点）：
      ①「**需**老板拍板 / **只能**老板拍板 / **由**老板拍板」= **规则陈述** ⇒ 放行（那是护栏说明）；
      ②「老板拍板：默认改为 fill_first（DEF-20261024-02）」= **声明 + 可核锚** ⇒ 放行；
      ③「老板拍板 选项A」= **声明但无锚** ⇒ **命中**（这就是 2026-10-23 那份被放弃补丁的形态）。
    锚 = 本行或前后 2 行里的 `IMP-YYYYMMDD-NN` / `DEF-YYYYMMDD-NN` / `20YY-MM-DD`。
    """
    skips = skips or []
    out: list[tuple[int, str]] = []
    lines = text.split("\n")
    for m in AUTH_RX.finditer(text):
        line = text.count("\n", 0, m.start()) + 1
        if any(a <= line <= b for a, b in skips):
            continue
        pre = text[max(0, m.start() - 10):m.start()]
        if any(w in pre for w in AUTH_RULE_STATEMENT):
            continue
        ctx = "\n".join(lines[max(0, line - 3):min(len(lines), line + 2)])
        if auth_anchor_ok(ctx, known):
            continue
        out.append((line, lines[line - 1].strip()[:140]))
    return out


def judge(facts: dict, allow: list[dict] | None = None) -> dict:
    """把扫描事实判成 PASS/WARN/FAIL（**纯函数**：`--self-test` 直接喂合成事实）。

    🔴 DEF-20261026-33：**没有"恒真分支"** ——
      · `sha12` 必须是内容指纹（`"*"`/空 ⇒ 登记项自己判红，见 R4）；
      · 命中数与登记 `n` 对齐（超了 ⇒ 红，见 R5）；
      · 扫不到的登记项 ⇒ WARN（棘轮要能收紧）。
    """
    allow = ALLOW if allow is None else allow

    fails: list[str] = []
    warns: list[str] = []

    # ── R4：登记项必须绑内容指纹（`"*"` = 只绑 rel+kind = 免检区）──────────────────
    wild = [a for a in allow if str(a.get("sha12") or "").strip() in ("", "*")]
    for a in wild[:10]:
        fails.append(
            f"ALLOW 条目未绑内容指纹 {a.get('rel')} [{a.get('kind')}] "
            f"sha12={a.get('sha12')!r} —— `\"*\"` 只绑 (rel,kind)、任何内容都放行 ⇒ 棘轮失效"
            f"（DEF-20261026-33）；填该命中行的 sha12（`--json` 的 hits[*].sha12）")
    if len(wild) > 10:
        fails.append(f"… 另有 {len(wild) - 10} 条 ALLOW 未绑内容指纹")

    def _allowed(h):
        return any(a["rel"] == h["rel"] and a["kind"] == h["kind"]
                   and a["sha12"] == h["sha12"] for a in allow)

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

    # ── R5：条数棘轮 —— "照抄一行已豁免的代码"不能零成本绕过 ──────────────────────
    key_counts: dict[tuple, int] = {}
    for h in facts.get("hits", []):
        k = (h["rel"], h["kind"], h["sha12"])
        key_counts[k] = key_counts.get(k, 0) + 1
    allowed_n: dict[tuple, int] = {}
    for a in allow:
        k = (a["rel"], a["kind"], a["sha12"])
        allowed_n[k] = allowed_n.get(k, 0) + int(a.get("n") or 1)
    for k, cnt in sorted(key_counts.items()):
        cap = allowed_n.get(k)
        if cap is not None and cnt > cap:
            fails.append(
                f"{k[0]} [{k[1]}] 同一行内容命中 {cnt} 处 > 登记 {cap} 处 —— "
                f"新增的那处要单独说明（加 ALLOW 条目并写 reason，或改掉）")

    # ── R2：扫不到的登记项 ⇒ WARN（棘轮要能收紧；`"*"` 不再豁免这条）──────────────
    hit_keys = set(key_counts)
    stale = [a for a in allow if (a["rel"], a["kind"], a["sha12"]) not in hit_keys]
    if stale:
        warns.append(f"ALLOW 里 {len(stale)} 条已扫不到（可收紧）：{[a['rel'] for a in stale][:4]}")
    # 条数变少也提示收紧（命中数 < 登记 n ⇒ 有人删掉了）
    for k, cap in sorted(allowed_n.items()):
        cnt = key_counts.get(k, 0)
        if 0 < cnt < cap:
            warns.append(f"{k[0]} [{k[1]}] 命中 {cnt} 处 < 登记 {cap} 处（可把 n 收紧到 {cnt}）")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_files": facts.get("n_files", 0), "n_hits": len(facts.get("hits", [])),
            "n_registered": registered}


def _self_test() -> int:
    """判据自证：**21 例**（纯函数喂合成事实 + 规则自身正反例 + 棘轮能红的 6 条负例 + 端到端 3 例）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    def hit(src, rel="x.py", kind="executemany", line=1):
        return {"rel": rel, "line": line, "kind": kind, "sha12": _sha12(src), "src": src}

    j = judge({"n_files": 1, "hits": []}, [])
    chk("① 无命中 ⇒ PASS", j["verdict"] == "PASS", j["verdict"])

    # ── 授权声明必须可核（IMP-20261024-04 ①）：三形态各一例 + 一个"假锚"负例 ─────────
    _kn = ({"IMP-20261024-04"}, {"DEF-20261024-02"})      # 合成"真实存在"的 id 集合
    chk("①a 声明 + 无锚 ⇒ 命中（2026-10-23 那份补丁的形态）",
        len(auth_claims("# 老板拍板 选项A：把 T5 放宽\nx = 1")) == 1)
    chk("①b 声明 + **存在**的 IMP 锚（前后 2 行内）⇒ 放行",
        not auth_claims("# 老板拍板 选项A（IMP-20261024-04）\nx = 1", known=_kn))
    chk("①c 声明 + 日期锚 ⇒ 放行",
        not auth_claims("# 2026-10-26 老板拍板：默认改为 fill_first\nx = 1"))
    chk("①d 规则陈述（需/只能/必须老板拍板）⇒ **不**命中（否则会逼人删护栏说明）",
        not auth_claims("# 放宽判据需老板拍板\n# 这类改动只能老板拍板\n# 必须老板拍板才行"))
    # ①d2 = 2026-11-04 误报回归：`须` 与 `需` 同义，`compose.py:235` 的提示串就是这一形态。
    # 能红：把 `须` 从 AUTH_RULE_STATEMENT 摘掉 ⇒ 本用例立刻红。
    chk("①d2 规则陈述用 `须`（改这个常量 = 改行为，须老板拍板）⇒ **不**命中",
        not auth_claims('f"  · ⚠️ **改这个常量 = 改行为**（会改变全窗读数，须老板拍板）；\\n"'))
    chk("①d3 反向控制：`须` 加进去了，但无锚的**声明**仍必须命中",
        len(auth_claims("# 老板拍板 选项A：须改 T5\nx = 1")) == 1)
    chk("①e **形似 id 但台账里不存在** ⇒ 判红（存在性可核；这就是那份假补丁的形态）",
        len(auth_claims("# 老板拍板 选项A（IMP-20261023-12）\nx = 1", known=_kn)) == 1)
    chk("①e2 存在性检查也能放行 DEF 锚（缺陷单库里有这条）",
        not auth_claims("# 老板拍板（DEF-20261024-02）\nx = 1", known=_kn))
    chk("①f 注释块里的 `经老板授权` 无锚 ⇒ 命中",
        len(auth_claims('"""口径对齐。经老板授权。"""')) == 1)

    j = judge({"n_files": 1, "hits": [hit("con.executemany(...)")]}, [])
    chk("② 未登记的 executemany ⇒ FAIL 且点名",
        j["verdict"] == "FAIL" and "x.py:1" in j["fails"][0], j["fails"][:1])

    _sha = _sha12("con.executemany(...)")
    j = judge({"n_files": 1, "hits": [hit("con.executemany(...)")]},
              [{"rel": "x.py", "kind": "executemany", "sha12": _sha, "reason": "夹具"}])
    chk("③ 登记过（内容指纹对得上，内存库夹具）⇒ PASS",
        j["verdict"] == "PASS" and j["n_registered"] == 1, j["verdict"])

    # ── 🔴 DEF-20261026-33：棘轮必须绑内容，以下四条是它的"能红"证明 ──────────────
    j = judge({"n_files": 1, "hits": [hit("con.executemany(...)")]},
              [{"rel": "x.py", "kind": "executemany", "sha12": "*", "reason": "夹具"}])
    chk("③b `sha12: \"*\"` 的豁免 ⇒ **FAIL**（只绑 rel+kind = 免检区，R4）",
        j["verdict"] == "FAIL" and "未绑内容指纹" in j["fails"][0], j["fails"][:1])

    j = judge({"n_files": 1, "hits": [hit("con.executemany(\"INSERT INTO t VALUES (?)\", rows)")]},
              [{"rel": "x.py", "kind": "executemany", "sha12": _sha, "reason": "夹具"}])
    chk("③c 内容改了（sha12 不再匹配）⇒ **FAIL**（棘轮：改回反模式必须被抓）",
        j["verdict"] == "FAIL" and j["n_registered"] == 0, j["fails"][:1])

    _h = hit("con.executemany(...)", line=1)
    j = judge({"n_files": 1, "hits": [_h, dict(_h, line=9)]},
              [{"rel": "x.py", "kind": "executemany", "sha12": _sha, "reason": "夹具"}])
    chk("③d 同内容**第二处**超出登记 n=1 ⇒ **FAIL**（照抄已豁免代码不能零成本绕过，R5）",
        j["verdict"] == "FAIL" and "命中 2 处" in j["fails"][0], j["fails"][:1])

    j = judge({"n_files": 1, "hits": []},
              [{"rel": "x.py", "kind": "executemany", "sha12": _sha, "reason": "夹具"}])
    chk("③e 登记项已扫不到 ⇒ WARN（可收紧，不当通过也不当失败）",
        j["verdict"] == "WARN" and j["n_registered"] == 0, j["warns"][:1])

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

    # ── ⑧ 端到端（临时目录造夹具**真跑** `scan()`）：DEF-20261026-33 的验收回归 ──────
    # 验收原文："在豁免文件里加一处 executemany ⇒ 扫描 rc=1"。那 5 个豁免文件不归本判据改，
    # 所以在**同构的临时目录**里造一份豁免文件的副本真跑：这测的是 scan→judge 整条路径
    # （含 rel 归一、_sha12 绑定），不是再造一个纯函数例。
    import shutil as _sh
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from 路径 import tempdir as _tempdir                      # noqa: E402 —— 钉住临时根
    _td = Path(_tempdir("反模式扫描_selftest"))
    try:
        _rel = "scripts/v2/落地/加密日更.py"                   # 真表里的第一条豁免
        _f = _td / _rel
        _f.parent.mkdir(parents=True, exist_ok=True)
        _line = '_mc.executemany("INSERT INTO funding VALUES (?, ?, ?)", _r)'
        _f.write_text(_line + "\n", encoding="utf-8")
        _j1 = judge(scan(_td, ["scripts/v2"]),
                    [a for a in ALLOW if a["rel"] == _rel])   # 只留这条 ⇒ 别让"其余 6 条扫不到"变 WARN
        _f.write_text(_line + "\n" + _line.replace("_r)", "_r2)") + "\n", encoding="utf-8")
        _j2 = judge(scan(_td, ["scripts/v2"]))
        _f.write_text(_line + "\n" + "_c.executemany(\"INSERT INTO kline VALUES (?,?,?)\", _k)\n",
                      encoding="utf-8")
        _j3 = judge(scan(_td, ["scripts/v2"]))
        chk("⑧ 端到端：豁免文件原样 ⇒ PASS", _j1["verdict"] == "PASS" and _j1["n_registered"] == 1,
            (_j1["verdict"], _j1["fails"][:1]))
        chk("⑧b 端到端：同文件**加一处** executemany ⇒ FAIL（验收原文的回归）",
            _j2["verdict"] == "FAIL", (_j2["verdict"], _j2["fails"][:1]))
        chk("⑧c 端到端：换成**另一种**写法 ⇒ 未登记即 FAIL",
            _j3["verdict"] == "FAIL" and _j3["n_registered"] == 1,
            (_j3["verdict"], _j3["fails"][:1]))
    finally:
        _sh.rmtree(_td, ignore_errors=True)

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
    ap.add_argument("--self-test", action="store_true", help="判据自证（21 例）")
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
