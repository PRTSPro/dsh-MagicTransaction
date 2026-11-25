# -*- coding: utf-8 -*-
"""研究工场 · 加密面板导出器：`ducklake_crypto_v2` → RD-Agent 认的 h5 面板。

契约（RD-Agent 1.0.0 实测）：
- 文件：`<data_folder>/daily_pv.h5`（全量）与 `<data_folder_debug>/daily_pv_debug.h5`（近端子集）
- 形状：DataFrame，index = `MultiIndex(instrument, datetime)`，列名带 `$` 前缀（qlib 算子风格）
- 只有 h5 已存在时 `get_data_folder_intro()` 才不会去导 qlib 数据

口径（防前视，DEF-20261117-04 P1 的判据）：
- 每个交易日只保留 `daily_universe.is_tradable = TRUE` 的标的；
- 再按当日 `qv_20d`（**过去 20 日**滚动成交额，非未来）取前 `--top`；
- 因子值只用 t 日收盘及之前的数据；**标签不在这里算**，由 runner 用 t+h 收益生成。

🔴 2026-11-23 扩频（`--freq`，默认 `1d` 逐位不变）：
- `--freq 1h`：K 线取 `freq='1h'`，**宇宙仍按日**（`daily_universe` 是日频）—— 当日 universe
  广播到该日每根 1h bar，资金费按 `date_trunc('hour', funding_time)` 落到 bar 起点并同小时求和。
  这样 1h 面板继承同一套 **pit 选池**；相比之下手搓面板用「2026-10 流动性中位」选池 = **选池前视**
  （2026-11-23 之前 `工作区\\研究工场_横截面1h_20261123\\_build_panel.py` 就是那样，已弃用）。
- 1h 判据相应改成「每小时标的数 ≤ top」，且 `$close` 空洞行直接丢弃（1h 偶有无成交桶）。

用法（宿主 `.venv`）：
    python apps\\research_lab\\cli.py panel [--start 2020-01-01] [--end 2026-10-31] [--top 60] [--freq 1d|1h]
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

# DuckDB 溢写盘（内存连接默认不溢写 ⇒ 大聚合会直接 OOM；显式给盘让它 spill）
TMP_DIR = ROOT / "_state" / "tmp_duck"


def build_panel(start: str, end: str, top: int, freq: str = "1d",
                with_metrics: bool = False) -> pd.DataFrame:
    """一条 SQL 出 K 线 + 当日可交易宇宙（qv_20d 前 top）+ 资金费聚合（+ 可选 metrics）。

    freq="1d"（默认）：日线，funding 按日求和，输出列 `d` = 日期。
    freq="1h"：小时线，universe 仍按日（当日宇宙广播到该日每根 bar），
               funding 按小时落桶（`date_trunc('hour', funding_time)`，bar 起点已知当次结算率），
               输出列 `d` = bar 起点时间戳。
    with_metrics=True：额外 LEFT JOIN `metrics_5m` 的桶末值（oi / lsr / taker_ls）。
               日频取当日末值，1h 取该小时末值（`arg_max(col, ts)`，不用 last 以免依赖扫描顺序）。
               ⚠️ metrics 只覆盖部分标的（2026-11 实测 669 只），缺的标的这三列为 NaN。
    """
    if freq not in ("1d", "1h", "4h"):
        raise ValueError(f"freq 只支持 1d/1h/4h，收到 {freq!r}")
    con = duckdb.connect()
    # 内存与溢写（AGENTS.md 内存红线：任何操作不得超 85%）。metrics_5m 有 1.6 亿行，
    # 不加 temp_directory 时内存连接 OOM 而非溢写 ⇒ 必须显式给溢写盘。
    #
    # 🔴 2026-11-24 实测降档（内存红线 H12）：原为 `memory_limit='6GB'`，未登记即被
    #    内存守卫 H12 判红（>MAX_GB_DEFAULT=4.0）。实测两条路径在 **4GB + 溢写** 下都跑通
    #    （psutil 200ms 轮询子进程 RSS，`工作区\_devmem_20261124\_h12_measure.json`）：
    #      ① 日频默认（--start 2020-01-01 --end 2026-10-31 --top 60）2.5s / 峰值 RSS 254MB /
    #         117,323 行（385 标的），与旧 6GB 产出的 `工作区\研究工场\_panel\daily_pv.parquet`
    #         逐值对拍索引全等、11 列 max_abs_diff ≤ 6.94e-18（仅 $funding_sum 求和顺序）；
    #      ② 最重路径（1h + --with-metrics，metrics_5m 1.6 亿行，--top 216）35s /
    #         峰值 RSS 3,855MB（< 4GB 上限）/ 7,029,646 行（512 标的 × 51,120 根 bar）。
    #    ⇒ 4GB 够用，**不登记 OVERSIZE_REGISTRY**；threads 保持 6（改线程数会改 double 求和的
    #    并行切分 ⇒ 面板数值可能出现 1e-16 级漂移，破坏逐位对拍）。
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    con.execute("SET memory_limit='4GB'")
    con.execute("SET threads=6")
    con.execute(f"SET temp_directory='{TMP_DIR.as_posix()}'")
    lake_attach(con, "crypto", ro=True, use=True)

    if freq == "1d":
        metric_cols = (",\n               mt.oi, mt.lsr, mt.taker_ls" if with_metrics else "")
        metric_join = ("\n        LEFT JOIN mt ON mt.symbol = k.symbol AND mt.d = k.d"
                       if with_metrics else "")
        metric_cte = (f"""
        , mt AS (
            SELECT m.symbol, CAST(m.ts AS DATE) AS d,
                   arg_max(m.sum_open_interest, m.ts) AS oi,
                   arg_max(m.count_long_short_ratio, m.ts) AS lsr,
                   avg(m.sum_taker_long_short_vol_ratio) AS taker_ls
            FROM metrics_5m m
            WHERE m.ts >= DATE '{start}' AND m.ts <= TIMESTAMP '{end} 23:59:59'
            GROUP BY 1, 2
        )""" if with_metrics else "")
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
        ){metric_cte}
        SELECT k.symbol, k.d, k.open, k.high, k.low, k.close, k.volume, k.quote_volume,
               k.trades, k.taker_buy_ratio,
               coalesce(f.funding_sum, 0.0) AS funding_sum,
               coalesce(f.funding_n, 0) AS funding_n,
               u.qv_rank{metric_cols}
        FROM k
        JOIN u ON u.symbol = k.symbol AND u.d = k.d
        LEFT JOIN f ON f.symbol = k.symbol AND f.d = k.d{metric_join}
        WHERE u.is_tradable AND u.qv_rank <= {top}
        ORDER BY k.symbol, k.d
        """
    else:  # 1h / 4h
        # 2026-11-25 老板令「降到 4h」：kline 原生就有 `freq='4h'`（3,047,615 行 / 529 标的 /
        # 2020-01-01~2026-11-24），桶边界 UTC 00/04/08/12/16/20，**不需要从 1h 聚合**。
        # funding / metrics_5m 用同一个 4h 桶对齐（`floor(epoch/14400)*14400`，等价 time_bucket）。
        _bar_sec = 3600 if freq == "1h" else 14400
        _ts_end = "23:00:00" if freq == "1h" else "20:00:00"
        _bucket = (
            "date_trunc('hour', {c})" if freq == "1h"
            else f"to_timestamp(floor(epoch({{c}}) / {_bar_sec}) * {_bar_sec})"
        )
        metric_cols = (",\n               mt.oi, mt.lsr, mt.taker_ls" if with_metrics else "")
        metric_join = ("\n        LEFT JOIN mt ON mt.symbol = k.symbol AND mt.d = k.d"
                       if with_metrics else "")
        metric_cte = (f"""
        , mt AS (
            SELECT m.symbol, {_bucket.format(c="m.ts")} AS d,
                   arg_max(m.sum_open_interest, m.ts) AS oi,
                   arg_max(m.count_long_short_ratio, m.ts) AS lsr,
                   avg(m.sum_taker_long_short_vol_ratio) AS taker_ls
            FROM metrics_5m m
            WHERE m.ts >= TIMESTAMP '{start} 00:00:00' AND m.ts <= TIMESTAMP '{end} 23:59:59'
            GROUP BY 1, 2
        )""" if with_metrics else "")
        sql = f"""
        WITH k AS (
            SELECT symbol, ts AS d, open, high, low, close, volume, quote_volume,
                   trades, taker_buy_volume,
                   CASE WHEN volume > 0 THEN taker_buy_volume / volume ELSE NULL END AS taker_buy_ratio
            FROM kline
            WHERE freq = '{freq}' AND ts >= TIMESTAMP '{start} 00:00:00'
              AND ts <= TIMESTAMP '{end} {_ts_end}'
        ),
        u AS (
            SELECT symbol, trade_date AS d, qv_20d, is_tradable,
                   row_number() OVER (PARTITION BY trade_date ORDER BY qv_20d DESC) AS qv_rank
            FROM daily_universe
            WHERE trade_date >= DATE '{start}' AND trade_date <= DATE '{end}'
        ),
        f AS (
            SELECT symbol, {_bucket.format(c="funding_time")} AS d,
                   sum(funding_rate) AS funding_sum,
                   avg(funding_rate) AS funding_mean,
                   count(*) AS funding_n
            FROM funding
            WHERE funding_time >= TIMESTAMP '{start} 00:00:00'
              AND funding_time <= TIMESTAMP '{end} 23:59:59'
            GROUP BY 1, 2
        ){metric_cte}
        SELECT k.symbol, k.d, k.open, k.high, k.low, k.close, k.volume, k.quote_volume,
               k.trades, k.taker_buy_ratio,
               coalesce(f.funding_sum, 0.0) AS funding_sum,
               coalesce(f.funding_n, 0) AS funding_n,
               u.qv_rank{metric_cols}
        FROM k
        JOIN u ON u.symbol = k.symbol AND u.d = CAST(k.d AS DATE)
        LEFT JOIN f ON f.symbol = k.symbol AND f.d = k.d{metric_join}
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
    # metrics 三列（只有 with_metrics=True 时存在；缺覆盖的标的为 NaN，不填 0 —— 填 0 会被误读成"真的没有持仓"）
    # ⚠️ 必须用 .to_numpy()：df 的索引是 RangeIndex、out 的索引是 MultiIndex，直接赋值会按索引对齐 ⇒ 整列 NaN
    for src, dst in (("oi", "$oi"), ("lsr", "$lsr"), ("taker_ls", "$taker_ls")):
        if src in df.columns:
            out[dst] = df[src].astype("float64").to_numpy()
    return out.sort_index()


def export(
    out_dir: Path,
    out_debug_dir: Path,
    start: str = "2020-01-01",
    end: str = "2026-10-31",
    top: int = 60,
    debug_start: str = "",
    freq: str = "1d",
    name: str = "daily_pv",
    with_metrics: bool = False,
) -> int:
    """导出面板到 parquet（宿主无 pytables，h5 由容器内 `parquet_to_h5.py` 转换）。

    freq="1h" 时 `$close` 公空洞行会被丢弃（1h 偶有无成交桶），断言相应改成「每 bar 标的数 ≤ top」。
    with_metrics=True 追加 `$oi/$lsr/$taker_ls`（来自 metrics_5m；缺覆盖的标的为 NaN）。
    """
    raw = build_panel(start, end, top, freq=freq, with_metrics=with_metrics)
    if raw.empty:
        print("面板为空：检查 daily_universe / kline 的窗口与 freq")
        return 1
    panel = to_panel(raw)
    if freq != "1d":
        # 1h：偶有无成交桶（close 空）⇒ 丢弃；日频维持原来的「全非空」硬断言
        before = len(panel)
        panel = panel.dropna(subset=["$close"])
        dropped = before - len(panel)
        if dropped:
            print(f"丢弃 $close 空值行 {dropped:,}（{dropped / max(before, 1) * 100:.3f}%）")

    # ---- 对账判据（必须能变红）----
    unit = "days" if freq == "1d" else "bars"
    n_units = panel.index.get_level_values("datetime").nunique()
    n_syms = panel.index.get_level_values("instrument").nunique()
    per_unit = panel.groupby(level="datetime").size()
    print(f"rows={len(panel):,} syms={n_syms} {unit}={n_units} "
          f"per_{unit[:-1]} min/med/max={per_unit.min()}/{int(per_unit.median())}/{per_unit.max()}")
    print(f"date range = {panel.index.get_level_values('datetime').min()} .. "
          f"{panel.index.get_level_values('datetime').max()}")
    print("NaN 比例（关键列）：",
          {c: round(float(panel[c].isna().mean()), 4) for c in ("$close", "$taker_buy_ratio", "$funding_sum")})
    assert per_unit.max() <= top, f"每{unit[:-1]}标的数超过 top，过滤没生效"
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

    panel.to_parquet(out_dir / f"{name}.parquet")
    debug.to_parquet(out_debug_dir / f"{name}_debug.parquet")
    print(f"写出 {out_dir / f'{name}.parquet'}  {len(panel):,} 行  "
          f"{(out_dir / f'{name}.parquet').stat().st_size / 1e6:.2f} MB")
    print(f"写出 {out_debug_dir / f'{name}_debug.parquet'}  {len(debug):,} 行  "
          f"{(out_debug_dir / f'{name}_debug.parquet').stat().st_size / 1e6:.2f} MB")

    try:
        import tables  # noqa: F401
        panel.to_hdf(out_dir / f"{name}.h5", key="data", mode="w")
        debug.to_hdf(out_debug_dir / f"{name}_debug.h5", key="data", mode="w")
        print("宿主侧也写好了 h5")
    except ImportError:
        print("宿主无 pytables ⇒ h5 待容器内转换：cli.py h5")

    # 抽样对拍：最后一根 bar 的头几行，人工可核
    day = panel.index.get_level_values("datetime").max()
    print(f"\n抽样 {day}：")
    print(panel.xs(day, level="datetime")[["$close", "$taker_buy_ratio"]].head(3).to_string())
    return 0
