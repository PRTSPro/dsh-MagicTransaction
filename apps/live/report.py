# -*- coding: utf-8 -*-
r"""report.py —— Markdown 报告 + 机器 JSON（人机双接口的人读侧）。

三条硬约定（照参考系统 gates.py 的"不静默失败"）：
  ① **口径声明置顶**：信号=建议、T+1 开盘执行、人工下单；复权口径与数据来源逐条写明；
  ② **来源全列**：每个数字都能追到表/文件（报告末尾"数据来源"节）；
  ③ **未检测就写"未检测"**：某节数据缺失时显式降级，不让整节消失。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import config

# 显示宽度：唯一实现 = `scripts/v2/宽度.py`（DEF-20261110-67；config 已把 scripts/v2 入 path）
from 宽度 import disp_width as _disp_width, pad as _pad_by_width  # noqa: E402


def w(s: str) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`）—— 对齐用，禁止 len() 补位。"""
    return _disp_width(str(s))


def pad(s: str, n: int) -> str:
    return _pad_by_width(str(s), n, "<")


def table(headers: list[str], rows: list[list], aligns: list[str] | None = None) -> str:
    if not rows:
        return "（无）"
    widths = [w(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], w(c))
    out = ["| " + " | ".join(pad(h, widths[i]) for i, h in enumerate(headers)) + " |",
           "|" + "|".join("-" * (widths[i] + 2) for i in range(len(headers))) + "|"]
    for r in rows:
        out.append("| " + " | ".join(pad(c, widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(out)


def _pct(x) -> str:
    return "—" if x is None else f"{float(x)*100:+.2f}%"


def _upct(x) -> str:
    """无符号百分比（回撤/阈值这类"量"而非"盈亏"）——带 + 号会读成收益。"""
    return "—" if x is None else f"{float(x)*100:.2f}%"


def _num(x, nd: int = 2) -> str:
    return "—" if x is None else f"{float(x):,.{nd}f}"


def _lag_txt(x) -> str:
    """交易日间隔的显示（None = 未检测；0 = 当日口径；>0 带 ⚠）。"""
    if x is None:
        return "—（未检测）"
    n = int(x)
    return "0（目标日 = 应到日）" if n == 0 else f"**{n} 个交易日 ⚠**"


def build(payload: dict) -> str:
    """payload 由 cli.run 组装（键固定，便于对拍）。"""
    d = payload
    L: list[str] = []
    L.append(f"# {d['strategy']} — 实盘操作单（{d['date']}）")
    L.append("")
    L.append(f"> **信号 = 建议，持仓 = 事实，系统不自动下单。** 本单为 {d['date']} 收盘后生成，"
             f"候选按 **T+1 开盘**执行；成交后请用 `python -m live buy/sell` 回填台账。")
    L.append(f"> 账户：{d['account']['name']}（初始资金 {_num(d['account']['initial_capital'])}）；"
             f"生成时间 {d['generated_at']}；耗时 {d['seconds']}s")
    L.append("")
    # ---- 数据水位 ----
    g = d["gate"]
    L.append("## 0. 数据水位（守门判据）")
    L.append("")
    # ⚠️ 2026-10-09 修：原写法把"提示行"列表**拼进了同一行**（notes 非空时行多出一格 ⇒ 表格 IndexError）
    # 水位行按**数据源**给（2026-10-11 P4.1）：ETF 策略判的是 ETF 事实层，没有 biz/ind 字段
    #（原先直接取 g["biz_latest"] ⇒ 对 ETF 源 KeyError）
    if (g.get("source") or "lake") == "etf":
        rows0 = [["目标日", g["target"]], ["数据源", "ETF 事实层 fact/etf（旧名 parquet_v2/etf，2026-10-17 迁 D 盘后由 FACT_ROOT 决定）"],
                 ["ETF 事实层最新交易日", g.get("etf_latest")],
                 ["守门结论", "PASS" if g["ok"] else "**FAIL**"]]
    elif (g.get("source") or "") == "fut":
        # 期货（2026-10-13 加）：独立库、夜盘归下一交易日 ⇒ **没有 biz/ind 字段**
        #（落进 else 会打印 biz=None/ind=None ⇒ 报告说假话）
        rows0 = [["目标日", g["target"]], ["数据源", "期货库 ducklake_fut"],
                 ["期货库最新交易日（trading_day，夜盘归下一交易日）", g.get("fut_latest")],
                 ["守门结论", "PASS" if g["ok"] else "**FAIL**"]]
    else:
        rows0 = [["目标日", g["target"]], ["业务层最新交易日", g.get("biz_latest")],
                 ["指标库最新日", g.get("ind_latest")],
                 ["守门结论", "PASS" if g["ok"] else "**FAIL**"]]
    rows0 += [[f"提示 {i+1}", n] for i, n in enumerate(g.get("notes") or [])]
    # 🔴 C1（2026-10-21 实盘审查）：**三联**必须写进正文 —— 生成于 / 目标日 / 相隔交易日。
    #   修前正文只有"生成时间"，读不出"这张单是拿几天前的数据算的"（水位停住那天尤其危险：
    #   `run` 缺省目标日 = 库内水位 ⇒ 守门那一维恒真，报告却看不出目标日已经落后）。
    rows0 += [["生成于（墙钟）", d.get("generated_at") or "—"],
              ["相隔交易日（目标日 → 今天）", _lag_txt(d.get("target_to_today_days"))],
              ["库内水位落后应到日", _lag_txt(d.get("waterline_lag_days"))]]
    # 实时预演的口径必须**写进正文**（人读报告不该只有机器字段）
    for i, n in enumerate((d.get("realtime") or {}).get("notes") or []):
        rows0.append([f"实时口径 {i+1}", n])
    L.append(table(["项", "值"], rows0))
    L.append("")
    # ---- 今日候选 ----
    L.append(f"## 1. 今日候选（{d['date']} 收盘信号 → T+1 开盘执行）")
    L.append("")
    if d.get("candidates_error"):
        L.append(f"**未检测**：{d['candidates_error']}")
    elif not d["candidates"]:
        L.append(f"**无候选**。（当日参与 {d['scan']['rows']} 只，其中 signal=1 共 "
                 f"{d['scan']['signal_on']} 只，买入边沿 {d['scan']['buy_edges']} 只）")
    else:
        rows = []
        for c in d["candidates"]:
            rows.append([c["ts_code"], _num(c.get("raw_close"), 3), _pct(c.get("chg_pct")),
                         _num(c.get("amount_yi"), 2) + "亿",
                         str(c.get("suggest_shares") or "—"),
                         _pct(c.get("suggest_weight")), _num(c.get("stop_ref"), 3)])
        L.append(table(["代码", "T 日收盘(原始价)", "当日涨幅", "成交额", "建议股数", "建议仓位", "止损参考"], rows))
        L.append("")
        L.append("> 建议股数 = 策略参数 `pct_per_position` × **剩余现金** ÷ 收盘价，按候选顺序**累加扣减**、"
                 "向下取整手（100 股），并受 `max_positions`（含已持仓）与**现金下限 0** 约束；"
                 "现金为负/余量不足一手/仓位已满 ⇒ **0 股并注明原因**（修前每个候选各按 pct × 同一份现金算，"
                 "4 个候选 30% 合计 120%，负现金还会给出负股数）。"
                 "止损参考 = 入场价 × (1 + 策略 `stop_loss`)。**实际成交价/股数由你决定，回填台账后以台账为准。**")
        _notes = [(c["ts_code"], c.get("suggest_note")) for c in d["candidates"]
                  if c.get("suggest_note")]
        if _notes:
            L.append("")
            L.append("> ⚠ **受约束的候选**（建议股数为 0 或打折，原因如下）：")
            for _c, _n in _notes:
                L.append(f">   · `{_c}`：{_n}")

    # 目标持有 vs 台账（2026-10-13 加）：把"0 候选"背后的盲区显式写出来
    _unheld = d.get("unheld_targets") or []
    if _unheld:
        L.append("")
        L.append(f"> 📌 **策略目标持有 {len(d.get('target_hold') or [])} 只，其中 {len(_unheld)} 只台账未持有**："
                 + "、".join(_unheld))
        L.append("> live 的候选**只从 0→1 边沿产生**（signal 由 0 变 1 的那一天）；这些标的的边沿"
                 "发生在账本上线之前 ⇒ **系统不会补发建仓候选**（设计如此，不是缺陷）。"
                 "下一次调仓日若目标集变化，边沿才会重新出现。")
        L.append("> ⚠️ **是否手工建仓属仓位决策，由你定**（本报告只提示差异，不做建议）。")
    L.append("")
    # ---- 持仓与退出建议 ----
    L.append("## 2. 持仓与退出建议（策略 manage 原生口径）")
    L.append("")
    if d.get("advice_error"):
        L.append(f"**未检测**：{d['advice_error']}")
    elif not d["positions"]:
        L.append("（空仓）")
    else:
        sug = {s["ts_code"]: s for s in d["suggestions"]["sells"]}
        plan = {x["ts_code"]: x for x in (d.get("planned_exits") or [])}
        rows = []
        overdue = []
        for p in d["positions"]:
            s = sug.get(p["ts_code"])
            pl = plan.get(p["ts_code"]) or {}
            nxt = pl.get("next") or {}
            plan_txt = "—" if not nxt else (("⚠ " if pl.get("overdue") else "") + str(nxt.get("date"))[:10])
            if pl.get("overdue"):
                overdue.append(f"{p['ts_code']}（计划 {str(nxt.get('date'))[:10]}：{nxt.get('reason') or '—'}）")
            rows.append([p["ts_code"], p["entry_date"], _num(p["entry_price"], 3),
                         _num(p.get("last"), 3), _pct(p.get("pnl_pct")),
                         ("卖出" + ("（全部）" if (s or {}).get("frac") is None else
                                 f"（{(s or {}).get('frac')}）")) if s else "持有",
                         plan_txt,
                         (s or {}).get("reason") or (nxt.get("reason") if nxt else "—")])
        L.append(table(["代码", "入场日", "入场价", "最新价", "浮动盈亏", "今日建议", "计划出场", "理由"], rows))
        L.append("")
        if overdue:
            L.append("> 🔴 **计划出场已过期（台账仍持有）**：" + "；".join(overdue) +
                     " —— 请核对是否已平仓/是否要补记卖出。")
        if d["suggestions"]["blocks"]:
            L.append(f"> ⚠ **暂停开仓**：{json.dumps(d['suggestions']['blocks'], ensure_ascii=False)}")
        if d["suggestions"]["scales"]:
            L.append(f"> ⚠ **缩仓**：{json.dumps(d['suggestions']['scales'], ensure_ascii=False)}")
        if not d["suggestions"]["sells"] and not d["suggestions"]["blocks"]:
            L.append("> 策略未给出**今日**卖出/暂停建议（见上表「计划出场」列：那是策略为该持仓排的出场日）。")
    L.append("")
    # ---- 组合风控 ----
    L.append("## 3. 组合风控读数")
    L.append("")
    r = d.get("risk") or {}
    if r.get("dd") is None:
        L.append("**未检测**（权益曲线不可得）")
    else:
        L.append(table(["项", "值"],
                       [["权益（最新）", _num(r.get("equity_last"))],
                        ["滚动窗口峰值", _num(r.get("peak"))],
                        ["当前回撤", _upct(r.get("dd")) + "（峰值回落）"],
                        ["窗口（交易日）", str(r.get("window"))],
                        ["策略阈值", f"缩仓 {_upct(d['params'].get('dd_reduce'))} / 清仓 {_upct(d['params'].get('dd_liquidate'))}"]]))
    L.append("")
    # ---- 口径与来源 ----
    L.append("## 4. 口径与数据来源")
    L.append("")
    # 🔴 C2（2026-10-21 实盘审查）：口径必须按「**本次实际加载的文件 vs 台账记录的源**」判，
    #   并显示**两个维护 sha**（执行体 + 源）—— 修前只要来源字段不是 frozen 就印"工作区文件（未钉版）"，
    #   而实际跑的可能是 registry 被污染后解析到的**冻结副本**（10-01 版，早于 10-11 的成分过滤修复），
    #   报告却印"未钉版"⇒ 人以为跑的是最新代码。
    src = {"frozen": "**钉版副本**（显式 `--frozen`）",
           "pinned": "**钉版副本**（路径解析到的副本，非显式 `--frozen`）",
           "file": "工作区文件（**未钉版**）"}.get(str(d.get("strategy_source") or "file"),
                                                "工作区文件（**未钉版**）")
    L.append(f"- 策略执行体：`{d['strategy_file']}`（sha256 `{str(d['strategy_sha'])[:16]}…`；来源={src}）")
    if d.get("pinned"):
        _ssha = str(d.get("source_sha") or "")
        L.append(f"- 台账记录的源文件：`{d.get('source_file') or '（台账未记录源）'}`"
                 f"（sha256 `{_ssha[:16] + '…' if _ssha else '—'}`）；"
                 f"钉版 sha256 `{str(d.get('pinned_sha') or '')[:16]}…`")
        L.append("> 🔴 **钉版中**：本次实际加载的文件 ≠ 台账记录的源文件 —— 实盘跑的是**冻结副本**。"
                 + ("**源文件已变（副本落后）**：要跟进源就 `python -m live freeze --strategy <源文件>` 重新钉版；"
                    "要回源就跑 `python -m live freeze --unpin --account <账本>` 后不带 `--frozen` 再跑。"
                    if d.get("pinned_stale") else
                    "源与副本当前同源（sha 一致）；副本仍在用，注意源后续改动不会自动进副本。"))
    elif d.get("path_mismatch"):
        L.append(f"- ⚠ 台账记录的源：`{d.get('source_file')}`（与本次执行体不同）；"
                 f"源 sha256 `{str(d.get('source_sha') or '')[:16] + '…' if d.get('source_sha') else '—'}`")
    L.append(f"- 池：{d['universe']}；bars_start={d['bars_start']}")

    # 源标签按**实际源**写（2026-10-11 P4.1；**2026-10-13 加期货域**）：写错 = 口径漂移
    _src = str((d.get("materialize") or {}).get("source") or "lake")
    if _src.startswith("etf"):
        _src_txt = "`bars=\"etf\"`（ETF 事实层 fact/etf；旧名 parquet_v2/etf）"
        _chain = ("双视图（后复权做信号 / `raw_*` 原始价做参考价）+ "
                  f"策略 `fin_sql={d['fin_sql']}` 衍生视图 + 指标库 `ind_day`")
    elif _src.startswith("fut"):
        # 期货是**独立域**：恒等双视图（无复权）+ 夜盘归下一交易日 + 规格表；**不物化 ind**
        _src_txt = f"`bars=\"{_src}\"`（期货库 ducklake_fut）"
        _chain = ("恒等双视图（期货无复权概念）+ **按 `trading_day` 聚合**（夜盘归下一交易日，"
                  "按自然日切会错一天）+ 规格表 `specs`（保证金/三档手续费）；"
                  "**不物化 ind**（期货策略无 `fin_sql`）")
    else:
        _src_txt = "`bars=\"lake\"`"
        _chain = ("双视图（后复权做信号 / `raw_*` 原始价做参考价）+ "
                  f"策略 `fin_sql={d['fin_sql']}` 衍生视图 + 指标库 `ind_day`")
    L.append(f"- 信号链路：{_src_txt} {_chain}；"
             f"物化 {d['materialize']['rows']} 行 / {d['materialize']['codes']} 码（{d['materialize']['seconds']}s）")
    L.append(f"- 退出建议：策略自身 `manage(ctx)` 对**实盘台账**合成 state 逐日回放"
             f"（{d['state']['days']} 个交易日 / {d['state']['fills']} 笔成交）；与回测同源，无第二套止损逻辑")
    L.append(f"- 原始数据：`biz.day_adj`（后复权）+ `biz.raw_adj_factor`（因子）+ "
             f"`indlake.ind_day`（kdj_j/atr_14）+ `ducklake_pools`（逐日成分）")
    L.append(f"- 未建模/未检测：涨跌停与停牌的可成交性、手续费与滑点、除权除息对台账的影响"
             f"（请按实际成交自行处理）；盘中价为**实时快照**（腾讯批量快照通道，含真实成交额；"
             f"预演口径，非收盘口径）")
    L.append("")
    L.append("*本报告由 `apps/live` 生成，仅供决策参考，不构成投资建议。*")
    return "\n".join(L) + "\n"


def write(strategy: str, date: str, md: str, payload: dict) -> dict:
    """落盘操作单。⚠️ 2026-10-09 修：**预演与正式必须分开存** ——
    原先同一路径 `操作单.md/json`，17:30 后的正式跑会把 16:04 的预演单**覆盖掉**，
    于是"预演 vs 正式"这条对拍证据当场消失（本轮实测踩到）。现按口径分名：
    正式 = `操作单.md/json`；预演 = `操作单_预演.md/json`。"""
    d = str(date).replace("-", "")
    out = config.REPORT_DIR / strategy / d
    out.mkdir(parents=True, exist_ok=True)
    tag = "_预演" if (payload or {}).get("mode") == "realtime" else ""
    md_path = out / f"操作单{tag}.md"
    js_path = out / f"操作单{tag}.json"
    _atomic(md_path, md)
    _atomic(js_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return {"markdown": str(md_path), "json": str(js_path)}


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
