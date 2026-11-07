# -*- coding: utf-8 -*-
r"""deploy.py —— **一条命令的部署闸门**（P3/P4 的服务端无关部分）。

`远端实盘.py deploy-strategy` 只负责"传文件 / 写指针 / 验健康"，
**判不判得过**全在这里 —— 这样闸门可以离线跑回归（`tests/test_deploy_gate.py`），
不必连服务器、也不必真部署。

## 四道闸门（顺序固定，全过才允许切指针）

| # | 闸门 | 判什么 | 不通过怎么办 |
|:--|:--|:--|:--|
| G1 契约 | `load_spec()` 能载入 + 周期在支持集里 | 拒 |
| G2 准入 | **老板三条合格线**（`admission.evaluate`） | 拒；`--force` 可越（写 waiver） |
| G3 周期一致性 | 策略 `bars` 周期 == 实盘 `interval`（**硬门**，见方案书 P2） | 拒（不许用 5m 喂 4h 策略） |
| G4 窗口 parity | 同一策略在"长窗口 vs 实盘缓存窗口"上**目标逐位相同** | 拒（缓存窗口对这支策略不够长） |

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
                funding_fetch: Any = None) -> dict:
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
                now_ms=int(time.time() * 1000), fetch=funding_fetch)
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
        if int(sub.groupby("ts_code").size().min() or 0) < int(cache_bars):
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


def build_plan(strategy_file: Any, *, force: bool = False, skip_parity: bool = False,
               bars_df: Any = None, cache_bars: int | None = None, long_bars: int | None = None,
               engine_intervals: list[str] | None = None, report_root: Any = None,
               work_dir: Any = None, engine: str | None = None) -> dict:
    """跑全部闸门 → `{allowed, gates, spec, need, sha256, blocked_by}`。"""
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
    keep = int(cache_bars or max(
        bars_cache.KEEP_DAYS * bars_cache.bars_per_day(int(need["bar_ms"])),
        int(need["min_bars"])))          # 🔴 缓存窗口 = 真会用的那个长度（含 4h 行数下限）
    if skip_parity:
        g4 = {"id": "G4 窗口 parity", "ok": True, "state": "skipped",
              "detail": "按 --skip-parity 显式跳过（未验证项，会写进指针）"}
    else:
        g4 = gate_parity(bars_df, strategy_file, cache_bars=keep, long_bars=long_bars,
                         work_dir=work_dir, bar_ms=int(need["bar_ms"]), spec=spec)
    # 🔴 `--force` 只越"**没证据**"（vacuous/nodata/short），**不越"有反证"**（diff）：
    #    窗口会改信号是实打实的错误（DEF-20261027-14），不能用一句 force 抹掉。
    if force and not g4.get("ok") and g4.get("state") in {"vacuous", "nodata", "short", "weak"}:
        g4 = {**g4, "ok": True, "forced": True,
              "detail": str(g4.get("detail")) + "｜**--force 越过（已记 waiver）**"}
    gates += [g2, g3, g4]
    blocked = [g["id"] for g in gates if not g.get("ok")]
    return {"allowed": not blocked, "gates": gates, "blocked_by": blocked,
            "spec": spec, "need": need, "sha256": sha256_of(strategy_file),
            "cache_bars": keep, "detail": "全部闸门通过" if not blocked else "；".join(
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
    return "\n".join(lines)
