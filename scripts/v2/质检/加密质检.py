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
    C4 资金费结构             结构层判 FAIL：间隔众数 ∈ {1,2,4,8}h、时间戳整分整秒、间隔整小时；
                              种类>1（周期切换残留）/ 次数异常日 / >24h 空洞 ⇒ 只记 WARN
                              （2026-10-03 重定：旧判据「间隔种类 ≤2」实测是**假阳性**，
                               源站对拍证明那些 3h/6h 间隔与长空洞都是交易所行为，见 funding_structure）
    C5 统计类内部一致         多空比 long+short≈1；主动买卖 ratio≈buy/sell
    C6 import_log 无积压      fail 计数（有 fail 即 WARN，提示重跑自愈）
    C7 水位新鲜度             相对**库内最新 K 线**（不相对"现在"——非整点/停更会误报）
                              + **逐 freq 标的覆盖**（覆盖 X/Y 只；多数标的落后于该 freq
                                水位 ⇒ WARN —— 2026-10-03 review CD-CR-04）
    C8 抽样对拍（--online）   ① 随机抽 1 个标的日，重拉源站逐位比 OHLCV
                              ② **资金费集合对拍**（2026-10-03 新增）：抽 2 只标的的随机
                                30 天窗口，源站 vs 库内按时刻**集合逐位比** —— 离线判据
                                分不清"交易所切换周期"与"我们丢条"，只有这条能发现缺条

用法：
    python 加密质检.py                 # 离线全检（秒级）
    python 加密质检.py --online        # 加抽样对拍（需代理可达交易所）
    python 加密质检.py --json          # 机器接口（envelope schema=1）
    python 加密质检.py --symbols BTCUSDT,ETHUSDT   # 限定标的（缺省：库内全部）
    python 加密质检.py --online --funding-xcheck 5 # 资金费对拍抽样只数（缺省 2）
    python 加密质检.py --selftest      # 离线判据自证（C7 覆盖 / C4 资金费结构，不连库）
"""
from __future__ import annotations

import os
import sys
import json
import time
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from _cli import guard_argv                                              # noqa: E402
from lakedb import lake_attach                                           # noqa: E402

_KNOWN_FLAGS = ("--online", "--json", "--help", "--symbols", "--seed", "--selftest",
                "--funding-xcheck")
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
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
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
    # 🔴 2026-10-05 review：fingerprint_log（2026-10-04 新增的内容指纹账本）原先不在表齐备判据里
    want = ["kline", "funding", "open_interest", "long_short", "taker_ratio",
            "symbol_meta", "import_log", "fingerprint_log"]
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


# ---------------------------------------------------------------- C3 周期连续性

#: 各周期**一个完整 UTC 日**应有的根数（7×24，无休市）—— C3 的期望值表。
BARS_PER_DAY = {"1m": 1440, "5m": 288, "15m": 96, "30m": 48, "1h": 24, "1d": 1}


def c3_minute_continuity(con, rep: Report, symbols: list) -> None:
    r"""**逐周期**的日完整性。

    🔴 **为什么从"只查 1m"扩成"逐周期"**（2026-10-04 实盘保真轮）：原判据只看 `freq='1m'`，
    而 1m 当时只有 21 只 —— 于是**528 只的 1h/1d 没有任何日级看门狗**。实测后果：
    `2026-10-03` 有 **484 只 1h 只落了 4 根**（00:00~03:59）、它们的 1d 蜡烛就只覆盖这 4 小时
    （WLDUSDT 的 1d 量比同日 1m 汇总少 **683%**），而当时三处看门狗（C3 只查 1m / C7 只看水位）
    **全都看不见**。1h/1d 恰恰是横截面策略的主力粒度 ⇒ 这个盲区会直接进信号。

    判据分三档（与账本对齐，避免"每天 00:00~07:00 UTC 必然假红"）：
      · `partial` / `fail` ⇒ WARN（账本自己说了没落全，日更会重取）
      · `ok` 或**账本无此行** ⇒ FAIL（真缺口）
      · 当日（UTC 未走完）与各标的**首日**豁免
    """
    today = datetime.now(timezone.utc).date()
    led = {(r[0], r[1], r[2]): r[3] for r in con.execute(
        "SELECT symbol, freq, trade_date, status FROM import_log "
        "WHERE dataset='kline'").fetchall()}

    def pending(sym, freq, d) -> bool:
        return led.get((sym, freq, d)) in ("partial", "fail")

    rows = con.execute(
        "SELECT symbol, freq, ts::DATE d, count(*) n FROM kline "
        "WHERE (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1,2,3 ORDER BY 1,2,3",
        [symbols, symbols]).fetchall()
    if not rows:
        rep.add("C3", "周期连续性", "SKIP", "无 K 线数据")
        return
    by_freq: dict = defaultdict(list)
    for sym, f, d, n in rows:
        by_freq[f].append((sym, d, n))

    bad_real, bad_pending, miss_real, miss_pending = [], [], [], []
    for freq, rs in sorted(by_freq.items()):
        want = BARS_PER_DAY.get(freq)
        if want is None:
            continue                                     # 未知周期（新增粒度）留给人工确认
        # ⚠️ **首日豁免必须逐标的**（首版写成"全库首日"⇒ 上线日晚于 2024-10-02 的标的
        # 全部被误判成"根数不足"：实测列出 0GUSDT 2025-09-17 只有 9 根 —— 那正是它的上线日，
        # 交易所当天本来就只有半天数据）。判据：该 (标的,周期) 的**自身首日**。
        first_day_of = {}
        for sym, d, _ in rs:
            if sym not in first_day_of or d < first_day_of[sym]:
                first_day_of[sym] = d
        for sym, d, n in rs:
            if n == want or d == today or d == first_day_of[sym]:
                continue
            item = (sym, freq, str(d), n)
            (bad_pending if pending(sym, freq, d) else bad_real).append(item)
        # 整天缺失：标的自身跨度内、且 < 今日的每一天都必须存在
        miss = con.execute(
            f"""
            WITH span AS (
              SELECT symbol, min(ts::DATE) d0, max(ts::DATE) d1 FROM kline
              WHERE freq='{freq}' AND (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1
            ), expect AS (
              SELECT symbol, CAST(unnest(generate_series(
                         CAST(d0 + INTERVAL 1 DAY AS TIMESTAMP),
                         CAST(d1 AS TIMESTAMP), INTERVAL 1 DAY)) AS DATE) d
              FROM span
            ), have AS (
              SELECT DISTINCT symbol, ts::DATE d FROM kline WHERE freq='{freq}'
            )
            SELECT e.symbol, e.d FROM expect e
            LEFT JOIN have h ON h.symbol = e.symbol AND h.d = e.d
            WHERE h.d IS NULL AND e.d < DATE '{today}'
            ORDER BY 1, 2
            """, [symbols, symbols]).fetchall()
        for s, d in miss:
            (miss_pending if pending(s, freq, d) else miss_real).append((s, freq, str(d)))

    # 🔴 2026-10-05 review CRYPTO-DATA-03：1d 的 want == 1 ⇒ n == want 恒真，「根数不足」
    # 对 1d 永不触发（被截断成 4 小时的 1d 蜡烛同样是 1 根）。补一条**独立对照**：
    # 某日 1h 满 24 根时，该日 1d 的量必须与 1h 合计一致（容忍 10%）。
    # 阈值实测：0.99 ⇒ 65 例（全为 2024-10-28 的 1%~2% 源侧差，属噪声）；
    #          0.90 ⇒ 2 例（同为该日 0.977/0.983）⇒ 取 0.90 只抓量级性截断。
    d1_trunc = con.execute(
        "WITH h AS (SELECT symbol, ts::DATE d, count(*) n, sum(volume) v FROM kline "
        "WHERE freq='1h' GROUP BY 1,2 HAVING count(*)=24) "
        "SELECT k.symbol, k.ts::DATE d, k.volume, h.v FROM kline k "
        "JOIN h ON h.symbol = k.symbol AND h.d = k.ts::DATE "
        "WHERE k.freq='1d' AND k.volume < h.v * 0.90 ORDER BY 1,2 LIMIT 5").fetchall()
    try:
        d1_late = con.execute(
            "WITH s AS (SELECT symbol, CAST(min(ts) AS DATE) d0 FROM kline "
            "WHERE freq='1d' GROUP BY 1), "
            "m AS (SELECT symbol, try_cast(onboard_date AS DATE) ob FROM symbol_meta) "
            "SELECT count(*) FROM s JOIN m USING(symbol) "
            "WHERE m.ob IS NOT NULL AND s.d0 > m.ob + INTERVAL 30 DAY").fetchone()[0]
    except Exception:  # noqa: BLE001
        d1_late = 0

    if miss_real or bad_real or d1_trunc:
        det = []
        if miss_real:
            det.append(f"**整天缺失（账本无据/ok）** {len(miss_real)} 个（例：{miss_real[:3]}）")
        if bad_real:
            det.append(f"**根数不足（账本 ok/无据）** {len(bad_real)} 个（例：{bad_real[:3]}）")
        if d1_trunc:
            det.append(f"**1d 量级截断** {len(d1_trunc)} 例（该日 1h 满 24 根而 1d 量 < 90% 1h 合计；例：{d1_trunc[:2]}）")
        if bad_pending or miss_pending:
            det.append(f"另有已知未落全 {len(bad_pending) + len(miss_pending)} 个"
                       f"（账本 partial/fail，重跑日更自愈；例：{(bad_pending or miss_pending)[:2]}）")
        rep.add("C3", "周期连续性", "FAIL", "；".join(det))
    elif bad_pending or miss_pending:
        rep.add("C3", "周期连续性", "WARN",
                f"已知未落全 {len(bad_pending) + len(miss_pending)} 个(标的,周期,日)"
                f"（账本 partial/fail ⇒ 日更会重取；例：{(bad_pending or miss_pending)[:3]}）")
    else:
        detail = "，".join(f"{f} {len(rs)} 组/{BARS_PER_DAY[f]} 根"
                          for f, rs in sorted(by_freq.items()) if f in BARS_PER_DAY)
        rep.add("C3", "周期连续性", "PASS",
                f"逐周期日完整性：{detail}；除首日与当日外均满根、无整天缺失"
                + (f"；1d 起点晚于上线日>30 天：{d1_late} 只（源侧限制，非丢数，仅信息）"
                   if d1_late else ""))


# ---------------------------------------------------------------- C4 资金费结构

#: Binance 支持的**合法结算周期**（小时）—— 只判这个集合，不判"种类数"
LEGAL_FUNDING_INTERVALS = (1.0, 2.0, 4.0, 8.0)


def funding_structure(series: list, today) -> dict:
    """纯函数：**单只标的**的资金费结构判定（不连库；C4 与 `--selftest` 共用）。

    `series` = `[(funding_time(datetime), gap_minutes(int|None)), …]`，按时间升序，首条 gap=None。

    **结构层（判 FAIL —— 这两类一定是数据/时钟问题）**
      ① 间隔众数 ∈ {1,2,4,8}h（Binance 的四个合法周期；**不写死 {0,8,16}** —— 2026-10-02
         实测 ENA/MOVR/TAO 是 4h 合约，首版按 {0,8,16} 判出过假阳性）
      ② 所有间隔都是整小时（`gap % 60 == 0`）

    **观测层（只记事实、不判 FAIL —— 实测为交易所行为）**
      ③ 间隔种类 > 1：Binance 在高波动期把合约切成**每小时**结算，之后又切回 4h/8h，
         切换处会留下 **3h / 6h / 2h 一类"残留"间隔**；
      ④ "次数异常日"：该日结算次数与该日间隔众数不自洽（切换日必然如此）；
      ⑤ `>24h` 空洞：合约暂停/摘牌期 —— **源站同为空**。

    🔴 **为什么 ③④⑤ 不能判 FAIL**（2026-10-03 实测，三条证据）：
      · 旧判据是「间隔种类 ≤2（主周期 + 至多 1 次切换残留）」⇒ 实测 3 只 FAIL
        （1000XECUSDT 种类 `[1,3,4,8]`、ACEUSDT `[1,2,4,8]`、ALICEUSDT `[1,4,8]`）；
      · **源站对拍**证明数据没错：1000XECUSDT 2026-07-22 21:00 → 07-23 00:00 那处 3h 间隔，
        `/fapi/v1/fundingRate` **同样没有 22:00 / 23:00 两条**（交易所就没结）；
        另抽 17 个异常窗口（含 BNTUSDT 834 天、RIFUSDT 150 天两处"空洞"）**全部一致**；
        BTC/ETH/1000XEC 三只**全史**逐条对拍 0 差异 —— 缺口只存在于离线判据的想象里；
      · 真"缺条"只能靠 **C8 `--online` 的资金费对拍**（集合逐位比）发现 —— 离线判据
        分不清"缺条"与"切周期"：8h 日程上缺一条表现为 16h 间隔，与切换残留**长得一样**。
    """
    gaps = [gm for _, gm in series[1:] if gm is not None]
    res = {"problems": [], "kinds": [], "mode_h": None, "n": len(series),
           "n_bad_days": 0, "bad_day_samples": [], "holes": []}
    if not gaps:
        return res
    mode_m = Counter(gaps).most_common(1)[0][0]
    res["mode_h"] = mode_m / 60.0
    if mode_m / 60.0 not in LEGAL_FUNDING_INTERVALS:
        res["problems"].append(f"间隔众数 {mode_m / 60:g}h ∉ {{1,2,4,8}}")
    odd = sorted({round(gm / 60.0, 3) for gm in gaps if gm % 60})
    if odd:
        res["problems"].append(f"非整小时间隔 {odd[:3]}")
    res["kinds"] = sorted({round(gm / 60.0, 3) for gm in gaps})
    res["holes"] = [(t, gm) for t, gm in series[1:] if gm is not None and gm > 24 * 60]
    # 次数异常日：期望 = 24/该日间隔众数，容差 max(0.5, 25%)；
    # 跳过「序列首日 / 序列末日（两端天然是半天）/ 当日（UTC 未走完）/
    #       紧邻 >24h 空洞的日子（停牌·摘牌边界）」
    per_day: dict = defaultdict(list)
    for t, gm in series[1:]:
        per_day[t.date()].append(gm)
    n_of_day = Counter(t.date() for t, _ in series)
    first_day, last_day = min(n_of_day), max(n_of_day)
    hole_days = {t.date() for t, _ in res["holes"]}
    for d, gl in sorted(per_day.items()):
        if d >= today or d in (first_day, last_day) or d in hole_days:
            continue
        g = Counter(gl).most_common(1)[0][0] / 60.0
        if g not in LEGAL_FUNDING_INTERVALS:
            continue
        exp = 24.0 / g
        if abs(n_of_day[d] - exp) > max(0.5, 0.25 * exp):
            res["n_bad_days"] += 1
            if len(res["bad_day_samples"]) < 2:
                res["bad_day_samples"].append(f"{d} n={n_of_day[d]}/期望{exp:g}")
    return res


def c4_funding(con, rep: Report) -> None:
    """资金费结构（离线）。判据、以及"为什么观测层不判 FAIL"见 `funding_structure`。"""
    n = q1(con, "SELECT count(*) FROM funding")[0]
    if n == 0:
        rep.add("C4", "资金费结构", "SKIP", "funding 为空")
        return
    ms = q1(con, "SELECT count(*) FROM funding WHERE "
                 "date_part('minute', funding_time) <> 0 "
                 "OR date_part('second', funding_time) <> 0")[0]
    today = datetime.now(timezone.utc).date()
    rows = con.execute("""
        SELECT symbol, funding_time,
               date_diff('minute', lag(funding_time) OVER w, funding_time) AS gap_m
        FROM funding WINDOW w AS (PARTITION BY symbol ORDER BY funding_time)
        ORDER BY symbol, funding_time
    """).fetchall()
    series: dict = defaultdict(list)
    for sym, t, gm in rows:
        series[sym].append((t, gm))
    viol, switch_syms, n_bad, holes, dist = [], [], 0, [], Counter()
    for sym, s in sorted(series.items()):
        r = funding_structure(s, today)
        if r["mode_h"] is not None:
            dist[f"{r['mode_h']:g}"] += 1
        if r["problems"]:
            viol.append(f"{sym} {'；'.join(r['problems'])}")
            continue
        if len(r["kinds"]) > 1:
            switch_syms.append(sym)
        n_bad += r["n_bad_days"]
        holes += [(sym,) + h for h in r["holes"]]
    dist_s = "／".join(f"{k}h 周期 {v} 只"
                      for k, v in sorted(dist.items(), key=lambda x: float(x[0])))
    if ms or viol:
        det = []
        if ms:
            det.append(f"毫秒/秒抖动 {ms} 条")
        if viol:
            det.append(f"结构非法 {len(viol)} 只：{viol[:3]}")
        rep.add("C4", "资金费结构", "FAIL", "；".join(det))
        return
    if switch_syms or n_bad or holes:
        extra = []
        if switch_syms:
            extra.append(f"周期切换残留 {len(switch_syms)} 只（种类>1，如 {switch_syms[:3]}）")
        if n_bad:
            extra.append(f"次数异常日 {n_bad} 天")
        if holes:
            extra.append(">24h 空洞 " + "、".join(
                f"{s} {t.date()}({gm / 1440:.0f} 天)" for s, t, gm in holes))
        rep.add("C4", "资金费结构", "WARN",
                f"{n} 条 / {len(series)} 只；{dist_s}；" + "；".join(extra)
                + " —— 离线分不清「交易所切周期」与「我们丢条」，用 `--online` 资金费对拍核实"
                  "（2026-10-03 抽验：3 只全史 + 17 窗口零差异）")
    else:
        rep.add("C4", "资金费结构", "PASS",
                f"{n} 条 / {len(series)} 只；{dist_s}；整分整秒、间隔自洽、无切换残留")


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
        # 🔴 2026-10-05 review CRYPTO-DATA-01：原文案称「重跑日更会自愈补做失败项」，
        # 而 todo 只在 --start/--end 窗口内（缺省 [今天-2,今天] × 10 只缺省标的 × 3 缺省周期）
        # ⇒ 实测 906,684 条 fail 里只有 351 条落在窗口内、且与缺省标的交集为 0 ⇒ 缺省日更可
        # 重取 0 条；另 735,706 条（81%）在 symbol_meta.onboard_date 之前 ⇒ 结构性不可愈。
        try:
            pre = q1(con, "SELECT count(*) FROM import_log i JOIN symbol_meta m USING(symbol) "
                          "WHERE i.status='fail' AND m.onboard_date IS NOT NULL "
                          "AND i.trade_date < CAST(m.onboard_date AS DATE)")[0]
        except Exception:  # noqa: BLE001
            pre = 0
        rep.add("C6", "import_log 无积压", "WARN",
                f"{tail} —— fail 中 **{pre} 条在上市日之前（结构性不可愈）**；缺省日更只覆盖"
                f"[今天-2,今天]×10 只×3 周期 ⇒ 窗口外的 fail 不会被自动重取，要重取须显式"
                f" --start/--end / --force-days / --full；partial = 未走完的当日，下次自动 tail-refresh")
    else:
        rep.add("C6", "import_log 无积压", "PASS",
                f"{tail}（partial = 未走完的当日，下次运行自动 tail-refresh）")


# ---------------------------------------------------------------- C7 标的覆盖

#: 覆盖判据的"同批次"容差（小时）—— 2026-10-03 review CD-CR-04。
#: 取值理由（实测）：日更是一天一步（步长 24h），而**同一批次内**不同标的的最后 ts
#: 散布远小于 6h —— 1h 档实测 322 只停在 07:00、185 只停在 08:00（单次日更跨过了整点
#: 边界），1m 档实测 00:02/00:03/00:04/00:05 四组（散布 3 分钟）。取 6h：
#:   · 远大于批内散布 ⇒ 不把"同批次抖动"误报成落后；
#:   · 远小于一个更新周期（26h）⇒ "整批都没被覆盖"必报（1h/1d 实测落后 16~24h）。
COVER_TOL_H = 6.0
#: 落后标的占比超过这个值即 WARN（"多数标的没跟上"）。
#: 为什么判 WARN 而不是 FAIL：加密日更**缺省只覆盖 10 只**（+ 资金费覆盖的 20 只）
#: ⇒ "多数标的落后"在现况下是**已知设计**，判 FAIL 会让门禁**恒红** —— 长期误报会
#: 训练人忽略告警（AGENTS.md 里加密 status 的 2h/3h 阈值就是反例）。
#: 本判据的职责是"把事实**可见**"（覆盖 X/Y 只）；真正的数据损坏（整档停更 / 缺整日）
#: 由 C3 与 C7① 的 26h 滞后判 FAIL。
COVER_WARN_FRAC = 0.5


def _as_dt(v):
    """逐标的最后 ts → datetime（DuckDB 返回 datetime；字符串/日期形态也认）。"""
    if isinstance(v, datetime):
        return v
    s = str(v).replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"无法解析时间戳：{v!r}")


def symbol_coverage(rows, *, total=None, tol_hours: float = COVER_TOL_H) -> dict:
    """**纯函数**：逐标的覆盖判据（输入 = 逐标的最后 ts，输出 = 结论）。

    2026-10-03 review CD-CR-04：C7 原先只比"全库 max(ts) 相对 now / 1m 的滞后" ——
    实测 528 只里只有 **21 只**有 10-03 数据、其余 **507 只 1h/1d 停在 10-02 07~08:00**
    ⇒ 三处看门狗（`crypto status` / C7 / 门禁）全绿，"只有 21/528 在更新"**不可见**。

    输入 `rows`：`[(symbol, last_ts), …]` 或 DataFrame（列 `symbol,last_ts`）——
    **该 freq 下每个标的的最后 ts**（调用侧一条 `GROUP BY symbol` 的 SQL 即可）。
    输入 `total`：全库标的数（分母，缺省 = len(rows)）；与 len(rows) 分开，是为了让
    "只有 21 只有 1m 数据"这种**覆盖**事实也显示成 `覆盖 21/528 只`。
    输入 `tol_hours`：同批次容差（见 `COVER_TOL_H` 的理由）。

    判据（水位与 C7 其余判据同源 = 该 freq 的 **max(ts)**）：
      · `level`   = 该 freq 的库水位 = max(逐标的最后 ts)；
      · `fresh`   = 最后 ts 距 level ≤ tol_hours 的标的数；
      · `lagging` = 其余；`lag_frac = lagging / n`（n = 该 freq 有数据的标的数）；
      · **lag_frac > COVER_WARN_FRAC ⇒ WARN**（事实照打），否则 PASS。
    ⚠️ 这里刻意**不用**"计数众数"当水位：实测 1h 的计数众数是 `10-02 07:00`（322 只），
    而 185 只停在 `08:00`（比众数**新**）⇒ 按众数判"落后"恒为 0，**判据恒绿 = 假判据**。
    """
    if hasattr(rows, "itertuples"):                       # DataFrame（列序 symbol,last_ts）
        pairs = [(str(r[0]), r[1]) for r in rows.itertuples(index=False, name=None)]
    else:
        pairs = [(str(s), t) for s, t in rows]
    pairs = [(s, _as_dt(t)) for s, t in pairs if t is not None and str(t) != "NaT"]
    n = len(pairs)
    tot = int(total) if total else n
    if not n:
        return {"status": "SKIP", "detail": f"覆盖 0/{tot} 只（该 freq 无数据）",
                "level": None, "n": 0, "total": tot, "fresh": 0, "lagging": 0,
                "lag_frac": 0.0, "tol_hours": tol_hours}
    level = max(t for _, t in pairs)
    tol = timedelta(hours=float(tol_hours))
    fresh = sum(1 for _, t in pairs if level - t <= tol)
    lagging = n - fresh
    frac = lagging / n
    status = "WARN" if frac > COVER_WARN_FRAC else "PASS"
    detail = (f"覆盖 {fresh}/{tot} 只（有数据 {n}/{tot} 只；水位 {level}；"
              f"落后 >{float(tol_hours):g}h 的 {lagging} 只 = {frac * 100:.1f}%）")
    return {"status": status, "detail": detail, "level": level, "n": n, "total": tot,
            "fresh": fresh, "lagging": lagging, "lag_frac": frac, "tol_hours": tol_hours}


def c7_coverage(con, rep: Report) -> None:
    """逐 freq 的标的覆盖（CD-CR-04）：把"哪些标的没跟上"打成一行**事实**。"""
    total = q1(con, "SELECT count(DISTINCT symbol) FROM kline")[0] or 0
    freqs = [r[0] for r in con.execute(
        "SELECT DISTINCT freq FROM kline ORDER BY freq").fetchall()]
    status, parts = "PASS", []
    for f in freqs:
        rows = con.execute("SELECT symbol, max(ts) FROM kline WHERE freq=? GROUP BY 1",
                           [f]).fetchall()
        cv = symbol_coverage(rows, total=total)
        if cv["status"] == "SKIP":
            continue
        parts.append(f"[{f}] {cv['detail']}")
        if cv["status"] == "WARN":
            status = "WARN"
    if not parts:
        rep.add("C7", "标的覆盖（逐 freq）", "SKIP", "kline 无任何 freq 数据")
        return
    rep.add("C7", "标的覆盖（逐 freq）", status,
            "；".join(parts) + "　—— 落后 = 最后 ts 距该 freq 水位 > 6h（缺省日更只覆盖"
            "少数标的属已知设计，故判 WARN 不判 FAIL）")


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
    # 🔴 CR-01（2026-10-11 全项目深度review，high）：freq 清单**动态取库** ——
    #    修复前硬编码 ("1h","1d")，对 5m/15m 派生档全盲（实测断更 89h/169h，
    #    三处看门狗无一报红）。库里有什么 freq 就查什么；阈值用缺省 3.0h
    #    （相对 1m 水位，5m/15m 正常滞后只有分钟级，1h/1d 仍有专属 26h 限）。
    for (f,) in con.execute(
            "SELECT DISTINCT freq FROM kline WHERE freq <> '1m' ORDER BY 1").fetchall():
        key = f"kline:{f}"
        mx = q1(con, "SELECT max(ts) FROM kline WHERE freq=?", [f])[0]
        if mx is not None:
            lags[key] = float(
                q1(con, "SELECT date_diff('minute', CAST(? AS TIMESTAMP), CAST(? AS TIMESTAMP))/60.0",
                   [mx, base])[0])
    # ② 1m 自身相对 now（宽松阈值：按日更节奏）
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lags["kline:1m@now"] = (now - base).total_seconds() / 3600.0
    # 以**库内最新 K 线**为基准，不用"现在"—— 加密虽 7×24，但日更不是连续跑，
    # 拿 now 当基准会在两次日更之间必然误报（② 用单独的宽松阈值处理这一点）
    stale = {k: round(v, 2) for k, v in lags.items() if v > LAG_LIMIT.get(k, 3.0)}
    if stale:
        # ⚠️ 读法提示（2026-10-14 加，**不改判据口径、只给排查方向**）：
        #    "kline 新鲜、而 funding/open_interest/long_short/taker_ratio 一起落后十几小时"
        #    的形态**多半不是源不给**，而是**取数预算把它们饿死了** —— 实测那正是
        #    `加密日更.py` 的整轮共用 deadline 被 kline 烧光所致（已修为"每数据集独立窗口 +
        #    数据集按日轮转"）。看到这条先看当轮日志里的 `[<数据集>] ok=…` 有没有打印出来。
        rep.add("C7", "水位新鲜度", "FAIL",
                f"相对 K 线 {base} 滞后超限：{stale}（限 {LAG_LIMIT}）"
                f"—— 若 kline 新鲜而统计类/资金费成组落后，先查**当轮数据集有没有跑到**"
                f"（`logs\\<日>\\*加密日更*.jsonl` 里的 `[<数据集>] ok=…` 行），"
                f"别默认是源侧不给")
    else:
        rep.add("C7", "水位新鲜度", "PASS",
                f"基准 {base}；滞后 { {k: round(v, 1) for k, v in lags.items()} }")


# ---------------------------------------------------------------- C8 抽样对拍

def c8_online(con, rep: Report, symbols: list, seed: int, funding_n: int = 2) -> None:
    """C8：`--online` 抽样对拍 —— ① K 线逐位 ② **资金费集合**（缺条的唯一判据）。"""
    try:
        import _cryptosrc as CS
    except Exception as e:                                    # noqa: BLE001
        rep.add("C8", "抽样对拍", "SKIP", f"无法导入 _cryptosrc：{e}")
        return
    http = CS.HttpClient(budget_s=180.0, pause=0.1)
    _c8_kline(con, rep, CS, http, symbols, seed)
    _c8_funding(con, rep, CS, http, symbols, seed, funding_n)


def _c8_kline(con, rep: Report, CS, http, symbols: list, seed: int) -> None:
    """C8① 抽一个 (标的, 完整日)，重拉源站逐位比 OHLCV。"""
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


def _c8_funding(con, rep: Report, CS, http, symbols: list, seed: int, n_pick: int) -> None:
    """C8② 资金费**集合对拍**（2026-10-03 新增）—— 唯一能发现"缺条"的判据。

    离线判据（C4）分不清"交易所切周期"与"我们丢条"：8h 日程上缺一条 = 16h 间隔，
    与 3h/6h 一类切换残留**长得一样**。这里按时刻**集合逐位比**，多一条少一条都报。

    ⚠️ 端点语义**实测**（2026-10-03，两者都与直觉相反）：
      · `endTime` 是**排他**的 —— `[00:00, 00:00]` 返回 0 条、`[16:00, 00:00]` 只回 16:00
        ⇒ **右端 `+1s` 才是闭区间**（本函数即照此写）；
      · 窗口内记录数 > `limit` 时返回的是**最早**的 `limit` 条（`BTCUSDT` 全窗口首条
        = 库首 2019-09-10 08:00）⇒ **前向游标在本端点是对的**；
        这与 `/futures/data/*`（返回"最近 500 条"、必须倒序分页）**恰好相反**。
    """
    cand = con.execute(
        "SELECT symbol, min(funding_time) lo, max(funding_time) hi FROM funding "
        "WHERE (? = [] OR symbol IN (SELECT unnest(?))) GROUP BY 1 "
        "HAVING count(*) > 8 ORDER BY 1", [symbols, symbols]).fetchall()
    if not cand:
        rep.add("C8", "资金费对拍", "SKIP", "funding 里没有可抽的标的")
        return
    rnd = random.Random(seed + 7)
    for sym, lo, hi in rnd.sample(cand, min(n_pick, len(cand))):
        span = (hi - lo).days
        if span <= 30:
            s, e = lo, hi
        else:
            s = lo + timedelta(days=rnd.randint(0, span - 30))
            e = s + timedelta(days=30)
        try:
            src = CS.binance_funding(http, sym, s, e + timedelta(seconds=1))
        except Exception as ex:                                # noqa: BLE001
            rep.add("C8", "资金费对拍", "WARN",
                    f"源站不可达（{str(ex)[:80]}）—— 检查代理 {CS.DEFAULT_PROXY}")
            return
        db = {r[0] for r in con.execute(
            "SELECT funding_time FROM funding WHERE symbol=? AND funding_time>=? "
            "AND funding_time<=?", [sym, s, e]).fetchall()}
        ss = {r[0] for r in src}
        only_s, only_d = sorted(ss - db), sorted(db - ss)
        if only_s or only_d:
            rep.add("C8", "资金费对拍", "FAIL",
                    f"{sym} {s.date()}~{e.date()}：**源站多 {len(only_s)} / 库多 {len(only_d)}**"
                    f"（源多首例 {only_s[:1]}、库多首例 {only_d[:1]}）")
        else:
            rep.add("C8", "资金费对拍", "PASS",
                    f"{sym} {s.date()}~{e.date()} {len(ss)} 条按时刻集合逐位一致")


# ---------------------------------------------------------------- 离线自证

def selftest() -> int:
    """离线判据自证（**不连库、不联网、秒级**）：C7 覆盖 + C4 资金费结构。

    为什么放在本文件内：`落地回归.py` 在本轮修复期间**有并发写方**（B1-residual 那条线
    的未提交改动在里面）—— 往里塞用例会把别人的未提交改动一起卷进提交、或把它回退。
    判据已做成纯函数（`symbol_coverage` / `funding_structure`），故自证只需喂**离线构造**
    的序列。跑法：`python 加密质检.py --selftest`（rc=0 通过 / 1 有红）。

    C7 四例（前两例是修前的**真实现状**，后两例防误报）：
      ① 现状：507 只落后 24h、21 只贴住水位 ⇒ 必须 WARN（修前"三处看门狗全绿"）
      ② 事实必须打出 `覆盖 21/528 只`（不可见的正是这个数）
      ③ 同批次抖动（≤6h；实测 1h 的 07:00 / 08:00 两簇）⇒ 不得误报
      ④ 1m 现状（只 21 只有数据、且都贴住水位）⇒ PASS，但覆盖事实照样可见

    C4 五例（2026-10-03 重定）：
      ⑤ 周期切换残留（种类 `[1,3,4,8]`，1000XECUSDT 的真实形状）⇒ **不得 FAIL**（旧判据在此假阳性）
      ⑥ 干净 8h 全史 ⇒ 无观测项（走 PASS 分支）
      ⑦ 间隔众数 12h ⇒ FAIL（非法周期仍抓得住）
      ⑧ 非整小时间隔 90min ⇒ FAIL（时钟/乱序仍抓得住）
      ⑨ `>24h` 空洞 ⇒ 记成观测项（不 FAIL）且事实可见
    """
    from datetime import date, datetime, timedelta

    base = datetime(2026, 10, 3, 0, 0, 0)
    rows_now = [(f"S{i:03d}", base - timedelta(days=1)) for i in range(507)]
    rows_now += [(f"F{i:03d}", base) for i in range(21)]
    cv_now = symbol_coverage(rows_now, total=528)
    rows_jit = [(f"A{i:03d}", base - timedelta(hours=1)) for i in range(322)]
    rows_jit += [(f"B{i:03d}", base) for i in range(206)]
    cv_jit = symbol_coverage(rows_jit, total=528)
    rows_1m = [(f"M{i:02d}", base - timedelta(minutes=3)) for i in range(21)]
    cv_1m = symbol_coverage(rows_1m, total=528)
    cases = [
        ("CD-CR-04 多数标的落后 ⇒ WARN（修前该场景三处看门狗全绿）",
         cv_now["status"] == "WARN" and cv_now["lagging"] == 507,
         f"status={cv_now['status']} lagging={cv_now['lagging']}"),
        ("CD-CR-04 事实必须打出「覆盖 21/528 只」",
         "覆盖 21/528 只" in cv_now["detail"], cv_now["detail"]),
        ("CD-CR-04 同批次抖动（≤6h）不误报", cv_jit["status"] == "PASS", cv_jit["detail"]),
        ("CD-CR-04 1m 现状：21 只、贴住水位 ⇒ PASS 且覆盖事实可见",
         cv_1m["status"] == "PASS" and "覆盖 21/528 只" in cv_1m["detail"],
         cv_1m["detail"]),
    ]

    # ---- C4（2026-10-03 重定）：结构层判 FAIL、观测层只记事实
    def mk(start, spec):
        """`spec = [(条数, 间隔分钟), …]` → `series`（首条 gap=None）。"""
        t, s = start, [(start, None)]
        for cnt, gm in spec:
            for _ in range(cnt):
                t = t + timedelta(minutes=gm)
                s.append((t, gm))
        return s

    _d = date(2026, 10, 3)
    # ⑤ 1000XECUSDT 的真实形状：8h → 每小时一段 → 3h 残留 → 4h → 8h
    f_switch = funding_structure(
        mk(datetime(2026, 7, 1), [(20, 480), (10, 60), (1, 180), (10, 240), (10, 480)]), _d)
    f_clean = funding_structure(mk(datetime(2026, 1, 1), [(60, 480)]), _d)          # ⑥
    f_badmode = funding_structure(mk(datetime(2026, 1, 1), [(60, 720)]), _d)        # ⑦ 12h
    f_odd = funding_structure(mk(datetime(2026, 1, 1), [(60, 90)]), _d)             # ⑧ 90min
    f_hole = funding_structure(                                                     # ⑨ 60 天空洞
        mk(datetime(2026, 1, 1), [(10, 480), (1, 60 * 24 * 60), (10, 480)]), _d)
    cases += [
        ("C4 周期切换残留（种类 [1,3,4,8]）不再 FAIL —— 旧判据在此假阳性",
         not f_switch["problems"] and f_switch["kinds"] == [1.0, 3.0, 4.0, 8.0],
         f"problems={f_switch['problems']} kinds={f_switch['kinds']}"),
        ("C4 干净 8h 全史 ⇒ 无观测项（走 PASS 分支）",
         not f_clean["problems"] and f_clean["kinds"] == [8.0]
         and f_clean["n_bad_days"] == 0 and not f_clean["holes"],
         f"kinds={f_clean['kinds']} bad_days={f_clean['n_bad_days']}"),
        ("C4 间隔众数 12h ⇒ FAIL（非法周期仍抓得住）",
         bool(f_badmode["problems"]), f"problems={f_badmode['problems']}"),
        ("C4 非整小时间隔 90min ⇒ FAIL（时钟/乱序仍抓得住）",
         bool(f_odd["problems"]), f"problems={f_odd['problems']}"),
        ("C4 >24h 空洞 ⇒ 记成观测项（不 FAIL）且事实可见",
         not f_hole["problems"] and len(f_hole["holes"]) == 1 and f_hole["mode_h"] == 8.0,
         f"holes={[(str(t.date()), f'{gm / 1440:.0f}天') for t, gm in f_hole['holes']]}"),
    ]
    bad = 0
    out("【离线判据自证（C7 覆盖 / C4 资金费结构）】")
    for label, cond, detail in cases:
        out(f"  {'✓' if cond else '✗'} {label} —— {detail}")
        bad += 0 if cond else 1
    out(f"  自证 {len(cases) - bad}/{len(cases)} 通过 ==> {'PASS' if not bad else 'FAIL'}")
    return 1 if bad else 0


# ---------------------------------------------------------------- main

# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("加密质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    if "--selftest" in argv:
        return selftest()             # 离线判据自证（CD-CR-04，不连库；见该函数 docstring）
    as_json = "--json" in argv
    online = "--online" in argv
    symbols: list = []
    seed = 20261002
    funding_n = 2                     # C8② 资金费对拍抽样只数（--funding-xcheck 覆盖）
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
        if a == "--funding-xcheck":
            funding_n = max(0, int(argv[i + 1]))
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
    c7_coverage(con, rep)          # CD-CR-04：逐 freq 的标的覆盖（事实必须可见）
    c7_freshness(con, rep)
    if online:
        c8_online(con, rep, symbols, seed, funding_n)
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
               value_flags=("--symbols", "--seed", "--funding-xcheck"),
               command=CMD, allow_positional=False)
    sys.exit(main(sys.argv[1:]))
