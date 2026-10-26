# -*- coding: utf-8 -*-
r"""ETF 域质检 —— 事实层 + **公司行为事件表**的可跑判据（2026-10-11 新增，已挂门禁）。

为什么需要：ETF 双视图下撮合走**原始价**，而 A 股事件表 D:/A-data/fact/xdxr 不含 ETF ⇒
份额折算/分红当日持仓市值凭空跳空（588200.SH 2026-07-21 原始价 −61.9%、真实 +14.3%；
8 只 ETF 组合 10.7 年少算约 130pct）。修复件是 `D:/A-data/fact/etf\etf_ca.parquet`
（`scripts\v2\落地\ETF公司行为.py` 从复权因子阶跃派生、ETF 日更收尾自动重建）。
但**事件表本身会静默过期**：日更没跑 / 重建失败 ⇒ 回测继续拿旧表算除权，没有任何告警。
本脚本把"过期"变成判据 —— 且**不能用 max(ex_date) 判**（折算/分红是稀疏事件，
最新事件可能几个月前），只能拿**构建时看到的输入水位**（侧车 etf_ca.meta.json 的
fact_max_date）与**当前事实层水位**比。

判据（rc=0 全过 / 1 有 FAIL / 2 bad_args / 3 内部错）：
  E1 事实层可读：最新交易日 / 行数 / 标的数
  **E1b 事实层新鲜度：事实层最新交易日 vs 交易日历「最后一个已收盘交易日」的交易日差
      ≤1 = OK / 2 = WARN / ≥3 = FAIL**（2026-10-26 新增，见下）
  E2 事件表存在（缺 ⇒ FAIL，给重建命令）
  E3 **新鲜度**：事件表构建水位之后事实层新增的交易日数 0~1 = OK / 2~5 = WARN / >5 = FAIL；
     侧车缺失 = FAIL（无法自证"表是按哪天的输入建的"）
  E4 结构：7 列契约 / (ts_code,ex_date) 唯一 / 金额非负 / ex_date 为 8 位数字
  E5 抽样一致性：抽 N 个事件，核对该日**确有一次复权因子阶跃**（|ratio−1| > 1e-3），命中率 ≥ 0.9

🔴 **为什么必须有 E1b（2026-10-26 00:45 质检实测）**：E1/E3 都是**自证式**判据 ——
E1 只问"能不能读"、E3 只比"侧车水位 vs 事实层水位"。当**两边一起停更**时它们互相印证为绿：
实测 ETF 事实层停在 **2026-10-19**（落后 4 个交易日）、而 ETF质检 **rc=0 全绿**，
同期 A 股主链已到 10-23。⇒ 必须有一条**与交易日历对表**的判据（缺陷单 DEF-20261026-02）。
阈值取 ≤1 放行是**故意的**：ETF 是 T+1、日线只用于收盘后研究，容忍"今天还没落"；
按**交易日**算而不是自然日，否则每周一/节后必假红（这类假红最后一定会被删掉）。

用法：
    %PY% scripts\v2\质检\ETF质检.py [--json] [--sample 20] [--self-test]
"""
from __future__ import annotations

import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

import duckdb

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
ETF_DAY = FACT_ROOT / "etf" / "etf_day"
CA = FACT_ROOT / "etf" / "etf_ca.parquet"
META = FACT_ROOT / "etf" / "etf_ca.meta.json"
GLOB = str(ETF_DAY / "*.parquet").replace("\\", "/")
COLS = ["ts_code", "ex_date", "category", "div_per_share", "send_per_share", "pei_per_share", "pei_price"]
REBUILD = r"%PY% scripts\v2\落地\ETF公司行为.py --json"


def classify(gap_days: int) -> str:
    """纯函数：事件表构建水位之后事实层新增的交易日数 → OK|WARN|FAIL（--self-test 直接覆盖）。"""
    if gap_days <= 1:
        return "OK"
    if gap_days <= 5:
        return "WARN"
    return "FAIL"


def classify_fresh(gap_tr: int) -> str:
    """纯函数：事实层落后「交易日历最后一个已收盘交易日」几个**交易日** → OK|WARN|FAIL。

    ≤1 = OK（放行"今天还没落"，ETF 是 T+1）/ **2 = WARN** / **≥3 = FAIL**。
    `--self-test` 直接覆盖本函数（含 0/1/2/3 边界），改阈值必先改那些用例。

    🔴 阈值与缺陷单 `DEF-20261026-02` 的验收口径**逐档对齐**（`>1 ⇒ WARN`、`>2 ⇒ FAIL`）：
    2026-10-26 首版写成 `≤3 = WARN`（=> 落后 3 个交易日仍只是告警），比验收口径**松一档** ——
    按验收原文收紧（变严，属自主权）：落后 3 个交易日 = 3 天没落数，必须判红。
    """
    if gap_tr <= 1:
        return "OK"
    if gap_tr == 2:
        return "WARN"
    return "FAIL"


def trading_gap(fact_max, today=None, days=None) -> tuple:
    """事实层最新交易日 → `(落后交易日数, 最近已收盘交易日)`；日历读不到 ⇒ `(None, None)`。

    "已收盘交易日" = **今天之前**的最后一个交易日（`d < today`）—— 今天的数据 15:00 之后才可能有，
    把它算进缺口会让每个交易日白天都报红（那是假红，最后一定被删）。
    `today` / `days` 只为自检注入（真跑时不传）。
    """
    if days is None:
        from 交易日历 import read_calendar, open_days      # 局部导入：本判据不可用时不拖垮整个域
        days = [datetime.strptime(d, "%Y%m%d").date() for d in open_days(read_calendar())]
    today = today or date.today()
    closed = [d for d in days if d < today]
    if not closed:
        return None, None
    last = closed[-1]
    gap = sum(1 for d in days if fact_max < d < today)
    return gap, last


def probe(sample: int = 20) -> dict:
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    out: dict = {"checks": [], "fail": 0, "warn": 0}

    def chk(name: str, ok: bool, detail: str = "", warn: bool = False) -> None:
        lvl = "OK" if ok else ("WARN" if warn else "FAIL")
        out["checks"].append({"name": name, "level": lvl, "detail": detail})
        if not ok and not warn:
            out["fail"] += 1
        if not ok and warn:
            out["warn"] += 1

    mx, rows, codes = con.execute(
        f"SELECT max(trade_date), count(*), count(DISTINCT ts_code) FROM read_parquet('{GLOB}')").fetchone()
    out["fact_max_date"] = str(mx)
    chk("E1 事实层可读（最新交易日/行数/标的数）", rows > 0,
        f"max={mx} rows={rows:,} codes={codes:,}")

    # 🔴 E1b（2026-10-26 新增，DEF-20261026-02）：**与交易日历对表** —— E1/E3 都是自证式判据，
    #    两个水位一起停更时恒绿（实测 ETF 停在 10-19、域 rc=0 全绿）。本判据是唯一"外部锚"。
    try:
        gap_tr, last_closed = trading_gap(mx)
        lvl = classify_fresh(int(gap_tr)) if gap_tr is not None else "FAIL"
        out["fresh_gap_trading_days"] = gap_tr
        out["last_closed_trading_day"] = str(last_closed)
        chk("E1b 事实层新鲜度（vs 交易日历最后一个已收盘交易日）", lvl != "FAIL",
            f"事实层={mx} 最近已收盘交易日={last_closed} 落后 {gap_tr} 个交易日 ⇒ {lvl}"
            + (f"；补数：%PY% scripts\\v2\\落地\\ETF日更.py --since <事实层次一交易日> --workers 8"
               if lvl != "OK" else "")
            if gap_tr is not None else "交易日历读不到 ⇒ 无法与外部锚对表（fail-closed）",
            warn=(lvl == "WARN"))
    except Exception as e:                                       # noqa: BLE001
        chk("E1b 事实层新鲜度（vs 交易日历最后一个已收盘交易日）", False,
            f"判据自身异常（不许静默当通过）：{type(e).__name__}: {e}")

    exists = CA.exists()
    chk("E2 公司行为事件表存在", exists, str(CA) if exists else f"缺失 ⇒ 重建：{REBUILD}")
    if not exists:
        con.close()
        return out

    meta = {}
    if META.exists():
        try:
            meta = json.loads(META.read_text(encoding="utf-8"))
        except Exception as e:                      # noqa: BLE001
            chk("E3 侧车元数据可解析", False, f"{type(e).__name__}: {e}")
    # 侧车的水位可能是 YYYYMMDD 或 YYYY-MM-DD（生产者写的是 date 的 str()）⇒ 归一后再切片
    fmd_raw = str(meta.get("fact_max_date") or "")
    fmd = fmd_raw.replace("-", "")
    out["meta_fact_max_date"] = fmd_raw
    if not fmd:
        chk("E3 事件表新鲜度（构建水位 vs 事实层）", False,
            f"侧车缺失/无水位 ⇒ 无法自证；重建：{REBUILD}")
    else:
        gap = con.execute(
            f"SELECT count(DISTINCT trade_date) FROM read_parquet('{GLOB}') "
            f"WHERE trade_date > DATE '{fmd[:4]}-{fmd[4:6]}-{fmd[6:]}'").fetchone()[0]
        lvl = classify(int(gap))
        out["gap_days"] = int(gap)
        chk("E3 事件表新鲜度（构建水位 vs 事实层）", lvl != "FAIL",
            f"构建水位={fmd} 事实层={mx} 新增交易日={gap} ⇒ {lvl}"
            + (f"；重建：{REBUILD}" if lvl != "OK" else ""), warn=(lvl == "WARN"))

    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{CA}')").fetchall()]
    chk("E4 列契约（与 A 股 xdxr 同构 7 列）", cols[:7] == COLS, f"cols={cols[:8]}")
    n, nc, nk = con.execute(
        f"SELECT count(*), count(DISTINCT ts_code), count(DISTINCT (ts_code, ex_date)) "
        f"FROM read_parquet('{CA}')").fetchone()
    chk("E4 唯一键 (ts_code, ex_date)", n == nk, f"rows={n:,} uniq={nk:,} codes={nc:,}")
    bad = con.execute(
        f"SELECT count(*) FROM read_parquet('{CA}') WHERE "
        f"NOT regexp_matches(ex_date, '^[0-9]{{8}}$') OR div_per_share < 0 "
        f"OR pei_per_share < 0 OR pei_price < 0 OR category IS NULL").fetchone()[0]
    chk("E4 值域（ex_date 8 位数字 / 金额非负 / category 非空）", bad == 0, f"越界行 {bad}")

    if sample > 0 and n > 0:
        pairs = con.execute(
            f"SELECT ts_code, ex_date FROM read_parquet('{CA}') USING SAMPLE {int(sample)} ROWS").fetchall()
        codes_s = sorted({p[0] for p in pairs})
        lit = ",".join("'" + c.replace("'", "''") + "'" for c in codes_s)
        f = con.execute(f"""
            WITH x AS (SELECT ts_code, trade_date, adj_factor,
                              lag(adj_factor) OVER (PARTITION BY ts_code ORDER BY trade_date) AS p
                       FROM read_parquet('{GLOB}') WHERE ts_code IN ({lit}))
            SELECT ts_code, strftime(trade_date, '%Y%m%d'), adj_factor / nullif(p, 0)
            FROM x WHERE p IS NOT NULL""").fetchall()
        ratio = {(c, d): r for c, d, r in f}
        hit = sum(1 for c, d in pairs
                  if ratio.get((c, d)) is not None and abs(float(ratio[(c, d)]) - 1.0) > 1e-3)
        rate = hit / max(len(pairs), 1)
        out["sample"] = {"n": len(pairs), "hit": hit, "rate": round(rate, 4)}
        chk("E5 抽样一致性（事件日确有复权因子阶跃）", rate >= 0.9,
            f"抽样 {len(pairs)} 命中 {hit}（{rate:.0%}）")
    con.close()
    return out


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("ETF质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ETF 域质检（事实层 + 公司行为事件表）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sample", type=int, default=20, help="E5 抽样条数（0 = 跳过）")
    ap.add_argument("--self-test", action="store_true", help="判据自检（能红）")
    a = ap.parse_args(argv)
    if a.self_test:
        cases = [(0, "OK"), (1, "OK"), (2, "WARN"), (5, "WARN"), (6, "FAIL"), (99, "FAIL")]
        bad = [(g, classify(g), want) for g, want in cases if classify(g) != want]
        # E1b 的两组：① 阈值纯函数；② trading_gap 的"交易日 vs 自然日"口径（周末不算缺口）
        fcases = [(0, "OK"), (1, "OK"), (2, "WARN"), (3, "FAIL"), (4, "FAIL"), (9, "FAIL")]
        bad += [("fresh", g, classify_fresh(g), want) for g, want in fcases
                if classify_fresh(g) != want]
        _days = [date(2026, 10, d) for d in (19, 20, 21, 22, 23, 26)]
        # ① 周五收盘后（10-23 数据已落）、今天是周一 10-26 02:00 ⇒ 缺口 0
        g1 = trading_gap(date(2026, 10, 23), today=date(2026, 10, 26), days=_days)
        # ② 同上但事实层停在 10-19 ⇒ 缺口 4（10-20..10-23）⇒ 必须判 FAIL（原事故现场）
        g2 = trading_gap(date(2026, 10, 19), today=date(2026, 10, 26), days=_days)
        # ③ **负例（假红检测）**：周六 10-24 跑、事实层到 10-23 ⇒ 缺口 **0**（按自然日算会得 1 ⇒ WARN）
        g3 = trading_gap(date(2026, 10, 23), today=date(2026, 10, 24), days=_days)
        # ④ **负例（缺陷单验收要求的"回退 2 个交易日必须判红"）**：事实层停在 10-21、今天 10-26
        #    ⇒ 缺口 2（10-22/10-23 没落）⇒ 判据必须**离开绿档**（按验收口径这一档是 WARN，
        #    `>2` 才 FAIL：非绿即可见，门禁「判读」列会带出 WARN）
        g4 = trading_gap(date(2026, 10, 21), today=date(2026, 10, 26), days=_days)
        # ⑤ 回退 3 个交易日（10-20）⇒ 必须 **FAIL**（收紧了原来"3 天仍只是 WARN"的松档）
        g5 = trading_gap(date(2026, 10, 20), today=date(2026, 10, 26), days=_days)
        for i, (got, want) in enumerate([(g1[0], 0), (g2[0], 4), (g3[0], 0),
                                         (g4[0], 2), (g5[0], 3)], start=1):
            if got != want:
                bad.append((f"trading_gap{i}", got, want))
        # 口径必须**三态可分**：非绿（WARN/FAIL）不许退化成 OK，也别把 WARN 当成 FAIL
        if classify_fresh(g4[0]) == "OK" or classify_fresh(g5[0]) != "FAIL":
            bad.append(("fresh-回退2/3档", classify_fresh(g4[0]), classify_fresh(g5[0])))
        print("判据自检：%s" % ("通过（原 6 档 + E1b 阈值 6 档 + 交易日口径 5 例 + 三态可分 1 例）"
                              if not bad else f"不通过 {bad}"))
        return 1 if bad else 0
    r = probe(sample=a.sample)
    ok = r["fail"] == 0
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "etf-qc", "data": r}, ensure_ascii=False))
    else:
        for c in r["checks"]:
            mark = {"OK": "✓", "WARN": "⚠", "FAIL": "✗"}[c["level"]]
            print(f"  {mark} {c['name']}  {c['detail']}")
        # ⚠️ 摘要行**不写 WARN 字样**：门禁的「判读」列按输出尾部 12 行里的 WARN/SKIP 判读，
        # 写 "WARN 0" 会让"零告警"被误判成有告警（长期误报会训练人忽略告警）。
        print("结论：%s（FAIL %d / 告警 %d）" % ("PASS" if ok else "FAIL", r["fail"], r["warn"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
