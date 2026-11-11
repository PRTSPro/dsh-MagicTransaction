# -*- coding: utf-8 -*-
r"""verify 后处理验证集测试（verify.py + verify CLI）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_verify.py
覆盖：指标口径（手算对照）/ FIFO 配对（多笔买+部分卖）/ 显著性（含退化零分布）/ JSON 合法性/
      CLI 契约（envelope、退出码）/ 真实 run 交叉核对（与引擎 perf 逐位对照）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：本文件的判据描述里有
# `−`（U+2212）等非 GBK 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时
# Windows 管道/重定向默认 GBK ⇒ `UnicodeEncodeError` 直接崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy import cli, verify as V  # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _mk_run(root: str, eq: list[float], trades: list[dict], annual_days: float = 244.0,
            capital: float = 100.0) -> str:
    d = Path(root)
    d.mkdir(parents=True, exist_ok=True)
    (d / "equity_curve.csv").write_text(
        "# 注释头（真实产物带 # 行）\ndate,equity\n"
        + "\n".join(f"2024-01-{i + 1:02d},{v}" for i, v in enumerate(eq)) + "\n", encoding="utf-8")
    (d / "trades.json").write_text(json.dumps(trades, ensure_ascii=False), encoding="utf-8")
    (d / "metrics.json").write_text(json.dumps({
        "perf": {"annual_days": annual_days, "total_return": 0.0, "sharpe": 0.0,
                 "max_drawdown": 0.0, "annualized": 0.0, "obs": max(0, len(eq) - 1)},
        "run": {"capital": capital},
    }), encoding="utf-8")
    return str(d)


def _cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def main() -> int:
    print("[1] 指标口径（合成权益曲线，手算对照）")
    with tempfile.TemporaryDirectory() as td:
        # 权益 100→101→99→103→104：峰 101 后到 99 ⇒ mdd = 2/101
        run = _mk_run(os.path.join(td, "r1"), [100.0, 101.0, 99.0, 103.0, 104.0], [
            {"ts_code": "X", "side": "buy", "qty": 10, "price": 1.0, "fee": 0.0,
             "date": "2024-01-02", "pnl": None},
            {"ts_code": "X", "side": "sell", "qty": 10, "price": 2.0, "fee": 0.0,
             "date": "2024-01-04", "pnl": 10.0},
        ])
        m = V.ext_metrics(run)
        ok("总收益 = 期末/期初 − 1", abs(m["return"]["total_return"] - 0.04) < 1e-12, m["return"])
        # 输出四舍五入到 6 位小数 ⇒ 用 1e-6 容差
        ok("最大回撤 = 2/101（正分数口径）",
           abs(m["return"]["max_drawdown"] - 2.0 / 101.0) < 1e-6, m["return"])
        # 指数用**收益期数**（5 个净值点 → 4 期），与 reports.py::_window_perf 同式；
        # CHESHI 用 len(eq)（off-by-one）—— 这条断言就是防退回那个口径。
        ok("几何年化 = (1+total)^(244/收益期数)−1（不是 /净值点数）",
           abs(m["return"]["annualized_geom"] - ((1.04) ** (244 / 4) - 1)) < 1e-3, m["return"])
        ok("观测数 = 权益点数 − 1", m["obs"] == 4 and m["days"] == 5, m["obs"])
        # 标准目标下行偏差 = sqrt(mean(min(r,0)^2))，取全部观测；仅 1 个下跌日也给有限值。
        # CHESHI 用「下跌子样本 std(ddof=1)」且 len(downside)<2 直接返回 0
        # （原版验证实测：同一例 11.22 vs 标准 7.10；只有 1 个亏损日时给 0）。
        _rr = V._rets([100.0, 101.0, 99.0, 103.0, 104.0])
        _dd = (sum(min(x, 0.0) ** 2 for x in _rr) / len(_rr)) ** 0.5
        _expect = (sum(_rr) / len(_rr)) * 244 / (_dd * 244 ** 0.5)
        ok("Sortino = 算术年化 / (标准目标下行偏差 × √N)",
           abs(m["risk_adjusted"]["sortino"] - _expect) < 1e-4, (m["risk_adjusted"], _expect))
        ok("单一下跌日也给有限 Sortino（不学 CHESHI 返回 0）", m["risk_adjusted"]["sortino"] > 0,
           m["risk_adjusted"])
        ok("Calmar = 几何年化 / 最大回撤",
           abs(m["risk_adjusted"]["calmar"] - m["return"]["annualized_geom"] / (2.0 / 101.0)) < 1e-4,
           m["risk_adjusted"])
        t = m["trades"]
        ok("单笔盈利：胜率 1、PF/盈亏比 null（无亏损样本）",
           t["round_trips"] == 1 and abs(t["win_rate"] - 1.0) < 1e-12
           and t["profit_factor"] is None and t["payoff_ratio"] is None, t)
        ok("max_loss 取最小亏损（无亏损 ⇒ null，不是最小盈利）", t["max_loss"] is None and t["max_win"] == 10.0, t)
        ok("连胜/连亏计数", t["consecutive_wins"] == 1 and t["consecutive_losses"] == 0, t)
        ok("扩展指标全量可 JSON 序列化（allow_nan=False）",
           bool(json.dumps(m, ensure_ascii=False, allow_nan=False)))

    with tempfile.TemporaryDirectory() as td:
        # 全正收益 ⇒ 下行偏差为 0 ⇒ Sortino 必须 null（不返回 0，也不是 inf）
        run = _mk_run(os.path.join(td, "nodown"), [100.0, 101.0, 102.0, 103.0, 104.0],
                      [{"ts_code": "X", "side": "buy", "qty": 1, "price": 1.0, "fee": 0.0,
                        "date": "2024-01-02", "pnl": None}])
        m = V.ext_metrics(run)
        ok("无下跌日 ⇒ Sortino 为 null（不假装成 0，也不给 inf）",
           m["risk_adjusted"]["sortino"] is None, m["risk_adjusted"])
        # 短于一个年化窗口（244 日）：平均回撤必须回落全序列最大回撤
        # —— CHESHI 的 _avg_drawdown 在这种序列上恒返回 0（Sterling 静默为 0）
        run2 = _mk_run(os.path.join(td, "short"), [100.0, 120.0, 90.0, 95.0, 96.0],
                       [{"ts_code": "X", "side": "buy", "qty": 1, "price": 1.0, "fee": 0.0,
                         "date": "2024-01-02", "pnl": None}])
        m2 = V.ext_metrics(run2)
        ok("短序列（<244 日）平均回撤不为 0（修掉 CHESHI 的静默失效）",
           m2["return"]["avg_drawdown_window"] is not None
           and abs(m2["return"]["avg_drawdown_window"] - m2["return"]["max_drawdown"]) < 1e-9,
           m2["return"])
        ok("短序列 Sterling == Calmar（回落口径，不为 null/0）",
           m2["risk_adjusted"]["sterling"] is not None
           and abs(m2["risk_adjusted"]["sterling"] - m2["risk_adjusted"]["calmar"]) < 1e-6,
           m2["risk_adjusted"])

    print("[2] FIFO 配对（多笔买 + 部分卖；CHESHI 整笔 pop 会错）")
    trades = [
        {"ts_code": "X", "side": "buy", "qty": 1000, "price": 10.0, "fee": 5.0, "date": "2024-01-02"},
        {"ts_code": "X", "side": "sell", "qty": 400, "price": 11.0, "fee": 2.0, "date": "2024-01-05"},
        {"ts_code": "X", "side": "sell", "qty": 600, "price": 9.0, "fee": 3.0, "date": "2024-01-09"},
    ]
    pairs, openp, warns = V.fifo_pairs(trades)
    ok("一笔买拆成两笔配对", len(pairs) == 2 and [p["qty"] for p in pairs] == [400, 600], pairs)
    ok("价收益按各自卖出价算", abs(pairs[0]["price_return"] - 0.1) < 1e-12
       and abs(pairs[1]["price_return"] + 0.1) < 1e-12, pairs)
    ok("盈亏含分摊买卖费用",
       abs(pairs[0]["pnl"] - (400 * 1.0 - 2.0 - 2.0)) < 1e-9
       and abs(pairs[1]["pnl"] - (-600 * 1.0 - 3.0 - 3.0)) < 1e-9, pairs)
    ok("无未配平仓位", not openp, openp)

    trades2 = [
        {"ts_code": "Y", "side": "buy", "qty": 100, "price": 10.0, "fee": 0.0, "date": "2024-01-02"},
        {"ts_code": "Y", "side": "buy", "qty": 200, "price": 12.0, "fee": 0.0, "date": "2024-01-03"},
        {"ts_code": "Y", "side": "sell", "qty": 150, "price": 11.0, "fee": 0.0, "date": "2024-01-04"},
    ]
    pairs2, openp2, _w2 = V.fifo_pairs(trades2)
    ok("先进先出：先配第一笔买入", pairs2[0]["qty"] == 100 and pairs2[0]["entry_price"] == 10.0, pairs2)
    ok("未平仓剩余数量正确（两笔买共 300，卖 150）", openp2.get("Y") == 150, openp2)
    _p3, _o3, w3 = V.fifo_pairs([{"ts_code": "Z", "side": "sell", "qty": 10, "price": 1.0,
                                  "fee": 0.0, "date": "2024-01-02"}])
    ok("无对应买入的卖出给出警告（不静默）", bool(w3), w3)

    print("[3] 显著性（符号翻转 + Bootstrap + 退化自检）")
    with tempfile.TemporaryDirectory() as td:
        # 平盘序列：符号翻转后夏普恒等 ⇒ 零分布退化 ⇒ 必须拒绝出 p 值
        flat = _mk_run(os.path.join(td, "flat"), [100.0] * 60,
                       [{"ts_code": "X", "side": "buy", "qty": 1, "price": 1.0, "fee": 0.0,
                         "date": "2024-01-02", "pnl": None}])
        sg_flat = V.significance(flat, n_perm=200, n_boot=200)
        ok("退化零分布：拒绝出 p 值（复现 CHESHI 洗牌法教训的守门）",
           sg_flat.get("degenerate") is True and sg_flat.get("p_value") is None, sg_flat)

        import random as _rnd
        rng = _rnd.Random(20261011)
        eq = [100.0]
        for _ in range(300):
            eq.append(eq[-1] * (1.0 + 0.004 + rng.gauss(0, 0.01)))   # 强正漂移
        up = _mk_run(os.path.join(td, "up"), eq, [{"ts_code": "X", "side": "buy", "qty": 1,
                                                   "price": 1.0, "fee": 0.0,
                                                   "date": "2024-01-02", "pnl": None}])
        sg_up = V.significance(up, n_perm=2000, n_boot=2000, seed=11)
        # 注意 p 可能恰为 0.0（2000 次模拟无一超过观察夏普）——不能用 "or 1" 兜底（0.0 是 falsy）
        _p = sg_up["p_value"]
        ok("强正漂移：p 小且 CI 下界 > 0",
           _p is not None and _p < 0.05 and sg_up["ci95"][0] > 0, sg_up)
        ok("observed_sharpe 与手算窗口夏普一致",
           abs(sg_up["observed_sharpe"] - (V._sharpe(V._rets(eq), 244.0) or 0)) < 1e-3, sg_up)
        sg_a = V.significance(up, n_perm=500, n_boot=500, seed=5)
        sg_b = V.significance(up, n_perm=500, n_boot=500, seed=5)
        ok("同 seed 结果可复现", sg_a["p_value"] == sg_b["p_value"] and sg_a["ci95"] == sg_b["ci95"], sg_a)

        eq2 = [100.0]
        for i in range(120):
            eq2.append(eq2[-1] * (1.0 + (0.01 if i % 2 == 0 else -0.009)))   # 强负自相关
        alt = _mk_run(os.path.join(td, "alt"), eq2, [{"ts_code": "X", "side": "buy", "qty": 1,
                                                      "price": 1.0, "fee": 0.0,
                                                      "date": "2024-01-02", "pnl": None}])
        sg_alt = V.significance(alt, n_perm=500, n_boot=500, seed=3)
        ok("DW 前置门：强自相关时给出可见警告且判定降级",
           sg_alt.get("autocorr_flag") is not None and "参考" in sg_alt["verdict"], sg_alt)

    print("[4] 换手/容量（无 lake 降级路径）")
    with tempfile.TemporaryDirectory() as td:
        run = _mk_run(os.path.join(td, "t1"), [100.0, 100.0, 110.0, 110.0], [
            {"ts_code": "X", "side": "buy", "qty": 10, "price": 10.0, "fee": 0.0,
             "date": "2024-01-02", "pnl": None},
            {"ts_code": "X", "side": "sell", "qty": 10, "price": 11.0, "fee": 0.0,
             "date": "2024-01-04", "pnl": 10.0},
        ])
        tv = V.turnover(run, with_lake=False)
        # 4 个交易日：买 100 元（权益 100）、卖 110 元（权益 110）⇒ 单边 (0.5+0.5)/4 = 0.25
        ok("日均单边换手 = 成交额/2/权益",
           abs(tv["turnover"]["daily_one_way_mean"] - 0.25) < 1e-9, tv["turnover"])
        ok("持仓数重建：买入日 1 只、卖出后 0 只（空仓 2 天 = 首日 + 卖出日）",
           tv["positions"]["max_count"] == 1 and tv["positions"]["zero_position_days"] == 2, tv["positions"])
        ok("无 lake 时不谎报集中度/容量", "concentration" not in tv and "capacity" not in tv, sorted(tv))
        ok("换手结果可 JSON 序列化", bool(json.dumps(tv, ensure_ascii=False, allow_nan=False)))

    print("[4b] 除权送转归一化（L1-04：xdxr 股数倍数）")
    # ① 纯函数：真事件表里 300661.SZ 20220622 是 10 送 5 ⇒ scale = 1.5（口径对齐 ca.rs::qty_scale）
    ev, err = V._xdxr_qty_events(["300661.SZ"], "2022-06-01", "2022-07-15")
    ok("xdxr 股数倍数：300661.SZ 20220622 ⇒ 1.5（无误差）",
       err is None and any(d == "20220622" and abs(s - 1.5) < 1e-12 for d, c, s in ev), (ev[:2], err))
    ok("xdxr 股数倍数：无关标的/区间 ⇒ 空且无错",
       V._xdxr_qty_events(["600519.SH"], "1990-01-01", "1990-12-31")[0] == [])
    ev_bad, err_bad = V._xdxr_qty_events(["300661.SZ"], "2022-06-01", "2022-07-15",
                                         root=os.path.join(tempfile.gettempdir(), "_no_such_xdxr"))
    ok("xdxr 表缺失 ⇒ 显式 error（不静默按 1.0 处理）", not ev_bad and bool(err_bad), err_bad)

    # ② 端到端：买 100 → 送 0.5 → 卖 150。归一化后恰好平仓（oversell=0、卖后持仓归零）；
    #    退回「纯买卖加减」时 150 > 100 ⇒ 卖超（本用例必须 FAIL）—— 这就是验牙。
    with tempfile.TemporaryDirectory() as td:
        run = _mk_run(os.path.join(td, "s1"), [100.0] * 6, [
            # ⚠️ 日期必须在 _mk_run 生成的权益日序列（2024-01-01 起）内，否则重建循环看不到这些成交
            {"ts_code": "300661.SZ", "side": "buy", "qty": 100, "price": 10.0, "fee": 0.0,
             "date": "2024-01-02", "pnl": None},
            {"ts_code": "300661.SZ", "side": "sell", "qty": 150, "price": 11.0, "fee": 0.0,
             "date": "2024-01-05", "pnl": 500.0},
        ])
        real_ev = V._xdxr_qty_events
        try:
            V._xdxr_qty_events = lambda codes, s, e, root=None: ([("20240103", "300661.SZ", 1.5)], None)
            tv2 = V.turnover(run, with_lake=True)          # 事件走桩；lake 不可用 ⇒ 容量降级，不影响股数逻辑
        finally:
            V._xdxr_qty_events = real_ev
        ok("送转归一化：卖 150 恰好平掉「买 100 + 送 0.5」⇒ 无卖超",
           tv2["oversell_events"] == 0 and tv2["positions"]["max_count"] == 1, tv2["positions"])
        ok("送转归一化：事件已应用并标出口径",
           tv2["ca_events_applied"] == 1 and "xdxr_normalized" in tv2["share_space"], tv2["share_space"])
        try:
            V._xdxr_qty_events = lambda codes, s, e, root=None: ([], None)   # 验牙：无事件 ⇒ 应卖超
            tv3 = V.turnover(run, with_lake=True)
        finally:
            V._xdxr_qty_events = real_ev
        ok("验牙：去掉送转事件 ⇒ 该场景必须判卖超（说明用例真的在测归一化）",
           tv3["oversell_events"] == 1, tv3["oversell_events"])

    print("[5] 后悔交易（无 lake 降级）")
    with tempfile.TemporaryDirectory() as td:
        run = _mk_run(os.path.join(td, "g1"), [100.0, 100.0, 100.0], [
            {"ts_code": "X", "side": "buy", "qty": 10, "price": 10.0, "fee": 0.0,
             "date": "2024-01-02", "pnl": None},
            {"ts_code": "X", "side": "sell", "qty": 10, "price": 9.0, "fee": 0.0,
             "date": "2024-01-03", "pnl": -10.0},
        ])
        g = V.regret(run, with_lake=False)
        ok("无 lake 时仍出配对统计、后悔计数为 0（不谎报 MFE）",
           g["pairs"] == 1 and g["regret"]["count"] == 0 and g["pairs_with_mfe"] == 0, sorted(g))
        ok("归因分档存在（结果归因，不用出场原因）",
           "holding_days_buckets" in (g.get("attribution") or {}), sorted(g.get("attribution") or {}))

    print("[6] CLI 契约（envelope / 退出码 / 人读）")
    with tempfile.TemporaryDirectory() as td:
        eq = [100.0, 101.0, 100.5, 102.0, 103.0, 102.5, 104.0, 103.0, 105.0, 106.0,
              105.5, 107.0, 106.0, 108.0, 109.0, 108.5, 110.0, 109.0, 111.0, 112.0, 113.0]
        tr = [{"ts_code": "X", "side": "buy", "qty": 10, "price": 10.0, "fee": 1.0,
               "date": "2024-01-02", "pnl": None},
              {"ts_code": "X", "side": "sell", "qty": 10, "price": 11.0, "fee": 1.0,
               "date": "2024-01-10", "pnl": 9.0}]
        run = _mk_run(os.path.join(td, "c1"), eq, tr)
        rc, out = _cli(["verify", "metrics", "--run", run, "--json"])
        env = json.loads(out)
        ok("verify metrics --json：rc=0 + schema=1 + ok + kind",
           rc == 0 and env["schema"] == 1 and env["ok"] and env["data"]["kind"] == "metrics", out[:160])
        rc2, out2 = _cli(["verify", "metrics", "--run", run])
        ok("人读视图含命令头与关键指标",
           rc2 == 0 and "verify metrics" in out2 and "几何年化" in out2 and "盈亏比" in out2, out2[:200])
        rc3, out3 = _cli(["verify", "significance", "--run", run, "--n-perm", "200",
                          "--n-boot", "200", "--json"])
        ok("verify significance --json 端到端", rc3 == 0 and json.loads(out3)["data"]["kind"] == "significance",
           out3[:160])
        rc4, out4 = _cli(["verify", "regret", "--run", run, "--json"])
        ok("verify regret --json 端到端", rc4 == 0 and json.loads(out4)["data"]["kind"] == "regret", out4[:160])
        rc5, out5 = _cli(["verify", "turnover", "--run", run, "--json"])
        ok("verify turnover --json 端到端", rc5 == 0 and json.loads(out5)["data"]["kind"] == "turnover", out5[:160])
        rc6, out6 = _cli(["verify", "all", "--run", run, "--n-perm", "200", "--n-boot", "200", "--json"])
        d6 = json.loads(out6)["data"]
        ok("verify all 四块齐全", rc6 == 0 and all(k in d6 for k in
                                                ("metrics", "significance", "regret", "turnover")), sorted(d6))
        rc7, _ = _cli(["verify", "metrics"])
        ok("缺 --run ⇒ rc=2（bad_args）", rc7 == 2, rc7)
        rc8, _ = _cli(["verify", "nope", "--run", run])
        ok("未知子命令 ⇒ rc=2", rc8 == 2, rc8)
        rc9, _ = _cli(["verify", "metrics", "--run", run, "--bogus"])
        ok("未知参数 ⇒ rc=2", rc9 == 2, rc9)
        rc10, _ = _cli(["verify", "--self-test"])
        ok("--self-test ⇒ rc=0", rc10 == 0, rc10)
        rc11, out11 = _cli(["verify", "metrics", "--run", os.path.join(td, "nope"), "--json"])
        ok("run 目录不存在 ⇒ rc=2 + bad_args",
           rc11 == 2 and json.loads(out11)["error"]["code"] == "bad_args", out11[:160])

    # ---------------------------------------------------------------- [repro]
    # 🔴 DEF-20261022-07（2026-10-22，medium）：`decisions_final.parquet` 的 **sha256 不能作
    # 回归判据** —— 同代码同输入两跑，frac 列差 1433 行 / 最大 7.105e-15（≈1 ULP），两个文件
    # sha 不同（而 bars_source.sha256 完全相同）。任何"比 decisions sha"的对拍都会结构性假红。
    # 判据（本段）：① 同代码同输入的"另一跑"（frac 差 1 ULP）⇒ repro PASS 而 sha **不同**；
    # ② 人为改一条决策（frac +1e-6）⇒ repro FAIL（**不是恒绿**）；③ CLI rc 与人读视图。
    # ⚠️ 本段进 test_verify.py（而不是只留在 `verify --self-test`）：后者**不在门禁触发点**上
    #    （run_all 只跑本套件），"自检没人跑"是本仓栽过四次的坑。
    print("[repro] 决策等价判据（DEF-20261022-07：FP 抖动下 sha 假红、真改动要红）")
    import duckdb as _dq
    import pandas as _pd

    def _wdec(p: str, rows: list) -> str:
        _c = _dq.connect()
        try:
            _c.register("d", _pd.DataFrame(rows, columns=["ts_code", "time", "action",
                                                          "qty", "note", "frac"]))
            _c.execute(f"COPY (SELECT * FROM d) TO '{p}' (FORMAT PARQUET)")
        finally:
            _c.close()
        return p

    with tempfile.TemporaryDirectory() as td:
        _base = [("BTCUSDT", "2024-02-01 00:00:00", "buy", None, "sig:open", 0.5),
                 ("BTCUSDT", "2024-02-02 00:00:00", "sell", None, "sig:close", 0.5),
                 ("ETHUSDT", "2024-02-01 00:00:00", "buy", None, "sig:open", 0.25)]
        _ra, _rb, _rc = (os.path.join(td, n) for n in ("a.parquet", "b.parquet", "c.parquet"))
        _wdec(_ra, _base)
        # ① 另一跑：结构全等，frac 差 1 ULP（实测形态）
        _wdec(_rb, [(_c0, _t0, _a0, _q0, _n0,
                     (_f0 if i != 1 else _f0 + 7.105427357601002e-15))
                    for i, (_c0, _t0, _a0, _q0, _n0, _f0) in enumerate(_base)])
        _r1 = V.repro(_ra, _rb)
        ok("① 同代码同输入两跑（frac 差 1 ULP）⇒ repro PASS", _r1["verdict"] == "pass", str(_r1["frac"]))
        ok("① 同一对文件 sha256 **不同**（证明 sha 判据抓不到 FP 抖动）",
           _r1["sha256"]["equal"] is False, _r1["sha256"]["equal"])
        ok("① 如实报出原始逐位差异行数与量级（判读用，不进判据）",
           _r1["frac"]["raw_diff_rows"] == 1 and 0 < _r1["frac"]["max_abs_diff"] < 1e-12, _r1["frac"])
        # ② 人为改一条决策 ⇒ FAIL
        _wdec(_rc, [_base[0], _base[1], ("ETHUSDT", "2024-02-01 00:00:00", "buy", None,
                                         "sig:open", 0.25 + 1e-6)])
        _r2 = V.repro(_ra, _rc)
        ok("② 改一条 frac（+1e-6）⇒ repro FAIL（不是恒绿）",
           _r2["verdict"] == "fail" and _r2["frac"]["equal"] is False
           and abs(_r2["frac"]["max_abs_diff"] - 1e-6) < 1e-12, _r2["frac"])
        # ②b 改一条 qty（结构列）⇒ FAIL
        _rd2 = os.path.join(td, "d.parquet")
        _wdec(_rd2, [(_base[0][0], _base[0][1], _base[0][2], 100, "sig:open", 0.5)] + _base[1:])
        _r3 = V.repro(_ra, _rd2)
        ok("②b 改一条 qty ⇒ FAIL（结构多重集不等）",
           _r3["verdict"] == "fail" and _r3["structure"]["only_in_a"] == 1
           and _r3["structure"]["only_in_b"] == 1, _r3["structure"])
        # ③ CLI：PASS→rc0 / FAIL→rc1 / 缺参数→rc2 / envelope 与人读
        rc_a, out_a = _cli(["verify", "repro", "--run-a", _ra, "--run-b", _rb, "--json"])
        env_a = json.loads(out_a)
        ok("③ CLI repro PASS ⇒ rc=0 + envelope + kind=repro",
           rc_a == 0 and env_a["schema"] == 1 and env_a["ok"]
           and env_a["data"]["verdict"] == "pass" and env_a["data"]["kind"] == "repro", out_a[:160])
        rc_b, out_b = _cli(["verify", "repro", "--run-a", _ra, "--run-b", _rc, "--json"])
        ok("③ CLI repro FAIL ⇒ rc=1（--json 与人读同码，CI 可分流）",
           rc_b == 1 and json.loads(out_b)["data"]["verdict"] == "fail", (rc_b, out_b[:120]))
        rc_c, out_c = _cli(["verify", "repro", "--run-a", _ra, "--run-b", _rb])
        ok("③ 人读视图含判据与 sha 对照（「sha 不同」不再等于「行为变了」）",
           rc_c == 0 and "结构多重集" in out_c and "sha256" in out_c and "PASS" in out_c, out_c[:240])
        rc_d, _ = _cli(["verify", "repro", "--run-a", _ra, "--json"])
        ok("③ 缺 --run-b ⇒ rc=2", rc_d == 2, rc_d)
        rc_e, out_e = _cli(["verify", "repro", "--run-a", os.path.join(td, "nope"),
                            "--run-b", _rb, "--json"])
        ok("③ 路径不存在 ⇒ rc=2 + bad_args（不是 rc=3）",
           rc_e == 2 and json.loads(out_e)["error"]["code"] == "bad_args", out_e[:160])
        # ④ run 目录形态（给目录 = 取 decisions_final.parquet）
        _d1, _d2 = os.path.join(td, "runA"), os.path.join(td, "runB")
        os.makedirs(_d1, exist_ok=True)
        os.makedirs(_d2, exist_ok=True)
        _wdec(os.path.join(_d1, "decisions_final.parquet"), _base)
        _wdec(os.path.join(_d2, "decisions_final.parquet"), _base)
        ok("④ 给 run 目录也对（自动取 decisions_final.parquet）",
           V.repro(_d1, _d2)["verdict"] == "pass")

    print("[7] 真实 run 交叉核对（产物区必须有带成交的 run —— 缺则 FAIL，D2 口径）")
    # 2026-10-21（D2）：原实现是 `if cand: … else: print("[SKIP] 产物区无带成交的 run")`
    # + 外层 `except Exception: print("[SKIP] 真实 run 核对跳过：…")`
    # ⇒ 两种完全不同的情形（① 真的没有产物；② **本判据自身的代码缺陷**）都被降级成
    # SKIP 且 rc 不变 ⇒ 「重算指标 == 引擎 perf」这条**唯一与引擎对账**的判据可以永久不执行。
    # 现口径：没有候选 run ⇒ 硬失败；读产物时的 IO/JSON 错误**逐 run 报**（不吞整段），
    # 代码缺陷一律往上抛（rc≠0），不许再被 SKIP 吃掉。
    import glob
    runs = [r for r in glob.glob(r"E:\A-data\报告\回测\*\*\\")
            if os.path.exists(os.path.join(r, "metrics.json"))]
    cand = None
    for r in sorted(runs, reverse=True):
        try:
            with open(os.path.join(r, "metrics.json"), encoding="utf-8") as f:
                mj = json.load(f)
        except (OSError, ValueError) as e:            # 坏产物 ≠ 判据缺陷：逐 run 报后继续找
            print(f"      ⚠ 跳过读不出来的 run：{r}（{type(e).__name__}: {e}）")
            continue
        if (mj.get("stats") or {}).get("trades"):
            cand = (r, mj)
            break
    if not cand:
        ok("产物区有带成交的 run（真实 run 与引擎 perf 对账的前提）", False,
           f"在 {len(runs)} 个 metrics.json 里没找到带成交的 run —— "
           f"先跑一次 `python -m strategy backtest …`（或从备份恢复 报告\\回测\\）；"
           f"这是**判据未执行**，不是通过")
    else:
        r, mj = cand
        m = V.ext_metrics(r)
        perf = mj.get("perf") or {}
        ok("真实 run：重算总收益 == 引擎 perf.total_return（1e-9）",
           abs(m["return"]["total_return"] - float(perf.get("total_return", 0))) < 1e-9,
           f"{m['return']['total_return']} vs {perf.get('total_return')}")
        ok("真实 run：重算最大回撤 == 引擎 perf.max_drawdown（1e-9）",
           abs(m["return"]["max_drawdown"] - float(perf.get("max_drawdown", 0))) < 1e-9,
           f"{m['return']['max_drawdown']} vs {perf.get('max_drawdown')}")
        ok("真实 run：年化日数取引擎自报", m["annual_days"] == float(perf.get("annual_days", 244)),
           m["annual_days"])

    print("\n结果：PASS=" + str(PASS) + " FAIL=" + str(FAIL) + " SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
