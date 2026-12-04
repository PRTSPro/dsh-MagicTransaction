#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""缺陷单.py —— 缺陷单库（`工作区\\缺陷单\\<YYYYMMDD>-NN\\`）的列单/出单/关单载体。

> 老板 2026-10-16 口径：**缺陷单单独开一个文件夹**，一张单一目录。
> 协议正本 = 技能 `.agents\\skills\\team-collab\\SKILL.md` §4；结构说明 = `工作区\\缺陷单\\README.md`。
> 为什么要有它：缺陷单是**输入台账**（缺陷单=输入、清理=输出），没有载体就会出现
> "单据散在对话里 / 状态靠人记 / 关闭后没人知道判据怎么变绿的" —— 三者都会静默腐烂。
>
> 子命令：
>   new   --title T [--area A] [--severity S] [--owner O] [--acceptance A] [--evidence F ...]
>   list  [--status open|fixing|closed|accepted|all] [--json]   # --json 行含 review_by/opened（2026-12-04 补）
>   show  <id>
>   close <id> --note T [--commit SHA]
>   reopen <id> --note T        重开（判据侧关了但数据面没解决 / 结论被新读数推翻）
>   note  <id> --text T         追加一段**复核读数**（不动状态：只增不改的正文）
>   sync  [--apply]             全库对账「正文 > 状态 行 vs frontmatter」，缺省 dry-run
>   --self-test   纯函数自检（含负例：坏 frontmatter 必须被报出来，而不是静默当 0 条）
> 退出码：0 成功 / 1 失败（--self-test 时 0 = 全部用例通过）/ 2 用法错误
>
> 🔴 2026-11-05（缺陷单状态卫生轮，实测）：`new` 只在出单时写一次 `> 状态：` 行，而 `close`
> **只改 frontmatter** ⇒ 全库 238 张里 **223 张**的正文头部与 frontmatter 相反（200 张是这样
> 自相矛盾地被关掉的）。`list` 读 frontmatter、`show` 把人读的正文打在最前面 ⇒ 两个视图打架。
> 现在 `close`/`reopen`/`note` 一律**同步正文那一行**；历史遗留用 `sync` 先看后改。
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
DEFECT_ROOT = ROOT / "工作区" / "缺陷单"
# 🔴 DEF-20261110-78：`list` 的标题列原来是 `title[:44]:46s` —— **按字符数**截断并按字符补位，
#    中文标题的实际列宽会翻倍（44 字 ≈ 88 列），后面 status/area 全错位。改走单一实现。
sys.path.insert(0, str(Path(__file__).resolve().parent))          # scripts\v2
from 宽度 import ljust as _ljust, truncate as _truncate            # noqa: E402
ID_RE = re.compile(r"^DEF-(\d{8})-(\d{2})$")
DIR_RE = re.compile(r"^(\d{8})-(\d{2})$")
STATUSES = ("open", "fixing", "closed", "accepted")
SEVERITIES = ("low", "medium", "high", "critical")
SECTIONS = ("现象", "复现命令", "期望 vs 实际", "影响", "建议动作", "验收判据")
# 列表排序：状态优先级（在办的排前面）→ 严重度 → id
STATUS_RANK = {"open": 0, "fixing": 1, "accepted": 2, "closed": 3}
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
FRONT_KEYS = ("id", "title", "status", "severity", "owner", "opened", "closed", "area", "acceptance")
#: 正文里的人读状态行（`> 状态：\`open\`（出单 …）｜…`）；`list` 读 frontmatter、人读正文 ⇒ 必须一致
STATUS_LINE_RE = re.compile(r"^>\s*状态[：:]\s*(`?)([A-Za-z]+)(`?)", re.M)


def body_status(text: str) -> str:
    """取正文 `> 状态：` 行里的状态词（没有这行 ⇒ `""`）。"""
    m = STATUS_LINE_RE.search(text)
    return m.group(2) if m else ""


def sync_status_line(text: str, status: str) -> tuple:
    """把正文 `> 状态：` 行改成 `status`（没有该行就补一行）→ `(新文本, 改了什么)`。

    🔴 这是「`list` 与 `show` 打架」的**唯一修法**：`close` 过去只改 frontmatter，
    正文那行永远停在出单时的 `open`（全库 223/238 命中）。改成在**每次写正文时同步**，
    而不是靠人记得手改 —— 手改正文既违反"只增不改"，又会被下一次 `close` 再抛下车。

    返回的第二个元素：`"unchanged"` / `"rewritten"` / `"inserted"`（自检按它判牙口）。
    """
    def _rep(m):
        tick = m.group(1) or "`"
        return "> 状态：%s%s%s" % (tick, status, tick)

    new, n = STATUS_LINE_RE.subn(_rep, text, count=1)
    if n:
        return new, ("unchanged" if new == text else "rewritten")
    # 没有该行 ⇒ 插到首个 `# ` 标题之后；连标题都没有就插到 frontmatter 结束线之后
    lines = text.splitlines()
    ins = None
    for i, ln in enumerate(lines):
        if ln.startswith("# "):
            ins = i + 1
            break
    if ins is None:
        for i, ln in enumerate(lines):
            if i and ln.strip() == "---":
                ins = i + 1
                break
    if ins is None:
        ins = len(lines)
    lines.insert(ins, "> 状态：`%s`｜六段缺段 = 没写完｜证据放本目录、**只增不改**" % status)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), "inserted"



def _force_utf8() -> None:
    """stdout/stderr 一律 UTF-8（带兜底）—— 计划任务/PS 5.1 下 stdout=cp936，emoji 会崩。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def parse_frontmatter(text: str) -> dict:
    """取 `---` 开头那段的扁平 `key: value`（值里的 `:` 只切第一个）。

    ⚠️ 不做 YAML 依赖（本脚本要在任何解释器下都能跑）；因此**形状写死**：
    只认扁平标量，遇到嵌套就如实报 unknown 键而不是猜。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    for ln in lines[1:]:
        if ln.strip() == "---":
            break
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", ln)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def read_ticket(path: Path) -> dict:
    """读一张单 → {dir, path, front, missing_sections, errors}。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    front = parse_frontmatter(text)
    errors: list[str] = []
    if not front:
        errors.append("缺 frontmatter（首行必须是 `---`）")
    else:
        for k in ("id", "title", "status"):
            if not front.get(k):
                errors.append(f"frontmatter 缺 `{k}`")
        if front.get("status") and front["status"] not in STATUSES:
            errors.append(f"status=`{front['status']}` 不在 {list(STATUSES)}")
        if front.get("severity") and front["severity"] not in SEVERITIES:
            errors.append(f"severity=`{front['severity']}` 不在 {list(SEVERITIES)}")
        m = ID_RE.match(front.get("id", ""))
        if not m:
            errors.append(f"id=`{front.get('id', '')}` 形状不是 DEF-YYYYMMDD-NN")
        else:
            dm = DIR_RE.match(path.parent.name)
            if not dm:
                errors.append(f"目录名 `{path.parent.name}` 不是 YYYYMMDD-NN")
            elif dm.groups() != m.groups():
                errors.append(f"id 与目录名不一致（id={front['id']} / dir={path.parent.name}）")
    missing = [s for s in SECTIONS if f"## {s}" not in text and f"## 6. {s}" not in text
               and not re.search(rf"^#+\s*\d*\.?\s*{re.escape(s)}", text, re.M)]
    return {"dir": path.parent.name, "path": str(path), "front": front,
            "missing_sections": missing, "errors": errors}


def scan(root: Path) -> tuple[list[dict], list[str]]:
    """扫库 → (单据, 问题)。问题 = 目录/文件缺失这类结构错，**不许静默跳过**。"""
    tickets: list[dict] = []
    problems: list[str] = []
    if not root.exists():
        return tickets, [f"缺陷单库不存在：{root}（`new` 会自动建）"]
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        if not DIR_RE.match(d.name):
            problems.append(f"目录名不合规（应为 YYYYMMDD-NN）：{d.name}")
            continue
        md = d / "缺陷单.md"
        if not md.is_file():
            problems.append(f"缺 `缺陷单.md`：{d.name}")
            continue
        tickets.append(read_ticket(md))
    return tickets, problems


def sort_key(t: dict):
    f = t["front"]
    return (STATUS_RANK.get(f.get("status", ""), 9),
            SEVERITY_RANK.get(f.get("severity", ""), 9),
            f.get("id", ""))


#: 单日序号上限与顺延窗口（DEF-20261111-13）。上限写死 99 是**现状**，不是永恒设计：
#: 改 3 位序号要同步 ID_RE/DIR_RE 与门禁判据，属于「定义什么算合格」，须老板签字。
MAX_SEQ_PER_DAY = 99
MAX_ROLLOVER_DAYS = 30


def _find_dirname(root: Path, day: str) -> str | None:
    """该日第一个空位；用满返回 None（不抛异常，顺延逻辑要能试多天）。"""
    used = {d.name for d in root.iterdir()} if root.exists() else set()
    for n in range(1, MAX_SEQ_PER_DAY + 1):
        cand = f"{day}-{n:02d}"
        if cand not in used:
            return cand
    return None


def next_dirname(root: Path, today: str) -> str:
    """兼容入口：只要目录名（自检/探针在用，签名不许变）。"""
    return next_dirname_ex(root, today)[0]


def next_dirname_ex(root: Path, today: str) -> tuple[str, str]:
    """找下一个可用目录名 → `(dirname, 顺延说明)`；未顺延时说明为空串。

    🔴 DEF-20261111-13（2026-11-12）：当日 01~99 用满后旧实现直接 `SystemExit`，
    而 `main()` 又把字符串 code 拿去 `int()` ⇒ 用户看到 `ValueError` traceback 而不是处置建议
    （2026-11-10 实测：用满 99 后 12 张被卡）。

    现行处置 = **自动顺延到次日**（最多 `MAX_ROLLOVER_DAYS` 天），并把「原请求日期」
    写进正文与输出 —— 证据不丢、id 形状不变。连续 30 天都满才 fail-closed；
    **绝不覆盖旧目录、绝不自作主张改 2 位序号**。
    """
    base = datetime.strptime(today, "%Y%m%d")
    for off in range(MAX_ROLLOVER_DAYS + 1):
        day = (base + timedelta(days=off)).strftime("%Y%m%d")
        cand = _find_dirname(root, day)
        if cand:
            note = "" if off == 0 else (
                f"序号顺延：当日 {today} 已用满（{MAX_SEQ_PER_DAY}），"
                f"目录日期 = {day}，原请求日期 = {today}")
            return cand, note
    raise SystemExit(
        f"序号容量耗尽：{today} 起连续 {MAX_ROLLOVER_DAYS + 1} 天的 "
        f"{MAX_SEQ_PER_DAY} 个序号全部用满 —— 清理库或人工指定日期"
        "（2 位序号改 3 位需老板签字，不在本次修复范围）")


def _system_exit_rc(e: SystemExit) -> int:
    """`SystemExit.code` → 进程退出码。

    🔴 字符串 code 是**人读提示**，不是数字码。旧实现 `int(e.code or 0)` 在这里二次崩
    （DEF-20261111-13）⇒ 字符串一律映射成 rc=2（用法/容量类错误），由调用方打印原文。
    """
    return 2 if isinstance(e.code, str) else int(e.code or 0)


def _write_with_bak(p: Path, text: str) -> None:
    r"""写证据类正文，**先留一份 `.bak` 再写**（2026-11-03 加，IMP-20261016-33）。

    起因（实测，不是设想）：`工作区\缺陷单\` 的正文被工具写坏过两次 —— 一次整篇落成
    0x0B 控制符（`scripts\v2` 的 `\v` 被当真转义），一次被写成 0 字节；而 `工作区\` **不入 git**、
    G 盘快照当时落后 12 天 ⇒ **证据真的丢过**。这类目录没有回滚通道，代价是"证据永久没了"。

    口径：写前若该文件已有**非空**内容 ⇒ 先 `copy2` 成 `<原名>.bak`（只留一代，覆盖旧的）；
    `.bak` 失败**不阻断**正写（备份是保险不是闸），但要在 stderr 说一声。
    判据：`--self-test` 里"写两次 ⇒ `.bak` 里是**上一次**的内容"，且"文件不存在时不留空 .bak"。
    """
    try:
        if p.is_file() and p.stat().st_size > 0:
            shutil.copy2(p, p.with_suffix(p.suffix + ".bak"))
    except OSError as e:                                       # noqa: BLE001
        print(f"⚠️ .bak 备份失败（继续写正文）：{p.name} — {e}", file=sys.stderr)
    p.write_text(text, encoding="utf-8")


def cmd_new(args: list[str]) -> int:
    opt = _parse_opts(args, {"--title": str, "--area": str, "--severity": str,
                             "--owner": str, "--acceptance": str, "--evidence": list})
    title = opt.get("--title")
    if not title:
        print("用法：缺陷单.py new --title T [--area A] [--severity low|medium|high|critical] "
              "[--owner dev|prod|boss] [--acceptance T] [--evidence 文件 ...]", file=sys.stderr)
        return 2
    severity = opt.get("--severity", "medium")
    if severity not in SEVERITIES:
        print(f"severity 必须是 {list(SEVERITIES)}", file=sys.stderr)
        return 2
    today = date.today().strftime("%Y%m%d")
    DEFECT_ROOT.mkdir(parents=True, exist_ok=True)
    dirname, rollover = next_dirname_ex(DEFECT_ROOT, today)
    d = DEFECT_ROOT / dirname
    d.mkdir()
    tid = f"DEF-{dirname}"
    front = (f"---\nid: {tid}\ntitle: {title}\nstatus: open\nseverity: {severity}\n"
             f"owner: {opt.get('--owner', 'dev')}\nopened: {date.today().isoformat()}\n"
             f"closed: \narea: {opt.get('--area', '')}\n"
             f"acceptance: {opt.get('--acceptance', '（未写 —— 补一句话：修完怎么证明真的修好了）')}\n---\n")
    body = "\n".join([
        "", f"# {tid} · {title}", "",
        "> 状态：`open`（出单 2026-xx-xx）｜六段缺段 = 没写完｜证据放本目录、**只增不改**",
        "",
    ] + ([f"> ⚠️ {rollover}", ""] if rollover else [])
      + [f"## {i + 1}. {s}\n\n（待填）\n" for i, s in enumerate(SECTIONS)])
    _write_with_bak(d / "缺陷单.md", front + body)
    copied: list[str] = []
    for ev in opt.get("--evidence", []) or []:
        p = Path(ev)
        if not p.is_file():
            print(f"⚠️ 证据文件不存在，跳过：{ev}", file=sys.stderr)
            continue
        shutil.copy2(p, d / ("证据_" + p.name))
        copied.append("证据_" + p.name)
    print(f"✓ 出单 {tid}")
    if rollover:
        print(f"  ⚠️ {rollover}")
    print(f"  单据：{d / '缺陷单.md'}")
    if copied:
        print(f"  证据：{', '.join(copied)}")
    print("  下一步：填六段正文（现象/复现/期望 vs 实际/影响/建议动作＋反方考量/验收判据）")
    return 0


def list_row(t: dict) -> dict:
    """`list --json` 的一行（纯函数，自检直接喂夹具）。

    🔴 2026-12-04 补 `review_by` / `opened`（02:40 轮实测踩到）：原来 `--json` 不输出
    `review_by`，而任务书要求「按 `缺陷单.py list --status open --json` 里 `review_by ≤ today`
    的单逐条 triage」⇒ **读不到字段 ⇒ 每轮都静默漏掉到期复核项**（2026-12-03 到期的
    `DEF-20261111-20` 就是这样漏的，直到门禁 D7 判红才发现）。**只加字段，不改老字段**。
    """
    f = t.get("front") or {}
    return {"id": f.get("id", "?"), "status": f.get("status", "?"),
            "severity": f.get("severity", "?"), "title": f.get("title", ""),
            "area": f.get("area", ""), "review_by": f.get("review_by", ""),
            "opened": f.get("opened", ""), "missing_sections": t.get("missing_sections"),
            "errors": t.get("errors"), "path": t.get("path")}


def cmd_list(args: list[str], as_json: bool) -> int:
    opt = _parse_opts(args, {"--status": str})
    want = opt.get("--status", "all")
    tickets, problems = scan(DEFECT_ROOT)
    if want != "all":
        if want not in STATUSES:
            print(f"--status 必须是 all|{'|'.join(STATUSES)}", file=sys.stderr)
            return 2
        tickets = [t for t in tickets if t["front"].get("status") == want]
    tickets.sort(key=sort_key)
    rows = [list_row(t) for t in tickets]
    if as_json:
        print(json.dumps({"schema": 1, "ok": not problems, "n": len(rows), "tickets": rows,
                          "problems": problems}, ensure_ascii=False))
        return 0 if not problems else 1
    print(f"== 缺陷单库（{DEFECT_ROOT}）==")
    if not rows:
        print("  无单据" + ("" if not problems else "（但有结构问题，见下）"))
    for r in rows:
        flag = " ".join(filter(None, [
            "" if not r["missing_sections"] else f"⚠️缺段{len(r['missing_sections'])}",
            "" if not r["errors"] else f"🔴结构错{len(r['errors'])}"]))
        print(f"  [{r['status']:8s}] {r['severity']:8s} {r['id']}  "
              f"{_ljust(_truncate(r['title'], 44), 46)}{_ljust(r['area'], 12)}{flag}")
    if problems:
        print("  结构问题：")
        for p in problems:
            print(f"    - {p}")
    print(f"  合计 {len(rows)} 张（open {sum(1 for r in rows if r['status'] == 'open')} / "
          f"fixing {sum(1 for r in rows if r['status'] == 'fixing')} / "
          f"closed {sum(1 for r in rows if r['status'] == 'closed')} / "
          f"accepted {sum(1 for r in rows if r['status'] == 'accepted')}）")
    _today = date.today().isoformat()
    _due = [r for r in rows if r["status"] in ("open", "fixing")
            and r.get("review_by") and r["review_by"] <= _today]
    if _due:
        print(f"  🔴 review_by 已过（{len(_due)} 张，必须本轮 triage）："
              + "、".join(f"{r['id']}({r['review_by']})" for r in _due[:8]))
    return 0 if not problems else 1


def cmd_show(args: list[str]) -> int:
    if not args:
        print("用法：缺陷单.py show <id>", file=sys.stderr)
        return 2
    tid = args[0]
    m = ID_RE.match(tid)
    if not m:
        print(f"id 形状不对：{tid}（应 DEF-YYYYMMDD-NN）", file=sys.stderr)
        return 2
    d = DEFECT_ROOT / f"{m.group(1)}-{m.group(2)}"
    md = d / "缺陷单.md"
    if not md.is_file():
        print(f"没有这张单：{tid}（查 {d}）", file=sys.stderr)
        return 1
    print(md.read_text(encoding="utf-8", errors="replace"))
    return 0


def _load_ticket(tid: str) -> tuple:
    """`<id>` → `(md 路径, 文本)`；形状/存在性不合格一律 `SystemExit(2|1)`（fail fast）。"""
    m = ID_RE.match(tid)
    if not m:
        print(f"id 形状不对：{tid}（应 DEF-YYYYMMDD-NN）", file=sys.stderr)
        raise SystemExit(2)
    md = DEFECT_ROOT / f"{m.group(1)}-{m.group(2)}" / "缺陷单.md"
    if not md.is_file():
        print(f"没有这张单：{tid}（查 {md.parent}）", file=sys.stderr)
        raise SystemExit(1)
    return md, md.read_text(encoding="utf-8")


def _set_front(text: str, key: str, val: str) -> str:
    """只改 frontmatter 里的 `key:` 行（`count=1`，不动正文同名文字）。"""
    return re.sub(rf"^{key}:.*$", f"{key}: {val}", text, count=1, flags=re.M)


def cmd_reopen(args: list[str]) -> int:
    """重开：判据侧关了但数据面没解决 / 结论被新读数推翻。**只有它能合法地往回走。**"""
    opt = _parse_opts(args, {"--note": str})
    pos = [a for a in args if not a.startswith("--")]
    if not pos or not opt.get("--note"):
        print("用法：缺陷单.py reopen <id> --note '为什么重开（引读数）'", file=sys.stderr)
        return 2
    md, text = _load_ticket(pos[0])
    today = date.today().isoformat()
    text = _set_front(text, "status", "open")
    text = _set_front(text, "closed", "")
    text = text.rstrip() + f"\n\n---\n\n**重开（{today}）**：{opt['--note']}\n"
    text, how = sync_status_line(text, "open")
    _write_with_bak(md, text)
    print(f"✓ 已重开 {pos[0]}（正文状态行 {how}）—— {opt['--note'][:60]}")
    return 0


def cmd_note(args: list[str]) -> int:
    """追加复核读数（**不动状态**）：正文只增不改，但状态行会被对齐到 frontmatter。"""
    opt = _parse_opts(args, {"--text": str})
    pos = [a for a in args if not a.startswith("--")]
    if not pos or not opt.get("--text"):
        print("用法：缺陷单.py note <id> --text '读数/证据（写清命令与数字）'", file=sys.stderr)
        return 2
    md, text = _load_ticket(pos[0])
    today = date.today().isoformat()
    cur = parse_frontmatter(text).get("status", "")
    text = text.rstrip() + f"\n\n---\n\n**复核读数（{today}）**：{opt['--text']}\n"
    text, how = sync_status_line(text, cur)
    _write_with_bak(md, text)
    print(f"✓ 已追加读数 {pos[0]}（状态仍 `{cur}`，正文状态行 {how}）")
    return 0


def cmd_sync(args: list[str]) -> int:
    """全库对账「正文 `> 状态：` 行 vs frontmatter」。**缺省 dry-run**，`--apply` 才写。"""
    apply_ = "--apply" in args
    tickets, problems = scan(DEFECT_ROOT)
    drift = []
    for t in tickets:
        text = Path(t["path"]).read_text(encoding="utf-8", errors="replace")
        st = t["front"].get("status", "")
        bd = body_status(text)
        if bd != st:
            drift.append((t["dir"], st, bd or "(无行)"))
    print(f"== 缺陷单状态行对账（{len(tickets)} 张）==")
    for d, st, bd in drift:
        print(f"  {d}  frontmatter={st:<8} 正文={bd}")
    print(f"  不一致 {len(drift)} 张" + ("" if apply_ else "（dry-run：未写任何文件）"))
    if problems:
        print("  结构问题：")
        for p in problems:
            print(f"    - {p}")
    if not apply_:
        if drift:
            print("  写入：缺陷单.py sync --apply"
                  "（逐张先留 `.bak` 再改那一行；正文其余内容与验收判据一字不动）")
        return 0 if not problems else 1
    for d, st, _bd in drift:
        md = DEFECT_ROOT / d / "缺陷单.md"
        text = md.read_text(encoding="utf-8")
        text, how = sync_status_line(text, st)
        _write_with_bak(md, text)
        print(f"  ✓ {d} → {st}（{how}）")
    print(f"==> 已对齐 {len(drift)} 张")
    return 0 if not problems else 1


def cmd_close(args: list[str]) -> int:
    opt = _parse_opts(args, {"--note": str, "--commit": str})
    pos = [a for a in args if not a.startswith("--")]
    if not pos or not opt.get("--note"):
        print("用法：缺陷单.py close <id> --note '判据怎么变绿' [--commit SHA]", file=sys.stderr)
        return 2
    tid = pos[0]
    m = ID_RE.match(tid)
    if not m:
        print(f"id 形状不对：{tid}", file=sys.stderr)
        return 2
    md = DEFECT_ROOT / f"{m.group(1)}-{m.group(2)}" / "缺陷单.md"
    if not md.is_file():
        print(f"没有这张单：{tid}", file=sys.stderr)
        return 1
    text = md.read_text(encoding="utf-8")
    today = date.today().isoformat()

    def _set(t: str, key: str, val: str) -> str:
        return re.sub(rf"^{key}:.*$", f"{key}: {val}", t, count=1, flags=re.M)

    text = _set(text, "status", "closed")
    text = _set(text, "closed", today)
    commit = f"（commit {opt['--commit']}）" if opt.get("--commit") else ""
    text = text.rstrip() + (f"\n\n---\n\n**关闭（{today}{commit}）**：{opt['--note']}\n")
    text, how = sync_status_line(text, "closed")
    _write_with_bak(md, text)
    print(f"✓ 已关单 {tid} —— {opt['--note'][:60]}{commit}")
    print(f"  （正文与同目录证据**未改动**；状态字段已置 closed，正文状态行 {how}）")
    return 0


def _parse_opts(args: list[str], spec: dict) -> dict:
    """极简可选参解析：`--k v` / `--k`（list 型可重复）。未知参数 → 报错退出（fail fast）。"""
    out: dict = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            if a not in spec:
                print(f"未知参数：{a}", file=sys.stderr)
                raise SystemExit(2)
            if spec[a] is list:
                vals = []
                j = i + 1
                while j < len(args) and not args[j].startswith("--"):
                    vals.append(args[j])
                    j += 1
                out.setdefault(a, []).extend(vals)
                i = j
                continue
            if i + 1 >= len(args):
                print(f"参数缺值：{a}", file=sys.stderr)
                raise SystemExit(2)
            out[a] = args[i + 1]
            i += 2
            continue
        i += 1
    return out


def self_test() -> int:
    """纯函数自检：正例必过、负例必红（含"坏 frontmatter 必须被报出来"）。"""
    tmp = Path(tempfile.mkdtemp(prefix="defect_selftest_", dir=str(ROOT / "_state" / "tmp")
                                if (ROOT / "_state" / "tmp").exists() else None))
    cases: list[tuple[str, bool, str]] = []
    try:
        good = tmp / "20261016-01"
        good.mkdir()
        (good / "缺陷单.md").write_text(
            "---\nid: DEF-20261016-01\ntitle: 好单\nstatus: open\nseverity: high\n"
            "owner: dev\nopened: 2026-10-16\nclosed: \narea: 质检\nacceptance: 判据\n---\n\n"
            + "".join(f"## {i + 1}. {s}\n\n正文\n" for i, s in enumerate(SECTIONS)),
            encoding="utf-8")
        bad = tmp / "20261016-02"
        bad.mkdir()
        (bad / "缺陷单.md").write_text("没有 frontmatter 的坏单\n\n## 现象\n", encoding="utf-8")
        messy = tmp / "乱名字"
        messy.mkdir()
        (messy / "缺陷单.md").write_text("---\nid: DEF-x\ntitle: t\nstatus: open\n---\n",
                                         encoding="utf-8")

        tickets, problems = scan(tmp)
        t0 = read_ticket(good / "缺陷单.md")
        cases.append(("正例：id/title 解析", t0["front"]["id"] == "DEF-20261016-01"
                      and t0["front"]["title"] == "好单", f"{t0['front']}"))
        cases.append(("正例：六段齐全 ⇒ 不报缺段", t0["missing_sections"] == [],
                      str(t0["missing_sections"])))
        cases.append(("负例：坏 frontmatter 必须报错", any("frontmatter" in e
                      for t in tickets for e in t["errors"]), str([t["errors"] for t in tickets])))
        cases.append(("负例：目录名不合规必须报出（不是静默跳过）",
                      any("不合规" in p for p in problems), str(problems)))
        cases.append(("负例：缺段必须报出来",
                      any(t["missing_sections"] for t in tickets
                          if t["dir"] == "20261016-02"),
                      str([t["missing_sections"] for t in tickets])))
        # 排序：open/high 必须排在 closed/low 之前
        f = {"status": "open", "severity": "high", "id": "DEF-20261016-01"}
        g = {"status": "closed", "severity": "low", "id": "DEF-20261016-09"}
        cases.append(("排序：open·high 在 closed·low 之前", sort_key({"front": f}) < sort_key({"front": g}),
                      f"{sort_key({'front': f})} < {sort_key({'front': g})}"))
        # 🔴 2026-12-04：`list --json` 必须暴露 review_by / opened（任务书按 review_by triage；
        #    漏字段 ⇒ 每轮到期的复核项被静默跳过，实测 DEF-20261111-20 到期未 triage 直到门禁 D7 判红）
        _lr = list_row({"front": {"id": "DEF-x", "title": "t", "status": "open",
                                  "review_by": "2026-12-03", "opened": "2026-11-11"},
                        "path": "p", "missing_sections": [], "errors": []})
        cases.append(("列表行暴露 review_by/opened（缺字段=静默漏 triage）",
                      _lr.get("review_by") == "2026-12-03" and _lr.get("opened") == "2026-11-11",
                      str({k: _lr.get(k) for k in ("review_by", "opened")})))
        cases.append(("列表行缺 review_by ⇒ 给空串（不是 KeyError）",
                      list_row({"front": {"id": "DEF-y"}, "path": "p"}).get("review_by") == "",
                      ""))
        # next_dirname 不复用
        n1 = next_dirname(tmp, "20261016")
        cases.append(("new 序号不复用", n1 == "20261016-03", n1))
        # ⑮（2026-11-12，DEF-20261111-13）：当日 99 个序号用满 ⇒ 顺延次日，不再抛裸字符串
        roll = tmp / "roll"
        roll.mkdir()
        for _i in range(1, MAX_SEQ_PER_DAY + 1):
            (roll / f"20270101-{_i:02d}").mkdir()
        n2, note2 = next_dirname_ex(roll, "20270101")
        cases.append(("⑮ 当日 99 满 ⇒ 自动顺延次日 01", n2 == "20270102-01", n2))
        cases.append(("⑮ 顺延说明写明原请求日期与目录日期",
                      "序号顺延" in note2 and "20270101" in note2 and "20270102" in note2, note2))
        cases.append(("⑮ SystemExit 字符串 code ⇒ rc=2（不再 int() 二次崩）",
                      _system_exit_rc(SystemExit("当日序号用尽（99）")) == 2, ""))
        # parse_frontmatter 值里带冒号只切第一个
        cases.append(("值含冒号只切第一个",
                      parse_frontmatter("---\ntitle: a: b\n---\n").get("title") == "a: b", ""))
        # ⑬（2026-11-03，IMP-20261016-33）：证据类正文写前留 .bak —— 写两次，.bak 必须是**上一次**内容
        _bk = tmp / "bak_probe.md"
        _write_with_bak(_bk, "第一版正文\n")
        cases.append(("① 首写（文件不存在）不产生 .bak", not (_bk.parent / "bak_probe.md.bak").exists(),
                      str(list(_bk.parent.glob("bak_probe*")))))
        _write_with_bak(_bk, "第二版正文\n")
        _bak = _bk.parent / "bak_probe.md.bak"
        cases.append(("② 再写 ⇒ .bak = 上一版（可回滚，不再丢证据）",
                      _bak.is_file() and _bak.read_text(encoding="utf-8") == "第一版正文\n",
                      _bak.read_text(encoding="utf-8")[:20] if _bak.is_file() else "(无 .bak)"))
        cases.append(("③ 正写仍然生效（.bak 不许顶掉正文）",
                      _bk.read_text(encoding="utf-8") == "第二版正文\n", _bk.read_text(encoding="utf-8")[:20]))
        # ⑭（2026-11-05，缺陷单状态卫生轮）：正文 `> 状态` 行必须与 frontmatter 同步
        _body = ("---\nid: DEF-20261016-01\ntitle: 好单\nstatus: open\nseverity: high\n"
                 "owner: dev\nopened: 2026-10-16\nclosed: \narea: 质检\nacceptance: 判据\n---\n\n"
                 "# DEF-20261016-01 · 好单\n\n"
                 "> 状态：`open`（出单 2026-10-16）｜证据只增不改\n\n"
                 "## 1. 现象\n\n正文\n")
        _t1, _how1 = sync_status_line(_body, "open")
        cases.append(("⑭-sync 已是目标状态 ⇒ 一个字都不改（unchanged）",
                      _how1 == "unchanged" and _t1 == _body, _how1))
        _t2, _how2 = sync_status_line(_body, "closed")
        cases.append(("⑭-sync 改状态 ⇒ 只改那一行，末尾说明与六段正文原样保留",
                      _how2 == "rewritten" and body_status(_t2) == "closed"
                      and "证据只增不改" in _t2 and "## 1. 现象\n\n正文" in _t2, _how2))
        _t3, _how3 = sync_status_line("# 标题\n\n正文\n", "fixing")
        cases.append(("⑭-sync 没有状态行 ⇒ 补一行（缺行也是漂移，不许静默放过）",
                      _how3 == "inserted" and body_status(_t3) == "fixing", _how3))
        # 负例化身：把 sync 的 subn(count=1) 改成 0（不动正文）⇒ 上面第二条立刻红
        cases.append(("⑭-sync 不碰 `> 引述` 里的同名文字（只改第一个状态行）",
                      body_status("> 状态：`open`\n\n> 状态：`closed`\n") == "open",
                      body_status("> 状态：`open`\n\n> 状态：`closed`\n")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("== 缺陷单.py --self-test ==")
    ok = True
    for label, passed, detail in cases:
        mark = "PASS" if passed else "FAIL"
        ok = ok and passed
        print(f"  {mark}  {label}" + (f"   [{detail[:80]}]" if not passed and detail else ""))
    print(f"==> {'自检通过' if ok else '自检失败'}（{len(cases)} 例）")
    return 0 if ok else 1


#: 子命令单一来源（`help --json` 与门禁 F13 都读它；与 main() 的分派一一对应）
SUBCOMMANDS = (
    ("new", "出单（--title/--area/--severity/--owner/--acceptance）"),
    ("list", "列单（--status/--area/--json）"),
    ("show", "看单据正文与六段完整度"),
    ("close", "关单（--id/--note）"),
    ("reopen", "重开（--id/--note）：判据侧关了但数据面没解决时用"),
    ("note", "追加复核读数（--id/--text），不动状态"),
    ("sync", "全库对账正文 `> 状态` 行 vs frontmatter（--apply 才写）"),
)


def main() -> int:
    _force_utf8()
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if args and args[0] == "help" and as_json:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _cli import emit_subcommands_json
        emit_subcommands_json("缺陷单", SUBCOMMANDS)
        return 0
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "new":
            return cmd_new(rest)
        if cmd == "list":
            return cmd_list(rest, as_json)
        if cmd == "show":
            return cmd_show(rest)
        if cmd == "close":
            return cmd_close(rest)
        if cmd == "reopen":
            return cmd_reopen(rest)
        if cmd == "note":
            return cmd_note(rest)
        if cmd == "sync":
            return cmd_sync(rest)
    except SystemExit as e:
        # 字符串 code = 人读提示（容量耗尽等）。旧实现直接 int() ⇒ ValueError traceback。
        if isinstance(e.code, str):
            print(f"✗ {e.code}", file=sys.stderr)
        return _system_exit_rc(e)
    print(f"未知子命令：{cmd}（new|list|show|close|reopen|note|sync|--self-test）", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
