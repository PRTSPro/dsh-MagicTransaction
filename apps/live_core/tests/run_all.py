# -*- coding: utf-8 -*-
r"""run_all.py —— `apps\live_core\tests\` 的统一入口（门禁「加密容器健康」域跑这个）。

跑法：
    %PY% apps\live_core\tests\run_all.py          # 全跑（门禁用这个）
    %PY% apps\live_core\tests\run_all.py --list

## 为什么要有它（2026-10-28）

`apps\live_core\tests\` 有 **3 个文件 43 例**（health / health_business / scheduler），
但**一条门禁都不指向它** —— 与 DEF-20261027-19 同族：测试写好了、永远不会自动跑。
本入口 + 门禁「加密容器健康（live_core）」域把这条补上。

⚠️ 这些用例会**真的启动一次调度器**（`--once`），但它们自带临时 state 目录、
不联网、不碰生产状态；`--once` 语义是「跑一轮就退」。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CASES = sorted(p.name for p in HERE.glob("test_*.py"))
#: 单文件超时：本目录用例都在 5s 内，给 120s 是防病态卡死
TIMEOUT_S = 120


def _run(name: str) -> tuple[int, float, str]:
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, str(HERE / name)], cwd=str(REPO),
                           capture_output=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 1, time.time() - t0, f"超时 >{TIMEOUT_S}s"
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or [""]
    return p.returncode, time.time() - t0, tail[0][:160]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    if "--list" in args:
        print("\n".join(CASES))
        return 0
    if not CASES:
        print(f"❌ 一个用例都没找到（{HERE}）：干净克隆会静默全绿 —— 这本身是缺陷")
        return 1
    print(f"=== 容器健康用例（{len(CASES)} 个文件）@ {HERE} ===")
    bad: list[tuple[str, int, str]] = []
    t_all = time.time()
    for n in CASES:
        rc, sec, tail = _run(n)
        mark = "✓" if rc == 0 else "✗"
        print(f"  {mark} {n:<28} rc={rc} {sec:5.1f}s  {tail}")
        if rc != 0:
            bad.append((n, rc, tail))
    total = time.time() - t_all
    if bad:
        print(f"\n==> FAIL {len(bad)}/{len(CASES)} 个文件红了（{total:.1f}s）")
        for n, rc, tail in bad:
            print(f"    · {n} rc={rc}：{tail}")
        return 1
    print(f"\n==> PASS {len(CASES)}/{len(CASES)} 个文件全绿（{total:.1f}s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
