# -*- coding: utf-8 -*-
r"""
加密市场规则口径 oracle + Rust 金标生成器（2026-10-02，加密支持 阶段 3）
=======================================================================
落实项目铁律「**口径在 Python，实现在 Rust，验证在 Python**」：

  ① 本脚本 = Python 侧 **独立实现**（不 import 任何 Rust 产物）；
  ② 它生成金标 `crates\sim_core\tests\crypto_golden.json`；
  ③ `crates\sim_core\src\crypto.rs` 的单测 `golden_matches_python_oracle`
     用 `include_str!` 读该金标**逐例断言** —— Rust 侧改一个系数就会红。

口径来源（与 Rust 实现同源，但由本脚本从参考实现的**源码**重写一遍）：
`D:\Vibe trading\Vibe-Trading`（只读）：
  - `agent\backtest\engines\crypto.py:111-142`   市场规则四方法
  - `agent\backtest\engines\_market_hooks.py:352-507`  档位表 / 资金费 / 强平
  - `agent\backtest\perpetual_risk.py:181-191`   档位维持保证金（含累计扣减）
并复算其测试锚点（`agent\tests\test_crypto_engine.py` 等的期望值）。

用法：
    python 加密口径对拍.py                 # 生成金标并自检锚点
    python 加密口径对拍.py --check         # 只自检（不写金标）
    python 加密口径对拍.py --json          # 机器接口：末尾输出 envelope schema=1
"""
from __future__ import annotations

import sys
import json
import math
import random
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from _cli import guard_argv                                            # noqa: E402

_KNOWN_FLAGS = ("--check", "--json", "--help")
CMD = "加密口径对拍"

ROOT = Path(r"E:\A-data")
GOLDEN = ROOT / "crates" / "sim_core" / "tests" / "crypto_golden.json"

# ---------------------------------------------------------------- Python 侧独立实现
# ⚠️ 刻意**重新推导**而不是"照着 Rust 抄"：两边的共同上游只有参考实现的源码。

FUNDING_HOURS = (0, 8, 16)
FUNDING_INTERVAL_HOURS = 8.0
BARS_PER_YEAR = 365
SIZE_DECIMALS = 6

#: 维持保证金档位表（简化轨）：`(名义额上限 USD, 维持保证金率)`。
#:
#: 🔴 **2026-10-23 换表**（与 Rust `crates\sim_core\src\crypto.rs::TIER_TABLE` **必须逐项相等**）：
#: 原表是参考实现的"OKX 简化表"，而我们在**币安**交易 —— 实测 BTCUSDT 档1 上限
#: OKX 存档 816,494 vs 币安真值 **50,000**（16 倍），DOGE 差 48 倍、XRP 差 66 倍
#: ⇒ 中大规模仓位被判进错误低档（低 MMR）⇒ 强平价偏乐观。
#: 现表 = 币安 BTCUSDT 实测 10 档（`GET /fapi/v1/leverageBracket`，2026-10-23）。
#: 老板当日表态「改缺省值」⇒ 经批准的改口径。逐标的真值优先走引擎 `--maint-tiers`。
TIER_TABLE = (
    (50_000.0, 0.004),
    (250_000.0, 0.005),
    (3_000_000.0, 0.010),
    (20_000_000.0, 0.025),
    (40_000_000.0, 0.050),
    (100_000_000.0, 0.100),
    (120_000_000.0, 0.125),
    (200_000_000.0, 0.150),
    (300_000_000.0, 0.250),
    (500_000_000.0, 0.500),
)


def round_size(raw: float) -> float:
    """对齐参考实现 round(max(raw, 0.0), 6)。"""
    return round(max(raw, 0.0), SIZE_DECIMALS)


def commission(size: float, price: float, is_open: bool, taker: float, maker: float) -> float:
    return size * price * (taker if is_open else maker)


def apply_slippage(price: float, direction: int, slippage: float) -> float:
    return price * (1.0 + direction * slippage)


def margin(size: float, price: float, leverage: float) -> float:
    return 0.0 if leverage <= 0.0 else size * price / leverage


def funding_settlements(span: float | None, hour: int, dedup_hit: bool) -> int:
    """⚠️ 与本项目 Rust 实现一致、与参考实现**有意分歧**的一处：

    参考实现的 `else` 分支（每日兜底）对"跨度已知但没命中槽位"的 bar 也会收一次，
    导致 4H bar 一天收 6 次（真实 3 次）。本项目把兜底限定为"跨度未知"。
    """
    if dedup_hit:
        return 0
    if span is None:
        return 1
    if span >= FUNDING_INTERVAL_HOURS:
        return max(1, int(span // FUNDING_INTERVAL_HOURS))
    return 1 if hour in FUNDING_HOURS else 0


def funding_fee(size: float, mark: float, rate: float, direction: int, n: int) -> float:
    return size * mark * rate * direction * n


def annualize_funding(rate_8h: float) -> float:
    return 24.0 / FUNDING_INTERVAL_HOURS * BARS_PER_YEAR * rate_8h


def maintenance_rate(notional: float) -> float:
    for cap, rate in TIER_TABLE:
        if notional <= cap:
            return rate
    return TIER_TABLE[-1][1]


def maintenance_margin_tiered(notional: float, tiers: list) -> float | None:
    """返回 None 表示"超末档"（两侧都 fail closed）。"""
    for t in tiers:
        if notional <= t["notional_cap"]:
            return notional * t["maintenance_rate"] - t["cumulative_maintenance_amount"]
    return None


def liquidation_mark(high, low, close, entry: float, direction: int) -> float:
    primary = high if direction < 0 else low
    for v in (primary, close):
        if v is not None and math.isfinite(v):
            return float(v)
    return float(entry)


def liquidation_price(entry: float, direction: int, leverage: float, mmr: float) -> float:
    if leverage <= 0.0:
        return entry
    inv = 1.0 / leverage
    return entry * (1.0 - inv + mmr) if direction >= 0 else entry * (1.0 + inv - mmr)


def liquidation_price_exact(entry: float, direction: int, leverage: float, mmr: float) -> float:
    if leverage <= 0.0:
        return entry
    inv = 1.0 / leverage
    if direction >= 0:
        d = 1.0 - mmr
        return math.nan if d <= 0 else entry * (1.0 - inv) / d
    return entry * (1.0 + inv) / (1.0 + mmr)


def check_liquidation(size: float, entry: float, direction: int, leverage: float,
                      mark: float) -> bool:
    if size <= 0.0 or (leverage <= 1.0 and direction > 0):
        return False
    m = margin(size, entry, leverage)
    unrealized = direction * size * (mark - entry)
    notional = size * mark
    return m + unrealized <= notional * maintenance_rate(notional)


# ---------------------------------------------------------------- 参考实现的测试锚点
# 这些是 D:\Vibe trading\Vibe-Trading\agent\tests\ 里的**逐例期望值**，
# Python 侧先复算一遍：算不出来就说明对参考实现的理解有偏差，不该往下走。

def check_anchors() -> list:
    fails = []

    def eq(name, got, want, eps=1e-9):
        if isinstance(want, float):
            ok = abs(got - want) <= eps
        else:
            ok = got == want
        if not ok:
            fails.append(f"{name}: 得 {got} 期望 {want}")

    # test_crypto_engine：maker=0.0002 taker=0.0005（**显式传参**，测的是函数行为，
    # 与缺省常量无关 ⇒ 2026-10-23 改 TAKER_RATE 缺省后这三条期望值不变）
    eq("开仓 taker 1×60000", commission(1.0, 60_000.0, True, 0.0005, 0.0002), 30.0)
    eq("平仓 maker 1×60000", commission(1.0, 60_000.0, False, 0.0005, 0.0002), 12.0)
    eq("滑点 0.001 买", apply_slippage(60_000.0, 1, 0.001), 60_060.0)
    eq("滑点 0.001 卖", apply_slippage(60_000.0, -1, 0.001), 59_940.0)
    eq("资金费单次", funding_fee(1.0, 60_000.0, 0.0001, 1, 1), 6.0)
    eq("资金费日线一天 3 次", funding_fee(1.0, 60_000.0, 0.0001, 1, 3), 18.0)
    eq("资金费三日", funding_fee(1.0, 60_000.0, 0.0001, 1, 3) * 3, 54.0)
    # 档位边界（2026-10-23 换表后：100k 落在 BTC 档2 的 250k 区间 ⇒ 0.005；
    # 100,001 同理仍是 0.005 —— 边界点变成 50k/250k/3M/20M…）
    eq("档位边界 50000（币安档1 上沿）", maintenance_rate(50_000.0), 0.004)
    eq("档位边界 50001", maintenance_rate(50_001.0), 0.005)
    eq("档位边界 250000（币安档2 上沿）", maintenance_rate(250_000.0), 0.005)
    eq("档位边界 250001", maintenance_rate(250_001.0), 0.010)
    # test_market_hooks_liquidation
    eq("1x 多头跌 50% 不清算", check_liquidation(1.0, 100.0, 1, 1.0, 50.0), False)
    eq("1x 空头 100→200 清算", check_liquidation(1.0, 100.0, -1, 1.0, 200.0), True)
    # test_perpetual_risk：档位 notional_cap=50000→0.004、下一档 0.005/累计 50.0
    tiers = [
        {"notional_cap": 50_000.0, "maintenance_rate": 0.004,
         "cumulative_maintenance_amount": 0.0},
        {"notional_cap": 1_000_000.0, "maintenance_rate": 0.005,
         "cumulative_maintenance_amount": 50.0},
    ]
    eq("维持保证金 1@50000", maintenance_margin_tiered(50_000.0, tiers), 200.0)
    eq("跨档减累计", maintenance_margin_tiered(50_001.0, tiers), 50_001.0 * 0.005 - 50.0)
    eq("超末档 → None", maintenance_margin_tiered(2_000_000.0, tiers), None)
    # 资金费结算次数（含参考实现修过的"日线只收 1/3"）
    eq("1D = 3 次", funding_settlements(24.0, 0, False), 3)
    eq("1W = 21 次", funding_settlements(168.0, 0, False), 21)
    eq("4H 一天 3 次", sum(funding_settlements(4.0, h, False) for h in (0, 4, 8, 12, 16, 20)), 3)
    eq("年化 ×3×365", annualize_funding(0.0001), 0.1095)
    return fails


# ---------------------------------------------------------------- 金标用例网格

def build_cases() -> list:
    cases: list = []

    def add(kind, args, want):
        cases.append({"kind": kind, "args": args, "want": want})

    # --- round_size ---
    for v in (-5.0, 0.0, 1e-9, 0.1234565, 1.23456789, 12345.6789012):
        add("round_size", [v], round_size(v))

    # --- commission（含严格模式：一律 taker）---
    for size, price, is_open in ((1.0, 60_000.0, True), (1.0, 60_000.0, False),
                                 (0.5, 2_710.71, True), (12.345, 84_869.8, False)):
        add("commission", [size, price, is_open, 0.0005, 0.0002],
            commission(size, price, is_open, 0.0005, 0.0002))

    # --- apply_slippage ---
    for price, d in ((60_000.0, 1), (60_000.0, -1), (2_710.71, 1), (0.0001, -1)):
        add("apply_slippage", [price, d, 0.0005], apply_slippage(price, d, 0.0005))

    # --- margin ---
    for size, price, lev in ((1.0, 60_000.0, 10.0), (1.0, 60_000.0, 1.0),
                             (0.25, 2_710.71, 20.0), (1.0, 60_000.0, 0.0)):
        add("margin", [size, price, lev], margin(size, price, lev))

    # --- funding_settlements（含 None span 与去重）---
    for span, hour, dup in ((None, 3, False), (None, 3, True), (1 / 60, 0, False),
                            (1 / 60, 8, False), (1 / 60, 7, False), (1.0, 16, False),
                            (4.0, 0, False), (4.0, 4, False), (8.0, 3, False),
                            (24.0, 0, False), (168.0, 0, False), (744.0, 0, False)):
        add("funding_settlements", [span, hour, dup],
            funding_settlements(span, hour, dup))

    # --- funding_fee ---
    for size, mark, rate, d, n in ((1.0, 60_000.0, 0.0001, 1, 1),
                                   (1.0, 60_000.0, 0.0001, -1, 1),
                                   (2.5, 2_710.71, 0.0002693, 1, 3),
                                   (0.001, 84_869.8, -0.0005, -1, 2)):
        add("funding_fee", [size, mark, rate, d, n], funding_fee(size, mark, rate, d, n))

    # --- annualize_funding ---
    for r in (-0.0005, -1.45e-05, 0.0, 0.0001, 0.0005, 0.003):
        add("annualize_funding", [r], annualize_funding(r))

    # --- maintenance_rate ---
    for n in (0.0, 99_999.0, 100_000.0, 100_001.0, 500_000.0, 500_001.0,
              1_000_000.0, 1_000_001.0, 5_000_000.0, 5_000_001.0,
              10_000_000.0, 10_000_001.0, 1e12):
        add("maintenance_rate", [n], maintenance_rate(n))

    # --- maintenance_margin_tiered ---
    tiers = [
        {"notional_cap": 50_000.0, "maintenance_rate": 0.004,
         "cumulative_maintenance_amount": 0.0},
        {"notional_cap": 1_000_000.0, "maintenance_rate": 0.005,
         "cumulative_maintenance_amount": 50.0},
    ]
    for n in (0.0, 50_000.0, 50_001.0, 999_999.0, 1_000_000.0, 1_000_001.0):
        add("maintenance_margin_tiered", [n, tiers], maintenance_margin_tiered(n, tiers))

    # --- liquidation_mark ---
    for hi, lo, cl, e, d in ((110.0, 90.0, 100.0, 100.0, 1),
                             (110.0, 90.0, 100.0, 100.0, -1),
                             (None, None, 100.0, 50.0, 1),
                             (None, None, None, 50.0, 1),
                             (float("nan"), 90.0, 100.0, 100.0, 1)):
        add("liquidation_mark", [hi, lo, cl, e, d], liquidation_mark(hi, lo, cl, e, d))

    # --- liquidation_price / _exact ---
    for e, d, lev, mmr in ((60_000.0, 1, 10.0, 0.004), (60_000.0, -1, 10.0, 0.004),
                           (100.0, 1, 1.0, 0.004), (100.0, -1, 1.0, 0.004),
                           (60_000.0, 1, 0.0, 0.004), (2_710.71, 1, 20.0, 0.006)):
        add("liquidation_price", [e, d, lev, mmr], liquidation_price(e, d, lev, mmr))
        add("liquidation_price_exact", [e, d, lev, mmr],
            liquidation_price_exact(e, d, lev, mmr))

    # --- check_liquidation：随机网格（种固定，可复现）---
    rng = random.Random(20261002)
    for _ in range(400):
        e = rng.uniform(1.0, 100_000.0)
        d = rng.choice((1, -1))
        lev = rng.choice((1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0))
        mark = e * rng.uniform(0.2, 2.0)
        size = rng.choice((0.0, 1e-06, 0.5, 1.0, 12.345))
        add("check_liquidation", [size, e, d, lev, mark],
            check_liquidation(size, e, d, lev, mark))
    return cases


def _finite_only(x):
    """把非有限浮点递归换成 `None`（JSON 里表达为 `null`）。

    为什么必须做：Python 的 `json.dumps` 默认会把 NaN/Infinity 写成裸的
    `NaN` / `Infinity` —— 那是**非法 JSON**，Rust 侧 `serde_json` 直接解析失败
    （2026-10-02 实测：金标第 612 行 `"args": [NaN, ...]` 把对拍测试挡在门外）。
    语义上也对：`liquidation_mark` 的"high 是 NaN"与"high 缺失"是同一件事。
    """
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _finite_only(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_finite_only(v) for v in x]
    return x


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("加密口径对拍")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    as_json = "--json" in argv
    check_only = "--check" in argv

    fails = check_anchors()
    cases = build_cases()

    # 金标必须能表达成**合法 JSON**：非有限浮点一律 null（两侧都按"无解/缺失"处理）
    for c in cases:
        c["args"] = _finite_only(c["args"])
        c["want"] = _finite_only(c["want"])

    if not check_only:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": 1,
            "generator": "scripts/v2/质检/加密口径对拍.py",
            "reference": "D:/Vibe trading/Vibe-Trading (Python 打样实现)",
            "note": "Rust 侧 include_str! 本文件逐例断言；改系数必红",
            "count": len(cases),
            "cases": cases,
        }
        # allow_nan=False：万一还有非有限值漏网 → **当场抛错**，绝不写出坏金标
        # （坏金标比没金标更糟：它会让对拍测试以"解析失败"红，却看不出是哪条口径错）
        GOLDEN.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
            encoding="utf-8",
        )

    msg = (f"锚点自检 {'PASS' if not fails else 'FAIL'}；金标用例 {len(cases)} 条"
           f"{'（已写入 ' + str(GOLDEN) + '）' if not check_only else '（--check，未写）'}")
    print(msg, file=sys.stderr)
    for f in fails:
        print("  ✗ " + f, file=sys.stderr)

    if as_json:
        env = {"schema": 1, "ok": not fails, "command": CMD}
        env["data" if not fails else "error"] = (
            {"cases": len(cases), "golden": str(GOLDEN), "written": not check_only}
            if not fails else {"code": "rejected", "message": "; ".join(fails)[:400]}
        )
        print(json.dumps(env, default=str), flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
