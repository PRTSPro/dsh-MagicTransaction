# -*- coding: utf-8 -*-
r"""回测复算核验（recheck）—— 「同一策略 + 同一窗口」能不能复现出同一条回测？

缺陷单：**DEF-20261028-10**（回测可复现性：bars 快照不留档 + 同一窗口复算与
`decisions_final` 有 307 行信号不一致）。本模块是该单 acceptance 的载体：

| acceptance | 本模块怎么给 |
|:--|:--|
| 1) 回测产物留 bars 快照或**可复算的 raw 引用** | `run.json` 已记 `bars` / `bars_sha256`（全 64 位）+ `strategy_sha256` / `engine_sha256`；本模块用**同一装配入口**重物化 ⇒ 不必留实体也能逐字节对账。另输出**逐日 digest**（`bars_day_digest`）供以后跨时间比 |
| 2) 同一策略 + 同一窗口复算 ⇒ `signal` 逐位一致（或显式说明数据已变 + diff 清单） | 默认只比重物化哈希（秒级）；`--replay` 再用同一 `run_to_parquet` 重算 `signal` 与产物 `decisions_final.parquet` 逐位比，差异按 **(标的, 日)** 聚合点名 |
| 3) 复现脚本进门禁/回归 | `--self-test`（离线、可判红）+ `tests\test_recheck.py`（已登记 `tests\run_all.py` 的 SUITES ⇒ 门禁「策略层测试」域会跑） |

## 判别树（这就是本工具全部的输出语义）

| `bars_sha256` | `signal` | 结论 | rc |
|:--|:--|:--|:--|
| **相同** | **相同** | ✅ 完全可复现（数据版本未变 + 决策链路一致） | 0 |
| **相同** | **不同** | ❗**不是数据问题** ⇒ 查 `engine_sha256` / `strategy_sha256`（策略文件或引擎变了） | 1 |
| **不同** | 不同 | ❗**数据版本变了** ⇒ 用 diff 清单点名"哪几天、哪些标的"变了 | 1 |
| 不可判（缺 `bars_sha256` / 缺策略源码 / spec 不全 / `--replay` 该跑没跑） | — | ⚠️ **不可判**（**不许当一致**） | 1 |

只有第一行是 rc=0。「缺字段/没跑成」一律 rc=1 并在 `verdict.status="unverifiable"` 里点名原因 ——
本仓反复踩过"没有字段"被读成"字段说没问题"（DEF-20261022-08）。

## 为什么这是"同一条装配入口"

复算不复制任何 SQL：直接调 `sources.materialize_bars_*`（与 `pipeline.run_backtest_pipeline`
同一个函数），参数全部从产物反推（`run.json` + `metrics.json`），每一项都记在
`envelope.data.spec_origin` 里（值来自哪个文件），**可逐项审计**：

| spec 项 | 来源（优先级从高到低） |
|:--|:--|
| 区间 `start/end` | `run.json.start/end` |
| 域 + 频率 | `metrics.json.bars_source.source/freq` > `run.json.bars` 文件名（`bars.crypto.5m.parquet`） |
| 标的集 `universe` | `run.json.pool.members[].source`（= 该 run 的 universe spec 原文） |
| 逐日成分 | `metrics.json.bars_source.universe_mode`；`crypto_roll` 规则由 `crypto_pool.resolve_roll_universe` 按**同一规则**现算 |
| `allow_partial_day` | `metrics.json.bars_source.partial_tail_excluded`（记 True ⇒ 当时已排除当日残缺 bar） |
| 派生列 `cols` | `metrics.json.bars_source.extra_cols`（只在真开了才写） |
| 标的排除 `excl` | `metrics.json.bars_source.symbol_exclusion.declared` |
| `params` | `run.json.params`（= 该 run **实际生效**的 params，走 `apply_params_override`） |
| `weight_rebalance` | `metrics.json.weight_rebalance.enabled` > 策略 `CONFIG`（同 `pipeline` 的 pl > CONFIG > CONFIG.params） |

🔴 **`spec` 不全时不许判"数据变了"**：`metrics.json` 缺失（早期产物）或策略文件哈希已变
（`bars_warmup`/`crypto_columns` 声明在策略里 ⇒ 策略一变 bars 也会变）⇒ 重物化结果**不可归因**，
判 `unverifiable`，并给"两步定位"建议（见 `verdict.next_steps`）。

## 用法

```
python -m strategy.recheck --run <run 目录>                 # 只比 bars 哈希（秒级~分钟级）
python -m strategy.recheck --run <run 目录> --replay        # 再比 decisions_final.signal（逐位）
python -m strategy.recheck --run <run 目录> --json          # envelope schema=1（机器接口）
python -m strategy.recheck --run <run 目录> --json-out F    # 同上，写进文件
python -m strategy.recheck --self-test                      # 离线自测（含两条能变红的用例）
python apps\strategy\recheck.py --run <run 目录>             # 直接当脚本跑也行（自动按包导入）
```

可选：`--old-bars <bars.parquet>`（拿得到旧实体时做**内容级**逐日/逐标的 diff）、
`--vs-digest <recheck.json>`（与另一次 recheck 存的逐日 digest 比）、
`--work-dir DIR` / `--keep`（默认落 `_state\tmp` 并在结束后删除）。

## 退出码

`0` 一致（= 判别树第一行）｜`1` 不一致**或**不可判｜`2` bad_args（缺 run.json 等）。
`--json` 下同时给 `data.verdict.status`（`consistent|inconsistent|unverifiable`），
**rc 与人读路径同一判据**（cli 里"人读 rc=0、json 恒 0"的坑不再复现）。

## 边界（本模块**不**做什么，别当成已验证）

1. **不重跑引擎**：`signal` 由 Python 侧 `runner.run_to_parquet` 产出，是引擎的上游。
   本模块证明的是"**信号链路**可复现"，**成交/费用/权益**可复现性不在内
   （那需要重跑 `strategy.exe`，成本高一个量级，且要靠 `verify repro` 比 decisions）。
2. **manage（两遍）路径的 run 没有 `signal` 列**（`decisions_final` 是决策集）⇒
   `--replay` 只能 `skipped`，此时判 `unverifiable` 而不是绿（见 `verdict.status`）。
3. **旧实体没了就做不了内容级 diff**：`matcache` 缺省 `off`（DEF-20261026-16）⇒ 归档时
   `inputs\bars.*.parquet` 被 prune ⇒ 逐日内容 diff 退化为「形状 + 哈希 + 逐日 digest」。
   要内容级 diff：`--old-bars` 给一份旧实体，或以后打开 `ADATA_MAT_CACHE=pointer|link`。
4. **哈希相同 ⇒ 只证明"这份 bars 逐字节相同"**，不证明"库里的数据没被改过"（同窗口除外）。
   `lake` 快照号（`metrics.inputs.snapshot_before/after` vs 当前值）是**旁证**：
   它变了不代表这份 bars 变了（别的日期被写也会让快照号 +1），**只报不判**。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .errors import BadArgs, StrategyError
from .pipeline import REPO_ROOT, STRATEGY_EXE, _lake_snapshot
from .reports import _sha256_file

# 显示宽度：唯一实现 = `scripts/v2/宽度.py`（DEF-20261110-67）
_SV2 = Path(__file__).resolve().parents[2] / "scripts" / "v2"
if str(_SV2) not in sys.path:
    sys.path.insert(0, str(_SV2))
from 宽度 import disp_width as _disp_width, pad as _pad_by_width  # noqa: E402

SCHEMA = 1
COMMAND = "recheck"

#: 退出码（对齐 `apps\strategy\cli.py` 的 0/1/2/3 语义）
RC_OK = 0          # 判别树第一行：bars 哈希同 + （若要求）signal 同
RC_NOT_OK = 1      # 不一致 **或** 不可判（两者用 data.verdict.status 区分）
RC_BAD_ARGS = 2    # 用法/输入错误
RC_ERROR = 3       # 内部异常（与 CLI 兜底同码）

#: `sources.DOMAINS` 里**凡声明了 physical materialize 的域**，本模块必须能复算 ——
#: 自检 D 项拿它跟注册表现量对拍：新加一个域却没在这里接线 ⇒ 自检判红（否则静默漏判）。
REQUIRED_DOMAINS = ("ashare", "crypto", "fut", "etf")

#: `metrics.json.bars_source.source` → 域键（正本 = `sources.materialize_*` 的 meta）
_SOURCE_2_DOMAIN = {"lake": "ashare", "lake2": "ashare", "etf": "etf",
                    "crypto": "crypto", "fut": "fut"}

#: 域键 → 复算时用的 `bars` spec（`resolve_domain` 认的形态）
_DOMAIN_SPEC = {"ashare": "lake", "etf": "etf", "crypto": "crypto", "fut": "fut"}

_DAY_DIGEST_NOTE = ("逐日 digest = (行数, 标的数, sum(hash(ts_code,time,<已有值列>)))；"
                    "**同一 DuckDB 版本内可比**，跨版本 hash 实现可能变 ⇒ 只作跨时间粗比")

#: 逐日 digest 参与哈希的值列（按 bars 契约；文件里没有的列自动跳过）
_DIGEST_VALUE_COLS = ("close", "high", "low", "open", "vol", "amount")


# ══════════════════════════════════════════════════════════════════
# 小工具
# ══════════════════════════════════════════════════════════════════
def _setup_stdio() -> None:
    """stdout/stderr 强制 UTF-8（已知陷阱 #14：GBK 控制台打 `⇒`/中文会 UnicodeEncodeError）。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[attr-defined]
        except Exception:                                        # noqa: BLE001 —— 非 tty/已包装
            pass


def _dw(s: Any) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`，与 `cli._dw` 同源）。"""
    return _disp_width(str(s))


def _pad(s: Any, width: int, right: bool = False) -> str:
    """按显示宽度补空格（薄壳 → `宽度.pad`）。"""
    return _pad_by_width(str(s), width, ">" if right else "<")


def _num(v: Any) -> str:
    """数值千分位；None ⇒ —（硬性约定 3：数值带千分位）。"""
    return "—" if v is None else f"{int(v):,}"


def _short_sha(v: Any, n: int = 16) -> str:
    s = str(v or "")
    return (s[:n] + "…") if len(s) > n else (s or "—")


def _read_json(p: Path) -> tuple[Any, str | None]:
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, f"缺文件：{p}"
    except (OSError, json.JSONDecodeError) as e:
        return None, f"读不了 {p}：{type(e).__name__}: {e}"


@contextlib.contextmanager
def _quiet_stdout():
    """把**进程级 fd 1** 临时接到 fd 2（stderr）。

    为什么需要：DuckDB 的进度条由 C++ 直接写 fd 1（`100% ▕███…▏`），`contextlib.redirect_stdout`
    拦不住 ⇒ 在 `--json` 模式下它会**插在信封前面**，`json.loads(整段 stdout)` 直接解析失败
    （实测：本模块首次 e2e 就撞到）。装配/重放阶段的所有进度条一律改走 stderr，
    stdout 只留最终信封。
    """
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        saved = os.dup(1)
    except (OSError, ValueError, AttributeError):
        yield                       # 拿不到 fd（异常环境）⇒ 不重定向，别把功能搞挂
        return
    try:
        os.dup2(2, 1)
        yield
    finally:
        try:
            sys.stdout.flush()
        except Exception:           # noqa: BLE001
            pass
        os.dup2(saved, 1)
        os.close(saved)


# ══════════════════════════════════════════════════════════════════
# 1) 从产物反推 spec（fail-closed：缺什么就记进 problems，**不猜**）
# ══════════════════════════════════════════════════════════════════
@dataclass
class RunSpec:
    """一份 run 的复算 spec（全部来自产物，`spec_origin` 记每项来源）。"""

    run_dir: Path
    run: dict[str, Any]
    metrics: dict[str, Any]
    start: str = ""
    end: str = ""
    run_id: str = ""
    bars_basename: str = ""
    bars_sha256: str | None = None
    bars_meta: dict[str, Any] = field(default_factory=dict)
    domain_key: str | None = None
    spec: str | None = None
    freq: str | None = None
    universe: list[str] = field(default_factory=list)
    universe_mode: str = "union"
    allow_partial_day: bool = False
    extra_cols: list[str] | None = None
    excl: list[str] | None = None
    weight_rebalance: bool | None = None
    strategy_path: Path | None = None
    strategy_sha256: str | None = None
    engine_sha256: str | None = None
    lake: str | None = None
    snapshot_before: Any = None
    snapshot_after: Any = None
    problems: list[str] = field(default_factory=list)
    spec_origin: dict[str, str] = field(default_factory=dict)

    #: `decisions_final.parquet`（产物）
    @property
    def decisions_path(self) -> Path:
        return self.run_dir / "decisions_final.parquet"

    def to_json(self) -> dict[str, Any]:
        return {
            "run_dir": str(self.run_dir), "run_id": self.run_id,
            "start": self.start, "end": self.end,
            "bars": self.bars_basename, "bars_sha256": self.bars_sha256,
            "domain": self.domain_key, "spec": self.spec, "freq": self.freq,
            "universe": self.universe, "universe_mode": self.universe_mode,
            "allow_partial_day": self.allow_partial_day,
            "extra_cols": self.extra_cols, "excl": self.excl,
            "weight_rebalance": self.weight_rebalance,
            "strategy_file": (str(self.strategy_path) if self.strategy_path else None),
            "strategy_sha256": self.strategy_sha256,
            "engine_sha256": self.engine_sha256,
            "lake": self.lake,
            "snapshot_before": self.snapshot_before,
            "snapshot_after": self.snapshot_after,
            "problems": list(self.problems),
            "spec_origin": dict(self.spec_origin),
        }


def _spec_from_basename(name: str) -> tuple[str | None, str | None]:
    """`bars` 文件名 → (域键, 频率)。命名正本见 `sources.py`：

    · `bars.crypto.<freq>.parquet`（`sources.py:1004`）
    · `bars.fut.<freq>.<tag>.parquet`（`sources.py:1488`）
    · `bars.<freq>.parquet`（A股 `sources.py:1862` / ETF `sources.py:2008` —— **同名**，
      两者只能靠 `metrics.bars_source.source` 区分，故本函数对这一族返回 (None, freq)）
    """
    b = str(name or "")
    if not b.endswith(".parquet"):
        return None, None
    parts = b[: -len(".parquet")].split(".")
    if len(parts) >= 4 and parts[0] == "bars" and parts[1] == "crypto":
        return "crypto", parts[2]
    if len(parts) >= 4 and parts[0] == "bars" and parts[1] == "fut":
        return "fut", parts[2]
    if len(parts) == 3 and parts[0] == "bars":
        return None, parts[1]
    return None, None


def load_run_spec(run_dir: str | os.PathLike) -> RunSpec:
    """读 run 目录 → `RunSpec`。**缺 run.json ⇒ bad_args**；其余缺失记 problems（不猜）。"""
    rd = Path(run_dir)
    if not rd.is_dir():
        raise BadArgs(f"--run 指向的不是目录：{rd}")
    run, err = _read_json(rd / "run.json")
    if err:
        raise BadArgs(f"{err}（复算必须以 run.json 为凭据：没有它就没有 bars_sha256/区间/策略）")
    if not isinstance(run, dict):
        raise BadArgs(f"run.json 不是对象：{rd / 'run.json'}")
    met, _merr = _read_json(rd / "metrics.json")
    met = met if isinstance(met, dict) else {}
    bs = met.get("bars_source") if isinstance(met.get("bars_source"), dict) else {}

    s = RunSpec(run_dir=rd, run=run, metrics=met, bars_meta=dict(bs))
    s.run_id = str(run.get("run_id") or rd.name)
    s.start = str(run.get("start") or "")
    s.end = str(run.get("end") or "")
    s.bars_basename = str(run.get("bars") or "")
    s.bars_sha256 = (str(run["bars_sha256"]) if run.get("bars_sha256") else None)
    s.strategy_sha256 = (str(run["strategy_sha256"]) if run.get("strategy_sha256") else None)
    s.engine_sha256 = (str(run["engine_sha256"]) if run.get("engine_sha256") else None)
    s.spec_origin["start/end"] = "run.json"
    s.spec_origin["bars_sha256"] = "run.json"

    # ---- 策略源码（策略源码里也声明了 bars_warmup / crypto_columns ⇒ 它也进 spec）----
    sp = run.get("strategy_file")
    if sp and Path(str(sp)).exists():
        s.strategy_path = Path(str(sp))
    else:
        # 回退：按 run.json.strategy（basename）在 examples 下找同名文件（旧产物可能没记绝对路径）
        base = str(run.get("strategy") or "")
        cand = REPO_ROOT / "apps" / "strategy" / "examples"
        hit = next((p for p in cand.rglob(base) if p.is_file()), None) if base else None
        s.strategy_path = hit
        s.spec_origin["strategy_file"] = ("run.json.strategy_file" if sp
                                          else "按 run.json.strategy 在 examples 下反查（文件名可能重名）")
    if s.strategy_path is None:
        s.problems.append(f"找不到策略源码（run.json.strategy_file={sp!r}）⇒ 参数声明与装配不可复核")

    # ---- 区间 ----
    if not (len(s.start) == 8 and s.start.isdigit() and len(s.end) == 8 and s.end.isdigit()):
        s.problems.append(f"run.json 缺合法区间：start={s.start!r} end={s.end!r}")

    # ---- 域 / 频率：metrics.bars_source > 文件名 ----
    f_dom, f_freq = _spec_from_basename(s.bars_basename)
    src = str(bs.get("source") or "")
    m_dom = _SOURCE_2_DOMAIN.get(src)
    if m_dom:
        s.domain_key = m_dom
        s.spec_origin["domain"] = "metrics.json.bars_source.source"
    elif f_dom:
        s.domain_key = f_dom
        s.spec_origin["domain"] = "run.json.bars 文件名"
    if s.domain_key is None:
        s.problems.append(
            f"判不出资产域（bars={s.bars_basename!r}、bars_source.source={src!r}）："
            f"本模块只复算 {list(REQUIRED_DOMAINS)} 的 lake/事实层装配；"
            f"显式 parquet 快照路径（`--bars <文件>`）无装配入口可重放")
    if bs.get("freq"):
        s.freq = str(bs["freq"])
        s.spec_origin["freq"] = "metrics.json.bars_source.freq"
    elif f_freq:
        s.freq = str(f_freq)
        s.spec_origin["freq"] = "run.json.bars 文件名"
    if s.domain_key:
        s.spec = (f"{_DOMAIN_SPEC[s.domain_key]}:{s.freq}"
                  if s.domain_key in ("crypto", "fut") else _DOMAIN_SPEC[s.domain_key])
        if s.domain_key in ("crypto", "fut") and not s.freq:
            s.problems.append(f"域 {s.domain_key} 需要频率（bars={s.bars_basename!r}），"
                              f"metrics.json.bars_source.freq 缺失")

    # ---- 标的集：run.json.pool.members[].source 就是该 run 的 universe spec 原文 ----
    pool = run.get("pool") if isinstance(run.get("pool"), dict) else {}
    mem = pool.get("members") or []
    s.universe = [str(m.get("source")) for m in mem if isinstance(m, dict) and m.get("source")]
    if s.universe:
        s.spec_origin["universe"] = "run.json.pool.members[].source"
    else:
        s.problems.append("run.json.pool.members 为空 ⇒ 标的集只能回落到策略 CONFIG（可能与本 run 不同）")
    # universe_mode：metrics 记的可能是 "all"（crypto:ALL 的全池标记，不是物化参数）
    um = str(bs.get("universe_mode") or "")
    s.universe_mode = "daily" if um == "daily" else "union"
    s.spec_origin["universe_mode"] = ("metrics.json.bars_source.universe_mode"
                                      if um else "缺省 union")
    # ---- 尾部/派生列/排除（都只在"真开过"时才写在产物里）----
    if "partial_tail_excluded" in bs:
        s.allow_partial_day = not bool(bs.get("partial_tail_excluded"))
        s.spec_origin["allow_partial_day"] = "metrics.json.bars_source.partial_tail_excluded"
    if bs.get("extra_cols"):
        s.extra_cols = list(bs["extra_cols"])
        s.spec_origin["extra_cols"] = "metrics.json.bars_source.extra_cols"
    se = bs.get("symbol_exclusion") if isinstance(bs.get("symbol_exclusion"), dict) else {}
    if se.get("declared"):
        s.excl = list(se["declared"])
        s.spec_origin["excl"] = "metrics.json.bars_source.symbol_exclusion.declared"
    wr = met.get("weight_rebalance")
    if isinstance(wr, dict) and "enabled" in wr:
        s.weight_rebalance = bool(wr.get("enabled"))
        s.spec_origin["weight_rebalance"] = "metrics.json.weight_rebalance.enabled"
    # ---- lake 快照（旁证，只报不判）----
    inp = met.get("inputs") if isinstance(met.get("inputs"), dict) else {}
    s.lake = inp.get("lake")
    s.snapshot_before = inp.get("snapshot_before")
    s.snapshot_after = inp.get("snapshot_after")

    if not s.bars_sha256:
        s.problems.append("run.json 缺 bars_sha256 ⇒ **无对照物**，本 run 的 bars 不可核"
                          "（早期产物；`reports.py:1018` 在删文件**之前**算，缺它说明产物本身不全）")
    return s


# ══════════════════════════════════════════════════════════════════
# 2) 重物化（同一装配入口 = `sources.materialize_bars_*`）
# ══════════════════════════════════════════════════════════════════
def materialize_same_as_run(spec: RunSpec, work_dir: Path) -> tuple[str, dict]:
    r"""用**与回测同一个装配函数**重物化 bars；参数 = `RunSpec`（全部来自产物）。

    参数对照（逐条与 `pipeline.py` 的调用点同源，改那边必须同步这里）：
      · crypto ← `pipeline.py:1718`（freq/codes/intervals/universe_mode/allow_partial_day/cols/excl）
      · fut    ← `pipeline.py:1817`（freq/codes）
      · etf    ← `pipeline.py:1852`（universe_mode）
      · ashare ← `pipeline.py:1864`（universe_mode）
    """
    from .loader import apply_params_override, load
    from .sources import resolve_domain

    if spec.spec is None:
        raise BadArgs(f"spec 不全，无法重物化（problems={spec.problems}）")
    dom = resolve_domain(spec.spec)
    if dom is None or dom.materialize is None:
        raise BadArgs(f"域 {spec.spec!r} 没有装配入口（resolve_domain → {dom}）")
    if spec.strategy_path is None:
        raise BadArgs("找不到策略源码，无法重建装配上下文（bars_warmup/crypto_columns 声明在策略里）")
    strat = load(str(spec.strategy_path))
    # run.json.params = 该 run **实际生效**的 params（`_emit_report(params=strat.params)`）
    # ⇒ 作为 params_override 写回 CONFIG["params"] 本体（loader.apply_params_override 的口径）
    apply_params_override(strat, spec.run.get("params") or {})
    # universe 覆盖（`pipeline.py:1297` 同一处）：让 crypto 的标的集/池解析与本 run 同源
    if spec.universe:
        strat.config["universe"] = list(spec.universe)
    period = (spec.start, spec.end)
    k = dom.key
    if k == "crypto":
        from .crypto_pool import resolve_roll_universe
        roll = resolve_roll_universe(strat.config.get("universe") or [], spec.start, spec.end)
        return dom.materialize(
            strat, work_dir, period=period, freq=dom.freq_of(spec.spec),
            codes=(list(roll["codes"]) if roll else None),
            intervals=(roll["intervals"] if roll else None),
            universe_mode=("daily" if roll else "union"),
            universe_roll=(roll["meta"] if roll else None),
            allow_partial_day=spec.allow_partial_day,
            cols=spec.extra_cols, excl=spec.excl)
    if k == "fut":
        return dom.materialize(strat, work_dir, period=period, freq=dom.freq_of(spec.spec))
    if k in ("ashare", "etf"):
        return dom.materialize(strat, work_dir, period=period, universe_mode=spec.universe_mode)
    raise BadArgs(f"域 {k!r} 没有接线（REQUIRED_DOMAINS={list(REQUIRED_DOMAINS)}）")


# ══════════════════════════════════════════════════════════════════
# 3) diff：键级（逐日/逐标的）+ 形状 + 逐日 digest
# ══════════════════════════════════════════════════════════════════
def _duck(tmp: Path | None = None):
    """只读比较用的 DuckDB 连接（**限内存 + 溢写**：已知约定 8，禁无界扫描）。"""
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='3GB'")
    if tmp is not None:
        tmp.mkdir(parents=True, exist_ok=True)
        con.execute(f"SET temp_directory='{str(tmp).replace(chr(39), chr(39) * 2)}'")
    return con


def _q(p: Any) -> str:
    return "'" + str(p).replace("'", "''") + "'"


def _keyed_diff(a_path: Any, b_path: Any, *, value_col: str | None = "signal",
                top: int = 20, examples: int = 5, tmp: Path | None = None) -> dict:
    r"""按 `(ts_code, time)` 比两份 parquet（`a` = 记录侧、`b` = 重算侧）。

    判据三层（与 `verify.repro` 的"多重集而非逐行对齐"同精神）：
      ① 行数；② 键集差（只在 a / 只在 b）；③ 共同键上的 `value_col` 取值差
         （`IS DISTINCT FROM` —— NULL 与 NULL 视为相同，NULL 与 0 视为不同）。
    另给 `by_day` / `by_symbol` 聚合（这就是缺陷单要的"点名哪几天、哪些标的"）。
    """
    con = _duck(tmp)
    try:
        vexpr = "NULL" if value_col is None else str(value_col)
        base_a = (f"SELECT ts_code, CAST(time AS VARCHAR) AS t, {vexpr} AS v "
                  f"FROM read_parquet({_q(a_path)})")
        base_b = (f"SELECT ts_code, CAST(time AS VARCHAR) AS t, {vexpr} AS v "
                  f"FROM read_parquet({_q(b_path)})")
        a_rows, b_rows = (con.execute(f"SELECT count(*) FROM ({base_a})").fetchone()[0],
                          con.execute(f"SELECT count(*) FROM ({base_b})").fetchone()[0])
        con.execute(f"CREATE VIEW a AS {base_a}")
        con.execute(f"CREATE VIEW b AS {base_b}")
        if value_col is None:
            con.execute("CREATE VIEW j AS SELECT a.ts_code AS ca, a.t AS ta, b.ts_code AS cb, "
                        "b.t AS tb FROM a FULL OUTER JOIN b ON a.ts_code = b.ts_code AND a.t = b.t")
            only_a = con.execute("SELECT count(*) FROM j WHERE cb IS NULL").fetchone()[0]
            only_b = con.execute("SELECT count(*) FROM j WHERE ca IS NULL").fetchone()[0]
            v_diff = 0
        else:
            con.execute(
                "CREATE VIEW j AS SELECT a.ts_code AS ca, a.t AS ta, a.v AS va, "
                "b.ts_code AS cb, b.t AS tb, b.v AS vb "
                "FROM a FULL OUTER JOIN b ON a.ts_code = b.ts_code AND a.t = b.t")
            only_a = con.execute("SELECT count(*) FROM j WHERE cb IS NULL").fetchone()[0]
            only_b = con.execute("SELECT count(*) FROM j WHERE ca IS NULL").fetchone()[0]
            v_diff = con.execute("SELECT count(*) FROM j WHERE ca IS NOT NULL AND cb IS NOT NULL "
                                 "AND va IS DISTINCT FROM vb").fetchone()[0]
        # 聚合（只在有差异时算，省一次扫）
        by_day: list[dict] = []
        by_sym: list[dict] = []
        ex: list[dict] = []
        if only_a or only_b or v_diff:
            def _agg(keyexpr: str) -> list[dict]:
                rows = con.execute(f"""
                    SELECT {keyexpr} AS k,
                           count(*) FILTER (WHERE ca IS NULL) AS only_recomputed,
                           count(*) FILTER (WHERE cb IS NULL) AS only_recorded,
                           count(*) FILTER (WHERE ca IS NOT NULL AND cb IS NOT NULL
                                             AND va IS DISTINCT FROM vb) AS value_diff
                    FROM j
                    WHERE ca IS NULL OR cb IS NULL
                       OR (va IS DISTINCT FROM vb)
                    GROUP BY 1 ORDER BY (only_recomputed + only_recorded) DESC, 1
                    LIMIT {int(top)}""").fetchall()
                return [{"key": r[0], "only_recomputed": int(r[1]),
                         "only_recorded": int(r[2]), "value_diff": int(r[3])} for r in rows]
            by_day = _agg("replace(substr(coalesce(ta, tb), 1, 10), '-', '')")
            by_sym = _agg("coalesce(ca, cb)")
            ex = [{"ts_code": r[0], "time": r[1], "recorded": r[2], "recomputed": r[3]}
                  for r in con.execute(f"""
                    SELECT coalesce(ca, cb), coalesce(ta, tb), va, vb FROM j
                    WHERE ca IS NULL OR cb IS NULL OR (va IS DISTINCT FROM vb)
                    ORDER BY coalesce(ca, cb), coalesce(ta, tb) LIMIT {int(examples)}""").fetchall()]
        return {
            "rows_recorded": int(a_rows), "rows_recomputed": int(b_rows),
            "only_recorded": int(only_a), "only_recomputed": int(only_b),
            "value_diff": int(v_diff),
            "value_col": value_col,
            "equal": (only_a == 0 and only_b == 0 and v_diff == 0 and a_rows == b_rows),
            "by_day": by_day, "by_symbol": by_sym, "examples": ex,
            "top_n": int(top),
        }
    finally:
        con.close()


def day_digest(bars_path: Any, *, tmp: Path | None = None) -> list[dict]:
    """逐日 digest（(行数, 标的数, sum_hash)）—— 归档进 recheck.json 供以后跨时间比。

    `sum(hash(...))` 与行序无关（换序不改 digest），且逐值敏感（任何一根 bar 变了它变）。
    **只对文件里存在的那几列算**（`_DIGEST_VALUE_COLS` 的子集）⇒ digest 只在**同域同 schema**
    的两份 bars 之间可比（这本来就是使用场景：同一 run 的重算 vs 重算）。
    """
    con = _duck(tmp)
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet({_q(bars_path)})").fetchall()]
        use = [c for c in _DIGEST_VALUE_COLS if c in cols]
        expr = ", ".join(["ts_code", "CAST(time AS VARCHAR)"] + use)
        rows = con.execute(f"""
            SELECT replace(substr(CAST(time AS VARCHAR), 1, 10), '-', '') AS d,
                   count(*) AS n, count(DISTINCT ts_code) AS c,
                   CAST(sum(hash({expr})) AS VARCHAR) AS h
            FROM read_parquet({_q(bars_path)})
            GROUP BY 1 ORDER BY 1""").fetchall()
        return [{"day": r[0], "rows": int(r[1]), "codes": int(r[2]), "hash": str(r[3])}
                for r in rows]
    finally:
        con.close()


def digest_diff(old: list[dict], new: list[dict], *, top: int = 20) -> dict:
    """两份逐日 digest 的差 → 点名**哪些天**变了（缺/多/内容变）。"""
    mo = {str(r.get("day")): r for r in (old or [])}
    mn = {str(r.get("day")): r for r in (new or [])}
    changed: list[dict] = []
    for d in sorted(set(mo) | set(mn)):
        o, n = mo.get(d), mn.get(d)
        if o is None:
            changed.append({"day": d, "kind": "only_new", "rows": n.get("rows"),
                            "codes": n.get("codes")})
        elif n is None:
            changed.append({"day": d, "kind": "only_old", "rows": o.get("rows"),
                            "codes": o.get("codes")})
        elif (str(o.get("hash")) != str(n.get("hash")) or o.get("rows") != n.get("rows")
              or o.get("codes") != n.get("codes")):
            changed.append({"day": d, "kind": "content",
                            "rows_recorded": o.get("rows"), "rows_recomputed": n.get("rows"),
                            "codes_recorded": o.get("codes"), "codes_recomputed": n.get("codes")})
    return {"days_recorded": len(mo), "days_recomputed": len(mn),
            "changed_n": len(changed), "changed": changed[:int(top)],
            "equal": not changed, "note": _DAY_DIGEST_NOTE}


# ══════════════════════════════════════════════════════════════════
# 4) 重放 decisions（`--replay`）：同一 `runner.run_to_parquet` 重算 signal
# ══════════════════════════════════════════════════════════════════
def _clip_window(df, start: str, end: str):
    r"""按 `[start, end]` 裁决策（**逐字同语义** `pipeline.py` 的 `_clip` 闭包）。

    两处细节都不能改：① 日期格式归一（去横线后比字典序，防 `2024-01-01` 与 `20240101` 失配）；
    ② 裁剪是幂等 no-op 当快照=窗口（预热区间不进引擎）。
    """
    import pandas as pd

    if not start and not end:
        return df
    ts = df["time"].astype(str).str[:10].str.replace("-", "", regex=False)
    m = pd.Series(True, index=df.index)
    if start:
        m &= ts >= str(start).replace("-", "")
    if end:
        m &= ts <= str(end).replace("-", "")
    return df.loc[m].reset_index(drop=True)


def replay_signals(spec: RunSpec, bars_path: Any, work_dir: Path) -> tuple[str, dict]:
    r"""用同一 `runner.run_to_parquet` 在**重物化的 bars** 上重算 signal 并裁窗口。

    与 `pipeline.py:2060~2090`（单遍路径）同一顺序：`run_to_parquet` → 按 `[start, end]`
    裁剪（幂等 no-op 当快照=窗口）。**引擎不参与** —— `signal` 在引擎上游，本步骤只验信号链路。
    """
    import pandas as pd

    from .loader import apply_params_override, load
    from .runner import run_to_parquet
    from .sources import lake_ind_sql, resolve_domain

    if spec.spec is None:
        raise BadArgs("spec 不全，无法重放")
    dom = resolve_domain(spec.spec)
    if dom is None:
        raise BadArgs(f"域 {spec.spec!r} 无法解析")
    if spec.strategy_path is None:
        raise BadArgs("找不到策略源码，无法重放 signal")
    strat = load(str(spec.strategy_path))
    apply_params_override(strat, spec.run.get("params") or {})
    if spec.universe:
        strat.config["universe"] = list(spec.universe)
    # ind：A股/ETF 单遍路径用 fin_sql 视图（`pipeline.py:1880`）；加密/期货无 ind
    ind_sql = lake_ind_sql(strat) if dom.key in ("ashare", "etf") else None
    dec = work_dir / "decisions.parquet"
    info = run_to_parquet(
        strat, bars_path, dec, ind=None, ind_sql=ind_sql,
        allow_short=dom.allow_short,
        tmp_dir=work_dir / "tmp",
        # DEF-20261022-18：目标权重日频再平衡 —— 取该 run 的生效值（metrics 记的），
        # 缺记录时按 pipeline 同一套优先级回落（None ⇒ 读 CONFIG）
        weight_rebalance=bool(spec.weight_rebalance))
    # 单遍路径决策裁剪（`pipeline.py` 的 `_clip` 闭包，逐字同语义 ⇒ 抽成 `_clip_window` 可单测）
    df = pd.read_parquet(dec)
    df = _clip_window(df, spec.start, spec.end)
    out = work_dir / "decisions_window.parquet"
    df.to_parquet(out)
    return str(out), {"rows": int(len(df)), "signal_seconds": info.get("seconds"),
                      "weight_rebalance": bool(spec.weight_rebalance),
                      "ind_sql": bool(ind_sql)}


def _has_col(path: Any, col: str) -> bool:
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet({_q(path)})").fetchall()]
        return col in cols
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════
# 5) 判别树（纯函数 —— 自检直接打这张表）
# ══════════════════════════════════════════════════════════════════
def decide(*, bars_equal: bool | None, bars_problems: list[str] | None = None,
           replay_requested: bool = False, replay_state: str = "absent",
           replay_equal: bool | None = None, replay_skip_reason: str = "",
           strategy_equal: bool | None = None, engine_equal: bool | None = None,
           lake_changed: bool | None = None) -> dict:
    r"""把三层事实映射成 `(status, tree, headline, next_steps)` —— **纯函数，无 IO**。

    `replay_state`：`absent`（没要求）｜`ok`（跑了，看 `replay_equal`）｜`skipped`（跑了没跑成）。
    """
    probs = list(bars_problems or [])
    steps: list[str] = []
    if bars_equal is None:
        head = "不可判：重物化没能与产物比出哈希"
        if probs:
            head += "（" + "；".join(probs[:3]) + "）"
        return {"status": "unverifiable", "tree": "no_reproducible_spec",
                "headline": head,
                "next_steps": steps + [
                    "补 `metrics.json`（`bars_source` 段给出域/频率/尾部口径/派生列）",
                    "策略源码丢了就放回原路径（`run.json.strategy` 记了文件名）—— "
                    "`bars_warmup`/`crypto_columns` 声明在策略里，缺它就无法重建装配上下文",
                    "或 `--old-bars <bars.parquet>` 直接比实体",
                    "**不许**把本状态当一致：没有对照物 = 没验过"],
                "rc": RC_NOT_OK}

    if bars_equal:
        if not replay_requested:
            return {"status": "consistent", "tree": "sha_only",
                    "headline": "✅ bars 逐字节一致（数据版本未变）；未要求 --replay，"
                                "signal 层未验",
                    "next_steps": ["要连 signal 一起判就加 `--replay`（多一次信号 SQL，秒~分钟级）",
                                   "hash 相同只证明这份 bars 相同；库里其它日期是否被改看 lake 快照旁证"],
                    "rc": RC_OK}
        if replay_state != "ok":
            return {"status": "unverifiable", "tree": "replay_skipped",
                    "headline": "⚠️ bars 一致，但 `--replay` 没跑成 ⇒ signal 层未验（不许当一致）"
                                + (f"：{replay_skip_reason}" if replay_skip_reason else ""),
                    "next_steps": [f"原因：{replay_skip_reason or '未知'}",
                                   "manage（两遍）路径的 decisions_final 无 `signal` 列 ⇒ "
                                   "signal 层只能用 `verify repro` 比决策集，或改用单遍策略复算"],
                    "rc": RC_NOT_OK}
        if replay_equal:
            # ⚠️ 策略/引擎哈希变了却仍逐位一致 ⇒ 必须点出来（否则"完全可复现"会被误读成
            #    "同一份代码"）。实测例：crypto_magic_r1_b 只改了权重（signal 不受权重影响）
            #    ⇒ strategy_sha256 不同、signal 3,479,040 行仍逐位相同。
            caveat = ""
            if strategy_equal is False:
                caveat = ("（注意：`strategy_sha256` 已变 —— 本轮 signal 与产物仍逐位一致，"
                          "说明改动未影响信号；但**复现凭据已不是同一份代码**，"
                          "成交/权重口径不可据此视为相同）")
            elif engine_equal is False:
                caveat = ("（注意：`engine_sha256` 已变 —— signal 在引擎上游故一致；"
                          "成交/费用/权益不可比）")
            return {"status": "consistent", "tree": "sha_and_signal",
                    "headline": "✅ 完全可复现：bars 逐字节一致 **且** decisions 的 signal 逐位一致"
                                + caveat,
                    "next_steps": ["本 run 的读数可按「同数据、同代码」引用" if not caveat
                                   else "读数可按「同数据」引用；代码侧见上面的 caveat",
                                   "仍未验：成交/费用/权益（需重跑引擎，本工具不覆盖）"],
                    "rc": RC_OK}
        # bars 同 & signal 不同 ⇒ **不是数据问题**
        if strategy_equal is False:
            why = "策略文件哈希已变（`strategy_sha256` 不同）⇒ 差异归因于策略代码"
        elif engine_equal is False:
            why = "引擎哈希已变（`engine_sha256` 不同）⇒ 差异归因于引擎/参数装配"
        else:
            why = ("策略与引擎哈希都一致 ⇒ 差异来自复算上下文（params/universe/ind/"
                   "weight_rebalance 等装配项）—— 逐项核 `spec_origin`")
        return {"status": "inconsistent", "tree": "not_data_problem",
                "headline": f"❗bars 逐字节一致但 signal 不同 ⇒ **不是数据问题**：{why}",
                "next_steps": ["核 `strategy_sha256` / `engine_sha256`（本 envelope 的 checks 段已比）",
                               "确认产物与复算用的 params/universe 一致（看 spec_origin）",
                               "若两条哈希都同 ⇒ 差异在装配口径，需人定位（本工具已给出逐日/逐标的清单）"],
                "rc": RC_NOT_OK}
    # bars 不同
    if probs:
        return {"status": "unverifiable", "tree": "spec_incomplete",
                "headline": "⚠️ bars 哈希不同，但 spec 不全 ⇒ 不可归因（可能是数据变了，"
                            "也可能是本工具重建的 spec 与原 run 不同）",
                "next_steps": ["先消掉 problems：" + "；".join(probs[:3]),
                               "判别法：用同一 spec 再跑一次**新的** run —— 新 run 的 "
                               "`bars_sha256` 若等于本工具的重算值 ⇒ 数据变了；"
                               "若等于产物记录值 ⇒ 本工具 spec 有误"],
                "rc": RC_NOT_OK}
    steps = ["看 `checks.bars.diff.by_day` / `by_symbol`：那就是「哪几天、哪些标的」变了",
             "加 `--replay`：signal 的逐日差异能直接量出「数据变化影响了多少决策」",
             "要内容级 diff 得有一份旧实体（`--old-bars`），或此后开 "
             "`ADATA_MAT_CACHE=pointer|link`"]
    if lake_changed:
        steps.append("旁证：lake 快照号在 run 之后变过（`checks.lake`）—— 与「这份 bars 变没变」"
                     "是两件事，但可解释「数据被重灌」的来源")
    return {"status": "inconsistent", "tree": "data_version_changed",
            "headline": "❗bars 哈希不同 ⇒ **数据版本变了**（同一窗口重物化得不到同一份字节）",
            "next_steps": steps, "rc": RC_NOT_OK}


def _digest_of(obj: Any) -> list[dict] | None:
    """从"上一次 recheck 的 JSON"里挖出逐日 digest 列表（容忍几种常见包装）。

    收的形态（**都实测过**，别的形态 ⇒ None，不猜）：
      · 裸列表 `[{day,rows,codes,hash}, …]`
      · `--json-out` 写出的**完整 envelope**：`{schema,ok,command,data:{checks:{bars:{digest:[…]}}}}`
      · `data` 块本身：`{checks:{bars:{digest:[…]}}}`
      · 只存了 digest 的瘦形态：`{digest:[…]}` / `{bars_day_digest:[…]}`
    """
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict):
        for k in ("bars_day_digest", "digest", "bars", "checks", "data"):
            if k in obj:
                got = _digest_of(obj[k])
                if got:
                    return got
    return None


# ══════════════════════════════════════════════════════════════════
# 6) 主流程
# ══════════════════════════════════════════════════════════════════
def recheck_run(run_dir: str | os.PathLike, *, replay: bool = False,
                work_dir: str | os.PathLike | None = None, keep: bool = False,
                old_bars: str | os.PathLike | None = None,
                vs_digest: dict | list | None = None,
                materializer: Callable[[RunSpec, Path], tuple[str, dict]] | None = None,
                spec: RunSpec | None = None) -> dict:
    r"""复算核验一份 run → envelope 的 `data` 块（`main` 负责包壳与 rc）。

    `materializer` 可注入（**自测用**：不连库，写一份确定性的合成 parquet）——
    缺省走 `materialize_same_as_run`（真湖）。
    """
    t0 = time.time()
    sp = spec or load_run_spec(run_dir)
    rd = sp.run_dir
    mk = materializer or materialize_same_as_run

    # ---- 工作目录（默认 `_state\tmp\recheck_*`，跑完删；pipeline 的 B8 同款落点）----
    tmp_owned = False
    if work_dir is None:
        work = REPO_ROOT / "_state" / "tmp" / f"recheck_{sp.run_id}_{os.getpid()}_{int(t0)}"
        tmp_owned = True
    else:
        work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)

    data: dict[str, Any] = {
        "schema": SCHEMA, "kind": "recheck",
        "run": {"dir": str(rd), "run_id": sp.run_id,
                "created_at": (sp.run.get("created_at") or None),
                "strategy": sp.run.get("strategy"), "start": sp.start, "end": sp.end,
                "mode": sp.run.get("mode")},
        "spec": sp.to_json(),
        "checks": {}, "replay": None, "limits": [],
        "work_dir": str(work), "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    checks = data["checks"]

    # ---- ① 静态指纹：策略 / 引擎（只比，不改任何东西）----
    cur_strat = (_sha256_file(str(sp.strategy_path))
                 if sp.strategy_path and sp.strategy_path.exists() else None)
    checks["strategy"] = {
        "path": (str(sp.strategy_path) if sp.strategy_path else None),
        "sha256_recorded": sp.strategy_sha256, "sha256_current": cur_strat,
        "equal": (None if (sp.strategy_sha256 is None or cur_strat is None)
                  else sp.strategy_sha256 == cur_strat),
        "note": "策略源码变了 ⇒ bars（bars_warmup/crypto_columns）与 signal 都可能变，"
                "复算结果就不该与产物相同",
    }
    exe = Path(str(os.environ.get("STRATEGY_EXE") or STRATEGY_EXE))
    cur_exe = _sha256_file(str(exe)) if exe.exists() else None
    checks["engine"] = {
        "path": str(exe),
        "sha256_recorded": sp.engine_sha256, "sha256_current": cur_exe,
        "equal": (None if (sp.engine_sha256 is None or cur_exe is None)
                  else sp.engine_sha256 == cur_exe),
        "note": "引擎只管成交/费用；signal 与它无关（signal 在 Python 侧）",
    }

    # ---- ② lake 快照旁证（只报不判）----
    try:
        cur_lake = _lake_snapshot(sp.lake) if sp.lake else {"probe": "none", "snapshot_id": None}
    except Exception as e:                                  # noqa: BLE001 —— 探测失败不阻断
        cur_lake = {"probe": "error", "snapshot_id": None, "error": f"{type(e).__name__}: {e}"}
    checks["lake"] = {
        "lake": sp.lake, "probe": cur_lake.get("probe"),
        "snapshot_before": sp.snapshot_before, "snapshot_after": sp.snapshot_after,
        "snapshot_now": cur_lake.get("snapshot_id"),
        "changed_since_run": (None if cur_lake.get("snapshot_id") is None
                              or sp.snapshot_after is None
                              else int(cur_lake["snapshot_id"]) != int(sp.snapshot_after)),
        "error": cur_lake.get("error"),
        "note": "快照号变过 ≠ 这份 bars 变过（别的日期被写也会 +1）—— 只报不判",
    }

    # ---- ③ 重物化 + 哈希比对（核心判据）----
    bars_equal: bool | None = None
    bars_block: dict[str, Any] = {
        "recorded_sha256": sp.bars_sha256, "recomputed_sha256": None,
        "equal": None, "shape_equal": None,
        "recorded": {"rows": sp.bars_meta.get("rows"), "codes": sp.bars_meta.get("codes"),
                     "time_min": sp.bars_meta.get("time_min"),
                     "time_max": sp.bars_meta.get("time_max")},
        "recomputed": None, "diff": None, "digest": None,
    }
    problems = list(sp.problems)
    if sp.spec is None or sp.strategy_path is None or not sp.bars_sha256:
        # 连"重物化"都做不了 ⇒ 直接 wrap 进 unverifiable（不猜、不当一致）
        bars_block["error"] = "spec 不全，跳过重物化"
    else:
        try:
            # 装配阶段会打 DuckDB 进度条（C++ 直写 fd 1）⇒ 全接到 stderr，保 stdout 干净
            with _quiet_stdout():
                bars_path, meta = mk(sp, work)
            rec = _sha256_file(bars_path)
            bars_block["recomputed_sha256"] = rec
            bars_block["path"] = str(bars_path)
            bars_block["recomputed"] = {
                "rows": (meta or {}).get("rows"), "codes": (meta or {}).get("codes"),
                "time_min": (meta or {}).get("time_min"),
                "time_max": (meta or {}).get("time_max"),
                "source": (meta or {}).get("source"),
            }
            if (meta or {}).get("sha256") and meta["sha256"] != rec:
                # 装配器自报的 sha 与磁盘字节不一致 ⇒ 装配层有 bug，不许静默
                problems.append(f"装配 meta.sha256 与文件字节不一致（{meta['sha256'][:12]}… vs "
                                f"{rec[:12]}…）—— 装配层自身不自洽")
            bars_equal = (rec == sp.bars_sha256)
            bars_block["equal"] = bars_equal
            r_rec, n_rec = bars_block["recorded"], bars_block["recomputed"]
            bars_block["shape_equal"] = all(
                r_rec[k] is not None and n_rec.get(k) is not None and r_rec[k] == n_rec[k]
                for k in ("rows", "codes", "time_min", "time_max"))
            # 逐日 digest（进产物，供以后跨时间比；也给"哪几天"一个可核的锚）
            try:
                with _quiet_stdout():
                    bars_block["digest"] = day_digest(bars_path, tmp=work / "dbtmp")
            except Exception as e:                          # noqa: BLE001 —— digest 失败不阻断
                bars_block["digest_error"] = f"{type(e).__name__}: {e}"
            # diff：有旧实体就做内容级；没有就只能给形状 + digest
            ref = None
            if old_bars:
                ref = Path(old_bars)
                bars_block["diff_source"] = "explicit(--old-bars)"
            elif (rd / "inputs" / sp.bars_basename).is_file():
                ref = rd / "inputs" / sp.bars_basename
                bars_block["diff_source"] = "run 目录内的旧实体(inputs/)"
            if ref is not None and ref.is_file():
                try:
                    with _quiet_stdout():
                        bars_block["diff"] = _keyed_diff(ref, bars_path, value_col="close",
                                                         tmp=work / "dbtmp")
                except Exception as e:                      # noqa: BLE001
                    bars_block["diff_error"] = f"{type(e).__name__}: {e}"
            elif not bars_equal:
                bars_block["diff_scope"] = "no_reference_bytes"
                bars_block["diff_note"] = (
                    "旧 bars 实体已不在（`metrics.inputs_pruned` 记着归档时被删；matcache 缺省 off）"
                    "⇒ 做不了逐值 diff。本 envelope 存了**重算侧**逐日 digest（`digest`），"
                    "可 `--vs-digest` 与另一次 recheck 比；要内容级 diff 请 `--old-bars`。")
        except BadArgs as e:
            bars_block["error"] = f"bad_args: {e.message}"
            problems.append(f"重物化失败：{e.message}")
        except Exception as e:                              # noqa: BLE001 —— 装配异常不吞
            bars_block["error"] = f"{type(e).__name__}: {e}"
            problems.append(f"重物化异常：{type(e).__name__}: {e}")
    checks["bars"] = bars_block

    # ---- ③b 与另一次 recheck 的逐日 digest 比 ----
    if vs_digest is not None:
        old_dg = _digest_of(vs_digest)
        new_dg = bars_block.get("digest") or []
        if old_dg is None:
            checks["digest_vs"] = {"error": "--vs-digest 里没找到逐日 digest 列表"
                                            "（期望 {…}/data/checks/bars/digest）"}
        else:
            try:
                checks["digest_vs"] = digest_diff(old_dg, new_dg)
            except Exception as e:                          # noqa: BLE001
                checks["digest_vs"] = {"error": f"{type(e).__name__}: {e}"}

    # ---- ④ 可选：重放 signal ----
    replay_equal: bool | None = None
    replay_state = "absent"
    skip_reason = ""
    if replay:
        rep: dict[str, Any] = {"requested": True, "status": "skipped"}
        dec = sp.decisions_path
        if not dec.is_file():
            skip_reason = f"产物缺 decisions_final.parquet（{dec}）"
        elif sp.spec is None or sp.strategy_path is None:
            skip_reason = "spec/策略源码不全，无法重放"
        elif bars_block.get("path") is None:
            skip_reason = f"重物化没成功（{bars_block.get('error') or '未知'}）"
        elif not _has_col(dec, "signal"):
            skip_reason = ("decisions_final 无 `signal` 列（manage/两遍路径写的是决策集）"
                           "⇒ 无对照物，signal 层不可判")
        else:
            try:
                with _quiet_stdout():
                    rp, rinfo = replay_signals(sp, bars_block["path"], work)
                    diff = _keyed_diff(dec, rp, value_col="signal", tmp=work / "dbtmp")
                replay_equal = diff["equal"]
                replay_state = "ok"
                rep = {"requested": True, "status": "ok", "recomputed": rp,
                       "info": rinfo, "diff": diff}
            except BadArgs as e:
                skip_reason = f"bad_args: {e.message}"
            except Exception as e:                          # noqa: BLE001
                skip_reason = f"{type(e).__name__}: {e}"
        if replay_state != "ok":
            rep["reason"] = skip_reason
        data["replay"] = rep
        # 保存 signal diff 的逐日清单（"数据变化影响了哪几天"）
        if replay_state == "ok":
            data["replay"]["by_day"] = data["replay"]["diff"]["by_day"]

    # ---- ⑤ 判别树 ----
    v = decide(bars_equal=bars_equal, bars_problems=problems,
               replay_requested=replay, replay_state=replay_state,
               replay_equal=replay_equal, replay_skip_reason=skip_reason,
               strategy_equal=checks["strategy"]["equal"],
               engine_equal=checks["engine"]["equal"],
               lake_changed=checks["lake"]["changed_since_run"])
    data["problems"] = problems
    data["verdict"] = v

    # ---- ⑥ 边界（明确写出"本工具没验什么"，避免假绿）----
    data["limits"] = [
        "不重跑引擎：验的是**信号链路**，成交/费用/权益不在内",
        "hash 相同只证明这份 bars 逐字节相同，不证明库里其它日期没被改（看 lake 快照旁证）",
        "旧 bars 实体不在时做不了逐值 diff（退化到形状 + 逐日 digest）",
        _DAY_DIGEST_NOTE,
    ]
    data["elapsed_sec"] = round(time.time() - t0, 1)
    data["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    if tmp_owned and not keep:
        try:
            shutil.rmtree(work, ignore_errors=True)
            data["work_dir_removed"] = True
        except OSError as e:
            data["work_dir_removed"] = f"{type(e).__name__}: {e}"
    return data


# ══════════════════════════════════════════════════════════════════
# 7) 人读视图（与 `--json` 同一份 data）
# ══════════════════════════════════════════════════════════════════
def render_text(data: dict) -> str:
    """人读表格（中文按显示宽度对齐；数值带千分位）。"""
    run = data.get("run") or {}
    spec = data.get("spec") or {}
    checks = data.get("checks") or {}
    v = data.get("verdict") or {}
    L: list[str] = []
    L.append("回测复算核验  recheck（schema=1）")
    L.append(f"  run     {run.get('run_id')}")
    L.append(f"  策略    {run.get('strategy')}   区间 {run.get('start')} ~ {run.get('end')}"
             f"   域 {spec.get('domain')}   频率 {spec.get('freq') or '—'}")
    L.append(f"  标的    {len(spec.get('universe') or [])} 个来源"
             f"（{', '.join((spec.get('universe') or [])[:2])}{'…' if len(spec.get('universe') or []) > 2 else ''}）")
    L.append("")
    rows: list[tuple[str, str, str, str]] = []

    def _mark(ok: Any) -> str:
        return "✅ 一致" if ok is True else ("❌ 不同" if ok is False else "— 不可判")

    b = checks.get("bars") or {}
    rows.append(("bars_sha256", _short_sha(b.get("recorded_sha256")),
                 _short_sha(b.get("recomputed_sha256")), _mark(b.get("equal"))))
    rrec, nrec = (b.get("recorded") or {}), (b.get("recomputed") or {})
    rows.append(("bars 形状",
                 f"{_num(rrec.get('rows'))} 行 / {rrec.get('codes') or '—'} 只",
                 f"{_num(nrec.get('rows'))} 行 / {nrec.get('codes') or '—'} 只",
                 _mark(b.get("shape_equal"))))
    s = checks.get("strategy") or {}
    rows.append(("strategy_sha256", _short_sha(s.get("sha256_recorded")),
                 _short_sha(s.get("sha256_current")), _mark(s.get("equal"))))
    e = checks.get("engine") or {}
    rows.append(("engine_sha256", _short_sha(e.get("sha256_recorded")),
                 _short_sha(e.get("sha256_current")), _mark(e.get("equal"))))
    lk = checks.get("lake") or {}
    rows.append(("lake 快照", f"{lk.get('snapshot_after')}（run 时）",
                 f"{lk.get('snapshot_now')}（当前）",
                 ("✅ 未变" if lk.get("changed_since_run") is False
                  else ("⚠️ 变过（旁证）" if lk.get("changed_since_run") else "— 不可判"))))
    w1 = max(_dw(r[0]) for r in rows)
    w2 = max(_dw(r[1]) for r in rows)
    w3 = max(_dw(r[2]) for r in rows)
    L.append(f"  {_pad('判据', w1)}  {_pad('记录值', w2)}  {_pad('重算值', w3)}  结论")
    L.append(f"  {'─' * w1}  {'─' * w2}  {'─' * w3}  {'─' * 12}")
    for k, a, c, m in rows:
        L.append(f"  {_pad(k, w1)}  {_pad(a, w2)}  {_pad(c, w3)}  {m}")
    L.append("")

    rep = data.get("replay")
    if rep is not None:
        L.append("  --replay（signal 逐位）")
        if rep.get("status") == "ok":
            d = rep.get("diff") or {}
            L.append(f"    行数  记录 {_num(d.get('rows_recorded'))} / 重算 "
                     f"{_num(d.get('rows_recomputed'))}")
            L.append(f"    键集  只在记录侧 {_num(d.get('only_recorded'))} 行 / "
                     f"只在重算侧 {_num(d.get('only_recomputed'))} 行")
            L.append(f"    signal 取值差 {_num(d.get('value_diff'))} 行"
                     f" ⇒ {'✅ 逐位一致' if d.get('equal') else '❌ 不一致'}")
            if not d.get("equal"):
                for r in (d.get("by_day") or [])[:5]:
                    L.append(f"      {r['key']}  只记录 {r['only_recorded']} / "
                             f"只重算 {r['only_recomputed']} / 值差 {r['value_diff']}")
                for r in (d.get("by_symbol") or [])[:5]:
                    L.append(f"      {r['key']:<14} 只记录 {r['only_recorded']} / "
                             f"只重算 {r['only_recomputed']} / 值差 {r['value_diff']}")
        else:
            L.append(f"    ⚠️ 未跑成：{rep.get('reason')}")
        L.append("")

    dg = checks.get("digest_vs")
    if dg:
        L.append(f"  逐日 digest 对比：{'✅ 全同' if dg.get('equal') else '❌ %d 天不同' % dg.get('changed_n', 0)}"
                 f"（记录 {dg.get('days_recorded')} 天 / 重算 {dg.get('days_recomputed')} 天）")
        for c in (dg.get("changed") or [])[:8]:
            L.append(f"    {c.get('day')}  {c.get('kind')}")
        L.append("")

    if data.get("problems"):
        L.append("  问题（spec 完整性 / 装配异常）")
        for p in data["problems"]:
            L.append(f"    · {p}")
        L.append("")
    _bd = (b.get("diff") or {})
    if _bd.get("by_day") or _bd.get("by_symbol"):
        L.append(f"  bars 逐日/逐标的 diff（旧实体 vs 重算，值列 {_bd.get('value_col')}）")
        for r in (_bd.get("by_day") or [])[:8]:
            L.append(f"    {r['key']}  只旧 {_num(r['only_recorded'])} / 只新 "
                     f"{_num(r['only_recomputed'])} / 值差 {_num(r['value_diff'])}")
        for r in (_bd.get("by_symbol") or [])[:8]:
            L.append(f"    {_pad(r['key'], 14)} 只旧 {_num(r['only_recorded'])} / 只新 "
                     f"{_num(r['only_recomputed'])} / 值差 {_num(r['value_diff'])}")
        L.append("")

    L.append(f"  ⇒ {v.get('status', '').upper()}：{v.get('headline')}")
    for st in (v.get("next_steps") or [])[:4]:
        L.append(f"     · {st}")
    if data.get("limits"):
        L.append("  本工具没验什么：")
        for x in data["limits"][:4]:
            L.append(f"     · {x}")
    L.append(f"  （{data.get('elapsed_sec')}s）")
    return "\n".join(L)


# ══════════════════════════════════════════════════════════════════
# 8) CLI
# ══════════════════════════════════════════════════════════════════
USAGE = r"""recheck —— 回测复算核验（DEF-20261028-10）

用法：
  python -m strategy.recheck --run <run 目录> [--replay] [--json] [--json-out F]
                             [--old-bars P] [--vs-digest F] [--work-dir D] [--keep]
  python -m strategy.recheck --self-test

判据（判别树）：
  bars_sha256 同 + signal 同 ⇒ 完全可复现（rc=0）
  bars_sha256 同 + signal 异 ⇒ **不是数据问题**（查 strategy/engine sha，rc=1）
  bars_sha256 异            ⇒ **数据版本变了**（diff 点名哪几天/哪些标的，rc=1）
  缺对照物/没跑成           ⇒ 不可判（rc=1，**不许当一致**）
"""


def _parse(argv: list[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {"run": "", "json": False, "json_out": "", "replay": False,
                            "old_bars": "", "vs_digest": "", "work_dir": "", "keep": False,
                            "self_test": False, "help": False}
    i = 0
    while i < len(argv):
        k = argv[i]
        if k in ("-h", "--help"):
            opts["help"] = True
            i += 1
        elif k == "--run":
            if i + 1 >= len(argv):
                raise BadArgs("--run 缺少值")
            opts["run"] = argv[i + 1]
            i += 2
        elif k in ("--json-out", "--old-bars", "--vs-digest", "--work-dir"):
            if i + 1 >= len(argv):
                raise BadArgs(f"{k} 缺少值")
            opts[{"--json-out": "json_out", "--old-bars": "old_bars",
                  "--vs-digest": "vs_digest", "--work-dir": "work_dir"}[k]] = argv[i + 1]
            i += 2
        elif k == "--json":
            opts["json"] = True
            i += 1
        elif k == "--replay":
            opts["replay"] = True
            i += 1
        elif k == "--keep":
            opts["keep"] = True
            i += 1
        elif k == "--self-test":
            opts["self_test"] = True
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}（--help 看用法）")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}（run 目录用 --run 给）")
    return opts


def _envelope_ok(data: dict) -> dict:
    return {"schema": SCHEMA, "ok": True, "command": COMMAND, "data": data}


def _envelope_err(code: str, msg: str) -> dict:
    return {"schema": SCHEMA, "ok": False, "command": COMMAND,
            "error": {"code": code, "message": msg}}


def main(argv: list[str] | None = None) -> int:
    _setup_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        opts = _parse(argv)
        if opts["help"]:
            print(USAGE)
            return RC_OK
        if opts["self_test"]:
            return _self_test()
        if not opts["run"]:
            raise BadArgs("缺少 --run <run 目录>（--help 看用法）")
        vsd = None
        if opts["vs_digest"]:
            raw, err = _read_json(Path(opts["vs_digest"]))
            if err:
                raise BadArgs(f"--vs-digest {err}")
            # 兼容两种形态：recheck envelope 全文，或裸 data 块
            vsd = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        data = recheck_run(opts["run"], replay=bool(opts["replay"]),
                           work_dir=(opts["work_dir"] or None), keep=bool(opts["keep"]),
                           old_bars=(opts["old_bars"] or None), vs_digest=vsd)
        rc = (data.get("verdict") or {}).get("rc")
        # ⚠️ 不能写 `rc or RC_NOT_OK`：rc=0 是**假值**，会把「一致」翻成 1
        #（本仓踩过同款：`funding_rate=0.0` 被 `or` 吞掉，见 pipeline 的注释）
        rc = RC_NOT_OK if rc is None else int(rc)
        env = _envelope_ok(data)
        if opts["json_out"]:
            outp = Path(opts["json_out"])
            outp.parent.mkdir(parents=True, exist_ok=True)
            outp.write_text(json.dumps(env, ensure_ascii=False, indent=1), encoding="utf-8")
        if as_json:
            print(json.dumps(env, ensure_ascii=False))
        else:
            print(render_text(data))
        return rc
    except BadArgs as e:
        if as_json:
            print(json.dumps(_envelope_err("bad_args", e.message), ensure_ascii=False))
        else:
            print(f"[bad_args] {e.message}", file=sys.stderr)
        return RC_BAD_ARGS
    except StrategyError as e:
        if as_json:
            print(json.dumps(_envelope_err(e.code, e.message), ensure_ascii=False))
        else:
            print(f"[{e.code}] {e.message}", file=sys.stderr)
        return RC_NOT_OK
    except Exception as e:                                  # noqa: BLE001 —— 兜底同 cli
        if as_json:
            print(json.dumps(_envelope_err("error", f"{type(e).__name__}: {e}"),
                             ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return RC_ERROR


# ══════════════════════════════════════════════════════════════════
# 9) 自测（离线、确定性；**含两条能变红的用例**）
# ══════════════════════════════════════════════════════════════════
def _write_parquet(path: Path, rows: list[tuple]) -> str:
    """写一份 `(ts_code, time, signal, close)` 小 parquet，返回 sha256。

    🔴 **不用 `executemany`**：门禁「反模式扫描」对它是**棘轮**（DuckLake 上 4320 行 157s、
    且可能静默不落库 —— 已知陷阱 5），新增即红。夹具也不破例：这里走
    `pd.DataFrame → duckdb.register → COPY`（一次批量，无逐行往返）。
    """
    import duckdb
    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(list(rows), columns=["ts_code", "time", "signal", "close"])
    df["time"] = pd.to_datetime(df["time"])
    con = duckdb.connect(":memory:")
    try:
        con.register("t", df)
        con.execute(f"COPY (SELECT ts_code, time, signal, close FROM t ORDER BY ts_code, time) "
                    f"TO {_q(path)} (FORMAT PARQUET)")
    finally:
        con.close()
    return _sha256_file(str(path))


def _mk_run_dir(base: Path, *, bars_sha: str | None, metrics: dict, bars_name: str,
                strategy_src: str, decisions_rows: list[tuple] | None = None,
                strategy_sha: str | None = None) -> Path:
    """造一份最小可核的 run 目录（自测夹具）。"""
    rd = base / "run"
    rd.mkdir(parents=True, exist_ok=True)
    strat = base / "demo_strategy.py"
    strat.write_text(strategy_src, encoding="utf-8")
    st = strategy_sha if strategy_sha is not None else _sha256_file(str(strat))
    run = {"strategy": strat.name, "strategy_file": str(strat), "strategy_sha256": st,
           "start": "20260101", "end": "20260102", "mode": "full",
           "bars": bars_name, "bars_sha256": bars_sha,
           "engine": "strategy.exe", "engine_sha256": None,
           "fill_mode": "next_open", "capital": 100000.0,
           "params": {"p1": 1}, "pool": {"members": [{"source": "crypto:AAAUSDT,BBBUSDT"}]},
           "run_id": "demo_run", "created_at": "2026-11-01 10:00:00"}
    (rd / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    if metrics is not None:
        (rd / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    if decisions_rows is not None:
        _write_parquet(rd / "decisions_final.parquet", decisions_rows)
    return rd


def _stub_materializer(rows: list[tuple]) -> Callable[[Any, Path], tuple[str, dict]]:
    """自测用的假装配器：把**确定性合成数据**写成 `bars.crypto.5m.parquet`（不连库）。"""
    def _m(spec: Any, work: Path) -> tuple[str, dict]:
        out = Path(work) / "inputs" / "bars.crypto.5m.parquet"
        _write_parquet(out, rows)
        import duckdb
        con = duckdb.connect(":memory:")
        try:
            n, c, mn, mx = con.execute(
                f"SELECT count(*), count(DISTINCT ts_code), min(CAST(time AS VARCHAR)), "
                f"max(CAST(time AS VARCHAR)) FROM read_parquet({_q(out)})").fetchone()
        finally:
            con.close()
        return str(out), {"source": "crypto", "rows": int(n), "codes": int(c),
                          "time_min": mn, "time_max": mx, "sha256": _sha256_file(str(out))}
    return _m


def _self_test() -> int:
    """模块自测（合成数据；不连库、不写产物区）。rc=0 全过 / 1 有失败。"""
    import tempfile
    from datetime import datetime

    ok = True
    n_pass = n_fail = 0

    def chk(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, n_pass, n_fail
        if cond:
            n_pass += 1
        else:
            n_fail += 1
        ok = ok and cond
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))

    print("recheck 自测：")
    base = Path(tempfile.mkdtemp(prefix="_adata_recheck_"))
    try:
        # ---------- 夹具：合成 bars（2 只 × 2026-01-01/02 × 2 根 = 8 行） ----------
        def _rows(day2: bool = True, sym2: bool = True) -> list[tuple]:
            d1, d2 = datetime(2026, 1, 1, 0, 0), datetime(2026, 1, 1, 0, 5)
            d3, d4 = datetime(2026, 1, 2, 0, 0), datetime(2026, 1, 2, 0, 5)
            out = [("AAAUSDT", d1, 0, 1.0), ("AAAUSDT", d2, 0, 1.1)]
            if sym2:
                out += [("BBBUSDT", d1, 0, 2.0), ("BBBUSDT", d2, 0, 2.1)]
            if day2:
                out += [("AAAUSDT", d3, 0, 1.2), ("AAAUSDT", d4, 0, 1.3)]
                if sym2:
                    out += [("BBBUSDT", d3, 0, 2.2), ("BBBUSDT", d4, 0, 2.3)]
            return out

        def _metrics(sha: str, rows: int, codes: int, tmin: str, tmax: str) -> dict:
            return {"bars_source": {"source": "crypto", "freq": "5m", "rows": rows,
                                    "codes": codes, "time_min": tmin, "time_max": tmax,
                                    "partial_tail_excluded": True, "sha256": sha},
                    "inputs": {"lake": "crypto", "snapshot_before": 100,
                               "snapshot_after": 100}}

        # 预先算出"正常"那份 bars 的 sha（用同一个写入函数 ⇒ 与假装配器字节同源）
        ref_path = base / "ref_bars.parquet"
        ref_sha = _write_parquet(ref_path, _rows())
        base_met = _metrics(ref_sha, 8, 2, "2026-01-01 00:00:00", "2026-01-02 00:05:00")

        # ---------- ①「正常 run ⇒ 一致 rc=0」（同哈希） ----------
        d1 = base / "c1"
        rd = _mk_run_dir(d1, bars_sha=ref_sha, metrics=base_met,
                         bars_name="bars.crypto.5m.parquet", strategy_src="# demo\n")
        data = recheck_run(rd, materializer=_stub_materializer(_rows()),
                           spec=load_run_spec(rd))
        chk("①正常 run ⇒ status=consistent / rc=0",
            data["verdict"]["status"] == "consistent" and data["verdict"]["rc"] == 0,
            data["verdict"])
        chk("①bars.equal=true 且 shape_equal=true",
            data["checks"]["bars"]["equal"] is True
            and data["checks"]["bars"]["shape_equal"] is True,
            data["checks"]["bars"])

        # ---------- ②「篡改 run.json 的 bars_sha256 ⇒ 必须判不一致 rc=1」 ----------
        d2 = base / "c2"
        tampered = "0" * 64
        met_t = _metrics(tampered, 8, 2, "2026-01-01 00:00:00", "2026-01-02 00:05:00")
        rd2 = _mk_run_dir(d2, bars_sha=tampered, metrics=met_t,
                          bars_name="bars.crypto.5m.parquet", strategy_src="# demo\n")
        data2 = recheck_run(rd2, materializer=_stub_materializer(_rows()),
                            spec=load_run_spec(rd2))
        chk("②篡改 bars_sha256 ⇒ status=inconsistent / rc=1",
            data2["verdict"]["status"] == "inconsistent" and data2["verdict"]["rc"] == 1,
            data2["verdict"])
        chk("②判成「数据版本变了」分支（不是「不可判」）",
            data2["verdict"]["tree"] == "data_version_changed", data2["verdict"]["tree"])

        # ---------- ③ 内容级 diff：缺一天 + 少一只 ⇒ by_day/by_symbol 点名 ----------
        d3 = base / "c3"
        rd3 = _mk_run_dir(d3, bars_sha=ref_sha, metrics=base_met,
                          bars_name="bars.crypto.5m.parquet", strategy_src="# demo\n")
        data3 = recheck_run(rd3, materializer=_stub_materializer(_rows(day2=False, sym2=False)),
                            spec=load_run_spec(rd3), old_bars=ref_path)
        bd = (data3["checks"]["bars"]["diff"] or {})
        days = {r["key"] for r in (bd.get("by_day") or [])}
        syms = {r["key"] for r in (bd.get("by_symbol") or [])}
        chk("③内容 diff 点名缺的那天 20260102", "20260102" in days, days)
        chk("③内容 diff 点名缺的那只 BBBUSDT", "BBBUSDT" in syms, syms)
        chk("③diff 判不等且 rc=1",
            bd.get("equal") is False and data3["verdict"]["rc"] == 1, bd.get("equal"))

        # ---------- ④ 缺 bars_sha256 ⇒ 不可判（**不许**当一致） ----------
        d4 = base / "c4"
        rd4 = _mk_run_dir(d4, bars_sha=None, metrics=base_met,
                          bars_name="bars.crypto.5m.parquet", strategy_src="# demo\n")
        data4 = recheck_run(rd4, materializer=_stub_materializer(_rows()),
                            spec=load_run_spec(rd4))
        chk("④缺 bars_sha256 ⇒ status=unverifiable / rc=1",
            data4["verdict"]["status"] == "unverifiable" and data4["verdict"]["rc"] == 1,
            data4["verdict"])

        # ---------- ⑤ 缺 run.json ⇒ bad_args rc=2 ----------
        d5 = base / "c5"
        d5.mkdir(parents=True, exist_ok=True)
        try:
            load_run_spec(d5)
            chk("⑤缺 run.json ⇒ BadArgs", False, "没抛异常")
        except BadArgs:
            chk("⑤缺 run.json ⇒ BadArgs（main 里映射 rc=2）", True)
        import contextlib
        import io
        _buf5 = io.StringIO()
        with contextlib.redirect_stdout(_buf5):
            _rc5 = main(["--run", str(d5), "--json"])
        chk("⑤main 对缺 run.json 返回 rc=2", _rc5 == 2, _rc5)
        _e5 = json.loads(_buf5.getvalue().strip().splitlines()[-1])
        chk("⑤错误 envelope: ok=false / error.code=bad_args",
            _e5["ok"] is False and _e5["error"]["code"] == "bad_args", _e5)

        # ---------- ⑥ signal 层：同哈希 + signal 同 ⇒ 完全可复现 ----------
        dec_rows = [("AAAUSDT", datetime(2026, 1, 1, 0, 0), 0, 1.0),
                    ("BBBUSDT", datetime(2026, 1, 2, 0, 0), 1, 2.0)]
        d6 = base / "c6"
        rd6 = _mk_run_dir(d6, bars_sha=ref_sha, metrics=base_met,
                          bars_name="bars.crypto.5m.parquet", strategy_src="# demo\n",
                          decisions_rows=dec_rows)
        v = decide(bars_equal=True, replay_requested=True, replay_state="ok",
                   replay_equal=True, strategy_equal=True, engine_equal=True)
        chk("⑥判别树：bars 同 + signal 同 ⇒ consistent/rc=0",
            v["status"] == "consistent" and v["tree"] == "sha_and_signal" and v["rc"] == 0, v)
        chk("⑥全绿时不带 caveat", "注意" not in v["headline"], v["headline"])
        v = decide(bars_equal=True, replay_requested=True, replay_state="ok",
                   replay_equal=True, strategy_equal=False, engine_equal=True)
        chk("⑥signal 同但策略哈希变了 ⇒ 仍 rc=0，但 headline 必须点出「不是同一份代码」",
            v["rc"] == 0 and "strategy_sha256" in v["headline"]
            and "同一份代码" in v["headline"], v["headline"])
        # ---- ⑦ bars 同 + signal 异 ⇒ **不是数据问题** ----
        v = decide(bars_equal=True, replay_requested=True, replay_state="ok",
                   replay_equal=False, strategy_equal=True, engine_equal=False)
        chk("⑦判别树：bars 同 + signal 异 ⇒ not_data_problem/rc=1 且归因引擎",
            v["status"] == "inconsistent" and v["tree"] == "not_data_problem"
            and v["rc"] == 1 and "引擎" in v["headline"], v)
        v = decide(bars_equal=True, replay_requested=True, replay_state="ok",
                   replay_equal=False, strategy_equal=False, engine_equal=True)
        chk("⑦判别树：策略哈希变了 ⇒ 归因策略", "策略" in v["headline"], v["headline"])
        # ---- ⑧ 要了 --replay 却没跑成 ⇒ 不可判（不许绿） ----
        v = decide(bars_equal=True, replay_requested=True, replay_state="skipped",
                   replay_skip_reason="decisions_final 无 signal 列")
        chk("⑧--replay 没跑成 ⇒ unverifiable/rc=1（不许当一致）",
            v["status"] == "unverifiable" and v["rc"] == 1, v)
        # ---- ⑨ 没要 replay ⇒ sha_only（rc=0 但明说 signal 未验） ----
        v = decide(bars_equal=True, replay_requested=False)
        chk("⑨只比哈希 ⇒ sha_only/rc=0 且 headline 说明 signal 未验",
            v["tree"] == "sha_only" and v["rc"] == 0 and "signal 层未验" in v["headline"], v)
        # ---- ⑩ 缺对照物 ⇒ no_reproducible_spec ----
        v = decide(bars_equal=None, bars_problems=["run.json 缺 bars_sha256"])
        chk("⑩无对照物 ⇒ no_reproducible_spec/rc=1",
            v["tree"] == "no_reproducible_spec" and v["rc"] == 1, v)

        # ---------- ⑪ 真跑一次 signal 比对（同数据 ⇒ 必须 0 差） ----------
        rp1 = base / "sig_a.parquet"
        _write_parquet(rp1, dec_rows)
        rp2 = base / "sig_b.parquet"
        _write_parquet(rp2, dec_rows)
        dd = _keyed_diff(str(rp1), str(rp2), value_col="signal")
        chk("⑪同决策文件自比 ⇒ equal=true / 0 差",
            dd["equal"] is True and dd["only_recorded"] == 0 and dd["value_diff"] == 0, dd)
        # 篡改一行 signal ⇒ 必须点名到 (标的, 日)
        bad = list(dec_rows)
        bad[1] = (bad[1][0], bad[1][1], 0, bad[1][3])       # signal 1 → 0
        rp3 = base / "sig_c.parquet"
        _write_parquet(rp3, bad)
        dd2 = _keyed_diff(str(rp1), str(rp3), value_col="signal")
        chk("⑪signal 改一行 ⇒ value_diff=1 且 by_symbol 点名 BBBUSDT",
            dd2["value_diff"] == 1 and dd2["equal"] is False
            and {r["key"] for r in dd2["by_symbol"]} == {"BBBUSDT"}, dd2)

        # ---------- ⑫ 逐日 digest：改一天 ⇒ digest_diff 只点名那一天 ----------
        dg_a = day_digest(str(ref_path))
        alt = _rows()
        alt[-1] = (alt[-1][0], alt[-1][1], 0, 2.4)           # 改 2026-01-02 最后一根的 close
        rp4 = base / "alt_bars.parquet"
        _write_parquet(rp4, alt)
        dg_b = day_digest(str(rp4))
        dgd = digest_diff(dg_a, dg_b)
        chk("⑫digest 改一天 ⇒ changed_n=1 且点名 20260102",
            dgd["changed_n"] == 1 and dgd["changed"][0]["day"] == "20260102", dgd)
        chk("⑫digest 自比 ⇒ equal=true", digest_diff(dg_a, dg_a)["equal"] is True)
        # 🔴 这条是 e2e 现场抓出来的 bug：`--vs-digest` 拿的是 `--json-out` 写出的**完整
        #    envelope**（digest 在 data.checks.bars.digest），旧解析只认顶层 `digest`/`bars`
        #    ⇒ 印出「记录 0 天 / 重算 305 天」的假差。钉住三种形态。
        chk("⑫_digest_of 能从 --json-out 完整 envelope 挖出 digest",
            _digest_of({"schema": 1, "ok": True,
                        "data": {"checks": {"bars": {"digest": dg_a}}}}) == dg_a)
        chk("⑫_digest_of 收裸 list / 瘦形态 {digest:[…]}",
            _digest_of(dg_a) == dg_a and _digest_of({"digest": dg_a}) == dg_a)
        chk("⑫_digest_of 认不出 ⇒ None（不猜、不返回空列表冒充）",
            _digest_of({"foo": 1}) is None and _digest_of({}) is None)

        # ---------- ⑬ 域覆盖漂移闸（新加域没接线 ⇒ 红） ----------
        from . import sources as _S
        missing = [k for k in getattr(_S, "DOMAINS", {})
                   if getattr(_S.DOMAINS[k], "materialize", None) is not None
                   and k not in REQUIRED_DOMAINS]
        chk("⑬sources.DOMAINS 里每个有装配入口的域都在 REQUIRED_DOMAINS", not missing,
            f"未接线的域：{missing}（新域请在本模块 materialize_same_as_run 里加分支）")

        # ---------- ⑭ envelope 形状 ----------
        env = _envelope_ok(data)
        s = json.dumps(env, ensure_ascii=False)
        back = json.loads(s)
        chk("⑭envelope: schema=1 / ok=true / command=recheck / data 在",
            back["schema"] == 1 and back["ok"] is True
            and back["command"] == "recheck" and isinstance(back["data"], dict))
        chk("⑭envelope 可 JSON 往返（无 NaN/Infinity 之类）",
            json.dumps(back, ensure_ascii=False) == s)
        chk("⑭错误 envelope: ok=false + error.code=bad_args",
            _envelope_err("bad_args", "x")["error"]["code"] == "bad_args")
        # 人读视图不许抛（中文字段齐全时）
        try:
            txt = render_text(data)
            chk("⑭人读视图可渲染且含判据名", "bars_sha256" in txt and "⇒" in txt)
        except Exception as e:                              # noqa: BLE001
            chk("⑭人读视图可渲染", False, f"{type(e).__name__}: {e}")

        # ---------- ⑮ 窗口裁剪（`_clip_window`，与 pipeline 的 `_clip` 同语义） ----------
        import pandas as pd
        _df = pd.DataFrame({"time": pd.to_datetime(["2025-12-30 00:00", "2026-01-01 00:00",
                                                   "2026-01-02 23:55", "2026-01-03 00:00"]),
                            "signal": [0, 1, 1, 0]})
        _c = _clip_window(_df, "20260101", "20260102")
        chk("⑮裁剪：端点含、窗外剔、行序不变",
            list(_c["signal"]) == [1, 1] and len(_c) == 2, _c.to_dict("list"))
        chk("⑮裁剪：横线/无横线两种写法结果相同",
            _clip_window(_df, "2026-01-01", "2026-01-02")["signal"].tolist()
            == _c["signal"].tolist())
        chk("⑮起止都不给 ⇒ 原样返回（快照=窗口时是 no-op）",
            len(_clip_window(_df, "", "")) == 4)

        # ---------- ⑯ stdout 纯净闸：DuckDB 进度条必须被赶到 stderr ----------
        # 这个 bug 是 e2e 现场抓到的：C++ 直写 fd 1 ⇒ `--json` 的信封前面多出一行进度条，
        # `json.loads(整段 stdout)` 解析失败。判据在**子进程**里做（stdout 是管道，st_ino 可比）。
        import subprocess
        _code = "\n".join([
            "import os, sys",
            f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})",
            "from strategy.recheck import _quiet_stdout",
            "os.write(1, b'MARK_FD1\\n')",
            "with _quiet_stdout():",
            "    os.write(1, b'MARK_INSIDE\\n')",
            "print('AFTER')"])
        try:
            _p = subprocess.run([sys.executable, "-c", _code], capture_output=True,
                                text=True, encoding="utf-8", timeout=120)
            chk("⑯_quiet_stdout：上下文内的 fd1 写入落到 stderr（stdout 只剩信封）",
                "MARK_INSIDE" not in _p.stdout and "MARK_INSIDE" in _p.stderr
                and "MARK_FD1" in _p.stdout and "AFTER" in _p.stdout,
                (repr(_p.stdout[:120]), repr(_p.stderr[:200])))
        except Exception as e:                              # noqa: BLE001
            chk("⑯_quiet_stdout 子进程验证", False, f"{type(e).__name__}: {e}")

        # ---------- ⑰ --json 输出可解析（机器接口契约） ----------
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["--run", str(rd), "--json"])
        out = json.loads(buf.getvalue().strip().splitlines()[-1])
        chk("⑰--json 输出合法 envelope 且 rc 与 verdict 一致",
            out["schema"] == 1 and out["ok"] is True
            and rc == out["data"]["verdict"]["rc"], (rc, out.get("ok")))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"结果：PASS={n_pass} FAIL={n_fail}")
    return 0 if ok else 1


if __name__ == "__main__":
    # 直接当脚本跑（`python apps\strategy\recheck.py`）：以**包身份**再导入一次，
    # 否则相对导入（`from .pipeline import …`）不成立。
    if __package__ in (None, ""):
        _here = Path(__file__).resolve()
        sys.path.insert(0, str(_here.parents[1]))          # E:\A-data\apps
        from strategy.recheck import main as _main        # noqa: E402
        sys.exit(_main())
    sys.exit(main())
