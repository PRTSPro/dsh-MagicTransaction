# -*- coding: utf-8 -*-
"""研究工场 · 加密日频面板导出器：`ducklake_crypto_v2` → RD-Agent 认的 h5 面板。

契约（RD-Agent 1.0.0 实测）：
- 文件：`<data_folder>/daily_pv.h5`（全量）与 `<data_folder_debug>/daily_pv_debug.h5`（近端子集）
- 形状：DataFrame，index = `MultiIndex(instrument, datetime)`，列名带 `$` 前缀（qlib 算子风格）
- 只有 h5 已存在时 `get_data_folder_intro()` 才不会去导 qlib 数据

口径（防前视，DEF-20261117-04 P1 的判据）：
- 每个交易日只保留 `daily_universe.is_tradable = TRUE` 的标的；
- 再按当日 `qv_20d`（**过去 20 日**滚动成交额，非未来）取前 `--top`；
- 因子值只用 t 日收盘及之前的数据；**标签不在这里算**，由 runner 用 t+h 收益生成。

用法（宿主 `.venv`）：
    python apps\\research_lab\\cli.py panel [--start 2020-01-01] [--end 2026-10-31] [--top 60]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

from lakedb import lake_attach  # noqa: E402

PANEL_COLUMNS = (
    "$open", "$high", "$low", "$close", "$volume", "$amount",
    "$factor", "$trades", "$taker_buy_ratio", "$funding_sum", "$funding_n",
)


def build_panel(start: str, end: str, top: int) -> pd.DataFrame:
    """一条 SQL 出日线 + 当日可交易宇宙（qv_20d 前 top）+ 资金费日聚合。"""
    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)

    sql = f"""
    WITH k AS (
        SELECT symbol, CAST(ts AS DATE) AS d, open, high, low, close, volume, quote_volume,
               trades, taker_buy_volume,
               CASE WHEN volume > 0 THEN taker_buy_volume / volume ELSE NULL END AS taker_buy_ratio
        FROM kline
        WHERE freq = '1d' AND ts >= DATE '{start}' AND ts <= DATE '{end}'
    ),
    u AS (
        SELECT symbol, trade_date AS d, qv_20d, is_tradable,
               row_number() OVER (PARTITION BY trade_date ORDER BY qv_20d DESC) AS qv_rank
        FROM daily_universe
        WHERE trade_date >= DATE '{start}' AND trade_date <= DATE '{end}'
    ),
    f AS (
        SELECT symbol, CAST(funding_time AS DATE) AS d,
               sum(funding_rate) AS funding_sum,
               avg(funding_rate) AS funding_mean,
               count(*) AS funding_n
        FROM funding
        WHERE funding_time >= DATE '{start}' AND funding_time <= DATE '{end}'
        GROUP BY 1, 2
    )
    SELECT k.symbol, k.d, k.open, k.high, k.low, k.close, k.volume, k.quote_volume,
           k.trades, k.taker_buy_ratio,
           coalesce(f.funding_sum, 0.0) AS funding_sum,
           coalesce(f.funding_n, 0) AS funding_n,
           u.qv_rank
    FROM k
    JOIN u ON u.symbol = k.symbol AND u.d = k.d
    LEFT JOIN f ON f.symbol = k.symbol AND f.d = k.d
    WHERE u.is_tradable AND u.qv_rank <= {top}
    ORDER BY k.symbol, k.d
    """
    df = con.execute(sql).df()
    con.close()
    return df


def to_panel(df: pd.DataFrame) -> pd.DataFrame:
    """转成 RD-Agent 形状：MultiIndex(instrument, datetime) + `$` 列。"""
    out = pd.DataFrame(
        {
            "$open": df["open"].astype("float64"),
            "$high": df["high"].astype("float64"),
            "$low": df["low"].astype("float64"),
            "$close": df["close"].astype("float64"),
            "$volume": df["volume"].astype("float64"),
            "$amount": df["quote_volume"].astype("float64"),
            "$factor": 1.0,
            "$trades": df["trades"].astype("float64"),
            "$taker_buy_ratio": df["taker_buy_ratio"].astype("float64"),
            "$funding_sum": df["funding_sum"].astype("float64"),
            "$funding_n": df["funding_n"].astype("float64"),
        }
    )
    out.index = pd.MultiIndex.from_arrays(
        [df["symbol"].astype(str).values, pd.to_datetime(df["d"]).values],
        names=["instrument", "datetime"],
    )
    return out.sort_index()


def export(
    out_dir: Path,
    out_debug_dir: Path,
    start: str = "2020-01-01",
    end: str = "2026-10-31",
    top: int = 60,
    debug_start: str = "",
) -> int:
    """导出面板到 parquet（宿主无 pytables，h5 由容器内 `parquet_to_h5.py` 转换）。"""
    raw = build_panel(start, end, top)
    if raw.empty:
        print("面板为空：检查 daily_universe / kline 的窗口")
        return 1
    panel = to_panel(raw)

    # ---- 对账判据（必须能变红）----
    n_days = panel.index.get_level_values("datetime").nunique()
    n_syms = panel.index.get_level_values("instrument").nunique()
    per_day = panel.groupby(level="datetime").size()
    print(f"rows={len(panel):,} syms={n_syms} days={n_days} "
          f"per_day min/med/max={per_day.min()}/{int(per_day.median())}/{per_day.max()}")
    print(f"date range = {panel.index.get_level_values('datetime').min().date()} .. "
          f"{panel.index.get_level_values('datetime').max().date()}")
    print("NaN 比例（关键列）：",
          {c: round(float(panel[c].isna().mean()), 4) for c in ("$close", "$taker_buy_ratio", "$funding_sum")})
    assert per_day.max() <= top, "每日标的数超过 top，过滤没生效"
    assert panel["$close"].notna().all(), "收盘价有空值"
    assert (panel["$close"] > 0).all(), "存在非正收盘价"

    out_dir.mkdir(parents=True, exist_ok=True)
    out_debug_dir.mkdir(parents=True, exist_ok=True)
    # 🔴 2026-11-18 实测教训：factor coder 的 execute("Debug") 与 runner 的 execute("All") 在同一个
    # workspace 里留下**符号链接残留**（只 unlink 同名的）；若 debug 面板是子集，硬编码
    # `daily_pv_debug.h5` 的因子实现会一直读子集 ⇒ dev 窗口整段 NaN、IC 全是 nan。
    # ⇒ 默认 debug 面板 = 全量窗口（11.7 万行，执行开销可忽略），彻底消掉这个分叉。
    debug_start = debug_start or start
    debug = panel[panel.index.get_level_values("datetime") >= pd.Timestamp(debug_start)]

    panel.to_parquet(out_dir / "daily_pv.parquet")
    debug.to_parquet(out_debug_dir / "daily_pv_debug.parquet")
    print(f"写出 {out_dir / 'daily_pv.parquet'}  {len(panel):,} 行  "
          f"{(out_dir / 'daily_pv.parquet').stat().st_size / 1e6:.2f} MB")
    print(f"写出 {out_debug_dir / 'daily_pv_debug.parquet'}  {len(debug):,} 行  "
          f"{(out_debug_dir / 'daily_pv_debug.parquet').stat().st_size / 1e6:.2f} MB")

    try:
        import tables  # noqa: F401
        panel.to_hdf(out_dir / "daily_pv.h5", key="data", mode="w")
        debug.to_hdf(out_debug_dir / "daily_pv_debug.h5", key="data", mode="w")
        print("宿主侧也写好了 h5")
    except ImportError:
        print("宿主无 pytables ⇒ h5 待容器内转换：cli.py h5")

    # 抽样对拍：最后一天的头几行，人工可核
    day = panel.index.get_level_values("datetime").max()
    print(f"\n抽样 {day.date()}：")
    print(panel.xs(day, level="datetime")[["$close", "$taker_buy_ratio"]].head(3).to_string())
    return 0
