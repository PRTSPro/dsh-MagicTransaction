# -*- coding: utf-8 -*-
r"""加密货币**免费公共数据源**客户端（2026-10-02 新增，加密支持 阶段 1）。

定位：本模块只做「HTTP 取数 + 解析成归一化行」，**不碰数据库**。
落库与幂等由 `scripts\v2\落地\加密日更.py` 负责 —— 分层是为了让解析逻辑可单测
（网络与解析分开，测试不必打真接口）。

## 口径冻结（实测依据：工作区\加密支持_20261002\设计方案_加密支持.md §2）

### ⚠️ 网络路径：**必须走代理**（2026-10-02 实测更正）

本条与项目其他数据源**相反**，务必留意：

| 走法 | 结果 |
|:--|:--|
| **直连**（`trust_env=False`，本项目既有约定） | ❌ 全部连接超时；且 **DNS 被污染**（实测 `www.okx.com → 169.254.0.2`） |
| **显式走 Clash**（`127.0.0.1:7897`） | ✅ 全部 200，1 秒级 |

教训留痕：首测用 `Invoke-WebRequest` 得到"全部 200"，误判为**直连可达** ——
实际是 PowerShell 5.1 默认走了 **WinINET 系统代理**。改 `requests` 后立刻暴露。
**凡涉及"本机能不能连通某外部服务"的结论，必须用与生产同一套 HTTP 栈复测**，
不能用 PowerShell 的 `Invoke-WebRequest` 代答。

因此本模块：`trust_env=False`（**不读**环境变量/注册表，保持确定性）+ **显式**注入 Clash 代理。
可用 `ADATA_CRYPTO_PROXY` 覆盖（`direct` / `off` = 强制直连，用于代理没开的场景）。

**主源 = Binance**（单页上限见下表）：

| 数据 | 端点 | 单页上限 |
|:--|:--|:--|
| 现货 K 线 | `api.binance.com/api/v3/klines` | 1000 |
| U 本位合约 K 线 | `fapi.binance.com/fapi/v1/klines` | 1500 |
| 标记价 K 线 | `fapi.binance.com/fapi/v1/markPriceKlines` | 1500 |
| 资金费历史 | `fapi.binance.com/fapi/v1/fundingRate` | 1000 |
| 持仓量历史 | `fapi.binance.com/futures/data/openInterestHist` | 500 |
| 多空账户比 | `fapi.binance.com/futures/data/globalLongShortAccountRatio` | 500 |
| 大户持仓比 | `fapi.binance.com/futures/data/topLongShortPositionRatio` | 500 |
| 大户账户比 | `fapi.binance.com/futures/data/topLongShortAccountRatio` | 500 |
| 主动买卖量 | `fapi.binance.com/futures/data/takerlongshortRatio` | 500 |
| 合约标的表 | `fapi.binance.com/fapi/v1/exchangeInfo` | 全量 |

**备源 = OKX**（`www.okx.com/api/v5`，单页 300，倒序游标 `after`）—— 仅在主源失败时启用。

**已确认不可用（勿再尝试）**：`fapi/v1/allForceOrders`（404 下线）、`fapi/v1/forceOrders`（401 需签名）、
`fapi/v1/basis`（404 下线 → 基差只能用 现货价 vs 合约价 现算）。

## 三条从参考实现（Vibe-Trading）学来的纪律

1. **有界重试 + 墙钟预算**：重试 3 次、退避 (0.5,1.5,4.0)；每次翻页前查预算，超预算抛 `TimeoutError`。
   不设预算的话，一次限频就能把日更挂到天亮。
2. **分页取不满即 fail fast**：翻到页上限而末根仍早于目标区间 → 抛错，**不静默截断**
   （静默截断会产生"看着成功、实则缺一大段"的库，比报错危险得多）。
3. **失败不降级语义**：单页非瞬态错误（如 symbol 不存在）**不重试**，直接抛 —— 重试只会浪费时间。

## 时间口径（全项目统一，勿改）

所有时间戳一律 **UTC 毫秒 → UTC naive `datetime`**（交易所原生单位）。
加密 7×24 无交易日历概念，日频 `date` 取 **UTC 日**。
⚠️ 与 A 股的 `Asia/Shanghai` 交易日**正交**，两者不得混算（加密独立成域）。
"""
from __future__ import annotations

import json
import os
import re
import sys as _sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path as _Path
from typing import Any, Iterable

import requests

#: ── 原始层落盘骨架：**唯一实现**在 `落地\_原始层助手.py`（2026-10-18 四份实现收敛）──────
#: 本模块只保留"绑在 `HttpClient` 上"的那层接线：按 `raw_key` 分组、**请求层自动落字节**、
#: 作用域退出时落盘。合并成 JSON 数组 / 「只增不减」拒写 / 逐分片元数据 / 覆盖区间
#: 全在助手模块里（差异表见其 docstring；逐字节对拍夹具见
#: `工作区\架构审查_20261018\原始层对拍\对拍原始层.py`）。
_sys.path.insert(0, str(_Path(__file__).resolve().parent / "落地"))
from _原始层助手 import (Shard, cover_of_chunks, join_chunks,  # noqa: E402
                         merge_and_write, payload_of, sha256_hex)

# ---------------------------------------------------------------- 常量

BINANCE_SPOT = "https://api.binance.com"
BINANCE_FAPI = "https://fapi.binance.com"
OKX_API = "https://www.okx.com/api/v5"

#: Clash Verge 本地代理（与全局技能 github-connect 记录的地址一致）。
#: ⚠️ 加密交易所**直连不通**（DNS 污染 + 连接超时），代理是唯一通路 —— 见模块头注释。
DEFAULT_PROXY = "http://127.0.0.1:7897"
PROXY_ENV = "ADATA_CRYPTO_PROXY"

#: 视为"强制直连"的取值（代理没开、或在允许直连的网络里跑时用）
_DIRECT_TOKENS = {"", "0", "off", "none", "direct", "no"}

#: Binance K 线周期（现货与合约同名）
BINANCE_INTERVALS = {
    "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "2h": "2h", "4h": "4h", "6h": "6h", "8h": "8h", "12h": "12h",
    "1d": "1d", "3d": "3d", "1w": "1w", "1M": "1M",
}

#: OKX bar 周期（⚠ `1m` 与 `1M` 大小写敏感且都必须保留：分钟 vs 月）
OKX_BARS = {
    "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1H", "2h": "2H", "4h": "4H", "6h": "6H", "12h": "12H",
    "1d": "1D", "1w": "1W", "1M": "1M",
}

#: 周期 → 毫秒跨度（用于分页推进与"是否取满"判定）
INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000,
    "1d": 86_400_000, "3d": 259_200_000, "1w": 604_800_000,
    "1M": 2_592_000_000,      # 30 天近似：仅用于分页推进，"是否取满"判定留 5% 容差
}

#: 合约统计类端点的 period（比 K 线少很多档，别照抄 INTERVAL_MS 全集）
DATA_PERIODS = (
    "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d",
)

DEFAULT_TIMEOUT_S = 20.0
DEFAULT_RETRY = 3
DEFAULT_BACKOFF = (0.5, 1.5, 4.0)
DEFAULT_BUDGET_S = 120.0
MAX_PAGES = 400                      # 硬上限：再多说明区间/周期配错了


# ---------------------------------------------------------------- weight 令牌桶（自我节流）
#
# 🔴 为什么内置节流（2026-10-20 事故，实测证据在
#    `工作区\加密历史回补_20261019\事故_8路并行被封IP_20261020.md`）：
#    并发全靠调用方自觉 ⇒ 编排器把 `--workers` 开到 8，8 个 worker **60~150 秒内全部 rc=1**，
#    服务端原文 `HTTP 418 code=-1003 "Way too many requests; IP(<CLIENT_IP>) banned until ..."`。
#    实测矩阵（`klines limit=1500` ⇒ weight 10）：1 路 2.5 req/s ≈ 1500 weight/min 安全；
#    4 路 10 req/s = 6000 weight/min ⇒ **418**。而 2400 weight/min ÷ 10 ≈ 理论 4 req/s
#    ⇒ **余量必须留给"突发"，不能按理论值跑满。**
#
# 口径（改了就是改护栏，先想清楚）：
#   · 上限 = `WEIGHT_LIMIT_PER_MIN`(2400) × `WEIGHT_SAFETY`(0.75) = **1800 weight/min = 30 weight/s**；
#   · 突发容量 = 6 秒额度（180）—— 够一次宽段请求翻十几页，又不至于攒够一口气打爆；
#   · 服务端 `X-MBX-USED-WEIGHT-1M` **校准**（它按 60 秒滚动窗口算，我们照同样窗口比）；
#   · 命中 429/418 解析 `banned until`（ms epoch）或 `Retry-After`(秒) ⇒ **全局**退避：
#     同一台机的**所有进程**共享（IP 是共享的），到点前一律不发请求；
#     退避超出本轮墙钟预算 ⇒ 抛 `CryptoBudgetError`（= "本轮没跑、下轮续"，不是失败）。
#   · 逃生开关 `ADATA_CRYPTO_THROTTLE=0`（**只给离线基准/桩用**；产线不许关）。

#: 服务端 `REQUEST_WEIGHT` 上限（429 原文："current limit of IP(...) is 2400 requests per minute"）
WEIGHT_LIMIT_PER_MIN = 2400

#: 只用到上限的这个比例（**规格书 §3.2 定 75%** ⇒ 1800 weight/min = 30 weight/s）。
#: ⚠️ **口径要说清**（独立复核点名过）：规格书 §4 的字面是"限到 ≤1 路等效速率"，而 1 路实测安全值
#: 是 **1500 weight/min**（2.5 req/s × weight 10）⇒ 1800 其实是 **1.2 个单路**。
#: 两个数都出自规格书；本实现按 §3.2 取 75%。**要压到严格 ≤1 路，把这里改成 0.625**（=1500/min）。
WEIGHT_SAFETY = 0.75

#: 突发容量（秒额度）—— `capacity = rate_per_s * WEIGHT_BURST_S`
WEIGHT_BURST_S = 6.0

#: 校准/退避的共享状态文件（**跨进程**：IP 级限流不认进程）
#: 位置 `E:\A-data\_state\加密\weight_ban.json`（原子写，读失败一律 fail-open —— 它只是加速器）
BAN_STATE_PATH = _Path(__file__).resolve().parents[2] / "_state" / "加密" / "weight_ban.json"

#: 环境逃生开关（`0`/`off` 关闭节流；**只给离线基准/桩**）
THROTTLE_ENV = "ADATA_CRYPTO_THROTTLE"

#: 单次封禁等待的硬上限（秒）：超过就当作"本轮做不了"（抛预算错），不许把一轮挂死在等封禁上
BAN_WAIT_MAX_S = 900.0


def throttle_enabled() -> bool:
    v = (os.environ.get(THROTTLE_ENV) or "").strip().lower()
    return v not in ("0", "off", "false", "no")


def binance_weight(url: str, params: dict | None = None) -> int:
    """一次请求的**端点真实 weight**（用于令牌桶记账）。

    ⚠️ 只有 `klines` 的 **1/2/5/10**（按 `limit`）是**实测夹逼**出来的口径
    （与"2400 weight/min、4 路必封 / 1 路安全"两点一致）；
    其余端点一律按 **1** 计 —— 宁可低估，靠 `X-MBX-USED-WEIGHT-1M` 校准兜住
    （低估时服务端会告诉我们真实用量，我们补记差额）。
    """
    p = dict(params or {})
    u = (url or "").lower()
    if "klines" in u:
        try:
            lim = int(p.get("limit") or 500)
        except (TypeError, ValueError):
            lim = 500
        if lim <= 100:
            return 1
        if lim <= 500:
            return 2
        if lim <= 1000:
            return 5
        return 10
    if "aggtrades" in u:                 # 不在用，但别让它按 1 记账
        return 20
    return 1


_BAN_RE = re.compile(r"banned?\s+until\s+(\d{10,13})", re.I)


def parse_ban_until_ms(body: str = "", headers=None) -> int:
    """从 418/429 响应里解出**解封时刻**（ms epoch）；解不出 ⇒ 0。

    来源优先级：① 响应体里的 `banned until <ms>`（Binance 原文写法，实测就是这个）；
    ② 响应头 `Retry-After`（秒，部分网关给）；③ 头 `X-MBX-BAN-UNTIL`（非标准，有就认）。
    """
    if body:
        m = _BAN_RE.search(body)
        if m:
            try:
                v = int(m.group(1))
                # 10 位 = 秒级时间戳（老接口写法）⇒ 补成毫秒
                return v * 1000 if v < 10 ** 11 else v
            except ValueError:
                pass
    h = headers or {}
    try:
        ra = h.get("Retry-After") or h.get("retry-after")
        if ra:
            return int(time.time() * 1000) + int(float(ra) * 1000)
    except (TypeError, ValueError):
        pass
    try:
        v = h.get("X-MBX-BAN-UNTIL") or h.get("x-mbx-ban-until")
        if v:
            iv = int(v)
            return iv * 1000 if iv < 10 ** 11 else iv
    except (TypeError, ValueError):
        pass
    return 0


#: 进程内共享的解封时刻（ms epoch，0 = 未封）。`_BAN_LOCK` 只保护读写，不做重活。
_BAN_UNTIL_MS = 0
_BAN_LOCK = threading.Lock()
#: 共享文件的**轮询节流**（`<= BAN_FILE_POLL_S` 秒内不重复读盘）—— 每个请求都读一个小 json
#: 在 2.5 req/s 下也不是问题，但没必要；封禁期间本地值本身就会命中缓存。
_BAN_FILE_TS = 0.0
BAN_FILE_POLL_S = 2.0

#: 服务端没给"解封时刻"时的保守默认退避（秒）
BAN_DEFAULT_S = 60.0

#: 单次运行里最多容忍几次"封禁等待"（之后一律按源码错抛出，避免无进展空转）
BAN_MAX_WAITS = 3


def ban_until_ms() -> int:
    """当前记录的解封时刻（ms epoch）；本地无有效值时**读一次**共享文件（2 秒内不重复读）。"""
    global _BAN_UNTIL_MS, _BAN_FILE_TS
    now_ms = time.time() * 1000
    with _BAN_LOCK:
        cur = _BAN_UNTIL_MS
    if cur and cur > now_ms:
        return cur
    mono = time.monotonic()
    if mono - _BAN_FILE_TS < BAN_FILE_POLL_S:
        return cur
    _BAN_FILE_TS = mono
    try:
        doc = json.loads(BAN_STATE_PATH.read_text(encoding="utf-8"))
        v = int(doc.get("until_ms") or 0)
    except Exception:                                        # noqa: BLE001 —— 只是加速器
        v = 0
    with _BAN_LOCK:
        _BAN_UNTIL_MS = max(v, _BAN_UNTIL_MS if _BAN_UNTIL_MS > now_ms else 0)
        return _BAN_UNTIL_MS


def set_ban(until_ms: int, *, why: str = "", share: bool = True) -> int:
    """登记"到 `until_ms` 为止全局不发请求"；`share=True` 时写进**跨进程**共享文件。"""
    global _BAN_UNTIL_MS
    until_ms = int(until_ms or 0)
    if until_ms <= 0:
        return 0
    with _BAN_LOCK:
        _BAN_UNTIL_MS = max(_BAN_UNTIL_MS, until_ms)
        cur = _BAN_UNTIL_MS
    if share:
        try:
            BAN_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            doc = {"until_ms": cur, "why": str(why)[:200],
                   "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            tmp = BAN_STATE_PATH.with_name(BAN_STATE_PATH.name + ".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, BAN_STATE_PATH)
        except Exception:                                    # noqa: BLE001
            pass
    return cur


def ban_remaining_s() -> float:
    """距解封还有多少秒（未封 ⇒ 0）。"""
    u = ban_until_ms()
    return max(0.0, (u - time.time() * 1000) / 1000.0)


class WeightBucket:
    """按**权重**自我节流的令牌桶（进程内共享、线程安全；可用假时钟做回归）。

    语义：`acquire(weight)` 拿不到令牌就**阻塞等待**（不是丢弃请求）。
    等待受**调用方墙钟预算**约束：等不起 ⇒ `CryptoBudgetError`（= 本轮没跑、下轮续）。
    """

    def __init__(self, weight_per_min: float = WEIGHT_LIMIT_PER_MIN, *,
                 safety: float = WEIGHT_SAFETY, burst_s: float = WEIGHT_BURST_S,
                 clock=time.monotonic, sleep=time.sleep):
        self.rate = float(weight_per_min) * float(safety) / 60.0     # weight/s
        self.capacity = max(1.0, self.rate * float(burst_s))
        self._tokens = self.capacity
        self._ts = clock()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._hist: deque = deque()          # [(ts, weight)] —— 60s 滚动窗口，供服务端校准用
        self.acquired = 0                    # 成功取令牌次数
        self.weight_total = 0                # 累计取走权重
        self.waited_s = 0.0                  # 累计等待秒
        self.calibrated_extra = 0.0          # 服务端校准补记的权重（可观测）

    # -- 内部 --
    def _refill(self) -> None:
        now = self._clock()
        dt = now - self._ts
        if dt > 0:
            self._tokens = min(self.capacity, self._tokens + dt * self.rate)
            self._ts = now

    def _prune_hist(self, now: float) -> None:
        while self._hist and now - self._hist[0][0] > 60.0:
            self._hist.popleft()

    def local_weight_60s(self) -> float:
        """本桶记到的"最近 60 秒权重"（与服务端 `X-MBX-USED-WEIGHT-1M` 同窗口口径）。"""
        with self._lock:
            now = self._clock()
            self._prune_hist(now)
            return float(sum(w for _t, w in self._hist))

    # -- 取令牌 --
    #: 浮点容差：`tokens >= w` 在"睡 0.333s 攒回 10 个令牌"这类场景下会卡在 9.999999999
    #: ⇒ 循环永不前进（2026-10-20 首版实测：假时钟跑到第 22 次就活锁）。容差 + 最小睡眠双保险。
    _EPS = 1e-6
    _MIN_SLEEP = 1e-3

    def acquire(self, weight: int = 1, *, deadline: float | None = None) -> float:
        """取 `weight` 个令牌；返回**等待了多少秒**（0 = 不用等）。

        `deadline` = `time.monotonic()` 绝对时刻（本轮预算终点）。等不起 ⇒ `CryptoBudgetError`。
        """
        w = max(1, int(weight))
        with self._lock:
            if w > self.capacity:            # 单请求比整桶还大 ⇒ 把容量提到恰好容得下（记下来）
                self.capacity = float(w)
                self._tokens = float(w)
        waited = 0.0
        while True:
            with self._lock:
                self._refill()
                if self._tokens >= w - self._EPS:
                    self._tokens -= w
                    now = self._clock()
                    self._hist.append((now, w))
                    self._prune_hist(now)
                    self.acquired += 1
                    self.weight_total += w
                    self.waited_s += waited
                    return waited
                need = (w - self._tokens) / self.rate
            if deadline is not None:
                left = deadline - self._clock()
                if left <= 0 or need > left:
                    raise CryptoBudgetError(
                        f"weight 令牌桶等待 {need:.1f}s 超出本轮预算（剩 {max(0.0, left):.1f}s）"
                        f"⇒ 本轮不发请求（下轮续；这是节流不是失败）")
            step = max(min(need, 1.0), self._MIN_SLEEP)
            self._sleep(step)
            waited += step

    def note_server_used(self, used_weight) -> float:
        """用响应头 `X-MBX-USED-WEIGHT-1M` **校准**：服务端说已用 U，就补记差额（只补不撤）。

        **为什么只补不撤**：我们少算了（其它进程/端点/重试也吃权重）时必须补，否则会一路低估；
        我们多算了（保守）时**不许**把额度还回去 —— 还回去就是在限频边界上试探。
        """
        try:
            u = float(used_weight)
        except (TypeError, ValueError):
            return 0.0
        if u <= 0:
            return 0.0
        with self._lock:
            self._refill()
            now = self._clock()
            self._prune_hist(now)
            local = float(sum(w for _t, w in self._hist))
            extra = u - local
            if extra > 0:
                self._tokens -= extra
                self.calibrated_extra += extra
                return extra
        return 0.0

    def stats(self) -> dict:
        with self._lock:
            self._refill()
            return {"rate_per_s": round(self.rate, 2), "capacity": round(self.capacity, 1),
                    "tokens": round(self._tokens, 1), "acquired": self.acquired,
                    "weight_total": self.weight_total,
                    "waited_s": round(self.waited_s, 2),
                    "calibrated_extra": round(self.calibrated_extra, 1)}


#: 进程级单例（**同一进程内所有 HttpClient 共用**：限频是按 IP 算的，不是按客户端实例）
_BUCKET = WeightBucket()


def bucket() -> WeightBucket:
    """进程级令牌桶（回归/基准可替换 `_BUCKET`）。"""
    return _BUCKET



class CryptoSourceError(RuntimeError):
    """取数失败（含超预算、取不满、业务错误码）。"""


class CryptoBudgetError(CryptoSourceError):
    """**墙钟预算窗口耗尽**（不是源/oracle 的问题，是"这一轮时间到了"）。

    🔴 为什么单独立一个类型（2026-10-15 实测的**假失败**）：预算窗口正好切在某个标的的
    取数过程中 ⇒ `get_json` 抛错的**同一条消息**与"源坏"混在一起，调用方 `except
    CryptoSourceError` 一律记 `fail` ⇒ 日志出现
    `✗ long_short/top_position AAVEUSDT 失败：取数超预算（240s）`、
    `import_log` 记 `fail`、`加密质检` C6（fail 计数）跟着报、机械层 `c1` 每小时 `rc=1`。
    **而这一项本轮根本没被真正尝试**（下一轮会续跑）⇒ 归因错了。

    修法：超预算单独抛 `CryptoBudgetError`，调用方据此记"**未跑（下轮续）**"而不是"失败"。
    继承 `CryptoSourceError` ⇒ 旧调用方（没有单独分支的）行为**不变**，不会因本改动而静默放行。
    """


# ---------------------------------------------------------------- 原始层接线
# 2026-10-13 老板指示：**进 DuckLake 的数据必须先落原始层**（源原样字节，见 scripts\v2\原始层.py）。
# 本模块是加密域唯一的 HTTP 出入口 ⇒ 在这里挂钩子最不易漏（业务侧零改动）。
# 语义：缺省挂/"crypto"；`set_raw(False)`、`--no-raw` 或 `ADATA_RAW_LAYER=0` 关闭。
RAW_DOMAIN: str = "crypto"
RAW_ENABLED: bool = True


def set_raw(enabled: bool | None = None) -> dict:
    """开/关原始层落盘；`None` = 只读状态。"""
    global RAW_ENABLED
    if enabled is not None:
        RAW_ENABLED = bool(enabled)
    return raw_state()


def raw_state() -> dict:
    return {"domain": RAW_DOMAIN, "enabled": bool(RAW_ENABLED) and _raw_on(),
            "env": os.environ.get("ADATA_RAW_LAYER", "1"),
            # 缺 raw_key 而回落到 URL 末段的次数（按回落出的键计）——**非零就是丢数风险**：
            # 同端点下多标的/多周期共用一个文件名 ⇒ 后写覆盖前写（见 `binance_funding` docstring）
            "key_fallback": dict(_RAW_KEY_FALLBACK),
            # 「只增不减」**拒写**次数（2026-10-18 补的保护）：非零 ⇒ 有重跑拿到的分片比
            # 已落盘的少、被 fail-closed 挡下（保留完整的那份），日志里有逐条告警
            "kept": _RAW_KEPT["n"]}


def _raw_log(msg: str) -> None:
    """原始层告警的日志汇（**缩进在这里**；见 `_原始层助手._print_log` 的说明）。"""
    print("  " + msg, flush=True)


def _throttle_log(msg: str) -> None:
    """节流/封禁告警 → **stderr**（`--json` 时 stdout 只许有 envelope，见 CLI 接口规范 §1）。

    ⚠️ 刻意不复用 `_raw_log`：那条既有路径打的是 **stdout**（历史行为，本次不动它），
    而"命中 429/418 全局退避"恰恰是**可能在 `--json` 轮次里发生**的事件 ——
    打到 stdout 会把机器接口的 envelope 弄脏（下游 json.loads 直接失败）。
    """
    print("  " + msg, file=_sys.stderr, flush=True)


def _raw_on() -> bool:
    if not RAW_ENABLED:
        return False
    return os.environ.get("ADATA_RAW_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off")


def now_utc() -> datetime:
    """当前 **UTC naive** 时间（与全模块口径一致；`datetime.utcnow()` 已废弃）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


#: 原始层写入缓冲：`(key, 分片序号) -> bytes`。
#: 为什么要缓冲（2026-10-13 实测踩到）：**分页响应会互相覆盖** ——
#: 1m×2 天 = 2 页，若每页写同一个键，后写的把先写的顶掉（`195,862 B` 被 `183,599 B` 覆盖），
#: 丢的是**第一页**，而且文件看起来完全正常。⇒ 缓冲到作用域退出时**合并成一个 JSON 数组**。
_RAW_BUF: dict[tuple[str, int], bytes] = {}
_RAW_SEQ: dict[str, int] = {}

#: 🔴 **逐分片元数据**：`(key, 分片序号) -> {url, params, sha256, bytes}`（与 `_RAW_BUF` 同键）。
#: 为什么**按分片**记而不是"按键记第一个"（E-05，2026-10-18 实测事故）：原先记的是"本进程里
#: 该键**第一次**请求的参数"，而文件里装的是"该键**最后一次**写入的字节" ⇒ 元数据与载荷
#: 对不上：实测 `raw\crypto\2026-10-18\fundingRate.gz.meta` 写 `symbol=BTCUSDT`，载荷却是
#: `FILUSDT`（更早一次 `ARUSDT`）。**任何靠 `.meta` 记覆盖区间/记周期的方案都会建在这上面**
#: ⇒ 必须让"元数据描述的对象"与"这一份载荷"严格同一批。这里把它做成**模块级**（与
#: `_RAW_BUF` 同生命周期）而不是实例属性：多个 `HttpClient` 交错时也不会串味。
_RAW_CMETA: dict[tuple[str, int], dict] = {}

#: 未设 `raw_key` 而回落到 URL 末段的**次数**（键 → 次数）。
#: 🔴 这个计数存在的理由（包 E，2026-10-18 实测事故）：回落键是**端点级**的
#: （`fundingRate` / `klines` …），而一次日更要跑 525 只标的 × 8 个周期 ⇒ 同一端点下
#: **所有标的/周期共用一个文件名**，后写的把先写的整份顶掉，且文件看起来完全正常。
#: 实测 `binance_funding` 缺键 ⇒ `raw/crypto/<日>/fundingRate.gz` 每天只剩最后一只标的
#: （2026-10-18：2 行 / ARUSDT，而该日 lake 有 525 只）。⇒ **非零即可疑**，由自检与报告消费。
_RAW_KEY_FALLBACK: dict[str, int] = {}

#: 「只增不减」**拒写**计数（进程内）：非零 ⇒ 有重跑拿到的分片比已落盘的少，被 fail-closed
#: 挡下（保留已落盘那份）。逐条细节在 `_原始层助手.kept_records()` 与那条告警日志里。
_RAW_KEPT: dict[str, int] = {"n": 0}


# ---------------------------------------------------------------- 时间工具

def ms_to_dt(ms: int | str | None) -> datetime | None:
    """UTC 毫秒 → **UTC naive** datetime（全项目统一口径）。"""
    if ms is None:
        return None
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).replace(tzinfo=None)


def dt_to_ms(dt: datetime | str | None) -> int | None:
    """UTC naive datetime（或 'YYYY-MM-DD' / 'YYYY-MM-DD HH:MM:SS'）→ 毫秒。

    无时区的字符串一律**按 UTC 解释** —— 与 `ms_to_dt` 的往返自洽。
    """
    if dt is None:
        return None
    if isinstance(dt, str):
        s = dt.strip().replace("/", "-")
        if len(s) == 10:
            s += " 00:00:00"
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


# ---------------------------------------------------------------- 代理解析

def resolve_proxy(env: dict | None = None) -> str | None:
    """解析加密取数要用的代理地址；返回 `None` 表示强制直连。

    优先级：`ADATA_CRYPTO_PROXY` 环境变量 → `DEFAULT_PROXY`（Clash）。
    取值为 `direct`/`off`/`none`/`0`/空 → 直连（用于代理没开的场景）。

    ⚠️ 与项目其他数据源相反：加密交易所**必须走代理**（直连 DNS 被污染 + 连接超时）。
    这里刻意**不读** `HTTP_PROXY`/`HTTPS_PROXY` —— 项目内其它脚本会清空它们，
    读它们会让行为随"谁先跑"而变；只认本模块专属变量，保证确定性。
    """
    e = os.environ if env is None else env
    raw = e.get(PROXY_ENV)
    if raw is None:
        return DEFAULT_PROXY
    v = raw.strip()
    return None if v.lower() in _DIRECT_TOKENS else v


# ---------------------------------------------------------------- HTTP 客户端

class HttpClient:
    """带**有界重试 + 墙钟预算**的 HTTP 客户端。

    - `trust_env = False`：不读环境变量/注册表代理，**保持确定性**；代理由本模块
      **显式**注入（`resolve_proxy()`）—— 加密交易所直连不通，见模块头「网络路径」。
    - 瞬态错误（连接失败 / 429 / 5xx）才重试；4xx 业务错误直接抛。
    - 每次请求前查预算，超了抛 `CryptoSourceError`（而不是无限等下去）。
    """

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT_S, retry: int = DEFAULT_RETRY,
                 backoff: Iterable[float] = DEFAULT_BACKOFF,
                 budget_s: float = DEFAULT_BUDGET_S, pause: float = 0.0,
                 proxy: str | None = None,
                 raw_domain: str = "", raw_date: str = "",
                 throttle: bool | None = None, bucket=None):
        self.timeout = float(timeout)
        self.retry = int(retry)
        self.backoff = tuple(backoff)
        if len(self.backoff) < self.retry:
            raise ValueError(
                f"backoff 只有 {len(self.backoff)} 项，需要 ≥ retry({self.retry}) 项")
        self.budget_s = float(budget_s)
        self.pause = float(pause)
        self._deadline = time.monotonic() + self.budget_s
        self.calls = 0                                  # 供测试断言"调用次数有界"
        self.proxy = resolve_proxy() if proxy is None else proxy
        # ── 自我节流（2026-10-20，见模块头「weight 令牌桶」）─────────────────────
        # `throttle=None` ⇒ 看环境开关（缺省 **开**）。关掉只给离线基准/桩用。
        self.throttle = throttle_enabled() if throttle is None else bool(throttle)
        self._bucket = bucket if bucket is not None else _BUCKET
        self.weight_used = 0                            # 本实例累计记账的 weight
        self.throttle_waited_s = 0.0                    # 本实例因令牌桶等待的秒数
        self.bans = 0                                   # 本实例命中封禁次数（可观测）
        # ── 原始层（2026-10-13 老板指示）：**源原样字节**先落盘再进 lake ──────────
        # 挂在请求层是刻意的：每个端点的每次请求都自动覆盖，业务侧零改动、不会漏。
        # ⚠️ 落盘失败**不阻断取数**（原始层是新增要求，不该拖垮生产链路）；
        #    缺口由门禁判据（质检\原始层质检.py）与凌晨补拉任务兜住。
        self.raw_domain = str(raw_domain or "")
        self.raw_date = str(raw_date or "")   # 空 ⇒ 按 UTC 日（加密域口径）
        self.raw_key: str = ""                # 主流程按"当前标的/数据集"设置
        self.raw_written = 0                  # 暂存的**分片数**（= HTTP 响应份数）
        self.raw_files = 0                     # 实际**落盘文件数**（多分片合并后）
        self.raw_failed = 0
        # 本次作用域是否**半截**（异常退出）——由 `_raw_scope` 置位，落盘时标 `partial`
        self._raw_partial = False
        # ⚠️ 逐分片元数据在**模块级** `_RAW_CMETA`（与 `_RAW_BUF` 同键同生命周期）——
        #    原先这里是 `self._raw_first_meta`（实例属性 + 只记首个请求）⇒ E-05 撒谎的根因。
        s = requests.Session()
        s.trust_env = False                             # 不读环境变量/注册表代理
        s.headers.update({"User-Agent": "A-data-crypto/1.0"})
        if self.proxy:
            s.proxies.update({"http": self.proxy, "https": self.proxy})
        self._s = s

    # -- 内部 --
    def _left(self) -> float:
        return self._deadline - time.monotonic()

    def left(self) -> float:
        """**本预算窗口还剩多少秒**（≤0 = 已耗尽）。

        🔴 公开出来的理由（2026-10-14 实测）：预算耗尽后，`get_json` 对**每一次**调用都立刻抛
        "取数超预算"，但**调用方仍在逐项循环** —— 而每次循环都先查一次账本（DuckLake，~0.4s/次）
        再抛异常。实测 `加密日更.py` 因此把 **2,574 项**逐个空转掉了 **36 分钟**，
        最后被编排器的 2400s 超时杀掉（`c1 加密日更 rc=124`）。
        ⇒ 调用方需要这个数来**在窗口耗尽时立刻停手**（fail-fast），而不是把剩下的项一条条"报失败"。
        """
        return self._left()

    def new_budget_window(self, label: str = "") -> float:
        """**重置墙钟预算窗口**（同一进程内换个阶段重新计时）→ 返回新窗口秒数。

        🔴 为什么需要（2026-10-14 实测的**系统性缺陷**）：预算原先是**整轮共用一个 deadline**，
        而 `加密日更.py` 按 `ALL_DATASETS` 顺序跑 kline → funding → open_interest → long_short
        → taker_ratio。实测每次都是 **kline 自己把预算烧光**（10:00 那轮 10:20:04 就打满了
        1200s，之后每次请求都立刻抛"取数超预算"），⇒ **后四个数据集一次都没轮上**。
        症状不是"报错"而是"水位长期停在过去"：门禁 C7 一直报
        `funding 滞后 18h / long_short 16h / taker_ratio 17h / open_interest 7h`，
        而 kline 水位一直新鲜 —— 看起来像"交易所不给数据"，实际是**我们自己把它们饿死了**。
        ⇒ 每个数据集各给一个窗口，谁也别想独占（窗口总量仍受单轮墙钟上限约束）。
        """
        self._deadline = time.monotonic() + self.budget_s
        return self.budget_s

    def get_json(self, url: str, params: dict[str, Any] | None = None, *,
                 label: str = "") -> Any:
        """GET → JSON。瞬态错误有界重试；超预算/重试耗尽抛 CryptoSourceError。

        成功时**先把响应原始字节交给原始层**（`_raw_land`），再返回解析结果 ——
        原始层是"每个请求都落"，挂在这里业务侧零改动、也不会漏。

        🔴 2026-10-20 内置三道**自我节流**（口径见模块头「weight 令牌桶」一节）：
          ① `_wait_ban()` —— IP 级封禁（**跨进程共享**）未解封前不发请求；
          ② `WeightBucket.acquire(weight)` —— 按端点真实 weight 取令牌（等不起 ⇒ 预算错）；
          ③ `X-MBX-USED-WEIGHT-1M` 校准 + 429/418 解析 `banned until` 登记全局退避。
        命中封禁**不消耗重试次数**：IP 级状态不是"这次请求错了"，耗重试只会让下一个 unit
        白挨一次失败（实测 8 路事故里 8 个 worker 全记 rc=1 就是这么来的）。
        """
        last: Exception | None = None
        attempt = 0
        ban_waits = 0
        while attempt <= self.retry:
            left = self._left()
            if left <= 0:
                raise CryptoBudgetError(
                    f"取数超预算（{self.budget_s:.0f}s）：{label or url}"
                    + (f"（最后一次错误：{last}）" if last else ""))
            # ① 全局封禁：到点前一律不发请求（`)` 里可能把预算等穿 ⇒ 直接转 defer）
            self._wait_ban(label)
            # ② 令牌桶：按端点 weight 记账（多路并行时不会叠着把 IP 打爆）
            w = binance_weight(url, params)
            if self.throttle:
                self.throttle_waited_s += self._bucket.acquire(w, deadline=self._deadline)
                self.weight_used += w
            if self.pause > 0:
                time.sleep(self.pause)
            self.calls += 1
            try:
                r = self._s.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as e:       # 连接/超时 → 瞬态
                last = e
                attempt += 1
                if attempt <= self.retry:
                    time.sleep(min(self.backoff[min(attempt - 1, len(self.backoff) - 1)],
                                   max(0.0, self._left())))
                continue
            # ③ 服务端用量校准（418/429 也带这个头 ⇒ 先校准再判状态）
            if self.throttle:
                self._note_weight(r)
            if r.status_code == 200:
                self._raw_land(url, params, r)      # 原始层：源原样字节入缓冲
                return r.json()
            if self._is_ban(r):
                ban_waits += 1
                self.bans += 1
                self._register_ban(r, label)
                if ban_waits > BAN_MAX_WAITS:
                    raise CryptoSourceError(
                        f"{label or url} 连续 {ban_waits} 次命中限流封禁（已登记解封时刻）"
                        f"—— 本轮不再重试（请降到 1 路并发/走 --source vision）")
                continue                            # **不**消耗重试次数
            # 429/5xx 之外的 5xx 才是"真瞬态"；其余（400/404 等）是请求本身的问题
            if 500 <= r.status_code < 600:
                last = CryptoSourceError(f"HTTP {r.status_code}: {r.text[:160]}")
                attempt += 1
                if attempt <= self.retry:
                    time.sleep(min(self.backoff[min(attempt - 1, len(self.backoff) - 1)],
                                   max(0.0, self._left())))
                continue
            raise CryptoSourceError(
                f"{label or url} 返回 HTTP {r.status_code}：{r.text[:200]}")
        raise CryptoSourceError(f"{label or url} 重试 {self.retry} 次仍失败：{last}")

    # -- 自我节流的小件 -----------------------------------------------------------------
    @staticmethod
    def _is_ban(r) -> bool:
        """429 / 418 / 响应体带 `code=-1003` ⇒ 都按"限流封禁"处理。"""
        if r.status_code in (418, 429):
            return True
        return "-1003" in (getattr(r, "text", "") or "")

    def _note_weight(self, r) -> None:
        """响应头 `X-MBX-USED-WEIGHT-1M`（ms 版是 `-1M`，另有按秒的 `X-MBX-USED-WEIGHT`）。"""
        h = getattr(r, "headers", None) or {}
        try:
            used = h.get("X-MBX-USED-WEIGHT-1M") or h.get("x-mbx-used-weight-1m")
        except AttributeError:
            used = None
        if used:
            self._bucket.note_server_used(used)

    def _register_ban(self, r, label: str) -> int:
        """解析并登记解封时刻（解析不出 ⇒ 保守退避 `BAN_DEFAULT_S`）。返回 until_ms。"""
        until = parse_ban_until_ms(getattr(r, "text", "") or "",
                                   getattr(r, "headers", None) or {})
        if not until:
            until = int(time.time() * 1000) + int(BAN_DEFAULT_S * 1000)
        set_ban(until, why=f"{label or ''} HTTP {r.status_code}")
        rem = max(0.0, (until - time.time() * 1000) / 1000.0)
        _throttle_log(f"⛔ 命中限流封禁（{label or '?'} HTTP {r.status_code}）："
                      f"服务端解封还有 {rem:.0f}s ⇒ 全局退避（同机所有进程共享），不消耗重试次数")
        return until

    def _wait_ban(self, label: str = "") -> None:
        """等封禁解除；剩余封禁**超出本轮预算** ⇒ 抛 `CryptoBudgetError`（本轮不做，下轮续）。"""
        rem = ban_remaining_s()
        if rem <= 0:
            return
        left = self._left()
        # 等不起（超出预算或超出单次等待硬上限）⇒ 立刻转 defer，别把一轮挂死在等封禁上
        if rem > BAN_WAIT_MAX_S or rem > left:
            raise CryptoBudgetError(
                f"IP 处于限流封禁中还有 {rem:.0f}s（本轮预算剩 {max(0.0, left):.0f}s、"
                f"单次等待上限 {BAN_WAIT_MAX_S:.0f}s）⇒ 本轮不发请求（下轮续；这不是失败）："
                f"{label or ''}")
        _throttle_log(f"⏳ 等限流解封 {rem:.0f}s 后再发请求（{label or ''}）")
        t0 = time.monotonic()
        while True:
            rem = ban_remaining_s()
            if rem <= 0:
                break
            time.sleep(min(2.0, rem))
        self.throttle_waited_s += time.monotonic() - t0

    def _raw_land(self, url: str, params: dict | None, r) -> None:
        """把**源返回的原始字节**暂存进缓冲（真正的落盘在 `_raw_scope` 退出时）。

        缓冲而非即刻写：分页场景下同键会来多份，即刻写会互相覆盖（见 `_RAW_BUF` 注释）。
        """
        if not self.raw_domain or not _raw_on():
            return
        try:
            key = self.raw_key
            if not key:
                # 🔴 缺键 ⇒ 回落到**端点级**文件名（URL 末段）。对"每标的/每周期一次请求"的
                #    取数函数，这等于让 525 只标的写同一个文件 —— 实测丢了整份数据（见
                #    `binance_funding` docstring）。这里**不抛错**（面板类单次请求
                #    premiumIndex / ticker24h 本就没有键，抛错会拖垮取数），但必须**可数可见**：
                #    计数进 `raw_state()["key_fallback"]`，并由自检断言"取数函数不得依赖回落"。
                key = url.rsplit("/", 1)[-1] or "resp"
                _RAW_KEY_FALLBACK[key] = _RAW_KEY_FALLBACK.get(key, 0) + 1
                if sum(_RAW_KEY_FALLBACK.values()) <= 3:
                    print(f"  ⚠️ 原始层未设 raw_key ⇒ 回落到 URL 末段 {key!r}："
                          f"同一端点的多标的/多周期会互相覆盖（请在取数函数里传 raw_key）",
                          flush=True)
            # 优先用响应**原始字节**（真·源原样）；只有拿不到响应体时才退化重序列化。
            payload, _reserialized = payload_of(r)
            if key not in _RAW_SEQ:
                _RAW_SEQ[key] = 0
            seq = _RAW_SEQ[key]
            # 逐分片登记本次请求的 url/params（**不是**"本键首个请求"）——E-05 的修法：
            # 元数据与载荷靠**同一个 (key, seq)** 绑定，落盘时按 seq 顺序一并交给 `原始层.write`。
            _RAW_CMETA[(key, seq)] = {"index": seq, "url": url, "params": dict(params or {}),
                                      "sha256": sha256_hex(payload), "bytes": len(payload)}
            _RAW_BUF[(key, seq)] = payload
            _RAW_SEQ[key] = seq + 1
            self.raw_written += 1
        except Exception as e:  # noqa: BLE001
            self.raw_failed += 1
            if self.raw_failed <= 3:
                _raw_log(f"⚠️ 原始层暂存失败（{type(e).__name__}: {e}）")

    def _raw_flush(self) -> dict:
        r"""把本实例**本次作用域**攒下的分片合并落盘（同键多分片 → JSON 数组）。

        返回 {落盘份数, 分片数}。失败计入 `raw_failed`，不抛（不阻断取数）。

        🔴 2026-10-18 **收敛**：合并 / **「只增不减」拒写** / 逐分片元数据 / 覆盖区间都在
        `_原始层助手`（本模块只留"按 `raw_key` 分组 + 归到数据日期"这层接线）。语义不变：
        · E-05（`.meta` 描述的就是这一份载荷）—— 每片带自己的 url/params，逐片交给 `write`；
        · **`partial`**（分页中途失败 ⇒ 半截文件留痕）—— 由 `_raw_scope` 置位后透传；
        · **覆盖区间从字节读**（`cover_style="payload-bytes"`）—— 不夸大请求窗口。

        🆕 **「只增不减」**（本轮补上，A 原先没有）：本次分片数 < 已落盘份数 ⇒ **拒写 + 告警**
        （对照数取自 `.meta.note` 的 `xNchunks`，见 `_原始层助手.existing_chunks`）。理由：
        一次不完整的重跑（限流丢页 / 中途失败）会把完整的那份原始层**静默抹掉**，而
        `.meta`/索引看起来一切正常 —— 这是审计里"只有 C/D 有、A/B 没有"的那条安全差。
        实测影响面（只读扫 `D:\A-data\raw` 全部索引 198,825 行）：历史上 crypto 域出现过
        **2,475 处"同键分片数下降"**（其中 1,987 处是同一轮里多标的共用回落键造成的互相覆盖，
        即包 E 那类事故；其余是补拉窗口变窄）。补上之后这些重跑会被拒写并留痕，而不是覆盖。
        """
        if not self.raw_domain or not self.raw_failed and not _RAW_BUF:
            return {"files": 0, "chunks": 0}
        keys = {k for (k, _s) in _RAW_BUF}
        files = chunks = 0
        for key in sorted(keys):
            seqs = sorted(s for (k, s) in _RAW_BUF if k == key)
            parts = [_RAW_BUF.pop((key, i)) for i in seqs]
            metas = [_RAW_CMETA.pop((key, i), None) for i in seqs]
            metas = [m for m in metas if m]
            if not parts:
                continue
            chunks += len(parts)
            first = metas[0] if metas else {}
            # 分片原地序 = seq 序；元数据缺失只可能是"缓冲与元数据不同步"（同一 try 里成对赋值，
            # 正常不可达）⇒ 缺的那片给空 url/params，仍逐片登记（宁可元数据稀薄，也不撒谎）。
            metas = metas + [None] * (len(parts) - len(metas))
            shards = [Shard(tag="resp", payload=p, url=(m or {}).get("url", ""),
                            params=dict((m or {}).get("params") or {}))
                      for p, m in zip(parts, metas)]
            try:
                # ⚠️ 归到**数据日期**（请求区间起点），不是运行日 —— 否则多天补拉会互相覆盖
                day = self.raw_date or _raw_day_of(first.get("params"))
                # 🔴 **未走完的当日 ⇒ 这份字节必然不全**（`DEF-20261024-03`，2026-10-25）。
                #    源侧对一个还没收线的 UTC 日只能给到"现在"，而 `.meta.cover` 只到**日**
                #    粒度 ⇒ 不标 `partial` 的话它会被判"已覆盖"，后续轮次再也不重取，
                #    **当天尾部永久缺失**（实测 10-24/10-25 的 1m 各只有 181 根、停住不动）。
                #    判据：载荷字节推出来的覆盖区间**够到今天(UTC)或更晚** ⇒ 标 partial。
                #    ⚠️ 只在"字节推得出区间"时判；推不出（`None`）就保持原状，不瞎标。
                _part = self._raw_partial
                if not _part:
                    _pl = (shards[0].payload if len(shards) == 1
                           else join_chunks([s.payload for s in shards]))
                    _cov = cover_of_chunks(shards, _pl)
                    if _cov and str(_cov.get("end") or "") >= _utc_today_iso():
                        _part = True
                st = merge_and_write(domain=self.raw_domain, day=day, ident=key, shards=shards,
                                     cover_style="payload-bytes", partial=_part,
                                     guard=True, log=_raw_log,
                                     refuse_hint="（缺页由 补拉原始层.py / 加密归档源 重取）")
                if st.get("kept"):
                    _RAW_KEPT["n"] += 1
                if st.get("files"):
                    files += 1
                if st.get("failed"):
                    self.raw_failed += int(st["failed"])
            except Exception as e:  # noqa: BLE001
                self.raw_failed += 1
                if self.raw_failed <= 3:
                    _raw_log(f"⚠️ 原始层合并落盘失败（{type(e).__name__}: {e}）")
        for k in list(_RAW_SEQ):
            if k in keys:
                _RAW_SEQ.pop(k, None)
        return {"files": files, "chunks": chunks}


def _join_chunks(parts: list[bytes]) -> bytes:
    """同键多分片拼成**一个 JSON 数组**（保留每片原始字节，逐片可还原）。

    ⚠️ 2026-10-18 收敛：实现上移到 `_原始层助手.join_chunks`（**唯一实现**）。这里保留旧名，
    因为 `scripts\\v2\\原始层.py` 的自检注释引用了 `_cryptosrc._join_chunks`。
    形状：`[<页1 原文>,<页2 原文>,…]` —— 单分片时不拼（保持与源逐字节一致）。
    """
    return join_chunks(parts)


@contextmanager
def _raw_scope(http: HttpClient, key: str):
    """临时设定 `http.raw_key`（原始层分组键）；**退出时把本作用域的分片合并落盘**。

    为什么用作用域：
      - `HttpClient` 实例跨标的/跨数据集共享，裸赋值会互相覆盖（写错文件 = 原始层错位）；
      - 分页（一个作用域内多次请求）必须在**退出时**才落盘，否则后页覆盖前页（实测踩到）。

    🔴 **异常退出时标 `partial`**（2026-10-18 实测抓到）：分页跑到一半抛异常（429/预算耗尽）时，
    已成功的那几页**仍会落盘**（这是对的：它们是真实的源字节），但必须让"这份文件是半截的"
    **可见**——否则 `.meta` 会声称覆盖整个请求窗口，续跑与判据都会被骗过。

    🔴 2026-10-19（DEF-20261019-04）：退出时落盘改成**按需调用**（`getattr`）——
    `--from-raw` 的回放客户端（`RawReplayClient`）**只读不写**，它没有也不需要 `_raw_flush`。
    这样"原始层落盘骨架"仍然只有**一份**实现（门禁「跨域写登记」D3 棘轮：同一职责只许一份），
    不必为了让作用域能用在回放上而抄第二份。
    """
    prev = getattr(http, "raw_key", "")
    prev_partial = getattr(http, "_raw_partial", False)
    try:
        http.raw_key = key or prev
        yield http
    except BaseException:
        http._raw_partial = True        # 正在传播的异常 ⇒ 本次作用域是半截的
        raise
    finally:
        http.raw_key = prev
        _flush = getattr(http, "_raw_flush", None)     # 只读客户端没有它 ⇒ 什么都不落
        if _flush is not None:
            try:
                st = _flush()
                http.raw_files += st.get("files", 0)
            except Exception as e:  # noqa: BLE001
                http.raw_failed += 1
                _raw_log(f"⚠️ 原始层合并落盘失败（{type(e).__name__}: {e}）")
        http._raw_partial = prev_partial


def _utc_today_iso() -> str:
    """今天的 UTC 日（`YYYY-MM-DD`）—— 与 `_raw_day_of` / `原始层.cover` 同一口径。"""
    return now_utc().strftime("%Y-%m-%d")


def _raw_day_of(params: dict | None) -> str:
    """原始层该归到哪个**UTC 日**目录 —— 取**请求区间的起点**，不是运行日。

    为什么（2026-10-13 实测踩到）：补拉会用 `--start 2026-10-05 --end 2026-10-13` 一次性
    拉多天，若按**运行日**归档，146 份文件会全落进 `2026-10-13/` —— 而它们装的是
    10-05~10-12 的数据 ⇒ **下一轮补拉同名覆盖，历史那几天的原始层永远留不下**。
    按数据日期归档后：`2026-10-05/` 装 10-05 起的那批，重跑幂等且可逐日对照。
    """
    st = None
    if params:
        st = params.get("startTime") or params.get("start")
    if st is not None:
        try:
            d = ms_to_dt(int(st))
            if d is not None:
                return d.strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            pass
    return now_utc().strftime("%Y-%m-%d")      # 无区间参数（如 exchangeInfo）⇒ 用当前 UTC 日


def parse_binance_klines(raw: list) -> list[tuple]:
    """Binance K 线数组 → 归一化行。

    原始 12 列顺序（现货与合约同构）：
    `[openTime, open, high, low, close, volume, closeTime, quoteAssetVolume,
      numberOfTrades, takerBuyBaseAssetVolume, takerBuyQuoteAssetVolume, ignore]`

    ⚠️ 所有数值字段 Binance 一律返回**字符串** —— 不转 float 会让 `sum()` 变成字符串拼接。
    """
    out = []
    for k in raw:
        out.append((
            ms_to_dt(k[0]),
            float(k[1]), float(k[2]), float(k[3]), float(k[4]),
            float(k[5]),                       # volume（base 量）
            float(k[7]),                       # quote_volume（计价币量）
            int(k[8]),                         # trades
            float(k[9]),                       # taker_buy_volume（base）
            float(k[10]),                      # taker_buy_quote_volume
        ))
    return out


def parse_okx_candles(raw: list) -> list[tuple]:
    """OKX K 线数组 → 与 `parse_binance_klines` **同构**的行（便于同表落地）。

    OKX 列序：`[ts, open, high, low, close, vol, volCcy, volCcyQuote, confirm]`
    - `vol` = base 量（对应 Binance `volume`）
    - `volCcy` = 计价币量（对应 `quote_volume`）
    - OKX **不提供**成交笔数与主动买入量 → 补 0（`trades=0` 是"未知"而非"真的 0"，
      故落库后这两列在 OKX 来源行上不可用；本版主源是 Binance，OKX 仅兜底）
    """
    out = []
    for k in raw:
        out.append((
            ms_to_dt(k[0]),
            float(k[1]), float(k[2]), float(k[3]), float(k[4]),
            float(k[5]), float(k[6]),
            0, 0.0, 0.0,
        ))
    return out


def parse_funding(raw: list) -> list[tuple]:
    """Binance 资金费历史 → `(funding_time, funding_rate, mark_price)`。

    ⚠️ 费率是 **该次结算**的费率（`0.0001` = 0.01%），**不是 per-8h**（DEF-20261022-20）：
    结算周期有 **4h / 8h / 1h** 三档（库内实测 4h 62.1% / 8h 34.5% / 1h 3.3%，真值列 =
    `funding_effective.period_h`）⇒ **年化 = rate × (24 / period_h) × 365**；
    只有把费率折算成「per-8h 等价」（`rate × interval_h / 8`）之后，才等价于旧的 `× 3 × 365`。

    ⚠️ **结算时间戳有毫秒抖动**：实测 `2026-09-27 08:00:00.001000`（交易所内部调度延迟）。
    不归整会让「8h 槽位判定」（`hour ∈ {0,8,16}`）与「按结算时刻去重」双双失效 ——
    同一笔结算可能被算两次，或落在 07:59:59.999 上被漏算。
    参考实现（Vibe-Trading `ccxt_loader.py:411-421`）同样做法：**一律 `.round("s")`**。
    """
    out = []
    for x in raw:
        dt = ms_to_dt(x["fundingTime"])
        if dt is not None:
            # 毫秒 → 秒（`round` 而非 `replace`：抖动也可能向下取到 xx:59:59.999）
            dt = dt.replace(microsecond=0) if dt.microsecond < 500_000 else \
                dt.replace(microsecond=0) + timedelta(seconds=1)
        out.append((dt, float(x["fundingRate"]), float(x.get("markPrice") or 0.0)))
    return out


def parse_open_interest(raw: list) -> list[tuple]:
    """Binance 持仓量历史 → `(ts, sum_oi, sum_oi_value)`（币量 / 计价币额）。"""
    return [
        (ms_to_dt(x["timestamp"]), float(x["sumOpenInterest"]), float(x["sumOpenInterestValue"]))
        for x in raw
    ]


def parse_long_short(raw: list) -> list[tuple]:
    """Binance 多空比 → `(ts, long, short, ratio)`。

    三种端点的字段名不同但语义同构：
    - `globalLongShortAccountRatio`：longAccount / shortAccount（**账户数**占比）
    - `topLongShortAccountRatio`：同上，但只统计大户账户
    - `topLongShortPositionRatio`：longAccount/shortAccount 实为**持仓量**占比
    """
    return [
        (ms_to_dt(x["timestamp"]), float(x["longAccount"]),
         float(x["shortAccount"]), float(x["longShortRatio"]))
        for x in raw
    ]


def parse_taker(raw: list) -> list[tuple]:
    """Binance 主动买卖量 → `(ts, buy_vol, sell_vol, buy_sell_ratio)`。"""
    return [
        (ms_to_dt(x["timestamp"]), float(x["buyVol"]),
         float(x["sellVol"]), float(x["buySellRatio"]))
        for x in raw
    ]


def parse_exchange_info(raw: dict, *, include_non_trading: bool = False) -> list[tuple]:
    """Binance U 本位合约标的表 → `(symbol, base, quote, contract_type, onboard_ms, status,
    tick, step, min_notional, delivery_date)`（**第 10 项 2026-11-10 新增**）。

    过滤规则：只保留 `contractType=PERPETUAL` 的**线性 USDT 永续**；`status` 的门槛由参数控制：

      · `include_non_trading=False`（**缺省，一切既有调用点**）⇒ 只出 `status=TRADING`
        ⇒ 行为与改前**逐字相同**（既有对拍不用重跑）；
      · `include_non_trading=True`（**只有** `加密日更.land_symbol_meta` 用）⇒ 连
        `SETTLING` / `PENDING_TRADING` 一起出，并带 `delivery_date`。

    🔴 为什么留缺省不过滤（B10 / PLAN §4，2026-11-10）：`加密日更.contract_table` 的 D4
    交叉核对是「源侧解析器 vs 本地分类器必须同集合」。把解析侧一并放开 ⇒ `parse_only`
    立刻变成几百条假漂移（SETTLING 是**故意**被分类器排除的）。所以放开的是"登记路径"，
    不是"轮转路径"：
      · 轮转集（`cls['rows']`）仍 = TRADING ∩ 分类器可交易 ⇒ 一个标的都没变；
      · 登记集（`cls['rows_all']`）= 全部 PERPETUAL·USDT（含已退市）⇒ `symbol_meta`
        从此能回答"这只曾存在过、什么时候下架"（存活偏差回填的前提）。
    """
    out = []
    for s in raw.get("symbols", []):
        if not include_non_trading and s.get("status") != "TRADING":
            continue
        if s.get("contractType") != "PERPETUAL":
            continue
        if s.get("quoteAsset") != "USDT" or s.get("marginAsset") != "USDT":
            continue
        tick = step = 0.0
        min_notional = 0.0
        for f in s.get("filters", []):
            if f.get("filterType") == "PRICE_FILTER":
                tick = float(f.get("tickSize") or 0.0)
            elif f.get("filterType") == "LOT_SIZE":
                step = float(f.get("stepSize") or 0.0)
            elif f.get("filterType") == "MIN_NOTIONAL":
                min_notional = float(f.get("notional") or 0.0)
        out.append((
            s["symbol"], s.get("baseAsset", ""), s.get("quoteAsset", ""),
            s.get("contractType", ""), ms_to_dt(s.get("onboardDate")), s.get("status", ""),
            tick, step, min_notional,
            # 🆕 B10：`deliveryDate`（永续为 far-future / 已退市的是真实下架时刻）——
            #    时点存活语义靠它；`None` 表示源侧没给（**不许**当"还在交易"用）。
            ms_to_dt(s.get("deliveryDate")),
        ))
    return out


# ---------------------------------------------------------------- 分页取数

def _page_binance_klines(http: HttpClient, base: str, path: str, symbol: str,
                         interval: str, start_ms: int, end_ms: int, *,
                         limit: int = 1000, label: str = "",
                         raw_key: str = "") -> list[tuple]:
    """Binance K 线分页（前向游标：用上一页最后一根的 openTime + 周期 推进）。

    「取不满即 fail fast」：翻到 MAX_PAGES 而末根仍早于 `end_ms - 周期` → 抛错。
    """
    span = INTERVAL_MS[interval]
    rows: list[tuple] = []
    cur = start_ms
    pages = 0
    with _raw_scope(http, raw_key):
        while cur < end_ms:
            pages += 1
            if pages > MAX_PAGES:
                raise CryptoSourceError(
                    f"{label or symbol} 分页超过硬上限 {MAX_PAGES} 页（start={ms_to_dt(start_ms)} "
                    f"interval={interval}）—— 检查区间与周期是否配错")
            raw = http.get_json(f"{base}{path}", {
                "symbol": symbol, "interval": interval,
                "startTime": cur, "endTime": end_ms, "limit": limit,
            }, label=f"{label or symbol} klines")
            if not raw:
                break
            chunk = parse_binance_klines(raw)
            rows.extend(chunk)
            nxt = int(raw[-1][0]) + span
            if nxt <= cur:                   # 防御：游标不前进说明接口口径变了
                raise CryptoSourceError(
                    f"{label or symbol} 分页游标未推进（cur={cur}），已中止")
            cur = nxt
            if len(raw) < limit:             # 不足一页 = 已到区间末尾
                break
    # 越界裁剪：Binance 的 endTime 是"闭区间近似"，最后一页可能带出 end 之后的 bar
    rows = [r for r in rows if r[0] is not None and start_ms <= dt_to_ms(r[0]) <= end_ms]
    if rows and dt_to_ms(rows[-1][0]) < end_ms - span and pages >= MAX_PAGES:
        raise CryptoSourceError(f"{label or symbol} 历史不完整（翻满 {pages} 页仍未取到区间末尾）")
    return rows


def binance_klines(http: HttpClient, symbol: str, interval: str,
                   start: datetime | str, end: datetime | str, *,
                   market: str = "um", limit: int = 1000,
                   raw_key: str = "") -> list[tuple]:
    """Binance K 线（`market="um"` 合约 / `"spot"` 现货），返回归一化行。

    合约单页上限 1500，现货 1000 —— 这里统一按调用方给的 limit 走（缺省给现货的安全值）。

    `raw_key`：原始层分组键（缺省 `{symbol}.klines.{interval}`）——**必须带周期**，
    同一标的的多个分页会写进同一份原始文件，从而可逐字节还原整个响应序列
    （不要传每页不同的键，否则会碎片化）。

    🔴 **这里曾是一个真·数据丢失 bug**（E-04，2026-10-18 修）：缺省键曾是 `{symbol}.klines`
    —— **不含周期**。而日更对同一标的要跑 8 档（1m/5m/15m/30m/1h/4h/8h/1d），
    `for f in freqs: land_kline(...)` ⇒ **8 份响应依次写同一个文件**，后一档把前一档顶掉：
    每 (标的×日) 只剩**最后一次写入那一档**的字节，**7/8 字节丢失**，而文件数看起来完全正常
    （每标的一份）。实测 2026-10-14 的 178 份 `*.klines` 全是 `interval=1m`、
    10-16 的 525 份是 `{15m:67, 1m:382, 1d:76}` —— 只有读 `.meta` 才看得出剩下的是哪一档。
    ⇒ 键必须**逐字对齐** `scripts\\v2\\原始层规则.py` 里 `crypto.kline` 的 `ident_lag`
    （= `{symbol}.klines.{freq}`）：判据是拿 lake 的 (UTC 日 × 标的 × 周期) 去这个 ident 上找文件。
    """
    if interval not in BINANCE_INTERVALS:
        raise CryptoSourceError(
            f"不支持的周期 {interval!r}（Binance 可用：{'/'.join(BINANCE_INTERVALS)}）")
    if market == "um":
        base, path = BINANCE_FAPI, "/fapi/v1/klines"
    elif market == "spot":
        base, path = BINANCE_SPOT, "/api/v3/klines"
    else:
        raise CryptoSourceError(f"market 只能是 um|spot，收到 {market!r}")
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    if s_ms is None or e_ms is None:
        raise CryptoSourceError("start/end 不可为空")
    return _page_binance_klines(http, base, path, symbol, interval, s_ms, e_ms,
                                limit=limit, label=f"{market}:{symbol}",
                                raw_key=raw_key or f"{symbol}.klines.{interval}")


def okx_candles(http: HttpClient, inst_id: str, bar: str,
                start: datetime | str, end: datetime | str, *,
                limit: int = 300, raw_key: str = "") -> list[tuple]:
    """OKX K 线兜底（倒序游标 `after`：取比 after 更**老**的数据）。

    OKX 用**带连字符的 instId**（`BTC-USDT-SWAP`），不是 Binance 的 `BTCUSDT`。
    `history-candles` 覆盖多年历史，`candles` 只有近期 —— 这里按起点 age 自动选。
    """
    if bar not in OKX_BARS:
        raise CryptoSourceError(
            f"不支持的 OKX bar {bar!r}（可用：{'/'.join(OKX_BARS)}）")
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    if s_ms is None or e_ms is None:
        raise CryptoSourceError("start/end 不可为空")
    age_days = (time.time() * 1000 - s_ms) / 86_400_000
    path = "/market/history-candles" if age_days > 400 else "/market/candles"
    span = INTERVAL_MS[bar]
    rows: list[tuple] = []
    cursor = e_ms                                   # after = 取更老的 → 从 end 往过去翻
    pages = 0
    with _raw_scope(http, raw_key or f"{inst_id}.okx_candles"):
        while cursor > s_ms:
            pages += 1
            if pages > MAX_PAGES:
                raise CryptoSourceError(f"OKX:{inst_id} 分页超过硬上限 {MAX_PAGES} 页")
            js = http.get_json(f"{OKX_API}{path}", {
                "instId": inst_id, "bar": OKX_BARS[bar],
                "after": cursor, "limit": limit,
            }, label=f"okx:{inst_id}")
            if str(js.get("code")) != "0":
                raise CryptoSourceError(f"OKX:{inst_id} 业务错误 code={js.get('code')} {js.get('msg')}")
            data = js.get("data") or []
            if not data:
                break
            chunk = parse_okx_candles(data)
            rows.extend(chunk)
            oldest = min(dt_to_ms(r[0]) for r in chunk)
            if oldest >= cursor:                        # 游标不前进 → 中止（防死循环）
                break
            cursor = oldest
            if len(data) < limit:
                break
        rows = [r for r in rows if s_ms <= dt_to_ms(r[0]) <= e_ms]
        rows.sort(key=lambda r: r[0])
        _ = span
    return rows


def binance_funding(http: HttpClient, symbol: str,
                    start: datetime | str, end: datetime | str, *,
                    limit: int = 1000, raw_key: str = "") -> list[tuple]:
    """Binance 资金费历史（`startTime`/`endTime` 为闭区间，前向游标）。

    `raw_key`：原始层分组键（缺省 `{symbol}.funding`）——**必须逐标的**，
    且必须与 `scripts\v2\原始层规则.py` 里 `crypto.funding` 的 `ident_lag`
    （= `{symbol}.funding`）**逐字对齐**：判据是拿 lake 的 (UTC 日 × 标的) 去这
    个 ident 上找文件，两边口径不一致就必然一边报缺、一边白存。

    🔴 **这里曾是一个真·数据丢失 bug**（包 E 修，2026-10-18）：`raw_key` 缺省是 `""`
    ⇒ `_raw_land` 回落到 **URL 末段**（`fundingRate`）⇒ **所有 525 只标的写同一个文件、
    后写的把先写的整份顶掉**，每天只剩最后一只。实测修复前
    `raw/crypto/2026-10-18/fundingRate.gz` 只有 **2 行 / 仅 ARUSDT**，而该日 lake 有
    **525 只**（1575 个结算行）⇒ 原始层在**静默丢 99.8% 的资金费字节**。
    判据侧 `crypto.funding` 因此报 **3150 处细判缺**（525 × 6 天，全部为同一原因）。
    同族实例见 `_raw_land` 的 `raw_key_fallback` 计数（缺键即回落到 URL 末段 = 必覆盖）。
    """
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    rows: list[tuple] = []
    cur = s_ms
    pages = 0
    with _raw_scope(http, raw_key or f"{symbol}.funding"):
        while cur < e_ms:
            pages += 1
            if pages > MAX_PAGES:
                raise CryptoSourceError(f"{symbol} 资金费分页超过硬上限 {MAX_PAGES} 页")
            raw = http.get_json(f"{BINANCE_FAPI}/fapi/v1/fundingRate", {
                "symbol": symbol, "startTime": cur, "endTime": e_ms, "limit": limit,
            }, label=f"{symbol} funding")
            if not raw:
                break
            rows.extend(parse_funding(raw))
            nxt = int(raw[-1]["fundingTime"]) + 1
            if nxt <= cur:
                raise CryptoSourceError(f"{symbol} 资金费游标未推进（cur={cur}），已中止")
            cur = nxt
            if len(raw) < limit:
                break
        seen: set[datetime] = set()
        uniq: list[tuple] = []
        for r in rows:
            if r[0] is not None and r[0] not in seen:
                seen.add(r[0])
                uniq.append(r)
        uniq.sort(key=lambda r: r[0])
    return uniq


def _clamp_stats_end(cur_end: int, today0_ms: int) -> int:
    r"""统计族 `endTime` 的**「只认已收线 UTC 日」钳位**（纯函数，`--self-test` 直接喂构造值）。

    规则（三档，**严格大于**才钳）：
      · `cur_end <  today0` ⇒ 原样（历史窗口，本来就全收线）；
      · `cur_end == today0` ⇒ **原样放行**（2026-11-07 修：原实现 `>=` 把它钳掉，是 off-by-one）；
      · `cur_end >  today0` ⇒ 钳到 `today0 - 1`（**保守行为不变**：越界到今天的请求一律不许要未收线数据）。

    🔴 为什么 `== today0` 必须放行（2026-11-07 实测，老板令「这个是要修的」）：
      本族端点（`takerlongshortRatio` 等）按**桶的收盘时刻**过滤 —— `endTime = D+1 00:00`
      返回的最后一根是「`D 23:00`（收盘于 `D+1 00:00`）」。取 `D = 昨天` 时 `D+1 00:00`
      **恰好等于** `today0`，于是原实现把 endTime 钳回 `today0 - 1ms`，
      那一根就永远取不到 ⇒ 每天"昨天"都只有 23 小时（实测事实层 2026-10-26~11-06 全部 12,006 = 522×23）。
      探针（`工作区\加密taker修复_20261107\_probe_clamp.py`，2026-11-07 03:39 UTC）：
        `endTime = 今天00:00 - 1ms` → 24 行 `[11-05 23:00 … 11-06 22:00]`（**没有** 11-06 23:00）
        `endTime = 今天00:00 整`    → 25 行 `[11-05 23:00 … 11-06 23:00]`（**有**，且全是已收线桶）

    ⚠️ **这不是放宽护栏**：钳位要防的是"请求**还没收线**的数据 ⇒ 落盘 cover 虚报 ⇒ partial 分片
    被回放侧 fail-closed 拒收"。而 `endTime == today0` 的窗口**整段都在过去**（`[start, today0)`），
    返回的桶全部已收盘，`cover` 不会虚报 ⇒ 放行 `==` 是修 off-by-one；
    **`> today0` 仍然照钳**（那条才是真的要防的情形）。
    """
    return today0_ms - 1 if int(cur_end) > int(today0_ms) else int(cur_end)


def _page_binance_stats(http: HttpClient, path: str, symbol: str, period: str,
                        start_ms: int, end_ms: int, parse, *,
                        limit: int = 500, label: str = "",
                        raw_key: str = "stats",
                        not_before_ms: int | None = None) -> list[tuple]:
    r"""`/futures/data/*` 系列端点的分页（**倒序游标**）。

    🔴 **为什么必须倒序**（2026-10-02 扩库时实测，前向分页是错的）：

    这些端点在**窗口内记录数 > limit** 时，返回的是**最近 `limit` 条**，
    *不是*"从 `startTime` 起的前 `limit` 条"。于是前向分页第一步就已经覆盖到区间末尾，
    循环立刻结束 —— 表现为「请求 30 天、只拿到最近 21 天」。

    | 请求窗口 | 记录数 | 返回 |
    |:--|--:|:--|
    | `[09-05 17:00, 09-10 16:00]` | 120（< 500） | ✅ 正好该窗口 |
    | `[09-03, now]` | 696（> 500） | ❌ **只给最近 500 条**（09-11 起） |

    ⚠️ **这个错是静默的**：`verify_rows` 核对的是"写入的行数"，写进去多少就核多少，
    少取的部分**不会被任何检查发现** —— 正是本项目最忌讳的"看着对、其实错"。

    倒序做法：从 `endTime` 往回翻，每页 `limit` 条，下一页 `endTime` = 本页**最早**一条 − 周期。
    """
    span = INTERVAL_MS[period]
    rows: list[tuple] = []
    cur_end = end_ms
    # 🔴 DEF-20261027-03 / -08（2026-10-27 实测定位）：统计族**只认「已收线」的 UTC 日**。
    #
    # 未钳时会发生什么（这就是"半截文件"的真正成因，不是网络故障）：
    #   调用方传 `--end 今天(UTC)` ⇒ `endTime = 今天 23:59:59`，而请求发生在当天中途
    #   ⇒ 源只可能给到"当前时刻"的数据，但落盘分片的 `cover` 是按**请求参数**推的
    #   ⇒ `.meta.cover` 声称覆盖整天 ⇒ `.meta.partial=True`
    #   ⇒ 回放侧 fail-closed（`RawMissingError`）**一律拒收** ⇒ 整条入库链停摆。
    # 实测：原始层 `crypto` 存量 **8,572 份** partial（kline 2900 / long_short 2610 /
    #   open_interest 1668 / funding 1393），其中 **95% 落在 10-24~10-27**；
    #   样例 meta：`endTime=2026-10-27 23:59:59 UTC` 而 `landed_at=2026-10-27T00:16Z`。
    #
    # 为什么钳在这里（而不是调用侧）：本函数是全部 4 个统计族（oi / long_short /
    #   taker / top_*）的**唯一**分页入口 —— 钳一处即全覆盖，调用方不必各自记得。
    # 为什么不影响 kline：分钟级 K 线走 `_page_binance_klines`，**不需要"收线"**
    #   （它按 1m/5m 粒度取到当前时刻是正常的），故那条路径一字未动。
    # 代价（已知且可接受）：统计族**当天取不到**，库里最多落后 1 个 UTC 日 ——
    #   这与 `.agents\docs\加密域数据源与完整性.md` 的既定口径一致，且如实写在 C7/C11 判据的容差里。
    # 🔴 2026-11-07：钳位本体已抽成 `_clamp_stats_end()`（纯函数，可被 `--self-test` 直接喂值）。
    #   当天口径由 `>=` 改 `>`：**只多放行 `endTime == 今天 00:00`** 这一种（排他上界、
    #   返回的桶全已收盘），`> 今天 00:00` 仍照钳 —— 详见该函数 docstring 与 `--self-test` ⑳ 组。
    _today0_ms = dt_to_ms(datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
    cur_end = _clamp_stats_end(cur_end, _today0_ms)
    pages = 0
    # 覆盖性断言用的**实际最早时间戳**（见函数末尾；CD-05）
    oldest_seen: int | None = None
    with _raw_scope(http, raw_key):
        while cur_end > start_ms:
            pages += 1
            if pages > MAX_PAGES:
                raise CryptoSourceError(f"{label or symbol} 分页超过硬上限 {MAX_PAGES} 页")
            raw = http.get_json(f"{BINANCE_FAPI}{path}", {
                "symbol": symbol, "period": period,
                "startTime": start_ms, "endTime": cur_end, "limit": limit,
            }, label=f"{label or symbol}")
            if not raw:
                break
            rows.extend(parse(raw))
            oldest = int(raw[0]["timestamp"])
            oldest_seen = oldest if oldest_seen is None else min(oldest_seen, oldest)
            if oldest <= start_ms:
                break
            nxt = oldest - span
            if nxt >= cur_end:                   # 游标不前进 → 防死循环
                break
            cur_end = nxt
            if len(raw) < limit:                 # 不足一页 = 已翻到区间开头
                break
    # 越界裁剪（端点对边界是近似处理）
    rows = [r for r in rows if r[0] is not None and start_ms <= dt_to_ms(r[0]) <= end_ms]
    rows.sort(key=lambda r: r[0])
    # 🔴 **覆盖性断言**（2026-10-02 全项目审查 CD-05 补）：
    #
    # 本函数的 docstring 自己就写着「这个错是**静默的**：`verify_rows` 核对的是
    # 写入的行数，少取的部分不会被任何检查发现」—— 但代码里**没有任何覆盖判据**，
    # 正确性全押在"倒序游标"这一处实现上。一处写错就静默少数据。
    #
    # 判据：分页结束后，**最早取到的那条**必须已经够到窗口起点附近。
    # 容差 `2 × 周期`：请求边界不一定正好落在结算点上（周期可能是 5m/15m/1h/1d）。
    # 超出即 fail-closed —— "少取"本来就该报错，而不是安静地少写几行。
    #
    # 🔴 **2026-10-26 修（口径缺陷：新上币每小时假失败）**：下界不是裸 `start_ms`，而是
    #    `max(窗口起点, 该标的**上市时刻**)`。起因（实测）：`PREDICTUSDT` 的 `onboardDate`
    #    是 2026-10-25 08:15，而 c1 的窗口是 `[10-24 00:00, 10-25]` ⇒ 上市前那段**源侧本来
    #    就没有**，但旧判据拿 `start_ms` 当下界 ⇒ 每小时抛一次 `分页**未覆盖**窗口起点`，
    #    机械层 `失败 1` 把真失败计数灌满（02:00 那轮：失败 1 = 就是它），且会持续到窗口
    #    滚过上市日为止（每上一个新币就复现两天）。
    #    ⚠️ **这不是放宽**：`not_before_ms` 缺省 `None` ⇒ 下界仍是 `start_ms`（老行为一字不改，
    #    所有既有调用方 fail-closed 不变）；只有**拿到了上市时刻证据**的调用方才启用该下界，
    #    且"上市之后的缺口"仍然判红（本函数的容差只有 `2 × 周期`）。
    _floor = start_ms if not_before_ms is None else max(start_ms, int(not_before_ms))
    if oldest_seen is not None and oldest_seen > _floor + 2 * span:
        import datetime as _dt
        _f = lambda ms: _dt.datetime.utcfromtimestamp(ms / 1000).strftime(
            "%Y-%m-%d %H:%M")
        _why = ("（窗口起点早于该标的**上市时刻**，下界按上市时刻算 ⇒ 上市前的空窗不算少取）"
                if _floor > start_ms else "")
        raise CryptoSourceError(
            f"{label or symbol} 分页**未覆盖**窗口起点：最早只取到 {_f(oldest_seen)}，"
            f"窗口起点 {_f(start_ms)}{_why}（少取 {_f(_floor)} 之前的部分）。"
            f"已翻 {pages} 页 / {len(rows)} 行 —— 该端点窗口超过 limit 时只回最近 limit 条，"
            f"前向分页会静默少取；这里 fail-closed 而不是写半截数据。")

    return rows


def binance_open_interest(http: HttpClient, symbol: str, period: str,
                          start: datetime | str, end: datetime | str, *,
                          limit: int = 500, raw_key: str = "",
                          not_before_ms: int | None = None) -> list[tuple]:
    """Binance 持仓量历史。⚠ 该端点**只保留最近 30 天**（交易所限制，无法回补更早）。

    ⚠️ 且**窗口起点不能正好是 30 天前**（`code=-1130 startTime is invalid`）——
    实测 -30 天整被拒、-29 天可以。调用方给的起点会被端点钳制，不会报错但会少取。

    `not_before_ms` = 该标的**上市时刻**（`exchangeInfo.onboardDate`）；给了它，覆盖性断言
    的下界取 `max(窗口起点, 上市时刻)` —— 上市前的空窗不算"少取"（见 `_page_binance_stats`）。
    """
    if period not in DATA_PERIODS:
        raise CryptoSourceError(f"持仓量 period 非法 {period!r}（可用：{'/'.join(DATA_PERIODS)}）")
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    return _page_binance_stats(http, "/futures/data/openInterestHist", symbol, period,
                               s_ms, e_ms, parse_open_interest,
                               limit=limit, label=f"{symbol} openInterest",
                               raw_key=raw_key or f"{symbol}.open_interest",
                               not_before_ms=not_before_ms)


#: 多空比三种口径 → Binance 端点路径（字段名同构，语义不同，落库用 kind 区分）
LONG_SHORT_KINDS = {
    "global_account": "/futures/data/globalLongShortAccountRatio",
    "top_account": "/futures/data/topLongShortAccountRatio",
    "top_position": "/futures/data/topLongShortPositionRatio",
}


def binance_long_short(http: HttpClient, kind: str, symbol: str, period: str,
                       start: datetime | str, end: datetime | str, *,
                       limit: int = 500, raw_key: str = "",
                       not_before_ms: int | None = None) -> list[tuple]:
    """Binance 多空比（`kind` ∈ `LONG_SHORT_KINDS`）。⚠ 同样只保留最近 30 天。

    `not_before_ms` 语义同 `binance_open_interest`（上市前的空窗不算少取）。
    """
    if kind not in LONG_SHORT_KINDS:
        raise CryptoSourceError(
            f"多空比 kind 非法 {kind!r}（可用：{'/'.join(LONG_SHORT_KINDS)}）")
    if period not in DATA_PERIODS:
        raise CryptoSourceError(f"多空比 period 非法 {period!r}")
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    return _page_binance_stats(http, LONG_SHORT_KINDS[kind], symbol, period,
                               s_ms, e_ms, parse_long_short,
                               limit=limit, label=f"{symbol} {kind}",
                               raw_key=raw_key or f"{symbol}.long_short.{kind}",
                               not_before_ms=not_before_ms)


def binance_taker(http: HttpClient, symbol: str, period: str,
                  start: datetime | str, end: datetime | str, *,
                  limit: int = 500, raw_key: str = "",
                  not_before_ms: int | None = None) -> list[tuple]:
    """Binance 主动买卖量（taker buy/sell）。⚠ 同样只保留最近 30 天。

    `not_before_ms` 语义同 `binance_open_interest`（上市前的空窗不算少取）。
    """
    if period not in DATA_PERIODS:
        raise CryptoSourceError(f"主动买卖量 period 非法 {period!r}")
    s_ms, e_ms = dt_to_ms(start), dt_to_ms(end)
    return _page_binance_stats(http, "/futures/data/takerlongshortRatio", symbol, period,
                               s_ms, e_ms, parse_taker,
                               limit=limit, label=f"{symbol} taker",
                               raw_key=raw_key or f"{symbol}.taker_ratio",
                               not_before_ms=not_before_ms)


def binance_exchange_info(http: HttpClient, *, raw_key: str = "") -> list[tuple]:
    """Binance U 本位合约标的表（一次全量，无分页）。"""
    with _raw_scope(http, raw_key or "exchange_info"):
        raw = http.get_json(f"{BINANCE_FAPI}/fapi/v1/exchangeInfo", {},
                            label="exchangeInfo")
    return parse_exchange_info(raw)


# ---------------------------------------------------------------- 原始层回放（两阶段落地用）
#
# 🔴 2026-10-19（缺陷单 DEF-20261019-04）：把「拉取」与「入库」拆成两个阶段后，入库阶段要
# **从原始层读回源字节**再走同一条清洗/分页路径 —— 而不是另写一套"从 raw 解析"的旁路。
#
# 为什么必须是"同一个客户端签名"而不是第二套解析（这是本模块这一节存在的**唯一理由**）：
#   · 分页 / 越界裁剪 / 去重 / 覆盖性断言全部留在原处（`_page_binance_klines` /
#     `_page_binance_stats` / `binance_funding`），回放只替换"HTTP 响应从哪来"这一层；
#   · ⇒「边拉边写」与「原始层回放入库」解出的行**逐值相同**是**结构性**保证，
#     不是靠两套实现对拍到一致（两套实现 = 迟早两套口径，比原问题更坏）；
#   · 页的选择只用原始层里**记下来的请求参数**（`.meta.chunks[i].params`）+ 数据本身的
#     时间戳方向，**不猜端点语义** ⇒ 端点改分页策略也不会让回放静默错页。

class RawMissingError(CryptoSourceError):
    """原始层里**没有**这次请求要的字节 —— 回放式落地必须 fail-closed。

    ⚠️ 刻意**不继承** `CryptoBudgetError`：`加密日更.classify_source_error` 只把
    `CryptoBudgetError` 归成 "defer"（本轮没跑、下轮续），其余一律 "fail"。
    缺原始层是**真失败**（要先补 `--raw-only`），不许伪装成"下轮自己会好"。
    """


#: 回放时允许的「本次请求窗口」与「原始层里那份请求窗口」的偏差上限（1 天）。
#: 为什么需要容差：`land_recent_stats` 的窗口两端都由 `_utcnow()` 现算，`--raw-only` 与
#: `--from-raw` 落在同一 UTC 日但**秒不同** ⇒ endTime 必然有毫秒级差异。
#: 为什么 1 天够（且不能再放宽）：真正的错配是「逐日请求单元」vs「宽段单元」
#: （阈 = `加密日更.RAW_PER_DAY_MAX_DAYS` = 5 天，见 `raw_day_runs`），那种偏差 ≥ 5 天，
#: 1 天容差抓得住；放到 5 天以上就会把那种错配一起吞掉（= 回放出半截数据还报成功）。
REPLAY_WINDOW_TOL_MS = 86_400_000

#: 回放找文件时向**更早的日目录**回溯多少天（宽段落在段起点目录，见 `raw_day_runs`）。
#: 超出这个范围的宽段不会被找到 ⇒ 报"缺原始层"（宁可报缺，不许错配）。
REPLAY_LOOKBACK_DAYS = 400

#: 回放找文件时向**更晚的日目录**前瞻多少天（2026-11-18 加，DEF-20261118-06 现场）。
#:
#: 🔴 为什么必须前瞻（实测）：日目录取的是**请求起点日**（`_raw_day_of`），而落层日
#:    **不一定等于**请求起点日 —— 典型是"补跑宽段请求"：数据日 10-13、窗口
#:    10-13 00:00~10-18 23:59、**实际落层发生在 10-18**（实测
#:    `原始层.read_meta("crypto","2026-10-13","1000PEPEUSDT.funding")` 的
#:    `landed_at = 2026-10-18T21:21:25+0800`）。候选目录原来只到 `max(请求起点日, until)`，
#:    而 `until` 是**要回放的数据日上界**（不是落层日）⇒ 10-18 那份**永远扫不到**，
#:    `_match` 退到 10-12 那份（`ts_last 2026-10-12 16:00`）⇒ 报「分片已用完」= 假缺数据。
#:    实测后果：2026-10 有 **470 个 (标的,日)** 被这么误判（10-06/10-13/10-18/10-19/10-20）。
#:
#: 为什么是 30 天：这批实测的落层滞后是 **0~5 天**（10-13 的数据 10-18 才落）。给 30 天
#:    既覆盖"补跑落后几天"的常态，又不至于把候选集炸大（日目录 × 3 形态 × 一次 listdir；
#:    `_files_of` 还有 `.meta` 预筛，解压量不变）。**更长的滞后属异常** ⇒ 应当报
#:    「缺原始层」而不是被这里静默吞掉 —— 所以有上限，且 `_match` 的三道筛**一个字没改**
#:    （"答不了的分片"放宽后仍然答不了）。
#:
#: 🔴 **这是 opt-in 能力，缺省关闭**（2026-11-18 23:1x lead 裁定）：`RawReplayClient(forward_days=0)`
#:    是缺省值 ⇒ 不传的调用方（`加密日更.py` 等）扫描语义**一字不变**；只有明确需要
#:    "往前找落层日"的调用方（`加密事实层.py --from-raw` 回放）才显式传
#:    `forward_days=REPLAY_FORWARD_DAYS`。理由：共享层的缺省值就是别人的语义，
#:    "缺省也变宽"曾把 `加密日更.py` 自检「回放切段③」那条能变红的负例弄红 —— 那是判据失效，
#:    不是实现细节。
REPLAY_FORWARD_DAYS = 30


def _count_items(obj) -> int:
    """一份响应里有几条记录（非数组 ⇒ 1；空 ⇒ 0）。"""
    if isinstance(obj, list):
        return len(obj)
    return 1 if obj else 0


def _item_ts(x):
    """一条记录的时间戳（毫秒）；认不出 ⇒ None。

    交易所三类载荷都在这里：K 线/OKX = 数组（首元素是毫秒），资金费 = `fundingTime`，
    持仓量/多空比/主动买卖 = `timestamp`。认不出就返回 None（**不猜**）。
    """
    if isinstance(x, (list, tuple)):
        v = x[0] if x else None
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if isinstance(x, dict):
        for k in ("openTime", "fundingTime", "timestamp", "ts"):
            v = x.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return int(v)
    return None


def _ts_ends(obj):
    """(首条时间戳, 末条时间戳)；空/认不出 ⇒ (None, None)。方向就由这两个数决定。"""
    if not isinstance(obj, list) or not obj:
        return None, None
    return _item_ts(obj[0]), _item_ts(obj[-1])


def _as_int(v):
    """宽松 int（窗口参数可能是 str/None/float）；认不出 ⇒ None（**不抛**）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class _Page:
    """原始层里的**一个分片** = 一次 HTTP 响应的原样字节（解析后）。

    `cover_end`（毫秒，可空）= 这份文件**真正能作答到哪一刻**的上界（见
    `landed_day_ms` 与 `DEF-20261024-03`）：落层时刻早于该分片请求窗口的收线时刻时，
    窗口尾部那段字节**物理上不可能在里面**（请求发出时数据还不存在）⇒ 这里把它截掉，
    让"选页"与"覆盖判定"都按**真实可答区间**算，而不是按请求参数谎报的区间。
    `None` = `.meta.landed_at` 缺失/解析不出 ⇒ **不做截断判定**（行为与改动前逐位相同）。

    `src_dir`（2026-11-01，`DEF-20261029-03`）= 这份分片**落在哪个日目录**（`YYYY-MM-DD`）。
    为什么必须记：`unit_windows` 现在要把被丢掉的分片**点名**（ident / 目录 / 原因），
    而"目录"这个信息在 `_Page` 之外 —— 原来只能报 ident，无法区分"同一天的两个分片"与
    "两天的各一个分片"，点名就退化成一个数字。
    """

    __slots__ = ("params", "obj", "n", "ts_first", "ts_last", "cover_end", "src_dir")

    def __init__(self, params, obj, cover_end=None, src_dir=None):
        self.params = dict(params or {})
        self.obj = obj
        self.n = _count_items(obj)
        self.ts_first, self.ts_last = _ts_ends(obj)
        self.cover_end = cover_end
        self.src_dir = src_dir

    def __repr__(self) -> str:                                  # pragma: no cover
        return (f"<Page n={self.n} params={self.params} "
                f"ts={self.ts_first}~{self.ts_last} cover_end={self.cover_end}>")


def landed_at_ms(meta: dict | None) -> int | None:
    r"""`.meta.landed_at` → **落层那一刻的精确毫秒**（UTC epoch ms）；解析不出 ⇒ `None`。

    🔴 为什么必须有（`DEF-20261029-04`，2026-11-01）：`cover_end` 原来取 `landed_day_ms`
    = "落层日 **00:00**"（**向下取整到日**），而 `unit_windows` 的判定是 `e <= s ⇒ 丢`。
    实测（`raw\crypto\2026-10-21\0GUSDT.taker_ratio.gz.meta`）：
        请求窗口 `10-21 00:00 ~ 10-21 23:59:59`（**整天**，不是 08:00 起）、
        `landed_at = 10-21T19:08:58+0800`（= 10-21 11:08Z，就在**同一 UTC 日**）
        ⇒ `cover_end` 取整成 `10-21 00:00` == `startTime` ⇒ `e <= s` ⇒ **整条分片被静默丢**。
    实测规模：`taker_ratio` 10-21 **524/525** 份、10-22 **524/524**、10-23 **521/524** 全被丢
    （三天的整天都被丢，只靠 10-29 补进来的 vision CSV 分片掩盖住，所以 C12a 看起来还有数）。

    ⚠️ **两个时钟，别混用**（本函数 = 精确；`landed_day_ms` = 日粒度）：
      · **回放/切窗**（`unit_windows`、`_Page.cover_end`）用**精确**毫秒 —— 它回答
        "这份字节最远能答到哪一刻"；
      · **计划侧"这一整天能不能重建"**（`加密事实层._cover_window`）继续用**日粒度**
        （落层日的前一日才算"整天可答"，见那边的尾裁注释）—— 一份 11 小时的半截分片
        不能声称"这一天可从原始层重建"。
    两者不是同一个问题，所以不合并。
    """
    s = str((meta or {}).get("landed_at") or "")
    if not s:
        return None
    try:
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None                       # 无时区/异形 ⇒ 不猜（退回改动前行为）
    try:
        return int(dt.timestamp() * 1000)
    except (OverflowError, OSError):      # pragma: no cover
        return None


def landed_day_ms(meta: dict | None) -> int | None:
    """`.meta.landed_at` → **落层那一刻所在 UTC 日**的 00:00 毫秒；解析不出 ⇒ `None`。

    🔴 为什么需要（`DEF-20261024-03`，2026-10-25）：加密 1m 的**当日**落层只能拿到
    「00:00 → 落层时刻」那一截（源侧物理上没有未来），而 `.meta.cover` 是按**载荷字节**
    推的、粒度只到**日** ⇒ 一份 181 根的 `2026-10-24` 文件照样声称 `cover={10-24..10-24}`
    、`partial=false`，于是下一轮判"已覆盖"再也不重取，**当天尾部永久缺失**。
    实测（生产库，2026-10-25）：`D:\\A-data\\raw\\crypto\\2026-10-24\\BTCUSDT.klines.1m.gz`
    = **181 根**、`landed_at=2026-10-24T11:00:08+0800`（= 03:00 UTC，就在 10-24 当天）。

    判据只用**元数据**、不读字节，所以它**同时**能识别历史遗留（那些文件写的时候还没有
    任何 `partial` 标记）—— 这是本条能自愈存量、而不用数据迁移的关键：
    **`landed_at` 的 UTC 日 ≤ 该分片声称覆盖的最后一日 ⇒ 那一天必然不全**。

    ⚠️ 刻意**不猜**：`landed_at` 缺失、或没有时区（老手写文件）⇒ 返回 `None`（不截断）。
    ⚠️ 解析走 `landed_at_ms`（**一处实现**，防两个时钟漂移）；本函数只多做一步"向下取整到日"。
    """
    ms = landed_at_ms(meta)
    if ms is None:
        return None
    d = datetime.fromtimestamp(ms / 1000, timezone.utc).date()
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


class _RawStore:
    """原始层读接口（默认 = 真实文件；自检可注入内存实现，**不碰 D 盘**）。"""

    def __init__(self, domain: str):
        self.domain = str(domain)

    def days(self) -> list:
        """该域**全部日目录名**（升序）。一次 scandir，供回放定位用。"""
        import 原始层 as R
        root = R.RAW_ROOT / self.domain
        if not root.exists():
            return []
        return sorted(p.name for p in root.iterdir() if p.is_dir() and p.name != "_index")

    def has(self, day: str, ident: str) -> bool:
        import 原始层 as R
        return R.has(self.domain, day, ident)

    #: 🔴 2026-10-29（**实测性能根因之一**）：`has()` 每次一个 `path.exists()`。
    #:    `_files_of` 对每个 ident 扫 `_candidate_days`（可达数百天）× `_alts`（3 种形态）
    #:    ⇒ 上千次系统调用/只标的。`os.listdir` 一次拿整目录（~1ms）⇒ 再叠一层进程内缓存。
    _listing_cache: dict = {}

    def listing(self, day: str) -> set:
        """该日目录下的**全部基名**（已去 `.gz`/`.meta`）—— 一次 `os.listdir` + 进程内缓存。"""
        key = (self.domain, str(day))
        hit = self._listing_cache.get(key)
        if hit is not None:
            return hit
        import 原始层 as R
        d = R.RAW_ROOT / self.domain / str(day)
        out: set = set()
        try:
            for name in d.iterdir():
                nm = name.name
                if nm.endswith(".meta"):
                    continue
                if nm.endswith(".gz"):
                    nm = nm[:-3]
                out.add(nm)
        except (FileNotFoundError, NotADirectoryError, OSError):
            out = set()
        self._listing_cache[key] = out
        return out

    def read(self, day: str, ident: str):
        import 原始层 as R
        return R.read(self.domain, day, ident)

    def meta(self, day: str, ident: str) -> dict:
        import 原始层 as R
        return R.read_meta(self.domain, day, ident)


class RawReplayClient:
    """**从原始层回放**的取数客户端：与 `HttpClient` 同签名、同返回，**不打网络**。

    用法（落地层零改动）：把 `http = CS.HttpClient(...)` 换成
    `http = CS.RawReplayClient(domain="crypto")`，其余代码一行不动。

    口径与 fail-closed 边界（缺一条都可能"静默少数据"，那比不落地更坏）：
      ① 该 (域, 标识) 在原始层里**一份都没有** ⇒ `RawMissingError`；
      ② `.meta.partial`（上一次分页半途失败）⇒ `RawMissingError`（那几页字节本来就不全）；
      ③ 本次请求窗口与原始层里那份的**请求窗口**差 > `REPLAY_WINDOW_TOL_MS` ⇒
         `RawMissingError` —— 典型成因：`--raw-only` 与 `--from-raw` 用了**不同的窗口切分**
         （逐日单元 vs 宽段单元），此时回放只能给出半截数据，必须报缺而不是照写；
      ④ 分片走完但调用方还要下一页（= 本次窗口还没到头）⇒ `RawMissingError`（那份是截断的）。

    ⚠️ **不落原始层、不写库、不联网**：`raw_written/raw_files/raw_failed` 恒 0，
    只为兼容 `加密日更.py` 里读这几个字段的 summary 代码而保留。
    """

    def __init__(self, *, domain: str = "crypto", store=None, log=None,
                 lookback_days: int = REPLAY_LOOKBACK_DAYS, budget_s: float = 0.0,
                 forward_days: int = 0):
        self.domain = str(domain)
        #: 每数据集墙钟预算（秒）；`<=0` ⇒ 无预算（`left()` 恒 `inf`，自检/基准用旧行为）。
        self.budget_s = float(budget_s or 0.0)
        self._deadline: float | None = None
        self.raw_key = ""                      # 由 `_raw_scope` 按当前标的/数据集设置
        self.calls = 0                         # 供调用方统计"回放了几次请求"
        self.served = 0                        # 真正吐出的分片数
        self.raw_written = 0
        self.raw_files = 0
        self.raw_failed = 0
        self.proxy = "raw"                     # summary 里显示"代理 = raw"（一眼看出没联网）
        self.missing: list[dict] = []           # 显式点名（ident / 请求窗口 / 原因）
        #: 回放用了**半截**原始层的次数（`DEF-20261024-03`：可数可查，不许静默）
        self.half_served = 0
        #: 切窗账本（`DEF-20261029-03`/`-04`）：被丢的分片与被截短的窗口，**可数可点名**。
        #: 三条 `continue` 原来是静默通道；现在每条都进这两份清单（见 `window_report`）。
        self._win_drops: list[dict] = []
        self._win_truncs: list[dict] = []
        self._win_drop_seen: set = set()
        self._win_kept = 0
        self._store = store if store is not None else _RawStore(self.domain)
        self._log = log
        self._lookback = max(0, int(lookback_days))
        #: 向**更晚**日目录前瞻的天数（落层日可能晚于请求起点日，见 `REPLAY_FORWARD_DAYS`）。
        #: 🔴 **缺省 0 = 不放宽**（2026-11-18 23:1x 按 lead 裁定改）：这是共享层，
        #: 「缺省也往前扫」会**静默改掉**所有调用方的扫描语义（实测把 `加密日更.py`
        #: 自检「回放切段③」那条能变红的负例弄红了）⇒ 只想"按数据日截断"的调用方
        #: （日更）拿到的行为必须一字不变；需要广搜的调用方**显式**传 `REPLAY_FORWARD_DAYS`。
        self._forward = max(0, int(forward_days))
        self._days: list | None = None          # 全部日目录名（惰性缓存）
        self._pages: dict = {}                  # (day, ident) → [_Page] | None（不存在）
        self._files: dict = {}                  # ident → (已扫到的请求起点日, [_Page])
        #: 🔴 2026-10-29（生产就绪轮，**内存红线实测事故**）：这两份缓存**只增不减** ——
        #:    一整天 527 只 × 1m 1440 根 = 76 万条 JSON 全留在 `_Page.obj` 里，
        #:    实测单进程 **WS 19.3 GB / 系统占用 98.4%**（红线 85%），被内存守卫抓停。
        #:    缓存本意只是"同一次调用里别重复扫盘" ⇒ 按 ident 处理完就该放掉。
        #:    调用方（`加密事实层._raw_group`）在每个 ident 结束后调 `forget(ident)`。
        self._cache_hits = 0
        self._cache_forget = 0
        # `_raw_scope`（取数函数内部的作用域）会读写这个字段 ⇒ 必须存在：
        # 它退出时执行 `http._raw_partial = prev`，少了就抛 AttributeError。
        # ⚠️ 回放**不写**原始层 ⇒ **不定义** `_raw_flush`（`_raw_scope` 已改成按需 `getattr`）——
        #    门禁「跨域写登记」D3 棘轮：同一职责（raw_scope 落盘骨架）只许一份实现。
        self._raw_partial = False

    # -- 与 HttpClient 同形的小接口（落地层的预算闸/日志会用到）------------------------
    def forget(self, ident: str | None = None) -> None:
        """丢掉某个 ident（或全部）的回放缓存 —— **处理完一个标的就调**，防内存无界增长。

        为什么必须有（2026-10-29 实测，内存红线事故）：
          `_pages` 缓存 `_Page.obj`（= 解析后的完整 JSON 载荷）。1m 档单天 527 只 × 1440 根
          = 76 万条 12 列数组，**全留在内存里** ⇒ 单进程 WS **19.3 GB**、
          系统占用 **98.4%**（红线 85%）⇒ 被 `内存守卫` 抓停、重做中断。
          缓存本来只为"同一次取数里别重复扫盘"，跨标的共享没有收益（ident 互不相同）。
          ⇒ 每个 ident 处理完就 `forget(ident)`；`None` = 全清（换数据集时用）。
        """
        if ident is None:
            self._pages.clear()
            self._files.clear()
        else:
            self._files.pop(ident, None)
            for k in [k for k in self._pages if k[1] == ident]:
                self._pages.pop(k, None)
        self._cache_forget += 1

    def left(self) -> float:
        r"""本窗口还剩多少秒；**没设预算时返回 `inf`**（`_budget_gate` 永不停手）。

        🔴 **2026-10-19 加（两阶段的实测教训，别改回 `inf`）**：`--from-raw` 刚接进
        「加密机械」时（`日更机械.py` c1b）用的是恒 `inf` ⇒ 主循环**没有停手点** ——
        实测 528 只 × 2 档 × 3 天的回放**跑到 480s 步超时被杀（rc=124）**。
        真正的成本不在回放（实测 **314 请求/s**，3ms/单元），而在**每单元的 DuckLake 提交**
        （实测 ~2.4s/单元：INSERT + `verify_rows` 写后读回；543 单元实测探针见
        `工作区\加密两阶段_20261019\_logs\`）。⇒ 没有墙钟预算时，c1b 每小时必然被掐死，
        而"被掐死"在台账上只留一条 rc=124、**看不到它做完了多少**。
        语义与网络侧**完全一致**（`HttpClient.new_budget_window`）：窗口耗尽 ⇒
        该项记「**未跑·下轮续**」（`CryptoBudgetError` ⇒ `defer` ⇒ `pending`），不是失败。
        """
        if self._deadline is None:
            return float("inf")
        return max(0.0, self._deadline - time.monotonic())

    def new_budget_window(self, label: str = "") -> float:
        """重置墙钟预算窗口（与 `HttpClient` 同语义：**每数据集一个窗口**，谁也别想独占）。"""
        if not self.budget_s or self.budget_s <= 0:
            self._deadline = None
            return float("inf")
        self._deadline = time.monotonic() + float(self.budget_s)
        return float(self.budget_s)

    def stats(self) -> dict:
        """回放读数（进 `--json` 的 summary，人读日志也用它）。"""
        _wr = self.window_report()
        return {"domain": self.domain, "calls": self.calls, "served": self.served,
                "idents": len(self._files), "missing": len(self.missing),
                "half_served": self.half_served,
                # 🔴 2026-11-01（`DEF-20261029-03`/`-04`）：切窗丢/截必须出现在 summary 里。
                #    只加键、不改既有键（`契约冻结清单`「只许加不许改」）。
                "window_dropped": _wr["dropped"], "window_truncated": _wr["truncated"],
                "window_drop_reasons": _wr["reasons"],
                "missing_detail": self.missing[:20]}

    def unit_windows(self, ident: str, params: dict | None = None,
                     *, until: str | None = None) -> list:
        """原始层里该 `ident` **记录过的请求单元窗口** `[(start_ms, end_ms)]`（升序）。

        🔴 为什么要有它（2026-10-20 加，规格书 §3.1）：`--from-raw` 原来"调用方给什么窗口
        就按什么窗口回放"，而原始层里**每个标的的 cover 各不相同**（同一份文件会被后来的
        写入覆盖；粒度也不一致：逐日 / 5 天以上宽段 / 静态站月度 CSV）⇒ 用一个**整年窗口**
        去回放一个只有 100 天 cover 的标的，会被 `_assert_window` **整段 fail-closed 拒掉**，
        已经落好的那 100 天**一行都灌不进去**。
        这个接口把"原始层真记录过的请求窗口"读出来，让落地侧按它们切段（见
        `加密日更.raw_replay_units`）。

        口径：**同一 `endTime` 的各页 = 一次请求单元** —— 宽段请求会翻多页，页间
        `startTime` 逐页递进、`endTime` 恒定 ⇒ 单元窗口 = (最小 startTime, 该 endTime)。
        `partial` 标记的页**不算**（半截文件回放不出完整窗口，宁可报缺）。

        🔴 **2026-10-25 两处收紧（`DEF-20261024-03`）**：
          · `until` = 扫描上界（本次要回放的最后一日）。不传时退回旧口径（只往回看）。
            没有它时"7 天窗口"只看得到第 1 天的日目录 ⇒ 其余 6 天全被判"原始层没覆盖"
            ⇒ 整标 fail-closed（实测 1271 条「覆盖不了本次请求」）。
          · `endTime` 再与 **`cover_end`**（落层日 00:00，见 `landed_day_ms`）取小 ——
            在"该窗口尚未收线时"落层的文件**不可能**含窗口尾部的字节，不许拿它当覆盖依据。

        `params` 只用来定位日目录（取 `startTime` 所在日，与 `_candidate_days` 同语义）——
        调用方传 `{"startTime": <窗口起点的毫秒>}` 即可。

        🔴 **2026-11-01（`DEF-20261029-03` / `-04`）：丢/截都必须记账，不许静默。**
        原来这里三条 `continue` 全都不留痕，后果被实测钉住：
          · **partial**（`meta.partial` / `cover.partial`）—— 一天 200~400 只标的分片被丢，
            而**没有人计数**（`raw_plan` 那边算"可重建"，回放这边不给单元 ⇒ 差额无账，
            正是 C3 那 7,187 个"整天缺失·从未尝试·账本无据"的生产线）；
          · **`e <= s`** —— `cover_end` 取的是落层日 00:00（**向下取整**），凡"请求窗口当天
            00:00 起、当天落层"的分片都被截成 `e == s` ⇒ 整条丢（实测 `taker_ratio`
            10-21 丢 524/525、10-22 丢 524/524、10-23 丢 521/524）。
        ⇒ 现在每条都进 `window_drops`（ident / **分片所在日目录** / 原因 / params 起止 /
        cover_end / landed_at），`window_report()` 汇总可数可点名；`e<=s` 的成因也分开了
        （`cover_end_le_start` = 这份字节真的回答不了这个窗口）。
        另外"窗口被 `cover_end` **截短**"（还答得出一部分，但答不满）单列 `truncated` ——
        它不是丢弃，而是 **needs_refetch**（该日尾部要靠重取补齐），也必须可数。
        """
        # 🔴 2026-10-29（性能）：切窗口**只读 `.meta`**（见 `_meta_pages_of` 的实测依据）。
        #    这条路径原来读整份载荷：1m 档每只标的 60~70 个分片 / 60 万行 / 1.3~1.6 秒，
        #    而真正需要的只是几个时间戳 ⇒ 占整个 `--from-raw` 的 **99.2%**。
        pages = self._windows_files_of(ident, dict(params or {}), until=until)
        grp: dict = {}
        for pg in pages:
            _dir = str(getattr(pg, "src_dir", "") or "")
            if pg.params.get("_partial"):
                self._win_drop(ident, _dir, "partial", pg)
                continue
            try:
                s = int(pg.params.get("startTime"))
                e = int(pg.params.get("endTime"))
            except (TypeError, ValueError):
                self._win_drop(ident, _dir, "bad_params", pg)
                continue
            if not e:
                self._win_drop(ident, _dir, "no_end", pg, s=s)
                continue
            _e_req = e
            if pg.cover_end:
                e = min(e, int(pg.cover_end))
            if e <= s:
                self._win_drop(ident, _dir, "cover_end_le_start", pg, s=s, e=_e_req)
                continue
            if e < _e_req:
                self._win_trunc(ident, _dir, pg, s, e, _e_req)
            grp[e] = min(s, grp.get(e, s))
        self._win_kept += len(grp)
        return sorted((s, e) for e, s in grp.items())

    # -- 切窗账本（2026-11-01，`DEF-20261029-03` / `-04`）----------------------------
    def _win_drop(self, ident: str, src_dir: str, reason: str, pg, *,
                  s=None, e=None) -> None:
        """记一条"分片被丢"（**幂等**：同一 (ident, 目录, 原因, 窗口) 只记一次）。"""
        _s = s if s is not None else _as_int(pg.params.get("startTime"))
        _e = e if e is not None else _as_int(pg.params.get("endTime"))
        key = (ident, src_dir, reason, _s, _e, pg.cover_end)
        if key in self._win_drop_seen:
            return
        self._win_drop_seen.add(key)
        self._win_drops.append({
            "ident": ident, "dir": src_dir, "reason": reason, "s": _s, "e": _e,
            "cover_end": pg.cover_end,
            "startTime": _as_int(pg.params.get("startTime")),
            "endTime": _as_int(pg.params.get("endTime")),
        })

    def _win_trunc(self, ident: str, src_dir: str, pg, s: int, e: int,
                   e_req: int) -> None:
        """记一条"窗口被 `cover_end` 截短"（= **取早了**，该日尾部需重取）。幂等。"""
        key = ("trunc", ident, src_dir, s, e_req, int(pg.cover_end or 0))
        if key in self._win_drop_seen:
            return
        self._win_drop_seen.add(key)
        self._win_truncs.append({
            "ident": ident, "dir": src_dir, "reason": "truncated",
            "s": s, "e": e, "e_req": e_req, "cover_end": pg.cover_end,
            "landed_at": None,
        })

    def window_report(self, *, reset: bool = False) -> dict:
        r"""切窗账本汇总：**丢了多少、为什么、哪几份**（`DEF-20261029-03`/`-04` 验收②）。

        返回 `{checked, kept, dropped, truncated, reasons, samples, truncated_samples, idents}`：
          · `dropped`   = 被丢掉的分片总数（每条都点名，不再是静默通道）；
          · `truncated` = 还答得出一部分但答不满的分片数（= **needs_refetch**，该日尾部要重取）；
          · `reasons`   = `{原因: 计数}`（`partial` / `cover_end_le_start` / `no_end` / `bad_params`）；
          · `samples`   = 每个原因最多 5 条点名（ident / 目录 / 窗口 / cover_end / landed_at）。
        `reset=True` ⇒ 读完清零（一次运行收尾时用，避免跨轮累计）。
        """
        by: dict = {}
        for d in self._win_drops:
            by[d["reason"]] = by.get(d["reason"], 0) + 1
        samples: dict = {}
        for d in self._win_drops:
            bucket = samples.setdefault(d["reason"], [])
            if len(bucket) < 5:
                bucket.append(dict(d))
        out = {
            "kept": self._win_kept,
            "dropped": len(self._win_drops),
            "truncated": len(self._win_truncs),
            "reasons": by,
            "samples": samples,
            "truncated_samples": [dict(d) for d in self._win_truncs[:5]],
            "idents": len({d["ident"] for d in self._win_drops}),
        }
        if reset:
            self._win_drops = []
            self._win_truncs = []
            self._win_drop_seen = set()
            self._win_kept = 0
        return out

    # -- 定位 ------------------------------------------------------------------------
    def _all_days(self) -> list:
        if self._days is None:
            self._days = list(self._store.days())
        return self._days

    def _candidate_days(self, params: dict, until: str | None = None) -> list:
        """候选日目录（**升序**）：`[请求起点日 − lookback_days, max(请求起点日, until)]`。

        🔴 为什么不能只看"请求起点日"（`_raw_day_of`）：宽段（`raw_day_runs` 对 > 5 天的段
        只发**一次**请求）把字节落在**段起点**目录，而 `.meta.cover` 覆盖到段尾 ——
        从段中间那天去要数据，文件在更早的目录里。§3 的 fail-closed 兜住"找不到"，
        这里只负责"尽量找到"。

        🔴 **`until`（2026-10-25 加，`DEF-20261024-03` 验收③）**：候选集原来**只往回看**
        （`lo <= d <= want`）⇒ `raw_replay_units` 用"7 天窗口的**第一天**"去问
        `unit_windows` 时，第 2 天及以后的日目录**根本没被扫到** ⇒ 那些天全被判成
        "原始层没有覆盖它的窗口"，再被整段下发给回放 ⇒ `_assert_window` 撞上"逐日分片"
        与"宽段请求"错配 ⇒ 日志刷 **1271 条**「覆盖不了本次请求」、整标 fail-closed
        （实测 run `20261023-230259-33136-加密日更`：rc=1、3112s、522 只 1m **一行没入库**）。
        给一个显式上界后，"扫描范围"与"本次要回放的日期范围"一致，逐日分片能被逐日认领。

        🔴 **前瞻 `forward_days`（2026-11-18 加，DEF-20261118-06）**：日目录 = **请求起点日**
        由 `_raw_day_of(params)` 定，而**落层日可以晚于它**（补跑的宽段请求：数据日 10-13、
        落层 10-18）。上界原来只到 `max(want, until)`（`until` = 要回放的数据日上界，
        **不是落层日**）⇒ 10-18 目录永远扫不到 ⇒ `_match` 退到 10-12 那份 ⇒ 假「分片已用完」。
        现在上界再 +`self._forward` 天（缺省 `REPLAY_FORWARD_DAYS`=30）。
        ⚠️ **只放宽候选目录范围**：`_match` 的三道筛（有效窗口覆盖 / 完整优先 / 精确+游标）
        一字未动 —— 分片真不含该窗口、或真截断，放宽后**仍然答不了**。
        """
        days = self._all_days()
        if not days:
            return []
        want = _raw_day_of(params)
        if not want:                       # 请求里没有时间参数（exchangeInfo 快照）
            return list(days)
        try:
            import datetime as _dt
            lo = (_dt.date.fromisoformat(want)
                  - _dt.timedelta(days=self._lookback)).isoformat()
            hi = self._hi_of(want, until)
        except ValueError:
            return list(days)
        return [d for d in days if lo <= d <= hi] or list(days)

    def _hi_of(self, want: str, until: str | None = None) -> str:
        """候选日目录的**上界**：`max(请求起点日, until) + forward_days`。

        抽成一处是必须的 —— `_candidate_days()`（实际扫哪些目录）与 `_req_range()`
        （`_files_of` 的**缓存键**）必须**同一个口径**；两处各算一次就会退化成
        "缓存说扫过了、实际没扫"（正是本文件上面那些 2026-10-24/25 事故的形态）。
        """
        import datetime as _dt
        base = want if not until else max(want, str(until))
        if not self._forward:
            return base
        return (_dt.date.fromisoformat(base)
                + _dt.timedelta(days=self._forward)).isoformat()

    def _req_range(self, params: dict, until: str | None = None) -> tuple:
        """本次请求**需要扫到**的日目录区间 `(lo, hi)`；认不出时间参数 ⇒ 全量。"""
        want = _raw_day_of(params)
        if not want:
            return ("", "9999-12-31")
        try:
            import datetime as _dt
            lo = (_dt.date.fromisoformat(want)
                  - _dt.timedelta(days=self._lookback)).isoformat()
            hi = self._hi_of(want, until)
        except ValueError:
            return ("", "9999-12-31")
        return (lo, hi)

    #: 归档静态站（vision）落的分片**另一种 ident 形态**：`<SYM>.klines.<IV>.csv`（月度）/
    #: `<SYM>.klines.<IV>.d.csv`（日度）。与 API 那份 `<SYM>.klines.<IV>`（JSON）**并存**。
    #: 🔴 2026-10-29（生产就绪轮，B 方案）：**只是"认得"不够，还要"读得懂"** ——
    #:   静态站是"取数不占 API weight"的唯一通道，也是**只有它才有**的标的（退市/API 取不到）
    #:   的唯一来源。事实层若不认这两形态，那些 (标的×档×日) 就永远进不了库。
    IDENT_ALTS = (".d.csv", ".csv")

    def _alts(self, ident: str) -> list:
        """该 ident 的**候选分片名**（JSON 优先 —— 它带完整 params，回放窗口信息最全）。"""
        out = [ident]
        for suf in self.IDENT_ALTS:
            out.append(ident + suf)
        return out

    @staticmethod
    def _csv_pages(payload: bytes, *, span_ms: int | None = None,
                   src_dir: str | None = None) -> list:
        r"""把 vision 的 CSV 分片解析成 **与 API JSON 同构**的一页（12 列字符串数组）。

        vision 的 CSV 就是 Binance 官方 CSV：12 列、与 API 数组**同序同义**
        （`open_time,open,high,low,close,volume,close_time,quote_volume,count,
          taker_buy_volume,taker_buy_quote_volume,ignore`），
        老文件**无表头**、新文件**有表头** ⇒ 两种都要认（按首行是否数字判断）。
        复数列一律保留字符串：下游 `parse_binance_klines` 才做类型转换（与 API 同一条路）。
        """
        try:
            text = payload.decode("utf-8", errors="replace")
        except Exception:                                     # noqa: BLE001
            return []
        rows: list = []
        for ln in text.splitlines():
            ln = ln.strip().rstrip(",")
            if not ln:
                continue
            parts = ln.split(",")
            if len(parts) < 12:
                continue
            if not parts[0].lstrip("-").isdigit():            # 表头（open_time/…）⇒ 跳
                continue
            rows.append(parts[:12])
        if not rows:
            return []
        try:
            s_ms = int(rows[0][0])
            e_ms = int(rows[-1][6]) + 1 if str(rows[-1][6]).isdigit() else (
                int(rows[-1][0]) + int(span_ms or 60_000))
        except (TypeError, ValueError):
            s_ms = e_ms = None
        prm = {}
        if s_ms is not None and e_ms is not None:
            prm = {"startTime": s_ms, "endTime": e_ms, "limit": len(rows),
                   "source": "vision-csv"}
        return [_Page(prm, rows, cover_end=None, src_dir=src_dir)]

    def _meta_pages_of(self, day: str, ident: str) -> list:
        """**只读 `.meta`** 的轻量分片列表 —— 供"只要窗口信息"的调用方用（不解压载荷）。

        🔴 2026-10-29（**实测性能根因主项**）：切窗口只需要每个分片的 `params`（窗口起止）
        与 `cover_end`（落层日），但原实现走 `_files_of → _pages_of`，那是**解压 gzip +
        把整份载荷解析成行**。实测（1m 档，单日窄请求）：

            每只标的命中 **60~70 个分片**、解析 **60 万行**、耗时 **1,300~1,600 ms**，
            而"只查目录、不读载荷"只要 **0.1 ms**（同一批候选日 57 天）

        ⇒ `raw_replay_units` 占整个 `--from-raw` 的 **99.2%**（92 MB 跑 90 分钟的原因）。
        这里只读 `.meta`：`chunks[*].params` 给窗口、`landed_at` 给 `cover_end`；
        vision 的 CSV 档（`params` 是日期串）按"整日"换算毫秒（与 `_csv_pages` 同口径）。

        ⚠️ 返回的 `_Page.obj` 是 `None`、`n=0` —— **只用于选窗口，不能取数**。
        """
        key = ("meta", day, ident)
        hit = self._pages.get(key)
        if hit is not None:
            return hit
        try:
            meta = self._store.meta(day, ident) or {}
        except Exception:                                        # noqa: BLE001
            self._pages[key] = []
            return []
        if not meta:
            self._pages[key] = []
            return []
        _ce = landed_at_ms(meta)
        if _ce is None:
            _ce = landed_day_ms(meta)     # 老文件没有 landed_at ⇒ 退回日粒度（行为不变）
        chunks = list(meta.get("chunks") or [])
        if not chunks:
            chunks = [{"params": meta.get("params") or {}}]
        # 🔴 2026-11-01（`DEF-20261029-03`）：**源侧明示 partial 的分片在这里就要打标**。
        #    原来只有 `_pages_of` 从 `meta.partial` 注入 `_partial`，而本函数（`unit_windows`
        #    专用，**不解析载荷**）从不注入 ⇒ 2026-10-29 把 `unit_windows` 改成走本函数后，
        #    partial 分片**不再被丢、反而被当成可回放窗口**（静默通道换了个方向：从"少认"
        #    变成"多认"）。两个来源都认：顶层 `partial` 与 `cover.partial`（后者是分页半途
        #    失败时写的，正本 `原始层._raw_flush`）。
        _part = bool(meta.get("partial")) or bool((meta.get("cover") or {}).get("partial"))
        out: list = []
        for ch in chunks:
            p = dict((ch or {}).get("params") or {})
            if not p or p.get("_partial"):
                continue
            if "startTime" not in p:
                a, b = str(p.get("start") or "")[:10], str(p.get("end") or "")[:10]
                if not a or not b or b < a:
                    continue
                try:
                    import datetime as _dtm
                    s0 = _dtm.datetime.fromisoformat(a).replace(tzinfo=_dtm.timezone.utc)
                    e0 = _dtm.datetime.fromisoformat(b).replace(tzinfo=_dtm.timezone.utc)
                except ValueError:
                    continue
                p = {"startTime": int(s0.timestamp() * 1000),
                     "endTime": int((e0 + _dtm.timedelta(days=1)).timestamp() * 1000) - 1,
                     "limit": 0, "source": "vision-meta"}
            if _part:                     # 放在窗口换算**之后**：换形态不许把 partial 丢掉
                p["_partial"] = True
            out.append(_Page(params=p, obj=None, cover_end=_ce, src_dir=day))
        self._pages[key] = out
        return out

    def _pages_of(self, day: str, ident: str) -> list:
        """读一份原始层文件 → 分片列表（`[]` = 文件不在/读不回）。结果缓存。"""
        key = (day, ident)
        if key in self._pages:
            return self._pages[key] or []
        out: list = []
        try:
            meta = self._store.meta(day, ident) or {}
            payload = self._store.read(day, ident)
        except Exception as e:                                  # noqa: BLE001
            self._note(f"⚠️ 原始层读失败（{day}/{ident}）：{type(e).__name__}: {e}")
            meta, payload = {}, None
        if payload:
            # 🔴 CSV 分片（vision 静态站）走**独立解析**：它的字节不是 JSON，
            #    按 JSON 解析只会静默得到空分片 ⇒ 那些 (标的×档×日) 永远"缺原始层"。
            if ident.endswith(".csv"):
                out = self._csv_pages(payload, src_dir=day)
                self._pages[key] = out or None
                return out
            # 落层那一刻的**精确毫秒**（`None` = 不判截断）—— 同一份文件的**所有分片**共用它。
            # 🔴 2026-11-01（`DEF-20261029-04`）：**日粒度 → 精确毫秒**。原来取 `landed_day_ms`
            #    （落层日 00:00），对"请求窗口从当天 00:00 开始、当天落层"的分片会把 `e` 截到
            #    == `s` ⇒ 整条判空；`unit_windows` 因此丢掉整个窗口（实测 taker_ratio 三天
            #    524/524/521 份），而回放侧 `_eff_win` 也把它当成"答不了"。换成精确毫秒后，
            #    它如实表达"这份字节能答到落层那一刻"（半截就是半截 —— 由
            #    `half_served` 计数，不再伪装成"整条不可用"）。
            _ce = landed_at_ms(meta)
            if _ce is None:
                _ce = landed_day_ms(meta)
            chunks = list(meta.get("chunks") or [])
            nch = int(meta.get("chunks_n") or len(chunks) or 1)
            parts: list = []
            if nch > 1:
                try:
                    doc = json.loads(payload.decode("utf-8"))
                    parts = list(doc) if isinstance(doc, list) else [doc]
                except Exception:                               # noqa: BLE001
                    parts = []
                if len(parts) != nch:
                    self._note(f"⚠️ 原始层 {day}/{ident} 分片数不符（meta={nch}，载荷={len(parts)}）"
                               f" —— 按载荷为准")
            else:
                try:
                    parts = [json.loads(payload.decode("utf-8"))]
                except Exception:                               # noqa: BLE001
                    parts = []
            for i, obj in enumerate(parts):
                prm = (chunks[i].get("params") if i < len(chunks) and isinstance(chunks[i], dict)
                       else None) or meta.get("params") or {}
                out.append(_Page(prm, obj, cover_end=_ce, src_dir=day))
            if meta.get("partial"):
                # 标了 partial ⇒ 这份字节**本来就不全**（上次分页半途失败）。
                # 不在这里抛：让 get_json 在真正要它的时候 fail-closed 并带上原因
                # （否则"整轮一次都没用到它"也会报错，噪声大且误导）。
                for pg in out:
                    pg.params.setdefault("_partial", True)
        self._pages[key] = out or None
        return out

    def _windows_files_of(self, ident: str, params: dict, until: str | None = None) -> list:
        """同 `_files_of`，但**每个分片只读 `.meta`**（不解压载荷）—— 专供 `unit_windows`。

        与 `_files_of` 的区别只有一处：命中文件后调 `_meta_pages_of` 而不是 `_pages_of`。
        目录扫描与形态选择完全一致（`listing()` + `_alts()`），所以**选中的文件集合相同**，
        只是不把 60 万行解析出来。实测 1m 档：1,300~1,600 ms → **个位数 ms**。
        """
        lo, hi = self._req_range(params, until)
        hit = self._files.get(("meta", ident))
        if hit is not None and hit[0] <= lo and hit[1] >= hi:
            return hit[2]
        got: list = []
        _lst = getattr(self._store, "listing", None)
        for day in self._candidate_days(params, until):
            names = _lst(day) if _lst is not None else None
            for alt in self._alts(ident):
                if names is not None:
                    if alt not in names:
                        continue
                elif not self._store.has(day, alt):
                    continue
                got.extend(self._meta_pages_of(day, alt))
        self._files[("meta", ident)] = (lo, hi, got)
        return got

    def _files_of(self, ident: str, params: dict, until: str | None = None) -> list:
        """该 ident 在候选日目录里的**全部**分片（按日目录升序、页序原样）。

        缓存按 `(需要的日目录下界, 上界)` 记 —— 命中条件是"**缓存扫过的范围 ⊇ 本次需要的范围**"。
        候选集随请求起点日**单调增长**（起点往前 `lookback_days` 天），所以起点不变/变早时
        直接用缓存；变晚、或 `until` 变大时重扫。

        ⚠️ 不这样做就会出这类错：同一 (标的×周期) 先跑 10-15、再跑 10-01 ⇒ 缓存里
        没有 10-01 那份文件 ⇒ 变成"缺原始层"的假失败。
        🔴 2026-10-25：缓存键**加上了上界** —— 只按"起点日"记的话，`raw_replay_units`
        先用**更窄**的上界扫过一次，后面按宽上界要页时会**命中旧缓存直接返回**，
        于是"后半段日目录永远看不见"（`DEF-20261024-03` 验收③ 的根因之一）。
        """
        lo, hi = self._req_range(params, until)
        hit = self._files.get(ident)
        if hit is not None and hit[0] <= lo and hit[1] >= hi:
            return hit[2]
        # 🔴 2026-10-29（**实测性能根因的最终修法**）：**先按 `.meta` 预筛，只解压与本窗口有交集的分片**。
        #    实测（1m 单日窄请求）：候选 57 天、命中 **60~70 个分片**、全解压 = 解析 **60 万行 /
        #    1,300~1,600 ms**，而 `_match` 最终**只用一个**。读 `.meta` 几百字节 ⇒ 预筛几乎免费。
        #    ⚠️ 预筛判据必须**保守**（有交集即留）：用 `_match` 纬0 的「完全罩住」口径会连
        #      当天那份 `.d.csv` 一起筛掉（它的 endTime = 次日00:00 减 1ms，请求窗口 = 次日00:00，
        #      差 1ms）⇒ **整天落盘 0 行**（实测）。精确判定仍归 `_match`。
        win = self._win_of(params)
        tol = REPLAY_WINDOW_TOL_MS
        got: list = []
        _lst = getattr(self._store, "listing", None)
        for day in self._candidate_days(params, until):
            # 同一 (标的×档) 可能有**两种归档形态**（API JSON / vision CSV），且同一目录里
            # 可能两份都在（实测 `0GUSDT.klines.1h` 10-27 是 97 字节空 JSON，真数据在 `.d.csv`）
            # ⇒ 两种都看，谁有数据由 `_match` 决定（它优先非空页）。
            # ⚠️ 用 `listing()`（一次 listdir）而不是 `has()`（每次 stat）。
            names = _lst(day) if _lst is not None else None
            for alt in self._alts(ident):
                if names is not None:
                    if alt not in names:
                        continue
                elif not self._store.has(day, alt):
                    continue
                if win is not None:
                    _mp = self._meta_pages_of(day, alt)
                    if _mp:
                        _ok = False
                        for _pg in _mp:
                            _ew = self._eff_win(_pg)
                            if _ew is None or not (_ew[1] < win[0] - tol
                                                   or _ew[0] > win[1] + tol):
                                _ok = True
                                break
                        if not _ok:
                            continue
                got.extend(self._pages_of(day, alt))
        self._files[ident] = (lo, hi, got)
        return got

    # -- 选页 ------------------------------------------------------------------------
    @staticmethod
    def _is_asc(pages: list) -> bool:
        """方向上取页规则：看**数据本身**的时间戳（页内升序 = 前向游标端点）。

        不按 URL 猜：`/fapi/v1/klines`、`/fundingRate` 是前向，`/futures/data/*` 是倒序，
        但那是"当前实现"，端点换分页策略时这里不该跟着错 —— 数据方向才是语义。
        """
        for pg in pages:
            if pg.ts_first is not None and pg.ts_last is not None:
                return pg.ts_last >= pg.ts_first
        return True                       # 认不出（单条/无时间戳）⇒ 按前向处理

    @staticmethod
    def _win_of(params: dict):
        """请求窗口 (start_ms, end_ms)；缺任一端 ⇒ None。"""
        s, e = params.get("startTime"), params.get("endTime")
        try:
            return (int(s), int(e)) if s is not None and e is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _eff_win(pg):
        """该分片**真正能作答**的请求窗口 `(start_ms, end_ms)`（已按 `cover_end` 截断）。

        缺任一端 / 认不出 ⇒ `None`（没有窗口信息 ⇒ 不参与"能不能答"的筛选，
        交给 `_assert_window` 与"分片是否用完"那两条兜底）。
        """
        s, e = pg.params.get("startTime"), pg.params.get("endTime")
        try:
            if s is None or e is None:
                return None
            s, e = int(s), int(e)
        except (TypeError, ValueError):
            return None
        if pg.cover_end:
            e = min(e, int(pg.cover_end))
        return (s, e)

    def _match(self, pages: list, params: dict):
        """挑出"这次请求该拿到的那个分片" → `(page, 说明)`；挑不出 ⇒ `(None, 原因)`。

        顺序：⓪ **先筛掉答不了本次窗口的分片**（窗口端点对不上 / 落层时窗口还没收线，
           见 `_eff_win`）—— 这一筛是 `DEF-20261024-03` 的关键：一个 `landed_at` 就在
           该日当天的「逐日 181 根」文件，其**请求参数**与本次逐日请求**逐键相同**
            ⇒ 旧实现按 ① 精确命中它 ⇒ 把 181 根当"这一天"写进库（尾部永久缺失）。
            真实可答区间（截断到落层日 00:00）根本罩不住这一天 ⇒ 必须让位给更宽的那份。
             ① 参数逐键相同（正常路径：两阶段用同一窗口 ⇒ 这一步命中）；
             ② 按方向找"包含本次游标"的页（窗口端点不同但更宽的那份仍可用）；
             ③ 都没有 ⇒ None（由调用方 fail-closed，原因要能直接看懂）。
        """
        win = self._win_of(params)
        if win is not None:
            tol = REPLAY_WINDOW_TOL_MS
            usable: list = []        # 能答本次窗口的
            complete: list = []      # ↑ 且**不是半截**（落层时窗口已收线 ⇒ 尾部真在字节里）
            for pg in pages:
                ew = self._eff_win(pg)
                if ew is None:       # 没有窗口信息 ⇒ 无从判断，按"能答 + 完整"算
                    usable.append(pg)
                    complete.append(pg)
                    continue
                if not (ew[0] <= win[0] + tol and ew[1] >= win[1] - tol):
                    continue
                usable.append(pg)
                _e = int(pg.params.get("endTime") or 0)
                if pg.cover_end is None or int(pg.cover_end) >= _e:
                    complete.append(pg)
            # 🔴 2026-11-19（`DEF-20261118-06` 补）：**先挑"罩得住窗口起点"的那批，再在它们里
            #    比"完整"。** 顺序反过来就是假缺数据：
            #    前瞻扫描（`forward_days>0`）会把**更晚落层日**的分片也拉进候选集 —— 那些分片
            #    在容差内算"能答"，而且它们自己那一天通常**已收线 ⇒ 算完整**；于是原来的
            #    「完整优先」会把它们抬到更早那份**真能答本窗口**的半截分片之上，接着 ①②
            #    按游标找不到（更晚分片的 `startTime` 全都 > 本次游标）⇒ 报
            #    「窗口端点对不上」= 又一次假缺数据。
            #    实测（2026-11-19）：`1000BONKUSDT.funding` 请求 10-13，候选里
            #    ①10-13 那份（`10-13 00:00~10-18 13:21` 半截、罩得住起点）
            #    ②10-14 那份（`10-14 00:00~23:59` 完整、起点在请求窗口之后）
            #    ⇒ 修前 `_match` 返回 None（选 ②），修后选 ①。
            def _covers_start(pg) -> bool:
                ew = self._eff_win(pg)
                return ew is None or (ew[0] <= win[0] <= ew[1])

            _cov = [pg for pg in usable if _covers_start(pg)]
            pool = _cov or usable
            _cmp = [pg for pg in pool
                    if pg.cover_end is None
                    or int(pg.cover_end) >= int(pg.params.get("endTime") or 0)]
            if _cmp:
                pages = _cmp         # 🔴 在"罩得住起点"的里面优先完整那份
            else:
                # 🔴 没有更完整的 ⇒ **仍然用半截那份**（沿用改动前"能答多少答多少"）：
                #    历史上只有一份半截文件的日子不该被一刀切成"缺数据"，它们由
                #    `_raw_cover_days` 的"落层日必须晚于该日"驱动 `--raw-only` 重取，
                #    重取后自然升级成"完整"，本条就走到上面那个分支。
                pages = pool
            if not pages:
                return None, (f"{len(usable)} 个分片**都答不了**本次窗口 "
                              f"{ms_to_dt(win[0])}~{ms_to_dt(win[1])}"
                              f"（窗口端点对不上，或那份是在窗口收线前落层的半截）")
        # ① 精确命中（`_partial` 是内部标记，不参与比较）
        # 🔴 2026-10-29（B 方案）：**非空优先** —— 同一 (标的×档×日) 可能既有 API 的空 JSON
        #    又有 vision 的 CSV 实数据（实测 0GUSDT 10-27 1h 正是如此）。
        #    空页按定义答不出任何一行，"精确命中"它只会得到 0 行；有数据的那份才是这次要的。
        #    仅当所有候选都为空时才回到空页（保持"源侧确实没数据"的原有语义）。
        _nonempty = [pg for pg in pages if getattr(pg, "n", 0) > 0]
        if _nonempty:
            pages = _nonempty
        want = {k: v for k, v in params.items() if k != "_partial"}
        for pg in pages:
            if {k: v for k, v in pg.params.items() if k != "_partial"} == want:
                return pg, "exact"
        # ② 方向 + 游标
        asc = self._is_asc(pages)
        ckey = "startTime" if asc else "endTime"
        cval = params.get(ckey)
        try:
            cval = int(cval) if cval is not None else None
        except (TypeError, ValueError):
            cval = None
        if cval is None:
            # 无时间参数（exchangeInfo 快照）：只有一份"最新即最全"，直接给第一页
            return (pages[0], "snapshot") if pages else (None, "无可回放的分片")
        best = None
        for pg in pages:
            try:
                pv = int(pg.params.get(ckey))
            except (TypeError, ValueError):
                continue
            if asc:
                if pv <= cval and (best is None or pv > int(best.params.get(ckey))):
                    best = pg
            else:
                if pv >= cval and (best is None or pv < int(best.params.get(ckey))):
                    best = pg
        if best is not None:
            return best, ("asc-cursor" if asc else "desc-cursor")
        return None, f"窗口端点对不上（原始层里没有 {ckey} 与本次相容的请求）"

    def _assert_window(self, page: _Page, params: dict) -> None:
        """§3 的窗口一致性判据：原始层那份的**请求窗口**必须容得下本次请求。

        为什么必须有（不然会静默出半截数据）：`land_kline` 的循环在**短页**处就 break ——
        若原始层是"逐日单元"、本次要"宽段"，第一页（1 天 288 行 < limit）就会让循环停手，
        9 天数据**一行不落却报成功**。这条判据把它变成显式失败。
        """
        pwin = self._win_of(page.params)
        if pwin is None:
            return
        win = self._win_of(params)
        if win is None:
            return
        tol = REPLAY_WINDOW_TOL_MS
        if pwin[0] > win[0] + tol or pwin[1] < win[1] - tol:
            raise RawMissingError(
                f"原始层那份的请求窗口 {ms_to_dt(pwin[0])}~{ms_to_dt(pwin[1])} "
                f"覆盖不了本次请求 {ms_to_dt(win[0])}~{ms_to_dt(win[1])}"
                f"（容差 {tol // 3_600_000}h）⇒ 拒绝回放（会写出半截数据）")

    # -- 取数 ------------------------------------------------------------------------
    def get_json(self, url: str, params: dict | None = None, *, label: str = "") -> Any:
        """回放一次请求 → 解析后的 JSON（与 `HttpClient.get_json` 同返回形状）。"""
        self.calls += 1
        params = dict(params or {})
        ident = self.raw_key or (url.rsplit("/", 1)[-1] or "resp")
        pages = self._files_of(ident, params)
        if not pages:
            self._miss(ident, params, "原始层里没有该标识的任何字节")
            raise RawMissingError(
                f"缺原始层：{self.domain}/{_raw_day_of(params)} 附近没有 {ident!r} 的分片"
                f"（{label or url}）—— 先跑 `--raw-only` 落这一天的字节再入库")
        pg, why = self._match(pages, params)
        if pg is None:
            self._miss(ident, params, why)
            raise RawMissingError(
                f"缺原始层：{ident!r} 的 {len(pages)} 个分片里没有能回答本次请求的那页（{why}）"
                f"；本次请求参数={params}")
        if pg.params.get("_partial"):
            self._miss(ident, params, "原始层这份标了 partial（上次分页半途失败）")
            raise RawMissingError(
                f"缺原始层：{ident!r} 那份文件标了 partial（上次分页半途失败，字节不全）"
                f" —— 先重跑 `--raw-only` 补齐再入库")
        # 🔴 **不许静默用半截**（`DEF-20261024-03`）：这份是"落层时窗口还没收线"的半截文件，
        #    因为找不到更完整的那份才退而用它（见 `_match` 的 `complete/usable` 分流）。
        #    它**能入库**（与改动前一致），但必须可数可查 —— 否则又会变成"库里有行、
        #    看不出只有半截"，而 `import_log` 一旦记 ok 这天就再也不重取了。
        #    收敛路径：`--raw-only` 按落层日判据重取该日 ⇒ 文件变完整 ⇒ 自动不再走这条。
        if pg.cover_end is not None and int(pg.cover_end) < int(pg.params.get("endTime") or 0):
            self.half_served += 1
            if self.half_served <= 3:
                self._note(f"⚠️ 回放用的是**半截**原始层（{ident} 落层早于窗口收线，"
                           f"实答到 {ms_to_dt(int(pg.cover_end))}）⇒ 这天的尾部要靠重取补齐"
                           f"（`--raw-only --force-days <该日>`）；累计 {self.half_served} 次")
        self._assert_window(pg, params)
        # ④ 分片已走完但调用方还要下一页（= 本次窗口还没到头）⇒ 截断，fail-closed
        win = self._win_of(params)
        if win is not None:
            asc = self._is_asc(pages)
            cur = win[0] if asc else win[1]
            if asc and pg.ts_last is not None and pg.ts_last < cur:
                self._miss(ident, params, "分片已用完，本次窗口还没取到")
                raise RawMissingError(
                    f"缺原始层：{ident!r} 的分片已用完（最后一页止于 {ms_to_dt(pg.ts_last)}），"
                    f"而本次请求还要 {ms_to_dt(cur)} 起的数据 ⇒ 原始层那份是截断的")
            if (not asc) and pg.ts_first is not None and pg.ts_first > cur:
                self._miss(ident, params, "分片已用完，本次窗口还没取到")
                raise RawMissingError(
                    f"缺原始层：{ident!r} 的分片已用完（最早只到 {ms_to_dt(pg.ts_first)}），"
                    f"而本次请求还要 {ms_to_dt(cur)} 之前的数据 ⇒ 原始层那份是截断的")
        self.served += 1
        return pg.obj

    def _miss(self, ident: str, params: dict, why: str) -> None:
        rec = {"ident": ident, "why": why,
               "startTime": params.get("startTime"), "endTime": params.get("endTime")}
        if len(self.missing) < 200:
            self.missing.append(rec)
        self.raw_failed += 1
        self._note(f"✗ 缺原始层：{ident} {why}（窗口={rec['startTime']}~{rec['endTime']}）")

    def _note(self, msg: str) -> None:
        if self._log:
            self._log(msg)
        else:
            print(msg, flush=True)


# ---------------------------------------------------------------- 自检
#
# 判据口径（包 E，2026-10-18）：**取数函数产出的原始层文件名，必须与
# `scripts\v2\原始层规则.py` 里该规则的 `ident_lag` 逐字一致** —— 判据是拿 lake 的
# (数据日 × 标的) 去那个 ident 上找文件，两边不一致就必有一边白干（一边报缺、一边白存）。
# 这不是"风格问题"：`binance_funding` 缺键的那次事故里，判据报的 3150 处缺**全部**是这个原因。

class _FakeResp:
    """伪造的 `requests.Response`（只提供 `get_json` 用到的三样东西）。"""

    def __init__(self, payload: bytes):
        self.content = payload
        self.status_code = 200
        self.text = payload.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


class _FakeSession:
    """按 `symbol`（可选 `symbol|interval`）喂固定字节的假 Session —— 不联网。

    `HttpClient.get_json` 的**真实链路照跑**（含 `_raw_land` 暂存与 `_raw_scope` 合并落盘），
    所以它验的是"落盘行为"，不是"被 mock 掉的空壳"。
    """

    def __init__(self, payloads: dict[str, bytes]):
        self.payloads = payloads
        self.calls: list[tuple] = []

    def get(self, url, params=None, timeout=None):     # noqa: D401 - 与 requests 同签名
        p = dict(params or {})
        self.calls.append((url, p))
        sym = p.get("symbol") or p.get("instId") or ""
        iv = p.get("interval") or p.get("bar") or ""
        body = (self.payloads.get(f"{sym}|{iv}") or self.payloads.get(sym)
                or self.payloads.get(url.rsplit("/", 1)[-1]) or b"[]")
        return _FakeResp(body)


def _rule_idents(symbol: str, freq: str = "1m") -> set[str]:
    """把 `原始层规则.RULES` 里 crypto 域的 ident 模板渲染成本次自检的形态。

    `{symbol}` 与 `{freq}` 两个占位符都要能渲染（`crypto.kline` 的 ident 是
    `{symbol}.klines.{freq}` —— E-04 修完后**逐档**对账，不是每标的一份）。
    """
    out: set[str] = set()
    try:
        import 原始层规则 as _RR
    except Exception as e:                                   # noqa: BLE001
        print(f"  ⚠️ 无法 import 原始层规则（{type(e).__name__}: {e}）—— 跳过口径对齐检查")
        return out
    for r in getattr(_RR, "RULES", []):
        if r.get("domain") != RAW_DOMAIN:
            continue
        lag = str(r.get("ident_lag") or "")
        if "{" not in lag:
            continue
        try:
            out.add(lag.format(symbol=symbol, freq=freq))
        except (KeyError, IndexError):
            continue
    return out


def _files_in(day_dir) -> set[str]:
    from pathlib import Path as _P
    d = _P(day_dir)
    if not d.exists():
        return set()
    return {f.name[:-3] for f in d.iterdir() if f.name.endswith(".gz")}


def _self_test() -> int:
    """原始层口径自检：**逐标的落一份** + **文件名与规则 ident 一致**（不联网）。

    能变红的点（修前必红）：把 `binance_funding` 的 `raw_key` 缺省改回 `""`
    ⇒ 两只标的只剩一个 `fundingRate` 文件 ⇒ ①③ 判红。
    """
    import tempfile
    from pathlib import Path as _P
    import 原始层 as _R

    global RAW_ENABLED
    ok = True
    saved = _R.RAW_ROOT
    saved_enabled = RAW_ENABLED
    with tempfile.TemporaryDirectory() as td:
        _R.RAW_ROOT = _P(td) / "raw"
        try:
            # ---- ① funding：两只标的必须落成两份、各含自己的字节（旧行为=一份被覆盖）
            A, B = "AAAUSDT", "BBBUSDT"
            pay = {
                A: json.dumps([{"symbol": A, "fundingTime": 1792281600000,
                                "fundingRate": "0.0001", "markPrice": "100"}]).encode(),
                B: json.dumps([{"symbol": B, "fundingTime": 1792281600000,
                                "fundingRate": "-0.0002", "markPrice": "200"}]).encode(),
            }
            http = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            http._s = _FakeSession(pay)
            for s in (A, B):
                binance_funding(http, s, "2026-10-13", "2026-10-18 23:59:59")
            day = "2026-10-13"                     # 目录日 = **请求区间起点**（见 _raw_day_of）
            got = _files_in(_R.RAW_ROOT / RAW_DOMAIN / day)
            want = {f"{A}.funding", f"{B}.funding"}
            hit = want <= got
            print("  ① funding 逐标的各落一份（旧行为：一份 fundingRate 被后者覆盖）：",
                  "OK" if hit else f"FAIL 得到 {sorted(got)}")
            ok &= hit
            for s in (A, B):
                body = _R.read(RAW_DOMAIN, day, f"{s}.funding") or b""
                try:
                    js = json.loads(body)
                except Exception:                            # noqa: BLE001
                    js = []
                good = bool(js) and js[0].get("symbol") == s
                print(f"     · {s}.funding 内含自己的字节：", "OK" if good else f"FAIL {body[:80]}")
                ok &= bool(good)
            bad = "fundingRate" in got
            print("  ② 不得再有 URL 末段回落文件 `fundingRate`：", "FAIL 仍在" if bad else "OK")
            ok &= not bad
            kf = raw_state()["key_fallback"]
            print(f"  ③ 本自检未触发 raw_key 回落（key_fallback={kf}）：",
                  "OK" if not kf else "FAIL")
            ok &= not kf

            # ---- ④ 文件名与 `原始层规则.py` 的 ident 口径一致（别只改一边）
            ids = _rule_idents(A)
            aligned = {f"{A}.funding", f"{A}.klines.1m"} <= ids if ids else True
            print(f"  ④ 规则表 ident 含 {{symbol}}.funding / .klines.{{freq}}（{sorted(ids)}）：",
                  "OK" if aligned else "FAIL —— 代码与规则表口径已漂移")
            ok &= bool(aligned)

            # ---- ⑤ kline：**逐档各落一份**（E-04）。修前（键不含周期）这里是 FAIL：
            #         1m/15m 两份响应共用一个键 ⇒ 只剩最后写入那一档，另一档字节**静默丢失**。
            #         负例化身：把 `binance_klines` 的缺省键改回 `{symbol}.klines` ⇒ 本项 FAIL。
            bars = [[1791849600000, "1", "1", "1", "1", "1", 1791849659999, "1", 1,
                     "1", "1", "0"]]
            bars15 = [[1791849600000, "2", "2", "2", "2", "2", 1791849659999, "2", 2,
                       "2", "2", "0"]]
            http2 = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            http2._s = _FakeSession({f"{A}|1m": json.dumps(bars).encode(),
                                     f"{A}|15m": json.dumps(bars15).encode()})
            for iv in ("1m", "15m"):
                binance_klines(http2, A, iv, "2026-10-13", "2026-10-13 23:59:59")
            got2 = _files_in(_R.RAW_ROOT / RAW_DOMAIN / "2026-10-13")
            want2 = {f"{A}.klines.1m", f"{A}.klines.15m"}
            hit2 = want2 <= got2
            print(f"  ⑤ kline **逐档各落一份**（{sorted(x for x in got2 if 'klines' in x)}）：",
                  "OK" if hit2 else f"FAIL —— 缺 {sorted(want2 - got2)}（多档同键互相覆盖）")
            ok &= hit2
            if hit2:                                     # 内容必须是**各自那档**的字节
                own = {}
                for iv, pay in (("1m", bars), ("15m", bars15)):
                    body = _R.read(RAW_DOMAIN, "2026-10-13", f"{A}.klines.{iv}") or b""
                    try:
                        own[iv] = json.loads(body)[0][5] == pay[0][5]
                    except Exception:                    # noqa: BLE001
                        own[iv] = False
                good5 = all(own.values())
                print(f"     · 每档文件内含**自己那档**的字节（{own}）：",
                      "OK" if good5 else "FAIL")
                ok &= good5
            m5 = _R.read_meta(RAW_DOMAIN, "2026-10-13", f"{A}.klines.1m")
            good5b = (m5.get("params") or {}).get("interval") == "1m"
            print(f"     · 1m 文件的 .meta 说的是 1m（params.interval="
                  f"{(m5.get('params') or {}).get('interval')!r}）：",
                  "OK" if good5b else "FAIL")
            ok &= bool(good5b)

            # ---- ⑥ 🔴 E-05 回归：`.meta` 必须描述**这一份载荷**，不是"本键首个请求"。
            #         手法：**故意让两只标的共用同一个键**（事故当时的形态），
            #         第二次写入后文件里是 BBB 的字节 ⇒ .meta 也必须说 BBB。
            #         负例化身：把 `_raw_land` 的元数据改回"每键只记第一次" ⇒ 本项 FAIL
            #         （实测事故：`fundingRate.gz.meta` 写 BTCUSDT、载荷是 FILUSDT）。
            http3 = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            _f6 = lambda s: json.dumps([{"symbol": s, "fundingTime": 1792281600000,
                                         "fundingRate": "0.0001", "markPrice": "100"}]).encode()
            http3._s = _FakeSession({"CCCUSDT": _f6("CCCUSDT"), "DDDUSDT": _f6("DDDUSDT")})
            for s in ("CCCUSDT", "DDDUSDT"):
                binance_funding(http3, s, "2026-10-13", "2026-10-13 23:59:59",
                                raw_key="SHARED.funding")
            m6 = _R.read_meta(RAW_DOMAIN, "2026-10-13", "SHARED.funding")
            body6 = _R.read(RAW_DOMAIN, "2026-10-13", "SHARED.funding") or b""
            said = (m6.get("params") or {}).get("symbol")
            real = (json.loads(body6)[0].get("symbol") if body6 else None)
            good6 = bool(said) and said == real
            print(f"  ⑥ .meta 与载荷同批（meta 说 {said!r} / 载荷里是 {real!r}）：",
                  "OK" if good6 else "FAIL —— 元数据描述的是别次请求（E-05 撒谎）")
            ok &= good6
            good6b = (m6.get("chunks_n") == 1 and bool(m6.get("chunks")))
            print(f"     · 逐分片登记齐全（chunks_n={m6.get('chunks_n')}）：",
                  "OK" if good6b else "FAIL")
            ok &= bool(good6b)

            # ---- ⑦ **半截文件必须标 `partial`**（2026-10-18 包 F 回补实测抓到的真缺陷）：
            #         分页跑到一半抛异常（429/预算耗尽）时，已成功的那几页**仍会落盘** ——
            #         若不打标，`.meta.cover` 会声称覆盖**整个请求窗口**，续跑判据被它骗过
            #         （实测 4 个 (标的×周期) 因此留在缺口里，判据从字节读才照出来）。
            #         负例化身：`_raw_scope` 去掉 `except BaseException: _raw_partial=True`
            #         ⇒ 本项 FAIL。
            class _FailSecond:
                def __init__(self, body):
                    self.n, self.body = 0, body

                def get(self, url, params=None, timeout=None):
                    self.n += 1
                    if self.n >= 2:
                        raise RuntimeError("模拟分页中途失败（429/预算耗尽）")
                    return _FakeResp(self.body)

            F7 = "FFFUSDT"
            h7 = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            h7._s = _FailSecond(json.dumps(bars).encode())
            raised = False
            try:
                # limit=1 ⇒ 首页"看起来没满"不成立，会继续翻页 ⇒ 第二页必抛
                binance_klines(h7, F7, "1m", "2026-10-13", "2026-10-15 23:59:59", limit=1)
            except Exception:                                # noqa: BLE001
                raised = True
            m7 = _R.read_meta(RAW_DOMAIN, "2026-10-13", f"{F7}.klines.1m")
            cov7 = m7.get("cover") or {}
            good7 = raised and bool(m7.get("partial")) and bool(cov7.get("partial"))
            print(f"  ⑦ 分页中途失败 ⇒ 半截文件标 partial（抛出={raised} / "
                  f"meta.partial={m7.get('partial')} / "
                  f"cover={ {k: cov7.get(k) for k in ('start', 'end', 'partial', 'src')} }）：",
                  "OK" if good7 else "FAIL")
            ok &= bool(good7)

            # ---- ⑧ 🔴 **「只增不减」拒写**（2026-10-18 补的保护：审计实测"只有公告/研报有"那条）：
            #         先落 3 片，再用一份**只有 2 片**的跑同一 (日,标识)（= 限流丢页 / 中途失败的
            #         真实形态）⇒ **必须拒写**：载荷仍是 3 片那份、`raw_state()["kept"]` 记数、
            #         告警行可见。fail-closed 的理由：**新载荷变短属于"源抖动"还是"真修正"
            #         无法判定** ⇒ 拒绝 + 留痕，绝不静默采用短的那份（放行一次不完整重跑，
            #         就会把完整的那份静默抹掉，而 `.meta`/索引看起来一切正常）。
            #         负例化身：`_raw_flush` 传 `guard=False`（或 `existing_chunks` 恒 0）⇒ FAIL。
            import contextlib as _ctx8
            import io as _io8
            G8, day8 = "GGGUSDT.klines.1m", "2026-10-13"

            def _feed_shards(n: int, http) -> None:
                with _raw_scope(http, G8):
                    for i in range(n):
                        http._raw_land(
                            "https://api.binance.com/api/v3/klines",
                            {"symbol": "GGGUSDT", "interval": "1m",
                             "startTime": 1791849600000 + i * 86400000,
                             "endTime": 1791849600000 + (i + 1) * 86400000 - 1},
                            _FakeResp(json.dumps(bars).encode()))

            h8a = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            _feed_shards(3, h8a)
            three = _R.read(RAW_DOMAIN, day8, G8) or b""
            m8a = _R.read_meta(RAW_DOMAIN, day8, G8)
            h8b = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            _out8 = _io8.StringIO()
            with _ctx8.redirect_stdout(_out8):
                _feed_shards(2, h8b)                         # 更短的一次重跑
            still = _R.read(RAW_DOMAIN, day8, G8) or b""
            kept8 = raw_state()["kept"]
            good8 = (m8a.get("chunks_n") == 3 and sha256_hex(still) == sha256_hex(three)
                     and h8b.raw_files == 0 and kept8 >= 1
                     and "拒绝覆盖" in _out8.getvalue())
            print(f"  ⑧ 更短的重跑被**拒写**（已落盘 {m8a.get('chunks_n')} 片仍在 / "
                  f"载荷未变={sha256_hex(still) == sha256_hex(three)} / 本次落盘={h8b.raw_files} 份 / "
                  f"kept={kept8} / 告警可见={'拒绝覆盖' in _out8.getvalue()}）：",
                  "OK" if good8 else "FAIL")
            ok &= bool(good8)

            # ---- ⑨ 同片数的重跑**不许**被误拒（拒写只针对"变少"；相等 = 幂等重写，必须放行）
            #         负例化身：把 `n_old > n` 写成 `n_old >= n` ⇒ 本项 FAIL（正常重跑被挡住）。
            h8c = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
            _feed_shards(3, h8c)
            m8c = _R.read_meta(RAW_DOMAIN, day8, G8)
            good9 = (h8c.raw_files == 1 and m8c.get("chunks_n") == 3
                     and raw_state()["kept"] == kept8)
            print(f"  ⑨ 同片数重跑**不被误拒**（本次落盘={h8c.raw_files} 份 / "
                  f"chunks_n={m8c.get('chunks_n')} / kept 未变={raw_state()['kept'] == kept8}）：",
                  "OK" if good9 else "FAIL")
            ok &= bool(good9)

            # ---- ⑩ 统计族覆盖性断言：**上市日之前**的空窗不算"少取"（2026-10-26 新上币假 FAIL 回归）
            #      来因（实测）：`PREDICTUSDT` onboardDate=2026-10-25 08:15，c1 窗口从 10-24 起
            #      ⇒ 旧判据拿裸 `start_ms` 当下界 ⇒ 每小时 `分页**未覆盖**窗口起点` ⇒ 机械层
            #      「失败 1」把真失败计数灌满（每上一个新币就复现约两天）。
            #      负例化身（改回旧口径必红）：`_floor = max(start_ms, not_before_ms)` → `start_ms`
            #      ⇒ ⑩-a 由 OK 变 FAIL；把下界改成"恒用上市时刻" ⇒ ⑩-c 由 OK 变 FAIL（上市后缺口被吞）。
            _listed10 = dt_to_ms("2026-10-25 08:15:00")
            _page10 = json.dumps([{"timestamp": _listed10 + i * 300000,
                                   "buySellRatio": "1.0", "buyVol": "10", "sellVol": "10"}
                                  for i in range(3)]).encode()

            def _taker10(**kw):
                h = HttpClient(pause=0.0, budget_s=60.0, proxy="", raw_domain=RAW_DOMAIN)
                h._s = _FakeSession({"NEWUSDT": _page10})
                return binance_taker(h, "NEWUSDT", "5m", "2026-10-24", "2026-10-25 23:59:59", **kw)

            try:
                good10a = bool(_taker10(not_before_ms=_listed10))
                _why10a = ""
            except CryptoSourceError as ex:
                good10a, _why10a = False, str(ex)[:80]
            print("  ⑩-a 上市时刻晚于窗口起点 ⇒ 上市前的空窗**放行**（新上币不再每小时假失败）：",
                  "OK" if good10a else f"FAIL {_why10a}")
            ok &= bool(good10a)

            good10b = False
            try:
                _taker10()                       # 不给上市时刻 = 旧口径，必须照旧 fail-closed
            except CryptoSourceError:
                good10b = True
            print("  ⑩-b 不给上市时刻（旧口径）⇒ 同样的空窗**仍判红**（不放宽既有调用方）：",
                  "OK" if good10b else "FAIL（没抛异常 = 守门被削弱）")
            ok &= bool(good10b)

            good10c = False
            try:
                _taker10(not_before_ms=dt_to_ms("2020-01-01"))   # 上市早于窗口 ⇒ 下界回到窗口起点
            except CryptoSourceError:
                good10c = True
            print("  ⑩-c 上市**早于**窗口起点 + 数据仍从窗口中途开始 ⇒ **仍判红**（上市不能当免罪符）：",
                  "OK" if good10c else "FAIL（正缺口被上市时刻吞掉）")
            ok &= bool(good10c)

            # ---- ⑪ 🔴 `DEF-20261029-03`：源侧明示 partial 的分片**不许**当可回放窗口，
            #      且必须**可数 + 可点名**（ident / 分片所在日目录 / 原因）。
            #      事故形态：`_meta_pages_of` 从来不注入 `_partial`（它只读 `.meta`、不解载荷），
            #      而 2026-10-29 把 `unit_windows` 改成走它 ⇒ partial 分片**不再被丢**、
            #      反而被当成"可回放窗口"（静默通道换了个方向：从"少认"变成"多认"）。
            #      负例化身：删掉 `_meta_pages_of` 里 `_part = …` 那两行与 `if _part:` ⇒ 本项 FAIL
            #      （窗口非空 且 dropped=0）。
            class _FakeStore:
                """最小原始层桩：只有 `.meta`（`unit_windows` 不解载荷）。"""

                def __init__(self, metas: dict):
                    self._m = metas

                def days(self):
                    return sorted(self._m)

                def listing(self, day):
                    return set(self._m.get(day) or {})

                def has(self, day, ident):
                    return ident in (self._m.get(day) or {})

                def meta(self, day, ident):
                    return dict((self._m.get(day) or {}).get(ident) or {})

                def read(self, day, ident):        # pragma: no cover —— 本自检只走 .meta
                    return None

            _d20_0 = dt_to_ms("2026-10-20 00:00:00")
            _d20_e = dt_to_ms("2026-10-20 23:59:59")
            _d21_0 = dt_to_ms("2026-10-21 00:00:00")
            _d21_e = dt_to_ms("2026-10-21 23:59:59")
            _m_part = {"ident": "PPPUSDT.taker_ratio", "landed_at": "2026-10-20T09:00:00+0000",
                       "partial": True,
                       "cover": {"start": "2026-10-20", "end": "2026-10-20",
                                 "src": "payload", "partial": True},
                       "chunks": [{"params": {"symbol": "PPPUSDT", "period": "1h",
                                              "startTime": _d20_0, "endTime": _d20_e}}]}
            _h11 = RawReplayClient(domain="crypto", budget_s=0.0,
                                   store=_FakeStore({"2026-10-20": {
                                       "PPPUSDT.taker_ratio": _m_part}}))
            _w11 = _h11.unit_windows("PPPUSDT.taker_ratio", {"startTime": _d20_0})
            _r11 = _h11.window_report()
            _s11 = (_r11.get("samples") or {}).get("partial") or [{}]
            good11 = (not _w11 and _r11["dropped"] == 1
                      and _r11["reasons"].get("partial") == 1
                      and _s11[0].get("ident") == "PPPUSDT.taker_ratio"
                      and _s11[0].get("dir") == "2026-10-20")
            print(f"  ⑪ 源侧 partial 分片：窗口={_w11}｜记账 dropped={_r11['dropped']} "
                  f"reasons={_r11['reasons']}｜点名="
                  f"{(  _s11[0].get('ident'), _s11[0].get('dir')) if _s11 else None}：",
                  "OK" if good11 else "FAIL（partial 被当成可回放窗口，或丢了却不记账）")
            ok &= bool(good11)

            # ---- ⑫ 🔴 `DEF-20261029-04`：`cover_end` 必须取 `landed_at` 的**精确毫秒**。
            #      现场（实测 `raw\crypto\2026-10-21\0GUSDT.taker_ratio.gz.meta`）：
            #        请求窗口 = 10-21 00:00 ~ 23:59、`landed_at` = 10-21 11:08Z（**同一 UTC 日**）
            #        ⇒ 日粒度 `cover_end` 取整成 10-21 00:00 == startTime ⇒ `e <= s` ⇒ 整条被丢
            #        （实测 taker_ratio 10-21 丢 524/525、10-22 丢 524/524、10-23 丢 521/524）。
            #      负例化身：把 `_meta_pages_of` 的 `landed_at_ms` 改回 `landed_day_ms` ⇒ ⑫ 的
            #      "窗口非空"立刻 FAIL（本项就是为它钉的）。
            _m_prec = {"ident": "QQQUSDT.taker_ratio", "landed_at": "2026-10-21T11:08:58+0000",
                       "partial": False,
                       "cover": {"start": "2026-10-20", "end": "2026-10-21", "src": "payload"},
                       "chunks": [{"params": {"symbol": "QQQUSDT", "period": "1h",
                                              "startTime": _d21_0, "endTime": _d21_e}}]}
            _h12 = RawReplayClient(domain="crypto", budget_s=0.0,
                                   store=_FakeStore({"2026-10-21": {
                                       "QQQUSDT.taker_ratio": _m_prec}}))
            _w12 = _h12.unit_windows("QQQUSDT.taker_ratio", {"startTime": _d21_0})
            _r12 = _h12.window_report()
            _day_only = landed_day_ms(_m_prec)          # 旧口径的 cover_end
            good12 = (len(_w12) == 1
                      and _w12[0] == (_d21_0, landed_at_ms(_m_prec))
                      and _r12["dropped"] == 0 and _r12["truncated"] == 1
                      # 旧口径下这一天必然被丢（`e == s`）—— 这条断言把"为什么必须精确"钉死
                      and int(_day_only) <= int(_d21_0))
            print(f"  ⑫ cover_end 用**精确 landed_at**：窗口={_w12}"
                  f"（旧日粒度 cover_end={ms_to_dt(_day_only)} ≤ startTime="
                  f"{ms_to_dt(_d21_0)} ⇒ 旧口径下整天被丢）｜记账 dropped={_r12['dropped']} "
                  f"truncated={_r12['truncated']}：",
                  "OK" if good12 else "FAIL（半截分片的窗口被日粒度取整吃掉）")
            ok &= bool(good12)

            # ---- ⑬ 🔴 2026-11-07（老板令「这个是要修的」）：统计族 `endTime` 钳位的 **off-by-one**。
            #      原行为 `if cur_end >= today0: cur_end = today0 - 1` —— 把 `endTime == 今天 00:00`
            #      （= 昨天那一整天的**排他上界**）也钳掉 ⇒ 昨天最后一根桶（收盘于今天 00:00）
            #      永远取不到 ⇒ 每天"昨天"只有 23 小时（实测事实层 2026-10-26~11-06 = 522×23）。
            #      新行为：**只放行 `== today0`**；`> today0` 仍钳到 `today0 - 1`（保守不变）。
            #      负例化身：把 `_clamp_stats_end` 的 `>` 改回 `>=` ⇒ ⑬-a **必须 FAIL**（= 本项存在的理由）。
            _T0 = dt_to_ms("2026-11-07 00:00:00")          # 今天 00:00（构造值，与真实时钟无关）
            _c_eq = _clamp_stats_end(_T0, _T0)             # == 今天 00:00 ⇒ **不钳**
            _c_gt = _clamp_stats_end(_T0 + 1, _T0)         # > 今天 00:00 ⇒ 钳到 T0-1
            _c_lt = _clamp_stats_end(_T0 - 3_600_000, _T0)  # < 今天 00:00 ⇒ 不钳
            good13a = (_c_eq == _T0)
            good13b = (_c_gt == _T0 - 1)
            good13c = (_c_lt == _T0 - 3_600_000)
            print(f"  ⑬-a endTime == 今天 00:00 ⇒ **原样放行**：{ms_to_dt(_c_eq)}",
                  "OK" if good13a else "FAIL（被钳成 {} ⇒ 昨天最后一根取不到）".format(ms_to_dt(_c_eq)))
            ok &= bool(good13a)
            print(f"  ⑬-b endTime = 今天 00:00 + 1ms ⇒ **仍钳到 今天 00:00 - 1ms**：{ms_to_dt(_c_gt)}",
                  "OK" if good13b else "FAIL（越界请求被放行 = 真放宽了护栏，红线）")
            ok &= bool(good13b)
            print(f"  ⑬-c endTime < 今天 00:00（历史窗口）⇒ 不钳：{ms_to_dt(_c_lt)}",
                  "OK" if good13c else "FAIL（历史窗口被误钳）")
            ok &= bool(good13c)
            # ⑬-d **kline 不受影响**：`_page_binance_klines` 的源码里不许出现本钳位（静态断言）。
            import inspect as _insp
            _kl_src = _insp.getsource(_page_binance_klines)
            good13d = ("_clamp_stats_end" not in _kl_src) and ("_today0_ms" not in _kl_src)
            print("  ⑬-d kline 分页器不含本钳位（分钟线不需要'收线'，行为一字未变）：",
                  "OK" if good13d else "FAIL（钳位漏到 kline 路径）")
            ok &= bool(good13d)

            # ---- ⑭ 🔴 2026-11-18（`DEF-20261118-06` 现场）：**落层日晚于数据日**的分片必须能回放。
            #      实测病灶：数据日 10-13、窗口 10-13 00:00~10-18 23:59、实际落层在
            #      **10-18 目录**（`landed_at 2026-10-18T21:21:25+0800`）。候选日目录原来只到
            #      `max(请求起点日, until)` ⇒ 10-18 目录永远扫不到 ⇒ `_match` 退到 10-12 那份
            #      （`ts_last 10-12 16:00`）⇒ 报「分片已用完」= **假缺数据**（2026-10 实测 470 个
            #      (标的,日) 被这么误判）。
            #      负例化身：把 `_hi_of()` 的 `+ self._forward` 去掉（或 `forward_days=0`）
            #      ⇒ ⑭-a 立刻 FAIL（回到"假缺数据"）。
            #      ② 反向控制（**不许把"缺数据"洗成"有数据"**）：分片窗口离请求窗口远、
            #      或分片真截断 ⇒ 放宽候选目录后**仍然**必须 `RawMissingError`。
            _RawStore._listing_cache.clear()          # 前面若干项写过同名日目录，别吃旧 listing
            _S14 = "RRRUSDT"
            _d13_0 = dt_to_ms("2026-10-13 00:00:00")
            _d13_e = dt_to_ms("2026-10-13 23:59:59")

            def _fund_pay(*ms_list):
                return json.dumps([{"symbol": _S14, "fundingTime": m,
                                    "fundingRate": "0.0001", "markPrice": "100"}
                                   for m in ms_list]).encode()

            def _replay(day_dir, params, payload):
                wrote = _R.write(RAW_DOMAIN, day_dir, f"{_S14}.funding", payload,
                                 url=f"https://example.invalid/{_S14}", params=params)
                return wrote

            # ⑭-a 分片落在**更晚**的日目录（10-18），请求的是**更早**的数据日（10-13）
            _replay("2026-10-18", {"symbol": _S14, "startTime": _d13_0, "endTime": _d13_e},
                    _fund_pay(_d13_0, _d13_0 + 28_800_000, _d13_0 + 57_600_000))
            _h14 = RawReplayClient(domain="crypto", budget_s=0.0,
                                   lookback_days=5, forward_days=REPLAY_FORWARD_DAYS)
            _h14.raw_key = f"{_S14}.funding"
            try:
                _got14 = _h14.get_json("https://fapi.binance.com/fapi/v1/fundingRate",
                                       {"symbol": _S14, "startTime": _d13_0,
                                        "endTime": _d13_e, "limit": 1000})
                _n14 = len(_got14) if isinstance(_got14, list) else -1
                _e14 = None
            except Exception as _ex:                     # noqa: BLE001
                _n14, _e14 = -1, f"{type(_ex).__name__}: {_ex}"
            good14a = (_n14 == 3)
            print(f"  ⑭-a 分片落在**更晚**目录（10-18）而请求 10-13 ⇒ 命中（{_n14} 行"
                  f"{'' if _e14 is None else '，异常 ' + _e14}）：",
                  "OK" if good14a else "FAIL —— 落层日晚于数据日的分片扫不到（假缺数据）")
            ok &= bool(good14a)

            # ⑭-b 反向控制①：唯一分片是**别的窗口**（10-01）⇒ 仍必须报缺
            _S14b = "SSSUSDT"
            _d01_0 = dt_to_ms("2026-10-01 00:00:00")
            _R.write(RAW_DOMAIN, "2026-10-18", f"{_S14b}.funding",
                     json.dumps([{"symbol": _S14b, "fundingTime": _d01_0,
                                  "fundingRate": "0.0001", "markPrice": "100"}]).encode(),
                     url="https://example.invalid/x",
                     params={"symbol": _S14b, "startTime": _d01_0,
                             "endTime": dt_to_ms("2026-10-01 23:59:59")})
            _h14b = RawReplayClient(domain="crypto", budget_s=0.0,
                                    lookback_days=5, forward_days=REPLAY_FORWARD_DAYS)
            _h14b.raw_key = f"{_S14b}.funding"
            _miss14b = False
            try:
                _h14b.get_json("https://fapi.binance.com/fapi/v1/fundingRate",
                               {"symbol": _S14b, "startTime": _d13_0,
                                "endTime": _d13_e, "limit": 1000})
            except RawMissingError:
                _miss14b = True
            except Exception:                            # noqa: BLE001
                _miss14b = False
            print(f"  ⑭-b 反向控制①：分片窗口离请求窗口很远 ⇒ 仍 `RawMissingError`"
                  f"（{'报缺' if _miss14b else '**没报缺**'}）：",
                  "OK" if _miss14b else "FAIL —— 把'缺数据'洗成了'有数据'（放宽过头）")
            ok &= bool(_miss14b)

            # ⑭-c 反向控制②：分片真截断（meta 声称 10-13 窗口，载荷最后一条只到 10-12 16:00）
            _S14c = "TTTUSDT"
            _d12_16 = dt_to_ms("2026-10-12 16:00:00")
            _R.write(RAW_DOMAIN, "2026-10-18", f"{_S14c}.funding",
                     json.dumps([{"symbol": _S14c, "fundingTime": _d12_16,
                                  "fundingRate": "0.0001", "markPrice": "100"}]).encode(),
                     url="https://example.invalid/y",
                     params={"symbol": _S14c, "startTime": _d13_0, "endTime": _d13_e})
            _h14c = RawReplayClient(domain="crypto", budget_s=0.0,
                                    lookback_days=5, forward_days=REPLAY_FORWARD_DAYS)
            _h14c.raw_key = f"{_S14c}.funding"
            _miss14c = False
            try:
                _h14c.get_json("https://fapi.binance.com/fapi/v1/fundingRate",
                               {"symbol": _S14c, "startTime": _d13_0,
                                "endTime": _d13_e, "limit": 1000})
            except RawMissingError:
                _miss14c = True
            except Exception:                            # noqa: BLE001
                _miss14c = False
            print(f"  ⑭-c 反向控制②：分片截断（`ts_last` 早于请求窗口）⇒ 仍 `RawMissingError`"
                  f"（{'报缺' if _miss14c else '**没报缺**'}）：",
                  "OK" if _miss14c else "FAIL —— 截断分片被当成正常回放（= 出半截数据还报成功）")
            ok &= bool(_miss14c)

            # ⑭-d 🔴 **缺省不许变宽**（2026-11-18 23:1x lead 裁定）：前瞻是 opt-in 能力。
            #      不传 `forward_days` 的客户端（= `加密日更.py` 等既有调用方的语义）
            #      必须仍然只扫到"请求起点日"⇒ 同一份 10-18 分片、同样的 10-13 请求，
            #      **缺省客户端必须报缺**。把 __init__ 的缺省改回 `REPLAY_FORWARD_DAYS`
            #      这一项立刻红。
            _h14d = RawReplayClient(domain="crypto", budget_s=0.0, lookback_days=5)
            _h14d.raw_key = f"{_S14}.funding"
            _default_widened = False
            try:
                _h14d.get_json("https://fapi.binance.com/fapi/v1/fundingRate",
                               {"symbol": _S14, "startTime": _d13_0,
                                "endTime": _d13_e, "limit": 1000})
                _default_widened = True
            except RawMissingError:
                _default_widened = False
            except Exception:                            # noqa: BLE001
                _default_widened = True
            print(f"  ⑭-d opt-in 边界：**缺省**客户端（不传 forward_days）仍报缺"
                  f"（{'被放宽了' if _default_widened else '报缺'}）：",
                  "OK" if not _default_widened else
                  "FAIL —— 缺省就往前扫 = 静默改掉所有调用方的扫描语义（`加密日更.py` 回放切段③负例会被弄红）")
            ok &= not _default_widened

            # ---- ⑮ 🔴 2026-11-19（`DEF-20261118-06` 二次现场）：候选里同时有
            #      「更早、半截、但**罩得住窗口起点**」和「更晚、完整、起点在窗口之后」两份分片时，
            #      **必须选前者**。
            #      实测病灶：`1000BONKUSDT.funding` 请求 10-13，候选 = 10-13 那份
            #      （`10-13 00:00~10-18 13:21`，半截）+ 10-14 那份（`10-14 00:00~23:59`，完整）；
            #      旧实现"完整优先" ⇒ 选 10-14 ⇒ 游标找不到 ⇒ `RawMissingError`
            #      ⇒ 5 天重跑（10-06/10-13/10-18/10-19/10-20）仍然 606 条假缺。
            #      负例化身：把 `_match` 里的 `_cov = [_covers_start…]` 那层去掉（回到
            #      「`complete` 优先于覆盖」）⇒ 本条立刻 FAIL（实测过：去掉后 `_match` 返回 None）。
            #      ⚠️ 夹具必须**直接造 `_Page`**：走 `原始层.write` 的话 `cover_end` 取
            #      `landed_at` = 今天 ⇒ 半截那份也会被算成"完整"，夹具测不出 complete 偏好
            #      （2026-11-19 踩过：把 `pool` 改回 `usable` 仍然 PASS）。
            _S15 = "UUUUSDT"
            _d14_0 = dt_to_ms("2026-10-14 00:00:00")
            _d14_e = dt_to_ms("2026-10-14 23:59:59")
            _d18_e = dt_to_ms("2026-10-18 23:59:59")
            _h15 = RawReplayClient(domain="crypto", budget_s=0.0,
                                   lookback_days=5, forward_days=REPLAY_FORWARD_DAYS)
            _h15.raw_key = f"{_S15}.funding"
            _p15 = [
                # 更早那份：窗口 10-13..10-18、**落层时只答到 10-18 13:21**（半截）⇒ 罩得住起点
                _Page({"symbol": _S15, "startTime": _d13_0, "endTime": _d18_e,
                       "limit": 1000}, [],
                      cover_end=dt_to_ms("2026-10-18 13:21:23"), src_dir="2026-10-13"),
                # 更晚那份：单日 10-14 —— **完整**，但起点在请求窗口之后
                _Page({"symbol": _S15, "startTime": _d14_0, "endTime": _d14_e,
                       "limit": 1000}, [],
                      cover_end=dt_to_ms("2026-11-19 00:00:00"), src_dir="2026-10-14"),
            ]
            _pg15, _why15 = _h15._match(list(_p15),
                                        {"symbol": _S15, "startTime": _d13_0,
                                         "endTime": _d13_e, "limit": 1000})
            _got15 = getattr(_pg15, "src_dir", None)
            good15 = (_got15 == "2026-10-13")
            print(f"  ⑮-a 更早半截（罩住起点）vs 更晚完整（起点在后）⇒ 必须选更早那份"
                  f"（选出 {_got15} / {_why15}）：",
                  "OK" if good15 else
                  "FAIL —— 「完整优先」盖过了「罩得住窗口起点」⇒ 假缺数据 / 回放了错误的分片")
            ok &= bool(good15)
        finally:
            _R.RAW_ROOT = saved
            RAW_ENABLED = saved_enabled
    print("自检：" + ("PASS" if ok else "**有失败**"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return _self_test()
    print(__doc__)
    print("用法：_cryptosrc.py --self-test    # 原始层口径自检（不联网）")
    return 2


if __name__ == "__main__":
    import sys as _sys
    for _s in (_sys.stdout, _sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                  # noqa: BLE001
            pass
    # 本模块由 scripts\v2 目录 import（`原始层` / `原始层规则` 都在那儿）
    _sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    _sys.exit(main(_sys.argv[1:]))

