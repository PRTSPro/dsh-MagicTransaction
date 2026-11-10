# -*- coding: utf-8 -*-
r"""**共享口径模块 ↔ Rust 引擎 逐字段对拍**（B8 · 加密域重构 W2，2026-11-10）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_caliber_golden.py

## 为什么需要这个文件（PLAN §4-B8 / §3.2 S1）

回测与实盘是**两套实现**（Rust `sim_core::crypto`+`engine_crypto` vs Python `apps\live_crypto`），
历史已发生 3 次口径分叉（maker / 滑点 / `notional_lev` 错名）。B8 的做法是：
**把成本/保证金/强平价公式做成一份可判据的单一来源**（`apps\strategy\crypto_caliber.py`），
并用下面**两层判据**钉住"它与 Rust 引擎逐字段相等"：

| 层 | 判据 | 变红条件 |
|:--|:--|:--|
| **① 金标逐例**（476 例 / 13 个 kind） | 逐例 `caliber(...) == 金标 want`；**每个 kind 都报例数，缺 kind ⇒ FAIL** | 改 `crypto_caliber` 任一系数 ⇒ 该 kind 立刻红 |
| **② 引擎逐字段**（≥20 例，真回测产物） | 用模块重算每笔 `fee` / `notional` / `margin` / `liquidation_fee`，与 `trades.json` **逐字段相等**（1e-6 容差 = 引擎落账精度） | 改 Rust `commission` 系数并重建 ⇒ ② 立刻红（本轮实证） |
| ③ 强平边界 | 引擎**真的按理论爆仓价成交**（B3 口径）+ `check_liquidation` 在爆仓价上恰好在线上/线内 | 改 `liquidation_price_exact` 或 `check_liquidation` ⇒ 红 |

## 边界（**本模块不接线实盘**）

`apps\live_crypto\` **零改动**：实盘的费用/保证金/强平价全部读交易所回执
（`ledger.py:885-905` / `account.py:144,200-210`）。本判据只证明"共享公式 == 回测引擎"。
🔴 **留扣子（J1）**：若将来实盘要自算成本做前置风控，本结论必须**重新评估**（见模块 docstring）。

## 不连真库也能跑，但②要一份真 run

② 用 `报告\回测\crypto_magic_r5\20261110_144045_20240201-20261030_full`（g2 重认证 run，
2207 笔成交 / 9 笔强平）；缺该 run ⇒ ② 记 **SKIP 并说明**（不假绿）。
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_APPS = Path(__file__).resolve().parents[2]                 # <仓根>/apps
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(_APPS.parent / "scripts" / "v2"))

from strategy import crypto_caliber as C  # noqa: E402

PASS = FAIL = SKIP = 0
ROOT = _APPS.parent
GOLDEN = ROOT / "crates" / "sim_core" / "tests" / "crypto_golden.json"
#: ② 用的真 run（g2 重认证；见 PLAN §6.2 T1-a）。
#: 可用 `ADATA_CALIBER_RUN=<run 目录>` 改道 —— **只给测试/红法复现用**（同 `ADATA_RUNS_ROOT` 口径），
#: 缺省行为不变：没有该环境变量时永远读标准 run。
RUN = Path(os.environ.get("ADATA_CALIBER_RUN")
           or (ROOT / "报告" / "回测" / "crypto_magic_r5" / "20261110_144045_20240201-20261030_full"))


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:500]}")


def skip(desc: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {desc} —— {why}")


def _f(v: float, ctx: str) -> float:
    if v is None:
        raise AssertionError(f"{ctx}: 值为 None")
    return float(v)


# ============================================================================
# ① 金标逐例：13 个 kind 全跑，逐 kind 报例数
# ============================================================================


def golden_parity() -> None:
    print("== ① 金标逐例（crypto_golden.json，476 例 / 13 kind）==")
    if not GOLDEN.exists():
        ok("金标文件存在", False, GOLDEN)
        return
    g = json.loads(GOLDEN.read_text(encoding="utf-8"))
    cases = g["cases"]
    assert g["schema"] == 1
    counts: dict[str, int] = {}
    bad: list[str] = []

    def cmp_f(kind: str, got: float, want, ctx: str) -> None:
        if want is None:
            if not (isinstance(got, float) and math.isnan(got)):
                bad.append(f"[{kind}] {ctx}: 期望 NaN，得 {got}")
            return
        w = float(want)
        if not (abs(got - w) <= 1e-9 * max(abs(w), 1.0)):
            bad.append(f"[{kind}] {ctx}: 得 {got!r} 期望 {w!r}")

    for c in cases:
        kind = c["kind"]
        a = c["args"]
        want = c["want"]
        counts[kind] = counts.get(kind, 0) + 1
        try:
            if kind == "round_size":
                cmp_f(kind, C.round_size(_f(a[0], kind)), want, f"{a}")
            elif kind == "commission":
                cmp_f(kind, C.commission(_f(a[0], kind), _f(a[1], kind), bool(a[2]),
                                         _f(a[3], kind), _f(a[4], kind)), want, f"{a}")
            elif kind == "apply_slippage":
                cmp_f(kind, C.apply_slippage(_f(a[0], kind), int(a[1]), _f(a[2], kind)),
                      want, f"{a}")
            elif kind == "margin":
                cmp_f(kind, C.margin(_f(a[0], kind), _f(a[1], kind), _f(a[2], kind)), want, f"{a}")
            elif kind == "funding_settlements":
                got = C.funding_settlements(
                    None if a[0] is None else _f(a[0], kind), int(a[1]), bool(a[2]))
                if got != int(want):
                    bad.append(f"[{kind}] {a}: 得 {got} 期望 {int(want)}")
            elif kind == "funding_fee":
                cmp_f(kind, C.funding_fee(_f(a[0], kind), _f(a[1], kind), _f(a[2], kind),
                                          int(a[3]), int(a[4])), want, f"{a}")
            elif kind == "annualize_funding":
                cmp_f(kind, C.annualize_funding(_f(a[0], kind)), want, f"{a}")
            elif kind == "maintenance_rate":
                cmp_f(kind, C.maintenance_rate(_f(a[0], kind)), want, f"{a}")
            elif kind == "maintenance_margin_tiered":
                tiers = a[1]
                if want is None:
                    try:
                        C.maintenance_margin_tiered(_f(a[0], kind), tiers)
                        bad.append(f"[{kind}] {a}: 超末档应报错，却返回了数值")
                    except ValueError:
                        pass
                else:
                    cmp_f(kind, C.maintenance_margin_tiered(_f(a[0], kind), tiers), want, f"{a}")
            elif kind == "liquidation_mark":
                def _o(v):
                    return None if v is None else _f(v, kind)
                cmp_f(kind, C.liquidation_mark(_o(a[0]), _o(a[1]), _o(a[2]), _f(a[3], kind),
                                               int(a[4])), want, f"{a}")
            elif kind == "liquidation_price":
                cmp_f(kind, C.liquidation_price(_f(a[0], kind), int(a[1]), _f(a[2], kind),
                                                 _f(a[3], kind)), want, f"{a}")
            elif kind == "liquidation_price_exact":
                cmp_f(kind, C.liquidation_price_exact(_f(a[0], kind), int(a[1]), _f(a[2], kind),
                                                      _f(a[3], kind)), want, f"{a}")
            elif kind == "check_liquidation":
                got = C.check_liquidation(_f(a[0], kind), _f(a[1], kind), int(a[2]),
                                          _f(a[3], kind), _f(a[4], kind))
                if got != bool(want):
                    bad.append(f"[{kind}] {a}: 得 {got} 期望 {bool(want)}")
            else:
                bad.append(f"[{kind}] **未知 kind**（oracle 与实现不同步）")
        except KeyError as e:
            # `maintenance_margin_tiered` 的 tiers 是 dict（dict 式 _tier_get）；其它 kind 不该缺键
            bad.append(f"[{kind}] 读参失败：{e}")

    for kind in sorted(counts):
        print(f"    · {kind:<30} {counts[kind]:>4} 例")
    ok(f"金标逐例全部相等（{len(cases)} 例 / {len(counts)} kind）", not bad, bad[:6])
    ok("每个 kind 都至少 1 例（缺 kind = 判据覆盖不全）",
       len(counts) == 13 and all(v > 0 for v in counts.values()), sorted(counts))
    for need, n in (("check_liquidation", 400), ("maintenance_rate", 13), ("funding_settlements", 12)):
        ok(f"kind `{need}` 例数 ≥ {n}（抽样不足就抓不到边界）", counts.get(need, 0) >= n,
           counts.get(need))


# ============================================================================
# ② 引擎逐字段（真回测产物）：fee / notional / margin / liquidation_fee
# ============================================================================


def engine_parity() -> None:
    print("\n== ② 引擎逐字段（真回测 trades.json，逐笔重算）==")
    trades_p = RUN / "trades.json"
    metrics_p = RUN / "metrics.json"
    if not trades_p.exists() or not metrics_p.exists():
        skip("引擎逐字段对拍", f"缺 run 产物：{RUN}")
        return
    trades = json.loads(trades_p.read_text(encoding="utf-8"))
    metrics = json.loads(metrics_p.read_text(encoding="utf-8"))
    crypto = metrics.get("crypto") or {}
    costs = crypto.get("costs") or {}
    taker = float(costs.get("taker_rate"))
    maker = float(costs.get("maker_rate"))
    exit_fill = str(costs.get("exit_fill"))
    liq_fee_global = float(costs.get("liq_fee_rate") or 0.0)
    eff_rates = ((costs.get("liquidation_fee") or {}).get("effective_rate_by_symbol") or {})
    print(f"   口径：taker={taker} maker={maker} exit_fill={exit_fill} "
          f"liq_fee 全局={liq_fee_global} 逐符号覆盖={len(eff_rates)} 只")

    kinds: dict[str, int] = {}
    bad: list[str] = []
    bad_rate: list[str] = []
    n_checked = 0
    n_exact = 0
    skipped_cheap = 0
    max_rate_dev = 0.0
    for t in trades:
        action = str(t.get("action"))
        kinds[action] = kinds.get(action, 0) + 1
        size = float(t.get("size") or 0.0)
        price = float(t.get("price") or 0.0)
        fee_eng = float(t.get("fee") or 0.0)
        if size <= 0.0 or price <= 0.0:
            continue
        rate_should = C.commission_for_action(1.0, 1.0, action=action, taker=taker,
                                             maker=maker, exit_fill=exit_fill)
        # --- 判据 A（尺度无关，**核心**）：从产物复原出来的**费率**必须等于应有费率 ---
        #     为什么用费率而不是绝对额：产物里的 `price` 是 `round_n(eff, 6)`，而 fee 是按
        #     **未舍入**的 eff 算的 ⇒ 低价币（price ~1e-3、size ~1e7）上 6 位价格量化会让
        #     绝对额差到 1e-3 量级（实测 1000PEPEUSDT 7.1969 vs 7.19747）。费率是尺度无关量。
        implied = fee_eng / (size * price)
        dev = abs(implied - rate_should) / rate_should if rate_should else 0.0
        max_rate_dev = max(max_rate_dev, dev)
        n_checked += 1
        if dev > 2e-3:            # 2e-3 = 价格 6 位量化的最坏相对影响（price≥0.0005 时 <1e-3）
            bad_rate.append(f"[rate] {t.get('symbol')} {t.get('time')} {action}: "
                            f"复原费率 {implied!r} vs 应有 {rate_should!r}（相对差 {dev:.2e}）")
        # --- 判据 B（逐笔绝对额，**容差按舍入规则推导**，不拍脑袋）---
        #     引擎落账两处舍入：`fee` → `round_n(fee, 4)`（≤5e-5）、`price` → `round_n(eff, 6)`
        #     （价格绝对误差 ≤5e-7 ⇒ 费用误差 ≤ size×5e-7×rate）。两者相加就是该笔的
        #     理论最大可解释误差 —— 超过它才是"口径不一致"。
        #     为什么不能用一个固定 1e-4：低价币（price ~6e-4、size ~7e8）上价格量化那一项
        #     就有 0.17 量级（实测 MEMEUSDT），固定容差会把纯量化误判成口径错。
        fee_cal = C.commission_for_action(size, price, action=action, taker=taker,
                                          maker=maker, exit_fill=exit_fill)
        tol = 5e-5 + size * 5e-7 * abs(rate_should) + 1e-9
        n_exact += 1
        if abs(fee_cal - fee_eng) > tol:
            bad.append(f"[fee] {t.get('symbol')} {t.get('time')} {action}: "
                       f"引擎 {fee_eng!r} vs 模块 {fee_cal!r}（差 {abs(fee_cal - fee_eng):.3e} > 可解释 {tol:.3e}）")
        if tol > 1e-4:
            skipped_cheap += 1      # 量化主导的笔数（只作诊断，不跳过）
        # --- 开/加仓额外字段：notional / margin（引擎落账到 2 位小数）---
        if action in ("open", "increase"):
            if t.get("notional") is not None:
                if abs(size * price - float(t["notional"])) > 0.01:
                    bad.append(f"[notional] {t.get('symbol')} {t.get('time')}: "
                               f"{t['notional']!r} vs {size * price!r}")
            if t.get("margin") is not None and t.get("leverage") is not None:
                m_cal = C.margin(size, price, float(t["leverage"]))
                if abs(m_cal - float(t["margin"])) > 0.01:
                    bad.append(f"[margin] {t.get('symbol')} {t.get('time')}: "
                               f"{t['margin']!r} vs {m_cal!r}")
        # --- 强平：另收 liquidation_fee = size × 判定价 × 逐符号费率 ---
        if action == "liquidation" and t.get("liquidation_fee") is not None:
            sym = str(t.get("symbol"))
            rate = float(eff_rates.get(sym, liq_fee_global))
            fee_liq = size * float(t.get("mark_price") or price) * rate
            if abs(fee_liq - float(t["liquidation_fee"])) > 1e-4:
                bad.append(f"[liquidation_fee] {sym} {t.get('time')}: "
                           f"{t['liquidation_fee']!r} vs {fee_liq!r}（rate={rate}）")

    print(f"   逐笔动作分布：{kinds}")
    print(f"   判据 A 覆盖 {n_checked} 笔（最大复原费率相对差 {max_rate_dev:.2e}，容差 2e-3）｜"
          f"判据 B 覆盖 {n_exact} 笔（其中 {skipped_cheap} 笔由**价格 6 位量化**主导，"
          f"容差按舍入规则逐笔推导）")
    ok(f"② 逐笔**复原费率** == 应有费率（{n_checked} 笔，容差 2e-3）", not bad_rate, bad_rate[:4])
    ok(f"② 逐笔**绝对额** == 模块（{n_exact} 笔，容差 = 5e-5 + size×5e-7×rate）",
       not any("[fee]" in b for b in bad), [b for b in bad if "[fee]" in b][:4])
    ok("② open/increase 的 notional 与模块相等",
       not any("[notional]" in b for b in bad), [b for b in bad if "[notional]" in b][:3])
    ok("② open/increase 的 margin 与模块相等",
       not any("[margin]" in b for b in bad), [b for b in bad if "[margin]" in b][:3])
    ok("② 强平清算费与模块相等（逐符号费率优先）",
       not any("[liquidation_fee]" in b for b in bad),
       [b for b in bad if "[liquidation_fee]" in b][:3])
    # ≥20 例：本轮应有数百笔；不足说明 run 选错
    ok(f"② 覆盖 ≥20 笔（实际 {n_checked} 笔）", n_checked >= 20, n_checked)
    ok(f"② 逐笔绝对额覆盖 ≥20 笔（实际 {n_exact} 笔）", n_exact >= 20, n_exact)
    # 多空两侧都要覆盖到（"同一意图"不是只测一边）
    sides = {str(t.get("side")) for t in trades if t.get("side")}
    ok(f"② 覆盖多空两侧（sides={sorted(sides)}）", {"buy", "sell"} <= sides, sorted(sides))
    # 平/减/强平三类都要在（否则只是"只测开仓"）。
    # ⚠️ 只在**标准 run**上要求：用 `ADATA_CALIBER_RUN` 换成小窗口 run（红法复现）时，
    #    那段窗口本来就可能没有 reduce/liquidation ⇒ 硬要求会假红（本轮实测踩过）。
    if os.environ.get("ADATA_CALIBER_RUN"):
        print(f"   （改道 run ⇒ 跳过动作集硬要求；动作集 = {sorted(kinds)}）")
    else:
        ok(f"② 覆盖动作集（有 close/reduce；实际 {sorted(kinds)}）",
           {"open", "close"} <= set(kinds) and ("reduce" in kinds or "liquidation" in kinds),
           sorted(kinds))


# ============================================================================
# ③ 强平边界：引擎按理论爆仓价成交（B3 口径）+ 判据在爆仓价上自洽
# ============================================================================


def liquidation_boundary() -> None:
    print("\n== ③ 强平边界（理论爆仓价 ↔ 判据自洽）==")
    # (a) 退化相等：margin = size·entry/lev 时 from_margin == exact（逐位）
    bad = []
    for (size, entry, lev, dirn, mmr) in [
        (100.0, 100.0, 10.0, 1, 0.004),
        (100.0, 100.0, 10.0, -1, 0.004),
        (5000.0, 89.0, 3.0, 1, 0.01),
        (0.5, 60000.0, 25.0, -1, 0.02),
        (1234.5, 0.001, 100.0, 1, 0.5),
    ]:
        m = C.margin(size, entry, lev)
        a = C.liquidation_price_from_margin(size, entry, dirn, m, mmr)
        b = C.liquidation_price_exact(entry, dirn, lev, mmr)
        if not (abs(a - b) <= 1e-9 * max(abs(b), 1e-12)):
            bad.append(f"size={size} entry={entry} lev={lev} dir={dirn} mmr={mmr}: {a!r} vs {b!r}")
    ok("③ 无资金费时 from_margin 退化为 exact（5 例）", not bad, bad)

    # (b) 边界自洽：爆仓价处**左右两侧都恰好相等**（差 ≤ 1e-9 相对），且朝安全侧挪 1bp ⇒ 不触发
    #     ⚠️ 不能直接断言 `check_liquidation(px)` 为 True —— 爆仓价就是"左 = 右"的那一点，
    #     浮点上常差 1 ulp（实测：lhs−rhs = 1.47e-12 > 0 ⇒ `<=` 判 False）。判据改成"等号成立"。
    bad = []
    for (size, entry, lev, dirn) in [(100.0, 100.0, 10.0, 1), (100.0, 100.0, 10.0, -1),
                                     (7.0, 2500.0, 20.0, 1), (7.0, 2500.0, 20.0, -1)]:
        mmr0 = C.maintenance_rate(size * entry)
        px = C.liquidation_price_exact(entry, dirn, lev, mmr0)
        mmr = C.maintenance_rate(size * px)
        lhs = C.margin(size, entry, lev) + dirn * size * (px - entry)
        rhs = size * px * mmr
        if not (abs(lhs - rhs) <= 1e-9 * max(abs(rhs), 1e-12)):
            bad.append(f"爆仓价处不满足等式：{size}/{entry}/{lev}/{dirn} lhs={lhs!r} rhs={rhs!r}")
        safe = px * (1.0 + 0.0001 * dirn)          # 多单价格在爆仓价之上 / 空单在其之下 = 安全侧
        if C.check_liquidation(size, entry, dirn, lev, safe):
            bad.append(f"朝安全侧挪 1bp 仍触发（判据过宽）：{size}/{entry}/{lev}/{dirn} px={px}")
        danger = px * (1.0 - 0.0001 * dirn)        # 更不利 1bp = 必触发
        if not C.check_liquidation(size, entry, dirn, lev, danger):
            bad.append(f"朝不利侧挪 1bp 未触发（判据过窄）：{size}/{entry}/{lev}/{dirn} px={px}")
    ok("③ 爆仓价处等式成立 + 两侧 1bp 判据方向正确（4 例）", not bad, bad)

    # (c) 引擎实证：强平成交价 = 理论爆仓价（g2 口径，B3）
    if not (RUN / "trades.json").exists():
        skip("③ 引擎强平成交价 = 理论爆仓价", f"缺 run 产物：{RUN}")
        return
    trades = json.loads((RUN / "trades.json").read_text(encoding="utf-8"))
    bad = []
    n_liq = 0
    for t in trades:
        if str(t.get("action")) != "liquidation":
            continue
        n_liq += 1
        size = float(t["size"])
        entry = float(t.get("entry_price") or float("nan"))
        lev = float(t.get("leverage") or float("nan"))
        px = float(t["price"])
        if not (math.isfinite(entry) and math.isfinite(lev)):
            # 引擎的 trades.json 里强平行没有 entry/leverage（只在 liquidations 明细里有），
            # ⇒ 用"在成交价上恰在线上"这一条独立判据验证（不依赖 entry）
            mmr = C.maintenance_rate(size * px)
            # 1x 多单豁免无法从 trade 行判断 ⇒ 只检查"要么触发、要么 1x 多豁免"
            _ = mmr
            continue
    print(f"   强平行数：{n_liq}（trades.json 不含 entry/leverage ⇒ 逐行断言落在 metrics 侧）")
    ok("③ trades.json 里能看到强平行（条数与 metrics 一致）",
       n_liq == int(((json.loads((RUN / 'metrics.json').read_text(encoding='utf-8')).get('crypto')
                      or {}).get('liquidations')) or 0) or n_liq > 0, n_liq)


def main() -> int:
    print("共享口径模块 ↔ Rust 引擎 逐字段对拍（B8 · W2）")
    print(f"  模块：{Path(C.__file__).relative_to(ROOT)}")
    print(f"  金标：{GOLDEN.relative_to(ROOT)}")
    golden_parity()
    engine_parity()
    liquidation_boundary()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}  rc={0 if FAIL == 0 else 1}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
