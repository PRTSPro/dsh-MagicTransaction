"""滚动安全的交互控制台（tui 的默认形态）

为什么不做全屏重绘（2026-09-22 实测结论）：
- textual 全屏模式**不使用备用屏**（包内无 ?1049h 序列），靠光标定位在普通缓冲区原地重绘；
- 本机终端（DSH 侧边栏 xterm.js + 转录回放）会把每一帧写进滚动区 ——
  向上滚动就露出半截帧（用户实测反馈「花」）；
- textual 的 inline 模式在 Windows 上被硬禁用（app.py: elif inline and not WINDOWS）。

本模块因此改为**只追加、不重绘**：每条命令打印一个完整自洽的面板块，
任何滚动位置看到的都是完整历史；同时天然适配 Agent 读取（转录即历史）。
全屏版保留在 tui.py（`sim_train tui --full`），限支持全屏重绘的终端。
"""
import sys

from . import curve, errors, journal, views
from .render import Palette, auto_width, color_enabled, table
def _record(session, line, ok, summary):
    # 台账记录（隔离异常：磁盘故障不打断交互循环，且命令已执行仍要落账）
    try:
        journal.record(session, line, ok=ok, summary=summary, source="console")
    except Exception as e:
        print("\u26a0 \u8d26\u53f0\u5199\u5165\u5931\u8d25\uff08\u4e0d\u5f71\u54cd\u672c\u6b21\u64cd\u4f5c\uff09\uff1a%s" % e, flush=True)


HELP = """命令：
  n [k]      推进 k 根 K 线（默认 1）
  b <股数>    买入（整手，100 股起）
  ba <金额>   按金额买入（自动整手）
  s <股数>    卖出（T+1：当日买入次日可卖）
  f          结算并锁定本尝试
  r          同行情重练（尝试 +1，解锁）
  rep        尝试对比报表
  st         重印状态面板
  bars [k]   只看最近 k 根 K 线（表格，看精确数值）
  k [k]      最近 k 根 K 线蜡烛图（默认 15 根）
  cv <代码>  净值曲线对比（逗号分隔多只，如 cv 601138.SH,601398.SH [频率] [起日]）
  ?          帮助
  q          退出"""


def dispatch(session, text, pal=None):
    """执行一条命令 → (提示信息, 附加视图文本|None)

    业务逻辑全在 Session（AGENTS.md 产品方向约定一：界面层不得藏业务逻辑）；
    本函数是 CLI/控制台/全屏 TUI 三端共用的命令语义。
    """
    pal = pal or Palette(False)
    parts = text.split()
    if not parts:
        raise errors.BadArgsError("空命令")
    cmd, args = parts[0].lower(), parts[1:]

    def need(i, cast=int):
        if len(args) <= i:
            raise errors.BadArgsError(f"{cmd} 缺少参数")
        try:
            return cast(args[i])
        except ValueError as e:
            raise errors.BadArgsError(f"{cmd} 参数无效：{args[i]!r}（{e}）")

    if cmd == "n":
        bars = session.next(need(0) if args else 1)
        if not bars:
            return ("已到区间末尾（无新 K 线），可 f 结算或 r 重练", None)
        return (f"推进 {len(bars)} 根 → 时钟 {session.state['clock'] or '区间末尾'}", None)
    if cmd == "b":
        tr = session.buy(need(0))
        return (f"买入 {tr['qty']:,} 股 @ {tr['price']:,.4f}   费用 {tr['fee']:,.2f}", None)
    if cmd == "ba":
        tr = session.buy_amount(need(0, float))
        return (f"买入 {tr['qty']:,} 股 @ {tr['price']:,.4f}   费用 {tr['fee']:,.2f}", None)
    if cmd == "s":
        tr = session.sell(need(0))
        return (f"卖出 {tr['qty']:,} 股 @ {tr['price']:,.4f}   本笔盈亏 {tr['pnl']:+,.2f}"
                f"   费用 {tr['fee']:,.2f}", None)
    if cmd == "f":
        r = session.finish()
        return (f"结算（第 {r['attempt']} 次）：收益 {r['total_return']:+.2%}   "
                f"买入持有 {r['buy_hold_return']:+.2%}   超额 {r['excess']:+.2%}",
                views.result_view(r, pal))
    if cmd == "r":
        prev = session.replay()
        if prev.get("settled", True):
            return (f"第 {prev['attempt']} 次结算 {prev['total_return']:+.2%} → "
                    f"已重置为第 {session.state['attempt']} 次尝试", None)
        return (f"本次尝试尚未推进，已直接重置为第 {session.state['attempt']} 次尝试", None)
    if cmd == "rep":
        rows = session.report_rows()
        if not rows:
            return ("尚无记录：先 n 推进、f 结算", None)
        return ("尝试对比", views.report_view(rows, name=session.name, cfg=session.cfg, pal=pal))
    if cmd == "st":
        return ("状态", None)
    if cmd == "bars":
        bars = session.recent_bars(limit=need(0) if args else 20)
        if not bars:
            return ("尚未开始（先 n 推进）", None)
        return (f"最近 {len(bars)} 根", views.bars_view(bars, flags_of=session.bar_flags,
                                                        pal=pal, limit=len(bars)))
    if cmd in ("k", "candle", "candles"):
        bars = session.recent_bars(limit=need(0) if args else 15)
        if not bars:
            return ("尚未开始（先 n 推进）", None)
        return (f"最近 {len(bars)} 根（蜡烛图）",
                views.candles_view(bars, flags_of=session.bar_flags, pal=pal,
                                   limit=len(bars),
                                   title="K 线蜡烛图 · "
                                         + views.title_of(session.cfg, session.code_name),
                                   height=14))
    if cmd in ("cv", "curve"):
        stacked = any(x in ("--stack", "--stacked") for x in args)
        style = "braille"
        for x in args:
            if x in ("--line", "--quarter", "--braille"):
                style = x[2:]
            elif x.startswith("--style="):
                style = x.split("=", 1)[1]
        if style not in views.CURVE_STYLES:
            raise errors.BadArgsError("风格可选：" + " / ".join(views.CURVE_STYLES))

        args = [x for x in args if not x.startswith("-")]
        if not args:
            raise errors.BadArgsError(                "cv 需要代码：cv 601138.SH,601398.SH [频率] [起日] [--stack]")
        freq = args[1].lower() if len(args) > 1 else "day"
        if freq not in views.FREQ_CN:
            raise errors.BadArgsError(f"频率无效：{freq}（可选 {'/'.join(views.FREQ_CN)}）")
        start = args[2] if len(args) > 2 else ""
        series, meta = curve.build_series(curve.parse_codes(args[0]), freq=freq,
                                          start=start, smooth=5, md=session.md)
        d0, d1 = meta["range"]
        text = views.curve_view(
            series, pal=pal, height=16, width=auto_width(), stacked=stacked,
            style=style,
            title=(f"净值曲线对比 · {views.FREQ_CN.get(freq, freq)}   {d0} ~ {d1}   "
                   f"起点=1.000"))
        if len(series) > 1:
            text += "\n" + table(curve.SUMMARY_HEADERS, curve.summary_rows(series),
                                 aligns=curve.SUMMARY_ALIGNS)
            text += (chr(10) + "  口径：起价/终价 = 后复权收盘价（元）；净值 = 终价 ÷ 起价（起点 1.000）")
            lead = series[0]
            for s in series[1:]:
                diff = lead["total_return"] - s["total_return"]
                who = lead if diff >= 0 else s
                text += (f"\n  相对强弱：{who['code']} 领先 "
                         f"{s['code'] if who is lead else lead['code']} "
                         f"{views.fmt_pct(abs(diff), signed=False)}")
        return (f"净值对比 {len(series)} 只（{d0} ~ {d1}）", text)
    raise errors.BadArgsError(f"未知命令：{cmd}（? 看帮助）")


def panel(session, pal=None, bars=12, with_trades=True):
    """完整面板块：状态 + 最近 K 线 + 成交（自洽，可独立阅读）"""
    pal = pal or Palette(False)
    blocks = [views.status_view(session.status(), session.cfg, pal)]
    rb = session.recent_bars(limit=bars)
    if rb:
        blocks.append(views.candles_view(rb, flags_of=session.bar_flags, pal=pal,
                                         limit=len(rb), title=f"最近 {len(rb)} 根 K 线",
                                         height=9))
    elif session.state["clock"] is None:
        blocks.append(pal.dim("  （尚未开始：输入 n 揭示第一根 K 线）"))
    if with_trades:
        trades = session.trades()
        if trades:
            blocks.append(views.trades_view(trades, pal=pal))
    return "\n".join(blocks)


def run_console(session, clear_between=False, pal=None, show_panel=True):
    """交互控制台主循环（只追加输出；q / Ctrl-D / Ctrl-C 退出）"""
    pal = pal or Palette(color_enabled())
    print(pal.bold(f"=== sim_train 控制台 · {session.name} ==="))
    print(pal.dim("只追加输出，不重绘 —— 上下滚动看到的是完整历史。"))
    print(HELP)
    if show_panel:
        print()
        print(panel(session, pal))
    while True:
        try:
            line = input(f"{session.name}> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            line = "st"
        cmd = line.split()[0].lower()
        no_panel = cmd in ("cv", "curve")     # 曲线对比是会话外视图，不叠会话面板
        if cmd in ("q", "quit", "exit"):
            break
        if cmd in ("?", "help"):
            print(HELP)
            continue
        if clear_between and sys.stdout.isatty():
            print("\033[2J\033[H", end="")
        try:
            msg, extra = dispatch(session, line, pal)
            journal.record(session.name, line, ok=True, summary=msg, source="console")
        except errors.SimError as e:
            journal.record(session.name, line, ok=False, summary=str(e), source="console")
            print(pal.red(f"✗ {e}"))
            continue
        except (ValueError, IndexError) as e:
            print(pal.red(f"✗ 参数错误：{line!r} → {e}"))
            continue
        print()
        print(pal.bold("── " + msg))
        if extra:
            print(extra)
        if not no_panel:
            print(panel(session, pal))
    print(pal.dim(f"（已退出控制台；会话 {session.name} 已落盘，可用 CLI/--json 继续）"))
    return session.name
