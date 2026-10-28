# -*- coding: utf-8 -*-
r"""Binance **静态数据站**通道（`data.binance.vision`）—— K 线历史回补，**不占 API weight**。

为什么要有这个通道（2026-10-20 实战，证据在 `工作区\加密历史回补_20261019\`）
==========================================================================
Binance REST `/fapi/v1/klines` 的 `limit=1500` 每次 **weight=10**，上限 **2400 weight/min**
⇒ 只够约 **4 req/s**；实测 **4 路并行（10 req/s = 6000 weight/min）即 HTTP 418 封 IP**，
8 路 60~150 秒必封（原文 `code=-1003 "Way too many requests; IP(...) banned until ..."`）。
按 1 路安全速率算 1.52 亿行要 **11.3 小时**，期间封一次还要等 2~30 分钟。

静态站是 **CDN 静态文件**（官方按 月/日 打包的 ZIP），**不占 API 权重、不受 2400/min 限制**
⇒ 实测 12 线程下载 63,700 行/s（34 分钟）+ 入库 146,000 行/s（12 分钟）跑完同一批。

口径已对拍（不是推断）：BTCUSDT 5m 2023-01，ZIP **8,928 行** vs 库内 API 落地 **8,928 行**，
逐值比 open/high/low/close/volume/quote_volume/trades/taker_buy_* ⇒ **差异 0 行**。

路径与命名（官方目录结构）
==========================
    monthly: /data/futures/um/monthly/klines/<SYM>/<IV>/<SYM>-<IV>-<YYYY-MM>.zip
    daily  : /data/futures/um/daily/klines/<SYM>/<IV>/<SYM>-<IV>-<YYYY-MM-DD>.zip

两条**硬限制（实测）**：
  · **月度 ZIP 只到上一个月**（当月要等下月才出）；
  · **日度 ZIP 最新可用 = T-2**（实测 10-19 当天 404、10-18 有）。

落原始层（严格三层架构：**先落源字节，再入库**）
================================================
    D:\A-data\raw\crypto\<期起点日>\<SYM>.klines.<IV>.csv.gz
    · 目录日 = 该 ZIP 的**起始日**（月度 = 月首、日度 = 当日），与 API 那套"请求起点日"同构；
    · 载荷 = ZIP 里 CSV 的**原样字节**（gzip 只是容器，`gunzip` 后严格等于 CSV 文本）；
    · ident 末尾带 **`.csv`** ⇒ 与 API 落地那份 `<SYM>.klines.<IV>`（JSON）**区分开**：
      两者字节格式不同，混用会让 `--from-raw`（认 JSON）读到 CSV 后 fail-closed。
      ⇒ 判据侧要让"同一份数据事实"认出两种归档形态（`原始层规则.crypto.kline.ident_alts`）。
    · `.meta` 由 `原始层.write` 写（含 `payload_sha256` / `cover` / `note`）
      ⇒ 门禁 RW-2 能逐字节校验、RW-1 能用 cover 取证。

用法（正式入口在 `加密日更.py`，本模块只提供 plan/download/land 三步）
=====================================================================
    %PY% scripts\v2\落地\加密日更.py --source vision --symbols all --freqs "5m" \
         --start 2023-01 --end 2026-09

⚠️ 本模块**不写 duckdb**（`land` 只要一个已挂载 crypto 的连接）——写锁与事务边界留在
调用方（单写者），与本文件解耦。
"""
from __future__ import annotations

import io
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))     # scripts\v2（与 _cryptosrc 同居此目录）

import 原始层 as RAWLAYER                                                # noqa: E402

#: 静态站根（U 本位合约）
BASE = "https://data.binance.vision/data/futures/um"

#: 原始层 ident 后缀：**必须带 .csv**（与 API 那份 JSON `.gz` 区分；见模块头）
IDENT_TAIL = ".csv"

#: 日度 ZIP 的可用滞后（实测 T-2：10-19 当天 404、10-18 有）
DAILY_LAG_DAYS = 2

#: 月度 ZIP 的可用滞后（只到上月 ⇒ 至少滞后 1 个月）
MONTHLY_LAG_MONTHS = 1

#: 默认下载线程数（CDN 静态文件，与 API 权重无关；实测 12 线程稳定）
DEFAULT_THREADS = 8

#: 单文件下载超时（ZIP 最大约几十 MB）
TIMEOUT_S = 120.0

#: CSV 表头（官方 klines 归档；`count` = 成交笔数）
CSV_HEADER = ("open_time,open,high,low,close,volume,close_time,quote_volume,count,"
              "taker_buy_volume,taker_buy_quote_volume,ignore")

#: 🔴 `read_csv` 的**显式列声明**（2026-10-24 修 bug 的关键）。
#:
#: 起因（实测）：官方 klines 归档**老文件没有表头**（第一行直接是 `1577836800000,7189.43,...`），
#: 而 `land_one` 原来写 `header=true` ⇒ DuckDB 把第一行数据当表头，列名变成
#: `1577836800000 / 7189.43 / ...`；传多文件时更糟，推断出的列名是 `"0"` ⇒
#: `Binder Error: Referenced column "open_time" not found` ⇒ **每个 (标的×周期) 入库全失败**。
#: 实测 2026-10-24：Vision 下载 6/6 成功（176 行），入库 **0 行**（`--source vision` 的
#: 入库这一半**从来没成功过** —— 库内 1m 的 2026-07 起数据来自 API 通道，不是它）。
#: 修法：固定 `header=false` + 显式列名，用 `open_time <> 'open_time'` 同时兼容
#: "有表头"（新月份文件）与"无表头"（老月份文件）两种形态，不猜。
#: 第 9 列官方叫 `count`（DuckDB 保留字）⇒ 这里取别名 `trade_count`，位置对应即可。
_CSV_COLUMNS_SQL = (
    "{'open_time':'VARCHAR','open':'VARCHAR','high':'VARCHAR','low':'VARCHAR',"
    "'close':'VARCHAR','volume':'VARCHAR','close_time':'VARCHAR',"
    "'quote_volume':'VARCHAR','trade_count':'VARCHAR',"
    "'taker_buy_volume':'VARCHAR','taker_buy_quote_volume':'VARCHAR','ignore':'VARCHAR'}")


class VisionError(RuntimeError):
    """静态站通道的结构性错误（参数/范围不合法；不是"某个文件 404"）。"""


# ---------------------------------------------------------------- 时间口径

def month_start(y: int, m: int) -> date:
    return date(int(y), int(m), 1)


def month_end(y: int, m: int) -> date:
    """该月**最后一自然日**。"""
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return date(ny, nm, 1) - timedelta(days=1)


def last_complete_month(today: date | None = None) -> tuple[int, int]:
    """**月度 ZIP 能拿到的最新完整月**（= 上个月）。"""
    t = today or date.today()
    y, m = t.year, t.month
    for _ in range(max(0, int(MONTHLY_LAG_MONTHS))):
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return y, m


def daily_available_until(today: date | None = None) -> date:
    """**日度 ZIP 最新可用日**（= T-2，实测口径）。"""
    t = today or date.today()
    return t - timedelta(days=max(0, int(DAILY_LAG_DAYS)))


def parse_month_flag(s: str) -> date:
    """`--start 2023-01` / `2023-01-01` / `2023-01-15` → 该日（月粒度时取月首）。"""
    s = str(s or "").strip().replace("/", "-")
    if len(s) == 7:
        return month_start(int(s[:4]), int(s[5:7]))
    if len(s) == 10:
        return datetime.strptime(s, "%Y-%m-%d").date()
    raise VisionError(f"日期写法不认识：{s!r}（要 2023-01 / 2023-01-01）")


# ---------------------------------------------------------------- 任务规划

def plan_jobs(symbols, freqs, lo: date, hi: date, *, today: date | None = None) -> dict:
    """把 `[lo, hi]` 拆成 **月度 ZIP + 日度 ZIP** 两类下载任务。

    切法（两条实测限制推出来的，别简化成"全用月度"）：
      · **整月且该月已完整发布** ⇒ 用月度 ZIP（1 个文件顶 1 个月）；
      · 其余（当/次月、以及请求范围的**首尾不完整月**）⇒ 用**日度** ZIP
        —— 这样**绝不会把范围外的日子带进来**（原始层的 cover 必须诚实）；
      · 日度日期 > `daily_available_until()` ⇒ 不算任务，进 `not_yet`（源侧还没有，不是失败）。

    返回 `{"monthly":[...], "daily":[...], "not_yet":[...], "bounds":{...}}`；
    每个 job = `{"symbol","freq","kind","start","end","day"（原始层目录日）,"url"}`。
    """
    today = today or date.today()
    if hi < lo:
        raise VisionError(f"范围反了：{lo} > {hi}")
    ly, lm = last_complete_month(today)
    last_month_end = month_end(ly, lm)
    daily_hi = daily_available_until(today)
    monthly, daily, not_yet = [], [], []
    for sym in symbols:
        for fq in freqs:
            cur = month_start(lo.year, lo.month)
            last_m = month_start(hi.year, hi.month)
            while cur <= last_m:
                m_lo, m_hi = cur, month_end(cur.year, cur.month)
                full = (m_lo >= lo and m_hi <= hi)          # 整月都在请求范围内
                published = (m_hi <= last_month_end)        # 月度 ZIP 已发布
                if full and published:
                    tag = f"{sym}-{fq}-{cur.year:04d}-{cur.month:02d}"
                    monthly.append({
                        "symbol": sym, "freq": fq, "kind": "monthly",
                        "start": m_lo, "end": m_hi, "day": m_lo.isoformat(),
                        "url": f"{BASE}/monthly/klines/{sym}/{fq}/{tag}.zip"})
                    cur = m_hi + timedelta(days=1)
                    continue
                # 不完整月 / 未发布月 ⇒ **逐日**（绝不把范围外或未发布的日子算进来）
                d = max(m_lo, lo)
                d_hi = min(m_hi, hi)
                while d <= d_hi:
                    if d > daily_hi:
                        not_yet.append({"symbol": sym, "freq": fq, "day": d.isoformat()})
                    else:
                        daily.append({
                            "symbol": sym, "freq": fq, "kind": "daily",
                            "start": d, "end": d, "day": d.isoformat(),
                            "url": f"{BASE}/daily/klines/{sym}/{fq}/{sym}-{fq}-{d.isoformat()}.zip"})
                    d += timedelta(days=1)
                cur = m_hi + timedelta(days=1)
    return {"monthly": monthly, "daily": daily, "not_yet": not_yet,
            "bounds": {"lo": lo.isoformat(), "hi": hi.isoformat(),
                       "last_complete_month": f"{ly:04d}-{lm:02d}",
                       "daily_available_until": daily_hi.isoformat()}}


def ident_of(symbol: str, freq: str, *, daily: bool = False) -> str:
    """原始层 ident。

    · 月度归档：`<SYM>.klines.<IV>.csv`
    · **日度归档：`<SYM>.klines.<IV>.d.csv`**（2026-10-25 加，见下）

    为什么要给日度单独一个 ident：原始层里**月度 job 的落盘目录 = 该月首日**，
    **日度 job 的目录 = 当日** ⇒ 在「月首」那天两者**目录 + ident 完全相同**。
    后果（实测 2026-10-25）：想用日度归档补「月首缺日」时，`RAWLAYER.has()` 看到月度文件
    已存在就 skip ⇒ 那 302 个「月首缺天」永远补不进（典型：`2022-04-01` 一整批标的）。
    给日度加 `.d` 后两者不再抢同一个文件名；`raw_files()` **同时扫两种 ident**，
    入库口径与历史文件（此前已按旧 ident 落的 1,529 个日度文件）**完全兼容**。
    """
    tail = ".d.csv" if daily else IDENT_TAIL
    return f"{symbol}.klines.{freq}{tail}"


# ---------------------------------------------------------------- 下载 + 落原始层

def _session(proxy: str | None = None):
    """静态站也走代理 —— 代理解析**与 API 通道同一份实现**（`_cryptosrc.resolve_proxy`）。

    为什么不自己读环境变量：加密域只有**一条**代理口径（`ADATA_CRYPTO_PROXY`，缺省 Clash
    `127.0.0.1:7897`，`direct` 强制直连）。抄第二份 = 两套口径迟早漂移（本仓反复踩过）。
    ⚠️ 实测备案（2026-10-20 本机）：`data.binance.vision` 这个 CDN **直连也能通**，
    与 `fapi.binance.com`（直连必超时 + DNS 污染）**不同**；但生产口径仍按加密域走代理，
    直连只作为 `ADATA_CRYPTO_PROXY=direct` 的显式选择。
    """
    import requests
    if proxy is None:
        from _cryptosrc import resolve_proxy
        proxy = resolve_proxy()
    s = requests.Session()
    s.trust_env = False
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    s.headers.update({"User-Agent": "A-data-crypto-vision/1.0"})
    return s, proxy


def fetch_one(sess, job: dict, *, domain: str = "crypto", force: bool = False) -> dict:
    """下载一个 ZIP → 解出 CSV 原样字节 → 落原始层（ident 带 `.csv`）。

    返回 `{"r": "ok"|"skip"|"missing"|"fail", "rows": n, "why": str}`：
      · `skip` = 原始层已有这份（幂等；`force=True` 时重下）；
      · `missing` = 官方没有（404）—— **不是失败**（上市前 / 未发布 / 下架后）；
      · `fail` = 网络/解压/落盘错误（**要重试的**是这一类）。
    """
    ident = ident_of(job["symbol"], job["freq"],
                     daily=(job.get("kind") == "daily"))
    day = job["day"]
    if not force and RAWLAYER.has(domain, day, ident):
        return {"r": "skip", "rows": 0, "why": "原始层已有"}
    try:
        r = sess.get(job["url"], timeout=TIMEOUT_S)
    except Exception as e:                                    # noqa: BLE001
        return {"r": "fail", "rows": 0, "why": f"{type(e).__name__}: {str(e)[:100]}"}
    if r.status_code == 404:
        return {"r": "missing", "rows": 0, "why": "HTTP 404（源侧没有这个文件）"}
    if r.status_code != 200 or not r.content:
        return {"r": "fail", "rows": 0, "why": f"HTTP {r.status_code}（{len(r.content)} B）"}
    try:
        z = zipfile.ZipFile(io.BytesIO(r.content))
        names = [n for n in z.namelist() if n.lower().endswith(".csv")]
        if not names:
            return {"r": "fail", "rows": 0, "why": f"ZIP 里没有 CSV（{z.namelist()[:3]}）"}
        csv_bytes = z.read(names[0])
    except Exception as e:                                    # noqa: BLE001
        return {"r": "fail", "rows": 0, "why": f"解压失败：{type(e).__name__}: {str(e)[:100]}"}
    n_rows = max(0, csv_bytes.count(b"\n") - 1)               # 减去表头
    try:
        RAWLAYER.write(
            domain, day, ident, csv_bytes,
            url=job["url"],
            params={"start": job["start"].isoformat(), "end": job["end"].isoformat(),
                    "kind": job["kind"]},
            # cover 从**文件自身的期**算（月度 = 整月、日度 = 当日），不夸大
            cover={"start": job["start"].isoformat(), "end": job["end"].isoformat()},
            note=("binance-vision-%s-zip" % job["kind"]))
    except Exception as e:                                    # noqa: BLE001
        return {"r": "fail", "rows": 0, "why": f"落原始层失败：{type(e).__name__}: {str(e)[:100]}"}
    return {"r": "ok", "rows": n_rows, "why": ""}


def download(jobs: list, *, domain: str = "crypto", threads: int = DEFAULT_THREADS,
             log=print, force: bool = False, proxy: str | None = None) -> dict:
    """并发下载一批 job（线程池；每线程一个 Session 的轻量版：共享一个 Session 也可，
    这里按线程建，避免 requests Session 的跨线程写竞争）。返回统计 + 明细。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading
    tls = threading.local()
    st = {"ok": 0, "skip": 0, "missing": 0, "fail": 0, "rows": 0,
          "missing_detail": [], "fail_detail": []}
    proxy = proxy
    lock = threading.Lock()

    def work(job):
        sess = getattr(tls, "s", None)
        if sess is None:
            sess, _ = _session(proxy)
            tls.s = sess
        return job, fetch_one(sess, job, domain=domain, force=force)

    t0 = time.time()
    total = len(jobs)
    with ThreadPoolExecutor(max_workers=max(1, int(threads))) as ex:
        futs = [ex.submit(work, j) for j in jobs]
        done = 0
        for fu in as_completed(futs):
            job, res = fu.result()
            done += 1
            with lock:
                st[res["r"]] = st.get(res["r"], 0) + 1
                st["rows"] += int(res.get("rows") or 0)
                if res["r"] == "missing" and len(st["missing_detail"]) < 20:
                    st["missing_detail"].append({"symbol": job["symbol"], "freq": job["freq"],
                                                 "day": job["day"], "kind": job["kind"]})
                if res["r"] == "fail" and len(st["fail_detail"]) < 20:
                    st["fail_detail"].append({"symbol": job["symbol"], "freq": job["freq"],
                                              "day": job["day"], "why": res["why"]})
            if done % 200 == 0 or done == total:
                el = max(1e-9, time.time() - t0)
                log(f"  [vision] {done}/{total}｜ok={st['ok']} skip={st['skip']} "
                    f"404={st['missing']} fail={st['fail']}｜{st['rows']:,} 行｜"
                    f"{st['rows'] / el:,.0f} 行/s")
    st["elapsed_s"] = round(time.time() - t0, 1)
    return st


# ---------------------------------------------------------------- 入库（DuckDB 直读 gz CSV）

def raw_files(domain: str, symbol: str, freq: str, lo: date, hi: date) -> list:
    """原始层里该 (标的,周期) 在 `[lo, hi]` 内的 **vision CSV 归档** → `[(day, path, cover)]`。

    `cover` 优先取 `.meta.cover`（写入时从"期"算出）；没有就退化成"目录日 = 当日"。
    ⚠️ 只认 ident 带 `.csv` 的那两份（月度 `<IV>.csv` / 日度 `<IV>.d.csv`）——
    API 那份是 JSON，格式不同（见模块头）。**两种都要扫**，否则月首缺日补下的文件看不见。
    """
    idents = {ident_of(symbol, freq), ident_of(symbol, freq, daily=True)}
    out: list = []
    # ⚠️ 用 `iter_stored`（yield `(date, ident, path)`）而**不是** `list_entries`：
    #    后者返回的是**索引记录 dict**（没有 path 字段），按三元组解包会直接 ValueError
    #    —— 2026-10-20 首版就这么写错，端到端探针（`工作区\加密历史回补_20261019\_probe_vision_e2e.py`）
    #    当场炸出来。**探针不是可选项**：这条链有"下得下来但入不了库"的一整类错法。
    try:
        entries = list(RAWLAYER.iter_stored(domain, since=lo.isoformat(),
                                            until=hi.isoformat()))
    except Exception:                                         # noqa: BLE001
        entries = []
    for day, name, path in entries:
        if name not in idents:
            continue
        cov = {"start": day, "end": day}
        try:
            meta = RAWLAYER.read_meta(domain, day, name) or {}
            c = meta.get("cover") or {}
            if c.get("start") and c.get("end"):
                cov = {"start": str(c["start"])[:10], "end": str(c["end"])[:10]}
        except Exception:                                     # noqa: BLE001
            pass
        out.append((day, str(path), cov))
    out.sort(key=lambda x: x[0])
    return out


def _merge_ranges(ranges: list) -> list:
    """把 `[(start, end)]`（`YYYY-MM-DD` 字符串）合并成**不重叠的连续区间**（升序）。

    为什么要合并：DELETE 一条一条打会变成"每期一个语句"（一年 12 个月 + 当月日更几十条）；
    合并后通常 1~2 条。⚠️ **按日期对象比、不按字符串比**（`"2023-1-05"` 这种脏值会乱序）。
    """
    pts = []
    for s, e in ranges:
        if not s or not e:
            continue
        try:
            pts.append((datetime.strptime(str(s)[:10], "%Y-%m-%d").date(),
                        datetime.strptime(str(e)[:10], "%Y-%m-%d").date()))
        except ValueError:
            continue
    pts.sort()
    merged: list = []
    for ds, de in pts:
        if merged and ds <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], de)
        else:
            merged.append([ds, de])
    return [(a.isoformat(), b.isoformat()) for a, b in merged]


def land_one(con, symbol: str, freq: str, files: list, *, domain: str = "crypto",
             commit: bool = True) -> dict:
    """把一个 (标的, 周期) 的 vision CSV 灌进 `kline`（幂等覆盖写）。

    `commit=True`（缺省）⇒ 本函数自己 BEGIN/COMMIT（一次一只，安全但慢）；
    `commit=False` ⇒ **由调用方管事务边界**（2026-10-24 加的批量档：实测 1d 全量 527 只
    逐只提交要 **3357.8s**，瓶颈是 DuckLake 每次提交都写 catalog；批量后同一批
    50 只只提交一次）。

    🔴 四条写库纪律（全部踩过，别改）：
      1. **禁用 `executemany`**（4320 行 157 秒 vs 批量 INSERT…SELECT 0.04 秒）；
      2. **DELETE 范围只覆盖这批文件实际覆盖的期**（+1 天）—— 按"标的整段"删会把
         库里原本有、而本批没下的月份一起删掉 ⇒ **静默丢数据**（2026-10-20 实现时发现并修掉）；
      3. **删多少就写多少**：`INSERT` 也**按同一批区间逐段过滤**（不是按首尾 bounding range）——
         否则文件里若有超出其声明期的行，会被写进"没删过的隙月"⇒ 越界写；
      4. **写后读回核对行数**（`count(*) over 同一批区间` == INSERT 自报行数）—— 写库路径不能只信返回值。
         ⚠️ 2026-10-20 首版只"读回"、**没比对**（独立复核当场点出）；补上比对后，**它立刻抓到了
         第 3 条**（隙月里的既有行让 `got > inserted`）⇒ 这两条是一起修出来的。
         ⚠️ `commit=False` 时读回核对仍在**同一事务内**做（同连接能看见未提交行），语义不变。
    """
    if not files:
        return {"ok": 0, "rows": 0, "ranges": 0, "verify": "skipped"}
    ranges = _merge_ranges([(c["start"], c["end"]) for _d, _p, c in files])
    paths = [p for _d, p, _c in files]
    lo = ranges[0][0]
    hi = (datetime.strptime(ranges[-1][1], "%Y-%m-%d").date()
          + timedelta(days=1)).isoformat()

    def _end_excl(e: str) -> str:
        return (datetime.strptime(e, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()

    def _count(a: str, b: str) -> int:
        return int(con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                               "AND ts>=? AND ts<?", [symbol, freq, a, b]).fetchone()[0] or 0)

    rows_before = _count(lo, hi)
    if commit:
        con.execute("BEGIN TRANSACTION")
    inserted = 0
    try:
        for s, e in ranges:
            e_x = _end_excl(e)
            con.execute("DELETE FROM kline WHERE symbol=? AND freq=? AND ts>=? AND ts<?",
                        [symbol, freq, s, e_x])
            inserted += int(con.execute(
                f"""
                INSERT INTO kline (symbol, freq, ts, open, high, low, close, volume,
                                   quote_volume, trades, taker_buy_volume,
                                   taker_buy_quote_volume, source)
                SELECT ? AS symbol, ? AS freq,
                       epoch_ms(CAST(open_time AS BIGINT)) AS ts,
                       CAST(open AS DOUBLE), CAST(high AS DOUBLE),
                       CAST(low AS DOUBLE), CAST(close AS DOUBLE),
                       CAST(volume AS DOUBLE), CAST(quote_volume AS DOUBLE),
                       CAST(trade_count AS BIGINT) AS trades,
                       CAST(taker_buy_volume AS DOUBLE),
                       CAST(taker_buy_quote_volume AS DOUBLE),
                       'binance' AS source
                FROM read_csv(?, header=false, all_varchar=true, columns={_CSV_COLUMNS_SQL})
                WHERE open_time <> 'open_time'
                  AND TRY_CAST(open_time AS BIGINT) IS NOT NULL
                  AND epoch_ms(CAST(open_time AS BIGINT)) >= CAST(? AS TIMESTAMP)
                  AND epoch_ms(CAST(open_time AS BIGINT)) <  CAST(? AS TIMESTAMP)
                """, [symbol, freq, paths, s, e_x]).fetchone()[0] or 0)
        if commit:
            con.execute("COMMIT")
    except Exception:
        if commit:
            try:
                con.execute("ROLLBACK")
            except Exception:                                 # noqa: BLE001
                pass
        raise
    got = sum(_count(s, _end_excl(e)) for s, e in ranges)
    # 🔴 **真·写后读回核对（fail-closed）**：`INSERT … SELECT` 自报插了 N 行，读回同一批区间必须还是 N 行。
    #    不等 ⇒ 抛错让调用方看见（事务已 COMMIT，但"写少了/写越界了"不能静默）。
    if inserted != got:
        raise VisionError(
            f"写后核对失败：{symbol} {freq} 插入 {inserted} 行，读回 {got} 行"
            f"（区间 {ranges}）—— 别当成功，先查 read_csv 过滤与 DuckLake 提交")
    return {"ok": 1, "rows": got, "inserted": inserted, "verified": True,
            "ranges": len(ranges), "rows_before": rows_before, "cover": [lo, hi]}
