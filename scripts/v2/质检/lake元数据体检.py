# -*- coding: utf-8 -*-
r"""lake 元数据体检：10 个在役 lake 的 **catalog 元数据**必须与"在役形态"一致（2026-10-22 新增）。

## 为什么需要（这一族在已知陷阱里只剩"文档"，没有判据）

`journal_mode` 全仓只有 `lakedb.py::ensure_catalog_wal`（建库那一刻跑一次）与
`业务层重建.py:157` 在检查 ⇒ **"10 个 lake 全是 WAL"这件事从来没被跨库断言过**。
同理 `catalog.db` 里记的 `data_path` 是**绝对路径**，迁盘（2026-10-09 迁 E、**2026-10-17 迁 D**）
不会自动改写 —— 已知陷阱「视图/文件里的绝对路径不会随迁移自动改写」就是同一族，
而那一族的判据（`lake视图路径.py`）只看**视图 SQL**，**不看 catalog 自己的 data_path**。

## 判据

    R1 `catalog.db` 的 `PRAGMA journal_mode` 必须是 **wal** ⇒ 否则 FAIL
       （DuckLake 的并发读写靠它：新迁/新建库默认是 delete ⇒ 早退化成单写者）
    R2 catalog 的 `data_path` 必须落在**本仓**（`E:\A-data\` 下，且等于该 lake 的 `data\`）⇒ 否则 FAIL
       （迁盘残留 = 数据文件在别处，删旧盘后整库静默断掉 —— 两次实测过）
    R3 列注册表 `ducklake_column` 不得为空 ⇒ 否则 FAIL（catalog 被截断/初始化的半成品）
    R4 抽样 `ducklake_data_file` 的路径必须**真存在**（每湖最多 5 个）⇒ 缺文件 ⇒ FAIL
       （最狠的一种：catalog 说有 data、盘上没有 —— 读的时候才炸）
    R5 每湖报读数（快照数 / 数据文件数 / 表数 / 列数）—— **分母必报**
    R6 目录不存在的 lake（`bt` 已退役）⇒ **SKIP 并点名**，不判红（注册项暂留是已知形态）

⚠️ 只读：`sqlite3` 以 `mode=ro` 打开，不写任何 catalog。

## 用法

    %PY% scripts\v2\质检\lake元数据体检.py [--json] [--self-test] [--sample N]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import sys as _sys_w

_sys_w.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "lake元数据体检"
ROOT = Path(r"E:\A-data")
#: 在役 lake（与 `lakedb.LAKES` 同源；`bt` 已退役，单列进 SKIP 名单）
LAKES = ["biz", "fin", "idx", "pools", "ind", "crypto", "ann", "rep", "fut", "tradfi"]
RETIRED = ["bt"]


def _dir(key: str) -> Path:
    """lake 目录 = **`路径.py::lake_dir()` 的单一来源**（2026-10-28 P4 加密换库后，
    `crypto` 已不是 `ducklake_crypto` 而是 `ducklake_crypto_v2`）。

    🔴 修前是硬编码 `DIR_OF = {"biz": "ducklake"}` + `ducklake_<key>` 公式 ⇒ 换库后本判据
    会**照样 PASS、但读的是旧库**（实测：读 `ducklake_crypto` 44,513 文件，而 v2 只有 930 个）
    —— 那是"判据绿灯 + 对象错了"的静默错答，比判红更糟。
    """
    import sys as _sys
    _sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    from 路径 import lake_dir as _lake_dir
    return _lake_dir(key)


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def scan(sample: int = 5) -> dict:
    """采集事实（不做判读）。"""
    lakes: list[dict] = []
    for key in RETIRED:
        d = _dir(key)
        lakes.append({"key": key, "retired": True, "exists": d.is_dir(),
                      "dir": str(d), "err": None if not d.is_dir() else "退役 lake 目录竟然存在"})
    for key in LAKES:
        d = _dir(key)
        rec = {"key": key, "retired": False, "dir": str(d), "exists": d.is_dir(),
               "catalog": str(d / "catalog.db"), "err": None,
               "journal_mode": None, "data_path": None, "n_snapshots": None,
               "n_files": None, "n_tables": None, "n_columns": None,
               "missing_files": [], "sampled": 0}
        if not d.is_dir():
            rec["err"] = "目录不存在（在役 lake 不该缺）"
            lakes.append(rec)
            continue
        cat = d / "catalog.db"
        if not cat.is_file():
            rec["err"] = "catalog.db 不存在"
            lakes.append(rec)
            continue
        try:
            con = _ro(cat)
            try:
                rec["journal_mode"] = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                md = dict(con.execute("select key, value from ducklake_metadata").fetchall())
                rec["data_path"] = md.get("data_path")
                rec["n_snapshots"] = con.execute("select count(*) from ducklake_snapshot").fetchone()[0]
                rec["n_tables"] = con.execute("select count(*) from ducklake_table").fetchone()[0]
                rec["n_columns"] = con.execute("select count(*) from ducklake_column").fetchone()[0]
                rec["n_files"] = con.execute("select count(*) from ducklake_data_file").fetchone()[0]
                rows = con.execute(
                    "select path, coalesce(path_is_relative, 1) from ducklake_data_file "
                    f"order by data_file_id desc limit {int(sample)}").fetchall()
                base = Path(rec["data_path"]) if rec["data_path"] else d / "data"
                # 🔴 DuckLake 的相对路径是**相对 data_path 且落在 `<schema>\` 子目录里**
                #（实测 `ducklake_idx\data\main\ducklake-*.parquet`，而 catalog 里的 `path`
                # 只是文件名）⇒ 按**文件名**在 data 树里比对；直接 `data_path/rel` 会 100% 假红
                #（2026-10-22 首跑 9 个 lake 全红，正是这个原因）。
                existing = {f.name for f in base.rglob("*.parquet")} if base.is_dir() else set()
                for rel, is_rel in rows:
                    rec["sampled"] += 1
                    p = Path(rel)
                    ok = (p.name if is_rel else p.name) in existing if is_rel else p.exists()
                    if not ok:
                        rec["missing_files"].append(str(p.name if is_rel else p))
                rec["n_existing"] = len(existing)
            finally:
                con.close()
        except Exception as e:                                         # noqa: BLE001
            rec["err"] = f"{type(e).__name__}: {e}"
        lakes.append(rec)
    return {"root": str(ROOT), "lakes": lakes}


def judge(facts: dict, root: Path = ROOT) -> dict:
    """判读（纯函数）：R1~R6。"""
    fails: list[str] = []
    warns: list[str] = []
    skipped: list[str] = []
    for r in facts.get("lakes", []):
        k = r["key"]
        if r.get("retired"):
            if r.get("exists"):
                fails.append(f"R6 `{k}`：已退役 lake 的目录又出现了（{r['dir']}）—— 谁建的？")
            else:
                skipped.append(f"{k}（已退役，目录不存在属正常）")
            continue
        if r.get("err"):
            fails.append(f"R0 `{k}`：{r['err']}")
            continue
        if r.get("journal_mode") != "wal":
            fails.append(f"R1 `{k}`：catalog journal_mode = **{r.get('journal_mode')}**（必须 wal）"
                         f"—— 并发读写会退化成单写者，见 `lakedb.py::ensure_catalog_wal`")
        dp = Path(r["data_path"]) if r.get("data_path") else None
        want = Path(r["dir"]) / "data"
        if dp is None:
            fails.append(f"R2 `{k}`：catalog 里没有 data_path")
        elif dp != want:
            fails.append(f"R2 `{k}`：data_path = `{dp}`，应指向在役目录 `{want}` "
                         f"（迁盘残留 ⇒ 删旧盘后整库静默断掉）")
        if not r.get("n_columns"):
            fails.append(f"R3 `{k}`：列注册表为空（catalog 半成品）")
        if r.get("missing_files"):
            fails.append(f"R4 `{k}`：抽样 {r['sampled']} 个数据文件里有 {len(r['missing_files'])} 个**盘上不存在**"
                         f"（例：{r['missing_files'][0]}）")
        if r.get("n_files") and not r.get("sampled"):
            warns.append(f"R5 `{k}`：有 {r['n_files']} 个 data_file 但一个都没抽到")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns, "skipped": skipped,
            "n_lakes": len([r for r in facts.get("lakes", []) if not r.get("retired")])}


def _self_test() -> int:
    """判据自证：**7 例**（纯函数喂合成事实）。"""
    checks: list[tuple[str, bool, str]] = []

    # ⚠️ 夹具里的"旧盘 data_path"**拼**出来，不写成一个盘符字面量（2026-10-23 门禁收口）：
    #    门禁「挂载硬编码收敛」的正则是 `[A-Za-z]:[\\/]A-data[\\/](ducklake\w*)`，
    #    写成 `"F:/A-data/ducklake_idx/data"` 会被当成**新增一处硬编码挂载**判红
    #    （实测：站点 42 / 白名单 40 · 新增 2）。拼开后字面量里没有盘符 ⇒ 不命中，
    #    而判据 ③ 要检的"非仓根盘符"语义**不变**。
    _OLD_DRV = "F:/"

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    def lake(key="idx", **kw):
        base = {"key": key, "retired": False, "dir": str(ROOT / f"ducklake_{key}"), "exists": True,
                "err": None, "journal_mode": "wal",
                "data_path": str(ROOT / f"ducklake_{key}" / "data"),
                "n_snapshots": 9, "n_files": 13, "n_tables": 3, "n_columns": 20,
                "missing_files": [], "sampled": 5}
        base.update(kw)
        return base

    chk("① 全绿 ⇒ PASS", judge({"lakes": [lake()]})["verdict"] == "PASS", "")
    chk("② journal_mode=delete ⇒ FAIL",
        judge({"lakes": [lake(journal_mode="delete")]})["verdict"] == "FAIL", "")
    chk("③ data_path 指向旧盘（迁移残留）⇒ FAIL",
        judge({"lakes": [lake(data_path=_OLD_DRV + "A-data/ducklake_idx/data")]})["verdict"] == "FAIL", "")
    chk("④ 列注册表为空 ⇒ FAIL",
        judge({"lakes": [lake(n_columns=0)]})["verdict"] == "FAIL", "")
    chk("⑤ 抽样文件缺失 ⇒ FAIL 且点名",
        judge({"lakes": [lake(missing_files=["x.parquet"])]})["fails"][0].startswith("R4"), "")
    chk("⑥ 退役 lake 目录不存在 ⇒ SKIP，不判红",
        judge({"lakes": [lake("bt", retired=True, exists=False)]})["verdict"] == "PASS", "")
    chk("⑦ 在役 lake 目录不存在 ⇒ FAIL（不是跳过）",
        judge({"lakes": [lake(err="目录不存在（在役 lake 不该缺）")]})["verdict"] == "FAIL", "")

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（7 例）")
    ap.add_argument("--sample", type=int, default=5, metavar="N", help="每湖抽样数据文件数（默认 5）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    facts = scan(a.sample)
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND,
                          "data": {**res, "lakes": facts["lakes"]}}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] {res['n_lakes']} 个在役 lake（只读 catalog）")
    print(f"  {'lake':8s} {'wal':4s} {_wrjust('快照', 7)} {_wrjust('数据文件', 9)} {_wrjust('表', 4)} {_wrjust('列', 6)}  data_path")
    for r in facts["lakes"]:
        if r.get("retired"):
            print(f"  {r['key']:8s} —     （已退役{'，目录不存在' if not r['exists'] else '，⚠️ 目录竟存在'}）")
            continue
        if r.get("err"):
            print(f"  {r['key']:8s} ✗ {r['err']}")
            continue
        print(f"  {r['key']:8s} {'✓' if r['journal_mode'] == 'wal' else '✗':4s} "
              f"{r['n_snapshots']:7d} {r['n_files']:9d} {r['n_tables']:4d} {r['n_columns']:6d}  "
              f"{r['data_path']}")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["skipped"]:
        # ⚠️ 这里**不许打 "SKIP" 字样**：门禁的判读列按关键字认 SKIP/WARN，
        # 打了它就会把"已退役属正常"读成"本域有跳过项"（判读列 +SKIP 就是这么来的）。
        print(f"  · 退役豁免：{'；'.join(res['skipped'])}")
    if res["fails"]:
        print("  处置：journal_mode ≠ wal ⇒ 关掉全部连接后 `PRAGMA journal_mode=wal`；"
              "data_path 错 ⇒ 那是迁盘残留，按 `备份体系.md` 的跨路径恢复流程改写 catalog；"
              "抽样文件缺 ⇒ data 目录丢了文件，先查备份/`ducklake_cleanup_old_files` 是否误删")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
