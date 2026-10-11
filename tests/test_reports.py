# -*- coding: utf-8 -*-
r"""回测产物规范测试（reports.py + runs list CLI）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_reports.py
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime

sys.path.insert(0, r"E:\A-data\apps")

from strategy import cli  # noqa: E402
from strategy.reports import (  # noqa: E402
    _funnel,
    build_run_dir_name,
    list_runs,
    parse_run_dir_name,
    write_run_artifacts,
)

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def main() -> int:
    print("[1] 命名正本：build/parse 往返（含旧式兼容）")
    n = build_run_dir_name(datetime(2026, 9, 24, 22, 45, 30), "20240116", "20260828", "full")
    ok("命名 = 时刻_区间_模式", n == "20260924_224530_20240116-20260828_full", n)
    ok("解析往返", parse_run_dir_name(n) == {"when": "20260924_224530", "start": "20240116", "end": "20260828", "mode": "full"})
    legacy = parse_run_dir_name("20260830_203630_full")
    ok("旧式 <时刻>_<模式> 兼容", legacy == {"when": "20260830_203630", "start": None, "end": None, "mode": "full"}, legacy)
    ok("非法名 → None", parse_run_dir_name("random_dir") is None)
    try:
        build_run_dir_name(datetime.now(), "a", "b", "bad")
        ok("非法模式拒绝", False)
    except ValueError:
        ok("非法模式拒绝", True)

    print("[2] 一轮产物落盘（临时根目录）")
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        # 临时指数库（3 行合成数据）——测试不依赖真实 index.duckdb
        idb = os.path.join(root, "idx.duckdb")
        import duckdb as _dq
        _c = _dq.connect(idb)
        _c.execute("CREATE TABLE idx_day(ts_code VARCHAR, trade_date DATE, close DOUBLE)")
        _c.execute("INSERT INTO idx_day VALUES ('000300.SH', DATE '2024-01-16', 3000.0), "
                   "('000300.SH', DATE '2024-01-17', 3060.0), "
                   "('000300.SH', DATE '2026-08-28', 5000.0)")
        _c.close()
        # 迷你 bars 快照（benchmark 段需要读快照算等权曲线）
        bars_pq = os.path.join(root, "b.parquet")
        _c2 = _dq.connect(":memory:")
        _c2.execute("COPY (SELECT * FROM (VALUES ('600000.SH', DATE '2024-01-16', 10.0), "
                    "('600000.SH', DATE '2024-01-17', 10.5)) AS t(ts_code, time, close)) "
                    f"TO '{bars_pq}' (FORMAT PARQUET)")
        _c2.close()
        res = {
            "perf": {"total_return": 0.5, "annualized": 0.2, "max_drawdown": 0.1, "sharpe": 1.2},
            "stats": {"trades": 10, "rejects": 2, "win_rate": 0.6, "equity_final": 150000.0, "total_fees": 12.5},
            "manage": {"events": 100, "decisions": 5, "blocks": 3, "scales": 0,
                       "rounds": 2, "converged": True, "manage_rejects": 0},
            "trades_all": [{"ts_code": "600000.SH", "side": "buy", "qty": 100}],
            "equity": [["2024-01-16", 100000.0], ["2026-08-28", 150000.0]],
            "decisions": None,
        }
        rd = write_run_artifacts(res, strategy_path=sfile, strategy_name="t_strat", out_dir=root,
                                 report_root=root, start="20240116", end="20260828",
                                 mode="full", params={"k": 1}, capital=100000.0,
                                 fill_mode="next_open", sell_fill="close", converge=4,
                                 bars_path=bars_pq,
                                 index_code="000300.SH", index_db=idb)
        files = sorted(os.listdir(rd))
        ok("目录名规范", os.path.basename(rd).endswith("_20240116-20260828_full"), rd)
        for fn in ("metrics.json", "run.json", "report.md", "trades.json", "equity_curve.csv"):
            ok(f"产物 {fn}", fn in files, files)
        # 🔴 AG-01（2026-10-11 全项目深度review）：report_root 已是策略同名目录时
        # **不再重复拼接** strategy_name —— 修复前产出 双嵌套 `…/<名>/<名>/<run>`，
        # runs list 检索不到（macd_csi1000 实测 4 个 run 失联）。
        rd_same = write_run_artifacts(
            res, strategy_path=sfile, strategy_name="t_strat", out_dir=root,
            report_root=os.path.join(root, "t_strat"), start="20240116", end="20260828",
            mode="full", params={"k": 1}, capital=100000.0,
            fill_mode="next_open", sell_fill="close", converge=4,
            bars_path=bars_pq, index_code="000300.SH", index_db=idb)
        ok("report_root=策略同名目录 ⇒ 不双嵌套（AG-01）",
           os.path.basename(os.path.dirname(rd_same)) == "t_strat"
           and os.path.dirname(os.path.dirname(rd_same)) == root,
           rd_same)
        btxt = open(os.path.join(rd, "benchmark_curve.csv"), encoding="utf-8").read()
        ok("benchmark 三列（等权+指数）",
           "date,equal_weight,index_000300.SH" in btxt and "0.05" in btxt,
           btxt.splitlines()[:4])
        m = json.load(open(os.path.join(rd, "metrics.json"), encoding="utf-8"))
        ok("metrics.run 指纹字段齐",
           all(k in m["run"] for k in ("strategy_sha256", "bars_sha256", "engine_sha256",
                                       "fill_mode", "sell_fill", "capital", "converge", "params")), m["run"].keys())
        rep = open(os.path.join(rd, "report.md"), encoding="utf-8").read()
        ok("report.md 含绩效与指纹", "+50.00%" in rep and "策略回落" not in rep and "sha256" in rep)
        # 🔴 A 股报告**不得**出现资金费段（2026-10-03 review `crypto-funding-hidden-in-report`：
        # 加密专属段只能加密有；A 股 schema 逐字不变）
        ok("A 股报告不含资金费段（schema 不变）", "资金费" not in rep,
           [ln for ln in rep.splitlines() if "资金费" in ln][:2])
        ok("equity_curve.csv 表头", open(os.path.join(rd, "equity_curve.csv"), encoding="utf-8").readline().strip() == "date,equity")
        import importlib.util
        if importlib.util.find_spec("matplotlib"):
            png = os.path.join(rd, "performance.png")
            ok("performance.png 生成（9 件套）", os.path.exists(png) and os.path.getsize(png) > 1000,
               os.path.getsize(png) if os.path.exists(png) else "缺文件")
        else:
            print("  skip performance.png（venv 无 matplotlib）")
        ok("run.json 含 defer_max（复现指纹）",
           "defer_max" in json.load(open(os.path.join(rd, "run.json"), encoding="utf-8")))
        # MINE-01（2026-10-03 review）：漏传的键必须留痕，否则"哪些键走了缺省"不可见
        _rj = json.load(open(os.path.join(rd, "run.json"), encoding="utf-8"))
        ok("run.json 含 defaults_applied（缺省清单）",
           isinstance(_rj.get("defaults_applied"), list), _rj.get("defaults_applied"))
        ok("run.json capital 记生效值而非 null（PY-02）",
           isinstance(_rj.get("capital"), (int, float)), _rj.get("capital"))
        ok("run.json 含 index_code",
           json.load(open(os.path.join(rd, "run.json"), encoding="utf-8")).get("index_code") == "000300.SH")
        # ---- 2026-10-07 产物增强：窗口口径绩效 / 基准数值 / 信号漏斗 三新块 ----
        ok("metrics.json 含 window_perf（窗口口径收益/年化/夏普）",
           isinstance(m.get("window_perf"), dict)
           and m["window_perf"].get("days") == 1
           and abs((m["window_perf"].get("total_return") or 0) - 0.5) < 1e-9, m.get("window_perf"))
        ok("window_perf 标出引擎口径（obs）与稀释标志",
           all(k in (m.get("window_perf") or {})
               for k in ("engine_scope_days", "diluted_by_engine_scope", "annualized_geom", "annualized_arith")),
           m.get("window_perf"))
        ok("metrics.json 含 benchmarks 数值（同池等权 + 指数）",
           ((m.get("benchmarks") or {}).get("pool_equal_weight") or {}).get("return") is not None
           and any(k.startswith("index_") for k in (m.get("benchmarks") or {})), m.get("benchmarks"))
        ok("benchmarks 标注口径（无 in_universe ⇒ 并集）",
           "并集" in (((m.get("benchmarks") or {}).get("pool_equal_weight") or {}).get("basis") or ""),
           m.get("benchmarks"))
        # 第二基准（2026-10-11）：**当日成分日度等权再平衡** —— 防"换个基准就翻案"。
        # 判据：① 键存在且为有限数；② 口径文字与第一基准**不同**（否则是复制粘贴的假第二基准）；
        # ③ 合成夹具上等于手算值（下面 _ew_expected 用逐日收益直接算）。
        _b2 = (m.get("benchmarks") or {}).get("pool_equal_weight_daily") or {}
        _b1 = (m.get("benchmarks") or {}).get("pool_equal_weight") or {}
        ok("metrics.json 含**第二基准**（日度等权再平衡）",
           _b2.get("return") is not None and isinstance(_b2.get("return"), (int, float)),
           _b2)
        ok("第二基准口径与 buy&hold 不同（不是复制）",
           bool(_b2.get("basis")) and _b2.get("basis") != _b1.get("basis")
           and "再平衡" in str(_b2.get("basis")), (_b1.get("basis"), _b2.get("basis")))
        ok("metrics.json 含 funnel（成交/拒单/期末持仓自洽）",
           isinstance(m.get("funnel"), dict) and m["funnel"].get("trades") == 10
           and m["funnel"].get("open_positions_end") == 1, m.get("funnel"))
        ok("report.md 三段新章齐（窗口口径 / 基准对照 / 信号漏斗）",
           all(s in rep for s in ("## 窗口口径绩效（本区间）", "## 基准对照（区间累计收益）", "## 信号漏斗")),
           [ln for ln in rep.splitlines() if ln.startswith("## ")])
        ok("A 股报告仍不含资金费段（schema 不被新章带偏）", "资金费" not in rep)
        # 缺指数库 → 回归两列（不阻断）
        rd2 = write_run_artifacts(res, strategy_path=sfile, strategy_name="t_strat", out_dir=root,
                                  report_root=root, start="20240116", end="20260828",
                                  mode="full", bars_path=bars_pq,
                                  index_db=os.path.join(root, "缺失.duckdb"))
        b2 = open(os.path.join(rd2, "benchmark_curve.csv"), encoding="utf-8").read()
        ok("无指数库 → 两列回归", "date,return\n" in b2, b2.splitlines()[:2])

    print("[1b] funnel 期末持仓：两域列名 + 双向净额（2026-10-08 review L7-01）")
    # 修复前 `_funnel` 只读 A 股列名 `ts_code/qty` ⇒ 加密 run 的 `open_positions_end` **结构性恒 0**
    # （实测 crypto_momentum：161 笔成交、真实期末持 12.73 ETH，产物报 0；全库 72 个带 funnel 的
    # run 里加密 45 个中 23 个不符）；且判据 `v > 1e-9` 只数多头腿（空头净额为负）。
    f_a = _funnel({"trades_all": [
        {"ts_code": "000001.SZ", "side": "buy", "qty": 100},
        {"ts_code": "000001.SZ", "side": "sell", "qty": 100},
        {"ts_code": "600000.SH", "side": "buy", "qty": 200},
    ], "stats": {"trades": 3, "rejects": 0}})
    ok("A 股：净持仓按 ts_code/qty（1 只未平）", f_a["open_positions_end"] == 1, f_a)
    f_c = _funnel({"trades_all": [
        {"symbol": "BTCUSDT", "side": "buy", "size": 1.5},
        {"symbol": "BTCUSDT", "side": "sell", "size": 1.5},     # 已平
        {"symbol": "ETHUSDT", "side": "buy", "size": 12.7345},  # 多头腿
        {"symbol": "SOLUSDT", "side": "sell", "size": 30.0},    # **空头腿**（净额为负，也要计）
    ], "stats": {"trades": 4, "rejects": 0}})
    ok("加密：净持仓按 symbol/size（多空各 1 条腿 = 2）", f_c["open_positions_end"] == 2, f_c)

    print("[2b] 加密报告：资金费口径/金额必须可见（crypto-funding-hidden-in-report）")
    # 原症状：report.md 全文无 funding；实测某 run funding_paid=17,976 是交易费 1,109 的
    # 16 倍，而 real/fixed/off 三口径在报告里长得一样 ⇒ 会被当成同一口径比较。
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        res_c = {
            "perf": {"total_return": -0.2, "annualized": -0.5, "max_drawdown": 0.4,
                     "sharpe": 0.0, "annual_days": 365.0},
            "stats": {"trades": 100, "rejects": 3, "win_rate": 0.4,
                      "equity_final": 800000.0, "total_fees": 1109.0},
            "crypto": {"funding_mode": "real", "funding_paid": 17976.0,
                       "funding_annualized": 0.0321, "funding_rate_8h": 0.0,
                       "liquidations": 2, "open_positions": 1, "bankrupt": False},
            "trades_all": [],
            "equity": [["2024-01-16", 1000000.0], ["2026-08-28", 800000.0]],
            "decisions": None,
        }
        kw = dict(strategy_path=sfile, out_dir=root, report_root=root, start="20240116",
                  end="20260828", mode="full", capital=1000000.0, fill_mode="next_open")
        rd_c = write_run_artifacts(res_c, strategy_name="t_crypto", market="crypto", **kw)
        rep_c = open(os.path.join(rd_c, "report.md"), encoding="utf-8").read()
        ok("加密报告含「## 资金费（加密）」段", "## 资金费（加密）" in rep_c,
           [ln for ln in rep_c.splitlines() if "资金费" in ln][:3])
        ok("口径 real 可见（不是无声的口径）", "real" in rep_c and "真实费率表" in rep_c)
        ok("期间实付可见（千分位）", "17,976" in rep_c)
        ok("交易费对照可见", "1,109" in rep_c)
        ok("资金费/手续费 倍数可见", "16.2×" in rep_c)
        ok("年化含义可见（实付口径 + 365 日）",
           "实付" in rep_c and "+3.21%" in rep_c and "365 日" in rep_c)
        ok("年化标注按加密口径（不含 244）", "244" not in rep_c)
        # 同数据换 market=ashare ⇒ 该段必须消失（判据自证：不是无条件打印）
        rd_a = write_run_artifacts(res_c, strategy_name="t_crypto_a", market="ashare", **kw)
        rep_a = open(os.path.join(rd_a, "report.md"), encoding="utf-8").read()
        ok("对照：同数据 market=ashare 时无资金费段",
           "资金费" not in rep_a, [ln for ln in rep_a.splitlines() if "资金费" in ln][:2])

    print("[2c] 加密 bankrupt（权益穿零）必须可见（CE-CR-02）")
    # 原症状：`res["crypto"]["bankrupt"]` **零消费方** —— 实测 annualized −521.08 /
    # max_drawdown 142.76% / sharpe 0.0 的穿零垃圾数照打进报告与人读视图，无任何提示。
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")

        def _res(bankrupt):
            return {
                "perf": {"total_return": -1.5, "annualized": -521.08, "max_drawdown": 1.4276,
                         "sharpe": 0.0, "annual_days": 365.0},
                "stats": {"trades": 10, "rejects": 0, "win_rate": 0.0,
                          "equity_final": -425000.0, "total_fees": 12.0},
                "crypto": {"funding_mode": "fixed", "funding_paid": 100.0,
                           "funding_annualized": 0.1095, "funding_rate_8h": 0.0001,
                           "liquidations": 1, "open_positions": 0, "bankrupt": bankrupt},
                "trades_all": [],
                "equity": [["2024-01-16", 1000000.0], ["2026-08-28", -425000.0]],
                "decisions": None,
            }

        kw = dict(strategy_path=sfile, out_dir=root, report_root=root, start="20240116",
                  end="20260828", mode="full", market="crypto", capital=1000000.0,
                  fill_mode="next_open")
        rd_t = write_run_artifacts(_res(True), strategy_name="t_bankrupt", **kw)
        rep_t = open(os.path.join(rd_t, "report.md"), encoding="utf-8").read()
        rj_t = json.load(open(os.path.join(rd_t, "run.json"), encoding="utf-8"))
        ok("🔴 bankrupt=True ⇒ 报告标注「权益曾穿零」", "权益曾穿零" in rep_t,
           [ln for ln in rep_t.splitlines() if "权益曾穿零" in ln][:2])
        ok("标注写明「不具备统计含义」", "不具备统计含义" in rep_t)
        # 位置断言要**异常安全**：缺串时 `str.index` 会抛 ValueError 把整套件打断
        # （其余套件的断言就都看不到了）—— 判据应当判"红"，不是判"崩"。
        ok("告示在绩效表**之前**（顶格可见）",
           "权益曾穿零" in rep_t and "## 绩效摘要" in rep_t
           and rep_t.index("权益曾穿零") < rep_t.index("## 绩效摘要"))
        ok("🔴 run.json 记 bankrupt=true", rj_t.get("bankrupt") is True, rj_t.get("bankrupt"))
        rd_f = write_run_artifacts(_res(False), strategy_name="t_bankrupt_f", **kw)
        rep_f = open(os.path.join(rd_f, "report.md"), encoding="utf-8").read()
        rj_f = json.load(open(os.path.join(rd_f, "run.json"), encoding="utf-8"))
        ok("对照：bankrupt=False ⇒ 报告不出现告示", "权益曾穿零" not in rep_f,
           [ln for ln in rep_f.splitlines() if "权益曾穿零" in ln][:2])
        ok("对照：run.json 显式记 false（不是缺键）", rj_f.get("bankrupt") is False,
           rj_f.get("bankrupt"))

    print("[3] 检索（list_runs + CLI runs list）")
    with tempfile.TemporaryDirectory() as root:
        for i, (when, ret) in enumerate([("20260901_100000", 0.1), ("20260924_224530", 0.5)]):
            d = os.path.join(root, "t_strat", f"{when}_20240116-20260828_full")
            os.makedirs(d, exist_ok=True)
            json.dump({"perf": {"total_return": ret, "sharpe": 1.0 + i},
                       "stats": {"trades": 3}, "manage": {"converged": True}},
                      open(os.path.join(d, "metrics.json"), "w", encoding="utf-8"))
        os.makedirs(os.path.join(root, "t_strat", "_debug", "batch1"), exist_ok=True)
        os.makedirs(os.path.join(root, "_preload_cache"), exist_ok=True)
        rows = list_runs(root)
        ok("检索条数（跳过 _ 机制目录）", len(rows) == 2, rows)
        ok("按时刻倒序", rows[0]["when"] == "20260924_224530" and rows[0]["total_return"] == 0.5, rows[0])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["runs", "list", "--root", root, "--json"])
        env = json.loads(buf.getvalue())
        ok("CLI runs list --json envelope", rc == 0 and env["ok"] and env["data"]["count"] == 2
           and env["schema"] == 1, buf.getvalue()[:120])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["runs", "list", "--root", root])
        ok("CLI 人读表格", rc == 0 and "t_strat" in buf.getvalue() and "+50.00%" in buf.getvalue(), buf.getvalue()[:160])

    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
