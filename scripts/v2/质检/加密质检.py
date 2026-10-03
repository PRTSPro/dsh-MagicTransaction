# -*- coding: utf-8 -*-
r"""
加密域质检（ducklake_crypto，2026-10-02 新增）
==============================================
与 A 股质检（`质检\run_all.py` 的 T1~T10）**并列成域**，不混进 T 系列：
加密 7×24、UTC 口径、独立源、独立 lake —— 塞进按交易日历设计的 T 检查里只会互相别扭。
但**契约完全同源**（照 T 系列的既有口径）：

    --json → {"verdict": "PASS|WARN|FAIL", "checks": [...], "failed": N, "notes": [...]}
    FAIL → 退出码 1（可作门禁）；WARN → 退出码 0 但列出

检查项（默认全离线；`--online` 才打网络）：

    C1 表齐备与非空          7 张表都在、且核心表有行
    C2 K 线唯一键             (symbol, freq, ts) 无重复
    C3 分钟连续性             完整 UTC 日恰 1440 根/标的（**当日不完整豁免**）
    C4 资金费结构             按**每标的间隔众数**判：众数 ∈ {1,2,4,8}h、日均次数 = 24/间隔；时间戳整分整秒
    C5 统计类内部一致         多空比 long+short≈1；主动买卖 ratio≈buy/sell
    C6 import_log 无积压      fail 计数（有 fail 即 WARN，提示重跑自愈）
    C7 水位新鲜度             相对**库内最新 K 线**（不相对"现在"——非整点/停更会误报）
    C8 抽样对拍（--online）   随机抽 1 个标的日，重拉源站逐位比 OHLCV

用法：
    python 加密质检.py                 # 离线全检（秒级）
    python 加密质检.py --online        # 加抽样对拍（需代理可达交易所）
    python 加密质检.py --json          # 机器接口（envelope schema=1）
    python 加密质检.py --symbols BTCUSDT,ETHUSDT   # 限定标的（缺省：库内全部）
"""
from __future__ import annotations

import os
import sys
import json
import time
import random
from datetime import datetime, timedelta, timezone

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from _cli import guard_argv                                              # noqa: E402
from lakedb import lake_attach                                           # noqa: E402

_KNOWN_FLAGS = ("--online", "--json", "--help", "--symbols", "--seed")
CMD = "加密质检"

#: 交易所只保留最近 30 天的那几张表（其"旧"不是缺陷）
RECENT_ONLY = ("open_interest", "long_short", "taker_ratio")
#: 水位滞后的容忍（小时）—— 按各表自身节奏给，不搞一刀切
LAG_LIMIT = {"kline": 3.0, "funding": 9.0, "open_interest": 3.0,
             "long_short": 3.0, "taker_ratio": 3.0,
             # kline 逐 freq 判据（2026-10-02 交付评估 B3/D4）：阈值按**更新节奏**给
             # （加密在日更里是每日一步 ⇒ 26h，与 `crypto status` 的缺省 cadence 同值），
             # 而不是按数据粒度给 3h —— 后者会在两次日更之间**必然误报**，
             # 长期误报会训练人忽略告警。
             "kline:1h": 26.0, "kline:1d": 26.0, "kline:1m@now": 26.0}


def out(s: str) -> None:
    print(s, file=sys.stderr, flush=True)


def connect():
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='F:/A-data/_tmp/duck_spill'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "crypto", ro=True, use=True)
    return con


class Report:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, cid: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


def q1(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()


# ---------------------------------------------------------------- C1 表齐备

def c1_tables(con, rep: Report) -> None:
    want = ["kline", "funding", "open_interest", "long_short", "taker_ratio",
            "symbol_meta", "import_log"]
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    missing = [t for t in want if t not in have]
    if missing:
        rep.add("C1", "表齐备与非空", "FAIL", f"缺表 {missing}（先跑 落地\\加密日更.py）")
        return
    empty = []
    for t in want:
        n = q1(con, f"SELECT count(*) FROM {t}")[0]
        if n == 0:
            empty.append(t)
    if empty:
        # 🔴 **空表判 FAIL，不判 WARN**（2026-10-02 全项目审查 TE-03 修）：
        # C1 的判据名就是"表齐备**与非空**" —— 表在但一行没有，与"没落地"没有区别，
        # 而 WARN 在门禁里**不使整体 rc≠0** ⇒ 整段数据缺失时门禁照样全绿。
        # 区分"尚未落地该数据集"是调用方的事；质检只该报事实：**这里没有数据**。
        rep.add("C1", "表齐备与非空", "FAIL",
                f"空表 {empty} —— 表在但零行（先跑 落地\\加密日更.py 落该数据集）")
    else:
        rep.add("C1", "表齐备与非空", "PASS", f"{len(want)} 张表均有数据")


# ---------------------------------------------------------------- C2 唯一键

def c2_unique(con, rep: Report) -> None:
    bad = []
    for tab, key in (("kline", "(symbol, freq, ts)"),
                     ("funding", "(symbol, funding_time)"),
                     ("open_interest", "(symbol, period, ts)"),
                     ("long_short", "(symbol, kind, period, ts)"),
                     ("taker_ratio", "(symbol, period, ts)")):
        n = q1(con, f"SELECT count(*) - count(DISTINCT {key}) FROM {tab}")[0]
        if n:
            bad.append(f"{tab} 重复 {n}")
    if bad:
        rep.add("C2", "唯一键无重复", "FAIL", "；".join(bad))
    else:
        rep.add("C2", "唯一键无重复", "PASS", "5 张时序表键唯一")


# ---------------------------------------------------------------- C3 分钟连续性

def c3_minute_continuity(con, rep: Report, symbols: list) -> None:
    # 完整 UTC 日应恰 1440 根；**当日不完整豁免**（还在走），首日不完整也豁免
    #
    # 🔴 **整天缺失也要看得见**（2026-10-02 交付评估 D4）：原判据只遍历**已存在**的
    # (标的,日) 组合 —— 把一整天挖掉，该组**直接不存在**，判据照样 PASS
    # （实测：挖掉 BTCUSDT 一天 → 组数 1820→1819、bad=0、verdict=PASS）。
    # 现补"期望日集合"判据：标的自身 [首日+1, 末日] 内、且 < 今日(UTC) 的每一天都必须存在。
    today = datetime.now(timezone.utc).date()
    rows = con.execute(
        "SELECT symbol, ts::DATE d, count(*) n FROM kline WHERE freq='1m' "
        "AND (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1,2 ORDER BY 1,2",
        [symbols, symbols]).fetchall()
    if not rows:
        rep.add("C3", "分钟连续性", "SKIP", "无 1m 数据")
        return
    first_day = min(r[1] for r in rows)
    bad = [(r[0], str(r[1]), r[2]) for r in rows
           if r[2] != 1440 and r[1] != today and r[1] != first_day]
    missing = con.execute(
        f"""
        WITH span AS (
          SELECT symbol, min(ts::DATE) d0, max(ts::DATE) d1 FROM kline
          WHERE freq='1m' AND (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1
        ), expect AS (
          SELECT symbol, CAST(unnest(generate_series(
                     CAST(d0 + INTERVAL 1 DAY AS TIMESTAMP),
                     CAST(d1 AS TIMESTAMP), INTERVAL 1 DAY)) AS DATE) d
          FROM span
        ), have AS (
          SELECT DISTINCT symbol, ts::DATE d FROM kline WHERE freq='1m'
        )
        SELECT e.symbol, e.d FROM expect e
        LEFT JOIN have h ON h.symbol = e.symbol AND h.d = e.d
        WHERE h.d IS NULL AND e.d < DATE '{today}'
        ORDER BY 1, 2 LIMIT 5
        """, [symbols, symbols]).fetchall()
    if missing:
        rep.add("C3", "分钟连续性", "FAIL",
                f"**整天缺失** {len(missing)} 个（例：{missing[:3]}）；"
                f"不足 1440 根的 {len(bad)} 个（例：{bad[:3]}）")
    elif bad:
        rep.add("C3", "分钟连续性", "FAIL",
                f"{len(bad)} 个(标的,日)不足 1440 根，例：{bad[:3]}")
    else:
        rep.add("C3", "分钟连续性", "PASS",
                f"{len(rows)} 个(标的,日)组合，除首日与当日外均为 1440 根，无整天缺失")


# ---------------------------------------------------------------- C4 资金费结构

def c4_funding(con, rep: Report) -> None:
    """资金费结构。

    🔴 **不能写死 {0,8,16}**（2026-10-02 扩库后实测修正）：Binance 会在高波动期把
    某些合约的资金费周期从 8h 调成 4h。实测 20 只里 3 只（ENAUSDT/MOVRUSDT/TAOUSDT）
    是 `[0,4,8,12,16,20]`、一天 6 次 —— **这是真实市场规则，不是数据错误**。
    首版按 {0,8,16} 判，把合法的 4h 合约判成 FAIL（假阳性）。

    正确判据 = **同一标的内部间隔一致** 且 间隔 ∈ {1,2,4,8}h（Binance 支持的周期），
    日均次数 = 24/间隔。**按标的判**，不按全局小时集合判。
    """
    n = q1(con, "SELECT count(*) FROM funding")[0]
    if n == 0:
        rep.add("C4", "资金费结构", "SKIP", "funding 为空")
        return
    ms = q1(con, "SELECT count(*) FROM funding WHERE "
                 "date_part('minute', funding_time) <> 0 "
                 "OR date_part('second', funding_time) <> 0")[0]
    # 每个标的：间隔集合 + 日均次数
    #
    # 🔴 **日均判据只看"完整日"**（2026-10-02 交付评估）：当日（UTC）还没走完，
    # 结算次数天然不足 —— 实测 LTCUSDT 只有 3 天数据时 `8/3=2.67` 被判 FAIL，
    # 而它只是"最后一天 16:00 那次结算发生在日更之后"（日更跑在 15:2x UTC）。
    # 这不是数据错误，是判据把"未走完的当日"算进了分母。
    _today = datetime.now(timezone.utc).date()
    rows = con.execute(f"""
        WITH g AS (
          SELECT symbol, funding_time,
                 date_diff('minute', lag(funding_time) OVER w, funding_time) / 60.0 AS gap_h
          FROM funding WINDOW w AS (PARTITION BY symbol ORDER BY funding_time)
        )
        SELECT symbol,
               list_sort(list_distinct(list(gap_h))) gaps,
               count(*) FILTER (WHERE gap_h IS NOT NULL) n_gap,
               count(*) n,
               count(DISTINCT funding_time::DATE) n_days,
               count(*) FILTER (WHERE funding_time::DATE < DATE '{_today}') n_full,
               count(DISTINCT funding_time::DATE)
                   FILTER (WHERE funding_time::DATE < DATE '{_today}') nd_full
        FROM g GROUP BY 1 ORDER BY 1
    """).fetchall()
    bad, summary = [], []
    for sym, gaps, _n_gap, _cnt, _nd, n_full, nd_full in rows:
        # 上线首日/周期切换会留下 1 次"异形"间隔（实测每只 1 次）→ 取**众数**判周期
        hist = con.execute("""
            WITH g AS (
              SELECT date_diff('minute', lag(funding_time) OVER w, funding_time) / 60.0 AS gap_h
              FROM funding WHERE symbol=? WINDOW w AS (PARTITION BY symbol ORDER BY funding_time)
            ) SELECT gap_h, count(*) c FROM g WHERE gap_h IS NOT NULL
            GROUP BY 1 ORDER BY c DESC LIMIT 1
        """, [sym]).fetchone()
        mode_gap = hist[0] if hist else None
        if mode_gap not in (1.0, 2.0, 4.0, 8.0):
            bad.append(f"{sym} 主间隔 {mode_gap}h 不在 {{1,2,4,8}}")
            continue
        # 间隔种类应 ≤2（主周期 + 至多 1 次切换残留）
        if len(gaps) > 2:
            bad.append(f"{sym} 间隔种类过多 {gaps}")
            continue
        # 日均：**只用完整日**（排除未走完的当日）；若一只标的只有今天的数据则跳过
        # 这条判据（间隔结构判据仍然生效）—— 否则新接入的标的必然假 FAIL。
        if nd_full == 0:
            summary.append(f"{mode_gap:g}")
            continue
        per_day = n_full / nd_full
        want = 24.0 / mode_gap
        if abs(per_day - want) > 0.05:
            bad.append(f"{sym} 完整日日均 {per_day:.2f} 次 ≠ 24/{mode_gap:g}={want:g}")
        summary.append(f"{mode_gap:g}")
    if ms or bad:
        rep.add("C4", "资金费结构", "FAIL",
                f"毫秒抖动 {ms} 条；异常 {bad[:3]}")
    else:
        from collections import Counter
        c = Counter(summary)
        dist = "／".join(f"{k}h 周期 {v} 只" for k, v in sorted(c.items(), key=lambda x: float(x[0])))
        rep.add("C4", "资金费结构", "PASS",
                f"{n} 条 / {len(rows)} 只；{dist}；无毫秒抖动，间隔与日均自洽")


# ---------------------------------------------------------------- C5 统计类内部一致

def c5_internal(con, rep: Report) -> None:
    msgs, fails = [], []
    if q1(con, "SELECT count(*) FROM long_short")[0]:
        d = q1(con, "SELECT max(abs(long_account + short_account - 1)) FROM long_short")[0] or 0
        msgs.append(f"多空比偏离 {d:.2e}")
        # 阈值 2e-4：交易所给的是 **4 位小数**（实测 long=0.5173 / short=0.4828 → 和=1.0001），
        # 舍入本身就带 1e-4 量级误差。首版用 1e-6 判，把源的正常舍入当成了错（假阳性）。
        if d > 2e-4:
            fails.append(f"long+short 偏离 {d}（超 4 位小数舍入量级）")
    if q1(con, "SELECT count(*) FROM taker_ratio")[0]:
        d = q1(con, "SELECT max(abs(buy_sell_ratio - buy_vol/nullif(sell_vol,0))) "
                    "FROM taker_ratio")[0] or 0
        msgs.append(f"主动买卖偏离 {d:.2e}")
        if d > 1e-3:
            fails.append(f"ratio 与 buy/sell 偏离 {d}")
    if not msgs:
        rep.add("C5", "统计类内部一致", "SKIP", "无统计类数据")
    elif fails:
        rep.add("C5", "统计类内部一致", "FAIL", "；".join(fails))
    else:
        rep.add("C5", "统计类内部一致", "PASS", "；".join(msgs))


# ---------------------------------------------------------------- C6 import_log

def c6_import_log(con, rep: Report) -> None:
    """import_log 积压判读。

    ⚠️ **`partial` 是正常的、不算积压**：它是「未走完的当日」的标记
    （2026-10-02 审查修：原先当日记 ok ⇒ 尾段永不重取）。下次运行仍在 todo 里，
    做 tail-refresh —— 所以它必须显示出来，但不能判 WARN。
    """
    ok, fail, part = q1(con, "SELECT count(*) FILTER (WHERE status='ok'), "
                            "count(*) FILTER (WHERE status='fail'), "
                            "count(*) FILTER (WHERE status='partial') FROM import_log")
    tail = f"ok={ok} fail={fail} partial={part}"
    if fail:
        rep.add("C6", "import_log 无积压", "WARN",
                f"{tail} —— 重跑 `加密日更.py` 会自愈补做失败项")
    else:
        rep.add("C6", "import_log 无积压", "PASS",
                f"{tail}（partial = 未走完的当日，下次运行自动 tail-refresh）")


# ---------------------------------------------------------------- C7 水位新鲜度

def c7_freshness(con, rep: Report) -> None:
    """水位新鲜度。

    🔴 **kline 逐 freq 都要看**（2026-10-02 交付评估 B3/D4）：原判据只用
    `max(ts) WHERE freq='1m'` 当基准、且 **kline 自身不在被检列表** ——
    1h 停更时（实测停在建库日、700+ 天）1d 的当日 bar 仍在推进 ⇒ **全绿**。
    现补两条：
      ① 各 freq 相对 **1m**（日更主力）的滞后 ≤ 26h（`KLINE_CADENCE_H`）——
         抓"某一档停更"；1d 的 bar 时刻是当日 00:00，相对 1m 天然 <24h，不会误报；
      ② 1m 自身相对 **now** 的滞后 ≤ 26h —— 抓"整体停更"（与 `crypto status`
         的 cadence 同值；日更不是连续跑，阈值必须按更新节奏给，否则天天误报）。
    """
    base = q1(con, "SELECT max(ts) FROM kline WHERE freq='1m'")[0]
    if base is None:
        rep.add("C7", "水位新鲜度", "FAIL", "kline 无 1m 数据")
        return
    lags = {}
    for tab, col in (("funding", "funding_time"), ("open_interest", "ts"),
                     ("long_short", "ts"), ("taker_ratio", "ts")):
        v = q1(con, f"SELECT date_diff('minute', max({col}), CAST(? AS TIMESTAMP))/60.0 "
                    f"FROM {tab}", [base])[0]
        if v is not None:
            lags[tab] = float(v)
    # ① kline 各 freq 相对 1m 的滞后
    for f in ("1h", "1d"):
        mx = q1(con, "SELECT max(ts) FROM kline WHERE freq=?", [f])[0]
        if mx is not None:
            lags[f"kline:{f}"] = float(
                q1(con, "SELECT date_diff('minute', CAST(? AS TIMESTAMP), CAST(? AS TIMESTAMP))/60.0",
                   [mx, base])[0])
    # ② 1m 自身相对 now（宽松阈值：按日更节奏）
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lags["kline:1m@now"] = (now - base).total_seconds() / 3600.0
    # 以**库内最新 K 线**为基准，不用"现在"—— 加密虽 7×24，但日更不是连续跑，
    # 拿 now 当基准会在两次日更之间必然误报（② 用单独的宽松阈值处理这一点）
    stale = {k: round(v, 2) for k, v in lags.items() if v > LAG_LIMIT.get(k, 3.0)}
    if stale:
        rep.add("C7", "水位新鲜度", "FAIL",
                f"相对 K 线 {base} 滞后超限：{stale}（限 {LAG_LIMIT}）")
    else:
        rep.add("C7", "水位新鲜度", "PASS",
                f"基准 {base}；滞后 { {k: round(v, 1) for k, v in lags.items()} }")


# ---------------------------------------------------------------- C8 抽样对拍

def c8_online(con, rep: Report, symbols: list, seed: int) -> None:
    try:
        import _cryptosrc as CS
    except Exception as e:                                    # noqa: BLE001
        rep.add("C8", "抽样对拍", "SKIP", f"无法导入 _cryptosrc：{e}")
        return
    http = CS.HttpClient(budget_s=120.0, pause=0.1)
    # 抽一个(标的, 完整日)组合
    today = datetime.now(timezone.utc).date()
    rows = con.execute(
        "SELECT symbol, ts::DATE d FROM kline WHERE freq='1m' AND ts::DATE < ? "
        "AND (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1,2 "
        "HAVING count(*) = 1440 ORDER BY 1,2", [today, symbols, symbols]).fetchall()
    if not rows:
        rep.add("C8", "抽样对拍", "SKIP",
                "没有完整日可抽（库内无 1440 根的 1m 日）—— 该判据本次**未验**")
        return
    sym, day = random.Random(seed).choice(rows)
    s = datetime(day.year, day.month, day.day)
    try:
        api = CS.binance_klines(http, sym, "1m", s, s + timedelta(days=1) - timedelta(seconds=1),
                                market="um", limit=1500)
    except Exception as e:                                    # noqa: BLE001
        rep.add("C8", "抽样对拍", "WARN",
                f"源站不可达（{str(e)[:80]}）—— 检查代理 {CS.DEFAULT_PROXY}")
        return
    got = con.execute(
        "SELECT ts, open, high, low, close, volume, quote_volume, trades, "
        "taker_buy_volume, taker_buy_quote_volume FROM kline "
        "WHERE symbol=? AND freq='1m' AND ts>=? AND ts<? ORDER BY ts",
        [sym, s, s + timedelta(days=1)]).fetchall()
    if len(api) != len(got):
        rep.add("C8", "抽样对拍", "FAIL", f"{sym} {day} 行数不符：API {len(api)} vs 库 {len(got)}")
        return
    diffs = [i for i, (a, g) in enumerate(zip(api, got))
             if a[0] != g[0] or int(a[7]) != int(g[7])
             or any(abs(a[j] - g[j]) > 0 for j in (1, 2, 3, 4, 5, 6, 8, 9))]
    if diffs:
        i = diffs[0]
        rep.add("C8", "抽样对拍", "FAIL",
                f"{sym} {day} {len(diffs)} 行不一致，首处 idx={i}：API={api[i]} 库={got[i]}")
    else:
        rep.add("C8", "抽样对拍", "PASS", f"{sym} {day} {len(api)} 行逐位一致")


# ---------------------------------------------------------------- main

def main(argv: list) -> int:
    as_json = "--json" in argv
    online = "--online" in argv
    symbols: list = []
    seed = 20261002
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--symbols":
            symbols = [x.strip().upper() for x in argv[i + 1].split(",") if x.strip()]
            i += 2
            continue
        if a == "--seed":
            seed = int(argv[i + 1])
            i += 2
            continue
        i += 1

    t0 = time.time()
    rep = Report()
    out("加密域质检（ducklake_crypto，UTC 口径）")
    try:
        con = connect()
    except Exception as e:                                    # noqa: BLE001
        rep.add("C0", "库可挂载", "FAIL", str(e)[:200])
        emit(as_json, rep, t0)
        return 1
    c1_tables(con, rep)
    c2_unique(con, rep)
    c3_minute_continuity(con, rep, symbols)
    c4_funding(con, rep)
    c5_internal(con, rep)
    c6_import_log(con, rep)
    c7_freshness(con, rep)
    if online:
        c8_online(con, rep, symbols, seed)
    else:
        rep.add("C8", "抽样对拍", "SKIP", "未加 --online（离线模式不打网络）")
    con.close()
    return emit(as_json, rep, t0)


def emit(as_json: bool, rep: Report, t0: float) -> int:
    rc = 1 if rep.failed else 0
    notes = [f"{c['id']} {c['name']}: {c['detail']}"
             for c in rep.checks if c["status"] in ("FAIL", "WARN")]
    # 🔴 **把 SKIP 数摆出来**（2026-10-02 全项目审查 TE-03 修）：
    # `C8`（唯一能与交易所真值对拍的判据）在**门禁里恒 SKIP** —— 门禁不传 `--online`
    # （离线是设计）。原先汇总行只报 FAIL/WARN，读者会以为 8 条判据**都验过了**。
    # 显式报 SKIP 数 + 提示，让"没验"与"验过且通过"在输出里长得不一样。
    _skip = sum(1 for c in rep.checks if c["status"] == "SKIP")
    out(f"结论 {rep.verdict}（FAIL {rep.failed} / WARN {rep.warned} / SKIP {_skip}）"
        f" 耗时 {time.time() - t0:.1f}s")
    if _skip:
        out(f"  ⚠️ {_skip} 条判据**本次未验**（多为需 --online 的抽样对拍）—— "
            f"离线通过 ≠ 全验通过")
    if as_json:
        # 照 T 系列契约：{verdict, notes}；额外给 checks 便于逐项判读
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": CMD,
                          "data": {"verdict": rep.verdict, "checks": rep.checks,
                                   "failed": rep.failed, "warned": rep.warned,
                                   "notes": notes},
                          "elapsed_s": round(time.time() - t0, 1)}, default=str), flush=True)
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__,
               value_flags=("--symbols", "--seed"), command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
