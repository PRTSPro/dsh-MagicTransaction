# -*- coding: utf-8 -*-
r"""test_engine_mode_guard.py —— 引擎 × 策略腿数（DEF-20261031-11）+ 日频 absent 语义（DEF-20261031-12）。

## 这些用例要防的是什么（每条都对应一次真实事故形态）

| 组 | 缺陷单 | 旧行为 | 现在必须 |
|:--|:--|:--|:--|
| G* | DEF-20261031-11 | `ADATA_CRYPTO_MODE=intraday` + 三腿策略 ⇒ **不报错**，静默只跑恐慌腿（2026-10-27 真踩） | 引擎入口 fail-closed；`preflight` P10 判红；`deploy` G1 拒 |
| D* | DEF-20261031-12 | 日频桥接把 `signal=0` **从 targets 里删掉** ⇒ 与"策略没表态"不可区分 ⇒ 该平的永远不平 | 显式 0 留在产物里并**平仓**；缺席**不动但落台账计数** |

## 判据自查（哪一行改回去会红）

* 把 `intraday.load_spec` 里那句 `assert_engine_can_carry(...)` 删掉 ⇒ **G1/G5/G7 变红**；
* 把 `strategy_bridge.rows_to_targets` 的 `else: targets[sym]=0.0` 改回"不写"（即恢复
  `if abs(w) > 1e-12` 才写）⇒ **D1/D2 变红**；
* 把 `tick.absent_targets` 改成返回 `[]`（或让 `run_tick` 不算差集）⇒ **D4/D5 变红**；
* 把 `preflight.check_engine_mode` 从 `preflight()` 的检查清单里删掉 ⇒ **G6 变红**（"缺一即红"）。

## 环境真相（为什么这些用例能离线跑）

不联网、不读生产台账、不连服务器：交易所侧全部用**假 client**（`_FakeUm`），
数据侧只用**读策略文件 + 纯函数**。`ADATA_CRYPTO_MODE` / `ADATA_CRYPTO_STRATEGY_FILE`
在每个用例后恢复，避免污染同进程的其它测试。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import intraday as I                                # noqa: E402
from live_crypto import preflight as P                               # noqa: E402
from live_crypto import strategy_bridge as SB                        # noqa: E402
from live_crypto import tick as T                                    # noqa: E402
from live_crypto.executor import plan_orders                         # noqa: E402
from live_crypto.risk import RiskLimits                              # noqa: E402

PASS = FAIL = 0
CRYPTO = _REPO / "apps" / "strategy" / "examples" / "crypto"
PANIC2 = CRYPTO / "_retired" / "crypto_panic_rev_5m_2layer.py"      # 恐慌两腿（本引擎该跑的）
MAGIC_B = CRYPTO / "magic" / "crypto_magic_r1_b.py"              # 恐慌 + 布林上轨 + 布林下轨（三腿）
MAGIC_R2 = CRYPTO / "magic" / "versions" / "crypto_magic_r2.py"               # 再加一条 tr 腿
MAGIC_R3 = CRYPTO / "magic" / "crypto_magic_r3.py"               # 再加 sh / lb_cap 等


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _Env:
    """临时设置/恢复环境变量（用例之间不许互相污染）。"""

    def __init__(self, **kw):
        self.kw = kw
        self.old: dict[str, str | None] = {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


# ─────────────────────── G 组：引擎 × 策略腿数（DEF-20261031-11）───────────────────────

def test_legs_detected():
    print("=== G1 静态识别策略腿数（不跑策略 SQL）===")
    spec_b = I.load_spec(str(MAGIC_B))
    legs_b = {k: v["enabled"] for k, v in spec_b["legs"].items()}
    _check("G1a magic_r1_b 识别出 4 条腿（majors/alts/ub/lb）",
           sorted(legs_b) == ["alts", "lb", "majors", "ub"], str(legs_b))
    _check("G1b 四条腿都判为启用", all(legs_b.values()), str(legs_b))

    r2 = I.declared_legs(I.load_spec(str(MAGIC_R2))["params"])
    _check("G1c magic_r2 多出 tr 腿（新腿不必改代码，靠 `tr_en` 自动识别）",
           "tr" in r2, str(sorted(r2)))

    r3 = I.declared_legs(I.load_spec(str(MAGIC_R3))["params"])
    _check("G1d magic_r3 识别出 sh 腿", "sh" in r3, str(sorted(r3)))

    panic = I.declared_legs(I.load_spec(str(PANIC2))["params"])
    _check("G1e 恐慌两腿策略只声明 2 条腿", sorted(panic) == ["alts", "majors"], str(sorted(panic)))


def test_negative_multileg_on_event_engine():
    print("=== G2 负例：多腿策略喂 5m 事件引擎 ⇒ fail-closed ===")
    raised, msg = None, ""
    try:
        I.load_spec(str(MAGIC_B), engine=I.ENGINE)
    except I.EngineCannotCarryStrategy as e:
        raised, msg = e, str(e)
    _check("G2a 必须抛 EngineCannotCarryStrategy（旧行为=静默只跑恐慌腿）", raised is not None, msg[:160])
    _check("G2b 错误里点名缺的腿 ub/lb", "ub" in msg and "lb" in msg, msg[:200])
    _check("G2c 错误里给出修法（改 MODE 或换策略）", "ADATA_CRYPTO_MODE" in msg, msg[:200])
    # 注入 spec 的老路（对拍/测试用）不能成为绕过判据的后门
    bad_spec = {"params": {"majors": "BTCUSDT", "ub_thr": 0.95},
                "bar_ms": 300_000, "layers": {}, "symbols": ["BTCUSDT"]}
    r2 = None
    try:
        T_run = I.run_round(env="testnet", spec_override=bad_spec, dry_run=True,
                            bars_override={"BTCUSDT": [{"t": 0, "o": 1, "h": 1, "l": 1,
                                                        "c": 1, "ct": 0, "amt": 0}]},
                            ledger_obj=None, client=object(), reconcile_on=False)
    except I.EngineCannotCarryStrategy as e:
        r2 = e
    except Exception:                                  # noqa: BLE001 —— 别的异常不算通过
        r2 = None
    _check("G2d spec_override 注入路径同样被拦（不许留下后门）", r2 is not None)


def test_positive_panic_on_event_engine():
    print("=== G3 正例：恐慌两腿策略 ⇒ 引擎能承载 ===")
    spec = I.load_spec(str(PANIC2), engine=I.ENGINE)
    _check("G3a 正常载入", spec["name"] == "crypto_panic_rev_5m_2layer", str(spec.get("name")))
    _check("G3b 两层都在", sorted(spec["layers"]) == ["alts", "majors"], str(sorted(spec["layers"])))
    r = I.engine_can_carry(spec["params"], engine=I.ENGINE)
    _check("G3c 判据 ok 且 missing 为空", r["ok"] and not r["missing"], str(r["missing"]))


def test_reverse_direction():
    print("=== G4 反方向：策略关掉恐慌腿 ⇒ 引擎会静默多跑，同样要拦 ===")
    prm = {"majors": "BTCUSDT", "majors_drop_thr": 0.015, "panic_en": 0}
    r = I.engine_can_carry(prm, engine=I.ENGINE)
    _check("G4a panic_en=0 ⇒ extra 非空、ok=False", (not r["ok"]) and r["extra"], str(r))
    prm2 = {"majors": "BTCUSDT", "majors_drop_thr": 0.015, "panic_en": 1}
    r2 = I.engine_can_carry(prm2, engine=I.ENGINE)
    _check("G4b panic_en=1 ⇒ ok", r2["ok"], str(r2["detail"]))


def test_preflight_p10():
    print("=== G5 preflight P10：引擎 × 腿数必须是**硬判据** ===")
    with _Env(ADATA_CRYPTO_STRATEGY_FILE=str(MAGIC_B), ADATA_CRYPTO_MODE="intraday"):
        c = P.check_engine_mode()
    _check("G5a MODE=intraday + 三腿策略 ⇒ blocked", c["state"] == "blocked", c["detail"][:160])
    _check("G5b 判红时点名缺的腿", set(c.get("missing") or []) == {"ub", "lb"}, str(c.get("missing")))
    with _Env(ADATA_CRYPTO_STRATEGY_FILE=str(MAGIC_B), ADATA_CRYPTO_MODE="magic"):
        c2 = P.check_engine_mode()
    _check("G5c MODE=magic + 三腿策略 ⇒ ok", c2["state"] == "ok", c2["detail"][:160])
    with _Env(ADATA_CRYPTO_STRATEGY_FILE=str(MAGIC_B), ADATA_CRYPTO_MODE="intraday"):
        full = P.preflight(state=Path(tempfile.gettempdir()), now_ms=1_761_000_000_000)
    ids = [x["id"] for x in full["checks"]]
    _check("G5d P10 在 preflight 检查清单里（删掉它 ⇒ 本用例红）",
           any(i.startswith("P10") for i in ids), str(ids))
    _check("G5e P10 红 ⇒ 整体 verdict 不是 tradable",
           full["verdict"] != "tradable"
           and any(b["id"].startswith("P10") for b in full["blockers"]),
           f"{full['verdict']} {[b['id'] for b in full['blockers']]}")


def test_preflight_unknown_mode():
    print("=== G6 未知 MODE ⇒ 判红（调度器本轮不跑 ≠ 一切正常）===")
    with _Env(ADATA_CRYPTO_STRATEGY_FILE=str(PANIC2), ADATA_CRYPTO_MODE="intrday"):
        c = P.check_engine_mode()
    _check("G6a 拼错的 MODE 必须 blocked（不能静默当 daily）", c["state"] == "blocked",
           c["detail"][:160])


def test_deploy_g1():
    print("=== G7 deploy G1：引擎吃不下 ⇒ 拒部署 ===")
    from live_crypto import deploy as D
    g1 = D.gate_contract(MAGIC_B, engine="layer_event")
    _check("G7a 三腿策略 + 事件引擎 ⇒ G1 拒", g1["ok"] is False, str(g1.get("detail"))[:160])
    g2 = D.gate_contract(MAGIC_B, engine="target_weight")
    _check("G7b 三腿策略 + 目标权重引擎 ⇒ G1 过", g2["ok"] is True, str(g2.get("detail"))[:160])
    g3 = D.gate_contract(PANIC2, engine="layer_event")
    _check("G7c 恐慌两腿 + 事件引擎 ⇒ G1 过", g3["ok"] is True, str(g3.get("detail"))[:160])


# ─────────────────────── D 组：日频 absent 语义（DEF-20261031-12）───────────────────────

def test_rows_to_targets_keeps_zero():
    print("=== D1 桥接产物：显式 0 必须留下（旧实现把它删掉）===")
    m = SB.rows_to_targets([("BTCUSDT", 1.0, 0.30), ("ETHUSDT", 0.0, 0.30),
                            ("SOLUSDT", -1.0, 0.20)])
    _check("D1a signal=0 的标的仍在 targets 里", "ETHUSDT" in m["targets"], str(m["targets"]))
    _check("D1b 它的目标就是 0.0", float(m["targets"]["ETHUSDT"]) == 0.0, str(m["targets"]))
    _check("D1c zeroed 点名它", m["zeroed"] == ["ETHUSDT"], str(m["zeroed"]))
    _check("D1d 非零目标带符号（做空 = 负）", m["targets"]["SOLUSDT"] < 0, str(m["targets"]))
    m2 = SB.rows_to_targets([])
    _check("D1e 空输入 ⇒ 空产物（不编目标）", m2["targets"] == {} and m2["zeroed"] == [], str(m2))


def test_explicit_zero_closes():
    print("=== D2 显式 0 必须平仓（vs 缺席不动）===")
    m = SB.rows_to_targets([("BTCUSDT", 1.0, 0.30), ("ETHUSDT", 0.0, 0.30)])
    pos = [{"symbol": "BTCUSDT", "positionAmt": 0.02, "markPrice": 50000.0},
           {"symbol": "ETHUSDT", "positionAmt": 1.5, "markPrice": 3000.0},
           {"symbol": "XRPUSDT", "positionAmt": 500.0, "markPrice": 1.0}]
    px = {p["symbol"]: p["markPrice"] for p in pos}
    lim = RiskLimits()
    plans = plan_orders(m["targets"], equity=5000.0, positions=pos, price_of=px,
                        limits=lim, absent="skip")
    by = {p["symbol"]: p for p in plans}
    _check("D2a 显式 0 的持仓 ⇒ 出 SELL 单", by.get("ETHUSDT", {}).get("side") == "SELL",
           str(by.get("ETHUSDT")))
    _check("D2b 且是 reduce_only（平仓不新开）",
           by.get("ETHUSDT", {}).get("reduce_only") is True, str(by.get("ETHUSDT")))
    _check("D2c 缺席的持仓 ⇒ skip(no_target)、不下单",
           by.get("XRPUSDT", {}).get("action") == "skip"
           and by.get("XRPUSDT", {}).get("reason") == "no_target",
           str(by.get("XRPUSDT")))
    _check("D2d 缺席**不**产生 order（缺席 ≠ 平仓）",
           not any(p.get("symbol") == "XRPUSDT" and p.get("action") == "order" for p in plans),
           str([p for p in plans if p.get("action") == "order"]))


def test_absent_diff_set():
    print("=== D3 目标集 − 持仓集 = 消失集合（纯函数）===")
    r = T.absent_targets(["BTCUSDT", "ETHUSDT", "XRPUSDT"],
                         ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    _check("D3a 差集只含真消失的那只", r == ["XRPUSDT"], str(r))
    _check("D3b 全表态 ⇒ 空", T.absent_targets(["BTCUSDT"], ["BTCUSDT"]) == [], "非空")
    _check("D3c 没有任何表态 ⇒ 全部持仓都算消失（可见，不是静默）",
           len(T.absent_targets(["A", "B"], [])) == 2, "数量不对")


class _FakeTime:
    offset_ms = 0.0
    rtt_ms = 1.0


class _FakeUm:
    """离线假交易所：只提供 `tick.run_tick` 用到的那几个接口，**永不联网**。"""

    has_credentials = True

    def __init__(self, positions):
        self._pos = positions
        self.calls: list[str] = []

    def sync_time(self):
        return _FakeTime()

    def account(self):
        return {"totalMarginBalance": "5000", "totalWalletBalance": "5000",
                "availableBalance": "5000", "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "0"}

    def position_risk(self):
        return [dict(p) for p in self._pos]

    def open_orders(self):
        return []

    def user_trades(self, symbol, start_ms=None, end_ms=None):    # noqa: ARG002
        self.calls.append(f"userTrades:{symbol}")
        return []

    def _request(self, method, path, params=None):        # noqa: ARG002
        self.calls.append(path)
        if path.endswith("/userTrades") or path.endswith("/openOrders"):
            return []
        if path.endswith("/account"):
            return self.account()
        if path.endswith("/positionRisk"):
            return self.position_risk()
        return []


def test_run_tick_counts_absent():
    print("=== D4 run_tick：消失的持仓要**落台账 + 计数**（端到端，假交易所）===")
    from live_crypto.ledger import Ledger
    pos = [{"symbol": "BTCUSDT", "positionAmt": "0.02", "markPrice": "50000",
            "entryPrice": "49000", "unRealizedProfit": "20", "leverage": "2",
            "positionInitialMargin": "500"},
           {"symbol": "XRPUSDT", "positionAmt": "500", "markPrice": "1",
            "entryPrice": "1.1", "unRealizedProfit": "-50", "leverage": "2",
            "positionInitialMargin": "250"}]
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        fake = _FakeUm(pos)
        old = T.UmClient
        T.UmClient = lambda *a, **k: fake              # noqa: ARG005 —— 只换对象，走同一条路径
        try:
            with _Env(ADATA_CRYPTO_TARGETS=json.dumps({"BTCUSDT": 0.30}),
                      ADATA_CRYPTO_EXEC="off"):
                out = T.run_tick(env="testnet", dry_run=True, state=st)
        finally:
            T.UmClient = old
        _check("D4a 本轮跑完（有账户快照与对账段；假交易所的持仓本地没有 ⇒ "
               "`ok` 允许为 False，那不是本组的判据）",
               bool(out.get("account")) and "reconcile" in out,
               json.dumps({k: out.get(k) for k in ("code", "ok")}, ensure_ascii=False))
        ab = out.get("targets_absent") or {}
        _check("D4b 计数 = 1 且点名 XRPUSDT",
               ab.get("n") == 1 and ab.get("symbols") == ["XRPUSDT"], str(ab))
        _check("D4c 语义写明 skip（缺席 ≠ 平仓）", ab.get("semantics", "").startswith("skip"),
               str(ab.get("semantics")))
        led = Ledger(st / "ledger.duckdb")
        con = led._con()                                # noqa: SLF001 —— 只读断言
        try:
            rows = con.execute("SELECT code, symbol, detail FROM risk_events "
                               "WHERE code='TARGET_ABSENT'").fetchall()
        finally:
            con.close()
        # 🔴 Lead 2026-11-01：`risk_events` 是**事实表**，dry 轮写了就是虚假事实
        #    （acceptance ② "dry 一轮后台账任何表行数必须不变"）⇒ 走 `dry_events.jsonl`。
        _check("D4d dry 轮 ⇒ 事实表 risk_events **一行不写**", rows == [], str(rows))
        dryf = st / "dry_events.jsonl"
        dry_rows = []
        if dryf.exists():
            dry_rows = [json.loads(ln) for ln in
                        dryf.read_text(encoding="utf-8").splitlines() if ln.strip()]
        # ⚠️ `ledger._log_dry_event()` 目前**只持久化事件字段**（event_id/symbol/layer/…），
        #    把 `record_risk(dry=True)` 传进去的 `kind`/`code`/`detail` 丢掉了
        #    （`ledger.py` 归 C2 —— 已在回传里点名，我没有越界改）。所以这里只能断言"有留痕 +
        #    点名标的"，**断不到 `code=TARGET_ABSENT`**；等 C2 补上 `code` 后把下面加严。
        _check("D4e dry 轮 ⇒ 留痕落 dry_events.jsonl，且点名那只消失的标的",
               len(dry_rows) == 1 and dry_rows[0].get("symbol") == "XRPUSDT"
               and dry_rows[0].get("dry") is True, str(dry_rows)[:200])
        runs = Ledger(st / "ledger.duckdb").recent_orders()
        _check("D4f EXEC=off ⇒ 一张单都没下（安全态）", runs == [], str(runs[:3]))
        # ① 转派（Lead 2026-11-01）：`dry=True` 的账户快照**一行都不写**
        #    ⚠️ 注意 tick 这条路径**不传** `dry`：调度器把 `not exec_on` 也塞进 `run_tick(dry_run=)`，
        #    在这里传 `dry=bool(dry_run)` 会让 EXEC=off 的只读监测轮完全不写心跳 ⇒ C1/C3 一起红。
        #    `intraday.run_round` 的 `dry_run` 是**独立演练开关**（真 dry 才 True），所以在那里传。
        con2 = Ledger(st / "ledger.duckdb")._con()          # noqa: SLF001
        try:
            n_eq = con2.execute("SELECT count(*) FROM equity").fetchone()[0]
        finally:
            con2.close()
        _check("D4g tick 路径（dry_run 与 exec_off 混用）**不**传 dry ⇒ 心跳照写（C1 需要）",
               n_eq >= 1, f"equity={n_eq}")
        with tempfile.TemporaryDirectory() as td2:
            led2 = Ledger(Path(td2) / "ledger.duckdb")
            led2.snapshot_account(equity=1.0, wallet=1.0, available=1.0, unrealized=0.0,
                                  margin_used=0.0, positions=[], dry=True)
            c3 = led2._con()                                # noqa: SLF001
            try:
                n2 = c3.execute("SELECT count(*) FROM equity").fetchone()[0]
            finally:
                c3.close()
            _check("D4g2 snapshot_account(dry=True) ⇒ 一行都不写（DEF-20261031-10 ② 的契约）",
                   n2 == 0, f"equity={n2}")
        # ② 转派：对账"本地权益"必须**本地推导**（带 equity_basis=ledger），不许抄交易所
        eqb = (out.get("reconcile") or {}).get("equity_basis")
        _check("D4h 对账没有把交易所 account 抄成本地权益（无 EQUITY_BASIS_EXCHANGE_COPY）",
               eqb != "exchange_copy", str(eqb))


def test_funding_sync():
    print("=== F 资金费入账（DEF-20261031-15 接线，Lead 2026-11-01 转派）===")
    from live_crypto.ledger import Ledger

    class _FakeIncome:
        def __init__(self, rows):
            self.rows = rows
            self.calls: list[dict] = []

        def income(self, **kw):
            self.calls.append(kw)
            return list(self.rows)

    rows = [
        {"symbol": "BTCUSDT", "incomeType": "FUNDING_FEE", "income": "-1.25",
         "tranId": 9001, "time": 1761900000000},
        {"symbol": "ETHUSDT", "incomeType": "FUNDING_FEE", "income": "-0.75",
         "tranId": 9002, "time": 1761900001000},
        {"symbol": "BTCUSDT", "incomeType": "COMMISSION", "income": "-0.10",
         "tranId": 9003, "time": 1761900002000},       # 非资金费：必须被跳过
    ]
    now = 1761955200000
    with tempfile.TemporaryDirectory() as td:
        st, led = Path(td), Ledger(Path(td) / "ledger.duckdb")
        cli = _FakeIncome(rows)
        r = T.sync_funding(cli, led, st, now_ms=now)
        _check("F1 拉到 3 行、只入账 2 行资金费（COMMISSION 被跳过）",
               r["ok"] and r["fetched"] == 3 and r["added"] == 2, str(r))
        _check("F2 累计资金费 = −2.0（符号口径 = 交易所：+ 收 / − 付）",
               abs(float(r["funding_total"]) + 2.0) < 1e-9, str(r.get("funding_total")))
        _check("F3 只请求 FUNDING_FEE 类型（不把其它流水混进来）",
               cli.calls and cli.calls[0].get("income_type") == "FUNDING_FEE", str(cli.calls[:1]))
        _check("F4 游标落盘（下次从右界续拉，不重复不遗漏）",
               (st / T.FUNDING_CURSOR_FILE).read_text(encoding="utf-8").strip() == str(now),
               (st / T.FUNDING_CURSOR_FILE).read_text(encoding="utf-8"))
        # 同一天再跑 ⇒ 跳过（每 UTC 日一次；不然每 15 分钟拉一次白烧 weight）
        cli2 = _FakeIncome(rows)
        r2 = T.sync_funding(cli2, led, st, now_ms=now)
        _check("F5 同一 UTC 日第二次 ⇒ 跳过且**不发请求**",
               r2.get("skipped") is True and cli2.calls == [], str(r2))
        # force ⇒ 幂等（同样两笔，新增 0、累计不翻倍）
        cli3 = _FakeIncome(rows)
        r3 = T.sync_funding(cli3, led, st, now_ms=now, force=True)
        _check("F6 force 重拉 ⇒ 去重后新增 0、累计仍 −2.0（幂等）",
               r3["added"] == 0 and abs(float(r3["funding_total"]) + 2.0) < 1e-9, str(r3))
        # 🔴 2026-12-12 改口径：旧断言是「左界 = 上次右界」（`start_ms == now`），**那正是漏账病灶** ——
        #    币安 income 行在结算后才可见、`time` 却是结算时刻，游标越过该时刻即永久漏。
        #    实测容器台账漏 18 条 / 1.03887809 USDT（同一结算瞬间"部分捕获"）。
        #    新口径：每次至少重扫 `FUNDING_RESCAN_S`，靠 (symbol,tran_id) 去重保证幂等。
        _check("F7 force 时窗口覆盖最近 FUNDING_RESCAN_S（不再从游标续拉）",
               cli3.calls[0].get("start_ms") == now - T.FUNDING_RESCAN_S * 1000,
               str(cli3.calls[0]))
        _check("F7b 左界必须早于等于游标（防回归成『从游标续拉』）",
               int(cli3.calls[0].get("start_ms")) <= now,
               f"start={cli3.calls[0].get('start_ms')} now={now}")
        # 失败不抛（资金费是记账，不许阻断交易）
        class _Boom:
            def income(self, **kw):                     # noqa: ARG002
                raise RuntimeError("network down")

        r4 = T.sync_funding(_Boom(), led, Path(td) / "s2", now_ms=now)
        _check("F8 拉取失败 ⇒ ok=False 且**不抛**（不打死整轮 tick）",
               r4["ok"] is False and "network down" in str(r4.get("error")), str(r4))
        _check("F9 失败时**不推进游标**（宁可重拉，不许漏账）",
               not (Path(td) / "s2" / T.FUNDING_CURSOR_FILE).exists(), "游标被写了")


def test_local_equity_basis():
    print("=== E 对账本地权益 = 本地推导（DEF-20261031-06/15，Lead 2026-11-01 转派）===")
    from live_crypto.ledger import Ledger
    with tempfile.TemporaryDirectory() as td:
        led = Ledger(Path(td) / "ledger.duckdb")
        pos = [{"positionAmt": "2", "markPrice": "110", "entryPrice": "100"}]
        eq = T._local_equity(led, pos)                      # noqa: SLF001 —— 断言内部口径
        _check("E1 带 equity_basis=ledger（旧实现是抄交易所 account ⇒ 没有这个键）",
               eq.get("equity_basis") == "ledger", str(eq))
        _check("E2 未实现盈亏 = 2×(110−100) = 20（本地持仓量 × 交易所标记价）",
               abs(float(eq["total_margin_balance"]) - 20.0) < 1e-6, str(eq))
        _check("E3 三个键与 reconcile.norm_equity 对齐",
               {"total_wallet_balance", "total_margin_balance", "available_balance"} <= set(eq),
               str(sorted(eq)))
        # 缺标记价的持仓按 0 计（不许拿开仓价冒充标记价 ⇒ 抹掉浮亏）
        eq2 = T._local_equity(led, [{"positionAmt": "2", "entryPrice": "100"}])  # noqa: SLF001
        _check("E4 缺标记价 ⇒ 未实现按 0（不拿开仓价冒充）",
               abs(float(eq2["total_margin_balance"])) < 1e-9, str(eq2))


def test_run_tick_explicit_zero_orders():
    print("=== D5 run_tick：显式 0 ⇒ 计划里必须有平仓单（EXEC=on 但 dry_run 不下真单）===")
    pos = [{"symbol": "ETHUSDT", "positionAmt": "1.5", "markPrice": "3000",
            "entryPrice": "3100", "unRealizedProfit": "-150", "leverage": "2",
            "positionInitialMargin": "2250"}]
    tg = {"ETHUSDT": 0.0}
    plans = plan_orders(tg, equity=5000.0, positions=pos,
                        price_of={"ETHUSDT": 3000.0}, limits=RiskLimits(), absent="skip")
    _check("D5a 显式 0 ⇒ 计划里有 SELL 单",
           any(p.get("action") == "order" and p.get("side") == "SELL" for p in plans), str(plans))
    _check("D5b 该标的不会被当成缺席跳过",
           not any(p.get("symbol") == "ETHUSDT" and p.get("reason") == "no_target"
                   for p in plans), str(plans))
    # 旧实现的形态：把 0 从 dict 里删掉 ⇒ 上面的单变成 skip(no_target) ⇒ D5a/D5b 双双变红
    m_old_style = dict(tg)
    m_old_style.pop("ETHUSDT")
    plans_old = plan_orders(m_old_style, equity=5000.0, positions=pos,
                            price_of={"ETHUSDT": 3000.0}, limits=RiskLimits(), absent="skip")
    _check("D5c 反证：真把 0 删掉时，这张平仓单就消失了（说明判据有效）",
           not any(p.get("action") == "order" for p in plans_old), str(plans_old))


def main() -> int:
    print(f"=== 引擎×策略腿数 + 日频 absent 语义 · python {sys.version.split()[0]} ===\n")
    test_legs_detected()
    test_negative_multileg_on_event_engine()
    test_positive_panic_on_event_engine()
    test_reverse_direction()
    test_preflight_p10()
    test_preflight_unknown_mode()
    test_deploy_g1()
    test_rows_to_targets_keeps_zero()
    test_explicit_zero_closes()
    test_absent_diff_set()
    test_run_tick_counts_absent()
    test_funding_sync()
    test_local_equity_basis()
    test_run_tick_explicit_zero_orders()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
