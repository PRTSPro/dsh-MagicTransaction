# -*- coding: utf-8 -*-

r"""量级合理性判据（数据层）

## 为什么需要这一域（2026-10-12 深度审查 M-01）
现有 26 个门禁域的**数据判据全部是结构性的**（行数/主键/NULL/账本一致/日期边界），
**没有一条比对「量级」**。后果实测：2026-09-21 起科创板 688/689 的 vol 与 amount
在 1min 事实层被放大 **100 倍**、北交所 343 只**整块消失**，两条都是静默损坏，
而 T1~T10 / 健康检查 / 内容指纹 / 契约兼容性 / 门禁 26 域**全绿**。

本域补四类判据（都能红、都有自检）：
  M1 成交额/流通市值上界   —— 单日换手（按市值口径）> 100% 不可能
  M2 单标的成交额日比阶跃   —— 相邻交易日 amount 比 > 50x（或 < 1/50）即异常
  M3 横向覆盖骤减           —— 当日标的总数相对上一交易日下降 > 3%
  M4 量价自洽               —— amount / (vol × 原始价) 的中位数与超界占比

跑法::

    %PY% scripts\v2\质检\量级合理性.py --self-test      # 纯函数自检（不连库）
    %PY% scripts\v2\质检\量级合理性.py                  # 只读全量判据
    %PY% scripts\v2\质检\量级合理性.py --json           # 机器接口（envelope schema=1）
    %PY% scripts\v2\质检\量级合理性.py --days 60        # 只查最近 N 个交易日（缺省 90）
"""
from __future__ import annotations

# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠/⇒ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失。统一转 UTF-8（仓库统一口径）。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import math
import sys
from datetime import date as _date

JUDGES = ("M1 成交额市值比上界", "M2 日比阶跃", "M3 横向覆盖", "M4 量价自洽")

def j_m1_amt_over_mcap(rows, cap: float = 1.0, top: int = 5) -> dict:
    """M1：amount / free_mcap ≤ cap（100%）。rows = [(ts_code, d8, ratio)]"""
    bad = [r for r in rows if r[2] is not None and r[2] > cap]
    return {"id": "M1", "level": "FAIL" if bad else "PASS", "n": len(rows), "bad": len(bad),
            "worst": (max((r[2] for r in bad), default=None)),
            "examples": [f"{r[0]} {r[1]} {r[2]:.2f}" for r in bad[:top]],
            "why": f"成交额/流通市值 > {cap:.0%} 不可能（换手上界），命中 {len(bad)} 行" if bad
                   else f"{len(rows)} 行全部 ≤ {cap:.0%}"}

def j_m2_jump(rows, ratio: float = 50.0, floor_amt: float = 1e8, top: int = 5) -> dict:
    """M2：同标的相邻交易日 amount **向上**阶跃 > ratio（前一日起额 ≥ floor_amt 才算）。

    口径（2026-10-12 实跑校正）：**只判向上**。全量首跑时向下阶跃抓到 688602.SH 2026-09-18
    "x0.0"，实为停牌/极端缩量后的**合法**小额——判据在合法数据上失败会训练人忽略告警。
    向下只在「当日仍 ≥ floor_amt/10」时才可疑（真·数据丢失通常不会同时把量打到近零）。
    rows = [(ts_code, d8, cur_amt, prev_amt)]"""
    bad = [r for r in rows
           if r[2] and r[3] and r[3] >= floor_amt
           and (r[2] / r[3] > ratio or (r[3] / r[2] > ratio and r[2] >= floor_amt * 0.1))]
    return {"id": "M2", "level": "FAIL" if bad else "PASS", "n": len(rows), "bad": len(bad),
            "worst": (max((max(r[2] / r[3], r[3] / r[2]) for r in bad), default=None)),
            "examples": [f"{r[0]} {r[1]} x{r[2] / r[3]:.1f}" for r in bad[:top]],
            "why": f"单标的成交额日比 > {ratio:g}x：{len(bad)} 例" if bad else f"{len(rows)} 例无阶跃"}


def j_m3_coverage(rows, drop: float = 0.03, top: int = 5) -> dict:
    """M3：当日标的总数相对上一交易日下降 > drop（横向覆盖骤减）。
    rows = [(d8, n_codes)] 按日期升序 —— 北交所整块消失（5,550→5,207 = −6.2%）即由此抓出。"""
    bad = []
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1][1], rows[i][1]
        if prev and cur < prev * (1 - drop):
            bad.append((rows[i][0], cur, prev, 1 - cur / prev))
    return {"id": "M3", "level": "FAIL" if bad else "PASS", "n": len(rows), "bad": len(bad),
            "worst": (max((b[3] for b in bad), default=None)),
            "examples": [f"{b[0]} {b[2]}→{b[1]} (−{b[3]:.1%})" for b in bad[:top]],
            "why": f"标的总数骤减 > {drop:.0%}：{len(bad)} 天" if bad else f"{len(rows)} 天覆盖稳定"}


def j_m4_price_consistency(rows, lo: float = 0.5, hi: float = 2.0, tol: float = 0.02) -> dict:
    """M4：逐标的 amount /(vol × 原始价) 应≈1（VWAP 与收盘价同量级）。
    rows = [(ts_code, d8, ratio)] —— 单边错 100 倍时该比值会变成 ~0.01 或 ~100。"""
    vals = sorted(r[2] for r in rows if r[2] and r[2] > 0)
    if not vals:
        return {"id": "M4", "level": "SKIP", "n": 0, "bad": 0, "why": "无可用行"}
    med = vals[len(vals) // 2]
    bad = [r for r in rows if r[2] and (r[2] < lo or r[2] > hi)]
    frac = len(bad) / max(1, len(rows))
    lvl = "FAIL" if (frac > tol or med < lo or med > hi) else "PASS"
    return {"id": "M4", "level": lvl, "n": len(rows), "bad": len(bad), "median": round(med, 4),
            "bad_frac": round(frac, 4),
            "examples": [f"{r[0]} {r[1]} {r[2]:.3f}" for r in bad[:5]],
            "why": (f"量价不自洽：中位比 {med:.3f}、超界占比 {frac:.1%}（阈值 {tol:.0%}）"
                    if lvl == "FAIL" else f"中位比 {med:.3f}、超界 {frac:.1%} 在容差内")}


# ══════════════════════════════════════════════════════════════════
# 只读数据侧（biz lake）
# ══════════════════════════════════════════════════════════════════

def collect(days: int = 90):
    import duckdb
    sys.path.insert(0, r"E:\A-data\scripts\v2")
    from lakedb import lake_attach
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "biz", ro=True, use=True)
    maxd = con.execute("SELECT MAX(trade_date) FROM day_adj").fetchone()[0]
    lo = con.execute("SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM day_adj "
                     "ORDER BY trade_date DESC LIMIT ?)", [days]).fetchone()[0]

    m1 = con.execute("""
        SELECT d.ts_code, CAST(d.trade_date AS VARCHAR), d.amount / NULLIF(v.free_mcap, 0)
          FROM day_adj d JOIN em_valuation v
            ON v.ts_code = d.ts_code AND v.trade_date = d.trade_date
         WHERE v.free_mcap > 0 AND d.amount > 0 AND d.trade_date >= CAST(? AS DATE)""", [lo]).fetchall()
    m1 = [(a, b, float(c)) for a, b, c in m1]

    m2 = con.execute("""
        WITH x AS (SELECT ts_code, trade_date, amount,
                          lag(amount) OVER (PARTITION BY ts_code ORDER BY trade_date) AS prev
                     FROM day_adj WHERE trade_date >= CAST(? AS DATE))
        SELECT ts_code, CAST(trade_date AS VARCHAR), amount, prev FROM x WHERE prev IS NOT NULL""",
        [lo]).fetchall()
    m2 = [(a, b, float(c), float(d)) for a, b, c, d in m2]

    m3 = [(str(r[0]), int(r[1])) for r in con.execute("""
        SELECT trade_date, COUNT(DISTINCT ts_code) FROM day_adj
         WHERE trade_date >= CAST(? AS DATE) GROUP BY 1 ORDER BY 1""", [lo]).fetchall()]

    m4 = con.execute("""
        SELECT d.ts_code, CAST(d.trade_date AS VARCHAR),
               d.amount / NULLIF(d.vol * (d.close / NULLIF(f.adj_factor, 0)), 0)
          FROM day_adj d LEFT JOIN raw_adj_factor f
            ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date, '%Y%m%d')
         WHERE d.vol > 0 AND d.amount > 0 AND d.close > 0 AND d.trade_date >= CAST(? AS DATE)""",
        [lo]).fetchall()
    m4 = [(a, b, float(c)) for a, b, c in m4 if c is not None]
    con.close()
    return {"window": [str(lo), str(maxd)], "rows": {"M1": m1, "M2": m2, "M3": m3, "M4": m4}}


#: 例外登记（**已知且已接受**的缺口）：键 = "判据:模式"，值 = 理由。
#: 为什么不静默忽略：判据仍报出来（level 降为 WARN 并标 known），只是不再让门禁变红——
#: 与"数据层锚点/对拍例外登记"同口径（见 .agents\docs\对拍规范.md）。
KNOWN: dict[str, str] = {
    "M3:2026-09-21": "北交所 343 只自该日起从分钟通道消失（腾讯不覆盖 BJ，日更 ① 步无法补）；"
                     "历史 09-21~10-09 的 BJ 分钟数据本机取不到 ⇒ 已登记为已知缺口，待接 BJ 源后消除",
}


def _apply_known(judges: list) -> list:
    for j in judges:
        hits = [e for e in j.get("examples", [])]
        keys = [k for k in KNOWN if k.startswith(j["id"] + ":")
                and any(k.split(":", 1)[1][-8:] in e or k.split(":", 1)[1] in e for e in hits)]
        if keys and j["level"] == "FAIL":
            j["level"] = "WARN"
            j["known"] = [{"key": k, "why": KNOWN[k]} for k in keys]
            j["why"] += "｜⚠ 已登记例外：" + "；".join(KNOWN[k] for k in keys)
    return judges


def run(days: int = 90) -> dict:
    data = collect(days)
    r = data["rows"]
    judges = _apply_known([j_m1_amt_over_mcap(r["M1"]), j_m2_jump(r["M2"]),
                           j_m3_coverage(r["M3"]), j_m4_price_consistency(r["M4"])])
    fails = [j for j in judges if j["level"] == "FAIL"]
    return {"schema": 1, "ok": not fails, "command": "量级合理性",
            "window": data["window"],
            "data": {"judges": judges, "n_fail": len(fails)},
            "why": ("判读：FAIL " + str(len(fails)) + " 项（" +
                    "；".join(j["id"] for j in fails) + "）" if fails else "判读：PASS（4 项判据全过）")}


def _self_test() -> int:
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("量级合理性 自检：")
    # M1：注入一条 231% 的科创板行（2026-10-09 事故真值）
    r1 = j_m1_amt_over_mcap([("600519.SH", "20261009", 0.015), ("688806.SH", "20261009", 2.3128)])
    chk("M1 抓到 231% 的成交额/流通市值", r1["level"] == "FAIL" and r1["bad"] == 1, r1)
    chk("M1 正常值不误报", j_m1_amt_over_mcap([("600519.SH", "20261009", 0.015)])["level"] == "PASS")
    # M2：注入 09-21 的 96.8x 阶跃
    r2 = j_m2_jump([("688806.SH", "20260921", 3.5005e8 * 100, 3.5005e8),
                    ("600519.SH", "20260921", 4.5e9, 4.4e9)])
    chk("M2 抓到 100x 阶跃", r2["level"] == "FAIL" and r2["bad"] == 1, r2)
    chk("M2 小额噪声不误报（<1 亿不判）",
        j_m2_jump([("X.SZ", "20260921", 2e6, 1e4)])["level"] == "PASS")
    # 实跑校正：停牌/极端缩量后的合法小额（当日近零）不得判为异常
    chk("M2 向下阶跃但当日近零（停牌复牌型）不误报",
        j_m2_jump([("688602.SH", "20260918", 1e5, 5e8)])["level"] == "PASS")
    chk("M2 向下阶跃且当日仍有量 ⇒ 仍判异常",
        j_m2_jump([("X.SH", "20260918", 5e7, 5e9)])["level"] == "FAIL")
    # M3：北交所消失 5,550 → 5,207
    r3 = j_m3_coverage([("20260918", 5550), ("20260921", 5207)])
    chk("M3 抓到覆盖骤减（5550→5207）", r3["level"] == "FAIL" and r3["bad"] == 1, r3)
    chk("M3 正常波动不误报", j_m3_coverage([("20260917", 5545), ("20260918", 5550)])["level"] == "PASS")
    # M4：单边 100 倍（amount 放大而 vol 未变 ⇒ 比值 100）。容差 2% ⇒ 注入 5% 才该红
    r4 = j_m4_price_consistency([("A.SH", "d", 1.0)] * 95 + [("B.SH", "d", 100.0)] * 5)
    chk("M4 抓到量价不自洽（超界 5% > 容差 2% ⇒ FAIL）", r4["level"] == "FAIL", r4)
    chk("M4 容差内不误报（超界 1% < 2%）",
        j_m4_price_consistency([("A.SH", "d", 1.0)] * 99 + [("B.SH", "d", 100.0)])["level"] == "PASS")
    chk("M4 正常（VWAP/close 0.9~1.1）不误报",
        j_m4_price_consistency([("A.SH", "d", 0.95 + i * 0.001) for i in range(100)])["level"] == "PASS")
    print("量级合理性 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="数据层量级合理性判据（M1~M4）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--days", type=int, default=90, help="回看交易日数（缺省 90）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    out = run(a.days)
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("量级合理性判据（窗口 " + out["window"][0] + " ~ " + out["window"][1] + "）")
        for j in out["data"]["judges"]:
            print("  " + j["level"].ljust(5) + j["id"].ljust(24) + j["why"])
            for e in j.get("examples", [])[:3]:
                print("        · " + e)
        print(out["why"])
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
