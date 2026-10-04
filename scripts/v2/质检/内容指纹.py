# -*- coding: utf-8 -*-
r"""内容指纹（Q5/Q10 落地，2026-10-04）

**要解决的问题**：数据源是免费网络源，**会静默改历史**（复权因子重算、财务修正、K 线重算）。
清洗系统只能把「源这次给的数」洗干净 —— 若源把已入库的历史改了，我们**会把新值覆盖进旧日**，
而**没有任何东西会报警**。本仓已有一次同构教训：ducklake_bt 冻结库退役
（「锚定装配区间末因子 → 改区间就改价」，AGENTS.md）。

**做法（纯增量，不碰任何既有写方）**：对每天每频算一个**内容指纹**存进账本；
下次重算同一 (freq, day) 时与存档比对 —— 不一致 = 历史被改写，报警。

指纹 = sha1(freq|date|行数|sum(vol)|sum(int(amount))|sum(int(close*1e4))|min|max) 前 16 位。
⚠️ **所有分量必须是「顺序无关且精确」的**：实测 sum(double) 在并行下求和顺序不定 ——
同一 (1min, 2026-09-29) 连跑四次得到**四个不同 digest**（浮点尾数抖动），照此上线会**天天假报**。
故金额与收盘一律先转整数再求和（整数加法可结合 ⇒ 与线程数无关）。
不存原始数据（Q5 的妥协），只存**可证伪的指纹**。

**边界**：本脚本是 biz 湖的**写方**，按硬约束 4 不得与 build-biz 并发。
crypto 域指纹见后续轮次（表与脚本按同构设计）。

用法：
    python scripts\v2\质检\内容指纹.py                 # 最近 5 个交易日（建 + 比对）
    python scripts\v2\质检\内容指纹.py --days 30
    python scripts\v2\质检\内容指纹.py --all
    python scripts\v2\质检\内容指纹.py --json
退出码：0 无变化 / 1 检出历史改写（或写后核对不过） / 2 bad_args
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

TABLE = "fingerprint_log"
# freq -> (表名, 日期列, 日期表达式)
SPECS = {
    "1min":  ("minute_1_adj",  "trade_time", "CAST(trade_time AS DATE)"),
    "5min":  ("minute_5_adj",  "trade_time", "CAST(trade_time AS DATE)"),
    "15min": ("minute_15_adj", "trade_time", "CAST(trade_time AS DATE)"),
    "30min": ("minute_30_adj", "trade_time", "CAST(trade_time AS DATE)"),
    "1day":  ("day_adj",       "trade_date", "trade_date"),
}


def digest_of(freq, day, n, v, ao, co, lo, hi):
    key = "%s|%s|%d|%d|%d|%d|%.6f|%.6f" % (
        freq, day, int(n or 0), int(v or 0), int(ao or 0), int(co or 0),
        float(lo or 0.0), float(hi or 0.0))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def main() -> int:
    ap = argparse.ArgumentParser(description="内容指纹：源静默改历史检测（biz 湖）")
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--all", action="store_true", help="import_log 里的全部交易日")
    ap.add_argument("--freqs", default="1min,5min,15min,30min,1day")
    ap.add_argument("--no-write", action="store_true",
                    help="只读校验（门禁用）：不落盘，只比对已存指纹")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    freqs = [x.strip() for x in a.freqs.split(",") if x.strip()]
    bad = [f for f in freqs if f not in SPECS]
    if bad:
        print("bad_args: 未知 freq %s（可选 %s）" % (bad, sorted(SPECS)))
        return 2

    import duckdb
    from lakedb import lake_attach

    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
    con.execute("SET memory_limit='4GB'; SET threads=4")
    lake_attach(con, "biz", ro=False, use=True)

    con.execute("CREATE TABLE IF NOT EXISTS %s (freq VARCHAR, trade_date DATE, "
                "n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP)" % TABLE)

    # 待算日期：以 import_log 的 1min 为准（它记的就是"哪些交易日已入库"）
    days = [r[0] for r in con.execute(
        "SELECT trade_date FROM import_log WHERE freq='1min' ORDER BY trade_date DESC"
        + ("" if a.all else " LIMIT %d" % max(a.days, 1))).fetchall()]
    days = sorted(days)
    if not days:
        print("no_data: import_log 里没有 1min 记录")
        return 1

    stored = {}
    for r in con.execute("SELECT freq, trade_date, digest FROM %s" % TABLE).fetchall():
        stored[(r[0], r[1])] = r[2]

    cur, rows = [], []
    now = datetime.now()
    for freq in freqs:
        tbl, dcol, dexpr = SPECS[freq]
        for d in days:
            q = ("SELECT count(*), sum(vol), sum(CAST(amount AS BIGINT)), "
                 "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close) "
                 "FROM %s WHERE %s = DATE '%s'" % (tbl, dexpr, d))
            n, v, ao, co, lo, hi = con.execute(q).fetchone()
            dg = digest_of(freq, d, n, v, ao, co, lo, hi)
            old = stored.get((freq, d))
            state = "same" if old == dg else ("changed" if old else "new")
            cur.append({"freq": freq, "date": str(d), "rows": int(n or 0),
                        "digest": dg, "state": state, "old": old})
            rows.append((freq, d, int(n or 0), dg, now))

    # 批量落盘（禁 executemany；DELETE 区间 + INSERT ... SELECT）
    import pandas as pd  # noqa: E402
    df = pd.DataFrame(rows, columns=["freq", "trade_date", "n_rows", "digest", "computed_at"])
    new_pairs = [(r["freq"], r["date"]) for r in cur if r["state"] != "same"]
    # ⚠️ DuckLake 无 UNIQUE ⇒ 唯一性必须应用层保证。**只删「变更日」会在可见性边界留下重复行**
    # （2026-10-04 实测：29 行 / 25 唯一，(1min, 4 个日期) 各重复一次）。
    # 故改为**按本次覆盖窗口整段替换**：删该频窗口内全部行，再写回该频全部行 —— 幂等且无重复。
    for freq in ([] if a.no_write else freqs):
        if not [1 for (f, d) in new_pairs if f == freq]:
            continue
        win = [str(x) for x in days]
        con.execute("BEGIN")
        con.execute("DELETE FROM %s WHERE freq='%s' AND trade_date IN (%s)"
                    % (TABLE, freq, ",".join("DATE '%s'" % x for x in win)))
        con.register("df_fp", df[df["freq"] == freq])
        con.execute("INSERT INTO %s SELECT freq, trade_date, n_rows, digest, computed_at FROM df_fp" % TABLE)
        con.execute("COMMIT")

    # 写后读回核对（fail-closed：不信返回值）
    after = {}
    for r in con.execute("SELECT freq, trade_date, digest FROM %s" % TABLE).fetchall():
        after[(r[0], r[1])] = r[2]
    verify_bad = ([] if a.no_write else
                  [(f, d) for (f, d, n, dg, ts) in rows if after.get((f, d)) != dg])
    # 唯一性断言（fail-closed）：全表不得有重复 (freq, trade_date)
    dup = (0 if a.no_write else con.execute(
        "SELECT count(*)-count(DISTINCT (freq, trade_date)) FROM %s" % TABLE).fetchone()[0])
    if dup:
        print("!! 唯一性断言失败：fingerprint_log 有 %d 条重复 (freq,trade_date)" % dup)
    con.close()

    changed = [r for r in cur if r["state"] == "changed"]
    new = [r for r in cur if r["state"] == "new"]
    ok = (not verify_bad) and (not dup)

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "内容指纹",
                          "data": {"days": len(days), "freqs": freqs, "checked": len(cur),
                                   "new": len(new), "changed": len(changed),
                                   "verify_failed": len(verify_bad),
                                   "changed_detail": changed,
                                   "range": [str(days[0]), str(days[-1])]}},
                         ensure_ascii=False, default=str))
        return 0 if (ok and not changed) else 1

    print("内容指纹（biz 湖，%s ~ %s，%d 日 × %d 频 = %d 条）"
          % (days[0], days[-1], len(days), len(freqs), len(cur)))
    print("  新增 %d 条 / 首次记录 %d 条 / **检出历史改写 %d 条**"
          % (len(new), len(cur) - len(new) - len(changed), len(changed)))
    if verify_bad:
        print("  !! 写后读回核对不过 %d 条（fail-closed）" % len(verify_bad))
    if changed:
        print("  历史改写明细（源把已入库的数据改过了）：")
        for r in changed:
            print("    %-6s %s  rows=%s  旧 %s -> 新 %s"
                  % (r["freq"], r["date"], format(r["rows"], ","), r["old"], r["digest"]))
    print("结论 %s" % ("无变化" if (ok and not changed) else
                     ("失败：写后核对不过" if not ok else "检出 %d 处历史改写" % len(changed))))
    return 0 if (ok and not changed) else 1


if __name__ == "__main__":
    sys.exit(main())

