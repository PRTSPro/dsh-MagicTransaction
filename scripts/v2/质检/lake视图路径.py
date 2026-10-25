# -*- coding: utf-8 -*-
r"""lake 视图路径门禁：在役 lake 的视图定义 / 数据文件路径必须只引用本仓（E:\A-data）。

## 为什么需要（2026-10-09 实测，不是假想）

迁 E 盘时 catalog 是**整目录带过来的**，而**视图 SQL 里的绝对路径不会被迁移改写** ——
E 盘 catalog 里长期留着 12 个仍指向 "F:/A-data"（迁库前冻结副本，最后写入 2026-09-30）的视图：

    biz: raw_adj_factor / raw_1min / income / balancesheet / cashflow / forecast /
         express / fina_indicator / fina_mainbz / fina_audit / disclosure_date
    idx: raw_index_day

后果是**完全静默**的：bars="lake" 的装配是 JOIN biz.raw_adj_factor
（apps\strategy\sources.py:558）⇒ 因子缺的那一天**整日消失**。实测 2026-10-08：
day_adj 有 5,205 行、框架装配出来的 bars max(d8)=20260930，而 T1~T10 / 健康检查 /
契约兼容性**没有一个域会红** —— 回测与因子面板看到的是"少一天的世界"。

而 build-biz 建视图用的是 CREATE VIEW IF NOT EXISTS（main.rs:696/703）⇒
**日更自己永远不会把它改回来**；从旧快照恢复（restore）也会把它带回来。

## 判据

① 每个在役 lake 的每个视图：SQL 里出现的**绝对路径**必须在本仓根下（E:\A-data）；
② 这些路径必须**存在**（glob 取父目录）—— 指向已删除目录同样是静默缺数；
③ ducklake_metadata.data_path 必须在仓内；ducklake_data_file.path 里的**绝对路径**同理；
④ **判据自检**（每次运行都跑）：用合成样本证明它认得出「外仓路径」「不存在的路径」，
   且不误报「仓内正常路径」—— 假阳性会和假阴性一样训练人忽略门禁。

## 用法

    python scripts\v2\质检\lake视图路径.py [--json] [--self-test]

--self-test 只跑判据自检（给判据本身做 CI）。退出码：0 全过 / 1 有违规或自检不过 / 2 bad_args。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # scripts\v2 → lakedb
sys.path.insert(0, str(Path(__file__).resolve().parent))          # → _cli / _common
from _cli import guard_argv                                        # noqa: E402
from _common import emit_verdict                                   # noqa: E402
from lakedb import LAKES, Lake                                     # noqa: E402

ROOT = Path(r"E:\A-data")
# 🔴 **2026-10-17 三层架构**：判据的"本仓"必须按**三层根**判，不能按单一盘符 ——
#    视图引用的数据现在分布在不同盘（业务层在 E 盘仓根、原始层 D:\A-data\raw、
#    事实层 D:\A-data\fact），而"在不在本仓"问的是**"这路径是不是我们自己管的数据"**，
#    不是"在哪块盘"。按单盘符判 ⇒ 迁移后每一条合法视图都会被判"本仓外"（假红），
#    那会训练人忽略这条判据（比漏报更伤）。
from 路径 import RAW_ROOT, FACT_ROOT                                          # noqa: E402
_IN_REPO_ROOTS = [ROOT, RAW_ROOT, FACT_ROOT]
_KNOWN_FLAGS = ("--json", "--self-test")

# 视图 SQL 里的绝对路径（含 list_value('F:/...') 里的多个字面量）
_QUOTED = re.compile(r"'([^']+)'")


def _abs_paths(sql: str) -> list:
    out = []
    for lit in _QUOTED.findall(sql or ""):
        if re.match(r"^[A-Za-z]:[\\/]", lit):
            out.append(lit.replace("\\", "/"))
    return out


def _outside(path: str) -> bool:
    p = path.lower().rstrip("/") + "/"
    return not any(p.startswith(r.as_posix().lower().rstrip("/") + "/") for r in _IN_REPO_ROOTS)


def _missing(path: str) -> bool:
    """路径（或 glob 的父目录）在磁盘上不存在。"""
    p = path.replace("/", os.sep)
    if "*" in p:
        p = p.split("*", 1)[0].rstrip("\\/")
    return not os.path.exists(p)


def check_paths(paths, where: str) -> list:
    """判据本体（合成样本与真库共用）：返回违规描述列表。"""
    bad = []
    for p in paths:
        if _outside(p):
            bad.append(f"{where}: 引用本仓外路径 {p}")
        elif _missing(p):
            bad.append(f"{where}: 引用的路径不存在 {p}")
    return bad


def self_test() -> list:
    """判据自检：① 三条路径样本 ② **端到端验牙**（造一个只含坏视图的临时 catalog，scan 必须报出来）。

    为什么要有 ②：① 只证明 check_paths 会红，证明不了"真库扫描这条链"会红 ——
    而本域的存在理由正是"扫描必须能红"（2026-10-09 的事故形态就是全绿）。
    """
    good = FACT_ROOT.as_posix() + "/adj_factor/*.parquet"     # 事实层现在在 D 盘（2026-10-17）
    cases = [
        (["F:/A-data/parquet_v2/adj_factor/*.parquet"], True, "外仓路径(F:，任一层的盘符之外)"),
        ([FACT_ROOT.as_posix() + "/_no_such_dir_/x.parquet"], True, "本仓内但不存在"),
        ([good], False, "本仓正常 glob（事实层）"),
        ([ROOT.as_posix() + "/AGENTS.md"], False, "本仓正常文件（仓根，E 盘）"),
    ]
    errs = []
    for paths, want_bad, name in cases:
        got = bool(check_paths(paths, "自检"))
        if got != want_bad:
            errs.append("自检失败：" + name + " 期望" + ("红" if want_bad else "绿")
                        + "，实得" + ("红" if got else "绿"))

    # ---- 端到端：临时 lake catalog + 一个指向**本仓外**的视图 → scan() 必须报出 ----
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="lakeview_selftest_"))
    # 🔴 2026-10-24 修：夹具原来硬编码 `F:/A-data/parquet_v2/adj_factor/*.parquet`（v1 遗留路径）。
    #    F 盘那目录已不存在 ⇒ DuckDB 在 `CREATE VIEW` 时 binder 就抛
    #    `IOException: No files found that match the pattern "F:/A-data/..."` ⇒ 整条端到端自检崩，
    #    门禁判红 —— 而判据本体（扫描 SQL 文本里的仓外路径）**根本没跑**。
    #    修法：在**盘外目录真造一个 parquet** 再建视图，判据语义不变（仍是"本仓外路径"），
    #    但不再依赖任何外部盘/旧目录的偶然存在。`C:/` 显式指定，避免 TEMP 被指到仓内。
    tmp_out = Path(tempfile.mkdtemp(prefix="lakeview_outside_", dir="C:/"))
    key = "__selftest__"
    try:
        import duckdb
        cat = tmp / "catalog.db"
        dat = tmp / "data"
        dat.mkdir()
        probe = tmp_out / "outside_probe.parquet"
        con = duckdb.connect()
        con.execute("LOAD ducklake")
        con.execute("LOAD sqlite")
        con.execute(f"ATTACH 'ducklake:sqlite:{cat.as_posix()}' AS t (DATA_PATH '{dat.as_posix()}')")
        con.execute(f"COPY (SELECT 1 AS a) TO '{probe.as_posix()}' (FORMAT PARQUET)")
        con.execute("CREATE VIEW t.bad_view AS "
                    f"SELECT * FROM read_parquet('{probe.as_posix()}')")
        con.close()
        LAKES[key] = Lake(key, cat, dat, "t", None)
        issues, _detail = scan()
        if not any("本仓外路径" in i for i in issues):
            errs.append("自检失败：端到端——临时 catalog 里的仓外视图未被 scan() 报出")
    except Exception as e:  # noqa: BLE001
        errs.append(f"自检失败：端到端异常 {type(e).__name__}: {e}")
    finally:
        LAKES.pop(key, None)
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp_out, ignore_errors=True)
    return errs


def _tables(cat: str) -> set:
    q = sqlite3.connect(f"file:{cat}?mode=ro", uri=True)
    try:
        return {r[0] for r in q.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        q.close()


def scan():
    issues = []
    detail = {}
    for key, lk in LAKES.items():
        cat = str(lk.catalog)
        if not os.path.exists(cat):
            detail[key] = {"exists": False}
            continue
        tabs = _tables(cat)
        q = sqlite3.connect(f"file:{cat}?mode=ro", uri=True)
        try:
            views = (q.execute("SELECT view_name, sql FROM ducklake_view WHERE end_snapshot IS NULL")
                     .fetchall() if "ducklake_view" in tabs else [])
            files = (q.execute("SELECT path FROM ducklake_data_file").fetchall()
                     if "ducklake_data_file" in tabs else [])
            meta = (q.execute("SELECT value FROM ducklake_metadata WHERE key='data_path'")
                    .fetchone() if "ducklake_metadata" in tabs else None)
        finally:
            q.close()

        n_bad = 0
        for name, sql in views:
            bad = check_paths(_abs_paths(sql), f"[{key}] 视图 {name}")
            issues += bad
            n_bad += len(bad)
        abs_files = [str(p).replace("\\", "/") for (p,) in files
                     if re.match(r"^[A-Za-z]:[\\/]", str(p))]
        for p in abs_files:
            if _outside(p):
                issues.append(f"[{key}] data_file 引用本仓外路径 {p}")
                n_bad += 1
        dp = str(meta[0]).replace("\\", "/") if meta and meta[0] else ""
        if dp and _outside(dp):
            issues.append(f"[{key}] ducklake_metadata.data_path 指向仓外 {dp}")
            n_bad += 1
        detail[key] = {"exists": True, "views": len(views), "data_files": len(files),
                       "data_path": dp, "violations": n_bad}
    return issues, detail


def main(argv: list) -> int:
    guard_argv(_KNOWN_FLAGS, __doc__, command="lake视图路径", allow_positional=False)
    as_json = "--json" in argv

    errs = self_test()
    if "--self-test" in argv:
        for e in errs:
            print(e)
        print("判据自检：" + ("PASS" if not errs else "FAIL"))
        if as_json:
            emit_verdict("lake视图路径", "PASS" if not errs else "ERROR", errs,
                         extra={"mode": "self-test"})
        return 0 if not errs else 1

    issues, detail = scan()
    print("【lake 视图路径】在役 lake 的视图/数据文件路径必须落在本仓（E:\\A-data）")
    for key, d in detail.items():
        if not d.get("exists"):
            print(f"  [{key}] catalog 不存在（退役/未建）—— 跳过")
            continue
        mark = "✓" if d["violations"] == 0 else "✗"
        print(f"  {mark} [{key}] 视图 {d['views']} 个 / data 文件 {d['data_files']} 个"
              f" / data_path={d['data_path']}")
    for i in issues:
        print(f"  ✗ {i}")
    print("  判据自检：" + ("PASS" if not errs else "FAIL" + str(errs)))

    verdict = "PASS" if (not issues and not errs) else "FAIL"
    notes = (issues + errs)[:20]
    if issues:
        notes.append("修法：对违规视图执行 CREATE OR REPLACE VIEW <名> AS <把旧盘符路径换成 E:/A-data>"
                     "（参考 工作区\\B2信号_20261009\\_repair_views.py）；"
                     "根治需把建视图处改成 OR REPLACE 并重编制品")
    print(f"  ==> {verdict}（违规 {len(issues)} 条）")
    if as_json:
        emit_verdict("lake视图路径", verdict, notes, extra={"detail": detail})
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
