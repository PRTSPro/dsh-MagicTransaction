# -*- coding: utf-8 -*-
r"""
⑧d 落地_公告事件派生(ducklake_ann.ann_master → ducklake_fin.ann_forecast/ann_express/ann_disclosure)
====================================================================================================
**事实源唯一化**：公告的写入只有一个入口 `公告日更.py`（→ `ducklake_ann.ann_master`）；
本脚本把 `ann_master` 按标题规则**投影**成 fin 库的三张事件表，
使既有下游（`财务质检.py` T4 / `公告PDF归档.py` / `落地回归.py`）**契约零改动**。

为什么这么改（2026-10-05 实测）：
    · 旧 `财务公告流.py` 用巨潮**全文检索的 6 个关键词**取数，覆盖不到"藏在招股说明书/
      半年报里的预告"——2026 前三季度预告东财口径 50 家，关键词流只命中 4 家；
    · 关键词语义 = "标题含某词"，而现在事实层是**全量公告**（实测 2,238 条/日平日 ~
      6,537 条/日高峰），同一套规则投影到全量上，覆盖只多不少，且口径可对账；
    · 看 kpi：派生 → 恢复，都只依赖 ann_master（可重放），fin 三表不再有"独立历史"。

规则（与 `公告规则.py` 同源，与旧 KEYWORDS 一一对应）：
    业绩预告 → ann_forecast ｜ 业绩快报 → ann_express ｜ 四类定期报告 → ann_disclosure

⚠️ 覆盖门（fail-closed）：窗口内任一天在公告域**没有任何覆盖记录**（ann_master 无行且
   ann_import_log 无行）即 `rejected` rc=1 —— 否则 DELETE 窗口会把历史抹掉。
   确需强行派生传 `--允许缺日`（留痕，慎用）。

🕒 默认窗口（**2026-10-19 修：锚数据不锚钟**）：`--止` 缺省 = **min(今天, 公告域最后有覆盖的天)**。
   原先缺省是**墙钟今天** ⇒ derive 族 01:30 跑时窗口含**当天**（当天的 ⑧c 公告日更在 17:00 的
   ingest 族才跑）⇒ 覆盖门 rejected rc=1 ⇒ **整个 derive phase 判 FAIL**（2026-10-19 01:30
   首次真跑的实测：`_state\日更\机械_derive_20261019-013003.json` 的 `8d` rc=1）。
   公告域**完全没覆盖**时退回墙钟（让门照旧大声报错 = 不放宽）；显式 `--止` 永远优先。
   自检：`python 公告事件派生.py --self-test`（6 例纯函数 + 1 条**墙钟守卫反例**）。

用法:
    python 公告事件派生.py                          # 日更：上次成功日-1 ~ min(今天, 公告域最后覆盖日)
    python 公告事件派生.py --起 20260715 --止 20261003   # 指定窗口
    python 公告事件派生.py --起 20260715 --止 20260731 --验证   # 顺带与 tsh_* 冻结基线对账
    python 公告事件派生.py --json
退出码:0 成功 / 1 覆盖门拒绝或写后核对失败 / 2 bad_args
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--起", "--止", "--json", "--验证")
_KNOWN_SWITCHES = ("--允许缺日", "--self-test")

import json                                                      # noqa: E402
import os                                                        # noqa: E402
import time                                                      # noqa: E402
from datetime import datetime, timedelta                         # noqa: E402
from pathlib import Path                                         # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup                     # noqa: E402
from 公告规则 import (FORECAST_TITLE, NOISE, REGULAR_KEYS,       # noqa: E402
                      ftype_of, is_regular_report, parse_period)

ROOT = Path(r"E:\A-data")
STATE = ROOT / "_state" / "公告" / "事件派生_状态.json"
BASELINE_DATE = "20260101"

# 与旧 财务公告流.py 完全一致的表契约（下游消费端依赖）
TABLE_DDL = {
    "ann_forecast": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        ftype VARCHAR, is_correction BOOLEAN, title VARCHAR, pdf VARCHAR,
        fetched_at VARCHAR)""",
    "ann_express": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        is_correction BOOLEAN, title VARCHAR, pdf VARCHAR, fetched_at VARCHAR)""",
    "ann_disclosure": """(ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR,
        report_type VARCHAR, title VARCHAR, pdf VARCHAR, fetched_at VARCHAR)""",
}
TABLE_COLS = {
    "ann_forecast": ["ts_code", "ann_date", "end_date", "ftype", "is_correction",
                     "title", "pdf", "fetched_at"],
    "ann_express": ["ts_code", "ann_date", "end_date", "is_correction",
                    "title", "pdf", "fetched_at"],
    "ann_disclosure": ["ts_code", "ann_date", "end_date", "report_type",
                       "title", "pdf", "fetched_at"],
}


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("公告事件派生")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def _extra_cols(con, table: str, contract: list) -> list:
    """表里**契约之外**的列（实测 `ann_forecast` 有 5 个：早期 PDF 数值解析实验遗留）。

    🔴 2026-10-06 实测（差点静默丢数据）：投影**必须**用显式列 INSERT（位置式 `SELECT *`
    会 `Binder Error: table ann_forecast has 13 columns but 8 values were supplied`），
    于是**非契约列在窗口内被刷成 NULL**。用 lake 时间旅行取证：
    **v519（10-02）还有 606 行有值 → v520（10-03）起全空**（早于公告库迁移，但本脚本每次
    重写都会再刷一遍）。⇒ 重写前把它们存进临时表、写完按 `ts_code+ann_date+pdf` 回填。
    """
    actual = [r[0] for r in con.execute(
        f"SELECT column_name FROM duckdb_columns() WHERE table_name = '{table}' "
        f"ORDER BY column_index").fetchall()]
    return [c for c in actual if c not in contract]


def merge(con, table, df, ws, we):
    """窗口级「先删后插」+ **写后读回核对**。

    签名与错误文案与旧 `财务公告流.merge` 保持一致（`落地回归.py` C-1b 依赖
    `RuntimeError('ann_forecast 窗口 … 写后核对不符')` 这一判据）。
    """
    if df is None or df.empty:
        log(f"  {table}: 窗口 {ws}~{we} 无事件")
        return 0
    cols = TABLE_COLS[table]
    collist = ", ".join(cols)
    extra = _extra_cols(con, table, cols)
    con.register("ann_df", df)
    con.execute("BEGIN")
    if extra:
        # 先把非契约列搬进临时表：DELETE 会把它们一起删，而契约列 INSERT 带不回来。
        keep = ", ".join(["ts_code", "ann_date", "pdf"] + extra)
        con.execute(f"CREATE OR REPLACE TEMP TABLE _ann_keep AS "
                    f"SELECT {keep} FROM {table} WHERE ann_date BETWEEN ? AND ?", [ws, we])
    con.execute(f"DELETE FROM {table} WHERE ann_date BETWEEN ? AND ?", [ws, we])
    con.execute(f"INSERT INTO {table} ({collist}) SELECT {collist} FROM ann_df")
    if extra:
        sets = ", ".join(f"{c} = k.{c}" for c in extra)
        con.execute(f"""UPDATE {table} AS t SET {sets} FROM _ann_keep k
                        WHERE t.ts_code = k.ts_code AND t.ann_date = k.ann_date
                          AND t.pdf IS NOT DISTINCT FROM k.pdf""")
        con.execute("DROP TABLE IF EXISTS _ann_keep")
    con.execute("COMMIT")
    in_win = int(((df["ann_date"] >= ws) & (df["ann_date"] <= we)).sum())
    n_back = con.execute(
        f"SELECT COUNT(*) FROM {table} WHERE ann_date BETWEEN ? AND ?", [ws, we]).fetchone()[0]
    con.unregister("ann_df")
    if n_back != in_win:
        raise RuntimeError(
            f"{table} 窗口 {ws}~{we} 写后核对不符：应存 {in_win}、实存 {n_back}")
    if extra:
        n_extra = con.execute(
            f"SELECT COUNT({extra[0]}) FROM {table} WHERE ann_date BETWEEN ? AND ?",
            [ws, we]).fetchone()[0]
        log(f"  {table}: {ws}~{we} 写入 {len(df)} 事件（读回 {n_back}）；"
            f"搬运非契约列 {len(extra)} 个（其中 {extra[0]} 有值 {n_extra}）")
    else:
        log(f"  {table}: {ws}~{we} 写入 {len(df)} 事件（读回 {n_back}）")
    return len(df)


def write_all(con, parts: dict, ws: str, we: str) -> dict:
    """把投影结果写入 fin 三表（每表一次 DELETE+INSERT）。抽成函数便于回归测试直接调。"""
    counts = {}
    for t in TABLE_DDL:
        df = parts.get(t) if isinstance(parts, dict) else None
        counts[t] = merge(con, t, df, ws, we)
    return counts


def project(con_ann, ws, we) -> dict:
    """ann_master 窗口 → {表名: DataFrame}（纯投影，无写库）。"""
    import pandas as pd

    base = con_ann.execute(
        """SELECT ts_code, ann_date, sec_name, title, pdf_url AS pdf, fetched_at
           FROM ann.ann_master WHERE ann_date BETWEEN ? AND ?""", [ws, we]).fetchdf()
    if base.empty:
        return {t: None for t in TABLE_DDL}
    # 🔴 **补回「公司名：」前缀**（2026-10-05 实测）：全量接口把公司名放在 `secName` 字段、
    # `announcementTitle` 是裸标题；而旧口径用的全文检索接口把它拼进标题。
    # 实测 1,186/1,188（99.8%）满足 `旧标题 == sec_name || '：' || 裸标题` ⇒ 不补前缀的话，
    # fin 三表**每一行的 title 都会静默变样**（"契约不变"就名不副实）。
    # 前缀是**投影层的兼容产物**，`ann_master` 里保持裸标题（事实层不掺展示格式）。
    base["title"] = base["sec_name"].fillna("") + "：" + base["title"].fillna("")
    base = base[~base["title"].str.contains(NOISE, na=False)]

    # ① 业绩预告
    fc = base[base["title"].str.contains(FORECAST_TITLE, na=False)].copy()
    if not fc.empty:
        fc["end_date"] = fc["title"].map(lambda t: parse_period(t)[0])
        fc["ftype"] = fc["title"].map(ftype_of)
        fc["is_correction"] = fc["title"].str.contains("更正")
        fc = fc[TABLE_COLS["ann_forecast"]]

    # ② 业绩快报
    ex = base[base["title"].str.contains("业绩快报", na=False)].copy()
    if not ex.empty:
        ex["end_date"] = ex["title"].map(lambda t: parse_period(t)[0])
        ex["is_correction"] = ex["title"].str.contains("更正")
        ex = ex[TABLE_COLS["ann_express"]]

    # ③ 定期报告（四类）：🔴 不变量 ann_date > end_date，违反即丢弃（PIT 前视防线）
    dr = base[base["title"].map(is_regular_report)].copy()
    if not dr.empty:
        pe = dr["title"].map(parse_period)
        dr["end_date"] = pe.map(lambda x: x[0])
        dr["report_type"] = pe.map(lambda x: x[1])
        dr = dr[dr["end_date"].notna()]
        bad = dr["ann_date"].astype(str) <= dr["end_date"].astype(str)
        if bad.any():
            log(f"  ⚠️ 丢弃 {int(bad.sum())} 条「披露日 <= 报告期」的不可能行（例："
                f"{dr.loc[bad, 'title'].head(2).tolist()}）")
            dr = dr[~bad]
        dr = dr[TABLE_COLS["ann_disclosure"]]

    return {"ann_forecast": fc if not fc.empty else None,
            "ann_express": ex if not ex.empty else None,
            "ann_disclosure": dr if not dr.empty else None}


def coverage_gap(con_ann, ws, we) -> list:
    """返回窗口内"公告域**无可用覆盖**"的日期列表。

    🔴 2026-10-06 修（用户复查提出，最危险的一条）：原判据是"既不在 ann_master、
    **也不在** ann_import_log" ⇒ 某天若在账本里是 **`fail`**（跑了但一条没拿到），
    它被当成"已覆盖" ⇒ `write_all` 对该窗口 DELETE+INSERT ⇒ **该日原先存在于 fin 的事件
    被静默抹掉**（legacy 口径留下的行没法从 ann_master 复现），而 A5 只看到"fin 少了行"、
    `only_dv = 0` ⇒ **PASS，完全无声**。
    ⇒ 现要求"有覆盖" = 二者之一：
      ① 该日在 `ann_master` 里**真有行**；或
      ② 该日账本 **`ok` 且源声明 0 条**（`src_total=0`，即**合法空天**：周末/假期 —— 源确实
         什么也没发，`write_day` 正是这么记的）。
    `fail`（跑了但一条没拿到）与"账本缺失"一律算缺口 ⇒ 拒绝派生，不抹历史。
    """
    rows = con_ann.execute(
        """SELECT strftime(d, '%Y%m%d') AS day FROM (
               SELECT unnest(generate_series(CAST(? AS DATE), CAST(? AS DATE), INTERVAL 1 DAY)) AS d
           ) WHERE strftime(d, '%Y%m%d') NOT IN (SELECT DISTINCT ann_date FROM ann.ann_master)
                   AND strftime(d, '%Y%m%d') NOT IN (
                       SELECT ann_date FROM ann.ann_import_log
                       WHERE status = 'ok' AND COALESCE(src_total, 0) = 0)""",
        [f"{ws[:4]}-{ws[4:6]}-{ws[6:]}", f"{we[:4]}-{we[4:6]}-{we[6:]}"]).fetchall()
    return [r[0] for r in rows]


def verify_against_baseline(con_fin, ws, we) -> list:
    """与 tsh_* 冻结基线对账（公告日命中率）——沿用旧脚本的质量门口径。"""
    out = []
    for table, base in (("ann_forecast", "tsh_forecast"), ("ann_express", "tsh_express")):
        n, hit = con_fin.execute(f"""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM {base} t WHERE t.ts_code = d.ts_code AND t.ann_date = d.ann_date))
            FROM {table} d WHERE d.ann_date BETWEEN ? AND ?""", [ws, we]).fetchone()
        rate = hit / n if n else 0.0
        out.append({"table": table, "events": n, "hit": hit, "rate": round(rate, 4)})
        log(f"  [验证] {table}: {n} 事件，命中 {base} 公告日 {hit}（{rate:.0%}）")
    return out


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(STATE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def _shift(day: str, n: int) -> str:
    return (datetime.strptime(day, "%Y%m%d") + timedelta(days=n)).strftime("%Y%m%d")


def default_window(last_success, last_covered, today,
                   ws_explicit=None, we_explicit=None) -> tuple:
    """默认窗口（纯函数，可自检）：返回 `(ws, we, anchor)`。

    🔴 2026-10-19 修的真事故：`--止` 缺省曾是**墙钟今天** ⇒ derive 族在 01:30 跑时窗口末尾
    含**当天**，而当天的 ⑧c 公告日更要到 17:00（ingest 族）才跑 ⇒ `coverage_gap` 见到一天
    无覆盖 ⇒ `rejected rc=1` ⇒ **整个 derive phase 判 FAIL**（首次真跑实测，见模块 docstring）。
    口径：**终点锚数据不锚钟** —— `min(今天, 公告域最后有覆盖的天)`；
    `last_covered is None`（公告域一点覆盖都没有）⇒ 退回墙钟，**让覆盖门照旧大声报错**（不放宽）；
    显式 `--止` 永远优先（覆盖门照旧把关）。
    """
    ws = ws_explicit or _shift(last_success or BASELINE_DATE, -1)
    if we_explicit:
        return ws, we_explicit, "explicit"
    if last_covered is None:
        return ws, today, "clock(no-coverage)"
    return ws, min(today, last_covered), "data"


def last_covered_day(con_ann):
    """公告域**最后一条有覆盖**的日期（`YYYYMMDD` 字符串；无覆盖返回 None）。

    覆盖定义与 `coverage_gap` **同源**：`ann_master` 有行，或账本 `status='ok'` 且
    `src_total=0`（合法空天：周末/假期源确实什么也没发）。
    """
    row = con_ann.execute(
        """SELECT max(d) FROM (
               SELECT max(ann_date) AS d FROM ann.ann_master
               UNION ALL
               SELECT max(ann_date) AS d FROM ann.ann_import_log
               WHERE status = 'ok' AND COALESCE(src_total, 0) = 0
           )""").fetchone()
    return row[0] if row and row[0] else None


def self_test() -> int:
    """纯函数自检（不连库）。🔴 末条是**墙钟守卫**：把默认终点改回今天 ⇒ 必红。"""
    cases = [
        ("20261016", "20261018", "20261019", None, None,
         ("20261015", "20261018", "data"), "锚数据：窗口不含还没 ingest 的今天"),
        ("20261016", "20261018", "20261019", None, "20261019",
         ("20261015", "20261019", "explicit"), "显式 --止 优先（覆盖门照旧把关）"),
        ("20261016", None, "20261019", None, None,
         ("20261015", "20261019", "clock(no-coverage)"), "公告域无覆盖 ⇒ 退回墙钟让门报错"),
        ("20261016", "20261101", "20261019", None, None,
         ("20261015", "20261019", "data"), "覆盖日超前今天 ⇒ 取 min"),
        ("20260910", "20260910", "20261019", "20260901", None,
         ("20260901", "20260910", "data"), "显式 --起 + 锚数据"),
        (None, "20261018", "20261019", None, None,
         ("20251231", "20261018", "data"), "无状态 ⇒ 基线日 20260101 的前一天"),
    ]
    ok = 0
    for ls, lc, today, wse, wee, exp, why in cases:
        got = default_window(ls, lc, today, wse, wee)
        if tuple(got) == exp:
            ok += 1
        else:
            log(f"  ✗ {why}：期望 {exp} 实得 {tuple(got)}")
    bad = default_window("20261016", "20261018", "20261019")
    guard = bad[1] != "20261019"
    log(f"自检 {ok}/{len(cases)} 例" +
        ("，墙钟守卫 ✓（默认终点锚数据）" if guard
         else "，墙钟守卫 ✗（默认终点又回到墙钟今天了）"))
    return 0 if (ok == len(cases) and guard) else 1


def main() -> int:
    import duckdb
    argv = sys.argv
    as_json = "--json" in argv

    def emit(ok, data=None, code="", msg=""):
        if as_json:
            env = {"schema": 1, "ok": ok, "command": "公告事件派生"}
            env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
            print(json.dumps(env, ensure_ascii=False, default=str), flush=True)

    def val(flag, default=None):
        return argv[argv.index(flag) + 1] if flag in argv else default

    ws_exp, we_exp = val("--起"), val("--止")
    st = load_state()
    verify = "--验证" in argv
    allow_gap = "--允许缺日" in argv
    if "--self-test" in argv:
        return self_test()

    con_ann = duckdb.connect()
    con_ann.execute("SET threads=4")
    con_ann.execute("SET memory_limit='4GB'")
    lake_attach(con_ann, "ann", ro=True, use=False)

    # 🕒 默认终点**锚数据不锚钟**（显式 --止 时不查库，省一次扫描）
    last_cov = last_covered_day(con_ann) if we_exp is None else None
    ws, we, anchor = default_window(st.get("last_success"), last_cov,
                                    time.strftime("%Y%m%d"), ws_exp, we_exp)
    log(f"窗口口径：{anchor}｜公告域最后覆盖日 {last_cov or '（无覆盖）'}")
    if ws > we:
        log(f"bad_args: --起 {ws} 晚于 --止 {we}")
        emit(False, code="bad_args", msg="起晚于止")
        con_ann.close()
        return 2

    gaps = coverage_gap(con_ann, ws, we)
    if gaps and not allow_gap:
        msg = (f"窗口 {ws}~{we} 有 {len(gaps)} 天公告域无覆盖（例：{gaps[:5]}）——"
               f"先跑 公告日更.py；确要强行派生加 --允许缺日（会抹掉这些日的 fin 事件）")
        log("rejected: " + msg)
        emit(False, code="rejected", msg=msg)
        con_ann.close()
        return 1

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "fin", alias="fin2", ro=False)      # 写方：自动 USE fin2
    for t, ddl in TABLE_DDL.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {t} {ddl}")

    log(f"公告事件派生窗口 {ws}~{we}" + ("（对照 tsh_* 基线）" if verify else ""))
    try:
        parts = project(con_ann, ws, we)
        counts = write_all(con, parts, ws, we)
    except Exception as e:                                       # noqa: BLE001
        log(f"派生失败: {str(e)[:200]}")
        emit(False, code="derive_fail", msg=str(e)[:300])
        con.close()
        con_ann.close()
        return 1

    checks = verify_against_baseline(con, ws, we) if verify else []
    for t in TABLE_DDL:
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        log(f"  {t} 现状 {n:,} 行")
    con.close()
    con_ann.close()
    if not verify:                        # 验证模式不推进状态（与旧脚本同约定）
        st = load_state()
        st["last_success"] = max(st.get("last_success", BASELINE_DATE), we)
        st.setdefault("history", []).append(
            {"run": time.strftime("%Y-%m-%d %H:%M"), "window": [ws, we], "events": counts})
        st["history"] = st["history"][-60:]
        save_state(st)
    notify_backup()
    log("公告事件派生完成")
    emit(True, {"window": [ws, we], "events": counts, "verify": checks})
    return 0


if __name__ == "__main__":
    import os as _os_cli
    import sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS + _KNOWN_SWITCHES, __doc__,
                value_flags=("--起", "--止"), command="公告事件派生", allow_positional=False)
    sys.exit(_LOG.run(main))
