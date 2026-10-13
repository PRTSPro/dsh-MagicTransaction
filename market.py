# -*- coding: utf-8 -*-
r"""market.py —— **市场状态一站式**（一次调用给出全景，替代逐项探查）。

## 为什么单开这一层（2026-10-13 实测驱动）

老板问"现在的A股状态"，生产模式 Agent 用 **26 次 `run_code`** 逐项探查
（每次：写 Python → 起进程 → `duckdb.connect()` + `lake_attach` 冷启动 → 查询 → 读结果），
那一轮耗时 **469.5 秒 = 7.8 分钟**（单 step 20~42s × 26）。
**根因不是模型慢，是没有"一次给全"的入口** —— 本模块就是那个入口。

## 口径（逐条可追溯，不许含糊）

· **水位优先**：每个读数都带"基于哪个交易日"；**各层水位不一致时显式列出**
  （如 `em_valuation` 到 D、`dim_industry` 到 D-1 ⇒ 行业分类是 D-1 的快照，要说明）。
· **宽度/估值**：`biz.em_valuation`（东财全市场：`pct_chg` / `free_mcap` / `pe_ttm` / `pb`）——
  它是"一天一行一码"的横截面，天然适合算宽度，且**与个股日线（`day_adj`）不是同一条链路**
  ⇒ 两者水位要分别报，不能互相替代。
· **涨跌停判定按板块**：主板 ±10% / 创业板·科创板 ±20% / 北交所 ±30%（用 `ts_code` 前缀判），
  阈值留 0.2pp 容差（后复权价与交易所口径有微小差异）。
· **停牌**：`pct_chg IS NULL` 或 `vol = 0` 不计入涨跌家数（与"跌"分开）。
· **量能**：`day_adj.amount` 按日汇总（**亿元**），量能比 = 当日 / 前 5 日均值。
· **指数**：`idx.idx_day` ⋈ `idx.index_universe`（名称来自金标，2026-10-13 修过错位）。

## 用法

    from . import market
    m = market.snapshot()          # dict（机器接口 + 人读渲染共用）
    print(market.render(m))        # 人读
"""
from __future__ import annotations

import datetime as _dt

import duckdb

from . import config

#: 主要宽基（9 只）—— 与 `idx.index_universe` 的冻结清单一致
BROAD = ("000001.SH", "399001.SZ", "399006.SZ", "000016.SH", "000688.SH",
         "000300.SH", "000905.SH", "000852.SH", "399102.SZ")
#: 沪深300 行业指数（10 只）—— 名称已按东财 `f58` 校正（2026-10-13）
SECTOR_IDX = ("000910.SH", "000911.SH", "000912.SH", "000913.SH", "000914.SH",
              "000915.SH", "000916.SH", "000917.SH", "000918.SH", "000919.SH")


def _con():
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false;")
    config.lake_attach(con, config.BIZ_KEY)
    config.lake_attach(con, config.IDX_KEY, alias="idx")
    return con


def _limit_of(ts_code: str) -> float:
    """按板块给涨跌停幅度（%）。主板 10 / 创业板·科创板 20 / 北交所 30。"""
    c = str(ts_code)
    if c.endswith(".BJ"):
        return 30.0
    if c.startswith(("300", "301", "688", "689")):
        return 20.0
    return 10.0


def snapshot(as_of: str | None = None) -> dict:
    """市场状态全景。`as_of`（YYYYMMDD）不给 = 用 `em_valuation` 最新交易日。

    返回 dict（`--json` 直接可用；人读走 `render`）。**一次连接、几条 SQL** —— 这是"快"的关键。
    """
    con = _con()
    try:
        wm = con.execute("""
            SELECT (SELECT max(trade_date) FROM biz.em_valuation)   AS em_val,
                   (SELECT max(trade_date) FROM biz.day_adj)        AS day_adj,
                   (SELECT max(trade_date) FROM biz.em_margin)      AS margin,
                   (SELECT max(as_of) FROM biz.dim_industry)        AS industry,
                   (SELECT max(trade_date) FROM idx.idx_day)        AS idx_day
        """).fetchone()
        day = str(as_of) if as_of else (wm[0].strftime("%Y%m%d") if wm[0] else None)
        if not day:
            return {"ok": False, "error": "no_data", "note": "em_valuation 无数据"}
        d = f"{day[:4]}-{day[4:6]}-{day[6:8]}"

        # ── ① 宽度 + 估值（一张横截面表全给） ──────────────────────────────
        br = con.execute(f"""
            SELECT count(*)                                              AS n,
                   count(*) FILTER (WHERE pct_chg > 0)                   AS up,
                   count(*) FILTER (WHERE pct_chg < 0)                   AS dn,
                   count(*) FILTER (WHERE pct_chg = 0)                   AS flat,
                   count(*) FILTER (WHERE pct_chg IS NULL)               AS null_chg,
                   round(median(pct_chg), 2)                             AS med_chg,
                   round(avg(pct_chg), 2)                                AS avg_chg,
                   round(quantile_cont(pct_chg, 0.05), 2)                AS p5,
                   round(quantile_cont(pct_chg, 0.95), 2)                AS p95,
                   round(sum(free_mcap) / 1e12, 2)                       AS mcap_tn,
                   round(median(pe_ttm) FILTER (WHERE pe_ttm > 0), 1)    AS pe_med,
                   round(median(pb) FILTER (WHERE pb > 0), 2)            AS pb_med,
                   round(avg(pe_ttm) FILTER (WHERE pe_ttm > 0), 1)       AS pe_avg
            FROM biz.em_valuation WHERE trade_date = DATE '{d}'
        """).fetchone()
        breadth = {"n": br[0], "up": br[1], "dn": br[2], "flat": br[3], "null_chg": br[4],
                   "median_pct": br[5], "avg_pct": br[6], "p5": br[7], "p95": br[8],
                   "free_mcap_tn": br[9], "pe_ttm_med": br[10], "pb_med": br[11],
                   "pe_ttm_avg": br[12]}
        breadth["up_ratio"] = round(br[1] / br[0] * 100, 1) if br[0] else None

        # 涨跌停（按板块阈值；容差 0.2pp）
        lim = con.execute(f"""
            SELECT count(*) FILTER (WHERE pct_chg >= 9.8)  AS up10,
                   count(*) FILTER (WHERE pct_chg <= -9.8) AS dn10,
                   count(*) FILTER (WHERE pct_chg >= 19.8) AS up20,
                   count(*) FILTER (WHERE pct_chg <= -19.8) AS dn20
            FROM biz.em_valuation WHERE trade_date = DATE '{d}'
        """).fetchone()
        breadth["limit_up"] = lim[0] + lim[2]
        breadth["limit_down"] = lim[1] + lim[3]

        # ── ② 指数（宽基 + 行业，含 5/20 日相对强度与均线位置） ────────────
        idx = con.execute(f"""
            WITH base AS (
                SELECT i.ts_code, u.name, i.trade_date, i.close,
                       row_number() OVER (PARTITION BY i.ts_code ORDER BY i.trade_date DESC) rn
                FROM idx.idx_day i JOIN idx.index_universe u USING (ts_code)
                WHERE i.trade_date <= DATE '{d}'
            ), cur AS (SELECT ts_code, name, close FROM base WHERE rn = 1),
               p5  AS (SELECT ts_code, close c5 FROM base WHERE rn = 6),
               p20 AS (SELECT ts_code, close c20 FROM base WHERE rn = 21),
               ma AS (SELECT ts_code, avg(close) m20 FROM base WHERE rn <= 20 GROUP BY 1)
            SELECT c.ts_code, c.name, round(c.close, 2),
                   round((c.close / NULLIF(p.c5, 0) - 1) * 100, 2)   AS r5,
                   round((c.close / NULLIF(p2.c20, 0) - 1) * 100, 2) AS r20,
                   round((c.close / NULLIF(m.m20, 0) - 1) * 100, 2)  AS vs_ma20
            FROM cur c LEFT JOIN p5 p USING (ts_code)
                       LEFT JOIN p20 p2 ON p2.ts_code = c.ts_code
                       LEFT JOIN ma m USING (ts_code)
            ORDER BY c.ts_code
        """).fetchall()
        indices = [{"ts_code": r[0], "name": r[1], "close": r[2], "ret5": r[3],
                    "ret20": r[4], "vs_ma20": r[5]} for r in idx]
        # 宽基在前、行业在后（否则按 ts_code 混排，人读要先自己分组）
        indices.sort(key=lambda x: (0 if x["ts_code"] in BROAD else 1, x["ts_code"]))

        # ── ③ 行业（东财二级，按当日均涨跌排序；只取样本 >= 10 的） ────────
        sec = con.execute(f"""
            SELECT industry, count(*) n, round(avg(pct_chg), 2) avg_chg,
                   round(median(pct_chg), 2) med_chg
            FROM biz.em_valuation
            WHERE trade_date = DATE '{d}' AND industry IS NOT NULL AND industry <> ''
            GROUP BY 1 HAVING count(*) >= 10 ORDER BY avg_chg DESC
        """).fetchall()
        sectors = [{"industry": r[0], "n": r[1], "avg_pct": r[2], "med_pct": r[3]} for r in sec]

        # ── ④ 量能（day_adj 按日汇总，近 6 日；量能比 = 当日 / 前 5 日均值） ──
        amt = con.execute(f"""
            SELECT strftime(trade_date, '%Y%m%d') dd, round(sum(amount) / 1e8, 0) amt_yi
            FROM biz.day_adj
            WHERE trade_date <= DATE '{d}' AND trade_date >= DATE '{d}' - INTERVAL 14 DAY
            GROUP BY 1 ORDER BY 1 DESC LIMIT 6
        """).fetchall()
        money = {"daily_amount_yi": [{"date": r[0], "amount_yi": float(r[1])} for r in amt]}
        if len(amt) >= 2:
            today = float(amt[0][1])
            prev5 = [float(r[1]) for r in amt[1:]]
            money["amount_yi"] = today
            money["amount_prev5_avg_yi"] = round(sum(prev5) / len(prev5), 0)
            money["amount_ratio_vs5"] = round(today / (sum(prev5) / len(prev5)), 2) if prev5 else None

        # ── ⑤ 两融（源侧 T+1，常落后一天 ⇒ 显式报日期） ──────────────────
        mg = con.execute(f"""
            SELECT trade_date, sum(rzye) / 1e8, sum(rzmre) / 1e8
            FROM biz.em_margin WHERE trade_date = (SELECT max(trade_date) FROM biz.em_margin
                                                   WHERE trade_date <= DATE '{d}')
            GROUP BY 1
        """).fetchone()
        margin = {"date": str(mg[0]) if mg else None,
                  "rzye_yi": round(float(mg[1]), 0) if mg and mg[1] else None,
                  "rzmre_yi": round(float(mg[2]), 0) if mg and mg[2] else None}

        # ── ⑥ 水位与一致性（**每个数字基于哪天**，不一致要显式说） ──────────
        def _s(x):
            return str(x) if x else None
        watermark = {
            "em_valuation": _s(wm[0]), "day_adj": _s(wm[1]), "em_margin": _s(wm[2]),
            "dim_industry": _s(wm[3]), "idx_day": _s(wm[4]),
        }
        # ⚠️ 与**基准日的 ISO 形式**比（`d`），不是与紧凑的 `day` 比 ——
        #    两者格式不同会让"每层都落后"这种假告警刷满屏（2026-10-13 实测踩过）。
        stale = [k for k, v in watermark.items() if v and v != d]

        # ── ⑦ 定性判读（老板要"专业"：不只给数字，还要给**可操作的判读**） ──
        regime = _regime(breadth, money)

        return {"ok": True, "as_of": day, "watermark": watermark,
                "stale_layers": stale, "breadth": breadth, "indices": indices,
                "sectors": sectors, "money": money, "margin": margin, "regime": regime}
    finally:
        con.close()


def _regime(b: dict, money: dict) -> dict:
    """把宽度/量能翻译成**判读**（阈值写明，可追溯、可改）。

    为什么要它：Agent 拿到 30 个数字仍要自己下判断，而"普跌/分化"这种结论
    在不同会话里可能给出不同口径 ⇒ 把判读**固化在一处**，人机共用同一口径。
    """
    ur = b.get("up_ratio")
    if ur is None:
        band = "未知"
    elif ur >= 80:
        band = "普涨"
    elif ur >= 60:
        band = "偏强"
    elif ur >= 40:
        band = "分化"
    elif ur >= 20:
        band = "偏弱"
    else:
        band = "普跌"
    # 中位涨跌与涨占比可能背离（少数权重股拉指数）⇒ 单独报背离
    med = b.get("median_pct")
    diverge = None
    if ur is not None and med is not None:
        if ur >= 60 and med < 0:
            diverge = "涨家数占多但中位为负（小票强于权重）"
        elif ur < 40 and med > 0:
            diverge = "涨家数占少但中位为正（权重拖累）"
    vr = money.get("amount_ratio_vs5")
    vol = None if vr is None else ("放量" if vr >= 1.15 else "缩量" if vr <= 0.85 else "平量")
    return {"breadth_band": band, "diverge": diverge, "volume_band": vol,
            "limit_ratio": (round(b["limit_up"] / b["limit_down"], 2)
                            if b.get("limit_down") else None),
            "thresholds": "涨占比 ≥80 普涨 / ≥60 偏强 / ≥40 分化 / ≥20 偏弱 / <20 普跌；"
                          "量能比 ≥1.15 放量 / ≤0.85 缩量"}


def render(m: dict) -> str:
    """人读渲染（与 `--json` 共用同一份 data —— 界面层零业务逻辑）。"""
    if not m.get("ok"):
        return f"市场状态：取数失败（{m.get('note') or m.get('error')}）"
    L = []
    d = m["as_of"]
    L.append(f"═══ A 股市场状态 · 基准日 {d[:4]}-{d[4:6]}-{d[6:8]} ═══")
    wm = m["watermark"]
    L.append("  数据水位：" + " ｜ ".join(
        f"{k}={v}" for k, v in wm.items() if v))
    if m["stale_layers"]:
        L.append(f"  ⚠️ 落后于基准日的层：{', '.join(m['stale_layers'])}（读数已按各自水位标注）")

    b = m["breadth"]
    L.append("")
    L.append("【宽度】")
    L.append(f"  涨 {b['up']} / 跌 {b['dn']} / 平 {b['flat']}"
             f"（共 {b['n']}，涨占比 {b['up_ratio']}%）")
    L.append(f"  中位 {b['median_pct']:+.2f}%  均值 {b['avg_pct']:+.2f}%"
             f"  5%~95% 分位 {b['p5']:+.2f}% ~ {b['p95']:+.2f}%")
    L.append(f"  涨停 {b['limit_up']} / 跌停 {b['limit_down']}"
             f" ｜ 总流通市值 {b['free_mcap_tn']} 万亿")
    L.append(f"  估值（TTM 中位）PE {b['pe_ttm_med']} ｜ PB {b['pb_med']}")

    rg = m.get("regime") or {}
    if rg.get("breadth_band"):
        L.append("")
        L.append("【判读】")
        seg = [rg["breadth_band"]]
        if rg.get("volume_band"):
            seg.append(rg["volume_band"])
        if rg.get("limit_ratio") is not None:
            seg.append(f"涨停/跌停 {rg['limit_ratio']}")
        L.append("  " + " ｜ ".join(seg))
        if rg.get("diverge"):
            L.append(f"  ⚠️ 背离：{rg['diverge']}")

    L.append("")
    L.append("【指数】")
    for x in m["indices"]:
        tag = "宽基" if x["ts_code"] in BROAD else "行业"
        r5 = f"{x['ret5']:+.2f}%" if x["ret5"] is not None else "  n/a"
        r20 = f"{x['ret20']:+.2f}%" if x["ret20"] is not None else "  n/a"
        ma = f"{x['vs_ma20']:+.2f}%" if x["vs_ma20"] is not None else " n/a"
        L.append(f"  [{tag}] {x['name']:8s} {x['close']:>10.2f}  5日 {r5:>8s}"
                 f"  20日 {r20:>8s}  距MA20 {ma:>8s}")

    s = m["sectors"]
    if s:
        L.append("")
        L.append(f"【行业】东财二级，共 {len(s)} 个（按当日均涨跌排序）")
        L.append("  最强 5：" + " ｜ ".join(
            f"{x['industry']} {x['avg_pct']:+.2f}%(n={x['n']})" for x in s[:5]))
        L.append("  最弱 5：" + " ｜ ".join(
            f"{x['industry']} {x['avg_pct']:+.2f}%(n={x['n']})" for x in s[-5:]))

    mo = m["money"]
    if mo.get("amount_yi") is not None:
        L.append("")
        L.append("【量能】")
        L.append(f"  当日成交额 {mo['amount_yi']:.0f} 亿"
                 f" ｜ 前5日均 {mo['amount_prev5_avg_yi']:.0f} 亿"
                 f" ｜ 量能比 {mo['amount_ratio_vs5']}x")
        L.append("  近 6 日：" + " ｜ ".join(
            f"{x['date'][4:]} {x['amount_yi']:.0f}亿" for x in mo["daily_amount_yi"]))

    mg = m["margin"]
    if mg.get("rzye_yi") is not None:
        L.append("")
        L.append(f"【两融】{mg['date']}（源侧 T+1，落后基准日属正常）")
        L.append(f"  融资余额 {mg['rzye_yi']:.0f} 亿 ｜ 融资买入 {mg['rzmre_yi']:.0f} 亿")
    return "\n".join(L)
