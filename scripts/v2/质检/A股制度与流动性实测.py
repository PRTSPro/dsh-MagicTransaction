# -*- coding: utf-8 -*-
r"""A股制度与流动性实测：用本机全量分钟数据实证交易制度约束与容量锚。

为什么要有这个脚本（本机实测 = 入库规范 R11 证据阶梯的最高一级）：
    知识库卡片里凡涉「涨跌停幅度 / 停牌 / 容量上限」的**具体数值**主张，都应以本机数据实测为准，
    不许凭记忆或转述。本脚本产出可复现数字，供 `15-量化通识\03-回测绩效` 的卡片引用。

测什么（A~E）：
    A 涨跌停边界：按板块统计「日最高（最低）相对前收盘」的极值分位与越界计数，
      检验主板 10% / 创业板·科创板 20% / 北交所 30% 的边界是否被制度性封住。
    B 风险警示簇切换：窗口跨 2026-07-06（沪深北交易所 2026 年修订《交易规则》施行日）时，
      用数据自身识别「当时被 5% 封住」的标的簇，看其后边界是否抬到 10%。
    C 一字板（不可成交）：最低价=涨停价（全天封板 ⇒ 买不进），反之最高价=跌停价（卖不出）。
    D 无成交（停牌/无交易）：交易日历开市、但该标的当日无任何分钟数据。
    E 成交额分布：按板块给日均成交额分位，作为容量估算（单标的下单额 ≤ 日均成交额 × 占比）的锚。

不测什么（诚实边界）：
    **T+1 无法从行情数据证实** —— 它是账户侧规则，不改变盘口。T+1 只能引官方规则原文，
    卡片里必须写清这一点，不许拿数据"证明" T+1。

口径与陷阱：
    · 涨跌停价 = 前收盘 × (1 ± 比例)，四舍五入至 0.01 元（《交易规则》3.3.13 / 3.3.19 口径）。
    · 前收盘必须走**复权口径**（adj_factor 相邻两日之比），否则除权除息日会被误判成越界。
    · 分钟 close 是**不复权**价：只用于日内相对关系，不用于跨日收益。
    · 一字板判定用「最低价 ≥ 涨停价」，是**保守下界**：真实不可成交还含"盘中破板但无对手盘"，
      故此比例是**下限**；ST 股若按板块幅度判会低估，需另按 5%/10% 口径复核。
    · 越界容差取一个最小变动单位（0.01 元 / 前收盘），避免低价股因 0.005 元舍入被判越界。

退出码：0 成功 / 2 参数或数据不可用 / 3 内部错误
用法：
    %PY% A股制度与流动性实测.py --起 2026-04-01 --止 2026-09-30
    %PY% A股制度与流动性实测.py --起 2025-01-01 --止 2025-12-31 --json
"""
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

import argparse                                              # noqa: E402
import glob                                                  # noqa: E402
import json                                                  # noqa: E402
import math                                                  # noqa: E402
import re                                                    # noqa: E402
import time                                                  # noqa: E402
from pathlib import Path                                     # noqa: E402

ROOT = Path(__file__).resolve().parents[3]                   # scripts\v2\质检\ → 仓库根
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
MIN1 = FACT_ROOT / "1min"
ADJ = FACT_ROOT / "adj_factor"
LISTED = ROOT / "元数据" / "全量标的_含退市.csv"
CAL = ROOT / "元数据" / "交易日历.csv"
STATE = ROOT / "_state" / "质检"
#: 板块 → 涨跌幅限制比例（普通股票；2026-07-06 起主板风险警示股亦为 10%）
BOARD_LIMIT = {"主板": 0.10, "创业板": 0.20, "科创板": 0.20, "北交所": 0.30}
ST_SWITCH = "2026-07-06"                                     # 2026 年修订《交易规则》施行日


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("A股制度与流动性实测")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)
    _LOG.info(m, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def files_for_window(start: str, end: str) -> list[str]:
    """窗口内的分钟数据文件（月分区 + 当月按日两种布局都认）。"""
    out = []
    for p in sorted(MIN1.iterdir()):
        if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}", p.name):     # 月分区
            if f"{p.name}-01" <= end and f"{p.name}-31" >= start:
                out += [str(f) for f in sorted(p.glob("*.parquet"))]
        elif p.is_file() and re.fullmatch(r"\d{4}-\d{2}-\d{2}\.parquet", p.name):  # 当月按日
            if start <= p.name[:10] <= end:
                out.append(str(p))
    return out


def board_of() -> dict[str, str]:
    import csv
    with open(LISTED, encoding="utf-8-sig") as f:
        return {r["ts_code"]: (r["market"] or "未知") for r in csv.DictReader(f)}


def expected_listed() -> "object":
    """每个自然日「应交易」的标的数（已上市且未退市）——用于识别无成交/停牌。"""
    import csv
    import datetime as dt
    rows = list(csv.DictReader(open(LISTED, encoding="utf-8-sig")))
    rec = []
    for r in rows:
        ld = (r["list_date"] or "").strip()
        dd = (r["delist_date"] or "").strip()
        rec.append((r["ts_code"],
                    dt.date(int(ld[:4]), int(ld[4:6]), int(ld[6:8])) if len(ld) == 8 else None,
                    dt.date(int(dd[:4]), int(dd[4:6]), int(dd[6:8])) if len(dd) == 8 else None))
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    # 🔴 中文旗标是**冻结契约**（`CLI词表.LEGACY_CJK`），英文别名是**纯加法**（`CLI词表.ALIASES`：
    #    `--起` ⇒ `--start`、`--止` ⇒ `--end`）。本脚本 argparse 直连、不走 `_cli.guard_argv`
    #    ⇒ 别名得自己加。`dest` 显式写死 = 下游读的 `a.起` / `a.止` **一个字都不许变**。
    ap.add_argument("--起", "--start", dest="起", required=True)
    ap.add_argument("--止", "--end", dest="止", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    files = files_for_window(a.起, a.止)
    if not files:
        log(f"窗口内无分钟数据：{a.起} ~ {a.止}")
        return 2
    log(f"窗口 {a.起} ~ {a.止}：{len(files)} 个分钟数据文件")

    import duckdb
    con = duckdb.connect()
    con.execute("PRAGMA threads=4")

    # ---- 日线聚合 + 复权前收盘 → 日内极值相对前收盘的收益率
    adj_glob = str(ADJ / "*.parquet")
    q = f"""
    WITH m AS (
      SELECT ts_code, CAST(trade_time AS DATE) AS d,
             max(high) AS hi, min(low) AS lo, arg_max(close, trade_time) AS cl,
             sum(vol) AS vol, sum(amount) AS amt
      FROM read_parquet({files!r})
      WHERE CAST(trade_time AS DATE) BETWEEN DATE '{a.起}' AND DATE '{a.止}'
      GROUP BY 1, 2
    ),
    a AS (
      SELECT ts_code, d, hi, lo, amt,
             lag(cl) OVER w AS pcl,                          -- ⚠️ 前收盘取「昨收」，不是昨高/昨低
             lag(adj_factor) OVER w AS paf, adj_factor AS af
      FROM (SELECT m.*, ad.adj_factor
            FROM m LEFT JOIN read_parquet('{adj_glob}') ad
              ON ad.ts_code = m.ts_code AND ad.trade_date = strftime(m.d, '%Y%m%d')) t
      WINDOW w AS (PARTITION BY ts_code ORDER BY d)
    ),
    r AS (
      SELECT ts_code, d, hi, lo, amt,
             CASE WHEN pcl > 0 THEN hi / (pcl * COALESCE(paf, af) / NULLIF(af, 0)) - 1 END AS r_hi,
             CASE WHEN pcl > 0 THEN lo / (pcl * COALESCE(paf, af) / NULLIF(af, 0)) - 1 END AS r_lo,
             pcl * COALESCE(paf, af) / NULLIF(af, 0) AS pclose
      FROM a
    )
    SELECT * FROM r WHERE pclose IS NOT NULL AND pclose > 0
    """
    t0 = time.time()
    df = con.execute(q).df()
    log(f"日聚合完成：{len(df):,} 个「标的×交易日」（{time.time() - t0:.0f}s）")
    bd = board_of()
    df["board"] = df["ts_code"].map(bd).fillna("未知")
    df["tol"] = 0.01 / df["pclose"]                          # 一个最小变动单位
    df["d"] = df["d"].astype(str)

    # ---- 无成交量额异常体检（数据质量，先于统计口径）
    #: 单只单日成交额超过 1000 亿元即物理上不可信（A 股极值为数百亿量级）
    AMT_CAP = 1e11
    bad = df[df["amt"] > AMT_CAP]
    data_quality = {"单只单日成交额_元_>1e11_条数": int(len(bad)),
                    "占比": float(len(bad) / len(df)) if len(df) else None,
                    "样例": [f"{r.ts_code} {r.d} {r.amt / 1e8:.0f}亿" for r in bad.head(5).itertuples()]}
    res: dict = {"窗口": [a.起, a.止], "标的日": int(len(df)), "数据质量": data_quality}
    if len(bad):
        log(f"⚠️ 检出成交额异常记录 {len(bad)} 条（最高 {bad['amt'].max() / 1e8:.0f} 亿元），容量统计改用分位数")

    # ---- A 板块边界
    board_rows = []
    for b, lim in BOARD_LIMIT.items():
        s = df[df["board"] == b]
        if s.empty:
            continue
        over = int(((s["r_hi"] > lim + s["tol"]) | (s["r_lo"] < -lim - s["tol"])).sum())
        #: 物理上不可能（超界限 2 倍）⇒ 除权口径/新股无限制/退市整理/脏数据嫌疑，不是制度越界
        absurd = int(((s["r_hi"] > 2 * lim) | (s["r_lo"] < -2 * lim)).sum())
        board_rows.append({
            "板块": b, "界限": lim, "样本数": int(len(s)),
            "日内最高_中位": float(s["r_hi"].median()), "日内最高_p999": float(s["r_hi"].quantile(0.999)),
            "日内最高_max": float(s["r_hi"].max()),
            "日内最低_p001": float(s["r_lo"].quantile(0.001)), "日内最低_min": float(s["r_lo"].min()),
            "越界数": over, "越界率": over / len(s), "极端异常数": absurd,
        })
    res["A_板块边界"] = board_rows

    # ---- C 一字板（全天封板 ⇒ 不可成交）
    lock = []
    for b, lim in BOARD_LIMIT.items():
        s = df[df["board"] == b]
        if s.empty:
            continue
        up = s["r_hi"] <= lim + s["tol"]                      # 只对有涨跌幅限制的股票日统计
        dn = s["r_lo"] >= -lim - s["tol"]
        lock.append({"板块": b, "样本数": int(up.sum()),
                     "一字涨停_占比": float((s["r_lo"][up] > lim - s["tol"][up]).mean()),
                     "一字跌停_占比": float((s["r_hi"][dn] < -lim + s["tol"][dn]).mean())})
    res["C_一字板"] = lock

    # ---- E 成交额分布（万元）：**剔除异常记录**后用分位数（均值/高分位会被脏数据带飞）
    amt = []
    clean = df[df["amt"] <= AMT_CAP]
    for b in BOARD_LIMIT:
        s = clean[clean["board"] == b]["amt"] / 1e4
        if s.empty:
            continue
        amt.append({"板块": b, "日均成交额_万元_p10": float(s.quantile(0.10)),
                    "p25": float(s.quantile(0.25)), "中位": float(s.median()),
                    "p75": float(s.quantile(0.75)),
                    "按中位1%可下单_万元": float(s.median()) * 0.01})
    res["E_成交额"] = amt

    # ---- B 5% 簇切换（数据自身识别，不依赖名称）
    # 识别口径必须**贴住上限**：切换前极值落在 4.8%~5.15% ⇒ 这些标的当时**恰好被 5% 封住**；
    # 若放宽成 4%~5%（第一版口径），会把"波动恰好在 4~5% 的普通股"混进来，结论就不锐利了。
    pre = df[df["d"] < ST_SWITCH]
    post = df[df["d"] >= ST_SWITCH]
    if not pre.empty and not post.empty:
        pe = pre.assign(x=pre[["r_hi", "r_lo"]].abs().max(axis=1)).groupby("ts_code")["x"].agg(["max", "size"])
        cohort = pe[(pe["size"] >= 10) & pe["max"].between(0.048, 0.0515)].index
        po = (post.assign(x=post[["r_hi", "r_lo"]].abs().max(axis=1))
              .groupby("ts_code")["x"].max().reindex(cohort).dropna())
        res["B_5%簇切换"] = {
            "识别口径": f"切换前（<{ST_SWITCH}）极值落在 4.8%~5.15%（贴 5% 上限）且 ≥10 个交易日",
            "识别簇大小": int(len(cohort)),
            "簇内标的示例": [str(x) for x in list(cohort)[:6]],
            "切换前_极值中位": float(pe.loc[cohort, "max"].median()) if len(cohort) else None,
            "切换后_极值中位": float(po.median()) if len(po) else None,
            # 旧 5% 上限下 |极值| 不可能超过 5%+舍入 ⇒ 超过 5.2% 即证明上限已抬升
            "切换后_突破旧5%上限_占比": float((po > 0.052).mean()) if len(po) else None,
            "切换后_极值≥9.5%_占比": float((po >= 0.095).mean()) if len(po) else None,
            "切换后_极值≤5.5%_占比": float((po <= 0.055).mean()) if len(po) else None,
        }

    # ---- D 无成交（停牌/无交易）：直接按分钟数据点标的，**不走 lag 口径**
    # （走 r 表会让窗口首日整体落空，实测踩过：首日无前收 ⇒ 该日"实有 0"、占比假 100%）
    import datetime as dt
    open_days = []
    for ln in open(CAL, encoding="utf-8-sig").read().splitlines()[1:]:
        c = ln.split(",")
        if len(c) >= 3 and c[2].strip() == "1" and a.起.replace("-", "") <= c[1].strip() <= a.止.replace("-", ""):
            open_days.append(c[1].strip())
    # ⚠️ 取 [:10]：itertuples 给的是 Timestamp，直接 str() 会带时分秒、永远匹配不上日期键
    seen = {str(r.d)[:10]: int(r.n) for r in con.execute(f"""
        SELECT CAST(trade_time AS DATE) AS d, count(DISTINCT ts_code) AS n
        FROM read_parquet({files!r})
        WHERE CAST(trade_time AS DATE) BETWEEN DATE '{a.起}' AND DATE '{a.止}'
        GROUP BY 1 ORDER BY 1""").df().itertuples()}
    rec = expected_listed()
    miss = []
    for day in sorted(open_days):
        dkey = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
        dtx = dt.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
        exp = sum(1 for _, ld, dd in rec if (ld is None or ld <= dtx) and (dd is None or dd >= dtx))
        got = seen.get(dkey, 0)
        if exp:
            miss.append({"日期": dkey, "应有": exp, "实有": got, "缺": exp - got,
                         "无成交占比": (exp - got) / exp})
    cov = [m["实有"] for m in miss]
    res["D_无成交"] = {
        "开市日数": len(miss),
        "日均无成交占比": (sum(m["无成交占比"] for m in miss) / len(miss)) if miss else None,
        "最大无成交占比": max((m["无成交占比"] for m in miss), default=None),
        "覆盖标的数_min": min(cov, default=None), "覆盖标的数_max": max(cov, default=None),
        "⚠️提示": "无成交占比含**数据覆盖缺口**（分钟库某日缺标的 ⇒ 会被计成『无成交』），"
                 "须对照 覆盖标的数_min/max 判断，不可直接当停牌率",
        "末 5 日": miss[-5:],
    }

    # ---- 落盘
    STATE.mkdir(parents=True, exist_ok=True)
    tag = f"{a.起}_{a.止}"
    (STATE / f"A股制度与流动性实测_{tag}.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# A股制度与流动性实测（{a.起} ~ {a.止}）", "",
          f"- 标的日样本：{res['标的日']:,}", "",
          "## A 涨跌停边界（相对前收盘，复权口径）", "",
          "| 板块 | 界限 | 日内最高 p99.9 | 日内最高 max | 日内最低 min | 越界数 | 越界率 | 极端异常数 |",
          "|:--|:--|:--|:--|:--|:--|:--|:--|"]
    for r in board_rows:
        md.append(f"| {r['板块']} | ±{r['界限']:.0%} | {r['日内最高_p999']:+.2%} | "
                  f"{r['日内最高_max']:+.2%} | {r['日内最低_min']:+.2%} | {r['越界数']} | "
                  f"{r['越界率']:.3%} | {r['极端异常数']} |")
    md += ["",
           "> 越界容差 = 一个最小变动单位（0.01 元 ÷ 前收盘），故低价股的 ±10.1% 属**舍入**、不算越界。",
           "> 「max / min」列的超限极值是**少量伪影**（新股上市前 5 日无涨跌幅限制、退市整理首日、"
           "除权口径差异、脏数据），见「极端异常数」列；越界率才是制度性指标。"]
    md += ["", "## C 一字板（全天封板 ⇒ 不可成交）", "", "| 板块 | 一字涨停占比 | 一字跌停占比 |", "|:--|:--|:--|"]
    for r in lock:
        md.append(f"| {r['板块']} | {r['一字涨停_占比']:.3%} | {r['一字跌停_占比']:.3%} |")
    md += ["", "## B 5% 簇切换（数据自身识别）", "", "```json",
           json.dumps(res.get("B_5%簇切换", {}), ensure_ascii=False, indent=2), "```",
           "", "## E 日均成交额（万元，已剔除异常记录）", "",
           "| 板块 | p10 | p25 | 中位 | p75 | 按中位 1% 可下单 |", "|:--|:--|:--|:--|:--|:--|"]
    for r in amt:
        md.append(f"| {r['板块']} | {r['日均成交额_万元_p10']:.0f} | {r['p25']:.0f} | {r['中位']:.0f} | "
                  f"{r['p75']:.0f} | {r['按中位1%可下单_万元']:.0f} 万元/只 |")
    md += ["", "## D 无成交（停牌/无交易）", "",
           f"- 开市 {res['D_无成交']['开市日数']} 日，日均无成交占比 "
           f"{res['D_无成交']['日均无成交占比']:.3%}，最高 {res['D_无成交']['最大无成交占比']:.3%}",
           f"- 覆盖标的数 {res['D_无成交']['覆盖标的数_min']} ~ {res['D_无成交']['覆盖标的数_max']}"
           "（⚠️ 该占比含**数据覆盖缺口**，不可直接当停牌率）",
           "", "## 数据质量", "", "```json",
           json.dumps(res["数据质量"], ensure_ascii=False, indent=2), "```"]
    (STATE / f"A股制度与流动性实测_{tag}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    log(f"已落盘 {STATE / f'A股制度与流动性实测_{tag}.md'}")

    print("\n".join(md), flush=True)
    if a.json:
        print(json.dumps({"schema": 1, "ok": True, "command": "A股制度与流动性实测", **res},
                         ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(_LOG.run(main))
    except SystemExit:                                           # 正常退出码不是错误
        raise
    except BaseException as e:                                   # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "A股制度与流动性实测",
                          "error": {"code": "error", "message": str(e)[:300]}}), flush=True)
        sys.exit(3)
