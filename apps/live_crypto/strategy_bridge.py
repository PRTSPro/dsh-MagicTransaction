# -*- coding: utf-8 -*-
r"""strategy_bridge.py —— **策略 → 目标权重**的唯一接缝（`live_crypto` 侧）。

## 为什么单独一层

`tick.py` 只该知道"目标权重 dict"，不该知道策略怎么物化、信号怎么出。
这一层把三件事封起来：物化 bars（`materialize_bars_crypto`）→ 跑信号（`run_to_parquet`）→
取**最新交易日的目标权重**（带符号）。

## 口径（每条都有出处，别自己发明）

**优先读 `weight` 列（契约 v7 的目标权重协议，2026-10-23 起 `crypto_trend_daily_v3`
用它出信号）**：

* `weight` = **目标名义额 ÷ 权益**（引擎口径，见 `docs\策略层契约.md` §2.5）。
  `crypto_trend_daily_v3` 的 SQL 已把当日设计总敞口**归一化到 ≤ 1× 权益**
  （`weight_i = wg_i / max(gross, 1)`）⇒ `Σ|weight| ≤ 1`，与实盘风控
  `ADATA_RISK_MAX_GROSS=1.0` **天然兼容**（不会再出现"近一半交易日被 GROSS_EXCEEDED 拦"）。
* **目标权重带符号**：`signal ∈ {-1, 0, 1}`，`weight = signal × weight`。
  `signal=0` ⇒ 目标 0 ⇒ 平掉该标的。

* `weight` 列缺席时回落到**旧 `frac` 口径**（保证金占可用现金比例；策略以 1x 杠杆、
`frac_mode=runsum` 时 `Σfrac = Σ|w|` = 设计目标敞口）——只为兼容尚未迁移的老策略文件，
`meta.sizing` 会把实际口径如实回报（`weight` / `frac_legacy`）。

* **显式 0 必须留在产物里**（DEF-20261031-12）：`signal=0` ⇒ `targets[sym]=0.0`（⇒ 平仓）。
  只有 `signal IS NULL`（策略没表态/数据缺）才**不进** `targets`——那才是「缺席」，
  执行层按 `absent="skip"` 不动。三引擎同一张语义表见 `tick.py` 模块头。
* 只取**最新交易日**那一行（策略是日频，UTC 00:00 对齐）。

## 🔴 旧口径的已知冲突（2026-10-23 实测，**不是本模块能解决的**；新口径已消除）

旧 `frac` 口径下策略近一年（366 天）每日 `Σfrac`：中位 **0.976**、p90 **3.267**、最大 **9.912**，
**174 天（47.5%）> 1.0**、66 天 > 2.0。而老板定的保守风控是 `ADATA_RISK_MAX_GROSS=1.0`
⇒ 直接跑会被 `GROSS_EXCEEDED` 拦掉近一半交易日。**新口径（weight）下这个冲突不存在**；
若 `meta.sizing == "frac_legacy"` 且 `gross > 1`，说明接的还是老策略文件 —— 应把它迁到
`weight` 口径，而不是在这里偷偷缩放。

用法（服务器容器内）：
    python -m live_crypto.strategy_bridge --end 20261022 --json
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _apps() -> Path:
    """**代码树**里的 `apps/`（导入 `strategy` 包的根）—— **不是**数据根下的 `apps`。

    🔴 2026-12-02（DEF-20261103-22 排查中实测抓到）：旧实现 = `ADATA_ROOT / "apps"`，取的是
    **数据根**。双根环境（worktree：代码在 `E:\\A-data-wt\\<车道>`、数据在 `E:\\A-data`）下
    它指向**主仓** apps ⇒ 本进程后续 `import strategy` / `import live_core` 一律拿到主仓旧代码
    （实测：工作树里 P4 用的是主仓 `live_core.health`，新判据 `has_anomalies` 直接 ImportError）。
    代码依赖必须按**本文件所在树**解析；数据路径仍走 `ADATA_ROOT`（那是另一件事）。
    """
    return Path(__file__).resolve().parents[1]


def _check_freshness(latest, *, max_age_days: int = 1, today=None) -> None:
    """数据新鲜度守着（**纯函数，可单测**）：最新日距今天 > 容忍天数 ⇒ 抛。

    2026-10-25 加（老板问「部署后策略需要的历史数据怎么解决」时查出来的缺口）：
    服务器上的 `ducklake_crypto` 是**部署时传的快照**，而 `build_targets` 缺省用
    "数据最新日" ⇒ 不守着就会**静默拿几天前的日线在今天下单**。
    日频容忍 1 天（当天日线通常还没收盘）；`ADATA_CRYPTO_MAX_DATA_AGE_DAYS` 可覆盖。
    ⚠️ 5m 事件引擎（`intraday.py`）**不走这里** —— 它每轮实时拉 260 根，零本地库依赖。
    """
    if latest is None or not hasattr(latest, "year"):
        return                                    # 非 date ⇒ 不误伤
    today = today or datetime.now(timezone.utc).date()
    age = (today - latest).days
    if age > int(max_age_days):
        raise RuntimeError(
            f"数据过期：最新日 {latest} 距今天 {today} 已 {age} 天 > 容忍 {max_age_days} 天。"
            f"请先更新 crypto lake（`实盘数据面.py sync --lake crypto`），"
            f"或改用 `ADATA_CRYPTO_MODE=intraday`（实时拉 5m，不依赖本地库）。")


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
        # 🔴 **数据新鲜度守着（fail-closed）** —— 2026-10-25 老板问「部署后策略需要的历史数据怎么解决」
        #    时查出来的缺口：服务器上的 `ducklake_crypto` 是**部署时传的快照**（kline 停在 10-22），
        #    而本函数缺省就用"数据最新日" ⇒ **会静默拿 3 天前的日线算目标权重、在今天下单**。
        #    判据实现在 `_check_freshness`（纯函数，有 4 例单测）。
        _check_freshness(latest,
                         max_age_days=int(os.environ.get("ADATA_CRYPTO_MAX_DATA_AGE_DAYS") or 1))
        # 口径探测：新策略出 `weight`（目标名义/权益，契约 v7）；老策略只有 `frac`。
        # 只按**实际列**选，不做猜测 —— 混用两个口径会让"权重"含义悄悄变。
        cols = {r[0] for r in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [dec]).fetchall()}
        size_col = "weight" if "weight" in cols else "frac"
        rows = con.execute(
            f"SELECT ts_code, signal, {size_col} FROM read_parquet(?) "   # noqa: S608（白名单）
            f"WHERE CAST(time AS DATE) = ? AND signal IS NOT NULL AND {size_col} IS NOT NULL",
            [dec, latest]).fetchall()
        n_dec = con.execute("SELECT count(*) FROM read_parquet(?)", [dec]).fetchone()[0]
    finally:
        con.close()

    mapped = rows_to_targets(rows)
    targets, zeroed = mapped["targets"], mapped["zeroed"]
    n_pos = sum(1 for v in targets.values() if abs(float(v)) > 1e-12)
    return {"targets": targets, "as_of": str(latest), "n_positions": n_pos,
            # `target_symbols` = **策略明确表态过的全集**（含 0）。它与持仓集求差集，
            # 差出来的才是"策略没表态"（absent），见 `tick.run_tick` ③。
            "target_symbols": sorted(targets), "zeroed": sorted(zeroed),
            "sizing": "weight" if size_col == "weight" else "frac_legacy",
            "gross": round(sum(abs(v) for v in targets.values()), 6),
            "bars_rows": int(meta.get("rows") or 0), "decisions_rows": int(n_dec),
            "seconds": round(time.time() - t0, 2)}


def rows_to_targets(rows) -> dict:
    """`(sym, signal, size)` 行 → `{"targets": {sym: signed_weight}, "zeroed": [...]}`。

    **纯函数**（不读盘不联网）—— 这是"策略说什么"到"执行层该怎么动"的翻译点，所以抽出来单测
    （`tests/test_engine_mode_guard.py` 的 D12 组钉它）。

    ## 🔴 显式 0 必须留下（DEF-20261031-12，2026-11-01）

    旧实现 `if abs(w) > 1e-12: targets[sym] = w` 把零目标**从 dict 里删掉** ⇒ 它和
    "策略没表态 / 该标的数据缺"在下游**完全不可区分**；而 `executor.plan_orders(absent="skip")`
    对"缺席"的语义是**不动** ⇒ 策略说"不要了"的仓位**永远不会被平**。
    实测口径：`signal=0` 是策略的**明确表态**，必须产出 `0.0` 目标（⇒ 平仓）。
    与 `magic.map_targets` 同一口径（那儿 2026-10-27 已修，本桥接是同一个坑的另一半）。
    """
    targets: dict[str, float] = {}
    zeroed: list[str] = []
    for sym, sig, sz in rows:
        w = float(sig) * float(sz)
        if abs(w) > 1e-12:
            targets[str(sym)] = w
        else:
            targets[str(sym)] = 0.0
            zeroed.append(str(sym))
    return {"targets": dict(sorted(targets.items())), "zeroed": sorted(zeroed)}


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
        print(f"=== 策略目标权重（as_of {r['as_of']}，口径 {r['sizing']}）===")
        print(f"持仓 {r['n_positions']} 只  总敞口 Σ|w| = {r['gross']}  "
              f"bars {r['bars_rows']} 行 / decisions {r['decisions_rows']} 行 / {r['seconds']}s")
        if r["sizing"] == "frac_legacy" and r["gross"] > 1.0:
            print(f"  ⚠️ 旧 frac 口径且 Σ|w|={r['gross']} > 1：实盘风控 GROSS_EXCEEDED 会拦。"
                  "请把策略迁到 weight 口径（crypto_trend_daily_v3 已有）。")
        for s, w in sorted(r["targets"].items(), key=lambda kv: -abs(kv[1]))[:12]:
            print(f"  {s:16s} {w:+.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
