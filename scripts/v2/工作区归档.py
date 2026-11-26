# -*- coding: utf-8 -*-
r"""工作区归档.py —— 把工作区里**已冷却**的任务目录搬到 G 盘归档区，原路径留 junction。

为什么要有它（2026-10-24 老板令："工作区 100 多 G，可以不用删，归档到 G 盘"）
=============================================================================
工作区实测 **231 GB / 48,260 文件**，占 E 盘（476.9 GB）一半；E 盘只剩 94 GB 可用。
但工作区**不进快照**（`backup.rs::EXCLUDE_PREFIXES` 含 `工作区`，例外只有 `工作区/缺陷单`）
⇒ 它是纯过程文件区，按 AGENTS「文件与工作区」本来就是"可整体清理"，删了不丢事实。
老板要求**不删**（要能回看证据）⇒ 本模块做**归档而非删除**：
  · 数据实体搬 `G:\A-data_archive\<批次>\<原条目名>`；
  · E 盘原路径留 **NTFS junction**（目录联接）⇒ 路径逐字不变，历史证据仍可打开；
  · 台账落归档区（`归档台账.jsonl` + `归档说明.md`），可 `--restore` 一键还原。

判据（`--plan` 的候选规则，全部可解释、可由 `--json` 复核）
============================================================
A. **冷却**：条目内**最新文件** mtime 早于 `--cooled-before`（缺省 = 今天 − 4 天）。
   注意量的是**内部最新文件**，不是目录 mtime —— 目录 mtime 会被"删子项"改写。
B. **例外白名单**（`KEEP_ALWAYS`，永不归档）：
   · `缺陷单` —— 备份例外（判据凭据），且门禁 D5/D6 直读；
   · `_归档盘点_*` / `工作区归档_*` —— 盘点与台账自身。
   `--keep` 可追加（逗号分隔）。
C. **在役落点**由 `--keep` 显式保护（如 `回测` = 当前回测临时 run 落点）。

实测背景（2026-10-24 盘点，证据 `工作区\_归档盘点_20261024\体积与冷却期.csv`）
==============================================================================
  回测runs              73.7 GB —— DEF-20261022-15 修复前的**误落点**（1,619 目录），
                                   2026-10-23 起改落 `工作区\回测\runs\`（见 apps\strategy\cli.py:1199）
  加密恐慌反转_20261023  67.9 GB —— 当日仍在写的研究目录（D 组，自动排除）
  回测                  28.3 GB —— 当前在役落点（`--keep` 保护）
  加密剥头皮_20261007    27.2 GB —— 10-07 历史研究
  其余 400+ 条目各 ≤9 GB

用法
====
    %PY% scripts\v2\工作区归档.py --plan [--json]            # 只列候选（不动盘）
    %PY% scripts\v2\工作区归档.py --apply --yes [--min-mb 500]  # 执行归档（robocopy /MOVE + junction）
    %PY% scripts\v2\工作区归档.py --verify                   # 校验所有 junction 可用且与台账一致
    %PY% scripts\v2\工作区归档.py --restore 加密剥头皮_20261007 --yes
    %PY% scripts\v2\工作区归档.py --self-test                # 小夹具全流程回归（能变红）

退出码（CLI 接口规范）：0 = ok / 1 = 有失败（rejected）/ 2 = bad_args。

⚠️ **不要对 `工作区` 做递归扫描时把 junction 当数据**：`Get-ChildItem -Recurse` 会进入
junction（跨盘读 G 盘机械盘，慢）；扫描工作区请按一层目录或显式排除 junction。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from 路径 import ROOT  # noqa: E402  —— 仓根单一来源（路径.py）
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

WS = ROOT / "工作区"
ARCHIVE_ROOT_DEFAULT = Path(r"G:\A-data_archive")
DEFAULT_COOL_DAYS = 4
#: 永不归档（判据/台账/盘点自身）
KEEP_ALWAYS = ("缺陷单", "_归档盘点_20261024", "工作区归档_20261024")
#: 当前在役落点（回测临时 run 目录，见 apps\strategy\cli.py:1199）
#:
#: ⚠️ 2026-10-26（DEF-20261026-17）：`回测` **仍然不进归档**，但原因变了 ——
#: 它现在有自己的回收入口 `strategy runs prune`（缺省 dry-run；`--apply` 先移到
#: `G:\A-data_archive\回测runs_pruned_<日期>\`，可回滚）。**不用本工具的整目录归档**，
#: 是因为 run 是"高频新增、逐个退役"的子目录：搬整个 `回测` 只会造一个巨大 junction，
#: 而 prune 是 run 粒度 + 带保留策略（keep-last / older-than）的。
KEEP_DEFAULT = ("回测",)


# ─────────────────────────── 基础工具 ───────────────────────────

def is_junction(p: Path) -> bool:
    """Windows 目录 junction（IO_REPARSE_TAG_MOUNT_POINT）判定。

    与 `scripts\v2\路径.py::is_junction` 同款口径（`os.path.islink()` 对 junction 返回 False）。
    """
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == 0xA0000003


def walk_stats(p: Path, limit_files: int = 0) -> dict:
    """(文件数, 总字节, 内部最新文件 mtime, 最深路径长度)。流式，不把整棵树读进内存。"""
    files = 0
    nbytes = 0
    newest = 0.0
    too_deep = False
    stack = [str(p)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for ent in it:
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            stack.append(ent.path)
                        else:
                            stt = ent.stat(follow_symlinks=False)
                            files += 1
                            nbytes += stt.st_size
                            if stt.st_mtime > newest:
                                newest = stt.st_mtime
                    except OSError:
                        too_deep = True
        except OSError:
            too_deep = True
        if limit_files and files > limit_files:
            break
    return {
        "files": files,
        "bytes": nbytes,
        "newest_mtime": newest,
        "read_errors": too_deep,
    }


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def _parse_day(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d")


# ─────────────────────────── 候选规划 ───────────────────────────

def plan(
    cooled_before: datetime,
    keep: tuple[str, ...] = (),
    min_mb: float = 0.0,
    max_mb: float = 1e18,
) -> list[dict]:
    """列出候选（不动盘）。返回按体积降序的 dict 列表。"""
    keep_all = tuple(KEEP_ALWAYS) + tuple(KEEP_DEFAULT) + tuple(keep)
    out: list[dict] = []
    for ent in sorted(WS.iterdir()):
        name = ent.name
        if name in keep_all or any(name.startswith(k) for k in KEEP_ALWAYS if k.endswith("*")):
            continue
        if ent.is_dir() and is_junction(ent):
            continue  # 已归档过
        if ent.is_file():
            mtime = ent.stat().st_mtime
            if mtime >= cooled_before.timestamp():
                continue
            mb = ent.stat().st_size / 1024 / 1024
            if min_mb <= mb <= max_mb:
                out.append({"name": name, "kind": "FILE", "mb": round(mb, 1), "files": 1,
                            "newest": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")})
            continue
        st = walk_stats(ent)
        if st["files"] == 0:
            # 2026-11-26 事故：空目录 newest_mtime=0 ⇒ 被当成 1970 年的冷却条目，
            # 把正被写入的任务目录（工作区\磁盘清理_20261126）搬去 G，robocopy /MOVE 删源时
            # 撞上被占用的日志文件 ⇒ src_not_cleaned 半移动。无文件的目录没有可归档内容，一律跳过。
            continue
        newest = datetime.fromtimestamp(st["newest_mtime"]) if st["newest_mtime"] else datetime(1970, 1, 1)
        if newest >= cooled_before:
            continue
        mb = st["bytes"] / 1024 / 1024
        if not (min_mb <= mb <= max_mb):
            continue
        out.append({
            "name": name, "kind": "DIR", "mb": round(mb, 1), "files": st["files"],
            "newest": newest.strftime("%Y-%m-%d %H:%M"), "read_errors": st["read_errors"],
        })
    out.sort(key=lambda r: r["mb"], reverse=True)
    return out


# ─────────────────────────── 执行 / 校验 ───────────────────────────

def _robocopy_move(src: Path, dst: Path, threads: int = 16) -> tuple[int, str]:
    """robocopy /MOVE：复制后删源（含源目录）。rc 0-7 = 成功，≥8 = 失败。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "robocopy", str(src), str(dst), "/MOVE", "/E",
        "/NFL", "/NDL", "/NJH", "/NJS", "/NP", f"/MT:{threads}", "/R:1", "/W:1",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
    return r.returncode, "\n".join(tail[-6:])


def _make_junction(link: Path, target: Path) -> tuple[bool, str]:
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = r.returncode == 0 and is_junction(link)
    return ok, ((r.stdout or "") + (r.stderr or "")).strip()


def _append_ledger(archive_root: Path, rec: dict) -> None:
    path = archive_root / "归档台账.jsonl"
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def apply_one(rec: dict, archive_root: Path, batch: str, dry: bool = False) -> dict:
    """归档单个条目：目录 = robocopy /MOVE + junction；文件 = 直接移动（文件不能建 junction）。

    2026-10-24 首版踩坑：对**顶层散落文件**（`_tmp_*.py` / `_bak_*.md` …）也调 robocopy，
    rc=16 `ERROR 267 The directory name is invalid` —— robocopy 的源必须是**目录**。
    现按 `kind` 分流；数据未动（失败条目全留在 E 盘原地）。
    """
    name = rec["name"]
    src = WS / name
    dst = archive_root / batch / name
    kind = rec.get("kind") or ("FILE" if src.is_file() else "DIR")
    out = {"name": name, "mb": rec["mb"], "files": rec.get("files"), "src": str(src),
           "dst": str(dst), "batch": batch, "kind": kind, "status": "?", "rc": None, "detail": ""}
    if dry:
        out["status"] = "dry"
        return out
    if not src.exists() and not is_junction(src):
        out["status"] = "missing"
        return out
    if dst.exists():
        out["status"] = "dst_exists"
        return out

    if kind == "FILE":
        dst.parent.mkdir(parents=True, exist_ok=True)
        before = src.stat().st_size
        shutil.move(str(src), str(dst))
        after = dst.stat().st_size if dst.exists() else -1
        same = after == before
        out.update(status="ok" if same else "verify_failed",
                   detail=f"file {before}->{after}（文件不能建 junction，路径随移动消失；可用 --restore 还原）")
        if same:
            _append_ledger(archive_root, {
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "batch": batch, "name": name, "src": str(src), "dst": str(dst),
                "kind": "FILE", "link": "none",
                "files": 1, "bytes": before, "newest": rec.get("newest"), "status": "ok",
            })
        return out

    before = walk_stats(src)
    rc, msg = _robocopy_move(src, dst)
    out["rc"] = rc
    if rc >= 8:
        out.update(status="move_failed", detail=msg)
        return out
    if src.exists():
        # robocopy 没删净源目录（残骸）⇒ 不建 junction（否则数据两处、口径混乱）
        out.update(status="src_not_cleaned", detail=f"src still exists; robocopy rc={rc} {msg}")
        return out
    ok, jmsg = _make_junction(src, dst)
    if not ok:
        out.update(status="junction_failed", detail=jmsg)
        return out
    after = walk_stats(src)          # 经 junction 读回
    dst_stats = walk_stats(dst)      # 归档实体
    same = (after["files"] == before["files"] == dst_stats["files"]
            and after["bytes"] == before["bytes"] == dst_stats["bytes"])
    out.update(status="ok" if same else "verify_failed",
               detail=f"files {before['files']}->{dst_stats['files']}->{after['files']} "
                      f"bytes {before['bytes']}->{dst_stats['bytes']}->{after['bytes']}")
    if same:
        _append_ledger(archive_root, {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "batch": batch, "name": name, "src": str(src), "dst": str(dst),
            "kind": "DIR", "link": "junction",
            "files": before["files"], "bytes": before["bytes"],
            "newest": rec.get("newest"), "status": "ok",
        })
    return out


def read_ledger(archive_root: Path) -> list[dict]:
    path = archive_root / "归档台账.jsonl"
    if not path.exists():
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows


def verify(archive_root: Path) -> dict:
    """校验台账里每条归档：junction 在 + 目标在 + 文件数/字节一致。"""
    rows = read_ledger(archive_root)
    bad: list[dict] = []
    for r in rows:
        src = Path(r["src"])
        dst = Path(r["dst"])
        kind = r.get("kind", "DIR")
        item = {"name": r["name"], "ok": True, "why": ""}
        if kind == "FILE":
            # 文件不能建 junction（见 apply_one）：判据 = E 侧已移走 + G 侧文件在 + 字节数一致
            if src.exists():
                item.update(ok=False, why="E 侧文件仍在（未移走）")
            elif not dst.is_file():
                item.update(ok=False, why="G 侧归档文件不存在")
            elif dst.stat().st_size != r.get("bytes"):
                item.update(ok=False, why=f"字节数不符 {dst.stat().st_size}/{r.get('bytes')}")
        elif not is_junction(src):
            item.update(ok=False, why="E 侧不是 junction")
        elif not dst.is_dir():
            item.update(ok=False, why="G 侧目标不存在")
        else:
            st = walk_stats(src)
            if st["files"] != r.get("files") or st["bytes"] != r.get("bytes"):
                item.update(ok=False,
                            why=f"计数不符 files={st['files']}/{r.get('files')} bytes={st['bytes']}/{r.get('bytes')}")
        if not item["ok"]:
            bad.append(item)
    return {"n": len(rows), "bad": bad, "ok": not bad}


def restore(archive_root: Path, name: str) -> dict:
    """还原：目录 = 删 junction 再搬回；文件 = 直接从归档区搬回（目标路径取自台账，不猜批次）。"""
    src = WS / name
    rows = [r for r in read_ledger(archive_root)
            if r.get("name") == name and r.get("status") == "ok"]
    if not rows:
        return {"name": name, "ok": False, "why": f"台账里没有 {name} 的成功归档记录"}
    last = rows[-1]
    kind = last.get("kind", "DIR")
    dst = Path(last["dst"])

    if kind == "FILE":
        if src.exists():
            return {"name": name, "ok": False, "why": f"E 侧文件已存在（{src}）"}
        if not dst.is_file():
            return {"name": name, "ok": False, "why": f"归档文件不存在：{dst}"}
        n = dst.stat().st_size
        shutil.move(str(dst), str(src))
        ok = src.is_file() and src.stat().st_size == n
        return {"name": name, "ok": ok, "detail": f"file {n}B" if ok else "字节数不符"}

    if not is_junction(src):
        return {"name": name, "ok": False, "why": "E 侧不是 junction（未归档或已被还原）"}
    if not dst.is_dir():
        return {"name": name, "ok": False, "why": f"归档实体不存在：{dst}"}
    r = subprocess.run(["cmd", "/c", "rmdir", str(src)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or src.exists():
        return {"name": name, "ok": False, "why": f"删 junction 失败：{(r.stderr or r.stdout).strip()}"}
    rc, msg = _robocopy_move(dst, src)
    if rc >= 8:
        # 回滚：重建 junction，保持可读
        _make_junction(src, dst)
        return {"name": name, "ok": False, "why": f"回搬失败 rc={rc} {msg}"}
    return {"name": name, "ok": True, "detail": msg}


def write_notes(archive_root: Path, batch: str, applied: list[dict]) -> Path:
    """人类可读的归档说明（映射表 + 还原方法）。"""
    path = archive_root / batch / "归档说明.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    total = sum(a["mb"] for a in applied if a["status"] == "ok")
    lines = [
        f"# 工作区归档批次 {batch}",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 条目：{len(applied)} 个（成功 {sum(1 for a in applied if a['status'] == 'ok')} 个）",
        f"- 体积：{_human(total * 1024 * 1024)}",
        "- E 盘原路径 = NTFS junction（目录联接）→ 路径逐字不变，证据仍可打开；数据实体在本目录。",
        "",
        "## 还原",
        "",
        "```",
        r"%PY% scripts\v2\工作区归档.py --restore <条目名> --yes",
        "```",
        "",
        "## 映射",
        "",
        "| 条目 | 类型 | 体积 | 文件数 | 内部最新 | 状态 |",
        "|:--|:--|--:|--:|:--|:--|",
    ]
    for a in applied:
        lines.append(f"| {a['name']} | {a.get('kind', 'DIR')} | {a['mb']:.1f}MB | {a.get('files')} | "
                     f"{a.get('newest') or '-'} | {a['status']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ─────────────────────────── 自检 ───────────────────────────

def self_test() -> int:
    """小夹具全流程回归：plan → apply → verify → restore，逐条断言（能变红）。"""
    fails: list[str] = []
    n_chk = 0

    def chk(label: str, cond: bool, extra: str = "") -> None:
        nonlocal n_chk
        n_chk += 1
        print(f"  {'[PASS]' if cond else '[FAIL]'} {label}" + (f"  {extra}" if not cond and extra else ""))
        if not cond:
            fails.append(label)

    global WS, ARCHIVE_ROOT_DEFAULT
    tmp = Path(tempfile.mkdtemp(prefix="ws_archive_selftest_"))
    old_ws, old_root = WS, ARCHIVE_ROOT_DEFAULT
    try:
        WS = tmp / "工作区"
        ARCHIVE_ROOT_DEFAULT = tmp / "archive"
        (WS / "已冷却_20260101" / "sub").mkdir(parents=True)
        (WS / "已冷却_20260101" / "a.txt").write_text("hello", encoding="utf-8")
        (WS / "已冷却_20260101" / "sub" / "b.bin").write_bytes(b"x" * 1024)
        (WS / "活的_20260101").mkdir()
        (WS / "活的_20260101" / "now.txt").write_text("now", encoding="utf-8")
        (WS / "空的_20260101").mkdir()          # 回归夹具：空目录不得进候选（2026-11-26 事故）
        (WS / "缺陷单").mkdir()
        os.utime(WS / "已冷却_20260101" / "a.txt", (1_700_000_000, 1_700_000_000))
        os.utime(WS / "已冷却_20260101" / "sub" / "b.bin", (1_700_000_000, 1_700_000_000))

        cands = plan(datetime.now() - timedelta(days=DEFAULT_COOL_DAYS))
        names = [c["name"] for c in cands]
        chk("① 冷却目录进候选", "已冷却_20260101" in names, str(names))
        chk("② 活目录不进候选（冷却判据真在工作）", "活的_20260101" not in names, str(names))
        chk("③ 缺陷单永不归档", "缺陷单" not in names, str(names))
        chk("③b 空目录不进候选（2026-11-26 把活目录搬走的事故）",
            "空的_20260101" not in names, str(names))
        chk("④ 候选计数正确（2 文件 / 1KB+5B）",
            next(c for c in cands if c["name"] == "已冷却_20260101")["files"] == 2,
            str(cands))

        rec = next(c for c in cands if c["name"] == "已冷却_20260101")
        res = apply_one(rec, ARCHIVE_ROOT_DEFAULT, "批次T")
        chk("⑤ apply 成功", res["status"] == "ok", str(res))
        src = WS / "已冷却_20260101"
        chk("⑥ E 侧变成 junction", is_junction(src))
        chk("⑦ G 侧实体存在", (ARCHIVE_ROOT_DEFAULT / "批次T" / "已冷却_20260101" / "a.txt").exists())
        chk("⑧ 经 junction 读得到内容（路径透明）",
            (src / "sub" / "b.bin").read_bytes() == b"x" * 1024)
        v = verify(ARCHIVE_ROOT_DEFAULT)
        chk("⑨ verify 通过", v["ok"], str(v["bad"]))

        # 负例：把 G 侧挪走 ⇒ verify 必须变红（证明判据不是恒绿）
        moved = ARCHIVE_ROOT_DEFAULT / "批次T" / "已冷却_20260101"
        hidden = ARCHIVE_ROOT_DEFAULT / "批次T" / "_hidden"
        moved.rename(hidden)
        v2 = verify(ARCHIVE_ROOT_DEFAULT)
        chk("⑩ 负例：目标缺失时 verify 判红", not v2["ok"], str(v2))
        hidden.rename(moved)

        r = restore(ARCHIVE_ROOT_DEFAULT, "已冷却_20260101")
        chk("⑪ restore 成功", r["ok"], str(r))
        chk("⑫ 还原后 E 侧不是 junction", not is_junction(src))
        chk("⑬ 还原后内容逐字节一致", (src / "sub" / "b.bin").read_bytes() == b"x" * 1024)
        chk("⑭ 还原后 G 侧已清空", not (ARCHIVE_ROOT_DEFAULT / "批次T" / "已冷却_20260101").exists())

        # ⑮~⑱ 顶层散落**文件**（2026-10-24 首版真实事故：robocopy 拿文件当目录源 ⇒ rc=16）
        stray = WS / "_散落_20260101.txt"
        stray.write_text("stray", encoding="utf-8")
        os.utime(stray, (1_700_000_000, 1_700_000_000))
        cands = plan(datetime.now() - timedelta(days=DEFAULT_COOL_DAYS))
        frec = next((c for c in cands if c["name"] == "_散落_20260101.txt"), None)
        chk("⑮ 散落文件进候选且 kind=FILE", frec is not None and frec["kind"] == "FILE", str(frec))
        if frec is not None:
            fr = apply_one(frec, ARCHIVE_ROOT_DEFAULT, "批次T")
            chk("⑯ 文件归档 ok 且 E 侧已移走", fr["status"] == "ok" and not stray.exists(), str(fr))
            chk("⑰ G 侧文件在", (ARCHIVE_ROOT_DEFAULT / "批次T" / "_散落_20260101.txt").is_file())
            # ⑱ verify 必须认文件归档（首版只认 junction ⇒ 真实批次 127 条文件被误判红）
            _vf = verify(ARCHIVE_ROOT_DEFAULT)
            _filebad = [b for b in _vf["bad"] if b["name"] == "_散落_20260101.txt"]
            chk("⑱ verify 认文件归档（不因无 junction 判红）", not _filebad, str(_filebad))
            rr = restore(ARCHIVE_ROOT_DEFAULT, "_散落_20260101.txt")
            chk("⑲ 文件 restore ok 且内容一致",
                rr["ok"] and stray.read_text(encoding="utf-8") == "stray", str(rr))
    finally:
        WS, ARCHIVE_ROOT_DEFAULT = old_ws, old_root
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n== 工作区归档自检：{len(fails)} 失败 / {n_chk} 例 ==")
    return 0 if not fails else 1


# ─────────────────────────── CLI ───────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="工作区归档：冷却目录搬到 G 盘 + 原路径留 junction（不删、可读、可还原）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true", help="列出候选（不动盘）")
    g.add_argument("--apply", action="store_true", help="执行归档（需 --yes）")
    g.add_argument("--verify", action="store_true", help="校验所有 junction 与台账一致")
    g.add_argument("--restore", metavar="NAME", help="还原某个已归档条目")
    g.add_argument("--self-test", action="store_true", help="小夹具全流程回归")
    ap.add_argument("--archive-root", default=str(ARCHIVE_ROOT_DEFAULT))
    ap.add_argument("--batch", default=None, help="批次目录名（缺省 工作区归档_YYYYMMDD）")
    ap.add_argument("--cooled-before", default=None, help="冷却截止日 YYYY-MM-DD（缺省 今天-4天）")
    ap.add_argument("--cool-days", type=int, default=DEFAULT_COOL_DAYS)
    ap.add_argument("--min-mb", type=float, default=0.0)
    ap.add_argument("--max-mb", type=float, default=1e18)
    ap.add_argument("--keep", default="", help="额外永不归档的条目（逗号分隔）")
    ap.add_argument("--yes", action="store_true", help="真执行（否则只 dry-run）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    archive_root = Path(a.archive_root)
    batch = a.batch or f"工作区归档_{datetime.now().strftime('%Y%m%d')}"
    cooled_before = (_parse_day(a.cooled_before) if a.cooled_before
                     else datetime.now() - timedelta(days=a.cool_days))
    keep = tuple(x.strip() for x in a.keep.split(",") if x.strip())

    if a.plan:
        cands = plan(cooled_before, keep, a.min_mb, a.max_mb)
        tot = sum(c["mb"] for c in cands) / 1024
        payload = {"schema": 1, "ok": True, "cooled_before": cooled_before.strftime("%Y-%m-%d"),
                   "n": len(cands), "gb": round(tot, 2), "candidates": cands}
        if a.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"== 工作区归档候选（冷却截止 {cooled_before:%Y-%m-%d}，"
                  f"共 {len(cands)} 条 / {tot:.2f} GB）==")
            print(f"{_wljust('条目', 34)}{_wrjust('体积', 10)}{_wrjust('文件', 7)}  {_wljust('内部最新', 17)}")
            for c in cands:
                print(f"{_wljust(c['name'][:32], 34)}{_wrjust(_human(c['mb'] * 1024 * 1024), 10)}"
                      f"{_wrjust(str(c['files']), 7)}  {_wljust(str(c['newest']), 17)}")
        return 0

    if a.verify:
        v = verify(archive_root)
        if a.json:
            print(json.dumps({"schema": 1, "ok": v["ok"], **v}, ensure_ascii=False))
        else:
            print(f"== 归档校验：台账 {v['n']} 条，坏 {len(v['bad'])} 条 ==")
            for b in v["bad"]:
                print(f"  ✗ {b['name']}：{b['why']}")
        return 0 if v["ok"] else 1

    if a.restore:
        r = restore(archive_root, a.restore)
        if a.json:
            print(json.dumps({"schema": 1, **r}, ensure_ascii=False))
        else:
            print(("✓ 已还原 " if r["ok"] else "✗ 还原失败 ") + a.restore + ("" if r["ok"] else f"：{r.get('why')}"))
        return 0 if r["ok"] else 1

    # ---- apply ----
    if not a.yes:
        print("拒绝执行：--apply 需要 --yes（先跑 --plan 看候选）", file=sys.stderr)
        return 2
    if not archive_root.parent.exists() and not Path(archive_root.anchor).exists():
        print(f"bad_args: 归档盘不可用 {archive_root}", file=sys.stderr)
        return 2
    free = shutil.disk_usage(str(archive_root.anchor)).free
    cands = plan(cooled_before, keep, a.min_mb, a.max_mb)
    need = sum(c["mb"] for c in cands) * 1024 * 1024
    if need > free * 0.9:
        print(f"拒绝执行：需 {_human(need)}，归档盘仅剩 {_human(free)}", file=sys.stderr)
        return 1
    applied = []
    t0 = time.time()
    for i, c in enumerate(cands, 1):
        print(f"[{i}/{len(cands)}] {c['name']}  {_human(c['mb']*1024*1024)} ...", flush=True)
        r = apply_one(c, archive_root, batch)
        r["newest"] = c.get("newest")
        applied.append(r)
        print(f"      → {r['status']}" + (f"  {r['detail'][:160]}" if r["detail"] else ""), flush=True)
    notes = write_notes(archive_root, batch, applied)
    ok_n = sum(1 for x in applied if x["status"] == "ok")
    bad = [x for x in applied if x["status"] != "ok"]
    out = {"schema": 1, "ok": not bad, "batch": batch, "n": len(applied), "ok_n": ok_n,
           "gb": round(sum(x["mb"] for x in applied if x["status"] == "ok") / 1024, 2),
           "notes": str(notes), "failed": bad, "elapsed_s": round(time.time() - t0, 1)}
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(f"\n== 归档完成：{ok_n}/{len(applied)} 成功，"
              f"{out['gb']} GB，{out['elapsed_s']}s ==")
        print(f"说明 → {notes}")
        for x in bad:
            print(f"  ✗ {x['name']}：{x['status']} {x['detail'][:200]}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
