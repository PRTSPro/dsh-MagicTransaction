"""持仓与成交（A 股规则简化版：T+1、整手买入、佣金/印花税/滑点）"""
from dataclasses import dataclass, field


def _d(v):
    return v.date() if hasattr(v, "date") else v


@dataclass
class Position:
    lots: list = field(default_factory=list)   # [(date, qty, unit_cost)] unit_cost 含买入费用

    @property
    def qty(self):
        return sum(q for _, q, _ in self.lots)

    @property
    def avg_cost(self):
        q = self.qty
        return sum(qt * c for _, qt, c in self.lots) / q if q else 0.0

    def sellable(self, cur_date):
        return sum(q for d, q, _ in self.lots if d < cur_date)

    def reduce_fifo(self, qty):
        cost = 0.0
        while qty > 0 and self.lots:
            d, q, c = self.lots[0]
            take = min(q, qty)
            cost += take * c
            qty -= take
            if take == q:
                self.lots.pop(0)
            else:
                self.lots[0] = (d, q - take, c)
        return cost


class Portfolio:
    def __init__(self, cash, fees=None):
        self.cash = float(cash)
        self.fees = dict(fees or {})
        self.positions = {}
        self.trades = []
        self.realized_pnl = 0.0
        self.total_fees = 0.0

    def position(self, code):
        return self.positions.setdefault(code, Position())

    # ---------- 交易 ----------
    def buy(self, code, price, qty, at, note=""):
        if qty <= 0:
            raise ValueError("数量必须为正")
        lot = self.fees.get("lot", 100)
        if qty % lot:
            raise ValueError(f"买入数量须为 {lot} 的整数倍")
        eff = price * (1 + self.fees.get("slippage_bp", 0.0) / 10000.0)
        gross = eff * qty
        comm = max(gross * self.fees.get("commission_rate", 0.0),
                   self.fees.get("min_commission", 0.0))
        cost = gross + comm
        if cost > self.cash + 1e-9:
            raise ValueError(f"资金不足：需 {cost:,.2f}，现金 {self.cash:,.2f}")
        self.cash -= cost
        self.total_fees += comm
        self.position(code).lots.append((_d(at), qty, cost / qty))
        tr = {"time": str(at), "side": "buy", "qty": qty, "price": round(eff, 4),
              "gross": round(gross, 2), "fee": round(comm, 2), "note": note}
        self.trades.append(tr)
        return tr

    def sell(self, code, price, qty, at, note=""):
        if qty <= 0:
            raise ValueError("数量必须为正")
        pos = self.position(code)
        avail = pos.sellable(_d(at))
        if qty > avail:
            raise ValueError(f"可卖不足（T+1）：可卖 {avail}，请求 {qty}")
        eff = price * (1 - self.fees.get("slippage_bp", 0.0) / 10000.0)
        gross = eff * qty
        comm = max(gross * self.fees.get("commission_rate", 0.0),
                   self.fees.get("min_commission", 0.0))
        stamp = gross * self.fees.get("stamp_tax", 0.0)
        cost_basis = pos.reduce_fifo(qty)
        net = gross - comm - stamp
        self.cash += net
        self.total_fees += comm + stamp
        pnl = net - cost_basis
        self.realized_pnl += pnl
        tr = {"time": str(at), "side": "sell", "qty": qty, "price": round(eff, 4),
              "gross": round(gross, 2), "fee": round(comm + stamp, 2),
              "pnl": round(pnl, 2), "note": note}
        self.trades.append(tr)
        return tr

    # ---------- 估值 ----------
    def equity(self, marks):
        v = self.cash
        for code, pos in self.positions.items():
            if pos.qty:
                v += pos.qty * marks.get(code, 0.0)
        return v

    def snapshot(self):
        return {
            "cash": round(self.cash, 2),
            "total_fees": round(self.total_fees, 2),
            "realized_pnl": round(self.realized_pnl, 2),
            "positions": {c: {"lots": [[str(d), q, round(k, 6)] for d, q, k in p.lots]}
                          for c, p in self.positions.items()},
            "trades": self.trades,
        }

    @classmethod
    def from_snapshot(cls, data, fees=None):
        pf = cls(data["cash"], fees)
        pf.total_fees = data.get("total_fees", 0.0)
        pf.realized_pnl = data.get("realized_pnl", 0.0)
        pf.trades = data.get("trades", [])
        for code, p in data.get("positions", {}).items():
            from datetime import date
            pos = Position()
            for d, q, k in p["lots"]:
                pos.lots.append((date.fromisoformat(str(d)), q, k))
            if pos.lots:
                pf.positions[code] = pos
        return pf
