# -*- coding: utf-8 -*-
"""ETF 日更（拉取职责，Python 允许）—— 腾讯 fqkline（bfq 价量 + qfq 复权）→ E:/A-data/parquet_v2/etf

用法：
  python ETF日更.py --days 30                # 每只票回看 30 个自然日（默认）
  python ETF日更.py --since 2026-09-01       # 指定起点
  python ETF日更.py --codes 510880.SH,159928.SZ
  python ETF日更.py --workers 8 --pause 0.2  # 并发与礼貌间隔
  python ETF日更.py --no-factor              # 只更价量，跳过 qfq 事件检测（请求数减半）
  python ETF日更.py --dry-run | --json

口径（与 CHESHI 迁移层对齐，均已实测）：
  · 价格 = 腾讯 bfq（不复权）→ open/high/low/close_raw（行序 [日, 开, 收, 高, 低, 量手]，实测 O/C/H/L）
  · vol  = 腾讯「手」× 100 = 股（与已迁数据对拍：量比 1.0000，价格逐位一致）
  · amount = close_raw × vol —— 腾讯日线无成交额；已迁数据 amount/(close×vol) 中位 0.9990 ⇒ 同口径估算
  · 双视图：带前缀 *_raw = 原始价，不带前缀 *_adj = *_raw × adj_factor（前复权序列，历史不变）

🔴 复权因子维护（2026-10-11 新增；起因见 `工作区\\ETF数据库完善_20261011\\`）：
  · 事件检测：同窗拉 **qfq** 与 bfq，比例 r(t)=qfq_close/bfq_close 的**单日阶跃** = 份额折算/分红；
    比例 = 事件后水平/事件前水平（median 抗报价噪声；要求阶跃集中在单日 ⇒ 拒绝锚点重算类漂移）。
  · 幂等判据：若库内该日两侧因子比已体现事件比例 ⇒ 视为已记录、跳过。
  · 未记录 ⇒ 把比例乘到该标的**事件日及之后**所有行的 factor 上（自愈历史漏记），并只重算这些行的 *_adj。
  · 新行 factor = 该标的末行 factor（**顺延**）× Π(末行之后的事件比例)；无历史的新标的取 1.0 × 窗口内事件。
  · 覆盖写只覆盖**价量**：同 (ts_code, trade_date) 用本次拉取的价格，但因子沿用库内值
    （旧版会连因子一起写，2026-10-10 的 `--since 2026-06-01` 补漏因此把 6/1 起 79,069 行
    写成 `arg_max(adj_factor, trade_date)`≈1.0 ⇒ 45+ 起折算丢调整、−50%~−79% 假暴跌）。
  · 收尾自检：窗口内不得再有 |复权日收益| > 25% 的断裂点（有则打印计数，供 ⑥c 判据用）。
  · ⚠️ 事件检测只覆盖本次拉取窗口内的比例；窗口之前的历史漏记需 `--since` 回看修复。

落盘：原子 .tmp → os.replace；写后 notify_backup()。
"""
import argparse
import json
import os
import pathlib
import statistics as st
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(_k, None)

import duckdb
import requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                                            # noqa: E402

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get"
BASE = FACT_ROOT / "etf"
DAY = BASE / "etf_day"
BASIC = BASE / "etf_basic.parquet"
TMP = BASE / "_tmp"
EV_WIN = 3          # 事件检测 step-fit 半径（交易日）
EV_TH = 0.005       # 事件阈值：比例阶跃 > 0.5%
EV_BARS = 200       # qfq 拉取根数（覆盖 ~9 个月）

_lock = threading.Lock()
_last = [0.0]
PAUSE = [0.2]
_tls = threading.local()


def sess():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def throttle():
    with _lock:
        wait = PAUSE[0] - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


def tp_key(ts_code):
    base = ts_code.split(".")[0]
    return ("sh" if base[0] in "569" else "sz") + base


def fetch(ts_code, start, end, fq="bfq", count=800, retries=3):
    """腾讯 fqkline；fq ∈ {bfq, qfq}。返回 [[日, 开, 收, 高, 低, 量手], …]"""
    key = tp_key(ts_code)
    last_err = ""
    for i in range(retries):
        try:
            throttle()
            r = sess().get(GW, params={"param": f"{key},day,{start},{end},{count},{fq}"}, timeout=20)
            node = (r.json().get("data") or {}).get(key) or {}
            return node.get("day") or node.get(f"{fq}day") or []
        except Exception as e:                                              # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(0.5 * (i + 1))
    raise RuntimeError(last_err or "取数失败")


def fetch_qfq_recent(ts_code, bars=EV_BARS):
    """拉最近 bars 根 qfq（事件检测用）。"""
    return fetch(ts_code, "", "", fq="qfq", count=bars)


def fetch_bfq_recent(ts_code, bars=EV_BARS + 60):
    """拉最近 bars 根 bfq：既是价量源，也给事件检测提供与 qfq 对齐的上下文。

    ⚠️ 单独用「窗口首日~今日」的区间拉取会让**最新几根** bar 变成窗口边缘
    （step-fit 需要事件前后各有 win 根）⇒ 当日事件当天检不出、次日才补上。
    这里统一拉近端 bars 根，价量行再按 [start, end] 过滤。
    """
    return fetch(ts_code, "", "", fq="bfq", count=bars)


def detect_events(bfq, qfq, th=EV_TH, win=EV_WIN):
    """比例阶跃检测 → [(date, ratio)]；ratio = 事件后水平 / 事件前水平。"""
    mb = {r[0]: float(r[2]) for r in bfq}
    mq = {r[0]: float(r[2]) for r in qfq}
    days = [d for d in sorted(set(mb) & set(mq)) if mb[d] > 0 and mq[d] > 0]
    r = [mq[d] / mb[d] for d in days]
    out = []

    def scan(lo, hi):
        if hi - lo < 2 * win + 1:
            return
        best = None
        for i in range(lo + win, hi - win + 1):
            before = st.median(r[max(lo, i - win):i])
            after = st.median(r[i:min(hi, i + win)])
            if before <= 0:
                continue
            ratio = after / before
            if abs(ratio - 1) <= th:
                continue
            local = r[i] / r[i - 1] - 1 if r[i - 1] else 0.0
            if abs(local) < 0.6 * abs(ratio - 1):
                continue
            if best is None or abs(ratio - 1) > abs(best[1] - 1):
                best = (i, ratio)
        if best is None:
            return
        i, ratio = best
        out.append((days[i], round(ratio, 8)))
        scan(lo, i)
        scan(i, hi)

    scan(0, len(r))
    out.sort()
    return out


def event_multiplier(events, after=None, upto=None):
    """Π(比例)，筛 after < d <= upto（左开右闭）；无事件返回 1.0。"""
    m = 1.0
    for d, ratio in events:
        if after is not None and d <= after:
            continue
        if upto is not None and d > upto:
            continue
        m *= ratio
    return m


def day_ledger(con, glob, start, end):
    """逐日账本（⑥c 判据）：每天有数据的标的数 + ok/partial。"""
    rows = con.execute(f"""
        SELECT CAST(trade_date AS VARCHAR) d, count(DISTINCT ts_code) n
        FROM read_parquet('{glob}') WHERE trade_date BETWEEN DATE '{start}' AND DATE '{end}'
        GROUP BY 1 ORDER BY 1""").fetchall()
    if not rows:
        return []
    peak = max(n for _, n in rows)
    today = time.strftime("%Y-%m-%d")
    out = []
    for d, n in rows:
        state = "ok" if n >= 0.9 * peak else "partial"
        if d == today:
            state = "partial"          # 当日未收盘 ⇒ 次日重跑收敛
        out.append({"date": d, "symbols": n, "state": state})
    return out


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("ETF日更")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看自然日数（--since 优先）")
    ap.add_argument("--since", default=None, help="起始日 YYYY-MM-DD")
    ap.add_argument("--codes", default=None, help="逗号分隔 ts_code；缺省=etf_basic 全量")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--pause", type=float, default=0.2, help="全局礼貌间隔（秒/请求）")
    ap.add_argument("--no-factor", action="store_true", help="跳过 qfq 事件检测（只更价量）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    PAUSE[0] = a.pause
    t0 = time.time()

    if not BASIC.exists():
        print(f"缺名录：{BASIC}", file=sys.stderr)
        return 2
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    if a.codes:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    else:
        codes = [r[0] for r in con.execute(
            f"SELECT ts_code FROM read_parquet('{BASIC.as_posix()}') ORDER BY 1").fetchall()]
    glob = (DAY / "*.parquet").as_posix()
    head = {r[0]: (str(r[1]), float(r[2])) for r in con.execute(f"""
        SELECT ts_code, max(trade_date) d, arg_max(adj_factor, trade_date) f
        FROM read_parquet('{glob}') GROUP BY 1""").fetchall()}
    end = time.strftime("%Y-%m-%d")
    start = a.since or time.strftime("%Y-%m-%d", time.localtime(time.time() - a.days * 86400))
    n_req = len(codes) * (1 if a.no_factor else 2)
    print(f"标的 {len(codes)} 只 | 窗口 {start} ~ {end} | 请求 {n_req} 次 | 并发 {a.workers} | "
          f"间隔 {a.pause}s | 预计 {n_req * a.pause / 60:.1f} 分钟 | 因子维护 "
          f"{'关' if a.no_factor else '开'}")

    # ── 拉取（bfq 近端 260 根 + qfq 近端 200 根） ─────────────────────────
    pulled, qfq_map, fails = {}, {}, []
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {}
        for c in codes:
            futs[ex.submit(fetch_bfq_recent, c)] = (c, "bfq")
            if not a.no_factor:
                futs[ex.submit(fetch_qfq_recent, c)] = (c, "qfq")
        for f in as_completed(futs):
            code, kind = futs[f]
            try:
                bars = f.result()
            except Exception as e:                                          # noqa: BLE001
                fails.append((code, kind, str(e)[:80]))
                continue
            if not bars:
                continue
            (pulled if kind == "bfq" else qfq_map)[code] = bars
    n_fail_codes = len({c for c, _, _ in fails})
    # 回看起点比近端窗口更早 ⇒ 补一次区间拉取（罕见：--since 超过 ~1 年）
    older = [c for c, b in pulled.items() if b and b[0][0] > start]
    if older:
        print(f"  ...{len(older)} 只回看起点早于近端窗口，补区间拉取")
        with ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(fetch, c, start, pulled[c][0][0], "bfq"): c for c in older}
            for f in as_completed(futs):
                c = futs[f]
                try:
                    pulled[c] = f.result() + pulled[c]
                except Exception as e:                                      # noqa: BLE001
                    fails.append((c, "bfq-range", str(e)[:80]))
                    n_fail_codes = len({x for x, _, _ in fails})
    if not pulled:
        print("无新增行（全部失败或源为空）", file=sys.stderr)
        return 1
    if not a.no_factor:
        print(f"  ...拉取完成：bfq {len(pulled)} 只 / qfq {len(qfq_map)} 只 / 失败 {n_fail_codes} 只")

    events = {}
    for code, bars in pulled.items():
        if code in qfq_map:
            ev = detect_events(bars, qfq_map[code])
            if ev:
                events[code] = ev

    # ── 事件 → 待修正表（幂等：库内该日因子比已体现比例的跳过） ─────────────
    ev_rows = [(c, d, r) for c, evs in events.items() for d, r in evs]
    con.execute("CREATE OR REPLACE TEMP TABLE ev (ts_code VARCHAR, d VARCHAR, ratio DOUBLE)")
    if ev_rows:
        con.executemany("INSERT INTO ev VALUES (?,?,?)", ev_rows)
    n_events = len(ev_rows)
    # 全量检出含退市品种的旧窗口（近端 200/260 根落在多年前）；只有落在回看窗口内的可能被应用
    n_events_win = sum(1 for c, evs in events.items() for d, r in evs if d >= start)
    n_need = 0
    con.execute("CREATE OR REPLACE TEMP TABLE ev_need (ts_code VARCHAR, d DATE, ratio DOUBLE)")
    if ev_rows:
        con.execute("CREATE OR REPLACE TEMP TABLE oldf AS "
                    f"SELECT ts_code, trade_date, adj_factor FROM read_parquet('{glob}')")
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ev_need AS
        WITH chk AS (
          SELECT e.ts_code, CAST(e.d AS DATE) d, e.ratio,
                 (SELECT o.adj_factor FROM oldf o WHERE o.ts_code=e.ts_code AND o.trade_date < CAST(e.d AS DATE)
                  ORDER BY o.trade_date DESC LIMIT 1) AS f_before,
                 (SELECT o.adj_factor FROM oldf o WHERE o.ts_code=e.ts_code AND o.trade_date >= CAST(e.d AS DATE)
                  ORDER BY o.trade_date LIMIT 1) AS f_at
          FROM ev e)
        -- 只修「回看窗口内」且「库内已有历史」的事件：窗口之前的历史不碰
        -- （检测器给的是近端 200/260 根，退市品种会带出很久以前的事件 —— 不限窗就会改老历史）
        SELECT ts_code, d, ratio FROM chk
        WHERE d >= DATE '{start}' AND f_before IS NOT NULL AND ratio > 0
          AND (f_at IS NULL OR abs(f_at / f_before - 1) < 0.5 * abs(ratio - 1))""")
        n_need = con.execute("SELECT count(*) FROM ev_need").fetchone()[0]

    # ── 组装拉取行（新行因子 = 末值顺延 × 事件比例；已有行因子留空待 SQL 取库内值） ──
    rows = []
    for code, bars in pulled.items():
        last_date, last_f = head.get(code, (None, 1.0))
        evs = [(d, r) for d, r in events.get(code, []) if last_date and d > last_date]
        for b in bars:
            d, o, c_, h, l, v = b[0], float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
            if d < start or d > end:          # 近端窗口比回看起点更早 ⇒ 只取窗口内
                continue
            if not (o > 0 and c_ > 0 and h > 0 and l > 0) or h < l:
                continue
            if last_date and d <= last_date:
                k = None                                   # 已有行：因子取库内值（只覆盖价量）
            elif last_date:
                k = last_f * event_multiplier(evs, after=last_date, upto=d)
            else:
                k = event_multiplier(events.get(code, []), upto=d)      # 无历史的新标的
            vol = int(round(v * 100))
            rows.append((code, d, o, h, l, c_, k, vol, round(c_ * vol, 2)))
    print(f"拉取完成：{len(pulled)} 只 | 拉取行 {len(rows):,} | 事件 {n_events} 起"
          f"（窗口内 {n_events_win} 起 / 需修正 {n_need} 起）| 失败标的 {n_fail_codes}")

    if a.dry_run:
        print("--dry-run：不写盘")
        if a.json:
            print(json.dumps({"dry_run": True, "pulled_rows": len(rows), "events": n_events,
                              "events_in_window": n_events_win,
                              "events_to_apply": n_need, "failed_symbols": n_fail_codes},
                             ensure_ascii=False))
        return 0

    import pandas as pd
    df = pd.DataFrame(rows, columns=["ts_code", "trade_date", "open_raw", "high_raw", "low_raw",
                                     "close_raw", "k_new", "vol", "amount"])
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
    con.register("pull_df", df)
    con.execute("CREATE OR REPLACE TEMP TABLE pull AS SELECT * FROM pull_df")
    con.unregister("pull_df")

    added = replaced = fixes = 0
    years = {int(r[0]) for r in con.execute(
        "SELECT DISTINCT year(CAST(trade_date AS DATE)) FROM pull").fetchall()}
    if n_need:
        years |= {int(r[0]) for r in con.execute("SELECT DISTINCT year(d) FROM ev_need").fetchall()}
    min_year = int(start[:4])
    stale = sorted(y for y in years if y < min_year)      # 防御：绝不动回看窗口之前的历史文件
    if stale:
        print(f"  忽略窗口之前的年份文件：{stale}")
        years = {y for y in years if y >= min_year}
    TMP.mkdir(parents=True, exist_ok=True)
    for y in sorted(years):
        f = DAY / f"{y}.parquet"
        if not f.exists():
            print(f"  跳过 {y}（年文件不存在，缺历史基座）", file=sys.stderr)
            continue
        con.execute(f"CREATE OR REPLACE TEMP VIEW old AS SELECT * FROM read_parquet('{f.as_posix()}')")
        n_old = con.execute("SELECT count(*) FROM old").fetchone()[0]
        # 本次拉取行：已有行沿用库内因子（只覆盖价量），新行用 k_new
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ny AS
        SELECT p.ts_code, p.trade_date, p.open_raw, p.high_raw, p.low_raw, p.close_raw,
               COALESCE(o.adj_factor, p.k_new) AS adj_factor,
               p.open_raw  * COALESCE(o.adj_factor, p.k_new) AS open_adj,
               p.high_raw  * COALESCE(o.adj_factor, p.k_new) AS high_adj,
               p.low_raw   * COALESCE(o.adj_factor, p.k_new) AS low_adj,
               p.close_raw * COALESCE(o.adj_factor, p.k_new) AS close_adj,
               p.vol, p.amount, NULL AS pct_chg, 1 AS trade_status, 'tx_bfq' AS amount_unit
        FROM pull p LEFT JOIN old o ON o.ts_code = p.ts_code AND o.trade_date = p.trade_date
        WHERE year(p.trade_date) = {y}""")
        rep = con.execute("SELECT count(*) FROM ny n JOIN old o USING (ts_code, trade_date)").fetchone()[0]
        # 自愈修正：事件比例乘到事件日及之后的库内行
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE mult AS
        SELECT o.ts_code, o.trade_date, product(e.ratio) m
        FROM old o JOIN ev_need e ON e.ts_code = o.ts_code AND e.d <= o.trade_date
        WHERE year(o.trade_date) = {y} GROUP BY 1, 2""")
        n_fix = con.execute("SELECT count(*) FROM mult").fetchone()[0]
        con.execute(f"""COPY (
            WITH old_fix AS (
              SELECT o.ts_code, o.trade_date, o.open_raw, o.high_raw, o.low_raw, o.close_raw,
                     o.adj_factor * COALESCE(m.m, 1.0) AS adj_factor,
                     CASE WHEN m.m IS NULL THEN o.open_adj  ELSE o.open_raw  * o.adj_factor * m.m END AS open_adj,
                     CASE WHEN m.m IS NULL THEN o.high_adj  ELSE o.high_raw  * o.adj_factor * m.m END AS high_adj,
                     CASE WHEN m.m IS NULL THEN o.low_adj   ELSE o.low_raw   * o.adj_factor * m.m END AS low_adj,
                     CASE WHEN m.m IS NULL THEN o.close_adj ELSE o.close_raw * o.adj_factor * m.m END AS close_adj,
                     o.vol, o.amount, o.pct_chg, o.trade_status, o.amount_unit
              FROM old o LEFT JOIN mult m ON m.ts_code=o.ts_code AND m.trade_date=o.trade_date),
            kept AS (SELECT * FROM old_fix
                     WHERE (ts_code, trade_date) NOT IN (SELECT ts_code, trade_date FROM ny))
            SELECT * FROM kept UNION ALL BY NAME SELECT * FROM ny)
            TO '{(TMP / f'{y}.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        n_out = con.execute(f"SELECT count(*) FROM read_parquet('{(TMP / f'{y}.parquet').as_posix()}')").fetchone()[0]
        n_ny = con.execute("SELECT count(*) FROM ny").fetchone()[0]
        if n_out != n_old - rep + n_ny:
            raise SystemExit(f"行数校验失败 {y}：旧 {n_old:,} - 覆盖 {rep:,} + 新 {n_ny:,} ≠ 出 {n_out:,}，拒绝落盘")
        os.replace(TMP / f"{y}.parquet", f)
        added += n_out - n_old + rep
        replaced += rep
        fixes += n_fix
        print(f"  {y}: 旧 {n_old:,} → 新 {n_out:,}（新增 {n_out - n_old + rep:,} / 覆盖 {rep:,} / "
              f"因子修正 {n_fix:,} 行）")
    if added or n_need:
        notify_backup()
        # 2026-10-11：**公司行为事件表随日更重建**（份额折算/分红 ⇒ 回测除权除息会计层；
        # 派生自复权因子阶跃）。不重建的后果是静默的：新增折算/分红不进事件表 ⇒
        # 回测里持仓当日凭空跳空（实测 588200 一天 −61.9%）。失败不阻断日更，只告警。
        try:
            import subprocess as _sp
            _ca = pathlib.Path(__file__).with_name("ETF公司行为.py")
            if _ca.exists():
                _r = _sp.run([sys.executable, str(_ca), "--json"],
                             capture_output=True, text=True, encoding="utf-8")
                if _r.returncode != 0:
                    print("⚠️ ETF公司行为 重建失败（回测会计层可能过期）：" + (_r.stderr or "")[:200])
        except Exception as _e:      # noqa: BLE001
            print("⚠️ ETF公司行为 重建异常：%s" % _e)
    latest = con.execute(f"SELECT max(trade_date) FROM read_parquet('{glob}')").fetchone()[0]
    broken = con.execute(f"""
        WITH x AS (SELECT ts_code, trade_date, close_adj,
                          lag(close_adj) OVER (PARTITION BY ts_code ORDER BY trade_date) p
                   FROM read_parquet('{glob}'))
        SELECT count(*) FROM x WHERE p IS NOT NULL AND p > 0 AND abs(close_adj/p - 1) > 0.25
             AND trade_date >= DATE '{start}'""").fetchone()[0]
    ledger = day_ledger(con, glob, start, time.strftime("%Y-%m-%d"))
    print(f"完成：新增 {added:,} 行 / 覆盖 {replaced:,} 行 / 因子修正 {fixes:,} 行（{n_need} 起事件）| "
          f"事实层最新日 {latest} | 失败标的 {n_fail_codes} | 窗口内断裂点 {broken} | "
          f"用时 {time.time() - t0:.0f}s")
    if fails:
        print("失败样例：", fails[:5])
    if events:
        keys = sorted(events)
        print(f"检出事件标的 {len(keys)} 只：{keys[:8]}{' …' if len(keys) > 8 else ''}")
    if a.json:
        print(json.dumps({
            "step": "etf", "window": {"start": start, "end": end},
            "codes": len(codes), "pulled": len(pulled), "added": added, "replaced": replaced,
            "events": n_events, "events_in_window": n_events_win,
            "events_applied": n_need, "rows_fixed": fixes,
            "failed_symbols": n_fail_codes, "fails": fails[:20], "latest": str(latest),
            "broken_points": broken, "ledger": ledger, "seconds": round(time.time() - t0, 1),
            "factor_mode": "off" if a.no_factor else "qfq_event",
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
