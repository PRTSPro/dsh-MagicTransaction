"""T4 因子表:结构(重复/正数/单调不减) + 覆盖(对照 stock_universe 有数据标的)
用法：%PY% scripts\v2\质检\t4_因子表.py [--json] [--allow-partial]（也由 run_all.py 以模块方式调用）
- 重复 (ts_code, trade_date)
- adj_factor <= 0
- 每标的因子按日期单调不减(tushare 累计因子性质),抽样 300 码
- 覆盖差集:标的文件名集合 - 因子码集合
拉取进行中时可用 --allow-partial 把覆盖不足降级为 WARN。
"""
_KNOWN_FLAGS = ("--allow-partial", "--json")   # CLI 参数白名单（2026-09-30 审计 P0-2）

import sys
from pathlib import Path

from _common import V2, ADJ_DIR, RESULT_DIR, duck, out, pullers_running

SAMPLE_CODES = 300


def src_codes_from_universe():
    """标的基准:业务库 stock_universe 中确有数据的标的（v1 退役后的等价口径）

    v1 冻结层退役前（2026-09-22）此处读的是 v1 文件清单（5841 只）；
    stock_universe 的 has_data 集与之一致（同为 5841 只，含退市；
    2009 前退市股与北交所无数据不入集）。业务库不可读时返回 None。
    """
    import duckdb
    try:
        b = duckdb.connect()
        b.execute("LOAD ducklake")
        b.execute("LOAD sqlite")
        b.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                  "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
        rows = b.execute("SELECT ts_code FROM bizck.stock_universe WHERE has_data").fetchall()
        b.close()
        return {r[0] for r in rows}
    except Exception as e:
        out(f"  WARN: stock_universe 不可读({str(e)[:60]}),跳过覆盖检查")
        return None


def main(allow_partial=False):
    out("【T4 因子表】")
    files = sorted(ADJ_DIR.glob("*.parquet")) if ADJ_DIR.exists() else []
    if not files:
        out("  因子目录为空")
        return "FAIL", ["因子目录为空"]
    lst = "[" + ", ".join(f"'{p.as_posix()}'" for p in files) + "]"
    con = duck()
    fails, warns = [], []

    total = con.execute(f"SELECT COUNT(*) FROM read_parquet({lst})").fetchone()[0]
    out(f"  总行数: {total:,}({len(files)} 个年文件)")

    dup = con.execute(f"""
        SELECT COALESCE(SUM(c-1),0) FROM (
          SELECT COUNT(*) AS c FROM read_parquet({lst})
          GROUP BY ts_code, trade_date HAVING COUNT(*) > 1)""").fetchone()[0]
    nonpos = con.execute(
        f"SELECT COUNT(*) FROM read_parquet({lst}) WHERE adj_factor <= 0").fetchone()[0]
    out(f"  重复键: {dup} | 非正因子: {nonpos}")
    if dup:
        fails.append(f"因子重复键 {dup}")
    if nonpos:
        fails.append(f"非正因子 {nonpos}")

    codes = [r[0] for r in con.execute(
        f"SELECT DISTINCT ts_code FROM read_parquet('{files[0].as_posix()}') "
        f"LIMIT {SAMPLE_CODES}").fetchall()]
    if codes:
        ph = ", ".join(f"'{c}'" for c in codes)
        drops = con.execute(f"""
            WITH s AS (SELECT ts_code, trade_date, adj_factor FROM read_parquet({lst})),
                 d AS (SELECT *, adj_factor - LAG(adj_factor) OVER (
                         PARTITION BY ts_code ORDER BY trade_date) AS delta FROM s)
            SELECT ts_code, trade_date, adj_factor, delta FROM d
             WHERE delta < -1e-9 ORDER BY ABS(delta) DESC""").fetchall()
        # 实测定性(2026-09-18):tushare 因子并非严格单调——重组停牌复牌、
        # 北交所换码等场景会出现基准重置(如 600069.SH 6.415→0.6604)。
        # 单调性只作报告留档,供 T4 复权模块设计时规避"假设单调"的坑。
        n_drop_codes = len({r[0] for r in drops})
        out(f"  因子下降点: {len(drops)} 个 / {n_drop_codes} 个标的"
            f"(抽样 {len(codes)} 码;含源端基准重置,非管道错误)")
        if drops:
            out(f"    最大降幅示例: {drops[0][:3]}")
            RESULT_DIR.mkdir(parents=True, exist_ok=True)
            csv = RESULT_DIR / "因子下降点_抽样.csv"
            with open(csv, "w", encoding="utf-8") as f:
                f.write("ts_code,trade_date,adj_factor,delta\n")
                for r in drops[:2000]:
                    f.write(",".join(map(str, r)) + "\n")
            out(f"    已留档: {csv.name}")
        warns.append(f"因子下降点 {len(drops)} 个(源端基准重置,复权模块须按逐段处理)")

    # xdxr 除权除息事件表的**北交所覆盖**（2026-10-03 review F-XD-02）：
    # `market_of` 曾把 92xxxx 判成沪市 ⇒ BJ 事件**恒取不到**（**修前**实测 63,396 行 / 5,126 只里
    # BJ **0 行**），而因子表有 351 只 BJ、业务层在市 343 只（6,589 万行 BJ 分钟）
    # ⇒ 北交所除权日后复权价**假跳变**、会计层无 BJ 公司行为，且 T1~T10 全绿。
    # 修后实测 BJ 3,423 条 / 330 只 —— 这个数归零就说明市场号映射又坏了。
    XDXR_DIR = V2 / "xdxr"
    xf = sorted(XDXR_DIR.glob("*.parquet")) if XDXR_DIR.exists() else []
    if xf:
        xl = "[" + ", ".join(f"'{p.as_posix()}'" for p in xf) + "]"
        n_bj, c_bj = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT ts_code) FROM read_parquet({xl}) "
            f"WHERE ts_code LIKE '%.BJ'").fetchone()
        out(f"  xdxr 事件表: BJ {int(n_bj):,} 条 / {int(c_bj)} 只")
        if int(n_bj) == 0:
            fails.append("xdxr 事件表北交所 0 行（市场号映射坏 ⇒ BJ 除权日因子假跳变）")
    else:
        out("  xdxr 事件表不存在（跳过 BJ 覆盖判据）")

    src_codes = src_codes_from_universe()
    fac_codes = {r[0] for r in con.execute(
        f"SELECT DISTINCT ts_code FROM read_parquet({lst})").fetchall()}
    con.close()
    if src_codes is not None:
        missing = src_codes - fac_codes
        extra_c = fac_codes - src_codes
        out(f"  覆盖: 因子 {len(fac_codes)} 码 / 标的 {len(src_codes)} 码,缺 {len(missing)},多 {len(extra_c)}")
        if missing:
            out(f"    缺示例: {sorted(missing)[:5]}")
        if extra_c:
            warns.append(f"因子含未知标的 {len(extra_c)} 个")
    else:
        missing = set()
        # 🔴 2026-10-05 review ASHARE-QUALITY-04：原先只打一行 WARN、并**不进 warns/notes**
        # ⇒ verdict 仍可 PASS（唯一查因子覆盖的判据静默关闭）。现记入 warns ⇒ T4 至少 WARN。
        warns.append("stock_universe 不可读 ⇒ 因子覆盖检查已跳过（判据未生效）")
        out(f"  覆盖: 因子 {len(fac_codes)} 码（标的基准不可用，已跳过）")

    if missing:
        if allow_partial or len(missing) <= 5:
            warns.append(f"因子缺 {len(missing)} 码: {sorted(missing)}(源端无数据)")
        else:
            fails.append(f"因子缺 {len(missing)} 码")

    for w in warns:
        out(f"  WARN: {w}")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> T4 {verdict}")
    return verdict, fails + warns


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T4 因子表',
                allow_positional=False)
    verdict, notes = main("--allow-partial" in _sys_cli.argv or pullers_running() > 0)
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T4 因子表", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
