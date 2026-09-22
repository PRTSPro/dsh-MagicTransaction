"""领域视图：状态 / 结算 / 报表 / K线 / 成交 的人读渲染（CLI 与 TUI 共用）

本模块只负责「把已有数据排成人看的形状」，不含任何业务逻辑
（AGENTS.md 产品方向约定一：TUI 内不得藏业务逻辑）。
"""
from .render import (Palette, fmt_int, fmt_money, fmt_pct, fmt_price, fmt_vol,
                     grid, table)

SIDE_CN = {"buy": "买入", "sell": "卖出"}


def status_view(st, cfg=None, pal=None):
    pal = pal or Palette(False)
    head = f"会话 {st['name']}"
    if cfg is not None:
        head += f"   {cfg.code}  {cfg.freq}  {cfg.start}~{cfg.end}"
    state = "已结算" if st.get("finished") else ("进行中" if st.get("clock") else "未开始")
    flags = st.get("flags") or []
    tag = f"   [{'/'.join(flags)}]" if flags else ""
    ret = st.get("return")
    lines = [
        pal.bold(head),
        f"  第 {st['attempt']} 次尝试 · {state} · 时钟 {st.get('clock') or '-'} · "
        f"已揭示 {st['revealed']}/{st['total_bars']} 根{tag} · rev {st.get('rev', 0)}",
        grid([
            ("现金", fmt_money(st.get("cash"))),
            ("持仓", f"{fmt_int(st.get('qty'))} 股"),
            ("可卖", f"{fmt_int(st.get('sellable'))} 股"),
            ("均价", fmt_price(st.get("avg_cost"), 4)),
            ("最新价", fmt_price(st.get("last_close"))),
            ("总资产", fmt_money(st.get("equity"))),
            ("收益", pal.sign(ret, fmt_pct(ret))),
            ("成交", f"{fmt_int(st.get('trades'))} 笔"),
        ], cols=2),
    ]
    return "\n".join(lines)


def bars_view(bars, flags_of=None, pal=None, limit=20, title="K 线（已揭示）"):
    pal = pal or Palette(False)
    shown = list(bars)[-limit:]
    rows, changes = [], []
    prev = None
    for b in shown:
        close = b.get("close")
        changes.append(None if (prev in (None, 0) or close is None) else close / prev - 1)
        prev = close
        flags = (flags_of(b) if flags_of else None) or []
        rows.append([str(b.get("time")), fmt_price(b.get("open")), fmt_price(b.get("high")),
                     fmt_price(b.get("low")), fmt_price(close), fmt_vol(b.get("vol")),
                     "/".join(flags)])

    def paint(ri, ci, text):
        if ri < 0:
            return pal.bold(text)
        if ci == 4 and changes[ri] is not None:
            return pal.sign(changes[ri], text)
        if ci == 6 and text.strip():
            return pal.yellow(text)
        return text

    return table(["时间", "开", "高", "低", "收", "量", "标记"], rows,
                 aligns=["left", "right", "right", "right", "right", "right", "left"],
                 paint=paint, title=pal.dim(title))


def trades_view(trades, pal=None, title="成交"):
    pal = pal or Palette(False)
    rows = []
    for t in trades:
        pnl = t.get("pnl")
        rows.append([str(t.get("time")), SIDE_CN.get(t.get("side"), str(t.get("side"))),
                     fmt_int(t.get("qty")), fmt_price(t.get("price"), 4),
                     fmt_money(t.get("fee")),
                     "-" if pnl is None else fmt_money(pnl), str(t.get("note") or "")])

    def paint(ri, ci, text):
        if ri < 0:
            return pal.bold(text)
        if ci == 1:  # A 股习惯：红买绿卖
            return pal.red(text) if trades[ri].get("side") == "buy" else pal.green(text)
        if ci == 5 and text.strip() != "-":
            return pal.sign(trades[ri].get("pnl") or 0, text)
        return text

    return table(["时间", "方向", "数量", "价格", "费用", "盈亏", "备注"], rows,
                 aligns=["left", "left", "right", "right", "right", "right", "left"],
                 paint=paint, title=pal.dim(title))


def result_view(r, pal=None):
    pal = pal or Palette(False)
    win = (f"，胜率 {fmt_pct(r['win_rate'], dp=0, signed=False)}"
           if r.get("win_rate") is not None else "")
    return "\n".join([
        pal.bold(f"结算（第 {r['attempt']} 次尝试）"),
        f"  区间 {r['period'][0]} ~ {r['period'][1]}   共 {r['bars']} 根",
        grid([
            ("初始资金", fmt_money(r.get("capital"))),
            ("最终权益", fmt_money(r.get("final_equity"))),
            ("收益", pal.sign(r.get("total_return"), fmt_pct(r.get("total_return")))),
            ("同期买入持有", pal.sign(r.get("buy_hold_return"), fmt_pct(r.get("buy_hold_return")))),
            ("超额", pal.sign(r.get("excess"), fmt_pct(r.get("excess")))),
            ("最大回撤", fmt_pct(r.get("max_drawdown"), signed=False)),
            ("成交", f"{fmt_int(r.get('trades'))} 笔（往返 {fmt_int(r.get('round_trips'))}{win}）"),
            ("已实现盈亏", pal.sign(r.get("realized_pnl"), fmt_money(r.get("realized_pnl")))),
            ("累计费用", fmt_money(r.get("total_fees"))),
            ("结算时间", str(r.get("finished_at") or "-")),
        ], cols=2),
    ])


REPORT_HEADERS = ["次", "区间", "根数", "收益", "买入持有", "超额", "回撤",
                  "成交", "往返", "胜率", "费用", "状态"]
REPORT_ALIGNS = ["right", "left", "right", "right", "right", "right", "right",
                 "right", "right", "right", "right", "left"]


def report_cells(r):
    """一次尝试 → 报表单元格（人读表格与 CSV 导出共用同一格式化）"""
    period = r.get("period") or []
    return [
        fmt_int(r.get("attempt")),
        " ~ ".join(str(x) for x in period) if period else "-",
        fmt_int(r.get("bars")),
        fmt_pct(r.get("return")),
        fmt_pct(r.get("buy_hold")),
        fmt_pct(r.get("excess")),
        fmt_pct(r.get("mdd"), signed=False),
        fmt_int(r.get("trades")),
        fmt_int(r.get("round_trips")),
        fmt_pct(r.get("win_rate"), dp=0, signed=False),
        fmt_money(r.get("fees")),
        "进行中" if r.get("live") else "已结算",
    ]


def report_view(rows, name=None, cfg=None, pal=None):
    pal = pal or Palette(False)
    body = [report_cells(r) for r in rows]

    def paint(ri, ci, text):
        if ri < 0:
            return pal.bold(text)
        if ci == 3:
            return pal.sign(rows[ri].get("return"), text)
        if ci == 5:
            return pal.sign(rows[ri].get("excess"), text)
        if ci == 11 and rows[ri].get("live"):
            return pal.yellow(text)
        return text

    head = "尝试对比"
    if name:
        head += f"：{name}"
    if cfg is not None:
        head += f"   {cfg.code}  {cfg.freq}  {cfg.start}~{cfg.end}"
    out = [pal.bold(head), table(REPORT_HEADERS, body, aligns=REPORT_ALIGNS, paint=paint)]
    done = [r for r in rows if not r.get("live") and r.get("return") is not None]
    if done:
        rets = [r["return"] for r in done]
        best = max(done, key=lambda r: r["return"])
        worst = min(done, key=lambda r: r["return"])
        out.append(f"  汇总：已结算 {len(done)} 次，平均 {fmt_pct(sum(rets) / len(rets))}，"
                   f"最佳 {fmt_pct(best['return'])}（第 {best['attempt']} 次），"
                   f"最差 {fmt_pct(worst['return'])}（第 {worst['attempt']} 次）")
    return "\n".join(out)


def sessions_view(items, current=None, pal=None):
    """items = [{'name','code','freq','attempt','revealed','total_bars','return','state'}]"""
    pal = pal or Palette(False)
    rows = []
    for it in items:
        rows.append([
            "*" if it["name"] == current else " ",
            it["name"], it.get("code") or "-", it.get("freq") or "-",
            fmt_int(it.get("attempt")),
            f"{it.get('revealed', 0)}/{it.get('total_bars', 0)}",
            fmt_pct(it.get("return")),
            it.get("state") or "-",
        ])

    def paint(ri, ci, text):
        if ri < 0:
            return pal.bold(text)
        if ci == 6:
            return pal.sign(items[ri].get("return"), text)
        if ci == 0 and text.strip():
            return pal.cyan(text)
        return text

    return table(["", "名称", "标的", "频率", "次", "进度", "收益", "状态"], rows,
                 aligns=["left", "left", "left", "left", "right", "right", "right", "left"],
                 paint=paint)


def help_view():
    return ("命令：n [k] 推进 k 根 · b <股数> 买入 · ba <金额> 按金额买入 · s <股数> 卖出\n"
            "      f 结算 · r 重练 · rep 对比报表 · st 状态 · ? 帮助 · q 退出")
