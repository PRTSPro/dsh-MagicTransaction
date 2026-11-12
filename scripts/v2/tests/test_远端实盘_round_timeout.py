# -*- coding: utf-8 -*-
r"""`远端实盘.py` 部署闸等待窗口的回归（REQ-20261112-07）。

## 为什么要这个测试

部署闸 `--round-timeout` 原先**写死 480s**，口径是「一个 5m bar + 调度余量」。
2026-11-12 实测：线上策略周期是 **15m**，一轮新明细要等**下一个 15m 边界 + 约 2 分钟落库**
⇒ 480s 窗口连一个完整周期都装不下，**健康部署被判假失败并自动回滚**
（实测日志 `等 482/480s 未达首轮成功` → 自动回滚到 judges-1110；同一镜像换
`--round-timeout 1200` 一次成功）。老板 2026-11-12 拍板：**按策略周期推导默认值**。

## 锁死什么（每条都能变红）

- 15m ⇒ 1200s；1h ⇒ 3900s；4h ⇒ 14700s（周期放大 ⇒ 窗口同步放大）；
- **绝不低于旧下限 480s**（1m / 认不出的周期 ⇒ 480，不许比旧默认更激进）；
- 显式 `--round-timeout` **原样生效**（60s 就是 60s，不夹紧）—— 逃生口还在；
- 60s 这种小窗口在本仓真实节奏下**确实会判失败**（用 `first_round_gate` 纯函数构造，
  这条正是"旧行为可构造"，证明"短窗口必假红"不是纸上推理）；
- CLI 层：`deploy` 不传 `--round-timeout` ⇒ `None`（交给推导）；传了 ⇒ 保留原值。

跑法：`E:\A-data\.venv\Scripts\python.exe scripts\v2\tests\test_远端实盘_round_timeout.py`
退出码：0 = 全过 / 1 = 有 FAIL。
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]

PASS = 0
FAIL = 0


def chk(cond: bool, name: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  got={got!r}")


def load(path: pathlib.Path, name: str):
    """按文件路径加载模块（本仓文件名带中文，不能 `import`）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    remote = load(ROOT / "scripts" / "v2" / "远端实盘.py", "_ad_remote")
    gate = load(ROOT / "apps" / "live_crypto" / "deploy.py", "_lc_deploy")

    # ── 1. 周期解析（认不出就 None，不猜）──
    print("[1] interval_seconds")
    for raw, want in [("15m", 900), ("1h", 3600), ("4h", 14400), ("1d", 86400),
                      (" 15M ", 900), ("5m", 300)]:
        got = remote.interval_seconds(raw)
        chk(got == want, f"interval_seconds({raw!r}) == {want}", got)
    for raw in ["", None, "abc", "0m", "7d6h", "-15m"]:
        got = remote.interval_seconds(raw)
        chk(got is None, f"interval_seconds({raw!r}) is None", got)

    # ── 2. 推导：15m/1h/4h 放大，下限 480 ──
    print("[2] resolve_round_timeout（默认推导）")
    for iv, want in [("15m", 1200.0), ("1h", 3900.0), ("4h", 14700.0), ("30m", 2100.0)]:
        got, why = remote.resolve_round_timeout(iv, None)
        chk(got == want, f"{iv} ⇒ {want:.0f}s", got)
        chk(iv in why and "推导" in why, f"{iv} 的来源说明可读（含周期与「推导」）", why)

    print("[3] 下限：不许比旧默认 480s 更激进")
    for iv in ["1m", "5m", None, "abc"]:
        got, why = remote.resolve_round_timeout(iv, None)
        chk(got >= remote.ROUND_TIMEOUT_FLOOR_S,
            f"{iv!r} ⇒ ≥ {remote.ROUND_TIMEOUT_FLOOR_S:.0f}s", got)
    chk(remote.resolve_round_timeout("1m", None)[0] == 480.0, "1m（60+300<480）撞下限 = 480s",
        remote.resolve_round_timeout("1m", None)[0])
    chk(remote.resolve_round_timeout(None, None)[0] == 480.0, "周期未知 ⇒ 480s",
        remote.resolve_round_timeout(None, None)[0])

    print("[4] 单调：周期越长窗口越长")
    vals = [remote.resolve_round_timeout(iv, None)[0] for iv in ("15m", "1h", "4h")]
    chk(vals == sorted(vals) and len(set(vals)) == 3, "15m < 1h < 4h", vals)

    # ── 5. 显式传参原样生效（逃生口，不夹紧）──
    print("[5] 显式 --round-timeout 原样生效")
    for explicit in (60.0, 480.0, 900.0, 7200.0):
        got, why = remote.resolve_round_timeout("15m", explicit)
        chk(got == explicit, f"显式 {explicit:.0f}s 不被推导覆盖", got)
        chk("显式" in why, f"显式 {explicit:.0f}s 的来源说明标了「显式」", why)

    # ── 6. 旧行为可构造：60s 的窗口在「没有新轮明细」时必判失败 ──
    print("[6] 60s 显式窗口 ⇒ 必判失败（旧行为的可构造证据）")
    base = {"started": "T0", "rounds_n": 500, "rounds_md5": "m0",
            "last_rc": "[crypto.magic] rc=0 用时 7.9s", "engine": "magic", "rc": 0}
    cur = dict(base)                                     # 容器没换、没有新轮明细 = 正常节奏下的 60s 内状态
    ev_wait = gate.first_round_gate(base, cur, timeout_s=60.0, elapsed_s=59.0)
    ev_fail = gate.first_round_gate(base, cur, timeout_s=60.0, elapsed_s=61.0)
    chk(ev_wait["state"] == "wait", "59s 时仍在等（不是一上来就判失败）", ev_wait["state"])
    chk(ev_fail["state"] == "fail", "61s 时判 fail（⇒ 会回滚，这正是 480s/60s 的问题）",
        ev_fail["state"])
    chk("等 61/60s" in ev_fail["detail"], "失败叙述里带「等 61/60s」", ev_fail["detail"])

    # ── 7. CLI 层：默认 None（交给推导），显式保留 ──
    print("[7] CLI 默认值")
    ap = remote.build_parser()
    ns = ap.parse_args(["deploy", "--version", "v1", "--role", "crypto", "--dry-run"])
    chk(ns.round_timeout is None, "不传 ⇒ None（走推导，不再写死 480）", ns.round_timeout)
    ns2 = ap.parse_args(["deploy", "--version", "v1", "--role", "crypto",
                         "--round-timeout", "1200"])
    chk(ns2.round_timeout == 1200.0, "显式 1200 ⇒ 保留", ns2.round_timeout)
    help_txt = ap._subparsers._group_actions[0].choices["deploy"].format_help()
    chk("推导" in help_txt and "1200" in help_txt, "--help 说明了推导规则与 15m ⇒ 1200s", "")

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
