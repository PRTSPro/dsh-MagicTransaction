# -*- coding: utf-8 -*-
r"""selfcheck.py —— 加密实盘的**运行体检**（一条命令回答"策略在服务器上正确运行吗"）。

跑法（容器内）：`python -m live_crypto.selfcheck`
    容器外：`远端部署.py ssh -- 'docker exec adata-crypto python -m live_crypto.selfcheck'`

## 为什么要有它（2026-10-25 老板令「你先去确定一下策略正在服务器正确运行」）

原来判断"在不在跑"只能手工翻日志，而**"在跑"不等于"正确运行"**：
2026-10-24 那次事故里，容器 `healthy`、日志每 5 分钟一行、对账零异常 ——
但**到期平仓连续失败 96 次**，仓位挂了一整天。手工看日志根本看不出来。

## 十四条判据（C1~C14；每条都能单独变红；C6 只报不判；C11 黄/红两档）

| 判据 | 查什么 | 红了说明 |
|:--|:--|:--|
| **C1 心跳** | 台账 `equity` 最近两条间隔 ≤ 90s | 调度器停了 / 卡死 |
| **C2 bar 新鲜** | `intraday_last_bar` / `magic_last_bar` 距现在 ≤ 8 分钟（5m bar + 容差） | bar 不推进 = 引擎没在算 |
| **C3 对账** | `reconcile.json` 的 `zero_anomaly` | 账对不上 |
| **C4 卡仓** | 没有 `status='open'` 且已过 `planned_exit_ms + 2根` 的事件 | **到期了没平掉**（10-24 事故正是这个） |
| **C5 下单失败** | 最近 24h `orders.status='ERROR'` 计数 | 下单被拒在反复重试 |
| **C6 风控事件** | 最近 24h `risk_events` 计数（只报告不判红） | 有单被风控挡住 |
| **C7 信号未落单** | 最近 30 轮里**计划要下单（`planned>0`）却 0 落单**且 exec 开着 | 策略算出目标但引擎没落地（10-24 那类静默失败）。🔴 2026-10-31 改口径：旧口径 `targets>0` 恒真（`map_targets` 对 `signal=0` 也写 0.0 ⇒ 恒 40）⇒ 稳态常红；现按 `planned` 判，旧格式跳过、最新交易轮缺 `planned` 判红 |
| **C8 持仓在白名单外**（2026-10-27 加，**只报不拦**） | 最新持仓快照里 `amt≠0` 的标的是否都在 `<state>/liquidity.json` 的 narrowed 白名单内 | 标的掉出白名单 ⇒ **平仓单会被 R_SYMBOL 拒**（老板 2026-10-27 选"保持 fail-closed + 只报警"） |
| **C9 bars 缓存覆盖**（2026-10-27 加；2026-10-28 按周期） | `bars_cache.stats()`：判据随**活跃策略周期**（5m/layer_event ⇒ 完整 4h 桶 ≥ 60；其它 ⇒ bar 根数 ≥ min_bars），且水位落后 ≤ 2 根本周期 bar | 窗口不够 ⇒ 策略 4h 腿口径失真（DEF-20261027-14，magic 引擎专用） |
| **C10 对账非空转**（2026-11-01，DEF-20261031-06 ④） | 台账 `reconcile` 表最近 N 条的 `checked.orders/trades`：**全都为 0** ⇒ 红 | 对账在跑但**一条都没比过**（旧实现只比 openOrders，MARKET 单恒 0）⇒ "零异常"是假的 |
| **C12 持仓有策略止损单**（2026-11-11 加） | 轮明细 `signal_stops`：`refused>0` 红 / `ok=False` 红 / `已覆盖 < n_positions − not_held` 红；`not_held`（lb 腿设计性无价位）⇒ **黄 + 列符号**，不静默放过、也不把容器打 unhealthy | 有持仓但**没有交易所侧止损**（容器挂了就裸奔）—— testnet T1~T4 验过"挂得上"之后才加，避免判据红在一片"挂不上"上 |
| **C11 业务非空转**（2026-11-01，DEF-20261031-09 ②；**2026-11-10 老板签字 + 口径更正**） | `magic_rounds.jsonl` 里**连续空决策点**数（**1 点 = 活跃策略的「信号栅格」**，如 `grid_hours=4` ⇒ 4 小时/点；执行 bar 只是盯市栅格）：**黄 ≥ 35 / 红 ≥ 73**；另有一条**独立硬判据**：连续 `NOFILL_STREAK_N` 轮「`planned>0` 但 `placed==0`（且不是"已到目标"的合法拒单）」⇒ 直接红并报 `rejected_codes` | 引擎每轮都在跑（C1/C2 绿）却**连续空窗超过历史最长**（11-08 基线：一年 n=74 段、按 4h 栅格点计，P95=34 / 最长 72）⇒ 要么 EXEC 被关、要么目标解析死住、要么调度器空转；后一条抓的是"信号堆住不下单" |
| **C13 豁免登记有效性**（2026-11-13 加，DEF-20261113-05） | 逐条扫 `<state>/accepted_gaps.json`（**与当天有没有异常无关**）：`复核日` < 今天 ⇒ 红 / ≤7 天 ⇒ 黄 / `状态==open`、复核日读不懂、重复键 ⇒ 红；账本缺但 `reconcile.json` 在 ⇒ 红；两者都不在 ⇒ 不适用 | **用过期的登记当豁免**：异常消失后（delta 回到容差内）那条登记谁也看不见，而它背后的授权（如"先复核再续期到 2026-11-16"）其实已用完 ⇒ 差异再出现时只能靠放宽容差变绿（硬边界第③类） |
| **C14 资金费同步**（2026-11-15 加，REQ-20261115-05） | `<state>/funding_sync_ok_at`（`tick.sync_funding` 每次成功后写的水位）：缺失 ⇒ 红 / 距现在 > `max(2h, 2×策略周期+15min)` ⇒ 红（同步挂在 magic **慢路径**上，节奏 = 策略周期：4h 策略的正常节奏就是 4h 一次，写死 2h 会天天假红） | 资金费**入账停摆**：`sync_funding` 原先只挂在 `tick.run_tick`，magic 模式从不调用 ⇒ 2026-11-06~11-15 停了 10 天、漏 13 笔 +0.7027 USDT，权益对账由恒差 +0.5598 翻成 −0.5403，**无人发现**。🔴 刻意不用 `max(funding.ts)`：空仓时没有流水，会把"空仓"误判成"停摆"（假红） |

退出码：`0` 全绿 / `1` 有红。`--json` 给 envelope。`--healthcheck` 给容器
HEALTHCHECK / systemd 用的单行输出（rc 同义）—— 见 DEF-20261031-09 ③ 的驱动口径。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 300_000           # 5m（**缺省**；判据实际按活跃策略的周期折算，见 C2／C9）
#: bar 新鲜度的**容差**：bar 收盘后引擎还要等调度间隔 + 一轮计算才写 marker。
#: 判据上限 = **本周期** bar 宽度 + 本容差 ⇒ 5m = 8 分钟（与旧口径逐位一致）、15m = 18 分钟。
STALE_TOLERANCE_MS = 3 * 60_000
STALE_LIMIT_MS = BAR_MS + STALE_TOLERANCE_MS      # 5m 策略的缺省上限（8 分钟）
#: C7 里算作「**已到目标、无需再动**」的拒单码（不是"信号丢了"）：
#: 目标与持仓的差额小于最小名义 / 不可量化 ⇒ 引擎拒单是**正确**行为（不硬凑一张垃圾单）。
AT_TARGET_REJECT_CODES = ("BELOW_MIN_NOTIONAL", "QTY_UNQUANTIZABLE")
HEARTBEAT_LIMIT_S = 90
#: C10 回看多少条对账裁决（缺省 50 条 ≈ 5m 引擎 4 小时 / 15m 引擎 12 小时）
RECONCILE_VACUOUS_LOOKBACK = 50
#: C11「连续空决策点」的 **黄/红** 阈值（老板 2026-11-10 09:3x 签字：「改成 35/73 点」）。
#:
#: **1 个决策点 = 活跃策略的「信号栅格」**（**不是**执行 bar；`grid_hours=4` ⇒ 4 小时/点，
#: 见 `_idle_point_ms` 的两条证据）。取不到 `grid_hours` ⇒ 回落执行 bar 宽度并在叙述里注明。
#: 🔴 2026-11-10 口径更正：原实现写成"1 点 = 1 根执行 bar"，73 点 = 18.25 小时就判红
#: ⇒ 4h 栅格策略**永久红**（18 小时只有 4.5 个 4h 点，连基线中位 10 点都不到）。
#:
#: 依据 = 2026-11-08 空窗基线实测（最近一年 n=74 段，**按 4h 栅格点计**）：
#:   中位 **10** / P75 **18** / P90 **27** / P95 **34** / P99 **65** / 最长 **72**；
#:   （基线自证：15 个空决策点 ↔ 空窗 ≈61.7h ⇒ 1 点 ≈ 4.1h）
#:   （换"无成交"口径则是 黄 25 / 红 71 —— 本判据取"无业务动作"口径，即上面那组数）
#: ⇒ **黄 35** = P95（34）之外一格（"这一年里只有 5% 的空窗这么长"）；
#:    **红 73** = 历史最长（72）+ 1（"这一年里从没出现过这么长的空窗"）。
#: 原 24h 口径的病（老板 11-08 原话）：「该判据在正常行情下三成时间天然是红的，
#: 不具备故障分辨力」—— 也就是"习惯性红 = 判据失效"（本仓反复踩的同一族缺陷）。
IDLE_WARN_POINTS = float(os.environ.get("ADATA_SELFCHECK_IDLE_WARN") or 35.0)
IDLE_RED_POINTS = float(os.environ.get("ADATA_SELFCHECK_IDLE_RED") or 73.0)
#: C11 **独立硬判据**：连续 N 轮「`planned>0` 但 `placed==0`」⇒ 直接判红（报 `rejected_codes`）。
#:
#: 为什么单列一条（不许被上面的"空决策点"改造放宽）：`planned>0` 在"空决策点"口径里算
#: **业务动作**（会重置空窗计数）⇒ 若只有空窗判据，"信号堆住不下单"会被算成"有动作"而永远绿。
#: 这条防的正是这个：**"策略就是没信号"** 与 **"信号出了但一张没落地"** 是两件事。
#: 缺省 3 轮（＝ 3 个**执行轮** ≈ 45 分钟@15m 执行轮；本判据按**轮**算，**不按栅格点**算
#: —— 漏单是"每轮想下却没下"的事件流，跟 4h 信号栅格无关）；单轮网络抖动/一次重试不算连续。
#: 口径与 C7 互补：C7 看"最近 30 轮窗口里有没有漏落单"，本条看"**最近连续**几轮都漏"。
NOFILL_STREAK_N = int(os.environ.get("ADATA_SELFCHECK_NOFILL_STREAK") or 3)
#: C11 读多少轮明细（`magic_rounds.jsonl` 自身滚动保留 500 条 ≈ 5.2 天@15m 执行轮；
#: 读满即可）。⚠️ **实测上限**：500 轮 ≈ 125h ≈ **31 个 4h 栅格点** ⇒ 4h 栅格策略的
#: 红线（73 点 = 292h ≈ 12 天）**在这份留存里够不到**（见 `.agents/docs/history/域演进与审查记录.md` 2026-11-10 节
#: "已知限制"）。🟢 2026-11-12（REQ-20261112-04）**已补齐**：窗口外的起点由
#: 「业务动作水位 `<state>/magic_last_action.json`」（**单调只增**，`magic.py` 每轮真动作时推进）
#: 与「台账 `orders.max(intent_ts)`（**下界**：只含真下单尝试）」兜底 —— 见 `_idle_ext_last_ms`；
#: 不再靠扩 `ROUND_LOG_MAX`（500 轮是留存与解析成本的有意权衡）。
IDLE_LOOKBACK_ROUNDS = 2000
#: C3 对账新鲜度阈值（DEF-20261027-18）：缺省 11 分钟 = 2 根 5m bar + 60s 余量
#: （老板 2026-10-27 拍板的口径：对账死了要在个位数分钟内被发现，而不是等 14 天 soak）。
#: 可用 `ADATA_RECONCILE_STALE_S` 覆盖（daily 引擎 15 分钟一轮，需要调大）。
RECONCILE_STALE_S = float(os.environ.get("ADATA_RECONCILE_STALE_S") or 660.0)


def _load_reconcile_age():
    """把「ts 距今多少秒」的**唯一定义点**（`live_core.health.reconcile_age_s`）接进来。

    H5 与 C3 必须用同一份时限口径 —— 两处各写一个阈值正是 DEF-20261027-18 的成因。
    容器里 `PYTHONPATH=/opt/adata/apps` 直接可导入；以脚本方式直接跑时把 `apps/` 补进
    sys.path 再试一次。**真导不到就返回 None，由 C3 判红**（判据缺失 ≠ 通过）。
    """
    try:
        from live_core.health import reconcile_age_s  # noqa: PLC0415
        return reconcile_age_s
    except Exception:                                     # noqa: BLE001
        pass
    apps = Path(__file__).resolve().parents[1]
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    try:
        from live_core.health import reconcile_age_s  # noqa: PLC0415
        return reconcile_age_s
    except Exception:                                     # noqa: BLE001
        return None


_reconcile_age_s = _load_reconcile_age()


def _load_gaps_ledger_audit():
    """把「豁免账本自身是否有效」的**唯一定义点**（`live_core.health.gaps_ledger_audit`）接进来。

    与 `_load_reconcile_age` 同款两段式导入（容器里 PYTHONPATH 已给；脚本方式跑时补 `apps/`）。
    **真导不到就返回 None，由 C13 判红** —— 判据缺失 ≠ 通过。
    """
    try:
        from live_core.health import gaps_ledger_audit   # noqa: PLC0415
        return gaps_ledger_audit
    except Exception:                                     # noqa: BLE001
        pass
    apps = Path(__file__).resolve().parents[1]
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    try:
        from live_core.health import gaps_ledger_audit   # noqa: PLC0415
        return gaps_ledger_audit
    except Exception:                                     # noqa: BLE001
        return None


_gaps_ledger_audit = _load_gaps_ledger_audit()


def _load_recon_content_judges():
    """把对账**内容**判据的唯一定义点（`live_core.health`）一次接进来（2026-12-02）。

    五件套：`has_anomalies`（"有没有异常"的唯一判据）/ `reconcile_anomalies_consistent`
    （明细齐不齐）/ `sort_accepted_gaps`（按 key 比缺口账本）/ `gaps_all_accepted` /
    `gaps_note`。**真导不到就返回 None，由 C3 判红** —— 判据缺失 ≠ 通过（与上面两个 loader 同款）。

    为什么要收进来：C3 原来**自己复制了一份**缺口账本比对逻辑，而 P4/H5 用的是
    `live_core.health`。两份语义（`状态` 是否 `lower()`、`复核日` 读不懂怎么算）已经出现
    细微差异 ⇒ 同一个 state 在不同判据里可能一绿一红。现在只留一份实现。
    """
    names = ("has_anomalies", "reconcile_anomalies_consistent", "sort_accepted_gaps",
             "gaps_all_accepted", "gaps_note")
    for attempt in (0, 1):
        try:
            import live_core.health as H                     # noqa: PLC0415
            return {n: getattr(H, n) for n in names}
        except Exception:                                    # noqa: BLE001
            if attempt:
                return None
            apps = Path(__file__).resolve().parents[1]
            if str(apps) not in sys.path:
                sys.path.insert(0, str(apps))
    return None


_recon_judges = _load_recon_content_judges()


def _state_dir() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


def _ledger_path(state_dir: Path | None = None) -> Path:
    """台账路径。`state_dir` 显式传入时**跟随它**（2026-11-01 修）。

    旧实现只看环境变量 `ADATA_STATE_DIR` ⇒ `check(state_dir=X)` / `--state-dir X`
    只换了 bar/reconcile/rounds 的目录，台账却仍指 `ADATA_STATE_DIR`（缺省 `.`）——
    `--state-dir` 变成"半生效"的参数，测试里会静默读到仓根的库。
    """
    p = Path(os.environ.get("ADATA_CRYPTO_LEDGER")
             or ((Path(state_dir) if state_dir else _state_dir()) / "ledger.duckdb"))
    return p


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def check(state_dir: Path | None = None, *, now_ms: int | None = None) -> dict:
    """返回 `{"ok": bool, "checks": [...]}`；不抛异常（失败也进结果）。"""
    import duckdb                                       # noqa: PLC0415

    sd = Path(state_dir) if state_dir else _state_dir()
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    out: list[dict] = []

    def add(cid: str, name: str, ok: bool, detail: str,
            level: str | None = None) -> None:
        """追加一条判据。`level` 三档 `ok / warn(黄) / fail(红)`（2026-11-10 加）。

        🔴 **黄不改 rc**（`ok` 仍为 True）：它是"值得人看一眼"的预警，不是故障
        —— 否则 C11 黄线会把容器 healthcheck 打成 unhealthy，等于把预警做成停机。
        但必须落进结果（`level` 字段）**并且**在叙述里带「⚠ 黄」，
        否则"黄"就成了看不见的状态（本仓踩过"不适用=绿"的同族坑）。
        """
        lv = level or ("ok" if ok else "fail")
        out.append({"id": cid, "name": name, "ok": bool(ok), "level": lv,
                    "detail": detail})

    # ── C2 bar 新鲜（不依赖台账，最先查）──
    # 🔴 两种引擎的状态文件名不同（`intraday.py` = `intraday_last_bar`，
    #    `magic.py` = `magic_last_bar`）—— 取**存在且最新**的那个，
    #    否则切到 magic 模式后 C2 会一直报"读不到"（假红，2026-10-27 切引擎时踩到）。
    # C3 的新鲜度上限随周期放大：`max(660, 2 根本周期 bar + 60s)`（见 C3 分支注释）。
    bar_file, last_bar, best = None, None, -1
    # 🔴 2026-11-04（magicr5 15m 上线时踩到，与 P3 同一个病）：**按活跃策略的周期折算**。
    #    15m 策略的 marker 每 15 分钟才推一次 ⇒ 按 5m 折算"距今"必然超 8 分钟上限 ⇒
    #    C2 大部分时间假红（实测报错文本自己露了馅：bar 标 13:45 却写"13:50 收盘"，
    #    那是 5m 的口径）。取不到 spec ⇒ 回落 5m（5m 策略逐位不变）。
    bar_ms, iv_note = BAR_MS, "5m"
    try:
        from .intraday import load_spec                        # noqa: PLC0415

        _spec = load_spec(None)
        bar_ms = int(_spec.get("bar_ms") or BAR_MS)
        iv_note = str(_spec.get("interval") or "5m")
    except Exception:                                          # noqa: BLE001
        pass
    # 🔴 2026-11-04：`reconcile.json` 只在**完整轮**里写，而 N 分钟周期的完整轮每 N 分钟才一次
    #    ⇒ 固定 660s 上限对 15m 策略必然周期性假红（实测重启后 13.9 分钟 > 11 分钟）。
    #    上限 = `max(660s, 2 根本周期 bar + 60s)` ⇒ 5m 仍是 660s（逐位不变）、15m 是 1860s。
    reconcile_stale_s = max(float(RECONCILE_STALE_S),
                            2.0 * int(bar_ms) / 1000.0 + 60.0)
    stale_limit_ms = int(bar_ms) + STALE_TOLERANCE_MS
    for cand in (sd / "intraday_last_bar", sd / "magic_last_bar"):
        try:
            # 2026-12-03：印记格式扩成 `bar:信号表指纹`（见 magic.run_round 的 bar 闸）；
            # 兼容旧格式（纯整数）。取冒号前那段 = bar 时间戳。
            _raw = cand.read_text(encoding="utf-8").strip()
            v = int(_raw.split(":", 1)[0])
        except (OSError, ValueError):
            continue
        if v > best:
            best, bar_file, last_bar = v, cand, v
    if bar_file is None:
        add("C2", "bar 新鲜", False,
            f"读不到 intraday_last_bar / magic_last_bar（{sd}）")
    else:
        # 🔴 **判据基准是 bar 的「收盘时刻」，不是「开盘时刻」**（2026-10-27 修）：
        #    两个引擎存的都是 bar 的 **open_ms**（`<engine>_last_bar`）。
        #    一根 5m bar 在 open+5min 才收盘、才能被处理 ⇒ 用 open 直接比"距今"
        #    会**恒定多算 5 分钟**，把正常状态判成红（实测 07:49 时 last_bar=07:40
        #    被算成 558s，而它 07:45 才收盘、实际只"老"了 4 分钟）。
        closed_ms = last_bar + int(bar_ms)
        age_ms = now - closed_ms
        add("C2", "bar 新鲜", age_ms <= stale_limit_ms,
            f"{bar_file.name} 最后处理 bar {_iso(last_bar)}（{_iso(closed_ms)} 收盘，{iv_note}），"
            f"距今 {age_ms/1000:.0f}s（上限 {stale_limit_ms/1000:.0f}s"
            f" = {int(bar_ms)//60000} 分钟 bar + {STALE_TOLERANCE_MS//60000} 分钟容差）")

    # ── C3 对账（内容 + **新鲜度**）──
    # 🔴 DEF-20261027-18（2026-10-27 修）：原来只判 `zero_anomaly` 的**内容**。
    #    引擎一旦不再写这个文件（magic 的两条早退路径都在 `_reconcile` 之前 return），
    #    文件就永远停在最后一次成功值上 ⇒ C3 永久绿。现在补 ts 判据：
    #    缺 ts / ts 读不懂 / 超阈值 都判红。`ts` 一直是有写的，只是从来没消费者。
    rec_file = sd / "reconcile.json"
    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        # 🔴 2026-12-02（DEF-20261103-22 方案 B，Leader 走 D6 签字）：内容判据的**入口**
        #    从聚合字段 `zero_anomaly` 改成**看明细条数**（`has_anomalies`）。
        #    原因：`zero_anomaly` 已改吃缺口账本 ⇒ 异常"全部已登记且未过复核日"时它是 true，
        #    而明细里的条目照旧在。此时若还按字段跳过，「已过复核日 / 未登记 key /
        #    明细被截断」三件事全被跳过 —— 结论（绿）与明细（仍有异常）分离，正是本单要堵的假绿。
        #    ⚠️ 比对语义仍只留一份：`live_core.health.sort_accepted_gaps()`（与 P4 / H5 共用），
        #    本处只接线，不再自己复制一份（旧实现复制的那份连 `状态` 的大小写处理都不同）。
        _J = _recon_judges
        gaps = {"accepted": [], "unregistered": [], "expired": [], "open": [],
                "error": None, "n_seen": 0, "n_items": 0}
        content_ok = _J is not None and not _J["has_anomalies"](rec)
        if _J is None:
            gaps["error"] = "判据缺失：live_core.health 导入失败"
        elif _J["has_anomalies"](rec):
            # 🔴 先验文件自洽（明细齐不齐），再按 key 比对账本 —— 否则"没有明细"会被蒙混成绿
            _shape = _J["reconcile_anomalies_consistent"](rec)
            if _shape:
                gaps["error"] = f"文件不自洽：{_shape}"
            else:
                gaps = _J["sort_accepted_gaps"](rec.get("anomalies") or [], sd)
                content_ok = bool(_J["gaps_all_accepted"](gaps))
        age = _reconcile_age_s(rec) if _reconcile_age_s is not None else None
        if _reconcile_age_s is None:
            add("C3", "对账", False,
                "新鲜度判据不可用（live_core.health 导入失败）—— 判据缺失不许当绿")
        elif not content_ok:
            add("C3", "对账", False,
                f"verdict={rec.get('verdict')} n={rec.get('n_anomalies')} ts={rec.get('ts')}"
                f"｜未登记 {len(gaps['unregistered'])} {gaps['unregistered'][:3]}"
                f"· 过期 {len(gaps['expired'])} {gaps['expired'][:3]}"
                f"· open {len(gaps['open'])}· 已登记豁免 {len(gaps['accepted'])}"
                + (f"· {gaps['error']}" if gaps["error"] else ""))
        elif age is None:
            add("C3", "对账", False,
                f"对账文件缺 ts / 读不懂（ts={rec.get('ts')!r}）⇒ 无法判新鲜度，不许当绿")
        elif age > reconcile_stale_s:
            # 🔴 2026-11-04（magicr5 15m 上线时踩到，与 C2/P3 同一个病）：`reconcile.json`
            #    只在**完整轮**里写，而 15m 策略的完整轮每 15 分钟才一次 ⇒ 固定 11 分钟上限
            #    必然周期性假红（实测重启后 13.9 分钟 > 11 分钟）。上限改为
            #    `max(660, 2 根本周期 bar + 60s)` ⇒ 5m 仍是 660s（逐位不变）、15m 是 1860s。
            add("C3", "对账", False,
                f"对账**不再更新** {age / 60:.1f} 分钟 > {reconcile_stale_s / 60:.0f} 分钟"
                f"（{iv_note}；文件停在 ts={rec.get('ts')}，内容仍是 zero_anomaly ⇒ 旧值假绿）")
        else:
            _acc_note = (f"（其中 {len(gaps['accepted'])} 条为已登记缺口、未过复核日）"
                         if gaps.get("accepted") else "")
            add("C3", "对账", True,
                f"verdict={rec.get('verdict')} n={rec.get('n_anomalies')} "
                f"ts={rec.get('ts')}{_acc_note}"
                f"（{age / 60:.1f} 分钟前，上限 {reconcile_stale_s / 60:.0f} 分钟）")
    except Exception as e:                                # noqa: BLE001
        add("C3", "对账", False, f"读不到 {rec_file}：{type(e).__name__}: {e}")

    # ── C13 豁免登记有效性（2026-11-13，DEF-20261113-05）──
    #    与 C3 **互补**（不是重复）：C3 只看"**当前出现的**异常有没有登记"；
    #    本判据只看"**登记本身**还作不作数" ⇒ 异常消失后（delta 回到容差内）
    #    **过期登记仍然会红**。这正是 2026-11-13 实测到的盲区：`available_balance`
    #    不再有差异 ⇒ 不再出现在 anomalies 里 ⇒ 它那条 2026-11-08 的过期复核日
    #    谁也看不见。语义（过期/即将到期/open/读不懂/重复键）**全部在 health.py 一处**，
    #    本处只负责接线与呈现（不复制判据，防三处漂移）。
    #    只读 `<state>/accepted_gaps.json` + 判在不在 `reconcile.json` ⇒ 放在台账分支之前。
    try:
        if _gaps_ledger_audit is None:
            add("C13", "豁免登记有效性", False,
                "判据缺失：live_core.health.gaps_ledger_audit 导入失败 —— 判据缺失不许当绿")
        else:
            _c13 = _gaps_ledger_audit(sd)
            add("C13", "豁免登记有效性", _c13["ok"], _c13["detail"], level=_c13["level"])
    except Exception as e:                                # noqa: BLE001
        add("C13", "豁免登记有效性", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

    # ── C14 资金费同步（2026-11-15，REQ-20261115-05）──
    #    病灶：`sync_funding` 的**唯一调用点**是 `tick.run_tick`（tick.py:833），而生产跑的是
    #    `ADATA_CRYPTO_MODE=magic`（`magic.run_round` 只调 `sync_fills`）⇒ 自 2026-11-06
    #    切过来后资金费**永久停更**：实测 11-15，`funding` 末行停在 11-05T08:00，
    #    交易所侧已 15 笔、本地缺 13 笔（+0.7027 USDT），**10 天无人发现**；
    #    权益对账也因此从恒差 +0.5598 翻成 −0.5403。
    #    判据 = **同步水位** `<state>/funding_sync_ok_at`（`tick.sync_funding` 每次成功后写，
    #    两种引擎共用一份）：缺失 ⇒ 红（从未成功同步）；距现在 > 2h ⇒ 红（停摆）；否则绿。
    #    🔴 刻意**不用** `max(funding.ts)`：没有持仓就没有资金费流水 ⇒ 会把"空仓"误判成
    #       "停摆"（假红）。水位记的是「**拉取动作**发生过」，与有没有流水无关。
    #    放在台账分支之前：它只读 state 目录，不依赖台账能不能打开。
    try:
        add("C14", "资金费同步", *_check_funding_sync(sd, now_ms=now))
    except Exception as e:                                # noqa: BLE001
        add("C14", "资金费同步", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

    # ── C7 有信号但一单没下（2026-10-27 老板令加；防 10-24 那类静默失败）──
    # 🔴 **放在台账分支之前**：C7 只读 `<state>/magic_rounds.jsonl`，**不依赖台账**。
    #    原先写在台账 `try` 块里 ⇒ 台账打不开时第 117 行直接 return，C7 **整个消失**，
    #    而 `all()` 只看存在的判据 ⇒ 又变成"判据缺失静默放过"（S5 抓到，2026-10-27）。
    try:
        add("C7", "信号未落单", *_check_signal_no_fill(sd, lookback=_c7_lookback()))
    except Exception as e:                                # noqa: BLE001
        add("C7", "信号未落单", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

    # ── C9 bars 缓存覆盖（2026-10-27 加，DEF-20261027-14）──
    #    同样放在台账分支之前：它只读 `<state>/magic_work/bars_cache.parquet`，不依赖台账。
    #    只在 magic 引擎（有 `magic_last_bar`）时判；别的引擎没有这个缓存 ⇒ 明说"未启用"，
    #    **不**判红（判据不适用 ≠ 通过，所以叙述里写清原因）。
    if (sd / "magic_last_bar").exists():
        try:
            add("C9", "bars 缓存覆盖", *_check_bars_cache(sd))
        except Exception as e:                            # noqa: BLE001
            add("C9", "bars 缓存覆盖", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")
    else:
        add("C9", "bars 缓存覆盖", True, "未启用 magic 引擎（无 magic_last_bar）⇒ 本判据不适用")

    # ── C11 业务**非空转**（2026-11-01，DEF-20261031-09 ②；2026-11-10 改「连续空决策点」口径）──
    #    只读 `<state>/magic_rounds.jsonl`，不依赖台账 ⇒ 与 C7 同款放在台账分支之前。
    if (sd / "magic_rounds.jsonl").exists():
        try:
            _c11 = _idle_check(sd, now_ms=now)                 # {"ok", "level", "detail"}
            add("C11", "业务非空转", _c11["ok"], _c11["detail"], level=_c11["level"])
        except Exception as e:                            # noqa: BLE001
            add("C11", "业务非空转", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")
    else:
        add("C11", "业务非空转", True,
            "未启用 magic 引擎（无 magic_rounds.jsonl）⇒ 本判据不适用"
            "（intraday 引擎暂无轮次明细，属已知缺口）")

    # ── C12 持仓无策略止损单（2026-11-11；数据源 = 轮明细里的 signal_stops 摘要）──
    #    只读 `<state>/magic_rounds.jsonl`，不依赖台账 ⇒ 与 C7/C11 同款放在台账分支之前。
    try:
        _c12 = _signal_stops_check(sd)
        add("C12", "持仓有策略止损单", _c12["ok"], _c12["detail"], level=_c12["level"])
    except Exception as e:                                # noqa: BLE001
        add("C12", "持仓有策略止损单", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

    # ── 台账相关 C1 / C4 / C5 / C6 / C8 ──
    lp = _ledger_path(sd)
    con = None
    try:
        con = duckdb.connect(str(lp), read_only=True)
    except Exception as e:                                # noqa: BLE001
        # 🔴 **判据缺失 = 不许静默放过**（2026-10-25 被 `test_selfcheck.py` 的 S5 抓到）：
        #    台账打不开时若只记一条 C1 就 return，C4/C5/C6 会**整个消失**，
        #    而 `all()` 只看存在的判据 ⇒ 结果可能是"全绿"。必须显式判红。
        msg = f"台账打不开：{type(e).__name__}: {str(e)[:80]}"
        add("C1", "心跳", False, msg)
        add("C4", "无卡仓", False, msg + "（无法判定是否卡仓）")
        add("C5", "无下单失败", False, msg + "（无法判定下单错误）")
        add("C6", "风控事件(仅报告)", False, msg)
        add("C8", "持仓在白名单外", False, msg + "（无法判定持仓是否可平）")
        # 🔴 `now` 必须带上（2026-11-11 修）：`main()` 三个输出分支都读 `res["now"]`，
        #    而本行是**台账打不开**时的早退路径 —— 少了它 CLI 会抛 `KeyError: 'now'`，
        #    也就是"**最该报红的那条路径，一跑就崩**"（判据存在但一跑就崩 ⇒ 等于没有）。
        #    本机（无实盘 state / 台账打不开）实测就是这个形态；服务器上因台账可开，一直没暴露。
        return {"ok": False, "checks": out, "state_dir": str(sd), "ledger": str(lp),
                "now": _iso(now)}

    try:
        # C1 心跳：equity 最近两条间隔
        try:
            rows = con.execute(
                "SELECT ts FROM equity ORDER BY ts DESC LIMIT 2").fetchall()
            if len(rows) < 2:
                add("C1", "心跳", False, f"equity 记录不足 2 条（{len(rows)}）")
            else:
                fmt = "%Y-%m-%dT%H:%M:%S"
                t1 = datetime.strptime(str(rows[0][0])[:19], fmt)
                t0 = datetime.strptime(str(rows[1][0])[:19], fmt)
                gap = (t1 - t0).total_seconds()
                # 🔴 **必须用本地时间做基准**（DEF-20261031-16 ⑦ / C-07，2026-11-01 修）：
                #    台账 `equity.ts` 是 `ledger._now()` = `time.strftime(...)` = **本地 naive**。
                #    旧实现拿 `datetime.now(timezone.utc)` 减它 ⇒ UTC+8 主机上 `last_age`
                #    恒为 **−28800s**（负数），而 `last_age <= 3*limit` 恒真 ⇒ 判据**永久绿**，
                #    连"心跳停了 8 小时"都看不出来。写入方与读取方必须同一时区口径：
                #    本地写 ⇒ 本地读。
                last_age = (datetime.now() - t1).total_seconds()
                # 心跳阈值按引擎自适应（2026-10-27）：`intraday` 一轮 ~4s ⇒ 90s 够；
                # `magic` 一轮 8~15s（拉 40 只 × 1000 根）偶发令牌桶等待会拖到 100s+
                # ⇒ 取 `HEARTBEAT_LIMIT_S` 与 `ADATA_SELFCHECK_HEARTBEAT_S` 的**较大者**，
                # 由部署侧按引擎定（放宽要留痕：这个变量就在部署配置里）。
                limit_s = max(HEARTBEAT_LIMIT_S,
                              int(os.environ.get("ADATA_SELFCHECK_HEARTBEAT_S") or 0))
                # 时间戳**在未来**（> 阈值）⇒ 写入方/读取方时区或时钟不一致 ⇒ 判红，
                # 不许因为"负的老化秒数"就算通过（那正是旧实现的假绿面）。
                skewed = last_age < -limit_s
                ok = (not skewed) and gap <= limit_s and last_age <= 3 * limit_s
                add("C1", "心跳", ok,
                    f"最近两跳间隔 {gap:.0f}s（上限 {limit_s}s），"
                    f"最后一跳距今 {last_age:.0f}s"
                    + ("（⚠ 时间戳在未来 ⇒ 时区/时钟不一致，判红）" if skewed else ""))
        except Exception as e:                            # noqa: BLE001
            add("C1", "心跳", False, f"{type(e).__name__}: {str(e)[:80]}")

        # C4 卡仓：**两半合成一条结论**（2026-11-01，DEF-20261031-09 ①）
        #   半 ①：intraday 事件仓 —— open 且已过 planned_exit + 2 根（原有口径，未动）
        #   半 ②：magic 目标↔持仓 —— 「策略说了什么」vs「台账里还有什么」（新增，见 `_check_magic_positions`）
        #   🔴 为什么必须合成一条：旧 C4 只读 `intraday_positions`，而 magic **从不写那张表**
        #      ⇒ C4 恒绿"open 0 笔 ✓"，而同一次运行 C8 报"持仓 4 只 ✓" ⇒ **两条判据自相矛盾**。
        c4ok, c4det = True, []
        try:
            rows = con.execute(
                "SELECT symbol, planned_exit_ms FROM intraday_positions "
                "WHERE status = 'open'").fetchall()
            stuck = [(s, int(m)) for s, m in rows
                     if m is not None and now > int(m) + 2 * BAR_MS]
            if stuck:
                det = "；".join(f"{s} 该平于 {_iso(m)}（已过 {(now-m)/60000:.0f} 分钟）"
                                for s, m in stuck[:3])
                c4ok = False
                c4det.append(f"{len(stuck)} 笔到期未平：{det}")
            else:
                c4det.append(f"intraday open {len(rows)} 笔，均未超过 planned_exit+2根")
        except Exception as e:                            # noqa: BLE001
            c4ok = False
            c4det.append(f"{type(e).__name__}: {str(e)[:80]}")
        # 半 ②：magic（只在 magic 引擎启用时判；没启用就明说"不适用"，不冒充通过）
        if (sd / "magic_rounds.jsonl").exists() or (sd / "magic_last_bar").exists():
            m_ok, m_det = _check_magic_positions(sd, con, now_ms=now)
            c4ok = c4ok and m_ok
            c4det.append(m_det)
        else:
            c4det.append("magic 未启用（无 magic_rounds.jsonl / magic_last_bar）⇒ 该半不适用")
        add("C4", "无卡仓", c4ok, "｜".join(c4det))

        # C5 最近 24h 下单失败
        try:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
            n_err = con.execute(
                "SELECT count(*) FROM orders WHERE status = 'ERROR' AND result_ts >= ?",
                [since]).fetchone()[0]
            # 同一条 client_order_id 反复失败更要命（10-24 事故形态）
            dup = con.execute(
                "SELECT count(*) FROM (SELECT client_order_id FROM orders "
                "WHERE status='ERROR' AND result_ts >= ? GROUP BY 1 HAVING count(*) >= 3)",
                [since]).fetchone()[0]
            add("C5", "无下单失败", n_err == 0,
                f"近 24h ERROR {n_err} 条" + (f"，其中 {dup} 个 cid 反复失败(≥3次)" if dup else ""))
        except Exception as e:                            # noqa: BLE001
            add("C5", "无下单失败", False, f"{type(e).__name__}: {str(e)[:80]}")

        # C6 风控事件（只报不判）
        try:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
            n_risk = con.execute(
                "SELECT count(*) FROM risk_events WHERE ts >= ?", [since]).fetchone()[0]
            add("C6", "风控事件(仅报告)", True, f"近 24h {n_risk} 条")
        except Exception:                                 # noqa: BLE001
            add("C6", "风控事件(仅报告)", True, "（本版无 risk_events 时间列，跳过）")

        # C8 持仓在白名单外（2026-10-27 加；老板口径 = **只报不拦**）
        try:
            add("C8", "持仓在白名单外", *_check_position_in_whitelist(con, sd))
        except Exception as e:                            # noqa: BLE001
            add("C8", "持仓在白名单外", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")

        # C10 对账**非空转**（2026-11-01，DEF-20261031-06 ④）
        try:
            add("C10", "对账非空转", *_check_reconcile_not_vacuous(con))
        except Exception as e:                            # noqa: BLE001
            add("C10", "对账非空转", False, f"无法判定：{type(e).__name__}: {str(e)[:80]}")
    finally:
        con.close()

    ok = all(c["ok"] for c in out)
    return {"ok": ok, "checks": out, "state_dir": str(sd), "ledger": str(lp),
            "now": _iso(now)}


def _check_reconcile_not_vacuous(con, *, lookback: int = RECONCILE_VACUOUS_LOOKBACK
                                 ) -> tuple[bool, str]:
    """C10：对账**判据自己有没有在干活**（DEF-20261031-06 ④，2026-11-01 加）。

    ## 这条判的是哪类病

    「对账跑着、结论全绿、**一条都没比过**」—— 旧实现的 orders 维度只比 `openOrders`，
    而本系统全是 MARKET 单（永不挂单）⇒ `checked.orders` 恒 0；再叠加权益维度自比自
    ⇒ 1911 条 `ZERO_ANOMALY` 里**没有一条**是真的核对过权益和订单。判据存在、永远绿、
    什么也发现不了 —— 这是比"没有判据"更坏的形态（会让人以为有保障）。

    ## 判据

    取台账 `reconcile` 表最近 `lookback` 条的 `detail`（JSON），看
    `checked.orders` 与 `checked.trades`：

      · 窗口内**每一条**都是两者为 0 ⇒ **红**（判据空转，不许当"账对得上"）；
      · 有任一条比到了东西 ⇒ 绿；
      · 一条裁决都没有 ⇒ 红（无法判定 ≠ 通过）；
      · `detail` 读不懂/旧格式无 `checked` ⇒ 该条计入"无法解读"，全部无法解读 ⇒ 红。
    """
    rows = con.execute(
        "SELECT ts, detail FROM reconcile ORDER BY ts DESC LIMIT ?",
        [int(lookback)]).fetchall()
    if not rows:
        return False, "台账 `reconcile` 表一条裁决都没有 ⇒ 无法判定是否空转（不许静默放过）"
    n_vac = n_ok = n_bad = 0
    last_vac_ts = None
    for ts, detail in rows:
        try:
            obj = json.loads(detail) if isinstance(detail, (str, bytes)) else dict(detail or {})
        except (ValueError, TypeError):
            n_bad += 1
            continue
        if not isinstance(obj, dict) or "checked" not in obj:
            n_bad += 1
            continue
        c = obj.get("checked") or {}
        o, t = int(c.get("orders") or 0), int(c.get("trades") or 0)
        if o == 0 and t == 0:
            n_vac += 1
            last_vac_ts = ts
        else:
            n_ok += 1
    n = len(rows)
    if n_ok > 0:
        return True, (f"最近 {n} 条对账里 {n_ok} 条真的比过东西"
                      f"（空转 {n_vac} 条、无法解读 {n_bad} 条）")
    if n_bad == n:
        return False, (f"最近 {n} 条对账的 detail 都读不出 checked 字段 ⇒ 无法判定"
                       "（旧格式？判据缺失 ≠ 通过）")
    return False, (f"最近 {n} 条对账**全部空转**（checked.orders/trades 都是 0，"
                   f"最近一次 {last_vac_ts}）⇒ 权益/订单维度一次都没真正核对过，"
                   f"『零异常』不构成结论。见 DEF-20261031-06")


def _signal_stops_check(state_dir: Path) -> dict:
    """C12：**持仓无策略止损单**（2026-11-11，lead 要求；testnet T1~T4 已验过才敢加）。

    数据来源：`magic_rounds.jsonl` 最后一轮的 `signal_stops` 摘要（`magic._stops_summary`）。

    ## 判什么
    * **红**：`signal_stops.ok is False`（挂/撤单过程出错，如交易所拒单）；
    * **红**：`refused > 0`（挂单被拒 —— 典型 `-2021` 价位已被穿过 / `-4509` 空仓 / `-4130` 已有一张）；
    * **红**：`有价位的持仓数 < 应覆盖数`。应覆盖数 = `n_positions - len(not_held)`
      （`not_held` = 有持仓、但策略没给 `stop_px` 的标的）；
    * **黄**（不是静默）：`not_held` 非空 ⇒ 明细里**列出符号**并写明"这些持仓无策略价位
      （`lb` 腿设计性拆除 / 决策里没有 `stop_px`）—— **已知口径差**"。
      黄不改 rc（与 C11 同款理由：预警不该把容器打成 unhealthy）。

    ⚠️ **为什么"无价位的持仓"不能判红**：`lb` 腿是**设计性无止损**（老板 2026-11-11 已认），
    判红会让判据长期恒红 ⇒ 只能显式登记成黄 + 列符号。**这就是"豁免必须显式"的意思**。

    返回 `{"ok","level","detail"}`；`signal_stops` 缺失（旧轮次）⇒ `{"ok": True, "level": "skip"}`。
    """
    rounds = _tail_rounds(state_dir, lookback=3)
    if not rounds:
        return {"ok": True, "level": "skip",
                "detail": "读不到 magic_rounds.jsonl ⇒ 本判据不适用（判据缺失 ≠ 通过）"}
    latest = None
    for r in reversed(rounds):
        if isinstance(r.get("signal_stops"), dict):
            latest = r["signal_stops"]
            break
    if latest is None:
        return {"ok": True, "level": "skip",
                "detail": "最近几轮没有 signal_stops 字段（旧版本轮次）⇒ 本判据不适用"}
    if latest.get("dry"):
        return {"ok": True, "level": "skip",
                "detail": "该轮 dry（EXEC=off）⇒ 只产计划不挂单，止损覆盖不判红"}

    n_pos = int(latest.get("n_positions") or 0)
    not_held = list(latest.get("not_held") or [])
    covered = int(latest.get("kept") or 0) + int(latest.get("placed") or 0)
    expect = max(0, n_pos - len(not_held))
    refuses = int(latest.get("refused") or 0)
    parts = [f"持仓 {n_pos} / 应覆盖 {expect} / 已覆盖 {covered}"]
    if not_held:
        parts.append(f"无策略价位 {len(not_held)}（{'、'.join(not_held[:5])}）"
                     f"—— lb 腿设计性拆除/该腿无 stop_px，**已知口径差**")
    if refuses:
        smp = latest.get("refused_sample") or []
        why = "；".join(f"{s.get('symbol')}: {str(s.get('reason'))[:80]}" for s in smp[:2])
        parts.append(f"挂单被拒 {refuses} 张（{why}）")
    if latest.get("error"):
        parts.append(f"过程错误：{latest['error']}")

    if latest.get("ok") is False:
        return {"ok": False, "level": "fail", "detail": "；".join(parts) + " ⇒ 止损挂/撤过程出错"}
    if refuses > 0:
        return {"ok": False, "level": "fail", "detail": "；".join(parts) + " ⇒ 有挂单被拒"}
    if covered < expect:
        return {"ok": False, "level": "fail",
                "detail": "；".join(parts) + " ⇒ **有持仓但没有对应的整仓止损单**"}
    if not_held:
        return {"ok": True, "level": "warn", "detail": "；".join(parts) + " ⇒ 覆盖完整（余为已知口径差）"}
    return {"ok": True, "level": "ok", "detail": "；".join(parts) + " ⇒ 覆盖完整"}


def _tail_rounds(state_dir: Path, *, lookback: int) -> list[dict] | None:
    """读 `<state>/magic_rounds.jsonl` 尾部；读不到返回 `None`（判据缺失 ≠ 通过）。"""
    path = state_dir / "magic_rounds.jsonl"
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.strip()]
        return [json.loads(ln) for ln in lines[-int(lookback):]]
    except Exception:                                     # noqa: BLE001
        return None


# ---------------------------------------------------------------- C4 半 ② magic 目标↔持仓
#
# 🔴 2026-11-01（DEF-20261031-09 acceptance ①）：旧 C4「无卡仓」只读 `intraday_positions`，
#    而 magic 引擎**从不写那张表** ⇒ C4 对 magic **恒绿**；同一次运行里 C8 报「持仓 4 只 ✓」
#    ⇒ 两条判据自相矛盾（当时确有 4 个持仓、其中 1 个早该在 60 分钟内出场）。
#    ⇒ 这一段就是 C4 的**第二半**：**「策略说了什么（`targets_full`）」 vs 「台账里还有什么
#    （`positions`）」两侧独立比对** —— 抓「该平没平 / 超寿命仍持」。
#    ⚠️ **不许**用"事件仓有没有 `planned_exit_ms`"单侧自证：那正是旧 C4 只覆盖 intraday 的原因。
#
# ⚠️ **两处同源，改一处必须改另一处**：`scripts\v2\质检\加密质检.py` 的
#    `magic_entry_ms` / `magic_position_gap`（C17）与本段是**同一口径**（那边有 10 条离线自证用例）。
#    为什么不 import 那边：容器里没有 `scripts/v2/...` 路径（跨层依赖 = 启动就炸 + 架构边界域判红）。
#
# 口径（与 C17 一致，别自定义）：
#   · ① 持仓 `amt≠0` 的标的，在最新一轮 `targets_full`（只含非零目标）里缺失/权重=0 ⇒ 红；
#   · ② 持仓时长 > **腿寿命 + 宽限** ⇒ 红；腿寿命缺省 24h（= `magic.DEFAULT_MAX_WEIGHT_AGE_S`：
#        magic 是权重再平衡策略，策略文件**没有** `layers`/`hold_bars` —— 那是 intraday 的概念）；
#   · 「策略没表态」（`targets_absent_symbols`）**不算 ①**，单独叙述（WARN 级叙述，不判红）；
#   · 取不到轮明细 / 明细无 `targets_full` ⇒ **不许判绿**（无法判定 ⇒ 红）。
MAGIC_POS_STALE_MIN = 30          # 持仓快照只认近 N 分钟（positions 只在有仓时写行）
MAGIC_LEG_LIFE_MS = 86_400_000    # 24h = 权重有效期（magic.DEFAULT_MAX_WEIGHT_AGE_S）
MAGIC_LEG_GRACE_BARS = 2          # 宽限 1~2 根


def _ms_of(iso) -> int | None:
    """`'YYYY-MM-DDTHH:MM:SS'`（UTC naive，轮明细口径）→ epoch ms。取不到 ⇒ None。"""
    if not iso:
        return None
    try:
        t = datetime.fromisoformat(str(iso)[:19])
    except ValueError:
        return None
    return int(t.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _magic_entry_ms(rounds: list) -> dict:
    """从轮明细**尾部连续段**推 `{symbol: 段起点 ts(ms)}`（纯函数；`magic_entry_ms` 同源）。

    引擎每轮按目标再平衡，`targets_full` 只记非零目标 ⇒「某标的从某一轮起连续出现」= 它的持仓
    区间，段起点 = 入场时刻（**下界**：整窗都在的标的真实入场更早，叙述里写「≥」）。
    """
    seq = [r for r in (rounds or []) if isinstance(r, dict)
           and isinstance(r.get("targets_full"), dict)]
    if not seq:
        return {}

    def _nz(rec) -> set:
        return {str(k) for k, v in (rec.get("targets_full") or {}).items()
                if abs(float(v or 0)) > 1e-9}

    last_ts = _ms_of(seq[-1].get("ts"))
    entry = {s: last_ts for s in _nz(seq[-1]) if last_ts is not None}
    closed: set = set()
    for rec in reversed(seq[:-1]):
        ts = _ms_of(rec.get("ts"))
        cur = _nz(rec)
        for s in list(entry):
            if s in closed:
                continue
            if s in cur:
                if ts is not None:
                    entry[s] = ts
            else:
                closed.add(s)                 # 段断在这里 ⇒ 起点已定
    return {k: int(v) for k, v in entry.items() if v is not None}


def _magic_target_gap(round_rec, positions, *, now_ms: int | None = None,
                      entry_ms: dict | None = None,
                      leg_life_ms: int = MAGIC_LEG_LIFE_MS,
                      grace_ms: int = 0,
                      stale_policy: str | None = None) -> tuple[bool, str]:
    """纯函数（`magic_position_gap` 同源）：一轮明细 + 持仓快照 → `(ok, 叙述)`。

    ## W71 Q4（2026-12-28 老板批准，可回滚）
    原判据：持仓时长 > 24h（`MAGIC_LEG_LIFE_MS`）⇒ 「超寿命仍持」判红。
    新判据：`stale_policy=hold` 的策略（持仓型；G1 实测 47.3% 持仓段 >24h、最长 44 天）
    **不判 24h 腿寿命红**，只保留「目标=0/缺失却仍有仓（该平没平）」等检查；
    非 hold 策略（缺省 expire）逐位不变。回滚：把 `stale_policy` 传 None/expire，
    或 `ADATA_SELFCHECK_C4_HOLD_LEGACY=1`（见 `_check_magic_positions`）。
    """
    if not isinstance(round_rec, dict):
        return False, ("无法判定 magic 卡仓：**读不到轮明细**（magic_rounds.jsonl 缺失/读不懂）"
                       "—— 判据缺失 ≠ 通过")
    if not isinstance(round_rec.get("targets_full"), dict):
        return False, ("无法判定 magic 卡仓：**明细无 per-symbol 目标**（缺 `targets_full`；"
                       f"现有字段 {','.join(sorted(round_rec)[:8])}）—— 判据缺失 ≠ 通过；"
                       "前置 = `magic.py::_append_round_log` 落 `targets_full`（DEF-20261031-16①）")
    tf = {str(k): float(v or 0) for k, v in round_rec["targets_full"].items()}
    absent = {str(s) for s in (round_rec.get("targets_absent_symbols") or [])}
    nz = {k for k, v in tf.items() if abs(v) > 1e-9}
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    held = sorted({str(s) for s, a in (positions or []) if abs(float(a or 0)) > 0})
    if not held:
        if not nz and not absent:
            return True, "策略明确空仓（本轮 targets 非零 0 只）且近 30 分钟无持仓快照"
        return True, f"无持仓快照（近 30 分钟）｜本轮目标非零 {len(nz)} 只 ⇒ 未开仓/未成交"
    no_target = [s for s in held if s not in nz and s not in absent]
    absent_held = [s for s in held if s in absent and s not in nz]
    _pol = str(stale_policy or round_rec.get("stale_policy") or "expire").strip().lower()
    hold_mode = (_pol == "hold")
    life = int(leg_life_ms) + max(0, int(grace_ms))
    over, unknown = [], []
    for s in held:
        e = (entry_ms or {}).get(s)
        if e is None:
            unknown.append(s)
            continue
        if now_ms - int(e) > life:
            over.append((s, now_ms - int(e)))
    parts = []
    if no_target:
        parts.append(f"**{len(no_target)} 只目标=0/缺失却仍有仓（该平没平）**：{no_target[:6]}")
    if over and not hold_mode:
        parts.append("**超寿命仍持**：" + "、".join(
            f"{s} 已持 ≥{a / 3_600_000:.1f}h > 寿命 {life / 3_600_000:.1f}h" for s, a in over[:4]))
    if absent_held:
        parts.append(f"另 {len(absent_held)} 只持仓不在策略表态集合内（未表态 ⇒ 本轮不动，"
                     f"需人工确认，不算「该平没平」）：{absent_held[:6]}")
    if unknown:
        parts.append(f"{len(unknown)} 只入口时刻不可知（明细留存不够 ⇒ 不判超寿命）：{unknown[:6]}")
    tail = (f"｜持仓 {len(held)} 只｜目标非零 {len(nz)} 只｜"
            + (f"stale_policy=hold ⇒ 不判 24h 腿寿命（W71 Q4）"
               if hold_mode else
               f"腿寿命 {life / 3_600_000:.1f}h（24h + 宽限 {max(0, int(grace_ms)) / 60_000:.0f} 分钟）"))
    if hold_mode and over:
        tail += f"（⚠️ {len(over)} 只 >24h：hold 口径正常，仅记录：{[s for s, _ in over[:4]]}）"
    if no_target or (over and not hold_mode):
        return False, "；".join(parts) + tail
    if absent_held:
        return True, "；".join(parts) + tail + "（⚠️ 有未表态持仓，建议人工确认）"
    return True, (f"持仓 {len(held)} 只均在目标内、无超寿命"
                  + ("；" + "；".join(parts) if parts else "") + tail)


def _check_magic_positions(state_dir: Path, con, *, now_ms: int | None = None) -> tuple[bool, str]:
    """C4 半 ②：读轮明细最后一行 + 台账 `positions` 近 30 分钟快照 → `(ok, 叙述)`。

    🔴 **时区口径必须跟写入方一致**（2026-11-01 实测核对两个写入方）：
       `positions.ts`    = `ledger._now()` = `time.strftime(...)` = **本地 naive**；
       `magic_rounds.ts` = `intraday._iso()` = **UTC**。
       过滤台账用**本地 now**（用 UTC 会多圈进 8 小时前的陈旧持仓，把已平的标的当持仓）。
    """
    rounds = _tail_rounds(state_dir, lookback=600)
    if rounds is None:
        return False, "无法判定 magic 卡仓：magic_rounds.jsonl 读不到/读不懂（判据缺失 ≠ 通过）"
    since = (datetime.now() - timedelta(minutes=MAGIC_POS_STALE_MIN)
             ).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        # 🔴 2026-11-01 实测修正：**只用"最新一次快照"**，不是"窗口内每 symbol 的最新行"。
        #    `positions` 每次写入是**全量**（一轮把所有持仓各写一行）⇒ 最新那次快照 = 当前持仓。
        #    旧写法（窗口内 per-symbol 最新）会在**刚平掉一个标的之后继续把它当持仓**：
        #    实测 RUNEUSDT 05:51 已平（06:05:59 快照里已经没有），但 C4 一路报
        #    「1 只目标=0 却仍有仓：RUNEUSDT」直到 30 分钟窗口滑过 ⇒ **假红 30 分钟 + 容器 unhealthy**。
        #    保留"窗口不能太旧"的检查（台账停更时不能把'读不到'当成'没持仓'）。
        latest = con.execute("SELECT max(ts) FROM positions").fetchone()[0]
        if latest is None or str(latest) < since:
            pos = []
            stale_note = f"｜台账 positions 最新快照 {latest}（超 {MAGIC_POS_STALE_MIN} 分钟）"
        else:
            stale_note = ""
            pos = con.execute(
                "SELECT symbol, amt FROM positions WHERE ts = ? AND abs(amt) > 0",
                [latest]).fetchall()
    except Exception as e:                                    # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        if "positions" in msg and ("does not exist" in msg or "Catalog" in msg):
            pos = []            # 台账还没有 positions 表（全新部署）⇒ 就是"没有持仓"
            stale_note = ""
        else:
            return False, f"无法判定 magic 卡仓：读不到台账 positions（{msg[:90]}）"
    bars = sorted({_ms_of(r.get("bar")) for r in rounds if _ms_of(r.get("bar"))})
    diffs = [b - a for a, b in zip(bars, bars[1:]) if b > a]
    bar_ms = int(min(diffs)) if diffs else 0
    # W71 Q4：hold 策略不判 24h 腿寿命（回滚：ADATA_SELFCHECK_C4_HOLD_LEGACY=1 ⇒ 按 expire 判）
    _pol = ""
    for _r in reversed(rounds):
        if isinstance(_r, dict) and _r.get("stale_policy"):
            _pol = str(_r.get("stale_policy")).strip().lower()
            break
    if (os.environ.get("ADATA_SELFCHECK_C4_HOLD_LEGACY") or "").strip() == "1":
        _pol = "expire"
    ok, det = _magic_target_gap(rounds[-1] if rounds else None, pos, now_ms=now_ms,
                               entry_ms=_magic_entry_ms(rounds),
                               grace_ms=MAGIC_LEG_GRACE_BARS * bar_ms,
                               stale_policy=(_pol or None))
    return ok, (f"magic {det}（轮明细 {len(rounds)} 条｜"
                f"快照 {locals().get('latest') or since}{locals().get('stale_note') or ''}｜"
                f"bar {bar_ms / 60_000:.0f} 分钟 ⇒ 宽限 {MAGIC_LEG_GRACE_BARS} 根）")


def _at_target_only(r: dict) -> bool:
    """本轮"计划下单但 0 落单"是否属于**已到目标**的合法情形（2026-11-04）。

    背景（magicr5 实测）：目标 `−0.1855455` ≈ 824.6U，实际持仓 820.46U ⇒ 差额 4~13 张
    ≈ 1.4~4.5 USDT **小于最小名义 5U** ⇒ 引擎按 `BELOW_MIN_NOTIONAL` / `QTY_UNQUANTIZABLE`
    拒单，这是**正确**行为（不硬凑一张垃圾单）。旧口径把它当成"信号未落单"⇒ C7 假红。

    三条**同时**成立才算"已到目标"：
      ① 有拒单记录（`rejected_codes` 非空）；
      ② 拒单码**全部** ∈ `AT_TARGET_REJECT_CODES`；
      ③ 没有 `failed`。
    其它任何码（风控/限额/急停/未知）或"无任何拒单却一单没下" ⇒ **照旧判红**。

    ⚠️ **C7 与 C11 的硬判据共用这一份**（2026-11-10 从 `_check_signal_no_fill` 内部提出来）：
    否则两处各写一套"什么算已到目标"，迟早漂移，而漂移的方向必然是"一边红一边绿"。
    """
    if int(r.get("failed") or 0) > 0:
        return False
    codes = r.get("rejected_codes") or {}
    if not isinstance(codes, dict) or not codes:
        return False
    return set(map(str, codes)) <= set(AT_TARGET_REJECT_CODES)


def _idle_point_ms(grid_hours, bar_ms: int) -> tuple[int, str]:
    """C11 的**点宽**：1 个决策点 = 1 个**信号栅格**（**不是**执行 bar）。

    🔴 **2026-11-10 口径更正**（原实现写成"1 点 = 1 根执行 bar"，把 4h 栅格策略永久打成红）。
    证据（两处独立、可复核）：

    1. 策略文件 `apps\\strategy\\examples\\crypto\\magic\\crypto_magic_r5e.py` §⑤ 原文：
       「**信号栅格 = 4h**：`crypto:15m` bar 精确重采样成 4h（`b4`，OHLCV 逐位相同），
       信号时间戳对齐到 4h 桶末；`bars="crypto:15m"` 只是**执行/盯市栅格**（强平在 15m 极值上判）」；
       `CONFIG.params.grid_hours = 4`。
    2. 空窗基线 `工作区\\实盘空窗基线_20261108\\空窗基线_20261108.md` §3：
       「**连续空决策点数 = 15**（11-06: 6 个 + 11-07: 6 个 + 11-08: 3 个）」+
       「空窗已持续 自 2026-11-06T00:00Z 起 **≈61.7 h**」⇒ **1 点 ≈ 4h**（61.7/15 ≈ 4.1），不是 15 分钟。

    ⇒ 若按执行 bar 折算，73 点 = 18.25 小时就判红，而 18 小时只有 **4.5 个 4h 点**、连基线中位
    （10 点）都不到 —— 那就是"**习惯性红 = 判据失效**"（本轮要修的病）。

    取法：优先 `params.grid_hours`（×3600s）；取不到 / ≤0 ⇒ **回落**执行 bar 宽度，并在叙述里
    写明回落原因（不许静默换口径）。返回 `(点宽毫秒, 来源说明)`。
    """
    try:
        gh = float(grid_hours) if grid_hours is not None else 0.0
    except (TypeError, ValueError):
        gh = 0.0
    if gh > 0:
        return int(round(gh * 3_600_000)), f"信号栅格 grid_hours={gh:g}"
    return max(60_000, int(bar_ms)), "无 grid_hours ⇒ 回落执行 bar 宽度"


def _idle_ext_last_ms(state_dir: Path) -> dict:
    """C11 的**跨窗口**「最后一次业务动作」来源（2026-11-12，REQ-20261112-04）。

    返回 `{"ts_ms": int|None, "src": str, "note": str}`。`ts_ms is None` ⇒ 两个来源都取不到
    （此时判据只能按窗口下界叙述，**不许**当成"空窗很小"）。

    取**最晚**的（晚 = 空窗更短 = 更保守，不会凭空判红）：

    * 水位 `<state>/magic_last_action.json`（`idle.py`；`magic` 每轮单调写，口径与 C11 同源）；
    * 台账 `orders.max(intent_ts)` —— **下界**：只含"真下单尝试"，全程被风控拒的
      `planned>0`、只改目标没下单的轮次在台账里**看不到** ⇒ 用它当唯一来源时空窗只会
      偏长不会偏短，叙述里必须标出"下界"。
    * 🔴 2026-12-01（DEF-20261113-12）：台账来源**只认本系统 cid**（`executor.SYSTEM_CID_PATTERN`）。
      病灶：外部/手工/测试单（`2026-11-13-BTCUSDT-040523A-1` 这种）也进了 `orders`，
      兜底取全表 `max` ⇒ 6 笔外部 BTC 微单把约 44 个决策点的真实空窗清零（C11 报"0 点"）。
    """
    from . import idle as _idle                             # noqa: PLC0415

    ts_ms: int | None = None
    src, notes = "", []
    wm = _idle.read_last_action(state_dir)
    if wm and wm.get("ts"):
        m = _ms_of(wm.get("ts"))
        if m is None:
            notes.append(f"水位 ts 读不懂({wm.get('ts')!r})")
        else:
            ts_ms, src = m, f"水位 {_idle.LAST_ACTION_FILE}"
    else:
        notes.append(f"无水位文件 {_idle.LAST_ACTION_FILE}")
    try:
        lp = Path(_ledger_path(state_dir))
        if not lp.exists():
            notes.append("无台账")
        else:
            import duckdb                                    # noqa: PLC0415

            from . import executor as _ex                     # noqa: PLC0415

            con = duckdb.connect(str(lp), read_only=True)
            try:
                cols = {r[0] for r in con.execute("DESCRIBE orders").fetchall()}
                if "client_order_id" in cols:
                    row = con.execute(
                        "SELECT max(intent_ts) FROM orders "
                        "WHERE regexp_matches(CAST(client_order_id AS VARCHAR), ?)",
                        [_ex.SYSTEM_CID_PATTERN]).fetchone()
                else:
                    # 老台账没有该列 ⇒ **显式降级 + 留痕**（不许静默当成"已过滤"）
                    notes.append("台账无 client_order_id 列 ⇒ 无法排除外部单（本值只作下界）")
                    row = con.execute("SELECT max(intent_ts) FROM orders").fetchone()
            finally:
                con.close()
            m = _ms_of(row[0]) if row and row[0] else None
            if m is None:
                notes.append("台账无本系统下单记录")
            elif ts_ms is None or m > int(ts_ms):
                ts_ms, src = m, "台账 orders.max(intent_ts)（本系统单；下界：只含真下单尝试）"
    except Exception as e:                                   # noqa: BLE001
        # 台账是**兜底**来源：打不开就退回水位，绝不因此判红（判据本身不依赖台账，
        # 与 C1/C4/… 那几条"台账打不开就红"的口径不同 —— 那几条的业务事实只在台账里）。
        notes.append(f"台账不可用({type(e).__name__}: {str(e)[:60]})")
    return {"ts_ms": ts_ms, "src": src, "note": "、".join(notes)}


def _idle_check(state_dir: Path, *, now_ms: int, spec: dict | None = None,
                bar_ms: int | None = None,
                warn_points: float = IDLE_WARN_POINTS,
                red_points: float = IDLE_RED_POINTS,
                streak_n: int | None = None) -> dict:
    """C11：**业务非空转**（DEF-20261031-09 ②，2026-11-01 加；2026-11-10 老板签字改口径）。

    返回 `{"ok": bool, "level": "ok"|"warn"|"fail", "detail": str, "points": float, ...}`
    —— 黄档要能被区分出来，所以不是一个 bool 能表达的。

    ## 判的是什么

    心跳写在循环开头、与业务无关 ⇒ `EXEC` 被关掉 / 目标恒不变 / 每轮早退，
    C1~C10 **全绿**。实测：10-29T20:10→10-31T07:31 共 397 轮 × 4 腿全被风控拒（33 小时），
    而 selfcheck 全程 rc=0 —— 判据不缺，缺的是"**判据不许永远绿**"这一条。

    ## 口径（老板 2026-11-10 09:3x 签字：「改成 35/73 点」；点宽 = **信号栅格**）

    **1 个决策点 = 活跃策略的「信号栅格」**（**不是**执行 bar —— 执行 bar 只是**盯市栅格**，
    见 `_idle_point_ms` 的两条证据）：`grid_hours=4` ⇒ **4 小时/点**；没有 `grid_hours` 的策略
    ⇒ 回落执行 bar 宽度（叙述里注明"回落"）。

    * **连续空决策点数** = 「最后一次业务动作」到「现在」的时长 ÷ 点宽（向下取整）；
      **业务动作** = 该轮 `planned>0` 或 `placed>0` 或 `gross` 与上一轮不同（目标变了）；
    * **黄 ≥ 35 点**（P95=34 之外一格）、**红 ≥ 73 点**（历史最长 72 + 1）——
      依据 = 2026-11-08 空窗基线（最近一年 n=74 段：中位 10 / P75 18 / P90 27 / P95 34 /
      P99 65 / 最长 72；该基线的"点"就是 **4h 栅格点**：15 点 ↔ ≈61.7h）。
      原 24h 口径"正常行情下三成时间天然是红的，不具备故障分辨力"。
    * **黄不改 rc**（`level="warn"`）：预警要能被看见，但不许把容器打成 unhealthy。

    ## 另加一条**独立硬判据**（不许因上面的改造整体放宽）

    连续 `streak_n`（缺省 `NOFILL_STREAK_N`=3）轮「`planned>0` 但 `placed==0`」⇒ **直接红**，
    并报 `rejected_codes`。为什么必须单列：`planned>0` 在空窗口径里算**业务动作**（会重置计数）
    ⇒ 只有空窗判据时，"信号堆住不下单"会被算成"有动作"而永久绿。
    「已到目标」的合法拒单（差额 < 最小名义 / 不可量化，见 `_at_target_only`）**不算**这一条
    —— 否则 magic 这类权重再平衡策略的健康稳态会常红（2026-11-04 实测踩过）。

    ## 观测窗（2026-11-12，REQ-20261112-04：窗口只有 ≈31 点 ⇒ 黄/红**结构性不可达**）

    轮明细只留 `magic.ROUND_LOG_MAX`=500 轮（15m 执行 bar ⇒ 500×15min=125h ≈ **31 个 4h 点**），
    比**红线 73 点短**、也常比黄线 35 点短 ⇒ 只看窗口时，空窗一旦超过窗口跨度，起点就永远被
    夹在窗口第一轮：读数恒 ≈31 点、detail 只会说"本窗口内一次业务动作都没有"、**红档永远到不了**
    （2026-11-12 实测：真实空窗 36 点，旧实现报 31 点并写"判据未触发"）。

    ⇒ 空窗起点改取**三个来源里最晚**的那个（晚 = 空窗更短 = 更保守，**绝不凭空判红**）：

    1. 窗口内最后一次业务动作（原口径，粒度最细：能识别 `gross` 变化）；
    2. 水位 `<state>/magic_last_action.json`（`magic` 每轮**单调**写；实现 = `idle.py`，
       业务动作口径与这里**同一份代码**，不各写一遍）；
    3. 台账 `orders.max(intent_ts)`（**兜底**：水位上线前的历史空窗只能靠它回溯；它只含
       "真下单尝试" ⇒ 拿它当唯一来源时读数只会偏长，detail 里必须标"下界"）。

    窗口覆盖 < 红线时 detail **必须**写明"超出窗口的部分由哪个来源补齐"，不许只丢一个数。

    ⚠️ **本判据不按 `strategy` 名过滤**（与 C7 不同，理由见下）：
    C7 判"这一轮有没有漏落单"，必须按策略隔离（否则退休策略的坏轮次会指控新策略）；
    而本判据判的是"**多久没有业务动作**"—— 改个策略名 / 换一版**不产生业务动作**，
    按名字过滤会让每次重部署把空窗时钟清零（⇒ 判据可被"改名"绕过，正是本判据要防的那类静默）。
    线上实证（2026-11-10）：`crypto_magic_r5e` 自 11-09 部署起 0 动作，但全库最后一次业务动作是
    **2026-11-06T00:32**（`crypto_magic_r5` 的平仓单）⇒ 空窗从 11-06 算起 ≈24 个 4h 点，
    不是从 11-09 算起 ≈4 点。
    """
    # ① 点宽 = **活跃策略的信号栅格**（执行 bar 只做回落 + 叙述）
    if spec is None:
        try:
            from .intraday import load_spec as _load_spec           # noqa: PLC0415

            spec = _load_spec(None)
        except Exception:                                            # noqa: BLE001
            spec = {}
    spec = spec or {}
    params = spec.get("params") or {}
    bar_ms_eff = max(60_000, int(bar_ms or spec.get("bar_ms") or BAR_MS))
    point_ms, point_src = _idle_point_ms(params.get("grid_hours"), bar_ms_eff)
    point_min = point_ms / 60_000
    n_streak = int(NOFILL_STREAK_N if streak_n is None else streak_n)

    recs = _tail_rounds(state_dir, lookback=IDLE_LOOKBACK_ROUNDS)
    if recs is None:
        return {"ok": False, "level": "fail", "points": None,
                "detail": "magic 引擎在跑但 magic_rounds.jsonl 读不懂 ⇒ 无法判定空转（不许静默放过）"}

    # 🔴 W71 Q4（2026-12-28 老板批准，可回滚）：`stale_policy=hold` + 4h 低频策略
    #    （G1：回测最长交易间隔 13.0 天 = 78 个 4h 点 > 红线 73）⇒ **空窗只告警不判红**；
    #    独立硬判据（planned>0 但 placed==0）与数据面检查（C7/C9/data_plane）原样保留。
    #    回滚：`ADATA_SELFCHECK_HOLD_IDLE_STRICT=1`（恢复严格 35/73 判红）。
    _pol_eff = ""
    for _r in reversed(recs or []):
        if isinstance(_r, dict) and _r.get("stale_policy"):
            _pol_eff = str(_r.get("stale_policy")).strip().lower()
            break
    if not _pol_eff:
        _pol_eff = str(spec.get("stale_policy") or "expire").strip().lower()
    _hold_lowfreq = (bool(recs) and _pol_eff == "hold"
                     and int(point_ms) >= 4 * 3_600_000
                     and (os.environ.get("ADATA_SELFCHECK_HOLD_IDLE_STRICT") or "").strip() != "1")

    from datetime import datetime as _dt                            # noqa: PLC0415

    def _ts_ms(r: dict) -> int | None:
        try:
            return int(_dt.strptime(str(r.get("ts"))[:19], "%Y-%m-%dT%H:%M:%S")
                       .replace(tzinfo=timezone.utc).timestamp() * 1000)
        except (TypeError, ValueError):
            return None

    # 会真下单的轮次才进判据（EXEC 关 / dry 轮不算业务机会，也不算"空转"）。
    # ⚠️ **不按 strategy 名过滤**（理由见 docstring：改名/换版不产生业务动作，
    #    按名字过滤会让每次重部署把空窗时钟清零 ⇒ 判据可被"改名"绕过）。
    seq = sorted(((m, r) for r in recs
                  if (m := _ts_ms(r)) is not None
                  and bool(r.get("exec_on")) and not r.get("dry")),
                 key=lambda kr: kr[0])
    tail_note = ""

    # ── 硬判据 ①：连续 N 轮「planned>0 但 placed==0」⇒ 信号堆住不下单 ──
    streak, streak_codes, streak_from = 0, {}, None
    for m, r in reversed(seq):
        p = int(r.get("planned") or 0)
        if p <= 0 or int(r.get("placed") or 0) > 0 or _at_target_only(r):
            break
        streak += 1
        streak_from = m
        for k, v in (r.get("rejected_codes") or {}).items():
            streak_codes[str(k)] = streak_codes.get(str(k), 0) + int(v or 0)
    if streak >= max(1, n_streak):
        codes_txt = ("、".join(f"{k}×{v}" for k, v in list(streak_codes.items())[:6])
                     or "（无 rejected_codes：查 failed / 明细写出方）")
        return {"ok": False, "level": "fail", "points": None, "streak": streak,
                "detail": (f"**连续 {streak} 轮「planned>0 但 placed==0」** ⇒ 信号堆住不下单"
                           f"（自 {_iso(streak_from)} 起，阈值 {n_streak} 轮）"
                           f"｜拒单码：{codes_txt}｜与「策略就是没信号」是两件事 —— "
                           f"查风控限额 / 执行器 placed 路径 / 账户权限"
                           f"（独立硬判据，见 C11 docstring）{tail_note}")}

    if len(seq) < 2:
        # 窗口判不了空转（EXEC 刚开 / 全是 dry 轮），但**水位/台账**判得了 ——
        # 重部署不许把空窗时钟清零（理由见 docstring「不按 strategy 名过滤」条）。
        ext = _idle_ext_last_ms(state_dir)
        if ext["ts_ms"] is not None:
            pts = (int(now_ms) - int(ext["ts_ms"])) / float(point_ms)
            det = (f"会真下单的轮次只有 {len(seq)} 轮（EXEC 关 / dry 轮不算）⇒ 窗口判不了空转，"
                   f"改按 {ext['src']} 算 **{int(pts)}** 点（点宽 {point_min:g} 分钟/点，"
                   f"来源 {point_src}｜黄 {warn_points:g} / 红 {red_points:g}）{tail_note}")
            if pts >= red_points:
                if _hold_lowfreq:
                    return {"ok": True, "level": "warn", "points": pts, "point_ms": point_ms,
                            "detail": ("⚠ **黄** " + det + " ⇒ 超过 35/73 红线，但 "
                                       "stale_policy=hold 且 4h 低频 ⇒ **不判红**"
                                       "（W71 Q4，老板 2026-12-28 批准；"
                                       "回滚 ADATA_SELFCHECK_HOLD_IDLE_STRICT=1）")}
                return {"ok": False, "level": "fail", "points": pts, "point_ms": point_ms,
                        "detail": det + " ⇒ **超过过去一年最长空窗**（11-08 基线最长 72 点）⇒ "
                                         "查 ADATA_CRYPTO_EXEC 是否被关 / 目标解析是否死住"}
            if pts >= warn_points:
                return {"ok": True, "level": "warn", "points": pts, "point_ms": point_ms,
                        "detail": ("⚠ **黄** " + det + " ⇒ 空窗已超出 P95（34 点），"
                                   "先看一眼（未到红：不改 rc）")}
            return {"ok": True, "level": "ok", "points": pts, "point_ms": point_ms, "detail": det}
        return {"ok": True, "level": "ok", "points": 0.0,
                "detail": (f"会真下单的轮次只有 {len(seq)} 轮（EXEC 关 / dry 轮不算）"
                           f"⇒ 观察窗不足，不判空转（也不算通过：判据未触发）{tail_note}")}

    # ── 空决策点口径：最后一次业务动作 → 现在 ──
    from . import idle as _idle                                       # noqa: PLC0415

    last_act = None
    last_why = ""
    prev_gross: float | None = None
    for i, (m, r) in enumerate(seq):
        try:
            g = float(r["gross"]) if r.get("gross") is not None else None
        except (TypeError, ValueError):
            g = None
        why = _idle.action_reason(planned=r.get("planned"), placed=r.get("placed"),
                                  gross=g, prev_gross=prev_gross)
        if why:
            last_act, last_why = i, why
        if g is not None:
            prev_gross = g
    t_first, t_last = seq[0][0], seq[-1][0]
    if last_act is None:
        # 整窗一次业务动作都没有 ⇒ 真实空窗**至少**从窗口起点开始（下界，只会低估不会高估）
        idle_from, has_act = t_first, False
    elif last_act + 1 < len(seq):
        idle_from, has_act = seq[last_act + 1][0], True
    else:
        idle_from, has_act = t_last, True

    # ── 跨窗口兜底（2026-11-12，REQ-20261112-04）─────────────────────────────────
    # 窗口只有 ≈31 点 < 红线 73：空窗超过窗口跨度时，上面的起点被夹在窗口第一轮 ⇒ 读数恒
    # ≈31 点、黄/红结构性不可达。补一条**事实**来源：水位 `magic_last_action.json` /
    # 台账 `orders.max(intent_ts)`，取两者更晚者（它们是"最后一次动作"的直接证据）。
    # ⚠️ 只有在窗口内**没有**动作时才用它们当起点 —— 窗口内的动作更晚、更细，优先。
    ext = _idle_ext_last_ms(state_dir)
    ext_ts = int(ext["ts_ms"]) if ext["ts_ms"] is not None else None
    src_txt = ""
    if last_act is None:
        if ext_ts is not None:
            idle_from, has_act, src_txt = ext_ts, True, str(ext["src"])
        else:
            idle_from, has_act = t_first, False
    elif ext_ts is not None and last_act + 1 >= len(seq) and ext_ts > t_last:
        # 末轮就是动作轮、但水位/台账更晚（如 selfcheck 自己推进的水位）⇒ 用更晚的（空窗更短）
        idle_from, has_act, src_txt = ext_ts, True, str(ext["src"])
    else:
        # 动作轮之后的那一轮才是"确定无动作"的起点（原口径，只会低估空窗）
        idle_from, has_act = seq[last_act + 1][0] if last_act + 1 < len(seq) else t_last, True
    if last_act is not None:
        # 顺手推进水位（`write_last_action` 单调：健康检查可能比轮次更勤，绝不会把时钟往回拨）
        _idle.write_last_action(state_dir, _iso(seq[last_act][0]),
                                bar=(seq[last_act][1] or {}).get("bar"), why=last_why,
                                src="selfcheck", writer="live_crypto.selfcheck")

    idle_ms = max(0, int(now_ms) - int(idle_from))
    points = idle_ms / float(point_ms)
    coverage = (t_last - t_first) / float(point_ms)
    if src_txt:
        act_txt = (f"最后一次业务动作 {_iso(idle_from)}（来源 {src_txt}；"
                   f"轮明细 {len(seq)} 轮只回溯到 {_iso(t_first)}）")
    elif has_act:
        act_txt = f"最后一次业务动作 {_iso(seq[last_act][0])}"
    else:
        act_txt = "**本窗口内一次业务动作都没有**（空窗 ≥ 窗口跨度）"
    # 🔴 点宽必须**自证来源**：读的人要能一眼看出"这点数是按 4h 栅格算的，不是按 15m 执行 bar"。
    body = (f"连续空决策点 **{int(points)}**（点宽 {point_min:g} 分钟/点，来源 {point_src}"
            f"｜执行 bar {bar_ms_eff / 60_000:g}m｜黄 {warn_points:g} / 红 {red_points:g}）"
            f"｜{act_txt}｜窗口 {len(seq)} 轮 / 覆盖 {coverage:.0f} 点{tail_note}")
    # 观测窗不足**必须说出来**：覆盖 < 红线时单看窗口判不到高档（2026-11-12 的病）。
    if coverage < float(red_points):
        body += (f"｜⚠ 窗口只覆盖 {coverage:.0f} 点 < 红线 {red_points:g}"
                 f"（留存 {IDLE_LOOKBACK_ROUNDS} 轮）"
                 + (f"⇒ 超窗部分由 {src_txt} 补齐" if src_txt else
                    "⇒ 更长的空窗只能由水位/台账补齐"
                    + (f"（{ext['note']}）" if ext["note"] else "")))
    if points >= red_points:
        if _hold_lowfreq:
            return {"ok": True, "level": "warn", "points": points, "point_ms": point_ms,
                    "detail": ("⚠ **黄** " + body + " ⇒ 超过 73 红线，但 stale_policy=hold 且 4h 低频"
                               " ⇒ **空窗不判红**（W71 Q4，老板 2026-12-28 批准；独立硬判据"
                               "「planned>0 但 placed==0」与数据面检查照旧；"
                               "回滚 ADATA_SELFCHECK_HOLD_IDLE_STRICT=1）")}
        return {"ok": False, "level": "fail", "points": points, "point_ms": point_ms,
                "detail": (body + f" ⇒ **超过过去一年最长空窗**（11-08 基线最长 72 点）⇒ "
                                   f"查 ADATA_CRYPTO_EXEC 是否被关 / 目标解析是否死住 / "
                                   f"调度器是否空转（判据口径 DEF-20261031-09 ②，2026-11-10 改）")}
    if points >= warn_points:
        return {"ok": True, "level": "warn", "points": points, "point_ms": point_ms,
                "detail": ("⚠ **黄** " + body + " ⇒ 空窗已超出 P95（34 点），先看一眼"
                                                    "（未到红：不改 rc）")}
    # 只有"整窗都没动作"才是**下界**（窗口不够长 ⇒ 判不了更高档）；找到过动作 ⇒ 读数完整
    note = (f"｜（整窗无动作且窗口只覆盖 {coverage:.0f} 点 < 黄线 {warn_points:g} ⇒ 空窗 ≥ 这个数，"
            f"判据未触发）" if (not has_act and coverage < warn_points) else "")
    return {"ok": True, "level": "ok", "points": points, "point_ms": point_ms,
            "detail": body + note}


def _check_not_idle(state_dir: Path, *, now_ms: int,
                    bar_ms: int | None = None) -> tuple[bool, str]:
    """`(ok, detail)` 兼容壳（黄档 `ok=True`；黄/红的区分看 `_idle_check` 的 `level`）。"""
    v = _idle_check(state_dir, now_ms=now_ms, bar_ms=bar_ms)
    return bool(v["ok"]), str(v["detail"])


def _c7_lookback() -> int:
    """C7 回看多少轮（缺省 30 轮 ≈ 30 分钟@60s 调度）。"""
    try:
        return max(1, int(os.environ.get("ADATA_SELFCHECK_C7_LOOKBACK") or 30))
    except ValueError:
        return 30


def _check_signal_no_fill(state_dir: Path, *, lookback: int = 30) -> tuple[bool, str]:
    """C7：最近 `lookback` 轮里**计划层想下单（`planned>0`）却一单没落**（且 exec 开着）⇒ 红。

    ## 这条判的是哪类病（老板 2026-10-27 令）

    「策略算出目标 → 引擎却什么都没做 → 日志全绿」是**本项目反复踩的静默失败**：
    10-24 那笔到期平仓连错 96 次（日志只显示 `expiry None → None`）、
    以及更早的"信号出了但风控全拒"。C1~C6 都抓不到这类 —— 它们只看基础设施，
    不看"**业务结果**"。

    数据源 = `<state>/magic_rounds.jsonl`（`magic.py` 每轮落一条明细；
    台账 `runs` 按天去重，回答不了这个问题）。

    ## 🔴 判红口径（2026-10-31 改口径；**2026-11-01 再收紧「有信号」的定义**）

    旧口径是 `targets > 0 且 placed == 0` ⇒ **健康稳态下必然常红**（狼来了）：
    `targets` = `map_targets()` 返回的字典长度，而策略对 `signal=0` 也写 `0.0`
    ⇒ 它**恒等于 40**（"策略有话要说"≠"本轮要下单"）；而持仓已在目标附近时
    `plan_orders` 只产出 `skip(within_deadband)`，本轮本来就无单可下。
    实测 2026-10-31T07:52:16 轮：`targets=40 / planned=0 / placed=0 / rejected=0 / skipped=40`。

    🔴 **DEF-20261028-08（2026-11-01 落地）**：「有信号」的判据从 `targets` 计数改成
    **非零目标权重** `gross > 0`（acceptance 原文：判据改用 `gross>0`）。理由见缺陷单：
    `targets` 是**标的个数**，40 只全 `0.0`（明确空仓）时它也是 40 ⇒ 把"策略说空仓"
    误读成"有信号没落地"。新口径**更严**（空仓被排除 ⇒ 不再常红；真有非零目标时照红）：

      ① 判红：`gross > 0` 且 `planned > 0` 且 `placed == 0` 且 `exec_on` 且非 `dry`；
      ② **旧格式轮次**（明细里没有 `gross`）⇒ **跳过**：既不判红，也不计入"已落单"
         （`targets` 计数语义不可信 —— 那正是本单的根因，不许拿它顶替）；
      ③ **最新一个活跃轮次**（`targets>0` / `exec_on` / 非 dry）若缺 `gross` 或 `planned`
         键 ⇒ **判红**（`明细缺字段 ⇒ 无法判定`，**防写出方静默回退**）；
         只对**最新一轮**判，避免旧明细把 C7 空红一整个窗口。
      ④ `rejected` / `failed` 只用于**说清原因**，不参与判定（目标是"没落地"这件事本身）。
    """
    path = state_dir / "magic_rounds.jsonl"
    if not path.exists():
        # 文件不存在：如果根本没跑过 magic 引擎（无 magic_last_bar），这不算错；
        # 跑了却没有明细 ⇒ 无法判定 ⇒ **报红**（判据缺失不许静默放过）。
        if not (state_dir / "magic_last_bar").exists():
            return True, "未启用 magic 引擎（无 magic_rounds.jsonl / magic_last_bar）"
        return False, "magic 引擎在跑但缺 magic_rounds.jsonl ⇒ 无法判定（不许静默放过）"
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        recs = [json.loads(ln) for ln in lines[-lookback:]]
    except Exception as e:                                # noqa: BLE001
        return False, f"magic_rounds.jsonl 读不懂：{type(e).__name__}: {str(e)[:60]}"

    # 🔴 2026-11-04（magicr5 上线时踩到）：**只判"当前活跃策略"的轮次**。
    #    切过策略后，退休策略（r1_b）留下的「计划下单但被风控拒」会一直占着 lookback 窗口
    #    ⇒ 对新策略的健康状况做**错误指控**（实测：r5 上线后 C7 红，红的 5 轮全是
    #    11:21~11:31 的 r1_b `NOTIONAL_EXCEEDED` —— 那是当时临时压 `MAX_GROSS` 的实验）。
    #    判据只该回答"**现在这套策略**有没有丢信号"。缺 `strategy` 字段的旧轮次**保留**（fail-safe，
    #    不许靠缺字段悄悄减样本）。
    n_other_strategy = 0
    try:
        from .intraday import load_spec as _load_spec          # noqa: PLC0415

        _active = str(_load_spec(None).get("name") or "")
    except Exception:                                          # noqa: BLE001
        _active = ""
    if _active:
        _kept = [r for r in recs
                 if (not r.get("strategy")) or str(r.get("strategy")) == _active]
        n_other_strategy = len(recs) - len(_kept)
        recs = _kept

    def _nonzero_targets(r: dict) -> bool | None:
        """本轮有没有**非零目标权重**。`None` = 旧格式判不了（见 ②）。

        优先 `gross`（目标权重绝对值之和，`magic.py` 每轮都写）；
        其次 `targets_nz`（非零目标只数，2026-11-01 起建议加的冗余字段）；
        只有 `targets` 计数 ⇒ `None`：它的语义是标的个数，**不是**"有信号"。
        """
        if r.get("gross") is not None:
            try:
                return float(r["gross"]) > 0
            except (TypeError, ValueError):
                return None
        if r.get("targets_nz") is not None:
            try:
                return int(r["targets_nz"]) > 0
            except (TypeError, ValueError):
                return None
        return None

    def _is_active_round(r: dict) -> bool:
        """会真下单的轮次（有目标 + exec 开着 + 非 dry）。"""
        return (int(r.get("targets") or 0) > 0 and bool(r.get("exec_on"))
                and not r.get("dry"))

    def _planned(r: dict) -> int | None:
        """本轮计划层想下几单；`None` = 旧格式（无 `planned` 键）或值不可解 ⇒ 无法判定。"""
        if "planned" not in r or r.get("planned") is None:
            return None
        try:
            return int(r["planned"])
        except (TypeError, ValueError):
            return None

    def _is_at_target_only(r: dict) -> bool:
        """兼容名（口径实现见模块级 `_at_target_only`，C11 硬判据共用同一份）。"""
        return _at_target_only(r)

    # ③ 最新一个**活跃轮次**缺字段 ⇒ 判红（防写出方回退；旧明细不至于把整个窗口空红）
    latest_active = next((r for r in reversed(recs) if _is_active_round(r)), None)
    if latest_active is not None:
        if "gross" not in latest_active:
            return False, (f"最新一轮明细 {latest_active.get('ts')} **缺 gross 字段** ⇒ "
                           f"无法判定「有没有非零目标」（防写出方回退：确认部署版本含 "
                           f"magic.py 的 gross 字段；旧口径 targets=40 恒真不能用）")
        if "planned" not in latest_active:
            return False, (f"最新一轮交易明细 {latest_active.get('ts')} **缺 planned 字段** ⇒ "
                           f"无法判定「计划下单」几笔（防写出方回退：确认部署版本含 "
                           f"magic.py 的 planned 字段）")

    bad: list[dict] = []
    n_planned_rounds = 0        # 有非零目标（gross>0）且计划要下单的轮次数
    n_placed_rounds = 0         # 其中真的落单的轮次数
    n_old = 0                   # 旧格式（无 gross/targets_nz）跳过的轮次数
    n_flat = 0                  # 明确空仓（gross==0）的轮次数
    n_at_target = 0             # 「已到目标」的合法拒单轮次数（差额 < 最小名义）
    for r in recs:
        if not _is_active_round(r):
            continue
        nz = _nonzero_targets(r)
        if nz is None:                # ② 旧格式 ⇒ 跳过，不判红、不计入"已落单"
            n_old += 1
            continue
        if not nz:                    # 策略明确说空仓（全 0 目标）⇒ 本来就没有该落地的单
            n_flat += 1
            continue
        p = _planned(r)
        if p is None:                 # 旧格式（无 planned）⇒ 无法判定，不判红
            n_old += 1
            continue
        if p <= 0:                    # 本轮计划层无事可做（持仓已在目标附近）⇒ 正常
            continue
        n_planned_rounds += 1
        if int(r.get("placed") or 0) > 0:
            n_placed_rounds += 1
        elif _is_at_target_only(r):
            # 🔴 2026-11-04：「已到目标、无需再动」——差额 < 最小名义 / 不可量化，
            #    引擎拒单是对的（不硬凑垃圾单）；这不是"信号未落单"，不计入 bad。
            n_at_target += 1
        else:
            bad.append(r)

    if not bad:
        tail = []
        if n_flat:
            tail.append(f"明确空仓 {n_flat} 轮（gross=0）")
        if n_at_target:
            tail.append(f"已到目标 {n_at_target} 轮（差额 < 最小名义 / 不可量化，拒单正确）")
        if n_other_strategy:
            tail.append(f"其它策略跳过 {n_other_strategy} 轮（只管当前策略）")
        if n_old:
            tail.append(f"旧格式跳过 {n_old} 轮（无 gross/planned 字段）")
        return True, (f"最近 {len(recs)} 轮：计划下单 {n_planned_rounds} 轮 / 已落单 "
                      f"{n_placed_rounds} 轮"
                      + ("；" + "，".join(tail) if tail else "") if recs else "无明细")
    r = bad[-1]
    # 拒单原因码（DEF-20261031-02 起 `magic_rounds.jsonl` 里有）—— 让"为什么没下单"一眼可见，
    # 不必再兜 selfcheck → rounds → risk_events 三步。
    codes = r.get("rejected_codes") or {}
    why = "、".join(f"{k}×{v}" for k, v in list(codes.items())[:4]) if codes else "旧版明细无 code"
    return False, (f"最近 {len(recs)} 轮里有 {len(bad)} 轮「计划下单但 0 落单」"
                   f"（最近一次 {r.get('ts')}：planned={r.get('planned')}、placed=0、"
                   f"rejected={r.get('rejected')}[{why}]、failed={r.get('failed')}）")


def _interval_seconds(txt: object) -> int | None:
    """把策略周期串（`15m` / `5m` / `240min` / `4h` / `1d`）解析成秒；读不懂 ⇒ `None`。"""
    import re
    m = re.fullmatch(r"\s*(\d+)\s*(min|m|h|d)\s*", str(txt or "").lower())
    if not m:
        return None
    return int(m.group(1)) * {"min": 60, "m": 60, "h": 3600, "d": 86_400}[m.group(2)]


def _funding_max_age_s(state_dir: Path, *, floor_s: float = 2 * 3600) -> tuple[float, str]:
    """C14 的「停摆」上限 = `max(2h, 2×策略周期 + 15min)`。

    🔴 **为什么不能写死 2 小时**（2026-11-15 自查发现的假红）：资金费同步挂在 magic 的
       **慢路径**（新 bar 才跑），而慢路径的节奏 = **策略周期**（`magic_last_bar` 按
       `spec["interval"]` 推进）。挂 4h / 1d 周期策略时，正常节奏本来就是 4h / 24h 一次
       —— 写死 2h 会把"正常"判成"停摆"，容器天天 `unhealthy`（比不判还糟）。

    ## 周期从哪读（W59，2026-12-28：修无指针时的假红）

    1. **优先** `<state>/active_strategy.json` 的 `interval`（旧路径，部署时写指针才有）；
    2. 指针**不存在** ⇒ 走**引擎同一份视图** `intraday.load_spec(None, state_dir=…)`：
       `ADATA_CRYPTO_STRATEGY_FILE`（或内置缺省）解析出的策略文件 `CONFIG.live.interval` /
       `CONFIG.bars`（`4h` / `240min`）—— 容器生产走 env 指定策略、**没有**指针，旧实现
       因此退回 2h：4h 策略每轮之后满 2h 就转红、下一轮又转绿（C14 假红）。
    3. 指针存在但读不懂 / `interval` 读不懂 ⇒ 退回 2h 下限（**不**回退策略文件：坏指针
       是权威故障，照旧 fail-closed）；
    4. 指针缺失且引擎视图也取不到 interval（load_spec 抛错等）⇒ 退回 2h 下限（fail-closed：
       宁可早红，不静默放宽）。
    """
    sd = Path(state_dir)
    p = sd / "active_strategy.json"
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw = None
    except OSError:
        return floor_s, "2 小时（读不到活跃指针，用下限）"
    if raw is not None:
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None
        iv = doc.get("interval") if isinstance(doc, dict) else None
        sec = _interval_seconds(iv)
        if sec is None:
            return floor_s, f"2 小时（指针 interval={iv!r} 读不懂，用下限）"
        need = 2 * sec + 900
        if need <= floor_s:
            return floor_s, f"2 小时（周期 {iv}）"
        return float(need), f"{need / 3600:.2f} 小时（周期 {iv} × 2 + 15 分钟）"
    # 指针不存在 ⇒ 引擎视角（与 run_round 同一份 load_spec / 同一个解析顺序）
    try:
        from .intraday import load_spec                        # noqa: PLC0415
        spec = load_spec(None, state_dir=sd)
        iv = spec.get("interval")
        sec = _interval_seconds(iv)
        if sec is None:
            return floor_s, f"2 小时（引擎视图 interval={iv!r} 读不懂，用下限）"
        need = 2 * sec + 900
        tag = f"引擎视图 {spec.get('name')}/{spec.get('source')}"
        if need <= floor_s:
            return floor_s, f"2 小时（{tag} 周期 {iv}）"
        return float(need), f"{need / 3600:.2f} 小时（{tag} 周期 {iv} × 2 + 15 分钟）"
    except Exception as e:                                     # noqa: BLE001
        return floor_s, (f"2 小时（无活跃指针且引擎视图取不到 interval："
                         f"{type(e).__name__}: {str(e)[:60]}）")


def _check_funding_sync(state_dir: Path, *, now_ms: int | None = None,
                        max_age_s: float | None = None) -> tuple[bool, str]:
    """C14：资金费**入账在跑**（2026-11-15 加，REQ-20261115-05）。

    判据 = **同步水位** `<state>/funding_sync_ok_at`（毫秒 epoch，`tick.sync_funding`
    每次成功后写；`skipped`（今日已入账）也算成功 —— 判的是"**拉取动作**发生过"）。

    · 文件缺失 ⇒ 红（从未成功同步：要么引擎没跑，要么这条路径根本没接上）
    · `now − 水位 > max_age_s` ⇒ 红（停摆）。`max_age_s=None` ⇒ 按活跃策略周期推导
      （`max(2h, 2×周期+15min)`，见 `_funding_max_age_s`：4h 策略的正常节奏就是 4h 一次）
    · 否则绿，detail 报水位距今多久

    🔴 **为什么不用 `max(funding.ts)` 当判据**：没有持仓就没有资金费流水 ⇒ 用"最后一行时间"
       会把"空仓"误判成"停摆"（假红）。水位与有没有流水无关，只证明同步动作在跑。
    """
    p = Path(state_dir) / "funding_sync_ok_at"
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if max_age_s is None:
        max_age_s, limit_why = _funding_max_age_s(Path(state_dir))
    else:
        limit_why = f"{max_age_s / 3600:.2f} 小时（显式传入）"
    try:
        raw = p.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return False, (f"从未成功同步（{p.name} 不存在）—— 资金费入账没接上"
                       f"（2026-11-06~11-15 停摆 10 天即此类）")
    except OSError as e:
        return False, f"读不到 {p.name}：{type(e).__name__}: {str(e)[:80]}"
    try:
        at = int(float(raw))
    except (TypeError, ValueError):
        return False, f"{p.name} 内容读不懂：{raw[:40]!r}"
    age_s = (now - at) / 1000.0
    ts_iso = datetime.fromtimestamp(at / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if age_s > max_age_s:
        return False, (f"资金费同步**停摆**：水位 {ts_iso}，已 {age_s / 3600:.1f} 小时"
                       f"（上限 {limit_why}）")
    if age_s < -300:                                   # 时钟回拨/水位写坏：宁可红，不许静默
        return False, f"水位 {ts_iso} 在未来 {-age_s:.0f}s（时钟回拨或文件被写坏）"
    return True, f"水位 {ts_iso}（{age_s / 60:.1f} 分钟前，上限 {limit_why}）"


def _check_bars_cache(state_dir: Path) -> tuple[bool, str]:
    """C9：策略窗口够不够（`bars_cache.stats()` 的 `ok`）。

    为什么单独一条判据：`limit` 调到天上也不够 60 个 4h 桶（DEF-20261027-14），
    而窗口不够时策略**照常算、照常出目标**，只是口径与回测不同 —— C1~C7 全绿也抓不到。
    缓存覆盖不足时引擎会 fail-closed 不交易；这里再判一次，是为了让"**不交易的原因**"可追溯。

    🔴 **2026-10-28 P2.5**：判据跟着**活跃策略的周期**走（原先写死 5m/4h 桶 ⇒ 4h/1d 策略
    永远判红、5m 的判据也被套到别的周期上）。取不到 spec 时退回 5m/layer_event 并在叙述里说明。
    """
    from . import bars_cache                                  # noqa: PLC0415

    iv, bucket, warm, why = "5m", True, None, "解不出策略 ⇒ 按 5m/layer_event 口径判"
    try:
        from .intraday import load_spec                        # noqa: PLC0415

        spec = load_spec(None)
        iv = str(spec.get("interval") or "5m")
        bucket = spec.get("mode") == "layer_event"
        warm = spec.get("warmup_bars")
        why = f"策略 {spec.get('name')}｜{iv}"
    except Exception as e:                                    # noqa: BLE001
        why = f"{why}（{type(e).__name__}: {str(e)[:60]}）"
    # 🔴 2026-11-05 换源：判据走**实盘口径**（`need_for_live`，含 4h 重采样行数下限 MIN_4H_ROWS）
    #    —— 与引擎 `run_round` 同一需求，否则"引擎拒跑"会被 C9 判成绿的。
    # 2026-12-27：`exhausted` = 源侧穷尽标记（bars_exhausted.json）—— 晚上架标的
    # （如 RAVEUSDT，2268 根 < 2400，交易所没有更早数据）按「自首根起连续覆盖」验收，
    # 与引擎 read_window 的同一份口径（bars_cache._exhausted_ok）。
    s = bars_cache.stats(state_dir=state_dir, interval=iv, bucket_4h=bucket, warmup_bars=warm,
                         need=bars_cache.need_for_live(iv, warmup_bars=warm, bucket_4h=bucket),
                         exhausted=set(bars_cache.load_exhausted(state_dir)))
    ok = bool(s.get("ok"))
    cov = (f"4h 桶 中位 {s.get('buckets_4h_median')} / 最小 {s.get('buckets_4h_min')}"
           f"（需 ≥ {bars_cache.MIN_BUCKETS_4H}）" if s.get("criterion", "").startswith("完整")
           else f"bar 根数 最小 {s.get('bars_min')}（需 ≥ {s.get('need_bars')}）")
    return ok, (f"{why}｜{cov} · 水位落后 {s.get('lag_bars')} 根"
                f"（需 ≤ {bars_cache.MAX_LAG_BARS}）· {s.get('symbols')} 只 · "
                f"{str(s.get('detail') or '')[:120]}")


def _check_position_in_whitelist(con, state_dir: Path, *, recent_min: int = 30) -> tuple[bool, str]:
    """C8：最近 `recent_min` 分钟内的持仓快照里 `amt≠0` 的标的，是否都在
    `<state>/liquidity.json` 的白名单内。

    背景（DEF-20261027-13）：`risk.evaluate()` 的**减仓单也要过白名单**（设计意图：池算错了
    宁可人工介入）。因此标的掉出白名单 = **平仓单会被 `R_SYMBOL` 拒**，属于"可能卡仓"。
    老板 2026-10-27 口径：**不放开拦截，但必须提前报警** ⇒ 本判据只报不拦（不改任何 gate）。

    🔴 **为什么只看"最近 N 分钟"的快照**（2026-10-27 部署后实测到的假阳性）：
    `positions` 表**只在有仓时写行**（`magic` 用 `[p for p in positions if amt≠0]`）⇒
    持仓平掉之后**不会**再写一行"0 仓"，表里最后一行永远是"上一笔持仓"。
    原实现取 `max(ts)` 全表 ⇒ 会把**已经平掉 40 小时**的 COMPUSDT 当成当前持仓，
    报"C8 红/或持仓 1 只"（实测 2026-10-27T11:12：快照 10-25T18:05，滞后 2467 分钟）。
    现在：只认 `now - recent_min` 内的快照；没有 ⇒ **视为无仓**（口径写进 detail，可追溯）。
    """
    liq_file = state_dir / "liquidity.json"
    try:
        liq = json.loads(liq_file.read_text(encoding="utf-8"))
    except Exception as e:                                    # noqa: BLE001
        return False, (f"读不到 {liq_file.name}（{type(e).__name__}）⇒ 无法判定持仓是否可平"
                       "（不许静默放过）")
    allowed = set(liq.get("allowed") or [])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    since = (now - timedelta(minutes=int(recent_min))).strftime("%Y-%m-%dT%H:%M:%S")
    row = con.execute("SELECT max(ts) FROM positions").fetchone()
    ts_all = row[0] if row else None
    rows = con.execute(
        "SELECT symbol, amt FROM positions WHERE ts >= ? AND abs(amt) > 0", [since]).fetchall()
    tail = f"｜白名单 {len(allowed)} 只 source={liq.get('source')} floor={liq.get('floor')}"
    if not rows:
        return True, (f"近 {int(recent_min)} 分钟无持仓快照 ⇒ 视为无仓（快照只在有仓时写；"
                      f"表内最后快照 {ts_all}）{tail}")
    held = {str(s) for s, _ in rows}
    outside = sorted(held - allowed)
    ts_last = con.execute(
        "SELECT max(ts) FROM positions WHERE ts >= ?", [since]).fetchone()[0]
    if outside:
        return False, (f"持仓 {len(held)} 只里 {len(outside)} 只不在白名单 ⇒ 平仓单会被 R_SYMBOL 拒："
                       f"{outside[:5]}（快照 {ts_last}）{tail}")
    return True, f"持仓 {len(held)} 只均在白名单内（快照 {ts_last}）{tail}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.selfcheck",
                                 description="加密实盘运行体检（C1~C13）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--state-dir", default=None)
    # 🔴 DEF-20261031-09 ③（2026-11-01）：**给驱动用的模式**。
    #    缺陷单的口径是「healthcheck 只放『进程在跑 + 最近一轮是否成功』，业务判据走
    #    独立 timer + 告警」。本模式就是那个"能被程序消费"的出口：
    #    单行输出 + rc 语义（0 全绿 / 1 有红），可以直接被 docker HEALTHCHECK、
    #    systemd `ExecStart=/…/python -m live_crypto.selfcheck --healthcheck`、
    #    或 cron + 告警脚本消费 —— 不需要人肉看输出。
    ap.add_argument("--healthcheck", action="store_true",
                    help="单行输出（rc=0 绿 / 1 红），给容器 healthcheck / systemd timer 用")
    a = ap.parse_args(argv)
    res = check(Path(a.state_dir) if a.state_dir else None)
    if a.healthcheck:
        bad = [c for c in res["checks"] if not c["ok"]]
        head = "OK" if not bad else "FAIL"
        why = "；".join(f"{c['id']} {c['name']}" for c in bad[:4])
        print(f"[{head}] selfcheck {res['now']} checks={len(res['checks'])} "
              f"failed={len(bad)}" + (f" :: {why}" if why else ""))
        return 0 if res["ok"] else 1
    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False))
    else:
        print(f"=== 加密实盘运行体检 @ {res['now']} ===")
        for c in res["checks"]:
            mark = "✓" if c["ok"] else "✗"
            print(f" {mark} {c['id']} {c['name']:16s} {c['detail']}")
        print("---")
        print("结论：" + ("全部通过 ✅" if res["ok"] else "有判据变红 ❌"))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
