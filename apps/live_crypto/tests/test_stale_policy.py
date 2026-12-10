# -*- coding: utf-8 -*-
"""陈旧权重的处置口径（2026-12-03 老板原则：「实盘的执行以策略的真实语义为第一标准」）。

## 病灶

`magic` 的新鲜度闸（DEF-20261031-04）原本只有一个口径：**非零目标超过 24h ⇒ 置 0**。
置 0 在 `plan_orders` 里就是"目标变了"，对**已持有**的标的会产出平仓单。
对 `crypto_lsr_acd_4h` 这类"持仓到止损/出场"（最长 ≈56 天）的策略，等于
**引擎在数据没更新的第 25 小时替策略平了仓** —— 那不是策略的出场。

## 改法（缺省不变）

| 口径 | 谁用 | 陈旧非零目标 |
|:--|:--|:--|
| `expire`（**缺省**） | 在跑的 `crypto_magic_r5e` 等"每根 bar 都重新表态"的策略 | 置 0 ⇒ 平仓（行为逐字不变） |
| `hold`（持仓型，**显式声明才开**） | `crypto_lsr_acd_4h` | 从 targets 移除 ⇒ 执行层按未表态跳过：**不新开、不平仓**，只告警 |

声明途径：策略 `CONFIG.live.stale_policy` > env `ADATA_MAGIC_STALE_POLICY` > 缺省 `expire`。
非法值 ⇒ 抛错（拼错不许静默退化成缺省）。

## 锁死什么（每条都能变红）

* S1 **改前必红**：`expire` 口径下，48h 前的持仓权重 ⇒ 执行层产出**平仓单**（本文件先取证）；
* S2 **改后不该有**：`hold` 口径下同一份数据 ⇒ **一张平仓单都没有**，且该标的进 `absent`；
* S3 两个口径都**不许新开仓**（陈旧数据不得建仓）；
* S4 **正例**：策略显式 `signal=0` 的平仓，两个口径下都要照常平（不受影响）；
* S5 轮明细分格：`expired`（action=expire）与 `stale`（action=hold）分开；
* S6 缺省口径 = `expire`（不传参、不设 env）；
* S7 env 能开 `hold`，非法值抛错；
* S8 静态锚：`run_round` 必须把 `stale_policy` 传下去。

负例自证：把 `apply_freshness` 的 `hold` 分支改回"置 0" ⇒ S2 红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_stale_policy.py`
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

import live_crypto.executor as EX  # noqa: E402
import live_crypto.magic as M  # noqa: E402
import live_crypto.risk as RK  # noqa: E402

PASS = FAIL = 0
T = pd.Timestamp("2026-11-30 20:00:00")
OLD = T - pd.Timedelta(hours=48)


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


def _decisions(tmp: Path) -> str:
    """策略输出形态：AAA 在 OLD 开仓（weight 0.095），最新一根 signal=1 但 weight=NULL（持有态）；
    CCC 在最新一根**显式 signal=0**（策略自己说平）。"""
    d = pd.DataFrame([
        {"ts_code": "AAAUSDT", "time": OLD, "signal": 1, "weight": 0.095,
         "leverage": 2.0, "prio": 100},
        {"ts_code": "AAAUSDT", "time": T, "signal": 1, "weight": None,
         "leverage": 2.0, "prio": 100},
        {"ts_code": "CCCUSDT", "time": OLD, "signal": 1, "weight": 0.095,
         "leverage": 2.0, "prio": 100},
        {"ts_code": "CCCUSDT", "time": T, "signal": 0, "weight": None,
         "leverage": 2.0, "prio": 100},
    ])
    p = tmp / "dec.parquet"
    d.to_parquet(p, index=False)
    return str(p)


def _pos(sym: str, amt: float, mark: float) -> dict:
    return {"symbol": sym, "positionAmt": str(amt), "markPrice": str(mark),
            "entryPrice": str(mark)}


def _orders(plans: list[dict]) -> list[dict]:
    return [p for p in plans if str(p.get("action")) == "order"]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_stale_"))
    dec = _decisions(tmp)
    lim = RK.RiskLimits()
    equity = 5325.49
    positions = [_pos("AAAUSDT", 0.5, 1000.0), _pos("CCCUSDT", 0.3, 500.0)]
    price_of = {"AAAUSDT": 1000.0, "CCCUSDT": 500.0}

    # ── S1 改前（expire，缺省）：48h 前的持仓权重 ⇒ 产出平仓单 ──
    # 🔴 2026-12-09：**显式 edge 语义** —— 新鲜度/陈旧处置只在 `edge` 下适用；
    #    `state`（缺省 = 回测口径「每只取最近一次声明」）没有"权重过期"这个概念
    #    （`strategy_rs/src/main.rs:3383`），本文件钉的这条闸一个字没放宽。
    r_exp = M.targets_from_decisions(dec, as_of_ms=None, semantics="edge")
    print(f"  [取证] expire: targets={r_exp['targets']} expired={ {k: v.get('action') for k, v in r_exp['expired'].items()} }")
    chk(abs(float(r_exp["targets"].get("AAAUSDT", 9)) - 0.0) < 1e-9,
        "S1a expire ⇒ AAA 目标被置 0", r_exp["targets"])
    plans_exp = EX.plan_orders(r_exp["targets"], equity=equity, positions=positions,
                               price_of=price_of, limits=lim,
                               absent="skip")
    o_exp = _orders(plans_exp)
    aaa_exp = [o for o in o_exp if o.get("symbol") == "AAAUSDT"]
    chk(len(aaa_exp) == 1 and aaa_exp[0].get("side") == "SELL",
        "S1b expire ⇒ AAA 产出平仓单（这就是要改掉的行为）", aaa_exp)
    print(f"  [取证] expire 实际下单清单：{[(o.get('symbol'), o.get('side'), o.get('notional'), o.get('reduce_only')) for o in o_exp]}")

    # ── S2 改后（hold）：同一份数据 ⇒ 一张 AAA 单都不许有 ──
    r_hold = M.targets_from_decisions(dec, as_of_ms=None, stale_policy="hold",
                                      semantics="edge")
    print(f"  [取证] hold:   targets={r_hold['targets']} stale={ {k: v.get('action') for k, v in r_hold['stale'].items()} } absent={r_hold['absent']}")
    chk("AAAUSDT" not in r_hold["targets"], "S2a hold ⇒ AAA 不在 targets（不置 0）", r_hold["targets"])
    chk("AAAUSDT" in (r_hold["absent"] or []), "S2b hold ⇒ AAA 进 absent（执行层跳过）", r_hold["absent"])
    plans_hold = EX.plan_orders(r_hold["targets"], equity=equity, positions=positions,
                                price_of=price_of, limits=lim, absent="skip")
    o_hold = _orders(plans_hold)
    chk(not [o for o in o_hold if o.get("symbol") == "AAAUSDT"],
        "S2c hold ⇒ AAA 一张单都没有（不平仓）", o_hold)
    print(f"  [取证] hold 实际下单清单：{[(o.get('symbol'), o.get('side'), o.get('notional'), o.get('reduce_only')) for o in o_hold]}")

    # ── S3 陈旧不许新开仓：hold 下 AAA 既不平也不开（skip/no_target 不算单） ──
    aaa_hold = [o for o in _orders(plans_hold) if o.get("symbol") == "AAAUSDT"]
    chk(not aaa_hold, "S3 陈旧数据 ⇒ 不建仓", plans_hold)

    # ── S4 正例：显式 signal=0 的平仓不受口径影响 ──
    for name, r, ps in (("expire", r_exp, plans_exp), ("hold", r_hold, plans_hold)):
        chk(abs(float(r["targets"].get("CCCUSDT", 9)) - 0.0) < 1e-9,
            f"S4a {name} ⇒ CCC 显式 0 保留", r["targets"])
        ccc = [o for o in _orders(ps) if o.get("symbol") == "CCCUSDT"]
        chk(len(ccc) == 1 and ccc[0].get("side") == "SELL" and ccc[0].get("reduce_only"),
            f"S4b {name} ⇒ CCC 照常平仓（策略语义不受影响）", ccc)

    # ── S5 两类分格 ──
    chk(set(r_exp["expired"]) == {"AAAUSDT"} and not r_exp["stale"], "S5a expire ⇒ 进 expired、不进 stale",
        (r_exp["expired"], r_exp["stale"]))
    chk(set(r_hold["stale"]) == {"AAAUSDT"} and not r_hold["expired"], "S5b hold ⇒ 进 stale、不进 expired",
        (r_hold["stale"], r_hold["expired"]))
    chk(r_exp["expired"]["AAAUSDT"].get("action") == "expire", "S5c action=expire 标注", r_exp["expired"])
    chk(r_hold["stale"]["AAAUSDT"].get("action") == "hold", "S5d action=hold 标注", r_hold["stale"])

    # ── S6 缺省口径不动（r5e 不受影响） ──
    os.environ.pop("ADATA_MAGIC_STALE_POLICY", None)
    chk(M._stale_policy() == "expire", "S6a 缺省 = expire", M._stale_policy())
    chk(M._stale_policy(None) == "expire", "S6b 显式 None = expire", M._stale_policy(None))

    # ── S7 env 可开、非法值 fail-closed ──
    os.environ["ADATA_MAGIC_STALE_POLICY"] = "hold"
    try:
        chk(M._stale_policy() == "hold", "S7a env=hold 生效", M._stale_policy())
    finally:
        os.environ.pop("ADATA_MAGIC_STALE_POLICY", None)
    chk(M._stale_policy("holD") == "hold", "S7b 大小写归一（holD ⇒ hold）", M._stale_policy("holD"))
    for bad in ("holdd", "0", "true", "keep"):
        try:
            M._stale_policy(bad)
            chk(False, f"S7c 非法值 {bad!r} 必须抛错", "没抛")
        except ValueError:
            chk(True, f"S7c 非法值 {bad!r} 抛错")

    # ── S8 静态锚：run_round 接得上 ──
    src = Path(M.__file__).read_text(encoding="utf-8")
    chk("stale_policy=stale_policy or spec.get(\"stale_policy\")" in src,
        "S8a run_round 把 stale_policy 传给 targets_from_bars", "")
    chk('out["exit_by"]' in src and 'out["stale_halt"]' in src,
        "S8b 轮明细分记 stale_halt / exit_by", "")

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
