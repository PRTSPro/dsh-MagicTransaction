# -*- coding: utf-8 -*-
r"""test_virtual_account.py —— 监测「虚拟账户」模式（`mode=virtual`）的回归与**手算对账**。

跑法：`%PY% apps\live_crypto\tests\test_virtual_account.py`

## 这些用例防的是什么

2026-12-03 老板要「一个策略一个卡片，两种运行方式」——第二种是虚拟账户：
按策略目标**模拟成交**，维护虚拟持仓 / 现金 / 权益。这个模块的读数会被当成
"这策略真跑下去会怎样"，所以**口径必须与回测对齐**，否则数字没有参考价值。

因此本文件按「手算 = 代码」对账，钉死四件事：

1. **成交价 = 下一根 bar 的开盘价**（`fill_mode=next_open`）；拿不到就挂起，**绝不用 close 冒充 open**；
2. **手续费 10bp / 边**，买卖都收；
3. **只在权重变化时下单**（边沿型语义）——否则每根 bar 按价格漂移再平衡，会被手续费磨死；
4. 账本**只落在隔离根**里，删掉可重建；`mode=signal` 的历史不参与建账（两种模式不串数据）。

另有两条负例：`computed=false` 的轮次**不许推进**（防拿空 targets 当"全部平仓"），
倒序 bar **不许推进**（防盘后补跑把账本搅乱）。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import virtual_account as va   # noqa: E402

PASS = FAIL = 0
TOL = 1e-6


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def near(a, b, tol: float = TOL) -> bool:
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


STEP = 5 * 60_000
#: 🔴 必须落在 5m 栅格上：`bars_cache.load` 会校验 time % bar_ms == 0（这是它的既有判据）
BASE_MS = (1_766_000_000_000 // STEP) * STEP


def _bars(rows):
    """rows = [(sym, bar_index, open, close)] → bars_cache 形状的 DataFrame。"""
    import pandas as pd

    return pd.DataFrame(
        [{"ts_code": s, "time": pd.to_datetime(BASE_MS + i * STEP, unit="ms"),
          "open": float(o), "high": float(max(o, c)), "low": float(min(o, c)),
          "close": float(c), "vol": 1.0, "amount": 1.0} for s, i, o, c in rows],
        columns=["ts_code", "time", "open", "high", "low", "close", "vol", "amount"],
    )


#: 四根 5m bar 的行情（AA 做多腿 / BB 做空腿）
ROWS = [
    ("AAAUSDT", 0, 100.0, 100.5), ("BBBUSDT", 0, 50.0, 50.5),
    ("AAAUSDT", 1, 101.0, 102.0), ("BBBUSDT", 1, 51.0, 50.0),
    ("AAAUSDT", 2, 102.5, 102.8), ("BBBUSDT", 2, 50.2, 49.8),
    ("AAAUSDT", 3, 103.0, 104.0), ("BBBUSDT", 3, 49.5, 49.0),
]


def _root(tmp: Path) -> Path:
    return tmp / "monitor_root"


def _bars_upto(n: int):
    return _bars([r for r in ROWS if r[1] <= n])


# ────────────────────────────── 用例 ──────────────────────────────

def case_index(tmp: Path) -> None:
    print("[1] bars_index / 下一根 open 的取法")
    idx = va.bars_index(_bars_upto(3))
    check("两只标的都有索引", sorted(idx) == ["AAAUSDT", "BBBUSDT"], f"{sorted(idx)}")
    check("bar 数 = 4", len(idx["AAAUSDT"]["t"]) == 4, f"{len(idx['AAAUSDT']['t'])}")
    check("下一根 open：决策在 bar0 ⇒ bar1 的 101",
          va._next_open(idx["AAAUSDT"], BASE_MS) == (BASE_MS + STEP, 101.0),
          f"{va._next_open(idx['AAAUSDT'], BASE_MS)}")
    check("最后一根之后没有下一根（不许拿 close 顶）",
          va._next_open(idx["AAAUSDT"], BASE_MS + 3 * STEP) is None)
    try:
        va.bars_index(_bars_upto(0).drop(columns=["open"]))
        check("缺列必须报错", False, "没报错")
    except ValueError as e:
        check("缺列必须报错", "缺列" in str(e), str(e))


def case_three_rounds(tmp: Path) -> None:
    print("[2] 手算对账：开仓 → 持有 → 平仓（3 轮）")
    root = _root(tmp)
    bars0, bars1, bars2, bars3 = (_bars_upto(i) for i in range(4))

    # ── 第 1 轮：bar0 决策，只生成意图，不成交 ──
    s1 = va.round_step(root, targets={"AAAUSDT": 0.50, "BBBUSDT": -0.25},
                       bar_ms=BASE_MS, bar="b0", bars=bars0, interval="5m",
                       initial_cash=10000.0, commit=True)
    check("第1轮 ok 且首轮", s1["ok"] and s1["first_round"])
    check("第1轮不成交", s1["fills"] == [], f"{s1['fills']}")
    check("第1轮权益 = 初始现金 10000", near(s1["equity"], 10000.0), f"{s1['equity']}")
    pend = {p["symbol"]: p for p in s1["pending"]}
    check("AA 目标名义 = 0.50×10000 = 5000",
          near(pend["AAAUSDT"]["target_notional"], 5000.0), f"{pend['AAAUSDT']}")
    check("BB 目标名义 = -0.25×10000 = -2500",
          near(pend["BBBUSDT"]["target_notional"], -2500.0), f"{pend['BBBUSDT']}")

    # ── 第 2 轮：bar1 用**bar1 开盘价**成交 ──
    s2 = va.round_step(root, targets={"AAAUSDT": 0.50, "BBBUSDT": -0.25},
                       bar_ms=BASE_MS + STEP, bar="b1", bars=bars1, interval="5m",
                       initial_cash=10000.0, commit=True)
    fills = {f["symbol"]: f for f in s2["fills"]}
    check("第2轮成交 2 笔", len(s2["fills"]) == 2, f"{len(s2['fills'])}")
    # 手算：AA 数量 = 5000/101；BB 数量 = -2500/51
    check("AA 数量 = 5000/101（按 bar1 开盘价，不是 bar0 收盘价）",
          near(fills["AAAUSDT"]["qty"], 5000.0 / 101.0, 1e-9), f"{fills['AAAUSDT']['qty']}")
    check("BB 数量 = -2500/51",
          near(fills["BBBUSDT"]["qty"], -2500.0 / 51.0, 1e-9), f"{fills['BBBUSDT']['qty']}")
    check("AA 手续费 = 5000×10bp = 5.0",
          near(fills["AAAUSDT"]["fee"], 5.0, 1e-9), f"{fills['AAAUSDT']['fee']}")
    check("BB 手续费 = 2500×10bp = 2.5",
          near(fills["BBBUSDT"]["fee"], 2.5, 1e-9), f"{fills['BBBUSDT']['fee']}")
    # 现金 = 10000 - 5000 - 5 + 2500 - 2.5
    check("现金 = 10000−5000−5+2500−2.5 = 7492.5",
          near(s2["cash"], 7492.5, 1e-9), f"{s2['cash']}")
    # 权益 = 7492.5 + (5000/101)×102 + (−2500/51)×50
    eq2 = 7492.5 + (5000.0 / 101.0) * 102.0 - (2500.0 / 51.0) * 50.0
    check("权益 = 7492.5+5049.504950−2450.980392 = 10091.024558",
          near(s2["equity"], eq2, 1e-6), f"{s2['equity']} vs {eq2}")
    check("权重没变 ⇒ 第2轮不再下单", s2["created"] == [], f"{s2['created']}")
    check("权重没变 ⇒ 不撤未成交单（这里已成交，pending 应为空）",
          s2["pending"] == [], f"{s2['pending']}")

    # ── 第 3 轮：bar2 权重变化（AA 0.5→0），只生成平仓意图 ──
    s3 = va.round_step(root, targets={"AAAUSDT": 0.0, "BBBUSDT": -0.25},
                       bar_ms=BASE_MS + 2 * STEP, bar="b2", bars=bars2, interval="5m",
                       initial_cash=10000.0, commit=True)
    check("第3轮成交 0 笔（下一根还没收盘）", s3["fills"] == [], f"{s3['fills']}")
    check("第3轮 AA 目标名义归零",
          near(s3["pending"][0]["target_notional"], 0.0, 1e-9), f"{s3['pending']}")
    check("第3轮 BB 权重没变 ⇒ 不动",
          [c for c in s3["created"] if c["symbol"] == "BBBUSDT"] == [], f"{s3['created']}")

    # ── 第 4 轮：bar3 用 bar3 开盘价平掉 AA ──
    s4 = va.round_step(root, targets={"AAAUSDT": 0.0, "BBBUSDT": -0.25},
                       bar_ms=BASE_MS + 3 * STEP, bar="b3", bars=bars3, interval="5m",
                       initial_cash=10000.0, commit=True)
    f4 = {f["symbol"]: f for f in s4["fills"]}
    check("第4轮只平 AA 一笔", list(f4) == ["AAAUSDT"], f"{list(f4)}")
    check("AA 平仓价 = bar3 开盘 103", near(f4["AAAUSDT"]["px"], 103.0, 1e-9),
          f"{f4['AAAUSDT']['px']}")
    check("AA 已实现盈亏 = (103−101)×(5000/101) = 99.009901",
          near(f4["AAAUSDT"]["realized_pnl"], (103.0 - 101.0) * (5000.0 / 101.0), 1e-6),
          f"{f4['AAAUSDT']['realized_pnl']}")
    check("AA 平仓手续费 = 5099.0099×10bp = 5.099010",
          near(f4["AAAUSDT"]["fee"], 5099.009900990099 * 0.001, 1e-6), f"{f4['AAAUSDT']['fee']}")
    check("现金 = 7492.5+5099.009901−5.099010 = 12586.410891",
          near(s4["cash"], 12586.410891089109, 1e-6), f"{s4['cash']}")
    eq4 = 12586.410891089109 - (2500.0 / 51.0) * 49.0
    check("权益 = 12586.410891 − (2500/51)×49 = 10184.450107",
          near(s4["equity"], eq4, 1e-6), f"{s4['equity']} vs {eq4}")
    check("AA 已不在持仓", "AAAUSDT" not in va.load_account(root)["positions"],
          f"{list(va.load_account(root)['positions'])}")
    check("BB 仍持有 -2500/51", near((va.load_account(root)["positions"]["BBBUSDT"]["qty"]),
                                     -2500.0 / 51.0, 1e-9))


def case_no_next_open(tmp: Path) -> None:
    print("[3] 负例：拿不到下一根 open ⇒ 挂起，绝不用 close 成交")
    root = _root(tmp) / "no_next"
    bars0 = _bars_upto(0)
    va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0", bars=bars0,
                  interval="5m", initial_cash=10000.0, commit=True)
    # 下一轮仍在 bar1，但缓存只到 bar0 ⇒ 没有 bar1 的 open
    s = va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS + STEP, bar="b1",
                      bars=bars0, interval="5m", initial_cash=10000.0, commit=True)
    check("没有下一根 open ⇒ 0 笔成交", s["fills"] == [], f"{s['fills']}")
    check("意图仍在挂起", [p["symbol"] for p in s["pending"]] == ["AAAUSDT"], f"{s['pending']}")
    check("权益仍是 10000（没有偷偷按 bar0 close 建仓）", near(s["equity"], 10000.0), f"{s['equity']}")
    acct = va.load_account(root)
    check("账本里没有持仓", acct["positions"] == {}, f"{acct['positions']}")
    check("账本里没有成交记录",
          (not va.paths(root)["fills"].exists())
          or (not va.paths(root)["fills"].read_text(encoding="utf-8").strip()))


def case_out_of_order(tmp: Path) -> None:
    print("[4] 负例：倒序 bar 不许推进")
    root = _root(tmp) / "ooo"
    va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS + STEP, bar="b1",
                  bars=_bars_upto(1), interval="5m", initial_cash=10000.0, commit=True)
    before = json.loads(va.paths(root)["account"].read_text(encoding="utf-8"))
    s = va.round_step(root, targets={"AAAUSDT": 0.9}, bar_ms=BASE_MS, bar="b0",
                      bars=_bars_upto(1), interval="5m", initial_cash=10000.0, commit=True)
    after = json.loads(va.paths(root)["account"].read_text(encoding="utf-8"))
    check("倒序轮被拒", s["ok"] is False and s["code"] == "OUT_OF_ORDER", f"{s.get('code')}")
    check("账本一个字节都没动", before == after)


def case_reset(tmp: Path) -> None:
    print("[5] 删掉隔离根里的虚拟账本 ⇒ 从零重建")
    root = _root(tmp) / "reset"
    va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0",
                  bars=_bars_upto(0), interval="5m", initial_cash=10000.0, commit=True)
    ro = va.readout(root)
    check("重置前 exists=true", ro["exists"] is True)
    out = va.reset(root)
    check("reset 真的删了", out["removed"] is True and va.paths(root)["dir"].exists() is False)
    ro2 = va.readout(root)
    check("重置后 exists=false 且读数不炸", ro2["exists"] is False and ro2["positions"] == [])
    s = va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0",
                      bars=_bars_upto(0), interval="5m", initial_cash=10000.0, commit=True)
    check("重建后首轮仍是 10000 起", near(s["equity"], 10000.0) and s["first_round"] is True,
          f"{s['equity']}")


def case_no_commit(tmp: Path) -> None:
    print("[6] 预览（commit=false）不落盘")
    root = _root(tmp) / "preview"
    s = va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0",
                      bars=_bars_upto(0), interval="5m", initial_cash=12345.0, commit=False)
    check("预览能算出结果", s["ok"] is True and near(s["equity"], 12345.0), f"{s.get('equity')}")
    check("预览没有创建目录", not va.paths(root)["dir"].exists(), str(va.paths(root)["dir"]))
    check("预览标了 committed=false", s["committed"] is False)


def case_mode_isolation(tmp: Path) -> None:
    print("[7] 两种模式不串数据：signal 的历史不参与建账")
    root = _root(tmp) / "switch"
    root.mkdir(parents=True, exist_ok=True)
    # 伪造 signal 模式的历史（目标 0.9，轮数 500）—— 虚拟账本不许拿它当起点
    (root / "monitor.jsonl").write_text(json.dumps({"strategy": "x", "targets": {"AAAUSDT": 0.9},
                                                    "rounds": 500}) + "\n", encoding="utf-8")
    (root / "monitor_prev.json").write_text(json.dumps({"strategy": "x",
                                                        "targets": {"AAAUSDT": 0.9}}),
                                            encoding="utf-8")
    s = va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0",
                      bars=_bars_upto(0), interval="5m", initial_cash=10000.0, commit=True)
    check("首轮权益 = 初始现金（不是 signal 的 0.9 目标）", near(s["equity"], 10000.0), f"{s['equity']}")
    check("AA 目标名义 = 5000（0.5×10000）",
          near(s["pending"][0]["target_notional"], 5000.0), f"{s['pending']}")
    check("signal 的历史文件没被改写",
          json.loads((root / "monitor_prev.json").read_text(encoding="utf-8"))["targets"] ==
          {"AAAUSDT": 0.9})


def case_monitor_wiring(tmp: Path) -> None:
    print("[8] monitor 接线：computed=false 不推进 / 正常轮落账本")
    from apps.live_crypto import bars_cache as bc
    from apps.live_crypto import monitor as mon

    root = _root(tmp) / "wired"
    state = root / "state"
    cache = bc.cache_path(state, "5m")
    cache.parent.mkdir(parents=True, exist_ok=True)
    _bars_upto(0).to_parquet(cache, index=False)

    rec_bad = {"computed": False, "code": "BARS_UNAVAILABLE", "bar": "b0",
               "bar_open_ms": BASE_MS, "interval": "5m", "targets": {}}
    blk = mon._virtual_block(rec=rec_bad, state_dir=state, root=root, interval=300,
                             initial_cash=10000.0, commit=True)
    check("computed=false ⇒ ROUND_NOT_COMPUTED", blk.get("code") == "ROUND_NOT_COMPUTED", f"{blk}")
    check("computed=false ⇒ 不创建账本", not va.paths(root)["account"].exists())

    rec_ok = {"computed": True, "code": None, "bar": "b0", "bar_open_ms": BASE_MS,
              "interval": "5m", "targets": {"AAAUSDT": 0.5}}
    blk = mon._virtual_block(rec=rec_ok, state_dir=state, root=root, interval=300,
                             initial_cash=10000.0, commit=True)
    check("正常轮 ok", blk.get("ok") is True, f"{blk}")
    check("账本已落盘", va.paths(root)["account"].exists())
    check("账本在隔离根里", str(va.paths(root)["dir"]).startswith(str(root)))


def case_readout(tmp: Path) -> None:
    print("[9] 读数：持仓明细 / 指标 / 口径自述")
    root = _root(tmp) / "readout"
    for i in range(3):
        va.round_step(root, targets={"AAAUSDT": 0.5, "BBBUSDT": -0.25},
                      bar_ms=BASE_MS + i * STEP, bar=f"b{i}", bars=_bars_upto(i),
                      interval="5m", initial_cash=10000.0, commit=True)
    ro = va.readout(root)
    check("exists", ro["exists"] is True)
    check("权益曲线按 bar 记（3 根）", ro["equity_curve_total"] == 3, f"{ro['equity_curve_total']}")
    check("持仓 2 只", len(ro["positions"]) == 2, f"{ro['positions']}")
    aa = [p for p in ro["positions"] if p["symbol"] == "AAAUSDT"][0]
    check("AA 浮盈亏 = (mark−entry)×qty = (bar2 收盘 102.8−101)×(5000/101)",
          near(aa["upnl"], (102.8 - 101.0) * (5000.0 / 101.0), 1e-6), f"{aa['upnl']}")
    check("口径自述含 next_open", "next_open" in ro["basis"] and "10bp" in ro["basis"], ro["basis"][:60])
    check("口径自述含 10bp 费用", "10bp" in ro["basis"])
    check("指标有最大回撤与换手", "max_drawdown_pct" in ro["metrics"] and "turnover_x" in ro["metrics"])
    # 换手 = (5000+2500)/10000 = 0.75x
    check("换手 = 0.75x", near(ro["metrics"]["turnover_x"], 0.75, 1e-6), f"{ro['metrics']['turnover_x']}")
    check("费用拖累 = 7.5/10000 = 0.075%",
          near(ro["metrics"]["fee_drag_pct"], 0.075, 1e-6), f"{ro['metrics']['fee_drag_pct']}")


def case_strategy_guard(tmp: Path) -> None:
    print("[10] 负例：同一隔离根换策略 ⇒ 拒绝推进（要显式 reset）")
    root = _root(tmp) / "swap"
    va.round_step(root, targets={"AAAUSDT": 0.5}, bar_ms=BASE_MS, bar="b0",
                  bars=_bars_upto(0), interval="5m", initial_cash=10000.0,
                  commit=True, strategy="strat_a")
    before = json.loads(va.paths(root)["account"].read_text(encoding="utf-8"))
    s = va.round_step(root, targets={"AAAUSDT": 0.9}, bar_ms=BASE_MS + STEP, bar="b1",
                      bars=_bars_upto(1), interval="5m", initial_cash=10000.0,
                      commit=True, strategy="strat_b")
    after = json.loads(va.paths(root)["account"].read_text(encoding="utf-8"))
    check("换策略被拒", s.get("code") == "STRATEGY_MISMATCH", f"{s.get('code')}")
    check("账本一个字节都没动", before == after)
    check("账本记了自己的策略名", after.get("strategy") == "strat_a", f"{after.get('strategy')}")
    va.reset(root)
    s2 = va.round_step(root, targets={"AAAUSDT": 0.9}, bar_ms=BASE_MS + STEP, bar="b1",
                       bars=_bars_upto(1), interval="5m", initial_cash=10000.0,
                       commit=True, strategy="strat_b")
    check("reset 后可换策略、从 10000 起",
          s2.get("ok") is True and near(s2["equity"], 10000.0), f"{s2.get('code')} {s2.get('equity')}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="virtual_acct_"))
    try:
        case_index(tmp)
        case_three_rounds(tmp)
        case_no_next_open(tmp)
        case_out_of_order(tmp)
        case_reset(tmp)
        case_no_commit(tmp)
        case_mode_isolation(tmp)
        case_monitor_wiring(tmp)
        case_readout(tmp)
        case_strategy_guard(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} 例通过 / {FAIL} 例失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
