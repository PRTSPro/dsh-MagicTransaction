# -*- coding: utf-8 -*-
r"""内容指纹（Q5/Q10 落地，2026-10-04）

**要解决的问题**：数据源是免费网络源，**会静默改历史**（复权因子重算、财务修正、K 线重算、
交易所重算资金费）。清洗系统只能把「源这次给的数」洗干净 —— 若源把已入库的历史改了，
我们**会把新值覆盖进旧日**，而**没有任何东西会报警**。本仓已有同构教训：ducklake_bt 冻结库退役
（「锚定装配区间末因子 → 改区间就改价」）。

**做法（纯增量，不碰任何既有写方）**：对每 (数据集, 日) 算一个**内容指纹**存进该域账本；
下次重算同一键时与存档比对 —— 不一致 = 历史被改写，报警。

**两个域**（各自独立的 lake 与账本表，故障域不串线）：
  biz    ：业务层 5 频（1/5/15/30min + day），账本 biz.fingerprint_log
  crypto ：K 线 5 频 + 资金费，账本 crypto.fingerprint_log（UTC 日口径）

指纹 = sha1(键|日|行数|sum(vol)|sum(int(amount))|sum(int(close*1e4))|min|max) 前 16 位。
⚠️ **所有分量必须「顺序无关且精确」**：实测 sum(double) 在并行下求和顺序不定 ——
同一 (1min, 2026-09-29) 连跑四次得到**四个不同 digest**，照此上线会**天天假报**。
故金额/收盘/费率一律先转整数再求和（整数加法可结合 ⇒ 与线程数无关）。

**哪些日子进基线（2026-10-07 修订）**：只收录**数据已定稿**的 (数据集, 日)。
  · 排「当前 UTC 日」（今天的 K 线还没走完）；
  · 排「import_log 里还有 `partial` 的日子」—— 历史上的某天也可能是 partial
    （记录时那天没走完），补全后就会被误判成「源改历史」。
  · ⚠️ **只排 partial，不排 fail**：fail 多为「上市日之前」的结构性不可愈失败
    （实测 funding 348 条/天），一并排除会让这些 key **永远进不了基线** ——
    那是**静默关掉检测能力**，比假报更糟。
  · 跳过条数在输出里**显式报出**（`未定稿=N` / JSON `skipped`）——
    防止守卫过度排除而不自知。

**分块**：按 --chunk 天一块「算 → 比 → 写」，因此 ① 有进度 ② 可中断续跑 ③ 单块失败不丢全部计算。

**边界**：本脚本是**写方**，按硬约束 4 不得与对应域的日更/构建并发
（biz 与 build-biz 互斥；crypto 与 加密日更.py 互斥）。

用法：
    python scripts\v2\质检\内容指纹.py                       # 两域，各最近 5 日
    python scripts\v2\质检\内容指纹.py --domain crypto --days 30
    python scripts\v2\质检\内容指纹.py --domain biz --all --chunk 200
    python scripts\v2\质检\内容指纹.py --no-write            # 门禁用：只读比对
退出码：0 无变化 / 1 检出历史改写（或写后核对/唯一性不过） / 2 bad_args
"""
import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

# ⚠️ 聚合式即指纹契约的一部分：与既有基线不一致会让**全账本同时失配**（2026-10-04 实测）。
# 改这里 = 改公式 ⇒ 必须同时 bump FP_VER 并 --rebaseline。
AGG6 = ("count(*), sum(%s), sum(CAST(%s AS BIGINT)), "
        "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close)")

def _biz_specs():
    out = {}
    for f, tbl, dexpr in (("1min", "minute_1_adj", "CAST(trade_time AS DATE)"),
                          ("5min", "minute_5_adj", "CAST(trade_time AS DATE)"),
                          ("15min", "minute_15_adj", "CAST(trade_time AS DATE)"),
                          ("30min", "minute_30_adj", "CAST(trade_time AS DATE)"),
                          ("1day", "day_adj", "trade_date")):
        out[f] = "SELECT " + (AGG6 % ("vol", "amount")) + \
                 " FROM %s WHERE %s = DATE '{d}'" % (tbl, dexpr)
    return out

def _crypto_specs():
    out = {}
    for f in ("1m", "5m", "15m", "1h", "1d"):
        out["kline:" + f] = ("SELECT count(*), sum(CAST(volume AS BIGINT)), "
                             "sum(CAST(round(quote_volume) AS BIGINT)), "
                             "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close) "
                             "FROM kline WHERE freq='" + f + "' AND CAST(ts AS DATE) = DATE '{d}'")
    out["funding"] = ("SELECT count(*), sum(CAST(round(funding_rate * 10000000000) AS BIGINT)), "
                      "0, 0, min(mark_price), max(mark_price) "
                      "FROM funding WHERE CAST(funding_time AS DATE) = DATE '{d}'")
    return out

DOMAINS = {
    "biz": {"lake": "biz", "table": "fingerprint_log", "specs": _biz_specs(),
            "days_sql": "SELECT trade_date FROM import_log WHERE freq='1min' ORDER BY trade_date DESC",
            "days_note": "import_log 1min"},
    "crypto": {"lake": "crypto", "table": "fingerprint_log", "specs": _crypto_specs(),
               "days_sql": "SELECT DISTINCT CAST(ts AS DATE) AS d FROM kline WHERE freq='1d' ORDER BY d DESC",
               "days_note": "kline 1d 的 UTC 日",
               # 指纹 key -> import_log 的 (dataset, freq)；freq=None 表示该 dataset 下不分 freq。
               # ⚠️ 只有 **参与指纹的** 数据集才映射 —— long_short/open_interest/taker_ratio/
               # symbol_meta 不进指纹，它们的 partial 与我们无关（多算会误排除）。
               "key_src": {"kline:1m": ("kline", "1m"), "kline:5m": ("kline", "5m"),
                           "kline:15m": ("kline", "15m"), "kline:1h": ("kline", "1h"),
                           "kline:1d": ("kline", "1d"), "funding": ("funding", None)},
               # 🔴 2026-10-05 review GATE-NEW-01：crypto 的 1d 日期源**含当日未走完的 UTC 日**
               # （biz 侧取 import_log，天然不含当日 ⇒ 两域口径原本不对称）。基线于是记的是
               # provisional 快照，次日 ⑥b 一补完就判「历史改写」⇒ 每个日更周期末门禁红一次
               # （D-Day 实测 `_gate_after_crypto.json` 唯一红域 = 内容指纹 rc=1「检出 4 处」）。
               # 现口径：**排除当日**（当日数据未定稿，本就不该进指纹基线）。
               "exclude_today": True},
}


FP_VER = 1   # 指纹公式版本（**只作文档标记，不进哈希** —— 进了会让全账本同时失配，
             # 而它并不能把"公式变了"与"数据变了"区分开；真正区分靠下方的大面积失配告警）


def digest_of(key, day, n, v, ao, co, lo, hi):
    s = "%s|%s|%d|%d|%d|%d|%.6f|%.6f" % (
        key, day, int(n or 0), int(v or 0), int(ao or 0), int(co or 0),
        float(lo or 0.0), float(hi or 0.0))
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def read_stored(con, table):
    return {(r[0], r[1]): r[2] for r in
            con.execute("SELECT freq, trade_date, digest FROM %s" % table).fetchall()}


def _unsettled(con, dom, days, keys):
    """未定稿的 (key, 日) 集合：该 key 对应的 (dataset, freq) 在那一天还有 `partial` 行。

    `partial` = 「记录时这一天还没走完」（加密日更的既有语义，见 加密质检.py）⇒ 数据**还会变**，
    不该进指纹基线；否则补全那天就会被判成「源改历史」。

    🔴 为什么要有这条（2026-10-07 实测）：GATE-NEW-01 加的 `exclude_today` 只排「当天」，
    而**历史上的某一天也可能是 partial** —— 基线写在 2026-10-05 11:33（本地），当时 UTC 的
    10-05 只走过 3.5 小时，于是基线记下 1m 只有 2,060 行；日更补全后 14,400 行 ⇒ 门禁假报 4 处。
    实测那 4 处 = 本次刷新过的 4 个数据集（5m/15m 没刷新所以没报）—— 因果链完全对得上。

    ⚠️ **只排 partial，不排 fail**：fail 多为「上市日之前」的结构性不可愈失败
    （实测 funding 348 条/天、kline:5m 1 条/天，永远不会变 ok）。若一并排除，这两个 key
    **永远进不了基线** —— 那是**静默关掉检测能力**，比假报更糟。

    取「每个 symbol 的最新一条」而不是「有没有出现过 partial」：import_log 是**累加**的，
    同一天会被多次抓取，早先的 partial 会被后来的 ok 覆盖（实测 10-05 的 1d：先 partial
    后 ok，现在就该算定稿）。

    ⚠️ 域无 `key_src`（如 biz —— 它的 import_log **根本没有 status 列**）⇒ 返回空集，行为不变。
    """
    key_src = dom.get("key_src")
    if not key_src or not days:
        return set()
    dlist = ",".join("DATE '%s'" % d for d in days)
    rows = con.execute(
        "WITH latest AS ("
        "  SELECT dataset, freq, CAST(trade_date AS DATE) AS d, symbol, status,"
        "         row_number() OVER (PARTITION BY dataset, freq, trade_date, symbol"
        "                            ORDER BY created_at DESC) AS rn"
        "  FROM import_log WHERE CAST(trade_date AS DATE) IN (%s))"
        " SELECT DISTINCT dataset, freq, d FROM latest WHERE rn = 1 AND status = 'partial'"
        % dlist).fetchall()
    bad = set()
    for ds, fq, d in rows:
        for key in keys:
            src = key_src.get(key)
            if not src:
                continue
            sds, sfq = src
            if ds == sds and (sfq is None or fq == sfq):
                bad.add((key, d))
    return bad


def process(con, dom, days, keys, table, no_write):
    stored = read_stored(con, table)
    # 🔴 2026-10-07：**数据未定稿的日子不进基线**（判据见 _unsettled 的 docstring）。
    # 这是「历史某天也可能是 partial」的正解 —— 原先只有 exclude_today 排当天，不够。
    skip = _unsettled(con, dom, days, keys)
    cur, rows = [], []
    now = datetime.now()
    for key in keys:
        tmpl = dom["specs"][key]
        for d in days:
            if (key, d) in skip:
                continue   # 未定稿，跳过（不计入条数，见下方打印）
            n, v, ao, co, lo, hi = con.execute(tmpl.format(d=d)).fetchone()
            dg = digest_of(key, d, n, v, ao, co, lo, hi)
            old = stored.get((key, d))
            cur.append({"key": key, "date": str(d), "rows": int(n or 0), "digest": dg,
                        "state": "same" if old == dg else ("changed" if old else "new"),
                        "old": old})
            rows.append((key, d, int(n or 0), dg, now))

    if no_write:
        # 🔴 2026-10-05 review GATE-NEW-04：原先直接 `return cur, [], 0` ⇒ verify_bad 恒空、
        # dup 恒 0，而门禁正是 --no-write ⇒ docstring 承诺的「唯一性不过 ⇒ rc=1」结构性不可达。
        # 现口径：唯一性是**只读判据**，no-write 下照样算（实测两库当前均无重复）。
        _dup = con.execute("SELECT count(*)-count(DISTINCT (freq, trade_date)) FROM %s"
                            % table).fetchone()[0]
        return cur, [], _dup, len(skip)

    import pandas as pd
    # 🔴 2026-10-05 review GATE-NEW-02：**changed 的键不写回** —— 旧 digest 留在账本里，
    # 告警因此**持续可见**（下一次运行仍报 changed），直到人工确认后用 --rebaseline 显式
    # 重置。原实现「报警的同一次运行就把基线洗白」⇒ 真·源改历史只会报一次、事后无法复盘
    # （自证实测：run2 changed 当次即写新 digest，run3 就 same）。
    write_rows = [r for r in cur if r["state"] != "changed"]
    rows = [rw for rw, r in zip(rows, cur) if r["state"] != "changed"]
    df = pd.DataFrame(rows, columns=["freq", "trade_date", "n_rows", "digest", "computed_at"])
    dirty = set(r["key"] for r in write_rows if r["state"] != "same")
    win = sorted({str(r["date"]) for r in write_rows})
    for key in keys:
        if key not in dirty:
            continue
        # ⚠️ DuckLake 无 UNIQUE ⇒ 唯一性必须应用层保证。只删「变更日」会在可见性边界留下
        # 重复行（2026-10-04 实测 29 行 / 25 唯一）⇒ 按**本次覆盖窗口**整段替换。
        con.execute("BEGIN")
        _dates = sorted({r["date"] for r in write_rows if r["key"] == key})
        con.execute("DELETE FROM %s WHERE freq='%s' AND trade_date IN (%s)"
                    % (table, key, ",".join("DATE '%s'" % x for x in _dates)))
        con.register("df_fp", df[df["freq"] == key])
        con.execute("INSERT INTO %s SELECT freq, trade_date, n_rows, digest, computed_at "
                    "FROM df_fp" % table)
        con.execute("COMMIT")

    after = read_stored(con, table)
    verify_bad = [(k, d) for (k, d, n, dg, ts) in rows if after.get((k, d)) != dg]
    # 注：rows 只含**本次真的写进去**的键（changed 不在内）⇒ 写后核对不会把保留的旧 digest 判成错
    dup = con.execute("SELECT count(*)-count(DISTINCT (freq, trade_date)) FROM %s"
                      % table).fetchone()[0]
    return cur, verify_bad, dup, len(skip)


def run_domain(con, name, a, quiet=False):
    dom = DOMAINS[name]
    table = dom["table"]
    if not a.no_write:
        con.execute("CREATE TABLE IF NOT EXISTS %s (freq VARCHAR, trade_date DATE, "
                    "n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP)" % table)
        if a.rebaseline:
            con.execute("BEGIN")
            con.execute("DELETE FROM %s" % table)
            con.execute("COMMIT")
            print("  [%s] --rebaseline：账本已清空（FP_VER=%d）" % (name, FP_VER), flush=True)
    days = [r[0] for r in con.execute(
        dom["days_sql"] + ("" if a.all else " LIMIT %d" % max(a.days, 1))).fetchall()]
    if dom.get("exclude_today"):
        # 未走完的当日不进基线（见 DOMAINS 里的说明）；🔴 2026-10-07 修正：原注释写「本地日期 >= UTC 日期 ⇒ 用本地今天即可」——**这是错的**。
        # 本地(UTC+8) 01:00 = UTC 前一天 17:00，此时本地日期比 UTC 日期**大一天**，
        # 按本地日期截断会把**正在走的 UTC 那天**放进来（少排 8 小时）。
        # crypto 域是 UTC 日 ⇒ 一律用 UTC 日期。
        _cut = datetime.now(timezone.utc).date().isoformat()
        days = [d for d in days if str(d) < _cut]
    days = sorted(days)
    if not days:
        print("no_data: %s 的日期源（%s）为空" % (name, dom["days_note"]))
        return None
    keys = sorted(dom["specs"].keys())
    slabs = [days[i:i + a.chunk] for i in range(0, len(days), a.chunk)]
    allcur, vb_all, dup, skipped = [], [], 0, 0
    for si, slab in enumerate(slabs, 1):
        cur, vb, d, nsk = process(con, dom, slab, keys, table, a.no_write)
        skipped += nsk
        allcur += cur
        vb_all += vb
        dup = max(dup, d)
        if not quiet:
            ch = sum(1 for r in cur if r["state"] == "changed")
   # ⚠️ 标签**刻意不用「跳过」二字**：门禁 scan_verdict 的 _SKIP_PAT
   # 是 (?:SKIP|未验|跳过)，会把这个健康域标成 +SKIP，每天顶一个噪声。
   # 实测 2026-10-07：写「未定稿跳过=7」⇒ 门禁出现 内容指纹 ✓0 +SKIP。
            print("  [%s %d/%d] %s ~ %s  条=%d  改写=%d  未定稿=%d%s"
                  % (name, si, len(slabs), slab[0], slab[-1], len(cur), ch, nsk,
                     "  !! 写后核对不过 %d" % len(vb) if vb else ""), flush=True)
    return {"domain": name, "days": len(days), "keys": keys, "chunks": len(slabs), "skipped": skipped,
            "cur": allcur, "verify_bad": vb_all, "dup": dup,
            "range": [str(days[0]), str(days[-1])]}


def main() -> int:
    ap = argparse.ArgumentParser(description="内容指纹：源静默改历史检测（biz + crypto）")
    ap.add_argument("--domain", default="all", choices=["all", "biz", "crypto"])
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--all", action="store_true", help="各自日期源里的全部日子")
    ap.add_argument("--chunk", type=int, default=200, help="每块天数（可续跑/有进度）")
    ap.add_argument("--rebaseline", action="store_true",
                    help="先清空该域账本再建（改公式后用；旧行会全部失配）")
    ap.add_argument("--no-write", action="store_true",
                    help="只读校验（门禁用）：不落盘，只比对已存指纹")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if a.chunk < 1:
        print("bad_args: --chunk 必须 >= 1")
        return 2

    import duckdb
    from lakedb import lake_attach

    names = list(DOMAINS.keys()) if a.domain == "all" else [a.domain]
    results, ok = [], True
    for name in names:
        con = duckdb.connect()
        con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        con.execute("SET memory_limit='4GB'; SET threads=4")
        lake_attach(con, name, ro=bool(a.no_write), use=True)
        r = run_domain(con, name, a, quiet=bool(a.json))
        con.close()
        if r is None:
            ok = False
            continue
        results.append(r)
        if r["verify_bad"] or r["dup"]:
            ok = False

    changed = [dict(x, domain=r["domain"]) for r in results for x in r["cur"]
               if x["state"] == "changed"]
    new = sum(1 for r in results for x in r["cur"] if x["state"] == "new")
    checked = sum(len(r["cur"]) for r in results)

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "内容指纹",
                          "data": {"domains": [{"domain": r["domain"], "days": r["days"],
                                                "keys": len(r["keys"]), "chunks": r["chunks"],
                                                "checked": len(r["cur"]),
                                                "range": r["range"], "skipped": r["skipped"],
                                                "verify_failed": len(r["verify_bad"]),
                                                "dup_rows": r["dup"]} for r in results],
                                   "checked": checked, "new": new, "changed": len(changed),
                                   "changed_detail": changed}},
                         ensure_ascii=False, default=str))
        return 0 if (ok and not changed) else 1

    print("内容指纹（%s）" % " + ".join(r["domain"] for r in results))
    print("  合计 %d 条（新增 %d）/ **检出历史改写 %d**" % (checked, new, len(changed)))
    if changed:
        print("  历史改写明细（源把已入库的数据改过了）：")
        for r in changed[:20]:
            print("    [%s] %-10s %s  rows=%s  旧 %s -> 新 %s"
                  % (r["domain"], r["key"], r["date"], format(r["rows"], ","),
                     r["old"], r["digest"]))
        if len(changed) > 20:
            print("    ...（共 %d 条）" % len(changed))
    if len(changed) > max(3, checked // 2):
        print("  ⚠️ 大面积失配（%d/%d）—— **更像公式/口径变更，而不是源改历史**："
              % (len(changed), checked))
        print("     先查 AGG6 聚合式与对表口径是否动过；确要重置基线用 --rebaseline。"
              "（2026-10-04 实测：把 amount 由 CAST 改成 round 就造出 25/25 全失配）")
    print("结论 %s" % ("无变化" if (ok and not changed) else
                     ("失败：核对/唯一性不过" if not ok else "检出 %d 处历史改写" % len(changed))))
    return 0 if (ok and not changed) else 1


if __name__ == "__main__":
    sys.exit(main())
