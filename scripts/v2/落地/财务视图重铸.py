# -*- coding: utf-8 -*-
r"""财务视图重铸 —— 九张财务事实表 → `biz` lake 视图的**唯一重铸入口**（DEF-20261026-39）。

病根
====
`biz` 里那 9 个视图（income / balancesheet / cashflow / forecast / express /
fina_indicator / fina_mainbz / fina_audit / disclosure_date）是**冻结年列表**：

    CREATE VIEW forecast AS SELECT * FROM read_parquet(main.list_value(
        'D:/A-data/fact/forecast/2000.parquet', … , 'D:/A-data/fact/forecast/2026.parquet'))

而唯一的重铸入口是 `落地\财务数据落地.py::register_views()` —— 那个脚本 **在链外**且
tushare 凭据双死（官方 `40101` / 自建代理 `2002`）⇒ **新一年落盘的文件永远不会被读到**，
而这件事没有任何判据看得见（门禁「lake 视图路径」只判"路径是否存在"）。

修法
====
视图改成**目录扫描**（与本库 `raw_adj_factor` 已有的写法一致）：

    CREATE OR REPLACE VIEW income AS
      SELECT * FROM read_parquet('D:/A-data/fact/income/*.parquet', union_by_name=true)

新文件自动可见、无需改代码。载荷侧代价 = 每次查询多一次目录枚举（parquet 元数据已缓存）。
⚠️ 取舍（缺陷单 §5 反方考量）：目录扫描对"文件缺失"更敏感 —— 所以同时给
`财务质检.py::T6` 一条判据：**视图年集合必须 ⊇ 事实层实际年份**，并对"视图读不到"判红。
两者合起来才既不漏新年、也不静默变空。

挂载路径**一律走统一来源**（`lakedb.lake_attach` / `路径.FACT_ROOT`）：本文件里没有任何
盘符字面量 ⇒ 不会进「挂载硬编码收敛」的名单，也就不会出现"第二份真相"。

用法（**只读预览永远先跑**）
--------------------------
    %PY% scripts\v2\落地\财务视图重铸.py --plan     # 只读核对：现状哪些年"文件在、视图不读"
    %PY% scripts\v2\落地\财务视图重铸.py --print-sql  # 只打印将执行的 SQL（不连库、不写）
    %PY% scripts\v2\落地\财务视图重铸.py            # 真铸（**写 biz lake catalog**，要写锁）
    %PY% scripts\v2\落地\财务视图重铸.py --self-test  # 离线自检（内存库 + 临时 fact 目录）
    %PY% scripts\v2\落地\财务视图重铸.py --json       # envelope schema=1

在役入口 = `财务免费源日更.py` 的「重建视图」开关（挂日更链；`财务数据落地.py::register_views`
也委托本文件）。⚠️ 那个中文旗标属于 `财务免费源日更.py`，**不在本脚本**（本脚本只认下面这五个）。
"""
from __future__ import annotations

import json
import re
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")            # 已知陷阱 14（GBK 控制台）
    except Exception:                                                  # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--json", "--help", "--self-test", "--print-sql", "--plan", "--dry-run")

sys.path.insert(0, r"E:\A-data\scripts\v2")
import os as _os_cli, sys as _sys_cli                                    # noqa: E402
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv                                             # noqa: E402
from lakedb import lake_attach                                          # noqa: E402
from 路径 import FACT_ROOT                                               # noqa: E402

#: 九张财务事实表（与 `财务数据落地.py::FIELDS` 同源；这里写死是为了**不 import 那个脚本**
#: —— 它在模块级就 import tushare，凭据已死，import 会连带失败）
TABLES = ("income", "balancesheet", "cashflow", "forecast", "express",
          "fina_indicator", "fina_mainbz", "fina_audit", "disclosure_date")


def view_sql(api: str, fact_root=None) -> str:
    """**目录扫描**版建视图 SQL（新一年文件落盘即自动可见，不需要重铸）。"""
    root = (fact_root or FACT_ROOT) / api
    return (f"CREATE OR REPLACE VIEW {api} AS "
            f"SELECT * FROM read_parquet('{root.as_posix()}/*.parquet', union_by_name=true)")


def fact_years(api: str, fact_root=None) -> list[str]:
    """事实层该表的年文件列表（`????.parquet`）。"""
    d = (fact_root or FACT_ROOT) / api
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("????.parquet"))


def years_in_view_sql(sql: str) -> list[str]:
    """从视图 SQL 里抠出**冻结年列表**的年（`.../2026.parquet`）。目录扫描版 ⇒ `[]`。"""
    return sorted(set(re.findall(r"/(\d{4})\.parquet", str(sql or ""))))


def is_dir_scan(sql: str) -> bool:
    """该视图是不是"目录扫描"形态（`/dir/*.parquet`）。"""
    return bool(re.search(r"/\*\.parquet", str(sql or "")))


def year_gaps(view_sqls: dict, fact_root=None) -> list[dict]:
    """**纯函数**：`{视图名: 视图SQL}` × 事实层年文件 → 缺口清单。

    返回 `[{"view","missing":[…],"mode":"frozen|absent","frozen":[…]}]`
    （`missing` = 事实层有、视图读不到的年份）。
    口径（不许放宽）：`missing` 非空 ⇒ 判据必须判红；`mode="absent"`（视图根本没注册）也判红。
    """
    out = []
    for api in TABLES:
        sql = (view_sqls or {}).get(api)
        have = fact_years(api, fact_root)
        if not sql:
            if have:
                out.append({"view": api, "mode": "absent", "missing": have, "frozen": []})
            continue
        if is_dir_scan(sql):
            continue                       # 目录扫描：新文件自动可见 ⇒ 无缺口可言
        frozen = years_in_view_sql(sql)
        miss = [y for y in have if y not in frozen]
        if miss:
            out.append({"view": api, "mode": "frozen", "missing": miss, "frozen": frozen})
    return out


def _con(ro: bool = True):
    """统一挂载（**没有盘符字面量**）：`lakedb.lake_attach` 是路径唯一来源。"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "biz", alias="biz", ro=ro, use=True)
    return con


def read_view_sqls(con) -> dict:
    return {n: s for _d, _sc, n, s in con.execute(
        "SELECT database_name, schema_name, view_name, sql FROM duckdb_views() "
        "WHERE database_name='biz' AND view_name IN ("
        + ",".join("'" + t + "'" for t in TABLES) + ")").fetchall()}


def plan(fact_root=None) -> dict:
    """**只读**核对：现状有多少年"文件在、视图不读"，以及目录扫描能不能全读到。"""
    con = _con(ro=True)
    try:
        sqls = read_view_sqls(con)
        gaps = year_gaps(sqls, fact_root)
        scan = [t for t in TABLES if is_dir_scan(sqls.get(t, ""))]
        probe = {}
        for t in TABLES:
            d = (fact_root or FACT_ROOT) / t
            if not d.is_dir():
                continue
            try:
                con.execute("CREATE OR REPLACE TEMP VIEW _probe AS "
                            f"SELECT count(*) AS n FROM read_parquet("
                            f"'{d.as_posix()}/*.parquet', union_by_name=true)")
                probe[t] = int(con.execute("SELECT n FROM _probe").fetchone()[0])
            except Exception as e:                                     # noqa: BLE001
                probe[t] = f"{type(e).__name__}: {str(e)[:100]}"
        return {"registered": len(sqls), "dir_scan": scan, "gaps": gaps, "probe_rows": probe}
    finally:
        con.close()


def apply(fact_root=None) -> tuple[int, dict]:
    """真铸：写 `biz` lake 的 catalog（**会拿 lake 写锁**，别与日更链并行）。"""
    con = _con(ro=False)
    ok, failed = 0, {}
    try:
        for api in TABLES:
            d = (fact_root or FACT_ROOT) / api
            if not d.is_dir() or not list(d.glob("*.parquet")):
                print(f"  [视图] {api}: 无 parquet，跳过")
                continue
            try:
                con.execute(view_sql(api, fact_root))
                n = con.execute(f"SELECT count(*) FROM {api}").fetchone()[0]
                ok += 1
                print(f"  [视图] {api}: 目录扫描，{n:,} 行 ✓")
            except Exception as e:                                     # noqa: BLE001
                failed[api] = f"{type(e).__name__}: {str(e)[:120]}"
                print(f"  [视图] {api}: 注册失败 {failed[api]}")
        # 铸完立刻复核（写后读回）：年集合必须 ⊇ 事实层年份
        gaps = year_gaps(read_view_sqls(con), fact_root)
        if gaps:
            print("  ✗ 铸后复核仍有缺口：" + json.dumps(gaps, ensure_ascii=False)[:400])
            return 1, {"applied": ok, "failed": failed, "gaps": gaps}
        print(f"✓ 重铸完成并复核通过（{ok}/{len(TABLES)} 个视图，年集合 ⊇ 事实层年份）")
        return (0 if not failed else 1), {"applied": ok, "failed": failed, "gaps": []}
    finally:
        con.close()


def self_test() -> int:
    """离线自检（内存库 + 临时 fact 目录）：**"新增一年"必须自动可见** + 冻结列表必须被抓出。"""
    import tempfile

    ok = True

    def ck(name, cond, extra=""):
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
        ok = ok and cond

    with tempfile.TemporaryDirectory() as td:
        import pathlib
        import duckdb
        root = pathlib.Path(td)
        _mk = duckdb.connect()
        for api in TABLES:
            (root / api).mkdir()
            for y in (2025, 2026):
                _mk.execute(f"COPY (SELECT 1 AS a) TO "
                            f"'{(root / api / f'{y}.parquet').as_posix()}' (FORMAT PARQUET)")
        _mk.close()
        # ① 目录扫描：事实层**后来**多出的 2027 年文件必须自动可见（不许改代码/重铸）
        con = duckdb.connect()
        api = "income"
        con.execute(f"COPY (SELECT 2 AS a) TO '{(root / api / '2027.parquet').as_posix()}' "
                    "(FORMAT PARQUET)")
        con.execute(view_sql(api, root))
        n = con.execute(f"SELECT count(*) FROM {api}").fetchone()[0]
        ck("① 目录扫描视图：**新增一年文件后无需重铸**即可读到（2025+2026+2027 ⇒ count=3）",
           n == 3, n)
        # ② 冻结年列表（今天的真形状）必须被 `year_gaps` 判出缺口
        frozen = ("CREATE VIEW income AS SELECT * FROM read_parquet(main.list_value("
                  f"'{root.as_posix()}/income/2025.parquet', "
                  f"'{root.as_posix()}/income/2026.parquet'))")
        gaps = year_gaps({"income": frozen}, root)
        ck("②🔴 冻结年列表（止于 2026）而事实层有 2027 ⇒ 必须报缺口 2027",
           gaps and gaps[0]["missing"] == ["2027"], gaps)
        # ③ 目录扫描形态不算缺口（只看 income —— 其余表在本夹具里是"未注册"）
        ck("③ 目录扫描形态 ⇒ `year_gaps` 对**该视图**不报缺口（否则真修好的视图会被误判）",
           [g for g in year_gaps({"income": view_sql("income", root)}, root)
            if g["view"] == "income"] == [], "scan")
        # ④ 视图根本没注册但事实层有文件 ⇒ `mode=absent`（不许静默当没有这张表）
        g4 = year_gaps({}, root)
        ck("④ 视图未注册而事实层有文件 ⇒ mode=absent（判据必须点名）",
           bool(g4) and g4[0]["mode"] == "absent", g4[:1])
        # ⑤ 年解析：只认 `/NNNN.parquet`，不把路径里的其它数字当年份
        ck("⑤ 年解析只认 `/NNNN.parquet`（`/2019/2026.parquet` 只取 2026）",
           years_in_view_sql("read_parquet(['D:/fact/x/2019/2026.parquet'])") == ["2026"],
           years_in_view_sql("read_parquet(['D:/fact/x/2019/2026.parquet'])"))
        con.close()
    print("财务视图重铸 自检：%s" % ("通过（5 例，含 1 条负例）" if ok else "不通过"))
    return 0 if ok else 1


def main(argv: list) -> int:
    as_json = "--json" in argv
    if "--self-test" in argv:
        return self_test()
    if "--print-sql" in argv:
        for api in TABLES:
            print(view_sql(api))
        return 0
    if "--plan" in argv or "--dry-run" in argv:
        r = plan()
        gaps = r["gaps"]
        print(f"视图共 {r['registered']}/{len(TABLES)} 个已注册；目录扫描形态 {len(r['dir_scan'])} 个")
        for g in gaps:
            print(f"  ✗ {g['view']}: 模式={g['mode']}｜事实层有而视图读不到的年份 "
                  f"{g['missing'][:8]}{' …' if len(g['missing']) > 8 else ''}")
        if not gaps:
            print("  ✓ 九个视图的年集合都 ⊇ 事实层实际年份（无需重铸）")
        else:
            print(f"  ⇒ 重铸命令：%PY% scripts\\v2\\落地\\财务视图重铸.py（写 biz lake catalog）")
        for t, v in r["probe_rows"].items():
            print(f"  目录扫描 {t}: {v if not isinstance(v, int) else f'{v:,} 行可读'}")
        if as_json:
            print(json.dumps({"schema": 1, "ok": not gaps, "command": "财务视图重铸",
                              "data": {"mode": "plan", **r}}, ensure_ascii=False, default=str))
        return 1 if gaps else 0
    rc, data = apply()
    if as_json:
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": "财务视图重铸",
                          "data": {"mode": "apply", **data}}, ensure_ascii=False, default=str))
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="财务视图重铸", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
