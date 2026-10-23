# -*- coding: utf-8 -*-
r"""brackets.py —— 从**币安真实端点**拉杠杆档位 + 强平费率，产出引擎可直接注入的 JSON。

## 为什么必须做（2026-10-23 失真勘察 D1/D5）

回测现用的 `报告\元数据\crypto\mmr_tiers.json` 里，BTCUSDT 的档位写着
`source: "okx_public_position_tiers_archived"` —— **档位来自 OKX，强平费来自币安，标的池来自币安**
（`_meta.defects` 已登记 `D-MMR` / `D-LIQFEE`）。实测对照：

| 项 | OKX 存档（回测在用） | 币安真值（本工具） | 差 |
|:--|--:|--:|:--|
| BTCUSDT 档1 名义上限 | 816,494 | **50,000** | 16 倍 |
| BTCUSDT 档1 维持保证金率 | 0.004 | 0.004 | 一致 |
| BTCUSDT 强平费 | 0.0125 | **0.02** | 1.6 倍 |

档位上限错 16 倍 ⇒ 中大规模仓位的维持保证金率取错档 ⇒ 强平价偏乐观。

## 数据来源（一次请求拿全，不逐符号）

* `GET /fapi/v1/leverageBracket`（**不带 symbol**）⇒ 实测 888 个符号、每个 9 档，
  含 `notionalCap` / `initialLeverage` / `maintMarginRatio` / **`cum`**（累计扣减额，引擎账本轨要用）；
* `GET /fapi/v1/exchangeInfo` ⇒ 逐符号 `liquidationFee`（实测 USDT 永续全带）。

## 🔴 口径边界（不许当结论用）

* 本工具默认拉 **testnet**。testnet 与 live 的档位**是否一致尚未验证**（历史上 testnet ≠ live
  至少三处：stepSize / REQUEST_WEIGHT / 标的数）⇒ 产物 `_meta.source` 会写明环境，
  **切实盘前必须用 live key 重跑一次并 diff**。
* 这是**只读**工具，不下单。

用法：
    python -m live_crypto.brackets --env testnet --out 报告/元数据/crypto/mmr_tiers_binance.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def fetch(env: str = "testnet") -> dict:
    """拉全量档位 + 强平费，返回引擎 schema 的 dict（不写盘）。"""
    from .binance_um import UmClient

    c = UmClient(env=env, recv_window_ms=60_000)
    c.sync_time()
    raw = c._request("GET", "/fapi/v1/leverageBracket", [])       # noqa: SLF001
    rows = raw if isinstance(raw, list) else [raw]
    info = c.exchange_info(refresh=True)
    liq_fee = {}
    for s in (info.get("symbols") or []):
        f = s.get("liquidationFee")
        if f not in (None, ""):
            try:
                liq_fee[s.get("symbol")] = float(f)
            except (TypeError, ValueError):
                pass

    symbols: dict[str, dict] = {}
    for r in rows:
        sym = r.get("symbol")
        if not sym:
            continue
        tiers = []
        for b in (r.get("brackets") or []):
            try:
                cap = float(b.get("notionalCap"))
                mmr = float(b.get("maintMarginRatio"))
            except (TypeError, ValueError):
                continue
            if cap <= 0 or not (0.0 <= mmr < 1.0):
                continue
            tiers.append({
                "notional_cap": cap,
                "maintenance_rate": mmr,
                # 币安每档自带 cum（累计维持保证金扣减额）—— 引擎账本轨按
                # `notional × rate − cum` 算，填 0 会让高档位算多 ⇒ 必须原样带过来
                "cumulative_maintenance_amount": float(b.get("cum") or 0.0),
            })
        if not tiers:
            continue
        tiers.sort(key=lambda t: t["notional_cap"])
        symbols[sym] = {
            "tiers": tiers,
            "n_tiers": len(tiers),
            "first_rate": tiers[0]["maintenance_rate"],
            "last_real_rate": tiers[-1]["maintenance_rate"],
            "max_leverage": max((float(b.get("initialLeverage") or 0)
                                 for b in (r.get("brackets") or []) if b.get("initialLeverage")),
                                default=0.0),
            "liq_fee_rate": liq_fee.get(sym),
            "source": f"binance_fapi_leverageBracket({env})",
        }
    return {
        "_meta": {
            "generated_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S%z"),
            "generated_by": "apps/live_crypto/brackets.py",
            "source": f"binance_fapi({env})",
            "env": env,
            "tier_source": "binance GET /fapi/v1/leverageBracket（不带 symbol，一次拿全）",
            "liq_fee_source": "binance GET /fapi/v1/exchangeInfo → symbols[].liquidationFee",
            "n_symbols": len(symbols),
            "n_with_liq_fee": sum(1 for v in symbols.values() if v.get("liq_fee_rate") is not None),
            "caveat": ("testnet 档位是否等于 live **未验证**；切实盘前必须用 live key 重跑并 diff"),
        },
        "symbols": symbols,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.brackets",
                                 description="拉币安杠杆档位/强平费真值（只读，不下单）")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    ap.add_argument("--out", default=None, help="输出 JSON 路径")
    ap.add_argument("--json", action="store_true", help="把统计打到 stdout")
    a = ap.parse_args(argv)
    try:
        data = fetch(a.env)
    except Exception as e:                                     # noqa: BLE001
        print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    out = Path(a.out) if a.out else (
        Path("报告/元数据/crypto") / ("mmr_tiers_binance.json" if a.env == "testnet"
                                     else "mmr_tiers_binance_live.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    meta = data["_meta"]
    if a.json:
        print(json.dumps({k: meta[k] for k in ("source", "n_symbols", "n_with_liq_fee")},
                         ensure_ascii=False))
    else:
        print(f"✓ 已写 {out}")
        print(f"  源={meta['source']}  符号={meta['n_symbols']}  "
              f"带强平费={meta['n_with_liq_fee']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
