# -*- coding: utf-8 -*-
"""净值曲线对比：序列构建（CLI 与 TUI 控制台共用；界面层零业务逻辑）

2026-09-22 用户需求：多标的净值曲线叠加对比（例：工业富联 vs 工商银行）。

口径：
- 净值 = 后复权收盘 ÷ 区间首根收盘（起点恒为 1.000）
- 各序列按时间并集对齐，缺口用前值填充（某只停牌不会让两线错位）
- smooth 平滑只影响**绘图形状**；终值/收益/回撤/高低恒用原始序列
"""
import re
from datetime import date

from . import errors, views
from .market import MarketData

# 起价/终价 = 后复权收盘价（同单位，元）；净值 = 终价 ÷ 起价（起点 1.000）
SUMMARY_HEADERS = ["", "代码", "简称", "起价", "终价", "期间收益", "最大回撤", "净值高", "净值低"]
SUMMARY_ALIGNS = ["left", "left", "left", "right", "right", "right", "right", "right", "right"]


def parse_codes(raw):
    """代码清单：逗号/分号/空白分隔，去重保序"""
    out = []
    for part in re.split(r"[,;\s]+", raw or ""):
        c = part.strip().upper()
        if c and c not in out:
            out.append(c)
    return out


def build_series(codes, freq="day", start="", end="", smooth=5, md=None, note=None):
    """构建对齐 + 归一化的净值序列 → (series, meta)

    md   : 可传入已打开的 MarketData（控制台复用会话连接，不再开第二组）；
           为 None 时自建并在结束时关闭。
    note : 附注回调 fn(str)（"某标的区间无数据"这类），由调用方决定打到哪。
    """
    codes = list(codes or [])
    if not codes:
        raise errors.BadArgsError("需要至少一个标的代码（逗号分隔）")
    if len(codes) > len(views.CURVE_LINES):
        raise errors.BadArgsError(f"一次最多对比 {len(views.CURVE_LINES)} 只（线型种类有限）")
    end = end or date.today().isoformat()
    start = start or f"{date.today().year}-01-01"

    own = md is None
    md = md or MarketData()
    try:
        got = []
        for code in codes:
            bars = md.bars(code, freq, asof=end, start=start)
            base = next((b["close"] for b in bars if b.get("close")), None)
            if not base:
                if note:
                    note(f"⚠ {code}：{start} ~ {end} 区间无数据，已跳过")
                continue
            got.append({"code": code, "name": md.info(code).get("name") or "",
                        "base_price": base,
                        "points": [(b["time"], b["close"] / base)
                                   for b in bars if b.get("close") is not None]})
    finally:
        if own:
            md.close()
    if not got:
        raise errors.SimError(f"{start} ~ {end} 区间内没有可用数据")

    times = sorted({t for d in got for t, _ in d["points"]})      # 统一时间网格（并集）
    series = []
    for i, d in enumerate(got):
        m = dict(d["points"])
        vals, last = [], None
        for t in times:
            last = m.get(t, last)
            vals.append(last)
        first = next((v for v in vals if v is not None), None)
        raw = [first if v is None else v for v in vals]           # 起始缺口用首值回填
        n = int(smooth or 0)
        plot = raw
        if n > 1:                                                 # 平滑只改形状
            acc, plot = 0.0, []
            for k, v in enumerate(raw):
                acc += v
                if k >= n:
                    acc -= raw[k - n]
                plot.append(acc / min(k + 1, n))
        peak, mdd = raw[0], 0.0
        for v in raw:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1.0)
        series.append({
            "code": d["code"], "name": d["name"],
            "mark": views.CURVE_LINES[i % len(views.CURVE_LINES)][0],
            "color": views.CURVE_COLORS[i % len(views.CURVE_COLORS)],
            "base_price": d["base_price"], "points": list(zip(times, plot)),
            "last": raw[-1], "total_return": raw[-1] - 1.0,
            "last_price": d["base_price"] * raw[-1],
            "max_drawdown": mdd, "high": max(raw), "low": min(raw),
        })
    meta = {"freq": freq, "start": start, "end": end, "smooth": int(smooth or 0),
            "range": [str(times[0])[:10], str(times[-1])[:10]], "base": 1.0}
    return series, meta


def summary_rows(series):
    """对比表数据行（CLI 与控制台共用同一格式化）"""
    return [[s["mark"], s["code"], s["name"] or "-",
             f"{s['base_price']:,.2f}", f"{s['last_price']:,.2f}",
             views.fmt_pct(s["total_return"]),
             views.fmt_pct(s["max_drawdown"], signed=False),
             f"{s['high']:.3f}", f"{s['low']:.3f}"] for s in series]

