# -*- coding: utf-8 -*-
r"""研报域质检（ducklake_rep）—— R1~R10，已挂 门禁.py「研报域质检」。

用法：%PY% scripts\v2\质检\研报质检.py [--json] [--limit N] [--online]
      [--r9-limit N] [--r9-all] [--r9-skip]

## 判据（每条都能红；离线为默认，--online 加源侧对拍，R9b 例外：它默认联网抽样）
- R1 表齐备 + 主键唯一：8 张表在；rep_master.rep_id 全库唯一；rep_md_index.rep_id 唯一
- R2 逐日账本：声明量 vs 实存、状态枚举合法、md 三态之和 == 当日行数、requests>0
- R3 markdown 落地：**全量**核每篇 md 文件在/字节数 == md_chars/front-matter 完整/无 PDF 二进制垃圾；
  _index.md 在且表格行数 == 当日磁盘 md 数（索引被刷空是公告域踩过的坑）
- R4 字段完备性与边界：title/org/pub_date 非空 100%；category ∈ 枚举；ts_code 形态；
  pub_date 不超过明天；md_chars 下限（正文不该是几十字节）
- R5 派生一致性：最近 N 日**重算**（研报汇总.derive/eps_revision）与库内逐值指纹比对
  —— 抓"落地成功但派生是旧的"
- R6 口径自检：研报规则.self_test()（类别映射/代码归一/评级方向/cookie 解析/NaN/markdown 形态/正文门槛）
- R7 注册表三处同构：lakedb.py / main.rs::LAKES / backup.rs::LAKE_DIRS 的 rep 条目（**路径级**）
- R8（--online）抽样对拍：随机取 N 篇重下 PDF → 重抽 → 与存档正文比；不等记 WARN（源可改历史文件）
  相似度 < 0.9 记 FAIL
- **R9 `empty` 的证据门槛**（2026-11-05 建；2026-11-07 修误红）：`empty` 只该表示"真扫描件
  （无文本层）"。R9a（离线、全量）要求 `engine`/`md_pages≥1`/占位正文齐备；
  R9b（**默认联网**、抽样 `--r9-limit`，`--r9-skip` 可关）重取 PDF 后**用两个互不依赖的引擎
  各抽一遍**（pdfium + pypdf），逐条核：**%PDF- 能打开 + 两个引擎都抽不到正文
  （门槛 = `研报规则.judge_body` / `prose_chars`，`BODY_MIN_CHARS=50`，与落地**同一个函数**）
  + 体量 ≥100KB + 页数 ≥1**。缺一 ⇒ FAIL 并点名。
  `0 < 正文量 < 50` 的残留字符（页码 / 图例序号 / Word 模板占位符）**不算正文**，
  但**原文会打进 detail** 供人复核。取不到样本 ⇒ WARN 且明写"未核，不是通过"。
  **它防的是"抽取器坏了被记成 empty"（正文静默丢）**。
- **R10 `empty` 的分线**（2026-11-05，KE-005 审计）：R9 管"每条 empty 配不配叫 empty"，
  R10 管"**一天有几条**"。窗口 = 最近 14 个发布日，两条线各自独立：
  单日 `empty` ≥ **10 篇或占比 ≥10%** ⇒ FAIL；≥ **6 篇或 6%** ⇒ WARN（占比线只在当日 ≥50 篇时生效，
  小样本占比不可判）。**`fail`（我方解析失败、可重试）与 `empty`（源侧图片型、重试无用）在这里彻底分家**
  —— 合成一个"失败篇数"等于每天都在越界（历史峰值 12 篇/日），分线才能既接受少量图片型、
  又抓住"源侧批量转图片型 / 抽取器退化"。

## 跑法
    %PY% scripts\v2\质检\研报质检.py                 # 离线判据 + R9b 抽样真核（6 篇，~6s）
    %PY% scripts\v2\质检\研报质检.py --json
    %PY% scripts\v2\质检\研报质检.py --online --limit 3
    %PY% scripts\v2\质检\研报质检.py --r9-all        # R9b 全量真核（106 篇，~2-3 分钟）
    %PY% scripts\v2\质检\研报质检.py --r9-skip       # 跳过 R9b（会留一条 WARN，别当通过）
    %PY% scripts\v2\质检\研报质检.py --self-test     # 只跑纯函数自检（含 R9 牙口 9 例）

契约：--json → {"verdict":"PASS|WARN|FAIL","checks":[...],"failed":N,"notes":[...]}；FAIL → rc=1。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--json", "--html", "--online", "--limit", "--days", "--self-test", "--no-color",
                "--top", "--r9-limit", "--r9-all", "--r9-skip", "--r10-window")
_KNOWN_SWITCHES = ()
_VALUE_FLAGS = ("--limit", "--days", "--top", "--r9-limit", "--r10-window")

import hashlib                                                  # noqa: E402
import json                                                     # noqa: E402
import os                                                       # noqa: E402
import random                                                   # noqa: E402
import sys as _sys                                              # noqa: E402
import time                                                     # noqa: E402
from datetime import datetime, timedelta                        # noqa: E402
from pathlib import Path                                        # noqa: E402

import pandas as pd                                             # noqa: E402

# 🔴 盘符**一个字面量都不许写**（AGENTS 硬约束 3b：路径单一来源 = `路径.py`；
#    门禁「跨盘一致性」D1 就是抓这个）。原先这里（以及 r8_online / R9 里）各抄了一处
#    绝对路径字面量，2026-11-05 R9 那处让 D1 从基线 4 涨到 5 判红。
#    现在全部由 `__file__` 派生（渲染出来仍是绝对路径，值不再写死；D1 计数更紧）。
_V2_DIR = Path(__file__).resolve().parent.parent              # scripts\v2
_LAND_DIR = _V2_DIR / "落地"                                   # scripts\v2\落地
sys.path.insert(0, str(_V2_DIR))
sys.path.insert(0, str(_LAND_DIR))
from lakedb import lake_attach                                   # noqa: E402
from 路径 import ROOT as _ROOT                                   # noqa: E402
import 研报规则 as R                                             # noqa: E402
import 研报汇总 as SUM                                           # noqa: E402

LAKE_KEY = "rep"
TABLES = ("rep_master", "rep_import_log", "rep_md_index", "rep_daily_stats", "rep_stock_daily",
          "rep_org_daily", "rep_eps_revision", "rep_theme_daily")
DERIVED = ("rep_daily_stats", "rep_stock_daily", "rep_org_daily", "rep_eps_revision", "rep_theme_daily")
CATEGORIES = set(R.CATEGORIES) | {"其他"}
STATE_OK = {"ok", "partial", "fail", "empty"}


class Report:
    def __init__(self):
        self.checks = []
        self.notes = []

    def add(self, name, ok, detail="", warn=False, soft=False):
        """`warn=True`：**通过**但值得报出来（WARN 级观察，不拉低 verdict 的 failure）；
        `soft=True`（2026-10-26 新增，DEF-20261023-07）：**没通过**但降级为 WARN —— 只给
        "时点未到/水位未覆盖"这类**非缺陷**情形用；真缺陷一律不加 soft（否则等于放宽判据）。"""
        if ok:
            status = "WARN" if warn else "PASS"
        else:
            status = "WARN" if soft else "FAIL"
        self.checks.append({"check": name, "status": status, "detail": detail})
        return ok

    def note(self, s):
        self.notes.append(s)

    @property
    def failed(self):
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self):
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self):
        return "FAIL" if self.failed else ("WARN" if self.warned else "PASS")


def connect():
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (_ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con, LAKE_KEY, ro=True, use=True)
    return con


def q1(con, sql, args=None):
    return con.execute(sql, args or []).fetchone()


# ---------------------------------------------------------------- 判据
def r1_tables(con, rep):
    have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    miss = [t for t in TABLES if t not in have]
    if not rep.add("R1 表齐备", not miss, "缺 %s" % miss if miss else "8 张表齐备（3 事实 + 5 派生）"):
        return
    n_master, n_uniq = q1(con, "SELECT count(*), count(DISTINCT rep_id) FROM rep_master")
    rep.add("R1 rep_master 主键唯一", n_master == n_uniq, "行 %d / 唯一 rep_id %d" % (n_master, n_uniq))
    n_idx, n_idx_u = q1(con, "SELECT count(*), count(DISTINCT rep_id) FROM rep_md_index")
    rep.add("R1 rep_md_index 主键唯一", n_idx == n_idx_u, "行 %d / 唯一 %d" % (n_idx, n_idx_u))
    orphans = q1(con, """SELECT count(*) FROM rep_md_index i
                         LEFT JOIN rep_master m USING (rep_id) WHERE m.rep_id IS NULL""")[0]
    rep.add("R1 md_index 无孤儿", orphans == 0, "孤儿 %d 条" % orphans)


def r2_ledger(con, rep, days):
    rows = con.execute("""SELECT CAST(pub_date AS VARCHAR), status, declared_hits, stored_rows, requests
                          FROM rep_import_log ORDER BY pub_date""").fetchall()
    if not rows:
        rep.add("R2 账本存在", False, "rep_import_log 为空")
        return
    bad = []
    for d, st, dec, sto, req in rows:
        real = q1(con, "SELECT count(*) FROM rep_master WHERE pub_date = ?", [d])[0]
        if sto != real:
            bad.append("%s 账本 stored=%s 实存=%s" % (d, sto, real))
        if dec and real < dec:
            bad.append("%s 源声明 %s > 实存 %s" % (d, dec, real))
        if st not in STATE_OK:
            bad.append("%s 状态非法 %r" % (d, st))
        if not req:
            bad.append("%s requests=0" % d)
    rep.add("R2 账本 vs 实存", not bad, "；".join(bad[:6]) if bad else "%d 天一致" % len(rows))
    mismatch = con.execute("""SELECT CAST(m.pub_date AS VARCHAR) AS d, count(*) AS n_master,
                                     (SELECT count(*) FROM rep_md_index i WHERE i.pub_date = m.pub_date) AS n_md
                              FROM rep_master m GROUP BY m.pub_date ORDER BY 1""").fetchall()
    bad2 = ["%s 主表 %d / md 索引 %d" % (d, n, k) for d, n, k in mismatch if n != k]
    rep.add("R2 每篇都有 md 记录", not bad2, "；".join(bad2[:6]) if bad2 else "逐日相等")
    if days:
        recent = [r[0] for r in rows][-days:]
        rep.note("R2 核对窗口（最近 %d 个发布日）：%s" % (len(recent), "、".join(recent)))


def r3_markdown(con, rep, limit=0):
    rows = con.execute("""SELECT rep_id, CAST(pub_date AS VARCHAR), md_path, md_chars, md_pages, status
                          FROM rep_md_index ORDER BY pub_date""").fetchall()
    miss, size_bad, fm_bad, junk = [], [], [], []
    checked = 0
    for rid, day, path, nbytes, pages, status in rows:
        if status not in ("ok", "empty"):
            continue
        iso = R.iso_day(day)
        expect = R.MD_ROOT / iso[:4] / iso / (rid + ".md")
        if path and Path(path) != expect:
            size_bad.append("%s 路径不是规范位置（%s）" % (rid, path))
        if not expect.exists():
            miss.append(rid)
            continue
        if limit and checked >= limit:
            continue
        checked += 1
        b = expect.read_bytes()
        if nbytes and len(b) != nbytes:
            size_bad.append("%s 字节 %d != 库内 %d" % (rid, len(b), nbytes))
        head = b[:400].decode("utf-8", "ignore")
        if not head.startswith("---\n") or "rep_id:" not in head:
            fm_bad.append(rid)
        if b"%PDF-" in b[:2000] or b"\x00" in b[:4000]:
            junk.append(rid)
    rep.add("R3 md 文件存在", not miss, "缺 %d 篇：%s" % (len(miss), miss[:6]) if miss else "%d 篇全在" % len(rows))
    rep.add("R3 字节数/路径一致", not size_bad, "；".join(size_bad[:6]) if size_bad else "抽样 %d 篇一致" % checked)
    rep.add("R3 front-matter 完整", not fm_bad, "坏 %d 篇：%s" % (len(fm_bad), fm_bad[:6]) if fm_bad else "抽样 %d 篇正常" % checked)
    rep.add("R3 无 PDF 二进制垃圾", not junk, "可疑 %d 篇：%s" % (len(junk), junk[:6]) if junk else "抽样 %d 篇干净" % checked)
    # 索引：表格行数 == 当日磁盘 md 数（公告域曾整片刷空）
    bad_idx = []
    for day, n in con.execute("""SELECT CAST(pub_date AS VARCHAR), count(*) FROM rep_master
                                 GROUP BY 1 ORDER BY 1""").fetchall():
        iso = R.iso_day(day)
        base = R.MD_ROOT / iso[:4] / iso
        ip = base / "_index.md"
        if not ip.exists():
            bad_idx.append("%s 缺 _index.md" % day)
            continue
        txt = ip.read_text(encoding="utf-8", errors="ignore")
        n_link = sum(1 for ln in txt.splitlines() if ln.startswith("| ") and ".md)" in ln)
        n_disk = len([p for p in base.glob("*.md") if p.name != "_index.md"])
        if n_link != n_disk:
            bad_idx.append("%s 索引链接 %d != 磁盘 md %d" % (day, n_link, n_disk))
        if "研报索引（%d 篇）" % n not in txt:
            bad_idx.append("%s 索引标题篇数与库内 %d 不符" % (day, n))
    rep.add("R3 日索引自洽", not bad_idx, "；".join(bad_idx[:6]) if bad_idx else "逐日一致")


#: R4 `org_sname` 判据（2026-10-14）：**只抓"源侧有值却空"= 映射漏**。
#: 源侧 JSON 的 `orgSName` 本身为空（实测 2 条 `orgType='white'` 的非券商机构）不算缺陷
#: —— 此前只数总和 ⇒ 源侧缺字段也判 FAIL（长期假红会训练人忽略告警）。
#: 抽成常量是为了让 `--self-test` 用**同一段 SQL** 自证牙口（避免判据与自检各写一份而漂移）。
ORG_SNAME_MISS_SQL = ("coalesce(org_sname,'') = '' "
                      "AND coalesce(json_extract_string(raw_json, '$.orgSName'), '') <> ''")


def r4_fields(con, rep):
    n = q1(con, "SELECT count(*) FROM rep_master")[0]
    if not n:
        rep.add("R4 字段完备", False, "rep_master 为空")
        return
    for col, is_date in (("rep_id", False), ("pub_date", True), ("title", False), ("org_sname", False)):
        cond = "%s IS NULL" % col if is_date else ("%s IS NULL OR %s = ''" % (col, col))
        if col == "org_sname":
            k = q1(con, "SELECT count(*) FROM rep_master WHERE " + ORG_SNAME_MISS_SQL)[0]
            n_src = q1(con, "SELECT count(*) FROM rep_master WHERE coalesce(org_sname,'') = '' "
                            "AND coalesce(json_extract_string(raw_json, '$.orgSName'), '') = ''")[0]
            rep.add("R4 org_sname 非空（映射漏 %d）" % k, k == 0,
                    "空 %d/%d，其中源侧本就空 %d" % (k + n_src, n, n_src))
            continue
        k = q1(con, "SELECT count(*) FROM rep_master WHERE " + cond)[0]
        rep.add("R4 %s 非空" % col, k == 0, "空 %d/%d" % (k, n))
    bad_cat = q1(con, """SELECT count(*) FROM rep_master
                         WHERE category IS NULL OR category NOT IN (%s)""" %
                 ",".join("'" + c + "'" for c in sorted(CATEGORIES)))[0]
    rep.add("R4 category 枚举合法", bad_cat == 0, "非法 %d 条" % bad_cat)
    bad_ts = q1(con, """SELECT count(*) FROM rep_master
                        WHERE ts_code <> '' AND NOT regexp_matches(ts_code, '^[0-9]{6}\\.(SH|SZ|BJ)$')""")[0]
    rep.add("R4 ts_code 形态", bad_ts == 0, "异常 %d 条" % bad_ts)
    future = q1(con, "SELECT count(*) FROM rep_master WHERE pub_date > CURRENT_DATE + 1")[0]
    rep.add("R4 发布日不越界", future == 0, "未来 %d 条" % future)
    short_md = q1(con, """SELECT count(*) FROM rep_md_index WHERE status = 'ok' AND md_chars < 800""")[0]
    rep.add("R4 md 正文下限", short_md == 0, "ok 但 <800 字节 %d 篇" % short_md)
    no_rating_stock = q1(con, """SELECT count(*) FROM rep_master
                                 WHERE category = '个股研报' AND (rating_name IS NULL OR rating_name = '')""")[0]
    total_stock = q1(con, "SELECT count(*) FROM rep_master WHERE category = '个股研报'")[0]
    rep.note("R4 个股研报无评级 %d/%d（源侧常态：未覆盖评级）" % (no_rating_stock, total_stock))


def _is_na(v) -> bool:
    """标量缺失判定（None / NaN / NaT 都要吃；**NatType 不支持 strftime**，实测踩过）。"""
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _fp(df, cols) -> str:
    """逐值指纹（**不依赖 astype(str)**：pandas 可空列/重复列名都曾让 astype 不生效）。"""
    if df is None or df.empty:
        return "empty"
    rows = []
    for tup in df[cols].itertuples(index=False, name=None):
        cells = []
        for v in tup:
            if v is None or _is_na(v):
                cells.append("")
            elif hasattr(v, "strftime"):
                # ⚠️ 日期必须归一：同一列 fresh 是 str('2026-10-12')、库内回来是
                # Timestamp('2026-10-12 00:00:00') ⇒ 不归一就会把"完全一致"判成不一致
                # （R5 首版就是这么误报的）。
                cells.append(v.strftime("%Y-%m-%d"))
            else:
                cells.append(str(v))
        rows.append("|".join(cells))
    rows.sort()
    return hashlib.md5("\n".join(rows).encode("utf-8")).hexdigest()


def r5_verdict(same: bool, is_newest: bool, wm_present: bool, input_changed: bool) -> str:
    """R5 单日三态判定 —— **纯函数**（`--self-test` 直接覆盖，含"三态可分"）。

    存在理由（2026-10-26，DEF-20261023-07）：R5 = "重算 vs 库内比指纹"，但**两种完全不同的
    情形读数一样（都红）**：① 派生逻辑跑错；② 派生时点（22:40 批次）之后又有新研报入库
    （`研报机械` 22:40 派生完，23 点后的入库在次日凌晨才会被派生）⇒ 每天固定一条假红。

    分档：
      · `same` ⇒ **OK**（无论别的条件）；
      · 不一致 + 是**最新一日** + （无侧车水位 / 输入在这之后变过）⇒ **PENDING**
        （"还没到派生时点"，显式打印，不判红 —— 但由独立的 R5b 把它变成可见的 WARN）；
      · 其余 ⇒ **FAIL**（旧日不一致 = 派生确实没跟上；最新日但**输入没变**却对不上 = 派生跑错）。

    ⚠️ 不许把这个函数改成"不一致就 PENDING"：那等于把 R5 关掉（缺陷单明令禁止）。
    """
    if same:
        return "OK"
    if is_newest and (not wm_present or input_changed):
        return "PENDING"
    return "FAIL"


def r5_derived(con, rep, days=5):
    dates = [r[0] for r in con.execute("""SELECT DISTINCT CAST(pub_date AS VARCHAR) FROM rep_master
                                          ORDER BY 1 DESC LIMIT ?""", [days]).fetchall()]
    if not dates:
        rep.add("R5 派生一致性", False, "无数据")
        return
    newest = dates[0]
    try:
        wm = SUM.load_derive_watermark()
    except Exception:                                       # noqa: BLE001
        wm = {}
    bad, pending = [], []
    for day in dates:
        same = True
        df = SUM.load(con, day)
        fresh = SUM.derive(df, day)
        fresh["rep_eps_revision"] = SUM.eps_revision(con, day)
        for table in DERIVED:
            fdf = fresh.get(table)
            cols = [c for c in (fdf.columns if fdf is not None else []) if c in set(R.ddl_columns(table))]
            if not cols:
                continue
            got = con.execute("SELECT " + ", ".join(cols) + " FROM " + table +
                              " WHERE pub_date = ?", [day]).fetchdf()
            if _fp(fdf, cols) != _fp(got, cols):
                same = False
                break
        if same:
            continue
        rec = wm.get(R.iso_day(day)) or {}
        cur = SUM.input_watermark(con, day)
        changed = (not rec) or (rec.get("input_n") != cur["input_n"]) \
            or (rec.get("input_wm") != cur["input_wm"])
        v = r5_verdict(False, R.iso_day(day) == R.iso_day(newest), bool(rec), changed)
        (bad if v == "FAIL" else pending).append("%s %s" % (day, v))
    det = "%d 日 × 5 表一致" % len(dates)
    if pending:
        det = "；".join(pending[:4]) + "（PENDING = 当日派生时点未到：入库发生在派生之后，重算必不同）"
        if not bad:
            rep.note("R5 跳过当日比对（PENDING）：%s —— 由 R5b 单独报派生水位" % "；".join(pending[:4]))
    if bad:
        det = "不一致：%s" % "；".join(bad[:6])
    rep.add("R5 派生 vs 重算（最近 %d 日）" % len(dates), not bad, det)
    # R5b（独立一条，缺陷单要求"不许把当天的可见性藏进 PENDING 里"）：
    #   当日派生水位 = 侧车里记的输入身份 是否等于**当前**输入身份；缺/落后 ⇒ 可见的 WARN
    rec = wm.get(R.iso_day(newest)) or {}
    cur = SUM.input_watermark(con, newest)
    up_to_date = bool(rec) and rec.get("input_n") == cur["input_n"] \
        and rec.get("input_wm") == cur["input_wm"]
    rep.add("R5b 当日派生水位", up_to_date,
            ("派生已覆盖当日全部入库（built_at=%s，%d 篇）" % (rec.get("built_at"), rec.get("input_n"))
             if up_to_date else
             "派生**未**覆盖当日全部入库（侧车 %s / 当前 %d 篇 %s）⇒ 跑 `%%PY%% scripts\\v2\\落地\\研报汇总.py`"
             % ("缺" if not rec else "%s 篇 @%s" % (rec.get("input_n"), rec.get("built_at")),
                cur["input_n"], cur["input_wm"])),
            soft=True)


def r6_rules(rep):
    fails = R.self_test()
    rep.add("R6 口径自检", not fails,
            "；".join(fails[:6]) if fails else "类别/代码/评级/cookie/NaN/渲染/正文门槛全过")


def r7_registry(con, rep):
    """三处注册表同构（**值级**核对；口径 = 门禁「注册表同构」域的正本探针）。

    🔴 2026-11-12（gate-reds-1112）：原实现是本域**私有**的字符串存在性检查
    （`'"rep": Lake("rep"' in py and "ducklake_rep" in py`、`"ducklake_rep/catalog.db" in rs_main`）。
    `1f32fb6` 的 DSN 收敛（`DEF-20261110-68`）把 `main.rs::LakeSpec` 改成只存 `dir`、DSN 由
    `LakeSpec::catalog()` 现拼 ⇒ `ducklake_rep/catalog.db` 这个串**永不存在** ⇒ **R7 恒红**
    （假红），而 `dir` 指错库时它也判不出（`"ducklake_rep"` 在备份表里仍在）。
    现在改为复用 `注册表同构判据.probe_key("rep", _ROOT)` —— 期望值只来自
    `lakedb.py::LAKES` + `路径.py::lake_dir`，副本用同一套解析器读，**零私有字面量**。
    """
    try:
        import 注册表同构判据 as RJ
        probe = RJ.probe_key("rep", _ROOT)
    except Exception as e:                                          # noqa: BLE001
        # 探针自身异常**不降级**（"解析不了 ≠ 干净"）
        rep.add("R7 注册表三处同构", False,
                "探针自身异常（不降级）：%s: %s" % (type(e).__name__, str(e)[:180]))
        return
    probs = list(probe["problems"])
    if not probe["catalog_on_disk"]:
        probs.append("库文件不存在：%s" % (_ROOT / probe["expected_dir"] / "catalog.db"))
    rep.add("R7 注册表三处同构", not probs,
            "；".join(probs)[:300] if probs else
            "lakedb/main.rs/backup.rs **值级**一致 + 目录在（dir=%s）" % probe["expected_dir"])


def r8_online(con, rep, limit=3):
    rows = con.execute("""SELECT rep_id, CAST(pub_date AS VARCHAR), md_path FROM rep_md_index
                          WHERE status = 'ok' ORDER BY random() LIMIT ?""", [limit]).fetchall()
    if not rows:
        rep.add("R8 抽样对拍（--online）", False, "无可抽样条目")
        return
    sys.path.insert(0, str(_LAND_DIR))          # 由 `__file__` 派生（D1：不许写盘符字面量）
    import 研报日更 as LAND
    import difflib
    bad, warn = [], []
    for rid, day, _path in rows:
        try:
            body_bytes = LAND.fetch_pdf(rid)
            text, pages, engine = LAND.pdf_to_text(body_bytes)
            fresh = R.normalize_text(text)
        except Exception as e:                                    # noqa: BLE001
            bad.append("%s 取数失败 %s" % (rid, str(e)[:80]))
            continue
        iso = R.iso_day(day)
        p = R.MD_ROOT / iso[:4] / iso / (rid + ".md")
        if not p.exists():
            bad.append("%s 存档缺失" % rid)
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        old = txt.split("## 正文", 1)[1].strip() if "## 正文" in txt else ""
        if old == fresh:
            continue
        ratio = difflib.SequenceMatcher(None, old[:20000], fresh[:20000]).ratio()
        (bad if ratio < 0.9 else warn).append("%s 相似度 %.4f" % (rid, ratio))
    rep.add("R8 抽样对拍（--online）", not bad,
            "不一致 %s" % "；".join(bad[:5]) if bad else ("%d 篇逐字符相同" % (len(rows) - len(warn))))
    if warn:
        rep.add("R8 源侧文件变动（WARN 级）", True, "；".join(warn[:5]), warn=True)


# ---------------------------------------------------------------- R9 `empty` 的证据门槛
#
# 🔴 2026-11-05（DEF-20261103-08 收尾，判据**变严**）：
#   `研报日更.py` 判 `empty` 只看"抽出的正文 < 50 字" ⇒ **不校验页数/体量** ⇒
#   理论上"抽取器坏了（PDF 明明有文本层却抽不出来）"会被静默记成 `empty`：
#   正文永久缺、`status` 却是"正常的空"、没有任何判据会红。
#   ⇒ 本判据给 `empty` 定一个**证据门槛**，口径与
#     `工作区\研报补漏_20261105\证据\扫描件清单_复核_20261105.md` 一致：
#       ① 响应是 `%PDF-` 且能打开；② 抽出**非空白字符 = 0**；③ 体量 ≥ 100 KB；④ 页数 ≥ 1。
#     缺一 ⇒ **不许记 empty**（应记 `fail`：可见、可重试）。
#   两档：
#     · **离线结构（全量，每次跑）**：`engine` 非空 + `md_pages ≥ 1` + `md_chars > 0`
#       —— 抓"连页数都没记/占位正文都没写"的形态（便宜、无网络）；
#     · **联网真核（抽样 `R9_SAMPLE` 条，默认开）**：重取 PDF 逐条核 ①②③④
#       —— 这才是"抽取器坏了"的唯一直接证据。取不到样本 ⇒ WARN（不是 FAIL：网络/
#       挑战页不是数据缺陷），但**必须报出来**（不许静默当成通过）。
#   ⚠️ 默认开是刻意的：只挂 `--online` 的判据等于"没人跑"（本仓栽过四次的坑）。
#
# 🔴 2026-11-07（R9b 误红 `AP202611051831466516`；归因正本
#    `工作区\数据运维\20261107\研报R9b_归因.md`）——上面 ② 那条「非空白字符 = 0」
#    与**落地口径**（`研报规则.judge_body`：归一后 < 50 字符）**不等价**，同一份 PDF 两处结论相反：
#      · 实测那一篇是 13 页 / 3.02 MB 的**图片型扫描件**（整页栅格图，渲染页 1 见归因证据），
#        pdfium 只抽出 3 个残留文本对象 = 页码 `1` + 序号 `①②③④` + Word 模板占位符
#        `单击此处输入文字。`（**14 个非空白字符**）；按落地口径归一后 18 字符 < 50
#        ⇒ 记 `empty` **是对的**；
#      · 旧 R9b 却因为"14 > 0"判红；而它的度量还把**自己注入的 `\n\n` 连接符**算进"非空白字符"
#        （报告里那句"抽出 38 个非空白字符"实际 = 14 个真字符 + 24 个空白连接符）。
#    ⇒ 判据改成三条，**门槛与落地共用 `研报规则.judge_body` / `研报规则.prose_chars`**：
#      ① **同一口径**：重抽文本过 `judge_body` 仍判"有正文" ⇒ FAIL（原意不变：正文被静默丢）；
#      ② **第二引擎**：pdfium 抽不到时用 pypdf **独立再抽一遍**，正文字符量
#         （`prose_chars`：去空白 + 剔 ID/哈希/编码串）≥ `BODY_MIN_CHARS` ⇒ FAIL ——
#         这一条**旧口径是假绿**（旧代码只看 pdfium：抽 0 字符就放过，pdfium
#         若"能开但抽不出字"没人复核）⇒ **这是变严，不是放宽**；
#         ⚠️ 必须剔 ID 串：`--r9-all` 实测 `AP202608301828730505` 的 pypdf 只抽出
#            一个 64 字符 base64 串（`o5fKC7fPKuy…`），不过滤就会造一条假红；
#      ③ **单个残留文本对象不算正文**：两引擎都抽不到正文（< 门槛）⇒ PASS，但**必须把残留
#         原文打进 detail**（"这不算正文"要能被人工复核），并报出两引擎读数。
#    体量/页数门槛（≥100KB / ≥1 页）原样保留。
R9_MIN_PDF_BYTES = 100_000
R9_SAMPLE = 6


def _fmt_bytes(n: int) -> str:
    """`1,415,753 B` → `1.4 MB`（人读；判据细节要能一眼看出量级）。"""
    n = float(n)
    if n >= 1 << 20:
        return "%.1f MB" % (n / (1 << 20))
    if n >= 1 << 10:
        return "%.0f KB" % (n / (1 << 10))
    return "%d B" % int(n)


def _stray(text: str, *, keep: int = 60) -> str:
    """残留文本样本（连续空白压成单空格）—— 让"这些字符不算正文"**可被人工复核**。"""
    s = " ".join((text or "").split())
    return s[:keep] + ("…" if len(s) > keep else "")


def r9_verdict(is_pdf: bool, pages: int, body_len: int, pdf_bytes: int,
               alt_chars=None) -> tuple:
    """**纯函数**：一条 `empty` 是否"够格"叫 empty（= 真扫描件）→ `(ok, 为什么)`。

    参数：
      · `body_len`  —— 主引擎（pdfium，**与落地同一套**）重抽文本过
        `研报规则.judge_body` 后的字符数；
      · `alt_chars` —— 第二引擎（pypdf）独立重抽文本的**正文字符量**
        （`研报规则.prose_chars`：引擎无关、且剔除 ID/哈希/编码串）；`None` = 未核。
    口径见本节抬头；这是本判据的**牙口**，`--self-test` 直接喂构造数据（不联网）。
    """
    if not is_pdf:
        return False, "不是 %PDF-（或打不开）"
    if int(pages) < 1:
        return False, "页数 %d < 1（连页数都没有 ⇒ 更像抽取失败）" % int(pages)
    if int(body_len) >= R.BODY_MIN_CHARS:
        return False, ("主引擎归一后抽出 %d 字符（≥ 门槛 %d）却记了 empty ⇒ 有正文，"
                       "抽取器/判定不一致（正文被静默丢了）" % (int(body_len), R.BODY_MIN_CHARS))
    if alt_chars is not None and int(alt_chars) >= R.BODY_MIN_CHARS:
        return False, ("主引擎归一后只抽到 %d 字符，但 pypdf **独立**抽出 %d 个正文字符"
                       "（≥ 门槛 %d）⇒ 主引擎漏正文（引擎级抽取缺陷，正文被静默丢了）"
                       % (int(body_len), int(alt_chars), R.BODY_MIN_CHARS))
    if int(pdf_bytes) < R9_MIN_PDF_BYTES:
        return False, ("体量 %d B < %d B ⇒ 更像空壳/截断/抽取失败，不像图片型扫描件"
                       % (int(pdf_bytes), R9_MIN_PDF_BYTES))
    return True, ("扫描件（%d 页 / 主引擎归一后 %d 字符 / 第二引擎正文 %s / %s）"
                  % (int(pages), int(body_len),
                     "未核" if alt_chars is None else "%d 字符" % int(alt_chars),
                     _fmt_bytes(int(pdf_bytes))))



def r9_empty_evidence(con, rep, *, limit=R9_SAMPLE, deep=True):
    """R9：`empty` 行的证据门槛（离线结构全量 + 联网真核抽样）。"""
    n_empty = q1(con, "SELECT count(*) FROM rep_md_index WHERE status = 'empty'")[0]
    if not n_empty:
        rep.add("R9 empty 证据门槛", True, "无 empty 行（无从判起，不是通过 —— 但也没有对象）")
        return
    # ── ① 离线结构（全量）──────────────────────────────────────────────────────
    bad_struct = q1(con, """SELECT count(*) FROM rep_md_index
                            WHERE status = 'empty'
                              AND (engine IS NULL OR engine = ''
                                   OR md_pages IS NULL OR md_pages < 1
                                   OR md_chars IS NULL OR md_chars <= 0)""")[0]
    ex_struct = [r[0] for r in con.execute(
        """SELECT rep_id FROM rep_md_index WHERE status = 'empty'
             AND (engine IS NULL OR engine = ''
                  OR md_pages IS NULL OR md_pages < 1
                  OR md_chars IS NULL OR md_chars <= 0) LIMIT 5""").fetchall()]
    rep.add("R9a empty 结构完备（全量 %d 条）" % n_empty, bad_struct == 0,
            ("%d 条缺 engine/页数/占位正文：%s" % (bad_struct, ex_struct)) if bad_struct
            else "engine/页数/占位正文齐备（%d 条）" % n_empty)
    # ── ② 联网真核（抽样）────────────────────────────────────────────────────────
    if not deep:
        rep.add("R9b empty 真核（已跳过）", True, "本次 --r9-skip ⇒ **未做真核**（别当通过）", warn=True)
        return
    rows = con.execute("""SELECT rep_id, CAST(pub_date AS VARCHAR), md_pages
                          FROM rep_md_index WHERE status = 'empty'
                          ORDER BY pub_date DESC, rep_id LIMIT ?""", [limit]).fetchall()
    sys.path.insert(0, str(_LAND_DIR))          # 由 `__file__` 派生（D1：不许写盘符字面量）
    import 研报日更 as LAND
    bad, unverified, alt_miss, okinfo = [], [], [], []
    for rid, day, pages_db in rows:
        try:
            LAND.throttle(LAND.TH["pdf"])
            body = LAND.fetch_pdf(rid)
        except Exception as e:                                        # noqa: BLE001
            unverified.append("%s(%s) 取不到：%s" % (rid, day, str(e)[:60]))
            continue
        is_pdf = body[:5] == b"%PDF-"
        try:
            text, pages, _engine = LAND.pdf_to_text(body) if is_pdf else ("", 0, "")
        except Exception as e:                                        # noqa: BLE001
            bad.append("%s(%s) pdf_to_text 崩：%s" % (rid, day, str(e)[:60]))
            continue
        _empty, body_len, _why = R.judge_body(text)      # 与落地**同一个函数**（唯一口径）
        alt_chars = None
        if is_pdf:
            try:
                alt_text, _alt_pages = LAND.pdf_to_text_alt(body)
                alt_chars = R.prose_chars(alt_text)       # 引擎无关 + 剔除 ID 串（不许用 strip 长度）
            except Exception as e:                                    # noqa: BLE001
                alt_miss.append("%s(%s) %s" % (rid, day, str(e)[:40]))
        ok, why = r9_verdict(is_pdf, pages, body_len, len(body), alt_chars)
        if not ok:
            bad.append("%s(%s) %s" % (rid, day, why))
        else:
            okinfo.append({"rid": rid, "day": day, "pages": int(pages), "bytes": len(body),
                           "chars": int(body_len), "alt": alt_chars, "stray": _stray(text)})
    if bad:
        detail = "**%d 条不够格叫 empty**：%s" % (len(bad), "；".join(bad[:5]))
    elif okinfo:
        _p = [x["pages"] for x in okinfo]
        _b = [x["bytes"] for x in okinfo]
        _c = [x["chars"] for x in okinfo]
        detail = ("%d 条实测为扫描件（页数 %d~%d / 主引擎归一后 %d~%d 字符 / 体量 %s~%s）"
                  "；两处（落地/质检）同口径 `BODY_MIN_CHARS=%d`"
                  % (len(okinfo), min(_p), max(_p), min(_c), max(_c),
                     _fmt_bytes(min(_b)), _fmt_bytes(max(_b)), R.BODY_MIN_CHARS))
        _st = [x for x in okinfo if x["chars"] > 0 or (x["alt"] or 0) > 0]
        if _st:
            detail += ("；其中 %d 条带**残留文本**（页码/图例/模板占位符，不是正文，可复核）：%s"
                       % (len(_st), "；".join(
                           "%s「%s」（主 %d / 第二引擎 %s）"
                           % (x["rid"], x["stray"], x["chars"],
                              "未核" if x["alt"] is None else "%d" % x["alt"]) for x in _st[:3])))
    else:
        detail = "0 条核成（全部取不到样本）"
    rep.add("R9b empty 真核（抽样 %d/%d）" % (len(rows), n_empty), not bad,
            detail + (("；另 %d 条取不到样本（未核）" % len(unverified)) if unverified else ""))
    if unverified:
        rep.add("R9b empty 未核验（WARN 级）", True,
                "%d 条取不到样本 ⇒ **未核**（不是通过）：%s" % (len(unverified), "；".join(unverified[:4])),
                warn=True)
    if alt_miss:
        # 第二引擎崩了不判红：落地侧用的也是 pdfium ⇒ 两处口径仍然自洽（本判据要抓的是
        # "两处结论打架"与"主引擎漏正文"）。但必须报出来，不许当成"两引擎都抽不到"。
        rep.add("R9b 第二引擎未核（WARN 级）", True,
                "%d 条 pypdf 抽不了 ⇒ 少了第二意见（不计红）：%s"
                % (len(alt_miss), "；".join(alt_miss[:4])), warn=True)


# ---------------------------------------------------------------- R10 `empty` 的分线
#
# 🔴 2026-11-05（KE-005 审计；**只加线，不放宽任何既有判据**）：
#   KE-005（`_state\判据\已知异常.json`，老板 2026-10-23 签字）的口径是「≤2 篇/日」，
#   复查触发是「失败篇数 > 5 篇/日 或连续 3 天 > 2 篇」。审计实测（正本
#   `工作区\研报KE005审计_20261105\报告.md`）发现这个"篇数"三个口径能算出三个结论：
#     · `fail`（我方解析失败 ⇒ 可重试、真缺陷形态）：近 12 个发布日 **恒 0**；
#     · `empty`（源侧**图片型 PDF**，pdfium/pypdf 两个引擎都抽 0 字符 ⇒ 重试无用）：
#       近 14 日 0~5 篇/日（11-04 峰值 5），历史峰值 **12 篇/日（2026-10-11，14.5%）**；
#     · `fail + empty` 合成一个数 ⇒ 天天越界 ⇒ accepted 边界等于**永不成立**。
#   ⇒ 判读力的问题不在"计数"（台账里 `md_ok/md_empty/md_fail` 早就分开了），在"**没有线**"：
#     R9 只核"每一条 empty 配不配叫 empty"，没有任何判据会因"empty 突然变多"而红 ⇒
#     源侧把某家机构整批转成图片型（或抽取器退化被 R9 抽样漏掉）**可以静默发生**。
#   两条线各自独立（`R9_MIN_PDF_BYTES`/`R9_SAMPLE` 那套只管单条证据，本节管每日总量）：
#     · FAIL：单日 empty ≥ 10 篇 或 占比 ≥ 10%（≈ 观测峰值 5 篇的两倍，抓"批量转图片型"）；
#     · WARN：单日 empty ≥ 6 篇 或 占比 ≥ 6%（≈ 观测峰值的 1.2 倍，抓"开始漂"）。
#   占比线只在当日 ≥ `R10_MIN_DENOM` 篇时生效 —— 节假日低量日 3 篇里有 1 篇空就是 33%，
#   那是分母的噪声，不是源侧退化（不加这条会造出假红，假红会训练人忽略告警）。
R10_WINDOW = 14          # 判决窗口（按发布日）
R10_WARN_N, R10_FAIL_N = 6, 10
R10_WARN_PCT, R10_FAIL_PCT = 6.0, 10.0
R10_MIN_DENOM = 50       # 占比线的最小分母（小样本占比不可判）


def r10_verdict(n_empty: int, n_total: int) -> tuple:
    """**纯函数**：一日 `empty` 的分线判定 → `("PASS"|"WARN"|"FAIL", 为什么)`。

    这是本判据的牙口，`--self-test` 直接喂历史/构造读数（不联网、不连库）。
    顺序刻意是 **FAIL 先于 WARN**：两条线任一越线即取更严的那档（不许"篇数没到线就放过占比"）。
    """
    n_empty, n_total = int(n_empty), int(n_total)
    if n_total <= 0:
        return "PASS", "无篇目（无从判起，不是通过 —— 但也没有对象）"
    pct = n_empty / n_total * 100.0
    hit_pct = n_total >= R10_MIN_DENOM
    if n_empty >= R10_FAIL_N or (hit_pct and pct >= R10_FAIL_PCT):
        return "FAIL", ("%d 篇 / %d 篇 = %.1f%% ⇒ 越 FAIL 线（%d 篇 或 %s%%）"
                        % (n_empty, n_total, pct, R10_FAIL_N, R10_FAIL_PCT))
    if n_empty >= R10_WARN_N or (hit_pct and pct >= R10_WARN_PCT):
        return "WARN", ("%d 篇 / %d 篇 = %.1f%% ⇒ 越 WARN 线（%d 篇 或 %s%%）"
                        % (n_empty, n_total, pct, R10_WARN_N, R10_WARN_PCT))
    return "PASS", "%d 篇 / %d 篇 = %.1f%%（线：WARN %d 篇/%s%% · FAIL %d 篇/%s%%%s）" % (
        n_empty, n_total, pct, R10_WARN_N, R10_WARN_PCT, R10_FAIL_N, R10_FAIL_PCT,
        "" if hit_pct else "；占比线未生效（当日 < %d 篇）" % R10_MIN_DENOM)


def r10_empty_line(con, rep, *, window=R10_WINDOW):
    """R10：`empty` 每日总量线（窗口内逐日判，任一日越线即红/警）。"""
    rows = con.execute("""
        SELECT CAST(pub_date AS VARCHAR) AS d,
               count(*) FILTER (WHERE status = 'empty') AS n_empty,
               count(*) AS n_total
        FROM rep_md_index GROUP BY 1 ORDER BY 1 DESC LIMIT ?""", [window]).fetchall()
    if not rows:
        rep.add("R10 empty 分线（无发布日）", True, "窗口内没有发布日 ⇒ 无对象")
        return
    worst_fail, worst_warn, peak = [], [], (0, 0, 0.0, "")
    day_txt = []
    for d, ne, nt in rows:
        ne, nt = int(ne or 0), int(nt or 0)
        verdict, why = r10_verdict(ne, nt)
        pct = (ne / nt * 100.0) if nt else 0.0
        day_txt.append("%s=%d/%d(%.1f%%)" % (d[5:], ne, nt, pct))
        if verdict == "FAIL":
            worst_fail.append("%s %s" % (d, why))
        elif verdict == "WARN":
            worst_warn.append("%s %s" % (d, why))
        if ne > peak[0] or (ne == peak[0] and nt and pct > peak[2]):
            peak = (ne, nt, pct, d)
    # 主要来源（给"该找谁"的线索；不参与判级）
    top = con.execute("""
        SELECT m.org_sname, count(*) AS n, any_value(m.title) AS t
        FROM rep_md_index i JOIN rep_master m USING (rep_id)
        WHERE i.status = 'empty' AND i.pub_date >= (
              SELECT min(pub_date) FROM (SELECT DISTINCT pub_date FROM rep_md_index
                                          ORDER BY pub_date DESC LIMIT ?))
        GROUP BY 1 ORDER BY n DESC LIMIT 3""", [window]).fetchall()
    src = "；".join("%s《%s》%d 篇" % (r[0], str(r[2])[:12], int(r[1])) for r in top) or "无"
    detail = ("近 %d 个发布日：峰值 %d 篇/%d 篇（%.1f%% @%s）｜来源 %s｜近 3 日 %s"
              % (len(rows), peak[0], peak[1], peak[2], peak[3], src,
                 "、".join(reversed(day_txt[:3]))))
    if worst_fail:
        rep.add("R10 empty 分线（篇数/占比）", False,
                "**%d 日越 FAIL 线**：%s｜%s" % (len(worst_fail), "；".join(worst_fail[:3]), detail))
    elif worst_warn:
        rep.add("R10 empty 分线（篇数/占比）", True,
                "**%d 日越 WARN 线**：%s｜%s" % (len(worst_warn), "；".join(worst_warn[:3]), detail),
                warn=True)
    else:
        rep.add("R10 empty 分线（篇数/占比）", True, detail)


def _self_test_r10() -> list:
    """R10 牙口（**纯函数**，不连库不联网）：正例 + **三条能变红的负例**。

    负例化身（变异证据见 `工作区\研报KE005审计_20261105\报告.md`）：
      · 删掉篇数 FAIL 线 ⇒ "10 篇/159" 那条立刻红；
      · 删掉占比 FAIL 线 ⇒ "12 篇/83（14.5%）"在篇数线内时仍必须红；
      · 删掉 `R10_MIN_DENOM` 门槛 ⇒ "1 篇/3（33%）"会假红（本用例守的是**不许造假红**）。
    """
    fails = []
    cases = [
        # (n_empty, n_total) → 期望 verdict, 说明
        ((0, 159), "PASS", "全 ok"),
        ((5, 159), "PASS", "2026-11-04 实测（5 篇 / 3.1%）⇒ 不许红（这是已建立的源侧画像）"),
        ((5, 90), "PASS", "低量日 5/90 = 5.6% ⇒ 两条线都在线下"),
        ((6, 100), "WARN", "恰好 6 篇 / 6.0% —— **边界值踩线即警**（不许四舍五入放过）"),
        ((6, 200), "WARN", "篇数踩 WARN 线"),
        ((2, 30), "PASS", "**小样本占比不作数**（2/30=6.7% 但当日 < 50 篇 ⇒ 不许借占比判警）"),
        ((1, 3), "PASS", "节假日低量日 1/3=33% ⇒ 分母噪声，不许假红"),
        ((10, 159), "FAIL", "篇数踩 FAIL 线"),
        ((12, 83), "FAIL", "2026-10-11 实测峰值（12 篇 / 14.5%）⇒ 两条线都越，必须红"),
        ((0, 0), "PASS", "无篇目 ⇒ 无对象（不是通过，但也不许红）"),
    ]
    for (ne, nt), want, why in cases:
        got, _ = r10_verdict(ne, nt)
        if got != want:
            fails.append("R10 牙口 (%d,%d) → %s（期望 %s，%s）" % (ne, nt, got, want, why))
    return fails


def _self_test_r9() -> list:
    """R9 牙口（**纯函数**，不联网）：正例五条 + 负例四条。

    负例化身（把修复退回去就能看见红）：
      · 把 `r9_verdict` 的「同一口径 ≥ `BODY_MIN_CHARS`」改回旧口径「`body_len > 0`」
        ⇒ 第 ① 例（13 页扫描件 + 14 个残留字符）立刻红 —— 那正是 2026-11-07 的误红；
      · 删掉第二引擎那一条 ⇒ 第 ⑤ 例（pdfium 0 字符 / pypdf 600 字符）假绿；
      · 删掉体量门槛 ⇒ 体量 5KB 那例红；删掉 pages<1 ⇒ 页数 0 那例红。
    """
    fails = []
    cases = [
        # (is_pdf, pages, body_len, pdf_bytes, alt_chars) → 期望 ok, 说明
        ((True, 13, 18, 3_024_657, 14), True,
         "**2026-11-07 实测（本单 AP202611051831466516）**：13 页 / 3.02 MB 扫描件，"
         "残留文本只有页码/序号/模板占位符（14 个非空白字符）⇒ 够格叫 empty"),
        ((True, 1, 0, 1_415_753, 0), True, "真扫描件（1.4MB / 1 页 / 两引擎都 0 字符）⇒ 够格"),
        ((True, 3, 0, 4_110_105, 0), True, "真扫描件（4.1MB / 3 页 / 两引擎都 0 字符）⇒ 够格"),
        ((True, 1, 0, 1_415_753, None), True,
         "第二引擎没抽成（None）⇒ 不假红（落地侧也是 pdfium，两处口径仍自洽；WARN 报出）"),
        ((True, 1, 800, 1_415_753, 800), False,
         "**同一口径抽出 800 字符却记 empty** ⇒ 不许（有正文，正文被静默丢了）"),
        ((True, 3, 0, 4_110_105, 600), False,
         "**pdfium 0 字符但 pypdf 独立抽出 600 个正文字符** ⇒ 不许（旧口径在这形态下**假绿**；"
         "这一条是变严）"),
        ((True, 1, 0, 5_000, 0), False, "体量 5KB ⇒ 不许（空壳/截断，不像扫描件）"),
        ((True, 0, 0, 1_415_753, 0), False, "页数 0 ⇒ 不许（更像抽取失败）"),
        ((False, 1, 0, 1_200_000, 0), False, "不是 %PDF- ⇒ 不许"),
    ]
    for args, want, why in cases:
        got, _ = r9_verdict(*args)
        if got != want:
            fails.append("R9 牙口 %s → %s（期望 %s，%s）" % (args, got, want, why))
    return fails


def cmd_self_test() -> int:
    fails = R.self_test()
    if fails:
        print("研报质检 self-test: FAIL")
        for f in fails:
            print("  -", f)
        return 1
    if set(R.DDL) != set(TABLES):
        print("研报质检 self-test: FAIL（DDL 与质检表清单不一致）")
        return 1
    # 判据牙口自证（2026-10-14）：用**与 r4_fields 同一段 SQL** 打合成表 ——
    # 源侧有值却空 ⇒ 必须命中（映射漏要红）；源侧本就空 ⇒ 不许命中（不许假红）。
    try:
        import duckdb as _dd
        _c = _dd.connect()
        _c.execute("CREATE TABLE t(rep_id VARCHAR, org_sname VARCHAR, raw_json VARCHAR)")
        _c.execute("""INSERT INTO t VALUES
            ('A','','{"orgSName":""}'),
            ('B','','{"orgSName":"券商"}'),
            ('C','券商','{"orgSName":"券商"}')""")
        hit = _c.execute("SELECT count(*) FROM t WHERE " + ORG_SNAME_MISS_SQL).fetchone()[0]
        _c.close()
        if hit != 1:
            print("研报质检 self-test: FAIL（R4 org_sname 判据牙口：期望命中 1，实得 %d）" % hit)
            return 1
    except Exception as e:                                              # noqa: BLE001
        print("研报质检 self-test: FAIL（R4 牙口自检无法执行：%s）" % str(e)[:80])
        return 1
    r5f = _self_test_r5()
    if r5f:
        print("研报质检 self-test: FAIL（R5 三态）")
        for f in r5f:
            print("  -", f)
        return 1
    r9f = _self_test_r9()
    if r9f:
        print("研报质检 self-test: FAIL（R9 empty 牙口）")
        for f in r9f:
            print("  -", f)
        return 1
    r10f = _self_test_r10()
    if r10f:
        print("研报质检 self-test: FAIL（R10 empty 分线牙口）")
        for f in r10f:
            print("  -", f)
        return 1
    print("研报质检 self-test: PASS（口径自检 + 表清单一致 + R4 牙口命中 1/3 + R5 三态 7 例"
          " + R9 empty 牙口 9 例 + R10 empty 分线牙口 10 例）")
    return 0


def _self_test_r5() -> list:
    """R5 三态的**纯函数牙口**（DEF-20261023-07）：必须三态可分，且不许把 FAIL 混进 PENDING。"""
    fails = []
    cases = [
        # (same, is_newest, wm_present, input_changed) → 期望
        ((True, True, False, True), "OK", "一致就是 OK（其它条件无关）"),
        ((True, False, True, False), "OK", "旧日一致 ⇒ OK"),
        ((False, False, True, False), "FAIL", "**旧日**不一致 ⇒ FAIL（不管侧车怎么说）"),
        ((False, False, False, True), "FAIL", "旧日无侧车也不许 PENDING"),
        ((False, True, True, True), "PENDING", "最新日 + 输入在派生之后变过 ⇒ PENDING（假红来源）"),
        ((False, True, False, True), "PENDING", "最新日 + 无侧车水位 ⇒ PENDING（本判据上线前的日）"),
        ((False, True, True, False), "FAIL", "**最新日但输入没变**却对不上 ⇒ FAIL（真跑错，不许放宽）"),
    ]
    for args, want, why in cases:
        got = r5_verdict(*args)
        if got != want:
            fails.append("R5 三态 %s → %s（期望 %s，%s）" % (args, got, want, why))
    return fails

def emit(as_json, rep, t0):
    dt = time.time() - t0
    if as_json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本（此前是本文件私拼的一份）。
        # `elapsed_s` 留在 `data` 里（**位置不变**）、`ensure_ascii=True` 保历史转义形态
        # ⇒ 改动前后 stdout 逐字节一致（有对拍）。
        from _cli import emit_envelope                                # noqa: PLC0415
        emit_envelope("研报质检", rep.failed == 0,
                      data={"verdict": rep.verdict, "checks": rep.checks,
                            "failed": rep.failed, "warned": rep.warned,
                            "notes": rep.notes, "elapsed_s": round(dt, 2)},
                      ensure_ascii=True)
        return
    print("研报域质检（ducklake_rep）")
    for c in rep.checks:
        print("  [%s] %s —— %s" % (c["status"], c["check"], c["detail"]))
    for n in rep.notes:
        print("  注：%s" % n)
    # 🔴 措辞即契约：门禁的"判读"列只看**尾部 12 行**里的 WARN/SKIP 字面量。
    # 结算行若在 0 告警时也写 "WARN 0"，整域会被判成 WARN（首版实测就是假 WARN）；
    # 反之真有告警时必须让"WARN"出现在尾部，才会被标出来 —— 故按状态分三种措辞。
    if rep.failed:
        print("==> 结论：FAIL（FAIL %d / 警告 %d，%.1fs）" % (rep.failed, rep.warned, dt))
    elif rep.warned:
        print("==> 结论：WARN（FAIL 0 / 警告 %d，%.1fs）" % (rep.warned, dt))
    else:
        print("==> 结论：PASS（FAIL 0 / 警告 0，%.1fs）" % dt)


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("研报质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv) -> int:
    import argparse
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--html", default="")
    ap.add_argument("--online", action="store_true")
    ap.add_argument("--limit", type=int, default=3)
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--no-color", action="store_true")
    # R9（2026-11-05）：empty 证据门槛的联网真核抽样控制
    ap.add_argument("--r9-limit", type=int, default=R9_SAMPLE)
    ap.add_argument("--r9-all", action="store_true")
    ap.add_argument("--r9-skip", action="store_true")
    # R10（2026-11-05）：empty 分线的判决窗口（默认 14 个发布日）
    ap.add_argument("--r10-window", type=int, default=R10_WINDOW)
    args, _u = ap.parse_known_args(argv)
    if args.self_test:
        return cmd_self_test()
    if args.limit < 1 or args.days < 1:
        print("bad_args: --limit/--days 需 >= 1", file=sys.stderr)
        return 2
    if args.r9_limit < 0:
        print("bad_args: --r9-limit 需 >= 0", file=sys.stderr)
        return 2
    t0 = time.time()
    rep = Report()
    con = None
    try:
        con = connect()
        r1_tables(con, rep)
        r2_ledger(con, rep, args.days)
        r3_markdown(con, rep)
        r4_fields(con, rep)
        r5_derived(con, rep, args.days)
        r6_rules(rep)
        r7_registry(con, rep)
        # R9（2026-11-05）：empty 的证据门槛（离线全量 + 联网真核抽样）
        _r9_n = q1(con, "SELECT count(*) FROM rep_md_index WHERE status = 'empty'")[0]
        r9_empty_evidence(con, rep,
                          limit=(_r9_n if args.r9_all else args.r9_limit),
                          deep=not args.r9_skip)
        # R10（2026-11-05）：empty 每日总量线（`fail` 与 `empty` 分家的那一半）
        r10_empty_line(con, rep, window=args.r10_window)
        if args.online:
            r8_online(con, rep, args.limit)
        emit(args.json, rep, t0)
        return 0 if rep.failed == 0 else 1
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS + _KNOWN_SWITCHES, __doc__, value_flags=_VALUE_FLAGS,
               command="研报质检", allow_positional=False)
    raise SystemExit(_LOG.run(main, sys.argv[1:]))   # rc 落账（raise SystemExit 绕过 sys.exit 补丁）
