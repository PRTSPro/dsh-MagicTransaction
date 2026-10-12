# -*- coding: utf-8 -*-
"""
⑪ 落地_财务公告流【已退役 2026-10-05】
====================================================
⚠️ 退役原因：本脚本用「巨潮全文检索 6 个关键词」取公告事件，覆盖不到"藏在招股说明书/
半年报里的预告"（实测 2026 前三季度预告：东财口径 50 家、本脚本只命中 4 家）。
现公告事实源唯一化到 `ducklake_ann.ann_master`：
    公告日更.py（全量公告 → ducklake_ann）→ 公告事件派生.py（→ ducklake_fin 三表）
本脚本默认拒绝执行（rc=2），仅保留作**口径回溯**；确需按旧口径跑加 `--force-legacy`
（会覆盖 fin 三表，抹掉派生结果）。

原始说明（留档）：
免费源五表重建的基础设施。架构:tsh_* 冻结基线管历史(至 2026-09),
本管线管未来增量——按关键词拉巨潮全市场公告事件,解析后入 ann_* 表。

表:
    ann_forecast    业绩预告事件(ts_code, ann_date, end_date, ftype 预增/预减/...,
                    is_correction, title, pdf)→ 对应 tsh_forecast 的未来增量
    ann_express     业绩快报事件 → 对应 tsh_express
    ann_disclosure  定期报告披露事件(实际披露日=ann_date)→ 对应 tsh_disclosure_date
                    (⚠️ pre_date 预约日巨潮公告流拿不到,交易所预约接口待接)
    fina_audit / fina_mainbz 依赖年报 PDF 深度解析,缓建(见调研报告)

数值区间(净利润 min/max):标题通常不含,需 PDF 文本解析,后续版本接入。

用法:
    python 财务公告流.py                # 日更:上次成功日~今天(幂等,窗口内先删后插)
    python 财务公告流.py --起 20260919 --止 20260920   # 手工窗口
    python 财务公告流.py --验证 20260715 --止 20260731 # 回填历史窗口并对照冻结基线做质量门
"""
_KNOWN_FLAGS = ('--json', '--起', '--止', '--验证', '--force-legacy')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, re, sys, time, json
from datetime import datetime, timedelta

import requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
STATE = r"E:\A-data\_state\财务\公告流_状态.json"
BASELINE_DATE = "20260919"          # tsh_* 冻结基线日;免费增量从此日起
URL = "http://www.cninfo.com.cn/new/fulltextSearch/full"

KEYWORDS = {
    "业绩预告": "ann_forecast",
    "业绩快报": "ann_express",
    "第一季度报告": "ann_disclosure",
    "半年度报告": "ann_disclosure",
    "第三季度报告": "ann_disclosure",
    "年度报告": "ann_disclosure",
}
NOISE = re.compile(r"说明会|英文|取消了?|撤回")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "http://www.cninfo.com.cn/"})
_last_call = [0.0]


def throttle():
    wait = 1.0 - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务公告流")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def suffix(code: str) -> str:
    if code.startswith("92"):
        return "BJ"                     # 北交所新段 920xxx(先于 SH 9 开头判断)
    return "SH" if code.startswith(("6", "9")) else \
           ("BJ" if code.startswith(("4", "8")) else "SZ")


def ts_to_date(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000 + 8 * 3600).strftime("%Y%m%d")


def clean_title(t: str) -> str:
    return re.sub(r"</?em>", "", t or "").strip()


def parse_period(title: str):
    """标题 → 报告期 end_date:2026年半年度报告 → 20260630"""
    m = re.search(r"(20\d{2})年?(第[一二三四]季度|半年度|中期|年度)", title)
    if not m:
        return None, None
    y, kw = m.group(1), m.group(2)
    # 🔴 2026-10-05 review FIX-VERIFY-01：原分支只认 一/半/三，**「第二季度」落到 else 被标成
    # 「年报 20261231」**（实测 32 条违反行里 13 条是这一类）。二季度=0630、四季度=1231。
    if "一" in kw or "Q1" in kw:
        end = f"{y}0331"; name = "一季报"
    elif "二" in kw:
        end = f"{y}0630"; name = "半年报"
    elif "半" in kw or "中期" in kw:
        end = f"{y}0630"; name = "半年报"
    elif "三" in kw:
        end = f"{y}0930"; name = "三季报"
    elif "四" in kw:
        end = f"{y}1231"; name = "年报"
    else:
        end = f"{y}1231"; name = "年报"
    return end, name


def ftype_of(title: str):
    m = re.search(r"(扭亏为盈|预增|预减|扭亏|首亏|续盈|续亏|略增|略减)", title)
    return m.group(1) if m else None


def fetch_keyword(kw: str, ws: str, we: str):
    """拉一个关键词的日期窗口,返回事件行列表(多页翻页)"""
    rows, page = [], 1
    sdate = f"{ws[:4]}-{ws[4:6]}-{ws[6:]}"
    edate = f"{we[:4]}-{we[4:6]}-{we[6:]}"
    while True:
        throttle()
        r = SESSION.get(URL, params={
            "searchkey": kw, "sdate": sdate, "edate": edate,
            "isfulltext": "false", "sortName": "pubdate", "sortType": "desc",
            "pageNum": str(page), "pageSize": "30"}, timeout=20)
        d = r.json()
        anns = d.get("announcements") or []
        for a in anns:
            code = (a.get("secCode") or "").strip()
            title = clean_title(a.get("announcementTitle"))
            if not code or not title or NOISE.search(title):
                continue
            if len(code) != 6 or not code.isdigit():
                continue                     # 只收 A 股(6 位);巨潮混有港股 5 位码
            rows.append({
                "sec_code": code, "ts_code": f"{code}.{suffix(code)}",
                "ann_date": ts_to_date(a.get("announcementTime")),
                "title": title, "pdf": a.get("adjunctUrl") or "",
            })
        totalpage = int(d.get("totalpages") or 1)
        if page >= totalpage or not anns:
            break
        page += 1
    return rows


def build_df(kw, rows):
    import pandas as pd
    if not rows:
        return None
    df = pd.DataFrame(rows).drop_duplicates(subset=["sec_code", "ann_date", "title"])
    df["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if kw == "业绩预告":
        ft = df["title"].map(ftype_of)
        pp = df["title"].map(lambda t: parse_period(t)[0])
        df["end_date"] = pp
        df["ftype"] = ft
        df["is_correction"] = df["title"].str.contains("更正")
        return df[["ts_code", "ann_date", "end_date", "ftype", "is_correction",
                   "title", "pdf", "fetched_at"]]
    if kw == "业绩快报":
        df["end_date"] = df["title"].map(lambda t: parse_period(t)[0])
        df["is_correction"] = df["title"].str.contains("更正")
        return df[["ts_code", "ann_date", "end_date", "is_correction",
                   "title", "pdf", "fetched_at"]]
    # 定期报告:区分四类报表期
    pe = df["title"].map(parse_period)
    df["end_date"] = pe.map(lambda x: x[0])
    df["report_type"] = pe.map(lambda x: x[1])
    df = df[df["end_date"].notna()]
    # 🔴 2026-10-05 review FIX-VERIFY-01：**不变量 ann_date > end_date** —— 定期报告不可能在
    # 报告期结束之前披露。实测库内 32 条违反（全被标成「年报/end_date=20261231」，如
    # 20260917 的年报类标题出现在 2026 年度内的发行保荐书/中期报告上）。错行一旦接替
    # tsh_disclosure_date 就是 PIT 前视 ⇒ **一律丢弃并计数**（宁缺勿错）。
    _bad = df["ann_date"].astype(str) <= df["end_date"].astype(str)
    if _bad.any():
        log(f"  ⚠️ 丢弃 {int(_bad.sum())} 条「披露日 <= 报告期」的不可能行（例："
            f"{df.loc[_bad, 'title'].head(2).tolist()}）")
        df = df[~_bad]
    return df[["ts_code", "ann_date", "end_date", "report_type",
               "title", "pdf", "fetched_at"]]


TABLE_DDL = {
    "ann_forecast": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        ftype VARCHAR, is_correction BOOLEAN, title VARCHAR, pdf VARCHAR,
        fetched_at VARCHAR)""",
    "ann_express": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        is_correction BOOLEAN, title VARCHAR, pdf VARCHAR, fetched_at VARCHAR)""",
    "ann_disclosure": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        report_type VARCHAR, title VARCHAR, pdf VARCHAR, fetched_at VARCHAR)""",
}


# 各表本脚本负责写入的列(显式列名,与 build_df 的输出一一对应)
TABLE_COLS = {
    "ann_forecast": ["ts_code", "ann_date", "end_date", "ftype", "is_correction",
                     "title", "pdf", "fetched_at"],
    "ann_express": ["ts_code", "ann_date", "end_date", "is_correction",
                    "title", "pdf", "fetched_at"],
    "ann_disclosure": ["ts_code", "ann_date", "end_date", "report_type",
                       "title", "pdf", "fetched_at"],
}


def merge(con, table, df, ws, we):
    if df is None or df.empty:
        log(f"  {table}: 窗口 {ws}~{we} 无事件")
        return 0
    cols = TABLE_COLS[table]
    collist = ", ".join(cols)
    con.register("ann_df", df)
    con.execute("BEGIN")
    con.execute(f"DELETE FROM {table} WHERE ann_date BETWEEN ? AND ?", [ws, we])
    # 显式列名插入(2026-09-30 审计 P0):ann_forecast 在 lake 里的实际列比本脚本 DDL 多 5 列
    # (net_profit_min/max、p_change_min/max、parsed_at —— 早期 PDF 数值解析实验遗留,仍有历史数据)。
    # 位置式 INSERT ... SELECT * 会撞 "table ann_forecast has 13 columns but 8 values were supplied",
    # 且只在窗口内真有业绩预告事件时才触发(9-28 那次 events=0 侥幸跳过)。
    con.execute(f"INSERT INTO {table} ({collist}) SELECT {collist} FROM ann_df")
    con.execute("COMMIT")
    # 写后读回核对（2026-10-03 review C-1）：本表由多个关键词共写，旧实现逐关键词各删整窗，
    # 后写的把先写的删掉 —— 日志照打「写入 N」，库内实存却少（实测 20260715~20260731：
    # 状态文件声明 503、库内 304）。写库路径不能只信返回值（同 executemany 静默不落库的教训）。
    in_win = int(((df["ann_date"] >= ws) & (df["ann_date"] <= we)).sum())
    n_back = con.execute(
        f"SELECT COUNT(*) FROM {table} WHERE ann_date BETWEEN ? AND ?", [ws, we]).fetchone()[0]
    con.unregister("ann_df")
    if n_back != in_win:
        raise RuntimeError(
            f"{table} 窗口 {ws}~{we} 写后核对不符：应存 {in_win}、实存 {n_back}")
    log(f"  {table}: {ws}~{we} 写入 {len(df)} 事件（读回 {n_back}）")
    return len(df)


def run_window(con, ws, we, verify=False):
    """拉全关键词 → **按表合并** → 每表一次 DELETE+INSERT。

    🔴 2026-10-03 review C-1：ann_disclosure 由 4 个关键词共写（一季/半年/三季/年报），
    而 merge 是「删整窗 + 只插本关键词」⇒ 逐关键词调用会互相覆盖（后写的删掉先写的），
    且状态文件照常推进、丢失不可自愈。现改为先按表聚合再写一次。
    """
    import pandas as pd
    counts, order, by_table = {}, [], {}
    for kw, table in KEYWORDS.items():
        rows = fetch_keyword(kw, ws, we)
        df = build_df(kw, rows)
        if verify and table in ("ann_forecast", "ann_express"):
            # 质量门:对照冻结基线的公告日覆盖
            base_table = "tsh_forecast" if table == "ann_forecast" else "tsh_express"
            con.register("chk_df", df)
            hit = con.execute(f"""
                SELECT COUNT(*) FROM chk_df c
                WHERE EXISTS (SELECT 1 FROM {base_table} t
                              WHERE t.ts_code=c.ts_code AND t.ann_date=c.ann_date)""").fetchone()[0]
            con.unregister("chk_df")
            log(f"  [验证] {kw}: 事件 {len(df)},命中基线公告日 {hit} ({hit/max(len(df),1):.0%})")
        if table not in by_table:
            by_table[table] = []
            order.append(table)
        if df is not None and not df.empty:
            by_table[table].append(df)
    for table in order:
        dfs = by_table[table]
        merged = (pd.concat(dfs, ignore_index=True)
                  .drop_duplicates(subset=["ts_code", "ann_date", "title"])
                  if dfs else None)
        counts[table] = merge(con, table, merged, ws, we)
    return counts


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding="utf-8"))
    return {}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def main() -> int:
    import duckdb
    as_json = "--json" in sys.argv

    def emit(ok, data=None, code="", msg=""):
        if not as_json:
            return
        env = {"schema": 1, "ok": ok, "command": "财务公告流"}
        env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
        print(json.dumps(env, default=str), flush=True)

    # 🔴 2026-10-05 退役守卫：公告事件的事实源已唯一化到 `ducklake_ann.ann_master`
    # （公告日更.py 拉全量），fin 三表改由 `公告事件派生.py` 从 ann_master 投影。
    # 本脚本仍能跑，但它会**用自己的关键词口径覆盖 fin 三表** —— 与派生结果不一致，
    # 且覆盖不如图层（实测 2026 前三季度预告：东财口径 50 家，本脚本只命中 4 家）。
    # 故默认拒绝执行（rc=2），仅作口径回溯留档。
    if "--force-legacy" not in sys.argv:
        msg = ("bad_args: 本脚本已退役（2026-10-05）——公告事件请用 "
               "落地\\公告日更.py（全量 → ducklake_ann）+ 落地\\公告事件派生.py（→ ducklake_fin 三表）；"
               "确要按旧关键词口径覆盖 fin 三表，加 --force-legacy（会抹掉派生结果）")
        log(msg)
        emit(False, code="deprecated", msg=msg)
        return 2

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "fin", alias="fin2", ro=False)      # 写方：自动 USE fin2
    for t, ddl in TABLE_DDL.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {t} {ddl}")

    ws = sys.argv[sys.argv.index("--起") + 1] if "--起" in sys.argv else None
    we = sys.argv[sys.argv.index("--止") + 1] if "--止" in sys.argv else None
    verify = "--验证" in sys.argv
    if ws is None:
        st = load_state()
        last = st.get("last_success", BASELINE_DATE)
        ws = time.strftime("%Y%m%d", time.localtime(
            time.mktime(time.strptime(last, "%Y%m%d")) - 1 * 86400))
    we = we or time.strftime("%Y%m%d")
    log(f"公告流窗口 {ws}~{we}" + ("(验证模式,对照基线)" if verify else ""))

    try:
        counts = run_window(con, ws, we, verify)
    except Exception as e:
        log(f"公告流失败: {str(e)[:120]}")
        emit(False, code="fetch_fail", msg=f"窗口 {ws}~{we} 拉取失败: {str(e)[:200]}")
        con.close()
        return 1

    if not verify:                     # 验证模式不推进状态,避免污染日更窗口
        st = load_state()
        st["last_success"] = max(st.get("last_success", BASELINE_DATE), we)
        st.setdefault("history", []).append(
            {"run": time.strftime("%Y-%m-%d %H:%M"), "window": [ws, we],
             "events": counts})
        save_state(st)
    for t in TABLE_DDL:
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        log(f"{t} 现状 {n:,} 行")
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    log("公告流完成")
    emit(True, {"window": [ws, we], "events": counts, "verify": verify})
    return 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--起', '--止'), command='财务公告流',
                allow_positional=False)
    sys.exit(_LOG.run(main))
