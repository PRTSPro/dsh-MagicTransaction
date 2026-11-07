#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""文档同步自检 —— 「台账自身新鲜度」+「旧值命中三档分诊」（只读）。

## 为什么要有这个脚本（2026-11-07，老板令「doc-sync 这个技能本身也是过期的」）

现行 doc-sync 的机械判据有**两个结构性缺口**，都会产出**假绿**（都是 2026-11-07 实测）：

1. **只核「文档 ↔ 台账」，不核「台账 ↔ 权威源」**
   `事实台账.py --drift` 全绿只证明"文档与台账写了同一个数"，**不证明那个数是对的**。
   实测：`--drift` 全绿（技能数 = 22，命中 1 处全部同值），而 `.agents\skills\` 实际有
   **24** 个技能目录 ⇒ 文档与台账**一起**过期 = 假绿。
   同一天 `事实台账.py --check` 对 4 条事实直接 `[SKIP]`（"权威源需人工实测"），
   其中 **3 条本来就能机械测**（技能数 / SKILL行数上限 / git跟踪md数）。

2. **`文档守卫.py --facts` 的命中无法分诊**
   实测 2026-11-07：**合计 55,210 条命中**（`在役lake数` 9675 / `池数` 1437 /
   `SKILL行数上限` 1516 / `技能数` 7 …）—— 人得逐条看，等于没有判据。根因两条
   （都在 `scripts\v2\质检\文档守卫.py::scan_patterns`）：
   ① `facts_patterns()` 把 `claim.file` 拼进标签（如 `"池数 @ AGENTS.md"`），但扫描时
      **并不按该文件收窄**，同一模式被应用到全仓每个 `.md` ⇒ 标签是装饰，不是作用域；
      实测 `在役lake数` 一个模式因此被**重复扫 5 遍**（5 个声明方），55,210 里 48,375 是重复劳动；
   ② 扫描根 `.` 递归整个仓库，**没有排除 `dsh_sessions\`**（会话归档，719 篇 md）——
      实测仅它就贡献 `在役lake数` 47,540 行命中。
   ⇒ 本脚本按台账自己声明的语义（`claims` = "会写这个数的路径，用于扫描收窄"）重扫，
      把命中分成 **必改 / 待判 / 合理保留** 三档并给条数；另有 `--sweep` 做
      「未登记声明方」发现（保留 `文档守卫 --facts` 的全仓覆盖价值，但去重且按值分类）。

## 用法

    %PY% .agents\skills\doc-sync\references\文档同步自检.py --fresh   # ① 台账 ↔ 权威源
    %PY% .agents\skills\doc-sync\references\文档同步自检.py --facts   # ② 声明作用域分档（可判红）
    %PY% .agents\skills\doc-sync\references\文档同步自检.py --sweep   # ③ 未登记声明方发现
    %PY% .agents\skills\doc-sync\references\文档同步自检.py --all     # ①+②（交付前必跑）
    %PY% .agents\skills\doc-sync\references\文档同步自检.py --all --sweep   # 收尾全量
    %PY% .agents\skills\doc-sync\references\文档同步自检.py --list     # 每条事实有没有机械解析器
    %PY% ... --all --json
    %PY% ... --fresh --ledger <另一份台账.json>    # 回归/负例用（不碰正本）

退出码：0 全绿 / 1 有硬失败（台账值过期 / 事实无机械解析器 / 必改档非空）/ 2 bad_args。

## 与既有脚本的分工（别重复造）

| 问题 | 谁判 |
|:--|:--|
| 文档与台账是否同一个数 | `scripts\v2\质检\事实台账.py --drift` |
| **台账与权威源是否同一个数**（本文件存在的原因） | 本脚本 `--fresh` |
| 台账结构（缺 authority / 模式无锚点 / 指针腐烂） | `scripts\v2\质检\台账体检.py`（门禁「台账体检」域） |
| BOM / 行尾族 / 真尾随空格 | `scripts\v2\质检\文档守卫.py --guard` |
| 旧值命中的**分诊与条数** | 本脚本 `--facts` / `--sweep` |

⚠️ 边界：本脚本只读；不改台账、不改文档。台账值怎么改（以及该不该改）仍由人按权威源定。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

# stdout/stderr 强制 UTF-8（与 scripts\v2\质检\ 全套同款）：
# Windows 管道/重定向下默认 locale(cp936) ⇒ 打印 ✓/✗ 会在判据之前 UnicodeEncodeError 崩掉，
# 而 rc=1 会被读成"判据判红"= 假红。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
LEDGER = ROOT / ".agents" / "state" / "事实台账.json"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")

#: 台账 `measured` 超过这么多天 ⇒ WARN（不判红：有些事实口径稳定，长期不变是正常的；
#: 判红会让仪器恒红，而"永远红的判据"会训练人忽略它 —— 见 守卫脚本.md §2）。
MAX_AGE_DAYS = 90

#: 扫描排除面 —— 与 文档守卫.py 的 EXCLUDE_PARTS 的差别只有一处，但正是致命那处：
#: **`dsh_sessions\`（会话归档）**。实测 2026-11-07：它是 1437/1516 这类海量命中的主要来源。
EXCLUDE_PARTS = (
    "\\工作区\\", "/工作区/", "\\.git\\", "/.git/", "\\报告\\", "/报告/",
    "\\_state\\", "/_state/", "\\_tmp\\", "/_tmp/", "\\node_modules\\", "/node_modules/",
    "\\dsh_sessions\\", "/dsh_sessions/",
    "\\logs\\", "/logs/",
    # `--sync` 生成的镜像：与 .agents 内容逐文件相同，重复命中无信息量
    "\\.dsh\\skills\\", "/.dsh/skills/",
    # 本技能自身含大量旧串与模式示例（命中属预期）
    "\\.agents\\skills\\doc-sync\\", "/.agents/skills/doc-sync/",
)

#: 「文档面」= `--sweep` 的扫描根。只扫真正会写结论的地方，不递归整个仓（实测 31,186 → 6,226 篇）。
DOC_SURFACE = ((".agents", True), (".dsh", True), (".", False),
               ("apps", True), ("docs", True), ("元数据", True))

#: 「现行文档」= 必改档。这些地方写着过期值就是真错，不是历史说明。
TIER1_FILES = {
    "AGENTS.md", "README.md", ".agents/README.md", ".dsh/README.md", "apps/README.md",
}
TIER1_PREFIXES = (".agents/docs/", ".agents/skills/", ".agents/prompts/")

#: 「合理保留」标记词（严）：只有上下文**真的出现**这些词，才认它是历史/禁用/对照说明。
#: ⚠️ 与 事实台账.py 的 LEGIT_MARKERS 同款取舍：宁可漏降噪（多报几条让人判），
#: 也不能过宽（把真漂移吞掉）—— 2026-10-14 曾因用泛词做子串匹配，38 处降噪里大半是真漂移。
LEGIT_MARKERS = ("当时", "历史", "此前", "原写", "原记", "旧值", "旧记", "曾", "追溯",
                 "当时口径", "登记", "已作废", "不要", "禁用", "禁止", "已失效")

CJK_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10}


# =========================================================== 台账 IO
def load_ledger(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"[bad_args] 台账不存在：{path}")
    d = json.loads(path.read_text(encoding="utf-8"))
    if int(d.get("_schema", 0)) != 1:
        raise SystemExit(f"[bad_args] 台账 _schema 应为 1，实为 {d.get('_schema')!r}")
    if not isinstance(d.get("facts"), dict) or not d["facts"]:
        raise SystemExit("[bad_args] 台账缺 facts 段或为空")
    return d


# =========================================================== ① 权威源解析器
# 设计要点：每条事实**必须**有一个机械解析器 —— 没有就判红（fail-closed）。
# 理由：`事实台账.py --check` 对"权威源需人工实测"的事实直接 SKIP，而 SKIP 在收尾时
# 与 PASS 长得一样 ⇒ 那 4 条事实自 2026-10-03/10-18 起再没人重测过（2026-11-07 实测：
# 技能数还停在 22，真值 24）。凡"每天要人判断一次"的环节要么做成判据、要么显式豁免。
# 确需人工的：在台账该条加 `"freshness_exempt": "<理由>"`，本脚本会带理由 SKIP（显式，不静默）。

def _res_lakes(_spec: dict) -> int:
    """在役 lake 数 = LAKES 注册项里 catalog 真实存在的个数（注册项 ≠ 资产）。"""
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    import lakedb  # noqa: PLC0415  （只在需要时 import，避免拖慢 --facts）
    return sum(1 for s in lakedb.LAKES.values() if Path(s.catalog).exists())


def _res_gate_count(_spec: dict) -> int:
    """门禁域数 = 门禁.py::GATES 的字面量条数（ast 解析，不 import，避免副作用）。"""
    src = (ROOT / "scripts" / "v2" / "质检" / "门禁.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "GATES":
            return len(node.value.elts)
    raise RuntimeError("门禁.py 里找不到 GATES 赋值")


def _res_pools(_spec: dict) -> int:
    """池数 = `strategy pool list` 的数据行数（表头 + 分隔线各 1 行）。"""
    exe = ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
    if not exe.exists():
        raise RuntimeError(f"制品不存在：{exe}（先 build.py build --release）")
    r = subprocess.run([str(exe), "pool", "list"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=180)
    rows = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    return max(len(rows) - 2, 0)


def _res_skills(_spec: dict) -> int:
    """技能数 = `.agents\\skills\\*\\SKILL.md` 的个数（目录名即技能名，一个技能一个 SKILL.md）。"""
    return len(list((ROOT / ".agents" / "skills").glob("*/SKILL.md")))


def _res_skill_max_lines(_spec: dict) -> int:
    """SKILL.md 行数硬上限 = 技能体检.py::MAX_LINES（AST 取常量）。"""
    src = (ROOT / "scripts" / "v2" / "质检" / "技能体检.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "MAX_LINES":
            return int(ast.literal_eval(node.value))
    raise RuntimeError("技能体检.py 里找不到 MAX_LINES 赋值")


def _res_git_md(_spec: dict) -> int:
    """git 跟踪的 .md 篇数（`-c core.quotePath=false` 防中文名被转义）。"""
    r = subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotePath=false",
                        "ls-files", "*.md"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    return len([x for x in (r.stdout or "").splitlines() if x.strip()])


def _res_xdxr_rows(_spec: dict) -> int:
    """xdxr 事件行数（duckdb 直读事实层 parquet）。慢 ⇒ 只在 --slow 时跑。"""
    import duckdb  # noqa: PLC0415
    con = duckdb.connect()
    try:
        return int(con.execute(
            "SELECT count(*) FROM read_parquet('D:/A-data/fact/xdxr/*.parquet')").fetchone()[0])
    finally:
        con.close()


def _res_expiry_types(_spec: dict) -> int:
    """过期类型数 = `references\\过期类型清单.md` 里 `| N | …` 的编号行数。

    为什么这条也要进判据：它是**本技能自己**漂移最多的一类计数（13→14→15→16 四次），
    正是「会漂移的从来不是口径，而是计数」的原始样本 —— 所以它自己也必须被机械核。
    """
    import re  # noqa: PLC0415
    p = Path(__file__).with_name("过期类型清单.md")
    n = 0
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if re.match(r"^\|\s*\d+\s*\|", ln):
            n += 1
    return n


#: 事实名 → (解析器, 人读说明)。**新增事实必须在这里加一行**，否则被判红（见文件头）。
RESOLVERS = {
    "在役lake数": (_res_lakes, "lakedb.LAKES 里 catalog 存在的个数"),
    "门禁域数": (_res_gate_count, "门禁.py::GATES 条数（ast）"),
    "池数": (_res_pools, "strategy pool list 数据行"),
    "技能数": (_res_skills, ".agents/skills/*/SKILL.md 个数"),
    "SKILL行数上限": (_res_skill_max_lines, "技能体检.py::MAX_LINES"),
    "git跟踪md数": (_res_git_md, "git ls-files '*.md' 篇数"),
    "xdxr事件行数": (_res_xdxr_rows, "duckdb count(D:/A-data/fact/xdxr/*.parquet)"),
    "过期类型数": (_res_expiry_types, "本技能 references/过期类型清单.md 的编号行数"),
}
#: 慢解析器 —— 只有 --slow 才跑；decay=grows 的本来就只报不判。
SLOW = {"xdxr事件行数"}


def _age_days(measured: str):
    try:
        return (date.today() - datetime.strptime(measured, "%Y-%m-%d").date()).days
    except Exception:  # noqa: BLE001
        return None


def _actual(k: str, spec: dict, slow: bool):
    """跑机械解析器 → (值, 错误串)。不该跑/不能跑时值返回 None。"""
    if k not in RESOLVERS or (k in SLOW and not slow):
        return None, None
    try:
        return RESOLVERS[k][0](spec), None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


def cmd_fresh(d: dict, as_json: bool, slow: bool) -> int:
    """① 台账值 ↔ 权威源。这是 `事实台账.py --check` **不做**的那一半。"""
    rows, bad = [], 0
    for k, spec in d["facts"].items():
        want = spec.get("value")
        grows = spec.get("decay") == "grows"
        exempt = spec.get("freshness_exempt")
        rec = {"fact": k, "ledger": want, "unit": spec.get("unit"),
               "measured": spec.get("measured"), "decay": spec.get("decay"),
               "status": None, "actual": None, "note": None,
               "age_days": _age_days(spec.get("measured") or "")}
        if exempt:
            rec.update(status="EXEMPT", note=exempt)
        elif k not in RESOLVERS:
            # fail-closed：没有机械解析器的事实，新鲜度无从核验 = 结构性假绿风险。
            rec.update(status="NO_RESOLVER",
                       note="该事实没有机械解析器 ⇒ 台账新鲜度无法核验；"
                            "在 文档同步自检.py::RESOLVERS 加一行，或加 freshness_exempt 显式豁免")
            bad += 1
        elif k in SLOW and not slow:
            rec.update(status="SKIP_SLOW", note="慢解析器，加 --slow 才跑；本事实 decay=grows 只报不判")
        else:
            actual, err = _actual(k, spec, slow)
            if err:
                rec.update(status="RESOLVER_ERROR", note=err)
                bad += 1
            else:
                rec["actual"] = actual
                if grows:
                    rec.update(status="GROWS", note="自然增长类，值不同不算漂移（只提示）")
                elif want is None:
                    rec.update(status="NO_VALUE", note="台账 value 为空")
                    bad += 1
                elif actual != want:
                    rec.update(status="STALE",
                               note=f"台账 {want} ≠ 权威源 {actual} ⇒ 台账过期，"
                                    f"先改 事实台账.json（值只能由权威源改）")
                    bad += 1
                else:
                    rec.update(status="OK")
        rows.append(rec)

    if as_json:
        print(json.dumps({"schema": 1, "command": "文档同步自检 --fresh",
                          "ledger": str(LEDGER), "n_bad": bad, "facts": rows},
                         ensure_ascii=False, indent=2))
        return 1 if bad else 0

    print(f"① 台账新鲜度（台账 {LEDGER}）")
    print(f"   判据：台账 value ↔ 权威源实测值；measured 超过 {MAX_AGE_DAYS} 天只 WARN\n")
    icon = {"OK": "✓", "STALE": "✗", "NO_RESOLVER": "✗", "RESOLVER_ERROR": "✗",
            "NO_VALUE": "✗", "GROWS": "○", "EXEMPT": "－", "SKIP_SLOW": "…"}
    for r in rows:
        age = r["age_days"]
        age_s = f"实测 {r['measured']}（{age} 天前）" if r["measured"] else "实测日缺失"
        print(f"  {icon.get(r['status'], '?')} {r['status']:14s} {r['fact']} = {r['ledger']} "
              f"{r['unit'] or ''}   ← {age_s}")
        if r["actual"] is not None and r["actual"] != r["ledger"]:
            print(f"      权威源实测 = {r['actual']}")
        if r["note"] and r["status"] != "OK":
            print(f"      {r['note']}")
    stale = [r for r in rows if r["status"] == "STALE"]
    if stale:
        print(f"\n  🔴 **{len(stale)} 条台账值已过期** —— 在此状态下，"
              f"`事实台账.py --drift` 的绿是**假绿**：")
        print("     它只证明『文档与台账同值』，而台账本身错了 ⇒ 文档也一起错了。")
        print("     处置顺序：先按权威源改台账 value + measured，再跑 --drift 改文档。")
    old = [r for r in rows if r["age_days"] is not None and r["age_days"] > MAX_AGE_DAYS
           and r["status"] in ("OK", "GROWS")]
    if old:
        print(f"\n  ⚠️ {len(old)} 条事实的 measured 已超 {MAX_AGE_DAYS} 天（不判红，但请顺手重测）："
              + "、".join(f"{r['fact']}({r['age_days']}d)" for r in old))
    print(f"\n判读：{'**有硬失败，逐条处置**' if bad else '台账与权威源一致'}")
    return 1 if bad else 0


# =========================================================== ②③ 命中分诊
def _num_token(txt: str):
    m = re.search(r"-?\d[\d,]*", txt)
    if m:
        return int(m.group(0).replace(",", ""))
    for ch in txt:
        if ch in CJK_DIGITS:
            return CJK_DIGITS[ch]
    return None


def _legit(spec: dict, ctx: str) -> bool:
    for k in (spec.get("known_legit") or []):
        for q in re.findall(r"[「“\"]([^」”\"]{4,})[」”\"]", k):
            if q in ctx:
                return True
        if any(mk in ctx for mk in LEGIT_MARKERS):
            return True
    return False


def _tier(rel: str) -> str:
    """必改档 = 现行文档。其余一律待判（宁多人判，不静默吞）。"""
    rel_f = rel.replace("\\", "/")
    if rel_f in TIER1_FILES:
        return "必改"
    if any(rel_f.startswith(p) for p in TIER1_PREFIXES):
        return "必改"
    return "待判"


def _read_lines(p: Path):
    try:
        return p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def iter_doc_surface():
    """`--sweep` 的扫描根：只扫真正会写结论的地方（实测 6,226 篇 / 1.8s）。"""
    for rel, rec in DOC_SURFACE:
        base = ROOT if rel == "." else ROOT / rel
        if not base.exists():
            continue
        pat = "**/*.md" if rec else "*.md"
        for p in base.glob(pat):
            s = str(p)
            if any(x in s or x.replace("\\", "/") in s for x in EXCLUDE_PARTS):
                continue
            yield p


def _hit(rec: dict, spec: dict, file_rel: str, line: int, ctx: str, parsed, bucket=None):
    """一条命中的分档落账。

    🔴 无值（模式命中但匹配串里没有计数）**只进待判，不进必改**：判据是"写了个不同的数"，
    不是"这句话提到了这件事"。用上下文兜底取数会抓到 ±40 字里的**无关数字** ——
    实测 2026-11-07：不加这条约束时，`.agents/docs/CLI清单.md:100` 这类
    「在役 lake 之间…」的句子被解析成 `None`/`1`/`61` 混进必改档，把真漂移又埋了。

    🔴 `bucket` = `--sweep` 的发现档：**永不进必改、永不影响 rc**。
    理由：全仓启发式匹配必然含序号（「在役第 8 个 lake」）、同名不同义（「门禁 15 域全绿」的历史记录）、
    无关数字（日志「上限 20000 行」）——把它们做成硬判据就是 55,210 条命中那件事的缩小版，
    只会重新训练人忽略告警。发现的正确产物是「**待判清单 + 建议补进 claims**」，
    补进 claims 之后下一次就是**声明作用域内的硬判据**（判据随人判一次而变严，不靠猜）。
    """
    if _legit(spec, ctx):
        tier = "合理保留"
    elif bucket is not None:
        tier = "待判"
    else:
        tier = "待判" if parsed is None else _tier(file_rel)
    store = rec["tiers"] if bucket is None else rec["sweep_tiers"]
    store[tier].append({"fact": rec["fact"], "file": file_rel, "line": line,
                        "tier": tier, "parsed": parsed, "text": ctx.strip()[:140]})


def _scan_file(rec: dict, spec: dict, p: Path, pats, want):
    """在一个文件里跑一组模式。返回命中数。"""
    rel = str(p.relative_to(ROOT)).replace("\\", "/")
    n = 0
    for i, ln in enumerate(_read_lines(p), 1):
        for pat in pats:
            for m in pat.finditer(ln):
                n += 1
                a, b = max(0, m.start() - 40), min(len(ln), m.end() + 40)
                ctx = ln[a:b]
                got = _num_token(m.group(0))   # 只认匹配串里的数，不用上下文兜底（见 _hit 的说明）
                if got == want:
                    rec["n_ok"] += 1
                else:
                    _hit(rec, spec, rel, i, ctx, got)
    return n


def _new_rec(k: str, want, stale) -> dict:
    return {"fact": k, "ledger": want, "ledger_stale": stale, "n_ok": 0, "claims": [],
            "tiers": {"必改": [], "待判": [], "合理保留": []},
            "sweep_tiers": {"待判": [], "合理保留": []}}


def cmd_facts(d: dict, as_json: bool, slow: bool, sweep: bool) -> int:
    """② 按台账 `claims` 的**声明作用域**重扫（可判红）；③ 可选 `--sweep` 未登记声明方发现。"""
    facts = []
    tiers = {"必改": [], "待判": [], "合理保留": []}
    sweep_totals = {"待判": [], "合理保留": []}
    sweep_rows = []
    surface = list(iter_doc_surface()) if sweep else []

    for k, spec in d["facts"].items():
        want = spec.get("value")
        if want is None or spec.get("decay") == "grows":
            continue
        actual, _err = _actual(k, spec, slow)
        stale = (actual is not None and actual != want)
        rec = _new_rec(k, want, stale)

        # ② 声明作用域：claims.file 逐处扫（claims 的本意就是"收窄扫描面"）
        declared = set()
        for c in (spec.get("claims") or []):
            f = c.get("file") or ""
            p = ROOT / f
            declared.add(p.resolve())
            pats = [re.compile(c["pattern"])]
            if not p.is_file():
                # 声明方文件不存在 = 扫描面为空 = 假归零（台账体检.py 的同名判据）
                rec["claims"].append({"file": f, "n_hit": 0, "missing": True})
                tiers["待判"].append({"fact": k, "file": f, "line": 0, "tier": "待判",
                                      "text": "声明方文件不存在（扫描面为空 = 假归零）"})
                continue
            rec["claims"].append({"file": f, "n_hit": _scan_file(rec, spec, p, pats, want)})

        # ③ 未登记声明方：全文档面扫同一批模式，跳过已声明的文件（保留守卫的全仓覆盖价值）
        if sweep:
            allpats = [re.compile(c["pattern"]) for c in (spec.get("claims") or [])]
            sw = {"fact": k, "ledger": want, "ledger_stale": stale,
                  "n_undeclared_ok": 0, "n_undeclared_off": 0, "files": {}}
            seen = set()
            for p in surface:
                if p.resolve() in declared:
                    continue
                for i, ln in enumerate(_read_lines(p), 1):
                    for pat in allpats:
                        for m in pat.finditer(ln):
                            sig = (str(p), i)
                            if sig in seen:
                                continue
                            seen.add(sig)
                            a, b = max(0, m.start() - 40), min(len(ln), m.end() + 40)
                            ctx = ln[a:b]
                            got = _num_token(m.group(0))   # 同上：不用上下文兜底
                            rel = str(p.relative_to(ROOT)).replace("\\", "/")
                            if got == want:
                                sw["n_undeclared_ok"] += 1
                                sw["files"][rel] = sw["files"].get(rel, 0) + 1
                            else:
                                sw["n_undeclared_off"] += 1
                                _hit(rec, spec, rel, i, ctx, got, bucket="sweep")
            sweep_rows.append(sw)

        for t in tiers:
            tiers[t].extend(rec["tiers"][t])
        for t in sweep_totals:
            sweep_totals[t].extend(rec["sweep_tiers"][t])
        facts.append(rec)

    n_bad = len(tiers["必改"])
    if as_json:
        print(json.dumps({"schema": 1, "command": "文档同步自检 --facts",
                          "ledger": str(LEDGER), "sweep": sweep, "n_必改": n_bad,
                          "n_待判": len(tiers["待判"]), "n_合理保留": len(tiers["合理保留"]),
                          "n_sweep_待判": len(sweep_totals["待判"]),
                          "n_sweep_合理保留": len(sweep_totals["合理保留"]),
                          "facts": facts, "sweep_rows": sweep_rows, "tiers": tiers,
                          "sweep_tiers": sweep_totals},
                         ensure_ascii=False, indent=2))
        return 1 if n_bad else 0

    print(f"② 旧值命中三档分诊（台账 {LEDGER}）")
    print("   扫描面 = 台账每条事实自己声明的 claims.file（claims 的本意就是收窄扫描面）")
    print("   排除面 = 工作区/报告/_state/_tmp/logs/node_modules/.git/**dsh_sessions**/"
          ".dsh 镜像/本技能自身")
    if sweep:
        print(f"③ 未登记声明方发现：文档面 {len(surface)} 篇（.agents/.dsh/库根/apps/docs/元数据）")
    print()
    print(f"  {'事实':16s} {'台账值':>7s} {'同值':>4s} {'声明方':>5s}  台账")
    for r in facts:
        st = "⚠️ 已过期" if r["ledger_stale"] else "✓"
        print(f"  {r['fact']:16s} {str(r['ledger']):>7s} {r['n_ok']:>4d} "
              f"{len(r['claims']):>5d}  {st}")
    stale = [r["fact"] for r in facts if r["ledger_stale"]]
    if stale:
        print(f"\n  🔴 {len(stale)} 条事实的**台账值本身已过期**（{'、'.join(stale)}）")
        print("     ⇒ 凡与它同值的文档行都不算『对』，只是**一起错**（假绿）。先修台账。")

    print("\n  分档（判据档）：")
    for t in ("必改", "待判", "合理保留"):
        items = tiers[t]
        print(f"    ● {t}：{len(items)} 条")
        if t == "合理保留":
            continue
        for x in items[:12]:
            loc = f"{x['file']}:{x['line']}" if x.get("line") else x["file"]
            print(f"        {loc}  写的是 {x.get('parsed')!r}")
        if len(items) > 12:
            print(f"        …… 其余 {len(items) - 12} 条见 --json")

    if sweep:
        print("\n  ③ 未登记声明方（发现档：**只报不判、不影响 rc**）：")
        for sw in sweep_rows:
            n_ok, n_off = sw["n_undeclared_ok"], sw["n_undeclared_off"]
            if not (n_ok or n_off):
                continue
            top = sorted(sw["files"].items(), key=lambda x: -x[1])[:3]
            print(f"    ● {sw['fact']:16s} 同值 {n_ok:>3d} 处 / 异值 {n_off:>3d} 处"
                  + (f"   最多：{', '.join(f'{f}({n})' for f, n in top)}" if top else ""))
        print(f"    异值分档：待判 {len(sweep_totals['待判'])} 条 / "
              f"合理保留 {len(sweep_totals['合理保留'])} 条")
        for x in sweep_totals["待判"][:15]:
            print(f"        {x['file']}:{x['line']}  写的是 {x.get('parsed')!r}")
        if len(sweep_totals["待判"]) > 15:
            print(f"        …… 其余 {len(sweep_totals['待判']) - 15} 条见 --json")
        print("    判读：同值的一批**建议补进该事实的 claims**（下次就变成声明作用域内的硬判据）；")
        print("          异值的逐条判一次 —— 真过期就改文档，历史陈述就写进 known_legit。")
        print("          ⚠️ 发现档故意不判红：全仓启发式必然命中序号/同名不同义/无关数字，")
        print("             做成硬判据=重现 55,210 条命中那件事，只会训练人忽略告警。")

    print(f"\n判读：{'**必改档非空，逐条改到与台账同值**' if n_bad else '必改档为空'}"
          f"；待判档 {len(tiers['待判'])} 条按 守卫脚本.md §3 四类判一次后写进 known_legit"
          f"（不是静默吞）")
    return 1 if n_bad else 0


def cmd_list(d: dict) -> int:
    print(f"台账事实的机械解析器覆盖（台账 {LEDGER}）\n")
    print(f"  {'事实':18s} {'解析器':6s} 权威源")
    miss = 0
    for k, spec in d["facts"].items():
        if k in RESOLVERS:
            print(f"  {k:18s} {'✓':6s} {RESOLVERS[k][1]}")
        elif spec.get("freshness_exempt"):
            print(f"  {k:18s} {'豁免':6s} {spec['freshness_exempt']}")
        else:
            miss += 1
            print(f"  {k:18s} {'✗ 缺':6s} —— 新鲜度无法核验（--fresh 会判红）")
    print(f"\n{'✓ 全部事实都有机械解析器' if not miss else f'✗ {miss} 条事实缺解析器'}")
    return 1 if miss else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="文档同步自检（台账新鲜度 + 命中分诊；只读）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fresh", action="store_true", help="① 台账值 ↔ 权威源实测")
    g.add_argument("--facts", action="store_true", help="② 声明作用域命中分档（可判红）")
    g.add_argument("--all", action="store_true", help="① + ②（交付前必跑）")
    g.add_argument("--list", action="store_true", help="每条事实有没有机械解析器")
    ap.add_argument("--sweep", action="store_true",
                    help="③ 附带「未登记声明方」发现（与 --facts/--all 同用；慢 ~1min）")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--slow", action="store_true", help="跑慢解析器（xdxr 全量 count）")
    ap.add_argument("--ledger", help="台账路径（缺省 .agents\\state\\事实台账.json；回归/负例用）")
    a = ap.parse_args(argv)

    global LEDGER
    if a.ledger:
        LEDGER = Path(a.ledger)
    d = load_ledger(LEDGER)
    if a.list:
        return cmd_list(d)
    if a.fresh:
        return cmd_fresh(d, a.json, a.slow)
    if a.facts:
        return cmd_facts(d, a.json, a.slow, a.sweep)
    rc1 = cmd_fresh(d, a.json, a.slow)
    print()
    rc2 = cmd_facts(d, a.json, a.slow, a.sweep)
    return max(rc1, rc2)


if __name__ == "__main__":
    sys.exit(main())
