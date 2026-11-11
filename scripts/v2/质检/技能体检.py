# -*- coding: utf-8 -*-
"""技能体检 / 同步 —— 技能库（.agents/skills ↔ .dsh/skills）的固定体检口

背景（2026-09-30 事故）：3 个技能（strategy-dev / backtest-cli / backup-cli）在 DSH 里
**静默不可用** —— 根因是 frontmatter 的 YAML 双引号标量里出现 Windows 路径反斜杠
（`unknown escape sequence`）或未转义的内层双引号（`bad indentation of a mapping entry`）。
加载器只跳过、不报错，Agent 侧表现为「skill 未注册」，白白多读一遍源码。
本工具把这类问题变成**可检测、可修复、可验收**的固定检查。

检查项：
  ① frontmatter 可解析（严格校验 + 命中已知两种失败模式时给出精确位置与修法）
  ② 必填键（name/description）、name 与目录名一致、长度上限（目录预算）
  ③ 结构：SKILL.md 行数上限、references/ 引用完整性（不许悬空引用）
  ④ 镜像一致性：`.dsh/skills` 是否为 `.agents/skills` 的逐文件一致镜像

用法：
    python 技能体检.py                # 人读表格
    python 技能体检.py --json         # 机器接口（envelope schema=1）
    python 技能体检.py --sync         # 把 .agents/skills 镜像到 .dsh/skills（正本 → Harness 根）
    python 技能体检.py --check        # 只验一致性（不一致 rc=1，供收尾自检/CI）

退出码：0 全过 / 1 有硬失败（frontmatter 不可解析、镜像不一致） / 2 bad_args / 3 error
"""
from __future__ import annotations

# ── stdout/stderr 编码兜底（Windows 管道下按 locale cp936，打印 ✓/✗ 会 UnicodeEncodeError）──
import sys as _sys_enc
for _s in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))          # scripts\v2
from 宽度 import ljust as _ljust, rjust as _rjust                     # noqa: E402

ROOT = Path(r"E:\A-data")
CANON = ROOT / ".agents" / "skills"        # 内容正本（入 git、跨 Agent 通用）
MIRROR = ROOT / ".dsh" / "skills"           # Harness 侧镜像（DSH 与 .agents 双根都会被发现，同名自动去重）
KEY_RE = re.compile(r"^(name|description|whenToUse):\s*(.*)$")
# 引用完整性：捕获"references 前的一整段路径"，再判是本地引用还是跨技能全路径
REF_RE = re.compile(r"([\w\\/.:\u4e00-\u9fff\- ]*references[\\/][\w\u4e00-\u9fff\-. ]+\.md)")
# description 预算 = **DSH 技能目录（catalog）的硬上限 500 字符**
#（`@deepseek-ai/dsh-tool-skill` 的 DEFAULT_CATALOG_DESCRIPTION_MAX_LENGTH = 500，
#  超出部分被截成「前 497 字 + ...」，而模型只看到 catalog ⇒ 500~600 曾是无反馈静默区；
#  2026-10-19 收窄：当时 daily-review 572 / log-cli 526 / fut-cli 517 三例已被截断）。
MAX_DESC = 500
# whenToUse **不进 catalog**（同一渲染路径只取 description）⇒ 触发词必须写进 description；
# 本阈值只防"写得失控"，不代表可发现性。
MAX_WHEN = 600
#: 收集「仍写着无效 whenToUse」的技能名（汇总成**一条** WARN 用；逐条打 21 行会训练人忽略告警）
_WHEN_UNUSED: list[str] = []
# ── SKILL.md 行数预算（**两档**：WARN 提示精简 / MAX 硬上限判红）──────────────────
# 🔴 2026-10-26（DEF-20261026-19，**老板明确拍板**）：硬上限 120 → **300**。
#   起因：22 个技能里 **10 个正好卡在 120**、2 个 119 —— 那不是"刚好写满"，是**被压到天花板**，
#   "铁律 + 路由 + 常见坑一句话"被迫拆成 2~3 个 references，读一份技能要先跳文件。
#   🔴 这是**放宽判据**，按项目纪律必须有老板签字：本单 `工作区\缺陷单\20261026-19\缺陷单.md`
#    §5「老板已拍板，属放宽，留痕在此」即签字依据；本改动**只此一处放宽**，其余判据未动。
# 为什么还要 WARN 档：老板要的是"允许写到 300"，不是"鼓励都写到 300"。
# 🔴 2026-10-30 补口径（老板当日追问「为什么还在做 120 行限制」）：120 是**提示线**，
#    **不是目标、不是判据**。看到 WARN 只该问"这段是不是真该下沉"，**不许**为了消掉 WARN 把
#    操作必需的命令/判据/陷阱赶进 references（那会让读者多跳 1~2 个文件），也不许压成超长单行。
#   没有中间档 ⇒ 120→300 等于**取消一切精简引导**，22 个技能很可能一起长到 250+；
#   对照教训 = `AGENTS.md` 曾涨到 836 行 / 122 KB（每次会话先烧十几万字符）。
#   故：**120 从"告警线"原样保留为 WARN**（比旧判据更宽松，不构成"顺手变严"的偷渡）。
WARN_LINES = 120         # 超过只提示「考虑下沉 references」，不判红
MAX_LINES = 300          # 超过判红（硬边界保留 —— 带自检的负例见 judge_lines / --self-test）

# 技能在别处的**手工副本**（2026-10-01 review #57 纳入自动校验）：(副本相对路径, 正本相对 CANON 路径)
EXTRA_COPIES = [
    (r"apps\sim_train\mtw.skill.md", r"mtw\SKILL.md"),
]


def _frontmatter(text: str):
    """返回 (frontmatter 文本, 错误信息)；无 frontmatter 时 fm 为 None。"""
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    if not m:
        return None, "缺 frontmatter（须以 --- 开头、--- 结束）"
    return m.group(1), None


def _lint_scalar(key: str, raw: str, lineno: int):
    """校验单个标量：命中已知失败模式即报错（不引入 YAML 依赖，规则针对事故形）。"""
    errs = []
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        inner = raw[1:-1]
        if re.search(r"\\[A-Za-z]", inner):
            errs.append(f"第 {lineno} 行 {key}: 双引号标量内含反斜杠转义（如 E:\\A-data）"
                        " → YAML unknown escape sequence；改单引号或把路径写成正斜杠")
        # 未转义的内层双引号：去掉合法转义 \" 后仍出现 " 即为未转义
        inner_wo_esc = re.sub(r'\\"', "", inner)
        if '"' in inner_wo_esc:
            errs.append(f"第 {lineno} 行 {key}: 双引号标量内含未转义的双引号"
                        " → YAML 提前收尾（bad indentation / mapping entry）；改单引号")
    if raw.startswith("'") and raw.count("'") % 2:
        errs.append(f"第 {lineno} 行 {key}: 单引号标量内 ' 须写成 ''（当前奇偶不配）")
    return errs


def judge_desc(dlen: int) -> 'tuple[list[str], list[str]]':
    """`description` 预算 → (errors, warnings)。

    🔴 500 是 **Harness 硬上限**（`@deepseek-ai/dsh-tool-skill` 的
    `DEFAULT_CATALOG_DESCRIPTION_MAX_LENGTH`）：超出即被截成「前 497 字 + …」，
    而模型只看得到 catalog ⇒ 后段触发词等于没写。所以它不是风格建议，是**判红线**。
    2026-10-30 由 WARN 改为 FAIL（**变严**，不受"放宽"授权约束）：改前是 WARN，
    于是 `daily-review` 涨到 578、`log-cli` 526、`fut-cli` 517 而门禁全绿 ——
    正是"无反馈静默区"的老毛病（与 2026-10-01 行数 100/120 静默区同型）。
    """
    if dlen > MAX_DESC:
        return ([f"description {dlen} 字 > Harness catalog 硬上限 {MAX_DESC}"
                 f"（超出部分被截断，后段触发词模型看不见 ⇒ 改写而不是拼接）"], [])
    return ([], [])


def judge_lines(nlines: int) -> 'tuple[list[str], list[str]]':
    """SKILL.md 行数判据 → (errors, warnings)。

    **纯函数**（不读盘）⇒ `--self-test` 直接喂数字就能自证两块都活着：
    301 ⇒ 红 / 150 ⇒ 只 WARN / 120 ⇒ 静默 / 20 ⇒ 静默（反向控制）。

    🔴 语义变更（DEF-20261026-19，老板 2026-10-26 拍板）：**120 → WARN、300 → FAIL**。
    改前是"120 只 WARN、没有硬上限"—— 即旧实现的"上限"其实**不会让门禁变红**，
    这正是 10 个技能敢集体顶格的原因；现在把硬边界补上（**这一半是变严**，不受"放宽"授权约束）。
    """
    if nlines > MAX_LINES:
        return ([f"SKILL.md {nlines} 行 > 硬上限 {MAX_LINES}（DEF-20261026-19 的硬边界；"
                 f"把高频段下沉 references/ 或拆技能，别把 SKILL.md 写成文档）"], [])
    if nlines > WARN_LINES:
        return ([], [f"SKILL.md {nlines} 行 > {WARN_LINES}（**WARN 档：提示线不是目标** —— "
                     f"硬上限是 {MAX_LINES}，120~{MAX_LINES} 完全允许；只有**真的**是背景/案例/长表格才下沉 "
                     f"references，**别为凑 120 把操作必需内容赶走、也别压成超长单行**）"])
    return ([], [])


def self_test() -> int:
    """`--self-test`：**行数两档**的正负例自证（DEF-20261026-19，离线毫秒级）。

    为什么把 120 / 300 两个数**写死在这里**：本判据的语义就是"谁想再动预算，必须显式改两处"。
    常量改了而这里没改 ⇒ 本自检当场红（= 逼一次显式决定 + 留下 diff），
    不允许"阈值被顺手调大而没人发现"（这正是 DEF-20261026-19 出单的原因）。

    产物：纯函数档位穿越 8 例（行数 6 + description 2）+ 真路径 3 例（造 301 行 / 150 行 /
    description 501 字的夹具目录跑 `audit_skill`）。
    """
    fails: list[str] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond or not detail else f"   [{detail}]"))
        if not cond:
            fails.append(name)

    print(f"[自检] 行数预算 WARN_LINES={WARN_LINES} / MAX_LINES={MAX_LINES}")
    chk("阈值常量 WARN_LINES == 120", WARN_LINES == 120, f"实际 {WARN_LINES}")
    chk("阈值常量 MAX_LINES == 300", MAX_LINES == 300, f"实际 {MAX_LINES}")
    chk("两档不倒挂（WARN < MAX）", WARN_LINES < MAX_LINES)

    # ① 纯函数：档位穿越
    chk("20 行 ⇒ 无红无警（反向控制）", judge_lines(20) == ([], []), str(judge_lines(20)))
    chk("120 行 ⇒ 无红无警（旧上限值现为静默）", judge_lines(120) == ([], []), str(judge_lines(120)))
    e150, w150 = judge_lines(150)
    chk("150 行 ⇒ 只 WARN 不判红", (not e150) and len(w150) == 1, f"errors={e150} warns={w150}")
    e300, w300 = judge_lines(300)
    chk("300 行 ⇒ 不判红（硬上限含等号）", (not e300) and len(w300) == 1, f"errors={e300} warns={w300}")
    e301, w301 = judge_lines(301)
    chk("301 行 ⇒ 判红且不重复告警", len(e301) == 1 and not w301, f"errors={e301} warns={w301}")

    # ①b description 预算（500 = Harness catalog 硬上限；2026-10-30 由 WARN 改 FAIL）
    chk(f"description {MAX_DESC} 字 ⇒ 不判红（含等号）", judge_desc(MAX_DESC) == ([], []),
        str(judge_desc(MAX_DESC)))
    e_d, w_d = judge_desc(MAX_DESC + 1)
    chk(f"description {MAX_DESC + 1} 字 ⇒ 判红且不重复告警", len(e_d) == 1 and not w_d,
        f"errors={e_d} warns={w_d}")

    # ② 真路径：造夹具技能目录，`audit_skill` 必须点名该技能
    import shutil as _shutil

    from 路径 import tempdir                      # 共享层：绝不落仓根（DEF-20261021-01）
    base = Path(tempdir("技能体检_selftest"))
    made: list[Path] = []
    try:
        def _fixture(name: str, nlines: int, desc: str = "自检夹具") -> Path:
            d = base / name
            d.mkdir(parents=True, exist_ok=True)
            made.append(d)
            body = "\n".join(f"L{i}" for i in range(max(nlines - 4, 0)))
            (d / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: '{desc}'\n---\n{body}\n", encoding="utf-8")
            return d / "SKILL.md"

        p301 = _fixture("zz_selftest_301", MAX_LINES + 1)
        got = len(p301.read_text(encoding="utf-8").splitlines())
        chk(f"夹具行数真的是 {MAX_LINES + 1}", got == MAX_LINES + 1, f"实际 {got}")
        r301 = audit_skill(p301)
        chk("301 行夹具 ⇒ audit_skill 判 FAIL 并点名该技能",
            (r301["ok"] is False) and any("硬上限" in e for e in r301["errors"])
            and r301["name"] == "zz_selftest_301", str(r301["errors"])[:200])

        p150 = _fixture("zz_selftest_150", 150)
        r150 = audit_skill(p150)
        chk("150 行夹具 ⇒ audit_skill 不判红、只给 WARN 档提示",
            (r150["ok"] is True) and any("WARN 档" in w for w in r150["warnings"]),
            f"ok={r150['ok']} errors={r150['errors']} warns={r150['warnings']}"[:240])

        p_desc = _fixture("zz_selftest_desc", 10, desc="x" * (MAX_DESC + 1))
        rd = audit_skill(p_desc)
        chk(f"{MAX_DESC + 1} 字 description 夹具 ⇒ audit_skill 判 FAIL 并点名",
            (rd["ok"] is False) and any("硬上限" in e for e in rd["errors"]),
            str(rd["errors"])[:200])
    finally:
        for d in made:
            _shutil.rmtree(d, ignore_errors=True)

    print(f"[自检] {'通过 ✓' if not fails else '失败 ✗ ' + str(len(fails)) + ' 例'}")
    return 0 if not fails else 1


def audit_skill(p: Path):
    name = p.parent.name
    text = p.read_text(encoding="utf-8")
    errs, warns = [], []
    fm, ferr = _frontmatter(text)
    if ferr:
        errs.append(ferr)
        return {"name": name, "ok": False, "errors": errs, "warnings": warns}
    lines = fm.split("\n")
    keys, vals = {}, {}
    for i, ln in enumerate(lines, start=2):
        m = KEY_RE.match(ln.strip()) if ln.strip() and not ln.startswith((" ", "\t")) else None
        if not m:
            continue
        k, raw = m.group(1), m.group(2).trim() if hasattr(m.group(2), "trim") else m.group(2).strip()
        # 2026-10-19 新增：**双引号标量一律告警**（本仓约定 frontmatter 标量用单引号）。
        # 起因：data-cli/free-source-data 的 whenToUse 用双引号，当时内容里没有 Windows 路径 ⇒
        # _lint_scalar 的既有规则（只看转义/内层引号）**结构性地看不见**它；
        # 一旦有人往里面加 `E:\...` 就变成 2026-09-30 那三例「加载器静默跳过、技能不存在」。
        if raw.startswith('"') and raw.endswith('"'):
            warns.append(f"第 {i} 行 {k}: 用了双引号标量（本仓约定单引号；双引号内含 Windows 反斜杠"
                         "或未转义内层引号会让 YAML 解析失败、加载器静默跳过）")
        keys[k] = i
        vals[k] = raw
        errs.extend(_lint_scalar(k, raw, i))
    for k in ("name", "description"):
        if k not in keys:
            errs.append(f"缺必填键 {k}")
    if "name" in vals:
        nm = vals["name"].strip("\"'")
        if nm != name:
            errs.append(f"name（{nm}）与目录名（{name}）不一致 —— 加载器按目录名索引，会查不到")
    dlen = len(vals.get("description", ""))
    _e_desc, _w_desc = judge_desc(dlen)          # 500 是 Harness 硬上限 ⇒ 判红（judge_desc 单一来源）
    errs.extend(_e_desc)
    warns.extend(_w_desc)
    # 🔴 **`whenToUse` 是无效字段**（2026-10-24 用 `dsh-skill-creator` 的 `validate.mjs` 实测）：
    #    DSH 的 catalog 与加载包装器**只渲染 `description`**，`whenToUse` 存了但**哪里都不显示**
    #    ⇒ 写在里面的触发词等于没写（`.agents\docs\技能体系.md` L62 早有这条结论，
    #      但 21 个技能还在写）。判据从"检查长度"改成"提示删除"，
    #      并**汇总成一条**（逐条打 21 行会训练人忽略告警）。
    if vals.get("whenToUse"):
        _WHEN_UNUSED.append(name)
    nlines = len(text.splitlines())
    _e_lines, _w_lines = judge_lines(nlines)     # 阈值与档位只在 judge_lines 里定义（单一来源）
    errs.extend(_e_lines)
    warns.extend(_w_lines)
    # 引用完整性：doc-sync 这类技能会**跨技能**引用别人的 references\x.md（按名字，不带路径），
    # 故判据取"该引用文件在任一技能里存在"= 有效；全仓都不存在 = 真悬空（改名/删除未同步）。
    known_refs = {f.name for s in CANON.iterdir() if s.is_dir()
                  for f in (s / "references").glob("*.md")} if CANON.exists() else set()
    local_refs = {f.name for f in (p.parent / "references").glob("*.md")}
    # 2026-10-02：本条告警的文案是"若指他技能请写明技能名"，但原实现**从不检查有没有写名字**
    # —— `crypto-cli` 写了「data-cli 技能的 references\日更十步.md」仍被判跨技能告警（假阳性）。
    # 现在按文案兑现：匹配点**前 60 字**内出现任一技能名 = 已写明出处 → 不再告警（仍参与悬空检查）。
    sibling = sorted((s.name for s in CANON.iterdir() if s.is_dir()), key=len, reverse=True) \
        if CANON.exists() else []
    for m in REF_RE.finditer(text):
        ref = m.group(1)
        rel = ref.strip().split("references", 1)[1].lstrip("\\/")
        if rel not in known_refs:
            errs.append(f"悬空引用 references/{rel}（全仓技能内均无此文件）")
        elif rel not in local_refs:
            lead = text[max(0, m.start() - 60):m.start()]
            if not any(s in lead for s in sibling):
                warns.append(
                    f"跨技能引用 references/{rel}（本技能无此文件；若指他技能请写明技能名）")
    return {"name": name, "ok": not errs, "errors": errs, "warnings": warns,
            "lines": nlines, "desc_len": dlen,
            # `when_len` 保留字段（下游 JSON 消费者兼容），但**不再参与判据**（DSH 不渲染 whenToUse）
            "when_len": len(vals.get("whenToUse", ""))}


def extra_copies_state():
    """技能在**别处**的手工副本是否与正本一致 → (是否一致, 差异明细)。

    2026-10-01 全项目 review #57：`apps/sim_train/mtw.skill.md` 是 mtw 技能的第三副本
    （AGENTS.md 要求"改完两边同步"），但它既不在 `.agents/skills` 也不在 `.dsh/skills`，
    **不在任何自动校验范围内** —— 同步只靠纪律。此处把它纳入体检（与镜像检查同一把尺：
    sha256 逐文件比对），不一致即硬失败。
    """
    diffs = []
    for rel_copy, rel_canon in EXTRA_COPIES:
        cp, cn = ROOT / rel_copy, CANON / rel_canon
        if not cn.exists():
            diffs.append(f"正本缺失 {rel_canon}")
            continue
        if not cp.exists():
            diffs.append(f"副本缺失 {rel_copy}（正本 {rel_canon} 存在）")
            continue
        if hashlib.sha256(cp.read_bytes()).digest() != hashlib.sha256(cn.read_bytes()).digest():
            diffs.append(f"副本与正本不一致 {rel_copy} ≠ {rel_canon}")
    return (not diffs), diffs


def mirror_state():
    """逐文件比对 .agents/skills 与 .dsh/skills → (是否一致, 差异明细)。"""
    diffs = []
    if not CANON.exists():
        return False, ["正本目录不存在"]
    for skill in sorted(p for p in CANON.iterdir() if p.is_dir()):
        for f in sorted(skill.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(CANON)
            mf = MIRROR / rel
            if not mf.exists():
                diffs.append(f"缺镜像 {rel}")
            elif hashlib.sha256(f.read_bytes()).digest() != hashlib.sha256(mf.read_bytes()).digest():
                diffs.append(f"内容不一致 {rel}")
    return (not diffs), diffs


def _retry(fn, times: int = 5, wait: float = 0.25):
    """exFAT 上「删目录后立刻重建」会偶发 WinError 5（拒绝访问）—— 小退避重试即可。"""
    import time
    last = None
    for i in range(times):
        try:
            return fn()
        except PermissionError as e:      # WinError 5
            last = e
            time.sleep(wait * (i + 1))
    raise last


def do_sync() -> int:
    """**逐文件镜像**（不用 rmtree+copytree：exFAT 上删目录后立即重建会 WinError 5）。"""
    if not CANON.exists():
        print("正本目录不存在:", CANON)
        return 1
    _retry(lambda: MIRROR.mkdir(parents=True, exist_ok=True))
    n_files = n_skills = 0
    for skill in sorted(p for p in CANON.iterdir() if p.is_dir()):
        n_skills += 1
        for f in sorted(skill.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(CANON)
            dst = MIRROR / rel
            _retry(lambda d=dst: d.parent.mkdir(parents=True, exist_ok=True))
            _retry(lambda s=f, d=dst: shutil.copy2(s, d))
            n_files += 1
        # 清镜像侧多余文件（正本已删）
        mdst = MIRROR / skill.name
        if mdst.exists():
            for f in sorted(mdst.rglob("*")):
                if f.is_file() and not (CANON / f.relative_to(MIRROR)).exists():
                    _retry(lambda p=f: p.unlink())
    print(f"已镜像 {n_skills} 个技能 / {n_files} 个文件：{CANON} → {MIRROR}")
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("技能体检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="技能体检/同步（.agents/skills ↔ .dsh/skills）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sync", action="store_true", help="把 .agents/skills 镜像到 .dsh/skills")
    ap.add_argument("--check", action="store_true", help="只验镜像一致性（不一致 rc=1）")
    ap.add_argument("--self-test", action="store_true",
                    help="行数预算两档的正负例自证（301 必红 / 150 只 WARN），离线毫秒级")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.sync:
        return do_sync()
    skills = [audit_skill(p) for p in sorted(CANON.glob("*/SKILL.md"))] if CANON.exists() else []
    same, diffs = mirror_state()
    copies_ok, copy_diffs = extra_copies_state()
    if args.check:
        ok = same and copies_ok and all(s["ok"] for s in skills)
        print(json.dumps({"schema": 1, "ok": ok, "mirror": same, "diffs": diffs[:20],
                          "copies_ok": copies_ok, "copy_diffs": copy_diffs[:20],
                          "skills": [s["name"] for s in skills]}, ensure_ascii=False))
        return 0 if ok else 1
    errors = [f"{s['name']}: {e}" for s in skills for e in s["errors"]]
    warns = [f"{s['name']}: {w}" for s in skills for w in s["warnings"]]
    if _WHEN_UNUSED:
        warns.append(
            f"{len(_WHEN_UNUSED)} 个技能仍写着 `whenToUse`（**DSH 不渲染它**，只有 `description` 参与触发）"
            f" ⇒ 把独有触发词并进 description 后删掉该行：{', '.join(sorted(_WHEN_UNUSED)[:8])}"
            + ("…" if len(_WHEN_UNUSED) > 8 else ""))
    errors += copy_diffs          # 手工副本与正本不一致 = 硬失败（见 extra_copies_state）
    if args.json:
        print(json.dumps({"schema": 1, "ok": not errors and same, "command": "技能体检",
                          "data": {"skills": skills, "mirror_ok": same, "mirror_diffs": diffs,
                                   "copies_ok": copies_ok, "copy_diffs": copy_diffs,
                                   "errors": errors, "warnings": warns}}, ensure_ascii=False, indent=1))
    else:
        print(f"{_ljust('技能', 16)} {_rjust('行数', 4)} {_rjust('desc', 5)} "
              f"{_rjust('when', 5)}  状态")
        for s in skills:
            flag = "OK" if s["ok"] else "FAIL"
            print(f"{_ljust(s['name'], 16)} {s.get('lines', 0):4d} {s.get('desc_len', 0):5d} "
                  f"{s.get('when_len', 0):5d}  {flag}")
        print(f"\n镜像（.agents → .dsh）: {'一致' if same else '不一致'}")
        for d in diffs[:20]:
            print("   -", d)
        print(f"手工副本（apps/sim_train/mtw.skill.md 等）: {'一致' if copies_ok else '不一致'}")
        for d in copy_diffs[:20]:
            print("   -", d)
        if errors:
            print("\n硬失败:")
            for e in errors:
                print("   ✗", e)
        if warns:
            print("\n提示:")
            for w in warns:
                print("   ⚠️", w)
    return 0 if (not errors and same) else 1


if __name__ == "__main__":
    sys.exit(main())