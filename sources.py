# -*- coding: utf-8 -*-
"""策略数据源 —— 数据源全线切业务层（bars / bars_intraday 都是）。

装配口径（2026-09-29 双视图定稿，`bars="lake"` = `"lake2"` 等价别名）：
- **日线** `bars="lake"` ← `biz.day_adj` × `biz.raw_adj_factor`：`open/high/low/close` = **后复权**
  （信号/指标，历史不变可复现）、`raw_*` = **原始价**（撮合/涨跌停/手数/资金）、`adj_factor`
  —— 事后前复权（f_end 缩放）环节整体消失，见 materialize_bars_lake；
- **分钟** `bars_intraday="lake[:5min|:15min|:30min]"` ← `biz.minute_5_adj` 等 × `biz.raw_adj_factor`：
  同一双视图口径，从**决策日**出发自动生成 41 交易日窗口的成交快照（沿用 B2 分钟化配方，
  窗口逻辑不变），见 materialize_intraday；
- **`bars="kline"` / `bars_intraday="kline:…"` 已退役并 fail fast**（bad_args）——
  冻结库 `ducklake_bt` 退役中；`is_kline_spec` 判定函数保留，`materialize_bars` /
  冻结库相关实现（`_db_path` / `_materialize_bars_kline` / `_legacy_qfq_bars` / `KLINE_TABLES`）
已于 2026-09-29 统一清理，仅保留判定函数与 fail-fast 文案。
  按策略 **REQUIRES.fields** 现场装配宽表 → 物化到 `<out_dir>/inputs/bars.<freq>.parquet`
  供 Rust 引擎消费（引擎仍吃 parquet 文件，本模块把它变成自动化内部环节，不再有 bespoke
  导出脚本）——这条通路现在只服务业务层源。
- 派生列：ma5/10/20/30、pct_chg 按 REQUIRES 需求现场窗口计算（与 B2 导出脚本同配方）；
- 指标列（kdj_j/atr_14/…）：LEFT JOIN 指标库 `ind_day`（DuckLake `ducklake_ind`，别名 `ind`；
  形态与回落见 INDICATORS_DB / dblink.attach_ind）；**价格量纲指标**（PRICE_SCALE_IND_COLS）
  须与价格同尺度 —— kdj/macd/rsi 无量纲不缩放（2026-09-25 B2 实锤：atr 缩放口径错一方，
  止损线两侧错位）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import duckdb

from . import dblink
from .errors import BadArgs

# 2026-10-01 全项目 review 清理：回测冻结库 ducklake_bt 已于 2026-09-29 退役删除，
# `dblink.bt_spec/attach_bt` 两个函数**已不存在**（原注释为悬空引用，勿再照它去找函数）。
# 现状：`bars="kline"` / `bars_intraday="kline:*"` 一律 fail fast（bad_args，文案指向
# `bars="lake"`）；回测数据源只有 `bars="lake"` 双视图。
INDICATORS_DB = os.environ.get("STRATEGY_IND_DB") or None

# ---- lake 直连源（2026-09-28 直连改造：快照退役，bars/ind 现场从大库装配） ----
# bars="lake"：业务层 day_adj×raw_adj_factor 前复权化（口径与旧快照逐位同源）→
#   物化到 <out_dir>/inputs/bars.<freq>.parquet 供引擎（引擎仍吃 parquet，内部环节）；
# ind：由策略 CONFIG["fin_sql"] 指定的衍生视图 SQL 现算（fin_ttm_ev/fin_share_ev 事件表
#   来自口径正本 fin_point_views.sql 的物化，新鲜度由 dblink.check_point_freshness 守门）。

INTRADAY_LAKE_TABLES = {
    "5min": "minute_5_adj", "15min": "minute_15_adj", "30min": "minute_30_adj",
}
BASE_COLS = ("ts_code", "time", "open", "high", "low", "close", "vol", "amount")
DERIVED_WINDOWS = {"ma5": 5, "ma10": 10, "ma20": 20, "ma30": 30}  # 收盘均线（与 B2 导出同配方）
"""价格量纲指标列：必须 ÷f_end 与冻结库前复权价同尺度（其余 kdj/macd/rsi 无量纲）"""
PRICE_SCALE_IND_COLS = {"atr_14"}

# kline 源退役文案（2026-09-29 起 fail fast；冻结库 ducklake_bt 退役中）
KLINE_RETIRED_MSG = ('bars="kline" 已退役（冻结库 ducklake_bt 退役中）：'
                     '请改用 bars="lake"（双视图现场装配）')
INTRADAY_KLINE_RETIRED_MSG = ('bars_intraday="kline…" 已退役（冻结库 ducklake_bt 退役中）：'
                              '请改用 bars_intraday="lake[:5min|:15min|:30min]"'
                              '（业务层 biz.minute_*_adj 双视图现场装配）')


def is_kline_spec(x: Any) -> bool:
    """kline（冻结库）源判定 —— 判定保留，入口已 fail fast（退役中）。"""
    return isinstance(x, str) and (x == "kline" or x.startswith("kline:"))


def is_lake_spec(x: Any) -> bool:
    """业务层日线源判定（`"lake"` 与历史别名 `"lake2"` 语义相同）。"""
    return isinstance(x, str) and x.strip().lower() in ("lake", "lake2")


def is_intraday_lake_spec(x: Any) -> bool:
    """业务层分钟源判定：`"lake"`（缺省 5min）或 `"lake:<5min|15min|30min>"`。

    与日线 `bars="lake"` 同名同源（业务层），只是粒度后缀区分；真正的粒度校验在
    materialize_intraday 内（非法粒度报 bad_args，与既有 kline 粒度校验同款）。
    """
    if not isinstance(x, str):
        return False
    s = x.strip().lower()
    return s == "lake" or s.startswith("lake:")


def _sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _ind_day_columns() -> list[str]:
    """ind_day 列名探测（只读）—— 形态由 dblink.ind_spec 解析，DuckLake / 旧单体库通用。"""
    from . import dblink

    con = duckdb.connect()
    try:
        dblink.attach_ind(con)
        cols = [d[0] for d in con.execute("SELECT * FROM ind.ind_day LIMIT 0").description]
    finally:
        con.close()
    if not cols:
        raise BadArgs(f"指标库缺 ind_day 表：{dblink.ind_spec()[1]}")
    return cols


def _q(s: str) -> str:
    """SQL 单引号字面量转义。"""
    return "'" + s.replace("'", "''") + "'"


def materialize_bars(strat, spec: str, out_dir: Path, *, period: tuple[str | None, str | None] | None = None
                     ) -> tuple[str, dict]:
    """【已退役入口】kline 日线装配 —— 立即 bad_args，指向业务层 `bars="lake"`。

    2026-09-29：分钟侧切业务层后，冻结库 `ducklake_bt` 的**最后一个消费方也走了**，
    本入口按用户指示改为 fail fast（不再静默回退旧库）。函数体与 `_db_path` / `_legacy_qfq_bars`
    等冻结库实现**暂留**，由后续退役步骤统一删除（本步只封入口）。
    """
    raise BadArgs(KLINE_RETIRED_MSG)


def materialize_intraday(seeds, spec: str, out_dir: Path, *,
                         win_days: int = 41) -> tuple[str, dict]:
    """从**决策边沿的 (代码, 日) 对**生成分钟成交快照（**业务层** biz.minute_*_adj 双视图）。

    seeds：DataFrame(ts_code, time) 或 (ts_code, time) 列表 —— manage 模式传 buy 边沿行；
    单遍模式传全部决策行。窗口 = 每个 (代码, 决策日) + 后续 win_days 个交易日
    （15 到期 + 15 重试 + 3 defer + 8 缓冲，与 B2 分钟化 m1b 同配方）—— **窗口逻辑未改**。
    ⚠ 必须带 ts_code 维度：只按"日"过滤会把全市场股票装进来（2026-09-27 实锤：
    4.6GB/1.68 亿行 vs 正确 274MB/919 万行，引擎每组轮全读 → 单次回测十几分钟）。

    数据源（2026-09-29 切业务层，冻结库 ducklake_bt 消费方清零）：
    - 粒度 `spec = "lake"`（缺省 5min）或 `"lake:<5min|15min|30min>"` → `biz.minute_<N>_adj`；
    - `"kline…"` → **fail fast**（bad_args，指向 `bars_intraday="lake:…"`）；其它 → bad_args；
      **显式 parquet 路径透传不走本函数**（pipeline 直接当既有快照用，见 pipeline 分流）。
    - 日历窗口仍按 `biz.day_adj` 交易日历推（业务层同源，与日线 bars 天然对齐）。

    输出（**双视图**，口径同日线 materialize_bars_lake；列对齐既有 bars_intraday 契约）：
      `ts_code/time/open/high/low/close/vol/amount`（基础列；`time` 仍 TIMESTAMP —— 与
      decisions 的 time 类型一致，`input.rs` 的 time_ty 校验要求）
      + `raw_open/raw_high/raw_low/raw_close`（原始价 = 后复权 ÷ 当日因子，撮合/涨跌停用）
      + `close_raw` 别名（fin_sql 衍生视图按此名取原始价）+ `adj_factor` + `d8`。
    —— 日线与分钟**两侧都有 raw_* 四列**，引擎的双快照口径守门（一侧有一侧没有 → bad_args）不再触发。
    """
    import pandas as pd

    s_spec = str(spec).strip().lower()
    if is_kline_spec(s_spec):
        raise BadArgs(INTRADAY_KLINE_RETIRED_MSG)
    if s_spec == "lake":
        gran = "5min"                     # 与既有 `bars_intraday="kline"` 缺省 5min 的语义一致
    elif s_spec.startswith("lake:"):
        gran = s_spec.split(":", 1)[1].strip()
    else:
        raise BadArgs(f'bars_intraday 源不支持 {spec!r}：'
                      f'可用 "lake"（缺省 5min）/ "lake:5min|15min|30min"，或显式 parquet 快照路径')
    if gran not in INTRADAY_LAKE_TABLES:
        raise BadArgs(f"intraday lake 源须为 {'/'.join(INTRADAY_LAKE_TABLES)}，得到 {gran!r}"
                      f"（业务层无 60min 物化表；60min/周K 为视图形态）")
    table = INTRADAY_LAKE_TABLES[gran]

    if isinstance(seeds, pd.DataFrame):
        s = seeds[["ts_code", "time"]].copy()
    elif isinstance(seeds, (list, tuple)):
        s = pd.DataFrame(list(seeds), columns=["ts_code", "time"])
    else:
        raise BadArgs(f"seeds 须为 DataFrame(ts_code,time) 或 (ts_code,time) 列表，得到 {type(seeds).__name__}")
    if s.empty:
        raise BadArgs("intraday 种子为空（决策未产生任何买入边沿？）")
    s["d8"] = pd.to_datetime(s["time"]).dt.strftime("%Y%m%d")
    s = s[["ts_code", "d8"]].drop_duplicates().reset_index(drop=True)

    from datetime import datetime, timedelta
    d_first = s["d8"].min()
    # 41 交易日窗 ≤ 约 62 自然日，取 92 天上界：预过滤让分钟表走 zonemap 裁剪，
    # 避免在 7 亿行全表上做 CAST 连接（2026-09-27 内存事件修复；业务层 5min 表同为亿级）
    d_ub = (datetime.strptime(s["d8"].max(), "%Y%m%d") + timedelta(days=92)).strftime("%Y%m%d")
    d_first_s = f"{d_first[:4]}-{d_first[4:6]}-{d_first[6:8]}"
    d_ub_s = f"{d_ub[:4]}-{d_ub[4:6]}-{d_ub[6:8]}"

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars_intraday.{table}.parquet")
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")   # 温和上限：交互机 32GB，勿抄快照脚本的 14GB
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        con.register("seeds_df", s)
        dblink.attach_biz(con)                              # 只读；业务层（biz 前缀）
        codes_lit = ",".join(_q(c) for c in sorted(s["ts_code"].unique()))
        con.execute(f"""
        COPY (
          WITH daycal AS (SELECT DISTINCT trade_date AS d FROM biz.day_adj WHERE trade_date <= DATE '{d_ub_s}'),
               cal AS (SELECT d, row_number() OVER (ORDER BY d) - 1 AS idx FROM daycal),
               seed0 AS (SELECT DISTINCT p.ts_code, c.idx AS idx0
                         FROM seeds_df p
                         JOIN cal c ON c.d = CAST(strptime(p.d8, '%Y%m%d') AS DATE)),
               win AS (SELECT w.ts_code, c2.d AS d1
                       FROM seed0 w JOIN cal c1 ON c1.idx = w.idx0
                       JOIN cal c2 ON c2.idx BETWEEN w.idx0 AND w.idx0 + {int(win_days) - 1})
          SELECT m.ts_code, m.trade_time AS time,
                 m.open AS open, m.high AS high, m.low AS low, m.close AS close,
                 m.open  / f.adj_factor AS raw_open,
                 m.high  / f.adj_factor AS raw_high,
                 m.low   / f.adj_factor AS raw_low,
                 m.close / f.adj_factor AS raw_close,
                 m.close / f.adj_factor AS close_raw,   -- 别名：fin_sql 衍生视图按此名取原始价
                 f.adj_factor AS adj_factor,
                 m.vol, m.amount,
                 strftime(CAST(m.trade_time AS DATE), '%Y%m%d') AS d8
          FROM biz.{table} m
          SEMI JOIN win ON win.ts_code = m.ts_code AND win.d1 = CAST(m.trade_time AS DATE)
          JOIN biz.raw_adj_factor f
            ON f.ts_code = m.ts_code
           AND f.trade_date = strftime(CAST(m.trade_time AS DATE), '%Y%m%d')
          WHERE m.trade_time >= TIMESTAMP '{d_first_s} 00:00:00'
            AND m.trade_time <  TIMESTAMP '{d_ub_s} 23:59:59'
            AND m.ts_code IN ({codes_lit})
          ORDER BY m.ts_code, m.trade_time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc, n_nofactor = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), count(*) FILTER (WHERE adj_factor IS NULL) "
            f"FROM read_parquet({_q(out)})").fetchone()
    finally:
        con.close()
    if not n:
        raise BadArgs(f"分钟装配为空：{len(s)} 个 (码,决策日) 种子 × 41 日窗 [gran={gran}]"
                      f"（检查 biz.{table} 覆盖与决策日）")
    # 因子 JOIN 未命中 → raw_* 为 NULL → 引擎 exec_* 会静默回退复权价（混价失真难发现）；
    # 宁可显性拒绝（与「混价失真宁可拒绝」的既有原则一致）
    if n_nofactor:
        raise BadArgs(f"分钟装配因子缺失：{int(n_nofactor)}/{int(n)} 行无 biz.raw_adj_factor 当日因子"
                      f"（原始价无法还原；请检查因子覆盖，勿以复权价冒充原始价）")

    meta = {"source": "lake", "db": "biz", "db_mode": "lake", "table": table, "gran": gran,
            "win_days": win_days, "seed_pairs": int(len(s)), "rows": int(n), "rows_codes": int(nc),
            "price_views": {
                "signal": "open/high/low/close = 后复权（历史不变，可复现）",
                "execution": "raw_open/raw_high/raw_low/raw_close = 原始价（撮合/涨跌停/手数/资金）",
            },
            "path": out, "sha256": _sha256(out)}
    (dest / f"{Path(out).stem}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta


# ---------------------------------------------------------------------------
# 加密源（ducklake_crypto，2026-10-02）
#
# 加密是**独立成域**的第二个市场（`strategy backtest --market crypto`）。这里只做
# **装配**：把 `ducklake_crypto.kline` 摆成引擎认得的 bars 宽表，口径转换一概不做。
#
# 列契约**逐列对齐 A 股双视图**（所以引擎/下游一行都不用改）：
#   - `ts_code` = symbol（`BTCUSDT`）
#   - `time`    = UTC naive 时间戳（**不是** A 股的 Asia/Shanghai 交易日 —— 两域正交）
#   - `open/high/low/close`    = 成交价
#   - `raw_open/.../raw_close` = **同一份**（恒等）
#   - `adj_factor`             = **恒 1.0**
#   - `vol` / `amount`         = volume / quote_volume
#
# 🔴 **为什么是恒等而不是"缺列"**：加密**没有复权概念**（没有分红送股/拆股事件表），
#    "后复权价"与"原始价"在加密里**就是同一个数**。写成恒等双视图有两个好处：
#    ① 引擎的 `exec_open/exec_close` 判据（raw 四列齐备才用原始价）自然成立，不必加分支；
#    ② 语义**显式**——`adj_factor=1.0` 明确表示"已考虑过复权，结论是不需要"，
#       而不是"忘了填"，避免以后有人看到 NULL 去猜。
# ---------------------------------------------------------------------------

CRYPTO_FREQS = ("1d", "1h", "1m", "5m", "15m", "30m")
CRYPTO_DEFAULT_FREQ = "1d"
CRYPTO_SPEC_MSG = ('bars="crypto[:<freq>]"（freq ∈ ' + "/".join(CRYPTO_FREQS) +
                   f'，缺省 {CRYPTO_DEFAULT_FREQ}）')


def is_crypto_spec(x: Any) -> bool:
    """加密源判定：`"crypto"` 或 `"crypto:<freq>"`。"""
    if not isinstance(x, str):
        return False
    s = x.strip().lower()
    return s == "crypto" or s.startswith("crypto:")


def crypto_freq(spec: Any) -> str:
    """解析加密源的 freq 后缀（缺省 `1d`）；非法 → bad_args。"""
    s = str(spec).strip().lower()
    if s == "crypto":
        return CRYPTO_DEFAULT_FREQ
    f = s.split(":", 1)[1].strip()
    if not f:
        return CRYPTO_DEFAULT_FREQ
    if f not in CRYPTO_FREQS:
        raise BadArgs(f"加密 bars 周期不支持 {f!r}：可用 {'/'.join(CRYPTO_FREQS)}"
                      f"（实际落了哪些周期见 md_tools crypto status）")
    return f


def materialize_bars_crypto(strat, out_dir: Path, *,
                            period: tuple[str | None, str | None] | None = None,
                            freq: str = CRYPTO_DEFAULT_FREQ,
                            codes: list | None = None,
                            allow_partial_day: bool = False) -> tuple[str, dict]:
    r"""`bars="crypto[:<freq>]"`：从 `ducklake_crypto.kline` 装配 bars 宽表。

    **标的必须显式声明**（fail-closed）—— 取 `codes` 参数（pipeline 的 `pl["codes"]`）
    或 `CONFIG.crypto_symbols`，两者皆空即 bad_args。

    🔴 为什么不默认"全库 528 只"：加密全库 1h × 2 年是 **708 万行**，默认拉全量既慢又不
    是任何人想要的东西；更要紧的是**"猜标的市场"正是本项目记录过的事故模式**
    （参考实现曾把全 A 股篮子路由到 CryptoEngine）—— 市场规则一律**显式指定**，不推断。
    """
    from . import dblink
    from .universe import crypto_symbols_of

    # 标的来源优先级：调用侧 codes > CONFIG.crypto_symbols > CONFIG.universe 里的 crypto: 项
    spec_codes = codes or strat.config.get("crypto_symbols") or crypto_symbols_of(
        strat.config.get("universe"))
    syms = [str(c).strip().upper() for c in spec_codes if str(c).strip()]
    if not syms:
        raise BadArgs('加密 bars 源要求显式声明标的：在策略 CONFIG 写 '
                      'universe=["crypto:BTCUSDT,ETHUSDT"]（推荐），'
                      '或 crypto_symbols=[...]，或在调用侧传 codes=[...]')
    p = list(strat.config.get("period") or [])
    p0 = str(period[0]) if period and period[0] else (str(p[0]) if p else "20190901")
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    t0 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]} 00:00:00"
    t1 = f"{p1[:4]}-{p1[4:6]}-{p1[6:]} 23:59:59"
    sym_lit = ",".join(_q(c) for c in syms)

    # 🔴 **默认排除"未走完的当日"**（2026-10-02 交付评估 D2）：库里的当日 bar 是
    # 日更时刻的**残缺快照**（实测 1h 只 8/24 根、1m 396/1440、1d 中位仅 23.3% 日量），
    # 而装配原先只有 `ts BETWEEN t0 AND t1`（end 缺省 20991231）⇒ 残缺当日直接进回测：
    # 最后一根 bar 的 close 是快照价，日收益/换手/信号边沿全部失真，且**同一天上午与
    # 下午跑的结果不同**（不可复现）。要显式包含请传 `allow_partial_day=True`
    # （pipeline 的 `pl["allow_partial_day"]`）。
    # ⚠️ 用 Python 侧算好的 UTC 今日零点，**不用 SQL 的 now()/current_date** ——
    # 后者在 duckdb 里会按本地时区解释（且 Rust 侧有 icu autoload 挂死的前科）。
    from datetime import datetime, timezone
    _today0 = datetime.now(timezone.utc).strftime("%Y-%m-%d 00:00:00")
    tail_guard = "" if allow_partial_day else f"AND ts < TIMESTAMP {_q(_today0)}"

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars.crypto.{freq}.parquet")

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        dblink.attach_crypto(con)
        # ORDER BY 勿省：行序确定 → parquet sha 可复现（与 A 股装配同规矩）
        con.execute(f"""
        COPY (
          SELECT symbol AS ts_code, ts AS time, strftime(ts, '%Y%m%d') AS d8,
                 open, high, low, close,
                 open  AS raw_open,  high AS raw_high,
                 low   AS raw_low,   close AS raw_close,
                 close AS close_raw,          -- 别名：与 A 股双视图同名列对齐
                 1.0   AS adj_factor,         -- 加密无复权 → 恒等（见上方段注释）
                 volume AS vol, quote_volume AS amount
          FROM crypto.kline
          WHERE freq = {_q(freq)} AND symbol IN ({sym_lit})
            AND ts BETWEEN TIMESTAMP {_q(t0)} AND TIMESTAMP {_q(t1)}
            {tail_guard}
          ORDER BY symbol, ts
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc, mn, mx = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), min(time)::VARCHAR, max(time)::VARCHAR "
            f"FROM read_parquet({_q(out)})").fetchone()
        # 🔴 **声明标的的覆盖性检查**（2026-10-02 全项目审查 SP-07 修）：
        # 原先只判「总行数 > 0」⇒ 声明 3 只但库里只有 1 只有数据时**静默放行**，
        # 回测少跑标的、绩效照出，而 `codes` 只报实际数、没人比对声明数。
        # 加密标的拼错（`BTCCUSDT`）或落在 1m 的 20 只之外时正是这个形状 —— 静默少标的。
        got = {r[0] for r in con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet({_q(out)})").fetchall()}
    finally:
        con.close()

    if not n:
        raise BadArgs(
            f"加密装配为空：{len(syms)} 只 × freq={freq} × [{t0} ~ {t1}] 没有任何 K 线。"
            f"检查 ① 该周期是否已落库（`md_tools crypto status`）；"
            f"② 1m 目前只落了 20 只主流；③ 区间是否落在数据覆盖内。")
    missing = [s for s in syms if s not in got]
    if missing:
        raise BadArgs(
            f"加密装配缺标的：声明 {len(syms)} 只，实得 {len(got)} 只；"
            f"**库里查不到** {missing}。"
            f"常见原因：① 标的拼错（加密符号大小写敏感，如 BTCUSDT 不是 BTCCUSDT）；"
            f"② 该周期未覆盖这些标的（1m 只落了 20 只主流，其余只有 1d/1h）；"
            f"③ 区间内该标的无 K 线。先跑 `md_tools crypto status` 看覆盖。")

    meta = {
        "source": "crypto", "db": "crypto", "db_mode": "lake",
        "table": "kline", "freq": freq,
        "rows": int(n), "codes": int(nc),
        "time_min": mn, "time_max": mx,
        "period": [p0, p1],
        # 口径标记：下游（引擎/报告）据此知道"年化 365、UTC、无复权、可做空"
        "market": "crypto", "calendar": "utc_247", "adjust": "none",
        # 尾部口径（D2）：True = 已排除"未走完的 UTC 当日"（默认）；
        # 显式 allow_partial_day 时记 False + 截止时刻，让产物自证跑的是哪一段。
        "partial_tail_excluded": not allow_partial_day,
        "partial_tail_cut": None if allow_partial_day else _today0,
        "sha256": _sha256(out),
    }
    return out, meta


# ---------------------------------------------------------------------------
# lake 直连源（2026-09-28）：bars 从业务层现场前复权化装配；ind 由策略 fin_sql 现算
# ---------------------------------------------------------------------------

_FIN_SQL_DIR = Path(__file__).parent / "fin_sql"


def lake_ind_sql(strat) -> str:
    """策略 CONFIG["fin_sql"] 指定的衍生视图 SQL 原文（含 CREATE OR REPLACE VIEW ind）。"""
    name = str((strat.config or {}).get("fin_sql") or "")
    if not name:
        raise BadArgs('bars="lake"/"lake2" 要求策略 CONFIG 声明 fin_sql（衍生视图 SQL 文件名）')
    path = _FIN_SQL_DIR / name
    if not path.exists():
        raise BadArgs(f"fin_sql 不存在：{path}")
    return path.read_text(encoding="utf-8")


def materialize_ind_lake(strat, bars_path, out_dir, *, ind_sql: str | None = None) -> str:
    r"""bars="lake" 直连：把 fin_sql 衍生视图物化成 **ind parquet 快照**（2026-10-07 新增）。

    **为什么需要**：`managed.py::_ensure_bars`（manage 的 `ctx.bars()/ctx.field()` 数据源）
    只认**独立内存连接里 read_parquet 的 ind parquet**；而管线原先只给 ctx 建 fin_sql 的
    ind **视图**（视图活在该连接里，跨连接不可见）⇒ 直连模式 + manage 策略缺指标列。
    此前每个调用侧都得自己复刻这段（工作区\B2专用池_20260930\_14_backtest.py::prep_ind），
    2026-10-07 收进框架：pipeline 在 A 股两遍（manage）路径**自动调用**，调用侧不再显式传 ind。

    口径要点：
      · `bars` 视图 = **同一个** bars parquet（与信号/成交同源，杜绝两套价格口径）；
      · 执行策略自己的 `fin_sql`（CREATE OR REPLACE VIEW ind），再把 ind 整表 COPY 成 parquet；
      · 只读挂载指标库（`ducklake_ind`；fin_sql 里的 `indlake.ind_day` 前缀即此别名）。
    """
    sql = ind_sql if ind_sql is not None else lake_ind_sql(strat)
    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "tmp").mkdir(exist_ok=True)
    out = str(dest / "ind.day.parquet")
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")   # AGENTS.md 硬约束 8：4GB 级起步
    con.execute(f"SET temp_directory={_q(str(dest / 'tmp'))}")
    try:
        # 环境装配与 ctx.py::_open_con **共用同一实现**（2026-10-07）：财务库/指标库/财务 PIT 视图
        # 一处漏挂就会以「表不存在」炸在财务类 fin_sql 上（初版实测，见 dblink.build_ind_env 注释）。
        dblink.build_ind_env(con, bars_path=str(bars_path))
        con.execute(sql)
        con.execute(f"COPY (SELECT * FROM ind ORDER BY ts_code, time) TO {_q(out)} (FORMAT PARQUET)")
    finally:
        con.close()
    return out




# ---------------------------------------------------------------- lake2：双视图（信号/撮合分离）

def is_lake_dual_spec(spec) -> bool:
    """bars="lake2"：双视图装配（后复权做信号 + 原始价做撮合）。

    为什么单独一条路径（2026-09-29）：现有 `lake` 是**事后前复权**
    （÷装配区间末因子 f_end）—— 锚点非 PIT、绝对量路径失真、不可复现。
    行业做法（qlib 存后复权 + `$factor` 还原原始价；zipline 原始价与公司行为分开存）
    是"信号用后复权、撮合用原始价"。本函数先并行产出双视图，验证后再切默认。
    """
    return isinstance(spec, str) and spec.strip().lower() == "lake2"


def materialize_bars_lake(strat, out_dir: Path, *,
                               period: tuple[str | None, str | None] | None = None,
                               universe_mode: str = "union") -> tuple[str, dict]:
    """bars="lake2"：业务层现场装配**双视图**日线宽表并物化 parquet。

    输出列（2026-09-29 新口径）：
      - `open/high/low/close`        = **后复权**（信号/指标用；历史不变 → 可复现）
      - `raw_open/raw_high/raw_low/raw_close` = **原始价**（撮合/涨跌停/手数/资金用）
      - `adj_factor`                 = 当日累计复权因子（原始价 = 后复权 ÷ 它）
      - `vol` / `amount`             = 原始口径（不缩放）
    与 `materialize_bars_lake` 的差别：**不再做 f_end 缩放**（前复权环节整体消失），
    并把原始价补齐到 OHLC 四列（旧路径只有 close_raw）。
    """
    from . import dblink
    from .universe import resolve as _resolve

    freq = str(strat.config.get("freq", "day"))
    if freq != "day":
        raise BadArgs(f'bars="lake2" 当前仅支持 freq="day"，得到 {freq!r}')

    spec_u = strat.config.get("universe") or []
    p = list(strat.config.get("period") or [])
    if strat.config.get("bars_start"):
        p0 = str(strat.config["bars_start"])
    elif period and period[0]:
        p0 = str(period[0])
    else:
        p0 = str(p[0]) if p else "20220101"
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    if universe_mode not in ("union", "daily"):
        raise BadArgs(f'universe_mode 须为 "union" 或 "daily"，得到 {universe_mode!r}')
    _res = _resolve(spec_u, p0, p1, daily=(universe_mode == "daily"))
    codes = _res["codes"]
    intervals = _res.get("intervals") or []
    if not codes:
        raise BadArgs(f"池解析为空：{spec_u}（检查池名与区间）")

    d0, d1 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]}", f"{p1[:4]}-{p1[4:6]}-{p1[6:]}"
    codes_lit = ",".join(_q(c) for c in codes)

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars.{freq}.parquet")

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        dblink.attach_biz(con)
        con.execute(f"""
        COPY (
          SELECT ts_code, time, strftime(time, '%Y%m%d') AS d8,
                 open, high, low, close,
                 raw_open, raw_high, raw_low, raw_close,
                 raw_close AS close_raw,      -- 别名：fin_sql 衍生视图按此名取原始价算市值
                 adj_factor, vol, amount
          FROM (
            SELECT d.ts_code, d.trade_date AS time,
                   d.open AS open, d.high AS high, d.low AS low, d.close AS close,
                   d.open  / f.adj_factor AS raw_open,
                   d.high  / f.adj_factor AS raw_high,
                   d.low   / f.adj_factor AS raw_low,
                   d.close / f.adj_factor AS raw_close,
                   f.adj_factor AS adj_factor,
                   d.vol, d.amount
            FROM biz.day_adj d
            JOIN biz.raw_adj_factor f
              ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date, '%Y%m%d')
            WHERE d.ts_code IN ({codes_lit}) AND d.trade_date BETWEEN DATE '{d0}' AND DATE '{d1}'
          )
          ORDER BY ts_code, time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        if universe_mode == "daily":
            # 逐日成分列（2026-09-30 池资产化）：把"当日是否在池"固化成 bars 的一列 ——
            # 下游策略 SQL 只需 WHERE in_universe，不必各自 join 池区间表（此前每策略手写）。
            # 展开方式：区间 × 快照内实际交易日（cal）→ (码,日) 成员对，再等值 LEFT JOIN 回 bars；
            # 比"按行相关的区间判定"稳（无嵌套循环风险），实测 90 万对 0.12s。
            import pandas as pd
            _iv = pd.DataFrame(intervals, columns=["ts_code", "valid_from", "valid_to"])
            _iv["valid_from"] = pd.to_datetime(_iv["valid_from"])
            _iv["valid_to"] = pd.to_datetime(_iv["valid_to"])      # None → NaT → SQL NULL
            con.register("uni_iv", _iv)
            staged = str(tmp / "bars.day.uni.parquet")
            con.execute(f"""
            COPY (
              WITH cal AS (SELECT DISTINCT time FROM read_parquet({_q(out)})),
              mem AS (
                SELECT DISTINCT iv.ts_code, c.time
                FROM uni_iv iv JOIN cal c
                  ON c.time >= iv.valid_from
                 AND (iv.valid_to IS NULL OR c.time <= iv.valid_to)
              )
              SELECT b.*, (m.ts_code IS NOT NULL) AS in_universe
              FROM read_parquet({_q(out)}) b
              LEFT JOIN mem m ON m.ts_code = b.ts_code AND m.time = b.time
              ORDER BY b.ts_code, b.time          -- 行序确定 → parquet sha 可复现（勿省）
            ) TO {_q(staged)} (FORMAT PARQUET)
            """)
            os.replace(staged, out)      # 原子替换（同目录 rename）
        n, nc, max_d = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), max(d8) FROM read_parquet({_q(out)})"
        ).fetchone()
    finally:
        con.close()

    meta = {
        "source": "lake2",
        "rows": int(n), "codes": int(nc),
        "data_version": str(max_d),
        "price_views": {
            "signal": "open/high/low/close = 后复权（历史不变，可复现）",
            "execution": "raw_open/raw_high/raw_low/raw_close = 原始价（撮合/涨跌停/手数/资金）",
        },
        "note": "双视图口径（2026-09-29）：无 f_end 缩放；原始价 = 后复权 ÷ 当日 adj_factor",
        "universe_mode": universe_mode,
        **({"universe_intervals": len(intervals)} if universe_mode == "daily" else {}),
    }
    (dest / f"bars.{freq}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, meta


# ---------------------------------------------------------------- etf：ETF 事实层双视图（2026-10-10）

_ETF_DAY = Path(r"E:\A-data\parquet_v2\etf\etf_day")


def is_etf_spec(spec) -> bool:
    r"""bars="etf"：本仓 **ETF 事实层**（parquet_v2/etf/etf_day）双视图装配。

    与 bars="lake" 的差别只在**数据源**：ETF 不在业务层 day_adj（那是 A 股个股/指数域），
    而是独立事实层 parquet_v2/etf —— CHESHI ETF 库迁移 + 腾讯日更，
    口径与缺陷见 .agents/docs/ETF域迁移与池子系统.md。**列契约与 lake2 逐列相同**，
    故引擎/ctx/manage 侧零改动即可复用。
    ⚠️ 2026-10-11 更正：ETF **有**公司行为（份额折算/分红）—— 除权除息会计层**适用**，
    事件表 = `parquet_v2/etf/etf_ca.parquet`（`scripts\v2\落地\ETF公司行为.py` 派生；
    列契约与 A 股 `parquet_v2\xdxr` 同构），由 `pipeline.py` 在 `bars="etf"` 时**缺省挂载**。
    未挂时实测 8 只 ETF 组合 10.7 年**少算约 130pct**（588200.SH 2026-07-21 原始价一天 −61.9%）。
    """
    return isinstance(spec, str) and spec.strip().lower() in ("etf", "etf:day")


def materialize_bars_etf(strat, out_dir: Path, *,
                         period: tuple[str | None, str | None] | None = None,
                         universe_mode: str = "union") -> tuple[str, dict]:
    r"""bars="etf"：ETF 事实层现场装配**双视图**日线宽表（列契约同 materialize_bars_lake）。

    视图（ETF 事实层 16 列里的对应关系）：
      · open/high/low/close        = *_adj（= raw x adj_factor；信号/指标，历史不变可复现）
        ⚠️ 该 `adj_factor` 是**前复权序列的因子**（各标的归一化到其自有末日 ⇒ 末值≈1.0），**不是** tushare 式累计因子；
        比例意义上等价后复权，与 `bars="lake"` 的消费口径一致。因子维护/事故见
        `.agents\docs\ETF域迁移与池子系统.md` §2.1（2026-10-11 前该层因子曾被日更覆盖成常数）。
      · raw_open/raw_high/raw_low/raw_close（+ 别名 close_raw） = 市场原始价（撮合/涨跌停/手数/资金）
      · adj_factor / vol（股）/ amount（元）—— 单位已归一，见 docs 迁移记录 §1.3
    """
    from .universe import resolve as _resolve

    freq = str(strat.config.get("freq", "day"))
    if freq != "day":
        raise BadArgs(f'bars="etf" 当前仅支持 freq="day"，得到 {freq!r}')
    spec_u = strat.config.get("universe") or []
    p = list(strat.config.get("period") or [])
    if strat.config.get("bars_start"):
        p0 = str(strat.config["bars_start"])
    elif period and period[0]:
        p0 = str(period[0])
    else:
        p0 = str(p[0]) if p else "20220101"
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    if universe_mode not in ("union", "daily"):
        raise BadArgs(f'universe_mode 须为 "union" 或 "daily"，得到 {universe_mode!r}')

    _res = _resolve(spec_u, p0, p1, daily=(universe_mode == "daily"))
    codes = _res["codes"]
    intervals = _res.get("intervals") or []
    if not codes:
        raise BadArgs(f"池解析为空：{spec_u}（检查池名与区间）")

    d0, d1 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]}", f"{p1[:4]}-{p1[4:6]}-{p1[6:]}"
    codes_lit = ",".join(_q(c) for c in codes)
    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars.{freq}.parquet")

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute(f"SET temp_directory={_q(str(tmp))}")
    try:
        con.execute(f"""
        COPY (
          SELECT ts_code, CAST(trade_date AS TIMESTAMP) AS time, strftime(trade_date, '%Y%m%d') AS d8,
                 open_adj AS open, high_adj AS high, low_adj AS low, close_adj AS close,
                 open_raw AS raw_open, high_raw AS raw_high, low_raw AS raw_low,
                 close_raw AS raw_close, close_raw AS close_raw,
                 adj_factor, vol, amount
          FROM read_parquet({_q(str(_ETF_DAY / '*.parquet'))})
          WHERE ts_code IN ({codes_lit})
            AND trade_date BETWEEN DATE '{d0}' AND DATE '{d1}'
          ORDER BY ts_code, time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        if universe_mode == "daily":
            import pandas as pd
            _iv = pd.DataFrame(intervals, columns=["ts_code", "valid_from", "valid_to"])
            _iv["valid_from"] = pd.to_datetime(_iv["valid_from"])
            _iv["valid_to"] = pd.to_datetime(_iv["valid_to"])
            con.register("uni_iv", _iv)
            staged = str(tmp / "bars.day.uni.parquet")
            con.execute(f"""
            COPY (
              WITH cal AS (SELECT DISTINCT time FROM read_parquet({_q(out)})),
              mem AS (
                SELECT DISTINCT iv.ts_code, c.time
                FROM uni_iv iv JOIN cal c
                  ON c.time >= iv.valid_from
                 AND (iv.valid_to IS NULL OR c.time <= iv.valid_to)
              )
              SELECT b.*, (m.ts_code IS NOT NULL) AS in_universe
              FROM read_parquet({_q(out)}) b
              LEFT JOIN mem m ON m.ts_code = b.ts_code AND m.time = b.time
              ORDER BY b.ts_code, b.time
            ) TO {_q(staged)} (FORMAT PARQUET)
            """)
            os.replace(staged, out)
        n, nc, max_d = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), max(d8) FROM read_parquet({_q(out)})"
        ).fetchone()
    finally:
        con.close()

    meta = {
        "source": "etf",
        "rows": int(n), "codes": int(nc),
        "data_version": str(max_d),
        "price_views": {
            "signal": "open/high/low/close = 后复权（raw x adj_factor）",
            "execution": "raw_* = 市场原始价（撮合/涨跌停/手数/资金）",
        },
        "note": "ETF 事实层 parquet_v2/etf（CHESHI 迁移 + 腾讯日更）；公司行为事件表 = parquet_v2/etf/etf_ca.parquet（2026-10-11 起 pipeline 缺省挂载）",
        "universe_mode": universe_mode,
        **({"universe_intervals": len(intervals)} if universe_mode == "daily" else {}),
    }
    (dest / f"bars.{freq}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, meta
