# -*- coding: utf-8 -*-
r"""研报汇总（ducklake_rep → 派生表 + 日汇总 md/json）—— 日更 ⑧e 的第二步。

用法：%PY% scripts\v2\落地\研报汇总.py --date D [--window N] [--json]

## 干什么
1. **派生层**（全部按日幂等重建，DELETE 当日 → INSERT）：
   - rep_daily_stats   类别级概览（机构数/标的数/评级档分布/评级变动/目标价/EPS 覆盖）
   - rep_stock_daily   标的级（当日 N 篇覆盖、评级分布、目标价中位、今年 EPS 中位、机构列表）
   - rep_org_daily     机构级（当日产出、覆盖标的数/行业数）
   - rep_eps_revision  同机构同标的 vs **上一次**预测的 EPS 变动（上调/下调/持平/新增）
   - rep_theme_daily   标题主题命中（词表见 研报规则.THEMES）
2. **汇总层**：rep_sum\<YYYY-MM-DD>.md（人/Agent 读）+ .json（机器读，schema=1）。
   --window N 出近 N 日合并汇总（派生表仍是逐日）。

## 为什么这样切
派生与汇总是"可重算的视图"，所以**不放在落地脚本里**：落地只保证事实（元数据 + 正文 + 账本），
汇总随时 --force 重算。任何"落地成功但派生是旧的"都会由质检 R5 拿重算结果比对抓住。

## 跑法
    %PY% scripts\v2\落地\研报汇总.py                       # 今天
    %PY% scripts\v2\落地\研报汇总.py --date 2026-10-09
    %PY% scripts\v2\落地\研报汇总.py --start 2026-10-09 --end 2026-10-12
    %PY% scripts\v2\落地\研报汇总.py --date 2026-10-12 --window 5     # 近 5 日合并视图
    %PY% scripts\v2\落地\研报汇总.py --status / --verify / --self-test
    %PY% scripts\v2\落地\研报汇总.py --date 2026-10-12 --dry-run       # 只出计划，不写派生/不落汇总文件

## 退出码
0 = ok；1 = 该日无数据（no_data）或派生核对不一致；2 = 参数错。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--date", "--start", "--end", "--window", "--json", "--self-test", "--status",
                "--verify", "--force", "--no-sum", "--no-derived", "--top", "--dry-run")
_KNOWN_SWITCHES = ()
_VALUE_FLAGS = ("--date", "--start", "--end", "--window", "--top")

import argparse                                                 # noqa: E402
import json                                                     # noqa: E402
import os                                                       # noqa: E402
import time                                                     # noqa: E402
from datetime import datetime, timedelta                        # noqa: E402
from pathlib import Path                                        # noqa: E402

import pandas as pd                                             # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup                    # noqa: E402
import 研报规则 as R                                             # noqa: E402

LAKE_KEY = "rep"
RATING_ORDER = ("买入", "增持", "中性", "减持", "卖出")
SRC_COLS = """rep_id, CAST(pub_date AS VARCHAR) AS day, category, title, org_sname, author, researcher,
              ts_code, stock_name, industry_name, indv_indu_name, rating_name, rating_dir,
              aim_price_t, eps_this_year, eps_next_year, eps_next2_year, attach_pages"""


def load(con, day: str) -> pd.DataFrame:
    return con.execute("SELECT " + SRC_COLS + " FROM rep_master WHERE pub_date = ?", [day]).fetchdf()


def _bucket(s):
    return R.rating_bucket(s) or ""


def derive(df: pd.DataFrame, day: str) -> dict:
    """当日派生（纯函数：输入 rep_master 当日行 → 5 张表）。"""
    if df.empty:
        empty = pd.DataFrame()
        return {"rep_daily_stats": empty, "rep_stock_daily": empty, "rep_org_daily": empty,
                "rep_eps_revision": empty, "rep_theme_daily": empty}
    df = df.copy()
    for c in ("aim_price_t", "eps_this_year", "eps_next_year", "eps_next2_year"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["bucket"] = df["rating_name"].map(_bucket)
    df["ind"] = df["industry_name"].fillna("").where(df["industry_name"].fillna("") != "",
                                                     df["indv_indu_name"].fillna(""))

    rows = []
    for cat, g in df.groupby("category", dropna=False):
        # 🔴 **必须用稳定排序**（2026-10-13 实测修）：`value_counts().head(5)` 在
        # **计数并列**时按行序取，而重取某日会让行序变 ⇒ `top_*_json` 内容变 ⇒
        # R5（派生 vs 重算逐值对拍）**必红**（实测差异只在 JSON 列，计数列全同）。
        # 口径：`(-count, 名称)` —— 与 `_top()`、与加密域当年 `ORDER BY fsum DESC, ts_code`
        # 打破并列是同一个坑、同一个解法。
        top_orgs = dict(_top(g["org_sname"].value_counts().to_dict(), 5))
        top_inds = dict(_top(g.loc[g["ind"] != "", "ind"].value_counts().to_dict(), 5))
        rows.append({
            "pub_date": day, "category": cat, "n_reports": int(len(g)),
            "n_orgs": int(g["org_sname"].nunique()),
            "n_stocks": int(g.loc[g["ts_code"] != "", "ts_code"].nunique()),
            "n_rating": int((g["bucket"] != "").sum()),
            "n_rating_up": int((g["rating_dir"] == "上调").sum()),
            "n_rating_down": int((g["rating_dir"] == "下调").sum()),
            "n_first": int((g["rating_dir"] == "首次").sum()),
            "n_aim_price": int(g["aim_price_t"].notna().sum()),
            "md_ok": int(g["rep_id"].notna().sum()),
            "md_empty": 0,
            "top_orgs_json": json.dumps({k: int(v) for k, v in top_orgs.items()}, ensure_ascii=False),
            "top_industries_json": json.dumps({k: int(v) for k, v in top_inds.items()}, ensure_ascii=False),
        })
    daily = pd.DataFrame(rows)

    srows = []
    for ts, g in df[df["ts_code"] != ""].groupby("ts_code"):
        b = g["bucket"].value_counts()
        srows.append({
            "pub_date": day, "ts_code": ts, "stock_name": g["stock_name"].iloc[0],
            "n_reports": int(len(g)),
            "n_buy": int(b.get("买入", 0)), "n_add": int(b.get("增持", 0)),
            "n_neutral": int(b.get("中性", 0)), "n_reduce": int(b.get("减持", 0)),
            "n_sell": int(b.get("卖出", 0)),
            "n_rating_up": int((g["rating_dir"] == "上调").sum()),
            "n_rating_down": int((g["rating_dir"] == "下调").sum()),
            "n_first": int((g["rating_dir"] == "首次").sum()),
            "n_aim_price": int(g["aim_price_t"].notna().sum()),
            "aim_price_med": float(g["aim_price_t"].median()) if g["aim_price_t"].notna().any() else None,
            "aim_price_max": float(g["aim_price_t"].max()) if g["aim_price_t"].notna().any() else None,
            "eps_this_year_med": float(g["eps_this_year"].median()) if g["eps_this_year"].notna().any() else None,
            "orgs": "、".join(sorted(set(g["org_sname"].dropna()))),
            "categories": "、".join(sorted(set(g["category"].dropna()))),
            "rating_names": "、".join(sorted(set(g["rating_name"].dropna()))),
        })
    stock = pd.DataFrame(srows)

    orows = []
    for org, g in df[df["org_sname"] != ""].groupby("org_sname"):
        orows.append({
            "pub_date": day, "org_sname": org, "n_reports": int(len(g)),
            "n_stocks": int(g.loc[g["ts_code"] != "", "ts_code"].nunique()),
            "n_industries": int(g.loc[g["ind"] != "", "ind"].nunique()),
            "n_rating_up": int((g["rating_dir"] == "上调").sum()),
            "n_rating_down": int((g["rating_dir"] == "下调").sum()),
            "categories": "、".join(sorted(set(g["category"].dropna()))),
        })
    org = pd.DataFrame(orows)

    trows = []
    for theme, kws in R.THEMES:
        hit = df[df["title"].fillna("").map(lambda t: any(k in t for k in kws))]
        if hit.empty:
            continue
        trows.append({"pub_date": day, "theme": theme, "n_reports": int(len(hit)),
                      "n_stocks": int(hit.loc[hit["ts_code"] != "", "ts_code"].nunique()),
                      # ⚠️ 取样也要**稳定排序**（否则重取某日后主题摘要的标题顺序变、R5 红）
                      "sample_titles_json": json.dumps(
                          sorted(hit["title"].dropna().unique())[:3], ensure_ascii=False)})
    theme = pd.DataFrame(trows)

    return {"rep_daily_stats": daily, "rep_stock_daily": stock, "rep_org_daily": org,
            "rep_eps_revision": pd.DataFrame(), "rep_theme_daily": theme}


def eps_revision(con, day: str) -> pd.DataFrame:
    """同机构同标的 vs 上一次 EPS 预测（窗口函数；历史无同机构同标的预测 ⇒ 新增）。"""
    q = """
    WITH cur AS (
        SELECT rep_id, pub_date, org_sname, ts_code, stock_name, eps_this_year
        FROM rep_master
        WHERE pub_date = ? AND ts_code <> '' AND eps_this_year IS NOT NULL AND org_sname <> ''
    ), prev AS (
        SELECT c.rep_id, m.eps_this_year AS eps_prev, m.pub_date AS prev_date,
               row_number() OVER (PARTITION BY c.rep_id ORDER BY m.pub_date DESC, m.rep_id DESC) AS rn
        FROM cur c
        JOIN rep_master m
          ON m.org_sname = c.org_sname AND m.ts_code = c.ts_code AND m.eps_this_year IS NOT NULL
         AND (m.pub_date < c.pub_date OR (m.pub_date = c.pub_date AND m.rep_id < c.rep_id))
    )
    SELECT c.pub_date, c.org_sname, c.ts_code, c.stock_name, c.eps_this_year, p.eps_prev, p.prev_date,
           CASE WHEN p.eps_prev IS NULL OR p.eps_prev = 0 THEN NULL
                ELSE (c.eps_this_year - p.eps_prev) / abs(p.eps_prev) END AS delta_pct,
           CASE WHEN p.eps_prev IS NULL THEN '新增'
                WHEN abs(c.eps_this_year - p.eps_prev) < 1e-9 THEN '持平'
                WHEN c.eps_this_year > p.eps_prev THEN '上调' ELSE '下调' END AS direction
    FROM cur c LEFT JOIN prev p ON p.rep_id = c.rep_id AND p.rn = 1
    ORDER BY c.org_sname, c.ts_code
    """
    return con.execute(q, [day]).fetchdf()


#: 派生水位（侧车）—— 记录"这天的派生是**拿着一份什么输入**建的"。
#: 存在理由（2026-10-26，DEF-20261023-07）：`研报质检` 的 R5 是"重算 vs 库内比指纹"，
#: 但它分不清**「派生跑错」**与**「派生时点之后又有新研报入库」**（22:40 派生完、23 点还在入库）
#: ⇒ 每天固定一条假红。把输入身份（篇数 + 账本 `last_run_at`）和构建时刻记下来，
#: 判据才能三态可分：**一致 = OK / 输入还在长 = PENDING / 输入没变却对不上 = FAIL**。
DERIVE_WM = Path(r"E:\A-data\_state") / "研报" / "派生水位.json"


def input_watermark(con, day: str) -> dict:
    """当日**派生输入**的身份：篇数 + 账本最后一次运行时刻（两侧都变才算"输入变了"）。"""
    n = con.execute("SELECT count(*) FROM rep_master WHERE pub_date = ?", [day]).fetchone()[0]
    ts = con.execute("SELECT max(last_run_at) FROM rep_import_log WHERE pub_date = ?",
                     [day]).fetchone()[0]
    return {"input_n": int(n or 0), "input_wm": "" if ts is None else str(ts)}


def load_derive_watermark() -> dict:
    try:
        return json.loads(DERIVE_WM.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return {}


def record_derive_watermark(con, day: str) -> dict:
    """把**这一次**派生用的输入身份 + 构建时刻写进侧车（原子落盘：`.tmp` → `os.replace`）。"""
    wm = load_derive_watermark()
    row = dict(input_watermark(con, day))
    row["built_at"] = datetime.now().replace(microsecond=0).isoformat(sep=" ")
    wm[R.iso_day(day)] = row
    DERIVE_WM.parent.mkdir(parents=True, exist_ok=True)
    tmp = DERIVE_WM.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(wm, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, DERIVE_WM)
    return row


def write_frames(con, day: str, frames: dict) -> dict:
    """按日幂等写派生表（DELETE 当日 → INSERT → 读回核对）。"""
    out = {}
    for table, df in frames.items():
        con.execute("DELETE FROM " + table + " WHERE pub_date = ?", [day])
        n = 0
        if df is not None and len(df):
            df = df.copy()
            df["pub_date"] = pd.to_datetime(df["pub_date"]).dt.date
            con.register("df_" + table, df)
            cols = ", ".join(df.columns)
            con.execute("INSERT INTO " + table + " (" + cols + ") SELECT " + cols + " FROM df_" + table)
            con.unregister("df_" + table)
            n = len(df)
        back = con.execute("SELECT count(*) FROM " + table + " WHERE pub_date = ?", [day]).fetchone()[0]
        if back != n:
            raise RuntimeError("%s %s 写后核对不符：库内 %d / 应有 %d" % (table, day, back, n))
        out[table] = n
    return out


def _top(d, n=10):
    return sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))[:n]


def build_summary(con, day: str, window: int = 1, top: int = 10) -> dict:
    """汇总结构（机器可读；md 由它渲染）。"""
    end = datetime.strptime(day, "%Y-%m-%d").date()
    start = end - timedelta(days=max(0, window - 1))
    ws, we = start.strftime("%Y-%m-%d"), day
    df = con.execute("SELECT " + SRC_COLS + " FROM rep_master WHERE pub_date BETWEEN ? AND ?",
                     [ws, we]).fetchdf()
    if df.empty:
        return {}
    df["bucket"] = df["rating_name"].map(_bucket)
    s = {"date": day, "window_days": window, "start": ws, "total": int(len(df)),
         "md_ok": int(con.execute("""SELECT count(*) FROM rep_md_index
                                     WHERE pub_date BETWEEN ? AND ? AND status = 'ok'""",
                                  [ws, we]).fetchone()[0]),
         "categories": [], "orgs": [], "industries": [], "stocks": [], "rating_changes": [],
         "eps_revisions": [], "themes": [], "target_prices": []}
    for cat, g in df.groupby("category", dropna=False):
        b = g["bucket"].value_counts()
        s["categories"].append({
            "category": cat, "n": int(len(g)), "orgs": int(g["org_sname"].nunique()),
            "stocks": int(g.loc[g["ts_code"] != "", "ts_code"].nunique()),
            "ratings": {k: int(b.get(k, 0)) for k in RATING_ORDER},
            "up": int((g["rating_dir"] == "上调").sum()), "down": int((g["rating_dir"] == "下调").sum()),
            "first": int((g["rating_dir"] == "首次").sum()),
            "aim_price": int(pd.to_numeric(g["aim_price_t"], errors="coerce").notna().sum()),
            "eps": int(pd.to_numeric(g["eps_this_year"], errors="coerce").notna().sum())})
    s["orgs"] = [{"org": k, "n": v} for k, v in _top(df["org_sname"].value_counts().to_dict(), top)]
    ind = df["industry_name"].fillna("")
    ind = ind.where(ind != "", df["indv_indu_name"].fillna(""))
    s["industries"] = [{"industry": k, "n": v} for k, v in _top(ind[ind != ""].value_counts().to_dict(), top)]
    for ts, g in df[df["ts_code"] != ""].groupby("ts_code"):
        if len(g) < 2 and not g["rating_dir"].isin(["上调", "下调", "首次"]).any():
            continue
        b = g["bucket"].value_counts()
        ap = pd.to_numeric(g["aim_price_t"], errors="coerce")
        ep = pd.to_numeric(g["eps_this_year"], errors="coerce")
        s["stocks"].append({
            "ts_code": ts, "name": g["stock_name"].iloc[0], "n": int(len(g)),
            "orgs": "、".join(sorted(set(g["org_sname"].dropna()))),
            "ratings": "/".join("%s%d" % (k, int(b.get(k, 0))) for k in RATING_ORDER if b.get(k, 0)),
            "aim_price_med": float(ap.median()) if ap.notna().any() else None,
            "eps_med": float(ep.median()) if ep.notna().any() else None,
            "dirs": "、".join(sorted(set(g["rating_dir"].dropna()))) or "—"})
    s["stocks"].sort(key=lambda x: (-x["n"], x["ts_code"]))
    ch = df[df["rating_dir"].isin(["上调", "下调", "首次"])]
    s["rating_changes"] = [{"ts_code": r["ts_code"], "name": r["stock_name"], "org": r["org_sname"],
                            "rating": r["rating_name"], "dir": r["rating_dir"],
                            "aim": (None if pd.isna(r["aim_price_t"]) else float(r["aim_price_t"])),
                            "title": r["title"]} for _, r in ch.iterrows()]
    s["rating_changes"].sort(key=lambda x: ({"下调": 0, "上调": 1, "首次": 2}.get(x["dir"], 3), x["ts_code"]))
    rev = con.execute("""SELECT org_sname, ts_code, stock_name, eps_this_year, eps_prev,
                                CAST(prev_date AS VARCHAR) AS prev_date, delta_pct, direction
                         FROM rep_eps_revision WHERE pub_date BETWEEN ? AND ?
                         ORDER BY CASE direction WHEN '下调' THEN 0 WHEN '上调' THEN 1 ELSE 2 END,
                                  org_sname, ts_code""", [ws, we]).fetchdf()
    s["eps_revisions"] = [{"org": r["org_sname"], "ts_code": r["ts_code"], "name": r["stock_name"],
                           "eps": float(r["eps_this_year"]),
                           "prev": (None if pd.isna(r["eps_prev"]) else float(r["eps_prev"])),
                           "prev_date": r["prev_date"],
                           "delta": (None if pd.isna(r["delta_pct"]) else float(r["delta_pct"])),
                           "dir": r["direction"]} for _, r in rev.iterrows()]
    th = con.execute("""SELECT theme, sum(n_reports), sum(n_stocks), max(sample_titles_json)
                        FROM rep_theme_daily WHERE pub_date BETWEEN ? AND ?
                        GROUP BY theme ORDER BY 2 DESC""", [ws, we]).fetchall()
    s["themes"] = [{"theme": t[0], "n": int(t[1]), "stocks": int(t[2]),
                    "samples": json.loads(t[3]) if t[3] else []} for t in th]
    tp = df[pd.to_numeric(df["aim_price_t"], errors="coerce").notna()]
    s["target_prices"] = [{"ts_code": r["ts_code"], "name": r["stock_name"], "org": r["org_sname"],
                           "rating": r["rating_name"], "aim": float(r["aim_price_t"])}
                          for _, r in tp.iterrows()]
    return s


def render_summary_md(s: dict) -> str:
    if not s:
        return ""
    scope = ("当日" if s["window_days"] == 1
             else "近 %d 日（%s ~ %s）" % (s["window_days"], s["start"], s["date"]))
    L = ["# %s 研报汇总（%s，共 %d 篇）" % (s["date"], scope, s["total"]), "",
         "- 正文 markdown 已存档 **%d 篇**（rep_md\\%s\\<日期>\\；当日的 _index.md 是读一天的入口）"
         % (s["md_ok"], s["date"][:4]),
         "- 事实层：ducklake_rep.rep_master / rep_import_log / rep_md_index；派生层：rep_daily_stats 等 5 表",
         "- 源：东财研报中心 reportapi（全市场按日枚举）；本汇总由 研报汇总.py 生成，可随时重算", ""]
    L += ["## 一、概览", "",
          "| 类别 | 篇数 | 机构 | 标的 | 买入/增持/中性/减持/卖出 | 上调/下调/首次 | 有目标价 | 有EPS |",
          "|:--|--:|--:|--:|:--|:--|--:|--:|"]
    for c in sorted(s["categories"], key=lambda x: -x["n"]):
        r = c["ratings"]
        L.append("| {cat} | {n} | {orgs} | {stocks} | {b}/{a}/{n2}/{r2}/{sl} | {up}/{down}/{f} | {ap} | {eps} |".format(
            cat=c["category"], n=c["n"], orgs=c["orgs"], stocks=c["stocks"],
            b=r.get("买入", 0), a=r.get("增持", 0), n2=r.get("中性", 0), r2=r.get("减持", 0),
            sl=r.get("卖出", 0), up=c["up"], down=c["down"], f=c["first"],
            ap=c["aim_price"], eps=c["eps"]))
    L += ["", "## 二、机构活跃榜", "", "| 机构 | 篇数 |", "|:--|--:|"]
    L += ["| %s | %d |" % (o["org"], o["n"]) for o in s["orgs"]]
    L += ["", "## 三、行业热度", "", "| 行业 | 篇数 |", "|:--|--:|"]
    L += ["| %s | %d |" % (o["industry"], o["n"]) for o in s["industries"]]
    L += ["", "## 四、个股关注（多篇覆盖 / 有评级变动）", "",
          "| 代码 | 名称 | 篇数 | 机构 | 评级分布 | 目标价中位 | 今年EPS中位 | 方向 |",
          "|:--|:--|--:|:--|:--|--:|--:|:--|"]
    for x in s["stocks"][:20]:
        L.append("| %s | %s | %d | %s | %s | %s | %s | %s |" % (
            x["ts_code"], x["name"], x["n"], x["orgs"], x["ratings"] or "—",
            "—" if x["aim_price_med"] is None else "%.2f" % x["aim_price_med"],
            "—" if x["eps_med"] is None else "%.2f" % x["eps_med"], x["dirs"]))
    L += ["", "## 五、评级变动 / 首次覆盖", "",
          "| 方向 | 代码 | 名称 | 机构 | 评级 | 目标价 |", "|:--|:--|:--|:--|:--|--:|"]
    for x in s["rating_changes"][:30]:
        L.append("| %s | %s | %s | %s | %s | %s |" % (
            x["dir"], x["ts_code"] or "—", x["name"] or "—", x["org"], x["rating"] or "—",
            "—" if x["aim"] is None else "%.2f" % x["aim"]))
    L += ["", "## 六、盈利预测调整（同机构 vs 上一次预测）", "",
          "| 方向 | 机构 | 代码 | 名称 | 本次EPS | 上次EPS | 上次日期 | 变动 |",
          "|:--|:--|:--|:--|--:|--:|:--|--:|"]
    for x in s["eps_revisions"][:30]:
        L.append("| %s | %s | %s | %s | %.3f | %s | %s | %s |" % (
            x["dir"], x["org"], x["ts_code"], x["name"] or "—", x["eps"],
            "—" if x["prev"] is None else "%.3f" % x["prev"], x["prev_date"] or "—",
            "—" if x["delta"] is None else "%+.1f%%" % (x["delta"] * 100)))
    L += ["", "## 七、主题热度（标题词表命中）", "", "| 主题 | 篇数 | 标的 | 代表标题 |", "|:--|--:|--:|:--|"]
    for x in s["themes"][:20]:
        L.append("| %s | %d | %d | %s |" % (x["theme"], x["n"], x["stocks"],
                                            " ／ ".join(str(t)[:28] for t in x["samples"][:2])))
    if s["target_prices"]:
        L += ["", "## 八、目标价清单", "", "| 代码 | 名称 | 机构 | 评级 | 目标价 |", "|:--|:--|:--|:--|--:|"]
        for x in s["target_prices"][:40]:
            L.append("| %s | %s | %s | %s | %.2f |" % (x["ts_code"], x["name"], x["org"],
                                                      x["rating"] or "—", x["aim"]))
    L += ["", "## 九、怎么读这一天", "",
          "- 全文索引：rep_md\\%s\\%s\\_index.md" % (s["date"][:4], s["date"]),
          "- 单篇 front-matter 含 rep_id/类别/机构/评级/目标价/EPS/PDF 链接；正文为该 PDF 的文本层",
          "- 机器读：md_tools rep query --date %s --json（或直接查 ducklake_rep）" % s["date"], ""]
    return "\n".join(L)


def write_summary(day: str, s: dict, md_text: str) -> tuple:
    R.SUM_ROOT.mkdir(parents=True, exist_ok=True)
    stem = day if s.get("window_days", 1) == 1 else "%s_近%d日" % (day, s["window_days"])
    md = R.SUM_ROOT / (stem + ".md")
    js = R.SUM_ROOT / (stem + ".json")
    tmp = Path(str(md) + ".tmp")
    tmp.write_text(md_text, encoding="utf-8")
    os.replace(tmp, md)
    tmp = Path(str(js) + ".tmp")
    tmp.write_text(json.dumps({"schema": 1, "ok": True, "command": "研报汇总", "data": s},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, js)
    return str(md), str(js)


def days_of(args) -> list:
    if args.date:
        return [args.date]
    if args.start:
        d0 = datetime.strptime(args.start, "%Y-%m-%d").date()
        d1 = datetime.strptime(args.end or args.start, "%Y-%m-%d").date()
        out, d = [], d0
        while d <= d1:
            out.append(d.strftime("%Y-%m-%d"))
            d += timedelta(days=1)
        return out
    return [datetime.now().strftime("%Y-%m-%d")]


def cmd_status(con, as_json: bool) -> int:
    rows = con.execute("""SELECT CAST(pub_date AS VARCHAR) AS d, count(*) AS n,
                                 count(DISTINCT category) AS cats
                          FROM rep_master GROUP BY 1 ORDER BY 1 DESC LIMIT 20""").fetchall()
    derived = {}
    for t in ("rep_daily_stats", "rep_stock_daily", "rep_org_daily", "rep_eps_revision", "rep_theme_daily"):
        r = con.execute("SELECT count(*), count(DISTINCT pub_date) FROM " + t).fetchone()
        derived[t] = {"rows": int(r[0]), "days": int(r[1])}
    sums = sorted(p.name for p in R.SUM_ROOT.glob("*.md")) if R.SUM_ROOT.exists() else []
    data = {"days": [{"date": r[0], "n": r[1], "categories": r[2]} for r in rows],
            "derived": derived,
            "summaries": sums[-10:]}
    if as_json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope` ——
        # 逐字节等价（含 `ensure_ascii=True`：本命令历史输出是 `\uXXXX` 转义）。
        from _cli import emit_envelope                             # noqa: PLC0415
        emit_envelope("研报汇总 --status", True, data=data, ensure_ascii=True)
        return 0
    print("研报域派生与汇总：")
    for k, v in derived.items():
        print("  %-18s 行 %6d / 覆盖 %d 天" % (k, v["rows"], v["days"]))
    print("  汇总文件 %d 个（最近：%s）" % (len(sums), sums[-1] if sums else "—"))
    print("  最近日期：" + "、".join("%s(%d)" % (r[0], r[1]) for r in rows[:8]))
    return 0


def cmd_verify(con, day: str) -> int:
    """派生表 vs 重算（抓"落地成功但派生是旧的"）。"""
    bad = []
    df = load(con, day)
    if df.empty:
        print("研报汇总 --verify：%s 无数据" % day)
        return 1
    fresh = derive(df, day)
    fresh["rep_eps_revision"] = eps_revision(con, day)
    for table, fdf in fresh.items():
        fdf = fdf if fdf is not None else pd.DataFrame()
        n_fresh = len(fdf)
        n_db = con.execute("SELECT count(*) FROM " + table + " WHERE pub_date = ?", [day]).fetchone()[0]
        if n_fresh != n_db:
            bad.append("%s：重算 %d / 库内 %d" % (table, n_fresh, n_db))
        elif n_fresh:
            db_cols = {r[0] for r in con.execute("DESCRIBE " + table).fetchall()}
            cols = [c for c in fdf.columns if c in db_cols]
            got = con.execute("SELECT " + ", ".join(cols) + " FROM " + table +
                              " WHERE pub_date = ? ORDER BY 1, 2", [day]).fetchdf()
            want = fdf[cols].copy()
            want["pub_date"] = pd.to_datetime(want["pub_date"]).dt.date
            g = got.copy()
            g["pub_date"] = pd.to_datetime(g["pub_date"], errors="coerce").dt.date
            try:
                pd.testing.assert_frame_equal(
                    want.sort_values(cols[:2]).reset_index(drop=True),
                    g.sort_values(cols[:2]).reset_index(drop=True), check_dtype=False, rtol=1e-9)
            except AssertionError as e:
                bad.append("%s：逐值比对不符（%s）" % (table, str(e).split("\n")[0][:120]))
    print("研报汇总 --verify：%s（%d 处不一致）" % ("PASS" if not bad else "FAIL", len(bad)))
    for b in bad:
        print("  -", b)
    return 0 if not bad else 1


def cmd_self_test() -> int:
    fails = R.self_test()
    if fails:
        print("研报汇总 self-test: FAIL")
        for f in fails:
            print("  -", f)
        return 1
    df = pd.DataFrame([{"rep_id": "A1", "day": "2026-10-12", "category": "个股研报", "title": "机器人丝杠",
                        "org_sname": "甲证券", "author": "x", "researcher": "y", "ts_code": "600000.SH",
                        "stock_name": "浦发银行", "industry_name": "", "indv_indu_name": "银行",
                        "rating_name": "买入", "rating_dir": "首次", "aim_price_t": 12.0,
                        "eps_this_year": 1.0, "eps_next_year": 1.2, "eps_next2_year": 1.4,
                        "attach_pages": 10}])
    fr = derive(df, "2026-10-12")
    if fr["rep_stock_daily"]["n_buy"].iloc[0] != 1 or fr["rep_theme_daily"].empty:
        print("研报汇总 self-test: FAIL（派生）")
        return 1
    # 🔴 2026-10-12 加：内存库跑一遍派生，逐表核"代码产出的列名 ⊆ DDL 列名"
    # —— 首版 rep_eps_revision 的 DDL 写 eps_prev_date 而代码产 prev_date，
    # 直到写库那一刻才炸（BinderException），离线自检必须在写之前就红。
    import duckdb
    mcon = duckdb.connect()
    for _n, _ddl in R.DDL.items():
        mcon.execute(_ddl)
    mcon.execute("""INSERT INTO rep_master (rep_id, pub_date, org_sname, ts_code, stock_name,
                    eps_this_year, rating_name, category, title)
                    VALUES ('A1','2026-10-12','甲证券','600000.SH','浦发银行',1.0,'买入','个股研报','t')""")
    probe = derive(load(mcon, "2026-10-12"), "2026-10-12")
    probe["rep_eps_revision"] = eps_revision(mcon, "2026-10-12")
    for _t, _df in probe.items():
        bad_cols = [c for c in _df.columns if c not in R.ddl_columns(_t)]
        if bad_cols:
            print("研报汇总 self-test: FAIL（%s 的列不在 DDL：%s）" % (_t, bad_cols))
            mcon.close()
            return 1
    mcon.close()
    s = {"date": "2026-10-12", "window_days": 1, "start": "2026-10-12", "total": 1, "md_ok": 1,
         "categories": [{"category": "个股研报", "n": 1, "orgs": 1, "stocks": 1,
                         "ratings": {"买入": 1, "增持": 0, "中性": 0, "减持": 0, "卖出": 0},
                         "up": 0, "down": 0, "first": 1, "aim_price": 1, "eps": 1}],
         "orgs": [{"org": "甲证券", "n": 1}], "industries": [{"industry": "银行", "n": 1}],
         "stocks": [{"ts_code": "600000.SH", "name": "浦发银行", "n": 1, "orgs": "甲证券",
                     "ratings": "买入1", "aim_price_med": 12.0, "eps_med": 1.0, "dirs": "首次"}],
         "rating_changes": [{"ts_code": "600000.SH", "name": "浦发银行", "org": "甲证券",
                             "rating": "买入", "dir": "首次", "aim": 12.0, "title": "t"}],
         "eps_revisions": [{"org": "甲证券", "ts_code": "600000.SH", "name": "浦发银行", "eps": 1.0,
                            "prev": 0.9, "prev_date": "2026-09-01", "delta": 0.111, "dir": "上调"}],
         "themes": [{"theme": "机器人", "n": 1, "stocks": 1, "samples": ["机器人丝杠"]}],
         "target_prices": [{"ts_code": "600000.SH", "name": "浦发银行", "org": "甲证券",
                            "rating": "买入", "aim": 12.0}]}
    txt = render_summary_md(s)
    if "研报汇总" not in txt or "| 个股研报 | 1 |" not in txt:
        print("研报汇总 self-test: FAIL（渲染）")
        return 1
    print("研报汇总 self-test: PASS")
    return 0


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("研报汇总")


def dry_run(days: list, args) -> int:
    r"""`--dry-run`：**只读**算计划后 rc=0（不建表、不写派生、不落汇总文件）。

    🔴 短路点：真跑的第一笔写是 `lake_attach(con, LAKE_KEY, ro=False)` 之后的
    `CREATE TABLE IF NOT EXISTS`（`研报规则.DDL`，5 张派生表）⇒ 这里只开**只读**挂载。

    计划数与真跑**同源**：派生行数用同一个 `derive()`/`eps_revision()` 在内存里算（纯函数 +
    只读 SQL，不写库），汇总只用 `build_summary()` 读出内容量（不渲染、不落文件）。
    口径 = `工作区\CLI升级_20261020\dry_run矩阵.md` §4；判据 = `质检\CLI体检.py` 的 W11。
    """
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, LAKE_KEY, ro=True, use=True)                  # 🔴 只读
    plan = {"lake": LAKE_KEY, "days": [], "window": args.window, "top": args.top,
            "no_derived": bool(args.no_derived), "no_sum": bool(args.no_sum),
            "sum_root": str(R.SUM_ROOT)}
    try:
        for d in days:
            item = {"date": d, "reports": 0, "status": "no_data", "derived": {}, "files": []}
            df = load(con, d)
            item["reports"] = int(len(df))
            if not df.empty:
                item["status"] = "ok"
                if not args.no_derived:
                    fr = derive(df, d)
                    fr["rep_eps_revision"] = eps_revision(con, d)
                    item["derived"] = {t: int(0 if x is None else len(x)) for t, x in fr.items()}
                if not args.no_sum:
                    s = build_summary(con, d, args.window, args.top)
                    stem = d if args.window == 1 else "%s_近%d日" % (d, args.window)
                    item["files"] = [str(R.SUM_ROOT / (stem + ".md")),
                                     str(R.SUM_ROOT / (stem + ".json"))]
                    item["summary_total"] = int((s or {}).get("total", 0))
            plan["days"].append(item)
    finally:
        con.close()

    n_ok = sum(1 for x in plan["days"] if x["status"] == "ok")
    if args.json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope` ——
        # 成功态逐字节等价；`no_data` 子态按契约 §1.A 额外补扁平 `code`/`msg`
        # （旧形态已有的 `error{code,message}` 与 `data` 都保留）。
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("研报汇总 --dry-run", n_ok > 0,
                      data=dict(plan, dry_run=True),
                      code="no_data" if n_ok == 0 else "",
                      msg="计划窗口内 rep_master 无数据" if n_ok == 0 else "")
        return 0
    print("== 研报汇总 --dry-run（只出计划：不建表 / 不写派生 / 不落汇总文件）==")
    print("  目标库：rep（本次只读挂载；真跑是 ro=False 写挂载 + 研报规则.DDL ×%d 条 "
          "CREATE TABLE IF NOT EXISTS：3 基表 + 5 派生表）" % len(R.DDL))
    print("  派生层：%s；汇总层：%s" % (
        "跳过（--no-derived）" if args.no_derived else "5 表按日 DELETE+INSERT（幂等重建）",
        "跳过（--no-sum）" if args.no_sum else plan["sum_root"] + "\\<日期>.md/.json"))
    for x in plan["days"]:
        if x["status"] != "ok":
            print("  %s：rep_master 无数据（真跑记 no_data，不写任何表）" % x["date"])
            continue
        print("  %s：rep_master %d 篇" % (x["date"], x["reports"]))
        if x["derived"]:
            print("    派生预计写入：" + "；".join("%s %d 行" % (t, n) for t, n in x["derived"].items()))
        for f in x["files"]:
            print("    汇总文件：" + f)
    print("  合计：%d 天有数据 / %d 天无数据；窗口 --window %d / --top %d"
          % (n_ok, len(plan["days"]) - n_ok, args.window, args.top))
    print("  不写：rep_master（只读源）；不落任何文件；不触发 notify_backup")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--date", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--window", type=int, default=1)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-sum", action="store_true")
    ap.add_argument("--no-derived", action="store_true")
    args, _u = ap.parse_known_args()

    if args.self_test:
        return cmd_self_test()
    if args.window < 1 or args.window > 250:
        print("bad_args: --window 需在 1~250", file=sys.stderr)
        return 2
    if not args.verify and not args.status:
        for d in days_of(args):
            try:
                datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                print("bad_args: 日期需为 YYYY-MM-DD，收到 %r" % d, file=sys.stderr)
                return 2

    # 🔴 `--dry-run` 短路（2026-10-21 批 C）：必须落在**第一次写入之前** ——
    #    真跑的写从 `lake_attach(ro=False)` + `CREATE TABLE IF NOT EXISTS`（5 张派生表）
    #    与 `write_summary()` 落 rep_sum\*.md/.json 开始。这里只开只读挂载算计划。
    #    `--status/--verify/--self-test` 本身只读，但同传 `--dry-run` 时一律以计划为准（不写库）。
    if "--dry-run" in sys.argv:
        return dry_run(days_of(args), args)

    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    try:
        lake_attach(con, LAKE_KEY, ro=False, create=True)
        for name, ddl in R.DDL.items():
            con.execute(ddl)
        if args.status:
            return cmd_status(con, args.json)
        days = days_of(args)
        if args.verify:
            return cmd_verify(con, days[0])

        report = {"days": [], "derived": {}, "summaries": []}
        t0 = time.time()
        for d in days:
            df = load(con, d)
            if df.empty:
                report["days"].append({"date": d, "n": 0, "status": "no_data"})
                continue
            if not args.no_derived:
                fr = derive(df, d)
                fr["rep_eps_revision"] = eps_revision(con, d)
                report["derived"][d] = write_frames(con, d, fr)
                # 🔴 派生水位（2026-10-26）：给质检 R5 提供"这份派生是拿什么输入建的"（DEF-20261023-07）
                report.setdefault("derive_watermark", {})[d] = record_derive_watermark(con, d)
            if not args.no_sum:
                s = build_summary(con, d, args.window, args.top)
                p1, p2 = write_summary(d, s, render_summary_md(s))
                report["summaries"].append(p1)
            report["days"].append({"date": d, "n": int(len(df)), "status": "ok"})
        report["elapsed_s"] = round(time.time() - t0, 2)
        # ⚠️ no_data 不算失败：研报**不是每个自然日都有**（周末/假期实测 0 篇）——
        # 区间里混进静默日就判红，等于逼人忽略告警（加密域"绩效不回补就 stale"的同类教训）。
        # 只有"整段都没数据"才 rc=1；真缺日由账本 + 质检 R2 判。
        n_ok = sum(1 for x in report["days"] if x["status"] == "ok")
        ok = n_ok > 0
        if any(x["status"] == "ok" for x in report["days"]):
            notify_backup()
        if args.json:
            # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope` ——
            # 成功态逐字节等价；`no_data` 子态按契约 §1.A 额外补扁平 `code`/`msg`。
            from _cli import emit_envelope                          # noqa: PLC0415
            emit_envelope("研报汇总", ok, data=report,
                          code="no_data" if not ok else "",
                          msg="部分日期无数据" if not ok else "")
        else:
            for x in report["days"]:
                print("%s：%d 篇（%s）" % (x["date"], x["n"], x["status"]))
            for p in report["summaries"]:
                print("汇总：" + p)
            print("耗时 %.1fs" % report["elapsed_s"])
        return 0 if ok else 1
    finally:
        con.close()


if __name__ == "__main__":
    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS + _KNOWN_SWITCHES, __doc__, value_flags=_VALUE_FLAGS,
               command="研报汇总", allow_positional=False)
    raise SystemExit(_LOG.run(main))
