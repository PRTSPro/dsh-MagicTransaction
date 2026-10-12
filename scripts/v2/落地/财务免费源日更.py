# -*- coding: utf-8 -*-
"""
⑨ 落地_财务免费源日更(通达信 gpcw 期文件 → ducklake_fin)
=============================================================
代理月租到期后的财务数据主力链路(免费、TCP 7709、不封不限频)。

数据流:行情服务器 TCP → gpcw<期>.zip(全市场单期打包) → 解析(列位 c001..c581)
      → ducklake_fin.src_gpcw(原始层) → 视图 v_gpcw_core(按 dic_gpcw_item 字典出核心字段)

幂等设计:Affair.files() 一次 TCP 调用返回全部期文件的 filename+hash;
与 fin_import_log 比对,hash 变化(含老期文件被更正后的重打包)才重新下载导入。

用法:
    python 财务免费源日更.py            # 日更:仅导入 hash 变化/新增的期文件
    python 财务免费源日更.py --回填     # 全量回填全部 120 期(实测可用期数;首次建库用,断点续跑)
    python 财务免费源日更.py --重建视图 # 按 dic_gpcw_item 重建 v_gpcw_core
    python 财务免费源日更.py --期 20260630,20260331   # 强制重导指定期(hash 未变也重导;留痕见日志/JSON)
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ('--json', '--回填', '--期', '--重建视图')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, time, json

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
DOWNDIR = r"E:\A-data\_state\财务\gpcw"
os.makedirs(DOWNDIR, exist_ok=True)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务免费源日更")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def suffix(code: str) -> str:
    return "SH" if code.startswith(("6", "9")) else \
           ("BJ" if code.startswith(("8", "4")) else "SZ")


def parse_period_file(zip_path):
    """解析 gpcw zip → 列位命名的 DataFrame(period, code, ts_code, report_date, c001..cN)
    列位与 mootdx financial/columns.py 顺序一一对应;老期文件列少则后面为 NULL"""
    from mootdx.financial.columns import columns as CN
    from mootdx.affair import Affair
    df = Affair.parse(downdir=os.path.dirname(zip_path),
                      filename=os.path.basename(zip_path))
    if df is None or len(df) == 0:
        return None
    df = df.copy()
    df.insert(0, "code", df.index.astype(str))     # 代码在 index
    df = df.reset_index(drop=True)
    n_names = len(df.columns) - 2                  # 除 code/report_date 外的科目数
    df.columns = ["code", "report_date"] + [f"c{i:03d}" for i in range(1, n_names + 1)]
    period = os.path.basename(zip_path).replace("gpcw", "").replace(".zip", "")
    df.insert(0, "period", period)
    df.insert(2, "ts_code", df["code"].map(lambda c: f"{c}.{suffix(c)}"))
    # 字典里登记了但本文件没有的列 → 补 NULL,保证 INSERT 列序一致
    for i in range(n_names + 1, len(CN) + 1):
        df[f"c{i:03d}"] = float("nan")
    return df


def import_period(con, filename, filehash, force=False):
    """导入单个期文件(事务:先删后插);返回导入行数"""
    from mootdx.affair import Affair
    period = filename.replace("gpcw", "").replace(".zip", "")
    done = con.execute(
        "SELECT md5, rows FROM fin_import_log WHERE source='gpcw' AND filename=? "
        "AND status='ok' ORDER BY imported_at DESC LIMIT 1", [filename]).fetchone()
    if done and not force:
        if done[0] == filehash:
            return -1                          # hash 未变,跳过
        log(f"  {filename} hash 变化({done[0][:8]}→{filehash[:8]}),重导")
    elif done:
        # 留痕（2026-10-03 review F-GW-03）：强制重导必须**说出来** —— 尤其"hash 其实没变"
        # 这种最容易被静默吞掉的情形（旧实现里它连一行日志都没有，操作者以为已修好）。
        log(f"  {filename} 强制重导(--期):hash "
            f"{'未变' if done[0] == filehash else '变化'}"
            f"({done[0][:8]}→{filehash[:8]}),原 {done[1]:,} 行")
    t0 = time.time()
    zp = os.path.join(DOWNDIR, filename)
    for attempt in range(3):
        try:
            if not (os.path.exists(zp) and os.path.getsize(zp) > 1024):
                Affair.fetch(downdir=DOWNDIR, filename=filename)
            df = parse_period_file(zp)
            break
        except Exception as e:
            if attempt == 2:
                log(f"  {filename} FAIL {str(e)[:80]}")
                con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                            ("gpcw", filename, period, filehash or "", 0, "fail"))
                return 0
            log(f"  {filename} 重试 {attempt+1}/2: {str(e)[:60]}")
            if os.path.exists(zp):
                os.remove(zp)                  # 坏包删除重下
    if df is None or os.path.getsize(zp) < 1024:   # 预建空壳期文件(未到披露季)
        con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                    ("gpcw", filename, period, filehash or "", 0, "empty"))
        return 0
    con.register("df_new", df)
    # 期文件新增科目列 → 自动扩表(原始层永丢不数据,字典层负责映射)
    tbl_cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='src_gpcw'").fetchall()}
    for c in [c for c in df.columns if c not in tbl_cols]:
        con.execute(f"ALTER TABLE src_gpcw ADD COLUMN {c} DOUBLE")
        log(f"  扩表:{c}(字典未映射,待人工锚定)")
    con.execute("BEGIN")
    con.execute("DELETE FROM src_gpcw WHERE period=?", [period])
    cols = ", ".join(df.columns)
    con.execute(f"INSERT INTO src_gpcw ({cols}) SELECT {cols} FROM df_new")
    con.execute("COMMIT")
    con.unregister("df_new")
    con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                ("gpcw", filename, period, filehash or "", len(df), "ok"))
    log(f"  {filename}: {len(df):,} 行,{time.time()-t0:.0f}s")
    return len(df)


def rebuild_core_view(con):
    """按 dic_gpcw_item(verified) 重建 v_gpcw_core:核心科目命名视图"""
    rows = con.execute("""
        SELECT colidx, tsh_table, tsh_field FROM dic_gpcw_item
        WHERE verified AND tsh_field IS NOT NULL ORDER BY colidx""").fetchall()
    cols = ", ".join(f"c{ci:03d} AS {t}_{f}" for ci, t, f in rows)
    con.execute(f"""
        CREATE OR REPLACE VIEW v_gpcw_core AS
        SELECT period, code, ts_code, report_date{"," if cols else ""}{cols}
        FROM src_gpcw""")
    log(f"v_gpcw_core 重建:{len(rows)} 个已验证科目")


def main() -> int:
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "fin", alias="fin2", ro=False)      # 写方：自动 USE fin2

    def emit(ok, data=None, code="", msg=""):
        if "--json" not in sys.argv:
            return
        env = {"schema": 1, "ok": ok, "command": "财务免费源日更"}
        env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
        print(json.dumps(env, default=str), flush=True)

    if "--重建视图" in sys.argv:
        rebuild_core_view(con)
        con.close()
        # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
        notify_backup()
        emit(True, {"mode": "rebuild_view"})
        return 0

    from mootdx.affair import Affair

    # 清单:一次 TCP 调用拿全部期文件 filename+hash
    t0 = time.time()
    files = [f for f in Affair.files()
             if str(f.get("filename", "")).startswith("gpcw")]
    log(f"清单 {len(files)} 个期文件,{time.time()-t0:.1f}s")

    # 🔴 `--期` = **强制重导**（docstring 的承诺，2026-10-03 review F-GW-03 修）：
    # 原先 `force` 只落在 `import_period` 的形参/判据上、main() **从不传** ⇒ hash 未变即
    # `return -1` 跳过、rc=0 —— 文档化的修复入口是**静默 no-op**（源把老期文件重打包更正后
    # 想重导时，带不带 `--期` 行为逐字节相同）。这里把 force 显式传下去并记名留痕。
    forced = set()
    if "--期" in sys.argv:
        want = set(sys.argv[sys.argv.index("--期") + 1].split(","))
        todo = [f for f in files
                if f["filename"].replace("gpcw", "").replace(".zip", "") in want]
        forced = {f["filename"] for f in todo}
        log(f"--期 强制重导 {len(todo)} 个期文件(hash 判据被显式覆盖)")
    elif "--回填" in sys.argv:
        todo = files                        # 全部(hash 已变的自动跳过 → 断点续跑)
    else:
        todo = files                        # 日更同全量比对,hash 拦截重复导入

    log(f"待处理 {len(todo)} 个(hash 未变的自动跳过)")
    n_new, n_skip, n_fail = 0, 0, 0
    n_forced = 0
    for i, f in enumerate(todo, 1):
        r = import_period(con, f["filename"], f.get("hash", ""),
                          force=f["filename"] in forced)
        if r < 0:
            n_skip += 1
        else:
            n_new += 1
            if f["filename"] in forced:
                n_forced += 1
        if i % 20 == 0:
            log(f"  进度 {i}/{len(todo)}(导入 {n_new} 跳过 {n_skip})")
    fail_total = con.execute(
        "SELECT COUNT(*) FROM fin_import_log WHERE status='fail'").fetchone()[0]
    log(f"完成:导入 {n_new} 个(其中强制重导 {n_forced} 个),"
        f"hash 跳过 {n_skip} 个(累计 fail {fail_total} 期待补)")

    if n_new > 0:
        rebuild_core_view(con)
        n = con.execute("SELECT COUNT(*) FROM src_gpcw").fetchone()[0]
        p = con.execute("SELECT COUNT(DISTINCT period) FROM src_gpcw").fetchone()[0]
        log(f"src_gpcw 现状:{n:,} 行 / {p} 期")
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit(not fail_total, {
        "mode": "rebuild_view" if "--重建视图" in sys.argv else "daily",
        "imported": n_new, "skipped": n_skip, "fail_total": fail_total,
        # 留痕（F-GW-03）：强制重导的计数与清单 —— 机器接口也要能看见"这次是强制重导"
        "forced": n_forced, "forced_files": sorted(forced),
        "elapsed_s": round(time.time() - t0),
    }, code="period_fail",
        msg=f"累计 {fail_total} 个期文件 fail(重跑本脚本或排查网络)")
    return 1 if fail_total else 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--期',), command='财务免费源日更',
                allow_positional=False)
    sys.exit(_LOG.run(main))
