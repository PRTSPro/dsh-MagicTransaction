# -*- coding: utf-8 -*-
r"""写后读回核对（`write_verified` / `replace_verified`）—— 落地脚本的**统一护栏**。

为什么要有一个公共实现（DEF-20261026-32）
==========================================
已知陷阱 5 的原话：「DuckLake 上 `executemany` 是性能黑洞且**可能静默不落库**（4320 行 157 秒
vs 批量 `INSERT ... SELECT` 0.04 秒）⇒ **写库路径不能只信返回值**，落地脚本必须"写后读回
核对行数"（fail-closed）」。

而 2026-10-26 审计实测：**同一仓里各家自己决定读不读回**——
`研报日更.py:399-401` / `公告日更.py:676-679` / `加密日更.py:397` / `期货日更.py:238` /
`ETF日更.py:612-615` 都读回；而 `财务免费源日更.py`（日更主链 ⑨ 步！）/ `公告日更.py::ann_md_index` /
`派生频率落地.py` / `中证成分区间重建.py` / `指数成分月度落地.py` 都不读回。
**2026-10-27 已补：上列 5 处全部改走本模块的 `write_verified` / `replace_verified`
（或各自的写后读回对账）；本段仅留作历史背景，不再是缺口（复核：DEF-20261111-09）。**
不读回的地方，一旦部分落库 ⇒ **账本写 ok、全链绿、数据少一截**。

本模块把三种**落库**姿势固定成三个函数，外加一个**落盘**核对，**不允许多一种写法**：
  · `write_verified`           —— 纯追加：`INSERT ... SELECT` 后核对"这一次写进去的行数"；
  · `replace_verified`         —— 区间替换：`DELETE ... WHERE` + `INSERT ... SELECT`，核对窗口终值；
  · `commit_verified`          —— 调用方自己写语句，只做"COMMIT 后 count 对账"；
  · `parquet_replace_verified` —— 事实层 parquet **原子替换之后**读回 footer 行数（DEF-20261110-92：
    前一族只覆盖了"进 DuckLake"的写路径，`to_parquet(tmp)`+`os.replace` 那条链仍只打日志）。

用法（不改变调用点的行数口径：`expect` 就是"本次应写进去的行数"）
--------------------------------------------------------------
    from _写后核对 import write_verified
    n = write_verified(con, f"INSERT INTO src_gpcw ({cols}) SELECT {cols} FROM df_new",
                       table="src_gpcw", where="period=?", where_params=[period],
                       expect=len(df))

    from _写后核对 import replace_verified
    n = replace_verified(con, "ann_md_index",
                         where="ann_id = ?", where_params=[aid],
                         insert_sql="INSERT INTO ann_md_index SELECT * FROM _one",
                         expect=1)

并发注意：本模块**不做加锁**，只做"写→读→比"。`count(*)` 走的是写入方自己的连接 ⇒ 读到
自己未提交/已提交的结果；跨连接并发写的场景不在本模块职责内（那种场景本就违反
「两个写入方不要并发跑」的 MVCC 互斥边界）。

成本：`count(*)` 带 `where` 时走 zonemap/分区裁剪，实测百万行级 period 过滤 <50ms；
**亿级表请把 `where` 写窄**（本模块的判据是"窗口内行数"，不是全表行数）。
"""
from __future__ import annotations

C = "写后核对"


class WriteVerifyError(RuntimeError):
    """写了之后读回来的行数与期望不符 —— **必须让整个脚本 rc≠0**，不许只打日志。"""


def _count(con, table: str, where: str | None, params) -> int:
    sql = f"SELECT count(*) FROM {table}" + (f" WHERE {where}" if where else "")
    return int(con.execute(sql, list(params or [])).fetchone()[0])


def write_verified(con, sql: str, *, table: str, where: str | None = None,
                   where_params=None, expect: int, params=None, tol: int = 0,
                   label: str = "") -> int:
    """写 → 读回 → 与 `expect` 对账 → 不符即抛 `WriteVerifyError`；返回**回读值**。

    `expect` 必须是**本次应写入的行数**（不是目标表总行数）⇒ `where` 要能把范围限定到
    "这一次写的那些行"（按期/按日/按标的）。`where=None` 表示对全表计数（只适合小表）。
    """
    con.execute(sql, list(params or []))
    got = _count(con, table, where, where_params)
    if abs(got - int(expect)) > int(tol):
        raise WriteVerifyError(
            f"{label or C}：{table} 写后读回不符 —— 应存 {expect:,}、实存 {got:,}"
            f"（差 {got - int(expect):,}）；分片 INSERT 可能只落了一部分。"
            f"**拒绝当作成功**（账本不许写 ok）")
    return got


def replace_verified(con, table: str, *, where: str, where_params=None,
                     insert_sql: str | None = None, insert_params=None,
                     expect: int, tol: int = 0, label: str = "") -> int:
    """区间替换：`DELETE {where}` →（可选）`INSERT` → 读回窗口行数 → 对账 → 不符即抛。

    ⚠️ `expect` 是**替换后窗口应有的行数**（不是删掉的行数）。
    DELETE 后立刻读回一次是为了区分"删多了/没删"与"插少了"——两类故障的修法完全不同。
    """
    con.execute(f"DELETE FROM {table} WHERE {where}", list(where_params or []))
    left = _count(con, table, where, where_params)
    if left:
        raise WriteVerifyError(
            f"{label or C}：{table} 的 DELETE 没删干净 —— `WHERE {where}` 之后仍有 {left:,} 行")
    if insert_sql:
        con.execute(insert_sql, list(insert_params or []))
    got = _count(con, table, where, where_params)
    if abs(got - int(expect)) > int(tol):
        raise WriteVerifyError(
            f"{label or C}：{table} 替换后读回不符 —— 应存 {expect:,}、实存 {got:,}"
            f"（差 {got - int(expect):,}）")
    return got


def commit_verified(con, table: str, *, where: str | None = None, where_params=None,
                    expect: int, tol: int = 0, label: str = "") -> int:
    """只做"COMMIT 之后的 count 对账"（调用方自己写语句 / 已有事务）。

    用于 `中证成分区间重建.py` / `指数成分月度落地.py` 这类"报告用的是入参行数"的位置。
    """
    got = _count(con, table, where, where_params)
    if abs(got - int(expect)) > int(tol):
        raise WriteVerifyError(
            f"{label or C}：{table} COMMIT 后 count 与入参不符 —— 入参 {expect:,}、实存 {got:,}"
            f"（差 {got - int(expect):,}）")
    return got


def parquet_replace_verified(path, *, expect: int, columns=None, tol: int = 0,
                            label: str = "") -> int:
    r"""事实层 parquet **原子替换之后**的读回核对（只读 footer，不读全量数据）。

    场景：`df.to_parquet(tmp)` → `os.replace(tmp, path)` 这条链（复权因子年分片 / 指数年文件 /
    分钟腾讯 / 快讯同型）。`os.replace` 成功只证明"换名成功"，**不证明 parquet 里的行数对**：
    上游 concat/去重/写盘任一步静默少一行，日志与账本照旧打成功（DEF-20261110-92 的病根）。

    做法：读 Parquet **footer** 的 `num_rows`（O(1)，不扫数据、不读列统计）与 `expect` 对账，
    再核对 `columns` 是否都在 schema 里（防"写少了一列"）。不符即抛 `WriteVerifyError`。

    `expect` 口径 = **写完那一刻这个文件应有的行数**（调用点自己算，通常是 merge 后的
    `len(df)`），不是"本次新增的行数" —— 与 `replace_verified` 的窗口行数同义。
    返**回读值**；日志/账本一律用它，不许拿入参冒充（这正是本单另一处要修的病）。

    为什么专用一个函数而不是 `commit_verified`：那条路的 `table` 是 DuckLake 表名、走 SQL
    `count(*)`；parquet 文件没有 SQL 入口（`read_parquet()` 数行会把整份读进来）。
    """
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        raise WriteVerifyError(
            f"{label or C}：{p.name} 落盘后读不到（`os.replace` 之后必须能打开）")
    if p.stat().st_size == 0:
        raise WriteVerifyError(f"{label or C}：{p.name} 落盘后是 **0 字节**")
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(p)
    got = int(pf.metadata.num_rows)
    if abs(got - int(expect)) > int(tol):
        raise WriteVerifyError(
            f"{label or C}：{p.name} 写后读回不符 —— 应存 {expect:,}、实存 {got:,}"
            f"（差 {got - int(expect):,}）；parquet 可能只写了一部分。"
            f"**拒绝当作成功**（账本不许写 ok）")
    if columns:
        names = set(pf.schema_arrow.names)
        miss = [c for c in columns if c not in names]
        if miss:
            raise WriteVerifyError(
                f"{label or C}：{p.name} 写后读回缺列 {miss}（实有 {sorted(names)}）")
    return got


# ---------------------------------------------------------------- 自检
def self_test() -> int:
    """能变红的回归：**只写一半**这类故障必须抛、正常路径必须不抛（逐条见下面 ①~⑪）。

    负例化身：把 `write_verified` 里的比较删掉（只 count 不比对）⇒ ② 立刻红；
    把 `replace_verified` 的 DELETE 后读回删掉 ⇒ ③/⑤b 红；
    把 `parquet_replace_verified` 的 footer 比对删掉 ⇒ ⑨ 红。
    """
    import duckdb

    ok = True
    n_ck = [0]                                  # 例数由 ck() 自己数：加用例不必改汇总文案

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        n_ck[0] += 1
        print(("  [OK]   " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
        ok = ok and cond

    def _raises(fn) -> str:
        try:
            fn()
        except WriteVerifyError as e:
            return str(e)
        return ""

    con = duckdb.connect()
    con.execute("CREATE TABLE t (k VARCHAR, v INT)")
    con.execute("INSERT INTO t VALUES ('a',1),('a',2),('b',3)")

    # ① 正常追加：应存 2（本期 a 的 2 行）⇒ 回读 2 ⇒ 不抛，且返回值是**回读值**
    got = write_verified(con, "INSERT INTO t SELECT 'c', 4 UNION ALL SELECT 'c', 5",
                         table="t", where="k='c'", expect=2, label="T1")
    ck("① 追加对账通过，返回值 = 回读值（不是入参）", got == 2, got)

    # ② **只写一半**（应存 3、实际只有 2）⇒ 必须抛
    msg = _raises(lambda: write_verified(con, "INSERT INTO t VALUES ('d',6)",
                                         table="t", where="k='d'", expect=3, label="T2"))
    ck("②🔴 只写一半（应存 3、实存 1）⇒ 必须抛 WriteVerifyError（旧写法会记 ok）",
       "T2" in msg and "实存 1" in msg, msg[:100])

    # ③ 区间替换正常：DELETE k='a' 后插入 3 行 ⇒ 应存 3
    con.execute("CREATE TABLE t2 (k VARCHAR, v INT)")
    con.execute("INSERT INTO t2 VALUES ('a',1),('a',2),('b',9)")
    got3 = replace_verified(con, "t2", where="k='a'", expect=3,
                            insert_sql="INSERT INTO t2 VALUES ('a',7),('a',8),('a',9)",
                            label="T3")
    ck("③ 区间替换：DELETE+INSERT 后窗口行数 = 3 ⇒ 通过", got3 == 3, got3)

    # ④ 区间替换少插 ⇒ 必须抛
    msg4 = _raises(lambda: replace_verified(con, "t2", where="k='a'", expect=5,
                                            insert_sql="INSERT INTO t2 VALUES ('a',7)",
                                            label="T4"))
    ck("④🔴 替换后少插（应存 5、实存 1）⇒ 必须抛", "T4" in msg4, msg4[:100])

    # ⑤ DELETE 空集 ⇒ 不抛（合法：本来就没什么可删）
    con.execute("CREATE TABLE t3 (k VARCHAR)")
    con.execute("INSERT INTO t3 VALUES ('x'),('x')")
    msg5 = _raises(lambda: replace_verified(con, "t3", where="k='y'", expect=0,
                                            insert_sql=None, label="T5"))
    ck("⑤ DELETE 空集 ⇒ 不抛（合法：本来就没什么可删）", msg5 == "", msg5[:80])
    # ⑤b "DELETE 静默没生效"这条护栏**留在代码里**（源码级钉住）：同谓词下的 count 必然为 0，
    #     没法用真实数据造出"删了却还在"的现场 ⇒ 用源码断言钉住它没被删掉。
    _src = __import__("inspect").getsource(replace_verified)
    ck("⑤b 源码里保留「DELETE 后必须读回、没删干净即抛」这条护栏",
       "没删干净" in _src and "DELETE FROM" in _src, "source")

    # ⑥ commit_verified：入参 1、实存 3 ⇒ 抛（"报告用入参行数"正是本单要修的病）
    con.execute("CREATE TABLE t5 (k VARCHAR)")
    con.execute("INSERT INTO t5 VALUES ('x'),('x'),('x')")
    msg6 = _raises(lambda: commit_verified(con, "t5", where="k='x'", expect=1, label="T6"))
    ck("⑥🔴 COMMIT 后 count 与入参不符（入参 1 / 实存 3）⇒ 抛（报告不许用入参行数冒充实存）",
       "T6" in msg6 and "实存 3" in msg6, msg6[:100])

    # ⑦ 容差：允许 tol 显式放宽（只为"源侧抖动"这类已知场景，**不许**拿来掩盖少写）
    got7 = commit_verified(con, "t5", where="k='x'", expect=1, tol=2, label="T7")
    ck("⑦ tol 只在调用点显式给时才生效（默认 0 = 严格）；给 2 时 |3-1|=2 才放行", got7 == 3, got7)

    con.close()

    # ⑧~⑪ 事实层 parquet 原子替换后的读回（DEF-20261110-92；只读 footer，不读全量）
    import os as _os
    import shutil as _shutil
    import tempfile
    from pathlib import Path as _Path

    import pandas as _pd

    _d = _Path(tempfile.mkdtemp(prefix="_wv_parquet_"))
    try:
        _p = _d / "2026.parquet"
        _pd.DataFrame({"ts_code": ["a", "a", "b"], "trade_date": ["20260105"] * 3,
                       "adj_factor": [1.0, 2.0, 3.0]}).to_parquet(str(_p) + ".tmp", index=False)
        _os.replace(str(_p) + ".tmp", _p)
        got8 = parquet_replace_verified(_p, expect=3, columns=["ts_code", "adj_factor"], label="T8")
        ck("⑧ parquet 原子替换后读回 3 行（读 footer，不把数据读进内存）", got8 == 3, got8)

        # ⑨ **少写一行**（文件里 3 行、期望 4）⇒ 必须抛
        msg9 = _raises(lambda: parquet_replace_verified(_p, expect=4, label="T9"))
        ck("⑨🔴 parquet 少写一行（应存 4、实存 3）⇒ 必须抛 WriteVerifyError（旧写法只打日志）",
           "T9" in msg9 and "实存 3" in msg9, msg9[:100])

        # ⑩ 缺列 ⇒ 抛（防"写少了一列"却行数对得上）
        msg10 = _raises(lambda: parquet_replace_verified(
            _p, expect=3, columns=["no_such_col"], label="T10"))
        ck("⑩ parquet 缺列（要求 no_such_col）⇒ 必须抛", "T10" in msg10 and "缺列" in msg10,
           msg10[:100])

        # ⑪ 文件不存在 / 0 字节 ⇒ 抛（"没落盘"不许当成功）
        msg11 = _raises(lambda: parquet_replace_verified(_d / "nope.parquet", expect=0,
                                                        label="T11"))
        (_d / "empty.parquet").write_bytes(b"")
        msg11b = _raises(lambda: parquet_replace_verified(_d / "empty.parquet", expect=0,
                                                         label="T11b"))
        ck("⑪🔴 parquet 不存在 / 0 字节 ⇒ 都必须抛（os.replace 之后必须读得到内容）",
           "T11" in msg11 and "T11b" in msg11b and "0 字节" in msg11b,
           f"{msg11[:60]} | {msg11b[:60]}")
    finally:
        _shutil.rmtree(_d, ignore_errors=True)

    print("写后核对 自检：%s" % (f"通过（{n_ck[0]} 例）" if ok else f"不通过（{n_ck[0]} 例）"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys as _sys
    for _s in (_sys.stdout, _sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                        # noqa: BLE001
            pass
    raise SystemExit(self_test())
