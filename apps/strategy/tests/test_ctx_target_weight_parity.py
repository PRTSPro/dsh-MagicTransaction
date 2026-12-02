# -*- coding: utf-8 -*-
r"""DEF-20261110-72：`ctx.target_weight` 两域口径对照（A 股 qty vs 加密 weight）。

判据（acceptance 的两条）：
  ① 两处 `def target_weight` 的 docstring 都写明**取值域**与**落地字段**；
  ② 同一策略在两类 ctx 上设 0.3 ⇒ 动作字段类型/量级可解释且一致：
     A 股落地 qty（整数股，整手取整）、加密落地 weight（小数），
     两者在「目标名义额 ÷ 权益」这一层等价（都 ≈ 0.3）。

能变红（本套件钉的就是这个）：
  · 把 A 股改成发 weight / 加密改成发 qty ⇒ ② 的「字段类型」断言红；
  · 把任一侧取值域改宽/改窄（如 A 股允许负数）⇒ ③ 的越界断言红；
  · 删掉 docstring 的取值域/落地字段 ⇒ ① 红。

本文件不连库、不联网、秒级。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from strategy.errors import BadArgs  # noqa: E402
from strategy.managed import ManageCtx, TrialState  # noqa: E402
from strategy.managed_crypto import CryptoManageCtx, CryptoTrialState  # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def expect_bad(desc: str, fn, needle: str) -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, needle in str(e), f"得到「{e}」，期望含「{needle}」")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"抛了 {type(e).__name__} 而非 BadArgs：{e}")
    else:
        ok(desc, False, "未抛错")


_POS_COLS = ["ts_code", "time", "date", "qty", "entry_price", "entry_date", "close"]


def _ashare_ctx(td: str, *, equity: float = 100_000.0, price: float = 10.0,
                held_qty: int = 0) -> ManageCtx:
    """最小 A 股 ctx：权益 10 万、600000.SH 现价 10 元（无持仓/可指定持仓）。"""
    if held_qty:
        pos = pd.DataFrame([{
            "ts_code": "600000.SH", "time": "2024-01-02", "date": "2024-01-02",
            "qty": held_qty, "entry_price": price, "entry_date": "2024-01-02",
            "close": price,
        }])
    else:
        pos = pd.DataFrame(columns=_POS_COLS)
    pos["_t"] = pos["time"].astype(str)
    st = TrialState(trades=pd.DataFrame(columns=["ts_code"]), positions=pos,
                    equity=pd.DataFrame([{"date": "2024-01-02", "cash": equity,
                                          "equity": equity}]))
    bp = os.path.join(td, "bars.parquet")
    pd.DataFrame([{"ts_code": "600000.SH", "time": "2024-01-03",
                   "close_raw": price}]).to_parquet(bp, index=False)
    return ManageCtx(st, "2024-01-03", st.held_at("2024-01-03"), {}, bars_path=bp)


def _crypto_ctx(td: str) -> CryptoManageCtx:
    """最小加密 ctx：权益 995、BTCUSDT 持多 0.5（照 test_crypto_manage 的列契约）。"""
    d = Path(td)
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "long", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 90.0, "unrealized": -5.0,
    }])
    eq = pd.DataFrame([{
        "date": "2026-10-01", "cash": 975.0, "equity": 995.0,
        "margin_used": 25.0, "unrealized": -5.0,
    }])
    tr = pd.DataFrame([{
        "decision_time": "2026-09-30 00:00:00", "symbol": "BTCUSDT",
        "time": "2026-09-30 00:00:00", "date": "2026-09-30", "action": "open",
        "side": "buy", "size": 0.5, "price": 100.0, "notional": 50.0,
        "fee": 0.025, "pnl": None, "note": "",
    }])
    for name, df in (("trades", tr), ("positions", pos), ("equity", eq)):
        df.to_parquet(d / f"{name}.parquet", index=False)
    st = CryptoTrialState.load(d)
    return CryptoManageCtx(st, "2026-10-01 00:00:00",
                           st.held_at("2026-10-01 00:00:00"), {})


print("\n== ① 两处 docstring 写明取值域与落地字段 ==")
_adoc = ManageCtx.target_weight.__doc__ or ""
_cdoc = CryptoManageCtx.target_weight.__doc__ or ""
ok("A股 docstring 含取值域 [0, 1]", "[0, 1]" in _adoc, _adoc[:80])
ok("A股 docstring 含落地字段 qty", "qty" in _adoc, _adoc[:80])
ok("加密 docstring 含取值域 [-1, 1]", "[-1, 1]" in _cdoc, _cdoc[:80])
ok("加密 docstring 含落地字段 weight", "weight" in _cdoc, _cdoc[:80])

print("\n== ② 同一 0.3：A股 ⇒ qty；加密 ⇒ weight；名义额/权益等价 ==")
with tempfile.TemporaryDirectory() as td:
    a = _ashare_ctx(td)
    a.target_weight("600000.SH", 0.3, reason="parity")
    da = a._decisions[-1]
    ok("A股 0.3 ⇒ action=buy", da["action"] == "buy", da)
    ok("A股 0.3 ⇒ qty=3000（100000×0.3/10，整手 100）", da.get("qty") == 3000, da)
    ok("A股 0.3 ⇒ 不产 weight 列（字段类型 = qty）", da.get("weight") is None, da)
    a_norm = da["qty"] * 10.0 / 100_000.0

with tempfile.TemporaryDirectory() as td:
    c = _crypto_ctx(td)
    c.target_weight("BTCUSDT", 0.3, reason="parity")
    dc = c._decisions[-1]
    ok("加密 0.3 ⇒ weight=0.3", dc.get("weight") is not None
       and abs(dc["weight"] - 0.3) < 1e-12, dc)
    ok("加密 0.3 ⇒ 不产 qty（字段类型 = weight）", dc.get("qty") is None, dc)
    ok("加密 0.3 ⇒ frac=None（目标值语义，不是增量）", dc.get("frac") is None, dc)
    c_norm = float(dc["weight"])

ok("跨 ctx：目标名义额÷权益 一致（A股 0.3 == 加密 0.3）",
   abs(a_norm - c_norm) < 1e-12, (a_norm, c_norm))

print("\n== ③ 取值域差异是显式的（负对照，能变红） ==")
with tempfile.TemporaryDirectory() as td:
    a = _ashare_ctx(td)
    expect_bad("A股 -0.3 拒（[0,1]，不做空）",
               lambda: a.target_weight("600000.SH", -0.3), "须在 [0,1]")
    expect_bad("A股 1.2 拒（超 [0,1]）",
               lambda: a.target_weight("600000.SH", 1.2), "须在 [0,1]")
with tempfile.TemporaryDirectory() as td:
    c = _crypto_ctx(td)
    c.target_weight("BTCUSDT", -0.3, reason="负=空")
    dneg = c._decisions[-1]
    ok("加密 -0.3 接受 ⇒ sell + weight=0.3（负=目标做空）",
       dneg["action"] == "sell" and abs(dneg["weight"] - 0.3) < 1e-12, dneg)
    expect_bad("加密 1.5 拒（超 [-1,1]）",
               lambda: c.target_weight("BTCUSDT", 1.5), "须在 [-1,1]")

print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
sys.exit(0 if FAIL == 0 else 1)
