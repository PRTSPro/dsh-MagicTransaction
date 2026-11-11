# -*- coding: utf-8 -*-
"""DEF-20261026-14 判据③：`bars_intraday` 的收盘确认位移必须**读域表**，不许硬编码 15h。

背景：`pipeline.close_confirm_offset_s()` 之前是三处硬编码 `pd.Timedelta(hours=15)`。
对 A 股/ETF 对（15:00 收盘），但 **crypto 是 7×24 无收盘** —— 域表 `day_offset_s` 写的
是 `23:59:59`，硬编码把它绕过去了 ⇒ crypto 走这条路径会前视 ≤8h59m。

变红方式（任一条红即说明改坏了）：
- 把函数改回 `return 15 * 3600`（硬编码）⇒ 第 2 条红（crypto 也会是 15h）；
- 把 `DOMAINS.get(key)` 改回 `for d in DOMAINS`（dict 遍历出字符串）⇒ 第 2 条红；
- 把缺省从 15h 改成别的 ⇒ 第 1 条红（A 股行为会变）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))

from strategy.pipeline import close_confirm_offset_s as f   # noqa: E402

PASS = FAIL = SKIP = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


def main() -> int:
    print("== close_confirm_offset_s：收盘确认位移必须读域表 ==")

    # ① 缺省 / A 股 / ETF / 期货 / 未注册 ⇒ **15h**（既有行为逐位不变）
    for k in ("", "ashare", "etf", "fut", "kline", "nope"):
        ok(f"域 {k or '(空)'!r} ⇒ 54000s（15h，既有行为不变）",
           f(k) == 54000.0, f"实际 {f(k)}")

    # ② crypto ⇒ 23:59:59（86399s），**不许**是 15h
    ok("crypto ⇒ 86399s（23:59:59，7×24 无收盘）", f("crypto") == 86399.0, f"实际 {f('crypto')}")
    ok("crypto 与 ashare 必须不同（这正是原 bug）",
       f("crypto") != f("ashare"), f"crypto={f('crypto')} ashare={f('ashare')}")

    # ③ 形状：正数且 ≤ 1 天
    ok("所有已知域都落在 (0, 86400] 秒",
       all(0 < f(k) <= 86400 for k in ("", "ashare", "crypto", "fut", "etf")),
       f"crypto={f('crypto')}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
