# -*- coding: utf-8 -*-
"""池库体检 —— 池资产台账 + pit 真伪 + 区间守恒审计（人机双接口）

用途：给股票池子系统一个固定体检口。回答四件事：
  ① 有哪些池、什么性质（kind/pit/asof/规模/来源）；
  ② pit=true 的池是不是真时点（成员集是否随日期变化——恒定即高度可疑）；
  ③ index_cons_history 各指数区间是否自洽（重叠 / 抽样日成员数守恒）；
  ④ 下游该怎么消费（pool: + universe_mode=daily 一行引用；静态池需知情）。

用法：
    python 池库体检.py                 # 人读表格（非 tty / NO_COLOR 同样纯文本）
    python 池库体检.py --json          # 机器接口（envelope schema=1）
    python 池库体检.py --out 台账.md    # 另写 Markdown 台账
    python 池库体检.py --db <lake 目录> # 体检非产线池库（新建池/scratch lake；无 index_cons_history 时自动跳过该项）

退出码：0 全过（可含静态池提示）/ 1 有硬断言未过 / 2 bad_args / 3 error
"""
from __future__ import annotations

# ── stdout/stderr 编码兜底（项目惯例：Windows 管道下按 locale cp936 编码，
#    打印 ✓/✗/❌ 会 UnicodeEncodeError 且 --json envelope 丢失；统一转 UTF-8）──
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import re
import sys
from datetime import date, timedelta

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach          # noqa: E402

EXPECT_INDEX_SIZE = {"000300": 300, "000905": 500, "000906": 800, "000852": 1000,
                     "000510": 500}          # 000510 于 2026-10-01 补（此前缺失 → A500 恒判 ok）
SAMPLE_DATES = ("2024-01-02", "2025-01-02", "2026-07-14")
# pit 真伪对拍的两个时点（相隔足够远，真实时点池成员集必然变化）
PIT_PROBE = ("2024-01-02", "2026-07-14")


def _members_at(con, pool: str, d: str) -> set:
    rows = con.execute(
        "SELECT DISTINCT ts_code FROM pool_members WHERE pool = ? "
        "AND valid_from <= CAST(? AS DATE) "
        "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE)",
        [pool, d, d]).fetchall()
    return {r[0] for r in rows}


def _members_at_index(con, index_code: str, d: str) -> set:
    rows = con.execute(
        "SELECT DISTINCT ts_code FROM index_cons_history WHERE index_code = ? "
        "AND valid_from <= CAST(? AS DATE) "
        "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE)",
        [index_code, d, d]).fetchall()
    return {r[0] for r in rows}


def _attach(con, db: str | None) -> str:
    """挂池库：缺省 = 在役 lake（注册表键 pools）；`--db <目录>` = 按目录挂（非产线/scratch lake）。
    两种方式都让表名无前缀可用（USE pools），脚本其余查询零改动。"""
    if not db:
        lake_attach(con, "pools", ro=True, use=True)
        return "(在役 ducklake_pools)"
    from pathlib import Path
    p = Path(db)
    cat = p / "catalog.db"
    if not cat.exists():
        raise SystemExit(f"[bad_args] {p} 下没有 catalog.db —— 不是 DuckLake 目录（--db 传 lake 目录）")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(
        f"ATTACH 'ducklake:sqlite:{cat.as_posix()}' AS pools "
        f"(DATA_PATH '{(p / 'data').as_posix()}', READ_ONLY)")
    con.execute("USE pools")
    return str(p)


def audit(db: str | None = None) -> dict:
    con = duckdb.connect()
    db_desc = _attach(con, db)
    try:
        pools = con.execute(
            "SELECT name, kind, pit, asof_date, description, source FROM pools "
            "ORDER BY kind DESC, name").fetchall()
        out_pools, errors, warnings = [], [], []
        for name, kind, pit, asof, desc, src in pools:
            n_seg, n_code, d0, d1 = con.execute(
                "SELECT count(*), count(DISTINCT ts_code), min(valid_from), "
                "max(COALESCE(valid_to, DATE '9999-12-31')) FROM pool_members "
                "WHERE pool = ?", [name]).fetchone()
            item = {"name": name, "kind": kind, "pit": bool(pit),
                    "asof": str(asof) if asof else None,
                    "segments": int(n_seg), "codes": int(n_code),
                    "span": [str(d0), str(d1)], "source": src, "description": desc}
            # 池库卫生（2026-10-03 review doc-pool-probe-row）：
            # ① 规则池必须声明 pit=true —— 规则 SQL 由 index_cons_history 等**时点区间**驱动，
            #    pit=false 会让 universe_mode="daily" 的消费侧拿不到逐日成分却毫无提示；
            # ② 探针/临时池不得留在产线库：实测曾遗留 `__probe_no_such_pool__`
            #    （kind=rule / pit=false / rule_sql='SELECT 1 AS ts_code' / 0 成员），
            #    打破「40 池 = 11 规则池全 pit=true + 29 静态池」，而体检按 pit 分支把它
            #    误归成"静态池 warning" ⇒ **门禁恒绿**（多一个池比少一个池更难发现）。
            if kind == "rule" and not pit:
                errors.append(f"{name}: kind=rule 但 pit=false（规则池必须声明时点）")
            if "probe" in name.lower() or name.startswith("_"):
                errors.append(f"{name}: 疑似探针/临时池留在产线库（名字含 probe 或以 _ 开头）"
                              "—— 请 `strategy pool drop <名> --yes`")
            if pit:
                a = _members_at(con, name, PIT_PROBE[0])
                b = _members_at(con, name, PIT_PROBE[1])
                item["pit_probe"] = {"d0": PIT_PROBE[0], "n0": len(a),
                                    "d1": PIT_PROBE[1], "n1": len(b),
                                    "same": a == b,
                                    "jaccard": round(len(a & b) / max(len(a | b), 1), 4)}
                if a == b:
                    errors.append(f"{name}: pit=true 但 {PIT_PROBE[0]} 与 {PIT_PROBE[1]} "
                                  "成员集完全相同（真时点池应随时点变化；疑静态伪装）")
            else:
                warnings.append(f"{name}: 静态池（pit=false, asof={item['asof']}）——"
                                "成分前视，知情使用；要时点正确请用 pit=true 池 + universe_mode=daily")
            out_pools.append(item)

        # ③ 池集合 vs 台账（同上 review）：台账是人读正本，库多/台账多都说明"改池没更新台账"。
        #    只在产线库比（--db 指向 scratch lake 时无台账可言）。
        if not db:
            try:
                from pathlib import Path as _P
                _ledger = _P(r"E:\A-data\.agents\skills\pool-cli\references\池资产台账.md")
                if _ledger.exists():
                    names_lib = {p["name"] for p in out_pools}
                    names_led = set()
                    for _ln in _ledger.read_text(encoding="utf-8").splitlines():
                        _m = re.match(r"^\|\s*([A-Za-z0-9_]+)\s*\|\s*(static|rule)\s*\|", _ln)
                        if _m:
                            names_led.add(_m.group(1))
                    if names_led:
                        _only_lib = sorted(names_lib - names_led)
                        _only_led = sorted(names_led - names_lib)
                        if _only_lib or _only_led:
                            errors.append(
                                f"池库与台账不一致：库多 {_only_lib} / 台账多 {_only_led}"
                                "（改池后请重跑 池库体检.py --out <台账路径> 更新台账）")
                else:
                    warnings.append(f"台账不存在（{_ledger}）—— 跳过池集合比对")
            except Exception as _e:                                     # noqa: BLE001
                warnings.append(f"台账比对失败（{type(_e).__name__}: {_e}）")

        idx_rows = []
        # index_cons_history 只在产线池库有；--db 指向 scratch lake 时跳过（不是错误）
        try:
            idx_codes = [r[0] for r in con.execute(
                "SELECT DISTINCT index_code FROM index_cons_history ORDER BY 1").fetchall()]
        except Exception as e:                                          # noqa: BLE001
            idx_codes = []
            warnings.append(f"index_cons_history 不可用（{type(e).__name__}: {e}）—— "
                            "跳过指数区间审计（--db 指向非产线库时属正常）")
        for idx in idx_codes:
            seg, ncode, overlap = con.execute("""
                WITH x AS (SELECT ts_code, valid_from, valid_to,
                                  lead(valid_from) OVER (PARTITION BY ts_code ORDER BY valid_from) nxt
                           FROM index_cons_history WHERE index_code = ?)
                SELECT (SELECT count(*) FROM index_cons_history WHERE index_code = ?),
                       (SELECT count(DISTINCT ts_code) FROM index_cons_history WHERE index_code = ?),
                       (SELECT count(*) FROM x WHERE nxt IS NOT NULL
                         AND (valid_to IS NULL OR nxt <= valid_to))
            """, [idx, idx, idx]).fetchone()
            idx_floor = con.execute(
                "SELECT min(valid_from) FROM index_cons_history WHERE index_code = ?",
                [idx]).fetchone()[0]
            samples = []
            for ds in SAMPLE_DATES:
                n = len(_members_at_index(con, idx, ds))
                exp = EXPECT_INDEX_SIZE.get(idx)
                if exp and idx_floor and date.fromisoformat(ds) < idx_floor:
                    # 抽样日早于该指数 floor（如 A500 floor=2024-12-14）→ 空属正常，不判
                    samples.append({"date": ds, "n": n, "expect": None, "ok": True})
                    continue
                ok = (exp is None) or abs(n - exp) <= max(2, 0.005 * exp)
                samples.append({"date": ds, "n": n, "expect": exp, "ok": bool(ok)})
                if not ok:
                    errors.append(f"index {idx}: {ds} 成员数 {n} != 期望 {exp}（抽样守恒未过）")
                elif exp and n != exp:
                    # 🔴 2026-10-05 review DATA-DOMAINS-01：容差 max(2, 0.005*exp) 会把**真实超编**
                    # 吞成 PASS —— 实测 index_cons_history/pool_members 里 000905 = 501（exp 500）、
                    # 000906 = 801（exp 800），**各连续 707 天**（2022-01-01~2023-12-08）；而池库体检的
                    # 3 个抽样日全在 2023-12-09 之后 ⇒ 一直看不见。现口径：容差内但 ≠ 期望 ⇒ 记
                    # warning（进报告与 --json；判红需同步修池数据，属独立任务）。
                    warnings.append(f"index {idx}: {ds} 成员数 {n} != 期望 {exp}"
                                      f"（在容差 {max(2, 0.005 * exp):.1f} 内，需复核是否真实超编）")
            if overlap:
                errors.append(f"index {idx}: 存在 {overlap} 段区间重叠（同一票同期重复在池）")
            # 顶段断崖断言（2026-10-01 新增）：锚点日之后单时点成员数不应塌缩。
            # 背景：重建脚本曾把"锚点后无调出事件"的顶段误闭合在锚点日，使全部中证池在
            # 锚点日之后腰斩（实测 csi800_pit 800→384、csi1000_pit 1000→352），而抽样日
            # 全在锚点之前 → 体检恒报 0 硬失败。此断言用"最后一个闭合日 vs 其后 7 天"捕捉。
            cliff = {}
            last_closed = con.execute(
                "SELECT max(valid_to) FROM index_cons_history "
                "WHERE index_code = ? AND valid_to IS NOT NULL", [idx]).fetchone()[0]
            if last_closed:
                d1 = last_closed + timedelta(days=7)
                n0 = len(_members_at_index(con, idx, str(last_closed)))
                n1 = len(_members_at_index(con, idx, str(d1)))
                cliff = {"cliff_probe": {"d0": str(last_closed), "n0": n0, "d1": str(d1), "n1": n1}}
                exp = EXPECT_INDEX_SIZE.get(idx)
                if exp and n0 >= 0.9 * exp and n1 < 0.9 * n0:
                    errors.append(
                        f"index {idx}: 顶段断崖 —— {last_closed} 在池 {n0} 只，{d1} 骤降至 {n1} 只"
                        "（疑顶段被误闭合在锚点日；跑 scripts\\v2\\落地\\中证成分区间重建.py "
                        "重建后 refresh 各池）")
            idx_rows.append({"index_code": idx, "segments": int(seg), "codes": int(ncode),
                             "overlap": int(overlap), "samples": samples, **cliff})
        return {"db": db_desc, "pools": out_pools, "indices": idx_rows,
                "errors": errors, "warnings": warnings,
                "checked_at": date.today().isoformat()}
    finally:
        con.close()


def render_md(data: dict) -> str:
    L = ["# 股票池资产台账（池库体检输出）", "",
         f"> 生成 {data['checked_at']}；库：{data.get('db', '—')}；"
         "源：scripts/v2/质检/池库体检.py（人机双接口，可重复运行）", "",
         "## 池清单", "",
         "| 池 | 类型 | pit | asof | 区间段 | 只数 | 时点对拍(2024→2026) | 下游用法 |",
         "|:--|:--|:--|:--|--:|--:|:--|:--|"]
    for p in data["pools"]:
        probe = "—"
        if p["pit"]:
            pr = p["pit_probe"]
            probe = f"{pr['n0']}→{pr['n1']}" + ("" if not pr["same"] else " ⚠不变")
        use = ('universe=["pool:%s"] + universe_mode="daily"' % p["name"]) if p["pit"] else \
              "静态（无时点）：知情使用，勿用于时点严格回测"
        L.append(f"| {p['name']} | {p['kind']} | {'✓' if p['pit'] else '✗'} | "
                 f"{p['asof'] or '—'} | {p['segments']} | {p['codes']} | {probe} | {use} |")
    L += ["", "## index_cons_history 区间审计", "",
          "| 指数 | 段数 | 只数 | 重叠段 | " + " | ".join(SAMPLE_DATES) + " |",
          "|:--|--:|--:|--:|" + "--:|" * len(SAMPLE_DATES)]
    for r in data["indices"]:
        cells = " | ".join(f"{s['n']}" + ("" if s["ok"] else " ✗") for s in r["samples"])
        L.append(f"| {r['index_code']} | {r['segments']} | {r['codes']} | {r['overlap']} | {cells} |")
    L += ["", "## 结论", ""]
    L += [f"- 硬断言未过：{len(data['errors'])} 项"] + [f"  - ❌ {e}" for e in data["errors"]]
    L += [f"- 提示：{len(data['warnings'])} 项"] + [f"  - ⚠️ {w}" for w in data["warnings"]]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="池库体检（台账 + pit 真伪 + 区间守恒）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="另写 Markdown 台账到该路径")
    ap.add_argument("--db", help="池库 lake 目录（缺省 = 在役 ducklake_pools；"
                                 "给目录可体检 scratch/新建池库）")
    try:
        args = ap.parse_args()
    except SystemExit as e:
        # argparse 的 `--help` 走 SystemExit(0)（正常退出），真用法错误才是 2 ——
        # 2026-10-01 全项目 review：原 `return 2` 把 --help 也判成 bad_args，
        # 是 CLI接口规范 §6「-h/--help rc=0」在 36 个脚本里仅有的 2 例例外之一。
        return 0 if e.code in (0, None) else 2
    try:
        data = audit(args.db)
    except Exception as e:                                          # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "池库体检",
                          "error": {"code": "error",
                                    "message": f"{type(e).__name__}: {e}"}},
                         ensure_ascii=False))
        return 3
    md = render_md(data)
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(md, encoding="utf-8")
    if args.json:
        # 单行 envelope（2026-10-01 全项目 review 修复）：原 `indent=1` 输出多行 pretty JSON，
        # 违反本项目「envelope 追加在最后一行」的机器接口约定（调用方按最后一行解析会拿到
        # `}`）；CLI接口规范 §1 的 schema=1 也按单行理解。
        print(json.dumps({"schema": 1, "ok": not data["errors"], "command": "池库体检",
                          "data": data}, ensure_ascii=False))
    else:
        print(md)
        if args.out:
            print(f"（台账已写入 {args.out}）")
    return 1 if data["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())