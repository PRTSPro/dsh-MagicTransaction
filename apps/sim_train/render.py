"""通用渲染原语：显示宽度对齐、表格、颜色、数值格式

约定（AGENTS.md「产品方向」第三条）：中文按**显示宽度**对齐，不能用 len() 补位；
颜色只在 tty 且未设 NO_COLOR 时启用；着色可在补位前后任意时机进行 ——
disp_width 会剥掉 ANSI 序列再测宽，故着色不会破坏对齐。
"""
import os
import re
import sys
import unicodedata

ANSI_RE = re.compile(r"\033\[[0-9;]*[A-Za-z]")


def strip_ansi(s):
    return ANSI_RE.sub("", str(s))


def disp_width(s):
    """终端显示宽度（CJK 宽/全角字符算 2，ANSI 序列不计）"""
    w = 0
    for ch in strip_ansi(s):
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def truncate(s, width, ellipsis="…"):
    """按显示宽度截断（超出加省略号）"""
    s = str(s)
    if disp_width(s) <= width:
        return s
    limit = width - disp_width(ellipsis)
    out, w = "", 0
    for ch in strip_ansi(s):
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > limit:
            break
        out += ch
        w += cw
    return out + ellipsis


def pad(s, width, align="left"):
    """按显示宽度补位（含 ANSI 也安全）"""
    s = str(s)
    gap = width - disp_width(s)
    if gap <= 0:
        return s
    if align == "right":
        return " " * gap + s
    if align == "center":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


class Palette:
    """ANSI 着色；enabled=False 时全部退化为原文"""

    def __init__(self, enabled=True):
        self.enabled = bool(enabled)

    def _wrap(self, code, s):
        return f"\033[{code}m{s}\033[0m" if self.enabled else str(s)

    def bold(self, s):
        return self._wrap("1", s)

    def dim(self, s):
        return self._wrap("2", s)

    def red(self, s):
        return self._wrap("31", s)

    def green(self, s):
        return self._wrap("32", s)

    def yellow(self, s):
        return self._wrap("33", s)

    def blue(self, s):
        return self._wrap("34", s)

    def cyan(self, s):
        return self._wrap("36", s)

    def sign(self, v, s=None):
        """按正负着色：**A 股口径 —— 正(涨/盈)红 / 负(跌/亏)绿 / 零灰**
        （2026-09-22 用户拍板，全项目统一；原「正绿负红」通用口径废止）"""
        s = str(v) if s is None else s
        if not isinstance(v, (int, float)):
            return s
        if v > 0:
            return self.red(s)
        if v < 0:
            return self.green(s)
        return self.dim(s)


def auto_width(fallback=72, reserve=12, low=40, high=200):
    """按终端实际列数算图表宽度（拿不到时回退 fallback）

    2026-09-22：曲线图在窄宽度下会挤成一团，改为自动适配终端宽度。
    """
    try:
        import shutil
        cols = shutil.get_terminal_size().columns
        return max(low, min(cols - reserve, high))
    except Exception:
        return fallback


def color_enabled(stream=None, force_off=False):
    stream = stream if stream is not None else sys.stdout
    if force_off or os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def fmt_int(v):
    return "-" if v is None else f"{v:,}"


def fmt_money(v, dp=2):
    return "-" if v is None else f"{v:,.{dp}f}"


def fmt_price(v, dp=2):
    return "-" if v is None else f"{v:,.{dp}f}"


def fmt_pct(v, dp=2, signed=True):
    if v is None:
        return "-"
    return f"{v:+.{dp}%}" if signed else f"{v:.{dp}%}"


def fmt_vol(v):
    """成交量：亿 / 万 分级（原始单位=股）"""
    if v is None:
        return "-"
    if v >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"{v / 1e4:.1f}万"
    return f"{v:,.0f}"


def table(headers, rows, aligns=None, paint=None, title=None):
    """带边框表格；paint(ri, ci, text) 在补位后着色（ri=-1 为表头）"""
    headers = [str(h) for h in headers]
    n = len(headers)
    aligns = list(aligns or ["left"] * n)
    body = [[str(c) for c in r] for r in rows]
    widths = [disp_width(h) for h in headers]
    for r in body:
        for i in range(n):
            widths[i] = max(widths[i], disp_width(r[i]))

    def rule(left, mid, right):
        return left + mid.join("─" * (w + 2) for w in widths) + right

    def render_row(cells, ri):
        out = []
        for i, c in enumerate(cells):
            t = pad(c, widths[i], aligns[i])
            out.append(paint(ri, i, t) if paint else t)
        return "│ " + " │ ".join(out) + " │"

    lines = []
    if title:
        lines.append(title)
    lines.append(rule("┌", "┬", "┐"))
    lines.append(render_row(headers, -1))
    lines.append(rule("├", "┼", "┤"))
    for ri, r in enumerate(body):
        lines.append(render_row(r, ri))
    lines.append(rule("└", "┴", "┘"))
    return "\n".join(lines)


def grid(pairs, cols=2, indent="  "):
    """键值网格：[(标签, 值), ...] 排成 cols 列，标签/值列各自对齐"""
    pairs = [(str(k), str(v)) for k, v in pairs]
    per = (len(pairs) + cols - 1) // cols
    columns = [pairs[i * per:(i + 1) * per] for i in range(cols)]
    lw = max((disp_width(k) for k, _ in pairs), default=0)
    vw = max((disp_width(v) for _, v in pairs), default=0)
    lines = []
    for row in range(per):
        cells = []
        for col in columns:
            if row < len(col):
                k, v = col[row]
                cells.append(indent + pad(k, lw) + "  " + pad(v, vw, "right"))
            else:
                cells.append(" " * (disp_width(indent) + lw + 2 + vw))
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines)


def rule(width=52, ch="─", title=None):
    if title:
        head = f"── {title} "
        return head + ch * max(0, width - disp_width(head))
    return ch * width
