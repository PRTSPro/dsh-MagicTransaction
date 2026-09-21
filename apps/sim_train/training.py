"""指标形态训练：看指标判断方向，事后揭示评分（不下单）"""
import json
import random
from datetime import datetime

from .config import IND_COLS, TRAIN_LOG
from .market import iso_time, norm_time


class IndTrainer:
    def __init__(self, md, code, freq="day", start=None, end=None,
                 window=60, ahead=5, shuffle=False, seed=None):
        self.md = md
        self.code, self.freq = code, freq
        self.window, self.ahead = window, ahead
        tcol = "trade_date" if freq == "day" else "trade_time"
        lo = norm_time(start, tcol) if start else None
        hi = norm_time(end, tcol)
        self.bars = md.bars(code, freq, asof=hi, start=lo)
        if len(self.bars) < window + ahead + 1:
            raise ValueError(f"数据不足：{len(self.bars)} 根 < window({window})+ahead({ahead})+1")
        inds = md.indicators(code, freq, asof=hi, lookback=10 ** 6)
        self.inds = {str(r["time"]): r for r in inds}
        self.items = list(range(window - 1, len(self.bars) - ahead))
        if shuffle:
            random.Random(seed).shuffle(self.items)

    def total(self):
        return len(self.items)

    def question(self, k):
        i = self.items[k]
        bar = self.bars[i]
        ind = self.inds.get(str(bar["time"]), {})
        return {"k": k, "i": i, "time": iso_time(bar["time"]), "close": bar["close"],
                "ind": {c: ind.get(c) for c in IND_COLS},
                "recent": [(iso_time(b["time"]), b["close"])
                           for b in self.bars[max(0, i - 4):i + 1]]}

    def answer(self, k, direction):
        q = self.question(k)
        i = q["i"]
        fut = self.bars[i + 1:i + 1 + self.ahead]
        ret = fut[-1]["close"] / q["close"] - 1
        if direction == "涨":
            correct = ret > 0
        elif direction == "跌":
            correct = ret < 0
        else:
            correct = abs(ret) < 0.002
        return {"question": q, "direction": direction, "future_return": ret,
                "correct": correct, "future": [(iso_time(b["time"]), b["close"]) for b in fut]}


def save_summary(code, freq, stats):
    TRAIN_LOG.parent.mkdir(parents=True, exist_ok=True)
    rec = {"at": datetime.now().isoformat(timespec="seconds"),
           "code": code, "freq": freq, **stats}
    with open(TRAIN_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
