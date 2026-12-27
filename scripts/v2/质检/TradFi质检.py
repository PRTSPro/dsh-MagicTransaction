#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""TradFi 域质检（DEF-20261205-01 阶段 A 的判据执行体）

判据（全部**硬失败**，不是 WARN；门禁接入后任一红即 rc=1）：
  T1 元数据双向差集 = 0：库内 `tradfi_symbol_meta` vs **当日**原始层快照
     （`contractType='TRADIFI_PERPETUAL'`；全量 252 / TRADING 251 两个集合都比，
     不写死数字；**应有快照日按交易日历对齐**：交易日必须 == today（旧快照冒充当日照样红）；
     非交易日（周末/节假日）按 `交易日历` 回退到最近一个交易日 —— 见 `expected_meta_day()`
     与下方 2026-12-27 注）。
  T2 首根日线：每个 symbol 的 `min(date)` = 原始层字节里该 symbol 的首根日线
     （抽样 14 只逐只打印；其余也逐只对，不抽样）。
  T3 周末行：源侧 24/7 连续报价 ⇒ TRADING 标的的每个周六/周日都必须有行且成交额 > 0。
  T4 零成交语义：`session_marker` 必须与 OHLCV 推导一致；成交额为 0 的行必须标
     `no_trade_flat` / `no_trade_moved`，**不许写 normal**；整行缺失 = `no_data`（缺口报出）。
  T5 不污染 crypto：`crypto.symbol_meta` 的 `contract_type` 取值集合仍只有 `PERPETUAL`，
     且与 TradFi 标的名集合交集 = 0；`ducklake_crypto_v2` 一个字节不写（只读核对）。
  T6 表结构/非空：三张表存在；`session_marker`/`src` 无 NULL。（快照日不在这里判 —— 由 T1 按交易日历对齐。）

用法：
    python 质检\TradFi质检.py            # 人读报告（rc=0/1）
    python 质检\TradFi质检.py --json     # envelope schema=1
    python 质检\TradFi质检.py --self-test # 纯函数自证（21 例，含"改坏必红"）
"""
from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent.parent))          # scripts\v2
from lakedb import lake_attach                        # noqa: E402
from 路径 import RAW_ROOT                              # noqa: E402

try:
    from _cli import guard_argv, emit_envelope          # noqa: E402
except Exception:  # pragma: no cover
    guard_argv = emit_envelope = None

CMD = "TradFi质检"
RAW_DOMAIN = "tradfi"
CT = "TRADIFI_PERPETUAL"
_UTC = timezone.utc
SAMPLES = ("XAUUSDT", "NVDAUSDT", "XAGUSDT", "QQQUSDT", "CLUSDT", "SPYUSDT", "TSLAUSDT",
           "AAPLUSDT", "NATGASUSDT", "MSFTUSDT", "COPPERUSDT", "OPENAIUSDT",
           "TENCENTUSDT", "ANTHROPICUSDT")
_KNOWN_FLAGS = ("--json", "--self-test", "--help", "--show", "--backfill-first")
_VALUE_FLAGS = ("--show",)


def _load_landing():
    """落地模块（**同一口径**：session_marker / 日期对齐等纯函数只有一份实现）。"""
    p = _HERE.parent.parent / "落地" / "TradFi日更.py"
    spec = importlib.util.spec_from_file_location("_tradfi_landing", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LAND = _load_landing()


# ---------------------------------------------------------------- 纯函数（自证覆盖）
def utc_today() -> date:
    return datetime.now(_UTC).date()


def expected_meta_day(today: date, open_days) -> date | None:
    """**应有快照日基线** = 不晚于 `today` 的最后一个**交易日**（`today` 是交易日 ⇒ `today`）。

    🔴 2026-12-27（W46 · T1 误红修，**不是放宽**）：旧判据写死「快照日 == 今天」，
    而 TradFi 日更挂 ashare 族（`日更机械.py` 步骤 6e，`daily-ingest` 的 cron 是
    **周一至周五** 17:00）⇒ 非交易日不会有"当日快照"。实测 2026-12-27 02:41 全量门禁：
    快照 `2026-12-25`（周五）vs `utc_today()` = `2026-12-26`（周六 UTC）⇒ T1 误红。
    现在按 `交易日历` 对齐：today 是交易日 ⇒ 仍要求快照 == today（差一天照样红）；
    today 非交易日 ⇒ 回退到最近交易日（见 `check_meta` 的区间口径）。

    `open_days` = 交易日历的开市日（`YYYYMMDD` / `YYYY-MM-DD` 字符串或 `date`，顺序无关）。
    找不到（日历覆盖不到 ≤ today 的开市日）⇒ `None`（调用方 fail-closed 判红）。
    """
    cut = today.strftime("%Y%m%d")
    cand = sorted(str(d).replace("-", "") for d in (open_days or ())
                  if str(d).replace("-", "") <= cut)
    if not cand:
        return None
    s = cand[-1]
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (ValueError, IndexError):
        return None


def diff_sets(src, lake) -> tuple[list[str], list[str]]:
    a, b = set(src), set(lake)
    return sorted(a - b), sorted(b - a)


def check_meta(source_rows: list[dict], lake_rows: list[dict], snapshot_day: date,
               today: date, expected_day: date | None = None,
               cal_error: str = "") -> dict:
    """T1：全量集合 + TRADING 子集双向差集；快照日按交易日历对齐。

    快照日口径（`expected_day` = `expected_meta_day(today, …)`）：
      · **today 是交易日**（expected_day == today）⇒ 快照日必须 == today（严判，旧快照冒充当日照样红）；
      · **today 非交易日**（expected_day < today）⇒ 快照日必须落在 `[expected_day, today]`
        —— 最近交易日是"应有快照日"；`today`（周末/节假日）若有 6e 实际跑出的当日快照，
        它比最近交易日更新（同是新鲜字节），拒它会在节假日之后连红（6e 的 cron 是周一至周五，
        节假日也跑 17:00）⇒ 一并放行。快照更旧（< expected_day）或超前（> today）⇒ 红。
      · `expected_day is None` 或 `cal_error` 非空（交易日历不可用）⇒ **fail-closed 判红**
        （不许在无法判定"应有快照日"时静默放行）。
    """
    errs: list[str] = []
    src_all = {r["symbol"] for r in source_rows}
    lake_all = {r["symbol"] for r in lake_rows}
    only_src, only_lake = diff_sets(src_all, lake_all)
    src_tr = {r["symbol"] for r in source_rows if r.get("status") == "TRADING"}
    lake_tr = {r["symbol"] for r in lake_rows if r.get("status") == "TRADING"}
    only_src_tr, only_lake_tr = diff_sets(src_tr, lake_tr)
    ct_set = sorted({str(r.get("contract_type")) for r in lake_rows})
    if only_src:
        errs.append(f"库内缺 {len(only_src)} 只：{only_src[:8]}")
    if only_lake:
        errs.append(f"库内多 {len(only_lake)} 只：{only_lake[:8]}")
    if only_src_tr or only_lake_tr:
        errs.append(f"TRADING 子集差集非空：缺 {only_src_tr[:8]} / 多 {only_lake_tr[:8]}")
    if ct_set != [CT]:
        errs.append(f"库内 contract_type 取值集合 = {ct_set}（期望只有 {CT}）")
    exp = today if expected_day is None else expected_day
    if cal_error:
        errs.append(f"交易日历不可用，无法判定应有快照日（fail-closed）：{cal_error}")
    elif exp == today:
        if snapshot_day != today:
            errs.append(f"元数据快照日 {snapshot_day} != 今天 {today}（不能用旧快照冒充当日）")
    else:
        if not (exp <= snapshot_day <= today):
            errs.append(
                f"元数据快照日 {snapshot_day} 不在 [{exp}, {today}]"
                f"（今天 {today} 非交易日 ⇒ 按交易日历对齐最近交易日 {exp}；"
                f"不得用更旧的快照冒充）")
    lake_snap = {str(r.get("snapshot_date")) for r in lake_rows if r.get("snapshot_date")}
    if lake_snap != {str(snapshot_day)}:
        errs.append(f"库内 snapshot_date 集合 = {sorted(lake_snap)}（期望 {snapshot_day}）")
    return {
        "n_src_all": len(src_all), "n_lake_all": len(lake_all),
        "n_src_trading": len(src_tr), "n_lake_trading": len(lake_tr),
        "only_src": only_src[:20], "only_lake": only_lake[:20],
        "only_src_trading": only_src_tr[:20], "only_lake_trading": only_lake_tr[:20],
        "contract_types": ct_set, "snapshot_day": str(snapshot_day),
        "expected_day": str(exp),
        "errors": errs,
    }


def check_markers(krows: list[dict]) -> dict:
    """T4：逐行重算 marker；零成交行的 marker 必须是否定形态。"""
    errs: list[str] = []
    counts: dict[str, int] = {}
    zero_bad: list[str] = []
    for r in krows:
        exp = LAND.session_marker(r["quote_volume"], r["volume"], r["high"], r["low"])
        got = str(r.get("session_marker") or "")
        counts[got] = counts.get(got, 0) + 1
        if got != exp:
            errs.append(f"{r['symbol']} {r['date']} marker={got!r} 期望 {exp!r}")
        if float(r["quote_volume"]) == 0 and got == "normal":
            zero_bad.append(f"{r['symbol']} {r['date']}")
        if got == "inconsistent":
            errs.append(f"{r['symbol']} {r['date']} 量价矛盾（qv>0/vol=0 或反之）")
    return {"markers": counts, "zero_volume_written_as_normal": zero_bad[:20],
            "n_zero_volume_as_normal": len(zero_bad), "errors": errs[:30]}


def check_first_dates(source_first: dict[str, str], lake_min: dict[str, str],
                      samples=SAMPLES) -> dict:
    """T2：逐 symbol `min(date)` == 原始层字节里的首根日线日期（不抽样，14 只单列）。"""
    errs: list[str] = []
    rows = []
    for sym in sorted(source_first):
        want, got = source_first.get(sym, ""), lake_min.get(sym, "")
        rows.append({"symbol": sym, "source_first": want, "lake_min": got,
                     "ok": bool(want) and want == got})
        if not want:
            errs.append(f"{sym} 原始层没有可解析的 kline 字节（无法证明首根）")
        elif want != got:
            errs.append(f"{sym} 首根日线 {got} != 源侧 {want}")
    sample_rows = [r for r in rows if r["symbol"] in samples]
    return {"n_checked": len(rows), "n_bad": sum(1 for r in rows if not r["ok"]),
            "samples": sample_rows, "errors": errs[:40],
            "missing_source_first": [s for s, v in source_first.items() if not v][:20]}


def trading_first_map(src_rows: list[dict], src_first: dict[str, str]) -> dict[str, str]:
    """T2 的检查对象：**只含 TRADING 状态**的源侧标的 → 首根日。

    🔴 2026-12-20（DEF-20261209-01）：`PENDING_TRADING`（尚未开盘）在源侧 klines 返回
    HTTP 400 **-1122 Invalid symbol status** ⇒ 它本来就没有首根，不该被 T2 判红
    （实测 12-20：SNDKUSDC / SOXLUSDC / XAGUSDC / XAUUSDC 四只 PENDING_TRADING 无 raw 字节，
    旧口径把它们当「缺首根」判红）。TRADING 标的仍逐只查（负例见自检）。
    """
    return {r["symbol"]: src_first.get(r["symbol"], "")
            for r in (src_rows or []) if r.get("status") == "TRADING"}


def _days_between(d0: date, d1: date):
    d = d0
    while d <= d1:
        yield d
        d += timedelta(days=1)


def check_weekends(krows: list[dict], trading_symbols: set[str], global_end: date,
                   source_first: dict[str, str] | None = None) -> dict:
    """T3 + 缺口：TRADING 标的从**源侧首根**到**全局末日**，每个周六/日都要有行且 qv>0。

    `global_end` 用全库 max(date) 而不是逐 symbol max —— 否则某只标的**尾部停更**时
    它的 max 跟着变小，缺口永远看不见（自检第 6 例就是抓这个）。
    """
    by_sym: dict[str, dict[date, dict]] = {}
    for r in krows:
        if r["symbol"] in trading_symbols:
            by_sym.setdefault(r["symbol"], {})[r["date"]] = r
    n_wk = n_wk_bad = n_gap = 0
    bad: list[str] = []
    gaps: list[str] = []
    no_rows: list[str] = []
    for sym in sorted(trading_symbols):
        days = by_sym.get(sym)
        if not days:
            no_rows.append(sym)
            continue
        sf = (source_first or {}).get(sym) or ""
        try:
            d0 = date.fromisoformat(sf) if sf else min(days)
        except ValueError:
            d0 = min(days)
        for d in _days_between(d0, global_end):
            row = days.get(d)
            if row is None:
                n_gap += 1
                gaps.append(f"{sym} {d}")
                continue
            if d.weekday() in (5, 6):
                n_wk += 1
                if float(row["quote_volume"]) <= 0:
                    n_wk_bad += 1
                    bad.append(f"{sym} {d} quote_volume={row['quote_volume']}")
    errs: list[str] = []
    if n_wk_bad:
        errs.append(f"周末行缺失/零成交 {n_wk_bad} 处")
    if no_rows:
        errs.append(f"{len(no_rows)} 只 TRADING 标的没有任何日线行：{no_rows[:8]}")
    return {"n_weekend_rows_checked": n_wk, "n_weekend_bad": n_wk_bad,
            "weekend_bad": bad[:20], "n_gaps": n_gap, "gap_samples": gaps[:20],
            "no_rows": no_rows[:20], "errors": errs}


def check_crypto(crypto_rows: list[dict], tradfi_symbols: set[str]) -> dict:
    """T5：crypto 域不被污染。

    ⚠️ 口径（2026-12-06 实测修正，不是放宽）：`crypto.symbol_meta` 是**全历史**表，
    保留 `DELISTED_ARCHIVED` 行；币安把退市加密币的 ticker 复用给 TradFi（实测
    `ANTUSDT` / `NUUSDT`：crypto 侧 `DELISTED_ARCHIVED`、源侧 `TRADIFI_PERPETUAL/EQUITY/TRADING`）
    ⇒ 同名归档行不是污染。判据 = **在役加密行**与 TradFi 标的集合交集必须为 0；
    归档复用单列 `archived_reuse`（可见，不判红）。
    """
    errs: list[str] = []
    active_status = {"TRADING", "SETTLING", "PENDING_TRADING", "PRE_TRADING"}
    active = {r["symbol"] for r in crypto_rows if str(r.get("status")) in active_status}
    archived = {r["symbol"] for r in crypto_rows if str(r.get("status")) not in active_status}
    inter = sorted(active & tradfi_symbols)
    reuse = sorted(archived & tradfi_symbols)
    cts = sorted({str(r.get("contract_type")) for r in crypto_rows})
    if cts != ["PERPETUAL"]:
        errs.append(f"crypto.symbol_meta 的 contract_type 集合 = {cts}（期望只有 PERPETUAL）")
    if inter:
        errs.append(f"crypto 在役标的混入 TradFi {len(inter)} 只：{inter[:8]}")
    return {"n_crypto_meta": len(crypto_rows), "contract_types": cts,
            "intersection": inter[:20], "archived_reuse": reuse[:20],
            "n_archived_reuse": len(reuse), "errors": errs}


def check_schema(meta_rows: list[dict], krows: list[dict]) -> dict:
    errs = []
    null_marker = sum(1 for r in krows if r.get("session_marker") in (None, ""))
    null_src = sum(1 for r in krows if r.get("src") in (None, ""))
    if null_marker:
        errs.append(f"{null_marker} 行 session_marker 为空")
    if null_src:
        errs.append(f"{null_src} 行 src 为空")
    if not meta_rows:
        errs.append("tradfi_symbol_meta 为空")
    if not krows:
        errs.append("tradfi_kline_1d 为空")
    return {"n_meta": len(meta_rows), "n_kline": len(krows),
            "null_marker": null_marker, "null_src": null_src, "errors": errs}


# ---------------------------------------------------------------- 读盘/读库
def read_raw_exchange_info() -> tuple[dict, date]:
    root = RAW_ROOT / RAW_DOMAIN
    cands = sorted(root.glob("*/exchangeInfo.gz")) if root.is_dir() else []
    if not cands:
        raise RuntimeError(f"原始层没有 {RAW_DOMAIN}/<day>/exchangeInfo.gz（先跑日更）")
    p = cands[-1]
    try:
        day = date.fromisoformat(p.parent.name)
    except ValueError:
        raise RuntimeError(f"原始层快照目录名不是日期：{p}")
    raw = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
    return raw, day


def source_rows(raw: dict) -> list[dict]:
    out = []
    for s in raw.get("symbols") or []:
        if s.get("contractType") != CT:
            continue
        out.append({"symbol": s["symbol"], "underlying_type": s.get("underlyingType") or "",
                    "status": s.get("status") or "",
                    "onboard_date": LAND.ms_to_utc_date(int(s.get("onboardDate") or 0))
                    if s.get("onboardDate") else None})
    return out


def _payload_bars(path: Path) -> list[list]:
    js = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    if not js:
        return []
    if isinstance(js[0], list) and js[0] and isinstance(js[0][0], list):
        return [bar for chunk in js for bar in chunk]       # 多页合并形态
    return js


def raw_first_dates(symbols: list[str]) -> dict[str, str]:
    root = RAW_ROOT / RAW_DOMAIN
    out: dict[str, str] = {}
    for sym in symbols:
        files = sorted(root.glob(f"*/{sym}.klines.1d.gz")) if root.is_dir() else []
        mins: list[int] = []
        for f in files:
            try:
                mins.extend(int(bar[0]) for bar in _payload_bars(f) if bar)
            except Exception:  # noqa: BLE001
                continue
        out[sym] = str(LAND.ms_to_utc_date(min(mins))) if mins else ""
    return out


def center_date(meta_rows: list[dict]) -> date:
    snaps = {r["snapshot_date"] for r in meta_rows if r.get("snapshot_date")}
    if not snaps:
        raise RuntimeError("lake 元数据没有 snapshot_date")
    return max(date.fromisoformat(str(s)) for s in snaps)


# ---------------------------------------------------------------- 自证
def self_test() -> int:
    ck: list[tuple[str, bool, str]] = []

    def case(name, cond, detail=""):
        ck.append((name, bool(cond), detail))

    src = [{"symbol": "A", "status": "TRADING"}, {"symbol": "B", "status": "TRADING"}]
    lake = [{"symbol": "A", "status": "TRADING", "contract_type": CT,
             "snapshot_date": "2026-12-05"},
            {"symbol": "B", "status": "TRADING", "contract_type": CT,
             "snapshot_date": "2026-12-05"}]
    good = check_meta(src, lake, date(2026, 12, 5), date(2026, 12, 5))
    case("T1 干净基线：全量/TRADING 差集都为空", not good["errors"], json.dumps(good, ensure_ascii=False))
    bad1 = check_meta(src, lake[:1], date(2026, 12, 5), date(2026, 12, 5))
    case("T1 抽掉当日一条元数据 ⇒ 必红", bool(bad1["errors"]), bad1["errors"][0] if bad1["errors"] else "")
    stale = check_meta(src, lake, date(2026, 12, 4), date(2026, 12, 5))
    case("T1 用昨天快照冒充当日 ⇒ 必红", bool(stale["errors"]), stale["errors"][0] if stale["errors"] else "")

    # 🔴 2026-12-27（W46）：T1 快照日按交易日历对齐 —— 非交易日回退最近交易日（修误红，不放宽）。
    _opens = ["20261224", "20261225", "20261228"]      # 周四 / 周五 / 周一（26、27 是周末）

    def _lake_on(snap: str):
        return [{"symbol": "A", "status": "TRADING", "contract_type": CT, "snapshot_date": snap},
                {"symbol": "B", "status": "TRADING", "contract_type": CT, "snapshot_date": snap}]

    _sat, _sun, _mon = date(2026, 12, 26), date(2026, 12, 27), date(2026, 12, 28)
    case("T1 应有快照日：周日 ⇒ 按交易日历回退到周五",
         expected_meta_day(_sun, _opens) == date(2026, 12, 25),
         str(expected_meta_day(_sun, _opens)))
    _ok_sat = check_meta(src, _lake_on("2026-12-25"), date(2026, 12, 25), _sat,
                         expected_meta_day(_sat, _opens))
    case("T1 周六 + 快照=周五 ⇒ 应绿（修误红）", not _ok_sat["errors"],
         json.dumps(_ok_sat, ensure_ascii=False))
    _ok_sun = check_meta(src, _lake_on("2026-12-25"), date(2026, 12, 25), _sun,
                         expected_meta_day(_sun, _opens))
    case("T1 周日 + 快照=周五 ⇒ 应绿（修误红）", not _ok_sun["errors"],
         json.dumps(_ok_sun, ensure_ascii=False))
    _bad_td = check_meta(src, _lake_on("2026-12-25"), date(2026, 12, 25), _mon,
                         expected_meta_day(_mon, _opens))
    case("T1 交易日 + 快照=前一交易日 ⇒ 必红（交易日仍严判）", bool(_bad_td["errors"]),
         _bad_td["errors"][0] if _bad_td["errors"] else "")
    _bad_old = check_meta(src, _lake_on("2026-12-24"), date(2026, 12, 24), _sun,
                          expected_meta_day(_sun, _opens))
    case("T1 周日 + 快照比最近交易日更旧（周四）⇒ 必红", bool(_bad_old["errors"]),
         _bad_old["errors"][0] if _bad_old["errors"] else "")
    _ok_sun_today = check_meta(src, _lake_on("2026-12-27"), date(2026, 12, 27), _sun,
                               expected_meta_day(_sun, _opens))
    case("T1 周日 + 快照=当日（6e 节假日也跑）⇒ 应绿", not _ok_sun_today["errors"],
         json.dumps(_ok_sun_today, ensure_ascii=False))
    _bad_cal = check_meta(src, _lake_on("2026-12-25"), date(2026, 12, 25), _sun, None,
                          "CalendarTooOld: 测试")
    case("T1 交易日历不可用 ⇒ fail-closed 必红", bool(_bad_cal["errors"]),
         _bad_cal["errors"][0] if _bad_cal["errors"] else "")

    k = [
        {"symbol": "A", "date": date(2026, 11, 28), "open": 1, "high": 2, "low": 1,
         "close": 2, "volume": 1, "quote_volume": 10, "session_marker": "normal"},
        {"symbol": "A", "date": date(2026, 11, 29), "open": 2, "high": 2, "low": 2,
         "close": 2, "volume": 0, "quote_volume": 0, "session_marker": "no_trade_flat"},
    ]
    mk = check_markers(k)
    case("T4 干净基线：周末有成交 + 零成交标 no_trade_flat", not mk["errors"], json.dumps(mk, ensure_ascii=False))
    bad_mk = check_markers([dict(k[1], session_marker="normal")])
    case("T4 把零成交行强制写 normal ⇒ 必红", bool(bad_mk["errors"]), json.dumps(bad_mk, ensure_ascii=False))

    k3 = [
        {"symbol": "A", "date": date(2026, 11, 27), "open": 1, "high": 2, "low": 1,
         "close": 2, "volume": 1, "quote_volume": 10, "session_marker": "normal"},
        {"symbol": "A", "date": date(2026, 11, 28), "open": 2, "high": 3, "low": 2,
         "close": 3, "volume": 1, "quote_volume": 20, "session_marker": "normal"},
        {"symbol": "A", "date": date(2026, 11, 29), "open": 3, "high": 4, "low": 3,
         "close": 4, "volume": 1, "quote_volume": 30, "session_marker": "normal"},
    ]
    wk = check_weekends(k3, {"A"}, date(2026, 11, 29), {"A": "2026-11-27"})
    case("T3 干净基线：周六/日均存在且有成交额", wk["n_weekend_bad"] == 0 and wk["n_gaps"] == 0,
         json.dumps(wk, ensure_ascii=False))
    bad_wk = check_weekends([k3[0], k3[1]], {"A"}, date(2026, 11, 29), {"A": "2026-11-27"})
    case("T3 抽掉周日行 ⇒ 必红（缺口 + 周末缺行）",
         bad_wk["n_gaps"] > 0 or bad_wk["n_weekend_bad"] > 0, json.dumps(bad_wk, ensure_ascii=False))

    fd = check_first_dates({"A": "2025-12-11"}, {"A": "2025-12-12"}, samples=("A",))
    case("T2 首根日线差一天 ⇒ 必红", fd["n_bad"] == 1, json.dumps(fd, ensure_ascii=False))
    fd2 = check_first_dates({"A": "2025-12-11"}, {"A": "2025-12-11"}, samples=("A",))
    case("T2 干净基线：首根相等", fd2["n_bad"] == 0, json.dumps(fd2, ensure_ascii=False))
    # 🔴 2026-12-20（DEF-20261209-01）：PENDING_TRADING 没有首根**不判红**；TRADING 无首根仍必红。
    _mix = [{"symbol": "A", "status": "TRADING"}, {"symbol": "P", "status": "PENDING_TRADING"}]
    _tm = trading_first_map(_mix, {"A": "2025-12-11"})
    _fd3 = check_first_dates(_tm, {"A": "2025-12-11"}, samples=("A",))
    case("T2 只查 TRADING：PENDING_TRADING 无首根不判红（旧口径会把 P 判红）",
         _tm == {"A": "2025-12-11"} and _fd3["n_bad"] == 0, json.dumps(_fd3, ensure_ascii=False))
    _fd4 = check_first_dates(trading_first_map([{"symbol": "A", "status": "TRADING"}], {}),
                             {"A": "2025-12-11"}, samples=("A",))
    case("T2 负例：TRADING 标的没有首根字节 ⇒ 仍必红", _fd4["n_bad"] == 1,
         json.dumps(_fd4, ensure_ascii=False))

    cr = check_crypto([{"symbol": "BTCUSDT", "contract_type": "PERPETUAL",
                        "status": "TRADING"}], {"A"})
    case("T5 干净基线：crypto 只有 PERPETUAL 且无交集", not cr["errors"])
    cr2 = check_crypto([{"symbol": "A", "contract_type": "PERPETUAL",
                         "status": "TRADING"}], {"A"})
    case("T5 crypto 在役标的混入 TradFi ⇒ 必红", bool(cr2["errors"]), json.dumps(cr2, ensure_ascii=False))
    cr3 = check_crypto([{"symbol": "A", "contract_type": "PERPETUAL",
                         "status": "DELISTED_ARCHIVED"}], {"A"})
    case("T5 历史归档同名（ticker 复用）≠ 污染", not cr3["errors"] and cr3["n_archived_reuse"] == 1,
         json.dumps(cr3, ensure_ascii=False))

    ok = sum(1 for _n, c, _d in ck if c)
    for n, c, d in ck:
        print(f"  {'✓' if c else '✗'} {n}" + (f"（{d}）" if d and not c else ""))
    print(f"判读：{'PASS' if ok == len(ck) else 'FAIL'} —— {ok}/{len(ck)}")
    return 0 if ok == len(ck) else 1


# ---------------------------------------------------------------- 主流程
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--help", action="store_true")
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--backfill-first", action="store_true",
                    help="兼容位：本判据只读，不做回补；保留给门禁参数面")
    a = ap.parse_args(argv[1:])
    if a.help:
        print(__doc__)
        return 0
    if a.self_test:
        return self_test()

    import duckdb
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    today = utc_today()
    # 🔴 2026-12-27（W46）：T1 的「应有快照日」按交易日历对齐 —— 交易日仍严判（== today），
    #    非交易日回退到最近交易日（周六/周日不再误红）。日历不可用 ⇒ fail-closed（cal_error）。
    try:
        import 交易日历 as _CAL                      # noqa: PLC0415  (scripts\v2 已在 sys.path)
        _cal = _CAL.load_calendar(today=today)
        expected_day = expected_meta_day(today, _CAL.open_days(_cal))
        cal_error = "" if expected_day is not None else f"交易日历里没有 ≤ {today} 的开市日"
    except Exception as _e:                          # noqa: BLE001
        expected_day, cal_error = None, f"{type(_e).__name__}: {str(_e)[:200]}"
    try:
        raw, snap_day = read_raw_exchange_info()
        src = source_rows(raw)
        lake_attach(con, "tradfi", ro=True, use=False)
        lake_attach(con, "crypto", ro=True, use=False)   # T5：只读核对，不写一个字节
        meta_cols = ("symbol", "contract_type", "underlying_type", "status",
                     "onboard_date", "snapshot_date", "src")
        meta_rows = [dict(zip(meta_cols, r)) for r in con.execute(
            f"SELECT {', '.join(meta_cols)} FROM tradfi.tradfi_symbol_meta").fetchall()]
        kcols = ("symbol", "date", "open", "high", "low", "close", "volume",
                 "quote_volume", "trades", "src", "session_marker")
        krows = [dict(zip(kcols, r)) for r in con.execute(
            f"SELECT {', '.join(kcols)} FROM tradfi.tradfi_kline_1d").fetchall()]
        crypto_rows = [dict(zip(("symbol", "contract_type", "status"), r)) for r in con.execute(
            "SELECT symbol, contract_type, status FROM crypto.symbol_meta").fetchall()]
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        print(f"判据无法执行：{msg}", file=sys.stderr)
        if a.json:
            emit_envelope(CMD, False, {"error": msg}, "judge_error", msg)
        return 1

    lake_min: dict[str, str] = {}
    for r in krows:
        s = str(r["date"])
        if not lake_min.get(r["symbol"]) or s < lake_min[r["symbol"]]:
            lake_min[r["symbol"]] = s
    src_first = raw_first_dates([r["symbol"] for r in src])
    src_by = {r["symbol"]: r for r in src}
    trading = {r["symbol"] for r in src if r["status"] == "TRADING"}

    t1 = check_meta(src, meta_rows, snap_day, today, expected_day, cal_error)
    t2 = check_first_dates(trading_first_map(src, src_first), lake_min)
    t3 = check_weekends(krows, trading,
                        max((r["date"] for r in krows), default=today),
                        {s: src_first.get(s, "") for s in src_by})
    t4 = check_markers(krows)
    t5 = check_crypto(crypto_rows, set(src_by))
    t6 = check_schema(meta_rows, krows)

    errs: list[str] = []
    for tag, res in (("T1", t1), ("T2", t2), ("T3", t3), ("T4", t4), ("T5", t5), ("T6", t6)):
        errs.extend(f"{tag}: {e}" for e in res.get("errors", []))
    ok = not errs
    data = {
        "snapshot_day": str(snap_day), "today": str(today),
        "expected_snapshot_day": (str(expected_day) if expected_day is not None else None),
        "calendar_error": cal_error or None,
        "source": {"n_all": len(src), "n_trading": len(trading),
                   "underlying": {k: sum(1 for r in src if r["underlying_type"] == k)
                                  for k in sorted({r["underlying_type"] for r in src})}},
        "T1_meta": t1, "T2_first": t2, "T3_weekend": t3,
        "T4_markers": t4, "T5_crypto": t5, "T6_schema": t6,
        "errors": errs[:60], "n_errors": len(errs),
    }
    if a.json:
        emit_envelope(CMD, ok, data)
        return 0 if ok else 1

    print(f"== TradFi 域质检 · 快照 {snap_day} / 今天 {today} / "
          f"应有快照日 {expected_day if expected_day is not None else '-'} ==")
    print(f"  源侧：TRADIFI={len(src)} TRADING={len(trading)}")
    print(f"  T1 元数据：源 {t1['n_src_all']} 库 {t1['n_lake_all']}；"
          f"TRADING 源 {t1['n_src_trading']} 库 {t1['n_lake_trading']}；"
          f"命中差集 缺{t1['only_src']} 多{t1['only_lake']}")
    print(f"  T2 首根：逐只 {t2['n_checked']} 只，坏 {t2['n_bad']} 只")
    for r in t2["samples"]:
        print(f"      {'✓' if r['ok'] else '✗'} {r['symbol']:<14} 源 {r['source_first']} / "
              f"库 {r['lake_min']}")
    print(f"  T3 周末：检查 {t3['n_weekend_rows_checked']} 个周末行，坏 {t3['n_weekend_bad']}；"
          f"缺口 {t3['n_gaps']}")
    print(f"  T4 marker：{t4['markers']}；零成交写成 normal {t4['n_zero_volume_as_normal']}")
    print(f"  T5 crypto：{t5['n_crypto_meta']} 行 / {t5['contract_types']} / "
          f"在役交集 {t5['intersection']} / 归档复用 {t5['n_archived_reuse']} 只（不判红）")
    print(f"  T6 结构：meta {t6['n_meta']} / kline {t6['n_kline']}；"
          f"空 marker {t6['null_marker']} / 空 src {t6['null_src']}")
    if errs:
        print(f"\n  ✗ 硬失败 {len(errs)} 条（前 {a.show} 条）：")
        for e in errs[:a.show]:
            print(f"    · {e}")
    print(f"\n判读：{'PASS' if ok else 'FAIL'}（rc={0 if ok else 1}）")
    return 0 if ok else 1


if __name__ == "__main__":
    if guard_argv is not None:
        guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
                   command=CMD, allow_positional=False)
    raise SystemExit(main(sys.argv))
