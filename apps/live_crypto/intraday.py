# -*- coding: utf-8 -*-
r"""intraday.py —— **5m 事件策略**的实盘执行引擎（`crypto_panic_rev_5m_2layer` 专用）。

## 为什么需要一颗新引擎（2026-10-24）

`tick.py` / `executor.py` 是**日频目标权重**口径：给 `{symbol: weight}`，按差额下单。
5m 恐慌反转策略不是这个形态 —— 它是**一笔一笔的事件**：某根 5m bar 触发（单根跌幅 +
布林带下轨），下一根开盘入场，之后**自带生命周期**（止损 / 移动止盈 / 持有 12 根到期）。
用日频目标权重表达它，等于把"持有一小时的赌注"压成"一天一调的目标仓"——两者不是同一个策略。
⇒ 本模块只做一件事：**把策略的向量化口径，逐根 5m bar 重放成真实订单**。

## 与回测的等价关系（唯一正确性来源，逐条对得上）

策略 `signals()` 的 SQL + 引擎 `FillMode::NextOpen`（`engine_crypto.rs:187` 缺省）：

| 环节 | 回测（策略 SQL / 引擎） | 本模块 |
|:--|:--|:--|
| 触发 | bar i：`r1 ≤ -thr` 且 `close_i ≤ mean(close[i-119..i]) - k*sample_std` | `signal_of()`，逐字同式 |
| 入场价 | 决策在 bar i，成交在 **bar i+1 的 open**（NextOpen） | 在 bar i 收盘后数秒下 MARKET（≈ i+1 open）|
| 入场价标 | `entry_px = open(i+1)` 用于算止损/止盈阈值 | 用**实际成交价**（含真实滑点）—— 比回测更保守，报告单列 |
| 止损 | `low ≤ entry_px*(1-sl)`，**从入场那根（i+1）起即可判** | 同 |
| 移动止盈 | `max(high over [i+1, 当前前一根]) ≥ entry*(1+arm)` 且 `close < 该最高*(1-trail)` | 同（`max_high` 只累加到"上一根"）|
| 到期 | `exit_max_time = time(i+hold)`，扫描到该根 | `cur.t ≥ entry_bar + (hold-1)*bar` |
| 出场优先级 | `least(t_sl, exit_max) → least(・, t_tr)` ⇒ 止损 > 移动止盈 > 到期 | 每根按 sl → tr → expiry 顺序 |
| 出场价 | 决策在命中 bar，成交在**其下一根 open** | 命中 bar 收盘后数秒 MARKET |
| 同标的不重叠 | 下一条事件须 `trig_time > 上一笔 ex_time` | `新信号 bar > 上一笔 exit_bar_ms` |
| 并发封顶 | 主流 ≤2 / 山寨 ≤4（只看**已发生的出场**）| `open_events` 分层计数 |
| 同刻优先级 | `prio = drop_r`（越负越先）| 按 drop_r 升序排序 |
| 资金 | `名义 = 权益 × weight`；保证金 = 名义 / 逐笔 leverage | 同（`majors_weight=1.00/5x`、`alts_weight=0.45/3x`）|

## 三条硬口径

1. **只吃已收盘的 bar**（`close_time ≤ now`）—— 用未收盘 bar 的 close 判信号 = 一根 bar 的前视。
2. **`event_id` 确定性派生**（`<信号bar毫秒>-<symbol>-<layer>`）⇒ 同一根 bar 重跑幂等；
   client order id 同样确定性（`i<bar>-<sym>` / `x<bar>-<sym>`），崩溃重跑不会重复下单。
3. **风控档 testnet-only**：`risk.guard_profile()` 在 `BINANCE_ENV != testnet` 时抛错
   ⇒ 5x/3.80 的额度只存在于模拟交易。

## 未验证 / 边界（诚实登记）

* **滑点**：实时成交价与回测 `open(i+1)` 的差异是真实成本，本模块不建模、只如实记（`entry_px`/`exit_px`）。
* **部分成交**：MARKET 单瞬间成交，理论上可能分笔；`fills` 由 `sync_fills` 拉回，`entry_px` 取订单
  `avgPrice`，若为空回落到最新价（`meta.px_source` 标注）。
* **testnet 会周期性重置账户**（官方社区确认"we may need to upgrade or reset the environment"，
  见 `docs\实盘容器化.md` §9）⇒ 对账会把重置报成差异；这是环境事实，不是本模块能消除的。
* **回放对拍**（`tests\test_intraday.py` + 工作区 `_replay_parity.py`）验证的是"同一批 bar 上
  本模块的事件序列与策略 SQL 一致"；**它不能替代真下过单的 14 天 soak**。

用法（容器内）：
    python -m live_crypto.intraday --env testnet --once --json
    python -m live_crypto.intraday --env testnet --dry-run      # 只算不下
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import bars_cache   # noqa: E402  —— 只为拿 INTERVAL_MS（单一来源），无循环依赖

from . import ledger as led_mod
from . import reconcile as rec_mod
from . import risk as risk_mod
from .binance_um import UmClient
from .executor import build_client_order_id, min_notional, quantize_qty

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 周期 → 毫秒（只列会用到的；`CONFIG["bars"]` 里带什么就用什么）
#: 周期 → 毫秒。**单一来源 = `bars_cache.INTERVAL_MS`**（2026-10-28 扩到 1h/2h/4h/6h/8h/12h/1d，
#: 老板批准实盘支持研究前沿所在的 4h/1d；两处各写一份迟早会漂移）。
BAR_MS = dict(bars_cache.INTERVAL_MS)

# 2026-11-22 该策略按 review 归档；保留它作 intraday 引擎的回归基准（路径指向 _retired，行为不变；
# 真实部署走活跃指针 `active.py`，指针缺省才会落到这里）
DEFAULT_STRATEGY_REL = "apps/strategy/examples/crypto/_retired/crypto_panic_rev_5m_2layer.py"


# ───────────────────── 引擎能力面：这台引擎能承载策略的哪几条腿 ─────────────────────
#
# ## 为什么需要这张表（DEF-20261031-11，2026-11-01）
#
# `load_spec()` 是**契约解析器**（谁都能调），它对"策略声明了几条腿"**从不表态** ——
# 于是把 `crypto_magic_r1_b`（恐慌 + 布林上轨 + 布林下轨 = 三条腿）喂给本模块（5m **事件制**，
# 只实现了恐慌两腿的 sl/trail/expiry 生命周期）时：**不报错、日志全绿、成交照常**，
# 但布林两条腿的仓位**一个都不会开**。2026-10-27 真的踩过一次（靠人工发现）。
# ⇒ 本模块显式声明"我能跑哪几条腿"，并在**引擎入口**（`run_round`/`main`）fail-closed。
#
# ## 判据口径
#
# * **腿** = 策略 `params` 里的一组同名前缀参数（`<leg>_<suffix>`）或一个 `<leg>_en` 开关；
# * 引擎能承载的腿 = `ENGINE_CAPABILITIES[<引擎>]`（`None` = 不限制，腿交给策略 SQL 自己算）；
# * **双向** fail-closed：
#   - 策略声明了引擎没有的腿 ⇒ 拒跑（引擎会**静默丢掉**它们）；
#   - 引擎会跑的腿而策略**关掉了**（`<leg>_en=0`，含 `panic_en=0` 关掉恐慌两腿）⇒ 同样拒跑
#     （引擎会**静默多跑**策略不想要的东西）—— 这条是反方向，同样致命，别只防一边。

#: 本模块的引擎标识（`layer_event` = 5m 事件制：每笔自带 sl/trail/expiry 生命周期）
ENGINE = "layer_event"

#: 引擎 → 能承载的腿。**唯一能力表**：`preflight`（P10）与 `deploy`（G1）都读这一份。
#: `None` = 不限制（目标权重制 `magic` / 日频 `tick` 都是"跑策略自己的 SQL，腿由策略决定"）。
ENGINE_CAPABILITIES: dict[str, tuple[str, ...] | None] = {
    "layer_event": ("majors", "alts"),     # 5m 事件制（本模块）：只有恐慌两腿有代码
    "target_weight": None,                 # 目标权重制（magic.py / tick.py）：腿由策略 SQL 决定
}

#: `ADATA_CRYPTO_MODE` → 引擎口径（与 `live_core.scheduler._crypto_tick` 的分派**同源**）
MODE_TO_ENGINE: dict[str, str] = {
    "intraday": "layer_event",   # python -m live_crypto.intraday
    "magic": "target_weight",    # python -m live_crypto.magic
    "daily": "target_weight",    # live_crypto.tick（日频目标权重）
}

#: 已知腿 → 它的参数后缀。用来从 `params` **静态**识别"策略声明了几条腿"。
#: 加新腿时在这里加一行即可；`<leg>_en` 开关会被自动识别（不必登记）。
KNOWN_LEGS: dict[str, tuple[str, ...]] = {
    "majors": ("drop_thr", "bb_w", "bb_k", "hold_bars", "hold_min", "sl", "arm", "trail",
               "lev", "weight", "cap", "tp", "r5_thr", "r15_thr", "r60_thr", "r5_min",
               "rpos_min", "green_only", "ff_bar", "trail_basis", "sl_on"),
    "alts": ("drop_thr", "bb_w", "bb_k", "hold_bars", "hold_min", "sl", "arm", "trail",
             "lev", "weight", "cap", "tp", "r5_thr", "r15_thr", "r60_thr", "r5_min",
             "rpos_min", "green_only", "ff_bar", "trail_basis", "sl_on"),
    "ub": ("thr", "hold", "exit_ma20", "w", "cap", "max_bars"),
    "lb": ("thr", "w", "cap", "max_bars"),
    "tr": ("thr", "w", "prio", "long_only"),
    "sh": ("w", "cap", "hold_bars", "sl", "tp", "lev", "trend_ma", "rally_ret", "rally_win",
           "min_qv", "min_age_bars", "prio", "lev_hi", "lev_hi_qv"),
}
#: 名字像腿、其实是"某几条腿的总开关"的 `*_en` —— `panic_en` 管的是 **majors + alts 两腿**。
LEG_FLAG_NOT_A_LEG: tuple[str, ...] = ("panic",)


class EngineCannotCarryStrategy(RuntimeError):
    """策略声明的腿与引擎能力面不匹配 —— **fail-closed**，不许"能跑多少跑多少"。

    继承 `RuntimeError`（不是 `ValueError`）是为了与 `risk.guard_profile()` 的 fail-closed
    走**同一条** CLI 出口：`main()` 把它渲染成 `REJECTED` + rc=1，而不是笼统的 rc=3 未分类错误。
    """


def engine_mode() -> str:
    """当前容器/进程声明的引擎模式（`ADATA_CRYPTO_MODE`，缺省 `daily`）。"""
    return (os.environ.get("ADATA_CRYPTO_MODE") or "daily").strip().lower()


def engine_legs_supported(mode: str | None = None) -> tuple[str, ...] | None:
    """某个 `ADATA_CRYPTO_MODE` 支持的腿；`None` = 不限制；`()` = 一条都不支持（未知模式）。"""
    eng = MODE_TO_ENGINE.get((mode if mode is not None else engine_mode()).strip().lower())
    if eng is None:
        return ()
    return ENGINE_CAPABILITIES.get(eng)


def _flag_on(v: Any) -> bool:
    """`0/1`、`"0"/"1"`、`True/False` 都能读；读不懂按**开**（fail-closed：宁可拦下）。"""
    if isinstance(v, bool):
        return v
    try:
        return bool(int(float(v)))
    except (TypeError, ValueError):
        return True


def declared_legs(prm: dict | None) -> dict[str, dict]:
    """从策略 `params` **静态**识别它声明了几条腿（不跑策略 SQL、不猜）。

    返回 `{leg: {"enabled": bool, "evidence": [参数名…]}}`。两条识别路径：
    ① `<leg>_en` 显式开关（**未来加腿只要写一个 `xxx_en` 就会被识别**，不必改本模块）；
    ② `KNOWN_LEGS` 登记的参数后缀（`majors`/`alts` 没有 `_en`，靠 `majors` 名单 + `majors_*`）。

    ⚠️ `panic_en` **不算一条腿**（它是 majors+alts 的总开关，见 `LEG_FLAG_NOT_A_LEG`）——
    但它关掉时会经 `enabled` 体现到 majors/alts 上，见 `engine_can_carry`。
    """
    p = prm or {}
    legs: dict[str, dict] = {}

    def _touch(leg: str) -> dict:
        return legs.setdefault(leg, {"enabled": True, "evidence": [], "switch": None})

    for k, v in p.items():
        if k.endswith("_en") and len(k) > 3:
            leg = k[:-3]
            if leg in LEG_FLAG_NOT_A_LEG:
                continue
            d = _touch(leg)
            d["switch"] = k
            d["enabled"] = _flag_on(v)
            d["evidence"].append(k)
    for leg, suffixes in KNOWN_LEGS.items():
        hit = [f"{leg}_{s}" for s in suffixes if f"{leg}_{s}" in p]
        if leg in ("majors", "alts") and str(p.get("majors") or "").strip():
            hit = ["majors"] + hit                    # 名单本身就是"这条腿在"的证据
        if hit:
            d = _touch(leg)
            d["evidence"].extend(x for x in hit if x not in d["evidence"])
    # `panic_en=0` ⇒ 恐慌两腿被策略**关掉** ⇒ 引擎若仍会跑它们，必须拦下
    if "panic_en" in p and not _flag_on(p.get("panic_en")):
        for leg in ("majors", "alts"):
            if leg in legs:
                legs[leg]["enabled"] = False
                legs[leg]["evidence"].append("panic_en=0")
    return legs


def engine_can_carry(prm: dict | None, *, engine: str = ENGINE) -> dict:
    """『策略腿数 vs 引擎支持腿数』—— **纯函数**，引擎入口与 `preflight` P10 共用同一份判据。

    返回 `{"ok", "engine", "supported", "declared", "missing", "extra", "detail"}`：

    * `missing`：策略声明/启用、但引擎**没有代码**的腿 ⇒ 引擎会静默丢掉它们；
    * `extra`：引擎**会跑**、但策略明确关掉的腿 ⇒ 引擎会静默多跑。
    """
    supported = ENGINE_CAPABILITIES.get(engine)
    legs = declared_legs(prm)
    enabled = sorted(k for k, v in legs.items() if v.get("enabled"))
    declared_txt = ", ".join(f"{k}{'' if v.get('enabled') else '(off)'}"
                             for k, v in sorted(legs.items())) or "（未声明任何腿）"
    if supported is None:
        return {"ok": True, "engine": engine, "supported": None, "declared": legs,
                "missing": [], "extra": [],
                "detail": f"引擎 {engine} 不限制腿（腿由策略自己算）：{declared_txt}"}
    sup = set(supported)
    missing = [x for x in enabled if x not in sup]
    extra = [x for x in supported if x in legs and not legs[x].get("enabled")]
    ok = not missing and not extra
    if ok:
        detail = (f"引擎 {engine} 支持 [{', '.join(supported)}]；策略腿 {declared_txt} ⇒ 匹配")
    else:
        bits = []
        if missing:
            bits.append(f"策略启用而引擎**没有实现**的腿：{missing} ⇒ 跑起来会**静默丢掉**这 "
                        f"{len(missing)} 条腿（不是报错，是少做）")
        if extra:
            bits.append(f"引擎会跑而策略**关掉了**的腿：{extra} ⇒ 跑起来会**多做**策略不想要的")
        detail = (f"引擎 {engine} 只支持 [{', '.join(supported)}]；策略腿 {declared_txt}；"
                  + "；".join(bits)
                  + f"。修法二选一：把 ADATA_CRYPTO_MODE 改成能承载它的引擎（magic），"
                    f"或换一支只有 [{'/'.join(supported)}] 的策略文件。")
    return {"ok": ok, "engine": engine, "supported": tuple(supported), "declared": legs,
            "missing": missing, "extra": extra, "detail": detail}


def assert_engine_can_carry(prm: dict | None, *, engine: str = ENGINE) -> dict:
    """`engine_can_carry` 的抛错版（引擎入口用）。返回判据本体，不匹配则抛。"""
    r = engine_can_carry(prm, engine=engine)
    if not r["ok"]:
        raise EngineCannotCarryStrategy(r["detail"])
    return r


# ───────────────────────────── 工具 ─────────────────────────────

def reconcile_window_since(days: int = 2, now: "datetime | None" = None) -> str:
    """对账窗口的起点（ISO 秒级字符串）。**纯函数** —— 自测可注入 `now`，不碰时钟。

    🔴 DEF-20261024-06：`fetch_exchange_truth(trades_days=N)` 只拉交易所**最近 N 天**的成交，
    而 `led.fills_since()` 不带参数 = **全部历史** ⇒ 超过 N 天的本地记录会被对账器判成
    `MISSING_ORDER`（实测 2 笔 BTCUSDT 550012337/338，交易所侧完好存在）
    ⇒ `zero_anomaly=False` ⇒ **H5 永远红、容器永远 unhealthy**。
    修法就是"本地侧套**同一个**窗口"—— 所以这个窗口只能是**一个**定义点。
    """
    base = now or datetime.now(timezone.utc)
    return (base - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def _root() -> Path:
    return Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")


def _apps_dir() -> Path:
    """**代码树**里的 `apps/`（`strategy` 包所在）—— **不是**数据根下的 `apps`。

    🔴 2026-12-02（DEF-20261103-22 排查中实测）：旧实现是 `_root() / "apps"`，而 `_root()`
    取 `ADATA_ROOT`（**数据根**）。双根环境（worktree：代码在 `E:\\A-data-wt\\<车道>`、数据在
    `E:\\A-data`）下它把**主仓** apps 插到 `sys.path[0]` ⇒ 本进程之后 `import live_core`
    拿到主仓那份旧代码（实测：工作树 P4 用主仓 `live_core.health`，新判据直接 ImportError）。
    代码依赖按本文件所在树解析；数据路径继续走 `_root()`。
    """
    return Path(__file__).resolve().parents[1]


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or "/state")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _utc_date(ms: int | None = None) -> str:
    t = datetime.now(timezone.utc) if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc)
    return t.strftime("%Y%m%d")


class UnsupportedUniverse(ValueError):
    """策略声明的**全池**（`crypto:ALL` / `crypto:*`）在当前实盘引擎没有可执行语义。

    为什么单独立类而不是普通 `ValueError`：`monitor.run_round` 必须把它和
    "缓存还没补完（SEEDING）"分开 —— 后者下一轮还会自己好，前者**永远补不出来**，
    继续报 SEEDING 就是拿一个结构性错误冒充"正在自愈"（2026-11-12 实测 58 轮）。
    `code` 属性供不认识本类的调用方（monitor / magic CLI）鸭子类型识别。
    """

    code = "UNSUPPORTED_UNIVERSE"


# ───────────────────────── 策略参数（唯一来源 = 策略文件）─────────────────────────

def load_spec(strategy_path: str | None = None, *,
              state_dir: Any = None, engine: str | None = None) -> dict[str, Any]:
    """从**策略文件本身**读参数（不复制一份常量 —— 那是最容易与回测分叉的地方）。

    `engine`：**引擎入口必须传**（`run_round`/`main` 传 `ENGINE`）。传了就 fail-closed 校验
    『策略腿数 vs 引擎支持腿数』（DEF-20261031-11）；不传 = 纯契约解析（`preflight`/`deploy`/
    `bars_cache` 这些"只想知道策略长什么样"的调用方），不做引擎判断 —— 否则它们会对着
    一个与"这台容器跑哪支引擎"无关的上下文误判。

    🔴 解析顺序（2026-10-28 起 = `active.resolve()`，全链路唯一）：
    **显式路径 → 活跃指针 `<state>/active_strategy.json` → `ADATA_CRYPTO_STRATEGY_FILE` → 内置缺省**。

    两次实测的教训：
    ① 原先只看内置缺省 ⇒ 容器里 `ADATA_CRYPTO_MODE=magic` 却没设 `ADATA_CRYPTO_STRATEGY_FILE` 时，
       **会静默跑成另一支策略**（内置缺省是恐慌反转，不是 magic_r1_b）；
    ② 指针（P3）存在但读不出/文件不在/sha 不符 ⇒ **抛错，不回落 env** —— 回落会让
       "部署没传完/文件被改过"变成"悄悄跑成另一支"，正是 ① 的同型故障。
    """
    from . import active as _active                           # noqa: PLC0415

    p, source = _active.resolve(strategy_path or None, state_dir=state_dir,
                                default=_root() / DEFAULT_STRATEGY_REL)
    if not p.exists():
        raise FileNotFoundError(f"策略文件不存在：{p}（来源 {source}）")
    apps = str(_apps_dir())
    if apps not in sys.path:
        sys.path.insert(0, apps)
    from strategy.loader import load                          # noqa: PLC0415

    st = load(str(p))
    cfg = st.config or {}
    prm = dict(cfg.get("params") or {})
    # 🔴 DEF-20261031-11：引擎入口必须在这里 fail-closed（三腿策略喂事件引擎 = 静默丢 2/3）
    if engine:
        assert_engine_can_carry(prm, engine=engine)
    live = dict(cfg.get("live") or {})          # 🔴 P1：策略自报"怎么上实盘"（可选）
    mode = str(live.get("mode") or "").strip().lower()
    # 周期：`live.interval` > `CONFIG.bars`；两处都没给才回落 5m
    _iv = str(live.get("interval") or "").strip()
    bars_spec = str(cfg.get("bars") or "")
    interval = _iv or (bars_spec.split(":", 1)[1] if ":" in bars_spec else "5m")
    if interval not in BAR_MS:
        raise ValueError(f"bars={bars_spec!r} 的周期 {interval!r} 不在支持列表 {sorted(BAR_MS)}")

    _ls = str(live.get("symbols") or "").strip()
    uni = [_ls] if _ls else list(cfg.get("universe") or [])
    first = str(uni[0]) if uni else ""
    symbols = [s.strip() for s in first.split(":", 1)[1].split(",") if s.strip()] \
        if ":" in first else []
    if not symbols:
        raise ValueError("策略 CONFIG.universe（或 live.symbols）没给出 crypto 标的列表（拒绝猜标的）")
    # 🔴 全池（crypto:ALL）**不能当标的列表解析**（2026-11-12，59 轮 SEEDING 事故）：
    #    回测侧 `strategy/sources.py::all_mode` 会把 ALL 展开成 `crypto.kline` 当窗标的；
    #    实盘侧没有等价展开，旧代码把 "ALL" 原样塞给 `/fapi/v1/klines`
    #    ⇒ `-1121 BAD_SYMBOL`，然后 monitor 把它标成 SEEDING（假装还能自愈）58 轮。
    #    这里**显式拒绝**，让上层报 `UNSUPPORTED_UNIVERSE`，不再制造假自愈。
    wild = next((s for s in symbols if str(s).upper() in ("ALL", "*")), None)
    if wild is not None:
        where = "live.symbols" if _ls else "CONFIG.universe"
        raise UnsupportedUniverse(
            f"策略 {where}={first!r} 声明了全池 {wild}；实盘 magic 引擎**不支持全池解析**："
            "① 回测的 crypto:ALL 由 strategy/sources.py 从 crypto.kline 当窗展开，"
            "实盘没有等价的「全池 → 交易所可交易标的」映射（daily_universe 是月更、已滞后）；"
            "② 把 ALL 当成一个标的去拉 /fapi/v1/klines 只会得到 -1121 BAD_SYMBOL；"
            "③ 只补 10 根日线会让策略的 age_bars/MA200 预热全部落空 ⇒ 全 0 权重的假绿。"
            " ⇒ 请改成显式标的列表，或等「全池实盘化」专项（先定预热深度与标的映射）。"
        )
    # 🔴 P1 分派：显式 `mode` 优先；没写就按"有没有 majors"判（存量 = layer_event，逐位不变）
    if not mode:
        mode = "layer_event" if str(prm.get("majors") or "").strip() else "target_weight"
    # 窗口需求（P2.5）：策略自报 `live.warmup_bars`（缺省 0 = 用周期缺省的 10 天深度）。
    # 为什么让策略声明：`amt60b`/`MA200` 这类需求是**策略属性**，实盘不该猜；
    # 声明值会进 `bars_cache.window_need()` 的 `source="declared"`，部署时看得见。
    warmup_bars = int(live.get("warmup_bars") or 0)
    legs = declared_legs(prm)                   # 静态腿清单（preflight P10 / deploy G1 都读它）
    # 🔴 2026-11-04：`crypto_columns` 必须在**契约解析**这一处就交出去。
    #    它是策略声明的**派生列需求**（回测侧 `sources.py::_crypto_cols_sql` 消费），
    #    实盘侧只有 magic 的 bars 装配能产（`magic.attach_funding_for_round`）。
    #    旧实现把它留在 CONFIG 里**没人读** ⇒ 策略声明了 `funding_3d` 而实盘 bars 没有该列
    #    ⇒ 部署后 `Binder Error`、每轮 rc=1（magicr5 上实盘的硬前置）。
    #    归一化口径与 `sources.py` 一致：字符串或列表都收；缺省 = 空列表 = 不需要派生列。
    _cc = cfg.get("crypto_columns") or []
    crypto_columns = [str(c).strip() for c in ([_cc] if isinstance(_cc, str) else _cc)
                      if str(c).strip()]
    if mode == "target_weight":
        # 目标权重模式：实盘只需要 name / symbols / interval（magic 就用这三个）。
        # 风险参数从 `live.risk` 读，缺了就交给 P7 判"unknown"——**不猜、也不假装能判**。
        return {
            "path": str(p), "source": source, "name": str(cfg.get("name") or p.stem),
            "interval": interval, "bar_ms": BAR_MS[interval],
            "symbols": symbols,
            "crypto_columns": crypto_columns,
            "max_positions": int((live.get("risk") or {}).get("max_positions")
                                 or len(symbols)),
            "depth_prio": int(prm.get("depth_prio", 0)),
            # 🔴 2026-12-03：策略可声明「持仓型」的陈旧处置口径（见 magic._stale_policy）。
            #    缺省 None ⇒ 引擎按 expire（= 2026-12-03 之前的行为）——**默认不许变**。
            "stale_policy": (str((live or {}).get("stale_policy") or "").strip().lower() or None),
            "layer_of": {}, "layers": {},
            "params": prm, "mode": "target_weight",
            "legs": legs,
            "risk": dict(live.get("risk") or {}),
            "hold_bars": live.get("hold_bars"),
            "warmup_bars": warmup_bars,
            # W71（2026-12-28）：可选声明（加法字段，缺省 None = 旧行为）。
            #   capital_cap_usdt 也可由 env `ADATA_CAPITAL_CAP_USDT` 给（G1 锁定件不改，走 env）
            "capital_cap_usdt": (live.get("capital_cap_usdt") if live.get("capital_cap_usdt") is not None else None),
            "baseline_equity": (live.get("baseline_equity") if live.get("baseline_equity") is not None else None),
            # 目标执行语义（C7）：`bar` = 仅当前 bar 决策行可执行；缺省走 env/state
            "signal_semantics": (str(live.get("signal_semantics") or "").strip().lower() or None),
        }
    majors = [s.strip() for s in str(prm.get("majors", "")).split(",") if s.strip()]
    if not majors:
        raise ValueError("mode=layer_event 但策略 params.majors 为空")
    alts = [s for s in symbols if s not in set(majors)]

    def layer(prefix: str, syms: list[str]) -> dict[str, Any]:
        return {
            "symbols": syms,
            "drop_thr": float(prm[f"{prefix}_drop_thr"]),
            "bb_w": int(prm[f"{prefix}_bb_w"]),
            "bb_k": float(prm[f"{prefix}_bb_k"]),
            "hold_bars": int(prm[f"{prefix}_hold_bars"]),
            "sl": float(prm[f"{prefix}_sl"]),
            "arm": float(prm[f"{prefix}_arm"]),
            "trail": float(prm[f"{prefix}_trail"]),
            "lev": float(prm[f"{prefix}_lev"]),
            "weight": float(prm[f"{prefix}_weight"]),
            "cap": int(prm[f"{prefix}_cap"]),
        }

    return {
        "path": str(p), "source": source, "name": str(cfg.get("name") or p.stem),
        "interval": interval, "bar_ms": BAR_MS[interval],
        "symbols": symbols, "max_positions": int(prm.get("max_positions", len(symbols))),
        "crypto_columns": crypto_columns,
        "depth_prio": int(prm.get("depth_prio", 0)),
        "layer_of": {s: ("majors" if s in set(majors) else "alts") for s in symbols},
        "layers": {"majors": layer("majors", majors), "alts": layer("alts", alts)},
        "params": prm, "mode": "layer_event",
        "legs": legs,
        "risk": dict(live.get("risk") or {}),
        "hold_bars": live.get("hold_bars"),
        "warmup_bars": warmup_bars,
    }


# ───────────────────────── 行情（币安 REST 5m）─────────────────────────

def fetch_bars(client: UmClient, symbols: list[str], interval: str,
               limit: int = 260, now_ms: int | None = None,
               workers: int = 8, signed: bool = True,
               limits: dict[str, int] | None = None) -> tuple[dict[str, list[dict]], dict]:
    """拉每只标的的最近 K 线，**只保留已收盘的 bar**（`close_time ≤ now`）。

    `signed`（2026-11-05，K 线换源）：`klines` 是**公开端点**，不必签名。缺省 `True` =
    保持存量行为（testnet 生产用同一把 key 签名，行为逐位不变）；**取数源换到主网时必须传
    `signed=False`** —— 环境里配的 `BINANCE_API_KEY` 是 testnet 的，拿它签主网的请求必然被拒
    （本地无 key 时则是 `UmConfigError: 缺少 API key`，2026-11-05 实测）。
    `magic.run_round` 的 bars 客户端固定 keyless + `signed=False`（见 `magic._bars_client`）。

    ## 为什么要并发（2026-10-24 线上实测）

    串行 40 只 × 走代理 ~1.9s/请求 = **76s**，再叠加 `HttpClient` 的墙钟预算（缺省 120s）
    与 IP 级 weight 令牌桶（30 weight/s，klines limit>100 ⇒ weight 2）
    ⇒ 首轮实测 **40 只只到 33 只**（21 只报 `CryptoBudgetError`），那 21 只当轮等于"没行情"。
    并发 8 路后 40 只 ≈ 10s（RTT 重叠，令牌桶仍按 80 weight 全局记账，不会被放大）。

    `meta.retried` / `meta.errors` 都如实记 —— 拿不到的标的**不进信号**，不假装"没触发"。
    """
    from concurrent.futures import ThreadPoolExecutor

    now = int(now_ms if now_ms is not None else time.time() * 1000)
    meta: dict[str, Any] = {"interval": interval, "limit": limit, "errors": {},
                            "retried": 0, "workers": workers}

    def one(s: str) -> tuple[str, list | None, str | None]:
        lim = int((limits or {}).get(s) or limit)
        last: Exception | None = None
        for attempt in (0, 1):                 # 重试 1 次（服务器过代理偶发单只失败）
            try:
                rows = client._request("GET", "/fapi/v1/klines",      # noqa: SLF001
                                       [("symbol", s), ("interval", interval),
                                        ("limit", lim)],
                                       signed=signed)
                return s, rows, None
            except Exception as e:                                 # noqa: BLE001
                last = e
                if attempt == 0:
                    time.sleep(0.4)
        return s, None, f"{type(last).__name__}: {str(last)[:120]}"

    out: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        for s, rows, err in pool.map(one, symbols):
            if rows is None:
                meta["errors"][s] = err or "unknown"
                meta["retried"] += 1
                continue
            bars: list[dict] = []
            for r in rows or []:
                try:
                    ct = int(r[6])
                    if ct > now:                                   # 未收盘 ⇒ 丢弃
                        continue
                    bars.append({"t": int(r[0]), "o": float(r[1]), "h": float(r[2]),
                                 "l": float(r[3]), "c": float(r[4]), "v": float(r[5]),
                                 "ct": ct,
                                 # 成交额（币安 klines 第 8 列 quoteAssetVolume）。
                                 # 2026-10-27 加：`magic.py` 的多腿策略要用它算 4h 桶成交额
                                 # （`sum(amount) AS amt4` + `volx` 闸门）。
                                 # `intraday.py` 自己不消费这个字段 —— 加它是**纯增量**，行为不变。
                                 "amt": (float(r[7]) if len(r) > 7 else 0.0),
                                 # 主动买成交额（币安 klines **第 11 个字段，index 10**
                                 # = `takerBuyQuote`）。2026-12-07 testnet 实测列序：
                                 # [7]=quoteVolume [8]=trades [9]=takerBuyBase [10]=takerBuyQuote。
                                 # 派生 `taker_buy_ratio = tbq / amt` —— 回测正本
                                 # `strategy/sources.py::_crypto_cols_sql` 的
                                 # `taker_buy_quote_volume / quote_volume`。
                                 # 🔴 缺这一列时给 **NaN 而不是 0**：0 等于"全是主动卖"，是假事实
                                 # （回测那边分母为 0 时也是给 NULL）。
                                 "tbq": (float(r[10]) if len(r) > 10 else float("nan"))})
                except (IndexError, TypeError, ValueError):
                    continue
            bars.sort(key=lambda b: b["t"])
            if bars:
                out[s] = bars
    meta["n_symbols"] = len(out)
    meta["n_errors"] = len(meta["errors"])
    meta["last_bar_ms"] = max((b[-1]["t"] for b in out.values()), default=0)
    return out, meta


# ───────────────────────── 信号 / 出场（纯函数，可单测）─────────────────────────

def signal_at(bars: list[dict], i: int, layer: dict[str, Any]) -> dict[str, Any]:
    """判 bar i 是否触发（与策略 SQL 逐字同式）。

    返回 `{"hit": bool, "r1": float, "ma": float, "sd": float}`；
    历史不足（`i - bb_w + 1 < 0`，含 `i-1` 越界）⇒ `hit=False` 且 `ok=False`
    —— **不拿 NULL 当"没触发"之外的东西**：这里必须区分"数据不够"与"没信号"。
    """
    bw, k, thr = int(layer["bb_w"]), float(layer["bb_k"]), float(layer["drop_thr"])
    if i < 1 or i - bw + 1 < 0:
        return {"hit": False, "ok": False, "r1": None, "ma": None, "sd": None}
    c_prev = bars[i - 1]["c"]
    r1 = (bars[i]["c"] / c_prev - 1.0) if c_prev else 0.0
    if r1 > -thr:                       # 短路：跌幅不够 ⇒ 不必算布林带（与 SQL 的 AND 等价）
        return {"hit": False, "ok": True, "r1": r1, "ma": None, "sd": None}
    closes = [bars[j]["c"] for j in range(i - bw + 1, i + 1)]
    ma = sum(closes) / bw
    sd = statistics.stdev(closes) if bw > 1 else 0.0        # 样本标准差 = DuckDB stddev_samp
    c = bars[i]["c"]
    hit = (sd > 0) and (c <= ma - k * sd)
    return {"hit": bool(hit), "ok": True, "r1": r1, "ma": ma, "sd": sd}


def judge_exit(ev: dict, bar: dict, layer: dict[str, Any]) -> str | None:
    """判某笔事件在**当前已收盘 bar** 上的离开原因（`sl` / `trail` / `expiry` / None）。

    与回测 `least(t_sl, exit_max) → least(・, t_tr)` 等价：**止损 > 移动止盈 > 到期**。
    `ev["max_high"]` 语义 = "入场 bar 起、到**上一根**为止的最高价"（None = 还没有一根）。
    """
    if bar["t"] < int(ev["entry_bar_ms"]):
        return None
    if bar["l"] <= float(ev["stop_px"]):
        return "sl"
    mh = ev.get("max_high")
    entry = float(ev["entry_px"])
    if mh is not None:
        mh = float(mh)
        if mh >= entry * (1.0 + float(layer["arm"])) and bar["c"] < mh * (1.0 - float(layer["trail"])):
            return "trail"
    if bar["t"] >= int(ev["planned_exit_ms"]):
        return "expiry"
    return None


def roll_max_high(ev: dict, bar: dict) -> float:
    """把当前 bar 的 high 累加进 `max_high`（**判定之后**调用 —— 回测窗口到"前一根"为止）。"""
    prev = ev.get("max_high")
    return float(bar["h"]) if prev is None else max(float(prev), float(bar["h"]))


# ───────────────────────── 事件 id / 顺序 ─────────────────────────

def make_event_id(sig_bar_ms: int, symbol: str, layer: str) -> str:
    return f"{int(sig_bar_ms)}-{symbol}-{layer}"


def make_cid(kind: str, bar_ms: int, symbol: str) -> str:
    """确定性 client order id（≤36 字符、合法字符集）—— 崩溃重跑幂等靠它。"""
    d = datetime.fromtimestamp(int(bar_ms) / 1000, timezone.utc).strftime("%Y%m%d%H%M")
    return f"{kind}{d}-{symbol}"


# ───────────────────────── 账户 / 交易所旁路 ─────────────────────────

def _positions_live(client: UmClient) -> list[dict]:
    try:
        return [p for p in client.position_risk() if float(p.get("positionAmt") or 0) != 0]
    except Exception:                                             # noqa: BLE001
        return []


def _equity_of(client: UmClient) -> dict[str, float]:
    """账户权益 —— **唯一实现在 `account.account_snapshot`**（2026-10-28 收拢）。

    原来这里自己算一遍，与 magic/tick 各写一份；三份实现就是三份"权益读成 0 ⇒ 清仓"的风险。
    现在委托过去：读不到可信权益会抛 `AccountUnavailable`，由调用方转成 `ok=False` 早退。
    """
    from .account import account_snapshot                            # noqa: PLC0415

    return account_snapshot(client)


def _fill_px(client: UmClient, symbol: str, order: dict) -> tuple[float, str]:
    """成交均价 —— **唯一实现在 `executor.fill_price`**（2026-10-28 提上去共享）。

    原先这里自己一份、`executor.execute`（magic/tick 走那条）**一份都没有**
    ⇒ 台账 `orders.price` 恒 NULL、事后无法归因盈亏。
    """
    from .executor import fill_price                             # noqa: PLC0415

    return fill_price(client, symbol, order)


def _order_placed(client: UmClient, *, symbol: str, side: str, qty, cid: str,
                  reduce_only: bool = False) -> dict:
    """下 MARKET 单并回填交易所侧信息（失败抛异常，由调用方隔离）。

    🔴 **数量一律规整成 `Decimal`**（2026-10-24 实测事故）：
    `UmClient.place_order` 的参数校验**拒绝 float**（`UmConfigError: 参数 521.0 是 float`）。
    入场侧的 `qty` 由 `quantize_qty(Decimal(...))` 得来（本来就是 Decimal），没问题；
    但**出场侧的 `qty` 是从台账读回来的**（DuckDB `REAL` ⇒ Python `float`）⇒ 每 5 分钟被拒一次，
    **连续失败 8 小时、仓位一直平不掉**（`事件仓 开1 平0`、`expiry None → None`）。
    ⇒ 在**唯一的下单出口**统一转换，别再指望每个调用点自己记得。
    """
    if not isinstance(qty, Decimal):
        qty = Decimal(str(qty))
    r = client.place_order(symbol=symbol, side=side, order_type="MARKET",
                           new_client_order_id=cid, quantity=qty,
                           reduce_only=True if reduce_only else None)
    raw = r.to_dict() if hasattr(r, "to_dict") else {"order": r}
    return raw.get("order") or {}


# ───────────────────────── 状态机（纯函数：run_round 与回放对拍共用）─────────────────────────

def manage_exits(open_events: list[dict], bars_by_sym: dict[str, list[dict]],
                 cur_bar_ms: int, spec: dict) -> list[dict]:
    """把每笔 open 事件**推进到当前 bar**，返回判定结果（不碰台账、不下单）。

    返回 `[{"ev", "bar", "reason", "max_high", "last_judged_ms"}]`：
      * `reason` 非 None ⇒ 命中出场（`bar` = 命中那根）；
      * 否则只带回新的 `max_high` / `last_judged_ms`（调用方决定是否落库）。

    ## 🔴 为什么必须记 `last_judged_ms`（2026-10-24 回放对拍抓到的真 bug）

    第一版每轮都**从入场 bar 重新遍历**，却用"截至上一轮累积的最高价"去判**早期的 bar** ——
    那等于用未来的高点回头判过去，是**前视**。实测后果：`1000PEPEUSDT` 10-15 那笔在入场那根
    （02:25，close 0.003855）被判成 `trail`，而当时根本没有"此前最高"（真值是 03:20 到期）。
    回放对拍立刻变红（18 条出场差异），单测 S9 钉住它。
    """
    out: list[dict] = []
    for ev in open_events:
        bars = bars_by_sym.get(ev["symbol"])
        if not bars:
            continue
        idx = next((j for j, b in enumerate(bars) if b["t"] == ev["entry_bar_ms"]), None)
        if idx is None:              # 入场 bar 已滑出窗口（窗口短于 hold+1 根，配置问题）
            continue
        mh = ev.get("max_high")
        lj = ev.get("last_judged_ms")
        start = idx
        if lj is not None:
            j0 = next((j for j, b in enumerate(bars) if b["t"] == int(lj)), None)
            if j0 is None:           # 上次判到的那根已滑出窗口 ⇒ 本轮不判（显式告警，不猜）
                out.append({"ev": ev, "bar": None, "reason": None, "max_high": mh,
                            "last_judged_ms": lj, "warn": "last_judged_ms 已滑出窗口"})
                continue
            start = j0 + 1
        layer = spec["layers"][ev["layer"]]
        hit: dict | None = None
        for j in range(start, len(bars)):
            b = bars[j]
            if b["t"] > cur_bar_ms:
                break
            probe = {**ev, "max_high": mh}
            reason = judge_exit(probe, b, layer)
            if reason:
                hit = {"ev": ev, "bar": b, "reason": reason, "max_high": mh,
                       "last_judged_ms": b["t"]}
                break
            mh = roll_max_high(probe, b)
            lj = b["t"]
        if hit:
            out.append(hit)
        elif (mh != ev.get("max_high")) or (lj != ev.get("last_judged_ms")):
            out.append({"ev": ev, "bar": None, "reason": None, "max_high": mh,
                        "last_judged_ms": lj})
    return out


def select_entries(bars_by_sym: dict[str, list[dict]], cur_bar_ms: int, spec: dict,
                   open_events: list[dict], last_exit_ms: dict[str, int]) -> tuple[list, list]:
    """在**当前 bar** 上选出入场候选，并施加「同标的不重叠 / 层封顶 / 总仓上限」。

    返回 `(accepted, skipped)`；`accepted` 已按 `depth_prio` 排序（越跌越先），
    `skipped` 每条带 `skipped` 原因（进报告，不静默丢）。

    ⚠️ 封顶判据只用**已发生的出场时间**（`last_exit_ms`）与当前持仓数 —— 无前视。
    """
    open_syms = {e["symbol"] for e in open_events}
    layer_open = {"majors": sum(1 for e in open_events if e["layer"] == "majors"),
                  "alts": sum(1 for e in open_events if e["layer"] == "alts")}
    cands: list[dict] = []
    for sym, bars in bars_by_sym.items():
        if sym not in spec["layer_of"]:
            continue
        layer_name = spec["layer_of"][sym]
        layer = spec["layers"][layer_name]
        i = next((j for j, b in enumerate(bars) if b["t"] == cur_bar_ms), None)
        if i is None:
            continue
        sig = signal_at(bars, i, layer)
        if not sig["hit"]:
            continue
        if sym in open_syms:                        # 同标的已有仓
            continue
        if cur_bar_ms <= last_exit_ms.get(sym, 0):  # 回测：trig_time > 上一笔 ex_time
            continue
        cands.append({"symbol": sym, "layer": layer_name, "drop_r": float(sig["r1"] or 0),
                      "sig": sig, "bar_ms": cur_bar_ms})
    if spec["depth_prio"]:
        # 🔴 取舍顺序 = **回测 cap 的顺序**：策略 SQL 里是
        #    `row_number() OVER (ORDER BY trig_time, ts_code)` ⇒ 同一根 bar 上多个标的触发时，
        #    按 **symbol 字母序** 占槽，**不是**按跌幅。
        #    `prio = drop_r` 只影响**撮合顺序**（引擎里同刻多笔抢资金），不参与占槽。
        #    2026-10-24 对拍实测：按 drop_r 取舍会选到与回测不同的标的（24/40 条差异）。
        cands.sort(key=lambda c: (c["bar_ms"], c["symbol"]))
    else:
        cands.sort(key=lambda c: (c["bar_ms"], c["symbol"]))
    accepted: list[dict] = []
    skipped: list[dict] = []
    for c in cands:
        layer = spec["layers"][c["layer"]]
        if layer_open[c["layer"]] >= int(layer["cap"]):
            skipped.append({"symbol": c["symbol"], "layer": c["layer"], "skipped": "层并发封顶"})
            continue
        if len(open_events) + len(accepted) >= int(spec["max_positions"]):
            skipped.append({"symbol": c["symbol"], "layer": c["layer"], "skipped": "总仓位上限"})
            continue
        layer_open[c["layer"]] += 1
        accepted.append(c)
    # 占槽之后才按 prio 排**下单顺序**（与引擎撮合优先级同义；不影响谁被拒）
    accepted.sort(key=lambda c: c["drop_r"] if spec["depth_prio"] else c["symbol"])
    return accepted, skipped


# ───────────────────────── 节流口径（共享出口 IP 的已知失效）─────────────────────────

def make_bucket():
    """给 `UmClient` 一个**不采信 IP 级校准**的令牌桶（参数与进程级桶完全一致）。

    ## 为什么（2026-10-24 线上实测，两端都复现）

    `HttpClient._note_usage` 会拿响应头 `X-MBX-USED-WEIGHT-1M` 校准令牌桶
    （`note_server_used`：`extra = 服务端已用 − 本地 60s 累计`，只补不撤）。
    **但那是 IP 级计数**，而本系统两边出口都是共享 IP：

    * 本机 → Clash（机场出口，与他人共享）；
    * 容器 → `host.docker.internal:7890` 的 mihomo（同样是机场节点）。

    ⇒ 服务端说"这个 IP 已用 5000/6000"，我们就得按 5000 节流 —— 而**我们自己每轮只花
    80 weight**（40 只 × klines weight 2）。实测后果（两端一致）：
    **每轮 40 只只有 23~33 只拉到、耗时 115~263s**，其余报 `CryptoBudgetError`
    ⇒ 那十几只当轮"没有行情" ⇒ **静默漏信号**。

    ## 关掉校准后安全吗（逐条对照，别只信一句话）

    1. **限速仍在**：桶速率不变（2400×0.75 = 30 weight/s，突发 180），
       `throttle` 也仍是开的 —— 40 只 weight 80 在容量内，不需要等；
    2. **真正的封禁仍会退避**：429/418/`-1003` 由 `HttpClient._wait_ban` 处理（全局、跨进程），
       校准只是"提前预防"，不是唯一的保护；
    3. **自己的用量仍记账**：`bucket.weight_total` / `X-MBX-USED-WEIGHT-1M` 仍在 `call_log` 里。

    ⚠️ 这是**显式**的局部修法：只作用于 `live_crypto.intraday` 构造的 client，
    **不改**共享模块默认行为（`scripts\\v2\\_cryptosrc.py` 一字未动，日更/回补链路照旧校准）。
    """
    from _cryptosrc import WeightBucket                      # noqa: PLC0415

    class _NoIpCalibration(WeightBucket):
        """同参数桶；唯一差别 = 不把"整个出口 IP 的用量"当成自己的。"""

        def note_server_used(self, used_weight) -> float:     # noqa: D401
            return 0.0

    return _NoIpCalibration()


# ───────────────────────── 一轮 ─────────────────────────

def run_round(*, env: str = "testnet", strategy_path: str | None = None,
              dry_run: bool = False, state: Path | None = None,
              now_ms: int | None = None, bars_override: dict | None = None,
              spec_override: dict | None = None, ledger_obj: Any | None = None,
              client: Any | None = None, reconcile_on: bool = True,
              max_new_entries: int | None = None) -> dict[str, Any]:
    """跑**一轮** 5m 事件引擎。返回结构化结果（人读由 CLI 渲染）。

    `bars_override` / `spec_override` / `ledger_obj` / `client` 只为**测试与回放对拍**注入。
    注入时走的是与生产**同一条代码路径**（只换对象），所以对拍结论才可信。
    """
    t0 = time.time()
    st = Path(state) if state is not None else _state()
    st.mkdir(parents=True, exist_ok=True)
    now = int(now_ms if now_ms is not None else time.time() * 1000)

    prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
    # 唯一落点：from_env + testnet-only 守卫（DEF-20261027-20，三入口同款）
    limits = risk_mod.load_limits_for_trading(env, prof)

    spec = spec_override or load_spec(strategy_path, engine=ENGINE)
    if spec_override is not None:
        # 注入 spec 的对拍/测试路径也要过同一道闸（否则"注入"就成了绕过判据的后门）
        assert_engine_can_carry(spec.get("params") or {}, engine=ENGINE)
    bar_ms = int(spec["bar_ms"])
    exec_on = os.environ.get("ADATA_CRYPTO_EXEC", "off").strip().lower() in (
        "1", "true", "on", "yes")
    out: dict[str, Any] = {
        "ok": True, "env": env, "strategy": spec["name"], "interval": spec["interval"],
        "exec_on": exec_on, "dry_run": dry_run, "risk_profile": prof,
        "limits": {"max_notional": limits.max_notional,
                   "max_gross_ratio": limits.max_gross_ratio,
                   "max_leverage": limits.max_leverage,
                   "max_orders_per_day": limits.max_orders_per_day},
        "bar_ms": bar_ms, "now_ms": now,
    }

    # ① 客户端 + 账户（只读）
    if client is None:
        # `budget_s=300`：一轮要拉 40 只 klines + 对账，缺省 120s 的墙钟预算不够
        # （2026-10-24 线上实测：40 只里 21 只报 CryptoBudgetError）。
        # `bucket=make_bucket()`：共享出口 IP 下不采信 IP 级用量校准（见 `make_bucket` 长注释）。
        client = UmClient(env=env, recv_window_ms=60_000, budget_s=300.0,
                          bucket=make_bucket())
        if not client.has_credentials:
            return {**out, "ok": False, "code": "NO_CREDENTIALS",
                    "message": "缺 BINANCE_API_KEY/SECRET（只从环境变量读）"}
        try:
            out["time_sync"] = {"offset_ms": round(client.sync_time().offset_ms, 1)}
        except Exception as e:                                    # noqa: BLE001
            out["time_sync"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    acct = _equity_of(client)
    out["account"] = acct
    led = ledger_obj or led_mod.Ledger(st / "ledger.duckdb")
    led.snapshot_account(equity=acct["equity"], wallet=acct["wallet"],
                         available=acct["available"], unrealized=acct["unrealized"],
                         margin_used=acct["margin_used"],
                         positions=[{"symbol": p.get("symbol"), "amt": p.get("positionAmt"),
                                     "entry_price": p.get("entryPrice"),
                                     "mark_price": p.get("markPrice"),
                                     "unrealized": p.get("unRealizedProfit"),
                                     "leverage": p.get("leverage"),
                                     "margin": p.get("positionInitialMargin")}
                                    for p in _positions_live(client)],
                         # 🔴 DEF-20261031-10 ②：`dry_run` 轮不许往 `equity` 心跳表插行
                         #    （否则"只算不发"也污染 H1/selfcheck C1 的心跳口径）。
                         #    ⚠️ **只能是 `dry_run`**：写成 `dry_run or not exec_on` 会让
                         #    `ADATA_CRYPTO_EXEC=off` 的**只读监测轮**完全不写心跳
                         #    ⇒ selfcheck C1 与 C3 对账一起变红（Lead 2026-11-01 明确禁止）。
                         dry=bool(dry_run))

    # ② 行情（只取已收盘 bar）
    #
    # 🔴 **快路径**（2026-10-24）：调度器每 60 秒敲一次门，但一根 5m bar 只该处理一次。
    #    按墙上时钟先算"该处理哪根 bar"，若已处理过就直接返回 —— **不拉行情**。
    #    没有这条的话，调度器 5 倍频率地拉 40 只标的（= 57,600 请求/天，纯浪费额度）。
    stamp = st / "intraday_last_bar"
    if bars_override is None and not dry_run:
        expected = (now // bar_ms) * bar_ms - bar_ms
        last_done0 = 0
        try:
            last_done0 = int((stamp.read_text(encoding="utf-8").strip() or 0))
        except (OSError, ValueError):
            pass
        if last_done0 >= expected:
            return {**out, "skipped": True,
                    "reason": f"bar {_iso(expected)} 已处理（快路径，未拉行情）",
                    "cur_bar_ms": expected, "seconds": round(time.time() - t0, 2)}
    if bars_override is not None:
        bars_by_sym = bars_override
        bars_meta = {"interval": spec["interval"], "override": True,
                     "last_bar_ms": max((b[-1]["t"] for b in bars_by_sym.values()
                                         if b), default=0)}
    else:
        bars_by_sym, bars_meta = fetch_bars(client, spec["symbols"], spec["interval"],
                                            limit=260, now_ms=now)
    out["bars"] = bars_meta
    if not bars_by_sym:
        return {**out, "ok": False, "code": "NO_BARS", "message": "一根可用 5m bar 都拿不到"}
    cur_bar_ms = int(bars_meta["last_bar_ms"])

    # ③ 幂等闸：同一根 bar 只处理一次（`<state>/intraday_last_bar`）
    last_done = 0
    try:
        last_done = int((stamp.read_text(encoding="utf-8").strip() or 0))
    except (OSError, ValueError):
        pass
    if (not dry_run) and last_done >= cur_bar_ms:
        return {**out, "skipped": True, "reason": f"bar {_iso(cur_bar_ms)} 已处理",
                "cur_bar_ms": cur_bar_ms, "seconds": round(time.time() - t0, 2)}
    out["cur_bar"] = {"open_ms": cur_bar_ms, "iso": _iso(cur_bar_ms)}

    # ④ 出场管理（先出场、后入场 —— 与回测"同标的不重叠"的时序一致）
    exits: list[dict] = []
    for p in manage_exits(led.open_events(), bars_by_sym, cur_bar_ms, spec):
        ev, b, reason = p["ev"], p["bar"], p["reason"]
        if reason is None:                     # 只是"最高价又涨了 / 又判了一根"
            upd: dict = {}
            if p["max_high"] != ev.get("max_high"):
                upd["max_high"] = p["max_high"]
            if p.get("last_judged_ms") != ev.get("last_judged_ms"):
                upd["last_judged_ms"] = p["last_judged_ms"]
            if upd:
                led.update_event(ev["event_id"], **upd)
            continue
        sym = ev["symbol"]
        fills_px, px_src = 0.0, ""
        exit_oid = None
        if exec_on and not dry_run:
            cid = make_cid("x", b["t"], sym)
            try:
                led.record_intent(cid, sym, "SELL", float(ev["qty"]), reduce_only=True)
                o = _order_placed(client, symbol=sym, side="SELL",
                                  qty=ev["qty"], cid=cid, reduce_only=True)
                exit_oid = o.get("orderId")
                led.record_order_result(cid, exit_oid, str(o.get("status") or "UNKNOWN"),
                                        {"order": o})
                fills_px, px_src = _fill_px(client, sym, o)
            except Exception as e:                        # noqa: BLE001
                led.record_order_result(cid, None, "ERROR",
                                        {"error": f"{type(e).__name__}: {e}"})
                exits.append({"symbol": sym, "event_id": ev["event_id"],
                              "reason": reason, "error": f"{type(e).__name__}: {str(e)[:160]}"})
                continue
        if not fills_px:
            fills_px = float(b["c"])
            px_src = px_src or "bar.close(dry)"
        pnl = (fills_px - float(ev["entry_px"])) * float(ev["qty"])
        led.close_event(ev["event_id"], exit_ts=_iso(b["t"]), exit_bar_ms=b["t"],
                        exit_px=fills_px, exit_reason=reason, pnl=pnl,
                        exit_order_id=exit_oid)
        exits.append({"symbol": sym, "layer": ev["layer"], "reason": reason,
                      "exit_px": fills_px, "pnl": round(pnl, 4),
                      "entry_px": float(ev["entry_px"]), "px_source": px_src,
                      "bar": _iso(b["t"]), "dry_run": bool(dry_run or not exec_on)})
    out["exits"] = exits

    # ⑤ 入场（信号 → 封顶 → 风控 → 下单）
    opens = led.open_events()
    last_exit_ms: dict[str, int] = {}
    for e in led.events(limit=5000):
        if e.get("exit_bar_ms"):
            last_exit_ms[e["symbol"]] = max(last_exit_ms.get(e["symbol"], 0),
                                            int(e["exit_bar_ms"]))
    accepted, skipped = select_entries(bars_by_sym, cur_bar_ms, spec, opens, last_exit_ms)
    entries: list[dict] = list(skipped)

    gross = sum(abs(float(p.get("positionAmt") or 0) * float(p.get("markPrice") or 0))
                for p in _positions_live(client))
    day_start = led.day_start_equity(_utc_date(now)) or 0.0
    n_orders_today = led.orders_today(_utc_date(now))
    allowed = frozenset(spec["symbols"])
    n_new = 0
    # 🔴 两个权益口径**必须分开**（DEF-20261031-02，与 `executor.execute` 逐字同义）：
    #    · `real_equity` = 真实权益 ⇒ 日亏急停基准（账户级风险）；
    #    · `sizing_eq`   = 收口后的**下单基数** ⇒ 只用于仓位规模。
    #    旧代码 AccountState 里塞的是原始权益、下注却用 sizing ⇒ 两侧口径不同源，
    #    cap 一旦小于真实权益就恒定假急停（intraday 引擎当前没在跑，但形态同款）。
    real_equity = float(acct["equity"])
    sizing_eq = risk_mod.sizing_equity(real_equity, limits)
    # 🔴 轮级闸（DEF-20261027-17）：与 `executor.execute` 同一份实现、同一份语义。
    #    旧实现每候选重建 `AccountState` 再手工 `gross += notional` —— 与 executor 的
    #    "轮初拍一次不推进"正好是同一件事的两套写法，任一漏改就是静默不一致。
    gate = risk_mod.RoundGate(
        limits=limits,
        state=risk_mod.AccountState(equity=sizing_eq, real_equity=real_equity,
                                   gross_notional=gross,
                                   # 🔴 账户级保证金占用闸的分子（老板 2026-11-03 令）：
                                   #    交易所真值 `totalPositionInitialMargin`。**必须传**
                                   #    —— `AccountState.margin_used` 缺省 `None` 时开仓单
                                   #    会被 `R_MARGIN_UNKNOWN` 拒（fail-closed，故意用来抓漏接线）。
                                   margin_used=acct["margin_used"],
                                   day_start_equity=day_start,
                                   orders_today=n_orders_today, allowed_symbols=allowed))
    for c in accepted:
        layer = spec["layers"][c["layer"]]
        if max_new_entries is not None and n_new >= max_new_entries:
            entries.append({"symbol": c["symbol"], "skipped": "本轮新开上限"})
            continue
        notional = sizing_eq * float(layer["weight"])
        price = float(bars_by_sym[c["symbol"]][-1]["c"])
        intent = risk_mod.OrderIntent(symbol=c["symbol"], side="BUY", notional=notional,
                                      reduce_only=False, leverage=float(layer["lev"]))
        d = gate.consider(intent)
        if not d.ok:
            # DEF-20261031-10 ②：dry 轮的风控拒单**不写事实表**，只落 dry_events.jsonl
            led.record_risk(d.code, c["symbol"], "BUY", notional,
                            {"reason": d.reason, "snapshot": d.snapshot},
                            dry=bool(dry_run))
            entries.append({"symbol": c["symbol"], "layer": c["layer"],
                            "rejected": d.code, "reason": d.reason})
            continue
        event_id = make_event_id(c["bar_ms"], c["symbol"], c["layer"])
        cid = make_cid("i", c["bar_ms"], c["symbol"])
        info = client.symbol_info(c["symbol"])
        qty = quantize_qty(Decimal(str(notional / price)), info)
        if qty is None:
            entries.append({"symbol": c["symbol"], "skipped": "数量量化后为 0"})
            continue
        try:
            if qty * Decimal(str(price)) < min_notional(info):
                entries.append({"symbol": c["symbol"], "skipped": "低于 MIN_NOTIONAL"})
                continue
        except Exception:                                         # noqa: BLE001
            pass
        entry_bar_ms = c["bar_ms"] + bar_ms
        planned_exit_ms = entry_bar_ms + int(layer["hold_bars"] - 1) * bar_ms
        rec = {"event_id": event_id, "symbol": c["symbol"], "layer": c["layer"],
               "entry_ts": _iso(entry_bar_ms), "entry_px": price, "qty": float(qty),
               "notional": notional, "leverage": float(layer["lev"]),
               "stop_px": price * (1.0 - float(layer["sl"])),
               "arm_px": price * (1.0 + float(layer["arm"])),
               "trail_px": float(layer["trail"]), "max_high": None,
               "entry_bar_ms": entry_bar_ms, "planned_exit_ms": planned_exit_ms,
               "hold_bars": int(layer["hold_bars"]), "status": "open",
               "meta": {"sig_bar_ms": c["bar_ms"], "drop_r": c["drop_r"],
                        "bb": {"ma": c["sig"]["ma"], "sd": c["sig"]["sd"]},
                        "px_source": "bar.close" if (dry_run or not exec_on) else "pending"}}
        placed = {"symbol": c["symbol"], "layer": c["layer"], "qty": float(qty),
                  "notional": round(notional, 2), "leverage": float(layer["lev"]),
                  "event_id": event_id, "dry_run": bool(dry_run or not exec_on)}
        if exec_on and not dry_run:
            try:
                client.set_leverage(c["symbol"], int(round(float(layer["lev"]))))
                led.record_intent(cid, c["symbol"], "BUY", float(qty))
                o = _order_placed(client, symbol=c["symbol"], side="BUY", qty=qty, cid=cid)
                led.record_order_result(cid, o.get("orderId"), str(o.get("status") or "UNKNOWN"),
                                        {"order": o})
                px_fill, px_src = _fill_px(client, c["symbol"], o)
                if not px_fill:
                    px_fill, px_src = price, "bar.close(fallback)"
                rec.update({"entry_px": px_fill, "stop_px": px_fill * (1.0 - float(layer["sl"])),
                            "arm_px": px_fill * (1.0 + float(layer["arm"])),
                            "entry_order_id": o.get("orderId")})
                rec["meta"]["px_source"] = px_src
                placed.update({"entry_px": px_fill, "exch_order_id": o.get("orderId"),
                               "status": str(o.get("status") or "UNKNOWN")})
            except Exception as e:                                # noqa: BLE001
                led.record_order_result(cid, None, "ERROR", {"error": f"{type(e).__name__}: {e}"})
                entries.append({"symbol": c["symbol"], "error": f"{type(e).__name__}: {str(e)[:160]}"})
                continue
        else:
            rec["meta"]["px_source"] = "bar.close(dry)"
        led.open_event(rec)
        opens.append(rec)
        n_new += 1
        # 敞口推进已由 `gate.consider()` 承担（DEF-20261027-17：轮内累计的**唯一落点**）
        entries.append(placed)
    out["entries"] = entries

    # ⑥ 快照 / 运行记录 / 对账
    if not dry_run:
        stamp.write_text(str(cur_bar_ms), encoding="utf-8")
    try:
        led.record_run(date=_utc_date(now),
                       strategy=f"{spec['name']}({spec['interval']})",
                       verdict="OK" if not [e for e in entries if e.get("error") or e.get("rejected")]
                       else "ATTENTION",
                       summary={"entries": len([e for e in entries if "event_id" in e]),
                                "exits": len(exits), "n_open": len(opens),
                                "risk_profile": prof, "dry_run": bool(dry_run or not exec_on)},
                       seconds=time.time() - t0)
    except Exception:                                             # noqa: BLE001
        pass
    out["events"] = led.event_summary()
    if reconcile_on and not dry_run:
        try:
            out["reconcile"] = _reconcile(
                client, led, spec, env=env,
                symbols=sorted({c["symbol"] for c in accepted}))
        except Exception as e:                                    # noqa: BLE001
            out["reconcile"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    out["seconds"] = round(time.time() - t0, 2)
    return out


def local_equity(led, positions: list[dict]) -> dict:
    """**本地推导**的权益快照（对账"本地那一侧"）—— 三引擎共用的唯一入口。

    🔴 为什么不能像旧实现那样 `"equity": dict(truth["account"])`（DEF-20261031-06/15，2026-11-01）：
    把**交易所的账户读数**塞进"本地"那一侧，对账就变成"自己跟自己比" ⇒ 权益维度永远零异常
    （假绿）。C2 新判据会把它识别成 `EQUITY_BASIS_EXCHANGE_COPY` 并**判红**（方向对，但会让容器
    unhealthy）⇒ 必须换成**独立推导**：

    ```
    wallet   = 基线 + Σ已实现盈亏 − Σ手续费 + Σ资金费 + Σ转账   （全部来自台账 `wallet_flows()`）
    unrealized = Σ qty × (mark_price − entry_price)        （本地持仓量 × 交易所**标记价**，非账户权益）
    equity   = wallet + unrealized                         （带 `equity_basis="ledger"` 标记）
    ```

    `positions` 要 `qty` / `mark_price` / `entry_price` 三项；缺标记价的持仓按 0 计（不拿开仓价冒充）。
    流水一律只取**基线之后**（`wallet_flows(since_ts=基线ts)`）——基线钱包已含基线之前的全部流水。
    """
    from .account import local_equity_snapshot, unrealized_from_positions, wallet_from_flows

    # 🔴 **基线 = 台账最早一次账户快照的 wallet**（2026-11-04 修，DEF-20261103-22 ①）
    #
    #    算式是「基线 + Σ流水」⇒ 基线必须是**流水累计的起点**。原实现写的是
    #    `led.last_equity()`，而那个方法是 `ORDER BY ts DESC LIMIT 1`（**最近**）
    #    ⇒ 把"已含这些流水的钱包"再加一遍流水 = 全部历史净流水被重复计入。
    #    实测：最近钱包 5160.2879 + 净流水 136.8210 = **5297.1089**（对账报的 local 一位不差），
    #    而正确值（最早 5000.0 + 136.8210）= 5136.8210 ⇒ 三条权益异常被 inflate 了 6.8 倍、
    #    连符号都翻了（账本登记的缺口是"本地**少** 19.17"，被这个 bug 变成"本地**多** 136.82"）。
    #    （没有快照 ⇒ 0，这是"早期无账"的诚实读数；对账会把 `equity_basis=ledger`
    #      与交易所读数分开比，不会因为基线粗而假绿。）
    base = 0.0
    base_ts: str | None = None
    try:
        first = led.first_equity()                   # ⚠️ 不是 `last_equity()`
        base = float((first or {}).get("wallet") or 0.0)
        base_ts = (first or {}).get("ts") or None
    except Exception:                                        # noqa: BLE001
        base = 0.0
        base_ts = None
    # 🔴 **流水必须套「基线之后」的窗口**（2026-11-04 加，DEF-20261104-05 ③ 配套）：
    #    基线钱包里**已经含了基线之前的全部流水**（实测：基线 5000.0 = 转账 5000.95036267
    #    − 早期 BTC 那笔亏 0.95036267）。不套窗口就会把那一段重复计入 —— 实测偏差恰好
    #    −0.95036267，正是"不套窗口"的特征。
    flows = led.wallet_flows(since_ts=base_ts)       # 本地流水四项合计（基线之后）
    # 🔴 `available` 必须减掉**保证金占用**（2026-11-04 修，DEF-20261103-22 ① 第二处）：
    #    `local_equity_snapshot()` 里 `available = equity − margin_used`，不传就按 0 算
    #    ⇒ 本地 available 恒等于 equity，与交易所的 available 相差**正好一个占用额**
    #    （实测 2026-11-03：+1194.83；2026-11-04：+421.69，两者都 ≈ 当刻 `margin_used`）。
    #    取值口径：用**台账最近一条 `equity` 快照的 `margin_used`**（交易所真值在落表那一刻的
    #    读数）——**不用**本轮新拉的交易所账户读数，这样"本地一侧"仍然完全来自台账，
    #    保持 DEF-20261031-06 要求的独立性（本地不与本次交易所读数自比自）。
    margin_used = 0.0
    try:
        last = led.last_equity() or {}
        margin_used = float(last.get("margin_used") or 0.0)
    except Exception:                                        # noqa: BLE001
        margin_used = 0.0
    wallet = wallet_from_flows(baseline=base,
                               realized_pnl=flows.get("realized_pnl", 0.0),
                               commission=flows.get("commission", 0.0),
                               funding=flows.get("funding", 0.0),
                               # 🔴 转账/划转（2026-11-04 老板拍板，DEF-20261104-05 ③）：
                               #    testnet = 资金重置拉回 5000；主网 = 真实充值/提现。缺这一项
                               #    本地钱包恒差一个转账额（实测 −21.66，其中 21.83 就是它）。
                               transfers=flows.get("transfers", 0.0))
    unreal = unrealized_from_positions([
        {"qty": p.get("qty", p.get("positionAmt")),
         "mark_price": p.get("mark_price", p.get("markPrice")),
         "entry_price": p.get("entry_price", p.get("entryPrice"))} for p in (positions or [])])
    return local_equity_snapshot(wallet=wallet, unrealized=unreal, margin_used=margin_used)


def _reconcile(client: UmClient, led, spec: dict, *, env: str,
               symbols: list[str] | None = None, engine: str = "intraday") -> dict:
    """本地台账 vs 交易所（**口径与 `tick.py` 一致**，别自己另发明一套）。

    三条独立价值（2026-10-23 定，见 `tick.py` 注释）：orders/trades = 过程账（真对账）；
    positions = 派生量（本地按 fills 聚合、均价取交易所）；equity = 结果量（本轮读数自检）。

    ⚠️ 只对**有仓位的标的 + 本轮下过单的标的**做 `sync_fills`（不是全 40 只）——
    否则每轮多 40 个 userTrades 请求（约 40s），在 5 分钟节拍里纯属浪费额度。
    """
    from .tick import sync_fills

    syms = sorted({*(symbols or []), *(e["symbol"] for e in led.open_events())})
    # 🔴 **本地侧必须套同一个时间窗**（2026-10-24 实测 bug）：
    #    `fetch_exchange_truth(trades_days=2)` 只拉交易所**最近 2 天**的成交，
    #    而 `led.fills_since()` 不带参数 = **全部历史** ⇒ 超过 2 天的本地记录
    #    全被对账器判成 `MISSING_ORDER（交易所没有）` ⇒ `zero_anomaly=False`
    #    ⇒ **H5 永远红 ⇒ 容器永远 unhealthy**。
    #    ⚠️ `positions` 仍用**全历史**聚合（持仓是累计量），只有 orders/trades 套窗口。
    _win = reconcile_window_since(2)   # 单一定义点：本地与交易所**必须**套同一个窗
    # 🔴 **第二个同源 bug（同轮实测）**：`fetch_exchange_truth` 不传 `symbols` 时，它只查
    #    **"当前有挂单 + 当前有持仓"** 的标的 —— 已平仓的标的（如 BTC）**压根不查它的成交**
    #    ⇒ 本地那几笔成交必然报 `MISSING_ORDER`（实测 8 条里 8 条都是这种）。
    #    ⇒ 必须把"**窗口内本地有成交的标的**"一并传进去。
    _win_syms = {f["symbol"] for f in led.fills_since(since_ts=_win) if f.get("symbol")}
    _all_syms = sorted(set(syms) | _win_syms)
    sync: dict = {"symbols": len(_all_syms), "fetched": 0, "added": 0}
    if _all_syms:
        try:
            sync = sync_fills(client, led, _all_syms, days=2)
        except Exception as e:                                    # noqa: BLE001
            sync = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    truth = rec_mod.fetch_exchange_truth(client, symbols=_all_syms or None, trades_days=2)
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
             "positions": local_positions, "equity": local_equity(led, local_positions)}
    report = rec_mod.reconcile(local, truth, env=env)
    # 🔴 2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）：与 `tick.py` 同形 ——
    #    先按缺口账本（`<state>/accepted_gaps.json`）分拣，再取 payload。
    #    `zero_anomaly` 吃豁免，但 `anomalies` / `anomaly_count` 照旧落盘，由 P4/C3/H5 按条数复核。
    if hasattr(report, "apply_accepted_gaps"):
        try:
            report.apply_accepted_gaps(led.path.parent)
        except Exception as e:                                 # noqa: BLE001
            sync["reconcile_gaps_error"] = f"{type(e).__name__}: {e}"
    payload = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    zero = bool(payload.get("zero_anomaly"))
    n_anom = payload.get("n_anomalies")
    if n_anom is None:
        n_anom = len(payload.get("anomalies") or [])
    led.record_reconcile(zero_anomaly=zero, verdict=str(payload.get("verdict")),
                         n_anomalies=int(n_anom), detail=payload)
    # 🔴 `live_core.health` 的 **H5** 判的就是这个文件（不是台账表）：
    #    只写表不写文件 ⇒ 容器永远 `unhealthy`（2026-10-24 实测踩到：
    #    `✗ H5 尚未跑过对账：/state/reconcile.json`）。口径与 `tick.py` 同形。
    try:
        rec_file = led.path.parent / "reconcile.json"
        tmp = rec_file.with_suffix(".json.tmp")
        # 🔴 2026-11-01（DEF-20261101-07，老板选 C）：与 `tick.py` 同形，**必须带 anomalies 明细**，
        #    否则 C3 只能看到「n=3」无法按 key 分拣已登记缺口 ⇒ 只能靠放宽判据变绿（不许）。
        _anoms = [{"kind": a.get("kind"), "key": a.get("key"), "symbol": a.get("symbol")}
                  for a in (payload.get("anomalies") or payload.get("items") or [])]
        tmp.write_text(json.dumps({"zero_anomaly": zero, "verdict": payload.get("verdict"),
                                   "n_anomalies": int(n_anom),
                                   "accepted_count": payload.get("accepted_count"),
                                   "anomalies": _anoms,
                                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "env": env, "engine": str(engine)}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, rec_file)
    except OSError as e:                                        # noqa: BLE001
        sync["reconcile_json_error"] = f"{type(e).__name__}: {e}"
    return {"verdict": payload.get("verdict"), "zero_anomaly": zero,
            "n_anomalies": int(n_anom),
            "accepted_count": payload.get("accepted_count"), "fills_sync": sync}


# ───────────────────────── CLI ─────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.intraday",
                                 description="5m 事件策略实盘引擎（一轮 = 一根已收盘 5m bar）")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    # 🔴 缺省**不读 env**：`load_spec(None)` 自己按「指针 > env > 缺省」解析；
    #    在这里读 env 会让它变成"显式参数"，把活跃指针架空（2026-10-28 验收 D2）。
    ap.add_argument("--strategy", default=None,
                    help="显式策略路径（缺省按 活跃指针 > ADATA_CRYPTO_STRATEGY_FILE > 内置缺省）")
    ap.add_argument("--state", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-reconcile", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--show-spec", action="store_true", help="只打印解析出的策略参数后退出")
    a = ap.parse_args(argv)

    if a.show_spec:
        spec = load_spec(a.strategy)
        slim = {k: v for k, v in spec.items() if k != "params"}
        print(json.dumps(slim, ensure_ascii=False, indent=2))
        return 0
    try:
        res = run_round(env=a.env, strategy_path=a.strategy, dry_run=a.dry_run,
                        state=Path(a.state) if a.state else None,
                        reconcile_on=not a.no_reconcile)
    except RuntimeError as e:                    # guard_profile 等 fail-closed
        if a.json:
            # 🔴 `command` 必在（DEF-20261110-71，2026-11-11）：冻结清单 §1.A 的顶层形态 =
            # `{schema, ok, command, data}`；三个顶层 --json 出口此前**一个都没有**
            # `command` ⇒ 通用解析器按命令名聚合时这条归不了类（错误分支也一样要能归）。
            print(json.dumps({"schema": 1, "ok": False, "command": "live_crypto intraday",
                              "error": {"code": "REJECTED", "message": str(e)}},
                             ensure_ascii=False))
        else:
            print(f"[rejected] {e}", file=sys.stderr)
        return 1
    except Exception as e:                                        # noqa: BLE001
        if a.json:
            print(json.dumps({"schema": 1, "ok": False, "command": "live_crypto intraday",
                              "error": {"code": "error",
                                        "message": f"{type(e).__name__}: {e}"}},
                             ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    if a.json:
        # 成功分支：`res` 是**自有键集**（含 strategy/interval/bars/account/…），不能再塞进
        # `data` 子对象（会破存量消费者）。这里只**补一个 `command` 键**（不缺、不覆盖）：
        # `{**res, "command": ...}` —— 若 `res` 自带同名键则以本处为准（命令名是产物常量）。
        print(json.dumps({**res, "command": "live_crypto intraday"},
                         ensure_ascii=False, default=str))
        return 0 if res.get("ok", True) else 1
    if res.get("skipped"):
        print(f"[skip] {res.get('reason')}")
        return 0
    acct = res.get("account") or {}
    print(f"=== {res['strategy']} {res['interval']} · bar {res.get('cur_bar', {}).get('iso')} "
          f"· env={res['env']} · profile={res['risk_profile']} "
          f"· exec={'on' if res['exec_on'] else 'off'}{'·dry' if res['dry_run'] else ''} ===")
    print(f"权益 {acct.get('equity')}  可用 {acct.get('available')}  "
          f"保证金占用 {acct.get('margin_used')}")
    print(f"行情 {res['bars'].get('n_symbols')}/{len(load_spec(a.strategy)['symbols'])} 只到位"
          f"（错误 {res['bars'].get('n_errors', 0)}）")
    for e in res.get("exits") or []:
        if e.get("error"):
            # 🔴 **平仓失败必须显式打出来**（2026-10-24 实测教训）：原先这行只打
            #    `{reason} {entry_px} → {exit_px} pnl=`，而异常分支没有那些字段 ⇒
            #    日志永远显示 `expiry None → None pnl=None`，看起来像"没到期待平"，
            #    实际是**下单被拒**（`qty` 是 float）已连错 8 小时。
            print(f"  出场失败 {e.get('symbol'):14s} {e.get('reason'):6s} {e.get('error')}")
            continue
        print(f"  出场 {e.get('symbol'):14s} {e.get('reason'):6s} "
              f"{e.get('entry_px')} → {e.get('exit_px')}  pnl={e.get('pnl')}")
    for e in res.get("entries") or []:
        if e.get("skipped") or e.get("rejected") or e.get("error"):
            print(f"  跳过 {e.get('symbol'):14s} {e.get('skipped') or e.get('rejected') or e.get('error')}")
        else:
            print(f"  开仓 {e.get('symbol'):14s} {e.get('layer'):6s} qty={e.get('qty')} "
                  f"名义={e.get('notional')} {e.get('leverage')}x")
    ev = res.get("events") or {}
    print(f"事件仓 开{ev.get('n_open')} 平{ev.get('n_closed')} 累计pnl={ev.get('pnl_closed')}")
    if res.get("reconcile"):
        r = res["reconcile"]
        print(f"对账 {r.get('verdict')}({r.get('n_anomalies')})")
    print(f"用时 {res.get('seconds')}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
