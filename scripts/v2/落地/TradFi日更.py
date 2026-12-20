#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""TradFi 永续日更（币安 U 本位 TradFi：美股/港股/商品/外汇）—— 阶段 A

⚠️ **阶段 A 只攒历史，不接回测引擎**（DEF-20261205-01 / Leader 2026-12-05 任务书）：
   · 不建 4h/1h、不加 `--market tradfi`、不动 strategy 侧任何东西；
   · 只在独立域 `tradfi` 里落「元数据 + 日线」两张表，把历史从今天开始积累。

## 为什么是独立域，不塞 crypto
`crypto.symbol_meta` 是加密横截面，C16/C4b/C20 都按库内 symbol 集合算参考基数。
把股票/商品塞进去会造成成批假红（C16 会把 251 只当成"应该覆盖的加密标的"），
且 crypto 的时间口径是 UTC、7×24 的横截面语义与股票/商品的 underlying 完全不同。
⇒ 新原始层域 `tradfi` + 新事实层 `fact\tradfi` + 新 lake `ducklake_tradfi`。

## 三层落点
    raw    D:\A-data\raw\tradfi\<UTC日>\exchangeInfo.gz                全量快照（每日一次）
           D:\A-data\raw\tradfi\<UTC日>\<SYM>.klines.1d.gz             逐标的日线（请求起点日归档）
    fact   D:\A-data\fact\tradfi\symbol_meta\<YYYY-MM>\<UTC日>.parquet 当日全量快照
           D:\A-data\fact\tradfi\kline_1d\<YYYY-MM>\<UTC日>.parquet    逐数据日（一行=一标的）
    lake   ducklake_tradfi.tradfi_symbol_meta / tradfi_kline_1d / tradfi_import_log

## 时间口径
一律 **UTC naive**（交易所原生毫秒时间戳），与 crypto 域同口径；`date` = UTC 日。
股票有休市时段，但币安 TradFi 永续是 **24/7 连续报价**（实测周末也有成交额）——
"休市/无数据"靠 `session_marker` + 缺口判据区分，**不许把无行静默当 0 成交**：
  · `normal`          = quote_volume > 0（有成交）
  · `no_trade_flat`   = quote_volume == 0 且 OHLC 全相等（有报价、无成交、价格未动；
                        典型 = 挂牌未开盘 / 结算中，如 ANTHROPICUSDT）
  · `no_trade_moved`  = quote_volume == 0 且 high != low（有做市报价波动、无成交；
                        交易所休市/停牌时段的报价）
  · 整行缺失 = `no_data` —— **质检以缺口报出，不写合成行**（那是造数据）。

## 用法
    python 落地\TradFi日更.py --plan                 # 只读计划：拉元数据、算要落哪些日（不写盘）
    python 落地\TradFi日更.py                        # 日更：元数据 + 最近 7 天日线
    python 落地\TradFi日更.py --backfill             # 全历史回补：逐标的从 onboardDate（UTC 日零点）取
    python 落地\TradFi日更.py --days 30 --end 2026-12-05
    python 落地\TradFi日更.py --from-fact            # 不联网：从事实层重载业务层
    python 落地\TradFi日更.py --status               # 只读状态
    python 落地\TradFi日更.py --self-test            # 纯函数自检（不联网、不写盘）
    python 落地\TradFi日更.py --dry-run --json       # 机器接口（envelope schema=1）

⚠️ `--backfill` 只回补历史；当日最近窗口要再跑一次**默认命令**（或在同一轮先 backfill 再默认），
   否则 `tradfi.kline` 的原始层判据对"今天"会报缺（历史区间不按日要求，见原始层规则）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent.parent))          # scripts\v2
sys.path.insert(0, str(_HERE.parent))                 # scripts\v2\落地

from lakedb import lake_attach, notify_backup          # noqa: E402
import _cryptosrc as CS                                # noqa: E402
from 路径 import FACT_ROOT, ROOT                      # noqa: E402

try:
    from _cli import guard_argv, emit_envelope          # noqa: E402
except Exception:  # pragma: no cover - 裸导入兜底
    guard_argv = emit_envelope = None

CMD = "TradFi日更"
RAW_DOMAIN = "tradfi"
LAKE_KEY = "tradfi"
CONTRACT_TYPE = "TRADIFI_PERPETUAL"
SRC = "binance"
_UTC = timezone.utc

#: 允许的旗标（CLI 规范 §6：未知旗标 fail-fast）
_KNOWN_FLAGS = ("--plan", "--dry-run", "--json", "--help", "--self-test", "--status",
                "--backfill", "--from-fact", "--no-raw", "--no-fact", "--no-lake",
                "--days", "--end", "--symbols", "--limit", "--budget", "--pause",
                "--allow-partial")
_VALUE_FLAGS = ("--days", "--end", "--symbols", "--limit", "--budget", "--pause")

DDL: dict[str, str] = {
    "tradfi_symbol_meta": """CREATE TABLE IF NOT EXISTS tradfi_symbol_meta (
        symbol VARCHAR, base_asset VARCHAR, quote_asset VARCHAR, contract_type VARCHAR,
        underlying_type VARCHAR, status VARCHAR, onboard_date DATE, listed_ts TIMESTAMP,
        margin_asset VARCHAR, src VARCHAR, fetched_at TIMESTAMP, snapshot_date DATE
    )""",
    "tradfi_kline_1d": """CREATE TABLE IF NOT EXISTS tradfi_kline_1d (
        symbol VARCHAR, date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
        volume DOUBLE, quote_volume DOUBLE, trades BIGINT, src VARCHAR,
        session_marker VARCHAR, fetched_at TIMESTAMP
    )""",
    "tradfi_import_log": """CREATE TABLE IF NOT EXISTS tradfi_import_log (
        run_id VARCHAR, dataset VARCHAR, day_from DATE, day_to DATE, rows BIGINT,
        status VARCHAR, note VARCHAR, logged_at TIMESTAMP
    )""",
}

META_COLS = ("symbol", "base_asset", "quote_asset", "contract_type", "underlying_type",
             "status", "onboard_date", "listed_ts", "margin_asset", "src",
             "fetched_at", "snapshot_date")
KLINE_COLS = ("symbol", "date", "open", "high", "low", "close", "volume",
              "quote_volume", "trades", "src", "session_marker", "fetched_at")

#: 源侧「已知不可用」登记表（DEF-20261209-01）：`symbol → {code, first_seen, last_seen, evidence}`。
#: 只登记源侧**自己声明**的 `-1122 Invalid symbol status`；其它取数错误（超时/5xx/限频）照旧判死。
#: 每轮仍会重试全部登记标的：一旦取数成功（恢复）⇒ **自动摘除**并在台账留痕（不许变成永久屏蔽）。
UNAVAIL_PATH = ROOT / "_state" / "tradfi" / "known_unavailable.json"


def is_source_unavailable(msg: str) -> bool:
    """源侧自己声明「该标的当前不可用」的**唯一**形态：HTTP 400 + `-1122 Invalid symbol status`。

    负例（必须仍判死，不许一刀切吞错）：超时 / HTTP 5xx / 限频 / 其它错误码 ⇒ False。
    """
    s = str(msg or "")
    return ("-1122" in s) or ("Invalid symbol status" in s)


def classify_fetch_errors(errs: list[dict], known: dict, run_day: str):
    """把取数错误分成「源侧不可用（登记/续期）」与「真失败（仍判死）」。

    返回 `(still_errs, known_new, skipped)`：
      · `still_errs` = 非 -1122 的错误 ⇒ 调用方照旧 `return 1`（负例钉住）；
      · `known_new` = 合并后的登记表（`first_seen` **保持首次**，`last_seen` 刷新）；
      · `skipped` = 本轮因源侧不可用而跳过的条目（含 first_seen，供台账点名）。
    """
    still: list[dict] = []
    out = dict(known or {})
    skipped: list[dict] = []
    for e in (errs or []):
        sym = str(e.get("symbol") or "")
        if sym and is_source_unavailable(e.get("error", "")):
            prev = out.get(sym) or {}
            rec = {"code": -1122,
                   "first_seen": prev.get("first_seen") or run_day,
                   "last_seen": run_day,
                   "evidence": str(e.get("error") or "")[:200]}
            out[sym] = rec
            skipped.append({"symbol": sym, **rec})
        else:
            still.append(e)
    return still, out, skipped


def apply_recovered(known: dict, ok_symbols: list[str]) -> tuple[dict, list[str]]:
    """登记表里**本轮取数成功**的标的 ⇒ 自动摘除（恢复），返回 `(登记表, 恢复名单)`。"""
    ok = set(ok_symbols or ())
    recovered = sorted(s for s in (known or {}) if s in ok)
    out = {s: v for s, v in (known or {}).items() if s not in ok}
    return out, recovered


def _load_unavail(path: Path | None = None) -> dict:
    """读登记表；缺文件/坏 JSON ⇒ **空表**（fail-closed：不许因为读坏了就吞掉取数错误）。"""
    p = Path(path) if path is not None else UNAVAIL_PATH
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        syms = doc.get("symbols") if isinstance(doc, dict) else None
        return dict(syms) if isinstance(syms, dict) else {}
    except Exception:                                      # noqa: BLE001
        return {}


def _save_unavail(known: dict, path: Path | None = None) -> None:
    p = Path(path) if path is not None else UNAVAIL_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    doc = {"schema": 1,
           "updated_at": datetime.now(_UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
           "note": "源侧 -1122 Invalid symbol status 登记（DEF-20261209-01）；恢复（取数成功）即摘除",
           "symbols": known or {}}
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ---------------------------------------------------------------- 纯函数（自检覆盖）
def utc_today() -> date:
    return datetime.now(_UTC).date()


def day_floor_ms(ms: int) -> int:
    """毫秒时间戳 → 该 UTC 日零点毫秒（`onboardDate` 含时分，直接当 startTime 会漏掉上市当天）。"""
    return int(ms) - int(ms) % 86_400_000


def ms_to_utc_date(ms: int) -> date:
    return datetime.fromtimestamp(int(ms) / 1000, tz=_UTC).date()


def session_marker(quote_volume: float, volume: float, high: float, low: float) -> str:
    """成交额/价格形态 → `session_marker`（口径见模块头；**不许把无成交写成 normal**）。"""
    qv, vol = float(quote_volume), float(volume)
    if qv > 0 and vol > 0:
        return "normal"
    if qv == 0 and vol == 0:
        return "no_trade_flat" if float(high) == float(low) else "no_trade_moved"
    return "inconsistent"


def parse_meta_rows(raw: dict, fetched_at: datetime, snapshot_day: date) -> list[dict]:
    """exchangeInfo JSON → `tradfi_symbol_meta` 行（**只收 TRADIFI_PERPETUAL**，全状态保留）。"""
    out: list[dict] = []
    for s in raw.get("symbols") or []:
        if s.get("contractType") != CONTRACT_TYPE:
            continue
        onboard = int(s.get("onboardDate") or 0)
        out.append({
            "symbol": s["symbol"],
            "base_asset": s.get("baseAsset") or "",
            "quote_asset": s.get("quoteAsset") or "",
            "contract_type": s["contractType"],
            "underlying_type": s.get("underlyingType") or "UNKNOWN",
            "status": s.get("status") or "UNKNOWN",
            "onboard_date": ms_to_utc_date(onboard) if onboard else None,
            "listed_ts": datetime.fromtimestamp(onboard / 1000, tz=_UTC).replace(tzinfo=None)
            if onboard else None,
            "margin_asset": s.get("marginAsset") or "",
            "src": SRC,
            "fetched_at": fetched_at,
            "snapshot_date": snapshot_day,
        })
    out.sort(key=lambda r: r["symbol"])
    return out


def kline_rows_of(symbol: str, rows, fetched_at: datetime) -> list[dict]:
    """`_cryptosrc.parse_binance_klines` 的归一化元组 → 事实层/业务层行。"""
    out = []
    for r in rows:
        ts = r[0]
        d = ts.date() if isinstance(ts, datetime) else date.fromisoformat(str(ts)[:10])
        qv = float(r[6])
        vol = float(r[5])
        out.append({
            "symbol": symbol, "date": d,
            "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]),
            "volume": vol, "quote_volume": qv, "trades": int(r[7]),
            "src": SRC, "session_marker": session_marker(qv, vol, r[2], r[3]),
            "fetched_at": fetched_at,
        })
    return out


def _df(rows: list[dict], cols) -> "object":
    import pandas as pd
    return pd.DataFrame([{c: r.get(c) for c in cols} for r in rows], columns=list(cols))


# ---------------------------------------------------------------- 原始层/事实层
def fetch_meta(http) -> tuple[list[dict], date]:
    """拉 exchangeInfo（一次全量）；原始层落 `exchangeInfo.gz` 到当日目录。"""
    now = datetime.now(_UTC)
    with CS._raw_scope(http, "exchangeInfo"):
        raw = http.get_json(f"{CS.BINANCE_FAPI}/fapi/v1/exchangeInfo", {},
                            label="tradfi exchangeInfo")
    return parse_meta_rows(raw, now.replace(tzinfo=None), now.date()), now.date()


def fact_path(dataset: str, d: date) -> Path:
    """事实层落点（单一真相）：`tradfi/<dataset>/<YYYY-MM>/<YYYY-MM-DD>.parquet`。"""
    return FACT_ROOT / RAW_DOMAIN / dataset / f"{d:%Y-%m}" / f"{d:%Y-%m-%d}.parquet"


def write_fact(con, dataset: str, d: date, rows: list[dict], cols) -> dict:
    """原子落盘事实层切片（`.parquet.tmp` → `os.replace`），写后回读行数。"""
    p = fact_path(dataset, d)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    df = _df(rows, cols)
    con.register("_fact_df", df)
    try:
        con.execute(f"COPY (SELECT * FROM _fact_df) TO '{tmp.as_posix()}' (FORMAT parquet)")
    finally:
        try:
            con.unregister("_fact_df")
        except Exception:  # noqa: BLE001
            pass
    n = int(con.execute(
        f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0])
    if n != len(rows):
        raise RuntimeError(f"事实层写后回读不一致：{p} {n} != {len(rows)}")
    os.replace(tmp, p)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    meta = {"dataset": dataset, "day": str(d), "rows": n, "sha256": sha,
            "src": SRC, "written_at": datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    p.with_name(p.stem + "_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**meta, "path": str(p)}


def _fact_files(dataset: str, d0: date | None = None, d1: date | None = None) -> list[Path]:
    root = FACT_ROOT / RAW_DOMAIN / dataset
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.rglob("*.parquet")):
        if p.name.endswith(".tmp"):
            continue
        try:
            d = date.fromisoformat(p.stem)
        except ValueError:
            continue
        if d0 and d < d0:
            continue
        if d1 and d > d1:
            continue
        out.append(p)
    return out


def latest_meta_fact() -> Path | None:
    files = _fact_files("symbol_meta")
    return files[-1] if files else None


# ---------------------------------------------------------------- 取数
def fetch_klines(http, symbols: list[dict], *, backfill: bool, start: date, end: date,
                 pause_s: float = 0.0) -> tuple[dict[date, list[dict]], list[dict]]:
    """逐标的取日线 → 按 **数据日** 分组行（供按日落事实层）。"""
    now = datetime.now(_UTC)
    end_dt = datetime.combine(end, dtime(23, 59, 59, 999000), tzinfo=_UTC)
    if end >= now.date():
        end_dt = now
    by_day: dict[date, list[dict]] = {}
    errs: list[dict] = []
    ok_syms: list[str] = []
    fetched_at = now.replace(tzinfo=None)
    for i, m in enumerate(symbols, 1):
        sym = m["symbol"]
        try:
            if backfill:
                aboard = m.get("listed_ts")
                if aboard:
                    s_day = aboard.date() if isinstance(aboard, datetime) else m["onboard_date"]
                else:
                    s_day = date(2019, 9, 1)
                s_dt = datetime.combine(s_day, dtime.min, tzinfo=_UTC)
            else:
                s_dt = datetime.combine(start, dtime.min, tzinfo=_UTC)
            rows = CS.binance_klines(http, sym, "1d", s_dt, end_dt, market="um",
                                     limit=500, raw_key=f"{sym}.klines.1d")
            ok_syms.append(sym)
            for r in kline_rows_of(sym, rows, fetched_at):
                by_day.setdefault(r["date"], []).append(r)
        except Exception as e:  # noqa: BLE001
            errs.append({"symbol": sym, "error": f"{type(e).__name__}: {str(e)[:200]}"})
        if pause_s > 0:
            import time as _t
            _t.sleep(pause_s)
        if i % 25 == 0 or i == len(symbols):
            print(f"  取数 {i}/{len(symbols)}；数据日 {len(by_day)}；错误 {len(errs)}；"
                  f"weight={http.weight_used}", flush=True)
    return by_day, errs, ok_syms


# ---------------------------------------------------------------- 业务层
def _open_lake_write(create: bool):
    import duckdb
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    con.execute(f"SET temp_directory='{(ROOT / '_state' / 'tmp').as_posix()}'")
    lake_attach(con, LAKE_KEY, ro=False, create=create)
    for ddl in DDL.values():
        con.execute(ddl)
    return con


def _sql_paths(files: list[Path]) -> str:
    return "[" + ",".join("'" + str(p).replace("'", "''").replace("\\", "/") + "'"
                          for p in files) + "]"


def load_lake(meta_rows: list[dict], kline_rows: list[dict], files: list[Path],
              run_id: str, d0: date, d1: date, symbols: list[str],
              ) -> dict:
    """事实层 → 业务层（符号元数据 = 当前快照全替换；日线 = 区间按 symbol 替换）。"""
    if not meta_rows and not kline_rows:
        raise RuntimeError("没有可装载的行（拒绝空写）")
    con = _open_lake_write(create=True)
    try:
        con.execute("BEGIN TRANSACTION")
        n_meta = 0
        if meta_rows:
            tmp_meta = latest_meta_fact()
            if tmp_meta is None:
                raise RuntimeError("事实层没有 symbol_meta 切片")
            con.execute("DELETE FROM tradfi_symbol_meta")
            con.execute("INSERT INTO tradfi_symbol_meta "
                        f"SELECT {', '.join(META_COLS)} FROM read_parquet('{tmp_meta.as_posix()}')")
            n_meta = int(con.execute("SELECT count(*) FROM tradfi_symbol_meta").fetchone()[0])

        n_kline = 0
        if files:
            sym_sql = "(" + ",".join("'" + s.replace("'", "''") + "'" for s in symbols) + ")"
            con.execute(f"DELETE FROM tradfi_kline_1d WHERE date >= DATE '{d0}' "
                        f"AND date <= DATE '{d1}' AND symbol IN {sym_sql}")
            con.execute("INSERT INTO tradfi_kline_1d "
                        f"SELECT {', '.join(KLINE_COLS)} FROM read_parquet({_sql_paths(files)})")
            n_kline = int(con.execute(
                f"SELECT count(*) FROM tradfi_kline_1d WHERE date >= DATE '{d0}' "
                f"AND date <= DATE '{d1}'").fetchone()[0])

        # 写后读回（fail-closed：不只看 COPY/INSERT 的返回值）
        exp_meta = len(meta_rows)
        exp_kline = len(kline_rows)
        if n_meta != exp_meta:
            raise RuntimeError(f"symbol_meta 写后读回不一致：{n_meta} != {exp_meta}")
        if n_kline != exp_kline:
            raise RuntimeError(f"kline 写后读回不一致：{n_kline} != {exp_kline}（"
                               f"{d0}..{d1} / {len(symbols)} 只）")
        con.execute("INSERT INTO tradfi_import_log VALUES (?,?,?,?,?,?,?,?)",
                    [run_id, "symbol_meta+kline_1d", d0, d1, exp_kline,
                     "ok", f"symbols={len(symbols)}", datetime.now(_UTC).replace(tzinfo=None)])
        con.execute("COMMIT")
        return {"meta_rows": n_meta, "kline_rows": n_kline}
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        con.close()


def cmd_status(as_json: bool) -> int:
    import duckdb
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    try:
        lake_attach(con, LAKE_KEY, ro=True, use=True)
    except Exception as e:  # noqa: BLE001
        info = {"exists": False, "error": str(e)[:200]}
        print(f"lake {LAKE_KEY} 不可读：{e}", file=sys.stderr)
        if as_json:
            emit_envelope(CMD, False, info, "lake_missing", str(e)[:200])
        return 1
    info: dict = {}
    try:
        info["meta_rows"] = int(con.execute(
            "SELECT count(*) FROM tradfi_symbol_meta").fetchone()[0])
        info["meta_trading"] = int(con.execute(
            "SELECT count(*) FROM tradfi_symbol_meta WHERE status='TRADING'").fetchone()[0])
        info["kline_rows"] = int(con.execute(
            "SELECT count(*) FROM tradfi_kline_1d").fetchone()[0])
        info["kline_symbols"] = int(con.execute(
            "SELECT count(DISTINCT symbol) FROM tradfi_kline_1d").fetchone()[0])
        row = con.execute("SELECT min(date), max(date) FROM tradfi_kline_1d").fetchone()
        info["date_from"], info["date_to"] = (str(row[0]), str(row[1])) if row else ("", "")
        info["markers"] = {str(k): int(v) for k, v in con.execute(
            "SELECT session_marker, count(*) FROM tradfi_kline_1d "
            "GROUP BY 1 ORDER BY 1").fetchall()}
        info["last_log"] = [list(map(str, r)) for r in con.execute(
            "SELECT run_id, day_from, day_to, rows, status FROM tradfi_import_log "
            "ORDER BY logged_at DESC LIMIT 3").fetchall()]
    except Exception as e:  # noqa: BLE001
        info["error"] = f"{type(e).__name__}: {e}"
    if as_json:
        emit_envelope(CMD, "error" not in info, {"status": info})
    else:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if "error" not in info else 1


def self_test() -> int:
    """纯函数自检（不联网、不写盘）；能变红 = 同样的函数被赛题改动后用例会掉。"""
    ck: list[tuple[str, bool, str]] = []

    def case(name, cond, detail=""):
        ck.append((name, bool(cond), detail))

    case("session_marker 有成交 ⇒ normal",
         session_marker(1, 1, 10, 9) == "normal")
    case("session_marker 零成交且价格未动 ⇒ no_trade_flat",
         session_marker(0, 0, 12, 12) == "no_trade_flat")
    case("session_marker 零成交但价格有波动 ⇒ no_trade_moved",
         session_marker(0, 0, 12, 11) == "no_trade_moved")
    case("session_marker 量价矛盾 ⇒ inconsistent",
         session_marker(5, 0, 12, 11) == "inconsistent")
    case("onboardDate 含时分 ⇒ 日零点对齐不漏上市当天",
         day_floor_ms(1765440300000) == 1765411200000)
    case("日零点对齐后的 UTC 日 = 2025-12-11",
         ms_to_utc_date(day_floor_ms(1765440300000)).isoformat() == "2025-12-11")

    raw = {"symbols": [
        {"symbol": "XAUUSDT", "contractType": "TRADIFI_PERPETUAL",
         "baseAsset": "XAU", "quoteAsset": "USDT", "underlyingType": "COMMODITY",
         "status": "TRADING", "onboardDate": 1765440300000, "marginAsset": "USDT"},
        {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "status": "TRADING",
         "onboardDate": 1567296000000},
    ]}
    rows = parse_meta_rows(raw, datetime(2026, 12, 5), date(2026, 12, 5))
    case("parse_meta_rows 只收 TRADIFI_PERPETUAL", len(rows) == 1 and rows[0]["symbol"] == "XAUUSDT")
    case("parse_meta_rows 保留 underlying_type/status",
         rows[0]["underlying_type"] == "COMMODITY" and rows[0]["status"] == "TRADING")

    krows = kline_rows_of("XAUUSDT", [
        (datetime(2026, 12, 3), 1, 2, 0.5, 1.5, 10, 100, 3, 0.0, 0.0),
        (datetime(2026, 11, 28), 2, 2, 2, 2, 0, 0, 0, 0.0, 0.0),
    ], datetime(2026, 12, 5))
    case("kline_rows_of 保留 weekend 行并打 no_trade_flat",
         len(krows) == 2 and krows[1]["session_marker"] == "no_trade_flat")
    case("kline_rows_of 正常行打 normal",
         krows[0]["session_marker"] == "normal")

    # 🔴 DEF-20261209-01：源侧 -1122 不可用登记（正例 / 负例 / 恢复）
    _e1122 = {"symbol": "ANDDUSDT",
              "error": "CryptoSourceError: um:ANDDUSDT klines 返回 HTTP 400："
                       "{\"code\":-1122,\"msg\":\"Invalid symbol status.\"}"}
    _etimeout = {"symbol": "XAUUSDT", "error": "TimeoutError: timed out"}
    case("is_source_unavailable 认 -1122", is_source_unavailable(_e1122["error"]))
    case("is_source_unavailable 不认超时（负例：照旧判死）",
         not is_source_unavailable(_etimeout["error"]))
    _still, _known1, _skipped = classify_fetch_errors([_e1122, _etimeout], {}, "2026-12-20")
    case("classify：-1122 登记并跳过，首次见日写今天",
         len(_skipped) == 1 and _skipped[0]["symbol"] == "ANDDUSDT"
         and _known1["ANDDUSDT"]["first_seen"] == "2026-12-20"
         and _skipped[0]["first_seen"] == "2026-12-20")
    case("classify 负例：超时仍进 still（不许一刀切吞错）",
         len(_still) == 1 and _still[0]["symbol"] == "XAUUSDT")
    _s2, _known2, _sk2 = classify_fetch_errors([_e1122], _known1, "2026-12-21")
    case("classify 续期：first_seen 保持首次、last_seen 刷新",
         _known2["ANDDUSDT"]["first_seen"] == "2026-12-20"
         and _known2["ANDDUSDT"]["last_seen"] == "2026-12-21")
    _rec2, _recov = apply_recovered(_known2, ["ANDDUSDT"])
    case("恢复：取数成功即自动摘除", _rec2 == {} and _recov == ["ANDDUSDT"])
    _rec3, _recov3 = apply_recovered(_known2, ["XAUUSDT"])
    case("未恢复：不在成功名单就不摘除",
         "ANDDUSDT" in _rec3 and _recov3 == [])

    ok = sum(1 for _n, c, _d in ck if c)
    for n, c, d in ck:
        print(f"  {'✓' if c else '✗'} {n}" + (f"（{d}）" if d and not c else ""))
    print(f"判读：{'PASS' if ok == len(ck) else 'FAIL'} —— {ok}/{len(ck)}")
    return 0 if ok == len(ck) else 1


# ---------------------------------------------------------------- 主流程
def _select_symbols(meta_rows: list[dict], spec: str, limit: int) -> list[dict]:
    rows = meta_rows
    if spec:
        want = {x.strip().upper() for x in spec.split(",") if x.strip()}
        rows = [m for m in rows if m["symbol"] in want]
        miss = sorted(want - {m["symbol"] for m in rows})
        if miss:
            raise SystemExit(f"[bad_args] --symbols 里有未登记标的：{miss[:10]}")
    if limit:
        rows = rows[:limit]
    return rows


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--help", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--from-fact", action="store_true")
    ap.add_argument("--no-raw", action="store_true")
    ap.add_argument("--no-fact", action="store_true")
    ap.add_argument("--no-lake", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--end", default="")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--budget", type=float, default=1800.0)
    ap.add_argument("--pause", type=float, default=0.02)
    a = ap.parse_args(argv[1:])

    if a.help:
        print(__doc__)
        return 0
    if a.self_test:
        return self_test()
    if a.status:
        return cmd_status(a.json)

    if a.no_fact and not a.no_lake:
        print("[bad_args] --no-fact 必须与 --no-lake 同用（不写事实层就没有可装载切片）",
              file=sys.stderr)
        return 2
    if a.days < 1:
        print("[bad_args] --days 必须 ≥ 1", file=sys.stderr)
        return 2
    end_day = date.fromisoformat(a.end) if a.end else utc_today()
    start_day = end_day - timedelta(days=a.days - 1)
    run_utc = datetime.now(_UTC)
    run_day = run_utc.date()
    run_id = f"{CMD}-{run_utc:%Y%m%d-%H%M%S}-{os.getpid()}"

    plan = bool(a.plan or a.dry_run)
    use_raw = (not a.no_raw) and (not plan)
    CS.set_raw(use_raw)
    http = CS.HttpClient(raw_domain=(RAW_DOMAIN if use_raw else ""),
                         budget_s=float(a.budget), pause=float(a.pause))

    import duckdb
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    try:
        skipped: list[dict] = []
        recovered: list[str] = []
        # ① 元数据
        if a.from_fact:
            latest = latest_meta_fact()
            if latest is None:
                print("[fail] 事实层没有 symbol_meta 切片（先跑一次日更/回补）", file=sys.stderr)
                return 1
            meta_rows = [dict(zip(META_COLS, r)) for r in con.execute(
                f"SELECT {', '.join(META_COLS)} FROM read_parquet('{latest.as_posix()}')"
            ).fetchall()]
            snapshot_day = date.fromisoformat(str(latest.stem))
        else:
            meta_rows, snapshot_day = fetch_meta(http)
            if not a.no_fact:
                write_fact(con, "symbol_meta", snapshot_day, meta_rows, META_COLS)
        symbols = _select_symbols(meta_rows, a.symbols, a.limit)
        if not symbols:
            print("[fail] 没有 TRADIFI_PERPETUAL 标的（源侧不给？）", file=sys.stderr)
            return 1

        if plan:
            n_req = len(symbols) * (2 if not a.backfill else 1)
            info = {
                "mode": "plan", "run_day": str(run_day),
                "n_tradifi": len(meta_rows),
                "n_trading": sum(1 for m in meta_rows if m["status"] == "TRADING"),
                "underlying": {k: sum(1 for m in meta_rows if m["underlying_type"] == k)
                               for k in sorted({m["underlying_type"] for m in meta_rows})},
                "n_symbols_selected": len(symbols),
                "backfill": bool(a.backfill),
                "window": [str(start_day), str(end_day)] if not a.backfill else
                          ["onboardDate(UTC 日零点)", str(end_day)],
                "requests_est": n_req,
                "writes": False,
            }
            if a.json:
                emit_envelope(CMD, True, info)
            else:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            return 0

        # ② 日线取数 + 事实层
        if a.from_fact:
            files = _fact_files("kline_1d", start_day if not a.backfill else None,
                                end_day if not a.backfill else None)
            rows: list[dict] = []
            if files:
                rows = [dict(zip(KLINE_COLS, r)) for r in con.execute(
                    f"SELECT {', '.join(KLINE_COLS)} FROM read_parquet({_sql_paths(files)})"
                ).fetchall()]
            d0 = min((r["date"] for r in rows), default=start_day)
            d1 = max((r["date"] for r in rows), default=end_day)
        else:
            by_day, errs, ok_syms = fetch_klines(http, symbols, backfill=bool(a.backfill),
                                                start=start_day, end=end_day,
                                                pause_s=float(a.pause))
            # 🔴 DEF-20261209-01：源侧自己声明「-1122 Invalid symbol status」的标的 ⇒ 登记 + 点名跳过，
            #    **不判死整步**（其余标的照常落盘）；其它错误（超时/5xx/限频）仍走 errs ⇒ rc=1。
            _known = _load_unavail()
            still, _known, skipped = classify_fetch_errors(errs, _known, str(run_day))
            _known, recovered = apply_recovered(_known, ok_syms)
            _save_unavail(_known)
            if skipped:
                _txt = "、".join(f"{s['symbol']}（首次见 {s['first_seen']}）" for s in skipped)
                print(f"[skip] 源侧不可用 {len(skipped)} 只（HTTP 400 -1122 Invalid symbol status）⇒ "
                      f"登记并跳过，不判死：{_txt}", flush=True)
            if recovered:
                print(f"[recover] 原登记「源侧不可用」已恢复 {len(recovered)} 只（本轮取数成功）⇒ "
                      f"从登记表摘除：{', '.join(recovered)}", flush=True)
            if still:
                print(f"[fail] 取数失败 {len(still)} 只：{json.dumps(still[:5], ensure_ascii=False)}",
                      file=sys.stderr)
                return 1
            if not by_day:
                print("[fail] 源侧 0 行日线（拒绝空写）", file=sys.stderr)
                return 1
            files = []
            if not a.no_fact:
                for d in sorted(by_day):
                    files.append(fact_path("kline_1d", d))
                    write_fact(con, "kline_1d", d, by_day[d], KLINE_COLS)
            rows = [r for d in sorted(by_day) for r in by_day[d]]
            d0, d1 = min(by_day), max(by_day)

        # ③ 业务层
        loaded = None
        if not a.no_lake:
            loaded = load_lake(meta_rows, rows, files,
                               run_id, d0, d1, [m["symbol"] for m in symbols])
            notify_backup()
        out = {"mode": "backfill" if a.backfill else "daily", "run_id": run_id,
               "snapshot_day": str(snapshot_day), "symbols": len(symbols),
               "fact_rows": len(rows), "date_from": str(d0), "date_to": str(d1),
               "lake": loaded, "raw": {"domain": RAW_DOMAIN, "files": http.raw_files,
                                      "chunks": http.raw_written, "failed": http.raw_failed},
               "errors": 0,
               "skipped_source_unavailable": skipped, "recovered_symbols": recovered}
        if a.json:
            emit_envelope(CMD, True, out)
        else:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[fail] {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        con.close()


if __name__ == "__main__":
    if guard_argv is not None:
        guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
                   command=CMD, allow_positional=False)
    raise SystemExit(main(sys.argv))
