# -*- coding: utf-8 -*-
r"""apps/live 测试总入口（照 apps/strategy/tests/run_all.py 的形态：退出码可作门禁）。

    python tests\run_all.py            # 快档（台账/报告/口径，秒级）
    python tests\run_all.py --full     # 加需要 lake 的用例（物化 bars，约 10-20s）

判据不是"跑通"，是**对拍**：
  · t_parity_candidates：live 的候选清单 == 策略层**另一条实现路径**（runner.run 的 pandas 边沿）
    的同日 buy 边沿 —— 两条实现（SQL lag vs groupby shift）必须逐条一致；
  · t_advice_overdue：策略 manage 对**实盘台账**的出场计划必须能判出"计划已过期"；
  · t_late_fills：晚于目标日的成交不得计入当日权益/持仓（否则权益失真）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent                 # apps\live（包目录）
sys.path.insert(0, str(APP.parent))   # 让 import live 成立（包目录的父目录入路径）

_TMP = tempfile.mkdtemp(prefix="live_test_")
os.environ["LIVE_DATA"] = _TMP          # 隔离：测试台账写临时目录，绝不碰真实台账

from live import (advice, config, feeds, report as report_mod, review,  # noqa: E402
                  signals as sig_mod, store)

RESULTS: list[tuple[str, bool, str]] = []


def case(fn):
    def run():
        try:
            fn()
            RESULTS.append((fn.__name__, True, ""))
            print(f"  ✓ {fn.__name__}")
        except Exception as e:                      # noqa: BLE001
            RESULTS.append((fn.__name__, False, f"{type(e).__name__}: {e}"))
            print(f"  ✗ {fn.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    return run


# ---------------------------------------------------------------- 快档

@case
def t_store_roundtrip():
    store.ensure_account("t1", 100000.0)
    store.add_fill("t1", "000001.SZ", "buy", "2026-09-09", 10.0, 1000)
    try:
        store.add_fill("t1", "000001.SZ", "buy", "2026-09-09", 10.0, 1000)
        raise AssertionError("重复录入未被拒")
    except ValueError:
        pass
    store.add_fill("t1", "000001.SZ", "buy", "2026-09-10", 11.0, 1000)
    pos = store.positions("t1")
    assert len(pos) == 1 and pos[0]["qty"] == 2000, pos
    assert abs(pos[0]["entry_price"] - 11.0) < 1e-9, "最近买入价口径错"
    try:
        store.add_fill("t1", "000001.SZ", "sell", "2026-09-11", 12.0, 5000)
        raise AssertionError("超卖未被拒")
    except ValueError:
        pass
    store.add_fill("t1", "000001.SZ", "sell", "2026-09-11", 12.0, 2000)
    assert store.positions("t1") == [], "清仓后应无持仓"
    cash = store.cash_series("t1")
    assert abs(cash["2026-09-11"] - (100000 - 10000 - 11000 + 24000)) < 1e-6, cash


@case
def t_idempotent_logs():
    rows = [{"ts_code": "000001.SZ", "kind": "buy_candidate", "payload": {"a": 1}}]
    store.log_signals("t1", "2026-10-08", rows)
    store.log_signals("t1", "2026-10-08", rows)
    got = store.signals_on("t1", "2026-10-08")
    assert len(got) == 1, got
    store.log_run("t1", "2026-10-08", "ok", {"x": 1}, {"candidates": 1}, 1.0)
    store.log_run("t1", "2026-10-08", "ok", {"x": 2}, {"candidates": 2}, 2.0)
    runs = store.recent_runs("t1")
    assert len(runs) == 1 and runs[0]["summary"]["candidates"] == 2, runs


@case
def t_report_build():
    payload = {
        "strategy": "t1", "book": "t1", "strategy_file": "x.py", "strategy_sha": "0" * 64,
        "date": "20261008", "today": "20261009", "date_is_today": False,
        "account": {"name": "t1", "initial_capital": 100000.0},
        "generated_at": "2026-10-09 16:00:00", "seconds": 1.0,
        "gate": {"target": "20261008", "biz_latest": "20261008", "ind_latest": "20261008",
                 "ok": True, "notes": []},
        "materialize": {"rows": 1, "codes": 1, "seconds": 0.1},
        "scan": {"rows": 1, "signal_on": 1, "buy_edges": 1},
        "candidates": [{"ts_code": "600026.SH", "raw_close": 22.62, "chg_pct": 0.1,
                        "amount_yi": 8.7, "suggest_shares": 1300, "suggest_weight": 0.29,
                        "stop_ref": 20.36}],
        "positions": [{"ts_code": "000723.SZ", "entry_date": "2026-09-09", "entry_price": 3.85,
                       "last": 3.54, "pnl_pct": -0.08}],
        "positions_after_target": 0,
        "suggestions": {"sells": [{"ts_code": "000723.SZ", "frac": None, "reason": "止损"}],
                        "blocks": [], "scales": [], "events": 250},
        "planned_exits": [{"ts_code": "000723.SZ", "entry_date": "2026-09-09",
                           "next": {"date": "2026-09-23", "reason": "止损", "frac": None},
                           "planned": [], "overdue": True}],
        "advice_error": None, "state": {"days": 250, "fills": 1},
        "risk": {"dd": 0.0221, "peak": 100360.0, "window": 250, "equity_last": 98140.0},
        "params": {"pct_per_position": 0.3, "stop_loss": -0.1, "dd_reduce": 0.15,
                   "dd_liquidate": 0.25, "max_positions": 3, "expire_bars": 15},
        "universe": ["pool:b2_lowvol_800"], "bars_start": "20230701", "fin_sql": "b2_ind.sql",
        "report": {"markdown": None, "json": None},
    }
    md = report_mod.build(payload)
    for key in ("## 0. 数据水位", "## 1. 今日候选", "## 2. 持仓与退出建议",
                "## 3. 组合风控读数", "## 4. 口径与数据来源", "计划出场已过期"):
        assert key in md, f"报告缺节：{key}"
    # 空候选 + 空持仓也要能出（降级分支不得整节消失）
    p2 = dict(payload, candidates=[], positions=[], planned_exits=[])
    md2 = report_mod.build(p2)
    assert "**无候选**" in md2 and "（空仓）" in md2, md2


# ---------------------------------------------------------------- 需要 lake（--full）

@case
def t_aggregate_day():
    """1min 行 → 当天日线 partial bar 的聚合口径（纯函数，不联网）。"""
    from live import quotes
    rows = [("20261009", "0930", 10.0, 10.5, 9.9, 10.2, 100),
            ("20261009", "0931", 10.2, 10.8, 10.1, 10.6, 200),
            ("20261009", "1500", 10.6, 11.0, 10.5, 10.9, 300),
            ("20261008", "1500", 1.0, 1.0, 1.0, 1.0, 1)]
    b = quotes.aggregate_day(rows, "20261009")
    assert b["raw_open"] == 10.0 and b["raw_close"] == 10.9, b
    assert b["raw_high"] == 11.0 and b["raw_low"] == 9.9, b
    assert b["bars_1m"] == 3, b
    assert abs(b["vol"] - 600 * 100) < 1e-9, b        # 手 → 股 ×100
    assert quotes.aggregate_day(rows, "20261010") is None


@case
def t_reconcile_detects():
    """预演 vs 正式对拍：一致 ⇒ rc=0；动作集合有差 ⇒ **rc=1**（差异不许当通过）；兼容 UTF-16 重定向产物。"""
    from live import cli as live_cli
    d8 = "20261007"
    base = {"account": {"initial_capital": 100000.0}, "date": d8, "positions": [],
            "suggestions": {"sells": []}, "planned_exits": [],
            "risk": {"equity_last": 100000.0, "dd": 0.0},
            "candidates": [{"ts_code": "600026.SH", "raw_close": 22.62, "suggest_shares": 1300,
                            "stop_ref": 20.358}]}
    store.ensure_account("t_rc", 100000.0)
    d = config.REPORT_DIR / "t_rc" / d8
    d.mkdir(parents=True, exist_ok=True)
    (d / "操作单.json").write_text(json.dumps({**base, "mode": "close"}, ensure_ascii=False),
                                  encoding="utf-8")
    (d / "操作单_预演.json").write_text(json.dumps({**base, "mode": "realtime"}, ensure_ascii=False),
                                       encoding="utf-16")     # 故意 UTF-16（PowerShell > 的产物）
    cap = {}
    real = live_cli._emit
    live_cli._emit = lambda cmd, data, as_json, human=None: cap.update(data)
    try:
        spec = {"--strategy": str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"),
                "--account": "t_rc", "--date": d8, "--json": True}   # 账本用 t_rc（两份单是合成的）
        rc = live_cli.cmd_reconcile(spec, True)
        assert rc == 0 and cap["verdict"] == "一致", (rc, cap.get("verdict"), cap.get("diffs"))
        bad = json.loads((d / "操作单_预演.json").read_text(encoding="utf-16"))
        bad["candidates"][0]["suggest_shares"] = 200          # 股数不一致 ⇒ 必须判差异
        (d / "操作单_预演.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        cap.clear()
        rc2 = live_cli.cmd_reconcile(spec, True)
        assert rc2 == 1 and cap["diffs"], f"差异未判出：{cap.get('diffs')}"
    finally:
        live_cli._emit = real


@case
def t_sheet_merges():
    """组合操作单：跨账本合并买入/卖出/过期计划 + **同标的买卖冲突**提示（离线合成两份操作单.json）。"""
    from live import cli as live_cli
    d8 = "20261008"
    store.ensure_account("t_bs1", 100000.0)
    store.ensure_account("t_bs2", 100000.0)
    for book, payload in (
        ("t_bs1", {"account": {"initial_capital": 100000.0}, "date": d8, "mode": "close",
                   "candidates": [{"ts_code": "600026.SH", "raw_close": 22.62, "suggest_shares": 1300,
                                   "stop_ref": 20.36, "suggest_weight": 0.29}],
                   "positions": [], "suggestions": {"sells": []}, "planned_exits": [],
                   "risk": {"equity_last": 100000.0, "dd": 0.0}}),
        ("t_bs2", {"account": {"initial_capital": 100000.0}, "date": d8, "mode": "close",
                   "candidates": [], "positions": [{"ts_code": "600026.SH", "qty": 1000, "last": 22.6}],
                   "suggestions": {"sells": [{"ts_code": "600026.SH", "reason": "破位"}]},
                   "planned_exits": [{"ts_code": "600026.SH",
                                     "next": {"date": "2026-09-23", "reason": "止损"}, "overdue": True}],
                   "risk": {"equity_last": 90000.0, "dd": 0.1}}),
    ):
        d = config.REPORT_DIR / book / d8
        d.mkdir(parents=True, exist_ok=True)
        (d / "操作单.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    cap = {}
    real = live_cli._emit
    live_cli._emit = lambda cmd, data, as_json, human=None: cap.update(data)
    try:
        live_cli.cmd_sheet({"--date": d8, "--json": True}, True)
    finally:
        live_cli._emit = real
    assert cap["conflicts"] == ["600026.SH"], cap.get("conflicts")
    buys = [x for x in cap["buys"] if x["ts_code"] == "600026.SH"]
    assert buys and abs(buys[0]["amount"] - 1300 * 22.62) < 1e-6, buys
    sells = [x for x in cap["sells"] if x["ts_code"] == "600026.SH"]
    assert sells and sells[0]["held"] == 1000, sells
    assert [x["ts_code"] for x in cap["expired"]] == ["600026.SH"], cap.get("expired")
    assert Path(cap["report"]).exists(), cap.get("report")


@case
def t_daily_guard():
    """daily 的"日更未完成"守门：库里最新 < 今天（工作日）⇒ **rc=1 停手**（自动化不许静默用旧数据）。"""
    from live import cli as live_cli, feeds as _feeds
    real = _feeds.latest_trade_day
    _feeds.latest_trade_day = lambda: "20200101"          # 明显早于今天（工作日）
    try:
        rc = live_cli.cmd_daily({"--json": True}, True)
        assert rc == 1, f"守门没拦：rc={rc}"
        live_cli._run_all = lambda opts, as_json: (0, [{"book": "x", "ok": True}])
        rc2 = live_cli.cmd_daily({"--json": True, "--force": True}, True)
        assert rc2 == 0, f"--force 应越过守门：rc={rc2}"
    finally:
        _feeds.latest_trade_day = real


@case
def t_freeze_roundtrip():
    """策略钉版：副本/manifest/sha 一致、重复钉版幂等、未钉版账本 --frozen 必须拒。"""
    from live import cli as live_cli
    from strategy.loader import load
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    rc = live_cli.cmd_freeze({"--strategy": src, "--account": "t_fz", "--json": True}, True)
    assert rc == 0, rc
    man = live_cli.frozen_manifest("t_fz")
    assert man and Path(man["copy"]).exists(), man
    assert load(man["copy"]).sha256 == man["sha256"], "副本 sha 必须与 manifest 一致"
    assert load(man["copy"]).sha256 == load(src).sha256, "钉版必须与源文件同源"
    assert man["universe"] == ["pool:b2_lowvol_800"] and man["fin_sql"] == "b2_ind.sql", man
    rc2 = live_cli.cmd_freeze({"--strategy": src, "--account": "t_fz", "--json": True}, True)
    assert rc2 == 0 and live_cli.frozen_manifest("t_fz")["sha256"] == man["sha256"], "重复钉版应幂等"
    code, payload = live_cli._run_book({"--frozen": True, "--json": True}, "no_such_book", src,
                                       True, emit=False)
    assert code == 1 and payload is None, f"未钉版账本 --frozen 必须拒：{(code, payload)}"


@case
def t_partial_flag():
    """盘中判据：最后一根 1min < 15:00 ⇒ partial（预演口径必须显式声明）—— 离线判据，不联网。"""
    from live import quotes
    day = "20261009"
    def mk(last_hm):
        def f(code, dates):
            return ("tencent", [(dates[0], "0930", 10.0, 10.5, 9.9, 10.2, 100),
                                (dates[0], last_hm, 10.2, 10.6, 10.1, 10.5, 200)])
        return f
    quotes._fetcher = lambda: mk("1000")
    r1 = quotes.fetch_day_bars(["000001.SZ"], day, retries=1, sleep=0)
    assert r1["partial"] is True and r1["as_of"] == "1000", r1
    quotes._fetcher = lambda: mk("1500")
    r2 = quotes.fetch_day_bars(["000001.SZ"], day, retries=1, sleep=0)
    assert r2["partial"] is False and r2["as_of"] == "1500", r2


@case
def t_undo_correction():
    """撤销误录：dry-run 不删；候选不唯一拒删；--yes 删且写更正台账；现金回到初始。"""
    store.ensure_account("t_ud", 100000.0)
    store.add_fill("t_ud", "000001.SZ", "buy", "2026-09-09", 10.0, 1000)
    r1 = store.delete_fill("t_ud", "000001.SZ", date="2026-09-09", dry_run=True)
    assert r1["matched"] and r1["deleted"] == 0 and r1["dry_run"], r1
    assert len(store.fills("t_ud")) == 1, "dry-run 不该真删"
    store.add_fill("t_ud", "000001.SZ", "buy", "2026-09-09", 11.0, 1000)   # 同码同日第二笔 ⇒ 不唯一
    r2 = store.delete_fill("t_ud", "000001.SZ", date="2026-09-09", dry_run=False)
    assert r2["ambiguous"] and r2["deleted"] == 0 and len(r2["matched"]) == 2, r2
    r3 = store.delete_fill("t_ud", "000001.SZ", date="2026-09-09", price=10.0, qty=1000, dry_run=False)
    assert r3["deleted"] == 1, r3
    assert len(store.fills("t_ud")) == 1
    c = store.corrections("t_ud")
    assert c and c[0]["price"] == 10.0 and c[0]["qty"] == 1000, c
    store.delete_fill("t_ud", "000001.SZ", date="2026-09-09", price=11.0, qty=1000, dry_run=False)
    assert store.positions("t_ud") == [], store.positions("t_ud")
    cs = store.cash_series("t_ud")            # ⚠️ 全撤光后没有现金流事件 ⇒ 空 dict（不是 0）
    assert (not cs) or abs(list(cs.values())[-1] - 100000.0) < 1e-6, cs


@case
def t_undo_blocks_downstream():
    """🔴 LV-01（2026-10-11 全项目深度review）：删除被后续卖单依赖的买单必须被拒 ——
    修复前先 DELETE 后（cli）才报 positions，台账先变坏账。修后：删除前重放净持仓，
    任一时点 <0 ⇒ blocked、台账不动（rc=1 rejected 由 cli 映射）。"""
    store.ensure_account("t_ud2", 100000.0)
    store.add_fill("t_ud2", "000001.SZ", "buy", "2026-09-09", 10.0, 1000)
    store.add_fill("t_ud2", "000001.SZ", "sell", "2026-09-10", 11.0, 1000)
    r = store.delete_fill("t_ud2", "000001.SZ", date="2026-09-09", dry_run=False)
    assert r["deleted"] == 0 and r.get("blocked"), r
    assert len(store.fills("t_ud2")) == 2, "台账必须原封不动"
    # 先撤卖单（删除卖单只会抬净持仓，不构成下游依赖）⇒ 买单随后可正常撤
    r2 = store.delete_fill("t_ud2", "000001.SZ", date="2026-09-10", dry_run=False)
    assert r2["deleted"] == 1 and not r2.get("blocked"), r2
    r3 = store.delete_fill("t_ud2", "000001.SZ", date="2026-09-09", dry_run=False)
    assert r3["deleted"] == 1 and not r3.get("blocked"), r3
    assert store.positions("t_ud2") == [], store.positions("t_ud2")


@case
def t_account_provenance():
    """账户必须记住"怎么建的"（策略文件/池/参数）—— run --all 靠它复现每个账本。"""
    store.ensure_account("t9", 50000.0, strategy_file=r"E:\x\b2_lowvol.py",
                         universe=["pool:b2_lowvol_800"], params={"stop_loss": -0.1})
    a = store.get_account("t9")
    assert a["strategy_file"].endswith("b2_lowvol.py"), a
    assert a["universe"] == ["pool:b2_lowvol_800"], a
    assert a["params"] == {"stop_loss": -0.1}, a
    listed = {x["strategy"]: x for x in store.list_accounts()}
    assert listed["t9"]["universe"] == ["pool:b2_lowvol_800"], listed["t9"]


@case
def t_inject_parity():
    """注入链路对拍：把**真实某日**的日线注入到"该日之前"的产物上，信号必须与正式口径逐条一致。

    这是"预演信号可信"的前提判据：注入用真实 ind 行（ind_day_path）⇒ 排除近似，只验链路本身
    （bars 追加 / in_universe / ind 当日行 / 策略 SQL 照跑）。
    """
    from strategy.loader import load
    from live import realtime as rt
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    full = feeds.materialize(strat, "20261008", work_dir=Path(_TMP) / "work_full")
    import duckdb
    con = duckdb.connect(":memory:")
    days = [r[0] for r in con.execute(
        f"SELECT DISTINCT strftime(time, '%Y-%m-%d') FROM read_parquet('{full['bars']}') ORDER BY 1").fetchall()]
    target = "2026-09-08"                      # 有信号的日子（000723.SZ）
    prev = days[days.index(target) - 1]
    snap = con.execute(f"""
        SELECT ts_code, raw_open, raw_high, raw_low, raw_close, CAST(vol AS BIGINT) AS vol
        FROM read_parquet('{full["bars"]}') WHERE strftime(time, '%Y-%m-%d') = '{target}'""").df()
    pool = set(con.execute(f"""
        SELECT ts_code FROM read_parquet('{full["bars"]}')
        WHERE strftime(time, '%Y-%m-%d') = '{target}' AND in_universe""").df()["ts_code"])
    con.close()
    # 正式口径：完整产物上该日的候选
    scan_full = sig_mod.run_signal_scan(strat, full["bars"], full["ind_sql"], Path(_TMP) / "sig_full")
    official = set(sig_mod.entry_candidates(scan_full["decisions"], target.replace("-", ""))["ts_code"])
    assert official, "该日正式口径无候选 —— 对拍日期选错"
    # 注入口径：物化到该日之前 → 注入该日真实 bar（含真实 ind 行）→ 跑信号
    prev8 = prev.replace("-", "")
    base = feeds.materialize(strat, prev8, work_dir=Path(_TMP) / "work_prev")
    inj = rt.inject_day(base["bars"], base["ind"], snap, Path(_TMP) / "work_inj",
                        target.replace("-", ""), pool_codes=pool, ind_day_path=full["ind"])
    scan_inj = sig_mod.run_signal_scan(strat, inj["bars"], full["ind_sql"], Path(_TMP) / "sig_inj")
    got = set(sig_mod.entry_candidates(scan_inj["decisions"], target.replace("-", ""))["ts_code"])
    assert got == official, f"注入 {sorted(got)} != 正式 {sorted(official)}"
    assert inj["n_injected"] > 0 and inj["n_ind"] > 0, inj


@case
def t_inject_parity_computed():
    """**预演=正式** 的关键判据：不喂真实 ind 行，改用 `indicators.kdj_atr` **现算**当日指标，
    候选仍须与正式口径一致（验证"现算口径 + warmup 残差"不影响决策）。"""
    from strategy.loader import load
    from live import realtime as rt
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    full = feeds.materialize(strat, "20261008", work_dir=Path(_TMP) / "work_full2")
    import duckdb
    con = duckdb.connect(":memory:")
    days = [r[0] for r in con.execute(
        f"SELECT DISTINCT strftime(time, '%Y-%m-%d') FROM read_parquet('{full['bars']}') ORDER BY 1").fetchall()]
    target = "2026-09-08"
    prev = days[days.index(target) - 1]
    snap = con.execute(f"""
        SELECT ts_code, raw_open, raw_high, raw_low, raw_close, CAST(vol AS BIGINT) AS vol
        FROM read_parquet('{full["bars"]}') WHERE strftime(time, '%Y-%m-%d') = '{target}'""").df()
    pool = set(con.execute(f"""
        SELECT ts_code FROM read_parquet('{full["bars"]}')
        WHERE strftime(time, '%Y-%m-%d') = '{target}' AND in_universe""").df()["ts_code"])
    con.close()
    scan_full = sig_mod.run_signal_scan(strat, full["bars"], full["ind_sql"], Path(_TMP) / "sig_full2")
    official = set(sig_mod.entry_candidates(scan_full["decisions"], target.replace("-", ""))["ts_code"])
    assert official, "该日正式口径无候选 —— 对拍日期选错"
    base = feeds.materialize(strat, prev.replace("-", ""), work_dir=Path(_TMP) / "work_prev2")
    inj = rt.inject_day(base["bars"], base["ind"], snap, Path(_TMP) / "work_inj2",
                        target.replace("-", ""), pool_codes=pool, compute_ind=True)
    assert inj["n_ind"] > 0, f"现算指标没产出当日行：{inj}"
    scan_inj = sig_mod.run_signal_scan(strat, inj["bars"], full["ind_sql"], Path(_TMP) / "sig_inj2")
    got = set(sig_mod.entry_candidates(scan_inj["decisions"], target.replace("-", ""))["ts_code"])
    assert got == official, f"现算口径 {sorted(got)} != 正式 {sorted(official)}"


@case
def t_indicators_vs_lake():
    """现算指标 vs **指标库官方值**（ind.rs 口径复刻的独立判据）。"""
    from live import indicators
    import duckdb
    from lakedb import lake_attach
    strat, mat = _strat_and_bars()
    con = duckdb.connect(":memory:")
    lake_attach(con, "ind", alias="indlake", ro=True, use=False)
    codes = [r[0] for r in con.execute(
        f"SELECT DISTINCT ts_code FROM read_parquet('{mat['bars']}') ORDER BY ts_code LIMIT 12").fetchall()]
    lit = ",".join("'" + c + "'" for c in codes)
    frame = con.execute(f"SELECT ts_code, time, high, low, close FROM read_parquet('{mat['bars']}') "
                        f"WHERE ts_code IN ({lit})").df()
    mine = indicators.kdj_atr(frame)
    off = con.execute(f"SELECT ts_code, CAST(trade_date AS DATE) AS time, kdj_j, atr_14 "
                      f"FROM indlake.ind_day WHERE ts_code IN ({lit}) "
                      f"AND CAST(trade_date AS DATE) >= DATE '2026-09-01'").df()
    con.close()
    m = mine.merge(off, on=["ts_code", "time"], suffixes=("_mine", "_off"))
    assert len(m) > 100, f"可比行数太少：{len(m)}"
    for col, tol in (("kdj_j", 1e-9), ("atr_14", 1e-9)):
        d = (m[f"{col}_mine"] - m[f"{col}_off"]).abs().max()
        assert d < tol, f"{col} 最大绝对差 {d:.3e} >= {tol}"


@case
def t_backfill_eval():
    """eval --backfill：把历史买入边沿补登进台账，再评出前向收益（否则新系统复盘恒为灰）。"""
    from strategy.loader import load
    from live import cli as live_cli
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    store.ensure_account("t5", 100000.0, strategy_file=str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"),
                         universe=strat.config.get("universe"))
    info = live_cli._backfill_signals("t5", strat, 30)
    assert info["logged"] >= 1, info
    assert "20260908" in info["signal_days"], info
    got = store.signals_on("t5", "20260908")
    assert got and got[0]["kind"] == "buy_candidate" and got[0]["ts_code"] == "000723.SZ", got
    res = review.evaluate("t5", info["bars"], 20)
    row = res["rows"][0]
    assert abs(row["entry"] - 3.85) < 1e-6, row          # 次一交易日开盘（09-09）
    assert row["d1"] is not None and row["mae"] is not None, row


@case
def t_doctor_judges():
    """doctor 的三条关键判据必须真的会红：水位、除权覆盖、池覆盖。"""
    import duckdb
    from pathlib import Path as _P
    biz = feeds.latest_trade_day()
    ind = feeds.ind_latest_day()
    assert ind >= biz, (ind, biz)
    files = sorted((config.ROOT / "parquet_v2" / "xdxr").glob("*.parquet"))
    assert files, "xdxr 事件表缺失"
    mx = duckdb.connect().execute(
        f"SELECT max(ex_date) FROM read_parquet('{files[-1].as_posix()}')").fetchone()[0]
    assert str(mx) >= biz, f"除权事件表落后：{mx} < {biz}"
    from lakedb import lake_attach
    con = duckdb.connect(":memory:")
    try:
        lake_attach(con, "pools", ro=True, use=False)
        rows = con.execute("SELECT pool, max(COALESCE(CAST(valid_to AS VARCHAR), '9999-12-31')) "
                           "FROM pool.pool_members GROUP BY 1").fetchall()
    finally:
        con.close()
    for pool, end in rows:
        assert str(end).replace("-", "") >= biz, f"池 {pool} 区间末端 {end} < {biz}（未刷新？）"


ORACLE_SQL = """
  WITH iv AS (SELECT ts_code, valid_from, valid_to FROM pool.pool_members WHERE pool='b2_lowvol_800'),
  cal AS (SELECT DISTINCT trade_date AS time FROM biz.day_adj
          WHERE trade_date BETWEEN DATE '2023-07-01' AND DATE '2026-10-08'),
  mem AS (SELECT DISTINCT iv.ts_code, c.time FROM iv JOIN cal c
          ON c.time >= iv.valid_from AND (iv.valid_to IS NULL OR c.time <= iv.valid_to)),
  src AS (
    SELECT d.ts_code, d.trade_date AS time, d.open, d.high, d.close, d.amount, i.kdj_j,
           avg(d.close) OVER w5 ma5, avg(d.close) OVER w10 ma10,
           avg(d.close) OVER w20 ma20, avg(d.close) OVER w30 ma30,
           d.close / lag(d.close) OVER (PARTITION BY d.ts_code ORDER BY d.trade_date) - 1 AS pct_chg
    FROM biz.day_adj d JOIN mem m ON m.ts_code = d.ts_code AND m.time = d.trade_date
    LEFT JOIN indlake.ind_day i ON i.ts_code = d.ts_code AND i.trade_date = d.trade_date
    WINDOW w5 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
           w10 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 9 PRECEDING AND CURRENT ROW),
           w20 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
           w30 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)),
  base AS (SELECT *, min(kdj_j) OVER w1 j_min_lb, arg_min(time, kdj_j) OVER w1 j_low_time,
           count(kdj_j) OVER w1 j_cnt, min(kdj_j) OVER w2 j_min20 FROM src
    WINDOW w1 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 10 PRECEDING AND CURRENT ROW),
           w2 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 20 PRECEDING AND CURRENT ROW)),
  at_low AS (SELECT b.*, l.close lo_close, l.ma5 lo_ma5, l.ma10 lo_ma10, l.ma20 lo_ma20, l.ma30 lo_ma30
             FROM base b LEFT JOIN base l ON l.ts_code=b.ts_code AND l.time=b.j_low_time)
  SELECT strftime(time, '%Y%m%d') AS d, ts_code FROM at_low
  WHERE j_min_lb < 5 AND lo_close IS NOT NULL AND lo_ma30 IS NOT NULL
    AND (lo_ma5+lo_ma10+lo_ma20+lo_ma30) > 0
    AND abs(lo_close/((lo_ma5+lo_ma10+lo_ma20+lo_ma30)/4.0)-1.0) <= 0.05 AND j_cnt >= 3
    AND close > open AND pct_chg >= 0.04
    AND (high-close)/NULLIF(close-open,0) <= 0.03
    AND kdj_j < 55 AND (kdj_j - j_min20) >= 5 AND amount >= 5.0e7
    AND substr(ts_code,1,3) NOT IN ('300','301','688')
    AND substr(ts_code,1,1) NOT IN ('4','8')
"""


def _strat_and_bars():
    from strategy.loader import load
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    mat = feeds.materialize(strat, "20261008", work_dir=Path(_TMP) / "work")
    return strat, mat


@case
def t_parity_oracle():
    """独立 oracle 对拍：live 候选（物化 bars → 策略 SQL）== 直接查源表复算的入场清单。

    为什么不用 runner.run 当参考：SQL 信号策略（ctx.sql_signal）在 pandas 路径上**设计性拒绝**
    （实测 BadArgs：须返回 Series/array，得到 SqlSignal），所以参考实现只能另写一条 ——
    本用例按 B2 的入场条件在**源表**（biz.day_adj + indlake.ind_day + 池区间）上重算，
    与策略文件零共享代码；日期挑**有信号**的 2026-09-08（否则 0==0 的对拍没有信息量）。
    """
    import duckdb
    from lakedb import lake_attach
    strat, mat = _strat_and_bars()
    out = Path(_TMP) / "sig"
    scan = sig_mod.run_signal_scan(strat, mat["bars"], mat["ind_sql"], out)
    live_set = set(sig_mod.entry_candidates(scan["decisions"], "20260908")["ts_code"])
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    config.lake_attach(con, "biz")
    lake_attach(con, "ind", alias="indlake", ro=True, use=False)
    lake_attach(con, "pools", ro=True, use=False)
    rows = con.execute(ORACLE_SQL).fetchall()
    con.close()
    oracle = {c for d, c in rows if d == "20260908"}
    assert oracle, "oracle 为空 —— 对拍无意义（日期选错）"
    assert live_set == oracle, f"live={sorted(live_set)} oracle={sorted(oracle)}"


@case
def t_advice_overdue():
    """实盘台账 → manage 出场计划：早该止损的持仓必须判 overdue，权益 = 现金 + 持仓市值。"""
    from strategy.loader import load
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    mat = feeds.materialize(strat, "20261008", work_dir=Path(_TMP) / "work")
    store.ensure_account("t2", 100000.0)
    store.add_fill("t2", "000723.SZ", "buy", "2026-09-09", 3.85, 6000)
    info = advice.synth_state("t2", strat, mat["bars"], "20261008")
    import pandas as pd
    eq = pd.read_parquet(Path(info["state_dir"]) / "equity.parquet")
    last = eq.iloc[-1]
    px = feeds.raw_close_map(mat["bars"], "20261008")["000723.SZ"]
    assert abs(float(last["equity"]) - (float(last["cash"]) + 6000 * px)) < 1e-6, last
    mgr = advice.run_advice(strat, info["state_dir"], mat["bars"], mat["ind"])
    pos = store.positions("t2")
    planned = advice.planned_exits(mgr, pos, "20261008")
    assert planned and planned[0]["overdue"] is True, planned
    assert planned[0]["next"]["date"][:10] < "2026-10-08", planned


@case
def t_late_fills_excluded():
    """晚于目标日的成交不得进入当日 state（否则现金/权益被未来成交污染）。"""
    from strategy.loader import load
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    mat = feeds.materialize(strat, "20261008", work_dir=Path(_TMP) / "work")
    store.ensure_account("t3", 100000.0)
    store.add_fill("t3", "000723.SZ", "buy", "2026-09-09", 3.85, 1000)
    store.add_fill("t3", "600026.SH", "buy", "2026-10-09", 22.80, 100)   # 目标日之后
    info = advice.synth_state("t3", strat, mat["bars"], "20261008")
    assert info["fills_after_target"] == 1, info
    import pandas as pd
    tr = pd.read_parquet(Path(info["state_dir"]) / "trades.parquet")
    assert set(tr["ts_code"]) == {"000723.SZ"}, tr


def main(argv: list[str]) -> int:
    full = "--full" in argv
    print(f"apps/live 测试（{'full' if full else '快档'}；隔离目录 {_TMP}）")
    fast = [t_store_roundtrip, t_idempotent_logs, t_report_build, t_account_provenance,
            t_aggregate_day, t_partial_flag, t_daily_guard, t_freeze_roundtrip,
            t_sheet_merges, t_reconcile_detects, t_undo_correction,
            t_undo_blocks_downstream]
    for t in fast:
        t()
    if full:
        for t in (t_parity_oracle, t_advice_overdue, t_late_fills_excluded,
                  t_backfill_eval, t_doctor_judges, t_inject_parity,
                  t_inject_parity_computed, t_indicators_vs_lake):
            t()
    else:
        print("  · 跳过需要 lake 的 3 例（--full 开启：双实现对拍/出场计划/未来成交隔离）")
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    n_bad = len(RESULTS) - n_ok
    print(f"==> PASS {n_ok} / FAIL {n_bad}")
    shutil.rmtree(_TMP, ignore_errors=True)
    return 0 if n_bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
