# -*- coding: utf-8 -*-
r"""研报域公共规则（ducklake_rep）：**落地脚本与质检/汇总共用一份口径**。

用法：%PY% scripts\v2\研报规则.py（__main__ 只跑自检，无参数面）

为什么不把 DDL 与映射写在落地脚本里（照 `公告规则.py` 的分工）：研报域有三类消费方
（`落地\研报日更.py` 写元数据与正文、`落地\研报汇总.py` 算派生、`质检\研报质检.py` 判一致性），
若各写一份类别映射/PK/字段表，就会出现"落地按 A 算、质检按 B 判"的静默分歧
—— 公告域当年就是为此抽出 `公告规则.py`。

## 源协议（东财研报中心 reportapi，2026-10-12 本机实测）
- 列表：`GET https://reportapi.eastmoney.com/report/list`，免 key，`code=*` = **全市场按日枚举**
  （不必逐票循环；实测 `industryCode`/`rating` 传不传结果一致）。
  `qType=0` 个股研报 / `1` 行业研报 / `2` 策略·宏观·晨会（`reportType` 分别为 2/3/4）；
  `qType>=3` 实测恒 0 条（不要照文档猜还有宏观/晨报的独立 qType）。
  分页靠首页 `hits`（总数）+ `TotalPage`；`pageSize` 上限实测 500 可用（本域用 100）。
  单日规模实测：平日 个股 15 / 行业 26 / 策略 38；**峰值日**（2026-04-29）个股 250 / 行业 28 / 策略 41。
- 正文 PDF：`https://pdf.dfcfw.com/pdf/H3_<infoCode>_1.pdf`（明细页里的真实链接同此，仅多一个时间戳 query）。
  🔴 **TencentEdgeOne 反爬**：裸请求返回 987 字节 `<script>`（Content-Type 仍写 application/pdf，
  故**必须验 `%PDF` 魔数**，不能只看状态码）。该脚本用 `document.cookie` 写两个 cookie 后 reload，
  实测按 `edgeone_cookies()` 解出后**同一会话**再取即得真 PDF（5/5、0.05~0.36s、0.4~1.8 MB）。
  cookie 生命周期**未测**（保守做法 = 出现挑战就重解，期间继续用缓存，失效再解）。

## 口径要点
- `category` 由 qType + `column` 码细分：`002003001`=券商晨会；`002001001*`=宏观研究；
  `002001002*`=策略报告；其余 qType=2 记「策略报告」。（实测样本：晨会纪要 column 全为 002003001）
- `ratingChange` 字段的**数值语义未解码**（实测取值 {0,2,3,4}，官方无文档）⇒ 原样存
  `rating_change_raw`，评级方向一律由 `emRatingName` vs `lastEmRatingName` 的**评级档位**推导，
  不用猜的数值口径。（硬性约定 4：不确定就查；查不到就显式标"未解码"。）
- `ts_code` 由 6 位代码前缀归一（6/9→SH、0/3→SZ、4/8→BJ）；与 A 股事实层口径一致。
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

ROOT = Path(r"E:\A-data")
MD_ROOT = ROOT / "rep_md"                 # 正文 markdown 存档（持久层，随快照）
SUM_ROOT = ROOT / "rep_sum"               # 日汇总 md/json（可重算，但随快照省事）
PDF_TMP = ROOT / "_tmp" / "rep_pdf"       # PDF 临时缓存（**不进快照**：可重下）
STATE = ROOT / "_state" / "研报" / "研报日更_状态.json"

REPORT_API = "https://reportapi.eastmoney.com/report/list"
PDF_TPL = "https://pdf.dfcfw.com/pdf/H3_{info_code}_1.pdf"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
PAGE_SIZE = 100
QTYPES = (0, 1, 2)
SOURCE = "eastmoney"

CATEGORY_Q = {0: "个股研报", 1: "行业研报", 2: "策略报告"}
COL_CATEGORY = (("002003001", "券商晨会"), ("002001001", "宏观研究"), ("002001002", "策略报告"))
CATEGORIES = ("个股研报", "行业研报", "策略报告", "宏观研究", "券商晨会")

#: 评级档位（用于"上调/下调/首次"推导，不依赖 ratingChange 数值）
RATING_RANK = {"买入": 5, "强烈推荐": 5, "强推": 5, "推荐": 4, "增持": 4, "优于大市": 4,
               "跑赢行业": 4, "强于大市": 4, "谨慎推荐": 3, "中性": 3, "持有": 3, "同步大市": 3,
               "减持": 2, "回避": 2, "弱于大市": 2, "卖出": 1}
RATING_BUCKET = {5: "买入", 4: "增持", 3: "中性", 2: "减持", 1: "卖出"}

#: 主题词表（研报标题的主题识别；命中即计数，一篇可命中多个主题）
THEMES = (
    ("AI算力", ("算力", "英伟达", "GPU", "AI服务器", "光模块", "液冷", "CPO")),
    ("大模型", ("大模型", "ChatGPT", "AI应用", "智能体", "Agent", "多模态")),
    ("机器人", ("机器人", "人形", "减速器", "丝杠", "灵巧手", "谐波")),
    ("半导体", ("半导体", "芯片", "晶圆", "封测", "存储", "光刻", "EDA", "IC设计")),
    ("消费电子", ("消费电子", "手机产业链", "折叠屏", "折叠机", "AR", "VR", "MR", "耳机")),
    ("智能驾驶", ("智能驾驶", "自动驾驶", "智驾", "激光雷达", "域控", "车路云")),
    ("新能源车", ("新能源车", "电动车", "锂电", "电池", "充电桩", "固态电池", "换电")),
    ("光伏", ("光伏", "硅料", "硅片", "组件", "逆变器", "HJT", "TOPCon", "BC电池")),
    ("风电", ("风电", "海风", "塔筒", "风机", "海上风电")),
    ("储能", ("储能", "电化学储能", "抽水蓄能", "构网")),
    ("电力公用", ("电力", "电价", "电网", "特高压", "核电", "火电", "水电", "绿电", "环保", "水务")),
    ("医药生物", ("医药", "创新药", "CXO", "医疗器械", "疫苗", "中药", "生物制品", "GLP-1", "减肥药")),
    ("白酒食品", ("白酒", "食品饮料", "啤酒", "调味品", "乳制品", "零食", "预制菜")),
    ("农业", ("农林牧渔", "养殖", "生猪", "种业", "饲料", "宠物")),
    ("银行", ("银行", "信贷", "息差", "社融")),
    ("非银金融", ("券商", "保险", "证券", "非银", "多元金融")),
    ("地产链", ("房地产", "地产", "建筑", "建材", "水泥", "家居", "物业")),
    ("军工", ("军工", "国防", "航空发动机", "导弹", "卫星", "商业航天")),
    ("有色钢铁", ("有色", "黄金", "铜", "铝", "锂矿", "稀土", "钢铁", "贵金属")),
    ("煤炭石油化工", ("煤炭", "石油", "原油", "天然气", "油服", "化工", "炼化")),
    ("交运物流", ("交运", "物流", "航运", "港口", "航空", "快递", "铁路")),
    ("机械制造", ("机械", "工程机械", "机床", "刀具", "注塑机", "叉车")),
    ("通信", ("通信", "运营商", "5G", "6G", "卫星互联网", "光纤")),
    ("计算机软件", ("计算机", "软件", "信创", "网络安全", "SaaS", "云计算", "数据要素")),
    ("传媒互联网", ("传媒", "游戏", "影视", "广告", "直播", "电商", "IP")),
    ("纺织服装", ("纺织", "服装", "鞋帽", "品牌服饰")),
    ("轻工家电", ("家电", "轻工", "造纸", "包装", "出口链")),
    ("零售社服", ("零售", "社服", "旅游", "酒店", "免税", "餐饮", "教育")),
    ("宏观策略", ("宏观", "策略", "流动性", "美联储", "关税", "财政", "降息", "加息", "A股")),
    ("央企国企", ("央企", "国企", "中特估", "市值管理", "并购重组")),
    ("低空经济", ("低空经济", "eVTOL", "无人机", "通航")),
    ("脑机接口", ("脑机接口", "神经调控")),
    ("合成生物", ("合成生物", "生物制造", "酶")),
    ("量子科技", ("量子", "量子计算", "量子通信")),
    ("数据要素", ("数据要素", "数据资产", "数据交易所")),
)

# ---------------------------------------------------------------- DDL（落地与质检共用）
DDL = {
    "rep_master": """
        CREATE TABLE IF NOT EXISTS rep_master (
            rep_id VARCHAR, pub_date DATE, pub_time TIMESTAMP,
            qtype INTEGER, report_type INTEGER, column_code VARCHAR, category VARCHAR,
            title VARCHAR, org_code VARCHAR, org_name VARCHAR, org_sname VARCHAR,
            author VARCHAR, researcher VARCHAR,
            stock_code VARCHAR, ts_code VARCHAR, stock_name VARCHAR, market VARCHAR,
            industry_name VARCHAR, industry_code VARCHAR, indv_indu_name VARCHAR, indv_indu_code VARCHAR,
            em_industry_code VARCHAR,
            rating_name VARCHAR, rating_code VARCHAR, rating_value DOUBLE,
            last_rating_name VARCHAR, last_rating_code VARCHAR, last_rating_value DOUBLE,
            rating_dir VARCHAR,
            s_rating_name VARCHAR, s_rating_code VARCHAR,
            aim_price_t DOUBLE, aim_price_l DOUBLE,
            eps_this_year DOUBLE, eps_next_year DOUBLE, eps_next2_year DOUBLE, eps_last_year DOUBLE,
            pe_this_year DOUBLE, pe_next_year DOUBLE, pe_next2_year DOUBLE, pe_last_year DOUBLE,
            actual_last_year_eps DOUBLE, actual_last_two_year_eps DOUBLE,
            attach_pages INTEGER, attach_size INTEGER, attach_type VARCHAR,
            encode_url VARCHAR, is_new BOOLEAN,
            new_issue_price DOUBLE, new_listing_date VARCHAR, new_pe_issue_a DOUBLE,
            new_purchase_date VARCHAR,
            md_path VARCHAR, md_chars INTEGER, md_pages INTEGER, md_status VARCHAR,
            rating_change_raw VARCHAR, raw_json VARCHAR,
            source VARCHAR, fetched_at TIMESTAMP
        )""",
    "rep_import_log": """
        CREATE TABLE IF NOT EXISTS rep_import_log (
            pub_date DATE, source VARCHAR, status VARCHAR,
            declared_hits INTEGER, stored_rows INTEGER,
            n_q0 INTEGER, n_q1 INTEGER, n_q2 INTEGER,
            md_ok INTEGER, md_empty INTEGER, md_fail INTEGER,
            pdf_ok INTEGER, pdf_fail INTEGER, md_fail_ids VARCHAR,
            requests INTEGER, elapsed_s DOUBLE,
            first_ok_at TIMESTAMP, last_run_at TIMESTAMP, note VARCHAR
        )""",
    "rep_md_index": """
        CREATE TABLE IF NOT EXISTS rep_md_index (
            rep_id VARCHAR, pub_date DATE, md_path VARCHAR, md_chars INTEGER, md_pages INTEGER,
            engine VARCHAR, status VARCHAR, sha256 VARCHAR, created_at TIMESTAMP
        )""",
    "rep_daily_stats": """
        CREATE TABLE IF NOT EXISTS rep_daily_stats (
            pub_date DATE, category VARCHAR, n_reports INTEGER, n_orgs INTEGER, n_stocks INTEGER,
            n_rating INTEGER, n_rating_up INTEGER, n_rating_down INTEGER, n_first INTEGER,
            n_aim_price INTEGER, md_ok INTEGER, md_empty INTEGER,
            top_orgs_json VARCHAR, top_industries_json VARCHAR
        )""",
    "rep_stock_daily": """
        CREATE TABLE IF NOT EXISTS rep_stock_daily (
            pub_date DATE, ts_code VARCHAR, stock_name VARCHAR, n_reports INTEGER,
            n_buy INTEGER, n_add INTEGER, n_neutral INTEGER, n_reduce INTEGER, n_sell INTEGER,
            n_rating_up INTEGER, n_rating_down INTEGER, n_first INTEGER, n_aim_price INTEGER,
            aim_price_med DOUBLE, aim_price_max DOUBLE, eps_this_year_med DOUBLE,
            orgs VARCHAR, categories VARCHAR, rating_names VARCHAR
        )""",
    "rep_org_daily": """
        CREATE TABLE IF NOT EXISTS rep_org_daily (
            pub_date DATE, org_sname VARCHAR, n_reports INTEGER, n_stocks INTEGER,
            n_industries INTEGER, n_rating_up INTEGER, n_rating_down INTEGER, categories VARCHAR
        )""",
    "rep_eps_revision": """
        CREATE TABLE IF NOT EXISTS rep_eps_revision (
            pub_date DATE, org_sname VARCHAR, ts_code VARCHAR, stock_name VARCHAR,
            eps_this_year DOUBLE, eps_prev DOUBLE, prev_date DATE, delta_pct DOUBLE,
            direction VARCHAR
        )""",
    "rep_theme_daily": """
        CREATE TABLE IF NOT EXISTS rep_theme_daily (
            pub_date DATE, theme VARCHAR, n_reports INTEGER, n_stocks INTEGER,
            sample_titles_json VARCHAR
        )""",
}

MASTER_COLS = (
    "rep_id", "pub_date", "pub_time", "qtype", "report_type", "column_code", "category",
    "title", "org_code", "org_name", "org_sname", "author", "researcher",
    "stock_code", "ts_code", "stock_name", "market",
    "industry_name", "industry_code", "indv_indu_name", "indv_indu_code", "em_industry_code",
    "rating_name", "rating_code", "rating_value", "last_rating_name", "last_rating_code",
    "last_rating_value", "rating_dir", "s_rating_name", "s_rating_code",
    "aim_price_t", "aim_price_l",
    "eps_this_year", "eps_next_year", "eps_next2_year", "eps_last_year",
    "pe_this_year", "pe_next_year", "pe_next2_year", "pe_last_year",
    "actual_last_year_eps", "actual_last_two_year_eps",
    "attach_pages", "attach_size", "attach_type", "encode_url", "is_new",
    "new_issue_price", "new_listing_date", "new_pe_issue_a", "new_purchase_date",
    "md_path", "md_chars", "md_pages", "md_status",
    "rating_change_raw", "raw_json", "source", "fetched_at",
)


def ddl_columns(table: str) -> list:
    """从 DDL 文本取列名（离线自检用：抓"代码写的列名 ≠ DDL 列名"这类只在运行时才炸的错）。"""
    body = DDL[table].split("(", 1)[1].rsplit(")", 1)[0]
    return [ln.strip().split()[0] for ln in body.split(",") if ln.strip()]


def ensure_columns(con, table: str, ddl: str) -> list:
    """按 DESCRIBE 差集补列（DuckLake 的 ALTER ADD 幂等；旧库加列不必重建）。"""
    body = ddl.split("(", 1)[1].rsplit(")", 1)[0]
    want = [ln.strip().split()[0] for ln in body.split(",") if ln.strip()]
    have = {r[0] for r in con.execute("DESCRIBE " + table).fetchall()}
    added = []
    for c in want:
        if c not in have:
            con.execute("ALTER TABLE " + table + " ADD COLUMN " + c + " VARCHAR")
            added.append(c)
    return added


# ---------------------------------------------------------------- 规则（纯函数）
def category_of(qtype, report_type=None, column_code=None, title="") -> str:
    """qType + column 码 → 人读类别（见模块 docstring 的实测依据）。"""
    col = str(column_code or "").strip()
    if col in ("002003001", "002003002"):
        return "券商晨会"
    if col.startswith("002001001"):
        return "宏观研究"
    if col.startswith("002001002"):
        return "策略报告"
    try:
        return CATEGORY_Q.get(int(qtype), "其他")
    except (TypeError, ValueError):
        return "其他"


def ts_code_of(stock_code, market="") -> str:
    """6 位代码 → 带交易所后缀（与 A 股事实层口径一致）。"""
    c = str(stock_code or "").strip()
    if not c:
        return ""
    if "." in c:
        return c.upper()
    m = str(market or "").strip().lower()
    suf = ""
    if m in ("sh", "sse", "1"):
        suf = "SH"
    elif m in ("sz", "szse", "2"):
        suf = "SZ"
    elif m in ("bj", "bse", "3"):
        suf = "BJ"
    elif c[0] == "6" or c[0] == "9":
        suf = "SH"
    elif c[0] in ("0", "3"):
        suf = "SZ"
    elif c[0] in ("4", "8"):
        suf = "BJ"
    return c + "." + suf if suf else c


def rating_bucket(name) -> str:
    """评级名 → 五档（买入/增持/中性/减持/卖出）；未知返回 ''。"""
    s = str(name or "").strip()
    if not s:
        return ""
    rank = RATING_RANK.get(s)
    if rank:
        return RATING_BUCKET[rank]
    for k, r in RATING_RANK.items():
        if k in s:
            return RATING_BUCKET[r]
    return ""


def rating_dir(rating_name, last_rating_name) -> str:
    """评级方向：首次 / 上调 / 下调 / 维持 / 未知（**不用 ratingChange 数值**）。"""
    cur, last = str(rating_name or "").strip(), str(last_rating_name or "").strip()
    if not cur:
        return ""
    if not last:
        return "首次"
    r1, r2 = RATING_RANK.get(cur), RATING_RANK.get(last)
    if r1 is None:
        for k, v in RATING_RANK.items():
            if k in cur:
                r1 = v
                break
    if r2 is None:
        for k, v in RATING_RANK.items():
            if k in last:
                r2 = v
                break
    if r1 is None or r2 is None:
        return "未知"
    return "上调" if r1 > r2 else ("下调" if r1 < r2 else "维持")


def themes_in(text) -> list:
    """标题命中主题（一篇可多个）。"""
    t = str(text or "")
    return [name for name, kws in THEMES if any(k in t for k in kws)]


def _f(v):
    """宽松浮点：源里空串/None/带逗号都要安全。"""
    s = str(v if v is not None else "").strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _i(v):
    s = str(v if v is not None else "").strip()
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _s(v) -> str:
    """宽松字符串：源里 author/researcher 实测**可能是 list**（2026-10-12 首跑即 AttributeError）。"""
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "、".join(_s(x) for x in v if _s(x))
    if isinstance(v, dict):
        return "、".join(_s(v[k]) for k in v if _s(v[k]))
    return str(v).strip()


def record_to_row(rec: dict) -> dict:
    """东财 record → rep_master 行（**字段映射唯一处**）。

    ⚠️ 源字段类型不齐：author/researcher 实测会返回 list
    （2026-10-12 首跑 AttributeError: 'list' object has no attribute 'strip'）
    ⇒ 进函数先做一次**容器展平**，后面所有 (rec.get(x) or "").strip() 才安全。
    """
    rec = {k: (_s(v) if isinstance(v, (list, tuple, dict)) else v) for k, v in dict(rec).items()}
    pub = str(rec.get("publishDate") or "").strip()
    day = pub[:10]
    rating = (rec.get("emRatingName") or "").strip()
    last = (rec.get("lastEmRatingName") or "").strip()
    return {
        "rep_id": (rec.get("infoCode") or "").strip(),
        "pub_date": day,
        "pub_time": pub.replace("T", " ")[:19] or None,
        "qtype": _i(rec.get("qType") if rec.get("qType") is not None else rec.get("_qtype")),
        "report_type": _i(rec.get("reportType")),
        "column_code": (rec.get("column") or "").strip(),
        # ⚠️ 源 record **没有 qType 字段**（实测字段集里只有 reportType/column）⇒ 类别必须靠
        # 落地脚本注入的 _qtype（按请求的 qType 打标）：2026-10-12 首轮全量 79 篇里，
        # 凡 column 前缀不在显式表内的行业研报全部落成「其他」——静默错分类。
        "category": category_of(rec.get("qType") if rec.get("qType") is not None else rec.get("_qtype"),
                                rec.get("reportType"), rec.get("column"), rec.get("title")),
        "title": _s(rec.get("title")),
        "org_code": (rec.get("orgCode") or "").strip(),
        "org_name": (rec.get("orgName") or "").strip(),
        "org_sname": (rec.get("orgSName") or "").strip(),
        "author": _s(rec.get("author")),
        "researcher": _s(rec.get("researcher")),
        "stock_code": (rec.get("stockCode") or "").strip(),
        "ts_code": ts_code_of(rec.get("stockCode"), rec.get("market")),
        "stock_name": (rec.get("stockName") or "").strip(),
        "market": (rec.get("market") or "").strip(),
        "industry_name": (rec.get("industryName") or "").strip(),
        "industry_code": (rec.get("industryCode") or "").strip(),
        "indv_indu_name": (rec.get("indvInduName") or "").strip(),
        "indv_indu_code": (rec.get("indvInduCode") or "").strip(),
        "em_industry_code": (rec.get("emIndustryCode") or "").strip(),
        "rating_name": rating,
        "rating_code": (rec.get("emRatingCode") or "").strip(),
        "rating_value": _f(rec.get("emRatingValue")),
        "last_rating_name": last,
        "last_rating_code": (rec.get("lastEmRatingCode") or "").strip(),
        "last_rating_value": _f(rec.get("lastEmRatingValue")),
        "rating_dir": rating_dir(rating, last),
        "s_rating_name": (rec.get("sRatingName") or "").strip(),
        "s_rating_code": (rec.get("sRatingCode") or "").strip(),
        "aim_price_t": _f(rec.get("indvAimPriceT")),
        "aim_price_l": _f(rec.get("indvAimPriceL")),
        "eps_this_year": _f(rec.get("predictThisYearEps")),
        "eps_next_year": _f(rec.get("predictNextYearEps")),
        "eps_next2_year": _f(rec.get("predictNextTwoYearEps")),
        "eps_last_year": _f(rec.get("predictLastYearEps")),
        "pe_this_year": _f(rec.get("predictThisYearPe")),
        "pe_next_year": _f(rec.get("predictNextYearPe")),
        "pe_next2_year": _f(rec.get("predictNextTwoYearPe")),
        "pe_last_year": _f(rec.get("predictLastYearPe")),
        "actual_last_year_eps": _f(rec.get("actualLastYearEps")),
        "actual_last_two_year_eps": _f(rec.get("actualLastTwoYearEps")),
        "attach_pages": _i(rec.get("attachPages")),
        "attach_size": _i(rec.get("attachSize")),
        "attach_type": str(rec.get("attachType") or "").strip(),
        "encode_url": (rec.get("encodeUrl") or "").strip(),
        "is_new": (str(rec.get("indvIsNew") or "").strip() in ("1", "true", "True")) or None,
        "new_issue_price": _f(rec.get("newIssuePrice")),
        "new_listing_date": (rec.get("newListingDate") or "").strip(),
        "new_pe_issue_a": _f(rec.get("newPeIssueA")),
        "new_purchase_date": (rec.get("newPurchaseDate") or "").strip(),
        "rating_change_raw": str(rec.get("ratingChange") if rec.get("ratingChange") is not None else "").strip(),
    }


# ---------------------------------------------------------------- markdown 渲染
def _yq(s) -> str:
    """YAML 标量：一律单引号包裹、内部单引号翻倍（照公告域的教训：裸写会静默坏 front-matter）。

    🔴 NaN/NaT 必须归空：pandas 可空数值列读回来是 float('nan')，实测第一版把
    aim_price: 'nan' / EPS：nan/nan/nan 写进了 79 篇 front-matter（既脏又误导）。
    """
    if s is None or (isinstance(s, float) and s != s):
        return "''"
    return "'" + str(s).replace("'", "''").replace("\n", " ") + "'"


def clean_row(row: dict) -> dict:
    """把 pandas 读回的 NaN/NaT 归 None（渲染与汇总共用；不吃 nan 的 if 判定）。"""
    out = {}
    for k, v in dict(row).items():
        if v is None:
            out[k] = None
        elif isinstance(v, float) and v != v:
            out[k] = None
        elif hasattr(v, "to_pydatetime"):
            out[k] = v.to_pydatetime()
        elif isinstance(v, float) and hasattr(v, "is_integer") and v.is_integer():
            out[k] = v
        else:
            out[k] = v
    return out


_SPACED = re.compile(r"(?<![A-Za-z])(?:[A-Za-z] ){2,}[A-Za-z](?![A-Za-z])")


def normalize_text(text: str) -> str:
    """抽取文本归一：CRLF、行内多空格、连续空行、**逐字符空格噪声**。

    🔴 实测（2026-10-12）：pypdfium2 对少数嵌入字体的英文会逐字符插空格
    （"C o m p a n y U p d a t e"），中文不受影响。这里只合并「≥3 个单字母被空格隔开」的
    片段，且要求两侧不是更多字母 —— 正常英文单词（≥2 字母连续）不会命中。
    """
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = _SPACED.sub(lambda m: m.group(0).replace(" ", ""), t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# ---------------------------------------------------------------- 正文门槛（落地与质检共用一份）
#
# 🔴 2026-11-07（R9b 误红 `AP202611051831466516`；归因正本
#    `工作区\数据运维\20261107\研报R9b_归因.md`）：
#   同一个判断（这篇到底有没有正文）原来**在两处各写了一遍门槛**，而两条门槛不等价：
#     · `研报日更.py`：`len(normalize_text(text)) < 50` ⇒ 记 `empty`；
#     · `研报质检.py::r9_verdict`：`len(text.strip()) > 0` ⇒ 判"不够格叫 empty"。
#   实测那一篇是 13 页 / 3.02 MB 的**图片型扫描件**（整页栅格图 + 3 个残留文本对象：
#   页码 `1`、序号 `①②③④`、Word 模板占位符 `单击此处输入文字。`= 共 14 个非空白字符），
#   于是同一份 PDF 在落地侧被判 `empty`、在质检侧被判"正文被静默丢了"⇒ 每晚 research 相位红一次。
#   ⇒ 门槛只留这一份（`BODY_MIN_CHARS`），判据改成："同一份 PDF 上，两处用**同一个函数**
#     得到的结论要不要打架" + "换一个独立抽取引擎复核，有没有正文"。
BODY_MIN_CHARS = 50


def body_chars(text: str) -> int:
    """**引擎无关**的正文量 = 去掉所有空白后的字符数（**不过滤任何东西**）。

    🔴 不许拿 `len(normalize_text(t))` 跨引擎比较（2026-11-07 实测）：抽取器注入的空行/空格
    因引擎而异 —— 同一份 13 页扫描件，pdfium 归一后 **18** 字符、pypdf **170** 字符，
    而**非空白字符都是 14**。"换引擎复核"只能用这个量。
    ⚠️ 做"有没有正文"的复核请用 `prose_chars`（本函数会把 base64 ID 串也数进去）。
    """
    return len("".join((text or "").split()))


_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LONG_TOKEN = 32          # 超过这个长度且不含 CJK 的"词" = ID/哈希/编码串，不是正文


def prose_chars(text: str) -> int:
    """**正文字符量**（引擎无关 + 剔除 ID/哈希/编码串）—— R9b 跨引擎复核用。

    为什么要剔超长串（2026-11-07 实测，`--r9-all` 全量 110 条抓到的**假红**）：
    `AP202608301828730505`（19 页 / 5.0 MB 扫描件）pdfium 抽 0 个非空白字符，pypdf 抽出
    **64 个** —— 那 64 个是**一个 base64 样的 ID 串**（`o5fKC7fPKuy40XJz…`，整串无空白、
    无中文），不是正文。只按"非空白字符数"计就会把它当成正文 ⇒ 造一条假红。
    规则：**无 CJK 且长度 > 32 的整词 = 非正文**。中文段落没有空格（整段是一个词），
    但它含 CJK ⇒ 不会被剔 —— 这是本规则能成立的关键。
    """
    keep = []
    for tok in (text or "").split():
        if len(tok) > _LONG_TOKEN and not _CJK_RE.search(tok):
            continue                                          # ID/哈希/编码串
        keep.append(tok)
    return len("".join(keep))


def judge_body(text: str) -> tuple:
    """**落地与质检共用的 empty 判定**（唯一口径）→ `(empty, chars, why)`。

    口径 = `normalize_text` 之后的字符数 < `BODY_MIN_CHARS`（与库内既有 110 条 `empty` 同口径）。
    ⚠️ **不许改成"非空白字符数"**：实测库内 2 篇 `ok` 正文的非空白量只有 **32 / 47**
    （`normalize_text` 后 54 / 69）—— 换成非空白量会把它们翻成 `empty`、正文被替换成占位符，
    那是**静默丢正文**，方向正好反了。要更严请加判据，不要动这个数。
    """
    body = normalize_text(text)
    n = len(body)
    if n < BODY_MIN_CHARS:
        return True, n, "归一后仅 %d 字符 < 门槛 %d ⇒ 无正文（需 OCR）" % (n, BODY_MIN_CHARS)
    return False, n, "归一后 %d 字符 ≥ 门槛 %d" % (n, BODY_MIN_CHARS)


def iso_day(day) -> str:
    """日期归一 → YYYY-MM-DD。

    🔴 2026-10-12 实测踩坑：落地脚本传的是 ISO（2026-10-09），而路径层照公告域写法
    假设是紧凑 YYYYMMDD，于是 day[4:6] 取到 '-1' ⇒ 目录被建成 **2026--1-0-09**（静默、不报错）。
    ⇒ 所有"取年月/拼路径"的地方**必须先过这里**，两种输入都接受。
    """
    d = str(day or "").replace("-", "").strip()
    if len(d) != 8 or not d.isdigit():
        raise ValueError("日期格式需为 YYYY-MM-DD 或 YYYYMMDD，收到 %r" % (day,))
    return d[:4] + "-" + d[4:6] + "-" + d[6:8]


def md_paths(day: str, rep_id: str) -> tuple:
    r"""(日目录, md 文件) —— rep_md\<YYYY>\<YYYY-MM-DD>\<rep_id>.md。"""
    d = iso_day(day)
    base = MD_ROOT / d[:4] / d
    return base, base / (rep_id + ".md")


def pdf_url(rep_id: str) -> str:
    return PDF_TPL.format(info_code=rep_id)


def meta_line(row: dict) -> str:
    """人读一行元数据（评级/目标价/EPS）。调用方应先过 clean_row（NaN→None）。"""
    bits = [str(row.get("org_sname") or "—")]
    if row.get("category"):
        bits.append(str(row["category"]))
    r = row.get("rating_name")
    if r:
        d = row.get("rating_dir")
        bits.append("评级：" + str(r) + (("（" + str(d) + "）") if d and d != "维持" else ""))
    ap = row.get("aim_price_t")
    if ap:
        bits.append("目标价：" + format(float(ap), "g") + " 元")
    eps = [row.get("eps_this_year"), row.get("eps_next_year"), row.get("eps_next2_year")]
    if any(e is not None for e in eps):
        bits.append("EPS：" + "/".join(format(float(e), "g") if e is not None else "—" for e in eps))
    ind = row.get("industry_name") or row.get("indv_indu_name")
    if ind:
        bits.append("行业：" + str(ind))
    return "｜".join(bits)


def render_md(row: dict, body: str, engine: str, empty: bool = False) -> bytes:
    """渲染单篇研报 markdown（front-matter + 元数据 + 正文），返回 UTF-8 字节。"""
    rep_id = str(row.get("rep_id") or "")
    title = str(row.get("title") or rep_id)
    url = pdf_url(rep_id)
    fm = [
        "---",
        "rep_id: " + _yq(rep_id),
        "pub_date: " + _yq(row.get("pub_date")),
        "category: " + _yq(row.get("category")),
        "title: " + _yq(title),
        "org: " + _yq(row.get("org_sname") or row.get("org_name")),
        "author: " + _yq(row.get("author") or row.get("researcher")),
        "ts_code: " + _yq(row.get("ts_code")),
        "stock_name: " + _yq(row.get("stock_name")),
        "industry: " + _yq(row.get("industry_name") or row.get("indv_indu_name")),
        "rating: " + _yq(row.get("rating_name")),
        "rating_dir: " + _yq(row.get("rating_dir")),
        "aim_price: " + _yq(row.get("aim_price_t")),
        "eps_this_year: " + _yq(row.get("eps_this_year")),
        "eps_next_year: " + _yq(row.get("eps_next_year")),
        "pdf_url: " + _yq(url),
        "source: " + _yq(SOURCE + " reportapi"),
        "engine: " + _yq(engine),
        "---",
        "",
        "# " + title,
        "",
        "> " + meta_line(row),
        "> 原文 PDF：" + url,
        "",
    ]
    if body.strip():
        fm += ["## 正文", "", body.strip(), ""]
    else:
        fm += ["## 正文", "",
               ("（**无文本层/抽取为空**：该 PDF 不含可抽取文本，需要 OCR 才能补全正文 —— "
                "front-matter 与上方元数据仍然有效）" if empty else "（正文抽取为空）"), ""]
    return "\n".join(fm).encode("utf-8")


def build_index(day: str, rows: list, md_status: dict) -> str:
    """当日 _index.md（AI 读一天研报的入口）。行序：类别 → 机构 → 标题。"""
    d = iso_day(day)
    base = MD_ROOT / d[:4] / d
    base.mkdir(parents=True, exist_ok=True)
    n_md = sum(1 for st in md_status.values() if st == "ok")
    n_empty = sum(1 for st in md_status.values() if st == "empty")
    n_fail = sum(1 for st in md_status.values() if st == "fail")
    lines = ["# " + d + " 研报索引（" + str(len(rows)) + " 篇）", "",
             "markdown 已生成 " + str(n_md) + " / 共 " + str(len(rows)) + " 篇"
             + ("；无文本层 " + str(n_empty) + " 篇" if n_empty else "")
             + ("；**抽取失败 " + str(n_fail) + " 篇**" if n_fail else "") + "。", "",
             "| 类别 | 机构 | 代码 | 名称 | 评级 | 标题 | markdown |",
             "|:--|:--|:--|:--|:--|:--|:--|"]
    for r in sorted(rows, key=lambda x: (str(x.get("category") or ""), str(x.get("org_sname") or ""),
                                         str(x.get("title") or ""))):
        st = md_status.get(r.get("rep_id"))
        rid = r.get("rep_id")
        if st == "ok":
            link = "[" + str(rid) + "](" + str(rid) + ".md)"
        elif st == "empty":
            link = "[无文本层](" + str(rid) + ".md)"
        elif st == "fail":
            link = "抽取失败"
        else:
            link = "—"
        title = str(r.get("title") or "").replace("|", chr(92) + "|")
        org = str(r.get("org_sname") or "").replace("|", chr(92) + "|")
        name = str(r.get("stock_name") or "").replace("|", chr(92) + "|")
        lines.append("| " + str(r.get("category") or "") + " | " + org + " | "
                     + str(r.get("ts_code") or r.get("stock_code") or "") + " | " + name + " | "
                     + str(r.get("rating_name") or "") + " | " + title + " | " + link + " |")
    lines += ["", "上游源：东财研报中心 reportapi（code=* 全市场按日枚举）；PDF："
                  + PDF_TPL.format(info_code="<rep_id>"), ""]
    path = base / "_index.md"
    tmp = Path(str(path) + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)


def write_md(day: str, row: dict, body: str, engine: str, empty: bool = False) -> tuple:
    """原子写单篇 markdown（.tmp → os.replace），返回 (path, bytes, sha256)。"""
    base, path = md_paths(day, row["rep_id"])
    base.mkdir(parents=True, exist_ok=True)
    data = render_md(row, body, engine, empty=empty)
    tmp = Path(str(path) + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return str(path), len(data), hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- EdgeOne 反爬（纯函数）
def _brace_block(text: str, start: int) -> str:
    """从 `text[start] == '{'` 起取**括号配对**的对象/函数体（跳过字符串里的花括号）。

    为什么不能用 `re.search(r"var e=\\{(.*?)\\}", re.S)`：挑战页的 `e` 里有
    `dtzqS:function(a,n){return a+n}` —— 非贪婪正则在**函数体**的 `}` 处就截断，
    实测新变体会只取到 `WTKkN:67183,bOYDu:30` ⇒ 加数和算成 67213（真值 69506）。
    """
    depth, quote, esc = 0, "", False
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return ""


def _top_level_pairs(obj_body: str) -> list:
    """对象字面量 `{…}` 的**顶层** `key: value` 对（value 取到下一个顶层逗号）。"""
    body = obj_body[1:-1]
    out, cur, depth, quote, esc = [], [], 0, "", False
    for ch in body:
        if quote:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'`":
            quote = ch
            cur.append(ch)
        elif ch in "{[(":
            depth += 1
            cur.append(ch)
        elif ch in "}])":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    pairs = []
    for seg in out:
        k, sep, v = seg.partition(":")
        if sep:
            pairs.append((k.strip().strip("\"'"), v.strip()))
    return pairs


def _edgeone_addends(html: str) -> list:
    """挑战页里被求和的十进制加数：取 `var <name>={…}` 中**顶层数值属性最多**的那个对象。

    🔴 2026-11-11（DEF-20261111 研报批次）：源侧换挑战页变体，加数从 9 位变成 4~5 位
    （实测 `WTKkN:67183 + bOYDu:30 + wyeCN:2293 = 69506`），旧的 `\\d{6,}` 一个都抓不到
    ⇒ 解空 ⇒ 22:40~02:48 间 126 篇 PDF **全部** fail（每篇 45s）。故改为解析 `var e={…}`。
    两个实测变体都满足「顶层十进制常量 = 被求和的加数」：
      · 旧变体（2026-10-12）：A:897787281 / B:724639575 / C:34885945 ⇒ 1657312801
      · 新变体（2026-11-11）：WTKkN:67183 / bOYDu:30 / wyeCN:2293 ⇒ 69506
    假设边界：若将来 `e` 里出现**未被求和**的十进制常量，本解析会多算 —— 解错时源会**再次**
    返回挑战页（调用方验 %PDF 魔数 + `challenge_action` 换新会话兜底），不会把挑战页当 PDF 存。
    """
    best: list = []
    for m in re.finditer(r"\bvar\s+[A-Za-z_$][\w$]*\s*=\s*\{", html or ""):
        obj = _brace_block(html, m.end() - 1)
        if not obj:
            continue
        nums = [int(v) for _k, v in _top_level_pairs(obj) if re.fullmatch(r"\d+", v)]
        if len(nums) > len(best):
            best = nums
    return best


def edgeone_cookies(html: str) -> dict:
    """从 EdgeOne 挑战页解出 __tst_status / EO_Bot_Ssid（**纯函数，可离线单测**）。

    页面形如 `t=a[_0x649a("0x7")](t,<SID>)` + `var e={K1:<N1>,...,K3:<N3>,...}`；
    脚本最终 `document.cookie="__tst_status="+a(0)+"#;"` 与 `"+a(1)+";"`。

    口径（2026-11-11 更新）：
      - `EO_Bot_Ssid` = `(t,<SID>)` 里的 **SID 字面量**；
      - `__tst_status` = `var e={…}` 的**顶层十进制常量之和**（旧变体 1657312801 /
        新变体 69506；三个加数每次被拆成不同随机组合 ⇒ 必须现算，不能硬编码）；
      - 没有 `var e={…}` 的**老页面**回落到 `\\d{6,}` 减 SID（保持 2026-10-12 的口径）。

    调用方必须验 %PDF 魔数：解错时源会**再次**返回挑战页（200/application/pdf），
    只看状态码会把挑战页当 PDF 存下来。
    """
    m = re.search(r"\(t,\s*(\d+)\)", html or "")
    if not m:
        return {}
    sid = int(m.group(1))
    nums = [n for n in _edgeone_addends(html) if n != sid]
    if not nums:
        nums = sorted({int(x) for x in re.findall(r"\b\d{6,}\b", html or "")} - {sid})
    if not nums:
        return {}
    return {"__tst_status": str(sum(nums)) + "#", "EO_Bot_Ssid": str(sid)}


def challenge_action(html: str, prev: dict = None) -> tuple:
    """命中挑战页后的下一步（**纯函数，可离线单测**）：`("retry", cookie)` 或 `("new_session", {})`。

    为什么要有「换新会话」兜底（2026-11-11 实测）：源侧挑战页会换变体，变体可能解不出；
    而实测**新会话首请求**常直接回真 PDF。旧实现解不出就落在「非 PDF 响应」分支、用**同一个
    会话**反复重试 ⇒ 整批 md 全红。同一份 cookie 被**再次**挑战（`got == prev`）也视为无效
    ⇒ 换新会话，不在坏 token 上打转。
    """
    got = edgeone_cookies(html)
    if got and got != (prev or {}):
        return "retry", got
    return "new_session", {}


def is_challenge(content: bytes) -> bool:
    """响应是否 EdgeOne 挑战页（真 PDF 起手必为 %PDF-）。"""
    return content[:5] != b"%PDF-" and b"<script>" in content[:600]


# ---------------------------------------------------------------- 源侧「文本页」回退（2026-10-19）
#: 源侧对**部分**研报不返回 PDF，而是返回**同一篇研报的文本页**（实测三例：9,387B / 5,703B / 7,747B，
#: `Content-Type` 仍谎报 `application/pdf`，正文以 `【研究机构】…【内容摘要】…` 起手）。
#: 为什么必须处理：这类响应落在"非 PDF 且非挑战页"分支 ⇒ 旧代码记 `fail` 并**每轮重试**
#: ⇒ ① 一篇正文永久缺；② `研报日更` 每轮 rc=1；③ 整条研报链（r1→r2→r3）连续 8 轮 FAIL
#: （2026-10-14~10-18 实测）。**"永久坏件当成可重试"** 是 `.agents\docs\已知陷阱.md` 里
#: 同类形态的第三次（前两次：源静默改历史、判据跳过规则过粗）。
def looks_like_text_page(content: bytes) -> bool:
    """响应是否「源侧文本页」（用**结构化标记**认，不用长度/启发式）。

    🔴 判据在 2026-10-19 被实测**放宽过一次**（放宽的依据是证据，不是猜测）：
    第一版要求**同时**出现 `【研究机构】` 与 `【内容摘要】`，而源侧真实存在
    **没有 `【研究机构】`** 的文本页（实测 `AP202609221829754598`：9553 B，起手就是
    `【发布时间】`，含 `【内容摘要】`）。
    ⇒ 改为：**`【内容摘要】` 必须出现**（它是正文的标志），且**其余任一** `【字段】` 标记在场。
    仍然保守：不靠长度、不靠 Content-Type（源侧对这几类都写 `application/pdf`）。

    🔴 2026-11-05（DEF-20261103-08）：**编码不再只认 UTF-8**。源侧真实存在**GBK 文本页**
    （实测 `AP202610211830757877`：6,841 B，`Content-Type` 谎报 `application/pdf`，
    gb18030 解码后 `【研究机构】/【报告类型】/【标 题】/【发布时间】/【内容摘要】` 全在，
    而 utf-8 解码是整片乱码）。旧实现只 `decode("utf-8", errors="replace")` ⇒ 永远认不出
    ⇒ 落"非 PDF 非文本页"的 `fail` 分支并**每轮重试**（该篇让 research 连续 8 晚 rc=1）。
    ⇒ 现在走 `decode_text_page()`（utf-8 → gb18030，**按标记命中选编码**）。
    """
    if content[:5] == b"%PDF-":
        return False
    head, _enc = decode_text_page(content, limit=TEXT_PAGE_HEAD)
    head = _canon_marks(head)
    if "【内容摘要】" not in head:
        return False
    return any(k in head for k in TEXT_PAGE_COMPANIONS)


#: 「源侧文本页」的识别窗口（字节）。与旧实现一致（4000）—— 不为新编码改动窗口大小。
TEXT_PAGE_HEAD = 4000
#: 文本页候选编码，**按顺序**尝试；选中的判据是「命中结构化标记」而不是「解码不报错」
#: （`errors="replace"` 让任何编码都不报错 ⇒ 那种写法等于没有判据）。
TEXT_PAGE_ENCODINGS: tuple[str, ...] = ("utf-8", "gb18030")
#: 正文标志：出现它才可能是文本页。
TEXT_PAGE_BODY_MARK = "【内容摘要】"
#: 与正文标志**同时在场**的字段标记（任一即可）。
#: ⚠️ 源侧同一字段会有空格变体（实测 `【标 题】` / `【分 析 师】`）⇒ 先用 `_canon_marks` 去空白，
#: 所以这里只写规范形。
TEXT_PAGE_COMPANIONS: tuple[str, ...] = (
    "【研究机构】", "【发布时间】", "【标题】", "【行业类别】", "【分析师】", "【报告类型】")


def _canon_marks(s: str) -> str:
    """把 `【…】` 里字段名的空白去掉（`【标 题】`→`【标题】`、`【分 析 师】`→`【分析师】`）。

    这不是"放宽"：**是同一个字段**，源侧排版里把它拆成两半；不归一化就会因为排版差异
    漏认（实测 `AP202610211830757877` 的 GBK 文本页正是 `【标 题】` / `【分 析 师】`）。
    只动 `【…】` 内的空白，不动正文。
    """
    return re.sub(r"【\s*([^】]{1,12}?)\s*】",
                  lambda m: "【" + re.sub(r"\s+", "", m.group(1)) + "】", s)


def decode_text_page(content: bytes, *, limit: int | None = None) -> tuple[str, str]:
    """源侧响应 → `(文本, 编码名)`：**utf-8 → gb18030 依次尝试，按标记命中选编码**。

    为什么不能"哪个解码不报错就用哪个"：`bytes.decode(enc, errors="replace")` 对任意
    编码都不报错（乱码也是 str）⇒ 必须用**结构化标记命中**当判据，否则等于没判。
    返回值第二个元素给调用方写台账用（`rep_md_index` 的 note 里标出真实编码）。

    没有标记命中时**退回 utf-8**（保持旧行为：让上层继续按"非文本页"处理，而不是在这里
    猜一个编码把乱码当正文）。
    """
    blob = content if limit is None else content[:limit]
    first: tuple[str, str] | None = None
    for enc in TEXT_PAGE_ENCODINGS:
        try:
            txt = blob.decode(enc)
        except UnicodeDecodeError:
            txt = blob.decode(enc, errors="replace")
        if first is None:
            first = (txt, enc)
        if TEXT_PAGE_BODY_MARK in _canon_marks(txt):
            return txt, enc
    return first if first is not None else ("", "utf-8")


def looks_like_docx(content: bytes) -> bool:
    """响应是否 **DOCX**（zip 容器）。

    实测（2026-10-19）：源侧对个别研报返回 docx（`AP202609211829720217`：150,503 B，
    起手 `PK\\x03\\x04`，`Content-Type` 同样谎报 `application/pdf`）。
    只看签名是不够的 —— 必须**能真解析出正文**（`docx_to_text` 返回足够长的文本）才认，
    否则一个普通 zip 也会被当成研报。
    """
    return content[:4] == b"PK\x03\x04"


def docx_to_text(content: bytes) -> str:
    """从 DOCX 里抽纯文本（`word/document.xml` → 段落）。**只用标准库**（zipfile + re）。

    为什么不用 python-docx：本仓依赖面刻意收窄（`pyarrow`/`duckdb` 已是重依赖），
    而 docx 的正文就在 `word/document.xml` 的 `<w:t>` 里，用标准库 20 行就够，
    且**不引入新依赖**（引入新依赖会触发 Rust/venv 层面的连锁，收益不值）。
    抽不出内容 ⇒ 抛 `ValueError`，由调用方记 `fail`（**不静默产出空正文**）。
    """
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        name = next((n for n in z.namelist() if n.endswith("word/document.xml")), None)
        if name is None:
            raise ValueError("docx 里没有 word/document.xml（不是 Word 文档？）")
        xml = z.read(name).decode("utf-8", errors="replace")
    # 段落边界：</w:p> → 换行；<w:tab/> → 制表；<w:br/> → 换行。
    # ⚠️ 顺序很重要：先按**结构**加换行，再统一去标签 —— 反过来（只 `re.findall(<w:t>)` 再 join）
    #    会把所有段落**粘成一整句**（首版就这么写的，实测把 69,913 字压成一行）。
    xml = re.sub(r"<w:tab\s*/>", "\t", xml)
    xml = re.sub(r"<w:br\s*/>", "\n", xml)
    xml = re.sub(r"</w:p>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(a, b)
    text = re.sub(r"[ \t\u3000]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 50:
        raise ValueError("docx 正文太短（%d 字）—— 不是可用的研报正文" % len(text))
    return text


def text_page_to_md(content: bytes) -> str:
    """把「源侧文本页」转成可入库的 markdown（**保留全文**，只把 `【字段】` 行分开）。

    实现要点：**不重排、不提炼、不删原文** —— 源侧那份文本本身就是正文；任何"抽取式改写"
    都会让 md 与源不再逐字对应（本仓铁律：原始层 = 源原样字节，md 是对它的可读渲染）。

    🔴 2026-11-05（DEF-20261103-08）：解码走 `decode_text_page()`（utf-8 → gb18030）。
    旧实现固定 `decode("utf-8", errors="replace")` ⇒ 对 GBK 文本页**即使认出来也会渲染成
    整片乱码**（实测该篇 `text_page_to_md` 出 5,538 字乱码，源侧正文实际 3,597 字）。
    """
    raw, _enc = decode_text_page(content)
    raw = re.sub(r"<\s*script.*?</\s*script\s*>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<[^>]+>", " ", raw)                    # 去标签（源侧包了一层 HTML）
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">")):
        raw = raw.replace(a, b)
    text = re.sub(r"[ \t\u3000]+", " ", raw)
    # 把 `【X】` 标记前的空白收成换行（源侧常把多个字段挤在一行）
    text = re.sub(r"\s*(【[^】]{2,8}】)", r"\n\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def self_test() -> list:
    """离线自检（不联网）：类别/代码/评级/主题/markdown/cookie 解析。返回失败清单。"""
    bad = []

    def ck(name, got, want):
        if got != want:
            bad.append(name + ": got=" + repr(got) + " want=" + repr(want))

    ck("category.q0", category_of(0, 2, "002004001002"), "个股研报")
    ck("category.q1", category_of(1, 3, "002002003002"), "行业研报")
    ck("category.q2_chenhui", category_of(2, 4, "002003001", "晨会纪要"), "券商晨会")
    ck("category.q2_macro", category_of(2, 4, "002001001005004"), "宏观研究")
    ck("category.q2_strategy", category_of(2, 4, "002001002006008"), "策略报告")
    ck("category.q2_chenbao", category_of(2, 4, "002003002", "研究早观点"), "券商晨会")
    ck("category.q2_fallback", category_of(2, 4, "", "没见过的栏目"), "策略报告")
    ck("ts.sh", ts_code_of("600176", ""), "600176.SH")
    ck("ts.sz", ts_code_of("300673"), "300673.SZ")
    ck("ts.bj", ts_code_of("830799"), "830799.BJ")
    ck("rating_dir.first", rating_dir("买入", ""), "首次")
    ck("rating_dir.up", rating_dir("买入", "增持"), "上调")
    ck("rating_dir.down", rating_dir("中性", "买入"), "下调")
    ck("rating_dir.keep", rating_dir("买入", "买入"), "维持")
    ck("bucket", rating_bucket("增持"), "增持")
    ck("theme", "机器人" in themes_in("人形机器人丝杠专题"), True)
    ck("list_field", _s(["张三", "李四"]), "张三、李四")
    ck("ddl_cols.has_prev_date", "prev_date" in ddl_columns("rep_eps_revision"), True)
    ck("nan_yq", _yq(float("nan")), "''")
    ck("nan_clean", clean_row({"a": float("nan"), "b": 1.0})["a"], None)
    ck("qtype_inject", record_to_row({"infoCode": "Y", "_qtype": 1, "column": "002002003002"})["category"], "行业研报")
    ck("iso_day.iso", iso_day("2026-10-09"), "2026-10-09")
    ck("iso_day.compact", iso_day("20261009"), "2026-10-09")
    ck("md_paths.day", str(md_paths("2026-10-09", "AP1")[0]).endswith("2026\\2026-10-09"), True)
    ck("list_in_row", record_to_row({"infoCode": "X", "author": ["甲", "乙"]})["author"], "甲、乙")
    a = ('<script>var e={A:897787281,B:724639575,f:function(x,y){return x+y},C:34885945},'
         't=0;t=a[_0x649a("0x7")](t,1928986624)</script>')
    ck("cookie.a", edgeone_cookies(a), {"__tst_status": "1657312801#", "EO_Bot_Ssid": "1928986624"})
    b = (a.replace("897787281", "1124228829").replace("724639575", "336699185")
         .replace("34885945", "196384787").replace("1928986624", "3182821376"))
    ck("cookie.b", edgeone_cookies(b), {"__tst_status": "1657312801#", "EO_Bot_Ssid": "3182821376"})
    ck("cookie.none", edgeone_cookies("no challenge here"), {})

    # ── EdgeOne 挑战页**新变体**（2026-11-11；DEF-20261111 研报批次）─────────────────
    # 🔴 真样本 = 2026-11-11 02:44 抓到的 971 B 挑战页（原页 `工作区\数据运维\20261111\
    #    _challenge.html`）。此处**逐字**嵌入：加数是 4~5 位数（67183 / 30 / 2293），
    #    旧的 `\d{6,}` 求和只抓到 SID ⇒ 解空 ⇒ 整批 PDF 全 fail（22:40~02:48 实测 126 篇）。
    #    ⚠️ `e` 里含 `function(a,n){return a+n}`：非贪婪正则会在函数体的 `}` 处截断
    #    （只算到 67183+30=67213）⇒ 必须括号配对解析。
    # 🔴 能变红的回归：回退成 `\d{6,}` 求和 ⇒ new_variant 三条红；删掉括号配对 ⇒ addends 红。
    _new_challenge = (
        '<script>function a(a){function n(){for(var a={wQzOV:_0x649a("0x4"),iTyzs:function(a,n){retur'
        'n a+n}},n=a[_0x649a("0x5")][_0x649a("0x6")]("|"),e=0;;){switch(n[e++]){case"0":t+="EO_Bot_Ss'
        'id=";continue;case"1":return t;case"2":t+="";continue;case"3":t=a[_0x649a("0x7")](t,12209356'
        '80);continue;case"4":var t="";continue}break}}var e={WTKkN:67183,bOYDu:30,dtzqS:function(a,n'
        '){return a+n},wyeCN:2293,pCQRM:function(a){return a()}},t=0;return t+=e[_0x649a("0x0")],t+=e'
        '[_0x649a("0x1")],t=e[_0x649a("0x2")](t,e[_0x649a("0x3")]),[t,e[_0x649a("0x8")](n)][a]}var _0'
        'x49a6=["wyeCN","4|2|0|3|1","wQzOV","split","iTyzs","pCQRM","cookie","location.href=location.'
        'href.replace(/[?|&]tads/, \'\')","WTKkN","bOYDu","dtzqS"];(function(a,n){var e=function(n){for'
        '(;--n;)a.push(a.shift())};e(++n)})(_0x49a6,0x147);var _0x649a=function(a,n){a-=0;var e=_0x49'
        'a6[a];return e};document[_0x649a("0x9")]="__tst_status="+a(0)+"#;",document[_0x649a("0x9")]='
        'a(1)+";",setTimeout(_0x649a("0xa"),0x4b0);</script>'
    )
    ck("cookie.new_variant", edgeone_cookies(_new_challenge),
       {"__tst_status": "69506#", "EO_Bot_Ssid": "1220935680"})
    ck("cookie.new_variant.addends", sorted(_edgeone_addends(_new_challenge)), [30, 2293, 67183])
    ck("cookie.old_variant.addends", sorted(_edgeone_addends(a)), [34885945, 724639575, 897787281])
    ck("cookie.new_variant.action", challenge_action(_new_challenge),
       ("retry", {"__tst_status": "69506#", "EO_Bot_Ssid": "1220935680"}))
    ck("cookie.no_sid.action", challenge_action("<script>no sid here</script>"), ("new_session", {}))
    ck("cookie.same_action",
       challenge_action(_new_challenge, {"__tst_status": "69506#", "EO_Bot_Ssid": "1220935680"}),
       ("new_session", {}))
    ck("despace", normalize_text("C o m p a n y U p d a t e\nHello World 中文"), "CompanyUpdate\nHello World 中文")

    # ── 源侧「文本页」的编码回退（2026-11-05，DEF-20261103-08）─────────────────────
    # 🔴 这一组是**能变红的回归**：把 `decode_text_page` 改回"只 utf-8"
    #    （或把 `looks_like_text_page` 的 `decode_text_page` 换回 `content.decode("utf-8")`）
    #    ⇒ gbk.* 三条立刻红；把标记归一化 `_canon_marks` 删掉 ⇒ `spaced` 那条红。
    # 夹具是**真 GBK 字节**（不是"看起来像中文的 str"）：`【标 题】`/`【分 析 师】` 取源侧真实排版。
    _gbk_body = ("【研究机构】 中航证券\r\n【报告类型】 行业深度报告\r\n【标 题】 军工材料月报\r\n"
                 "【行业类别】 国防军工\r\n【分 析 师】 梁晨 张超\r\n"
                 "【发布时间】 2026-10-21 13:33:32\r\n【内容摘要】\r\n"
                 + "军工材料行情回顾：" * 12)
    _gbk = _gbk_body.encode("gb18030")
    ck("text_page.gbk.recognized", looks_like_text_page(_gbk), True)
    ck("text_page.gbk.encoding", decode_text_page(_gbk)[1], "gb18030")
    _md = text_page_to_md(_gbk)
    ck("text_page.gbk.md_mark", "【内容摘要】" in _md, True)
    ck("text_page.gbk.md_chinese", "军工材料行情回顾" in _md, True)
    ck("text_page.gbk.md_no_replacement_char", "\ufffd" in _md, False)
    ck("text_page.gbk.md_len_ratio", len(_md) < len(_gbk) * 1.2, True)   # 乱码会膨胀
    # 同一篇的 UTF-8 版本必须照旧认（不许回退逻辑把老路弄坏）
    _u8 = _gbk_body.encode("utf-8")
    ck("text_page.utf8.recognized", looks_like_text_page(_u8), True)
    ck("text_page.utf8.encoding", decode_text_page(_u8)[1], "utf-8")
    # 负例：真 PDF 永远不是文本页；没有【内容摘要】的乱文本也不是
    ck("text_page.pdf_never", looks_like_text_page(b"%PDF-1.7\r\n" + _gbk), False)
    ck("text_page.no_mark", looks_like_text_page("这是一段普通中文但没有结构化标记".encode("gb18030")), False)
    # 只有【内容摘要】、没有伴随字段 ⇒ 仍不认（保守边界不许被这次改动顺手放宽）
    ck("text_page.only_body_mark",
       looks_like_text_page("【内容摘要】\r\n正文正文".encode("gb18030")), False)
    # 空格变体归一（源侧真实排版）
    ck("text_page.spaced_mark", _canon_marks("【标 题】 x【分 析 师】 y"), "【标题】 x【分析师】 y")

    # ── 正文门槛 judge_body / body_chars（2026-11-07，R9b 误红 AP202611051831466516）──
    # 🔴 能变红的回归：把 `judge_body` 的门槛换成"非空白字符数" ⇒ `short_ok_32` 立刻红
    #    （库内真有 2 篇 ok 正文是非空白 32/47 ⇒ 换了就是静默丢正文）；
    #    把门槛从 50 改小 ⇒ `scan_stray` 红（14 个残留字符会被当正文）。
    ck("body.scan_stray", judge_body("1\n\n①②③④\n\n单击此处输入文字。")[:2], (True, 18))
    ck("body.empty", judge_body("")[:2], (True, 0))
    ck("body.short_ok_32",
       judge_body("本报讯 公司今日公告：拟以自有资金回购股份，用于员工持股计划或股权激励，"
                  "回购价格不超过董事会决议前三十个交易日均价的百分之一百五十。")[0], False)
    ck("body.exactly_49", judge_body("正" * 49)[:2], (True, 49))
    ck("body.exactly_50", judge_body("正" * 50)[:2], (False, 50))
    ck("body.chars_engine_stable", body_chars("1 \n \n\n \n ①②③④\n\n单击此处输入文字。"), 14)
    ck("body.chars_ignores_space", body_chars("abc  de\n\nf"), 6)
    # 假红防线（2026-11-07 `--r9-all` 实测 AP202608301828730505）：base64 样 ID 串不是正文。
    # 删掉 `prose_chars` 里的超长串过滤 ⇒ 本组前两条立刻红（64 个字符被当正文）。
    _id64 = "o5fKC7fPKuy40XJzL56PTyiWunYD6i/eTkrkgPq2TG1coiDAvHeFX0VlNb0AJTB/"
    ck("prose.id_token_not_body", prose_chars("\n\n\n" + _id64 + "\n\n\n"), 0)
    ck("prose.body_chars_would_count_it", body_chars(_id64), 64)
    ck("prose.scan_stray", prose_chars("1 \n \n\n \n ①②③④\n\n单击此处输入文字。"), 14)
    ck("prose.cjk_paragraph_kept", prose_chars("上半年冷库市场报告" * 20), 180)
    ck("prose.english_words_kept", prose_chars("the cold storage market grew 12 percent in the first half"), 47)

    data = render_md({"rep_id": "AP1", "pub_date": "2026-10-12", "title": "标题: 带冒号",
                      "org_sname": "某证券", "rating_name": "买入", "rating_dir": "首次",
                      "eps_this_year": 1.23}, "正文", "pdfium")
    txt = data.decode("utf-8")
    if "title: '标题: 带冒号'" not in txt or not txt.startswith("---\n"):
        bad.append("render_md: front-matter 形态不符")
    return bad


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2（本模块无参数面，`__main__` 只跑自检）。
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    if _here_q not in _sys_q.path:
        _sys_q.path.insert(0, _here_q)
    from _cli import guard_argv as _guard_q
    _guard_q((), __doc__, value_flags=(), command="研报规则", allow_positional=False)
    fails = self_test()
    print("研报规则 self-test:", "PASS" if not fails else "FAIL")
    for f in fails:
        print("  -", f)
    raise SystemExit(0 if not fails else 1)
