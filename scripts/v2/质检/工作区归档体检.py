# -*- coding: utf-8 -*-
r"""工作区归档体检 —— `G:\A-data_archive\归档台账.jsonl` 与 E 盘 junction 的一致性判据。

为什么要有它（2026-10-24）
==========================
`scripts\v2\工作区归档.py` 把**冷却**的工作区任务目录搬到 G 盘，E 盘原路径留 NTFS junction。
这套机制有一个**完全静默**的失效模式：
  · G 盘掉盘 / 目录被手工挪走 ⇒ E 盘 junction 变成**空壳**，`.agents/docs` 里"证据在 `工作区\xxx\`"
    的指针打不开，而**没有任何域会红**（工作区本来就不在任何判据的读数范围内）；
  · 有人手工 `mklink /J` 造 junction 但没进台账 ⇒ 归档**无账可查**，`--restore` 找不到目标；
  · 台账被手改 / 写坏一行 ⇒ 后续 `--verify` 静默少校一条。

判据（W1~W5）
=============
  W1 台账可解析：`归档台账.jsonl` 每行都是合法 JSON 且含必需字段（坏行 ⇒ 红，不静默跳过）。
  W2 双向在位：每条记录 E 侧是 junction、G 侧目标是目录。
  W3 计数非负：`files >= 0` / `bytes >= 0`（防手改成负值绕过比对）。
  W4 无未登记 junction：`工作区\*` 里凡是 junction，必须在台账里出现过（`src` 逐字一致）。
  W5 归档区不落空：台账里的 `dst` 必须都在 `archive_root` 之下（防指向别处）。

⚠️ **本域只做 lstat 级**（秒级）：**不做**逐文件 walk —— 全量比对走
`%PY% scripts\v2\工作区归档.py --verify`（跨盘走 231 GB 元数据，分钟级，不进门禁）。

用法
====
    %PY% scripts\v2\质检\工作区归档体检.py [--json]
    %PY% scripts\v2\质检\工作区归档体检.py --self-test      # 8 例夹具（含负例，能变红）

退出码：0 = PASS/WARN / 1 = 有判红 / 2 = bad_args。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))
from 路径 import ROOT, is_junction  # noqa: E402  —— 仓根 / junction 判定单一来源

WS = ROOT / "工作区"
LEDGER_DEFAULT = Path(r"G:\A-data_archive\归档台账.jsonl")
REQUIRED = ("ts", "batch", "name", "src", "dst", "files", "bytes", "status")


def load_ledger(path: Path) -> tuple[list[dict], list[str]]:
    """返回 (记录, 坏行说明)。坏行**不静默跳过** —— 由 W1 判红。"""
    bad: list[str] = []
    rows: list[dict] = []
    if not path.exists():
        return rows, bad
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except json.JSONDecodeError as e:
                bad.append(f"第 {i} 行不是合法 JSON：{e}")
                continue
            miss = [k for k in REQUIRED if k not in rec]
            if miss:
                bad.append(f"第 {i} 行缺字段 {miss}")
                continue
            rows.append(rec)
    return rows, bad


def check(ws: Path, ledger: Path, archive_root: Path) -> dict:
    rows, bad = load_ledger(ledger)
    warns: list[str] = []
    fails: list[str] = list(bad)          # W1：坏行直接算失败

    if not ledger.exists():
        # 还没归档过：不算红，但要明示"本域当前无观测对象"（不假绿）
        return {"ok": True, "n": 0, "fails": [], "warns": ["台账不存在（尚未归档）"],
                "judgement": "SKIP"}

    seen_src: set[str] = set()
    for r in rows:
        src = Path(str(r["src"]))
        dst = Path(str(r["dst"]))
        kind = str(r.get("kind", "DIR"))
        seen_src.add(str(src))
        # W2 双向在位（目录 = E 侧 junction；文件 = E 侧已移走，无链接可建）
        if kind == "FILE":
            if src.exists():
                fails.append(f"W2 {r['name']}：CONFIG 记为文件归档但 E 侧文件仍在（{src}）")
            if not dst.is_file():
                fails.append(f"W2 {r['name']}：G 侧归档文件不存在（{dst}）")
        else:
            if not is_junction(src):
                fails.append(f"W2 {r['name']}：E 侧不是 junction（{src}）")
            if not dst.is_dir():
                fails.append(f"W2 {r['name']}：G 侧目标不存在（{dst}）")
        # W3 计数字段
        try:
            if int(r["files"]) < 0 or int(r["bytes"]) < 0:
                fails.append(f"W3 {r['name']}：files/bytes 为负")
        except (TypeError, ValueError):
            fails.append(f"W3 {r['name']}：files/bytes 非整数")
        # W5 dst 必须在归档根下
        try:
            dst.resolve().relative_to(archive_root.resolve())
        except (ValueError, OSError):
            fails.append(f"W5 {r['name']}：dst 不在归档根下（{dst}）")

    # W4 未登记的 junction
    if ws.is_dir():
        for sub in ws.iterdir():
            try:
                if sub.is_dir() and is_junction(sub) and str(sub) not in seen_src:
                    fails.append(f"W4 {sub.name}：E 侧是 junction 但台账里没有（手工 mklink 或台账丢失）")
            except OSError:
                continue

    if not archive_root.parent.exists():
        warns.append(f"归档根父目录不存在（{archive_root.parent}）—— G 盘离线？")

    return {
        "ok": not fails, "n": len(rows), "fails": fails, "warns": warns,
        "judgement": "PASS" if not fails else "FAIL",
        "ledger": str(ledger), "archive_root": str(archive_root),
    }


# ─────────────────────────── 自检（8 例，能变红） ───────────────────────────

def self_test() -> int:
    fails: list[str] = []

    def chk(label: str, cond: bool, extra: str = "") -> None:
        print(f"  {'[PASS]' if cond else '[FAIL]'} {label}" + (f"  {extra}" if not cond and extra else ""))
        if not cond:
            fails.append(label)

    tmp = Path(tempfile.mkdtemp(prefix="ws_archive_qc_"))
    try:
        ws = tmp / "工作区"
        arc = tmp / "archive"
        ws.mkdir(parents=True)
        # ⚠️ E 侧**不能先建目录**：mklink /J 要求 link 路径不存在（2026-10-24 首版就踩了这个，
        #    表现为"mklink 不可用"的假 SKIP）。实体只建在归档侧，E 侧由 mklink 创建。
        (arc / "批次T" / "已归档_甲").mkdir(parents=True)
        (arc / "批次T" / "已归档_甲" / "x.txt").write_text("x", encoding="utf-8")
        ledger = arc / "归档台账.jsonl"
        rec = {"ts": "2026-10-24 12:00:00", "batch": "批次T", "name": "已归档_甲",
               "src": str(ws / "已归档_甲"), "dst": str(arc / "批次T" / "已归档_甲"),
               "files": 1, "bytes": 1, "status": "ok"}
        ledger.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        _mk = subprocess.run(["cmd", "/c", "mklink", "/J",
                              str(ws / "已归档_甲"), str(arc / "批次T" / "已归档_甲")],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")

        if not is_junction(ws / "已归档_甲"):
            # fail-closed：夹具都建不起来 ⇒ 本自检**没验到东西**，不许报 SKIP 糊过去
            chk("⓪ 对手件 mklink 建立失败（自检无法进行）", False,
                f"rc={_mk.returncode} {(_mk.stdout or '') + (_mk.stderr or '')}")
            return 1

        r = check(ws, ledger, arc)
        chk("① 正常归档 ⇒ PASS", r["ok"], str(r["fails"]))
        chk("② 记录条数被读到", r["n"] == 1, str(r["n"]))

        # 负例 A：G 侧目标被挪走 ⇒ W2 红
        (arc / "批次T" / "已归档_甲").rename(arc / "批次T" / "_hidden")
        r = check(ws, ledger, arc)
        chk("③ 负例：G 侧目标缺失 ⇒ 判红", not r["ok"] and any("W2" in f for f in r["fails"]), str(r["fails"]))
        (arc / "批次T" / "_hidden").rename(arc / "批次T" / "已归档_甲")

        # 负例 B：台账坏行 ⇒ W1 红
        ledger.write_text(json.dumps(rec, ensure_ascii=False) + "\n{坏行\n", encoding="utf-8")
        r = check(ws, ledger, arc)
        chk("④ 负例：台账坏行 ⇒ 判红", not r["ok"] and any("不是合法 JSON" in f for f in r["fails"]), str(r["fails"]))
        ledger.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")

        # 负例 C：未登记 junction ⇒ W4 红（同样不预建 E 侧目录）
        subprocess.run(["cmd", "/c", "mklink", "/J", str(ws / "手工_乙"), str(arc / "批次T")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
        r = check(ws, ledger, arc)
        chk("⑤ 负例：未登记 junction ⇒ 判红", not r["ok"] and any("W4" in f for f in r["fails"]), str(r["fails"]))
        subprocess.run(["cmd", "/c", "rmdir", str(ws / "手工_乙")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")

        # 负例 D：dst 指向归档根之外 ⇒ W5 红
        outside = tmp / "别处"
        outside.mkdir()
        rec2 = dict(rec, dst=str(outside))
        ledger.write_text(json.dumps(rec2, ensure_ascii=False) + "\n", encoding="utf-8")
        r = check(ws, ledger, arc)
        chk("⑥ 负例：dst 越界 ⇒ 判红", not r["ok"] and any("W5" in f for f in r["fails"]), str(r["fails"]))

        # 负例 E：files 为负 ⇒ W3 红
        rec3 = dict(rec, files=-1)
        ledger.write_text(json.dumps(rec3, ensure_ascii=False) + "\n", encoding="utf-8")
        r = check(ws, ledger, arc)
        chk("⑦ 负例：files 为负 ⇒ 判红", not r["ok"] and any("W3" in f for f in r["fails"]), str(r["fails"]))

        # 无台账 ⇒ SKIP（不假绿也不假红）
        ledger.unlink()
        r = check(ws, ledger, arc)
        chk("⑧ 无台账 ⇒ SKIP（judgement=SKIP）", r["ok"] and r["judgement"] == "SKIP", str(r))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n== 工作区归档体检自检：{len(fails)} 失败 / 8 例 ==")
    return 0 if not fails else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="工作区归档台账 ↔ E 盘 junction 一致性判据（W1~W5）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--ledger", default=str(LEDGER_DEFAULT))
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    ledger = Path(a.ledger)
    archive_root = ledger.parent
    r = check(WS, ledger, archive_root)
    if a.json:
        print(json.dumps({"schema": 1, "command": "工作区归档体检", **r}, ensure_ascii=False))
    else:
        print(f"== 工作区归档体检（台账 {r.get('ledger')}）==")
        print(f"  判读：{r['judgement']}  ｜ 归档记录 {r['n']} 条")
        for w in r["warns"]:
            print(f"  ⚠ {w}")
        for f in r["fails"][:20]:
            print(f"  ✗ {f}")
        if len(r["fails"]) > 20:
            print(f"  … 另有 {len(r['fails']) - 20} 条")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
