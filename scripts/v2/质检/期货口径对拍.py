# -*- coding: utf-8 -*-
r"""期货口径 oracle + Rust 金标生成器（2026-10-13，期货域 阶段 2）。

落实项目铁律「**口径在 Python，实现在 Rust，验证在 Python**」：

  ① 本脚本 = Python 侧**独立实现**（不 import 任何 Rust 产物、不读 Rust 源码）；
  ② 它生成金标 `crates\sim_core\tests\fut_golden.json`；
  ③ `crates\sim_core\src\fut.rs` 的单测 `golden_matches_python_oracle` 用 `include_str!`
     读该金标**逐例断言** —— Rust 侧改一个系数就会红。

## 口径来源（**不是从 Rust 抄的**，逐条来自交易所规则 + 实测锚点）

证据：`工作区\期货域_20261013\_probe\C_交易所规则与静态参数.md`（子代理 C 用交易所官方参数文件核实）
与 `E_开工细节\`（本机实测）：

| 规则 | 形式 | 实测锚点（本脚本 `--check` 会断言） |
|:--|:--|:--|
| 名义 | `价 × 乘数 × 手数` | rb2701：3095 × 10 = 30,950 |
| 保证金 | `名义 × 保证金率` | rb2701：30,950 × 7% = **2,166 元** |
| 手续费 | 按手（元/手）或按成交额（**万分之几**） | 甲醇 3257 × 10 = 32,570 名义，「万分之1」⇒ **3.257 元** |
| 平今 | 独立档位；**缺档**时要显式标记近似 | PTA 平今 **0**；上期所**缺档** |
| 盈亏 | `(mark - entry) × 乘数 × 手数 × 方向` | 螺纹 3000→3100 多 1 手 = **+1,000 元** |
| 滑点 | **tick 的整数倍**（不是比例） | 螺纹 tick=1：买 2 跳 = +2 元 |
| 强平 | 权益 **<** 持仓保证金（严格小于） | 2000/2000 不算强平 |

用法：
    python 期货口径对拍.py            # 生成金标 + 自检锚点
    python 期货口径对拍.py --check    # **只**离线核对：内存重算 vs 盘上金标（不写盘）
    python 期货口径对拍.py --json     # 机器接口：末尾输出 envelope schema=1
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(r"E:\A-data")
GOLDEN = ROOT / "crates" / "sim_core" / "tests" / "fut_golden.json"
_KNOWN_FLAGS = ("--check", "--json", "--help")
CMD = "期货口径对拍"

# stdout/stderr 强制 UTF-8（Windows 管道默认 GBK ⇒ 打 ✓/✗ 直接 UnicodeEncodeError，
# 结果是"判据崩了"而不是"判据红了"；门禁 2026-10-02 踩过同一个坑）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

# ---------------------------------------------------------------- Python 侧独立实现
# ⚠️ 刻意**重新推导**而不是"照着 Rust 抄"：两侧的共同上游只有上面的口径表。

BY_LOT = "by_lot"
BY_AMOUNT = "by_amount"


def notional(price: float, lots: int, multiplier: float) -> float:
    return price * multiplier * max(int(lots), 0)


def margin_required(price: float, lots: int, spec: dict) -> float:
    return notional(price, lots, spec["multiplier"]) * spec["margin_rate"]


def fee_amount(rate: float, price: float, lots: int, spec: dict) -> float:
    """费率单位由 `fee_mode` 决定：元/手 或 **成交额万分之几**。"""
    if spec["fee_mode"] == BY_LOT:
        return rate * max(int(lots), 0)
    if spec["fee_mode"] == BY_AMOUNT:
        return rate * 1e-4 * notional(price, lots, spec["multiplier"])
    raise ValueError(f"未知 fee_mode：{spec['fee_mode']!r}")


def open_fee(price: float, lots: int, spec: dict) -> float:
    return fee_amount(spec["fee_open"], price, lots, spec)


def close_fee(price: float, lots: int, spec: dict, is_today: bool) -> tuple:
    """返回 `(金额, 是否近似)`；平今缺档 ⇒ 退回平昨档并标 `approx=True`。"""
    if is_today:
        r = spec.get("fee_close_today")
        if r is None:
            return fee_amount(spec["fee_close"], price, lots, spec), True
        return fee_amount(r, price, lots, spec), False
    return fee_amount(spec["fee_close"], price, lots, spec), False


def unrealized(entry: float, mark: float, lots: int, direction: int, multiplier: float) -> float:
    d = 1 if direction > 0 else (-1 if direction < 0 else 0)
    return (mark - entry) * multiplier * max(int(lots), 0) * d


def slippage(price: float, direction: int, ticks: float, tick: float) -> float:
    d = 1 if direction > 0 else (-1 if direction < 0 else 0)
    return price + d * ticks * tick


def margin_call(equity: float, required: float) -> bool:
    return equity < required


def close_today(open_day: str, cur_day: str) -> bool:
    return open_day == cur_day


def round_lots(raw: float) -> int:
    if raw is None or raw != raw or raw <= 0:
        return 0
    return int(raw // 1)


def max_lots_by_margin(cash: float, price: float, spec: dict) -> int:
    one = margin_required(price, 1, spec)
    return 0 if one <= 0 else round_lots(cash / one)


# ---------------------------------------------------------------- 规格集

def _spec(mult, tick, mrate, fo, fc, fct, mode) -> dict:
    return {"multiplier": mult, "price_tick": tick, "margin_rate": mrate,
            "fee_open": fo, "fee_close": fc, "fee_close_today": fct, "fee_mode": mode}


#: **交易所核实过**的 7 个品种（来源见模块头；抓取日 2026-10-13）+ 3 个边界构造
SPECS: dict[str, dict] = {
    "MA": _spec(10, 1, 0.07, 1.0, 1.0, 1.0, BY_AMOUNT),      # 郑商所甲醇（比例值）
    "TA": _spec(5, 2, 0.07, 3.0, 3.0, 0.0, BY_LOT),          # PTA（平今 0）
    "FG": _spec(20, 1, 0.09, 2.0, 2.0, 2.0, BY_LOT),         # 玻璃
    "SA": _spec(20, 1, 0.08, 1.0, 1.0, 1.0, BY_AMOUNT),      # 纯碱（比例值）
    "C": _spec(10, 1, 0.07, 1.2, 1.2, 1.2, BY_LOT),          # 玉米（大商所）
    "M": _spec(10, 1, 0.07, 1.5, 1.5, 1.5, BY_LOT),          # 豆粕
    "RB": _spec(10, 1, 0.07, 1.0, 1.0, None, BY_AMOUNT),     # 螺纹（**上期所平今缺档**）
    # 边界构造（不是真实品种，但参数形状合法，用来把分支走全）
    "ZERO_FEE": _spec(1, 0.01, 0.05, 0.0, 0.0, 0.0, BY_LOT),
    "BIG": _spec(1000.0, 0.2, 0.12, 0.01, 0.01, 0.01, BY_AMOUNT),
    "SMALL": _spec(0.5, 0.005, 0.20, 5.0, 5.0, 20.0, BY_LOT),
}

PRICES = {
    "MA": [2300.0, 3257.0, 4000.0],
    "TA": [4800.0, 6592.0, 8000.0],
    "FG": [859.0, 1100.0, 2500.0],
    "SA": [975.0, 1300.0, 2000.0],
    "C": [2213.0, 2400.0, 3000.0],
    "M": [3100.0, 3373.0, 4000.0],
    "RB": [3085.0, 3095.0, 3900.0],
    "ZERO_FEE": [1.0, 100.0, 12345.67],
    "BIG": [0.5, 110770.0, 907.78],
    "SMALL": [0.5, 12.34, 99.99],
}
LOTS = (1, 2, 3, 7, 25)


def build_cases() -> list:
    cases: list = []
    for name, spec in SPECS.items():
        for p in PRICES[name]:
            for n in LOTS:
                cases.append({"kind": "notional", "spec": spec, "args": [p, n, spec["multiplier"]],
                              "want": notional(p, n, spec["multiplier"])})
                cases.append({"kind": "margin", "spec": spec, "args": [p, n],
                              "want": margin_required(p, n, spec)})
                cases.append({"kind": "open_fee", "spec": spec, "args": [p, n],
                              "want": open_fee(p, n, spec)})
                cases.append({"kind": "fee", "spec": spec,
                              "args": [spec["fee_open"], p, n],
                              "want": fee_amount(spec["fee_open"], p, n, spec)})
                amt, approx = close_fee(p, n, spec, True)
                cases.append({"kind": "close_fee", "spec": spec, "args": [p, n, True],
                              "want": {"amount": amt, "approx": approx}})
                amt, approx = close_fee(p, n, spec, False)
                cases.append({"kind": "close_fee", "spec": spec, "args": [p, n, False],
                              "want": {"amount": amt, "approx": approx}})
                for d in (1, -1):
                    e = p * 0.98
                    cases.append({"kind": "unrealized", "spec": spec, "args": [e, p, n, d, spec["multiplier"]],
                                  "want": unrealized(e, p, n, d, spec["multiplier"])})
            cases.append({"kind": "max_lots_by_margin", "spec": spec, "args": [50_000.0, p],
                          "want": max_lots_by_margin(50_000.0, p, spec)})
    # 非 spec 类
    for p, d, t, tick in ((3095.0, 1, 0.5, 1.0), (3095.0, -1, 1, 1.0), (3095.0, 0, 3, 1.0),
                          (0.5, 1, 2, 0.005), (110770.0, -1, 5, 10.0)):
        cases.append({"kind": "slippage", "args": [p, d, t, tick], "want": slippage(p, d, t, tick)})
    for eq, req in ((1999.0, 2000.0), (2000.0, 2000.0), (2000.01, 2000.0), (0.0, 0.0), (-5.0, 100.0)):
        cases.append({"kind": "margin_call", "args": [eq, req], "want": margin_call(eq, req)})
    for a, b in (("20261009", "20261009"), ("20261008", "20261009"), ("20260930", "20261008")):
        cases.append({"kind": "close_today", "args": [a, b], "want": close_today(a, b)})
    for raw in (0.0, 0.4, 0.999, 1.0, 1.5, 2.999, 25.0, -3.0):
        cases.append({"kind": "round_lots", "args": [raw], "want": round_lots(raw)})
    # 固定种子随机（复现性：同种子 ⇒ 同金标，便于 git diff 审阅）
    rng = random.Random(20261013)
    for _ in range(60):
        spec = SPECS[rng.choice(list(SPECS))]
        p = round(rng.uniform(100.0, 100_000.0), 2)
        n = rng.randint(1, 50)
        d = rng.choice((1, -1))
        e = round(p * rng.uniform(0.9, 1.1), 2)
        cases.append({"kind": "unrealized", "spec": spec, "args": [e, p, n, d, spec["multiplier"]],
                      "want": unrealized(e, p, n, d, spec["multiplier"])})
        cases.append({"kind": "margin", "spec": spec, "args": [p, n],
                      "want": margin_required(p, n, spec)})
        cases.append({"kind": "fee", "spec": spec, "args": [spec["fee_close"], p, n],
                      "want": fee_amount(spec["fee_close"], p, n, spec)})
    return cases


# ---------------------------------------------------------------- 锚点自检（外部证据）

def anchors() -> list:
    """**独立于两侧实现**的锚点：来自交易所官方参数 + 子代理 C 的验算。

    这些数不是"我们算出来的"，是**外部核实过**的 —— 两侧都错才会同时错。
    """
    out = []
    out.append(("rb2701 保证金 = 结算价 3095 × 10 × 7% = 2166.5 元（官方验算稿写 2166 是**取整**）",
                abs(margin_required(3095.0, 1, SPECS["RB"]) - 2166.5) < 1e-9))
    out.append(("rb2701 名义 = 3095 × 10 = 30950",
                abs(notional(3095.0, 1, 10) - 30950.0) < 1e-9))
    out.append(("甲醇「万分之1」@3257 ⇒ 3.257 元/手",
                abs(open_fee(3257.0, 1, SPECS["MA"]) - 3.257) < 1e-9))
    out.append(("玻璃 2 元/手 × 3 手 = 6 元",
                abs(open_fee(859.0, 3, SPECS["FG"]) - 6.0) < 1e-9))
    out.append(("PTA 平今 = 0（不近似）", close_fee(6592.0, 2, SPECS["TA"], True) == (0.0, False)))
    out.append(("上期所平今**缺档** ⇒ 退回平昨且 approx=True",
                close_fee(3095.0, 1, SPECS["RB"], True)[1] is True))
    out.append(("螺纹 3000→3100 多 1 手 = +1000 元",
                abs(unrealized(3000.0, 3100.0, 1, 1, 10.0) - 1000.0) < 1e-9))
    out.append(("强平是严格小于（2000/2000 不算）", margin_call(2000.0, 2000.0) is False))
    return out


def main(argv: list) -> int:
    json_mode = "--json" in argv
    for a in argv:
        if a.startswith("--") and a not in _KNOWN_FLAGS:
            print(f"bad_args: 未知参数 {a}", file=sys.stderr)
            return 2
    if "--help" in argv:
        print(__doc__)
        return 0

    for name, ok in anchors():
        print(f"  {'✓' if ok else '✗'} 锚点：{name}")
    bad = [n for n, ok in anchors() if not ok]
    cases = build_cases()
    print(f"  生成用例 {len(cases)} 例（{len(SPECS)} 个规格）")

    if "--check" in argv:
        if not GOLDEN.exists():
            print(f"✗ 金标不存在：{GOLDEN}（先跑一次不带 --check 的本脚本）")
            return 1
        disk = json.loads(GOLDEN.read_text(encoding="utf-8"))
        same = disk.get("cases") == cases
        print(f"  {'✓' if same else '✗'} 盘上金标与内存重算{'一致' if same else '**不一致**（金标被手改过或过期）'}")
        if not same and disk.get("cases"):
            for i, (a, b) in enumerate(zip(disk["cases"], cases)):
                if a != b:
                    print(f"    首个不同 #{i}：盘上={json.dumps(a, ensure_ascii=False)[:140]}")
                    print(f"                重算={json.dumps(b, ensure_ascii=False)[:140]}")
                    break
        ok = not bad and same
        if json_mode:
            print(json.dumps({"schema": 1, "ok": ok, "command": CMD,
                              "data": {"cases": len(cases), "anchors_ok": not bad,
                                       "golden_matches": same}}, ensure_ascii=False))
        print(f"结论 {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1

    payload = {"schema": 1, "command": CMD, "generated_by": "scripts/v2/质检/期货口径对拍.py",
               "specs": SPECS, "cases": cases}
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    tmp = GOLDEN.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(GOLDEN)
    print(f"  已写金标：{GOLDEN}（{len(cases)} 例）")
    ok = not bad
    if json_mode:
        print(json.dumps({"schema": 1, "ok": ok, "command": CMD,
                          "data": {"cases": len(cases), "golden": str(GOLDEN)}},
                         ensure_ascii=False))
    print(f"结论 {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
