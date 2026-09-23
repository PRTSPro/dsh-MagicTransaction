"""领域视图：状态 / 结算 / 报表 / K线 / 成交 的人读渲染（CLI 与 TUI 共用）

本模块只负责「把已有数据排成人看的形状」，不含任何业务逻辑
（AGENTS.md 产品方向约定一：TUI 内不得藏业务逻辑）。
"""
from .render import (Palette, fmt_int, fmt_money, fmt_pct, fmt_price, fmt_vol,
                     grid, pad, table)

SIDE_CN = {"buy": "买入", "sell": "卖出"}
FREQ_CN = {"day": "日线", "1min": "1分钟", "5min": "5分钟",
           "15min": "15分钟", "30min": "30分钟", "60min": "60分钟"}


def title_of(cfg, code_name=""):
    """「简称(代码) 频率 区间」—— 标的带名字，频率说人话（用户反馈 2026-09-22）"""
    code = f"{code_name}({cfg.code})" if code_name else cfg.code
    return f"{code}  {FREQ_CN.get(cfg.freq, cfg.freq)}  {cfg.start}~{cfg.end}"


def status_view(st, cfg=None, pal=None):
    pal = pal or Palette(False)
    head = f"会话 {st['name']}"
    if cfg is not None:
        head += "   " + title_of(cfg, st.get("code_name"))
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


def candles_view(bars, flags_of=None, pal=None, limit=20, title="K 线（已揭示）",
                 height=9, max_width=62):
    """蜡烛图（人读形态；与 bars_view 同一数据源，零业务逻辑）。

    形状即语义 —— 阳线 ▓（满格） / 阴线 █（实心） / 平盘(十字) ━ / 影线 │ / 无价 ? ；
    非 tty、NO_COLOR 下不依赖颜色也能分辨（约定二：非交互可降级），颜色只作增强。
    每根占 2 列（实体 + 间隔），总宽超 max_width 时自动收敛根数（只看最近的）。
    """
    pal = pal or Palette(False)
    shown = list(bars)[-limit:]
    if not shown:
        return pal.dim("  （无 K 线）")
    cap = max(3, (max_width + 1) // 2)
    shown = shown[-cap:]
    n = len(shown)
    width = 2 * n - 1

    def d10(b):
        return str(b.get("time") or "")[:10]

    lows = [b.get("low") for b in shown]
    highs = [b.get("high") for b in shown]
    ok = [i for i in range(n) if lows[i] is not None and highs[i] is not None]
    if not ok:
        return pal.dim("  （K 线价格为空，无法绘图 —— 用 bars 看表格）")
    pmax = max(highs[i] for i in ok)
    pmin = min(lows[i] for i in ok)
    if pmax <= pmin:                       # 一字横盘 / 单根：防除零
        pmax = pmin + max(abs(pmin) * 0.01, 0.01)
    span = pmax - pmin
    H = max(3, int(height))

    def y(price):                          # 价格 → 行号（0=顶）
        return min(max(int(round((pmax - price) / span * (H - 1))), 0), H - 1)

    ch = [[" "] * width for _ in range(H)]
    pk = [[None] * width for _ in range(H)]

    for i, b in enumerate(shown):
        col = 2 * i
        o, c, h, l = b.get("open"), b.get("close"), b.get("high"), b.get("low")
        if o is None or c is None or h is None or l is None:
            mid = H // 2                   # NULL 价占位（源固有）→ 不猜价格
            ch[mid][col], pk[mid][col] = "?", pal.dim
            continue
        up = c >= o
        body = "━" if c == o else ("▓" if up else "█")
        paint = pal.dim if c == o else (pal.red if up else pal.green)   # A股：红涨绿跌
        for r in range(y(h), y(l) + 1):    # 影线（随后被实体覆盖）
            ch[r][col], pk[r][col] = "│", pal.dim
        for r in range(y(max(o, c)), y(min(o, c)) + 1):   # 实体（至少 1 格）
            ch[r][col], pk[r][col] = body, paint

    last_close = next((b.get("close") for b in reversed(shown)
                       if b.get("close") is not None), None)
    ylast = y(last_close) if last_close is not None else -1
    tags = {0: fmt_price(pmax), H - 1: fmt_price(pmin)}
    if ylast >= 0:
        tags[ylast] = fmt_price(last_close) + " *"          # * = 最新价
    axw = max(len(t) for t in tags.values())

    lines = [pal.bold(title),
             pal.dim(f"  {d10(shown[0])} ~ {d10(shown[-1])} · {n} 根   "
                     f"高 {fmt_price(pmax)}  低 {fmt_price(pmin)}  最新 {fmt_price(last_close)}")]
    for r in range(H):
        row = "".join(p(c0) if p else c0 for c0, p in zip(ch[r], pk[r]))
        lines.append(("  " + row + "  " + pad(tags.get(r, ""), axw, "right")).rstrip())

    lab = [" "] * width                    # 时间轴：首/尾/中，占位冲突即放弃（不重叠）

    def put(start, text):
        if start < 0 or start + len(text) > width:
            return False
        if any(lab[start + k] != " " for k in range(len(text))):
            return False
        for k, c0 in enumerate(text):
            lab[start + k] = c0
        return True

    t0, t1, tm = d10(shown[0])[5:], d10(shown[-1])[5:], d10(shown[n // 2])[5:]
    put(0, t0)
    put(width - len(t1), t1)
    put(2 * (n // 2) - (len(tm) - 1) // 2, tm)
    lines.append(pal.dim("  " + "".join(lab).rstrip()))

    if flags_of:                           # 标记行（停牌/涨跌停等）
        fmap = [(i, flags_of(b)) for i, b in enumerate(shown)]
        fmap = [(i, fl) for i, fl in fmap if fl]
        if fmap:
            m = [" "] * width
            for i, _ in fmap:
                m[2 * i] = "▲"
            lines.append(pal.yellow("  " + "".join(m)))
            lines.append(pal.yellow("  标记 " + "；".join(
                f"{d10(shown[i])[5:]} {'/'.join(fl)}" for i, fl in fmap)))
    return "\n".join(lines)


CURVE_MARKS = ["*", "o", "x", "+", "#"]
CURVE_COLORS = ["cyan", "yellow", "blue", "red", "green"]
CURVE_LINES = [("━", "┃"), ("─", "│"), ("═", "║"), ("┅", "┇"), ("┉", "┋")]
CURVE_STYLES = ("braille", "line", "quarter")

# Braille：2×4 点/字符（分辨率 ×8）；Quarter：2×2 实心点/字符（分辨率 ×4 但线条饱满）
BRAILLE_BITS = {(0, 0): 0x01, (1, 0): 0x08, (0, 1): 0x02, (1, 1): 0x10,
                (0, 2): 0x04, (1, 2): 0x20, (0, 3): 0x40, (1, 3): 0x80}
QUARTER_BITS = {(0, 0): 1, (1, 0): 2, (0, 1): 4, (1, 1): 8}
QUARTER_CH = {0: " ", 1: "▘", 2: "▝", 3: "▀", 4: "▖", 5: "▌", 6: "▞", 7: "▛",
              8: "▗", 9: "▚", 10: "▐", 11: "▜", 12: "▄", 13: "▙", 14: "▟", 15: "█"}


def _line_plot(series, height, width, lo, hi, base=None):
    """线框折线：每列一个采样点，相邻列用 ─ ╱ ╲ │ 连成线"""
    T = len(series[0]["points"])
    grid = [[" "] * width for _ in range(height)]
    own = [[None] * width for _ in range(height)]

    def ypos(v):
        r = int(round((hi - v) / (hi - lo) * (height - 1)))
        return min(max(r, 0), height - 1)

    if base is not None:
        yb = ypos(base)
        for c in range(width):
            grid[yb][c], own[yb][c] = "┈", -1

    def put(r, c, ch, si):
        if not (0 <= r < height and 0 <= c < width):
            return
        cur = own[r][c]
        if cur is None or cur == -1:
            grid[r][c], own[r][c] = ch, si
        # 重合处保留先画的线（不打标记，避免噪声）

    for si, s in enumerate(series):
        pts = s["points"]
        ys = [ypos(pts[round(c * (T - 1) / (width - 1))][1]) for c in range(width)]
        for c in range(width - 1):
            y0, y1 = ys[c], ys[c + 1]
            dy = y1 - y0
            if dy == 0:
                put(y0, c, "─", si)
            elif abs(dy) == 1:
                put(y0, c, "╲" if dy > 0 else "╱", si)
            else:
                put(y0, c, "│", si)
                for yy in range(min(y0, y1) + 1, max(y0, y1)):
                    put(yy, c, "│", si)
        put(ys[-1], width - 1, "─", si)
    return grid, own


def _dot_plot(series, height, width, lo, hi, base=None, kind="braille", bold=True):
    """点阵栅格化（braille=2×4 点/字符；quarter=2×2 实心点/字符）

    相邻采样点线性插值连线；bold=True 时线宽 2 点 —— Braille 下这是消除
    「散点感」的关键（1 点宽时线条稀疏像点阵，2 点宽后连贯如曲线）。
    """
    DW = width * 2
    DH = height * (4 if kind == "braille" else 2)
    own = [[None] * DW for _ in range(DH)]

    def dy(v):
        r = int(round((hi - v) / (hi - lo) * (DH - 1)))
        return min(max(r, 0), DH - 1)

    if base is not None:
        yb = dy(base)
        for x in range(DW):
            own[yb][x] = -1

    T = len(series[0]["points"])
    for si, s in enumerate(series):
        pts = s["points"]
        prev = None
        for c in range(width):
            x0 = c * 2
            y0 = dy(pts[round(c * (T - 1) / (width - 1))][1])
            if prev is None:
                if own[y0][x0] in (None, -1):
                    own[y0][x0] = si
            else:
                px, py = prev
                steps = max(abs(x0 - px), abs(y0 - py), 1)
                for k in range(steps + 1):
                    t = k / steps
                    xx = int(round(px + (x0 - px) * t))
                    yy = int(round(py + (y0 - py) * t))
                    xs = (xx,) if kind == "braille" else (xx, xx + 1)
                    ys = (yy, yy + 1) if bold else (yy,)
                    for ddx in xs:
                        for ddy in ys:
                            if 0 <= ddx < DW and 0 <= ddy < DH and own[ddy][ddx] in (None, -1):
                                own[ddy][ddx] = si
            prev = (x0, y0)

    grid = [[" "] * width for _ in range(height)]
    owners = [[None] * width for _ in range(height)]
    bits = BRAILLE_BITS if kind == "braille" else QUARTER_BITS
    ystep = 4 if kind == "braille" else 2
    for cy in range(height):
        for cx in range(width):
            mask, owner = 0, None
            for (bx, by), bit in bits.items():
                x, y = cx * 2 + bx, cy * ystep + by
                if own[y][x] is not None:
                    mask |= bit
                    if own[y][x] >= 0:
                        owner = own[y][x]
            if mask:
                grid[cy][cx] = chr(0x2800 + mask) if kind == "braille" else QUARTER_CH[mask]
                owners[cy][cx] = owner
    return grid, owners


def _axis_line(points, width):
    """时间轴：首 / 中 / 尾日期，占位冲突自动让位"""
    lab = [" "] * width
    n = len(points)

    def put(start, text):
        if start < 0 or start + len(text) > width:
            return False
        if any(lab[start + k] != " " for k in range(len(text))):
            return False
        for k, ch in enumerate(text):
            lab[start + k] = ch
        return True

    def dt(i):
        return str(points[i][0])[:10][5:]

    put(0, dt(0))
    put(width - len(dt(n - 1)), dt(n - 1))
    mid = n // 2
    put(int(round(mid * (width - 1) / (n - 1))) - (len(dt(mid)) - 1) // 2, dt(mid))
    return "".join(lab).rstrip()


def curve_view(series, pal=None, height=16, width=72, title="净值对比", base=1.0,
               stacked=False, style="braille"):
    """多标的净值曲线（终端栅格化，三种风格）

    style: braille（默认，2×4 点 + 线宽 2 点，最像曲线）/ line（─ ╱ ╲ │ 线框）/
           quarter（2×2 实心块，线条最粗）
    stacked=True：每只一条独立曲线（叠加看不清时用）
    非 tty / NO_COLOR 且多标的时自动分栏（无色也能分辨，约定二）
    """
    pal = pal or Palette(False)
    if not series:
        return pal.dim("  （无数据）")
    T = len(series[0]["points"])
    if T < 2:
        return pal.dim("  （区间内不足 2 个点，无法画曲线）")

    vals = [v for s in series for _, v in s["points"]]
    lo, hi = min(vals + [base]), max(vals + [base])
    if hi <= lo:
        hi = lo + 0.01
    pad_v = (hi - lo) * 0.06
    lo, hi = lo - pad_v, hi + pad_v
    W = max(24, int(width))
    style = style if style in CURVE_STYLES else "braille"

    def raster(sub, h):
        if style == "line":
            return _line_plot(sub, h, W, lo, hi, base)
        return _dot_plot(sub, h, W, lo, hi, base, kind=style)

    def color_fn(si):
        fn = getattr(pal, series[si].get("color") or "cyan", None)
        return fn if callable(fn) else None

    def legend(s, si):
        fn = color_fn(si)
        mark = fn("●") if fn else CURVE_LINES[si % len(CURVE_LINES)][0]
        nm = s["code"] + (f" {s['name']}" if s.get("name") else "")
        lp = s.get("last_price")
        px = (f"{s['base_price']:,.2f} → {lp:,.2f}" if lp is not None
              else f"净值 {s['last']:.3f}")
        return (f"  {mark} {nm}  {px}（{fmt_pct(s['total_return'])}）"
                f"   最大回撤 {fmt_pct(s['max_drawdown'], signed=False)}"
                f"   净值高 {s['high']:.3f} 低 {s['low']:.3f}")

    def paint(grid, owners, indent="  "):
        rows = []
        for cy in range(len(grid)):
            cells = []
            for cx in range(W):
                ch = grid[cy][cx]
                if ch == " ":
                    cells.append(ch)
                    continue
                o = owners[cy][cx]
                if o is None or o < 0:
                    cells.append(pal.dim(ch))
                else:
                    fn = color_fn(o)
                    cells.append(fn(ch) if fn else ch)
            rows.append(indent + "".join(cells).rstrip())
        return rows

    lines = [pal.bold(title)]
    if stacked or (not pal.enabled and len(series) > 1):
        for si, s in enumerate(series):
            g, o = raster([s], 5)
            lines += paint(g, o)
            lines.append(legend(s, si))
        why = "分栏模式" if stacked else "无色终端：已按标的分栏"
        lines.append(pal.dim(f"  （{why}；共用纵轴 {lo:.3f}~{hi:.3f}）"))
    else:
        H = max(6, int(height))
        grid, own = raster(series, H)
        labels = {}
        for k in range(5):
            r = round(k * (H - 1) / 4)
            labels[r] = f"{hi - (hi - lo) * k / 4:.3f}"
        axw = max(len(v) for v in labels.values())
        for cy in range(H):
            cells = []
            for cx in range(W):
                ch = grid[cy][cx]
                if ch == " ":
                    cells.append(ch)
                    continue
                o = own[cy][cx]
                if o is None or o < 0:
                    cells.append(pal.dim(ch))
                else:
                    fn = color_fn(o)
                    cells.append(fn(ch) if fn else ch)
            lines.append(f"{labels.get(cy, ''):>{axw}} │" + "".join(cells).rstrip())
        lines.append(" " * axw + " └" + pal.dim(_axis_line(series[0]["points"], W)))
        for si, s in enumerate(series):
            lines.append(legend(s, si))
        hint = {"braille": "Braille 点阵 + 线宽 2 点",
                "line": "线框 ─ ╱ ╲ │",
                "quarter": "四分之一块（实心）"}[style]
        lines.append(pal.dim(f"  （{hint}；┈ = 起点基准 1.000；两线重叠处显示先列标的）"))
    if T > W * 1.5:
        lines.append(pal.dim(f"  （{T} 个点压进 {W} 列；看细节可加宽，如 --width {min(200, T)}）"))
    return "\n".join(lines)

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


def report_view(rows, name=None, cfg=None, pal=None, code_name=""):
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
        head += "   " + title_of(cfg, code_name)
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
            it["name"], it.get("code_name") or "-", it.get("code") or "-",
            FREQ_CN.get(it.get("freq"), it.get("freq") or "-"),
            fmt_int(it.get("attempt")),
            f"{it.get('revealed', 0)}/{it.get('total_bars', 0)}",
            fmt_pct(it.get("return")),
            it.get("state") or "-",
        ])

    def paint(ri, ci, text):
        if ri < 0:
            return pal.bold(text)
        if ci == 7:
            return pal.sign(items[ri].get("return"), text)
        if ci == 0 and text.strip():
            return pal.cyan(text)
        return text

    return table(["", "会话", "简称", "代码", "频率", "次", "进度", "收益", "状态"], rows,
                 aligns=["left", "left", "left", "left", "left",
                         "right", "right", "right", "left"],
                 paint=paint)


def help_view():
    return ("命令：n [k] 推进 k 根 · b <股数> 买入 · ba <金额> 按金额买入 · s <股数> 卖出\n"
            "      f 结算 · r 重练 · rep 对比报表 · st 状态 · ? 帮助 · q 退出")
