# -*- coding: utf-8 -*-
r"""研报日更（东财研报中心 → ducklake_rep + rep_md\ 正文存档）—— 日更 ⑧e 步。

## 干什么
1. **元数据**：按日全市场枚举当日研报（个股/行业/策略·宏观·晨会），落 `ducklake_rep.rep_master`；
2. **正文存档**：逐篇取 PDF → pypdfium2 抽文本 → markdown 落
   `E:\A-data\rep_md\<YYYY>\<YYYY-MM-DD>\<rep_id>.md` + 当日 `_index.md`（**持久层、AI 可读**）；
3. **账本**：`rep_import_log` 记源声明量 vs 实存、md 成功/无文本层/失败、请求数、耗时（幂等重跑）；
4. **索引**：`rep_md_index` 记每篇 md 的路径/字符数/页数/引擎/状态/指纹；
5. **原始层**（2026-10-13 接入）：`parquet_v2\raw\rep\<pub_date>\rep_<pub_date>_q<Q>.gz` ——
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
    %PY% scripts\v2\落地\研报日更.py --补漏                  # 重跑账本里非 ok 的日子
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
                "--dry-run", "--补漏", "--force-md", "--no-md", "--keep-pdf", "--init",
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
from lakedb import lake_attach, notify_backup                    # noqa: E402
import 研报规则 as R                                             # noqa: E402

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
# 存储：`parquet_v2\raw\rep\<YYYY-MM-DD>\rep_<YYYY-MM-DD>_q<Q>.gz`
#   · **按 qType 分文件**（0 个股 / 1 行业 / 2 策略·宏观·晨会）：三者是**独立的翻页作用域**
#     （各自的 hits/TotalPage），合一份会让"某类翻页失败"污染另两类的完整性判读；
#   · 一天内**同一 qType 的全部页合并成一个 JSON 数组** `[页1,页2,…]`——分页不合并会互相覆盖、
#     **静默丢第一页**（2026-10-13 实测，与加密域同因）；
#   · 日期用 `pub_date`（源按发布日枚举，与 lake 的 `rep_master.pub_date` 同口径）。
#   · **PDF 不进原始层**：`rep_md\` 已是正文持久层，PDF 只是中间物（原始层只存 JSON 响应）。
#   · EdgeOne 挑战页（反爬）也不进：它不是数据（`fetch_pdf` 里那一步只解 cookie）。
RAW_DOMAIN = "rep"
#: 原始层缓冲：ident → [(分片标签, 源原样字节), …]。
#: 🔴 **为什么必须缓冲到"该 qType 翻完"再落**（2026-10-13 实测踩到）：分页响应共用同一个
#: 文件名时**会互相覆盖** —— 后写的把先写的顶掉，**丢的是第一页**；而文件名、sha 校验、索引、
#: 门禁覆盖判据**全都正常** ⇒ **静默丢数据**。
_RAW_BUF: dict[str, list] = {}
_RAW_CTX: dict[str, dict] = {}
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


def _raw_join(parts: list) -> bytes:
    """同 ident 的多个分片 → **一个 JSON 数组**（逐片保留原样字节，可逐片还原）。

    形状 `[<页1 原文>,<页2 原文>,…]`；单分片时不拼（与源逐字节一致）。
    """
    return b"[" + b",".join(parts) + b"]"


def _raw_land(day: str, qtype: int, r, *, tag: str = "",
              url: str = "", params: dict = None) -> None:
    """把**源返回的原样字节**暂存进缓冲（真正的落盘在 `_raw_flush`）。

    ⚠️ 只在**响应成功且可解析（`resp.json()` 已通过）**处调用：非 200 / 非 JSON 的那几次
      重试不是数据（HTML 错误页混进合并数组会让整份 `json.loads` 失败，也违背"原始层 =
      源数据原样"）⇒ 失败页**不落**；重取由 `--补漏` 与凌晨补拉任务负责。
    """
    if not _raw_on():
        return
    ident = _raw_ident(day, qtype)
    try:
        try:
            payload = r.content          # 真·源原样（等价 requests 的 r.content：Content-Encoding 解压后的响应体）
            tag = tag or ("q%d" % qtype)
        except Exception:                # noqa: BLE001 拿不到响应体才退化（并在标签里标 reserialized）
            payload = json.dumps(r.json(), ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            tag = (tag or ("q%d" % qtype)) + "+reserialized"
        _RAW_BUF.setdefault(ident, []).append((tag, payload))
        _RAW_CTX.setdefault(ident, {"date": day, "url": url, "params": dict(params or {})})
    except Exception as e:                                        # noqa: BLE001
        _RAW_STAT["failed"] += 1
        if _RAW_STAT["failed"] <= 3:
            _raw_note("⚠️ 原始层暂存失败（%s: %s）—— 已继续取数" % (type(e).__name__, e))


def _raw_old_chunks(day: str, qtype: int, ident: str) -> int:
    """已落盘那份的**分片数**（读不回/坏文件都当 0：宁可覆盖，也别卡住取数）。"""
    try:
        import 原始层 as _R
        old = _R.read(RAW_DOMAIN, day, ident)
        if not old:
            return 0
        v = json.loads(old)
        return len(v) if isinstance(v, list) else 1
    except Exception:                                             # noqa: BLE001
        return 0


def _raw_flush(day: str, qtype: int) -> dict:
    """把该 (日, qType) 攒下的分片**合并成一份**落盘（同 (域,日,ident) 覆盖 = 幂等）。**绝不抛**。

    🔴 **只增不减**：重跑同一日时若本次拿到的分片比已落盘的少（限流丢页 / 中途失败），
       **拒绝覆盖**并告警 —— 原始层是"当前已知的源原样"，不该被更差的一份替换
       （若放行，一次不完整的重跑会把完整的那份抹掉，而 `.meta`/索引看起来一切正常）。
    """
    ident = _raw_ident(day, qtype)
    parts = _RAW_BUF.pop(ident, [])
    ctx = _RAW_CTX.pop(ident, {})
    if not parts:
        return {"files": 0, "chunks": 0}      # 一片都没攒到（整天失败/页级全跳过）⇒ 不落空文件
    chunks = [p for (_tag, p) in parts]
    tags: dict = {}
    for tg, _p in parts:
        tags[tg] = tags.get(tg, 0) + 1
    layout = " ".join("%s×%d" % (k, v) for k, v in tags.items())
    note = "http-bytes x%dchunks [%s]" % (len(chunks), layout)
    try:
        n_old = _raw_old_chunks(day, qtype, ident)
        if n_old > len(chunks):
            _RAW_STAT["kept"] += 1
            _raw_note("⚠️ 原始层：本次只拿到 %d 片 < 已落盘 %d 片（%s）"
                      "—— **拒绝覆盖**，保留完整的那份（缺页由 --补漏/凌晨补拉重取）"
                      % (len(chunks), n_old, ident))
            return {"files": 0, "chunks": len(chunks), "kept": True}
        import 原始层 as _R
        res = _R.write(RAW_DOMAIN, day, ident,
                       chunks[0] if len(chunks) == 1 else _raw_join(chunks),
                       url=ctx.get("url", ""), params=ctx.get("params"), note=note)
        if res.get("error"):
            raise RuntimeError(res["error"])
        if res.get("skipped"):
            return {"files": 0, "chunks": len(chunks), "skipped": res["skipped"]}
        _RAW_STAT["files"] += 1
        _RAW_STAT["chunks"] += len(chunks)
        if not res.get("new") and not res.get("changed"):
            _RAW_STAT["unchanged"] += 1
        return {"files": 1, "chunks": len(chunks), "new": res.get("new"),
                "changed": res.get("changed")}
    except Exception as e:                                        # noqa: BLE001
        _RAW_STAT["failed"] += 1
        _raw_note("⚠️ 原始层落盘失败（%s: %s）—— 已继续取数（缺口由补拉兜）"
                  % (type(e).__name__, e))
        return {"files": 0, "chunks": len(chunks), "error": str(e)[:200]}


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
                # 落盘在 `fetch_qtype` 的作用域退出时（合并成一个 JSON 数组，见 _RAW_BUF 注释）。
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
        import io

        from pypdf import PdfReader
        rd = PdfReader(io.BytesIO(pdf_bytes))
        parts = [pg.extract_text() or "" for pg in rd.pages]
        return "\n\n".join(parts), len(parts), engine


class PdfGone(RuntimeError):
    """源侧不存在该 PDF（404/410）：记 gone，不重试。"""


def fetch_pdf(rep_id: str, keep_path: Path = None) -> bytes:
    """取 PDF（含 EdgeOne 挑战处理）。返回原始字节。"""
    global _cookies
    url = R.pdf_url(rep_id)
    last = None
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
            got = R.edgeone_cookies(resp.text)
            if got:
                _cookies = got
                continue                       # 带 cookie 重试（不 sleep，直接再取）
        last = RuntimeError("非 PDF 响应（%d bytes，非挑战页）" % len(body))
        time.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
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
            except Exception as e:                                # noqa: BLE001
                _md_index(con, day, rid, None, None, None, "", "fail", str(e)[:300])
                stat["pdf_fail"] += 1
                stat["fail"] += 1
                stat["fail_ids"].append(rid)
                continue
            try:
                text, pages, engine = pdf_to_text(body_bytes)
                body = R.normalize_text(text)
                empty = len(body) < 50
                if empty:
                    body = ""
                path, nbytes, sha = R.write_md(day, r, body, engine, empty=empty)
                _md_index(con, day, rid, path, nbytes, pages, engine,
                          "empty" if empty else "ok", "", sha=sha)
                stat["empty" if empty else "ok"] += 1
            except Exception as e:                                # noqa: BLE001
                _md_index(con, day, rid, None, None, None, "", "fail", str(e)[:300])
                stat["fail"] += 1
                stat["fail_ids"].append(rid)
        # 索引**必须按库里真实状态重建**（含本次未做的），否则 --no-md 会把链接刷空
        rebuild_index(con, day)
    return stat


def _md_index(con, day, rid, path, nbytes, pages, engine, status, note="", sha="") -> None:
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
    """把 md 统计回填进账本，并按 md 失败决定该日状态。"""
    c = con.execute("""SELECT
            sum(CASE WHEN status='ok' THEN 1 ELSE 0 END),
            sum(CASE WHEN status='empty' THEN 1 ELSE 0 END),
            sum(CASE WHEN status IN ('fail','gone') THEN 1 ELSE 0 END)
        FROM rep_md_index WHERE pub_date = ?""", [day]).fetchone()
    md_ok, md_empty, md_fail = int(c[0] or 0), int(c[1] or 0), int(c[2] or 0)
    fails = [r[0] for r in con.execute(
        "SELECT rep_id FROM rep_md_index WHERE pub_date = ? AND status = 'fail'", [day]).fetchall()]
    st = con.execute("SELECT status, declared_hits, stored_rows FROM rep_import_log WHERE pub_date = ? AND source = ?",
                     [day, R.SOURCE]).fetchone()
    status = (st[0] if st else "ok")
    if fails and status == "ok":
        status = "partial"
    con.execute("""UPDATE rep_import_log SET status = ?, md_ok = ?, md_empty = ?, md_fail = ?,
                   md_fail_ids = ?, last_run_at = ? WHERE pub_date = ? AND source = ?""",
                [status, md_ok, md_empty, md_fail, ",".join(fails[:50]), pd.Timestamp.now(), day, R.SOURCE])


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
    ap.add_argument("--补漏", action="store_true")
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
            extra = [r[0] for r in con.execute(
                """SELECT CAST(pub_date AS VARCHAR) FROM rep_import_log
                   WHERE status <> 'ok' AND pub_date >= ? ORDER BY pub_date""",
                [(datetime.now().date() - timedelta(days=30)).strftime("%Y-%m-%d")]).fetchall()]
            days = sorted(set(days) | set(extra))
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
