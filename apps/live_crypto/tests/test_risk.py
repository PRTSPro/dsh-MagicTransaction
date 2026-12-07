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
                orders_today=0, allowed_symbols=SYMS,
                # 2026-11-03：保证金占用闸（R_MARGIN）的分子**必须显式给** —— 缺省 `None`
                # ⇒ fail-closed 拒开仓。本文件测其它闸，占用取 0 让它透明；
                # 占用闸自己的正反例在 `test_risk_margin.py`。
                margin_used=0.0)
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
    R.evaluate(intent(notional=1_800.0), acct(gross_notional=8_500.0),
               # 2026-12-07：显式钉住 1.0 —— 本用例验的是"总敞口闸真的在拦"，不跟着
               # 在跑策略的阈值漂（缺省已调到 1.70，见 risk.py 注释与 证据_02 §④）
               lim=R.RiskLimits(max_gross_ratio=1.0)).code, R.R_GROSS)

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

# ⑬ 日亏两侧同源（DEF-20261031-02，2026-10-31）
#    事故形态：真实权益 5000、equity_cap 4444 ⇒ 下单基数被截断成 4444，
#    而日初权益是台账里的原始值 5000 ⇒ 旧口径恒定算出 (5000-4444)/5000 = 11.12% 假亏，
#    账户一分钱没亏却 100% 停开仓（magic 引擎 3 天 0 成交、1438 条假风控事件）。
#    🔴 本组用例全部**改回旧实现必红**：⑬1 会变 R_DAILY_LOSS、⑬4/⑬5 会变 R_DAILY_LOSS/OK。
_CAP = 4_444.0
lim_cap = R.RiskLimits(equity_cap=_CAP)


def acct_cap(**kw) -> R.AccountState:
    """下单路径的**正确**构造方式：equity = sizing_equity(真实权益)，real_equity = 真实权益。"""
    base = dict(equity=R.sizing_equity(5_000.0, lim_cap), real_equity=5_000.0,
                gross_notional=0.0, day_start_equity=5_000.0, orders_today=0,
                allowed_symbols=SYMS, margin_used=0.0)
    base.update(kw)
    return R.AccountState(**base)


d = R.evaluate(intent(notional=555.5), acct_cap(), lim_cap)
chk("⑬1 cap 截断但账户未亏 ⇒ 必须 OK（旧口径假亏 11.12%）", (d.ok, d.code), (True, "OK"))
chk("⑬2 快照同时记两个口径（台账可复算）",
    (d.snapshot.get("equity"), d.snapshot.get("real_equity")), (_CAP, 5_000.0))

# 负例（防"修成永不触发"）：真亏 6% 仍必须拦
d = R.evaluate(intent(notional=555.5),
               acct_cap(equity=R.sizing_equity(4_700.0, lim_cap), real_equity=4_700.0), lim_cap)
chk("⑬3 真亏 6%（true 4700 / 日初 5000）仍 DAILY_LOSS", d.code, R.R_DAILY_LOSS)
# 真实权益**低于** cap 时，sizing 就是真实权益 ⇒ 亏损照样拦得住（截断不掩盖真亏）
d = R.evaluate(intent(notional=555.5),
               acct_cap(equity=R.sizing_equity(4_400.0, lim_cap), real_equity=4_400.0), lim_cap)
chk("⑬4 真亏 12%（低于 cap）仍 DAILY_LOSS", d.code, R.R_DAILY_LOSS)
# 4.9% 放行（边界另一侧）
d = R.evaluate(intent(notional=555.5),
               acct_cap(equity=R.sizing_equity(4_755.0, lim_cap), real_equity=4_755.0), lim_cap)
chk("⑬5 真亏 4.9% 放行", (d.ok, d.code), (True, "OK"))

# 防复发判据：口径不一致必须**判红**（不是假亏、不是放行）
# ⚠️ 下面两条**故意不传 `margin_used`**（2026-11-03 登记）：它们断言的是
#    "判据在保证金闸**之前**就拒"（⑬6/⑬7 = `EQUITY_BASIS_MISMATCH`、⑬8 = 减仓绕过全部开仓类闸）。
#    不传 `margin_used` 恰好还能证明"顺序对"：如果哪天保证金闸跑到口径判据前面，
#    这两条会变成 `MARGIN_UNKNOWN` ⇒ 当场红。
d = R.evaluate(intent(notional=555.5),
               R.AccountState(equity=_CAP, gross_notional=0.0, day_start_equity=5_000.0,
                              orders_today=0, allowed_symbols=SYMS), lim_cap)
chk("⑬6 旧形态（sizing 卡在 cap、日初高于 cap、未给 real_equity）⇒ EQUITY_BASIS_MISMATCH",
    d.code, R.R_EQUITY_BASIS)
d = R.evaluate(intent(notional=555.5), acct_cap(equity=5_000.0), lim_cap)
chk("⑬7 给了 real_equity 但下单基数没走 sizing 收口 ⇒ 也判红", d.code, R.R_EQUITY_BASIS)
# 口径异常只停开仓：止损/平仓单必须仍然下得去（否则判据把敞口锁死）
# ⚠️ 同样**故意不传 `margin_used`**：减仓单必须绕过包括保证金闸在内的全部开仓类闸。
d = R.evaluate(intent(reduce_only=True, notional=5_000.0),
               R.AccountState(equity=_CAP, gross_notional=5_000.0, day_start_equity=5_000.0,
                              orders_today=0, allowed_symbols=SYMS), lim_cap)
chk("⑬8 口径异常时减仓仍放行", (d.ok, d.code), (True, "OK"))
# 不设上限（cap<=0）不存在截断 ⇒ 不误伤
d = R.evaluate(intent(), R.AccountState(equity=10_000.0, day_start_equity=10_000.0,
                                        orders_today=0, allowed_symbols=SYMS,
                                        margin_used=0.0),
               R.RiskLimits(equity_cap=0.0))
chk("⑬9 cap<=0 时不判口径（老行为不变）", (d.ok, d.code), (True, "OK"))

print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(1 if _fail else 0)
