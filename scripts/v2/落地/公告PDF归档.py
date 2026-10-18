# -*- coding: utf-8 -*-
r"""
⑬ 落地_公告PDF归档(巨潮静态服务器 → E:\A-data\ann_pdf\)
====================================================
深度解析攻坚项目(审计意见/主营构成/预告数值区间)的源料层。
从 ann_* 表读取公告 PDF 路径,归档原文 + 索引表 ann_pdf_files。

存储:ann_pdf\<ann_date>\<ann_id>.PDF(原子写;ann_id 取 adjunctUrl 文件名数字)
索引:ann_pdf_files(ann_id, ts_code, ann_date, kind, title, url, path,
                    size_bytes, sha256, status, fetched_at);url 唯一,已存在自动跳过

⚠️ 存储策略(按季滚动):当季 PDF 供解析使用,季度更替时执行
   `--清理 --止 <上季末>` 删除过期文件(索引永久保留,status 改 purged)。
   硬盘扩容、空间富裕后再考虑取消滚动、批量长期存储。

用法:
    python 公告PDF归档.py                # 增量:归档 ann_* 中未下载的 PDF(默认 50 个/批)
    python 公告PDF归档.py --limit 200   # 提高批量
    python 公告PDF归档.py --补漏        # 只重试 failed 的
    python 公告PDF归档.py --清理 --止 20260630   # 删除 ann_date ≤ 上季末的文件(索引保留)
⚠️ 限速 1.5 秒/个(巨潮低风险但不失礼);年报全文单文件可达数 MB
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
_KNOWN_FLAGS = ('--limit', '--json', '--补漏', '--清理', '--止')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, time, hashlib, json
from pathlib import Path

import requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
PDF_DIR = Path(r"E:\A-data\ann_pdf")
BASE = "http://static.cninfo.com.cn/"
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "http://www.cninfo.com.cn/"})
_last = [0.0]


def throttle():
    wait = 1.5 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("公告PDF归档")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


DDL = """
CREATE TABLE IF NOT EXISTS ann_pdf_files(
    ann_id VARCHAR NOT NULL, ts_code VARCHAR, ann_date VARCHAR, kind VARCHAR,
    title VARCHAR, url VARCHAR, path VARCHAR, size_bytes BIGINT, sha256 VARCHAR,
    status VARCHAR, fetched_at VARCHAR)"""


def fetch_batch(con, limit, only_failed=False):
    """取待归档清单:ann_* 表中 url 尚未成功归档的行(增量=从未尝试;补漏=曾失败)"""
    cond = "p.status = 'failed'" if only_failed else "p.ann_id IS NULL"
    return con.execute(f"""
        SELECT a.ann_id, a.ts_code, a.ann_date, a.kind, a.title, a.url
        FROM (
            SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1) AS ann_id,
                   ts_code, ann_date, 'forecast' AS kind, title,
                   pdf AS url
            FROM ann_forecast
            UNION ALL
            SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1), ts_code, ann_date,
                   'express', title, pdf FROM ann_express
            UNION ALL
            SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1), ts_code, ann_date,
                   'disclosure', title, pdf FROM ann_disclosure
        ) a
        LEFT JOIN ann_pdf_files p ON a.ann_id = p.ann_id
        WHERE a.ann_id != '' AND {cond}
        LIMIT ?""", [limit]).fetchall()


def _raw_land_pdf(ann_id: str, ann_date: str, url: str, content: bytes) -> None:
    """把公告 PDF 的**原样字节**落进原始层（域 `ann`）。

    🔴 为什么（2026-10-18，`原始层接入` 清单第 7 条）：此前只落 `ann_md\\` 的 **markdown**
    （那是**解析产物**，不是源字节）⇒ 抽正文引擎升级/换引擎/解析出错时**无法重放**，
    而 `ann_md` 的 markdown 一旦生成就不再回源。按 AGENTS 3b「任何数据第一步只能落原始层」，
    PDF 本身才是源。
    fail-open：写失败只告警、不拖垮归档（缺口由门禁「原始层质检」RW-2 逐字节兜）。
    """
    try:
        from 原始层 import write as _rw
        _rw("ann", ann_date, f"pdf_{ann_id}", content,
            url=BASE + url, note=f"巨潮公告 PDF 原样字节（ann_id={ann_id}）")
    except Exception as e:                                   # noqa: BLE001
        log(f"  ⚠️ 原始层写失败 {ann_id}: {type(e).__name__}: {e}（已继续）")


def archive_one(rec):
    ann_id, ts_code, ann_date, kind, title, url = rec
    out = PDF_DIR / ann_date / f"{ann_id}.PDF"
    if out.exists() and out.stat().st_size > 0:
        # 🔴 存量补落（2026-10-18）：本脚本比原始层早 5 个月上线 ⇒ 已归档的 103 个 PDF
        #    走的就是这个分支、**永远不会落原始层**。这里补一把（幂等：原始层已有就覆盖，
        #    字节完全相同 ⇒ 不产生新内容）。代价 = 每个文件读一次（~100KB），103 个约 10 秒。
        try:
            _raw_land_pdf(ann_id, ann_date, url, out.read_bytes())
        except Exception:                                    # noqa: BLE001
            pass
        return ("exists", out, out.stat().st_size)
    throttle()
    try:
        r = S.get(BASE + url, timeout=120)
        r.raise_for_status()
        content = r.content
        if len(content) < 512 or not content[:4] == b"%PDF":
            return ("bad", out, len(content))
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(out) + ".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, out)
        _raw_land_pdf(ann_id, ann_date, url, content)      # 原始层（2026-10-18 接）
        return ("ok", out, len(content))
    except Exception as e:
        log(f"  下载失败 {ann_id}: {str(e)[:80]}")
        return ("failed", out, 0)


def purge(con, cutoff):
    """按季滚动清理:删除 ann_date ≤ cutoff 的 PDF 文件,索引保留(status='purged')"""
    rows = con.execute("""
        SELECT ann_id, path, size_bytes FROM ann_pdf_files
        WHERE status = 'ok' AND ann_date <= ? AND path != ''""", [cutoff]).fetchall()
    freed = 0
    for ann_id, path, size in rows:
        try:
            if path and os.path.exists(path):
                os.remove(path)
                freed += size
            con.execute("UPDATE ann_pdf_files SET status='purged', path='' "
                        "WHERE ann_id=?", [ann_id])
        except OSError as e:
            log(f"  清理失败 {ann_id}: {str(e)[:60]}")
    log(f"清理完成:ann_date ≤ {cutoff} 共 {len(rows)} 个文件,"
        f"释放 {freed/1024**3:.2f} GB(索引保留)")


def main() -> int:
    limit = 50
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    only_failed = "--补漏" in sys.argv
    as_json = "--json" in sys.argv

    def emit(ok_, data=None, code="", msg=""):
        if not as_json:
            return
        env = {"schema": 1, "ok": ok_, "command": "公告PDF归档"}
        env["data" if ok_ else "error"] = data if ok_ else {"code": code, "message": msg}
        print(json.dumps(env, default=str), flush=True)

    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "fin", alias="fin2", ro=False)      # 写方：自动 USE fin2
    con.execute(DDL)

    if "--清理" in sys.argv:
        cutoff = sys.argv[sys.argv.index("--止") + 1]
        purge(con, cutoff)
        con.close()
        # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
        notify_backup()
        emit(True, {"mode": "purge", "cutoff": cutoff})
        return 0

    batch = fetch_batch(con, limit, only_failed)
    log(f"待归档 {len(batch)} 个(限速 1.5s/个,预计 {len(batch)*2/60:.0f} 分钟)")
    ok = fail = skip = 0
    for rec in batch:
        ann_id, ts_code, ann_date, kind, title, url = rec
        st, path, size = archive_one(rec)
        sha = hashlib.sha256(path.read_bytes()).hexdigest() if st in ("ok", "exists") else ""
        full = str(path)
        # DuckLake 无 PK/UNIQUE（2026-09-29）：INSERT OR REPLACE 会静默退化为普通 INSERT
        # 并累积重复行 → 以 DELETE+INSERT 实现"替换"语义
        con.execute("DELETE FROM ann_pdf_files WHERE ann_id = ?", (ann_id,))
        con.execute("""
            INSERT INTO ann_pdf_files VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (ann_id, ts_code, ann_date, kind, title[:200], url, full,
             size, sha, "ok" if st in ("ok", "exists") else "failed",
             time.strftime("%Y-%m-%d %H:%M:%S")))
        if st == "failed":
            fail += 1
        elif st == "exists":
            skip += 1
        else:
            ok += 1
    n, total = con.execute("""SELECT COUNT(*), SUM(size_bytes) FROM ann_pdf_files
                              WHERE status='ok'""").fetchone()
    log(f"本批:成功 {ok} / 已存在 {skip} / 失败 {fail}")
    log(f"归档库现状:{n:,} 个 PDF,共 {(total or 0)/1024**2:.1f} MB")
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit(not fail, {
        "mode": "purge" if "--清理" in sys.argv else "archive",
        "batch": len(batch), "ok": ok, "exists": skip, "failed": fail,
        "library": n, "total_mb": round((total or 0) / 1024**2, 1),
    }, code="partial_fail", msg=f"本批 {fail} 个归档失败(--补漏 可重试)")
    return 1 if fail else 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--limit', '--止'), command='公告PDF归档',
                allow_positional=True)
    sys.exit(_LOG.run(main))
