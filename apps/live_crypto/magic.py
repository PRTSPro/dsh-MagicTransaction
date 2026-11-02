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
                                                    ↓ weight_rebalance=True（每根 bar 都出决策）
                                          最新 time 那批 = {symbol: signal × weight}
```
🔴 `weight_rebalance=True` 是必须的：缺省只在**信号边沿**出决策，
而目标权重口径要**每根 bar 都有**目标（否则平不掉、调不了仓）。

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
from .intraday import _iso  # noqa: E402  —— 时间戳格式化复用同一份实现，避免两处漂移

import argparse
import functools
import json
import os
import sys
import time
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


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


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
                recs.append({
                    "ts_code": sym,
                    "time": datetime.fromtimestamp(int(b["t"]) / 1000, tz=timezone.utc)
                            .replace(tzinfo=None),
                    "open": float(b["o"]), "high": float(b["h"]),
                    "low": float(b["l"]), "close": float(b["c"]),
                    "vol": float(b.get("v") or 0.0),
                    "amount": float(b.get("amt") or 0.0),
                })
            except (KeyError, TypeError, ValueError):
                continue
    if not recs:
        return pd.DataFrame(columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount"])
    df = pd.DataFrame(recs)
    return df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)


# ────────────────────────── 目标权重：跑策略自己的 signals() ──────────────────────────

def targets_from_bars(bars_df, strategy_path: str, work_dir: Path, *,
                      allow_short: bool = True) -> dict:
    """bars → `run_to_parquet(weight_rebalance=True)` → 最新 time 那批目标权重。

    返回 `{"targets": {sym: signed_weight}, "as_of": "YYYY-MM-DDTHH:MM:SS",
           "sizing": "weight", "rows": int, "seconds": float}`。
    """
    apps = _root() / "apps"
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    import duckdb                                       # noqa: PLC0415
    from strategy.loader import load                    # noqa: PLC0415
    from strategy.runner import run_to_parquet          # noqa: PLC0415

    t0 = time.time()
    work_dir.mkdir(parents=True, exist_ok=True)
    bars_pq = str(work_dir / "bars_magic.parquet")   # DuckDB 不接受 Path 对象
    dec_pq = str(work_dir / "dec_magic.parquet")
    bars_df.to_parquet(bars_pq, index=False)

    strat = load(str(strategy_path))
    run_to_parquet(strat, bars_pq, dec_pq, allow_short=allow_short,
                   weight_rebalance=True)          # 🔴 每根 bar 都出决策

    con = duckdb.connect(":memory:")
    try:
        # 🔴 **目标权重怎么提取**（2026-10-27 实测策略输出后定，别凭直觉写）：
        #    策略 `weight_out` 的语义（`crypto_magic_r1_b.py` 的 sg2 CTE）是
        #        CASE WHEN sig=1 AND lag(sig)=0 THEN w_tgt ELSE 0.000001 END
        #    ⇒ **`1e-06` 是占位**（"这一刻没有新目标"），**不是**真实权重。
        #    而 `signal` 是**持续态**（`sig=1` 连出 N 根 = 持有中）⇒ 真正要的是：
        #      · 最新那根 `signal=1` ⇒ 目标 = 它所在信号段的 `w_tgt`（往回找最近的非占位 weight）
        #      · 最新那根 `signal=0` ⇒ 无目标（平掉）
        #    直接 `signal × weight` 相乘会把占位值当成 0.000001 的目标 ⇒ 静默建出错误仓位。
        #    ⚠️ 2026-10-27（DEF-20261027-22）：`signal=0` 必须落**显式 0.0**（平的意图），
        #       不能靠"从 targets 里消失"表达 —— 那与"缺数据"无法区分，执行层只能当全平。
        latest = con.execute(
            "SELECT max(time) FROM read_parquet(?)", [dec_pq]).fetchone()[0]
        cols = {r[0] for r in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [dec_pq]).fetchall()}
        size_col = "weight" if "weight" in cols else "frac"
        PLACEHOLDER = 1e-4        # ≤ 这个值一律视为"无目标"
        rows = con.execute(
            "WITH d AS (SELECT * FROM read_parquet(?)),\n"
            "     cur AS (SELECT ts_code, time, signal FROM d\n"
            "             WHERE time = (SELECT max(time) FROM d)),\n"
            f"    real AS (SELECT ts_code, time, {size_col} AS w FROM d\n"
            f"             WHERE abs({size_col}) > {PLACEHOLDER})\n"
            "SELECT c.ts_code, c.signal,\n"
            "       (SELECT r.w FROM real r WHERE r.ts_code = c.ts_code AND r.time <= c.time\n"
            "        ORDER BY r.time DESC LIMIT 1) AS w_src,\n"
            # 🔴 DEF-20261031-04：必须同时取**来源时刻** —— 没有它就无法判"这个权重有多老"
            #    （旧实现只取 w，导致引擎用 27h55m 前的权重建仓且无从发现）。
            "       (SELECT r.time FROM real r WHERE r.ts_code = c.ts_code AND r.time <= c.time\n"
            "        ORDER BY r.time DESC LIMIT 1) AS w_time\n"
            "FROM cur c WHERE c.signal IS NOT NULL",
            [dec_pq]).fetchall()
        n_rows = con.execute("SELECT count(*) FROM read_parquet(?)", [dec_pq]).fetchone()[0]
    finally:
        con.close()

    targets, absent = map_targets([(r[0], r[1], r[2]) for r in rows])
    # 🔴 DEF-20261031-04 新鲜度闸：来源时刻过老 ⇒ 目标置 0（见 `apply_freshness` docstring）
    w_times = {str(r[0]): r[3] for r in rows if r[3] is not None}
    # env 覆盖**只许更严**（窗口更短），与 `RiskLimits.from_env()` 同一语义：
    # 非法/空/≤0 ⇒ 回缺省；大于缺省 ⇒ 夹回缺省（否则"设成 100 年"就等于关闸）。
    try:
        _env_age = float(os.environ.get("ADATA_MAGIC_MAX_WEIGHT_AGE_S")
                         or DEFAULT_MAX_WEIGHT_AGE_S)
    except (TypeError, ValueError):
        _env_age = DEFAULT_MAX_WEIGHT_AGE_S
    if _env_age <= 0:
        _env_age = DEFAULT_MAX_WEIGHT_AGE_S
    max_age = min(_env_age, DEFAULT_MAX_WEIGHT_AGE_S)
    targets, expired = apply_freshness(targets, w_times, as_of=latest, max_age_s=max_age)
    return {"targets": targets, "absent": absent, "as_of": str(latest),
            "expired": expired, "max_weight_age_s": max_age,
            "sizing": "weight" if size_col == "weight" else "frac_legacy",
            "gross": round(sum(abs(v) for v in targets.values()), 6),
            "rows": int(n_rows), "seconds": round(time.time() - t0, 2)}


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


def _secs_between(later, earlier) -> float | None:
    """两个时间戳相差秒数；不可比 ⇒ None（**不猜**）。"""
    try:
        return float((later - earlier).total_seconds())
    except (TypeError, AttributeError, ValueError):
        return None


def apply_freshness(targets: dict[str, float], w_times: dict[str, object], *,
                    as_of, max_age_s: float = DEFAULT_MAX_WEIGHT_AGE_S
                    ) -> "tuple[dict[str, float], dict[str, dict]]":
    """目标权重的**新鲜度闸**（DEF-20261031-04）。纯函数。

    对每个**非零**目标，检查它来源的那根 bar 距 `as_of`（本轮最新 bar）多久：

    | 情形 | 产出 |
    |:--|:--|
    | 年龄 ≤ `max_age_s` | 保留原权重（ac ②"窗口内仍须按该权重执行"） |
    | 年龄 > `max_age_s` | **置 0**（ac ①"目标必须为 0"） |
    | 找不到来源时刻 | **置 0**（fail-closed：拿不到新鲜度证据就不建仓） |
    | 目标本来就是 0（显式平仓） | 原样保留 —— 平仓**不需要**新鲜度证据 |

    ⚠️ 这里改的是**目标**，不是"要不要平仓"：置 0 之后执行层会给出平仓单，
    这正是"过期信号不许继续持有"的语义。
    """
    if max_age_s is None:
        max_age_s = DEFAULT_MAX_WEIGHT_AGE_S
    if float(max_age_s) <= 0:
        # 不许"关掉闸"：这是安全边界，非法配置直接报错而不是静默放宽
        raise ValueError(f"max_weight_age_s 必须 > 0，收到 {max_age_s!r}（新鲜度闸不许关）")
    out: dict[str, float] = dict(targets)
    expired: dict[str, dict] = {}
    for sym, w in targets.items():
        if abs(float(w)) <= 1e-9:            # 显式平仓：不需要新鲜度
            continue
        t = w_times.get(sym)
        if t is None:
            out[sym] = 0.0
            expired[sym] = {"reason": "no_weight_time（拿不到来源时刻 ⇒ fail-closed 不建仓）"}
            continue
        age = _secs_between(as_of, t)
        if age is None:
            out[sym] = 0.0
            expired[sym] = {"reason": "weight_time 不可比 ⇒ fail-closed",
                            "weight_time": str(t)}
            continue
        if age > float(max_age_s):
            out[sym] = 0.0
            expired[sym] = {"weight_time": str(t), "age_s": round(age, 1),
                            "max_age_s": float(max_age_s),
                            "reason": "目标权重过期（信号太老）⇒ 置 0"}
    return out, expired


def _st_snapshot(client, *, dry: bool = False) -> None:
    """只读账户并写一条 `equity` 心跳（不下单、不碰 bar 闸）。早退路径专用。

    🔴 `dry=True` 时把 `dry` 传给台账（DEF-20261031-10）：安全态（dry_run）不许往
    **事实表**写行，否则"dry 一轮后台账行数变了"，历史脏行还会压制真实开仓。
    ⚠️ **不要**写成 `dry=not exec_on`：EXEC=off 的只读监测轮**必须**写 equity 心跳，
    否则 selfcheck C1（靠 equity 两条间隔判活）与 C3 对账会整片红。
    """
    from . import ledger as led_mod                     # noqa: PLC0415
    try:
        st = _state()
        led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
        from .account import account_snapshot                     # noqa: PLC0415

        # 心跳也走**同一口径**：读不到可信权益就**不写**（写一条 0 会把 C1 心跳判据污染成"正常"）
        acct = account_snapshot(client)
        led.snapshot_account(equity=acct["equity"], wallet=acct["wallet"],
                             available=acct["available"], unrealized=acct["unrealized"],
                             margin_used=acct["margin_used"], positions=[], dry=dry)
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
            _apps = str(_root() / "apps")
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


@_single_flight_magic
def run_round(*, env: str = "testnet", strategy_path: str | None = None,
              dry_run: bool = False, limit: int = DEFAULT_LIMIT,
              now_ms: int | None = None) -> dict:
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
    from .intraday import _iso, _reconcile, _utc_date, fetch_bars, load_spec  # noqa: PLC0415
    from .tick import _price_of, liquidity_whitelist, sync_fills       # noqa: PLC0415

    t0 = time.time()
    st = _state()
    prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip()
    limits = risk_mod.load_limits_for_trading(env)   # 与 tick/intraday 同款（含 testnet-only 守卫）
    exec_on = (os.environ.get("ADATA_CRYPTO_EXEC") or "").strip().lower() == "on"
    out: dict[str, Any] = {"schema": 1, "ok": True, "env": env, "engine": "magic",
                           "dry_run": bool(dry_run), "exec_on": exec_on,
                           "risk_profile": prof}

    spec = load_spec(strategy_path)
    out["strategy"] = spec["name"]
    out["interval"] = spec["interval"]   # 2026-10-28：日志/台账要能回答"跑的是哪个周期"
    # `budget_s=300` + `bucket=make_bucket()`：与 `intraday.py` 同款。
    # 缺省 120s 预算撑不住 40 只 klines（2026-10-27 实测：`limit=1000` 时
    # 报 `weight 令牌桶等待 117.1s 超出本轮预算（剩 33.8s）`）；
    # `make_bucket()` 在**共享出口 IP**（我们走自建 VLESS 节点）下不采信 IP 级用量校准 ——
    # 否则别人的流量会把我们的桶吃光（实测就是这个现象）。
    from .intraday import make_bucket                   # noqa: PLC0415
    client = UmClient(env=env, recv_window_ms=60_000, budget_s=300.0,
                      bucket=make_bucket())
    bars_by_sym, meta = fetch_bars(client, spec["symbols"], spec["interval"], limit=limit)
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    df = klines_to_frame(bars_by_sym, now_ms=now_ms)
    cur_bar_ms = int(df["time"].max().replace(tzinfo=timezone.utc).timestamp() * 1000) \
        if len(df) else 0
    out["bars"] = {"symbols": len(bars_by_sym), "rows": len(df),
                   "errors": meta.get("errors") or {}, "limit": limit}
    out["cur_bar"] = {"open_ms": cur_bar_ms, "iso": _iso(cur_bar_ms) if cur_bar_ms else None}

    # ── bar 幂等闸 ──
    stamp = st / "magic_last_bar"
    try:
        last = int(stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        last = 0
    if cur_bar_ms and cur_bar_ms <= last and not dry_run:
        # 🔴 **早退也要写心跳**（2026-10-27 实测）：`selfcheck` 的 C1 判「台账 `equity`
        #    两条记录的间隔」，而本函数原先在早退时不写 equity ⇒ 心跳变成**每 5 分钟一条**
        #    （只有新 bar 才写）⇒ C1 恒红（实测 273s > 180s）。
        #    代价：每轮多一次 `account()`（weight 5），60 秒一轮 ⇒ 5 weight/min，可忽略。
        _st_snapshot(client, dry=bool(dry_run))
        out.update({"skipped": True,
                    "reason": f"bar {_iso(cur_bar_ms)} 已处理（快路径：已拉 {len(df)} 根行情，未重算/未下单）"})
        out["seconds"] = round(time.time() - t0, 2)
        return out

    # ── bars 缓存（DEF-20261027-14）：窗口与"币安单次上限"解耦 ──
    #    🔴 顺序不能变：merge（落增量）→ 覆盖不足则做一次**有界** seed → read_window（覆盖不足会抛）
    cache_p = bars_cache.cache_path(st, spec["interval"])
    # 窗口需求**一处算清**（2026-10-28 P2.5）：存量 magic = `layer_event` ⇒ 仍是
    # "完整 4h 桶 ≥ 60"那条口径（逐位不变）；换成 4h/1d 策略时自动切成"bar 根数 ≥ min_bars"。
    need = bars_cache.window_need(spec["interval"], warmup_bars=spec.get("warmup_bars"),
                                 bucket_4h=(spec.get("mode") == "layer_event"))
    try:
        if not len(df) or not cur_bar_ms:
            # 🔴 **本轮一根行情都没拿到**（klines 全失败）⇒ 绝不能拿缓存里的旧 bar 出目标：
            #    那等于"用过期信号下今天的单"，比不交易危险得多（缓存上线后新增的风险面，2026-10-27 自查）。
            raise bars_cache.BarsCacheError(
                "本轮 klines 没有任何已收盘 bar（行情全失败）⇒ 拒绝拿过期 bar 出目标")
        # 🔴 **跨源对拍**（2026-10-28）：本轮 REST 的 bar vs 缓存里的同键旧值。
        #    必须在 merge **之前**（merge 是"新覆盖旧"，比完就一样了）。
        #    动机（实测）：旧镜像写进缓存的 251 行与**源字节**不符
        #    （SANDUSDT 2026-10-19 03:15 缓存 C=0.05509 vs 源 C=0.06068，差 −9.2%），
        #    而它们仍在 21 天窗口里、会污染策略目标 —— 这类污染在任何日志里都看不出来。
        _mism = bars_cache.diff_against(df, path=cache_p, symbols=spec["symbols"])
        cinfo = bars_cache.merge(df, path=cache_p, symbols=spec["symbols"], now_ms=now_ms,
                                 need=need)
        if not cinfo.get("ok"):
            # 冷启动 / 长停机：每轮只花 45s 补种子（分几轮自动补满；期间 fail-closed 不交易）
            out["cache_seed"] = bars_cache.seed(
                client, spec["symbols"], path=cache_p, now_ms=now_ms,
                days=bars_cache.KEEP_DAYS, need=need,
                time_limit_s=bars_cache.DEFAULT_SEED_TIME_LIMIT_S)
            cinfo = bars_cache.merge(df, path=cache_p, symbols=spec["symbols"], now_ms=now_ms,
                                     need=need)
        win = bars_cache.read_window(cache_p, symbols=spec["symbols"], now_ms=now_ms, need=need)
        win_max = int(win["time"].max().replace(tzinfo=timezone.utc).timestamp() * 1000)
        if win_max < cur_bar_ms:
            # 窗口最新 bar **早于**本轮行情 ⇒ 缓存没跟上（写盘/裁剪出问题）⇒ 不拿旧 bar 出目标
            raise bars_cache.BarsCacheError(
                f"缓存窗口最新 bar {_iso(win_max)} 早于本轮行情 {_iso(cur_bar_ms)} ⇒ 拒绝出目标")
    except Exception as e:                              # noqa: BLE001  —— 一律 fail-closed
        out["cache"] = {"ok": False, "bars_median": 0, "buckets_4h_median": 0.0,
                        "buckets_4h_min": 0.0, "lag_bars": -1,
                        "detail": f"{type(e).__name__}: {str(e)[:200]}"}
        print(f"[warn] bars 缓存不可用 ⇒ 本轮不下单（fail-closed，DEF-20261027-14）："
              f"{out['cache']['detail']}", file=sys.stderr)
        _st_snapshot(client, dry=bool(dry_run))         # 心跳照写（selfcheck C1 靠它）
        out.update({"skipped": True,
                    "reason": "bars 缓存/行情不可用（fail-closed：本轮不计算不下单）"})
        _append_round_log(st, out, cur_bar_ms=cur_bar_ms, exec_on=exec_on, dry_run=dry_run)
        out["seconds"] = round(time.time() - t0, 2)
        return out
    out["cache"] = {"ok": bool(cinfo.get("ok")), "rows": int(cinfo.get("rows") or 0),
                    "mismatch": _mism,
                    "bars_median": int(cinfo.get("bars_median") or 0),
                    "buckets_4h_median": float(cinfo.get("buckets_4h_median") or 0.0),
                    "buckets_4h_min": float(cinfo.get("buckets_4h_min") or 0.0),
                    "lag_bars": int(cinfo.get("lag_bars") or 0),
                    "window_bars": int(len(win)),
                    "detail": str(cinfo.get("detail") or "")[:200]}

    # 🔴 必须用**解析后的** `spec["path"]`，不能用入参 `strategy_path`：
    #    入参缺省是 None（指针/env 两层解析在 `load_spec` 里做）⇒ 传 None 会变成
    #    `load("None")` ⇒ `BadArgs: 读取策略失败 None: No such file or directory`。
    #    这个坑一直潜伏到 2026-10-28 才炸：那天把调度器里"env 提升成 --strategy"去掉后，
    #    入参第一次真的变成 None ⇒ 线上（testnet）连续报错、preflight P3/P4/P8 判 BLOCKED。
    res = targets_from_bars(win, str(spec["path"]), st / "magic_work")
    out.update({"targets": res["targets"], "as_of": res["as_of"],
                "gross": res["gross"], "targets_seconds": res["seconds"]})
    # 「策略没表态」的标的（signal IS NULL / 回溯不到真实权重）——**不是零目标**。
    # 它们若有持仓，本轮不会动（fail-closed），且这个数必须进轮明细让判据看见。
    out["targets_absent"] = {"n": len(res.get("absent") or []),
                             "symbols": (res.get("absent") or [])[:10]}
    # 🔴 DEF-20261031-04：过期权重的标的必须能被**看见**（C 类判据/告警靠这一行）
    _exp = res.get("expired") or {}
    out["targets_expired"] = {"n": len(_exp), "max_weight_age_s": res.get("max_weight_age_s"),
                              "symbols": sorted(_exp)[:10],
                              "detail": {k: _exp[k] for k in sorted(_exp)[:5]}}

    led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
    # 🔴 DEF-20261031-04 ac ④：过期目标必须**落 risk_events**（可统计、可告警），
    #    不能只体现在 `targets=0` 里 —— 否则"有多少仓位是因为信号过期才平的"永远查不到。
    for _sym, _info in _exp.items():
        try:
            led.record_risk("STALE_TARGET", str(_sym), "SELL", 0.0, dict(_info))
        except Exception:                              # noqa: BLE001  —— 落账失败不阻断本轮
            out.setdefault("warnings", []).append(f"STALE_TARGET 落账失败: {_sym}")
    # 🔴 权益读取收进 `account.account_snapshot`（2026-10-28）：读成 0 时**抛**，
    #    不让"权益 0 ⇒ 目标全 0 ⇒ 把仓位全卖光"这条静默清仓面存在。
    from .account import AccountUnavailable, account_snapshot        # noqa: PLC0415

    try:
        acct = account_snapshot(client)
    except AccountUnavailable as e:
        # 不下单、也不写 equity 心跳（本轮**没有可信权益**，写一条 0 会把 C1 心跳判据污染成"正常"）
        out.update(ok=False, code="ACCOUNT_UNAVAILABLE", reason=str(e)[:200])
        out["account"] = {"equity": None, "wallet": None, "available": None, "margin_used": None}
        out["seconds"] = round(time.time() - t0, 2)
        return out
    positions = client.position_risk()
    equity = acct["equity"]
    out["account"] = {"equity": equity, "wallet": acct["wallet"],
                      "available": acct["available"], "margin_used": acct["margin_used"]}
    led.snapshot_account(equity=equity,
                         wallet=out["account"]["wallet"],
                         available=out["account"]["available"],
                         unrealized=acct["unrealized"],
                         margin_used=out["account"]["margin_used"],
                         positions=[{"symbol": p.get("symbol"),
                                     "amt": p.get("positionAmt"),
                                     "entry_price": p.get("entryPrice"),
                                     "mark_price": p.get("markPrice"),
                                     "unrealized": p.get("unRealizedProfit"),
                                     "leverage": p.get("leverage"),
                                     "margin": p.get("positionInitialMargin")}
                                    for p in positions
                                    if float(p.get("positionAmt") or 0) != 0],
                         # DEF-20261031-10: dry_run rounds must not write fact rows
                         dry=bool(dry_run))

    tgts = res["targets"]
    if exec_on:
        px = _price_of(client, list(tgts))
        plans = ex.plan_orders(tgts, equity=equity, positions=positions,
                               price_of=px, limits=limits)
        # 流动性白名单：2026-10-27 老板拍板改口径（DEF-20261027-13）——
        # 绝对下限（倍率 × 单笔最大名义）+ **live 公开端点的真量**，不再用 testnet 假量/跨市场 top_n。
        allowed = liquidity_whitelist(client, limits, state=st)
        out["allowed_symbols"] = {"n": len(allowed), "top": sorted(allowed)[:5]}
        # `round_tag` = 本根 bar 的时刻（HHMMSS）：同一根 bar 内确定性、跨 bar 唯一
        # ⇒ 不再出现"同日两轮同标的撞 cid"（DEF-20261027-23）。
        r = ex.execute(plans, client=client, ledger=led, limits=limits,
                       utc_date=_utc_date(now_ms), dry_run=dry_run,
                       allowed_symbols=allowed,
                       round_tag=time.strftime("%H%M%S", time.gmtime(cur_bar_ms / 1000))
                       if cur_bar_ms else None)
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
                       "margin_blocked": bool(r.margin_blocked)}
        if r.margin_blocked:
            # 验收项②：全仓账户下单必须 rc≠0 —— 不许"拒了单还报绿"
            out.update(ok=False, code="MARGIN_MODE_NOT_ISOLATED",
                       reason="有标的保证金模式不是逐仓（回测按逐仓建模）⇒ 该标的单全拒")
    else:
        out["exec"] = {"note": "ADATA_CRYPTO_EXEC != on ⇒ 本轮不下单（只对账）"}

    # 🔴 DEF-20261031-08（2026-11-01）：**交易所侧兜底止损**（不依赖本进程存活）。
    #    实盘实测：5 笔订单全是 MARKET、零 STOP 单 ⇒ 容器挂了持仓裸奔。
    #    开关缺省 off（`ADATA_STOP_GUARD=on` 才真挂单）：新机制首次上线要灰度 + 部署窗口验证
    #    （ac ③「kill 容器后 30 分钟仍有兜底」只能在部署后验，本轮不部署）。
    #    ⚠️ 即使不挂单，也要把「有多少持仓没有兜底」报出来 —— 那是 ac ① 的判据入口。
    try:
        from . import protective_stops as ps_mod                    # noqa: PLC0415
        if ps_mod.guard_enabled():
            out["protective_stops"] = ps_mod.ensure(
                client, client.position_risk(),
                dry_run=bool(dry_run or not exec_on), utc_date=_utc_date(now_ms))
        else:
            _a = ps_mod.audit(client, positions)
            out["protective_stops"] = {"enabled": False,
                                       "n_positions": _a.get("n_positions"),
                                       "n_protected": _a.get("n_protected"),
                                       "unprotected": _a.get("unprotected")}
    except Exception as e:                              # noqa: BLE001  —— 兜底失败不阻断轮次
        out["protective_stops"] = {"ok": False,
                                   "error": f"{type(e).__name__}: {str(e)[:160]}"}

    syms = sorted({*(p.get("symbol") for p in positions
                     if float(p.get("positionAmt") or 0) != 0),
                   *tgts.keys(),
                   *(o.get("symbol") for o in led.recent_orders() if o.get("symbol"))})
    out["fills_sync"] = sync_fills(client, led, [s for s in syms if s], days=1)

    if not dry_run:
        stamp.write_text(str(cur_bar_ms), encoding="utf-8")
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
ROUND_LOG_MAX = 500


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
    """
    rec = {
        "ts": _iso(int(time.time() * 1000)),
        "bar": _iso(cur_bar_ms) if cur_bar_ms else None,
        "strategy": out.get("strategy"),
        "targets": len(out.get("targets") or {}),
        "gross": out.get("gross"),
        "placed": len((out.get("exec") or {}).get("placed") or []),
        "rejected": len((out.get("exec") or {}).get("rejected") or []),
        "failed": len((out.get("exec") or {}).get("failed") or []),
        # 计划层想下几单（见 `run_round` 里 `planned` 的注释）：区分"被拒"与"无事可做"。
        "planned": (out.get("exec") or {}).get("planned"),
        # 🔴 拒单**原因**（DEF-20261031-02，2026-10-31 补）：旧明细只有数字，
        #    「有目标、placed=0、rejected=4」看不出是风控哪一条挡的（这次是假急停
        #    `DAILY_LOSS_HALT`，明明白白写在 code 里却没人看得见）。
        #    只给 code 计数 + 最多 3 条样本，保持文件小（滚动 500 条）。
        "rejected_codes": _codes(out),
        "rejected_sample": [{"symbol": r.get("symbol"), "code": r.get("code"),
                             "reason": str(r.get("reason") or "")[:160]}
                            for r in ((out.get("exec") or {}).get("rejected") or [])[:3]],
        "exec_on": bool(exec_on),
        "dry": bool(dry_run or not exec_on),
        # 🔴 DEF-20261031-16 ①（2026-11-01）：**per-symbol 目标**必须留痕。
        #    旧明细只有 `"targets": 40`（标的**计数**）⇒ 任何"该平没平 / 该开没开"类判据都做不出来
        #    （C2 的 C4' magic 盲、C7 的假红都栽在这里）。三个字段分工：
        #      `targets_full`   = {symbol: 目标权重}（只记**非零**的，控制文件大小；零目标单独统计）
        #      `targets_zero`   = 显式 0.0 的标的数（"策略说要平" vs "策略没表态"靠它区分）
        #      `targets_absent_symbols` = 策略没表态的标的（数据缺失/异常，本轮不动它们）
        "targets_full": {str(k): round(float(v), 8)
                         for k, v in (out.get("targets") or {}).items()
                         if abs(float(v)) > 1e-9},
        "targets_zero": sum(1 for v in (out.get("targets") or {}).values()
                            if abs(float(v)) <= 1e-9),
        "targets_absent_symbols": ((out.get("targets_absent") or {}).get("symbols") or [])[:20],
        "targets_expired_symbols": ((out.get("targets_expired") or {}).get("symbols") or [])[:20],
        "reconcile": ((out.get("reconcile") or {}).get("verdict")
                      if isinstance(out.get("reconcile"), dict) else None),
        "cache": out.get("cache"),
    }
    path = st / "magic_rounds.jsonl"
    try:
        lines = []
        if path.exists():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        lines.append(json.dumps(rec, ensure_ascii=False))
        path.write_text("\n".join(lines[-ROUND_LOG_MAX:]) + "\n", encoding="utf-8")
    except Exception as e:                              # noqa: BLE001
        # 🔴 **不许全静默**（2026-10-27 自查）：`selfcheck` 的 C7 判据**完全依赖**这个文件，
        #    写失败若一声不响 ⇒ C7 会退化成"无明细"或"看到旧数据"。
        #    不阻断交易（明细是观测，不是业务），但必须留痕。
        print(f"[warn] magic_rounds.jsonl 写入失败：{type(e).__name__}: {e}", file=sys.stderr)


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
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    res = run_round(env=a.env, strategy_path=a.strategy,
                    dry_run=a.dry_run, limit=a.limit)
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
