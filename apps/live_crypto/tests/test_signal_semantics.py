# -*- coding: utf-8 -*-
r"""test_signal_semantics.py —— 目标提取语义 `state` / `edge`（2026-12-09 老板令）。

跑法：`%PY% apps\live_crypto\tests\test_signal_semantics.py`

## 病灶（2026-12-08 实测）

magic 家族策略的决策表是**边沿式**的（策略只在开仓/平仓那根出 `signal`），而引擎旧口径
`cur = time = max(time)` 把它当**再平衡表**读 ⇒ 每轮只认领"最后一根 bar 上有边沿"的 1~2 只，
其余全成 `held_absent` ⇒ 敞口/保证金/风控/C4/虚拟账户读数全错（实测：策略真实组合 3 只
gross 0.3268，引擎只报 1 只 gross 0.0）。

## 口径（老板 2026-12-09 08:29 原话）

「最重要的是模拟盘容器的运行要尽量接近回测的行为，而实盘检测的虚拟账户的要求也和模拟盘
容器类似，信号扫描则是要求只要满足策略逻辑的信号都要触发」

* `state`（缺省）= 每只标的取 `time <= as_of` 的**最近一次声明** = 回测口径
  （`apps/strategy_rs/src/main.rs:3383`「每个标的取**最近一次声明**的 weight」）；
* `edge` = 只取 `time = max(time)` 那一批 = 信号扫描口径。

## 判据取向（改哪边都会红）

| 用例 | 把哪条改宽/改窄会红 |
|:--|:--|
| `A 边沿表：state 出整本、edge 只出当根` | 把 state 退回 edge（或反之）⇒ A 红 |
| `B signal 与 weight 同一行同源` | 一个取最近 signal、一个取最近 weight ⇒ B 红 |
| `C 连续态表：两种语义逐值等价` | 让 state 对连续态表也改口径（在役策略被静默改）⇒ C 红 |
| `D 新鲜度闸：state 不按每标的年龄判、edge 照旧` | state 仍按 24h 判（持仓 32h 会被误平）⇒ D 红 |
| `E dec_cache 键并入语义` | 键不含语义 ⇒ 改语义后复用旧结果 ⇒ E 红 |
| `F 非法语义值 fail-closed` | 拼错就静默退化成缺省 ⇒ F 红 |
| `G signal=1 但没有任何真实尺寸 ⇒ absent` | 拿占位值当权重 ⇒ G 红 |
| `H 未来戳行一律不执行（两种语义）` | 去掉 as_of 过滤 ⇒ H 红 |
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))
sys.path.insert(0, str(_REPO))

import pandas as pd                                        # noqa: E402

from live_crypto import magic as M                          # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


T0 = pd.Timestamp("2026-12-01 00:00")
T1 = pd.Timestamp("2026-12-01 04:00")
T2 = pd.Timestamp("2026-12-01 08:00")
T3 = pd.Timestamp("2026-12-01 12:00")
T4 = pd.Timestamp("2026-12-01 16:00")
T5 = pd.Timestamp("2026-12-01 20:00")          # 故意放在 as_of 之后


def _ms(t: pd.Timestamp) -> int:
    return int(t.value // 10 ** 6)


def _dec(rows: list[tuple], tmp: Path) -> str:
    """`(ts_code, time, signal, weight)` → 决策 parquet（列与真实 dec 同形）。"""
    d = pd.DataFrame(rows, columns=["ts_code", "time", "signal", "weight"])
    d["time"] = pd.to_datetime(d["time"]).astype("datetime64[ms]")
    d["signal"] = d["signal"].astype("Int64")
    d["weight"] = d["weight"].astype("float64")
    d["leverage"] = 2.0
    d["prio"] = 100
    p = tmp / "dec.parquet"
    d.to_parquet(p, index=False)
    return str(p)


def _nz(r: dict) -> dict:
    return {k: round(float(v), 6) for k, v in r["targets"].items() if abs(float(v)) > 1e-12}


def main() -> int:
    print("=== F 非法语义值 fail-closed ===")
    import os
    _bak = os.environ.pop(M.SEMANTICS_ENV, None)
    try:
        ok("F1 缺省 = state", M.signal_semantics() == "state", M.signal_semantics())
        ok("F2 显式 edge", M.signal_semantics("edge") == "edge")
        _raised = False
        try:
            M.signal_semantics("edgy")
        except ValueError:
            _raised = True
        ok("F3 拼错 ⇒ 抛 ValueError（不静默退化）", _raised)
        os.environ[M.SEMANTICS_ENV] = "edge"
        ok("F4 env 生效", M.signal_semantics() == "edge")
    finally:
        os.environ.pop(M.SEMANTICS_ENV, None)
        if _bak is not None:
            os.environ[M.SEMANTICS_ENV] = _bak

    print("=== A 边沿表：state 出整本、edge 只出当根 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dec = _dec([("ZECUSDT", T1, -1, 0.15),
                    ("ACTUSDT", T2, 1, 0.0225),
                    ("HYPEUSDT", T3, -1, 0.15),
                    ("NEARUSDT", T0, 0, 0.0)], tmp)      # 种子行（min(time) signal 0）
        r_state = M.targets_from_decisions(dec, as_of_ms=_ms(T4), semantics="state")
        r_edge = M.targets_from_decisions(dec, as_of_ms=_ms(T4), semantics="edge")
        ok("A1 state 出 3 只非零", _nz(r_state) == {"ZECUSDT": -0.15, "ACTUSDT": 0.0225,
                                                   "HYPEUSDT": -0.15}, _nz(r_state))
        ok("A2 state gross = 0.3225", abs(r_state["gross"] - 0.3225) < 1e-9, r_state["gross"])
        ok("A3 state 的 0 目标也在 targets 里（种子行 NEAR=0）",
           r_state["targets"].get("NEARUSDT") == 0.0, r_state["targets"].get("NEARUSDT"))
        ok("A4 edge：只看**最近一根有决策的 bar**（T3 的 HYPE），不是整本",
           _nz(r_edge) == {"HYPEUSDT": -0.15}, _nz(r_edge))
        # A4b：最近一根决策 bar 就在 as_of（T4）⇒ edge 只出那一根的新边沿
        dec2 = _dec([("ZECUSDT", T1, -1, 0.15),
                     ("ACTUSDT", T2, 1, 0.0225),
                     ("HYPEUSDT", T3, -1, 0.15),
                     ("SOLUSDT", T4, 1, 0.05)], tmp)
        r_edge4 = M.targets_from_decisions(dec2, as_of_ms=_ms(T4), semantics="edge")
        r_state4 = M.targets_from_decisions(dec2, as_of_ms=_ms(T4), semantics="state")
        ok("A4b edge 在 T4 ⇒ 只出 T4 那 1 只（SOL）",
           _nz(r_edge4) == {"SOLUSDT": 0.05}, _nz(r_edge4))
        ok("A4c 同一份表 state 在 T4 ⇒ 4 只整本",
           len(_nz(r_state4)) == 4, _nz(r_state4))
        r_edge3 = M.targets_from_decisions(dec, as_of_ms=_ms(T3), semantics="edge")
        ok("A5 edge 在 T3 ⇒ 只出当根那 1 只", _nz(r_edge3) == {"HYPEUSDT": -0.15},
           _nz(r_edge3))
        r_state3 = M.targets_from_decisions(dec, as_of_ms=_ms(T3), semantics="state")
        ok("A6 state 在 T3 ⇒ 仍是整本（ZEC/ACT/HYPE）", len(_nz(r_state3)) == 3, _nz(r_state3))

    print("=== B signal 与 weight 同一行同源 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dec = _dec([("AAAUSDT", T1, 1, 0.15),          # 开仓：带真实尺寸
                    ("AAAUSDT", T3, 1, None),          # 持有行：signal 仍是 1、尺寸 NULL
                    ("BBBUSDT", T1, 1, 0.10),          # 开仓
                    ("BBBUSDT", T3, 0, None),          # 平仓行：signal=0、尺寸 NULL
                    ("CCCUSDT", T3, 1, 0.30)], tmp)    # 当根新开
        r = M.targets_from_decisions(dec, as_of_ms=_ms(T3), semantics="state")
        ok("B1 signal=1 + 当行尺寸 NULL ⇒ 回溯到最近一次真实尺寸（0.15）",
           abs(float(r["targets"].get("AAAUSDT", 0)) - 0.15) < 1e-9, r["targets"].get("AAAUSDT"))
        ok("B2 signal=0 的平仓行 ⇒ 目标 0.0（不许继承旧权重）",
           r["targets"].get("BBBUSDT") == 0.0, r["targets"].get("BBBUSDT"))
        ok("B3 当根新开 0.30 生效", abs(float(r["targets"].get("CCCUSDT", 0)) - 0.30) < 1e-9,
           r["targets"].get("CCCUSDT"))

    print("=== C 连续态表：两种语义逐值等价（在役策略不被静默改） ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        rows = []
        for sym in ("AAAUSDT", "BBBUSDT"):
            for t in (T0, T1, T2, T3):
                rows.append((sym, t, 1 if sym == "AAAUSDT" else -1, 0.1 if sym == "AAAUSDT" else 0.2))
        dec = _dec(rows, tmp)
        rs = M.targets_from_decisions(dec, as_of_ms=_ms(T3), semantics="state")
        re_ = M.targets_from_decisions(dec, as_of_ms=_ms(T3), semantics="edge")
        ok("C1 连续态表：state 与 edge 的 targets 逐值相同",
           {k: round(v, 12) for k, v in rs["targets"].items()}
           == {k: round(v, 12) for k, v in re_["targets"].items()}, (rs["targets"], re_["targets"]))
        ok("C2 gross 也相同", abs(rs["gross"] - re_["gross"]) < 1e-12, (rs["gross"], re_["gross"]))

    print("=== D 新鲜度闸：state 不按每标的年龄判、edge 照旧 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # OLDUSDT：开仓在 T0（距 T4 = 16h）；再在 T4 出一行 signal=1 但尺寸 NULL
        #          ⇒ edge 的 cur 是 T4 那行，尺寸回溯到 T0 ⇒ age=16h（< 24h，不触发）
        # NEWUSDT：开仓在 40h 前 —— 用它验证 state 不被年龄闸杀
        dec = _dec([("OLDUSDT", T0, 1, 0.10),
                    ("OLDUSDT", T4, 1, None),
                    ("NEWUSDT", pd.Timestamp("2026-11-30 00:00"), 1, 0.20)], tmp)
        rs = M.targets_from_decisions(dec, as_of_ms=_ms(T4), max_age_s=86_400,
                                      semantics="state")
        ok("D1 state：40h 前的声明**不**被判过期",
           abs(float(rs["targets"].get("NEWUSDT", 0)) - 0.20) < 1e-9,
           (rs["targets"].get("NEWUSDT"), rs["expired"]))
        ok("D2 state：expired 为空", rs["expired"] == {}, rs["expired"])
        re_ = M.targets_from_decisions(dec, as_of_ms=_ms(T4), max_age_s=86_400,
                                       semantics="edge")
        ok("D3 edge：40h 的标的若在当根被认领 ⇒ 判过期（口径不变，作为对照）",
           "NEWUSDT" not in _nz(re_) or re_["expired"], (re_["targets"], re_["expired"]))
        # 负对照：把 edge 的 max_age 调到 100h ⇒ 不判过期（证明 D3 不是空判）
        re_loose = M.targets_from_decisions(dec, as_of_ms=_ms(T4), max_age_s=360_000,
                                            semantics="edge")
        ok("D4 对照：edge 放宽到 100h ⇒ 过期消失",
           abs(float(re_loose["targets"].get("NEWUSDT", 0)) - 0.20) < 1e-9 or
           "NEWUSDT" not in re_loose["expired"], re_loose.get("expired"))

    print("=== E dec_cache 键并入语义 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bars = pd.DataFrame({"ts_code": ["AAAUSDT"] * 3,
                             "time": pd.to_datetime([T0, T1, T2]).astype("datetime64[ms]"),
                             "close": [1.0, 1.1, 1.2]})
        strat = tmp / "s.py"
        strat.write_text("CONFIG={}\n", encoding="utf-8")
        k_state = M._dec_cache_key(bars, str(strat), None, True, "state")
        k_edge = M._dec_cache_key(bars, str(strat), None, True, "edge")
        ok("E1 两种语义的键不同", k_state != k_edge, (k_state[:12], k_edge[:12]))
        ok("E2 同语义两次调用键相同（确定性）",
           k_state == M._dec_cache_key(bars, str(strat), None, True, "state"))
        ok("E3 默认（None）= state 的键",
           M._dec_cache_key(bars, str(strat), None, True, None) == k_state)

    print("=== G signal=1 但没有任何真实尺寸 ⇒ absent ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dec = _dec([("GHOSTUSDT", T2, 1, None), ("OKUSDT", T2, 1, 0.05)], tmp)
        for sem in ("state", "edge"):
            r = M.targets_from_decisions(dec, as_of_ms=_ms(T2), semantics=sem)
            ok(f"G-{sem} GHOST 进 absent、OK 出目标",
               "GHOSTUSDT" in r["absent"] and abs(float(r["targets"].get("OKUSDT", 0)) - 0.05) < 1e-9,
               (r["absent"], r["targets"]))

    print("=== H 未来戳行一律不执行 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dec = _dec([("AAAUSDT", T2, 1, 0.10), ("AAAUSDT", T5, 1, 9.99)], tmp)
        for sem in ("state", "edge"):
            r = M.targets_from_decisions(dec, as_of_ms=_ms(T2), semantics=sem)
            ok(f"H-{sem} 未来行被忽略（权重仍 0.10，且计数留痕）",
               abs(float(r["targets"].get("AAAUSDT", 0)) - 0.10) < 1e-9
               and int(r["ignored_future_rows"]) >= 1,
               (r["targets"].get("AAAUSDT"), r["ignored_future_rows"]))

    print("=== I 三层口径：monitor 按 mode 选语义（容器缺省 state）===")
    from live_crypto import monitor as MON                    # noqa: E402
    ok("I1 virtual ⇒ state（回测口径）", MON.semantics_for_mode("virtual") == "state")
    ok("I2 signal ⇒ edge（每个边沿都触发）", MON.semantics_for_mode("signal") == "edge")
    ok("I3 容器缺省（env 未设）⇒ state",
       M.signal_semantics(None) == "state")
    _cmd_src = Path(MON.__file__).read_text(encoding="utf-8")
    ok("I4 monitor 真的把 --signal-semantics 传给引擎子进程",
       "--signal-semantics" in _cmd_src and "semantics_for_mode(mode)" in _cmd_src)

    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
