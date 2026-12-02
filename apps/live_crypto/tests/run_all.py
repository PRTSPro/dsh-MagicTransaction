# -*- coding: utf-8 -*-
r"""run_all.py —— `apps/live_crypto/tests/` 的**统一入口**（门禁「加密实盘测试」域的载体）。

跑法：
    %PY% apps\live_crypto\tests\run_all.py            # 快档：全部离线用例（门禁用这个）
    %PY% apps\live_crypto\tests\run_all.py --with-parity   # 追加 replay_parity 对拍（要制品/数据）
    %PY% apps\live_crypto\tests\run_all.py --list

## 为什么要有它（DEF-20261027-19，2026-10-27）

此前 `apps/live_crypto/tests/` 有 **12 个**测试文件、266+ 例，而门禁（当时 87 个域）里**一条都不指向它**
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

#: 快档：全部离线用例（不联网、不读生产台账、不连服务器）+ replay_parity 的**合成 bars 自测**
#: （`--self-test` 不读库，0.9s；这是 DEF-20261027-19 要的"最小对拍"）
CASES = [(p.name, []) for p in sorted(HERE.glob("test_*.py"))]
CASES.append(("replay_parity.py", ["--self-test"]))
#: 慢档：需要**真实数据/制品**的对拍，默认不跑（`--with-parity` 才跑）
#:   · replay_parity 全量 = 引擎 vs 策略 SQL（读本地 crypto 5m 库）
#:   · window_parity = magic 窗口充分性（DEF-20261027-14 常驻判据，约 2~4 分钟）
#:   · live_dryrun = **真行情 + 假交易所**（走 Binance 公开端点，不下真单，需网络）
SLOW = [("replay_parity.py", []), ("window_parity.py", []),
        ("live_dryrun.py", ["--symbols", "4"]), ("history_replay.py", ["--points", "3"])]
#: 单文件超时（秒）：快档单文件都在 30s 内；给 180s 是防病态卡死而不是常态
TIMEOUT_S = 180
#: 🔴 逐文件超时覆盖（2026-12-02 实测）：`live_dryrun.py` 要**真连主网**播种 4 只 × 21 天 4h 缓存
#: （实测 86.2s 播种 + 113.3s 一轮 ≈ 200s）⇒ 180s 的通用上限把它判成"超时红"，而同一命令
#: 单独跑 **rc=0、判据全过**（缓存达标 / 未触碰非只读端点 / 单据参数合法）。
#: ⇒ 只给这一个文件放宽墙钟到 600s：**判据一条不动**，只是不让耗时充当判据
#: （否则 `--with-parity` 永远差一格，而那一格与代码无关 ⇒ 判据失去分辨力）。
TIMEOUT_OVERRIDE_S = {"live_dryrun.py": 600}


def _run(name: str, extra: list[str] | None = None) -> tuple[int, float, str]:
    t0 = time.time()
    timeout = TIMEOUT_OVERRIDE_S.get(name, TIMEOUT_S)
    try:
        p = subprocess.run([sys.executable, str(HERE / name), *(extra or [])], cwd=str(REPO),
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, time.time() - t0, f"超时 >{timeout}s"
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or [""]
    return p.returncode, time.time() - t0, tail[0][:160]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    cases: list[tuple[str, list[str]]] = list(CASES)
    if "--with-parity" in args:
        cases += [(n, a) for n, a in SLOW if (HERE / n).exists()]
    if "--list" in args:
        print("\n".join(f"{n} {' '.join(a)}".strip() for n, a in cases))
        return 0
    names = cases
    if not names:
        print(f"❌ 一个用例都没找到（{HERE}）：干净克隆会静默全绿 —— 这本身是缺陷")
        return 1

    print(f"=== 加密实盘测试（{len(names)} 个文件）@ {HERE} ===")
    bad: list[tuple[str, int, str]] = []
    t_all = time.time()
    for n, extra in names:
        rc, sec, tail = _run(n, extra)
        mark = "✓" if rc == 0 else "✗"
        label = n + (" " + " ".join(extra) if extra else "")
        print(f"  {mark} {label:<34} rc={rc} {sec:5.1f}s  {tail}")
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
