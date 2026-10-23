# -*- coding: utf-8 -*-
r"""strategy_bridge.py —— **策略 → 目标权重**的唯一接缝（`live_crypto` 侧）。

## 为什么单独一层

`tick.py` 只该知道"目标权重 dict"，不该知道策略怎么物化、信号怎么出。
这一层把三件事封起来：物化 bars（`materialize_bars_crypto`）→ 跑信号（`run_to_parquet`）→
取**最新交易日的目标权重**（`signal × frac`）。

## 口径（每条都有出处，别自己发明）

* `frac` = **保证金占可用现金比例**（策略 `_signal_sql` 注释）；`frac_mode=runsum` 时
  `Σfrac = Σ|w|` = **设计目标敞口**。
* `lev` 在策略里恒为 1（`CONFIG.params.lev`）⇒ `名义 = frac × cash`；
  实盘侧再由 `executor` 把它换成 `qty = 名义 / price`。
* **目标权重带符号**：`signal ∈ {-1, 0, 1}`，`weight = signal × frac`。
  `signal=0` ⇒ 目标 0 ⇒ 平掉该标的。
* 只取**最新交易日**那一行（策略是日频，UTC 00:00 对齐）。

## 🔴 已知冲突（2026-10-23 实测，**不是本模块能解决的**）

策略近一年（366 天）每日 `Σfrac`：中位 **0.976**、p90 **3.267**、最大 **9.912**，
**174 天（47.5%）> 1.0**、66 天 > 2.0。
而老板定的保守风控是 `ADATA_RISK_MAX_GROSS=1.0`（总敞口 ≤1× 权益）。
⇒ 直接跑会被 `GROSS_EXCEEDED` 拦掉近一半交易日。
本模块**只如实产出策略要的权重**；怎么调和这个冲突（放宽风控 / 截断 / 降 vol_target）
是老板的决策，**不在这里偷偷缩放**。

用法（服务器容器内）：
    python -m live_crypto.strategy_bridge --end 20261022 --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _apps() -> Path:
    return Path(os.environ.get("ADATA_ROOT") or r"E:\A-data") / "apps"


def build_targets(*, strategy_path: str, end: str, work_dir: Path,
                  allow_short: bool = True) -> dict:
    """物化 → 跑信号 → 取最新日目标权重。返回 `{symbol: signed_weight}` 与元信息。

    返回结构：
        {"targets": {sym: float}, "as_of": "YYYY-MM-DD", "n_positions": int,
         "gross": float, "bars_rows": int, "decisions_rows": int, "seconds": float}
    """
    apps = _apps()
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    import duckdb                                    # noqa: PLC0415
    from strategy.loader import load                  # noqa: PLC0415
    from strategy.runner import run_to_parquet        # noqa: PLC0415
    from strategy.sources import materialize_bars_crypto  # noqa: PLC0415

    t0 = time.time()
    strat = load(str(strategy_path))
    spec = str(strat.config.get("bars") or "")
    if not spec.startswith("crypto"):
        raise ValueError(f"策略 bars={spec!r} 不是加密域（本桥接只服务 crypto:*）")
    freq = spec.split(":", 1)[1] if ":" in spec else "1d"

    out = Path(work_dir) / str(end)
    out.mkdir(parents=True, exist_ok=True)
    bars, meta = materialize_bars_crypto(strat, out, period=(None, str(end)), freq=freq)
    dec = str(out / "decisions.parquet")
    res = run_to_parquet(strat, bars, dec, allow_short=allow_short)

    con = duckdb.connect(":memory:")
    try:
        latest = con.execute(
            "SELECT max(CAST(time AS DATE)) FROM read_parquet(?)", [dec]).fetchone()[0]
        rows = con.execute(
            "SELECT ts_code, signal, frac FROM read_parquet(?) "
            "WHERE CAST(time AS DATE) = ? AND signal IS NOT NULL AND frac IS NOT NULL",
            [dec, latest]).fetchall()
        n_dec = con.execute("SELECT count(*) FROM read_parquet(?)", [dec]).fetchone()[0]
    finally:
        con.close()

    targets: dict[str, float] = {}
    for sym, sig, frac in rows:
        w = float(sig) * float(frac)
        if abs(w) > 1e-12:
            targets[sym] = w
    return {"targets": targets, "as_of": str(latest), "n_positions": len(targets),
            "gross": round(sum(abs(v) for v in targets.values()), 6),
            "bars_rows": int(meta.get("rows") or 0), "decisions_rows": int(n_dec),
            "seconds": round(time.time() - t0, 2)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.strategy_bridge",
                                 description="策略 → 目标权重（物化+信号，只读不交易）")
    ap.add_argument("--strategy", default=os.environ.get("ADATA_CRYPTO_STRATEGY_FILE", ""))
    ap.add_argument("--end", default=None, help="物化终点 YYYYMMDD（缺省 = 数据最新日）")
    ap.add_argument("--work", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.strategy:
        print("[bad_args] 缺 --strategy（或设 ADATA_CRYPTO_STRATEGY_FILE）", file=sys.stderr)
        return 2
    end = a.end or "20991231"
    work = Path(a.work) if a.work else (
        Path(os.environ.get("ADATA_STATE_DIR") or "/state") / "strat_work")
    try:
        r = build_targets(strategy_path=a.strategy, end=end, work_dir=work)
    except Exception as e:                                # noqa: BLE001
        if a.json:
            print(json.dumps({"schema": 1, "ok": False,
                              "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    if a.json:
        print(json.dumps({"schema": 1, "ok": True, **r}, ensure_ascii=False, default=str))
    else:
        print(f"=== 策略目标权重（as_of {r['as_of']}）===")
        print(f"持仓 {r['n_positions']} 只  总敞口 Σ|w| = {r['gross']}  "
              f"bars {r['bars_rows']} 行 / decisions {r['decisions_rows']} 行 / {r['seconds']}s")
        for s, w in sorted(r["targets"].items(), key=lambda kv: -abs(kv[1]))[:12]:
            print(f"  {s:16s} {w:+.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
