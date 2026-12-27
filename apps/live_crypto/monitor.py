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
from datetime import datetime, timedelta, timezone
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
#: 加密策略库根（仅用于提示文案；解析走 strategy.layout.find，2026-11-22 起按家族分目录）
STRATEGY_DIR = APPS_DIR / "strategy" / "examples" / "crypto"
#: 每轮子进程硬超时（秒）；4h 策略冷启动 seed 会久一点，给足
ROUND_TIMEOUT_S = 300


def _iso_local(ms: int | None = None) -> str:
    """本地时区 ISO（人读）。"""
    ts = time.time() if ms is None else ms / 1000.0
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S%z")


def resolve_strategy(arg: str) -> Path:
    """把 `--strategy` 解析成策略文件路径：原样路径 → 策略名。

    名字解析走**策略库布局的单一真相** `strategy.layout.find`（2026-11-22 起策略库按
    `examples/crypto/<家族>/<name>.py` 组织，正式版在家族根、迭代版在 `versions/`）——
    别再拼 `examples/crypto/<name>.py` 那种扁平路径，重构后必然找不到。
    """
    p = Path(arg)
    if p.is_file():
        return p.resolve()
    from strategy.errors import BadArgs
    from strategy.layout import find

    try:
        return Path(find(arg, domain="crypto"))
    except BadArgs as e:  # 不存在 / 重名 —— 统一转 SystemExit（CLI 语义）
        raise SystemExit(f"[monitor] {e}") from e


def isolated_paths(root: Path) -> dict[str, Path]:
    """隔离根的目录布局（唯一来源；Host 半也按这个布局读）。"""
    state = root / "state"
    return {
        "root": root,
        "state": state,
        "jsonl": root / "monitor.jsonl",
        "prev": root / "monitor_prev.json",
        "archive": root / "archive",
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
        # DEF-20261116-03：frac 口径「只在开仓行给 frac」会在持仓超过新鲜度闸后
        # 被 apply_freshness 置 0（闸本身 fail-closed 不放宽）；这里把口径写进 why，
        # 避免被误读成「weight 目标过期」。
        _frac_note = ("；frac 口径：仅开仓行给 frac 会在持仓超新鲜度闸后被置 0"
                      if str(expired.get("sizing") or "") == "frac_x_lev" else "")
        out.append({"code": "STALE_TARGET",
                    "why": (f"权重过期（最大 {expired.get('max_weight_age_s')}s）"
                            f"⇒ 不平不建{_frac_note}"),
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
    import pyarrow.parquet as pq                           # noqa: PLC0415
    # 🔴 内存红线（2026-11-24）：原实现 `pd.read_parquet(path)` 把**整表**读进来再筛掉要删的
    #    标的（bars_cache 是全历史多标的表，实测 15m 缓存 60.7MB / 218.9 万行）。改成把筛选
    #    下推给 pyarrow 行级 filter：被删标的的行从不进内存 ⇒ 峰值与"留下的行数"成正比。
    #    实测（`工作区/_devmem_20261124/_parity_drop_symbols.py`，删 3 只、源 60.7MB/218.9 万行）：
    #    结果表逐值相同，峰值 RSS 607MB → 553MB；删得越多省得越多（本函数正是删大面积空洞标的）。
    #    ⚠️ `not in` 对 NULL ts_code 的行为与 `~isin` 不同（NULL 行被滤掉）：这种行本来就是垃圾，
    #    滤掉后该标的变成"无记录" ⇒ 下一轮 seed 整段重拉，自愈；实测现役缓存 NULL ts_code = 0 行。
    n_in = int(pq.ParquetFile(str(path)).metadata.num_rows)   # 只读页脚，不读数据
    keep = pq.read_table(
        str(path), filters=[("ts_code", "not in", [str(s) for s in syms])]).to_pandas()
    keep = keep[~keep["ts_code"].isin(syms)]               # 双保险：filter 已删，这里幂等兜底
    dropped_rows = n_in - len(keep)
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


def _exhaustion_marks(*, short_after_all: list[str], short_kinds: dict[str, str],
                      counts_before: dict[str, int], counts_after: dict[str, int],
                      pages: int, seed_exhausted: list[str] | None = None) -> list[str]:
    """本轮可以打「源侧穷尽」标记的标的（**纯函数**，判据 ③ 的两条负例都钉在这里）。

    三个条件缺一不可：
      ① `pages > 0`：本轮 seed **真的跑过**（没跑过的标的不许先跳过再验）；
      ② 形态 = `LATE_UNCONFIRMED`（首根偏晚，但还没有源侧证据）；
      ③ 该标的**缓存行数没增加** —— 源若给了数据，merge 必然让它变长。

    ⇒ "被砍掉前半段、其实补得回来"的标的会因 ③ 不成立而**不被标记**（照常判红），
      这正是"跳过只认物理不可达，不认暂时没补上"的落地。
    """
    out: list[str] = [str(s) for s in (seed_exhausted or [])]
    if int(pages or 0) <= 0:
        return sorted(set(out))
    for s in short_after_all:
        if short_kinds.get(s) != "LATE_UNCONFIRMED":
            continue
        if int(counts_after.get(s, 0)) <= int(counts_before.get(s, 0)):
            out.append(str(s))
    return sorted(set(out))


def _short_kind(path: Path, interval: str, need: dict[str, Any],
                syms: list[str], *, now_ms: int | None = None,
                exhausted: Sequence[str] | None = None) -> dict[str, str]:
    """把"根数不足"拆成形态（**实现已下沉到 `bars_cache.classify_short`，此处只做委托**）。

    | 形态 | 判据 | 处置 |
    |:--|:--|:--|
    | `EMPTY` | 缓存里没有该标的 | 正常 seed（冷启动） |
    | `HOLE` | 首根 ≤ 要求起点 + 1 根容差，但根数不够 | **drop 后整段重拉** |
    | `RANGE_TOO_SHORT` | 首根晚 **且** 源侧已证明没这段（`bars_exhausted.json` 有标记） | **跳过**：不删、不重拉、不挡整轮 |
    | `LATE_UNCONFIRMED` | 首根晚但**没有源侧证据**（可能只是缓存被截断） | **不跳过**，照常判红 |

    2026-12-07：加 `LATE_UNCONFIRMED` 这一档，是因为静态缓存上"上架太晚"与"被砍掉前 1200 根"
    长得一样；只按首根判会把可补齐的标的也跳过 = 用跳过掩盖真缺数据。
    """
    from live_crypto import bars_cache                           # noqa: PLC0415

    res = bars_cache.classify_short(path, syms, need=need, interval=interval,
                                    now_ms=now_ms, exhausted=exhausted)
    return dict(res["kinds"])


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
    rows_before = int(sum(counts_before.values()))
    _now_ms = int(time.time() * 1000)
    _marks = bars_cache.load_exhausted(state_dir)
    st_before = (bars_cache.stats(path, interval=interval, need=need, symbols=symbols,
                                  exhausted=set(_marks))
                 if path.exists()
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
    short_kinds = _short_kind(path, interval, need, short, now_ms=_now_ms,
                              exhausted=set(_marks))
    # 2026-12-27：`EXHAUSTED_CONTINUOUS` = 源侧穷尽且自首根起连续的晚上架标的（如 RAVEUSDT）
    # ⇒ 照常进策略窗口、不算"没补满"（碗归 stats 的 exhausted 验收）。
    _exh_cont = [s for s in short if short_kinds.get(s) == "EXHAUSTED_CONTINUOUS"]
    _short_unfilled = [s for s in short if s not in set(_exh_cont)]
    if st_before.get("ok") is True and not _short_unfilled:
        return {"needed": False, "ok": True, "interval": interval, "need_bars": int(need["min_bars"]),
                "path": str(path), "n_symbols": len(counts_before), "n_requested": len(requested),
                "n_tradable": len(symbols), "n_dropped": len(dropped),
                "dropped_symbols": dropped[:20], "tradable_filter_error": filter_error,
                "n_short_before": 0, "n_short_after": 0,
                "n_exhausted_continuous": len(_exh_cont),
                "exhausted_continuous": _exh_cont[:20],
                "min_before": _min_count(counts_before, symbols),
                "min_after": _min_count(counts_before, symbols),
                "before": st_before, "after": st_before}
    # 空缓存 + 请求标的非空时 short 会是全部标的；此时没有可删的行，别让 `_drop_symbols`
    # 去 read 一个不存在的 parquet（修复 ② 之前 short 恒空，这条路踩不到）。
    # 🔴 2026-12-07：**先分形态再决定删不删** —— 旧实现无条件删掉全部 short，
    #    对"上架太晚/停更"的标的等于「删了又原样拉回」（实测 6409 行删、6409 行补，
    #    净变化 0，六轮不动）。现在只有 `HOLE`（跨度够、中间有洞）才删；
    #    `RANGE_TOO_SHORT` 一律不删、也不再对它发请求（省 6 页/轮），直接判 SEED_FAILED。
    range_short = [s for s in short if short_kinds.get(s) == "RANGE_TOO_SHORT"]
    _permanent = set(range_short) | set(_exh_cont)
    droppable = [s for s in short if s not in _permanent]
    drop = (_drop_symbols(path, droppable) if (path.exists() and droppable)
            else {"dropped": 0, "rows": 0})
    drop["skipped_range_too_short"] = range_short[:20]
    seed_syms = [s for s in symbols if s not in _permanent]
    # 🔴 取数源必须是**行情源**（`magic.bars_env()`，缺省 live=主网），**不是执行 env**（testnet）。
    #    2026-11-09 实测事故：把执行 env 当 source 传给 seed ⇒ 缓存被标成 `testnet`，
    #    而引擎 merge 时按 `source=bars_env()="live"` 判**异源** ⇒ 老行整份丢弃
    #    ⇒ 补了 72.96 万根后引擎只看到最新 1499 根，照旧 `BARS_UNAVAILABLE`（看起来"白补了"）。
    from live_crypto.magic import bars_env as _bars_env     # noqa: PLC0415
    bars_src = _bars_env()
    client = UmClient(env=bars_src, api_key="", api_secret="", recv_window_ms=60_000,
                      budget_s=float(max(600.0, time_limit_s)), bucket=make_bucket())
    seed_res = bars_cache.seed(client, seed_syms, path=path, interval=interval,
                              time_limit_s=float(time_limit_s), progress=progress,
                              need=need, source=bars_src)
    counts_after = _cache_counts(path, interval)
    rows_after = int(sum(counts_after.values()))
    # 🔴 2026-12-07（跳过粒度）：**就绪判定的分母 = 参与标的**，扣掉 `RANGE_TOO_SHORT`
    #    （交易所/库里就没有那 400 天 ⇒ 永远补不出来）。分母内仍必须 ≥2400，
    #    否则照样 `SEED_FAILED` —— 跳过只认"物理不可达"，不认"这轮还没补完"。
    _participating = [s for s in symbols if s not in set(range_short)]
    st_after = bars_cache.stats(path, interval=interval, need=need, symbols=_participating,
                               exhausted=set(_marks) | set(_exh_cont))
    short_after_all = _short_symbols(path, interval, need, symbols)
    # 🔴 源侧穷尽标记（2026-12-07）：seed 本轮证明"这段源侧没有"的标的记下来，
    #    下一轮起才允许跳过（当轮仍照实判红 —— 跳过必须有源侧证据，不许先跳过再验）。
    #    证据 = ① seed 内部报的 `exhausted`（逐符号一页都没拉回）；
    #           ② 或者：本轮 seed 真的跑过（pages>0）、该标的首根偏晚、且**缓存行数没增加**
    #              （源给了数据的话 merge 必然让它变长）。
    #    ⚠️ 二者都要求"跑过一轮" ⇒ 被砍掉前半段的标的不会因为"首根晚"被误判成不可达。
    _new_exh = _exhaustion_marks(
        short_after_all=short_after_all, short_kinds=short_kinds,
        counts_before=counts_before, counts_after=counts_after,
        pages=int(seed_res.get("pages") or 0),
        seed_exhausted=list(seed_res.get("exhausted") or []))
    if _new_exh:
        for _s in _new_exh:
            _marks[_s] = {"checked_ms": _now_ms}
    # 只在"仍然短"的标的上保留标记：补上来了就摘除 ⇒ 不会永久跳过
    _marks = {k: v for k, v in _marks.items() if k in set(short_after_all)}
    bars_cache.save_exhausted(state_dir, _marks)
    short_after = [s for s in short_after_all if s not in _permanent]
    return {
        "needed": True,
        # 🔴 stats.ok 只看"缓存里**已有**的标的"；请求里缺失的标的不在它视野内
        #    ⇒ 必须再叠加 `short_after`，否则又会把"缺一只"报成 ok（修复 ② 的核心）。
        #    2026-12-07：`short_after` 已按**参与标的**算（跳过的不再挡整轮）。
        "ok": bool(st_after.get("ok")) and not short_after,
        "n_participating": len(_participating),
        "n_skipped_range_too_short": len(range_short),
        "skipped_symbols": range_short[:20],
        "n_exhausted_continuous": len(_exh_cont),
        "exhausted_continuous": _exh_cont[:20],
        "skipped_why": ("首根晚于所需窗口起点（上架太晚 / 合约历史被重置）⇒ "
                        "交易所与库内都没有那段，补不出来；本轮不参与选股"),
        "min_after_all": _min_count(counts_after, symbols),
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
        "min_after": _min_count(counts_after, _participating),
        # 🔴 净增量读数（2026-12-07）：`_seed_made_progress` 只认这两个差值 ——
        #    `pages/bars` 会把"删了又补回同一批"误判成进展（空转事故的根因）。
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_added": int(rows_after - rows_before),
        "short_kinds": {k: v for k, v in short_kinds.items() if v != "EMPTY"},
        "range_too_short": range_short[:20],
        "n_range_too_short": len(range_short),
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
        try:
            from .intraday import load_spec               # noqa: PLC0415
        except ImportError:                                # pragma: no cover
            from live_crypto.intraday import load_spec     # noqa: PLC0415
        spec = load_spec(str(strategy_path))
        params = spec.get("params") or {}
        return params if isinstance(params, dict) else {}
    except Exception:                                     # noqa: BLE001
        return {}


def _why_block(res: dict[str, Any], *, state_dir: Path, strategy_path: Path,
               params: dict[str, Any] | None = None) -> dict[str, Any]:
    """**「为什么这轮没触发」** —— 只用引擎已有的中间量/策略参数，拿不到就明说（老板 2026-11-06 要求）。

    允许的三类来源：
      ① 引擎输出：`targets` / `gross` / `targets_absent` / `symbols_dropped`；
      ② 引擎落盘的决策表（`<state>/magic_work/dec_magic.parquet`）：当前 bar 的 `signal` / `prio` / 尺寸列
         （`weight`，没有则回退 `frac` —— **按真实 schema 选**，见下方 2026-11-17 注释）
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
        "params": params if isinstance(params, dict) else _load_params(strategy_path),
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
            import pyarrow.parquet as pq                   # noqa: PLC0415

            # 🔴 2026-11-17 修复（老板仪表台「为什么没触发」里显示"读决策表失败"）：
            #   尺寸列**不恒为 `weight`** —— frac 口径的策略（现役 magic 策略即是）只落
            #   `qty / frac / leverage`，这里原来硬写 `columns=[..., "weight", ...]`，
            #   pyarrow 直接抛 `ArrowInvalid: No match for FieldRef.Name(weight)`，
            #   于是整块诊断永久失效。改成**按真实 schema 选列**，并把"用的是哪一列"原样写进
            #   basis —— `frac`（单只资金占比）与 `weight`（目标权重）不是一个概念，不许混着叫。
            have = set(pq.read_schema(str(dec)).names)
            size_col = "weight" if "weight" in have else ("frac" if "frac" in have else None)
            need = [c for c in ("ts_code", "time", "signal", "prio", size_col) if c and c in have]
            df = pd.read_parquet(dec, columns=need) if size_col is not None else None
            out["size_col"] = size_col
            if df is None:
                out["closest_why"] = (
                    "决策表里既没有 weight 也没有 frac 列（实有列："
                    + ", ".join(sorted(have)) + "）⇒ 不给触发距离")
            elif len(df):
                cur_time = df["time"].max()
                cur = df[df["time"] == cur_time]
                out["signal_true_now"] = int((cur["signal"] != 0).sum())
                has_prio = "prio" in cur.columns
                prio_uniq = int(cur["prio"].nunique(dropna=True)) if has_prio else 0
                if has_prio and prio_uniq > 1:
                    top = cur.reindex(cur["prio"].abs().sort_values(ascending=False).index).head(5)
                    out["closest"] = [
                        {"symbol": str(r.ts_code), "prio": float(r.prio),
                         "size": float(getattr(r, size_col)), "size_col": size_col,
                         "signal": int(r.signal)}
                        for r in top.itertuples()
                    ]
                    out["basis"] = ("prio = 策略 decisions 里**策略自己算的**优先级列（越大越靠前）；"
                                    "**不是**「距阈值的差」。尺寸列取 decisions 的 `" + str(size_col) + "`"
                                    + ("（frac 口径：frac×leverage 才是目标权重，这里不代替换算）"
                                       if size_col == "frac" else ""))
                else:
                    out["closest_why"] = (
                        f"该策略未暴露触发距离：触发条件写在策略 SQL 内部（引擎只拿到 decisions 列），"
                        f"且当前 bar 的 prio 列无区分度（{prio_uniq} 个取值）⇒ 按老板口径不编造"
                        if has_prio else
                        "该策略未暴露触发距离：decisions 里没有 prio 列 ⇒ 按老板口径不编造")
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


# ───────────────────── 本轮操作单：怎么买 / 怎么卖（老板 2026-11-17 要求） ─────────────────────
#
# 老板原话（2026-11-17 15:15）：
#   「我觉得目前我们的策略实盘信号监测功能，在显示最近信号的时候，应该同步显示该怎么买入以及该怎么卖出。」
#
# 🔴 口径（真实交易口径，见 docs\交易口径统一.md；**不许拿内部字段名糊老板**）：
#   * `target_w` = 目标敞口（带符号，占净值比例；引擎的 `frac×leverage` 已经算完）；
#   * **方向按交易所真实下单方向分组**：`buy` = 需要 BUY 单（开多 / 加多 / 减空 / 平空），
#     `sell` = 需要 SELL 单（开空 / 加空 / 减多 / 平多）——
#     做空的开仓在交易所就是**卖出**，所以"怎么卖"必须先说是哪一类 SELL；
#   * 名义 = 本金 × |敞口|；数量 = 名义 ÷ 参考价；保证金 = 名义 ÷ 交易所杠杆；
#   * 参考价 = **bars 缓存最后一根已收盘 bar 的 close**（引擎输出里没有价），时间戳一并给出；
#   * 交易所杠杆来自策略 decisions 的 `leverage` 列 —— **拿不到就写 null，不猜**；
#   * 本机无账户（keyless）：平仓/减仓的数量是"**按上轮目标**反推"的估算，必须标 `est_from_prev`；
#   * `stop_px` 来自引擎 `stops`（策略给的止损价，执行层挂 STOP_MARKET），没有就 null。
#
# ⚠️ 这是**建议**，不是下单：监测会话恒 dry（`ADATA_CRYPTO_EXEC=off`），不会碰账户。

_EPS_W = 1e-9
#: 折算本金（USDT）默认值；页面可改，记录里只存"每 1 份本金"的原始量（价/敞口/杠杆）
NOTIONAL_BASE_DEFAULT = 1000.0

#: 🔴 操作单的「杠杆 / 保证金」口径（2026-12-06，Leader 2026-12-06 令修）：
#:   旧实现 `margin_usdt = 名义 ÷ 策略 decisions 的 leverage 列`（r5e = 5x/3x），
#:   而执行层 `executor.execute` 是 `want_lev = int(limits.max_leverage)`（缺省 **2**）
#:   → `client.set_leverage(sym, want_lev)`（`executor.py:490-499`），
#:   风控看到的也是这个值（`:592`）⇒ 同一笔 309.24 名义：展示 **61.85**、真实 **154.62**（差 2.5×）。
#:   现在统一按**执行口径**：`leverage` = 执行杠杆、`margin_usdt` = 名义 ÷ 执行杠杆；
#:   策略那一列留在 `leverage_strategy`（只作对照，不参与折算）。
#:   读不到执行杠杆 ⇒ `margin_usdt=None` + `margin_basis="unknown"`（**不凭空给数**）。
MARGIN_BASIS_EXEC = "exec_leverage"
MARGIN_BASIS_UNKNOWN = "unknown"
#: 这批单**不会发给交易所**时给读单人看的原话（行内 `exec_basis` + `summary` 都会带）
EXEC_BASIS_SIGNAL = "signal 模式：仅信号，不产生订单"


def _exec_leverage() -> tuple[float | None, str | None]:
    """执行层**实际会下发的交易所杠杆**（与 `executor.execute` 同源）。

    `executor.py:490-499`：`want_lev = int(limits.max_leverage)` → 逐标的 `set_leverage`。
    这里用**只读**的 `RiskLimits.from_env()`（同一份 env/profile 解析；不做 testnet 守卫 ——
    监测只读、不下单），拿到的就是执行层会用的上限。
    读不到 / 非法 ⇒ `(None, 原因)`：**不许拿策略列顶替**、也不许编一个数。
    """
    try:
        from . import risk as _risk                        # noqa: PLC0415
        lim = _risk.RiskLimits.from_env()
        lev = float(getattr(lim, "max_leverage", 0) or 0)
        if lev <= 0:
            return None, f"RiskLimits.max_leverage 非法（{lev!r}）"
        return lev, None
    except Exception as e:                                 # noqa: BLE001
        return None, f"读不到 RiskLimits：{type(e).__name__}: {e}"

_INTENT_ZH = {
    ("open", 1): "开多",
    ("open", -1): "开空",
    ("add", 1): "加多",
    ("add", -1): "加空",
    ("reduce", 1): "减多",
    ("reduce", -1): "减空",
    ("close", 1): "平多",
    ("close", -1): "平空",
    ("flip", 1): "反手做多",
    ("flip", -1): "反手做空",
    ("hold", 1): "持有中",
    ("hold", -1): "持有中",
}


def _intent(w: float, prev: float) -> str:
    """(本轮目标敞口, 上轮目标敞口) → 意图。纯函数，`hold` 表示"不需要动"。

    口径：只看**目标敞口**的变化（监测没有账户，不知道真实持仓；上轮目标是最接近的参照）。
    """
    cur_nz = abs(w) > _EPS_W
    prev_nz = abs(prev) > _EPS_W
    if not cur_nz and not prev_nz:
        return "hold"
    if cur_nz and not prev_nz:
        return "open"
    if not cur_nz:
        return "close"
    if (w > 0) != (prev > 0):
        return "flip"
    if abs(w) > abs(prev) + _EPS_W:
        return "add"
    if abs(w) < abs(prev) - _EPS_W:
        return "reduce"
    return "hold"


def _order_side(intent: str, sign: int) -> str:
    """真实下单方向：做多的开/加/反手 = BUY；平/减 = SELL。做空相反。"""
    if intent in ("open", "add", "flip"):
        return "BUY" if sign > 0 else "SELL"
    return "SELL" if sign > 0 else "BUY"


def _dec_last_rows(state_dir: Path | None) -> tuple[dict[str, dict[str, Any]], str | None]:
    """decisions 表**最新 bar** 的逐标的行（只取显示要用的列）→ `({sym: row}, 拿不到的原因)`。

    与 `_why_block` 同一条纪律（2026-11-17）：**按真实 schema 选列**，缺列就明说，不硬写列名。
    """
    if state_dir is None:
        return {}, "未提供 state 目录"
    dec = Path(state_dir) / "magic_work" / "dec_magic.parquet"
    if not dec.exists():
        return {}, f"本轮未落决策表（{dec.name} 不存在）"
    try:
        import pandas as pd                                # noqa: PLC0415
        import pyarrow.parquet as pq                       # noqa: PLC0415

        have = set(pq.read_schema(str(dec)).names)
        need = [c for c in ("ts_code", "time", "signal", "frac", "weight", "leverage", "action", "note")
                if c in have]
        if "ts_code" not in have or "time" not in have:
            return {}, f"决策表缺 ts_code/time 列（实有列：{', '.join(sorted(have))}）"
        df = pd.read_parquet(dec, columns=need)
        if not len(df):
            return {}, "决策表为空"
        df = df[df["time"] == df["time"].max()]
        rows: dict[str, dict[str, Any]] = {}
        for r in df.itertuples():
            lev = getattr(r, "leverage", None)
            rows[str(r.ts_code)] = {
                "signal": None if getattr(r, "signal", None) is None else int(r.signal),
                "frac": None if getattr(r, "frac", None) is None else float(r.frac),
                "weight": None if getattr(r, "weight", None) is None else float(r.weight),
                "leverage": None if lev is None else float(lev),
                "action": None if getattr(r, "action", None) is None else str(r.action),
                "note": None if getattr(r, "note", None) is None else str(r.note),
            }
        return rows, None
    except Exception as e:                                 # noqa: BLE001
        return {}, f"读决策表失败（{type(e).__name__}: {e}）"


def _cache_prices(state_dir: Path | None, interval: str | None
                  ) -> tuple[dict[str, float], dict[str, str], str | None]:
    """bars 缓存里**每只标的最后一根已收盘 bar 的 close** → `({sym: px}, {sym: iso}, 拿不到的原因)`。

    只用来给操作单算"数量/名义"，不参与策略计算（策略自己走 `read_window` 的 fail-closed 路径）。
    """
    if state_dir is None:
        return {}, {}, "未提供 state 目录"
    try:
        # 两种导入布局都要能用：`python -m live_crypto.monitor`（生产）与
        # `apps.live_crypto.monitor`（测试/门禁）。相对导入在两种情况下都成立。
        try:
            from . import bars_cache as bc                 # noqa: PLC0415
        except ImportError:                                # pragma: no cover
            from live_crypto import bars_cache as bc       # noqa: PLC0415

        p = bc.cache_path(state_dir, str(interval or "5m"))
        if not p.exists():
            return {}, {}, f"bars 缓存不存在（{p.name}）⇒ 只给敞口/杠杆，不给数量"
        df = bc.load(p)
        if not len(df):
            return {}, {}, "bars 缓存为空"
        last = df.sort_values("time").groupby("ts_code", sort=False).tail(1)
        px: dict[str, float] = {}
        ts: dict[str, str] = {}
        for r in last.itertuples():
            try:
                px[str(r.ts_code)] = float(r.close)
                ts[str(r.ts_code)] = str(r.time)
            except (TypeError, ValueError):
                continue
        return px, ts, None if px else "缓存里没有可用的收盘价"
    except Exception as e:                                 # noqa: BLE001
        return {}, {}, f"读 bars 缓存失败（{type(e).__name__}: {e}）⇒ 不给数量"


#: 出场语义声明（策略 `CONFIG.params` 里的**机器可读**键；正本 = 缺陷单 DEF-20261103-19）
EXIT_SEMANTICS_KEY = "exit_semantics"
EXIT_SEMANTICS_REF_KEY = "exit_semantics_ref"
EXIT_SEMANTICS_TEXT_KEY = "exit_semantics_text"
SPAN_UNION = "span_union"
#: 多腿合一（magic 六族）：每条腿各自止盈/止损/持有上限，**合并仓位没有单一平仓触发价**
#: ⇒ 真实出场点对它「不适用」，不是「算失败」（老板 2026-11-22 09:11 拍板选 A：不做单一触发价）
PER_LEG = "per_leg"

#: 策略侧「真实出场点」可选钩子名：`exit_state(bars, params) -> pandas.DataFrame`
#: （没导出该钩子的策略**一切照旧**，只走 `_anchor_block` 的旧口径）
EXIT_STATE_HOOK = "exit_state"
# 钩子可声明 `runner` 形参 ⇒ 由监控注入 SQL 执行器（策略文件**运行期零 import**，见门禁
# 「策略契约」④ 策略自包含：老板 2026-11-02 硬约束「部署时不带第三方包」）。
EXIT_STATE_RUNNER_KW = "runner"
EXIT_STATE_BARS_COLS = ("ts_code", "time", "open", "high", "low", "close", "amount")
#: 钩子返回表**必须**有的列。缺列 ⇒ 该轮 fail-closed（显式报"未计算出"），绝不填默认值
EXIT_STATE_REQUIRED_COLS = ("ts_code", "alive_spans", "bars_to_cover_end",
                            "tp_px_min", "tp_px_max", "last_bar", "cover_end_rn")

#: 真实出场点口径说明（老板 2026-11-20 19:59：「当然要给出的是真实出场点啊」）
EXIT_STATE_BASIS = (
    "真实出场点由**策略自己**算（策略文件里的 `exit_state(bars, params)` 钩子，和信号 SQL "
    "共用同一份 span/cover CTE，不是监控另写一套）：`trigger_px` = 让**整仓**离场的价位"
    "（做空时每个存活段各有一条止盈线 `entry×(1−tp)`，只有收盘跌破**所有**存活段的止盈线"
    "—— 即最低那条 —— 才会全平 ⇒ 取 min）"
    "，配合「若下一根收盘 ≤ trigger_px 则次根开盘平仓」；`cover_end_bar` = 覆盖最新 bar 的存活 span 的"
    "**最远** end_rn（= max(ev_rn + hold_bars)，不触发止盈时的最后期限）；"
    "`first_breach_px` 只是**最先**被跌破的止盈线（只平掉部分存活段，仓位还在）；"
    "`alive_spans` = 当前仍覆盖最新 bar 的触发段数。取不到就写 `ok=false` + 原因，不编价位")



def _exit_semantics_kind(params: dict[str, Any] | None) -> str:
    """读策略声明的出场语义 ⇒ `"span_union"` / `"per_leg"` / `""`（未声明）。

    🔴 三态（2026-11-22，老板拍板「magic 不做单一平仓触发价」）：
    - `span_union`：单标的连续触发按 span 并集叠加 ⇒ hold_bars 只是单段上限，真实出场点可算；
    - `per_leg`：多腿合一（magic 六族），**每条腿各走各的** ⇒ 合并仓位没有单一平仓触发价，
      这是**设计**，不是故障 —— 展示必须说「不适用」，不许报「未计算出」；
    - `""`：未声明的旧策略 ⇒ 一切照旧（向后兼容）。
    """
    p = params if isinstance(params, dict) else {}
    v = str(p.get(EXIT_SEMANTICS_KEY) or "").strip().lower()
    return v if v in (SPAN_UNION, PER_LEG) else ""


def _exit_semantics_of(params: dict[str, Any] | None) -> tuple[bool, str | None, str | None]:
    """读策略声明的出场语义 ⇒ `(是否 span_union, 引用/缺陷单号, 策略自述)`。

    🔴 为什么要这层（2026-11-20，老板令「声明/展示/行为三处对齐」）：同一标的**连续触发**时
    `hold_bars` 只是「每段新触发各自最多扛 N 根」，覆盖终点会按 span 并集一路后推
    ⇒ 把它展示成「最长持有 N 根（硬上限）」是错的。声明放在策略 `CONFIG.params` 里
    （`load_spec` 原样透出），**没声明该键的旧策略一切照旧**（向后兼容）。

    2026-11-22 起只是 `_exit_semantics_kind()` 的薄封装（保留旧签名，别处还在用）。
    """
    p = params if isinstance(params, dict) else {}
    ref = str(p.get(EXIT_SEMANTICS_REF_KEY) or "").strip() or None
    text = str(p.get(EXIT_SEMANTICS_TEXT_KEY) or "").strip() or None
    return (_exit_semantics_kind(p) == SPAN_UNION, ref, text)


def _per_leg_hold_limits(params: dict[str, Any] | None) -> dict[str, Any]:
    """从 params 里抽每条腿的持有上限（`<leg>_hold_bars`）⇒ `{leg: 根数 或 None(=不设上限)}`。

    只用于**展示**（把"各腿各自多久"说清楚）；`hold_bars=0` 在这套策略里的语义是「不设上限」，
    所以映射成 `None` 而不是 0（0 会被误读成"当根就平"）。
    """
    p = params if isinstance(params, dict) else {}
    out: dict[str, Any] = {}
    for k, v in p.items():
        ks = str(k)
        if not ks.endswith("_hold_bars") or not isinstance(v, (int, float)):
            continue
        leg = ks[: -len("_hold_bars")] or ks
        n = int(v)
        out[leg] = n if n > 0 else None
    return out


def _exit_rules(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """出场规则：**从策略 `CONFIG.params` 原样取**（引擎不导出触发中间值，这里不做任何推算）。

    🔴 2026-11-20（DEF-20261103-19）：策略若声明 `exit_semantics="span_union"`，`hold_bars`
    **是单段上限、不是持仓上限** ⇒ 文案改成「单段持有上限 N 根（连续触发会叠加）」，
    并在 `basis` 里点名缺陷单；未声明的策略**文案一字不动**（向后兼容，别把别家策略的话术改了）。

    🔴 2026-11-22（老板拍板「magic 不做单一平仓触发价」）：声明 `exit_semantics="per_leg"` 的
    多腿策略（magic 六族）**没有** `tp` / `sl` / `hold_bars` 这些单腿参数，旧写法会直接
    `return None`（页面连出场规则都不显示）或把单腿话术套到合并仓上 ⇒ 这里单开一支：
    明说「多腿合一：各腿独立止盈/止损/持有上限，无单一平仓触发价」，并把每腿上限列出来
    （`<leg>_hold_bars`，`0` 在本策略族里 = 不设上限，不写成"最长持有 0 根"）。
    """
    p = params if isinstance(params, dict) else {}
    kind = _exit_semantics_kind(p)
    keys = ("tp", "sl", "sl_atr", "hold_bars", "bars_per_day", "max_per_day")
    got = {k: p[k] for k in keys if isinstance(p.get(k), (int, float)) and float(p[k]) != 0.0}
    if kind == PER_LEG:
        legs = _per_leg_hold_limits(p)
        sem_ref = str(p.get(EXIT_SEMANTICS_REF_KEY) or "").strip() or None
        sem_text = str(p.get(EXIT_SEMANTICS_TEXT_KEY) or "").strip() or None
        leg_txt = " / ".join(
            f"{leg} " + ("不设上限" if n is None else f"{n} 根")
            for leg, n in sorted(legs.items())) if legs else None
        bits = ["多腿合一：各腿独立止盈/止损/持有上限，无单一平仓触发价"]
        if leg_txt:
            bits.append(f"单腿持有上限 {leg_txt}")
        return {
            **got,
            "hold_days": None,
            "text": " · ".join(bits),
            "exit_semantics": PER_LEG,
            "hold_limit_scope": PER_LEG,
            "leg_hold_bars": legs,
            "ref": sem_ref,
            "note": sem_text,
            "basis": ("策略 CONFIG.params 原样；🔴 本策略声明 exit_semantics=per_leg（多腿合一）："
                      "**每条腿各自止盈/止损/持有上限**，合并仓位**没有**单一平仓触发价、"
                      "也没有单一持仓上限或单一到期时间 ⇒ 真实出场点对它**不适用**（不是算失败）；"
                      "另：目标归零 / 反向信号即平仓（引擎 decisions 的 signal=0 语义）"),
        }
    if not got:
        return None
    bars = got.get("hold_bars")
    bpd = got.get("bars_per_day")
    hold_days = round(float(bars) / float(bpd), 2) if bars and bpd else None
    span_union, sem_ref, sem_text = _exit_semantics_of(p)
    bits: list[str] = []
    if "tp" in got:
        bits.append(f"止盈 {float(got['tp']) * 100:.2f}%")
    if "sl" in got:
        bits.append(f"止损 {float(got['sl']) * 100:.2f}%")
    if bars:
        if span_union:
            bits.append(f"单段持有上限 {int(bars)} 根"
                        + (f"（≈{hold_days:g} 天/段）" if hold_days else "")
                        + "：连续触发会叠加，实际持仓可能更久")
        else:
            bits.append(f"最长持有 {int(bars)} 根" + (f"（≈{hold_days:g} 天）" if hold_days else ""))
    if "sl_atr" in got:
        bits.append(f"ATR 止损倍数 {float(got['sl_atr']):g}")
    if "max_per_day" in got:
        bits.append(f"每日最多 {int(got['max_per_day'])} 笔")
    basis = ("策略 CONFIG.params 原样（止盈/止损按价格变动幅度，由策略内部换算成价位）；"
             "另：目标归零 / 反向信号即平仓（引擎 decisions 的 signal=0 语义）")
    out: dict[str, Any] = {**got, "hold_days": hold_days, "text": " · ".join(bits), "basis": basis}
    if span_union:
        ref_txt = f"缺陷单 {sem_ref}" if sem_ref else "缺陷单 DEF-20261103-19"
        out["exit_semantics"] = SPAN_UNION
        out["hold_limit_scope"] = "per_segment"
        out["ref"] = sem_ref
        out["note"] = sem_text
        out["basis"] = (
            "策略 CONFIG.params 原样（止盈/止损按价格变动幅度，由策略内部换算成价位）；"
            f"🔴 本策略声明 exit_semantics={SPAN_UNION}（{ref_txt}）：**hold_bars 是单段上限、"
            "不是持仓上限** —— 同一标的连续触发时各段 span 取并集（signal 恒 −1）⇒ 覆盖终点被一路后推、"
            "实际持仓可远超该上限、单笔最坏亏损不可上界；"
            "另：目标归零 / 反向信号即平仓（引擎 decisions 的 signal=0 语义）")
    return out


#: 持仓锚点口径（页面/报告共用一句说明，避免把「参考价」误读成「开仓价」）
ANCHOR_BASIS = ("开仓 bar = 决策表里 signal 由 0/反向变成当前方向的**第一根** bar；"
                "开仓价 = 该 bar 的**下一根** bar 开盘价（策略语义：次根开盘进场）；"
                "已持有 = 入场 bar 到最新 bar **跨过的**根数（入场当根 = 0，2026-11-20 修 +1 偏差）；"
                "剩余 = hold_bars − 1 − 已持有；到期 = 开仓 bar + (hold_bars − 1) 根"
                "（= 信号 bar + hold_bars 根；**单段口径**）；窗口外的仓标 ≥（缓存只有这么多根）；"
                "🔴 这里的 bar 时间是 **UTC**（决策表/日志同口径），页面会转成北京时间显示")

#: `exit_semantics="span_union"` 的锚点口径（剩余/到期**不可知**，只给首段到期）
ANCHOR_BASIS_SPAN_UNION = ("开仓 bar = 决策表里 signal 由 0/反向变成当前方向的**第一根** bar；"
                           "开仓价 = 该 bar 的**下一根** bar 开盘价（策略语义：次根开盘进场）；"
                           "已持有 = 入场 bar 到最新 bar **跨过的**根数（入场当根 = 0；**这一项是精确的**）；"
                           "🔴 本策略声明 exit_semantics=span_union：hold_bars 是**单段上限**，"
                           "同一标的连续触发时各段 span 取并集（signal 恒 −1）⇒ 覆盖终点被一路后推 ⇒ "
                           "**剩余根数 / 到期时间不可知，这里给 null 而不是硬上限**；"
                           "`first_span_expiry_bar` 只是「若此后不再触发」的首段到期，**不是持仓上限**；"
                           "窗口外的仓标 ≥（缓存只有这么多根）；"
                           "🔴 这里的 bar 时间是 **UTC**（决策表/日志同口径），页面会转成北京时间显示")


#: `exit_semantics="per_leg"`（magic 六族多腿合一）的锚点口径：
#: 多腿各走各的 ⇒ 没有单一持仓上限、没有单一兜底到期；只给「已持有」（精确）与逐腿上限。
ANCHOR_BASIS_PER_LEG = ("开仓 bar = 决策表里 signal 由 0/反向变成当前方向的**第一根** bar；"
                        "开仓价 = 该 bar 的**下一根** bar 开盘价（策略语义：次根开盘进场）；"
                        "已持有 = 入场 bar 到最新 bar **跨过的**根数（入场当根 = 0；**这一项是精确的**）；"
                        "🔴 本策略声明 exit_semantics=per_leg（多腿合一）：每条腿各自止盈/止损/持有上限 ⇒ "
                        "**剩余根数 / 到期时间不可知**（合并仓位没有单一兜底到期），这里给 null 而不是硬上限；"
                        "`leg_hold_bars` 只是各腿自己的上限（`null` = 该腿不设上限），**不是合并持仓上限**；"
                        "窗口外的仓标 ≥（缓存只有这么多根）；"
                        "🔴 这里的 bar 时间是 **UTC**（决策表/日志同口径），页面会转成北京时间显示")


def _bar_ms_of(interval: Any) -> int:
    """把策略/引擎的周期标签换成 bar 宽度毫秒（`4h` / `240min` / `1d` 都认）。

    🔴 为什么要这层：引擎 JSON 的 `interval` 来自 `load_spec`，历史上有 `4h` 与 `240min`
    两种写法；`bars_cache.INTERVAL_MS` 只认币安那套标签，直接传 `240min` 会抛
    `ValueError: 周期 '240min' 不在支持列表` —— 锚点会整块静默变成"读缓存失败"。
    """
    iv = str(interval or "5m").strip().lower().replace(" ", "")
    try:
        try:
            from . import bars_cache as bc             # noqa: PLC0415
        except ImportError:                            # pragma: no cover
            from live_crypto import bars_cache as bc   # noqa: PLC0415
        table = dict(bc.INTERVAL_MS)
        if iv in table:
            return int(table[iv])
        import re                                       # noqa: PLC0415
        m = re.fullmatch(r"(\d+)(min|m|h|d)", iv)
        if m:
            unit = {"min": 60_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}[m.group(2)]
            ms = int(m.group(1)) * unit
            if ms in table.values():
                return ms
            return ms
    except Exception:                                   # noqa: BLE001
        pass
    return 0


def _interval_label(interval: Any) -> str:
    """把 `240min` 这类别名收敛成 bars 缓存认的规范标签（`4h`）；认不出就原样返回。"""
    ms = _bar_ms_of(interval)
    if ms > 0:
        try:
            try:
                from . import bars_cache as bc             # noqa: PLC0415
            except ImportError:                            # pragma: no cover
                from live_crypto import bars_cache as bc   # noqa: PLC0415
            for k, v in bc.INTERVAL_MS.items():
                if int(v) == ms:
                    return str(k)
        except Exception:                                   # noqa: BLE001
            pass
    return str(interval or "5m")


def _live_prices(symbols: list[str], *, timeout_s: float = 8.0
                 ) -> tuple[dict[str, float], str | None, str | None]:
    """按监测频率取**现价**（公开行情端点，keyless），给浮动盈亏用。

    🔴 为什么要有（2026-11-19 老板要求「按频率算浮盈」）：参考价 = 最新已收盘 bar 的 close，
    4h 策略每 4 小时才换一次 ⇒ 页面上的浮盈最长会冻 4 小时。这里每轮（默认 300s）取一次
    `/fapi/v1/ticker/price`（公开、不签名、不碰账户），失败就退回 bar 收盘价并给 why。
    """
    want = [str(s) for s in symbols if s]
    if not want:
        return {}, None, "没有非零目标"
    try:
        from live_crypto.magic import _bars_client, bars_env   # noqa: PLC0415

        client = _bars_client(bars_env(), budget_s=float(timeout_s))
        rows = client._request("GET", "/fapi/v1/ticker/price", (), signed=False, weight=2)
        got: dict[str, float] = {}
        for r in rows if isinstance(rows, list) else []:
            sym = str(r.get("symbol") or "")
            if sym not in want:
                continue
            try:
                px = float(r.get("price"))
            except (TypeError, ValueError):
                continue
            if px > 0:
                got[sym] = px
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not got:
            return {}, ts, "ticker 返回里没有目标标的"
        missing = [s for s in want if s not in got]
        return got, ts, (f"部分标的没有现价：{','.join(missing[:5])}" if missing else None)
    except Exception as e:                                 # noqa: BLE001
        return {}, None, f"取现价失败（{type(e).__name__}: {e}）"[:300]


def _strategy_module(strategy_path: Path | str) -> Any:
    """把策略文件**按路径**动态 import（只为取可选钩子，不重跑策略、不写任何文件）。

    为什么不用 `load_spec`：那条链只透出 `CONFIG.params`（纯数据），拿不到函数。
    钩子调用失败一律由调用方 fail-closed，这里只负责抛异常。
    """
    import importlib.util                                  # noqa: PLC0415

    p = Path(strategy_path)
    if not p.exists():
        raise FileNotFoundError(f"策略文件不存在：{p}")
    name = "adata_live_strategy_" + p.stem
    spec = importlib.util.spec_from_file_location(name, str(p))
    if spec is None or spec.loader is None:                # pragma: no cover
        raise ImportError(f"无法按路径加载策略文件：{p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sql_runner(sql: str, bars: Any) -> Any:
    """把策略给出的 SQL 跑在 bars 上（`runner(sql, bars) -> DataFrame`）。

    🔴 为什么执行权在监控、不在策略：策略文件**运行期必须零 import**（门禁「策略契约」④
    策略自包含，老板 2026-11-02 硬约束）⇒ 策略只出 SQL（`exit_state_sql()`），
    duckdb/parquet 这些依赖由监控这一侧带。**这样 span/cover 仍只有一份实现**。
    """
    import duckdb                                          # noqa: PLC0415
    import pandas as pd                                    # noqa: PLC0415

    b = bars if isinstance(bars, pd.DataFrame) else pd.DataFrame(bars)
    missing = [c for c in EXIT_STATE_BARS_COLS if c not in b.columns]
    if missing:
        raise ValueError(f"bars 缺列：{','.join(missing)}（需要 {','.join(EXIT_STATE_BARS_COLS)}）")
    con = duckdb.connect()
    try:
        con.register("bars", b.loc[:, list(EXIT_STATE_BARS_COLS)])
        return con.execute(sql).df()
    finally:
        con.close()


def _call_exit_hook(fn: Any, bars: Any, params: dict[str, Any]) -> Any:
    """调策略的 `exit_state()` 钩子；**钩子声明了 `runner` 形参就注入 SQL 执行器**。

    两种钩子都支持：`exit_state(bars, params)`（策略自己出 DataFrame）与
    `exit_state(bars, params, runner=…)`（策略只出 SQL，执行交给监控 —— 本仓在役策略走这条）。
    """
    import inspect                                         # noqa: PLC0415

    try:
        sig = inspect.signature(fn)
        takes = (EXIT_STATE_RUNNER_KW in sig.parameters
                 or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()))
    except (TypeError, ValueError):                        # pragma: no cover  内建/被装饰的钩子
        takes = True
    if takes:
        return fn(bars, params, **{EXIT_STATE_RUNNER_KW: _sql_runner})
    return fn(bars, params)


def _exit_state_block(*, strategy_path: Path | str | None, state_dir: Path | None,
                      interval: Any, params: dict[str, Any] | None,
                      targets: dict[str, float] | None) -> dict[str, Any]:
    """**真实出场点**（span 级）：调策略自己的 `exit_state(bars, params)` 钩子，全池**一次**查询。

    🔴 为什么要这层（老板 2026-11-20 19:59「当然要给出的是真实出场点啊」+ DEF-20261103-19）：
    `hold_bars` 对 span 并集策略只是**单段上限**，"到期 = 开仓 bar + hold_bars"是把并集
    当单段算出来的**假上限**。真实答案只有策略自己算得出来 —— 所以这里直接跑策略导出的钩子，
    **监控不重写 span/cover 逻辑**（避免两套语义）。

    输入用的是 `<state>/magic_work/bars_magic.parquet`：那是**引擎本轮 SQL 真正用的那份 bars**
    （`magic.targets_from_bars` 原样落盘），rn 编号 / 横截面广度与 engines 同源 ⇒ 结论可比。

    fail-closed：钩子缺失/抛异常/缺列/该标的无行 ⇒ 该标的 `{ok: False, error: …}`，
    **绝不回退成"最长持有 N 根"那种假上限、也绝不填 0 或默认价**。

    🔴 2026-11-22（老板拍板选 A「magic 不做单一平仓触发价」）：声明 `exit_semantics="per_leg"`
    的多腿策略**本来就不该有**单一触发价 ⇒ 这里返回 `available=False` 但 `not_applicable=True`
    + `reason="per_leg"`，`why` 明说「多腿合一…无单一平仓触发价」。**这不是失败**，页面据此
    渲染中性说明而不是 ⚠️ 报警；`ok` 字段契约不变（每标仍 `ok=False`，前端先看 `not_applicable`）。
    """
    out: dict[str, Any] = {"schema": 1, "available": False, "hook": None, "why": None,
                           "seconds": None, "bars": None, "by_symbol": {},
                           "basis": EXIT_STATE_BASIS}
    if _exit_semantics_kind(params) == PER_LEG:
        legs = _per_leg_hold_limits(params)
        leg_txt = " / ".join(
            f"{leg} " + ("不设上限" if n is None else f"{n} 根")
            for leg, n in sorted(legs.items())) if legs else None
        sem_text = str((params or {}).get(EXIT_SEMANTICS_TEXT_KEY) or "").strip() or None
        msg = ("多腿合一：该策略同时持有多条腿，**每腿各自止盈/止损/持有上限** ⇒ "
               "合并仓位**没有单一平仓触发价**、也没有单一持仓上限或单一到期时间"
               + (f"（单腿持有上限 {leg_txt}）" if leg_txt else "")
               + " —— 这是设计，不是算不出来")
        out["reason"] = PER_LEG
        out["not_applicable"] = True
        out["why"] = msg
        out["note"] = sem_text
        out["leg_hold_bars"] = legs
        want0 = [str(s) for s, w in (targets or {}).items()
                 if isinstance(w, (int, float)) and abs(float(w)) > _EPS_W]
        out["by_symbol"] = {s: {"ok": False, "not_applicable": True, "reason": PER_LEG,
                                "why": msg, "note": sem_text} for s in want0}
        return out
    if strategy_path is None:
        out["why"] = "未提供策略路径 ⇒ 不取真实出场点"
        return out
    try:
        mod = _strategy_module(strategy_path)
    except Exception as e:                                 # noqa: BLE001
        out["hook"] = "error"
        out["why"] = f"加载策略文件失败（{type(e).__name__}: {e}）⇒ 真实出场点未计算出"
        return out
    fn = getattr(mod, EXIT_STATE_HOOK, None)
    if not callable(fn):
        out["hook"] = "absent"
        out["why"] = (f"策略未导出 {EXIT_STATE_HOOK}() 钩子 ⇒ 不给真实出场点"
                      "（其余展示口径照旧）")
        return out
    out["hook"] = EXIT_STATE_HOOK
    want = [str(s) for s, w in (targets or {}).items()
            if isinstance(w, (int, float)) and abs(float(w)) > _EPS_W]
    if not want:
        out["why"] = "本轮没有非零目标（没有要算出场点的仓）"
        return out
    if state_dir is None:
        out["why"] = "未提供 state 目录 ⇒ 拿不到引擎本轮用的 bars"
        return out
    bars_path = Path(state_dir) / "magic_work" / "bars_magic.parquet"
    if not bars_path.exists():
        out["why"] = f"引擎本轮没落 bars（{bars_path.name} 不存在）⇒ 真实出场点未计算出"
        return out
    try:
        import pandas as pd                                # noqa: PLC0415

        bars = pd.read_parquet(bars_path)
    except Exception as e:                                 # noqa: BLE001
        out["why"] = f"读 bars 失败（{type(e).__name__}: {e}）⇒ 真实出场点未计算出"
        return out
    out["bars"] = int(len(bars))
    t0 = time.perf_counter()
    try:
        res = _call_exit_hook(fn, bars, dict(params or {}))
    except Exception as e:                                 # noqa: BLE001
        out["seconds"] = round(time.perf_counter() - t0, 3)
        msg = f"钩子 {EXIT_STATE_HOOK}() 抛异常（{type(e).__name__}: {e}）⇒ 真实出场点未计算出"
        out["why"] = msg
        out["by_symbol"] = {s: {"ok": False, "error": msg} for s in want}
        return out
    out["seconds"] = round(time.perf_counter() - t0, 3)
    try:
        import pandas as pd                                # noqa: PLC0415

        is_df = isinstance(res, pd.DataFrame)
    except Exception:                                      # noqa: BLE001  pragma: no cover
        is_df = hasattr(res, "columns") and hasattr(res, "itertuples")
    if not is_df:
        msg = (f"钩子 {EXIT_STATE_HOOK}() 返回值不是 DataFrame"
               f"（{type(res).__name__}）⇒ 真实出场点未计算出")
        out["why"] = msg
        out["by_symbol"] = {s: {"ok": False, "error": msg} for s in want}
        return out
    if not len(res):
        msg = (f"钩子 {EXIT_STATE_HOOK}() 返回空表（本轮没有任何**存活 span** ⇒ "
               "这些仓已无存活段，或信号与 bars 不同源）⇒ 真实出场点未计算出")
        out["why"] = msg
        out["by_symbol"] = {s: {"ok": False, "error": msg} for s in want}
        return out
    missing = [c for c in EXIT_STATE_REQUIRED_COLS if c not in getattr(res, "columns", [])]
    if missing:
        msg = (f"钩子 {EXIT_STATE_HOOK}() 返回缺列：{', '.join(missing)}"
               f"（实有列：{', '.join(map(str, list(getattr(res, 'columns', []))))}）"
               "⇒ 真实性无法核对，不出价位")
        out["why"] = msg
        out["by_symbol"] = {s: {"ok": False, "error": msg} for s in want}
        return out

    bar_ms = _bar_ms_of(interval)
    by_row: dict[str, dict[str, Any]] = {}
    for r in res.itertuples(index=False):
        d = dict(zip([str(c) for c in res.columns], [getattr(r, c) for c in res.columns]))
        by_row[str(d.get("ts_code"))] = d
    ok_any = False
    for sym in want:
        w = float((targets or {}).get(sym, 0.0))
        row = by_row.get(sym)
        if row is None:
            out["by_symbol"][sym] = {
                "ok": False,
                "error": (f"钩子结果里没有 {sym} 的存活 span（决策表说它有仓、span 表说没有存活段）"
                          "⇒ 不出价位"),
            }
            continue
        if w > 0:
            out["by_symbol"][sym] = {
                "ok": False,
                "error": ("该策略的出场规则是「收盘 ≤ entry×(1−tp)」（做空语义），"
                          f"做多目标 {w:+.4f} 不适用 ⇒ 不出价位"),
            }
            continue
        try:
            trigger_px = float(row["tp_px_min"])
            first_px = float(row["tp_px_max"])
            alive = int(row["alive_spans"])
            bars_to = int(row["bars_to_cover_end"])
            cover_end_rn = int(row["cover_end_rn"])
            last_bar = row["last_bar"]
        except (KeyError, TypeError, ValueError) as e:
            out["by_symbol"][sym] = {"ok": False,
                                     "error": f"钩子结果该行不可解析（{type(e).__name__}: {e}）"}
            continue
        cover_end_bar = None
        if bar_ms > 0 and last_bar is not None:
            try:
                cover_end_bar = str(_as_ts(last_bar) + timedelta(milliseconds=bar_ms * bars_to))
            except Exception:                              # noqa: BLE001
                cover_end_bar = None
        rec: dict[str, Any] = {
            "ok": True,
            "trigger_px": trigger_px,
            "trigger_rule": ("若下一根收盘 ≤ trigger_px（整仓离场线）⇒ 次根开盘平仓；"
                             "只跌破 first_breach_px 时仅平掉部分存活段"),
            "first_breach_px": first_px,
            "alive_spans": alive,
            "cover_end_bar": cover_end_bar,
            "cover_end_rn": cover_end_rn,
            "remaining_bars": bars_to,
            "last_bar": str(last_bar) if last_bar is not None else None,
            "hold_bars": (int(params["hold_bars"])
                          if isinstance((params or {}).get("hold_bars"), (int, float)) else None),
            "source": f"策略钩子 {EXIT_STATE_HOOK}(bars, params) · bars={bars_path.name}",
            "basis": EXIT_STATE_BASIS,
        }
        for k_src, k_dst in (("sl_px_min", "sl_px_nearest"), ("sl_px_max", "sl_px_all")):
            v = row.get(k_src)
            if isinstance(v, (int, float)):
                rec[k_dst] = float(v)
        out["by_symbol"][sym] = rec
        ok_any = True
    out["available"] = ok_any
    if not ok_any and out["why"] is None:
        out["why"] = "钩子有返回，但没有一只目标拿到可用价位（见各标的 error）"
    return out


def _as_ts(v: Any) -> Any:
    """把 parquet 里的时间值统一成 `pandas.Timestamp`（钩子可能给 str/Timestamp/np.datetime64）。"""
    import pandas as pd                                    # noqa: PLC0415

    return v if hasattr(v, "tzinfo") else pd.Timestamp(v)


def _anchor_block(state_dir: Path | None, interval: str | None,
                  targets: dict[str, float], params: dict[str, Any] | None,
                  live_px: dict[str, float] | None = None,
                  live_ts: str | None = None,
                  live_why: str | None = None,
                  exit_state: dict[str, Any] | None = None) -> dict[str, Any]:
    """持仓锚点：**这笔仓从哪根 bar 来、拿了多久、还剩多久**（2026-11-18 老板要求）。

    数据全部来自本轮已落盘的 `dec_magic.parquet`（窗口内每根 bar × 每只标的的 signal）
    与 bars 缓存（open/close）—— **不重跑策略、不猜**。拿不到就 `available=False` + why。

    🔴 为什么不能拿参考价当开仓价：参考价 = 最新已收盘 bar 的 close（每 4h 换一次），
    用它算持有期/盈亏会把「4h 前的入场」误报成「刚刚入场」。

    🔴 2026-11-20 两处修正（DEF-20261103-19）：
    ① **已持有 +1 偏差**：入场在「信号 bar 的下一根」开盘 ⇒ 跨度 = `len(times) − 2 − i`，
       旧写法 `len(times) − 1 − i` 多算 1 根；`remaining` 同步改成 `hold_bars − 1 − held`
       （旧值 `hold_bars − held` 数值恰好不变，但从"到期的根数"看必须与 held 同源）。
    ② **`hold_bars` 不是持仓上限**：策略声明 `exit_semantics="span_union"` 时，连续触发会按
       span 并集把覆盖终点一路后推 ⇒ `remaining_bars` / `expiry_bar` 一律给 `None`（不可知），
       另给 `first_span_expiry_bar`（"若此后不再触发"的首段到期）并标 `hold_limit_scope=per_segment`。
       未声明的策略行为与字段**一律照旧**（向后兼容）。
    ③ **真实出场点**（老板 2026-11-20 19:59「当然要给出的是真实出场点啊」）：传了 `exit_state`
       （= `_exit_state_block()` 的结果）且该标的 `ok` ⇒ `remaining_bars` 用 `bars_to_cover_end`、
       `expiry_bar` 用**真实** `cover_end_bar`、另给 `trigger_px` / `first_breach_px` / `alive_spans`；
       钩子不可用 ⇒ 该标的带 `exit_state_error`，`remaining_bars`/`expiry_bar` 仍是 `None`
       —— **绝不用 hold_bars 充数**（那正是要消灭的假上限）。
    ④ **多腿合一**（2026-11-22 老板拍板 magi 不做单一触发价）：`exit_semantics="per_leg"` ⇒
       `remaining_bars`/`expiry_bar` 一律 `None`，另给 `hold_limit_scope="per_leg"` +
       `exit_state_not_applicable=True` + `leg_hold_bars`（各腿各自上限）+ `cover_end_note`
       （「各腿兜底不可知」）；**不报"未计算出"**（那不是故障）。
    """
    p = params if isinstance(params, dict) else {}
    hb = p.get("hold_bars")
    hold_bars = int(hb) if isinstance(hb, (int, float)) and int(hb) > 0 else None
    kind = _exit_semantics_kind(p)
    span_union = kind == SPAN_UNION
    per_leg = kind == PER_LEG
    sem_ref = str(p.get(EXIT_SEMANTICS_REF_KEY) or "").strip() or None
    leg_hold = _per_leg_hold_limits(p) if per_leg else {}
    out: dict[str, Any] = {"schema": 1, "available": False, "why": None,
                           "hold_bars": hold_bars,
                           "exit_semantics": (kind or None),
                           "hold_limit_scope": ("per_segment" if span_union
                                                else (PER_LEG if per_leg else None)),
                           "semantics_ref": sem_ref if kind else None,
                           "basis": (ANCHOR_BASIS_SPAN_UNION if span_union
                                     else (ANCHOR_BASIS_PER_LEG if per_leg else ANCHOR_BASIS)),
                           "by_symbol": {},
                           "live": {"ok": bool(live_px), "ts": live_ts, "why": live_why}}
    if state_dir is None:
        out["why"] = "未提供 state 目录"
        return out
    dec = Path(state_dir) / "magic_work" / "dec_magic.parquet"
    if not dec.exists():
        out["why"] = f"本轮未落决策表（{dec.name} 不存在）"
        return out
    try:
        import pandas as pd                                # noqa: PLC0415
        import pyarrow.parquet as pq                       # noqa: PLC0415

        try:
            from . import bars_cache as bc                 # noqa: PLC0415
        except ImportError:                                # pragma: no cover
            from live_crypto import bars_cache as bc       # noqa: PLC0415

        have = set(pq.read_schema(str(dec)).names)
        if not {"ts_code", "time", "signal"} <= have:
            out["why"] = f"决策表缺 ts_code/time/signal 列（实有列：{', '.join(sorted(have))}）"
            return out
        ddf = pd.read_parquet(dec, columns=["ts_code", "time", "signal"])
        if not len(ddf):
            out["why"] = "决策表为空"
            return out
        iv = _interval_label(interval)
        bar_ms = _bar_ms_of(interval)
        cache = bc.cache_path(state_dir, iv)
        px_map: dict[tuple[str, Any], tuple[float | None, float | None]] = {}
        if cache.exists():
            bdf = bc.load(cache)
            for r in bdf.itertuples():
                px_map[(str(r.ts_code), r.time)] = (float(r.open), float(r.close))
        else:
            out["why"] = f"bars 缓存不存在（{cache.name}）⇒ 有开仓时间但没有开仓价"
        got = False
        for sym, w in targets.items():
            if abs(float(w)) <= _EPS_W:
                continue
            g = ddf[ddf["ts_code"] == sym].sort_values("time")
            if not len(g):
                out["by_symbol"][sym] = {"state": "no_data", "why": "决策表里没有这只标的"}
                continue
            times = list(g["time"])
            sig = [int(x) if pd.notna(x) else 0 for x in g["signal"]]
            sign = 1 if float(w) > 0 else -1
            if sig[-1] != sign:
                out["by_symbol"][sym] = {"state": "mismatch",
                                         "why": f"最新 bar 的 signal={sig[-1]} 与目标方向 {sign} 不一致"}
                continue
            i = len(sig) - 1
            while i > 0 and sig[i - 1] == sign:
                i -= 1
            ev_t = times[i]
            entry_t = times[i + 1] if (i + 1) < len(times) else None
            entry_px = px_map.get((sym, entry_t), (None, None))[0] if entry_t is not None else None
            latest_t = times[-1]
            latest_px = px_map.get((sym, latest_t), (None, None))[1]
            # 🔴 已持有 = 入场 bar 到最新 bar **跨过的**根数（入场当根 = 0）。
            #    2026-11-20 修 +1 偏差：入场在 ev+1 开盘、最新 bar 是 times[-1] ⇒ 跨度 = len−1−(i+1)。
            #    旧算法 `len(times) - 1 - i` 把「信号 bar → 最新 bar」当成已持有，多算 1 根
            #    （页面自述"入场 bar 到最新 bar"才是正解；AKE 实测显示 40/40 而真实为 39）。
            held = (len(times) - 2 - i) if entry_t is not None else 0
            if held < 0:
                held = 0
            # 单段到期（信号 bar + hold_bars 根）= 入场 bar + (hold_bars−1) 根（**单段口径**）
            first_expiry = (ev_t + timedelta(milliseconds=bar_ms * hold_bars)
                            if (hold_bars and bar_ms) else None)
            # 🔴 真实出场点（老板 2026-11-20 19:59）：策略钩子给了就用**真实值**，
            #    拿不到就 null + 原因 —— 绝不用 hold_bars 充数（那正是要消灭的假上限）。
            xs = (exit_state or {}).get("by_symbol", {}).get(sym) if exit_state else None
            xs_ok = bool(isinstance(xs, dict) and xs.get("ok"))
            xs_na = bool(isinstance(xs, dict) and xs.get("not_applicable"))
            if per_leg:
                # 🔴 多腿合一：没有单一持仓上限 / 单一兜底到期 ⇒ 剩余与到期一律不可知，
                #    给逐腿上限（`leg_hold_bars`）与说明；**不要**拿某条腿的 hold 顶替合并仓。
                remaining = None
                expiry = None
            elif span_union:
                # 🔴 声明了 span_union ⇒ 覆盖终点可被新触发一路后推 ⇒ 单段口径的「到期」不可作数。
                if xs_ok:
                    remaining = xs.get("remaining_bars")
                    expiry = xs.get("cover_end_bar")
                else:
                    remaining = None
                    expiry = None
            else:
                remaining = max(0, hold_bars - 1 - held) if hold_bars else None
                expiry = first_expiry
            pnl_px = None
            if live_px:
                _v = live_px.get(sym)
                if isinstance(_v, (int, float)) and float(_v) > 0:
                    pnl_px = float(_v)
            pnl_src = "ticker" if pnl_px is not None else "bar_close"
            if pnl_px is None:
                pnl_px = latest_px
            pnl_ts = live_ts if pnl_src == "ticker" else (str(latest_t) if latest_t is not None else None)
            pnl_pct = None
            if entry_px and pnl_px and entry_px > 0:
                pnl_pct = round(sign * (pnl_px / entry_px - 1.0) * 100.0, 2)
            out["by_symbol"][sym] = {
                "state": ("pending_entry" if entry_t is None
                          else ("held_truncated" if i == 0 else "held")),
                "truncated": i == 0,
                "entry_bar": str(entry_t) if entry_t is not None else None,
                "entry_px": entry_px,
                "signal_bar": str(ev_t),
                "held_bars": held,
                "remaining_bars": remaining,
                "expiry_bar": str(expiry) if expiry is not None else None,
                # span_union 专用：首段到期**只是参照**（显式标它不是上限）+ 真实入场点。
                **({"first_span_expiry_bar": (str(first_expiry) if first_expiry is not None else None),
                    "hold_limit_scope": "per_segment",
                    "semantics_ref": sem_ref,
                    "exit_state_ok": xs_ok,
                    "trigger_px": (xs.get("trigger_px") if xs_ok else None),
                    "first_breach_px": (xs.get("first_breach_px") if xs_ok else None),
                    "alive_spans": (xs.get("alive_spans") if xs_ok else None),
                    "cover_end_rn": (xs.get("cover_end_rn") if xs_ok else None),
                    "exit_state_error": (None if xs_ok else
                                         ((xs or {}).get("error")
                                          or (exit_state or {}).get("why")
                                          or "真实出场点未计算出"))}
                   if span_union else {}),
                **({"hold_limit_scope": PER_LEG,
                    "semantics_ref": sem_ref,
                    "leg_hold_bars": leg_hold,
                    # 多腿合一：真实出场点**不适用**（设计如此），不是"算失败"
                    "exit_state_not_applicable": xs_na,
                    "exit_state_ok": xs_ok,
                    "exit_state_error": None,
                    "trigger_px": None,
                    # 🔴 兜底到期**不许拿 hold_bars 顶替**：多腿各走各的 ⇒ 合并仓位没有单一到期时间（2026-11-22）
                    "cover_end_note": "各腿兜底不可知（每腿各走各的，没有单一到期时间）"}
                   if per_leg else {}),
                "since_signal_bars": len(times) - 1 - i,
                "latest_bar": str(latest_t),
                "latest_close": latest_px,
                "pnl_px": pnl_px,
                "pnl_src": pnl_src,
                "pnl_ts": pnl_ts,
                "pnl_pct": pnl_pct,
                "hold_bars": hold_bars,
            }
            got = True
        out["available"] = got
        if not got and out["why"] is None:
            out["why"] = "本轮没有非零目标（没有可锚定的持仓）"
        return out
    except Exception as e:                                 # noqa: BLE001
        out["why"] = f"读决策表/缓存失败（{type(e).__name__}: {e}）"
        return out


def _gap_block(prev: dict[str, Any] | None, res: dict[str, Any] | None,
               state_dir: Path | None, interval: str | None,
               strategy_name: str) -> dict[str, Any]:
    """停机/漏 bar 检测：上一轮 bar 与当前 bar 之间**跳过了几根**、期间有没有新开仓事件。

    🔴 为什么要有：监测是「滚动窗口重放」而不是"从固定起点回测"。停机 3 根 bar 再启动时，
    当前 bar 的目标仍然正确（signal 是 span），但**中间那几根的开仓事件不会有人告诉你**
    —— 老板会以为"策略一直没动"。这里把漏掉的 bar 与新开仓事件显式列出来。
    """
    out: dict[str, Any] = {"schema": 1, "prev_bar": None, "cur_bar": None,
                           "missed_bars": None, "missed_entries": [],
                           "prev_reset": False, "why": None}
    cur_bar = (res or {}).get("cur_bar") or {}
    out["cur_bar"] = cur_bar.get("iso")
    if not isinstance(prev, dict) or not prev:
        out["why"] = "没有上一轮记录（首次运行/日志已轮转）"
        return out
    out["prev_bar"] = prev.get("bar")
    out["prev_ts"] = prev.get("ts")
    if str(prev.get("strategy") or "") != strategy_name:
        out["prev_reset"] = True
        out["why"] = (f"上一轮跑的是 {prev.get('strategy') or '—'}，与当前 {strategy_name} 不同 ⇒ "
                      "不把旧策略的目标当成本轮参照（避免凭空生成平仓单）")
        return out
    prev_ms = prev.get("bar_open_ms")
    cur_ms = cur_bar.get("open_ms")
    if not isinstance(prev_ms, int) or not isinstance(cur_ms, int):
        out["why"] = "缺少 bar 时间戳，无法计算漏 bar"
        return out
    try:
        bar_ms = _bar_ms_of(interval)
    except Exception:                                      # noqa: BLE001
        bar_ms = 0
    if bar_ms <= 0:
        out["why"] = "无法确定 bar 宽度"
        return out
    missed = int(round((cur_ms - prev_ms) / bar_ms)) - 1
    out["missed_bars"] = max(0, missed)
    if missed <= 0:
        return out
    # 漏掉的那几根里有没有「从 0/反向 变成 ±1」的新开仓事件
    if state_dir is None:
        return out
    dec = Path(state_dir) / "magic_work" / "dec_magic.parquet"
    if not dec.exists():
        out["why"] = "决策表不存在，无法回看漏掉的 bar"
        return out
    try:
        import pandas as pd                                # noqa: PLC0415

        ddf = pd.read_parquet(dec, columns=["ts_code", "time", "signal"]).sort_values(
            ["ts_code", "time"])
        prev_t = datetime.fromtimestamp(prev_ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)
        cur_t = datetime.fromtimestamp(cur_ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)
        for sym, g in ddf.groupby("ts_code", sort=False):
            sig = [int(x) if pd.notna(x) else 0 for x in g["signal"]]
            times = list(g["time"])
            for k in range(1, len(sig)):
                if not (prev_t < times[k] <= cur_t):
                    continue
                if sig[k] in (1, -1) and sig[k - 1] != sig[k]:
                    out["missed_entries"].append({
                        "symbol": str(sym), "bar": str(times[k]),
                        "signal": sig[k], "prev_signal": sig[k - 1],
                    })
    except Exception as e:                                 # noqa: BLE001
        out["why"] = f"回看漏 bar 失败（{type(e).__name__}: {e}）"
    return out


def orders_block(*, res: dict[str, Any] | None, state_dir: Path | None,
                 params: dict[str, Any] | None = None,
                 blocked: list[dict[str, Any]] | None = None,
                 prev_targets: dict[str, float] | None = None,
                 notional_base: float = NOTIONAL_BASE_DEFAULT,
                 live_px: dict[str, float] | None = None,
                 live_ts: str | None = None,
                 live_why: str | None = None,
                 strategy_path: Path | str | None = None,
                 exec_leverage: float | None = None,
                 exec_on: bool | None = None) -> dict[str, Any] | None:
    """把一轮的 `targets` 翻译成**人话操作单**：买哪些、卖哪些、各买多少。

    返回 `{schema, basis, notional_base, price_src, buy[], sell[], hold_n, skip[], exit, summary}`
    —— 引擎没算（`res` 空 / 无 targets）时返回 `None`（页面显式显示"本轮无操作单"）。

    `exec_leverage`：执行层杠杆（缺省 ⇒ `_exec_leverage()` 现读；`<=0` = 明确不可知）。
    `exec_on`：这批单会不会真发出去（缺省 = `res["exec_on"]`；False ⇒ 每行 + summary 标"仅信号"）。
    """
    res = res or {}
    # ── 执行口径（2026-12-06）：杠杆只认执行层；exec_on 决定这批单会不会真发出去 ──
    if exec_leverage is None:
        exec_lev, exec_lev_why = _exec_leverage()
    elif float(exec_leverage) > 0:
        exec_lev, exec_lev_why = float(exec_leverage), None
    else:
        exec_lev, exec_lev_why = None, f"调用方声明执行杠杆不可用（{exec_leverage!r}）"
    exec_on_v = bool(res.get("exec_on")) if exec_on is None else bool(exec_on)
    exec_basis = None if exec_on_v else EXEC_BASIS_SIGNAL
    targets_raw = res.get("targets")
    if not isinstance(targets_raw, dict) or not targets_raw:
        return None
    targets = {str(k): float(v) for k, v in targets_raw.items()
               if isinstance(v, (int, float)) and not isinstance(v, bool)}
    prev = {str(k): float(v) for k, v in (prev_targets or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)}
    stops = res.get("stops") if isinstance(res.get("stops"), dict) else {}
    expired = res.get("expired") if isinstance(res.get("expired"), dict) else {}
    absent = {str(s) for s in (res.get("absent") or [])}
    blocked_map: dict[str, dict[str, Any]] = {}
    # `blocked` 缺省时回落到 `res["blocked"]`（引擎原样字段；形状同 `_blocked_from` 的产物）
    for blk in (blocked if blocked is not None else (res.get("blocked") or [])):
        if not isinstance(blk, dict):
            continue
        for s in (blk.get("symbols") or []):
            blocked_map[str(s)] = {"code": blk.get("code"), "why": blk.get("why")}

    prices, price_time, price_why = _cache_prices(state_dir, res.get("interval"))
    dec, dec_why = _dec_last_rows(state_dir)
    # 真实出场点（策略钩子；**每轮只跑一次**全池查询）—— 必须在锚点之前，锚点要用它的真实值
    xstate = _exit_state_block(strategy_path=strategy_path, state_dir=state_dir,
                               interval=res.get("interval"), params=params, targets=targets)
    # 持仓锚点（这仓从哪来 / 拿了多久 / 还剩多久）—— 与「参考价」是两件事，别混
    anchor = _anchor_block(state_dir, res.get("interval"), targets, params,
                           live_px=live_px, live_ts=live_ts, live_why=live_why,
                           exit_state=xstate)

    buy: list[dict[str, Any]] = []
    sell: list[dict[str, Any]] = []
    skip: list[dict[str, Any]] = []
    positions: list[dict[str, Any]] = []
    hold_n = 0
    for sym in sorted(set(targets) | set(prev)):
        w = targets.get(sym, 0.0)
        pv = prev.get(sym, 0.0)
        # ── 「目标持仓」：只要本轮该标的目标敞口非零，就说明策略要持有它 ──
        #    🔴 这一步与"要不要下单"是两件事：目标与上一轮一致时**不需要下单**，
        #    但老板仍要看到"这只该持多少、多少倍、止损在哪"。所以单独出一张表。
        if abs(w) > _EPS_W:
            px = prices.get(sym)
            d = dec.get(sym) or {}
            lev_src = d.get("leverage")            # 策略那一列：只留档对照，不参与折算
            lev = exec_lev                          # 执行口径（未知则 None）
            notional = round(abs(w) * float(notional_base), 2) if px else None
            qty = round(notional / px, 6) if (notional is not None and px and px > 0) else None
            margin = round(notional / lev, 2) if (notional is not None and lev) else None
            st = stops.get(sym) if isinstance(stops.get(sym), dict) else {}
            stop_px = st.get("stop_px")
            it = _intent(w, pv)
            positions.append({
                "symbol": sym,
                "side": "long" if w > 0 else "short",
                "side_zh": "做多" if w > 0 else "做空",
                "target_w": round(w, 8),
                "exposure_pct": round(abs(w) * 100.0, 2),
                "leverage": lev,
                "leverage_strategy": lev_src,
                "margin_basis": MARGIN_BASIS_EXEC if margin is not None else MARGIN_BASIS_UNKNOWN,
                "executable": exec_on_v,
                "exec_basis": exec_basis,
                "ref_px": px,
                "price_time": price_time.get(sym),
                "notional_usdt": notional,
                "qty": qty,
                "margin_usdt": margin,
                "stop_px": stop_px,
                "stop_pct": (round((float(stop_px) / px - 1.0) * 100.0, 2)
                             if (stop_px and px and px > 0) else None),
                "action_now": it,
                "action_now_zh": _INTENT_ZH.get((it, 1 if w > 0 else -1), it),
                "blocked": blocked_map.get(sym, {}).get("code"),
                "blocked_why": blocked_map.get(sym, {}).get("why"),
                "note": (d.get("note") or None),
                # 🔴 锚点：开仓 bar / 开仓价 / 已持有 / 剩余 / 到期（拿不到就 null，不编）
                "anchor": anchor.get("by_symbol", {}).get(sym),
                # 🔴 真实出场点（策略钩子算的 span 级结论；拿不到就 ok=false + 原因）
                # 🔴 per_leg（多腿合一）走 `not_applicable` 透传：**不写成 error**（那是假故障），
                #    前端按 `anchor.hold_limit_scope == "per_leg"` 渲染中性说明（2026-11-22）。
                "exit_state": (xstate.get("by_symbol", {}).get(sym)
                               if (xstate.get("hook") == EXIT_STATE_HOOK
                                   or xstate.get("not_applicable"))
                               else {"ok": False,
                                     "error": xstate.get("why") or "策略没有 exit_state 钩子"}),
            })
        if sym in blocked_map:
            skip.append({"symbol": sym, "code": blocked_map[sym]["code"],
                         "why": blocked_map[sym]["why"], "target_w": w})
            continue
        if sym in absent and abs(w) <= _EPS_W:
            skip.append({"symbol": sym, "code": "SIZING_ABSENT",
                         "why": "策略该 bar 有信号但回溯不到尺寸（引擎 absent）⇒ 本轮不动它",
                         "target_w": w})
            continue
        it = _intent(w, pv)
        if it == "hold":
            hold_n += 1
            continue
        # 平仓/减仓没有本轮目标敞口 ⇒ 按**上轮目标**估（本机无账户，估字必须写出来）
        sign = 1 if (w > _EPS_W or (abs(w) <= _EPS_W and pv > 0)) else -1
        base_w = w if abs(w) > _EPS_W else pv
        px = prices.get(sym)
        d = dec.get(sym) or {}
        lev_src = d.get("leverage")                # 策略列（留档）
        lev = exec_lev                              # 执行口径（未知则 None）
        notional = round(abs(base_w) * float(notional_base), 2) if px else None
        qty = round(notional / px, 6) if (notional is not None and px and px > 0) else None
        margin = round(notional / lev, 2) if (notional is not None and lev) else None
        st = stops.get(sym) if isinstance(stops.get(sym), dict) else {}
        stop_px = st.get("stop_px")
        stop_pct = (round((float(stop_px) / px - 1.0) * 100.0, 2)
                    if (stop_px and px and px > 0) else None)
        exp = expired.get(sym) if isinstance(expired.get(sym), dict) else {}
        row = {
            "symbol": sym,
            "order_side": _order_side(it, sign),
            "intent": it,
            "intent_zh": _INTENT_ZH.get((it, sign), it),
            "target_w": round(w, 8),
            "prev_w": round(pv, 8),
            "exposure_pct": round(abs(w if abs(w) > _EPS_W else pv) * 100.0, 2),
            "leverage": lev,
            "leverage_strategy": lev_src,
            "margin_basis": MARGIN_BASIS_EXEC if margin is not None else MARGIN_BASIS_UNKNOWN,
            "executable": exec_on_v,
            "exec_basis": exec_basis,
            "ref_px": px,
            "price_time": price_time.get(sym),
            "notional_usdt": notional,
            "qty": qty,
            "margin_usdt": margin,
            "stop_px": stop_px,
            "stop_pct": stop_pct,
            "est_from_prev": bool(abs(w) <= _EPS_W),
            "dec_readable": bool(d),
            "note": (exp.get("reason") if exp else (d.get("note") or None)),
        }
        if it == "flip":
            row["note"] = ("反手：先平旧仓、再开新仓（两笔单）"
                           + (f"；{row['note']}" if row["note"] else ""))
        elif it in ("close", "reduce"):
            row["note"] = (exp.get("reason") if exp else None) or (
                "策略 signal=0（该 bar 明确要平仓）" if it == "close" else "目标敞口调小")
        if row["order_side"] == "BUY":
            buy.append(row)
        else:
            sell.append(row)

    buy.sort(key=lambda r: -r["exposure_pct"])
    sell.sort(key=lambda r: -r["exposure_pct"])
    positions.sort(key=lambda r: -r["exposure_pct"])
    exit_rules = _exit_rules(params)

    n_open = sum(1 for r in buy + sell if r["intent"] == "open")
    n_close = sum(1 for r in buy + sell if r["intent"] == "close")
    n_reduce = sum(1 for r in buy + sell if r["intent"] == "reduce")
    n_add = sum(1 for r in buy + sell if r["intent"] == "add")
    n_flip = sum(1 for r in buy + sell if r["intent"] == "flip")
    bits = [f"本轮：需 BUY 单 {len(buy)} 笔 · 需 SELL 单 {len(sell)} 笔"]
    detail = [f"开仓 {n_open}"] if n_open else []
    if n_add:
        detail.append(f"加仓 {n_add}")
    if n_reduce:
        detail.append(f"减仓 {n_reduce}")
    if n_close:
        detail.append(f"平仓 {n_close}")
    if n_flip:
        detail.append(f"反手 {n_flip}")
    if detail:
        bits.append("（" + " · ".join(detail) + "）")
    if positions:
        shorts = sum(1 for p in positions if p["side"] == "short")
        bits.append(f" · 目标持仓 {len(positions)} 只（多 {len(positions) - shorts} / 空 {shorts}）")
    bits.append(f" · 不动 {hold_n} 只")
    if skip:
        bits.append(f" · 跳过 {len(skip)} 只")
    gross_new = res.get("gross")
    if isinstance(gross_new, (int, float)):
        bits.append(f" · 目标总敞口 {float(gross_new) * 100:.2f}%")
    if not exec_on_v:
        # 🔴 2026-12-06（Leader 令）：这批单**不会发出去**，summary 里必须有一句人话，
        #    否则 45 行"开多"读起来像可直接照抄的指令。
        bits.append(f" · ⚠️ {EXEC_BASIS_SIGNAL}")

    basis = ("敞口 = 目标名义 ÷ 净值（带符号；做空为负 = 需要 SELL 开空）· "
             f"名义/数量按本金 {float(notional_base):,.0f} USDT 折算（页面可改本金，等比缩放）· "
             f"保证金 = 名义 ÷ {('%.0fx' % exec_lev) if exec_lev else '执行杠杆'}"
             "（= executor 会 set_leverage 的值；不是策略列）· 参考价取 bars 缓存最后一根已收盘 bar 的 close · "
             "本机 keyless ⇒ 平/减仓数量按**上轮目标**反推（标 est_from_prev）· "
             "杠杆：`leverage` = 执行口径（执行层 max_leverage），`leverage_strategy` = 策略 decisions 列"
             + (f" · ⚠️ 执行杠杆读不到：{exec_lev_why} ⇒ 保证金 null" if not exec_lev else ""))
    if anchor.get("available"):
        # 锚点口径随策略的出场语义走（span_union ⇒ 剩余/到期不可知的说明），别写死 ANCHOR_BASIS
        basis += " · " + str(anchor.get("basis") or ANCHOR_BASIS)
    span_union_declared = bool((exit_rules or {}).get("exit_semantics") == SPAN_UNION)
    per_leg_declared = bool((exit_rules or {}).get("exit_semantics") == PER_LEG)
    if per_leg_declared:
        # 多腿合一：真实出场点"不适用"（老板 2026-11-22 拍板不做单一触发价）⇒ 明说设计，别报故障
        basis += (" · 多腿合一：各腿独立止盈/止损/持有上限，合并仓位**没有**单一平仓触发价/"
                  "单一持仓上限/单一到期时间 ⇒ 真实出场点对它不适用（不是算失败）")
        note = str((exit_rules or {}).get("note") or "").strip()
        if note:
            basis += f" · 策略自述：{note}"
    elif xstate.get("hook") == EXIT_STATE_HOOK:
        # 真实出场点：算出来了就说口径，算不出来就明说"未计算出"（fail-closed，不回退假上限）
        basis += (" · " + str(xstate.get("basis") or EXIT_STATE_BASIS)
                  if xstate.get("available") else
                  f" · ⚠️ 真实出场点未计算出：{xstate.get('why') or '未知原因'}")
    elif span_union_declared and xstate.get("why"):
        # 未声明的策略（其余在役策略）保持原 basis 文案不变 —— 只有对"上限本就是假的"策略才提这件事
        basis += f" · ⚠️ {xstate['why']}"
    if price_why:
        basis += f" · ⚠️ {price_why}"
    if dec_why:
        basis += f" · ⚠️ {dec_why}"
    if anchor.get("why"):
        basis += f" · ⚠️ 锚点：{anchor['why']}"
    return {
        "schema": 2,
        "basis": basis,
        "notional_base": float(notional_base),
        "price_src": ("bars 缓存最后一根已收盘 bar 的 close" if prices else None),
        # ── 执行口径（2026-12-06）：机械可判读的两个字段 ──
        # `executable` = 这批单会不会真发给交易所（False ⇒ `exec_basis` 给原话）
        # `leverage`   = 执行层杠杆（读不到 None，`leverage_why` 说原因）
        "executable": exec_on_v,
        "exec_on": exec_on_v,
        "exec_basis": exec_basis,
        "leverage": exec_lev,
        "leverage_basis": MARGIN_BASIS_EXEC if exec_lev else MARGIN_BASIS_UNKNOWN,
        "leverage_why": exec_lev_why,
        "margin_basis": MARGIN_BASIS_EXEC if exec_lev else MARGIN_BASIS_UNKNOWN,
        "positions": positions,
        "anchor": anchor,
        "exit_state": xstate,
        "buy": buy,
        "sell": sell,
        "hold_n": hold_n,
        "skip": skip,
        "exit": exit_rules,
        "summary": "".join(bits),
    }


def _empty_orders(note: str) -> dict[str, Any]:
    """引擎没算/没跑的那一轮：给一个**空但结构完整**的操作单，页面不必判空分支。"""
    return {"schema": 2, "basis": note, "notional_base": NOTIONAL_BASE_DEFAULT, "price_src": None,
            "executable": False, "exec_on": False, "exec_basis": note,
            "leverage": None, "leverage_basis": MARGIN_BASIS_UNKNOWN, "leverage_why": note,
            "margin_basis": MARGIN_BASIS_UNKNOWN,
            "positions": [], "buy": [], "sell": [], "hold_n": 0, "skip": [], "exit": None,
            "exit_state": None, "summary": note}


def build_record(*, engine: str, strategy_arg: str, strategy_path: Path, res: dict[str, Any] | None,
                 rc: int, ms: int, stderr_tail: str, timeout: bool,
                 state_dir: Path, prev_targets: dict[str, float] | None = None,
                 prev_record: dict[str, Any] | None = None,
                 live_px: dict[str, float] | None = None,
                 live_ts: str | None = None,
                 live_why: str | None = None) -> dict[str, Any]:
    """一轮的对外读数（Host 半与页面只读这个；字段名稳定）。"""
    res = res or {}
    targets = res.get("targets") if isinstance(res.get("targets"), dict) else {}
    triggered = [s for s, w in targets.items() if isinstance(w, (int, float)) and abs(w) > 1e-12]
    cur_bar = res.get("cur_bar") or {}
    params = _load_params(strategy_path)          # 只算一次：why 与 orders 共用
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
        "why": _why_block(res, state_dir=state_dir, strategy_path=strategy_path, params=params),
        # 2026-11-17：**怎么买 / 怎么卖**（老板要求）—— 与 `targets` 同源，只做翻译不做推算
        "orders": orders_block(res=res, state_dir=state_dir, params=params,
                               blocked=_blocked_from(res), prev_targets=prev_targets,
                               live_px=live_px, live_ts=live_ts, live_why=live_why,
                               strategy_path=strategy_path),
        # 2026-11-18：停机/漏 bar 自证 —— 上一轮 bar 到现在跳了几根、期间漏掉了哪些新开仓事件
        "gap": _gap_block(prev_record, res, state_dir, res.get("interval"),
                          str(res.get("strategy") or Path(strategy_arg).stem)),
    }
    if stderr_tail:
        rec["stderr_tail"] = stderr_tail
    return rec


def _data_root() -> Path:
    r"""**数据根**（台账/报告/回测产物所在）—— worktree 双根姿势的唯一入口。

    🔴 工作树里 `路径.py::ROOT` 指向工作树自己，而 `报告\回测\...` 在**主仓**。
    群规：`ADATA_CODE_ROOT=<worktree>` + `ADATA_ROOT=E:\A-data`（跑工作树代码、读主仓台账），
    所以这里优先读 `ADATA_ROOT`；没设就按仓根（主仓/单根场景都对）。
    """
    env = os.environ.get("ADATA_ROOT")
    if env:
        return Path(env)
    return _repo_root()


def last_run_params(strategy_path: Path | str, *, base: Path | None = None) -> dict[str, Any]:
    """该策略**最近一次回测** `run.json` 里的 `params`（2026-12-04 老板令）。

    🔴 三条纪律：
    ① **不发明路径**：只读 `run.json["params"]`（回测实际用的那份），读不到就 `ok=False`；
    ② **可追溯**：把 `run_dir` 一起带回去，轮记录里能写清"这份参数是哪次回测的"；
    ③ **三态分开说**：没有目录 / 没有 run.json / run 里没有非空 params —— 不合并成一句"没找到"。

    返回 `{ok, params, run_dir, why, strategy_sha256}`。
    """
    stem = Path(str(strategy_path)).stem
    root = Path(base) if base else (_data_root() / "报告" / "回测")
    d = root / stem
    if not d.is_dir():
        return {"ok": False, "params": None, "run_dir": None,
                "why": f"没有该策略的回测记录目录（{d}）"}
    runs = [p for p in d.iterdir() if p.is_dir() and (p / "run.json").is_file()]
    if not runs:
        return {"ok": False, "params": None, "run_dir": None,
                "why": f"回测目录里没有 run.json（{d}）"}
    # 目录名 = `<YYYYmmdd>_<HHMMSS>_<窗口>_<mode>` ⇒ 按名字降序即"最近一次"
    runs.sort(key=lambda p: p.name, reverse=True)
    for run in runs:
        try:
            j = json.loads((run / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        p = j.get("params")
        if isinstance(p, dict) and p:
            return {"ok": True, "params": p, "run_dir": str(run), "why": None,
                    "strategy_sha256": j.get("strategy_sha256")}
    return {"ok": False, "params": None, "run_dir": None,
            "why": f"最近 {len(runs)} 个 run 的 run.json 里都没有非空 params"}


def _looks_like_params_error(res: dict[str, Any] | None) -> bool:
    """引擎的 `bad_args` 是不是**缺参数**这一类（而不是参数名/策略路径写错）。"""
    if not isinstance(res, dict):
        return False
    txt = f"{res.get('reason') or ''} {res.get('code') or ''}".lower()
    return ("param" in txt) or ("signal_path" in txt)


def semantics_for_mode(mode: str) -> str:
    """三层口径（2026-12-09 老板令）：**虚拟账户 = 回测口径，信号扫描 = 每个边沿都触发**。

    | mode | 交给 magic 的语义 | 依据 |
    |:--|:--|:--|
    | `virtual` | `state`（每只取最近一次声明） | 「实盘检测的虚拟账户的要求也和模拟盘容器类似」 |
    | `signal` | `edge`（只取本 bar 的边沿） | 「信号扫描则是要求只要满足策略逻辑的信号都要触发」 |

    容器（真单）不走这里 —— 它用 compose 里的 `ADATA_MAGIC_SIGNAL_SEMANTICS`，缺省 `state`。
    """
    return 'edge' if str(mode) == 'signal' else 'state'


def run_round(*, engine: str, strategy_path: Path, state_dir: Path, engine_env: str,
              limit: int, timeout_s: int, seed_budget_s: float = 240.0,
              allow_seed: bool = True, prev_targets: dict[str, float] | None = None,
              prev_record: dict[str, Any] | None = None,
              params: dict[str, Any] | None = None,
              allow_last_run_params: bool = True,
              mode: str = "signal") -> dict[str, Any]:
    """跑**一轮**：先保证 bars 缓存够（不够就自动 seed），再子进程调引擎 dry 路径 -> 解析 -> record。

    缓存不足时**不跑引擎**（跑了也是 BARS_UNAVAILABLE 的无用功）：本轮记 code=SEEDING +
    seed 进度、computed=False；补满后下一轮自然转为正常计算。

    🔴 `mode`（2026-12-09，老板令「三层口径」）决定传给引擎的目标提取语义：

    | mode | 语义 | 理由 |
    |:--|:--|:--|
    | `virtual`（虚拟账户） | `state` = 每只标的取**最近一次声明** | 老板原话「实盘检测的虚拟账户的要求也和模拟盘容器类似」 |
    | `signal`（信号扫描） | `edge` = **每个满足策略逻辑的边沿都触发** | 老板原话「信号扫描则是要求只要满足策略逻辑的信号都要触发」 |

    ⚠️ 容器（真单）走 `docker/compose*.yml` 里的 `ADATA_MAGIC_SIGNAL_SEMANTICS`，缺省 `state`
    —— 与虚拟账户同口径，见 `magic.signal_semantics()`。
    """
    seed_info = None
    if allow_seed and engine == 'magic':
        try:
            from live_crypto.intraday import load_spec      # noqa: PLC0415
            from live_crypto import bars_cache as bc       # noqa: PLC0415
            spec = load_spec(str(strategy_path))
            interval = str(spec.get('interval') or '5m')
            symbols = list(spec.get('symbols') or [])
            warmup_bars = bc.warmup_with_hold(int(spec.get('warmup_bars') or 0),
                                              spec.get('params'))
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
            code = ('SEED_FAILED' if (int(seed_info.get('n_range_too_short') or 0) > 0
                                      or not _seed_made_progress(seed_info)) else 'SEEDING')
            return _seeding_record(engine=engine, strategy_path=strategy_path, state_dir=state_dir,
                                   seed_info=seed_info, code=code)

    py = sys.executable
    if engine == 'magic':
        # 🔴 2026-12-09：按 mode 显式给语义（不靠 env 猜）——
        #    虚拟账户 = 回测口径（state）；信号扫描 = 每个边沿都触发（edge）。
        _sem = semantics_for_mode(mode)
        base_cmd = [py, '-m', 'live_crypto.magic', '--strategy', str(strategy_path),
                    '--env', engine_env, '--limit', str(limit), '--dry-run', '--json',
                    '--signal-semantics', _sem]
    elif engine == 'intraday':
        base_cmd = [py, '-m', 'live_crypto.intraday', '--strategy', str(strategy_path),
                    '--env', engine_env, '--state', str(state_dir), '--dry-run',
                    '--no-reconcile', '--json']
    else:
        raise SystemExit(f'[monitor] 未知引擎：{engine}（只支持 magic | intraday）')

    def _exec(cmd: list[str]):
        """跑一次引擎子进程 → `(res, rc, ms, stdout, stderr, timed_out)`。"""
        t0 = time.time()
        timed_out = False
        try:
            proc = subprocess.run(cmd, cwd=str(APPS_DIR), env=child_env(state_dir),
                                  capture_output=True, timeout=timeout_s)
            out = proc.stdout.decode('utf-8', 'replace')
            err = proc.stderr.decode('utf-8', 'replace')
            rc = proc.returncode
        except subprocess.TimeoutExpired as e:
            timed_out = True
            out = ((e.stdout or b'').decode('utf-8', 'replace')
                   if isinstance(e.stdout, bytes) else str(e.stdout or ''))
            err = ((e.stderr or b'').decode('utf-8', 'replace')
                   if isinstance(e.stderr, bytes) else str(e.stderr or ''))
            rc = -9
        return _parse_last_json(out), rc, int((time.time() - t0) * 1000), out, err, timed_out

    applied = dict(params) if params else None
    source = ('cli' if params else None)
    run_dir = None
    retry = None
    cmd = list(base_cmd)
    if applied:
        cmd += ['--params', json.dumps(applied, ensure_ascii=False)]
    res, rc, ms, stdout, stderr, timed_out = _exec(cmd)

    # 🔴 参数兜底（2026-12-04 老板令）：策略把某些 params 当**硬性必填**（如 `signal_path`）时，
    #   不传参数跑出来是 `bad_args` 而不是"算了但没信号"。此时先用**该策略最近一次回测**的
    #   `run.json.params` 重跑一次（可追溯：带上 run_dir）；取不到就 **fail-closed 报 `params_missing`**，
    #   绝不自己发明路径、也不静默跑出空目标。
    if (not applied and engine == 'magic' and allow_last_run_params
            and isinstance(res, dict) and res.get('code') == 'bad_args'
            and _looks_like_params_error(res)):
        last = last_run_params(strategy_path)
        if last.get('ok'):
            applied = dict(last.get('params') or {})
            source = 'last_run'
            run_dir = last.get('run_dir')
            retry = {'first_code': 'bad_args',
                     'first_reason': str(res.get('reason') or '')[:300],
                     'params_run_dir': run_dir}
            res, rc, ms, stdout, stderr, timed_out = _exec(
                base_cmd + ['--params', json.dumps(applied, ensure_ascii=False)])
        else:
            res['params_missing'] = {
                'why': last.get('why'),
                'searched': f"报告\\回测\\{Path(str(strategy_path)).stem}\\*\\run.json",
            }
    if (not applied and isinstance(res, dict) and res.get('code') == 'bad_args'
            and _looks_like_params_error(res)):
        # 仍然缺参数 ⇒ 把"没算"标成它真正的原因，别让页面以为只是普通 bad_args
        searched = f"报告\\回测\\{Path(str(strategy_path)).stem}\\*\\run.json"
        why = (res.get('params_missing') or {}).get('why') or (
            "未传 --params，且已禁用历史 run 兜底（--no-params-fallback）"
            if not allow_last_run_params else "未传 --params，且没有可用的历史 run params")
        res.setdefault('params_missing', {'why': why, 'searched': searched})
        res['code'] = 'params_missing'
        res['reason'] = (f"{res.get('reason') or ''}｜{why} ⇒ fail-closed"
                         f"（不跑空目标；请用 --params 注入或先跑一次回测）")

    stderr_tail = "\n".join([ln for ln in stderr.strip().splitlines() if ln.strip()][-4:])[:600]
    # 2026-11-19 老板要求「按频率算浮盈」：每轮取一次现价（公开 ticker），失败退回 bar 收盘价。
    live_px: dict[str, float] = {}
    live_ts = None
    live_why = None
    _tg = res.get("targets") if isinstance(res, dict) else None
    _nz = [s for s, w in (_tg or {}).items()
           if isinstance(w, (int, float)) and abs(float(w)) > 1e-12]
    if _nz:
        live_px, live_ts, live_why = _live_prices(_nz)
    rec = build_record(engine=engine, strategy_arg=str(strategy_path), strategy_path=strategy_path,
                       res=res, rc=rc, ms=ms, stderr_tail=stderr_tail, timeout=timed_out,
                       state_dir=state_dir, prev_targets=prev_targets, prev_record=prev_record,
                       live_px=live_px, live_ts=live_ts, live_why=live_why)
    # 参数溯源（前端要显示"本轮用的是哪份参数/哪份信号表"）
    rec['params_applied'] = applied
    rec['params_source'] = source                 # None（策略自带）| "cli" | "last_run"
    rec['params_run_dir'] = run_dir
    if isinstance(res, dict) and isinstance(res.get('params_missing'), dict):
        rec['params_missing'] = res['params_missing']
    if retry:
        rec['params_retry'] = retry
    if seed_info is not None and seed_info.get('needed') is True:
        rec['seed'] = {k: seed_info.get(k) for k in
                       ('needed', 'ok', 'interval', 'need_bars', 'min_before', 'min_after',
                        'n_short_before', 'n_short_after', 'pages', 'bars', 'seconds', 'partial',
                        # 2026-12-07 跳过粒度：读数里必须能看出"参与几只 / 跳过几只 / 是谁"
                        'n_participating', 'n_skipped_range_too_short', 'skipped_symbols',
                        'skipped_why', 'min_after_all', 'rows_before', 'rows_after',
                        'rows_added', 'range_too_short', 'n_range_too_short', 'short_kinds')}
    return rec


def _seed_made_progress(seed_info: dict[str, Any]) -> bool:
    """补历史到底有没有**产生数据**？—— 决定报告 SEEDING（可续）还是 SEED_FAILED（结构性失败）。

    🔴 判据 = **缓存里真的多了行**（净增量），不是"这轮发了多少请求"：
      · `min_after > min_before` ⇒ 有某只被补长了（正例）；
      · 或 `rows_after > rows_before` ⇒ 总行数增加（正例）；
      · 拿不到净增量读数 ⇒ **False（fail-closed）**，不许当成"有进展"。

    三条必须判 False 的负例（每条都有回归用例 `tests/test_seeding_guard.py`）：

    | 事故 | 读数 | 为什么不能算进展 |
    |:--|:--|:--|
    | 2026-11-12 `BAD_SYMBOL` | `pages=0 / bars=0 / min 0→0` | 一页都没拉到 |
    | 2026-11-16 `DEF-20261116-04` | `pages=0 / bars=0 / min 1925→1925`（>0） | 旧判据 `min_after>0` 会把"以前补过"当本轮进展 |
    | **2026-12-07 空转**（本单） | `pages=6 / bars=6409 / min 1925→1925 / rows 不变` | **删了 6409 行又拉回 6409 行**，净变化 0 —— 旧判据 `pages>0 or bars>0` 在这里恒判"有进展"，于是永远显示"正在补历史"、永远升不到失败 |

    ⇒ 所以 `pages` / `bars` 只作为**留痕读数**，**不能再当进展证据**（docstring 本来就写着
    「必须比 min_before 有增量」，旧实现没照它写）。
    """
    if int(seed_info.get("min_after") or 0) > int(seed_info.get("min_before") or 0):
        return True
    ra, rb = seed_info.get("rows_after"), seed_info.get("rows_before")
    if ra is None or rb is None:
        return False                     # 没有净增量读数 ⇒ 不许判"有进展"
    return int(ra) > int(rb)


def _seeding_record(*, engine: str, strategy_path: Path, state_dir: Path,
                    seed_info: dict[str, Any], code: str | None = None) -> dict[str, Any]:
    """缓存没补齐的那一轮：`SEEDING`（有进展，下一轮续）或 `SEED_FAILED`（一页没补上）。

    🔴 两者**必须分开**：SEEDING = "正在补，等下一轮"；SEED_FAILED = "补不动了，要人看"。
    旧实现只有 SEEDING ⇒ BAD_SYMBOL 这类结构性错误被伪装成进度（老板看到 60 轮自动补历史）。
    `code=None` 时按 `_seed_made_progress()` 自判（直接调用也安全；`run_round` 显式传同一结论）。
    """
    code = code or ('SEED_FAILED' if int(seed_info.get('n_range_too_short') or 0) > 0
                    or not _seed_made_progress(seed_info) else 'SEEDING')
    errs = seed_info.get('errors') or {}
    prefix = ('bars 缓存补历史失败：' if code != 'SEEDING'
              else 'bars 缓存不足，正在自动补历史：')
    reason = (prefix +
              f"需要 {seed_info.get('need_bars')} 根/只，"
              f"补前最小 {seed_info.get('min_before')} 根（{seed_info.get('n_short_before')} 只不足）→ "
              f"补后最小 {seed_info.get('min_after')} 根（{seed_info.get('n_short_after')} 只不足）")
    # 🔴 2026-12-07：把"上架/停更太晚"单独点名 —— 这类标的**删了也补不出来**，
    #    不许再让它伪装成"等一会儿就好"（旧实现每轮删 6409 行又拉回 6409 行）。
    _rts = list(seed_info.get('range_too_short') or [])
    if _rts:
        reason += (f"｜RANGE_TOO_SHORT（交易所/库内历史不长于所需窗口，补不出来）；"
                   f"已跳过不重拉：{_rts[:8]}（共 {len(_rts)} 只）")
    if seed_info.get('n_participating') is not None:
        reason += (f"｜本轮参与 {int(seed_info.get('n_participating') or 0)} 只"
                   f"（跳过 {int(seed_info.get('n_skipped_range_too_short') or 0)} 只）")
    if seed_info.get('rows_added') is not None or (
            seed_info.get('rows_after') is not None and seed_info.get('rows_before') is not None):
        _added = seed_info.get('rows_added')
        if _added is None:
            _added = int(seed_info.get('rows_after') or 0) - int(seed_info.get('rows_before') or 0)
        reason += f"｜本轮净增行数 {int(_added)}"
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
        'orders': _empty_orders(f'本轮未计算（{code}）⇒ 没有操作单'),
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
        'orders': _empty_orders(f'本轮未计算（{code}）⇒ 没有操作单'),
    }


def last_jsonl_record(path: Path) -> dict[str, Any] | None:
    """读 JSONL **最后一行**（上一轮的目标敞口 = 本轮判"开/平/加/减"的参照）。

    文件可能很大（每轮一行，4200 行 ≈ 4 MB），从尾部读 128 KB 起、不够再翻倍；
    读不出/是坏行 ⇒ `None`（操作单退化为"全部按本轮目标判断"，不抛异常打断监测）。
    """
    try:
        size = path.stat().st_size
        if size <= 0:
            return None
        chunk = 128 * 1024
        with path.open("rb") as f:
            while True:
                start = max(0, size - chunk)
                f.seek(start)
                buf = f.read(size - start)
                lines = [ln for ln in buf.split(b"\n") if ln.strip()]
                if start > 0:
                    lines = lines[1:]          # 首行可能被截断，丢掉
                for ln in reversed(lines):
                    try:
                        obj = json.loads(ln.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    return obj if isinstance(obj, dict) else None
                if start == 0:
                    return None
                chunk *= 4
    except OSError:
        return None


def append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    """追加一行（原子性：单行小写入，追加模式足够；失败不吞）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


JSONL_MAX_BYTES = 64 * 1024 * 1024      # 单文件 64 MB 即归档（4h 策略约 1 MB/天）
JSONL_KEEP = 3                          # 归档目录只留最近 3 份


def _count_jsonl(path: Path) -> int:
    """数 JSONL 行数（启动时算一次，给 `rounds` 续上历史计数）。"""
    n = 0
    try:
        with path.open("rb") as f:
            while True:
                buf = f.read(1 << 20)
                if not buf:
                    break
                n += buf.count(b"\n")
    except OSError:
        return 0
    return n


def _rotate_jsonl(path: Path, archive_dir: Path, *, max_bytes: int = JSONL_MAX_BYTES,
                  keep: int = JSONL_KEEP) -> dict[str, Any] | None:
    """把过大的 monitor.jsonl 移进 archive/（保留最近 keep 份）。

    轮转后 `monitor_prev.json` 仍是上一轮记录（每轮都原子写），所以"开/平/加/减"的参照不会丢。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= max_bytes:
        return None
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        dst = archive_dir / f"monitor-{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
        os.replace(path, dst)
        olds = sorted(archive_dir.glob("monitor-*.jsonl"))
        for old in olds[:-keep]:
            old.unlink(missing_ok=True)
    except OSError:
        return None
    return {"rotated": True, "to": str(dst), "bytes": size}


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


def _virtual_block(*, rec: dict[str, Any], state_dir: Path, root: Path, interval: int,
                   initial_cash: float, commit: bool) -> dict[str, Any]:
    """把这一轮的 `targets` 喂给**虚拟账户**（`mode=virtual`）。

    🔴 三条纪律：
    ① **引擎没算出目标就不推进**（`computed is not True`）—— 否则空 targets 会被当成"全部平仓"，
       这是最危险的一类假成交；② 只读本实例隔离根里的 bars 缓存，**不碰任何生产路径**；
    ③ 虚拟账户自己的任何异常都不许把本轮信号记录弄丢 ⇒ 捕获后返回 `ok=false` 的块。
    """
    try:
        try:
            from . import virtual_account as va             # noqa: PLC0415
        except ImportError:                                 # pragma: no cover
            from live_crypto import virtual_account as va   # noqa: PLC0415
    except Exception as e:                                  # noqa: BLE001
        return {"schema": 1, "mode": "virtual", "ok": False, "code": "VIRTUAL_IMPORT_FAILED",
                "why": f"{type(e).__name__}: {e}"[:300]}
    if rec.get("computed") is not True:
        return {"schema": 1, "mode": "virtual", "ok": False, "code": "ROUND_NOT_COMPUTED",
                "why": f"本轮引擎没算出目标（code={rec.get('code')}）⇒ 虚拟账户不推进（防拿空 targets 当平仓）"}
    bar_ms = rec.get("bar_open_ms")
    if not bar_ms:
        return {"schema": 1, "mode": "virtual", "ok": False, "code": "NO_BAR",
                "why": "本轮没有 bar_open_ms ⇒ 不知道该在哪根 bar 上决策"}
    iv = rec.get("interval") or interval
    try:
        try:
            from . import bars_cache as bc                  # noqa: PLC0415
        except ImportError:                                 # pragma: no cover
            from live_crypto import bars_cache as bc        # noqa: PLC0415
        label = _interval_label(iv)
        cache = bc.cache_path(state_dir, label)
        if not cache.exists():
            return {"schema": 1, "mode": "virtual", "ok": False, "code": "BARS_UNAVAILABLE",
                    "why": f"bars 缓存不存在（{cache.name}）⇒ 无法取下一根开盘价"}
        bars = bc.load(cache, bar_ms=int(va.interval_ms(label) or 300_000))
    except Exception as e:                                  # noqa: BLE001
        return {"schema": 1, "mode": "virtual", "ok": False, "code": "BARS_UNAVAILABLE",
                "why": f"读 bars 缓存失败（{type(e).__name__}: {e}）"[:300]}
    try:
        return va.round_step(root, targets=rec.get("targets") or {}, bar_ms=int(bar_ms),
                             bar=rec.get("bar"), bars=bars, interval=label,
                             initial_cash=float(initial_cash), commit=bool(commit),
                             strategy=str(rec.get("strategy") or "") or None)
    except Exception as e:                                  # noqa: BLE001
        return {"schema": 1, "mode": "virtual", "ok": False, "code": "VIRTUAL_STEP_FAILED",
                "why": f"{type(e).__name__}: {e}"[:300]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.monitor",
                                 description="本机隔离的加密信号监测会话（只产出信号，不下单/不读账户）")
    ap.add_argument("--strategy", required=True, help="策略文件路径，或策略库内的名字（按家族递归查找，如 crypto_magic_r5e）")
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
    # ── 两种运行方式（2026-12-03 老板令：一个策略一个卡片，两种模式）────────────────
    #   signal  = 现有行为：只算目标/信号，不持仓、不记账（缺省，行为**一个字都不变**）
    #   virtual = 按 targets 模拟成交，维护虚拟持仓/现金/权益（账本在 <root>/virtual/）
    ap.add_argument("--mode", default="signal", choices=["signal", "virtual"],
                    help="signal=只出信号（缺省）；virtual=虚拟账户按目标模拟成交并记账")
    ap.add_argument("--virtual-cash", type=float, default=10000.0,
                    help="virtual 模式新建账本时的初始现金（USDT，缺省 10000；已有账本不受影响）")
    ap.add_argument("--virtual-commit", action="store_true",
                    help="--once + --mode virtual 时把这一轮**写进**虚拟账本（缺省只预览、不落盘）")
    # ── 参数注入（2026-12-04 老板令）────────────────────────────────────────────
    #   有些策略把 params 当硬性必填（如 `signal_path`），不注入就跑 `bad_args` ⇒ 监测永远"未计算"。
    #   不传时由 run_round 从**该策略最近一次回测**的 run.json.params 兜底（可追溯），取不到 fail-closed。
    ap.add_argument("--params", default=None,
                    help="注入策略参数（JSON 对象字符串，逐键覆盖 CONFIG.params；如 '{\"signal_path\": \"...\"}'）")
    ap.add_argument("--no-params-fallback", action="store_true",
                    help="不许从最近一次回测的 run.json 取参数（缺参数就直接 params_missing）")
    a = ap.parse_args(argv)

    params_injected: dict[str, Any] | None = None
    if a.params:
        try:
            _p = json.loads(a.params)
        except json.JSONDecodeError as e:
            raise SystemExit(f"[monitor] --params 不是合法 JSON：{e}") from e
        if not isinstance(_p, dict):
            raise SystemExit("[monitor] --params 必须是 JSON 对象（键=参数名，值=参数值）")
        params_injected = {str(k): v for k, v in _p.items()}

    root = Path(a.root)
    paths = isolated_paths(root)
    paths["state"].mkdir(parents=True, exist_ok=True)
    strategy_path = resolve_strategy(a.strategy)

    def one_round() -> dict[str, Any]:
        # 日志先轮转（>64MB 才动），再把上一轮记录读回来 —— 轮转不丢"开/平/加/减"参照
        _rot = _rotate_jsonl(paths["jsonl"], paths["archive"])
        # 上一轮的目标敞口 = 本轮判「开/平/加/减」的参照（本机无账户，只有目标序列可比）
        _prev = read_json(paths["prev"]) or last_jsonl_record(paths["jsonl"]) or {}
        _prev_ok = bool(_prev) and str(_prev.get("strategy") or "") == strategy_path.stem
        # 🔴 切策略后**不能**拿旧策略的目标当参照：那会凭空生成平仓/反手单（2026-11-18 修）
        _pt = _prev.get("targets") if (_prev_ok and isinstance(_prev.get("targets"), dict)) else {}
        rec = run_round(engine=a.engine, strategy_path=strategy_path, state_dir=paths["state"],
                        engine_env=a.env, limit=a.limit, timeout_s=a.timeout,
                        seed_budget_s=a.seed_budget, allow_seed=not a.no_seed,
                        prev_targets=_pt, prev_record=_prev,
                        params=params_injected,
                        allow_last_run_params=not a.no_params_fallback,
                        mode=a.mode)
        rec["mode"] = a.mode
        if a.mode == "virtual":
            rec["virtual"] = _virtual_block(rec=rec, state_dir=paths["state"], root=root,
                                            interval=a.interval, initial_cash=a.virtual_cash,
                                            commit=True)
        append_jsonl(paths["jsonl"], rec)
        write_json_atomic(paths["prev"], rec)
        status = read_json(paths["status"]) or {}
        prev_status = dict(status)
        # 连续失败计数：页面/报告据此判断"监测是不是在悄悄坏掉"（不自愈，只显式化）
        consec = 0 if rec.get("ok") else int(prev_status.get("consecutive_failures") or 0) + 1
        gap = rec.get("gap") if isinstance(rec.get("gap"), dict) else {}
        status.update({
            "schema": 1, "running": not a.once, "pid": os.getpid(),
            "strategy": rec["strategy"], "strategy_path": rec["strategy_path"],
            "engine": a.engine, "interval": a.interval, "root": str(root),
            "mode": a.mode,
            # 参数溯源（前端显示"本轮用的是哪份参数/哪份信号表"；None = 策略自带）
            "params_source": rec.get("params_source"),
            "params_applied": rec.get("params_applied"),
            "params_run_dir": rec.get("params_run_dir"),
            "state_dir": str(paths["state"]),
            "virtual": ({k: (rec.get("virtual") or {}).get(k) for k in
                         ("ok", "equity", "ret_pct", "positions_n", "cash",
                          "fills", "pending", "code")}
                        if a.mode == "virtual" else None),
            "last_round": {k: rec.get(k) for k in
                           ("ts", "bar", "ok", "code", "triggered", "rc", "ms", "gross", "cache_ok")},
            "last_ok": bool(rec.get("ok")),
            "last_computed": bool(rec.get("computed")),
            "last_round_ts": rec.get("ts"),
            "last_bar": rec.get("bar"),
            "last_code": rec.get("code"),
            "consecutive_failures": consec,
            "last_gap_missed_bars": gap.get("missed_bars"),
            "last_gap_missed_entries": len(gap.get("missed_entries") or []),
            "rounds_base": int(prev_status.get("rounds_base") or 0),
            "rounds": int(prev_status.get("rounds") or prev_status.get("rounds_base") or 0) + 1,
        })
        if _rot:
            status["last_rotate"] = _rot
        if prev_status.get("started_at") and not status.get("started_at"):
            status["started_at"] = prev_status["started_at"]
        write_json_atomic(paths["status"], status)
        return rec

    if a.once:
        acquire_lock(paths["lock"])
        try:
            # 🔴 试跑 = **纯预览**（2026-11-19 修）：不写 monitor.jsonl / monitor_prev.json /
            # monitor_status.json。否则实例停掉后点「试跑一轮」会把这一轮写进该实例的历史、
            # 并把 status 改成 running=false（pid 指向试跑进程）——页面就变成"自己停了"。
            _prev = read_json(paths["prev"]) or last_jsonl_record(paths["jsonl"]) or {}
            _prev_ok = bool(_prev) and str(_prev.get("strategy") or "") == strategy_path.stem
            _pt = _prev.get("targets") if (_prev_ok and isinstance(_prev.get("targets"), dict)) else {}
            rec = run_round(engine=a.engine, strategy_path=strategy_path, state_dir=paths["state"],
                            engine_env=a.env, limit=a.limit, timeout_s=a.timeout,
                            seed_budget_s=a.seed_budget, allow_seed=not a.no_seed,
                            prev_targets=_pt, prev_record=_prev,
                            params=params_injected,
                            allow_last_run_params=not a.no_params_fallback,
                            mode=a.mode)
            rec["mode"] = a.mode
            if a.mode == "virtual":
                # 试跑仍不写 monitor 历史（上面那条纪律不变）；虚拟账本**默认也不写**，
                # 只有显式 `--virtual-commit` 才推进 —— 否则"点一下看看"会悄悄改账本。
                rec["virtual"] = _virtual_block(rec=rec, state_dir=paths["state"], root=root,
                                                interval=a.interval, initial_cash=a.virtual_cash,
                                                commit=bool(a.virtual_commit))
        finally:
            release_lock(paths["lock"])
        if a.json:
            print(json.dumps({"schema": 1, "ok": rec["ok"], "record": rec}, ensure_ascii=False, default=str))
        else:
            print(f"=== {rec['strategy']} · {rec['engine']} · bar {rec['bar']} · "
                  f"{'OK' if rec['ok'] else 'FAIL ' + str(rec['code'])} · 目标 {len(rec['targets'])} 只"
                  f"（触发 {rec['triggered']}） · {rec['ms']}ms ===")
        return 0 if rec["ok"] else 1

    acquire_lock(paths["lock"])
    _prev_status = read_json(paths["status"]) or {}
    # 重启/继续后 `rounds` 要接着上次的数（否则页面把"本轮数"读成"总轮数"，看起来像刚起步）
    # 2026-11-19 修：之前写成 `rounds=_base`，重启一次就把 1329 掉回 1305（只留 rounds_base）。
    _base = int(_prev_status.get("rounds_base") or 0)
    if _base <= 0:
        _base = _count_jsonl(paths["jsonl"])
    _rounds = max(_base, int(_prev_status.get("rounds") or 0))
    write_json_atomic(paths["status"], {
        **_prev_status,
        "schema": 1, "running": True, "pid": os.getpid(), "started_at": _iso_local(),
        "strategy": strategy_path.stem, "strategy_path": str(strategy_path),
        "engine": a.engine, "interval": a.interval, "root": str(root),
        "state_dir": str(paths["state"]), "rounds_base": _base, "rounds": _rounds,
        "consecutive_failures": int(_prev_status.get("consecutive_failures") or 0),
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
