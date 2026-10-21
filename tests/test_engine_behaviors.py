# -*- coding: utf-8 -*-
r"""引擎层**行为**断言（2026-10-21 深度审查「策略层测试有效性」盲区 ②③④）。

为什么单独一个文件：本文件**直喂引擎**（`strategy.exe backtest`，不经 `pipeline`），
判据是撮合 / 会计层的**语义**；管线层的跨层透传与收敛在 `test_layers.py`。

三条盲区（审查报告 §1 末尾「结构性盲区」表，逐条都有"报告说法已被证伪核对"）：

  ② **T+1 可卖不足**：真账户口径下 **46/61 条拒单的唯一原因**（`pipeline.py:508-510`
     记着 2026-10-19 的实测），而全仓测试里 `T+1` 只出现在一句 docstring
     （`test_ashare_xcheck.py:8`）与一个不相干的夹具函数名 ⇒ 现象有、回归无。
  ③ **`defer_max` 行为**：全部命中都是"传参 / 回显 / 构造"（`test_backtest_cli.py:149`、
     `test_manage.py:308`、`test_reports.py:135`），且多数对拍夹具把它置 **0** 来关掉它
     ⇒ 该机制在套件里**只被当开关用，语义从未被验证**。
  ④ **除权除息会计层**：`test_ashare_xcheck.py:16` 明写「区间内无除权时两者等价」（= 刻意规避）；
     `test_verify.py:206-238` 的 xdxr 断言在**后处理 verify 层**（`_xdxr_qty_events`），
     不是引擎会计层 ⇒ 1 送 1 当日「股数 ×2 / 成本 ÷2 / 权益连续」这条**引擎**行为零覆盖。

夹具：4~9 根合成日线 + 手写 decisions / xdxr parquet（不连库、全程秒级）。
每条判据都配**反向变异**（把修复/参数关掉 ⇒ 必定变红），证明它不是自证式期望值。

跑法：`%PY% apps\strategy\tests\test_engine_behaviors.py`
依赖：`strategy.exe`（缺 ⇒ FAIL + 修法，同 *_xcheck 口径；`ADATA_XCHECK_SKIP=1` 才允许降级）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb
import pandas as pd

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

EXE = Path(r"E:\A-data\scripts\md_tools\target\release\strategy.exe")
PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（D2 口径：同 test_ashare_xcheck / test_crypto_xcheck）。"""
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


# ---------------------------------------------------------------- 夹具
#: 引擎要求 bars 至少 8 列（`input.rs:176`）：ts_code,time,open,high,low,close,vol,amount
def _write_bars(tmp: Path, name: str, rows: "list[tuple]") -> str:
    """rows: [(ts_code, 'YYYY-MM-DD', open, high, low, close, vol)] → parquet 路径。"""
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low", "close", "vol"])
    df["time"] = pd.to_datetime(df["time"]).dt.date.astype(str)
    df["amount"] = df["close"] * df["vol"]
    p = tmp / name
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO "
                    f"'{p.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(p)


def _write_dec(tmp: Path, name: str, rows: "list[tuple]", cols=("ts_code", "time", "action")) -> str:
    p = tmp / name
    pd.DataFrame(rows, columns=list(cols)).to_parquet(p, index=False)
    return str(p)


def _engine(bars: str, dec: str, *extra: str) -> dict:
    """跑一次引擎并返回 envelope 的 data（失败 → 打印错误并返回 {}）。"""
    cmd = [str(EXE), "backtest", "--bars", bars, "--decisions", dec, "--json", *extra]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not r.stdout.strip():
        print(f"  [引擎无输出] rc={r.returncode} stderr={r.stderr[:300]}")
        return {}
    out = json.loads(r.stdout)
    if not out.get("ok"):
        print(f"  [引擎报错] {(out.get('error') or {}).get('code')}: "
              f"{(out.get('error') or {}).get('message')}")
        return {}
    return out["data"]


#: 零成本 / 零滑点（判据只关心规则与会计，不掺费用）
_FREE = ("--commission-rate", "0", "--min-commission", "0", "--stamp-tax", "0", "--slippage-bp", "0")


# ---------------------------------------------------------------- ② T+1
def case_t1(tmp: Path) -> None:
    print("\n[1] ② T+1 可卖不足：D 日买 + D 日卖 ⇒ 拒单「T+1」；D 日不成交、D+1 才成交")
    days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    bars = _write_bars(tmp, "t1_bars.parquet",
                       [("600000.SH", d, 10, 10, 10, 10, 1000) for d in days])
    # fill_mode=close ⇒ 决策与成交同一天；同日「卖先于买」（契约 v2）⇒ 卖单先撞上"当日无更早批次"
    dec = _write_dec(tmp, "t1_dec.parquet", [
        ("600000.SH", "2024-01-03", "sell"),     # D 日卖（D 日买之前没有任何批次）
        ("600000.SH", "2024-01-03", "buy"),      # D 日买
        ("600000.SH", "2024-01-04", "sell"),     # D+1 再卖 ⇒ 前一日批次可卖
    ])
    d = _engine(bars, dec, "--fill-mode", "close", "--no-xdxr",
                "--capital", "1000000", "--size-fraction", "0.5", *_FREE)
    if not d:
        ok("引擎跑通（T+1 夹具）", False, "见上方引擎错误")
        return
    rej = d.get("rejects") or []
    tr = d.get("trades") or []
    sells = [t for t in tr if t["side"] == "sell"]
    buys = [t for t in tr if t["side"] == "buy"]
    ok("D 日卖单进 rejects，且原因是 T+1（此前只有 docstring，零回归）",
       len(rej) == 1 and rej[0]["side"] == "sell"
       and rej[0]["decision_time"] == "2024-01-03" and "T+1" in str(rej[0].get("reason")),
       rej)
    ok("D 日**不成交**（拒单不能静默变成交）",
       all(t["date"] != "2024-01-03" for t in sells),
       [t["date"] for t in sells])
    ok("D 日买入照常成交（拒的是卖，不是当天所有决策）",
       len(buys) == 1 and buys[0]["date"] == "2024-01-03", buys)
    ok("D+1 才成交（批次已满一日 ⇒ T+1 语义成立）",
       len(sells) == 1 and sells[0]["date"] == "2024-01-04", sells)
    # 反向变异：把 D 日卖单挪到 D+1（只留 buy@D / sell@D+1）⇒ 不该再有 T+1 拒单
    dec2 = _write_dec(tmp, "t1_dec_ctl.parquet", [
        ("600000.SH", "2024-01-03", "buy"),
        ("600000.SH", "2024-01-04", "sell"),
    ])
    d2 = _engine(bars, dec2, "--fill-mode", "close", "--no-xdxr",
                 "--capital", "1000000", "--size-fraction", "0.5", *_FREE)
    ok("负对照：卖单放在 D+1 ⇒ 0 条 T+1 拒单（判据不是永真）",
       bool(d2) and not (d2.get("rejects") or [])
       and any(t["side"] == "sell" and t["date"] == "2024-01-04"
               for t in (d2.get("trades") or [])),
       (d2 or {}).get("rejects"))


# ---------------------------------------------------------------- ③ defer_max
def case_defer(tmp: Path) -> None:
    print("\n[2] ③ defer_max 行为：连续停牌 > defer_max ⇒ 拒绝；≤ defer_max ⇒ 顺延成交")

    def _bars(name: str, n_susp: int) -> str:
        rows = [("600000.SH", "2024-01-02", 10, 10, 10, 10, 1000)]
        for i in range(n_susp):                      # vol=0 = 停牌（rules::bar_flags）
            rows.append(("600000.SH", f"2024-01-0{3 + i}", 10, 10, 10, 10, 0))
        for j in range(2):                           # 后面留两根可成交的
            rows.append(("600000.SH", f"2024-01-{3 + n_susp + j:02d}", 10, 10, 10, 10, 1000))
        return _write_bars(tmp, name, rows)

    dec = _write_dec(tmp, "dfr_dec.parquet", [("600000.SH", "2024-01-02", "buy")])

    # ① 5 根停牌 + defer_max=3 ⇒ 候选窗 = 决策后 4 个交易日全是停牌 ⇒ 拒绝
    d5 = _engine(_bars("dfr_bars5.parquet", 5), dec, "--fill-mode", "next_open",
                 "--defer-max", "3", "--no-xdxr", "--capital", "1000000",
                 "--size-fraction", "0.5", *_FREE)
    rej5 = (d5 or {}).get("rejects") or []
    ok("5 根停牌 + defer_max=3 ⇒ 该决策落 rejects（此前只有参数回显断言）",
       len(rej5) == 1 and rej5[0]["side"] == "buy"
       and rej5[0]["decision_time"] == "2024-01-02", rej5)
    ok("拒单原因写明「停牌 + 顺延 3 次后放序」（读的人知道是哪种挡单）",
       bool(rej5) and "停牌" in str(rej5[0].get("reason"))
       and "顺延 3 次" in str(rej5[0].get("reason")), rej5)
    ok("被拒 ⇒ 一笔都不成交（不会静默挑一根未来 bar 成交）",
       not ((d5 or {}).get("trades") or []), (d5 or {}).get("trades"))

    # ② 3 根停牌 + defer_max=3 ⇒ 第 4 个交易日成交、defers==3（参数**真的被尊重**）
    d3 = _engine(_bars("dfr_bars3.parquet", 3), dec, "--fill-mode", "next_open",
                 "--defer-max", "3", "--no-xdxr", "--capital", "1000000",
                 "--size-fraction", "0.5", *_FREE)
    tr3 = (d3 or {}).get("trades") or []
    ok("3 根停牌 + defer_max=3 ⇒ 顺延 3 次后成交（defers==3）",
       len(tr3) == 1 and tr3[0]["date"] == "2024-01-06" and tr3[0]["defers"] == 3, tr3)
    ok("对照：这一跑 0 条拒单", not ((d3 or {}).get("rejects") or []),
       (d3 or {}).get("rejects"))

    # ③ 同一个 3 根停牌夹具，把 defer_max 降到 2 ⇒ 必须拒（证明窗口真的随参数收窄，
    #    不是"只要停牌就拒"或"只要后面有 bar 就成交"）
    d2 = _engine(_bars("dfr_bars3b.parquet", 3), dec, "--fill-mode", "next_open",
                 "--defer-max", "2", "--no-xdxr", "--capital", "1000000",
                 "--size-fraction", "0.5", *_FREE)
    rej2 = (d2 or {}).get("rejects") or []
    ok("同夹具 defer_max=2 ⇒ 拒单（顺延窗口随参数收窄，判据不是永真）",
       len(rej2) == 1 and "顺延 2 次" in str(rej2[0].get("reason"))
       and not ((d2 or {}).get("trades") or []), rej2)


# ---------------------------------------------------------------- ④ 除权除息
def case_xdxr(tmp: Path) -> None:
    print("\n[3] ④ 除权除息**引擎会计层**：1 送 1 ⇒ 次日 qty×2 / avg_cost÷2 / equity 连续")
    rows = [
        ("600000.SH", "2024-01-02", 10, 10, 10, 10, 1000),
        ("600000.SH", "2024-01-03", 10, 10, 10, 10, 1000),
        # 除权日：原始价按除权参考价腰斩（1 送 1 ⇒ 10 → 5）；股数不调就会凭空跳空
        ("600000.SH", "2024-01-04", 5, 5, 5, 5, 1000),
        ("600000.SH", "2024-01-05", 5, 5, 5, 5, 1000),
    ]
    bars = _write_bars(tmp, "xdxr_bars.parquet", rows)
    dec = _write_dec(tmp, "xdxr_dec.parquet", [("600000.SH", "2024-01-02", "buy")])
    xp = tmp / "xdxr_events.parquet"
    pd.DataFrame([{
        "ts_code": "600000.SH", "ex_date": "20240104", "category": 1,
        "div_per_share": 0.0, "send_per_share": 1.0,     # 1 送 1
        "pei_per_share": 0.0, "pei_price": 0.0,
    }]).to_parquet(xp, index=False)

    def _run(state_dir: Path, *flags: str) -> dict:
        return _engine(bars, dec, "--fill-mode", "close", "--capital", "100000",
                       "--size-fraction", "0.5", "--emit-state", str(state_dir), *_FREE, *flags)

    d = _run(tmp / "st_xdxr", "--xdxr", str(xp))
    if not d:
        ok("引擎跑通（除权夹具）", False, "见上方引擎错误")
        return
    ca = d.get("corporate_actions") or {}
    ok("公司行为账：事件表读到 1 条、对持仓生效 1 次（events_loaded / applied）",
       ca.get("events_loaded") == 1 and ca.get("corporate_actions_applied") == 1, ca)
    pos = pd.read_parquet(tmp / "st_xdxr" / "positions.parquet")
    pos["time"] = pos["time"].astype(str)
    q_before = pos.loc[pos["time"].str.startswith("2024-01-03"), "qty"].tolist()
    q_after = pos.loc[pos["time"].str.startswith("2024-01-04"), "qty"].tolist()
    c_before = pos.loc[pos["time"].str.startswith("2024-01-03"), "entry_price"].tolist()
    c_after = pos.loc[pos["time"].str.startswith("2024-01-04"), "entry_price"].tolist()
    ok("股数 ×2（1 送 1 后 5000 → 10000）",
       q_before == [5000] and q_after == [10000], (q_before, q_after))
    ok("成本 ÷2（10.0 → 5.0）",
       c_before == [10.0] and c_after == [5.0], (c_before, c_after))
    ok("送转股数记账 == 原持仓（send_shares=5000）", float(ca.get("send_shares") or 0) == 5000.0, ca)
    eq = d.get("equity") or []
    emap = {str(x[0]): float(x[1]) for x in eq}
    ok("equity **连续**：除权日权益 == 前一日（价格腰斩被股数×2 抵消，无凭空跳空）",
       "2024-01-03" in emap and "2024-01-04" in emap
       and abs(emap["2024-01-04"] - emap["2024-01-03"]) < 1e-6,
       {k: emap.get(k) for k in ("2024-01-03", "2024-01-04")})

    # 反向变异（判据能变红的自证）：同一夹具关掉事件表（--no-xdxr）⇒ 权益必须腰斩且股数不变
    d0 = _run(tmp / "st_noxdxr", "--no-xdxr")
    pos0 = pd.read_parquet(tmp / "st_noxdxr" / "positions.parquet")
    pos0["time"] = pos0["time"].astype(str)
    emap0 = {str(x[0]): float(x[1]) for x in (d0.get("equity") or [])}
    ok("反向变异：关掉 --xdxr 后股数**不变**（5000）而权益明显下跌（半仓 ⇒ 100000→75000）"
       "⇒ 上面的连续性判据确实能红",
       pos0.loc[pos0["time"].str.startswith("2024-01-04"), "qty"].tolist() == [5000]
       and emap0.get("2024-01-04", 0) < emap0.get("2024-01-03", 0) * 0.8
       and abs(emap.get("2024-01-04", 0) - emap0.get("2024-01-04", 0)) > 20000,
       {"qty_20240104": pos0.loc[pos0["time"].str.startswith("2024-01-04"), "qty"].tolist(),
        "equity_no_xdxr": {k: emap0.get(k) for k in ("2024-01-03", "2024-01-04")},
        "equity_with_xdxr": {k: emap.get(k) for k in ("2024-01-03", "2024-01-04")}})
    ok("反向变异：关表后 corporate_actions.events_loaded == 0（账也对得上）",
       (d0.get("corporate_actions") or {}).get("events_loaded") == 0,
       (d0 or {}).get("corporate_actions"))


def main() -> int:
    print("引擎层行为断言（审查盲区 ②③④）：T+1 / defer_max / 除权除息会计层")
    if not EXE.exists():
        return _depfail(f"缺 {EXE} —— 三条判据全部无法执行；先 "
                        f"`python scripts\\md_tools\\build.py build --release`")
    with tempfile.TemporaryDirectory(prefix="_adata_engine_beh_") as td:
        tmp = Path(td)
        case_t1(tmp)
        case_defer(tmp)
        case_xdxr(tmp)
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
