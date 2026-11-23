# -*- coding: utf-8 -*-
r"""财务可重建性：`ducklake_fin.tsh_*` 九表**必须仍能在事实层找到全部键**（2026-10-22 新增）。

## 为什么需要（把一个"信念"变成一条判据）

`.agents\docs\备份体系.md` §1 长期写：`ducklake_fin` **不进任何档**，而 `tsh_*` 九表
（≈311 万行，已到期代理的**冻结基线**）**不可重建** ⇒ 同时"不可重建"和"零备份"。

2026-10-22 实测（本判据的原型脚本，只读）**推翻了后半句**：
九表的键集 **100% 被事实层 `D:\A-data\fact\<表>\*.parquet` 覆盖**（`tsh − fact = 0` 键，
且 fact 行数**更多**，因为它保留同值重复公告行）：

    tsh_income          417,258 行 / fact 421,045
    tsh_fina_indicator  508,199 / 512,625      tsh_fina_mainbz  751,189 / 755,155
    tsh_balancesheet    472,197 / 476,871      tsh_disclosure_date 300,559 / 301,543
    tsh_cashflow        394,988 / 397,233      tsh_forecast     144,099 / 145,120
    tsh_fina_audit       95,092 /  96,020      tsh_express       28,718 /  28,660

⇒ 真正缺的**不是数据**，而是 `业务层重建.py` 的 `fin` 三步链**第①步（建库 + 账本表 DDL）**。
所以：备份口径不用动（老板 2026-10-17 令不变），但"不可重建"这句话**不该再当成事实讲**。

## 判据

    R1 每张 `tsh_*` 表：`tsh` 的 DISTINCT 键集 ⊆ fact 同表键集 ⇒ 否则 FAIL（点名缺多少键）
    R2 fact 侧 parquet 目录/文件缺失 ⇒ **FAIL**（不是跳过 —— "读不到" ≠ "没丢"）
    R3 两张表都报行数（分母），便于人读与对拍
    R4 键集比较必须用 **DISTINCT 键**（不是整行）：fact 层故意保留同值重复公告行，
       整行比会得出"不一致"的假结论（这条是本判据唯一的口径陷阱）

## 为什么要一条判据而不是一句文档

事实层一旦丢那几列/几天（`财务免费源日更` 写坏、误删 `fact\income`），
**没人会记得** `fin` 曾经"不可重建"这件事 —— 而这条判据下一轮门禁就会红。

## 用法

    %PY% scripts\v2\质检\财务可重建性.py [--json] [--self-test]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import os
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

COMMAND = "财务可重建性"
ROOT = Path(r"E:\A-data")
FACT = Path(r"D:\A-data\fact")
#: (lake 表, 事实层目录, 键列)。键只取业务主键，**不取整行**（见 R4）
PAIRS: list[tuple[str, str, list[str]]] = [
    ("tsh_income", "income", ["ts_code", "end_date"]),
    ("tsh_balancesheet", "balancesheet", ["ts_code", "end_date"]),
    ("tsh_cashflow", "cashflow", ["ts_code", "end_date"]),
    ("tsh_express", "express", ["ts_code", "end_date"]),
    ("tsh_forecast", "forecast", ["ts_code", "end_date"]),
    ("tsh_fina_indicator", "fina_indicator", ["ts_code", "end_date"]),
    ("tsh_fina_audit", "fina_audit", ["ts_code", "end_date"]),
    ("tsh_fina_mainbz", "fina_mainbz", ["ts_code", "end_date"]),
    ("tsh_disclosure_date", "disclosure_date", ["ts_code", "end_date"]),
]

# 2026-11-18（DEF-20261110-40）：九张财务表的**清单正本** = `scripts/v2/财务规则.py::TABLES`
#   （此前本文件 PAIRS、`落地/财务视图重铸.py::TABLES`、`落地/财务数据落地.py::FIELDS` 各写一份，
#   加一张表要改三处）。下面这条断言把"三处必须同步"变成**模块加载即炸**：
#   `PAIRS` 的事实层目录集合必须与 `TABLES` **完全相等** ——
#   少一个 = 那张财务表没有可重建性对照（静默少判），多一个 = TABLES 漏登记。
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 财务规则 import TABLES as _FIN_TABLES                          # noqa: E402

_PAIRS_FACTS = {_fact for _tsh, _fact, _keys in PAIRS}
if set(_FIN_TABLES) != _PAIRS_FACTS:
    raise SystemExit(
        "财务可重建性：PAIRS 与 财务规则.py::TABLES 不一致（fail-closed）\n"
        f"  财务规则.py::TABLES = {list(_FIN_TABLES)}\n"
        f"  本文件 PAIRS 的事实层目录 = {sorted(_PAIRS_FACTS)}\n"
        f"  只在 TABLES：{sorted(set(_FIN_TABLES) - _PAIRS_FACTS)}\n"
        f"  只在 PAIRS：{sorted(_PAIRS_FACTS - set(_FIN_TABLES))}\n"
        "→ 加/删财务表请改 财务规则.py，并同步这里的 PAIRS（否则这张表没有可重建性对照）"
    )


def _con():
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    import duckdb                                                    # noqa: PLC0415
    from lakedb import lake_attach                                   # noqa: PLC0415
    con = duckdb.connect()
    for s in ("autoinstall_known_extensions", "autoload_known_extensions"):
        con.execute(f"SET {s}=false")
    lake_attach(con, "fin", ro=True, use=False)
    return con


def scan(fact_root: Path = FACT) -> dict:
    """采集事实：逐表 (tsh 行数, fact 行数, tsh-only 键数, fact-only 键数, 错误)。"""
    con = _con()
    rows: list[dict] = []
    for tsh, fact, keys in PAIRS:
        k = ", ".join(keys)
        d = fact_root / fact
        glob = (d / "**" / "*.parquet").as_posix()
        rec = {"tsh": tsh, "fact": fact, "keys": keys, "err": None,
               "n_tsh": None, "n_fact": None, "only_tsh": None, "only_fact": None}
        if not d.is_dir() or not any(d.rglob("*.parquet")):
            rec["err"] = f"事实层缺目录或没有 parquet：{d}"
            rows.append(rec)
            continue
        try:
            rec["n_tsh"] = con.execute(f"select count(*) from fin.{tsh}").fetchone()[0]
            rec["n_fact"] = con.execute(
                f"select count(*) from read_parquet('{glob}')").fetchone()[0]
            rec["only_tsh"] = con.execute(f"""
                select count(*) from (
                  select distinct {k} from fin.{tsh}
                  except select distinct {k} from read_parquet('{glob}')
                )""").fetchone()[0]
            rec["only_fact"] = con.execute(f"""
                select count(*) from (
                  select distinct {k} from read_parquet('{glob}')
                  except select distinct {k} from fin.{tsh}
                )""").fetchone()[0]
        except Exception as e:                                         # noqa: BLE001
            rec["err"] = f"{type(e).__name__}: {e}"
        rows.append(rec)
    return {"fact_root": str(fact_root), "rows": rows}


def judge(facts: dict) -> dict:
    """判读（纯函数）。"""
    fails: list[str] = []
    warns: list[str] = []
    for r in facts.get("rows", []):
        if r.get("err"):
            fails.append(f"R2 {r['tsh']}：{r['err']}（**读不到 ≠ 没丢**，不许当通过）")
            continue
        if r["only_tsh"]:
            fails.append(f"R1 {r['tsh']}：有 {r['only_tsh']} 个键**只在 lake、事实层没有** "
                         f"⇒ 这张表已不可重建（{r['n_tsh']} 行 / fact {r['n_fact']} 行）")
        # R3 **只报数不判档**：fact 行数可以少于 lake（`tsh_express` 实测 28,660 < 28,718 ——
        # lake 侧留着 77 个实体的同值重复公告行）。行数差不是缺陷，判据只认键集（R1）；
        # 否则就是天天挂着的 WARN（假红训练人忽略告警）。行数已在上方那张表里逐表打印。
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_tables": len(facts.get("rows", []))}


def _self_test() -> int:
    """判据自证：**5 例**（纯函数喂合成事实）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    ok_row = {"tsh": "tsh_income", "fact": "income", "err": None,
              "n_tsh": 100, "n_fact": 120, "only_tsh": 0, "only_fact": 20}
    j = judge({"rows": [ok_row]})
    chk("① fact 覆盖 tsh 键 ⇒ PASS", j["verdict"] == "PASS", j["verdict"])

    j = judge({"rows": [{**ok_row, "only_tsh": 3}]})
    chk("② tsh 有 3 个键事实层没有 ⇒ FAIL 且点名表", j["verdict"] == "FAIL"
        and "tsh_income" in j["fails"][0], j["fails"][:1])

    j = judge({"rows": [{**ok_row, "err": "事实层缺目录或没有 parquet：D:\\x"}]})
    chk("③ 事实层缺目录 ⇒ FAIL（不是静默跳过）",
        j["verdict"] == "FAIL" and "读不到" in j["fails"][0], j["fails"][:1])

    j = judge({"rows": [{**ok_row, "n_fact": 90}]})
    chk("④ fact 行数偏少但键集覆盖 ⇒ PASS（行数差不算缺陷，只认键集）",
        j["verdict"] == "PASS" and not j["warns"], j["verdict"])

    j = judge({"rows": [ok_row, {**ok_row, "tsh": "tsh_cashflow", "only_tsh": 1}]})
    chk("⑤ 多表一起判：任一表红 ⇒ 整体 FAIL", j["verdict"] == "FAIL", j["verdict"])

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
    ap.add_argument("--self-test", action="store_true", help="判据自证（5 例）")
    ap.add_argument("--fact-root", default=str(FACT), help="事实层根（默认 D:\\A-data\\fact）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    facts = scan(Path(a.fact_root))
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND,
                          "data": {**res, "rows": facts["rows"]}}, ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 事实层 {facts['fact_root']}（{res['n_tables']} 张 tsh_* 表）")
    print(f"  {_wljust('表', 22)} {_wrjust('lake 行', 9)} {_wrjust('fact 行', 9)}  {_wrjust('lake 独有键', 10)}  判定")
    for r in facts["rows"]:
        if r.get("err"):
            print(f"  {r['tsh']:22s} {'—':>9s} {'—':>9s}  {'—':>10s}  ✗ {r['err'][:40]}")
            continue
        mark = "✓" if not r["only_tsh"] else "✗"
        print(f"  {r['tsh']:22s} {r['n_tsh']:9d} {r['n_fact']:9d}  {r['only_tsh']:10d}  {mark}")
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["fails"]:
        print("  处置：① 先查事实层这几张表的目录/水位（`财务免费源日更.py --status`）；"
              "② 若 lake 里确有多出的键而源侧已不可取 ⇒ 这是**真丢**，"
              "按老板口径登记进 `_state` 并以 `--json` 的 rows 为凭据")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
