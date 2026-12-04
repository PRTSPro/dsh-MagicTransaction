"""T10 统计异常:不可能收益 / 量额矛盾 / OHLC 关系(2026-09-27 数据库优化 P2)
用法：%PY% scripts\\v2\\质检\\t10_统计异常.py [--json]（也由 run_all.py 以模块方式调用）
成本受控:day_adj 全表单遍扫描(14.7M 行,秒级)。
分级语义:
  FAIL   量额矛盾(vol=0 且 amount≠0)——物理坏值,阻断级;
  WARN   日收益异常(30% ~ ∞,前 5 bar 豁免)与 OHLC 越界(>1e-6)——已甄别的合法成因
         包括长停复牌/重新上市(2026-09-27 甄别:000520/002506 等 27 行)与源头数据质量
         (2013-11-07 十行)。全部自动记入 quality_events 台账(layer='day_adj',
         action='flagged_review'),新增异常才值得人工介入;ulp 级(≤1e-6)为浮点聚合
         边界,信息级不记账。
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

from _common import STATE, duck, out, attach_lake

WARN_PCT = 0.305    # 北交所 ±30% 涨停的浮点边界(实测 0.30000000/0.3016)不报警
ULP = 1e-6


def main():
    out("【T10 统计异常】")
    con = duck()
    attach_lake(con)   # 业务层 lake(2026-09-28 起;READ_ONLY 只够扫描)
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (STATE / "tmp").as_posix() + "'")
    fails, warns = [], []

    # 1) 日收益异常(逐标的 LAG;前 5 个 bar 豁免新股无涨跌幅期)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _pct_anom AS
        WITH x AS (
            SELECT ts_code, trade_date, close,
                   ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date) AS rn,
                   trade_date - LAG(trade_date) OVER (PARTITION BY ts_code ORDER BY trade_date) AS gap,
                   (close - LAG(close) OVER (PARTITION BY ts_code ORDER BY trade_date))
                       / NULLIF(LAG(close) OVER (PARTITION BY ts_code ORDER BY trade_date), 0) AS pct
              FROM biz.day_adj)
        SELECT ts_code, trade_date, close, pct, gap FROM x
         WHERE rn > 5 AND abs(pct) > {WARN_PCT}""")
    n_pct = con.execute("SELECT COUNT(*) FROM _pct_anom").fetchone()[0]
    n_gap = con.execute("SELECT COUNT(*) FROM _pct_anom WHERE gap > 20").fetchone()[0]
    out(f"  日收益异常(|pct|>{WARN_PCT:.0%}): {n_pct} 行(其中长停复牌 gap>20 {n_gap} 行)——WARN,已入台账")
    if n_pct:
        warns.append(f"日收益异常 {n_pct} 行(复牌/缩股等已知成因,台账 flagged_review)")

    # 2) OHLC 越界 + 量额矛盾(单遍扫描)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _ohlc_anom AS
        SELECT ts_code, trade_date,
               GREATEST(open - high, low - open, close - high, low - close) AS viol
          FROM biz.day_adj
         WHERE high < low OR close < low OR close > high
            OR open < low OR open > high""")
    n_viol = con.execute(f"SELECT COUNT(*) FROM _ohlc_anom WHERE viol > {ULP}").fetchone()[0]
    n_ulp = con.execute(f"SELECT COUNT(*) FROM _ohlc_anom WHERE viol <= {ULP}").fetchone()[0]
    row = con.execute("""
        SELECT COUNT(*) FROM biz.day_adj WHERE vol = 0 AND amount != 0""").fetchone()[0]
    out(f"  OHLC 越界(>{ULP}): {n_viol} 行——WARN 已入台账;ulp 级 {n_ulp} 行(信息级);"
        f"量额矛盾 {row} 行")
    if row:
        fails.append(f"量额矛盾 {row} 行(物理坏值)")
    if n_viol:
        warns.append(f"OHLC 越界 {n_viol} 行(源头质量/聚合,台账 flagged_review)")

    # 3) 异常入台账(对账式:ledger 的 flagged_review 集合 == 当前异常集;
    #    best-effort:lake 写连接,写入失败则跳过本次记账)
    import duckdb
    anom = [(c, d, "return_jump") for c, d in con.execute(
        "SELECT ts_code, trade_date FROM _pct_anom").fetchall()] + [
        (c, d, "ohlc_violation") for c, d in con.execute(
            f"SELECT ts_code, trade_date FROM _ohlc_anom WHERE viol > {ULP}").fetchall()]
    con.close()
    try:
        led = duckdb.connect()
        attach_lake(led, read_only=False)
        led.execute("USE biz")
        led.execute("BEGIN TRANSACTION")
        # lake 无 PK/UNIQUE 约束(2026-09-28 迁移实锤)→ ON CONFLICT 不可用,应用层查重
        for ts_code, d, issue in anom:
            led.execute(
                "INSERT INTO quality_events (layer, ts_code, trade_date, issue, action) "
                "SELECT 'day_adj', ?, ?, ?, 'flagged_review' "
                "WHERE NOT EXISTS (SELECT 1 FROM quality_events WHERE layer='day_adj' "
                "AND ts_code=? AND trade_date=? AND issue=?)",
                [ts_code, d, issue, ts_code, d, issue])
        # 对账清理:历史 bar 修复/阈值调整后不再 qualifying 的 flagged_review 行移除
        keep = {(c, str(d), i) for c, d, i in anom}
        stale = [(c, str(d), i) for c, d, i in led.execute(
            "SELECT ts_code, CAST(trade_date AS VARCHAR), issue FROM quality_events "
            "WHERE layer='day_adj' AND action='flagged_review'").fetchall()]
        for c, d, i in [x for x in stale if (x[0], x[1], x[2]) not in keep]:
            led.execute(
                "DELETE FROM quality_events WHERE layer='day_adj' AND ts_code=? "
                "AND trade_date=CAST(? AS DATE) AND issue=?", [c, d, i])
        led.execute("COMMIT")
        n_ev = led.execute("SELECT COUNT(*) FROM quality_events").fetchone()[0]
        led.close()
        out(f"  quality_events 台账累计: {n_ev} 条(当前异常集 {len(anom)} 条,对账清理 "
            f"{len(stale) - len([x for x in stale if (x[0], x[1], x[2]) in keep])} 条)")
    except Exception as e:
        out(f"  [!] 台账写入跳过(库被占用?): {str(e).splitlines()[0][:80]}")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> T10 {verdict}")
    return verdict, fails + warns


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T10 统计异常',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T10 统计异常", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
