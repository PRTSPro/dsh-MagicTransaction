r"""T7 指数库:ducklake_idx(2026-09-29 由 index.duckdb 迁入)三方对账 + import_log 日粒度 + 日历连续性
用法：%PY% scripts\v2\质检	7_指数.py [--json]（也由 run_all.py 以模块方式调用）
          + OHLC 一致性 + universe 一致性 + 新浪对账(联网,容错 SKIP)
成本受控:idx_day 全表 <10 万行,结构类检查全量;新浪对账 3 只 × 近 60 交易日。
口径依据:工作区\指数数据库_20260925\_打样报告.md(容差 0.01 = 腾讯两位小数
vs 新浪三位小数的口径差;全历史允许少量 2015 前源毛刺,近期零容忍)。
(2026-09-25 新增,随指数库建设)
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
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

from pathlib import Path

import pandas as pd

from _common import LAKES, duck, lake_attach, out

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

# 2026-09-29 DuckLake 化：权威库 = ducklake_idx\（catalog.db + parquet 数据）；
# 迁移前的 index.duckdb 保留作回滚（ADATA_DB_MODE=legacy）
IDX_LAKE = LAKES["idx"].catalog
IDX_DIR = FACT_ROOT / "index_day"
# 🔴 2026-10-18（L-01）：日历路径改走**正本常量**，不再硬编码盘符 ——
# 硬编码的后果不是"报错"而是「换盘后读不到日历 ⇒ 判据静默退化」（历史上有过
# 「日历文件停住 ⇒ 三处判据同源自指全绿」的事故）。同族已修三处：
# lake 视图 / 池 rule_sql / 策略 fin_sql —— 这是第四次。
from 交易日历 import DEFAULT_PATH as CAL  # noqa: E402
TOL = 0.01
RECENT_N = 500                      # 近期严格门(约 2 个年度):零缺口零违例
SINA_CHECK = [("sh000001", "000001.SH"), ("sh000300", "000300.SH"),
              ("sz399006", "399006.SZ")]
SINA_N = 60

#: 🔴 **指数名称金标（独立来源，判据不许从落地脚本读）** —— 缺陷单 DEF-IDX-NAME-20261013。
#:
#: 为什么必须独立：`index_universe.name` 由 `落地\指数日线腾讯.py::INDEXES` 写入。
#: 若判据也从那里读金标，就是**同源对照** —— 源头错、判据跟着错 ⇒ 假绿。
#: 实测教训（2026-10-13）：该表 000910~000919 的**名称整体错位**（写成「300能源/300材料/…」
#: 那套**中证300行业**名称，配的却是**沪深300行业**的代码），数值全对、名字全错，
#: 而当时本脚本**只核「只数/日期一致」** ⇒ 一直绿；连生产模式按名字读行情都得到自相矛盾的
#: 结论（「库内 300金融(000916) −4.18%」而同日银行Ⅱ 中位 +1.67% —— 因 000916 实为 300通信）。
#:
#: 来源：东方财富 push2 `f58`（`secid=1.<code>`），2026-10-13 逐只核对；
#: 并用 `f60`（昨收）与库内 2026-10-12 收盘**逐只对拍 19/19 差 0.0** 确认是同一指数。
#: ⚠️ 改这份金标必须**重新外部核实并在此写明日期**（它是判据的真值锚）。
NAME_GOLD = {
    "000001.SH": "上证指数", "399001.SZ": "深证成指", "399006.SZ": "创业板指",
    "000016.SH": "上证50", "000688.SH": "科创50", "000300.SH": "沪深300",
    "000905.SH": "中证500", "000852.SH": "中证1000", "399102.SZ": "创业板综",
    "000910.SH": "300工业", "000911.SH": "300可选", "000912.SH": "300消费",
    "000913.SH": "300医药", "000914.SH": "300金融", "000915.SH": "300信息",
    "000916.SH": "300通信", "000917.SH": "300公用", "000918.SH": "300成长",
    "000919.SH": "300价值",
}


def sina_kline(key):
    """新浪日线近 ~120 根;返回 {YYYYMMDD: (o,h,l,c)} 或 None(联网失败)"""
    import os
    import time
    for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
        os.environ.pop(k, None)
    url = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
    s = None
    try:
        import requests
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        r = s.get(url, params={"symbol": key, "scale": 240, "ma": "no",
                               "datalen": SINA_N * 2}, timeout=15)
        js = r.json()
        if not isinstance(js, list):
            return None
        return {it["day"][:10].replace("-", ""):
                (float(it["open"]), float(it["high"]),
                 float(it["low"]), float(it["close"])) for it in js}
    except Exception:
        return None
    finally:
        if s is not None:
            s.close()
        time.sleep(0.5)


def main():
    out("【T7 指数库】")
    if not IDX_LAKE.exists() or not IDX_DIR.exists():
        out("  ducklake_idx / 事实层不存在 ==> SKIP(未建设)")
        return "SKIP", []
    fails, warns = [], []
    con = duck()
    lake_attach(con, "idx", alias="idx", ro=True)

    # --- 1 三方对账:idx_day vs import_log vs 事实层 parquet ---
    n_db = con.execute("SELECT COUNT(*) FROM idx.idx_day").fetchone()[0]
    n_log_d, n_log_r = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(rows),0) FROM idx.import_log "
        "WHERE freq='day'").fetchone()
    n_pq = con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{IDX_DIR.as_posix()}')").fetchone()[0]
    out(f"  行数: idx_day {n_db:,} = import_log {n_log_r:,}({n_log_d:,} 日) "
        f"= parquet {n_pq:,}: {'平 ✓' if n_db == n_log_r == n_pq else '不平!'}")
    if not (n_db == n_log_r == n_pq and n_db > 0):
        fails.append(f"三方对账不平(idx_day {n_db} / log {n_log_r} / parquet {n_pq})")

    # --- 2 import_log 日粒度对账(全量,双向) ---
    r1 = con.execute("""
        SELECT COUNT(*) FROM (
          SELECT trade_date, COUNT(*) AS c FROM idx.idx_day GROUP BY trade_date
          EXCEPT
          SELECT trade_date, rows FROM idx.import_log WHERE freq='day')""").fetchone()[0]
    r2 = con.execute("""
        SELECT COUNT(*) FROM (
          SELECT trade_date, rows FROM idx.import_log WHERE freq='day'
          EXCEPT
          SELECT trade_date, COUNT(*) FROM idx.idx_day GROUP BY trade_date)""").fetchone()[0]
    out(f"  import_log 日粒度对账(全量双向): 不一致 {r1 + r2} 日")
    if r1 + r2:
        fails.append(f"import_log 日粒度不一致 {r1 + r2} 日")

    # --- 3 OHLC 一致性(容差 0.01;近期零容忍,全历史容忍源毛刺) ---
    # 已知源毛刺:2015-03-27 腾讯对全部指数把 low 填成 high(18 行);近期应零违例
    BAD = (f"NOT (high >= greatest(open, close) - {TOL} "
           f"AND low <= least(open, close) + {TOL} AND high >= low - {TOL})")
    # 先全表排 rn(近期窗口),再过滤违例——顺序不能反,否则 rn 恒为 1
    con.execute(f"CREATE OR REPLACE TEMP TABLE _rn AS "
                f"SELECT *, ROW_NUMBER() OVER (PARTITION BY ts_code "
                f"ORDER BY trade_date DESC) AS rn FROM idx.idx_day")
    n_bad_all = con.execute(f"SELECT COUNT(*) FROM _rn WHERE {BAD}").fetchone()[0]
    n_bad_recent = con.execute(
        f"SELECT COUNT(*) FROM _rn WHERE rn <= {RECENT_N} AND {BAD}").fetchone()[0]
    out(f"  OHLC 一致性(容差 {TOL}): 全历史违例 {n_bad_all} / 近 {RECENT_N} 日 {n_bad_recent}")
    if n_bad_recent:
        fails.append(f"近期 OHLC 违例 {n_bad_recent} 行(2015 后腾讯应零毛刺)")
    elif n_bad_all > 200:
        warns.append(f"全历史 OHLC 违例 {n_bad_all} 行,超出源毛刺预期(~0.2%)")

    # --- 4 日历连续性(交易日历 2009 起;各指数覆盖内近期零缺口) ---
    cal = pd.read_csv(CAL, dtype={"cal_date": str})
    days = sorted(set(cal[cal["is_open"] == 1]["cal_date"]))
    recent = set(d for d in days if d >= "20090101") & \
        set(days[-RECENT_N:] if len(days) >= RECENT_N else days)
    by_code = {}
    for c, d in con.execute(
            "SELECT ts_code, strftime(trade_date,'%Y%m%d') FROM idx.idx_day").fetchall():
        by_code.setdefault(c, set()).add(d)
    gap_total = 0
    for c, ds in sorted(by_code.items()):
        miss = sorted(d for d in recent if d <= max(ds) and d not in ds)
        if miss:
            gap_total += len(miss)
            out(f"    [!] {c} 缺 {len(miss)} 日: {miss[:3]}…")
    out(f"  日历连续性(近 {RECENT_N} 个交易日): 缺口 {gap_total} 日")
    if gap_total:
        fails.append(f"近期日历缺口 {gap_total} 日")

    # --- 5 index_universe 一致性 ---
    n_u, n_mis = con.execute("""
        WITH agg AS (SELECT ts_code, COUNT(*) AS c, MIN(trade_date) AS f,
                            MAX(trade_date) AS l
                     FROM idx.idx_day GROUP BY ts_code)
        SELECT (SELECT COUNT(*) FROM idx.index_universe),
               (SELECT COUNT(*) FROM idx.index_universe u
                  LEFT JOIN agg a ON a.ts_code = u.ts_code
                  WHERE u.rows <> a.c OR u.first_date <> a.f
                     OR u.last_date <> a.l OR a.ts_code IS NULL)""").fetchone()
    out(f"  index_universe: {n_u} 只,与 idx_day 不一致 {n_mis}")
    if n_u != 19:
        warns.append(f"index_universe {n_u} 只 != 冻结清单 19 只")
    if n_mis:
        fails.append(f"index_universe 与 idx_day 不一致 {n_mis} 只")

    # --- 5b 名称对照（**独立金标**，抓"数值对、名字错"这类静默漂移） ---
    # 为什么单列一条：上面那条只核 rows/日期 ⇒ 名称写错**完全看不见**
    # （2026-10-13 实测：10 个行业指数名称整体错位，本脚本一直绿）。
    name_bad = []
    for ts, want in NAME_GOLD.items():
        got = con.execute("SELECT name FROM idx.index_universe WHERE ts_code = ?",
                          [ts]).fetchone()
        if got is None:
            name_bad.append(f"{ts} 不在 index_universe")
        elif (got[0] or "").strip() != want:
            name_bad.append(f"{ts}: 库内 {got[0]!r} != 金标 {want!r}")
    out(f"  名称对照(独立金标 {len(NAME_GOLD)} 只): 不符 {len(name_bad)}")
    if name_bad:
        for b in name_bad[:5]:
            out(f"    [!] {b}")
        fails.append(f"index_universe 名称与独立金标不符 {len(name_bad)} 只（见上）")

    # --- 6 新浪对账(联网,3 只 × 近 60 共同交易日) ---
    hit = total = 0
    net_ok = True
    for tx, ts in SINA_CHECK:
        old = con.execute(
            "SELECT strftime(trade_date,'%Y%m%d'), open, high, low, close "
            "FROM idx.idx_day WHERE ts_code = ? "
            "ORDER BY trade_date DESC LIMIT ?", [ts, SINA_N]).fetchall()
        si = sina_kline(tx)
        if si is None:
            net_ok = False
            break
        for d, o, h, l, c in old:
            if d in si:
                so, sh, sl, sc = si[d]
                total += 1
                if abs(o - so) <= TOL and abs(h - sh) <= TOL \
                   and abs(l - sl) <= TOL and abs(c - sc) <= TOL:
                    hit += 1
    if not net_ok:
        out("  新浪对账: 联网失败 ==> 本项 SKIP(不影响结论)")
    elif total == 0:
        warns.append("新浪对账无共同交易日")
    else:
        ratio = hit / total
        out(f"  新浪对账(3 只 × 共同 {total} 日): 命中 {hit}/{total} = {ratio:.1%}")
        if ratio < 0.95:
            fails.append(f"新浪对账命中率 {ratio:.1%} < 95%")
        elif ratio < 0.99:
            warns.append(f"新浪对账命中率 {ratio:.1%} < 99%")
    con.close()

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> T7 {verdict}")
    return verdict, fails + [f"WARN: {w}" for w in warns]


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T7 指数库',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T7 指数库", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
