# -*- coding: utf-8 -*-
r"""quotes.py —— 实时行情一跳：**当天快照 → 当天日线 partial bar**（17:30 日更前的先手）。

为什么需要：本仓当天数据要等日更才入库，而盘中/盘后的"今天"其实已经可用。本层把当天从
免费源直接取回来，供两条用途：
  ① `live watch`  —— 盘中/盘后**持仓风控与状态快照**（不依赖指标库）；
  ② `live run --realtime` —— 把当天 partial bar **注入**物化 bars 出**预演信号**。

🔴 2026-10-12 改口径（实测驱动）：**取数正本 = `scripts\v2\落地\实时快照.py`（批量快照）**。
   · 旧路径 = `分钟备用通道.py`（逐码 1min 再聚合）：实测 994 码 = **994 请求 / 200.7s**，
     且**没有成交额**（只能 vol×close 估算）、**不覆盖北交所**（该通道注释自陈）；
   · 新路径 = 腾讯 `qt.gtimg.cn` 批量快照（batch=80，实测 456 码 **6 请求 / 0.73s**），
     带**真实成交额**、覆盖沪深京；通道结构照移植源（mootdx 主 / 腾讯备）。
   · 单位按本仓归一：价格 = 元、vol = **股**、amount = **元**（与 biz.day_adj 同口径）。

口径（逐条进报告）：
  · **快照只有当天有效** ⇒ 非当天一律 fail-closed（历史日走正式口径 `live run --date D`）；
  · `partial`：快照时间戳 < 15:00（或取不到）⇒ 当天 bar 未走完（盘中预演须显式声明）；
  · 停牌/无成交（price<=0）不算数据 ⇒ 进 missing，与"源缺/通道挂"分开记账。
"""

import datetime as _dt
import os
import sys

import pandas as pd

from . import config

#: 收盘 HHMM：快照时间戳（as_of）早于它 ⇒ 当天 bar 未走完
MARKET_CLOSE_HM = "1500"

#: 批量请求的标的数（与落地层缺省一致；1000 码单请求会静默失败，实测）
BATCH = 80


def _fetcher():
    """取数一跳（**不在本应用里重写协议**：唯一正本在 scripts\v2\落地\实时快照.py）。"""
    d = str(config.ROOT / "scripts" / "v2" / "落地")
    if d not in sys.path:
        sys.path.insert(0, d)
    from 实时快照 import fetch_snapshot
    return fetch_snapshot


def fetch_day_bars(codes: list, date: str, *, batch: int = BATCH, source_order=None,
                   now=None) -> dict:
    """批量快照 → 当天日线 partial bar（**按码分派**：期货走 `quotes_fut`，其余走 A 股通道）。

    期货规范码（`MA0.CZCE` / `RB2701.SHFE`）与 A 股码（`600000.SH`）**不许混在一次快照里** ——
    两域的"今天"含义不同（期货有 trading_day / 夜盘归属、且**源侧没有成交额**）⇒ 混取必然有人读错。

    返回 {bars, missing, errors, sources, channel, requests, date, partial, as_of, fetched_at}；
    `bars[code] = {raw_open, raw_high, raw_low, raw_close, last_close, vol(股), amount(元),
    quote_ts, source}`；期货另带 `trading_day` / `oi`、`amount` 恒 None。
    """
    from . import quotes_fut
    if codes and all(quotes_fut.is_fut_symbol(c) for c in codes):
        return quotes_fut.fetch_fut_day_bars(codes, date, now=now)
    if any(quotes_fut.is_fut_symbol(c) for c in codes):
        raise ValueError("快照标的集里**同时**有期货码与 A 股码 —— 两域口径不同（交易日/成交额），"
                         "请分开取数（期货：`MA0.CZCE` 形态；A 股：`600000.SH` 形态）")
    d8 = str(date).replace("-", "")
    today = _dt.date.today().strftime("%Y%m%d")
    if d8 != today:
        raise ValueError(
            f"实时快照只有**当天**（请求 {d8}，今天 {today}）：历史日请走正式口径 "
            f"`live run --date {d8}`（等日更入库），不许用快照顶替")
    fetch = _fetcher()
    kw = {"batch": int(batch)}
    if source_order:
        kw["source_order"] = tuple(source_order)
    res = fetch(list(codes), **kw)
    bars, sources = {}, {}
    for c, b in res["bars"].items():
        bars[c] = {"raw_open": b.get("raw_open"), "raw_high": b.get("raw_high"),
                   "raw_low": b.get("raw_low"), "raw_close": b["raw_close"],
                   "last_close": b.get("last_close"), "vol": b.get("vol"),
                   "amount": b.get("amount"), "quote_ts": b.get("quote_ts"),
                   "source": b.get("source")}
        sources[c] = b.get("source")
    as_of = res.get("as_of") or ""
    partial = bool(bars) and (not as_of or as_of < MARKET_CLOSE_HM)
    return {"bars": bars, "missing": list(res["missing"]), "errors": dict(res["errors"]),
            "sources": sources, "channel": res.get("source"), "requests": res.get("requests"),
            "date": d8, "partial": partial, "as_of": as_of or None,
            "fetched_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def snapshot_dir(date: str):
    d = str(date).replace("-", "")
    out = config.DATA_DIR / "intraday" / f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def save_snapshot(res: dict) -> str:
    """落盘快照（列契约：ts_code + raw OHLC + last_close + vol/amount + quote_ts + source）。

    期货另带 `trading_day`（夜盘归属后的交易日）与 `oi`（持仓量）—— **列随数据出现而出现**，
    A 股快照的列不变（下游读 parquet 时按列名取，不该假设列数）。
    """
    hhmm = _dt.datetime.now().strftime("%H%M")
    p = snapshot_dir(res["date"]) / f"{hhmm}.parquet"
    cols = ["ts_code", "raw_open", "raw_high", "raw_low", "raw_close", "last_close",
            "vol", "amount", "quote_ts", "source"]
    extra = [c for c in ("trading_day", "oi") if any(c in b for b in res["bars"].values())]
    rows = [{"ts_code": c, **{k: b.get(k) for k in cols[1:] + extra}}
            for c, b in res["bars"].items()]
    df = pd.DataFrame(rows, columns=cols + extra)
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
