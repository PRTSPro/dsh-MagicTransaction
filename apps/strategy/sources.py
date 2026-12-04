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
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import duckdb

from . import dblink
from .errors import BadArgs

import sys
# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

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

#: 加密 bars 可用周期（**升序**，与源侧 `_cryptosrc.BINANCE_INTERVALS` 同序）。
#: 放行范围 = **源侧原生周期 ∩ 现行 `CONFIG.freq` 词汇可无损表达的周期**
#: （`<跨度分钟>min`，1d 记 `day`；规则正本 = 下面的 `crypto_config_freq`）。
#: 故源侧虽还支持 `3m`/`3d`/`1w`/`1M`，这里**刻意不放行**：`3min` 不在 loader 与
#: sim_train/指标库共用的词表里，后三者没有固定分钟跨度（`1M` 随月 28~31 天）⇒
#: `CONFIG.freq` 无从表达，硬放行只会把错误推迟成"时间对不上"（比报错难查得多）。
#: 🔴 本表与 `CRYPTO_SPAN_MINUTES` / `loader.VALID_FREQS` / `pipeline.CRYPTO_WANT_FREQ`
#: 是**四处必须同步**的声明；判据 = `tests\\test_crypto_freq_whitelist.py`
#: （任一处漏改即红 —— 本仓有"产线改口径、判据只改一半"的前科）。
CRYPTO_FREQS = ("1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")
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


# ---------------------------------------------------------------------------
# 加密源**派生列**（2026-10-16，缺陷单 CRYPTO-SRC-FUNDING-01）
# ---------------------------------------------------------------------------
# ## 为什么要有这一段
# 原先加密源只把 `kline` 的 OHLCV 摆成 bars，**没有资金费列** ⇒ 资金费类策略
# （`crypto_funding_short` 等）只能"**手工搓 decisions + 外部 parquet 喂引擎**"。
# 而引擎的 `--size-fraction` 是**按剩余现金逐笔递减**的（实测同日第 1 笔保证金 19,000 /
# 第 2 笔 15,388 / 第 3 笔 12,462）⇒ 手工 decisions 与引擎状态**必然分叉**：
# 实测 **1,134~1,944 条拒单（90%+）**，读数不可用。本段把资金费做成**源里的列**，
# 让这类策略回到标准管线（`signals(ctx)` 读列 → 引擎按状态机执行）。
#
# ## 口径（防前视是硬要求，与 ctx 的现有机制同源）
# - 结算行 = `ducklake_crypto.funding(symbol, funding_time, funding_rate)`（日频级）；
# - 每根 bar 的**信息上界** `cut = bar 时刻 + 一个 bar 跨度`（`1d` ⇒ `ts + 1 天`）——
#   与全仓约定同源：标 D 的 bar 含"**到 D 收盘为止**"的信息，信号在**下一根开盘**成交
#   （`fill_mode=next_open`）⇒ bar 收盘之前的结算行都可以用，收盘之后的不能用；
# - `funding_<N>d` = `[cut − N 天, cut)` 区间内**结算行之和**（**半开区间**：正好落在
#   `cut` 上的那一笔不计入 —— 它属于下一根 bar ⇒ 既不重复也不遗漏）；
#   `N=3` + 日线时**等价于「最近 3 个完整 UTC 日（D−2/D−1/D）的资金费之和」**；
# - `funding_last` = 最后一笔 `funding_time < cut` 的费率；
# - `funding_n`    = 区间内的结算**笔数**（8h 周期 ⇒ 完整 3 日 = 9 笔）——
#   **覆盖率可见**：窗口里只有 3 笔就说明数据只覆盖了 1 天，不靠猜；
# - **覆盖率守门（fail-closed）**：窗口起点之前**一笔结算都没有** ⇒ 三列一律 `NULL`
#   （= 这段窗口没被数据覆盖），**绝不用"部分窗口"充数**（部分和会系统性偏小，
#   而读数看上去完全正常 —— 那正是"静默错"的形状）；
# - **只做向后看**（asof，`funding_time < cut`），**禁止任何正向 shift**。
#
# ## 另外两列（与资金费同批，都只用 ≤ 当前 bar 的信息）
# - `age_bars` = 该标的**库内**上市以来 bar 数（`ts ≤ 当前 bar` 的计数，含本 bar）；
# - `qv_pct`   = 20 根滚动均成交额在**同一 bar 时刻的横截面名次 / 当日有效标的数**
#   （`1.0` = 当日成交额最大；过滤 `qv_pct >= 0.5` ≈ 取当日流动性前一半）。
#
# ## 性能
# 资金费两列走**两次 ASOF JOIN**（`hi` = 最后一笔 < cut、`lo` = 最后一笔 < cut−N 天），
# 差值即窗口和；`age_bars`/`qv_pct` 各一条窗口函数（qv 需要 19 根预热 ⇒ 扫描区间前伸）。
#
# ## 判据（能变红的回归在 `tests/test_crypto.py` 的 ⑥ 段）
# ① 改**未来某日**的 funding 行 → 信号序列逐位不变（前视判据）；
# ② 与手写 SQL 对拍（见该段注释：计数/副本值逐位、求和 ≤1e-15 绝对）；
# ③ **不开开关时既有加密 run 逐位不变**（走下面的原 SQL 分支，字节级不变）。
# ---------------------------------------------------------------------------

# 2026-11-25：加 `n_trades` / `taker_buy_ratio`（研究工场 R4.2「压缩首破」策略化缺的腿）。
# - `n_trades`         = 该 bar 成交笔数（源 `kline.trades`，BIGINT）。命名带 `n_` 前缀是
#   为了跟 Rust 侧 `CryptoTrade`（成交**记录**）区分开 —— 同名会被读成"成交列表"。
# - `taker_buy_ratio`  = `taker_buy_quote_volume / quote_volume`（主动买占比，0~1）；
#   分母 0 ⇒ NULL。现算不落库，口径唯一。
# 两个都只进**可选列**：策略在 `CONFIG.crypto_columns` 里声明才装，不声明时 SQL 里根本不出现
# ⇒ 既有 run 的 bars 快照与 bars_sha 逐字节不变。
#: 加密源**固定名派生列**（`funding_<N>d` 由正则另行匹配）
CRYPTO_OPT_COLS = ("funding_last", "funding_n", "age_bars", "qv_pct",
                    "n_trades", "taker_buy_ratio",
                    # 2026-11-28：研究工场 R7「费率大户共振」策略化缺的两条腿。
                    # - `top_lsr_last` = 最近一笔 `metrics_5m.sum_toptrader_long_short_ratio`
                    #   （大户账户多空比；asof `ts < cut`，**只向后看**）；
                    # - `qv20` = 20 根滚动均成交额（**绝对值**，USD 计价），用于复刻
                    #   研究层「`qv_20d > 20e6` 才进池」的绝对闸（`qv_pct` 只是名次）。
                    "top_lsr_last", "qv20",
                    # 2026-11-29: LSR self-contained cols (DEF-20261128-04).
                    # lsr_last = latest metrics_5m.count_long_short_ratio; oi_last = latest sum_open_interest.
                    "lsr_last", "oi_last")
#: 各周期一个 bar 的跨度（分钟）—— `cut = ts + 跨度`（派生资金费列）、
#: `CONFIG.freq` 名、以及"哪个周期被放行"的**唯一正本**。
#: 🔴 键集必须与 `CRYPTO_FREQS` 逐键相等（判据同下）；值与源侧 `_cryptosrc.INTERVAL_MS`
#: 必须对得上（4h ⇒ 240，判据里按 `INTERVAL_MS // 60000` 逐个核 —— 源侧改周期语义时这里会红）。
CRYPTO_SPAN_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60,
                       "2h": 120, "4h": 240, "6h": 360, "8h": 480, "12h": 720,
                       "1d": 1440}


def crypto_config_freq(freq: str) -> str:
    """bars 周期 → 对应的 `CONFIG.freq` 名（守卫②的比对基准）。

    **规则单一来源**：`day` ⇔ 跨度 1440 分钟，其余一律 `<跨度分钟>min`
    ⇒ 这张映射由跨度派生，不另立手抄表；`pipeline.CRYPTO_WANT_FREQ` 必须与它**逐键相等**
    （判据 `tests\\test_crypto_freq_whitelist.py`，漏一处即红）。
    """
    span = CRYPTO_SPAN_MINUTES.get(str(freq))
    if span is None:
        raise BadArgs(f"加密 bars 周期 {freq!r} 没有跨度定义"
                      f"（CRYPTO_SPAN_MINUTES 与 CRYPTO_FREQS 漂移）：可用 "
                      f"{'/'.join(CRYPTO_FREQS)}")
    return "day" if span == 1440 else f"{span}min"
#: `funding_<N>d` 的 N 上限（防呆：别把 1e6 天塞进 SQL）
CRYPTO_FUND_MAX_DAYS = 60
#: `qv_pct` 的滚动窗口（根）—— 20 根均成交额
CRYPTO_QV_WINDOW = 20
_CRYPTO_FUND_RE = re.compile(r"^funding_([0-9]{1,2})d$")

# ---------------------------------------------------------------------------
# 加密 bars 装配的**两道可见性闸门**（2026-10-22，缺陷单 DEF-20261022-01 / -04）
# ---------------------------------------------------------------------------
# ## ① 零量持平 bar（DEF-20261022-01，装配侧的同款过滤）
# 退市/结算中的合约，源侧会持续返回"最后一根 bar 的复制"：价格冻住、`volume` 与
# `quote_volume` 全 0。落地侧已在 `加密日更.py::trim_trailing_zero_bars` 拒收（尾部整块），
# 这里再拦一道 —— 理由有两个，都是"静默错"的历史形态：
#   · **已入库的历史行**只能靠重跑落地脚本清（不许手写 DELETE 改历史），而在清完之前，
#     任何回测都会把零量持平价当成真实行情；
#   · 其他通道（静态站 `--source vision`、工作区一次性回补脚本）也可能写进同一张表。
# 口径与落地侧**同源**：`volume = 0 AND quote_volume = 0`。
# ⚠️ **只在 1d 上生效**，不是省事：加密 7×24，**在役**永续不会整天一笔都不成交；而
#   1m/5m 上"某根没成交"是**合法行情**（实测 1m 有 21.7 万根零量、涉及 432 只标的），
#   在那里按根剔除会把真行情删掉。剔除的根数写进 `meta["zero_volume_dropped"]`（>0 才写，
#   故既有 run 的 meta 不变）+ 一条 stderr 提示，**不静默**。
CRYPTO_ZERO_VOL_FREQS = ("1d",)


def crypto_zero_vol_sql(freq: str, alias: str = "") -> str:
    """「剔除零量持平 bar」的 SQL 谓词；**空串 = 本周期不过滤**（见上方段注释的口径）。"""
    if str(freq) not in CRYPTO_ZERO_VOL_FREQS:
        return ""
    p = f"{alias}." if alias else ""
    return f"NOT ({p}volume = 0 AND {p}quote_volume = 0)"


# ## ② 预热前伸（DEF-20261022-04）
# 🔴 事实（改前）：`REQUIRES.warmup_bars` **只到策略侧**（`ctx.warmup_bars`，可被策略读），
# **不影响物化** —— `materialize_bars_crypto` 的输出区间起点恒为回测 `--start`。
# 于是"需要 > warmup 根历史"的指标（365 日 ER 分位、MA365、年度波动…）在窗口**前段为 NULL**，
# 而 NULL 在信号里通常被 `coalesce` 成"不闸" ⇒ **闸门静默不生效、不报错、不留痕**
# （实测：2024-02-01 起点的 ER365 分位闸门前 365 天完全失效，差点据此否掉整版策略）。
#
# 修法 = **显式前伸**（缺省关，既有 run 的 `bars_sha256` 一个字都不许变）：
#   · 策略在 CONFIG 里声明 `bars_warmup_bars: N`（前伸 N 根）或 `bars_start: "YYYYMMDD"`
#     （绝对起点，与前者取更早者）；也接受 `CONFIG.params` 里的同名键（`--params` 可覆盖，
#     与 `crypto_columns` 同一套优先级：调用侧参数 > CONFIG 顶层 > CONFIG.params）。
#   · **交易不受影响**：pipeline 在信号算完之后按 `[start, end]` **裁剪决策**
#     （`pipeline._clip`：`ts >= start`），预热区间只喂指标、不进引擎 —— 这一点是前伸安全的
#     前提，已在 `tests/test_crypto_sources_warmup.py` 里钉住。
#   · **`age_bars` 语义不变**：它本来就是"库内上市以来 bar 数"（`ab` 用 `ts < 物化起点` 的
#     全历史计数 + 区间内序号），是**绝对值**而不是窗口内序号 ⇒ 前伸后同一根 bar 的
#     `age_bars` 逐位相同（判据见同一个测试文件）。
#   · **预热不足要可见**：meta 写 `bars_warmup`（请求根数 / 实际前伸根数 / 是否够 /
#     哪几列因预热不足可能为 NULL），不再靠"看首日 NULL"猜。
#: 预热前伸**上限**（根）。2026-11-01 由 5000 提到 25000：
#: R3 的做空腿要 300 根 4h = 50 天 = **14400 根 5m**，5000 不够。
#: 这个值只是"防误传"的安全阀，放宽**不会**让任何现有策略变慢（各自声明自己的值）。
CRYPTO_WARMUP_MAX_BARS = 25000


def crypto_exclude_symbols(explicit: Any = None, *, config: Any = None,
                           params: Any = None, lake_ok=None) -> dict:
    r"""解析「加密标的排除」声明 → `{"symbols": [...], "source": explicit|config|params|none}`。

    DEF-20261022-22 交付。**为什么要这个机制**：`crypto:ALL` 全池里天然混着"上市即缺
    历史"的标的（`JUPUSDT` 上市 2024-01-31、首次资金费 2024-02-01 04:00，头缺 28h），
    预热前伸让 bars 早于资金费表 ⇒ 资金费覆盖守卫（fail-closed，**不放宽**）整单拒跑。
    原先的唯一出路是"别用全池"或"别预热"——两个都是把能力废掉。

    优先级（与 `bars_warmup` / `crypto_columns` 同一套）：**调用侧 explicit > CONFIG 顶层
    > CONFIG.params**（`--params` 覆盖写的就是 params）。空 list / None = 没声明。

    ⚠️ 排除只影响**这一轮回测的标的集**：bars / 决策 / 资金费表三处同时剔除，
    于是被排除的标的**不进资金费覆盖校验**（它压根不在本次涉及标的里）—— 守卫本身
    一个字没改，仍在管"所有**参与**的标的必须全覆盖"。这是本机制的边界：**不是放宽判据**。
    """
    from .universe import crypto_symbol_list
    for src, spec in (("explicit", explicit), ("config", config), ("params", params)):
        if spec:  # None / 空 list / 空串 = 没声明
            syms = crypto_symbol_list(spec, what="exclude_symbols", lake_ok=lake_ok)
            if syms:
                return {"symbols": syms, "source": src}
    return {"symbols": [], "source": "none"}


def crypto_symbol_exists(sym: str) -> bool:
    """sym 是否真的在 crypto lake 里（symbol_meta 或 kline 任一有它）。

    DEF-20261117-05 第③①条的白名单实现：非 ASCII 标的只有**查得到**才允许进 xclude_symbols。
    🔴 **fail-closed**：查询本身失败（库没挂上/表读不到）⇒ **抛**，调用方一律按"非法"拒跑 ——
    "查不到就放过"会让拼错项静默通过，那正是排除表原本要防的事。
    """
    import duckdb as _dd
    from . import dblink

    con = _dd.connect()
    try:
        dblink.attach_crypto(con)
        r = con.execute(
            "SELECT 1 FROM crypto.symbol_meta WHERE symbol = ? LIMIT 1", [str(sym)]
        ).fetchone()
        if r:
            return True
        r = con.execute(
            "SELECT 1 FROM crypto.kline WHERE symbol = ? LIMIT 1", [str(sym)]
        ).fetchone()
        return bool(r)
    finally:
        con.close()


def apply_symbol_exclusions(syms: list, excl: list) -> dict:
    r"""按排除清单过滤标的 → `{"kept": [...], "removed": [...], "unmatched": [...]}`。

    - `removed` = 真被剔掉的（同时进产物 meta，**不许静默**）；
    - `unmatched` = 声明了但本轮池里没有的符号 —— **不报错但必须可见**：拼错一个字符
      就等于没排除，而它的后果是资金费守卫继续按原名拒跑（可见），不会静默变绿；
      但"排除了一个不在池里的标的"也是配置漂移的迹象，所以要进 stderr + meta。
    """
    ex = {s for s in (excl or [])}
    keep = [s for s in syms if s not in ex]
    hit = [s for s in syms if s in ex]
    miss = [s for s in (excl or []) if s not in set(syms)]
    return {"kept": keep, "removed": hit, "unmatched": miss}


def crypto_bars_warmup(spec: Any = None, *, bars: Any = None, start: Any = None) -> dict:
    """规范化「预热前伸」声明 → `{"bars": int, "start": "<YYYY-MM-DD 00:00:00>"}`（纯函数）。

    接受三种形态（越靠前的优先，冲突时 `bars` 与 `start` **取更早者**见调用侧）：
      · `spec` = dict `{"bars": N, "start": "YYYYMMDD"}` / 纯整数（= 根数）/ 纯日期（= 绝对起点）
      · `bars`  = 根数（int 或数字串；0 = 不前伸）
      · `start` = 绝对起点（8 位 `YYYYMMDD` 或带横线/带时刻的 ISO 串）

    **永久未知形态一律 `BadArgs`（fail-closed）**：拼错键名/给负数/给 1e9 根都会静默变成
    "没前伸"或"前伸到宇宙起源"，而这两种后果都看不出来 —— 前者让闸门继续静默失效，
    后者把物化窗口撑爆。
    """
    out = {"bars": 0, "start": ""}
    if spec is not None and not (isinstance(spec, str) and not spec.strip()):
        if isinstance(spec, dict):
            for k, v in spec.items():
                kl = str(k).strip().lower()
                if kl in ("bars", "bars_warmup_bars", "warmup_bars"):
                    bars = v if bars is None else bars
                elif kl in ("start", "bars_start", "warmup_start"):
                    start = v if start is None else start
                else:
                    raise BadArgs(f"未知的预热前伸键 {k!r}：可用 bars / start"
                                  f"（或 CONFIG 的 bars_warmup_bars / bars_start）")
        elif isinstance(spec, (int, float)):
            bars = spec
        elif isinstance(spec, str):
            # 字符串歧义要**显式**消解：8 位纯数字 = 日期（`"20240201"`），
            # 1~6 位纯数字 = 根数（`"366"`），带分隔符/时刻 = 日期。别让 `"20240201"`
            # 变成"前伸 2024 万根"（会被上限拦下，但文案会误导人去改上限）。
            _s = spec.strip()
            _digits = _s.replace("-", "").replace("/", "").split(" ")[0].split("T")[0]
            if _digits.isdigit() and len(_digits) == 8:
                start = spec
            elif _s.isdigit() and len(_s) <= 6:
                bars = spec
            elif any(ch in _s for ch in "-/ T"):
                start = spec
            else:
                raise BadArgs(f"bars_warmup 的字符串形态认不出：{spec!r}"
                              f"（8 位日期 = 绝对起点 / 纯数字 ≤6 位 = 根数）")
        else:
            raise BadArgs(f"bars_warmup 须为 dict / 整数 / 日期串，得到 {type(spec).__name__}")
    if bars not in (None, "", 0, "0"):
        try:
            nb = int(float(bars))
        except (TypeError, ValueError):
            raise BadArgs(f"bars_warmup_bars 须为非负整数，得到 {bars!r}") from None
        if nb < 0 or nb > CRYPTO_WARMUP_MAX_BARS:
            raise BadArgs(f"bars_warmup_bars 须在 0~{CRYPTO_WARMUP_MAX_BARS}，得到 {nb}")
        out["bars"] = nb
    if start not in (None, ""):
        s = str(start).strip().replace("-", "").replace("/", "")
        s = s.split(" ")[0].split("T")[0]
        if not (len(s) == 8 and s.isdigit()):
            raise BadArgs(f"bars_start 须为 8 位日期（YYYYMMDD），得到 {start!r}")
        out["start"] = f"{s[:4]}-{s[4:6]}-{s[6:]} 00:00:00"
    return out


def crypto_opt_cols(spec: Any) -> list[str]:
    """规范化加密派生列声明 → 列名列表（保序去重）；非法 → bad_args（fail-closed）。

    接受：`None`/空（= 不开，既有行为）/ list / tuple / 逗号或空白分隔的字符串。
    **未知列名一律报错**（不静默忽略）—— 拼错列名的后果是"策略读不到列"，
    而 `REQUIRES.fields` 校验要到 ctx 才知道，报错点离人很远。
    """
    if spec is None:
        return []
    if isinstance(spec, str):
        raw = [x for x in re.split(r"[,\s]+", spec.strip()) if x]
    elif isinstance(spec, (list, tuple)):
        raw = [str(x).strip() for x in spec if str(x).strip()]
    else:
        raise BadArgs("crypto_columns 须为字符串或列表，得到 "
                      f"{type(spec).__name__}（可用：{'/'.join(CRYPTO_OPT_COLS)}/funding_<N>d）")
    out: list[str] = []
    for c in raw:
        cl = c.lower()
        m = _CRYPTO_FUND_RE.match(cl)
        if m:
            n = int(m.group(1))
            if not (1 <= n <= CRYPTO_FUND_MAX_DAYS):
                raise BadArgs(f"crypto_columns 的 funding_<N>d 天数须在 1~{CRYPTO_FUND_MAX_DAYS}，"
                              f"得到 {c!r}")
            cl = f"funding_{n}d"
        elif cl not in CRYPTO_OPT_COLS:
            raise BadArgs(f"未知的加密派生列 {c!r}：可用 "
                          f"{'/'.join(CRYPTO_OPT_COLS)}/funding_<N>d"
                          f"（N ≤ {CRYPTO_FUND_MAX_DAYS}）")
        if cl not in out:
            out.append(cl)
    if "funding_n" in out and not any(_CRYPTO_FUND_RE.match(c) for c in out):
        # 不给隐式默认：`funding_n` 数的是**窗口内**的结算笔数，窗口必须显式说了算
        raise BadArgs("crypto_columns 里 funding_n 需与 funding_<N>d 同时声明"
                      "（它数的是同一个窗口内的结算笔数，例：[\"funding_3d\",\"funding_n\"]）")
    return out


def _crypto_cols_sql(*, freq: str, sym_lit: str, t0: str, t1: str, tail_guard: str,
                     out: str, cols: list[str],
                     funding_src: str = "crypto.funding",
                     lsr_src: str = "crypto.metrics_5m",
                     drop_zero_vol: bool = True) -> str:
    """构造**带派生列**的加密装配 SQL（`cols` 非空时用；空时走原 SQL，字节级不变）。

    见上方段注释的口径。SQL 只含 Python 侧算好的字面量（`cols` 已过 `crypto_opt_cols`
    校验、`freq` 已过 `crypto_freq` 校验），无调用侧自由文本。

    `funding_src`（**测试钩子**，缺省 `crypto.funding`）：资金费表来源。前视判据要用
    "**同一段 SQL、只换一份被扰动过的资金费表**"来证明"未来数据不影响过去" ——
    扰动真实库是**改事实**（禁止），故判据里把它换成 `read_parquet('<扰动副本>')`。

    `drop_zero_vol`（缺省 True）：按 `crypto_zero_vol_sql(freq)` 剔除零量持平 bar
    （**只对 1d 生效**，见上方段注释）。设 False 只用于"证明这道闸门真的在拦"的负例测试。
    """
    span = CRYPTO_SPAN_MINUTES[freq]
    f_nd = next((int(_CRYPTO_FUND_RE.match(c).group(1)) for c in cols
                 if _CRYPTO_FUND_RE.match(c)), 0)
    need_fund = bool(f_nd) or "funding_last" in cols or "funding_n" in cols
    need_qv = "qv_pct" in cols or "qv20" in cols
    need_qv20 = "qv20" in cols
    need_age = "age_bars" in cols
    need_ntr = "n_trades" in cols
    need_tbr = "taker_buy_ratio" in cols
    need_tl = "top_lsr_last" in cols
    need_lsr = "lsr_last" in cols
    need_oi = "oi_last" in cols
    #: `cut` = 信息上界（bar 时刻 + 一个 bar 跨度）：资金费派生列与「最近一笔大户多空比」
    #: 都靠它做 asof 上界 ⇒ 任一方需要就得在 `k` 里造出来。
    need_cut = need_fund or need_tl or need_lsr or need_oi
    # qv 预热：窗口要 20 根，故扫描区间在 t0 之前多要 19 根（按月 min 数换算，别按"天"）
    warm_min = (CRYPTO_QV_WINDOW - 1) * span

    # ① k：原始列 +（资金费用/多空比用的）cut / cut_lo；qv 预热把扫描区间前伸 19 根 bar
    k_expr = ["symbol", "ts", "open", "high", "low", "close", "volume", "quote_volume"]
    if need_ntr:
        k_expr.append("trades")
    if need_tbr:
        k_expr.append("taker_buy_quote_volume")
    if need_cut:
        k_expr.append(f"ts + INTERVAL '{span} minutes' AS cut")
        if f_nd:
            k_expr.append(f"ts + INTERVAL '{span} minutes' - INTERVAL '{f_nd} days' AS cut_lo")
    lower = f"TIMESTAMP {_q(t0)}" + (f" - INTERVAL '{warm_min} minutes'" if need_qv else "")
    _zpf = crypto_zero_vol_sql(freq) if drop_zero_vol else ""
    zero_guard = f"\n            AND {_zpf}" if _zpf else ""
    ctes = [f"""k AS (
          SELECT {', '.join(k_expr)}
          FROM crypto.kline
          WHERE freq = {_q(freq)} AND symbol IN ({sym_lit})
            AND ts >= {lower}
            AND ts <= TIMESTAMP {_q(t1)}{tail_guard}{zero_guard}
        )"""]

    # ② qv20 必须在**前伸区间**上算（前 19 根的窗口），故在 k 之后、截断之前
    src = "k"
    if need_qv:
        ctes.append(f"""k2 AS (
          SELECT *, avg(quote_volume) OVER (
                   PARTITION BY symbol ORDER BY ts
                   ROWS BETWEEN {CRYPTO_QV_WINDOW - 1} PRECEDING AND CURRENT ROW) AS qv20
          FROM k
        )""")
        src = "k2"

    # ③ o：**输出区间**（把预热带截掉）—— age_bars/qv_pct 的计数与横截面都只在这上面算
    ctes.append(f"""o AS (SELECT * FROM {src} WHERE ts >= TIMESTAMP {_q(t0)})""")

    o_expr = ["*", "row_number() OVER (PARTITION BY symbol ORDER BY ts) AS rn"]
    if need_qv:
        # 名次（1 = 最小）+ 当日**有效**标的数（count 忽略 NULL）⇒ qv_pct = 名次/有效数
        o_expr += ["rank() OVER (PARTITION BY ts ORDER BY qv20 NULLS LAST) AS qv_rk",
                   "count(qv20) OVER (PARTITION BY ts) AS qv_nk"]
    ctes.append(f"o2 AS (SELECT {', '.join(o_expr)} FROM o)")

    if need_fund:
        # ④ fs：结算序列（**不做下界**：asof 需要"窗口之前那一笔"，截断会造出假 NULL；
        #    上界 t1+span 足够 —— 再晚的结算一定 ≥ 任何 bar 的 cut）
        ctes.append(f"""fs AS (
          SELECT symbol, funding_time, funding_rate
          FROM {funding_src}
          WHERE symbol IN ({sym_lit})
            AND funding_time < TIMESTAMP {_q(t1)} + INTERVAL '{span} minutes'
        )""")
    if f_nd:
        # ⑤ fa：**窗口内**逐笔求和（range join + group by）——
        #    只加窗口里的那几笔（N=3、8h 周期 ⇒ 9 笔），精度不被"全历史累计"拖累
        #    （累计差写法在长历史上会输在 ulp：cum ~1e0 的 ulp 已是 2e-16）；
        #    fan-out ≈ N × 每日结算笔数/根 bar（N=3 ⇒ 9），实测全库 1d（47.9 万根）3.1s。
        ctes.append(f"""fa AS (
          SELECT o2.symbol, o2.ts,
                 count(f.funding_time) AS f_n, sum(f.funding_rate) AS f_sum
          FROM o2 LEFT JOIN fs f
            ON f.symbol = o2.symbol
           AND f.funding_time >= o2.cut_lo AND f.funding_time < o2.cut
          GROUP BY 1, 2
        )""")
        # ⑥ fm：该符号**全历史**第一笔结算 —— 覆盖率守门的唯一正本
        ctes.append(f"""fm AS (
          SELECT symbol, min(funding_time) AS t_first
          FROM {funding_src} WHERE symbol IN ({sym_lit}) GROUP BY 1
        )""")

    if need_tl:
        # 大户账户多空比（5m 采样）——asof 上界同 `cut`（≤ bar 收盘），**无正向 shift**。
        # 取「最近一条已知值」（与 `funding_last` 同一语义）：某根 bar 里没有采样时，
        # 沿用上一笔已知读数，而不是造出 NULL（NULL 会被下游当成"数据缺失"整列丢点）。
        ctes.append(f"""lsr AS (
          SELECT symbol, ts, sum_toptrader_long_short_ratio AS v
          FROM {lsr_src}
          WHERE symbol IN ({sym_lit})
            AND ts < TIMESTAMP {_q(t1)} + INTERVAL '{span} minutes'
        )""")

    if need_lsr:
        # 全市场账户数多空比（5m 采样）——**按 bar 窗口取桶内最后一笔**（arg_max），
        # 不是"最近一笔已知值"：这两个序列是 5m 密集采样，桶内没有采样 = 数据缺口，
        # 沿用旧值会把缺口填平、研究层（相同口径的离线表）复现不出来。
        ctes.append(f"""lsr_c AS (
          SELECT symbol,
                 CAST(time_bucket(INTERVAL '{span} minutes', ts) AS TIMESTAMP) AS bar_ts,
                 arg_max(count_long_short_ratio, ts) AS v
          FROM {lsr_src}
          WHERE symbol IN ({sym_lit}) AND count_long_short_ratio IS NOT NULL
          GROUP BY 1, 2
        )""")
    if need_oi:
        # 合约总持仓量（同口径，桶内最后一笔）
        ctes.append(f"""oi_c AS (
          SELECT symbol,
                 CAST(time_bucket(INTERVAL '{span} minutes', ts) AS TIMESTAMP) AS bar_ts,
                 arg_max(sum_open_interest, ts) AS v
          FROM {lsr_src}
          WHERE symbol IN ({sym_lit}) AND sum_open_interest IS NOT NULL
          GROUP BY 1, 2
        )""")

    if need_age:
        # ⑦ ab：输出区间**之前**的 bar 数（age_bars = 它 + 区间内序号）。
        #
        # 🔴 2026-11-01 性能重写（老板选方案 A）：旧写法是
        #     `count(*) FROM crypto.kline WHERE freq=... AND symbol IN (...) AND ts < t0`
        #     —— 为了算 40 个数字，把 40 只标的**从上市至今的全部 5m bar 扫一遍**
        #     （2500 万行级）。实测代价：同一窗口（2026-10-01~10-29）R3 **179.8s** vs
        #     R1B **9.1s**（R1B 不请求 age_bars ⇒ 这段根本不执行）⇒ 慢 20 倍，
        #     且窗口越短越亏；`symbol IN` + 全历史范围还会让 DuckDB 选到带排序的聚合计划
        #     把中间结果全压内存 ⇒ 3.7 GiB 打满 OOM（老板实测"内存不高但很慢"就是这个：
        #     count(*) 是流式聚合，内存只有几十 MB，时间全花在读历史行）。
        #
        # 为什么可以换成「首根时间 + 时间差」：加密永续 **7×24 连续、无停牌/无缺口**，
        # 实测 40 标的在 t0=2024-02-01 与 2026-10-01 两个起点上，
        # `count(*) WHERE ts<t0` 与 `(t0 − min(ts)) / 5min` **差 >5 根的标的数 = 0**。
        # 而 `min(ts)` 只读 parquet 的 zonemap 统计、不扫数据行 ⇒ 秒级。
        # ⚠️ 若将来某个标的**真有**长时间缺口（新上架数据补不齐），这条等价会失效 ——
        #    届时判据是：`count(*)` 与时间差法逐标的对比，差 >5 根就报警（见
        #    `apps\strategy\tests\test_crypto_age_bars.py` 的对拍用例）。
        _span_s = span * 60
        ctes.append(f"""first_bar AS (
          SELECT symbol, min(ts) AS f_first
          FROM crypto.kline
          WHERE freq = {_q(freq)} AND symbol IN ({sym_lit})
          GROUP BY 1
        )""")
        ctes.append(f"""ab AS (
          SELECT symbol,
                 CASE WHEN TIMESTAMP {_q(t0)} <= f_first THEN 0
                      ELSE CAST(epoch(TIMESTAMP {_q(t0)}) - epoch(f_first) AS BIGINT) / {_span_s}
                 END AS n_before
          FROM first_bar
        )""")

    # ⑧ 最终列：原契约逐列照旧（双视图恒等），再追加请求的派生列
    sel = ["o2.symbol AS ts_code", "o2.ts AS time", "strftime(o2.ts, '%Y%m%d') AS d8",
           "o2.open", "o2.high", "o2.low", "o2.close",
           "o2.open  AS raw_open", "o2.high AS raw_high",
           "o2.low   AS raw_low",  "o2.close AS raw_close",
           "o2.close AS close_raw",          # 别名：与 A 股双视图同名列对齐
           "1.0 AS adj_factor",              # 加密无复权 → 恒等（见上方段注释）
           "o2.volume AS vol", "o2.quote_volume AS amount"]
    joins = []
    if need_fund:
        if "funding_last" in cols:
            # 最近一笔费率（**不是"窗口内最后一笔"**：数据断供时窗口可能为空，
            # 但"最近一次结算"仍有意义）+ 它是**拷贝值**（不是求和）⇒ 与手写 SQL 逐位相等
            sel.append("hi.funding_rate AS funding_last")
        joins.append("ASOF LEFT JOIN fs hi ON o2.symbol = hi.symbol AND o2.cut > hi.funding_time")
    if f_nd:
        # 覆盖率守门：窗口起点早于该符号全历史第一笔结算 ⇒ NULL（部分窗口不充数）
        guard = "fm.t_first IS NULL OR o2.cut_lo < fm.t_first"
        sel.append(f"CASE WHEN {guard} THEN NULL "
                   f"ELSE coalesce(fa.f_sum, 0.0) END AS funding_{f_nd}d")
        joins.append("LEFT JOIN fa ON fa.symbol = o2.symbol AND fa.ts = o2.ts")
        joins.append("LEFT JOIN fm ON fm.symbol = o2.symbol")
        if "funding_n" in cols:
            sel.append(f"CASE WHEN {guard} THEN NULL "
                       f"ELSE coalesce(fa.f_n, 0) END AS funding_n")
    if need_age:
        sel.append("coalesce(ab.n_before, 0) + o2.rn AS age_bars")
        joins.append("LEFT JOIN ab ON ab.symbol = o2.symbol")
    if need_qv:
        sel.append("CASE WHEN o2.qv20 IS NULL THEN NULL "
                   "ELSE o2.qv_rk::DOUBLE / o2.qv_nk END AS qv_pct")
    if need_tl:
        sel.append("lt.v AS top_lsr_last")
        joins.append("ASOF LEFT JOIN lsr lt ON o2.symbol = lt.symbol AND o2.cut > lt.ts")
    if need_lsr:
        sel.append("lc.v AS lsr_last")
        joins.append("LEFT JOIN lsr_c lc ON lc.symbol = o2.symbol AND lc.bar_ts = o2.ts")
    if need_oi:
        sel.append("oc.v AS oi_last")
        joins.append("LEFT JOIN oi_c oc ON oc.symbol = o2.symbol AND oc.bar_ts = o2.ts")
    if need_qv20:
        # 绝对口径的流动性（20 根均成交额）；`qv_pct` 是同一 `qv20` 的名次版本
        sel.append("o2.qv20 AS qv20")
    if need_ntr:
        # 成交笔数：源是 BIGINT，这里**保持 BIGINT**（不要 cast 成 DOUBLE —— 笔数是计数，
        # 转浮点后在下游做 median/分位时会因 ulp 抖动，判据点对拍会飘）
        sel.append("o2.trades AS n_trades")
    if need_tbr:
        # 主动买占比：分母 0（极少，零量 bar）⇒ NULL，不填 0（填 0 = "全是主动卖"，是假事实）
        sel.append("CASE WHEN o2.quote_volume > 0 "
                   "THEN o2.taker_buy_quote_volume / o2.quote_volume END AS taker_buy_ratio")

    return (f"""COPY (
        WITH {', '.join(ctes)}
        SELECT {', '.join(sel)}
        FROM o2
        {' '.join(joins)}
        ORDER BY o2.symbol, o2.ts
      ) TO {_q(out)} (FORMAT PARQUET)""")



# ---------------------------------------------------------------------------
# 加密「真实资金费表」导出（2026-10-16，缺陷单 CRYPTO-SRC-FUNDING-01 附带）
# ---------------------------------------------------------------------------
# 引擎的 `--funding <path>` 要**一个 parquet 文件**（列契约 `symbol, funding_time,
# funding_rate, mark_price`，不可改名）。此前这条通路只能靠**手工导出的工作区文件**
# （`工作区\...\funding_13.parquet` 之类）—— 换机/换池/清理工作区就断，且在策略文件里
# 写死一条工作区路径本身就是"把过程文件当资产"。
# 本函数把**库内**资金费按同一契约导出到本轮 run 的 inputs 目录（`CONFIG["funding"]="live"`），
# 于是策略只需要说"用库里的真实费率"，不再依赖任何外部文件。
#
# ⚠️ 与**信号列**（`funding_Nd`）是两件事，别混：列=策略看得见的特征（as-of 防前视）；
#    表=引擎逐笔结算用的现金流（按 `funding_time` 实际时刻结，半开区间 (last_t, t]）。
# ---------------------------------------------------------------------------

FUNDING_EXPORT_COLS = ("symbol", "funding_time", "funding_rate", "mark_price")


def materialize_funding_crypto(out_dir: Path, codes: list, *,
                               freq: str = CRYPTO_DEFAULT_FREQ) -> tuple[str, dict]:
    r"""把 `ducklake_crypto.funding` 按引擎契约导出到 `<out_dir>/inputs/funding.parquet`。

    - 只导 `codes` 里的标的（引擎的覆盖性检查按 decisions 的标的做，多导没用还慢）；
    - **丢掉非法行**（`funding_rate` 非有限、`mark_price` 存在但非有限/<=0）——
      引擎对这类值 `rejected` 拒跑，而它们是**源侧脏数据**（不是本策略的问题）：
      丢掉的行数记进 meta 的 `dropped_bad_rows`，**不静默**；
    - 🔴 **`mark_price` 缺失时用「同标的上一条 bar 的 `open`」兜底**（2026-10-16 首版，2026-10-20 修）：
      Binance 官方月度归档 `fundingRate` CSV **只有 3 列**（`calc_time,
      funding_interval_hours, last_funding_rate`）⇒ 归档补进来的行 `mark_price` 天然为 NULL，
      而引擎**必须**要有标记价才能算费（`payment = size × mark_price × rate`，见
      `sim_core::pf_crypto::apply_funding`）⇒ 不兜底这些行会被整行丢弃。
      **口径边界（2026-10-20 对抗式复核后改写，别按旧叙述理解）**：
        · 本轮**主通路**是真标记价 —— 由 `scripts\\v2\\落地\\加密归档源.py --datasets mark_price`
          从归档 `markPriceKlines/1h` 补进 `crypto.funding.mark_price`（与 REST `markPrice` 对拍
          中位相对差 0）。兜底只是**最后一道网**。
        · 兜底用**上一根 bar 的 `open`**（旧版用 `close`）—— 旧版对 1d bar 等于取**当天收盘价**，
          而 08:00/16:00 结算的资金费会用到 23:59 的价格 = **成本侧前视**。改 `open` 后严格向后看。
        · 兜底**依赖本策略 bar 周期**的 K 线覆盖：实测同一批标的里 **1d/5m 不丢行、1h 丢 27.7%、
          1m 丢 71.5%**（bar 都没有 ⇒ 那一行仍被丢，计入 `dropped_bad_rows`）。
        · 用了多少行**分开报**：`mark_missing_rows`（库内缺标记价的行数）vs
          `mark_filled_rows`（其中真被兜底顶上并留在导出里的行数）。
    - 空表即 bad_args（fail-closed：宁可不跑，也别让引擎静默按 0 费率计成本）。
    """
    from . import dblink

    if not codes:
        raise BadArgs("加密资金费表导出要求给标的（`codes`）—— 空标的集无处可导")
    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    out = str(dest / "funding.parquet")
    sym_lit = ",".join(_q(str(c).strip().upper()) for c in codes)
    _charset_skipped: list = []
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{dest / 'tmp'}'")
    try:
        dblink.attach_crypto(con)
        con.execute(f"""
        COPY (
          WITH f AS (
            SELECT symbol, funding_time, funding_rate::DOUBLE AS funding_rate,
                   mark_price::DOUBLE AS mark_price
            FROM crypto.funding
            WHERE symbol IN ({sym_lit}) AND funding_rate IS NOT NULL
              AND isfinite(funding_rate)
          ), b AS (
            SELECT symbol, ts, open::DOUBLE AS bopen
            FROM crypto.kline
            WHERE freq = {_q(freq)} AND symbol IN ({sym_lit})
              AND ts >= (SELECT min(funding_time) FROM f) - INTERVAL '7 days'
          ), j AS (
            SELECT f.symbol, f.funding_time, f.funding_rate,
                   CASE WHEN f.mark_price IS NOT NULL AND isfinite(f.mark_price)
                             AND f.mark_price > 0
                        THEN f.mark_price ELSE b.bopen END AS mark_price,
                   (f.mark_price IS NULL OR NOT isfinite(f.mark_price)
                    OR f.mark_price <= 0) AS filled
            FROM f ASOF LEFT JOIN b
              ON f.symbol = b.symbol AND f.funding_time >= b.ts
          )
          SELECT symbol, funding_time, funding_rate, mark_price
          FROM j
          WHERE mark_price IS NOT NULL AND isfinite(mark_price) AND mark_price > 0
          ORDER BY symbol, funding_time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc, mn, mx = con.execute(
            f"SELECT count(*), count(DISTINCT symbol), min(funding_time)::VARCHAR, "
            f"max(funding_time)::VARCHAR FROM read_parquet({_q(out)})").fetchone()
        tot = con.execute(
            f"SELECT count(*) FROM crypto.funding WHERE symbol IN ({sym_lit})").fetchone()[0]
        n_fill = con.execute(
            f"SELECT count(*) FROM crypto.funding WHERE symbol IN ({sym_lit}) "
            f"AND funding_rate IS NOT NULL AND isfinite(funding_rate) "
            f"AND (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)"
        ).fetchone()[0]
        # 真正**用兜底顶上并留在导出里**的行数（不是"有多少行缺标记价"）。
        # 🔴 2026-10-20 对抗式复核指出：旧写法把"连 bar 都没有、最终被丢掉"的行也算成 filled
        #    （BTC+ME 样本 4,434 行）⇒ 报"补了多少"时虚高。这里直接按导出产物反算。
        n_filled_kept = con.execute(
            f"SELECT count(*) FROM read_parquet({_q(out)}) o "
            f"JOIN crypto.funding f ON f.symbol = o.symbol AND f.funding_time = o.funding_time "
            f"WHERE f.mark_price IS NULL OR NOT isfinite(f.mark_price) OR f.mark_price <= 0"
        ).fetchone()[0]
    finally:
        con.close()
    if not n:
        raise BadArgs(
            f"加密资金费表导出为空：{len(codes)} 只标的在 ducklake_crypto.funding 里一行都没有。"
            f"检查标的拼写；或先跑 `加密日更.py --datasets funding`（`md_tools crypto status`）。")
    meta = {"source": "crypto.funding", "rows": int(n), "codes": int(nc),
            "time_min": mn, "time_max": mx, "freq_of_bars": freq,
            "dropped_bad_rows": int(tot) - int(n), "path": out, "sha256": _sha256(out),
            # `mark_missing_rows` = 库内缺标记价的行数（口径分母）；
            # `mark_filled_rows` = 其中**真用兜底顶上并留在导出里**的行数（不是同一个数！）
            "mark_missing_rows": int(n_fill),
            "mark_filled_rows": int(n_filled_kept),
            "mark_fill_rule": f"同标的上一根 {freq} bar 的**开盘价 open**（严格向后看，不引入前视）"}
    (dest / "funding.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta


def funding_periods_crypto(codes: list, period: tuple[str | None, str | None] | None = None
                           ) -> tuple[dict[str, float], dict]:
    r"""**逐符号资金费结算周期（小时）** —— 从库内 `crypto.funding_effective.period_h` 取中位数。

    B4c（加密域重构 W1，2026-11-10）。为什么需要它：固定费率路径（`--funding-rate`）原先只能
    按 8h 槽位推断，而库内 `period_h` 是**现成真值**（实测 4h **62.3%** / 8h 34.4% / 1h 3.3% /
    2h 0.02%，2026-11-10 只读扫描 2,245,991 行），对 4h 符号按 8h 结 = **少收一半**。

    口径（**写死，不许调用点各写一份**）：
    - 窗口 = 本轮回测 `[start, end]`（含首尾；与 bars 物化同区间），只取 `period_h` 非空的行；
    - 每符号取 `median(period_h)` —— 交易所会在 8h/4h/1h 之间切（触 cap 自动切 1h），
      均值会被切换期离群值带偏，中位数才代表"这个符号通常多久结一次"；
    - **不按 `is_valid` 过滤**：`period_h` 是**结算时刻表**的事实，某行费率/标记价无效
      （`is_valid=false`）不改变"这个符号是 4h 一结"。

    返回 `(map, meta)`：`map = {symbol: 小时}`（只有取到的符号），`meta` 带行数/覆盖/窗口，
    供 pipeline 落 `inputs/funding_periods.json` 与产物回显。**取不到 ⇒ 空 map**（调用方
    必须出声：引擎会把这些符号记进 `funding_period.assumed_8h_symbols`）。
    """
    from . import dblink

    if not codes:
        raise BadArgs("加密资金费周期要求给标的（`codes`）—— 空标的集无处可取周期")
    p = list(period or [])
    p0 = str(p[0]) if len(p) > 0 and p[0] else "20190901"
    p1 = str(p[1]) if len(p) > 1 and p[1] else "20991231"
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    t0 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]} 00:00:00"
    t1 = f"{p1[:4]}-{p1[4:6]}-{p1[6:]} 23:59:59"
    sym_lit = ",".join(_q(str(c).strip().upper()) for c in codes)
    con = duckdb.connect(":memory:")
    con.execute("SET threads=2; SET memory_limit='2GB'")
    try:
        dblink.attach_crypto(con)
        df = con.execute(f"""
            SELECT symbol, median(period_h::DOUBLE) AS h, count(*) AS n
            FROM crypto.funding_effective
            WHERE symbol IN ({sym_lit})
              AND period_h IS NOT NULL AND period_h > 0
              AND funding_time >= CAST({_q(t0)} AS TIMESTAMP)
              AND funding_time <= CAST({_q(t1)} AS TIMESTAMP)
            GROUP BY symbol
            ORDER BY symbol
        """).df()
    finally:
        con.close()
    out: dict[str, float] = {}
    rows_by_symbol: dict[str, int] = {}
    for _, r in df.iterrows():
        out[str(r["symbol"])] = float(r["h"])
        rows_by_symbol[str(r["symbol"])] = int(r["n"])
    missing = sorted({str(c).strip().upper() for c in codes} - set(out))
    meta = {
        "source": "crypto.funding_effective.period_h",
        "statistic": "median",
        "window": [t0, t1],
        "codes_requested": len({str(c).strip().upper() for c in codes}),
        "codes_observed": len(out),
        "rows_by_symbol": rows_by_symbol,
        # 取不到周期的符号**点名**（引擎会按 8h 假设结，产物里 `assumed_8h_symbols` 再报一次）
        "missing_symbols": missing,
        "missing_symbols_n": len(missing),
        "values_h": sorted(set(out.values())),
    }
    return out, meta


def pit_absent_symbols(con, syms, freq: str) -> list[str]:
    """PIT 池装配容差：返回「本周期**全历史**都没有 K 线」的标的（保持传入顺序）。

    为什么需要（2026-11-28 实测）：`crypto_roll:100:6M` 的成员并集 406 只里有 28 只在
    `crypto.kline freq='4h'` 一行都没有（退市 / 从未落过 4h）⇒ 「声明即必须有 K 线」的
    fail-closed 会让**规则池在加密域完全用不了**。口径：全历史都没有 ⇒ 剔除并 WARN；
    有历史但窗口内缺 ⇒ 仍然报错（由调用方的 `missing` 判据负责，不在这里放行）。
    """
    if not syms:
        return []
    got = {r[0] for r in con.execute(
        f"SELECT DISTINCT symbol FROM crypto.kline WHERE freq = ?", [str(freq)]).fetchall()}
    return [s for s in syms if s not in got]


def materialize_bars_crypto(strat, out_dir: Path, *,
                            period: tuple[str | None, str | None] | None = None,
                            freq: str = CRYPTO_DEFAULT_FREQ,
                            codes: list | None = None,
                            allow_partial_day: bool = False,
                            cols: Any = None,
                            warm: Any = None,
                            excl: Any = None,
                            intervals: Any = None,
                            universe_mode: str = "union",
                            universe_roll: Any = None) -> tuple[str, dict]:
    r"""`bars="crypto[:<freq>]"`：从 `ducklake_crypto.kline` 装配 bars 宽表。

    **标的必须显式声明**（fail-closed）—— 取 `codes` 参数（pipeline 的 `pl["codes"]`）
    或 `CONFIG.crypto_symbols`，两者皆空即 bad_args。

    🔴 为什么不默认"全库 528 只"：加密全库 1h × 2 年是 **708 万行**，默认拉全量既慢又不
    是任何人想要的东西；更要紧的是**"猜标的市场"正是本项目记录过的事故模式**
    （参考实现曾把全 A 股篮子路由到 CryptoEngine）—— 市场规则一律**显式指定**，不推断。

    **派生列**（2026-10-16，缺陷单 CRYPTO-SRC-FUNDING-01）：
    `cols` = 要追加的列名（`funding_<N>d`/`funding_last`/`funding_n`/`age_bars`/`qv_pct`，
    口径见本文件上方「加密源派生列」段）。解析优先级
    **`cols` 参数（pipeline 的 `pl["crypto_columns"]`）> `CONFIG["crypto_columns"]`
    > `CONFIG["params"]["crypto_columns"]`**（后两者让策略自己声明，`--params` 可覆盖）。
    **缺省空 = 不开**：走与旧版**字节级相同**的 SQL 分支 ⇒ 既有 run 逐位不变。

    **🔴 预热与物化起点的关系**（2026-10-22，缺陷单 DEF-20261022-04 —— 读这一节再写策略）：
      · `REQUIRES.warmup_bars` 是**策略侧**声明（`ctx.warmup_bars` 可读），它
        **不会**让物化前伸。物化输出区间的起点 = 回测 `--start`（本函数的 `period[0]`）。
      · ⇒ 任何需要 **> warmup 根**历史的指标（365 日 ER 分位 / MA365 / 年度波动…）
        在回测窗口**前段为 NULL**；NULL 若被 `coalesce(x, 缺省)` 吃掉，闸门就**静默不生效**
        （实测：2024-02-01 起点的 ER365 分位闸门前 365 天完全失效）。
      · 要前伸就**显式声明**（缺省 0 = 行为与改前逐位相同，`bars_sha256` 不变）：
          `CONFIG["bars_warmup_bars"] = N`（前伸 N 根）或 `CONFIG["bars_start"] = "YYYYMMDD"`
          （绝对起点；两者都给取更早者），也可写进 `CONFIG["params"]` 用 `--params` 覆盖，
          或由调用侧传 `warm=`（优先级最高，测试用）。
      · 前伸**只喂指标、不进引擎**：pipeline 在信号算完后按 `[start, end]` 裁剪决策，
        预热区间不会产生成交（`pipeline._clip`）。
      · ⚠️ **两件必须自己处理的事**（实测踩过，别等报错才发现）：
        ① **冷启动**：开仓边沿由**信号序列的变化**生成 —— 若信号在预热区就已恒为 1 且一路不变，
           那条"开仓边沿"落在 `start` 之前、会被裁掉 ⇒ 窗口内**一笔都开不出来**
           （实测报 `[bad_args] 信号未产生任何开仓边沿`）。声明前伸的策略须自己在
           `time < trade_start` 上把 signal 置 0（既有加密策略的 `trade_start` param 正是此意）。
        ② **读数口径**：引擎自报的 perf 在**整段 bars**（含预热带）上算 ⇒ 会被预热段的空仓
           平坦期稀释。**以"窗口口径"为准**（CLI 会打一行 ⚠ 明示，别拿引擎口径横向比）。
      · `age_bars` 语义**不变**：它是"库内上市以来 bar 数"（绝对值，非窗口内序号），
        前伸后同一根 bar 的取值逐位相同。
      · 前伸够不够**写进 meta**：`meta["bars_warmup"]`（请求根数 / 实际前伸根数 /
        `warmup_short` / `warmup_short_cols`），不让"首日 NULL"继续静默。

    **零量持平 bar**（2026-10-22，缺陷单 DEF-20261022-01）：`1d` 上 `volume=0 且
    quote_volume=0` 的行**不进 bars**（退市/结算中的合约，源侧只剩最后一根的复制）。
    剔除根数记 `meta["zero_volume_dropped"]`（>0 才写）。其它周期**刻意不过滤** ——
    分钟级"某根没成交"是合法行情（段注释 ① 有实测数字）。

    **规则型滚动成员**（2026-10-27，缺陷单 DEF-20261024-08）：`intervals=` +
    `universe_mode="daily"` 时，本函数在 bars 上追加 **`in_universe`** 列（当日是否在池），
    与 A 股 `universe_mode="daily"` 同义。成员由 `crypto_pool.resolve_roll` 按规则算出
    （PIT：重排日只用过去数据），`universe_roll=` 把规则/指纹/覆盖自证写进 meta。
    ⚠️ 不给 `codes` 时按 `intervals` 的并集取标的（并集 = 本轮回测可能出现过的全部标的）。

    **标的排除**（2026-10-22，缺陷单 DEF-20261022-22）：`excl=` 显式传入，或
    `CONFIG["exclude_symbols"]` / `CONFIG["params"]["exclude_symbols"]`（优先级同
    `bars_warmup`）。被排除的标的**在装配处就消失** ⇒ 不进决策、不进资金费表、
    也就不进资金费覆盖校验（守卫本身**不放宽**：参与本轮的标的仍须全覆盖）。
    meta 记 `excluded_symbols` / `exclude_unmatched`（>0 才写，故不开关时既有 run 逐字节不变）。
    """
    from . import dblink
    from .universe import crypto_symbols_of, is_crypto_symbol

    # 标的来源优先级：调用侧 codes > CONFIG.crypto_symbols > CONFIG.universe 里的 crypto: 项
    spec_codes = codes or strat.config.get("crypto_symbols") or crypto_symbols_of(
        strat.config.get("universe"))
    # `"all"` / `crypto:ALL` = **全池**（库内该周期**有数据**的全部标的，装配时现场解析）
    # —— 横截面策略（如 crypto_funding_short）要的是"全池 + 分层过滤"，不是硬编码符号串。
    # 它与"按数据源猜市场"是两件事：市场由 `bars="crypto"` 显式钉死，这里只决定**取哪些符号**。
    # ⚠️ 只在**显式写** `all`/`ALL` 时触发（符号列表里恰好有个叫 ALL 的合约？库内没有）；
    #    解析出的符号集会进产物 meta（`codes` / `universe_mode`），不是黑箱。
    if isinstance(spec_codes, str):
        spec_codes = [spec_codes]
    syms = [str(c).strip().upper() for c in (spec_codes or []) if str(c).strip()]
    # 规则型滚动成员（DEF-20261024-08）：区间表的并集就是本轮要读进来的全部标的
    # （逐日"谁在池里"由 `in_universe` 列表达，见下面 daily 段）。
    if intervals and not syms:
        syms = sorted({str(_r[0]) for _r in intervals})
    all_mode = len(syms) == 1 and syms[0] in ("ALL", "*")
    if not syms:
        raise BadArgs('加密 bars 源要求显式声明标的：在策略 CONFIG 写 '
                      'universe=["crypto:BTCUSDT,ETHUSDT"]（推荐）、'
                      'universe=["crypto:ALL"]（全池，横截面策略用），'
                      '或 crypto_symbols=[...]，或在调用侧传 codes=[...]')
    # 派生列：显式参数 > CONFIG 顶层 > CONFIG.params（strategy-dev 约定：可调项进 params）
    want_cols = crypto_opt_cols(
        cols if cols is not None else (
            strat.config.get("crypto_columns")
            or (getattr(strat, "params", None) or {}).get("crypto_columns")))
    p = list(strat.config.get("period") or [])
    p0 = str(period[0]) if period and period[0] else (str(p[0]) if p else "20190901")
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    t0 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]} 00:00:00"
    t1 = f"{p1[:4]}-{p1[4:6]}-{p1[6:]} 23:59:59"

    # ---- 预热前伸（DEF-20261022-04）：缺省 0 ⇒ 一切照旧（既有 run 的 bars_sha 不变）----
    _cfg = strat.config
    _prm = getattr(strat, "params", None) or {}
    warm = crypto_bars_warmup(
        # `or` 而不是 `is not None`：与 `crypto_columns` 同一套优先级 ——
        # **调用侧参数 > CONFIG 顶层 > CONFIG.params**，且 CONFIG 写的 0/空 视为"没声明"
        # ⇒ `--params '{"bars_warmup_bars": 400}'` 能覆盖策略里的 0（否则它永远改不动）。
        warm if warm is not None else (_cfg.get("bars_warmup") or _prm.get("bars_warmup")),
        bars=(_cfg.get("bars_warmup_bars") or _prm.get("bars_warmup_bars")),
        start=(_cfg.get("bars_start") or _prm.get("bars_start")))
    t0_eff = t0
    if warm["bars"] or warm["start"]:
        from datetime import datetime as _dt, timedelta as _td
        _span = CRYPTO_SPAN_MINUTES[freq]
        _cand = [t0]
        if warm["bars"]:
            _cand.append((_dt.strptime(t0, "%Y-%m-%d %H:%M:%S")
                          - _td(minutes=warm["bars"] * _span)).strftime("%Y-%m-%d %H:%M:%S"))
        if warm["start"]:
            _cand.append(warm["start"])
        t0_eff = min(_cand)          # 两条声明都给 ⇒ 取**更早者**（多前伸不会错，少前伸会静默失准）

    # ---- D5（DEF-20261022-15）：策略 SQL 的**前置窗口需求**（静态扫描字符串常量）----
    # 与"实际前伸了多少根"比对，见下方 `sql_window_check`。读不到源码（inline 加载）⇒ 0。
    from .loader import sql_window_need_bars, strategy_source_text
    _sql_need = sql_window_need_bars(strategy_source_text(strat))

    # ---- 标的排除（DEF-20261022-22）：**解析推迟到挂库之后**（DEF-20261117-05）----
    # 推迟理由：第③①条允许非 ASCII 真实标的进排除表，但必须用 **lake 白名单**兜底
    # （查不到就拒 = fail-closed）⇒ 解析时手上要有连接。过滤仍在 crypto:ALL 展开之后。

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
    _zpred = crypto_zero_vol_sql(freq)          # 非空 = 本周期要剔除零量持平 bar（只 1d）
    try:
        dblink.attach_crypto(con)
        _excl_decl = crypto_exclude_symbols(
            excl,
            config=_cfg.get("exclude_symbols"),
            params=_prm.get("exclude_symbols"),
            lake_ok=crypto_symbol_exists)
        if all_mode:
            # 全池 = 该周期在**本区间内**有 bar 的标的（口径可见：只认有行情的符号）。
            # 少了这一段，横截面策略只能把 500+ 个符号硬编码进策略文件。
            # ⚠️ 区间起点用 `t0_eff`（含预热前伸）且过同一道零量闸门 —— 否则"只有零量假 bar
            #    的退市标的"会先进池、再由下面的 COPY 被清掉，留下"声明 N 只实得 N-1 只"的
            #    缺标的假警报（全池模式本来不做缺标的检查，但它会白占 CRC 计算）。
            syms = [r[0] for r in con.execute(
                f"SELECT DISTINCT symbol FROM crypto.kline "
                f"WHERE freq = {_q(freq)} "
                f"  AND ts BETWEEN TIMESTAMP {_q(t0_eff)} AND TIMESTAMP {_q(t1)} {tail_guard} "
                + (f"  AND {_zpred} " if _zpred else "")
                + "ORDER BY 1").fetchall()]
            if not syms:
                raise BadArgs(
                    f'crypto:ALL 全池为空：freq={freq} × [{t0_eff} ~ {t1}] 没有任何 K 线 —— '
                    f'检查该周期是否已落库（`md_tools crypto status`）与区间是否落在覆盖内')
        # 🔴 DEF-20261117-05（2026-11-30，老板批「A全按推荐」第①步）：库里有 5 只**非 ASCII**
        # 的合法标的（龙虾USDT 等，币安真实上架），它们没有 D-MMR 档位覆盖 ⇒ 一旦进池就在
        # 引擎里 fail-closed 把整轮打停（实测 rc=3、零产物）。这里按规范字符集**显式跳过**并
        # 记账 —— **D-MMR 一个字没改**（老板只批 ③①，明确不批「跳过未覆盖标的」那条）。
        _charset_skipped = [c for c in syms if not is_crypto_symbol(c)]
        if _charset_skipped:
            syms = [c for c in syms if is_crypto_symbol(c)]
            if not syms:
                raise BadArgs(
                    f"标的集在字符集过滤后为空：候选里非规范符号 {len(_charset_skipped)} 只 "
                    f"{_charset_skipped[:10]}（规范 = [A-Z0-9]{{2,20}}；它们无档位覆盖，"
                    f"跳过会变成空池 ⇒ 直接拒跑，别让空回测冒充成功）")
        # ---- 标的排除（DEF-20261022-22）：全池展开之后、拼 SQL 之前过滤 ----
        # 三处同源（bars / 决策 / 资金费表）全靠这一处：`syms` 下游只被用来拼
        # `sym_lit`、写 meta、以及给 pipeline 导出资金费表（`symbols_resolved`）。
        _excl_hit: list[str] = []
        _excl_miss: list[str] = []
        if _excl_decl["symbols"]:
            _ex = apply_symbol_exclusions(syms, _excl_decl["symbols"])
            if not _ex["kept"]:
                raise BadArgs(
                    f"exclude_symbols 把标的集清空了：候选 {len(syms)} 只，声明排除 "
                    f"{_excl_decl['symbols']} —— 检查 CONFIG.exclude_symbols 是否写错")
            syms, _excl_hit, _excl_miss = _ex["kept"], _ex["removed"], _ex["unmatched"]
        sym_lit = ",".join(_q(c) for c in syms)
        # 零量持平 bar 的剔除根数（**可见**：>0 才进 meta + stderr，见段注释的 ①）
        zero_dropped = 0
        if _zpred:
            zero_dropped = int(con.execute(
                f"SELECT count(*) FROM crypto.kline WHERE freq = {_q(freq)} "
                f"  AND symbol IN ({sym_lit}) "
                f"  AND ts BETWEEN TIMESTAMP {_q(t0_eff)} AND TIMESTAMP {_q(t1)} {tail_guard} "
                f"  AND NOT ({_zpred})").fetchone()[0])
        if want_cols:
            # 带派生列：走 `_crypto_cols_sql`（同一 COPY 目标；列 = 原契约 + 追加列）
            sql = _crypto_cols_sql(freq=freq, sym_lit=sym_lit, t0=t0_eff, t1=t1,
                                   tail_guard=tail_guard, out=out, cols=want_cols)
        else:
            # 原分支：**一个字符都不改**（判据③：不开开关时既有 run 逐位不变）
            # ⚠️ 唯一的例外是 DEF-20261022-01 的零量闸门（只对 1d 拼上，其它周期逐字节不变）
            sql = f"""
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
            AND ts BETWEEN TIMESTAMP {_q(t0_eff)} AND TIMESTAMP {_q(t1)}
            {tail_guard}
            {('AND ' + _zpred) if _zpred else ''}
          ORDER BY symbol, ts
        ) TO {_q(out)} (FORMAT PARQUET)
        """
        # ORDER BY 勿省：行序确定 → parquet sha 可复现（与 A 股装配同规矩）
        con.execute(sql)
        n, nc, mn, mx = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), min(time)::VARCHAR, max(time)::VARCHAR "
            f"FROM read_parquet({_q(out)})").fetchone()
        # 🔴 **声明标的的覆盖性检查**（2026-10-02 全项目审查 SP-07 修）：
        # 原先只判「总行数 > 0」⇒ 声明 3 只但库里只有 1 只有数据时**静默放行**，
        # 回测少跑标的、绩效照出，而 `codes` 只报实际数、没人比对声明数。
        # 加密标的拼错（`BTCCUSDT`）或落在 1m 的 20 只之外时正是这个形状 —— 静默少标的。
        # ⚠️ 全池模式（`crypto:ALL`）下这条**不适用**：符号集就是从同一张表按同一区间
        #    查出来的（恒相等），跑它只会自我确认。
        got = {r[0] for r in con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet({_q(out)})").fetchall()}
        # ---- 逐日成分列 `in_universe`（DEF-20261024-08，2026-10-27）----
        # 与 A 股 `materialize_bars_lake` 的 daily 段**同构**（区间 × 实际时点 → 成员对 →
        # 等值 LEFT JOIN 回 bars），差别只有一处：加密的 `time` 是**bar 起点**（1d 是当日
        # 00:00、5m 是那根 5m 的开端），而成员区间是**按日**的 ⇒ 用 `CAST(time AS DATE)` 连接。
        # 语义：当天在池 ⇒ True（当日全部 bar 一致），掉出池 ⇒ False（策略/引擎据此不交易）。
        # ---- PIT 池装配容差（2026-11-28）----
        # `crypto_roll:` 的成员并集会带上该周期**从未落过 K 线**的标的（退市 / 从未有 4h），
        # 这不是拼写错误。判据：本周期全历史一行都没有 ⇒ 剔除并记账；有历史但窗口内缺 ⇒ 照旧报错。
        _pit_absent: list[str] = []
        if universe_mode == "daily":
            _pit_absent = pit_absent_symbols(con, syms, freq)
            if _pit_absent:
                print(
                    f"[crypto] WARN PIT 池装配：{len(_pit_absent)} 只标的在本周期（freq={freq}）"
                    f"全历史无 K 线 ⇒ 从装配中剔除（它们本来就不在可交易集合里）："
                    f"{_pit_absent}", file=sys.stderr)

        if universe_mode == "daily":
            if not intervals:
                raise BadArgs(
                    'universe_mode="daily" 需要逐日成员区间（intervals），本轮没有传入 —— '
                    '加密域的逐日成分只能由 `crypto_roll:` 规则提供（见 crypto_pool.py）')
            import pandas as pd
            _iv = pd.DataFrame(list(intervals), columns=["ts_code", "valid_from", "valid_to"])
            _iv["valid_from"] = pd.to_datetime(_iv["valid_from"])
            _iv["valid_to"] = pd.to_datetime(_iv["valid_to"])
            if _iv["valid_to"].isna().any():
                raise BadArgs(
                    "加密逐日成分的 valid_to 不可为空（开区间没有定义结束日）："
                    "crypto_roll 产出的区间总是闭区间 —— 检查传入的 intervals 来源")
            con.register("uni_iv", _iv)
            staged = str(tmp / f"bars.crypto.{freq}.uni.parquet")
            con.execute(f"""
            COPY (
              WITH mem AS (
                SELECT DISTINCT iv.ts_code, CAST(t.d AS DATE) AS d
                FROM uni_iv iv,
                     unnest(generate_series(CAST(iv.valid_from AS DATE),
                                            CAST(iv.valid_to AS DATE),
                                            INTERVAL 1 DAY)) AS t(d)
              )
              SELECT b.*, (m.ts_code IS NOT NULL) AS in_universe
              FROM read_parquet({_q(out)}) b
              LEFT JOIN mem m
                ON m.ts_code = b.ts_code AND m.d = CAST(b.time AS DATE)
              ORDER BY b.ts_code, b.time      -- 行序确定 → parquet sha 可复现（勿省）
            ) TO {_q(staged)} (FORMAT PARQUET)
            """)
            os.replace(staged, out)          # 原子替换（同目录 rename）
    finally:
        con.close()

    if not n:
        raise BadArgs(
            f"加密装配为空：{len(syms)} 只 × freq={freq} × [{t0} ~ {t1}] 没有任何 K 线。"
            f"检查 ① 该周期是否已落库（`md_tools crypto status`）；"
            f"② 1m 目前只落了 20 只主流；③ 区间是否落在数据覆盖内。")
    missing = ([s for s in syms if s not in got and s not in _pit_absent]
               if not all_mode else [])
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
    if want_cols:
        # 派生列**只在真开了才写进 meta**（不开关时 meta 与旧版逐字节相同）
        meta["extra_cols"] = list(want_cols)
    if universe_mode == "daily" or universe_roll:
        # UI 留痕（DEF-20261024-08）：本轮的"可交易集合"是逐日的，成员指纹必须进产物
        # （**只在声明了才写** ⇒ 既有 crypto: 清单 / crypto:ALL 的 run meta 逐字节不变）
        meta["universe_mode"] = universe_mode
        if universe_roll:
            meta["universe_roll"] = universe_roll
        meta["universe_intervals"] = len(intervals or [])
    if zero_dropped:
        # DEF-20261022-01：剔除的零量持平 bar 根数 —— **>0 才写**，故既有 run 的 meta 逐字节不变。
        meta["zero_volume_dropped"] = int(zero_dropped)
        print(f"[crypto] ⚠️ 已从 bars 剔除 {zero_dropped} 根零量持平 bar"
              f"（volume=0 且 quote_volume=0；退市/结算中的合约，源侧只剩最后一根的复制）"
              f" —— 落地侧见 `加密日更.py::trim_trailing_zero_bars`", file=sys.stderr)
    _pre_min, _pre_codes = 0, 0        # 前伸统计（下面两个判据共用；未进统计段 = 0 根前伸）
    if warm["bars"] or warm["start"] or _sql_need["need_bars"]:
        # DEF-20261022-04：前伸了多少、够不够，**写进产物**（不让"首日 NULL"继续静默）
        # D5（DEF-20261022-15）：即使策略**没声明**前伸，只要 SQL 里有长窗口也走这段统计
        # —— 否则"策略要 250 根、只给 200 根"这条永远没人看得见。
        try:
            _c2 = duckdb.connect(":memory:")
            try:
                _pre_min, _pre_codes = _c2.execute(
                    f"SELECT min(n), count(*) FROM ("
                    f"  SELECT ts_code, count(*) FILTER (WHERE time < TIMESTAMP {_q(t0)}) AS n"
                    f"  FROM read_parquet({_q(out)}) GROUP BY 1)").fetchone()
            finally:
                _c2.close()
        except Exception as e:                                  # noqa: BLE001
            print(f"[crypto] 预热前伸统计失败（不阻断）：{type(e).__name__}: {e}",
                  file=sys.stderr)
        _pre_min = int(_pre_min or 0)
    if warm["bars"] or warm["start"]:
        # 各派生列"至少要多少根前伸才不为 NULL"（只报**声明了的**列）
        _need = {}
        if "qv_pct" in want_cols:
            _need["qv_pct"] = CRYPTO_QV_WINDOW - 1
        for _c in want_cols:
            _m = _CRYPTO_FUND_RE.match(_c)
            if _m:
                _need[_c] = int(_m.group(1)) * (1440 // CRYPTO_SPAN_MINUTES[freq])
        _short = sorted([c for c, need in _need.items() if _pre_min < need])
        meta["bars_warmup"] = {
            "requested_bars": int(warm["bars"]),
            "requested_start": warm["start"] or None,
            "effective_start": t0_eff,
            "pre_roll_min_bars": _pre_min,       # 各标的**最少**拿到多少根前伸
            "pre_roll_codes": int(_pre_codes or 0),
            "warmup_short": bool(_short) or (_pre_min < int(warm["bars"])),
            "warmup_short_cols": _short,
            "needed_bars_by_col": _need,
        }
        print(f"[crypto] bars 预热前伸：输出起点 {t0} ⇒ **{t0_eff}**"
              f"（请求 {warm['bars']} 根 / 每标的实得最少 {_pre_min} 根）"
              + (f"；⚠️ 预热不足的列 {_short}" if _short else "")
              + ("；⚠️ 有标的前伸根数少于请求值" if _pre_min < int(warm["bars"]) else ""),
              file=sys.stderr)
    # ---- D5（DEF-20261022-15）：策略 SQL 的长窗 vs 实际前伸 ----
    # 判据 = 「源码里最长 `ROWS/RANGE n PRECEDING` 需要 n+1 根」> 「每标的实得前伸根数」。
    # 后果：**回测窗口前段**的窗口函数是短窗估计（分母/样本不足）⇒ 信号与全暖机不同，
    # 且多数情况下数据补不上（BTC 1d 从 2019-09-08 起，往前没有 K 线）。
    # 处置 = **可见**（stderr 醒目告警 + 产物 meta 点名缺多少根、怎么改）——
    # 不改 rc、不改 bars：既有 run 的读数口径由此变成"可判读"，而不是"静默错"。
    if int(_sql_need["need_bars"]) > _pre_min:
        _short_q = int(_sql_need["need_bars"]) - _pre_min
        meta["sql_window_check"] = {
            "sql_window_need_bars": int(_sql_need["need_bars"]),
            "sql_preceding_max": (_sql_need["preceding"] or [None])[0],
            "pre_roll_min_bars": _pre_min,
            "shortfall_bars": _short_q,
            "shortfall_example": _sql_need["examples"][:3],
            "advice": (f"把 CONFIG['bars_warmup_bars'] 提到 ≥{int(_sql_need['need_bars'])}"
                       f"（或用 --params '{{\"bars_warmup_bars\": "
                       f"{int(_sql_need['need_bars'])}}}' 覆盖）；"
                       f"若库内没有更早历史则这段读数**永久带短窗估计**，须在报告里声明"),
        }
        print(f"[crypto] ⚠️ 策略 SQL 的长窗需要 {int(_sql_need['need_bars'])} 根"
              f"（最长 ROWS {(_sql_need['preceding'] or ['?'])[0]} PRECEDING），"
              f"但实际前伸只有 {_pre_min} 根 ⇒ 回测窗口**前 {_short_q} 根**的窗口函数是"
              f"短窗估计（信号会与全暖机不同）。"
              f"修法：CONFIG['bars_warmup_bars'] ≥ {int(_sql_need['need_bars'])}"
              f"（或 --params '{{\"bars_warmup_bars\": {int(_sql_need['need_bars'])}}}'）。"
              f"详见产物 metrics.json 的 bars_source['sql_window_check']", file=sys.stderr)
    # ---- 字符集跳过的留痕（DEF-20261117-05）：被跳过必须可见（产物 + stderr）----
    if _charset_skipped:
        meta["symbol_charset_skipped"] = {
            "reason": "symbol_charset_unsupported",
            "n": len(_charset_skipped),
            "symbols": list(_charset_skipped),
        }
        print(f"[crypto] 标的字符集过滤：跳过 {len(_charset_skipped)} 只非规范符号 "
              f"{_charset_skipped[:10]}"
              f"（D-MMR 档位表无覆盖；显式跳过+记账，fail-closed 未改）", file=sys.stderr)
    # ---- 标的排除的**留痕**（DEF-20261022-22）------
    # 判据：被排除/被豁免的标的必须能在产物里查到（不许静默）。**只在声明了才写** ⇒
    # 不声明时既有 run 的 meta 逐字节不变（判据④：既有读数逐位不变）。
    # 一个键装齐四件事：谁声明的 / 声明了什么 / 真剔了谁 / 声明了但池里没有谁。
    if _excl_decl["symbols"]:
        meta["symbol_exclusion"] = {
            "source": _excl_decl["source"],
            "declared": list(_excl_decl["symbols"]),
            "removed": list(_excl_hit),
            "unmatched": list(_excl_miss),
        }
        print(f"[crypto] 标的排除：剔除 {len(_excl_hit)} 只 {_excl_hit}"
              + (f"；⚠️ 声明了但本轮池里没有 {_excl_miss}（拼错？）" if _excl_miss else "")
              + f"（来源 {_excl_decl['source']}；被排除标的不进资金费覆盖校验）",
              file=sys.stderr)
    if all_mode:
        # 全池模式的解析结果必须落进产物（否则事后无法回答"这一轮到底跑了哪些符号"）
        # ⚠️ 只在全池时写：显式列表的 run 其 meta 与旧版**逐字节相同**（判据③）
        meta["universe_mode"] = "all"
        meta["symbols_resolved"] = list(syms)
    return out, meta


# ---------------------------------------------------------------------------
# 期货源（2026-10-13，期货域 阶段 3 接线）：从 `ducklake_fut` 装配 bars + **规格表**
# ---------------------------------------------------------------------------
# 与加密源的**关键差异**（写在这里，免得照抄加密时漏项）：
#   ① bars 必须带 **`trading_day`**（夜盘归下一交易日）—— 引擎缺它就拒跑；
#   ② bars 要带 **`in_universe`**（当日是否主力/次主力）—— **换月平仓全靠它**，
#      没有它引擎会打印 `unmodeled` 里的"换月未生效"；连续码（`XX0.`）恒为 True
#      （它本身就是主力序列，不需要换月）；
#   ③ 除 bars 外还要**单独导出 `specs.parquet`**（品种级：乘数/tick/保证金率/三档手续费）
#      —— 期货没有保证金与手续费率就算不出任何结论，引擎对缺规格 fail-closed；
#   ④ 无复权 → 价类列恒等（`raw_*` = 价、`adj_factor` = 1.0），与加密同理写成**显式恒等**。

FUT_FREQS = ("1m", "5m", "15m", "30m", "60m", "1d")
FUT_DEFAULT_FREQ = "1d"
#: bars 里 `in_universe` 的判定：连续码后缀（`<品种>0.`）恒 True；真实合约看当日主力/次主力
_FUT_CONT_RE = r"^([A-Za-z]+)0\.[A-Z]+$"


def is_fut_spec(x: Any) -> bool:
    """期货源判定：`"fut"` 或 `"fut:<freq>"`（与 `crypto:`/`etf`/`pool:` **刻意不重叠**）。"""
    if not isinstance(x, str):
        return False
    s = x.strip().lower()
    return s == "fut" or s.startswith("fut:")


def fut_freq(spec: Any) -> str:
    """解析期货源的 freq 后缀（缺省 `1d`）；非法 → bad_args。"""
    s = str(spec).strip().lower()
    if s == "fut":
        return FUT_DEFAULT_FREQ
    f = s.split(":", 1)[1].strip()
    if not f:
        return FUT_DEFAULT_FREQ
    if f not in FUT_FREQS:
        raise BadArgs(f"期货 bars 周期不支持 {f!r}：可用 {'/'.join(FUT_FREQS)}"
                      f"（实际落了哪些周期见 md_tools status 的 fut 节）")
    return f


#: 期货规格**缺项判据**（唯一正本；装配器守卫与测试共用同一段 SQL，防两处漂移）。
#: `{src}` = 规格表的 SQL 源（如 `read_parquet('...')`）。
#: ⚠️ 费率（`fee_open`/`fee_close`）**对两种 fee_mode 都是必填**：`by_lot` 按手、
#: `by_amount` 按成交额万分之几，缺了就算不出净收益；`fee_close_today` 可为 NULL
#: （= 平今缺档，引擎退回平昨并标 `fee_approx`）。
_SPEC_GAP_SQL = """
    SELECT symbol,
           CASE WHEN multiplier  IS NULL THEN '乘数 ' ELSE '' END ||
           CASE WHEN price_tick  IS NULL THEN 'tick ' ELSE '' END ||
           CASE WHEN margin_rate IS NULL THEN '保证金率 ' ELSE '' END ||
           CASE WHEN coalesce(fee_mode,'') = '' THEN 'fee_mode ' ELSE '' END ||
           CASE WHEN fee_open IS NULL OR fee_close IS NULL THEN '手续费 ' ELSE '' END
           AS missing
    FROM {src}
    WHERE multiplier IS NULL OR price_tick IS NULL OR margin_rate IS NULL
       OR coalesce(fee_mode, '') = ''
       OR fee_open IS NULL OR fee_close IS NULL
    ORDER BY 1"""


def spec_gaps(con, specs_src: str) -> list:
    """规格表里**参数缺项**的 `(symbol, 缺失清单)` 列表（守卫与测试共用同一判据）。"""
    return con.execute(_SPEC_GAP_SQL.format(src=specs_src)).fetchall()


# ---------------------------------------------------------------------------
# 期货「换月价差」（展期价差 / roll gap）—— 2026-10-14（缺陷单 F-3）
# ---------------------------------------------------------------------------
# ## 为什么需要这一列
# `<品种>0.<交易所>`（`MA0.CZCE`）是新浪的**未后复权主力连续**码：它把不同合约的行情
# **拼接**成一条长序列（不可直接交割，只作研究/信号序列）。拼接那一天，序列的"收益"里
# 混进了**两个合约之间的价差**——真实滚动持仓并不赚这笔钱，而回测会把它当成策略收益。
#
# ## 推导（多少被当成了收益）
# 记拼接发生在序列第 t 日（t−1 日序列取旧主力 A 的价、t 日起取新主力 B 的价）：
#   · 序列收益(t)   = P_B(t)/P_A(t−1) − 1
#   · 真滚动收益(t) = P_B(t)/P_B(t−1) − 1   （在 t−1 收盘把 A 换成 B 的滚动持仓）
#   两者之差 = (P_B(t−1) − P_A(t−1)) / P_A(t−1)
# ⇒ 序列凭空多出 `gap := P_B(t−1) − P_A(t−1)`（每单位）。持仓 `lots` 手、
#   乘数 `mult` ⇒ 假收益 = `gap × lots × mult × sign(dir)`：
#   **多仓在 gap > 0（正向展期 / 远月升水）时被高估 ⇒ 扣掉它；空仓符号相反。**
#   记账在引擎侧（`apps\strategy_rs\src\engine_fut.rs` 的 roll_gap 段），口径必须与这里同源。
#
# ## 拼接点怎么定：**实测口径**，不是照抄 fut_main 的换月日（🔴 两条实测反例）
# 实测（2026-10-14，只读 `ducklake_fut`）：`fut_main.main_symbol` 的 OI 换月日 **≠**
# 连续码的真实拼接点，两个方向都有反例：
#   · **C0.DCE**：OI 于 10-12 收盘反超 ⇒ `fut_main` 10-13/10-14 两行**都是** `C2701.DCE`
#     （库内看不到 diff），而连续码 **10-14 才真拼接**（10-13 日末 2195 == `C2611.DCE`；
#     10-14 日末 2216 == `C2701.DCE`，OI/volume 也都对上）⇒ 按逐日 diff 收会**漏计**
#     （真价差 = 2224 − 2195 = **+29**，C 乘数 10 ⇒ 每手 **290 元**）。
#   · **PB0.SHFE**：`fut_main` 于 10-14 把主力切成 `PB2612.SHFE`（`switched=True`），
#     但连续码当天**仍逐根等于 `PB2611.SHFE`**（ts=10-13 21:05~21:50 全等）
#     ⇒ 按 diff 收会在**不含价差的 bar 上凭空扣钱**（假成本）。
#   ⇒ 本列**以"序列自己跟了哪一码"为准**（拼接点实测），`fut_main` 只用来给
#     **候选集**（当日主力 / 次主力）—— **不依赖 `switched`**（该列历史上是坏的，
#     FUT-20261014-01 已修但仍不作判据）、不依赖 `prev_symbol` 的写法。
#
# ## 判据（逐条可复算）
#   ① 连续码当**日末价**（同 freq 最后一根 bar 的收盘）与候选码当日日末价**精确相等**
#      （< 1e-9）⇒ 认定序列当天跟的是那一码；并列时优先主力
#      （并列 ⇒ 两码同价 ⇒ 该处 gap 必为 0，不产生金额误差）。
#   ② 与**上一交易日**（同品种在 `fut_main` 里的上一天）的跟踪目标不同 ⇒ 该日为换月 bar。
#   ③ `roll_gap` = 新码在 t−1 的日末价 − 旧码在 t−1 的日末价（**都在前一交易日取样**：
#      拼接的瞬间发生在 t−1 收盘之后、t 首根 bar 之前）。
#   ④ 识别不到（`fut_main` 无覆盖 / 序列跟的是第三码 / 缺日末价）⇒ `roll_gap = 0`
#      （**保守：不收费**）并进 `meta["roll"]` 计数 —— 不静默（`gap_na` / `idt_days`）。
#   ⑤ 真实合约（非连续码）恒 0（它就是它自己，没有拼接）。
#
# ⚠️ **残余缺口（如实登记，不许当已建模）**：本口径只在"**库里同时有**该主力/次主力合约的
# 同 freq 行情"时才能识别拼接点 —— 本仓合约级历史较短（多数品种只有近一年、且只落了少数
# 合约），故 2026 之前的历史换月基本识别不到（`meta["roll"]["idt_days"]` 会很低）。
# 这类日子仍是"知情近似"，消费方**必须**把它写进 `unmodeled`。


def _fut_roll_ctes(freq: str, d1: str) -> str:
    """连续码换月识别的 CTE 片段（口径正本见上方长注释；COPY 与计数两处共用同一段）。"""
    f, e = _q(freq), _q(d1)
    return f"""
      _fm AS (SELECT trading_day, upper(variety) AS variety, main_symbol, second_symbol,
                     lag(trading_day) OVER (PARTITION BY upper(variety) ORDER BY trading_day)
                       AS prev_day
              FROM fut.fut_main
              WHERE trading_day <= DATE {e} AND main_symbol IS NOT NULL),
      _dcl AS (SELECT symbol, trading_day, arg_max(close, ts) AS day_close
               FROM fut.fut_kline WHERE freq = {f} AND trading_day <= DATE {e}
               GROUP BY 1, 2),
      _cand AS (SELECT symbol, trading_day, day_close FROM _dcl
                WHERE symbol IN (SELECT main_symbol FROM _fm
                                 UNION SELECT second_symbol FROM _fm)),
      _idt AS (SELECT s.symbol AS cont_symbol, m.trading_day, m.prev_day,
                      (SELECT c.symbol FROM _cand c
                        WHERE c.symbol IN (m.main_symbol, m.second_symbol)
                          AND c.trading_day = m.trading_day
                          AND abs(c.day_close - s.day_close) < 1e-9
                        ORDER BY CASE WHEN c.symbol = m.main_symbol THEN 0 ELSE 1 END
                        LIMIT 1) AS tracked
               FROM _dcl s
               JOIN _fm m ON m.variety = upper(regexp_extract(s.symbol, '^([A-Za-z]+)', 1))
                         AND m.trading_day = s.trading_day
               WHERE regexp_matches(s.symbol, {_q(_FUT_CONT_RE)})),
      _sw AS (SELECT i.cont_symbol, i.trading_day, i.tracked AS new_sym,
                     p.tracked AS old_sym, p.trading_day AS prev_day
              FROM _idt i JOIN _idt p
                ON p.cont_symbol = i.cont_symbol AND p.trading_day = i.prev_day
              WHERE i.tracked IS NOT NULL AND p.tracked IS NOT NULL
                AND i.tracked <> p.tracked),
      _rg AS (SELECT w.cont_symbol, w.trading_day, w.new_sym, w.old_sym, w.prev_day,
                      (SELECT day_close FROM _cand
                        WHERE symbol = w.new_sym AND trading_day = w.prev_day)
                    - (SELECT day_close FROM _cand
                        WHERE symbol = w.old_sym AND trading_day = w.prev_day) AS gap
              FROM _sw w)"""


def materialize_bars_fut(strat, out_dir: Path, *,
                         period: tuple[str | None, str | None] | None = None,
                         freq: str = FUT_DEFAULT_FREQ,
                         codes: list | None = None,
                         spec_override: dict | None = None) -> tuple[str, dict]:
    r"""`bars="fut[:<freq>]"`：从 `ducklake_fut` 装配 bars 宽表 **并导出 specs.parquet**。

    返回 `(bars_path, meta)`；`meta["specs"]` 是规格表路径（pipeline 把它传给
    `--market fut --specs`）。

    ⚠️ **`spec_override`（2026-10-13 接续轮新增，缺省 None = 行为逐位不变）**：
    **只给质检/研究脚本**用的显式假设通道 —— 形如
    `{"PB": {"multiplier": 5.0, "price_tick": 5.0, "margin_rate": 0.16,
             "fee_mode": "by_lot", "fee_open": 3.0, "fee_close": 3.0,
             "fee_close_today": 0.0}}`（键 = **品种码**，大小写不敏感）。
    只有**真库参数缺项**（`_SPEC_GAP_SQL` 判出缺）的品种会被覆盖，且覆盖后仍会**复核一遍**：
    还缺就照样 fail-closed（假设值不能把缺项糊过去）。
    效果会如实记进 `meta["assumed_specs"]`（含原缺口清单），调用方**必须**把它打出来并标注
    「结论含假设值」—— 这是守卫给的三条出路里的 ③，不是放行通道：
    **生产路径（pipeline）永不传它**，缺参数的品种照旧跑不了。

    标的必须**显式声明**（fail-closed）：`CONFIG.universe=["fut:MA0.CZCE,RB0.SHFE"]`
    （推荐）或 `CONFIG.fut_symbols=[...]` 或调用侧 `codes=[...]`。

    ⚠️ 与加密同理：**不推断市场** —— 本项目记录过"按数据源猜市场"的事故（全 A 股篮子
    被路由到加密引擎，回测成功但全错）。

    ⚠️ 区间按 **`trading_day`**（不是 `ts` 的自然日）过滤 —— 夜盘归属由落地层算好，
    按自然日切会**错一天 = 前视一天**。

    🔴 **新列 `roll_gap`（2026-10-14 缺陷单 F-3）**：连续码的**换月展期价差**（拼接点那一根
    bar 上 = 新码(t−1) − 旧码(t−1) 的日末价差，其余恒 0；真实合约恒 0）。口径与推导见
    `_fut_roll_ctes` 上方长注释；本次生效程度回显在 `meta["roll"]`。引擎按
    `roll_gap × lots × multiplier × sign(持仓)` 记账（缺列 / 全 0 ⇒ 引擎行为逐位不变）。
    """
    from . import dblink
    from .universe import fut_symbols_of

    spec_codes = codes or strat.config.get("fut_symbols") or fut_symbols_of(
        strat.config.get("universe"))
    syms = [str(c).strip().upper() for c in spec_codes if str(c).strip()]
    if not syms:
        raise BadArgs('期货 bars 源要求显式声明标的：在策略 CONFIG 写 '
                      'universe=["fut:MA0.CZCE,RB0.SHFE"]（推荐），'
                      '或 fut_symbols=[...]，或在调用侧传 codes=[...]')
    p = list(strat.config.get("period") or [])
    p0 = str(period[0]) if period and period[0] else (str(p[0]) if p else "20090101")
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    d0 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]}"
    d1 = f"{p1[:4]}-{p1[4:6]}-{p1[6:]}"
    sym_lit = ",".join(_q(c) for c in syms)

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    # 🔴 **产物文件名带请求指纹**（2026-10-13 修 wart）：装配器是「先落 bars/specs → 再做
    # 守卫校验」⇒ 失败的那次会把半成品留在目标目录。固定文件名时，失败的那次会**覆盖**掉
    # 另一个 universe 已装配好的 specs —— 实测 `CS0.DCE`（缺参数）的失败装配把 specs 覆盖成
    # 缺参数版，让紧接着的引擎调用报出完全误导人的错误方向（看着像引擎的错）。
    # 按（标的集 × 周期 × 区间）取指纹后，**失败只污染自己那一份**，别人的产物完好。
    # ✅ **根治已做（2026-10-13 接续轮）**：产物先写 `<名字>.parquet.tmp`，**全部守卫通过后**
    #    才 `os.replace` 到正式名（与本仓事实层 `.tmp` → `os.replace` 的原子落盘纪律同款），
    #    任何守卫失败都会删掉临时文件 ⇒ 目标目录里**只有完整产物**，不再有"看着像产品、
    #    其实缺参数"的半成品（半成品比没产品更坏：下游会拿着它报出误导人的错误方向）。
    #    指纹命名保留 —— 它额外保证**不同 universe 之间不会互相覆盖**。
    import hashlib
    _tag = hashlib.sha256(
        ("|".join(sorted(syms)) + f"|{freq}|{p0}|{p1}").encode("utf-8")).hexdigest()[:8]
    out = str(dest / f"bars.fut.{freq}.{_tag}.parquet")
    specs_out = str(dest / f"specs.fut.{_tag}.parquet")
    out_w = out + ".tmp"          # 落盘用名（守门通过前不出现正式名）
    specs_w = specs_out + ".tmp"

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        dblink.attach_fut(con)
        # 换月价差 CTE（口径正本见 `_fut_roll_ctes` 上方长注释）：COPY 与计数两处共用同一段，
        # 防"判据与实现两处漂移"。
        _roll_cte = _fut_roll_ctes(freq, d1)
        # ORDER BY 勿省：行序确定 → parquet sha 可复现（与其它源同规矩）
        con.execute(f"""
        COPY (
          WITH {_roll_cte}
          SELECT k.symbol AS ts_code, CAST(k.ts AS VARCHAR) AS time,
                 -- 🔴 `trading_day` **必须归一成 YYYYMMDD**（`strftime`），不能直接
                 -- `CAST(... AS VARCHAR)`：DuckDB 会把 DATE 渲染成带横杠的 ISO
                 -- （实测引擎 equity 键变成 `2026-10-09`，与全项目 `d8` 惯例不一致，
                 --  且与 Rust 单测里的 `20261013` 口径对不上）。同一个值另出 `d8` 列。
                 strftime(k.trading_day, '%Y%m%d') AS trading_day,
                 strftime(k.trading_day, '%Y%m%d') AS d8,
                 k.open, k.high, k.low, k.close,
                 k.open AS raw_open,  k.high AS raw_high,
                 k.low  AS raw_low,   k.close AS raw_close,
                 k.close AS close_raw,        -- 别名：与 A 股双视图同名列对齐
                 1.0 AS adj_factor,           -- 期货无复权 → 恒等（显式写成 1.0，不是缺列）
                 k.volume AS vol, k.amount, k.open_interest, k.settle,
                 -- 🔴 **换月价差**（2026-10-14 缺陷单 F-3）：只在这一天非 0（= 连续码的
                 -- 拼接点），值 = 新码(t−1) − 旧码(t−1) 的日末价差。真实合约恒 0。
                 -- 引擎按 `gap × lots × multiplier × sign(持仓)` 记账；缺列/全 0 时
                 -- 引擎行为与加这一列之前**逐位相同**（见 `engine_fut.rs`）。
                 COALESCE(rg.gap, 0.0) AS roll_gap,
                 CASE
                   WHEN regexp_matches(k.symbol, {_q(_FUT_CONT_RE)}) THEN TRUE
                   ELSE EXISTS (SELECT 1 FROM fut.fut_main m
                                WHERE m.trading_day = k.trading_day
                                  AND (m.main_symbol = k.symbol OR m.second_symbol = k.symbol))
                 END AS in_universe,
                 -- 🔴 **`is_main`：主力专属**（2026-10-13 接续轮新增）。
                 -- 起因（真数据实测）：换月当天旧主力**立刻变成次主力** ⇒ `in_universe` 仍为 True
                 -- （实测 PB 20261014 主力 PB2612 / 次主力 PB2611）⇒ 引擎原先那条
                 -- 「合约掉出 `in_universe` ⇒ 平旧仓（action=roll）」**在真数据上一次都不会触发**
                 -- （全库两次主力切换 SS/PB 无一例外）—— 就是"看着判了其实没判"。
                 -- `in_universe` 语义**保持不动**（策略/仓位闸看的是"可交易集合" = 主力∪次主力），
                 -- 换月改由 `is_main` 判；连续码（`MA0.CZCE`）无合约到期概念 ⇒ 恒 TRUE。
                 CASE
                   WHEN regexp_matches(k.symbol, {_q(_FUT_CONT_RE)}) THEN TRUE
                   ELSE EXISTS (SELECT 1 FROM fut.fut_main m
                                WHERE m.trading_day = k.trading_day
                                  AND m.main_symbol = k.symbol)
                 END AS is_main
          FROM fut.fut_kline k
          LEFT JOIN _rg rg
            ON rg.cont_symbol = k.symbol AND rg.trading_day = k.trading_day
          WHERE k.freq = {_q(freq)} AND k.symbol IN ({sym_lit})
            AND k.trading_day BETWEEN DATE {_q(d0)} AND DATE {_q(d1)}
          ORDER BY k.symbol, k.ts
        ) TO {_q(out_w)} (FORMAT PARQUET)
        """)
        # 规格表：**按 bars 里出现的 symbol 逐行给**（连续码也要有 —— 它照品种参数收费）。
        # 品种码取 symbol 的前导字母（`MA0.CZCE`/`MA2701.CZCE` → `MA`），与 fut_variety 对齐。
        con.execute(f"""
        COPY (
          SELECT DISTINCT k.symbol AS symbol, v.multiplier, v.price_tick,
                 v.margin_rate, v.fee_open, v.fee_close, v.fee_close_today, v.fee_mode
          FROM fut.fut_kline k
          JOIN fut.fut_variety v
            ON upper(v.variety) = upper(regexp_extract(k.symbol, '^([A-Za-z]+)', 1))
          WHERE k.freq = {_q(freq)} AND k.symbol IN ({sym_lit})
            AND k.trading_day BETWEEN DATE {_q(d0)} AND DATE {_q(d1)}
          ORDER BY 1
        ) TO {_q(specs_w)} (FORMAT PARQUET)
        """)
        n, nc, mn, mx = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), min(time), max(time) "
            f"FROM read_parquet({_q(out_w)})").fetchone()
        got = {r[0] for r in con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet({_q(out_w)})").fetchall()}
        ns = con.execute(f"SELECT count(*) FROM read_parquet({_q(specs_w)})").fetchone()[0]
        # 换月价差（`roll_gap`）计数，与上面的 COPY 共用同一段 CTE（防两处漂移）。
        # ⚠️ 计数必须**落到本次产物范围内**（标的集 × 窗口）—— 否则会把别的品种/别的日子的
        # 换月算进来（`_sw`/`_rg` 是在整个 `fut_main` 覆盖上算的），读报告的人会以为"本次
        # 装配里有 N 个换月 bar"。
        # `switch_days` = 窗口内识别到的拼接点；`gap_na` = 识别到了但缺日末价（按 0 计，保守）；
        # `idt_days` = 序列"跟踪目标可判定"的天数（= 本口径的覆盖度，越低越说明合约级历史不足）。
        _scope = (f"cont_symbol IN ({sym_lit}) "
                  f"AND trading_day BETWEEN DATE {_q(d0)} AND DATE {_q(d1)}")
        roll_sw, roll_na, roll_idt = con.execute(f"""
            WITH {_roll_cte}
            SELECT (SELECT count(*) FROM _sw WHERE {_scope}),
                   (SELECT count(*) FROM _rg WHERE gap IS NULL AND {_scope}),
                   (SELECT count(*) FROM _idt WHERE tracked IS NOT NULL AND {_scope})""").fetchone()
        roll_bars, = con.execute(f"""WITH {_roll_cte}
            SELECT count(*) FROM _rg
            WHERE gap IS NOT NULL AND gap <> 0 AND cont_symbol IN ({sym_lit})
              AND trading_day BETWEEN DATE {_q(d0)} AND DATE {_q(d1)}""").fetchone()
        # 纵深防御：产物里**必须真的有**这一列（SQL 被改坏时给可读报错，而不是让下游
        # 引擎报"未建模"或让计数查询抛 duckdb 的 Binder Error —— 报错指向错方向比没报错更坏）
        _ocols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet({_q(out_w)})").fetchall()]
        if "roll_gap" not in _ocols:
            raise RuntimeError(
                "内部一致性：期货装配产物缺 `roll_gap` 列（2026-10-14 缺陷单 F-3 换月价差）"
                " —— 装配 SQL 被改坏了，请恢复 `COALESCE(rg.gap, 0.0) AS roll_gap`")
        # 🔴 **规格完整度前置校验**（2026-10-13 实测暴露）：引擎对缺参数 fail-closed，
        # 但它的报错只点一个合约名（`CS0.DCE 的 fee_mode="" 无法识别`），用户分不清是
        # "数据没抓到"还是"填错了"。这里**提前**把缺项逐项列出来。
        # 实测：全库 82 品种里 **73 个 fee_mode 为空**（9 个非空、其中 RB 费率缺 ⇒ 实际可跑 8 个），
        # 1 万元档主池 5 个品种里 **CS/RM 缺 tick + 手续费** ⇒ 它们跑不了回测，
        # 不是引擎苛刻 —— 没有手续费率就算不出净收益（按 0 糊 = 假结论）。
        # 🔴 **费率缺档判据必须对** `by_lot` **和** `by_amount` **都成立**（2026-10-13 接续轮实测修正）：
        # 原先只覆盖 `by_lot`，于是 **RB 这种 `by_amount` + 三档费率全 NULL** 的规格**能过守卫**，
        # 一路走到引擎深处才炸 —— 实测报的是 **duckdb 的底层错误**
        # `Invalid column type Null at index: 4, name: CAST(fee_open AS "DOUBLE")` + **rc=3（内部错误）**，
        # **指不出"去补 fut_variety 的费率"**（本仓反复吃过的"报错指向错方向"）。
        # ⚠️ 好消息：引擎**没有**按 0 收费（不是"静默免费"，是 fail-closed）—— 但错误的**位置与文案**都要修。
        bad_spec = spec_gaps(con, f"read_parquet({_q(specs_w)})")
        gaps0 = list(bad_spec)
        assumed: dict = {}
        if bad_spec and spec_override:
            # 显式假设通道（只有质检/研究脚本会传；见 docstring）。**只补缺项**，
            # 且只对 `spec_override` 里点名的品种；补完**再复核一遍**。
            import pandas as pd

            ov = {str(k).upper(): v for k, v in spec_override.items()}
            df = con.execute(f"SELECT * FROM read_parquet({_q(specs_w)})").df()
            var_of = df["symbol"].astype(str).str.upper().str.extract(r"^([A-Za-z]+)")[0]
            for i in df.index:
                key = str(var_of.iloc[i]).upper()
                if key not in ov:
                    continue
                row = ov[key]
                miss = [c for c in row if c in df.columns]
                if not miss:
                    continue
                for c in miss:
                    df.loc[i, c] = row[c]
                assumed[key] = {c: row[c] for c in miss}
            if assumed:
                con.register("_df_ov", df)
                con.execute(f"COPY (SELECT * FROM _df_ov) TO {_q(specs_w)} (FORMAT PARQUET)")
                con.unregister("_df_ov")
                bad_spec = spec_gaps(con, f"read_parquet({_q(specs_w)})")
                if bad_spec:
                    raise BadArgs(
                        f"期货规格表仍有**参数缺失**（假设值没盖全）："
                        f"{'；'.join(f'{s} 缺 {m.strip()}' for s, m in bad_spec)} —— "
                        f"`spec_override` 只能补真库缺口，补不齐就照样 fail-closed。")
        # `fut_main`（逐日主力/次主力映射）在本窗口的覆盖天数 —— 真实合约的 `in_universe`
        # 完全依赖它（见下方 fail-closed 守卫）。
        n_main, mn_main, mx_main = con.execute(
            f"SELECT count(*), min(trading_day), max(trading_day) FROM fut.fut_main "
            f"WHERE trading_day BETWEEN DATE {_q(d0)} AND DATE {_q(d1)}").fetchone()
        n_days = con.execute(
            f"SELECT count(DISTINCT trading_day) FROM read_parquet({_q(out_w)})").fetchone()[0]
    finally:
        con.close()

    # 🔴 **半成品清理 + 原子提升**（2026-10-13 接续轮根治）：下面任何一个守卫 raise，都要删掉
    #    临时产物 —— 正式名此刻还没出现 ⇒ "失败" = 目标目录里什么都没留下（而不是留一份
    #    缺参数的假产品：那种东西会让下游拿着它报出误导人的错误方向）。
    try:
        if not n:
            raise BadArgs(
                f"期货装配为空：{len(syms)} 个合约 × freq={freq} × [{d0} ~ {d1}] 没有任何 K 线。"
                f"检查 ① 该周期是否已落库（`md_tools status` 的 fut 节）；"
                f"② **1 分钟只有 1023 根滚动窗口**（≈4 个交易日）—— 长历史只能用 5m/60m/日线；"
                f"③ 合约码是否正确（郑商所 4 位年码，如 MA2701.CZCE）。")
        missing = [s for s in syms if s not in got]
        if missing:
            raise BadArgs(
                f"期货装配缺合约：声明 {len(syms)} 个，实得 {len(got)} 个；**库里查不到** {missing}。"
                f"常见原因：① 合约码拼错（郑商所是 4 位年码 `MA2701.CZCE`）；"
                f"② 该周期未覆盖（1m 只有最近 1023 根）；③ 区间内该合约未上市/已到期。")
        # 🔴 **真实合约的 `in_universe` 覆盖守卫**（2026-10-13 实测发现，fail-closed）：
        # `fut_main` 目前是**单日快照**（实测 82 行、全是同一个交易日 —— 落地脚本每次只写当天，
        # 历史靠日更逐日累积）。而真实合约（`MA2701.CZCE` 这类）的 `in_universe` **完全靠
        # `JOIN fut_main ON trading_day`** ⇒ 窗口内没有映射的那些日子**全部 false** ⇒
        # 引擎按"掉出主力"处理 ⇒ **开仓次日就换月平仓**，策略看起来在交易、其实一天都没持有，
        # 而所有结构性判据（行数/主键/夜盘归属）**全绿**。这是最坏的一类错（静默全错）。
        # 连续码（`MA0.`）不受影响（恒 True，不需要换月）。
        _real = []
        for _s in syms:
            _code = _s.split(".")[0]
            if not (_code[:-1].isalpha() and _code.endswith("0")):
                _real.append(_s)
        if _real and n_days and (n_main or 0) < n_days:
            raise BadArgs(
                f"期货装配含**真实合约** {_real}，但 `fut_main`（逐日主力/次主力映射）在本窗口只覆盖 "
                f"**{n_main or 0} / {n_days} 个交易日**（{mn_main} ~ {mx_main}）—— 覆盖不到的日子 "
                f"`in_universe` 会全为 false ⇒ 引擎按「掉出主力」处理 ⇒ **开仓次日就换月平仓**，"
                f"回测看起来在跑、其实一天都没持有，而结构性判据全绿（静默全错）。\n"
                f"三条出路：① **研究用连续码**（`MA0.CZCE` —— 恒 `in_universe=True`，无需换月；"
                f"换月点的**展期价差已按 `roll_gap` 建模**（2026-10-14 缺陷单 F-3，拼接点实测口径，"
                f"见 `_fut_roll_ctes` 注释）——**但只在库里同时有该主力/次主力同 freq 行情时才识别得到**，"
                f"识别不到的日子仍是知情近似 ⇒ 消费方必须看 `meta['roll']` 并写进 unmodeled）；"
                f"② 等 `fut_main` 逐日累积够窗口"
                f"（落地脚本每次写当天，历史只会往前走）；③ 自己按真实合约造一份 `in_universe` 列"
                f"并用 `--bars` 直调引擎（此时引擎的换月逻辑才是被验对象）。")
        if bad_spec:
            _det = "；".join(f"{s} 缺 {m.strip()}" for s, m in bad_spec)
            raise BadArgs(
                f"期货规格表有**参数缺失**：{_det}。\n"
                f"成因是**数据层缺口**（不是引擎苛刻）：`ducklake_fut.fut_variety` 目前只有少数"
                f"品种抓到了交易所/公司参数页（**精确口径 2026-10-13 实测**：82 个品种里"
                f"`fee_mode` 非空只有 9 个、其中 **RB 费率三档全空 ⇒ 实际可跑 8 个**；"
                f"`price_tick` 只有 10 个品种有值；⚠️ 其余 73 行是**空串不是 NULL**）。\n"
                f"没有手续费率/乘数/保证金率就算不出净收益 —— 本仓 fail-closed，**绝不按 0 糊**。\n"
                f"三条出路：① 换参数齐备的品种（当前 1 万元档可跑的是 C / FG / SA）；"
                f"② 补 `scripts\\v2\\落地\\期货日更.py` 的参数抓取（看 `fut_variety.fee_src` "
                f"非空的那几个品种是怎么拿到的）；③ 研究场景可用 `--specs` 手工给自造规格表，"
                f"但**结论必须标明是假设值**。")
        if not ns:
            raise BadArgs(
                f"期货装配缺**规格表**：bars 有 {n} 行，但按合约前导字母 join `fut_variety` "
                f"没得到任何参数行。规格（乘数/tick/保证金率/手续费）是期货引擎的**硬输入**，"
                f"缺它就 fail-closed（不按 0 糊）。检查 `ducklake_fut.fut_variety` 的 `variety` 列。")
    except BaseException:
        for _p in (out_w, specs_w):
            try:
                os.remove(_p)
            except OSError:
                pass
        raise
    # 守卫全过 ⇒ **原子提升**为正式名（同目录 rename；与本仓事实层 `.tmp → os.replace` 同款）。
    os.replace(out_w, out)
    os.replace(specs_w, specs_out)

    meta = {
        "source": "fut", "db": "fut", "db_mode": "lake",
        "table": "fut_kline", "freq": freq,
        "rows": int(n), "codes": int(nc),
        "time_min": str(mn), "time_max": str(mx),
        "period": [p0, p1],
        # 口径标记：下游据此知道"年化 244、Asia/Shanghai + 夜盘归下一交易日、无复权、可双向 T+0"
        "market": "fut", "calendar": "shanghai_futures", "adjust": "none",
        "specs": specs_out, "spec_rows": int(ns),
        "sha256": _sha256(out),
        # 🔴 **假设值的如实留痕**（非空即表示本次装配含手工假设 ⇒ 调用方必须打出来标注）
        "assumed_specs": assumed,
        "spec_gaps_before_assume": [[s, m.strip()] for s, m in (gaps0 or [])],
        # 🔴 **换月价差口径回显**（缺陷单 F-3，2026-10-14）：本次产物里 `roll_gap` 生效到什么
        # 程度。`bars` = 产物内 roll_gap ≠ 0 的 bar 数（= 换月 bar）；`switch_days` = 识别到的
        # 拼接点数；`gap_na` = 识别到但缺日末价、**按 0 保守处理**的点数；
        # `idt_days` = 序列跟踪目标可判定的天数（口径覆盖度 —— 本仓合约级历史短，这个数小
        # 就意味着"多数历史换月识别不到"，消费方**必须**把它写进 unmodeled，别当已建模）。
        "roll": {
            "model": "splice_verified",
            "freq": freq,
            "bars": int(roll_bars),
            "switch_days": int(roll_sw or 0),
            "gap_na": int(roll_na or 0),
            "idt_days": int(roll_idt or 0),
        },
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

_ETF_DAY = FACT_ROOT / "etf" / "etf_day"


def is_etf_spec(spec) -> bool:
    r"""bars="etf"：本仓 **ETF 事实层**（`fact/etf/etf_day`；**旧名** `parquet_v2/etf/etf_day`
    = 2026-10-17 三层迁移前的 E 盘路径，目录已删，现役根目录 = `路径.FACT_ROOT`）双视图装配。

    与 bars="lake" 的差别只在**数据源**：ETF 不在业务层 day_adj（那是 A 股个股/指数域），
    而是独立事实层 `fact/etf`（旧名 `parquet_v2/etf`）—— CHESHI ETF 库迁移 + 腾讯日更，
    口径与缺陷见 .agents/docs/ETF域迁移与池子系统.md。**列契约与 lake2 逐列相同**，
    故引擎/ctx/manage 侧零改动即可复用。
    ⚠️ 2026-10-11 更正：ETF **有**公司行为（份额折算/分红）—— 除权除息会计层**适用**，
    事件表 = `fact/etf/etf_ca.parquet`（旧名 `parquet_v2/etf/etf_ca.parquet`；
    `scripts\v2\落地\ETF公司行为.py` 派生；
    列契约与 A 股 `fact/xdxr`（旧名 `parquet_v2\xdxr`）同构），由 `pipeline.py` 在 `bars="etf"` 时**缺省挂载**。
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
        "note": "ETF 事实层 fact/etf（旧名 parquet_v2/etf；CHESHI 迁移 + 腾讯日更）；公司行为事件表 = fact/etf/etf_ca.parquet（旧名 parquet_v2/etf/etf_ca.parquet；2026-10-11 起 pipeline 缺省挂载）",
        "universe_mode": universe_mode,
        **({"universe_intervals": len(intervals)} if universe_mode == "daily" else {}),
    }
    (dest / f"bars.{freq}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, meta

# ===========================================================================
# 资产域注册表（DOMAINS）—— 2026-10-18「域分派收成一张表」task-3 阶段 1
# ===========================================================================
# 为什么要有这张表（实测代价，正本 = 工作区\架构审查_20261018\队友产出\audit-strategy_boundaries.md §2.3）：
#   新增一个资产域此前要动 **10 个文件 / ~38 处分支** —— `pipeline.py` 一家就有
#   5 路数据源 `if/elif`（:535/654/710/723/747）+ 3 路 manage `if/elif`（:1024/1046/1066）
#   + 9 处 `market ==` 字面链；而 `apps\live\feeds.py:197-205` **又复制了一份三路分派**
#   ⇒ 两份必须手工同步，且**没有任何判据**保证同步。
#
# 本表 = **域知识的单一来源**：判域 / 物化 / 频率解析 / 年化天数 / 日结偏移 / 拒单列名 /
# 成交口径 / 成本模型 / 试跑开仓口径 / manage 入口，全部一行声明。管线与实盘侧一律**查表**。
#
# ⚠️ **阶段 1 只加表，不改任何既有分派路径**：旧分支原样保留，由
#   `tests\test_domains_registry.py` 的一致性判据证明「查表结果 == 旧分支结果」。
#   阶段 2/3 才把 pipeline / live.feeds 改成查表，且以**四域逐位对拍**为硬判据。
#
# ⚠️ 字段取值**不是设计意图的重新表述，而是既有行为的逐项抄录**（抄错 ⇒ 对拍红）。
#   每个字段都注明了"对应原来哪一行、为什么是这个值"。**改动本表 = 改域语义**，
#   必须走对拍（`对拍规范.md` §1「口径/语义变更」行），不许"看着对"就改。
#
# 新增一个域的最小动作（阶段 2/3 落地后的目标）：
#   ① `sources` 里写物化函数；② 有 manage 的写 `managed_<域>`；③ **本表加一行**；
#   ④ `apps\live` 侧水位/门禁；⑤ 引擎侧（Rust，`--market` 分支）。 —— 管线自身零改动。

#: `DomainSpec.market` 的合法取值（引擎 `--market` 的取值域 + 报告语义域）。
#: ⚠️ **不是每个域一个 market**：ETF 走 A 股引擎与 A 股 manage，`market` 就是 `"ashare"`
#: （`pipeline.py` 的 etf 分支**刻意不设 `market`** —— 它不是"第三个市场"，只是另一条数据源）。
DOMAIN_MARKETS = ("ashare", "crypto", "fut")


@dataclass(frozen=True)
class DomainSpec:
    """一个资产域的全部声明（字段语义见各注释；取值 = 既有行为的抄录）。

    ⚠️ 本类是**冻结**的（`frozen=True`）：域知识是声明，不是可变的运行时状态。
    """

    #: 域键（`DOMAINS` 的键；也是 `live` 侧水位/门禁按域分派的键）。
    key: str
    #: **判域函数**：`bars` 源 spec（str）→ 是否属于本域。正本 = 本文件里的 `is_*_spec`。
    #: 🔴 各域判定**刻意不重叠**（`crypto:`/`fut:`/`etf`/`lake` 前缀互斥），见一致性判据 ①。
    detect: Callable[[Any], bool]
    #: **物化函数**：`materialize_bars_*(strat, out_dir, *, period, ...) -> (bars_path, meta)`。
    #: 签名不统一（加密吃 `freq`、期货吃 `freq`+`codes`、A 股/ETF 吃 `universe_mode`）
    #: ⇒ 调用侧按 `freq_of` 是否为 None 分两族传参；**不强行统一签名**（统一 = 改行为）。
    #: `retired` 的域（kline）为 None —— 判定保留、入口 fail-fast。
    materialize: Callable[..., Any] | None = None
    #: **频率解析**：spec → 粒度（`crypto_freq` / `fut_freq`）。A 股/ETF 无频率后缀 ⇒ None。
    freq_of: Callable[[Any], str] | None = None
    #: 引擎/报告语义市场 ∈ `DOMAIN_MARKETS`。它决定 `--market` 旗标、报告的年化与基准口径、
    #: 以及 `_run_exe` 里 `--defer-max` 的注入与否（A 股专属旗标）。ETF = `"ashare"`。
    market: str = "ashare"
    #: **年化天数**（兜底值）。引擎自报的 `perf.annual_days` 是唯一权威（`reports.py:530`），
    #: 本字段是引擎缺该键时的回落值 + 声明层单一来源。实测（四域 baseline 产物
    #: `perf.annual_days`）：A 股 244 / 加密 365 / 期货 244 / ETF 244。
    annual_days: int = 244
    #: **日结决策偏移秒数**（`managed.merge` / `_mgr_time_keys` 用，见 `managed._to_td_scalar`）：
    #: 纯日期串的 manage 决策补到"收盘确认时刻"，否则引擎在当日 00:00 成交 = 前视。
    #: A 股/ETF = 15:00（`ASHARE_DAY_OFFSET_S`，既有缺省）；加密 = 23:59:59（7×24 无收盘）。
    #: ⚠️ 期货 = **15:00，但对该域不生效**（期货决策一律带完整时刻 ⇒ 永不进补偏移分支）；
    #: 这里抄的是 pipeline 的既有取值（它从不给期货改 `_day_off_s`），不改 = 逐位不变。
    day_offset_s: float = 15 * 3600
    #: 本域决策是否**必须**带完整时刻（含时钟）。期货 True：收市时刻随品种/日夜盘变化，
    #: **没有固定 offset 可用** ⇒ 管线对纯日期决策 fail-closed（`pipeline.py` 的 `_bad_t` 守卫）。
    require_full_time: bool = False
    #: **拒单行的标的列名**（`pipeline._rej_code`）：A 股/ETF 引擎写 `ts_code`，
    #: 加密/期货引擎写 `symbol`（正本 = `apps\strategy_rs\src\main.rs` 的三处 rejects_json）。
    reject_code_key: str = "ts_code"
    #: 引擎 `allow_short`（目标方向协议：`sell` = 目标持空）。A 股/ETF 单向 ⇒ False。
    #: 正本写法 = pipeline 的两处 `allow_short=(market in ("crypto","fut"))`（:843/:944）。
    allow_short: bool = False
    #: **成本模型族**（三套刻意独立、不通用）：`ashare`（佣金/印花/滑点）/ `crypto`
    #: （taker/maker/滑点/资金费）/ `fut`（规格表：乘数/tick/保证金率/三档手续费）。
    #: 用于 `pl["fees"]` 的 A 股专属守卫（`pipeline.py:526`）。
    costs_model: str = "ashare"
    #: 成本模型错配时的**修法提示**（原 `pipeline.py:527-531` 的报错文案，逐字抄录）。
    costs_hint: str = ""
    #: **域级成本缺省**（键 = `_FEE_FLAGS` 四件套之一，值 = 费率小数）。
    #: 语义：**只在本域**、且调用侧（`pl["fees"]`）**没有显式给该键**时补上；给了就以调用侧为准。
    #: ETF = `{"stamp_tax": 0.0}` —— 场内 ETF 二级市场买卖**依法免印花税**
    #: （证券交易印花税只对**股票**出让方按 0.05% 征收；ETF 不是股票），而本域复用 A 股成本模型
    #: （`costs_model="ashare"`）⇒ 不补就每笔卖出多扣 5bp、全部 ETF 回测成本系统性偏高，且产物里
    #: 看不出来（DEF-20261110-58；2026-11-11 老板批「按法规修正」）。
    #: 空字典（缺省）= 不加任何缺省 ⇒ A 股/加密/期货行为逐位不变。
    default_fees: dict[str, float] = field(default_factory=dict)
    #: `sell_fill` 缺省（A 股/ETF = `"close"`：买 T+1 开盘 / 卖触发日收盘）。
    #: 加密/期货 = None（引擎不吃该旗标，注入即 fail-closed）。
    default_sell_fill: str | None = "close"
    #: `fill_mode` 缺省覆盖（加密/期货 = `"next_open"`：7×24 与无集合竞价 ⇒ 次根开盘更贴近真实；
    #: 且 `crypto_momentum.py` 自己的注释就写「成交错位由引擎承担」）。None = 不覆盖上层缺省。
    default_fill_mode: str | None = None
    #: manage 存在且调用侧未给 ind 时，本域是否**内建 ind 快照**（A 股/ETF 走 `materialize_ind_lake`）。
    #: 正本 = pipeline 两处 `not pl.get("ind") and strat.manage is not None and market == "ashare"`
    #: （显式 parquet 源路径下也不内建 —— 那两处只在 lake/etf 分支里）。
    ind_snapshot: bool = True
    #: 公司行为事件表的**缺省路径**（`--xdxr`）。ETF = `fact/etf/etf_ca.parquet`
    #: （**旧名** `parquet_v2/etf/etf_ca.parquet`，2026-10-17 迁移前；2026-10-11 起缺省挂载；
    #:  不挂时 8 只 ETF 组合 10.7 年少算约 130pct）。
    #: None = 不注入 ⇒ 引擎用自己缺省（A 股引擎缺省目录 `fact\xdxr`；加密/期货无此概念）。
    ca_events: Path | None = None
    # ↑ 🔴 **ETF 公司行为事件表的唯一真值就在这个字段**（2026-11-11，DEF-20261110-84）：
    #   2026-10-11 起缺省挂载 `fact\etf\etf_ca.parquet`（不挂时 8 只 ETF 组合 10.7 年少算约
    #   130pct）。事件表由 `scripts\v2\落地\ETF公司行为.py` 从复权因子阶跃派生（列契约与 xdxr 同构）。
    #   为什么 ETF 需要它：ETF 事实层是「原始价 + 复权因子」双视图、撮合走原始价，而 A 股除权
    #   除息事件表 `fact\xdxr` **不含 ETF** ⇒ 份额折算/分红当日持仓市值会凭空跳空。
    #   ⚠️ 别在别处再建一个"同值常量"（pipeline 曾有过一个零引用的 `ETF_CA_EVENTS`，已删）。
    #: 试跑（pass 1）**开仓类决策的判定口径**：True = 按 `note == "sig:open"`（双向域必须，
    #: 否则空头全丢）；False = 按 `action == "buy"`（单向域既有口径）。
    #: ⚠️ 期货**刻意是 False** —— 期货虽同为目标方向协议，但 pipeline 既有行为就是走 `buy` 分支；
    #: 改成 True 属**语义变更**（试跑锚点集会变 ⇒ 决策集变），须单独走对拍，不在本轮范围。
    trial_entry_by_note: bool = False
    #: 引擎是否吃 `--defer-max`（"推迟成交上限"，配合涨跌停/停牌）—— **A 股专属旗标**，
    #: 异域注入即引擎 fail-closed（bad_args）。正本 = pipeline `_run_exe` 的
    #: `_mkt not in ("crypto","fut")`（2026-10-18 改为查本字段）。
    supports_defer_max: bool = True
    #: 本域是否**只许产出一列定仓**（`qty`/`weight`/`frac` 三选一）。加密 True（老板 2026-11-02
    #: 裁决：策略层说清按哪个算）；A 股/期货 = False（各自独立系统，行为不动）。
    #: 正本 = pipeline `check_sizing_columns(final_path, _rd.single_sizing_column)`。
    single_sizing_column: bool = False
    #: 本域**禁止** `bars_intraday`（分钟成交快照）时的报错文案（空串 = 允许）。
    #: 正本 = pipeline 的 `if market == "crypto": ... raise BadArgs('加密回测不支持 bars_intraday…')`。
    forbids_intraday_msg: str = ""
    #: 本域**禁止** `universe_mode="daily"`（逐日成分列）时的报错文案（空串 = 允许）。
    forbids_universe_daily_msg: str = ""
    #: 锚点式 manage 的**参数键名**（按序取第一个非空）：加密 `("crypto_anchor",)`；
    #: 期货 `("fut_anchor","crypto_anchor")`（既有行为就是两者都认）。空元组 = 非锚点式。
    anchor_pl_keys: tuple[str, ...] = ()
    #: `pl["manage_state_mode"]=="prev"` 是否对本域生效（False = 该域用自己的锚点机制，
    #: 正本 = pipeline 的 `market != "crypto" and _st_mode == "prev"`）。
    manage_state_mode_applies: bool = True
    #: manage 入口：`"<模块名>:<函数名>"`（**字符串延迟解析**，见 `domain_manage`）。
    #: 为什么用字符串：`managed_crypto` / `managed_fut` 在 pipeline 里本就是**函数内延迟 import**
    #: （避免 `sources` ← `managed*` 的导入环与导入税），注册表若直接持有函数对象就得在
    #: 模块级 import 它们 ⇒ 把环引入脚本层。字符串 + 运行时解析 = 保留既有导入时机。
    manage_ref: str | None = None
    #: 本域已退役时的 fail-fast 文案（kline：判定保留、入口拒绝）。None = 在用域。
    retired_msg: str | None = None
    #: 退役域在**分钟快照**入口的 fail-fast 文案（kline 有两套文案，见 `pipeline.py:763`）。
    retired_intraday_msg: str | None = None
    #: **本域的缺省 spec**：调用侧完全没声明数据源时要用的源名（A 股 = `"lake"`）。
    #: None = 本域**没有**缺省源（必须显式声明才可能落到本域）—— 只有缺省域该有值。
    spec_default: str | None = None
    # ---------------- 能力守卫（DEF-20261026-11，2026-10-26）----------------
    # 为什么要有这四项：修前 `pipeline.py` 用 **4 处 `_rd.key != "crypto"` / `not in (...)`**
    # 判断"这个域支不支持某个 opt-in 能力"。那是**域知识写在函数体里**：加一个域要改函数、
    # 而且判据（`check_dispatch_single_source.py`）当时只认 `market|mkt` 变量，对 `_rd.key`
    # **完全盲**（报绿但没守住）。现在改成表字段：**能/不能由声明说**，守卫只读表。
    #: 是否支持 `exclude_symbols`（标的排除）。**加密 True**：符号在装配层
    #: （`materialize_bars_crypto`）剔除；其余域 False ⇒ 声明即 fail-closed（不静默忽略）。
    supports_exclude_symbols: bool = False
    #: 是否吃**杠杆/强平口径加固**的 9 个键（`notional_lev` / `liq_*` / `leverage_brackets` /
    #: `symbol_filters` / `violent_bar_threshold` …）。**只有加密 True**（逐标的档位与保险清算费
    #: 是加密引擎的语义）；异域声明 ⇒ fail-closed。
    supports_leverage_keys: bool = False
    #: 是否支持**日频目标权重再平衡**（`weight_rebalance` + `rebalance_tol`，引擎
    #: `--weight-rebalance`）。**只有加密 True**（A 股/期货/ETF 尚未实现 ⇒ 声明即拒跑）。
    supports_weight_rebalance: bool = False
    #: 是否支持 **P3 段间编排**（`account_loop`：续跑快照 + 分段拼接）。
    #: **A 股/ETF True** —— 续跑快照是 `Pf` 格式；加密/期货的账本（PfCrypto/PfFut）是独立实现
    #: ⇒ 快照不通用，声明即拒跑。
    supports_account_loop: bool = False
    #: **本域 bars 装配读哪个 lake**（`lakedb.LAKES` 的键；None = 不读 lake）。
    #: 用途（2026-10-22，缺陷单 DEF-20261022-08）：装配前后各取一次该 lake 的
    #: `ducklake_snapshot.max(snapshot_id)` ⇒ 若跑动期间有提交落地，产物记
    #: `inputs_dirty=true`（防"两次 run 的输入不同却被当成策略效果不同"）。
    #: ETF 是**事实层 parquet**（`D:\A-data\fact\etf`）⇒ 无 lake 可探（None）。
    lake: str | None = None
    #: 一句话说明（人读；也是"这一行代表什么"的落点）。
    note: str = ""


#: 域分派顺序 = **既有 if/elif 链的顺序**（`pipeline.py` 数据源分派：
#: crypto → fut → etf → lake → kline）。各域判定互斥，顺序在语义上不影响结果，
#: 但**保留原顺序**是为了让"查表"与"旧分支"在最坏情况下也走同一条路（对拍的可解释性）。
#: `kline` 列在末位：它是**已退役的域**（判定保留、入口 fail-fast），不是在用数据源。
DOMAIN_ORDER = ("crypto", "fut", "etf", "ashare", "kline")

#: 域注册表 —— **加一个域 = 加一行**。字段语义见 `DomainSpec`，取值 = 既有行为逐项抄录。
DOMAINS: dict[str, DomainSpec] = {
    # ---------------- A 股（业务层 lake 双视图；默认域） ----------------
    "ashare": DomainSpec(
        key="ashare",
        detect=is_lake_spec,
        materialize=materialize_bars_lake,
        freq_of=None,
        market="ashare",
        annual_days=244,                      # 实测 perf.annual_days=244（reports 回落 244）
        day_offset_s=15 * 3600,
        require_full_time=False,
        reject_code_key="ts_code",            # main.rs:970 的 rejects_json
        allow_short=False,
        costs_model="ashare",
        costs_hint="",
        default_sell_fill="close",
        default_fill_mode=None,               # 不覆盖上层（引擎/CLI 缺省 next_open）
        ind_snapshot=True,
        ca_events=None,                       # 引擎缺省目录 fact\xdxr
        trial_entry_by_note=False,
        spec_default="lake",                  # 调用侧没声明 bars 时的缺省源（唯一有缺省源的域）
        lake="biz",                           # 装配读 ducklake（业务层 A 股）
        # 能力守卫（DEF-20261026-11）：无标的排除 / 无杠杆档位 / 无日频再平衡；
        # **有**段间编排（account_loop 的续跑快照是 Pf 格式 = A 股账本）。
        supports_exclude_symbols=False,
        supports_leverage_keys=False,
        supports_weight_rebalance=False,
        supports_account_loop=True,
        manage_ref="managed:run_manage",
        note="业务层 day_adj × raw_adj_factor 双视图（后复权信号 / 原始价撮合）；池 + fin_sql + 指标 + 除权除息会计",
    ),
    # ---------------- 加密（独立域：UTC naive / 7×24 / 无复权 / 可做空） ----------------
    "crypto": DomainSpec(
        key="crypto",
        detect=is_crypto_spec,
        materialize=materialize_bars_crypto,
        freq_of=crypto_freq,
        market="crypto",
        # 老板 2026-11-02 裁决：策略只许产出一列定仓（主写法 `frac` + `leverage`）；
        # 多列 ⇒ 策略层 fail-closed（`pipeline.check_sizing_columns`）。A 股/期货是独立系统，不开此闸。
        single_sizing_column=True,
        annual_days=365,                      # 实测 perf.annual_days=365（7×24）
        day_offset_s=23 * 3600 + 59 * 60 + 59,   # 当日末刻：7×24 无收盘，补 15:00 会前视 ≤8h
        require_full_time=False,
        reject_code_key="symbol",             # main.rs:1196 的 rejects_json
        allow_short=True,                     # 目标方向协议（sell = 目标持空）
        costs_model="crypto",
        costs_hint=('pl["fees"] 是 **A 股**成本覆盖；加密域用 pl["taker_rate"]/["maker_rate"]/'
                    '["slippage"] + pl["exit_fill"]，期货域用**规格表**'
                    '（`--specs`：乘数/tick/保证金率/三档手续费）—— 三套成本模型刻意独立，不通用'),
        default_sell_fill=None,               # 引擎 fail-closed：--sell-fill 是 A 股专属旗标
        default_fill_mode="next_open",        # 7×24 无收盘竞价：次根开盘更贴近真实成交
        ind_snapshot=False,                   # 不走 A 股池/fin_sql/指标
        ca_events=None,                       # 无复权 ⇒ 无公司行为
        trial_entry_by_note=True,             # 只按 action=='buy' 会漏掉全部空头
        supports_defer_max=False,             # A 股专属旗标，加密引擎 fail-closed
        forbids_intraday_msg=('加密回测不支持 bars_intraday（A 股分钟物化路径）：'
                              '加密粒度直接写在 bars 里，如 bars="crypto:1h"'),
        forbids_universe_daily_msg=('加密回测不支持 universe_mode="daily"（A 股池逐日成分）：'
                                    '标的用 CONFIG.crypto_symbols 显式声明'),
        anchor_pl_keys=("crypto_anchor",),    # 锚点式 manage（只有加密轨迹有这一个键）
        manage_state_mode_applies=False,      # 加密用 crypto_anchor，不看 manage_state_mode
        # 能力守卫（DEF-20261026-11）：加密是**唯一**支持这四项的域（符号排除 / 杠杆与强平
        # 口径 9 键 / 日频目标权重再平衡）；段间编排不支持（续跑快照是 PfCrypto，与 A 股 Pf 不通用）。
        supports_exclude_symbols=True,
        supports_leverage_keys=True,
        supports_weight_rebalance=True,
        supports_account_loop=False,
        manage_ref="managed_crypto:run_manage_crypto",
        lake="crypto",                        # 装配读 ducklake_crypto（输入并发写探测用）
        note="crypto.kline 快照；恒等双视图（adj_factor=1.0）；资金费/杠杆/清算；双向目标方向协议",
    ),
    # ---------------- 期货（独立域：trading_day 夜盘归次日 / 规格表 / 可做空） ----------------
    "fut": DomainSpec(
        key="fut",
        detect=is_fut_spec,
        materialize=materialize_bars_fut,
        freq_of=fut_freq,
        market="fut",
        annual_days=244,                      # main.rs:1462 metrics_with_days(..., 244.0)
        day_offset_s=15 * 3600,               # ⚠️ 抄录入既有取值；期货决策一律带时刻 ⇒ 不生效
        require_full_time=True,               # 收市时刻随品种/日夜盘变 ⇒ 无固定 offset，纯日期 fail-closed
        reject_code_key="symbol",             # main.rs:1500+ 的 rejects_json（FutReject.symbol）
        allow_short=True,
        costs_model="fut",
        costs_hint=('pl["fees"] 是 **A 股**成本覆盖；加密域用 pl["taker_rate"]/["maker_rate"]/'
                    '["slippage"] + pl["exit_fill"]，期货域用**规格表**'
                    '（`--specs`：乘数/tick/保证金率/三档手续费）—— 三套成本模型刻意独立，不通用'),
        default_sell_fill=None,
        default_fill_mode="next_open",        # 无收盘集合竞价
        ind_snapshot=False,
        ca_events=None,
        trial_entry_by_note=False,            # ⚠️ 既有行为就是 buy 分支（见字段注释）
        supports_defer_max=False,             # A 股专属旗标（期货无涨跌停/停牌推迟概念）
        anchor_pl_keys=("fut_anchor", "crypto_anchor"),   # 既有写法认两个键
        # 能力守卫（DEF-20261026-11）：期货**四项都不支持**（无符号排除 / 无杠杆档位 /
        # 无日频再平衡 / 无段间编排 —— 续跑快照是 PfFut，与 A 股 Pf 不通用）。
        supports_exclude_symbols=False,
        supports_leverage_keys=False,
        supports_weight_rebalance=False,
        supports_account_loop=False,
        manage_ref="managed_fut:run_manage_fut",
        lake="fut",                           # 装配读 ducklake_fut（输入并发写探测用）
        note="ducklake_fut；bars 带 trading_day + in_universe + 独立 specs.parquet；整手/保证金/三档手续费/换月",
    ),
    # ---------------- ETF（ETF 事实层；**不是第三个市场** —— 走 A 股引擎与 A 股 manage） ----------------
    "etf": DomainSpec(
        key="etf",
        detect=is_etf_spec,
        materialize=materialize_bars_etf,
        freq_of=None,
        market="ashare",                      # 关键：ETF 复用 A 股引擎/ctx/manage，列契约与 lake2 逐列相同
        annual_days=244,
        day_offset_s=15 * 3600,
        require_full_time=False,
        reject_code_key="ts_code",            # 与 A 股同一引擎 ⇒ 同一 rejects 契约
        allow_short=False,
        costs_model="ashare",                 # A 股成本四件套对 ETF 同样适用
        costs_hint="",
        # 🔴 DEF-20261110-58（2026-11-11）：ETF **依法免印花税** —— 只免卖出环节的
        # 证券交易印花税（0.05%），佣金/滑点与 A 股同口径照收。此前 ETF 复用 A 股成本
        # 模型且无豁免 ⇒ 每笔卖出多扣 `gross × 0.0005`。
        default_fees={"stamp_tax": 0.0},
        default_sell_fill="close",
        default_fill_mode=None,
        ind_snapshot=True,                    # 走 materialize_ind_lake（fin_sql = etf_ind.sql）
        ca_events=FACT_ROOT / "etf" / "etf_ca.parquet",   # 未挂时 8 只组合 10.7 年少算约 130pct
        trial_entry_by_note=False,
        # 能力守卫（DEF-20261026-11）：ETF 与 A 股同源（同一引擎/manage）⇒ 同样**支持**
        # 段间编排；排除/杠杆/再平衡三项与 A 股一样不支持。
        supports_exclude_symbols=False,
        supports_leverage_keys=False,
        supports_weight_rebalance=False,
        supports_account_loop=True,
        manage_ref="managed:run_manage",
        lake=None,                            # ETF 走事实层 parquet（D:\A-data\fact\etf，旧名 parquet_v2/etf），无 lake 可探
        note="ETF 事实层 fact/etf（旧名 parquet_v2/etf）双视图（CHESHI 迁移 + 腾讯日更）；仅支持 freq=day；逐日成分 in_universe",
    ),
    # ---------------- kline（**已退役的域**：判定保留、入口 fail-fast） ----------------
    "kline": DomainSpec(
        key="kline",
        detect=is_kline_spec,
        materialize=None,
        freq_of=None,
        market="ashare",
        day_offset_s=15 * 3600,
        retired_msg=KLINE_RETIRED_MSG,
        retired_intraday_msg=INTRADAY_KLINE_RETIRED_MSG,
        # 能力守卫（DEF-20261026-11）：退役域四项一律 False —— 判定保留、入口 fail-fast，
        # 走到能力守卫之前的 `retired_msg` 已经拒跑了；这里写死只为"每个域都显式声明"。
        supports_exclude_symbols=False,
        supports_leverage_keys=False,
        supports_weight_rebalance=False,
        supports_account_loop=False,
        note="冻结库 ducklake_bt 已退役（2026-09-29）：判定函数保留，入口一律 bad_args fail-fast",
    ),
}


#: **缺省域键**：显式 parquet 快照路径 / 引擎未回显 market / 无域上下文 ⇒ 一律按该域口径。
#: 为什么不是"第一行"：缺省是**语义选择**（A 股是主域），不是表内顺序的副产物 —— 显式命名。
DEFAULT_DOMAIN_KEY = "ashare"
#: 缺省域声明（同上）—— 调用侧 `DOMAINS[DEFAULT_DOMAIN_KEY]` 或直接用本常量。
DEFAULT_DOMAIN: DomainSpec = DOMAINS[DEFAULT_DOMAIN_KEY]


def resolve_domain(spec: Any) -> DomainSpec | None:
    """`bars` 源 spec → 域声明；**无法判定返回 None**（= 显式 parquet 快照路径，既有行为透传）。

    语义 = **既有 `if/elif` 链的等价物**（`pipeline.py:535/654/710/723/747`）：
    `is_crypto_spec → is_fut_spec → is_etf_spec → is_lake_spec → is_kline_spec`。
    `None` 对应旧链的 `else: bars = str(bars_in)`（显式快照路径，不做任何域装配）。
    退役域（kline）**照常返回声明**，由调用侧 `dom.retired_msg` fail-fast —— 判定与处置分离。
    """
    for _k in DOMAIN_ORDER:
        _d = DOMAINS[_k]
        if _d.detect(spec):
            return _d
    return None


def market_spec(market: Any) -> DomainSpec | None:
    """按 **market 名**（引擎 `--market` 取值 / `run.json.market`）取域声明。

    ⚠️ **判域永远用 `resolve_domain(spec)`**；本函数只服务"按 market 取共享口径"的场景
    （`--defer-max` 是否注入、年化天数兜底、报告分块），输入是已经落定的市场名而非源 spec。
    优先取"域键 == market"的域（ashare/crypto/fut 三者同名），否则取 `DOMAIN_ORDER` 里
    market 匹配的第一个（`ashare` 与 `etf` 同 market；两者在 market 级字段上必须一致，
    由 `tests\test_domains_registry.py` 的 D3 判据钉住）。
    None = **未注册的 market** ⇒ 调用侧按既有缺省行事（不许猜成某个域）。
    """
    m = "" if market is None else str(market)
    if m in DOMAINS:
        return DOMAINS[m]
    for _k in DOMAIN_ORDER:
        if DOMAINS[_k].market == m:
            return DOMAINS[_k]
    return None


def probe_bars_for_domain(bars_arg: str, config_getter) -> str:
    r"""判域用的「生效数据源」（**唯一来源**：命令行 `--bars` > 策略 `CONFIG.bars` > `"lake"`）。

    ## 为什么单独成函数（DEF-20261025-06 ①）

    cli 在**判域之前**要定下"本轮生效数据源"，而策略的 CONFIG 是从策略文件里现读的 ——
    读它就可能抛错。原实现是 `except Exception: _eff_bars_for_domain = "lake"`，
    于是**策略自身的校验错被吞掉**：

    ```
    策略 CONFIG.universe = ["crypto:…,牛来USDT"]      # 库内现存的非 ASCII 合约
      → loader 本会点名「非法符号 ['牛来USDT']」
      → 但探针把它吞了，改判数据源 = "lake"（域=ashare）
      → 下游的加密旗标守卫报
        「['--taker-rate'] 只对加密域（--market crypto）生效；…（域=ashare）」
      → 排查方向被带到 --market/--taker-rate，真实原因（universe 里的那个符号）一个字没提
    ```

    ⇒ 现口径：`BadArgs`（= 策略**自己**的输入错，rc=2 就是这个）**一律上抛**；
    其余异常仍回落 `"lake"`（探测失败不该让整条命令换一种死法 —— 既有兜底不变）。

    `config_getter`：**无参可调用**，返回策略 CONFIG 的 dict（由调用侧注入，避免 sources
    反向依赖 loader；cli 传 `lambda: loader.load(strategy).config`）。策略文件里的
    `CONFIG["bars"]` 缺失/空串 ⇒ `"lake"`（与缺省域声明同源，见 `DEFAULT_DOMAIN.spec_default`）。
    """
    b = (bars_arg or "").strip()
    if b:
        return b                       # 显式 --bars 优先，且**不读**策略文件（少一次 import 副作用）
    try:
        return str((config_getter() or {}).get("bars") or "lake")
    except BadArgs:
        # 🔴 DEF-20261025-06：策略自身的校验错（非法 universe 符号 / CONFIG 语法 …）不许吞。
        raise
    except Exception:                  # noqa: BLE001 —— 探测失败回落缺省源（既有行为）
        return "lake"


def crypto_flags_domain_error(bars_spec: str, market: str | None,
                              flags: "list[str]") -> str | None:
    r"""加密专属旗标 + 非加密域 ⇒ **指向真因**的错误文案（`None` = 没问题）。

    修前（DEF-20261025-06 §2）只有一句话：「{flags} 只对加密域（--market crypto）生效；
    本轮生效数据源是 'lake'（域=ashare）」。当策略 `CONFIG.market="crypto"` 而 `bars`
    落到缺省 `lake` 时，这句话把用户推向 `--market`/`--taker-rate` —— **而真正要改的是
    `--bars` / `CONFIG.bars`**（本次出单现场就为此多花两轮）。所以按 `market` 分叉：

    - `market == "crypto"`（策略自认加密）⇒ 「**数据源配错**」+ 明确「与 universe 的标的无关」；
    - 否则 ⇒ 原口径（确实不是加密策略，旗标用错地方）。

    ⚠️ 判域仍用 `bars`（**单一来源** `resolve_domain`）；本函数只决定**文案**，不改判域结果，
    也不做任何"标的合法性"校验 —— 中文命名在加密域是**正常现象**（老板 2026-10-25 口径），
    按字符集判非法会把库内真实合约误杀（见 `tests\test_universe_crypto_symbols.py`）。
    """
    dom = resolve_domain(bars_spec)
    if getattr(dom, "key", None) == "crypto":
        return None
    _k = str((dom.key if dom is not None else "") or "未注册")
    if str(market or "").strip().lower() == "crypto":
        return (f"{list(flags)} 只对**加密域**生效；策略 CONFIG.market='crypto'（它自认是加密策略），"
                f"但本轮生效数据源 {bars_spec!r} 解析成 {_k!r} ⇒ **数据源配错**："
                f"传 `--bars crypto:<周期>`（或让策略 CONFIG.bars 与之保持一致）后重跑。"
                f"⚠️ 与 universe 里的标的名**无关**（不要从这里找原因）。")
    return (f"{list(flags)} 只对加密域（--market crypto）生效；本轮生效数据源是 {bars_spec!r}"
            f"（域={_k}） ⇒ 传了也不会被读（拒绝静默忽略）。")


def domain_manage(dom: DomainSpec):
    """按 `manage_ref` 解析 manage 入口（**延迟 import**，见字段注释）。

    `"managed_crypto:run_manage_crypto"` → 该函数对象。解析不到 ⇒ `BadArgs`
    （不是 ImportError/AttributeError）：注册表与模块漂移属**声明层缺陷**，要给可执行的报错。
    """
    if not dom.manage_ref:
        raise BadArgs(f"域 {dom.key!r} 没声明 manage 入口（manage_ref 为空）")
    _mod, _, _fn = dom.manage_ref.partition(":")
    if not _mod or not _fn:
        raise BadArgs(f"域 {dom.key!r} 的 manage_ref 格式非法：{dom.manage_ref!r}"
                      "（须为 '<模块>:<函数>'）")
    import importlib
    try:
        m = importlib.import_module(f".{_mod}", __package__)
    except ImportError as e:                       # pragma: no cover —— 声明层漂移
        raise BadArgs(f"域 {dom.key!r} 的 manage 模块 {_mod!r} 不存在：{e}") from None
    fn = getattr(m, _fn, None)
    if fn is None:                                 # pragma: no cover —— 声明层漂移
        raise BadArgs(f"域 {dom.key!r} 的 manage 函数 {_mod}.{_fn} 不存在")
    return fn
