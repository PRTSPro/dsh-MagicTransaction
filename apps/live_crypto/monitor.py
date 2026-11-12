# -*- coding: utf-8 -*-
r"""monitor.py —— **本机隔离的加密信号监测会话**（P3，2026-11-06 老板令）。

老板原话（2026-11-06 11:1x / 11:2x）：

> 「对于Agent仪表台里面的实盘相关内容，我希望做的实盘不是一个账本台账，而是实盘信号监测。
>   它可以选择想要监测的策略，进行运行实盘监测。……我目前主要关注在加密领域，这个领域最优先。」
> 「仪表台的实盘部分功能要在本机跑，要用实时的数据源，像服务器端隔离出一个环境，但是只负责产出信号」

## 这个模块干什么

在本机（E:\A-data 工作站）按节奏跑**某一颗加密引擎的 dry 路径**，把每轮的
「目标权重 / 触发数 / 被挡原因 / 行情来源」落成一行 JSONL —— **只产出信号**：

* **不读账户**：本机没有任何 `BINANCE_*` key（实测只有 `ADATA_CRYPTO_PROXY`）。
  引擎的 `/fapi/v2/account` 依赖用 `ADATA_CRYPTO_ACCOUNT_OPTIONAL=1` + `--dry-run`
  切掉（见 `magic.py::run_round` 里那段可关闭的免账户分支，默认关）。
* **不下单**：`ADATA_CRYPTO_EXEC` 恒 `off`，且引擎侧还有「无权益 ⇒ 强制 exec_on=False」双保险。
* **不碰生产 state**：`ADATA_STATE_DIR` / `LIVE_DATA` / `--state` 全部指到隔离根
  `E:\A-data\_state\console_monitor\crypto\state`（独立锁、独立 bars_cache、独立 ledger），
  与容器 `/srv/adata/state`、本机 `apps\live\data` 零共享。
* **不碰远端**：不 SSH、不动容器、不写 `/srv/adata`。

## 用法

```powershell
# 跑一轮就退出（机器接口；判据 M1 用它）
python -m live_crypto.monitor --strategy crypto_magic_r4 --engine magic --once --json

# 按 300 秒节奏连续跑（人工 Ctrl-C 或 --stop-file 结束）
python -m live_crypto.monitor --strategy crypto_magic_r4 --engine magic --interval 300
```

## 落盘（都在隔离根里）

| 文件 | 内容 |
|:--|:--|
| `<root>/monitor.jsonl` | 每轮一行：`{ts, bar, engine, strategy, targets, triggered, blocked[], rc, ms, …}` |
| `<root>/monitor_status.json` | 会话状态：`{running, pid, started_at, strategy, engine, interval, last_round}` |
| `<root>/monitor.lock` | 单例锁（pid）；同一隔离根同时只允许一个监测会话 |
| `<root>/state/` | 引擎自己的 state（`magic_last_bar` / `bars_cache.parquet` / `ledger.duckdb` / `magic_rounds.jsonl`） |
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 🔴 铁律 14（2026-10-18 又踩一次；2026-11-09 lead 实测本文件在 GBK 控制台直跑崩溃）：
#    Windows 计划任务 / 管道重定向 / `--json` 输出里带 `⇒`、emoji 时，stdout 是 cp936 ⇒
#    `UnicodeEncodeError: 'gbk' codec can't encode character '\u21d2'`，一句话没打出来、进程先炸。
#    入口一律 reconfigure（不依赖外部 PYTHONIOENCODING）；`errors="replace"` 保证永不再因编码崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):     # 非文本流 / 已被重定向成 BytesIO
        pass

#: `apps` 目录（`python -m live_crypto.magic` 必须在这里跑）
APPS_DIR = Path(__file__).resolve().parent.parent


def _repo_root() -> Path:
    """仓根 —— **唯一来源是 `scripts\\v2\\路径.py::ROOT`**（AGENTS 硬约束 3b：不许在消费点写死盘符）。

    门禁「跨盘一致性」D1 会判新文件里的路径字面量；拿不到就按本文件位置推（`apps/live_crypto/x.py` → 上两级）。
    """
    try:
        sys.path.insert(0, str(APPS_DIR.parent / "scripts" / "v2"))
        from 路径 import ROOT as root        # noqa: PLC0415
        return Path(root)
    except Exception:                        # noqa: BLE001 —— 路径模块不可用时退回结构推导
        return APPS_DIR.parent


#: 隔离根（`ADATA_CONSOLE_MONITOR_ROOT` 可覆盖；Host 半与本模块共用同一默认值）
ROOT_DEFAULT = Path(os.environ.get("ADATA_CONSOLE_MONITOR_ROOT") or (_repo_root() / "_state" / "console_monitor"))
#: 加密策略默认搜索目录
STRATEGY_DIR = APPS_DIR / "strategy" / "examples" / "crypto"
#: 每轮子进程硬超时（秒）；4h 策略冷启动 seed 会久一点，给足
ROUND_TIMEOUT_S = 300


def _iso_local(ms: int | None = None) -> str:
    """本地时区 ISO（人读）。"""
    ts = time.time() if ms is None else ms / 1000.0
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S%z")


def resolve_strategy(arg: str) -> Path:
    """把 `--strategy` 解析成策略文件路径：原样路径 → 名字（examples/crypto/<name>.py）。"""
    p = Path(arg)
    if p.is_file():
        return p.resolve()
    cand = STRATEGY_DIR / (arg if arg.endswith(".py") else f"{arg}.py")
    if cand.is_file():
        return cand.resolve()
    raise SystemExit(f"[monitor] 策略不存在：{arg}（也不是 {STRATEGY_DIR.name}/ 下的名字）")


def isolated_paths(root: Path) -> dict[str, Path]:
    """隔离根的目录布局（唯一来源；Host 半也按这个布局读）。"""
    state = root / "state"
    return {
        "root": root,
        "state": state,
        "jsonl": root / "monitor.jsonl",
        "status": root / "monitor_status.json",
        "lock": root / "monitor.lock",
    }


def child_env(state_dir: Path) -> dict[str, str]:
    """子进程环境：state 全隔离 + EXEC 关 + 免账户分支开 + 清掉任何 BINANCE_* key。"""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("BINANCE_"):
            env.pop(k, None)          # 🔴 监测绝不读账户：连 key 都不给它看见
    env.update({
        "ADATA_STATE_DIR": str(state_dir),
        "LIVE_DATA": str(state_dir),
        "ADATA_CRYPTO_EXEC": "off",
        "ADATA_CRYPTO_ACCOUNT_OPTIONAL": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    return env


def _parse_last_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed([ln for ln in stdout.splitlines() if ln.strip()]):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _blocked_from(res: dict[str, Any]) -> list[dict[str, Any]]:
    """把引擎输出里"为什么没动/没算"的几类事实整理成 blocked 列表（不新增判断，只搬运）。"""
    out: list[dict[str, Any]] = []
    if res.get("ok") is not True:
        out.append({
            "code": str(res.get("code") or "ENGINE_ERROR"),
            "why": str(res.get("reason") or "引擎本轮未产出目标（详见 record.engine_raw 摘要）")[:300],
            "symbols": [],
        })
    absent = res.get("targets_absent") or {}
    if int(absent.get("n") or 0) > 0:
        out.append({"code": "ABSENT_TARGET",
                    "why": "策略对该标的本轮没表态（signal IS NULL）⇒ fail-closed 不动",
                    "symbols": list(absent.get("symbols") or [])[:20]})
    expired = res.get("targets_expired") or {}
    if int(expired.get("n") or 0) > 0:
        out.append({"code": "STALE_TARGET",
                    "why": f"权重过期（最大 {expired.get('max_weight_age_s')}s）⇒ 不平不建",
                    "symbols": list(expired.get("symbols") or [])[:20]})
    dropped = res.get("symbols_dropped") or {}
    if int(dropped.get("count") or 0) > 0:
        out.append({"code": "NOT_TRADABLE",
                    "why": str(dropped.get("why") or "本交易所不可交易"),
                    "symbols": list(dropped.get("symbols") or [])[:20]})
    return out


def _cache_counts(path: Path, interval: str) -> dict[str, int]:
    """逐标的根数（读 cache parquet；文件不在/读不动 ⇒ 空）。"""
    if not path.exists():
        return {}
    try:
        import pandas as pd                                # noqa: PLC0415
        df = pd.read_parquet(path, columns=["ts_code", "time"])
        return {str(k): int(v) for k, v in df.groupby("ts_code").size().items()}
    except Exception:                                      # noqa: BLE001
        return {}


def _short_symbols(path: Path, interval: str, need: dict[str, Any],
                   symbols: list[str] | None = None) -> list[str]:
    """低于 `need["min_bars"]` 的标的（**判据只用 bars_cache 自己的下限**，不另立阈值）。

    🔴 `symbols` 必传（2026-11-12 修复 ②）：旧实现只遍历**缓存里已有的键**
    ⇒ 缓存为空时"不足标的"= 0 只，可 `seed()` 仍拿着 `symbols` 去补
    ⇒ 报"补前最小 0 根（0 只不足）"这种自相矛盾的进度，也看不出缺了谁。
    现在按**请求的标的清单**逐个查；没有记录 = 0 根 = 不足。
    """
    counts = _cache_counts(path, interval)
    universe = [str(s).strip() for s in (symbols if symbols is not None else counts)
                if str(s).strip()]
    return sorted([sym for sym in universe if int(counts.get(sym, 0)) < int(need["min_bars"])])


def _min_count(counts: dict[str, int], symbols: list[str]) -> int:
    """请求标的的**最小**根数；没有记录 = 0（不是"跳过这只"）。"""
    return min((int(counts.get(str(s).strip(), 0)) for s in symbols), default=0)


def _drop_symbols(path: Path, syms: list[str]) -> dict[str, Any]:
    """把不足标的的缓存行**整段删掉**再交给 seed 补。

    为什么必须删：`bars_cache.seed()` 的缺口判据只看**首尾**（`_missing_spans(have, a, b)`），
    而本机隔离缓存的实际病态是**中间有洞**（实测 19/58 只空洞率 49%~69%，但跨度都是 400 天）
    ⇒ 不删的话 seed 认为"已覆盖"直接 `done`，永远补不回来（2026-11-09 实测）。
    删掉后该标的变成"无记录" ⇒ seed 走整段拉取，缺口自然补齐。
    """
    if not syms:
        return {"dropped": 0, "rows": 0}
    if not path.exists():
        # 缓存不存在 = 本来就没有行可删。修复 ② 后"空缓存"会让 short=全部请求标的，
        # 这里若不挡住，`pd.read_parquet(path)` 会 FileNotFoundError（旧实现 short 恒空，踩不到）。
        return {"dropped": 0, "rows": 0}
    import pandas as pd                                    # noqa: PLC0415
    df = pd.read_parquet(path)
    keep = df[~df["ts_code"].isin(syms)]
    dropped_rows = int(len(df) - len(keep))
    bak = path.with_suffix(path.suffix + ".bak")
    if not bak.exists():                                   # 只留第一次的原始备份（回滚点）
        try:
            import shutil                                  # noqa: PLC0415
            shutil.copy2(path, bak)
        except OSError:
            pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    keep.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    return {"dropped": len(syms), "rows": dropped_rows, "symbols": syms[:20]}


def _tradable_symbols(symbols: list[str], env: str, *, time_limit_s: float = 60.0
                      ) -> tuple[list[str], list[str], str | None]:
    """按**执行 env** 的 `exchangeInfo` 过滤，和 `magic.run_round` 的 `_filter_tradable` 同源。

    D1（2026-11-12）：monitor 在 magic 之前 seed。若把本交易所不存在的标的也补进缓存，
    magic 的 `_filter_tradable` 会把它从 `spec["symbols"]` 剔除，随后
    `bars_cache.merge(..., symbols=...)` 又把该标的从缓存里裁掉 ⇒ 下一轮 monitor 又看到
    0 根，每轮重拉整段（实测 ICPUSDT 每轮 38,400 根）。两边必须用同一个 universe。
    """
    try:
        from live_crypto.binance_um import UmClient      # noqa: PLC0415
        from live_crypto.intraday import make_bucket      # noqa: PLC0415
        from live_crypto.magic import _filter_tradable    # noqa: PLC0415
        client = UmClient(env=env, api_key="", api_secret="", recv_window_ms=60_000,
                          budget_s=float(max(60.0, time_limit_s)), bucket=make_bucket())
        keep, drop = _filter_tradable(client, list(symbols))
        return list(keep), list(drop), None
    except Exception as e:                                # noqa: BLE001
        # 过滤失败不阻断补数；magic 侧仍会再过滤一次，下一轮会重试。
        return list(symbols), [], f"{type(e).__name__}: {e}"[:200]


def ensure_cache_ready(*, interval: str, symbols: list[str], state_dir: Path, env: str,
                       time_limit_s: float = 900.0, progress: bool = False,
                       warmup_bars: int | None = None) -> dict[str, Any]:
    """**首次自动 seed / 缺口自动补**（老板 2026-11-06 令：「必要的缓存为什么不上」）。

    判据来源 = `bars_cache.need_for_live(interval, warmup_bars=...)`（**不另立阈值**）：
      · 已够 ⇒ `{needed: False, ok: True}`，零动作；
      · 不够 ⇒ ① 把不足标的整段删掉（补内部空洞的唯一办法，见 `_drop_symbols`）
              ② `bars_cache.seed()` 补（带 `time_limit_s`，超时就 `partial`，下一轮续）
              ③ 复检，返回 before/after 的逐标的根数分布与 seed 的 pages/bars/errors。
    """
    from live_crypto import bars_cache                    # noqa: PLC0415
    from live_crypto.binance_um import UmClient           # noqa: PLC0415
    from live_crypto.intraday import make_bucket          # noqa: PLC0415

    need = bars_cache.need_for_live(interval, warmup_bars=warmup_bars)
    path = bars_cache.cache_path(state_dir, interval)
    requested = [str(s).strip() for s in (symbols or []) if str(s).strip()]
    if not requested:
        # 空清单不是"缓存已够"：没有标的就没有可补的东西，fail-closed 让上层显式报错。
        return {"needed": True, "ok": False, "interval": interval,
                "need_bars": int(need["min_bars"]), "path": str(path),
                "n_symbols": 0, "n_requested": 0, "n_tradable": 0, "n_dropped": 0,
                "dropped_symbols": [], "tradable_filter_error": None,
                "n_short_before": 0, "n_short_after": 0,
                "min_before": 0, "min_after": 0,
                "drop": {"dropped": 0, "rows": 0}, "quarantined": None,
                "pages": 0, "bars": 0, "seconds": 0.0, "partial": False,
                "errors": {}, "error": "策略未解析出任何标的（拒绝把空清单当成缓存已就绪）",
                "before": {"ok": False, "bars_min": 0, "detail": "无标的"},
                "after": {"ok": False, "bars_min": 0, "detail": "无标的"}}
    # 🔴 与 magic 共用同一个 universe（D1，2026-11-12）：monitor 若先补了本交易所不存在的标的，
    #    magic 的 `_filter_tradable` 会在 merge 时把它裁掉 ⇒ 下一轮又从 0 重拉，永远补不完。
    keep, dropped, filter_error = _tradable_symbols(requested, env, time_limit_s=time_limit_s)
    symbols = keep
    if not symbols:
        return {"needed": True, "ok": False, "interval": interval,
                "need_bars": int(need["min_bars"]), "path": str(path),
                "n_symbols": 0, "n_requested": len(requested), "n_tradable": 0,
                "n_dropped": len(dropped), "dropped_symbols": dropped[:20],
                "tradable_filter_error": filter_error,
                "n_short_before": 0, "n_short_after": 0,
                "min_before": 0, "min_after": 0,
                "drop": {"dropped": 0, "rows": 0}, "quarantined": None,
                "pages": 0, "bars": 0, "seconds": 0.0, "partial": False,
                "errors": {},
                "error": ("策略标的在本交易所全部不可交易（exchangeInfo 过滤后为空；"
                          "拒绝把空清单当成缓存已就绪）"),
                "before": {"ok": False, "bars_min": 0, "detail": "无标的"},
                "after": {"ok": False, "bars_min": 0, "detail": "无标的"}}
    counts_before = _cache_counts(path, interval)
    st_before = (bars_cache.stats(path, interval=interval, need=need) if path.exists()
                 else {"ok": False, "detail": "缓存文件不存在"})
    # 缓存**损坏**（缺列 / 栅格错 / 读不动）不能只报错等人修：隔离成 .corrupt-<ts> 再重建。
    # 2026-11-09 实测触发过：外部脚本只读 2 列又回写 => 引擎 load() 抛缺列 => 永久 fail-closed。
    quarantined = None
    if path.exists():
        try:
            bars_cache.load(path, bar_ms=int(need["bar_ms"]))
        except Exception as e:                             # noqa: BLE001
            quarantined = path.name + ".corrupt-" + time.strftime("%Y%m%d_%H%M%S")
            try:
                os.replace(path, path.with_name(quarantined))
            except OSError:
                pass
            counts_before = {}
            st_before = {"ok": False,
                         "detail": ("缓存损坏已隔离（%s: %s）" % (type(e).__name__, e))[:200]}
    short = _short_symbols(path, interval, need, symbols)
    if st_before.get("ok") is True and not short:
        return {"needed": False, "ok": True, "interval": interval, "need_bars": int(need["min_bars"]),
                "path": str(path), "n_symbols": len(counts_before), "n_requested": len(requested),
                "n_tradable": len(symbols), "n_dropped": len(dropped),
                "dropped_symbols": dropped[:20], "tradable_filter_error": filter_error,
                "n_short_before": 0, "n_short_after": 0,
                "min_before": _min_count(counts_before, symbols),
                "min_after": _min_count(counts_before, symbols),
                "before": st_before, "after": st_before}
    # 空缓存 + 请求标的非空时 short 会是全部标的；此时没有可删的行，别让 `_drop_symbols`
    # 去 read 一个不存在的 parquet（修复 ② 之前 short 恒空，这条路踩不到）。
    drop = _drop_symbols(path, short) if path.exists() else {"dropped": 0, "rows": 0}
    # 🔴 取数源必须是**行情源**（`magic.bars_env()`，缺省 live=主网），**不是执行 env**（testnet）。
    #    2026-11-09 实测事故：把执行 env 当 source 传给 seed ⇒ 缓存被标成 `testnet`，
    #    而引擎 merge 时按 `source=bars_env()="live"` 判**异源** ⇒ 老行整份丢弃
    #    ⇒ 补了 72.96 万根后引擎只看到最新 1499 根，照旧 `BARS_UNAVAILABLE`（看起来"白补了"）。
    from live_crypto.magic import bars_env as _bars_env     # noqa: PLC0415
    bars_src = _bars_env()
    client = UmClient(env=bars_src, api_key="", api_secret="", recv_window_ms=60_000,
                      budget_s=float(max(600.0, time_limit_s)), bucket=make_bucket())
    seed_res = bars_cache.seed(client, symbols, path=path, interval=interval,
                              time_limit_s=float(time_limit_s), progress=progress,
                              need=need, source=bars_src)
    counts_after = _cache_counts(path, interval)
    st_after = bars_cache.stats(path, interval=interval, need=need)
    short_after = _short_symbols(path, interval, need, symbols)
    return {
        "needed": True,
        # 🔴 stats.ok 只看"缓存里**已有**的标的"；请求里缺失的标的不在它视野内
        #    ⇒ 必须再叠加 `short_after`，否则又会把"缺一只"报成 ok（修复 ② 的核心）。
        "ok": bool(st_after.get("ok")) and not short_after,
        "interval": interval,
        "need_bars": int(need["min_bars"]),
        "path": str(path),
        "n_symbols": len(counts_after),
        "n_requested": len(requested),
        "n_tradable": len(symbols),
        "n_dropped": len(dropped),
        "dropped_symbols": dropped[:20],
        "tradable_filter_error": filter_error,
        "n_short_before": len(short),
        "n_short_after": len(short_after),
        "min_before": _min_count(counts_before, symbols),
        "min_after": _min_count(counts_after, symbols),
        "drop": drop,
        "quarantined": quarantined,
        "pages": seed_res.get("pages"),
        "bars": seed_res.get("bars"),
        "seconds": seed_res.get("seconds"),
        "partial": seed_res.get("partial"),
        "errors": (seed_res.get("errors") or {}),
        "before": {k: st_before.get(k) for k in ("ok", "bars_min", "detail")},
        "after": {k: st_after.get(k) for k in ("ok", "bars_min", "buckets_4h_min", "detail")},
    }


def _load_params(strategy_path: Path) -> dict[str, Any]:
    """策略自己声明的参数（阈值来源）—— 直接问引擎的 `load_spec`，不另写解析。"""
    try:
        from live_crypto.intraday import load_spec        # noqa: PLC0415
        spec = load_spec(str(strategy_path))
        params = spec.get("params") or {}
        return params if isinstance(params, dict) else {}
    except Exception:                                     # noqa: BLE001
        return {}


def _why_block(res: dict[str, Any], *, state_dir: Path, strategy_path: Path) -> dict[str, Any]:
    """**「为什么这轮没触发」** —— 只用引擎已有的中间量/策略参数，拿不到就明说（老板 2026-11-06 要求）。

    允许的三类来源：
      ① 引擎输出：`targets` / `gross` / `targets_absent` / `symbols_dropped`；
      ② 引擎落盘的决策表（`<state>/magic_work/dec_magic.parquet`）：当前 bar 的 `signal` / `prio` / `weight`
         —— 这是策略**自己算出来的列**，不是我们造的指标；
      ③ 策略 `CONFIG.params`（阈值来源，逐键原样）。
    🔴 拿不到就写 `closest=null` + 原因，**不编"距阈值还差多少"**：SQL 策略的触发条件写在策略 SQL 内部，
       引擎只拿到 decisions 列，没有导出条件中间值。
    """
    targets = res.get("targets") if isinstance(res.get("targets"), dict) else {}
    n_symbols = len(targets)
    n_nonzero = sum(1 for w in targets.values() if isinstance(w, (int, float)) and abs(w) > 1e-12)
    out: dict[str, Any] = {
        "n_symbols": n_symbols,
        "n_zero": n_symbols - n_nonzero,
        "n_nonzero": n_nonzero,
        "gross": res.get("gross"),
        "params": _load_params(strategy_path),
        "closest": None,
        "closest_why": None,
        "last_signal_bar": None,
        "bars_since_last_signal": None,
        "signal_true_now": None,
        "basis": None,
    }
    dec = state_dir / "magic_work" / "dec_magic.parquet"
    if dec.exists():
        try:
            import pandas as pd                            # noqa: PLC0415
            df = pd.read_parquet(dec, columns=["ts_code", "time", "signal", "weight", "prio"])
            if len(df):
                cur_time = df["time"].max()
                cur = df[df["time"] == cur_time]
                out["signal_true_now"] = int((cur["signal"] != 0).sum())
                prio_uniq = int(cur["prio"].nunique(dropna=True))
                if prio_uniq > 1:
                    top = cur.reindex(cur["prio"].abs().sort_values(ascending=False).index).head(5)
                    out["closest"] = [
                        {"symbol": str(r.ts_code), "prio": float(r.prio),
                         "weight": float(r.weight), "signal": int(r.signal)}
                        for r in top.itertuples()
                    ]
                    out["basis"] = ("prio = 策略 decisions 里**策略自己算的**优先级列（越大越靠前）；"
                                    "**不是**「距阈值的差」")
                else:
                    out["closest_why"] = (
                        f"该策略未暴露触发距离：触发条件写在策略 SQL 内部（引擎只拿到 decisions 列），"
                        f"且当前 bar 的 prio 列无区分度（{prio_uniq} 个取值）⇒ 按老板口径不编造")
                sig = df[df["signal"] != 0]
                if len(sig):
                    last_bar = sig["time"].max()
                    later = df[df["time"] > last_bar]["time"].nunique()
                    out["last_signal_bar"] = str(last_bar)
                    out["bars_since_last_signal"] = int(later)
        except Exception as e:                            # noqa: BLE001
            out["closest_why"] = f"读决策表失败（{type(e).__name__}: {e}）⇒ 不给触发距离"
    else:
        out["closest_why"] = "该引擎本轮未落决策表（dec_magic.parquet 不存在）⇒ 不给触发距离"

    bits = [f"本轮 {n_symbols} 只目标全 0（gross={out['gross']}）" if n_nonzero == 0
            else f"本轮 {n_symbols} 只目标里 {n_nonzero} 只非零（gross={out['gross']}）"]
    if out["signal_true_now"] is not None:
        bits.append(f"当前 bar 上 signal≠0 的标的 {out['signal_true_now']} 只")
    if out["last_signal_bar"]:
        bits.append(f"最近一次信号 {out['last_signal_bar']}（其后 {out['bars_since_last_signal']} 根 bar 无信号）")
    bits.append("触发距离：该策略未暴露" if out["closest"] is None else "触发距离：见 closest（策略 prio 列）")
    out["summary"] = " · ".join(bits)
    return out


def build_record(*, engine: str, strategy_arg: str, strategy_path: Path, res: dict[str, Any] | None,
                 rc: int, ms: int, stderr_tail: str, timeout: bool,
                 state_dir: Path) -> dict[str, Any]:
    """一轮的对外读数（Host 半与页面只读这个；字段名稳定）。"""
    res = res or {}
    targets = res.get("targets") if isinstance(res.get("targets"), dict) else {}
    triggered = [s for s, w in targets.items() if isinstance(w, (int, float)) and abs(w) > 1e-12]
    cur_bar = res.get("cur_bar") or {}
    rec: dict[str, Any] = {
        "schema": 1,
        "ts": _iso_local(),
        "ts_ms": int(time.time() * 1000),
        "engine": engine,
        "strategy": str(res.get("strategy") or Path(strategy_arg).stem),
        "strategy_arg": strategy_arg,
        "strategy_path": str(strategy_path),
        "interval": res.get("interval"),
        "bar": cur_bar.get("iso"),
        "bar_open_ms": cur_bar.get("open_ms"),
        "ok": res.get("ok") is True,
        # 🔴 2026-11-06（老板要求）：`ok` 不许只看子进程 rc —— 引擎内层 code 非空 = **没算**
        #    （BARS_UNAVAILABLE / SIZING_UNAVAILABLE / NO_TRADABLE_SYMBOLS …），
        #    必须与「算了但没信号」（code=None 且 targets 全 0）区分开，页面才能分开计数。
        "computed": bool(res.get("ok") is True and res.get("code") in (None, "")),
        "code": res.get("code"),
        "reason": res.get("reason"),
        "targets": targets,
        "triggered": len(triggered),
        "triggered_symbols": sorted(triggered, key=lambda s: -abs(targets[s]))[:20],
        "gross": res.get("gross"),
        "exec_on": res.get("exec_on"),
        "blocked": _blocked_from(res),
        "pos_diff": None,
        "pos_diff_why": "本机无 BINANCE_* key ⇒ 不读账户/持仓（监测只产出信号）",
        "account": "keyless" if (res.get("account_optional") or {}).get("enabled") else "unavailable",
        "bars": res.get("bars"),
        "cache_ok": (res.get("cache") or {}).get("ok"),
        "sources": res.get("sources"),
        "sizing": res.get("sizing"),
        "size_basis": res.get("size_basis"),
        "seconds_engine": res.get("seconds"),
        "rc": rc,
        "ms": ms,
        "timed_out": bool(timeout),
        "why": _why_block(res, state_dir=state_dir, strategy_path=strategy_path),
    }
    if stderr_tail:
        rec["stderr_tail"] = stderr_tail
    return rec


def run_round(*, engine: str, strategy_path: Path, state_dir: Path, engine_env: str,
              limit: int, timeout_s: int, seed_budget_s: float = 240.0,
              allow_seed: bool = True) -> dict[str, Any]:
    """跑**一轮**：先保证 bars 缓存够（不够就自动 seed），再子进程调引擎 dry 路径 -> 解析 -> record。

    缓存不足时**不跑引擎**（跑了也是 BARS_UNAVAILABLE 的无用功）：本轮记 code=SEEDING +
    seed 进度、computed=False；补满后下一轮自然转为正常计算。
    """
    seed_info = None
    if allow_seed and engine == 'magic':
        try:
            from live_crypto.intraday import load_spec      # noqa: PLC0415
            spec = load_spec(str(strategy_path))
            interval = str(spec.get('interval') or '5m')
            symbols = list(spec.get('symbols') or [])
            warmup_bars = int(spec.get('warmup_bars') or 0)
            seed_info = ensure_cache_ready(interval=interval, symbols=symbols, state_dir=state_dir,
                                           env=engine_env, time_limit_s=seed_budget_s,
                                           warmup_bars=warmup_bars)
        except Exception as e:                             # noqa: BLE001
            # 全池（crypto:ALL）不是"暂时补不上"，是**结构上没有可执行语义**：
            # 不能落进 SEEDING 的进度语义里（那会让仪表台永远显示"正在补历史"）。
            if getattr(e, 'code', None) == 'UNSUPPORTED_UNIVERSE':
                return _unsupported_record(engine=engine, strategy_path=strategy_path, reason=str(e),
                                           code=e.code)
            seed_info = {'needed': True, 'ok': False, 'error': f'{type(e).__name__}: {e}'[:300]}
        if seed_info is not None and seed_info.get('ok') is not True:
            code = 'SEEDING' if _seed_made_progress(seed_info) else 'SEED_FAILED'
            return _seeding_record(engine=engine, strategy_path=strategy_path, state_dir=state_dir,
                                   seed_info=seed_info, code=code)

    py = sys.executable
    if engine == 'magic':
        cmd = [py, '-m', 'live_crypto.magic', '--strategy', str(strategy_path),
               '--env', engine_env, '--limit', str(limit), '--dry-run', '--json']
    elif engine == 'intraday':
        cmd = [py, '-m', 'live_crypto.intraday', '--strategy', str(strategy_path),
               '--env', engine_env, '--state', str(state_dir), '--dry-run', '--no-reconcile', '--json']
    else:
        raise SystemExit(f'[monitor] 未知引擎：{engine}（只支持 magic | intraday）')

    t0 = time.time()
    timed_out = False
    try:
        proc = subprocess.run(cmd, cwd=str(APPS_DIR), env=child_env(state_dir),
                              capture_output=True, timeout=timeout_s)
        stdout = proc.stdout.decode('utf-8', 'replace')
        stderr = proc.stderr.decode('utf-8', 'replace')
        rc = proc.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        stdout = (e.stdout or b'').decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else str(e.stdout or '')
        stderr = (e.stderr or b'').decode('utf-8', 'replace') if isinstance(e.stderr, bytes) else str(e.stderr or '')
        rc = -9
    ms = int((time.time() - t0) * 1000)
    res = _parse_last_json(stdout)
    stderr_tail = "\n".join([ln for ln in stderr.strip().splitlines() if ln.strip()][-4:])[:600]
    rec = build_record(engine=engine, strategy_arg=str(strategy_path), strategy_path=strategy_path,
                       res=res, rc=rc, ms=ms, stderr_tail=stderr_tail, timeout=timed_out,
                       state_dir=state_dir)
    if seed_info is not None and seed_info.get('needed') is True:
        rec['seed'] = {k: seed_info.get(k) for k in
                       ('needed', 'ok', 'interval', 'need_bars', 'min_before', 'min_after',
                        'n_short_before', 'n_short_after', 'pages', 'bars', 'seconds', 'partial')}
    return rec


def _seed_made_progress(seed_info: dict[str, Any]) -> bool:
    """补历史到底有没有**产生数据**？—— 决定报告 SEEDING（可续）还是 SEED_FAILED（结构性失败）。

    2026-11-12 事故：`ALL` 这种不存在的标的一页都没拉到（pages=0 / bars=0 / min_after=0），
    旧代码照样报 SEEDING，仪表台连跑 60 轮"正在补历史"，把 BAD_SYMBOL 藏成了"等一会儿就好"。
    """
    return bool(int(seed_info.get('pages') or 0) > 0
                or int(seed_info.get('bars') or 0) > 0
                or int(seed_info.get('min_after') or 0) > 0)


def _seeding_record(*, engine: str, strategy_path: Path, state_dir: Path,
                    seed_info: dict[str, Any], code: str | None = None) -> dict[str, Any]:
    """缓存没补齐的那一轮：`SEEDING`（有进展，下一轮续）或 `SEED_FAILED`（一页没补上）。

    🔴 两者**必须分开**：SEEDING = "正在补，等下一轮"；SEED_FAILED = "补不动了，要人看"。
    旧实现只有 SEEDING ⇒ BAD_SYMBOL 这类结构性错误被伪装成进度（老板看到 60 轮自动补历史）。
    `code=None` 时按 `_seed_made_progress()` 自判（直接调用也安全；`run_round` 显式传同一结论）。
    """
    code = code or ('SEEDING' if _seed_made_progress(seed_info) else 'SEED_FAILED')
    errs = seed_info.get('errors') or {}
    prefix = ('bars 缓存补历史失败：' if code != 'SEEDING'
              else 'bars 缓存不足，正在自动补历史：')
    reason = (prefix +
              f"需要 {seed_info.get('need_bars')} 根/只，"
              f"补前最小 {seed_info.get('min_before')} 根（{seed_info.get('n_short_before')} 只不足）→ "
              f"补后最小 {seed_info.get('min_after')} 根（{seed_info.get('n_short_after')} 只不足）")
    if code != 'SEEDING' and not errs and seed_info.get('error'):
        reason += f"；原因 {str(seed_info.get('error'))[:160]}"
    if errs:
        first = list(errs.items())[0]
        reason += f'；首个错误 {first[0]}: {str(first[1])[:120]}'
    tail = ('补历史失败（不是暂无信号）⇒ 不产出假信号' if code != 'SEEDING'
            else '补历史期间不算目标（没有可信窗口 ⇒ 不产出假信号）')
    return {
        'schema': 1,
        'ts': _iso_local(),
        'ts_ms': int(time.time() * 1000),
        'engine': engine,
        'strategy': strategy_path.stem,
        'strategy_arg': str(strategy_path),
        'strategy_path': str(strategy_path),
        'interval': seed_info.get('interval'),
        'bar': None,
        'ok': False,
        'computed': False,
        'code': code,
        'reason': reason[:400],
        'targets': {},
        'triggered': 0,
        'triggered_symbols': [],
        'gross': None,
        'exec_on': False,
        'blocked': [{'code': code, 'why': reason[:300], 'symbols': []}],
        'pos_diff': None,
        'pos_diff_why': tail,
        'account': 'keyless',
        'bars': None,
        'cache_ok': False,
        'sources': None,
        'sizing': None,
        'size_basis': None,
        'seconds_engine': None,
        'rc': 0,
        'ms': int(float(seed_info.get('seconds') or 0) * 1000),
        'timed_out': False,
        # `errors` 最多留 20 条：宽标的池（>500 只）整体失败时，逐轮把几百条错误
        # 抄进 monitor.jsonl 会把日志撑爆；原文仍在 `error`/首条里，且 `errors_total`
        # 如实给总数（不静默截断成"只有 20 个错"）。
        'seed': {k: seed_info.get(k) for k in
                 ('needed', 'ok', 'interval', 'need_bars', 'min_before', 'min_after',
                  'n_short_before', 'n_short_after', 'pages', 'bars', 'seconds', 'partial',
                  'drop', 'error')}
                | {'errors': dict(list(errs.items())[:20]), 'errors_total': len(errs)},
        'why': {'summary': f'本轮未计算（{code}）：' + reason[:200],
                'closest': None, 'closest_why': tail},
    }


def _unsupported_record(*, engine: str, strategy_path: Path, reason: str,
                        code: str = 'UNSUPPORTED_UNIVERSE') -> dict[str, Any]:
    """策略声明的全池在实盘没有可执行语义 —— **显式红灯**，不是"正在补历史"。

    与 `_seeding_record` 的区别：没有 `seed` 字段（根本没开始补），reason 带策略原话（含 `ALL`），
    `blocked` 用同一个 code。仪表台据此显示"不支持"，而不是无限转圈的 SEEDING。
    """
    tail = '策略声明的全池在实盘没有可执行语义 ⇒ 不产出假信号'
    return {
        'schema': 1,
        'ts': _iso_local(),
        'ts_ms': int(time.time() * 1000),
        'engine': engine,
        'strategy': strategy_path.stem,
        'strategy_arg': str(strategy_path),
        'strategy_path': str(strategy_path),
        'interval': None,
        'bar': None,
        'ok': False,
        'computed': False,
        'code': code,
        'reason': str(reason)[:600],
        'targets': {},
        'triggered': 0,
        'triggered_symbols': [],
        'gross': None,
        'exec_on': False,
        'blocked': [{'code': code, 'why': str(reason)[:300], 'symbols': []}],
        'pos_diff': None,
        'pos_diff_why': tail,
        'account': 'keyless',
        'bars': None,
        'cache_ok': False,
        'sources': None,
        'sizing': None,
        'size_basis': None,
        'seconds_engine': None,
        'rc': 0,
        'ms': 0,
        'timed_out': False,
        'why': {'summary': f'本轮未计算（{code}）：' + str(reason)[:200],
                'closest': None, 'closest_why': '全池未支持，不计算目标'},
    }


def append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    """追加一行（原子性：单行小写入，追加模式足够；失败不吞）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                k32.GetExitCodeProcess(h, ctypes.byref(code))
                return code.value == 259
            finally:
                k32.CloseHandle(h)
        except Exception:                                  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock(lock: Path) -> None:
    """单例锁：同一隔离根同时只允许一个监测会话（陈旧锁自动接管）。"""
    cur = read_json(lock) or {}
    pid = int(cur.get("pid") or 0)
    if pid and pid != os.getpid() and _pid_alive(pid):
        raise SystemExit(f"[monitor] 已有监测会话在跑（pid={pid}，锁 {lock}）——先停它再起新的")
    write_json_atomic(lock, {"pid": os.getpid(), "started_at": _iso_local()})


def release_lock(lock: Path) -> None:
    try:
        cur = read_json(lock) or {}
        if int(cur.get("pid") or 0) == os.getpid():
            lock.unlink(missing_ok=True)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.monitor",
                                 description="本机隔离的加密信号监测会话（只产出信号，不下单/不读账户）")
    ap.add_argument("--strategy", required=True, help="策略文件路径，或 examples/crypto 下的策略名（如 crypto_magic_r4）")
    ap.add_argument("--engine", default="magic", choices=["magic", "intraday"])
    ap.add_argument("--interval", type=int, default=300, help="每轮间隔秒（默认 300 = 5 分钟）")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出")
    ap.add_argument("--json", action="store_true", help="输出 JSON（--once 时是 envelope；循环时是 NDJSON）")
    ap.add_argument("--env", default="testnet", choices=["testnet", "live"], help="引擎的「执行场所」env（本监测恒 dry）")
    ap.add_argument("--limit", type=int, default=1500, help="每只标的每轮拉多少根 K 线（币安上限 1500）")
    ap.add_argument("--root", default=str(ROOT_DEFAULT / "crypto"), help="隔离根（默认 _state\\console_monitor\\crypto）")
    ap.add_argument("--timeout", type=int, default=ROUND_TIMEOUT_S, help="单轮子进程硬超时秒")
    ap.add_argument("--seed-budget", type=float, default=240.0,
                    help="每轮给「自动补历史」的墙钟预算秒（缺省 240；--once 手动补历史时给大一点，如 1800）")
    ap.add_argument("--no-seed", action="store_true", help="关掉自动补历史（只跑引擎，缓存不足就照实报 BARS_UNAVAILABLE）")
    a = ap.parse_args(argv)

    root = Path(a.root)
    paths = isolated_paths(root)
    paths["state"].mkdir(parents=True, exist_ok=True)
    strategy_path = resolve_strategy(a.strategy)

    def one_round() -> dict[str, Any]:
        rec = run_round(engine=a.engine, strategy_path=strategy_path, state_dir=paths["state"],
                        engine_env=a.env, limit=a.limit, timeout_s=a.timeout,
                        seed_budget_s=a.seed_budget, allow_seed=not a.no_seed)
        append_jsonl(paths["jsonl"], rec)
        status = read_json(paths["status"]) or {}
        status.update({
            "schema": 1, "running": not a.once, "pid": os.getpid(),
            "strategy": rec["strategy"], "strategy_path": rec["strategy_path"],
            "engine": a.engine, "interval": a.interval, "root": str(root),
            "state_dir": str(paths["state"]),
            "last_round": {k: rec.get(k) for k in
                           ("ts", "bar", "ok", "code", "triggered", "rc", "ms", "gross", "cache_ok")},
            "rounds": int((status.get("rounds") or 0)) + 1,
        })
        write_json_atomic(paths["status"], status)
        return rec

    if a.once:
        acquire_lock(paths["lock"])
        try:
            rec = one_round()
        finally:
            status = read_json(paths["status"]) or {}
            status["running"] = False
            write_json_atomic(paths["status"], status)
            release_lock(paths["lock"])
        if a.json:
            print(json.dumps({"schema": 1, "ok": rec["ok"], "record": rec}, ensure_ascii=False, default=str))
        else:
            print(f"=== {rec['strategy']} · {rec['engine']} · bar {rec['bar']} · "
                  f"{'OK' if rec['ok'] else 'FAIL ' + str(rec['code'])} · 目标 {len(rec['targets'])} 只"
                  f"（触发 {rec['triggered']}） · {rec['ms']}ms ===")
        return 0 if rec["ok"] else 1

    acquire_lock(paths["lock"])
    write_json_atomic(paths["status"], {
        "schema": 1, "running": True, "pid": os.getpid(), "started_at": _iso_local(),
        "strategy": strategy_path.stem, "strategy_path": str(strategy_path),
        "engine": a.engine, "interval": a.interval, "root": str(root),
        "state_dir": str(paths["state"]), "rounds": 0, "last_round": None,
    })
    stop = {"flag": False}

    def _sig(_signum, _frame):
        stop["flag"] = True

    try:
        import signal
        signal.signal(signal.SIGINT, _sig)
        signal.signal(signal.SIGTERM, _sig)
    except (ValueError, AttributeError):                   # 非主线程/不支持
        pass

    print(f"[monitor] 启动：{strategy_path.stem} · {a.engine} · 每 {a.interval}s · 隔离根 {root}", flush=True)
    try:
        while not stop["flag"]:
            t0 = time.time()
            rec = one_round()
            if a.json:
                print(json.dumps(rec, ensure_ascii=False, default=str), flush=True)
            else:
                print(f"[{rec['ts']}] bar={rec['bar']} ok={rec['ok']} 目标={len(rec['targets'])}"
                      f" 触发={rec['triggered']} rc={rec['rc']} {rec['ms']}ms", flush=True)
            spent = time.time() - t0
            deadline = time.time() + max(0.0, a.interval - spent)
            while not stop["flag"]:
                remain = deadline - time.time()
                if remain <= 0:
                    break
                time.sleep(min(0.5, remain))
    finally:
        status = read_json(paths["status"]) or {}
        status.update({"running": False, "stopped_at": _iso_local()})
        write_json_atomic(paths["status"], status)
        release_lock(paths["lock"])
        print("[monitor] 已停止", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
