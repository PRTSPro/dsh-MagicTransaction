# -*- coding: utf-8 -*-
r"""研报域质检（ducklake_rep）—— R1~R8，已挂 门禁.py「研报域质检」。

用法：%PY% scripts\v2\质检\研报质检.py [--json] [--limit N] [--online]

## 判据（每条都能红；离线为默认，--online 加源侧对拍）
- R1 表齐备 + 主键唯一：8 张表在；rep_master.rep_id 全库唯一；rep_md_index.rep_id 唯一
- R2 逐日账本：声明量 vs 实存、状态枚举合法、md 三态之和 == 当日行数、requests>0
- R3 markdown 落地：**全量**核每篇 md 文件在/字节数 == md_chars/front-matter 完整/无 PDF 二进制垃圾；
  _index.md 在且表格行数 == 当日磁盘 md 数（索引被刷空是公告域踩过的坑）
- R4 字段完备性与边界：title/org/pub_date 非空 100%；category ∈ 枚举；ts_code 形态；
  pub_date 不超过明天；md_chars 下限（正文不该是几十字节）
- R5 派生一致性：最近 N 日**重算**（研报汇总.derive/eps_revision）与库内逐值指纹比对
  —— 抓"落地成功但派生是旧的"
- R6 口径自检：研报规则.self_test()（类别映射/代码归一/评级方向/cookie 解析/NaN/markdown 形态）
- R7 注册表三处同构：lakedb.py / main.rs::LAKES / backup.rs::LAKE_DIRS 的 rep 条目（**路径级**）
- R8（--online）抽样对拍：随机取 N 篇重下 PDF → 重抽 → 与存档正文比；不等记 WARN（源可改历史文件）
  相似度 < 0.9 记 FAIL

## 跑法
    %PY% scripts\v2\质检\研报质检.py                 # 离线（秒级）
    %PY% scripts\v2\质检\研报质检.py --json
    %PY% scripts\v2\质检\研报质检.py --online --limit 3
    %PY% scripts\v2\质检\研报质检.py --self-test     # 只跑纯函数自检

契约：--json → {"verdict":"PASS|WARN|FAIL","checks":[...],"failed":N,"notes":[...]}；FAIL → rc=1。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--json", "--html", "--online", "--limit", "--days", "--self-test", "--no-color", "--top")
_KNOWN_SWITCHES = ()
_VALUE_FLAGS = ("--limit", "--days", "--top")

import hashlib                                                  # noqa: E402
import json                                                     # noqa: E402
import os                                                       # noqa: E402
import random                                                   # noqa: E402
import sys as _sys                                              # noqa: E402
import time                                                     # noqa: E402
from datetime import datetime, timedelta                        # noqa: E402
from pathlib import Path                                        # noqa: E402

import pandas as pd                                             # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")
from lakedb import lake_attach                                   # noqa: E402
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
    rep.add("R6 口径自检", not fails, "；".join(fails[:6]) if fails else "类别/代码/评级/cookie/NaN/渲染全过")


def r7_registry(con, rep):
    """三处注册表同构（**路径级**核对，漏一处各有静默后果）。"""
    root = Path(r"E:\A-data")
    py = (root / "scripts" / "v2" / "lakedb.py").read_text(encoding="utf-8", errors="ignore")
    rs_main = (root / "scripts" / "md_tools" / "src" / "main.rs").read_text(encoding="utf-8", errors="ignore")
    rs_bak = (root / "scripts" / "md_tools" / "src" / "backup.rs").read_text(encoding="utf-8", errors="ignore")
    checks = [
        ("lakedb.py LAKES 有 rep", '"rep": Lake("rep"' in py and "ducklake_rep" in py),
        ("main.rs LakeSpec 有 rep", 'key: "rep"' in rs_main and "ducklake_rep/catalog.db" in rs_main),
        ("backup.rs LAKE_DIRS 有 rep", '("rep", "ducklake_rep")' in rs_bak),
        ("目录存在", (root / "ducklake_rep" / "catalog.db").exists()),
    ]
    bad = [name for name, ok in checks if not ok]
    rep.add("R7 注册表三处同构", not bad, "缺：%s" % bad if bad else "lakedb/main.rs/backup.rs + 目录 全在")


def r8_online(con, rep, limit=3):
    rows = con.execute("""SELECT rep_id, CAST(pub_date AS VARCHAR), md_path FROM rep_md_index
                          WHERE status = 'ok' ORDER BY random() LIMIT ?""", [limit]).fetchall()
    if not rows:
        rep.add("R8 抽样对拍（--online）", False, "无可抽样条目")
        return
    sys.path.insert(0, r"E:\A-data\scripts\v2\落地")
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
    print("研报质检 self-test: PASS（口径自检 + 表清单一致 + R4 牙口命中 1/3 + R5 三态 7 例）")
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
        print(json.dumps({"schema": 1, "ok": rep.failed == 0, "command": "研报质检",
                          "data": {"verdict": rep.verdict, "checks": rep.checks,
                                   "failed": rep.failed, "warned": rep.warned,
                                   "notes": rep.notes, "elapsed_s": round(dt, 2)}}))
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
    args, _u = ap.parse_known_args(argv)
    if args.self_test:
        return cmd_self_test()
    if args.limit < 1 or args.days < 1:
        print("bad_args: --limit/--days 需 >= 1", file=sys.stderr)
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
