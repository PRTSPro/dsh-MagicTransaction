"""Textual TUI 面板：交易模拟训练（人类视图）

约定（AGENTS.md 产品方向）：
- 业务逻辑全在 Session，本模块只做渲染 + 按键/命令分发
- 与 CLI/--json 共用同一份状态（会话 JSON 落盘），三端看到的是同一个世界
- 非 tty 场景由 CLI 层降级，不会走到这里
"""
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Footer, Header, Input, RichLog, Static

from . import console, errors, views
from .render import Palette
from .session import Session

CMD_HELP = "命令：n [k] 推进 · b <股数> 买入 · ba <金额> 买入 · s <股数> 卖出 · f 结算 · r 重练 · rep 报表 · ? 帮助 · q 退出"


class SimTrainApp(App):
    CSS = """
    Screen { layout: vertical; }
    #body { layout: horizontal; height: 1fr; }
    #left { width: 58%; }
    #right { width: 42%; }
    #bars { height: 1fr; border: round cyan; }
    #log { height: 8; border: round grey; }
    #account { height: auto; border: round green; padding: 0 1; }
    #trades { height: 1fr; border: round yellow; }
    """
    BINDINGS = [
        Binding("ctrl+c", "quit", "退出"),
        Binding("ctrl+r", "refresh", "刷新"),
    ]

    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.pal = Palette(False)  # TUI 内部由 textual 上色，不用 ANSI

    # ---------- 布局 ----------
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="left"):
                yield DataTable(id="bars")
                yield RichLog(id="log", markup=False, wrap=True)
            with Vertical(id="right"):
                yield Static(id="account")
                yield DataTable(id="trades")
        yield Input(placeholder=CMD_HELP, id="cmd")
        yield Footer()

    def on_mount(self):
        s = self.session
        self.title = f"sim_train · {s.name}"
        self.sub_title = f"{s.cfg.code}  {s.cfg.freq}  {s.cfg.start}~{s.cfg.end}"
        self.query_one("#bars", DataTable).add_columns("时间", "开", "高", "低", "收", "量", "标记")
        self.query_one("#trades", DataTable).add_columns("时间", "方向", "数量", "价格", "费用", "盈亏")
        self.refresh_panels()
        self.log_line(CMD_HELP)

    def on_unmount(self):
        self.session.close()

    # ---------- 面板刷新 ----------
    def account_text(self, st) -> str:
        state = "已结算" if st["finished"] else ("进行中" if st["clock"] else "未开始")
        tag = f"   [{'/'.join(st['flags'])}]" if st["flags"] else ""
        avg = f"{st['avg_cost']:,.4f}" if st["avg_cost"] else "-"
        last = f"{st['last_close']:,.2f}" if st["last_close"] else "-"
        return "\n".join([
            f"第 {st['attempt']} 次尝试 · {state}",
            f"时钟 {st['clock'] or '-'}   已揭示 {st['revealed']}/{st['total_bars']} 根{tag}",
            "",
            f"现金    {st['cash']:,.2f}",
            f"持仓    {st['qty']:,} 股（可卖 {st['sellable']:,}）",
            f"均价    {avg}",
            f"最新价  {last}",
            f"总资产  {st['equity']:,.2f}",
            f"收益    {st['return']:+.2%}",
        ])

    def refresh_panels(self):
        s = self.session
        st = s.status()
        self.query_one("#account", Static).update(self.account_text(st))
        bars = self.query_one("#bars", DataTable)
        bars.clear()
        for b in s.recent_bars(limit=18):
            flags = s.bar_flags(b)
            bars.add_row(
                str(b["time"]),
                f"{b['open']:,.2f}" if b["open"] is not None else "-",
                f"{b['high']:,.2f}" if b["high"] is not None else "-",
                f"{b['low']:,.2f}" if b["low"] is not None else "-",
                f"{b['close']:,.2f}" if b["close"] is not None else "-",
                views.fmt_vol(b["vol"]),
                "/".join(flags),
            )
        trades = self.query_one("#trades", DataTable)
        trades.clear()
        for t in s.trades():
            pnl = t.get("pnl")
            trades.add_row(str(t["time"]), views.SIDE_CN.get(t["side"], t["side"]),
                           f"{t['qty']:,}", f"{t['price']:,.4f}", f"{t['fee']:,.2f}",
                           "-" if pnl is None else f"{pnl:+,.2f}")
        self.query_one("#cmd", Input).focus()

    def log_line(self, text):
        self.query_one("#log", RichLog).write(text)

    # ---------- 命令分发（TUI 的唯一入口；测试直接调用本方法） ----------
    def on_input_submitted(self, event: Input.Submitted):
        value = event.value.strip()
        self.query_one("#cmd", Input).value = ""
        self.run_command(value)

    def run_command(self, text: str):
        """命令分发：语义统一走 console.dispatch（本类只负责渲染与按键）"""
        if not text:
            return
        first = text.split()[0].lower()
        if first in ("q", "quit", "exit"):
            self.exit()
            return
        if first in ("?", "help"):
            self.log_line(views.help_view())
            self.refresh_panels()
            return
        try:
            msg, extra = console.dispatch(self.session, text, self.pal)
        except errors.SimError as e:
            self.log_line(f"✗ {e}")
        except (IndexError, ValueError) as e:
            self.log_line(f"✗ 参数错误：{text!r} → {e}")
        else:
            self.log_line(msg)
            if extra:
                for line in extra.splitlines():
                    self.log_line(line)
        self.refresh_panels()

    def _legacy_run_command(self, text: str):
        if not text:
            return
        parts = text.split()
        cmd, args = parts[0].lower(), parts[1:]
        try:
            if cmd in ("q", "quit", "exit"):
                self.exit()
                return
            if cmd in ("?", "help"):
                self.log_line(views.help_view())
            elif cmd == "n":
                k = int(args[0]) if args else 1
                bars = self.session.next(k)
                self.log_line(f"推进 {len(bars)} 根 → 时钟 {self.session.state['clock'] or '区间末尾'}")
            elif cmd == "b":
                tr = self.session.buy(int(args[0]))
                self.log_line(f"买入 {tr['qty']:,} 股 @ {tr['price']:,.4f}   费用 {tr['fee']:,.2f}")
            elif cmd == "ba":
                tr = self.session.buy_amount(float(args[0]))
                self.log_line(f"买入 {tr['qty']:,} 股 @ {tr['price']:,.4f}   费用 {tr['fee']:,.2f}")
            elif cmd == "s":
                tr = self.session.sell(int(args[0]))
                self.log_line(f"卖出 {tr['qty']:,} 股 @ {tr['price']:,.4f}   "
                              f"本笔盈亏 {tr['pnl']:+,.2f}   费用 {tr['fee']:,.2f}")
            elif cmd in ("f", "finish"):
                r = self.session.finish()
                self.log_line(f"结算（第 {r['attempt']} 次）：收益 {r['total_return']:+.2%}   "
                              f"买入持有 {r['buy_hold_return']:+.2%}   超额 {r['excess']:+.2%}   "
                              f"回撤 {r['max_drawdown']:.2%}   费用 {r['total_fees']:,.2f}")
            elif cmd in ("r", "replay"):
                prev = self.session.replay()
                self.log_line(f"第 {prev['attempt']} 次结算 {prev['total_return']:+.2%} → "
                              f"已重置为第 {self.session.state['attempt']} 次尝试")
            elif cmd in ("rep", "report"):
                rows = self.session.report_rows()
                if rows:
                    self.log_line(views.report_view(rows, name=self.session.name,
                                                    cfg=self.session.cfg))
                else:
                    self.log_line("尚无记录：先 n 推进、f 结算")
            elif cmd in ("st", "status"):
                self.log_line("状态已刷新")
            else:
                self.log_line(f"未知命令：{cmd}（? 看帮助）")
        except errors.SimError as e:
            self.log_line(f"✗ {e}")
        except (IndexError, ValueError) as e:
            self.log_line(f"✗ 参数错误：{text!r} → {e}")
        self.refresh_panels()


def run_tui(session: Session):
    """启动 TUI 面板（阻塞直到用户退出）"""
    SimTrainApp(session).run()
