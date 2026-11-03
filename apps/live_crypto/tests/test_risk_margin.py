# -*- coding: utf-8 -*-
r"""test_risk_margin.py —— **账户级保证金占用闸**的离线单测（老板 2026-11-03 令）。

跑法：`%PY% apps\live_crypto\tests\test_risk_margin.py`（rc=0 全绿 / rc=1 有 FAIL）
（`run_all.py` 会自动 glob `test_*.py` ⇒ 门禁「加密实盘测试」域自动拉起，不靠人记得跑。）

## 被验的闸

    (Σ现有逐仓锁定保证金 + 本笔保证金) ÷ **账户净值** ≤ max_margin_ratio(=1.00)

分子 = `AccountState.margin_used`（交易所 `totalPositionInitialMargin` 真值）；
本笔保证金 = `名义 ÷ 杠杆`；分母 = `risk_equity`（真实净值，**不是** `equity_cap` 截断值）。
与回测 `engine_crypto::check_book_caps` 的 `max_margin_ratio` 同轴
（`apps/strategy_rs/src/engine_crypto.rs`）。正本 → `.agents/docs/实盘容器化.md`。

## 判据取向

每一组都配一个**改回宽松实现就会红**的负例（本文件的存在意义 = 能变红）：
  · 把闸删掉/默认 `margin_used=0.0` ⇒ ①②③ 与 ⑥ 红；
  · 把 `None` 当 0 放行 ⇒ ⑥ 红；
  · 分母错用 `equity`（截断值）⇒ ⑤ 红；
  · `RoundGate` 不推进占用 ⇒ ⑦ 红；
  · `from_env` 用 max/直接取值 ⇒ ④ 红；
  · `validate()` 不查这条 ⇒ ⑧ 红。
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


SYMS = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"})
LIM = R.RiskLimits()          # 缺省档：净值/基数 10,000、单笔 2,000、杠杆 2、保证金上限 1.00


def acct(**kw) -> R.AccountState:
    """**下单路径的正确构造方式**：`margin_used` 显式给（缺省 `None` ⇒ fail-closed）。"""
    base = dict(equity=10_000.0, gross_notional=0.0, day_start_equity=10_000.0,
                orders_today=0, allowed_symbols=SYMS, margin_used=0.0)
    base.update(kw)
    return R.AccountState(**base)


def intent(**kw) -> R.OrderIntent:
    base = dict(symbol="BTCUSDT", side="BUY", notional=1_000.0, reduce_only=False, leverage=2.0)
    base.update(kw)
    return R.OrderIntent(**base)


print("=== 保证金占用闸（max_margin_ratio=1.00，与策略声明同轴）===")

# ── ① 超限拒单 ────────────────────────────────────────────────────────────────
# 净值 10,000、上限 1.00 ⇒ 最多能锁 10,000。现有 9,500 + 本笔 1,000（=2000/2）⇒ 10,500 > 10,000
d = R.evaluate(intent(notional=2_000.0, leverage=2.0), acct(margin_used=9_500.0), LIM)
chk("①1 本笔后 10,500 > 上限 10,000 ⇒ R_MARGIN", (d.ok, d.code), (False, R.R_MARGIN))
chk("①2 拒单理由点名本笔后金额与上限", ("10500.00" in d.reason and "10000.00" in d.reason),
    True)
chk("①3 拒单点在保证金闸（不是被 gross/杠杆抢先）", "保证金占用" in d.reason, True)

# ── ② 未超限放行 ──────────────────────────────────────────────────────────────
# 现有 8,000 + 1,000 = 9,000 ≤ 10,000 ⇒ 放行
d = R.evaluate(intent(notional=2_000.0, leverage=2.0), acct(margin_used=8_000.0), LIM)
chk("②1 本笔后 9,000 ≤ 10,000 ⇒ 放行", (d.ok, d.code), (True, "OK"))
# 同样一笔单，杠杆 1 ⇒ 本笔保证金 2,000 ⇒ 8,000+2,000 = 10,000（仍恰好等于上限 ⇒ 放行）
d = R.evaluate(intent(notional=2_000.0, leverage=1.0), acct(margin_used=8_000.0), LIM)
chk("②2 杠杆 1 时本笔保证金翻倍（名义/杠杆是逐仓定义）", (d.ok, d.code), (True, "OK"))

# ── ③ 边界值：恰好 100% ────────────────────────────────────────────────────────
# 9,000 + 1,000 = 10,000 = 1.00 × 10,000 ⇒ **等于上限不算超**（与回测 `> cap + 1e-9` 同判据）
d = R.evaluate(intent(notional=2_000.0, leverage=2.0), acct(margin_used=9_000.0), LIM)
chk("③1 恰好 100% ⇒ 放行（边界含等号）", (d.ok, d.code), (True, "OK"))
# 高一分钱就拒（判据不是"宽松的 ≥"）
d = R.evaluate(intent(notional=2_000.0, leverage=2.0), acct(margin_used=9_000.01), LIM)
chk("③2 100.0001% ⇒ 拒", d.code, R.R_MARGIN)

# ── ④ from_env() 只能更严，不能更松 ────────────────────────────────────────────
chk("④1 缺省（无 env）⇒ 1.00", R.RiskLimits.from_env({}).max_margin_ratio, 1.00)
chk("④2 env 收紧 0.5 ⇒ 生效", R.RiskLimits.from_env(
    {"ADATA_RISK_MAX_MARGIN_RATIO": "0.5"}).max_margin_ratio, 0.5)
chk("④3 env 想放宽到 2.0 ⇒ 无效（仍 1.00）", R.RiskLimits.from_env(
    {"ADATA_RISK_MAX_MARGIN_RATIO": "2.0"}).max_margin_ratio, 1.00)
chk("④4 env 非法字符串 ⇒ 用缺省（不放宽）", R.RiskLimits.from_env(
    {"ADATA_RISK_MAX_MARGIN_RATIO": "abc"}).max_margin_ratio, 1.00)
chk("④5 env 负数 ⇒ 用缺省（不放宽）", R.RiskLimits.from_env(
    {"ADATA_RISK_MAX_MARGIN_RATIO": "-5"}).max_margin_ratio, 1.00)
chk("④6 intraday 档也 1.00（两档同值，它不是额度）",
    R.RiskLimits.intraday_testnet().max_margin_ratio, 1.00)
chk("④7 intraday 档 + env 收紧同样生效", R.RiskLimits.from_env(
    {"ADATA_RISK_MAX_MARGIN_RATIO": "0.3", "ADATA_RISK_PROFILE": "intraday"}).max_margin_ratio, 0.3)

# ── ⑤ 分母 = 账户净值（risk_equity），不是被 equity_cap 截断的下单基数 ────────────
# 真实权益 5,000、下单基数 4,444（老板 2026-10-28 的 cap）。占用 4,888 + 本笔 111 = 4,999：
#   · 分母取净值 5,000 ⇒ 4,999 ≤ 5,000 ⇒ **放行**（与回测 `pf.equity(marks)` 同公式）
#   · 若错用 4,444 ⇒ 4,444 上限 ⇒ 会拒（本用例就会红）
_CAP = 4_444.0
lim_cap = R.RiskLimits(equity_cap=_CAP)
st_cap = acct(equity=R.sizing_equity(5_000.0, lim_cap), real_equity=5_000.0,
              day_start_equity=5_000.0, margin_used=4_888.0)
d = R.evaluate(intent(notional=222.0, leverage=2.0), st_cap, lim_cap)
chk("⑤1 分母用净值 5,000（不是 cap 4,444）⇒ 4,999 放行", (d.ok, d.code), (True, "OK"))
chk("⑤2 快照记的是净值口径", d.snapshot.get("risk_equity"), 5_000.0)
d = R.evaluate(intent(notional=300.0, leverage=2.0), st_cap, lim_cap)
chk("⑤3 同口径下 5,038 > 5,000 ⇒ 拒（不是永远放行）", d.code, R.R_MARGIN)

# ── ⑥ 默认 None ⇒ fail-closed（Lead 2026-11-03 硬要求）──────────────────────────
# 缺省值必须是 None 且 None 时**拒开仓**；写成 0.0 会让"忘了接线"的调用点得到"占用 0"⇒ 假闸
raw = R.AccountState(equity=10_000.0, gross_notional=0.0, day_start_equity=10_000.0,
                     orders_today=0, allowed_symbols=SYMS)     # 故意不传 margin_used
chk("⑥1 缺省值是 None（不是 0.0）", raw.margin_used, None)
d = R.evaluate(intent(), raw, LIM)
chk("⑥2 未提供占用 ⇒ 拒开仓（R_MARGIN_UNKNOWN）", (d.ok, d.code), (False, R.R_MARGIN_UNKNOWN))
chk("⑥3 减仓单仍然放行（只停开仓，不锁止损）",
    R.evaluate(intent(side="SELL", reduce_only=True, notional=5_000.0), raw, LIM).ok, True)
chk("⑥4 NaN 占用 ⇒ 拒", R.evaluate(intent(), acct(margin_used=float("nan")), LIM).code,
    R.R_MARGIN_UNKNOWN)
chk("⑥5 inf 占用 ⇒ 拒", R.evaluate(intent(), acct(margin_used=float("inf")), LIM).code,
    R.R_MARGIN_UNKNOWN)
chk("⑥6 负占用 ⇒ 拒", R.evaluate(intent(), acct(margin_used=-1.0), LIM).code,
    R.R_MARGIN_UNKNOWN)


class _NavBroken(R.AccountState):
    """净值不可用（交易所读残）的账户读数 —— 必须拒开仓，不是"默认没超"。"""

    @property
    def risk_equity(self) -> float:                            # noqa: D102
        return float("nan")


d = R.evaluate(intent(), _NavBroken(equity=10_000.0, day_start_equity=10_000.0,
                                    orders_today=0, allowed_symbols=SYMS, margin_used=0.0), LIM)
chk("⑥7 净值不可用 ⇒ 拒开仓（R_MARGIN_UNKNOWN）", d.code, R.R_MARGIN_UNKNOWN)

# ── ⑦ RoundGate：占用必须**随单推进**（轮内 N 单各自合法而合计越界 = 事故形态）──────
lim_r = R.RiskLimits()          # 净额 10,000、单笔 2,000
gate = R.RoundGate(limits=lim_r, state=acct(margin_used=8_500.0))
# 每笔 1,000/2 = 500 保证金；8,500 → 9,000 → 9,500 → 10,000（恰好满）→ 10,500 超
codes = [gate.consider(intent(notional=1_000.0)).code for _ in range(4)]
chk("⑦1 轮内推进：前三张放行、第四张 MARGIN", codes,
    ["OK", "OK", "OK", R.R_MARGIN])
chk("⑦2 受理后状态推进到 10,000", round(float(gate.state.margin_used), 6), 10_000.0)
chk("⑦3 拒单不占额度（第 4 张被拒后仍是 10,000）", round(float(gate.state.margin_used), 6), 10_000.0)
# 负例：**不推进**（对同一个冻结快照反复 evaluate）会让 4 张全过 ⇒ 合计越界
frozen = acct(margin_used=8_500.0)
chk("⑦4 负例：冻结快照反复 evaluate 会让 4 张全过（这就是要 RoundGate 的原因）",
    [R.evaluate(intent(notional=1_000.0), frozen, lim_r).ok for _ in range(4)],
    [True, True, True, True])
# 减仓单不推进占用（且不释放额度 —— 宁严勿松）
gate2 = R.RoundGate(limits=lim_r, state=acct(margin_used=9_000.0))
gate2.consider(intent(side="SELL", reduce_only=True, notional=5_000.0))
chk("⑦5 减仓受理后占用不下降（不给未经验证的释放额度）",
    round(float(gate2.state.margin_used), 6), 9_000.0)
# 状态是 None 时**保持 None**，绝不被写成 0
gate3 = R.RoundGate(limits=lim_r, state=R.AccountState(
    equity=10_000.0, day_start_equity=10_000.0, orders_today=0, allowed_symbols=SYMS))
gate3.consider(intent(side="SELL", reduce_only=True, notional=500.0))
chk("⑦6 margin_used=None 时不被写成 0（否则后续单误判占用为 0）", gate3.state.margin_used, None)

# ── ⑧ validate()：不自洽/死锁的配置必须判红 ──────────────────────────────────────
chk("⑧1 缺省 1.00 自洽（空清单）", R.RiskLimits().validate(), [])
chk("⑧2 intraday 档自洽", R.RiskLimits.intraday_testnet().validate(), [])
chk("⑧3 max_margin_ratio=0 ⇒ 判红", any("max_margin_ratio" in m
                                         for m in R.RiskLimits(max_margin_ratio=0.0).validate()), True)
chk("⑧4 max_margin_ratio=inf ⇒ 判红", any("max_margin_ratio" in m
                                           for m in R.RiskLimits(max_margin_ratio=float("inf")).validate()), True)
# 死锁：上限 0.01 ⇒ 一笔打到单笔上限(2000)按最有利杠杆(2)也要 1,000 保证金，
# 而可用额度只有 0.01×10,000 = 100 ⇒ 任何单笔上限的单必然被拒（"单笔上限不可达"）
msgs = R.RiskLimits(max_margin_ratio=0.01).validate()
chk("⑧5 上限 0.01（单笔上限不可达/死锁）⇒ 判红", any("MARGIN" in m or "单笔上限" in m
                                                    for m in msgs), True)
# 反例（不许误红）：收窄单笔上限后 0.5 是自洽的
chk("⑧6 0.5 + 单笔 1,000 ⇒ 自洽（不误红）",
    R.RiskLimits(max_margin_ratio=0.5, max_notional=1_000.0).validate(), [])
# 🔴 上限本身坏掉时，`evaluate()` 必须**拒单**而不是"跳过闸"：
#    把 0 当"关闸"会让本意最严的配置变成最松（方向反了）。
chk("⑧6b 上限=0 ⇒ evaluate 拒开仓（不是跳过闸）",
    R.evaluate(intent(), acct(margin_used=0.0), R.RiskLimits(max_margin_ratio=0.0)).code,
    R.R_MARGIN_UNKNOWN)
chk("⑧6c 上限=inf ⇒ evaluate 拒开仓",
    R.evaluate(intent(), acct(margin_used=0.0),
               R.RiskLimits(max_margin_ratio=float("inf"))).code, R.R_MARGIN_UNKNOWN)
chk("⑧6d 减仓单在上限坏掉时仍放行（只停开仓）",
    R.evaluate(intent(side="SELL", reduce_only=True, notional=500.0), acct(margin_used=0.0),
               R.RiskLimits(max_margin_ratio=0.0)).ok, True)
# 🔴 生产实际配置必须自洽 —— 否则 `load_limits_for_trading()` 启动就 raise ⇒ 全停单
PROD_ENV = {
    "BINANCE_ENV": "testnet", "ADATA_RISK_PROFILE": "intraday",
    "ADATA_RISK_EQUITY_CAP": "4444", "ADATA_RISK_MAX_GROSS": "3.8",
    "ADATA_RISK_MAX_LEVERAGE": "2", "ADATA_RISK_MAX_NOTIONAL": "4444",
    "ADATA_RISK_TOP_N": "30", "ADATA_RISK_DAILY_LOSS_HALT": "0.05",
    "ADATA_RISK_MAX_ORDERS_PER_DAY": "60",
}
lim_prod = R.RiskLimits.from_env(PROD_ENV)
chk("⑧7 生产实配的**保证金**闸自洽（本单引入的闸不许在现网配置下判红）",
    [m for m in lim_prod.validate() if "max_margin_ratio" in m], [])
chk("⑧8 生产配置的保证金上限仍是 1.00（env 没写 ⇒ 取缺省）", lim_prod.max_margin_ratio, 1.00)
# 🔴 ⑧9 **已登记的既有缺陷**（不是本单引入，别当成本单的问题）：
#    生产 `.env` 的 `ADATA_RISK_MAX_GROSS=3.8` > `ADATA_RISK_MAX_LEVERAGE=2`。老板 2026-11-02
#    把 intraday 档默认敞口改成 10.0 + `gross_cap_enforced=False` 之后，`from_env()` 里
#    "env 收紧到可达区间 ⇒ 闸自动恢复生效" 那条规则会把 3.8 重新**打开**，于是 `validate()`
#    报"gross 不可达" ⇒ `load_limits_for_trading()` raise ⇒ **重建镜像后启动即全停单**。
#    （现网容器跑的是 2026-11-01 的旧镜像：其档位默认还是 1.60 ⇒ `min(1.60, 3.8)=1.60`，
#      所以预检 P1 显示"总敞口≤1.6×"，地雷暂时没炸。见交付报告"发现的问题"节。）
#    本条断言今天是**绿**的（= 地雷在）；一旦有人修好（改 .env 或改默认），它会**翻红**，
#    提示把这条登记删掉。它不是判据放宽，是"已知缺陷的可执行提醒"。
chk("⑧9 [已登记·非本单] 生产实配 gross 被判不可达 ⇒ 重建镜像即启动停单",
    any("max_gross_ratio" in m and "不可达" in m for m in lim_prod.validate()), True)

# 端到端复现同一颗地雷：真的把这份 env 灌进 `load_limits_for_trading()`，必须 raise（fail-closed）
import os  # noqa: E402

_saved = {k: os.environ.get(k) for k in PROD_ENV}
os.environ.update(PROD_ENV)
try:
    R.load_limits_for_trading()
    _raised = None
except Exception as e:                                          # noqa: BLE001
    _raised = f"{type(e).__name__}: {e}"
finally:
    for _k, _v in _saved.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
chk("⑧10 端到端：现网 env 下 load_limits_for_trading() 会 raise（部署即停单的实证）",
    bool(_raised and "max_gross_ratio" in _raised), True)
# 反证：把 gross 收回可达区间（1.6）后，同一份 env **不再** raise —— 说明 raise 的原因是
# 那颗地雷，不是本单的保证金闸（换成 1.6 后保证金闸仍在 1.00 且放行）
_ok_env = dict(PROD_ENV, ADATA_RISK_MAX_GROSS="1.6")
lim_ok = R.RiskLimits.from_env(_ok_env)
chk("⑧11 反证：gross 收回 1.6 后自洽（raise 与保证金闸无关）", lim_ok.validate(), [])
chk("⑧12 反证：收紧后保证金闸仍是 1.00", lim_ok.max_margin_ratio, 1.00)
# 现网在跑的 `crypto_magic_r1_b` 峰值占用 30.14% / 满配 ~69% ⇒ 这道闸**不会拒它的单**
chk("⑧9 现网峰值 30.14% 远低于上限 ⇒ 不误伤在跑策略",
    R.evaluate(intent(notional=2_000.0, leverage=2.0),
               acct(equity=4_444.0, real_equity=5_115.72, day_start_equity=5_115.72,
                    margin_used=1_241.14), lim_prod).ok, True)

# ── ⑨ 快照留痕（台账可复算）────────────────────────────────────────────────────
d = R.evaluate(intent(notional=2_000.0, leverage=2.0), acct(margin_used=9_500.0), LIM)
chk("⑨1 快照带占用读数", d.snapshot.get("margin_used"), 9_500.0)
chk("⑨2 快照带现值比（9,500/10,000）", d.snapshot.get("margin_ratio"), 0.95)
chk("⑨3 快照带限额值", d.snapshot["limits"]["max_margin_ratio"], 1.00)
chk("⑨4 占用为 None 时快照不补 0（保持 None）",
    R.evaluate(intent(), R.AccountState(equity=10_000.0, day_start_equity=10_000.0,
                                        orders_today=0, allowed_symbols=SYMS), LIM)
    .snapshot.get("margin_ratio"), None)

print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(1 if _fail else 0)
