# -*- coding: utf-8 -*-
r"""test_intraday.py —— 5m 事件引擎的离线单测（**不联网**；除 `load_spec` 读策略文件外不碰盘）。

跑法：`%PY% apps\live_crypto\tests\test_intraday.py`（rc=0 全绿 / rc=1 有 FAIL）

## 判据取向（每条都能变红）

| 组 | 判什么 | 改回错误实现会怎么红 |
|:--|:--|:--|
| S1 | `signal_at` == 策略 SQL 的同式窗口计算（DuckDB oracle 逐根比对）| 阈值/窗口/样本标准差写错 ⇒ 命中集合不同 |
| S2 | `judge_exit` 优先级 sl > trail > expiry；entry bar 可判 sl、不可判 trail | 顺序反了 ⇒ `reason` 不同 |
| S3 | `roll_max_high` 只累加到"上一根"（当前 bar 不参与当轮 trail 判定）| 提前累加 ⇒ 早一根触发 trail |
| S4 | `guard_profile`：intraday + live ⇒ raise；intraday + testnet ⇒ 放行 | 删守卫 ⇒ 实盘能拿到 5x |
| S5 | `RiskLimits.intraday_testnet()` 三档值 + `from_env` 只取更严 | 写反 min() ⇒ env 能放宽 |
| S6 | 端到端：触发→入场→止损出场；同 bar 重跑幂等；层封顶 | 幂等闸/封顶坏了 ⇒ 重复开仓 |
| S7 | `make_cid` 长度 ≤36 且字符集合法 | 超长 ⇒ 币安 -4015 |
"""
from __future__ import annotations

import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import intraday as I  # noqa: E402
from live_crypto import risk as R  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def chk_true(name: str, got) -> None:
    chk(name, bool(got), True)


BAR = 300_000
T0 = 1_759_000_000_000 // BAR * BAR          # 对齐到 5m 边界


def mk_bars(closes: list[float], highs: list[float] | None = None,
            lows: list[float] | None = None) -> list[dict]:
    out = []
    for i, c in enumerate(closes):
        h = (highs[i] if highs else c * 1.001)
        lo = (lows[i] if lows else c * 0.999)
        o = closes[i - 1] if i else c
        out.append({"t": T0 + i * BAR, "o": o, "h": h, "l": lo, "c": c,
                    "v": 100.0, "ct": T0 + i * BAR + BAR - 1})
    return out


# ───────────────────── S1：signal_at == 策略 SQL ─────────────────────
print("=== S1 signal_at vs 策略 SQL（DuckDB oracle）===")
import random  # noqa: E402

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

random.seed(7)
closes = [100.0]
for _ in range(399):
    r = random.gauss(0, 0.004)
    if random.random() < 0.03:                 # 3% 的 bar 来一次急跌
        r -= random.uniform(0.02, 0.05)
    closes.append(max(1.0, closes[-1] * (1 + r)))
bars = mk_bars(closes)
layer = {"drop_thr": 0.02, "bb_w": 120, "bb_k": 2.0}
thr, bw, k = layer["drop_thr"], layer["bb_w"], layer["bb_k"]

df = pd.DataFrame([{"ts_code": "X", "time": pd.Timestamp(b["t"], unit="ms", tz="UTC").tz_localize(None),
                    "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in bars])
con = duckdb.connect()
con.register("bars", df)
sql = f"""
WITH base AS (
  SELECT time, close,
         close / lag(close,1) OVER (ORDER BY time) - 1.0 AS r1,
         avg(close) OVER (ORDER BY time ROWS BETWEEN {bw - 1} PRECEDING AND CURRENT ROW) AS ma,
         stddev_samp(close) OVER (ORDER BY time ROWS BETWEEN {bw - 1} PRECEDING AND CURRENT ROW) AS sd
  FROM bars
)
SELECT time, r1, ma, sd,
       (r1 <= -{thr} AND sd > 0 AND close <= ma - {k}*sd) AS hit
FROM base ORDER BY time
"""
rows = con.execute(sql).fetchall()
con.close()
# ⚠️ **口径差异（有意，不是 bug）**：策略 SQL 的窗口 `ROWS BETWEEN 119 PRECEDING AND
#    CURRENT ROW` 在行数不足时按"可用行"算 ⇒ 前 119 根也有非 NULL 的 ma/sd。而策略实跑时
#    那些行全在 `trade_start`（2024-02-01）之前、被 `entry_time >= start` 过滤掉 ⇒ 从不产生交易。
#    实时引擎没有 trade_start 概念，所以要求**满 120 根历史**才算信号（fail-closed：
#    启动后前 10 小时不出手）。比对时把前 bw-1 根剔除，其余必须逐根一致。
sql_hits = [i for i, r in enumerate(rows) if r[4] is True]
sql_hits_full = [h for h in sql_hits if h >= bw - 1]
py_hits = [i for i in range(len(bars)) if I.signal_at(bars, i, layer)["hit"]]
chk("命中集合与 SQL 逐根一致（满窗口段）", py_hits, sql_hits_full)
chk_true("SQL 在不满窗口段确有命中（差异是真实的，不是空转）",
         len([h for h in sql_hits if h < bw - 1]) > 0)
chk_true("样本里有命中（判据不是空转）", len(sql_hits_full) > 3)
# 数据不足的前 120 根必须不算命中（NULL 语义）
chk("前 bb_w-1 根不命中", [h for h in py_hits if h < bw - 1], [])
chk("前 bb_w-1 根 ok=False", I.signal_at(bars, bw - 2, layer)["ok"], False)
chk("第 bb_w-1 根 ok=True", I.signal_at(bars, bw - 1, layer)["ok"], True)
# r1/ma/sd 数值对得上（同一根）
i0 = max(py_hits[0], bw - 1)
s = I.signal_at(bars, i0, layer)
chk("r1 与 SQL 一致", round(s["r1"], 12), round(float(rows[i0][1]), 12))
chk("ma 与 SQL 一致", round(s["ma"], 9), round(float(rows[i0][2]), 9))
chk("sd 与 SQL 一致", round(s["sd"], 9), round(float(rows[i0][3]), 9))

# ───────────────────── S2/S3：出场判定 ─────────────────────
print("=== S2/S3 出场判定 ===")
lay = {"arm": 0.02, "trail": 0.015}
ev = {"entry_px": 100.0, "stop_px": 98.0, "max_high": None,
      "entry_bar_ms": T0, "planned_exit_ms": T0 + 2 * BAR}
b0 = {"t": T0, "o": 100, "h": 101, "l": 99.5, "c": 100.5}
chk("entry bar 不判 trail（max_high=None）", I.judge_exit(ev, b0, lay), None)
chk("max_high 首根 = 本根 high", I.roll_max_high(ev, b0), 101.0)
ev["max_high"] = 101.0
b1 = {"t": T0 + BAR, "o": 100.5, "h": 100.8, "l": 97.5, "c": 99.0}     # low 打穿 98.0
chk("止损优先于移动止盈", I.judge_exit(ev, b1, lay), "sl")
b1b = {"t": T0 + BAR, "o": 100.5, "h": 100.8, "l": 99.0, "c": 99.0}
chk("未触发 arm 时不判 trail（max_high 101 < 100*1.02=102）",
    I.judge_exit(ev, b1b, lay), None)
ev["max_high"] = 102.5                      # 此前最高 ≥ 100*(1+2%)
b2 = {"t": T0 + BAR, "o": 100.5, "h": 100.8, "l": 99.0, "c": 101.0}   # 101.0 > 102.5*0.985=100.9625
chk("最高 102.5、close 101.0 未破 trail 线", I.judge_exit(ev, b2, lay), None)
b3 = {"t": T0 + BAR, "o": 100.5, "h": 100.8, "l": 99.0, "c": 100.9}   # 100.9 < 100.9625
chk("close 100.9 破 trail 线 ⇒ trail", I.judge_exit(ev, b3, lay), "trail")
# 到期：用一笔"最高没到 arm 线"的仓，保证 trail 不会先命中
ev_x = {"entry_px": 100.0, "stop_px": 90.0, "max_high": 100.5,
        "entry_bar_ms": T0, "planned_exit_ms": T0 + 2 * BAR}
b4 = {"t": T0 + 2 * BAR, "o": 100, "h": 100.2, "l": 99.5, "c": 100.0}
chk("到 planned_exit 判 expiry", I.judge_exit(ev_x, b4, lay), "expiry")
chk("早于 entry bar 不判", I.judge_exit(ev, {"t": T0 - BAR, "h": 999, "l": 1, "c": 1}, lay), None)
# 当前 bar 的 high 不参与当轮 trail（roll 在 judge 之后）
ev2 = {"entry_px": 100.0, "stop_px": 90.0, "max_high": None,
       "entry_bar_ms": T0, "planned_exit_ms": T0 + 99 * BAR}
bb = {"t": T0, "o": 100, "h": 103, "l": 99.9, "c": 102.9}
chk("当轮 high 涨到 103 也不立刻判 trail", I.judge_exit(ev2, bb, lay), None)

# ───────────────────── S4：testnet-only 守卫 ─────────────────────
print("=== S4 风控档守卫 ===")
try:
    R.guard_profile("intraday", "live")
    chk("intraday+live 必须 raise", "没抛", "raise")
except RuntimeError as e:
    chk_true("intraday+live 抛 RuntimeError 且点明 testnet", "testnet" in str(e))
R.guard_profile("intraday", "testnet")
chk("intraday+testnet 放行", True, True)
R.guard_profile("conservative", "live")
chk("conservative+live 放行", True, True)
try:
    R.guard_profile("yolo", "testnet")
    chk("未知档必须 raise", "没抛", "raise")
except RuntimeError:
    chk("未知档 raise", True, True)

# ───────────────────── S5：intraday 档值 + env 只许更严 ─────────────────────
print("=== S5 intraday 风控档 ===")
li = R.RiskLimits.intraday_testnet()
# 🔴 2026-11-01 改（DEF-20261031-14）：3.80 → 1.60。3.80 配 `max_leverage=2.0` 数学上不可达
#    （保证金×杠杆只有 2 倍权益）⇒ R_GROSS 永远拦不到单。1.60 = 在跑策略满配 1.55 + 余量。
chk("intraday max_gross_ratio（老板 2026-11-02：1.60 → 10）", li.max_gross_ratio, 10.0)
chk("intraday 敞口闸显式关闭（10>杠杆5 数学不可达 ⇒ 声明不拦）", li.gross_cap_enforced, False)
chk("intraday max_leverage", li.max_leverage, 5.0)
chk("intraday max_notional = 权益基数", li.max_notional, 10_000.0)
chk("intraday 日亏阈值不放宽", li.daily_loss_halt, R.RiskLimits().daily_loss_halt)
chk("intraday 单日笔数不放宽", li.max_orders_per_day, R.RiskLimits().max_orders_per_day)
le = R.RiskLimits.from_env({"ADATA_RISK_PROFILE": "intraday",
                            "ADATA_RISK_MAX_GROSS": "5.0",
                            "ADATA_RISK_MAX_LEVERAGE": "10"})
chk("env 放宽 gross 无效（取更严：5.0 < 缺省 10）", le.max_gross_ratio, 5.0)
chk("env 放宽杠杆无效（取更严）", le.max_leverage, 5.0)
# 收紧必须用 **比缺省更小** 的值（缺省已从 3.80 降到 1.60，2.0 现在算"放宽"）
le2 = R.RiskLimits.from_env({"ADATA_RISK_PROFILE": "intraday", "ADATA_RISK_MAX_GROSS": "1.2"})
chk("env 收紧 gross 生效", le2.max_gross_ratio, 1.2)
# 用缺省值做基准（老板 2026-10-28 把保守档杠杆缺省抬到 2）
chk("conservative 档不被 intraday 污染",
    R.RiskLimits.from_env({}).max_leverage, R.RiskLimits().max_leverage)

# ───────────────────── S6：端到端（fake 交易所 + 临时台账）─────────────────────
print("=== S6 端到端 ===")


class _PlaceRes:
    def __init__(self, order: dict):
        self.order = order

    def to_dict(self) -> dict:
        return {"order": self.order}


class FakeClient:
    """最小假交易所：只实现引擎用到的方法（不联网）。

    `px_of[symbol]` 可以是数字（恒定）或 list（**按成交顺序依次消费**，用尽后沿用最后一个）
    —— 后者用于验证"入场价 / 出场价不同 ⇒ pnl 符号正确"。
    """

    def __init__(self, px_of: dict, equity: float = 5_000.0, step: str = "0.00001"):
        self.px_of = {k: (list(v) if isinstance(v, (list, tuple)) else v)
                      for k, v in px_of.items()}
        self.equity = equity
        self.step = step
        self.orders: list[dict] = []
        self.levers: dict[str, int] = {}
        self.margin_types: dict[str, str] = {}
        self._n = 0

    def _px(self, symbol: str) -> float:
        v = self.px_of.get(symbol, 100.0)
        if isinstance(v, list):
            if not v:
                return 100.0
            return float(v[0] if len(v) == 1 else v.pop(0))
        return float(v)

    def account(self) -> dict:
        return {"totalMarginBalance": self.equity, "totalWalletBalance": self.equity,
                "availableBalance": self.equity, "totalUnrealizedProfit": 0.0,
                "totalPositionInitialMargin": 0.0}

    def position_risk(self) -> list:
        return []

    def symbol_info(self, symbol: str) -> dict:
        return {"symbol": symbol, "pricePrecision": 2, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": self.step, "minQty": self.step},
            {"filterType": "MIN_NOTIONAL", "notional": "5"}]}

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        self.levers[symbol] = leverage
        return {"leverage": leverage}

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        """2026-11-02 P4：executor 会逐标的设 ISOLATED 并回读确认（假交易所照做）。"""
        self.margin_types[symbol] = str(margin_type).upper()
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def place_order(self, *, symbol: str, side: str, order_type: str = "MARKET",
                    new_client_order_id: str | None = None, quantity=None,
                    reduce_only: bool | None = None, **kw) -> _PlaceRes:
        self._n += 1
        px = self._px(symbol)
        o = {"orderId": 900000 + self._n, "symbol": symbol, "side": side,
             "status": "FILLED", "avgPrice": str(px), "executedQty": str(quantity),
             "reduceOnly": bool(reduce_only), "clientOrderId": new_client_order_id}
        self.orders.append(o)
        return _PlaceRes(o)

    def query_order(self, symbol: str, *, order_id=None, client_order_id=None) -> dict:
        return {"avgPrice": str(self.orders[-1]["avgPrice"]) if self.orders else "100"}

    def open_orders(self, symbol: str | None = None) -> list:
        return []

    def user_trades(self, symbol: str, *, start_ms=None, end_ms=None) -> list:
        return []


SPEC = {
    "name": "t_5m", "interval": "5m", "bar_ms": BAR, "symbols": ["AAAUSDT"],
    "max_positions": 6, "depth_prio": 1,
    "layer_of": {"AAAUSDT": "alts"},
    "layers": {
        "majors": {"symbols": [], "drop_thr": 0.015, "bb_w": 20, "bb_k": 2.0,
                   "hold_bars": 3, "sl": 0.03, "arm": 0.02, "trail": 0.015,
                   "lev": 5.0, "weight": 1.0, "cap": 2},
        "alts": {"symbols": ["AAAUSDT"], "drop_thr": 0.02, "bb_w": 20, "bb_k": 2.0,
                 "hold_bars": 3, "sl": 0.02, "arm": 0.02, "trail": 0.015,
                 "lev": 3.0, "weight": 0.45, "cap": 4},
    },
    "params": {},
}

# 40 根平稳 + 第 30 根急跌 3%（触发），之后继续走低打穿止损
c40 = [100.0 + (0.05 if i % 2 else -0.05) for i in range(30)]
c40.append(97.0)                                   # 第 30 根：-3% ⇒ 触发
c40 += [96.9, 96.8, 96.7, 96.6, 96.5, 96.4, 96.3, 96.2, 96.1, 96.0]
bars40 = mk_bars(c40)
tmp = Path(tempfile.mkdtemp(prefix="intraday_t_"))
os.environ["ADATA_CRYPTO_EXEC"] = "on"             # 真下单路径（fake 交易所）
os.environ["ADATA_RISK_PROFILE"] = "intraday"
os.environ.pop("ADATA_RISK_MAX_LEVERAGE", None)
os.environ.pop("ADATA_RISK_MAX_GROSS", None)
led = I.led_mod.Ledger(tmp / "ledger.duckdb")
fake = FakeClient({"AAAUSDT": [97.0, 96.0]})       # 入场 97.0、出场 96.0 ⇒ pnl 必为负

# 第 30 根收盘：只喂到第 30 根
r1 = I.run_round(env="testnet", dry_run=False, state=tmp, bars_override={"AAAUSDT": bars40[:31]},
                 spec_override=SPEC, ledger_obj=led, client=fake, reconcile_on=False,
                 now_ms=bars40[30]["ct"] + 1000)
chk("第 30 根触发入场", len([e for e in r1["entries"] if "event_id" in e]), 1)
chk("入场事件层 = alts", r1["entries"][0].get("layer"), "alts")
chk("入场杠杆 = 3x", r1["entries"][0].get("leverage"), 3.0)
chk("真下过一笔单", len(fake.orders), 1)
chk("下单方向 BUY", fake.orders[0]["side"], "BUY")
chk("设置过 3x 杠杆", fake.levers.get("AAAUSDT"), 3)
ev_open = led.open_events()
chk("台账有 1 笔 open 事件", len(ev_open), 1)
chk("止损价 = entry*(1-2%)", round(ev_open[0]["stop_px"], 6), round(97.0 * 0.98, 6))
chk("计划出场 = entry_bar + 2*bar（hold=3）",
    ev_open[0]["planned_exit_ms"] - ev_open[0]["entry_bar_ms"], 2 * BAR)
chk("幂等 cid = i<bar>-<sym>", fake.orders[0]["clientOrderId"], I.make_cid("i", bars40[30]["t"], "AAAUSDT"))

# 同一根 bar 再跑 ⇒ skipped（幂等闸）
r1b = I.run_round(env="testnet", dry_run=False, state=tmp,
                  bars_override={"AAAUSDT": bars40[:31]}, spec_override=SPEC,
                  ledger_obj=led, client=fake, reconcile_on=False,
                  now_ms=bars40[30]["ct"] + 2000)
chk("同 bar 重跑被跳过", r1b.get("skipped"), True)
chk("没有重复下单", len(fake.orders), 1)

# 第 31 根：low 打穿止损？(97*0.98=95.06；这里 bar 价 96.9，low=96.9*0.999=96.8 > 95.06 ⇒ 不触发)
r2 = I.run_round(env="testnet", dry_run=False, state=tmp,
                 bars_override={"AAAUSDT": bars40[:32]}, spec_override=SPEC,
                 ledger_obj=led, client=fake, reconcile_on=False,
                 now_ms=bars40[31]["ct"] + 1000)
chk("第 31 根没有平仓（未破止损/未到期）", len(r2["exits"]), 0)
chk("max_high 被更新", led.open_events()[0]["max_high"] > 0, True)

# 第 32 根：仍未到期（planned_exit = entry_bar+2bar = t33），也没有 trail（最高 97 < 97*1.02）
r2b = I.run_round(env="testnet", dry_run=False, state=tmp,
                  bars_override={"AAAUSDT": bars40[:33]}, spec_override=SPEC,
                  ledger_obj=led, client=fake, reconcile_on=False,
                  now_ms=bars40[32]["ct"] + 1000)
chk("第 32 根仍未平仓", len(r2b["exits"]), 0)

# 第 33 根：hold=3 ⇒ entry_bar(t31) + 2*bar = t33 到期
r3 = I.run_round(env="testnet", dry_run=False, state=tmp,
                 bars_override={"AAAUSDT": bars40[:34]}, spec_override=SPEC,
                 ledger_obj=led, client=fake, reconcile_on=False,
                 now_ms=bars40[33]["ct"] + 1000)
chk("第 33 根到期平仓", [x["reason"] for x in r3["exits"]], ["expiry"])
chk("平仓下过单", [o["side"] for o in fake.orders[1:]], ["SELL"])
chk("平仓用 reduceOnly", fake.orders[1]["reduceOnly"], True)
chk("事件已 closed", led.open_events(), [])
summ = led.event_summary()
chk("汇总：平 1 笔", summ["n_closed"], 1)
chk("汇总：pnl 为负（97→96.0 附近）", summ["pnl_closed"] < 0, True)

# 层封顶：同一层两个标的同时触发、cap=1 ⇒ 只许开一个
# （不能用"同一标的二次触发"来测 —— 那会被"同标的不重叠"先挡住，测不到 cap）
SPEC_CAP = {**SPEC, "symbols": ["AAAUSDT", "BBBUSDT"],
            "layer_of": {"AAAUSDT": "alts", "BBBUSDT": "alts"},
            "layers": {**SPEC["layers"],
                       "alts": {**SPEC["layers"]["alts"],
                                "symbols": ["AAAUSDT", "BBBUSDT"], "cap": 1}}}
tmp2 = Path(tempfile.mkdtemp(prefix="intraday_t2_"))
led2 = I.led_mod.Ledger(tmp2 / "ledger.duckdb")
fake2 = FakeClient({"AAAUSDT": 97.0, "BBBUSDT": 193.0})
cA = [100.0 + (0.05 if i % 2 else -0.05) for i in range(30)] + [97.0, 96.9, 96.8]
cB = [200.0 + (0.10 if i % 2 else -0.10) for i in range(30)] + [193.0, 192.9, 192.8]
# 两个标的的触发 bar 相同（同一时刻），强制同轮竞争；**截断到触发那根**，
# 否则"当前 bar"会变成序列末根（那里没有信号）
bars_cap = {"AAAUSDT": mk_bars(cA)[:31], "BBBUSDT": mk_bars(cB)[:31]}
r4 = I.run_round(env="testnet", dry_run=False, state=tmp2,
                 bars_override=bars_cap, spec_override=SPEC_CAP,
                 ledger_obj=led2, client=fake2, reconcile_on=False,
                 now_ms=bars_cap["AAAUSDT"][30]["ct"] + 1000)
n_entry = len([e for e in r4["entries"] if "event_id" in e])
n_skip = len([e for e in r4["entries"] if e.get("skipped") == "层并发封顶"])
chk("同层两标的只开 1 笔", n_entry, 1)
chk("另一笔被层封顶拦下", n_skip, 1)
chk("台账仍只有 1 笔 open", len(led2.open_events()), 1)

# 风控档 = conservative 时 5x 会被拒（证明档位真的在生效）
os.environ["ADATA_RISK_PROFILE"] = "conservative"
tmp3 = Path(tempfile.mkdtemp(prefix="intraday_t3_"))
led3 = I.led_mod.Ledger(tmp3 / "ledger.duckdb")
fake3 = FakeClient({"AAAUSDT": 97.0})
r5 = I.run_round(env="testnet", dry_run=False, state=tmp3, bars_override={"AAAUSDT": bars40[:31]},
                 spec_override=SPEC, ledger_obj=led3, client=fake3, reconcile_on=False,
                 now_ms=bars40[30]["ct"] + 1000)
rej = [e.get("rejected") for e in r5["entries"] if e.get("rejected")]
chk_true("conservative 档拒掉 3x 开仓（LEVERAGE_EXCEEDED）", "LEVERAGE_EXCEEDED" in rej)
chk("conservative 档没下单", len(fake3.orders), 0)
os.environ["ADATA_RISK_PROFILE"] = "intraday"

# 对账路径（reconcile_on=True）也必须跑通 —— 2026-10-24 实测教训：
# 重构时把 `client_obj`（旧参数名）留在对账分支，84 例全绿但**生产路径 rc=3**
# （因为测试全传 reconcile_on=False）。这条就是为了让"只在生产分支炸"的缺陷变红。
tmp4 = Path(tempfile.mkdtemp(prefix="intraday_t4_"))
led4 = I.led_mod.Ledger(tmp4 / "ledger.duckdb")
fake4 = FakeClient({"AAAUSDT": 97.0})
r6 = I.run_round(env="testnet", dry_run=False, state=tmp4,
                 bars_override={"AAAUSDT": bars40[:31]}, spec_override=SPEC,
                 ledger_obj=led4, client=fake4, reconcile_on=True,
                 now_ms=bars40[30]["ct"] + 1000)
chk("对账路径不炸（ok=True）", r6.get("ok"), True)
chk("对账路径留下了 verdict", "verdict" in (r6.get("reconcile") or {}), True)
# H5（live_core.health）判的是**文件**不是表：不写这个文件 ⇒ 容器永远 unhealthy（实测踩过）
chk("写了 reconcile.json（H5 判据载体）", (tmp4 / "reconcile.json").exists(), True)

# env=live + intraday ⇒ 直接 raise（fail-closed）
try:
    I.run_round(env="live", dry_run=True, state=tmp3, bars_override={"AAAUSDT": bars40[:31]},
                spec_override=SPEC, ledger_obj=led3, client=fake3, reconcile_on=False)
    chk("live+intraday 必须 raise", "没抛", "raise")
except RuntimeError:
    chk("live+intraday raise", True, True)

# ───────────────────── S7：cid 长度/字符集 ─────────────────────
print("=== S7 client order id ===")
for kind in ("i", "x"):
    cid = I.make_cid(kind, bars40[30]["t"], "1000PEPEUSDT")
    chk_true(f"cid {cid!r} ≤36 字符", len(cid) <= 36)
    chk_true(f"cid {cid!r} 字符集合法", all(c.isalnum() or c in "-_." for c in cid))

# ───────────────────── S9：不得用"未来高点"回判早期 bar（前视 bug 回归）─────────────────────
print("=== S9 移动止盈不得回头判 ===")
# 场景：entry bar 收盘微跌（100.2），第 2 根冲到 103（arm 满足），第 3 根回落到 101.0 才该判 trail。
# 错误实现（每轮从 entry bar 重判 + 用累积 max_high）会在**第 1 根**就判 trail。
lay9 = {"arm": 0.02, "trail": 0.015}
ev9 = {"entry_px": 100.0, "stop_px": 98.0, "max_high": None, "last_judged_ms": None,
       "entry_bar_ms": T0, "planned_exit_ms": T0 + 11 * BAR}
b_1 = {"t": T0, "o": 100, "h": 100.5, "l": 99.9, "c": 100.2}
b_2 = {"t": T0 + BAR, "o": 100.2, "h": 103.0, "l": 100.1, "c": 102.9}
b_3 = {"t": T0 + 2 * BAR, "o": 102.9, "h": 102.95, "l": 100.9, "c": 101.0}
bars9 = {"X": [b_1, b_2, b_3]}
spec9 = {"layers": {"alts": {**lay9, "bb_w": 20}}, "layer_of": {"X": "alts"},
         "symbols": ["X"], "max_positions": 1, "depth_prio": 1}
opens9 = [{**ev9, "event_id": "e9", "symbol": "X", "layer": "alts", "sig_bar_ms": T0 - BAR,
           "qty": 1.0}]
# 第 1 轮：cur = entry bar ⇒ 不判 trail、max_high 更新为 100.5
p1 = I.manage_exits(opens9, bars9, T0, spec9)
chk("第 1 轮无出场", [x["reason"] for x in p1 if x["reason"]], [])
chk("第 1 轮 max_high = entry bar high", round(p1[0]["max_high"], 6), 100.5)
opens9[0]["max_high"] = p1[0]["max_high"]
opens9[0]["last_judged_ms"] = p1[0]["last_judged_ms"]
# 第 2 轮：cur = b_2 ⇒ 还没破 trail 线（103*0.985=101.455 > 102.9）
p2 = I.manage_exits(opens9, bars9, T0 + BAR, spec9)
chk("第 2 轮无出场", [x["reason"] for x in p2 if x["reason"]], [])
chk("第 2 轮 max_high = 103", round(p2[0]["max_high"], 6), 103.0)
opens9[0]["max_high"] = p2[0]["max_high"]
opens9[0]["last_judged_ms"] = p2[0]["last_judged_ms"]
# 第 3 轮：cur = b_3 ⇒ close 101.0 < 103*0.985 ⇒ trail，且命中 bar 必须是 b_3（不是 entry bar）
p3 = I.manage_exits(opens9, bars9, T0 + 2 * BAR, spec9)
chk("第 3 轮判 trail", [x["reason"] for x in p3], ["trail"])
chk("命中 bar = 第 3 根（不是入场那根）", p3[0]["bar"]["t"], T0 + 2 * BAR)
# 直接喂"已累积 max_high + last_judged=entry bar"也不能回头把 entry bar 判成 trail
opens9b = [{**ev9, "event_id": "e9b", "symbol": "X", "layer": "alts", "sig_bar_ms": T0 - BAR,
            "qty": 1.0, "max_high": 103.0, "last_judged_ms": T0}]
p4 = I.manage_exits(opens9b, bars9, T0 + BAR, spec9)
chk("last_judged 保护：不回头判 entry bar", [x["reason"] for x in p4 if x["reason"]], [])

# ───────────────────── S10：真实策略参数（load_spec）─────────────────────
print("=== S10 load_spec（读真实策略文件）===")
try:
    sp = I.load_spec()
    chk("策略名", sp["name"], "crypto_panic_rev_5m_2layer")
    chk("周期", sp["interval"], "5m")
    chk("标的总数", len(sp["symbols"]), 40)
    chk("主流层 6 只", len(sp["layers"]["majors"]["symbols"]), 6)
    chk("山寨层 34 只", len(sp["layers"]["alts"]["symbols"]), 34)
    chk("主流层杠杆", sp["layers"]["majors"]["lev"], 5.0)
    chk("山寨层杠杆", sp["layers"]["alts"]["lev"], 3.0)
    chk("主流层 weight", sp["layers"]["majors"]["weight"], 1.0)
    chk("山寨层 weight", sp["layers"]["alts"]["weight"], 0.45)
    chk("主流层 cap", sp["layers"]["majors"]["cap"], 2)
    chk("山寨层 cap", sp["layers"]["alts"]["cap"], 4)
    chk("总仓位上限", sp["max_positions"], 6)
    chk("持仓根数", sp["layers"]["alts"]["hold_bars"], 12)
    chk("层映射：BTC 属于 majors", sp["layer_of"]["BTCUSDT"], "majors")
    chk("层映射：DOGE 属于 alts", sp["layer_of"]["DOGEUSDT"], "alts")
except FileNotFoundError as e:
    chk_true(f"策略文件不存在（跳过 S8）：{e}", False)

# ───────────────────── S11：共享 IP 下不采信 IP 级校准 ─────────────────────
print("=== S11 令牌桶不采信 IP 级校准 ===")
try:
    bk = I.make_bucket()
    chk("note_server_used 恒 0", bk.note_server_used("9999"), 0.0)
    chk("桶速率仍按 30 weight/s（2400×0.75）", round(bk.rate, 6), round(2400 * 0.75 / 60, 6))
    chk("突发容量仍是 180", round(bk.capacity, 1), 180.0)
    t0 = __import__("time").monotonic()
    bk.acquire(80, deadline=None)          # 80 weight 必须在容量内、不等待
    chk_true("80 weight 一次拿走（不等待）", __import__("time").monotonic() - t0 < 0.5)
except ImportError as e:                    # 容器外可能路径不同 —— 显式报出来
    chk_true(f"make_bucket 不可用：{e}", False)

# ───────────────────── S12：日亏两侧同源（DEF-20261031-02）─────────────────────
print("=== S12 日亏基准与下单基数同源（DEF-20261031-02）===")
# 事故形态：真实权益 5000、equity_cap 4444 ⇒ 下单基数 4444，日初权益 5000（台账原始值）。
# 旧实现 AccountState.equity = 原始权益、下注用 sizing ⇒ 混算 (5000-4444)/5000 = 假亏 11.12%
# ⇒ 每张开仓单被 R_DAILY_LOSS 拒（服务器实测 1438 条假风控事件、3 天 0 成交）。
# 本组走 `run_round` 生产同款路径（fake 交易所 + 临时台账），改回旧实现必红。
_old_cap = os.environ.get("ADATA_RISK_EQUITY_CAP")
try:
    os.environ["ADATA_RISK_EQUITY_CAP"] = "4444"

    tmp12 = Path(tempfile.mkdtemp(prefix="intraday_basis_"))
    led12 = I.led_mod.Ledger(tmp12 / "ledger.duckdb")
    fake12 = FakeClient({"AAAUSDT": 97.0}, equity=5_000.0)
    r12 = I.run_round(env="testnet", dry_run=False, state=tmp12,
                      bars_override={"AAAUSDT": bars40[:31]}, spec_override=SPEC,
                      ledger_obj=led12, client=fake12, reconcile_on=False,
                      now_ms=bars40[30]["ct"] + 1000)
    chk("S12a 真实 5000 / cap 4444 / 日初 5000 ⇒ 没有风控拒单（旧口径必 DAILY_LOSS_HALT）",
        sorted({e.get("rejected") for e in r12["entries"] if e.get("rejected")}), [])
    chk("S12b 真下了一笔单", len(fake12.orders), 1)

    # 负例（防"修成永不触发"）：日初 5000、真实权益真跌到 4700 ⇒ 6% ≥ 5% 必须拦
    tmp12b = Path(tempfile.mkdtemp(prefix="intraday_basis_b_"))
    led12b = I.led_mod.Ledger(tmp12b / "ledger.duckdb")
    led12b.snapshot_account(equity=5_000.0, wallet=5_000.0, available=5_000.0,
                            unrealized=0.0, margin_used=0.0, positions=[])
    fake12b = FakeClient({"AAAUSDT": 97.0}, equity=4_700.0)
    r12b = I.run_round(env="testnet", dry_run=False, state=tmp12b,
                       bars_override={"AAAUSDT": bars40[:31]}, spec_override=SPEC,
                       ledger_obj=led12b, client=fake12b, reconcile_on=False,
                       now_ms=bars40[30]["ct"] + 1000)
    chk("S12c 真亏 6% ⇒ 被 DAILY_LOSS_HALT 拒",
        [e.get("rejected") for e in r12b["entries"] if e.get("rejected")], ["DAILY_LOSS_HALT"])
    chk("S12d 真亏一单不发", len(fake12b.orders), 0)

    # 敞口上限必须用**下单基数**（sizing 口径，与 executor 一致）—— 这是"三处必须一致"的机械判据：
    # 2026-11-01 改（DEF-20261031-14）：gross 上限 3.8×4444=16887 → **1.6×4444=7110.4**。
    # 判别窗口随之变了，所以持仓标记价从 15000 改 **5500**：
    #   gross 5500 + 新单 1999.8 = 7499.8
    #     · 用 sizing 基数 4444 ⇒ 上限 7110.4 ⇒ **7499.8 > 上限 ⇒ 必须拒**（本断言）
    #     · 若塞回原始权益 5000 ⇒ 上限 8000 ⇒ 7499.8 < 8000 ⇒ **会错误放行**（本用例变红）
    # 两边都拒的写法（如旧 15000）在新上限下失去判别力 —— 这是这次改数值时必须一起改的原因。
    # 🔴 2026-11-02：intraday 档敞口闸缺省已关（10 > 杠杆 5）。本用例验的是"上限按 sizing 基数算"，
    #    所以用 env 把上限收紧到 1.6（= 可达区间）⇒ `from_env` 会自动恢复拦单。
    _old_gross = os.environ.get("ADATA_RISK_MAX_GROSS")
    os.environ["ADATA_RISK_MAX_GROSS"] = "1.6"
    tmp12c = Path(tempfile.mkdtemp(prefix="intraday_basis_c_"))
    led12c = I.led_mod.Ledger(tmp12c / "ledger.duckdb")
    fake12c = FakeClient({"AAAUSDT": 97.0}, equity=5_000.0)
    fake12c.position_risk = lambda: [{"symbol": "BBBUSDT", "positionAmt": "1",
                                      "markPrice": "5500", "leverage": "3"}]
    r12c = I.run_round(env="testnet", dry_run=False, state=tmp12c,
                       bars_override={"AAAUSDT": bars40[:31]}, spec_override=SPEC,
                       ledger_obj=led12c, client=fake12c, reconcile_on=False,
                       now_ms=bars40[30]["ct"] + 1000)
    chk("S12e 敞口上限按 sizing 基数算（7499.8 > 1.6×4444 ⇒ GROSS_EXCEEDED）",
        [e.get("rejected") for e in r12c["entries"] if e.get("rejected")], ["GROSS_EXCEEDED"])
    if _old_gross is None:
        os.environ.pop("ADATA_RISK_MAX_GROSS", None)
    else:
        os.environ["ADATA_RISK_MAX_GROSS"] = _old_gross
finally:
    if _old_cap is None:
        os.environ.pop("ADATA_RISK_EQUITY_CAP", None)
    else:
        os.environ["ADATA_RISK_EQUITY_CAP"] = _old_cap

print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(1 if _fail else 0)
