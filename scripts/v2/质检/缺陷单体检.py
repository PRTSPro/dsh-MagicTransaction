#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""缺陷单体检 —— `工作区\\缺陷单\\<YYYYMMDD>-NN\\` 缺陷单库的机械判据（门禁「缺陷单域」）。

> 2026-10-16 立（老板拍板：缺陷单**单独开一个文件夹**；C = 缺陷单流水线）。
> 协议正本 = 技能 `.agents\\skills\\team-collab\\SKILL.md` §4；载体 = `scripts\\v2\\缺陷单.py`。
> 为什么需要判据：缺陷单是**输入台账**，它会**静默腐烂** ——
>   · 目录名/证据文件不合规（列单工具静默跳过 ⇒ 单子"消失"）
>   · 六段没写完（出单后没人催 ⇒ 清理时才发现）
>   · **验收判据被悄悄改写**（= 把"清理"做成"放宽"，本仓最重要的红线）
>   · **证据被覆盖**（实测记录不再是当时的记录）
>
> 判据（FAIL）：
>   D1 库结构 —— README 在；每个目录名 `YYYYMMDD-NN`；每个目录有 `缺陷单.md`
>   D2 frontmatter —— 必填 `id/title/status/severity/owner/opened/area/acceptance`；
>      `status`/`severity` 枚举合法；`id` 形状 `DEF-YYYYMMDD-NN` 且与目录名一致
>   D3 正文六段 —— 六段标题全在，且**没有"（待填）"占位**（= 没写完）
>   D4 关单留痕 —— `status=closed` ⇒ `closed` 非空，且正文含 `**关闭（` 段落
>   D5 证据不可改 —— 同目录 `证据_*` 逐文件 sha256 与基线一致（基线 `_state\\质检\\缺陷单指纹.json`）
>   D6 验收判据指纹 —— frontmatter 的 `acceptance:` 行 sha256 与基线一致
>      （**改它 = 改"什么算合格"，必须走老板**；确需改由人跑 `--accept <id>` 签字）
>   D7 过期未清（**2026-10-27 收严，DEF-20261026-37**）—— `open`/`fixing` 超过 `--stale-days`
>      （缺省 14）天**且没有有效复核日** ⇒ FAIL。收严前的口径是"过期只 WARN"，
>      而 WARN 不驱动任何流程 ⇒ 实测积压 38 张 open、最老 10 天，4 天内会集体越线而**无人被拦**。
>      **出处=合规的`review_by`**（frontmatter 可选键，`YYYY-MM-DD`）：
>        · `review_by` ≥ 今天 ⇒ 已排期，**不 WARN 不 FAIL**（= 缺陷单 §6 验收判据 ① 的另一种合格形态：
>          "open 数降到 ≤10 **或** 每张都有 block 理由+复核日"）；
>        · `review_by` < 今天 ⇒ FAIL（排期到了还没清 = 过期未复核，比"没排期"更该拦）；
>        · 没有 `review_by` 或写不成日期 ⇒ FAIL（宁可让台账欠账显性化，也不许它静默烂在库底）。
>      ⚠️ 这条**只变严不变松**：原来过期最多 WARN，现在要么清、要么排期、要么红。
>   D8 正文状态行一致（**2026-11-05 立，缺陷单状态卫生轮**）—— **在册单**（`open`/`fixing`）的
>      正文 `> 状态：` 行必须存在且等于 frontmatter 的 `status`。`list` 读 frontmatter、
>      `show` 把正文打在最前面 ⇒ 两者不一致时"同一个单有两个状态"。
>      实测（2026-11-05）：全库 238 张里 **223 张**不一致 —— 根因是 `缺陷单.py new` 只写一次那行、
>      `close` 只改 frontmatter，**载体从不维护它**。载体现已同步（`close`/`reopen`/`note` 都改），
>      历史遗留用 `缺陷单.py sync`（缺省 dry-run，`--apply` 才写）逐张对齐。
>      ⚠️ **只管在册单**：`closed`/`accepted` 的正文属"证据只增不改"，批量改写 200+ 张已关单的
>      正文既违反纪律、又没有回滚通道（`工作区` 整目录不入 git）⇒ 历史存量由 `sync` 显式处置，
>      不许拿本判据当"必须全库重写"的理由。
>   D9 关单落盘（**2026-12-02 立，DEF-20261202-02**）—— 近 7 天 `closed` 的单，正文点名到的
>      **仓内文件**不许还以 `M`/`??` 留在工作区（一天内撞见 3 例"单已关、实现没落盘"，
>      一次误清工作区就丢掉已关单的实现）。**只读判据、不做 close 硬阻断**（硬阻断会催生 `--force`）。
>      路径只取正文**反引号片段**里的仓内真实文件（顶层目录白名单；`工作区\\`/`报告\\`/`_state\\` 不扫），
>      与**一次** `git status --porcelain -z` 的全集求交集；不是漏的在 `_state\\质检\\关单落盘豁免.json`
>      写「单号|路径 → 理由」（理由为空不算豁免）。历史单不回溯（只看近 7 天，避免一次红灯刷屏）。
>
> 用法：%PY% scripts\\v2\\质检\\缺陷单体检.py [--json] [--self-test] [--stale-days N] [--landed-days N] [--accept ID ... --by <签字人> --why <理由>]
>   ⚠️ `--accept` 必须带 `--by/--why`（2026-10-24 起）：签字流水落 `_state\\质检\\缺陷单签字.jsonl`，只增不改。
>   ⚠️ 排期写法：在 `缺陷单.md` 的 frontmatter 里加一行 `review_by: 2026-11-10`（ASCII 键，值 `YYYY-MM-DD`）。
> 退出码：0 PASS / 1 FAIL（--self-test 时 0 = 全部用例通过）/ 2 用法错误
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(r"E:\A-data")
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402

DEFECT_ROOT = ROOT / "工作区" / "缺陷单"
BASELINE = ROOT / "_state" / "质检" / "缺陷单指纹.json"
DIR_RE = re.compile(r"^(\d{8})-(\d{2})$")
ID_RE = re.compile(r"^DEF-(\d{8})-(\d{2})$")
STATUSES = ("open", "fixing", "closed", "accepted")
SEVERITIES = ("low", "medium", "high", "critical")
REQUIRED_FRONT = ("id", "title", "status", "severity", "owner", "opened", "area", "acceptance")
SECTIONS = ("现象", "复现命令", "期望 vs 实际", "影响", "建议动作", "验收判据")
# 半成品标记：出单工具生成的占位符（出现即"没写完"）
PLACEHOLDER = "（待填）"
#: D8 判据用的正文状态行（与 `缺陷单.py::STATUS_LINE_RE` **同一口径**）
STATUS_LINE_RE = re.compile(r"^>\s*状态[：:]\s*(`?)([A-Za-z]+)(`?)", re.M)


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def parse_front(text: str) -> dict:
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


def acceptance_line(text: str) -> str:
    """取 frontmatter 里的 `acceptance:` 行（指纹只钉这一行 —— 判据本质）。"""
    for ln in text.splitlines()[1:]:
        if ln.strip() == "---":
            break
        if ln.startswith("acceptance:"):
            return ln.strip()
    return ""


def inspect(root: Path) -> tuple[list[dict], list[str]]:
    """扫库 → (单据, FAIL 明细)。**目录名不合规的一律列出来**，绝不静默跳过。"""
    tickets: list[dict] = []
    fails: list[str] = []
    if not (root / "README.md").is_file():
        fails.append(f"D1 缺库说明：{root / 'README.md'}（结构与纪律的正本）")
    if not root.is_dir():
        fails.append(f"D1 缺陷单库不存在：{root}")
        return tickets, fails
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        m = DIR_RE.match(d.name)
        if not m:
            fails.append(f"D1 目录名不合规（应为 YYYYMMDD-NN）：{d.name}")
            continue
        md = d / "缺陷单.md"
        if not md.is_file():
            fails.append(f"D1 缺 `缺陷单.md`：{d.name}")
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        front = parse_front(text)
        row = {"dir": d.name, "text": text, "front": front, "evidence": {}}
        if not front:
            fails.append(f"D2 {d.name}：缺 frontmatter（首行必须 `---`）")
        for k in REQUIRED_FRONT:
            if not front.get(k, ""):
                fails.append(f"D2 {d.name}：frontmatter 缺 `{k}`（空值也算缺）")
        if front.get("status") and front["status"] not in STATUSES:
            fails.append(f"D2 {d.name}：status=`{front['status']}` 不在 {list(STATUSES)}")
        if front.get("severity") and front["severity"] not in SEVERITIES:
            fails.append(f"D2 {d.name}：severity=`{front['severity']}` 不在 {list(SEVERITIES)}")
        im = ID_RE.match(front.get("id", ""))
        if not im:
            fails.append(f"D2 {d.name}：id=`{front.get('id', '')}` 形状不是 DEF-YYYYMMDD-NN")
        elif im.groups() != m.groups():
            fails.append(f"D2 {d.name}：id 与目录名不一致（id={front['id']}）")
        # D3 六段 + 无占位
        for s in SECTIONS:
            if not re.search(rf"^#+\s*\d*\.?\s*{re.escape(s)}", text, re.M):
                fails.append(f"D3 {d.name}：正文缺段「{s}」")
        if PLACEHOLDER in text:
            fails.append(f"D3 {d.name}：六段仍是占位符「{PLACEHOLDER}」= 没写完")
        # D4 关单留痕
        if front.get("status") == "closed":
            if not front.get("closed"):
                fails.append(f"D4 {d.name}：status=closed 但 `closed` 为空")
            if "**关闭（" not in text:
                fails.append(f"D4 {d.name}：status=closed 但正文没有「**关闭（…）**」留痕"
                             f"（用 `缺陷单.py close` 关单）")
        # D5 证据文件（只采集指纹，比对在 check_fingerprints）
        ev = sorted(p for p in d.glob("证据_*") if p.is_file())
        row["evidence"] = {p.name: sha256_file(p) for p in ev}
        row["acceptance_sha"] = sha256_text(acceptance_line(text))
        tickets.append(row)
    return tickets, fails


def load_baseline() -> dict:
    if BASELINE.is_file():
        try:
            return json.loads(BASELINE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _tid_of(tickets: list[dict], d: str) -> str:
    """目录名 → 单据 id（签字时按 id 匹配；目录名是 YYYYMMDD-NN，id 是 DEF-YYYYMMDD-NN）。"""
    for t in tickets:
        if t["dir"] == d:
            return str(t["front"].get("id") or d)
    return d


def merge_signed(new_state: dict, base: dict, tickets: list[dict],
                 accept: set[str]) -> list[str]:
    """本次签字**真正覆盖到**的目录（纯函数，--self-test 直连断言）。

    口径：某目录的 acceptance 基线 hash 与当前不同、**且**该单 id 在 accept 里 ⇒ 记为已签。
    这也是"多张同时待签不再互相死锁"的判据核心：只把**已签**的那些写成新 hash，
    其余保留基线旧 hash（绝不顺带 bless 未签的改动）。
    """
    out: list[str] = []
    old_acc = base.get("acceptance", {}) or {}
    for d, sha in (new_state.get("acceptance") or {}).items():
        prev = old_acc.get(d)
        if prev is not None and prev != sha and _tid_of(tickets, d) in accept:
            out.append(d)
    return out


def _apply_signed(new_state: dict, base: dict, tickets: list[dict], accept: set[str],
                  signer: str, sign_why: str) -> list[str]:
    """落签字流水 + **按已签目录**更新基线（未签的目录保留旧 hash），返回已签目录。"""
    signed = merge_signed(new_state, base, tickets, accept)
    if not signed:
        return []
    for d in list(new_state["acceptance"]):
        if d not in signed:
            if d in (base.get("acceptance") or {}):
                new_state["acceptance"][d] = base["acceptance"][d]
            if d in (base.get("evidence") or {}):
                new_state["evidence"][d] = base["evidence"][d]
    _write_signature_log(accept, base, new_state, signer, sign_why)
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(json.dumps(new_state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  基线已按签字更新（{len(signed)} 个目录入基线；未签字的改动不进基线）")
    return signed


def check_fingerprints(tickets: list[dict], base: dict, accept: set[str]) -> tuple[list[str], dict]:
    """D5/D6：证据不可改；验收判据行不可悄悄改（`--accept ID` 是显式签字通道）。"""
    fails: list[str] = []
    new_state: dict = {"evidence": {}, "acceptance": {}}
    old_ev = base.get("evidence", {})
    old_acc = base.get("acceptance", {})
    for t in tickets:
        tid = t["front"].get("id", t["dir"])
        d = t["dir"]
        new_state["evidence"][d] = t["evidence"]
        new_state["acceptance"][d] = t["acceptance_sha"]
        for name, sha in t["evidence"].items():
            prev = old_ev.get(d, {}).get(name)
            if prev is not None and prev != sha and tid not in accept:
                fails.append(f"D5 {d}：证据文件被改动 —— `{name}`（sha256 {prev[:12]} → {sha[:12]}）"
                             f"；证据只增不改，确需更换请另存新文件")
        prev_acc = old_acc.get(d)
        if prev_acc is not None and prev_acc != t["acceptance_sha"] and tid not in accept:
            # 🔴 2026-10-29（会话接手轮）：原文案只写 `--accept {tid}`，**没写脚本名** ⇒
            #    读到的人会去 `缺陷单.py`（列单/出单/关单的载体）里找，而那里**没有**这个子命令
            #    （实测：`缺陷单.py --accept …` ⇒ 「未知子命令：--accept」）。
            #    ⇒ 判据给的修法必须**照着能跑通**（DEF-20261026-26 「判据自己先坏了」同族）。
            fails.append(f"D6 {d}：**验收判据被改动**（acceptance 行 sha256 {prev_acc[:12]} → "
                         f"{t['acceptance_sha'][:12]}）—— 改「什么算合格」必须经老板；"
                         f"确需改由人跑 `%PY% scripts\\v2\\质检\\缺陷单体检.py "
                         f"--accept {tid} --by <签字人> --why <理由>` 签字")
    return fails, new_state


def check_stale(tickets: list[dict], stale_days: int, today: date) -> tuple[list[str], list[str], list[str]]:
    """D7 过期未清 → (fails, warns, scheduled)。

    口径（2026-10-27 收严，DEF-20261026-37；**只变严不变松**）：
      · 未 `open`/`fixing` ⇒ 不管；
      · 未过期（age ≤ stale_days）⇒ 不管（**不给"还早"的单添噪音**）；
      · 过期 + `review_by` ≥ 今天 ⇒ 已排期（单列 `scheduled`，不进 fails/warns）；
      · 过期 + `review_by` < 今天 ⇒ **FAIL**（排期到了还没清）；
      · 过期 + 没有/写不成 `review_by` ⇒ **FAIL**（无复核日 ⇒ 没人会被叫醒）。
    返回三元组的第三个元素是"已排期"的行，只做可见性（人读打印 + `--json` 的 facts）。
    """
    fails: list[str] = []
    warns: list[str] = []
    scheduled: list[str] = []
    for t in tickets:
        f = t["front"]
        if f.get("status") not in ("open", "fixing"):
            continue
        try:
            opened = datetime.strptime(f.get("opened", ""), "%Y-%m-%d").date()
        except ValueError:
            continue
        age = (today - opened).days
        if age <= stale_days:
            continue
        rb_raw = (f.get("review_by") or "").strip()
        if rb_raw:
            try:
                rb = datetime.strptime(rb_raw, "%Y-%m-%d").date()
            except ValueError:
                fails.append(f"D7 {t['dir']}：`{f.get('status')}` 已 {age} 天未清（> {stale_days}）"
                             f"且 `review_by`={rb_raw!r} 不是 YYYY-MM-DD —— 排期写不成日期就等于没排期")
                continue
            if rb >= today:
                scheduled.append(f"S {t['dir']}：`{f.get('status')}` 已 {age} 天（> {stale_days}），"
                                 f"**已排期复核至 {rb.isoformat()}**")
            else:
                fails.append(f"D7 {t['dir']}：`{f.get('status')}` 已 {age} 天未清，"
                             f"复核日 {rb.isoformat()} **已过** —— 排期到了还没清，要么清、"
                             f"要么把 `review_by` 推到新的复核日")
            continue
        fails.append(f"D7 {t['dir']}：`{f.get('status')}` 已 {age} 天未清（> {stale_days}）"
                     f"且**没有复核日** ⇒ 要么清、要么在 frontmatter 写 `review_by: YYYY-MM-DD`；"
                     f"确属不修就 `accepted` 并写清理由（收严前这条只 WARN ⇒ 积压无人拦）")
    return fails, warns, scheduled


def check_status_line(tickets: list[dict]) -> tuple[list[str], int]:
    """D8：在册单（open/fixing）的正文 `> 状态：` 行必须存在且 == frontmatter status。

    返回 `(fails, 检查张数)`。**不在册的单不看**（`closed`/`accepted` 的正文字面属"证据只增不改"，
    批量改写 200+ 张已关单没有回滚通道 —— 存量走 `缺陷单.py sync`，缺省 dry-run）。
    与 `缺陷单.py::sync_status_line` 用**同一个正则**口径（`>\\s*状态[：:]\\s*可选反引号+状态词`），
    避免"载体写 A、判据认 B"的静默分歧。
    """
    fails: list[str] = []
    checked = 0
    for t in tickets:
        st = t["front"].get("status", "")
        if st not in ("open", "fixing"):
            continue
        checked += 1
        m = STATUS_LINE_RE.search(t["text"])
        if not m:
            fails.append(f"D8 {t['dir']}：在册（`{st}`）但正文**没有** `> 状态：` 行 ⇒ "
                         f"`show` 的头一句话里看不出状态（补：`缺陷单.py sync --apply`）")
        elif m.group(2) != st:
            fails.append(f"D8 {t['dir']}：正文 `> 状态：{m.group(2)}` 与 frontmatter `{st}` "
                         f"**不一致** ⇒ `list` 与 `show` 打架（改：`缺陷单.py sync --apply`）")
    return fails, checked


# ── D9（2026-12-02，DEF-20261202-02）：**关单落盘** ──────────────────────────────────────
# 病灶：一天内撞见 3 例「单已 closed、实现只留在工作区」（12-01-06 / 11-10-80 / 11-30-09），
#   全靠偶然 `git status` 才发现；一次误清工作区就把已关单的实现丢掉，而单已 closed 没人再查。
#   第 4 例就是 10-37 自己的 `门禁.py`/`公告质检.py`（+391/−12 压着三张已关单的实现）。
# 口径（**只读判据**，老板 2026-12-02 批 A 方案；不做 close 硬阻断 —— 硬阻断会催生 `--force`）：
#   · 只看近 `LANDED_DAYS` 天 closed 的单（历史单不回溯，避免一次红灯刷屏）；
#   · 路径只从正文**反引号片段**取，且必须：仓内 + 顶层目录白名单 + **现在真的存在**（解析不到不猜）；
#   · 与**一次** `git status --porcelain -z` 的全集求交集（不逐单慢扫）；
#   · `工作区\` / `报告\` / `_state\` 等证据面天然不扫（它们不入 git）；
#   · 不是漏的（正文只是引用背景文件）登记 `_state\质检\关单落盘豁免.json`「单号|路径 → 理由」。
LANDED_DAYS = 7
#: 只认这些顶层目录下的仓内路径（实现面 + 文档面）。
LANDED_TOPS = ("scripts", "apps", "crates", "tests", "docs", ".agents", ".dsh")
LANDED_EXEMPT = BASELINE.parent / "关单落盘豁免.json"
#: **存量登记（棘轮：只许减）**。首次实测（2026-12-02）真库一次 51 单/66 条命中，而主仓当时有
#: 113 个脏文件 —— 绝大多数是各车道**正在改**的在飞文件，不是"丢了"。直接判红会让缺陷单域长期
#: 红灯、判据失去信噪比 ⇒ 存量登记（与 D3/分层体检 C 同一语义），**新增的一条都不许登记**。
LANDED_BASELINE = BASELINE.parent / "关单落盘基线.json"
_PATH_SPAN_RE = re.compile(r"`([^`\n]{3,200})`")
_LINE_REF_RE = re.compile(r":\d+(?:-\d+)?$")
#: 关闭留痕里点名的 commit（`缺陷单.py close --commit` 会写进正文）—— 有它就能精确判"该单的实现在那次提交里"。
_COMMIT_RE = re.compile(r"commit\s+([0-9a-f]{7,40})\b")


def git_last_commit(repo: Path, since: date) -> dict[str, str]:
    """`{仓相对路径: 最近一次提交的日期 YYYY-MM-DD}`（**一次** `git log --name-only`）。

    用途：关单之后该文件又被提交过 ⇒ 关单时那份实现已不在工作区（不是"漏落盘"）。
    没有这条会导致**热文件噪声**：已关单的 `缺陷单体检.py`/`门禁.py` 每被改一次就判红一次
    （2026-12-02 实测：改 `缺陷单体检.py` 立刻被 `DEF-20261201-06` 点名为"新命中"）。
    """
    try:
        p = subprocess.run(["git", "log", f"--since={since.isoformat()}", "--name-only",
                            "--format=T:%ct"], cwd=str(repo), capture_output=True, check=False)
    except Exception:                                   # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    ts = 0
    for ln in p.stdout.decode("utf-8", "replace").splitlines():
        if ln.startswith("T:"):
            try:
                ts = int(ln[2:].strip())
            except ValueError:
                ts = 0
            continue
        s = ln.strip()
        if not s or not ts:
            continue
        day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        key = s.replace("\\", "/")
        if day > out.get(key, ""):
            out[key] = day
    return out


def commits_touch(repo: Path, shas: set[str]) -> dict[str, set[str]]:
    """`{commit: {它改过的仓相对路径}}`（**一次** `git log --no-walk`）—— 关闭留痕点名 commit 时用。"""
    if not shas:
        return {}
    try:
        p = subprocess.run(["git", "log", "--no-walk=unsorted", "--format=COMMIT:%H",
                            "--name-only", *sorted(shas)],
                           cwd=str(repo), capture_output=True, check=False)
    except Exception:                                   # noqa: BLE001
        return {}
    out: dict[str, set[str]] = {}
    cur = ""
    for ln in p.stdout.decode("utf-8", "replace").splitlines():
        if ln.startswith("COMMIT:"):
            cur = ln[7:].strip()
            out.setdefault(cur, set())
        elif ln.strip() and cur:
            out[cur].add(ln.strip().replace("\\", "/"))
    return out


def _landed_candidates(text: str, root: Path) -> list[str]:
    """正文 → 「能确定的仓内文件」列表（仓相对、正斜杠）。解析不到的一律不猜。"""
    out: list[str] = []
    for raw in _PATH_SPAN_RE.findall(text):
        s = raw.strip().strip("「」\"'")
        s = _LINE_REF_RE.sub("", s)                     # `门禁.py:123-130` ⇒ 门禁.py
        s = s.replace("\\", "/").lstrip("./")
        if not s or ":" in s or "*" in s or "?" in s or " " in s:
            continue                                    # 绝对盘符 / glob / 带说明的片段
        if "/" not in s or s.split("/", 1)[0] not in LANDED_TOPS:
            continue                                    # 证据面/工作区/裸文件名
        if not (root / s).is_file():
            continue                                    # 不存在 ⇒ 不猜（可能只是"计划中的文件名"）
        if s not in out:
            out.append(s)
    return out


def git_dirty(root: Path) -> dict[str, str]:
    """**一次** `git status --porcelain -z` 取脏文件全集 ⇒ {仓相对路径(正斜杠): XY}。

    用 `-z` 绕开 Windows 的路径引号/转义（中文路径不加引号）；`R/C` 记录后面还跟着原路径那一条，
    要跳过。取不到 git 时返回 `{}` —— fail-soft：这条判据不许把门禁变成 rc=3。
    """
    try:
        p = subprocess.run(["git", "status", "--porcelain", "-z"], cwd=str(root),
                           capture_output=True, check=False)
    except Exception:                                   # noqa: BLE001
        return {}
    items = p.stdout.split(b"\0")
    dirty: dict[str, str] = {}
    i = 0
    while i < len(items):
        rec = items[i]
        i += 1
        if len(rec) < 4:
            continue
        xy = rec[:2].decode("ascii", "replace")
        path = rec[3:].decode("utf-8", "replace")
        if xy[:1] in ("R", "C"):                        # 重命名/复制：下一条是原路径
            i += 1
        dirty[path.replace("\\", "/")] = xy
    return dirty


def load_landed_exempt(path: Path = LANDED_EXEMPT) -> dict[str, str]:
    """豁免登记：`{"DEF-...|<仓内路径>": "为什么不是漏"}`（也认裸路径 = 对所有单豁免）。

    **理由为空的条目一律不算豁免** —— 否则这个文件就成了"点一下全绿"的后门。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                   # noqa: BLE001 —— 没登记文件不算错
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v).strip() for k, v in raw.items() if str(v).strip()}


def load_landed_baseline(path: Path = LANDED_BASELINE) -> dict[str, dict]:
    """存量登记（棘轮）`{"TID|路径": {...}}`；没有登记文件 ⇒ `{}`（= 严格模式，凡命中都判红）。

    🔴 为什么需要它（2026-12-02 首次实测）：真库一次扫出 **51 张单 / 66 条**命中，而主仓当时有
    **113 个脏文件** —— 绝大多数是各车道**正在改**的在飞文件，不是"丢了"。直接判红会让缺陷单域
    长期红灯、判据失去信噪比。本仓对同类问题的既有做法 = **存量登记、只减不增**（与 D3 /
    分层体检 C 同一语义）：存量进 WARN 且明细可见，**新增的一条都不许登记**。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                   # noqa: BLE001 —— 没有登记文件 = 严格模式
        return {}
    ents = raw.get("entries") if isinstance(raw, dict) else None
    return {str(k): (v if isinstance(v, dict) else {}) for k, v in (ents or {}).items()}


def check_landed(tickets: list[dict], dirty: dict[str, str], root: Path,
                 today: date, days: int = LANDED_DAYS,
                 exempt: dict[str, str] | None = None,
                 known_map: dict[str, dict] | None = None,
                 last: dict[str, str] | None = None,
                 touched: dict[str, set[str]] | None = None) -> tuple[list[str], int, list[str], list[str]]:
    """D9 判定：近 N 天 closed 单点到的实现文件仍 `M`/`??` ⇒ 点红或记为存量。

    返回 `(fails, 新命中单据数, 已豁免明细, 存量命中 keys)`：
      · 登记豁免（带理由）⇒ 进 `exempted`（WARN 可见）；
      · 在存量基线里 ⇒ 进 `known`（WARN 汇总可见，不判红；**只许减**）；
      · 其余 ⇒ `FAIL`（新漏）。
    纯函数（`dirty` 由调用方一次取好）⇒ 自检可喂合成数据。
    """
    ex, kn = exempt or {}, known_map or {}
    fails: list[str] = []
    hits: set[str] = set()
    exempted: list[str] = []
    known_hits: list[str] = []
    for tid, closed, rel, st in _landed_hits(tickets, dirty, root, today, days,
                                            last=last, touched=touched):
        key = f"{tid}|{rel}"
        why = str(ex.get(key) or ex.get(rel) or "").strip()
        if why:
            exempted.append(f"D9 已豁免 {tid} → {rel}（{why}）")
            continue
        if key in kn:
            known_hits.append(key)
            continue
        hits.add(tid)
        fails.append(f"D9 已关单未落盘：{tid}（closed {closed}）点到的 {rel} 仍是 {st.strip()}"
                     f" —— 关单前必须 commit；若不属于本单，在 {LANDED_EXEMPT.name} 登记理由")
    return fails, len(hits), exempted, known_hits


def _landed_hits(tickets: list[dict], dirty: dict[str, str], root: Path,
                 today: date, days: int,
                 last: dict[str, str] | None = None,
                 touched: dict[str, set[str]] | None = None) -> list[tuple[str, str, str, str]]:
    """命中明细 `[(单号, closed, 仓内路径, XY)]` —— 判定与基线重铸共用同一份口径。

    **已兑现的两条排除**（否则热文件每改一次就误报一次）：
      ① 关闭留痕点名的 commit 改过该文件 ⇒ 该单的实现在那次提交里；
      ② 关单**之后**该文件又被提交过（`last[rel] > closed`）⇒ 关单时那份实现已不在工作区。
    """
    lc, tc = last or {}, touched or {}
    out: list[tuple[str, str, str, str]] = []
    for t in tickets:
        front = t.get("front") or {}
        if front.get("status") != "closed":
            continue
        closed = str(front.get("closed") or "").strip()
        try:
            d = date.fromisoformat(closed)
        except ValueError:
            continue
        age = (today - d).days
        if age < 0 or age > days:
            continue
        tid = str(front.get("id") or t.get("dir") or "?")
        _done: set[str] = set()
        for _s in _COMMIT_RE.findall(str(t.get("text") or "")):
            _done |= tc.get(_s) or set()
        for rel in _landed_candidates(str(t.get("text") or ""), root):
            st = dirty.get(rel)
            if not st:
                continue
            if rel in _done:                            # ① 关闭点名的 commit 已包含它
                continue
            if lc.get(rel, "") > closed:                # ② 关单后又提交过（严格晚于关单日）
                continue
            out.append((tid, closed, rel, st))
    return out


def recast_landed_baseline(repo: Path, tickets: list[dict], dirty: dict[str, str],
                           today: date, days: int, why: str,
                           path: Path = LANDED_BASELINE,
                           last: dict[str, str] | None = None,
                           touched: dict[str, set[str]] | None = None) -> tuple[Path, int]:
    """重铸存量基线（首次建档 / 收紧用）。`why` 必填并落盘，事后可审。

    🔴 **棘轮只许减**（Leader 2026-12-02 拍 a 案）：已有基线时，若当前命中里出现**不在基线里**
    的 key ⇒ 抛 `ValueError` 拒绝 —— 新命中必须落盘（commit）或在 `关单落盘豁免.json` 写理由，
    **不许靠重铸把它们登记成"存量"**（那正是"点一下全绿"的后门）。首次建档（文件不存在）不设限。
    """
    rows = _landed_hits(tickets, dirty, repo, today, days, last=last, touched=touched)
    _ex = load_landed_exempt()
    cur = {}
    for tid, closed, rel, st in rows:
        _k = f"{tid}|{rel}"
        if str(_ex.get(_k) or _ex.get(rel) or "").strip():
            continue                                    # 已登记豁免的不进存量（与判定同口径）
        cur[_k] = {"status": st.strip(), "closed": closed}
    old = load_landed_baseline(path)
    added = sorted(set(cur) - set(old)) if old else []
    if added:
        raise ValueError(
            f"拒绝重铸：{len(added)} 条**新命中**不在基线里（棘轮只许减）——先落盘或登记豁免："
            + "；".join(added[:5]) + ("…" if len(added) > 5 else ""))
    rec = {"schema": 1, "created": today.isoformat(), "why": why,
           "entries": {k: cur[k] for k in sorted(cur)}}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return path, len(rec["entries"])


def self_test() -> int:
    """夹具自检：正例必过、负例必红（含"验收判据被改"/"证据被改"这两条要紧的）。"""
    tmp = Path(tempfile.mkdtemp(prefix="defect_check_"))
    cases: list[tuple[str, bool, str]] = []
    try:
        good = tmp / "20261016-01"
        good.mkdir()
        (tmp / "README.md").write_text("库说明\n", encoding="utf-8")
        body = ("---\nid: DEF-20261016-01\ntitle: 好单\nstatus: open\nseverity: high\n"
                "owner: dev\nopened: 2026-10-16\nclosed: \narea: 质检\nacceptance: 判据 A\n---\n\n"
                + "".join(f"## {i + 1}. {s}\n\n正文\n" for i, s in enumerate(SECTIONS)))
        (good / "缺陷单.md").write_text(body, encoding="utf-8")
        (good / "证据_x.txt").write_text("原始证据\n", encoding="utf-8")
        tickets, fails = inspect(tmp)
        cases.append(("正例：合规单不报错", not fails, str(fails[:2])))
        base = {"evidence": {t["dir"]: t["evidence"] for t in tickets},
                "acceptance": {t["dir"]: t["acceptance_sha"] for t in tickets}}
        f2, _ = check_fingerprints(tickets, base, set())
        cases.append(("正例：指纹一致不报错", not f2, str(f2[:2])))

        # 负例：验收判据被改（红线）
        (good / "缺陷单.md").write_text(body.replace("acceptance: 判据 A", "acceptance: 判据 A（放宽了）"),
                                      encoding="utf-8")
        t3, _ = inspect(tmp)
        f3, _ = check_fingerprints(t3, base, set())
        cases.append(("负例：验收判据被改必须判红", any("验收判据被改动" in x for x in f3), str(f3[:1])))
        f3b, _ = check_fingerprints(t3, base, {"DEF-20261016-01"})
        cases.append(("负例修正：--accept 签字后放行", not any("验收判据被改动" in x for x in f3b), str(f3b[:1])))

        # ── DEF-20261201-06（2026-12-01）：**多张同时待签不再互相死锁** ──────────────────
        # 病灶：旧实现"只要还有别的 D6 不匹配就不落签字/不写基线"，而多 ID 又被 guard 拒
        # ⇒ 3 张同时改过 acceptance 时，没有任何一次调用能让它们转绿（实测靠人工回退才解开）。
        # 新口径：merge_signed() **只把已签目录写成新 hash**，其余保留基线旧 hash
        # ⇒ 逐张签可累积；未签的仍 FAIL（谁也不能靠签一张拿绿）。
        _b = {"evidence": {}, "acceptance": {f"2026010{i}-01": "old%d" % i for i in range(1, 4)}}
        _ns = {"evidence": {}, "acceptance": {f"2026010{i}-01": "new%d" % i for i in range(1, 4)}}
        _tk = [{"dir": f"2026010{i}-01", "front": {"id": f"DEF-2026010{i}-01"}} for i in range(1, 4)]
        _one = merge_signed(_ns, _b, _tk, {"DEF-20260101-01"})
        cases.append(("多张待签：只签一张 ⇒ 只有那一张入基线（其余保留旧 hash，不被顺带 bless）",
                      _one == ["20260101-01"], str(_one)))
        _all = merge_signed(_ns, _b, _tk, {f"DEF-2026010{i}-01" for i in range(1, 4)})
        cases.append(("多张待签：一次签三张 ⇒ 三张都入基线（多 ID 形态）",
                      sorted(_all) == ["20260101-01", "20260102-01", "20260103-01"], str(sorted(_all))))
        _none = merge_signed(_ns, _b, _tk, set())
        cases.append(("负例：不给 accept ⇒ 一个都不入基线（不许白拿）", _none == [], str(_none)))
        # guard 层：--accept A B 多值必须被放行（旧实现 ⇒ bad_args「多余的位置参数」）
        from _cli import guard as _g  # noqa: PLC0415
        _want = ["--accept", "A", "B", "--by", "s", "--why", "w"]
        _argv = _g(list(_want), ["--accept", "--by", "--why"], "u",
                   ["--accept", "--by", "--why"], "t", False,
                   multi_flags=("--accept",))
        cases.append(("guard 层：--accept A B 多值被放行（旧实现 ⇒ bad_args 多余位置参数）",
                      _argv == _want, str(_argv)))

        # 负例：证据被覆盖
        (good / "证据_x.txt").write_text("被改过的证据\n", encoding="utf-8")
        t4, _ = inspect(tmp)
        f4, _ = check_fingerprints(t4, base, set())
        cases.append(("负例：证据被改必须判红", any("证据文件被改动" in x for x in f4), str(f4[:1])))

        # 负例：六段没写完（占位符）
        (good / "缺陷单.md").write_text(body.replace("## 1. 现象\n\n正文", "## 1. 现象\n\n（待填）"),
                                      encoding="utf-8")
        t5, f5 = inspect(tmp)
        cases.append(("负例：占位符未填必须判红", any("占位符" in x for x in f5), str(f5[:1])))

        # 负例：目录名不合规 / 缺单据文件
        (tmp / "乱名字").mkdir()
        (tmp / "20261016-09").mkdir()
        t6, f6 = inspect(tmp)
        cases.append(("负例：目录名不合规必须报出", any("目录名不合规" in x for x in f6), str(f6[:2])))
        cases.append(("负例：缺 缺陷单.md 必须报出", any("缺 `缺陷单.md`" in x for x in f6), str(f6[:2])))

        # 负例：closed 但没有关闭留痕
        (good / "缺陷单.md").write_text(body.replace("status: open", "status: closed")
                                       .replace("closed: \n", "closed: 2026-10-16\n"), encoding="utf-8")
        t7, f7 = inspect(tmp)
        cases.append(("负例：closed 无「**关闭（」留痕必须判红",
                      any("没有「**关闭" in x for x in f7), str(f7[:1])))

        # D7（2026-10-27 收严）：过期**且无复核日** ⇒ FAIL（旧口径是"只 WARN"）
        # ⚠️ 先把上一条用例改成 closed 的夹具还原（夹具顺序错会让这条假绿）
        (good / "缺陷单.md").write_text(body, encoding="utf-8")
        t8, _ = inspect(tmp)
        f8, w8, s8 = check_stale(t8, stale_days=0, today=date(2026, 11, 1))
        cases.append(("负例 D7：过期且无 `review_by` 必须判红（旧口径只 WARN ⇒ 积压无人拦）",
                      len(f8) > 0 and len(s8) == 0, str(f8[:1]) + str(w8[:1])))
        # 正例 D7：过期但**已排期到未来** ⇒ 不算 stale（验收判据 ① 的另一种合格形态）
        (good / "缺陷单.md").write_text(
            body.replace("area: 质检", "area: 质检\nreview_by: 2026-12-31"), encoding="utf-8")
        t9, _ = inspect(tmp)
        f9, w9, s9 = check_stale(t9, stale_days=0, today=date(2026, 11, 1))
        cases.append(("正例 D7：过期但 `review_by` 在未来 ⇒ 不判红、单列「已排期」",
                      not f9 and len(s9) == 1, str(f9[:1]) + str(s9[:1])))
        # 负例 D7：复核日**已过** ⇒ 判红（比没排期更该拦）
        (good / "缺陷单.md").write_text(
            body.replace("area: 质检", "area: 质检\nreview_by: 2026-10-01"), encoding="utf-8")
        t10, _ = inspect(tmp)
        f10, _, _ = check_stale(t10, stale_days=0, today=date(2026, 11, 1))
        cases.append(("负例 D7：复核日已过仍未清 ⇒ 判红",
                      any("已过" in x for x in f10), str(f10[:1])))
        # 负例 D7：复核日写成非日期 ⇒ 判红（排期写不成日期 = 没排期）
        (good / "缺陷单.md").write_text(
            body.replace("area: 质检", "area: 质检\nreview_by: 下个月吧"), encoding="utf-8")
        t11, _ = inspect(tmp)
        f11, _, _ = check_stale(t11, stale_days=0, today=date(2026, 11, 1))
        cases.append(("负例 D7：`review_by` 不是 YYYY-MM-DD ⇒ 判红",
                      any("不是 YYYY-MM-DD" in x for x in f11), str(f11[:1])))
        # 正例 D7：未过期 ⇒ 不进任何桶（不给"还早"的单添噪音）
        (good / "缺陷单.md").write_text(body, encoding="utf-8")
        t12, _ = inspect(tmp)
        f12, w12, s12 = check_stale(t12, stale_days=14, today=date(2026, 10, 20))
        cases.append(("正例 D7：未过期 ⇒ 不进 fails/warns/scheduled",
                      not f12 and not w12 and not s12, f"{f12}{w12}{s12}"))
        # D8（2026-11-05）：在册单的正文 `> 状态：` 行必须 == frontmatter
        # ⚠️ 夹具自带这一行（第一版拿 `# 标题` 当锚点 —— 夹具里根本没有那行，自己红了一次）
        _d8_body = ("---\nid: DEF-20261016-01\ntitle: 好单\nstatus: open\nseverity: high\n"
                    "owner: dev\nopened: 2026-10-16\nclosed: \narea: 质检\nacceptance: 判据 A\n---\n\n"
                    "> 状态：`open`｜证据只增不改\n\n"
                    + "".join("## %d. %s\n\n正文\n" % (i + 1, sec) for i, sec in enumerate(SECTIONS)))
        (good / "缺陷单.md").write_text(_d8_body, encoding="utf-8")
        t13, _ = inspect(tmp)
        f13, n13 = check_status_line(t13)
        cases.append(("正例 D8：在册单正文状态行 == frontmatter ⇒ 不报错（在册 %d 张）" % n13,
                      not f13 and n13 == 1, f"n={n13} {f13[:1]}"))
        # 负例化身①：把那一行删掉 ⇒ 必须判红（缺行也是漂移）
        (good / "缺陷单.md").write_text(
            _d8_body.replace("> 状态：`open`｜证据只增不改\n\n", ""), encoding="utf-8")
        t14, _ = inspect(tmp)
        f14, n14 = check_status_line(t14)
        cases.append(("负例 D8：在册单缺 `> 状态：` 行 ⇒ 判红", any("没有" in x for x in f14),
                      f"n={n14} {f14[:1]}"))
        # 负例化身②：那一行说 closed、frontmatter 是 open ⇒ 必须判红（list 与 show 打架）
        (good / "缺陷单.md").write_text(
            _d8_body.replace("> 状态：`open`", "> 状态：`closed`"), encoding="utf-8")
        t15, _ = inspect(tmp)
        f15, n15 = check_status_line(t15)
        cases.append(("负例 D8：正文 `closed` vs frontmatter `open` ⇒ 判红",
                      any("不一致" in x for x in f15), f"n={n15} {f15[:1]}"))
        # 正例：不在册（closed）的单**不看**（历史 229 张不许被本判据判红）
        (good / "缺陷单.md").write_text(
            _d8_body.replace("status: open", "status: closed")
                .replace("closed: \n", "closed: 2026-11-05\n"), encoding="utf-8")
        t16, _ = inspect(tmp)
        f16, n16 = check_status_line(t16)
        cases.append(("正例 D8：不在册（closed）⇒ 不查（正文写 open 也不算红，存量交给 sync）",
                      not f16 and n16 == 0, f"n={n16} {f16[:1]}"))
        # ── D9（DEF-20261202-02）：关单落盘 —— closed 单点到的实现文件不许还 dirty ──────────
        _real = "scripts/v2/质检/缺陷单体检.py"          # 真实存在的仓内文件（拿它当夹具）
        _t9 = [{"dir": "20261202-09", "front": {"id": "DEF-20261202-09", "status": "closed",
                                                "closed": "2026-12-02"},
                "text": f"改了 `{_real}` 与 `{_real}:120-140`（同一文件写两次只算一条）"}]
        _d0, _h0, _, _ = check_landed(_t9, {}, ROOT, date(2026, 12, 2))
        cases.append(("D9 正例：closed 单点到的文件已入库（dirty 空）⇒ 不报",
                      _d0 == [] and _h0 == 0, str(_d0[:1])))
        _d1, _h1, _, _ = check_landed(_t9, {_real: " M"}, ROOT, date(2026, 12, 2))
        cases.append(("D9 负例：closed 单的文件仍 dirty ⇒ 必红，点名 单号+文件+状态（同一文件不重复计数）",
                      len(_d1) == 1 and "DEF-20261202-09" in _d1[0] and _real in _d1[0]
                      and "M" in _d1[0] and _h1 == 1, str(_d1[:1])))
        _d2, _, _e2, _ = check_landed(_t9, {_real: " M"}, ROOT, date(2026, 12, 2),
                                   exempt={f"DEF-20261202-09|{_real}": "正文只是引用背景文件"})
        cases.append(("D9 正例：登记豁免（带理由）⇒ 不红，且豁免明细可见（进 WARN 不静默）",
                      _d2 == [] and len(_e2) == 1, f"{_d2[:1]} {_e2[:1]}"))
        _d2b, _, _, _ = check_landed(_t9, {_real: " M"}, ROOT, date(2026, 12, 2),
                                  exempt={f"DEF-20261202-09|{_real}": "   "})
        cases.append(("D9 负例：豁免**理由为空** ⇒ 不算豁免（不许靠空串开后门）", len(_d2b) == 1,
                      str(_d2b[:1])))
        # 棘轮（2026-12-02 首次实测 51 单/66 条存量、主仓 113 个脏文件 ⇒ 存量登记、新增判红）
        _d2c, _h2c, _, _k2c = check_landed(_t9, {_real: " M"}, ROOT, date(2026, 12, 2),
                                           known_map={f"DEF-20261202-09|{_real}": {"status": " M"}})
        cases.append(("D9 棘轮正例：存量基线里的命中 ⇒ 不判红，但进 known（可见、只许减）",
                      _d2c == [] and _h2c == 0 and _k2c == [f"DEF-20261202-09|{_real}"],
                      f"{_d2c[:1]} {_k2c[:1]}"))
        _d2d, _, _, _k2d = check_landed(_t9, {_real: " M"}, ROOT, date(2026, 12, 2),
                                        known_map={"DEF-20261202-08|别的.py": {}})
        cases.append(("D9 棘轮负例：**没登记**的新命中 ⇒ 必红（棘轮只挡存量、不挡新增）",
                      len(_d2d) == 1 and _k2d == [], str(_d2d[:1])))
        # 棘轮只许减（Leader 2026-12-02 拍 a 案）：已有基线时重铸**不许新增条目**
        _bp = tmp / "landed_base.json"
        _tk_a = [{"dir": "20261202-09", "front": {"id": "DEF-20261202-09", "status": "closed",
                                                  "closed": "2026-12-02"}, "text": f"`{_real}`"}]
        recast_landed_baseline(ROOT, _tk_a, {_real: " M"}, date(2026, 12, 2), 7,
                               "自检：首次建档", path=_bp)
        _refused = False
        try:
            recast_landed_baseline(
                ROOT, _tk_a + [{"dir": "20261202-10",
                                "front": {"id": "DEF-20261202-10", "status": "closed",
                                          "closed": "2026-12-02"},
                                "text": "`scripts/v2/缺陷单.py`"}],
                {_real: " M", "scripts/v2/缺陷单.py": " M"},
                date(2026, 12, 2), 7, "自检：试图把新命中登记成存量", path=_bp)
        except ValueError:
            _refused = True
        cases.append(("D9 棘轮负例：重铸**不许增**（新命中必须落盘/豁免，不许登记成存量）", _refused,
                      str(_refused)))
        _t_open = [{"dir": "20261202-09", "front": {"id": "DEF-20261202-09", "status": "open",
                                                    "closed": ""}, "text": f"`{_real}`"}]
        _d3, _, _, _ = check_landed(_t_open, {_real: "??"}, ROOT, date(2026, 12, 2))
        cases.append(("D9 负例：open/fixing 单不判（只判 closed）", _d3 == [], str(_d3[:1])))
        _t_old = [{"dir": "20261101-01", "front": {"id": "DEF-20261101-01", "status": "closed",
                                                   "closed": "2026-11-01"}, "text": f"`{_real}`"}]
        _d4, _, _, _ = check_landed(_t_old, {_real: " M"}, ROOT, date(2026, 12, 2))
        cases.append(("D9 负例：超过 7 天的 closed 单不回溯（否则一次红灯刷屏）", _d4 == [],
                      str(_d4[:1])))
        _t_ev = [{"dir": "20261202-09", "front": {"id": "DEF-20261202-09", "status": "closed",
                                                  "closed": "2026-12-02"},
                  "text": ("证据 `工作区\\缺陷单\\20261202-09\\证据_x.txt`、"
                           "绝对 `E:\\A-data\\" + _real.replace("/", "\\") + "`、glob `scripts/v2/*.py`、"
                           "不存在 `scripts/v2/不存在.py`、裸名 `缺陷单.py`")}]
        _d5, _, _, _ = check_landed(_t_ev, {"工作区/缺陷单/20261202-09/证据_x.txt": "??",
                                         _real: " M"}, ROOT, date(2026, 12, 2))
        cases.append(("D9 负例：证据面/绝对路径/glob/不存在/裸文件名 一律不猜（解析不到不当漏）",
                      _d5 == [], str(_d5[:1])))
        # 端到端（验收判据 ②）：真 git 仓里 dirty ⇒ 红；`git commit` 后同一夹具 ⇒ 绿。
        if shutil.which("git"):
            _repo = tmp / "gitrepo"
            (_repo / "scripts").mkdir(parents=True)
            _f9 = _repo / "scripts" / "x.py"
            _f9.write_text("print(1)\n", encoding="utf-8")
            for _cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
                subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                                "-c", "core.autocrlf=false"] + _cmd,
                               cwd=str(_repo), capture_output=True, check=False)
            _tk9 = [{"dir": "20261202-09", "front": {"id": "DEF-20261202-09", "status": "closed",
                                                     "closed": "2026-12-02"},
                     "text": "实现 `scripts/x.py`"}]
            _e_clean = check_landed(_tk9, git_dirty(_repo), _repo, date(2026, 12, 2))[0]
            _f9.write_text("print(2)\n", encoding="utf-8")
            _e_dirty = check_landed(_tk9, git_dirty(_repo), _repo, date(2026, 12, 2))[0]
            subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                            "commit", "-qam", "fix"], cwd=str(_repo),
                           capture_output=True, check=False)
            _e_ok = check_landed(_tk9, git_dirty(_repo), _repo, date(2026, 12, 2))[0]
            cases.append(("D9 端到端：dirty ⇒ 红；`git commit` 后同一夹具 ⇒ 绿（真 `git status -z`）",
                          _e_clean == [] and len(_e_dirty) == 1 and _e_ok == [],
                          f"{_e_clean[:1]} {_e_dirty[:1]} {_e_ok[:1]}"))
        else:
            print("  [SKIP] D9 端到端：本机无 git（纯函数用例仍覆盖判定；此处显式跳过，不冒充通过）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("== 缺陷单体检 --self-test ==")
    ok = True
    for label, passed, detail in cases:
        ok = ok and passed
        print(f"  {'PASS' if passed else 'FAIL'}  {label}" + (f"   [{detail[:70]}]" if not passed else ""))
    print(f"==> {'自检通过' if ok else '自检失败'}（{len(cases)} 例）")
    return 0 if ok else 1


def _write_signature_log(accept: set[str], base: dict, new_state: dict,
                         signer: str, why: str) -> None:
    """把 `--accept` 的签字追加成审计流水（**只增不改**，D6 事后可追溯）。

    为什么另开一个 jsonl 而不是改基线：基线每次全绿就被整体重写（`BASELINE.write_text`），
    事中那次改动在磁盘上会被抹平 —— 2026-10-24 实测「68 张全部与基线一致」，
    「昨天的判据改动」已不可从指纹侧追溯。流水文件只 append，永不重写。
    """
    import datetime as _dt
    p = BASELINE.parent / "缺陷单签字.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for tid in sorted(accept):
        olds = [d for d, sha in base.get("acceptance", {}).items()
                if sha != new_state.get("acceptance", {}).get(d)]
        rows.append({"ts": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                     "id": tid, "by": signer, "why": why,
                     "changed_dirs": olds,
                     "old_sha": {d: base.get("acceptance", {}).get(d) for d in olds},
                     "new_sha": {d: new_state.get("acceptance", {}).get(d) for d in olds}})
    with p.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"  签字已留痕：{p}（{len(rows)} 条）")


def main() -> int:
    _force_utf8()
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    as_json = "--json" in args
    accept: set[str] = set()
    stale_days = 14
    landed_days = LANDED_DAYS
    signer = ""
    sign_why = ""
    for i, a in enumerate(args):
        if a == "--accept":
            j = i + 1
            while j < len(args) and not args[j].startswith("--"):
                accept.add(args[j])
                j += 1
        if a == "--by" and i + 1 < len(args):
            signer = args[i + 1]
        if a == "--why" and i + 1 < len(args):
            sign_why = args[i + 1]
        if a == "--stale-days" and i + 1 < len(args):
            try:
                stale_days = int(args[i + 1])
            except ValueError:
                print("--stale-days 需要整数", file=sys.stderr)
                return 2
        if a == "--landed-days" and i + 1 < len(args):
            try:
                landed_days = int(args[i + 1])
            except ValueError:
                print("--landed-days 需要整数", file=sys.stderr)
                return 2

    # 🔴 2026-10-24（老板 grill 选项 A）：`--accept` 是「改什么算合格」的签字通道，
    # 必须留下**谁签的 / 为什么 / 旧指纹→新指纹**。此前只有一句口头授权，
    # 会话结束就只剩代码注释里的自述（复盘 2026-10-23 撞到的实例）。
    if accept and not (signer and sign_why):
        print("bad_args: --accept 必须同时给 --by <签字人> 与 --why <理由>"
              "（改验收判据 = 改「什么算合格」，签字要可追溯）", file=sys.stderr)
        return 2

    tickets, fails = inspect(DEFECT_ROOT)
    # `--recast-landed-baseline`：把当前 D9 命中写成存量登记（首次实测 / 收紧）。**理由必填**。
    if "--recast-landed-baseline" in args:
        if not sign_why:
            print("bad_args: --recast-landed-baseline 必须带 --why <为什么现在登记这批存量>",
                  file=sys.stderr)
            return 2
        try:
            _p, _n = recast_landed_baseline(
                ROOT, tickets, git_dirty(ROOT), date.today(), landed_days, sign_why,
                last=git_last_commit(ROOT, date.today() - timedelta(days=landed_days + 7)),
                touched=commits_touch(ROOT, {s for t in tickets
                                             for s in _COMMIT_RE.findall(str(t.get("text") or ""))}))
        except ValueError as _e:                      # 棘轮只许减：新命中不许登记成存量
            print(f"bad_args: {_e}", file=sys.stderr)
            return 2
        print(f"✓ 已收紧 D9 存量 {_n} 条 → {_p}")
        return 0
    base = load_baseline()
    f2, new_state = check_fingerprints(tickets, base, accept)
    fails.extend(f2)
    # 🔴 2026-12-01（`DEF-20261201-06`）：**签字通道不再"多张待签即死锁"**。
    #
    # 旧实现：`if accept and not fails:` —— 只要库里还有**别的** D6 不匹配，本次签字就既不落流水、
    # 也不写基线 ⇒ 3 张同时待签时**没有任何一次调用**能让它们转绿（当天实测：只能把其它单临时
    # 回退成基线文、逐张签；18-01 还出现过"单内写已签、基线仍是旧 hash"）。
    #
    # 新口径（**不放宽 D6**，只是把"逐张签字"变成可累积）：
    #   · **只把本次 `accept` 覆盖到的 dir 写成新 hash**；其余 dir **保留基线旧 hash**
    #     ⇒ 绝不顺带 bless 未签字的改动（那才是真正的放宽）；
    #   · 本次覆盖到改动 ⇒ 落签字流水 + 立即写基线 ⇒ 下一轮只需签剩下的；
    #   · 其它 D6 仍逐条进 `fails`（整体仍 rc=1）⇒ 谁也不能靠"签一张"拿到绿。
    _signed = merge_signed(new_state, base, tickets, accept)
    if _signed:
        _apply_signed(new_state, base, tickets, accept, signer, sign_why)
    stale_fails, warns, sched = check_stale(tickets, stale_days, date.today())
    fails.extend(stale_fails)
    # D8（2026-11-05）：在册单的正文状态行必须与 frontmatter 一致（`list` vs `show` 不许打架）
    d8_fails, d8_checked = check_status_line(tickets)
    fails.extend(d8_fails)
    # D9（2026-12-02，DEF-20261202-02）：**关单落盘** —— 近 N 天 closed 单点到的实现文件仍 dirty ⇒ 红。
    #   `git status` **整库一次**取全集再与每单解析出的路径求交集（不逐单慢扫）。
    _dirty = git_dirty(ROOT)
    _known = load_landed_baseline()
    # 精度两条（见 `_landed_hits` 注释）：关单留痕点名的 commit 改过它 / 关单后又提交过 ⇒ 已兑现。
    _last = git_last_commit(ROOT, date.today() - timedelta(days=landed_days + 7))
    _touched = commits_touch(ROOT, {s for t in tickets
                                    for s in _COMMIT_RE.findall(str(t.get("text") or ""))})
    d9_fails, d9_hits, d9_exempted, d9_known = check_landed(
        tickets, _dirty, ROOT, date.today(), days=landed_days,
        exempt=load_landed_exempt(), known_map=_known, last=_last, touched=_touched)
    fails.extend(d9_fails)
    warns.extend(d9_exempted)
    if d9_known:
        _n_tk = len({k.split("|", 1)[0] for k in d9_known})
        warns.append(f"D9 存量未落盘 {_n_tk} 张单 / {len(d9_known)} 条（已登记在 "
                     f"{LANDED_BASELINE.name}，只许减；明细见 --json facts.d9_known）")
    _d9_stale = sorted(set(_known) - set(d9_known))
    if _d9_stale:
        warns.append(f"D9 基线有 {len(_d9_stale)} 条已不再命中（可 --recast-landed-baseline 收紧）")
    counts = {s: sum(1 for t in tickets if t["front"].get("status") == s) for s in STATUSES}
    facts = {"n": len(tickets), "counts": counts,
             "ids": [t["front"].get("id", "?") for t in tickets],
             "stale_warns": len(warns), "stale_fails": len(stale_fails),
             "stale_scheduled": len(sched), "stale_days": stale_days,
             "scheduled": sched, "d8_checked": d8_checked, "d8_fails": len(d8_fails),
             # D9（DEF-20261202-02）：关单落盘 —— 一次 git status 的脏文件数 / 新命中 / 存量 / 豁免
             "d9_dirty_files": len(_dirty), "d9_hits": len(d9_fails),
             "d9_tickets": d9_hits, "d9_exempted": len(d9_exempted), "d9_days": landed_days,
             "d9_known": d9_known, "d9_baseline_entries": len(_known), "d9_stale": _d9_stale}
    if as_json:
        print(json.dumps({"schema": 1, "ok": not fails, "problems": fails, "warns": warns,
                          "facts": facts}, ensure_ascii=False))
        return 0 if not fails else 1
    print("== 缺陷单体检（工作区\\缺陷单\\<YYYYMMDD>-NN\\）==")
    print(f"  在库 {facts['n']} 张：open {counts['open']} / fixing {counts['fixing']} / "
          f"closed {counts['closed']} / accepted {counts['accepted']}｜"
          f"证据文件 {sum(len(t['evidence']) for t in tickets)} 个（指纹已核）")
    for s in sched:
        print(f"  {s}")
    for w in warns:
        print(f"  {w}")
    if fails:
        print(f"\n==> FAIL（{len(fails)} 条）")
        for p in fails:
            print(f"  - {p}")
        return 1
    # 基线只在**没有 FAIL** 时落盘（否则会把坏状态固化成"合法"）
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(json.dumps(new_state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  D9 关单落盘：近 {landed_days} 天 closed 单 × 脏文件全集 {len(_dirty)} 个 ⇒ "
          f"新命中 {len(d9_fails)} 条（{d9_hits} 张单）/ 存量 {len(d9_known)} 条"
          f"（基线 {len(_known)} 条）"
          + (f"；已豁免 {len(d9_exempted)} 条（见 WARN）" if d9_exempted else ""))
    print(f"\n==> PASS：D1~D9 全过（在册单正文状态行已核 {d8_checked} 张；指纹基线 {BASELINE}）"
          + (f"；{len(sched)} 张已排期复核（未过期或已约复核日）" if sched else "")
          + (f"；{len(warns)} 条 WARN" if warns else ""))
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--accept', '--by', '--why', '--json', '--self-test', '--stale-days',
                    '--landed-days', '--recast-landed-baseline')
    _VALUE_FLAGS = ('--accept', '--by', '--why', '--stale-days', '--landed-days')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    # 🔴 2026-12-06（DEF-20261203-04 ①）：**不许起别名**（原 `as _guard_q`）。F2 按 AST 调用名认
    #    `_cli.guard_argv`，别名 ⇒ 被判成"无 --help 路径"。改回规范名，行为与输出不变。
    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="缺陷单体检", allow_positional=False,
              # DEF-20261201-06：签字通道允许多个 ID（check_fingerprints 本来就按集合工作）
              multi_flags=("--accept",))
    sys.exit(main())
