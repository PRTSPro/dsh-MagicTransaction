#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""内存守卫 —— 全系统顶层约束：**任何操作不得让系统内存占用超过 85%**（老板 2026-10-14 定）。

为什么有这条（事故背景）：
  2026-10-14 深度审查期间，一个审查代理起了**无界的递归全树扫描**（`Get-ChildItem -Recurse` +
  逐文件 `Get-Content -Raw` + 正则），作为后台作业跑了 40 分钟才被它自己 kill；
  同时段还有 2~3 个同类后台作业在跑 ⇒ 系统内存被撑爆。
  ⚠️ 关键教训：**PowerShell 的 `Get-ChildItem | Where-Object { Get-Content -Raw ... }` 是"把每个文件
  读成字符串再逐个正则"的写法，内存与文件总量成正比**；而它**看起来只是"查一下"**，不像重活。

用法（三处入口，都用同一个判据）：
  %PY% scripts\v2\内存守卫.py --check            # 人读；超限 rc=1
  %PY% scripts\v2\内存守卫.py --check --json     # envelope schema=1（给编排器/门禁调用）
  %PY% scripts\v2\内存守卫.py --require 10       # 额外要求"至少还能腾出 10 GB"，不够即 rc=1
  %PY% scripts\v2\内存守卫.py --wait 300         # 最多等 300 秒，等内存降回阈值内（给长任务用）
退出码：0 在阈值内 / 1 超限或余量不足 / 2 bad_args。

⚠️ 边界：这是**事前守门**，不是内核级限制 —— 它拦不住"已经开跑的进程突然暴涨"。
   真正的兜底是"事前用守卫 + 不写无界扫描 + 长任务盯内存"三条一起（见 AGENTS.md 硬约束 9）。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from pathlib import Path

ROOT = Path(r"E:\A-data")
LIMIT_PCT = 85.0          # 老板 2026-10-14 定的红线

# stdout/stderr 强制 UTF-8（全仓质检脚本同款；Windows 管道下默认 cp936 会崩在 ✓/✗）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def mem() -> dict:
    """物理内存快照。用 Win32 GlobalMemoryStatusEx（不用 wmic/PS，避免再起进程吃内存）。"""
    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        raise OSError("GlobalMemoryStatusEx 调用失败")
    total = st.ullTotalPhys
    avail = st.ullAvailPhys
    used = total - avail
    return {"total_gb": total / 2**30, "avail_gb": avail / 2**30, "used_gb": used / 2**30,
            "used_pct": 100.0 * used / total, "load_pct": float(st.dwMemoryLoad)}


def judge(m: dict, limit: float, require_gb: float) -> tuple[bool, list[str]]:
    why = []
    if m["used_pct"] > limit:
        why.append(f"内存占用 {m['used_pct']:.1f}% > 红线 {limit:.0f}%（可用仅 {m['avail_gb']:.1f} GB）")
    if require_gb and m["avail_gb"] < require_gb:
        why.append(f"可用 {m['avail_gb']:.1f} GB < 本次要求 {require_gb:.1f} GB")
    return (not why), why


def check_or_die(limit: float = LIMIT_PCT, require_gb: float = 0.0, quiet: bool = False) -> tuple[bool, str]:
    """给**编排器/长任务**用的一行式前置自检（单一正本：红线只在本文件定义一次）。

    返回 `(ok, 一行摘要)`。调用方决定"超限了要不要中止"（编排器中止并 rc=1；只读动作可只告警）。
    2026-10-14：`日更机械.py` 与 `门禁.py` 第 37 域都走这里，避免 85% 这个数在多处各写一份。
    """
    m = mem()
    ok, why = judge(m, limit, require_gb)
    msg = (f"内存自检：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
           f"（可用 {m['avail_gb']:.1f} GB）{' ✓' if ok else ' ✗'}")
    if not quiet:
        print(msg)
        for w in why:
            print("     -", w)
    return ok, msg


def report(m: dict, ok: bool, why: list[str], as_json: bool, limit: float) -> int:
    if as_json:
        print(json.dumps({"schema": 1, "ok": ok, "limit_pct": limit, "used_pct": round(m["used_pct"], 2),
                          "avail_gb": round(m["avail_gb"], 2), "total_gb": round(m["total_gb"], 2),
                          "why": why}, ensure_ascii=False))
    else:
        mark = "✓" if ok else "✗"
        print(f"{mark} 内存守卫：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
              f"（用 {m['used_gb']:.1f} GB / 共 {m['total_gb']:.1f} GB，可用 {m['avail_gb']:.1f} GB）")
        for w in why:
            print("   -", w)
        if not ok:
            print("   处置：① 等占用降下来（`--wait N`）② 减少并发（别同时开多个重任务/子代理）"
                  "③ 把无界扫描改成有界（分页/`Select-Object -First N`/先按目录缩范围）")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="内存守卫（顶层约束：任何操作不得让内存超过 85%）")
    ap.add_argument("--check", action="store_true", help="检查当前占用（超限 rc=1）")
    ap.add_argument("--limit", type=float, default=LIMIT_PCT, help=f"占用红线百分比（缺省 {LIMIT_PCT:.0f}）")
    ap.add_argument("--require", type=float, default=0.0, metavar="GB", help="额外要求的最小可用内存")
    ap.add_argument("--wait", type=int, default=0, metavar="SEC", help="最多等 N 秒，等降到阈值内")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.check and not a.wait:
        ap.error("至少给一个动作：--check / --wait")

    deadline = time.time() + max(0, a.wait)
    while True:
        m = mem()
        ok, why = judge(m, a.limit, a.require)
        if ok or time.time() >= deadline:
            return report(m, ok, why, a.json, a.limit)
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
