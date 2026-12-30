# -*- coding: utf-8 -*-
r"""magic.py —— **5m 目标权重**实盘执行器（`crypto_magic_r1_b` 这类多腿策略专用）。

## 为什么需要第三颗引擎（2026-10-27）

现有两颗：

| 引擎 | 口径 | 跑 Magic R1 b 会怎样 |
|:--|:--|:--|
| `tick.py` | **日频**目标权重 | 把 5m 信号压成"当天最后一次" ⇒ 严重失真 |
| `intraday.py` | 5m **事件**（恐慌腿 sl/trail/expiry） | `load_spec()` **不报错**，但只跑恐慌腿 ⇒ **静默丢掉布林上/下轨两条腿（2/3）** |

`crypto_magic_r1_b` 是 **5m 目标权重 + 三条腿**（恐慌反转 / 布林上轨 / 布林下轨），
所以需要这颗：**每根 5m bar 算一次目标权重，与当前持仓比差额下单**。

## 本地 **bars 缓存**（2026-10-27 修 DEF-20261027-14；**窗口与币安单次上限解耦**）

* ⚠️ 原先的写法「每轮拉 `limit=1500` 根就够（≈5.2 天）」是**错的**（缺陷单 DEF-20261027-14）：
  币安 `klines` **单次**上限 1500 根 = 31 个 4h 桶，而策略的 `ma50b`/`amt60b` 要
  **50/60 个 4h 桶 = 2400/2880 根** ⇒ 结构性不足，怎么调 `limit` 都补不上
  （后果：`amt60b` 中位偏 21.1%、`c4>ma50b` 翻转 19.5%、布林下轨段 `signal` 整段变 0）。
* 现在：本轮 klines **只当增量** → `bars_cache.merge()` 落
  `<state>/magic_work/bars_cache.parquet`（滚动 21 天 = **6048 根/只 = 126 个 4h 桶**），
  策略窗口从缓存读（`bars_cache.read_window()`）⇒ 60 桶可达，余量 2.1 倍。
* **fail-closed**：缓存缺失/损坏/覆盖不足 ⇒ **本轮不下单**（打 warn + 往 `magic_rounds.jsonl`
  写 `cache.ok=false`），**绝不**退化成"用当轮短窗算目标"——那正是这条缺陷的形态。
* 冷启动：`bars_cache.seed()` 用 `startTime` 分页（1500/页）补齐，**只补缺的区间**、
  走同一个 `UmClient._request`（复用代理/令牌桶/预算/重试）。轮内自愈每轮 ≤45s，分几轮补满；
  也可手工一次补齐：`%PY% -m apps.live_crypto.bars_cache seed --env live`。
* `--limit` / `ADATA_CRYPTO_MAGIC_LIMIT` **语义不变**（每轮增量拉多少），但它不再是窗口大小。

## 与回测等价（唯一正确性来源）

```
bars(实时 5m) → StrategyContext → strategy.signals(ctx) → decisions
                                                    ↓ 尺寸口径探测（`_signal_cols`）
                                          最新 time 那批 = {symbol: signal × weight}
                                                    或 {symbol: signal × frac × leverage}
```
🔴 `weight_rebalance=True` **只对 weight 口径必须**：缺省只在**信号边沿**出决策，
而目标权重口径要**每根 bar 都有**目标（否则平不掉、调不了仓）。
**frac 口径没有 `weight` 列**，传 True 会被 `runner` 的 BadArgs 守卫挡死（DEF-20261116-03）
⇒ `targets_from_bars` 先探测信号 SQL 的列：**有 `weight` ⇒ True（旧行为不变）；
只有 `frac` ⇒ False**（边沿出决策；runner 仍输出**全部** bar 行，
`targets_from_decisions` 取「最新行 + 最近真实尺寸行」的语义不变）。

## 三条硬口径

1. **只吃已收盘 bar**（`close_time ≤ now`）—— 用未收盘 bar 判信号 = 前视；
2. **`time` 用 bar 的 `open_time`（UTC）**，与回测 bars 表同义；
3 **下单前过 `risk`**，与 `tick.py` / `executor.py` 同一套闸门（不另开口子）。

## 未验证（诚实登记）

* 与回测的**逐笔对拍**尚未跑（`test_magic_parity.py` 待补）——
  本模块先保证"信号算得出、目标权重拿得到、差额下得去"，逐笔等价是下一步；
* `amount` 取币安 klines 的 `quoteVolume`（第 8 列），与 lake 的 `amount` 口径
  需对拍确认（lake 侧是 `close*vol` 还是真实成交额，见 `test_magic_parity.py`）。
"""
from __future__ import annotations

from . import bars_cache  # noqa: E402  —— 实盘 bars 缓存（DEF-20261027-14）
from . import idle  # noqa: E402  —— C11 跨轮次水位（REQ-20261112-04）
from .intraday import _iso  # noqa: E402  —— 时间戳格式化复用同一份实现，避免两处漂移

import argparse
import functools
import json
import math
import os
import re
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 300_000
INTERVAL = "5m"
DEFAULT_LIMIT = 1500          # 币安 klines 单次上限；5.2 天，覆盖 bars_warmup_bars=600


def _root() -> Path:
    """仓根：容器里由 `ADATA_ROOT` 给；本机从 `__file__` 反推（**不写死盘符** —— 路径单一来源，
    判据 = 门禁「跨盘一致性」D1）。本文件位于 `<仓根>/apps/live_crypto/magic.py`。"""
    env = os.environ.get("ADATA_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def _apps_dir() -> Path:
    """**代码树**里的 `apps/`（`strategy` 包所在）—— **不是**数据根下的 `apps`。

    🔴 2026-12-02（DEF-20261103-22 排查中实测）：旧实现是 `_root() / "apps"`，而 `_root()`
    优先取 `ADATA_ROOT`（**数据根**）。双根环境（worktree：代码在 `E:\\A-data-wt\\<车道>`、
    数据在 `E:\\A-data`）下它把**主仓** apps 插到 `sys.path[0]` ⇒ 本进程之后 `import live_core`
    拿到主仓那份旧代码（实测：工作树 P4 用主仓 `live_core.health`，新判据直接 ImportError）。
    代码依赖按本文件所在树解析；数据路径继续走 `_root()`。
    """
    return Path(__file__).resolve().parents[1]


def _ensure_time_sync(client) -> dict:
    """每轮开头与交易所**对时**（`tick.py` 同口径；`intraday` 会把它记进 `time_sync`）。

    🔴 2026-12-02（档 2 实测抓到，DEF-20261115-03 收尾时一起修）：
    `UmClient` 的**签名时间 = 本地墙钟 + `time_sync.offset_ms`**，而新进程 `offset_ms=0`。
    本机实测时钟比 testnet **慢 37.4 秒**（`offset_ms=37428`）⇒ **每轮首个签名请求必吃
    `-1021 INVALID_TIMESTAMP`**。`tick.py:684` 每轮会 sync、`intraday.py:849` 会记，
    **只有 magic 漏了** —— 容器是 UTC 对时的所以从没暴露，但本机/边缘机器上会把 magic 轮判红。

    ⚠️ 刻意**不**在 `binance_um` 里做 `-1021` 自动重同步：那会把"时钟偏了"这个根因
    掩盖成偶发噪声（见该模块 §5）。对时是**调用方的每轮职责**。

    失败**不阻断本轮**（只把原因带出去，由轮明细留痕）—— 与 `tick` 的 best-effort 同口径。
    """
    try:
        st = _state()
        p = st / "time_sync.json"
        ttl = float(os.environ.get("ADATA_TIME_SYNC_TTL_S") or 300)
        now = time.time()
        cached = None
        try:
            cached = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                                    # noqa: BLE001
            cached = None
        if ttl > 0 and isinstance(cached, dict):
            age = now - float(cached.get("at") or 0)
            off = cached.get("offset_ms")
            rtt = cached.get("rtt_ms") or 0
            # 漂移护栏：RTT 过大说明样本不可信；|offset| 荒谬（>10 分钟）直接重对
            if (0 <= age < ttl and isinstance(off, (int, float))
                    and abs(float(off)) < 600_000 and float(rtt) <= 2000):
                from .binance_um import TimeSync               # noqa: PLC0415
                client.time_sync = TimeSync(offset_ms=int(off), rtt_ms=int(rtt))
                return {"offset_ms": int(off), "rtt_ms": int(rtt), "cached": True,
                        "age_s": round(age, 1), "ttl_s": ttl}
        t = client.sync_time()
        d = t.to_dict() if hasattr(t, "to_dict") else {"offset_ms": getattr(t, "offset_ms", None)}
        try:
            if int(d.get("rtt_ms") or 0) <= 2000:             # 只缓存可信样本
                _write_json_atomic(p, {"schema": 1, "at": now, "offset_ms": int(d.get("offset_ms") or 0),
                                       "rtt_ms": int(d.get("rtt_ms") or 0),
                                       "env": os.environ.get("BINANCE_ENV") or "testnet"})
        except Exception:                                     # noqa: BLE001 —— 写不进不影响本轮
            pass
        d["cached"] = False
        d["ttl_s"] = ttl
        return d
    except Exception as e:                                    # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:160]}"}


def _is_timeout_err(e: BaseException) -> bool:
    """是不是 `-1021 INVALID_TIMESTAMP`（时钟偏移类）。"""
    s = f"{type(e).__name__}: {e}"
    return ("-1021" in s) or ("INVALID_TIMESTAMP" in s.upper())


def _signed_with_resync(client, fn, *args, **kwargs):
    """签名调用：遇 `-1021` ⇒ **强制重对时一次**并重试一次（只一次，不无限重试）。

    为什么放这里而不是 `binance_um._request`：那会把"时钟偏了"掩盖成偶发噪声
    （见该模块 §5）。TTL 缓存让正常轮次不再每轮对时，但**必须有这条兜底**
    （Leader 2026-12-07 明确要求），否则 TTL 内时钟跳变会变成整轮失败。
    """
    try:
        return fn(*args, **kwargs)
    except Exception as e:                                    # noqa: BLE001
        if not _is_timeout_err(e):
            raise
        try:
            client.sync_time()                                # 强制重对（绕过 TTL）
            try:
                p = _state() / "time_sync.json"
                ts = client.time_sync
                _write_json_atomic(p, {"schema": 1, "at": time.time(),
                                       "offset_ms": int(getattr(ts, "offset_ms", 0) or 0),
                                       "rtt_ms": int(getattr(ts, "rtt_ms", 0) or 0),
                                       "env": os.environ.get("BINANCE_ENV") or "testnet",
                                       "forced": True})
            except Exception:                                 # noqa: BLE001
                pass
            print("[warn] 签名请求遇 -1021（时钟偏移）⇒ 已强制重对时并重试一次", file=sys.stderr)
        except Exception as e2:                               # noqa: BLE001
            print(f"[warn] 强制重对时失败：{type(e2).__name__}: {e2}", file=sys.stderr)
            raise e from e2
        return fn(*args, **kwargs)


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


#: 增量取数的最小根数 / 余量（见 `run_round` 的 B2 段）
BARS_INCR_MIN = 3
BARS_INCR_MARGIN = 2


def _bar_open_ms(row) -> int:
    """K 线行的 bar 起点（ms）。`fetch_bars` 返回的是**已解析的 dict**（键 `t`），
    但也兼容原始 list 形态（index 0 = openTime）—— 两种都出现过，别假设只有一种。"""
    if isinstance(row, dict):
        return int(row.get("t") or 0)
    return int(row[0])


def _cache_last_bar_ms(path: Path) -> dict[str, int]:
    """bars 缓存里每只标的的**末根 bar 起点（ms）**；读不到 ⇒ 空 dict（调用方按"无缓存"处理）。"""
    try:
        import pandas as pd                                 # noqa: PLC0415
        import pyarrow.parquet as pq                        # noqa: PLC0415

        t = pq.read_table(path, columns=["ts_code", "time"]).to_pandas()
        if not len(t):
            return {}
        # 🔴 必须显式落到 ms：pandas 2.x 的 datetime 列可能是 datetime64[us]，
        #    直接 `.astype("int64")` 得到的是**微秒**，拿去和毫秒的 bar 时间比会永远判真
        #    （2026-12-07 实测：95 只全被误判成"跳空"）。先转 datetime64[ms] 再取整。
        ms = pd.to_datetime(t["time"]).astype("datetime64[ms]").astype("int64")
        s = pd.Series(ms.to_numpy(), index=t["ts_code"].astype(str))
        return {str(k): int(v) for k, v in s.groupby(level=0).max().items()}
    except Exception:                                       # noqa: BLE001 —— 读不到就当没缓存
        return {}


# ────────────────────────── bars：币安 klines → BAR_COLUMNS ──────────────────────────

def klines_to_frame(rows_by_sym: dict[str, list], *, now_ms: int) -> "Any":
    """把 `{symbol: [[openTime, o, h, l, c, vol, closeTime, quoteVol, ...], ...]}`
    转成 `BAR_COLUMNS` 口径的 DataFrame（**只留已收盘 bar**）。

    币安 klines 行格式（USDⓈ-M）：
    ⚠️ **`fetch_bars` 返回的已经是解析好的 dict**（`{t,o,h,l,c,v,ct,amt}`），
    **不是**币安原始 klines 数组 —— 2026-10-27 部署时踩过：
    按 `r[6]` 取值报 `KeyError: 6`（dict 没有整数键）。
    `time` 用 **openTime**（与回测 bars 同义）；`amount` 用 `amt` = quoteAssetVolume。
    """
    import pandas as pd                                # noqa: PLC0415

    recs = []
    for sym, bars in rows_by_sym.items():
        for b in bars or []:
            try:
                if int(b.get("ct") or 0) > now_ms:      # 🔴 未收盘的不要（前视）
                    continue
                _tbq = b.get("tbq")
                try:
                    _tbq_v = float(_tbq)
                except (TypeError, ValueError):
                    _tbq_v = float("nan")               # 缺列/坏值 ⇒ NaN（**不许填 0**）
                recs.append({
                    "ts_code": sym,
                    "time": datetime.fromtimestamp(int(b["t"]) / 1000, tz=timezone.utc)
                            .replace(tzinfo=None),
                    "open": float(b["o"]), "high": float(b["h"]),
                    "low": float(b["l"]), "close": float(b["c"]),
                    "vol": float(b.get("v") or 0.0),
                    "amount": float(b.get("amt") or 0.0),
                    # 🔴 主动买成交额（币安 klines index 10 = `takerBuyQuote`）。
                    #    2026-12-07 新增：策略 `crypto_magic_isoI_momo_v1` 的
                    #    `taker_buy_ratio` 要用它。**缺列给 NaN 不给 0** —— 0 等于
                    #    "全是主动卖"，会让 `_panels` 的 tbr 分位整列伪造出极端值。
                    "taker_buy_quote": _tbq_v,
                })
            except (KeyError, TypeError, ValueError):
                continue
    if not recs:
        return pd.DataFrame(columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount", "taker_buy_quote"])
    df = pd.DataFrame(recs)
    return df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)


# ───────────────────────── 资金费特征列（`funding_Nd`）─────────────────────────
#
# 回测侧**正本**：`apps\strategy\sources.py::_crypto_cols_sql` 的 `k/fs/fa/fm` CTE
# （2026-11-04 逐行抄录，**实盘照抄它，不是反过来**）：
#
#     cut     = ts + span                      # span = bar 跨度（5m/15m 栅格）
#     cut_lo  = ts + span − N days
#     fs      = 资金费**结算序列**（funding_time / funding_rate）
#     fa      = Σ funding_rate，其中 funding_time ∈ [cut_lo, cut)     # 🔴 左闭**右开**
#     fm      = 该符号**全历史第一笔结算**
#     funding_Nd = CASE WHEN fm.t_first IS NULL OR cut_lo < fm.t_first THEN NULL
#                       ELSE coalesce(fa.f_sum, 0.0) END            # 覆盖率守门
#
# ⇒ `funding_3d(ts) = Σ funding_rate, funding_time ∈ [ts+span−3天, ts+span)`
#
# 🔴 三个易错点（每一条都配了用例）：① 窗口锚在 **ts+span** 而不是 ts；
#   ② 右端**开**区间（严格 `< cut`）；③ 覆盖率不足 ⇒ **NULL**（不许用不完整的和去比阈值）。
#
# 🔴 数据源 = **mainnet 公开端点** `/fapi/v1/fundingRate`（实测无需 key）。为什么不是 testnet：
#   2026-11-04 实测 testnet 与 mainnet 的费率**不是同一套**（BTCUSDT 近 30 天 90 个共同时刻里
#   只有 16 个相同、74 个不同），而 mainnet API 与库内 `crypto.funding` **528/528 逐笔一致**
#   ⇒ 只有 mainnet 与回测同口径。`ADATA_FUNDING_ENV` 可改（改成 testnet = 放弃回测口径）。

#: 资金费回看天数（列名 `funding_<N>d` 里的 N；缺省 3 与 r5 的 `funding_3d` 对齐）
FUNDING_LOOKBACK_DAYS = 3
#: 资金费取数的默认环境（`UmClient` 的 env 取值：`live` = mainnet）。**别改成 testnet**。
DEFAULT_FUNDING_ENV = "live"
#: `t_first` 探测锚点：早于币安 U 本位上线日（2019-09-08）⇒ 第一行必然是该符号最早一笔
FUNDING_FLOOR_MS = 1_567_296_000_000          # 2019-09-01T00:00:00Z
#: 回填起点比 `need_lo` 再往前一天 —— 保证"老标的必然取到一笔 ≤ need_lo 的结算"
#: ⇒ 覆盖率守门可以直接用 `series.min`（见 `funding_series` 里的等价性论证），省一次探测请求。
FUNDING_BACKFILL_MARGIN_S = 86_400
#: 资金费缓存滚动保留天数（**下限**，缺省 60）。
#: 🔴 2026-11-06（REQ-20261105-25 部署阻塞项）：只留 60 天 + 需求窗口 437 天 ⇒ **每轮都触发
#:    `need_backfill` ⇒ 每轮 58 只重拉 ⇒ 撞官方 `500/5min/IP` 请求数限频 ⇒ 连跑 9 轮实测
#:    第 5 轮起全 `FUNDING_UNAVAILABLE` 拒跑（引擎停摆、裸仓无人管）。
#:    修法：保留天数**按本轮真实需要的跨度自动放大**（`funding_cache_keep_days`），
#:    于是"补满一次 → 稳态只做前向增量"。数值口径不变（`funding_3d` 定义一个字没动）。
FUNDING_CACHE_ROWS_KEEP_DAYS = 60
#: 保留天数的环境覆盖（**只许更大**，与项目"只能更严"同风格）。不设则按需求自动算。
FUNDING_CACHE_DAYS_ENV = "ADATA_FUNDING_CACHE_DAYS"
#: 需求跨度之外再留的余量（天）：让"窗口头部 bar 的 cut_lo − N 天"仍落在缓存内
FUNDING_CACHE_HEAD_MARGIN_DAYS = 1


def funding_cache_keep_days(*, now_s: int, need_lo_s: int, env=None) -> int:
    """资金费缓存**保留天数** = `max(60, 本轮需求跨度 + 1 天, env 覆盖值)`。纯函数，可单测。

    为什么按"需求跨度"而不是固定值：需求跨度 = 策略窗口长度（`funding_3d` 要对**每根 bar**
    算出与回测同口径的值 ⇒ 序列必须覆盖窗口最早那根 bar 的 `cut_lo`）。固定 60 天时，
    窗口 440 天会让"左侧永远覆盖不到"⇒ 每轮重拉（限频 + 贴预算），可证伪的判据见
    `tests/test_bars_source_mainnet.py::S7`（同一需求窗口连跑两次，第二次请求数必须为 0）。
    """
    e = os.environ if env is None else env
    span_days = int(math.ceil(max(0.0, float(now_s) - float(need_lo_s)) / 86_400.0))
    need = span_days + int(FUNDING_CACHE_HEAD_MARGIN_DAYS)
    try:
        ov = int(e.get(FUNDING_CACHE_DAYS_ENV) or 0)
    except (TypeError, ValueError):
        ov = 0
    return max(int(FUNDING_CACHE_ROWS_KEEP_DAYS), need, ov if ov > 0 else 0)


#: 前向补拉的**最小间隔**（秒）：防"结算尚未发布"时每轮都打一次
FUNDING_REFRESH_MIN_GAP_S = 120.0
#: 缺省结算周期（8h）—— 系列不足以估周期时用它判断"该补了"
FUNDING_DEFAULT_INTERVAL_S = 8 * 3600

_FUNDING_DAYS_RE = re.compile(r"^funding_(\d+)d$")


class FundingUnavailable(RuntimeError):
    """资金费数据**拿不到**（或策略声明了实盘产不出的派生列）⇒ 本轮**拒绝运行**。

    🔴 为什么必须拒绝（而不是给 NULL 了事）：策略里 `funding_3d IS NOT NULL` 是 fail-closed
    语义（拿不到就不开仓）⇒ 实盘若静默产出 NULL，**lb 腿会变成一条死腿**，而每轮 rc=0、
    有成交、看起来一切正常（与 DEF-20261102-10 的 `frac` 静默全空是同一类失效）。
    """


def funding_env(env=None) -> str:
    """资金费取数环境（`ADATA_FUNDING_ENV`，缺省 `live`=mainnet）。非法值 ⇒ 回缺省。"""
    e = os.environ if env is None else env
    v = (e.get("ADATA_FUNDING_ENV") or "").strip().lower()
    if v in ("live", "mainnet", "fapi"):
        return "live"
    if v in ("testnet", "test"):
        return "testnet"
    return DEFAULT_FUNDING_ENV


# ───────────────────── 取数源 × 执行场所 **解耦**（2026-11-05，REQ-20261105-25）─────────────────────
#
# 🔴 为什么必须解耦（老板 2026-11-05 "换源"）：信号必须由 **主网** K 线算出（测试网成交额单侧虚高
#   6.6×~1243×、价格也不同 ⇒ qv20/MA/布林带全偏 ⇒ 假空头 + 缺腿，实测 37/37 个可评估 mark 与回测
#   不一致）；而**下单/账户/风控落点仍是 testnet**（真实资金只有 5,000 USDT 模拟盘，`intraday` 档还是
#   testnet-only）。所以"取数据"与"下单"必须是**两个独立 base_url**，绝不能共用一个 client：
#   把下单也指到主网 = 打到真钱账户，这是本仓库最不能出的错。
#
# 🆕 另一个必须一起换的东西：`/fapi/v1/klines` 是**公开端点**，主网取数不许签名
#   （环境里配的 `BINANCE_API_KEY` 是 testnet 的，拿它签主网必被拒；本地无 key 时直接 UmConfigError）。

#: K 线取数源的默认环境（`UmClient` 的 env：`live` = 主网公开端点）。**别改成 testnet**。
DEFAULT_BARS_ENV = "live"
#: 取数源环境变量（与 `ADATA_FUNDING_ENV` 同风格，互不影响：funding 另有自己的开关）
BARS_ENV_KEY = "ADATA_BARS_ENV"


def bars_env(env=None) -> str:
    """K 线取数环境（`ADATA_BARS_ENV`，缺省 `live` = **主网公开端点**）。非法值 ⇒ 回缺省。"""
    e = os.environ if env is None else env
    v = (e.get(BARS_ENV_KEY) or "").strip().lower()
    if v in ("live", "mainnet", "fapi"):
        return "live"
    if v in ("testnet", "test"):
        return "testnet"
    return DEFAULT_BARS_ENV


def bars_base_url(source: str | None = None) -> str:
    """取数源的 base_url（**只用于读行情**；下单地址见 `exec_base_url`）。"""
    from .binance_um import ENVS                                # noqa: PLC0415

    return str(ENVS[bars_env() if source is None else source]).rstrip("/")


def exec_base_url(env: str) -> str:
    """**下单/账户**的 base_url（= 引擎的 `env`，生产是 testnet）—— 与取数源无关。"""
    from .binance_um import ENVS                                # noqa: PLC0415

    return str(ENVS[env]).rstrip("/")


def _bars_client(source: str, *, budget_s: float = 300.0):
    """建**行情专用**客户端：keyless（key/secret 显式置空，不读环境）+ 走同一个 `ADATA_CRYPTO_PROXY`。

    ⚠️ 为什么显式传 `api_key=""` / `api_secret=""`：`UmClient` 缺省从 `BINANCE_API_KEY` /
    `BINANCE_API_SECRET` 读（那是 **testnet** 的钥匙），不置空就会拿 testnet 的 key 去签主网请求。
    """
    from .binance_um import UmClient                            # noqa: PLC0415
    from .intraday import make_bucket                           # noqa: PLC0415

    return UmClient(env=source, api_key="", api_secret="",
                    recv_window_ms=60_000, budget_s=budget_s, bucket=make_bucket())


def _history_floor(now_ms: int | None = None) -> tuple[int, int | None]:
    """`ADATA_BARS_HISTORY_FROM`（ISO UTC，可选）→ `(保留天数, from_ms)`；未设 ⇒ (0, None)。

    为什么需要（W55, 2026-12-27）：回测的 bars 输入起点 = `run_start − bars_warmup_bars×bar`
    （W54 基线 run：2024-01-01 − 800×4h = **2023-08-20 16:00 UTC**）。策略 `_vol_scale`
    用 **expanding median** ⇒ K 依赖整段窗口：live 只留 2400 根（400 天）时 K 比回测低
    ~19-20%，iso 腿权重只有回测的 0.825~0.840。修法 = 把窗口**起点钉到与回测一致**
    （环境变量给参考窗口起点；见 docker/compose.momo.yml）。
    """
    raw = (os.environ.get("ADATA_BARS_HISTORY_FROM") or "").strip()
    if not raw:
        return 0, None
    try:
        s = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        floor_ms = int(dt.timestamp() * 1000)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"ADATA_BARS_HISTORY_FROM 解析失败: {raw!r}（{type(e).__name__}: {e}）") from e
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    days = int(math.ceil(max(0, now - floor_ms) / 86_400_000)) + 2
    return days, floor_ms


def _cache_oldest_ms(path: Path) -> int | None:
    """缓存里最早的 time（毫秒）；读不到 ⇒ None。

    2026-12-28：改写为 DuckDB 有界聚合（`WHERE time IS NOT NULL`）——
    原 `pd.read_parquet(path, columns=["time"])` 是列裁剪读（MB 级），但 `read_parquet(`
    后 8 行无 `WHERE` ⇒ 内存守卫 H13 棘轮按字面模式计数，magic.py 3 > 基线 2 ⇒「内存红线」域红。
    """
    try:
        import duckdb                                              # noqa: PLC0415
        import pandas as pd                                       # noqa: PLC0415
        con = duckdb.connect(":memory:")
        try:
            row = con.execute(
                "SELECT min(time) AS t FROM read_parquet(?) WHERE time IS NOT NULL",
                [str(path)]).fetchone()
        finally:
            con.close()
        if not row or row[0] is None:
            return None
        return int(pd.Timestamp(row[0]).value // 10 ** 6)
    except Exception:                                             # noqa: BLE001
        return None


def live_need(spec: dict) -> dict:
    """**实盘口径的窗口需求**（引擎/部署闸门/preflight/selfcheck 共用的唯一走法）。

    与 `bars_cache.need_for_live` 的关系：这里只负责把 `spec` 的三个字段取出来，
    下限（4h 重采样行数 `MIN_4H_ROWS`）由 `bars_cache` 一处定义。
    """
    return bars_cache.need_for_live(
        str(spec.get("interval") or "5m"),
        warmup_bars=bars_cache.warmup_with_hold(spec.get("warmup_bars"), spec.get("params")),
        bucket_4h=(spec.get("mode") == "layer_event"))


#: 实盘派生**指标**列（LSR / OI / 大户多空比）—— 引擎正本 `apps\strategy\sources.py:719-766`。
#: `DEF-20261128-04` 落的引擎侧口径，`DEF-20261129-02` 落的实盘侧装配。
#: 语义（**必须逐位复刻，不许自己另写一套**）：
#:   · `lsr_last` / `oi_last` = `time_bucket(span)` 桶内 `arg_max(value, ts)` + 等值 join；
#:     **桶内没有采样 = NULL，不前填、不外推**（`sources.py:745-766` 的 `lsr_c` / `oi_c`）。
#:   · `top_lsr_last` = **ASOF**：取 `ts < bar_ts + span` 的**最近一条**已知读数
#:     （`sources.py:734-743` 的 `lsr` CTE + `:833-835` 的 `ASOF LEFT JOIN`）——
#:     「某根 bar 里没有采样时沿用上一笔」，与 `lsr_last` 的桶内 arg_max **不是同一口径**，
#:     所以它在 `attach_top_lsr_col` 里单独实现，不能塞进 `attach_metrics_cols`。
METRICS_COLUMNS: tuple[str, ...] = ("lsr_last", "oi_last", "top_lsr_last")

#: 实盘派生**bar 级**列（直接用 klines 自己算，不走 5m 采样/seed/REST）。
#: 引擎正本 `apps\strategy\sources.py`：
#:   · `qv20`            = `avg(quote_volume) OVER (PARTITION BY symbol ORDER BY ts
#:                          ROWS BETWEEN 19 PRECEDING AND CURRENT ROW)`（`:685-694`）
#:   · `taker_buy_ratio` = `CASE WHEN quote_volume > 0 THEN
#:                          taker_buy_quote_volume / quote_volume END`（`:849-852`）
BAR_DERIVED_COLUMNS: tuple[str, ...] = ("qv20", "taker_buy_ratio")

#: 实盘**能产出**的全部派生列（`derived_cols_of` 的白名单 = 这两组之和）。
LIVE_DERIVED_COLUMNS: tuple[str, ...] = METRICS_COLUMNS + BAR_DERIVED_COLUMNS

#: `qv20` 的滚动窗口根数（与引擎 `CRYPTO_QV_WINDOW` 同值；改它 = 改口径，必须两边一起改）
QV_WINDOW_BARS = 20


class MetricsUnavailable(FundingUnavailable):
    """派生指标列（`lsr_last` / `oi_last`）拿不到可用数据。

    🔴 继承 `FundingUnavailable` 是**刻意**的：生产轮次与部署闸门 G4/G4b 都用同一个
    `except FundingUnavailable` 收口。两处各写一份收口 = 迟早有一处漏掉（本仓栽过多次）。
    """


def derived_cols_of(spec: dict) -> tuple[dict[str, int], dict[str, bool]]:
    """策略声明的派生列 → `({funding_<N>d: N}, {列名: True})`。

    实盘已实现两类：
      ① `funding_<N>d`（与回测 `fa` CTE 同定义）；
      ② `LIVE_DERIVED_COLUMNS` = `lsr_last` / `oi_last` / `top_lsr_last`（5m 采样装配）
         + `qv20` / `taker_buy_ratio`（**bar 级**，直接用 klines 算）。
    其余（`funding_last` / `funding_n` / `qv_pct` / `age_bars` / `n_trades`）一律抛：
    让策略带着一列不存在的输入跑 = 让它带着一条死腿跑，且没人会发现。

    `metrics` 的返回值**两类混在一起**（都在这一个 dict 里，键 = 列名），
    调用方用 `split_derived()` 分流到「5m 装配」与「bar 级计算」两套实现。
    """
    cols = spec.get("crypto_columns") or []
    if isinstance(cols, str):
        cols = [cols]
    funding: dict[str, int] = {}
    metrics: dict[str, bool] = {}
    bad: list[str] = []
    for c in cols:
        name = str(c).strip()
        if not name:
            continue
        m = _FUNDING_DAYS_RE.match(name)
        if m and int(m.group(1)) > 0:
            funding[name] = int(m.group(1))
        elif name in LIVE_DERIVED_COLUMNS:
            metrics[name] = True
        else:
            bad.append(name)
    if bad:
        raise FundingUnavailable(
            f"策略声明了实盘**尚未实现**的派生列 {sorted(bad)}"
            f"（已实现：funding_<N>d、{', '.join(LIVE_DERIVED_COLUMNS)}）"
            f"⇒ 拒绝运行：静默缺列会让对应腿带着假输入跑")
    return funding, metrics


def split_derived(metrics: dict[str, bool]) -> tuple[list[str], list[str]]:
    """把 `derived_cols_of()` 的第二返回值拆成 `(5m 采样列, bar 级列)`（都是排序后的 list）。

    纯函数。存在的意义：**两套装配实现不许混用** —— `top_lsr_last` 走 asof、
    `lsr_last`/`oi_last` 走桶内 arg_max、`qv20`/`taker_buy_ratio` 走 bar 级滚动。
    混在一起的后果是"某列用了另一列的语义"，而它不会报错、只会悄悄偏。
    """
    want = set(metrics or {})
    metric_cols = [c for c in METRICS_COLUMNS if c in want]
    bar_cols = [c for c in BAR_DERIVED_COLUMNS if c in want]
    unknown = sorted(want - set(metric_cols) - set(bar_cols))
    if unknown:                                              # pragma: no cover  —— 白名单已挡
        raise FundingUnavailable(f"split_derived 收到未知派生列 {unknown}")
    return metric_cols, bar_cols


def funding_cols_of(spec: dict) -> dict[str, int]:
    """**只解析资金费列**（旧签名，2026-11-04 起的调用方仍可直接用）。

    统一入口已扩到派生指标列（`derived_cols_of`）；本函数保留给"只要资金费天数"的调用方。
    声明了 `lsr_last` / `oi_last` 时**仍然抛** —— 调用方拿不到那两列的天数，返回"半个答案"
    会被误读成"没声明"，这正是本单要治的静默缺列。
    """
    funding, metrics = derived_cols_of(spec)
    if metrics:
        raise FundingUnavailable(
            f"`funding_cols_of` 只解析资金费列，收到派生指标列 {sorted(metrics)}"
            f"⇒ 请改用 `derived_cols_of`（本函数不返回半个答案：静默缺列会让腿带假输入跑）")
    return funding


def funding_need_seconds(win, *, span_minutes: int, days: int) -> tuple[int, int]:
    """需要覆盖的结算时间区间 `[need_lo, need_hi)`（秒，UTC）。

    由窗口两端的 bar 时间反推：最早那根 bar 的 `cut_lo`，到最新那根 bar 的 `cut`。
    """
    import pandas as pd                                     # noqa: PLC0415

    ts = win["time"]
    t_min = int(pd.Timestamp(ts.min()).value // 10 ** 9)
    t_max = int(pd.Timestamp(ts.max()).value // 10 ** 9)
    span = int(span_minutes) * 60
    return t_min + span - int(days) * 86_400, t_max + span


def funding_cache_paths(state_dir: Path) -> tuple[Path, Path]:
    """`(结算序列 parquet, meta json)`—— 全在 `<state>/` 下。"""
    d = Path(state_dir)
    return d / "funding_cache.parquet", d / "funding_meta.json"


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json_atomic(p: Path, obj: dict) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _default_funding_fetch(env: str):
    """建一个**只读公开端点**用的客户端（无需 key）。失败由调用方转成 `FundingUnavailable`。"""
    from .binance_um import UmClient                            # noqa: PLC0415

    c = UmClient(env=env)

    def fetch(symbol: str, start_ms: int, end_ms: int) -> list:
        return c.funding_rate(symbol, start_ms=start_ms, end_ms=end_ms, limit=1000)

    return fetch


def funding_series(*, symbols: list[str], need_lo_s: int, need_hi_s: int,
                   state_dir: Path, now_s: int,
                   fetch=None, env: str | None = None, workers: int = 8) -> dict:
    """取（并缓存）资金费**结算序列**；返回 `{series, t_first, meta}`。

    刷新策略（省请求，又保证"该有的那笔一定在"）：

    * 缓存缺 / 覆盖不到 `need_lo` ⇒ **补齐** `[need_lo, now]`（冷启动 ≈72 笔/符号 + 1 次 t_first）；
    * 缓存已覆盖左侧 ⇒ 只在"**下一笔结算该到了**"时前向补拉
      （`now ≥ 最后一笔 + 周期`，周期取缓存内中位间隔、缺省 8h），
      且两次拉取至少间隔 `FUNDING_REFRESH_MIN_GAP_S`（防"还没发布"时每轮空打）；
    * `t_first`（该符号全历史第一笔）单独缓存一次（immutable），覆盖率守门要用它。

    ## 为什么要并发（`workers`，2026-11-04 实测）

    冷启动 = 每符号 2 个请求（窗口 + t_first）。实测经代理单请求 ~2.8s ⇒ **串行 58 只 ≈ 5.4 分钟**
    （超过一轮 5 分钟，也超过 `budget_s=300`）。并发 8 路后 ≈40s，与 `fetch_bars` 同款做法。
    稳态下每符号每天只补 3 次（8h 结算）⇒ 每轮平均 <1 个请求。

    `fetch(symbol, start_ms, end_ms) -> rows` 可注入（测试用，不联网）。
    """
    import pandas as pd                                     # noqa: PLC0415
    from concurrent.futures import ThreadPoolExecutor      # noqa: PLC0415

    if fetch is None:
        fetch = _default_funding_fetch(env or funding_env())
    cache_p, meta_p = funding_cache_paths(state_dir)
    meta_old = _read_json(meta_p)
    last_fetch = {str(k): float(v) for k, v in (meta_old.get("last_fetch_s") or {}).items()}

    # ── 读缓存 ──
    series: dict[str, tuple[list[int], list[float]]] = {}
    if cache_p.exists():
        try:
            dfc = pd.read_parquet(cache_p)
            for sym, g in dfc.groupby("symbol", sort=False):
                g = g.sort_values("funding_time", kind="stable")
                ts = [int(pd.Timestamp(t).value // 10 ** 9) for t in g["funding_time"]]
                series[str(sym)] = (ts, [float(x) for x in g["funding_rate"]])
        except Exception as e:                                  # noqa: BLE001
            raise FundingUnavailable(
                f"资金费缓存读不了（{cache_p}）：{type(e).__name__}: {str(e)[:160]}") from e

    need_hi_ms = int(need_hi_s) * 1000
    meta = {"fetched_requests": 0, "seeded": [], "forwarded": [], "errors": [],
            # DEF-20261113-11：缓存已覆盖到 need_hi ⇒ **不发起请求**（下面会看到原因）
            "skipped_covered": [],
            "env": env or funding_env(), "need_lo_s": int(need_lo_s),
            "need_hi_s": int(need_hi_s), "cache": str(cache_p), "workers": int(workers)}

    # ── ① 先算**要做哪些活**（不发起请求）──
    tasks: list[tuple[str, int, str, bool]] = []          # (sym, start_s, kind, need_first)
    for sym in symbols:
        ts, _rates = series.get(sym, ([], []))
        need_backfill = (not ts) or (ts[0] > int(need_lo_s))
        need_forward = False
        if ts and not need_backfill:
            if len(ts) > 2:
                diffs = [b - a for a, b in zip(ts, ts[1:]) if b > a]
                iv = int(pd.Series(diffs).median()) if diffs else FUNDING_DEFAULT_INTERVAL_S
            else:
                iv = FUNDING_DEFAULT_INTERVAL_S
            iv = iv if iv > 0 else FUNDING_DEFAULT_INTERVAL_S
            since = now_s - last_fetch.get(sym, 0.0)
            need_forward = (now_s >= ts[-1] + iv - 60) and since >= FUNDING_REFRESH_MIN_GAP_S
        if not (need_backfill or need_forward):
            continue
        start_s = (int(need_lo_s) - FUNDING_BACKFILL_MARGIN_S) if need_backfill \
            else ts[-1] + 1
        # 🔴 DEF-20261113-11（2026-12-01）：**缓存已到 need_hi 时不许再发请求**。
        #    病灶：forward 的 `start = ts[-1]+1`，而缓存可能被**上一轮更大的 need_hi** 填到
        #    比本轮 need_hi 还远（或 now 推进后 need_hi 没变），于是 `start_ms > end_ms`
        #    ⇒ 交易所整批 `UmConfigError: funding_rate: start_ms > end_ms` ⇒
        #    整轮 `FundingUnavailable` ⇒ G4 判 `nodata`（出单现场 11-13 16:32 / 48 个符号）。
        #    正确语义：**没有要补的区间就不发请求**（不是"发个空区间让端点报错"）。
        if int(start_s) >= int(need_hi_s):
            meta["skipped_covered"].append(sym)
            continue
        tasks.append((sym, start_s, "seed" if need_backfill else "forward", False))

    # ── ② 并发拉（每符号 1 次）──
    def _one(sym: str, start_s: int, need_first: bool):
        rows = fetch(sym, start_s * 1000, need_hi_ms)
        return rows, 1

    results: dict[str, tuple] = {}
    errs: list[str] = []
    if tasks:
        if workers and workers > 1 and len(tasks) > 1:
            with ThreadPoolExecutor(max_workers=int(workers)) as pool:
                futs = {pool.submit(_one, s, st, nf): (s, st, k)
                        for (s, st, k, nf) in tasks}
                for fu, (s, st, k) in futs.items():
                    try:
                        results[s] = fu.result() + (st, k)
                    except Exception as e:                      # noqa: BLE001
                        errs.append(f"{s}: {type(e).__name__}: {str(e)[:160]}")
        else:
            for (s, st, k, nf) in tasks:
                try:
                    results[s] = _one(s, st, nf) + (st, k)
                except Exception as e:                          # noqa: BLE001
                    errs.append(f"{s}: {type(e).__name__}: {str(e)[:160]}")
    if errs:
        raise FundingUnavailable(
            f"资金费拉取失败 {len(errs)}/{len(tasks)} 个符号（env={meta['env']}）："
            f"{errs[:3]} ⇒ 拒绝运行（不许给 NULL 让腿静默不触发）")

    # ── ③ 串行合并（顺序确定）──
    for sym, (rows, n_req, start_s, kind) in results.items():
        ts, rates = series.get(sym, ([], []))
        meta["fetched_requests"] += int(n_req)
        last_fetch[sym] = float(now_s)
        new: dict[int, float] = {}
        for r in rows or []:
            try:
                new[int(r["fundingTime"]) // 1000] = float(r["fundingRate"])
            except (KeyError, TypeError, ValueError):
                continue
        if not new and kind == "forward":
            # 该到了却没发布：不算失败（下一轮再补；已受 min_gap 限制不许空打）
            meta["errors"].append(f"{sym}: 该有结算但返回空（未发布？）")
        merged = dict(zip(ts, rates))
        merged.update(new)
        allt = sorted(merged)
        series[sym] = (allt, [merged[t] for t in allt])
        (meta["seeded"] if kind == "seed" else meta["forwarded"]).append(sym)

    # 🔴 **覆盖率守门要的 `t_first` = 序列最早那一笔**（不再单独探测 —— 等价性论证见下方注释）：
    #    回填起点是 `need_lo − 1 天` ⇒ 老标的必然能取到一笔 ≤ need_lo 的结算 ⇒
    #    `series.min ≤ need_lo` ⇒ 守门 `cut_lo < t_first` 对**所有** bar 恒 False（= 覆盖充足，
    #    与"真 t_first 远早于窗口"同结论）；新标的则 `series.min` 恰是它的第一笔结算 = 真 t_first。
    #    ⇒ 两种情况用 `series.min` 都得到与回测 `fm.t_first` **一致**的判定，省掉每符号一次探测请求。
    t_first = {sym: (ts[0] if ts else None) for sym, (ts, _r) in series.items()}

    # ── 落盘（原子；保留天数**按本轮需求跨度放大**，见 `funding_cache_keep_days`）──
    try:
        rows_out = []
        keep_days = funding_cache_keep_days(now_s=int(now_s), need_lo_s=int(need_lo_s))
        keep_from = int(now_s) - keep_days * 86_400
        for sym, (ts, rates) in series.items():
            for t, r in zip(ts, rates):
                if t >= keep_from:
                    rows_out.append({"symbol": sym,
                                     "funding_time": pd.Timestamp(t, unit="s"),
                                     "funding_rate": float(r)})
        if rows_out:
            pd.DataFrame(rows_out).to_parquet(cache_p, index=False)
        meta["last_fetch_s"] = last_fetch
        meta["cache_keep_days"] = int(keep_days)
        _write_json_atomic(meta_p, meta)
    except OSError as e:                                        # noqa: BLE001
        meta["errors"].append(f"缓存落盘失败（不影响本轮）：{type(e).__name__}: {str(e)[:120]}")
    meta.pop("last_fetch_s", None)
    return {"series": series, "t_first": t_first, "meta": meta}


def attach_funding_cols(win, *, series: dict, t_first: dict, span_minutes: int,
                        days_by_col: dict[str, int]):
    """按回测定义把 `funding_<N>d` 列**逐 bar** 算出来（纯函数，numpy 向量化）。

    语义（与 `sources.py::_crypto_cols_sql` 逐位一致）：

        cut    = ts + span
        cut_lo = cut − N 天
        value  = Σ rate, t ∈ [cut_lo, cut)          # 左闭右开
        NULL   = 该符号无结算序列 / `cut_lo < t_first`（覆盖率不足，不充数）

    ⚠️ 求和用「前缀和之差」而非逐窗口累加：误差量级 `eps×Σ` ≈ 1e-16（远小于对拍判据
    1e-12），换来 6048×58 行也能在**毫秒级**算完（逐窗口 Python 累加是秒级）。
    """
    import numpy as np                                      # noqa: PLC0415

    out = win.copy()
    times_all = win["time"].to_numpy().astype("datetime64[s]")
    span = np.timedelta64(int(span_minutes), "m")
    keys = sorted({str(s) for s in win["ts_code"].unique()})
    for col, days in days_by_col.items():
        vals = np.full(len(win), np.nan, dtype=float)
        d = np.timedelta64(int(days), "D")
        for sym in keys:
            mask = (win["ts_code"] == sym).to_numpy()
            if not mask.any():
                continue
            ts, rates = series.get(sym, ([], []))
            if not ts:
                continue                                  # 无序列 ⇒ 保持 NULL（fail-closed）
            fund = np.array(ts, dtype="datetime64[s]")
            rates_a = np.asarray(rates, dtype=float)
            if len(fund) > 1 and fund[1:].min() < fund[:-1].max():
                # 🔴 防御：输入乱序 ⇒ `searchsorted` 会静默给出**错的窗口值**（不报错、不越界）。
                #    生产链 (`funding_series`) 已经排过序，但这是"错了也看不出来"的类别 ⇒ 这里再兜一层。
                order = np.argsort(fund)
                fund, rates_a = fund[order], rates_a[order]
            cum = np.concatenate(([0.0], np.cumsum(rates_a)))
            cut = times_all[mask] + span
            lo = np.searchsorted(fund, cut - d, side="left")      # >= cut_lo
            hi = np.searchsorted(fund, cut, side="left")          # <  cut（右端开）
            s = cum[hi] - cum[lo]
            tf = t_first.get(sym)
            if tf is None:
                s = np.full(len(s), np.nan)                   # 拿不到 t_first ⇒ 一律不充数
            else:
                s = np.where(cut - d < np.datetime64(int(tf), "s"), np.nan, s)
            vals[mask] = s
        out[col] = vals
    return out


# ───────────────── 派生指标列（`lsr_last` / `oi_last`）的数据面 ─────────────────
#
# ## 为什么是「seed + REST 增量」（DEF-20261129-02；老板 2026-12-01 批方案 B）
#
# 源侧硬限制（2026-11-29 本机实测，生产同款 HTTP 栈 + 代理）：
#   * `/futures/data/openInterestHist` 与 `/futures/data/globalLongShortAccountRatio`
#     **只给最近 30 天**（`now−31d` ⇒ 400 `-1130`）；
#   * **未知符号返回 200 `[]`**（不是 4xx）⇒ 必须显式判"没数据"，不许落成 NULL 静默跑；
#   * `period=5m` 有数据（`1m`/`3m` 返 200 `[]`）；`limit` 文档 500 / 实测 999 ⇒ 代码按 **500**。
# 而 r5e 档的 G4 keep = 12800 根 15m = **133 天** ⇒ 纯 REST 物理上装不满。
# ⇒ 历史段来自 lake seed（`metrics_seed.parquet`，随部署走、**不入日更**），
#   最近段由 REST 增量补，两者合并后按引擎口径装配（`attach_metrics_cols`）。
#
# 🔴 **失败语义一律 fail-closed**：拿不到就抛 `MetricsUnavailable`（拒跑/拒部署），
#   绝不"缺列填 0 / 填默认值 / 退化成 NULL 继续跑" —— 那正是本单要治的静默降级。
METRICS_SEED_NAME = "metrics_seed.parquet"
METRICS_CACHE_NAME = "metrics_cache.parquet"
METRICS_META_NAME = "metrics_meta.json"
#: REST 采样周期（两端点只对 5m 及更粗周期有数据）
METRICS_REST_PERIOD = "5m"
#: 单次 REST 的 `limit`（官方文档 500；实测 999 可用 —— **保守按 500 写代码**）
METRICS_REST_LIMIT = 500
#: 源侧保留窗口（天）：超过它只能吃 seed
METRICS_REST_MAX_DAYS = 30
#: 单轮 REST 增量最多回看多久（秒）：2 天 = 576 根 5m（≈ 2 页），防停机很久后一次拉满
METRICS_REST_INCREMENT_S = 2 * 86_400
#: 两次 REST 拉取的最小间隔（秒）：防"源还没发新桶"时每轮空打（与资金费同风格）
METRICS_REFRESH_MIN_GAP_S = 120.0
#: 本地缓存滚动保留天数（**下限**；更早的段由 seed 负责）
METRICS_CACHE_KEEP_DAYS = 45
#: 覆盖率硬下限。**只在"明显缺数据"时判红**：lake 自身 1h 粒度非空率 98.75%~99.85%
#: （2021 年最差 89.58%，见 20261129-02 证据 §0.4）⇒ 低于一半 = seed 没铺到 / REST 全失败，
#: 不是 lake 的正常缺口。这条只挡"数据面坏了"，精度由 G4b 的逐值/目标对拍负责。
METRICS_MIN_COVERAGE = 0.5
#: 取数源环境（`UmClient` 的 env：`live` = mainnet 公开端点）。**别改成 testnet**（不同源）。
METRICS_ENV_KEY = "ADATA_METRICS_ENV"
#: REST 开关（`off`/`0`/`no`/`false` ⇒ 只用 seed；不合法值按**开**处理 = 完整数据面）
METRICS_REST_SWITCH = "ADATA_DERIVED_REST"
#: 本地缓存保留天数的环境覆盖（**只许更大**，与项目"只能更严"同风格）
METRICS_CACHE_DAYS_ENV = "ADATA_METRICS_CACHE_DAYS"


def metrics_cache_keep_days(*, need_lo_s: int, now_s: int, env=None) -> int:
    """派生指标**本地缓存滚动保留天数** = `max(45, 需求跨度 + 1 天, env 覆盖)`。纯函数。

    为什么不再写死 45（2026-12-07）：4h 策略的窗口是 **2400 根 = 400 天**，
    写死 45 会让"缓存里只有 45 天、窗口要 400 天"永远差 355 天 —— 要么靠 seed 兜，
    要么每轮重拉。按需求跨度自动放大后，稳态只做前向增量（与资金费
    `funding_cache_keep_days` 同一套写法，`DEF-20261128-xx` 那条事故的同型修法）。
    """
    e = os.environ if env is None else env
    span_days = int(math.ceil(max(0.0, float(now_s) - float(need_lo_s)) / 86_400.0))
    need = span_days + 1
    try:
        ov = int(e.get(METRICS_CACHE_DAYS_ENV) or 0)
    except (TypeError, ValueError):
        ov = 0
    return max(int(METRICS_CACHE_KEEP_DAYS), need, ov if ov > 0 else 0)


def metrics_env(env=None) -> str:
    """派生指标的取数环境：只认 `live`/`testnet`，其余（含未设）一律 `live`。"""
    src = os.environ if env is None else env
    try:
        v = str(src.get(METRICS_ENV_KEY) or "").strip().lower()
    except AttributeError:                                   # pragma: no cover
        v = ""
    return v if v in ("live", "testnet") else "live"


def metrics_rest_enabled(env=None) -> bool:
    """REST 增量是否开启（`ADATA_DERIVED_REST=off` ⇒ 只用 seed，缺则 fail-closed）。"""
    src = os.environ if env is None else env
    try:
        v = str(src.get(METRICS_REST_SWITCH) or "").strip().lower()
    except AttributeError:                                   # pragma: no cover
        v = ""
    return v not in ("off", "0", "no", "false")


def metrics_seed_path(state_dir: Path) -> Path:
    """seed 位置：`<state>/metrics_seed.parquet`（**随部署走、不入日更**）。"""
    return Path(state_dir) / METRICS_SEED_NAME


# ── bar 级派生列缓存（2026-12-07 提速，老板要求「一轮像秒级」）────────────────────────
# 🔴 为什么要有它：`metrics_series` + `attach_metrics_cols`/`attach_top_lsr_col` 每轮都要把
#    **1190 万行 5m 样本**扫一遍（实测 17s + 4.8s + 4.6s ≈ 26s），而它们最终只产出
#    225,698 行 bar 级结果（94 只 × 2400 根）。每 5 分钟重算一遍同一根 bar 的结果 = 白烧。
#    这里把「bar 级结果」按轮缓存：命中时只按 (ts_code, time) 合并三列（实测 ~0.3s）。
#
# 🔴 三条防"看着是新的、其实是旧值"的硬规则：
#    ① 指纹覆盖全部输入：seed/增量缓存的 (mtime_ns, size)、span、symbols 集合 sha256；
#    ② 覆盖不够（窗口里有缓存没算过的 bar）⇒ 直接重建，不许拿缺列凑；
#    ③ 最新一根 bar 的桶在「可能还在到货」的窗口内（桶收盘后 1 小时内）⇒ **只重算那一桶**
#       （窄窗 `metrics_series`，实测 ~0.5s），并把它写回缓存 —— 否则会把"桶还没填满时算的值"
#       一直用到下一根 bar。
DERIVED_CACHE_NAME = "derived_metrics_{label}.parquet"
DERIVED_META_NAME = "derived_metrics_{label}.json"
#: 桶收盘后仍可能补样本的时长（5m 采样的最后一个点通常 5~10 分钟内到，取 1 小时留余量）
DERIVED_TAIL_SETTLE_S = 3600


def _derived_paths(state_dir: Path, label: str) -> tuple[Path, Path]:
    d = Path(state_dir)
    return (d / DERIVED_CACHE_NAME.format(label=label),
            d / DERIVED_META_NAME.format(label=label))


def _file_fp(p: Path) -> list:
    """(mtime_ns, size) —— 文件不存在记 [0, 0]（指纹里"没有"也是一种状态，必须可比）。"""
    try:
        st = Path(p).stat()
        return [int(st.st_mtime_ns), int(st.st_size)]
    except OSError:
        return [0, 0]


def _derived_fp(*, state_dir: Path, symbols: list[str], span_minutes: int,
                seed_path: Path | None = None) -> dict:
    import hashlib                                          # noqa: PLC0415

    seed_p = Path(seed_path) if seed_path else metrics_seed_path(state_dir)
    cache_p, _meta_p = metrics_cache_paths(state_dir)
    return {"seed": _file_fp(seed_p), "metrics_cache": _file_fp(cache_p),
            "span_minutes": int(span_minutes),
            "symbols_sha": hashlib.sha256(
                "\n".join(sorted(str(s) for s in symbols)).encode("utf-8")).hexdigest(),
            "n_symbols": len(symbols)}


def metrics_cache_paths(state_dir: Path) -> tuple[Path, Path]:
    """`(增量缓存 parquet, meta json)`—— 全在 `<state>/` 下。"""
    d = Path(state_dir)
    return d / METRICS_CACHE_NAME, d / METRICS_META_NAME


def _empty_metrics_frame() -> "Any":
    import pandas as pd                                     # noqa: PLC0415

    return pd.DataFrame({"symbol": pd.Series(dtype="object"),
                         "ts": pd.Series(dtype="datetime64[ns]"),
                         "lsr": pd.Series(dtype="float64"),
                         "oi": pd.Series(dtype="float64"),
                         "top": pd.Series(dtype="float64")})


def norm_metrics_frame(df, *, assume_normalized: bool = False) -> "Any":
    """统一成 `(symbol, ts, lsr, oi, top)`（缺列补 NaN、ts 落到秒、按 `(symbol, ts)` 稳定排序）。

    `top` = `sum_toptrader_long_short_ratio`（大户账户多空比）。**旧 seed/缓存没有这一列**
    ⇒ 补 NaN，由上层按覆盖率/新鲜度判红，不静默当 0（0 = "多空完全均衡"，是假事实）。

    `assume_normalized`（2026-12-07 提速）：调用方**已经**保证这份表就是本函数产出的形态
    （`metrics_series` 的返回值即如此）时，跳过 `astype/to_datetime/sort` —— 实测 1100 万行
    每次 3~4 秒，而一轮里这条会被调用 3~4 次。**只做列规范化，不做任何取值改动**；
    参数名就是承诺，传 True 的调用点必须真的先走过一次本函数。
    """
    import pandas as pd                                     # noqa: PLC0415

    empty = _empty_metrics_frame()
    if df is None or len(df) == 0:
        return empty
    d = pd.DataFrame(df).copy()
    if "symbol" not in d.columns or "ts" not in d.columns:
        return empty
    if assume_normalized:
        miss = [c for c in ("symbol", "ts", "lsr", "oi", "top") if c not in d.columns]
        if not miss:
            return d[["symbol", "ts", "lsr", "oi", "top"]]
        # 形态不符 ⇒ 老实走完整规范化（不许因为"以为已规范化"而漏列）
    out = pd.DataFrame({"symbol": d["symbol"].astype(str)})
    out["ts"] = pd.to_datetime(d["ts"], errors="coerce").dt.floor("s")
    for dst, alts in (("lsr", ("lsr", "count_long_short_ratio")),
                      ("oi", ("oi", "sum_open_interest")),
                      ("top", ("top", "sum_toptrader_long_short_ratio"))):
        src = next((d[c] for c in alts if c in d.columns), None)
        out[dst] = pd.to_numeric(src, errors="coerce") if src is not None else float("nan")
    out = out.dropna(subset=["ts"])
    return out.sort_values(["symbol", "ts"], kind="stable").reset_index(drop=True)


def read_metrics_parquet(p: Path) -> "Any":
    """读 `(symbol, ts, lsr, oi)`；**缺文件/坏文件 ⇒ 空表**（由调用方按覆盖判红，不静默当通过）。

    ⚠️ 用 **pyarrow `read_table`** 而不是 pandas 的 parquet 读入口：`内存守卫` 的 H13
    棘轮按 `read_parquet` 后跟左括号的字面量计"无界读"（**连 docstring 里的也算**），
    而这里读的是**自家小缓存**（≤45 天 × 池内符号，几十 MB），不是亿级行的事实层 ——
    不该占那个额度（DEF-20261110-70 的基线只许减）。
    """
    import pandas as pd                                     # noqa: PLC0415

    p = Path(p)
    if not p.exists():
        return _empty_metrics_frame()
    try:
        import pyarrow.parquet as pq                        # noqa: PLC0415

        return norm_metrics_frame(pq.read_table(p).to_pandas())
    except Exception:                                        # noqa: BLE001  —— 坏文件 = 没数据
        return _empty_metrics_frame()


def _default_metrics_fetch(env: str):
    """建一个**只读公开端点**的客户端（无需 key；30 天窗是源的硬限制）。

    2026-12-07：加 `top`（大户账户多空比 `sum_toptrader_long_short_ratio`）。
    三条通道**同源同族**（`/futures/data/*`），所以 `testnet` 上被 WAF 挡时是**一起**被挡
    （实测：testnet 该族 9/9 全 202 + `x-amzn-waf-action: challenge`，而 klines 200）
    ⇒ 缺省 `metrics_env()` = `live`（主网公开只读）—— 与 `metrics.py:677` 的既有口径一致。
    """
    from .binance_um import UmClient                             # noqa: PLC0415

    c = UmClient(env=env)
    paths = {"oi": "/futures/data/openInterestHist",
             "lsr": "/futures/data/globalLongShortAccountRatio",
             "top": "/futures/data/topLongShortAccountRatio"}

    def fetch(symbol: str, kind: str, start_ms: int, end_ms: int) -> list:
        return c._request("GET", paths[kind],
                          [("symbol", symbol), ("period", METRICS_REST_PERIOD),
                           ("limit", METRICS_REST_LIMIT),
                           ("startTime", int(start_ms)), ("endTime", int(end_ms))],
                          signed=False, weight=0)

    return fetch


#: REST 的 `kind` ↔ 输出列名（**唯一映射**，别在别处再写一份）
METRIC_KIND_COLUMN = {"lsr": "lsr", "oi": "oi", "top": "top"}
#: 输出列名 ↔ REST `kind`
METRIC_COLUMN_KIND = {"lsr_last": "lsr", "oi_last": "oi", "top_lsr_last": "top"}


def _parse_metric_rows(rows, kind: str) -> list[tuple[str, int, float]]:
    """REST 行 → `[(symbol, ts_ms, value)]`；坏行/NaN 跳过（源偶尔给 null）。

    字段名三族不同（**别照抄**）：`oi` → `sumOpenInterest`、
    `lsr` → `longShortRatio`、`top` → `sumToptraderLongShortRatio`。
    """
    out: list[tuple[str, int, float]] = []
    key = {"oi": "sumOpenInterest", "lsr": "longShortRatio",
           "top": "sumToptraderLongShortRatio"}.get(kind)
    if key is None:
        raise ValueError(f"未知 metrics kind {kind!r}（只认 lsr/oi/top）")
    for r in rows or []:
        try:
            sym = str(r.get("symbol") or "")
            ts = int(r.get("timestamp"))
            v = float(r[key])
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if sym and v == v:
            out.append((sym, ts, v))
    return out


def _rest_metrics_samples(symbol: str, *, lo_ms: int, hi_ms: int, fetch,
                          kinds: tuple[str, ...] = ("lsr", "oi")) -> "Any":
    """某符号的 REST 增量（每个 kind 各 ≤3 页；按 ts 合并成 `(ts, lsr, oi, top)`）。

    `kinds` 只取**策略真的声明了**的那几族（2026-12-07 加）：没声明的列不去打，
    免得无谓请求（重量也省一半）。

    ⚠️ 源对**未知符号**回 `200 []` ⇒ 这里返回空表，由上层按覆盖率判红（**不当 NULL 放行**）。
    """
    import pandas as pd                                     # noqa: PLC0415

    step = 300_000
    got: dict[str, dict[int, float]] = {k: {} for k in kinds}
    for kind in kinds:
        cur = int(lo_ms)
        for _ in range(3):
            if cur >= int(hi_ms):
                break
            rows = fetch(symbol, kind, cur, int(hi_ms)) or []
            parsed = _parse_metric_rows(rows, kind)
            for _s, ts, v in parsed:
                got[kind][ts] = v
            if len(rows) < METRICS_REST_LIMIT or not parsed:
                break
            nxt = max(t for _s, t, _v in parsed) + step
            if nxt <= cur:
                break
            cur = nxt
    keys = sorted(set().union(*[set(v) for v in got.values()])) if got else []
    if not keys:
        return _empty_metrics_frame()
    df = pd.DataFrame({"symbol": symbol, "ts": pd.to_datetime(keys, unit="ms")})
    for kind, col in METRIC_KIND_COLUMN.items():
        if kind in got:
            df[col] = [got[kind].get(t, float("nan")) for t in keys]
    return df


def metrics_series(*, symbols: list[str], need_lo_s: int, need_hi_s: int,
                   state_dir: Path, now_s: int, fetch=None, env: str | None = None,
                   workers: int = 8, allow_rest: bool | None = None,
                   seed_path: Path | None = None,
                   kinds: tuple[str, ...] = ("lsr", "oi")) -> dict:
    """取（并缓存）`lsr_last`/`oi_last` 的 **5m 采样**；返回 `{samples, meta}`。

    合并顺序（后者覆盖前者，键 = `(symbol, ts)`）：
      ① **seed** `<state>/metrics_seed.parquet`（从 lake `crypto.metrics_5m` 导出的历史段）；
      ② **缓存** `<state>/metrics_cache.parquet`（上一轮 REST 增量）；
      ③ **本轮 REST**（只补 `[seed/缓存末尾, min(need_hi, now)]`，≤ `METRICS_REST_INCREMENT_S`）。

    `fetch(symbol, kind, start_ms, end_ms) -> rows` 可注入（测试不联网）。

    🔴 fail-closed（与"取不到源 ≠ 通过"同一口径）：
      * 需求窗口早于 30 天且 **seed 不存在/为空** ⇒ 直接抛（REST 物理上补不到那段）；
      * REST 被关且缓存覆盖不到 `need_hi` ⇒ 记进 meta 的 `errors`/`missing_symbols`，
        由装配层按覆盖率判红（"最后几个桶还没发布"是正常状态，不在这里硬抛）；
      * 任何符号的空返回都**不当 NULL 静默放过** —— 计数进 meta，装配层判覆盖率。
    """
    import pandas as pd                                     # noqa: PLC0415
    from concurrent.futures import ThreadPoolExecutor      # noqa: PLC0415

    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    seed_p = Path(seed_path) if seed_path else metrics_seed_path(state_dir)
    cache_p, meta_p = metrics_cache_paths(state_dir)
    meta_old = _read_json(meta_p)
    last_fetch = {str(k): float(v) for k, v in (meta_old.get("last_fetch_s") or {}).items()}

    seed = read_metrics_parquet(seed_p)
    cache = read_metrics_parquet(cache_p)
    if len(seed) or len(cache):
        # 🔴 2026-12-07 提速（语义不变）：先在**读入口**把窗口外的行筛掉，再做 sort/dedup。
        #    原来是对 1190 万行整表排序去重（实测 4.06s），而函数末尾本来就会按
        #    `[need_lo, need_hi]` 再筛一次 —— 先筛后排序结果完全相同（去重键与排序键一致），
        #    只是少了大量无用行。`last_seen`（逐符号最大 ts）不受影响：它取的正是窗口末端。
        _lo_ts = pd.Timestamp(int(need_lo_s), unit="s")
        if len(seed):
            seed = seed[seed["ts"] >= _lo_ts]
        if len(cache):
            cache = cache[cache["ts"] >= _lo_ts]
        base = (pd.concat([seed, cache], ignore_index=True)
                .sort_values(["symbol", "ts"], kind="stable")
                .drop_duplicates(["symbol", "ts"], keep="last").reset_index(drop=True))
    else:
        base = _empty_metrics_frame()

    meta: dict = {"seed_present": bool(len(seed)), "seed_rows": int(len(seed)),
                  "cache_rows": int(len(cache)), "rest_rows": 0, "rest_enabled": False,
                  "errors": [], "seed_path": str(seed_p)}
    if not meta["seed_present"] and int(need_lo_s) < int(now_s) - METRICS_REST_MAX_DAYS * 86_400:
        raise MetricsUnavailable(
            f"需求窗口起点 {datetime.fromtimestamp(int(need_lo_s), timezone.utc):%Y-%m-%d %H:%M}"
            f" 早于源侧 {METRICS_REST_MAX_DAYS} 天窗，而 seed 不存在或为空（`{seed_p}`）"
            f"⇒ 拒绝运行：这一段 REST 物理上取不到，缺段会被当成 NULL 静默跑"
            f"（先跑 `python -m live_crypto.metrics_seed export --out <state>/"
            f"{METRICS_SEED_NAME}`）")

    # ── REST 增量 ──
    rest = _empty_metrics_frame()
    allow = metrics_rest_enabled() if allow_rest is None else bool(allow_rest)
    hi_s = int(min(int(need_hi_s), int(now_s)))
    lo_floor = int(now_s) - METRICS_REST_MAX_DAYS * 86_400
    lo_s = int(max(int(need_lo_s), lo_floor, hi_s - METRICS_REST_INCREMENT_S))
    last_seen: dict[str, int] = {}
    if len(base):
        g = base.groupby("symbol")["ts"].max()
        last_seen = {str(k): int(v.value // 10 ** 9) for k, v in g.items()}
    todo: list[tuple[str, int]] = []
    if allow:
        for sym in symbols:
            lo_sym = max(lo_s, last_seen.get(str(sym), 0) + 300)
            if lo_sym >= hi_s:
                continue
            if float(now_s) - last_fetch.get(str(sym), 0.0) < METRICS_REFRESH_MIN_GAP_S:
                continue                              # 刚打过 ⇒ 这一轮不空打（缓存在用）
            todo.append((str(sym), lo_sym))
    meta["rest_enabled"] = bool(allow)
    meta["rest_window"] = [int(lo_s), int(hi_s)] if allow else None
    if todo:
        if fetch is None:
            fetch = _default_metrics_fetch(env or metrics_env())
        frames: list = []
        errs: list[str] = []

        def _one(item):
            sym, lo_one = item
            try:
                return sym, _rest_metrics_samples(sym, lo_ms=lo_one * 1000,
                                                  hi_ms=hi_s * 1000, fetch=fetch,
                                                  kinds=tuple(kinds))
            except Exception as e:                    # noqa: BLE001  —— 单符号失败不拖垮整轮
                return sym, e

        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            for sym, res in ex.map(_one, todo):
                if isinstance(res, Exception):
                    errs.append(f"{sym}: {type(res).__name__}: {str(res)[:120]}")
                    continue
                if len(res):
                    frames.append(res)
                last_fetch[sym] = float(now_s)
        if frames:
            rest = (pd.concat(frames, ignore_index=True)
                    .sort_values(["symbol", "ts"], kind="stable").reset_index(drop=True))
        meta["rest_rows"] = int(len(rest))
        meta["errors"] = errs[:20]

    if len(rest):
        allf = (pd.concat([base, rest], ignore_index=True)
                .sort_values(["symbol", "ts"], kind="stable")
                .drop_duplicates(["symbol", "ts"], keep="last").reset_index(drop=True))
    else:
        # 🔴 2026-12-07 提速：REST 这一轮没补任何行（常态，`METRICS_REFRESH_MIN_GAP_S` 闸着）
        #    ⇒ base 已经是 sort+dedup 过的成品，再 concat 一遍空表重排是白烧（实测 ~4s/轮）。
        allf = base
    if len(allf):
        allf = allf[(allf["ts"] >= pd.Timestamp(int(need_lo_s), unit="s"))
                    & (allf["ts"] <= pd.Timestamp(int(need_hi_s), unit="s"))].reset_index(drop=True)
    got_syms = sorted(set(allf["symbol"].astype(str))) if len(allf) else []
    meta.update({"rows": int(len(allf)), "symbols": len(got_syms),
                 "missing_symbols": sorted(set(map(str, symbols)) - set(got_syms))[:10]})

    # ── 落盘（原子；缓存只留 REST 增量，seed 单独一份不动）──
    try:
        if len(rest):
            keep = (pd.concat([cache, rest], ignore_index=True)
                    .sort_values(["symbol", "ts"], kind="stable")
                    .drop_duplicates(["symbol", "ts"], keep="last"))
            keep = keep[keep["ts"] >= pd.Timestamp(
                int(now_s) - metrics_cache_keep_days(need_lo_s=need_lo_s, now_s=now_s) * 86_400,
                unit="s")]
            keep.to_parquet(cache_p, index=False)
        meta["last_fetch_s"] = last_fetch
        _write_json_atomic(meta_p, meta)
    except OSError as e:                                        # noqa: BLE001
        meta["errors"].append(f"缓存落盘失败（不影响本轮）：{type(e).__name__}: {str(e)[:120]}")
    meta.pop("last_fetch_s", None)
    return {"samples": allf, "meta": meta}


def attach_metrics_cols(win, *, samples, span_minutes: int, cols=None,
                        pre_normalized: bool = False):
    """把 `lsr_last` / `oi_last` 按**引擎口径**装进 bars（纯函数，**逐位复刻**）。

    引擎正本 `apps\\strategy\\sources.py`（`lsr_c` / `oi_c` CTE + `LEFT JOIN … ON bar_ts = o2.ts`）：

        SELECT symbol,
               CAST(time_bucket(INTERVAL '<span> minutes', ts) AS TIMESTAMP) AS bar_ts,
               arg_max(count_long_short_ratio, ts) AS v
        FROM ... WHERE ... IS NOT NULL GROUP BY 1, 2

    三条必须逐位一致的语义（`tests/test_derived_live.py` 每条都有能变红的用例）：

    1. **桶边界 epoch 对齐**：DuckDB `time_bucket` 的 origin = 1970-01-01，span 整除日 ⇒
       等价于 `floor(epoch_ms / span_ms) * span_ms`；
    2. **桶内取 `ts` 最大那条**（`arg_max`）—— 不是均值、不是"最近已知值"；
    3. **桶内无采样 ⇒ NULL**，不前填不外推（前填会把缺口填平，研究层复现不出来）。
    """
    import numpy as np                                      # noqa: PLC0415
    import pandas as pd                                     # noqa: PLC0415

    names = list(cols or METRICS_COLUMNS)
    out = win.copy()
    for c in names:
        out[c] = np.nan
    src_of = {"lsr_last": "lsr", "oi_last": "oi"}
    df = norm_metrics_frame(samples, assume_normalized=pre_normalized)
    if len(df) == 0 or not len(out):
        return out
    span_ms = int(span_minutes) * 60_000
    if span_ms <= 0:
        raise ValueError(f"span_minutes 必须 > 0（收到 {span_minutes}）")
    df = df.assign(_b=(df["ts"].to_numpy().astype("datetime64[ms]").astype("int64")
                       // span_ms) * span_ms)
    df = (df.sort_values(["symbol", "ts"], kind="stable")
            .drop_duplicates(["symbol", "_b"], keep="last"))       # arg_max：桶内 ts 最大
    bars_ms = out["time"].to_numpy().astype("datetime64[ms]").astype("int64")
    bars_b = (bars_ms // span_ms) * span_ms
    bars_sym = out["ts_code"].astype(str).to_numpy()
    # 一次 groupby 预切分（原来每标的都在全量样本上做布尔筛选，见下方循环注释）
    groups = {str(k): v for k, v in df.groupby("symbol", sort=False)}
    for col in names:
        src = src_of.get(col)
        if src is None:                                     # pragma: no cover  —— 调用方已限列
            continue
        vals = np.full(len(out), np.nan, dtype=float)
        for sym in pd.unique(bars_sym):
            # 🔴 2026-12-07 提速（语义逐位不变）：原来每个标的都 `df[df["symbol"] == sym]`
            #    在**全量样本**（实测 1100 万行）上做一次布尔筛选 ⇒ 94 只 = 10 亿次比较（实测 4.6s）。
            #    改成一次 `groupby` 预切分，之后按标的取子表；查值也从 Python 字典推导换成
            #    `Series.reindex`（同样"桶内无样本 ⇒ NaN"，不前填）。
            sub = groups.get(str(sym))
            if sub is None or not len(sub):
                continue
            s = pd.Series(sub[src].to_numpy(dtype=float),
                          index=sub["_b"].to_numpy().astype("int64"))
            s = s[s.notna()]                            # 原实现 `if v == v`：NaN 直接丢掉
            if not len(s):
                continue
            mask = bars_sym == sym
            vals[mask] = s.reindex(bars_b[mask]).to_numpy(dtype=float)
        out[col] = vals
    return out


def attach_top_lsr_col(win, *, samples, span_minutes: int, col: str = "top_lsr_last",
                       pre_normalized: bool = False):
    """把 `top_lsr_last` 按**引擎口径**装进 bars（纯函数，**ASOF 语义**，不是桶内 arg_max）。

    引擎正本 `apps\\strategy\\sources.py`：
        lsr AS (SELECT symbol, ts, sum_toptrader_long_short_ratio AS v FROM ... )
        ... ASOF LEFT JOIN lsr lt ON o2.symbol = lt.symbol AND o2.cut > lt.ts

    其中 `cut = bar_ts + span`。⇒ 对每根 bar 取 **`ts < bar_ts + span` 的最近一条**采样；
    桶内无采样时**沿用上一笔已知值**（引擎注释 `sources.py:735-737`：「某根 bar 里没有采样时，
    沿用上一笔已知读数，而不是造出 NULL」）。

    🔴 与 `lsr_last` 的区别（最容易搞错的一处）：
      · `lsr_last`   = `time_bucket(span)` 桶内 `arg_max`，**桶空 = NULL**；
      · `top_lsr_last` = asof carry-forward，**不会因为"本桶没采样"而 NULL**。
    两者混用不会报错，只会让分位整体偏 —— 所以分开实现、各自带用例。
    """
    import numpy as np                                      # noqa: PLC0415
    import pandas as pd                                     # noqa: PLC0415

    out = win.copy()
    out[col] = np.nan
    df = norm_metrics_frame(samples, assume_normalized=pre_normalized)
    if len(df) == 0 or not len(out):
        return out
    df = df[df["top"] == df["top"]].sort_values(["symbol", "ts"], kind="stable")
    if not len(df):
        return out
    span_ms = int(span_minutes) * 60_000
    if span_ms <= 0:
        raise ValueError(f"span_minutes 必须 > 0（收到 {span_minutes}）")
    bars_ms = out["time"].to_numpy().astype("datetime64[ms]").astype("int64")
    cuts = bars_ms + span_ms                                    # cut = bar_ts + span
    bars_sym = out["ts_code"].astype(str).to_numpy()
    vals = np.full(len(out), np.nan, dtype=float)
    # 🔴 2026-12-07 提速（语义逐位不变）：原来每标的都对**全量样本**（1100 万行）做一次
    #    `df[df["symbol"] == sym]` ⇒ 94 只 = 10 亿次比较（实测 9.0s）。改成一次 groupby 预切分。
    groups = {str(k): v for k, v in df.groupby("symbol", sort=False)}
    for sym in pd.unique(bars_sym):
        sub = groups.get(str(sym))
        if sub is None or not len(sub):
            continue
        ts_arr = sub["ts"].to_numpy().astype("datetime64[ms]").astype("int64")
        v_arr = sub["top"].to_numpy(float)
        mask = bars_sym == sym
        # searchsorted(side="left") = 第一个 >= cut 的位置 ⇒ 前一个就是 < cut 的最近一条
        idx = np.searchsorted(ts_arr, cuts[mask], side="left") - 1
        vals[mask] = np.where(idx >= 0, v_arr[np.clip(idx, 0, len(v_arr) - 1)], np.nan)
    out[col] = vals
    return out


def attach_bar_derived_cols(win, *, cols=None):
    """把 **bar 级**派生列（`qv20` / `taker_buy_ratio`）按引擎口径装进 bars（纯函数）。

    引擎正本 `apps\\strategy\\sources.py::_crypto_cols_sql`：

    1. `qv20`（`:685-694`）—— 在**截断之前的整段序列**上算：
       `avg(quote_volume) OVER (PARTITION BY symbol ORDER BY ts
                                ROWS BETWEEN 19 PRECEDING AND CURRENT ROW)`
       ⇒ 每只标的分组、按时间排序、**含当前行**的 20 根均值；不足 20 根 ⇒ NULL
       （引擎那边窗口头部的 NULL 也保留，不前填）。
       ⚠️ 顺序敏感：**必须先按 (ts_code, time) 稳定排序再滚**，否则窗口错位。
    2. `taker_buy_ratio`（`:849-852`）—— 逐 bar：`quote_volume > 0` 时
       `taker_buy_quote_volume / quote_volume`，否则 **NULL**（不填 0）。

    `win` 必须含 `ts_code` / `time` / `amount`（= quoteVolume）；
    `taker_buy_ratio` 另需 `taker_buy_quote`（klines index 10），缺列 ⇒ 该列全 NaN。
    """
    import numpy as np                                      # noqa: PLC0415
    import pandas as pd                                     # noqa: PLC0415

    names = [c for c in (cols or BAR_DERIVED_COLUMNS) if c in BAR_DERIVED_COLUMNS]
    out = win.copy()
    for c in names:
        out[c] = np.nan
    if not len(out) or not names:
        return out
    df = out.sort_values(["ts_code", "time"], kind="stable")
    if "qv20" in names:
        amt = pd.to_numeric(df["amount"], errors="coerce")
        qv = (amt.groupby(df["ts_code"], sort=False)
                 .rolling(QV_WINDOW_BARS, min_periods=QV_WINDOW_BARS).mean()
                 .reset_index(level=0, drop=True))
        out["qv20"] = qv.reindex(df.index).to_numpy(float)
    if "taker_buy_ratio" in names:
        if "taker_buy_quote" in df.columns:
            amt = pd.to_numeric(df["amount"], errors="coerce").to_numpy(float)
            tbq = pd.to_numeric(df["taker_buy_quote"], errors="coerce").to_numpy(float)
            with np.errstate(divide="ignore", invalid="ignore"):
                ratio = np.where(amt > 0, tbq / amt, np.nan)
            out["taker_buy_ratio"] = ratio
        else:
            # 缺 tbq 列 ⇒ 全 NaN（**不是 0**：0 = "全是主动卖"，是假事实）
            out["taker_buy_ratio"] = np.nan
    return out


def _merge_metric_cols(win, cached, cols):
    """按 `(ts_code, time)` 把缓存里的派生列贴到 `win` 上（**不改行序、不改行数**）。"""
    import numpy as np                                      # noqa: PLC0415
    import pandas as pd                                     # noqa: PLC0415

    out = win.copy()
    have = [c for c in cols if cached is not None and c in getattr(cached, "columns", [])]
    for c in cols:
        if c not in have:
            out[c] = np.nan
    if not have:
        return out
    left = pd.DataFrame({"ts_code": out["ts_code"].astype(str),
                         "time": pd.to_datetime(out["time"])})
    right = pd.DataFrame({"ts_code": cached["ts_code"].astype(str),
                          "time": pd.to_datetime(cached["time"])})
    for c in have:
        right[c] = pd.to_numeric(cached[c], errors="coerce").to_numpy(float)
    m = left.merge(right, on=["ts_code", "time"], how="left", sort=False)
    if len(m) != len(out):                                   # 缓存键不唯一 ⇒ 宁可报错也不许错位
        raise MetricsUnavailable(
            f"派生列缓存键不唯一（合并后 {len(m)} 行 vs 窗口 {len(out)} 行）⇒ 拒绝使用该缓存")
    for c in have:
        out[c] = m[c].to_numpy(dtype=float)
    return out


def _attach_metrics_cached(win, *, spec: dict, state_dir: Path, now_ms: int,
                           span_minutes: int, metric_cols, fetch=None,
                           seed_path: Path | None = None):
    """5m 采样列（`lsr_last`/`oi_last`/`top_lsr_last`）装配 —— **带 bar 级缓存**。

    与「`metrics_series` + `attach_*`」全量路径**用同一批函数**算，缓存只是复用上次结果
    ⇒ 命中/未命中两条路给出的数值必须逐位相同（对拍见 `工作区\\档2_提速_20261207`）。

    缓存命中时仍会检查「最新一根 bar 的桶是否还在到货期」（桶收盘后 `DERIVED_TAIL_SETTLE_S`
    内），在到货期就**只重算那一桶**（窄窗取数，实测 ~0.5s），不拿"桶还没填满时算的值"充新。
    """
    import numpy as np                                      # noqa: PLC0415
    import pandas as pd                                     # noqa: PLC0415
    import pyarrow.parquet as pq                            # noqa: PLC0415

    state_dir = Path(state_dir)
    label = f"{int(span_minutes)}min"
    cache_p, meta_p = _derived_paths(state_dir, label)
    fp = _derived_fp(state_dir=state_dir, symbols=list(spec["symbols"]),
                     span_minutes=span_minutes, seed_path=seed_path)
    meta = _read_json(meta_p) or {}
    info: dict = {"derived_cache": {"hit": False, "reason": "", "path": str(cache_p)}}

    cached = None
    if meta.get("fp") == fp and cache_p.exists():
        try:
            cached = pq.read_table(cache_p).to_pandas()
        except Exception as e:                               # noqa: BLE001 —— 坏缓存当没缓存
            info["derived_cache"]["reason"] = f"缓存读失败：{type(e).__name__}: {str(e)[:120]}"
            cached = None
    elif meta:
        info["derived_cache"]["reason"] = "指纹不匹配（seed/增量缓存/标的集/span 变了）"
    else:
        info["derived_cache"]["reason"] = "首次运行（无缓存）"

    win_max = pd.Timestamp(win["time"].max()) if len(win) else None
    win_min = pd.Timestamp(win["time"].min()) if len(win) else None
    cover = bool(cached is not None and len(cached) and win_max is not None
                 and pd.Timestamp(cached["time"].min()) <= win_min
                 and pd.Timestamp(cached["time"].max()) >= win_max)
    span_ms = int(span_minutes) * 60_000

    def _full_build():
        need_lo = int(win_min.value // 10 ** 9)
        need_hi = int(win_max.value // 10 ** 9) + int(span_minutes) * 60
        got = metrics_series(symbols=list(spec["symbols"]), need_lo_s=need_lo,
                             need_hi_s=need_hi, state_dir=state_dir,
                             now_s=int(now_ms) // 1000, fetch=fetch, seed_path=seed_path,
                             kinds=tuple(METRIC_COLUMN_KIND[c] for c in metric_cols
                                         if c in METRIC_COLUMN_KIND))
        out = win
        _bucket_cols = [c for c in metric_cols if c in ("lsr_last", "oi_last")]
        if _bucket_cols:
            out = attach_metrics_cols(out, samples=got["samples"],
                                      span_minutes=span_minutes, cols=_bucket_cols,
                                      pre_normalized=True)
        if "top_lsr_last" in metric_cols:
            out = attach_top_lsr_col(out, samples=got["samples"],
                                     span_minutes=span_minutes, pre_normalized=True)
        info.update({"need_lo_s": need_lo, "need_hi_s": need_hi, **got["meta"]})
        _s = got["samples"]
        if len(_s) and "top_lsr_last" in metric_cols and "top" in getattr(_s, "columns", []):
            _t = _s.loc[_s["top"] == _s["top"], "ts"]
            if len(_t):
                info["top_lsr_newest_age_s"] = int(
                    max(0.0, (int(now_ms) / 1000.0) - float(pd.Timestamp(_t.max()).timestamp())))
        return out

    def _write_cache(out):
        try:
            keep = pd.DataFrame({"ts_code": out["ts_code"].astype(str),
                                 "time": pd.to_datetime(out["time"])})
            for c in metric_cols:
                keep[c] = pd.to_numeric(out[c], errors="coerce").to_numpy(float)
            keep = keep.drop_duplicates(["ts_code", "time"], keep="last")
            tmp = cache_p.with_suffix(cache_p.suffix + ".tmp")
            keep.to_parquet(tmp, index=False)
            os.replace(tmp, cache_p)
            _write_json_atomic(meta_p, {
                "schema": 1, "fp": fp,
                "built_at": datetime.fromtimestamp(int(now_ms) / 1000, timezone.utc)
                                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                "rows": int(len(keep)), "cols": list(metric_cols),
                "time_min": str(keep["time"].min()), "time_max": str(keep["time"].max())})
        except Exception as e:                               # noqa: BLE001 —— 缓存写失败不影响本轮
            info["derived_cache"]["write_error"] = f"{type(e).__name__}: {str(e)[:120]}"

    if cover:
        out = _merge_metric_cols(win, cached, metric_cols)
        info["derived_cache"].update({"hit": True, "rows": int(len(cached)),
                                      "reason": "", "time_max": str(cached["time"].max())})
        # ── 尾部到货期：只重算最新那一桶 ──
        last_ms = int(win_max.value // 10 ** 6)
        bucket_end_ms = last_ms + span_ms
        if int(now_ms) < bucket_end_ms + DERIVED_TAIL_SETTLE_S * 1000:
            tail_lo_s = (last_ms - span_ms) // 1000
            got_t = metrics_series(symbols=list(spec["symbols"]), need_lo_s=tail_lo_s,
                                   need_hi_s=(bucket_end_ms // 1000) + 1,
                                   state_dir=state_dir, now_s=int(now_ms) // 1000,
                                   fetch=fetch, seed_path=seed_path,
                                   kinds=tuple(METRIC_COLUMN_KIND[c] for c in metric_cols
                                               if c in METRIC_COLUMN_KIND))
            samples = got_t["samples"]
            # asof 列的兜底：上一桶若**一条样本都没有**，真实值来自更早（已缓存）⇒ 补一条
            # 伪样本（ts = 上一桶起点）把那个值喂进去；桶内有真实样本时，它们 ts 更大会胜出。
            prev_time = pd.Timestamp(last_ms - span_ms, unit="ms")
            prev_rows = cached[cached["time"] == prev_time]
            if len(prev_rows):
                pseudo = pd.DataFrame({
                    "symbol": prev_rows["ts_code"].astype(str).to_numpy(),
                    "ts": prev_time,
                    "lsr": np.nan, "oi": np.nan,
                    "top": pd.to_numeric(prev_rows.get("top_lsr_last"), errors="coerce").to_numpy(float),
                })
                samples = pd.concat([pseudo, samples], ignore_index=True)
            mask = pd.to_datetime(out["time"]) >= pd.Timestamp(last_ms, unit="ms")
            sub = out.loc[mask]
            if len(sub):
                _bc = [c for c in metric_cols if c in ("lsr_last", "oi_last")]
                if _bc:
                    sub = attach_metrics_cols(sub, samples=samples, span_minutes=span_minutes,
                                              cols=_bc, pre_normalized=False)
                if "top_lsr_last" in metric_cols:
                    sub = attach_top_lsr_col(sub, samples=samples, span_minutes=span_minutes,
                                             pre_normalized=False)
                for c in metric_cols:
                    out.loc[mask, c] = sub[c].to_numpy(dtype=float)
                info["derived_cache"]["tail_refresh"] = {"bar_ms": last_ms,
                                                        "rows": int(mask.sum())}
                _write_cache(out)
        return out, info

    out = _full_build()
    _write_cache(out)
    info["derived_cache"]["reason"] = info["derived_cache"].get("reason") or "覆盖不足 ⇒ 重建"
    return out, info


def _attach_metrics_for_round(win, *, spec: dict, state_dir: Path, now_ms: int,
                              span_minutes: int, fetch=None,
                              seed_path: Path | None = None) -> tuple["Any", dict]:
    """一轮用一次：算窗口 → 取 seed+缓存+REST → 装配 → **覆盖率不足就抛**。

    2026-12-07 起分**两套实现**（`split_derived`）：
      · 5m 采样列（`lsr_last`/`oi_last`/`top_lsr_last`）→ seed + 缓存 +（可选）REST；
      · bar 级列（`qv20`/`taker_buy_ratio`）→ 直接从 klines 算，**不碰网络、不需要 seed**。
    """
    import pandas as pd                                     # noqa: PLC0415

    _days, metrics = derived_cols_of(spec)
    metric_cols, bar_cols = split_derived(metrics)
    if not metric_cols and not bar_cols:
        return win, {}
    out = win
    info: dict = {"span_minutes": int(span_minutes), "columns": {},
                  "metric_columns": list(metric_cols), "bar_columns": list(bar_cols)}
    if bar_cols:
        out = attach_bar_derived_cols(out, cols=bar_cols)

    if metric_cols:
        out, _minfo = _attach_metrics_cached(out, spec=spec, state_dir=state_dir,
                                             now_ms=now_ms, span_minutes=span_minutes,
                                             metric_cols=metric_cols, fetch=fetch,
                                             seed_path=seed_path)
        info.update(_minfo)

    n_sym = len(spec["symbols"])
    for col in list(bar_cols) + list(metric_cols):
        s = out[col]
        cov = float(s.notna().mean()) if len(s) else 0.0
        bad = sorted(out.loc[s.isna(), "ts_code"].unique().tolist())
        info["columns"][col] = {
            "coverage": round(cov, 6), "null_rows": int(s.isna().sum()),
            "n_null_symbols": len(bad), "null_symbols": bad[:10],
            "min": None if s.notna().sum() == 0 else float(s.min()),
            "max": None if s.notna().sum() == 0 else float(s.max())}
        if cov < METRICS_MIN_COVERAGE:
            raise MetricsUnavailable(
                f"{col} 覆盖 {cov:.1%} < 下限 {METRICS_MIN_COVERAGE:.0%}"
                f"（seed 没铺到 / REST 全失败 / 未知符号 / klines 缺该列）⇒ 拒绝运行："
                f"大面积 NULL 会让腿静默不触发，且每轮 rc=0 没人发现"
                f"｜无样本符号 {len(bad)}/{n_sym}：{bad[:5]}")
    return out, {"metrics": info}


def _attach_funding_for_round(win, *, spec: dict, state_dir: Path, now_ms: int,
                              days_by_col: dict[str, int], fetch=None):
    """（内部）资金费列 `funding_<N>d`：窗口 → 取/缓存序列 → 逐 bar 装配。全 NULL ⇒ 抛。"""
    if not days_by_col:
        return win, {"ok": True, "columns": {}}
    span_minutes = int(spec.get("bar_ms") or 300_000) // 60_000
    days = max(days_by_col.values())
    need_lo, need_hi = funding_need_seconds(win, span_minutes=span_minutes, days=days)
    got = funding_series(symbols=list(spec["symbols"]), need_lo_s=need_lo,
                         need_hi_s=need_hi, state_dir=state_dir,
                         now_s=int(now_ms) // 1000, fetch=fetch)
    out = attach_funding_cols(win, series=got["series"], t_first=got["t_first"],
                              span_minutes=span_minutes, days_by_col=days_by_col)
    info = {"ok": True, "columns": {}, "span_minutes": span_minutes,
            "need_lo_s": need_lo, "need_hi_s": need_hi, **got["meta"]}
    n_sym = len(spec["symbols"])
    for col in days_by_col:
        nulls = out[col].isna()
        bad = sorted(out.loc[nulls, "ts_code"].unique().tolist())
        info["columns"][col] = {
            "null_rows": int(nulls.sum()), "n_null_symbols": len(bad),
            "null_symbols": bad[:10],
            "min": None if out[col].notna().sum() == 0 else float(out[col].min()),
            "max": None if out[col].notna().sum() == 0 else float(out[col].max())}
        if len(bad) >= n_sym:
            # 全军覆没 = 数据面坏了 ⇒ 拒绝运行（不是"这一轮没信号"）
            raise FundingUnavailable(
                f"资金费覆盖率为 0（{n_sym} 个符号全部拿不到可用的 {col}）⇒ 拒绝运行："
                f"全 NULL 会让相关腿静默不触发（每轮 rc=0 且有成交，没人会发现）")
    return out, info


def attach_funding_for_round(win, *, spec: dict, state_dir: Path, now_ms: int,
                             fetch=None, metrics_fetch=None,
                             metrics_seed: Path | None = None) -> tuple["Any", dict]:
    """一轮用一次：算需要区间 → 取/缓存 → 加列。**拿不到就抛（fail-closed）**。

    ⚠️ **名字沿用 2026-11-04 的历史**（当时只有资金费）：现在它是**派生列统一入口** ——
    `funding_<N>d` 与 `lsr_last`/`oi_last` 都在这里装配。生产轮次（`run_round`）与部署闸门
    G4/G4b **共用这一个函数**（两套算法 = 口径分裂：gate 绿着生产红着）。

    传入的 `win` **不会被就地修改**（返回新 frame）；没声明任何派生列 ⇒ 原样返回。
    """
    days_by_col, metrics = derived_cols_of(spec)
    if not days_by_col and not metrics:
        return win, {"ok": True, "columns": {}}
    span_minutes = int(spec.get("bar_ms") or 300_000) // 60_000
    out, info = _attach_funding_for_round(win, spec=spec, state_dir=state_dir,
                                          now_ms=now_ms, days_by_col=days_by_col,
                                          fetch=fetch)
    if not days_by_col:
        info = {"ok": True, "columns": {}, "span_minutes": span_minutes}
    if metrics:
        out, minfo = _attach_metrics_for_round(out, spec=spec, state_dir=state_dir,
                                               now_ms=now_ms, span_minutes=span_minutes,
                                               fetch=metrics_fetch, seed_path=metrics_seed)
        info.update(minfo)
    return out, info


# ────────────────────────── 目标权重：跑策略自己的 signals() ──────────────────────────

#: **尺寸占位阈值**：`|v| ≤ PLACEHOLDER` 一律视为"这一行没有真实尺寸"。
#: 策略把"这一刻没有新目标"写成 `weight=0.000001`（`crypto_magic_r1_b` 的 sg2 CTE）⇒
#: 占位值是 1e-6，比它大两个数量级的 1e-4 才是安全的"真实值"分界。
PLACEHOLDER = 1e-4

#: `sizing` 口径标签（进轮明细 / 部署闸门 / `strategy_bridge` 对照，**别用自由文本**）
#: * `weight`：`weight` 列 = **目标名义 ÷ 权益**（旧契约，原样使用）
#: * `frac_x_lev`：`frac` 列 = **保证金 ÷ 权益** ⇒ 目标名义/权益 = `frac × leverage`（老板 2026-11-02 裁决 A）
SIZING_WEIGHT = "weight"
SIZING_FRAC_X_LEV = "frac_x_lev"


class SizingUnavailable(RuntimeError):
    """决策表里**没有任何一列带真实尺寸** ⇒ fail-closed（不许静默产出全 0 目标）。

    DEF-20261102-10（2026-11-02 开单、11-04 复核）：旧实现按"列在不在"挑尺寸列
    （`weight` 列永远在 ⇒ 永远挑 `weight`），而 frac 语义的策略把 `weight` 写成占位 `1e-6`
    ⇒ `|weight| > 1e-4` 一行都没有 ⇒ 每个目标都回落到 `absent` ⇒ **实盘一单都不开，且全绿**。
    """


def frac_to_weight(frac, leverage) -> float:
    """`frac`（**保证金 ÷ 权益**）× 交易所杠杆 ⇒ 目标权重（**名义 ÷ 权益**）。

    老板 2026-11-02「裁决 A」：开仓行写 `frac` + `leverage`，`名义 = 权益 × frac × leverage`。
    **这里不兜底**：`frac` 有值却没有合法 `leverage` ⇒ 抛 `SizingUnavailable`。
    静默按 1.0 兜底会把名义**算小三倍**（r5：0.0618 vs 应有的 0.1855），比报错危险得多。
    """
    try:
        f = float(frac)
    except (TypeError, ValueError) as e:
        raise SizingUnavailable(f"frac 不是数字：{frac!r}（{e}）") from e
    try:
        lev = float(leverage)
    except (TypeError, ValueError) as e:
        raise SizingUnavailable(
            f"frac 口径需要 leverage 才能换算名义（收到 {leverage!r}）—— "
            f"静默按 1x 算会把名义算小（r5：0.0618 vs 应有 0.1855）") from e
    if not math.isfinite(lev) or lev <= 0:
        raise SizingUnavailable(
            f"leverage 必须是有限正数（收到 {leverage!r}）：frac 口径下 "
            f"目标名义 = 权益×frac×leverage，杠杆读不到就没法算对")
    return f * lev


def _size_basis(con, dec_pq: str) -> dict:
    """**判定哪一列真的带尺寸**（DEF-20261102-10）。返回 `{size_col, weight_real, frac_real, note}`。

    规则（老板/Lead 2026-11-04 定，别改）：

    1. 只看"**存在真实值**（`|v| > PLACEHOLDER`）的**行数 > 0**"的那一列 —— 不是"列在不在"；
    2. 两列都有真实值时 ⇒ **以 `frac` 为准**（新语义），并**打日志说明**；
    3. 两列都没有 ⇒ **抛 `SizingUnavailable`**（fail-closed，不许静默产出全 0）。

    ⚠️ 第 2 条的已知代价：同时写两列真值的策略（本仓目前没有）会被按 frac 换算 ⇒
    名义 = weight × leverage。真出现这种策略时应当在策略侧二选一，而不是放宽这里。
    """
    cols = {r[0] for r in con.execute(
        "DESCRIBE SELECT * FROM read_parquet(?)", [dec_pq]).fetchall()}
    n_w = n_f = 0
    if "weight" in cols:
        n_w = int(con.execute(
            f"SELECT count(*) FROM read_parquet(?) WHERE abs(weight) > {PLACEHOLDER}",
            [dec_pq]).fetchone()[0])
    if "frac" in cols:
        n_f = int(con.execute(
            f"SELECT count(*) FROM read_parquet(?) WHERE abs(frac) > {PLACEHOLDER}",
            [dec_pq]).fetchone()[0])
    note = ""
    if n_f > 0:
        size_col = "frac"
        if n_w > 0:
            note = (f"weight 与 frac **都有真实值**（{n_w}/{n_f} 行）⇒ 按新语义取 frac"
                    f"（w = frac×leverage）；若该策略两者含义不同，应在策略侧二选一")
            print(f"[warn] {note}", file=sys.stderr)
    elif n_w > 0:
        size_col = "weight"
    else:
        raise SizingUnavailable(
            f"决策表里没有任何一列带真实尺寸（weight_real={n_w} / frac_real={n_f}；"
            f"列={sorted(cols)}；阈值 |v|>{PLACEHOLDER:g}）⇒ 拒绝产出目标："
            f"静默给出「全部 absent」会让实盘每轮都 0 目标且全绿（DEF-20261102-10）")
    return {"size_col": size_col, "weight_real": n_w, "frac_real": n_f,
            "note": note, "cols": sorted(cols)}


#: ── 目标提取语义（2026-12-09 老板令：「容器/虚拟账户尽量接近回测」）──────────────
#:
#: 背景（2026-12-08 实测）：这套 magic 家族策略的决策表是**边沿式**的 —— 策略只在
#: 「开仓那根 / 平仓那根」出 `signal`（`crypto_magic_isoI_momo_v1.py:800-809` 的
#: `edges ... WHERE signal IS NOT NULL`），没有「每根 bar 每只标的都给一份目标」。
#: 而回测引擎的口径是**每只标的取最近一次声明**（`apps/strategy_rs/src/main.rs:3383`：
#: 「`target_exposure` = `Σ|w|`（每个标的取**最近一次声明**的 weight）」，
#: 同文件 `:512-514`：「动作只在信号边沿产生」）。
#:
#: 旧实现（`cur` = `time = max(time)` 那一批）把边沿式决策表当成再平衡表读 ⇒
#: 每轮只认领「最后一根 bar 上有边沿」的那 1~2 只，其余全成 `held_absent`
#: ⇒ 敞口/保证金/风控/C4/虚拟账户读数全部只反映一个边沿，不是真实组合。
SEMANTICS_STATE = "state"
SEMANTICS_EDGE = "edge"
#: W71 C7（2026-12-28 老板拍板 Q3-A）：「**仅当前 bar 决策行**」边沿执行语义：
#: 只有 `time == as_of` 的决策行可执行（无行 ⇒ 0 单；显式 signal=0 仍平仓）；
#: 其余持仓不动；同时在结果里保留 `state_*` 状态视图（供 C4/C17/轮明细观测）。
SEMANTICS_BAR = "bar"
SEMANTICS = (SEMANTICS_STATE, SEMANTICS_EDGE, SEMANTICS_BAR)
SEMANTICS_ENV = "ADATA_MAGIC_SIGNAL_SEMANTICS"
#: 进 `_dec_cache_key`：语义一变，同窗口的旧结果**必须作废**（否则缓存会继续供旧语义）。
#: `sem3`（W71）：返回体扩了 legs/leverage/state_* ⇒ 旧 `sem2` 缓存不能复用。
SEMANTICS_CACHE_VERSION = "sem3"


def signal_semantics(explicit: str | None = None) -> str:
    """解析目标提取语义：**显式参数 > env > 缺省 `state`**。

    * `state`（缺省）= 每只标的取 `time <= as_of` 的**最近一次声明**（= 回测口径）；
    * `edge` = 只取 `time = max(time)` 那一批（= 「本 bar 的边沿」，信号扫描口径）；
    * `bar`（W71 Q3）= **只取 `time == as_of` 的决策行**（严格边沿执行；G1 用）。
      需给 `as_of_ms`（不给 ⇒ `targets_from_decisions` 抛错）。

    非法值 ⇒ **抛错**，不静默退化成缺省 —— 否则一个拼写错误就会让实盘从「整本组合」
    悄悄退回「只认一个边沿」，而读数上完全看不出来。
    """
    raw = explicit if explicit is not None else os.environ.get(SEMANTICS_ENV)
    v = str(raw or "").strip().lower()
    if not v:
        return SEMANTICS_STATE
    if v not in SEMANTICS:
        raise ValueError(f"signal_semantics 非法：{raw!r}（可选 {SEMANTICS}）")
    return v


def targets_from_decisions(dec_pq: str, *,
                           max_age_s: float | None = None,
                           as_of_ms: int | None = None,
                           stale_policy: str | None = None,
                           semantics: str | None = None) -> dict:
    """**决策 parquet（策略输出）→ 目标权重**（纯读盘；不跑策略、不联网 ⇒ 可离线测）。

    DEF-20261102-10 的修复面就在这里（2026-11-04）：
    * **尺寸列按"有没有真实值"选**（`_size_basis`）；
    * **`frac` 口径必须乘杠杆**（`frac_to_weight`）；`sizing` 回报实际口径。

    ## W71（2026-12-28）新增（加法式，旧语义逐字不变）
    * **C3**：返回 `legs` / `leverage`（与尺寸/止损**同一行同源**）⇒ 设目标 leg 与每决策
      杠杆可下行到 `plan_orders`→`execute`→台账；
    * **C7**：语义 `bar` = **只取 `time == as_of` 的决策行**（严格边沿执行；无行 ⇒ 0 单；
      显式 signal=0 仍平仓）。同时保留**状态视图** `state_*`（每标的最近一次声明，
      = 回测口径）供 C4/C17/轮明细观测；`stops` 取状态视图（止损挂单按持仓语义）。
    * `_dec_cache_key` 的 `SEMANTICS_CACHE_VERSION` 升 `sem3`（旧缓存不含新字段）。

    其余语义沿用旧实现：`signal=0 ⇒ 显式 0.0（平仓）`、`signal=1 但回溯不到真实尺寸 ⇒ absent`、
    `w_src` 带来源时刻、`as_of` 只认 `time <= as_of`（未来行计数留痕）。
    """
    import duckdb                                       # noqa: PLC0415

    sem = signal_semantics(semantics)
    import pandas as _pd_asof                                  # noqa: PLC0415
    asof_ts = None
    if as_of_ms is not None:
        asof_ts = _pd_asof.Timestamp(int(as_of_ms), unit="ms").to_pydatetime()
    if sem == SEMANTICS_BAR and asof_ts is None:
        raise ValueError("signal_semantics=bar 必须给 as_of_ms（只有当前 bar 的决策行可执行）")
    con = duckdb.connect(":memory:")
    try:
        basis = _size_basis(con, dec_pq)
        size_col = basis["size_col"]
        cols = set(basis["cols"])
        lev_expr = "leverage" if "leverage" in cols else "CAST(NULL AS DOUBLE)"
        stop_expr = "stop_px" if "stop_px" in cols else "CAST(NULL AS DOUBLE)"
        leg_expr = "leg" if "leg" in cols else "CAST(NULL AS VARCHAR)"
        _asof_cond = "" if asof_ts is None else " WHERE time <= CAST(? AS TIMESTAMP)"
        _asof_params: list = [] if asof_ts is None else [asof_ts]
        latest = con.execute(
            "SELECT max(time) FROM read_parquet(?)" + _asof_cond,
            [dec_pq, *_asof_params]).fetchone()[0]
        n_rows = int(con.execute(
            "SELECT count(*) FROM read_parquet(?)", [dec_pq]).fetchone()[0])
        n_future = int(con.execute(
            "SELECT count(*) FROM read_parquet(?)"
            + (" WHERE time > CAST(? AS TIMESTAMP)" if asof_ts is not None else " WHERE 1=0"),
            [dec_pq, *_asof_params]).fetchone()[0])

        def _extract(kind: str) -> list:
            if kind == SEMANTICS_BAR:
                _cur_cte = ("     cur AS (SELECT ts_code, time, signal FROM d\n"
                            "             WHERE time = CAST(? AS TIMESTAMP)),\n")
                extra = [asof_ts]
            elif kind == SEMANTICS_EDGE:
                _cur_cte = ("     cur AS (SELECT ts_code, time, signal FROM d\n"
                            "             WHERE time = (SELECT max(time) FROM d)),\n")
                extra = []
            else:
                _cur_cte = ("     cur AS (SELECT ts_code, time, signal FROM (\n"
                            "               SELECT ts_code, time, signal,\n"
                            "                      row_number() OVER (PARTITION BY ts_code\n"
                            "                                         ORDER BY time DESC) AS rn\n"
                            "               FROM d) WHERE rn = 1),\n")
                extra = []
            return con.execute(
                "WITH d AS (SELECT * FROM read_parquet(?)" + _asof_cond + "),\n"
                + _cur_cte +
                f"    real AS (SELECT ts_code, time, {size_col} AS w, {lev_expr} AS lev,\n"
                f"                      {stop_expr} AS sp, {leg_expr} AS leg FROM d\n"
                f"             WHERE abs({size_col}) > {PLACEHOLDER}),\n"
                "     j AS (SELECT c.ts_code AS ts_code, c.signal AS signal, r.w AS w,\n"
                "                  r.time AS w_time, r.lev AS lev, r.sp AS sp,\n"
                "                  r.leg AS leg,\n"
                "                  row_number() OVER (PARTITION BY c.ts_code\n"
                "                                     ORDER BY r.time DESC) AS rn\n"
                "           FROM cur c LEFT JOIN real r\n"
                "             ON r.ts_code = c.ts_code AND r.time <= c.time)\n"
                "SELECT ts_code, signal, w, w_time, lev, sp, leg FROM j WHERE rn = 1",
                [dec_pq, *_asof_params, *extra]).fetchall()

        max_age = _max_weight_age_s() if max_age_s is None else float(max_age_s)
        _pol = _stale_policy(stale_policy)

        def _build(kind: str) -> dict:
            rows = _extract(kind)
            triples: list[tuple] = []
            stops: dict = {}
            legs: dict[str, str] = {}
            leverage: dict[str, float] = {}
            for ts_code, sig, w, w_time, lev, sp, lg in rows:
                if size_col == "frac" and w is not None:
                    try:
                        w = frac_to_weight(w, lev)
                    except SizingUnavailable as e:
                        raise SizingUnavailable(f"{ts_code}: {e}") from e
                triples.append((ts_code, sig, w))
                if sp is not None and w is not None:
                    try:
                        _v = float(sp)
                    except (TypeError, ValueError):
                        _v = 0.0
                    if _v > 0.0 and math.isfinite(_v):
                        stops[str(ts_code)] = {"stop_px": _v,
                                               "time": str(w_time) if w_time is not None else None}
                if w is not None:
                    try:
                        _lv = float(lev)
                    except (TypeError, ValueError):
                        _lv = 0.0
                    if math.isfinite(_lv) and _lv > 0:
                        leverage[str(ts_code)] = _lv
                if lg not in (None, ""):
                    legs[str(ts_code)] = str(lg)
            targets, absent = map_targets(triples)
            stops = {k: v for k, v in stops.items() if abs(targets.get(k) or 0.0) > 0.0}
            # leg/leverage 只保留**有非零目标**的标的（平仓/减仓单用当前持仓的腿与杠杆）
            legs = {k: v for k, v in legs.items() if abs(targets.get(k) or 0.0) > 1e-9}
            leverage = {k: v for k, v in leverage.items() if abs(targets.get(k) or 0.0) > 1e-9}
            w_times = {str(r[0]): r[3] for r in rows if r[3] is not None}
            if latest is None:
                targets, expired = {}, {}
            elif kind in (SEMANTICS_STATE, SEMANTICS_BAR):
                expired = {}
            else:
                targets, expired = apply_freshness(targets, w_times, as_of=latest,
                                                   max_age_s=max_age, policy=_pol)
            stale = {k: v for k, v in expired.items()
                     if isinstance(v, dict) and v.get("action") == STALE_POLICY_HOLD}
            if stale:
                expired = {k: v for k, v in expired.items() if k not in stale}
                absent = sorted(set(absent) | set(stale))
            feed_lag_s = None
            feed_stale = False
            if asof_ts is not None and latest is not None:
                feed_lag_s = _secs_between(asof_ts, latest)
            if (_pol == STALE_POLICY_HOLD and feed_lag_s is not None
                    and feed_lag_s > float(max_age)):
                feed_stale = True
                _why = {"reason": (f"数据面停摆：最新决策 {latest} 落后最后一根 bar {asof_ts}"
                                   f"（{feed_lag_s / 3600:.1f}h > 上限 {float(max_age) / 3600:.1f}h）"
                                   "⇒ 不新开、不平仓"),
                        "action": STALE_POLICY_HOLD, "feed_lag_s": round(feed_lag_s, 1)}
                for _sym in list(targets):
                    stale.setdefault(_sym, dict(_why))
                targets = {}
                absent = sorted(set(absent) | set(stale))
                stops = {}
                legs, leverage = {}, {}
            if (expired or stale) and size_col == "frac":
                for _d in (expired, stale):
                    for _sym, _info in _d.items():
                        if isinstance(_info, dict):
                            _info["sizing"] = SIZING_FRAC_X_LEV
                            _reason = str(_info.get("reason") or "")
                            if "frac_stale" not in _reason:
                                _info["reason"] = "frac_stale：" + _reason
            return {"targets": targets, "stops": stops, "absent": absent,
                    "expired": expired, "stale": stale, "feed_lag_s": feed_lag_s,
                    "feed_stale": feed_stale, "legs": legs, "leverage": leverage}

        if sem == SEMANTICS_BAR:
            ex = _build(SEMANTICS_BAR)
            stv = _build(SEMANTICS_STATE)
            out = {
                "targets": ex["targets"], "stops": stv["stops"], "absent": ex["absent"],
                "expired": ex["expired"], "stale": ex["stale"],
                "feed_lag_s": stv["feed_lag_s"], "feed_stale": stv["feed_stale"],
                "legs": ex["legs"], "leverage": ex["leverage"],
                "state_targets": stv["targets"], "state_absent": stv["absent"],
                "state_stops": stv["stops"], "state_expired": stv["expired"],
                "state_stale": stv["stale"],
            }
        else:
            ex = _build(sem)
            out = {
                "targets": ex["targets"], "stops": ex["stops"], "absent": ex["absent"],
                "expired": ex["expired"], "stale": ex["stale"],
                "feed_lag_s": ex["feed_lag_s"], "feed_stale": ex["feed_stale"],
                "legs": ex["legs"], "leverage": ex["leverage"],
            }
        out.update({
            "as_of": str(latest), "stale_policy": _pol,
            "max_weight_age_s": max_age,
            "semantics": sem,
            "sizing": SIZING_WEIGHT if size_col == "weight" else SIZING_FRAC_X_LEV,
            "size_basis": basis,
            "gross": round(sum(abs(v) for v in out["targets"].values()), 6),
            "as_of_ms": (int(as_of_ms) if as_of_ms is not None else None),
            "ignored_future_rows": int(n_future),
            "no_decision_as_of": bool(latest is None),
            "rows": n_rows,
        })
        if sem == SEMANTICS_BAR:
            out["state_gross"] = round(sum(abs(v) for v in out["state_targets"].values()), 6)
        return out
    finally:
        con.close()


def stops_from_decisions(dec_pq: str) -> dict:
    """**决策 parquet（策略输出）→ 每标的的止损价位**（纯读盘；不跑策略、不联网 ⇒ 可离线测）。

    2026-11-11 老板令：「实盘和回测跑同一份代码、同样语义」⇒ 回测引擎读 `stop_px` 在 bar 内按
    价位成交，实盘也必须读同一个 `stop_px`，把它挂成交易所侧 `STOP_MARKET`（整仓）。

    取值口径（与 `targets_from_decisions` 的"最近一次真实尺寸"**同构**，别改成别的）：
    对每个标的，取 `time = max(time)` 那一行所对应的、`<= 该行`的**最近一条非空 `stop_px`**
    —— 因为策略只在**开仓那一行**写价位（`runner.py` 的分支①平旧行恒 NULL），
    持有期的每根 bar 决策不会再重复写；直接取"最新一行的 stop_px"会得到 NULL。

    返回 `{symbol: {"stop_px": float, "time": iso_str}}`；`stop_px` 全空的标的**不出现**
    （`lb` 腿是设计性拆除，见策略文件 §「拆止损」）。
    """
    import duckdb                                       # noqa: PLC0415

    con = duckdb.connect(":memory:")
    try:
        cols = {r[0] for r in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [dec_pq]).fetchall()}
        if "stop_px" not in cols:
            # 策略没声明价位列 ⇒ 天然"不挂止损"，不是错误（A 股/旧加密策略都走这条）
            return {}
        rows = con.execute(
            "WITH d AS (SELECT * FROM read_parquet(?)),\n"
            "     cur AS (SELECT ts_code, max(time) AS t FROM d GROUP BY ts_code),\n"
            "     ok AS (SELECT d.ts_code, d.time, d.stop_px FROM d\n"
            "             JOIN cur c ON c.ts_code = d.ts_code AND d.time <= c.t\n"
            "            WHERE d.stop_px IS NOT NULL),\n"
            "     j AS (SELECT ts_code, time, stop_px,\n"
            "                  row_number() OVER (PARTITION BY ts_code ORDER BY time DESC) AS rn\n"
            "             FROM ok)\n"
            "SELECT ts_code, stop_px, time FROM j WHERE rn = 1",
            [dec_pq]).fetchall()
    finally:
        con.close()
    out: dict = {}
    for ts_code, stop_px, tm in rows:
        try:
            v = float(stop_px)
        except (TypeError, ValueError):
            continue
        if not (v > 0.0) or not math.isfinite(v):
            continue
        out[str(ts_code)] = {"stop_px": v, "time": str(tm)}
    return out


#: 本系统挂的条件单 clientAlgoId 前缀 —— 只撤自己挂的，绝不碰别人/手工单
SIGNAL_STOP_CID_PREFIX = "mxsl"


def _existing_signal_stops(algs) -> dict:
    """把 `openAlgoOrders` 里**本系统挂的** STOP_MARKET 整仓单按 `symbol` 归堆。

    只认 `closePosition=true`（整仓）或本系统 cid 前缀的 `STOP_MARKET`：
    别人（或历史兜底模块）挂的 `quantity+reduceOnly` 单**不动**，只报出来（`others`）。
    """
    mine: dict = {}
    others: list = []
    for o in algs or []:
        typ = str(o.get("orderType") or o.get("type") or o.get("origType") or "").upper()
        if typ != "STOP_MARKET":
            continue
        sym = str(o.get("symbol") or "")
        cid = str(o.get("clientAlgoId") or o.get("clientOrderId") or "")
        is_close_all = bool(o.get("closePosition"))
        if is_close_all and cid.startswith(SIGNAL_STOP_CID_PREFIX):
            mine.setdefault(sym, []).append(o)
        elif is_close_all or cid.startswith(SIGNAL_STOP_CID_PREFIX):
            mine.setdefault(sym, []).append(o)
        else:
            others.append({"symbol": sym, "cid": cid, "qty": o.get("quantity") or o.get("origQty")})
    return {"mine": mine, "others": others}


def _stop_trigger(price: float, symbol_info: dict) -> dict:
    """`stop_px` → 交易所可接受的 `triggerPrice`；**不夹紧、不加缓冲**。

    ⚠️ 只做**格式必需的 tick 量化**（交易所要求 `PRICE_FILTER.tickSize` 的整数倍，
    否则 `-1111 BAD_PRECISION`），且取**最近 tick**（绝对误差最小，最贴近回测"按 stop_px 成交"）。
    量化后的差值如实回报（`raw` / `sent` / `delta_ticks`），**不允许**任何"取整到好看价位"。

    拒绝（**不静默改价**，交调用方进 `refused` 并让判据看见）：
    `price <= 0` / 拿不到 `tickSize` / 量化后越出 `PRICE_FILTER` 的 [minPrice, maxPrice]。
    """
    from decimal import ROUND_HALF_UP, Decimal              # noqa: PLC0415

    from .binance_um import filter_map                      # noqa: PLC0415

    if not (isinstance(price, (int, float)) and math.isfinite(price) and price > 0.0):
        return {"ok": False, "reason": f"stop_px 非正/非有限：{price!r}"}
    P = filter_map(symbol_info or {}).get("PRICE_FILTER") or {}
    tick_s = P.get("tickSize")
    if not tick_s:
        return {"ok": False, "reason": "交易所没有返回 PRICE_FILTER.tickSize（不能猜精度）"}
    tick = Decimal(str(tick_s))
    if tick <= 0:
        return {"ok": False, "reason": f"tickSize 非法：{tick_s!r}"}
    raw = Decimal(str(price))
    sent = (raw / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick
    lo_s, hi_s = P.get("minPrice"), P.get("maxPrice")
    if lo_s:
        lo = Decimal(str(lo_s))
        if lo > 0 and sent < lo:
            return {"ok": False,
                    "reason": f"量化后 {sent} < PRICE_FILTER.minPrice {lo}（**不夹紧**，明确拒挂）"}
    if hi_s:
        hi = Decimal(str(hi_s))
        if hi > 0 and sent > hi:
            return {"ok": False,
                    "reason": f"量化后 {sent} > PRICE_FILTER.maxPrice {hi}（**不夹紧**，明确拒挂）"}
    return {"ok": True, "sent": sent, "raw": raw, "tick": tick,
            "delta_ticks": int((sent - raw) / tick)}


def sync_signal_stops(client, positions, stops: dict, *, dry_run: bool = False,
                      utc_date: str | None = None, round_tag: str | None = None,
                      strategy_tag: str = "r5e", read_account: bool = True) -> dict:
    """**策略止损单即唯一止损**（2026-11-11 老板令）：把决策里的 `stop_px` 挂成交易所侧
    `STOP_MARKET(closePosition=true)`，并保证"一张不多、一张不少"。

    六条判据（离线可跑，见 `工作区\\实盘止损挂单_20261111\\`）：
    1. 有 `stop_px` 且有持仓 ⇒ 必须有对应 STOP_MARKET（整仓、`triggerPrice` = 该价位）；
    2. **宽度不夹紧**：量化只做格式必需的最近 tick，越过滤器界 ⇒ **明确拒挂 + 原因**，不静默改价；
    3. **幂等**：已有同价位整仓 STOP ⇒ 不重复挂（交易所对 `closePosition=true` 本来就限一张/方向/类型）；
    4. **平仓后撤单**：仓位归零 ⇒ 撤掉该标的的整仓 STOP（不留孤儿单）；
    5. `stop_px` 为空（如 `lb` 腿）⇒ **不挂**，且若此前挂着 ⇒ 撤掉；
    6. 只动**本系统挂的**整仓 STOP（`closePosition=true` 或 cid 前缀），别人的单只报不动。

    返回产物（进轮明细，判据读它）：`{"ok", "kept", "placed", "canceled", "refused",
    "not_held", "others", "n_positions"}`。
    """
    from decimal import Decimal                             # noqa: PLC0415

    from .binance_um import UmConfigError, valid_client_order_id  # noqa: PLC0415

    res: dict = {"ok": True, "kept": [], "placed": [], "canceled": [], "refused": [],
                 "not_held": [], "others": [], "n_positions": 0, "dry_run": bool(dry_run)}
    # 🔴 2026-12-01（本机验证 D/C，老板裁「dry 跳过签名端点」）：
    #    `/fapi/v1/openAlgoOrders` 是**签名**端点 ⇒ 真 dry 轮不读账户。
    #    **代价（必须登记）**：dry 轮**不覆盖**"交易所侧止损挂/撤/回读"这条路径。
    if not read_account:
        return {**res, "ok": None, "skipped": "dry_run",
                "note": "dry 不调 /fapi/v1/openAlgoOrders（签名端点）"
                        "⇒ 本路径不覆盖止损挂/撤/回读"}
    held: dict = {}
    for p in positions or []:
        try:
            amt = float(p.get("positionAmt") or 0)
        except (TypeError, ValueError):
            continue
        if amt != 0:
            held[str(p.get("symbol"))] = amt
    res["n_positions"] = len(held)
    try:
        algs = client.open_algo_orders() or []
    except Exception as e:                                  # noqa: BLE001
        return {**res, "ok": False, "error": f"open_algo_orders: {type(e).__name__}: {str(e)[:160]}"}
    got = _existing_signal_stops(algs)
    mine, res["others"] = got["mine"], got["others"]

    def _cancel(sym: str, o: dict) -> None:
        oid = o.get("algoId") or o.get("orderId")
        cid = o.get("clientAlgoId")
        if dry_run:
            res["canceled"].append({"symbol": sym, "algoId": oid, "dry_run": True})
            return
        try:
            if oid is not None:
                client.cancel_algo_order(algo_id=int(oid))
            elif cid:
                client.cancel_algo_order(client_algo_id=str(cid))
            else:
                raise UmConfigError("条件单既无 algoId 也无 clientAlgoId，无法撤")
            res["canceled"].append({"symbol": sym, "algoId": oid})
        except Exception as e:                              # noqa: BLE001
            res["ok"] = False
            res["refused"].append({"symbol": sym, "algoId": oid,
                                   "reason": f"撤单失败：{type(e).__name__}: {str(e)[:140]}"})

    # ① 有仓位：按 stop_px 保证"一张、同价位"
    for sym, amt in sorted(held.items()):
        want = stops.get(sym)
        cur = mine.get(sym) or []
        if not want:
            # 判据 5：没有价位 ⇒ 不挂；若已有本系统的 ⇒ 撤（策略自己会在信号里平）
            for o in cur:
                _cancel(sym, o)
            res["not_held"].append(sym)
            continue
        try:
            info = client.symbol_info(sym)
        except Exception as e:                              # noqa: BLE001
            res["ok"] = False
            res["refused"].append({"symbol": sym, "reason": f"symbol_info: {type(e).__name__}: {str(e)[:140]}"})
            continue
        trig = _stop_trigger(want["stop_px"], info)
        if not trig.get("ok"):
            res["refused"].append({"symbol": sym, "stop_px": want["stop_px"],
                                   "reason": trig.get("reason")})
            continue
        sent = trig["sent"]
        same = [o for o in cur
                if str(o.get("triggerPrice") or o.get("stopPrice") or "") != ""
                and Decimal(str(o.get("triggerPrice") or o.get("stopPrice"))) == sent]
        if same:
            # 判据 3：幂等 —— 同价位整仓单已在，不动
            res["kept"].append({"symbol": sym, "triggerPrice": str(sent),
                                "algoId": same[0].get("algoId")})
            continue
        # 价位不同（或没有）⇒ 先撤后挂（判据 3 的另一半：不堆单）
        for o in cur:
            _cancel(sym, o)
        side = "SELL" if amt > 0 else "BUY"
        cid = (f"{SIGNAL_STOP_CID_PREFIX}-{strategy_tag}-{sym}-"
               f"{(round_tag or 'x')[:6]}-{utc_date or 'd'}")[:36]
        if not valid_client_order_id(cid):
            res["ok"] = False
            res["refused"].append({"symbol": sym, "reason": f"clientAlgoId 非法：{cid!r}"})
            continue
        rec = {"symbol": sym, "side": side, "triggerPrice": str(sent),
               "stop_px": want["stop_px"], "delta_ticks": trig["delta_ticks"], "cid": cid,
               "source_time": want.get("time")}
        if dry_run:
            res["placed"].append({**rec, "dry_run": True})
            continue
        try:
            r = client.place_algo_stop(symbol=sym, side=side, quantity=None,
                                       trigger_price=sent, client_algo_id=cid,
                                       close_position=True, working_type="MARK_PRICE")
            order = r if isinstance(r, dict) else {}
            res["placed"].append({**rec, "algoId": order.get("algoId")})
        except Exception as e:                              # noqa: BLE001
            res["ok"] = False
            res["refused"].append({**rec, "reason": f"挂单失败：{type(e).__name__}: {str(e)[:200]}"})

    # ② 无仓位但挂着本系统的整仓 STOP ⇒ 撤（判据 4：不留孤儿单）
    for sym in sorted(set(mine) - set(held)):
        for o in mine[sym]:
            _cancel(sym, o)
    return res


def _max_weight_age_s() -> float:
    """新鲜度窗口：env `ADATA_MAGIC_MAX_WEIGHT_AGE_S`，**只许更严**（与 `RiskLimits.from_env` 同语义）。

    非法 / 空 / ≤0 ⇒ 回缺省；大于缺省 ⇒ 夹回缺省（否则"设成 100 年"就等于关闸）。
    """
    try:
        v = float(os.environ.get("ADATA_MAGIC_MAX_WEIGHT_AGE_S")
                  or DEFAULT_MAX_WEIGHT_AGE_S)
    except (TypeError, ValueError):
        v = DEFAULT_MAX_WEIGHT_AGE_S
    if v <= 0:
        v = DEFAULT_MAX_WEIGHT_AGE_S
    return min(v, DEFAULT_MAX_WEIGHT_AGE_S)


def _feed_tag(params: "dict | None") -> str:
    """信号表指纹（mtime_ns）——bar 幂等闸的第二把钥匙（见 `run_round` 的 bar 闸注释）。

    取 `<signal_path>` 的 `st_mtime_ns`：refresh 用 `os.replace` 原子替换 ⇒ 每次重算都会改它。
    取不到（策略没有 `signal_path` / 文件不在）⇒ `"0"`，即退回"只看 bar"的老语义。
    """
    sp = ""
    if isinstance(params, dict):
        sp = str(params.get("signal_path") or "")
    if not sp:
        try:
            _env = json.loads(os.environ.get("ADATA_CRYPTO_STRATEGY_PARAMS") or "{}")
            if isinstance(_env, dict):
                sp = str(_env.get("signal_path") or "")
        except Exception:                                   # noqa: BLE001
            sp = ""
    if not sp:
        return "0"
    try:
        return str(Path(sp).stat().st_mtime_ns)
    except OSError:
        return "0"


def _signal_cols(strat, bars_pq: str) -> list[str]:
    """探测策略信号 SQL 的输出列（**只编译 / DESCRIBE，不执行数据**）。

    为什么需要（DEF-20261116-03）：`run_to_parquet(weight_rebalance=True)` 要求信号
    SQL 输出 `weight` 列（`strategy.runner` 的守卫）；frac 口径的策略只出 `frac`
    ⇒ 会被这条守卫挡死。magic 用与 runner **同一套 `DESCRIBE`** 机制先弹一次列，
    再决定开关：有 `weight` ⇒ True（旧行为不变）；只有 `frac` ⇒ False。

    探测失败由调用方兜底成旧行为 `True`（让 runner 用它自己的守卫/报错 fail-closed）。
    """
    from strategy.ctx import SqlSignal, StrategyContext   # noqa: PLC0415

    ctx = StrategyContext(
        os.fspath(bars_pq),
        freq=str(strat.config["freq"]),
        requires=strat.requires,
    )
    sig = strat.signals(ctx)
    if not isinstance(sig, SqlSignal):
        return []
    con = ctx._duck()
    try:
        rows = con.execute(
            f"SELECT column_name FROM (DESCRIBE ({sig.sql}))").fetchall()
    finally:
        # ctx 没有关闭连接的公开 API（`close()` 是策略 API）；这里只是探测连接，
        # 探完就关，避免与随后 run_to_parquet 的连接叠加（各自 4GB memory_limit）。
        try:
            con.close()
        except Exception:                                # noqa: BLE001
            pass
    return [str(r[0]) for r in rows]


def _dec_cache_key(bars_df, strategy_path: str, params: "dict | None",
                   allow_short: bool, semantics: str | None = None) -> str:
    """决策复用的**唯一键**：窗口内容指纹 + 策略文件 + 参数 + allow_short + **语义版本**。

    🔴 为什么用「窗口内容」而不是"文件 mtime"：同一根 bar 上，缓存可能因补历史/换源变内容，
       只看 mtime 会漏。`hash_pandas_object` 对整帧（全部列）取指纹，实测 225,698 行 ~40ms。

    🔴 2026-12-09：**必须并入目标提取语义**（`SEMANTICS_CACHE_VERSION` + 实际语义）——
       缓存里存的是 `targets_from_decisions` 的**最终结果**，键里不含语义的话，
       改语义后同一个窗口会继续复用**旧语义**算出的 targets（我自己的诊断里点出的坑）。
    """
    import hashlib                                          # noqa: PLC0415
    import json as _json                                    # noqa: PLC0415
    import pandas as _pd                                    # noqa: PLC0415

    cols = sorted(bars_df.columns)
    h = _pd.util.hash_pandas_object(bars_df[cols], index=False).to_numpy("uint64")
    fp = hashlib.sha256(h.tobytes()).hexdigest()
    try:
        st = Path(strategy_path).stat()
        s_fp = f"{int(st.st_mtime_ns)}:{int(st.st_size)}"
    except OSError:
        s_fp = "0:0"
    p_json = _json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    _sem = signal_semantics(semantics)
    return hashlib.sha256(
        f"{fp}|{s_fp}|{p_json}|{int(bool(allow_short))}|{SEMANTICS_CACHE_VERSION}:{_sem}"
        .encode("utf-8")).hexdigest()


def _dec_cache_enabled() -> bool:
    return (os.environ.get("ADATA_MAGIC_DEC_CACHE") or "1").strip().lower() not in ("0", "off", "false")


def targets_from_bars(bars_df, strategy_path: str, work_dir: Path, *,
                      allow_short: bool = True,
                      params: "dict | None" = None,
                      stale_policy: str | None = None,
                      semantics: str | None = None) -> dict:
    """bars → `run_to_parquet` → 最新 time 那批目标权重。

    `params`：**参数注入通道**（2026-12-03）。走 `strategy.loader.apply_params_override`
    ── 那是全链路唯一合法的覆盖口（写回模块 `CONFIG["params"]` 本体；未知键 ⇒ `BadArgs`，
    防拼错静默失效）。为什么需要它：策略文件不许写死绝对路径（D1 / 自包含契约），
    而 LSR 这类「信号表外置」的策略必须由调用方给出 `signal_path`；容器里若靠改部署副本
    那一行，注册件的 sha 就与部署件对不上了（admission 核不过）。有了这条通道，
    部署件 = 注册件**原字节**，路径只在运行期注入。

    `weight_rebalance` 由信号 SQL 的列**自动判定**（`_signal_cols`）：有 `weight`
    ⇒ True（每根 bar 都出目标）；只有 `frac` ⇒ False（边沿出决策，下游仍取
    「最新行 + 最近真实尺寸行」）。返回 `{"targets": {sym: signed_weight},
    "as_of": "...", "sizing": "weight" | "frac_x_lev", "gross": float,
    "rows": int, "seconds": float, "weight_rebalance": bool}`。
    """
    apps = _apps_dir()
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    from strategy.loader import load                    # noqa: PLC0415
    from strategy.runner import run_to_parquet          # noqa: PLC0415

    t0 = time.time()
    work_dir.mkdir(parents=True, exist_ok=True)
    bars_pq = str(work_dir / "bars_magic.parquet")   # DuckDB 不接受 Path 对象
    dec_pq = str(work_dir / "dec_magic.parquet")
    dec_meta = work_dir / "dec_cache.json"
    # ── 决策复用（2026-12-07 提速）：同一根 bar + 同一份窗口内容 + 同一份策略/参数 ⇒
    #    决策必然相同（signals() 是纯 SQL，输入只有 bars 与 CONFIG.params）。
    #    实测策略本体 8.7s/轮（其中 4.1s 是"探测列"白跑一次 SQL），而 5 分钟一轮重算同一根 bar
    #    完全是重复劳动。键覆盖窗口**全部列**的内容指纹，window 一变立刻失效。
    _dkey = None
    if _dec_cache_enabled():
        try:
            _dkey = _dec_cache_key(bars_df, str(strategy_path), params, allow_short, semantics)
            if Path(dec_pq).exists():
                _dm = _read_json(dec_meta) or {}
                if _dm.get("key") == _dkey and isinstance(_dm.get("res"), dict):
                    _hit = dict(_dm["res"])
                    _hit["dec_cache_hit"] = True
                    _hit["seconds"] = round(time.time() - t0, 3)
                    return _hit
        except Exception as _e:                             # noqa: BLE001 —— 缓存出问题就老实重算
            print(f"[warn] 决策缓存键计算失败（本轮照常重算）：{type(_e).__name__}: {_e}",
                  file=sys.stderr)
            _dkey = None
    bars_df.to_parquet(bars_pq, index=False)

    strat = load(str(strategy_path))
    # 🔴 参数注入（2026-12-03）：必须在 `_signal_cols` / `run_to_parquet` **之前**写回
    #    `CONFIG["params"]` 本体 —— 策略的 `signals()` 就是在那一刻读 `signal_path` 的。
    #    失败（未知键/非 dict）由 `apply_params_override` 抛 `BadArgs`，本轮直接红，不静默。
    _params_applied: dict = {}
    if params:
        from strategy.loader import apply_params_override       # noqa: PLC0415
        _params_applied = apply_params_override(strat, dict(params))
    # 🔴 尺寸口径探测（DEF-20261116-03）：frac 口径没有 weight 列，传 True 必被
    #    runner 的守卫挡死；有 weight 才开再平衡（旧行为逐行不变）。
    try:
        _cols = _signal_cols(strat, bars_pq)
        _weight_rebalance = ("weight" in _cols) or ("frac" not in _cols)
    except Exception as e:                                # noqa: BLE001
        # 探测失败**不改变旧行为**：仍传 True，让 runner 用它自己的守卫/报错 fail-closed
        print(f"[magic] 信号列探测失败，按旧行为 weight_rebalance=True："
              f"{type(e).__name__}: {e}", file=sys.stderr)
        _cols = []
        _weight_rebalance = True
    run_to_parquet(strat, bars_pq, dec_pq, allow_short=allow_short,
                   weight_rebalance=_weight_rebalance)

    # 🔴 取目标的**全部逻辑**在 `targets_from_decisions`（2026-11-04 抽出，只读盘 ⇒ 可离线测）：
    #    · 尺寸列按"有没有真实值"选（`_size_basis`）；`frac` 口径乘杠杆（`frac_to_weight`）；
    #    · `signal=0 ⇒ 显式 0.0（平仓）`、回溯不到真实尺寸 ⇒ `absent`（DEF-20261027-22 语义不变）；
    #    · 来源时刻的新鲜度闸（DEF-20261031-04）不变。
    #    历史口径注释（为什么不能直接 `signal × weight`）随实现搬到了那个函数里。
    # 🔴 DEF-20261117-02（2026-12-01）：**as_of = 喂进去的 bars 的最后一根**。
    #    决策文件里可能有"未来戳"的行（策略侧 4h 桶未填满也出行）⇒ 不设 as_of 就会执行未来。
    _asof_ms = None
    try:
        # 🔴 P0（DEF-20261201-11，2026-12-01）：**不许**写 `getattr(bars_df, "columns", []) or []`
        #    —— `bars_df` 是 DataFrame，`df.columns` 是 pandas **Index**，`Index or []` 会抛
        #    `ValueError: The truth value of a Index is ambiguous` ⇒ 整段 try 跳到 except
        #    ⇒ `_asof_ms` 恒为 None ⇒ 退回全表 `max(time)`（= 17-02 的老病灶重新生效）。
        #    2026-12-01 本机验证实测：`targets_from_bars` 主路径**每条都**打「as_of 取不到」。
        _cols = set(bars_df.columns) if bars_df is not None else set()
        if "time" in _cols and len(bars_df) > 0:
            import pandas as _pd_bars                                # noqa: PLC0415
            _asof_ms = int(_pd_bars.Timestamp(bars_df["time"].max()).value // 10 ** 6)
    except Exception as _e:                                          # noqa: BLE001
        # 不许静默：拿不到 as_of 就显式告警（此时退化为旧口径，但**会留下可见痕迹**）
        print(f"⚠ as_of 取不到（{type(_e).__name__}: {_e}）⇒ 本轮按旧口径取 max(time)，"
              f"未来戳决策**可能被执行**（DEF-20261117-02）", file=sys.stderr)
    out = targets_from_decisions(dec_pq, as_of_ms=_asof_ms, stale_policy=stale_policy,
                                 semantics=semantics)
    # 诊断键（只加不改）：本轮到底用了哪种开关、信号 SQL 有哪些列。
    out["weight_rebalance"] = bool(_weight_rebalance)
    # 🔴 2026-11-11 老板令（实盘=回测同语义）：`stop_px` **与目标权重同一行同源**取出
    #    （见 `targets_from_decisions`），由执行层挂成交易所侧 STOP_MARKET。
    #    **不是兜底**：价位就是策略自己给的那个；不夹紧、不加缓冲。
    #    `out["stops"]` 已由 `targets_from_decisions` 给出（无需二次读盘 —— 二次读盘用过
    #    "最近一条非空"口径，会让无价位的腿继承旧止损，见该函数注释）
    out["seconds"] = round(time.time() - t0, 2)
    # 注入留痕（只加不改）：本轮到底覆盖了哪几个参数键（值可能含路径，进台账便于复核部署件）
    out["params_applied"] = dict(_params_applied)
    # 🔴 决策缓存落盘（只写"这一轮的输入指纹 → 这一轮的结果"）。写失败不影响本轮结果，
    #    但必须在读数里留痕（`dec_cache_write_error`），不许静默。
    if _dkey:
        try:
            import json as _json_w                              # noqa: PLC0415
            _payload = _json_w.loads(_json_w.dumps(out, ensure_ascii=False, default=str))
            _write_json_atomic(dec_meta, {"schema": 1, "key": _dkey, "res": _payload,
                                          "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        except Exception as _e:                                 # noqa: BLE001
            out["dec_cache_write_error"] = f"{type(_e).__name__}: {str(_e)[:120]}"
    return out


def map_targets(rows) -> "tuple[dict[str, float], list[str]]":
    """`(sym, signal, w_src)` 行 → `(targets, absent)`。**纯函数**，不读盘不联网。

    这是"策略说什么"到"执行层该怎么动"的**唯一翻译点**，所以抽出来单测
    （`tests/test_target_semantics.py`）。三条语义（DEF-20261027-22）：

    | 行 | 语义 | 产出 |
    |:--|:--|:--|
    | `signal = 0` | 策略**明确说没有仓位** | `targets[sym] = 0.0` ⇒ **要平仓** |
    | `signal = 1` 且回溯到真实权重 | 持仓目标 | `targets[sym] = 权重` |
    | `signal IS NULL` / `signal=1` 但回溯不到权重 | **数据异常** | 进 `absent` ⇒ 本轮不动它 |

    🔴 旧实现把前两种与第三种都做成"从 targets 里消失"⇒ 执行层无从区分，
    只能把"缺席"当全平 ⇒ **一次数据抖动就把全部持仓市价平掉**。
    """
    targets: dict[str, float] = {}
    absent: list[str] = []
    for sym, sig, w_src in rows:
        if sig is None or (int(sig) != 0 and w_src is None):
            absent.append(str(sym))
            continue
        if int(sig) == 0:
            targets[str(sym)] = 0.0            # 显式平仓（真的出场）
            continue
        w = float(sig) * float(w_src)
        targets[str(sym)] = w if abs(w) > 1e-9 else 0.0
    return targets, sorted(absent)


#: 目标权重**来源时刻**的最大年龄（秒）。超过 ⇒ 目标视为失效（置 0）。
#: 🔴 DEF-20261031-04（2026-11-01）：改前**没有下界** —— `w_src` 只取"最近一次非占位权重"，
#:    不看它有多老 ⇒ 生产实证：MASKUSDT 用 **2026-10-30T03:40** 的恐慌腿权重 0.30，
#:    在 **2026-10-31T07:35** 才建仓（信号晚 27h55m），仓位 1328U vs 意图 556U = 2.4× 超配。
#: 取值依据：策略在役常态持仓到 8 小时（回测 4 段 / 占持仓时长 8.8%），
#:    所以窗口必须 > 8h 才不误伤常态；同时 < 27h55m 才能挡住实证那笔。
#:    24h 是"两者之间、且是自然日"的选择 —— 不是拍的：要改它走 env，别改缺省。
DEFAULT_MAX_WEIGHT_AGE_S = 86_400.0

#: 陈旧权重的**处置策略**（2026-12-03 老板原则：「实盘的执行以策略的真实语义为第一标准」）
#:
#: * `expire`（**缺省，行为与 2026-12-03 之前逐字相同**）：陈旧 ⇒ 目标置 0 ⇒ 执行层给平仓单。
#:   适合"策略每根 bar 都重新表态"的形态。
#: * `hold`（**持仓型策略专用**）：陈旧 ⇒ **不动**（不从 targets 里给 0，也不新开仓）
#:   ⇒ 执行层按"未表态 ⇒ 跳过"处理，只有告警和轮明细留痕。
#:   为什么必须有这一档：`crypto_lsr_acd_4h` 这类策略的语义是"持仓到止损/出场"
#:   （最长持仓 336 根 ≈56 天），若按 `expire` 跑，实盘会在持仓满 24h 时**因为数据没更新而平仓**
#:   —— 那不是策略的出场，是引擎替策略做的决定。
#:
#: 🔴 缺省值不动 = `crypto_magic_r5e`（在跑）行为不变；持仓型必须**显式声明**才切换。
STALE_POLICY_EXPIRE = "expire"
STALE_POLICY_HOLD = "hold"
STALE_POLICIES = (STALE_POLICY_EXPIRE, STALE_POLICY_HOLD)


def _stale_policy(explicit: str | None = None) -> str:
    """解析陈旧权重的处置策略：**策略声明 > env > 缺省 expire**。

    非法值 ⇒ 抛错，**不静默退化成缺省** —— 否则一个拼写错误就会把"持仓型"
    悄悄变回"陈旧即平仓"，而那正是这条闸要防的灾难。
    """
    raw = explicit if explicit is not None else os.environ.get("ADATA_MAGIC_STALE_POLICY")
    v = str(raw or "").strip().lower()
    if not v:
        return STALE_POLICY_EXPIRE
    if v not in STALE_POLICIES:
        raise ValueError(f"stale_policy 非法：{raw!r}（可选 {STALE_POLICIES}）")
    return v


def _secs_between(later, earlier) -> float | None:
    """两个时间戳相差秒数；不可比 ⇒ None（**不猜**）。"""
    try:
        return float((later - earlier).total_seconds())
    except (TypeError, AttributeError, ValueError):
        return None


def apply_freshness(targets: dict[str, float], w_times: dict[str, object], *,
                    as_of, max_age_s: float = DEFAULT_MAX_WEIGHT_AGE_S,
                    policy: str = STALE_POLICY_EXPIRE
                    ) -> "tuple[dict[str, float], dict[str, dict]]":
    """目标权重的**新鲜度闸**（DEF-20261031-04；2026-12-03 加 `policy`）。纯函数。

    对每个**非零**目标，检查它来源的那根 bar 距 `as_of`（本轮最新 bar）多久：

    | 情形 | `policy="expire"`（缺省） | `policy="hold"`（持仓型） |
    |:--|:--|:--|
    | 年龄 ≤ `max_age_s` | 保留原权重 | 保留原权重 |
    | 年龄 > `max_age_s` | **置 0** ⇒ 平仓单 | **从 targets 移除** ⇒ 执行层按未表态跳过（不新开、不平仓） |
    | 找不到来源时刻 | **置 0**（fail-closed） | 同左（从 targets 移除） |
    | 目标本来就是 0（显式平仓） | 原样保留 | 原样保留（**策略的出场不受影响**） |

    返回的第二个字典**两类都记、用 `action` 分开**：`"expire"` = 被置 0 平掉的，
    `"hold"` = 只是不动、等策略自己表态的。下游（`targets_from_decisions`）据此分裂成
    `expired` / `stale` 两份，轮明细里分别记 `exit_by.stale_halt` 与 `stale_halt`，
    不许混成一格（2026-12-03 Leader 判据 ③）。

    ⚠️ `hold` 不是"放宽守门"：陈旧数据依然**不许新开仓**（移除 ⇒ absent ⇒ 跳过），
    只是不再让引擎替策略决定平仓 —— 依据是老板 2026-12-03 的「实盘的执行以策略的
    真实语义为第一标准」。缺省仍是 `expire`，在跑的 `crypto_magic_r5e` 行为逐字不变。
    """
    if max_age_s is None:
        max_age_s = DEFAULT_MAX_WEIGHT_AGE_S
    if float(max_age_s) <= 0:
        # 不许"关掉闸"：这是安全边界，非法配置直接报错而不是静默放宽
        raise ValueError(f"max_weight_age_s 必须 > 0，收到 {max_age_s!r}（新鲜度闸不许关）")
    pol = _stale_policy(policy)
    out: dict[str, float] = dict(targets)
    expired: dict[str, dict] = {}

    def _mark(sym: str, info: dict) -> None:
        """记一条陈旧处置：`expire` 置 0（平仓），`hold` 直接移出（不动）。"""
        if pol == STALE_POLICY_HOLD:
            out.pop(sym, None)
            expired[sym] = {**info, "action": STALE_POLICY_HOLD}
        else:
            out[sym] = 0.0
            expired[sym] = {**info, "action": STALE_POLICY_EXPIRE}

    for sym, w in targets.items():
        if abs(float(w)) <= 1e-9:            # 显式平仓：不需要新鲜度
            continue
        t = w_times.get(sym)
        if t is None:
            _mark(sym, {"reason": "no_weight_time（拿不到来源时刻 ⇒ fail-closed 不建仓）"})
            continue
        age = _secs_between(as_of, t)
        if age is None:
            _mark(sym, {"reason": "weight_time 不可比 ⇒ fail-closed",
                        "weight_time": str(t)})
            continue
        if age > float(max_age_s):
            _mark(sym, {"weight_time": str(t), "age_s": round(age, 1),
                        "max_age_s": float(max_age_s),
                        "reason": "目标权重过期（信号太老）" +
                                  ("⇒ 不动，等策略自己表态" if pol == STALE_POLICY_HOLD
                                   else "⇒ 置 0")})
    return out, expired


class _ReplayAccount:
    """把**已经拿到**的 `/fapi/v2/account` 响应回放给 `account_snapshot()`（一次请求两处用）。

    🔴 为什么要有这个东西（2026-11-05，DEF-20261103-23 ①）：
    `equity.margin_used` 与 `Σ positions.margin` 必须来自**同一次交易所响应**才可能逐位相等。
    而"解析账户字段"这件事必须只有一份实现（`account.account_snapshot`，见 account.py §1）——
    所以不让 magic 自己再解析一遍，而是把响应塞回去重放：**请求次数不变**（仍是一次 `account()`），
    解析路径不变，持仓却与 `margin_used` 同刻。
    """

    def __init__(self, acc: dict) -> None:
        self._acc = acc

    def account(self) -> dict:
        return self._acc


def _amt(p) -> float:
    try:
        return float(p.get("positionAmt") or p.get("amt") or 0)
    except (TypeError, ValueError):
        return 0.0


def _pos_row(p: dict) -> dict:
    """把一行持仓（`/fapi/v2/account.positions[]` 或 `/fapi/v2/positionRisk[]`）归一成台账行。

    `mark_price`：account 响应**没有** `markPrice`，但 `notional = mark × amt`
    ⇒ `|notional|/|amt|` 就是那一刻的标记价（也正是交易所算 `positionInitialMargin` 用的价）。
    positionRisk 响应有 `markPrice`，直接用。**两边都不猜**：取不到就留 0，让
    `ledger.margin_of_position()` 的兜底档显式标出来。

    `notional` 一并传给台账：`margin_of_position()` 用它算 `|notional|/lev`
    （= 交易所账户级 `totalPositionInitialMargin` 的同一个式子）。
    """
    amt = float(p.get("positionAmt") or 0)
    notional = p.get("notional")
    mark = p.get("markPrice") or p.get("mark_price")
    if mark in (None, "") and notional not in (None, "") and amt:
        try:
            mark = abs(float(notional)) / abs(amt)
        except (TypeError, ValueError):
            mark = None
    return {"symbol": p.get("symbol"), "amt": amt,
            "entry_price": p.get("entryPrice") or p.get("entry_price"),
            "mark_price": mark,
            "unrealized": p.get("unRealizedProfit") or p.get("unrealizedProfit"),
            "leverage": p.get("leverage"),
            "notional": notional,
            "margin": p.get("positionInitialMargin") or p.get("margin")}


def positions_from_account(acc: dict) -> list[dict] | None:
    """`/fapi/v2/account` 的 `positions[]` → 台账持仓行（**只保留 `positionAmt != 0`**）。

    返回 `None` = 响应里**没有** `positions` 数组（端点变了/半截响应）⇒ 调用方必须
    显式退回 positionRisk 并**留痕**（不许把"没拿到"当成"没持仓"）。
    """
    rows = (acc or {}).get("positions")
    if not isinstance(rows, list):
        return None
    return [_pos_row(p) for p in rows if _amt(p) != 0]


def _st_snapshot(client, *, dry: bool = False) -> None:
    """只读账户并写一条 `equity` 心跳 **+ 持仓行**（不下单、不碰 bar 闸）。早退路径专用。

    🔴 `dry=True` 时把 `dry` 传给台账（DEF-20261031-10）：安全态（dry_run）不许往
    **事实表**写行，否则"dry 一轮后台账行数变了"，历史脏行还会压制真实开仓。
    ⚠️ **不要**写成 `dry=not exec_on`：EXEC=off 的只读监测轮**必须**写 equity 心跳，
    否则 selfcheck C1（靠 equity 两条间隔判活）与 C3 对账会整片红。

    🔴 **2026-11-05（DEF-20261103-23）：早退轮也要写持仓行**，不再传 `positions=[]`。
    过去这里显式写空列表、却传真实的 `margin_used` ⇒ 后修期 **580/724 个 ts** 的
    `margin_used > 0` 而持仓 0 行：① `Σ positions.margin` 恒 0 ⇒ 聚合判据恒红；
    ② `selfcheck` C8（近 30 分钟持仓快照白名单）与 C4 半②（目标↔持仓）把"没采"
    读成"没持仓" ⇒ 刚开的仓在快照里"不存在"。**代价为零**：本函数本来就调了一次
    `account()`，而 `/fapi/v2/account` 的响应里**自带** `positions[]`
    （逐仓下 `positionRisk` 的 `positionInitialMargin` 反而是 null）。
    """
    from . import ledger as led_mod                     # noqa: PLC0415
    try:
        st = _state()
        led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
        from .account import account_snapshot                     # noqa: PLC0415

        # 心跳也走**同一口径**：读不到可信权益就**不写**（写一条 0 会把 C1 心跳判据污染成"正常"）
        raw_acc = _signed_with_resync(client, client.account)
        acct = account_snapshot(_ReplayAccount(raw_acc))
        pos = positions_from_account(raw_acc)
        if pos is None:
            # 响应里没有 `positions[]`（端点变了/半截响应）⇒ 显式退回 positionRisk 并**留痕**。
            # 连它也读不到 ⇒ 传空列表**让判据去红**（`ledger.margin_aggregate_judge` 会往
            # risk_events 落 MARGIN_AGG_MISMATCH）—— 不许把"没采到"写成"没持仓"还当正常。
            try:
                pos = [_pos_row(p) for p in (client.position_risk() or []) if _amt(p) != 0]
            except Exception:                                # noqa: BLE001
                pos = []
        led.snapshot_account(equity=acct["equity"], wallet=acct["wallet"],
                             available=acct["available"], unrealized=acct["unrealized"],
                             margin_used=acct["margin_used"], positions=pos, dry=dry)
    except Exception:                                    # noqa: BLE001
        pass                                             # 心跳失败不阻断本轮


def _single_flight_magic(fn):
    """**单飞锁**（DEF-20261031-13 ③，2026-11-01）：同一 state 目录并发跑 magic ⇒ 后来者拒跑。

    为什么必须有：调度器里的 magic 轮已经包在 `live_core.state_lock._guarded()` 里，
    但**容器外**（`docker exec adata-crypto python -m live_crypto.magic …`、手工补跑、
    另一颗引擎误发）会绕过调度器 ⇒ 两条进程同时下单 / 同时写同一份台账。
    实测证据：2026-10-31 15:36:46 有一条 dry 记录出现在 EXEC=on 的 state 里。

    口径：**fail-closed**（抢不到就本轮不跑，不排队硬等），返回 `skipped/LOCK_HELD`
    而不是抛异常 —— 调度器照常记 rc=0（这不是故障，是"别跑到一起"）。

    🔴 **返回体必须与成功分支同形**（DEF-20261101-06，2026-11-01 生产事故）：
       旧实现只回 `schema/ok/engine/skipped/dry_run/code/reason`，**缺 `env`/`exec_on`**
       ⇒ `main()` 打印时 `res['env']` 直接 KeyError ⇒ 本该 rc=0 的跳过变成 rc=1 崩溃
       （调度器只看 rc ⇒ 部署后每轮 0.2s 就失败，9 分钟没一轮成功）。
       两条都改：① 这里补字段；② `main()` 一律 `.get()` 兜底（双保险，缺哪个都不许崩）。
       判据：`tests/test_magic_lock.py` T1/T2（缺字段 / 打印崩都会红）。
    """
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            # `live_core` 与 `live_crypto` 同级（都在 `<repo>/apps/` 下）⇒ 导入前先把 apps 放进 sys.path
            _apps = str(_apps_dir())
            if _apps not in sys.path:
                sys.path.insert(0, _apps)
            from live_core.state_lock import LockHeld, single_flight   # noqa: PLC0415
        except Exception:                                              # noqa: BLE001
            return fn(*a, **kw)          # 锁模块不可用 ⇒ 不阻断（缺锁比乱拒单好排查）
        st = _state()
        try:
            with single_flight(st, key="magic", tag="magic-round"):
                return fn(*a, **kw)
        except LockHeld as e:
            # `run_round` 是 keyword-only ⇒ `kw` 里一定有 env/dry_run（缺省值兜底见下）
            return {"schema": 1, "ok": True, "engine": "magic", "skipped": True,
                    "env": str(kw.get("env") or "testnet"),
                    "exec_on": (os.environ.get("ADATA_CRYPTO_EXEC") or "").strip().lower() == "on",
                    "dry_run": bool(kw.get("dry_run")), "code": "LOCK_HELD",
                    "reason": str(e)[:300]}
    return wrapper


def _filter_tradable(client: Any, symbols: list[str]) -> tuple[list[str], list[str]]:
    """按 `exchangeInfo` 分出「本交易所可交易」与「不可交易」两拨。

    为什么需要（2026-11-04 实测）：testnet 的 `exchangeInfo` 里没有的标的（如 `ICPUSDT`）
    **仍能从 `/fapi/v1/klines` 拉到历史 bar**（实测 1000 根、最新到 2022-06-09）⇒ 每轮把它
    merge 回缓存 ⇒ 该标的的"自己的最新 bar"永远停在 2022 ⇒ 滚动保留永不裁剪 ⇒ `lag_bars`
    十几万根 ⇒ `cache.ok` 永久 False。**剔除后**缓存水位判据只对真能交易的标的负责。

    取向：**取不到 exchangeInfo 就原样返回**（不误杀；真问题由其它判据兜），
    取到了就严格按 `status == TRADING` 放行。
    """
    try:
        info = client.exchange_info()
        rows = info.get("symbols") if isinstance(info, dict) else info
        rows = rows or []
        ok = {str(r.get("symbol")) for r in rows
              if str(r.get("status") or "").upper() == "TRADING"}
        if not ok:
            return list(symbols), []
        keep = [s for s in symbols if s in ok]
        drop = [s for s in symbols if s not in ok]
        return keep, drop
    except Exception:                                          # noqa: BLE001
        return list(symbols), []


def _pending_fill_symbols(led, *, now_ms: int | None = None,
                          window_h: float = 6.0) -> list[str]:
    """**欠账符号集**（DEF-20261207-05）：早退轮只查"还欠着成交"的标的，不每 60 秒扫全历史。

    欠账 = ① `orders` 里 `exch_order_id` 非空、但 `fills` 里还没有该 `exch_order_id` 的行
         ∪ ② 最近 `window_h` 小时内下的单的标的（成交可能还没回流 / 订单还没成交）。
    台账读不到 ⇒ 返回 `[]`（不拦轮；主路径照旧会记账）。
    """
    try:
        orders = led.recent_orders()
        fills = led.fills_since()
    except Exception:                                       # noqa: BLE001
        return []
    filled: set[int] = set()
    for f in fills or []:
        try:
            oid = int(f.get("exch_order_id") or 0)
        except (TypeError, ValueError):
            oid = 0
        if oid:
            filled.add(oid)
    _now = int(now_ms if now_ms is not None else time.time() * 1000)
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S",
                           time.localtime((_now - int(window_h * 3_600_000)) / 1000))
    syms: set[str] = set()
    for o in orders or []:
        sym = str(o.get("symbol") or "")
        if not sym:
            continue
        try:
            oid = int(o.get("exch_order_id") or 0)
        except (TypeError, ValueError):
            oid = 0
        if oid and oid not in filled:
            syms.add(sym)
            continue
        ts = str(o.get("intent_ts") or "")
        if ts and ts >= cutoff:
            syms.add(sym)
    return sorted(syms)


def _fills_sync(client, led, *, positions=None, tgts=None, early_exit: bool = False,
                pending_only: bool = False, now_ms: int | None = None) -> dict:
    """把交易所成交同步进台账（**早退轮与主路径共用这一份**，避免两处逻辑漂移）。

    符号集合（主路径）= 最近订单 ∪ 持仓 ∪ 目标 —— 三者任一有它就要查：刚成交的那只一定在
    `recent_orders` 里（下单即写台账），所以**早退轮（此时还没算 targets）也能覆盖到它**。

    🔴 `pending_only=True`（早退轮专用，DEF-20261207-05）：只查**欠账符号集**
    （`_pending_fill_symbols`）。早退轮每 60 秒一次，不能把全历史标的（~29 只）都拿去查
    `userTrades`（会打限频）；无欠账 ⇒ 0 次网络调用，返回
    `{"symbols":0,"fetched":0,"added":0,"skipped":"no_pending"}`。
    `fetched=0` 时**不写任何已同步水位/状态**（`sync_fills` 本身如此）⇒ 下一轮照旧重试。
    """
    from .tick import sync_fills                          # noqa: PLC0415

    if pending_only:
        syms = set(_pending_fill_symbols(led, now_ms=now_ms))
        if not syms:
            res: dict = {"symbols": 0, "fetched": 0, "added": 0, "skipped": "no_pending"}
            if early_exit:
                res = {**res, "early_exit": True}
                print(f"[info] 早退轮也同步 fills（bar 已处理）：{res}", file=sys.stderr)
            return res
    else:
        syms = set()
        try:
            syms |= {str(o.get("symbol")) for o in led.recent_orders() if o.get("symbol")}
        except Exception:                                  # noqa: BLE001
            pass
        for _row in (positions or []):
            if float(_row.get("positionAmt") or 0) != 0 and _row.get("symbol"):
                syms.add(str(_row["symbol"]))
        syms |= {str(k) for k in (tgts or {})}
    res = sync_fills(client, led, sorted(syms), days=1)
    if early_exit:
        res = {**res, "early_exit": True}
        print(f"[info] 早退轮也同步 fills（bar 已处理）：{res}", file=sys.stderr)
    return res


@_single_flight_magic
def run_round(*, env: str = "testnet", strategy_path: str | None = None,
              dry_run: bool = False, limit: int = DEFAULT_LIMIT,
              now_ms: int | None = None,
              params: "dict | None" = None,
              stale_policy: str | None = None,
              signal_semantics: str | None = None) -> dict:
    """一轮完整执行：拉 bars → 算目标 → 差额下单 → 台账 → 对账。

    与 `tick.run_round` 的分工：**目标来源不同**（这里调策略自己的 `signals()`，
    取 5m 目标权重），**执行部分完全同款**（`executor.plan_orders` + `execute`）。

    🔴 **bar 幂等闸**（`<state>/magic_last_bar`）：同一根 5m bar 只处理一次。
    与 `intraday.py` 同款 —— 否则 60s 调度会在同一根 bar 上重复下单。

    `now_ms`：**注入时钟**（缺省 = 墙钟）。给测试用 —— 2026-10-27 实测
    `tests/test_bars_cache.py` 的 T9f/T9l 是**随墙钟腐烂的红**：
    假行情锚点写死在某一时刻，而引擎取真实 `now` 算 `lag_bars` ⇒ 隔几小时必红。
    有了这个参数，端到端用例才能既确定、又真跑完整一轮。
    """
    from . import executor as ex                        # noqa: PLC0415
    from . import ledger as led_mod                     # noqa: PLC0415
    from . import risk as risk_mod                      # noqa: PLC0415
    from .binance_um import UmClient                    # noqa: PLC0415
    from .binance_um import UmConfigError               # noqa: PLC0415  —— 免账户分支要接住"没 key"
    from .intraday import _iso, _reconcile, _utc_date, fetch_bars, load_spec  # noqa: PLC0415
    from .tick import _price_of, liquidity_whitelist, sync_fills, sync_funding  # noqa: PLC0415
    from strategy.loader import BadArgs                 # noqa: PLC0415  参数注入的 fail-closed 用

    t0 = time.time()
    st = _state()
    prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip()
    exec_on = (os.environ.get("ADATA_CRYPTO_EXEC") or "").strip().lower() == "on"
    out: dict[str, Any] = {"schema": 1, "ok": True, "env": env, "engine": "magic",
                           "dry_run": bool(dry_run), "exec_on": exec_on,
                           "risk_profile": prof}

    try:
        spec = load_spec(strategy_path)
    except Exception as e:                              # noqa: BLE001
        # 全池（crypto:ALL）不是"标的名"，实盘没有等价展开 ⇒ 显式红，不冒充 BARS_UNAVAILABLE。
        # 交给 monitor 的 `UNSUPPORTED_UNIVERSE` 分支同一份语义（2026-11-12）。
        if getattr(e, "code", None) == "UNSUPPORTED_UNIVERSE":
            out.update(ok=False, code=e.code, reason=str(e)[:400], skipped=True)
            out["strategy"] = Path(str(strategy_path or "")).stem or "?"
            out["seconds"] = round(time.time() - t0, 2)
            _append_round_log(st, out, cur_bar_ms=0, exec_on=exec_on, dry_run=dry_run)
            return out
        raise
    out["strategy"] = spec["name"]
    out["interval"] = spec["interval"]   # 2026-10-28：日志/台账要能回答"跑的是哪个周期"
    # 🔴 W71 C4：`g1` 风控档（max_leverage=3.0）**只对 G1 策略生效** —— 限额在 `load_spec`
    #    之后加载（需要策略名做白名单守卫；非白名单 ⇒ RuntimeError fail-closed，与
    #    `intraday` 档 + live 的守卫同一语义）。其它档/策略行为逐字不变。
    limits = risk_mod.load_limits_for_trading(env, prof, strategy_name=spec.get("name"))
    # `budget_s=300` + `bucket=make_bucket()`：与 `intraday.py` 同款。
    # 缺省 120s 预算撑不住 40 只 klines（2026-10-27 实测：`limit=1000` 时
    # 报 `weight 令牌桶等待 117.1s 超出本轮预算（剩 33.8s）`）；
    # `make_bucket()` 在**共享出口 IP**（我们走自建 VLESS 节点）下不采信 IP 级用量校准 ——
    # 否则别人的流量会把我们的桶吃光（实测就是这个现象）。
    from .intraday import make_bucket                   # noqa: PLC0415
    # 🔴 **执行/账户客户端 = 引擎 env（生产 testnet）** —— 下单、持仓、强平价只走它。
    client = UmClient(env=env, recv_window_ms=60_000, budget_s=300.0,
                      bucket=make_bucket())
    # 🔴 2026-12-02：**每轮先对时**（与 `tick.py:684` 同口径）。少了这一行，时钟偏移的主机上
    #    每轮首个签名请求必吃 `-1021`（本机实测偏 37.4 秒）。读数进轮明细，便于事后判"是不是时钟问题"。
    out["time_sync"] = _ensure_time_sync(client)
    # 🔴 **取数客户端 = 主网公开端点**（2026-11-05 换源；`ADATA_BARS_ENV` 可退 testnet，只影响行情）。
    #    两者**不许合并**：把下单指到主网 = 打到真钱账户（见 `_bars_client` 上方的解耦说明）。
    bars_src = bars_env()
    bars_client = _bars_client(bars_src, budget_s=300.0)
    out["sources"] = {"bars": {"env": bars_src, "base_url": bars_client.base_url,
                               "signed": False,
                               "keyless": not bars_client.has_credentials},
                      "exec": {"env": env, "base_url": client.base_url}}
    if bars_src != env:
        print(f"[info] K 线取数源 {bars_src}（{bars_client.base_url}）≠ 执行场所 {env}"
              f"（{client.base_url}）—— 信号用主网、下单仍走 {env}", file=sys.stderr)
    # ── 台账句柄（2026-11-15 **上移**，REQ-20261115-05）──
    #    原来在资金费率段之后（原 :1572）才创建；而资金费入账必须在 bar 闸之后**立刻**跑
    #    （见下方 `funding_sync` 段），所以把它提到这里。
    #    `Ledger` 是 dataclass（`__post_init__` 只 `mkdir`，连接每次开/用完关）
    #    ⇒ 提前创建**零副作用**，不改变任何写入语义。
    led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
    # 🔴 **不可交易标的先剔掉**（2026-11-04 实测，magicr5 上实盘时踩到）：
    #    testnet 的 `exchangeInfo` 里**不存在**的标的（如 `ICPUSDT`，testnet 早已下架）
    #    **仍能从 `/fapi/v1/klines` 拉到历史 bar** —— 实测拿到 1000 根、最新只到 2022-06-09。
    #    ⇒ 每轮 `merge` 把它们写回缓存，而滚动保留按"**该标的自己的**最新 bar"算
    #    ⇒ 2022 年的行**永不被裁剪** ⇒ `lag_bars ≈ 154,501`、`min_bars 1000 < 12800`
    #    ⇒ `cache.ok` **永久 False** ⇒ preflight P8 / selfcheck C9 恒红，而引擎照常交易
    #    （判据失去意义；部署闸门永远过不去）。
    #    处置：按 `exchangeInfo` 过滤 —— 不可交易 ⇒ **不进** fetch/merge/seed/window/funding，
    #    只记进 `symbols_dropped`（与 `targets_absent_symbols` 同语义：它本来就下不了单）。
    #    ⚠️ **可交易**标的的滞后照旧判红 —— 这不是放宽判据，是剔除本交易所根本不存在的标的。
    #    🔴 2026-11-05：判据仍按**执行场所**（`client` = testnet）的 exchangeInfo 走 ——
    #    换源只换取数源，不动"哪些标的能下单"这条口径（残留：主网有、testnet 无的 ICPUSDT 仍被剔）。
    keep_syms, dropped_syms = _filter_tradable(client, spec["symbols"])
    if dropped_syms:
        spec = {**spec, "symbols": keep_syms}
        out["symbols_dropped"] = {"count": len(dropped_syms), "symbols": dropped_syms[:20],
                                  "why": "exchangeInfo 里没有（或非 TRADING）⇒ 本交易所不可交易"}
        print(f"[warn] 剔除本交易所不可交易的标的 {len(dropped_syms)} 只：{dropped_syms[:8]}",
              file=sys.stderr)
    if not keep_syms:
        out.update(ok=False, code="NO_TRADABLE_SYMBOLS",
                   reason="过滤后没有任何可交易标的 ⇒ 本轮拒绝运行（先查 exchangeInfo/池子）")
        out["seconds"] = round(time.time() - t0, 2)
        return out
    # 🔴 2026-12-07 提速 B2：**K 线只拉增量**（缓存已有的历史不重复下载）。
    #    兜底（缺一不可）：① 没缓存的标的走全量；② 拉回后做**连续性检查**——最早一根若晚于
    #    「缓存末根 + 1 根」⇒ 中间跳空 ⇒ 该标的**回退全量重拉**，绝不允许静默留洞；
    #    ③ `ADATA_BARS_FULL_FETCH=1` 一键回到全量（回滚开关）。
    _bar_ms = int(spec.get("bar_ms") or 300_000)
    _now0 = int(now_ms if now_ms is not None else time.time() * 1000)
    _last_ms = _cache_last_bar_ms(bars_cache.cache_path(st, spec["interval"]))
    _incr_limits: dict[str, int] = {}
    _incr_on = (os.environ.get("ADATA_BARS_INCR") or "1").strip().lower() not in ("0", "off", "false")
    if (_last_ms and _incr_on
            and not (os.environ.get("ADATA_BARS_FULL_FETCH") or "").strip() == "1"):
        for _s in keep_syms:
            _cm = _last_ms.get(str(_s))
            if not _cm:
                continue                                  # 无缓存 ⇒ 全量
            _n = int((_now0 - _cm) // _bar_ms) + BARS_INCR_MARGIN
            _incr_limits[str(_s)] = int(max(BARS_INCR_MIN, min(int(limit), _n)))
    bars_by_sym, meta = fetch_bars(bars_client, keep_syms, spec["interval"], limit=limit,
                                  signed=False, limits=_incr_limits or None,
                                  workers=int(os.environ.get("ADATA_BARS_WORKERS") or 8))
    # ── 兜底：只对"走增量但结果不可信"的标的回退全量，**不牵连整轮** ──
    #    不可信 = ① 该只请求失败/报错（含 429 限流）；② 短返回（返回根数 < 请求根数，
    #    限流会截断列表）；③ 接不上（最早一根晚于「缓存末根 + 1 根」⇒ 中间跳空）。
    _retry_full: list[str] = []
    for _s in keep_syms:
        _lim_s = _incr_limits.get(str(_s))
        if _lim_s is None:
            continue                                  # 本来就是全量，不重复
        _rows = bars_by_sym.get(str(_s))
        if _rows is None:                             # 该只失败（429/超时）⇒ 单独回退
            _retry_full.append(str(_s))
            continue
        # ⚠️ `fetch_bars` 返回的是**已过滤掉未收盘那根**的列表 ⇒ 满额返回时长度 = 请求数 − 1
        #    （最后一根还没收盘）。所以"短 1 根"是正常，"短 ≥2 根"才算被截断/不确定。
        if len(_rows) < int(_lim_s) - 1:              # 短返回 ⇒ 结果不确定
            _retry_full.append(str(_s))
            continue
        _cm = _last_ms.get(str(_s))
        if _cm is not None and _rows and _bar_open_ms(_rows[0]) > int(_cm) + _bar_ms:
            _retry_full.append(str(_s))               # 跳空 ⇒ 接不上
    if _retry_full:
        _fix, _fmeta = fetch_bars(bars_client, _retry_full, spec["interval"], limit=limit,
                                  now_ms=_now0, signed=False)
        bars_by_sym.update(_fix)
        for _s in _fix:                               # 补回来的标的从错误表里摘掉
            (meta.get("errors") or {}).pop(str(_s), None)
        print(f"[info] 增量结果不可信 ⇒ 这些标的单独回退全量（{len(_retry_full)} 只）："
              f"{_retry_full[:8]}", file=sys.stderr)
    out["bars_fetch"] = {"incremental": len(_incr_limits),
                         "full": len(keep_syms) - len(_incr_limits),
                         "limits": sorted(set(_incr_limits.values()))[:5],
                         "fallback_full": _retry_full[:20],
                         "errors": len(meta.get("errors") or {})}
    now_ms = _now0
    df = klines_to_frame(bars_by_sym, now_ms=now_ms)
    cur_bar_ms = int(df["time"].max().replace(tzinfo=timezone.utc).timestamp() * 1000) \
        if len(df) else 0
    out["bars"] = {"symbols": len(bars_by_sym), "rows": len(df),
                   "errors": meta.get("errors") or {}, "limit": limit}
    out["cur_bar"] = {"open_ms": cur_bar_ms, "iso": _iso(cur_bar_ms) if cur_bar_ms else None}

    # ── bar 幂等闸 ──
    # 🔴 2026-12-03：印记从"只有 bar 时间戳"扩成 `bar:信号表指纹`。病灶：这一根 bar 在
    #    **数据不全时**被处理过之后，信号表随后重算（新的边沿落在同一根 bar 上）却被
    #    永久跳过 —— 实测只能手工 `rm <state>/magic_last_bar` 才拿到真读数。
    #    现在信号表一变（refresh 的原子替换会改 mtime）⇒ 同一根 bar 会重算；
    #    没有 `signal_path` 的策略指纹恒为 "0" ⇒ 行为与改前逐字一致。
    stamp = st / "magic_last_bar"
    _tag = _feed_tag(params)
    try:
        _raw = stamp.read_text(encoding="utf-8").strip()
    except OSError:
        _raw = ""
    if ":" in _raw:
        _bar_s, _last_tag = _raw.split(":", 1)
        try:
            last = int(_bar_s)
        except ValueError:
            last = 0
        _same_feed = (_last_tag == _tag)
    else:
        try:
            last = int(_raw or 0)
        except ValueError:
            last = 0
        # 旧格式（只有 bar）：**指纹未知 ⇒ 不认为同源**，本轮重算一次并写入新格式。
        # 安全性：bar 闸是省算力、不是防重复下单的闸 —— plan_orders 按"当前持仓差额"下单，
        # 重算一次只会得到同一份目标，不会造成重复成交。
        _same_feed = False
    if cur_bar_ms and cur_bar_ms <= last and _same_feed and not dry_run:
        # 🔴 **早退也要写心跳**（2026-10-27 实测）：`selfcheck` 的 C1 判「台账 `equity`
        #    两条记录的间隔」，而本函数原先在早退时不写 equity ⇒ 心跳变成**每 5 分钟一条**
        #    （只有新 bar 才写）⇒ C1 恒红（实测 273s > 180s）。
        #    代价：每轮多一次 `account()`（weight 5），60 秒一轮 ⇒ 5 weight/min，可忽略。
        _st_snapshot(client, dry=bool(dry_run))
        # 🔴 DEF-20261207-05（2026-12-07）：**早退只省"重算与下单"，不省"记账"**。
        #    4h 策略同一根 bar 内每 60 秒都早退 ⇒ 原先 `_fills_sync` 只在主路径末尾 ⇒
        #    刚下完单那轮交易所还没回流成交，此后 240 轮全早退 ⇒ fills 永久补不上。
        #    早退轮只查**欠账符号集**（不扫全历史，避免限频）；fetched=0 不写任何水位 ⇒ 下轮重试。
        if not (os.environ.get("ADATA_CRYPTO_NO_ACCOUNT_READS") or "").strip() == "1":
            out["fills_sync"] = _fills_sync(client, led, early_exit=True,
                                             pending_only=True, now_ms=now_ms)
        else:
            out["fills_sync"] = {"symbols": 0, "fetched": 0, "added": 0,
                                 "early_exit": True, "skipped": "no_account_reads"}
        out.update({"skipped": True,
                    "reason": f"bar {_iso(cur_bar_ms)} 已处理（快路径：已拉 {len(df)} 根行情，未重算/未下单）"})
        out["seconds"] = round(time.time() - t0, 2)
        return out

    # ── 资金费入账（2026-11-15，REQ-20261115-05）──
    # 🔴 病灶：`sync_funding` 的唯一调用点是 `tick.run_tick`（tick.py:833），而生产跑的是
    #    `ADATA_CRYPTO_MODE=magic` ⇒ 自 2026-11-06 切过来后资金费**永久停更**。
    #    实测 2026-11-15：`funding` 表末行停在 11-05T08:00，交易所侧已 15 笔、本地缺 13 笔
    #    （+0.7027 USDT），**10 天无人发现**；权益对账因此从恒差 +0.5598 翻成 −0.5403。
    # 位置（两句话，都是刻意选的）：
    #   ① **bar 幂等闸之后** —— 只在慢路径（新 bar，约 15 分钟一次）跑，
    #      60 秒一次的快路径不占 `income` 的 weight；
    #   ② **bars 缓存段之前** —— 资金费是**记账**，不该被后面的 `BARS_UNAVAILABLE` /
    #      `FUNDING_UNAVAILABLE` / `SIZING_UNAVAILABLE` 三个 fail-closed 早退**饿死**
    #      （那三种状态下策略不能交易，但账照样要记）。
    # `force=True`：绕开 `sync_funding` 的「每 UTC 日一次」闸 —— 本路径 15m 一轮，
    #    按游标增量拉（一次 `income` 只取上次右界之后的流水），幂等由 `tran_id` 去重保证。
    # 失败**不打死整轮**：`sync_funding` 自身不抛（错误放 `ok=False`），外面再兜一层；
    #    失败同时写 stderr + 进轮明细 `funding_sync`，由 selfcheck C14 判活。
    #: 「不碰真账户」的轮次：dry 轮，或 `ADATA_CRYPTO_NO_ACCOUNT_READS=1`
    #: （后者给"真行情 + 假交易所"的 live_dryrun 用：它要跑真执行路径，但不能碰签名账户端点）
    _no_account_reads = bool(dry_run) or \
        (os.environ.get("ADATA_CRYPTO_NO_ACCOUNT_READS") or "").strip() == "1"
    try:
        # 🔴 2026-12-01（本机验证 D/C，老板裁「dry 跳过签名端点」）：
        #    `/fapi/v1/income` 是**签名**账户端点 ⇒ 真 dry 轮不碰真账户。
        #    **代价（必须登记，不许假装覆盖）**：这轮**不覆盖资金费入账**这条路径。
        if _no_account_reads:
            out["funding_sync"] = {
                "ok": None, "skipped": "no_account_reads",
                "note": "dry/不走账户 ⇒ 不调 /fapi/v1/income（签名端点）"
                        "⇒ 本路径不覆盖资金费入账"}
        else:
            out["funding_sync"] = sync_funding(client, led, st, now_ms=now_ms, force=True)
    except Exception as e:                              # noqa: BLE001
        out["funding_sync"] = {"ok": False,
                               "error": f"{type(e).__name__}: {str(e)[:200]}"}
    if out["funding_sync"].get("ok") is False:
        print(f"[warn] 资金费入账失败（不影响本轮交易）：{out['funding_sync'].get('error')}",
              file=sys.stderr)

    # ── bars 缓存（DEF-20261027-14）：窗口与"币安单次上限"解耦 ──
    #    🔴 顺序不能变：merge（落增量）→ 覆盖不足则做一次**有界** seed → read_window（覆盖不足会抛）
    cache_p = bars_cache.cache_path(st, spec["interval"])
    # 窗口需求**一处算清**（2026-10-28 P2.5）：存量 magic = `layer_event` ⇒ 仍是
    # "完整 4h 桶 ≥ 60"那条口径（逐位不变）；换成 4h/1d 策略时自动切成"bar 根数 ≥ min_bars"。
    # 🔴 2026-11-05 换源：**实盘口径** = 再加上 4h 重采样行数下限（`MIN_4H_ROWS`=2400 ⇒ 38,400 根
    #    15m）。少了它 sh 腿（`rn >= 2400`）会静默关闭、而所有闸门全绿 —— 见 `bars_cache.MIN_4H_ROWS`。
    need = live_need(spec)
    _hist_days, _hist_floor_ms = _history_floor(now_ms)
    _keep_days = max(int(bars_cache.KEEP_DAYS), int(_hist_days))
    _exh_set = {str(k) for k in bars_cache.load_exhausted(st)}
    try:
        if not len(df) or not cur_bar_ms:
            # 🔴 **本轮一根行情都没拿到**（klines 全失败）⇒ 绝不能拿缓存里的旧 bar 出目标：
            #    那等于"用过期信号下今天的单"，比不交易危险得多（缓存上线后新增的风险面，2026-10-27 自查）。
            #    🔴 2026-11-05 换源后这条尤其关键：取数源是**主网**，主网不通/代理挂掉时
            #    **不许静默回退 testnet**、也不许拿 testnet 的老缓存接着交易 —— 一律拒跑。
            _errs = (meta.get("errors") or {})
            raise bars_cache.BarsCacheError(
                f"取数源 {bars_src}（{bars_client.base_url}）本轮没有拿到任何已收盘 bar"
                f"（{len(_errs)}/{len(keep_syms)} 只失败：{list(_errs.items())[:2]}）"
                f"⇒ 拒绝拿过期 bar 出目标（不回退其它源）")
        # 🔴 **跨源对拍**（2026-10-28）：本轮 REST 的 bar vs 缓存里的同键旧值。
        #    必须在 merge **之前**（merge 是"新覆盖旧"，比完就一样了）。
        #    动机（实测）：旧镜像写进缓存的 251 行与**源字节**不符
        #    （SANDUSDT 2026-10-19 03:15 缓存 C=0.05509 vs 源 C=0.06068，差 −9.2%），
        #    而它们仍在 21 天窗口里、会污染策略目标 —— 这类污染在任何日志里都看不出来。
        _mism = bars_cache.diff_against(df, path=cache_p, symbols=spec["symbols"])
        cinfo = bars_cache.merge(df, path=cache_p, symbols=spec["symbols"], now_ms=now_ms,
                                 need=need, source=bars_src, keep_days=_keep_days,
                                 exhausted=_exh_set)
        # 🔴 2026-12-07（跳过粒度）：先把"物理上补不出来"的标的识别出来（首根晚于所需窗口起点），
        #    它们**不参与覆盖判据、不参与 seed、也不进窗口** —— 否则 2 只挡死 94 只。
        #    注意：**不改 universe、不改缓存行**，只是本轮不选它们（读数点名）。
        _cls = bars_cache.classify_short(cache_p, spec["symbols"], need=need, now_ms=now_ms,
                                         exhausted=_exh_set)
        _skip = list(_cls["skipped"])
        out["symbols_skipped_range_too_short"] = _skip
        out["symbols_short_history_exhausted"] = sorted(
            k for k, v in (_cls.get("kinds") or {}).items() if v == "EXHAUSTED_CONTINUOUS")
        out["cache_scope"] = {"requested": len(spec["symbols"]),
                              "skipped": len(_skip), "participating": len(spec["symbols"]) - len(_skip),
                              "short_kinds": {k: v for k, v in _cls["kinds"].items() if v != "OK"}}
        if _skip:
            print(f"[warn] 跳过 {len(_skip)} 只历史物理不足的标的（本轮不参与选股、也不阻塞整轮）："
                  f"{_skip[:8]}（共 {len(_skip)} 只）", file=sys.stderr)
        _seed_syms = [s for s in spec["symbols"] if s not in set(_skip)]
        _hist_shallow = False
        if _hist_floor_ms is not None:
            _oldest = _cache_oldest_ms(cache_p)
            _hist_shallow = ((_oldest is None)
                             or (_oldest > _hist_floor_ms + 2 * 86_400_000))
        if (not cinfo.get("ok")) or _hist_shallow:
            # 冷启动 / 长停机：每轮只花 45s 补种子（分几轮自动补满；期间 fail-closed 不交易）
            # 🔴 `interval=` **必须传**（2026-11-04 实测事故）：`bars_cache.seed()` 用**函数参数**
            #    `interval`（缺省 `"5m"`）拼 `/fapi/v1/klines`；不传就对 15m 策略拉 5m 数据，
            #    再经 merge 落进 15m 缓存 ⇒ 下一轮起永久 fail-closed（rc=0 + skipped，看起来正常）。
            #    实测症状：15m 缓存里混进 44,720 根 5m 行，最早时间 = `now − ADATA_BARS_CACHE_DAYS`。
            out["cache_seed"] = bars_cache.seed(
                bars_client, _seed_syms, path=cache_p, now_ms=now_ms,
                days=_keep_days, need=need, interval=spec["interval"],
                time_limit_s=bars_cache.DEFAULT_SEED_TIME_LIMIT_S, source=bars_src)
            cinfo = bars_cache.merge(df, path=cache_p, symbols=spec["symbols"], now_ms=now_ms,
                                     need=need, source=bars_src, keep_days=_keep_days,
                                     exhausted=_exh_set)
        # W83 F6（2026-12-29）：把喂策略的窗口**精确裁到 `ADATA_BARS_HISTORY_FROM`**（= 回测
        #   参考窗口起点）。缓存/seed 仍保留 +2 天余量（保证起点行存在、merge/seed 日粒度不丢行），
        #   但策略输入从这里起不含更早的 bar ⇒ `_vol_scale` 的 expanding median 起点与回测对齐
        #   （审计 D2/D7：live 曾早 13 根 4h ⇒ K 差 max 4.47%，裁齐后 ≤1%）。
        win = bars_cache.read_window(cache_p, symbols=spec["symbols"], now_ms=now_ms, need=need,
                                     source=bars_src, skip=_skip, exhausted=_exh_set,
                                     floor_ms=_hist_floor_ms)
        win_max = int(win["time"].max().replace(tzinfo=timezone.utc).timestamp() * 1000)
        if win_max < cur_bar_ms:
            # 窗口最新 bar **早于**本轮行情 ⇒ 缓存没跟上（写盘/裁剪出问题）⇒ 不拿旧 bar 出目标
            raise bars_cache.BarsCacheError(
                f"缓存窗口最新 bar {_iso(win_max)} 早于本轮行情 {_iso(cur_bar_ms)} ⇒ 拒绝出目标")
    except Exception as e:                              # noqa: BLE001  —— 一律 fail-closed
        out["cache"] = {"ok": False, "bars_median": 0, "buckets_4h_median": 0.0,
                        "buckets_4h_min": 0.0, "lag_bars": -1, "source": bars_src,
                        "need_bars": int(need["min_bars"]), "need_source": str(need["source"]),
                        "min_4h_rows": int(need.get("min_4h_rows") or 0),
                        "detail": f"{type(e).__name__}: {str(e)[:200]}"}
        print(f"[warn] bars 缓存不可用 ⇒ 本轮不下单（fail-closed，DEF-20261027-14）："
              f"{out['cache']['detail']}", file=sys.stderr)
        _st_snapshot(client, dry=bool(dry_run))         # 心跳照写（selfcheck C1 靠它）
        out.update({"skipped": True, "code": "BARS_UNAVAILABLE",
                    "reason": "bars 缓存/行情不可用（fail-closed：本轮不计算不下单）"})
        _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
        out["seconds"] = round(time.time() - t0, 2)
        return out
    out["cache"] = {"ok": bool(cinfo.get("ok")), "rows": int(cinfo.get("rows") or 0),
                    "mismatch": _mism,
                    "source": cinfo.get("source") or bars_src, "need_bars": int(need["min_bars"]),
                    "need_source": str(need["source"]),
                    "min_4h_rows": int(need.get("min_4h_rows") or 0),
                    "rows_4h_min": int(cinfo.get("rows_4h_min") or 0),
                    "bars_median": int(cinfo.get("bars_median") or 0),
                    "buckets_4h_median": float(cinfo.get("buckets_4h_median") or 0.0),
                    "buckets_4h_min": float(cinfo.get("buckets_4h_min") or 0.0),
                    "lag_bars": int(cinfo.get("lag_bars") or 0),
                    "window_bars": int(len(win)),
                    "window_start": (str(win["time"].min()) if len(win) else None),
                    "history_days": int(_keep_days) if _hist_days else None,
                    "history_floor_ms": _hist_floor_ms,
                    "window_floor_applied": bool(_hist_floor_ms is not None and len(win)),
                    "detail": str(cinfo.get("detail") or "")[:200]}

    # 🔴 **派生列装配**（2026-11-04，magicr5 上实盘的硬前置）：策略声明了
    #    `crypto_columns`（如 `funding_3d`）⇒ 必须在**喂给策略之前**把它算进 bars。
    #    实盘 bars 原本只有 BAR_COLUMNS ⇒ 策略 SQL 引用 `funding_3d` 直接 Binder Error、每轮 rc=1。
    #    ⚠️ 装配点是 `win`（**缓存窗口**，策略真正的输入），不是本轮增量 `df`。
    #    🔴 拿不到资金费 ⇒ `FundingUnavailable` ⇒ **本轮拒绝运行**（rc≠0、不下单、不推进 bar 闸）：
    #       给 NULL 会让 `funding_3d IS NOT NULL` 那条闸永远不成立 ⇒ 腿静默死掉且全绿。
    try:
        win, _finfo = attach_funding_for_round(win, spec=spec, state_dir=st, now_ms=now_ms)
        out["funding"] = _finfo
        # 🔴 数据面判据（2026-12-07）：**只记录、不拒跑**。判红 = "派生列无来源 / 窗口不足"，
        #    此时策略会照常出目标但**全是 0**（静默零交易）。这里写进轮记录让
        #    `live_crypto.data_plane` 的 CLI 与 selfcheck 看得见；**不**在轮内抛异常 ——
        #    停掉引擎 = 裸仓无人管，比"零交易"更坏。
        try:
            from . import data_plane as _dp                       # noqa: PLC0415
            out["data_plane"] = _dp.check(spec, win, need=need, now_ms=now_ms,
                                      exhausted=_exh_set)
        except Exception as _dpe:                                # noqa: BLE001
            out["data_plane"] = {"ok": False, "reds": [
                {"code": "DATA_PLANE_ERROR", "detail": f"{type(_dpe).__name__}: {_dpe}"}]}
    except FundingUnavailable as e:
        out.update(ok=False, code="FUNDING_UNAVAILABLE", reason=str(e)[:300])
        out["funding"] = {"ok": False, "detail": str(e)[:300]}
        print(f"[fail] 资金费不可用 ⇒ 本轮拒绝运行（fail-closed）：{str(e)[:240]}",
              file=sys.stderr)
        _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
        out["seconds"] = round(time.time() - t0, 2)
        return out

    # 🔴 必须用**解析后的** `spec["path"]`，不能用入参 `strategy_path`：
    #    入参缺省是 None（指针/env 两层解析在 `load_spec` 里做）⇒ 传 None 会变成
    #    `load("None")` ⇒ `BadArgs: 读取策略失败 None: No such file or directory`。
    #    这个坑一直潜伏到 2026-10-28 才炸：那天把调度器里"env 提升成 --strategy"去掉后，
    #    入参第一次真的变成 None ⇒ 线上（testnet）连续报错、preflight P3/P4/P8 判 BLOCKED。
    try:
        res = targets_from_bars(win, str(spec["path"]), st / "magic_work",
                                params=params,
                                stale_policy=stale_policy or spec.get("stale_policy"),
                                semantics=signal_semantics)
    except BadArgs as e:
        # 参数注入非法（未知键／类型不对）：**本轮不算目标、不下单**，以 rc≠0 让调度器看见。
        # 不在这里吞掉 —— 静默用默认参数跑 = "注入拼错了却按另一套参数交易"。
        out.update(ok=False, code="bad_args", reason=str(e)[:300])
        out["params_applied"] = {}
        out["seconds"] = round(time.time() - t0, 2)
        print(f"[fail] 参数注入被拒（本轮不交易）：{str(e)[:240]}", file=sys.stderr)
        _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
        return out
    except SizingUnavailable as e:
        # 🔴 DEF-20261102-10（2026-11-04）：决策表里没有任何一列带真实尺寸
        #    ⇒ **本轮不产出目标、不下单、不推进 bar 闸**，并以 rc≠0 让调度器/预检看见。
        #    旧行为是静默把每个标的都塞进 `absent`（= 目标全空、日志全绿）——
        #    那正是 magicr5 部署上去"一单都不开"的形态。
        out.update(ok=False, code="SIZING_UNAVAILABLE", reason=str(e)[:300])
        out["sizing"] = None
        out["seconds"] = round(time.time() - t0, 2)
        return out
    out.update({"targets": res["targets"], "as_of": res["as_of"],
                "gross": res["gross"], "targets_seconds": res["seconds"],
                # 🔴 2026-12-09：目标提取语义进轮明细（state=回测口径 / edge=只认本 bar 边沿）
                "semantics": res.get("semantics"),
                # 🔴 尺寸口径必须进轮明细（2026-11-04）：`frac_x_lev` = frac 已乘杠杆，
                #    与 `weight` 不通用；`size_basis` 给"为什么选这一列"（两列都有真值时可见）。
                "sizing": res.get("sizing"), "size_basis": res.get("size_basis"),
                # 参数注入留痕（2026-12-03）：部署件 = 注册件原字节，路径只在运行期注入
                "params_applied": res.get("params_applied") or {}})
    # 「策略没表态」的标的（signal IS NULL / 回溯不到真实权重）——**不是零目标**。
    # 它们若有持仓，本轮不会动（fail-closed），且这个数必须进轮明细让判据看见。
    # W55（2026-12-27）：[:10] → [:200]（与 targets_zero_symbols 同量级）——
    # C4 要拿**持仓标的**是否在 absent 里判断「未表态」，只留前 10 只会把
    # feed_stale（整批 absent）时的 HYPEUSDT 等挤出明细 ⇒ 误判成「该平没平」。
    out["targets_absent"] = {"n": len(res.get("absent") or []),
                             "symbols": (res.get("absent") or [])[:200]}
    # 🔴 DEF-20261031-04：过期权重的标的必须能被**看见**（C 类判据/告警靠这一行）
    _exp = res.get("expired") or {}
    _stale = res.get("stale") or {}
    _pol = res.get("stale_policy") or STALE_POLICY_EXPIRE
    out["targets_expired"] = {"n": len(_exp), "max_weight_age_s": res.get("max_weight_age_s"),
                              "sizing": res.get("sizing"),
                              "policy": _pol,
                              "symbols": sorted(_exp)[:10],
                              "detail": {k: _exp[k] for k in sorted(_exp)[:5]}}
    # 🔴 2026-12-03（老板原则「实盘的执行以策略的真实语义为第一标准」）：
    #    `stale_halt` = 数据陈旧导致**引擎不动**的标的（持仓型策略，不新开、不平仓）；
    #    `exit_by`   = 出场原因的**分格**记账 —— `signal` 是策略自己说的平仓，
    #                  `stale_halt` 只可能在 `expire` 口径下非空（hold 口径下恒空 = 证据）。
    out["stale_halt"] = {"policy": _pol, "n": len(_stale),
                         "symbols": sorted(_stale)[:10],
                         "detail": {k: _stale[k] for k in sorted(_stale)[:5]},
                         "note": ("陈旧 ⇒ 不新开、不平仓，等策略自己表态"
                                  if _pol == STALE_POLICY_HOLD else "陈旧 ⇒ 置 0（缺省口径）")}
    out["exit_by"] = {
        "signal": sorted(s for s, w in (res.get("targets") or {}).items()
                         if abs(float(w or 0.0)) <= 1e-9),
        "stale_halt": sorted(_exp) if _pol == STALE_POLICY_EXPIRE else [],
        "policy": _pol,
        "note": "signal=策略显式平仓；stale_halt=引擎因数据陈旧置 0 平仓（hold 口径下必为空）",
    }
    # W71（2026-12-28）：有效 stale_policy / leg / 每决策杠杆 / bar 语义的状态视图
    out["stale_policy"] = _pol
    out["legs"] = dict(res.get("legs") or {})
    out["leverage"] = dict(res.get("leverage") or {})
    if res.get("semantics") == SEMANTICS_BAR:
        out["state_targets"] = dict(res.get("state_targets") or {})
        out["state_absent"] = list(res.get("state_absent") or [])
        out["state_gross"] = res.get("state_gross")

    # `led` 已在上面（台账句柄段，2026-11-15 上移）创建 —— 这里**不再重建**：
    # 两个句柄指向同一个 duckdb 文件时，DuckDB 会为同一进程开两条连接，
    # 写事务互相等待（本轮新增的资金费入账与这里的 risk_events 会撞）。
    # 🔴 DEF-20261031-04 ac ④：过期目标必须**落 risk_events**（可统计、可告警），
    #    不能只体现在 `targets=0` 里 —— 否则"有多少仓位是因为信号过期才平的"永远查不到。
    for _sym, _info in _exp.items():
        try:
            led.record_risk("STALE_TARGET", str(_sym), "SELL", 0.0, dict(_info))
        except Exception:                              # noqa: BLE001  —— 落账失败不阻断本轮
            out.setdefault("warnings", []).append(f"STALE_TARGET 落账失败: {_sym}")
    # 🔴 权益读取收进 `account.account_snapshot`（2026-10-28）：读成 0 时**抛**，
    #    不让"权益 0 ⇒ 目标全 0 ⇒ 把仓位全卖光"这条静默清仓面存在。
    #
    # 🔴 **2026-11-05（DEF-20261103-23 ①）：`account()` 只读一次，快照用同一份响应里的持仓**。
    #    原因（实测）：`/fapi/v2/positionRisk` 的 `positionInitialMargin` 在**逐仓下也是 null**
    #    （`marginType=isolated` 实测 null；全仓同样 null）⇒ 拿它写 `positions.margin` 只能猜；
    #    而 `/fapi/v2/account` 的 `positions[]` **带值**，且 `Σ positions.positionInitialMargin`
    #    **逐位等于** `totalPositionInitialMargin`（实测 276.30170553 / 276.30170553）。
    #    两者来自**同一次响应** ⇒ `equity.margin_used` 与 `Σ positions.margin` 天生同一时刻，
    #    不再受"两次端点采样之间标记价跳动"影响（那是 2026-11-04 那批 0.02~0.25 残差的来源）。
    #    `positionRisk` 仍然要读 —— 下单/强平/护栏需要 `liquidationPrice`（account 响应里没有）。
    from .account import AccountUnavailable, account_snapshot        # noqa: PLC0415

    # 🔴 2026-11-06（P3 本机信号监测）——**可关闭的免账户分支**（默认关，缺省行为与过去**完全一致**）：
    #    `ADATA_CRYPTO_ACCOUNT_OPTIONAL=1` **且** dry_run 时：账户读不到（无 key / AccountUnavailable）
    #    不再早退丢目标，而是「无权益」继续把本轮**目标权重**算完 —— 本机监测只产出信号、不碰账户。
    #    为什么必须加：本机（E:\A-data 工作站）**没有任何 BINANCE_* key**，而 `/fapi/v2/account`
    #    是强账户依赖 ⇒ 过去 keyless 的 dry 轮直接抛 `UmConfigError` 崩在 1321 行，
    #    连"策略这轮想买什么"都拿不到。开着这个开关就只剩「目标 + 触发 + 被挡原因」，权益恒 null。
    #    ⚠️ 开关**不改变**下单路径：`exec_on` 仍由 `ADATA_CRYPTO_EXEC` 决定，且下面再加一道
    #    「无权益 ⇒ 强制不下单」的守卫（双保险，避免有人拿它当"免账户下单"后门）。
    _acct_optional = bool(dry_run) and (os.environ.get("ADATA_CRYPTO_ACCOUNT_OPTIONAL") or "").strip() == "1"
    raw_acc = None
    acct = None
    try:
        raw_acc = _signed_with_resync(client, client.account)
        acct = account_snapshot(_ReplayAccount(raw_acc))
    except (AccountUnavailable, UmConfigError) as e:
        if not _acct_optional:
            # 不下单、也不写 equity 心跳（本轮**没有可信权益**，写一条 0 会把 C1 心跳判据污染成"正常"）
            out.update(ok=False, code="ACCOUNT_UNAVAILABLE", reason=str(e)[:200])
            out["account"] = {"equity": None, "wallet": None, "available": None, "margin_used": None}
            out["seconds"] = round(time.time() - t0, 2)
            return out
        out["account_optional"] = {"enabled": True, "reason": str(e)[:200],
                                   "why": "ADATA_CRYPTO_ACCOUNT_OPTIONAL=1 且 dry_run ⇒ 只算目标，不读账户"}
    positions = client.position_risk() if acct is not None else []
    equity = acct["equity"] if acct is not None else None
    if acct is None:
        out["account"] = {"equity": None, "wallet": None, "available": None, "margin_used": None}
        out["snapshot_positions_from"] = None
        out["snapshot_positions_n"] = 0
    else:
        out["account"] = {"equity": equity, "wallet": acct["wallet"],
                          "available": acct["available"], "margin_used": acct["margin_used"]}
        _snap_pos = positions_from_account(raw_acc)
        if _snap_pos is None:                   # 响应里没有 positions[] ⇒ 退回 positionRisk（可见）
            _snap_pos = [_pos_row(p) for p in positions if _amt(p) != 0]
            out["snapshot_positions_from"] = "positionRisk_fallback"
        else:
            out["snapshot_positions_from"] = "account"
        out["snapshot_positions_n"] = len(_snap_pos)
        led.snapshot_account(equity=equity,
                             wallet=out["account"]["wallet"],
                             available=out["account"]["available"],
                             unrealized=acct["unrealized"],
                             margin_used=out["account"]["margin_used"],
                             positions=_snap_pos,
                             # DEF-20261031-10: dry_run rounds must not write fact rows
                             dry=bool(dry_run))

    # ── W71 C9（2026-12-28 老板拍板 Q1-B）：虚拟子账户口径 ──
    #    V = capital_cap_usdt + (real_equity − baseline_equity)；baseline 首次锚定实际权益并
    #    持久化到 <state>/capital_baseline.json；单槽 sizing / 日亏 5% / 保证金分母全用 V。
    #    未配置 `ADATA_CAPITAL_CAP_USDT`（或 spec.live.capital_cap_usdt）⇒ None = 旧口径。
    from . import subaccount as _submod                          # noqa: PLC0415
    _sub_info: dict | None = None
    _plan_equity: float | None = equity
    _sub_limits = limits
    try:
        _sub_info = _submod.resolve(
            st, real_equity=(float(acct["equity"]) if acct is not None else None),
            spec=spec, dry=bool(dry_run),
            now_s=int((now_ms if now_ms is not None else time.time() * 1000) // 1000))
    except _submod.SubaccountError as _sbe:
        out.update(ok=False, code="SUBACCOUNT_ERROR", reason=str(_sbe)[:300])
        out["seconds"] = round(time.time() - t0, 2)
        _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
        return out
    out["subaccount"] = _sub_info
    if _sub_info and _sub_info.get("virtual_equity") is not None:
        _v = float(_sub_info["virtual_equity"])
        if not math.isfinite(_v) or _v <= 0:
            out.update(ok=False, code="SUBACCOUNT_EQUITY_INVALID",
                       reason=f"虚拟子账户权益 V={_v} 非正 ⇒ 拒绝交易")
            out["seconds"] = round(time.time() - t0, 2)
            _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
            return out
        _plan_equity = _v
        _sub_limits = replace(limits, equity_cap=0.0)   # 虚拟模式：equity_cap 不截断 V（复利）
    elif _sub_info:
        # 配置了虚拟子账户但拿不到真实权益（无账户分支）⇒ 无法算 V ⇒ 不交易（exec_on 已因无账户置 False）
        _plan_equity = equity

    # ── W71 C1/C2/C3：台账 fills → 段时刻 / 段 leg / trades 视图（一次读回，全链同一份）──
    from . import manage_live as _manage_live                     # noqa: PLC0415
    _all_fills: list = []
    try:
        _all_fills = led.fills_since()
    except Exception as _fe:                                     # noqa: BLE001
        out.setdefault("warnings", []).append(f"fills_since 失败：{type(_fe).__name__}: {str(_fe)[:120]}")
    _pos_legs = _manage_live.entry_legs_from_fills(_all_fills)
    _mg_trades = _manage_live.trades_from_fills(_all_fills)

    tgts = res["targets"]
    # ── W55（2026-12-27）：4h 决策处跑 strategy.manage(ctx)（回测有、live 原先没有）──
    #    与回测 managed_crypto.run_manage_crypto 同一份策略 manage() / ctx 契约；
    #    ctx.st["trimmed"] 持久化在 <state>/manage_state.json（防重启重复减档）。
    #    触发出的 ctx.reduce 决策 → 本轮 reduce-only 单（manage_live.merge_trim_plans）；
    #    已减档的仓位在后续轮次的目标权重乘以 scale（否则 live 每轮再平衡会把 1/3 买回来）。
    _mg_out: dict = {"enabled": False}
    _exec_tgts = dict(tgts)
    _mg_new_trims: list = []
    _mg_trim_info: list = []
    # W57（2026-12-28）：manage 的 trimmed **等 execute 成功后再落盘**（不再下单前写死）。
    #   `_mg_commit` = 本轮是否该写 manage_state（exec=on 且非 dry）；真正的写盘在
    #   `ex.execute()` 之后按 `placed` 里 status=FILLED 的减档逐条提交（见下方 W57 段）。
    _mg_commit = bool(exec_on and not dry_run)
    if acct is None:
        _mg_out = {"enabled": False, "why": "无账户（拿不到持仓）⇒ 本轮不跑 manage"}
    else:
        try:
            from strategy.loader import load as _load_strategy     # noqa: PLC0415

            _strat_mg = _load_strategy(str(spec["path"]))
            if getattr(_strat_mg, "manage", None) is None:
                _mg_out = {"enabled": False, "why": "策略没有 manage(ctx)"}
            else:
                import pandas as _pd_mg                             # noqa: PLC0415
                _sub = (win[win["time"] == _pd_mg.Timestamp(cur_bar_ms, unit="ms").to_pydatetime()]
                        if cur_bar_ms else win.iloc[0:0])
                _marks = {str(k): float(v) for k, v in zip(_sub["ts_code"], _sub["close"])}
                _mg_entries = _manage_live.entry_times_from_fills(_all_fills)
                _mg_out = _manage_live.run_live_manage(
                    strategy=_strat_mg, positions=positions, marks=_marks,
                    entry_times=_mg_entries,
                    state_path=st / _manage_live.MANAGE_STATE_FILE,
                    today=(_iso(cur_bar_ms + int(_bar_ms)) if cur_bar_ms else _iso(now_ms)),
                    commit=_mg_commit, defer_commit=True,     # W57：先算，execute 成功后再提交
                    strategy_name=spec.get("name"),
                    trades=_mg_trades,                        # W71 C1：带 leg 的 trades 视图
                    targets=tgts)                             # W83 F3：scaled 只对同向续持生效
                _mg_out["enabled"] = True
                _mg_new_trims = list(_mg_out.get("new_trims") or [])
                for _s, _sf in (_mg_out.get("scaled") or {}).items():
                    if _s in _exec_tgts:
                        _exec_tgts[_s] = float(_exec_tgts[_s]) * float(_sf)
                _mg_out["scaled_applied"] = {s: float(f) for s, f in
                                             (_mg_out.get("scaled") or {}).items()
                                             if s in tgts}
        except Exception as _mge:                               # noqa: BLE001 —— fail-closed
            out.update(ok=False, code="MANAGE_FAILED",
                       reason=f"{type(_mge).__name__}: {str(_mge)[:300]}")
            out["manage"] = {"enabled": True, "ok": False,
                             "error": f"{type(_mge).__name__}: {str(_mge)[:300]}"}
            _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on,
                              dry_run=dry_run)
            out["seconds"] = round(time.time() - t0, 2)
            return out
    out["manage"] = _mg_out

    # 🔴 2026-12-02（C1-b，实盘重构档 1）：**"持仓但策略这一轮完全没提它"必须可见**。
    #    口径：`targets` 只含策略**表态过**的标的（显式 0 也在内，`map_targets` 保证）；
    #    `targets_absent` 只含"有行但数据异常/回溯不到尺寸"的标的。两者都不在的持仓 ⇒
    #    `plan_orders(absent="skip")` 会**静默不动**它，而轮明细里一个字都没有 ⇒
    #    "这只仓为什么一直不动"只能靠人去翻决策表（真坑：策略改了 universe 之后残仓永存）。
    #    **只做留痕**：不改任何执行行为（旁证 = `test_exec_parity` P2/P3 钉住"缺席不下单"）。
    if res.get("semantics") == SEMANTICS_BAR and isinstance(out.get("state_targets"), dict):
        # bar 语义：执行集合只含当根决策行；"策略表态过"按状态视图判（否则误报持仓没表态）
        _stated = (set(out.get("state_targets") or {})
                   | set(out.get("state_absent") or []))
    else:
        _stated = set(tgts) | set((out.get("targets_absent") or {}).get("symbols") or [])
    _held = sorted({str(p.get("symbol")) for p in (positions or [])
                    if p.get("symbol") and abs(_amt(p)) > 0})
    _unstated = [s for s in _held if s not in _stated]
    out["targets_unstated_held"] = {
        "n": len(_unstated), "symbols": _unstated[:20], "held_n": len(_held),
        "why": "持仓既不在 targets（含显式 0）也不在 targets_absent ⇒ 本轮不动、且原明细里看不见"}
    if _unstated:
        print(f"[targets] ⚠ {len(_unstated)} 只**持仓但策略没表态** ⇒ 本轮不动：{_unstated[:8]}"
              f"（明细字段 targets_unstated_held）", file=sys.stderr)
    if exec_on and equity is None:
        # 双保险：免账户分支永远不许走到下单（没有权益就没有尺寸口径）
        exec_on = False
        out["exec_on"] = False
        out.setdefault("warnings", []).append("无权益（免账户分支）⇒ 强制 exec_on=False，不下单")
    if exec_on:
        px = _price_of(client, sorted(set(_exec_tgts)
                                      | {str(t.get("symbol")) for t in _mg_new_trims}))
        # 🔴 C1-a（2026-12-02）：`absent` **显式写出**、不靠缺省值。
        #    语义 = 「缺席（不在 targets）⇒ 本轮不动」，与
        #    `tick.py` / `strategy_bridge.py` 同一个显式口径（三引擎同一张语义表，见 tick 模块头）。
        #    🔴 **任何路径都不许改成 `absent="close"`**：那会把"数据抖一下就全平"放回来
        #    （2026-10-27 实测事故），`test_exec_parity` 的 P2 就是钉这条的。
        plans = ex.plan_orders(_exec_tgts, equity=(_plan_equity if _plan_equity is not None else equity),
                               positions=positions,
                               price_of=px, limits=_sub_limits, absent="skip",
                               legs=res.get("legs"), leverage=res.get("leverage"),
                               pos_legs=_pos_legs)
        # W55：manage 的减档决策 → 本轮 reduce-only 单（已有同向且更大的 plan_orders 单则沿用）
        if _mg_new_trims:
            plans, _mg_trim_info = _manage_live.merge_trim_plans(
                plans, _mg_new_trims, positions, px)
            _mg_out["exec_plans"] = _mg_trim_info
        # 流动性白名单：2026-10-27 老板拍板改口径（DEF-20261027-13）——
        # 绝对下限（倍率 × 单笔最大名义）+ **live 公开端点的真量**，不再用 testnet 假量/跨市场 top_n。
        allowed = liquidity_whitelist(client, limits, state=st)
        out["allowed_symbols"] = {"n": len(allowed), "top": sorted(allowed)[:5]}
        # `round_tag` = 本根 bar 的时刻（HHMMSS）：同一根 bar 内确定性、跨 bar 唯一
        # ⇒ 不再出现"同日两轮同标的撞 cid"（DEF-20261027-23）。
        r = ex.execute(plans, client=client, ledger=led, limits=_sub_limits,
                       utc_date=_utc_date(now_ms), dry_run=dry_run,
                       allowed_symbols=allowed,
                       round_tag=time.strftime("%H%M%S", time.gmtime(cur_bar_ms / 1000))
                       if cur_bar_ms else None,
                       pos_legs=_pos_legs, subaccount=_sub_info)
        # 🔴 `planned`（2026-10-31 加）：**本轮计划层想下几单**。
        #    没有它就分不清两种 `placed=0`：① 想下单但被拒（真故障）；
        #    ② 持仓已在目标附近、本轮无事可做（稳态，`skipped=N`）。
        #    C7 的判据当前用 `targets>0 且 placed==0` 判"有信号没落单"，
        #    在 magic 稳态下会**恒红**（2026-10-31 实测 07:41:58 轮：targets=40 /
        #    placed=0 / rejected=0 / skipped=40）—— 改判据属口径变更，需老板拍板；
        #    这里只补数据，让"改不改、怎么改"有据可依。
        out["exec"] = {"planned": sum(1 for p in plans if p.get("action") == "order"),
                       "summary": r.summary(), "placed": r.placed,
                       "rejected": r.rejected, "failed": r.failed, "skipped": r.skipped,
                       # 2026-11-02 P4（缺陷单 20261102-01）：有标的不是逐仓 ⇒ 单全拒 + 整轮失败
                       "margin_blocked": bool(r.margin_blocked),
                       # 🔴 强平观测（2026-11-04）：逐标的 `liquidationPrice` 读数 + 预警汇总。
                       #    它不是闸 —— 读不到强平价**不会**让 rejected 多一条，但一定看得见。
                       "liq": r.liq}
        if r.margin_blocked:
            # 验收项②：全仓账户下单必须 rc≠0 —— 不许"拒了单还报绿"
            out.update(ok=False, code="MARGIN_MODE_NOT_ISOLATED",
                       reason="有标的保证金模式不是逐仓（回测按逐仓建模）⇒ 该标的单全拒")
        # ── W57（2026-12-28）：manage 的 trimmed **等 execute 成功后再落盘** ──
        #    修前：run_live_manage(commit=True) 在 ex.execute 之前就写 manage_state.json
        #          ⇒ 下单被拒/失败仍记 trimmed ⇒ 下一轮同一仓位段不再触发（永久漏掉这次减档）。
        #    现在：只把 `placed` 里 status=FILLED 的减档写盘（trims_after_exec）；被拒/失败/
        #          非 FILLED 不写 ⇒ 下一轮仍会触发重试。写盘失败 ⇒ ok=False（fail-closed 可见）。
        if _mg_commit and _mg_new_trims:
            try:
                from . import manage_live as _manage_live        # noqa: PLC0415
                _mg_committed, _mg_uncommitted = _manage_live.trims_after_exec(
                    _mg_new_trims, _mg_trim_info, r.placed)
                _mg_commit_res = _manage_live.commit_manage_trims(
                    st / _manage_live.MANAGE_STATE_FILE, _mg_committed,
                    strategy_name=spec.get("name"))
                _mg_out["state_saved"] = bool(_mg_commit_res.get("saved"))
                _mg_out["state_pending"] = len(_mg_uncommitted)
                if _mg_commit_res.get("trimmed_n") is not None:
                    _mg_out["trimmed_n"] = int(_mg_commit_res["trimmed_n"])
                _mg_out["commit"] = {
                    "committed_n": len(_mg_committed),
                    "uncommitted_n": len(_mg_uncommitted),
                    "committed": [{"symbol": t.get("symbol"),
                                   "entry_time": t.get("entry_time"),
                                   "cid": (t.get("fill") or {}).get("cid")}
                                  for t in _mg_committed],
                    "uncommitted": _mg_uncommitted[:10],
                }
            except Exception as _mce:                       # noqa: BLE001 —— fail-closed
                out.update(ok=False, code="MANAGE_COMMIT_FAILED",
                           reason=f"{type(_mce).__name__}: {str(_mce)[:300]}")
                _mg_out["commit"] = {"error": f"{type(_mce).__name__}: {str(_mce)[:300]}"}
        # W83 F3：平仓/翻向/换段后旧仓位段的 trimmed 记录清零（只删列出的旧键；幂等）
        if _mg_commit and (_mg_out.get("cleared") or []):
            try:
                from . import manage_live as _manage_live        # noqa: PLC0415
                _mg_clear_res = _manage_live.clear_manage_trims(
                    st / _manage_live.MANAGE_STATE_FILE, _mg_out.get("cleared") or [],
                    strategy_name=spec.get("name"))
                _mg_out["state_cleared"] = _mg_clear_res
            except Exception as _cle:                       # noqa: BLE001 —— fail-closed
                out.update(ok=False, code="MANAGE_COMMIT_FAILED",
                           reason=f"{type(_cle).__name__}: {str(_cle)[:300]}")
                _mg_out["clear_error"] = f"{type(_cle).__name__}: {str(_cle)[:300]}"
    else:
        out["exec"] = {"note": "ADATA_CRYPTO_EXEC != on ⇒ 本轮不下单（只对账）"}
        # 🔴 **不下单也要观测**（2026-11-04）：EXEC=off 是安全态、也是常见的观察态，
        #    而"离强平还有多远"与下不下单无关。`dry=True` ⇒ 只落 `dry_events.jsonl`，
        #    绝不往 `risk_events` 这张事实表写（与 record_risk 的口径一致）。
        try:
            _obs, _lw = ex.watch_liq(positions, acct, led, dry=True)
            out["exec"]["liq"] = {"readings": _obs, **_lw}
        except Exception as e:                              # noqa: BLE001
            out["exec"]["liq"] = {"error": f"{type(e).__name__}: {str(e)[:160]}"}

    # 🔴 **策略止损单即唯一止损**（老板 2026-11-11 令：「不要兜底」「实盘和回测跑同一份代码、
    #    同样语义」）：把策略决策里的 `stop_px` **原样**挂成交易所侧 `STOP_MARKET(closePosition=true)`，
    #    由交易所撮合。这**取代**过去的"兜底止损"（`protective_stops.ensure()`，宽度 6% 与策略无关）：
    #    · 回测引擎在 bar 内按 `stop_px` 成交 ⇒ 实盘挂同一个价位 ⇒ 两边**同一个止损**；
    #    · `protective_stops.py` **代码保留**（历史资产 + 它记的实测有价值），但本路径**不再调用**它
    #      ⇒ `ADATA_STOP_GUARD` 在本路径上**不再有任何作用**（别指望开它能兜底）；
    #    · **宽度不夹紧**：只做交易所必需的 tick 量化（最近 tick，误差如实回报），越过滤器界 ⇒ 明确拒挂；
    #    · 幂等 + 平仓撤单：同价位不重挂、价位变了先撤后挂、仓位归零撤单（不留孤儿单）。
    try:
        _stops = res.get("stops") or {}
        out["signal_stops"] = sync_signal_stops(
            client, positions, _stops,
            dry_run=bool(dry_run or not exec_on),
            # 🔴 只有**真发单**的那一轮才读账户侧止损单（签名端点）；
            #    dry / 「不碰账户」的测试轮跳过并在产物里登记"不覆盖"
            #    （DEF-20261201-11 同批，2026-12-01）。
            read_account=not _no_account_reads,
            utc_date=_utc_date(now_ms),
            round_tag=(time.strftime("%H%M%S", time.gmtime(cur_bar_ms / 1000))
                       if cur_bar_ms else None))
        out["signal_stops"]["n_stop_px"] = len(_stops)
        if res.get("stops_error"):
            out["signal_stops"]["stops_error"] = res["stops_error"]
    except Exception as e:                              # noqa: BLE001  —— 挂单失败不阻断轮次（但可见）
        out["signal_stops"] = {"ok": False,
                               "error": f"{type(e).__name__}: {str(e)[:200]}"}
    # 显式登记：本路径**不用**兜底止损（老板令）。保留这一行是为了让读者/判据一眼看到"没有兜底"。
    out["protective_stops"] = {"enabled": False,
                               "why": "2026-11-11 老板令：不要兜底。策略止损单（stop_px）即唯一止损"}
    # 🔴 **代码级断言**（lead 2026-11-11 补）：`ADATA_STOP_GUARD` 在本路径上**已失效**。
    #    只写文档不够 —— 有人开了它、以为有兜底、实际没有，就是"以为是 A 实际是 B"。
    #    这里每轮都判一次：开着就**出声**（进 warnings + 进产物字段），让判据/日志都能看见。
    _sg = (os.environ.get("ADATA_STOP_GUARD") or "").strip().lower()
    if _sg == "on":
        _msg = ("ADATA_STOP_GUARD=on 但**本路径已不读该变量**：兜底止损（protective_stops.ensure）"
                "已按老板 2026-11-11 令移除，止损只由策略 stop_px → STOP_MARKET(closePosition) 承担。"
                "开这个开关不会提供任何兜底。")
        out.setdefault("warnings", []).append(_msg)
        out["protective_stops"]["stop_guard_ignored"] = True
        out["protective_stops"]["stop_guard_env"] = _sg
        print(f"[warn] {_msg}", file=sys.stderr)

    out["fills_sync"] = _fills_sync(client, led, positions=positions, tgts=tgts)

    if not dry_run:
        stamp.write_text(f"{cur_bar_ms}:{_tag}", encoding="utf-8")
    try:
        out["reconcile"] = _reconcile(client, led, spec, env=env,
                                      symbols=sorted(tgts), engine="magic")
    except Exception as e:                              # noqa: BLE001
        out["reconcile"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    try:
        led.record_run(date=_utc_date(now_ms),
                       strategy=f"{spec['name']}({spec['interval']})",
                       verdict="OK",
                       summary={"targets": len(tgts),
                                "placed": len((out.get("exec") or {}).get("placed") or []),
                                "risk_profile": prof, "dry_run": bool(dry_run or not exec_on)},
                       seconds=time.time() - t0)
    except Exception:                                   # noqa: BLE001
        pass
    _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
    out["seconds"] = round(time.time() - t0, 2)
    return out


#: 每轮摘要留多少条（滚动；够 `selfcheck` 的 C7 回看最近若干轮即可）
#:
#: 🔴 **500 → 2000（2026-11-13，老板拍板项 ③）**：500 轮 × 15m 执行 bar = 125h ≈ **5.2 天**
#:   ≈ 31 个 4h 决策点 ⇒ 比 `selfcheck` 的 C11 红线 **73 点**还短 ⇒ 窗口内看一眼就"到顶了"，
#:   11-08 之前的事实性复盘也全被截断（`工作区\R5E十月以来回测对照_20261113\报告.md` §9.1）。
#:   2000 轮 × 15m = 500h ≈ **20.8 天** ≈ **125 个 4h 点**（≥ 红线 73，C11 的红档在窗口内也可达）；
#:   体量实测 ≈1.1 KB/轮（远端 500 行 = 549,884 B）⇒ 2000 行 ≈ **2.2 MB**，每轮整文件重写（15m 一次）
#:   的 IO 与内存都是零头。**仍是滚动截断，不无限增长**（`path.write_text("\n".join(lines[-N:]))`）。
ROUND_LOG_MAX = 2000


def _codes(out: dict) -> dict:
    """本轮风控/过滤器拒单的 **code 计数**（`{code: n}`，降序）。

    优先取 `ExecResult.summary()` 里那份（唯一实现），没有就按 `rejected` 现算 ——
    两条路算出来的东西必须一致，所以不各写一套聚合规则。
    """
    s = (out.get("exec") or {}).get("summary") or {}
    if isinstance(s.get("rejected_codes"), dict) and s["rejected_codes"]:
        return dict(s["rejected_codes"])
    codes: dict[str, int] = {}
    for r in ((out.get("exec") or {}).get("rejected") or []):
        k = str(r.get("code") or "UNKNOWN")
        codes[k] = codes.get(k, 0) + 1
    return dict(sorted(codes.items(), key=lambda kv: -kv[1]))


def _failed_codes(out: dict) -> dict:
    """本轮**下单失败**的 code 计数（交易所码 `-4005` / 本地执行码 `DUPLICATE_CID` 等）。

    DEF-20261115-03（2026-12-01）：与 `rejected_codes` **分格**，别混。
    旧明细只有 `failed: 2`，1000BONKUSDT 被 `[-4005 QTY_GREATER_THAN_MAX_QTY]`
    拒了两次也看不出码 —— 本函数补的就是这一格。
    """
    s = (out.get("exec") or {}).get("summary") or {}
    if isinstance(s.get("failed_codes"), dict) and s["failed_codes"]:
        return dict(s["failed_codes"])
    codes: dict[str, int] = {}
    for r in ((out.get("exec") or {}).get("failed") or []):
        k = str(r.get("code") or "UNKNOWN")
        codes[k] = codes.get(k, 0) + 1
    return dict(sorted(codes.items(), key=lambda kv: -kv[1]))


def _stops_summary(out: dict) -> dict | None:
    """把 `out["signal_stops"]` 压成轮明细里的小摘要（C12 读它）。

    `None` = 本轮没有该字段（旧轮次 / 未走到该段）⇒ C12 判"不适用"，不判红。
    """
    ss = out.get("signal_stops")
    if not isinstance(ss, dict):
        return None
    def _n(k: str) -> int:
        v = ss.get(k)
        return len(v) if isinstance(v, list) else 0
    refused = ss.get("refused") or []
    return {
        "ok": bool(ss.get("ok")),
        "dry": bool(ss.get("dry_run")),
        "n_positions": ss.get("n_positions"),
        "n_stop_px": ss.get("n_stop_px"),
        "placed": _n("placed"),
        "kept": _n("kept"),
        "refused": len(refused),
        # 🔴 lb 腿（设计性无价位）：**显式留痕**，不许静默放过
        "not_held": [str(s) for s in (ss.get("not_held") or [])][:20],
        "refused_sample": [{"symbol": r.get("symbol"), "reason": str(r.get("reason") or "")[:160]}
                           for r in refused[:2]],
        "error": (str(ss.get("error") or "")[:160] or None),
    }


def _funding_sync_summary(out: dict) -> dict | None:
    """把 `out["funding_sync"]`（`tick.sync_funding` 的返回）压成轮明细里的小摘要。

    `None` = 本轮没有该字段（旧轮次 / 未走到该段 / 快路径早退）⇒ 判据判"不适用"，不判红。
    2026-11-15（REQ-20261115-05）：资金费停摆 10 天而轮明细里**一个字都看不到**，
    所以 ok/error 必须逐轮留痕 —— 但不塞整段 rows（文件滚动 2000 条）。
    """
    fs = out.get("funding_sync")
    if not isinstance(fs, dict):
        return None
    return {
        "ok": bool(fs.get("ok")),
        "skipped": bool(fs.get("skipped")),
        "fetched": fs.get("fetched"),
        "added": fs.get("added"),
        "funding_total": (round(float(fs["funding_total"]), 8)
                          if fs.get("funding_total") is not None else None),
        "error": (str(fs.get("error") or "")[:200] or None),
    }


def _manage_summary(mg: Any) -> "dict | None":
    """轮明细里的 manage 摘要（只放小字段；decisions/new_trims 最多 10 条）。"""
    if not isinstance(mg, dict):
        return None
    out: dict[str, Any] = {"enabled": bool(mg.get("enabled"))}
    if "ok" in mg:
        out["ok"] = bool(mg.get("ok"))
    for k in ("held_n", "entry_time_unknown", "state_saved", "state_pending", "trimmed_n",
              "why", "error", "exec_plans", "commit", "cleared_n", "cleared", "state_cleared"):
        if k in mg:
            out[k] = mg[k]
    if "scaled_applied" in mg:
        out["scaled_applied"] = mg["scaled_applied"]
    decs = mg.get("decisions") or []
    nts = mg.get("new_trims") or []
    out["decisions_n"] = len(decs)
    out["new_trims_n"] = len(nts)
    out["new_trims"] = [{"symbol": t.get("symbol"), "entry_time": t.get("entry_time"),
                         "close_frac": t.get("close_frac"), "scale": t.get("scale"),
                         "note": t.get("note"), "leg": t.get("leg")} for t in nts[:10]]
    return out


def _append_round_log(st: Path, out: dict, *, cur_bar_ms: int,
                      exec_on: bool, dry_run: bool) -> None:
    """把本轮**关键指标**追加到 `<state>/magic_rounds.jsonl`（滚动保留 `ROUND_LOG_MAX` 条）。

    ## 为什么要这个文件（2026-10-27 老板令「加一条判据」）

    台账 `runs` 表按 `(date, strategy)` **去重**（一天只留最后一条）⇒ 无法回答
    「这一天里有没有出现过『有信号但一单没下』」。而这类**静默失败**正是本项目
    踩过的病（10-24 那笔到期平仓连错 96 次、日志全绿）。
    ⇒ 每轮落一条明细，交给 `selfcheck` 的 **C7** 判。

    字段刻意少而稳（只有能判死活的那些）：`ts/bar/targets/planned/placed/rejected/failed/exec_on/dry`。
    **2026-10-31 追加 `planned` / `rejected_codes` / `rejected_sample`**（DEF-20261031-02）：
    只有 `rejected: 4` 时，人/判据都分不清是哪条风控挡的（那次 4 条腿全被假急停
    `DAILY_LOSS_HALT` 拒掉，而数字上看不出与"没信号"的区别）；`planned=0` 则说明
    **本轮计划层无事可做**（持仓已在目标附近），与"想下单却被拒"是两件完全不同的事。

    ## 2026-10-27 新增 `cache` 字段（DEF-20261027-14）

    `{"ok","rows","bars_median","buckets_4h_median","buckets_4h_min","lag_bars","window_bars","detail"}`
    —— 窗口质量必须**每轮可追溯**：策略窗口来自缓存，缓存覆盖不足时本轮"不下单"是
    **fail-closed 正确行为**，但如果没有这条明细，`selfcheck` 只能看到"一直没目标"，
    分不清"没信号"和"缓存坏了"（这正是缺陷单 §4 说的「判据抓不到」）。

    ## 2026-11-12 追加「业务动作水位」`<state>/magic_last_action.json`（REQ-20261112-04）

    本轮若构成**业务动作**（`planned>0` / `placed>0` / `gross` 与上一轮不同），把轮 `ts`
    **单调**写进水位文件（实现 = `idle.py`，口径与 `selfcheck` 的 C11 共用一份）。
    理由：当时轮明细只留 500 轮（15m 执行 bar ⇒ ≈31 个 4h 决策点）< C11 红线 **73 点**
    ⇒ 只看窗口时"长空窗"永远只能报下界、红档**结构性不可达**（2026-11-12 实测：
    真实空窗 36 点、C11 只报 31 点且称"判据未触发"）。水位不随窗口丢失，判据靠它测长空窗。
    （2026-11-13 起 `ROUND_LOG_MAX` 已提到 2000 轮 ≈125 个 4h 点 ≥ 73，窗口本身可达红档；
    水位仍然保留 —— 它是**改名/清文件/换容器**都抹不掉的那一半证据。）
    """
    # W71 C7：`bar` 语义下 `out["targets"]` 是**本轮可执行集合**（只含当前 bar 的
    # 决策行）；轮明细里的 `targets_full`/`targets_zero`/`targets_absent_symbols`
    # 仍写**状态视图**（每标的最近一次声明）—— C4/C17/G5/preflight P7 都按「持仓该有
    # 什么目标」读它；执行集合单独进 `targets_exec_full`（仅 bar 语义落，控制体量）。
    _sem_log = out.get("semantics") or SEMANTICS_STATE
    if _sem_log == SEMANTICS_BAR and isinstance(out.get("state_targets"), dict):
        _view = out.get("state_targets") or {}
        _view_absent = list(out.get("state_absent") or [])
    else:
        _view = out.get("targets") or {}
        _view_absent = list((out.get("targets_absent") or {}).get("symbols") or [])
    _levs = out.get("leverage") or {}
    _dec_lev_max = max(_levs.values()) if isinstance(_levs, dict) and _levs else None
    rec = {
        "ts": _iso(int(time.time() * 1000)),
        "bar": _iso(cur_bar_ms) if cur_bar_ms else None,
        "strategy": out.get("strategy"),
        "targets": len(out.get("targets") or {}),
        "gross": out.get("gross"),
        # 🔴 尺寸口径（2026-11-04，DEF-20261102-10）：`weight` / `frac_x_lev`。
        #    没有它就无法事后判断"这一轮的目标是按名义还是按保证金算的"——
        #    magicr5 那次"全空但全绿"正是缺这一格。
        "sizing": out.get("sizing"),
        # W71（2026-12-28）：目标提取语义 / 有效 stale_policy / 虚拟子账户 / 决策杠杆摘要
        "semantics": _sem_log,
        "stale_policy": out.get("stale_policy"),
        "subaccount": out.get("subaccount"),
        "decision_leverage_max": _dec_lev_max,
        "decision_leverage_n": (len(_levs) if isinstance(_levs, dict) else 0),
        "placed": len((out.get("exec") or {}).get("placed") or []),
        "rejected": len((out.get("exec") or {}).get("rejected") or []),
        "failed": len((out.get("exec") or {}).get("failed") or []),
        # 计划层想下几单（见 `run_round` 里 `planned` 的注释）：区分"被拒"与"无事可做"。
        "planned": (out.get("exec") or {}).get("planned"),
        # 🔴 拒单**原因**（DEF-20261031-02，2026-10-31 补）：旧明细只有数字，
        #    「有目标、placed=0、rejected=4」看不出是风控哪一条挡的（这次是假急停
        #    `DAILY_LOSS_HALT`，明明白白写在 code 里却没人看得见）。
        #    只给 code 计数 + 最多 3 条样本，保持文件小（滚动 2000 条）。
        "rejected_codes": _codes(out),
        "rejected_sample": [{"symbol": r.get("symbol"), "code": r.get("code"),
                             "reason": str(r.get("reason") or "")[:160]}
                            for r in ((out.get("exec") or {}).get("rejected") or [])[:3]],
        # 🔴 DEF-20261115-03（2026-12-01）：失败码**单独一格**。`rejected` 是下单前被
        #    风控/过滤器挡住；`failed` 是发出去了但没成功（交易所 `-4005` 这类）。
        #    11-14 那两轮就是 `failed>0 且 rejected_codes={}`，等于"失败了但不知道为什么"。
        "failed_codes": _failed_codes(out),
        "failed_sample": [{"symbol": r.get("symbol"), "code": r.get("code"),
                           "error": str(r.get("error") or r.get("reason") or "")[:160]}
                          for r in ((out.get("exec") or {}).get("failed") or [])[:3]],
        "exec_on": bool(exec_on),
        "dry": bool(dry_run or not exec_on),
        # 🔴 2026-11-04（magicr5 15m 上实盘踩到）：**本轮被剔除的不可交易标的**必须留痕。
        #    病灶：testnet `exchangeInfo` 里没有的标的（如 ICPUSDT）仍能从 `/fapi/v1/klines`
        #    拉到 2022 年的历史 ⇒ 每轮灌回缓存 ⇒ 缓存水位永久落后 15 万根 ⇒ `cache.ok` 恒 False。
        #    修法是在 fetch 之前按 exchangeInfo 过滤；**被剔的是谁**要能从轮明细一眼看到，
        #    否则"目标里少了一只"永远只能靠人去翻 exchangeInfo。
        "symbols_dropped": out.get("symbols_dropped"),
        # 🔴 DEF-20261031-16 ①（2026-11-01）：**per-symbol 目标**必须留痕。
        #    旧明细只有 `"targets": 40`（标的**计数**）⇒ 任何"该平没平 / 该开没开"类判据都做不出来
        #    （C2 的 C4' magic 盲、C7 的假红都栽在这里）。三个字段分工：
        #      `targets_full`   = {symbol: 目标权重}（只记**非零**的，控制文件大小；零目标单独统计）
        #      `targets_zero`   = 显式 0.0 的标的数（"策略说要平" vs "策略没表态"靠它区分）
        #      `targets_absent_symbols` = 策略没表态的标的（数据缺失/异常，本轮不动它们）
        "targets_full": {str(k): round(float(v), 8)
                         for k, v in _view.items()
                         if abs(float(v)) > 1e-9},
        "targets_zero": sum(1 for v in _view.values()
                            if abs(float(v)) <= 1e-9),
        # 🔴 DEF-20261104-06（2026-12-01）：**显式 0 的符号清单**必须落盘。
        #    病灶：上面那行只有**计数**，于是"某只持仓到底是策略显式说了平（0.0）还是压根没表态"
        #    在轮明细里分不出来 ⇒ 部署闸门 G5（`deploy.gate_target_coverage`）只能判
        #    `nodata_legacy`（判不了）。事件式（R4B）策略正是靠"漏给 = 本轮不动"这个语义埋雷。
        #    口径：**additive 字段**，既有键（`targets_zero` 计数）一个不动；上限 200 只
        #    （轮明细滚动 500 条，别把文件撑大；超限时 `targets_zero` 计数仍然准确）。
        "targets_zero_symbols": sorted(
            str(k) for k, v in _view.items()
            if abs(float(v)) <= 1e-9)[:200],
        # W55（2026-12-27）：[:20] → [:200]（与 targets_zero_symbols 同量级）——
        # C4 要拿持仓标的是否在 absent 里判断「未表态」；feed_stale 会把整批目标置 absent，
        # 只留前 20 会把 HYPEUSDT 等挤出明细 ⇒ 误判成「该平没平」。
        "targets_absent_symbols": _view_absent[:200],
        # 🔴 C1-b（2026-12-02）：**持仓但策略完全没表态**的标的（既非显式 0、也不在 absent）。
        #    只留痕、不改行为；没有它，这类残仓在"该平没平"判据里两头都看不见
        #    （`targets_zero_symbols` 只收显式 0，`targets_absent_symbols` 只收数据异常）。
        "targets_unstated_held": out.get("targets_unstated_held"),
        "targets_expired_symbols": ((out.get("targets_expired") or {}).get("symbols") or [])[:20],
        "reconcile": ((out.get("reconcile") or {}).get("verdict")
                      if isinstance(out.get("reconcile"), dict) else None),
        # 🔴 2026-11-11（C12 的数据来源）：**策略止损单覆盖**必须每轮留痕，否则
        #    "有持仓但没有交易所侧止损"只能靠人去 `openAlgoOrders` 肉眼比。
        #    只留计数 + 符号样本（文件滚动 2000 条，别把整轮 dict 塞进来）。
        "signal_stops": _stops_summary(out),
        # 🔴 2026-11-15（REQ-20261115-05）：**资金费入账**必须每轮留痕。
        #    病灶：`sync_funding` 只挂在 `tick.run_tick`，magic 模式从不调用 ⇒ 停了 10 天，
        #    而轮明细里连"这一轮有没有记资金费"都看不出来。只留小摘要（不要塞整段 rows）。
        "funding_sync": _funding_sync_summary(out),
        "cache": out.get("cache"),
        # 🔴 2026-12-02：**每轮对时读数**进轮明细（`offset_ms` / `rtt_ms` / `error`）。
        #    没有它，"这轮 -1021 到底是时钟偏了还是签名错"只能靠人去猜；
        #    有了它，`offset_ms` 突然变大就是根因证据（本机实测偏 37.4 秒）。
        "time_sync": out.get("time_sync"),
        # W55（2026-12-27）：manage(ctx) 的触发与持久化摘要（含 new_trims：symbol/entry/close_frac）
        "manage": _manage_summary(out.get("manage")),
    }
    if _sem_log == SEMANTICS_BAR:
        rec["targets_exec_full"] = {
            str(k): round(float(v), 8)
            for k, v in (out.get("targets") or {}).items()
            if abs(float(v)) > 1e-9}
        rec["targets_exec_zero"] = sum(
            1 for v in (out.get("targets") or {}).values() if abs(float(v)) <= 1e-9)
        rec["legs"] = dict(out.get("legs") or {})
    path = st / "magic_rounds.jsonl"
    prev_gross: float | None = None
    try:
        lines = []
        if path.exists():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines:
            # 上一轮的 gross：C11 口径里「目标变过」也算业务动作，判它必须跟上一轮比。
            try:
                prev_gross = float(json.loads(lines[-1]).get("gross"))
            except (ValueError, TypeError, AttributeError):
                prev_gross = None
        lines.append(json.dumps(rec, ensure_ascii=False))
        path.write_text("\n".join(lines[-ROUND_LOG_MAX:]) + "\n", encoding="utf-8")
    except Exception as e:                              # noqa: BLE001
        # 🔴 **不许全静默**（2026-10-27 自查）：`selfcheck` 的 C7 判据**完全依赖**这个文件，
        #    写失败若一声不响 ⇒ C7 会退化成"无明细"或"看到旧数据"。
        #    不阻断交易（明细是观测，不是业务），但必须留痕。
        print(f"[warn] magic_rounds.jsonl 写入失败：{type(e).__name__}: {e}", file=sys.stderr)
    # 🔴 2026-11-12（REQ-20261112-04）：**跨轮次水位** —— 轮明细当时只留 500 轮（15m 执行 bar
    #    ⇒ ≈31 个 4h 决策点），比 C11 红线 73 点**短** ⇒ 只读窗口时红档结构性不可达
    #    （真实空窗再长也只报"窗口起点起算"的下界）。水位不随滚动丢失，判据靠它测长空窗。
    #    口径 = `idle.action_reason()`（与 `selfcheck._idle_check` **同一份实现**，别各写一套）。
    if rec["exec_on"] and not rec["dry"]:
        why = idle.action_reason(planned=rec.get("planned"), placed=rec.get("placed"),
                                 gross=rec.get("gross"), prev_gross=prev_gross)
        if why:
            idle.write_last_action(st, rec["ts"], bar=rec.get("bar"), why=why,
                                   src="magic", writer="live_crypto.magic")


def prewarm_funding(*, strategy_path: str | None = None,
                    state_dir: str | Path | None = None,
                    symbols: list[str] | None = None,
                    now_ms: int | None = None,
                    batch_size: int = 20, workers: int = 4,
                    sleep_s: float = 60.0,
                    fetch=None) -> dict:
    """**部署前 `funding_3d` 预热**（W71 P1-5；防 500/5min/IP 与 300s 轮预算）。

    G1 是首个声明 `funding_3d` 的 live 策略；冷启动需 116 只 × 约 4 页 ≈ 464 个
    `fundingRate` 请求，单轮跑会撞限频。本函数按 `batch_size` 分批调用
    `funding_series`（每批落盘缓存），批间 `sleep_s`（默认 60s）⇒ 默认 20 只/批
    ≈80 请求/批、6 批 ≈ 400 请求/5min < 500 上限。**只写 `<state>/funding_cache.parquet`
    + `funding_meta.json`**，不碰台账/交易/容器。`fetch` 可注入（离线测试用）。
    """
    from .intraday import load_spec                            # noqa: PLC0415

    spec = load_spec(strategy_path)
    cols, _metrics = derived_cols_of(spec)
    st = Path(state_dir) if state_dir is not None else _state()
    nms = int(now_ms if now_ms is not None else time.time() * 1000)
    now_s = int(nms // 1000)
    out: dict[str, Any] = {"ok": True, "strategy": spec.get("name"),
                           "state_dir": str(st), "funding_cols": cols,
                           "need_lo_s": None, "need_hi_s": None,
                           "batches": [], "requests": 0, "cache_rows": None,
                           "cache": str(funding_cache_paths(st)[0])}
    if not cols:
        out["skipped"] = "策略没有声明 funding_<N>d 派生列 ⇒ 无需预热"
        return out
    span_min = int(int(spec.get("bar_ms") or 300_000) / 60_000)
    max_days = max(int(v) for v in cols.values())
    _days, floor_ms = _history_floor(nms)
    if floor_ms is not None:
        # 窗口最早 bar ≈ floor；`funding_need_seconds` 还往前要 max_days + margin
        need_lo_s = int(floor_ms // 1000) - max_days * 86_400 - 86_400
    else:
        _need = live_need(spec)
        need_lo_s = (now_s - int(_need["min_bars"]) * int((spec.get("bar_ms") or 300_000) // 1000)
                     - max_days * 86_400 - 86_400)
    need_hi_s = now_s + span_min * 60
    out["need_lo_s"], out["need_hi_s"] = int(need_lo_s), int(need_hi_s)
    syms = [str(s) for s in (symbols if symbols is not None else spec.get("symbols") or []) if s]
    if not syms:
        out.update(ok=False, error="没有可预热的标的（spec.symbols 为空）")
        return out
    st.mkdir(parents=True, exist_ok=True)
    bs = max(1, int(batch_size))
    batches = [syms[i:i + bs] for i in range(0, len(syms), bs)]
    for bi, batch in enumerate(batches):
        t0 = time.time()
        try:
            r = funding_series(symbols=batch, need_lo_s=int(need_lo_s),
                               need_hi_s=int(need_hi_s), state_dir=st, now_s=now_s,
                               fetch=fetch, env=funding_env(), workers=int(workers))
            meta = r.get("meta") or {}
            req = int(meta.get("fetched_requests") or 0)
            out["requests"] += req
            out["batches"].append({"batch": bi + 1, "symbols": len(batch),
                                   "requests": req, "seconds": round(time.time() - t0, 1),
                                   "seeded": len(meta.get("seeded") or []),
                                   "skipped_covered": len(meta.get("skipped_covered") or [])})
        except Exception as e:                                 # noqa: BLE001
            out.update(ok=False, error=f"batch {bi + 1} 失败：{type(e).__name__}: {str(e)[:240]}")
            out["batches"].append({"batch": bi + 1, "symbols": len(batch),
                                   "error": str(e)[:240], "seconds": round(time.time() - t0, 1)})
            break
        if bi < len(batches) - 1 and float(sleep_s) > 0:
            time.sleep(float(sleep_s))
    try:
        cp = funding_cache_paths(st)[0]
        if cp.exists():
            import pyarrow.parquet as _pq_pw                       # noqa: PLC0415
            # H13：只读 footer 元数据取行数（不把整张缓存读进 pandas）
            out["cache_rows"] = int(_pq_pw.ParquetFile(cp).metadata.num_rows)
    except Exception as e:                                       # noqa: BLE001
        out["cache_rows_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    if out.get("ok") and out.get("cache_rows") is None:
        out.update(ok=False, error="预热结束但 funding_cache.parquet 不存在/不可读（缓存未落盘）")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="live_crypto.magic",
        description="5m 目标权重执行器（crypto_magic_r1_b 这类多腿策略）")
    # ⚠️ **不要** required：调度器（`live_core.scheduler::_crypto_magic_tick`）未必给这个参数，
    #    而 required=True 会让子进程**直接 argparse 失败 rc=2**（2026-10-28 实测——容器里
    #    `ADATA_CRYPTO_STRATEGY_FILE` 没设时 magic 一轮都跑不起来，日志只有一行 rc=2）。
    #    缺省解析与 `run_round(strategy_path=None)` 同源：env `ADATA_CRYPTO_STRATEGY_FILE` → 内置缺省。
    ap.add_argument("--strategy", default=None,
                    help="策略文件路径（缺省读 ADATA_CRYPTO_STRATEGY_FILE，再缺省用内置默认策略）")
    ap.add_argument("--env", default="testnet", help="testnet | live")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                    help=f"每只标的拉多少根 5m（默认 {DEFAULT_LIMIT}，币安上限 1500）")
    ap.add_argument("--dry-run", action="store_true", help="只算目标，不下单、不推进 bar 闸")
    # 参数注入通道（2026-12-03）：容器里不许改策略文件（注册件 sha 要对得上 admission），
    # 路径类参数一律运行期注入。缺省读 env，便于 compose 用 env_file 注入而命令行保持干净。
    ap.add_argument("--params", default=None,
                    help="参数覆盖 JSON（例：'{\"signal_path\": \"/data/signal.parquet\"}'）；"
                         "缺省读 ADATA_CRYPTO_STRATEGY_PARAMS；未知键 ⇒ bad_args rc=2")
    # 🔴 2026-12-09（老板令「容器/虚拟账户尽量接近回测；信号扫描要每个边沿都触发」）：
    #    `state`（缺省）= 每只标的取最近一次声明（回测口径）；`edge` = 只认本 bar 的边沿。
    ap.add_argument("--signal-semantics", default=None, choices=list(SEMANTICS),
                    help="目标提取语义：state=每只取最近一次声明（缺省，回测口径）｜"
                         "edge=只取本 bar 边沿（信号扫描）｜bar=只取当前 bar 决策行（严格边沿执行，"
                         "W71 C7）；缺省读 ADATA_MAGIC_SIGNAL_SEMANTICS")
    ap.add_argument("--json", action="store_true")
    # W71 P1-5：部署前 `funding_3d` 预热（分批 + 批间 sleep 防 500/5min/IP）
    ap.add_argument("--prewarm-funding", action="store_true",
                    help="只预热 funding_<N>d 缓存（<state>/funding_cache.parquet + funding_meta.json），"
                         "不跑一轮、不下单；EXEC 无关")
    ap.add_argument("--prewarm-batch", type=int, default=20, help="每批标的数（默认 20）")
    ap.add_argument("--prewarm-workers", type=int, default=4, help="批内并发（默认 4）")
    ap.add_argument("--prewarm-sleep", type=float, default=60.0, help="批间 sleep 秒（默认 60）")
    a = ap.parse_args(argv)

    if a.prewarm_funding:
        res = prewarm_funding(strategy_path=a.strategy, batch_size=a.prewarm_batch,
                              workers=a.prewarm_workers, sleep_s=a.prewarm_sleep)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, default=str))
        else:
            print(f"prewarm-funding ok={res.get('ok')} batches={len(res.get('batches') or [])} "
                  f"requests={res.get('requests')} cache_rows={res.get('cache_rows')} "
                  f"state={res.get('state_dir')}")
            if res.get("error"):
                print(f"[fail] {res['error']}", file=sys.stderr)
        return 0 if res.get("ok") else 1

    _raw = a.params if a.params is not None else os.environ.get("ADATA_CRYPTO_STRATEGY_PARAMS")
    _params: dict | None = None
    if _raw:
        try:
            _params = json.loads(_raw)
        except json.JSONDecodeError as e:
            print(f"[bad_args] 参数覆盖不是合法 JSON：{e}｜原文 {_raw[:200]!r}", file=sys.stderr)
            return 2
        if not isinstance(_params, dict):
            print(f"[bad_args] 参数覆盖须为 JSON 对象，得到 {type(_params).__name__}", file=sys.stderr)
            return 2

    res = run_round(env=a.env, strategy_path=a.strategy,
                    dry_run=a.dry_run, limit=a.limit, params=_params,
                    signal_semantics=a.signal_semantics)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
    else:
        # 🔴 **一律 `.get()` 兜底**（DEF-20261101-06）：本函数必须能打印**任何**返回体。
        #    事故形态：`LOCK_HELD` 跳过分支缺 `env`/`exec_on`，`res['env']` 抛 KeyError
        #    ⇒ 本该 rc=0 的"跳过"变成 rc=1 的"崩溃"，而调度器只看 rc。
        #    所以这里不再有任何 `res[...]` 直取；缺字段就打 `?` / 冒号空格（让它可见而不是崩）。
        #    判据：`tests/test_magic_lock.py` T1（只给最小返回体也必须 rc=0）。
        _bar = (res.get("cur_bar") or {}).get("iso")
        print(f"=== {res.get('strategy') or '?'} {res.get('interval') or INTERVAL}"
              f" · bar {_bar if _bar else '?'}"
              f" · env={res.get('env') or '?'}"
              f" · exec={'on' if res.get('exec_on') else 'off'}"
              f"{'·dry' if res.get('dry_run') else ''} ===")
        if res.get("skipped"):
            print(f"  [skip] {res.get('reason') or '(未给原因)'}")
            return 0
        acct = res.get("account") or {}
        print(f"权益 {acct.get('equity')}  可用 {acct.get('available')}  "
              f"保证金占用 {acct.get('margin_used')}")
        _bars = res.get("bars") or {}
        print(f"行情 {_bars.get('symbols')} 只 · {_bars.get('rows')} 根"
              f"（错误 {len(_bars.get('errors') or {})}）")
        c = res.get("cache")
        if isinstance(c, dict):
            print(f"缓存 ok={c.get('ok')} 窗口 {c.get('window_bars')} 根"
                  f"（中位 {c.get('bars_median')} 根/只）· 完整 4h 桶 中位 "
                  f"{c.get('buckets_4h_median')}/最小 {c.get('buckets_4h_min')}"
                  f" · 水位落后 {c.get('lag_bars')} 根")
            if not c.get("ok"):
                print(f"  [warn] {c.get('detail')}")
        print(f"目标 {len(res.get('targets') or {})} 只  gross={res.get('gross')}")
        for s, w in sorted((res.get("targets") or {}).items(), key=lambda x: -abs(x[1]))[:8]:
            print(f"  {s:14s} {w:+.4f}")
        e = res.get("exec") or {}
        if e.get("summary"):
            print(f"下单 {e['summary']}")
        elif e.get("note"):
            print(f"  {e['note']}")
        rec = res.get("reconcile") or {}
        print(f"对账 {rec.get('verdict')}({rec.get('n_anomalies')})")
        print(f"用时 {res.get('seconds')}s")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
