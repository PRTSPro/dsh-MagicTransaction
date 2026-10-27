# -*- coding: utf-8 -*-
r"""run_all.py —— `apps/live_crypto/tests/` 的**统一入口**（门禁「加密实盘测试」域的载体）。

跑法：
    %PY% apps\live_crypto\tests\run_all.py            # 快档：全部离线用例（门禁用这个）
    %PY% apps\live_crypto\tests\run_all.py --with-parity   # 追加 replay_parity 对拍（要制品/数据）
    %PY% apps\live_crypto\tests\run_all.py --list

## 为什么要有它（DEF-20261027-19，2026-10-27）

此前 `apps/live_crypto/tests/` 有 **12 个**测试文件、266+ 例，而门禁 87 个域里**一条都不指向它**
（`grep live_crypto scripts/v2/质检/门禁.py` = 0 命中）；镜像构建只手工挑了 3 个文件
（`Dockerfile.crypto:53-55`）。⇒ 其余 9 个测试——恰恰是 4 次生产事故的回归用例——**只能靠人记得跑**。
本入口把"跑全部"变成一条命令，再由门禁域自动拉起 ⇒ 不依赖记忆。

判据取向：**任一用例文件 rc≠0 ⇒ 本入口 rc=1**（门禁该域即红）。缺文件/超时也算红，不跳过。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]

#: 快档：全部离线用例（不联网、不读生产台账、不连服务器）
CASES = sorted(p.name for p in HERE.glob("test_*.py"))
#: 慢档：需要制品/数据/网络对拍，默认不跑（`--with-parity` 才跑）
SLOW = ["replay_parity.py"]
#: 单文件超时（秒）：快档单文件都在 30s 内；给 180s 是防病态卡死而不是常态
TIMEOUT_S = 180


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
    names = list(CASES)
    if "--with-parity" in args:
        names += [n for n in SLOW if (HERE / n).exists()]
    if "--list" in args:
        print("\n".join(names))
        return 0
    if not names:
        print(f"❌ 一个用例都没找到（{HERE}）：干净克隆会静默全绿 —— 这本身是缺陷")
        return 1

    print(f"=== 加密实盘测试（{len(names)} 个文件）@ {HERE} ===")
    bad: list[tuple[str, int, str]] = []
    t_all = time.time()
    for n in names:
        rc, sec, tail = _run(n)
        mark = "✓" if rc == 0 else "✗"
        print(f"  {mark} {n:<30} rc={rc} {sec:5.1f}s  {tail}")
        if rc != 0:
            bad.append((n, rc, tail))
    total = time.time() - t_all
    if bad:
        print(f"\n==> FAIL {len(bad)}/{len(names)} 个文件红了（{total:.1f}s）")
        for n, rc, tail in bad:
            print(f"    · {n} rc={rc}：{tail}")
        return 1
    print(f"\n==> PASS {len(names)}/{len(names)} 个文件全绿（{total:.1f}s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
