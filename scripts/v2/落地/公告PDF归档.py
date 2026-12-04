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
    python 公告PDF归档.py --dry-run     # 只出计划(不下载/不写库/不落文件),rc=0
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
#: CLI 参数白名单（2026-09-30 审计 P0-2；`--dry-run` 2026-10-21 批 C；
#: `--gate`/`--coverage`/`--self-test` 2026-11-11 DEF-20261110-86）
_KNOWN_FLAGS = ('--limit', '--json', '--补漏', '--清理', '--止', '--dry-run',
                '--gate', '--coverage', '--self-test')

import os, sys, time, hashlib, json
from pathlib import Path

import requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402
from 路径 import ROOT                                                   # noqa: E402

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


# ══════════════════════════════════════════════════════════════════════════════
# 启用开关 + 覆盖率读数（2026-11-11，DEF-20261110-86）
#
# 背景：本脚本自建立起**零载体** —— `日更机械.py` / `tasks.json` / `CLI清单.md` 三处
# 都没有它（rg "公告PDF归档" 命中 0），`ann_pdf_files` 因此长期空转、深度解析的源料层
# 一直是空的（同 `快讯日更` 的"声明 ≠ 接线"，DEF-20261031-01）。
# 修法 = 抄 `快讯日更.py` 的**走 A 接线**形态（代码就位 / 默认关 / 开关可审计）：
#   ① `日更机械.py` main 族加 `8g 公告PDF归档`（`--gate` 入口，deps=["8d"]、非关键）；
#   ② 开关 = `_state\日更\启用_ann_pdf.json`，**fail-closed**：缺文件 / 坏 JSON /
#      `enabled != true` / **无 `approved_by` 签字** / `until` 已过期 ⇒ 一律未启用
#      （跳过、rc=0 但明确打印原因 —— 跳过不是失败，否则日更链每天多一条红）；
#   ③ 覆盖率读数 = `--coverage`（README 口径：**分母 = ann_forecast/ann_express/
#      ann_disclosure 三张投影里带 PDF 链接的公告**，不是全部公告 ⇒ 年报这类不走
#      这三张表的公告**不在**分母里，读的时候别把它当成"全公告库覆盖率"）。
#
# 🔴 **默认关是刻意的**：打开开关 = 每天真的去巨潮拉 PDF（1.5s/个、单文件可达数 MB）
#    + 写 `ducklake_fin.ann_pdf_files`，属"改生产链路行为"，要老板签字才开。
# ══════════════════════════════════════════════════════════════════════════════
GATE_DIR = Path(os.environ.get("ADATA_ANN_PDF_GATE_DIR") or (ROOT / "_state" / "日更"))
GATE_FILE = GATE_DIR / "启用_ann_pdf.json"


def gate_state(path=None, today: str = "") -> tuple:
    """→ `(是否启用, 说明)`。**fail-closed**：证明不了"老板批过"就按未启用。纯函数（路径可注入）。"""
    p = Path(path) if path is not None else GATE_FILE
    if not p.exists():
        return False, f"未启用（{p} 不存在）"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                     # noqa: BLE001
        return False, f"未启用（开关文件读不出来：{type(e).__name__}）"
    if not isinstance(d, dict) or d.get("enabled") is not True:
        return False, f"未启用（{p.name} 里 enabled != true）"
    if not str(d.get("approved_by") or "").strip():
        return False, f"未启用（{p.name} 没写 approved_by ⇒ 没有签字人，fail-closed）"
    until = str(d.get("until") or "").strip()
    t = (today or time.strftime("%Y-%m-%d"))[:10]
    if until and t > until[:10]:
        return False, f"未启用（{p.name} 的 until={until} 已过期）"
    return True, (f"已启用（approved_by={d.get('approved_by')}"
                  + (f"，approved_at={d.get('approved_at')}" if d.get("approved_at") else "")
                  + (f"，until={until}" if until else "") + "）")


def check_gate(as_json: bool = False) -> bool:
    """`--gate`：**日更链专用入口**。未启用 ⇒ 打印原因（调用方给 rc=0，跳过不是失败）；启用 ⇒ True。"""
    on, why = gate_state()
    if on:
        log(f"公告PDF归档：{why}")
        return True
    if as_json:
        from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3 的唯一实现）
        emit_envelope("公告PDF归档 --gate", True,
                      {"enabled": False, "why": why,
                       "gate_file": str(GATE_FILE), "skipped": True})
    else:
        print(f"[SKIP] 公告PDF归档：{why} ⇒ 本轮不跑"
              f"（打开方式：写 `{GATE_FILE}` = "
              f'{{"enabled": true, "approved_by": "老板", "approved_at": "YYYY-MM-DD"}}；'
              f"缺陷单 DEF-20261110-86）", flush=True)
    return False


def coverage_of(total: int, ok: int, failed: int, purged: int) -> dict:
    """覆盖率纯函数（可自检）：分母 = 三张投影里带 PDF 链接的公告。

    `purged` = 按季滚动**主动删掉**的（索引保留、`path=''`）⇒ 既不算"已归档"也不算
    "待归档"，单独一栏；`pending` = 从没试过（`total - ok - failed - purged`）。
    """
    pending = max(0, total - ok - failed - purged)
    tried = ok + failed
    return {
        "total": total, "ok": ok, "failed": failed, "purged": purged, "pending": pending,
        "pct": round(100.0 * ok / total, 2) if total else None,
        "pct_excl_purged": round(100.0 * ok / (total - purged), 2) if total > purged else None,
        "pct_tried": round(100.0 * ok / tried, 2) if tried else None,
    }


def coverage(con, days: int = 90) -> dict:
    """公告 PDF 覆盖率**读数**（只读）：三张投影里应归档的 vs 索引里真归档的。

    `days` 只影响"近 N 天"那一栏（`window`），全历史栏照给 —— 别只报窗口值：
    `ann_pdf_files` 在 2026-11-11 之前**从来没被跑过**，全历史栏才是真账。
    """
    # ⚠️ `ann_date` 在投影表里是 **`YYYYMMDD` 字符串**（实测 20260715）⇒ 不能用
    #    `CAST(... AS DATE)` 硬转（ConversionException）；先按 8 位串裁成 ISO 再转。
    src = ("SELECT DISTINCT ann_id, "
           "CAST(strptime(ann_date, '%Y%m%d') AS DATE) AS ann_date FROM ("
           + _PDF_SOURCE_SQL + ") u WHERE ann_id <> '' AND length(ann_date) = 8")
    con.execute("CREATE OR REPLACE TEMP TABLE _cov_src AS " + src)
    has_idx = bool(con.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_name='ann_pdf_files'").fetchone()[0])
    out = {"index_table_exists": has_idx, "window_days": days}
    tot, tot_w = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE CAST(now() AS DATE) - ann_date <= ?) "
        "FROM _cov_src", [days]).fetchone()
    if has_idx:
        ok, bad, purged, other = con.execute(
            "SELECT count(*) FILTER (WHERE status='ok'), count(*) FILTER (WHERE status='failed'), "
            "count(*) FILTER (WHERE status='purged'), "
            "count(*) FILTER (WHERE status NOT IN ('ok','failed','purged')) "
            "FROM ann_pdf_files WHERE ann_id IN (SELECT ann_id FROM _cov_src)").fetchone()
        okw = con.execute(
            "SELECT count(*) FROM ann_pdf_files WHERE status='ok' AND ann_id IN "
            "(SELECT ann_id FROM _cov_src WHERE CAST(now() AS DATE) - ann_date <= ?)",
            [days]).fetchone()[0]
    else:
        ok = bad = purged = other = okw = 0
    out["all"] = dict(coverage_of(int(tot), int(ok), int(bad), int(purged)),
                      unknown_status=int(other))
    out["window"] = {"total": int(tot_w), "ok": int(okw),
                     "pct": round(100.0 * okw / tot_w, 2) if tot_w else None}
    return out


def _print_coverage(cov: dict) -> None:
    a = cov["all"]
    log(f"公告 PDF 覆盖率（分母 = ann_forecast/ann_express/ann_disclosure 里带 PDF 链接的公告）："
        f"已归档 {a['ok']:,} / 应归档 {a['total']:,} = {a['pct']}%"
        f"（待归档 {a['pending']:,} / 失败 {a['failed']:,} / 已按季清理 {a['purged']:,}；"
        f"剔除已清理后 {a['pct_excl_purged']}%）")
    w = cov["window"]
    log(f"  近 {cov['window_days']} 天：{w['ok']:,} / {w['total']:,} = {w['pct']}%")


def _self_test() -> int:
    """离线判据自证（不连库/不连网）：开关六态 + 覆盖率算法。"""
    import tempfile
    bad = 0

    def chk(name, cond, got=""):
        nonlocal bad
        if not cond:
            bad += 1
        print(("  ✓ " if cond else "  ✗ ") + name + (f" —— {got}" if got else ""), flush=True)

    d = Path(tempfile.mkdtemp(prefix="annpdfgate_"))
    p = d / "g.json"
    chk("① 开关文件不存在 ⇒ 未启用", gate_state(p)[0] is False, gate_state(p)[1])
    p.write_text('{"enabled": false, "approved_by": "X"}', encoding="utf-8")
    chk("② enabled=false ⇒ 未启用", gate_state(p)[0] is False, gate_state(p)[1])
    p.write_text('{"enabled": true}', encoding="utf-8")
    chk("③ enabled=true 但**无 approved_by** ⇒ 未启用（fail-closed：没签字就是没批）",
        gate_state(p)[0] is False, gate_state(p)[1])
    p.write_text('{"enabled": true, "approved_by": "老板"}', encoding="utf-8")
    chk("④ enabled=true + approved_by ⇒ **启用**（正常路径不许被误伤）",
        gate_state(p)[0] is True, gate_state(p)[1])
    p.write_text("{坏 json", encoding="utf-8")
    chk("⑤ 坏 JSON ⇒ 未启用", gate_state(p)[0] is False, gate_state(p)[1])
    p.write_text('{"enabled": true, "approved_by": "老板", "until": "2026-01-01"}', encoding="utf-8")
    chk("⑥ until 已过期 ⇒ 未启用", gate_state(p, today="2026-11-11")[0] is False,
        gate_state(p, today="2026-11-11")[1])
    p.write_text('{"enabled": true, "approved_by": "老板", "until": "2026-12-31"}', encoding="utf-8")
    chk("⑦ until 未过期 ⇒ 启用", gate_state(p, today="2026-11-11")[0] is True,
        gate_state(p, today="2026-11-11")[1])
    # 覆盖率算法：purged 既不算已归档也不算待归档；pct 分母是"应归档"总数
    c = coverage_of(1000, 800, 50, 100)
    chk("⑧ 覆盖率：ok=800/total=1000 ⇒ 80.00%，pending=50（=1000-800-50-100）",
        c["pct"] == 80.0 and c["pending"] == 50, str(c))
    chk("⑨ 剔除已按季清理后 800/900 = 88.89%（`pct_excl_purged`）",
        c["pct_excl_purged"] == round(100.0 * 800 / 900, 2), str(c["pct_excl_purged"]))
    chk("⑩ total=0 ⇒ pct=None（不许除以零、也不许报成 100%）",
        coverage_of(0, 0, 0, 0)["pct"] is None, str(coverage_of(0, 0, 0, 0)))
    chk("⑪ 全部都是 purged ⇒ pct_excl_purged=None（分母 0）",
        coverage_of(10, 0, 0, 10)["pct_excl_purged"] is None, str(coverage_of(10, 0, 0, 10)))
    print(("自检：" + ("全部通过" if not bad else f"{bad} 例失败")) + "（开关 7 例 + 覆盖率 4 例；不连网/不连库）",
          flush=True)
    return 0 if not bad else 1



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


#: 应归档公告的来源（三张投影，同一份 SQL 给 `fetch_batch` 与 `coverage` 共用 ⇒
#: 覆盖率的分母与真的去归档的集合**不可能漂**）。
_PDF_SOURCE_SQL = """
        SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1) AS ann_id,
               ts_code, ann_date, 'forecast' AS kind, title, pdf AS url
        FROM ann_forecast
        UNION ALL
        SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1), ts_code, ann_date,
               'express', title, pdf FROM ann_express
        UNION ALL
        SELECT regexp_extract(pdf, '([0-9]+)\\.PDF$', 1), ts_code, ann_date,
               'disclosure', title, pdf FROM ann_disclosure"""


def _pdf_batch_sql(has_index: bool, only_failed: bool) -> tuple:
    """待归档清单 SQL（`has_index=False` 时索引表还不存在，省掉 LEFT JOIN）。"""
    union = _PDF_SOURCE_SQL
    if not has_index:
        return (f"SELECT * FROM ({union}) a WHERE a.ann_id != '' LIMIT ?", [])
    cond = "p.status = 'failed'" if only_failed else "p.ann_id IS NULL"
    return (f"""SELECT a.ann_id, a.ts_code, a.ann_date, a.kind, a.title, a.url
        FROM ({union}) a
        LEFT JOIN ann_pdf_files p ON a.ann_id = p.ann_id
        WHERE a.ann_id != '' AND {cond} LIMIT ?""", [])


def dry_run(limit: int, only_failed: bool, as_json: bool,
            purge_mode: bool = False, cutoff: str = "") -> int:
    r"""`--dry-run`：**只读**算计划后 rc=0（不下载、不写库、不落原始层/PDF 文件）。

    🔴 短路点：真跑的第一笔写是 `lake_attach(..., ro=False)`＋`CREATE TABLE IF NOT EXISTS
    ann_pdf_files`（建索引表 = 写），随后才是下载与 DELETE+INSERT。本函数只开只读挂载。
    口径 = `工作区\CLI升级_20261020\dry_run矩阵.md` §4；判据 = `质检\CLI体检.py` 的 W11。
    """
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=2")
    # `use=True`：与真跑同一套无前缀表名（真跑 ro=False 自动 USE fin2）——`USE` 本身不是写
    lake_attach(con, "fin", alias="fin2", ro=True, use=True)    # 🔴 只读：计划期不许有写挂载
    has_idx = bool(con.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_name='ann_pdf_files'").fetchone()[0])
    plan = {"lake": "fin", "index_table_exists": has_idx, "mode": "archive",
            "pending": None, "by_day": {}, "by_kind": {}, "index_rows": None,
            "index_ok": None, "index_failed": None, "purge": None}
    try:
        if has_idx:
            n, ok, bad = con.execute(
                "SELECT count(*), count(*) FILTER (WHERE status='ok'), "
                "count(*) FILTER (WHERE status='failed') FROM fin2.ann_pdf_files").fetchone()
            plan["index_rows"], plan["index_ok"], plan["index_failed"] = int(n), int(ok), int(bad)
        if purge_mode:
            plan["mode"] = "purge"
            rows = con.execute("""
                SELECT count(*), COALESCE(SUM(size_bytes), 0) FROM fin2.ann_pdf_files
                WHERE status = 'ok' AND ann_date <= ? AND path != ''""", [cutoff]).fetchone() \
                if has_idx else (0, 0)
            plan["purge"] = {"cutoff": cutoff, "files": int(rows[0]), "bytes": int(rows[1])}
        else:
            sql, params = _pdf_batch_sql(has_idx, only_failed)
            batch = con.execute(sql, params + [limit]).fetchall()
            plan["mode"] = "补漏(只重试 failed)" if only_failed else "增量(从未归档)"
            plan["pending"] = len(batch)
            by_day, by_kind = {}, {}
            for _i, _t, d, k, _ti, _u in batch:
                by_day[d] = by_day.get(d, 0) + 1
                by_kind[k] = by_kind.get(k, 0) + 1
            plan["by_day"] = dict(sorted(by_day.items()))
            plan["by_kind"] = dict(sorted(by_kind.items()))
    finally:
        con.close()

    if as_json:
        env = {"schema": 1, "ok": True, "command": "公告PDF归档 --dry-run",
               "data": dict(plan, dry_run=True, limit=limit)}
        print(json.dumps(env, default=str, ensure_ascii=False), flush=True)
        return 0
    print("== 公告PDF归档 --dry-run（只出计划：不下载 / 不写库 / 不写原始层 / 不落文件）==")
    print("  目标库：fin（本次只读挂载；真跑是 ro=False 写挂载 → USE fin2）")
    print("  索引表 ann_pdf_files：%s" % (
        ("%s 行（ok %s / failed %s）" % (f"{plan['index_rows']:,}",
                                       f"{plan['index_ok']:,}", f"{plan['index_failed']:,}"))
        if has_idx else "**不存在** —— 真跑会先 CREATE TABLE（这也是一笔写）"))
    if purge_mode:
        p = plan["purge"]
        print("  模式：--清理（按季滚动）  止=%s" % p["cutoff"])
        print("  真跑会：删除 ann_date ≤ %s 的 **%s** 个 PDF 文件（释放约 %.1f MB），"
              "索引保留（status→purged、path=''）"
              % (p["cutoff"], f"{p['files']:,}", p["bytes"] / 1024 ** 2))
        print("  写库：ann_pdf_files 逐行 UPDATE %s 条（DELETE 文件 ≠ 删索引）" % f"{p['files']:,}")
        print("  不写：不下载任何 PDF、不写原始层、不动 ann_pdf 下其它文件")
        return 0
    print("  模式：%s   --limit %d" % (plan["mode"], limit))
    print("  待归档：%s 个" % plan["pending"])
    if plan["by_day"]:
        _bd = "、".join("%s×%d" % (d, n) for d, n in list(plan["by_day"].items())[:8])
        print("    按公告日：%s%s" % (_bd, "…" if len(plan["by_day"]) > 8 else ""))
    if plan["by_kind"]:
        print("    按类型：%s" % "、".join("%s×%d" % (k, n) for k, n in plan["by_kind"].items()))
    print("  真跑会：① GET %s<url> → %s\\<ann_date>\\<ann_id>.PDF（.tmp→os.replace 原子写）"
          % (BASE, PDF_DIR))
    print("           ② 原始层 D:/A-data/raw/ann/<ann_date>/pdf_<ann_id>.gz（源原样字节）")
    print("           ③ fin.ann_pdf_files 每个 DELETE+INSERT 1 行 ⇒ 索引预计 +%s 行"
          % plan["pending"])
    print("           ④ notify_backup()（锚点变了才打快照）")
    print("  预计耗时 ≈ %d 秒（限速 1.5s/个 + sha256 读回）" % (plan["pending"] * 2))
    print("  不写：不下载、不落 PDF/原始层、不动 ann_pdf_files 既有行")
    return 0


def main() -> int:
    limit = 50
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    only_failed = "--补漏" in sys.argv
    as_json = "--json" in sys.argv

    def emit(ok_, data=None, code="", msg=""):
        if not as_json:
            return
        # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope`。
        # 成功路径与旧形态**逐字节一致**（`{schema,ok,command,data}`、ensure_ascii=True）；
        # 失败路径按契约 §1.A 多出扁平 `code`/`msg` 两个兼容键（旧形态只有 `error{code,message}`）。
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("公告PDF归档", ok_, data=data, code=code, msg=msg, ensure_ascii=True)

    # 🔴 `--self-test` / `--gate` / `--coverage` 三个入口都在**任何写挂载之前**
    #    （DEF-20261110-86：日更链走 `--gate`，未启用必须秒退且不碰 lake）。
    if "--self-test" in sys.argv:
        return _self_test()
    if "--gate" in sys.argv and not check_gate(as_json=as_json):
        return 0        # 未启用 ⇒ 跳过，不是失败（日更链天天跑这一句）

    if "--coverage" in sys.argv:
        import duckdb
        con = duckdb.connect()
        con.execute("SET threads=2")
        con.execute("SET memory_limit='4GB'")
        lake_attach(con, "fin", alias="fin2", ro=True, use=True)
        try:
            cov = coverage(con)
        finally:
            con.close()
        if as_json:
            emit(True, dict(cov, mode="coverage"))
        else:
            print("== 公告PDF归档 --coverage（只读）==", flush=True)
            _print_coverage(cov)
        return 0

    # 🔴 `--dry-run` 短路（2026-10-21 批 C）：必须在 `lake_attach(ro=False)` / DDL /
    #    任何下载或落盘之前 —— 三个模式（增量 / --补漏 / --清理）都只出计划。
    if "--dry-run" in sys.argv:
        if "--清理" in sys.argv:
            if "--止" not in sys.argv or sys.argv.index("--止") + 1 >= len(sys.argv):
                print("bad_args: --清理 需要 --止 YYYYMMDD（dry-run 同样校验）", file=sys.stderr)
                return 2
            return dry_run(limit, only_failed, as_json, True, sys.argv[sys.argv.index("--止") + 1])
        return dry_run(limit, only_failed, as_json)

    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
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
    # 🔴 DEF-20261110-86：每轮都给一次**覆盖率读数**（否则"接了线但没人知道覆盖到哪"
    #    与没接线在观感上没区别）。只读、秒级。
    _cov = coverage(con)
    _print_coverage(_cov)
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit(not fail, {
        "mode": "purge" if "--清理" in sys.argv else "archive",
        "batch": len(batch), "ok": ok, "exists": skip, "failed": fail,
        "library": n, "total_mb": round((total or 0) / 1024**2, 1),
        "coverage": _cov,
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
