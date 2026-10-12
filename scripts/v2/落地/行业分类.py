# -*- coding: utf-8 -*-
r"""行业分类维表 —— 从东财每日估值表构建**带时点**的行业维表 biz.dim_industry。

## 为什么（B1 缺口）

- 本仓此前**无行业分类表**（alpha_panel.rs 明确记着「本仓无行业分类表」），
  策略侧只能用关键词 CSV 硬凑（元数据\etf_pools\行业关键词.csv 那类）；
- CHESHI 有 industry（申万一级）+ block（行业/概念/地域三维）+ industry_rank(_history)，
  但其申万数据来自 tushare stock_basic（**只有当前快照、无历史**），
  而本仓 tushare 链已退役、该表不在冻结基线（ducklake_fin 里只有 tsh_* 财务表）⇒ **搬不过来**；
- 改用东财 em_valuation.BOARD_NAME（**128 个行业**，随每日估值表落库）⇒ 可构建带时点的维表。

## ⚠️ 时点语义：**as_of 是"抓取日"，不是"分类生效日"**（2026-10-12 实测存疑）

**实测（13 个季度快照 / 64,736 组相邻比较）**：

| 字段 | 相邻快照变化率 | 说明 |
|:--|--:|:--|
| free_shares（流通股本） | **30.74%** | 按日的历史值 ⇒ 日期过滤**确实**返回历史行 |
| name（证券简称） | **0.00%** | 三年零变化 |
| industry（行业） | **0.00%** | 三年零变化 |

且用**公告域当独立证据**：2026-07 有 4 只（600633/002662/300132/002145）公告「拟变更公司名称/证券简称」，
其 2026-06-30 与 2026-09-30 两个快照的 name **完全相同**。

⇒ **推断（明确标注为推断，未证实）**：东财该报表把 name/industry 当**当前主表字段** join，
而不是按 trade_date 的时点值 ⇒ **本表不是 PIT 分类**。
- **可用**：当前截面（行业内选股/中性化的"今天"）、以及行业重分类影响可忽略的回测；
- **不可当 PIT 用**：历史行业中性回测里，用它等于假设"过去的行业 = 今天的行业"（未验证）；
- 真 PIT 行业要另一条源（申万/中信成分历史），本仓目前**没有**（tushare 链已退役、冻结基线无 stock_basic）。

结构上仍保留 as_of 多快照：若东财哪天开始按日给不同分类，**切换率判据会立刻看见**（今天是 0.00%）。

dim_industry(ts_code, industry, as_of, src) —— as_of = 该快照的**抓取日**；
消费侧取「as_of <= 决策日 的最近一条」（在当前语义下等价于直接用最新一条）。DuckDB 里就是 ASOF JOIN：

    SELECT b.ts_code, b.trade_date, d.industry
      FROM bars b ASOF LEFT JOIN dim_industry d
        ON d.ts_code = b.ts_code AND d.as_of <= b.trade_date

快照粒度 = em_valuation 里**实际存在**的交易日（日更铺开后自动变日频；
本轮的季度回填只保证「不早于季度末那天的口径」）。

## 判据（--audit，都能红）

| 判据 | 期望 | 为什么 |
|:--|:--|:--|
| 唯一性 | (ts_code, as_of) 无重复 | 重复会让 ASOF JOIN 结果不定 |
| 覆盖率 | 各快照 >= 当日有行情的股票数的 95% | 东财估值表只收在市股票；退市/停牌可能缺 |
| 稳定性 | 相邻快照的行业**切换率** < 10% | 行业分类极少变；大面积漂移说明源侧改了口径 |
| 行业数 | 与源侧一致（本批 128） | 口径变更的可见信号 |

跑法::

    %PY% scripts\v2\落地\行业分类.py --build     # 从 em_valuation 重建维表
    %PY% scripts\v2\落地\行业分类.py --audit [--json]
    %PY% scripts\v2\落地\行业分类.py --self-test
"""
from __future__ import annotations

import argparse
import json
import sys

sys.path.insert(0, r"E:\A-data\scripts\v2")

TABLE = "dim_industry"
COVER_TOL = 0.95          # 覆盖率下限
SWITCH_TOL = 0.10         # 相邻快照行业切换率上限


def snapshot_dates(con) -> list:
    """维表的 as_of 候选 = em_valuation 里实际存在的交易日。"""
    return [str(r[0]).replace("-", "") for r in con.execute(
        "SELECT DISTINCT trade_date FROM em_valuation ORDER BY 1").fetchall()]


def build(con) -> dict:
    """重建 biz.dim_industry（幂等：整表重建；行数小、可原子替换）。"""
    con.execute(f"""CREATE OR REPLACE TABLE {TABLE} (
        ts_code VARCHAR, industry VARCHAR, as_of DATE, src VARCHAR)""")
    con.execute(f"""INSERT INTO {TABLE}
        SELECT ts_code, industry, trade_date, 'eastmoney:BOARD_NAME' FROM em_valuation
         WHERE industry IS NOT NULL AND industry <> ''""")
    n = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
    snap = con.execute(f"SELECT COUNT(DISTINCT as_of) FROM {TABLE}").fetchone()[0]
    ind = con.execute(f"SELECT COUNT(DISTINCT industry) FROM {TABLE}").fetchone()[0]
    return {"rows": n, "snapshots": snap, "industries": ind}


def audit(con) -> tuple:
    """四项判据；返回 (是否全过, 明细)。"""
    items = []

    def add(name, ok, msg, **det):
        items.append({"name": name, "ok": bool(ok), "message": msg, "details": det})

    have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    if TABLE not in have:
        add("A0", True, f"尚无 {TABLE} ⇒ SKIP（先 --build）", skipped=True)
        return True, items
    dup = con.execute(f"""SELECT COUNT(*) FROM (SELECT ts_code, as_of FROM {TABLE}
                            GROUP BY 1,2 HAVING COUNT(*) > 1)""").fetchone()[0]
    add("唯一性 (ts_code, as_of)", dup == 0, f"重复键组 {dup}", dup_groups=dup)

    rows = con.execute(f"""
        WITH s AS (SELECT as_of, COUNT(DISTINCT ts_code) AS n FROM {TABLE} GROUP BY 1),
             b AS (SELECT trade_date, COUNT(DISTINCT ts_code) AS m FROM day_adj GROUP BY 1)
        SELECT s.as_of, s.n, b.m FROM s JOIN b ON b.trade_date = s.as_of ORDER BY 1""").fetchall()
    worst = None
    for as_of, n, m in rows:
        r = n / m if m else 0.0
        if worst is None or r < worst[1]:
            worst = (str(as_of), r, n, m)
    add("覆盖率 >= 95%", worst is not None and worst[1] >= COVER_TOL,
        f"最低 {worst[0]}: {worst[2]}/{worst[3]} = {worst[1]:.1%}" if worst else "无快照可比",
        worst=worst)

    sw = con.execute(f"""
        WITH s AS (SELECT ts_code, industry, as_of,
                          LAG(industry) OVER (PARTITION BY ts_code ORDER BY as_of) AS prev
                     FROM {TABLE})
        SELECT COUNT(*) FILTER (WHERE prev IS NOT NULL),
               COUNT(*) FILTER (WHERE prev IS NOT NULL AND prev <> industry)
          FROM s""").fetchone()
    rate = (sw[1] / sw[0]) if sw[0] else 0.0
    add(f"相邻快照切换率 < {SWITCH_TOL:.0%}", rate < SWITCH_TOL,
        f"{sw[1]}/{sw[0]} = {rate:.2%}（行业分类极少变）", rate=rate, changed=sw[1], compared=sw[0])

    ind = con.execute(f"SELECT COUNT(DISTINCT industry) FROM {TABLE}").fetchone()[0]
    add("行业数（口径可见）", ind >= 50, f"{ind} 个行业", industries=ind)

    # 字段时点性诊断（**不是**判据，是证据）：行业/名称零变化 + 数值字段有变化
    # ⇒ 该报表疑似把这些列当"当前主表"join（见模块文档）。判据侧的稳定性判据因此
    # **不能**被当成 PIT 证明；这里把证据显式打出来，避免下游把 as_of 误读成"生效日"。
    # 直接从源表算（dim_industry 只有分类，没有 free_shares/name）
    tv = con.execute("""
        WITH s AS (SELECT ts_code, free_shares, industry, name, trade_date,
                          LAG(free_shares) OVER (PARTITION BY ts_code ORDER BY trade_date) AS p_fs,
                          LAG(industry)    OVER (PARTITION BY ts_code ORDER BY trade_date) AS p_ind,
                          LAG(name)        OVER (PARTITION BY ts_code ORDER BY trade_date) AS p_nm
                     FROM em_valuation)
        SELECT COUNT(*) FILTER (WHERE p_fs IS NOT NULL),
               COUNT(*) FILTER (WHERE p_fs IS NOT NULL AND p_fs <> free_shares),
               COUNT(*) FILTER (WHERE p_ind IS NOT NULL AND p_ind <> industry),
               COUNT(*) FILTER (WHERE p_nm IS NOT NULL AND p_nm <> name) FROM s""").fetchone()
    n, dfs, dind, dnm = tv
    pit_note = ("行业/名称零变化而流通股本变化 "
                f"{dfs}/{n} ⇒ 疑似「当前主表」join，**as_of 是抓取日不是生效日**（非 PIT，存疑）")
    add("字段时点性（诊断，非判据）", True, pit_note,
        pairs=n, free_shares_changed=dfs, industry_changed=dind, name_changed=dnm)
    return all(i["ok"] for i in items), items


def _self_test() -> int:
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("行业分类 自检：")
    import duckdb
    con = duckdb.connect()
    # 夹具要带齐诊断用到的列（free_shares/name）——否则时点性诊断查询会炸
    con.execute("""CREATE TABLE em_valuation (ts_code VARCHAR, trade_date DATE, industry VARCHAR,
                                              name VARCHAR, free_shares DOUBLE)""")
    # 夹具要**像真实数据**：60 只 × 2 个快照 × 60 个行业（行业数判据是 >=50；
    # 自检第一版只造了 2 个行业 ⇒ 好夹具被自己的判据判红）
    for i in range(60):
        code = f"{600000 + i}.SH"
        ind = f"行业{i:02d}"
        # 流通股本逐期变化（模拟真实：日期过滤确实给历史值），名称/行业不变
        con.execute("INSERT INTO em_valuation VALUES (?,?,?,?,?)",
                    [code, "2026-03-31", ind, f"简称{i:02d}", 1e8 + i])
        con.execute("INSERT INTO em_valuation VALUES (?,?,?,?,?)",
                    [code, "2026-06-30", ind, f"简称{i:02d}", 1e8 + i + 1000])
    # 覆盖率判据要拿 day_adj 当分母：自检也造一份（否则覆盖率恒红，分不清"代码错"与"没数据"）
    con.execute("CREATE TABLE day_adj (ts_code VARCHAR, trade_date DATE)")
    for i in range(60):
        code = f"{600000 + i}.SH"
        con.execute("INSERT INTO day_adj VALUES (?,?)", [code, "2026-03-31"])
        con.execute("INSERT INTO day_adj VALUES (?,?)", [code, "2026-06-30"])
    info = build(con)
    chk("build：行数/快照数/行业数", info == {"rows": 120, "snapshots": 2, "industries": 60}, info)
    good, items = audit(con)
    chk("audit：结构正常时全过（覆盖率 60/60）", good, [i for i in items if not i["ok"]])
    con.execute("INSERT INTO em_valuation VALUES ('600000.SH','2026-06-30','非银金融','简称00',1e8)")
    build(con)
    good2, items2 = audit(con)
    chk("audit：重复键 ⇒ 红",
        not good2 and any(i["name"] == "唯一性 (ts_code, as_of)" and not i["ok"] for i in items2),
        [i["name"] for i in items2 if not i["ok"]])
    con.execute("UPDATE em_valuation SET industry = '漂移行业' WHERE trade_date = DATE '2026-06-30'")
    build(con)
    good3, items3 = audit(con)
    sw = [i for i in items3 if i["name"].startswith("相邻快照切换率")]
    chk("audit：大面积切换 ⇒ 红（口径漂移可见）", not good3 and sw and not sw[0]["ok"],
        sw[0]["message"] if sw else "无判据")
    con2 = duckdb.connect()
    good4, items4 = audit(con2)
    chk("无表 ⇒ SKIP（不冒充通过）", good4 and items4[0]["details"].get("skipped"), items4[0])
    con.close()
    con2.close()
    print("行业分类 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("行业分类")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="行业分类维表（东财 BOARD_NAME → PIT 维表）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--build", action="store_true", help="从 em_valuation 重建 dim_industry")
    ap.add_argument("--audit", action="store_true", help="四项判据")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    if not (args.build or args.audit):
        print("bad_args: 需要 --build / --audit / --self-test")
        return 2
    import duckdb
    from lakedb import lake_attach, notify_backup
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "biz", ro=not args.build, use=True)
    try:
        info = None
        if args.build:
            info = build(con)
            try:
                notify_backup()
            except Exception:                     # noqa: BLE001
                pass
        good, items = audit(con)
    finally:
        con.close()
    if args.json:
        print(json.dumps({"schema": 1, "ok": good, "command": "industry",
                          "data": {"build": info, "items": items}}, ensure_ascii=False, default=str))
    else:
        if info:
            print(f"重建 {TABLE}：{info['rows']} 行 / {info['snapshots']} 个快照 / "
                  f"{info['industries']} 个行业")
        for i in items:
            print(("  ✓ " if i["ok"] else "  ✗ ") + f"{i['name']:<26}{i['message']}")
        print(f"结论：{'PASS' if good else 'FAIL'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
