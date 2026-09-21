r"""端到端冒烟测试：建会话 → 推进 → 防前视 → 买入 → T+1 → 卖出 → 结算 → 重练 → 持久化

运行：F:\A-data\.venv\Scripts\python.exe apps/sim_train/tests/smoke_test.py
（数据目录指向临时目录，不污染真实训练记录）
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="sim_train_test_")
os.environ["SIM_TRAIN_DATA"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import duckdb  # noqa: E402

from sim_train import Session, SimConfig  # noqa: E402
from sim_train.config import DEFAULT_FEES  # noqa: E402

CODE, START, END = "600519.SH", "2024-06-03", "2024-06-28"
checks = []


def ok(name, cond, extra=""):
    checks.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


con = duckdb.connect(r"F:\A-data\minute_v2.duckdb", read_only=True)
from datetime import date  # noqa: E402

base = con.execute(
    "SELECT CAST(trade_date AS VARCHAR), close FROM day_adj "
    "WHERE ts_code = ? AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
    [CODE, date.fromisoformat(START), date.fromisoformat(END)]).fetchall()
con.close()
ok("基准数据可用", len(base) >= 7, f"{len(base)} 根")

CAP = 2_000_000
s = Session.create("smoke", SimConfig(CODE, "day", START, END, CAP))
ok("初始状态", s.state["clock"] is None and s.state["revealed"] == 0)

bars = s.next(5)
ok("推进 5 根", len(bars) == 5 and s.state["revealed"] == 5)
ok("时钟=第 5 根", str(bars[-1]["time"]) == base[4][0],
   f"{bars[-1]['time']} vs {base[4][0]}")

md = s.md
vis = md.bars(CODE, "day", asof=s.clock_dt(), start=START)
ok("防前视：只能看到 5 根", len(vis) == 5, f"{len(vis)}")
ok("防前视：时间不超过时钟", all(str(b["time"]) <= str(s.clock_dt()) for b in vis))
nxt = md.next_bar(CODE, "day", after=s.clock_dt())
ok("下一根严格晚于时钟", nxt is not None and str(nxt["time"]) > str(s.clock_dt()))

close5 = float(base[4][1])
tr = s.buy(100)
exp_eff = close5 * (1 + DEFAULT_FEES["slippage_bp"] / 10000)
comm = max(exp_eff * 100 * DEFAULT_FEES["commission_rate"], DEFAULT_FEES["min_commission"])
ok("买入价 = 收盘×(1+滑点)", abs(tr["price"] - round(exp_eff, 4)) < 1e-9,
   f"{tr['price']} vs {exp_eff}")
ok("现金扣减正确", abs(s._pf().cash - (CAP - exp_eff * 100 - comm)) < 0.01)
ok("T+1 当日不可卖", s._pf().position(CODE).sellable(s.clock_dt()) == 0)
try:
    s.sell(100)
    ok("当日卖出被拒", False)
except ValueError:
    ok("当日卖出被拒", True)

s.next(1)
ok("次日可卖", s._pf().position(CODE).sellable(s.clock_dt()) == 100)
close6 = float(base[5][1])
tr2 = s.sell(100)
exp_eff2 = close6 * (1 - DEFAULT_FEES["slippage_bp"] / 10000)
ok("卖出价 = 收盘×(1-滑点)", abs(tr2["price"] - round(exp_eff2, 4)) < 1e-9)
ok("持仓归零", s._pf().position(CODE).qty == 0)

r = s.finish()
ok("结算字段", r["trades"] == 2 and r["round_trips"] == 1 and r["bars"] == 6,
   f"trades={r['trades']}")
ok("结算入历史", len(s.state["history"]) == 1)

s.replay()
ok("重练重置", s.state["attempt"] == 2 and s.state["clock"] is None
   and s._pf().cash == CAP, f"attempt={s.state['attempt']}")

s2 = Session.load("smoke")
ok("持久化 round-trip", s2.state["attempt"] == 2 and s2.cfg.code == CODE)

print()
fails = [c for c in checks if not c[1]]
print(f"smoke: {len(checks) - len(fails)}/{len(checks)} 通过")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fails else 0)
