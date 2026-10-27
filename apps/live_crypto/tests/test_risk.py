# -*- coding: utf-8 -*-
r"""test_risk.py —— 风控闸门的离线单测（**不联网、不读盘**）。

跑法：`%PY% apps\live_crypto\tests\test_risk.py`（rc=0 全绿 / rc=1 有 FAIL）

判据取向：每条规则都要有一个**能变红**的负例（改回宽松实现必须让它红）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import risk as R  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


LIM = R.RiskLimits()
SYMS = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"})


def acct(**kw) -> R.AccountState:
    base = dict(equity=10_000.0, gross_notional=0.0, day_start_equity=10_000.0,
                orders_today=0, allowed_symbols=SYMS)
    base.update(kw)
    return R.AccountState(**base)


def intent(**kw) -> R.OrderIntent:
    base = dict(symbol="BTCUSDT", side="BUY", notional=1_000.0, reduce_only=False, leverage=1.0)
    base.update(kw)
    return R.OrderIntent(**base)


print("=== risk 自测 ===")

# ① 正常通过
chk("正常单通过", R.evaluate(intent(), acct()).ok, True)

# ② 输入合法性
chk("空标的", R.evaluate(intent(symbol=""), acct()).code, R.R_INPUT_INVALID)
chk("未知方向", R.evaluate(intent(side="LONG"), acct()).code, R.R_INPUT_INVALID)
chk("NaN 名义", R.evaluate(intent(notional=float("nan")), acct()).code, R.R_INPUT_INVALID)
chk("负名义", R.evaluate(intent(notional=-1), acct()).code, R.R_INPUT_INVALID)
chk("inf 杠杆", R.evaluate(intent(leverage=float("inf")), acct()).code, R.R_INPUT_INVALID)

# ③ 权益不可解释（账户坏了 ⇒ 任何单都拒）
chk("权益 0", R.evaluate(intent(), acct(equity=0.0)).code, R.R_EQUITY_INVALID)
chk("权益 NaN", R.evaluate(intent(), acct(equity=float("nan"))).code, R.R_EQUITY_INVALID)
chk("权益为负", R.evaluate(intent(), acct(equity=-5.0)).code, R.R_EQUITY_INVALID)
chk("减仓单也拒（权益坏）",
    R.evaluate(intent(reduce_only=True), acct(equity=0.0)).code, R.R_EQUITY_INVALID)

# ④ 白名单
chk("不在白名单", R.evaluate(intent(symbol="DOGEUSDT"), acct()).code, R.R_SYMBOL)
chk("白名单为空 ⇒ 全拒（fail-closed）",
    R.evaluate(intent(), acct(allowed_symbols=frozenset())).code, R.R_SYMBOL)

# ⑤ 杠杆
# ⚠️ 用**缺省值**做基准，不写字面量：老板 2026-10-28 把保守档杠杆缺省从 1 抬到 2
#    （策略层 lev=2、回测按 2x），写死 1.0 的断言会因此误红两次。
_LEV_DEF = R.RiskLimits().max_leverage
chk("杠杆超限", R.evaluate(intent(leverage=_LEV_DEF + 1), acct()).code, R.R_LEVERAGE)
chk("杠杆 = 上限放行", R.evaluate(intent(leverage=_LEV_DEF), acct()).ok, True)

# ⑥ 单笔名义
chk("名义超限", R.evaluate(intent(notional=2_001.0), acct()).code, R.R_NOTIONAL)
chk("名义 = 上限放行", R.evaluate(intent(notional=2_000.0), acct()).ok, True)

# ⑦ 日亏急停（以日初权益为基准）
chk("日亏 4.99% 放行",
    R.evaluate(intent(), acct(equity=9_501.0, day_start_equity=10_000.0)).ok, True)
chk("日亏 5% 触发",
    R.evaluate(intent(), acct(equity=9_500.0, day_start_equity=10_000.0)).code, R.R_DAILY_LOSS)
chk("日初权益缺失 ⇒ 停开仓（fail-closed）",
    R.evaluate(intent(), acct(day_start_equity=0.0)).code, R.R_INPUT_INVALID)

# ⑧ 订单笔数
chk("笔数用尽", R.evaluate(intent(), acct(orders_today=60)).code, R.R_ORDER_COUNT)

# ⑨ 总敞口（含本次新增）
chk("敞口 8k + 2k = 10k 放行",
    R.evaluate(intent(notional=2_000.0), acct(gross_notional=8_000.0)).ok, True)
# ⚠️ 用例要**避开**单笔上限（2,000）才能单独验总敞口规则：8,500 + 1,800 = 10,300 > 10,000
chk("敞口 8.5k + 1.8k 超",
    R.evaluate(intent(notional=1_800.0), acct(gross_notional=8_500.0)).code, R.R_GROSS)

# ⑩ **只停开仓、不锁止损**：减仓单绕过全部开仓类限额
hard = acct(equity=9_000.0, day_start_equity=10_000.0, orders_today=999,
            gross_notional=50_000.0)
chk("减仓单绕过日亏", R.evaluate(intent(reduce_only=True, notional=9_000.0), hard).ok, True)
chk("砸盘中的减仓也不受名义上限",
    R.evaluate(intent(reduce_only=True, notional=99_999.0, leverage=10.0), hard).ok, True)

# ⑪ 环境变量只许更严
lim = R.RiskLimits.from_env({"ADATA_RISK_MAX_NOTIONAL": "5000"})
chk("env 放宽无效（取更严）", lim.max_notional, 2_000.0)
lim2 = R.RiskLimits.from_env({"ADATA_RISK_MAX_NOTIONAL": "800"})
chk("env 收紧生效", lim2.max_notional, 800.0)
lim3 = R.RiskLimits.from_env({"ADATA_RISK_MAX_NOTIONAL": "abc"})
chk("env 非法值 ⇒ 缺省（不放宽）", lim3.max_notional, 2_000.0)
lim4 = R.RiskLimits.from_env({"ADATA_RISK_MAX_LEVERAGE": "99"})
chk("杠杆 env 放宽无效（只许更严：env 大 ⇒ 仍是缺省）",
    lim4.max_leverage, R.RiskLimits().max_leverage)

# ⑫ 判定快照带读数（进台账可复算）
d = R.evaluate(intent(), acct())
chk("快照含 equity", d.snapshot.get("equity"), 10_000.0)
chk("快照含限额", d.snapshot["limits"]["max_notional"], 2_000.0)

print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(1 if _fail else 0)
