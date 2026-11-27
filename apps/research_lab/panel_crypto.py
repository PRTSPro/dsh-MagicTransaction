# -*- coding: utf-8 -*-
"""研究工场 · 加密面板导出器：`ducklake_crypto_v2` → RD-Agent 认的 h5 面板。

契约（RD-Agent 1.0.0 实测）：
- 文件：`<data_folder>/daily_pv.h5`（全量）与 `<data_folder_debug>/daily_pv_debug.h5`（近端子集）
- 形状：DataFrame，index = `MultiIndex(instrument, datetime)`，列名带 `$` 前缀（qlib 算子风格）
- 只有 h5 已存在时 `get_data_folder_intro()` 才不会去导 qlib 数据

口径（防前视，DEF-20261117-04 P1 的判据）：
- 每个交易日只保留 `daily_universe.is_tradable = TRUE` 的标的；
- 选池两条路（`--pool`，2026-11-28 老板令「以流动性为闸门筛选」）：
  · `top`（默认，旧口径逐位不变）：再按当日 `qv_20d`（**过去 20 日**滚动成交额，非未来）取前 `--top`；
  · `liq`：`qv_20d > --liq-min`（缺省 $20M）—— 池宽随行情自然伸缩（2022 起 85~111 只），
    不再像固定 top-92 那样在 2026 只覆盖 17% 的可交易广度（522 只）。墙体实测见
    `工作区\\挖掘系统优化_20261127\\优化方案_v1.md` §2.2。
- 因子值只用 t 日收盘及之前的数据；**标签不在这里算**，由 runner 用 t+h 收益生成。

🔴 2026-11-23 扩频（`--freq`，默认 `1d` 逐位不变）：
- `--freq 1h`：K 线取 `freq='1h'`，**宇宙仍按日**（`daily_universe` 是日频）—— 当日 universe
  广播到该日每根 1h bar，资金费按 `date_trunc('hour', funding_time)` 落到 bar 起点并同小时求和。
  这样 1h 面板继承同一套 **pit 选池**；相比之下手搓面板用「2026-10 流动性中位」选池 = **选池前视**
  （2026-11-23 之前 `工作区\\研究工场_横截面1h_20261123\\_build_panel.py` 就是那样，已弃用）。
- 1h 判据相应改成「每小时标的数 ≤ top」，且 `$close` 空洞行直接丢弃（1h 偶有无成交桶）。

🔴 2026-11-28 面板扩列（点2，老板 m00232「只加数据库里有的」）：`--with-metrics` 从 3 列扩到 8 列
（新增 `$oi_value/$top_lsr/$top_cnt` 来自 `metrics_5m`，`$funding_ann/$funding_period_h` 来自
`funding_effective`）⇒ 4h 面板 = 21 列（14 原有 + 5 新增 + 2 索引）。**为什么是这 5 列**：
`long_short` / `taker_ratio` 两张长表 2024-03~2026-08 整段空 30 个月（已挂 `DEF-20261127-01`），
同源指标在 `metrics_5m` 里是连续的，所以只接 `metrics_5m` 与 `funding_effective`。
切分（P 压测 2022 / T 训练 2023-01~2026-10 / O 终验 2025-01~2026-10）在导出时写入 `manifest.json` 并断言边界。

用法（宿主 `.venv`）：
    python apps\\research_lab\\cli.py panel [--start 2020-01-01] [--end 2026-10-31] [--top 60] [--freq 1d|1h|4h]
    python apps\\research_lab\\cli.py panel --freq 4h --pool liq --with-metrics   # → _panel_4h_liq20
"""
from __future__ import annotations

import json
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

# 2026-11-28 点2：`--with-metrics` 追加的 8 列（前 3 个是 2026-11-23 起的旧列，列名与值不变）
PANEL_METRIC_COLUMNS = (
    "$oi", "$lsr", "$taker_ls",
    "$oi_value", "$top_lsr", "$top_cnt",
    "$funding_ann", "$funding_period_h",
)

POOL_TOP = "top"          # 旧口径：当日 qv_20d 前 top 名
POOL_LIQ = "liq"          # 新口径：qv_20d > liq_min（流动性闸门，池宽自然伸缩）
LIQ_MIN_DEFAULT = 20e6    # 闸门缺省 $20M（2022 起池宽 85~111，日均 101.7）

# 切分正本 = `工作区\挖掘系统优化_20261127\优化方案_v1.md` §2.3（老板 m00232「拉长训练段、取消验证」）：
#   P 压测 2022（不参与选择；2022 衍生列缺 32.8%~86.4%，只作稳定性旁证）
#   T 训练 2023-01-01~2026-10-31（**全部闸与评分都在这段算**）
#   O 终验 2025-01-01~2026-10-31（保留既有 O 段定义以便与历史读数对齐；**不再作为选择依据**）
# V 段（2024-07~2024-12）已取消。
PANEL_SEGMENTS = (
    ("P", "2022-01-01", "2022-12-31"),
    ("T", "2023-01-01", "2026-10-31"),
    ("O", "2025-01-01", "2026-10-31"),
)

# DuckDB 溢写盘（内存连接默认不溢写 ⇒ 大聚合会直接 OOM；显式给盘让它 spill）
TMP_DIR = ROOT / "_state" / "tmp_duck"


def _ffill_funding(df: pd.DataFrame) -> pd.DataFrame:
    """把 `funding_ann` / `funding_period_h` 按标的向前填充（只看过去，不跨标的）。

    为什么需要：资金费是**事件型**的（主流 8h 结算，2026 起部分 1h）⇒ 4h 面板里约一半的 bar
    没有结算事件，LEFT JOIN 后是 NaN。NaN 在这里不是「缺数据」而是「该 bar 无结算」，若原样交给
    因子，「有没有结算」会变成一个假的横截面维度。`period_h` / `annualized` 描述的是**当前生效**的
    费率口径 ⇒ 用该标的最近一次结算值前填（`ffill` 只用过去行，无前视）。
    """
    cols = [c for c in ("funding_ann", "funding_period_h") if c in df.columns]
    if not cols or df.empty:
        return df
    df = df.sort_values(["symbol", "d"], kind="stable")
    df[cols] = df.groupby("symbol", sort=False)[cols].ffill()
    return df


def build_panel(start: str, end: str, top: int, freq: str = "1d",
                with_metrics: bool = False, liq_min: float | None = None) -> pd.DataFrame:
    """一条 SQL 出 K 线 + 当日可交易宇宙（qv_20d 前 top 或流动性闸门）+ 资金费聚合（+ 可选 metrics）。

    freq="1d"（默认）：日线，funding 按日求和，输出列 `d` = 日期。
    freq="1h"：小时线，universe 仍按日（当日宇宙广播到该日每根 bar），
               funding 按小时落桶（`date_trunc('hour', funding_time)`，bar 起点已知当次结算率），
               输出列 `d` = bar 起点时间戳。
    with_metrics=True：额外 LEFT JOIN `metrics_5m` 的桶末值（oi / lsr / taker_ls / oi_value /
               top_lsr / top_cnt）与 `funding_effective`（funding_ann / funding_period_h）。
               日频取当日末值，1h/4h 取该桶末值（`arg_max(col, ts)`，不用 last 以免依赖扫描顺序）。
               ⚠️ metrics 只覆盖部分标的（2026-11 实测 669 只），缺的标的这些列为 NaN。
    liq_min：非 None 时改用流动性闸门 `is_tradable AND qv_20d > liq_min`（忽略 top）；
               缺省 None = 旧口径 top-N，逐位不变。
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

    # 选池两条路（2026-11-28 点2）：pool_where 是唯一分叉，其余 SQL 完全同构。
    if liq_min is None:
        pool_where = f"u.is_tradable AND u.qv_rank <= {int(top)}"
    else:
        pool_where = f"u.is_tradable AND u.qv_20d > {float(liq_min)}"

    # metrics / funding_effective 的 8 列（点2）：桶末值 arg_max + 桶内均值
    _mcols = (
        "arg_max(m.sum_open_interest, m.ts) AS oi,\n"
        "                   arg_max(m.count_long_short_ratio, m.ts) AS lsr,\n"
        "                   avg(m.sum_taker_long_short_vol_ratio) AS taker_ls,\n"
        "                   arg_max(m.sum_open_interest_value, m.ts) AS oi_value,\n"
        "                   arg_max(m.sum_toptrader_long_short_ratio, m.ts) AS top_lsr,\n"
        "                   arg_max(m.count_toptrader_long_short_ratio, m.ts) AS top_cnt"
    )
    _fecols = (
        "arg_max(e.annualized, e.funding_time) AS funding_ann,\n"
        "                   arg_max(e.period_h, e.funding_time) AS funding_period_h"
    )
    _sel_metrics = (
        ",\n               mt.oi, mt.lsr, mt.taker_ls, mt.oi_value, mt.top_lsr, mt.top_cnt"
        ",\n               fe.funding_ann, fe.funding_period_h"
        if with_metrics else ""
    )

    if freq == "1d":
        metric_join = ("\n        LEFT JOIN mt ON mt.symbol = k.symbol AND mt.d = k.d"
                       "\n        LEFT JOIN fe ON fe.symbol = k.symbol AND fe.d = k.d"
                       if with_metrics else "")
        metric_cte = (f"""
        , mt AS (
            SELECT m.symbol, CAST(m.ts AS DATE) AS d,
                   {_mcols}
            FROM metrics_5m m
            WHERE m.ts >= DATE '{start}' AND m.ts <= TIMESTAMP '{end} 23:59:59'
            GROUP BY 1, 2
        ),
        fe AS (
            SELECT e.symbol, CAST(e.funding_time AS DATE) AS d,
                   {_fecols}
            FROM funding_effective e
            WHERE e.funding_time >= DATE '{start}' AND e.funding_time <= TIMESTAMP '{end} 23:59:59'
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
               u.qv_rank{_sel_metrics}
        FROM k
        JOIN u ON u.symbol = k.symbol AND u.d = k.d
        LEFT JOIN f ON f.symbol = k.symbol AND f.d = k.d{metric_join}
        WHERE {pool_where}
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
        metric_join = ("\n        LEFT JOIN mt ON mt.symbol = k.symbol AND mt.d = k.d"
                       "\n        LEFT JOIN fe ON fe.symbol = k.symbol AND fe.d = k.d"
                       if with_metrics else "")
        metric_cte = (f"""
        , mt AS (
            SELECT m.symbol, {_bucket.format(c="m.ts")} AS d,
                   {_mcols}
            FROM metrics_5m m
            WHERE m.ts >= TIMESTAMP '{start} 00:00:00' AND m.ts <= TIMESTAMP '{end} 23:59:59'
            GROUP BY 1, 2
        ),
        fe AS (
            SELECT e.symbol, {_bucket.format(c="e.funding_time")} AS d,
                   {_fecols}
            FROM funding_effective e
            WHERE e.funding_time >= TIMESTAMP '{start} 00:00:00'
              AND e.funding_time <= TIMESTAMP '{end} 23:59:59'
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
               u.qv_rank{_sel_metrics}
        FROM k
        JOIN u ON u.symbol = k.symbol AND u.d = CAST(k.d AS DATE)
        LEFT JOIN f ON f.symbol = k.symbol AND f.d = k.d{metric_join}
        WHERE {pool_where}
        ORDER BY k.symbol, k.d
        """
    df = con.execute(sql).df()
    con.close()
    if with_metrics:
        df = _ffill_funding(df)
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
    # metrics / funding_effective 的 8 列（只有 with_metrics=True 时存在；缺覆盖的标的为 NaN，不填 0 ——
    # 填 0 会被误读成"真的没有持仓"）
    # ⚠️ 必须用 .to_numpy()：df 的索引是 RangeIndex、out 的索引是 MultiIndex，直接赋值会按索引对齐 ⇒ 整列 NaN
    for src, dst in (("oi", "$oi"), ("lsr", "$lsr"), ("taker_ls", "$taker_ls"),
                     ("oi_value", "$oi_value"), ("top_lsr", "$top_lsr"), ("top_cnt", "$top_cnt"),
                     ("funding_ann", "$funding_ann"), ("funding_period_h", "$funding_period_h")):
        if src in df.columns:
            out[dst] = df[src].astype("float64").to_numpy()
    return out.sort_index()


def require_panel_columns(panel: pd.DataFrame) -> list[str]:
    """21 列契约（11 基础 + 8 衍生 + 2 级索引）：列缺失 / 多出 / 顺序变 / 索引名变 都判红。

    为什么管顺序：研究层的因子按列名取数，但 `rd_loop` 的 prompt 会把列清单念给 LLM ——
    顺序漂移会让「同一份 prompt 指纹」对应不同面板（R2 的另一半：口径可复查）。
    """
    want = list(PANEL_COLUMNS) + list(PANEL_METRIC_COLUMNS)
    got = list(panel.columns)
    assert got == want, (f"面板列不符（期望 {len(want)} 个数据列，实际 {len(got)}）："
                         f"{sorted(set(want) ^ set(got))}")
    assert list(panel.index.names) == ["instrument", "datetime"], f"索引名不符：{panel.index.names}"
    return got


def panel_dir_label(freq: str, liq_min: float | None) -> str:
    """面板目录名（唯一来源，判据 P6）：`_panel_4h` / `_panel_4h_liq20` / `_panel`（日频）。"""
    tag = "" if freq == "1d" else f"_{freq}"
    if liq_min is not None:
        return f"_panel{tag}_liq{int(round(float(liq_min) / 1e6))}"
    return f"_panel{tag}"


def universe_counts(start: str, end: str, liq_min: float) -> pd.Series:
    """逐日流动性闸门的只数（只查 `daily_universe`，供导出时断言「面板只数 == 闸门实测」R2）。

    为什么必须独立查一次：面板是 `kline × universe` 的 JOIN，任何一侧的过滤写错都会让只数变少/变多，
    而「少了」在面板里看不出来（只是样本变小）⇒ 必须拿闸门自己的计数当 oracle。
    """
    con = duckdb.connect()
    con.execute("SET memory_limit='1GB'")
    lake_attach(con, "crypto", ro=True, use=True)
    df = con.execute(f"""
        SELECT trade_date AS d, count(*) AS n
        FROM daily_universe
        WHERE trade_date >= DATE '{start}' AND trade_date <= DATE '{end}'
          AND is_tradable AND qv_20d > {float(liq_min)}
        GROUP BY 1 ORDER BY 1
    """).df()
    con.close()
    return pd.Series(df["n"].to_numpy(), index=pd.to_datetime(df["d"]))


def segment_report(panel: pd.DataFrame) -> dict:
    """P/T/O 三段的行数 + 逐列 null 率（切分门 R3 的载体，只报不动数据）。"""
    dts = pd.to_datetime(panel.index.get_level_values("datetime"))
    out: dict[str, dict] = {}
    for name, lo, hi in PANEL_SEGMENTS:
        m = (dts >= pd.Timestamp(lo)) & (dts <= pd.Timestamp(hi + " 23:59:59"))
        sub = panel[m]
        out[name] = {
            "start": lo,
            "end": hi,
            "rows": int(len(sub)),
            "syms": int(sub.index.get_level_values("instrument").nunique()) if len(sub) else 0,
            "null_pct": ({c: round(float(sub[c].isna().mean() * 100), 3) for c in sub.columns}
                         if len(sub) else {}),
        }
    return out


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
    liq_min: float | None = None,
) -> int:
    """导出面板到 parquet（宿主无 pytables，h5 由容器内 `parquet_to_h5.py` 转换）。

    freq="1h" 时 `$close` 公空洞行会被丢弃（1h 偶有无成交桶），断言相应改成「每 bar 标的数 ≤ top」。
    with_metrics=True 追加 8 列（`$oi/$lsr/$taker_ls` + `$oi_value/$top_lsr/$top_cnt` 来自 metrics_5m；
    `$funding_ann/$funding_period_h` 来自 funding_effective）。缺覆盖的标的为 NaN。
    liq_min 非 None ⇒ 池口径 = 流动性闸门（`qv_20d > liq_min`）；落盘目录名由 cli 决定（`_panel_4h_liq20`）。
    同时写 `<name>_manifest.json`：池口径 / 窗口 / 列清单 / P·T·O 三段行数与 null 率（判据 R2/R3 的载体）。
    """
    raw = build_panel(start, end, top, freq=freq, with_metrics=with_metrics, liq_min=liq_min)
    pool = POOL_LIQ if liq_min is not None else POOL_TOP
    print("池口径 = " + (f"liq（qv_20d > ${liq_min / 1e6:.1f}M）" if liq_min is not None
                        else f"top（qv_rank <= {top}）"))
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
    if liq_min is None:
        assert per_unit.max() <= top, f"每{unit[:-1]}标的数超过 top，过滤没生效"
    assert panel["$close"].notna().all(), "收盘价有空值"
    assert (panel["$close"] > 0).all(), "存在非正收盘价"

    # ---- R2：池口径对拍（2026-11-28 点2，必须能变红）----
    # top 口径 → 只数上限 = top；liq 口径 → 每根 bar 的只数必须 == 当日闸门实测计数（独立 oracle）。
    if liq_min is not None:
        exp = universe_counts(start, end, float(liq_min))
        cnt = panel.groupby(level="datetime").size()
        day = pd.Index(pd.to_datetime(cnt.index)).normalize()
        e = exp.reindex(day)
        if bool(e.isna().any()):
            print(f"⚠️ 闸门计数缺 {int(e.isna().sum())} 个日期（daily_universe 没覆盖到面板日期）")
        gap = cnt.to_numpy() - e.fillna(0).to_numpy()
        over = int((gap > 0).sum())
        short = int((gap < 0).sum())
        print(f"池宽对拍：bar={len(cnt)} 多了={over} 少了={short} "
              f"最差缺口={int(gap.min()) if len(gap) else 0} 只 / 闸门 max={int(e.max())}")
        assert over == 0, "面板标的数超过当日流动性闸门（过滤没生效）"
        # 少于闸门 = kline 该 bar 缺标的（源侧缺 bar 或未上市），允许但必须留痕；超过 5% 的 bar 有缺口就判红
        assert short / max(len(cnt), 1) <= 0.05, (
            f"{short}/{len(cnt)} 根 bar 的标的数少于闸门（>5%）⇒ 面板覆盖不足，别拿它跑挖掘")
        # 21 列契约（11 原有 + 8 衍生 + 2 索引）：少一列就红
        require_panel_columns(panel)

    # ---- R3：切分边界（P/T/O）----
    seg = segment_report(panel)
    seg_txt = " / ".join(f"{k} {seg[k]['rows']:,} 行 {seg[k]['syms']} 只" for k in seg)
    print(f"分段：{seg_txt}")
    assert seg["T"]["rows"] > 0, "训练段 T（2023-01-01~2026-10-31）面板里没有数据 ⇒ 切分与窗口不一致"
    _w0 = pd.Timestamp(panel.index.get_level_values("datetime").min())
    _w1 = pd.Timestamp(panel.index.get_level_values("datetime").max())
    _t_end = pd.Timestamp(PANEL_SEGMENTS[1][2])
    if pd.Timestamp(end) >= _t_end:
        # 生产口径（请求覆盖到 2026-10-31）：面板必须真的吃到 T 段终点，否则闸会在半段上算
        assert _w1 >= _t_end, "面板没覆盖到 T 段终点（2026-10-31）⇒ 闸会在半段上算"
    else:
        # 短窗口（调试/烟测）：只要求不早于请求终点，避免「请求了却没数据」
        assert _w1 >= pd.Timestamp(end) - pd.Timedelta(days=3), f"面板终点 {_w1} 早于请求的 {end} 3 天以上"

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
    # manifest（R2/R3 的落盘载体：池口径、窗口、列清单、三段 null 率一次写全，后续 run 可复查口径）
    manifest = {
        "panel_version": 2,
        "built_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "builder": "apps/research_lab/panel_crypto.py::export",
        "freq": freq,
        "pool": pool,
        "top": None if liq_min is not None else int(top),
        "liq_min": None if liq_min is None else float(liq_min),
        "window": [str(_w0), str(_w1)],
        "rows": int(len(panel)),
        "syms": int(n_syms),
        "columns": list(panel.columns),
        "index": list(panel.index.names),
        "segments": seg,
    }
    (out_dir / f"{name}_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写出 {out_dir / f'{name}_manifest.json'}")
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
