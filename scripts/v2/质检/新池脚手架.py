# -*- coding: utf-8 -*-
r"""新池脚手架 —— 模板生成 + 逐步判据 + 收尾清单（**默认只出计划，不写库**）

配合 `.agents\skills\pool-cli\references\新增池指南.md`（口径正本）；本脚本把那份清单变成可执行流程。

用法：
    :: 1) 只出计划（不动库）：生成模板 + 打印五步命令与判据
    python 新池脚手架.py --name mypool --type rule --desc "中证800∩主板(真时点)" --out-dir <任务目录>
    python 新池脚手架.py --name mypool --type static --desc "研究名单快照" --out-dir <任务目录>

    :: 2) 真落地（--run）：create --check → refresh/import → resolve 自检（非 0 才算过）
    python 新池脚手架.py --name mypool --type rule --sql-file rule.sql --desc "…" --out-dir <目录> --run [--db <lake>]
    python 新池脚手架.py --name mypool --type static --csv codes.csv --desc "…" --out-dir <目录> --run [--db <lake>]

    :: 3) 机器接口
    python 新池脚手架.py --name mypool --type rule --out-dir <目录> --json

退出码：0 全过 / 1 有硬失败（resolve 为 0、refresh 失败等）/ 2 bad_args / 3 error
"""
from __future__ import annotations

import sys as _sys_enc
for _s in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import re
import sys
import subprocess
import time
from pathlib import Path

EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
DEFAULT_DB = r"E:\A-data\ducklake_pools"
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
Q = chr(34)          # 双引号（拼"可直接照抄的命令"时用，避免 f-string 里嵌套同类引号）

SQL_TEMPLATE = """-- 新池规则 SQL 模板（口径见 pool-cli/references/新增池指南.md §2）
-- 契约：单条 SELECT；首列必须叫 ts_code；1 列=全区间常量（pit=false）或
--       3 列 (ts_code, valid_from, valid_to)（pit=true 真时点）
-- ⚠️ 本 SQL 在 Rust 引擎内嵌 DuckDB 里执行（函数集与 Python 侧不同）；
--    biz.stock_universe.list_date 是 BIGINT(19910403)，必须显式转换：
--      make_date(list_date // 10000, (list_date // 100) % 100, list_date % 100)   -- 最稳（纯算术）
--      try_strptime(CAST(list_date AS VARCHAR), '%Y%m%d')::DATE                   -- 等价（须 CAST）
SELECT ts_code,
       make_date(list_date // 10000, (list_date // 100) % 100, list_date % 100) AS valid_from,
       NULL AS valid_to
FROM biz.stock_universe
WHERE is_delisted = false AND list_date IS NOT NULL;
"""

CSV_TEMPLATE = """# asof: {asof}
# 说明：静态池模板（无时点、成分前视；asof 仅 provenance）
# 每行一个代码：6 位裸码会自动补后缀（600519 → 600519.SH）
600519
000001.SZ
"""


def cli(*args, db: str) -> tuple[int, dict, str]:
    p = subprocess.run([EXE, "pool", *args, "--db", db, "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "").strip().splitlines()
    try:
        j = json.loads(out[-1]) if out else {}
    except Exception:
        j = {"raw": (out[-1] if out else "")[:160]}
    return p.returncode, j, (p.stderr or "").strip()


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("新池脚手架")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="新池脚手架（默认只出计划）")
    ap.add_argument("--name", required=True)
    ap.add_argument("--type", required=True, choices=["rule", "static"])
    ap.add_argument("--desc", default="")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--sql-file", help="rule：已有规则 SQL（缺省则生成模板）")
    ap.add_argument("--csv", help="static：已有序号名单（缺省则生成模板）")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--run", action="store_true", help="真落地（缺省只出计划，不写库）")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        # --help 走 SystemExit(0)（正常退出）；原一律 return 2 会把它判成 bad_args
        # （2026-10-01 全项目 review：CLI接口规范 §6 的 --help rc=0 仅 2 例不符，本脚本其一）
        return 0 if e.code in (0, None) else 2

    errs = []
    if not NAME_RE.match(a.name):
        errs.append(f"池名不合法：{a.name}（仅 [A-Za-z0-9_-]，≤64）")
    if not a.desc.strip():
        errs.append("--desc 不能为空（写清口径 + 来源 + 时点性质）")
    out_dir = Path(a.out_dir)
    if errs:
        print(json.dumps({"schema": 1, "ok": False, "command": "新池脚手架",
                          "error": {"code": "bad_args", "message": "；".join(errs)}},
                         ensure_ascii=False))
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    from datetime import date
    steps, results = [], []

    if a.type == "rule":
        tpl = out_dir / f"{a.name}.sql"
        if a.sql_file:
            src = Path(a.sql_file)
            if not src.exists():
                print(json.dumps({"schema": 1, "ok": False, "command": "新池脚手架",
                                  "error": {"code": "bad_args", "message": f"--sql-file 不存在：{src}"}},
                                 ensure_ascii=False))
                return 2
            tpl.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            created_tpl = False
        else:
            tpl.write_text(SQL_TEMPLATE, encoding="utf-8")
            created_tpl = True
        steps = [
            f"1) 登记+编译校验：strategy.exe pool create {a.name} --sql-file {tpl} "
            f"--desc {Q}{a.desc}{Q} --check",
            f"2) 物化：strategy.exe pool refresh {a.name}   # 成本≈30ms/区间（实测 431 段 12.9s、1,232 段 38.1s、5,563 段 140~165s）",
            f"3) 解析自检：strategy.exe pool resolve {a.name} --at <今> --count --strict   # 0 行即失败（--strict）",
            "4) 判真：resolve --at 取两个远隔时点对拍（成员集应变化）+ show 看规则 SQL 区间来源",
            "5) 收尾：池库体检 / 台账 → 文档 4 处同值 → 策略 CONFIG.universe（+ universe_mode=\"daily\"）",
        ]
        if a.run:
            rc, j, err = cli("create", a.name, "--sql-file", str(tpl), "--desc", a.desc, "--check", db=a.db)
            results.append({"step": "create --check", "rc": rc, "ok": rc == 0,
                            "detail": j.get("error", {}).get("message", "已登记+校验通过")[:120]})
            if rc == 0:
                t0 = time.perf_counter()
                rc2, j2, _ = cli("refresh", a.name, db=a.db)
                results.append({"step": "refresh", "rc": rc2, "ok": rc2 == 0,
                                "detail": f"intervals={j2.get('data', {}).get('n')} "
                                          f"pit={j2.get('data', {}).get('pit')} "
                                          f"{time.perf_counter() - t0:.1f}s"})
    else:
        tpl = out_dir / f"{a.name}.csv"
        if a.csv:
            src = Path(a.csv)
            if not src.exists():
                print(json.dumps({"schema": 1, "ok": False, "command": "新池脚手架",
                                  "error": {"code": "bad_args", "message": f"--csv 不存在：{src}"}},
                                 ensure_ascii=False))
                return 2
            tpl.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            created_tpl = False
        else:
            tpl.write_text(CSV_TEMPLATE.format(asof=date.today().strftime("%Y%m%d")), encoding="utf-8")
            created_tpl = True
        steps = [
            f"1) 导入：strategy.exe pool import {a.name} {tpl} --desc {Q}{a.desc}{Q}",
            f"2) 解析自检：strategy.exe pool resolve {a.name} --count   # 应等于名单条数",
            "3) 维护：add/rm（缺省保历史）；整体换名单用 import --replace（静态池不能 refresh）",
            "4) 收尾：池库体检 / 台账 → 文档 4 处同值 → 策略 CONFIG.universe（静态池无时点，知情使用）",
        ]
        if a.run:
            rc, j, _ = cli("import", a.name, str(tpl), "--desc", a.desc, db=a.db)
            results.append({"step": "import", "rc": rc, "ok": rc == 0,
                            "detail": f"n={j.get('data', {}).get('n')} pit={j.get('data', {}).get('pit')}"})

    # resolve 自检（两种类型都做；rule 用 --strict 把"未物化 0 行"判为失败）
    if a.run and all(r["ok"] for r in results):
        rc, j, err = cli("resolve", a.name, "--count", "--strict", db=a.db)
        n = j.get("data", {}).get("n")
        results.append({"step": "resolve --count --strict", "rc": rc, "ok": rc == 0 and (n or 0) > 0,
                        "detail": f"n={n}" + ("" if rc == 0 else f" {j.get('error', {}).get('message', '')[:80]}")})

    ok = all(r["ok"] for r in results) if results else True
    tail = [
        "",
        "═══ 收尾清单（四件事，别只做一半）═══",
        f"1. 体检：python scripts\\v2\\质检\\池库体检.py" + ("" if a.db == DEFAULT_DB else f" --db {a.db}"),
        "2. 台账：同上加 --out .agents\\skills\\pool-cli\\references\\池资产台账.md",
        "3. 文档 4 处同值：AGENTS.md 池计数 / README.md / pool-cli SKILL.md §3 / 池资产台账.md",
        f"4. 下游：CONFIG.universe=[\"pool:{a.name}\"]"
        + ("（+ CONFIG.universe_mode=\"daily\" 逐日成分）" if a.type == "rule" else "（静态池：无时点，知情使用）"),
    ]
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "新池脚手架",
                          "data": {"name": a.name, "type": a.type, "db": a.db, "run": a.run,
                                   "template": str(tpl), "template_generated": created_tpl,
                                   "steps": steps, "results": results, "checklist": tail[1:]}},
                         ensure_ascii=False, indent=1))
    else:
        print(f"新池脚手架：{a.name}（{a.type}）  db={a.db}  {'【真落地】' if a.run else '【仅计划，未写库】'}")
        print(f"模板：{tpl}" + ("（已生成）" if created_tpl else "（来自 --sql-file/--csv）"))
        print("\n步骤与判据：")
        for s in steps:
            print("  " + s)
        if results:
            print("\n执行结果：")
            for r in results:
                print(f"  {'✓' if r['ok'] else '✗'} {r['step']}  rc={r['rc']}  {r['detail']}")
        print("\n" + "\n".join(tail))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
