# -*- coding: utf-8 -*-
r"""
T4i · 落地_指数日线腾讯(免费源)
================================
指数库日线链路:腾讯 fqkline(免费 HTTP)→ D:/A-data/fact/index_day\<年>.parquet
+ ducklake_idx(catalog + parquet;2026-09-29 由 index.duckdb 迁入的 DuckLake 库:
idx_day / index_universe / import_log)。独立库,不触碰业务层。

实测依据(工作区\指数数据库_20260925\_打样报告.md,口径已冻结):
- 网关 https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get(⚠️ 必须 trust_env=False)
- param=<代码>,day,<start>,<end>,<count>,bfq;单次上限 2000 根;date 带横线
- 行序 [date, open, close, high, low, vol手](O/C/H/L;24 排列穷举 183/183 唯一全命中)
- vol 单位=手(×100=股,新浪 volume 互证);无 amount(置 NULL,不估算)
- 指数无复权概念;源第三位小数有毛刺(官方两位)→ 对账容差 0.01
- 已知源瑕疵:≈0.15% H/L 互串(2015 年前),原样入库不修正,质检门对近 2 年零容忍

用法:
    python 指数日线腾讯.py --dry-run           # 预览缺失交易日
    python 指数日线腾讯.py                     # 日更:import_log 缺日自动补(幂等)
    python 指数日线腾讯.py --日期 20260925     # 强制重跑指定交易日(逗号分隔)
    python 指数日线腾讯.py --回补 [--force]    # 全历史回补(建库用;库非空需 --force 清空重建)
    python 指数日线腾讯.py --验证 sh000001     # 重拉近 250 根与库内逐值比对
    python 指数日线腾讯.py --json ...          # 机器接口:末尾输出 JSON 摘要
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import os
import sys
import time
import json
import argparse
from datetime import datetime, date, timedelta

import pandas as pd
import requests

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

from pathlib import Path
ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))     # scripts\v2
sys.path.insert(0, str(Path(__file__).resolve().parent))            # 同目录（`_写后核对`）
from lakedb import LAKES, lake_attach, notify_backup                              # noqa: E402
from _写后核对 import (WriteVerifyError, commit_verified, parquet_replace_verified,   # noqa: E402
                       replace_verified, write_verified)
from 交易日历 import load_calendar_or_exit               # noqa: E402
try:                                                     # 原始层（P0-1，2026-10-18）
    from 原始层 import write as _RAW_WRITE, DOMAINS as _RAW_DOMAINS
    _RAW_OK = "index" in _RAW_DOMAINS            # 域没登记 ⇒ 不落（防"以为落了、其实抛错被吞"）
except Exception:                                        # noqa: BLE001
    _RAW_WRITE, _RAW_OK = None, False

OUT_DIR = FACT_ROOT / "index_day"
META_DIR = ROOT / "元数据"
# 2026-09-29 DuckLake 化：权威库 = ducklake_idx\（catalog.db + data/ parquet）；
# 旧 index.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可切回），不删除。
LAKE_DIR = LAKES["idx"].catalog.parent
DB_PATH = LAKES["idx"].legacy          # 迁移前的单体库路径（仅留档/回滚）


def connect_db(read_only: bool = False, create: bool = False):
    """指数库连接：写方自动 USE idx（无前缀 DDL 落 ducklake_idx），读方 READ_ONLY。"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    lake_attach(con, "idx", ro=read_only, create=create)
    return con
GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get"
PAUSE = 0.3                      # 礼貌间隔(秒/请求)
TOL = 0.01                       # 对账容差(腾讯两位 vs 三位小数口径差)

# 冻结清单(打样报告 19/19 可用):腾讯代码, ts_code, 名称
#
# 🔴 **000910~000919 的名称曾被整体写错（2026-10-13 修，缺陷单 DEF-IDX-NAME-20261013）**：
#    原表写的是「300能源/300材料/300工业/300可选/300消费/300医药/300金融/300信息/300电信/300公用」
#    —— 那是**另一套**行业指数（中证 300 行业系列）的名称，被错配到**沪深300行业指数**
#    （000910~000919）的代码上。后果：数值全对、**名字全错**，
#    按名字读行情会得到自相矛盾的结论（实测 2026-10-12「库内 300金融(000916) −4.18%」
#    而同日银行Ⅱ 中位 +1.67% —— 因为 000916 实为 **300通信**）。
#    ✅ 真名来源：东方财富 push2 `f58`（生产同款通道，19 只逐只核对），
#       并用 `f60`（昨收）与库内 2026-10-12 收盘**逐只对拍（19/19 差 0.0）**确认是同一个指数。
#    ⚠️ 判据盲区（为什么会静默这么久）：`t7_指数.py` 当时只核「只数一致」，**没有名称判据** ⇒ 一直绿。
#       本次已补（见 `t7_指数.py` 的名称对照判据）。
INDEXES = [
    ("sh000001", "000001.SH", "上证指数"),
    ("sz399001", "399001.SZ", "深证成指"),
    ("sz399006", "399006.SZ", "创业板指"),
    ("sh000016", "000016.SH", "上证50"),
    ("sh000688", "000688.SH", "科创50"),
    ("sh000300", "000300.SH", "沪深300"),
    ("sh000905", "000905.SH", "中证500"),
    ("sh000852", "000852.SH", "中证1000"),
    ("sz399102", "399102.SZ", "创业板综"),
    ("sh000910", "000910.SH", "300工业"),
    ("sh000911", "000911.SH", "300可选"),
    ("sh000912", "000912.SH", "300消费"),
    ("sh000913", "000913.SH", "300医药"),
    ("sh000914", "000914.SH", "300金融"),
    ("sh000915", "000915.SH", "300信息"),
    ("sh000916", "000916.SH", "300通信"),
    ("sh000917", "000917.SH", "300公用"),
    ("sh000918", "000918.SH", "300成长"),
    ("sh000919", "000919.SH", "300价值"),
]
COLS = ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"]

#: 腾讯 key → ts_code（原始层 ident 用 ts_code 命名 ⇒ 判据 `ident_lag` 能逐只对账）
_TS_BY_KEY = {tx: ts for tx, ts, _ in INDEXES}

#: `--验证` 取库内最近 250 根用的 SQL（**必须带 `idx.` 前缀**）。
#: ⚠️ 只读挂载（`lake_attach(..., ro=True)`）**不 USE 该库** —— lakedb 只对写方默认 USE，
#: 故读路径里裸表名会直接报错（2026-10-03 review F-IDX-04 连带修）。实测只读态：
#: `FROM idx_day` → CatalogException: Table with name idx_day does not exist；
#: `FROM idx.idx_day` → 97,171 行。
VERIFY_TAIL_SQL = ("SELECT trade_date, open, high, low, close, vol FROM idx.idx_day "
                   "WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 250")

_next = [0.0]
JSON_MODE = False
_json_events = []


def throttle():
    now = time.monotonic()
    t = max(now, _next[0])
    _next[0] = t + PAUSE
    if t > now:
        time.sleep(t - now)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("指数日线腾讯")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def jemit(event):
    if JSON_MODE:
        _json_events.append(event)


_session = None


def session():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.trust_env = False      # 绕开 Windows 系统代理(关键)
        _session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
    return _session


def renew():
    global _session
    try:
        _session.close()
    except Exception:
        pass
    _session = None


def _raw_land(key, start, end, count, content):
    """把腾讯日线响应的**源原样字节**落进原始层（域 `index`）。

    🔴 为什么必须（2026-10-18，P0-1）：`fact/index_day` 是 `ducklake_idx` 的**唯一上游**，
       它此前不落原始层 ⇒ **事实层自身不可重建**（J3 验收缺口，见
       `工作区\三层架构迁移_20261017\实施报告_20261017.md` §5.17）。
    口径 = **窗口制源**（与 `fut` 同语义）：一个响应覆盖多日，逐覆盖日复制会把同一份
       字节写几百份 ⇒ 目录日取「响应里**最新**的交易日」（与规则 `idx.day` 的
       `trade_date` 对齐），ident = `<ts_code>.day.<start>_<end>_<count>`。
    fail-open：写失败只告警、不拖垮取数（原始层不许成为生产链路单点）；
       缺口由门禁「原始层质检」（规则 `idx.day`）与 03:30 补拉任务发现。
    """
    if not _RAW_OK or not content:
        return
    ts = _TS_BY_KEY.get(key, key)
    day = datetime.now().strftime("%Y-%m-%d")
    try:
        node = (json.loads(content).get("data", {}) or {}).get(key, {}) or {}
        bars = node.get("day") or []
        if bars:
            day = max(str(b[0]) for b in bars)      # 源就是 "YYYY-MM-DD"
    except Exception:                                # noqa: BLE001  非 JSON 响应：仍落，日期退请求日
        pass
    try:
        _RAW_WRITE("index", day, f"{ts}.day.{start}_{end}_{count}", content,
                   url=GW, params={"param": f"{key},day,{start},{end},{count},bfq"},
                   note="腾讯 fqkline day 窗口响应（目录日=响应最新交易日）")
    except Exception as e:                           # noqa: BLE001
        log(f"  ⚠️ 原始层写失败 {ts}@{day}：{type(e).__name__}: {e}（已继续取数）")


def fetch_day(key, start, end, count=2000):
    """腾讯日线窗口:[start,end] 内最近 min(count,窗口根数) 根,升序返回。
    空返回与异常均重试并换新连接(网关节点粘性);返回 [] / None(最终失败)"""
    for attempt in range(4):
        if attempt:
            renew()
        try:
            throttle()
            r = session().get(GW, params={
                "param": f"{key},day,{start},{end},{count},bfq"}, timeout=20)
            _raw_land(key, start, end, count, r.content)      # 原始层（P0-1）
            node = r.json().get("data", {}).get(key, {})
            bars = node.get("day") or []
            if bars:
                return bars
            if attempt == 3:
                return []
            time.sleep(0.5 * (attempt + 1))
        except Exception as e:
            if attempt == 3:
                log(f"  {key} 拉取失败: {str(e)[:100]}")
                return None
            time.sleep(2 * (attempt + 1))
    return None


def backfill(key):
    """双游标回溯全历史:返回 (升序原始行, 翻页数)"""
    seen, end, pages = {}, "2030-01-01", 0
    while pages < 30:
        bars = fetch_day(key, "1990-01-01", end, 2000)
        pages += 1
        if bars is None:
            return None, pages
        if not bars:
            break
        for b in bars:
            seen[b[0]] = b
        if len(bars) < 2000:
            break
        first = bars[0][0].replace("-", "")
        end = (datetime.strptime(first, "%Y%m%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    return [seen[k] for k in sorted(seen)], pages


def to_rows(ts_code, bars):
    """原始行 → 库行:(ts_code, date, O, H, L, C, vol股, None)
    腾讯序 [date, O, C, H, L, vol手] → 取 [1],[3],[4],[2];vol ×100 存股"""
    out = []
    for b in bars:
        d = b[0].replace("-", "")
        out.append((ts_code,
                    date(int(d[:4]), int(d[4:6]), int(d[6:8])),
                    float(b[1]), float(b[3]), float(b[4]), float(b[2]),
                    int(round(float(b[5]) * 100)), None))
    return out


def sanity_bad(rows):
    """O/C/H/L 解析一致性:返回违例行数(源毛刺,记录不阻断)"""
    n = 0
    for _, _, o, h, l, c, _, _ in rows:
        if not (h >= max(o, c) - TOL and l <= min(o, c) + TOL and h >= l - TOL):
            n += 1
    return n


def trade_days():
    """交易日历(is_open==1);15:30 前不含当日"""
    cal = load_calendar_or_exit(cmd="指数日线腾讯", log=log)   # fail-closed：日历过期即 rejected
    days = sorted(set(cal[cal["is_open"] == 1]["cal_date"].tolist()))
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        return [d for d in days if d < today]
    return [d for d in days if d <= today]


def write_year(rows):
    """按年落事实层年文件(读旧合并 → tmp → os.replace 原子换名)"""
    if not rows:
        return
    by_year = {}
    for r in rows:
        by_year.setdefault(r[1].year, []).append(r)
    for y, part in sorted(by_year.items()):
        out = OUT_DIR / f"{y}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        df = pd.DataFrame(part, columns=COLS)
        if out.exists():
            old = pd.read_parquet(out)
            old["trade_date"] = pd.to_datetime(old["trade_date"]).dt.date
            # 🔴 `keep="last"`：新值覆盖旧值（2026-10-02 审查 A3，同另两处）
            df = pd.concat([old, df], ignore_index=True).drop_duplicates(
                subset=["ts_code", "trade_date"], keep="last")
        df.sort_values(["ts_code", "trade_date"]).to_parquet(
            str(out) + ".tmp", index=False, compression="snappy")
        os.replace(str(out) + ".tmp", out)
        # 🔴 写后读回（DEF-20261110-92 E-022）：`os.replace` 成功 ≠ parquet 里真有这么多行。
        #    期望口径 = 上面 merge 后的 `len(df)`（旧年文件 ∪ 本次，按 ts_code+trade_date 去重
        #    keep=last）；只读 footer（`num_rows`），不把年文件读进内存。不符即抛 ⇒ rc≠0。
        n_back = parquet_replace_verified(
            out, expect=len(df), columns=COLS, label=f"指数日线事实层 {out.name}")
        log(f"  事实层 {out.name}: 写后读回 {n_back:,} 行（= 期望）")


def ensure_db(con):
    con.execute("""CREATE TABLE IF NOT EXISTS idx_day(
        ts_code VARCHAR, trade_date DATE, open DOUBLE, high DOUBLE,
        low DOUBLE, close DOUBLE, vol BIGINT, amount DOUBLE)""")
    con.execute("""CREATE TABLE IF NOT EXISTS index_universe(
        ts_code VARCHAR, tx_code VARCHAR, name VARCHAR, market VARCHAR,
        first_date DATE, last_date DATE, rows BIGINT, source VARCHAR)""")
    con.execute("""CREATE TABLE IF NOT EXISTS import_log(
        freq VARCHAR, trade_date DATE, rows BIGINT, imported_at TIMESTAMP)""")
    # 视图挂事实层目录(目录扫描不认 .tmp 半成品,绕开 glob 陷阱);
    # 目录尚不存在(未回补)时跳过,下次运行 ensure_db 自愈补建
    try:
        con.execute(f"""CREATE VIEW IF NOT EXISTS raw_index_day AS
            SELECT * FROM read_parquet('{OUT_DIR.as_posix()}')""")
    except Exception:
        pass
    con.execute("""CREATE VIEW IF NOT EXISTS week_idx AS
        SELECT ts_code, date_trunc('week', trade_date)::DATE AS week_start,
               first(open ORDER BY trade_date) AS open, max(high) AS high,
               min(low) AS low, last(close ORDER BY trade_date) AS close,
               sum(vol) AS vol, sum(amount) AS amount
        FROM idx_day GROUP BY ts_code, week_start""")


def refresh_universe(con):
    con.execute("DELETE FROM index_universe")
    vals = ", ".join(f"('{tx}','{ts}','{nm}','{ts[-2:]}')"
                     for tx, ts, nm in INDEXES)
    con.execute(f"""INSERT INTO index_universe
        SELECT i.ts, i.tx, i.nm, i.mkt, MIN(d.trade_date), MAX(d.trade_date),
               COUNT(*), 'tencent'
        FROM (VALUES {vals}
              ) AS i(tx, ts, nm, mkt)
        LEFT JOIN idx_day d ON d.ts_code = i.ts
        GROUP BY i.tx, i.ts, i.nm, i.mkt""")


def _idx_day_arrow(rows):
    r"""`rows`（按 `idx_day` 建表列序的位置元组）→ Arrow 表（注册给 `INSERT … SELECT`）。

    单独抽出来是为了**可验证性**：`load_days` 既要用它注册临时表，也要用它的行数当
    "应当写进库的期望"（`replace_verified(expect=…)`）；两者必须是同一个来源，
    否则"期望"又会退化成入参自证（正是 DEF-20261110-92 的病根）。
    """
    import pyarrow as pa                                        # noqa: PLC0415
    return pa.table({
        "ts_code": pa.array([r[0] for r in rows], pa.string()),
        "trade_date": pa.array([r[1] for r in rows], pa.date32()),
        "open": pa.array([r[2] for r in rows], pa.float64()),
        "high": pa.array([r[3] for r in rows], pa.float64()),
        "low": pa.array([r[4] for r in rows], pa.float64()),
        "close": pa.array([r[5] for r in rows], pa.float64()),
        "vol": pa.array([r[6] for r in rows], pa.int64()),
        "amount": pa.array([r[7] for r in rows], pa.float64()),
    })


def _insert_idx_day(con, rows) -> None:
    r"""把 `rows` 批量写进 `idx_day`（**不用 `executemany`**）。

    🔴 为什么（全项目纪律，见 `.agents\docs\已知陷阱.md` 与 `加密日更.py` 头注）：
    DuckLake 上 `executemany` 实测 **4320 行 157 秒**（≈36ms/行）且出现过"跑完自报成功、
    `count(*)` = 0"的**静默不落库**；批量 `INSERT … SELECT` 同量 **0.04 秒**（≈4000 倍）。
    本脚本 2026-10-22 前一直用 `executemany`（已知陷阱里登记的"遗留待修"），现改为
    **注册 Arrow 表 + `INSERT … SELECT`** —— 与 `东财落地.py` / `加密日更.py` 同一写法。

    ⚠️ 列序口径不变：`rows` 是按 `idx_day` 建表列序的位置元组
    （`ts_code, trade_date, open, high, low, close, vol, amount`）；本函数按同一列序构造
    Arrow 表后 `SELECT *`，与原来的 `VALUES (?,?,?,?,?,?,?,?)` 逐位等价。
    ⚠️ 必须在调用方的**事务内**使用（本函数不自开事务）；异常向上抛，由调用方 ROLLBACK。
    """
    if not rows:
        return
    con.register("_idx_day_batch", _idx_day_arrow(rows))
    try:
        con.execute("INSERT INTO idx_day SELECT * FROM _idx_day_batch")
    finally:
        con.unregister("_idx_day_batch")


def load_days(con, days, rows_by_date, force=False):
    """入库 + import_log 记账(同事务,断电零残账);返回 (落库日数, sanity违例行)

    🔴 写后读回（DEF-20261110-92 E-027）：
      · `idx_day` 走 `replace_verified`（DELETE 后读回必须 0、INSERT 后读回必须
        = **本次取数行数 `len(rows)`**）——`force` 且 `rows=[]` 时 `expect=0`，
        正好覆盖"清空某日"这条路；旧写法先 DELETE 再按 `len(rows)` 记账，**从不读回**。
        ⚠️ `expect` 取 `len(rows)` 而**不是** Arrow 表的 `num_rows`：两者刻意不同源，
        这样"构表时静默丢行"（`_idx_day_arrow` 少映射一行）也会被判红。
      · `import_log.rows` 一律写**回读值**（不是入参 `len(rows)`）：账本是下游判"缺哪一天/
        这天几行"的唯一依据，入参自证等于没核。
    """
    bad = 0
    n_days = 0
    now = datetime.now()
    for d in days:
        rows = rows_by_date.get(d, [])
        if not rows and not force:
            continue
        bad += sanity_bad(rows)
        dd = date(int(d[:4]), int(d[4:6]), int(d[6:]))
        tbl = _idx_day_arrow(rows) if rows else None
        n_expect = len(rows)
        con.execute("BEGIN TRANSACTION")
        try:
            if rows:
                con.register("_idx_day_batch", tbl)
            try:
                n_back = replace_verified(
                    con, "idx_day", where="trade_date = ?", where_params=[dd],
                    insert_sql="INSERT INTO idx_day SELECT * FROM _idx_day_batch" if rows else None,
                    expect=n_expect, label=f"指数日线 idx_day {d}")
            finally:
                if rows:
                    con.unregister("_idx_day_batch")
            con.execute("DELETE FROM import_log WHERE freq='day' AND trade_date = ?", [dd])
            write_verified(con, "INSERT INTO import_log VALUES ('day', ?, ?, ?)",
                           table="import_log", where="freq='day' AND trade_date = ?",
                           where_params=[dd], expect=1, params=[dd, n_back, now],
                           label=f"指数日线 import_log {d}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        n_days += 1
    return n_days, bad


def missing_from_log(con):
    """日更缺日 = 交易日历 ∩ (import_log.max(freq='day'), today]
    交易日历仅 2009 起;若库里已有更早数据(回补过),缺口以 import_log 为准"""
    row = con.execute(
        "SELECT MAX(trade_date) FROM import_log WHERE freq='day'").fetchone()
    days = trade_days()
    if row[0] is None:
        return days, None
    last = row[0].strftime("%Y%m%d")
    return [d for d in days if d > last], last


def pull_window(keys, start_day, end_day, count):
    """按清单窗口拉取 → {YYYYMMDD: [(行)…]};返回 (rows_by_date, fails)"""
    rows_by_date, fails = {}, []
    for tx, ts, _ in keys:
        bars = fetch_day(tx, start_day, end_day, count)
        if bars is None:
            fails.append(tx)
            continue
        if not bars:
            log(f"  {tx} 窗口空返回(网关),跳过")
            fails.append(tx)
            continue
        for r in to_rows(ts, bars):
            d = r[1].strftime("%Y%m%d")
            rows_by_date.setdefault(d, []).append(r)
    return rows_by_date, fails


def write_and_load(con, days, rows_by_date, force=False):
    """事实层落盘 → 业务库入库;返回 (落盘日, 落库日, 违例行)"""
    all_rows = [r for d in days for r in rows_by_date.get(d, [])]
    write_year(all_rows)
    n_file = sum(1 for d in days if rows_by_date.get(d))
    n_db, bad = load_days(con, days, rows_by_date, force)
    return n_file, n_db, bad


def run_backfill(args):
    con = connect_db(create=True)
    ensure_db(con)
    n = con.execute("SELECT COUNT(*) FROM idx_day").fetchone()[0]
    if n and not args.force:
        con.close()
        log(f"idx_day 已有 {n:,} 行;重建请加 --force(清空 idx_day/import_log 后重拉)")
        return 1
    if args.force:
        con.execute("DELETE FROM idx_day")
        con.execute("DELETE FROM import_log WHERE freq='day'")
    log(f"全历史回补 {len(INDEXES)} 只(单次 2000 根,双游标翻页,节流 {PAUSE}s)")
    t0 = time.time()
    all_rows, stat = [], []
    for i, (tx, ts, nm) in enumerate(INDEXES, 1):
        bars, pages = backfill(tx)
        if bars is None:
            log(f"  [{i}/{len(INDEXES)}] {tx} {nm} 拉取失败,中止(可重跑,幂等)")
            con.close()
            return 1
        rows = to_rows(ts, bars)
        bad = sanity_bad(rows)
        stat.append((ts, nm, len(rows), rows[0][1], rows[-1][1], bad))
        all_rows.extend(rows)
        log(f"  [{i}/{len(INDEXES)}] {nm}({ts}) {len(rows):,} 根 "
            f"{rows[0][1]} ~ {rows[-1][1]},违例 {bad}")
    log("落事实层年文件…")
    write_year(all_rows)
    log("入库 idx_day(单事务)+ import_log 按日记账…")
    rows_by_date = {}
    for r in all_rows:
        rows_by_date.setdefault(r[1].strftime("%Y%m%d"), []).append(r)
    days = sorted(rows_by_date)
    con.execute("BEGIN TRANSACTION")
    try:
        _insert_idx_day(con, all_rows)
        # 🔴 写后读回（DEF-20261110-92 E-027）：回补是"一次批写 + 一年账本"，
        #    最怕批量 INSERT 静默少写而账本照记。`expect` = 内存里准备写的总行数
        #    （进入本段时 idx_day 必为空：上面已挡掉"库非空且没 --force"）。
        n_db = commit_verified(con, "idx_day", expect=len(all_rows),
                               label="指数日线回补 idx_day")
        now = datetime.now()
        # 账本 rows 一律取**回读值**（`SELECT count(*) … GROUP BY trade_date`），不用入参
        _want = {r[0]: int(r[1]) for r in con.execute(
            "SELECT trade_date, count(*) FROM idx_day GROUP BY trade_date").fetchall()}
        _log_rows = [((dd := date(int(d[:4]), int(d[4:6]), int(d[6:]))), _want[dd], now)
                     for d in days]
        if _log_rows:
            import pyarrow as _pa
            con.register("_idx_log_batch", _pa.table({
                "freq": _pa.array(["day"] * len(_log_rows), _pa.string()),
                "trade_date": _pa.array([r[0] for r in _log_rows], _pa.date32()),
                "rows": _pa.array([r[1] for r in _log_rows], _pa.int64()),
                "imported_at": _pa.array([r[2] for r in _log_rows], _pa.timestamp("us")),
            }))
            try:
                con.execute("INSERT INTO import_log SELECT freq, trade_date, rows, imported_at "
                            "FROM _idx_log_batch")
            finally:
                con.unregister("_idx_log_batch")
        # 账本 ↔ 数据逐日对账（提交前）：`import_log.rows` 必须**逐个交易日**等于
        # `idx_day` 里真实行数。这是"账本会不会骗人"的唯一判据 —— 少写一行这里就红。
        _got = {r[0]: int(r[1]) for r in con.execute(
            "SELECT trade_date, rows FROM import_log WHERE freq='day'").fetchall()}
        _diff = {k: (_got.get(k), _want.get(k))
                 for k in set(_got) | set(_want) if _got.get(k) != _want.get(k)}
        if _diff:
            raise WriteVerifyError(
                "指数日线回补 import_log 写后核对不符（账本 rows ≠ idx_day 真实行数）："
                f"{len(_diff)} 日不一致，前 3 例 {list(_diff.items())[:3]}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    refresh_universe(con)
    total_bad = sum(s[5] for s in stat)
    log(f"回补完成:{len(stat)} 只 / {n_db:,} 行（写后读回）/ {len(days):,} 个交易日 / "
        f"sanity 违例 {total_bad}(2015 前源毛刺)/ 耗时 {time.time()-t0:.0f}s")
    jemit({"event": "backfill", "indexes": len(stat), "rows": len(all_rows),
           "days": len(days), "sanity_bad": total_bad,
           "stat": [{"ts_code": s[0], "name": s[1], "rows": s[2],
                     "first": str(s[3]), "last": str(s[4]), "bad": s[5]}
                    for s in stat]})
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return 0


def run_daily(args):
    con = connect_db()
    ensure_db(con)
    if con.execute("SELECT COUNT(*) FROM idx_day").fetchone()[0] == 0 and not args.日期:
        con.close()
        log(f"指数库为空({LAKE_DIR}):先执行 --回补 建库")
        return 1
    days, last = missing_from_log(con)
    if args.日期:
        for d in args.日期.split(","):
            d = d.strip().replace("-", "")
            if d and d not in days:
                days.append(d)
        days.sort()
    if last is None and not args.日期:
        con.close()
        log(f"指数库为空({LAKE_DIR}):先执行 --回补 建库")
        return 1
    if not days:
        log(f"无缺失交易日 ✓(已至 {last})")
        jemit({"event": "daily", "days": 0, "note": f"已至 {last}"})
        con.close()
        return 0
    if args.dry_run:
        log(f"缺失 {len(days)} 个交易日: {days}")
        con.close()
        return 0
    log(f"缺失 {len(days)} 个交易日({days[0]} ~ {days[-1]}),窗口拉取 {len(INDEXES)} 只")
    t0 = time.time()
    start, end = days[0], days[-1]
    start_s = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    end_s = f"{end[:4]}-{end[4:6]}-{end[6:]}"
    rows_by_date, fails = pull_window(INDEXES, start_s, end_s, len(days) + 5)
    n_file, n_db, bad = write_and_load(con, days, rows_by_date, force=bool(args.日期))
    # 日更路径同样刷新 index_universe(2026-09-28 修复:原先仅 --日期 路径刷新,
    # 导致日更后 universe.last_date 滞后,T7 一致性检查 FAIL)
    refresh_universe(con)
    log(f"日更完成:事实层 {n_file} 日 / 入库 {n_db} 日 / sanity 违例 {bad} / "
        f"失败 {len(fails)} 只 / 耗时 {time.time()-t0:.0f}s")
    if fails:
        log(f"  失败: {fails}(下次运行按缺日集合自愈)")
    jemit({"event": "daily", "days": n_db, "sanity_bad": bad, "fails": fails,
           "range": [start, end]})
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return 1 if fails else 0


def run_verify(key):
    tx, ts, nm = next(((tx, ts, nm) for tx, ts, nm in INDEXES
                       if key in (tx, ts)), (None, None, None))
    if tx is None:
        log(f"{key} 不在冻结清单内")
        return 2
    con = connect_db(read_only=True)
    old = con.execute(VERIFY_TAIL_SQL, [ts]).fetchall()      # 带 idx. 前缀，见常量处注释
    con.close()
    if not old:
        log(f"{nm}: 库内无数据,先 --回补")
        return 1
    bars = fetch_day(tx, "1990-01-01", "2030-01-01", 250)
    if not bars:
        log("腾讯拉取为空,无法验证")
        return 1
    new = {b[0].replace("-", ""): (float(b[1]), float(b[3]), float(b[4]),
                                   float(b[2]), int(round(float(b[5]) * 100)))
           for b in bars}
    hit = v_hit = 0
    miss = []
    for d, o, h, l, c, v in old:
        k = d.strftime("%Y%m%d")
        if k not in new:
            continue
        no, nh, nl, nc, nv = new[k]
        if abs(o - no) <= TOL and abs(h - nh) <= TOL \
           and abs(l - nl) <= TOL and abs(c - nc) <= TOL:
            hit += 1
        else:
            miss.append(k)
        if v == nv:
            v_hit += 1
    n = len(old)
    ok = hit == n and v_hit == n
    log(f"验证 {nm}({ts}): 最近 {n} 根,OHLC 一致 {hit}/{n},vol 一致 {v_hit}/{n}"
        + (" ✓" if ok else f" ⚠️ 不一致样例 {miss[:5]}"))
    jemit({"event": "verify", "ts_code": ts, "n": n, "ohlc_hit": hit,
           "vol_hit": v_hit, "ok": ok})
    return 0 if ok else 1


def emit_envelope(rc: int) -> None:
    r"""`--json` 机器接口：stdout **末行**输出 envelope（schema=1，契约见 CLI接口规范 §1/§2）。

    🔴 2026-10-03 review F-IDX-04 修：原先 `JSON_MODE = args.json` 写在 `main()` 里
    **没有 `global`** ⇒ 模块级恒 False、`jemit()` 收的事件全丢、且全文件**没有一处
    `json.dumps`** ⇒ `--json` 是死开关、机器接口零输出（开关 / 收集 / 输出三段各断一处）。
    实测：`--json --dry-run` 的 stdout 末行是 `[HH:MM:SS] 无缺失交易日 ✓(已至 …)`，
    解析不出任何 JSON。
    """
    if not JSON_MODE:
        return
    env = {"schema": 1, "ok": rc == 0, "command": "指数日线腾讯",
           "data": {"rc": rc, "events": _json_events}}
    print(json.dumps(env, default=str), flush=True)


def main():
    global JSON_MODE      # 🔴 必须 global（见 emit_envelope）：漏了它模块级恒 False
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    # 🔴 中文旗标是**冻结契约**（`CLI词表.LEGACY_CJK`），英文别名是**纯加法**（`CLI词表.ALIASES`：
    #    `--日期` ⇒ `--date`、`--验证` ⇒ `--verify`）。本脚本 argparse 直连、不走 `_cli.guard_argv`
    #    ⇒ 归一能力到不了这里，别名得自己加。`dest` 显式写死 = 下游 `args.日期` / `args.验证` 不变。
    ap.add_argument("--日期", "--date", dest="日期", type=str, default="",
                    help="强制重跑指定交易日(逗号分隔)")
    ap.add_argument("--回补", action="store_true", help="全历史回补(建库)")
    ap.add_argument("--force", action="store_true", help="回补时清空重建")
    ap.add_argument("--验证", "--verify", dest="验证", type=str, default="",
                    help="重拉近 250 根与库内比对")
    ap.add_argument("--json", action="store_true", help="机器接口:末尾输出 JSON")
    args = ap.parse_args()
    # 必须在各 run_* 之前赋值：jemit() 在事件发生时就按 JSON_MODE 决定收不收
    JSON_MODE = args.json

    if args.验证:
        rc = run_verify(args.验证.strip().lower())
    elif args.回补:
        rc = run_backfill(args)
    else:
        rc = run_daily(args)
    emit_envelope(rc)
    sys.exit(rc)


if __name__ == "__main__":
    _LOG.run(main)