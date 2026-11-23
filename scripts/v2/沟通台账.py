#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""沟通台账.py —— 幕僚模式（`staff`）的跨会话需求台账载体。

> 老板 2026-11-02 令：新增第三个预设「幕僚模式」—— 老板的唯一接口，只做沟通/派单/汇报。
> 为什么要有它：**跨会话记忆**。老板说"上次那个事怎么样了"时，幕僚必须先读到
> 「老板原话 / 我的理解 / 派了谁 / 证据在哪 / 老板怎么反馈」，而不是靠猜或靠翻聊天记录。
> 协议正本 = 技能 `.agents\\skills\\staff-mode\\SKILL.md` §5。
>
> 数据布局（一需求一目录，与缺陷单同型）：
>   `工作区\\沟通台账\\<YYYYMMDD>-NN\\台账.md`   ← frontmatter + 七段固定正文
> 它是幕僚**唯一的写操作**（预设的 `tool-fs` 只读）⇒ 所有记录必须能过这个 CLI。
>
> 子命令：
>   new    --title T --raw R [--understood U] [--kind dev|prod|mixed|answer]
>   list   [--status S] [--json]
>   show   <id> [--json]
>   update <id> [--status S] [--understood U] [--dispatch "名字|mode|任务"]
>                [--evidence P] [--report T] [--feedback T] [--note T]
>                ⚠️ `--dispatch`/`--evidence`/`--report`/`--feedback`/`--note` **可重复给**（多条累积）；
>                   `--status`/`--understood` 仍是单值（set 语义）。
>                   （2026-11-08 修：此前一律覆盖式取值 ⇒ 连发 3 条 `--dispatch` 只记最后 1 条）
>   close  <id> --result T
> 🔴 2026-11-23（WAIT-20261122-04）：`kind ∈ {dev, mixed}` 的台账置 done（`update --status done`
>    或 `close`）前，必须已写**实际派单**（分派段不再只有「（尚未派单）」）且正文里有
>    **产物绝对路径**（`X:\…` 或 `\\server\…`）；缺任一项 ⇒ rc=1 拒绝写入并逐项说明缺什么。
>    **无 `--force`、不批量改写历史 done 台账**（放宽判据须老板拍板；只对新写入/新变更生效）。
>   --self-test   纯函数 + 临时目录自检（含负例：坏 frontmatter/非法状态必须被报出来）
> 退出码：0 成功 / 1 失败（--self-test 时 0 = 全部用例通过）/ 2 用法错误
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path

# 路径单一来源（铁律：除 `路径.py` 外不得硬编码三层根）—— 判据 = 门禁「跨盘一致性」D1。
# 2026-11-03 质检轮修：本文件 2026-11-02 新建时写了字面量 `E:\A-data`，D1 判红。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from 路径 import ROOT  # noqa: E402

LEDGER_ROOT = ROOT / "工作区" / "沟通台账"


def _emit(data: dict, ok: bool = True, code: str = "", msg: str = "") -> None:
    """JSON envelope 走**共享层** `_cli.emit_envelope`（门禁「跨域写登记」D3：
    「JSON envelope」是只许一份实现的职责，本文件**不得**自造第三份）。"""
    from _cli import emit_envelope  # noqa: PLC0415
    emit_envelope("沟通台账", ok, data=data, code=code, msg=msg)
ID_RE = re.compile(r"^REQ-(\d{8})-(\d{2})$")
DIR_RE = re.compile(r"^(\d{8})-(\d{2})$")
STATUSES = ("clarifying", "dispatched", "running", "reviewing", "reporting",
            "done", "blocked", "cancelled")
KINDS = ("dev", "prod", "mixed", "answer")
SECTIONS = ("老板原话", "我的理解", "需求确认", "分派", "证据与状态", "汇报记录", "老板反馈")
FRONT_KEYS = ("id", "title", "status", "kind", "owner", "opened", "closed", "requester")
# 列表排序：在办的排前面（等人拍板的最前）→ 完结的排后面
STATUS_RANK = {"clarifying": 0, "blocked": 1, "dispatched": 2, "running": 3,
               "reviewing": 4, "reporting": 5, "done": 8, "cancelled": 9}

#: `update` 里**可重复**的旗标（值累积成 list）—— 语义都是"追加一段正文"。
#: 🔴 2026-11-08 加：11-07 03:00 轮实测「Only the last --dispatch was recorded」⇒
#:    覆盖式取值会把前几条**静默丢掉**（不报错）。`--status`/`--understood` 是 set 语义，仍单值。
_MULTI_OPTS = frozenset({"--dispatch", "--evidence", "--report", "--feedback", "--note"})


def _force_utf8() -> None:
    """stdout/stderr 一律 UTF-8（带兜底）—— 计划任务/PS 5.1 下 stdout=cp936，emoji 会崩。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def parse_frontmatter(text: str) -> dict:
    """取 `---` 开头那段的扁平 `key: value`（值里的 `:` 只切第一个）。不依赖 YAML。"""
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


def _set_front(text: str, key: str, value: str) -> str:
    """改 frontmatter 的一个扁平键（不存在则插在结束 `---` 前）。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("台账缺 frontmatter（首行必须是 `---`）")
    done = False
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            break
        m = re.match(rf"^({re.escape(key)}):\s*(.*)$", lines[i])
        if m:
            lines[i] = f"{key}: {value}"
            done = True
            break
    if not done:
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines.insert(i, f"{key}: {value}")
                done = True
                break
    if not done:
        raise ValueError("台账 frontmatter 没有结束 `---`")
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _section_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    """`## <section>` 的 (标题行号, 下一个 ## 前的位置)；找不到返回 None。"""
    head = f"## {section}"
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == head:
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return start, end


_PLACEHOLDER_RE = re.compile(r"^（(?:尚未|暂无)[^）]*）\s*$")

#: `done` 校验的扫描面：派单 / 证据与状态 / 汇报记录（老板原话里的路径不算"产物路径"）。
_DONE_SCAN_SECTIONS = ("分派", "证据与状态", "汇报记录")
#: Windows 绝对路径（盘符 `X:\…`、`X:/…` 或 UNC `\\server\…`）。
#: 前视用 ASCII 类（不用 `\w`：中文也算 `\w`，会把「见E:\…」误排除）；同时排除 URL 的 `s://`。
_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9+.\-])[A-Za-z]:[\\/][^\s`'\"）)，。；]+"
    r"|\\\\[A-Za-z0-9._$-]+[\\/]"
)


def _append_section(text: str, section: str, line: str) -> str:
    """在指定段末尾追加一行（先清掉"（尚未…）"占位行）。段不存在 ⇒ 报错。"""
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    if bounds is None:
        raise ValueError(f"台账缺段「## {section}」")
    start, end = bounds
    body = [ln for ln in lines[start + 1:end] if not _PLACEHOLDER_RE.match(ln.strip())]
    while body and not body[-1].strip():
        body.pop()
    body.append(line.strip())
    body.append("")
    return "\n".join(lines[:start + 1] + body + lines[end:]) + ("\n" if text.endswith("\n") else "")


def _replace_section(text: str, section: str, content: str) -> str:
    """整段替换（`--understood` 用）。"""
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    if bounds is None:
        raise ValueError(f"台账缺段「## {section}」")
    start, end = bounds
    body = ["", content.strip(), ""]
    return "\n".join(lines[:start + 1] + body + lines[end:]) + ("\n" if text.endswith("\n") else "")


def _section_text(text: str, section: str) -> str:
    """取某段正文（不含 `## 标题` 行）；段不存在 ⇒ 空串。"""
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    if bounds is None:
        return ""
    start, end = bounds
    return "\n".join(lines[start + 1:end])


def _done_gaps(text: str, kind: str) -> list[str]:
    """`kind ∈ {dev, mixed}` 置 done 前的必需项缺口（返回空 list = 可结单）。

    🔴 2026-11-23（WAIT-20261122-04）：此前 `--status done` / `close` 允许"既没派单、
    也没有产物路径"的 dev/mixed 记录结单 ⇒ 台账上"派了没派"分不出来。本函数把
    （1）实际派单、（2）产物绝对路径 变成结单前置判据；**只对新写入/新变更生效**
    （不重写历史），且不提供 `--force`（放宽判据须老板拍板）。
    """
    if kind not in ("dev", "mixed"):
        return []
    gaps: list[str] = []
    dispatch_body = [ln.strip() for ln in _section_text(text, "分派").splitlines()
                     if ln.strip() and not _PLACEHOLDER_RE.match(ln.strip())]
    if not dispatch_body:
        gaps.append("缺派单：分派段仍是「（尚未派单）」或为空 ⇒ 先 `--dispatch \"队友|dev|任务\"`")
    scan = "\n".join(_section_text(text, s) for s in _DONE_SCAN_SECTIONS)
    if not _ABS_PATH_RE.search(scan):
        gaps.append("缺产物绝对路径：分派/证据与状态/汇报记录里没有 `X:\\…` 或 `\\\\server\\…`"
                    " ⇒ 先 `--evidence <绝对路径>`")
    return gaps


def _refuse_done(eid: str, kind: str, gaps: list[str]) -> int:
    """结单前置校验失败：rc=1，逐项说明缺什么（**一个字节都不落盘**）。"""
    print(f"拒绝置 done：{eid}（kind={kind}）缺 {len(gaps)} 项必需项，未写入任何字节",
          file=sys.stderr)
    for g in gaps:
        print(f"  - {g}", file=sys.stderr)
    print("  （判据 = WAIT-20261122-04；无 --force；历史记录不受影响）", file=sys.stderr)
    return 1


def entry_template(eid: str, title: str, raw: str, understood: str, kind: str) -> str:
    opened = _now()
    return (
        "---\n"
        f"id: {eid}\n"
        f"title: {title}\n"
        "status: clarifying\n"
        f"kind: {kind}\n"
        "owner: staff\n"
        f"opened: {opened}\n"
        "closed:\n"
        "requester: 老板\n"
        "---\n\n"
        f"# {eid} {title}\n\n"
        "## 老板原话\n\n"
        f"> {raw}\n\n"
        "## 我的理解\n\n"
        f"{understood or '（待补充：我的一句话理解）'}\n\n"
        "## 需求确认\n\n"
        "（尚未确认：老板确认后改成「已确认」或「有分歧」）\n\n"
        "## 分派\n\n"
        "（尚未派单）\n\n"
        "## 证据与状态\n\n"
        f"- {opened} 状态 = clarifying\n\n"
        "## 汇报记录\n\n"
        "（尚未汇报）\n\n"
        "## 老板反馈\n\n"
        "（暂无）\n"
    )


def _entry_paths(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p / "台账.md" for p in root.iterdir()
                  if p.is_dir() and DIR_RE.match(p.name) and (p / "台账.md").is_file())


def read_entry(path: Path) -> dict:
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
        if front.get("kind") and front["kind"] not in KINDS:
            errors.append(f"kind=`{front['kind']}` 不在 {list(KINDS)}")
    missing = [s for s in SECTIONS if _section_bounds(text.splitlines(), s) is None]
    if missing:
        errors.append(f"缺段：{missing}")
    return {"path": path, "dir": path.parent, "text": text, "front": front,
            "missing_sections": missing, "errors": errors}


def load_all(root: Path | None = None) -> list[dict]:
    return [read_entry(p) for p in _entry_paths(root or LEDGER_ROOT)]


def next_id(root: Path | None = None, day: str | None = None) -> str:
    """今天的下一个 id：扫 `<YYYYMMDD>-NN` 目录取 max(NN)+1。"""
    root = root or LEDGER_ROOT
    day = day or datetime.now().strftime("%Y%m%d")
    best = 0
    if root.is_dir():
        for p in root.iterdir():
            m = DIR_RE.match(p.name)
            if m and m.group(1) == day:
                best = max(best, int(m.group(2)))
    return f"REQ-{day}-{best + 1:02d}"


def _find(eid: str, root: Path | None = None) -> dict | None:
    if not ID_RE.match(eid):
        return None
    for e in load_all(root):
        if e["front"].get("id") == eid:
            return e
    return None


def _write(path: Path, text: str) -> None:
    """原子落盘（.tmp → os.replace），与事实层同一纪律。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


# ────────────────────────────────────────────────────────── 子命令 ──
def cmd_new(args: list[str]) -> int:
    opt = _parse_opts(args, {"--title", "--raw", "--understood", "--kind"})
    title = (opt.get("--title") or "").strip()
    raw = (opt.get("--raw") or "").strip()
    kind = (opt.get("--kind") or "dev").strip()
    if not title or not raw:
        print("用法：new --title <标题> --raw <老板原话逐字> [--understood <我的理解>] "
              "[--kind dev|prod|mixed|answer]", file=sys.stderr)
        return 2
    if kind not in KINDS:
        print(f"kind 必须是 {'|'.join(KINDS)}", file=sys.stderr)
        return 2
    eid = next_id()
    root = LEDGER_ROOT
    d = root / f"{datetime.now().strftime('%Y%m%d')}-{eid.rsplit('-', 1)[-1]}"
    d.mkdir(parents=True, exist_ok=False)
    _write(d / "台账.md", entry_template(eid, title, raw, (opt.get("--understood") or "").strip(), kind))
    print(f"已建 {eid}：{d / '台账.md'}")
    print(f"标题：{title}；kind={kind}；status=clarifying")
    return 0


def cmd_list(args: list[str], as_json: bool) -> int:
    opt = _parse_opts(args, {"--status"})
    want = (opt.get("--status") or "all").strip()
    if want != "all" and want not in STATUSES:
        print(f"--status 必须是 all|{'|'.join(STATUSES)}", file=sys.stderr)
        return 2
    entries = load_all()
    if want != "all":
        entries = [e for e in entries if e["front"].get("status") == want]
    entries.sort(key=lambda e: (STATUS_RANK.get(e["front"].get("status", ""), 9),
                                e["front"].get("id", "")))
    rows = [{"id": e["front"].get("id", "?"), "status": e["front"].get("status", "?"),
             "kind": e["front"].get("kind", "?"), "title": e["front"].get("title", ""),
             "opened": e["front"].get("opened", ""), "closed": e["front"].get("closed", ""),
             "path": str(e["path"]), "errors": e["errors"]} for e in entries]
    if as_json:
        _emit({"total": len(rows), "entries": rows})
        return 0
    if not rows:
        print("（台账为空）")
        return 0
    for r in rows:
        flag = "" if not r["errors"] else f"  ⚠ {len(r['errors'])} 处结构问题"
        print(f"  [{r['status']:10s}] {r['kind']:6s} {r['id']}  {r['title'][:40]:42s}"
              f"{r['opened'][:10]}{flag}")
    n = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
    print(f"  合计 {len(rows)} 条：" + " / ".join(f"{k} {v}" for k, v in n.items() if v))
    return 0


def cmd_show(args: list[str], as_json: bool) -> int:
    pos = [a for a in args if not a.startswith("--")]
    if len(pos) != 1:
        print("用法：show <REQ-id>", file=sys.stderr)
        return 2
    e = _find(pos[0])
    if e is None:
        print(f"没有这条台账：{pos[0]}", file=sys.stderr)
        return 1
    if as_json:
        _emit({"front": e["front"], "errors": e["errors"], "text": e["text"]})
        return 0
    if e["errors"]:
        print("⚠ 结构问题：" + "；".join(e["errors"]), file=sys.stderr)
    print(e["text"])
    return 0


def cmd_update(args: list[str]) -> int:
    pos = [a for a in args if not a.startswith("--")]
    # 值参数可能跟在旗标后，位置参数只取第一个非旗标且非旗标值的 token —— 简化：第一个不以 -- 开头的
    # 本 CLI 的 id 永远在 `update` 后的第一个 token。
    if not pos:
        print("用法：update <REQ-id> [--status S] [--understood U] [--dispatch \"名字|mode|任务\"] "
              "[--evidence P] [--report T] [--feedback T] [--note T]", file=sys.stderr)
        return 2
    eid = pos[0]
    opt = _parse_opts(args, {"--status", "--understood", "--dispatch", "--evidence",
                             "--report", "--feedback", "--note"}, multi=_MULTI_OPTS)
    e = _find(eid)
    if e is None:
        print(f"没有这条台账：{eid}", file=sys.stderr)
        return 1
    text = e["text"]
    changed: list[str] = []
    status = (opt.get("--status") or "").strip()
    if status:
        if status not in STATUSES:
            print(f"--status 必须是 {'|'.join(STATUSES)}", file=sys.stderr)
            return 2
        text = _set_front(text, "status", status)
        if status in ("done", "cancelled") and not parse_frontmatter(text).get("closed"):
            text = _set_front(text, "closed", _now())
        text = _append_section(text, "证据与状态", f"- {_now()} 状态 = {status}")
        changed.append(f"status={status}")
    understood = (opt.get("--understood") or "").strip()
    if understood:
        text = _replace_section(text, "我的理解", understood)
        changed.append("理解已更新")
    # 派单：可多条（重复给 `--dispatch`）。**校验全部前置** —— 任一条格式非法 ⇒ rc=2 且
    # 一个字节都不落盘（与修前同一条原子性保证：先全验，再统一写）。
    _raw_dispatch = opt.get("--dispatch") or []
    _parsed_dispatch: list[list] = []
    for _d in _raw_dispatch:
        _parts = [p.strip() for p in str(_d).split("|")]
        if len(_parts) != 3 or _parts[1] not in ("dev", "prod"):
            print("--dispatch 格式：\"队友名|dev|任务\"（mode 必须是 dev 或 prod）", file=sys.stderr)
            if len(_raw_dispatch) > 1:
                print("  （多条请重复给 `--dispatch`；本次收到 %d 条，第 %d 条不合法：%r）"
                      % (len(_raw_dispatch), len(_parsed_dispatch) + 1, _d), file=sys.stderr)
            return 2
        _parsed_dispatch.append(_parts)
    for _i, parts in enumerate(_parsed_dispatch, 1):
        _tag = "(%d/%d) " % (_i, len(_parsed_dispatch)) if len(_parsed_dispatch) > 1 else ""
        text = _append_section(text, "分派",
                               f"- {_now()} {_tag}派给 **{parts[0]}**（mode={parts[1]}）：{parts[2]}")
        changed.append(f"派单→{parts[0]}({parts[1]})")
    if _parsed_dispatch and not status and parse_frontmatter(text).get("status") == "clarifying":
        text = _set_front(text, "status", "dispatched")
        text = _append_section(text, "证据与状态", f"- {_now()} 状态 = dispatched（派单）")
    for _ev in (opt.get("--evidence") or []):
        _ev = str(_ev).strip()
        if _ev:
            text = _append_section(text, "证据与状态", f"- {_now()} 证据：`{_ev}`")
            changed.append("证据")
    for _rp in (opt.get("--report") or []):
        _rp = str(_rp).strip()
        if _rp:
            text = _append_section(text, "汇报记录", f"- {_now()} {_rp}")
            changed.append("汇报")
    for _fb in (opt.get("--feedback") or []):
        _fb = str(_fb).strip()
        if _fb:
            text = _append_section(text, "老板反馈", f"- {_now()} {_fb}")
            changed.append("老板反馈")
    for _nt in (opt.get("--note") or []):
        _nt = str(_nt).strip()
        if _nt:
            text = _append_section(text, "证据与状态", f"- {_now()} 备注：{_nt}")
            changed.append("备注")
    if not changed:
        print("没有任何要更新的字段（见 --help）", file=sys.stderr)
        return 2
    # 🔴 2026-11-23（WAIT-20261122-04）：置 done 前校验必需项 —— 必须在 `_write` 之前，
    #    失败即 rc=1 且**逐字节不落盘**（含本次同一条命令里的 --dispatch/--evidence）。
    if status == "done":
        _gaps = _done_gaps(text, e["front"].get("kind", ""))
        if _gaps:
            return _refuse_done(eid, e["front"].get("kind", ""), _gaps)
    _write(e["path"], text)
    print(f"已更新 {eid}：" + " / ".join(changed))
    return 0


def cmd_close(args: list[str]) -> int:
    pos = [a for a in args if not a.startswith("--")]
    if not pos:
        print("用法：close <REQ-id> --result <最终结果>", file=sys.stderr)
        return 2
    opt = _parse_opts(args, {"--result"})
    result = (opt.get("--result") or "").strip()
    if not result:
        print("close 必须给 --result <最终结果>", file=sys.stderr)
        return 2
    e = _find(pos[0])
    if e is None:
        print(f"没有这条台账：{pos[0]}", file=sys.stderr)
        return 1
    text = _set_front(e["text"], "status", "done")
    text = _set_front(text, "closed", _now())
    text = _append_section(text, "证据与状态", f"- {_now()} 结单：{result}")
    # 🔴 2026-11-23（WAIT-20261122-04）：同一判据也管 `close`（否则绕开 update 直接结单）。
    _gaps = _done_gaps(text, e["front"].get("kind", ""))
    if _gaps:
        return _refuse_done(pos[0], e["front"].get("kind", ""), _gaps)
    _write(e["path"], text)
    print(f"已结单 {pos[0]}：{result}")
    return 0


def _parse_opts(args: list[str], value_flags: set[str],
                multi: "set[str] | frozenset[str]" = frozenset()) -> dict:
    r"""`--k v` 形式取值（本 CLI 不接受 `--k=v`）。

    🔴 2026-11-08：`multi` 里的旗标**可重复**，值累积成 `list`；其余仍是单值。
    修的病（11-07 03:00 轮实测留痕「Only the last --dispatch was recorded」）：
    原来一律 `out[a] = args[i+1]` ⇒ **连发 3 条 `--dispatch` 只留下最后 1 条**，前两条静默丢失
    （不报错、不告警）。受影响的 5 个旗标全是"追加一段正文"语义（派单/证据/汇报/反馈/备注），
    天然可以多条 —— 所以按多值解析，不是给某一旗标打特例补丁。
    """
    out: dict = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            if a in value_flags:
                if i + 1 >= len(args):
                    raise SystemExit(f"{a} 缺值")
                if a in multi:
                    out.setdefault(a, [])
                    out[a].append(args[i + 1])
                else:
                    out[a] = args[i + 1]
                i += 2
                continue
            raise SystemExit(f"未知旗标 {a}（用 --help 看用法）")
        i += 1
    return out


# ────────────────────────────────────────────────────────── 自检 ──
def self_test() -> int:
    """纯函数 + 临时目录自检（不改真实台账）。"""
    cases: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        cases.append((name, ok, detail))

    tmp = Path(tempfile.mkdtemp(prefix="comm-ledger-selftest-"))
    global LEDGER_ROOT
    old_root = LEDGER_ROOT
    try:
        LEDGER_ROOT = tmp
        # 🔴 2026-11-03 质检轮修：id 里的日期**必须取今天**，不能写成固定值。
        #    病根（实测）：`cmd_new` 用 `datetime.now()` 生成 id，而自检把 `REQ-20261102-02` 写死
        #    ⇒ 跨到第二天（11-03）`_find` 就找不到 ⇒ 第 ④ 例 `e["text"]` 在 None 上取下标 ⇒
        #    **自检直接抛异常**（不是"某例 FAIL"，是整条自检崩掉）。而它写得当天（11-02）是通过的。
        D = datetime.now().strftime("%Y%m%d")
        ID1, ID2, ID3 = f"REQ-{D}-01", f"REQ-{D}-02", f"REQ-{D}-03"
        # 绝对路径夹具**从 tmp 派生**（2026-11-23）：不写死盘符 —— 仓根从快照恢复到 F:/G: 时
        # 硬编码的 `E:\…` 仍能过校验（假绿：测的是"字符串长得像绝对路径"，不是"这份台账真的在盘上"）。
        _ev = str(tmp / "演示产物" / "报告.md")
        _ev2 = str(tmp / "演示产物" / "产物.md")
        # ① 模板结构
        t = entry_template(ID1, "标题", "老板原话", "理解", "dev")
        front = parse_frontmatter(t)
        chk("模板 frontmatter 关键键齐全", all(front.get(k) for k in ("id", "title", "status", "kind")))
        chk("模板七段齐全", all(_section_bounds(t.splitlines(), s) for s in SECTIONS))
        chk("模板占位行可识别", bool(_PLACEHOLDER_RE.match("（尚未派单）")))
        # ② id 分配
        LEDGER_ROOT.mkdir(parents=True, exist_ok=True)
        (LEDGER_ROOT / f"{D}-01").mkdir()
        (LEDGER_ROOT / f"{D}-01" / "台账.md").write_text(t, encoding="utf-8")
        chk("next_id 顺延到 02", next_id(LEDGER_ROOT, D) == ID2, next_id(LEDGER_ROOT, D))
        # ③ new 建目录
        buf = StringIO()
        with redirect_stdout(buf):
            rc = cmd_new(["--title", "自检单", "--raw", "原话", "--understood", "理解"])
        chk("new 返回 0", rc == 0, f"rc={rc}")
        chk("new 建出 02 目录", (LEDGER_ROOT / f"{D}-02" / "台账.md").is_file())
        # ④ 追加段：占位行被清掉、内容进去了
        e = _find(ID2, LEDGER_ROOT) or {"text": "", "front": {}}
        chk("find 找到新单", e["front"].get("title") == "自检单", str(e["front"].get("title")))
        txt = _append_section(e["text"], "分派", "- 派给 dev")
        chk("追加后占位行消失", "（尚未派单）" not in txt and "派给 dev" in txt)
        chk("追加后七段仍在", all(_section_bounds(txt.splitlines(), s) for s in SECTIONS))
        # ⑤ update：状态/派单/证据/汇报
        with redirect_stdout(StringIO()):
            rc = cmd_update([ID2, "--status", "reviewing",
                             "--dispatch", "dev-x|dev|修 bug",
                             "--evidence", _ev,
                             "--report", "已修好", "--feedback", "老板说好"])
        e = _find(ID2, LEDGER_ROOT) or {"text": "", "front": {}}
        chk("update 返回 0", rc == 0, f"rc={rc}")
        chk("update 写入 status", e["front"].get("status") == "reviewing")
        chk("update 写入派单", "dev-x" in e["text"] and "mode=dev" in e["text"])
        chk("update 写入证据/汇报/反馈",
            "报告.md" in e["text"] and "已修好" in e["text"] and "老板说好" in e["text"])
        # ⑥ 非法状态必须拒绝（负例）
        with redirect_stdout(StringIO()):
            rc_bad = cmd_update([ID2, "--status", "finished"])
        chk("非法 status 被拒", rc_bad == 2, f"rc={rc_bad}")
        # ⑥b **多条 `--dispatch` 必须全部落盘**（2026-11-08 新增，负例/正例成对）
        #     回滚前实测：`_parse_opts` 覆盖式存值 ⇒ 3 条只留最后 1 条，前两条**静默丢失**。
        #     这里断的是"正文里三条都在"，不是"rc=0"—— 后者修前也成立（假绿）。
        _before_n = (_find(ID2, LEDGER_ROOT) or {"text": ""})["text"].count("派给 **")
        with redirect_stdout(StringIO()):
            rc = cmd_update([ID2, "--dispatch", "d-one|dev|一", "--dispatch", "d-two|dev|二",
                             "--dispatch", "d-three|prod|三"])
        e = _find(ID2, LEDGER_ROOT) or {"text": "", "front": {}}
        _n_disp = e["text"].count("派给 **") - _before_n        # 只数本次新增（⑤ 已派过 1 条）
        chk("3 条 --dispatch 全部落盘（修前只 1 条）", rc == 0 and _n_disp == 3, f"rc={rc} 新增={_n_disp}")
        chk("3 条 --dispatch 逐条点名",
            all(x in e["text"] for x in ("d-one", "d-two", "d-three")),
            "缺：" + "/".join(x for x in ("d-one", "d-two", "d-three") if x not in e["text"]))
        chk("多条时带 (i/N) 序号（人读可数）", "(3/3)" in e["text"])
        # ⑥c 负例：3 条里**第 2 条**非法 ⇒ rc=2 且台账**逐字节未变**（原子性，免半写）
        _before = (LEDGER_ROOT / f"{D}-02" / "台账.md").read_bytes()
        with redirect_stdout(StringIO()):
            rc_bad2 = cmd_update([ID2, "--dispatch", "ok|dev|合法",
                                  "--dispatch", "bad|qa|mode 非法", "--dispatch", "ok2|dev|合法2"])
        _after = (LEDGER_ROOT / f"{D}-02" / "台账.md").read_bytes()
        chk("第 2 条 mode 非法 ⇒ rc=2 且台账逐字节未变",
            rc_bad2 == 2 and _before == _after, f"rc={rc_bad2} 变={_before != _after}")
        # ⑦ close 结单
        with redirect_stdout(StringIO()):
            rc = cmd_close([ID2, "--result", "完成"])
        e = _find(ID2, LEDGER_ROOT) or {"text": "", "front": {}}
        chk("close 返回 0", rc == 0)
        chk("close 置 done + closed",
            e["front"].get("status") == "done" and bool(e["front"].get("closed")))
        # ⑧ list 过滤 + JSON 可解析（2026-11-03：envelope 走共享层 ⇒ 载荷在 `data` 下）
        buf = StringIO()
        with redirect_stdout(buf):
            rc = cmd_list(["--status", "done"], as_json=True)
        payload = json.loads(buf.getvalue().strip().splitlines()[-1])
        _total = (payload.get("data") or {}).get("total")
        chk("list --json 可解析且过滤对", rc == 0 and _total == 1, str(_total))
        # ⑨ 坏台账必须被报出来（负例：缺段）
        bad = LEDGER_ROOT / f"{D}-03"
        bad.mkdir()
        (bad / "台账.md").write_text(f"---\nid: {ID3}\ntitle: 坏单\nstatus: open\n---\n",
                                     encoding="utf-8")
        bad_e = read_entry(bad / "台账.md")
        chk("坏台账被报出（非法状态+缺段）",
            any("status=" in x for x in bad_e["errors"]) and bad_e["missing_sections"])
        # ⑨b **done 校验负例/正例**（2026-11-23，WAIT-20261122-04）
        #     病：dev/mixed 台账"既没派单、也没产物路径"照样能置 done ⇒ 台账上看不出"派了没派"。
        _id4 = next_id(LEDGER_ROOT, D)
        with redirect_stdout(StringIO()):
            rc_new4 = cmd_new(["--title", "done 校验单", "--raw", "原话", "--kind", "dev"])
        _p4 = LEDGER_ROOT / f"{D}-{_id4.rsplit('-', 1)[-1]}" / "台账.md"
        _before4 = _p4.read_bytes()
        _err4 = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(_err4):
            rc_done_bad = cmd_update([_id4, "--status", "done"])
        chk("done 负例：dev 无派单/无绝对路径 ⇒ rc=1",
            rc_new4 == 0 and rc_done_bad == 1, f"rc_new={rc_new4} rc={rc_done_bad}")
        chk("done 负例：台账逐字节未变", _before4 == _p4.read_bytes(),
            f"变={_before4 != _p4.read_bytes()}")
        chk("done 负例：stderr 逐项点名缺项",
            "缺派单" in _err4.getvalue() and "缺产物绝对路径" in _err4.getvalue(),
            _err4.getvalue()[:160])
        _err4b = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(_err4b):
            rc_done_ok = cmd_update([_id4, "--dispatch", "dev-self|dev|自检",
                                     "--evidence", _ev,
                                     "--status", "done"])
        _e4 = _find(_id4, LEDGER_ROOT) or {"front": {}, "text": ""}
        chk("done 正例：补派单+绝对路径 ⇒ rc=0 且 status=done",
            rc_done_ok == 0 and _e4["front"].get("status") == "done",
            f"rc={rc_done_ok} status={_e4['front'].get('status')} err={_err4b.getvalue()[:120]}")
        # ⑨c `close` 走同一判据（防绕开 update 直接结单）
        _id5 = next_id(LEDGER_ROOT, D)
        with redirect_stdout(StringIO()):
            cmd_new(["--title", "close 校验单", "--raw", "原话", "--kind", "mixed"])
        _p5 = LEDGER_ROOT / f"{D}-{_id5.rsplit('-', 1)[-1]}" / "台账.md"
        _before5 = _p5.read_bytes()
        _err5 = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(_err5):
            rc_cl_bad = cmd_close([_id5, "--result", "完成"])
        chk("close 负例：mixed 无派单/无绝对路径 ⇒ rc=1 且未落盘",
            rc_cl_bad == 1 and _before5 == _p5.read_bytes(),
            f"rc={rc_cl_bad} 变={_before5 != _p5.read_bytes()}")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            _rc_u5 = cmd_update([_id5, "--dispatch", "dev-z|dev|自检",
                                 "--evidence", _ev2])
            _rc_cl_ok = cmd_close([_id5, "--result", "完成"])
        _e5 = _find(_id5, LEDGER_ROOT) or {"front": {}}
        chk("close 正例：补齐后 rc=0 且 status=done",
            _rc_u5 == 0 and _rc_cl_ok == 0 and _e5["front"].get("status") == "done",
            f"update={_rc_u5} close={_rc_cl_ok} status={_e5['front'].get('status')}")
        # ⑨d kind=answer 免检（否则会把"纯回答"的台账也卡死）
        _id6 = next_id(LEDGER_ROOT, D)
        with redirect_stdout(StringIO()):
            cmd_new(["--title", "answer 单", "--raw", "原话", "--kind", "answer"])
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            rc_answer = cmd_update([_id6, "--status", "done"])
        chk("done 校验只对 dev|mixed 生效（answer 免检 rc=0）", rc_answer == 0, f"rc={rc_answer}")
        # ⑩ 原子落盘：.tmp 不残留
        chk("无 .tmp 残留", not list(LEDGER_ROOT.rglob("*.tmp")))
    finally:
        LEDGER_ROOT = old_root
        shutil.rmtree(tmp, ignore_errors=True)

    print("== 沟通台账 --self-test ==")
    for name, ok, detail in cases:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  {detail}" if (detail and not ok) else ""))
    ok = all(ok for _, ok, _ in cases)
    print(f"==> {'自检通过' if ok else '自检失败'}（{len(cases)} 例）")
    return 0 if ok else 1


def main() -> int:
    _force_utf8()
    as_json = "--json" in sys.argv
    argv = [a for a in sys.argv[1:] if a != "--json"]
    if "--self-test" in argv:
        return self_test()
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "new":
            return cmd_new(rest)
        if cmd == "list":
            return cmd_list(rest, as_json)
        if cmd == "show":
            return cmd_show(rest, as_json)
        if cmd == "update":
            return cmd_update(rest)
        if cmd == "close":
            return cmd_close(rest)
        print(f"未知子命令 {cmd}（new/list/show/update/close/--self-test）", file=sys.stderr)
        return 2
    except SystemExit as exc:            # _parse_opts 的缺值/未知旗标
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # ── CLI 守卫（CLI接口规范 §6；门禁「CLI 契约」域 F2/F6）──────────
    # ⚠️ 子命令的取值旗标也要登记：否则「CLI 契约」域 W10 会报
    #    「帮助提到但脚本不接受」（2026-11-02 首版实测 4 个），且 `guard_argv` 会把
    #    合法调用当未知旗标拒掉。
    _KNOWN_FLAGS = ('--json', '--self-test',
                    '--title', '--raw', '--understood', '--kind',
                    '--status', '--dispatch', '--evidence', '--report',
                    '--feedback', '--note', '--result')
    _VALUE_FLAGS = ('--title', '--raw', '--understood', '--kind',
                    '--status', '--dispatch', '--evidence', '--report',
                    '--feedback', '--note', '--result')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
             command="沟通台账", allow_positional=True)
    sys.exit(main())
