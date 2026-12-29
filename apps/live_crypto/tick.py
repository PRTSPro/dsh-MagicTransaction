# -*- coding: utf-8 -*-
r"""tick.py —— 加密实盘的**一轮**：读账户 → 定目标 → 风控下单 → 写台账 → 对账 → 落裁决文件。

这是 `scheduler` 里 `_crypto_tick` 真正要调的东西（P4 接线点）。

## 目标权重从哪来（**本版的诚实边界**）

本版支持两种来源，**都不是"完整策略"**：

1. **显式目标**（`ADATA_CRYPTO_TARGETS='{"BTCUSDT":0.3,"ETHUSDT":0.2}'`）——
   用于验证执行链路是否真的能下单/成交/对账；
2. **文件目标**（`<state>/targets.json`）—— 供策略侧（生产模式）日后写进来。

⚠️ `crypto_trend_daily_v3` 这类真策略需要**加密历史数据**（`ducklake_crypto_v2`）才能算信号，
而服务器上现在只有 A 股 mini lake ⇒ **本版不接策略**。接策略 = 加密数据面落地（下一轮）。
**不许**在这里塞一个"看起来像策略"的假逻辑 —— 那会让 14 天对账监测变成对假信号的验证。

🔴 **目标缺席 ≠ 零目标**（DEF-20261027-22，2026-10-27）：上面三种来源**都拿不到**目标时，
本轮**不动任何仓位**（不是"全部平掉"）。要平某个标的，必须显式写 `{"SYMBOL": 0}`。

## 🔴 三引擎的「缺席 / 显式 0」语义（**同一张表**，DEF-20261031-12 · 2026-11-01）

| 引擎 | 入口 | 「显式 0」（策略说不要了） | 「缺席」（策略没表态 / 数据缺失） |
|:--|:--|:--|:--|
| **日频目标权重** | `tick.run_tick` →`executor.plan_orders` | **平仓**（`reduce_only` 市价减） | `skip(reason="no_target")`，**不动**；并落台账 `risk_events.TARGET_ABSENT` 计数 |
| **5m 目标权重** | `magic.run_round` →`magic.map_targets` | `targets[sym]=0.0` ⇒ **平仓** | 进 `absent` 列表 ⇒ **不动**，进轮次账本 |
| **5m 事件制** | `intraday.run_round` | 不适用（事件自带 `sl/trail/expiry`，没有"目标权重"概念） | 不适用：只吃**本根 bar 触发**的信号，没有"目标集" |

三条口径**必须一致**：缺席**永不**等于平仓（否则一次数据抖动 = 全部持仓市价平掉，2026-10-27 实测过 3 张全平单）；
显式 0 **必须**平仓（否则策略早就不想要的仓位一直挂着，日频一天只有一次机会，损失按天累积）。
⇒ 所以"策略表态集合"必须在**产物里显式给出**（`strategy_bridge.build_targets` 的 `target_symbols`），
不许让调用方拿 `dict` 的键去猜。

## 对账（14 天晋级判据的载体）

每轮都跑 `reconcile.reconcile()`，把裁决写到 `<state>/reconcile.json`
（`live_core.health` 的 H5 就判它）：
`{"zero_anomaly": true, "verdict": "ZERO_ANOMALY", "n_anomalies": 0, "ts": ...}`。
连续 14 天全 true 才允许切 `BINANCE_ENV=live`（老板 2026-10-23 定）。

用法（服务器容器内）：
    python -m live_crypto.tick --env testnet --json
    python -m live_crypto.tick --env testnet --dry-run      # 只算不发
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import executor as ex
from . import ledger as led_mod
from . import reconcile as rec_mod
from . import risk as risk_mod
from .binance_um import UmClient

# 🔴 2026-12-07：模块级 `reconfigure` 必须**容错** —— 测试夹具把 `sys.stdout` 换成
#    `io.StringIO` 时它没有该方法，此前只在「tick 从未被 import」的路径上侥幸不炸；
#    一旦有人（如 `magic._fills_sync`）在 import 期之后首次触发 tick 导入，就抛
#    `AttributeError: '_io.StringIO' object has no attribute 'reconfigure'`，
#    表现为整轮提前失败（实测 test_magic_lock 由 14/14 掉到 8/14）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or "/state")


def _utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def absent_targets(held, target_symbols) -> list[str]:
    """**持仓集 − 策略表态集** = 「消失」的标的（DEF-20261031-12 ③）。**纯函数**，可单测。

    「消失」= 策略这一轮**没提**它（不是显式 0）⇒ 本轮**不平**（`absent="skip"`），
    但这**必须能被看见**：`run_tick` 会把每一条落进 `risk_events.TARGET_ABSENT` 并计数。
    """
    ts = {str(s) for s in (target_symbols or [])}
    return sorted({str(s) for s in (held or []) if str(s) not in ts})


# ─────────────── 资金费入账（DEF-20261031-15，2026-11-01）───────────────
#
# 实盘台账此前**不计资金费**（`funding` 恒 0），而回测按真实费率表计（2026 窗口 −5,543 U）
# ⇒ 两边口径永远对不上，且 `wallet` 的本地推导（`wallet_from_flows`）少一项。
# 交易所侧 `UmClient.income(income_type="FUNDING_FEE")` 与台账侧 `Ledger.record_funding(rows)`
# 都已就绪（Lead/C2），本段只做**接线** —— 而接线最容易出的两个错是：
#   ① 每轮都拉（每 15 分钟一次 → 白烧 weight，且 7 天窗口重复拉同一批）；
#   ② 失败就把整轮 tick 打死（资金费是记账，不该阻断交易）。
# ⇒ 按 **UTC 日** 一跑（`<state>/funding_last_date`），失败只记 `out["funding"]` 不抛。

FUNDING_CURSOR_FILE = "funding_cursor"        # 上次拉取窗口的右界（毫秒 epoch）
FUNDING_DAY_FILE = "funding_last_date"        # 上次成功入账的 UTC 日（YYYYMMDD）
#: **同步水位**（毫秒 epoch）：每次 `sync_funding` 成功（含"今日已入账"的 skipped）都刷新。
#  2026-11-15 加（REQ-20261115-05）—— `selfcheck` C14 用它判"资金费同步还在跑"。
#  🔴 为什么不用 `max(funding.ts)` 当判据：**没有持仓就没有资金费流水** ⇒ 用"最后一行时间"
#     会把"空仓"误判成"停摆"（假红）。水位记的是「**拉取动作**发生过」，与有没有流水无关。
FUNDING_OK_FILE = "funding_sync_ok_at"
#: 首次运行的默认回看窗口（秒）。交易所 `income` 单窗口上限 7 天，客户端内部会自滑窗。
FUNDING_LOOKBACK_S = 7 * 86_400
#: 🔴 **每次同步都重扫的安全窗（秒）**（2026-12-12，H5 根因修复）。
#  为什么必须有它：`income` 的行在**结算之后**才可见，而行的 `time` 是**结算时刻**；
#  游标（= 上次窗口右界）一旦越过该时刻，晚到的行就永远取不回来（实测漏 18 条 / 1.0389 USDT，
#  同一结算时刻出现"部分捕获"）。重扫靠 `record_funding` 的 `(symbol,tran_id)` 去重保证幂等，
#  代价 = 每轮多取 ~35 行（1 次请求，weight 可忽略）。
#  取 7 天 = 与 lookback 同宽：容器停机/重启几天后恢复也能把停机期补回来。
FUNDING_RESCAN_S = 7 * 86_400


def _stamp_funding_ok(st: Path, now_ms: int) -> None:
    """刷新「资金费同步水位」。写不进去**不算同步失败**（只影响 C14 的可观测性）。"""
    try:
        (Path(st) / FUNDING_OK_FILE).write_text(str(int(now_ms)), encoding="utf-8")
    except OSError:
        pass


def sync_funding(client, led, st: Path, *, now_ms: int | None = None,
                 force: bool = False) -> dict:
    """把交易所的 `FUNDING_FEE` 流水入账到本地台账（**每 UTC 日一次**，可 `force`）。

    返回 `{"ok", "skipped"?, "fetched", "added", "funding_total", "window"}`；
    **失败不抛**（把错误放进 `ok=False` 的返回），由调用方决定怎么显示 ——
    资金费是记账，不该让一轮 tick 因为一条流水拉不到就整轮失败。
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    today = datetime.fromtimestamp(now / 1000, timezone.utc).strftime("%Y%m%d")
    st = Path(st)
    if not force:
        try:
            if (st / FUNDING_DAY_FILE).read_text(encoding="utf-8").strip() == today:
                _stamp_funding_ok(st, now)          # 跳过也是"同步在跑"（C14 判活，不判有没有流水）
                return {"ok": True, "skipped": True,
                        "reason": f"{today} 已入账过（每 UTC 日一次）"}
        except (OSError, ValueError):
            pass
    start = now - FUNDING_LOOKBACK_S * 1000
    try:
        cur = int((st / FUNDING_CURSOR_FILE).read_text(encoding="utf-8").strip() or 0)
        if cur > 0:
            start = cur                       # 从上次的右界续拉（不重叠、不漏）
    except (OSError, ValueError):
        pass
    # 🔴 2026-12-12（H5 根因，实测）：**游标按 `time` 推进必然漏账**。
    #    币安 `income` 的行是**结算之后**才可见的，而行的 `time` 是**结算时刻**（00/04/08/12/16/20 UTC）。
    #    旧逻辑 `start = cur`（cur = 上次拉取窗口的右界 = 上次的 now）⇒ 一旦某行在"游标已越过它"
    #    之后才出现，后续查询 `startTime = cur > 该行 time` ⇒ **永远取不回来**。
    #    实测（容器台账 2026-12-12 与交易所 `/fapi/v1/income` 逐条对差）：18 个结算时刻里
    #    **9 个全缺/部分捕获**，其中 `12-12T00:00` 交易所 4 条、台账只 2 条（**同一时刻部分捕获 = 铁证**），
    #    合计漏 **18 条 / 1.03887809 USDT** ⇒ 对账 `total_wallet_balance` delta +1.0664 > 容差 0.20 ⇒ H5 恒红。
    #    修法：**每次都重扫一个安全窗**（`FUNDING_RESCAN_S`），靠 `record_funding` 的
    #    `(symbol, tran_id)` 去重保证幂等（宁可重复拉，不许漏账 —— 与该函数既有口径一致）。
    rescan = now - FUNDING_RESCAN_S * 1000
    start = min(start, rescan)                # 取**更早**的起点 ⇒ 至少覆盖最近 FUNDING_RESCAN_S
    start = max(start, now - FUNDING_LOOKBACK_S * 1000)   # 不超过 lookback 上限
    if start > now:                           # 时钟回拨/游标写坏 ⇒ 回退到默认窗口（不撒谎）
        start = now - FUNDING_LOOKBACK_S * 1000
    out: dict = {"ok": False, "window": [start, now], "fetched": 0, "added": 0}
    try:
        rows = client.income(income_type="FUNDING_FEE", start_ms=start, end_ms=now)
        out["fetched"] = len(rows or [])
        out["added"] = int(led.record_funding(list(rows or [])))
        # 写库路径**写后读回**（已知陷阱 5：不许只信返回值）
        out["funding_total"] = led.funding_total()
        out["ok"] = True
        # 游标只在**成功**后推进 —— 失败就下次重拉同一段（宁可重复拉，不许漏账；
        # `record_funding` 按 `(symbol,tran_id)` 去重，重拉是幂等的）
        try:
            (st / FUNDING_CURSOR_FILE).write_text(str(now), encoding="utf-8")
            (st / FUNDING_DAY_FILE).write_text(today, encoding="utf-8")
            _stamp_funding_ok(st, now)
        except OSError:
            pass
    except Exception as e:                                   # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"[warn] 资金费入账失败（不影响本轮交易）：{out['error']}", file=sys.stderr)
    return out


def load_targets(state: Path) -> dict[str, float]:
    """目标权重（只返回 dict）—— `load_targets_full` 的薄封装，保留旧签名给存量调用方。"""
    return load_targets_full(state)["targets"]


def load_targets_full(state: Path) -> dict:
    """目标权重 + **来源元信息**（`{"targets", "source", "target_symbols", "zeroed", ...}`）。

    返回 `targets` 里**含显式 0**（= 策略明确"不要了"）；`target_symbols` 是策略**表态过的全集**。
    两者之差（持仓 − target_symbols）才是「缺席」——见 `run_tick` ③ 的差集计数。
    """
    meta: dict = {"source": "none", "target_symbols": [], "zeroed": []}
    raw = os.environ.get("ADATA_CRYPTO_TARGETS", "").strip()
    if raw:
        try:
            t = {str(k): float(v) for k, v in json.loads(raw).items()}
            print(f"[targets] 来源=env ADATA_CRYPTO_TARGETS，{len(t)} 只", file=sys.stderr)
            return {**meta, "targets": t, "source": "env",
                    "target_symbols": sorted(t),
                    "zeroed": sorted(k for k, v in t.items() if abs(v) <= 1e-12)}
        except (ValueError, TypeError):
            print("[warn] ADATA_CRYPTO_TARGETS 不是合法 JSON —— 忽略", file=sys.stderr)
    f = state / "targets.json"
    if f.exists():
        try:
            t = {str(k): float(v) for k, v in json.loads(f.read_text(encoding="utf-8")).items()}
            print(f"[targets] 来源={f}，{len(t)} 只", file=sys.stderr)
            return {**meta, "targets": t, "source": f"file:{f}",
                    "target_symbols": sorted(t),
                    "zeroed": sorted(k for k, v in t.items() if abs(v) <= 1e-12)}
        except (OSError, ValueError, TypeError):
            print(f"[warn] {f} 读不懂 —— 忽略", file=sys.stderr)
    # 策略来源（2026-10-28 P3）：**活跃指针 > env > 无**。指针坏了 ⇒ 不出目标（fail-closed），
    # 而且**不回落 env** —— 否则"部署没传完"会变成"悄悄跑成另一支"。
    sp = ""
    src_txt = "env"
    try:
        from . import active as _active
        doc = _active.load_pointer(state)
        if doc is not None:
            sp = str(_active.validate(doc, state_dir=state))
            src_txt = "活跃指针"
        else:
            sp = os.environ.get("ADATA_CRYPTO_STRATEGY_FILE", "").strip()
    except Exception as e:                                  # noqa: BLE001
        print(f"[warn] 活跃指针不可用：{type(e).__name__}: {str(e)[:200]}"
              f" —— 本轮**不动任何仓位**（不回落 env，2026-10-28 验收 D2）", file=sys.stderr)
        return {**meta, "targets": {}}
    if sp:
        try:
            from . import strategy_bridge as sb
            r = sb.build_targets(strategy_path=sp, end=os.environ.get(
                "ADATA_CRYPTO_STRATEGY_END", "20991231"),
                work_dir=state / "strat_work")
            print(f"[targets] 来源=策略（{src_txt}）{Path(sp).name} as_of={r['as_of']} "
                  f"持仓 {r['n_positions']} 只 Σ|w|={r['gross']} "
                  f"显式平仓 {len(r.get('zeroed') or [])} 只 "
                  f"(bars {r['bars_rows']}/{r['seconds']}s)", file=sys.stderr)
            return {**meta, "targets": dict(r["targets"]), "source": f"strategy:{src_txt}",
                    "strategy": Path(sp).name, "as_of": r.get("as_of"),
                    "target_symbols": list(r.get("target_symbols") or sorted(r["targets"])),
                    "zeroed": list(r.get("zeroed") or [])}
        except Exception as e:                              # noqa: BLE001
            print(f"[warn] 策略出目标失败：{type(e).__name__}: {str(e)[:200]}"
                  f" —— 本轮**不动任何仓位**（缺目标 ≠ 零目标，DEF-20261027-22）",
                  file=sys.stderr)
            return {**meta, "targets": {}, "source": "strategy:error"}
    print("[targets] **没有任何目标来源** ⇒ 本轮不动任何仓位（缺目标 ≠ 零目标；"
          "要平仓请显式给 `{\"SYMBOL\": 0}`）", file=sys.stderr)
    return {**meta, "targets": {}}


def _price_of(client: UmClient, symbols: list[str]) -> dict[str, float]:
    """每个标的的最新价（用 `positionRisk.markPrice`；缺失再问 `ticker`）。"""
    out: dict[str, float] = {}
    for p in client.position_risk():
        s = p.get("symbol")
        if s:
            try:
                out[s] = float(p.get("markPrice") or 0)
            except (TypeError, ValueError):
                pass
    for s in symbols:
        if out.get(s):
            continue
        try:
            j = client._request("GET", "/fapi/v1/ticker/price", [("symbol", s)])  # noqa: SLF001
            px = j.get("price") if isinstance(j, dict) else None
            if px:
                out[s] = float(px)
        except Exception:                                     # noqa: BLE001
            pass
    return out


def top_liquid_symbols(client: UmClient, n: int) -> frozenset[str]:
    """**流动性前 N** 白名单：按 `/fapi/v1/ticker/24hr` 的 `quoteVolume`（24h 成交额）降序取前 `n`。

    为什么不读 lake：服务器上暂时没有 `ducklake_crypto_v2`（加密数据面未落地，下一轮）；
    交易所自身的 24h 成交额是**同一语义**且零额外成本。
    ⚠️ 与策略侧的"20 日滚动均额"不完全等价（窗口不同）—— 风控白名单只用于**挡住冷门标的**，
    不参与选股；接策略时应换成库内口径（写进 DEF 待办）。
    """
    try:
        rows = client._request("GET", "/fapi/v1/ticker/24hr", [])   # noqa: SLF001
    except Exception:                                             # noqa: BLE001
        return frozenset()                                        # 拿不到 ⇒ 空集 ⇒ 全拒（fail-closed）
    if not isinstance(rows, list):
        rows = [rows] if isinstance(rows, dict) else []
    def vol(r: dict) -> float:
        try:
            return float(r.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            return 0.0
    usdt = [r for r in rows if str(r.get("symbol", "")).endswith("USDT")]
    usdt.sort(key=vol, reverse=True)
    return frozenset(r["symbol"] for r in usdt[:n] if r.get("symbol"))


# ────────────────── 流动性白名单（2026-10-27 老板拍板改口径，DEF-20261027-13）──────────────────
#
# ## 为什么不再用 `top_liquid_symbols` 当唯一口径
#
# 旧口径 = `/fapi/v1/ticker/24hr` 跨**全市场**取前 `top_n` 名。两个坑（实测）：
#   ① 服务器跑 **testnet**，而 testnet 的 `quoteVolume` 是**假量**（BTCUSDT 报 1.07 万亿 USDT/24h，
#      前 10 里混着 QUSDT/AINUSDT/BULLAUSDT 这类 testnet 专有标的）⇒ 白名单等于"随机 30 只"；
#   ② 即便换成真实量，"跨 751 只 USDT 永续取前 30"（第 30 名 ≈ 234M USDT/日）对**40 只加密池**
#      也**过窄**：池内只有 6 只进得去（DOGE 第 37、LINK 58、GMT 504）⇒ 策略大部分腿不可交易。
#
# ## 新口径（老板 2026-10-27 明确同意）
#
# **绝对下限 = 倍率 × 单笔最大名义**（缺省 20 × 10000 = 200000？见下），量能取 **live 公开端点**：
#   · 下限 = `ADATA_LIQUIDITY_FLOOR_MULT`（缺省 20）× `limits.max_notional`；
#     语义 = "单笔最大名义只占它 1/20 日成交额以内"（我们 5000 权益、单笔 ≤ 4500 ⇒ 门槛 90k USDT/日，
#     池内 30+ 只达标；GMT/SNX/MASK 这类日成交 < 5M 的仍会被挡 —— 挡的是**真垃圾**，不是中尾巴）。
#   · 量能来源 **live 公开端点**（`https://fapi.binance.com/fapi/v1/ticker/24hr`，无鉴权只读）：
#     本地库没有 5m/24h 口径，交易所公开端点是同一语义且零成本。
#     拿不到 ⇒ 回退到 ≤ `ADATA_LIQUIDITY_STALE_MAX_S`（缺省 6h）的**上一次真量缓存**；
#     还是没有 ⇒ **空集 ⇒ 全部拒单（fail-closed）**。
#   · 旧口径保留可回切：`ADATA_LIQUIDITY_RULE=top_n`（此时仍可 `ADATA_LIQUIDITY_SOURCE=env` 走原路径）。
#
# ⚠️ 这属"改生产风控约束"（红线③）：本文件的口径变更**经老板 2026-10-27 明确同意**，
#    变更留痕见缺陷单 `工作区\缺陷单\20261027-13\` 与本轮报告。

LIQ_RULE_DEFAULT = "min_quote_volume"      # min_quote_volume | top_n
LIQ_STATE_FILE = "liquidity.json"          # 每轮落盘（供 selfcheck C8 判"持仓掉出白名单"）
LIQ_VOL_CACHE_FILE = "liquidity_volumes.json"
LIVE_BASE_URL = "https://fapi.binance.com"


def _liq_env_float(name: str, default: float, *, lo: float = 0.0) -> float:
    try:
        v = float(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default
    return v if v >= lo else default


def liq_rule(limits) -> dict:
    """白名单口径（纯配置解析，不联网）：`{"rule", "floor", "source", "ttl_s", "stale_max_s"}`。

    ## 下限怎么算（这是本条口径的**唯一可调点**，改它 = 改风控，要留痕）

    `floor = ADATA_LIQUIDITY_FLOOR_MULT（缺省 20） × ADATA_LIQUIDITY_ORDER_NOTIONAL（缺省 2250）`
    = **45000 USDT/日**；也可直接给绝对值 `ADATA_LIQUIDITY_FLOOR_USDT`。

    * 2250 = 本策略单笔最大名义（`0.45 × 权益 5000`，见策略文件 CONFIG["params"] 的 `ub_w/lb_w` 与恐慌腿 0.45）；
    * 语义 = "单笔最大名义只占它 1/20 日成交额以内" ⇒ 挡住的是**真垃圾/停牌**（<45k/日），
      不是"中尾巴"。⚠️ 权益放大 ≥2 倍、或换更激进的策略时，记得同步
      `ADATA_LIQUIDITY_ORDER_NOTIONAL`（或直接设 `FLOOR_USDT`），否则下限会偏松。
    """
    rule = (os.environ.get("ADATA_LIQUIDITY_RULE") or LIQ_RULE_DEFAULT).strip().lower()
    if rule not in ("min_quote_volume", "top_n"):
        rule = LIQ_RULE_DEFAULT
    mult = _liq_env_float("ADATA_LIQUIDITY_FLOOR_MULT", 20.0, lo=1.0)
    order_notional = _liq_env_float("ADATA_LIQUIDITY_ORDER_NOTIONAL", 2250.0, lo=1.0)
    floor_abs = os.environ.get("ADATA_LIQUIDITY_FLOOR_USDT")
    if floor_abs not in (None, ""):
        floor = _liq_env_float("ADATA_LIQUIDITY_FLOOR_USDT", mult * order_notional, lo=1.0)
    else:
        floor = float(mult) * float(order_notional)
    source = (os.environ.get("ADATA_LIQUIDITY_SOURCE") or
              ("live" if rule == "min_quote_volume" else "env")).strip().lower()
    if source not in ("live", "env"):
        source = "live"
    return {"rule": rule, "floor": floor,
            "floor_mult": float(mult), "order_notional": float(order_notional),
            "source": source,
            "ttl_s": _liq_env_float("ADATA_LIQUIDITY_TTL_S", 3600.0, lo=60.0),
            "stale_max_s": _liq_env_float("ADATA_LIQUIDITY_STALE_MAX_S", 21600.0, lo=60.0)}


def filter_by_floor(volumes: dict, floor: float) -> frozenset[str]:
    """纯函数：24h 成交额 ≥ floor 的**真实存在**的 USDT 永续集合（`volumes` 里没有的标的不在内）。"""
    out = set()
    for sym, v in (volumes or {}).items():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if sym and str(sym).endswith("USDT") and fv >= float(floor):
            out.add(str(sym))
    return frozenset(out)


def pick_top_n(volumes: dict, n: int) -> frozenset[str]:
    """纯函数：按 24h 成交额降序取前 n（旧口径，`ADATA_LIQUIDITY_RULE=top_n` 时用）。"""
    items = sorted(((s, float(v)) for s, v in (volumes or {}).items()
                    if str(s).endswith("USDT")), key=lambda x: -x[1])
    return frozenset(s for s, _ in items[:max(0, int(n))])


def quote_volumes(client: UmClient | None, *, source: str) -> dict[str, float]:
    """拿 `{symbol: 24h quoteVolume}`。

    `source="live"` ⇒ **新建**一个指向 live 公开端点的只读客户端（**不签名、不要 key**）；
    `source="env"` ⇒ 用调用方给的交易环境客户端（旧行为）。
    拿不到返回 `{}`（由调用方决定回退/拒单），**不抛**。
    """
    rows = None
    errors = []
    targets = []
    if source == "live":
        try:
            from .intraday import make_bucket                  # noqa: PLC0415  防循环导入
            live = UmClient(env="live", base_url=LIVE_BASE_URL, recv_window_ms=60_000,
                            budget_s=60.0, bucket=make_bucket())
            live.ban_guard = False          # 公开只读：不参与跨进程封禁（那是交易侧的额度）
            targets.append(live)
        except Exception as e:                                  # noqa: BLE001
            errors.append(f"建 live 客户端失败：{type(e).__name__}: {e}")
    if client is not None:
        targets.append(client)          # live 失败时用交易环境兜一次（旧路径/同源口径）
    for cl in targets:
        try:
            rows = cl._request("GET", "/fapi/v1/ticker/24hr", [],     # noqa: SLF001
                               signed=False, weight=40)
            if rows:
                break
        except Exception as e:                                  # noqa: BLE001
            errors.append(f"{getattr(cl, 'env', '?')}: {type(e).__name__}: {str(e)[:80]}")
            rows = None
    if not rows:
        return {}
    if not isinstance(rows, list):
        rows = [rows] if isinstance(rows, dict) else []
    out: dict[str, float] = {}
    for r in rows:
        sym = str(r.get("symbol") or "")
        if not sym.endswith("USDT"):
            continue
        try:
            out[sym] = float(r.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            continue
    return out


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json_atomic(p: Path, obj: dict) -> None:
    """原子落盘（临时文件 + os.replace）；写失败**不抛**（白名单是观测+风控输入，失败由 C8 判红）。"""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def liquidity_whitelist(client: UmClient | None, limits, *, state: Path | None = None,
                        now_ts: float | None = None) -> frozenset[str]:
    """当期流动性白名单（并落 `<state>/liquidity.json` 供 selfcheck C8 用）。

    回退链：live 实时量 → ≤stale_max_s 的缓存量 → 空集（fail-closed）。
    """
    cfg = liq_rule(limits)
    st = state if state is not None else _state()
    now_ts = time.time() if now_ts is None else float(now_ts)
    vol_file = st / LIQ_VOL_CACHE_FILE
    cache = _read_json(vol_file)
    volumes: dict = {}
    source_used = ""
    fail = None

    if cfg["rule"] == "top_n":
        volumes = quote_volumes(client, source=cfg["source"])
        source_used = cfg["source"]
        allowed = pick_top_n(volumes, int(getattr(limits, "top_n", 30)))
    else:
        fresh = False
        cached = cache.get("volumes") if isinstance(cache.get("volumes"), dict) else {}
        age = now_ts - float(cache.get("ts_epoch") or 0)
        if cached and age <= cfg["ttl_s"]:
            volumes, source_used, fresh = cached, f"cache({age:.0f}s)", True
        else:
            volumes = quote_volumes(client, source=cfg["source"])
            if volumes:
                source_used = cfg["source"]
                _write_json_atomic(vol_file, {"ts_epoch": now_ts, "source": cfg["source"],
                                              "n": len(volumes), "volumes": volumes})
            elif cached and age <= cfg["stale_max_s"]:
                volumes, source_used = cached, f"stale-cache({age/3600:.1f}h)"
                fail = "live 取量失败，回退过期缓存"
            else:
                fail = "live 取量失败且无可用缓存 ⇒ 空集（fail-closed）"
        allowed = filter_by_floor(volumes, cfg["floor"])

    # W83 F4（2026-12-29 老板令）：g1 专属档的流动性白名单豁免（其它档为空）—— 并进 allowed
    #   并在 liquidity.json 显式留 exempt，避免"为什么这只不在量排名里却能下单"不可见。
    _exempt = tuple(str(s) for s in (getattr(limits, "liquidity_exempt", ()) or ()))
    if _exempt:
        allowed = frozenset(set(allowed) | {s for s in _exempt if s})

    _write_json_atomic(st / LIQ_STATE_FILE, {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "ts_epoch": now_ts,
        "rule": cfg["rule"], "source": source_used, "floor": cfg["floor"],
        "floor_mult": cfg["floor_mult"], "max_notional": float(limits.max_notional),
        "n_volumes": len(volumes), "n_allowed": len(allowed),
        "allowed": sorted(allowed), "exempt": sorted(_exempt), "fail": fail,
    })
    if fail:
        print(f"[warn] 流动性白名单：{fail}", file=sys.stderr)
    return allowed


#: 本系统挂的条件单 `clientAlgoId` 前缀。**唯一真相**在 `magic.SIGNAL_STOP_CID_PREFIX`；
#: 这里复制一份是为了不引入 `tick → magic` 的导入方向（magic 链路重、历史上踩过导入顺序）。
#: 漂移会被 `tests\test_algo_fill_resolve.py` 断言测红（两者必须相等）。
ALGO_CID_PREFIX = "mxsl"


def _iso_ms(ms: Any) -> str | None:
    """毫秒时间戳 → `%Y-%m-%dT%H:%M:%S`（UTC）；拿不到/≤0 返回 `None`（**不编数**）。"""
    try:
        n = int(ms)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return datetime.fromtimestamp(n / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def resolve_algo_fills(client, led, rows: list[dict], *,
                       prefix: str = ALGO_CID_PREFIX) -> dict:
    """把「**条件单触发**产生的成交」归回我方 `orders`（DEF-20261113-06，**fail-closed**）。

    ## 病灶

    止损 = `magic.sync_signal_stops` 挂的 `closePosition=true` 条件单（2026-11-11 老板令）。
    触发时是**交易所**生成真实订单，我们没发单 ⇒ `orders` 没有行 ⇒ `userTrades` 里
    `clientOrderId` 恒空 ⇒ `fills.client_order_id` 永远填不上 ⇒ 对账判 `EXTRA_ORDER`
    （"有人绕过引擎"）。R4 那条缺口即此（见 `C13上线与演练_20261113.md` §未验证）。

    ## 判据（三条全过才算"我们的"，缺一条就留空）

    1. 条件单里 `actualOrderId` **非空**，且 `int(actualOrderId)` 等于某笔待归成交的 `orderId`；
    2. `clientAlgoId` **带我方前缀**（`mxsl-…`）—— 证明这张条件单是我们挂的；
    3. 台账补记成功（`ledger.record_algo_fill_order` 不抛）。

    ⇒ 任何一条不成立 ⇒ **不改 `client_order_id`** ⇒ 对账照旧报 `EXTRA_ORDER`。
    这就是"对不上不许静默放过"：宁可多报一条孤儿单，也不许把来源不明的成交写成我方的。

    只对**没有 cid 的成交涉及到的符号**发查询（正常轮次 0 次），避免每轮 57 次全量扫。
    """
    res: dict = {"algo_resolved": 0, "algo_claimed": [], "algo_errors": []}
    unresolved: dict[str, set[int]] = {}
    for r in rows:
        if r.get("client_order_id"):
            continue
        try:
            oid = int(r.get("order_id") or 0)
        except (TypeError, ValueError):
            continue
        if oid <= 0:
            continue
        unresolved.setdefault(str(r.get("symbol") or ""), set()).add(oid)
    if not unresolved:
        return res

    for sym in sorted(unresolved):
        want = unresolved[sym]
        try:
            # 🔴 **不传时间窗**：条件单可能几天前就挂着、今天才触发（`startTime` 过滤的是
            #    创建时间，会把老单排除掉）。只对"有未归成交"的符号查，代价可控。
            algs = client.all_algo_orders(sym, limit=200) or []
        except Exception as e:                                  # noqa: BLE001
            res["algo_errors"].append(f"{sym}: {type(e).__name__}: {str(e)[:120]}")
            continue
        for a in algs:
            if not isinstance(a, dict):
                continue
            aoid_raw, cid = a.get("actualOrderId"), str(a.get("clientAlgoId") or "")
            if not aoid_raw or not cid.startswith(prefix):
                continue
            try:
                aoid = int(aoid_raw)
            except (TypeError, ValueError):
                continue
            if aoid not in want:
                continue
            grp = [r for r in rows if int(r.get("order_id") or 0) == aoid]
            qty = sum(float(r.get("qty") or 0) for r in grp)
            quote = sum(float(r.get("quote_qty") or 0) for r in grp)
            price = (quote / qty) if qty else None
            side = str((grp[0].get("side") if grp else a.get("side")) or "").upper()
            try:
                led.record_algo_fill_order(
                    cid, aoid, symbol=str(a.get("symbol") or sym), side=side,
                    qty=qty, price=price, order_type=str(a.get("orderType") or "STOP_MARKET"),
                    reduce_only=bool(a.get("reduceOnly", True)),
                    intent_ts=_iso_ms(a.get("createTime")),
                    result_ts=_iso_ms(a.get("triggerTime")) or (
                        grp[0].get("ts") if grp else None),
                    raw=a)
            except Exception as e:                              # noqa: BLE001
                res["algo_errors"].append(f"{sym}#{aoid}: {type(e).__name__}: {str(e)[:120]}")
                continue                                      # 补记失败 ⇒ 留空（fail-closed）
            for r in grp:
                r["client_order_id"] = cid
            res["algo_resolved"] += 1
            res["algo_claimed"].append({"symbol": sym, "order_id": aoid,
                                        "client_order_id": cid, "qty": qty, "price": price})
    return res


def sync_fills(client: UmClient, led, symbols: list[str], days: int = 1) -> dict:
    """把**交易所成交**拉回本地台账（对账的另一半）。

    🔴 为什么每轮必做（2026-10-23 首单实测）：不拉成交时本地 `fills` 是空的，
    对账立刻报 `EXTRA_ORDER（交易所有这笔成交，本地没有）` —— 而那不是"对不上"，
    是**我根本没记**。台账的成交侧必须**以交易所 userTrades 为唯一事实源**。

    ⚠️ `userTrades` 响应**没有 clientOrderId**（官方字段集），所以回填时用
    `orderId → orders.exch_order_id` 反查我们的 cid；反查不到就留空（对账会按
    `order_id+trade_id` 配对，也能对上）。
    """
    # 🔴 2026-12-27（W56）：`userTrades.endTime` 必须用**交易所对齐时钟**（`client.now_ms()`），
    #    不能用本地墙钟。实测 testnet 服务器比本地快 ~56.7s（`time_sync.offset_ms=56772`）：
    #    刚成交的 fill 其 `time` 是交易所时钟（领先本地 57s），而 `end=本地 now` 会把它排除在
    #    userTrades 查询窗口之外 ⇒ 下单当轮的 `_fills_sync` 漏掉这笔成交 ⇒ 对账立刻报
    #    POSITION_MISMATCH / total_wallet 假红（2026-12-27 16:02 首笔真减档实测踩到：
    #    fill ts 16:03:19(exchange) vs 本地 16:02:23；下一分钟 tick 才补上）。
    _fn = getattr(client, "now_ms", None)
    try:
        end = int(_fn()) if callable(_fn) else int(time.time() * 1000)
    except Exception:                                          # noqa: BLE001
        end = int(time.time() * 1000)
    start = end - int(days) * 86_400_000
    by_order: dict[int, str] = {}
    try:
        for o in led.recent_orders():
            if o.get("exch_order_id"):
                by_order[int(o["exch_order_id"])] = str(o.get("client_order_id"))
    except Exception:                                          # noqa: BLE001
        pass
    rows: list[dict] = []
    for s in symbols:
        try:
            for t in client.user_trades(s, start_ms=start, end_ms=end):
                ts_ms = t.get("time")
                rows.append({
                    "trade_id": int(t["id"]),
                    "order_id": int(t.get("orderId") or 0),
                    "client_order_id": by_order.get(int(t.get("orderId") or 0)),
                    "symbol": t.get("symbol"), "side": t.get("side"),
                    "price": t.get("price"), "qty": t.get("qty"),
                    "quote_qty": t.get("quoteQty"), "fee": t.get("commission"),
                    "fee_asset": t.get("commissionAsset"),
                    "realized_pnl": t.get("realizedPnl"), "is_maker": t.get("maker"),
                    "ts": (datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
                           .strftime("%Y-%m-%dT%H:%M:%S") if ts_ms else None),
                })
        except Exception as e:                                 # noqa: BLE001
            print(f"[warn] 拉 {s} 成交失败：{type(e).__name__}: {str(e)[:120]}",
                  file=sys.stderr)
    # 🔴 条件单触发的成交：先补记 `orders`（拿 `actualOrderId` ↔ `clientAlgoId`）再入库，
    #    这样 `fills.client_order_id` 能同批填上（DEF-20261113-06）。
    #    反查**绝不许**打断成交入库：任何异常只记进 `algo_errors`（fail-closed 到"照旧报孤儿单"）。
    try:
        algo = resolve_algo_fills(client, led, rows)
    except Exception as e:                                      # noqa: BLE001
        algo = {"algo_resolved": 0, "algo_claimed": [],
                "algo_errors": [f"resolve_algo_fills: {type(e).__name__}: {str(e)[:120]}"]}
    added = led.record_fills(rows)
    return {"symbols": len(symbols), "fetched": len(rows), "added": added, **algo}


def _local_equity(led, positions: list[dict]) -> dict:
    """本地推导权益（对账"本地那一侧"）—— 与 `intraday.local_equity()` 同一份口径。

    `wallet = 基线 + Σ已实现盈亏 − Σ手续费 − Σ资金费`（本地 `wallet_flows()`），
    `unrealized = Σ qty × (mark − entry)`（本地持仓量 × 交易所标记价），
    结果带 `equity_basis="ledger"` ⇒ `reconcile` 知道这一侧**独立于**交易所读数。
    """
    from .account import local_equity_snapshot, unrealized_from_positions, wallet_from_flows

    flows = led.wallet_flows()
    try:
        base = float((led.last_equity() or {}).get("wallet") or 0.0)
    except Exception:                                        # noqa: BLE001
        base = 0.0
    wallet = wallet_from_flows(baseline=base,
                               realized_pnl=flows.get("realized_pnl", 0.0),
                               commission=flows.get("commission", 0.0),
                               funding=flows.get("funding", 0.0))
    unreal = unrealized_from_positions([
        {"qty": p.get("positionAmt"), "mark_price": p.get("markPrice"),
         "entry_price": p.get("entryPrice")} for p in (positions or [])])
    return local_equity_snapshot(wallet=wallet, unrealized=unreal)


def run_tick(*, env: str = "testnet", dry_run: bool = False, state: Path | None = None,
             targets: dict[str, float] | None = None, reconcile_trades_days: int = 1) -> dict:
    """跑一轮。返回结构化结果（人读由 CLI 渲染，机器读 `--json`）。"""
    t0 = time.time()
    st = state or _state()
    st.mkdir(parents=True, exist_ok=True)
    utc_date = _utc_date()
    # 🔴 可下单限额 = from_env + testnet-only 守卫（DEF-20261027-20：三入口统一走这一处，
    #    否则 `intraday` 档的 5x/3.80 只在 intraday 引擎上受守卫，magic/daily 静默放行）。
    limits = risk_mod.load_limits_for_trading(env)

    # 0) 执行开关：**未显式打开就只跑对账，不下单**（默认安全）
    exec_on = os.environ.get("ADATA_CRYPTO_EXEC", "off").strip().lower() in ("1", "true", "on", "yes")
    out: dict = {"env": env, "utc_date": utc_date, "exec_on": exec_on, "dry_run": dry_run}

    # recvWindow 取**官方上限 60000ms**（2026-10-23 实测：走代理 RTT 240~430ms 偶发抖到秒级，
    # 用缺省 10000 会间歇性被打成 `-1021 INVALID_TIMESTAMP`）。正式环境仍每轮重新 sync_time。
    client = UmClient(env=env, recv_window_ms=60_000)
    if not client.has_credentials:      # `binance_um.UmClient` 里它是 @property（不是方法）
        return {"ok": False, "code": "NO_CREDENTIALS",
                "message": "缺 BINANCE_API_KEY/SECRET（只从环境变量读）", **out}
    tsv = client.sync_time()
    out["time_sync"] = {"offset_ms": round(tsv.offset_ms, 1), "rtt_ms": round(tsv.rtt_ms, 1)}

    # 台账是**文件**不是目录：`<state>/ledger.duckdb`（`Ledger` 收的是 .duckdb 路径）
    led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
    acct = client.account()
    positions = client.position_risk()
    # 权益读取走唯一实现（读成 0 时它抛，绝不返回 0 让上层清仓）——
    # 2026-10-28 收拢：原先这里与 magic/intraday 各写一遍。
    from .account import AccountUnavailable, account_snapshot        # noqa: PLC0415

    try:
        snap = account_snapshot(client)
    except AccountUnavailable as e:
        return {"ok": False, "code": "ACCOUNT_UNAVAILABLE", "reason": str(e)[:200], **out}
    equity = snap["equity"]
    wallet = float(acct.get("totalWalletBalance") or 0)
    avail = float(acct.get("availableBalance") or 0)
    unreal = float(acct.get("totalUnrealizedProfit") or 0)
    margin_used = float(acct.get("totalPositionInitialMargin") or 0)
    out["account"] = {"equity": equity, "wallet": wallet, "available": avail,
                      "unrealized": unreal, "margin_used": margin_used}
    led.snapshot_account(equity=equity, wallet=wallet, available=avail,
                         unrealized=unreal, margin_used=margin_used,
                         positions=[{"symbol": p.get("symbol"),
                                     "amt": p.get("positionAmt"),
                                     "entry_price": p.get("entryPrice"),
                                     "mark_price": p.get("markPrice"),
                                     "unrealized": p.get("unRealizedProfit"),
                                     "leverage": p.get("leverage"),
                                     "margin": p.get("positionInitialMargin")}
                                    for p in positions
                                    if float(p.get("positionAmt") or 0) != 0])

    # 1) 目标 → 计划 → 执行（exec 开关关闭时跳过下单，只做对账）
    if targets is not None:
        tgts, tmeta = dict(targets), {"source": "explicit", "target_symbols": sorted(targets),
                                      "zeroed": []}
    else:
        _full = load_targets_full(st)
        tgts, tmeta = dict(_full["targets"]), _full
    out["targets"] = tgts
    out["targets_meta"] = tmeta
    # 🔴 ③（DEF-20261031-12）：**目标集 − 持仓集** 的差集 = 策略"消失"的标的。
    #    这里的每一只都**不会被平**（`plan_orders(absent="skip")` 的语义 = 不动），
    #    所以必须**落台账 + 计数** —— 否则"该平没平"在系统里完全看不见（一天一次机会，按天累积）。
    _held = sorted({str(p.get("symbol")) for p in positions
                    if p.get("symbol") and float(p.get("positionAmt") or 0) != 0})
    _nospk = set(tmeta.get("target_symbols") or [])
    absent = absent_targets(_held, _nospk)
    out["targets_absent"] = {"n": len(absent), "symbols": absent,
                             "semantics": "skip（缺席 ≠ 平仓；要平仓请显式给 0）",
                             "target_source": tmeta.get("source")}
    for _s in absent:
        try:
            led.record_risk(
                "TARGET_ABSENT", _s, "SKIP", 0.0,
                {"why": "持仓不在策略表态集合里 ⇒ 本轮不平（absent 语义）",
                 "target_source": tmeta.get("source"),
                 "target_symbols_n": len(_nospk), "utc_date": utc_date},
                # 🔴 Lead 2026-11-01：`risk_events` 是**事实表**，dry/EXEC=off 轮写了就是虚假事实
                #    （acceptance ② 要求"dry 一轮后台账任何表行数都不变"）⇒ 必须传 dry。
                #    ⚠️ 与 `snapshot_account` 相反：那个是**心跳**，dry 时不传 dry
                #    （EXEC=off 的只读监测轮也要有心跳，否则 C1/C3 一起红）。
                dry=bool(dry_run))
        except Exception:                                   # noqa: BLE001 —— 台账写不进去不阻断交易
            pass
    if absent:
        print(f"[targets] ⚠ {len(absent)} 只持仓**不在策略表态集合**里 ⇒ 本轮不动：{absent[:8]}"
              f"（缺席 ≠ 平仓；已落台账 risk_events.TARGET_ABSENT）", file=sys.stderr)
    if exec_on:
        px = _price_of(client, list(tgts))
        # `absent="skip"` **显式写出来**（不靠缺省）：缺席⇒不动；显式 0⇒平仓。见模块头语义表。
        plans = ex.plan_orders(tgts, equity=equity, positions=positions,
                               price_of=px, limits=limits, absent="skip")
        # 2026-10-27 口径变更（DEF-20261027-13）：绝对下限 + live 真量，见 liquidity_whitelist()
        allowed = liquidity_whitelist(client, limits, state=st)
        out["allowed_symbols"] = {"n": len(allowed), "top": sorted(allowed)[:5]}
        res = ex.execute(plans, client=client, ledger=led, limits=limits,
                         utc_date=utc_date, dry_run=dry_run, allowed_symbols=allowed,
                         round_tag=time.strftime("%H%M%S"))
        out["exec"] = {"summary": res.summary(), "placed": res.placed,
                       "rejected": res.rejected, "failed": res.failed,
                       "skipped": res.skipped}
        if res.lev_errors:
            out["exec"]["lev_errors"] = res.lev_errors
    else:
        out["exec"] = {"summary": {"placed": 0, "rejected": 0, "failed": 0,
                                   "skipped": 0, "seconds": 0.0},
                       "note": "ADATA_CRYPTO_EXEC != on ⇒ 本轮不下单（只对账）"}

    # 1.5) **拉成交回台账**（对账的另一半；无论是否下单都做 —— 手工单也要能对上）
    syms = sorted({*(p.get("symbol") for p in positions if float(p.get("positionAmt") or 0) != 0),
                   *tgts.keys(),
                   *(o.get("symbol") for o in led.recent_orders() if o.get("symbol"))})
    out["fills_sync"] = sync_fills(client, led, [s for s in syms if s], days=1)

    # 2) 对账（**每轮都做**，与是否下单无关 —— 手工操作也要能对上）
    #
    # 🔴 三项的**独立价值不同**（2026-10-23 定，别混）：
    #   · orders / trades = **过程账**：本地记的必须与交易所一致 ⇒ 有独立信息价值（真对账）；
    #   · positions = **派生量**：数量由本地成交聚合（独立核算），开仓均价只能取交易所
    #     （本地没实现 FIFO/加权成本账本）⇒ 数量对上就证明"成交记全了"；
    #   · equity = **结果量**：本地无法独立核算（没有现金流账本），只能"本轮读数自检"。
    #     因此 local 用**本轮刚读到的 account**（gap≈0）—— 它防的是"台账写错/读错",
    #     不是"账目缺口"。**不许**因此把 orders/trades 的严格性放松。
    truth = rec_mod.fetch_exchange_truth(client, trades_days=reconcile_trades_days)
    # 🔴 **本地侧套同一个时间窗**（2026-10-24 实测 bug，与 `intraday.py` 同源）：
    #    `fetch_exchange_truth(trades_days=N)` 只拉交易所最近 N 天，而 `fills_since()` 不带参数
    #    返回**全部历史** ⇒ 超过 N 天的本地成交全被判 `MISSING_ORDER` ⇒ H5 永远红。
    #    ⚠️ `positions` 仍用全历史聚合（持仓是累计量），只 orders/trades 套窗口。
    _win = (datetime.now(timezone.utc)
            - timedelta(days=int(reconcile_trades_days))).strftime("%Y-%m-%dT%H:%M:%S")
    pos_local: dict[str, float] = {}
    for f in led.fills_since():
        sign = 1.0 if str(f.get("side") or "").upper() == "BUY" else -1.0
        pos_local[f["symbol"]] = pos_local.get(f["symbol"], 0.0) + sign * float(f.get("qty") or 0)
    exch_pos = {p.get("symbol"): p for p in (truth.get("positions") or [])}
    local_positions = [{"symbol": s, "positionAmt": q,
                        "entryPrice": (exch_pos.get(s) or {}).get("entryPrice"),
                        "markPrice": (exch_pos.get(s) or {}).get("markPrice")}
                       for s, q in pos_local.items() if abs(q) > 1e-12]
    local = {"orders": led.recent_orders(since_ts=_win),
             "trades": led.fills_since(since_ts=_win),
             "positions": local_positions,
             # 🔴 权益**必须本地推导**，不许把交易所账户读数抄进"本地"那一侧
             #    （DEF-20261031-06/15，2026-11-01）：旧实现 `dict(truth["account"])` 让权益维度
             #    变成"自己跟自己比"⇒ 永远零异常（假绿）；C2 新判据会识别成
             #    `EQUITY_BASIS_EXCHANGE_COPY` 并判红。现在走 `account.local_equity_snapshot()`
             #    （wallet=本地流水累加、unrealized=本地持仓量×交易所标记价），带 `equity_basis="ledger"`。
             "equity": _local_equity(led, local_positions)}
    report = rec_mod.reconcile(local, truth, env=env)
    # 🔴 2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）：**先按缺口账本分拣再取 payload**。
    #    `zero_anomaly` 改吃 accepted（异常"全部已登记且未过复核日"⇒ 判零异常），而 `anomalies`
    #    明细与 `anomaly_count` 照旧写进 `reconcile.json` / 台账 —— 由 P4/C3/H5 按**条数**复核，
    #    所以"结论吃豁免"与"明细仍可见"两件事同时成立（不许把明细也吞掉）。
    if hasattr(report, "apply_accepted_gaps"):
        try:
            report.apply_accepted_gaps(st)
        except Exception as e:                                 # noqa: BLE001
            out["reconcile_gaps_error"] = f"{type(e).__name__}: {e}"
    payload = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    zero = bool(payload.get("zero_anomaly"))
    # `n_anomalies` 有的实现按 anomalies 长度、有的不填 ⇒ 统一从这里落一个确定值
    n_anom = payload.get("n_anomalies")
    if n_anom is None:
        n_anom = len(payload.get("anomalies") or [])
    led.record_reconcile(zero_anomaly=zero, verdict=str(payload.get("verdict")),
                         n_anomalies=int(n_anom), detail=payload)
    rec_file = st / "reconcile.json"
    tmp = rec_file.with_suffix(".json.tmp")
    # 🔴 2026-11-01（DEF-20261101-07，老板选 C）：这里**必须带 anomalies 明细**，
    #    否则 selfcheck 的 C3 只能看到「n=15」，无法按 key 分拣「已登记缺口」与「新异常」——
    #    那就只能用"关掉检查 / 放大容差"来实现变绿，而那是硬边界第③类（不许）。
    #    只放 kind/key/symbol（不带 local/exchange 大字段），文件仍很小。
    _anoms = [{"kind": a.get("kind"), "key": a.get("key"), "symbol": a.get("symbol")}
              for a in (payload.get("anomalies") or payload.get("items") or [])]
    tmp.write_text(json.dumps({"zero_anomaly": zero, "verdict": payload.get("verdict"),
                               "n_anomalies": int(n_anom),
                               "accepted_count": payload.get("accepted_count"),
                               "anomalies": _anoms,
                               "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "env": env, "engine": "tick"}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, rec_file)
    out["reconcile"] = {"zero_anomaly": zero, "verdict": payload.get("verdict"),
                        "n_anomalies": int(n_anom),
                        "accepted_count": payload.get("accepted_count"),
                        "checked": payload.get("checked")}

    # 2.5) **资金费入账**（DEF-20261031-15）：每 UTC 日一次，失败只记录不抛。
    #     为什么放在对账之后：`wallet_from_flows()` 的资金费项要在**本轮对账读数之前**到位，
    #     否则本地权益会比交易所少一笔（对账会报权益差 —— 那是账没记，不是账不实）。
    #     ⚠️ 顺序取舍：账先记、再对账最干净；但 funding 拉取是网络动作（可能秒级），
    #     放在**轮末**避免拖慢下单路径。两条口径都可，这里选"轮末 + 进 out"，由判据盯
    #     `funding.ok/fetched/added`（红了能看见，不会静默）。
    out["funding"] = sync_funding(client, led, st, now_ms=int(time.time() * 1000))

    secs = time.time() - t0
    # 🔴 `summary` 必须带 `dry_run` / `exec_on`（B2，2026-10-27）：soak 的 S6 靠它区分
    #    「真跑过」与「只是只读轮」。不带 ⇒ 14 天全只读也能刷成 READY。
    _run_summary = dict(out.get("exec", {}).get("summary") or {})
    _run_summary.update({"dry_run": bool(dry_run or not exec_on), "exec_on": bool(exec_on)})
    # ③（DEF-20261031-12）：缺席计数进轮次账本 —— 让"该平没平"每轮都留痕，而不是只在 stderr 一闪
    _run_summary.update({"target_source": tmeta.get("source"),
                         "target_symbols_n": len(_nospk),
                         "target_zeroed_n": len(tmeta.get("zeroed") or []),
                         "absent_n": len(absent), "absent": absent[:20]})
    # DEF-20261031-15：资金费入账读数进轮次台账（否则"累计资金费恒 0"没人看得出来）
    _fund = out.get("funding") or {}
    _run_summary.update({"funding_ok": _fund.get("ok"),
                         "funding_added": _fund.get("added"),
                         "funding_total": _fund.get("funding_total")})
    # 🔴 策略名必须是**真在跑那支**（2026-10-28）：`ADATA_CRYPTO_STRATEGY` **不选策略**
    #    （选策略的是 `ADATA_CRYPTO_STRATEGY_FILE`），照它记会出现"记着 A、跑的是 B"。
    #    优先从策略文件读名字，读不到才回落环境变量；来源写进 summary 便于追。
    try:
        from .intraday import load_spec as _ls               # noqa: PLC0415

        _strat_name = str(_ls(None).get("name") or "")
        _strat_src = "spec"
    except Exception:                                        # noqa: BLE001
        _strat_name, _strat_src = "", "env"
    if not _strat_name:
        _strat_name = os.environ.get("ADATA_CRYPTO_STRATEGY", "unspecified")
        _strat_src = "env"
    _run_summary["strategy_source"] = _strat_src
    led.record_run(date=utc_date, strategy=_strat_name,
                   verdict="OK" if out["exec"]["summary"]["failed"] == 0 and zero else "ATTENTION",
                   summary=_run_summary, seconds=secs)
    out["seconds"] = round(secs, 2)
    out["ok"] = out["exec"]["summary"]["failed"] == 0 and zero
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.tick",
                                 description="加密实盘一轮：账户→目标→风控下单→台账→对账")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    ap.add_argument("--dry-run", action="store_true", help="只算不发（仍读账户、仍对账）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--targets", default=None, help='JSON，例 {"BTCUSDT":0.3}')
    ap.add_argument("--state", default=None)
    a = ap.parse_args(argv)
    tg = None
    if a.targets:
        try:
            tg = {str(k): float(v) for k, v in json.loads(a.targets).items()}
        except (ValueError, TypeError):
            print("[bad_args] --targets 不是合法 JSON", file=sys.stderr)
            return 2
    try:
        res = run_tick(env=a.env, dry_run=a.dry_run,
                       state=Path(a.state) if a.state else None, targets=tg)
    except Exception as e:                                    # noqa: BLE001
        if a.json:
            print(json.dumps({"schema": 1, "ok": False,
                              "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3

    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False))
    else:
        acct = res.get("account") or {}
        print(f"=== 加密实盘 tick（{res['env']} / {res['utc_date']}）===")
        print(f"权益 {acct.get('equity')}  可用 {acct.get('available')}  "
              f"未实现 {acct.get('unrealized')}  保证金 {acct.get('margin_used')}")
        print(f"时间同步 offset={res.get('time_sync', {}).get('offset_ms')}ms  "
              f"执行开关={'ON' if res.get('exec_on') else 'OFF'}"
              f"{'（dry-run）' if res.get('dry_run') else ''}")
        e = res.get("exec") or {}
        print(f"执行：{e.get('summary')}")
        for r in (e.get("rejected") or [])[:5]:
            print(f"  拒单 {r}")
        for f in (e.get("failed") or [])[:5]:
            print(f"  失败 {f}")
        rc = res.get("reconcile") or {}
        print(f"对账：verdict={rc.get('verdict')} zero_anomaly={rc.get('zero_anomaly')} "
              f"异常 {rc.get('n_anomalies')}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
