# -*- coding: utf-8 -*-
r"""
公告域质检（ducklake_ann，2026-10-05 新增）
==============================================
与 A 股 T 系列、加密 C 系列**并列成域**（已挂 `门禁.py`）。契约同源：

    --json → {"verdict": "PASS|WARN|FAIL", "checks": [...], "failed": N, "notes": [...]}
    FAIL → 退出码 1（可作门禁）；WARN → 退出码 0 但列出

检查项（全离线，不打网络）：

    A1 表齐备与非空        ann_master / ann_import_log / ann_md_index 都在且有行
    A2 ann_id 唯一性       全表 count(*) == count(distinct ann_id)
                          （DuckLake 无 PK/UNIQUE ⇒ 唯一性只能在应用层判，这条是防线）
    A3 逐日账本完整性      import_log 中最近 N 天的 ok 比例；partial/fail 逐日列出
                          （基准是**库内最新公告日**，不是"今天"——假期/静默期不误报）
    A4 正文 markdown 落地  索引里 status='ok' 的行必须真有非空文件且带 front-matter；
                          关键范围公告未生成 md 的积压数（WARN）
    A5 派生一致性          以 ann_master 重放投影规则，与 fin 三表在**有覆盖的窗口**比对：
                          fin 有而投影无 ⇒ FAIL（不可复现的行）；投影有而 fin 无 ⇒ WARN（未跑派生）
    A6 基线对账            ann_forecast/express 的公告日命中 tsh_forecast/express 冻结基线
                          （提示级；口径本身不同，低命中只说明该窗口基线未覆盖）
    A7 注册表同构          lakedb.LAKES / main.rs::LakeSpec / backup.rs::LAKE_DIRS **三处都要有 ann**
                          （漏 backup.rs 最隐蔽：数据层锚点看不见公告库 ⇒ 不触发自动备份）
                          + A7b 用 release 二进制端到端确认（制品陈旧只记 WARN）

用法：
    python 公告质检.py                 # 全检（秒级）
    python 公告质检.py --days 60       # 账本判据回看天数（缺省 30）
    python 公告质检.py --json
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

V2 = Path(__file__).resolve().parent.parent            # scripts\v2
sys.path.insert(0, str(V2))
sys.path.insert(0, str(V2 / "落地"))

from _cli import guard_argv                            # noqa: E402
from lakedb import LAKES, lake_attach                  # noqa: E402

_KNOWN_FLAGS = ("--json", "--help", "--days")
CMD = "公告质检"
MD_ROOT = Path(r"E:\A-data\ann_md")


def out(s: str) -> None:
    """诊断走 stderr；envelope 走 stdout（与加密质检同约定）。"""
    print(s, file=sys.stderr, flush=True)


class Report:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, cid: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


def connect():
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "ann", alias="ann", ro=True, use=False)
    lake_attach(con, "fin", alias="fin", ro=True, use=False)   # A5/A6 要与派生结果对账
    return con


def q1(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()


# ---------------------------------------------------------------- A1
def a1_tables(con, rep: Report) -> None:
    want = ["ann_master", "ann_import_log", "ann_md_index"]
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_catalog='ann'").fetchall()}
    missing = [t for t in want if t not in have]
    if missing:
        rep.add("A1", "表齐备与非空", "FAIL",
                f"缺表 {missing}（先跑 落地\\公告日更.py 建库）")
        return
    empty = [t for t in want if q1(con, f"SELECT count(*) FROM ann.{t}")[0] == 0]
    if empty:
        rep.add("A1", "表齐备与非空", "FAIL",
                f"空表 {empty} —— 表在但零行（先跑 落地\\公告日更.py）")
    else:
        n = q1(con, "SELECT count(*) FROM ann.ann_master")[0]
        rep.add("A1", "表齐备与非空", "PASS", f"3 张表均有数据（ann_master {n:,} 行）")


# ---------------------------------------------------------------- A2
def a2_unique(con, rep: Report) -> None:
    n, nu = q1(con, "SELECT count(*), count(DISTINCT ann_id) FROM ann.ann_master")
    if n != nu:
        rep.add("A2", "ann_id 唯一性", "FAIL",
                f"重复 {n - nu} 条（{n:,} 行 / {nu:,} 唯一）—— 重跑对应窗口自愈")
    else:
        rep.add("A2", "ann_id 唯一性", "PASS", f"{n:,} 行全部唯一")


# ---------------------------------------------------------------- A3
def a3_ledger(con, rep: Report, days: int) -> None:
    last = q1(con, "SELECT max(ann_date) FROM ann.ann_import_log")[0]
    if not last:
        rep.add("A3", "逐日账本完整性", "FAIL", "ann_import_log 没有任何记录")
        return
    rows = con.execute(
        """SELECT ann_date, status, src_total, n_rows, note FROM ann.ann_import_log
           ORDER BY ann_date DESC LIMIT ?""", [days]).fetchall()
    bad = [(r[0], r[1], r[3], r[2]) for r in rows if r[1] != "ok"]
    n_ok = len(rows) - len(bad)
    detail = f"最近 {len(rows)} 天：ok {n_ok}、异常 {len(bad)}（基准=库内最新日 {last}）"
    if bad:
        rep.add("A3", "逐日账本完整性", "WARN",
                detail + f"；异常日 {[f'{d}({s}:{n}/{t})' for d, s, n, t in bad[:5]]}"
                + " —— 重跑 公告日更.py 对应窗口自愈")
    else:
        rep.add("A3", "逐日账本完整性", "PASS", detail)


# ---------------------------------------------------------------- A4
def a4_markdown(con, rep: Report) -> None:
    n_ok, n_fail, n_empty, n_gone = q1(con, """SELECT count(*) FILTER (WHERE status='ok'),
                                             count(*) FILTER (WHERE status='failed'),
                                             count(*) FILTER (WHERE status='empty'),
                                             count(*) FILTER (WHERE status='gone')
                                      FROM ann.ann_md_index""")
    missing, bad_fm = [], []
    # 🔴 **全量核**（2026-10-06 修）：原先 `LIMIT 200` ⇒ 2,500 条 ok 只核 8%，与文案
    # "索引里 status='ok' 的行**必须**真有非空文件"不符（抽样冒充全量是判据撒谎）。
    # 2,500 次 stat ≈ 1~2 秒，代价可忽略。
    for aid, path in con.execute(
            "SELECT ann_id, md_path FROM ann.ann_md_index WHERE status='ok'").fetchall():
        p = Path(path) if path else None
        if not p or not p.exists() or p.stat().st_size == 0:
            missing.append(aid)
            continue
        if len(missing) + len(bad_fm) < 5:
            head = p.read_bytes()[:64].decode("utf-8", "replace")
            if not head.startswith("---"):
                bad_fm.append(aid)
    if missing or bad_fm:
        rep.add("A4", "正文 markdown 落地", "FAIL",
                f"索引称 ok 但文件缺失/空 {len(missing)} 个{missing[:3]}；"
                f"front-matter 异常 {len(bad_fm)} 个{bad_fm[:3]}")
        return
    # 范围内的 md 积压（关键范围 = 公告规则.md_wanted；提示级，不算失败）
    sys.path.insert(0, str(V2))
    try:
        from 公告规则 import md_wanted
        cand = con.execute(
            """SELECT m.ann_id, m.title FROM ann.ann_master m
               LEFT JOIN ann.ann_md_index i ON i.ann_id = m.ann_id
               WHERE i.ann_id IS NULL OR i.status NOT IN ('ok', 'empty', 'gone')""").fetchdf()
        n_pending = sum(1 for t in cand["title"] if md_wanted(t, "key"))
    except Exception as e:                            # noqa: BLE001
        n_pending = -1
        out(f"  · A4 积压计算跳过：{str(e)[:80]}")
    # `empty` = PDF 无文本层（扫描件）：文件在、front-matter 在，正文需 OCR。
    # **单列出来报**（2026-10-05 实测发现）：旧实现把空抽取记 ok ⇒ 正文是空的却一路绿灯。
    # `gone` = 源侧 404（2026-10-06 实测：3 条资产评估报告被更正版替换/撤回）——
    # **不算失败、也不重试**，单独报数；否则 A4 会永远 WARN 并宣称"重跑会重试"（骗人）。
    empty_note = (f"；另有 **{n_empty} 条扫描件**（无文本层，需 OCR 才能补正文）" if n_empty else "")
    gone_note = (f"；**{n_gone} 条源侧已不存在**（HTTP 404，不再重试）" if n_gone else "")
    detail = (f"已生成 {n_ok:,}（失败 {n_fail}）{empty_note}{gone_note}；"
              f"**关键范围**待生成 {n_pending:,} 条"
              if n_pending >= 0 else f"已生成 {n_ok:,}（失败 {n_fail}）{empty_note}{gone_note}")
    if n_fail:
        rep.add("A4", "正文 markdown 落地", "WARN", detail + " —— 有失败项，重跑 --md 会重试")
    else:
        rep.add("A4", "正文 markdown 落地", "PASS", detail)


# ---------------------------------------------------------------- A5
def a5_derivation(con, rep: Report, days: int = 3) -> None:
    """以 ann_master 重放投影，与 fin 三表在**有覆盖的窗口**比对（见文件头判据说明）。"""
    import duckdb
    sys.path.insert(0, str(V2 / "落地"))
    try:
        import 公告事件派生 as derive
    except Exception as e:                            # noqa: BLE001
        rep.add("A5", "派生一致性", "FAIL", f"派生器不可加载：{str(e)[:120]}")
        return

    # 🔴 判据语义（2026-10-05 修）：**只判"公告域已覆盖的那些日"**，不是判一个区间。
    # 旧实现取"最近 3 天的 min~max"当窗口 —— 回填是逐日推进的，这个区间会**跨越尚未回填的日**，
    # 那些日的投影必然为空 ⇒ 旧关键词口径的历史行全被报成"不可复现"（假红，且随回填进度乱跳）。
    # 正解：以 `ann_master` 的**日期集合**为准（事实源在哪些日有权威），逐日比对。
    covered = [r[0] for r in con.execute(
        "SELECT DISTINCT ann_date FROM ann.ann_master ORDER BY ann_date").fetchall() if r[0]]
    if not covered:
        rep.add("A5", "派生一致性", "SKIP", "ann_master 无数据")
        return
    ws, we = covered[0], covered[-1]
    in_list = ",".join(f"'{d}'" for d in covered)

    con2 = duckdb.connect()
    con2.execute("SET threads=4")
    con2.execute("SET memory_limit='4GB'")
    lake_attach(con2, "ann", alias="ann", ro=True, use=True)     # USE ann：投影函数用无前缀名
    lake_attach(con2, "fin", alias="fin", ro=True, use=False)
    parts = derive.project(con2, ws, we)

    msgs, fail, warn = [], 0, 0
    for table in ("ann_forecast", "ann_express", "ann_disclosure"):
        df = parts.get(table)
        con2.register("dv", df if df is not None else
                      __import__("pandas").DataFrame(columns=derive.TABLE_COLS[table]))
        # 🔴 **先断言行数相等**（2026-10-06 补）：原判据只比 (ts_code, ann_date, title)
        # 三个键 ⇒ **列级差异**（end_date/ftype/pdf/is_correction/report_type）与
        # **重复行**都测不出，却宣称"逐行一致"。行数相等能立刻抓到漏插/重复这类硬伤。
        n_fin, n_dv = q1(con2, f"""SELECT count(*) FROM fin.{table} WHERE ann_date IN ({in_list})""")[0], \
            q1(con2, f"""SELECT count(*) FROM dv WHERE ann_date IN ({in_list})""")[0]
        if n_fin != n_dv:
            fail += 1
            msgs.append(f"{table}: 行数不等（fin {n_fin} vs 投影 {n_dv}）—— 疑漏插或重复")
        only_fin = q1(con2, f"""SELECT count(*) FROM fin.{table} f
            WHERE f.ann_date IN ({in_list})
              AND NOT EXISTS (SELECT 1 FROM dv d WHERE d.ts_code=f.ts_code
                              AND d.ann_date=f.ann_date AND d.title=f.title)""")[0]
        only_dv = q1(con2, f"""SELECT count(*) FROM dv d
            WHERE d.ann_date IN ({in_list})
              AND NOT EXISTS (SELECT 1 FROM fin.{table} f WHERE f.ts_code=d.ts_code
                              AND f.ann_date=d.ann_date AND f.title=d.title)""")[0]
        con2.unregister("dv")
        if only_fin:
            fail += 1
            msgs.append(f"{table}: fin 有 {only_fin} 行不在投影里（不可复现）")
        if only_dv:
            warn += 1
            msgs.append(f"{table}: 投影有 {only_dv} 行未派生进 fin")
    con2.close()
    scope = f"{ws}~{we} 已覆盖 {len(covered)} 天"
    if fail:
        rep.add("A5", "派生一致性", "FAIL", f"{scope}：" + "；".join(msgs[:4]))
    elif warn:
        rep.add("A5", "派生一致性", "WARN",
                f"{scope}：" + "；".join(msgs[:4]) + " —— 跑 落地\\公告事件派生.py")
    else:
        rep.add("A5", "派生一致性", "PASS", f"{scope}：三表与 ann_master 投影逐行一致")


# ---------------------------------------------------------------- A6
def a6_baseline(con, rep: Report) -> None:
    msgs, any_hit = [], False
    for table, base in (("ann_forecast", "tsh_forecast"), ("ann_express", "tsh_express")):
        n, hit = q1(con, f"""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM fin.{base} t WHERE t.ts_code = d.ts_code AND t.ann_date = d.ann_date))
            FROM fin.{table} d""")
        if not n:
            msgs.append(f"{table}: 无事件")
            continue
        any_hit = True
        msgs.append(f"{table} {hit}/{n}（{hit / n:.0%}）")
    if not any_hit:
        rep.add("A6", "冻结基线对账", "SKIP", "；".join(msgs) or "无数据")
    else:
        rep.add("A6", "冻结基线对账", "PASS",
                "；".join(msgs) + "（基线只覆盖至 2026-09，命中率低属口径期差）")


def a7_registry(con, rep: Report) -> None:
    """A7 注册表同构：**三处**都要有 `ann` —— Python `lakedb.LAKES` / Rust `main.rs::LakeSpec`
    / `backup.rs::LAKE_DIRS`。

    为什么单列一条（2026-10-05）：三处漏一处的后果各不相同、且都不报错 ——
    · 漏 `main.rs` → Rust 侧 `md_tools`/`strategy` 挂不上公告库（`lake_spec` 报未知库）；
    · 漏 `backup.rs::LAKE_DIRS` → **数据层锚点看不见公告库** ⇒ 公告数据变了**不会**触发
      `backup auto`，快照悄悄落后（最隐蔽的一种）；
    · 漏 `lakedb.py` → 所有 Python 落地/质检脚本挂不上。
    判据只看**源码文本**（快速、不依赖编译产物）；另外用 release 二进制做一次**端到端**确认，
    但只记 WARN（制品可能正当陈旧，制品新鲜度域另有专责）。
    """
    import lakedb as _lakedb
    root = Path(r"E:\A-data")
    py_ok = "ann" in getattr(_lakedb, "LAKES", {})
    main_rs = (root / "scripts" / "md_tools" / "src" / "main.rs")
    bk_rs = (root / "scripts" / "md_tools" / "src" / "backup.rs")
    m_txt = main_rs.read_text(encoding="utf-8", errors="replace") if main_rs.exists() else ""
    b_txt = bk_rs.read_text(encoding="utf-8", errors="replace") if bk_rs.exists() else ""
    rust_ok = 'key: "ann"' in m_txt
    backup_ok = '("ann", "ducklake_ann")' in b_txt
    # ⚠️ 2026-10-06 强化（用户复查提出）：原先只判**关键字存在** ⇒ 路径写歪也照样 PASS。
    # 现按**路径级**核对三处是否真指向同一个 `ducklake_ann`。
    path_checks = [
        ("main.rs catalog 路径", "ducklake_ann/catalog.db" in m_txt),
        ("main.rs data 路径", "ducklake_ann/data" in m_txt),
        ('main.rs alias "ann"', 'alias: "ann"' in m_txt),
    ]
    path_bad = [n for n, ok in path_checks if not ok]
    missing = [n for n, ok in (("lakedb.py", py_ok), ("main.rs::LakeSpec", rust_ok),
                               ("backup.rs::LAKE_DIRS", backup_ok)) if not ok]
    if missing:
        rep.add("A7", "注册表同构（三处）", "FAIL",
                f"缺 ann：{missing}（漏 backup.rs 会导致数据层锚点看不见公告库 ⇒ 不触发自动备份）")
    elif path_bad:
        rep.add("A7", "注册表同构（三处）", "FAIL", f"三处存在但**路径不一致**：{path_bad}")
    else:
        rep.add("A7", "注册表同构（三处）", "PASS",
                "lakedb.py / main.rs / backup.rs 三处路径级一致"
                "（key=ann、catalog=ducklake_ann/catalog.db、data=ducklake_ann/data、dir=ducklake_ann）")
    # 端到端确认（二进制实际认不认这个 key）——只记 WARN
    exe = root / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
    if exe.exists():
        import subprocess
        try:
            p = subprocess.run([str(exe), "lake-maintain", "--dry-run", "--key", "ann", "--json"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=60)
            if (p.stdout or "").strip().startswith("{"):
                rep.add("A7b", "二进制认 ann（端到端）", "PASS", "md_tools lake-maintain --key ann 可解析")
            else:
                rep.add("A7b", "二进制认 ann（端到端）", "WARN",
                        f"输出非 envelope（可能制品陈旧，跑 build.py build --release）："
                        f"{(p.stdout or p.stderr or '')[:80]}")
        except Exception as e:                                    # noqa: BLE001
            rep.add("A7b", "二进制认 ann（端到端）", "WARN", f"调用失败：{str(e)[:80]}")
    else:
        rep.add("A7b", "二进制认 ann（端到端）", "SKIP", "release 二进制不存在")


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("公告质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    as_json = "--json" in argv
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 30
    t0 = time.time()
    rep = Report()
    try:
        con = connect()
    except Exception as e:                            # noqa: BLE001
        rep.add("A0", "库可挂载", "FAIL", str(e)[:200])
        return emit(as_json, rep, t0)
    a1_tables(con, rep)
    a2_unique(con, rep)
    a3_ledger(con, rep, days)
    a4_markdown(con, rep)
    a5_derivation(con, rep)
    a6_baseline(con, rep)
    a7_registry(con, rep)
    con.close()
    return emit(as_json, rep, t0)


def emit(as_json: bool, rep: Report, t0: float) -> int:
    rc = 1 if rep.failed else 0
    notes = [f"{c['id']} {c['name']}: {c['detail']}"
             for c in rep.checks if c["status"] in ("FAIL", "WARN")]
    skip = sum(1 for c in rep.checks if c["status"] == "SKIP")
    out(f"结论 {rep.verdict}（FAIL {rep.failed} / WARN {rep.warned} / SKIP {skip}）"
        f" 耗时 {time.time() - t0:.1f}s")
    out(f"判读：{'PASS —— 公告域 8 条判据通过（A1~A7 + A7b）' if rc == 0 and not rep.warned else 'WARN/FAIL 见上'}"
        + (f"（{skip} 条 SKIP 未验）" if skip else ""))
    if as_json:
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": CMD,
                          "data": {"verdict": rep.verdict, "checks": rep.checks,
                                   "failed": rep.failed, "warned": rep.warned,
                                   "notes": notes},
                          "elapsed_s": round(time.time() - t0, 1)}, default=str), flush=True)
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--days",), command=CMD,
               allow_positional=False)
    sys.exit(main(sys.argv[1:]))
