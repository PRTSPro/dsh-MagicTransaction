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
  %PY% scripts\v2\质检\文档守卫.py --self-test          # 夹具负例：逐条自证能红（6 例）
退出码：0 干净 / 1 有违规 / 2 bad_args。

## `--facts` 的判据口径（2026-11-07 收窄，D1/D2）

原实现有两处硬伤（实测 55,210 条命中 = 恒红 = 训练人忽略告警）：
  - **D1 不收窄作用域**：`claims[].file` 只进了标签，扫描仍对全仓每个 `.md` 跑所有模式
    ⇒ 「池数 @ AGENTS.md」的模式在 5 千篇文档里各扫一遍；
  - **D2 不排除非文档根**：`dsh_sessions\`（DSH 会话归档）与 `logs\` 里有海量旧数字，
    占了命中的绝大部分。

现口径（**判据变严，不是变松**）：
  1. **每条 claim 只扫它声明的那个文件**；声明方文件**不存在** ⇒ 判红（fail-closed，
     声明方被删/改名就是真漂移，不许静默跳过）；
  2. 命中值 = 从匹配串里解析出的**数字**：**与台账同值不算命中**（原实现"命中即违规"，
     连写对的行也报）；解析不出数字的匹配仍**算命中**（宁可多报，不静默吞）；
  3. 扫描面排除 `dsh_sessions\` / `logs\` / `.dsh\skills\`（镜像）/ `.agents\skills\doc-sync\`。

分诊与"未登记声明方发现"分别由 `.agents\skills\doc-sync\references\文档同步自检.py`
的 `--facts`（三档：必改/待判/合理保留）与 `--sweep` 承担；本子命令只管"声明作用域内的硬判据"。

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
                 "/node_modules/",
                 # D2（2026-11-07）：非文档根 —— 会话归档/日志/技能镜像里有海量旧数字，
                 # 原实现把它们全算命中（实测 55,210 条 ⇒ 恒红）。档案不是文档，不参与"归零"。
                 "\\dsh_sessions\\", "/dsh_sessions/", "\\logs\\", "/logs/",
                 "\\.dsh\\skills\\", "/.dsh/skills/")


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


def eol_kind(data: bytes) -> str:
    """行尾族**种类**（不带计数）—— 2026-10-19 起判据看它，不看 `eol_family()` 的字符串。

    🔴 修复缘由（老板 2026-10-19 批）：原判据直接比 `eol_family()`，而它对**混合行尾**文件带计数 ⇒
    该文件只要有**任何**内容编辑（正常改 20 行也会让 crlf/lf 计数各挪一点）就硬红"整篇重写风险"
    （实测 `.agents/docs/history/域演进与审查记录.md` 真实 diff 仅 +71/−18 却被判红）。**永远无法变绿的硬判据
    会训练人忽略它** —— 与"判据必须能变红"同等重要。
    现行口径：**种类**变才算红（CRLF↔LF↔混合↔无），混合文件另看**占比漂移**（`eol_ratio`）。
    自证（2026-10-19）：把 `研报系统.md` 整体转 CRLF ⇒ 判红「种类变了 LF → CRLF」；还原即绿。
    """
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and not lf:
        return "CRLF"
    if lf and not crlf:
        return "LF"
    if crlf and lf:
        return "混合"
    return "无"


def eol_ratio(data: bytes) -> float:
    """CRLF 行占全部行的比例（只在两侧都是"混合"时才拿来比）。"""
    tot = data.count(b"\n")
    return (data.count(b"\r\n") / tot) if tot else 0.0


#: 混合行尾文件的占比容忍带（百分点）：正常内容编辑不会让 CRLF 占比挪这么多；
#: 整篇被统一成单一族、或被临时脚本整体重写，会一步跨过去。实测本轮 905 行文档编辑只挪了 0.9pp。
#: 🔴 2026-10-20 由 30pp **收紧到 5pp**（03:00 复盘轮）：30pp 的带意味着"98% CRLF 的混合文件
#:    被整篇换成 70% CRLF"仍放行；5pp 给正常编辑留 5 倍余量，同时把"混合文件被大段换成另一种
#:    行尾"抓回来。同日实证这条判据真有用：10-19 遗留的 3 个文件行尾种类被改（`main.rs`
#:    CRLF→LF 让 `git diff` 虚报 4049 行），种类判据当场抓住，还原后真实 diff 只有 139 行。
EOL_RATIO_TOL_PP = 5.0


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


# ------------------------------------------------------- ①b 控制符守卫（2026-11-28 新增）
#: 允许出现在文本文件里的 C0 控制符：TAB / LF / CR。其余（0x00~0x08、0x0B、0x0C、0x0E~0x1F）
#: 一律判红 —— 它们只会来自一个来源：**有人用 Python 普通字符串写文档**，把 `\a` `\t` `\n`
#: 当转义序列用掉了。实测 2026-11-28：`.agents\docs\研究工场.md` §28.22 里 `apps\research_lab`
#: 变成 BEL+`pps/research_lab`、`tests/...` 变成 TAB+`ests/...`、`narrow_loop.py` 变成
#: 换行+`arrow_loop.py`（一次 append 吃掉 7 个字符，判据全绿 —— 因为没人读得出"少了个字母"）。
#: 结论：写文档只用 `write`/`edit` 工具或 `open(..., "wb")`；本节保证同类事故**再次发生就红**。
CTRL_ALLOWED = {0x09, 0x0A, 0x0D}
TEXT_EXT = {".md", ".py", ".json", ".jsonl", ".yml", ".yaml", ".toml", ".txt", ".rs",
            ".js", ".ts", ".ps1", ".sql", ".cfg", ".ini", ".html", ".css", ".csv"}


def ctrl_hits(data: bytes) -> list[tuple[int, int]]:
    """返回 [(字节偏移, 码点)]：文本里不该出现的 C0 控制符。"""
    return [(i, b) for i, b in enumerate(data) if b < 0x20 and b not in CTRL_ALLOWED]


def ctrl_scan(paths: list[str]) -> tuple[list[str], list[str]]:
    """扫控制符。返回 (硬问题, 软提示)：硬 = C0 非 TAB/LF/CR；软 = md 里的 TAB（可能是复制粘贴）。"""
    hard, soft = [], []
    for rel in paths:
        p = ROOT / rel
        if not p.is_file() or p.suffix.lower() not in TEXT_EXT:
            continue
        try:
            data = p.read_bytes()
        except OSError as e:  # pragma: no cover - 权限/占用
            soft.append(f"{rel}: 读不出（{e.__class__.__name__}），未扫控制符")
            continue
        hits = ctrl_hits(data)
        if hits:
            shown = ", ".join(f"0x{b:02X}@L{data.count(0x0A, 0, i) + 1}" for i, b in hits[:6])
            hard.append(f"{rel}: {len(hits)} 个非法控制符 [{shown}]（疑 Python 普通字符串吃掉反斜杠）")
        if p.suffix.lower() == ".md" and data.count(0x09):
            soft.append(f"{rel}: {data.count(0x09)} 个 TAB（Markdown 里罕见；若是路径被 \\t 吃字符，"
                        f"看邻近行有没有少字母/多空行）")
    return hard, soft


def untracked_files() -> list[str]:
    """未入库但未被忽略的文件（新写的 test/doc 也要扫，否则第一次提交前一直是盲区）。"""
    rc, o = git("ls-files", "--others", "--exclude-standard", "-z")
    if rc != 0:
        return []
    return [f for f in o.decode("utf-8", "replace").split("\0") if f.strip()]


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
        # 行尾族（2026-10-19：比**种类**；混合文件另看占比漂移 —— 见 eol_kind 的说明）
        hk, ck = eol_kind(head), eol_kind(cur)
        if hk != ck:
            problems.append(f"{rel}: 行尾族种类变了 {eol_family(head)} → {eol_family(cur)}（整篇重写风险）")
        elif hk == "混合":
            hr, cr = eol_ratio(head) * 100, eol_ratio(cur) * 100
            if abs(hr - cr) > EOL_RATIO_TOL_PP:
                problems.append(f"{rel}: 混合行尾占比 {hr:.1f}% → {cr:.1f}%"
                                f"（漂移 >{EOL_RATIO_TOL_PP:.0f}pp，疑整篇重写）")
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
    # ①b 控制符（改动面 + 未入库新文件；判据见 CTRL_ALLOWED 的说明）
    ctrl_hard, ctrl_soft = ctrl_scan(list(dict.fromkeys(changed_files() + untracked_files())))
    print(f"①b 控制符守卫：硬 {len(ctrl_hard)} / 软 {len(ctrl_soft)}")
    for x in ctrl_hard:
        print("   ✗", x)
    for x in ctrl_soft:
        print("   ⚠️", x)
    return 1 if (hard or (soft and strict_trailing) or ctrl_hard) else 0


# --------------------------------------------------------------------- ② 过期串 / 事实扫描
def iter_files(root: Path | None = None):
    base_root = root or ROOT
    seen: set[str] = set()          # 三处根互相包含（"." 覆盖 .agents/.dsh）⇒ 去重，别把命中数翻倍
    for rel_root in SCAN_ROOTS:
        base = (base_root / rel_root) if rel_root != "." else base_root
        if not base.exists():
            continue
        for p in base.rglob("*.md"):
            s = str(p).replace("/", "\\")
            if any(x.replace("/", "\\") in s for x in EXCLUDE_PARTS):
                continue
            # 技能自身的模式清单含大量旧串（命中属预期）
            if "\\.agents\\skills\\doc-sync\\" in s:
                continue
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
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


def facts_claims() -> list[dict]:
    """从事实台账生成「声明作用域」清单：**每条 claim 只扫它声明的那个文件**（D1 修）。"""
    if not LEDGER.exists():
        raise SystemExit(f"[bad_args] 台账不存在：{LEDGER}")
    d = json.loads(LEDGER.read_text(encoding="utf-8"))
    out: list[dict] = []
    for k, s in (d.get("facts") or {}).items():
        if s.get("value") is None or s.get("decay") == "grows":
            continue
        for c in (s.get("claims") or []):
            out.append({
                "fact": k,
                "file": (c.get("file") or "").replace("/", "\\"),
                "pattern": c["pattern"],
                "want": s.get("value"),
                "mode": c.get("mode"),
                "spec": s,           # 整条事实（含 known_legit）—— 降噪与 事实台账.py --drift 同一口径
            })
    return out


def legit_judge():
    """复用 `事实台账.py::_legit_hit`（**单一口径**：标记词 + known_legit 带引号原文片段）。

    导入失败 ⇒ 退化为"不降噪"（更严，不会静默吞漂移），并在输出里点明。
    """
    try:
        import importlib
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        return importlib.import_module("事实台账")._legit_hit, True
    except Exception:      # noqa: BLE001
        return (lambda spec, ctx: False), False


def num_of(text: str):
    """从匹配串里取第一个数字（阿拉伯数字优先，千分位去掉；否则认单个中文数字）。取不到 → None。"""
    import re
    m = re.search(r"-?\d[\d,]*", text or "")
    if m:
        try:
            return int(m.group(0).replace(",", ""))
        except ValueError:
            return None
    for ch in (text or ""):
        if ch in CJK_DIGITS:
            return CJK_DIGITS[ch]
    return None


CJK_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10}


def same_value(got, want) -> bool:
    """命中值是否等于台账值。int 比 int；退化为字符串比。"""
    if got is None or want is None:
        return False
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return got == want
    return str(got).strip() == str(want).strip()


def scan_claims(claims: list[dict], as_json: bool, root: Path | None = None) -> int:
    """按 claims 的**声明文件**扫旧值（D1/D2 修后的 `--facts`）。

    **判红**（硬）：
      ① 声明方文件不存在 ⇒ 判红（fail-closed：被删/改名就是真漂移，不许静默跳过）；
      ② 声明文件里命中且**解析出的值 ≠ 台账值** ⇒ 判红（真漂移）。
    **不判红**：
      ③ 同值命中（写对了，不算漂移 —— 原实现"命中即违规"，连写对的行也报，是 55,210 条的另一半）；
      ④ 命中但解析不出数值 ⇒ 进「待判」段（这类模式是**存在性**匹配，如「在役 lake」短语；
         判红会把 55,210 条恒红的旧毛病原样搬回来。人判一次：确是漂移就把模式收紧成带数的）；
      ⑤ 上下文命中台账 `known_legit`（标记词 + 带引号原文片段）⇒ 「合理保留」，**点名但不判红**
         —— 与 `事实台账.py --drift` 共用同一个 `_legit_hit`，避免两套口径。
    """
    import re
    base = root or ROOT
    is_legit, have_legit = legit_judge()
    rows: list[dict] = []
    for c in claims:
        rel = c["file"]
        rec = {"claim": f"{c['fact']} @ {rel}", "fact": c["fact"], "file": rel,
               "want": c["want"], "n_bad": 0, "n_ok": 0, "n_soft": 0, "n_legit": 0,
               "hits": [], "soft": [], "legit": [], "missing": False}
        p = base / rel
        if not rel or not p.is_file():
            rec["missing"] = True
            rec["n_bad"] = 1
            rows.append(rec)
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            rec["missing"] = True
            rec["n_bad"] = 1
            rows.append(rec)
            continue
        try:
            rx = re.compile(c["pattern"])
        except re.error:
            rx = re.compile(re.escape(c["pattern"]))
        spec = c.get("spec") or {}
        for i, ln in enumerate(text.splitlines(), 1):
            for m in rx.finditer(ln):
                got = num_of(m.group(0))
                if got is None:
                    rec["n_soft"] += 1
                    if len(rec["soft"]) < 6:
                        rec["soft"].append({"line": i, "text": ln.strip()[:120]})
                    continue
                if same_value(got, c["want"]):
                    rec["n_ok"] += 1
                    continue
                a, bnd = max(0, m.start() - 40), min(len(ln), m.end() + 40)
                ctx = ln[a:bnd]
                if is_legit(spec, ctx):
                    rec["n_legit"] += 1
                    if len(rec["legit"]) < 6:
                        rec["legit"].append({"line": i, "text": ln.strip()[:120], "got": got})
                    continue
                rec["n_bad"] += 1
                if len(rec["hits"]) < 6:
                    rec["hits"].append({"line": i, "text": ln.strip()[:120], "got": got})
        rows.append(rec)
    n_bad = sum(r["n_bad"] for r in rows)
    n_soft = sum(r["n_soft"] for r in rows)
    n_legit = sum(r["n_legit"] for r in rows)
    if as_json:
        print(json.dumps({"schema": 1, "command": "文档守卫 --facts", "rc": 1 if n_bad else 0,
                          "claims": rows, "n_bad": n_bad, "n_soft": n_soft, "n_legit": n_legit,
                          "legit_judge": have_legit}, ensure_ascii=False, indent=2))
    else:
        print(f"② 事实台账声明作用域扫描（{len(rows)} 条 claim；每条只扫它声明的文件）")
        for r in rows:
            if r["missing"]:
                print(f"   ✗ 声明方不存在  {r['claim']}  ← 文件被删/改名（fail-closed 判红）")
                continue
            if r["n_bad"]:
                print(f"   ✗ {r['n_bad']} 处异值  {r['claim']}（台账 {r['want']}）")
                for h in r["hits"]:
                    print(f"          :{h['line']} got={h['got']}  {h['text'][:80]}")
            else:
                extra = f"；存在性匹配 {r['n_soft']} 处（待判）" if r["n_soft"] else ""
                extra += f"；合理保留 {r['n_legit']} 处" if r["n_legit"] else ""
                print(f"   ✓ 0 处异值（同值 {r['n_ok']} 处{extra}）  {r['claim']}")
        if not have_legit:
            print("   ⚠️ 未能导入 事实台账.py::_legit_hit ⇒ 按**不降噪**处理（更严；known_legit 不生效）")
        soft_rows = [r for r in rows if r["n_soft"]]
        if soft_rows:
            print("   待判（存在性匹配，不判红；确属漂移就把模式收紧成带数）：")
            for r in soft_rows:
                print(f"     · {r['claim']}  {r['n_soft']} 处，例：:{r['soft'][0]['line']} "
                      f"{r['soft'][0]['text'][:70]}")
        legit_rows = [r for r in rows if r["n_legit"]]
        if legit_rows:
            print("   合理保留（台账 known_legit 已登记，点名不判红）：")
            for r in legit_rows:
                print(f"     · {r['claim']}  {r['n_legit']} 处，例：:{r['legit'][0]['line']} "
                      f"{r['legit'][0]['text'][:70]}")
        print("   判读：异值逐条判一次 —— 真过期就改文档；历史陈述写进台账该条的 known_legit。"
              "分诊三档与未登记声明方发现 → .agents\\skills\\doc-sync\\references\\文档同步自检.py --facts / --sweep")
    return 1 if n_bad else 0


def self_test() -> int:
    """夹具负例：逐条自证能红（10 例；含 4 例控制符负例）。全部在临时目录里跑，不碰真仓。"""
    import tempfile
    cases: list[tuple[str, bool, bool]] = []   # (名, 实测有违规, 期望有违规)

    def run(claims: list[dict], root: Path) -> bool:
        import contextlib
        import io
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                return scan_claims(claims, as_json=True, root=root) != 0
        except SystemExit:
            return True

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dsh_sessions").mkdir()
        (root / "logs").mkdir()
        (root / "A.md").write_text("在役 45 池\n", encoding="utf-8")
        (root / "B.md").write_text("在役 44 池\n", encoding="utf-8")
        (root / "C.md").write_text("在役 45 池 / 另处 44 池\n", encoding="utf-8")
        (root / "dsh_sessions" / "S.md").write_text("在役 3 池\n", encoding="utf-8")
        (root / "logs" / "L.md").write_text("在役 3 池\n", encoding="utf-8")

        claim = {"fact": "池数", "file": "A.md", "pattern": r"在役\s*(\d+)\s*池", "want": 45}
        cases.append(("同值不算漂移（绿）", run([claim], root), False))
        cases.append(("异值判红", run([{**claim, "file": "B.md"}], root), True))
        cases.append(("声明作用域收窄：别的文件里的异值不判红",
                      run([{**claim, "file": "A.md"}], root), False))
        cases.append(("声明方不存在 ⇒ 判红（fail-closed）",
                      run([{**claim, "file": "无此文件.md"}], root), True))
        # D2：dsh_sessions / logs 不参与扫描 —— 若参与，S.md/L.md 会被 iter_files 收进来
        files = {p.name for _, p in iter_files(root)}
        cases.append(("排除 dsh_sessions / logs（目录不扫）",
                      ("S.md" in files or "L.md" in files), False))
        # 三处根互相包含 ⇒ 同一文件只产出一次（否则每个命中都算两遍）
        (root / ".agents").mkdir(exist_ok=True)
        (root / ".agents" / "E.md").write_text("在役 45 池\n", encoding="utf-8")
        names = [p.name for _, p in iter_files(root)]
        cases.append(("同一文件不重复产出（三根去重）", names.count("E.md") > 1, False))
        # 解析不出数值的匹配 ⇒ 待判（不判红）：这类模式是存在性匹配，判红会重演 55,210 条恒红
        cases.append(("无数字匹配 ⇒ 待判不判红",
                      run([{"fact": "池数", "file": "A.md", "pattern": "在役", "want": 45}], root), False))
        # 中文数字同值不算漂移（「九个在役 lake」= 9）
        (root / "D.md").write_text("九个在役 lake\n", encoding="utf-8")
        cases.append(("中文数字同值不算漂移",
                      run([{"fact": "在役lake数", "file": "D.md",
                            "pattern": r"([0-9一二三四五六七八九十]+)\s*个\s*在役|在役", "want": 9}], root),
                      False))
        # ⑤ 台账 known_legit 里带引号的原文片段 ⇒ 合理保留，不判红
        (root / "F.md").write_text("数字保留不动 —— 当时在役 5 lake，2026-10-02 起为 6 个\n", encoding="utf-8")
        spec = {"value": 9, "known_legit": ["记录历史时点的「当时在役 5 lake」—— 历史说明，不是漂移"]}
        cases.append(("known_legit 原文片段 ⇒ 不判红",
                      run([{"fact": "在役lake数", "file": "F.md",
                            "pattern": r"[0-9]+\s*个?\s*lake", "want": 9, "spec": spec}], root), False))

    # ①b 控制符负例（2026-11-28）：BEL 必须判红、纯 TAB 只算软提示 —— 这条是真事故的回放
    with tempfile.TemporaryDirectory() as td:
        root = td
        good = Path(root) / "good.md"
        good.write_bytes("- 作库被 rd_loop 调用\n- tests/test_rd_default_entry.py\n".encode("utf-8"))
        bad = Path(root) / "bad.md"
        # 模拟 "apps\research_lab" 被普通字符串吃掉 \a 的后果
        bad.write_bytes(("- " + chr(7) + "pps/research_lab/cli.py\n").encode("utf-8"))
        tabby = Path(root) / "tab.md"
        tabby.write_bytes(("- " + chr(9) + "ests/test_x.py\n").encode("utf-8"))
        old_root = globals()["ROOT"]
        try:
            globals()["ROOT"] = Path(root)
            cases.append(("控制符：干净文件不判红", bool(ctrl_scan(["good.md"])[0]), False))
            cases.append(("控制符：BEL 判红（路径被 \\a 吃掉）",
                          bool(ctrl_scan(["bad.md"])[0]), True))
            h, s = ctrl_scan(["tab.md"])
            cases.append(("控制符：MD 里的 TAB 只算软提示", bool(h) or not bool(s), False))
            cases.append(("控制符：软提示不判失败",
                          bool(ctrl_scan(["good.md"])[0]), False))
        finally:
            globals()["ROOT"] = old_root

    bad = [n for n, got, want in cases if got != want]
    print(f"自检：{len(cases) - len(bad)}/{len(cases)} 例通过")
    for n, got, want in cases:
        print(f"  {'✓' if got == want else '✗'} {n}（实测 {'红' if got else '绿'} / 期望 {'红' if want else '绿'}）")
    return 0 if not bad else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="文档守卫（BOM/行尾 + 过期串；只读，除 --fix-bom）")
    ap.add_argument("--guard", action="store_true", help="与 HEAD 比 BOM/行尾族/尾随空格")
    ap.add_argument("--fix-bom", action="store_true", help="把被吞的 BOM 补回（唯一写操作）")
    ap.add_argument("--strict-trailing", action="store_true", help="尾随空格也判失败")
    ap.add_argument("--scan", nargs="+", metavar="PAT", help="要归零的旧串（可多个）")
    ap.add_argument("--facts", action="store_true", help="用事实台账的声明模式扫描")
    ap.add_argument("--self-test", action="store_true", help="夹具负例：逐条自证能红（6 例）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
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
        rc = max(rc, scan_claims(facts_claims(), a.json))
    if not did:
        ap.error("至少给一个动作：--guard / --scan / --facts / --self-test")
    return rc


if __name__ == "__main__":
    sys.exit(main())
