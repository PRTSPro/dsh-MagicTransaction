#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""孤儿进程 —— 抓「**跑了很多小时却什么都没在干**」的 python/md_tools 进程（门禁域，2026-10-28 新增）。

## 为什么要有这条（起因是真实事故，不是理论）

2026-10-25 12:28 一个工作区驱动脚本 `_run1m.py` 起了 `strategy backtest`，
回测本身 **2 秒就跑完并落盘**了（`报告\回测\crypto_1m_probe\...\metrics.json` 时间戳可证），
但它的子进程随后被挂起 ⇒ 驱动脚本的 `while p.poll() is None:` + `time.sleep(0.3)` **永远转下去**：

* 整条 4 进程的链**活了 74.8 小时**（到 2026-10-28 才被人工发现并清理）；
* 驱动进程稳定吃 **3% CPU**（累计 8587 秒 ≈ 2.4 CPU·小时），**工作区最后写入停在 12:46**；
* 起它的父进程早就没了（孤儿），谁也不知道它还在不在跑 —— 这正是"人判断一次"的活。

⇒ 判据：**进程年龄够大 + 它的工作区已经很久没写** ⇒ 报 `卡死嫌疑`；
**父进程已死 + 年龄够大** ⇒ 报 `孤儿`。默认只 WARN（可能有正当的长任务），`--strict` 才 FAIL。

## 判据（都能变红，见 `--self-test` 的 8 例）

| 判定 | 条件 |
|:--|:--|
| `孤儿` | 父进程不存在 **且** 年龄 ≥ `--min-age-h`（缺省 6h） |
| `卡死嫌疑` | 年龄 ≥ `--min-age-h` **且**（工作区最后一次写入距今 ≥ `--idle-h`（缺省 2h）**或** 命令行里看不出工作区） |
| `正常` | 其余（含"老但工作区还在写"的长回测） |

⚠️ 本脚本**只报不杀**：杀进程要人看一眼（可能正卡在某个 IO 上，杀了丢结果）。
清理命令会原样打印出来，供人工确认后执行。

## 用法

```bash
%PY% scripts\v2\质检\孤儿进程.py            # 人读
%PY% scripts\v2\质检\孤儿进程.py --json     # 机器读
%PY% scripts\v2\质检\孤儿进程.py --strict   # 有命中即 rc=1（门禁里缺省不 --strict）
%PY% scripts\v2\质检\孤儿进程.py --self-test  # 8 例判定自检（毫秒级）
```

退出码：0 无命中/仅 WARN ｜ 1 `--strict` 且有命中 ｜ 2 bad_args ｜ 3 采集不可用（SKIP）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

try:                                     # GBK 控制台不炸（项目铁律 14）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                        # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parents[3]
WORKSPACE = ROOT / "工作区"
#: 只看这几类解释器/二进制（node/docker 等由系统自理，别越界）
PROC_NAMES = {"python.exe", "pythonw.exe", "md_tools.exe", "strategy.exe"}
#: 命令行里出现它 ⇒ 视为"系统自己/本判据的进程"，跳过
SKIP_TOKENS = ("孤儿进程.py", "门禁.py")
WS_RE = re.compile(r"工作区[\\/]([^\\/\s:]+_\d{8})")


# ────────────────────────────── 判定（纯函数，便于自检） ──────────────────────────────

def classify(records: list[dict], *, min_age_h: float = 6.0,
             idle_h: float = 2.0) -> dict:
    """`records` → `{"stuck": [...], "orphan": [...], "ok": [...]}`（**纯函数**，不碰系统）。"""
    stuck: list[dict] = []
    orphan: list[dict] = []
    unknown: list[dict] = []
    ok: list[dict] = []
    for r in records:
        age = float(r.get("age_h") or 0.0)
        ws_idle = r.get("ws_idle_h")
        if age < float(min_age_h):
            ok.append(r)
            continue
        if not r.get("parent_alive", True):
            orphan.append(r)
        elif ws_idle is None:
            # 命令行里看不出工作区 ⇒ **判不了它是不是在干活**（可能是个正当的长回测）
            # ⇒ 只记录、不判红（2026-10-28：hermes gateway 那类服务就这么被误报过）
            unknown.append(r)
        elif float(ws_idle) >= float(idle_h):
            stuck.append(r)
        else:
            ok.append(r)
    return {"stuck": stuck, "orphan": orphan, "unknown": unknown, "ok": ok}


def _in_scope(cmdline: str) -> bool:
    """只判**本仓**的进程（命令行里得有仓库根或本仓 venv）。

    为什么必须收范围：`hermes_cli gateway`、uv 自带的 pythonw 等**服务进程**也满足
    "老 + 父进程不见了"，但它们不该按"卡死"处理（2026-10-28 实测被误报一次）。
    """
    c = cmdline or ""
    return (str(ROOT) in c) or ("A-data" in c) or (str(ROOT / ".venv") in c)


def _ws_dir_of(cmdline: str) -> Path | None:
    m = WS_RE.search(cmdline or "")
    return (WORKSPACE / m.group(1)) if m else None


def _ws_idle_h(d: Path | None, now: float) -> float | None:
    """工作区"最后一次写入距今几小时"：取目录本身与其**直接子文件**里最新的 mtime（只扫一层，毫秒级）。"""
    if d is None or not d.is_dir():
        return None
    newest = d.stat().st_mtime
    try:
        for f in d.iterdir():
            if f.is_file():
                newest = max(newest, f.stat().st_mtime)
    except OSError:
        pass
    return round(max(0.0, (now - newest) / 3600.0), 2)


def scan(*, exclude_pids: set[int] | None = None) -> list[dict]:
    """采集进程记录；`psutil` 不可用 ⇒ 抛 `RuntimeError`（调用方按 SKIP 处置）。"""
    try:
        import psutil                                          # noqa: PLC0415
    except Exception as e:                                     # noqa: BLE001
        raise RuntimeError(f"psutil 不可用：{type(e).__name__}: {e}") from None
    me = psutil.Process()
    guard = {me.pid} | {p.pid for p in me.parents()} | set(exclude_pids or ())
    now = time.time()
    out: list[dict] = []
    for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "create_time"]):
        try:
            info = p.info
            if (info.get("name") or "").lower() not in PROC_NAMES:
                continue
            pid = int(info["pid"])
            if pid in guard:
                continue
            cmd = " ".join(info.get("cmdline") or [])
            if any(t in cmd for t in SKIP_TOKENS) or not _in_scope(cmd):
                continue
            ws = _ws_dir_of(cmd)
            out.append({
                "pid": pid, "ppid": int(info.get("ppid") or 0),
                "name": info.get("name"), "age_h": round((now - float(info["create_time"])) / 3600.0, 2),
                "cmd": cmd[:160], "ws": (str(ws) if ws else None),
                "ws_idle_h": _ws_idle_h(ws, now),
                "parent_alive": psutil.pid_exists(int(info.get("ppid") or 0)),
                "rss_mb": round(getattr(p, "memory_info", lambda: None)() .rss / 1048576, 1)
                if hasattr(p, "memory_info") else None,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError, ValueError):
            continue
    return out


# ────────────────────────────── 自检（8 例，两侧各一） ──────────────────────────────

def _rec(**kw: Any) -> dict:
    base = {"pid": 1, "ppid": 0, "name": "python.exe", "age_h": 1.0, "cmd": "x",
            "ws": None, "ws_idle_h": None, "parent_alive": True}
    base.update(kw)
    return base


def self_test() -> int:
    print("=== 孤儿进程 · 自检（判定纯函数，8 例）===")
    n = fail = 0

    def chk(name: str, got: bool, want: bool = True) -> None:
        nonlocal n, fail
        n += 1
        good = got is want
        fail += 0 if good else 1
        print(f"  {'PASS' if good else 'FAIL'} {name}")

    r = classify([_rec(age_h=0.1)], min_age_h=6, idle_h=2)
    chk("① 年轻进程 ⇒ 正常", len(r["ok"]) == 1 and not r["stuck"] and not r["orphan"])
    r = classify([_rec(age_h=10, ws_idle_h=0.1)], min_age_h=6, idle_h=2)
    chk("② 老但工作区还在写 ⇒ 正常（长回测不误报）", len(r["ok"]) == 1)
    r = classify([_rec(age_h=10, ws_idle_h=3.0)], min_age_h=6, idle_h=2)
    chk("③ 老 + 工作区空闲 3h ⇒ 卡死嫌疑", len(r["stuck"]) == 1)
    r = classify([_rec(age_h=10, ws_idle_h=0.1, parent_alive=False)], min_age_h=6, idle_h=2)
    chk("④ 老 + 父进程死 ⇒ 孤儿（优先于②）", len(r["orphan"]) == 1 and not r["stuck"])
    r = classify([_rec(age_h=10, ws_idle_h=None)], min_age_h=6, idle_h=2)
    chk("⑤ 老 + 看不出工作区 ⇒ 只记 unknown（不判红，防误报服务进程）",
        len(r.get("unknown") or []) == 1 and not r["stuck"])
    r = classify([_rec(age_h=0.5, parent_alive=False)], min_age_h=6, idle_h=2)
    chk("⑥ 年轻 + 父死 ⇒ 不算孤儿（刚起的双 fork）", len(r["ok"]) == 1)
    r = classify([_rec(age_h=6.0, ws_idle_h=2.0)], min_age_h=6, idle_h=2)
    chk("⑦ 边界：年龄=阈值、空闲=阈值 ⇒ 都算命中（>=）", len(r["stuck"]) == 1)
    r = classify([_rec(age_h=5.99, ws_idle_h=99)], min_age_h=6, idle_h=2)
    chk("⑧ 边界：年龄差 0.01h ⇒ 不命中", len(r["ok"]) == 1)
    chk("⑨ 范围过滤：非本仓的服务进程不算（hermes/uv pythonw）",
        _in_scope(r'"C:\Users\x\uv\python\pythonw.exe" -m hermes_cli.main gateway run') is False
        and _in_scope(str(ROOT / ".venv" / "Scripts" / "python.exe") + " x.py") is True)
    print(f"=== {n - fail} PASS / {fail} FAIL ===")
    return 0 if fail == 0 else 1


# ────────────────────────────── CLI ──────────────────────────────

def _human(records: list[dict], r: dict, *, min_age_h: float, idle_h: float) -> str:
    lines = [f"孤儿进程体检：扫描 {len(records)} 个 python/md_tools 进程"
             f"（判据：年龄 ≥ {min_age_h:g}h 且 工作区空闲 ≥ {idle_h:g}h）"]
    for tag, rows in (("孤儿（父进程已死）", r["orphan"]), ("卡死嫌疑", r["stuck"])):
        if not rows:
            continue
        lines.append(f"  ✗ {tag}：{len(rows)} 个")
        for x in rows:
            lines.append(f"    PID {x['pid']}（{x['age_h']}h｜RSS {x.get('rss_mb')}MB｜"
                         f"工作区空闲 {x['ws_idle_h']}h）{x['cmd'][:110]}")
    if r.get("unknown"):
        lines.append(f"  · 判不了（命令行里没有工作区路径）：{len(r['unknown'])} 个 —— "
                     f"{', '.join(str(x['pid']) for x in r['unknown'][:5])}（只记录，不判）")
    if r["stuck"] or r["orphan"]:
        pids = ",".join(str(x["pid"]) for x in (r["orphan"] + r["stuck"]))
        lines.append(f"  处置（**人工确认后**再执行）：Stop-Process -Id {pids} -Force")
    else:
        lines.append(f"  ✓ 无命中（{len(r['ok'])} 个进程都在合理范围内或有近期写入）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="孤儿进程", description="抓跑了几小时却什么都没在干的进程")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="有命中即 rc=1（缺省只 WARN）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--min-age-h", type=float, default=6.0)
    ap.add_argument("--idle-h", type=float, default=2.0)
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    try:
        records = scan()
    except RuntimeError as e:
        print(f"SKIP：{e}", file=sys.stderr)
        return 0                                   # 采集不可用 = 判不了，不当红
    r = classify(records, min_age_h=a.min_age_h, idle_h=a.idle_h)
    hit = len(r["stuck"]) + len(r["orphan"])
    if a.json:
        print(json.dumps({"schema": 1, "ok": hit == 0, "n_scanned": len(records),
                          "hit": hit, "stuck": r["stuck"], "orphan": r["orphan"],
                          "min_age_h": a.min_age_h, "idle_h": a.idle_h,
                          "pids": [x["pid"] for x in r["orphan"] + r["stuck"]]},
                         ensure_ascii=False))
    else:
        print(_human(records, r, min_age_h=a.min_age_h, idle_h=a.idle_h))
    if hit and a.strict:
        return 1
    if hit:
        print(f"  ⚠ WARN：{hit} 个进程疑似卡死/孤儿（未判红；加 --strict 才 FAIL）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
