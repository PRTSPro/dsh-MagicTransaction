# -*- coding: utf-8 -*-
r"""研报日更（东财研报中心 → ducklake_rep + rep_md\ 正文存档）—— 日更 ⑧e 步。

用法：%PY% scripts\v2\落地\研报日更.py [--date D | --start D --end D] [--补漏|--backfill] [--dry-run] [--json]

## 干什么
1. **元数据**：按日全市场枚举当日研报（个股/行业/策略·宏观·晨会），落 `ducklake_rep.rep_master`；
2. **正文存档**：逐篇取 PDF → pypdfium2 抽文本 → markdown 落
   `E:\A-data\rep_md\<YYYY>\<YYYY-MM-DD>\<rep_id>.md` + 当日 `_index.md`（**持久层、AI 可读**）；
3. **账本**：`rep_import_log` 记源声明量 vs 实存、md 成功/无文本层/失败、请求数、耗时（幂等重跑）；
4. **索引**：`rep_md_index` 记每篇 md 的路径/字符数/页数/引擎/状态/指纹；
5. **原始层**（2026-10-13 接入）：`D:/A-data/raw/rep\<pub_date>\rep_<pub_date>_q<Q>.gz` ——
   把东财 `reportapi` 每次响应的**源原样字节**留一份（按 qType 分文件，同 qType 的多页合并成
   一个 JSON 数组）。与 `rep_master.raw_json`（记录级，49 键）**并存**，职责不同，见下方注释。

## 源协议与实测（详见 `scripts\v2\研报规则.py` 模块 docstring）
- `reportapi.eastmoney.com/report/list`，`code=*` 全市场按日枚举；`qType=0/1/2`；`hits`=总数、`TotalPage` 翻页；
- PDF `pdf.dfcfw.com/pdf/H3_<infoCode>_1.pdf` 有 **TencentEdgeOne 反爬**（挑战页 200/application/pdf
  ⇒ 必须验 `%PDF` 魔数），脚本按 `edgeone_cookies()` 解 cookie 后重试。

## 跑法
    %PY% scripts\v2\落地\研报日更.py --init                 # 首次建库（建 8 张表）
    %PY% scripts\v2\落地\研报日更.py --date 2026-10-12      # 当天（缺省就是今天）
    %PY% scripts\v2\落地\研报日更.py --start 2026-10-09 --end 2026-10-12
    %PY% scripts\v2\落地\研报日更.py --补漏                  # 重跑「账本非 ok / md 不齐 / 有 md fail」的日子（别名 --backfill，同义；判据 = BACKFILL_SQL）
    %PY% scripts\v2\落地\研报日更.py --no-md --date ...     # 只回填元数据（正文稍后补）
    %PY% scripts\v2\落地\研报日更.py --status / --verify    # 看进度 / 账本对账（不拉数）
    %PY% scripts\v2\落地\研报日更.py --self-test            # 离线自检（不联网）

## 退出码
0 = 全部 ok；1 = 存在 partial/fail（含 md 失败）；2 = 参数错。
`--json` 时 envelope 走 stdout 最后一行（schema=1）。

## 边界（不许瞎想的那些）
- **当日盘中跑会偏少**：研报多在盘后发布（2026-10-12 15:00 实测仅 6 篇个股研报；
  2026-04-29 全天 250 篇）⇒ 日更挂在**盘后**，或次日用 `--补漏` 复跑。
- **PDF 覆盖**：`attachType=0` 才有 PDF（实测当日样本 100%）；源侧缺 PDF 记 `gone` 不重试。
- **正文是"PDF 文本层"而非版面还原**：表格会退化成逐行文本（不做 OCR、不做版式重排）。
- qType>=3 实测恒 0 条 ⇒ 本脚本只拉 0/1/2（新股/机构调研栏目**不在本接口**，未接）。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--date", "--start", "--end", "--json", "--self-test", "--status", "--verify",
                "--dry-run", "--补漏", "--backfill", "--force-md", "--no-md", "--keep-pdf", "--init",
                "--limit", "--interval", "--md-scope")
_KNOWN_SWITCHES = ()
_VALUE_FLAGS = ("--date", "--start", "--end", "--limit", "--interval", "--md-scope")

import argparse                                                 # noqa: E402
import contextlib                                               # noqa: E402
import hashlib                                                  # noqa: E402
import json                                                     # noqa: E402
import os                                                       # noqa: E402
import random                                                   # noqa: E402
import threading                                                # noqa: E402
import time                                                     # noqa: E402
from datetime import date, datetime, timedelta                  # noqa: E402
from pathlib import Path                                        # noqa: E402

import pandas as pd                                             # noqa: E402
import requests                                                 # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, str(Path(__file__).resolve().parent))   # `_原始层助手` 与落地脚本同目录
from lakedb import lake_attach, notify_backup                    # noqa: E402
import 研报规则 as R                                             # noqa: E402
from _原始层助手 import WriterRegistry                           # noqa: E402

ROOT = Path(r"E:\A-data")
LAKE_KEY = "rep"
#: 限速（可变，--interval 覆盖）：东财系（reportapi）实测 >5/s、200 分会封 IP ⇒ 串行 1s+；
#: PDF CDN 实测 0.05~0.36s/篇 ⇒ 0.6s 间隔足够温和。用 dict 而非 global，免得踩
#: "name used prior to global declaration"（本脚本 2026-10-12 首跑就栽在这）。
TH = {"api": 1.0, "pdf": 0.6}
HARD_TIMEOUT = 90           # 单请求硬超时（工作线程 + join；照公告域的黑洞教训）
RETRY = 3
BACKOFF = (2, 6, 18)

S = requests.Session()
S.trust_env = False
S.headers.update({"User-Agent": R.UA, "Referer": "https://data.eastmoney.com/report/"})
_last = [0.0]
_cookies = {}               # EdgeOne cookie 缓存（挑战出现才重解）


def _new_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": R.UA, "Referer": "https://data.eastmoney.com/report/"})
    return s


def throttle(sec: float) -> None:
    """全局串行限速（带上限的抖动，别打成节拍器）。"""
    gap = float(sec) + random.uniform(0, sec * 0.3)
    wait = _last[0] + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()


# ---------------------------------------------------------------- 原始层接线
# 2026-10-13 老板指示：**进 DuckLake 的数据必须先落原始层**（源原样字节，见 scripts\v2\原始层.py）。
# ⚠️ 与既有 `rep_master.raw_json` 的关系（**两份都要，职责不同，别互相替代**）：
#   · `raw_json` 列 = **记录级**留存（源 record 全部 49 键，但已经是"解析 → 再序列化"的产物，
#     且带上了我们注入的 `_qtype`）；本文件化原始层 = **响应级**留存（HTTP 响应的原样字节，
#     含分页/总数等**不在 record 里的字段**，可确定性重放"换一套映射重算"）。
#   ⇒ 本次是**加法**：raw_json 一行未动。
#
# 🔴 2026-10-18 **收敛**：本脚本原先自带一份"分页缓冲 → 合并 → 落盘"实现，与加密域
#    `_cryptosrc.py`、`_原始层助手.py`、`公告日更.py` **四份并存、已漂移出 5 处行为差**。
#    现在**落盘骨架只有一份** = `_原始层助手.py`；本脚本只留"接线"（谁在什么时机 feed、
#    用什么 ident、用什么 note 形态）。差异表见该模块 docstring；
#    逐字节对拍夹具（旧实现 vs 现实现）见 `工作区\架构审查_20261018\原始层对拍\对拍原始层.py`。
#
# 存储：`D:/A-data/raw/rep\<YYYY-MM-DD>\rep_<YYYY-MM-DD>_q<Q>.gz`
#   · **按 qType 分文件**（0 个股 / 1 行业 / 2 策略·宏观·晨会）：三者是**独立的翻页作用域**
#     （各自的 hits/TotalPage），合一份会让"某类翻页失败"污染另两类的完整性判读；
#   · 一天内**同一 qType 的全部页合并成一个 JSON 数组** `[页1,页2,…]`——分页不合并会互相覆盖、
#     **静默丢第一页**（2026-10-13 实测，与加密域同因）；
#   · 日期用 `pub_date`（源按发布日枚举，与 lake 的 `rep_master.pub_date` 同口径）。
#   · **PDF 不进原始层**：`rep_md\` 已是正文持久层，PDF 只是中间物（原始层只存 JSON 响应）。
#   · EdgeOne 挑战页（反爬）也不进：它不是数据（`fetch_pdf` 里那一步只解 cookie）。
RAW_DOMAIN = "rep"
_RAW_STAT = {"files": 0, "chunks": 0, "unchanged": 0, "kept": 0, "failed": 0}


def _raw_on() -> bool:
    """落盘开关（`ADATA_RAW_LAYER=0` 关闭）：关掉时**不缓冲也不落盘**，取数照常。"""
    return os.environ.get("ADATA_RAW_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off")


def _raw_ident(day: str, qtype: int) -> str:
    """原始层自然键（**带横线**，与 原始层规则.py 的 `rep_{pub_date}*` 模板同形）。"""
    return "rep_%s_q%d" % (R.iso_day(day), int(qtype))


def _raw_note(msg: str) -> None:
    """原始层相关的人读告警（同时落统一日志 logs\\）。"""
    print("  " + msg, flush=True)
    try:
        _LOG.info(msg, quiet=True)
    except Exception:                                             # noqa: BLE001
        pass


#: 本 (日, qType)（ident=`rep_<日>_q<Q>`）的写入器：**懒建 / 进程内复用** —— `_raw_land` 在
#: 翻页循环深处被调，拿不到写入器对象，只能按 ident 找（见 `_原始层助手.WriterRegistry`）。
#: `note_style="layout"`：本域 note 形态是 `http-bytes xNchunks [标签×数]` —— **逐字节保留**
#: （note 是 `.meta` 的一部分，改形态等于改元数据）。
_RAW_W = WriterRegistry(domain=RAW_DOMAIN, note_style="layout", guard=True, log=_raw_note,
                        refuse_hint="（缺页由 --补漏/凌晨补拉重取）")


def _raw_writer(day: str, qtype: int):
    """本 (日, qType) 的写入器（懒建）。开关关时也会建出来，但 `feed()`/`flush()` 都是空转。"""
    return _RAW_W.get(day=day, ident=_raw_ident(day, qtype))


def _raw_land(day: str, qtype: int, r, *, tag: str = "",
              url: str = "", params: dict = None) -> None:
    """把**源返回的原样字节**暂存进缓冲（真正的落盘在作用域退出时）。

    ⚠️ 只在**响应成功且可解析（`resp.json()` 已通过）**处调用：非 200 / 非 JSON 的那几次
      重试不是数据（HTML 错误页混进合并数组会让整份 `json.loads` 失败，也违背"原始层 =
      源数据原样"）⇒ 失败页**不落**；重取由 `--补漏` 与凌晨补拉任务负责。

    🔴 `url`/`params` **逐页**都给（本页的页码都在里面）⇒ `.meta.chunks` 逐片记真话。
       旧实现只记"该 ident 的**第一个**请求"，于是多页文件的 `.meta.params_last` 撒谎
       （2026-10-18 统一时一并修，见 `_原始层助手` 差异表 #2）。
    """
    if not _raw_on():
        return
    _raw_writer(day, qtype).feed(r, tag=tag, url=url, params=params)


def _raw_flush(day: str, qtype: int) -> dict:
    """把该 (日, qType) 攒下的分片**合并成一份**落盘（同 (域,日,ident) 覆盖 = 幂等）。**绝不抛**。

    「只增不减」（fail-closed）与**逐分片元数据**都在 `_原始层助手` 里（本脚本不再自己实现）：
    重跑同一日时若本次拿到的分片比已落盘的少（限流丢页 / 中途失败），**拒绝覆盖**并告警 ——
    原始层是"当前已知的源原样"，不该被更差的一份替换（对照数怎么算见
    `_原始层助手.existing_chunks`：读 `.meta.note` 的 `xNchunks`，不是"数载荷元素"）。
    """
    st = _RAW_W.flush(_raw_ident(day, qtype))
    _RAW_STAT["failed"] += int(st.get("failed", 0))
    if st.get("kept"):
        _RAW_STAT["kept"] += 1
        return {"files": 0, "chunks": int(st.get("chunks", 0)), "kept": True}
    if st.get("files"):
        _RAW_STAT["files"] += 1
        _RAW_STAT["chunks"] += int(st.get("chunks", 0))
        if not st.get("new") and not st.get("changed"):
            _RAW_STAT["unchanged"] += 1
    return st


@contextlib.contextmanager
def _raw_scope(day: str, qtype: int):
    """一个 qType 的翻页作用域：**退出时**才把攒下的分片合并落盘。

    分页必须在作用域退出时才落（否则后页覆盖前页）；异常路径也走 flush（尽力留痕，
    且"只增不减"保证不会把完整的那份弄丢）。flush 自身抛异常也不影响取数结果。
    """
    try:
        yield
    finally:
        try:
            _raw_flush(day, qtype)
        except Exception as e:                                    # noqa: BLE001
            _RAW_STAT["failed"] += 1
            _raw_note("⚠️ 原始层合并落盘失败（%s: %s）" % (type(e).__name__, e))


def hard_get(url: str, params: dict = None, timeout=(10, 60)) -> requests.Response:
    """带硬超时的 GET（工作线程 + join）。

    为什么要有：源被限流时会出现「TCP 已建立但一个字节都不回」的黑洞
    （公告域实测挂 21 分钟），requests 的单次 read timeout 兜不住。
    ⚠️ 超时路径**不许** close 会话（会与被卡住的 worker 抢连接池锁 ⇒ 死锁），改为丢弃重建。
    """
    box = {}

    def work():
        try:
            box["resp"] = S.get(url, params=params, timeout=timeout)
        except Exception as e:                                    # noqa: BLE001
            box["err"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(HARD_TIMEOUT)
    if th.is_alive():
        globals()["S"] = _new_session()
        raise TimeoutError("硬超时 %ds：%s" % (HARD_TIMEOUT, url))
    if "err" in box:
        raise box["err"]
    return box["resp"]


def fetch_qtype(day: str, qtype: int) -> tuple:
    """单日单 qType 全量翻页 → (rows, declared_hits, pages, requests)。

    **原始层作用域在此**：该 qType 全部页退出时合并成一个 JSON 数组落一份（见 `_fetch_qtype`）。
    """
    with _raw_scope(day, qtype):
        return _fetch_qtype(day, qtype)


def _fetch_qtype(day: str, qtype: int) -> tuple:
    """单日单 qType 全量翻页 → (rows, declared_hits, pages, requests)。"""
    rows, page, declared, req = [], 1, 0, 0
    while page <= 60:
        params = {"industryCode": "*", "pageSize": str(R.PAGE_SIZE), "industry": "*", "rating": "*",
                  "ratingChange": "*", "beginTime": day, "endTime": day, "pageNo": str(page),
                  "fields": "", "qType": str(qtype), "orgCode": "", "code": "*", "rcode": "",
                  "p": str(page), "pageNum": str(page), "pageNumber": str(page)}
        last_err = None
        for i in range(RETRY):
            try:
                throttle(TH["api"])
                resp = hard_get(R.REPORT_API, params=params)
                req += 1
                if resp.status_code != 200:
                    raise RuntimeError("HTTP %s" % resp.status_code)
                d = resp.json()
                # 原始层（2026-10-13）：**成功且可解析**的这一页原样字节入缓冲；
                # 落盘在 `fetch_qtype` 的作用域退出时（合并成一个 JSON 数组，见 _原始层助手 的说明）。
                _raw_land(day, qtype, resp, tag="q%d" % qtype,
                          url=R.REPORT_API, params=params)
                last_err = None
                break
            except Exception as e:                                # noqa: BLE001
                last_err = e
                if i + 1 < RETRY:
                    time.sleep(BACKOFF[i])
        if last_err is not None:
            raise RuntimeError("qType=%d 第 %d 页取数失败：%s" % (qtype, page, last_err))
        if page == 1:
            declared = int(d.get("hits") or 0)
        rs = d.get("data") or []
        if not rs:
            break
        rows.extend(rs)
        if page >= int(d.get("TotalPage") or 1):
            break
        page += 1
    for r in rows:
        r["_qtype"] = qtype
    return rows, declared, page, req


def fetch_day(day: str) -> dict:
    """取一天全量（三类合并去重）。"""
    per, rows, declared, reqs = {}, [], 0, 0
    for qt in R.QTYPES:
        rs, dec, pages, req = fetch_qtype(day, qt)
        per[qt] = {"n": len(rs), "declared": dec, "pages": pages}
        declared += dec
        reqs += req
        rows.extend(rs)
    uniq, seen = [], set()
    for r in rows:
        rid = (r.get("infoCode") or "").strip()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        uniq.append(r)
    return {"rows": uniq, "per": per, "declared": declared, "requests": reqs, "dup": len(rows) - len(uniq)}


DDL = R.DDL


def ensure_tables(con) -> None:
    for name, ddl in DDL.items():
        con.execute(ddl)
        R.ensure_columns(con, name, ddl)


def master_df(rows: list, md_prev: dict | None = None) -> pd.DataFrame:
    """record → DataFrame（**列序 = MASTER_COLS**，数值用可空 dtype 以便落 NULL）。

    `md_prev` = 当日 `rep_md_index` 的既有 md 元数据（`{rep_id: {md_path, md_chars,
    md_pages, status}}`），用于**回填**而不是清空 md 四列。

    🔴 为什么需要它（2026-10-13 实测修）：原先这四列**无条件置 None**，
    而 `md_candidates` 判定"已做"看的是 `rep_md_index`（不看 rep_master）⇒
    一旦重取某日的元数据（任何 `--no-md` 重跑、或重跑已 md 完成的日子），
    `rep_master.md_*` 就**永久变 NULL 且永不自愈**（`md_candidates` 认为无需重做）。
    实测：10-09 的 79 行入库 2 秒后 md 四列已填，`--no-md` 重跑后 79/79 全 NULL。
    """
    now = pd.Timestamp.now()
    md_prev = md_prev or {}
    recs = []
    for r in rows:
        row = R.record_to_row(r)
        row["raw_json"] = json.dumps(r, ensure_ascii=False)
        row["source"] = R.SOURCE
        row["fetched_at"] = now
        # md 四列：**有既有索引就回填**，没有才留空（由正文阶段去生成）
        prev = md_prev.get(row.get("rep_id") or "")
        if prev:
            row["md_path"] = prev.get("md_path")
            row["md_chars"] = prev.get("md_chars")
            row["md_pages"] = prev.get("md_pages")
            row["md_status"] = prev.get("status")
        else:
            row["md_path"] = row.get("md_path") or None
            row["md_chars"] = None
            row["md_pages"] = None
            row["md_status"] = None
        recs.append({c: row.get(c) for c in R.MASTER_COLS})
    df = pd.DataFrame(recs, columns=list(R.MASTER_COLS))
    for c in ("qtype", "report_type", "rating_change_raw"):
        pass
    for c in ("qtype", "report_type", "attach_pages", "attach_size", "md_chars", "md_pages"):
        df[c] = pd.array(df[c], dtype="Int64") if len(df) else pd.array([], dtype="Int64")
    for c in ("rating_value", "last_rating_value", "aim_price_t", "aim_price_l", "eps_this_year",
              "eps_next_year", "eps_next2_year", "eps_last_year", "pe_this_year", "pe_next_year",
              "pe_next2_year", "pe_last_year", "actual_last_year_eps", "actual_last_two_year_eps",
              "new_issue_price", "new_pe_issue_a"):
        df[c] = pd.array(df[c], dtype="Float64") if len(df) else pd.array([], dtype="Float64")
    df["is_new"] = pd.array(df["is_new"], dtype="boolean") if len(df) else pd.array([], dtype="boolean")
    df["pub_date"] = pd.to_datetime(df["pub_date"], errors="coerce").dt.date
    df["pub_time"] = pd.to_datetime(df["pub_time"], errors="coerce")
    df["fetched_at"] = pd.to_datetime(df["fetched_at"])
    return df


def write_day(con, day: str, rows: list, stats: dict, requests_n: int, elapsed: float,
              note: str = "") -> dict:
    """幂等写一天：DELETE 当日 → INSERT → 读回核对 → 账本。"""
    # 读当日既有 md 索引 ⇒ 重取元数据时**回填**而不是清空（见 master_df 的注释）
    md_prev = {r[0]: {"md_path": r[1], "md_chars": r[2], "md_pages": r[3], "status": r[4]}
               for r in con.execute(
                   "SELECT rep_id, md_path, md_chars, md_pages, status "
                   "FROM rep_md_index WHERE pub_date = ?", [day]).fetchall()}
    df = master_df(rows, md_prev)
    if list(df.columns) != list(R.MASTER_COLS):
        raise RuntimeError("列序与 MASTER_COLS 不一致（写库前 fail-closed）")
    con.execute("BEGIN")
    try:
        con.execute("DELETE FROM rep_master WHERE pub_date = ?", [day])
        if len(df):
            con.register("df_master", df)
            con.execute("INSERT INTO rep_master SELECT * FROM df_master")
            con.unregister("df_master")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    n_back = con.execute("SELECT count(*) FROM rep_master WHERE pub_date = ?", [day]).fetchone()[0]
    if n_back != len(df):
        raise RuntimeError("写后核对不符：库内 %d / 应有 %d（拒绝落账本）" % (n_back, len(df)))
    bad = con.execute("SELECT count(*) FROM rep_master WHERE pub_date = ? AND (rep_id IS NULL OR rep_id = '')",
                      [day]).fetchone()[0]
    if bad:
        raise RuntimeError("存在空 rep_id 行 %d 条（源侧异常，拒绝落账本）" % bad)
    # 🔴 2026-10-22 修：整日重写后**必须**清掉主表里已不存在的 md 索引行（源侧撤稿会缩表）
    orphans = prune_orphan_md(con, day)
    if orphans:
        print("[md_index] 清理孤儿 %d 条（源侧撤稿/改写 ⇒ 主表已无该 rep_id）：%s"
              % (len(orphans), ",".join(orphans[:10])))
    status = "ok" if n_back >= stats["declared"] else "partial"
    note = note or ("源声明 %d / 实存 %d（去重后 %d）" % (stats["declared"], n_back, len(rows)))
    con.execute("""DELETE FROM rep_import_log WHERE pub_date = ? AND source = ?""", [day, R.SOURCE])
    q = per_q(stats)
    con.execute("""INSERT INTO rep_import_log
        (pub_date, source, status, declared_hits, stored_rows, n_q0, n_q1, n_q2,
         md_ok, md_empty, md_fail, pdf_ok, pdf_fail, md_fail_ids, requests, elapsed_s,
         first_ok_at, last_run_at, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, '', ?, ?, ?, ?, ?)""",
                [day, R.SOURCE, status, stats["declared"], n_back,
                 q[0], q[1], q[2], requests_n, round(elapsed, 2),
                 pd.Timestamp.now() if status == "ok" else None, pd.Timestamp.now(), note])
    return {"stored": n_back, "status": status, "declared": stats["declared"]}


def per_q(stats: dict) -> tuple:
    return (stats["per"].get(0, {}).get("n", 0), stats["per"].get(1, {}).get("n", 0),
            stats["per"].get(2, {}).get("n", 0))


# ---------------------------------------------------------------- 正文层
def _pypdf_extract(pdf_bytes: bytes) -> tuple:
    """pypdf 抽取（**独立第二引擎**）→ `(正文, 页数)`。"""
    import io

    from pypdf import PdfReader
    rd = PdfReader(io.BytesIO(pdf_bytes))
    parts = [pg.extract_text() or "" for pg in rd.pages]
    return "\n\n".join(parts), len(parts)


def pdf_to_text_alt(pdf_bytes: bytes) -> tuple:
    """**第二引擎**（pypdf）单独抽一遍 → `(正文, 页数)`。R9b 用它复核"是不是真没有正文"。

    🔴 2026-11-07（R9b 误红归因）：`pdf_to_text` 的 pypdf 分支**只在 pdfium 抛异常时**才走 ——
    pdfium 若"能开、但一个字都抽不出来"（嵌入字体无 ToUnicode / 字体残缺），落地会把正文
    记成 `empty`，而没有任何人复核过"换个引擎是不是就有了"。R9b 现在两个互不依赖的引擎
    各抽一遍：**两边都抽不到**才算"真没有正文"。
    """
    return _pypdf_extract(pdf_bytes)


def pdf_to_text(pdf_bytes: bytes) -> tuple:
    """PDF → (正文, 页数, 引擎)。pdfium 优先，失败回落 pypdf（**回落也留痕**）。"""
    engine = "pdfium"
    try:
        import io

        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(io.BytesIO(pdf_bytes))
        n = len(doc)
        parts = []
        for i in range(n):
            try:
                parts.append(doc[i].get_textpage().get_text_range() or "")
            except Exception:                                     # noqa: BLE001
                parts.append("")
        return "\n\n".join(parts), n, engine
    except Exception:                                             # noqa: BLE001
        engine = "pypdf(回落)"
        text, n = _pypdf_extract(pdf_bytes)
        return text, n, engine


class PdfGone(RuntimeError):
    """源侧不存在该 PDF（404/410）：记 gone，不重试。"""


class SourceAltFormat(RuntimeError):
    """源侧给的**不是 PDF 但是正文**（文本页 / DOCX）：正文拿得到，走 md 渲染。

    2026-10-19 新增。为什么单开一类而不是并入 `PdfGone`：语义不同 ——
    `gone` = 源侧**没有**这篇（正文永久不可得）；本类 = 正文**有**、只是形态不同
    （必须渲染入库，否则正文永久缺）。两者都不该被当成 `fail` 每轮重试
    （实测：这一类让整条研报链连续 8 轮 FAIL，2026-10-14~10-18）。
    """

    def __init__(self, content: bytes, kind: str) -> None:
        super().__init__("源侧%s（%d bytes）" % (kind, len(content)))
        self.content = content
        self.kind = kind


class TextPage(SourceAltFormat):
    """源侧文本页（`【内容摘要】…` 形态）。"""

    def __init__(self, content: bytes) -> None:
        super().__init__(content, "文本页")


class DocxPage(SourceAltFormat):
    """源侧 DOCX（`PK\\x03\\x04` 形态）。"""

    def __init__(self, content: bytes) -> None:
        super().__init__(content, "docx")


def _body_hint(body: bytes) -> str:
    r"""非 PDF 响应的**内容特征**（给报错文案用）—— 2026-11-05，DEF-20261103-08。

    起因：旧报错只写"非挑战页"，实测 `AP202610211830757877` 是一份 **GBK 文本页**，
    但要靠手工解 EdgeOne cookie + 逐编码试解才看得出来（一条 `fail` 让 research 连续 8 晚 rc=1）。
    ⇒ 把"能看出来的东西"直接写进报错：① 哪些结构化标记在哪个编码下命中；
    ② 有没有 PDF/DOCX/HTML 特征。这样下次看台账就知道该不该补识别分支。
    """
    hints = []
    for enc in R.TEXT_PAGE_ENCODINGS:
        try:
            head = body[:R.TEXT_PAGE_HEAD].decode(enc, errors="replace")
        except Exception:                                     # noqa: BLE001
            continue
        if R.TEXT_PAGE_BODY_MARK in R._canon_marks(head):
            hints.append("%s 命中%s" % (enc, R.TEXT_PAGE_BODY_MARK))
    if not hints:
        hints.append("任何编码都没命中%s" % R.TEXT_PAGE_BODY_MARK)
    if b"<html" in body[:2000].lower() or b"<!doctype" in body[:2000].lower():
        hints.append("像 HTML")
    return "；" + "、".join(hints)


def fetch_pdf(rep_id: str, keep_path: Path = None) -> bytes:
    """取 PDF（含 EdgeOne 挑战处理）。返回原始字节。

    🔴 2026-10-19：**非 PDF 响应分两类**，不能一律当失败 ——
      · `PdfGone`（404/410）：源侧没有这篇 ⇒ 记 gone、不重试（既有）；
      · `TextPage`（源侧返回**同一篇研报的文本页**）：正文拿得到，只是不是 PDF
        ⇒ 由调用方渲染成 md（新增分支）。旧代码把这一类记 `fail` 并**每轮重试**
        ⇒ 一篇正文永久缺 + 整条研报链连续 8 轮 FAIL（实测 2026-10-14~10-18）。
    """
    global _cookies
    url = R.pdf_url(rep_id)
    last = None
    text_page = None
    text_kind = ""
    for attempt in range(RETRY + 1):
        try:
            throttle(TH["pdf"])
            for k, v in _cookies.items():
                S.cookies.set(k, v, domain="pdf.dfcfw.com")
            resp = hard_get(url, timeout=(10, 60))
        except Exception as e:                                    # noqa: BLE001
            last = e
            time.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
            continue
        if resp.status_code in (404, 410):
            raise PdfGone("HTTP %s（源侧不存在）" % resp.status_code)
        if resp.status_code != 200:
            last = RuntimeError("HTTP %s" % resp.status_code)
            time.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
            continue
        body = resp.content
        if body[:5] == b"%PDF-":
            if keep_path is not None:
                keep_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = Path(str(keep_path) + ".tmp")
                tmp.write_bytes(body)
                os.replace(tmp, keep_path)
            return body
        if R.is_challenge(body):
            act, ck = R.challenge_action(resp.text, _cookies)
            if act == "retry":
                _cookies = ck
                continue                       # 带 cookie 重试（不 sleep，直接再取）
            # 解不出 / 同一份 cookie 被**再次**挑战 ⇒ 换**新会话**再试：实测新会话首请求常直接
            # 回真 PDF（2026-11-11 02:48 前一位 dev 复现）。旧 cookie 对新会话无意义，一并丢掉，
            # 免得把坏 token 打进下一次请求。旧实现解不出就落在下面「非 PDF 响应」分支、
            # 用同一个会话反复重试 ⇒ 挑战窗口内整批 md 全红（22:40~02:48 实测 126 篇 × 45s）。
            _cookies = {}
            globals()["S"] = _new_session()
            continue
        if R.looks_like_text_page(body):
            # 源侧文本页：**只要拿到就记住**，但代码放最后（万一后续某轮真给 PDF，优先用 PDF）
            text_page, text_kind = body, "text"
            break
        if R.looks_like_docx(body):
            # 源侧 DOCX（2026-10-19 实测又一形态：150,503 B，起手 PK\x03\x04）——
            # 真能抽到正文才认；抽不出 ⇒ 继续按失败处理（不静默产出空正文）。
            try:
                R.docx_to_text(body)
                text_page, text_kind = body, "docx"
                break
            except Exception as e:                                # noqa: BLE001
                last = RuntimeError("docx 解析失败：%s: %s" % (type(e).__name__, e))
                continue
        last = RuntimeError("非 PDF 响应（%d bytes，非挑战页%s）：首 16 字节 %s"
                            % (len(body), _body_hint(body), body[:16].hex()))
        time.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    if text_page is not None:
        raise (DocxPage(text_page) if text_kind == "docx" else TextPage(text_page))
    raise RuntimeError("PDF 取数失败：%s" % last)


def md_candidates(con, day: str, scope: str, force: bool, limit: int = 0) -> list:
    """当日待做 md 的行（按库内真实状态判定，不信任内存计数）。"""
    where = "pub_date = ?"
    if scope == "个股":
        where += " AND category = '个股研报'"
    rows = con.execute("""SELECT rep_id, title, category, org_sname, ts_code, stock_code, stock_name,
                                 rating_name, rating_dir, aim_price_t, eps_this_year, eps_next_year,
                                 eps_next2_year, industry_name, indv_indu_name,
                                 CAST(pub_date AS VARCHAR) AS pub_date
                          FROM rep_master WHERE %s ORDER BY category, org_sname, rep_id""" % where,
                       [day]).fetchdf().to_dict("records")
    rows = [R.clean_row(r) for r in rows]
    done = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT rep_id, status, md_chars FROM rep_md_index WHERE pub_date = ?", [day]).fetchall()}
    out = []
    for r in rows:
        rid = r["rep_id"]
        st = done.get(rid)
        if not force and st and st[0] in ("ok", "empty", "gone"):
            continue
        out.append(r)
    return out[:limit] if limit else out


#: `rep_md_index.engine` 的取值口径（**唯一来源**；`refresh_ledger_md` 回填 pdf_* 与自检都读它）：
#:   ENGINE_PDF_OK         = 真 PDF 拿到**且抽出了正文**（ok / empty 行）
#:   ENGINE_PDF_PARSE_FAIL = **PDF 拿到了**、但抽文抛异常（fail 行；抓取成功 ⇒ 计入 pdf_ok）
#:   'text-page' / 'docx'  = 源侧没给 PDF（正文来自文本页 / DOCX）⇒ pdf_ok / pdf_fail 都不计
#:   ''（fail 行）          = **PDF 没取到**（挑战页 / HTTP / 超时）⇒ pdf_fail
#:   'gone' 行             = 源侧没有这篇 ⇒ 两边都不计
ENGINE_PDF_OK = ("pdfium", "pypdf(回落)")
ENGINE_PDF_PARSE_FAIL = "pdf(抽文失败)"
ENGINE_PDF_BYTES = ENGINE_PDF_OK + (ENGINE_PDF_PARSE_FAIL,)


def do_markdown(con, days: list, scope: str, force: bool, limit: int, keep_pdf: bool) -> dict:
    """正文阶段：逐篇 PDF → markdown → rep_md_index + rep_master.md_*。"""
    stat = {"ok": 0, "empty": 0, "fail": 0, "gone": 0, "pdf_ok": 0, "pdf_fail": 0, "fail_ids": []}
    if scope == "none":
        return stat
    for day in days:
        todo = md_candidates(con, day, scope, force, limit)
        for r in todo:
            rid = r["rep_id"]
            keep = (R.PDF_TMP / day / (rid + ".pdf")) if keep_pdf else None
            try:
                body_bytes = fetch_pdf(rid, keep_path=keep)
                stat["pdf_ok"] += 1
            except PdfGone as e:
                _md_index(con, day, rid, None, None, None, "", "gone", str(e))
                stat["gone"] += 1
                continue
            except TextPage as e:
                # 源侧不返 PDF，返**同一篇研报的文本页**（2026-10-19 新增分支）：
                # 这不是失败 —— 正文拿得到，只是形态不同。旧代码把它记 `fail` 并每轮重试
                # ⇒ 一篇正文永久缺 + 整条研报链连续 8 轮 FAIL（见 `研报规则.looks_like_text_page`）。
                try:
                    body = R.normalize_text(R.text_page_to_md(e.content))
                    empty, _bc, _why = R.judge_body(body)     # 门槛唯一来源（研报规则.judge_body）
                    if empty:
                        body = ""
                    _enc = R.decode_text_page(e.content, limit=R.TEXT_PAGE_HEAD)[1]
                    path, nbytes, sha = R.write_md(day, r, body, "text-page", empty=empty)
                    _md_index(con, day, rid, path, nbytes, 1, "text-page",
                              "empty" if empty else "ok",
                              "源侧未给 PDF，用源侧文本页（%s 解码，原样渲染）" % _enc,
                              sha=sha)
                    stat["empty" if empty else "ok"] += 1
                    stat["text_page"] = stat.get("text_page", 0) + 1
                except Exception as e2:                            # noqa: BLE001
                    _md_index(con, day, rid, None, None, None, "text-page", "fail",
                              ("文本页渲染失败：%s: %s" % (type(e2).__name__, e2))[:300])
                    stat["fail"] += 1
                    stat["fail_ids"].append(rid)
                continue
            except DocxPage as e:
                # 源侧 DOCX（2026-10-19 实测又一形态）：同样"正文拿得到、只是不是 PDF"。
                try:
                    body = R.normalize_text(R.docx_to_text(e.content))
                    empty, _bc, _why = R.judge_body(body)     # 门槛唯一来源（研报规则.judge_body）
                    if empty:
                        body = ""
                    path, nbytes, sha = R.write_md(day, r, body, "docx", empty=empty)
                    _md_index(con, day, rid, path, nbytes, 1, "docx",
                              "empty" if empty else "ok", "源侧未给 PDF，用源侧 docx（标准库抽正文）",
                              sha=sha)
                    stat["empty" if empty else "ok"] += 1
                    stat["docx_page"] = stat.get("docx_page", 0) + 1
                except Exception as e2:                            # noqa: BLE001
                    _md_index(con, day, rid, None, None, None, "docx", "fail",
                              ("docx 渲染失败：%s: %s" % (type(e2).__name__, e2))[:300])
                    stat["fail"] += 1
                    stat["fail_ids"].append(rid)
                continue
            except Exception as e:                                # noqa: BLE001
                _md_index(con, day, rid, None, None, None, "", "fail", str(e)[:300])
                stat["pdf_fail"] += 1
                stat["fail"] += 1
                stat["fail_ids"].append(rid)
                continue
            try:
                text, pages, engine = pdf_to_text(body_bytes)
                body = R.normalize_text(text)
                # 门槛唯一来源 = `研报规则.judge_body`（质检 R9b 复核用的是**同一个函数**，
                # 2026-11-07：两处各写一遍 + 口径不等价 ⇒ 扫描件被判"正文被静默丢了"）
                empty, _bc, _why = R.judge_body(body)
                if empty:
                    body = ""
                path, nbytes, sha = R.write_md(day, r, body, engine, empty=empty)
                _md_index(con, day, rid, path, nbytes, pages, engine,
                          "empty" if empty else "ok", "", sha=sha)
                stat["empty" if empty else "ok"] += 1
            except Exception as e:                                # noqa: BLE001
                # PDF **字节拿到了**、只是抽文失败 ⇒ engine 记 `ENGINE_PDF_PARSE_FAIL`
                # （pdf_ok 口径内：抓取是成功的；不记 '' —— 空 engine 在账本里表示"PDF 没取到"）
                _md_index(con, day, rid, None, None, None, ENGINE_PDF_PARSE_FAIL, "fail", str(e)[:300])
                stat["fail"] += 1
                stat["fail_ids"].append(rid)
        # 索引**必须按库里真实状态重建**（含本次未做的），否则 --no-md 会把链接刷空
        rebuild_index(con, day)
        _dorph = prune_disk_orphan_md(con, day)
        if _dorph:
            print("[md] 磁盘孤儿 md %d 篇 → 移回收目录（不删）：%s"
                  % (len(_dorph), ",".join(_dorph[:10])))
    return stat


def prune_orphan_md(con, day: str) -> list:
    """删掉当日 `rep_md_index` 里**主表已不存在**的行，返回被删的 rep_id 列表。

    🔴 2026-10-22 修（实测，不是假想）：10-21 那天源侧**两次枚举之间撤掉了 1 篇**
    （当晚账本 `源声明 99 / 实存 99`，而 `rep_md_index` 仍有 100 行）。根因是
    `write_day()` 对 `rep_master` 做「整日 DELETE + INSERT」，而 `rep_md_index`
    **没有任何东西跟着缩表** ⇒ 留下 1 条孤儿（`AP202610211830770016`，status=fail、md_path 空）。
    后果（研报质检实测）：`R1 md_index 无孤儿` 判红、`R2 每篇都有 md 记录` 计数 99/100 对不上 ——
    两条判据都没错，缺的是这条清理。

    语义：`rep_md_index` 是**当日研报正文索引**，主表没有的 rep_id 不该有索引行。
    ⚠️ 只在 `write_day()`（整日重写）之后调用 —— 那是唯一会发生「主表缩表」的地方。
    """
    orphans = [r[0] for r in con.execute("""
        SELECT m.rep_id FROM rep_md_index m
        LEFT JOIN rep_master r ON r.rep_id = m.rep_id
        WHERE m.pub_date = ? AND r.rep_id IS NULL""", [day]).fetchall() if r[0]]
    if orphans:
        con.execute("DELETE FROM rep_md_index WHERE rep_id IN (%s)"
                    % ",".join(["?"] * len(orphans)), orphans)      # 批量删；禁用 executemany（硬约束 5）
    return orphans


def prune_disk_orphan_md(con, day: str) -> list:
    """把当日 md 目录里**磁盘有、`rep_master` 没有**的孤儿 md 移到回收目录（只移不删）+ 落台账。

    2026-12-28（WAIT-20261226-04）：12-15 / 12-22 各出现 1 篇孤儿 md（源侧撤稿/改写后，
    当日 `rep_master` 整日重写把 rep_id 删掉，已写下的 md 留在盘上）。原来的
    `prune_orphan_md` 只清 `rep_md_index` 的行，管不到磁盘文件。回收根 =
    `rep_md\\_trash\\<日>\\`，台账 = `rep_md\\_trash\\ledger.jsonl`（每条 src/dst/bytes/sha256，可手工移回）。
    """
    iso = R.iso_day(day)
    base = R.MD_ROOT / iso[:4] / iso
    if not base.is_dir():
        return []
    alive = {r[0] for r in con.execute(
        "SELECT rep_id FROM rep_master WHERE pub_date = ?", [iso]).fetchall()}
    trash_dir = R.MD_ROOT / "_trash" / iso
    ledger = R.MD_ROOT / "_trash" / "ledger.jsonl"
    moved = []
    for p in sorted(base.glob("*.md")):
        if p.name == "_index.md" or p.stem in alive:
            continue
        trash_dir.mkdir(parents=True, exist_ok=True)
        dst = trash_dir / p.name
        if dst.exists():
            dst = trash_dir / ("%s__%s.md" % (p.stem, datetime.now().strftime("%H%M%S")))
        data = p.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        os.replace(p, dst)
        rec = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "day": iso,
               "rep_id": p.stem, "src": str(p), "dst": str(dst),
               "bytes": len(data), "sha256": sha}
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        moved.append(p.stem)
    return moved


def _md_index(con, day, rid, path, nbytes, pages, engine, status, note="", sha="") -> None:
    # 🔴 2026-10-22：索引行**必须**有对应主表行（孤儿 = 质检 R1/R2 双红，见 prune_orphan_md）。
    # fail-closed：宁可让这一步崩掉（可见），也不要静默写入一条永远不会有人清理的孤儿。
    if not con.execute("SELECT count(*) FROM rep_master WHERE rep_id = ?", [rid]).fetchone()[0]:
        raise RuntimeError("rep_md_index 拒写：%s 在 rep_master 里不存在（索引不得有孤儿）" % rid)
    con.execute("DELETE FROM rep_md_index WHERE rep_id = ?", [rid])
    con.execute("""INSERT INTO rep_md_index
        (rep_id, pub_date, md_path, md_chars, md_pages, engine, status, sha256, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [rid, day, path, nbytes, pages, engine, status, sha, pd.Timestamp.now()])
    con.execute("""UPDATE rep_master SET md_path = ?, md_chars = ?, md_pages = ?, md_status = ?
                   WHERE rep_id = ?""", [path, nbytes, pages, status, rid])


def rebuild_index(con, day: str) -> str:
    """按库内状态重建当日 _index.md。"""
    rows = con.execute("""SELECT rep_id, category, org_sname, ts_code, stock_code, stock_name,
                                 rating_name, title FROM rep_master WHERE pub_date = ?
                          ORDER BY category, org_sname, title""", [day]).fetchdf().to_dict("records")
    st = {r[0]: r[1] for r in con.execute(
        "SELECT rep_id, status FROM rep_md_index WHERE pub_date = ?", [day]).fetchall()}
    return R.build_index(day, rows, st)


def refresh_ledger_md(con, day: str) -> None:
    """把 md 统计 + **PDF 取数计数**回填进账本，并按 md 失败决定该日状态。

    🔴 2026-11-11（DEF-20261111 研报批次）：`pdf_ok/pdf_fail` 以前**永不回填**
    （`write_day` 硬写 0，本函数不 UPDATE）⇒ 排障时账面像是"一个 PDF 都没取到"
    （11-10 实际取到 126 篇，账面 0/0）。现在从 `rep_md_index` 的**逐篇真实结果**统计：

      · `pdf_ok`   = 真 PDF 拿到（engine ∈ `ENGINE_PDF_BYTES`：抽文成功的 ok/empty +
                    **抽文失败但字节拿到了**的 fail）
      · `pdf_fail` = PDF **没取到**的 fail 行（engine 为空：挑战页 / HTTP / 超时）
      · 文本页 / DOCX / gone 两边都不计（源侧没给 PDF，不是取数失败）

    为什么用派生而不是拿本轮 `do_markdown` 的计数器：① 计数器是**全批次**的、拆不到天；
    ② 空跑一轮（0 篇待做）时写 0 会把真实计数**刷掉**。派生是幂等的：重跑不累加、不清零。
    """
    ph = ",".join(["?"] * len(ENGINE_PDF_BYTES))
    c = con.execute("""SELECT
            sum(CASE WHEN status='ok' THEN 1 ELSE 0 END),
            sum(CASE WHEN status='empty' THEN 1 ELSE 0 END),
            sum(CASE WHEN status IN ('fail','gone') THEN 1 ELSE 0 END),
            sum(CASE WHEN engine IN (%s) THEN 1 ELSE 0 END),
            sum(CASE WHEN status='fail' AND coalesce(engine,'')='' THEN 1 ELSE 0 END)
        FROM rep_md_index WHERE pub_date = ?""" % ph,
                 list(ENGINE_PDF_BYTES) + [day]).fetchone()
    md_ok, md_empty, md_fail = int(c[0] or 0), int(c[1] or 0), int(c[2] or 0)
    pdf_ok, pdf_fail = int(c[3] or 0), int(c[4] or 0)
    fails = [r[0] for r in con.execute(
        "SELECT rep_id FROM rep_md_index WHERE pub_date = ? AND status = 'fail'", [day]).fetchall()]
    st = con.execute("SELECT status, declared_hits, stored_rows FROM rep_import_log WHERE pub_date = ? AND source = ?",
                     [day, R.SOURCE]).fetchone()
    status = (st[0] if st else "ok")
    if fails and status == "ok":
        status = "partial"
    con.execute("""UPDATE rep_import_log SET status = ?, md_ok = ?, md_empty = ?, md_fail = ?,
                   pdf_ok = ?, pdf_fail = ?, md_fail_ids = ?, last_run_at = ?
                 WHERE pub_date = ? AND source = ?""",
                [status, md_ok, md_empty, md_fail, pdf_ok, pdf_fail,
                 ",".join(fails[:50]), pd.Timestamp.now(), day, R.SOURCE])


#: `--补漏` 选日判据（**唯一实现**，自检直接跑这段 SQL）。三类盲区都必须选中：
#:   ① 账本非 ok（源侧少条目 / md 失败被 refresh_ledger_md 标 partial）—— 既有口径；
#:   ② **md 阶段被外部杀掉**：`write_day` 已把 status 写 ok、`refresh_ledger_md` 还没跑，
#:      md_ok/md_empty/md_fail 全 0 而 stored_rows=127（2026-11-10 实测 ⇒ 02:31 的 `--补漏`
#:      只处理了 11-11，11-10 永远补不上）⇒ 用「**库内真实 md 行数** < stored_rows」兜住；
#:   ③ md 跑完但有 fail、进程在 `refresh_ledger_md` 之前被杀：status 仍 ok、md 行数已齐
#:      ⇒ 用 EXISTS(status='fail') 兜住（这些行本来就会被 `md_candidates` 重试，这里只是
#:      让这一天进得来）。
#: 分子取 `rep_md_index` 的真实行数、**不取**账本 md_* 计数：被杀时恰恰是账本计数没写。
#: 合法空日（stored_rows=0、无 md 行）不会命中（否则节假日天天重试）。
BACKFILL_SQL = """
SELECT CAST(l.pub_date AS VARCHAR) FROM rep_import_log l
 WHERE l.pub_date >= ?
   AND (coalesce(l.status, '') <> 'ok'
        OR (SELECT count(*) FROM rep_md_index m WHERE m.pub_date = l.pub_date)
           < coalesce(l.stored_rows, 0)
        OR EXISTS (SELECT 1 FROM rep_md_index m
                    WHERE m.pub_date = l.pub_date AND m.status = 'fail'))
 ORDER BY 1
"""


def backfill_days(con, since: str) -> list:
    """`--补漏` 要处理的日子（`since` 起）：非 ok / md 不齐 / 有 fail（判据见 BACKFILL_SQL）。"""
    return [r[0] for r in con.execute(BACKFILL_SQL, [since]).fetchall()]


# ---------------------------------------------------------------- 视图 / 自检
def cmd_status(con, as_json: bool) -> int:
    rows = con.execute("""SELECT CAST(pub_date AS VARCHAR), status, declared_hits, stored_rows, n_q0, n_q1, n_q2,
                                 md_ok, md_empty, md_fail, requests, elapsed_s, CAST(last_run_at AS VARCHAR)
                          FROM rep_import_log ORDER BY pub_date DESC LIMIT 30""").fetchall()
    tot = con.execute("SELECT count(*), count(DISTINCT pub_date) FROM rep_master").fetchone()
    mdm = con.execute("""SELECT count(*), sum(CASE WHEN status='ok' THEN 1 ELSE 0 END),
                                sum(CASE WHEN status='empty' THEN 1 ELSE 0 END),
                                sum(CASE WHEN status='fail' THEN 1 ELSE 0 END)
                         FROM rep_md_index""").fetchone()
    data = {"rows": tot[0], "days": tot[1], "md_total": mdm[0], "md_ok": int(mdm[1] or 0),
            "md_empty": int(mdm[2] or 0), "md_fail": int(mdm[3] or 0),
            "ledger": [dict(zip(("pub_date", "status", "declared", "stored", "n_q0", "n_q1", "n_q2",
                                 "md_ok", "md_empty", "md_fail", "requests", "elapsed_s", "last_run_at"), r))
                       for r in rows]}
    if as_json:
        emit(True, data, "研报日更")
        return 0
    print("研报域状态：%d 篇 / %d 个发布日；markdown ok=%d empty=%d fail=%d"
          % (tot[0], tot[1], data["md_ok"], data["md_empty"], data["md_fail"]))
    print("| 发布日 | 状态 | 源声明 | 实存 | 个股 | 行业 | 策略 | md_ok | md_empty | md_fail | 请求 | 秒 |")
    print("|:--|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|")
    for r in rows:
        print("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % r[:12])
    return 0


def cmd_verify(con, as_json: bool) -> int:
    """账本 vs 实存（不拉数）。FAIL 判据：实存 < 声明、md ok 数与磁盘文件数不符。"""
    bad, notes = [], []
    for day, status, declared, stored in con.execute(
            "SELECT CAST(pub_date AS VARCHAR), status, declared_hits, stored_rows FROM rep_import_log").fetchall():
        real = con.execute("SELECT count(*) FROM rep_master WHERE pub_date = ?", [day]).fetchone()[0]
        if real != stored:
            bad.append("%s: 账本 stored=%s 实存=%s" % (day, stored, real))
        if declared and real < declared:
            bad.append("%s: 源声明 %s > 实存 %s" % (day, declared, real))
    for day, in con.execute("SELECT DISTINCT CAST(pub_date AS VARCHAR) FROM rep_master").fetchall():
        n_db = con.execute("""SELECT count(*) FROM rep_md_index WHERE pub_date = ? AND status = 'ok'""",
                           [day]).fetchone()[0]
        iso = R.iso_day(day)
        base = R.MD_ROOT / iso[:4] / iso
        n_disk = len([p for p in base.glob("*.md") if p.name != "_index.md"]) if base.exists() else 0
        n_ok_disk = 0
        if base.exists():
            for p in base.glob("*.md"):
                if p.name == "_index.md":
                    continue
                if "engine:" in p.read_text(encoding="utf-8", errors="ignore")[:1200]:
                    n_ok_disk += 1
        if n_db != n_ok_disk:
            bad.append("%s: 库内 md ok=%d / 磁盘 %d（含 index 排除后 %d）" % (day, n_db, n_disk, n_ok_disk))
        if not (base / "_index.md").exists():
            bad.append("%s: 缺 _index.md" % day)
    data = {"verdict": "PASS" if not bad else "FAIL", "problems": bad[:40], "n_problems": len(bad)}
    if as_json:
        emit(not bad, data, "研报日更 --verify", "rejected" if bad else None,
             "账本与实存不一致 %d 处" % len(bad) if bad else "")
    else:
        print("研报域对账：%s（%d 处问题）" % (data["verdict"], len(bad)))
        for b in bad[:40]:
            print("  -", b)
    return 0 if not bad else 1


def cmd_self_test() -> int:
    fails = R.self_test()
    if fails:
        print("研报日更 self-test: FAIL")
        for f in fails:
            print("  -", f)
        return 1
    # 本地逻辑冒烟：列序、日期、空表 DataFrame 可构造
    df = master_df([])
    if list(df.columns) != list(R.MASTER_COLS):
        print("研报日更 self-test: FAIL（空表列序）")
        return 1
    row = R.record_to_row({"infoCode": "AP-T", "publishDate": "2026-10-12 00:00:00.000", "title": "t",
                           "stockCode": "600176", "qType": 0, "column": "002004001002",
                           "indvIsNew": "0", "emRatingName": "增持", "lastEmRatingName": ""})
    if row["ts_code"] != "600176.SH" or row["category"] != "个股研报" or row["rating_dir"] != "首次":
        print("研报日更 self-test: FAIL（映射）")
        return 1
    # 本地逻辑冒烟：**孤儿 md 索引**（2026-10-22 实测缺陷的回归；见 prune_orphan_md）
    import duckdb
    con = duckdb.connect()
    try:
        for ddl in R.DDL.values():
            con.execute(ddl)
        con.execute("""INSERT INTO rep_master (rep_id, pub_date, title)
                       VALUES ('A1', DATE '2026-10-21', 't1'), ('A2', DATE '2026-10-21', 't2')""")
        con.execute("""INSERT INTO rep_md_index (rep_id, pub_date, status)
                       VALUES ('A1', DATE '2026-10-21', 'ok'), ('A9', DATE '2026-10-21', 'fail')""")
        got = prune_orphan_md(con, "2026-10-21")
        left = [r[0] for r in con.execute("SELECT rep_id FROM rep_md_index ORDER BY 1").fetchall()]
        if got != ["A9"] or left != ["A1"]:
            print("研报日更 self-test: FAIL（孤儿 md 索引未清理：删=%s 剩=%s）" % (got, left))
            return 1
        try:
            _md_index(con, "2026-10-21", "NOPE", None, None, None, "", "fail")
            print("研报日更 self-test: FAIL（_md_index 未拦住不存在的 rep_id）")
            return 1
        except RuntimeError:
            pass                                   # 期望：fail-closed 拦住
    finally:
        con.close()

    # ── ① `--补漏` 选日 + ③ 账本 pdf_* 回填（2026-11-11；DEF-20261111 研报批次）─────
    # 🔴 能变红的回归：
    #    · 把 `backfill_days` 退回「只看 status <> 'ok'」⇒ B/D 两天不再被选中 ⇒ 本组红
    #      （2026-11-10 就是这样被漏掉的：md 阶段被杀，账本停在 ok）；
    #    · 把 `refresh_ledger_md` 的 UPDATE 去掉 pdf_ok/pdf_fail ⇒ ③ 的 want3 红（改前恒 0/0）。
    con = duckdb.connect()
    try:
        for ddl in R.DDL.values():
            con.execute(ddl)
        # (日期, status, stored_rows, 账本 md_ok, md_empty, md_fail, md 索引行)
        #   A 齐备（ok / 2 篇 / md 2 行）                              ⇒ 不选
        #   B **md 阶段被杀**（ok / 3 篇 / md 1 行、账本计数全 0）      ⇒ 必须选（11-10 实测形态）
        #   C 账本 partial（既有口径）                                 ⇒ 必须选
        #   D md 跑完有 fail、进程在 refresh 前被杀（ok / 2 / 2 行含 1 fail）⇒ 必须选
        #   E 合法空日（ok / 0 篇 / 无 md 行）                          ⇒ 不选（节假日不许天天重试）
        #   F 坏日但在 30 天窗口外                                      ⇒ 不选（窗口外不补）
        #   G ③ 的夹具日（7 篇：4 成功 + 1 empty + 1 PDF 未取到 + 1 PDF 抽文失败）
        led = [
            ("2026-10-01", "ok", 2, 2, 0, 0, [("A1", "ok", "pdfium"), ("A2", "ok", "pdfium")]),
            ("2026-10-02", "ok", 3, 0, 0, 0, [("B1", "ok", "pdfium")]),
            ("2026-10-03", "partial", 2, 1, 0, 1, [("C1", "ok", "pdfium"), ("C2", "fail", "")]),
            ("2026-10-04", "ok", 2, 0, 0, 0, [("D1", "ok", "pdfium"), ("D2", "fail", "")]),
            ("2026-10-05", "ok", 0, 0, 0, 0, []),
            ("2026-08-01", "ok", 2, 0, 0, 0, [("F1", "ok", "pdfium")]),
            ("2026-10-06", "ok", 7, 0, 0, 0, [
                ("G1", "ok", "pdfium"), ("G2", "ok", "pdfium"), ("G3", "empty", "pdfium"),
                ("G4", "ok", "text-page"), ("G5", "ok", "docx"),
                ("G6", "fail", ""), ("G7", "fail", ENGINE_PDF_PARSE_FAIL)]),
        ]
        for day, st, stored, mok, mem, mfa, idx in led:
            con.execute("""INSERT INTO rep_import_log
                (pub_date, source, status, declared_hits, stored_rows, md_ok, md_empty, md_fail,
                 pdf_ok, pdf_fail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)""",
                        [day, R.SOURCE, st, stored, stored, mok, mem, mfa])
            for rid, mdst, eng in idx:
                con.execute("""INSERT INTO rep_md_index (rep_id, pub_date, status, engine)
                               VALUES (?, ?, ?, ?)""", [rid, day, mdst, eng])
        got = backfill_days(con, "2026-09-10")
        want = ["2026-10-02", "2026-10-03", "2026-10-04", "2026-10-06"]
        if got != want:
            print("研报日更 self-test: FAIL（① --补漏 选日：got=%s want=%s）" % (got, want))
            return 1
        old = [r[0] for r in con.execute(
            "SELECT CAST(pub_date AS VARCHAR) FROM rep_import_log WHERE status <> 'ok' "
            "ORDER BY 1").fetchall()]
        if old != ["2026-10-03"]:
            print("研报日更 self-test: FAIL（① 夹具没造出'旧口径只选 C'的形态：old=%s）" % (old,))
            return 1
        # ③ `refresh_ledger_md`：pdf_ok 只认真 PDF（含"字节拿到但抽文失败"），
        #    pdf_fail 只认"PDF 没取到"（engine 空），text-page / docx 两边都不计。
        before = con.execute("SELECT pdf_ok, pdf_fail FROM rep_import_log "
                             "WHERE pub_date = DATE '2026-10-06'").fetchone()
        if before != (0, 0):
            print("研报日更 self-test: FAIL（③ 夹具前置：账本 pdf_* 应尚未回填，得到 %s）" % (before,))
            return 1
        want3 = (4, 1, 4, 1, 2, "partial")
        for round_no in (1, 2):                       # 第 2 遍 = 幂等：不许累加 / 不许清零
            refresh_ledger_md(con, "2026-10-06")
            got3 = con.execute("""SELECT pdf_ok, pdf_fail, md_ok, md_empty, md_fail, status
                                    FROM rep_import_log WHERE pub_date = DATE '2026-10-06'""").fetchone()
            if got3 != want3:
                print("研报日更 self-test: FAIL（③ pdf_* 回填第 %d 遍：got=%s want=%s）"
                      % (round_no, got3, want3))
                return 1
    finally:
        con.close()
    print("研报日更 self-test: PASS")
    return 0


def emit(ok: bool, data, command: str, code: str = None, msg: str = "") -> None:
    """envelope（schema=1）—— stdout 最后一行。"""
    env = {"schema": 1, "ok": bool(ok), "command": command, "data": data}
    if not ok:
        env["error"] = {"code": code or "error", "message": msg}
    print(json.dumps(env))


def days_range(start: str, end: str) -> list:
    d0 = datetime.strptime(start, "%Y-%m-%d").date()
    d1 = datetime.strptime(end, "%Y-%m-%d").date()
    if d1 < d0:
        raise SystemExit(2)
    out, d = [], d0
    while d <= d1:
        out.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return out


def load_state() -> dict:
    try:
        return json.loads(R.STATE.read_text(encoding="utf-8"))
    except Exception:                                             # noqa: BLE001
        return {}


def save_state(st: dict) -> None:
    R.STATE.parent.mkdir(parents=True, exist_ok=True)
    st["history"] = st.get("history", [])[-60:]
    tmp = Path(str(R.STATE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, R.STATE)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("研报日更")


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--date", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--interval", type=float, default=TH["api"])
    ap.add_argument("--md-scope", default="all")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    # 🔴 中文旗标是**冻结契约**（`CLI词表.LEGACY_CJK`），英文别名是**纯加法**（`CLI词表.ALIASES`：
    #    `--补漏` ⇒ `--backfill`）。本脚本虽然过 `_cli.guard_argv`，但归一只发生在守卫里；
    #    白名单与 argparse 两侧都显式登记别名 ⇒ 帮助可发现（W10）+ 静态参数面一致（F15 口径）。
    ap.add_argument("--补漏", "--backfill", dest="补漏", action="store_true")
    ap.add_argument("--force-md", action="store_true")
    ap.add_argument("--no-md", action="store_true")
    ap.add_argument("--keep-pdf", action="store_true")
    ap.add_argument("--init", action="store_true")
    args, _unknown = ap.parse_known_args()

    if args.self_test:
        return cmd_self_test()
    if args.md_scope not in ("all", "个股", "none"):
        print("bad_args: --md-scope 只能是 all|个股|none", file=sys.stderr)
        return 2
    if args.interval < 0.2:
        print("bad_args: --interval 不得 < 0.2（源限流实测 >5/s 会封 IP）", file=sys.stderr)
        return 2
    TH["api"] = float(args.interval)
    TH["pdf"] = min(float(args.interval), 0.6) if args.interval >= 0.6 else max(0.2, float(args.interval) / 2)

    con = None
    try:
        con = __import__("duckdb").connect()
        con.execute("SET threads=4")
        con.execute("SET memory_limit='4GB'")
        con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
        if args.status or args.verify:
            lake_attach(con, LAKE_KEY, ro=False, create=True)
            ensure_tables(con)
            return cmd_status(con, args.json) if args.status else cmd_verify(con, args.json)
        lake_attach(con, LAKE_KEY, ro=False, create=True)
        ensure_tables(con)
        if args.init and not (args.date or args.start):
            data = {"tables": sorted(DDL.keys())}
            if args.json:
                emit(True, data, "研报日更 --init")
            else:
                print("研报域建库完成：%s" % "、".join(data["tables"]))
            return 0

        today = datetime.now().strftime("%Y-%m-%d")
        if args.date:
            days = [args.date]
        elif args.start:
            days = days_range(args.start, args.end or args.start)
        else:
            days = [today]
        if args.补漏:
            days = sorted(set(days) | set(backfill_days(
                con, (datetime.now().date() - timedelta(days=30)).strftime("%Y-%m-%d"))))
        for d in days:
            try:
                datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                print("bad_args: --date/--start 需要 YYYY-MM-DD，收到 %r" % d, file=sys.stderr)
                return 2

        result = {"days": [], "md": {}, "requests": 0}
        t0 = time.time()
        for d in days:
            ts = time.time()
            got = fetch_day(d)
            if args.dry_run:
                result["days"].append({"date": d, "declared": got["declared"], "dry_run": True,
                                       "per": {str(k): v for k, v in got["per"].items()}})
                continue
            w = write_day(con, d, got["rows"], got, got["requests"], time.time() - ts)
            result["requests"] += got["requests"]
            result["days"].append({"date": d, "declared": w["declared"], "stored": w["stored"],
                                   "status": w["status"], "requests": got["requests"]})
        # 原始层小结（2026-10-13 接入）：失败**不阻断链路**，但必须看得见（不许静默）
        result["raw"] = dict(_RAW_STAT)
        if not args.json:
            print("原始层：落盘 %d 份 / %d 片（内容未变 %d、拒绝覆盖 %d、失败 %d）"
                  % (_RAW_STAT["files"], _RAW_STAT["chunks"], _RAW_STAT["unchanged"],
                     _RAW_STAT["kept"], _RAW_STAT["failed"])
                  + ("；开关关闭（ADATA_RAW_LAYER=0）" if not _raw_on() else ""))
        if not args.dry_run:
            scope = "none" if args.no_md else args.md_scope
            mdstat = do_markdown(con, days, scope, args.force_md, args.limit, args.keep_pdf)
            result["md"] = {k: v for k, v in mdstat.items() if k != "fail_ids"}
            result["md_fail_ids"] = mdstat["fail_ids"][:30]
            for d in days:
                refresh_ledger_md(con, d)
            dup = con.execute("""SELECT count(*) FROM (SELECT rep_id FROM rep_master
                                 GROUP BY rep_id HAVING count(*) > 1)""").fetchone()[0]
            if dup:
                raise RuntimeError("rep_id 全库重复 %d 个（唯一键自检失败）" % dup)
            st = load_state()
            st["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            okdays = [x["date"] for x in result["days"] if x["status"] == "ok"]
            if okdays:
                st["last_success"] = max(okdays)
            st.setdefault("history", []).append(
                {"at": st["last_run"], "days": [x["date"] for x in result["days"]],
                 "md_ok": mdstat["ok"], "md_fail": mdstat["fail"]})
            save_state(st)
            result["elapsed_s"] = round(time.time() - t0, 1)
            bad = [x for x in result["days"] if x["status"] != "ok"] or mdstat["fail"]
            ok = not bad
            if args.json:
                emit(ok, result, "研报日更", None if ok else "partial_fail",
                     "" if ok else "存在 partial/fail：%s" % bad)
            else:
                for x in result["days"]:
                    print("%s：源声明 %s / 实存 %s（%s）" % (x["date"], x["declared"], x["stored"], x["status"]))
                print("markdown：ok=%d empty=%d fail=%d gone=%d；耗时 %.1fs"
                      % (mdstat["ok"], mdstat["empty"], mdstat["fail"], mdstat["gone"], result["elapsed_s"]))
                if mdstat["fail_ids"]:
                    print("抽取失败：%s" % ",".join(mdstat["fail_ids"][:20]))
            notify_backup()
            return 0 if ok else 1
        if args.json:
            emit(True, result, "研报日更 --dry-run")
        else:
            for x in result["days"]:
                print("%s：dry-run 源声明 %s（%s）" % (x["date"], x["declared"], x["per"]))
        return 0
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS + _KNOWN_SWITCHES, __doc__, value_flags=_VALUE_FLAGS,
               command="研报日更", allow_positional=False)
    raise SystemExit(_LOG.run(main))
