"""只读行情/指标访问层

防前视约定：所有公开读取方法都必须传 asof（截止时刻），SQL 一律加
「时间列 <= asof」；引擎推进只能通过 next_bar（严格晚于当前时钟）。
"""
import threading
from datetime import date, datetime

import duckdb

from .config import DB_IND, DB_V2, FREQ_SRC, IND_COLS, IND_SRC

_SHARED = None
_SHARED_LOCK = threading.RLock()


def shared():
    """进程级共享 MarketData（Web 控制台用：连接只开一次，不再每请求 connect/close）

    ⚠️ duckdb 连接**不可跨线程并发使用** —— 调用方必须持锁串行化
    （web 层已把请求处理整体串行化，见 web._serialized）。
    """
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = MarketData()
        return _SHARED


def norm_time(v, tcol):
    """按时间列类型归一：DATE 列用 date，TIMESTAMP 列用 datetime"""
    if v is None:
        return None
    if isinstance(v, str):
        v = date.fromisoformat(v[:10]) if len(v) <= 10 else datetime.fromisoformat(v)
    if tcol == "trade_date" and isinstance(v, datetime):
        return v.date()
    if tcol == "trade_time" and isinstance(v, date) and not isinstance(v, datetime):
        return datetime(v.year, v.month, v.day)
    return v


def iso_time(v):
    return v.isoformat() if v is not None else None


class MarketData:
    def __init__(self, db_v2=DB_V2, db_ind=DB_IND):
        self._v2 = duckdb.connect(str(db_v2), read_only=True)
        self._ind = duckdb.connect(str(db_ind), read_only=True)
        self._info = {}

    def close(self):
        self._v2.close()
        self._ind.close()

    # ---------- 标的静态信息 ----------
    def info(self, code):
        """标的名称/板块（stock_universe，带缓存）；表不可用时返回空值"""
        if code not in self._info:
            try:
                r = self._v2.execute(
                    "SELECT name, market FROM stock_universe WHERE ts_code = ?",
                    [code]).fetchone()
            except Exception:
                r = None
            self._info[code] = {"name": r[0] if r else None,
                                "market": r[1] if r else None}
        return self._info[code]

    def prev_close(self, code, freq, at):
        """上一交易日收盘（涨跌停判定基准）：严格早于 at 所在交易日的最后一根日K"""
        d = norm_time(at, "trade_date")
        r = self._v2.execute(
            "SELECT close FROM day_adj WHERE ts_code = ? AND trade_date < ? "
            "ORDER BY trade_date DESC LIMIT 1", [code, d]).fetchone()
        return float(r[0]) if r and r[0] is not None else None

    # ---------- K 线 ----------
    def bars(self, code, freq, asof, start=None, limit=None, ascending=True):
        """[start, asof] 内的 K 线（升序返回；asof 必填，防前视）"""
        _, tab, tcol = FREQ_SRC[freq]
        asof = norm_time(asof, tcol)
        q = (f"SELECT ts_code, {tcol} AS time, open, high, low, close, vol, amount "
             f"FROM {tab} WHERE ts_code = ? AND {tcol} <= ?")
        p = [code, asof]
        if start is not None:
            q += f" AND {tcol} >= ?"
            p.append(norm_time(start, tcol))
        q += f" ORDER BY {tcol} {'ASC' if ascending else 'DESC'}"
        if limit:
            q += f" LIMIT {int(limit)}"
        rows = self._v2.execute(q, p).fetchall()
        cols = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
        return [dict(zip(cols, r)) for r in rows]

    def next_bar(self, code, freq, after=None, start=None, until=None):
        """严格晚于 after 的下一根；after=None 时从 start 起（引擎专用）"""
        _, tab, tcol = FREQ_SRC[freq]
        cond, p = "ts_code = ?", [code]
        if after is not None:
            cond += f" AND {tcol} > ?"
            p.append(norm_time(after, tcol))
        elif start is not None:
            cond += f" AND {tcol} >= ?"
            p.append(norm_time(start, tcol))
        if until is not None:
            cond += f" AND {tcol} <= ?"
            p.append(norm_time(until, tcol))
        q = (f"SELECT ts_code, {tcol} AS time, open, high, low, close, vol, amount "
             f"FROM {tab} WHERE {cond} ORDER BY {tcol} ASC LIMIT 1")
        r = self._v2.execute(q, p).fetchone()
        if r is None:
            return None
        cols = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
        return dict(zip(cols, r))

    def bar_at(self, code, freq, at):
        """指定时刻的那一根（成交定价用；必须是已揭示的时钟）"""
        _, tab, tcol = FREQ_SRC[freq]
        q = (f"SELECT ts_code, {tcol} AS time, open, high, low, close, vol, amount "
             f"FROM {tab} WHERE ts_code = ? AND {tcol} = ? LIMIT 1")
        r = self._v2.execute(q, [code, norm_time(at, tcol)]).fetchone()
        if r is None:
            return None
        cols = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
        return dict(zip(cols, r))

    def count(self, code, freq, asof, start=None):
        _, tab, tcol = FREQ_SRC[freq]
        q = f"SELECT count(*) FROM {tab} WHERE ts_code = ? AND {tcol} <= ?"
        p = [code, norm_time(asof, tcol)]
        if start is not None:
            q += f" AND {tcol} >= ?"
            p.append(norm_time(start, tcol))
        return self._v2.execute(q, p).fetchone()[0]

    # ---------- 指标 ----------
    def indicators(self, code, freq, asof, lookback=1):
        """(asof 之前含当根) 最近 lookback 根指标，升序返回"""
        if freq not in IND_SRC:
            raise ValueError(f"指标库暂无 {freq}（可用: {sorted(IND_SRC)}）")
        _, tab, tcol = IND_SRC[freq]
        q = (f"SELECT {tcol} AS time, {', '.join(IND_COLS)} FROM {tab} "
             f"WHERE ts_code = ? AND {tcol} <= ? ORDER BY {tcol} DESC LIMIT {int(lookback)}")
        rows = self._ind.execute(q, [code, norm_time(asof, tcol)]).fetchall()
        cols = ["time"] + IND_COLS
        out = [dict(zip(cols, r)) for r in rows]
        out.reverse()
        return out
