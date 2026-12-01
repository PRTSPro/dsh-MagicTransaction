# -*- coding: utf-8 -*-
r"""deploy.py —— **一条命令的部署闸门**（P3/P4 的服务端无关部分）。

`远端实盘.py deploy-strategy` 只负责"传文件 / 写指针 / 验健康"，
**判不判得过**全在这里 —— 这样闸门可以离线跑回归（`tests/test_deploy_gate.py`），
不必连服务器、也不必真部署。

## 闸门（顺序固定，全过才允许切指针；**G5 = 2026-12-01 新增**）

| # | 闸门 | 判什么 | 不通过怎么办 |
|:--|:--|:--|:--|
| G1 契约 | `load_spec()` 能载入 + 周期在支持集里 | 拒 |
| G2 准入 | **老板三条合格线**（`admission.evaluate`） | 拒；`--force` 可越（写 waiver） |
| G3 周期一致性 | 策略 `bars` 周期 == 实盘 `interval`（**硬门**，见方案书 P2） | 拒（不许用 5m 喂 4h 策略） |
| G4 窗口 parity | 同一策略在"长窗口 vs 实盘缓存窗口"上**目标逐位相同** | 拒（缓存窗口对这支策略不够长） |
| G5 目标清单完整性 | 持仓是否被本轮目标清单覆盖（`DEF-20261104-06`） | 拒并点名；`--force` 不越，只能 `--skip-coverage` |

## G4 为什么是这条

DEF-20261027-14 的原始故障就是"实盘窗口比回测短 ⇒ 信号不同、却全绿"。
`window_parity.py` 是 5m/magic 的**常驻**判据；这里做的是**任意策略、部署前**的一次性对拍：
拿同一份研究侧数据，喂两个长度，比 `targets_from_bars` 的输出。

* 长窗口 = `long_bars`（缺省 = 缓存窗口的 3 倍，且 ≥ 缓存 + 一个满窗）；
* 缓存窗口 = `cache_bars`（= 实盘 `KEEP_DAYS × 每日根数`）。

判据：**两边都有的标的上，目标必须逐位相等**；不一致 ⇒ 说明"窗口长度会改信号" ⇒
要么把 `ADATA_BARS_CACHE_DAYS` 调大、要么把策略需求降下来 —— 不许带着这个差异上线。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

THRESHOLD_ALPHA_NOTE = "alpha 口径：same_pool_equal_weight（run 自带 benchmark_curve）"
#: G4 需要多少次"非零目标"才算证据充分（低于它判 `weak`）
MIN_PARITY_SIGNALS = 3
#: G4 派生列装配用的**资金费缓存目录**（gate 在本机跑；与生产 `/state` 无关、不写台账）。
#: 复用它 ⇒ 同一台机器上反复跑 `deploy-strategy` 不必每次冷启动拉 58 只（实测冷启动 ~40s）。
_PARITY_FUNDING_CACHE = Path(__file__).resolve().parents[2] / "_state" / "cache" / "parity_funding"


def sha256_of(path: Any) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _need_for(spec: dict) -> dict:
    """窗口需求 = **实盘口径**（`bars_cache.need_for_live`）：桶/根数判据 + 4h 重采样行数下限。

    🔴 2026-11-05（换源）：G1 的叙述与 G4 的窗口长度都必须用**引擎真会用的那个需求**，
       否则会出现"部署闸门判够、引擎按 38,400 根判不够"的自相矛盾（sh 腿静默关闭的成因）。
    """
    from . import bars_cache                                   # noqa: PLC0415

    return bars_cache.need_for_live(str(spec.get("interval") or "5m"),
                                    warmup_bars=spec.get("warmup_bars"),
                                    bucket_4h=(spec.get("mode") == "layer_event"))


def gate_contract(path: Any, *, engine: str | None = None) -> dict:
    """G1：契约可载入 + 周期受支持 + 需求算得出 + **引擎能承载策略的腿**。

    `engine`：缺省取 `ADATA_CRYPTO_MODE` 对应的引擎口径（`intraday.engine_mode()`）——
    部署闸门必须与**这台机器真会跑的引擎**同一口径，否则"部署通过、跑起来只有一条腿"
    （DEF-20261031-11 的最坏形态）。
    """
    from . import bars_cache                                   # noqa: PLC0415
    from .intraday import load_spec                            # noqa: PLC0415

    try:
        spec = load_spec(str(path))
    except Exception as e:                                     # noqa: BLE001
        return {"id": "G1 契约", "ok": False, "detail": f"载入失败：{type(e).__name__}: {str(e)[:200]}"}
    iv = str(spec.get("interval") or "")
    if iv not in bars_cache.INTERVAL_MS:
        return {"id": "G1 契约", "ok": False,
                "detail": f"周期 {iv!r} 不在实盘支持集 {sorted(bars_cache.INTERVAL_MS)}"}
    need = _need_for(spec)
    # 🔴 引擎 × 腿数（DEF-20261031-11）：部署前就得拒，别等跑起来才发现少了两条腿
    from . import intraday as _I                               # noqa: PLC0415

    eng = engine or _I.MODE_TO_ENGINE.get(_I.engine_mode(), _I.engine_mode())
    legs = _I.engine_can_carry(spec.get("params") or {}, engine=eng)
    if not legs["ok"]:
        return {"id": "G1 契约", "ok": False, "spec": spec, "need": need, "legs": legs,
                "detail": legs["detail"]}
    return {"id": "G1 契约", "ok": True, "spec": spec, "need": need, "legs": legs,
            "detail": (f"{spec.get('name')}｜{len(spec.get('symbols') or [])} 只｜"
                       f"{spec.get('mode')}｜周期 {iv}｜窗口需求 {need['criterion']}"
                       f"（{need['source']}）｜引擎 {eng} 腿匹配")}


def gate_interval(spec: dict, *, engine_intervals: list[str] | None = None) -> dict:
    """G3：策略周期必须在**目标引擎**支持集里（引擎集会随镜像变化 ⇒ 允许外部传入实测值）。"""
    iv = str(spec.get("interval") or "")
    supported = list(engine_intervals or [])
    if not supported:
        from . import bars_cache                               # noqa: PLC0415

        supported = sorted(bars_cache.INTERVAL_MS)
    ok = iv in supported
    return {"id": "G3 周期一致", "ok": ok, "interval": iv, "engine": sorted(supported),
            "detail": (f"策略周期 {iv} ⊆ 引擎支持集" if ok else
                       f"策略周期 {iv} **不在**引擎支持集 {sorted(supported)} ⇒ 拒绝部署"
                       f"（用别的周期喂它 = 信号必然与回测不同）")}


def gate_admission(name: str, *, force: bool = False, report_root: Any = None,
                   strategy_file: Any = None) -> dict:
    """G2：老板三条合格线。`unknown`（取不到数）同样按不通过处理。

    🔴 `strategy_file`（DEF-20261028-09，2026-11-01）：**准入证据必须属于待部署的那一版**。
    给了就按文件 `sha256` 去匹配回测产物里的 `run.json.strategy_sha256`；
    「有回测但不是这一版」⇒ `verdict="fail"`，只能 `--force` 显式越过（并写 waiver + 记下两个 sha）。
    """
    from . import admission as adm                             # noqa: PLC0415

    r = adm.evaluate(name, root=Path(report_root) if report_root else None,
                     strategy_file=strategy_file)
    ok = r["verdict"] == "pass"
    binding = r.get("binding") or {}
    return {"id": "G2 准入", "ok": ok or force, "verdict": r["verdict"],
            "readings": r.get("readings"), "reasons": r.get("reasons"),
            "source": r.get("source"), "alpha": r.get("alpha"),
            "binding": binding,
            "evidence_census": r.get("evidence_census"),
            "waiver": (None if ok else {"forced": True, "verdict": r["verdict"],
                                        "reasons": r.get("reasons"),
                                        "binding": binding,
                                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}),
            "detail": (f"三条合格线 {r['verdict'].upper()}"
                       + (f"｜证据 sha {binding.get('file_sha8')}"
                          if binding.get("file_sha8") else "")
                       + ("（--force 越过，已记录 waiver）" if (force and not ok) else ""))}


def gate_parity(bars_df: Any, strategy_path: Any, *, cache_bars: int, long_bars: int | None = None,
                work_dir: Any = None, bar_ms: int | None = None,
                offsets: list[int] | None = None, spec: dict | None = None,
                funding_fetch: Any = None, metrics_seed: Any = None) -> dict:
    """G4：长窗口 vs 缓存窗口，目标逐位比。`bars_df` 由调用方给（研究侧数据）。

    🔴 **多个 as-of 点**（2026-10-28 自查）：只比最后一根时，稀疏策略很可能"两边都没目标"
    ⇒ 对拍退化成"空 vs 空"的**假绿**。所以沿缓存窗口取若干 as-of 点，
    并统计**非零目标出现次数**（`n_signal`）；一次都没出现 ⇒ `state="vacuous"`，**不算通过**。

    🔴 **派生列（`crypto_columns`）必须在这里补上**（2026-11-04，magicr5 上实盘的硬前置）：
    策略声明了 `funding_3d` 之类派生列时，研究侧 bars 只有 OHLCV ⇒ 信号 SQL 直接
    `Binder Error: column "funding_3d" not found`，`deploy-strategy` 抛 `[internal] BadArgs`
    而**不是可读的闸门结论**（r4b 与 r5 都中）。补派生列用**生产同一个函数**
    （`magic.attach_funding_for_round`，见 `magic.run_round` 的同一调用），
    **不允许 gate 自己再写一套算法**（两套 = 口径分裂，gate 绿着生产红着）。
    拿不到资金费 ⇒ `state="nodata"` 判红（可 `--force` 记 waiver 越过），**不静默放过**。
    给了 `spec` 但没声明 `crypto_columns` ⇒ 不做任何事（r1_b 等老策略行为逐位不变）。
    """
    import tempfile

    from .magic import targets_from_bars                        # noqa: PLC0415

    if bars_df is None or len(bars_df) == 0:
        return {"id": "G4 窗口 parity", "ok": False, "state": "nodata",
                "detail": "没有研究侧 bar 可对拍 ⇒ 判不了（用 --skip-parity 显式跳过）"}
    # —— 派生列装配（与生产同源；2026-11-04）——
    _cols = [str(c) for c in ((spec or {}).get("crypto_columns") or [])]
    if spec and _cols:
        from .magic import FundingUnavailable, attach_funding_for_round   # noqa: PLC0415

        _sd = Path(work_dir) if work_dir else _PARITY_FUNDING_CACHE
        try:
            _sd.mkdir(parents=True, exist_ok=True)
            bars_df, _finfo = attach_funding_for_round(
                bars_df, spec=spec, state_dir=_sd,
                now_ms=int(time.time() * 1000), fetch=funding_fetch,
                metrics_seed=metrics_seed)
        except FundingUnavailable as e:
            return {"id": "G4 窗口 parity", "ok": False, "state": "nodata",
                    "detail": (f"派生列 {_cols} 装配失败（与生产同一函数 "
                               f"`magic.attach_funding_for_round`）：{str(e)[:240]}")}

    long_bars = int(long_bars or max(int(cache_bars) * 3, int(cache_bars) + 200))
    per = bars_df.groupby("ts_code").size()
    if int(per.max()) < int(long_bars):
        return {"id": "G4 窗口 parity", "ok": False, "state": "short",
                "cover": int(per.max()),
                "detail": f"每只最多 {int(per.max())} 根 < 长窗口 {long_bars} ⇒ 对拍无意义"
                          f"（要么补数据，要么显式 --skip-parity）"}
    wd = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="parity_"))
    wd.mkdir(parents=True, exist_ok=True)
    df = bars_df.copy()
    df["time"] = __import__("pandas").to_datetime(df["time"])
    if not bar_ms:                                            # 推周期：同一标的内相邻 bar 的中位间隔
        import pandas as pd                                    # noqa: PLC0415

        one = df[df["ts_code"] == df["ts_code"].iloc[0]].sort_values("time")
        bar_ms = int(one["time"].diff().dropna().dt.total_seconds().median() * 1000)
    gmax = df["time"].max()
    # 默认沿缓存窗口取 **8 个等距 as-of 点**（稀疏策略 4 个点很容易全零 ⇒ 假 vacuous；
    # 8 个点仍全零时按"没证据"处理，不硬凑）。
    offs = offsets if offsets is not None else sorted({int(round(i * (int(cache_bars) - 1) / 7))
                                                       for i in range(8)})

    def cut(sub: Any, n: int) -> Any:
        """每只标的取**最近 n 根**（不跨标的混窗口）。"""
        return (sub.sort_values(["ts_code", "time"], kind="stable")
                .groupby("ts_code", group_keys=False).tail(int(n))
                .sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True))

    diffs: dict[str, dict] = {}
    n_signal = 0
    points = 0
    for ob in offs:
        import pandas as pd                                    # noqa: PLC0415

        sub = df[df["time"] <= gmax - pd.Timedelta(milliseconds=int(ob) * int(bar_ms))]
        # 🔴 空窗口必须**跳过这个 as-of 点**，不能拿 NaN 去 int()。2026-12-01 实测崩溃：
        #    研究侧只取 2000 根、部署缓存窗口 42240 根（min_bars×1.1 兜底）⇒ 大部分偏移点
        #    切出来是**空 frame** ⇒ `groupby.size().min()` 是 NaN ⇒
        #    `ValueError: cannot convert float NaN to integer`（闸门直接抛栈，不是给结论）。
        if len(sub) == 0:
            continue
        _per = sub.groupby("ts_code").size()
        if len(_per) == 0 or int(_per.min()) < int(cache_bars):
            continue
        points += 1
        long_res = targets_from_bars(cut(sub, long_bars), str(strategy_path),
                                     wd / f"long_{ob}")
        cache_res = targets_from_bars(cut(sub, int(cache_bars)), str(strategy_path),
                                      wd / f"cache_{ob}")
        a, b = long_res["targets"], cache_res["targets"]
        n_signal += sum(1 for v in list(a.values()) + list(b.values()) if abs(float(v)) > 1e-9)
        for s in sorted(set(a) | set(b)):
            av, bv = float(a.get(s, 0.0)), float(b.get(s, 0.0))
            if abs(av - bv) > 1e-9:
                diffs.setdefault(f"{s}@{ob}", {"long": av, "cache": bv, "offset_bars": ob})
    if points == 0:
        return {"id": "G4 窗口 parity", "ok": False, "state": "short",
                "detail": f"缓存窗口 {cache_bars} 根 × as-of 点都凑不齐 ⇒ 对拍无法进行"}
    if n_signal == 0:
        return {"id": "G4 窗口 parity", "ok": False, "state": "vacuous", "points": points,
                "detail": (f"{points} 个 as-of 点上**两边都没有非零目标** ⇒ 对拍等于"
                           f"空 vs 空（假绿）⇒ 不算通过；确认策略本就稀疏可用 --skip-parity 显式跳过")}
    ok = not diffs
    state = "ok" if ok else "diff"
    # 证据量下限（2026-10-28 验收 D3）：只出现 1~2 次非零目标就宣称"逐位一致"太薄 ——
    # 稀疏策略靠运气也能撞上全零。**先自动加密采样再判**（只对缺省采样密度生效，显式
    # `offsets` 不重试，免得测试/调用方被偷偷拖慢）。
    if ok and n_signal < MIN_PARITY_SIGNALS and offsets is None:
        dense = sorted({int(round(i * (int(cache_bars) - 1) / 19)) for i in range(20)})
        dense = [o for o in dense if o not in set(offs)]
        if dense:
            again = gate_parity(bars_df, strategy_path, cache_bars=cache_bars,
                                long_bars=long_bars, work_dir=wd / "dense",
                                bar_ms=bar_ms, offsets=dense)
            merged_sig = n_signal + int(again.get("n_signal") or 0)
            if again.get("ok") and merged_sig >= MIN_PARITY_SIGNALS:
                return {**again, "points": int(again.get("points") or 0) + points,
                        "n_signal": merged_sig, "retried": True,
                        "detail": f"首轮 {points} 点只有 {n_signal} 次非零目标 ⇒ 自动加密到"
                                  f" {int(again.get('points') or 0)} 点复采：{merged_sig} 次非零目标、"
                                  f"目标逐位一致"}
            if not again.get("ok"):
                return again
    if ok and n_signal < MIN_PARITY_SIGNALS:
        state = "weak"
        return {"id": "G4 窗口 parity", "ok": False, "state": state,
                "cache_bars": int(cache_bars), "long_bars": int(long_bars),
                "points": points, "n_signal": n_signal, "n_diff": 0,
                "detail": (f"{points} 个 as-of 点只有 {n_signal} 次非零目标（<"
                           f"{MIN_PARITY_SIGNALS}）⇒ 证据太薄，不算通过；"
                           f"要么扩样本（--long-bars 更大）要么显式 --force（记 waiver）")}
    return {"id": "G4 窗口 parity", "ok": ok, "state": state,
            "cache_bars": int(cache_bars), "long_bars": int(long_bars),
            "points": points, "n_signal": n_signal, "n_diff": len(diffs),
            "diff": dict(list(diffs.items())[:10]),
            "detail": (f"长窗口 {long_bars} 根 vs 缓存窗口 {int(cache_bars)} 根 × {points} 个 as-of 点："
                       f"目标逐位一致（非零目标 {n_signal} 次）" if ok else
                       f"**{len(diffs)} 处目标不同**（{points} 个点、非零目标 {n_signal} 次）"
                       f"⇒ 窗口长度会改信号（先例 DEF-20261027-14）")}


# ──────────────── G4b：派生指标列的**数据源对拍**（DEF-20261129-02，2026-12-01）────────────────
#
# ## 为什么必须单独一道闸（G4 的结构性盲点）
# G4 的 long/cache 两路都调**同一个** `magic.attach_funding_for_round`、吃**同一个** `bars_df`
# ⇒ 「数据源本身错了」它看不出来（两侧一起错）。而实盘新增的 `lsr_last` / `oi_last`
# 恰恰换了数据源（lake seed + 币安 REST 增量）⇒ 必须先堵这条盲点，否则以后每个派生列都重踩。
#
# ## 判据（三段）
# ① **值级**：同一窗口，A 路（lake `crypto.metrics_5m` = 回测同源）vs B 路（**部署物**
#    `metrics_seed.parquet`，可选叠加 REST 增量）逐 bar 比：
#    · OI **逐位相等**（2026-11-29 实测 REST 与 lake 434/434 桶逐位相同）；
#    · LSR 允许 ≤`DERIVED_LSR_REL_TOL` 相对差（REST 只有 4 位小数：median 1.13e-4 / max 2.77e-4）；
#    · **A 有值而 B 为 NULL = 红**（部署源缺了湖里有的桶 ⇒ 上线就是缺输入）；
#      B 比 A 新（A 为 NULL、B 有值）**只计数**：REST 天然比 lake 新，不是缺陷。
# ② **目标级**：若干 as-of 点各跑 `targets_from_bars`，逐标的目标差 ≤1e-9
#    （两边都无信号 ⇒ `targets=n/a`，这一条由 G4 的 vacuous 负责，这里不重复判红但会标出来）。
# ③ **失败即拒部署**：`--force` **不越**（与 G4 的 `diff` 同级 —— 这是"有反证"，不是"没证据"）。
DERIVED_OI_REL_TOL = 0.0          # OI：逐位
DERIVED_LSR_REL_TOL = 1e-3        # LSR：4 位小数舍入的余量


def metrics_seed_default(*, state_dir: Any = None, metrics_seed: Any = None) -> Path:
    """部署物 seed 的位置：显式 > `<state>/metrics_seed.parquet` > 本机 parity 暂存目录。

    最后一个（`_state/cache/parity_funding/metrics_seed.parquet`）是**本机跑闸门**的约定：
    闸门在本机跑、与生产 `/state` 无关（同 G4 资金费缓存的做法）；部署时这个文件
    要一起上传到 `<state>/metrics_seed.parquet`（见交付说明的"接线"一节）。
    """
    from .magic import METRICS_SEED_NAME                        # noqa: PLC0415

    if metrics_seed:
        return Path(metrics_seed)
    if state_dir:
        p = Path(state_dir) / METRICS_SEED_NAME
        if p.exists():
            return p
    return _PARITY_FUNDING_CACHE / METRICS_SEED_NAME


def load_metrics_lake(symbols: list[str], lo: Any, hi: Any, *,
                      lake: str = "crypto") -> tuple[Any, str]:
    """A 路：从 lake `crypto.metrics_5m` 取同窗口 5m 采样（`symbol, ts, lsr, oi`）。

    这是**与回测完全同源**的一路（引擎 `sources.py` 读的就是这张表）。
    """
    import sys as _sys                                              # noqa: PLC0415
    import pandas as pd                                             # noqa: PLC0415

    root = Path(__file__).resolve().parents[2]
    if str(root / "scripts" / "v2") not in _sys.path:
        _sys.path.insert(0, str(root / "scripts" / "v2"))
    if not symbols:
        return None, "策略没给标的 ⇒ 无从对拍"
    try:
        import duckdb                                               # noqa: PLC0415

        from lakedb import lake_attach                               # noqa: PLC0415
    except Exception as e:                                          # noqa: BLE001
        return None, f"研究侧数据层不可用：{type(e).__name__}: {str(e)[:120]}"
    try:
        con = duckdb.connect()
        try:
            lake_attach(con, lake, ro=True, use=False)
            ph = ",".join("?" * len(symbols))
            q = (f"SELECT symbol, ts, count_long_short_ratio AS lsr, "
                 f"sum_open_interest AS oi FROM {lake}.metrics_5m "
                 f"WHERE period = ? AND ts >= ? AND ts <= ? AND symbol IN ({ph})")
            df = con.execute(q, ["5m", pd.Timestamp(lo), pd.Timestamp(hi), *symbols]).df()
        finally:
            con.close()
    except Exception as e:                                          # noqa: BLE001
        return None, f"从 {lake}.metrics_5m 取数失败：{type(e).__name__}: {str(e)[:160]}"
    if df is None or len(df) == 0:
        return None, f"{lake}.metrics_5m 在该窗口没有任何 5m 采样（研究侧还没落这段）"
    return df, f"{df['symbol'].nunique()} 只 × {len(df):,} 行"


def _rel_diff(a, b) -> Any:
    """相对差（分母取 max(|a|, 1e-12)，避免 0 附近爆成 inf）。"""
    import numpy as np                                              # noqa: PLC0415

    av = np.asarray(a, dtype=float)
    bv = np.asarray(b, dtype=float)
    return np.abs(av - bv) / np.maximum(np.abs(av), 1e-12)


def gate_derived_source(bars_df: Any, strategy_path: Any, *, spec: dict,
                        work_dir: Any = None, state_dir: Any = None,
                        bar_ms: int | None = None, offsets: list[int] | None = None,
                        long_bars: int | None = None, cache_bars: int | None = None,
                        metrics_seed: Any = None, lake: str = "crypto",
                        metrics_fetch: Any = None, allow_rest: bool = False) -> dict:
    """G4b：`lsr_last` / `oi_last` 的**部署源 vs lake** 对拍（值级 + 目标级）。

    只在策略声明了这两列时才真跑；否则 `state="skipped"`（**不适用 ≠ 通过**，会写进 detail）。
    `--force` 越不过它（见 `G4_FORCE_OVERRIDE_STATES` 空集与调用点注释）。
    """
    import tempfile

    from .magic import (METRICS_COLUMNS, attach_metrics_cols,   # noqa: PLC0415
                        metrics_series, norm_metrics_frame, read_metrics_parquet,
                        targets_from_bars)

    _cols = [str(c) for c in ((spec or {}).get("crypto_columns") or [])]
    if isinstance((spec or {}).get("crypto_columns"), str):
        _cols = [str(spec["crypto_columns"])]
    want = [c for c in _cols if c in METRICS_COLUMNS]
    if not want:
        return {"id": "G4b 派生列数据源对拍", "ok": True, "state": "skipped",
                "detail": "策略未声明 lsr_last/oi_last ⇒ 本判据不适用（不是'通过'）"}
    if bars_df is None or len(bars_df) == 0:
        return {"id": "G4b 派生列数据源对拍", "ok": False, "state": "nodata",
                "detail": "没有研究侧 bar 可对拍 ⇒ 判不了（派生指标列的部署源无法验证）"}
    import pandas as pd                                             # noqa: PLC0415

    df = bars_df.copy()
    df["time"] = pd.to_datetime(df["time"])
    if df["time"].dt.tz is not None:
        df["time"] = df["time"].dt.tz_convert("UTC").dt.tz_localize(None)
    df = df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)
    if not bar_ms:
        one = df[df["ts_code"] == df["ts_code"].iloc[0]].sort_values("time")
        bar_ms = int(one["time"].diff().dropna().dt.total_seconds().median() * 1000)
    span_minutes = max(1, int(bar_ms) // 60_000)
    lo = df["time"].min() - pd.Timedelta(milliseconds=int(bar_ms))
    hi = df["time"].max() + pd.Timedelta(milliseconds=int(bar_ms))
    symbols = sorted({str(s) for s in df["ts_code"].unique()})

    # ── A 路：lake（回测同源）──
    a_raw, why_a = load_metrics_lake(symbols, lo, hi, lake=lake)
    if a_raw is None:
        return {"id": "G4b 派生列数据源对拍", "ok": False, "state": "nodata",
                "detail": f"A 路（lake）取不到：{why_a} ⇒ 没有基准，判不了（不是通过）"}

    # ── B 路：部署物 seed（+ 可选 REST 增量）──
    seed_p = metrics_seed_default(state_dir=state_dir, metrics_seed=metrics_seed)
    if not Path(seed_p).exists():
        return {"id": "G4b 派生列数据源对拍", "ok": False, "state": "nodata",
                "seed": str(seed_p),
                "detail": (f"B 路（部署源）缺 seed：`{seed_p}` 不存在 ⇒ 判不了。"
                           f"生成：`python -m live_crypto.metrics_seed export --out {seed_p} "
                           f"--from-spec <策略>`（blind 部署 = 上线即缺输入）")}
    wd = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="derived_"))
    wd.mkdir(parents=True, exist_ok=True)
    b_raw = read_metrics_parquet(seed_p)
    why_b = f"seed {len(b_raw):,} 行"
    if allow_rest:
        try:
            got = metrics_series(symbols=symbols,
                                 need_lo_s=int(lo.value // 10 ** 9),
                                 need_hi_s=int(hi.value // 10 ** 9),
                                 state_dir=wd / "metrics",
                                 now_s=int(hi.value // 10 ** 9),
                                 fetch=metrics_fetch, allow_rest=True, seed_path=seed_p)
            b_raw = norm_metrics_frame(pd.concat([b_raw, got["samples"]], ignore_index=True))
            why_b += f" + REST {int(got['meta'].get('rest_rows') or 0):,} 行"
        except Exception as e:                                      # noqa: BLE001
            why_b += f"｜REST 增量失败（只用 seed）：{type(e).__name__}: {str(e)[:100]}"

    fa = attach_metrics_cols(df, samples=a_raw, span_minutes=span_minutes, cols=want)
    fb = attach_metrics_cols(df, samples=b_raw, span_minutes=span_minutes, cols=want)

    # ── ① 值级 ──
    import numpy as np                                              # noqa: PLC0415

    per: dict[str, dict] = {}
    bad = 0
    for col in want:
        a = fa[col].to_numpy(dtype=float)
        b = fb[col].to_numpy(dtype=float)
        tol = DERIVED_OI_REL_TOL if col == "oi_last" else DERIVED_LSR_REL_TOL
        both = ~np.isnan(a) & ~np.isnan(b)
        rd = np.where(both, _rel_diff(a, b), 0.0)
        n_diff = int((both & (rd > tol)).sum())
        missing = int((~np.isnan(a) & np.isnan(b)).sum())
        extra = int((np.isnan(a) & ~np.isnan(b)).sum())
        per[col] = {"n_cmp": int(both.sum()), "n_diff": n_diff,
                    "n_missing_in_deploy": missing, "n_extra_in_deploy": extra,
                    "max_rel": (float(np.nanmax(rd)) if int(both.sum()) else None),
                    "rel_tol": tol}
        bad += n_diff + missing
    value_ok = bad == 0

    # ── ② 目标级（同 G4 的 as-of 网格；`offsets` 可注入，测试用 2~3 个点）──
    gmax = df["time"].max()
    offs = offsets if offsets is not None else sorted({int(round(i * (int(cache_bars or 32) - 1) / 7))
                                                       for i in range(8)})
    n_pts, n_sig, n_tdiff = 0, 0, 0
    tdiff: dict[str, dict] = {}

    win_bars = int(long_bars or cache_bars or int(df.groupby("ts_code").size().max()))
    for ob in offs:
        sub = df[df["time"] <= gmax - pd.Timedelta(milliseconds=int(ob) * int(bar_ms))]
        if not len(sub) or int(sub.groupby("ts_code").size().min() or 0) < 2:
            continue
        n_pts += 1
        cut_idx = sub.index
        ra = targets_from_bars(fa.loc[cut_idx], str(strategy_path), wd / f"ga_{ob}")
        rb = targets_from_bars(fb.loc[cut_idx], str(strategy_path), wd / f"gb_{ob}")
        ta, tb = ra["targets"], rb["targets"]
        n_sig += sum(1 for v in list(ta.values()) + list(tb.values()) if abs(float(v)) > 1e-9)
        for s in sorted(set(ta) | set(tb)):
            av, bv = float(ta.get(s, 0.0)), float(tb.get(s, 0.0))
            if abs(av - bv) > 1e-9:
                n_tdiff += 1
                tdiff.setdefault(f"{s}@{ob}", {"lake": av, "deploy": bv, "offset_bars": ob})
    targets_ok = n_tdiff == 0
    ok = bool(value_ok and targets_ok)
    state = "ok" if ok else "derived_diff"
    parts = [f"A 路 lake vs B 路 {why_b}｜窗口 {lo:%Y-%m-%d %H:%M}→{hi:%Y-%m-%d %H:%M}"
             f"（{span_minutes} 分钟桶，{len(symbols)} 只）"]
    for col, v in per.items():
        mr = "—" if v["max_rel"] is None else f"{v['max_rel']:.2e}"
        parts.append(f"{col}: 比对 {v['n_cmp']:,} 个 bar、不一致 {v['n_diff']}、"
                     f"部署源缺 {v['n_missing_in_deploy']}、部署源多 {v['n_extra_in_deploy']}"
                     f"（rel_tol={v['rel_tol']:g}，最大相对差 {mr}）")
    parts.append(f"目标级：{n_pts} 个 as-of 点、非零目标 {n_sig} 次、目标不同 {n_tdiff} 处"
                 + ("（两边全零 ⇒ targets=n/a，由 G4 的 vacuous 负责）" if n_sig == 0 else ""))
    if not ok:
        parts.append("⇒ **拒部署**（数据源对拍不过；`--force` 不越 —— 这是有反证，不是没证据）")
    return {"id": "G4b 派生列数据源对拍", "ok": ok, "state": state,
            "seed": str(seed_p), "seed_rows": int(len(b_raw)),
            "columns": per, "points": n_pts, "n_signal": n_sig, "n_target_diff": n_tdiff,
            "target_diff": dict(list(tdiff.items())[:10]),
            "detail": "｜".join(parts)}


# ──────────────────── G5：目标清单完整性（DEF-20261104-06，2026-12-01）────────────────────
#
# ## 为什么有它（R4B 事件式上线前的**唯一**把关）
#
# 引擎侧三态语义是对的，且**老板 2026-11-04 明令保留**：
#   · `signal=0` ⇒ 显式 0.0（平仓）；· **缺行** ⇒ `absent`（本轮不动）；· 回溯不到尺寸 ⇒ `absent`。
# 事件式（R4B）每根 bar 只给**有信号**的标的写行 ⇒ 一旦漏给某只持仓标的，那仓会被当成
# "数据异常"**永远不动**：不报错、不告警（本单 §1.2/§4 的现场）。
# 而部署闸门 G1~G4 里 `grep -c position` = **0** ⇒ 「闸门全绿 ≠ 策略会按意图平仓」。
#
# ## 判定（只加判据：不改 `signal=0` 语义、不动任何守门）
#
# 输入 = 最近一轮轮明细（`<state>/magic_rounds.jsonl` 末行）+ 台账持仓（`ledger.positions`）：
#   · 持仓标的**既不在** `targets_full`（非零目标）、**也不在** `targets_zero_symbols`（显式 0）、
#     **也不在** `targets_absent_symbols` ⇒ **判红并点名**（策略漏表态 = 上线即静默失效）；
#   · 在 `targets_absent_symbols` 里 ⇒ **只 WARN**（与 C17 ③ / DEF-20261027-22 三分法同口径）；
#   · 显式 0 ⇒ 通过（"该平就平"的合法形态；真平不平由 `test_target_semantics.py` A5/A12 钉住）；
#   · 读不到轮明细 / 读不到持仓 ⇒ `nodata`，**不许判绿**（"判不了" ≠ "没问题"）。
# ⚠️ 旧轮明细只有 `targets_zero`（**计数**）没有符号清单 ⇒ 那些轮次判 `nodata_legacy`：
#    宁可报"判不了"，也不把"可能是显式 0"误判成"漏给"。`magic.py` 自 2026-12-01 起补写
#    `targets_zero_symbols`（additive 字段，既有键一个不动）。


def _as_float(v) -> float | None:
    """宽松数值转换（轮明细/台账里的非数一律当"没有"，不猜）。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_round_targets(rec: dict | None) -> dict:
    """轮明细 → `{full, zero, absent, expired, zero_count, legacy, ts}`（纯函数）。

    `legacy=True` = 这份轮明细**没有** `targets_zero_symbols`（旧引擎写的）⇒ 调用方必须按
    "判不了"处理（`targets_zero` 只有计数，说不出是哪几只）。
    """
    rec = rec if isinstance(rec, dict) else {}
    full = {str(k) for k, v in (rec.get("targets_full") or {}).items()
            if _as_float(v) is not None and abs(float(v)) > 1e-9}
    zeros = rec.get("targets_zero_symbols")
    zero_set = {str(x) for x in zeros} if isinstance(zeros, (list, tuple)) else set()
    _s = lambda key: {str(x) for x in (rec.get(key) or []) if isinstance(x, str)}  # noqa: E731
    return {"full": full, "zero": zero_set, "absent": _s("targets_absent_symbols"),
            "expired": _s("targets_expired_symbols"),
            "zero_count": int(rec.get("targets_zero") or 0),
            "legacy": not isinstance(zeros, (list, tuple)), "ts": rec.get("ts")}


def gate_target_coverage(rec: dict | None, positions: dict | None, *,
                         max_names: int = 12) -> dict:
    """**G5**：持仓是否被目标清单覆盖 → 闸门结果（纯函数，`tests/test_deploy_coverage.py` 钉）。

    `positions` = `{symbol: amt}`（amt ≠ 0 才算持仓）。`positions is None` ⇒ `nodata`（读不到）；
    `{}` ⇒ vacuous 通过（真无持仓 ⇒ 没有"漏给"这回事）。
    """
    tid = "G5 目标清单完整性"
    if not isinstance(positions, dict):
        return {"id": tid, "ok": False, "state": "nodata", "uncovered": [], "warn": [],
                "detail": "读不到台账持仓 ⇒ 判不了（不是通过）"}
    if not rec:
        return {"id": tid, "ok": False, "state": "nodata", "uncovered": [], "warn": [],
                "detail": "读不到轮明细（magic_rounds.jsonl）⇒ 判不了（不是通过）"}
    t = parse_round_targets(rec)
    held = sorted(s for s, a in positions.items()
                  if _as_float(a) is not None and abs(float(a)) > 1e-12)
    if not held:
        return {"id": tid, "ok": True, "state": "pass", "n_held": 0, "uncovered": [], "warn": [],
                "detail": "台账无持仓（vacuous 通过：没有仓就没有'漏给'）"}
    if t["legacy"] and t["zero_count"] > 0:
        return {"id": tid, "ok": False, "state": "nodata_legacy", "n_held": len(held),
                "uncovered": [], "warn": [],
                "detail": (f"该轮明细是旧引擎写的（`targets_zero` 仅计数 {t['zero_count']}、无符号清单）"
                           f"⇒ 无法判定 {len(held)} 只持仓是否被覆盖；重跑一轮后再验")}
    covered = t["full"] | t["zero"]
    uncovered = [s for s in held if s not in covered and s not in t["absent"]]
    warn = [s for s in held if s not in covered and s in t["absent"]]
    _nm = lambda xs: ", ".join(xs[:max_names]) + ("…" if len(xs) > max_names else "")  # noqa: E731
    if uncovered:
        return {"id": tid, "ok": False, "state": "fail", "n_held": len(held),
                "uncovered": uncovered, "warn": warn,
                "detail": (f"**{len(uncovered)} 只持仓不在目标清单里**（既非目标权重、也非显式 0、"
                           f"也不在 absent）⇒ 引擎按'本轮不动'处理，想平的仓会一直挂着：{_nm(uncovered)}")}
    if warn:
        return {"id": tid, "ok": True, "state": "warn", "n_held": len(held),
                "uncovered": [], "warn": warn,
                "detail": (f"{len(warn)} 只持仓落在 `targets_absent_symbols`（策略没表态/数据异常）"
                           f"⇒ 本轮不动，**只 WARN**（与 C17 ③ 同口径）：{_nm(warn)}")}
    return {"id": tid, "ok": True, "state": "pass", "n_held": len(held),
            "uncovered": [], "warn": [],
            "detail": (f"{len(held)} 只持仓全部被目标清单覆盖"
                       f"（非零 {len(t['full'] & set(held))} / 显式0 {len(t['zero'] & set(held))}）")}


def load_round_log_tail(path: Any) -> tuple[dict | None, str]:
    """读 `magic_rounds.jsonl` **末行** → `(record, why)`。读不到/坏行 ⇒ `(None, 原因)`，不猜。"""
    p = Path(path)
    try:
        lines = [ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.strip()]
    except OSError as e:
        return None, f"读不到 {p.name}（{type(e).__name__}: {e}）"
    if not lines:
        return None, f"{p.name} 是空的（一行轮明细都没有）"
    for ln in reversed(lines[-5:]):        # append 可能停在半行 ⇒ 从尾部往前找第一条可解析的
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if isinstance(rec, dict):
            return rec, ""
    return None, f"{p.name} 末尾 5 行都解析不出 JSON"


def load_positions_ledger(path: Any) -> tuple[dict | None, str]:
    """读台账 `positions` 表 → `({symbol: amt}, why)`。**只读**打开；读不到 ⇒ `(None, 原因)`。"""
    p = Path(path)
    if not p.exists():
        return None, f"读不到台账 {p.name}"
    try:
        import duckdb                                          # noqa: PLC0415
    except Exception as e:                                     # noqa: BLE001
        return None, f"duckdb 不可用（{type(e).__name__}: {e}）"
    try:
        con = duckdb.connect(str(p), read_only=True)
    except Exception as e:                                     # noqa: BLE001
        return None, f"打不开台账（{type(e).__name__}: {e}）"
    try:
        # `positions` 是**逐轮快照**（同 symbol 多行）⇒ 取每只最新 ts 的那条
        rows = con.execute(
            "SELECT symbol, amt FROM positions QUALIFY row_number() OVER "
            "(PARTITION BY symbol ORDER BY ts DESC) = 1").fetchall()
    except Exception as e:                                     # noqa: BLE001
        con.close()
        return None, f"查 positions 失败（{type(e).__name__}: {e}）"
    con.close()
    out = {str(s): float(a) for s, a in rows
           if s is not None and _as_float(a) is not None}
    return out, ""


def check_coverage(state_dir: Any, *, rounds_name: str = "magic_rounds.jsonl",
                   ledger_name: str = "ledger.duckdb") -> dict:
    """**在容器/本机 state 目录上真跑 G5**（`magic_rounds.jsonl` + `ledger.duckdb` 同目录）。

    这是本单 acceptance ③「能在容器台账上真跑、不许恒 SKIP」的入口。
    """
    st = Path(state_dir)
    rec, why_rec = load_round_log_tail(st / rounds_name)
    pos, why_pos = load_positions_ledger(st / ledger_name)
    g = gate_target_coverage(rec, pos)
    if why_rec or why_pos:
        g = {**g, "why": "；".join(x for x in (why_rec, why_pos) if x)}
    return g


def load_research_bars(symbols: list[str], interval: str, n_bars: int,
                       *, lake: str = "crypto") -> tuple[Any, str]:
    """从**研究侧数据源**（`ducklake_crypto.kline`）取最近 `n_bars` 根，喂 G4 对拍。

    返回 `(df, why)`；取不到就 `(None, 原因)` —— 由 `gate_parity` 判 nodata，**不静默放过**。
    列口径映射：`symbol→ts_code`、`ts→time`、`volume→vol`、`quote_volume→amount`（与 `magic.klines_to_frame` 一致）。
    """
    import sys as _sys                                              # noqa: PLC0415
    from pathlib import Path as _P                                  # noqa: PLC0415

    root = _P(__file__).resolve().parents[2]
    if str(root / "scripts" / "v2") not in _sys.path:
        _sys.path.insert(0, str(root / "scripts" / "v2"))
    try:
        import duckdb                                               # noqa: PLC0415

        from lakedb import lake_attach                               # noqa: PLC0415
    except Exception as e:                                          # noqa: BLE001
        return None, f"研究侧数据层不可用：{type(e).__name__}: {str(e)[:120]}"
    if not symbols:
        return None, "策略没给标的 ⇒ 无从对拍"
    try:
        con = duckdb.connect()
        try:
            lake_attach(con, lake, ro=True, use=True)
            ph = ",".join("?" * len(symbols))
            q = f"""
            SELECT symbol AS ts_code, ts AS time, open, high, low, close,
                   volume AS vol, quote_volume AS amount
            FROM {lake}.kline
            WHERE freq = ? AND symbol IN ({ph})
            QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY ts DESC) <= ?
            """
            df = con.execute(q, [str(interval), *symbols, int(n_bars)]).df()
        finally:
            con.close()
    except Exception as e:                                          # noqa: BLE001
        return None, f"从 {lake}.kline 取 {interval} 失败：{type(e).__name__}: {str(e)[:160]}"
    if df is None or len(df) == 0:
        return None, f"{lake}.kline 里没有 freq={interval} 的近期数据（研究侧还没落这个周期）"
    df = df.dropna(subset=["close"]).sort_values(["ts_code", "time"]).reset_index(drop=True)
    per = int(df.groupby("ts_code").size().max())
    return df, f"{df['ts_code'].nunique()} 只 × 最多 {per} 根"


#: G4 的 state 里，`--force` **允许**越过的集合。
#: 🔴 2026-12-01（DEF-20261113-10）：**改为空集**。`--force` 只该越"业务口径不合格"
#: （G2 的 verdict=fail，在 `gate_admission` 里，且留 waiver），**不越"没有证据"**：
#: `nodata`（装配失败）/ `vacuous`（两边全零、没法判）/ `short`（点数不够）/ `weak`（信心不足）
#: 四个都是"没证据"，`diff` 是"有反证"。把没证据洗成通过 = 把"没验证"当"验证过了"。
#: 要跳过 G4 只能用显式 `--skip-parity`（会写进部署指针的"未验证项"）。
G4_FORCE_OVERRIDE_STATES: frozenset[str] = frozenset()


def g4_force_allows(state: str | None) -> bool:
    """`--force` 是否允许越过该 G4 state（纯函数；`tests/test_deploy_gate.py` D8 钉住）。"""
    return str(state or "") in G4_FORCE_OVERRIDE_STATES


#: 部署侧缓存窗口相对「策略最小需求」的余量（DEF-20261113-10 第二步，2026-12-01）。
#: 为什么是 1.1：生产 env `ADATA_BARS_CACHE_DAYS=440` ⇒ 42,240 根 = 38,400（本例 min_bars）× 1.1；
#: 缺省 21 天对"需要 38,400 根"的策略恰好零余量 ⇒ 假 diff。1.1 与生产同口径。
DEPLOY_MIN_BARS_MARGIN = 1.1


def compute_keep(need: dict, *, cache_bars: int | None = None,
                 env_days: int | None = None) -> dict:
    """部署侧缓存窗口（**根数**）—— 纯函数，返回 `{keep, source, base, margin_keep, min_bars}`。

    优先级：`--cache-bars` 显式 > `ADATA_BARS_CACHE_DAYS`（env）> `bars_cache.DEFAULT_KEEP_DAYS`；
    然后再取 `max(天数×每日根数, ⌈min_bars × DEPLOY_MIN_BARS_MARGIN⌉)` ——
    **后半项是这一步的全部意义**：不让"窗口 = 策略最低需求"这种零余量配置去跑 G4。
    """
    from . import bars_cache                                   # noqa: PLC0415

    bar_ms = int(need["bar_ms"])
    min_bars = int(need["min_bars"])
    per_day = int(bars_cache.bars_per_day(bar_ms))
    if cache_bars:
        return {"keep": int(cache_bars), "source": "explicit --cache-bars",
                "base": int(cache_bars), "margin_keep": int(round(min_bars * DEPLOY_MIN_BARS_MARGIN)),
                "min_bars": min_bars}
    days = int(env_days if env_days is not None else bars_cache.DEFAULT_KEEP_DAYS)
    base = days * per_day
    margin = int(round(min_bars * DEPLOY_MIN_BARS_MARGIN))
    keep = max(base, margin)
    src = (f"env ADATA_BARS_CACHE_DAYS={days}" if env_days is not None
           else f"default {days} 天")
    if margin > base:
        src += f"｜min_bars×{DEPLOY_MIN_BARS_MARGIN:g} 兜底"
    return {"keep": int(keep), "source": src, "base": int(base),
            "margin_keep": margin, "min_bars": min_bars}


#: G4 前置检查的 id（FAIL 时点名用）
G4_PRE_ID = "G4a 研究窗口 ≥ 部署缓存窗口"


def gate_research_window(bars_df: Any, *, cache_bars: int,
                         skip_parity: bool = False) -> dict:
    """G4 的**前置检查**：研究侧每只标的的根数必须 ≥ 部署缓存窗口（`keep`）。

    🔴 为什么要有它（2026-12-01，`DEF-20261113-10` 第二步的尾巴）：G4 的 as-of 采样按 `keep`
    网格取；研究侧窗口比 `keep` 短时**每个点都凑不齐** ⇒ 闸门只能报 `state=short`
    （字面是"点数不够"），读起来像"数据不够"，实际是**参数配错了**
    （`--long-bars` / 研究侧取数 vs `KEEP_DAYS` / `min_bars×1.1`）。
    实测教训：15m 策略缺省 `n_bars = 21×96×3 = 6,048` 根，而 `keep = max(2016, 1.1×38,400) = 42,240`
    ⇒ G4 恒 `short`，而且不再是崩溃（崩溃已被空窗口守卫修掉）就是给不出结论。

    前置点名 + 给可执行修法，比让它在 G4 里以 `short` 表达清楚得多；`short` 继续作为**兜底**
    （前置放行但个别 as-of 点仍凑不齐时，G4 自己还会返回 `short`）。

    返回 `{"id","ok","state","n_research","cache_bars","detail"}`，
    `state` ∈ `ok` / `window_short` / `skipped`（--skip-parity）/ `nodata`（没给 bars）。
    """
    if skip_parity:
        return {"id": G4_PRE_ID, "ok": True, "state": "skipped",
                "detail": "按 --skip-parity 一并跳过（G4 本身也未验证，记进未验证项）"}
    if bars_df is None or len(bars_df) == 0:
        return {"id": G4_PRE_ID, "ok": False, "state": "nodata",
                "detail": "没有研究侧 bar ⇒ 判不了（G4 同样判不了；给 --skip-parity 才跳）"}
    per = bars_df.groupby("ts_code").size()
    n_min, n_max = int(per.min()), int(per.max())
    keep = int(cache_bars)
    if n_min >= keep:
        return {"id": G4_PRE_ID, "ok": True, "state": "ok", "n_research": n_min,
                "cache_bars": keep,
                "detail": f"研究侧最少 {n_min:,} 根 ≥ 部署缓存窗口 {keep:,} 根"}
    return {"id": G4_PRE_ID, "ok": False, "state": "window_short",
            "n_research": n_min, "cache_bars": keep,
            "detail": (f"**参数配错，不是数据不够**：研究侧每只 {n_min:,}~{n_max:,} 根 < "
                       f"部署缓存窗口 {keep:,} 根 ⇒ G4 的 as-of 点一个都凑不齐。修法二选一："
                       f"① 研究侧取够（`--long-bars {keep}`，或把调用方的 n_bars 调到 ≥ {keep:,}）；"
                       f"② 显式 `--cache-bars {n_min}` 降缓存窗口"
                       f"（等于让策略只见 {n_min:,} 根历史 —— 必须先确认 warmup/min_bars 够）")}


def build_plan(strategy_file: Any, *, force: bool = False, skip_parity: bool = False,
               bars_df: Any = None, cache_bars: int | None = None, long_bars: int | None = None,
               engine_intervals: list[str] | None = None, report_root: Any = None,
               work_dir: Any = None, engine: str | None = None,
               state_dir: Any = None, skip_coverage: bool = False,
               metrics_seed: Any = None, metrics_fetch: Any = None) -> dict:
    """跑全部闸门 → `{allowed, gates, spec, need, sha256, blocked_by, unverified}`。

    `state_dir` = 容器/本机 state 目录（含 `magic_rounds.jsonl` + `ledger.duckdb`）——
    给了才真跑 **G5 目标清单完整性**（DEF-20261104-06）；没给 ⇒ `unverified`（不是通过）。
    """
    from . import bars_cache                                   # noqa: PLC0415

    g1 = gate_contract(strategy_file, engine=engine)
    gates = [g1]
    if not g1["ok"]:
        return {"allowed": False, "gates": gates, "blocked_by": g1["id"],
                "spec": None, "need": None, "sha256": sha256_of(strategy_file),
                "detail": g1["detail"]}
    spec, need = g1["spec"], g1["need"]
    # 🔴 把**待部署文件的 sha256** 传下去：G2 只认"这一版"的回测证据（DEF-20261028-09）
    g2 = gate_admission(str(spec.get("name")), force=force, report_root=report_root,
                        strategy_file=strategy_file)
    g3 = gate_interval(spec, engine_intervals=engine_intervals)
    # 🔴 DEF-20261113-10 第二步（2026-12-01）：缓存窗口**不再对 min_bars 零余量**。
    #    病灶：`keep = max(21d, min_bars)` ⇒ 对"需要 38,400 根"的策略恰好 38,400（0% 余量），
    #    部署机少一个桶就 `state=diff` 假红；而生产 env 是 440 天 = 42,240 = 38,400 × **1.1**。
    #    ⇒ 缺省也按 1.1×min_bars 取（与生产同口径）；`--cache-bars` 显式给的仍优先（复现用）。
    _env_days = int(bars_cache.KEEP_DAYS) if os.environ.get("ADATA_BARS_CACHE_DAYS") else None
    _keep_info = compute_keep(need, cache_bars=cache_bars, env_days=_env_days)
    keep = int(_keep_info["keep"])
    # 🔴 G4 前置检查（2026-12-01，老板批）：研究侧根数 < 部署缓存窗口 ⇒ **点名参数配错**，
    #    而不是让 G4 以 `short` 表达（那读起来像"数据不够"）。`--force` 不越、`--skip-parity` 一并跳。
    g4_pre = gate_research_window(bars_df, cache_bars=keep, skip_parity=skip_parity)
    if skip_parity:
        g4 = {"id": "G4 窗口 parity", "ok": True, "state": "skipped",
              "detail": "按 --skip-parity 显式跳过（未验证项，会写进指针）"}
    elif not g4_pre["ok"]:
        g4 = {"id": "G4 窗口 parity", "ok": False, "state": "window_short",
              "detail": (f"前置检查未过 ⇒ **未执行**（见 {G4_PRE_ID}）：研究侧 "
                         f"{g4_pre.get('n_research', 0):,} 根 < 缓存窗口 {keep:,} 根")}
    else:
        g4 = gate_parity(bars_df, strategy_file, cache_bars=keep, long_bars=long_bars,
                         work_dir=work_dir, bar_ms=int(need["bar_ms"]), spec=spec,
                         metrics_seed=metrics_seed)
        # 窗口来源写进 G4 读数（"部署侧 42,240 vs 生产 42,240 ⇒ 一致" 这类判断要靠它）
        g4 = {**g4, "detail": (str(g4.get("detail")) +
                               f"｜缓存窗口 {keep:,} 根（{_keep_info['source']}；"
                               f"策略最小需求 {_keep_info['min_bars']:,} 根）")}
    # 🔴 DEF-20261113-10（2026-12-01）：`--force` **不再越过 G4 的任何 state**。
    #    改前它越 `{vacuous,nodata,short,weak}` —— 那四个全是"**没证据**"（装配失败 / 两边全零
    #    没法判 / 点数不够 / 信心不足），把没证据洗成"可部署" = 把"没验证"当"验证过了"
    #    （出单现场 16:32：G4 实为 nodata，输出却「结论：可部署」）。`diff` 是"有反证"，本来就不许越。
    #    改后：`--force` 只越 G2 的 verdict=fail（业务口径不合格，且留 waiver）；
    #    要跳过 G4 只能走显式 `--skip-parity`（会写进部署指针的"未验证项"）。
    if force and not g4.get("ok") and g4_force_allows(g4.get("state")):
        g4 = {**g4, "ok": True, "forced": True,
              "detail": str(g4.get("detail")) + "｜**--force 越过（已记 waiver）**"}
    # 🔴 G4b 派生指标列的**数据源对拍**（DEF-20261129-02，2026-12-01）：
    #    只在策略声明 `lsr_last`/`oi_last` 时真跑（否则 state=skipped，**不适用 ≠ 通过**）。
    #    `--force` **越不过它**：G4 的两路同源，看不见"数据源错了"；这一道正是补那个盲点。
    #    没有 seed ⇒ nodata（判不了也不是通过）—— 要跳过只能不声明这两列。
    g4b = gate_derived_source(bars_df, strategy_file, spec=spec, work_dir=work_dir,
                              state_dir=state_dir, bar_ms=int(need["bar_ms"]),
                              long_bars=long_bars, cache_bars=keep,
                              metrics_seed=metrics_seed, metrics_fetch=metrics_fetch)
    # 🔴 G5 目标清单完整性（DEF-20261104-06，2026-12-01）—— **上线前唯一看"目标清单覆盖持仓"的闸门**。
    #    给了 `state_dir`（容器/本机 `magic_rounds.jsonl` + `ledger.duckdb` 所在目录）⇒ 真跑：
    #    有未覆盖持仓 ⇒ **拒部署并点名**。没给 ⇒ `unverified`（**不是通过**，会进 `plan["unverified"]`）。
    #    `--force` **不许**越过 G5：它越的是"业务口径不合格"（G2），而 G5 是"上线后会静默不动仓"
    #    这类**结构性**风险 —— 要跳过只能显式 `--skip-coverage`（会写进部署指针的未验证项）。
    if skip_coverage:
        g5 = {"id": "G5 目标清单完整性", "ok": True, "state": "skipped",
              "detail": "按 --skip-coverage 显式跳过（未验证项，会写进部署指针）"}
    elif state_dir is None:
        g5 = {"id": "G5 目标清单完整性", "ok": True, "state": "unverified",
              "detail": ("未提供 state 目录（`magic_rounds.jsonl` + `ledger.duckdb`）"
                         "⇒ 本判据**未执行**（不是通过；给 `--state-dir` 或 `--from-container` 才真判）")}
    else:
        g5 = check_coverage(state_dir)
        if not g5.get("ok"):
            g5 = {**g5, "detail": str(g5.get("detail")) + "｜**拒部署**（要跳过只能 `--skip-coverage`，留痕）"}
    gates += [g2, g3, g4_pre, g4, g4b, g5]
    blocked = [g["id"] for g in gates if not g.get("ok")]
    return {"allowed": not blocked, "gates": gates, "blocked_by": blocked,
            "spec": spec, "need": need, "sha256": sha256_of(strategy_file),
            "cache_bars": keep,
            # 🔴 **"判不了"必须可读**（DEF-20261104-06）：G4/G5 的 skipped/unverified/nodata 别混进"通过"。
            "unverified": [g["id"] for g in gates
                           if str(g.get("state") or "") in
                           ("skipped", "unverified", "nodata", "nodata_legacy")],
            # 🔴 DEF-20261113-10：窗口**来源与需求**必须可读（否则"部署侧 38400 vs 生产 42240"
            #    这种漂移只能靠人记）。`cache_bars_source` 见 `compute_keep`。
            "cache_bars_source": _keep_info["source"],
            "cache_margin_keep": _keep_info["margin_keep"],
            "cache_base": _keep_info["base"],
            "detail": "全部闸门通过" if not blocked else "；".join(
                f"{g['id']}: {g.get('detail')}" for g in gates if not g.get("ok"))}


# ──────────────────── 部署后「首轮成功」闸（DEF-20261101-06 §5③）────────────────────
#
# ## 为什么要有它（2026-11-01 生产事故）
#
# `deploy` / `deploy-strategy --build` 原先的"成功"判据止于 **容器起来了 + health 绿**。
# 2026-11-01 05:22:50 部署 `156d0af-dirty-1101` 后：容器 healthy、health rc=0、
# **但 magic 每轮 0.2 秒 rc=1**，9 分钟一轮都没跑成（缺陷单 DEF-20261101-06）。
# ⇒ 部署工具报"已切换/成功"，实际业务**全停**，而且 C4/C7 都依赖轮明细、轮次根本没产生 ⇒ 全静默。
#
# 所以部署的**最后一道判据必须是业务轮次**：部署后要看到
#   ① 容器真的换了（`StartedAt` 变了）；
#   ② 调度器日志出现一条**新的** `[crypto.<引擎>] rc=0` 行；
#   ③ `magic_rounds.jsonl` 的**最后一行变了**（有新轮明细；滚动 500 条上限 ⇒ 不能数行数）。
# 三条齐才算成功，否则**自动回滚 + 报红**（回滚失败也报红，不假装）。
#
# ⚠️ 为什么"最后一行变了"而不是"行数变多了"：`ROUND_LOG_MAX=500` 是**滚动截断**，
#    跑满之后 `wc -l` 永远是 500 ⇒ 数行数会**永远判失败**（假红）。
#
# 本段是**纯函数**（不联网、不 SSH）：`远端实盘.py` 负责取证据，这里只判。
# 判据（能变红）：`tests/test_deploy_round_gate.py`。

#: 「首轮成功」默认等多久。必须 > 一个 5m bar + 一次 60s 调度（最坏 ≈ 6 分钟）：
#: 轮明细只在**新 bar** 到来时才落一行（bar 幂等闸的快路径不落行），所以窗口窄了会假红。
ROUND_GATE_DEFAULT_TIMEOUT_S = 480.0

#: 调度器日志里的轮次结论行（`_run()` 打的 `[<label>] rc=<n> 用时 …`）
_ROUND_RC_RE = re.compile(r"\[crypto\.([a-z_]+)\]\s*rc=(-?\d+)")


def parse_round_probe(text: str) -> dict:
    """把远端探针输出 `k=v` 多行 → 证据 dict。**纯函数**，缺项一律给 `None`（判不了 ≠ 通过）。

    探针键（由 `远端实盘.py::_probe_script` 产出）：
      `state`（容器 `/state` 的真实宿主目录）· `rounds_n` · `rounds_md5`（末行 md5）·
      `started`（`State.StartedAt`）· `last_rc`（最后一条 `[crypto.*] rc=` 行）
    """
    kv: dict[str, str] = {}
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if not ln or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        kv[k.strip()] = v.strip()

    def _int(v):
        try:
            return int(v) if v not in (None, "", "-") else None
        except ValueError:
            return None

    def _s(v):
        return None if v in (None, "", "-") else str(v)

    last_rc = _s(kv.get("last_rc"))
    m = _ROUND_RC_RE.search(last_rc or "")
    return {"state": _s(kv.get("state")),
            "rounds_n": _int(kv.get("rounds_n")),
            "rounds_md5": _s(kv.get("rounds_md5")),
            "started": _s(kv.get("started")),
            "last_rc": last_rc,
            "engine": (m.group(1) if m else None),
            "rc": (int(m.group(2)) if m else None)}


def first_round_gate(baseline: dict, current: dict, *, timeout_s: float = ROUND_GATE_DEFAULT_TIMEOUT_S,
                     elapsed_s: float = 0.0, expect_restart: bool = True,
                     require_rows: bool = True) -> dict:
    """纯函数：`(部署后基线, 现在)` → `{"state": ok|wait|fail, reasons, detail, …}`。

    | 判据 | 含义 | 不满足时叙述 |
    |:--|:--|:--|
    | `restarted` | `StartedAt` 变了 | 容器**没换**⇒ 部署没生效（或 compose 判定无变化） |
    | `rc_ok` | 出现**新的** `[crypto.*] rc=0` 行 | 没有新轮次 ⇒ 引擎没跑；有 rc≠0 ⇒ 点名 rc |
    | `rows_ok` | `magic_rounds.jsonl` 末行 md5 变了 | 没有新轮明细 ⇒ 轮次没落账（快路径跳过不算一轮业务） |

    `wait` / `fail` 的分界是 `elapsed_s < timeout_s`：等够时间还不满足 ⇒ `fail`（由调用方回滚）。
    `require_rows=False` 用于**非 magic 引擎**（没有轮明细文件）或"回滚后只看活没活"的场景。

    🔴 `state="unknown"`：**基线不可用 ⇒ 判不了，不等于失败**（2026-11-01 首版实测踩到）——
    基线若在 `docker compose up` **之后**才取，`StartedAt` 两边天然相同 ⇒ `restarted` 恒 False
    ⇒ 判据永远判不绿 ⇒ 等满 timeout 就把**健康部署**自动回滚掉（比没闸更糟）。
    调用方对 `unknown` 的处置：**不许据此回滚**（怪不到部署头上），但**也不许当成功**（要报红）。
    """
    reasons: list[str] = []
    if expect_restart and (baseline or {}).get("started") is None:
        return {"state": "unknown",
                "reasons": ["部署前基线缺 StartedAt（基线必须在 `up` 之前取）"],
                "detail": "无法判定首轮是否成功：部署前基线不可用"
                          "（**不许据此自动回滚**，但要报红）",
                "restarted": None, "rc_ok": False, "rows_ok": None,
                "last_rc": (current or {}).get("last_rc"),
                "rounds_n": (current or {}).get("rounds_n"),
                "baseline": baseline, "current": current}
    restarted = None
    if expect_restart:
        restarted = (baseline.get("started") is not None
                     and current.get("started") is not None
                     and baseline.get("started") != current.get("started"))
        if not restarted:
            reasons.append("容器 StartedAt 未变（部署没生效？）")

    rc_ok = (current.get("rc") == 0
             and current.get("last_rc") is not None
             and current.get("last_rc") != baseline.get("last_rc"))
    if not rc_ok:
        if current.get("last_rc") is None:
            reasons.append("调度器日志没有 `[crypto.*] rc=` 行 ⇒ 一轮都没跑")
        elif current.get("last_rc") == baseline.get("last_rc"):
            reasons.append("部署后没有**新的**轮次结论行 ⇒ 引擎没跑")
        else:
            reasons.append(f"最新一轮 rc={current.get('rc')}≠0（{str(current.get('last_rc'))[:120]}）")

    rows_ok = None
    if require_rows:
        b_md5, c_md5 = baseline.get("rounds_md5"), current.get("rounds_md5")
        if c_md5 is None:
            rows_ok = None                      # 没有轮明细文件 ⇒ 本引擎不适用（不算通过也不算红）
            reasons.append("无 magic_rounds.jsonl ⇒ 轮明细不适用（本判据对这一引擎不成立）")
        else:
            rows_ok = (b_md5 != c_md5)
            if not rows_ok:
                reasons.append("magic_rounds.jsonl 末行未变 ⇒ 没有新轮明细")

    ok = bool(rc_ok
              and (restarted is not False if expect_restart else True)
              and (rows_ok is not False))
    if ok:
        state = "ok"
    elif float(elapsed_s) < float(timeout_s):
        state = "wait"
    else:
        state = "fail"
    detail = ("首轮成功：" + (current.get("last_rc") or "")
              + (f"｜轮明细 {current.get('rounds_n')} 条" if current.get("rounds_n") is not None else ""))
    if not ok:
        detail = f"等 {float(elapsed_s):.0f}/{float(timeout_s):.0f}s 未达首轮成功 ⇒ " + "；".join(reasons)
    return {"state": state, "reasons": reasons, "detail": detail,
            "restarted": restarted, "rc_ok": rc_ok, "rows_ok": rows_ok,
            "last_rc": current.get("last_rc"), "rounds_n": current.get("rounds_n"),
            "baseline": baseline, "current": current}


def render(plan: dict, *, target: str = "") -> str:
    lines = [f"deploy-strategy {'→ ' + target if target else '(仅计划，未动服务器)'}"]
    for g in plan["gates"]:
        mark = "✓" if g.get("ok") else "✗"
        lines.append(f"  {mark} {g['id']}：{str(g.get('detail') or '')[:200]}")
    if plan.get("need"):
        n = plan["need"]
        lines.append(f"  窗口需求 {n['criterion']}｜实盘缓存窗口 {plan.get('cache_bars')} 根"
                     f"（按 KEEP_DAYS 与周期算出）")
    lines.append(f"  结论：{'可部署' if plan['allowed'] else '拒绝部署（' + str(plan['blocked_by']) + '）'}")
    # 🔴 DEF-20261104-06：**"判不了"必须与人读结论并列** —— 否则 skipped/unverified 的闸门
    #    会被读成"过了"（本单的病根就是这个：C17 恒 SKIP 被读成"没问题"）。
    if plan.get("unverified"):
        lines.append(f"  ⚠️ 未执行/判不了的闸门（**不是通过**）：{', '.join(map(str, plan['unverified']))}")
    return "\n".join(lines)


# ──────────────────── 自带 CLI：`python -m live_crypto.deploy --check-coverage <state 目录>` ──────
# 为什么要有（DEF-20261104-06 acceptance ③「能在容器台账上真跑、不许恒 SKIP」）：
#   部署闸门是库函数，过去只能在 `deploy-strategy` 里跑；而"目标清单覆盖持仓"这条判据
#   需要**容器 state 目录**（magic_rounds.jsonl + ledger.duckdb）。给它一条独立命令，
#   值守/复盘就能对着一份 state 副本（或 SSH 拉下来的目录）直接判，不必跑整条部署链。
# 退出码：0 = pass / 3 = warn（不判红但有告警）/ 1 = fail 或 nodata（判不了也不许当通过）/ 2 = bad_args。
def main(argv: list[str] | None = None) -> int:
    import argparse                                            # noqa: PLC0415
    ap = argparse.ArgumentParser(prog="live_crypto.deploy",
                                 description="部署闸门（G5 目标清单完整性）")
    ap.add_argument("--check-coverage", metavar="STATE_DIR",
                    help="对 state 目录跑 G5（读 magic_rounds.jsonl 末行 + ledger.duckdb 持仓）")
    ap.add_argument("--rounds-name", default="magic_rounds.jsonl")
    ap.add_argument("--ledger-name", default="ledger.duckdb")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.check_coverage:
        ap.print_help()
        return 2
    g = check_coverage(a.check_coverage, rounds_name=a.rounds_name, ledger_name=a.ledger_name)
    if a.json:
        print(json.dumps(g, ensure_ascii=False, default=str))
    else:
        print(f"{g['id']}：{g.get('state')}｜{g.get('detail')}")
        if g.get("why"):
            print(f"  证据缺口：{g['why']}")
    if not g.get("ok"):
        return 1
    return 3 if g.get("state") == "warn" else 0


if __name__ == "__main__":
    raise SystemExit(main())
