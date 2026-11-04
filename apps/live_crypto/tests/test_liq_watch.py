# -*- coding: utf-8 -*-
r"""test_liq_watch.py —— **强平观测 + 预警**（2026-11-04，老板 2026-11-03 批准）。

跑法：`%PY% apps\live_crypto\tests\test_liq_watch.py`（rc=0 全绿 / rc=1 有 FAIL）
（`run_all.py` 自动 glob `test_*.py` ⇒ 门禁「加密实盘测试」域会自动拉起。）

## 被验的东西（一句话）

撮合与强平**由币安负责，实盘不建模**；缺的是**「不读」**。本组用例钉住：
**读交易所的 `liquidationPrice` / 算距强平距离 / 低于阈值报警 / 读不到时明确记日志但绝不拒单**。

## 判据取向（每一组都"改回错实现就变红"）

| 组 | 覆盖 | 改回什么会红 |
|:--|:--|:--|
| ① | 读到 / 读不到（全仓恒 `'0'`、字段缺、非数字、逐仓却给 0） | 把 `0` 当"距离无穷远"或当"距离 0" ⇒ 红 |
| ② | 距离公式（构造已知案例：100/80 标记 95 ⇒ 15.79%） | 用 `entry` 代替 `mark`、漏绝对值 ⇒ 红 |
| ③ | 阈值边界（== 阈值不报、差一点点就报）、越界回缺省 | 用 `<=`、或"非法值静默夹紧" ⇒ 红 |
| ④ | **预警真的落进 `risk_events`**（真 Ledger + temp 目录） | 不落账 / 落错表 ⇒ 红 |
| ⑤ | **读不到时不拒单、但日志（`LIQ_UNREADABLE`）明确** | 让观测参与 `evaluate()` ⇒ 红 |
| ⑥ | `account_snapshot` 读 `totalMaintMargin` 并按定义算保证金率 | 不读 / 读成 0 ⇒ 红 |
| ⑦ | 口径锚：币安官方强平价公式 vs 回测公式（FAQ 算例 26,316.89） | 公式抄错 ⇒ 红 |

🔴 **本文件不验证"交易所会给什么值"** —— 那要真网（只读抽查见
`工作区\实盘强平观测_20261104\_crosscheck.py`，4 只真实标的实测偏差 0.0000pp）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import account as A                       # noqa: E402
from live_crypto import risk as R                          # noqa: E402
from live_crypto.executor import watch_liq                 # noqa: E402
from live_crypto.ledger import Ledger                      # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def close(name: str, got, want, tol: float = 1e-9) -> None:
    """浮点比较（比值/价格这种不可能逐位相等的场合）。"""
    global _fail, _pass
    ok = got is not None and want is not None and abs(float(got) - float(want)) <= tol
    if ok:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want≈{want!r} (tol={tol:g})")


class _Acct(dict):
    """最小账户替身（`account_snapshot` 只调 `account()`）。"""

    def __init__(self, d):
        super().__init__(d)

    def account(self):
        return dict(self)


def _row(symbol="BTCUSDT", amt="1.0", entry="100", mark="95", liq="0",
         margin_type="cross", lev="2", notional="95") -> dict:
    """一行 `positionRisk`（字段名与币安一致）。"""
    return {"symbol": symbol, "positionAmt": amt, "entryPrice": entry, "markPrice": mark,
            "liquidationPrice": liq, "marginType": margin_type, "leverage": lev,
            "notional": notional, "unRealizedProfit": "-5"}


print("=== ① 读到 / 读不到 ===")

# 逐仓 + 交易所给了强平价 ⇒ 读到
o = A.liq_observations([_row(liq="80", margin_type="isolated")])[0]
chk("①a 逐仓 liq 读成 float", o["liquidation_price"], 80.0)
chk("①a 逐仓 reason=None", o["reason"], None)
chk("①a basis=isolated_price", o["basis"], "isolated_price")

# 全仓 ⇒ 币安恒 '0' ⇒ 必须归一成 None + 明确原因码（**不许**当距离 0 或无穷）
o = A.liq_observations([_row(liq="0", margin_type="cross")])[0]
chk("①b 全仓 liq=None", o["liquidation_price"], None)
chk("①b 全仓 dist=None", o["dist_to_liq"], None)
chk("①b 全仓原因码", o["reason"], A.LIQ_REASON_CROSS)
chk("①b 原值留痕", o["raw"], "0")

# 逐仓却给 0 ⇒ 可疑（与"全仓不提供"必须分开）
o = A.liq_observations([_row(liq="0", margin_type="isolated")])[0]
chk("①c 逐仓给0 ⇒ 单独原因码", o["reason"], A.LIQ_REASON_ZERO_ISOLATED)

# 字段缺 / 空串 / 非数字 / NaN
chk("①d 缺字段", A.liq_observations([{**_row(), "liquidationPrice": None}])[0]["reason"],
    A.LIQ_REASON_MISSING)
chk("①e 空串", A.liq_observations([{**_row(), "liquidationPrice": ""}])[0]["reason"],
    A.LIQ_REASON_MISSING)
chk("①f 非数字", A.liq_observations([{**_row(), "liquidationPrice": "N/A"}])[0]["reason"],
    A.LIQ_REASON_BAD)
chk("①g NaN", A.liq_observations([{**_row(), "liquidationPrice": "nan"}])[0]["reason"],
    A.LIQ_REASON_BAD)

# 无持仓行不观测（positionRisk 对全部 symbol 都返回行）
chk("①h 无持仓不观测", len(A.liq_observations([_row(amt="0", liq="80")])), 0)
chk("①i 空输入", A.liq_observations(None), [])

# 有强平价但没有正数标记价 ⇒ 算不出距离（不是"很近"也不是"很远"）
o = A.liq_observations([_row(liq="80", mark="0", margin_type="isolated")])[0]
chk("①j 无标记价 ⇒ dist=None", o["dist_to_liq"], None)
chk("①j 无标记价 ⇒ 原因码", o["reason"], A.LIQ_REASON_NO_MARK)

print("=== ② 距离计算（构造已知案例）===")

# |95 − 80| ÷ 95 = 0.1578947…
close("②a |95-80|/95", A.liq_distance("95", "80"), 15.0 / 95.0)
close("②b 强平价在上方（空单）同样取绝对值", A.liq_distance(100, 120), 0.20)
close("②c 强平价=标记价 ⇒ 0", A.liq_distance(100, 100), 0.0)
chk("②d 标记价 0 ⇒ None", A.liq_distance(0, 80), None)
chk("②e 强平价 0 ⇒ None", A.liq_distance(95, 0), None)
chk("②f 空串 ⇒ None", A.liq_distance("", "80"), None)
chk("②g inf ⇒ None", A.liq_distance(95, "inf"), None)

# 与「真实持仓」实测量级对齐（只作为**恒等式**锚，不依赖真网）：
# 3x、MMR=1% ⇒ 入场距离 = 1 − (1−1/3)/(1−0.01) = 32.66%
_bt3 = 100 * (1 - 1 / 3) / (1 - 0.01)
close("②h 3x/MMR1% 入场距离", (100 - _bt3) / 100, 0.326599, 1e-6)

print("=== ③ 阈值边界 ===")

# 缺省阈值 = 20%（依据：池内 24h 逆向幅度 pooled p99 = 19.58%，见 risk.py 注释）
chk("③a 缺省阈值", R.liq_warn_dist({}), 0.20)
chk("③b 环境变量优先", R.liq_warn_dist({"ADATA_LIQ_WARN_DIST": "0.35"}), 0.35)
chk("③c 非法值回缺省", R.liq_warn_dist({"ADATA_LIQ_WARN_DIST": "abc"}), 0.20)
chk("③d 越下界回缺省（0.001 < 2%）", R.liq_warn_dist({"ADATA_LIQ_WARN_DIST": "0.001"}), 0.20)
chk("③e 越上界回缺省（0.99 > 90%）", R.liq_warn_dist({"ADATA_LIQ_WARN_DIST": "0.99"}), 0.20)
chk("③f 边界内仍生效（0.02）", R.liq_warn_dist({"ADATA_LIQ_WARN_DIST": "0.02"}), 0.02)

# 恰好等于阈值 ⇒ **不报**（口径是"低于阈值"）；差一点 ⇒ 报
_obs_eq = A.liq_observations([_row(liq="80", mark="100", margin_type="isolated")])  # 距离 20%
chk("③g 距离恰=阈值 ⇒ 不报", R.liq_watch(_obs_eq, warn_dist=0.20)["n_near"], 0)
_obs_lt = A.liq_observations([_row(liq="81", mark="100", margin_type="isolated")])  # 19%
chk("③h 距离<阈值 ⇒ 报", R.liq_watch(_obs_lt, warn_dist=0.20)["n_near"], 1)

print("=== ④ 预警真的触发（落 risk_events）===")

_tmp = Path(tempfile.mkdtemp(prefix="liq_watch_"))
_led = Ledger(_tmp / "ledger.duckdb")
_rows = [
    _row("BTCUSDT", liq="81", mark="100", margin_type="isolated"),   # 距离 19% < 20% ⇒ NEAR
    _row("ETHUSDT", liq="50", mark="100", margin_type="isolated"),   # 距离 50% ⇒ 不报
    _row("SOLUSDT", liq="0", mark="100", margin_type="cross"),       # 读不到 ⇒ UNREADABLE
]
_acct_ok = {"margin_ratio": 0.10}                                    # 缓冲 90% ⇒ 账户级不报
_obs, _sum = watch_liq(_rows, _acct_ok, _led, dry=False)
chk("④a 读到 3 个持仓", _sum["n_positions"], 3)
chk("④b 近强平 1 个", _sum["n_near"], 1)
chk("④c 读不到 1 个", _sum["n_unreadable"], 1)
chk("④d 事件共 2 条", _sum["n_events"], 2)
_ev = _led.recent_risk_events(limit=10) if hasattr(_led, "recent_risk_events") else None
_con = _led._con()                                                   # noqa: SLF001 —— 测试要读原始行
try:
    _got = _con.execute("SELECT code, symbol FROM risk_events ORDER BY code, symbol").fetchall()
finally:
    _con.close()
chk("④e 台账真的有 LIQ_NEAR", ("LIQ_NEAR", "BTCUSDT") in _got, True)
chk("④f 台账真的有 LIQ_UNREADABLE", ("LIQ_UNREADABLE", "SOLUSDT") in _got, True)
chk("④g 不近的标的不留事件", ("LIQ_NEAR", "ETHUSDT") in _got, False)
chk("④h 事件正好 2 行", len(_got), 2)

# 账户级（全仓口径）：保证金缓冲被吃掉 ⇒ 也报（但 basis 必须不同，不许与价格距离混读）
_obs2, _sum2 = watch_liq(_rows, {"margin_ratio": 0.85}, _led, dry=False)
chk("④i 账户级触发", _sum2["cushion_warn"], True)
_con = _led._con()                                                   # noqa: SLF001
try:
    _det = [r[0] for r in _con.execute(
        "SELECT detail FROM risk_events WHERE code='LIQ_NEAR' AND symbol=''").fetchall()]
finally:
    _con.close()
chk("④j 账户级事件确实落库", len(_det), 1)
chk("④k 账户级 basis 标注正确", '"cross_margin_cushion"' in (_det[0] if _det else ""), True)

# dry 轮**绝不**写事实表（DEF-20261031-10 的同款口径）
_led2 = Ledger(_tmp / "ledger2.duckdb")
_obs3, _sum3 = watch_liq(_rows, _acct_ok, _led2, dry=True)
_con = _led2._con()                                                  # noqa: SLF001
try:
    _n = _con.execute("SELECT count(*) FROM risk_events").fetchone()[0]
finally:
    _con.close()
chk("④l dry=True 不写事实表", _n, 0)
chk("④m dry=True 仍然报出事件数", _sum3["n_events"], 2)

print("=== ⑤ 读不到时**不拒单**、但日志明确 ===")

# ① 观测不参与 evaluate：把读不到的观测塞进 AccountState，正常开仓单照样过
_acct_state = R.AccountState(equity=10_000.0, real_equity=10_000.0, gross_notional=0.0,
                             day_start_equity=10_000.0, orders_today=0,
                             allowed_symbols=frozenset({"BTCUSDT"}), margin_used=0.0,
                             maint_margin=5.0, margin_ratio=0.85,
                             liq=tuple(A.liq_observations(_rows)))
_intent = R.OrderIntent(symbol="BTCUSDT", side="BUY", notional=1_000.0, leverage=2.0)
_d = R.evaluate(_intent, _acct_state, R.RiskLimits())
chk("⑤a 读不到强平价**不拒单**", _d.ok, True)
chk("⑤b 拒单码为空", _d.code, "OK")

# ② 极端账面（保证金率 85%）也不许因为"观测"拒单 —— 拒不拒由既有闸决定
chk("⑤c 观测不进 snap 判据", "liq" in (_d.snapshot or {}), False)

# ③ 但"读不到"必须留下**原因码**（静默失效的判据）
_obs4 = A.liq_observations([_row("XRPUSDT", liq="", margin_type="cross")])
_evs = R.liq_watch(_obs4)["events"]
chk("⑤d 读不到 → LIQ_UNREADABLE", (_evs[0]["code"] if _evs else None), R.R_LIQ_UNREADABLE)
chk("⑤e 原因码是结构化的",
    (_evs[0]["detail"].get("reason") if _evs else None), A.LIQ_REASON_MISSING)
chk("⑤f 事件带原始值（可复核）",
    ("raw_liquidation_price" in (_evs[0]["detail"] if _evs else {})), True)

print("=== ⑥ account_snapshot 读维持保证金 / 保证金率 ===")

_s = A.account_snapshot(_Acct({"totalMarginBalance": "5155.72", "totalWalletBalance": "5170.0",
                               "availableBalance": "4883.0", "totalUnrealizedProfit": "-14.28",
                               "totalPositionInitialMargin": "271.93",
                               "totalMaintMargin": "5.4386"}))
close("⑥a maint_margin 读到", _s["maint_margin"], 5.4386)
close("⑥b margin_ratio = 维持/保证金余额", _s["margin_ratio"], 5.4386 / 5155.72)
_s2 = A.account_snapshot(_Acct({"totalMarginBalance": "1000", "totalWalletBalance": "1000"}))
chk("⑥c 缺 totalMaintMargin ⇒ None（不回落 0）", _s2["maint_margin"], None)
chk("⑥d 缺 → margin_ratio 也 None", _s2["margin_ratio"], None)
chk("⑥e 原有字段不变（margin_used）",
    A.account_snapshot(_Acct({"totalMarginBalance": "1000", "totalWalletBalance": "1000",
                              "totalPositionInitialMargin": "42"}))["margin_used"], 42.0)

print("=== ⑦ 口径锚：币安官方强平价公式 vs 回测公式 ===")


def _binance_liq(*, side: int, qty: float, entry: float, wb: float, mmr: float,
                 cum: float, tmm1: float = 0.0, upnl1: float = 0.0) -> float:
    """币安官方公式（反解 `WB + UPNL1 + Side·Q·(P−EP) = TMM1 + Q·P·MMR − cum`）。

    官方页面把公式做成**图片**（正文读不到）⇒ 这里按页面给出的符号定义反解，
    并用**官方自己的算例**验证（下面 ⑦a）。逐仓口径 = `TMM1=0、UPNL1=0、WB=隔离钱包`。
    """
    return (tmm1 - cum - wb - upnl1 + side * qty * entry) / (qty * (side - mmr))


def _backtest_liq(*, side: int, entry: float, leverage: float, mmr: float) -> float:
    """回测公式的 Python 抄本（与 `crates/sim_core/src/crypto.rs::liquidation_price_exact` 同式）。"""
    inv = 1.0 / leverage
    if side >= 0:
        return entry * (1.0 - inv) / (1.0 - mmr)
    return entry * (1.0 + inv) / (1.0 + mmr)


# ⑦a 币安 FAQ「How to Calculate Liquidation Price」算例：官方给 26,316.89
_p = _binance_liq(side=+1, qty=109.488, entry=32481.98, wb=1535443.01, mmr=0.025,
                  cum=16300.0, tmm1=356512.508, upnl1=-448192.89)
close("⑦a 官方 FAQ 算例复算", _p, 26316.89, tol=0.02)

# ⑦b 逐仓 + cum=0 ⇒ 与回测公式**逐位一致**（这就是"回测能不能信"的边界）
_a = _binance_liq(side=+1, qty=10.0, entry=100.0, wb=10 * 100 / 3, mmr=0.01, cum=0.0)
_b = _backtest_liq(side=+1, entry=100.0, leverage=3.0, mmr=0.01)
close("⑦b 逐仓 cum=0 ⇒ 两式相等（多）", _a, _b, tol=1e-12)
_a2 = _binance_liq(side=-1, qty=10.0, entry=100.0, wb=10 * 100 / 3, mmr=0.01, cum=0.0)
_b2 = _backtest_liq(side=-1, entry=100.0, leverage=3.0, mmr=0.01)
close("⑦c 逐仓 cum=0 ⇒ 两式相等（空）", _a2, _b2, tol=1e-12)

# ⑦d cum>0（跨档大仓位）⇒ 两式**不**相等：回测公式缺 `cum` 项（已知差异，已登记）
_a3 = _binance_liq(side=+1, qty=1000.0, entry=100.0, wb=1000 * 100 / 3, mmr=0.05,
                   cum=1300.0)
_b3 = _backtest_liq(side=+1, entry=100.0, leverage=3.0, mmr=0.05)
chk("⑦d 跨档(cum>0) 两式不同（已知差异）", abs(_a3 - _b3) > 0.01, True)

print()
print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(0 if _fail == 0 else 1)
