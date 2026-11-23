# -*- coding: utf-8 -*-
r"""apps/live 测试总入口（照 apps/strategy/tests/run_all.py 的形态：退出码可作门禁）。

    python tests\run_all.py            # 快档（台账/报告/口径，秒级）
    python tests\run_all.py --full     # 加需要 lake 的用例（物化 bars，约 10-20s）

判据不是"跑通"，是**对拍**：
  · t_parity_candidates：live 的候选清单 == 策略层**另一条实现路径**（runner.run 的 pandas 边沿）
    的同日 buy 边沿 —— 两条实现（SQL lag vs groupby shift）必须逐条一致；
  · t_advice_overdue：策略 manage 对**实盘台账**的出场计划必须能判出"计划已过期"；
  · t_late_fills：晚于目标日的成交不得计入当日权益/持仓（否则权益失真）；
  · t_quote_snapshot_units：实时快照的**单位（股/元）+ 非当天 fail-closed** 判据（2026-10-12 快照通道）；
  · t_pool_scope_daily：pool scope 必须是**当日成分**（区间并集曾让盘中成分闸失效 —— 2026-10-12 修）。
  · t_usage_help / t_strategy_alias_failclosed / t_output_hardened / t_inject_parity_etf：
    2026-10-13 生产模式会话缺陷单的四条回归（帮助可达 / 账户别名 fail-closed / 非 GBK 字符不崩 /
    **跨策略**注入 —— 指标集不再写死）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent                 # apps\live（包目录）
sys.path.insert(0, str(APP.parent))   # 让 import live 成立（包目录的父目录入路径）

# 🔴 与 `scripts\v2\质检\门禁.py` 同款兜底（2026-10-21）：本文件打印 `✓`/`✗`，而 Windows
# 管道/重定向下 Python 默认 stdout 是 **GBK** ⇒ `UnicodeEncodeError`、rc=1 —— 用例全绿却报红
# （门禁域已钉 PYTHONIOENCODING=utf-8，但**人手动跑**时没有，会误判成"测试挂了"）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

def _safe_tmp_root() -> str:
    """临时根：一律 `<仓根>\\_state\\tmp`（2026-10-22）。

    理由同 `apps\\strategy\\tests\\run_all.py`：① 本机受限会话下 `%TEMP%` 不可写 ⇒
    CPython `tempfile` 候选表最后一项是 **cwd**（"As a last resort, the current
    directory."）⇒ `mkdtemp(prefix="live_test_")` 曾把临时台账建到 `apps\\live_test__*`；
    ② 本进程能写 %TEMP% 时**子进程未必能**（Rust/CLI 子进程建子目录被拒，实测
    `创建状态目录失败 …: 拒绝访问 (os error 5)`）⇒ 只探父进程可写不够。
    """
    root = HERE.parents[2]                       # E:\A-data
    d = root / "_state" / "tmp"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / f".w_probe_{os.getpid()}").write_bytes(b"x")
        (d / f".w_probe_{os.getpid()}").unlink()
        return str(d)
    except OSError:
        return tempfile.gettempdir()


_TMP = tempfile.mkdtemp(prefix="live_test_", dir=_safe_tmp_root())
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
def t_quote_snapshot_units():
    """实时快照一拍：**通道口径 → live bar** 的离线判据（假取数注入，不联网）。

    覆盖本轮（2026-10-12）实测确定下来的三件事：
      ① 单位：腾讯给"手/万元" ⇒ 本仓"股/元"（vol×100、amount×1e4，落盘/注入都不再换算）；
      ② 停牌（price<=0）不算数据 ⇒ 进 missing，而不是造 0 价 bar；
      ③ **非当天必须 fail-closed**（历史日不许拿快照顶替正式口径）。
    """
    import datetime as _dt
    from live import quotes
    seen = {}

    def fake_fetch(codes, **kw):
        seen.update(kw)
        return {"source": "tencent",
                "bars": {"600000.SH": {"raw_open": 9.59, "raw_high": 9.70, "raw_low": 9.55,
                                       "raw_close": 9.66, "last_close": 9.54,
                                       "vol": 63038300.0, "amount": 609090000.0,
                                       "quote_ts": "20261012145042", "source": "tencent"}},
                "missing": ["000001.SZ"], "errors": {"000001.SZ": "tencent: 无该码返回"},
                "coverage": 0.5, "requests": 1, "as_of": "1450",
                "ts": "20261012145042", "batch": 80}

    d8 = _dt.date.today().strftime("%Y%m%d")
    real = quotes._fetcher
    quotes._fetcher = lambda: fake_fetch
    try:
        res = quotes.fetch_day_bars(["600000.SH", "000001.SZ"], d8)
    finally:
        quotes._fetcher = real
    b = res["bars"]["600000.SH"]
    assert b["vol"] == 63038300.0 and b["amount"] == 609090000.0, b      # 股 / 元
    assert res["partial"] is True and res["as_of"] == "1450", res        # 盘中口径
    assert res["missing"] == ["000001.SZ"] and res["errors"], res
    assert seen.get("batch") == 80, seen
    try:
        quotes.fetch_day_bars(["600000.SH"], "20200101")
        raise AssertionError("历史日没被拒 —— 快照只有当天，必须 fail-closed")
    except ValueError as e:
        assert "当天" in str(e), e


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
def t_news_digest():
    """消息面消费：**两级关联口径** + **不猜**（文本命中只作提示）+ 无数据不抛。

    为什么单列：`live news` 的价值全在"关联口径可信" ——
    把"文本命中"当成"精确相关"会让 Agent 把**未证实**的消息当事实用。
    """
    from live import news

    # ① 无数据路径：查一个不可能有事实层的天数 ⇒ 返回空表 + 明确 error（**不抛**）
    df = news.load(days=1)
    assert hasattr(df, "columns"), "load 必须返回 DataFrame"
    for c in ("ts", "source", "title", "symbols"):
        assert c in df.columns, f"事实层列契约缺 {c}"

    d = news.digest(days=1)
    if not d.get("ok"):
        # 无事实层（没跑过快讯日更）⇒ 必须给修法提示，而不是静默空
        assert d.get("hint"), "无数据时必须给 hint（怎么补）"
        print(f"    （跳过真库部分：{d.get('note')}）")
        return
    for k in ("n_total", "by_source", "hit_exact", "hit_text", "other", "ts_min", "ts_max"):
        assert k in d, f"结构缺 {k}"
    assert d["n_total"] == len(d["hit_exact"]) + len(d["hit_text"]) + len(d["other"]) \
        or d["n_total"] >= len(d["hit_exact"]) + len(d["hit_text"]) + len(d["other"]), \
        "总数与三类之和不一致"
    # ② 两级关联：给一个不存在的 code ⇒ 不应有精确命中；文本级必须标 level='text'
    d2 = news.digest(days=1, codes=["999999.SZ"])
    assert not d2["hit_exact"], "不存在的 code 不该有精确命中"
    for x in d2["hit_text"]:
        assert x["level"] == "text", "文本命中必须标 level=text"
    for x in d2["hit_exact"]:
        assert x["level"] == "exact", "精确命中必须标 level=exact"

    # ③ render 必须把"文本命中"显式标为**未证实**（否则 Agent 会当事实用）
    txt = news.render(d2)
    assert "可能相关" in txt and "未证实" in txt, \
        "render 必须把文本命中标为『可能相关/未证实』"
    assert "精确相关" in txt, "render 必须区分精确与文本两级"


@case
def t_market_snapshot():
    """市场状态一站式：**判读阈值**（纯函数）+ **水位一致性**（修过的假告警回归）。

    为什么单列：`live market` 的存在理由是"**一次给全**，替代 26 次逐项探查"
    （2026-10-13 实测：生产模式那一轮 469.5s ⇒ 本命令 1.1s）。它的价值全在**口径正确**：
    阈值写错 ⇒ 判读误导；水位比错 ⇒ 假告警刷屏（真踩过）。
    连库部分不可用时只跑纯函数部分（判读与水位口径是纯逻辑，不该依赖库可用性）。
    """
    from live import market

    # ① 判读阈值（改阈值即红）
    R = market._regime
    assert R({"up_ratio": 90, "median_pct": 1.0}, {})["breadth_band"] == "普涨"
    assert R({"up_ratio": 70, "median_pct": 0.5}, {})["breadth_band"] == "偏强"
    assert R({"up_ratio": 50, "median_pct": 0.0}, {})["breadth_band"] == "分化"
    assert R({"up_ratio": 30, "median_pct": -1.0}, {})["breadth_band"] == "偏弱"
    assert R({"up_ratio": 10, "median_pct": -3.0}, {})["breadth_band"] == "普跌"
    assert R({"up_ratio": 50, "median_pct": 0.0}, {"amount_ratio_vs5": 1.5})["volume_band"] == "放量"
    assert R({"up_ratio": 50, "median_pct": 0.0}, {"amount_ratio_vs5": 0.5})["volume_band"] == "缩量"
    assert R({"up_ratio": 50, "median_pct": 0.0}, {"amount_ratio_vs5": 1.0})["volume_band"] == "平量"
    # 量价背离（涨家数多但中位为负 / 反之）—— 少数权重股拉指数的识别
    assert R({"up_ratio": 70, "median_pct": -0.5}, {})["diverge"] is not None
    assert R({"up_ratio": 30, "median_pct": 0.5}, {})["diverge"] is not None
    assert R({"up_ratio": 70, "median_pct": 0.5}, {})["diverge"] is None

    # ② 真库（无 lake 则只跑上面）
    try:
        m = market.snapshot()
    except Exception as e:                                   # noqa: BLE001
        print(f"    （跳过连库部分：{type(e).__name__}: {str(e)[:60]}）")
        return
    if not m.get("ok"):
        print(f"    （跳过连库部分：{m.get('note') or m.get('error')}）")
        return
    for k in ("watermark", "breadth", "indices", "sectors", "money", "margin", "regime"):
        assert k in m, f"结构缺 {k}"
    assert len(m["indices"]) >= 19, f"指数应 ≥19 只，实得 {len(m['indices'])}"
    assert m["breadth"]["n"] > 3000, f"宽度样本太少：{m['breadth']['n']}"
    assert m["breadth"]["up"] + m["breadth"]["dn"] + m["breadth"]["flat"] <= m["breadth"]["n"]

    # ③ **水位一致性回归**：曾拿 ISO 与紧凑格式比 ⇒ **每层都报"落后"**（假告警刷屏，2026-10-13 修）
    day_iso = f"{m['as_of'][:4]}-{m['as_of'][4:6]}-{m['as_of'][6:8]}"
    for k, v in m["watermark"].items():
        if not v:
            continue
        if v == day_iso:
            assert k not in m["stale_layers"], \
                f"{k} 与基准日相同却被报『落后』（假告警回归）"
        else:
            assert k in m["stale_layers"], f"{k}={v} 落后于 {day_iso} 却没报"


def _cli_run(argv):
    """跑一次 CLI，收集 stdout（**只用于测试**；不要拿它做跨用例的全局状态）。"""
    import contextlib
    import io
    from live import cli
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def _cli_run_se(argv):
    """跑 CLI，同时**把 stderr 收进返回值**（故意打出来的 traceback 不该污染域输出）。

    为什么（2026-11-16 实测）：`t_stale_guard` / `t_frozen_no_pollution` 故意让
    `feeds.materialize` 抛错来验证 fail-closed，CLI 顶层的 `traceback.print_exc()` 会把
    50 行 traceback 打到 stderr。门禁 `scan_conclusion()` 只读**合并输出的最后 60 行**
    ⇒ 这些行把 stdout 末尾的 `==> PASS 37 / FAIL 0` 顶出窗口，
    **判读列印的是 `RuntimeError: materialize reached`**（域是绿的，但读数误导后续排查）。
    收进返回值后既能让用例断言"traceback 真的打出来了"（失败可见性），又保住结论行。
    """
    import contextlib
    import io
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc, out = _cli_run(argv)
    return rc, out, err.getvalue()


def _drop_books(*names: str) -> None:
    """从**测试台账**里删掉若干账户（只用于测试隔离；不碰真实台账 —— 本模块开头已把
    `LIVE_DATA` 指到临时目录）。

    为什么要这个：`t_daily_guard` 走的是 `cmd_daily --force` ⇒ `_run_all` 会遍历
    **台账里的全部账户**。而 `t_account_provenance`（`t9`）故意注册了一个**不存在的**
    策略文件路径（`E:\\x\\b2_lowvol.py`，为的是验证"账户记住了怎么建的"）⇒ 前者会撞上它、
    报 `BadArgs: 读取策略失败`。这是**用例互相污染**（结果取决于执行顺序），
    2026-10-18 实测暴露（此前 live 整体不可导入，这套件根本跑不起来，所以没被看见）。
    """
    con = store.connect()
    try:
        for n in names:
            con.execute("DELETE FROM accounts WHERE strategy = ?", [n])
    finally:
        con.close()


@contextmanager
def _isolated_ledger():
    """上下文：把台账路径整体切到一个**全新临时库**（用例自足，不依赖同批用例建的账户）。

    为什么需要（2026-11-16 实测）：`_run_all` 遍历**台账里的全部账户**，而本文件多个用例
    故意建了「不是策略名」的账户（`t_ud` / `t_ud2` / `sf` / `t1` / `bk1` …，见各处
    `store.ensure_account`）。在**共享**临时台账上跑 `_run_all` ⇒ 这些账户逐个在
    `apps\\live\\cli.py:892` → `config.resolve_strategy` 抛
    `FileNotFoundError: 策略不存在：t_ud2`；`_run_all` 虽已按 C3 逐账本吞掉异常
    （不中断整轮），但后果有毒：
      ① stderr 被 164 行 traceback 灌满（真正的失败读数被埋）；
      ② 门禁 `scan_conclusion()` 只看**合并输出的最后 60 行**，stdout 末尾的
         `==> PASS 36 / FAIL 1` 早被顶出窗口 ⇒ **域红摘要指向一条无害的噪音**
         （2026-11-16 03:30 门禁现场红文本 = `FileNotFoundError: 策略不存在：t_ud2`，
         而真正的红是另一条用例的断言失败 —— 实测复现见
         `工作区\\实盘测试自足_20261116\\`）。

    做法：只改 `config` 的**路径常量**（`store.connect()` / `config.load_registry()` 都在
    调用时读它们，无缓存），退出时原样还原并删目录。**不碰真实台账**（进程级 `LIVE_DATA`
    本来已指向临时根，这里只是再切一层，连"同批其它用例的账户"都不共享）。
    """
    d = Path(tempfile.mkdtemp(prefix="live_test_ledger_", dir=_safe_tmp_root()))
    keys = ("DATA_DIR", "DB_PATH", "REGISTRY", "REPORT_DIR", "WORK_DIR", "STATE_DIR")
    saved = {k: getattr(config, k) for k in keys}
    try:
        config.DATA_DIR = d
        config.DB_PATH = d / "live.duckdb"
        config.REGISTRY = d / "registry.json"
        config.REPORT_DIR = d / "reports"
        config.WORK_DIR = d / "work"
        config.STATE_DIR = d / "state"
        yield d
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
        shutil.rmtree(d, ignore_errors=True)


def _window_days(*dates8: str) -> int:
    """信号回看窗口 `--days`：按**本次夹具里最早的信号日**算，别吃缺省 90 天。

    为什么（2026-11-16 实测红线）：`store.all_signals()` 的 `days` 锚在
    `datetime.date.today()`（SQL: `date >= today - days`），而本文件的夹具日期是**写死**的
    （2026-08-17 / 2026-08-28 …）⇒ 随墙钟推进，夹具会被推出 90 天窗口、用例在某天之后
    **无故变红**：
      · 实测 2026-11-16：`t_signals_freshness` 红（2026-08-17 距今天恰好 91 天，
        `n_total=2` 少了 603766.SH），11-15 还是绿的；
      · `t_calendar_anchored_freshness` 的 2026-08-28 会在 2026-11-26 之后同样掉出窗口。
    本函数把窗口按**最老夹具日**算（≥ 缺省 90 天）⇒ 用例只随夹具变，不随"今天"变。
    """
    import datetime as _dt
    oldest = min(_dt.date(int(d[:4]), int(d[4:6]), int(d[6:8])) for d in dates8)
    return max(90, (_dt.date.today() - oldest).days + 7)


@case
def t_daily_guard():
    """daily 的"日更未完成"守门：水位 < 日历应到日 ⇒ **rc=1 停手**（自动化不许静默用旧数据）。

    （2026-10-21 C1 起判据锚在交易日历：`lag = 水位落后应到日的交易日数 > 0` ⇒ stale；
    同一判据已下沉 `_stale_guard` 给 `run` 共用，见 `t_run_stale_guard`。）

    2026-10-18 修（用例隔离）：本用例会触发 `_run_all`（遍历全部账户），因此**必须让台账干净** ——
    先把其它用例留下的"故意坏掉的账户"清掉，跑完再复原，否则结果取决于执行顺序。
    """
    from live import cli as live_cli, feeds as _feeds
    _stale_books = ("t9", "t_fz")            # 别的用例故意造过的"不可加载"账户
    _drop_books(*_stale_books)
    real = _feeds.latest_trade_day
    real_all = live_cli._run_all            # ⚠️ 必须存原函数再还原：`del` 会把模块属性删掉（其它用例还要用）
    _feeds.latest_trade_day = lambda: "20200101"          # 明显早于今天（工作日）
    try:
        rc = live_cli.cmd_daily({"--json": True}, True)
        assert rc == 1, f"守门没拦：rc={rc}"
        live_cli._run_all = lambda opts, as_json: (0, [{"book": "x", "ok": True}])
        rc2 = live_cli.cmd_daily({"--json": True, "--force": True}, True)
        assert rc2 == 0, f"--force 应越过守门：rc={rc2}"
    finally:
        _feeds.latest_trade_day = real
        live_cli._run_all = real_all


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
    """盘中判据：**快照时间戳 < 15:00 ⇒ partial**（预演口径必须显式声明）—— 离线判据，不联网。"""
    import datetime as _dt
    from live import quotes
    d8 = _dt.date.today().strftime("%Y%m%d")

    def mk(as_of):
        def f(codes, **kw):
            return {"source": "tencent",
                    "bars": {c: {"raw_open": 1.0, "raw_high": 1.2, "raw_low": 0.9,
                                 "raw_close": 1.1, "last_close": 1.0, "vol": 100.0,
                                 "amount": 110.0, "quote_ts": f"{d8}{as_of}00",
                                 "source": "tencent"} for c in codes},
                    "missing": [], "errors": {}, "coverage": 1.0, "requests": 1,
                    "as_of": as_of, "ts": f"{d8}{as_of}00", "batch": 80}
        return f

    real = quotes._fetcher
    try:
        quotes._fetcher = lambda: mk("1000")
        r1 = quotes.fetch_day_bars(["000001.SZ"], d8)
        assert r1["partial"] is True and r1["as_of"] == "1000", r1
        quotes._fetcher = lambda: mk("1500")
        r2 = quotes.fetch_day_bars(["000001.SZ"], d8)
        assert r2["partial"] is False and r2["as_of"] == "1500", r2
    finally:
        quotes._fetcher = real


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
    # 成分闸必须真的被施加：当天全部物化码里只有一部分是成分（2026-09-08：454/995）
    assert inj["n_not_in_universe"] > 0, ("注入行没有非成分 —— 说明 in_universe 被整片标 TRUE", inj)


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


# ---------------------------------------------------------------- 2026-10-13 缺陷修复回归

@case
def t_usage_help():
    """`live <命令> -h/--help` 必须可用且 **rc=0**（缺陷单 ③，2026-10-13）。

    修前：`run --help` / `-h` 都报 `[bad_args] 未知参数 --help（-h 看用法）` —— 提示让人用 `-h`，
    而 `-h` 本身不被接受（自相矛盾），Agent 只能从技能文档反推旗标。
    另钉一条：用法表里出现的旗标必须是本 CLI **真正接受**的（`_VALUE_FLAGS ∪ _BOOL_FLAGS`），
    防"文档编出不存在的旗标"。
    """
    import contextlib
    import io
    import re
    from live import cli
    for cmd in ("run", "positions", "market", "buy", "watch"):
        for flag in ("-h", "--help"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try:
                    cli.parse([cmd, flag])
                except SystemExit as e:
                    assert e.code == 0, f"{cmd} {flag} 退出码 {e.code}（应为 0）"
                else:
                    raise AssertionError(f"{cmd} {flag} 未打印用法并退出 0")
            assert f"python -m live {cmd}" in buf.getvalue(), (cmd, flag)
    known = set(cli._VALUE_FLAGS) | set(cli._BOOL_FLAGS)
    for cmd, (_head, flags) in cli._USAGE.items():
        for f in re.findall(r"--[a-z-]+", flags):
            assert f in known, f"用法表 {cmd} 里的旗标 {f} 不是本 CLI 的旗标"


@case
def t_strategy_alias_failclosed():
    """`--strategy <账户名>` 不得**静默落到别的账本**（缺陷单 ②，2026-10-13）。

    修前形态（真注册表）：`b2_csi800` 是账户别名，指向 b2_lowvol 的冻结副本 ⇒
    `--strategy b2_csi800` 不报错、实际跑成 **b2_lowvol** 账本（报告也写进 b2_lowvol 目录），
    `runs.account` 也是 b2_lowvol ⇒ 决策依据错账本（违反"不许静默降级"）。
    判据：① 无 `--account` ⇒ **rc=2**；② 给了 `--account` ⇒ 放行且账本 = 点名值；
    ③ 正常裸名 / 文件路径**不受影响**（不得误伤）。
    """
    import contextlib
    import io
    from live import cli
    other = config.STRATEGY_EXAMPLES / "macd_csi1000.py"      # name 与别名不同的另一个策略
    reg = config.load_registry()
    reg["alias_acct"] = str(other)
    config.save_registry(reg)
    store.ensure_account("alias_acct", 100000.0)
    store.ensure_account("b2_lowvol", 100000.0)      # 正常裸名解析出的默认账本（账户 = 策略名）

    def _rc(argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.main(argv)

    assert _rc(["positions", "--strategy", "alias_acct", "--json"]) == 2, \
        "账户别名未被拒 ⇒ 静默落到别的账本"
    assert _rc(["positions", "--strategy", "alias_acct", "--account", "alias_acct", "--json"]) == 0
    assert _rc(["positions", "--strategy", "b2_lowvol", "--json"]) == 0, "正常裸名被误伤"
    assert _rc(["positions", "--strategy", str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"),
                "--json"]) == 0, "文件路径被误伤"


@case
def t_output_hardened():
    """输出必须扛得住**非 GBK 字符**（2026-10-13 实测缺陷）。

    中文 Windows 控制台（cp936）下，fail 消息里的 `⇒`/`⚠` 会让 `print` 抛 `UnicodeEncodeError`
    ⇒ 消息丢失 **且退出码从 2 变 1**（`_fail` 二次崩溃，实测于 `positions --strategy b2_csi800`）。
    加固后不可编码字符降级为 `?`，**不抛**。
    """
    from live import cli
    cli._harden_output()
    sys.stderr.write("hardened-check: ⇒ ⚠ ≥ ≤\n")
    sys.stderr.flush()


@case
def t_inject_parity_etf():
    """**跨策略**注入对拍：ETF 策略（指标集与 B2 完全不同）必须能走实时通道（缺陷单 ①）。

    修前：`inject_day` 把 ind 列**写死**成 B2 的 `ma5..atr_14` ⇒ ETF（ma20/ma60/ma120/mom250/
    amt20/mom12_1/…）在 COPY 处 `BinderException` → rc=3，`run --all --realtime` 整体不可用。
    判据三条：
      ① 注入不崩，且当日 ind 行**列集合 == 策略 ind 快照 schema**（不再是 B2 的列集）；
      ② 当日行由策略 `fin_sql` 现算 ⇒ `reused_cols` 为空（没有"沿用上一日"的列）；
      ③ 注入后当日 **signal=1 集合 == 正式口径**（预演 = 正式）。
    """
    from strategy.loader import load
    from live import realtime as rt
    import duckdb
    strat = load(str(config.STRATEGY_EXAMPLES / "etf_asset_trend.py"))
    full = feeds.materialize(strat, "20261012", work_dir=Path(_TMP) / "work_etf_full")
    con = duckdb.connect(":memory:")
    days = [r[0] for r in con.execute(
        f"SELECT DISTINCT strftime(time, '%Y-%m-%d') FROM read_parquet('{full['bars']}') "
        f"ORDER BY 1").fetchall()]
    target, prev = days[-1], days[-2]
    snap = con.execute(f"""
        SELECT ts_code, raw_open, raw_high, raw_low, raw_close, CAST(vol AS BIGINT) AS vol, amount
        FROM read_parquet('{full["bars"]}') WHERE strftime(time, '%Y-%m-%d') = '{target}'""").df()
    pool = set(con.execute(f"""
        SELECT ts_code FROM read_parquet('{full["bars"]}')
        WHERE strftime(time, '%Y-%m-%d') = '{target}' AND in_universe""").df()["ts_code"])
    ind_cols = [r[0] for r in con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{full['ind']}')").fetchall()]
    con.close()
    assert ind_cols and "ma5" not in ind_cols, f"ETF 的 ind 列集不该含 B2 列：{ind_cols}"

    def _signal_on(decisions: str) -> set:
        con2 = duckdb.connect(":memory:")
        try:
            df = con2.execute(
                f"SELECT ts_code FROM read_parquet('{decisions}') "
                f"WHERE strftime(time,'%Y%m%d')='{target.replace('-', '')}' AND signal = 1").df()
            return set(df["ts_code"])
        finally:
            con2.close()

    scan_full = sig_mod.run_signal_scan(strat, full["bars"], full["ind_sql"], Path(_TMP) / "sig_etf_full")
    official = _signal_on(scan_full["decisions"])
    assert len(official) >= 5, f"该日正式口径 signal=1 只有 {len(official)} 只 —— 对拍日期选错"
    base = feeds.materialize(strat, prev.replace("-", ""), work_dir=Path(_TMP) / "work_etf_prev")
    inj = rt.inject_day(base["bars"], base["ind"], snap, Path(_TMP) / "work_etf_inj",
                        target.replace("-", ""), pool_codes=pool,
                        strat=strat, ind_sql=full["ind_sql"])
    con3 = duckdb.connect(":memory:")
    try:
        got_cols = [r[0] for r in con3.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{inj['ind']}')").fetchall()]
    finally:
        con3.close()
    assert got_cols == ind_cols, f"注入后 ind 列集漂移：{got_cols} != {ind_cols}"
    assert inj["n_ind"] > 0, inj
    assert not inj["reused_cols"], f"仍有用例沿用上一交易日的列：{inj['reused_cols']}"
    scan_inj = sig_mod.run_signal_scan(strat, inj["bars"], full["ind_sql"], Path(_TMP) / "sig_etf_inj")
    got = _signal_on(scan_inj["decisions"])
    assert got == official, f"注入 {sorted(got)} != 正式 {sorted(official)}"


@case
def t_report_unheld_hint():
    """报告必须显式写出"**策略目标持有、而台账未持有**"的差额（2026-10-13 加）。

    背景：live 的候选只从 0→1 边沿产生 ⇒ "账本空仓而策略目标持有 N 只"时报告原先只写"0 候选"，
    读起来像"今天没事做"（生产模式会话实测：ETF 目标持有 8 只、边沿发生在账本上线之前）。
    判据：差额非空 ⇒ 正文出现差额标的；差额为空 ⇒ **不出现**（不许无条件加噪音）。
    """
    payload = {
        "strategy": "x", "book": "x", "date": "20261013",
        "account": {"name": "x", "initial_capital": 100000.0},
        "generated_at": "t", "seconds": 0.1, "mode": "close",
        "gate": {"target": "20261013", "ok": True, "biz_latest": "20261012", "ind_latest": "20261012"},
        "materialize": {"rows": 1, "codes": 1, "seconds": 0.1, "source": "lake"},
        "realtime": None, "snapshot": None, "xdxr_excluded": [],
        "candidates": [], "candidates_error": None,
        "scan": {"rows": 3, "signal_on": 2, "buy_edges": 0},
        "target_hold": ["A.SH", "B.SH"], "unheld_targets": ["B.SH"],
        "positions": [], "positions_after_target": 0,
        "suggestions": {"sells": [], "blocks": [], "scales": [], "events": 0},
        "planned_exits": [], "advice_error": None,
        "state": {"days": 0, "fills": 0},
        "risk": {"dd": None, "peak": None, "window": 250},
        "params": {}, "universe": [], "bars_start": "20230101", "fin_sql": "x.sql",
        "strategy_file": "/x.py", "strategy_sha": "0" * 64, "strategy_source": "file",
    }
    md = report_mod.build(payload)
    assert "台账未持有" in md and "B.SH" in md, md[-900:]
    md2 = report_mod.build({**payload, "unheld_targets": []})
    assert "台账未持有" not in md2, "差额为空却仍报提示（噪音）"


@case
def t_signals_freshness():
    """**信号时效**：历史信号不得与「有效信号」并列（2026-10-13 老板实测事故）。

    事故：Agent 手工拼表，把 2026-09-08 的 000723「建议 7700 股」与今日清点**并列**（无过期标记）
    ⇒ 老板差点照旧信号下单。根因是系统没有"信号时效"口径与入口 ⇒ 本用例钉住新入口 `live signals`：
      ① 缺省**只列有效信号**，历史标的**不出现**；
      ② `--all` 时历史必须标「已过期」+「不可作为下单依据」；
      ③ JSON 里历史条目 `actionable=False`、`stale_days>0`；
      ④ 有成交的判「已执行」（既不是"有效"、也不只是"过期"）。
    """
    import contextlib
    import io
    from live import cli, feeds, store
    store.ensure_account("sf", 100000.0)
    store.log_signals("sf", "2026-10-12", [{"ts_code": "600026.SH", "kind": "buy_candidate",
                                            "payload": {"suggest_shares": 1300}}])
    store.log_signals("sf", "2026-09-08", [{"ts_code": "000723.SZ", "kind": "buy_candidate",
                                            "payload": {"suggest_shares": 7700, "stop_ref": 3.492}}])
    store.log_signals("sf", "2026-08-17", [{"ts_code": "603766.SH", "kind": "buy_candidate",
                                            "payload": {}}])
    store.add_fill("sf", "000723.SZ", "buy", "2026-09-09", 3.85, 100)     # 这条已执行
    real_latest, real_between = feeds.latest_trade_day, feeds.calendar_days_between
    real_due = feeds.calendar_due_day
    feeds.latest_trade_day = lambda: "20261012"
    # 🔴 C4（2026-10-21）：时效口径已从「数据水位」换成「交易日历」—— 桩也随之换，
    #   否则本用例验的是旧函数（假绿）。语义与原来等价：应到日 = 20261012，其余信号一律过期 18 日。
    feeds.calendar_due_day = lambda now=None: "20261012"
    feeds.calendar_days_between = lambda d8_from, d8_to: (
        0 if str(d8_from).replace("-", "") == "20261012" else 18)
    try:
        def _run(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(argv)
            return rc, buf.getvalue()

        _spec = ["--strategy", str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"), "--account", "sf"]
        # 🔴 回看窗口显式给（2026-11-16）：缺省 90 天锚在"今天"，夹具 2026-08-17 会被推出
        #   ⇒ 用例随日期变红（详见 `_window_days`）。窗口大小不是本用例的判据，时效才是。
        _win = ["--days", str(_window_days("20260817", "20260908", "20261012"))]
        rc, out = _run(["signals"] + _spec + _win)
        assert rc == 0, rc
        assert "600026.SH" in out and "有效信号" in out, out
        assert "000723.SZ" not in out and "603766.SH" not in out, \
            f"缺省输出里出现了历史信号（会把老板带到旧信号上）：{out}"
        assert "不可作为下单依据" in out, out
        rc2, js_out = _run(["signals"] + _spec + _win + ["--all", "--json"])
        assert rc2 == 0, rc2
        data = json.loads(js_out.strip().splitlines()[-1])["data"]
        assert data["n_valid"] == 1 and data["n_stale"] == 2, data
        stale = {x["ts_code"]: x for x in data["stale"]}
        assert stale["603766.SH"]["actionable"] is False and stale["603766.SH"]["stale_days"] == 18, stale
        assert "已过期" in stale["603766.SH"]["status"], stale
        assert stale["000723.SZ"]["status"].startswith("已执行"), stale
        assert data["valid"][0]["actionable"] is True
    finally:
        feeds.latest_trade_day, feeds.calendar_days_between = real_latest, real_between
        feeds.calendar_due_day = real_due


@case
def t_strategies_books_vs_registry():
    """「在跑的账本」与「策略注册表」必须分开呈现（2026-10-13 修）。

    修前 `live strategies` 只列 registry ⇒ 问"我目前正在运行的策略有几个"会把**注册表键**当在跑清单
    （实测其中 `b2_csi800` 是**账户别名**，指向 b2_lowvol 的冻结副本）。
    """
    import contextlib
    import io
    from live import cli, config, store
    store.ensure_account("bk1", 100000.0)
    reg = config.load_registry()
    reg["alias_x"] = str(config.STRATEGY_EXAMPLES / "macd_csi1000.py")
    config.save_registry(reg)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli.main(["strategies", "--json"]) == 0
    data = json.loads(buf.getvalue().strip().splitlines()[-1])["data"]
    assert any(a["strategy"] == "bk1" for a in data["accounts"]), data["accounts"]
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        assert cli.main(["strategies"]) == 0
    out = buf2.getvalue()
    assert "在跑的账本" in out and "策略注册表" in out, out[:400]
    assert "账户别名" in out, "注册表里名字≠策略名 的条目必须标『账户别名』"


@case
def t_backfill_eval():
    """eval --backfill：把历史买入边沿补登进台账，再评出前向收益（否则新系统复盘恒为灰）。"""
    from strategy.loader import load
    from live import cli as live_cli
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    store.ensure_account("t5", 100000.0, strategy_file=str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"),
                         universe=strat.config.get("universe"))
    # 窗口按夹具日（20260908）算，别写死 30：2026-11-16 实测 --full 在此红 ——
    # 30 个交易日只回到 2026-10-20，夹具日 09-08 早已落在窗口外（同一个时间炸弹，见 `_window_days`）。
    info = live_cli._backfill_signals("t5", strat, _window_days("20260908"))
    assert info["logged"] >= 1, info
    assert "20260908" in info["signal_days"], info
    got = store.signals_on("t5", "20260908")
    assert got and got[0]["kind"] == "buy_candidate" and got[0]["ts_code"] == "000723.SZ", got
    res = review.evaluate("t5", info["bars"], 20)
    # 窗口放宽后有多个信号日 ⇒ 按（代码, 次开价）定位那条，别假定它是 rows[0]（旧窗口只有一条才成立）
    row = next(r for r in res["rows"]
               if r["ts_code"] == "000723.SZ" and abs(r["entry"] - 3.85) < 1e-6)
    assert row["d1"] is not None and row["mae"] is not None, row


@case
def t_doctor_judges():
    """doctor 的三条关键判据必须真的会红：水位、除权覆盖、池覆盖。"""
    import duckdb
    from pathlib import Path as _P
    biz = feeds.latest_trade_day()
    ind = feeds.ind_latest_day()
    assert ind >= biz, (ind, biz)
    files = sorted((config.FACT_ROOT / "xdxr").glob("*.parquet"))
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


@case
def t_pool_scope_daily():
    """🔴 2026-10-12 修（实测）：pool scope 必须是**当日成分**，不是 bars_start~date 的区间并集。

    并集口径的两个后果（本轮实测）：
      ① 快照取数多拉 2.2 倍（并集 1004 码 vs 当日 456 码 ⇒ 994 请求 / 200.7s）；
      ② 注入行 in_universe 被整片标 TRUE ⇒ **成分闸在盘中那天等于被摘掉**
         （同区间量化：无闸 345 条买入边沿 vs 有闸 149 条，涉 129 个交易日）。
    """
    import duckdb
    from live import cli as live_cli
    from strategy.loader import load
    from strategy.universe import resolve
    strat = load(str(config.STRATEGY_EXAMPLES / "b2_lowvol.py"))
    target = "20261012"
    got = live_cli._resolve_codes(strat, "t_scope", "pool", target)
    con = duckdb.connect(":memory:")
    try:
        config.lake_attach(con, "pools", alias="pool")
        want = [r[0] for r in con.execute(
            "SELECT DISTINCT ts_code FROM pool.pool_members WHERE pool='b2_lowvol_800' "
            "AND valid_from <= DATE '2026-10-12' "
            "AND COALESCE(valid_to, DATE '9999-12-31') >= DATE '2026-10-12' "
            "ORDER BY ts_code").fetchall()]
    finally:
        con.close()
    assert got == want, f"当日成分不一致：live {len(got)} 只 vs 池库 {len(want)} 只"
    uni = resolve(strat.config.get("universe"), str(strat.config.get("bars_start")), target,
                  daily=False)["codes"]
    assert len(uni) > len(want), f"并集({len(uni)}) 应显著大于当日成分({len(want)})"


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


# ---------------------------------------------------------------- 期货实时快照（2026-10-13 接续轮）

class _FakeResp:
    def __init__(self, text: str):
        self.content = text.encode("gbk", "replace")

    def raise_for_status(self):
        return None


class _FakeSession:
    """假会话：把 `hq.sinajs.cn/list=nf_X,nf_Y` 的请求映射回预置行。

    ⚠️ 刻意**大小写敏感**：新浪期货码必须大写（`nf_ma0` 返回空串 —— 真机实测踩过），
    fixture 也照真机行为实现，好让"谁把码小写了"这类改动**当场红**。
    """

    def __init__(self, lines: dict):
        self.lines = lines
        self.urls: list[str] = []

    def get(self, url, timeout=None):          # noqa: ARG002
        self.urls.append(url)
        codes = url.split("list=", 1)[1].split(",")
        body = "".join(f'var hq_str_{c}="{self.lines.get(c, "")}";\n' for c in codes)
        return _FakeResp(body)


def _nf_line(*, ts="210500", date="2026-10-13", o=3220.0, h=3262.0, l=3220.0,  # noqa: E741
              last=3234.0, prev_settle=3233.0, vol=153897.0, oi=771633.0, n=44) -> str:
    """造一条 **44 字段**的新浪期货快照（字段序见 quotes_fut 模块 docstring）。"""
    p = [""] * n
    p[0], p[1] = "甲醇连续", ts
    p[2], p[3], p[4] = f"{o:.3f}", f"{h:.3f}", f"{l:.3f}"
    p[8], p[10] = f"{last:.3f}", f"{prev_settle:.3f}"
    p[13], p[14] = f"{oi:.1f}", f"{vol:.1f}"
    p[15], p[16] = "郑", "甲醇"
    p[17] = date
    return ",".join(p)


@case
def t_fut_symbol_detect_and_dispatch():
    """期货码识别 + **两域不许混取**（混了必须报错，不许静默按 A 股口径取）。"""
    from live import quotes, quotes_fut
    for c in ("MA0.CZCE", "RB2701.SHFE", "IF2612.CFFEX", "lc2701.GFEX"):
        assert quotes_fut.is_fut_symbol(c), c
    for c in ("600000.SH", "000001.SZ", "830799.BJ", "BTCUSDT", ""):
        assert not quotes_fut.is_fut_symbol(c), c
    try:
        quotes.fetch_day_bars(["600000.SH", "MA0.CZCE"], "20261013")
    except ValueError as e:
        assert "期货" in str(e) and "A 股" in str(e), e
    else:
        raise AssertionError("期货码与 A 股码混取必须 fail-closed")


@case
def t_fut_trading_day_attribution():
    """**夜盘归下一交易日** —— 纯函数表驱动（本域最贵的口径，单独钉住）。

    规则正本只在 `期货规则.Calendar`（`is_open`/`next_open`）；这里用**桩日历**（2026-10-09 周五、
    10-12 周一、10-13 周二、10-14 周三 开市）验证窗口划分与快照/bar 的差异。
    """
    import datetime as dt
    from live import quotes_fut

    class _Cal:
        days = ["20261009", "20261012", "20261013", "20261014"]

        def is_open(self, d):
            return d in self.days

        def next_open(self, d):
            for x in self.days:
                if x > d:
                    return x
            return None

    cal = _Cal()
    cases = {
        (2026, 10, 9, 21, 5): "20261012",    # 周五夜盘 ⇒ 下周一
        (2026, 10, 10, 0, 30): "20261012",   # 周六凌晨（周五夜盘尾段）⇒ 下周一
        (2026, 10, 13, 0, 30): "20261013",   # 周二凌晨 ⇒ **周二**（当日开市；用 18:00 阈值的旧规则会给周三）
        (2026, 10, 13, 9, 30): "20261013",   # 日盘
        (2026, 10, 13, 20, 41): "20261013",  # 日盘后/夜盘前的空档 ⇒ 仍是当日
        (2026, 10, 13, 21, 5): "20261014",   # 夜盘开场 ⇒ 次一交易日
        (2026, 10, 11, 12, 0): None,         # 周日空档 ⇒ 无归属（调用方丢弃）
    }
    for (y, mo, d, hh, mi), want in cases.items():
        got = quotes_fut.trading_day_of_snapshot(dt.datetime(y, mo, d, hh, mi), cal)
        assert got == want, f"{y}-{mo}-{d} {hh}:{mi:02d} ⇒ {got}，期望 {want}"


@case
def t_fut_snapshot_channel():
    """期货快照一跳：字段映射 / 大写码 / 陈旧剔出 / 44 字段 fail-closed / partial。"""
    import datetime as dt
    from live import quotes_fut
    now = dt.datetime(2026, 10, 13, 21, 30)
    # ① 夜盘：两个合约都在场 ⇒ trading_day=20261014、partial=True、1 次请求
    sess = _FakeSession({"nf_MA0": _nf_line(ts="210500"),
                         "nf_RB0": _nf_line(ts="210500", o=3510.0, h=3520.0, l=3500.0,
                                            last=3515.0, vol=1000.0, oi=2000.0)})
    r = quotes_fut.fetch_fut_day_bars(["MA0.CZCE", "RB0.SHFE"], "20261013", sess=sess,
                                      now=now)
    assert r["requests"] == 1 and len(r["bars"]) == 2, r
    assert r["trading_day"] == "20261014" and r["partial"] is True, r
    assert r["as_of"] == "210500", r
    b = r["bars"]["MA0.CZCE"]
    assert (b["raw_open"], b["raw_high"], b["raw_low"], b["raw_close"]) == (3220.0, 3262.0,
                                                                           3220.0, 3234.0), b
    assert b["vol"] == 153897.0 and b["oi"] == 771633.0 and b["last_close"] == 3233.0, b
    assert b["amount"] is None and b["trading_day"] == "20261014", b
    # ② 无夜盘品种（最后成交停在 15:00）在场次之外 ⇒ 剔出 + 写明原因，不许当今天的 bar
    sess2 = _FakeSession({"nf_MA0": _nf_line(ts="210500"),
                          "nf_JD0": _nf_line(ts="150000", date="2026-10-13")})
    r2 = quotes_fut.fetch_fut_day_bars(["MA0.CZCE", "JD0.DCE"], "20261013", sess=sess2, now=now)
    assert list(r2["bars"]) == ["MA0.CZCE"], r2["bars"]
    assert r2["missing"] == ["JD0.DCE"] and "陈旧" in r2["errors"]["JD0.DCE"], r2
    assert r2["off_session"] == 1, r2
    # ③ 字段数不是 44 ⇒ fail-closed 进 missing（CFFEX 是 50 字段的另一套结构）
    sess3 = _FakeSession({"nf_MA0": _nf_line(n=43)})
    r3 = quotes_fut.fetch_fut_day_bars(["MA0.CZCE"], "20261013", sess=sess3, now=now)
    assert not r3["bars"] and r3["missing"] == ["MA0.CZCE"], r3
    assert "字段数" in r3["errors"]["MA0.CZCE"], r3
    # ④ 小写码 ⇒ 源侧空回 ⇒ 全部 missing（真机行为；这条钉住"谁把码小写了"）
    sess4 = _FakeSession({"nf_ma0": _nf_line()})
    r4 = quotes_fut.fetch_fut_day_bars(["MA0.CZCE"], "20261013", sess=sess4, now=now)
    assert not r4["bars"] and r4["missing"] == ["MA0.CZCE"], r4
    # ⑤ 非当天请求 ⇒ fail-closed（快照只有当天，历史日必须走正式口径）
    try:
        quotes_fut.fetch_fut_day_bars(["MA0.CZCE"], "20261010", sess=sess, now=now)
    except ValueError as e:
        assert "当天" in str(e), e
    else:
        raise AssertionError("非当天快照必须拒跑")


@case
def t_fut_snapshot_saves_with_extra_columns():
    """快照落盘：期货多带 `trading_day`/`oi` 两列，A 股列契约不变（list+tuple 拼接曾当场炸）。"""
    import datetime as dt
    import pandas as pd
    from live import quotes, quotes_fut
    now = dt.datetime(2026, 10, 13, 21, 30)
    sess = _FakeSession({"nf_MA0": _nf_line(), "nf_RB0": _nf_line(o=3510.0, last=3515.0)})
    r = quotes_fut.fetch_fut_day_bars(["MA0.CZCE", "RB0.SHFE"], "20261013", sess=sess, now=now)
    p = quotes.save_snapshot(r)
    df = pd.read_parquet(p)
    assert set(df["ts_code"]) == {"MA0.CZCE", "RB0.SHFE"}, df
    assert {"trading_day", "oi"} <= set(df.columns), list(df.columns)
    assert set(df["trading_day"]) == {"20261014"}, df["trading_day"].tolist()
    assert bool(df["partial"].iloc[0]) is True, df
    # A 股契约不变：不带期货两列（`extra` 只随数据出现而出现）
    res = {"bars": {"600000.SH": {"raw_open": 1.0, "raw_high": 1.1, "raw_low": 0.9,
                                  "raw_close": 1.0, "last_close": 0.95, "vol": 100.0,
                                  "amount": 1000.0, "quote_ts": "150000", "source": "tencent"}},
           "date": "20261013", "partial": False, "as_of": "150000"}
    df2 = pd.read_parquet(quotes.save_snapshot(res))
    assert "trading_day" not in df2.columns and "oi" not in df2.columns, list(df2.columns)


@case
def t_allocate_shares():
    """**C7**：建议股数必须受「剩余现金 / 仓位数 / 现金下限 0」总约束。

    修前（2026-10-21 审查实测）：每个候选各按 `pct × 同一份现金` 算 ⇒
    ① 4 个候选 × 30% = **120% 现金**；② 现金 -1 万 ⇒ 建议 **-300 股**（报告照印）；
    ③ `max_positions` 只透传、对分配零作用。修后：现金池顺序滚动扣减 + 仓位数上限。
    """
    from live import cli as live_cli
    cands = [{"ts_code": f"00000{i}.SZ", "raw_close": 10.0} for i in range(1, 5)]
    got = live_cli.allocate_shares(cands, 100000.0, 0.30)
    total = sum(r["suggest_shares"] * r["raw_close"] for r in got)
    assert total <= 100000.0, f"建议合计 {total:,.0f} > 现金 100000（修前是 4×30%=120%）"
    assert [r["suggest_shares"] for r in got] == [3000, 2100, 1400, 1000], got   # 顺序扣减
    assert got[0]["suggest_note"] is None and "受总额约束" in got[1]["suggest_note"], got[:2]
    neg = live_cli.allocate_shares(cands[:1], -10000.0, 0.30)
    assert neg[0]["suggest_shares"] == 0 and "现金为负" in neg[0]["suggest_note"], neg
    lim = live_cli.allocate_shares(cands, 100000.0, 0.30, max_positions=2, held=0)
    assert [r["suggest_shares"] > 0 for r in lim] == [True, True, False, False], lim
    assert "仓位数已满" in lim[2]["suggest_note"], lim
    poor = live_cli.allocate_shares([{"ts_code": "600000.SH", "raw_close": 5000.0}], 1000.0, 0.30)
    assert poor[0]["suggest_shares"] == 0 and "不足一手" in poor[0]["suggest_note"], poor
    # 报告必须把"打折/0 股"的原因写出来（不许静默）
    md = report_mod.build({
        "strategy": "x", "book": "x", "date": "20261021", "today": "20261021",
        "date_is_today": True, "target_to_today_days": 0, "waterline_lag_days": 0,
        "account": {"name": "x", "initial_capital": 100000.0}, "generated_at": "t",
        "seconds": 0.1, "mode": "close",
        "gate": {"target": "20261021", "ok": True, "biz_latest": "20261021", "ind_latest": "20261021"},
        "materialize": {"rows": 1, "codes": 1, "seconds": 0.1, "source": "lake"},
        "realtime": None, "snapshot": None, "xdxr_excluded": [],
        "candidates": got, "candidates_error": None,
        "scan": {"rows": 4, "signal_on": 4, "buy_edges": 4},
        "target_hold": [], "unheld_targets": [],
        "positions": [], "positions_after_target": 0,
        "suggestions": {"sells": [], "blocks": [], "scales": [], "events": 0},
        "planned_exits": [], "advice_error": None, "state": {"days": 0, "fills": 0},
        "risk": {"dd": None, "peak": None, "window": 250}, "params": {},
        "universe": [], "bars_start": "20230101", "fin_sql": "x.sql",
        "strategy_file": "/x.py", "strategy_sha": "0" * 64, "strategy_source": "file",
    })
    assert "受约束的候选" in md and "受总额约束" in md, md[-800:]


@case
def t_store_oversell_asof():
    """**C5**：超卖校验必须按**日期序（as-of）**重放 —— 修前只比全历史净额。

    修前实测：先录 10-10 买入 1000 股、再补录 **10-01** 卖出 1000 股 ⇒ 被接受（净额非负），
    而 `positions()` 重放到 10-01 当场抛错 ⇒ **整个账本不可读**。
    """
    store.ensure_account("t_c5", 100000.0)
    store.add_fill("t_c5", "000001.SZ", "buy", "2026-10-10", 10.0, 1000)
    try:
        store.add_fill("t_c5", "000001.SZ", "sell", "2026-10-01", 11.0, 1000)
    except ValueError as e:
        assert "as-of" in str(e) and "2026-10-01" in str(e), e
        assert "undo" in str(e), f"拒收必须给出可修的下一步：{e}"
    else:
        raise AssertionError("卖出日早于买入日仍被接受（修前：全历史净额非负即放行）")
    assert len(store.fills("t_c5")) == 1, "拒收后台账必须原封不动"
    assert store.positions("t_c5") and store.positions("t_c5")[0]["qty"] == 1000
    # 合法的同日卖出不许误伤
    store.add_fill("t_c5", "000001.SZ", "sell", "2026-10-10", 11.0, 1000)
    assert store.positions("t_c5") == [], store.positions("t_c5")


@case
def t_backfill_no_overwrite():
    """**C8**：`eval --backfill` **只补缺失的 (策略,标的)**，绝不删/降级同日真实信号。

    修前：`log_signals` 先 `DELETE` 当日**全部** kind 再插 ⇒ 同日的真实 `exit_suggest` 消失、
    `buy_candidate` 的完整 payload（chg_pct/suggest_shares/stop_ref）被降级成
    `{"source":"backfill","raw_close":…}`，且 signals 表没有审计副本 ⇒ 无留痕。
    """
    import types
    import pandas as pd
    from live import cli as live_cli
    store.ensure_account("t_c8", 100000.0)
    store.log_signals("t_c8", "20261009", [
        {"ts_code": "000001.SZ", "kind": "buy_candidate",
         "payload": {"ts_code": "000001.SZ", "raw_close": 10.0, "chg_pct": 0.05,
                     "suggest_shares": 3000, "stop_ref": 9.0}},
        {"ts_code": "000002.SZ", "kind": "exit_suggest",
         "payload": {"ts_code": "000002.SZ", "reason": "止损"}},
    ])
    cands = pd.DataFrame({"ts_code": ["000001.SZ", "000003.SZ"]})
    saved = (feeds.materialize, sig_mod.run_signal_scan, sig_mod.entry_candidates,
             feeds.trading_days, feeds.day_frame, feeds.latest_trade_day)
    feeds.materialize = lambda *a, **k: {"bars": "x", "ind": None, "ind_sql": None}
    sig_mod.run_signal_scan = lambda *a, **k: {"decisions": "x"}
    sig_mod.entry_candidates = lambda dec, d8: cands if d8 == "20261009" else cands.iloc[0:0]
    feeds.latest_trade_day = lambda: "20261009"
    feeds.trading_days = lambda *a, **k: ["2026-10-09"]
    feeds.day_frame = lambda *a, **k: pd.DataFrame({"ts_code": ["000001.SZ", "000003.SZ"],
                                                   "raw_close": [10.0, 20.0]})
    try:
        info = live_cli._backfill_signals("t_c8", types.SimpleNamespace(name="x"), 30)
    finally:
        (feeds.materialize, sig_mod.run_signal_scan, sig_mod.entry_candidates,
         feeds.trading_days, feeds.day_frame, feeds.latest_trade_day) = saved
    got = {(s["ts_code"], s["kind"]): s for s in store.signals_on("t_c8", "20261009")}
    assert got[("000002.SZ", "exit_suggest")]["payload"]["reason"] == "止损", \
        f"回填把同日真实 exit_suggest 删掉了（修前行为）：{got}"
    assert got[("000001.SZ", "buy_candidate")]["payload"].get("source") != "backfill", \
        f"回填把真实候选 payload 降级了（修前行为）：{got[('000001.SZ', 'buy_candidate')]}"
    assert got[("000001.SZ", "buy_candidate")]["payload"]["suggest_shares"] == 3000, got
    assert ("000003.SZ", "buy_candidate") in got, "缺失的候选没被补上"
    assert info["logged"] == 1 and info["skipped_existing"] == 1, info


@case
def t_calendar_anchored_freshness():
    """**C4**：时效锚在**交易日历（墙钟）**，不锚在库内水位。

    修前实测：水位冻结在 20260828、今天 20261021 ⇒ `stale_days=0 / actionable=True`
    （真实日历已走完 31 个交易日）⇒ 老候选仍报"有效（待下一交易日开盘执行）"，带当时建议股数。
    """
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    store.ensure_account("t_c4", 100000.0)
    store.log_signals("t_c4", "20260828", [{"ts_code": "600000.SH", "kind": "buy_candidate",
                                            "payload": {"suggest_shares": 100}}])
    real = feeds.latest_trade_day
    feeds.latest_trade_day = lambda: "20260828"          # 日更停住的形状（水位冻结）
    # 夹具日写死 20260828；缺省窗口 90 天锚在"今天" ⇒ 2026-11-26 之后本用例会随日期变红
    # （与 `t_signals_freshness` 同一个时间炸弹，见 `_window_days`）。
    _win = ["--days", str(_window_days("20260828"))]
    try:
        rc, out = _cli_run(["signals", "--strategy", src, "--account", "t_c4", "--json", "--all"] + _win)
        assert rc == 0, rc
        data = json.loads(out.strip().splitlines()[-1])["data"]
        assert data["n_valid"] == 0, f"水位冻结时旧信号仍被判『有效』：{data['valid']}"
        assert data["stale"][0]["stale_days"] >= 20, data["stale"]
        assert data["waterline_lag_days"] >= 20, data
        assert data["waterline_ok"] is False, data
        rc2, out2 = _cli_run(["signals", "--strategy", src, "--account", "t_c4"] + _win)
        assert "🔴" in out2 and "落后应到日" in out2, out2
    finally:
        feeds.latest_trade_day = real
    # 反向：水位=应到日 ⇒ 不报落后、不误判过期（不许把正常情形判红）
    assert feeds.waterline_lag(feeds.calendar_due_day()) == 0


@case
def t_calendar_failclosed():
    """**C4**：日历过期必须 **fail-closed**（rc=1），**不许静默退回数据水位口径**。"""
    from live import cli as live_cli, feeds as _feeds

    class _FakeMod:
        class CalendarTooOld(RuntimeError):
            pass

        @staticmethod
        def load_calendar(*a, **k):
            raise _FakeMod.CalendarTooOld("交易日历水平线不足：最后开市日 20261231，领先今天仅 1 天")

    real_mod, real_latest = _feeds._calendar_mod, _feeds.latest_trade_day
    _feeds._calendar_mod = lambda: _FakeMod
    _feeds.latest_trade_day = lambda: "20261020"
    try:
        try:
            _feeds.calendar_due_day()
        except _feeds.CalendarGuardError as e:
            assert "交易日历" in str(e), e
        else:
            raise AssertionError("日历过期未 fail-closed")
        rc, out = _cli_run(["signals", "--json"])
        assert rc == 1, f"日历不可用时 signals 必须 rc=1，得到 {rc}（静默退回水位 = 假绿）"
        assert "rejected" in out and "交易日历" in out, out
    finally:
        _feeds._calendar_mod, _feeds.latest_trade_day = real_mod, real_latest


@case
def t_run_stale_guard():
    """**C1**：`live run` 必须有 `daily` 那道"日更未完成"守卫（修前 run 没有 ⇒ 工作日 rc=0 出旧单）。

    复现形状：水位冻结在 20200101、日历应到日远在其后（今天）⇒ 修前 `run` 直接跑（rc=0），
    修后必须 rc=1 且**不进物化**；`--force` / `--date` 才放行（显式表达"我接受旧数据/历史回看"）。
    """
    from live import cli as live_cli
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    store.ensure_account("t_c1", 100000.0, strategy_file=src)
    real_latest, real_gate, real_mat = feeds.latest_trade_day, feeds.gate, feeds.materialize
    reached = {"n": 0}

    def _boom(*a, **k):
        reached["n"] += 1
        raise RuntimeError("materialize reached（说明守卫放行了）")

    feeds.latest_trade_day = lambda: "20200101"
    feeds.gate = lambda target, strat=None, spec=None: {"target": target, "ok": True,
                                                        "biz_latest": "20200101",
                                                        "ind_latest": "20200101", "notes": []}
    feeds.materialize = _boom
    try:
        rc, out, se = _cli_run_se(["run", "--strategy", src, "--account", "t_c1", "--json"])
        assert rc == 1, f"run 没有 stale 守卫（修前 rt=rc0）：rc={rc} / 物化被调用 {reached['n']} 次"
        assert reached["n"] == 0, "守卫必须在物化之前拦下（不许先算一遍再拒）"
        assert "日更尚未完成" in out, out
        rc2, _o2, se2 = _cli_run_se(["run", "--strategy", src, "--account", "t_c1", "--json", "--force"])
        assert rc2 == 3 and reached["n"] == 1, f"--force 应越过守卫（撞到物化桩）rc={rc2}"
        assert "materialize reached（说明守卫放行了）" in se2 and "Traceback" in se2, se2[-600:]
        reached["n"] = 0
        rc3, _o3, _se3 = _cli_run_se(["run", "--strategy", src, "--account", "t_c1", "--json",
                                      "--date", "20200101"])
        assert rc3 == 3 and reached["n"] == 1, f"--date 显式回看不该被守卫拦 rc={rc3}"
    finally:
        feeds.latest_trade_day, feeds.gate, feeds.materialize = real_latest, real_gate, real_mat
    # C1 的第二半：报告必须印**三联**（生成于 / 目标日 / 相隔交易日）
    md = report_mod.build({
        "strategy": "x", "book": "x", "date": "20261016", "today": "20261021",
        "date_is_today": False, "target_to_today_days": 3, "waterline_lag_days": 3,
        "account": {"name": "x", "initial_capital": 100000.0}, "generated_at": "2026-10-21 18:00:00",
        "seconds": 0.1, "mode": "close",
        "gate": {"target": "20261016", "ok": True, "biz_latest": "20261016", "ind_latest": "20261016"},
        "materialize": {"rows": 1, "codes": 1, "seconds": 0.1, "source": "lake"},
        "realtime": None, "snapshot": None, "xdxr_excluded": [], "candidates": [],
        "candidates_error": None, "scan": {"rows": 1, "signal_on": 0, "buy_edges": 0},
        "target_hold": [], "unheld_targets": [], "positions": [], "positions_after_target": 0,
        "suggestions": {"sells": [], "blocks": [], "scales": [], "events": 0},
        "planned_exits": [], "advice_error": None, "state": {"days": 0, "fills": 0},
        "risk": {"dd": None, "peak": None, "window": 250}, "params": {},
        "universe": [], "bars_start": "20230101", "fin_sql": "x.sql",
        "strategy_file": "/x.py", "strategy_sha": "0" * 64, "strategy_source": "file",
    })
    assert "生成于（墙钟）" in md and "相隔交易日（目标日 → 今天）" in md, md[:1200]
    assert "3 个交易日" in md, "相隔交易日没写进正文（三联缺一）"


@case
def t_frozen_no_pollution():
    """**C2**：`--frozen` / 副本路径**不得**回写 registry 与 `accounts.strategy_file`。

    修前实测（现网）：`run --frozen` 把冻结副本写进 registry ⇒ 之后**不带** `--frozen` 的裸名 run
    也解析到副本（跑的是 10-01 版，早于 10-11 的成分过滤修复），报告却印"未钉版"。
    """
    from live import cli as live_cli
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    real_due = feeds.calendar_due_day()
    assert live_cli.cmd_freeze({"--strategy": src, "--account": "t_c2", "--json": True}, True) == 0
    man = live_cli.frozen_manifest("t_c2")
    copy = man["copy"]
    store.ensure_account("t_c2", 100000.0, strategy_file=src)
    reg0 = dict(config.load_registry())
    real_gate, real_mat, real_latest = feeds.gate, feeds.materialize, feeds.latest_trade_day

    def _boom(*a, **k):
        raise RuntimeError("materialize reached")

    feeds.latest_trade_day = lambda: real_due          # 水位=应到日 ⇒ 不被 stale 守卫拦（本用例只看 C2）
    feeds.gate = lambda target, strat=None, spec=None: {"target": target, "ok": True, "notes": []}
    feeds.materialize = _boom
    try:
        rc, _out, se = _cli_run_se(["run", "--strategy", src, "--account", "t_c2", "--json", "--frozen"])
        assert rc == 3, rc                            # 撞到物化桩 ⇒ 加载/台账/报告口径都走过了
        assert "materialize reached" in se and "Traceback" in se, se[-600:]
        assert config.load_registry().get("b2_lowvol") == reg0.get("b2_lowvol"), \
            f"--frozen 把 registry 写成了副本（修前行为）：{config.load_registry()}"
        assert store.get_account("t_c2")["strategy_file"] == src, \
            "--frozen 把 accounts.strategy_file 写成了副本（现网污染链）"
        # ② registry 已被污染（现网形态）：裸名 run 解析到副本 —— 仍不得回写台账
        bad = dict(config.load_registry()); bad["b2_lowvol"] = copy
        config.save_registry(bad)
        assert config.resolve_strategy("b2_lowvol") == copy, "没复现出『registry 指向副本』的形态"
        rc2, _o2, _se2 = _cli_run_se(["run", "--strategy", "b2_lowvol", "--account", "t_c2", "--json"])
        assert rc2 == 3, rc2
        assert store.get_account("t_c2")["strategy_file"] == src, \
            f"裸名 → 副本 时把台账写成了副本（修前）：{store.get_account('t_c2')['strategy_file']}"
    finally:
        feeds.gate, feeds.materialize, feeds.latest_trade_day = real_gate, real_mat, real_latest
        config.save_registry(reg0)


@case
def t_freeze_unpin():
    """**C2 修法**：`freeze --unpin` 只修 registry（副本条目移除），台账只给 SQL、**不动**。"""
    from live import cli as live_cli
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    assert live_cli.cmd_freeze({"--strategy": src, "--account": "t_unp", "--json": True}, True) == 0
    man = live_cli.frozen_manifest("t_unp")
    copy = man["copy"]
    reg0 = dict(config.load_registry())
    bad = dict(reg0); bad["b2_lowvol"] = copy; bad["b2_csi800"] = copy
    config.save_registry(bad)
    store.ensure_account("t_unp", 100000.0, strategy_file=copy)     # 台账也指向副本（现网形态）
    try:
        rc, out = _cli_run(["freeze", "--unpin", "--account", "t_unp", "--json"])
        assert rc == 0, rc
        after = config.load_registry()
        assert "b2_lowvol" not in after and "b2_csi800" not in after, f"副本条目没被移除：{after}"
        assert after.get("alias_x") == reg0.get("alias_x"), "unpin 误删了别的注册项"
        data = json.loads(out.strip().splitlines()[-1])["data"]
        assert data["accounts_sql"] and "UPDATE accounts" in data["accounts_sql"], data
        assert {f["book"] for f in data["accounts_fixes"]} == {"t_unp"}, data["accounts_fixes"]
        assert str(copy) in data["manifest_kept"], data
        assert store.get_account("t_unp")["strategy_file"] == copy, \
            "unpin 改了台账（红线：台账是生产事实，只许人执行 SQL）"
    finally:
        config.save_registry(reg0)


@case
def t_run_all_isolation():
    """**C3**：`run --all` 任一账本抛错**不得中断整轮**；相对路径必须解析成绝对路径。

    2026-11-16 自足化：在**独立临时台账**里跑（`_isolated_ledger`），并断言 stderr 真的
    打出了那条 traceback。修前本用例在**共享**临时台账上遍历同批用例留下的十几个账户
    （`t_ud`/`t_ud2`/`sf`/`t1`/`bk1`… 都不是策略名）⇒ 每个都抛
    `FileNotFoundError: 策略不存在：t_ud2`，164 行 traceback 灌满 stderr；
    而门禁只读**合并输出的最后 60 行** ⇒ 红摘要被噪音劫持（详见 `_isolated_ledger`）。
    """
    import contextlib
    import io

    from live import cli as live_cli

    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    real = live_cli._run_book

    def fake(opts, name, path, as_json, emit=True):
        if name == "t_iso_b":
            raise RuntimeError("ledger t_iso_b exploded")
        return 0, {"date": "20261020", "candidates": [], "suggestions": {"sells": []},
                   "positions": [], "planned_exits": [], "strategy_source": "file", "report": {}}

    live_cli._run_book = fake
    try:
        with _isolated_ledger():
            # 建库+建表后先确认是空台账（只读打开不存在的库会报错，所以先 connect 一次）
            store.connect().close()
            assert store.list_accounts() == [], "独立台账不是空的（隔离失效）"
            for b in ("t_iso_a", "t_iso_b", "t_iso_c"):
                store.ensure_account(b, 100000.0, strategy_file=src)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc, out = live_cli._run_all({"--all": True, "--date": "20261020"}, True)
    finally:
        live_cli._run_book = real
    d = {r["book"]: r for r in out}
    assert rc == 1, rc
    # 隔离判据：输出里只该有本用例的三个账本（修前这里是 15+ 个）
    assert set(d) == {"t_iso_a", "t_iso_b", "t_iso_c"}, \
        f"独立台账里混进了别的账本（用例互相污染）：{sorted(d)}"
    assert d["t_iso_b"]["ok"] is False and "exploded" in d["t_iso_b"]["error"], d["t_iso_b"]
    assert d["t_iso_a"]["ok"] and d["t_iso_c"]["ok"], \
        f"修前：t_iso_b 抛错后整轮中断 ⇒ 后面的账本直接消失：{sorted(d)}"
    # C3 的可读证据：异常要打到 stderr（否则真故障会被静默吞掉）
    se = err.getvalue()
    assert "ledger t_iso_b exploded" in se and "Traceback" in se, se[-800:]
    human = live_cli._all_human(out)
    assert "失败的账本" in human and "t_iso_b" in human, human[-500:]
    # 相对路径（现网 `fut_trend_ma` 的形态）必须按 (库根, apps) 解析成可用的绝对路径
    got = live_cli._resolve_book_path("strategy\\examples\\fut\\fut_trend_ma.py")
    assert Path(got).is_absolute() and Path(got).exists(), got


@case
def t_snapshot_reuse_no_nameerror():
    """**C6**：`run --realtime --snapshot F`（修前 `res` 未绑定 ⇒ NameError ⇒ rc=3）+ 快照日期校验。"""
    import pandas as pd
    from live import cli as live_cli, quotes as q, realtime as rt
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    store.ensure_account("t_c6", 100000.0, strategy_file=src)
    d8 = feeds.today()
    snap_path = Path(_TMP) / "snap_c6.parquet"
    pd.DataFrame([{"ts_code": "600000.SH", "raw_open": 1.0, "raw_high": 1.1, "raw_low": 0.9,
                   "raw_close": 1.0, "last_close": 0.99, "vol": 100.0, "amount": 1000.0,
                   "quote_ts": f"{d8}150000", "source": "tencent", "partial": False,
                   "as_of": "1500"}]).to_parquet(snap_path, index=False)
    # ① 跨日快照必须 fail-closed（修前 `load_snapshot` 给路径就直读，连自带日期都不看）
    try:
        q.load_snapshot("20260101", str(snap_path))
    except ValueError as e:
        assert "快照日期不符" in str(e), e
    else:
        raise AssertionError("跨日快照被接受了（C6 修前行为）")
    # ② 复用 --snapshot 不得崩：把重活全桩掉，只验这条链路（修前这里必 NameError）
    empty = pd.DataFrame({"ts_code": []})
    saved = dict(gate=feeds.gate, mat=feeds.materialize, latest=feeds.latest_trade_day,
                 frame=feeds.day_frame, scan=sig_mod.run_signal_scan,
                 entry=sig_mod.entry_candidates, summ=sig_mod.scan_summary,
                 slice=sig_mod.day_slice, codes=live_cli._resolve_codes,
                 inject=rt.inject_day, xdxr=rt.xdxr_today)
    feeds.latest_trade_day = lambda: "20200101"
    feeds.gate = lambda target, strat=None, spec=None: {"target": target, "ok": True, "notes": []}
    feeds.materialize = lambda *a, **k: {"bars": "x", "ind": "x", "ind_sql": None}
    feeds.day_frame = lambda *a, **k: empty
    sig_mod.run_signal_scan = lambda *a, **k: {"decisions": "x"}
    sig_mod.entry_candidates = lambda dec, target: empty
    sig_mod.scan_summary = lambda dec, target: {"rows": 0, "signal_on": 0, "buy_edges": 0}
    sig_mod.day_slice = lambda dec, target: empty
    live_cli._resolve_codes = lambda strat, book, scope, date, limit=0: ["600000.SH"]
    rt.inject_day = lambda *a, **k: {"bars": "y", "ind": "y", "notes": []}
    rt.xdxr_today = lambda codes, target: []
    try:
        rc, out = _cli_run(["run", "--strategy", src, "--account", "t_c6", "--json", "--realtime",
                            "--snapshot", str(snap_path), "--no-report"])
    finally:
        feeds.gate, feeds.materialize, feeds.latest_trade_day = (
            saved["gate"], saved["mat"], saved["latest"])
        feeds.day_frame = saved["frame"]
        sig_mod.run_signal_scan, sig_mod.entry_candidates = saved["scan"], saved["entry"]
        sig_mod.scan_summary, sig_mod.day_slice = saved["summ"], saved["slice"]
        live_cli._resolve_codes, rt.inject_day, rt.xdxr_today = (
            saved["codes"], saved["inject"], saved["xdxr"])
    assert rc == 0, f"复用 --snapshot 仍崩（修前 NameError ⇒ rc=3）：rc={rc}\n{out[-800:]}"
    data = json.loads(out.strip().splitlines()[-1])["data"]
    notes = " ".join((data.get("realtime") or {}).get("notes") or [])
    assert "复用 --snapshot" in notes, notes
    assert data["snapshot"] == str(snap_path), data["snapshot"]


@case
def t_doctor_ledger_source():
    """**C2③ + C3 + C4**：doctor 来源自检必须能判红（注册表指副本 / 台账副本落后 / 相对路径 / 水位落后）。"""
    import shutil as _sh
    from live import cli as live_cli
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    tmp_src = Path(_TMP) / "strat_c2dr.py"
    _sh.copy2(src, tmp_src)
    assert live_cli.cmd_freeze({"--strategy": str(tmp_src), "--account": "t_dr",
                                "--json": True}, True) == 0
    man = live_cli.frozen_manifest("t_dr")
    copy = man["copy"]
    # 源文件事后被改 ⇒ 副本落后（现网形态：副本 10-01 / 源 10-11 已修成分过滤）
    tmp_src.write_text(tmp_src.read_text(encoding="utf-8") + "\n# changed after freeze\n",
                       encoding="utf-8")
    reg0 = dict(config.load_registry())
    bad = dict(reg0); bad["b2_lowvol"] = copy
    config.save_registry(bad)
    store.ensure_account("t_dr", 100000.0, strategy_file=copy)
    store.ensure_account("t_dr_rel", 100000.0,
                         strategy_file="strategy\\examples\\fut\\fut_trend_ma.py")
    checks: list = []
    try:
        live_cli._ledger_checks(
            lambda name, ok, detail, level="fail": checks.append(
                {"check": name, "ok": ok, "detail": detail, "level": level}))
    finally:
        config.save_registry(reg0)
    by = {c["check"]: c for c in checks}
    assert by["注册表 b2_lowvol"]["ok"] is False and "副本" in by["注册表 b2_lowvol"]["detail"]
    assert "freeze --unpin" in by["注册表 b2_lowvol"]["detail"], by["注册表 b2_lowvol"]
    assert by["台账来源 t_dr"]["ok"] is False and "旧口径" in by["台账来源 t_dr"]["detail"], \
        by.get("台账来源 t_dr")
    assert by["台账来源 t_dr_rel"]["level"] == "warn" \
        and "相对路径" in by["台账来源 t_dr_rel"]["detail"], by.get("台账来源 t_dr_rel")
    # C4：水位落后是**可判红**的量（修前 doctor 恒 ok=True）
    assert feeds.waterline_lag("20200101") > 0
    assert feeds.waterline_lag(feeds.calendar_due_day()) == 0


@case
def t_frozen_dir_identity():
    """**C2 边界**：重新钉版后，`data/frozen/<账本>/` 里的**旧副本**仍必须被认作钉版执行体。

    为什么单钉：只按 `manifest.copy` 精确匹配时，旧副本会"变成普通策略文件" ⇒
    裸名 run 把它写回 registry/台账（同一个污染链换个形态复发）。现按**目录身份**判定。
    """
    from live import cli as live_cli
    src = str(config.STRATEGY_EXAMPLES / "b2_lowvol.py")
    tmp_src = Path(_TMP) / "strat_dirid.py"
    shutil.copy2(src, tmp_src)
    assert live_cli.cmd_freeze({"--strategy": str(tmp_src), "--account": "t_dirid",
                                "--json": True}, True) == 0
    copy_a = live_cli.frozen_manifest("t_dirid")["copy"]
    tmp_src.write_text(tmp_src.read_text(encoding="utf-8") + "\n# v2\n", encoding="utf-8")
    assert live_cli.cmd_freeze({"--strategy": str(tmp_src), "--account": "t_dirid",
                                "--json": True}, True) == 0
    man = live_cli.frozen_manifest("t_dirid")
    assert man["copy"] != copy_a, "第二次钉版应产出新副本"
    assert live_cli.manifest_of_path(copy_a) is not None, \
        "旧副本没被认出来 ⇒ 它会被当成普通策略文件写回 registry/台账（C2 复发）"


@case
def t_path_relocation_across_machines():
    """**跨机/跨容器路径重定位**（2026-10-23 容器化落地时新增）。

    实盘容器跑在 Linux（挂载点 `/opt/adata`），而 `live.duckdb.accounts.strategy_file`
    与 `registry.json` 里存的是 `E:\\A-data\\apps\\...`（Windows 绝对路径）。台账是**老板的事实**，
    不许为部署改写 ⇒ 只能让解析侧容错。

    修前必红：`config.relocate` 不存在 / 直接返回不存在的绝对路径 ⇒ 容器里 `live strategies`
    一片「缺失」、`run --all` 整轮中断。
    """
    # ① 另一台机器的绝对路径（盘符 Z 不存在）⇒ 按 `apps` 锚点落回本仓根
    foreign = r"Z:\somewhere\A-data\apps\live\config.py"
    got = config.relocate(foreign)
    assert got is not None, "跨机绝对路径没有重定位到本仓根"
    assert got == config.ROOT / "apps" / "live" / "config.py", f"重定位结果不对：{got}"
    assert got.exists(), "重定位后仍不存在（锚点算错了）"

    # ② 尾部也带反斜杠混写的路径（Windows 台账真实形态）
    got2 = config.relocate("E:\\A-data\\scripts\\v2\\路径.py")
    assert got2 is not None and got2.exists(), f"混写路径没解析：{got2}"

    # ③ 完全不存在的相对段 ⇒ None（**不伪造路径**）
    assert config.relocate(r"Z:\nope\nothing.py") is None, "不存在的路径不许被伪造成存在的"
    assert config.relocate(None) is None and config.relocate("") is None

    # ④ 真实存在的路径原样返回（不许把本机路径搬来搬去）
    real = config.STRATEGY_EXAMPLES / "b2_lowvol.py"
    assert config.relocate(str(real)) == real

    # ⑤ registry 解析走 relocate：跨机路径也能取到本仓的策略文件
    from live import cli as live_cli
    assert live_cli._resolve_book_path(foreign) == str(got)


def main(argv: list[str]) -> int:
    full = "--full" in argv
    print(f"apps/live 测试（{'full' if full else '快档'}；隔离目录 {_TMP}）")
    fast = [t_store_roundtrip, t_idempotent_logs, t_report_build, t_account_provenance,
            t_quote_snapshot_units, t_partial_flag, t_daily_guard, t_freeze_roundtrip,
            t_sheet_merges, t_reconcile_detects, t_undo_correction,
            t_undo_blocks_downstream, t_market_snapshot, t_news_digest,
            t_usage_help, t_strategy_alias_failclosed, t_output_hardened, t_report_unheld_hint,
            t_signals_freshness, t_strategies_books_vs_registry,
            # 2026-10-13 接续轮：期货实时快照通道（离线夹具，不联网）
            t_fut_symbol_detect_and_dispatch, t_fut_trading_day_attribution,
            t_fut_snapshot_channel, t_fut_snapshot_saves_with_extra_columns,
            # 2026-10-21 实盘审查（C1~C8）：守卫/时效/钉版污染/总约束/回填/as-of/快照/隔离
            t_allocate_shares, t_store_oversell_asof, t_backfill_no_overwrite,
            t_calendar_anchored_freshness, t_calendar_failclosed, t_run_stale_guard,
            t_frozen_no_pollution, t_freeze_unpin, t_run_all_isolation,
            t_snapshot_reuse_no_nameerror, t_doctor_ledger_source, t_frozen_dir_identity,
            # 2026-10-23 容器化：跨机/跨容器路径重定位（台账不改写，解析侧容错）
            t_path_relocation_across_machines]
    full_cases = [t_parity_oracle, t_advice_overdue, t_late_fills_excluded,
                  t_backfill_eval, t_doctor_judges, t_pool_scope_daily, t_inject_parity,
                  t_inject_parity_computed, t_indicators_vs_lake, t_inject_parity_etf]
    for t in fast:
        t()
    if full:
        for t in full_cases:
            t()
    else:
        print(f"  · 跳过需要 lake 的 {len(full_cases)} 例（--full 开启：oracle 对拍/出场计划/"
              f"未来成交隔离/边沿回填/doctor/池当日成分/注入对拍×3（含 ETF 跨策略）/指标对拍）")
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    n_bad = len(RESULTS) - n_ok
    verdict = f"==> PASS {n_ok} / FAIL {n_bad}"
    print(verdict)
    # 🔴 同一行**再写一次 stderr**（2026-11-16）：门禁把 stdout/stderr **拼接**后取末尾做读数
    #   （`门禁.py:1653`：rc=0 时「结论」列印**末行**、rc≠0 时走 `scan_conclusion` 的
    #   「最后 60 行」窗口）⇒ 只要有用例往 stderr 留探针（`t_output_hardened` 就是故意的），
    #   域结论列就会被探针劫持（实测 2026-11-16：结论列 = `hardened-check: ⇒ ⚠ ≥ ≤`）。
    #   把裁决行压到最末 ⇒ 两条读数路径都落在**读数**上，不落在噪音上。
    print(verdict, file=sys.stderr, flush=True)
    shutil.rmtree(_TMP, ignore_errors=True)
    return 0 if n_bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
