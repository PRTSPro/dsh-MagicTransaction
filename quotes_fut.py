# -*- coding: utf-8 -*-
r"""quotes_fut.py —— **期货**实时快照一跳：新浪 `nf_` 批量快照 → 当天 partial bar。

为什么单开一个模块（不复用 `quotes.py` 的 A 股通道）：
  · A 股通道是腾讯批量 + mootdx，**对国内商品期货一条都拿不到**（实测 `v_pv_none_match`）；
  · 期货的"今天"有两种含义（**自然日** vs **trading_day**，夜盘 21:00 起归下一交易日），
    而 A 股口径里时间只有一种 —— 混在一个函数里必然有人读错。

源与契约（**实测正本**：`工作区\期货接续_20261013\_probe\期货实时源探源.md`，282 份原始字节留痕）：
  · `GET https://hq.sinajs.cn/list=nf_MA0,nf_RB0,...`，**必须带 `Referer: https://finance.sina.com.cn`**
    （缺它 = 403；**不是可选头**）；响应 **GBK**；单码 **44 字段**（商品期货）；
  · **一次请求实测能回 600 码**（49 个合约 1 次即可），实测无触发限流（60 次 @0.25s = 60/60）；
  · 字段：`f1`=HHMMSS（**秒级**）、`f2/f3/f4`=开/高/低、`f8`=最新价、`f13`=持仓、`f14`=当日累计量、
    `f17`=**自然日**（🔴 夜盘时它**不跳日** ⇒ 归属必须自己算）。
  · 🔴 **源侧没有成交额** ⇒ 本通道 `amount` 恒 `None`（要额得另配东财，见探源 §2.4）。
  · 🔴 **CFFEX（股指/国债）是 50 字段的另一套结构** —— 本仓 49 合约不含它；真扩到 CFFEX 必须
    按交易所显式分派，否则**静默错位**（不报错、数全错）。

trading_day 归属（**唯一判据 = 快照自带的时间戳**，不用本机日期）：
  见 `trading_day_of_snapshot()` —— 与 `期货规则.Calendar.trading_day()`（**面向 bar**、阈值 18:00）
  **刻意不同**：快照会落在 15:00~21:00 的"无 bar 空档"，用 18:00 阈值会把 20:41 的快照错判成次一交易日。
"""

from __future__ import annotations

import datetime as _dt
import re
import sys

from . import config

#: 国内期货交易所后缀（与 `strategy.sources` 的 `_FUT_CONT_RE` 同集合）
FUT_EXCHANGES = ("CZCE", "DCE", "SHFE", "INE", "GFEX", "CFFEX")

#: 新浪批量上限：实测 600 码单请求仍全回；49 码用 1 次就够，留足余量
BATCH = 60

SINA_URL = "https://hq.sinajs.cn/list="
SINA_REFERER = "https://finance.sina.com.cn"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

#: 商品期货快照字段数（CFFEX 是 50 ⇒ 显式拒绝，见模块 docstring）
N_FIELDS = 44

#: 夜盘窗口：21:00 起算下场，00:00~03:00 属于**当日**（若当日开市）
NIGHT_FROM_HOUR = 21
NIGHT_END_HOUR = 3


def is_fut_symbol(code) -> bool:
    """`MA0.CZCE` / `RB2701.SHFE` ⇒ True；`600000.SH` ⇒ False。"""
    s = str(code or "").strip().upper()
    return "." in s and s.rsplit(".", 1)[1] in FUT_EXCHANGES


def calendar():
    """交易日历 + 夜盘归属（**复用落地/质检的正本**，不新写一份规则）。"""
    v2 = str(config.ROOT / "scripts" / "v2")
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import 期货规则 as FR                                     # noqa: PLC0415
    import 交易日历 as CAL                                    # noqa: PLC0415
    days = CAL.open_days(CAL.load_calendar_or_exit())
    return FR.Calendar(days)


def trading_day_of_snapshot(ts: _dt.datetime, cal) -> str | None:
    r"""快照时刻 → **trading_day**（夜盘 21:00 起归下一交易日）。

    | 快照时刻（Asia/Shanghai） | 归属 | 依据 |
    |:--|:--|:--|
    | 周五 21:05 | **下周一** | 夜盘 21:00 起属于"严格晚于当日"的下一个交易日 |
    | 周六 00:30 | **下周一** | 跨零点的夜盘尾段仍属那场夜盘 ⇒ 当日（周六）不开市 ⇒ 下一个交易日 |
    | 周二 00:30 | **周二** | 同上，但周二**开市** ⇒ 就是当日 |
    | 周二 09:30 / 15:30 / 20:40 | **周二** | 日盘与"日盘后夜盘前"的空档都属当日 |
    | 周六 12:00 | `None` | 非开市日的空档 ⇒ 调用方丢弃（快照明说"没行情"） |

    ⚠️ **与 `期货规则.Calendar.trading_day()` 的差别**：那个函数阈值是 **18:00**，因为它的输入是
    **bar**（bar 绝不会出现在 15:00~21:00 之间）⇒ 用 18:00 是安全的；而**快照**会落在那段空档里
    （实测 20:41 拿到的是 15:00 收盘的静态快照），用 18:00 会把 20:41 错判成次一交易日。
    规则正本仍只在 `Calendar`（`is_open`/`next_open`）里，本函数只负责"窗口划分"。
    """
    d = ts.strftime("%Y%m%d")
    if ts.hour >= NIGHT_FROM_HOUR:
        return cal.next_open(d)
    if ts.hour < NIGHT_END_HOUR:
        return d if cal.is_open(d) else cal.next_open(d)
    return d if cal.is_open(d) else None


def _session():
    import requests                                          # noqa: PLC0415
    s = requests.Session()
    s.trust_env = False          # 铁律：本机注册表级代理会劫持 TLS（见「环境与运行」）
    s.headers.update({"User-Agent": _UA, "Referer": SINA_REFERER})
    return s


def fetch_spot(symbols: list, *, sess=None, batch: int = BATCH) -> dict:
    """规范码（`MA0.CZCE`）→ 新浪快照。**少一条即进 missing，绝不静默丢**。

    返回 `{spot, missing, errors, requests, raw_bytes}`；`spot[sym]` 见字段表。
    """
    syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    bad = [s for s in syms if not is_fut_symbol(s)]
    if bad:
        raise ValueError(f"不是期货规范码：{bad[:5]}（应为 `MA0.CZCE` 这类 `码.交易所`）")
    s = sess or _session()
    out, missing, errors = {}, [], {}
    n_req = 0
    for i in range(0, len(syms), int(batch)):
        chunk = syms[i:i + int(batch)]
        # 🔴 新浪码**必须保持大写**：`nf_MA0` 有数据、`nf_ma0` 返回 `""`（2026-10-13 真机实测；
        #    首版自作聪明地 `.lower()` ⇒ 49 个合约**全部** missing，而 HTTP 200、无异常
        #    —— 这类"源侧静默空回"只能靠"把 missing 如实报出来"的判据兜住）。
        #    上游 `syms` 已 `.upper()`，此处 `.upper()` 是**幂等防线**（防有人把上游的 upper 去掉）。
        code_of = {sym: sym.split(".")[0].upper() for sym in chunk}
        url = SINA_URL + ",".join("nf_" + c for c in code_of.values())
        try:
            r = s.get(url, timeout=15)
            r.raise_for_status()
        except Exception as e:                               # noqa: BLE001
            for sym in chunk:
                errors[sym] = f"{type(e).__name__}: {e}"
            missing.extend(chunk)
            continue
        n_req += 1
        txt = r.content.decode("gbk", "replace")
        got = {k.upper(): v for k, v in
               re.findall(r'hq_str_nf_([A-Za-z0-9]+)="([^"]*)"', txt)}
        for sym, code in code_of.items():
            v = got.get(code.upper())
            if not v:                                        # 源侧对不存在/未上市返回空串
                missing.append(sym)
                continue
            p = v.split(",")
            if len(p) != N_FIELDS:
                errors[sym] = (f"字段数 {len(p)} != {N_FIELDS}"
                               f"（CFFEX 是 50 字段的另一套结构，本仓 49 合约不含它）")
                missing.append(sym)
                continue
            try:
                hhmmss = p[1].zfill(6)
                ts = _dt.datetime.strptime(f"{p[17]} {hhmmss}", "%Y-%m-%d %H%M%S")
                out[sym] = {
                    "ts": ts, "quote_ts": hhmmss,
                    "open": float(p[2]), "high": float(p[3]), "low": float(p[4]),
                    "last": float(p[8]), "prev_settle": float(p[10]),
                    "oi": float(p[13]), "volume": float(p[14]),
                    "amount": None,      # 🔴 源侧没有成交额（要额走东财，见探源 §2.4）
                    "source": "sina-nf",
                }
            except (ValueError, IndexError) as e:            # noqa: PERF203
                errors[sym] = f"解析失败：{type(e).__name__}: {e}"
                missing.append(sym)
    return {"spot": out, "missing": missing, "errors": errors,
            "requests": n_req, "raw_bytes": len(txt.encode("utf-8", "replace")) if n_req else 0}


def fetch_fut_day_bars(codes: list, date: str, *, sess=None, now: _dt.datetime | None = None) -> dict:
    r"""期货快照 → 当天 partial bar（**返回契约与 `quotes.fetch_day_bars` 同形** + 期货专有字段）。

    额外字段：`trading_day`（夜盘归属后的交易日）、`stale`（快照时间戳落后本机 >15 分钟的合约数）。
    `partial`：`trading_day` **未收盘**（`Calendar.session_closed` 判 15:00 界）⇒ True。
    """
    d8 = str(date).replace("-", "")
    now = now or _dt.datetime.now()
    today = now.strftime("%Y%m%d")
    if d8 != today:
        raise ValueError(
            f"实时快照只有**当天**（请求 {d8}，今天 {today}）：历史日请走正式口径 "
            f"`live run --date {d8}`（等日更入库），不许用快照顶替")
    cal = calendar()
    res = fetch_spot(list(codes), sess=sess)
    spot = res["spot"]
    if not spot:
        return {"bars": {}, "missing": sorted(set(res["missing"])), "errors": res["errors"],
                "sources": {}, "channel": "sina-nf", "requests": res["requests"],
                "date": d8, "trading_day": None, "partial": False, "as_of": None, "stale": 0,
                "fetched_at": now.strftime("%Y-%m-%d %H:%M:%S")}
    # 🔴 **当前场次 = 最新一条快照的归属**（2026-10-13 实测踩过：49 个合约一次性快照会算出
    #    3 个 trading_day —— `20260909`/`20261013`/`20261014`：不活跃合约的最后成交停在很久以前，
    #    它们的 f1/f17 是**陈旧值**）。判据：以最新时刻定场次，**其余按"陈旧/不属于本场次"剔出**
    #    （进 missing 并写明原因）—— 绝不把陈旧价当今天的 bar 喂下去（探源报告 §3.4 的"闭市退化"同理）。
    newest = max(sp["ts"] for sp in spot.values())
    session_day = trading_day_of_snapshot(newest, cal)
    if session_day is None:
        raise RuntimeError(f"最新快照时刻 {newest} 落在非开市窗口 —— 源侧全是静态残留，拒用")
    bars, sources, stale, off_session = {}, {}, [], []
    for sym, sp in spot.items():
        ts = sp["ts"]
        td = trading_day_of_snapshot(ts, cal)
        if td != session_day:
            off_session.append(sym)
            res["errors"][sym] = (f"快照陈旧：最后成交 {ts}（trading_day={td}）不属于当前场次 "
                                  f"{session_day} —— 按无数据剔出")
            continue
        if not (sp["last"] > 0):
            res["missing"].append(sym)       # 停牌/无成交 ⇒ 不算数据（与 A 股通道同口径）
            res["errors"].setdefault(sym, "最新价 <= 0（停牌/闭市无成交）")
            continue
        if abs((now - ts).total_seconds()) > 15 * 60:
            stale.append(sym)                # 只报数：收盘后的静态快照**本来就**如此
        bars[sym] = {"raw_open": sp["open"], "raw_high": sp["high"], "raw_low": sp["low"],
                     "raw_close": sp["last"], "last_close": sp["prev_settle"],
                     "vol": sp["volume"], "amount": sp["amount"],
                     "oi": sp["oi"], "quote_ts": sp["quote_ts"], "source": sp["source"],
                     "trading_day": td}
        sources[sym] = sp["source"]
    res["missing"].extend(off_session)
    td = session_day
    as_of = max((b["quote_ts"] for b in bars.values()), default="")
    partial = not cal.session_closed(td, now)
    return {"bars": bars, "missing": sorted(set(res["missing"])), "errors": res["errors"],
            "sources": sources, "channel": "sina-nf", "requests": res["requests"],
            "date": d8, "trading_day": td, "partial": partial, "as_of": as_of or None,
            "stale": len(stale), "off_session": len(off_session),
            "session_at": newest.strftime("%Y-%m-%d %H:%M:%S"),
            "fetched_at": now.strftime("%Y-%m-%d %H:%M:%S")}
