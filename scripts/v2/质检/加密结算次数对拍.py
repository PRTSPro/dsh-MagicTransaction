# -*- coding: utf-8 -*-
r"""`加密结算次数对拍.py` —— **单标的单日资金费结算次数 vs 源**（DEF-20261128-02 ④）。

## 为什么要有它（这条判据补的是什么洞）

存量 C 系判据看的是**水位/覆盖率/出处结构**（C7 水位、C3 存量缺口、C12 逐符号落后、
C20 funding 出处）。它们对「**某标的某天少了一次结算**」这一类**点缺口**是**结构性失明**的：

* 水位只看"最新时间戳到哪"，少一次结算不影响最新时间戳；
* 覆盖率按 (标的×档×日) 的**存在性**算，funding 只要有 1 行就算"这天有数据"；
* 出处结构看的是 `source/src` 的分布，与条数无关。

DEF-20261128-02 的现场正是这种形态：`STORJUSDT 2025-02-17` 报缺一次 16:00 结算
（源 4 库 3）。⇒ 本判据把「**该 UTC 日应有几次结算**」直接拿去**问源 API**，缺一次即红。

## 口径（写在这里就是唯一真相）

* **窗口 = 半开区间** `[day 00:00Z, day+1 00:00Z)`：源侧 `fundingRate` 的
  `startTime/endTime` 是**闭区间**，所以取 `[day0, day1]` 后必须把 `ts == day1` 的那行剔掉
  ——否则每天都会"多一条"（次日 00:00 被算进今天，是**假红**的唯一来源）。
* **判红**：`库内条数 < 源侧条数` ⇒ 缺结算（点名 symbol / day / 两个数 / 缺的时刻）。
* **只 WARN**：`库内条数 > 源侧条数`（源侧撤单/重算后库内留旧行）—— 不是"缺"，但仍要点名。
* **判不了 ≠ 通过**：源侧取数失败（网络/限频/超预算）的 (symbol, day) 记 `nodata`，
  **不进 pass**；只要没有缺口但有 nodata ⇒ 退出码 3（不是 0）。
* 数值一致性只**报**不判（同 ts 的 rate 差异会列出，避免把"源侧改过费率"误判成缺口）。

## 用法

```powershell
%PY% scripts\v2\质检\加密结算次数对拍.py                        # 缺省 30 只 × 最近 2 个已收线 UTC 日
%PY% scripts\v2\质检\加密结算次数对拍.py --symbols 60 --days 3 --json
%PY% scripts\v2\质检\加密结算次数对拍.py --self-test             # 纯函数 + 夹具（不联网）
```

来源：`DEF-20261128-02 ④`（「抽检 N 个高换手标的的『单日结算次数 vs 源』，缺一次即红」）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))          # scripts\v2

CMD = "加密结算次数对拍"
SCHEMA = 1

#: 默认抽检只数（高换手代理：近 7 天结算行数最多的标的 —— 永续频率越高 = 越活跃）
DEFAULT_SYMBOLS = 30
#: 默认回看天数（只看**已收线**的 UTC 日；今天那段不完整，天然会"缺"，必须排除）
DEFAULT_DAYS = 2
#: 每只标的的请求间隔（秒）—— fapi weight 温柔一些；实测 0.15s 足够
DEFAULT_PAUSE = 0.15


def _utc_today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def recent_days(n: int, today: dt.date | None = None) -> list[str]:
    """最近 `n` 个**已收线**的 UTC 日（`YYYY-MM-DD`，升序）。

    ⚠️ 不含 `today`：当天的结算还没走完，把它算进来等于**每天必报缺**（假红）。
    """
    t = today or _utc_today()
    return [(t - dt.timedelta(days=i)).isoformat() for i in range(int(n), 0, -1)]


def day_bounds(day: str) -> tuple[dt.datetime, dt.datetime]:
    """`YYYY-MM-DD` → `(day 00:00Z, 次日 00:00Z)`（**半开区间**的上界）。"""
    d0 = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)
    return d0, d0 + dt.timedelta(days=1)


def in_day(ts: dt.datetime, day: str) -> bool:
    """该时刻是否落在 `day` 的**半开**窗口 `[00:00Z, 次日 00:00Z)` 里（naive 一律按 UTC）。"""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    d0, d1 = day_bounds(day)
    return d0 <= ts < d1


def count_in_day(rows, day: str) -> list:
    """从 `[(ts, …)]` 里取出落在该日的行（保持原顺序）——**纯函数**，④ 的边界判据靠它。"""
    return [r for r in (rows or []) if r and r[0] is not None and in_day(r[0], day)]


def _norm_ts(ts) -> dt.datetime | None:
    """时间戳归一（naive 一律按 UTC）—— **必须归一后再比集合**。

    病灶（首版自检当场抓到）：duckdb 取出来是 **naive** datetime，源侧是 **aware**，
    `{naive} - {aware}` 会把同一时刻算成"源有库无 + 库有源无" ⇒ 每个 (标的,日) 都报
    "缺 3 条 + 多 3 条"（全库假红）。比时刻之前先归一是本判据的硬前提。
    """
    if ts is None:
        return None
    return ts.replace(tzinfo=dt.timezone.utc) if ts.tzinfo is None else ts.astimezone(dt.timezone.utc)


def compare_one(symbol: str, day: str, src_rows, db_rows) -> dict:
    """一个 (symbol, day) 的对拍结果（纯函数）。

    → `{symbol, day, src_n, db_n, missing:[ts…], extra:[ts…], rate_diff:[…], state}`
    `state ∈ {ok, gap, extra, rate_diff}`（`gap` 判红；其余只报）。
    """
    src = [(_norm_ts(r[0]), r[1]) for r in count_in_day(src_rows, day)]
    db = [(_norm_ts(r[0]), r[1]) for r in count_in_day(db_rows, day)]
    src_ts = {r[0] for r in src}
    db_ts = {r[0] for r in db}
    missing = sorted(src_ts - db_ts)
    extra = sorted(db_ts - src_ts)
    src_map = dict(src)
    db_map = dict(db)
    rate_diff = []
    for ts in sorted(src_ts & db_ts):
        a, b = src_map.get(ts), db_map.get(ts)
        if a is not None and b is not None and abs(float(a) - float(b)) > 1e-12:
            rate_diff.append({"ts": ts.isoformat(), "src": float(a), "db": float(b)})
    state = ("gap" if missing else "extra" if extra else "rate_diff" if rate_diff else "ok")
    return {"symbol": symbol, "day": day, "src_n": len(src), "db_n": len(db),
            "missing": [t.isoformat() for t in missing],
            "extra": [t.isoformat() for t in extra],
            "rate_diff": rate_diff, "state": state}


def verdict(records, nodata=None) -> dict:
    """汇总 → `{ok, verdict, gaps, extras, rate_diffs, nodata}`（纯函数，判据在 `ok`）。"""
    recs = list(records or [])
    gaps = [r for r in recs if r["state"] == "gap"]
    extras = [r for r in recs if r["state"] == "extra"]
    diffs = [r for r in recs if r["state"] == "rate_diff"]
    nd = list(nodata or [])
    ok = not gaps
    return {"ok": ok,
            "verdict": ("FAIL" if gaps else ("PARTIAL" if nd else "PASS")),
            "n_checked": len(recs), "n_gap": len(gaps), "n_extra": len(extras),
            "n_rate_diff": len(diffs), "n_nodata": len(nd),
            "gaps": gaps, "extras": extras, "rate_diffs": diffs, "nodata": nd}


# ─────────────────────────── 取数（唯一联网处，自检不碰） ───────────────────────────
def pick_symbols(con, n: int) -> list[str]:
    """高换手代理 = 近 7 天 funding 结算行数最多的 `n` 只（纯只读、离线可算）。"""
    rows = con.execute("""
        SELECT symbol, count(*) AS n_rows FROM funding
        WHERE funding_time >= (SELECT max(funding_time) FROM funding) - INTERVAL 8 DAY
        GROUP BY 1 ORDER BY n_rows DESC, symbol LIMIT ?
    """, [int(n)]).fetchall()
    return [r[0] for r in rows]


def fetch_src_day(http, symbol: str, day: str):
    """源侧该标的该日的结算行（闭区间取数 + 半开过滤）。取数失败抛异常，由调用方记 nodata。"""
    import _cryptosrc as CS                                          # noqa: PLC0415
    d0, d1 = day_bounds(day)
    rows = CS.binance_funding(http, symbol, d0, d1, raw_key=f"{symbol}.funding")
    return rows


def fetch_db_rows(con, symbol: str, day: str) -> list:
    d0, d1 = day_bounds(day)
    return con.execute(
        "SELECT funding_time, funding_rate FROM funding WHERE symbol = ? "
        "AND funding_time >= ? AND funding_time < ? ORDER BY funding_time",
        [symbol, d0.replace(tzinfo=None), d1.replace(tzinfo=None)]).fetchall()


def run(args) -> int:
    import duckdb                                                    # noqa: PLC0415
    from lakedb import lake_attach                                   # noqa: PLC0415
    import _cryptosrc as CS                                          # noqa: PLC0415

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    syms = ([s.strip() for s in args.only.split(",") if s.strip()]
            if args.only else pick_symbols(con, args.symbols))
    days = ([args.day] if args.day else recent_days(args.days))
    proxy = args.proxy or os.environ.get("ADATA_CRYPTO_PROXY", "")
    if not proxy or proxy.strip().lower() in ("direct", "off", "none", "0", "no"):
        print("[warn] 代理为空/direct ⇒ 直连 fapi（本机实测会 ConnectTimeout）；"
              "需要时显式 --proxy http://127.0.0.1:7897 或设 ADATA_CRYPTO_PROXY",
              file=sys.stderr)
    http = CS.HttpClient(pause=float(args.pause), budget_s=float(args.budget_s),
                         proxy=proxy, raw_domain=CS.RAW_DOMAIN)
    recs, nodata = [], []
    for sym in syms:
        for day in days:
            try:
                src = fetch_src_day(http, sym, day)
            except Exception as e:                                   # noqa: BLE001
                nodata.append({"symbol": sym, "day": day,
                               "why": f"{type(e).__name__}: {str(e)[:160]}"})
                continue
            recs.append(compare_one(sym, day, src, fetch_db_rows(con, sym, day)))
    v = verdict(recs, nodata)
    out = {"schema": SCHEMA, "ok": v["ok"], "command": CMD,
           "data": {"symbols": syms, "days": days, **v}}
    if args.json:
        # 🔴 走共享层 _cli.emit_envelope（跨域写登记 D3：「JSON envelope」只许一份实现；
        #    首版在这里直写 json.dumps({"schema": 1, …}) ⇒ 该域当场判红，实测踩到）。
        from _cli import emit_envelope                            # noqa: PLC0415
        emit_envelope(CMD + " --json", v["ok"], data=out["data"])
    else:
        print(f"{CMD}：抽检 {len(syms)} 只 × {len(days)} 日 = {v['n_checked']} 个 (标的,日)"
              f"｜缺口 {v['n_gap']}｜库多出 {v['n_extra']}｜费率不一致 {v['n_rate_diff']}"
              f"｜取不到源 {v['n_nodata']}")
        for g in v["gaps"]:
            print(f"  ✗ {g['symbol']} {g['day']}：源 {g['src_n']} 条 / 库 {g['db_n']} 条"
                  f"，缺 {g['missing']}")
        for g in v["extras"]:
            print(f"  ⚠️ {g['symbol']} {g['day']}：库比源多 {g['db_n'] - g['src_n']} 条"
                  f"（{g['extra']}）")
        for g in v["rate_diffs"]:
            print(f"  ⚠️ {g['symbol']} {g['day']}：{len(g['rate_diff'])} 个时刻费率与源不同"
                  f"（首个 {g['rate_diff'][0]}）")
        for g in v["nodata"]:
            print(f"  ⚠️ 取不到源：{g['symbol']} {g['day']}（{g['why']}）")
        print("结论：" + ("PASS" if v["verdict"] == "PASS"
                        else f"{v['verdict']}（" +
                             ("缺结算 ⇒ 红" if v["n_gap"] else "无缺口但有取不到的源 ⇒ 未完成")
                             + "）"))
    if not v["ok"]:
        return 1
    return 3 if v["n_nodata"] else 0


# ────────────────────────────────── 自检 ──────────────────────────────────
def _self_test() -> int:
    """纯函数 + 夹具（**不联网**）。每条都能红 —— 负例见各条注释。"""
    ok_all = True

    def ck(name: str, cond: bool) -> None:
        nonlocal ok_all
        ok_all = ok_all and bool(cond)
        print(f"  {'✓' if cond else '✗'} {name}")

    D = dt.datetime
    u = dt.timezone.utc
    day = "2025-02-17"
    src = [(D(2025, 2, 17, 0, 0, tzinfo=u), -0.0008),
           (D(2025, 2, 17, 8, 0, tzinfo=u), -0.03),
           (D(2025, 2, 17, 16, 0, tzinfo=u), -0.0046),
           (D(2025, 2, 18, 0, 0, tzinfo=u), -0.0034)]     # 次日 00:00（闭区间里会有它）
    ck("① 半开窗口：次日 00:00 不算进今天（源 4 行 ⇒ 当日 3）",
       len(count_in_day(src, day)) == 3)
    # 负例化身：把 `< d1` 改成 `<= d1` ⇒ 本条红（每天必报"多一条"）。
    db_full = [(D(2025, 2, 17, 0, 0), -0.0008), (D(2025, 2, 17, 8, 0), -0.03),
               (D(2025, 2, 17, 16, 0), -0.0046)]
    r = compare_one("STORJUSDT", day, src, db_full)
    ck("② 源=库=3 ⇒ ok", r["state"] == "ok" and r["src_n"] == 3 and r["db_n"] == 3)
    r_gap = compare_one("STORJUSDT", day, src, db_full[:2])
    ck("③ 库少一条 ⇒ **gap 且点名缺的时刻**（负例：删掉 missing 计算 ⇒ 本条红）",
       r_gap["state"] == "gap" and r_gap["missing"] == ["2025-02-17T16:00:00+00:00"])
    v = verdict([r_gap])
    ck("④ 有 gap ⇒ verdict=FAIL、ok=False、退出码非 0",
       v["verdict"] == "FAIL" and v["ok"] is False and v["n_gap"] == 1)
    r_extra = compare_one("STORJUSDT", day, src, db_full + [(D(2025, 2, 17, 20, 0), 0.0)])
    ck("⑤ 库比源多 ⇒ 只 extra（**不判红**，但要点名）",
       r_extra["state"] == "extra" and r_extra["extra"] == ["2025-02-17T20:00:00+00:00"]
       and verdict([r_extra])["ok"] is True)
    r_rate = compare_one("STORJUSDT", day, src,
                         [(t, v2 + 0.001) for t, v2 in db_full])
    ck("⑥ 费率与源不同 ⇒ rate_diff（只报不判红）",
       r_rate["state"] == "rate_diff" and len(r_rate["rate_diff"]) == 3
       and verdict([r_rate])["ok"] is True)
    v_nd = verdict([r], [{"symbol": "X", "day": day, "why": "timeout"}])
    ck("⑦ 无缺口但有 nodata ⇒ verdict=PARTIAL（**判不了 ≠ 通过**）",
       v_nd["verdict"] == "PARTIAL" and v_nd["ok"] is True and v_nd["n_nodata"] == 1)
    ck("⑧ 回看天数不含今天（否则每天必报缺：当天还没走完）",
       recent_days(2, dt.date(2026, 12, 1)) == ["2026-11-29", "2026-11-30"])
    ck("⑨ day_bounds 是半开区间（上界 = 次日 00:00）",
       day_bounds("2025-02-17")[1] == D(2025, 2, 18, 0, 0, tzinfo=u))
    print("自检：" + ("PASS" if ok_all else "FAIL"))
    return 0 if ok_all else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="加密结算次数对拍",
        description="单标的单日资金费结算次数 vs 源（DEF-20261128-02 ④：缺一次即红）")
    ap.add_argument("--symbols", type=int, default=DEFAULT_SYMBOLS,
                    help=f"抽检只数（高换手代理：近 7 天结算行数最多；缺省 {DEFAULT_SYMBOLS}）")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"回看几个**已收线** UTC 日（缺省 {DEFAULT_DAYS}）")
    ap.add_argument("--only", default="", help="显式指定标的（逗号分隔，跳过抽样）")
    ap.add_argument("--pause", type=float, default=DEFAULT_PAUSE, help="请求间隔秒")
    ap.add_argument("--budget-s", type=float, default=900.0, help="整轮取数预算（秒）")
    ap.add_argument("--proxy", default="", help="代理（缺省读 ADATA_CRYPTO_PROXY）")
    ap.add_argument("--day", default="", metavar="YYYY-MM-DD",
                    help="只对拍这一天（覆盖 --days；补数验收时用）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    if a.symbols <= 0 or a.days <= 0:
        print("bad_args：--symbols/--days 必须为正", file=sys.stderr)
        return 2
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
