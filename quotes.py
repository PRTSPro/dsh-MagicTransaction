# -*- coding: utf-8 -*-
r"""quotes.py —— 实时行情一跳：**当天 1min → 当天日线 partial bar**（二期，盘中/盘后均可跑）。

为什么需要：本仓当天数据要等 17:30 日更才入库，而收盘（15:00）后行情就已经完整了。
本层把"当天"从免费源直接取回来，供两条用途：
  ① `live watch`  —— 盘中/盘后**持仓风控与状态快照**（不依赖指标库）；
  ② `live run --realtime` —— 把当天 partial bar **注入**物化 bars 出**预演信号**（17:30 前的先手）。

口径（写死在这里，报告里逐条声明）：
  · 取数正本 = `scripts\v2\落地\分钟备用通道.py::fetch_m1_any`（腾讯主 + 东财备，**同一腾讯端点**）；
  · 行契约 `(d8, HHMM, open, high, low, close, vol_手)`；聚合：open=首根、high=max、low=min、
    close=末根、vol=Σ手 **×100 → 股**（与 `biz.day_adj.vol` 同口径）；
  · **无成交额**（两源 m1 都不给）⇒ 成交额一律"未检测"，不造数；
  · **北交所（.BJ）源不覆盖** ⇒ 明确进 missing；
  · 源返回空 ≠ 失败：停牌/窗口外也会空 —— 缺失与异常分开记账。
"""
from __future__ import annotations

import datetime as _dt
import os
import sys
import time

import pandas as pd

from . import config

#: 单码重试次数与间隔（腾讯偶发空返回；日更主通道是"空 ×4 才判失败"，这里取 3）
RETRIES = 3
SLEEP_S = 0.35


def _fetcher():
    """取数一跳（不在本应用里重写协议：唯一正本在 scripts\v2\落地）。"""
    d = str(config.ROOT / "scripts" / "v2" / "落地")
    if d not in sys.path:
        sys.path.insert(0, d)
    from 分钟备用通道 import fetch_m1_any
    return fetch_m1_any


def aggregate_day(rows: list, date8: str) -> dict | None:
    """纯函数：1min 行 → 当天日线 partial bar（便于单测，不联网）。"""
    df = pd.DataFrame(rows, columns=["d8", "hm", "open", "high", "low", "close", "vol_lot"])
    df = df.loc[df["d8"].astype(str) == str(date8)]
    if not len(df):
        return None
    df = df.sort_values("hm")
    return {"raw_open": float(df.iloc[0]["open"]), "raw_high": float(df["high"].max()),
            "raw_low": float(df["low"].min()), "raw_close": float(df.iloc[-1]["close"]),
            "vol": float(df["vol_lot"].sum()) * 100.0,        # 手 → 股
            "bars_1m": int(len(df)), "first_hm": str(df.iloc[0]["hm"]),
            "last_hm": str(df.iloc[-1]["hm"])}


def fetch_day_bars(codes: list, date: str, *, retries: int = RETRIES,
                   sleep: float = SLEEP_S, progress=None) -> dict:
    """逐码取当天 1min 并聚合。返回 {bars, missing, errors, sources, date, fetched_at}。"""
    fetch = _fetcher()
    d8 = str(date).replace("-", "")
    bars, missing, errors, sources = {}, [], {}, {}
    for i, code in enumerate(codes):
        rows = None
        for _ in range(int(retries)):
            try:
                ch, rows = fetch(code, [d8])
            except Exception as e:                       # noqa: BLE001
                errors[code] = f"{type(e).__name__}: {e}"
                rows = None
            if rows:
                sources[code] = ch
                break
            time.sleep(float(sleep))
        agg = aggregate_day(rows, d8) if rows else None
        if agg is None:
            missing.append(code)
            errors.setdefault(code, "无数据（停牌/窗口外/源空返回）")
        else:
            bars[code] = {**agg, "source": sources.get(code)}
        if progress:
            progress(i + 1, len(codes), code)
    # 盘中判据：最后一根 1min 早于 15:00 ⇒ 当天 bar **未走完**（预演口径须显式声明）
    last = max([v["last_hm"] for v in bars.values()], default="") if bars else ""
    partial = bool(last) and last < "1500"
    return {"bars": bars, "missing": missing, "errors": errors, "sources": sources,
            "date": d8, "partial": partial, "as_of": last,
            "fetched_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def snapshot_dir(date: str):
    d = str(date).replace("-", "")
    out = config.DATA_DIR / "intraday" / f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def save_snapshot(res: dict) -> str:
    """落盘快照（列契约固定：ts_code + raw OHLC + vol + bars_1m + source）。"""
    hhmm = _dt.datetime.now().strftime("%H%M")
    p = snapshot_dir(res["date"]) / f"{hhmm}.parquet"
    rows = []
    for code, b in res["bars"].items():
        rows.append({"ts_code": code, "raw_open": b["raw_open"], "raw_high": b["raw_high"],
                     "raw_low": b["raw_low"], "raw_close": b["raw_close"], "vol": b["vol"],
                     "bars_1m": b["bars_1m"], "first_hm": b["first_hm"],
                     "last_hm": b["last_hm"], "source": b.get("source")})
    df = pd.DataFrame(rows, columns=["ts_code", "raw_open", "raw_high", "raw_low", "raw_close",
                                     "vol", "bars_1m", "first_hm", "last_hm", "source"])
    df["partial"] = bool(res.get("partial"))     # 当天是否未走完（盘中跑）
    df["as_of"] = res.get("as_of")
    tmp = p.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, p)
    return str(p)


def load_snapshot(date: str, path: str | None = None) -> "pd.DataFrame":
    """读快照：给路径读路径；否则读该日**最新**一份。"""
    if path:
        return pd.read_parquet(path)
    files = sorted(snapshot_dir(date).glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"该日无快照：{snapshot_dir(date)}（先 python -m live snapshot）")
    return pd.read_parquet(files[-1])
