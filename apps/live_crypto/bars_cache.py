# -*- coding: utf-8 -*-
r"""bars_cache.py —— 实盘 5m **bars 滚动缓存**（缺陷单 **DEF-20261027-14** 的正修）。

## 0. 一句话：把"历史深度"从"单次请求上限"里解耦

`magic.py` 原先的策略窗口 = **每轮从币安拉的 `limit` 根 klines**。而策略的两条 4h 腿要：

| 需求（策略文件 `crypto_magic_r1_b.py`） | 需要根数（5m） | 币安 klines 单次上限 | 结论 |
|:--|--:|--:|:--|
| `bars_warmup_bars=600` / 恐慌腿 `bb_w=120` | 600 / 120 | 1500 | 够 |
| 布林 `band_w=20`（20 个 4h 桶） | 960 | 1500 | 够 |
| **`ma50b`（50 个 4h 桶）** | **2400** | 1500 | ❌ 结构性不足 |
| **`amt60b`（60 个 4h 桶）** | **2880** | 1500 | ❌ 结构性不足 |

币安对 `/fapi/v1/klines` 的**单次** `limit` 硬上限是 **1500**（= 31 个 4h 桶）⇒ 无论把
`ADATA_CRYPTO_MAGIC_LIMIT` 调成多少都凑不到 60 桶。实测后果（缺陷单 §1）：
999 根 ⇒ 21 桶 ⇒ `amt60b` 中位偏 **21.1%**、`c4 > ma50b` 方向翻转 **19.5%**、
布林下轨段的 **1152~1200 根持仓**（4~5 天）一旦滑出窗口 `signal` 就**整段变 0**
（建不起仓 / 提前平仓），布林上轨另有 1/13 段因桶内帧被截断整段消失。

⇒ **修法**：每轮 klines 只当**增量**落盘，策略窗口从**本地缓存**读：

```
每轮 limit=1500 根 ──merge──> <state>/magic_work/bars_cache.parquet ──read_window──> targets_from_bars()
                                      ↑ 滚动保留 21 天 = 6048 根/只 = 126 个 4h 桶
                                      └ 冷启动 seed()：startTime 分页（1500/页）补齐
```

**为什么 126 桶就够了**：60 桶是硬需求，21 天给 **126 桶（2.1 倍余量）**；
多出来的余量不是浪费 —— 策略里 `up_t` / `dn_trig_t` / `dn_back_t` 都是
`UNBOUNDED PRECEDING` 的**状态量**（一次触发后一直持有直到价格回到 `ma4`），
窗口越长越接近回测的长窗口语义（21 天 ≈ 下轨段实测最长 4.2 天的 5 倍）。

## 1. 落盘位置与列口径（契约）

* 文件：`<state>/magic_work/bars_cache.parquet`，`state = ADATA_STATE_DIR`（与 `magic.py::_state()`
  **同源**；不写死盘符/绝对路径 —— 容器里是 `/srv/adata/state/crypto`，本机是 `_state\加密`）；
* 列：`ts_code,time,open,high,low,close,vol,amount` —— **与 `magic.klines_to_frame` 完全一致**：
  `time` 是 bar 的 **openTime（UTC naive）**，`amount` 是币安 `quoteAssetVolume`（第 8 列）。
  本模块**不另写一份转换**：`seed()` 反过来调 `magic.klines_to_frame`，列口径单一来源；
* 去重键 `(ts_code,time)`，**新覆盖旧**（`keep="last"`）；
* 滚动保留 **21 天（逐标的各自 21 天）**；
* 写盘 = **临时文件 + `os.replace`**（原子；`.agents/docs/已知陷阱.md` 第 8 条：绝不文本模式截断式写）。

## 2. fail-closed（这是本模块最重要的一条）

缓存**缺失 / 损坏 / 读不出 / 覆盖不足 60 桶** ⇒ 抛 `BarsCacheError`，
由 `magic.run_round()` 决定"**本轮不交易**"。**绝不**静默退化成"用当轮短窗算目标"
—— 那把 DEF-20261027-14 的错目标重新装回去，还是**看不见**的那种。

`stats()` 是唯一的例外：它是**观测**接口（`selfcheck` C9 用），**永不抛**，
坏了一律 `ok=False` + `detail` 写清原因（判红，不是崩）。

## 3. 接口契约（Lead 侧 `selfcheck` C9 按这个形状写，别改）

```python
stats(cache_path) -> {
    # ── 契约 6 键（CONTRACT_KEYS，只许加不许改名/删）──
    "ok": bool,                  # 覆盖达标（判据见下）且 lag_bars <= 2
    "symbols": int,
    "buckets_4h_median": float,  # 完整 4h 桶数的中位数（跨标的；非桶判据下恒 0）
    "buckets_4h_min": float,     # 最差标的的完整 4h 桶数（同上）
    "lag_bars": int,             # 水位落后当前最后一根已收盘 bar 几根（0 = 新鲜）
    "detail": str,
    # ── 诊断扩展键（2026-10-28 P2.5 加；C9 不依赖，但部署/排障要看）──
    "criterion": str,            # 本次用的判据（"完整 4h 桶 ≥ 60" / "bar 数 ≥ N"）
    "need_bars": int, "bars_min": int, "interval": str, "need_source": str,
    # 仅传入 symbols 白名单时（DEF-20261116-04）：
    "symbols_requested": int, "n_symbols_absent": int, "symbols_absent": list[str],
}
```

**判据按周期走**（`window_need()` 是唯一来源，2026-10-28 P2.5）：

* `bucket_4h=True`（存量 magic / `layer_event`，5m 序列聚合 4h 桶）⇒
  **`buckets_4h_min >= MIN_BUCKETS_4H(60)`** —— 今天生产那条口径，逐位不变；
* 其它周期 ⇒ **每条标的的 bar 根数 `>= min_bars`**（缺省 = 10 天历史：4h⇒60 / 1d⇒10 / 1h⇒240，
  策略可用 `CONFIG["live"]["warmup_bars"]` 声明更大需求）。

两种情况都还要 `0 <= lag_bars <= MAX_LAG_BARS(2)`。无数据时 `lag_bars` 取 `MAX_LAG_BARS + 1`。
`lag_bars` 的"根"按**本周期**算（原先写死 5m ⇒ 4h 缓存的滞后被放大 48 倍、恒判红）。

## 4. 冷启动（`seed`）

`seed(client, symbols, days=21)` 只用**缓存里缺的区间**发请求（首部缺口 + 尾部缺口两段），
按 `startTime + endTime + limit=1500` 逐页**前进**（下一页从上一页最大 openTime + 5m 开始）。
请求一律走 `binance_um.UmClient._request`（复用代理纪律 / 令牌桶 / 墙钟预算 / 重试 / 封禁退避），
**本模块不碰 HTTP**。冷启动 40 只 × 21 天 ≈ **200 次请求**，一次性。

轮内自愈：`magic.run_round()` 发现覆盖不足时会调 `seed(..., time_limit_s=45)`，
**每轮只花 45 秒**、每 5 只落一次盘 ⇒ 冷启动分几轮自动补齐，期间引擎 fail-closed 不交易
（`magic_rounds.jsonl` 的 `cache.ok=false` 留痕）。也可以手工一次补齐：
`%PY% -m apps.live_crypto.bars_cache seed --env live`。

## 5. 与 `--limit` 的关系（行为变化要说清）

`--limit` / `ADATA_CRYPTO_MAGIC_LIMIT` **语义不变**（每轮增量拉多少根），但它**不再是**
策略窗口大小 —— 窗口来自缓存。反过来：`limit` 越接近 1500，缓存越不容易出现空洞。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

# ────────────────────────────── 常量（口径一处定义） ──────────────────────────────

BAR_MS = 300_000                     # 5m（**缺省周期**，保持向后兼容）
#: 支持的全部周期（2026-10-28 扩：老板批准实盘支持 1h/4h/1d —— 研究前沿就在这些档上）。
#: 键名与币安 `/fapi/v1/klines` 的 `interval` 参数一致，`fetch_bars` 直接透传。
INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
}
BARS_PER_DAY = 86_400_000 // BAR_MS  # 288（**5m 口径的常量**；按周期算请用 `bars_per_day(bar_ms)`）
BARS_PER_4H = 4 * 60 * 60 * 1000 // BAR_MS   # 48（同上：5m 口径）
MS_PER_4H = 4 * 60 * 60 * 1000
MS_PER_DAY = 86_400_000
DEFAULT_KEEP_DAYS = 21               # 6048 根/只 = 126 个 4h 桶（≥60，余量 2.1 倍）
#: 保留天数可被环境变量覆盖（缺省 21 天 = Lead 定的口径）。⚠️ 放大只会把"窗口头部的状态暖机区"
#: 往前挪，**消不掉**它 —— 任何有限窗口的头部状态都是冷的（见模块头 §0 与对拍报告）。
KEEP_DAYS = int(os.environ.get("ADATA_BARS_CACHE_DAYS") or DEFAULT_KEEP_DAYS)
MIN_BUCKETS_4H = 60                  # 策略 `amt60b` 的硬需求（`ma50b` 要 50）
#: 🆕 2026-11-05（K 线换源，REQ-20261105-25）：**4h 重采样行数**的硬需求。
#:
#: 为什么需要它：magic 引擎把 15m bar **精确重采样成 4h**（策略 SQL 里的 `b4` CTE，
#: `time_bucket(INTERVAL '4 hours', time)` + `row_number() … AS rn`）⇒ 策略里最强的历史需求
#: 写的是 **4h 行号**，不是 15m 根数。`crypto_magic_r5.py` 的 sh 腿硬门槛
#: `rn >= 2400`（同腿还有 `atr_base` 720 根、`ma_t` 300 根，2400 是最大者）。
#: ⇒ 15m 缓存至少要装下 2400 根 4h = 2400 × 16 = **38,400 根 15m**（= 400 天）。
#: 旧口径（`MIN_BARS_DEFAULT_MS` = 10 天 = 960 根 15m）算出的 4h 行数只有 600 根
#: ⇒ 门槛永远不成立 ⇒ **sh 腿静默关闭**、而所有闸门全绿（正是"换源后目标又对不上"的形态）。
#: 🔴 这个数**绑在策略正本上**：`tests/test_bars_source_mainnet.py::P4` 会扫活跃策略文件的
#: `rn >= N` 门槛，策略侧一旦要求更多就判红（常数不许悄悄落后于策略）。
MIN_4H_ROWS = 2400
#: 非"4h 桶"判据下的**缺省历史深度** = 60 个 4h 桶 = 10 天（跨周期统一：5m⇒2880 根 / 4h⇒60 根 / 1d⇒10 根）。
#: 为什么用"时间深度"而不是"根数固定"：策略的 SQL 状态量（`amt60b`/`ma50b`）是按**时长**定义的，
#: 换成 4h 原生序列后 60 个 4h 桶就是 60 根；要求"2880 根"反而等于把 4h 策略钉死在 10 天×48 倍的错误量级上。
MIN_BARS_DEFAULT_MS = MIN_BUCKETS_4H * MS_PER_4H
MAX_LAG_BARS = 2                     # 水位最多落后几根（C9 判据）
CACHE_REQUIRED = ("ts_code", "time", "open", "high", "low", "close", "vol", "amount")
#: 可选列：**存在就保留、缺了不报错**（老缓存没有这些列）。
#: 🔴 2026-12-07（剔除预演实测抓到）：`_norm` 原本 `df.loc[:, CACHE_COLUMNS]` 把列**裁死**，
#: 于是策略要的 `taker_buy_quote` 一进缓存就被丢掉 ⇒ `taker_buy_ratio` 全 NaN ⇒
#: `_attach_metrics_for_round` 覆盖率 0% ⇒ 整轮 `FUNDING_UNAVAILABLE`（看起来像"策略跑不起来"）。
CACHE_OPTIONAL = ("taker_buy_quote",)
CACHE_COLUMNS = CACHE_REQUIRED + CACHE_OPTIONAL
PAGE_LIMIT_MAX = 1500                # 币安 klines 单次上限（与 intraday.fetch_bars 同口径）
KLINE_WEIGHT = 2                     # klines `limit > 100` 的 IP weight（同 intraday 注释口径）
DEFAULT_SEED_TIME_LIMIT_S = 45.0     # 轮内自愈种子的时间上限（不拖垮本轮 300s 预算）
DEFAULT_MAGIC_STRATEGY_REL = "apps/strategy/examples/crypto/magic/crypto_magic_r1_b.py"   # CLI seed 缺省读写哪只池子
CONTRACT_KEYS = ("ok", "symbols", "buckets_4h_median", "buckets_4h_min", "lag_bars", "detail")

try:                                  # GBK 控制台下不炸（项目铁律 14）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                     # pragma: no cover
    pass


class BarsCacheError(RuntimeError):
    """缓存不可用（缺失 / 损坏 / 列不符 / 覆盖不足）—— **fail-closed**。

    调用方（`magic.run_round`）见到它必须"本轮不计算不下单"，
    **不许**退化成"用当轮短窗算目标"（那正是 DEF-20261027-14 的原始错误）。
    """


# ────────────────────────────── 窗口需求（跨周期单一来源） ──────────────────────────────

def bars_per_day(bar_ms: int) -> int:
    """一天有几根 bar（按周期算；5m ⇒ 288，与老的 `BARS_PER_DAY` 同值）。"""
    return max(1, MS_PER_DAY // int(bar_ms or BAR_MS))


def window_need(interval: str = "5m", *, warmup_bars: int | None = None,
               bucket_4h: bool | None = None, min_4h_rows: int | None = None) -> dict:
    """**策略窗口需求** —— 全模块唯一来源：要多少根、用哪条判据判"够不够"。

    两条判据（二选一，不再混着用）：

    | 判据 | 适用 | 判什么 |
    |:--|:--|:--|
    | `bucket_4h=True` | 存量 magic / `layer_event`（**5m 序列聚合 4h 桶**） | **完整 4h 桶 ≥ 60**（今天生产那条口径，逐位不变） |
    | `bucket_4h=False` | 其它一切周期（1m…1d） | **bar 数 ≥ `min_bars`**（每条标的分开算，缺一只就报） |

    `min_bars` 缺省 = `MIN_BARS_DEFAULT_MS / bar_ms`（10 天历史：5m⇒2880 / 4h⇒60 / 1d⇒10），
    策略可用 `CONFIG["live"]["warmup_bars"]` **声明更大**的需求（更小不会自动生效 —— 见下）。

    🔴 **为什么"更小"要显式且记录来源**：窗口不足 ⇒ 策略照常出目标、只是口径与回测不同，
    C1~C7 全绿也抓不到（DEF-20261027-14 就是这么漏的）。所以缺省取保守值，
    策略要缩短必须自己声明 `live.warmup_bars` 并在这里留下 `source="declared"` 的痕迹。
    """
    iv = str(interval or "5m").strip() or "5m"
    if iv not in INTERVAL_MS:
        raise ValueError(f"周期 {iv!r} 不在支持列表 {sorted(INTERVAL_MS)}")
    bms = INTERVAL_MS[iv]
    # 桶判据只在"4h 能被该周期整除"时有意义（5m/15m/30m/1h/2h/4h）；1d 之类退回根数判据。
    # 缺省（`bucket_4h=None`）**只有 5m 走桶判据** —— 那正是存量生产口径；其它周期走根数判据
    # （两者在"10 天深度"上等价，但根数判据不额外要求"每个 4h 桶必须完整"，对非聚合策略才是对的语义）。
    can_bucket = bms <= MS_PER_4H and (MS_PER_4H % bms == 0)
    use_bucket = bool((iv == "5m") if bucket_4h is None else (bucket_4h and can_bucket))
    per_bucket = (MS_PER_4H // bms) if can_bucket else 0
    # 4h 重采样行数下限（2026-11-05，`MIN_4H_ROWS`）：只在**根数判据**那一支生效 ——
    # 桶判据（5m `layer_event` 存量口径）逐位不变，别顺手改它。
    floor_rows = int(min_4h_rows or 0)
    floor_bars = (int(math.ceil(floor_rows * MS_PER_4H / bms))
                  if (floor_rows > 0 and can_bucket) else 0)
    if use_bucket:
        min_bars, source = MIN_BUCKETS_4H * per_bucket, "bucket4h"
    else:
        default = int(math.ceil(MIN_BARS_DEFAULT_MS / bms))
        declared = int(warmup_bars or 0)
        min_bars, source = (declared, "declared") if declared > 0 else (default, "default")
        if floor_bars > min_bars:                        # 4h 行数门槛更高 ⇒ 以它为准
            min_bars, source = floor_bars, "4h_rows"
    return {"interval": iv, "bar_ms": bms, "bucket_4h": use_bucket,
            "min_buckets": MIN_BUCKETS_4H if use_bucket else 0,
            "bars_per_bucket": per_bucket, "min_bars": int(min_bars), "source": source,
            "min_4h_rows": floor_rows, "min_bars_4h_floor": int(floor_bars),
            "criterion": (f"完整 4h 桶 ≥ {MIN_BUCKETS_4H}" if use_bucket
                          else f"bar 数 ≥ {int(min_bars)}")}


def _need_from(need: dict | None, *, interval: str, bar_ms: int | None,
               warmup_bars: int | None, bucket_4h: bool | None,
               min_bars: int | None = None, min_4h_rows: int | None = None) -> dict:
    """把调用方给的 `need` / 散参数收敛成**一个** `window_need()` 结果（参数优先级：need > 散参数）。"""
    if need:
        return dict(need)
    out = window_need(interval, warmup_bars=warmup_bars, bucket_4h=bucket_4h,
                      min_4h_rows=min_4h_rows)
    if bar_ms:                                           # 只允许覆盖 bar_ms（老调用点的兼容姿势）
        out["bar_ms"] = int(bar_ms)
    if min_bars is not None:                             # 老参数 `min_buckets` 的等价换算由调用方负责
        out["min_bars"] = int(min_bars)
    return out


def warmup_with_hold(warmup_bars: int | None, params: dict | None) -> int:
    """把策略自报的 `live.warmup_bars` 补上**持仓可见余量**，返回实盘应取的最小根数。

    🔴 2026-11-19 实测（AKEUSDT）：策略里的 `rn >= min_bars` 是**窗口相对**判据。窗口只给
    `min_bars` 根时，最新一根的 rn 才刚等于 min_bars；下一根到来、最老一根被挤掉后，
    事件 bar 的 rn 就掉到 min_bars 以下 ⇒ 整段 span 从决策表消失 ⇒ 已开仓位被"凭空平掉"
    （实测 11-18 08:00 开空、11-18 20:00 目标变 0）。窗口多留 `hold_bars + 2` 根后，
    事件从出生到满 hold 都留在 `rn >= min_bars` 区间内。

    只对声明了 `min_bars` 的策略生效（其它策略的窗口语义由 `warmup_bars` 自己决定）。
    """
    base = int(warmup_bars or 0)
    prm = params or {}
    try:
        min_bars = int(prm.get("min_bars") or 0)
        hold = int(prm.get("hold_bars") or 0)
    except (TypeError, ValueError):
        return base
    if min_bars <= 0:
        return base
    return max(base, min_bars + hold + 2)


def need_for_live(interval: str = "5m", *, warmup_bars: int | None = None,
                  bucket_4h: bool | None = None,
                  min_4h_rows: int = MIN_4H_ROWS) -> dict:
    """**实盘生产口径的窗口需求** = `window_need()` + 4h 重采样行数下限（`MIN_4H_ROWS`）。

    🔴 为什么实盘要单独一层（2026-11-05，K 线换源）：magic 引擎喂给策略的明明是 15m bars，
       但策略先把它们重采样成 4h 再按 **4h 行号**写门槛（`rn >= 2400`）。只看"15m 根数"
       会把 10 天当成"够"，实际 4h 只有 600 行 ⇒ 腿静默关闭。所有**实盘侧**判据
       （引擎 `run_round` / 部署 G1·G4 / preflight P6 / selfcheck C9）必须走这同一处，
       否则"引擎拒跑"与"闸门判绿"会互相矛盾。

    纯研究/回测路径不要用它（那边窗口由回测自己按 `bars_warmup_bars` 决定）。
    """
    return window_need(interval, warmup_bars=warmup_bars, bucket_4h=bucket_4h,
                       min_4h_rows=min_4h_rows)


# ────────────────────────── 缓存**数据源**标记（2026-11-05 换源） ──────────────────────────
#
# 为什么必须有（这是换源最容易出事的一处）：`bars_cache_15m.parquet` 是**滚动**缓存，
# 换源前里面装的是 **testnet** K 线（成交额单侧虚高 6.6×~1243×，价格也差），而 `merge()`
# 是"新覆盖旧" —— 换源后第一轮只覆盖最近 1500 根，**更老的那几万根还是 testnet 的**
# ⇒ 策略在"混合序列"上算 qv20 / ma / 布林带 ⇒ 目标与回测照样对不上，而且任何日志都看不出来。
# 处置：缓存文件旁挂一份 `<缓存名>.source.json`，写清它装的是哪个市场的 bars；
# `read_window(source=…)` 发现标记不同/缺失 ⇒ **fail-closed 拒跑**（宁可这一轮不交易）。

#: 数据源标记文件名后缀（与 parquet 同目录）
SOURCE_META_SUFFIX = ".source.json"


def source_meta_path(path: Any) -> Path:
    """缓存文件 → 它的数据源标记文件路径（`bars_cache_15m.parquet` → `…parquet.source.json`）。"""
    return Path(str(path) + SOURCE_META_SUFFIX)


def read_source(path: Any) -> dict:
    """读数据源标记；**读不到/坏了 ⇒ `{}`**（不抛 —— 判它合不合规是 `check_source` 的事）。"""
    try:
        obj = json.loads(source_meta_path(path).read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_source(path: Any, source: str, *, interval: str | None = None, **extra: Any) -> None:
    """写数据源标记（原子；坏不了缓存本体）。"""
    p = source_meta_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    obj = {"source": str(source), "interval": (str(interval) if interval else None),
           "written_ms": int(time.time() * 1000), "schema": 1, **extra}
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def check_source(path: Any, source: str) -> dict:
    """**断言缓存装的就是 `source` 的 bars**；不同 / 无标记 ⇒ `BarsCacheError`（fail-closed）。

    * 标记一致 ⇒ 返回标记；
    * 标记是别的市场（换源后的第一轮就是这种）⇒ 拒绝 —— 混源序列会静默改变信号；
    * **没有标记**（换源前写的老缓存）⇒ 也拒绝：拿不到证据就不能假设它同源
      （部署动作里必须"移走老缓存 + 用新源 seed 一遍"，见交付的部署清单）。
    """
    src = str(source or "").strip()
    if not src:
        raise BarsCacheError("check_source 需要显式 source（拒绝用空值绕过同源检查）")
    tag = read_source(path)
    got = str(tag.get("source") or "").strip()
    if got == src:
        return tag
    if not got:
        raise BarsCacheError(
            f"bars 缓存没有数据源标记：{source_meta_path(path)}"
            f"（当前要 {src!r} 的 bars）⇒ 拒绝出窗（无法证明缓存与取数源同源；"
            f"请先移走老缓存并用新源重新 seed）")
    raise BarsCacheError(
        f"bars 缓存的数据源是 {got!r}，而本轮取数源是 {src!r} ⇒ 拒绝出窗"
        f"（混源序列会让信号静默偏离回测；请重新用 {src!r} seed 一遍）")


# ────────────────────────────── 路径 / 时间小工具 ──────────────────────────────

def _state_dir() -> Path:
    """与 `magic.py::_state()` **同源**：`ADATA_STATE_DIR` → `LIVE_DATA` → 当前目录。

    刻意不写死盘符/绝对路径（判据 = 门禁「跨盘一致性」；容器里 state 是 `/srv/adata/state/crypto`）。
    """
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


def cache_path(state_dir: Any = None, interval: str = "5m") -> Path:
    """缓存文件路径：**5m 用原名 `bars_cache.parquet`**，其它周期 `bars_cache_<iv>.parquet`。

    ⚠️ 5m 必须保持原名：生产那份 21 天缓存已经在跑，改名等于让它冷启动一轮
    （fail-closed 期间不交易）—— 纯成本、零收益。
    """
    st = Path(state_dir) if state_dir else _state_dir()
    name = "bars_cache.parquet" if interval == "5m" else f"bars_cache_{interval}.parquet"
    return st / "magic_work" / name


def last_closed_open_ms(now_ms: int | None = None, bar_ms: int = BAR_MS) -> int:
    """**最后一根已收盘** bar 的 `openTime`（毫秒）；`bar_ms` 缺省 5m（向后兼容）。

    口径与 `magic.klines_to_frame` 的 `close_time ≤ now` 一致：正在走的那根不算。
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    step = int(bar_ms) if bar_ms else BAR_MS
    return (now // step) * step - step


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _to_ms(times: Any) -> Any:
    """`datetime64[任意单位]` → int64 **毫秒**。

    ⚠️ **别假设 ns**：pandas 3.x 的默认 datetime64 单位是 **us**（本机实测 3.0.6），
    `astype("int64")` 得到的是微秒 ⇒ 除 1e6 会差 1000 倍。统一显式转 `datetime64[ms]`。
    """
    return times.astype("datetime64[ms]").astype("int64")


def _empty() -> Any:
    """空缓存帧（**dtype 先摆正**，否则 `time` 是 object，后面所有时间运算都会炸）。"""
    import pandas as pd                                  # noqa: PLC0415

    return pd.DataFrame({
        "ts_code": pd.Series(dtype="object"),
        "time": pd.Series(dtype="datetime64[ms]"),
        "open": pd.Series(dtype="float64"),
        "high": pd.Series(dtype="float64"),
        "low": pd.Series(dtype="float64"),
        "close": pd.Series(dtype="float64"),
        "vol": pd.Series(dtype="float64"),
        "amount": pd.Series(dtype="float64"),
        # 可选列也先摆正 dtype：缺列时上层拿到的应是 NaN 列而不是 KeyError
        "taker_buy_quote": pd.Series(dtype="float64"),
    })


def _norm(df: Any, *, where: str, bar_ms: int = BAR_MS) -> Any:
    """校验 + 规范化：列必须齐、`time` 统一成 **UTC naive datetime64[ms]**、其余转 float。"""
    import pandas as pd                                  # noqa: PLC0415

    if df is None:
        return _empty()
    if len(df) == 0:
        return _empty()
    missing = [c for c in CACHE_REQUIRED if c not in df.columns]
    if missing:
        raise BarsCacheError(f"{where} 缺列 {missing}（要求 {list(CACHE_REQUIRED)}）")
    out = df.loc[:, [c for c in CACHE_COLUMNS if c in df.columns]].copy()
    try:
        t = pd.to_datetime(out["time"])
        if getattr(t.dt, "tz", None) is not None:        # tz-aware ⇒ 归到 UTC 再去掉时区
            t = t.dt.tz_convert("UTC").dt.tz_localize(None)
        out["time"] = t.astype("datetime64[ms]")
    except Exception as e:                               # noqa: BLE001
        raise BarsCacheError(f"{where} 的 time 列无法解析成时间戳：{type(e).__name__}: {e}") from None
    for c in ("open", "high", "low", "close", "vol", "amount"):
        try:
            out[c] = pd.to_numeric(out[c], errors="raise").astype("float64")
        except Exception as e:                           # noqa: BLE001
            raise BarsCacheError(f"{where} 的 {c} 列不是数值：{type(e).__name__}: {e}") from None
    t_ms = _to_ms(out["time"])
    bad = int((~t_ms.mod(int(bar_ms)).eq(0)).sum())
    if bad:                                              # 5m 栅格对不齐 ⇒ 说明喂错了数据
        raise BarsCacheError(f"{where} 有 {bad} 根 time 不落在 {int(bar_ms)}ms 栅格上")
    out["ts_code"] = out["ts_code"].astype("object")
    return out.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)


def _write_atomic(df: Any, path: Path) -> None:
    """临时文件 + `os.replace`（原子）。中途崩了也不会留下半截 parquet 冒充完整文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if tmp.exists():                                 # 正常路径下已经 replace 掉了
            try:
                tmp.unlink()
            except OSError:                              # pragma: no cover
                pass


# ────────────────────────────── 读 / 写 ──────────────────────────────

def load(path: Any = None, *, bar_ms: int = BAR_MS) -> Any:
    """读缓存 → DataFrame（`path` 省略 ⇒ 默认位置）。**读不出 ⇒ `BarsCacheError`**。"""
    p = Path(path) if path else cache_path()
    if not p.exists():
        raise BarsCacheError(f"bars 缓存不存在：{p}（先跑 seed 或等一轮 merge）")
    try:
        import pandas as pd                              # noqa: PLC0415

        df = pd.read_parquet(p)
    except Exception as e:                               # noqa: BLE001
        raise BarsCacheError(
            f"bars 缓存读不出（文件损坏？）：{p} — {type(e).__name__}: {str(e)[:200]}") from None
    df = _norm(df, where=f"缓存文件 {p.name}", bar_ms=bar_ms)
    return df.drop_duplicates(subset=["ts_code", "time"], keep="last").reset_index(drop=True)


def diff_against(new_df: Any, *, path: Any = None, symbols: Sequence[str] | None = None,
                 tol: float = 1e-9) -> dict:
    """本轮行情 vs **缓存里的同键旧值**：数出不一致的行（2026-10-28 新增）。

    必须在 `merge()` **之前**调用 —— merge 是"新覆盖旧"，比完就一样了，比不出东西。

    返回 `{ok, n_cmp, n_over_tol, max_rel, worst}`：
    * `ok=False` ⇒ 缓存不存在（冷启动首轮），这条判据不适用；
    * `max_rel` = 收盘价最大相对差；`worst` = 前 3 个不一致样例。

    ⚠️ 阈值由**调用方**按自己的口径判（`magic` 用 1% 判红、1e-3 判"精度漂移"）：
    本函数只如实数数，不替调用方定"多少算坏"。
    """
    import pandas as pd                                            # noqa: PLC0415

    p = Path(path) if path is not None else None
    if p is None or not p.exists():
        return {"ok": False, "n_cmp": 0, "n_over_tol": 0, "max_rel": 0.0, "worst": [],
                "detail": "缓存不存在（冷启动首轮）"}
    try:
        old = pd.read_parquet(p)
    except Exception as e:                                         # noqa: BLE001
        return {"ok": False, "n_cmp": 0, "n_over_tol": 0, "max_rel": 0.0, "worst": [],
                "detail": f"读缓存失败：{type(e).__name__}"}
    cols = ["ts_code", "time", "open", "high", "low", "close"]
    if any(c not in old.columns for c in cols) or any(c not in new_df.columns for c in cols):
        return {"ok": False, "n_cmp": 0, "n_over_tol": 0, "max_rel": 0.0, "worst": [],
                "detail": "列不全，跳过对拍"}
    a = new_df.loc[:, cols].copy()
    b = old.loc[:, cols].copy()
    if symbols:
        keep = set(symbols)
        a = a[a["ts_code"].isin(keep)]
        b = b[b["ts_code"].isin(keep)]
    m = a.merge(b, on=["ts_code", "time"], suffixes=("_new", "_old"), how="inner")
    if m.empty:
        return {"ok": True, "n_cmp": 0, "n_over_tol": 0, "max_rel": 0.0, "worst": [],
                "detail": "无重叠键"}
    rel = (m["close_new"] - m["close_old"]).abs() / m["close_old"].abs().clip(lower=1e-12)
    over = rel > tol
    worst = []
    if over.any():
        idx = rel[over].sort_values(ascending=False).head(3).index
        for i in idx:
            r = m.loc[i]
            worst.append({"sym": r["ts_code"], "t": str(r["time"]),
                          "new": float(r["close_new"]), "old": float(r["close_old"]),
                          "rel": round(float(rel.loc[i]), 6)})
    return {"ok": True, "n_cmp": int(len(m)), "n_over_tol": int(over.sum()),
            "max_rel": round(float(rel.max()), 8), "worst": worst,
            "detail": f"重叠 {len(m)} 行｜超阈 {int(over.sum())}｜最大相对差 {float(rel.max()):.2e}"}


def merge(new_df: Any, *, path: Any = None, state_dir: Any = None,
          symbols: Sequence[str] | None = None,
          keep_days: int = KEEP_DAYS, now_ms: int | None = None,
          interval: str = "5m", bar_ms: int | None = None,
          need: dict | None = None, warmup_bars: int | None = None,
          bucket_4h: bool | None = None, source: str | None = None,
          exhausted: Sequence[str] | None = None) -> dict:
    """把本轮 klines 合进缓存并落盘；返回**统计字典**（含 `ok`）。

    * `(ts_code,time)` 去重、**新覆盖旧**；
    * 滚动保留 `keep_days` 天（**逐标的各自**保留最近 N 天 —— 不用全局水位，
      免得一只标的滞后就把别的标的的历史一起裁掉）；
      `need` 要的历史比 `keep_days` 长时**自动放大保留窗口**（否则"要 210 根日线、只留 21 根"
      这种自相矛盾的配置会永远判红，且看起来像数据问题）；
    * `symbols` 给了 ⇒ 顺手把**已不在池子里**的标的清掉（标的换掉/退市时不会
      留下一条永远滞后的旧数据把 `lag_bars` 拖红）；
    * `source` 给了 ⇒ ① 缓存里若标着**别的数据源**（换源场景），老行**整份丢弃**
      （不丢 = 新旧混源，信号静默偏离回测，见 `check_source`）；② 落盘后写标记。
    """
    import pandas as pd                                  # noqa: PLC0415

    nd = _need_from(need, interval=interval, bar_ms=bar_ms,
                    warmup_bars=warmup_bars, bucket_4h=bucket_4h)
    bms = int(nd["bar_ms"])
    p = Path(path) if path else cache_path(state_dir, nd["interval"])
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    # 🔴 `bar_ms=bms` 必须传（2026-11-04 实测事故）：`_norm` 的缺省是 **5m**，
    #    不传就等于"按 5m 栅格校验增量" ⇒ 5m 行可以合法写进 15m 缓存，
    #    而 `load()/read_window()` 用 15m 栅格读 ⇒ 从此**永久 fail-closed**
    #    （`CacheError: 有 N 根 time 不落在 900000ms 栅格上`，且 rc=0 + skipped，看起来正常）。
    #    触发路径：seed() 用错周期拉数据（见 magic.run_round 的 `interval=` 修复）。
    add = _norm(new_df, where="merge(new_df)", bar_ms=bms)
    # 🔴 2026-12-07（剔除预演实测抓到）：**必须 +1 天余量**。
    #    2400 根 × 4h = 400 天整 ⇒ `ceil(400)` 取 400 天，而裁剪是
    #    `t_ms >= newest - keep_days*86400000`（两端都含边界）⇒ 恰好只剩 **2399 根**，
    #    比 `need_bars` 少 1 根 ⇒ `read_window` 永远判"不达标"，整轮 `BARS_UNAVAILABLE`。
    #    实测：AIA 用 lake 补到 2667 根后，跑一轮 merge 被裁成 2399 根、下一轮即拒跑。
    keep_days = max(int(keep_days),
                    int(math.ceil(int(nd["min_bars"]) * bms / MS_PER_DAY)) + 1)

    old = load(p, bar_ms=bms) if p.exists() else _empty()
    dropped_foreign = 0
    if source:
        tag = read_source(p)
        got = str(tag.get("source") or "").strip()
        # 🔴 标记**不同**或**缺失**都算异源（2026-11-05）：缺标记的老缓存正是"换源前写的 testnet 缓存"，
        #    若只覆盖最近 1500 根就给它盖个"live"的戳 ⇒ 新旧混源、而且从此看起来合规。
        #    宁可这一轮把老行整份丢掉（⇒ 覆盖不足 ⇒ fail-closed，等 seed 补满），也不许混着算信号。
        if got != str(source):
            dropped_foreign = int(len(old))
            old = _empty()
    df = pd.concat([old, add], ignore_index=True) if len(add) else old
    if len(df) == 0:                                     # 空 + 空 ⇒ 不建文件
        return _stats_of(df, now_ms=now, need=nd, path=p, exhausted=exhausted)
    # ① 去重（新覆盖旧）：concat 顺序 = 旧在前、新在后 ⇒ keep="last" 取新
    df = df.drop_duplicates(subset=["ts_code", "time"], keep="last")
    # ② 标的裁剪（可选）
    if symbols:
        keep = {str(s) for s in symbols}
        df = df[df["ts_code"].isin(keep)]
        if len(df) == 0:                                 # pragma: no cover - 换池子瞬间
            return _stats_of(df, now_ms=now, need=nd, path=p, exhausted=exhausted)
    # ③ 滚动裁剪：逐标的保留各自最近 keep_days 天
    t_ms = _to_ms(df["time"])
    newest = t_ms.groupby(df["ts_code"]).transform("max")
    df = df[t_ms >= (newest - int(keep_days) * MS_PER_DAY)]
    df = df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)

    # 🔴 2026-12-07 提速（零风险优先项）：**内容没变就不重写整个 parquet**。
    #    每轮 REST 都会把最近 1500 根原样拉回来（绝大多数是重复行），旧实现无条件
    #    `_write_atomic(df, p)` ⇒ 每轮白写 22.5 万行（实测 0.447s）。
    #    判据：行数相同 **且** 全表内容指纹相同（`hash_pandas_object` 取 sha256，实测 ~0.06s）
    #    ⇒ 跳过写盘；否则照旧重写。两条路径对同一输入产出的文件内容一致（见
    #    `工作区\档2_提速3_20261207\证据_05_merge跳过.txt` 的 sha256 对拍）。
    if dropped_foreign == 0 and len(df) == len(old) and len(old):
        try:
            import hashlib                                      # noqa: PLC0415
            import pandas as _pd_cmp                            # noqa: PLC0415

            def _fp(x):
                h = _pd_cmp.util.hash_pandas_object(x, index=False).to_numpy("uint64")
                return hashlib.sha256(h.tobytes()).hexdigest()

            if _fp(df) == _fp(old.reset_index(drop=True)):
                return _stats_of(df, now_ms=now, need=nd, path=p, exhausted=exhausted)
        except Exception:                                       # noqa: BLE001 —— 比不了就老实写
            pass

    _write_atomic(df, p)
    if source:
        _write_source(p, str(source), interval=str(nd["interval"]),
                      rows=int(len(df)), dropped_foreign_rows=int(dropped_foreign))
    return _stats_of(df, now_ms=now, need=nd, path=p, exhausted=exhausted)


# ────────────────────────────── 统计 / 覆盖判据 ──────────────────────────────

def _bucket_counts(df: Any, *, bar_ms: int = BAR_MS) -> Any:
    """逐标的统计 **完整 4h 桶**数（桶内恰好 `4h/bar_ms` 根）。

    「完整」才算 —— 策略里 `t4_end >= t4 + 235 分钟` 才允许用本桶信号
    （`crypto_magic_r1_b.py` 的 `{bend}`），桶内帧被截断的桶**不能**当作可用桶。
    4h 对齐口径与策略 SQL 的 `time_bucket(INTERVAL '4 hours', time)` 一致（epoch 对齐）。

    `bar_ms`（2026-10-28 P2.5）：桶内应有的根数**按周期算**（5m⇒48、15m⇒16、1h⇒4、4h⇒1）。
    原先写死 48 ⇒ 任何非 5m 序列的桶数恒为 0（"4h 策略能加载但永远判窗口不足"）。
    """
    import pandas as pd                                  # noqa: PLC0415

    if df is None or len(df) == 0:
        return pd.Series(dtype="int64")
    per = max(1, MS_PER_4H // int(bar_ms or BAR_MS))
    grp = df.assign(_b=df["time"].dt.floor("4h")).groupby(["ts_code", "_b"])["time"].nunique()
    return (grp == per).groupby(level=0).sum().astype("int64")


def _coverage(df: Any, need: dict) -> Any:
    """逐标的"覆盖量"：桶判据 ⇒ **完整 4h 桶数**；根数判据 ⇒ **bar 根数**。"""
    if df is None or len(df) == 0:
        import pandas as pd                              # noqa: PLC0415

        return pd.Series(dtype="int64")
    if need.get("bucket_4h"):
        return _bucket_counts(df, bar_ms=int(need["bar_ms"]))
    return df.groupby("ts_code")["time"].nunique().astype("int64")


def _need_n(need: dict) -> int:
    """`need` 里**当前判据**的阈值（桶数 or 根数）。"""
    return int(need["min_buckets"] if need.get("bucket_4h") else need["min_bars"])


def _exhausted_ok(df: Any, *, need: dict, need_n: int, exhausted: Any) -> set[str]:
    """「源侧穷尽的晚上架标的」= 允许按**自其首根到窗口末端连续**验收的集合。

    判据（三条同时成立才算，不认"暂时没补上"）：
      1. 标的在 `exhausted`（`bars_exhausted.json`：seed 真的去补过、源侧返回 0 行）；
      2. 根数 < `need_n`，且**首根晚于所需窗口起点 + 1 根**（上架太晚，不是窗口内缺段）；
      3. 自首根到窗口末尾**连续**（根数 ≥ 该跨度应有的 bar 数，且末根不落后超过 1 根）。

    这类标的 2026-12-27 实测：`RAVEUSDT` 2025-12-14 上架 ⇒ 2268 根 < MIN_4H_ROWS=2400，
    无论怎么补都补不出 2400 —— 旧逻辑只能把它们**整个剔出窗口**（universe 与回测不一致）；
    现在改为**照常进窗口**、覆盖按物理可得的历史验收。⚠️ 未标 exhausted 的短标的不在此列
    （照旧判红，要 seed 去补）。
    """
    import pandas as pd                                       # noqa: PLC0415

    ex = {str(s) for s in (exhausted or ())}
    if not ex or df is None or len(df) == 0:
        return set()
    bms = int(need["bar_ms"])
    tt = pd.to_datetime(df["time"])
    end_ms = int(tt.max().value // 10 ** 6)
    g = tt.groupby(df["ts_code"].astype(str))
    first = g.min()
    last = g.max()
    counts = g.size()
    need_start = end_ms - (int(need_n) - 1) * bms
    ok: set[str] = set()
    for s in ex:
        if s not in counts.index:
            continue
        n = int(counts.loc[s])
        if n >= int(need_n):
            continue
        f = int(first.loc[s].value // 10 ** 6)
        l = int(last.loc[s].value // 10 ** 6)
        if f <= need_start + bms:            # 首根在窗口内 ⇒ 是缺段（不是上架晚）
            continue
        expected = int((end_ms - f) // bms) + 1
        if n >= expected and l >= end_ms - bms:
            ok.add(s)
    return ok


def verify(df: Any, symbols: Sequence[str] | None = None, *,
           min_buckets: int | None = None, bar_ms: int | None = None,
           bucket_4h: bool | None = None, need: dict | None = None,
           interval: str = "5m", warmup_bars: int | None = None,
           exhausted: Sequence[str] | None = None) -> dict:
    """逐标的覆盖检查 → `{"missing","counts","buckets","min","need","criterion"}`（**不抛**）。

    `min_buckets` 是**老参数**（等价于 `need["min_buckets"]`）—— 留着只为不打断老调用点；
    新代码请直接传 `need=bars_cache.window_need(...)`。

    `exhausted`（2026-12-27）：源侧穷尽的上架晚标的；`_exhausted_ok()` 判为「自首根起连续」
    的，不计入 missing（仍计入 `counts`/`min` 原值，不改口径）。
    """
    nd = _need_from(need, interval=interval, bar_ms=bar_ms, warmup_bars=warmup_bars,
                    bucket_4h=bucket_4h)
    if min_buckets is not None:
        nd["min_buckets"] = int(min_buckets)
        nd["min_bars"] = int(min_buckets) * max(1, int(nd.get("bars_per_bucket") or 1))
        nd["criterion"] = (f"完整 4h 桶 ≥ {int(min_buckets)}" if nd.get("bucket_4h")
                           else nd["criterion"])
    syms = [str(s) for s in (symbols if symbols is not None else
                             (sorted(set(df["ts_code"])) if df is not None and len(df) else []))]
    cnt = _coverage(df, nd)
    need_n = _need_n(nd)
    b = {s: int(cnt.get(s, 0)) for s in syms}
    _ex_ok = (set() if nd.get("bucket_4h")
              else _exhausted_ok(df, need=nd, need_n=need_n, exhausted=exhausted))
    missing = [s for s, n in b.items() if n < need_n and s not in _ex_ok]
    return {"missing": missing, "counts": b, "buckets": b,      # `buckets` 老名字保留
            "min": int(min(b.values())) if b else 0, "need": need_n,
            "criterion": str(nd["criterion"]), "need_info": nd,
            "exhausted_short_ok": sorted(_ex_ok)}


def _stats_of(df: Any, *, now_ms: int, need: dict, path: Any = None,
              symbols: Sequence[str] | None = None,
              exhausted: Sequence[str] | None = None) -> dict:
    """统计字典（`merge` 的返回值 / `stats()` 的内核）。无数据 ⇒ 也返回完整形状。

    `ok` = 覆盖达标（判据见 `window_need()`）**且** 水位落后 ≤ `MAX_LAG_BARS`。
    `buckets_4h_*` 在**非桶判据**下恒为 0 —— 它字面意思就是"5m 聚合出的完整 4h 桶"，
    4h 原生序列本来就没有这种桶；此时看 `bars_min` / `need_bars` / `criterion`。

    `symbols`（DEF-20261116-04）：**可选白名单**。None = 旧语义（缓存里有什么就判什么）；
    给了 ⇒ 只判这些标的，且请求里**缺失**的标的会让 `ok=False`（`n_symbols_absent` /
    `symbols_absent` 留痕），不再被旧缓存残留的标的拖成永久不达标。
    """
    bms = int(need["bar_ms"])
    res: dict[str, Any] = {"ok": False, "symbols": 0, "rows": int(len(df) if df is not None else 0),
                           "bars_median": 0, "bars_min": 0,
                           "buckets_4h_median": 0.0, "buckets_4h_min": 0.0,
                           "rows_4h_min": 0,
                           "lag_bars": MAX_LAG_BARS + 1,
                           "interval": str(need["interval"]), "criterion": str(need["criterion"]),
                           "need_bars": int(need["min_bars"]), "need_source": need["source"],
                           "min_4h_rows": int(need.get("min_4h_rows") or 0),
                           "detail": ""}
    if path is not None:
        res["path"] = str(path)
        tag = read_source(path)
        if tag.get("source"):
            res["source"] = str(tag["source"])
    # DEF-20261116-04：白名单模式下先把「请求了什么」写进形状，空缓存/坏缓存也能看出
    # 是"一只都没补到"还是"缓存里根本没有这些标的"。
    _syms = [str(s) for s in dict.fromkeys(symbols)] if symbols is not None else None
    if _syms is not None:
        res["symbols_requested"] = len(_syms)
        res["n_symbols_absent"] = 0
        res["symbols_absent"] = []
    if df is None or len(df) == 0:
        if _syms is not None:
            res["n_symbols_absent"] = len(_syms)
            res["symbols_absent"] = _syms[:10]
            res["detail"] = f"请求的 {len(_syms)} 只标的都不在缓存里"
        else:
            res["detail"] = "缓存为空（无任何 bar）"
        return res

    cnt = _coverage(df, need)
    bars = df.groupby("ts_code")["time"].nunique()
    last_ms = _to_ms(df.groupby("ts_code")["time"].max())
    expect = last_closed_open_ms(now_ms, bar_ms=bms)
    lag = ((expect - last_ms) // bms).astype("int64")
    need_n = _need_n(need)

    res["symbols"] = int(len(bars))
    res["bars_median"] = int(bars.median())
    res["bars_min"] = int(bars.min())
    # 「4h 行数」= 每只标的有多少个**不同的** 4h 桶（完整与否都算）——
    # 这正是策略 `b4` 重采样后 `row_number()` 能到的最大行号（2026-11-05 换源加）。
    if bms <= MS_PER_4H and MS_PER_4H % bms == 0:
        _b4 = df.assign(_b=df["time"].dt.floor("4h")).groupby("ts_code")["_b"].nunique()
        res["rows_4h_min"] = int(_b4.min()) if len(_b4) else 0
    if need.get("bucket_4h"):
        res["buckets_4h_median"] = round(float(cnt.median()) if len(cnt) else 0.0, 2)
        res["buckets_4h_min"] = round(float(cnt.min()) if len(cnt) else 0.0, 2)
    # 水位：取**最差**标的（一只滞后就得报，不许用中位数掩盖）
    res["lag_bars"] = int(lag.max())
    stale = sorted(str(s) for s in lag[lag > MAX_LAG_BARS].index)
    short_all = sorted(str(s) for s in cnt[cnt < need_n].index)
    _ex_ok = (set() if need.get("bucket_4h")
              else _exhausted_ok(df, need=need, need_n=need_n, exhausted=exhausted))
    short = [s for s in short_all if s not in _ex_ok]
    res["exhausted_short_ok"] = sorted(_ex_ok)
    res["stale_symbols"] = stale[:10]
    res["short_symbols"] = short[:10]
    if _syms is not None:
        _present = {str(s) for s in bars.index}
        _absent = [s for s in _syms if s not in _present]
        res["n_symbols_absent"] = len(_absent)
        res["symbols_absent"] = _absent[:10]

    ok_b = bool(len(cnt)) and not short
    ok_l = 0 <= int(res["lag_bars"]) <= MAX_LAG_BARS
    ok_a = not (int(res.get("n_symbols_absent") or 0) > 0)
    res["ok"] = bool(ok_b and ok_l and ok_a)
    bits: list[str] = []
    if not len(cnt):
        bits.append(f"覆盖为空（判据：{res['criterion']}）")
    elif not ok_b:
        bits.append(f"{res['criterion']} 不达标：最小 {int(cnt.min())} < {need_n}"
                    f"（{len(short)} 只，如 {short[:3]}）")
    if not ok_l:
        bits.append(f"水位落后 {res['lag_bars']} 根 > {MAX_LAG_BARS}"
                    f"（{len(stale)} 只，如 {stale[:3]}）")
    if not ok_a:
        bits.append(f"请求标的缺 {res['n_symbols_absent']} 只"
                    f"（如 {res['symbols_absent'][:3]}）")
    cover = (f"完整 4h 桶 min {int(cnt.min())}/中位 {res['buckets_4h_median']:g}"
             if need.get("bucket_4h") else
             f"bar 根数 min {int(cnt.min())}/{need_n}（{bms // 1000}s 周期）")
    _ex_note = (f"；源侧穷尽的上架晚标的 {len(_ex_ok)} 只按自首根起连续覆盖验收："
                f"{sorted(_ex_ok)[:3]}" if _ex_ok else "")
    res["detail"] = ("；".join(bits) if bits else
                     f"{res['symbols']} 只 · {cover} · 水位落后 {res['lag_bars']} 根"
                     + _ex_note)
    if bits and _ex_note:
        res["detail"] += _ex_note
    return res


def stats(path: Any = None, *, state_dir: Any = None, now_ms: int | None = None,
          min_buckets: int | None = None, interval: str = "5m",
          bar_ms: int | None = None, need: dict | None = None,
          warmup_bars: int | None = None, bucket_4h: bool | None = None,
          symbols: Sequence[str] | None = None,
          exhausted: Sequence[str] | None = None) -> dict:
    """**观测接口**（`selfcheck` C9）—— 形状见模块头 §3，**永不抛**。

    `ok` = 当前判据达标 **且** `lag_bars ≤ 2`；坏缓存/缺文件 ⇒ `ok=False` + `detail`。
    返回里**包含**契约 6 键（`CONTRACT_KEYS`）**外加**诊断键（`criterion` / `need_bars` /
    `bars_min` / `interval`）—— 只加不改，C9 只读它需要的那些。

    `symbols`（DEF-20261116-04）：可选白名单。None = 旧语义（判缓存里全部标的）；
    传了 ⇒ 先按白名单过滤再判，请求里缺失的标的会让 `ok=False`（`symbols_absent` 留痕）。
    实盘 seed 只补 `spec` 内标的，旧缓存残留的标的必须被排除，否则 `ok` 永远 False。
    """
    nd = _need_from(need, interval=interval, bar_ms=bar_ms, warmup_bars=warmup_bars,
                    bucket_4h=bucket_4h)
    if min_buckets is not None:
        nd["min_buckets"] = int(min_buckets)
        nd["min_bars"] = int(min_buckets) * max(1, int(nd.get("bars_per_bucket") or 1))
        nd["criterion"] = (f"完整 4h 桶 ≥ {int(min_buckets)}" if nd.get("bucket_4h")
                           else nd["criterion"])
    p = Path(path) if path else cache_path(state_dir, nd["interval"])
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    _syms = [str(s) for s in dict.fromkeys(symbols)] if symbols is not None else None
    _sym_keys = ({"symbols_requested": len(_syms), "n_symbols_absent": len(_syms),
                  "symbols_absent": _syms[:10]} if _syms is not None else {})
    try:
        df = load(p, bar_ms=int(nd["bar_ms"]))
    except BarsCacheError as e:
        out = {"ok": False, "symbols": 0, "buckets_4h_median": 0.0, "buckets_4h_min": 0.0,
               "lag_bars": MAX_LAG_BARS + 1, "detail": str(e)[:400]}
        return {**out, "criterion": nd["criterion"], "need_bars": int(nd["min_bars"]),
                "bars_min": 0, "interval": nd["interval"], **_sym_keys}
    except Exception as e:                               # noqa: BLE001  观测接口不许崩
        out = {"ok": False, "symbols": 0, "buckets_4h_median": 0.0, "buckets_4h_min": 0.0,
               "lag_bars": MAX_LAG_BARS + 1,
               "detail": f"统计失败：{type(e).__name__}: {str(e)[:300]}"}
        return {**out, "criterion": nd["criterion"], "need_bars": int(nd["min_bars"]),
                "bars_min": 0, "interval": nd["interval"], **_sym_keys}
    if _syms is not None:
        df = df[df["ts_code"].astype(str).isin(_syms)]
    return _stats_of(df, now_ms=now, need=nd, path=p, symbols=_syms,
                     exhausted=exhausted)


def exhausted_path(state_dir: Any) -> Path:
    """「源侧穷尽」标记文件（`<state>/bars_exhausted.json`）。

    ## 为什么需要它（2026-12-07）

    静态缓存上，「上架太晚」与「缓存被截断」**长得一模一样**（都是首根晚于所需窗口起点）。
    只按首根判 ⇒ 把一只"被砍掉前 1200 根、可以补齐"的标的也当成"物理不可达"跳过，
    那就是**用跳过掩盖真缺数据**（本任务的判据 ③ 明确禁止）。

    所以"可跳过"必须带**源侧证据**：`seed()` 真的去补过它的头段、而源返回 **0 行**
    ⇒ 记进本文件；只有"短 + 有穷尽标记"才允许跳过。缓存被截断的标的下次 seed 能补上，
    就不会有标记 ⇒ 仍然判红。
    """
    return Path(state_dir) / "bars_exhausted.json"


def load_exhausted(state_dir: Any) -> dict:
    """读穷尽标记 `{symbol: {checked_ms, end_ms}}`；坏文件 ⇒ 空（不静默放行：没标记就不跳过）。"""
    p = exhausted_path(state_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:                                          # noqa: BLE001
        return {}


def save_exhausted(state_dir: Any, marks: dict) -> None:
    """原子写穷尽标记（只加不改：已标记的不删，除非源后来真的给出行 —— 由 seed 收工后摘除）。"""
    p = exhausted_path(state_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(marks, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def classify_short(path: Any = None, symbols: Sequence[str] | None = None, *, need: dict,
                   state_dir: Any = None, interval: str | None = None,
                   now_ms: int | None = None, exhausted: Sequence[str] | None = None) -> dict:
    """把"根数不足"分成**可补齐**与**物理不可达**两类（2026-12-07，跳过粒度）。

    ## 为什么要这个区分

    `read_window()` 的覆盖判据是"每只标的都要 ≥ need.min_bars"。可有些标的的**交易所历史
    本身就不够长**（上架太晚 / 合约历史被重置）：实测 `RAVEUSDT 2146`、`BEATUSDT 2338`
    对 2400 的要求永远补不上 —— 于是**2 只挡住 94 只**，整轮 `BARS_UNAVAILABLE`，
    而策略本来完全可以只在其余标的上出目标。

    ## 判据（只认物理事实，不认"暂时没补上"）

    | 形态 | 判据 | 处置 |
    |:--|:--|:--|
    | `EMPTY` | 缓存里没有该标的 | **不跳过**（冷启动，正常补） |
    | `HOLE` | 首根 ≤ 要求起点 + 1 根容差，但根数不足 | **不跳过**（中间有洞，可补齐） |
    | `RANGE_TOO_SHORT` | 首根**晚于**要求起点 | **跳过**（交易所/库里就没有那段，补不出来） |

    ⚠️ 关键：`RANGE_TOO_SHORT` 只描述"**可用历史起点晚于所需窗口起点**"这个物理事实；
    它**不**因为"这轮 seed 没跑完"而产生 —— 没跑完的标的首根仍然在窗口内，落在 `HOLE`。

    返回 `{"kinds": {sym: kind}, "short": [...], "skipped": [...], "need_start_ms": int}`。
    """
    import pandas as pd                                        # noqa: PLC0415

    nd = _need_from(need, interval=interval or "5m", bar_ms=None,
                    warmup_bars=None, bucket_4h=None)
    bms = int(nd["bar_ms"])
    p = Path(path) if path else cache_path(state_dir, nd["interval"])
    syms = [str(s).strip() for s in (symbols or []) if str(s).strip()]
    _exh = {str(s) for s in (exhausted or ())}
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    end_ms = last_closed_open_ms(now, bar_ms=bms)
    need_start_ms = int(end_ms) - (int(nd["min_bars"]) - 1) * bms
    out: dict[str, Any] = {"kinds": {}, "short": [], "skipped": [],
                           "need_start_ms": need_start_ms, "path": str(p),
                           "exhausted_marked": sorted(set(map(str, exhausted or ())))}
    if not syms:
        return out
    if not p.exists():
        out["kinds"] = {s: "EMPTY" for s in syms}
        out["short"] = list(syms)
        return out
    try:
        df = pd.read_parquet(p, columns=["ts_code", "time"],
                             filters=[("ts_code", "in", sorted(set(syms)))])
        # 受控读（DEF-20261208-04）：只读 `ts_code`/`time` 两列 + 把标的集合下推成
        # parquet 谓词（等价 SQL `WHERE ts_code IN (…)`）——不是无界读。
    except Exception:                                          # noqa: BLE001
        out["kinds"] = {s: "EMPTY" for s in syms}
        out["short"] = list(syms)
        return out
    df = df[df["ts_code"].isin(set(syms))]
    counts = df.groupby("ts_code").size() if len(df) else pd.Series(dtype="int64")
    t = pd.to_datetime(df["time"])
    first = t.groupby(df["ts_code"]).min() if len(df) else pd.Series(dtype="datetime64[ns]")
    last = t.groupby(df["ts_code"]).max() if len(df) else pd.Series(dtype="datetime64[ns]")
    tol = bms                                                     # 容差 1 根
    for s in syms:
        n = int(counts.get(s, 0))
        kinds: dict[str, str] = out["kinds"]
        if n <= 0:
            kinds[s] = "EMPTY"
        elif n >= int(nd["min_bars"]):
            kinds[s] = "OK"
            continue
        else:
            first_ms = int(pd.Timestamp(first[s]).value // 10 ** 6)
            if first_ms <= need_start_ms + tol:
                kinds[s] = "HOLE"                 # 跨度够、中间有洞 ⇒ 可补齐，**不跳过**
            elif s in _exh:
                # 源侧已证明没有更早历史。再看它**是否从首根起连续到窗口末端**：
                # 连续 ⇒ 这是「上架晚」的合法短历史，**照常进窗口**（新口径 2026-12-27）；
                # 有洞 ⇒ 仍是物理不可达的短历史，旧口径跳过（不编造）。
                last_ms = int(pd.Timestamp(last[s]).value // 10 ** 6)
                expected_n = int((end_ms - first_ms) // bms) + 1
                if n >= expected_n and last_ms >= end_ms - bms:
                    kinds[s] = "EXHAUSTED_CONTINUOUS"
                else:
                    kinds[s] = "RANGE_TOO_SHORT"
            else:
                # 首根晚但**没有源侧证据**（可能只是缓存被截断）⇒ 不跳过，照常判红。
                # 这条线就是判据 ③ 的负例：把 2401 根的标的砍到 1200 根，不会因为"首根晚"被放过。
                kinds[s] = "LATE_UNCONFIRMED"
        out["short"].append(s)
        if kinds[s] == "RANGE_TOO_SHORT":
            out["skipped"].append(s)
    return out


def read_window(path: Any = None, *, state_dir: Any = None,
                symbols: Sequence[str] | None = None, now_ms: int | None = None,
                min_buckets: int | None = None, interval: str = "5m",
                bar_ms: int | None = None, need: dict | None = None,
                warmup_bars: int | None = None, bucket_4h: bool | None = None,
                source: str | None = None,
                skip: Sequence[str] | None = None,
                exhausted: Sequence[str] | None = None,
                floor_ms: int | None = None) -> Any:
    """取出喂给 `targets_from_bars()` 的窗口；**覆盖不足 ⇒ `BarsCacheError`**（fail-closed）。

    * 只返回**已收盘** bar；
    * 给了 `symbols` ⇒ 每只都要有：在缓存里查不到 = 覆盖 0 = 报不足（不静默跳过）；
    * 覆盖判据按周期走（`window_need()`）：5m/layer_event ⇒ 完整 4h 桶 ≥ 60（原口径），
      其它周期 ⇒ bar 根数 ≥ `min_bars`；
    * 返回整段缓存（默认 21 天）而不是"刚好够判据"：策略的 `UNBOUNDED PRECEDING`
      状态量（`up_t` / `dn_trig_t`）越长越接近回测长窗口语义。
    * `source` 给了 ⇒ 先断言缓存装的就是这个数据源的 bars（`check_source`），
      不同源/无标记 ⇒ **拒绝出窗**（换源后最危险的是"新数据盖旧数据"的混源窗口）。
    * `floor_ms` 给了（W83 F6，2026-12-29）⇒ **精确裁窗**：只保留 `time >= floor_ms` 的 bar
      再判覆盖/出窗（缓存本身可留 `+2 天` 余量保证起点行存在；喂策略的窗口必须从
      `ADATA_BARS_HISTORY_FROM` 起，否则 `_vol_scale` 的 expanding median 起点比回测早）。
      裁后覆盖不足照旧 fail-closed（不静默放行）。
    """
    # 🔴 2026-12-07：`skip` = **物理上补不出来**的标的（`classify_short` 的 RANGE_TOO_SHORT）。
    #    它们不进覆盖判据、也不进返回窗口 —— 但**不是**从缓存删行、更不是从 universe 删名字：
    #    策略文件与 universe 一个字不动，只是这几只本轮不参与选股（读数里点名）。
    _skip_set = {str(s) for s in (skip or ())}
    if symbols is not None and _skip_set:
        symbols = [str(s) for s in symbols if str(s) not in _skip_set]
    nd = _need_from(need, interval=interval, bar_ms=bar_ms, warmup_bars=warmup_bars,
                    bucket_4h=bucket_4h)
    if min_buckets is not None:
        nd["min_buckets"] = int(min_buckets)
        nd["min_bars"] = int(min_buckets) * max(1, int(nd.get("bars_per_bucket") or 1))
        nd["criterion"] = (f"完整 4h 桶 ≥ {int(min_buckets)}" if nd.get("bucket_4h")
                           else nd["criterion"])
    bms = int(nd["bar_ms"])
    p = Path(path) if path else cache_path(state_dir, nd["interval"])
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if source:
        check_source(p, source)                           # fail-closed：混源窗口一律不喂策略
    df = load(p, bar_ms=bms)
    if symbols is not None:
        keep = [str(s) for s in symbols]
        have = set(df["ts_code"]) if len(df) else set()
        absent = [s for s in keep if s not in have]
        df = df[df["ts_code"].isin(set(keep))] if len(df) else df
        if absent:
            raise BarsCacheError(
                f"缓存里没有这些标的的 bar（{len(absent)} 只：{absent[:5]}）⇒ 覆盖不足，拒绝出窗")
    if len(df) == 0:
        raise BarsCacheError(f"缓存里没有任何可用 bar：{p}")
    # 只留已收盘（防御：缓存理论上已过滤过；这里再兜一层，时钟回拨/脏数据都挡住）
    closed_max = last_closed_open_ms(now, bar_ms=bms)
    t_ms = _to_ms(df["time"])
    df = df[t_ms <= closed_max]
    if len(df) == 0:
        raise BarsCacheError(f"缓存的 bar 全部未收盘（最新 {_iso(int(t_ms.max()))}）⇒ 无法出窗")
    if floor_ms is not None:
        # W83 F6：喂策略的窗口精确裁到 floor（含）；缓存里的更早行不参与覆盖判据/策略计算
        _tm = _to_ms(df["time"])
        df = df[_tm >= int(floor_ms)]
        if len(df) == 0:
            raise BarsCacheError(
                f"裁到 floor_ms={int(floor_ms)} 后窗口为空（缓存最新 {_iso(int(_tm.max()))}）"
                f"⇒ 无法出窗（fail-closed）")
    cov = verify(df, [str(s) for s in symbols] if symbols is not None else None, need=nd,
                 exhausted=exhausted)
    if cov["missing"]:
        raise BarsCacheError(
            f"{cov['criterion']} 不达标：最小 {cov['min']}（需 ≥ {cov['need']}），"
            f"{len(cov['missing'])} 只不达标（{cov['missing'][:5]}）"
            f"⇒ 拒绝出窗（宁可本轮不交易，也不拿短窗算目标）")
    return df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)


# ────────────────────────────── 冷启动 / 尾部补齐 ──────────────────────────────

def _rows_to_dicts(rows: Sequence[Sequence[Any]] | None) -> list[dict]:
    """币安 klines **原始数组** → `intraday.fetch_bars` 的 dict 口径 `{t,o,h,l,c,v,ct,amt}`。

    口径来源 = `apps/live_crypto/intraday.py::fetch_bars`（`amt` = 第 8 列 quoteAssetVolume）。
    产出直接喂 `magic.klines_to_frame`（列口径的**唯一实现**，本模块不再抄一份）。
    """
    out: list[dict] = []
    for r in rows or []:
        try:
            out.append({"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
                        "c": float(r[4]), "v": float(r[5]), "ct": int(r[6]),
                        "amt": (float(r[7]) if len(r) > 7 else 0.0),
                        # 主动买成交额（index 10 = `takerBuyQuote`）—— 与 `intraday.fetch_bars`
                        # 同一口径；缺列给 NaN（0 会被误读成"全是主动卖"）。
                        "tbq": (float(r[10]) if len(r) > 10 else float("nan"))})
        except (IndexError, TypeError, ValueError):
            continue
    return out


def _klines_df(rows_by_sym: dict[str, list[dict]], *, now_ms: int) -> Any:
    """`{sym: [dict]}` → BAR_COLUMNS 帧（**复用 `magic.klines_to_frame`**，避免两处漂移）。"""
    from .magic import klines_to_frame                   # noqa: PLC0415  延迟导入：破循环依赖

    return klines_to_frame(rows_by_sym, now_ms=now_ms)


def _existing_span(old: Any) -> dict[str, tuple[int, int]]:
    """`{sym: (min_ms, max_ms)}`（缓存里已有的区间）。"""
    if old is None or len(old) == 0:
        return {}
    t_ms = _to_ms(old["time"])
    gb = t_ms.groupby(old["ts_code"])
    lo, hi = gb.min(), gb.max()
    return {str(k): (int(lo[k]), int(hi[k])) for k in lo.index}


def _missing_spans(have: tuple[int, int] | None, a: int, b: int,
                   *, step_ms: int = BAR_MS) -> list[tuple[int, int]]:
    """目标区间 `[a,b]` 相对已有区间 `have` 的**缺口**（首部一段 + 尾部一段）。

    `step_ms`（2026-10-28 P2.5）：步长按**周期**走（原先是 5m 常量 ⇒ 非 5m 周期的缺口边界
    会落在错位的时刻上，补出来的首尾各缺/多一根）。
    """
    step = max(1, int(step_ms or BAR_MS))
    if a > b:
        return []
    if have is None:
        return [(a, b)]
    lo, hi = have
    spans: list[tuple[int, int]] = []
    if lo > a:                                           # 首部缺口
        spans.append((a, min(lo - step, b)))
    if hi < b:                                           # 尾部缺口（含停机造成的空洞，连续补）
        spans.append((max(hi + step, a), b))
    return [(x, y) for x, y in spans if x <= y]


def seed_from_lake(symbols: Sequence[str], *, path: Any = None, state_dir: Any = None,
                   interval: str = "4h", need: dict | None = None, days: int | None = None,
                   now_ms: int | None = None, lake: str = "crypto",
                   source: str = "live") -> dict:
    """**lake → cache** 的历史补齐通道（2026-12-07，Stage 5）。

    为什么需要它：有些标的的**交易所历史被重置过**（实测 `AIAUSDT`：交易所 4h 只从
    2026-01-20 起 = 1925 根，而 lake 里从 2025-09-18 起 = 2666 根）——
    对这类标的，`seed()`（走交易所 REST）**永远补不出来**，只能从自己的库里搬。

    边界（🔴 只读 lake、只写 cache）：
      * lake 侧 `lake_attach(..., ro=True)`，**不写 lake、不改事实层**；
      * 只写 `<state>/magic_work/bars_cache_<interval>.parquet`，**不碰任何台账**；
      * `source` 必须与生产 bars 源一致（缺省 `live` = 主网）—— 缓存按来源打标，
        异源行会被 `merge()` 整份丢弃（2026-11-09 踩过：补了 72.96 万根仍判"没行情"）。

    返回 `{rows, per_symbol, range, stats}`；一行都没有 ⇒ `rows=0`（调用方自己判红）。
    """
    import pandas as pd                                        # noqa: PLC0415
    import pyarrow.parquet as pq                               # noqa: PLC0415

    nd = _need_from(need, interval=interval, bar_ms=None, warmup_bars=None, bucket_4h=None)
    bms = int(nd["bar_ms"])
    iv = str(nd["interval"])
    p = Path(path) if path else cache_path(state_dir, iv)
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    end_ms = last_closed_open_ms(now, bar_ms=bms)
    keep_days = int(days) if days else int(math.ceil(int(nd["min_bars"]) * bms / MS_PER_DAY))
    start_ms = int(end_ms) - (int(nd["min_bars"]) - 1) * bms
    syms = [str(s).strip() for s in symbols if str(s).strip()]
    out: dict[str, Any] = {"path": str(p), "interval": iv, "rows": 0, "symbols": len(syms),
                           "lake": lake, "source": source,
                           "range": [_iso(start_ms), _iso(end_ms)], "per_symbol": {}}
    if not syms:
        return out
    _root = Path(__file__).resolve().parents[2]
    if str(_root / "scripts" / "v2") not in sys.path:
        sys.path.insert(0, str(_root / "scripts" / "v2"))
    import duckdb                                              # noqa: PLC0415

    from lakedb import lake_attach                             # noqa: PLC0415

    con = duckdb.connect()
    try:
        lake_attach(con, lake, ro=True, use=False)
        ph = ",".join("?" * len(syms))
        # 🔴 缺省**按 lake 里该标的的全部历史补**（不是只补 400 天窗口）：
        #    只补窗口会让"库里这段恰好缺 1~2 根"的标的永远差一点（实测 AIA 2398 < 2400），
        #    而多补的部分由 `merge(keep_days=...)` 按实际跨度保留，不会污染窗口定义。
        if days:
            start_ms = int(end_ms) - (int(days) * bars_per_day(bms) - 1) * bms
        else:
            _mn = con.execute(
                f"SELECT min(ts) FROM {lake}.kline WHERE freq = ? AND symbol IN ({ph})",
                [iv, *syms]).fetchone()[0]
            if _mn is None:
                return out
            start_ms = int(pd.Timestamp(_mn).value // 10 ** 6)
        keep_days = int(days) if days else int(math.ceil(
            (int(end_ms) - int(start_ms)) / MS_PER_DAY)) + 2
        sql = (f"SELECT symbol AS ts_code, ts AS time, open, high, low, close, "
               f"volume AS vol, quote_volume AS amount, "
               f"taker_buy_quote_volume AS taker_buy_quote FROM {lake}.kline "
               f"WHERE freq = ? AND symbol IN ({ph}) AND ts >= ? AND ts <= ? "
               f"ORDER BY symbol, ts")
        df = con.execute(sql, [iv, *syms,
                               pd.Timestamp(start_ms, unit="ms").to_pydatetime(),
                               pd.Timestamp(end_ms, unit="ms").to_pydatetime()]).df()
    finally:
        con.close()
    if df is None or not len(df):
        return out
    out["range"] = [_iso(start_ms), _iso(end_ms)]
    out["keep_days"] = int(keep_days)
    df["time"] = pd.to_datetime(df["time"])
    out["per_symbol"] = {str(k): int(v) for k, v in
                         df.groupby("ts_code").size().items()}
    out["rows"] = int(len(df))
    merge(df, path=p, keep_days=keep_days, now_ms=now, need=nd, source=source)
    out["stats"] = stats(p, now_ms=now, need=nd, symbols=syms)
    if p.exists():                                             # 只读页脚，不读数据
        out["cache_rows"] = int(pq.ParquetFile(str(p)).metadata.num_rows)
    return out


def seed(client, spec_symbols: Sequence[str], *, path: Any = None, state_dir: Any = None,
         days: int = KEEP_DAYS, now_ms: int | None = None, interval: str = "5m",
         page_limit: int = PAGE_LIMIT_MAX, time_limit_s: float | None = DEFAULT_SEED_TIME_LIMIT_S,
         max_pages_per_symbol: int | None = None, save_every: int = 5,
         progress: bool = False, need: dict | None = None,
         bucket_4h: bool | None = None, warmup_bars: int | None = None,
         source: str | None = None) -> dict:
    """冷启动/尾部补齐：**只补缓存里缺的区间**，按页前进（`startTime`+`endTime`+`limit`）。

    请求**一律**走 `binance_um.UmClient._request`（复用代理/令牌桶/预算/重试/封禁退避）。

    返回 `{"pages","bars","errors","partial","done",...,"stats"}`：
    `partial=True` 表示"因时间上限/预算没补完"，**不是失败** —— 下一轮从缺口继续。

    🔴 周期贯通（2026-10-28 P2.5）：步长 / 起点 / 落盘文件 / 统计口径**全部按 `interval`**。
    原先 flush 里 `merge()` 没传 interval ⇒ 非 5m 周期会把 4h 的 bar **写进 5m 缓存文件**
    （看起来补满了、其实写错了地方，实盘侧永远判窗口不足）。
    """
    nd = _need_from(need, interval=interval, bar_ms=None, warmup_bars=warmup_bars,
                    bucket_4h=bucket_4h)
    bms = int(nd["bar_ms"])
    iv = str(nd["interval"])
    # 保留窗口要能装下"策略需要的根数"（否则补满也永远判不足）
    days = max(int(days), int(math.ceil(int(nd["min_bars"]) * bms / MS_PER_DAY)))
    p = Path(path) if path else cache_path(state_dir, iv)
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    end_ms = last_closed_open_ms(now, bar_ms=bms)
    start_ms = end_ms - (int(days) * bars_per_day(bms) - 1) * bms
    syms = [str(s).strip() for s in spec_symbols if str(s).strip()]
    out: dict[str, Any] = {"path": str(p), "days": int(days), "symbols": len(syms),
                           "interval": iv, "need_bars": int(nd["min_bars"]),
                           "pages": 0, "bars": 0, "errors": {}, "partial": False,
                           "done": [], "range": [_iso(start_ms), _iso(end_ms)],
                           "seconds": 0.0,
                           # 🔴 2026-12-07：「源侧穷尽」= 有缺口但一页都没拉回来（交易所/库里没有
                           #    那段）。只有这类标的才允许被"跳过"，见 `classify_short` 的 docstring。
                           "exhausted": []}
    if not syms:
        out["stats"] = stats(p, state_dir=state_dir, now_ms=now, need=nd)
        return out

    old = load(p, bar_ms=bms) if p.exists() else _empty()
    have = _existing_span(old)
    t0 = time.time()
    buf: dict[str, list[dict]] = {}
    stop = False

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        df = _klines_df(buf, now_ms=now)
        buf = {}
        if len(df):
            merge(df, path=p, keep_days=days, now_ms=now, need=nd, source=source)

    for i, sym in enumerate(syms):
        if stop:
            break
        if time_limit_s is not None and (time.time() - t0) > float(time_limit_s):
            out["partial"] = True
            break
        spans = _missing_spans(have.get(sym), start_ms, end_ms)
        if not spans:
            out["done"].append(sym)
            continue
        _bars_before_sym = int(out["bars"])
        pages_used = 0
        try:
            for a, b in spans:
                cur = a
                while cur <= b:
                    if time_limit_s is not None and (time.time() - t0) > float(time_limit_s):
                        out["partial"] = True
                        stop = True
                        break
                    if max_pages_per_symbol is not None and pages_used >= int(max_pages_per_symbol):
                        out["partial"] = True
                        stop = True
                        break
                    rows = client._request(                       # noqa: SLF001  复用客户端的重试/预算/桶
                        "GET", "/fapi/v1/klines",
                        # 🔴 用 `iv`（= `nd["interval"]`，由 `need` 决定）而**不是**函数参数 `interval`
                        #    （2026-11-04 实测事故）：调用方常常只传 `need=` 而不传 `interval=`
                        #    ⇒ 缺省 `"5m"` 会让 15m 策略拉回 5m 数据、写进 15m 缓存
                        #    ⇒ 之后 `load(bar_ms=900000)` 永久 fail-closed（rc=0+skipped，静默）。
                        #    步长/起点/落盘路径/统计口径本来就已经全走 `nd`，只有这一处漏了。
                        [("symbol", sym), ("interval", iv),
                         ("startTime", int(cur)), ("endTime", int(b)),
                         ("limit", int(page_limit))],
                        signed=False, weight=KLINE_WEIGHT)
                    pages_used += 1
                    out["pages"] += 1
                    bars = _rows_to_dicts(rows)
                    if not bars:
                        break
                    buf.setdefault(sym, []).extend(bars)
                    out["bars"] += len(bars)
                    last_t = max(int(x["t"]) for x in bars)
                    if last_t < cur:                      # 防御：不前进就停（免得空转）
                        break
                    # 🔴 步进必须按**本周期**的 bar 宽度（`bms`），不能写死 5m 的 `BAR_MS`：
                    #    15m 序列按 5m 步进会**重叠**重取（每页重复 2/3 数据、白烧令牌桶），
                    #    且 `len(bars) < page_limit` 的终止判据会被重叠数据带偏。
                    cur = last_t + bms
                    if len(bars) < int(page_limit):
                        break
                if stop:
                    break
        except Exception as e:                            # noqa: BLE001
            name = type(e).__name__
            out["errors"][sym] = f"{name}: {str(e)[:160]}"
            if "Budget" in name:                          # 本轮预算耗尽 ⇒ 收手（下轮续）
                out["partial"] = True
                stop = True
            continue
        else:
            out["done"].append(sym)
        if int(out["bars"]) == _bars_before_sym:
            # 🔴 2026-12-07：「有缺口、但一页都没拉回来」⇒ 源侧真的没有这段
            #    （上架太晚 / 合约历史被重置）。只有这种标的允许被跳过（见 classify_short）。
            out["exhausted"].append(sym)
        if progress:
            print(f"  [seed] {i + 1}/{len(syms)} {sym} pages={pages_used} "
                  f"total_bars={out['bars']}", file=sys.stderr)
        if save_every and (len(out["done"]) % int(save_every) == 0):
            flush()                                       # 分段落盘：崩了也不丢已经拿到的

    flush()
    out["seconds"] = round(time.time() - t0, 1)
    out["seek_left"] = max(0, len(syms) - len(out["done"]) - len(out["errors"]))
    out["stats"] = stats(p, state_dir=state_dir, now_ms=now, need=nd)
    return out


# ────────────────────────────── CLI（人机双接口里的"人"那一半） ──────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="live_crypto.bars_cache",
        description="magic 引擎的 bars 滚动缓存（DEF-20261027-14）：stats / seed")
    ap.add_argument("cmd", choices=["stats", "seed", "path"])
    ap.add_argument("--state", default=None, help="state 目录（缺省 = ADATA_STATE_DIR）")
    ap.add_argument("--interval", default="5m", help="周期（1m/5m/…/4h/1d；缺省 5m）")
    ap.add_argument("--days", type=int, default=KEEP_DAYS, help="seed 补多少天")
    ap.add_argument("--env", default=None,
                    help="取数环境 testnet | live（缺省 = `ADATA_BARS_ENV`，即 live=主网）")
    ap.add_argument("--symbols", default="", help="逗号分隔；缺省从策略文件读 universe")
    ap.add_argument("--strategy", default=None, help="策略文件（缺省 = 当前生产的 magic 策略）")
    ap.add_argument("--time-limit", type=float, default=None, help="seed 墙钟上限秒（缺省不限）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    # 🔴 观测也走**实盘口径**（2026-11-05 换源）：否则 `stats` 报"够"、引擎判"不够"（4h 行数下限）。
    nd = need_for_live(a.interval)
    p = cache_path(a.state, a.interval)
    if a.cmd == "path":
        print(str(p))
        return 0
    if a.cmd == "stats":
        st = stats(p, interval=a.interval, need=nd)
        if a.json:
            print(json.dumps(st, ensure_ascii=False))
        else:
            print(f"缓存 {p}（周期 {st.get('interval')}｜判据 {st.get('criterion')}）")
            print(f"  ok={st['ok']} 标的={st['symbols']} 完整4h桶 中位={st['buckets_4h_median']:g}"
                  f" 最小={st['buckets_4h_min']:g}｜bar 最小={st.get('bars_min')}"
                  f"（需 {st.get('need_bars')}）｜水位落后={st['lag_bars']} 根")
            print(f"  {st['detail']}")
        return 0 if st["ok"] else 1

    # ── seed ──
    from .binance_um import UmClient                      # noqa: PLC0415
    from .intraday import load_spec, make_bucket          # noqa: PLC0415
    from .magic import _root as _magic_root                # noqa: PLC0415  根推导只留一份

    if a.symbols:
        syms = [s.strip() for s in a.symbols.split(",") if s.strip()]
        strat = a.strategy
    else:
        from . import active as _active                      # noqa: PLC0415
        try:                                                 # 与引擎同源：指针 > env > 缺省
            strat, _src = _active.resolve(a.strategy,
                                          default=_magic_root() / DEFAULT_MAGIC_STRATEGY_REL)
        except Exception:                                    # noqa: BLE001  指针坏了也别让 seed 崩
            strat = str(_magic_root() / DEFAULT_MAGIC_STRATEGY_REL)
        spec = load_spec(strat)
        syms = spec["symbols"]
        strat = spec["path"]
    # 🔴 `--env` 缺省跟**取数源**走（`ADATA_BARS_ENV`，缺省 live=主网），不是写死 testnet：
    #    2026-11-05 换源后 K 线必须来自主网，而 seed 又是"部署后补满缓存"的那条命令 ——
    #    缺省写 testnet 会把 38,400 根**测试网** bar 灌进缓存，且带 testnet 标记 ⇒ 引擎拒跑。
    from .magic import bars_env as _bars_env             # noqa: PLC0415  与引擎同一处定义

    env_src = a.env or _bars_env()
    client = UmClient(env=env_src, api_key="", api_secret="",
                      recv_window_ms=60_000, budget_s=1800.0, bucket=make_bucket())
    res = seed(client, syms, path=p, days=a.days, interval=a.interval,
               time_limit_s=a.time_limit, progress=not a.json, need=nd, source=env_src)
    res["strategy"] = strat
    res["source"] = env_src
    if a.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
    else:
        print(f"seed: 标的 {res['symbols']} · 页 {res['pages']} · bar {res['bars']} 条"
              f" · 缺 {len(res['errors'])} 只 · {'未补完' if res['partial'] else '补完'}"
              f" · {res['seconds']}s")
        if res["errors"]:
            print(f"  错误：{list(res['errors'].items())[:3]}")
        st = res.get("stats") or {}
        print(f"  缓存 ok={st.get('ok')} 完整4h桶 最小={st.get('buckets_4h_min')}"
              f" 水位落后={st.get('lag_bars')} 根 — {st.get('detail')}")
    return 0 if (not res["errors"] and not res["partial"]) else 1


if __name__ == "__main__":
    sys.exit(main())
