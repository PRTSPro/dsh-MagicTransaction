# -*- coding: utf-8 -*-
r"""
期货日更落地（新浪分钟/日线 + 东财合约清单 → ducklake_fut）
============================================================
2026-10-13 新增（期货域 阶段 1）。**期货独立成域**，不触碰 A 股/加密任何库。

落什么（**6 张表** = 5 张业务表 + 1 张证据表，`ts` 一律 **Asia/Shanghai naive**）：

    fut_kline      symbol × freq × ts   OHLC + 成交量(手) + 持仓量(手) + 结算价(仅日线)
    fut_contract   合约清单快照（每次覆盖写：价格/成交量/成交额/持仓量/涨跌停）
    fut_variety    品种级参数（乘数/tick/保证金/手续费/夜盘）+ **1 万元档**筛选结论
    fut_main       主力映射（当日快照口径：按持仓量最大；含 prev/switched）
    fut_import_log 幂等账本（"已入库"的唯一判据；ok/partial/empty/fail）
    fut_oi_daily   **逐日**逐合约持仓量（2026-10-26 新增；给质检 F6 提供"同日"证据，
                   因为 `fut_contract` 只有单份快照，回核历史日必然跨日 ⇒ 假红。见 DEF-20261026-01）

## 范围（老板 2026-10-13 要求）

本金 **1 万元** ⇒ 只做「1 手交易所保证金 ≤ 3000 元（占本金 30%）」的品种。
筛选是**机械**的（品种参数 × 实时价现算），不写死名单 —— 价格与保证金率会变。

## 源的硬限制（实测，写死在代码里，不靠调用方自觉）

① 新浪分钟**每次固定 1023 根**（`count/start/page` 被忽略）⇒ 1m≈4 交易日、5m≈1 月、
   15m≈2.2 月、30m≈4.3 月、60m≈9 月、日线 12 年。**1 分钟历史只能从上线日起滚动累积。**
② 新浪分钟**没有成交额** ⇒ `amount` 落 NULL（**不许按 0 记，也不许拿价×量充数**）。
③ 东财清单名称是 **GBK**；列表含连续/指数伪码（`rbm`/`mm`/`FGM`）须过滤。
④ 郑商所在东财是 **3 位月份**（`FG701`），在新浪必须 **4 位**（`FG2701`）—— 见 `_futsrc.to_canonical`。

## 用法
其它旗标：--budget / --contracts / --no-raw / --no-verify / --pause / --self-test（见 `--help`）

    python 期货日更.py --dry-run                 # 只探数、出计划：不写库、不落原始层
    python 期货日更.py --refresh-contracts       # 只刷新合约清单 + 主力映射
    python 期货日更.py                           # 日更：在册合约的 6 个周期
    python 期货日更.py --freqs "1m,5m,1d"
    python 期货日更.py --varieties "MA,RB,FG"
    python 期货日更.py --since 2026-10-08 --until 2026-10-13
    python 期货日更.py --full                    # 首次建库：把窗口内能拿的全拿（同上，语义显式）
    python 期货日更.py --json
    python 期货日更.py --heal-main               # 存量修复：只重算 fut_main 的 prev_symbol/switched
    python 期货日更.py --no-fact                 # 只写原始层 + 业务层，不写事实层切片
    python 期货日更.py --fact-backfill           # 把业务层已有交易日**回填**成事实层
                                                 #   （D:\\A-data\\fact\\fut\\<数据集>\\<YYYY-MM>\\<日>.parquet；
                                                 #    幂等：已有 _meta 的单元跳过）

⚠️ 逗号列表在 PowerShell 下**必须加引号**（`--freqs "1m,5m"`；否则 `1m,5m` 里的字母会被当数值后缀吞掉）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
sys.path.insert(0, str(Path(__file__).resolve().parent))                 # scripts\v2\落地

from lakedb import lake_attach, notify_backup, ensure_catalog_wal        # noqa: E402
import _futsrc as FS                                                     # noqa: E402
from _原始层助手 import raw_scope, set_raw, raw_state                    # noqa: E402
import 期货规则 as FR                                                     # noqa: E402
import 交易日历 as CAL                                                   # noqa: E402
from 路径 import FACT_ROOT                                              # noqa: E402

# ── 统一日志（2026-10-12 接入）：人读走 print/stderr，同一条落盘 logs\
import os as _os_log, sys as _sys_log                                     # noqa: E402
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup                                       # noqa: E402
_LOG = _日志setup("期货日更")

CMD = "期货日更"
_KNOWN_FLAGS = ("--dry-run", "--full", "--json", "--help", "--refresh-contracts",
                "--varieties", "--contracts", "--freqs", "--since", "--until",
                "--budget", "--pause", "--no-raw", "--no-verify", "--self-test",
                "--heal-main", "--no-fact", "--fact-backfill")

# stdout/stderr 强制 UTF-8（2026-10-02 门禁踩过：Windows 管道默认 GBK ⇒ 中文日志乱码 /
# UnicodeEncodeError 让 rc 变 1，Agent 拿到的是崩溃而不是结果）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 —— 老 Python / 非文本流
        pass

DEFAULT_FREQS = ("1m", "5m", "15m", "30m", "60m", "1d")

#: 每轮日更的默认窗口（交易日数）—— 源是"最近 1023 根"制，窗口只用于**过滤入库范围**
DEFAULT_WINDOW_DAYS = 3

JSON_MODE = False
VERIFY = True
DRY = False
PAUSE = FS.DEFAULT_PAUSE
RAW_ON = True
BUDGET_S = 900.0
_t0 = time.time()

COLS = {
    "kline": ("symbol", "freq", "ts", "trading_day", "open", "high", "low", "close",
              "volume", "amount", "open_interest", "settle", "source"),
    "contract": ("symbol", "variety", "exch", "name", "price", "volume", "amount",
                 "open_interest", "limit_up", "limit_down", "updated_at", "source"),
    "variety": ("variety", "exch", "name", "multiplier", "multiplier_src", "price_tick",
                "unit", "margin_rate", "margin_exch", "margin_basis", "night_close",
                "fee_open", "fee_close", "fee_close_today", "fee_mode", "fee_src",
                "notional", "margin_per_lot", "in_scope", "reject_reason",
                "main_symbol", "main_amount", "updated_at", "source"),
    "main": ("trading_day", "variety", "main_symbol", "second_symbol", "rule",
             "oi", "volume", "prev_symbol", "switched", "updated_at"),
    "import_log": ("dataset", "symbol", "freq", "trade_date", "rows", "status",
                   "elapsed_ms", "created_at", "note"),
    # 逐日逐合约持仓量（2026-10-26 新增：给 F6 提供**同日**证据，见 DDL 注释）
    "oi_daily": ("trading_day", "symbol", "variety", "exch", "price", "volume",
                 "amount", "open_interest", "updated_at", "source"),
}

#: 短名 → 库内**表名**（DDL 用 `fut_` 前缀：与 A 股/加密的同名表在跨库查询时不必猜库；
#: 短名只在本脚本内部作调用键，避免 `contract`/`main` 这类词与 SQL 关键字混淆）
TABLE = {
    "kline": "fut_kline",
    "contract": "fut_contract",
    "variety": "fut_variety",
    "main": "fut_main",
    "import_log": "fut_import_log",
    "oi_daily": "fut_oi_daily",
}


# ---------------------------------------------------------------- 基础设施

def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)
    _LOG.info(msg, quiet=True)


def emit_json(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    """机器接口：末尾输出 envelope schema=1（stdout）。不加 `ensure_ascii`（CLI 接口规范 §1）。"""
    if not JSON_MODE:
        return
    # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
    # 成功态**逐字节一致**（`ensure_ascii=True` = 历史形态）；
    # 失败态按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`（兼容至 2027-02-28）。
    from _cli import emit_envelope                              # noqa: PLC0415
    emit_envelope(CMD, ok, data=data, code=code, msg=msg, ensure_ascii=True)


def connect_db(*, read_only: bool = True, create: bool = False):
    """挂 ducklake_fut（写方 ro=False 且 USE fut ⇒ 无前缀 DDL 落该库）。"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    # 资源上限按本机实际（AGENTS.md 硬约束 8：31.9GB 机器 ⇒ 脚本取 4GB 级）
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "fut", ro=read_only, create=create)
    return con


DDL = """
CREATE TABLE IF NOT EXISTS fut_kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, trading_day DATE,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, amount DOUBLE, open_interest DOUBLE, settle DOUBLE,
    source VARCHAR
);
CREATE TABLE IF NOT EXISTS fut_contract (
    symbol VARCHAR, variety VARCHAR, exch VARCHAR, name VARCHAR,
    price DOUBLE, volume DOUBLE, amount DOUBLE, open_interest DOUBLE,
    limit_up DOUBLE, limit_down DOUBLE, updated_at TIMESTAMP, source VARCHAR
);
CREATE TABLE IF NOT EXISTS fut_variety (
    variety VARCHAR, exch VARCHAR, name VARCHAR,
    multiplier DOUBLE, multiplier_src VARCHAR, price_tick DOUBLE, unit VARCHAR,
    margin_rate DOUBLE, margin_exch DOUBLE, margin_basis VARCHAR, night_close VARCHAR,
    fee_open DOUBLE, fee_close DOUBLE, fee_close_today DOUBLE, fee_mode VARCHAR,
    fee_src VARCHAR,
    notional DOUBLE, margin_per_lot DOUBLE, in_scope BOOLEAN, reject_reason VARCHAR,
    main_symbol VARCHAR, main_amount DOUBLE,
    updated_at TIMESTAMP, source VARCHAR
);
CREATE TABLE IF NOT EXISTS fut_main (
    trading_day DATE, variety VARCHAR, main_symbol VARCHAR, second_symbol VARCHAR,
    rule VARCHAR, oi DOUBLE, volume DOUBLE, prev_symbol VARCHAR, switched BOOLEAN,
    updated_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS fut_import_log (
    dataset VARCHAR, symbol VARCHAR, freq VARCHAR, trade_date DATE,
    rows BIGINT, status VARCHAR, elapsed_ms BIGINT, created_at TIMESTAMP, note VARCHAR
);
-- 🔴 2026-10-26（DEF-20261026-01）：**逐日**逐合约持仓量快照。
--    `fut_contract` 只有**单份**快照（每次覆盖写）⇒ 拿它核"某日主力是否当日持仓量最大"必然跨日、
--    周末/夜盘一旦刷新就假红。本表把"当日那份证据"按 `trading_day` 固化下来，
--    ⇒ 质检 F6 才有**同日 + 全覆盖**的证据可用（852 合约/日，体量可忽略）。
CREATE TABLE IF NOT EXISTS fut_oi_daily (
    trading_day DATE, symbol VARCHAR, variety VARCHAR, exch VARCHAR,
    price DOUBLE, volume DOUBLE, amount DOUBLE, open_interest DOUBLE,
    updated_at TIMESTAMP, source VARCHAR
);
"""


def ensure_schema(con) -> None:
    for stmt in [s.strip() for s in DDL.split(";") if s.strip()]:
        con.execute(stmt)


def bulk_replace(con, table: str, where: str, params: list, rows: list) -> int:
    r"""**先删区间、再批量插入**（DuckLake 无 PK，幂等全靠这一步）。

    🔴 全项目纪律：**禁用 `con.executemany`**（实测 4320 行 157 秒 ≈ 36ms/行，
    且有"跑完没落库"的静默失败）—— 批量 `register(df)` + 单条 `INSERT ... SELECT` 快 4000×。
    `where="true"` = 全表替换（快照类表：合约清单 / 品种参数）。
    """
    import pandas as pd
    if not rows:
        return 0
    tname = TABLE[table]
    df = pd.DataFrame(rows, columns=list(COLS[table]))
    con.register("_stage", df)
    try:
        con.execute("BEGIN TRANSACTION")
        if str(where).strip().lower() == "true":
            con.execute(f"DELETE FROM {tname}")
        else:
            con.execute(f"DELETE FROM {tname} WHERE {where}", params)
        con.execute(f"INSERT INTO {tname} SELECT * FROM _stage")
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        con.unregister("_stage")
    return len(df)


def verify_rows(con, table: str, where: str, params: list, expect: int) -> None:
    """写后读回核对（fail-closed）：写库路径不能只信返回值。"""
    tname = TABLE[table]
    if str(where).strip().lower() == "true":
        got = con.execute(f"SELECT count(*) FROM {tname}").fetchone()[0]
    else:
        got = con.execute(f"SELECT count(*) FROM {tname} WHERE {where}", params).fetchone()[0]
    if int(got) != int(expect):
        raise RuntimeError(f"{tname} 写后读回不符：期望 {expect} 行，实得 {got} 行（{where}）")


# ---------------------------------------------------------------- 事实层
# 🔴 DEF-20261110-62（2026-11-11）：**三层铁律**要求「进 DuckLake 的数据先落原始层 →
# 清洗成事实层 → 再进业务层」，而期货域原先只有「原始层 → 业务层」两层半 ⇒ 每次重建都要
# 回放原始层（贵、不可分段）、且业务层错无法用事实层交叉验证。
# 本段把**每轮已落库的切片**按 (dataset, trading_day) 落成事实层 parquet：
#   `FACT_ROOT/fut/<dataset>/<YYYY-MM>/<YYYY-MM-DD>.parquet` + `<...>_meta.json`
# 形态与加密域同构（`fact/crypto/<dataset>/[<freq>]/<YYYY-MM>/<day>.parquet`）。
# 存量历史日**没有**事实层（本改造 2026-11-11 才上线，源侧不可回溯到更早的 1m）
# ⇒ 由 `--fact-backfill` 从业务层**显式回填**（要人点名跑，不是日更默认动作），
# 回填后 `业务层重建.py --domain fut` 才可能逐值 0 差异。
FACT_ON = True


def fact_path(dataset: str, day: str) -> Path:
    """事实层落点（单一真相）：`fut/<dataset>/<YYYY-MM>/<YYYY-MM-DD>.parquet`。"""
    d = str(day).replace("-", "")[:8]
    ym = f"{d[:4]}-{d[4:6]}"
    return FACT_ROOT / "fut" / dataset / ym / f"{ym}-{d[6:8]}.parquet"


def _fact_meta_path(p: Path) -> Path:
    return p.with_name(p.stem + "_meta.json")


def write_fact(con, dataset: str, day: str, sql: str) -> dict:
    """把一个 (dataset, trading_day) 切片落成事实层 parquet（**原子落盘**）。

    ⚠️ `sql` 必须**自足**：DuckDB 的 `COPY (...) TO` 不接受 prepared 参数 ⇒ 日期由调用方
    以 `DATE 'YYYY-MM-DD'` 字面量内联（日期全部由本脚本从交易日历生成，非外部输入）。

    🔴 硬约束 3：不允许直接写 `fact\\`，写入一律 `.parquet.tmp` → `os.replace`。
    写后回读行数（fail-closed：不只看 COPY 的返回值），并落 `_meta.json` 记来源与 sha256。
    """
    if not FACT_ON:
        return {"skipped": True}
    p = fact_path(dataset, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    con.execute("COPY (" + sql + f") TO '{tmp.as_posix()}' (FORMAT parquet)")
    n = int(con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0])
    os.replace(tmp, p)
    h = hashlib.sha256(p.read_bytes()).hexdigest()
    meta = {
        "dataset": dataset, "trading_day": str(day), "rows": n, "sha256": h,
        "source": "lake:fut", "source_kind": "lake_slice",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tool_version": "期货日更/1.0.0",
        "note": "从业务层切片（2026-11-11 起日更默认写；历史由 --fact-backfill 回填）",
    }
    _fact_meta_path(p).write_bytes(
        json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    return {"rows": n, "path": str(p)}


def fact_days(con, dataset: str) -> list[str]:
    """业务层现有交易日（`--fact-backfill` 用）。

    🔴 表名必须带 `fut.` 前缀：`--fact-backfill` 走的是 `connect_db(read_only=True)`，
    该连接**没有** `USE fut`（只有写方才会 USE）⇒ 无前缀会 `Catalog Error: Table with
    name fut_kline does not exist`（2026-11-11 实测，批次2 漏测）。
    """
    col = {"kline": "trading_day", "main": "trading_day", "oi_daily": "trading_day"}.get(dataset)
    if not col:
        return []
    tname = TABLE[dataset]
    rows = con.execute(
        f"SELECT DISTINCT strftime(trading_day, '%Y%m%d') FROM fut.{tname} "
        f"WHERE trading_day IS NOT NULL ORDER BY 1").fetchall()
    return [r[0] for r in rows]


def backfill_fact(con, *, datasets: tuple[str, ...] = ("kline", "main", "oi_daily")) -> dict:
    """从业务层**显式回填**事实层（幂等；已存在且行数相同则跳过）。"""
    out: dict[str, dict] = {}
    for ds in datasets:
        days = fact_days(con, ds)
        n_new = n_skip = n_rows = 0
        for d in days:
            p = fact_path(ds, d)
            have = None
            if p.is_file():
                mp = _fact_meta_path(p)
                try:
                    have = int(json.loads(mp.read_bytes().decode("utf-8")).get("rows"))
                except Exception:  # noqa: BLE001
                    have = None
            if have is not None:
                n_skip += 1
                continue
            _iso = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            r = write_fact(con, ds, d,
                           f"SELECT * FROM fut.{TABLE[ds]} WHERE trading_day = DATE '{_iso}'")
            n_new += 1
            n_rows += int(r.get("rows") or 0)
        out[ds] = {"days": len(days), "written": n_new, "skipped": n_skip, "rows": n_rows}
    return out


def _status_for(trading_day: str, now: datetime | None = None) -> str:
    """账本状态：`ok` = 该交易日已收盘（15:00 后）；`partial` = 仍在盘中/夜盘。

    ⚠️ 与加密域同一条纪律：**未走完的当日必须记 partial** —— `logged_days` 只认 ok，
    否则尾段永不重取（加密域 2026-10-02 踩过：账本 ok 而当日只到 02:25）。
    """
    return "ok" if FR.Calendar([]).session_closed(trading_day, now) else "partial"


# ---------------------------------------------------------------- 交易日 / 夜盘归属
# Calendar（交易日 + 夜盘归下一交易日）正本在 `期货规则.py`（落地与质检共用一份）。
Calendar = FR.Calendar


# ---------------------------------------------------------------- 合约发现 / 主力映射

def discover(con, s, *, now: datetime) -> dict:
    """拉 6 家交易所的合约清单 → 覆盖写 `fut_contract`；返回按品种聚合的候选。"""
    rows, per_market, raws = [], {}, 0
    ts_now = now.replace(microsecond=0)
    for market, (exch, _cn) in sorted(FS.MARKETS.items()):
        # 🔴 **必须 `as sink` 并把 sink 传给 fetcher**（2026-10-13 修的真漏接）：
        # 原先只建了 `raw_scope(...)` 上下文、**没绑定 sink、也没传给 `em_list`**
        # ⇒ 缓冲永远空 ⇒ 原始层**一份都不落**（"接线在、实际不落"的典型）。
        # 对照同文件的 K 线路径：`FS.sina_daily(..., sink=sink.feed)` 才是对的写法。
        # 判据：跑 `--refresh-contracts` 后 `D:/A-data/raw/fut\<日>\contracts_<market>.gz`
        # 必须出现，且 `_index\<日>.idx.jsonl` 里能查到 ident（RW-2 逐字节 sha256 会核）。
        with raw_scope(None, domain="fut", day=now.strftime("%Y%m%d"),
                       ident=f"contracts_{market}",
                       url=f"https://futsseapi.eastmoney.com/list/{market}") as sink:
            payload = FS.em_list(s, market, sink=sink.feed)
        per_market[exch] = {"total": payload["total"], "n": len(payload["list"])}
        for rec in payload["list"]:
            dm = str(rec.get("dm") or "")
            if not FS.is_real_contract(dm):
                continue
            sym = FS.to_canonical(dm, exch, today=now.date())
            rows.append({
                "symbol": sym, "variety": FS.variety_of(dm), "exch": exch,
                "name": str(rec.get("name") or ""),
                "price": _f(rec.get("p")), "volume": _f(rec.get("vol")),
                "amount": _f(rec.get("cje")), "open_interest": _f(rec.get("ccl")),
                "limit_up": _f(rec.get("zt")), "limit_down": _f(rec.get("dt")),
                "updated_at": ts_now, "source": f"em_list:{market}",
            })
        raws += 1
    log(f"合约清单：{len(rows)} 个真合约（{per_market}）")
    if not DRY:
        n = bulk_replace(con, "contract", "true", [], rows)
        if VERIFY:
            verify_rows(con, "contract", "true", [], n)
    return {"rows": rows, "raws": raws, "per_market": per_market}


def _f(x) -> float | None:
    try:
        if x is None or x == "" or x == "-":
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def pick_main(rows: list[dict], *, today_open: str) -> list[dict]:
    """按**持仓量最大**给每个品种排名（当日快照口径）→ 主力/次主力。"""
    by_var: dict[str, list[dict]] = {}
    for r in rows:
        by_var.setdefault(r["variety"], []).append(r)
    out = []
    for var, lst in sorted(by_var.items()):
        lst = [x for x in lst if (x.get("open_interest") or 0) > 0]
        lst.sort(key=lambda x: (-(x.get("open_interest") or 0), x["symbol"]))
        if not lst:
            continue
        top = lst[0]
        second = lst[1] if len(lst) > 1 else None
        out.append({
            "trading_day": datetime.strptime(today_open, "%Y%m%d").date(),
            "variety": var, "main_symbol": top["symbol"],
            "second_symbol": second["symbol"] if second else None,
            "rule": "oi_max", "oi": top.get("open_interest"), "volume": top.get("volume"),
            "prev_symbol": None, "switched": None,
            "updated_at": datetime.now().replace(microsecond=0),
        })
    return out


def _link_expect_sql(tname: str) -> str:
    """`prev_symbol` / `switched` 的**期望值**表达式（单一正本）。

    ⚠️ 质检 `期货质检.py::f6_main` 的「链接自洽」子判据用**同一个口径**；
    改这里的 `lag(...)` 语义必须同步改质检（两侧各有测试覆盖）。
    """
    cols = ", ".join(COLS["main"])
    return f"""
        WITH h AS (
            SELECT {cols},
                   lag(main_symbol) OVER (PARTITION BY variety ORDER BY trading_day) AS expect_prev
            FROM {tname}
        )
        SELECT * FROM h
    """


def heal_main_links(con, *, quiet: bool = False) -> int:
    """由 `main_symbol` 的**逐品种逐日历史**重算 `prev_symbol` / `switched`（幂等、可自愈）。

    🔴 为什么必须有这一步（缺陷 FUT-20261014-01，2026-10-14 生产模式实测）：
    原 `settle_main` 拿 `WHERE trading_day = (SELECT max(trading_day) FROM fut_main)` 当基准
    —— **当天一旦被重写，基准就变成自己**。机械任务 `17:40` 跑时夜盘未开 ⇒ 当天先写一次，
    此后任何重跑都命中；而留库的最终版本恰好总是重写后的那一版 ⇒ 污染必然复发。
    实测（修复前）：82 品种 × 2 天 = 164 行**全部** `prev_symbol == main_symbol`，
    `switched` 恒 false；当天真换月的 5 个品种（NI/PB/SF/SS/ZN）只标对 2 个。

    修法要点：**「上一交易日的主力」只由历史决定，与"今天写了几次"无关** —— 所以把它做成
    全表重算式自愈，任何历史污染（含本缺陷造成的存量）在下次运行时一并修正。
    值不变 ⇒ **一行都不写**（不产生无谓的 DuckLake 版本膨胀）。

    返回被改写的**行数**（不是被改写的交易日数）。
    """
    tname = TABLE["main"]
    cols = list(COLS["main"])
    rows = con.execute(_link_expect_sql(tname)).fetchall()
    need: dict = {}
    for r in rows:
        d = dict(zip(cols, r[:len(cols)]))
        expect_prev = r[len(cols)]
        expect_sw = bool(expect_prev is not None and expect_prev != d["main_symbol"])
        cur_sw = d["switched"]
        if d["prev_symbol"] != expect_prev or bool(cur_sw) != expect_sw or cur_sw is None:
            need.setdefault(d["trading_day"], {})[d["variety"]] = (expect_prev, expect_sw)
    if not need:
        return 0
    total = 0
    for day in sorted(need):
        fix = need[day]
        day_rows = con.execute(
            f"SELECT {', '.join(cols)} FROM {tname} WHERE trading_day = ?", [day]).fetchall()
        out_rows = []
        for r in day_rows:
            d = dict(zip(cols, r))
            if d["variety"] in fix:
                d["prev_symbol"], d["switched"] = fix[d["variety"]]
            out_rows.append(d)
        n = bulk_replace(con, "main", "trading_day = ?", [day], out_rows)
        if VERIFY:
            verify_rows(con, "main", "trading_day = ?", [day], n)
        total += len(fix)
        if not quiet:
            log(f"  fut_main 链接修复 [{day}]：改写 {len(fix)} / {len(out_rows)} 行")
    return total


def settle_oi_daily(con, rows: list[dict], *, trading_day: str) -> int:
    r"""把**这一次**拉到的逐合约持仓量按 `trading_day` 固化进 `fut_oi_daily`。

    为什么必须有（2026-10-26，DEF-20261026-01）：`fut_contract` 是**单份覆盖写**的快照，
    而 `fut_main` 是**逐日**的行。用快照回核历史某日主力 ⇒ 快照已被后来的 run（周末/夜盘）
    刷新 ⇒ **跨日比较** ⇒ 近换月必然假红（实测 10-23 有 4 条假红：B/BC/LU/NR）。
    把"当日那份证据"按日固化后，质检 `F6` 才能拿到**同日 + 全合约覆盖**的证据。
    ⚠️ 语义与 `pick_main` **同一次快照同一天**（同一 `trading_day`、同一批 `rows`）——
    两边必须一起写，否则又会出现"证据与结论不同刻"的老问题。

    幂等：同一 `trading_day` 重跑 = 先删该日再插（`bulk_replace`），**不做跨日覆盖**。
    """
    if not rows:
        return 0
    td = datetime.strptime(str(trading_day).replace("-", ""), "%Y%m%d").date()
    out = [{
        "trading_day": td, "symbol": r["symbol"], "variety": r["variety"], "exch": r["exch"],
        "price": r.get("price"), "volume": r.get("volume"), "amount": r.get("amount"),
        "open_interest": r.get("open_interest"), "updated_at": r.get("updated_at"),
        "source": r.get("source"),
    } for r in rows]
    n = bulk_replace(con, "oi_daily", "trading_day = ?", [td], out)
    if VERIFY:
        verify_rows(con, "oi_daily", "trading_day = ?", [td], n)
    log(f"  fut_oi_daily[{td}]：{n} 个合约的**当日**持仓量已固化（F6 的同日证据）")
    return n


def settle_main(con, rows: list[dict]) -> int:
    """写 `fut_main` 当天切片；`prev_symbol` / `switched` 交给 `heal_main_links` 统一重算。

    🔴 缺陷 FUT-20261014-01（本仓修复，2026-10-14）：见 `heal_main_links` 的 docstring。
    这里刻意**不再查库取基准**（"写什么日子"与"库里已有哪几天"无关），
    占位值 `prev_symbol=None` / `switched=False` 随即被 `heal_main_links` 覆盖：
    无前一日 ⇒ `prev=None, switched=False`；有换月 ⇒ `switched=True`。
    """
    if not rows:
        return 0
    for r in rows:
        r["prev_symbol"] = None
        r["switched"] = False
    where = "trading_day = ?"
    n = bulk_replace(con, "main", where, [rows[0]["trading_day"]], rows)
    if VERIFY:
        verify_rows(con, "main", where, [rows[0]["trading_day"]], n)
    fixed = heal_main_links(con, quiet=True)
    if fixed:
        log(f"  fut_main 链接自洽：修正 {fixed} 行（含历史存量）")
    return n


# ---------------------------------------------------------------- 保证金表（口径输入）

def refresh_margin(con, s, *, now: datetime) -> dict:
    """刷新「期货公司当日保证金/涨跌停表」→ 写本地缓存 + 原始层。

    **fail-closed 树**（三条路，绝不静默用默认值）：
      ① 抓到了 → 用新表（记 URL 与日期）；
      ② 抓不到但有缓存 → 用缓存，**大声告警**并记 `stale=True`（产物里回显缓存日期）；
      ③ 都没有 → 返回空表 ⇒ 所有保证金判为 `unknown` ⇒ 筛选出局 + 告警（不猜任何费率）。
    """
    cache = FR.load_margin_cache()
    try:
        with raw_scope(None, domain="fut", day=now.strftime("%Y%m%d"),
                       ident="margin_jifco", url=FS.JIFCO_LIST) as sink:
            payload = _jifco_with_sink(s, sink)
        payload["source"] = "jifco"
        payload["fetched_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        payload["stale"] = False
        if not DRY:
            FR.save_margin_cache(payload)
        log(f"保证金表已刷新：{payload['url']}（{len(payload['rows'])} 个品种，日期 {payload['date']}）")
        return payload
    except Exception as e:  # noqa: BLE001
        if cache:
            log(f"⚠️ 保证金表抓取失败（{type(e).__name__}: {str(e)[:100]}）"
                f"—— **回落到缓存**（日期 {cache.get('date')}，来源 {cache.get('source')}）")
            cache = dict(cache)
            cache["stale"] = True
            return cache
        log(f"⚠️ 保证金表抓取失败且**无缓存**（{type(e).__name__}: {str(e)[:120]}）"
            f"—— 保证金一律判 unknown，1 万元档筛选本轮为空（fail-closed，不猜费率）")
        return {}


def _jifco_with_sink(s, sink) -> dict:
    """`_futsrc.jifco_margin` 的原始层版本：列表页 + 文章页两次响应都进 sink。"""
    url, day = FS.jifco_margin_url(s)
    r = FS._get(s, url, referer=FS.JIFCO_LIST)
    sink.feed(r)
    rows = FS.parse_jifco_margin(FS._decode_html(r))
    if not rows:
        raise FS.FutSourceError(f"保证金表解析为空（页面结构可能变了）：{url}")
    return {"url": url, "date": day, "rows": rows}


def screen_varieties(rows: list[dict], *, now: datetime, margin: dict) -> list[dict]:
    """把「品种参数 × 主力合约实时价 × 保证金率」算成 名义/单手保证金，给出**分档**。

    · 乘数：`期货规则.SPEC` 权威值优先；没有则用**东财清单反推**（标 `est:em`，
      质检里对拍 —— 反推值只作兜底，不当权威）。
    · 保证金：期货公司当日标准（带**逐合约例外**收敛），口径标签原样落列；
      抓不到 ⇒ `unknown` ⇒ 出局（**fail-closed，不猜**）。
    · 是否落数据：与保证金来源**解耦**（`FR.land_ok(名义)`）—— 数据面不该被第三方页面绑架。
    """
    by_var: dict[str, dict] = {}
    for r in rows:
        if (r.get("open_interest") or 0) <= 0:
            continue
        cur = by_var.get(r["variety"])
        if cur is None or (r.get("open_interest") or 0) > (cur.get("open_interest") or 0):
            by_var[r["variety"]] = r
    out = []
    for var, rec in sorted(by_var.items()):
        spec = FR.spec_of(var)
        mult, msrc = spec.get("multiplier"), "spec:exchange"
        if not mult:
            mult, msrc = FS.est_multiplier(_em_rec_of(rec)), "est:em"
            mult = round(mult) if isinstance(mult, (int, float)) else None
        price = rec.get("price")
        notional = (price * mult) if (price and mult) else None
        rate, basis = FR.margin_of(margin, var, rec["symbol"])
        mrate = rate if "override" not in basis else rate      # 例外值也照用，但标签不同
        margin_per_lot = (notional * mrate) if (notional and mrate) else None
        in_scope, why = FR.tier(margin_per_lot, rec.get("amount"))
        out.append({
            "variety": var, "exch": rec["exch"], "name": spec.get("name") or rec.get("name"),
            "multiplier": mult, "multiplier_src": msrc,
            "price_tick": spec.get("price_tick"), "unit": spec.get("unit"),
            "margin_rate": mrate, "margin_exch": spec.get("margin_exch"),
            "margin_basis": basis, "night_close": spec.get("night_close"),
            "fee_open": spec.get("fee_open"), "fee_close": spec.get("fee_close"),
            "fee_close_today": spec.get("fee_close_today"), "fee_mode": spec.get("fee_mode"),
            "fee_src": spec.get("src") or "",
            "notional": notional, "margin_per_lot": margin_per_lot,
            "in_scope": in_scope, "reject_reason": "" if in_scope else why,
            "main_symbol": rec["symbol"], "main_amount": rec.get("amount"),
            "updated_at": now.replace(microsecond=0),
            "source": f"em_list+{basis}",
        })
    return out


def _em_rec_of(rec: dict) -> dict:
    """把落库行还原成 `est_multiplier` 需要的形状（用最新价当均价近似，误差 ~0.5%）。"""
    return {"vol": rec.get("volume"), "cje": rec.get("amount"),
            "p": rec.get("price"), "h": None, "l": None, "c": None}


# ---------------------------------------------------------------- K 线落地

def land_symbol(con, s, sym: str, sina_code: str, freqs: tuple[str, ...],
                cal: Calendar, *, keep_days: list[str] | None, now: datetime,
                days_sink: set | None = None) -> dict:
    """落一个 symbol 的所有周期（**一个作用域内合并写原始层**）。

    返回 `{freq: {"rows": n, "days": k, "status": ...}}`。
    """
    stat: dict[str, dict] = {}
    daykey = (keep_days[-1] if keep_days else now.strftime("%Y%m%d"))
    with raw_scope(None, domain="fut", day=daykey, ident=sym,
                   url="sina:fewmin/daily", params={"freqs": ",".join(freqs)}) as sink:
        for freq in freqs:
            t1 = time.time()
            try:
                bars = (FS.sina_daily(s, sina_code, sink=sink.feed) if freq == "1d"
                        else FS.sina_min(s, sina_code, freq, sink=sink.feed))
            except FS.FutSourceError as e:
                stat[freq] = {"rows": 0, "status": "fail", "err": str(e)[:160]}
                continue
            rows, drop, days = _to_rows(sym, freq, bars, cal, keep_days)
            if not rows:
                stat[freq] = {"rows": 0, "status": "empty", "dropped": drop,
                              "ms": int((time.time() - t1) * 1000)}
                continue
            days_sorted = sorted(days)
            where = ("symbol = ? AND freq = ? AND trading_day BETWEEN ? AND ?")
            params = [sym, freq, datetime.strptime(days_sorted[0], "%Y%m%d").date(),
                      datetime.strptime(days_sorted[-1], "%Y%m%d").date()]
            if DRY:
                stat[freq] = {"rows": len(rows), "days": len(days), "dry": True}
                continue
            n = bulk_replace(con, "kline", where, params, rows)
            if VERIFY:
                verify_rows(con, "kline", where, params, n)
            _mark_days(con, "kline", sym, freq, days_sorted, rows, now, drop=drop)
            if days_sink is not None:
                days_sink.update(days_sorted)
            stat[freq] = {"rows": len(rows), "days": len(days), "dropped": drop,
                          "ms": int((time.time() - t1) * 1000)}
    return stat


def _to_rows(sym: str, freq: str, bars: list[dict], cal: Calendar,
             keep_days: list[str] | None) -> tuple[list[dict], dict, set[str]]:
    """bar → 库行（补 `trading_day`），并**丢弃非交易日 / 窗口外 / 不可能值**的 bar。

    🔴 **不可能值必须挡在库外**（照 A 股 `build-biz` 的先例：任一价 ≤0 的 bar 不进业务层，
    并记台账）：新浪**主力连续**的早年日线存在 `low > min(open,close)` / `high < max(open,close)`
    这类自洽违反（2026-10-13 实测 139 行，全部落在 `*0.*` 连续码、2009~2015 年、成交量为 0）。
    原样入库会让质检的 OHLC 判据**天天报红**，而"天天红"等于没有判据。
    丢弃**按原因计数**并写进账本 `note`（可追溯，不是静默丢）。
    """
    rows, days = [], set()
    drop = {"non_trading": 0, "out_of_window": 0, "impossible": 0, "settle_bad": 0}
    keep = set(keep_days) if keep_days else None
    for b in bars:
        ts = FS.parse_ts(b["ts"])
        td = cal.trading_day(ts)
        if td is None:
            drop["non_trading"] += 1
            continue
        if keep is not None and td not in keep:
            drop["out_of_window"] += 1
            continue
        o, h, l, c = b["open"], b["high"], b["low"], b["close"]
        if (o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l
                or h < max(o, c) or l > min(o, c) or (b["volume"] or 0) < 0):
            drop["impossible"] += 1
            continue
        st = b.get("settle")
        if st is not None and (st > h * 1.2 or st < l * 0.8):
            # 结算价与其自身振幅不相容 ⇒ **该字段不可用**（实测：`FU0.SHFE` 2011-11~12
            # 燃料油重新挂牌前后拼接，settle≈5×价格，8 行）。价格行本身有效，故只置 NULL。
            st, _ = None, drop.__setitem__("settle_bad", drop["settle_bad"] + 1)
        days.add(td)
        rows.append({
            "symbol": sym, "freq": freq, "ts": ts,
            "trading_day": datetime.strptime(td, "%Y%m%d").date(),
            "open": o, "high": h, "low": l, "close": c,
            "volume": b["volume"], "amount": b["amount"],
            "open_interest": b.get("oi"), "settle": st,
            "source": "sina",
        })
    return rows, drop, days


def _mark_days(con, table: str, sym: str, freq: str, days: list[str],
               rows: list[dict], now: datetime, drop: dict | None = None) -> None:
    """账本：一个连续区间一次事务（**不逐日 mark** —— 加密域实测逐行记账占 99.8% 时间）。

    `drop` = 本轮的丢弃原因计数，写进 `note`（**丢弃必须可追溯**：不可能值过滤
    是照 A 股 build-biz 的先例，但"过滤了什么"得留在账上）。
    """
    per: dict[str, int] = {d: 0 for d in days}
    for r in rows:
        per[r["trading_day"].strftime("%Y%m%d")] = per.get(r["trading_day"].strftime("%Y%m%d"), 0) + 1
    note = ""
    if drop:
        nz = {k: v for k, v in drop.items() if v}
        if nz:
            note = "drop:" + ",".join(f"{k}={v}" for k, v in nz.items())
    recs = []
    ts_now = now.replace(microsecond=0)
    for d in days:
        recs.append({
            "dataset": "kline", "symbol": sym, "freq": freq,
            "trade_date": datetime.strptime(d, "%Y%m%d").date(),
            "rows": per.get(d, 0), "status": _status_for(d, now),
            "elapsed_ms": 0, "created_at": ts_now, "note": note,
        })
    import pandas as pd
    if not recs:
        return
    df = pd.DataFrame(recs, columns=list(COLS["import_log"]))
    con.register("_led", df)
    try:
        con.execute("BEGIN TRANSACTION")
        con.execute(f"DELETE FROM {TABLE['import_log']} WHERE symbol = ? AND freq = ? "
                    "AND trade_date BETWEEN ? AND ?",
                    [sym, freq, recs[0]["trade_date"], recs[-1]["trade_date"]])
        con.execute(f"INSERT INTO {TABLE['import_log']} SELECT * FROM _led")
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        con.unregister("_led")


def logged_days(con, symbol: str, freq: str) -> set[str]:
    """账本里**已 ok** 的交易日（partial/fail 视为未入库 ⇒ 下次重取）。"""
    cur = con.execute(
        f"SELECT strftime(trade_date, '%Y%m%d') FROM {TABLE['import_log']} "
        "WHERE symbol = ? AND freq = ? AND status = 'ok'", [symbol, freq]).fetchall()
    return {str(x[0]) for x in cur}


# ---------------------------------------------------------------- 自检（离线纯函数，进回归网）

def self_test() -> int:
    r"""离线自检：**本域最容易错、后果最贵的两段纯逻辑**要好使，且退化时必须报红。

    ① **夜盘归属**（错一天 = 前视一天，而行情/主键判据全绿 ⇒ 只有这条能兜住）
    ② **不可能值过滤 + 结算价不可用置 NULL**（源侧脏数据的唯一入口，
       `drop:` 计数必须可追溯；放行一行 = 质检 F4 天天红）
    ③ 账本状态（未走完的当日必须 `partial`，否则尾段永不重取）
    """
    days = ["20261008", "20261009", "20261012", "20261013"]
    cal = Calendar(days)
    cases: list[tuple[str, bool, str]] = []

    def _rows(ts: str, o=100.0, h=101.0, l=99.0, c=100.5, settle=None, keep=None):
        bar = {"ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": 1.0,
               "amount": None, "oi": 2.0, "settle": settle}
        return _to_rows("T2601.X", "1m", [bar], cal, keep)

    r, d, ds = _rows("2026-10-08 21:05:00")
    cases.append(("夜盘 21:05 归**下一**交易日（10-08 → 10-09）",
                  [x["trading_day"].strftime("%Y%m%d") for x in r] == ["20261009"], f"{d} {ds}"))
    r, d, _ = _rows("2026-10-09 01:30:00")
    cases.append(("跨零点夜盘 01:30 归当日（10-09）",
                  [x["trading_day"].strftime("%Y%m%d") for x in r] == ["20261009"], f"{d}"))
    r, d, _ = _rows("2026-10-09 09:01:00")
    cases.append(("日盘 09:01 归当日（10-09）",
                  [x["trading_day"].strftime("%Y%m%d") for x in r] == ["20261009"], f"{d}"))
    r, d, _ = _rows("2026-10-10 09:01:00")        # 周六，非开市日
    cases.append(("非开市日的 bar 丢弃并计数",
                  (not r) and d["non_trading"] == 1, f"{d}"))
    r, d, _ = _rows("2026-10-09 09:01:00", o=100.0, h=99.0, l=101.0, c=100.0)   # high<low
    cases.append(("不可能值（high<low）丢弃并计数",
                  (not r) and d["impossible"] == 1, f"{d}"))
    r, d, _ = _rows("2026-10-09 09:01:00", o=1000.0, h=1010.0, l=990.0, c=1005.0, settle=5000.0)
    cases.append(("结算价与振幅不相容 ⇒ 置 NULL + settle_bad（价格行保留）",
                  bool(r) and r[0]["settle"] is None and d["settle_bad"] == 1, f"{d}"))
    r, d, _ = _rows("2026-10-09 09:01:00", keep=["20261013"])
    cases.append(("窗口外的 bar 丢弃并计数",
                  (not r) and d["out_of_window"] == 1, f"{d}"))
    cases.append(("账本：15:00 后记 ok",
                  _status_for("20261013", datetime(2026, 10, 13, 15, 30)) == "ok", ""))
    cases.append(("账本：盘中记 partial（否则尾段永不重取）",
                  _status_for("20261013", datetime(2026, 10, 13, 10, 0)) == "partial", ""))
    # 逐合约保证金例外（近月更贵）——口径输入，值得钉住
    row = {"margin": 0.11, "overrides": [
        {"kind": "contract", "code": "MA611", "margin": 0.13},
        {"kind": "month_range", "from": "2703", "to": "2709", "margin": 0.16}]}
    cases.append(("逐合约例外：MA2611 → 0.13 / MA2703 → 0.16 / MA2701 → 0.11",
                  (FS.resolve_margin("MA", "MA2611.CZCE", row)[0] == 0.13
                   and FS.resolve_margin("MA", "MA2703.CZCE", row)[0] == 0.16
                   and FS.resolve_margin("MA", "MA2701.CZCE", row)[0] == 0.11), ""))

    # ④ **FUT-20261014-01 回归**：`fut_main` 的 `prev_symbol`/`switched` 在**同一天重写**后
    #    必须逐位不变。修复前拿 `max(trading_day)` 当比较基准 ⇒ 当天一重写基准就变成自己
    #    （机械任务 17:40 先写一次 partial，之后任何重跑都命中；留库的恰好总是重写后那一版）。
    import duckdb as _dd
    con = _dd.connect()
    con.execute(
        "CREATE TABLE fut_main (trading_day DATE, variety VARCHAR, main_symbol VARCHAR,"
        " second_symbol VARCHAR, rule VARCHAR, oi DOUBLE, volume DOUBLE, prev_symbol VARCHAR,"
        " switched BOOLEAN, updated_at TIMESTAMP)")

    def _mk(day: str, sym: str) -> dict:
        return {"trading_day": date.fromisoformat(day), "variety": "C", "main_symbol": sym,
                "second_symbol": None, "rule": "oi_max", "oi": None, "volume": None,
                "prev_symbol": None, "switched": False,
                "updated_at": datetime(2026, 10, 13)}

    def _q():
        return con.execute("select trading_day, main_symbol, prev_symbol, switched from fut_main"
                           " order by trading_day").fetchall()

    settle_main(con, [_mk("2026-10-13", "C2701.DCE")])          # 首日：无前一日
    settle_main(con, [_mk("2026-10-14", "C2705.DCE")])          # 换月日：C2701 → C2705
    want = _q()
    cases.append(("fut_main 首日 prev=NULL/switched=false；换月日 prev=旧主力/switched=true",
                  (want[0][2] is None and want[0][3] is False
                   and want[1][2] == "C2701.DCE" and want[1][3] is True), f"{want}"))
    settle_main(con, [_mk("2026-10-14", "C2705.DCE")])          # 🔴 同一天**重写**
    cases.append(("fut_main 同一天重写后 prev/switched 逐位不变（FUT-20261014-01 回归）",
                  _q() == want, f"{_q()}"))
    con.close()

    # ⑤ **DEF-20261026-01 的载体回归**：`fut_oi_daily` 必须**按日**固化（同日重跑 = 覆盖当日、
    #    **不许**串到别的日期）。它是质检 F6「同日持仓量」的唯一正本 —— 串日 = 假红的根因复发。
    con = _dd.connect()
    con.execute("CREATE TABLE fut_oi_daily (trading_day DATE, symbol VARCHAR, variety VARCHAR,"
                " exch VARCHAR, price DOUBLE, volume DOUBLE, amount DOUBLE,"
                " open_interest DOUBLE, updated_at TIMESTAMP, source VARCHAR)")

    def _oi(day: str, sym: str, oi: float) -> dict:
        return {"trading_day": date.fromisoformat(day), "symbol": sym, "variety": "C",
                "exch": "DCE", "price": 2200.0, "volume": 1.0, "amount": 1.0,
                "open_interest": oi, "updated_at": datetime(2026, 10, 13, 17, 40),
                "source": "em_list:113"}

    settle_oi_daily(con, [_oi("2026-10-13", "C2701.DCE", 1000.0),
                          _oi("2026-10-13", "C2705.DCE", 500.0)], trading_day="20261013")
    settle_oi_daily(con, [_oi("2026-10-14", "C2701.DCE", 900.0),
                          _oi("2026-10-14", "C2705.DCE", 1600.0)], trading_day="20261014")
    got = con.execute("select trading_day, symbol, open_interest from fut_oi_daily"
                      " order by 1, 2").fetchall()

    def _oi_q(day, sym):
        return [float(r[2]) for r in got if str(r[0]) == day and r[1] == sym]

    cases.append(("fut_oi_daily 按日固化：两日互不覆盖",
                  _oi_q("2026-10-13", "C2705.DCE") == [500.0]
                  and _oi_q("2026-10-14", "C2705.DCE") == [1600.0], f"{got}"))
    settle_oi_daily(con, [_oi("2026-10-13", "C2701.DCE", 700.0),
                          _oi("2026-10-13", "C2705.DCE", 800.0)], trading_day="20261013")
    got2 = con.execute("select trading_day, symbol, open_interest from fut_oi_daily"
                       " order by 1, 2").fetchall()
    cases.append(("fut_oi_daily 同日重跑 = 覆盖当日，且**不动**别的日期（幂等、不串日）",
                  len(got2) == 4
                  and [float(r[2]) for r in got2 if str(r[0]) == "2026-10-13"] == [700.0, 800.0]
                  and [float(r[2]) for r in got2 if str(r[0]) == "2026-10-14"] == [900.0, 1600.0],
                  f"{got2}"))
    con.close()

    # ── 事实层（DEF-20261110-62）──────────────────────────────────────
    p = fact_path("kline", "20261013")
    cases.append(("fact_path 落点 = fut/kline/YYYY-MM/YYYY-MM-DD.parquet",
                  str(p).replace("\\", "/").endswith("fut/kline/2026-10/2026-10-13.parquet")
                  and str(fact_path("kline", "2026-10-13")) == str(p), str(p)))

    import tempfile as _tf
    _saved = globals().get("FACT_ROOT")
    _td = Path(_tf.mkdtemp(prefix="fut_fact_"))
    globals()["FACT_ROOT"] = _td
    try:
        import duckdb as _dd2
        con2 = _dd2.connect()
        ensure_schema(con2)
        # 🔴 自检要按**生产形态**跑：`--fact-backfill` 的 SQL 带 `fut.` 前缀（生产里 `fut` 是
        #    lake 的挂载 alias，`connect_db(read_only=True)` 不 `USE`），而自检是本地裸库
        #    （表在 main schema）⇒ 造同名的 `fut` schema 视图，否则 `fact_days` 直接
        #    `Catalog Error: schema "fut" does not exist`（2026-11-12 实测，批次3 漏测）。
        con2.execute("CREATE SCHEMA IF NOT EXISTS fut")
        for _t in TABLE.values():
            con2.execute(f"CREATE OR REPLACE VIEW fut.{_t} AS SELECT * FROM main.{_t}")
        con2.execute("INSERT INTO fut_kline VALUES ('C0.DCE','1d',"
                     "TIMESTAMP '2026-10-13 15:00:00', DATE '2026-10-13',"
                     "1,2,0.5,1.5,10,100,5,1.4,'sina')")
        _sql = f"SELECT * FROM {TABLE['kline']} WHERE trading_day = DATE '2026-10-13'"
        r1 = write_fact(con2, "kline", "20261013", _sql)
        r2 = write_fact(con2, "kline", "20261013", _sql)
        mp = _fact_meta_path(fact_path("kline", "20261013"))
        md = json.loads(mp.read_bytes().decode("utf-8"))
        cases.append(("事实层原子落盘 + 幂等（重写同一日两次行数不变、_meta 有 sha256）",
                      r1["rows"] == 1 and r2["rows"] == 1
                      and md["rows"] == 1 and len(md["sha256"]) == 64
                      and not (fact_path("kline", "20261013").parent
                               / "2026-10-13.parquet.tmp").exists(),
                      f"{r1} / {md}"))
        bf = backfill_fact(con2, datasets=("kline",))
        cases.append(("--fact-backfill 幂等（第二次全跳过）",
                      bf["kline"]["days"] == 1 and bf["kline"]["written"] == 0
                      and bf["kline"]["skipped"] == 1, f"{bf}"))
        con2.close()
    finally:
        globals()["FACT_ROOT"] = _saved
        import shutil as _sh
        _sh.rmtree(_td, ignore_errors=True)

    bad = [n for n, ok, _ in cases if not ok]
    for n, ok, det in cases:
        print(f"  {'✓' if ok else '✗'} {n}" + (f"   [{det}]" if (det and not ok) else ""), flush=True)
    print(f"自检：{'全部通过' if not bad else 'FAIL ' + str(bad)}（{len(cases)} 例）", flush=True)
    return 0 if not bad else 1


# ---------------------------------------------------------------- 主流程

def parse_args(argv: list[str]) -> dict:
    ap = argparse.ArgumentParser(prog=CMD, add_help=False)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--help", action="store_true")
    ap.add_argument("--refresh-contracts", action="store_true")
    ap.add_argument("--varieties", default="")
    ap.add_argument("--contracts", default="")
    ap.add_argument("--freqs", default="")
    ap.add_argument("--since", default="")
    ap.add_argument("--until", default="")
    ap.add_argument("--budget", type=float, default=BUDGET_S)
    ap.add_argument("--pause", type=float, default=PAUSE)
    ap.add_argument("--no-raw", action="store_true")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--heal-main", action="store_true")
    ap.add_argument("--no-fact", action="store_true")
    ap.add_argument("--fact-backfill", action="store_true")
    for a in argv:
        if a.startswith("--") and a not in _KNOWN_FLAGS:
            raise SystemExit(f"bad_args: 未知参数 {a}")
    return vars(ap.parse_args(argv))


def _csv(s: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in str(s or "").replace("，", ",").split(",") if x.strip())


def main(argv: list[str]) -> int:
    global JSON_MODE, VERIFY, DRY, PAUSE, RAW_ON, BUDGET_S
    try:
        args = parse_args(argv)
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        return 2
    if args["help"]:
        print(__doc__)
        return 0
    if args["self_test"]:
        return self_test()
    if args["heal_main"]:
        # 存量修复通道（FUT-20261014-01）：只连库跑一遍链接自愈，不取数、不落原始层。
        try:
            con = connect_db(read_only=False, create=True)
        except Exception as e:  # noqa: BLE001
            print(f"error: 挂库失败：{e}", file=sys.stderr)
            emit_json(False, code="db_open_failed", msg=str(e))
            return 1
        try:
            n = heal_main_links(con)
        finally:
            con.close()
        log(f"fut_main 链接自洽修复完成：改写 {n} 行")
        emit_json(True, {"healed_rows": n})
        return 0
    if args["fact_backfill"]:
        # 存量回填（**显式点名才跑**）：从业务层切片补事实层，幂等、可中断续跑。
        try:
            con = connect_db(read_only=True)
        except Exception as e:  # noqa: BLE001
            print(f"error: 挂库失败：{e}", file=sys.stderr)
            emit_json(False, code="db_open_failed", msg=str(e))
            return 1
        try:
            res = backfill_fact(con)
        finally:
            con.close()
        log("事实层回填：" + "；".join(
            f"{k} {v['days']} 天（写 {v['written']} / 跳过 {v['skipped']}，"
            f"{v['rows']:,} 行）" for k, v in res.items()))
        emit_json(True, {"backfill": res})
        return 0

    JSON_MODE, VERIFY, DRY = args["json"], not args["no_verify"], args["dry_run"]
    PAUSE, BUDGET_S = args["pause"], args["budget"]
    RAW_ON = (not args["no_raw"]) and (not DRY)      # dry-run 不落原始层（只探数、给计划）
    set_raw(RAW_ON)
    global FACT_ON
    FACT_ON = (not args["no_fact"]) and (not DRY)   # dry-run 不写事实层

    freqs = _csv(args["freqs"]) or DEFAULT_FREQS
    bad = [f for f in freqs if f not in FS.FREQS]
    if bad:
        print(f"bad_args: 未知周期 {bad}（可用 {list(FS.FREQS)}）", file=sys.stderr)
        return 2
    now = datetime.now()

    # ---- 交易日历（fail-closed：日历过期 ⇒ 拒绝跑，防"静默空转"）----
    try:
        cal_df = CAL.load_calendar()
    except Exception as e:  # noqa: BLE001
        log(f"rejected: 交易日历不可用：{e}")
        emit_json(False, code="calendar_too_old", msg=str(e))
        return 1
    cal = Calendar(CAL.open_days(cal_df))
    # 🔴 2026-12-20：原兜底 `cal.days[-1]` = **日历最后一天**（20271231，未来的占位日历）——
    #   周末/节假日**白天**跑（`trading_day(now)` 返回 None）⇒ today_td=2027-12-31 ⇒
    #   fut_main/fut_oi_daily 写 2027-12-31 快照（实测 12-20 10:01 那次还把 raw/fut/2027-12-31
    #   落了 116 份）。改成「**≤ 今天的最近开市日**」（cal.window）——不再造未来日。
    _w = cal.window(now.strftime("%Y%m%d"), 1)
    today_td = cal.trading_day(now) or (_w[-1] if _w else None)
    if not today_td:
        log("rejected: 交易日历为空")
        emit_json(False, code="calendar_empty")
        return 1
    log(f"当前交易日 = {today_td}（今天 {now:%Y-%m-%d %H:%M}）")

    con = None if DRY else connect_db(read_only=False, create=True)
    if con is not None:
        ensure_schema(con)
        ensure_catalog_wal(FR.LAKE_CATALOG)      # 建库即落 WAL（DuckLake 硬限制①）
    s = FS.session()

    out = {"trading_day": today_td, "freqs": list(freqs), "dry": DRY}
    try:
        # ---- ① 合约清单 + 保证金表 + 主力映射 ----
        disc = discover(con, s, now=now)
        marg = refresh_margin(con, s, now=now)
        out["margin"] = {"date": marg.get("date"), "source": marg.get("source"),
                         "stale": marg.get("stale", None)}
        mains = pick_main(disc["rows"], today_open=today_td)
        if con is not None:
            settle_main(con, mains)
            # 🔴 同一批 `rows`、同一个 `trading_day` ⇒ 质检 F6 才有"同日证据"（DEF-20261026-01）
            settle_oi_daily(con, disc["rows"], trading_day=today_td)
        vari = screen_varieties(disc["rows"], now=now, margin=marg)
        out["contracts"] = len(disc["rows"])
        out["varieties_total"] = len(vari)
        out["varieties_in_scope"] = sorted(v["variety"] for v in vari if v["in_scope"])
        watch = sorted(v["variety"] for v in vari
                       if (not v["in_scope"]) and str(v["reject_reason"]).startswith("watch"))
        out["varieties_watch"] = watch
        log(f"品种 {len(vari)} 个：主池 {len(out['varieties_in_scope'])} 个"
            f"（{','.join(out['varieties_in_scope'])}）；观察档 {len(watch)} 个（{','.join(watch)}）")
        if con is not None and vari:
            bulk_replace(con, "variety", "true", [], vari)

        # 落地范围与保证金来源**解耦**：名义 ≤ LAND_NOTIONAL_MAX 即落（数据面不被第三方页绑架）
        land_set = [v["variety"] for v in vari if FR.land_ok(v.get("notional"))]
        out["varieties_landed"] = len(land_set)
        sel_var = _csv(args["varieties"]) or tuple(land_set)
        if not sel_var:
            log("⚠️ 没有品种满足落地门槛 —— 检查合约清单/乘数反推")

        # ---- ② 排落地计划（**分层**，把请求数控制在日更可承受的规模）----
        #   连续合约 = 研究主力（全周期）；真实主力合约 = 执行口径（只对主池/观察档，全周期）；
        #   次主力 = 换月目的地（只要 1m/5m/1d，体量小）。
        main_of = {m["variety"]: m for m in mains}
        SECOND_FREQS = tuple(f for f in ("1m", "5m", "1d") if f in freqs)
        explicit = _csv(args["contracts"])
        plan: dict[str, tuple[str, ...]] = {}
        if explicit:
            for c in explicit:
                plan[c] = freqs
        else:
            core = set(out["varieties_in_scope"]) | set(watch)
            for v in sel_var:
                m = main_of.get(v)
                if not m:
                    continue
                exch = FR.exch_of(v) or m["main_symbol"].split(".")[-1]
                plan[f"{v}0.{exch}"] = freqs                        # 主力连续（新浪规则）
                if v in core:
                    plan[m["main_symbol"]] = freqs
                    if m.get("second_symbol") and SECOND_FREQS:
                        plan[m["second_symbol"]] = SECOND_FREQS
        out["plan"] = {k: list(v) for k, v in plan.items()}

        # ---- ③ K 线 ----
        if args["refresh_contracts"] and not explicit:
            plan = {}
        keep_days = None
        if not args["full"]:
            lo = args["since"].replace("-", "") if args["since"] else ""
            end = args["until"].replace("-", "") if args["until"] else today_td
            if lo and args["until"]:
                keep_days = [d for d in cal.days if lo <= d <= end]
            elif lo:
                keep_days = [d for d in cal.window(end, 400) if d >= lo]
            else:
                keep_days = cal.window(end, DEFAULT_WINDOW_DAYS)
            if not keep_days:
                log(f"rejected: 窗口为空（since={args['since'] or '-'} until={args['until'] or '-'}）")
                emit_json(False, code="empty_window")
                return 1
        out["window"] = (keep_days[0], keep_days[-1]) if keep_days else "full"
        out["symbols"] = list(plan)
        log(f"待落地 {len(plan)} 个 symbol（共 {sum(len(v) for v in plan.values())} 个 周期请求）；"
            f"窗口={out['window']}")

        kstat: dict[str, dict] = {}
        days_written: set[str] = set()
        for i, (sym, sfreq) in enumerate(plan.items(), 1):
            if time.time() - _t0 > BUDGET_S:
                log(f"⏹ 预算 {BUDGET_S:.0f}s 用尽，剩余 {len(plan) - i + 1} 个 symbol 留给下一轮")
                out["budget_exhausted"] = True
                break
            if con is None:
                kstat[sym] = {"dry": True}
                continue
            sina_code = FS.to_sina(sym)
            st = land_symbol(con, s, sym, sina_code, sfreq, cal,
                             keep_days=keep_days, now=now, days_sink=days_written)
            kstat[sym] = st
            tot = sum(v.get("rows", 0) for v in st.values())
            log(f"  [{i}/{len(plan)}] {sym:16s} 行={tot} "
                + " ".join(f"{k}:{v.get('rows', 0)}" for k, v in st.items()))
            time.sleep(PAUSE)
        out["kline"] = kstat

        # ---- ④ 事实层（DEF-20261110-62）：本轮落库的每一天 + 三张按日快照 ----
        if con is not None and FACT_ON:
            fact: dict[str, int] = {}
            for d in sorted(days_written):
                _iso = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
                r = write_fact(con, "kline", d,
                               f"SELECT * FROM {TABLE['kline']} "
                               f"WHERE trading_day = DATE '{_iso}'")
                fact["kline"] = fact.get("kline", 0) + int(r.get("rows") or 0)
            for ds in ("main", "oi_daily"):
                _iso = f"{today_td[:4]}-{today_td[4:6]}-{today_td[6:8]}"
                r = write_fact(con, ds, today_td,
                               f"SELECT * FROM {TABLE[ds]} "
                               f"WHERE trading_day = DATE '{_iso}'")
                fact[ds] = int(r.get("rows") or 0)
            # 快照类（fut_contract / fut_variety 无 trading_day 列）：按当日快照落，不参与逐日对账
            for ds in ("contract", "variety"):
                r = write_fact(con, ds, today_td, f"SELECT * FROM {TABLE[ds]}")
                fact[ds] = int(r.get("rows") or 0)
            out["fact"] = {"days": len(days_written), "rows": fact}
            log(f"事实层：{len(days_written)} 个交易日 + 当日快照 "
                f"({', '.join(f'{k}:{v}' for k, v in fact.items())})")
    finally:
        if con is not None:
            con.close()

    ok = not out.get("budget_exhausted")
    emit_json(ok, out if ok else None,
              code="budget_exhausted" if not ok else "",
              msg="预算用尽，未跑完（幂等，下次续跑）" if not ok else "")
    if not DRY and RAW_ON:
        r = raw_state()
        log(f"原始层：{r}")
        notify_backup()
    log(f"完成，耗时 {time.time() - _t0:.1f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
