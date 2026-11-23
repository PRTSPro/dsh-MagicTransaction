# -*- coding: utf-8 -*-
r"""test_account.py —— 账户快照的唯一实现 + 「权益读成 0 不许清仓」回归（2026-10-28）。

跑法：`%PY% apps\live_crypto\tests\test_account.py`

## 钉的是什么

1. **口径**：`totalMarginBalance` → 回落 `totalWalletBalance` → 都没有就**抛**（不给 0）；
2. 🔴 **静默清仓面**：`plan_orders(目标, equity=0)` 会把每个持仓算成"全部卖出"
   （实测 `SELL 5500 reduce_only`）⇒ 权益读成 0 时必须在**进入规划之前**拦住；
3. **单一实现**：`totalMarginBalance` 这个字段名**只许出现在 `account.py`**，
   三个引擎都必须调用 `account_snapshot`（否则又是三份口径）。
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import account as A  # noqa: E402
from live_crypto import executor as X  # noqa: E402
from live_crypto.risk import RiskLimits  # noqa: E402

PASS = FAIL = 0


def chk(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


class C:
    def __init__(self, d):
        self._d = d

    def account(self):
        return self._d


def test_equity_source():
    print("=== A 权益口径 ===")
    s = A.account_snapshot(C({"totalMarginBalance": "5123.4", "totalWalletBalance": "5000",
                              "availableBalance": "4000", "totalUnrealizedProfit": "123.4",
                              "totalPositionInitialMargin": "1000"}))
    chk("A1 优先用 totalMarginBalance", s["equity"], 5123.4)
    chk("A2 wallet 用 totalWalletBalance", s["wallet"], 5000.0)
    chk("A3 available / unrealized / margin 都取到",
        (s["available"], s["unrealized"], s["margin_used"]), (4000.0, 123.4, 1000.0))
    s2 = A.account_snapshot(C({"totalMarginBalance": "", "totalWalletBalance": "2500"}))
    chk("A4 totalMarginBalance 空 ⇒ 回落 wallet", s2["equity"], 2500.0)


def test_zero_equity_refused():
    print("=== B 🔴 权益读成 0 ⇒ 必须拒，不许返回 0 ===")
    for bad in ({"totalMarginBalance": "", "totalWalletBalance": ""},
                {"totalMarginBalance": "0", "totalWalletBalance": "0"},
                {"totalMarginBalance": 0, "totalWalletBalance": 0},
                {"foo": "bar"}):
        try:
            A.account_snapshot(C(bad))
        except A.AccountUnavailable as e:
            chk(f"B 拒单（{list(bad)[:1]}）", "拒绝据此算目标" in str(e), True)
        else:
            chk(f"B 拒单（{list(bad)[:1]}）应抛", "没抛", "抛了")


def test_garbage_refused():
    print("=== C 字段不是数字 ⇒ 拒（不是静默当 0）===")
    try:
        A.account_snapshot(C({"totalMarginBalance": "N/A", "totalWalletBalance": "5000"}))
    except A.AccountUnavailable as e:
        chk("C1 报出原始值便于排查", "N/A" in str(e), True)
    else:
        chk("C1 应抛", "没抛", "抛了")


def test_readonly_path_allows_zero():
    print("=== D 只读路径允许 0（但要显式 require_positive=False）===")
    s = A.account_snapshot(C({"totalMarginBalance": "", "totalWalletBalance": ""}),
                           require_positive=False)
    chk("D1 只读路径得 0 不抛", s["equity"], 0.0)
    chk("D2 snapshot_or_none 读失败返回 None（不许当 0）",
        A.snapshot_or_none(type("X", (), {"account": lambda self: (_ for _ in ()).throw(OSError())})()),
        None)


def test_liquidation_hazard_is_real():
    print("=== E 回归的前提：plan_orders(equity=0) 真的会清仓 ===")
    pos = [{"symbol": "BTCUSDT", "positionAmt": "0.05", "markPrice": "110000"}]
    plans = X.plan_orders({"BTCUSDT": 0.0}, equity=0.0, positions=pos,
                          price_of={"BTCUSDT": 110000.0}, limits=RiskLimits())
    orders = [p for p in plans if p.get("action") == "order"]
    chk("E1 equity=0 且目标 0 ⇒ 生成清仓单（这就是要拦的面）", len(orders), 1)
    chk("E2 它是 reduce-only 的 SELL", (orders[0]["side"], orders[0]["reduce_only"]),
        ("SELL", True))


def test_single_source():
    print("=== F 单一实现：字段名只许出现在 account.py ===")
    hits = []
    for f in ("magic.py", "tick.py", "intraday.py", "executor.py", "risk.py"):
        src = (REPO / "apps" / "live_crypto" / f).read_text(encoding="utf-8")
        # 只看代码行（去掉注释/docstring 里对字段的解释性引用）
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.lstrip().startswith("#"))
        if "totalMarginBalance" in code and f != "account.py":
            hits.append(f)
    chk("F1 除 account.py 外没有别处再解析该字段", hits, [])
    for f in ("magic", "tick", "intraday"):
        src = (REPO / "apps" / "live_crypto" / f"{f}.py").read_text(encoding="utf-8")
        chk(f"F2 {f} 调用 account_snapshot", "account_snapshot" in src, True)


def test_strategy_resolution():
    print("=== G 策略缺省解析：显式 → 环境变量 → 内置缺省 ===")
    import os

    from live_crypto.intraday import load_spec

    magic = str(REPO / "apps" / "strategy" / "examples" / "crypto" / "magic" / "crypto_magic_r1_b.py")
    old = os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
    try:
        chk("G1 无 env ⇒ 内置缺省（panic 那支）",
            load_spec(None)["name"], "crypto_panic_rev_5m_2layer")
        os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = magic
        chk("G2 有 env ⇒ 用 env 指定（不再静默跑成另一支）",
            load_spec(None)["name"], "crypto_magic_r1_b")
        chk("G3 显式路径优先于 env",
            load_spec(magic)["name"], "crypto_magic_r1_b")
    finally:
        os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
        if old is not None:
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = old


def main() -> int:
    test_equity_source()
    test_zero_equity_refused()
    test_garbage_refused()
    test_readonly_path_allows_zero()
    test_liquidation_hazard_is_real()
    test_single_source()
    test_strategy_resolution()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
