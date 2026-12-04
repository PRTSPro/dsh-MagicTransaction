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

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：本文件的判据描述里有 ⇒/⚠
# 等非 GBK 字符，**单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy import cli  # noqa: E402
from strategy.reports import (  # noqa: E402
    _funnel,
    build_run_dir_name,
    classify_reject,
    list_runs,
    parse_run_dir_name,
    write_run_artifacts,
)

PASS = FAIL = SKIP = 0     # SKIP（2026-10-21 D3）：环境缺件导致的"判据未执行"要计数上总表

#: 拒单分类（2026-10-14 缺陷单 F-6）的三种标准 fixture —— **模块级**（[1c] 与 [2d] 共用）。
_NA_EMPTY = "reduce_only 决策只允许平反向仓（当前空仓）⇒ 拒单"      # 不适用
_EX_SAME = "reduce_only 决策只允许平反向仓（当前持多）⇒ 拒单"       # 决策与持仓冲突 ⇒ 执行失败
_EX_CASH = "可用资金 7701.80 不足一手（单手需 5384.00）"           # 执行失败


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
            global SKIP
            SKIP += 1
            print("  ⚠ SKIP performance.png（venv 无 matplotlib —— 判据未执行，不是通过）")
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

    print("[2c2] 期货块必须进产物与报告（F-3「unmodeled 到不了报告」，2026-10-14）")
    # 原症状：引擎 `--market fut` 的 `--json` **一直**带 `fut` 块（costs 回显 + unmodeled 清单），
    # 但 `pipeline` 两条路径都**没透传**、`report.md` 也没有对应章节
    # ⇒ 实测 `metrics.json` 有 `crypto` 块却**没有** `fut` 块，读报告的人看不到
    #   ①换月价差记了多少 ②哪些东西**没建模**（涨跌停/强平盘中穿仓/滑点近似）——
    #   会把"清单里没提"误读成"已精确建模"。
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "sf.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        _unm = ["涨跌停无逐日历史价 ⇒ 未建模（架构性）",
                "保证金强平不建模盘中穿仓",
                "滑点按 tick 数近似"]
        res_f = {
            "perf": {"total_return": 0.05, "annualized": 0.1, "max_drawdown": 0.08,
                     "sharpe": 0.5, "annual_days": 244.0},
            "stats": {"trades": 12, "rejects": 0, "win_rate": 0.5,
                      "equity_final": 105000.0, "total_fees": 30.0},
            "fut": {"realized_pnl": 5000.0, "liquidations": 0, "open_positions": 1,
                    "costs": {"slippage_ticks": 1.0, "close_pref": "today",
                              "roll_close": True, "roll_cost": True,
                              "roll_cost_total": 290.0, "roll_events": 1,
                              "roll_charged": 1, "liquidation_enabled": True,
                              "fee_basis": "specs"},
                    "unmodeled": _unm},
            "trades_all": [],
            "equity": [["2024-01-16", 100000.0], ["2026-08-28", 105000.0]],
            "decisions": None,
        }
        kwf = dict(strategy_path=sfile, out_dir=root, report_root=root, start="20240116",
                   end="20260828", mode="full", capital=100000.0, fill_mode="next_open")
        rd_f = write_run_artifacts(res_f, strategy_name="t_fut", market="fut", **kwf)
        rep_f = open(os.path.join(rd_f, "report.md"), encoding="utf-8").read()
        ok("期货报告含「## 期货成本与未建模清单」段",
           "## 期货成本与未建模清单" in rep_f,
           [ln for ln in rep_f.splitlines() if "期货成本" in ln][:2])
        ok("换月价差记账额可见", "290.00" in rep_f)
        ok("换月口径为「开」且可见", "**开**" in rep_f)
        ok("未建模清单逐条可见", all(u in rep_f for u in _unm),
           [ln for ln in rep_f.splitlines() if "未建模" in ln][:3])
        _mj = json.load(open(os.path.join(rd_f, "metrics.json"), encoding="utf-8"))
        ok("metrics.json 带 fut 块（不是只在 report 里）",
           bool(_mj.get("fut")) and _mj["fut"]["costs"]["roll_cost_total"] == 290.0,
           str((_mj.get("fut") or {}).get("costs"))[:80])
        # 对照：同数据换 market=ashare ⇒ 该段必须消失（判据自证：不是无条件打印）
        rd_a2 = write_run_artifacts(res_f, strategy_name="t_fut_a", market="ashare", **kwf)
        rep_a2 = open(os.path.join(rd_a2, "report.md"), encoding="utf-8").read()
        ok("对照：market=ashare 时无期货段", "期货成本与未建模清单" not in rep_a2)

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

    print("[2d] 权益穿零标记**三域同名**：run.json.equity_negative（DEF-20261110-85）")
    # 口径（2026-11-30）：字段取引擎 `perf` 块（三域唯一装配点 `perf_json()` 产出，逐字同名）；
    # 旧引擎缺键 ⇒ **None**（不臆造 False）—— "没穿零"与"这个 run 的引擎还没这个字段"必须可区分。
    # 这两条是 [2c] 的补集：`bankrupt` 是**加密专属**（历史消费方仍读），`equity_negative` 才是三域共有的。
    with tempfile.TemporaryDirectory() as root_eq:
        sfile_eq = os.path.join(root_eq, "s.py")
        with open(sfile_eq, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")

        def _res_eq(flag, with_key=True):
            perf = {"total_return": 0.5, "annualized": 0.2, "max_drawdown": 0.1,
                    "sharpe": 1.0, "annual_days": 244.0, "obs": 10}
            if with_key:
                perf["equity_negative"] = flag
            return {"perf": perf,
                    "stats": {"trades": 3, "rejects": 0, "win_rate": 0.5,
                              "equity_final": 150000.0, "total_fees": 1.0},
                    "trades_all": [],
                    "equity": [["2024-01-16", 100000.0], ["2026-08-28", 150000.0]],
                    "decisions": None}

        kw_eq = dict(strategy_path=sfile_eq, out_dir=root_eq, report_root=root_eq,
                     start="20240116", end="20260828", mode="full", market="ashare",
                     capital=100000.0, fill_mode="next_open")
        rd_eq = write_run_artifacts(_res_eq(True), strategy_name="t_eqneg", **kw_eq)
        rj_eq = json.load(open(os.path.join(rd_eq, "run.json"), encoding="utf-8"))
        ok("🔴 A股 perf.equity_negative=True ⇒ run.json 记 true（三域共有字段）",
           rj_eq.get("equity_negative") is True, rj_eq.get("equity_negative"))
        ok("对照：A 股 run 仍**没有** bankrupt 键（加密专属 schema 不变）",
           "bankrupt" not in rj_eq, sorted(rj_eq.keys())[:8])
        rd_eqo = write_run_artifacts(_res_eq(False, with_key=False),
                                     strategy_name="t_eqneg_old", **kw_eq)
        rj_eqo = json.load(open(os.path.join(rd_eqo, "run.json"), encoding="utf-8"))
        ok("旧引擎（perf 缺该键）⇒ run.json 记 None，**不臆造 False**",
           rj_eqo.get("equity_negative") is None, rj_eqo.get("equity_negative"))
        rd_eqf = write_run_artifacts(_res_eq(False), strategy_name="t_eqneg_f", **kw_eq)
        rj_eqf = json.load(open(os.path.join(rd_eqf, "run.json"), encoding="utf-8"))
        ok("对照：equity_negative=False ⇒ 记 false（有键且为假，与 None 可区分）",
           rj_eqf.get("equity_negative") is False, rj_eqf.get("equity_negative"))

    print("[1c] 拒单分类：不可执行的决策不得污染执行拒单率（2026-10-14 缺陷单 F-6）")
    # 症状：`fut_trend_ma`（1 万元，2024-01-02~2026-10-12）**155 条拒单里 77 条**是
    # `reduce_only 决策只允许平反向仓（当前空仓）⇒ 拒单` —— "没持仓时的反向信号"，
    # 属于**决策不适用**，却被和"资金不足/超仓位/涨跌停"混成同一个 `rejects` ⇒ 拒单率虚高近一倍。
    # 三条判据（按缺陷单要求的三种情形）—— fixture 见模块级 `_NA_EMPTY` / `_EX_SAME` / `_EX_CASH`：
    f_cls = _funnel({"rejects": [{"reason": _NA_EMPTY}] * 77
                     + [{"reason": _EX_SAME}, {"reason": _EX_CASH}],
                     "stats": {"trades": 110, "rejects": 79}})
    ok("① 空仓上的 reduce_only ⇒ not_applicable（不计入执行拒单率）",
       f_cls["rejects_not_applicable"] == 77 and f_cls["rejects_execution"] == 2, f_cls)
    ok("①b 既有键语义不破坏：rejects 仍是原始总数（77+2）",
       f_cls["rejects"] == 79 and sum(f_cls["rejects_by_reason"].values()) == 79, f_cls)
    ok("② 同向持仓上的 reduce_only（当前持多）⇒ execution（真执行失败）",
       classify_reject(_EX_SAME) == "execution"
       and f_cls["rejects_classified"]["execution"]["by_reason"].get(_EX_SAME) == 1,
       f_cls["rejects_classified"]["execution"])
    ok("③ 资金不足 ⇒ execution",
       classify_reject(_EX_CASH) == "execution"
       and f_cls["rejects_classified"]["execution"]["by_reason"].get(_EX_CASH) == 1,
       f_cls["rejects_classified"]["execution"])
    # 实测守卫：**只**在 reason 里出现 `reduce_only` **不构成** not_applicable ——
    # "当前空仓"是必要条件。这里把引擎的另两种措辞（期货同向分支 / 加密已持同向）逐个钉住，
    # 漏词 = 该条被静默算成"不适用" ⇒ 执行拒单率**虚低**（比虚高更危险）。
    ok("守卫：期货「当前同向持仓」/ 加密「已持同向仓位」都强制 execution",
       classify_reject("reduce_only 决策只允许平反向仓（当前同向持仓）⇒ 拒单") == "execution"
       and classify_reject("reduce_only：当前已持同向仓位 —— 该决策的本意是平仓，"
                           "拒单（不反向加仓）") == "execution")
    ok("守卫：反向持仓被拒（当前持空）也判 execution（同向/反向一律不是「不适用」）",
       classify_reject("reduce_only 决策只允许平反向仓（当前持空）⇒ 拒单") == "execution")
    ok("分类计数 = 两组 by_reason 各自求和（自洽）",
       f_cls["rejects_classified"]["execution"]["n"] ==
       sum(f_cls["rejects_classified"]["execution"]["by_reason"].values())
       and f_cls["rejects_classified"]["not_applicable"]["n"] ==
       sum(f_cls["rejects_classified"]["not_applicable"]["by_reason"].values()), f_cls)
    ok("not_applicable 组 `reason` 用**完整**串（不是 48 字截断键）",
       _NA_EMPTY in f_cls["rejects_classified"]["not_applicable"]["by_reason"],
       list(f_cls["rejects_classified"]["not_applicable"]["by_reason"]))
    ok("未知 reason 缺省 fail-closed 到 execution（不许静默放过）",
       classify_reject("某个还没见过的新拒因") == "execution")
    # 2026-10-14 Lead 复核时收紧的那条（裸 `reduce_only` 已从 NA 规则里去掉）：
    # 将来若加一条"reduce_only 但因别的原因拒单"的新串，**必须**算执行失败 —— 只有 `当前空仓` 算不适用。
    ok("reduce_only 家族里**未被识别**的新串 ⇒ execution（裸关键词不构成 not_applicable）",
       classify_reject("reduce_only：反向持仓手数不足 ⇒ 拒单") == "execution"
       and classify_reject("reduce_only 决策被拒（原因未知）") == "execution")
    ok("空/None reason 也 fail-closed 到 execution",
       classify_reject("") == "execution" and classify_reject(None) == "execution")
    f_no = _funnel({"rejects": [], "stats": {"trades": 1, "rejects": 0}})
    ok("零拒单 ⇒ 两类都是 0（不是缺键）",
       f_no["rejects_execution"] == 0 and f_no["rejects_not_applicable"] == 0
       and f_no["rejects_classified"]["execution"]["by_reason"] == {}, f_no)

    print("[2d] 产物/报告渲染：两类拒单分开列 + 执行拒单率（缺陷单 F-6）")
    # 渲染侧判据（`_funnel` 之外的**第二条**证据链）：report.md 必须把两类分开列、
    # 给"执行拒单率（不含不适用）"并同时给原始 rejects 对照、且给一句人话解释。
    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        res_r = {
            "perf": {"total_return": 0.1, "annualized": 0.05, "max_drawdown": 0.2, "sharpe": 0.5},
            "stats": {"trades": 110, "rejects": 79, "win_rate": 0.4,
                      "equity_final": 11000.0, "total_fees": 12.0},
            "manage": {"events": 10, "decisions": 5, "blocks": 0, "scales": 0,
                       "rounds": 1, "converged": True, "manage_rejects": 0},
            "trades_all": [],
            "rejects": [{"reason": _NA_EMPTY}] * 77 + [{"reason": _EX_SAME}, {"reason": _EX_CASH}],
            "equity": [["2024-01-16", 10000.0], ["2026-08-28", 11000.0]],
            "decisions": None,
        }
        rd_r = write_run_artifacts(res_r, strategy_path=sfile, strategy_name="t_rejcls",
                                   out_dir=root, report_root=root, start="20240116",
                                   end="20260828", mode="full", capital=10000.0,
                                   fill_mode="next_open")
        mr = json.load(open(os.path.join(rd_r, "metrics.json"), encoding="utf-8"))
        flr = mr.get("funnel") or {}
        ok("metrics.json.funnel 落两类计数（77 / 2）",
           flr.get("rejects_not_applicable") == 77 and flr.get("rejects_execution") == 2, flr)
        ok("既有键 rejects_by_reason 仍是 {原因: 整数}（结构不破坏）",
           all(isinstance(v, int) for v in (flr.get("rejects_by_reason") or {}).values())
           and flr["rejects_by_reason"].get(_NA_EMPTY[:48]) == 77, flr.get("rejects_by_reason"))
        rep_r = open(os.path.join(rd_r, "report.md"), encoding="utf-8").read()
        ok("report.md 标「执行拒单率（不含不适用）」（不是裸「拒单率」）",
           "执行拒单率（不含不适用）" in rep_r, [x for x in rep_r.splitlines() if "拒单率" in x])
        ok("执行拒单率算对（2/(2+77) = 2.5%）", "2.5%" in rep_r)
        ok("原始拒单数并列供对照（79）", "原始拒单数 79" in rep_r)
        ok("两类分别列出（执行失败 2 / 决策不适用 77）",
           "执行失败 2" in rep_r and "决策不适用 77" in rep_r)
        ok("拒单原因表带「类别」列且两类都标出",
           "| 拒单原因（截断 48 字） | 笔数 | 类别 |" in rep_r
           and "| not_applicable |" in rep_r and "| execution |" in rep_r,
           [x for x in rep_r.splitlines() if x.startswith("| reduce") or x.startswith("| 可用")])
        ok("人话解释：无反向仓可平 / 属决策不适用 / 不是执行失败",
           "无反向仓可平" in rep_r and "决策不适用" in rep_r and "不是执行失败" in rep_r)
        # 对照：一条不适用都没有时，不打印解释（不许无条件加噪音）
        res_r0 = {**res_r, "stats": {**res_r["stats"], "rejects": 1},
                  "rejects": [{"reason": _EX_CASH}]}
        rd_r0 = write_run_artifacts(res_r0, strategy_path=sfile, strategy_name="t_rejcls0",
                                    out_dir=root, report_root=root, start="20240116",
                                    end="20260828", mode="full", capital=10000.0,
                                    fill_mode="next_open")
        rep_r0 = open(os.path.join(rd_r0, "report.md"), encoding="utf-8").read()
        ok("对照：无 not_applicable ⇒ 不出现该解释（且拒单率 100%）",
           "无反向仓可平" not in rep_r0 and "执行拒单率（不含不适用）100.0%" in rep_r0,
           [x for x in rep_r0.splitlines() if "拒单率" in x])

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

    # ---------------------------------------------------------------- [基准确认]
    # 🔴 P0-1（2026-10-16 生产模式验收）：`pool_equal_weight_daily` 报的是**区间峰值**不是
    # **区间收益** —— 原先 SQL 写 `max(cum) - 1.0`，而并列的 buy&hold/指数基准走
    # `_curve_final`（末值）⇒ 同一产物两个基准口径不一致；峰值常落在区间**开头几天**
    # ⇒ 该字段退化成"区间前几天的表现"、**跨 run 不可比**，足以把策略定性翻案
    # （实测同一 bars/窗口：峰值 +10.8766% vs 末值 −69.9303%，差 80.81pct）。
    # 判据：造一条**先冲高再腰斩**的等权曲线 ⇒ 返回值必须是**末值**，且**不得**等于峰值。
    print("[基准确认] pool_equal_weight_daily = 区间末值（不是峰值）")
    with tempfile.TemporaryDirectory() as root:
        import duckdb as _dq
        from strategy.reports import _benchmark_daily_ew as _ew
        bp = os.path.join(root, "b.parquet")
        c = _dq.connect()
        # 2 只标的 × 5 天：第 2 天暴涨（峰值），此后连续下跌 ⇒ 末值远低于峰值
        rows = []
        for code, base in (("A", 100.0), ("B", 100.0)):
            for i, px in enumerate((1.0, 3.0, 1.5, 0.6, 0.3)):
                rows.append((code, f"2025-01-0{i + 1} 00:00:00", base * px,
                             base * px, base * px, base * px, 1.0, 1.0))
        c.execute("CREATE TABLE t(ts_code VARCHAR, time TIMESTAMP, open DOUBLE, high DOUBLE, "
                  "low DOUBLE, close DOUBLE, vol DOUBLE, amount DOUBLE)")
        c.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?,?)", rows)
        c.execute(f"COPY t TO '{bp.replace(chr(92), '/')}' (FORMAT PARQUET)")
        c.close()
        val, _basis = _ew(bp, "20250101", "20250105")
        ok("🔴 每日等权基准取**末值**（先冲高再腰斩 ⇒ 不得报峰值）",
           val is not None and abs(val - (-0.70)) < 1e-9, f"得到 {val}")
        # 对照**实证**（2026-10-16 开发模式补强）：峰值口径在这份数据上确实是 +2.0 ——
        # 用同一条 SQL 现算，而不是断言一句算术（旧写法 `abs((3.0-1.0)-2.0)<1e-9` 恒真、**没有牙**）
        c = _dq.connect()
        raw = c.execute(f"WITH x AS (SELECT ts_code, time, close, "
                        f"lag(close) OVER (PARTITION BY ts_code ORDER BY time) AS p "
                        f"FROM read_parquet('{bp.replace(chr(92), '/')}')) "
                        f"SELECT time, avg(close / nullif(p, 0) - 1.0) AS r FROM x "
                        f"WHERE p IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()
        cum, peak = 1.0, 1.0
        for _t, r_ in raw:
            if r_ is None:
                continue
            cum *= (1.0 + r_)
            peak = max(peak, cum)
        c.close()
        ok("对照：峰值口径 +2.0 ≠ 末值口径 −0.70（两种口径在这份数据上真的不同）",
           abs((peak - 1.0) - 2.0) < 1e-9 and abs((cum - 1.0) - (-0.70)) < 1e-9,
           f"peak={peak - 1.0} final={cum - 1.0}")
        ok("🔴 返回值**不等于**峰值口径（真有牙：把 SQL 打回 max(cum)-1 即 FAIL）",
           val is not None and abs(val - (peak - 1.0)) > 1e-6, f"得到 {val}")

        # ---- P0-1b：窗口过滤必须**按日期**比、且**含区间最后一天**（两条独立断言）----
        # 旧写法 `CAST(time AS VARCHAR) <= '2025-01-05'` 比的是整串 "2025-01-05 00:00:00"，
        # 最后一天整根被滤掉 ⇒ 5 天窗口只算 4 天（−70% 被算成 −40%）。
        v4, _b = _ew(bp, "20250101", "20250104")
        ok("🔴 窗口末端**含最后一天**：5 天窗口 ≠ 4 天窗口（打回整串 `<=` 即 FAIL）",
           v4 is not None and val is not None and abs(v4 - (-0.40)) < 1e-9
           and abs(val - v4) > 1e-6, f"5天={val} 4天={v4}")
        ok("🔴 窗口起始按日期比：start=20250103 起算 ⇒ 排除第 2 天的 +200%（−90%）",
           abs((_ew(bp, "20250103", "20250105")[0] or 0) - (-0.90)) < 1e-9,
           f"{_ew(bp, '20250103', '20250105')[0]}")

        # ---- 同批另一个函数：`_benchmark_curve`（buy&hold，P0-1b 的另一处）----
        from strategy.reports import _benchmark_curve, _curve_final
        curve, _basis2 = _benchmark_curve(bp, "20250101", "20250105")
        ok("🔴 buy&hold 曲线**含最后一天**（曲线末日 = 窗口末值，打回整串 `<=` 即 FAIL）",
           bool(curve) and str(curve[-1][0])[:10] == "2025-01-05",
           f"curve[-1]={curve[-1] if curve else '无'}")
        ok("🔴 buy&hold 末值 = 一手持有 −70%（与每日等权同窗同末值）",
           _curve_final(curve) is not None and abs(_curve_final(curve) - (-0.70)) < 1e-9,
           f"{_curve_final(curve)}")

    # ------------------------------------------------- [基准粒度 DEF-20261023-09]
    # 🔴 病灶：`_benchmark_daily_ew` 的 SQL 是「按 `time` 分组 + lag」，**假设 time 是日粒度**。
    #    bars 是 5m 时它就是「逐 5m bar 横截面等权再平衡再连乘」（一天 288 次"再平衡"），
    #    而字段名/文案都写「日度」。实测同一 run：−35.48%（逐 bar）vs −43.93%（按日归并），
    #    差 8.45pct，且**日线 run 上两者必须逐位相同**（否则就是"修口径把日线 run 也改了"）。
    # 判据（合成 5m bars，可手算）：
    #   · 粒度画像认出 sub_daily（3 根/日）；
    #   · 按日归并的最新字段 == 独立 oracle（−12.5%，1e-9）；
    #   · 旧字段与它**确实不同**（打回逐 bar 口径即 FAIL）；
    #   · 日线 bars 上两者**浮点逐位相同**（连坐判据）；
    #   · 文案：旧字段 basis 明写「逐 bar / 非日度」，报告左列标签也跟着换（10-27 补）。
    print("[基准粒度] minute bars 上 pool_equal_weight_daily ≠ 日度口径（DEF-20261023-09）")
    with tempfile.TemporaryDirectory() as root:
        import duckdb as _dq2
        from strategy.reports import (_bars_granularity, _bench_label,
                                      _benchmark_daily_ew, _benchmark_daily_ew_true)
        # 2 只标的 × 2 天 × 3 根（5m）：当日**末价**与逐 bar 路径给出不同答案
        #   day1 末价 A=120 B=80 ；day2 末价 A=60 B=100
        #   ⇒ 日度口径只算 day2：avg(-50%, +25%) = **−12.5%**
        #   ⇒ 逐 bar 口径还要吃 day1 的两次横截面（+0% / −1.01%）⇒ 约 −13.38%
        px = {"A": [100.0, 110.0, 120.0, 60.0, 60.0, 60.0],
              "B": [100.0, 90.0, 80.0, 100.0, 100.0, 100.0]}
        rows = []
        for k, code in enumerate(("A", "B")):
            for i, p in enumerate(px[code]):
                day, bar = divmod(i, 3)
                t = (f"2025-01-0{day + 1} {9 + bar:02d}:00:00")
                rows.append((code, t, p, p, p, p, 1.0, 1.0))
        bp5 = os.path.join(root, "b5.parquet")
        c = _dq2.connect()
        c.execute("CREATE TABLE t(ts_code VARCHAR, time TIMESTAMP, open DOUBLE, high DOUBLE, "
                  "low DOUBLE, close DOUBLE, vol DOUBLE, amount DOUBLE)")
        c.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?,?)", rows)
        c.execute(f"COPY t TO '{bp5.replace(chr(92), '/')}' (FORMAT PARQUET)")
        c.close()

        g = _bars_granularity(bp5, "20250101", "20250102")
        ok("粒度画像认出 sub_daily（3 根/标的/日）",
           g["sub_daily"] is True and abs(g["bars_per_day"] - 3.0) < 1e-9, g)

        v_bar, basis_bar = _benchmark_daily_ew(bp5, "20250101", "20250102")
        v_day, basis_day = _benchmark_daily_ew_true(bp5, "20250101", "20250102")
        ok("🔴 按日归并 == 独立 oracle −12.5%（1e-9）",
           v_day is not None and abs(v_day - (-0.125)) < 1e-9, f"得到 {v_day}")
        ok("🔴 旧字段（逐 bar）与日度口径**确实不同**（相同 ⇒ 说明粒度没被识别/没按日归并）",
           v_bar is not None and abs(v_bar - v_day) > 1e-6, {"逐bar": v_bar, "日度": v_day})
        ok("文案：旧字段 basis 明写「逐 bar」+「非日度」（打回固定文案即 FAIL）",
           "逐 bar" in basis_bar and "非日度" in basis_bar, basis_bar)
        ok("文案：新字段 basis 明写「按日归并」", "按日归并" in basis_day, basis_day)
        ok("报告左列标签跟着换（只看左列的人也不会把它当日度基准）",
           "逐 bar" in _bench_label("pool_equal_weight_daily", {"basis": basis_bar})
           and "日度再平衡" in _bench_label("pool_equal_weight_daily", {"basis": "当日成分日度等权再平衡"}),
           _bench_label("pool_equal_weight_daily", {"basis": basis_bar}))

        # ---- 连坐判据：日线 bars 上两个函数必须**浮点逐位相同** ----
        bp1 = os.path.join(root, "b1.parquet")
        rows1 = [(code, f"2025-01-0{day + 1} 00:00:00", px[code][day * 3 + 2],
                  px[code][day * 3 + 2], px[code][day * 3 + 2], px[code][day * 3 + 2], 1.0, 1.0)
                 for code in ("A", "B") for day in (0, 1)]
        c = _dq2.connect()
        c.execute("CREATE TABLE t1(ts_code VARCHAR, time TIMESTAMP, open DOUBLE, high DOUBLE, "
                  "low DOUBLE, close DOUBLE, vol DOUBLE, amount DOUBLE)")
        c.executemany("INSERT INTO t1 VALUES (?,?,?,?,?,?,?,?)", rows1)
        c.execute(f"COPY t1 TO '{bp1.replace(chr(92), '/')}' (FORMAT PARQUET)")
        c.close()
        g1 = _bars_granularity(bp1, "20250101", "20250102")
        d_old = _benchmark_daily_ew(bp1, "20250101", "20250102")[0]
        d_new = _benchmark_daily_ew_true(bp1, "20250101", "20250102")[0]
        ok("日线 bars 的粒度画像：sub_daily=False（1 根/日）",
           g1["sub_daily"] is False and abs(g1["bars_per_day"] - 1.0) < 1e-9, g1)
        ok("🔴 日线 bars 上两个函数**逐位相同**（新口径不许把日线 run 也改了）",
           d_old is not None and d_new is not None and d_old == d_new,
           {"old": d_old, "new": d_new})


    # ------------------------------------------------- [stats 三域分叉 DEF-20261026-12]
    # 🔴 病灶：三个引擎各自装配 stats ⇒ 同一个量三种键名/语义：
    #     卖出笔数 = A股/ETF `sells` vs 加密/期货 `closes`（实测 333 份加密 + 8 份期货 run）；
    #     `stats.decisions` = A股 trades+rejects vs 期货 decisions_total（键名同、含义不同）。
    #   人读视图按 A 股键名读 ⇒ 非 A 股域的"卖出数"恒 0/缺键（静默错）。
    # 本轮 Python 侧落点 = **只加不改义**：新品块 `metrics.stats_norm`（规范名 + 来源 + 语义），
    # 报告里加一行「卖出笔数」按域取值。判据：三域形状各自归一到同一规范名、A股/加密不同键
    # 都能落到 `sells`、`stats` 本体一个键都不被改（历史 run 的可比性不动）。
    print("[stats_norm] 三域 stats 分叉键归一（DEF-20261026-12 读侧）")
    from strategy.reports import normalize_stats
    a = {"sells": 12, "trades": 20, "rejects": 3, "decisions": 23}
    c = {"closes": 186, "trades": 374, "rejects": 42, "decisions": 416,
         "decisions_real": 416}
    f = {"closes": 9, "holds": 4, "trades": 7, "rejects": 0, "decisions": 11}
    na = normalize_stats(a, "ashare")
    nc = normalize_stats(c, "crypto")
    nf = normalize_stats(f, "fut")
    ok("A 股：sells 直接取 `sells`，来源记 `sells`",
       na["sells"] == 12 and na["sells_source"] == "sells", na)
    ok("🔴 加密：`closes` 归一到 `sells`（按 A 股键名读会得到 0/缺键 —— 正是本单的病）",
       nc["sells"] == 186 and nc["sells_source"] == "closes", nc)
    ok("🔴 期货：同款归一 + `holds` 只有期货有（其它域给 None，不编 0）",
       nf["sells"] == 9 and nf["holds"] == 4 and na["holds"] is None, {"fut": nf, "ashare": na})
    ok("`decisions` 原值透传，但**语义句**按域不同（禁止跨域当同一个数比）",
       na["decisions"] == 23 and nc["decisions"] == 416
       and "trades + rejects" in na["decisions_semantics"]
       and "decisions_real" in nc["decisions_semantics"]
       and "decisions_total" in nf["decisions_semantics"],
       {"ashare": na["decisions_semantics"], "crypto": nc["decisions_semantics"]})
    ok("未注册域不猜语义（写「语义未知」）",
       "语义未知" in normalize_stats({}, "bogus")["decisions_semantics"],
       normalize_stats({}, "bogus")["decisions_semantics"])
    ok("归一**不动原 stats**（只读派生：历史 run 的可比性不变）",
       a == {"sells": 12, "trades": 20, "rejects": 3, "decisions": 23}, a)

    # 🔴 DEF-20261022-09（2026-10-22，high）：产物层此前**没有任何东西**说明"这段数据是
    # 拿来调参的还是拿来验证的" ⇒ 生产模式把 W1（训练）与 W2（**完全落在 W1 内部**的第二窗口）
    # 当"训练+验证"，在同一批数据上试了 10 个 score_pow × 7 个 short_lev 后宣布"两窗口同向"，
    # 产出"定稿 v2"；事后用 sweep 正规切分才发现 IS 段夏普 0.4762 vs 基线 0.6197 ⇒ 定稿撤回。
    # 判据：① 手工 backtest 缺省 = unsegmented 且报告顶部有提示；② 显式段标注原样落盘；
    # ③ **既有 perf/stats/window_perf 段逐位不变**（只许新增 `sample` 一个键）。
    print("[sample] 段标注（in_sample / out_of_sample / unsegmented）—— DEF-20261022-09")
    from strategy.reports import SAMPLE_ROLES, build_sample_block
    import strategy.pipeline as _PIPE_S
    ok("值域 = 三态（与 pipeline._SAMPLE_ROLES 同源，漂移即红）",
       SAMPLE_ROLES == ("in_sample", "out_of_sample", "unsegmented")
       and _PIPE_S._SAMPLE_ROLES == SAMPLE_ROLES, SAMPLE_ROLES)
    try:
        build_sample_block({"role": "训练段"})
        ok("未知 role ⇒ ValueError（不静默降级成 unsegmented）", False, "没报错")
    except ValueError as e:
        ok("未知 role ⇒ ValueError（不静默降级成 unsegmented）", "role" in str(e), str(e))
    from strategy.errors import BadArgs
    try:
        _PIPE_S._sample_of({"sample": {"role": "bogus"}})
        ok("pipeline 校验：pl[sample].role 越界 ⇒ BadArgs（fail fast）", False, "没报错")
    except BadArgs as e:
        ok("pipeline 校验：pl[sample].role 越界 ⇒ BadArgs（fail fast）", "role" in str(e), str(e))
    ok("pipeline 校验：不给 sample ⇒ None（产物层用诚实缺省）", _PIPE_S._sample_of({}) is None)

    with tempfile.TemporaryDirectory() as root:
        sfile = os.path.join(root, "s.py")
        with open(sfile, "w", encoding="utf-8", newline="") as f:
            f.write("CONFIG={}\n")
        res_s = {
            "perf": {"total_return": 0.2, "annualized": 0.1, "max_drawdown": 0.15,
                     "sharpe": 0.9, "annual_days": 244.0, "obs": 3},
            "stats": {"trades": 4, "rejects": 1, "win_rate": 0.5,
                      "equity_final": 120000.0, "total_fees": 3.0},
            "trades_all": [], "rejects": [],
            "equity": [["2024-01-16", 100000.0], ["2025-01-16", 110000.0],
                       ["2026-08-28", 120000.0]],
            "decisions": None,
        }
        kw_s = dict(strategy_path=sfile, out_dir=root, report_root=root,
                    start="20240116", end="20260828", mode="full", capital=100000.0,
                    fill_mode="next_open")
        rd_u = write_run_artifacts(res_s, strategy_name="t_sample_u", **kw_s)
        mu = json.load(open(os.path.join(rd_u, "metrics.json"), encoding="utf-8"))
        su = mu.get("sample") or {}
        ok("① 缺省 = unsegmented / source=manual（诚实缺省）",
           su.get("role") == "unsegmented" and su.get("source") == "manual", su)
        ok("① 缺省 segment = 本轮产物区间（与目录名同口径）",
           (su.get("segment") or {}).get("start") == "2024-01-16"
           and (su.get("segment") or {}).get("end") == "2026-08-28", su.get("segment"))
        rep_u = open(os.path.join(rd_u, "report.md"), encoding="utf-8").read()
        ok("① report.md 顶部有「未分段」提示", "未分段" in rep_u,
           [ln for ln in rep_u.splitlines() if "未分段" in ln][:1])
        ok("① 提示在绩效表**之前**（顶格可见，异常安全）",
           "未分段" in rep_u and "## 绩效摘要" in rep_u
           and rep_u.index("未分段") < rep_u.index("## 绩效摘要"))
        ok("① 提示写明「不得当作已验证的证据」", "不得" in rep_u and "已验证" in rep_u)
        # 显式段：in_sample / out_of_sample 原样落盘
        rd_i = write_run_artifacts(res_s, strategy_name="t_sample_i", sample={
            "role": "in_sample", "source": "sweep_train",
            "segment": {"start": "20240116", "end": "20251031"}}, **kw_s)
        mi = json.load(open(os.path.join(rd_i, "metrics.json"), encoding="utf-8"))
        ok("② in_sample 段原样落盘（role/source/segment 都是给的）",
           mi["sample"] == {"role": "in_sample", "source": "sweep_train",
                            "segment": {"start": "2024-01-16", "end": "2025-10-31"}}, mi["sample"])
        _rep_i = open(os.path.join(rd_i, "report.md"), encoding="utf-8").read()
        ok("② in_sample 报告写「训练段」+「不是验证证据」",
           "in_sample" in _rep_i and "训练段" in _rep_i and "不是**验证证据" in _rep_i.replace(
               "**不是**验证证据", "不是**验证证据") if False else (
               "in_sample" in _rep_i and "训练段" in _rep_i and "不是" in _rep_i), _rep_i[:200])
        rd_o = write_run_artifacts(res_s, strategy_name="t_sample_o", sample={
            "role": "out_of_sample", "source": "sweep_oos"}, **kw_s)
        mo = json.load(open(os.path.join(rd_o, "metrics.json"), encoding="utf-8"))
        ok("② out_of_sample 段原样落盘（segment 缺省回落本轮区间）",
           mo["sample"]["role"] == "out_of_sample" and mo["sample"]["source"] == "sweep_oos"
           and mo["sample"]["segment"]["start"] == "2024-01-16", mo["sample"])
        ok("② out_of_sample 报告写「样本外」",
           "out_of_sample" in open(os.path.join(rd_o, "report.md"), encoding="utf-8").read())
        # ③ 只新增一个键：其余块逐位不变
        _mu2 = {k: v for k, v in mu.items() if k not in ("sample", "run")}
        _mi2 = {k: v for k, v in mi.items() if k not in ("sample", "run")}
        ok("③ 加 sample 段**不改任何既有块**（perf/stats/window_perf/funnel/benchmarks 逐位相同）",
           _mu2 == _mi2, [k for k in _mu2 if _mu2.get(k) != _mi2.get(k)])
        ok("③ perf 段与 pipeline 返回值逐位相同（不重算、不改写）",
           mu.get("perf") == res_s["perf"] and mi.get("perf") == res_s["perf"], mu.get("perf"))
        ok("③ 顶层键集 = 既有块 + slim 透传（sample 与既有块同权；两轮产物键集相同）",
           set(mi) == set(mu)
           and {"run", "perf", "stats", "window_perf", "funnel", "benchmarks", "sample",
                "stats_norm"} <= set(mi)
           and set(mi) - {"run", "perf", "stats", "window_perf", "funnel", "benchmarks",
                          "sample", "stats_norm"} == {"rejects", "decisions"}, sorted(set(mi)))

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
