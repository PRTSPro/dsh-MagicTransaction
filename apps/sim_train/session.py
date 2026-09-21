"""训练会话引擎：时钟推进、下单、结算、反复重练、JSON 持久化"""
import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .config import CURRENT_FILE, DEFAULT_FEES, SESSION_DIR
from .market import MarketData, iso_time, norm_time
from .portfolio import Portfolio


@dataclass
class SimConfig:
    code: str
    freq: str
    start: str
    end: str
    capital: float
    fees: dict = field(default_factory=lambda: dict(DEFAULT_FEES))
    note: str = ""

    def to_dict(self):
        return asdict(self)


def _iso(v):
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _safe(name):
    for ch in '\\/:*?"<>| ':
        name = name.replace(ch, "_")
    return name


class Session:
    def __init__(self, name, cfg: SimConfig, state: dict):
        self.name = name
        self.cfg = cfg
        self.state = state
        self._md = None

    # ---------- 构造/加载/保存 ----------
    @classmethod
    def create(cls, name, cfg: SimConfig):
        md = MarketData()
        n = md.count(cfg.code, cfg.freq, asof=norm_time(cfg.end, cls._tcol(cfg.freq)),
                     start=norm_time(cfg.start, cls._tcol(cfg.freq)))
        md.close()
        if n == 0:
            raise ValueError(f"{cfg.code} 在 {cfg.start}~{cfg.end} 无 {cfg.freq} 数据")
        state = {"attempt": 1, "clock": None, "revealed": 0,
                 "first_close": None, "last_close": None,
                 "equity_curve": [], "history": [],
                 "created_at": datetime.now().isoformat(timespec="seconds")}
        s = cls(name, cfg, state)
        s.save()
        s.set_current()
        return s

    @classmethod
    def load(cls, name):
        path = SESSION_DIR / f"{_safe(name)}.json"
        if not path.exists():
            raise FileNotFoundError(f"会话不存在: {name}（用 list 查看）")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(name, SimConfig(**data["config"]), data["state"])

    def save(self):
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        data = {"name": self.name, "config": self.cfg.to_dict(), "state": self.state,
                "updated_at": datetime.now().isoformat(timespec="seconds")}
        (SESSION_DIR / f"{_safe(self.name)}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def set_current(self):
        CURRENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        CURRENT_FILE.write_text(self.name, encoding="utf-8")

    @staticmethod
    def current_name():
        if CURRENT_FILE.exists():
            return CURRENT_FILE.read_text(encoding="utf-8").strip() or None
        return None

    @staticmethod
    def list_sessions():
        if not SESSION_DIR.exists():
            return []
        return sorted(p.stem for p in SESSION_DIR.glob("*.json"))

    @staticmethod
    def _tcol(freq):
        from .config import FREQ_SRC
        return FREQ_SRC[freq][2]

    # ---------- 运行时 ----------
    @property
    def md(self):
        if self._md is None:
            self._md = MarketData()
        return self._md

    def clock_dt(self):
        c = self.state["clock"]
        if c is None:
            return None
        return norm_time(c, self._tcol(self.cfg.freq))

    def _mark(self, close, at):
        eq = self.md_position_equity(close)
        curve = self.state["equity_curve"]
        if curve and curve[-1][0] == _iso(at):
            curve[-1][1] = round(eq, 2)
        else:
            curve.append([_iso(at), round(eq, 2)])
        self.state["last_close"] = close

    def md_position_equity(self, close):
        return self._pf().equity({self.cfg.code: close})

    def _pf(self):
        if getattr(self, "_portfolio", None) is None:
            self._portfolio = Portfolio.from_snapshot(
                self.state["portfolio"], self.cfg.fees) if "portfolio" in self.state \
                else Portfolio(self.cfg.capital, self.cfg.fees)
        return self._portfolio

    def _flush_pf(self):
        self.state["portfolio"] = self._pf().snapshot()

    # ---------- 引擎 ----------
    def next(self, n=1):
        """推进 n 根 K 线（逐根揭示），返回揭示的 K 线列表"""
        out = []
        for _ in range(n):
            bar = self.md.next_bar(self.cfg.code, self.cfg.freq, after=self.clock_dt(),
                                   start=norm_time(self.cfg.start, self._tcol(self.cfg.freq)),
                                   until=norm_time(self.cfg.end, self._tcol(self.cfg.freq)))
            if bar is None:
                break
            self.state["clock"] = _iso(bar["time"])
            self.state["revealed"] += 1
            if self.state["first_close"] is None:
                self.state["first_close"] = bar["close"]
            self._mark(bar["close"], bar["time"])
            out.append(bar)
        self._flush_pf()
        self.save()
        return out

    def _require_clock(self):
        if self.state["clock"] is None:
            raise ValueError("尚未开始：先 next 揭示第一根 K 线")
        return self.md.bar_at(self.cfg.code, self.cfg.freq, self.clock_dt())

    def buy(self, qty, note=""):
        bar = self._require_clock()
        tr = self._pf().buy(self.cfg.code, bar["close"], qty, bar["time"], note)
        self._mark(bar["close"], bar["time"])
        self._flush_pf()
        self.save()
        return tr

    def buy_amount(self, amount, note=""):
        """按金额买入：自动折算整手数量（后复权价偏高时更方便）"""
        bar = self._require_clock()
        lot = self.cfg.fees.get("lot", 100)
        eff = bar["close"] * (1 + self.cfg.fees.get("slippage_bp", 0.0) / 10000.0)
        qty = int(amount / eff / lot) * lot
        if qty <= 0:
            raise ValueError(f"金额 {amount:,.0f} 不足以买入 1 手（现价约 {eff:,.2f}）")
        return self.buy(qty, note)

    def sell(self, qty, note=""):
        bar = self._require_clock()
        tr = self._pf().sell(self.cfg.code, bar["close"], qty, bar["time"], note)
        self._mark(bar["close"], bar["time"])
        self._flush_pf()
        self.save()
        return tr

    # ---------- 结算 ----------
    def _result(self):
        pf = self._pf()
        curve = self.state["equity_curve"]
        final = curve[-1][1] if curve else self.cfg.capital
        peak, mdd = -1e18, 0.0
        for _, v in curve:
            peak = max(peak, v)
            if peak > 0:
                mdd = max(mdd, (peak - v) / peak)
        first, last = self.state["first_close"], self.state["last_close"]
        bh = (last / first - 1) if first else 0.0
        sells = [t for t in pf.trades if t["side"] == "sell"]
        wins = [t for t in sells if t.get("pnl", 0) > 0]
        return {
            "attempt": self.state["attempt"],
            "period": [self.state["equity_curve"][0][0] if curve else None,
                       self.state["clock"]],
            "bars": self.state["revealed"],
            "capital": self.cfg.capital,
            "final_equity": round(final, 2),
            "total_return": round(final / self.cfg.capital - 1, 6),
            "buy_hold_return": round(bh, 6),
            "excess": round(final / self.cfg.capital - 1 - bh, 6),
            "max_drawdown": round(mdd, 6),
            "trades": len(pf.trades),
            "round_trips": len(sells),
            "win_rate": round(len(wins) / len(sells), 4) if sells else None,
            "realized_pnl": round(pf.realized_pnl, 2),
            "total_fees": round(pf.total_fees, 2),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }

    def finish(self):
        res = self._result()
        hist = self.state["history"]
        if hist and hist[-1].get("attempt") == self.state["attempt"]:
            hist[-1] = res
        else:
            hist.append(res)
        self.save()
        return res

    def replay(self):
        """同一行情重练：结算当前尝试并入历史，状态重置，尝试次数 +1"""
        prev = self.finish()
        self.state.update({"attempt": self.state["attempt"] + 1, "clock": None,
                           "revealed": 0, "first_close": None, "last_close": None,
                           "equity_curve": []})
        self.state.pop("portfolio", None)
        self._portfolio = None
        self.save()
        return prev

    def status(self):
        pf = self._pf()
        pos = pf.position(self.cfg.code)
        clock = self.state["clock"]
        cur = norm_time(clock, self._tcol(self.cfg.freq)) if clock else None
        last = self.state.get("last_close")
        eq = pf.equity({self.cfg.code: last}) if last else self.cfg.capital
        total_bars = self.md.count(self.cfg.code, self.cfg.freq,
                                   asof=norm_time(self.cfg.end, self._tcol(self.cfg.freq)),
                                   start=norm_time(self.cfg.start, self._tcol(self.cfg.freq)))
        return {
            "name": self.name, "attempt": self.state["attempt"], "clock": clock,
            "revealed": self.state["revealed"], "total_bars": total_bars,
            "cash": round(pf.cash, 2), "qty": pos.qty,
            "sellable": pos.sellable(cur) if cur else 0,
            "avg_cost": round(pos.avg_cost, 4) if pos.qty else None,
            "last_close": last, "equity": round(eq, 2),
            "return": round(eq / self.cfg.capital - 1, 6),
            "trades": len(pf.trades),
        }
