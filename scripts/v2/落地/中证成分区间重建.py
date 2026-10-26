# -*- coding: utf-8 -*-
"""
中证成分区间重建(调样公告链 → ducklake_pools.index_cons_history)
================================================================
数据源:元数据/中证调样公告/(中证调样公告落地.py 的归档产物,免费源 csindex 官网)。
口径:
  - 事件 = 调样公告的 调入/调出 名单(附件 xlsx/xls/PDF + 正文表格),生效日取公告正文
    (『于X日收市后生效』等),语义:调入自生效日次一自然日起在池,调出至生效日止。
  - 中证800 = 沪深300 ∪ 中证500(官方定义,800 不单独发布定期调样名单)——800 区间 =
    300 链 ∪ 500 链 的区间并集;000906 直接事件(临时调整等)用于交叉核对。
  - 锚点:ducklake_pools 的 csi300_real / csi500_real(2026-07-14 快照,免费源)反向滚动。
  - 可靠起点 floor:逐年对拍 index_weight_monthly oracle(tushare 冻结基线,仅校验用),
    取年命中率 ≥0.995 的最早一年,区间在其之前截断(诚实呈现覆盖边界)。
用法:
    python 中证成分区间重建.py               # 重建+校验+落库
    python 中证成分区间重建.py --no-write    # 只看校验报告,不落库
    python 中证成分区间重建.py --dry-run     # 只出计划(将删除/重建哪些池、多少区间),不写湖/不落原始层/不落报告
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

import json, re, sys, argparse
from pathlib import Path
from datetime import date, timedelta

import pandas as pd
import sys

import duckdb

ROOT = Path(r"E:\A-data")
META = ROOT / "元数据" / "中证调样公告"
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402
from _写后核对 import WriteVerifyError, commit_verified   # noqa: E402  DEF-20261026-32
from _cli import _w as _disp_w          # 显示宽度（东亚宽字符算 2；硬性约定三），与 _cli 同源


def _pad(s: str, width: int, right: bool = False) -> str:
    """按**显示宽度**补位（中文列不能用 len() 对齐 —— 硬性约定三）。"""
    gap = " " * max(0, width - _disp_w(s))
    return gap + s if right else s + gap

# 2026-09-29 DuckLake 化：池库 = ducklake_pools；旧 pools.duckdb 留作回滚
POOL_DIR = LAKES["pools"].catalog.parent
POOL_DB = LAKES["pools"].legacy
# 2026-09-28 起:业务层 = ducklake(ORACLE_DB 常量退役,连接改 ATTACH 模式,见 bare_to_ts_map)

TARGETS = {"000906": "中证800", "000300": "沪深300", "000905": "中证500",
           "000852": "中证1000", "000510": "中证A500"}            # 2026-09-30 池资产化新增
NAME2CODE = {"中证800": "000906", "沪深300": "000300", "中证500": "000905",
             "中证1000": "000852", "中证A500": "000510"}
ANCHOR_POOL = {"000300": "csi300_real", "000905": "csi500_real", "000906": "csi800_real",
               "000852": "csi1000_pit", "000510": "csi_a500_pit"}
HIT_GATE = 0.995

# ---- 落库前断言（fail-closed，2026-09-30 池资产化）----
DEFAULT_INDICES = ("000300", "000905", "000906", "000852", "000510")
EXPECT_SIZE = {"000300": 300, "000905": 500, "000906": 800, "000852": 1000, "000510": 500}
SAMPLE_DATES = ("2022-12-12", "2023-12-11", "2024-01-02", "2025-01-02", "2026-07-14")
SIZE_TOL = 0.005     # 允许 ±0.5%：800 合成链的逐年命中率是 ≥0.996，并非 1.0；实测各链偏差 0
# 无 tushare oracle 的指数（000852 等）：floor 用**事件链起点**而非命中率门
CHAIN_FLOOR_INDICES = ("000852", "000510")     # 无 tushare oracle：000852 中证1000 / 000510 中证A500


def size_audit(iv_df, expect, sample_dates=SAMPLE_DATES, tol=SIZE_TOL):
    """单时点成员数守恒审计 → (全过?, [(日期, 实测, 期望, 偏差, 通过)])。

    语义：每个抽样日"在池成员数"应等于指数固定样本数（中证宽基样本数恒定）。
    这是无 oracle 指数唯一可自动化的时点正确性守门（比逐年命中率弱，但能抓住
    "漏一次调样/附件解析失手"这类整段错位）。
    """
    iv_by: dict = {}
    for r in iv_df.itertuples(index=False):
        iv_by.setdefault(r.code, []).append((r.valid_from, r.valid_to))
    rows, all_ok = [], True
    for ds in sample_dates:
        d = date.fromisoformat(ds)
        n = sum(1 for segs in iv_by.values()
                if any(f <= d and (t is None or d <= t) for f, t in segs))
        good = abs(n - expect) <= max(2, tol * expect)
        all_ok = all_ok and good
        rows.append((ds, n, expect, n - expect, good))
    return all_ok, rows

# ---------------- 生效日 ----------------
DATE_PATS = [
    re.compile(r"于(\d{4})年(\d{1,2})月(\d{1,2})日[^。]{0,40}?(?:收市后|收盘后)?(?:生效|实施)"),
    re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日[^。]{0,30}(?:生效|实施)"),
    re.compile(r"决定于(\d{4})年(\d{1,2})月(\d{1,2})日"),
    re.compile(r"生效日期[:：]?(\d{4})年(\d{1,2})月(\d{1,2})日"),
    re.compile(r"生效日期[:：]?(\d{4})年(\d{1,2})月第一个交易日"),
    re.compile(r"自(\d{4})年(\d{1,2})月(\d{1,2})日起"),
    re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日收市后"),
]


def delist_dates():
    """ts_code → 退市日（'YYYYMMDD'）；来自业务层 stock_universe（只读）。

    2026-10-03 review POOL-01：中证对**换股吸收合并**的样本调整公告写的是
    「自中国重工退市日起…」「自海通证券退市日起…」—— 正文**不含任何日期**，
    `parse_effective` 必然返回 None。实测 3 份公告 20 行事件因此丢失。
    """
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    rows = con.execute(
        "SELECT ts_code, CAST(delist_date AS VARCHAR) FROM bizck.stock_universe "
        "WHERE delist_date IS NOT NULL").fetchall()
    con.close()
    return {r[0]: str(r[1]) for r in rows if r[1] and len(str(r[1])) == 8}


def backfill_eff_from_delist(events, dmap):
    """「自 X 退市日起」的调样事件 → 生效日 = **被吸并方（out 方）的退市日**。

    🔴 2026-10-03 全项目 review POOL-01。原实现（调用侧）只打印一句计数就把
    `eff` 为空的事件**静默剔除**，后果不是"少几行"而是**错误数据**：
      · 被剔除的是「调出 A / 调入 B」成对事件 ⇒ A 没有调出记录 ⇒ `reconstruct` 把它
        落到锚点兜底分支 `(1900-01-01, None)`，即**任意历史时点都在池**，
        而池自己声明的 `pit` 仍是 `true`（前视！）；
      · 实测 `csi800_pit` 出现单时点 **798 只**（官方恒 800）并持续 917 天，
        同链的 `csi800_mainboard` / `b2_lowvol_800` 继承缺员。
    实测（本轮探针）：3 份公告 —— 1006022（601989 中国重工，退市日 20250905）、
    15546（600837 海通证券，20250304）可回填；3006227（中金吸并东兴 601198 / 信达
    601059，2026-09-09 公告时两者 delist_date 仍为 NULL）**回填不出**。

    返回 `(events, 回填行数, 未回填公告列表)`。未回填 = 被吸并方尚未退市
    （语义上是"未来才生效"，本次重建**不落库**并显式告警；退市日确定后重跑即自愈）。
    """
    miss = events.eff.isna()
    if not miss.any():
        return events, 0, []
    filled, unresolved = 0, []
    for aid, g in events.loc[miss].groupby("aid"):
        outs = sorted(set(g.loc[g.direction == "out", "ts_code"].tolist()))
        dd = [dmap[c] for c in outs if c in dmap]
        if not dd:
            unresolved.append((str(aid), outs, len(g)))
            continue
        eff = min(dd)                    # 同一公告多个退市方时取最早（通常只有一个）
        events.loc[g.index, "eff"] = pd.to_datetime(eff, format="%Y%m%d").date()
        filled += len(g)
    return events, filled, unresolved


def parse_effective(text):
    """先剥 HTML 实体与标签再压空白(&nbsp;/<font> 会把日期数字切碎)。"""
    import html as _html
    t = _html.unescape(text)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"[\s\u3000]+", "", t)
    for pat in DATE_PATS:
        m = pat.search(t)
        if not m:
            continue
        y, mo, *rest = m.groups()
        d = (date(int(y), int(mo), 1) if not rest or not rest[0]
             else date(int(y), int(mo), int(rest[0])))
        return d
    return None


def _clean_code(v):
    s = re.sub(r"\.0$", "", str(v).strip())
    return s.zfill(6) if s.isdigit() and len(s) <= 6 else None


# ---------------- 附件解析(xlsx/xls) ----------------
def parse_attachment(path):
    xl = pd.ExcelFile(path)
    res = {}

    def _col(df, kw):
        for c in df.columns:
            if kw in str(c).replace("\n", ""):
                return c
        return None

    for sheet, direction in (("调入", "in"), ("调出", "out"), ("Addition", "in"), ("Deletion", "out")):
        if sheet in xl.sheet_names:
            df = xl.parse(sheet, header=0)
            df.columns = [str(c).replace("\n", "") for c in df.columns]
            ci, cc = _col(df, "指数代码"), _col(df, "证券代码")
            if ci is None or cc is None:
                continue
            idx = df[ci].astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(6)
            for tgt in TARGETS:
                codes = set(df.loc[idx == tgt, cc].astype(str)
                            .str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(6))
                if codes:
                    res.setdefault(tgt, {})[direction] = codes

    if not res:                                   # 单表宽格式(临时调整)
        df = xl.parse(xl.sheet_names[0], header=None)
        if len(df) >= 3 and "调出" in set(df.iloc[0].astype(str)):
            row0 = df.iloc[0].ffill().astype(str)
            row1 = df.iloc[1].astype(str)
            cols = {"out": [], "in": []}
            cur = None
            for j in range(df.shape[1]):
                g = row0.iloc[j]
                if g in ("调出", "调入"):
                    cur = "out" if g == "调出" else "in"
                if cur and "证券代码" in row1.iloc[j]:
                    cols[cur].append(j)
            for direction, js in cols.items():
                for tgt in TARGETS:
                    codes = set()
                    for _, r in df.iloc[2:].iterrows():
                        if _clean_code(r.iloc[0]) != tgt:
                            continue
                        for j in js:
                            v = _clean_code(r.iloc[j])
                            if v and len(v) == 6:
                                codes.add(v)
                    if codes:
                        res.setdefault(tgt, {})[direction] = codes
    return res


# ---------------- PDF 附件 ----------------
SEC_PAT = re.compile(r"(沪深300|中证800|中证500|中证1000|中证100|中证A500|中证A100|中证A50)"
                     r"[^:\n]{0,12}?名单")
CODE_PAT = re.compile(r"(?<!\d)(\d{6})(?!\d)")


def parse_pdf(path):
    import pypdf
    pdf = pypdf.PdfReader(str(path))
    text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    t = re.sub(r"[\s\u3000]+", "", text)
    res = {}
    heads = [(m.start(), m.group(1)) for m in SEC_PAT.finditer(t)]
    for k, (pos, name) in enumerate(heads):
        code = NAME2CODE.get(name)
        if not code:
            continue
        seg = t[pos: heads[k + 1][0] if k + 1 < len(heads) else len(t)]
        mo = re.search(r"调出名单调入名单", seg)
        if not mo:
            continue
        codes = CODE_PAT.findall(seg[mo.end():])
        out, inn = set(), set()
        for i in range(0, len(codes) - 1, 2):
            out.add(codes[i]); inn.add(codes[i + 1])
        if out or inn:
            res[code] = {"out": out, "in": inn}
    return res


# ---------------- 正文表格 ----------------
def parse_body(html_text):
    import html as _html
    text = _html.unescape(html_text)
    text = re.sub(r"<[^>]+>", "|", text)
    text = re.sub(r"\|+", "|", text)
    res = {}
    for m in re.finditer(r"(中证800|沪深300|中证500|中证1000)[^|]{0,20}?名单", text):
        code = NAME2CODE[m.group(1)]
        seg = text[m.start(): m.start() + 15000]
        got = {}
        for direction, key in (("out", "调出名单"), ("in", "调入名单")):
            mm = re.search(key, seg)
            if not mm:
                continue
            nxt = re.search(r"(调出名单|调入名单|备选名单)", seg[mm.end():])
            block = seg[mm.end(): mm.end() + (nxt.start() if nxt else 8000)]
            codes = set(re.findall(r"\|(\d{6})\|", block))
            if codes:
                got[direction] = codes
        if got:
            res[code] = got
    return res


# ---------------- 事件收集 ----------------
def collect_events():
    rows = []
    for f in sorted((META / "详情").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        aid, pub = str(d["id"]), d.get("publishDate")
        eff = parse_effective((d.get("title") or "") + " " + (d.get("content") or ""))
        got, src = {}, None
        for a in (META / "附件").glob(f"{aid}__*"):
            try:
                if a.suffix.lower() in (".xlsx", ".xls"):
                    g = parse_attachment(a)
                elif a.suffix.lower() == ".pdf":
                    g = parse_pdf(a)
                else:
                    continue
            except Exception as e:
                print(f"⚠ 附件解析失败 {a.name}: {e}")
                continue
            if g:
                got, src = g, a.suffix.lstrip(".").lower()
        for tgt in TARGETS:
            if tgt not in got:
                b = parse_body(d.get("content") or "")
                if b.get(tgt):
                    got[tgt] = b[tgt]
                    src = src or "body"
        for tgt, dirs in got.items():
            for direction, codes in dirs.items():
                for c in codes:
                    rows.append((tgt, aid, pub, src or "body", direction, c, eff))
    df = pd.DataFrame(rows, columns=["index_code", "aid", "publish", "source",
                                     "direction", "code", "eff"])
    if len(df):
        df = df.drop_duplicates(["index_code", "aid", "direction", "code"])
        dup = df.groupby(["index_code", "eff", "code"])["direction"].nunique()
        bad = dup[dup > 1].index.tolist()
        if bad:
            print(f"⚠ 同日同票双向事件 {len(bad)} 例,剔除:", bad[:5])
            key = df.set_index(["index_code", "eff", "code"]).index
            df = df[~key.isin(pd.MultiIndex.from_tuples(
                [(i, e, c) for i, e, c in bad]))]
    return df


# ---------------- 区间重建 ----------------
def bare_to_ts_map():
    # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    try:
        rows = con.execute("SELECT ts_code FROM bizck.stock_universe").fetchall()
    finally:
        con.close()
    return {ts.split(".")[0]: ts for (ts,) in rows}


def infer_ts(bare, mapping):
    if bare in mapping:
        return mapping[bare]
    if bare.startswith(("60", "68", "90")):
        suf = "SH"
    elif bare.startswith(("00", "30")):
        suf = "SZ"
    else:
        suf = "BJ"
    return f"{bare}.{suf}"


def _raw_land_cons(index_code: str, content: bytes, day: str | None = None) -> None:
    """把 csindex 官方锚点 `cons.xls` 的**原样字节**落进原始层（域 `pool`）。

    🔴 为什么必须（2026-10-18，`原始层接入` 第 1 优先级）：`index_cons_history` 是 pools 里
       **7 个 csi 池**的规则 SQL 依赖（csi300/500/800/1000/a500_pit + csi800_mainboard + b2_lowvol_800），
       而它的上游就是这个锚点文件 + 调样公告。锚点此前只存 `元数据/中证调样公告/锚点/`
       （**git 跟踪，但不在原始层**）⇒ 严格按 AGENTS 3b，「业务层可从原始层+事实层重建」
       对 csi 池**不成立**：换机器/从快照恢复时 `元数据/` 靠 git 回来，**原始层仍是空的**。
    fail-open：写失败只告警、不拖垮重建（缺口由门禁「原始层质检」RW-2 字节校验兜）。
    """
    try:
        from 原始层 import write as _rw
        _rw("pool", day or date.today().strftime("%Y-%m-%d"), f"{index_code}cons.xls", content,
            url="csindex:autofile/cons.xls",
            note="csindex 官方锚点（当前样本名单，免费 xls）")
    except Exception as e:                                   # noqa: BLE001
        print(f"  ⚠️ 原始层写失败 {index_code}cons.xls：{type(e).__name__}: {e}（已继续）")


def load_anchor_official(index_code, allow_write=True):
    """官方锚点:csindex autofile cons.xls(当前样本名单,免费)。
    缓存于 元数据/中证调样公告/锚点/<code>cons.xls,不存在则下载。返回 (codes, anchor_date)。

    `allow_write=False`（`--dry-run`）：**不下载、不落原始层、不建目录** —— 锚点缺失就
    当场停（`SystemExit` 带原因），绝不为了"跑通计划"往磁盘写东西。
    """
    import requests
    p = META / "锚点" / f"{index_code}cons.xls"
    if not p.exists():
        if not allow_write:
            raise SystemExit(f"锚点文件缺失且 --dry-run 不许下载：{p}"
                             f"（真跑会下载并落原始层；先跑一次真跑或用 git 恢复锚点）")
        p.parent.mkdir(parents=True, exist_ok=True)
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0",
                          "Referer": "https://www.csindex.com.cn/"})
        u = (f"https://oss-ch.csindex.com.cn/static/html/csindex/public/"
             f"uploads/file/autofile/cons/{index_code}cons.xls")
        r = s.get(u, timeout=60)
        r.raise_for_status()
        p.write_bytes(r.content)
        _raw_land_cons(index_code, r.content)        # 原始层（2026-10-18 接）
        print(f"  下载官方锚点 {index_code}cons.xls: {len(r.content)}B")
    xl = pd.ExcelFile(p)
    df = xl.parse(xl.sheet_names[0], header=0)
    df.columns = [str(c) for c in df.columns]
    col_date = df.columns[0]                                   # 日期Date
    col_code = next(c for c in df.columns if "成份券代码" in c or "券代码" in c)
    d = str(df[col_date].iloc[0])[:8]
    anchor_date = date(int(d[:4]), int(d[4:6]), int(d[6:8]))
    codes = set(df[col_code].astype(str).str.strip()
                .str.replace(r"\.0$", "", regex=True).str.zfill(6))
    return codes, anchor_date


def reconstruct(events_df, index_code, anchor_ts_codes, anchor_date):
    """锚点(2026-07-14)反向滚动 + 锚点后事件正向处理 → [(code, valid_from, valid_to)]。
    - 调入@d → 成员自 d+1 起;调出@d → 成员日至 d;
    - 锚点成员:锚点日后仍是成员,直到锚点后的调出事件;无任何事件的锚点成员
      用 open 区间(1900-01-01 ~ 至今),由 floor 截断兜住覆盖边界;
    - valid_to=None 表示至今。"""
    FLOOR = date(2005, 1, 1)
    anchor_bare = {t.split(".")[0] for t in anchor_ts_codes}
    global ANCHOR_DATE
    ANCHOR_DATE = anchor_date
    ev = {}
    sub = events_df[events_df.index_code == index_code]
    for r in sub.itertuples(index=False):
        ev.setdefault(r.code, []).append((r.eff, r.direction))
    out = []
    for code, lst in ev.items():
        lst = sorted(set(lst), key=lambda x: x[0])
        pre = [(d, dr) for d, dr in lst if d <= ANCHOR_DATE]      # 反向段
        post = [(d, dr) for d, dr in lst if d > ANCHOR_DATE]      # 锚点后正向
        status = code in anchor_bare
        anchor_status = status          # 锚点日状态 —— 2026-10-01 修复：下面的循环会把 status
                                        # 覆盖成**最早段**的状态，而"锚点后是否续存/是否调回"
                                        # 必须按**锚点日**状态判断（原代码三处误用循环后的 status，
                                        # 使"曾调入过"的票顶段被误闭合在锚点日：实测 000906 有
                                        # 373/800 行闭合于 2026-09-24，csi800_pit 今日仅 427 只）。
        segs, cur_start = [], ANCHOR_DATE
        for d, direction in reversed(pre):
            segs.append((d + timedelta(days=1), cur_start, status))
            status = (direction == "out")
            cur_start = d
            if cur_start < FLOOR:
                break
        segs.append((FLOOR, cur_start, status))
        # 锚点后:先算最近的锚点后调出日
        post_out = min((d for d, dr in post if dr == "out"), default=None)
        post_in = min((d for d, dr in post if dr == "in"), default=None)
        if anchor_status:                                          # 锚点日是成员
            # 2026-10-01 修复：锚点后**无调出事件**时顶段必须保持**开放**（valid_to=None=至今）。
            # 原写法 `else ANCHOR_DATE` 把顶段闭合在锚点日 → 全部中证池在锚点日之后断崖
            # （实测 2026-10-01：csi800_pit 800→384、csi1000_pit 1000→352、csi500_pit 500→183，
            #  csi300/a500/csi800_mainboard 同型），且 universe_mode="daily" 物化的
            # bars.in_universe 同步失真 —— 单时点消费静默腰斩、rc=0 无告警。
            top_to = (post_out - timedelta(days=1)) if post_out else None
            for i, (f, t, s) in enumerate(segs):
                if s and f <= ANCHOR_DATE <= t:
                    segs[i] = (f, top_to, True)
                    break
        for f, t, s in segs:
            if s and (t is None or f <= t):                        # t=None = 开区间（至今）
                out.append((code, max(f, FLOOR), t))
        if post_in and not anchor_status:                          # 锚点后才调入
            out.append((code, post_in + timedelta(days=1), None))
        elif post_in and anchor_status and post_out and post_in > post_out:
            out.append((code, post_in + timedelta(days=1), None))  # 调出后又调回
    # 无任何事件的锚点成员:open 区间(floor 截断兜边界)
    for code in anchor_bare - set(ev):
        out.append((code, date(1900, 1, 1), None))
    return pd.DataFrame(out, columns=["code", "valid_from", "valid_to"])


def merge_union(iv_a, iv_b):
    """两个区间集的按票并集(800 = 300 ∪ 500)。None=至今 视为 9999-12-31。"""
    END = date(9999, 12, 31)
    norm = lambda df: pd.DataFrame({
        "code": df.code,
        "valid_from": df.valid_from,
        "valid_to": df.valid_to.map(lambda t: END if t is None or pd.isna(t) else t)})
    comb = pd.concat([norm(iv_a), norm(iv_b)], ignore_index=True)
    res = []
    for code, g in comb.groupby("code"):
        g = g.sort_values("valid_from")
        cf, ct = None, None
        for f, t in zip(g.valid_from, g.valid_to):
            if cf is None:
                cf, ct = f, t
            elif (f - ct) <= timedelta(days=1):
                ct = max(ct, t)
            else:
                res.append((code, cf, ct))
                cf, ct = f, t
        if cf is not None:
            res.append((code, cf, ct))
    out = pd.DataFrame(res, columns=["code", "valid_from", "valid_to"])
    out["valid_to"] = out.valid_to.map(lambda t: None if t == END else t)
    return out


# ---------------- 校验 ----------------
def oracle_sets():
    con = duckdb.connect()
    lake_attach(con, "pools", ro=True, use=True)   # 原代码用无前缀表名

    try:
        rows = con.execute(
            "SELECT CAST(strptime(trade_date, '%Y%m%d') AS DATE), con_code "
            "FROM index_weight_monthly WHERE index_code='000906.SH'").fetchall()
    finally:
        con.close()
    og = {}
    for d, c in rows:
        og.setdefault(d, set()).add(c.split(".")[0])
    return og


def _iv_covers(iv_by_code, code, d):
    for f, t in iv_by_code.get(code, ()):
        if f <= d and (t is None or d <= t):
            return True
    return False


def validate(iv_df, og, label):
    iv_by_code = {}
    for r in iv_df.itertuples(index=False):
        iv_by_code.setdefault(r.code, []).append((r.valid_from, r.valid_to))
    rows = []
    for d in sorted(og):
        recon = {c for c in iv_by_code if _iv_covers(iv_by_code, c, d)}
        inter = len(og[d] & recon)
        rows.append((d, len(og[d]), len(recon), inter / max(len(og[d]), 1)))
    va = pd.DataFrame(rows, columns=["月末", "oracle", "recon", "命中率"])
    va["年"] = va["月末"].astype(str).str.slice(0, 4)
    yearly = va.groupby("年")["命中率"].mean()
    print(f"--- {label} 逐年命中率(vs tushare 月末快照)")
    print(yearly.round(4).to_string())
    return yearly


# ---------------- 主流程 ----------------
ANCHOR_DATE = date(2026, 7, 14)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("中证成分区间重建")


def _plan(want, clipped, floors, floor, audit, bad_idx, anchor_dates, n_events,
          *, db: str = "") -> int:
    """`--dry-run` 计划：**只读**目标 lake，打印"将删除/重建哪些池、多少区间"。

    🔴 不写湖（`ro=True` / `READ_ONLY`）、不落原始层、**不写 `元数据/区间重建报告_*.json`**。
    每池一行：现有行数（= 真跑将被 DELETE 的行数）· 将 INSERT 的段数 · floor · 锚点日 ·
    守恒审计（FAIL 的池真跑 fail-closed 跳过 ⇒ 库内保持原状，这里显式标出"将跳过"）。
    """
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    cur: dict[str, int] = {}
    tbl_ok, src = False, ""
    try:
        if db:
            _p = Path(db)
            if (_p / "catalog.db").exists():
                con.execute("LOAD ducklake")
                con.execute("LOAD sqlite")
                con.execute(f"ATTACH 'ducklake:sqlite:{(_p / 'catalog.db').as_posix()}' AS p "
                            f"(DATA_PATH '{(_p / 'data').as_posix()}', READ_ONLY)")
                con.execute("USE p")
                src = f"{_p}（--db，只读挂载）"
                tbl_ok = "index_cons_history" in {r[0] for r in con.execute("SHOW TABLES").fetchall()}
            else:
                src = f"{_p}（--db 目录里还没有 catalog.db ⇒ 真跑会新建）"
        else:
            lake_attach(con, "pools", ro=True, use=True)
            src = f"{LAKES['pools'].catalog.parent}（在役 pools lake，只读挂载）"
            tbl_ok = "index_cons_history" in {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if tbl_ok:
            cur = {str(c): int(n) for c, n in con.execute(
                "SELECT index_code, count(*) FROM index_cons_history GROUP BY 1").fetchall()}
    finally:
        con.close()

    rows, n_del, n_ins = [], 0, 0
    for idx in want:
        row = {"index": idx, "name": TARGETS.get(idx, "?"),
               "anchor": str(anchor_dates.get(idx, "?")), "floor": str(floors.get(idx, floor)),
               "current": cur.get(idx, 0), "segments": 0, "codes": 0, "skip": ""}
        if idx not in clipped:
            row["skip"] = "未构建该链（不写）"
        elif idx in bad_idx:
            row["skip"] = "守恒审计 FAIL ⇒ fail-closed 跳过（库内保持原状）"
        else:
            iv = clipped[idx]
            row["segments"] = len(iv)
            row["codes"] = int(iv.code.nunique())
            n_del += row["current"]
            n_ins += row["segments"]
        rows.append(row)

    w_idx, w_name, w_anch, w_floor, w_cur, w_seg, w_codes = 7, 9, 12, 12, 11, 13, 8
    print("── 中证成分区间重建 --dry-run 计划（不写湖 / 不写原始层 / 不落报告文件）──")
    print(f"输入：元数据\\中证调样公告\\（事件行 {n_events}）· 目标表 pool.index_cons_history")
    print(f"目标 lake：{src}{'' if tbl_ok else ' · 表不存在（真跑将 CREATE）'}")
    print(_pad("指数", w_idx) + _pad("名称", w_name) + _pad("锚点日", w_anch)
          + _pad("floor(起点)", w_floor) + _pad("现有(将删)", w_cur, right=True)
          + _pad("将建段数", w_seg, right=True) + _pad("标的数", w_codes, right=True) + "  动作")
    for r in rows:
        act = r["skip"] or "DELETE 本池区间 → 按事件链重灌"
        print(_pad(r["index"], w_idx) + _pad(r["name"], w_name) + _pad(r["anchor"], w_anch)
              + _pad(r["floor"], w_floor) + _pad(f"{r['current']:,}", w_cur, right=True)
              + _pad(f"{r['segments']:,}", w_seg, right=True)
              + _pad(f"{r['codes']:,}", w_codes, right=True) + "  " + act)
    other = sorted(set(cur) - set(want))
    print(f"合计：将 DELETE {n_del:,} 行 → INSERT {n_ins:,} 段"
          f"（同一事务；表内其他池 {len(other)} 个不动{('：' + ','.join(other)) if other else ''}）")
    print(f"报告：将写 元数据\\中证调样公告\\区间重建报告_{date.today():%Y%m%d}.json"
          f"（--dry-run 不写）")
    print("⚠️ 段数/行数由「调样公告链 + 官方锚点」确定性推导（同一输入必然同值），"
          "真跑写后可用 --verify 口径复核：本表行数 == 各池段数之和")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="只出计划：打印将删除/重建哪些池、多少区间，不写湖、不落原始层、不落报告文件")
    ap.add_argument("--indices", default=",".join(DEFAULT_INDICES),
                    help="逗号分隔的指数代码（缺省全部；如 --indices 000852）")
    ap.add_argument("--db", default="",
                    help="池库目录（缺省 = 在役 ducklake_pools）。给重建验证用（J3："
                         "`业务层重建.py --domain pools` 会把它输出到临时 lake 再对拍）")
    args = ap.parse_args()
    DRY = bool(args.dry_run)                 # `--dry-run` ⊂ `--no-write`：计算照旧，只不落盘
    want = tuple(x.strip() for x in args.indices.split(",") if x.strip())
    print(f"待重建指数: {want}")

    events = collect_events()
    print(f"事件行: {len(events)}"
          f"({events.index_code.value_counts().to_dict() if len(events) else '无'})")
    if not len(events):
        return
    mapping = bare_to_ts_map()
    events["ts_code"] = events.code.map(lambda c: infer_ts(c, mapping))
    missing_eff = int(events.eff.isna().sum())
    if missing_eff:
        # 🔴 2026-10-03 review POOL-01：先按退市日回填，再对"回填不出"的**拒落库 + 告警**。
        # 原实现只打印计数就 `events = events[eff.notna()]` —— 见 backfill_eff_from_delist 注释。
        events, n_fill, unresolved = backfill_eff_from_delist(events, delist_dates())
        still = int(events.eff.isna().sum())
        print(f"⚠ 生效日缺失事件 {missing_eff} 行：退市类回填 {n_fill} 行，仍未解析 {still} 行")
        for aid, codes, n in unresolved:
            print(f"  ⚠️ 公告 {aid}：被吸并方 {codes} 在 stock_universe 里**还没有退市日**"
                  f"（换股吸收合并尚未完成？）⇒ 该公告 {n} 行事件**不落库**"
                  f"（不是静默剔除：这会让成对的调出/调入整批消失，相关标的会从 1900 年起"
                  f"永久在池）。退市日确定后**重跑本脚本即自愈**。")
        if still:
            events = events[events.eff.notna()]

    chains, anchor_dates = {}, {}
    # 300/500/906 三个链是 800 合成与 oracle 门的基础，**无论 --indices 都要建**（成本 0.1s/个）
    for idx in ("000300", "000905", "000906"):
        codes, adate = load_anchor_official(idx, allow_write=not DRY)
        anchor_dates[idx] = adate
        chains[idx] = reconstruct(events, idx, {f"{c}.SZ" for c in codes}, adate)
        print(f"{idx} 链(官方锚点 {adate}): {len(chains[idx])} 段 / {chains[idx].code.nunique()} 只")
    for new_idx in ("000852", "000510"):
        if new_idx in want or new_idx in DEFAULT_INDICES:
            codes, adate = load_anchor_official(new_idx, allow_write=not DRY)
            anchor_dates[new_idx] = adate
            chains[new_idx] = reconstruct(events, new_idx, {f"{c}.SZ" for c in codes}, adate)
            print(f"{new_idx} 链(官方锚点 {adate}): {len(chains[new_idx])} 段 / "
                  f"{chains[new_idx].code.nunique()} 只")

    iv800 = merge_union(chains["000300"], chains["000905"])
    print(f"800 合成(300∪500): {len(iv800)} 段 / {iv800.code.nunique()} 只")

    og = oracle_sets()
    yearly800 = validate(iv800, og, "000906 合成")
    validate(chains["000906"], og, "000906 直接事件")
    yearly300 = validate(chains["000300"], og, "000300")
    yearly500 = validate(chains["000905"], og, "000905")

    # floor:合成链年命中率 ≥0.995 的最早一年(经验门,月末逐月对拍背书);
    # 事件链起点仅作参考 —— 门内月份的期中状态由事件逻辑确定性导出,
    # 起点之前属于无事件背书的外推,即便经验上吻合也只在报告中提示。
    floor = None
    for y in sorted(yearly800.index):
        if yearly800[y] >= HIT_GATE:
            floor = date(int(y), 1, 1)
            break
    ev_min = events.eff.min()
    chain_floor = ev_min + timedelta(days=1)
    print(f"可靠起点 floor: {floor}(命中率门 {HIT_GATE};事件链起点 {chain_floor},"
          f"门内起始年之前的月份已获月末对拍背书)")
    if floor is None:
        print("!! 无任何年份达标,拒绝落库 —— 先检查事件覆盖/锚点/口径")
        return

    # 逐指数 floor（2026-09-30 池资产化）：有 oracle 门的三个指数用命中率门；
    # 无 oracle 的（000852 中证1000）用**事件链起点** —— 链起点之前是反向外推，不背书。
    floors = {idx: floor for idx in ("000300", "000905", "000906")}
    for idx in CHAIN_FLOOR_INDICES:
        # **逐指数**事件链起点（不是全局最早事件）：如中证A500 2024-09 才发布，
        # 其首个调样事件是 2024-12-13 → floor 2024-12-14；用全局 2022-06-11 会把
        # 反向推演段当成"当时在池"，是明确的错误数据（2026-09-30 实捕并修正）
        _sub = events[events.index_code == idx]
        floors[idx] = (_sub.eff.min() + timedelta(days=1)) if len(_sub) else chain_floor

    print("\n=== 成员数守恒审计（抽样日实测 vs 指数固定样本数）===")
    audit: dict = {}
    for idx in want:
        if idx not in chains:
            continue
        # 链起点之前没有事件背书（反向外推），抽样日只在 floor 之后取（A500 2024-12 才发布）
        _sdates = tuple(d for d in SAMPLE_DATES if date.fromisoformat(d) >= floors[idx])
        ok_i, rows_i = size_audit(chains[idx], EXPECT_SIZE[idx], sample_dates=_sdates)
        audit[idx] = {"pass": ok_i, "rows": rows_i}
        detail = "  ".join(f"{d}:{n}{'' if ok else ' ✗'}" for d, n, _e, _dev, ok in rows_i)
        print(f"  {idx}: {'PASS' if ok_i else 'FAIL'}   {detail}")
    bad_idx = [i for i, a in audit.items() if not a["pass"]]
    if bad_idx:
        print(f"⚠ 审计未过 → **跳过落库**（不改库；先人工核查事件覆盖/锚点）：{bad_idx}")

    iv800 = iv800[(iv800.valid_to.isna()) | (iv800.valid_to >= floor)].copy()
    iv800["valid_from"] = iv800.valid_from.map(lambda d: max(d, floor))
    clipped = {}
    for name, iv in (("000300", chains["000300"]), ("000905", chains["000905"]),
                     ("000906", iv800), ("000852", chains.get("000852")),
                     ("000510", chains.get("000510"))):
        if iv is None:
            continue
        f0 = floors.get(name, floor)
        iv = iv[(iv.valid_to.isna()) | (iv.valid_to >= f0)].copy()
        iv["valid_from"] = iv.valid_from.map(lambda d: max(d, f0))
        clipped[name] = iv

    if args.no_write or DRY:
        # 🔴 `--dry-run` 短路点：**在 `duckdb.connect()` / `lake_attach(ro=False)` / 报告落盘
        #    之前**（上面全是只读计算：读 元数据\ 公告与锚点、只读挂 biz.stock_universe）
        if DRY:
            return _plan(want, clipped, floors, floor, audit, bad_idx, anchor_dates,
                         len(events), db=args.db)
        print("(--no-write,不落库)")
        return

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    if args.db:                       # 重建验证：写到调用方指定的（临时）lake
        _p = Path(args.db)
        (_p / "data").mkdir(parents=True, exist_ok=True)
        con.execute("LOAD ducklake")
        con.execute("LOAD sqlite")
        con.execute(f"ATTACH 'ducklake:sqlite:{(_p / 'catalog.db').as_posix()}' AS p "
                    f"(DATA_PATH '{(_p / 'data').as_posix()}')")
        con.execute("USE p")
        print(f"（--db：写入 {_p}）")
    else:
        lake_attach(con, "pools", ro=False)
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS index_cons_history (
            index_code VARCHAR NOT NULL, ts_code VARCHAR NOT NULL,
            valid_from DATE NOT NULL, valid_to DATE)""")
        con.execute("BEGIN TRANSACTION")
        written = {}
        for idx in want:
            if idx not in clipped:
                print(f"跳过 {idx}: 未构建该链")
                continue
            if idx in bad_idx:
                print(f"跳过 {idx}: 断言未过（fail-closed）")
                continue
            iv = clipped[idx]
            con.execute("DELETE FROM index_cons_history WHERE index_code=?", [idx])
            ins = pd.DataFrame({
                "index_code": idx,
                "ts_code": iv.code.map(lambda c: infer_ts(c, mapping)),
                "valid_from": iv.valid_from,
                "valid_to": iv.valid_to})
            con.register("ins_df", ins)
            con.execute("INSERT INTO index_cons_history SELECT * FROM ins_df")
            written[idx] = len(ins)
            print(f"落库 {idx}: {len(ins)} 段 (floor {floors.get(idx, floor)})")
        con.execute("COMMIT")
        # 🔴 写后读回（DEF-20261026-32）：原先 COMMIT 后**没有任何 count**，报告里的
        # `segments` 直接用**入参行数** `len(ins)` —— 部分落库时报告照样写着应有的段数。
        # 这里按指数逐个回读实存段数并与入参对账（不符即抛，fail-closed）。
        for idx, n_in in written.items():
            commit_verified(con, "index_cons_history", where="index_code=?",
                            where_params=[idx], expect=n_in, label=f"中证区间重建/{idx}")
        print(f"  写后读回核对通过：{len(written)} 个指数逐段数一致")
        # 机器可读报告（供池资产台账/审计引用；含锚点日/floor/段数/守恒明细）
        rep = {
            "generated_at": date.today().isoformat(),
            "hit_gate": HIT_GATE, "oracle_floor": str(floor), "chain_floor": str(chain_floor),
            "indices": {i: {"anchor_date": str(anchor_dates.get(i)), "floor": str(floors.get(i, floor)),
                            "segments": written.get(i), "codes": (int(clipped[i].code.nunique())
                                                                  if i in clipped else None),
                            "audit": [{"date": str(d), "n": int(n), "expect": int(e),
                                       "dev": int(dv), "ok": bool(o)}
                                      for d, n, e, dv, o in audit.get(i, {}).get("rows", [])]}
                        for i in want},
        }
        (META / f"区间重建报告_{date.today():%Y%m%d}.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    print("完成。pool 规则 SQL 消费 index_cons_history(index_code=…)："
          "csi800_mainboard(000906)/csi1000_pit(000852)；新增指数后 strategy pool refresh 对应池。")


if __name__ == "__main__":
    _LOG.run(main)